"""Vinculação do pagamento (110300) e o cancelamento dela (110301) da NF3e: NT NF3e 2026.001 v1.01 §3 e §4.

Autor: o emitente (o emissor do DFe), com o certificado do CNPJ-base dele. Vigência por data (cronograma da NT,
p. 3): homologação a partir de 06/04/2026 e produção a partir de 04/05/2026. Pelo contrato `/v2/nf3e`: XSD oficial
do grupo (`evVincPgto`, `evCancVincPgto`) e do envelope, sequência 1 a 999 por tipo (L02/Q02), prova
(`procEventoNF3e` só com o retorno deste evento), idempotência por `idempotencia`, reconsulta do incerto e o
cancelamento ligado ao protocolo da vinculação (Q05). PostgreSQL real e autorizador dublê.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.api.v1 import nfe_emissao
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import NfeEvento
from app.nf3e import NS, SCHEMA_PROC_EVENTO, ErroNF3e, ler_xml, validar_no_schema
from app.nf3e import evento as evento_nf3e
from sqlalchemy import select, update

from tests.contrato_v2_comum import envelhecer_envios
from tests.nf3e_comum import (
    PROTOCOLO,
    PROTOCOLO_EVENTO,
    AutorizadorFalso,
    endpoints,
    pedido,
    ret_cons_sit,
    ret_evento,
    ret_nf3e,
)
from tests.verificacao_xmldsig import verificar_assinatura

CALCULO = {
    "id": "c5d8a3f0-0000-4000-8000-000000000001",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}
PAGAMENTO = {
    "idTransacao": "E1234567820261210PIX0001",
    "tpMeioPgto": "17",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def emissor(tenant_pronto, sessao_db):
    sessao_db.add_all(endpoints())
    await sessao_db.commit()
    return tenant_pronto


def _retorno_do_enviado(corpo: bytes, cstat: str = "135", **extra) -> bytes:
    """`retEventoNF3e` com o tipo e a sequência do evento enviado (o dublê lê do próprio pedido)."""
    from lxml import etree

    raiz = etree.fromstring(corpo)
    inf = next(e for e in raiz.iter() if etree.QName(e).localname == "infEvento")
    campo = {etree.QName(e).localname: e.text for e in inf}
    return ret_evento(
        campo["chNF3e"],
        cstat,
        tipo=campo["tpEvento"],
        sequencia=int(campo["nSeqEvento"]),
        **extra,
    )


class _Autorizador(AutorizadorFalso):
    """O evento responde pelo tipo e pela sequência que recebeu; `evento_cstat` troca o desfecho."""

    evento_cstat = "135"

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if self._servico(corpo) == "evento" and "evento" not in self.respostas:
            self.chamadas.append(("evento", corpo))
            protocolo = (
                None if self.evento_cstat not in evento_nf3e.CSTAT_REGISTRADO else PROTOCOLO_EVENTO
            )
            return _retorno_do_enviado(corpo, self.evento_cstat, protocolo=protocolo)
        return await super().enviar(url=url, corpo=corpo, timeout_s=timeout_s)


@pytest.fixture
def autorizador(app_teste):
    falso = _Autorizador(
        recepcao=lambda chave: ret_nf3e(chave), consulta=lambda chave: ret_cons_sit(chave)
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    return falso


async def _autorizada(cliente, emissor, ambiente: str = "homologacao") -> str:
    corpo = {**pedido(), "referencia": uuid4().hex, "ambiente": ambiente, "calculo": CALCULO}
    saida = (
        await cliente.post(
            "/v2/nf3e/documentos",
            json=corpo,
            headers={**emissor["cabecalho"], "Idempotency-Key": corpo["referencia"]},
        )
    ).json()
    assert saida["estado"] == "autorizado", saida
    return corpo["referencia"]


async def _pedir(
    cliente, emissor, referencia: str, tipo: str, idempotencia: str | None = None, **dados
):
    return await cliente.post(
        f"/v2/nf3e/documentos/{referencia}/eventos",
        json={"tipo": tipo, "idempotencia": idempotencia or uuid4().hex, "dados": dados},
        headers=emissor["cabecalho"],
    )


def _enviados(autorizador) -> list:
    return [ler_xml(corpo) for servico, corpo in autorizador.chamadas if servico == "evento"]


def _evento_enviado(envelope) -> object:
    return next(e for e in envelope.iter() if e.tag == f"{{{NS}}}eventoNF3e")


class TestVinculacao:
    async def test_registrada_com_prova_sequencia_e_idempotencia(
        self, cliente, emissor, autorizador
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        idempotencia = uuid4().hex
        resposta = await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert (saida["estado"], saida["sequencia"]) == ("registrado", 1)
        assert (saida["prova_evento"]["tpEvento"], saida["prova_evento"]["nProt"]) == (
            "110300",
            PROTOCOLO_EVENTO,
        )
        (envelope,) = _enviados(autorizador)
        evento = _evento_enviado(envelope)
        inf = evento.find(f"{{{NS}}}infEvento")
        assert inf.findtext(f"{{{NS}}}tpEvento") == "110300"
        assert inf.findtext(f"{{{NS}}}nSeqEvento") == "1"
        assert inf.get("Id").startswith("ID110300") and inf.get("Id").endswith("01")
        grupo = inf.find(f"{{{NS}}}detEvento/{{{NS}}}evVincPgto")
        assert grupo.findtext(f"{{{NS}}}nProt") == PROTOCOLO
        pgto = grupo.find(f"{{{NS}}}pgto")
        assert (pgto.get("nPag"), pgto.get("idTransacao")) == ("1", PAGAMENTO["idTransacao"])
        assert pgto.findtext(f"{{{NS}}}CNPJReceb") == PAGAMENTO["CNPJReceb"]
        from lxml import etree

        # Assinatura do evento confere com o certificado que ela mesma declara (o A1 de TESTE do tenant).
        der = base64.b64decode(
            evento.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
        )
        # Documento próprio, sem as declarações do envelope SOAP, que não fazem parte do que foi assinado.
        assert verificar_assinatura(etree.tostring(deepcopy(evento)), der) is not None

        repetido = await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        segunda = await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", **{**PAGAMENTO, "nPag": "2"}
        )
        assert segunda.json()["sequencia"] == 2, "L02: a próxima sequência do tipo"
        assert len(_enviados(autorizador)) == 2, "a repetição não retransmite"

        documento = await cliente.get(
            f"/v2/nf3e/documentos/{referencia}", headers=emissor["cabecalho"]
        )
        assert documento.json()["estado"] == "autorizado", "vinculação não muda a nota"
        xml = await cliente.get(
            f"/v2/nf3e/documentos/{referencia}/eventos/vinculacao_pagamento/2/xml",
            headers=emissor["cabecalho"],
        )
        validar_no_schema(ler_xml(xml.content), SCHEMA_PROC_EVENTO, rotulo="procEventoNF3e")

    async def test_cancelamento_aponta_o_protocolo_da_vinculacao(
        self, cliente, emissor, autorizador
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        vinculo = uuid4().hex
        await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", vinculo, **PAGAMENTO)
        resposta = await _pedir(
            cliente, emissor, referencia, "cancelamento_vinculacao", idempotencia_vinculacao=vinculo
        )
        assert resposta.status_code == 201, resposta.text
        assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
        grupo = _evento_enviado(_enviados(autorizador)[-1]).find(
            f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}evCancVincPgto"
        )
        assert grupo.findtext(f"{{{NS}}}nProt") == PROTOCOLO
        assert grupo.findtext(f"{{{NS}}}nProtVincPgto") == PROTOCOLO_EVENTO

    async def test_cancelamento_sem_vinculacao_registrada_e_recusado(
        self, cliente, emissor, autorizador
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        resposta = await _pedir(
            cliente,
            emissor,
            referencia,
            "cancelamento_vinculacao",
            idempotencia_vinculacao="inexistente-0001",
        )
        assert resposta.status_code == 409, resposta.text
        assert "Q05, 1002" in resposta.json()["detail"]
        assert _enviados(autorizador) == []

    @pytest.mark.parametrize(
        ("tipo", "dados", "status", "trecho"),
        [
            ("vinculacao_pagamento", {**PAGAMENTO, "outro": "x"}, 422, "não aceita ['outro']"),
            ("vinculacao_pagamento", {"tpMeioPgto": "17"}, 422, "sem ['CNPJBasePSP'"),
            (
                "vinculacao_pagamento",
                {**PAGAMENTO, "CNPJReceb": "11222333000180"},
                422,
                "L11, 1001",
            ),
            ("vinculacao_pagamento", {**PAGAMENTO, "tpMeioPgto": "A1"}, 422, "evVincPgto"),
            ("cancelamento", {"justificativa": "Erro na leitura", "x": "y"}, 422, "não aceita"),
        ],
    )
    async def test_dados_recusados_sem_transmitir(
        self, cliente, emissor, autorizador, tipo, dados, status, trecho
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        resposta = await _pedir(cliente, emissor, referencia, tipo, **dados)
        assert resposta.status_code == status, resposta.text
        assert trecho in resposta.text
        assert _enviados(autorizador) == []
        eventos = await cliente.get(
            f"/v2/nf3e/documentos/{referencia}/eventos", headers=emissor["cabecalho"]
        )
        assert eventos.json() == [], "pedido recusado não deixa evento na linha do tempo"

    async def test_nf3e_cancelada_por_fora_nao_recebe_vinculacao(
        self, cliente, emissor, autorizador
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        chave = (
            await cliente.get(f"/v2/nf3e/documentos/{referencia}", headers=emissor["cabecalho"])
        ).json()["chave"]
        cancelada = await cliente.post(
            f"/v1/nf3e/{chave}/cancelar",
            json={"justificativa": "Cancelamento por erro na leitura do medidor"},
            headers=emissor["cabecalho"],
        )
        assert cancelada.json()["situacao"] == "cancelado"
        resposta = await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", **PAGAMENTO)
        assert resposta.status_code == 409, resposta.text
        assert "já está cancelada" in resposta.json()["detail"]

    async def test_cancelamento_pelo_v2_de_nf3e_ja_cancelada_pelo_v1_liga_a_prova(
        self, cliente, emissor, autorizador
    ) -> None:
        referencia = await _autorizada(cliente, emissor)
        chave = (
            await cliente.get(f"/v2/nf3e/documentos/{referencia}", headers=emissor["cabecalho"])
        ).json()["chave"]
        await cliente.post(
            f"/v1/nf3e/{chave}/cancelar",
            json={"justificativa": "Cancelamento por erro na leitura do medidor"},
            headers=emissor["cabecalho"],
        )
        resposta = await _pedir(
            cliente,
            emissor,
            referencia,
            "cancelamento",
            justificativa="Cancelamento por erro na leitura do medidor",
        )
        assert resposta.status_code == 201, resposta.text
        assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
        assert len(_enviados(autorizador)) == 1, "o registrado pelo v1 não é transmitido de novo"

    async def test_rejeitada(self, cliente, emissor, autorizador) -> None:
        referencia = await _autorizada(cliente, emissor)
        autorizador.evento_cstat = "1003"
        saida = (
            await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", **PAGAMENTO)
        ).json()
        assert saida["estado"] == "rejeitado" and saida["rejeicao"]["cStat"] == "1003"

    async def test_retorno_de_outro_evento_nao_e_prova(self, cliente, emissor, autorizador) -> None:
        referencia = await _autorizada(cliente, emissor)
        # O dublê padrão responde como cancelamento (110111, sequência 1): não é o 110300 enviado.
        autorizador.respostas["evento"] = lambda chave: ret_evento(chave)
        resposta = await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", **PAGAMENTO)
        assert resposta.status_code == 504, resposta.text
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            (gravado,) = (
                await sessao.scalars(select(NfeEvento).where(NfeEvento.tipo_evento == "110300"))
            ).all()
        assert gravado.proc_evento is None and gravado.cstat is None

    async def test_incerto_reconsultado_e_repetido_com_a_mesma_sequencia(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        referencia = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        idempotencia = uuid4().hex
        resposta = await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        assert resposta.status_code == 504
        rota = f"/v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar"
        # A consulta lista a NF3e sem o evento, e a transmissão terminou há tempo: não registrado.
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2)
                .where(EventoV2.idempotencia == idempotencia)
                .values(created_at=datetime.now(UTC) - timedelta(hours=1))
            )
            await envelhecer_envios(sessao)
            await sessao.commit()
        saida = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert saida["estado"] == "nao_registrado"

        del autorizador.respostas["evento"]
        de_novo = await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        assert de_novo.status_code == 201, de_novo.text
        assert (de_novo.json()["estado"], de_novo.json()["sequencia"]) == ("registrado", 1)
        async with obter_sessionmaker()() as sessao:
            linhas = (
                await sessao.scalars(select(NfeEvento).where(NfeEvento.tipo_evento == "110300"))
            ).all()
        assert len(linhas) == 1, "a sequência não provada é reaproveitada, sem lacuna"

    async def test_provada_ausente_e_repetida_com_recusa_e_rejeitada(
        self, cliente, emissor, autorizador
    ) -> None:
        """A reconsulta provou a vinculação ausente; a repetição (a mesma `idempotencia`, que reaproveita a sequência)
        recebe recusa. Não há dúvida anterior (`ausencia_provada`): `rejeitado`, nunca `situacao_incerta`."""
        from app.db.session import obter_sessionmaker

        referencia = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        idempotencia = uuid4().hex
        await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2)
                .where(EventoV2.idempotencia == idempotencia)
                .values(created_at=datetime.now(UTC) - timedelta(hours=1))
            )
            await envelhecer_envios(sessao)
            await sessao.commit()
        rota = f"/v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar"
        assert (await cliente.post(rota, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "nao_registrado"
        del autorizador.respostas["evento"]
        autorizador.evento_cstat = "1003"
        de_novo = (
            await _pedir(
                cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
            )
        ).json()
        assert de_novo["estado"] == "rejeitado" and de_novo["rejeicao"]["cStat"] == "1003", de_novo

    async def test_incerto_que_a_consulta_lista_vira_registrado(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        referencia = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        idempotencia = uuid4().hex
        await _pedir(
            cliente, emissor, referencia, "vinculacao_pagamento", idempotencia, **PAGAMENTO
        )
        async with obter_sessionmaker()() as sessao:
            intencao = await sessao.scalar(
                select(NfeEvento).where(NfeEvento.tipo_evento == "110300")
            )
        evento = intencao.xml_evento.split("?>", 1)[-1]
        chave = intencao.xml_evento.split("<chNF3e>")[1][:44]
        retorno = ret_evento(chave, soap=False, tipo="110300").decode()
        proc = (
            '<procEventoNF3e versao="1.00"><procEventoNF3e versao="1.00">'
            f"{evento}{retorno}</procEventoNF3e></procEventoNF3e>"
        )
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, eventos=proc)
        rota = f"/v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar"
        saida = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert (saida["estado"], saida["prova_evento"]["tpEvento"]) == ("registrado", "110300")
        documento = await cliente.get(
            f"/v2/nf3e/documentos/{referencia}", headers=emissor["cabecalho"]
        )
        assert documento.json()["estado"] == "autorizado"

    async def test_simulacao(self, cliente, emissor, autorizador) -> None:
        referencia = await _autorizada(cliente, emissor, "simulacao")
        saida = (
            await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", **PAGAMENTO)
        ).json()
        assert saida["estado"] == "registrado" and saida["prova_evento"]["nProt"].startswith("9")
        assert autorizador.chamadas == [] or all(s != "evento" for s, _ in autorizador.chamadas)

    async def test_sequencia_esgotada(self, cliente, emissor, autorizador) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker

        referencia = await _autorizada(cliente, emissor)
        async with obter_sessionmaker()() as sessao:
            documento = await sessao.scalar(select(FiscalDocument))
            sessao.add(
                NfeEvento(
                    tenant_id=documento.tenant_id,
                    fiscal_document_id=documento.id,
                    tipo_evento="110300",
                    sequencia=999,
                )
            )
            await sessao.commit()
        resposta = await _pedir(cliente, emissor, referencia, "vinculacao_pagamento", **PAGAMENTO)
        assert resposta.status_code == 409, resposta.text
        assert "636" in resposta.json()["detail"]


class TestVigencia:
    @pytest.mark.parametrize(
        ("tp_amb", "dia", "aceita"),
        [
            ("2", datetime(2026, 4, 5, 23, 59), False),
            ("2", datetime(2026, 4, 6, 0, 0), True),
            ("1", datetime(2026, 5, 3, 23, 59), False),
            ("1", datetime(2026, 5, 4, 0, 0), True),
        ],
    )
    def test_por_data_e_ambiente(self, tp_amb, dia, aceita) -> None:
        momento = dia.replace(tzinfo=FUSO_BRASILIA)
        if aceita:
            evento_nf3e.exigir_vigencia(tp_amb, momento)
        else:
            with pytest.raises(ErroNF3e) as exc:
                evento_nf3e.exigir_vigencia(tp_amb, momento)
            assert exc.value.regra == evento_nf3e.REGRA_VIGENCIA

    def test_vinculacao_e_cancelamento_conferem_a_vigencia(self) -> None:
        from app.certificates.cofre import CertificadoA1

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        antes = datetime(2026, 4, 1, 10, 0, tzinfo=FUSO_BRASILIA)
        chave = "43261211222333000181660010000000011123456710"
        with pytest.raises(ErroNF3e):
            evento_nf3e.montar_vinculacao(
                chave=chave,
                tp_amb="2",
                protocolo=PROTOCOLO,
                pagamento=evento_nf3e.Pagamento("1", "E123", "17", "11222333000181", "00000000"),
                sequencia=1,
                dh_evento=antes,
                certificado=certificado,
            )
        with pytest.raises(ErroNF3e):
            evento_nf3e.montar_cancelamento_vinculacao(
                chave=chave,
                tp_amb="2",
                protocolo=PROTOCOLO,
                protocolo_vinculacao=PROTOCOLO_EVENTO,
                sequencia=1,
                dh_evento=antes,
                certificado=certificado,
            )


def test_so_o_emitente_registra_e_os_tipos_do_fisco_ficam_de_fora() -> None:
    """Visão Geral, Relação dos Tipos de Evento (p. 25): 240140, 240150 e 240170 são do Fisco."""
    assert {"110111", "110300", "110301"} == evento_nf3e.TIPOS_DO_EMITENTE
    from app.contrato_v2.modelos import MODELOS, ModeloV2

    assert {e.codigo for e in MODELOS[ModeloV2.NF3E].eventos} == evento_nf3e.TIPOS_DO_EMITENTE
    assert all(e.implementado for e in MODELOS[ModeloV2.NF3E].eventos)
