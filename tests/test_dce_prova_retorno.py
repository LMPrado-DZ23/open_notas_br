"""Só vale como prova o retorno válido no XSD, com a chave, o ambiente, o tipo, a sequência e o protocolo desta DC-e.

Rota real (`/v1`, `/v2` e contingência), PostgreSQL real e transporte falso. A duplicidade do evento (573) e a consulta
101 sem o evento com prova não são cancelamento; o 217 registra que a DC-e não consta, salvo com a emissão em voo.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento

from tests import dce_comum as c
from tests import test_dce_v2 as v2
from tests.disputa import gravar
from tests.test_dce_regras_comuns import (
    JUSTIFICATIVA,
    SEGREDO,
    autorizada_v2,
    cair,
    emitir,
    evento_v2,
    mudar,
    post,
    responder,
    unico,
)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


def _rota_do_evento(referencia: str, idempotencia: str = "cancel-0001") -> str:
    return f"/v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar"


async def _sem_confirmacao(cliente, tenant, transporte_falso) -> str:
    cair(transporte_falso)
    assert (await emitir(cliente, tenant)).status_code == 504
    return (await unico(FiscalDocument)).chave


class TestDuplicidadeSemProva:
    async def test_v2_573_fica_incerto_e_a_reconsulta_do_evento_traz_a_prova(
        self, cliente, tenant, transporte_falso
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        responder(
            transporte_falso,
            lambda _c: c.ret_evento(chave, cstat="573", protocolo=None, chDCe=None),
        )
        duplicado = await evento_v2(cliente, tenant, referencia)
        assert duplicado.json()["estado"] == "situacao_incerta", duplicado.text
        assert (await unico(DocumentoV2)).estado == "cancelamento_pendente"

        proc = c.proc_evento((await unico(NfeEvento)).xml_evento, chave)
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101", eventos=proc))
        rota = _rota_do_evento(referencia)
        reconsultado = await post(cliente, tenant, rota)
        assert reconsultado.json()["estado"] == "registrado", reconsultado.text
        assert reconsultado.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
        assert (await unico(DocumentoV2)).estado == "cancelado"
        enviados: list[bytes] = []
        responder(transporte_falso, lambda _c: b"", enviados)
        assert (await post(cliente, tenant, rota)).json()["ja_existia"] is True
        assert enviados == [], "o evento já registrado não volta ao autorizador"

    async def test_v2_573_com_o_protocolo_do_evento_original_nao_e_aceite(
        self, cliente, tenant, transporte_falso
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _c: c.ret_evento(chave, cstat="573"))
        duplicado = await evento_v2(cliente, tenant, referencia)
        assert duplicado.json()["estado"] == "situacao_incerta", duplicado.text
        assert (await unico(NfeEvento)).proc_evento is None

    async def test_v2_reconsulta_do_evento_incerto(self, cliente, tenant, transporte_falso) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        cair(transporte_falso)
        assert (await evento_v2(cliente, tenant, referencia)).status_code == 504
        rota = _rota_do_evento(referencia)
        inexistente = await post(cliente, tenant, _rota_do_evento(referencia, "outra"))
        assert inexistente.status_code == 404, inexistente.text
        caiu = await post(cliente, tenant, rota)
        assert caiu.status_code == 504 and SEGREDO not in caiu.text

        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave))
        recente = await post(cliente, tenant, rota)
        assert recente.json()["estado"] == "situacao_incerta", "o envio pode estar em andamento"
        await mudar(EventoV2, created_at=datetime.now(UTC) - timedelta(minutes=11))
        velho = await post(cliente, tenant, rota)
        assert velho.json()["estado"] == "nao_registrado", velho.text
        # Provado não registrado, o MESMO pedido vai de novo.
        responder(transporte_falso, lambda _c: c.ret_evento(chave))
        repetido = await evento_v2(cliente, tenant, referencia)
        assert repetido.status_code == 201 and repetido.json()["estado"] == "registrado"

    async def test_v2_101_sem_o_evento_tira_o_autorizado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        cair(transporte_falso)
        await evento_v2(cliente, tenant, referencia)
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101"))
        for _ in range(2):
            incerto = await post(cliente, tenant, _rota_do_evento(referencia))
            assert incerto.json()["estado"] == "situacao_incerta"
        registro = await unico(DocumentoV2)
        # Um aviso da emissão, um do cancelamento pendente e um do 101; a segunda reconsulta não avisa de novo.
        assert (registro.estado, registro.sequencia_aviso) == ("situacao_incerta", 3)
        # Nem outro cancelamento: a DC-e já não está viva no autorizador.
        v1 = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        assert v1.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO", v1.text

    async def test_v2_reconsulta_concorrente_do_evento_devolve_o_gravado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        cair(transporte_falso)
        await evento_v2(cliente, tenant, referencia)

        async def outra_decidiu(*, url, corpo, timeout_s):
            await gravar((await unico(EventoV2)).id, EventoV2, estado="nao_registrado")
            return c.ret_cons_sit(chave)

        transporte_falso["impl"] = outra_decidiu
        resposta = await post(cliente, tenant, _rota_do_evento(referencia))
        assert resposta.json()["estado"] == "nao_registrado" and resposta.json()["ja_existia"]


class TestDuplicidadeDaEmissao:
    """451, 452 e 453 (Anexo I, B06-10 a B06-30): a DC-e pode existir no autorizador. Nem rejeição, nem autorização."""

    @pytest.mark.parametrize("cstat", ["451", "452", "453"])
    async def test_v1_fica_sem_confirmacao_e_manda_consultar(
        self, cliente, tenant, transporte_falso, cstat: str
    ) -> None:
        enviados: list[bytes] = []
        responder(
            transporte_falso,
            lambda e: c.ret_dce(c.chave_do_envio(e), cstat=cstat, com_protocolo=False),
            enviados,
        )
        emitida = (await emitir(cliente, tenant, "idem-dce-dupl")).json()
        chave = emitida["chave"]
        assert (emitida["autorizado"], emitida["sem_confirmacao"]) == (False, True), emitida
        assert emitida["cstat"] == cstat
        assert emitida["proxima_acao"] == f"POST /v1/dce/{chave}/consultar"
        assert (await unico(Invoice)).status == StatusFatura.PENDENTE
        # Repetir a mesma chave de idempotência devolve a incerteza, sem reenviar.
        assert (await emitir(cliente, tenant, "idem-dce-dupl")).json() == emitida
        assert len(enviados) == 1
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave))
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert (consulta.json()["autorizado"], consulta.json()["cstat"]) == (True, "100")
        assert (await unico(Invoice)).status == StatusFatura.AUTORIZADA

    @pytest.mark.parametrize("cstat", ["451", "452", "453"])
    async def test_v2_fica_incerta_e_a_orientacao_e_consultar(
        self, cliente, tenant, transporte_falso, cstat: str
    ) -> None:
        corpo = v2.pedido(ambiente="homologacao")
        responder(
            transporte_falso,
            lambda e: c.ret_dce(c.chave_do_envio(e), cstat=cstat, com_protocolo=False),
        )
        emitida = (await v2._emitir(cliente, tenant, corpo)).json()
        assert emitida["estado"] == "situacao_incerta", emitida
        assert emitida["rejeicao"]["cStat"] == cstat
        assert emitida["rejeicao"]["orientacao"]["classe"] == "CONSULTAR_SITUACAO"
        chave = (await unico(FiscalDocument)).chave
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave))
        rota = f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"
        consultada = (await post(cliente, tenant, rota)).json()
        assert (consultada["estado"], consultada["rejeicao"]) == ("autorizado", None)

    @pytest.mark.parametrize("cstat", ["451", "452", "453"])
    async def test_contingencia_fica_sem_confirmacao_e_manda_consultar(
        self, cliente, tenant, transporte_falso, cstat: str
    ) -> None:
        chave = (await emitir(cliente, tenant, contingencia_offline=True)).json()["chave"]
        responder(transporte_falso, lambda _c: c.ret_dce(chave, cstat=cstat, com_protocolo=False))
        resposta = await post(cliente, tenant, f"/v1/contingencia/{chave}/transmitir")
        assert resposta.json()["proxima_acao"].endswith(f"POST /v1/dce/{chave}/consultar")
        assert (await unico(DocumentoContingencia)).status == "sem_confirmacao"
        atual = (await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])).json()
        assert (atual["sem_confirmacao"], atual["cstat"]) == (True, cstat)
        assert (await unico(Invoice)).status == StatusFatura.PENDENTE


class TestConsulta:
    @pytest.mark.parametrize(
        "resposta",
        [
            lambda chave: c.ret_cons_sit(chave).replace(b"<verAplic>PR</verAplic>", b"", 1),
            lambda chave: c.ret_cons_sit(c.outra_chave(chave)),
            lambda chave: c.ret_cons_sit(chave).replace(b"<tpAmb>2", b"<tpAmb>1", 1),
        ],
        ids=["fora-do-xsd", "outra-chave", "outro-ambiente"],
    )
    async def test_consulta_que_nao_fala_desta_dce_nao_grava_nada(
        self, cliente, tenant, transporte_falso, resposta
    ) -> None:
        chave = await _sem_confirmacao(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _c: resposta(chave))
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert consulta.status_code == 504, consulta.text
        documento = await unico(FiscalDocument)
        assert (documento.codigo_status, documento.xml_autorizado) == ("SEM_CONF", None)

    async def test_status_fora_do_xsd_e_504(self, cliente, tenant, transporte_falso) -> None:
        corpo = (
            f'<retConsStatServDCe xmlns="{c.NS}" versao="1.00"><cStat>107</cStat>'
            "</retConsStatServDCe>"
        )
        responder(transporte_falso, lambda _c: c.envelope(corpo, "DCeStatusServico"))
        resposta = await cliente.get("/v1/dce/status?uf=PR", headers=tenant["cabecalho"])
        assert resposta.status_code == 504, resposta.text

    async def test_protocolo_dentro_do_involucro_da_consulta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """O `protDCe` do `retConsSitDCe` é um `xs:any`: o `TProtDCe` pode vir dentro dele."""
        chave = await _sem_confirmacao(cliente, tenant, transporte_falso)
        prot = c.prot_dce(chave).encode()
        responder(
            transporte_falso,
            lambda _c: c.ret_cons_sit(chave).replace(
                prot, b'<protDCe versao="1.00">' + prot + b"</protDCe>"
            ),
        )
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert consulta.json()["autorizado"] is True, consulta.text

    async def test_protocolo_da_consulta_fora_do_leiaute_nao_prova(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """O `xs:any` aceita qualquer conteúdo: quem decide é o `dceProc` validado no `procDCe_v1.00.xsd`."""
        chave = await _sem_confirmacao(cliente, tenant, transporte_falso)
        prot = c.prot_dce(chave).encode()
        responder(
            transporte_falso,
            lambda _c: c.ret_cons_sit(chave).replace(
                prot, prot.replace(b"<dhRecbto>2026-12-15", b"<dhRecbto>2026-13-15")
            ),
        )
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert consulta.status_code == 200, consulta.text
        assert (consulta.json()["autorizado"], consulta.json()["sem_confirmacao"]) == (False, True)

    async def test_consulta_da_cancelada_nao_troca_a_prova_do_evento(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _c: c.ret_evento(chave))
        await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        gravado = await unico(NfeEvento)
        outro = c.proc_evento(gravado.xml_evento, chave).replace(c.PROTOCOLO_EVENTO, "9" * 16)
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101", eventos=outro))
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert consulta.json()["cancelado"] is True, consulta.text
        assert (await unico(NfeEvento)).protocolo_evento == c.PROTOCOLO_EVENTO

    @pytest.mark.parametrize(
        "retorno",
        [
            {"protocolo": None},
            {"cstat": "573"},
            {"tp_amb": "1"},
            {"chDCe": None},
            {"nSeqEvento": "2"},
        ],
        ids=["sem-protocolo", "573", "outro-ambiente", "sem-chave", "outra-sequencia"],
    )
    async def test_evento_listado_que_nao_prova_o_cancelamento_e_ignorado(
        self, cliente, tenant, transporte_falso, retorno: dict
    ) -> None:
        _, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        cair(transporte_falso)
        await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        proc = c.proc_evento((await unico(NfeEvento)).xml_evento, chave, **retorno)
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101", eventos=proc))
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        corpo = consulta.json()
        assert (corpo["cancelado"], corpo["sem_confirmacao"]) == (False, True), consulta.text
        assert (await unico(NfeEvento)).proc_evento is None

    async def test_217_registra_que_nao_consta_salvo_com_a_emissao_em_voo(
        self, cliente, tenant, transporte_falso
    ) -> None:
        durante: list[str | None] = []

        async def sefaz(*, url, corpo, timeout_s):
            if b"consSitDCe" in corpo:
                chave = (await unico(FiscalDocument)).chave
                return c.ret_cons_sit(chave, cstat="217", com_protocolo=False)
            await post(cliente, tenant, f"/v1/dce/{c.chave_do_envio(corpo)}/consultar")
            durante.append((await unico(FiscalDocument)).codigo_status)
            raise TimeoutError

        transporte_falso["impl"] = sefaz
        assert (await emitir(cliente, tenant)).status_code == 504
        assert durante == ["SEM_CONF"]
        assert (await unico(Invoice)).status == StatusFatura.PENDENTE
        chave = (await unico(FiscalDocument)).chave
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert (consulta.json()["cstat"], consulta.json()["sem_confirmacao"]) == ("217", False)
        assert (await unico(Invoice)).status == StatusFatura.REJEITADA


class TestContingencia:
    async def _offline(self, cliente, tenant) -> str:
        return (await emitir(cliente, tenant, contingencia_offline=True)).json()["chave"]

    async def test_217_da_ainda_nao_transmitida_nao_muda_nada(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await self._offline(cliente, tenant)
        responder(
            transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="217", com_protocolo=False)
        )
        consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
        assert consulta.json()["cstat"] is None
        assert consulta.json()["proxima_acao"].endswith(f"{chave}/transmitir")
        assert (await unico(Invoice)).status == StatusFatura.PENDENTE

    @pytest.mark.parametrize(
        "retorno",
        [
            lambda chave: c.ret_dce(chave, protocolo=None),
            lambda chave: c.ret_dce(c.outra_chave(chave), cstat="215"),
            lambda chave: c.ret_dce(chave).replace(b"<verAplic>PR</verAplic>", b"", 1),
        ],
        ids=["100-sem-protocolo", "rejeicao-de-outra-chave", "fora-do-xsd"],
    )
    async def test_retorno_sem_prova_nao_vira_rejeicao(
        self, cliente, tenant, transporte_falso, retorno
    ) -> None:
        chave = await self._offline(cliente, tenant)
        responder(transporte_falso, lambda _c: retorno(chave))
        resposta = await post(cliente, tenant, f"/v1/contingencia/{chave}/transmitir")
        assert resposta.status_code == 504, resposta.text
        assert (await unico(DocumentoContingencia)).status == "sem_confirmacao"
        atual = await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])
        assert atual.json()["sem_confirmacao"] is True

    async def test_rejeicao_desta_dce_e_rejeicao(self, cliente, tenant, transporte_falso) -> None:
        chave = await self._offline(cliente, tenant)
        responder(transporte_falso, lambda _c: c.ret_dce(chave, cstat="215", com_protocolo=False))
        resposta = await post(cliente, tenant, f"/v1/contingencia/{chave}/transmitir")
        assert resposta.json()["cstat"] == "215", resposta.text
        assert (await unico(DocumentoContingencia)).status == "rejeitada"
        assert (await unico(Invoice)).status == StatusFatura.REJEITADA
