"""Revogar com a própria credencial gravando sem parar: o corte é imediato e nada iniciado depois da resposta passa.

Os clientes gravam em laço, e não numa rajada: a rajada acaba e deixa a revogação entrar mesmo quando ela espera por todos.
O corte vem antes do registro na trilha: aqui também está o que acontece quando o registro atrasa, cai ou se repete.
"""

from __future__ import annotations

import asyncio
import itertools
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from statistics import median
from typing import Any

import pytest
from app.batches import service as lotes
from app.batches.service import ACESSO_REVOGADO
from app.catalogo import UFS
from app.consumidores import contexto, service
from app.core import auditoria_cadeia
from app.db import session as banco
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.ops import BatchJob
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse import servico as emissao_nfse
from app.tenants import revogacao
from app.worker import main as worker
from sqlalchemy import select, text

from tests import dce_comum
from tests.consumidor_comum import (
    CAB_ADMIN,
    CORPO_NFSE,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)

#: Folga para máquina carregada: o último 401 espera a gravação que o cliente já tinha em curso. Com a revogação à espera de quem
#: grava, o laço dos clientes (`LACO_S`) acaba antes dela.
TETO_S = 5.0
LACO_S = 15.0
Gravar = Callable[[int], Awaitable[Any]]


@dataclass
class Carga:
    """`aceitos` guarda o início de cada gravação aceita; `recusa`, quando cada cliente ouviu o primeiro 401."""

    aceitos: list[float] = field(default_factory=list)
    duracoes: list[float] = field(default_factory=list)
    recusa: list[float] = field(default_factory=list)
    estranhos: list[str] = field(default_factory=list)

    async def _cliente(self, gravar: Gravar, qual: int, fim: float) -> None:
        while time.monotonic() < fim:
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
        """Aquece, revoga e devolve a resposta. Os clientes param no primeiro 401 ou em `LACO_S`."""
        fim = time.monotonic() + LACO_S
        tarefas = [asyncio.create_task(self._cliente(gravar, i, fim)) for i in range(clientes)]
        while len(self.aceitos) < 2 * clientes:
            await asyncio.sleep(0.01)
        pedido = time.monotonic()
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
        assert max(self.recusa) - pedido < TETO_S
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


class TestLoteNaFila:
    """O lote é emissão feita depois, pelo worker: cortado o acesso, a linha que falta não vira nota."""

    async def _lote(self, cliente, cab: dict, linhas: int = 1) -> str:
        corpo = "".join(f"lote-{uuid.uuid4().hex},10.00,Servico,,,\n" for _ in range(linhas))
        csv = "idempotency_key,valor,descricao,competencia,tomador_nome,tomador_documento\n" + corpo
        resposta = await cliente.post(
            "/v1/lotes", files={"arquivo": ("l.csv", csv.encode(), "text/csv")}, headers=cab
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["id"]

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
        original = emissao_nfse.emitir

        async def emitir_e_cortar(*args: Any, **nomeados: Any) -> Any:
            nota = await original(*args, **nomeados)
            await args[0].commit()
            await _so_cortar(cenario)
            return nota

        monkeypatch.setattr(emissao_nfse, "emitir", emitir_e_cortar)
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
        original = lotes._interrompido
        cortes: list[asyncio.Task[None]] = []

        async def ler_e_cortar(*args: Any, **nomeados: Any) -> bool:
            lido = await original(*args, **nomeados)
            if not cortes:
                cortes.append(asyncio.create_task(_so_cortar(cenario)))
                await asyncio.sleep(0.5)
            else:
                await cortes[0]
                lido = await original(*args, **nomeados)
            return lido

        monkeypatch.setattr(lotes, "_interrompido", ler_e_cortar)
        assert "0 sucesso, 2 falha" in await worker.processar_lote({}, lote)
