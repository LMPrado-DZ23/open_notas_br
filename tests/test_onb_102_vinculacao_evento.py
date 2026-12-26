"""ONB-102: vinculação de pagamento depois da emissão (110300) e o cancelamento dela (110001), pela rota do `/v2`.

Fontes: NT 2026.006 v1.02 §4 e §5 (p. 9 e 10) e NT 2026.011-RTC v1.00 §2.1 (p. 7) e §2.32 (p. 52 e 53). PostgreSQL real e
SVRS falsa com memória: registra por tipo e sequência, acusa 573 na repetição.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.core import circuit
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import func, select, text, update

from tests.contrato_v2_comum import (
    NS,
    cabecalho,
    evento_enviado,
    pedido,
    pedido_nfce,
    prot_nfe,
    resposta_homologacao,
    ret_evento,
    situacao,
)
from tests.nfe_comum import retorno_evento
from tests.test_contingencia_rede_livre import _circuitos_limpos, _estrito
from tests.test_contrato_v2_reconsulta import _consulta_cadastrada, _envelhecer
from tests.test_nfce_regularizacao_worker import FAULT

__all__ = ["_circuitos_limpos", "_estrito"]

Q = f"{{{NS}}}"
URL = {"55": "https://svrs.invalida/nfe/evento", "65": "https://svrs.invalida/nfce/evento"}
PIX = {
    "idTransacao": "E2E1234567890",
    "tpMeioPgto": "17",
    "CNPJReceb": "11444777000161",
    "CNPJBasePSP": "11222333",
}
PROTOCOLO_DA_NOTA = "152260000000001"


class Svrs:
    """A SVRS falsa. `resposta` troca o retorno inteiro; `cstat` recusa; `lista` é o que a consulta mostra."""

    def __init__(self) -> None:
        self.registrados: dict[tuple[str, int], str] = {}
        self.envios: list[tuple[str, etree._Element]] = []
        self.cstat = "135"
        self.cstat_lote = "128"
        self.resposta: Any = None
        self.chave = ""
        self.lista = True
        self.durante: Any = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            return resposta_homologacao(corpo)
        if b"<consSitNFe" in corpo:
            eventos = self.registrados.items() if self.lista else ()
            return situacao(
                self.chave,
                protocolo=prot_nfe(self.chave, "A" * 27 + "="),
                eventos=tuple(
                    xml + ret_evento(self.chave, tipo=t, sequencia=s, nprot=_protocolo(t, s))
                    for (t, s), xml in eventos
                ),
            )
        evento = evento_enviado(corpo)
        raiz = etree.fromstring(evento)
        self.envios.append((url, raiz))
        tipo, seq = _t(raiz, "tpEvento"), int(_t(raiz, "nSeqEvento"))
        cstat = self.cstat
        if cstat in {"135", "136"}:
            if (tipo, seq) in self.registrados:
                cstat = "573"
            else:
                self.registrados[tipo, seq] = evento
        if self.durante is not None:
            await self.durante()
        if isinstance(self.resposta, BaseException):
            raise self.resposta
        if self.resposta is not None:
            return self.resposta
        return retorno_evento(
            chave=_t(raiz, "chNFe"),
            tipo=tipo,
            cstat=cstat,
            cstat_lote=self.cstat_lote,
            sequencia=seq,
            protocolo=_protocolo(tipo, seq),
        )


def _protocolo(tipo: str, sequencia: int) -> str:
    return f"3{tipo}{sequencia:08d}"


def _t(raiz: etree._Element, tag: str) -> str:
    return raiz.findtext(f".//{Q}{tag}") or ""


@pytest.fixture
async def svrs(cliente, tenant_pronto, sessao_db, transporte_falso) -> Svrs:
    await _consulta_cadastrada(sessao_db)
    for modelo, url in URL.items():
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf="RS",
                ambiente="2",
                servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
                url=url,
                versao_soap="1.2",
                versao_layout="1.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                autorizador="SVRS",
            )
        )
    for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_CONSULTA_PROTOCOLO):
        sessao_db.add(
            WebserviceSefaz(
                modelo="65",
                uf="GO",
                ambiente="2",
                servico=servico,
                url="https://homologacao.sefaz.invalida/nfce/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()
    duble = Svrs()
    transporte_falso["impl"] = duble
    return duble


async def _emitir(cliente, tenant, svrs: Svrs, modelo: str = "nfe", **extra: Any) -> str:
    corpo = (pedido if modelo == "nfe" else pedido_nfce)(**{"ambiente": "homologacao", **extra})
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    svrs.chave = resposta.json()["chave"]
    return corpo["referencia"]


async def _pedir(
    cliente, tenant, ref: str, dados: dict | None = None, *, modelo: str = "nfe", **campos: str
):
    corpo = {
        "tipo": "vinculacao_pagamento",
        "idempotencia": uuid.uuid4().hex,
        "dados": PIX if dados is None else dados,
        **campos,
    }
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/eventos", json=corpo, headers=tenant["cabecalho"]
    )
    return corpo["idempotencia"], resposta


async def _cancelar(cliente, tenant, ref: str, vinculacao: str, **campos: str):
    return await _pedir(
        cliente,
        tenant,
        ref,
        {"idempotencia_vinculacao": vinculacao},
        **{"tipo": "cancelamento_vinculacao", **campos},
    )


async def _reconsultar(cliente, tenant, ref: str, idempotencia: str) -> dict:
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{idempotencia}/reconsultar",
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _gravados(sessao_db) -> list[tuple[str, int, str | None]]:
    linhas = await sessao_db.scalars(
        select(NfeEvento).order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
    )
    return [(e.tipo_evento, e.sequencia, e.cstat) for e in linhas]


# ------------------------------------------------------------------ registro


@pytest.mark.parametrize(("modelo", "codigo"), [("nfe", "55"), ("nfce", "65")])
async def test_onb_102_vinculacao_e_cancelamento_registrados_na_svrs(
    cliente, tenant_pronto, svrs, modelo, codigo
):
    ref = await _emitir(cliente, tenant_pronto, svrs, modelo)
    idem, resposta = await _pedir(cliente, tenant_pronto, ref, modelo=modelo)
    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert (corpo["estado"], corpo["sequencia"]) == ("registrado", 1)
    assert corpo["ja_existia"] is False
    assert corpo["prova_evento"]["nProt"] == _protocolo("110300", 1)

    url, evento = svrs.envios[0]
    assert url == URL[codigo]
    inf = evento.find(f"{Q}infEvento")
    assert inf.get("Id") == f"ID110300{svrs.chave}01"
    assert (_t(inf, "cOrgao"), _t(inf, "CNPJ")) == (svrs.chave[:2], "11222333000181")
    det = inf.find(f"{Q}detEvento")
    assert [(etree.QName(f).localname, f.text) for f in det][:-1] == [
        ("descEvento", "Vinculação Pagamento"),
        ("cOrgaoAutor", svrs.chave[:2]),
        ("tpAutor", "1"),
        ("verAplic", "open_notas_br"),
        ("nProt", PROTOCOLO_DA_NOTA),
    ]
    assert dict(det[-1].attrib) == {"idTransacao": PIX["idTransacao"]}
    assert [f.text for f in det[-1]] == ["17", PIX["CNPJReceb"], "11222333"]
    validar_xml(etree.tostring(det), arquivo="e110300_v1.00.xsd", versao="evento-1.00")

    segundo, resposta = await _pedir(
        cliente, tenant_pronto, ref, {**PIX, "idTransacao": "PIX-2"}, modelo=modelo
    )
    assert resposta.json()["sequencia"] == 2

    # O 110001 leva a sequência e o protocolo do evento cancelado (NT 2026.011 §2.32, P15 e P24).
    _, resposta = await _cancelar(cliente, tenant_pronto, ref, segundo, modelo=modelo)
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 2)
    url, evento = svrs.envios[2]
    assert url == URL[codigo]
    assert evento.find(f"{Q}infEvento").get("Id") == f"ID110001{svrs.chave}02"
    det = evento.find(f"{Q}infEvento/{Q}detEvento")
    assert [(etree.QName(f).localname, f.text) for f in det] == [
        ("descEvento", "Cancelamento de Evento"),
        ("cOrgaoAutor", svrs.chave[:2]),
        ("verAplic", "open_notas_br"),
        ("tpEventoAut", "110300"),
        ("nProtEvento", _protocolo("110300", 2)),
    ]
    validar_xml(etree.tostring(det), arquivo="e110001_v1.00.xsd", versao="evento-1.00")

    cab = tenant_pronto["cabecalho"]
    linha = (await cliente.get(f"/v2/{modelo}/documentos/{ref}/eventos", headers=cab)).json()
    assert [(e["tipo"], e["sequencia"], e["estado"]) for e in linha] == [
        ("vinculacao_pagamento", 1, "registrado"),
        ("vinculacao_pagamento", 2, "registrado"),
        ("cancelamento_vinculacao", 2, "registrado"),
    ]
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{ref}/eventos/cancelamento_vinculacao/2/xml", headers=cab
    )
    assert xml.status_code == 200
    validar_xml(xml.content, arquivo="procEventoNFe_v1.00.xsd", versao="evento-1.00")
    # A nota continua autorizada, e nenhum evento além destes foi enviado.
    assert (await cliente.get(f"/v2/{modelo}/documentos/{ref}", headers=cab)).json()[
        "estado"
    ] == "autorizado"
    assert (idem != segundo, len(svrs.envios)) == (True, 3)


async def test_onb_102_vinculacoes_simultaneas_ganham_sequencias_diferentes(
    cliente, tenant_pronto, svrs, sessao_db
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    pedidos = await asyncio.gather(*(_pedir(cliente, tenant_pronto, ref) for _ in range(4)))
    assert [r.json().get("estado") for _, r in pedidos] == ["registrado"] * 4
    assert sorted(r.json()["sequencia"] for _, r in pedidos) == [1, 2, 3, 4]
    assert await _gravados(sessao_db) == [("110300", n, "135") for n in (1, 2, 3, 4)]


@pytest.mark.parametrize("tabela", [FiscalDocument, DocumentoV2])
async def test_onb_102_registro_da_vinculacao_espera_quem_esta_mudando_a_nota(
    cliente, tenant_pronto, svrs, sessao_db, tabela
):
    """Uma mudança que chegue durante a transmissão termina antes, e o aviso dela não perde o número."""
    ref = await _emitir(cliente, tenant_pronto, svrs)
    avisos = select(DocumentoV2.sequencia_aviso)
    antes = await sessao_db.scalar(avisos)
    presa = asyncio.Event()

    async def prender() -> None:
        await sessao_db.execute(select(tabela.id).with_for_update())
        presa.set()

    svrs.durante = prender
    pedindo = asyncio.create_task(_pedir(cliente, tenant_pronto, ref))
    await presa.wait()
    esperando = text(
        "SELECT count(*) FROM pg_locks WHERE NOT granted AND transactionid IN "
        "(SELECT transactionid FROM pg_locks WHERE pid = pg_backend_pid())"
    )
    while not pedindo.done() and not await sessao_db.scalar(esperando):
        await asyncio.sleep(0.05)
    assert not pedindo.done()
    await sessao_db.execute(
        update(DocumentoV2).values(sequencia_aviso=DocumentoV2.sequencia_aviso + 1)
    )
    await sessao_db.commit()
    _, resposta = await pedindo
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert await sessao_db.scalar(avisos) == antes + 2


async def test_onb_102_vinculacao_na_simulacao(cliente, tenant_pronto, svrs, sessao_db):
    await sessao_db.execute(update(WebserviceSefaz).values(autorizador=None))
    await sessao_db.commit()
    ref = await _emitir(cliente, tenant_pronto, svrs, ambiente="simulacao")
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["estado"] == "registrado", resposta.text
    _, resposta = await _cancelar(cliente, tenant_pronto, ref, idem)
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert svrs.envios == []


async def test_onb_102_vinculacao_registrada_sem_vinculo_136(cliente, tenant_pronto, svrs):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.cstat = "136"
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["estado"] == "registrado"
    assert resposta.json()["prova_evento"]["cStat"] == "136"


async def test_onb_102_vinculacao_avisa_o_webhook_e_audita(cliente, tenant_pronto, svrs, sessao_db):
    await cliente.post(
        "/v1/me/webhook",
        json={"url": "https://erp.example.com/webhook"},
        headers=tenant_pronto["cabecalho"],
    )
    ref = await _emitir(cliente, tenant_pronto, svrs)
    await _pedir(cliente, tenant_pronto, ref)
    svrs.cstat = "1273"
    await _pedir(cliente, tenant_pronto, ref)
    avisos = await sessao_db.scalars(
        select(WebhookDelivery.tipo_evento).where(WebhookDelivery.tipo_evento.like("evento.%"))
    )
    assert sorted(avisos) == ["evento.registrado", "evento.rejeitado"]
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(
            AuditoriaEvento.recurso_tipo == "evento_v2", AuditoriaEvento.acao == "v2.nfe.evento"
        )
    )
    assert (trilha.resultado, trilha.detalhe["tipo_evento"]) == ("registrado", "110300")


# ------------------------------------------------------------------ idempotência


async def test_onb_102_repeticao_da_vinculacao_nao_reenvia(cliente, tenant_pronto, svrs):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    idem, primeira = await _pedir(cliente, tenant_pronto, ref)
    _, repetida = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (repetida.status_code, repetida.json()["ja_existia"]) == (200, True)
    assert repetida.json()["prova_evento"] == primeira.json()["prova_evento"]
    _, conflito = await _pedir(
        cliente, tenant_pronto, ref, {**PIX, "tpMeioPgto": "20"}, idempotencia=idem
    )
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert len(svrs.envios) == 1


async def test_onb_102_vinculacao_repetida_durante_a_rede_nao_transmite_de_novo(
    cliente, tenant_pronto, svrs
):
    """A intenção está gravada e sem trava enquanto a SVRS responde: o mesmo pedido vê o evento incerto."""
    ref = await _emitir(cliente, tenant_pronto, svrs)
    idem = uuid.uuid4().hex
    vistos: list[str] = []

    async def repetir() -> None:
        svrs.durante = None
        _, resposta = await asyncio.wait_for(
            _pedir(cliente, tenant_pronto, ref, idempotencia=idem), 20
        )
        vistos.append(resposta.json()["estado"])

    svrs.durante = repetir
    _, resposta = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (resposta.json()["estado"], vistos) == ("registrado", ["situacao_incerta"])
    assert len(svrs.envios) == 1


# ------------------------------------------------------------------ recusa antes da rede


@pytest.mark.parametrize(
    ("mudar", "codigo", "trecho"),
    [
        ({"tpMeioPgto": "01"}, "REGRA_LEIAUTE", "P26-10 (1273)"),
        ({"CNPJReceb": "11444777000162"}, "REGRA_LEIAUTE", "P27-10 (1274)"),
        ({"idTransacao": "X"}, None, "idTransacao"),
        ({"CNPJBasePSP": "1"}, None, "CNPJBasePSP"),
        ({"nPag": "1"}, None, "nPag"),
    ],
)
async def test_onb_102_vinculacao_fora_da_nt_recusada_sem_rede(
    cliente, tenant_pronto, svrs, sessao_db, mudar, codigo, trecho
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    _, resposta = await _pedir(cliente, tenant_pronto, ref, {**PIX, **mudar})
    assert resposta.status_code == 422
    assert resposta.json().get("codigo") == codigo
    assert trecho in resposta.text
    assert svrs.envios == []
    assert await sessao_db.scalar(select(func.count()).select_from(EventoV2)) == 0


async def test_onb_102_cancelamento_so_de_vinculacao_registrada_e_uma_vez(
    cliente, tenant_pronto, svrs
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    _, sem_dados = await _pedir(cliente, tenant_pronto, ref, {}, tipo="cancelamento_vinculacao")
    assert sem_dados.json()["codigo"] == "PEDIDO_INVALIDO"
    _, inexistente = await _cancelar(cliente, tenant_pronto, ref, uuid.uuid4().hex)
    assert inexistente.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert "459" in inexistente.text

    svrs.cstat = "1274"
    recusada, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["rejeicao"]["cStat"] == "1274"
    _, da_recusada = await _cancelar(cliente, tenant_pronto, ref, recusada)
    assert "459" in da_recusada.text

    svrs.cstat = "135"
    idem, _ = await _pedir(cliente, tenant_pronto, ref)
    cancelamento, resposta = await _cancelar(cliente, tenant_pronto, ref, idem)
    assert resposta.json()["estado"] == "registrado"
    _, repetido = await _cancelar(cliente, tenant_pronto, ref, idem)
    assert repetido.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert "573" in repetido.text
    # A idempotência de um cancelamento não é a de uma vinculação.
    _, do_cancelamento = await _cancelar(cliente, tenant_pronto, ref, cancelamento)
    assert "459" in do_cancelamento.text
    assert len(svrs.envios) == 3


@pytest.mark.parametrize("estado", ["rejeitado", "cancelado", "cancelada_no_v1", "sem_documento"])
async def test_onb_102_vinculacao_pede_nota_autorizada(
    cliente, tenant_pronto, svrs, sessao_db, estado
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    if estado == "cancelada_no_v1":
        await sessao_db.execute(update(FiscalDocument).values(codigo_status="CANCELADA"))
    elif estado == "sem_documento":
        await sessao_db.execute(update(DocumentoV2).values(fiscal_document_id=None))
    else:
        await sessao_db.execute(update(DocumentoV2).values(estado=estado))
    await sessao_db.commit()
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert svrs.envios == []


async def test_onb_102_sem_endpoint_da_svrs_nao_usa_o_da_uf(
    cliente, tenant_pronto, svrs, sessao_db
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    await sessao_db.execute(
        update(WebserviceSefaz).where(WebserviceSefaz.modelo == "55").values(autorizador=None)
    )
    await sessao_db.commit()
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    assert svrs.envios == []


async def test_onb_102_sequencia_da_vinculacao_para_em_99(cliente, tenant_pronto, svrs, sessao_db):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    documento = await sessao_db.scalar(select(FiscalDocument))
    ultima = NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento="110300",
        sequencia=98,
        cstat="135",
    )
    sessao_db.add(ultima)
    await sessao_db.commit()
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["sequencia"] == 99
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert len(svrs.envios) == 1


# ------------------------------------------------------------------ desfecho da rede


async def test_onb_102_vinculacao_rejeitada_libera_a_sequencia(
    cliente, tenant_pronto, svrs, sessao_db
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.cstat = "1273"
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.status_code == 201
    corpo = resposta.json()
    assert (corpo["estado"], corpo["sequencia"]) == ("rejeitado", None)
    assert corpo["ja_existia"] is False
    assert corpo["rejeicao"]["cStat"] == "1273"
    assert await _gravados(sessao_db) == []
    _, repetida = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (repetida.status_code, repetida.json()["estado"]) == (200, "rejeitado")
    svrs.cstat = "135"
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["sequencia"] == 1


async def test_onb_102_lote_recusado_e_rejeicao(cliente, tenant_pronto, svrs):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.resposta = (
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
        "<verAplic>SVRS</verAplic><cOrgao>43</cOrgao><cStat>215</cStat>"
        "<xMotivo>Falha no esquema</xMotivo></retEnvEvento></soap:Body></soap:Envelope>"
    ).encode()
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["estado"] == "rejeitado"
    assert resposta.json()["rejeicao"]["cStat"] == "215"


def _retorno(svrs: Svrs, **campos: Any) -> bytes:
    return retorno_evento(
        **{"chave": svrs.chave, "tipo": "110300", "cstat": "135", "sequencia": 1, **campos}
    )


@pytest.mark.parametrize(
    "campos",
    [
        {"sequencia": 2},
        {"tipo": "110110"},
        {"protocolo": ""},
        {"tipo": "110110", "cstat": "594"},
        {"chave": "52" + "0" * 42, "cstat": "594"},
    ],
    ids=[
        *("outra-sequencia", "outro-tipo", "sem-protocolo"),
        *("rejeicao-de-outro-evento", "rejeicao-de-outra-nota"),
    ],
)
async def test_onb_102_retorno_que_nao_prova_a_vinculacao_nao_e_aceite(
    cliente, tenant_pronto, svrs, sessao_db, campos
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.resposta = _retorno(svrs, **campos)
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.status_code == 504, resposta.text
    linha = await sessao_db.scalar(select(NfeEvento))
    assert (linha.cstat, linha.reservado_ate, linha.proc_evento) == (None, None, None)
    assert "retorno do autorizador sem prova" in linha.motivo
    # A consulta prova: o evento chegou à SVRS.
    corpo = await _reconsultar(cliente, tenant_pronto, ref, idem)
    assert corpo["estado"] == "registrado"
    assert corpo["prova_evento"]["nProt"] == _protocolo("110300", 1)


async def test_onb_102_queda_da_rede_reconsulta_e_reenvio(cliente, tenant_pronto, svrs, sessao_db):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.resposta = TimeoutError("sem resposta")
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_TIMEOUT")
    assert resposta.json()["pode_ter_sido_processada"] is True
    assert await _gravados(sessao_db) == [("110300", 1, None)]
    _, repetida = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (repetida.status_code, repetida.json()["estado"]) == (200, "situacao_incerta")

    # O autorizador não conhece o evento: `nao_registrado`, e a mesma idempotência transmite de novo.
    svrs.registrados.clear()
    await _envelhecer(sessao_db, idem)
    assert (await _reconsultar(cliente, tenant_pronto, ref, idem))["estado"] == "nao_registrado"
    svrs.resposta = None
    _, resposta = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado")
    assert await sessao_db.scalar(select(func.count()).select_from(EventoV2)) == 1
    assert len(svrs.envios) == 2


async def test_onb_102_duplicidade_573_nao_e_prova(cliente, tenant_pronto, svrs, sessao_db):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.cstat = "573"
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["estado"] == "situacao_incerta"
    assert resposta.json()["prova_evento"]["nProt"] is None
    assert await _gravados(sessao_db) == [("110300", 1, "573")]
    _, cancelamento = await _cancelar(cliente, tenant_pronto, ref, idem)
    assert "459" in cancelamento.text
    svrs.registrados["110300", 1] = etree.tostring(svrs.envios[0][1], encoding="unicode")
    assert (await _reconsultar(cliente, tenant_pronto, ref, idem))["estado"] == "registrado"


async def test_onb_102_soap_fault_nao_deixa_evento(cliente, tenant_pronto, svrs, sessao_db):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.resposta = FAULT
    idem, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"
    assert await _gravados(sessao_db) == []
    svrs.resposta = None
    svrs.registrados.clear()
    _, resposta = await _pedir(cliente, tenant_pronto, ref, idempotencia=idem)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado")


async def test_onb_102_certificado_que_nao_abre_nao_deixa_evento(
    cliente, tenant_pronto, svrs, sessao_db
):
    from app.certificates.cofre import ErroCertificado

    ref = await _emitir(cliente, tenant_pronto, svrs)
    svrs.resposta = ErroCertificado("cofre fechado")
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert (resposta.status_code, resposta.json()["detail"]) == (422, "cofre fechado")
    assert await _gravados(sessao_db) == []
    assert await sessao_db.scalar(select(func.count()).select_from(EventoV2)) == 0


async def test_onb_102_circuito_aberto_nao_deixa_evento(
    cliente, tenant_pronto, svrs, sessao_db, monkeypatch
):
    ref = await _emitir(cliente, tenant_pronto, svrs)
    monkeypatch.setattr(circuit.CircuitBreaker, "permite", lambda self: False)
    _, resposta = await _pedir(cliente, tenant_pronto, ref)
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["pode_ter_sido_processada"] is False
    assert (await _gravados(sessao_db), svrs.envios) == ([], [])


async def test_onb_102_capacidades_declaram_os_eventos(cliente, tenant_pronto):
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    for modelo in ("nfe", "nfce"):
        eventos = next(m for m in corpo["modelos"] if m["modelo"] == modelo)["eventos"]
        codigos = {e["tipo"]: e["codigo"] for e in eventos}
        assert codigos["vinculacao_pagamento"] == "110300"
        assert codigos["cancelamento_vinculacao"] == "110001"
