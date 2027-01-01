"""Revogar com a própria credencial gravando sem parar: o corte é imediato e nada iniciado depois da resposta passa.

Os clientes gravam em laço, e não numa rajada: a rajada acaba e deixa a revogação entrar mesmo quando ela espera por todos.
O corte vem antes do registro na trilha: aqui também está o que acontece quando o registro atrasa, cai ou se repete.
"""

from __future__ import annotations

import asyncio
import itertools
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

import pytest
from app.api import deps
from app.batches import service as lotes
from app.batches.service import ACESSO_REVOGADO, CONSUMIDOR_SUSPENSO, NOTA_SEM_DESFECHO
from app.catalogo import UFS
from app.certificates import conferencia
from app.consumidores import contexto, service
from app.consumidores import deps as deps_do_consumidor
from app.core import auditoria_cadeia
from app.db import session as banco
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    StatusConsumidor,
    VinculoConsumidor,
)
from app.db.models.enums import StatusFatura, StatusLote, StatusTenant, StatusWebhook
from app.db.models.invoice import Invoice
from app.db.models.ops import BatchJob, WebhookDelivery
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import obter_sessionmaker
from app.frete import service as frete
from app.nfse import servico as emissao_nfse
from app.tenants import revogacao
from app.webhooks import service as saida
from app.worker import main as worker
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests import dce_comum
from tests.consumidor_comum import (
    CAB_ADMIN,
    CORPO_NFSE,
    ajustar_consumidor,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)
from tests.servico_comum import ate_esperar_por
from tests.test_fase2_certificado import SENHA, gerar_pfx

#: Teto para o último 401, que espera a gravação que o cliente já tinha em curso: duas das gravações mais lentas do aquecimento,
#: e nunca menos que isto. Os clientes insistem por três tetos: revogação que espera quem grava estoura o teto.
TETO_S = 5.0
#: A chamada que não pode ficar presa.
LACO_S = 15.0
Gravar = Callable[[int], Awaitable[Any]]


@dataclass
class Carga:
    """`aceitos` guarda o início de cada gravação aceita; `recusa`, quando cada cliente ouviu o primeiro 401."""

    aceitos: list[float] = field(default_factory=list)
    duracoes: list[float] = field(default_factory=list)
    recusa: list[float] = field(default_factory=list)
    estranhos: list[str] = field(default_factory=list)

    fim: float = math.inf

    async def _cliente(self, gravar: Gravar, qual: int) -> None:
        while time.monotonic() < self.fim:
            inicio = time.monotonic()
            resposta = await gravar(qual)
            if resposta.status_code == 401:
                self.recusa.append(time.monotonic())
                return
            if resposta.status_code not in (200, 201, 409):
                self.estranhos.append(f"{resposta.status_code} {resposta.text[:200]}")
            self.aceitos.append(inicio)
            self.duracoes.append(time.monotonic() - inicio)

    async def medir(self, gravar: Gravar, clientes: int, revogar: Callable[[], Awaitable[Any]]):
        """Aquece, revoga e devolve a resposta. Os clientes param no primeiro 401 ou em três tetos."""
        tarefas = [asyncio.create_task(self._cliente(gravar, i)) for i in range(clientes)]
        while len(self.aceitos) < 2 * clientes:
            await asyncio.sleep(0.01)
        teto = max(TETO_S, 2 * max(self.duracoes))
        pedido = time.monotonic()
        self.fim = pedido + 3 * teto
        resposta = await revogar()
        respondida = time.monotonic()
        await asyncio.gather(*tarefas)
        print(
            f"{clientes} clientes: último pedido aceito começou em {max(self.aceitos) - pedido:.2f} s, resposta em "
            f"{respondida - pedido:.2f} s, último 401 em {max(self.recusa, default=0) - pedido:.2f} s; "
            f"{len(self.aceitos)} gravações, mediana de {median(self.duracoes):.2f} s cada"
        )
        assert resposta.status_code == 200, resposta.text
        assert self.estranhos == []
        assert len(self.recusa) == clientes, "todos os clientes ouviram 401"
        assert max(self.recusa) - pedido < teto
        assert [i for i in self.aceitos if i > respondida] == [], "nada aceito depois da resposta"
        return resposta


async def _impasses(sessao_db) -> int:
    await sessao_db.execute(text("select pg_stat_clear_snapshot()"))
    return await sessao_db.scalar(
        text("select deadlocks from pg_stat_database where datname = current_database()")
    )


@pytest.fixture
async def sem_impasse(sessao_db):
    antes = await _impasses(sessao_db)
    await sessao_db.commit()
    yield
    await asyncio.sleep(1.1)  # as estatísticas do PostgreSQL chegam com até 1 s de atraso
    assert await _impasses(sessao_db) == antes


@pytest.fixture
async def cenario(cliente, app_teste, sem_impasse):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dono", ["leitura", "tenants", "vinculos", "chaves"])
    yield {"dono": dono, "tenant": await criar_tenant(cliente, dono)}
    app_teste.dependency_overrides.clear()


def _cadastro(cliente, cab: dict) -> Gravar:
    async def gravar(qual: int) -> Any:
        corpo = {"uf": sorted(UFS)[qual], "id_csrt": "01", "csrt": "A1B2C3D4E5F6G7H8I9J0K1L2M3N4"}
        return await cliente.put("/v1/me/responsavel-tecnico/csrt", json=corpo, headers=cab)

    return gravar


def _nota(cliente, cab: dict) -> Gravar:
    vez = itertools.count()

    async def gravar(qual: int) -> Any:
        return await cliente.post(
            "/v1/emissoes",
            json=CORPO_NFSE,
            headers={**cab, "Idempotency-Key": f"venda-{qual:03}-{next(vez):05}"},
        )

    return gravar


def _revogar_acesso(cliente, tenant_id: str, **parametros: Any):
    return lambda: cliente.post(
        f"/v1/admin/tenants/{tenant_id}/revogar-chave", params=parametros, headers=CAB_ADMIN
    )


class TestAcessoDaEmpresa:
    @pytest.mark.parametrize("clientes", [10, 14])
    async def test_gravando_cadastro(self, cliente, cenario, clientes) -> None:
        tenant = cenario["tenant"]
        await Carga().medir(
            _cadastro(cliente, tenant["cab"]), clientes, _revogar_acesso(cliente, tenant["id"])
        )

    async def test_emitindo_pela_v1(self, cliente, cenario) -> None:
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        await Carga().medir(
            _nota(cliente, tenant["cab"]), 14, _revogar_acesso(cliente, tenant["id"])
        )

    async def test_emitindo_pela_v2(
        self, cliente, app_teste, sessao_db, transporte_falso, sem_impasse
    ) -> None:
        ligar_admin(app_teste)
        tenant = await dce_comum.tenant_dce(cliente, sessao_db)

        async def gravar(_qual: int) -> Any:
            corpo = {
                "referencia": uuid.uuid4().hex,
                "ambiente": "simulacao",
                "calculo": {
                    "id": str(uuid.uuid4()),
                    "motor": "fiscal-engine:v1",
                    "arredondamento": "nbr5891-half-even-v1",
                },
                "emissor": dce_comum.emissor(),
                "documento": dce_comum.documento(),
            }
            cab = dce_comum.com_idempotencia(tenant["cabecalho"], corpo["referencia"])
            return await cliente.post("/v2/dce/documentos", json=corpo, headers=cab)

        await Carga().medir(gravar, 12, _revogar_acesso(cliente, tenant["id"]))

    async def test_com_a_chave_pedindo_tambem_vinculos(self, cliente, cenario) -> None:
        """Quem pede vínculo ou troca trava a empresa como a revogação: na fila, não pode segurar quem corta o acesso."""
        tenant = cenario["tenant"]
        cadastro = _cadastro(cliente, tenant["cab"])

        async def gravar(qual: int) -> Any:
            if qual < 10:
                return await cadastro(qual)
            corpo = {"consumidor": f"parceiro-{uuid.uuid4().hex}", "escopos": ["leitura"]}
            return await cliente.post("/v1/me/vinculos", json=corpo, headers=tenant["cab"])

        await Carga().medir(gravar, 14, _revogar_acesso(cliente, tenant["id"]))

    async def test_todas_as_credenciais_gravando(self, cliente, cenario) -> None:
        """Principal, adicional e vínculo ao mesmo tempo: caem juntos."""
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        rota = f"/v1/consumidor/tenants/{tenant['id']}/chaves"
        corpo = {"nome": "emissora", "escopos": ["emissao"], "dias_validade": 30}
        adicional = await cliente.post(rota, json=corpo, headers=cenario["dono"]["cab"])
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = await vincular(cliente, tenant, parceiro, ["emissao"])
        gravam = [
            _nota(cliente, tenant["cab"]),
            _nota(cliente, {"X-API-Key": adicional.json()["api_key"]}),
            _nota(cliente, vinculo["cab"]),
        ]
        resposta = await Carga().medir(
            lambda qual: gravam[qual % 3](qual),
            12,
            _revogar_acesso(cliente, tenant["id"], encerrar_vinculos=True),
        )
        assert resposta.json()["chaves_encerradas"] == 1
        assert [v["id"] for v in resposta.json()["vinculos_encerrados"]] == [vinculo["id"]]


class TestUmaCredencial:
    async def test_chave_adicional(self, cliente, cenario) -> None:
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        rota = f"/v1/consumidor/tenants/{tenant['id']}/chaves"
        corpo = {"nome": "emissora", "escopos": ["emissao"], "dias_validade": 30}
        criada = (await cliente.post(rota, json=corpo, headers=cenario["dono"]["cab"])).json()
        await Carga().medir(
            _nota(cliente, {"X-API-Key": criada["api_key"]}),
            14,
            lambda: cliente.delete(f"{rota}/{criada['id']}", headers=cenario["dono"]["cab"]),
        )

    async def test_vinculo(self, cliente, cenario) -> None:
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = await vincular(cliente, tenant, parceiro, ["emissao"])
        await Carga().medir(
            _nota(cliente, vinculo["cab"]),
            14,
            lambda: cliente.delete(f"/v1/me/vinculos/{vinculo['id']}", headers=tenant["cab"]),
        )


def _id(cenario: dict) -> uuid.UUID:
    return uuid.UUID(cenario["tenant"]["id"])


async def _le(cliente, cab: dict) -> int:
    return (await cliente.get("/v1/emissoes", headers=cab)).status_code


async def _adicional(cliente, cenario: dict, *escopos: str) -> dict[str, Any]:
    resposta = await cliente.post(
        f"/v1/consumidor/tenants/{cenario['tenant']['id']}/chaves",
        json={"nome": "outra", "escopos": list(escopos), "dias_validade": 30},
        headers=cenario["dono"]["cab"],
    )
    assert resposta.status_code == 201, resposta.text
    return {**resposta.json(), "cab": {"X-API-Key": resposta.json()["api_key"]}}


async def _vinculado(cliente, cenario: dict, *escopos: str) -> dict[str, Any]:
    parceiro = await criar_consumidor(cliente, "parceiro")
    return await vincular(cliente, cenario["tenant"], parceiro, list(escopos))


async def _emitir_chave(cliente, cenario: dict) -> dict[str, str]:
    resposta = await cliente.post(
        f"/v1/admin/tenants/{cenario['tenant']['id']}/chave",
        json={"escopos": ["leitura", "emissao"], "dias_validade": None},
        headers=CAB_ADMIN,
    )
    assert resposta.status_code == 201, resposta.text
    return {"X-API-Key": resposta.json()["api_key"]}


async def _trilha(sessao_db, *acoes: str) -> list[tuple[str, str, uuid.UUID | None]]:
    eventos = await sessao_db.scalars(
        select(AuditoriaEvento)
        .where(AuditoriaEvento.acao.in_(acoes))
        .order_by(AuditoriaEvento.seq)
        .execution_options(populate_existing=True)
    )
    return [(e.acao, e.ator, e.consumidor_id) for e in eventos]


async def _so_cortar(cenario: dict, *, vinculos: bool = False) -> None:
    """A primeira parte da revogação, confirmada, com o processo caindo antes de registrar."""
    async with obter_sessionmaker()() as sessao:
        await service.revogar_acesso(
            sessao, _id(cenario), ator="primeiro-operador", encerrar_vinculos=vinculos
        )
        await sessao.commit()


class TestNaoEsperaQuemGrava:
    """O mesmo defeito sem depender de volume: uma transação aberta que só gravou linha da empresa."""

    @pytest.mark.parametrize("o_que", ["acesso", "adicional", "vinculo"])
    async def test_revoga_com_a_gravacao_aberta(self, cliente, cenario, o_que) -> None:
        tenant = cenario["tenant"]
        adicional = await _adicional(cliente, cenario, "leitura")
        vinculo = await _vinculado(cliente, cenario, "leitura")
        revogar, cortadas = {
            "acesso": (
                _revogar_acesso(cliente, tenant["id"], encerrar_vinculos=True),
                [tenant, adicional, vinculo],
            ),
            "adicional": (
                lambda: cliente.delete(
                    f"/v1/consumidor/tenants/{tenant['id']}/chaves/{adicional['id']}",
                    headers=cenario["dono"]["cab"],
                ),
                [adicional],
            ),
            "vinculo": (
                lambda: cliente.delete(f"/v1/me/vinculos/{vinculo['id']}", headers=tenant["cab"]),
                [vinculo],
            ),
        }[o_que]
        async with obter_sessionmaker()() as gravando:
            # A trava da chave estrangeira de quem grava linha da empresa ou exportação do vínculo.
            for referida in (Tenant.id, VinculoConsumidor.id):
                await gravando.execute(select(referida).with_for_update(read=True, key_share=True))
            resposta = await asyncio.wait_for(revogar(), TETO_S)
            assert resposta.status_code == 200, resposta.text
            assert [await _le(cliente, c["cab"]) for c in cortadas] == [401] * len(cortadas)
            await gravando.rollback()


class TestRegistroDepoisDoCorte:
    async def test_a_trilha_parada_nao_segura_o_corte_e_repetir_completa(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        monkeypatch.setattr(banco, "ESPERA_DA_TRILHA_MS", 500)
        tenant = cenario["tenant"]
        adicional = await _adicional(cliente, cenario, "leitura")
        vinculo = await _vinculado(cliente, cenario, "leitura")
        todas = [tenant["cab"], adicional["cab"], vinculo["cab"]]
        revogar = _revogar_acesso(cliente, tenant["id"], encerrar_vinculos=True)
        acoes = ("tenant.chave.revogar", "tenant.revogar_chave", "vinculo.revogar")
        async with obter_sessionmaker()() as gravando:
            parado = AuditoriaEvento(
                tenant_id=_id(cenario), acao="teste", recurso_tipo="tenant", ator="teste"
            )
            await auditoria_cadeia.encadear(gravando, parado)
            feito = (await asyncio.wait_for(revogar(), TETO_S)).json()
            assert feito["registro_pendente"] is True
            assert (feito["chaves_encerradas"], len(feito["vinculos_encerrados"])) == (1, 1)
            assert [await _le(cliente, cab) for cab in todas] == [401] * 3
            await gravando.rollback()
        assert await _trilha(sessao_db, *acoes) == []

        for _ in range(2):
            feito = (await revogar()).json()
            assert feito["registro_pendente"] is False
            assert (feito["chaves_encerradas"], feito["vinculos_encerrados"]) == (0, [])
        await sessao_db.rollback()
        assert await _trilha(sessao_db, *acoes) == [(acao, "admin", None) for acao in acoes]

    async def test_repetir_registra_com_o_autor_da_primeira(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _so_cortar(cenario)
        assert await _le(cliente, cenario["tenant"]["cab"]) == 401
        assert (await _revogar_acesso(cliente, cenario["tenant"]["id"])()).status_code == 200
        assert await _trilha(sessao_db, "tenant.revogar_chave") == [
            ("tenant.revogar_chave", "primeiro-operador", None)
        ]
        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "tenant.revogar_chave")
        )
        revogada_em = await sessao_db.scalar(
            select(Tenant.api_key_revogada_em).where(Tenant.id == _id(cenario))
        )
        assert evento.detalhe["revogada_em"][:19] == revogada_em.isoformat()[:19]

    async def test_chave_nova_com_o_registro_pendente(self, cliente, sessao_db, cenario) -> None:
        """A chave nova vale, nenhuma antiga volta e o registro entra antes dela, uma vez, com o autor de quem revogou."""
        adicional = await _adicional(cliente, cenario, "leitura")
        vinculo = await _vinculado(cliente, cenario, "leitura")
        await _so_cortar(cenario, vinculos=True)
        with contexto.usando(uuid.UUID(cenario["dono"]["id"]), _id(cenario)):
            nova = await _emitir_chave(cliente, cenario)
        assert await revogacao.registrar_a_parte(_id(cenario)), "a segunda parte, atrasada"
        antigas = [cenario["tenant"]["cab"], adicional["cab"], vinculo["cab"]]
        assert [await _le(cliente, cab) for cab in [nova, *antigas]] == [200, 401, 401, 401]
        eventos = await _trilha(
            sessao_db,
            "tenant.chave.revogar",
            "tenant.revogar_chave",
            "vinculo.revogar",
            "tenant.emitir_chave",
        )
        assert [(acao, ator) for acao, ator, _ in eventos] == [
            ("tenant.chave.revogar", "primeiro-operador"),
            ("tenant.revogar_chave", "primeiro-operador"),
            ("vinculo.revogar", "primeiro-operador"),
            ("tenant.emitir_chave", "admin"),
        ]
        assert [consumidor for _, _, consumidor in eventos[:3]] == [None] * 3

    async def test_revogacoes_e_emissao_simultaneas(self, cliente, sessao_db, cenario) -> None:
        revogar = _revogar_acesso(cliente, cenario["tenant"]["id"])
        for rodada in range(6):
            antiga = await _emitir_chave(cliente, cenario)
            nova, *feitos = await asyncio.gather(
                _emitir_chave(cliente, cenario), *(revogar() for _ in range(4))
            )
            assert {r.status_code for r in feitos} == {200}
            assert {r.json()["registro_pendente"] for r in feitos} == {False}
            assert await _le(cliente, antiga) == 401
            # Um registro por corte: a emissão no meio faz a seguinte ser outra revogação, da chave nova.
            cortes = await _trilha(sessao_db, "tenant.emitir_chave", "tenant.revogar_chave")
            seguidas = [
                a for a, b in itertools.pairwise(cortes) if a[0] == b[0] != "tenant.emitir_chave"
            ]
            assert seguidas == [], rodada
            viva = cortes[-1][0] == "tenant.emitir_chave"
            assert await _le(cliente, nova) == (200 if viva else 401)
            await sessao_db.rollback()

    async def test_o_mcp_recusa_como_as_rotas(self, cliente, cenario) -> None:
        adicional = await _adicional(cliente, cenario, "leitura")
        vinculo = await _vinculado(cliente, cenario, "leitura")
        corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        todas = [cenario["tenant"]["cab"], adicional["cab"], vinculo["cab"]]
        antes = [await cliente.post("/mcp", json=corpo, headers=cab) for cab in todas]
        await _so_cortar(cenario, vinculos=True)
        depois = [await cliente.post("/mcp", json=corpo, headers=cab) for cab in todas]
        assert [r.status_code for r in antes] == [200] * 3
        assert [r.status_code for r in depois] == [401] * 3


class ComLotes:
    async def _lote(self, cliente, cab: dict, linhas: int = 1) -> str:
        corpo = "".join(f"lote-{uuid.uuid4().hex},10.00,Servico,,,\n" for _ in range(linhas))
        csv = "idempotency_key,valor,descricao,competencia,tomador_nome,tomador_documento\n" + corpo
        resposta = await cliente.post(
            "/v1/lotes", files={"arquivo": ("l.csv", csv.encode(), "text/csv")}, headers=cab
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["id"]


class TestLoteNaFila(ComLotes):
    """O lote é emissão feita depois, pelo worker: cortado o acesso, a linha que falta não vira nota."""

    @pytest.mark.parametrize("encerrar", [True, False])
    async def test_por_processar(self, cliente, sessao_db, cenario, encerrar) -> None:
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        vinculo = await _vinculado(cliente, cenario, "leitura", "emissao")
        vizinha = await criar_tenant(cliente, cenario["dono"])
        da_empresa = await self._lote(cliente, tenant["cab"])
        do_vinculo = await self._lote(cliente, vinculo["cab"])
        da_vizinha = await self._lote(cliente, vizinha["cab"])

        feito = await _revogar_acesso(cliente, tenant["id"], encerrar_vinculos=encerrar)()
        assert feito.json()["lotes_interrompidos"] == (2 if encerrar else 1)
        await _emitir_chave(cliente, cenario)

        assert "0 sucesso, 1 falha" in await worker.processar_lote({}, da_empresa)
        esperado = "0 sucesso, 1 falha" if encerrar else "1 sucesso, 0 falha"
        assert esperado in await worker.processar_lote({}, do_vinculo)
        lote = await sessao_db.get_one(BatchJob, uuid.UUID(da_empresa))
        assert (lote.status.value, lote.erro) == ("failed", ACESSO_REVOGADO)
        assert lote.relatorio[0]["erro"] == ACESSO_REVOGADO
        intacto = await sessao_db.get_one(BatchJob, uuid.UUID(da_vizinha))
        assert (intacto.status.value, intacto.erro) == ("pending", None)

    async def test_no_meio(self, cliente, sessao_db, cenario, monkeypatch) -> None:
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"], linhas=3)
        monkeypatch.setattr(emissao_nfse, "emitir", _emitir_e(lambda: _so_cortar(cenario)))
        assert "1 sucesso, 2 falha" in await worker.processar_lote({}, lote)
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(lote))
        assert gravado.status.value == "failed" and gravado.erro == ACESSO_REVOGADO
        assert [linha["status"] for linha in gravado.relatorio] == [
            "autorizado",
            "ignorada",
            "ignorada",
        ]

    async def test_ao_mesmo_tempo_que_o_worker_comeca(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """A interrupção que chega entre ler e gravar a situação espera, e não é apagada por ela."""
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"], linhas=2)
        ler, conferir = AsyncSession.refresh, lotes._motivo_da_parada
        cortes: list[asyncio.Task[None]] = []

        async def ler_e_cortar(*args: Any, **nomeados: Any) -> None:
            await ler(*args, **nomeados)
            if not cortes:
                cortes.append(asyncio.create_task(_so_cortar(cenario)))
                await asyncio.sleep(0.5)

        async def cortado(*args: Any) -> str | None:
            await cortes[0]
            return await conferir(*args)

        monkeypatch.setattr(AsyncSession, "refresh", ler_e_cortar)
        monkeypatch.setattr(lotes, "_motivo_da_parada", cortado)
        assert "0 sucesso, 2 falha" in await worker.processar_lote({}, lote)

    async def test_na_ultima_linha_nao_diz_que_faltou(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"])
        monkeypatch.setattr(emissao_nfse, "emitir", _emitir_e(lambda: _so_cortar(cenario)))
        assert "1 sucesso, 0 falha" in await worker.processar_lote({}, lote)
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(lote))
        assert (gravado.status.value, gravado.erro) == ("completed", None)

    async def test_reexecutado_depois_de_cair_diz_o_que_virou_nota(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """O worker cai na terceira linha, a empresa perde o acesso e o lote roda de novo: as duas notas não viram "não emitida"."""
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"], linhas=4)
        vez = itertools.count(1)

        async def cair_na_terceira() -> None:
            if next(vez) == 2:
                raise asyncio.CancelledError

        with monkeypatch.context() as caindo:
            caindo.setattr(emissao_nfse, "emitir", _emitir_e(cair_na_terceira))
            with pytest.raises(asyncio.CancelledError):
                await worker.processar_lote({}, lote)
        notas = list(await sessao_db.scalars(select(Invoice).order_by(Invoice.created_at)))
        assert [nota.status.value for nota in notas] == ["authorized", "authorized"]
        # A segunda ficou por concluir: foi ao autorizador, e ninguém sabe o desfecho.
        notas[1].status = StatusFatura.PROCESSANDO
        # Outra empresa tem nota com a chave de idempotência da terceira linha: não é desta.
        terceira = (await sessao_db.get_one(BatchJob, uuid.UUID(lote))).relatorio[2]
        vizinha = await criar_tenant(cliente, cenario["dono"])
        sessao_db.add(
            Invoice(
                tenant_id=uuid.UUID(vizinha["id"]),
                idempotency_key=terceira["idempotency_key"],
                status=StatusFatura.AUTORIZADA,
                valor_servico="10.00",
                descricao_servico="Servico",
                competencia="2026-12",
            )
        )
        await sessao_db.commit()
        await _so_cortar(cenario)

        assert "1 sucesso, 3 falha" in await worker.processar_lote({}, lote)
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(lote))
        linhas = gravado.relatorio
        assert [linha["status"] for linha in linhas] == [
            "ja_existia",
            "ignorada",
            "ignorada",
            "ignorada",
        ]
        assert [linha.get("invoice_id") for linha in linhas] == [
            *(str(nota.id) for nota in notas),
            None,
            None,
        ]
        assert linhas[1]["situacao"] == "processing" and linhas[1]["erro"] == NOTA_SEM_DESFECHO
        assert [linha["erro"] for linha in linhas[2:]] == [ACESSO_REVOGADO] * 2
        assert gravado.status.value == "failed"
        assert len(list(await sessao_db.scalars(select(Invoice.id)))) == 3

    async def test_finalizado_nao_se_refaz(self, cliente, sessao_db, cenario) -> None:
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"], linhas=2)
        assert "2 sucesso" in await worker.processar_lote({}, lote)
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(lote))
        antes = (gravado.relatorio, gravado.finalizado_em, gravado.status, gravado.sucesso)
        await _so_cortar(cenario)
        assert "já finalizado" in await worker.processar_lote({}, lote)
        await sessao_db.refresh(gravado)
        assert (gravado.relatorio, gravado.finalizado_em, gravado.status, gravado.sucesso) == antes
        assert len(await _trilha(sessao_db, "lote.processar")) == 1


class TestLoteDoConsumidorSuspenso(ComLotes):
    """Suspenso, o consumidor não emite pela fila o que já não emitiria com a chave na mão."""

    async def test_so_os_dele_e_reativar_nao_ressuscita(self, cliente, sessao_db, cenario) -> None:
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = await vincular(cliente, tenant, parceiro, ["leitura", "emissao"])
        da_empresa = await self._lote(cliente, tenant["cab"], linhas=2)
        do_parceiro = await self._lote(cliente, vinculo["cab"], linhas=2)

        feito = await ajustar_consumidor(cliente, parceiro, status="suspenso")
        assert (feito["status"], feito["lotes_interrompidos"]) == ("suspenso", 1)
        assert (await ajustar_consumidor(cliente, parceiro, status="suspenso"))[
            "lotes_interrompidos"
        ] == 0
        evento = await sessao_db.scalar(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.acao == "consumidor.ajustar")
            .order_by(AuditoriaEvento.seq)
            .limit(1)
        )
        assert evento.detalhe["lotes_interrompidos"] == "1"
        assert (await ajustar_consumidor(cliente, parceiro, status="ativo"))[
            "lotes_interrompidos"
        ] == 0

        assert "0 sucesso, 2 falha" in await worker.processar_lote({}, do_parceiro)
        assert "2 sucesso, 0 falha" in await worker.processar_lote({}, da_empresa)
        parado = await sessao_db.get_one(BatchJob, uuid.UUID(do_parceiro))
        assert (parado.status.value, parado.erro) == ("failed", CONSUMIDOR_SUSPENSO)
        assert [(x["status"], x["erro"]) for x in parado.relatorio] == [
            ("ignorada", CONSUMIDOR_SUSPENSO)
        ] * 2

        seguinte = await self._lote(cliente, vinculo["cab"])
        nada = await ajustar_consumidor(cliente, parceiro, status="ativo")
        cota = await ajustar_consumidor(cliente, parceiro, limite_requisicoes_por_minuto=500)
        assert (nada["lotes_interrompidos"], cota["lotes_interrompidos"]) == (0, 0)
        assert "1 sucesso" in await worker.processar_lote({}, seguinte)

    async def test_o_dono_para_em_todas_as_empresas_dele(self, cliente, sessao_db, cenario) -> None:
        """Inclusive o lote antigo, sem consumidor gravado. O do vinculado segue: o vínculo é da empresa com ele."""
        tenant = cenario["tenant"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        vinculo = await _vinculado(cliente, cenario, "leitura", "emissao")
        outra = await criar_tenant(cliente, cenario["dono"])
        alheia = await criar_tenant(cliente, await criar_consumidor(cliente, "alheio"))
        dele = [
            await self._lote(cliente, cab) for cab in (tenant["cab"], tenant["cab"], outra["cab"])
        ]
        seguem = [await self._lote(cliente, cab) for cab in (vinculo["cab"], alheia["cab"])]
        for antigo in (dele[1], seguem[1]):
            (await sessao_db.get_one(BatchJob, uuid.UUID(antigo))).consumidor_id = None
        await sessao_db.commit()

        feito = await ajustar_consumidor(cliente, cenario["dono"], status="suspenso")
        assert feito["lotes_interrompidos"] == 3
        abertos = await sessao_db.scalars(
            select(BatchJob.id).where(BatchJob.status == StatusLote.PENDENTE)
        )
        assert {str(lote) for lote in abertos} == set(seguem)
        assert "1 sucesso, 0 falha" in await worker.processar_lote({}, seguem[0])

    async def test_no_meio(self, cliente, sessao_db, cenario, monkeypatch) -> None:
        """A linha em voo termina; as outras não começam."""
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        lote = await self._lote(cliente, cenario["tenant"]["cab"], linhas=3)
        feitos: list[dict] = []

        async def suspender() -> None:
            feitos.append(await ajustar_consumidor(cliente, cenario["dono"], status="suspenso"))

        monkeypatch.setattr(emissao_nfse, "emitir", _emitir_e(suspender))
        assert "1 sucesso, 2 falha" in await worker.processar_lote({}, lote)
        assert [feito["lotes_interrompidos"] for feito in feitos] == [1]
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(lote))
        assert (gravado.status.value, gravado.erro) == ("failed", CONSUMIDOR_SUSPENSO)
        assert [x["status"] for x in gravado.relatorio] == ["autorizado", "ignorada", "ignorada"]

    @pytest.mark.parametrize("sem_consumidor", [False, True])
    async def test_lote_que_entrou_junto_com_a_suspensao(
        self, cliente, sessao_db, cenario, sem_consumidor
    ) -> None:
        """Gravado sem que a suspensão o visse: o worker não o emite, e a reativação para o que ainda está aberto."""
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        primeiro, segundo = [await self._lote(cliente, cenario["tenant"]["cab"]) for _ in range(2)]
        if sem_consumidor:
            await _mudar(BatchJob, consumidor_id=None)
        await _mudar(Consumidor, status=StatusConsumidor.SUSPENSO)
        assert "0 sucesso, 1 falha" in await worker.processar_lote({}, primeiro)
        gravado = await sessao_db.get_one(BatchJob, uuid.UUID(primeiro))
        assert (gravado.status.value, gravado.erro) == ("failed", CONSUMIDOR_SUSPENSO)
        feito = await ajustar_consumidor(cliente, cenario["dono"], status="ativo")
        assert feito["lotes_interrompidos"] == 1
        assert "0 sucesso, 1 falha" in await worker.processar_lote({}, segundo)

    async def test_reativar_enquanto_a_suspensao_grava(self, cliente, sessao_db, cenario) -> None:
        """A reativação espera e vê a suspensão: sem isso, "ativo" sobre "ativo" não gravaria nada."""
        async with obter_sessionmaker()() as suspendendo:
            await suspendendo.execute(
                update(Consumidor)
                .where(Consumidor.id == uuid.UUID(cenario["dono"]["id"]))
                .values(status=StatusConsumidor.SUSPENSO)
            )
            reativar = asyncio.create_task(
                ajustar_consumidor(cliente, cenario["dono"], status="ativo")
            )
            await asyncio.sleep(0.5)
            await suspendendo.commit()
        assert (await reativar)["status"] == "ativo"
        assert await _le(cliente, cenario["tenant"]["cab"]) == 200


def _emitir_e(depois: Callable[[], Awaitable[None]]) -> Callable[..., Awaitable[Any]]:
    """A emissão de verdade, confirmada, e algo logo depois dela."""
    original = emissao_nfse.emitir

    async def emitir(*args: Any, **nomeados: Any) -> Any:
        nota = await original(*args, **nomeados)
        await args[0].commit()
        await depois()
        return nota

    return emitir


CSV = "idempotency_key,valor,descricao,competencia,tomador_nome,tomador_documento\n" + "".join(
    f"venda-000{i},10.00,Servico,,,\n" for i in range(3)
)
CERTIFICADO = {
    "files": {"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
    "data": {"senha": SENHA.decode(), "apelido": "outro"},
}
WEBHOOK = {"json": {"url": "https://erp.example.com/webhook"}}
#: Rota, pedido e a tabela em que ele gravaria.
QUE_TRABALHAM_ANTES_DE_GRAVAR: dict[str, tuple[str, dict[str, Any], str]] = {
    "lote na fila": ("/v1/lotes", {"files": {"arquivo": ("l.csv", CSV, "text/csv")}}, "batch_jobs"),
    "lote na hora": (
        "/v1/lotes?processar_agora=true",
        {"files": {"arquivo": ("l.csv", CSV, "text/csv")}},
        "batch_jobs",
    ),
    "exportação": (
        "/v1/exportacoes",
        {"json": {"inicio": "2026-01-01T00:00:00Z", "fim": "2026-02-01T00:00:00Z"}},
        "exportacoes",
    ),
    "certificado": ("/v1/me/certificados", CERTIFICADO, "tenant_certificates"),
    "webhook": ("/v1/me/webhook", WEBHOOK, "tenants where webhook_url is not null"),
    "vínculo": (
        "/v1/me/vinculos",
        {"json": {"consumidor": "alguem", "escopos": ["leitura"]}},
        "vinculos_consumidor",
    ),
    "rotação": ("/v1/me/rotacionar-chave", {}, "tenants where api_key_revogada_em is null"),
}


def _na_autenticacao(monkeypatch, cortar: Callable[[], Awaitable[None]]) -> None:
    """O corte entra logo depois de a chave ser aceita e antes de a rota começar, uma vez."""
    original, cortes = deps.marcar_consumidor, itertools.count()

    async def marcar_e_cortar(*args: Any) -> None:
        await original(*args)
        if next(cortes) == 0:
            await cortar()

    monkeypatch.setattr(deps, "marcar_consumidor", marcar_e_cortar)


async def _entrega_que_falhou(sessao_db, cenario: dict) -> WebhookDelivery:
    entrega = WebhookDelivery(
        tenant_id=_id(cenario),
        tipo_evento="documento.estado_alterado",
        url_destino="https://erp.example.com/webhook",
        payload={},
        status=StatusWebhook.FALHOU,
        tentativas=8,
    )
    sessao_db.add(entrega)
    await sessao_db.commit()
    return entrega


class TestCorteDuranteOPedido:
    """A chave foi aceita, a plataforma cortou o acesso e só então a rota foi gravar: 401 e nada gravado."""

    @pytest.mark.parametrize("qual", QUE_TRABALHAM_ANTES_DE_GRAVAR)
    async def test_nada_fica_gravado(self, cliente, sessao_db, cenario, monkeypatch, qual) -> None:
        rota, pedido, tabela = QUE_TRABALHAM_ANTES_DE_GRAVAR[qual]
        _na_autenticacao(monkeypatch, lambda: _so_cortar(cenario))
        resposta = await asyncio.wait_for(
            cliente.post(rota, headers=cenario["tenant"]["cab"], **pedido), LACO_S
        )
        assert resposta.status_code == 401, resposta.text
        assert await sessao_db.scalar(text(f"select count(*) from {tabela}")) == 0

    @pytest.mark.parametrize("qual", ["adicional", "vinculo"])
    @pytest.mark.parametrize("corta", [True, False])
    async def test_lote_de_outra_credencial(
        self, cliente, sessao_db, cenario, monkeypatch, qual, corta
    ) -> None:
        """Cada credencial é conferida pela dela: sem cair no corte, o lote do vínculo entra e emite."""
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        criar = _adicional if qual == "adicional" else _vinculado
        cab = (await criar(cliente, cenario, "leitura", "emissao"))["cab"]
        _na_autenticacao(
            monkeypatch,
            lambda: _so_cortar(cenario, vinculos=True) if corta else asyncio.sleep(0),
        )
        rota, pedido, _ = QUE_TRABALHAM_ANTES_DE_GRAVAR["lote na hora"]
        resposta = await cliente.post(rota, headers=cab, **pedido)
        assert resposta.status_code == (401 if corta else 200), resposta.text
        notas = await sessao_db.scalar(select(func.count()).select_from(Invoice))
        assert notas == (0 if corta else 3)

    async def test_vinculo_que_a_revogacao_manteve(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        cab = (await _vinculado(cliente, cenario, "leitura", "emissao"))["cab"]
        _na_autenticacao(monkeypatch, lambda: _so_cortar(cenario))
        rota, pedido, _ = QUE_TRABALHAM_ANTES_DE_GRAVAR["lote na hora"]
        resposta = await cliente.post(rota, headers=cab, **pedido)
        assert (resposta.status_code, resposta.json()["sucesso"]) == (200, 3)

    @pytest.mark.parametrize("qual", ["certificado", "webhook", "lote na fila"])
    async def test_o_trabalho_demorado_nao_segura_quem_revoga(
        self, cliente, sessao_db, cenario, monkeypatch, qual
    ) -> None:
        """O corte entra no meio do trabalho, que não tem a empresa travada, e o resultado do trabalho é descartado."""
        modulo, nome = {
            "certificado": (conferencia, "conferir"),
            "webhook": (saida, "validar_destino_resolvido"),
            "lote na fila": (lotes, "criar"),
        }[qual]
        original = getattr(modulo, nome)

        async def demorar_e_cortar(*args: Any, **nomeados: Any) -> Any:
            feito = await original(*args, **nomeados)
            await _so_cortar(cenario)
            return feito

        monkeypatch.setattr(modulo, nome, demorar_e_cortar)
        rota, pedido, tabela = QUE_TRABALHAM_ANTES_DE_GRAVAR[qual]
        resposta = await asyncio.wait_for(
            cliente.post(rota, headers=cenario["tenant"]["cab"], **pedido), LACO_S
        )
        assert resposta.status_code == 401, resposta.text
        assert await sessao_db.scalar(text(f"select count(*) from {tabela}")) == 0

    async def test_reprocessar_entrega(self, cliente, sessao_db, cenario, monkeypatch) -> None:
        entrega = await _entrega_que_falhou(sessao_db, cenario)
        _na_autenticacao(monkeypatch, lambda: _so_cortar(cenario))
        resposta = await cliente.post(
            f"/v2/webhooks/entregas/{entrega.id}/reprocessar", headers=cenario["tenant"]["cab"]
        )
        assert resposta.status_code == 401, resposta.text
        await sessao_db.refresh(entrega)
        assert entrega.status is StatusWebhook.FALHOU

    async def test_autorizacao_do_frete_pedida_antes_do_corte(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """O retorno do OAuth chega sem chave: vale o `state`, que não atravessa o corte. O pedido depois dele vale."""
        token = frete.TokenOAuth("acesso", "renovacao", datetime.now(UTC) + timedelta(hours=1), "x")
        monkeypatch.setattr(frete, "trocar_codigo_por_token", lambda *_: token)

        async def retornar(state: str) -> int:
            rota = "/v1/fretes/oauth/callback"
            return (await cliente.get(rota, params={"code": "c", "state": state})).status_code

        async def pedir() -> str:
            tenant = await sessao_db.get_one(Tenant, _id(cenario), populate_existing=True)
            state = await frete.abrir_pedido(sessao_db, tenant)
            await sessao_db.commit()
            return state

        antes = await pedir()
        await _so_cortar(cenario)
        assert await retornar(antes) == 400
        assert await sessao_db.scalar(text("select count(*) from frete_credenciais")) == 0
        agora = time.time()
        monkeypatch.setattr(frete.time, "time", lambda: agora + 2)
        assert await retornar(await pedir()) == 400, "a chave cortada não pede mais nada"
        nova = await cliente.post(
            f"/v1/consumidor/tenants/{cenario['tenant']['id']}/rotacionar-chave",
            json={},
            headers=cenario["dono"]["cab"],
        )
        assert nova.status_code == 200, nova.text
        assert await retornar(await pedir()) == 200

    @pytest.mark.parametrize("o_que", ["criar", "trocar"])
    async def test_chave_pedida_pelo_dono_cai_com_o_corte(
        self, cliente, sessao_db, cenario, o_que
    ) -> None:
        """O pedido esperava pela trava enquanto a plataforma cortava. Mesmo com a principal já revogada e outra emitida depois."""
        base = f"/v1/consumidor/tenants/{cenario['tenant']['id']}"
        rota, corpo = {
            "criar": ("chaves", {"nome": "nova", "escopos": ["leitura"], "dias_validade": 30}),
            "trocar": ("rotacionar-chave", {}),
        }[o_que]

        async def pedir() -> Any:
            return await cliente.post(f"{base}/{rota}", json=corpo, headers=cenario["dono"]["cab"])

        for _ in range(2):
            async with obter_sessionmaker()() as cortando:
                await service.revogar_acesso(
                    cortando, _id(cenario), ator="operador", encerrar_vinculos=False
                )
                pedido = asyncio.create_task(pedir())
                await asyncio.sleep(0.5)
                assert not pedido.done(), "espera a revogação"
                await cortando.commit()
            recusado = await pedido
            assert recusado.status_code == 409, recusado.text
            assert recusado.json()["codigo"] == "REVOGACAO_SIMULTANEA"
            assert await sessao_db.scalar(text("select count(*) from chaves_tenant")) == 0
        assert (await pedir()).status_code in (200, 201), "pedida depois do corte, vale"
        assert (await _trilha(sessao_db, "tenant.revogar_chave", ACAO[o_que]))[0] == (
            "tenant.revogar_chave",
            "operador",
            None,
        ), "o corte entra na trilha antes da chave nova"

    async def test_credencial_de_vinculo_registra_antes_o_corte(
        self, cliente, sessao_db, cenario
    ) -> None:
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = await vincular(cliente, cenario["tenant"], parceiro, ["leitura"])
        await _so_cortar(cenario)
        rota = f"/v1/consumidor/vinculos/{vinculo['id']}/credencial"
        assert (await cliente.post(rota, headers=parceiro["cab"])).status_code == 200
        acoes = [
            a
            for a, _, _ in await _trilha(
                sessao_db, "tenant.revogar_chave", "vinculo.credencial.emitir"
            )
        ]
        assert acoes[-2:] == ["tenant.revogar_chave", "vinculo.credencial.emitir"]


async def _trocar_pelo_dono(cliente, cenario: dict) -> dict[str, str]:
    """O dono fica com uma principal só de leitura; a que ela substitui segue valendo por 10 minutos, sem administrar."""
    resposta = await cliente.post(
        f"/v1/consumidor/tenants/{cenario['tenant']['id']}/rotacionar-chave",
        json={"sobreposicao_segundos": 600, "escopos": ["leitura"]},
        headers=cenario["dono"]["cab"],
    )
    assert resposta.status_code == 200, resposta.text
    return {"X-API-Key": resposta.json()["api_key"]}


async def _mudar(modelo: Any, **campos: Any) -> None:
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(modelo).values(**campos))
        await outra.commit()


class TestPermissaoQueMudaDuranteOPedido:
    """A chave continua valendo, mas já não pode o que a rota pede: a reconferência responde como a entrada responderia."""

    async def _rotas(self, sessao_db, cenario) -> dict[str, tuple[str, dict[str, Any], str]]:
        entrega = await _entrega_que_falhou(sessao_db, cenario)
        reentrega = f"/v2/webhooks/entregas/{entrega.id}/reprocessar"
        pendentes = "webhook_deliveries where status = 'pending'"
        return {**QUE_TRABALHAM_ANTES_DE_GRAVAR, "reentrega": (reentrega, {}, pendentes)}

    @pytest.mark.parametrize("qual", [*QUE_TRABALHAM_ANTES_DE_GRAVAR, "reentrega"])
    async def test_principal_trocada_com_sobreposicao(
        self, cliente, sessao_db, cenario, monkeypatch, qual
    ) -> None:
        await preparar_emissao_nfse(cliente, cenario["tenant"]["cab"])
        rota, pedido, tabela = (await self._rotas(sessao_db, cenario))[qual]
        contar = text(f"select count(*) from {tabela}")
        antes = await sessao_db.scalar(contar)
        await sessao_db.commit()
        nova: list[dict[str, str]] = []

        async def trocar() -> None:
            nova.append(await _trocar_pelo_dono(cliente, cenario))

        _na_autenticacao(monkeypatch, trocar)
        antiga = cenario["tenant"]["cab"]
        no_meio = await cliente.post(rota, headers=antiga, **pedido)
        gravados = await sessao_db.scalar(contar)
        depois = await cliente.post(rota, headers=antiga, **pedido)

        opera = qual in ("lote na fila", "lote na hora", "exportação")
        assert no_meio.status_code // 100 == depois.status_code // 100 == (2 if opera else 4)
        if not opera:
            assert no_meio.status_code == 403
            assert no_meio.json()["detail"] == depois.json()["detail"]
            assert gravados == antes
        assert await _le(cliente, nova[0]) == 200
        assert await sessao_db.scalar(select(Tenant.api_key_escopos)) == ["leitura"]

    async def test_troca_e_rotacao_simultaneas(self, cliente, sessao_db, cenario) -> None:
        """Em qualquer ordem a principal termina sendo a do dono, sem a produção que ele retirou."""
        for rodada in range(25):
            emitida = await cliente.post(
                f"/v1/admin/tenants/{cenario['tenant']['id']}/chave",
                json={"escopos": ["leitura", "emissao", "producao"], "dias_validade": None},
                headers=CAB_ADMIN,
            )
            antiga = {"X-API-Key": emitida.json()["api_key"]}
            corpo = {"escopos": ["leitura", "producao"]}
            do_dono, da_antiga = await asyncio.gather(
                _trocar_pelo_dono(cliente, cenario),
                cliente.post("/v1/me/rotacionar-chave", json=corpo, headers=antiga),
            )
            assert da_antiga.status_code in (200, 401, 403), da_antiga.text
            assert await _le(cliente, do_dono) == 200, rodada
            assert await sessao_db.scalar(select(Tenant.api_key_escopos)) == ["leitura"], rodada
            await sessao_db.commit()

    @pytest.mark.parametrize(
        ("credencial", "rotas"),
        [
            ("principal", [*QUE_TRABALHAM_ANTES_DE_GRAVAR, "reentrega"]),
            ("adicional", ["lote na fila", "lote na hora", "exportação", "webhook", "reentrega"]),
            ("vinculo", ["lote na fila", "lote na hora", "exportação"]),
        ],
    )
    @pytest.mark.parametrize("o_que", ["escopo", "validade", "revogada", "consumidor", "empresa"])
    async def test_credencial_que_perde_no_meio(
        self, cliente, sessao_db, cenario, monkeypatch, credencial, rotas, o_que
    ) -> None:
        """Escopo retirado, prazo que acaba, revogação que não troca o hash, consumidor ou empresa suspensos depois de a chave ser
        aceita, em cada rota que ela alcança."""
        usada = cenario["tenant"]
        modelo: Any = Tenant
        nomes = ("api_key_escopos", "api_key_expira_em", "api_key_revogada_em")
        if credencial == "adicional":
            usada = await _adicional(cliente, cenario, "leitura", "emissao", "webhook")
            modelo, nomes = ChaveDeTenant, ("escopos", "expira_em", "revogada_em")
        elif credencial == "vinculo":
            usada = await _vinculado(cliente, cenario, "leitura", "emissao")
            modelo, nomes = VinculoConsumidor, ("escopos", "expira_em", "revogado_em")
        perde, volta, recusa = {
            "escopo": ((modelo, {nomes[0]: ["leitura"]}), None, 403),
            "validade": ((modelo, {nomes[1]: datetime.now(UTC) - timedelta(minutes=1)}), None, 401),
            "revogada": ((modelo, {nomes[2]: datetime.now(UTC)}), None, 401),
            "empresa": (
                (Tenant, {"status": StatusTenant.SUSPENSO}),
                (Tenant, {"status": StatusTenant.ATIVO}),
                403,
            ),
            "consumidor": (
                (Consumidor, {"status": StatusConsumidor.SUSPENSO}),
                (Consumidor, {"status": StatusConsumidor.ATIVO}),
                403,
            ),
        }[o_que]
        volta = volta or (
            modelo,
            {
                nomes[0]: ["leitura", "emissao", "webhook"][
                    : 3 if credencial == "adicional" else 2
                ],
                nomes[1]: datetime.now(UTC) + timedelta(days=1),
                nomes[2]: None,
            },
        )
        todas = await self._rotas(sessao_db, cenario)
        for qual in rotas:
            rota, pedido, tabela = todas[qual]
            await _mudar(volta[0], **volta[1])
            hash_antes = await sessao_db.scalar(select(Tenant.api_key_hash))
            await sessao_db.commit()
            with monkeypatch.context() as no_meio:
                _na_autenticacao(no_meio, lambda: _mudar(perde[0], **perde[1]))
                resposta = await cliente.post(rota, headers=usada["cab"], **pedido)
            assert resposta.status_code == recusa, (qual, resposta.text)
            if qual == "rotação":
                assert await sessao_db.scalar(select(Tenant.api_key_hash)) == hash_antes
            else:
                gravados = await sessao_db.scalar(text(f"select count(*) from {tabela}"))
                assert gravados == 0, qual
            await sessao_db.commit()

    async def test_consumidor_ja_lido_na_sessao_e_relido(self, sessao_db, cenario) -> None:
        """Alguém ainda segura o objeto lido na entrada: a suspensão que veio depois vale assim mesmo."""
        dono = select(Tenant.consumidor_id).where(Tenant.id == _id(cenario)).scalar_subquery()
        lido = (await sessao_db.scalars(select(Consumidor).where(Consumidor.id == dono))).one()
        await sessao_db.commit()
        await _mudar(Consumidor, status=StatusConsumidor.SUSPENSO)
        assert lido.status == StatusConsumidor.ATIVO
        with pytest.raises(deps.TenantSuspenso):
            await deps.consumidor_ativo(sessao_db, lido.id)

    async def test_vinculo_que_vira_delegado_no_meio(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """Quem passou a só exportar não manda lote."""
        usada = await _vinculado(cliente, cenario, "leitura", "emissao")
        _na_autenticacao(
            monkeypatch,
            lambda: _mudar(VinculoConsumidor, delegacao={}, escopos=["leitura", "exportacao"]),
        )
        rota, pedido, tabela = QUE_TRABALHAM_ANTES_DE_GRAVAR["lote na fila"]
        resposta = await cliente.post(rota, headers=usada["cab"], **pedido)
        assert resposta.status_code == 403 and "delegado" in resposta.json()["detail"]
        assert await sessao_db.scalar(text(f"select count(*) from {tabela}")) == 0


#: O que uma credencial `nbc_` deixa para trás: rota, corpo e o que a rota gravaria.
QUE_DEIXAM_ACESSO: dict[str, tuple[str, dict[str, Any], str]] = {
    "empresa": ("/v1/consumidor/tenants", {"slug": "nova-empresa", "nome": "Nova"}, "tenants"),
    "adicional": (
        "/v1/consumidor/tenants/{tenant}/chaves",
        {"nome": "nova", "escopos": ["leitura"], "dias_validade": 1},
        "chaves_tenant",
    ),
    "troca": (
        "/v1/consumidor/tenants/{tenant}/rotacionar-chave",
        {},
        "tenants where api_key_hash = '{hash}'",
    ),
    "vínculo": (
        "/v1/consumidor/vinculos/{vinculo}/credencial",
        {},
        "vinculos_consumidor where chave_hash is not null",
    ),
    "credencial": (
        "/v1/consumidor/credenciais",
        {"nome": "nova", "escopos": ["leitura"]},
        "credenciais_consumidor where revogada_em is null",
    ),
    "webhook": (
        "/v1/consumidor/webhook",
        WEBHOOK["json"],
        "consumidores where webhook_url is null",
    ),
}
ESCOPOS_NBC = ["leitura", "tenants", "vinculos", "credenciais", "webhooks", "chaves"]


async def _outra_nbc(cliente, consumidor: dict, nome: str = "vazada") -> dict[str, Any]:
    """Outra credencial do mesmo consumidor, dada pela plataforma."""
    resposta = await cliente.post(
        f"/v1/admin/consumidores/{consumidor['id']}/credenciais",
        json={"nome": nome, "escopos": ESCOPOS_NBC},
        headers=CAB_ADMIN,
    )
    assert resposta.status_code == 201, resposta.text
    return {"id": resposta.json()["id"], "cab": {"X-API-Key": resposta.json()["chave"]}}


class TestCredencialDeConsumidorDuranteOPedido:
    """A `nbc_` que cai depois de aceita não deixa chave, credencial nem webhook."""

    def _cair(self, monkeypatch, cair: Callable[[], Awaitable[None]]) -> None:
        original, vezes = deps_do_consumidor.marcar_consumidor, itertools.count()

        async def marcar_e_cair(*args: Any) -> None:
            await original(*args)
            if next(vezes) == 0:
                await cair()

        monkeypatch.setattr(deps_do_consumidor, "marcar_consumidor", marcar_e_cair)

    async def _pedido(self, cliente, sessao_db, cenario, qual: str) -> tuple[str, dict, Any]:
        rota, corpo, tabela = QUE_DEIXAM_ACESSO[qual]
        vizinha = await criar_tenant(cliente, await criar_consumidor(cliente, "vizinho"))
        autorizado = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": "dono", "escopos": ["leitura"]},
            headers=vizinha["cab"],
        )
        rota = rota.format(tenant=cenario["tenant"]["id"], vinculo=autorizado.json()["id"])
        atual = await sessao_db.scalar(select(Tenant.api_key_hash).where(Tenant.id == _id(cenario)))
        return rota, corpo, text(f"select count(*) from {tabela.format(hash=atual)}")

    @pytest.mark.parametrize("qual", list(QUE_DEIXAM_ACESSO))
    @pytest.mark.parametrize("como", ["revogada", "vencida", "sem escopo", "consumidor suspenso"])
    async def test_nada_fica(self, cliente, sessao_db, cenario, monkeypatch, qual, como) -> None:
        vazada = await _outra_nbc(cliente, cenario["dono"])
        rota, corpo, contar = await self._pedido(cliente, sessao_db, cenario, qual)
        desta = CredencialConsumidor.id == uuid.UUID(vazada["id"])

        async def cair() -> None:
            async with obter_sessionmaker()() as outra:
                if como == "revogada":
                    await service.revogar_credencial(
                        outra, uuid.UUID(cenario["dono"]["id"]), uuid.UUID(vazada["id"])
                    )
                elif como == "consumidor suspenso":
                    await outra.execute(update(Consumidor).values(status=StatusConsumidor.SUSPENSO))
                else:
                    campos = (
                        {"expira_em": datetime.now(UTC)} if como == "vencida" else {"escopos": []}
                    )
                    await outra.execute(update(CredencialConsumidor).where(desta).values(**campos))
                await outra.commit()

        antes = await sessao_db.scalar(contar)
        await sessao_db.commit()
        self._cair(monkeypatch, cair)
        resposta = await cliente.post(rota, json=corpo, headers=vazada["cab"])
        assert resposta.status_code == (403 if como == "sem escopo" else 401), resposta.text
        # A própria credencial revogada sai da conta das que valem.
        caiu = 1 if (qual, como) == ("credencial", "revogada") else 0
        assert await sessao_db.scalar(contar) == antes - caiu

    async def test_repetir_a_criacao_nao_repoe_a_chave(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        vazada = await _outra_nbc(cliente, cenario["dono"])
        cab = {**vazada["cab"], "Idempotency-Key": "criar-a-empresa"}
        pedir = lambda: cliente.post(  # noqa: E731
            "/v1/consumidor/tenants", json={"slug": "nova-empresa", "nome": "Nova"}, headers=cab
        )
        chave = {"X-API-Key": (await pedir()).json()["api_key"]}

        async def revogar() -> None:
            async with obter_sessionmaker()() as outra:
                await service.revogar_credencial(
                    outra, uuid.UUID(cenario["dono"]["id"]), uuid.UUID(vazada["id"])
                )
                await outra.commit()

        self._cair(monkeypatch, revogar)
        assert (await pedir()).status_code == 401
        assert await _le(cliente, chave) == 200, "a chave entregue na criação não foi trocada"

    @pytest.mark.parametrize("primeiro", ["criação", "revogação"])
    async def test_simultaneas_com_as_revogacoes(
        self, cliente, sessao_db, cenario, primeiro
    ) -> None:
        """Pedidos que deixam chave, a revogação da `nbc_` que pede e a do acesso da empresa, tudo junto, nas duas ordens: ninguém
        trava ninguém, e depois da resposta da revogação nenhuma chave nova aparece.

        A ordem vem da fila de uma trava: o primeiro já espera pelo consumidor quando os outros chegam.
        """
        base = f"/v1/consumidor/tenants/{cenario['tenant']['id']}"
        contar = text(
            "select (select count(*) from chaves_tenant) + (select count(*) from tenants)"
            " + (select count(*) from auditoria_eventos where acao = 'tenant.trocar_chave_pelo_dono')"
        )
        mestra = await _outra_nbc(cliente, cenario["dono"], "mestra")
        vazada = await _outra_nbc(cliente, cenario["dono"])
        # Já em uso: o registro do primeiro uso também espera pela trava.
        for cab in (mestra["cab"], vazada["cab"]):
            assert (await cliente.get("/v1/consumidor", headers=cab)).status_code == 200
        antes = await sessao_db.scalar(contar)
        await sessao_db.commit()
        corpo = {"nome": "nova", "escopos": ["leitura"], "dias_validade": 1}

        async def revogar() -> int:
            resposta = await cliente.delete(
                f"/v1/consumidor/credenciais/{vazada['id']}", headers=mestra["cab"]
            )
            assert resposta.status_code == 200, resposta.text
            async with obter_sessionmaker()() as outra:
                return await outra.scalar(contar)

        async def criar() -> Any:
            return await cliente.post(f"{base}/chaves", json=corpo, headers=vazada["cab"])

        async with obter_sessionmaker()() as fila:
            await service.travar_consumidor(fila, uuid.UUID(cenario["dono"]["id"]))
            na_frente = asyncio.create_task(criar() if primeiro == "criação" else revogar())
            await ate_esperar_por(fila, na_frente)
            resto = asyncio.gather(
                revogar() if primeiro == "criação" else criar(),
                _revogar_acesso(cliente, cenario["tenant"]["id"])(),
                criar(),
                cliente.post(f"{base}/rotacionar-chave", json={}, headers=vazada["cab"]),
                cliente.post(
                    "/v1/consumidor/tenants",
                    json={"slug": "nova-empresa", "nome": "Nova"},
                    headers=vazada["cab"],
                ),
            )
            await fila.commit()
        feito, (segundo, *demais) = await na_frente, await resto
        criada, visto = (feito, segundo) if primeiro == "criação" else (segundo, feito)
        situacoes = [criada.status_code, *(r.status_code for r in demais)]
        assert set(situacoes) <= {200, 201, 401, 409, 422}, situacoes
        # Depois da revogação, a recusa é dela ou a do acesso da empresa, conforme a que chega antes.
        assert criada.status_code in ({201} if primeiro == "criação" else {401, 409}), criada.text
        assert await sessao_db.scalar(contar) == visto
        assert (visto > antes) if primeiro == "criação" else (visto == antes)


ACAO = {"criar": "tenant.chave.criar", "trocar": "tenant.trocar_chave_pelo_dono"}


class TestRegistroPendenteVisivel:
    async def _pendente(self, cliente, app_teste, cenario) -> list[Any]:
        id_ = cenario["tenant"]["id"]
        app_teste.state.metricas_estado = None  # o `/metrics` guarda a contagem por 5 s
        consultas = [
            await cliente.get(
                f"/v1/consumidor/tenants/{id_}/chaves", headers=cenario["dono"]["cab"]
            ),
            await cliente.get(f"/v1/admin/tenants/{id_}/chaves", headers=CAB_ADMIN),
        ]
        metricas = (await cliente.get("/metrics")).text
        [linha] = [m for m in metricas.splitlines() if m.startswith("opennotas_revogacoes")]
        return [*(c.json()["registro_pendente"] for c in consultas), int(linha.split()[-1])]

    async def test_na_consulta_e_na_metrica(self, cliente, app_teste, cenario) -> None:
        assert await self._pendente(cliente, app_teste, cenario) == [False, False, 0]
        await _so_cortar(cenario)
        assert await self._pendente(cliente, app_teste, cenario) == [True, True, 1]
        await _revogar_acesso(cliente, cenario["tenant"]["id"])()
        assert await self._pendente(cliente, app_teste, cenario) == [False, False, 0]

    async def test_falha_qualquer_no_registro_nao_vira_erro(
        self, cliente, cenario, monkeypatch
    ) -> None:
        """O acesso já caiu: um 500 faria o operador ler o contrário."""

        async def falhar(*_: Any) -> None:
            raise RuntimeError("defeito no registro")

        monkeypatch.setattr(revogacao, "registrar_anotadas", falhar)
        resposta = await _revogar_acesso(cliente, cenario["tenant"]["id"])()
        assert (resposta.status_code, resposta.json()["registro_pendente"]) == (200, True)
        assert await _le(cliente, cenario["tenant"]["cab"]) == 401
