"""O impresso depois de uma consulta que diz encerrado (101, 102, 151, 155) o documento que está autorizado aqui.

A resposta entra pela rota de consulta. Sem o evento ela não prova o cancelamento: a autorização e o estado ficam, e o
PDF sai "SITUAÇÃO A CONFIRMAR" até uma consulta que responda autorizado.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.api.v1 import transportes_consulta
from app.core import resiliencia
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_comum import situacao as ret_cons_sit_nfe
from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA,
    autorizado,
    envelhecer,
    ler,
    pedir,
    preparar,
)
from tests.test_ambiente_fonte_unica import _endpoints
from tests.test_impressos_situacao import PDF_V2, _documento, _marca, _registro_v2

A_CONFIRMAR = "SITUAÇÃO A CONFIRMAR"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


async def _gravado(chave: str) -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        return (
            await sessao.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
        ).one()


def _prova(documento: FiscalDocument) -> tuple[Any, ...]:
    return (
        documento.codigo_status,
        documento.protocolo,
        documento.xml_autorizado,
        documento.cancelado_em,
    )


async def _pdf(cliente, tenant, rota: str) -> tuple[str, str]:
    resposta = await cliente.get(rota, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return _marca(resposta.content), resposta.headers["ETag"]


# --------------------------------------------------------------------------- NF-e e NFC-e


async def _nota(sessao_db, tenant, modelo: str) -> tuple[str, str]:
    tipo, xml, _ = PDF_V2[modelo]
    documento = await _documento(sessao_db, tenant, tipo, xml())
    registro = await _registro_v2(sessao_db, documento, modelo)
    await _endpoints(
        sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo="55" if modelo == "nfe" else "65"
    )
    return documento.chave or "", f"/v2/{modelo}/documentos/{registro.referencia}/pdf"


def _sefaz_responde(transporte_falso, chave: str, cstat: str) -> None:
    async def responder(**_: Any) -> bytes:
        return ret_cons_sit_nfe(chave, cstat=cstat)

    transporte_falso["impl"] = responder


async def _consultar_nota(cliente, tenant, modelo: str, chave: str) -> dict[str, Any]:
    resposta = await cliente.get(
        f"/v1/{modelo}/{chave}/situacao", params={"uf": "GO"}, headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


@pytest.mark.parametrize("autoriza", ["100", "150"])
@pytest.mark.parametrize("encerra", ["101", "102", "151", "155"])
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nota_encerrada_na_consulta_sai_a_confirmar_ate_ser_desmentida(
    cliente, sessao_db, tenant_pronto, transporte_falso, modelo, encerra, autoriza
) -> None:
    chave, rota = await _nota(sessao_db, tenant_pronto, modelo)
    prova = _prova(await _gravado(chave))
    antes = await _pdf(cliente, tenant_pronto, rota)
    assert antes[0] == ""

    _sefaz_responde(transporte_falso, chave, encerra)
    resposta = await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert (resposta["cstat"], resposta["autorizada"]) == (encerra, False)
    marcado = await _pdf(cliente, tenant_pronto, rota)
    assert marcado[0] == A_CONFIRMAR and marcado[1] != antes[1]
    assert _prova(await _gravado(chave)) == prova

    # Consumo indevido não diz nada sobre a nota.
    _sefaz_responde(transporte_falso, chave, "656")
    await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert await _pdf(cliente, tenant_pronto, rota) == marcado

    _sefaz_responde(transporte_falso, chave, autoriza)
    await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert await _pdf(cliente, tenant_pronto, rota) == antes


async def test_a_consulta_preserva_o_retorno_ja_guardado(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    documento.resposta_bruta = {"xMotivo": "guardado"}
    await sessao_db.commit()
    for cstat, esperado in (
        ("101", {"xMotivo": "guardado", "consulta_encerrada": "101"}),
        ("100", {"xMotivo": "guardado"}),
    ):
        _sefaz_responde(transporte_falso, chave, cstat)
        await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
        assert (await _gravado(chave)).resposta_bruta == esperado


@pytest.mark.parametrize(
    "campos",
    [{"codigo_status": "SEM_CONF", "protocolo": None, "xml_autorizado": None}, None],
    ids=["sem autorização", "cancelada com prova"],
)
async def test_documento_sem_autorizacao_vigente_nao_guarda_o_sinal(
    cliente, sessao_db, tenant_pronto, transporte_falso, campos
) -> None:
    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    for campo, valor in (campos or {"codigo_status": "CANCELADA"}).items():
        setattr(documento, campo, valor)
    await sessao_db.commit()
    _sefaz_responde(transporte_falso, chave, "101")
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert (await _gravado(chave)).resposta_bruta is None


async def test_chave_que_nao_e_do_tenant_so_responde(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo="55")
    from tests.impressos_comum import chave_do_xml

    chave = chave_do_xml(PDF_V2["nfe"][1]())
    _sefaz_responde(transporte_falso, chave, "101")
    assert (await _consultar_nota(cliente, tenant_pronto, "nfe", chave))["cstat"] == "101"


async def test_consulta_de_homologacao_nao_marca_nota_de_producao(sessao_db, tenant_pronto) -> None:
    """A rota já consulta no ambiente gravado; a gravação confere outra vez."""
    from app.nfe.reconciliacao import registrar_consulta

    tipo, xml, _ = PDF_V2["nfe"]
    documento = await _documento(
        sessao_db, tenant_pronto, tipo, xml(), ambiente=AmbienteFiscal.PRODUCAO
    )
    for ambiente, esperado in (
        (AmbienteFiscal.HOMOLOGACAO, None),
        (AmbienteFiscal.PRODUCAO, {"consulta_encerrada": "101"}),
    ):
        await registrar_consulta(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=documento.chave or "",
            ambiente=ambiente,
            cstat="101",
        )
        assert (await _gravado(documento.chave or "")).resposta_bruta == esperado


# --------------------------------------------------------------------------- CT-e, CT-e OS e MDF-e

TRANSPORTES = {
    "cte": TipoDocumento.CTE,
    "cteos": TipoDocumento.CTE_OS,
    "cte-simplificado": TipoDocumento.CTE,
    "mdfe": TipoDocumento.MDFE,
}


@pytest.fixture
async def sefaz(app_teste, sessao_db, tenant_pronto, transporte_falso):
    autorizador = await preparar(sessao_db, transporte_falso)

    class Duble:
        async def enviar(self, **pedido: Any) -> bytes:
            return await autorizador(**pedido)

    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = Duble
    yield autorizador
    app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)


def _encerra(cstat: str, *, com_protocolo: bool):
    def troca(raiz: etree._Element) -> None:
        raiz.find("{*}cStat").text = cstat
        raiz.find("{*}xMotivo").text = "Encerrado no autorizador"
        if not com_protocolo:
            for no in raiz.findall("{*}protCTe") + raiz.findall("{*}protMDFe"):
                raiz.remove(no)

    return troca


async def _consultar(cliente, tenant, tipo: TipoDocumento, chave: str) -> Any:
    return await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": tipo.value, "chave": chave, "uf": "GO", "ambiente": "2"},
        headers=tenant["cabecalho"],
    )


@pytest.mark.parametrize("com_protocolo", [True, False], ids=["com protocolo", "sem protocolo"])
@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_transporte_encerrado_na_consulta_sai_a_confirmar_ate_ser_desmentido(
    cliente, tenant_pronto, sefaz, modelo, com_protocolo
) -> None:
    """O autorizador devolve o protocolo da autorização (100) junto do 101 da consulta: vale o da consulta."""
    tipo = TRANSPORTES[modelo]
    doc = await autorizado(cliente, tenant_pronto, modelo)
    chave, rota = doc["chave"], f"/v2/{modelo}/documentos/{doc['referencia']}/pdf"
    prova = _prova(await _gravado(chave))
    antes = await _pdf(cliente, tenant_pronto, rota)

    sefaz.troca_na_consulta = _encerra("101", com_protocolo=com_protocolo)
    resposta = await _consultar(cliente, tenant_pronto, tipo, chave)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("101", False)
    assert corpo["motivo"] == "Encerrado no autorizador" and corpo["protocolo"] == prova[1]
    marcado = await _pdf(cliente, tenant_pronto, rota)
    assert (antes[0], marcado[0]) == ("", A_CONFIRMAR) and marcado[1] != antes[1]
    assert _prova(await _gravado(chave)) == prova

    sefaz.troca_na_consulta = None
    corpo = (await _consultar(cliente, tenant_pronto, tipo, chave)).json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("100", True)
    assert await _pdf(cliente, tenant_pronto, rota) == antes


async def test_encerrado_com_protocolo_de_outra_autorizacao_nao_marca(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")

    def troca(raiz: etree._Element) -> None:
        _encerra("101", com_protocolo=True)(raiz)
        next(raiz.iter("{*}nProt")).text = "152269999999999"

    sefaz.troca_na_consulta = troca
    resposta = await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, doc["chave"])
    assert resposta.status_code == 422, resposta.text
    assert (await _gravado(doc["chave"])).resposta_bruta is None


async def test_autorizacao_achada_so_na_consulta_ja_nasce_a_confirmar(
    cliente, tenant_pronto, sefaz
) -> None:
    """A emissão caiu e o documento foi cancelado em outro lugar: a consulta traz o protocolo e o 101."""
    from tests.contrato_v2_transportes_comum import emitir, pedido

    sefaz.cai = True
    corpo = pedido("cte")
    await emitir(cliente, tenant_pronto, "cte", corpo)
    (chave,) = sefaz.documentos
    sefaz.troca_na_consulta = _encerra("101", com_protocolo=True)
    resposta = await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, chave)
    assert (resposta.json()["cstat"], resposta.json()["autorizada"]) == ("101", False)
    documento = await _gravado(chave)
    assert documento.xml_autorizado and documento.codigo_status == "AUTORIZADA"
    await ler(
        cliente, tenant_pronto, f"/v2/cte/documentos/{corpo['referencia']}/reconsultar", "post"
    )
    marca, _ = await _pdf(cliente, tenant_pronto, f"/v2/cte/documentos/{corpo['referencia']}/pdf")
    assert marca == A_CONFIRMAR


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_reconsulta_do_evento_no_v2_tambem_guarda_o_sinal(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """O cancelamento pedido aqui não chegou, mas a consulta diz 101 (cancelado por outro sistema): o pedido vira
    `nao_registrado` e o impresso não volta a passar por válido."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    sefaz.processa, sefaz.cai_no_evento = False, True
    await pedir(
        cliente, tenant_pronto, modelo, ref, "cancelamento", {"justificativa": JUSTIFICATIVA}
    )
    await envelhecer()
    sefaz.troca_na_consulta = _encerra("101", com_protocolo=True)
    resposta = await ler(
        cliente,
        tenant_pronto,
        f"/v2/{modelo}/documentos/{ref}/eventos/evento-0001/reconsultar",
        "post",
    )
    assert resposta.json()["estado"] == "nao_registrado", resposta.text
    marca, _ = await _pdf(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{ref}/pdf")
    assert marca == A_CONFIRMAR


# --------------------------------------------------------------------------- NF-e: os outros caminhos de consulta


async def test_reconsulta_do_evento_da_nfe_guarda_o_sinal(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    pedido, _ = await r._evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    prova = _prova(await _gravado(doc["chave"]))
    base = f"/v2/nfe/documentos/{corpo['referencia']}"
    protocolo = r.prot_nfe(doc["chave"], await r._digest(sessao_db, doc["chave"]))
    r._responder(transporte_falso, ret_cons_sit_nfe(doc["chave"], cstat="101", protocolo=protocolo))
    resposta = await cliente.post(
        f"{base}/eventos/{pedido['idempotencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    gravado = await _gravado(doc["chave"])
    assert (gravado.resposta_bruta or {}).get("consulta_encerrada") == "101"
    assert _prova(gravado) == prova and gravado.cancelado_em is None


async def test_prova_completada_por_consulta_que_diz_cancelada_nasce_a_confirmar(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    protocolo = r.prot_nfe(
        doc["chave"], await r._digest(sessao_db, doc["chave"]), nprot="152260000000003"
    )
    r._responder(transporte_falso, ret_cons_sit_nfe(doc["chave"], cstat="101", protocolo=protocolo))
    base = f"/v2/nfe/documentos/{corpo['referencia']}"
    await cliente.post(f"{base}/reconsultar", headers=tenant_pronto["cabecalho"])
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == A_CONFIRMAR


async def test_autorizacao_gravada_durante_a_consulta_101_guarda_o_sinal(
    sessao_db, tenant_pronto
) -> None:
    from tests import test_reconciliacao_corrida as c

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    documento = await c._documento(sessao_db, tenant_id)
    await c._reconciliar(
        sessao_db,
        tenant_id,
        c.Transporte(lambda: c.gravar(documento.id, **c.AUTORIZADA), c._consulta("101")),
    )
    gravado = await _gravado(c.CHAVE_CONSULTA)
    assert gravado.codigo_status == "AUTORIZADA" and gravado.protocolo == c.PROTOCOLO
    assert (gravado.resposta_bruta or {}).get("consulta_encerrada") == "101"
