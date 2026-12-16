"""Acesso delegado do contador e isolamento da exportação (V7 §10.9, ADR 0025) — PostgreSQL real, sem rede.

O que se prova:

- a concessão: escopo só de leitura e exportação (API e banco), documentos, direções, janela e prazo; revogação e
  vencimento imediatos; tudo na trilha;
- o delegado não alcança nenhuma rota fora de `/v1/exportacoes` (varredura de todas as rotas com chave de tenant);
- isolamento entre tenants e entre delegados na leitura, no download, na fila, no armazenamento e no log;
- revogação (e vencimento do prazo) no meio de uma exportação.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.logging import FiltroContexto
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.enums import TipoDocumento
from app.db.models.exportacao import Exportacao, ExportacaoItem, ExportacaoParte
from app.db.session import obter_sessionmaker
from app.exportacao import processamento
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from tests.exportacao_comum import (
    baixar,
    chave,
    configuracao,
    daqui_a,
    delegar,
    documento,
    manifesto,
    montar_cenario,
    pedir,
    proc,
    processar,
    recebido,
)
from tests.test_consumidores_vinculo import _rotas_com_chave_de_tenant
from tests.test_seguranca_bola import _normalizar


@pytest.fixture
async def cenario(cliente, app_teste, sessao_db):
    dados = await montar_cenario(cliente, app_teste)
    a, b = dados["tenant_a"], dados["tenant_b"]
    sessao_db.add_all(
        [
            documento(a, TipoDocumento.NFE, chave("55", 1), xml_autorizado=proc(chave("55", 1))),
            documento(a, TipoDocumento.NFE, chave("55", 2), xml_autorizado=proc(chave("55", 2))),
            documento(a, TipoDocumento.CTE, chave("57", 3), xml_autorizado=proc(chave("57", 3))),
            recebido(a, chave("55", 4)),
            documento(b, TipoDocumento.NFE, chave("55", 9), xml_autorizado=proc(chave("55", 9))),
        ]
    )
    await sessao_db.commit()
    dados["c"] = await delegar(
        cliente,
        dados["a"],
        dados["contador_c"],
        documentos=["nfe"],
        direcoes=["emitidos"],
        inicio="2026-01-01T00:00:00-03:00",
        fim="2026-12-31T23:59:59-03:00",
        expira_em=daqui_a(30),
    )
    dados["d"] = await delegar(cliente, dados["a"], dados["contador_d"])
    return dados


async def _auditoria(sessao_db, acao: str) -> list[AuditoriaEvento]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(AuditoriaEvento)
                .where(AuditoriaEvento.acao == acao)
                .order_by(AuditoriaEvento.criado_em)
            )
        )
        .scalars()
        .all()
    )


class TestConcessao:
    async def test_concessao_registra_escopo_documentos_janela_e_prazo(
        self, cliente, sessao_db, cenario
    ) -> None:
        vinculos = (await cliente.get("/v1/me/vinculos", headers=cenario["a"]["cab"])).json()
        delegado = next(v for v in vinculos if v["id"] == cenario["c"]["id"])
        assert delegado["escopos"] == ["leitura", "exportacao"]
        assert delegado["delegacao"]["documentos"] == ["nfe"]
        assert delegado["delegacao"]["direcoes"] == ["emitidos"]
        assert delegado["delegacao"]["inicio"].startswith("2026-01-01T03:00:00")
        assert delegado["expira_em"] is not None
        trilha = await _auditoria(sessao_db, "vinculo.autorizar")
        do_c = next(e for e in trilha if e.recurso_id == cenario["c"]["id"])
        assert do_c.resultado == "delegado"
        assert do_c.detalhe["escopos"] == "exportacao,leitura"
        assert do_c.detalhe["documentos"] == "nfe" and do_c.detalhe["direcoes"] == "emitidos"
        assert "expira_em" in do_c.detalhe and "periodo_fim" in do_c.detalhe

    @pytest.mark.parametrize(
        ("escopos", "delegacao", "extra"),
        [
            (["leitura", "emissao"], True, {}),
            (["exportacao"], False, {}),
            (["leitura"], True, {"expira_em": "2020-01-01T00:00:00Z"}),
            (["leitura"], True, {"janela_invertida": True}),
        ],
    )
    async def test_concessao_invalida_e_recusada(
        self, cliente, cenario, escopos, delegacao, extra
    ) -> None:
        corpo: dict = {"consumidor": cenario["contador_d"]["slug"], "escopos": escopos}
        if delegacao:
            corpo["delegacao"] = {"documentos": ["nfe"], "direcoes": ["emitidos"]}
            if extra.pop("janela_invertida", False):
                corpo["delegacao"] |= {
                    "inicio": "2026-02-01T00:00:00Z",
                    "fim": "2026-01-01T00:00:00Z",
                }
        corpo |= extra
        resposta = await cliente.post("/v1/me/vinculos", json=corpo, headers=cenario["a"]["cab"])
        assert resposta.status_code == 422, resposta.text

    async def test_banco_recusa_escrita_no_acesso_delegado_e_exportacao_fora_dele(
        self, sessao_db, cenario
    ) -> None:
        vinculo_c = uuid.UUID(cenario["c"]["id"])
        for comando in (
            update(VinculoConsumidor)
            .where(VinculoConsumidor.id == vinculo_c)
            .values(escopos=["leitura", "emissao"]),
            update(VinculoConsumidor)
            .where(VinculoConsumidor.id == vinculo_c)
            .values(delegacao=None),
        ):
            with pytest.raises(IntegrityError):
                await sessao_db.execute(comando)
            await sessao_db.rollback()

    async def test_prazo_vencido_e_revogacao_desligam_a_credencial_na_hora(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab_c, cab_d = cenario["c"]["cab"], cenario["d"]["cab"]
        assert (await cliente.get("/v1/exportacoes", headers=cab_c)).status_code == 200
        await sessao_db.execute(
            update(VinculoConsumidor)
            .where(VinculoConsumidor.id == uuid.UUID(cenario["c"]["id"]))
            .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        assert (await cliente.get("/v1/exportacoes", headers=cab_c)).status_code == 401
        # Vencido também some do alcance do consumidor e não emite credencial nova.
        tenants = await cliente.get("/v1/consumidor/tenants", headers=cenario["contador_c"]["cab"])
        assert cenario["a"]["id"] not in {t["id"] for t in tenants.json()}
        nova = await cliente.post(
            f"/v1/consumidor/vinculos/{cenario['c']['id']}/credencial",
            headers=cenario["contador_c"]["cab"],
        )
        assert nova.status_code == 404

        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['d']['id']}", headers=cenario["a"]["cab"]
        )
        assert revogado.status_code == 200
        assert (await cliente.get("/v1/exportacoes", headers=cab_d)).status_code == 401
        trilha = await _auditoria(sessao_db, "vinculo.revogar")
        assert trilha[-1].detalhe["escopos"] == "exportacao,leitura"


class _Coletor(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.registros: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.registros.append(record)


def _preencher(molde: str) -> str:
    return re.sub(r"\{[^}]+\}", "x" * 44, molde)


class TestSoLeituraEExportacao:
    async def test_delegado_nao_alcanca_nenhuma_rota_fora_da_exportacao(
        self, cliente, cenario
    ) -> None:
        """Varredura de toda rota com chave de tenant: o acesso delegado recebe 403 em todas, menos as de
        exportação. Cobre emitir, cancelar, transmitir, ver certificado, CSC, credencial e documento avulso."""
        cab = cenario["c"]["cab"]
        rotas = sorted(r for r in _rotas_com_chave_de_tenant() if "/v1/exportacoes" not in r)
        assert len(rotas) > 100
        abertas = []
        for rota in rotas:
            metodo, molde = rota.split(" ", 1)
            resposta = await cliente.request(metodo, _preencher(molde), headers=cab)
            corpo = (
                resposta.json() if resposta.headers.get("content-type", "").endswith("json") else {}
            )
            if resposta.status_code != 403 or corpo.get("codigo") != "ESCOPO_INSUFICIENTE":
                abertas.append(f"{rota} -> {resposta.status_code}")
        assert not abertas, "rota aberta ao acesso delegado: " + ", ".join(abertas)

    async def test_delegado_so_de_leitura_nao_pede_exportacao(
        self, cliente, sessao_db, cenario
    ) -> None:
        await cliente.delete(f"/v1/me/vinculos/{cenario['d']['id']}", headers=cenario["a"]["cab"])
        leitor = await delegar(cliente, cenario["a"], cenario["contador_d"], escopos=["leitura"])
        assert (await cliente.get("/v1/exportacoes", headers=leitor["cab"])).status_code == 200
        pedido = await pedir(cliente, leitor["cab"])
        assert pedido.status_code == 403 and pedido.json()["codigo"] == "ESCOPO_INSUFICIENTE"

    @pytest.mark.parametrize(
        "campos",
        [
            {"documentos": ["cte"]},
            {"direcoes": ["recebidos"]},
            {"inicio": "2025-12-31T00:00:00-03:00"},
            {"fim": "2027-01-01T05:00:00-03:00"},
        ],
    )
    async def test_pedido_fora_da_delegacao_e_recusado(
        self, cliente, sessao_db, cenario, campos
    ) -> None:
        resposta = await pedir(cliente, cenario["c"]["cab"], **campos)
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "EXPORTACAO_FORA_DA_DELEGACAO"
        assert await sessao_db.scalar(select(func.count()).select_from(Exportacao)) == 0


class TestIsolamento:
    async def test_leitura_download_fila_armazenamento_e_trilha(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab_a, cab_b, cab_c, cab_d = (
            cenario["a"]["cab"],
            cenario["b"]["cab"],
            cenario["c"]["cab"],
            cenario["d"]["cab"],
        )
        do_c = await pedir(cliente, cab_c)
        assert do_c.status_code == 201, do_c.text
        assert do_c.json()["documentos"] == ["nfe"] and do_c.json()["acesso_delegado"] is True
        do_dono = await pedir(cliente, cab_a, documentos=["cte"])
        de_b = await pedir(cliente, cab_b)
        ids = {"c": do_c.json()["id"], "dono": do_dono.json()["id"], "b": de_b.json()["id"]}

        destino = _Coletor()
        registros = destino.registros
        destino.addFilter(FiltroContexto())
        logger = logging.getLogger("app.exportacao.processamento")
        logger.addHandler(destino)
        anterior = logger.level
        logger.setLevel(logging.INFO)
        try:
            # Limite padrão de 2 ativas por tenant: o pedido de B é do outro tenant e entra.
            assert len(await processar()) == 3
        finally:
            logger.removeHandler(destino)
            logger.setLevel(anterior)

        # Fila: o ZIP do contador só tem o que a delegação cobre, do tenant A.
        arquivo, _, _ = await baixar(cliente, cab_c, ids["c"])
        itens = manifesto(arquivo)["itens"]
        assert {(i["documento"], i["direcao"]) for i in itens} == {("nfe", "emitidos")}
        assert {i["chave"] for i in itens} == {chave("55", 1), chave("55", 2)}

        # Leitura e download: o outro delegado e o outro tenant recebem o mesmo que para id inexistente.
        inexistente = str(uuid.uuid4())
        for cab in (cab_d, cab_b):
            for sufixo in ("", "/arquivo"):
                alheio = await cliente.get(f"/v1/exportacoes/{ids['c']}{sufixo}", headers=cab)
                nada = await cliente.get(f"/v1/exportacoes/{inexistente}{sufixo}", headers=cab)
                assert alheio.status_code == nada.status_code == 404
                assert _normalizar(alheio.text, ids["c"], inexistente) == _normalizar(
                    nada.text, ids["c"], inexistente
                )
            assert (
                await cliente.delete(f"/v1/exportacoes/{ids['c']}", headers=cab)
            ).status_code == 404
        # O contador não vê o pedido do dono; o dono vê o do contador (os dados são dele).
        assert (
            await cliente.get(f"/v1/exportacoes/{ids['dono']}", headers=cab_c)
        ).status_code == 404
        assert [e["id"] for e in (await cliente.get("/v1/exportacoes", headers=cab_c)).json()] == [
            ids["c"]
        ]
        assert [e["id"] for e in (await cliente.get("/v1/exportacoes", headers=cab_d)).json()] == []
        do_dono_lista = {
            e["id"] for e in (await cliente.get("/v1/exportacoes", headers=cab_a)).json()
        }
        assert do_dono_lista == {ids["c"], ids["dono"]}
        assert (await baixar(cliente, cab_a, ids["c"]))[1] == (
            await baixar(cliente, cab_c, ids["c"])
        )[1]

        # Armazenamento: partes e itens carregam o tenant do pedido.
        for modelo in (ExportacaoParte, ExportacaoItem):
            linhas = (
                await sessao_db.execute(select(modelo.exportacao_id, modelo.tenant_id).distinct())
            ).all()
            dono_de = {str(e): t for e, t in linhas}
            assert dono_de[ids["c"]] == dono_de[ids["dono"]] == cenario["tenant_a"]
            assert dono_de[ids["b"]] == cenario["tenant_b"]

        # Log: as linhas do processamento levam o consumidor e o tenant de quem pediu.
        concluidas = [r for r in registros if r.getMessage() == "exportacao_concluida"]
        por_pedido = {
            getattr(r, "exportacao_id", None): (
                getattr(r, "consumidor_id", None),
                getattr(r, "tenant_id", None),
            )
            for r in concluidas
        }
        assert por_pedido[ids["c"]] == (cenario["contador_c"]["id"], cenario["a"]["id"])
        assert por_pedido[ids["dono"]] == (cenario["dono"]["id"], cenario["a"]["id"])
        assert por_pedido[ids["b"]] == (cenario["dono"]["id"], cenario["b"]["id"])

        # Trilha: concessão, pedido, conclusão e download atribuídos ao contador.
        contador_c = uuid.UUID(cenario["contador_c"]["id"])
        # O pedido guarda quem pediu (`consumidor_de_origem`: o consumidor da autenticação da requisição).
        sessao_db.expire_all()
        atribuidos = dict(
            (await sessao_db.execute(select(Exportacao.id, Exportacao.consumidor_id))).all()
        )
        assert atribuidos[uuid.UUID(ids["c"])] == contador_c
        assert atribuidos[uuid.UUID(ids["dono"])] == uuid.UUID(cenario["dono"]["id"])
        for acao in ("exportacao.solicitar", "exportacao.concluir"):
            eventos = [e for e in await _auditoria(sessao_db, acao) if e.recurso_id == ids["c"]]
            assert eventos and all(e.consumidor_id == contador_c for e in eventos), acao
        # O ZIP do contador foi baixado por ele e pelo dono: cada download com quem baixou.
        baixados = [
            e for e in await _auditoria(sessao_db, "exportacao.baixar") if e.recurso_id == ids["c"]
        ]
        assert sorted(str(e.consumidor_id) for e in baixados) == sorted(
            [cenario["contador_c"]["id"], cenario["contador_c"]["id"], cenario["dono"]["id"]]
        )
        concluir = next(
            e
            for e in await _auditoria(sessao_db, "exportacao.concluir")
            if e.recurso_id == ids["c"]
        )
        assert concluir.detalhe["itens"] == "2" and len(concluir.detalhe["sha256"]) == 64


class TestRevogacaoNoMeio:
    async def _pegar(self, cliente, cenario) -> processamento.Pedido:
        assert (await pedir(cliente, cenario["c"]["cab"])).status_code == 201
        async with obter_sessionmaker()() as sessao:
            pedido = await processamento.pegar_proximo(sessao, configuracao())
        assert pedido is not None
        return pedido

    async def _estado(self, sessao_db) -> tuple[str, str | None, int, int]:
        sessao_db.expire_all()
        exportacao = await sessao_db.scalar(select(Exportacao))
        partes = await sessao_db.scalar(select(func.count()).select_from(ExportacaoParte))
        itens = await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem))
        return exportacao.estado, exportacao.erro, partes, itens

    async def test_revogar_durante_a_montagem_cancela_e_apaga_a_copia(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        monkeypatch.setattr(processamento, "PAGINA", 1)
        pedido = await self._pegar(cliente, cenario)
        original = processamento._ler_fontes
        chamadas = 0

        async def ler_e_revogar(sessao, tenant_id, itens):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 1:
                # O tenant revoga enquanto o worker já escreveu a primeira parte do ZIP.
                revogado = await cliente.delete(
                    f"/v1/me/vinculos/{cenario['c']['id']}", headers=cenario["a"]["cab"]
                )
                assert revogado.status_code == 200
            return await original(sessao, tenant_id, itens)

        monkeypatch.setattr(processamento, "_ler_fontes", ler_e_revogar)
        async with obter_sessionmaker()() as sessao:
            assert await processamento.processar(sessao, pedido, configuracao()) == "encerrada"
        estado, erro, partes, itens = await self._estado(sessao_db)
        assert (estado, partes, itens) == ("cancelada", 0, 0)
        assert "revogado" in (erro or "")
        interrompida = await _auditoria(sessao_db, "exportacao.interromper")
        assert interrompida[-1].consumidor_id == uuid.UUID(cenario["contador_c"]["id"])
        # A credencial já não vale para ver o desfecho; o dono vê.
        assert (
            await cliente.get("/v1/exportacoes", headers=cenario["c"]["cab"])
        ).status_code == 401
        lista = (await cliente.get("/v1/exportacoes", headers=cenario["a"]["cab"])).json()
        assert lista[0]["estado"] == "cancelada"

    async def test_prazo_vencido_durante_a_coleta_cancela(
        self, cliente, sessao_db, cenario
    ) -> None:
        pedido = await self._pegar(cliente, cenario)
        await sessao_db.execute(
            update(VinculoConsumidor)
            .where(VinculoConsumidor.id == uuid.UUID(cenario["c"]["id"]))
            .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.processar(sessao, pedido, configuracao()) == "encerrada"
        estado, _, partes, itens = await self._estado(sessao_db)
        assert (estado, partes, itens) == ("cancelada", 0, 0)

    async def test_revogado_depois_de_pronto_nao_baixa(self, cliente, sessao_db, cenario) -> None:
        pedido = await pedir(cliente, cenario["c"]["cab"])
        await processar()
        await cliente.delete(f"/v1/me/vinculos/{cenario['c']['id']}", headers=cenario["a"]["cab"])
        download = await cliente.get(
            f"/v1/exportacoes/{pedido.json()['id']}/arquivo", headers=cenario["c"]["cab"]
        )
        assert download.status_code == 401
        # A trilha guarda quem consumiu o quê até a revogação.
        assert (
            await sessao_db.scalar(
                text("select count(*) from auditoria_eventos where acao = 'vinculo.revogar'")
            )
            == 1
        )


class TestVinculoSemDelegacaoNaoMuda:
    async def test_vinculo_com_recebidos_sem_delegacao_mantem_as_rotas_de_antes(
        self, cliente, app_teste, cenario
    ) -> None:
        """A lista de permissão vale só para vínculo **com** `delegacao`. Um vínculo comum (`leitura` e `recebidos`)
        continua com as rotas que já tinha: nenhuma delas responde com a recusa do acesso delegado."""
        from tests.consumidor_comum import criar_consumidor, vincular

        produto = await criar_consumidor(cliente, f"exp-r-{uuid.uuid4().hex[:6]}")
        cab = (await vincular(cliente, cenario["a"], produto, ["leitura", "recebidos"]))["cab"]

        assert (await cliente.get("/v2/recebidos", headers=cab)).status_code == 200
        assert (await cliente.get("/v1/exportacoes", headers=cab)).status_code == 200
        for metodo, caminho, corpo in (
            ("POST", "/v2/recebidos/sincronizar", {}),
            ("POST", f"/v1/nfe/{chave('55', 4)}/manifestar", {"tipo": "210210"}),
            ("POST", f"/v2/recebidos/{chave('55', 4)}/manifestacao", {"tipo": "ciencia"}),
        ):
            resposta = await cliente.request(metodo, caminho, json=corpo, headers=cab)
            assert resposta.json().get("codigo") != "ESCOPO_INSUFICIENTE", (caminho, resposta.text)
        # O que já era recusado continua: administração do tenant e escrita fora do escopo.
        assert (await cliente.get("/v1/me", headers=cab)).status_code == 403
        assert (await pedir(cliente, cab)).json()["codigo"] == "ESCOPO_INSUFICIENTE"

        recusa_delegada = "acesso delegado só lê e exporta"
        for rota in sorted(_rotas_com_chave_de_tenant()):
            metodo, molde = rota.split(" ", 1)
            resposta = await cliente.request(metodo, _preencher(molde), headers=cab)
            assert recusa_delegada not in resposta.text, rota
