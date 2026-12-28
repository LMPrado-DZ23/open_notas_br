"""O impresso depois de uma consulta que diz encerrado (101, 102, 151, 155) o documento que está autorizado aqui.

A resposta entra pela rota de consulta. Sem o evento ela não prova o cancelamento: a autorização e o estado ficam, e o
PDF sai "SITUAÇÃO A CONFIRMAR": o 100 de outra consulta não tira a marca. O que a tira está em
`tests/test_impressos_sinal_da_consulta.py`.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.api.v1 import nfe_emissao, transportes_consulta
from app.core import resiliencia
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select, text, update

from tests import nf3e_comum as nf3e
from tests.apoio_origem import ORIGEM
from tests.contrato_v2_comum import situacao as ret_cons_sit_nfe
from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA,
    autorizado,
    envelhecer,
    ler,
    pedir,
    preparar,
)
from tests.dfe_servicos_comum import DOCUMENTOS, IDS
from tests.test_ambiente_fonte_unica import _endpoints
from tests.test_dfe_servicos_fisco import _autorizada as emitir_do_nucleo
from tests.test_impressos_situacao import PDF_V2, _documento, _marca, _registro_v2
from tests.test_nf3e_rotas_v1 import _emitir as emitir_nf3e
from tests.test_nf3e_rotas_v1 import _tenant as tenant_nf3e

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


def _sem_o_instante(resposta_bruta: dict[str, Any] | None) -> dict[str, Any] | None:
    """O que a consulta deixou, conferido que o instante dela veio junto do sinal."""
    if resposta_bruta is None:
        return None
    assert ("consulta_encerrada" in resposta_bruta) == ("consulta_encerrada_em" in resposta_bruta)
    return {c: v for c, v in resposta_bruta.items() if c != "consulta_encerrada_em"}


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
async def test_nota_encerrada_na_consulta_sai_a_confirmar_mesmo_depois_de_um_100(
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

    # Cancelamento não se desfaz: o 100 depois do 101 é resposta mais velha, e a rota o devolve sem apagar o sinal.
    _sefaz_responde(transporte_falso, chave, autoriza)
    resposta = await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert (resposta["cstat"], resposta["autorizada"]) == (autoriza, True)
    assert await _pdf(cliente, tenant_pronto, rota) == marcado


async def test_a_consulta_preserva_o_retorno_ja_guardado(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    documento.resposta_bruta = {"xMotivo": "guardado"}
    await sessao_db.commit()
    for cstat, esperado in (
        ("100", {"xMotivo": "guardado"}),
        ("101", {"xMotivo": "guardado", "consulta_encerrada": "101"}),
        ("151", {"xMotivo": "guardado", "consulta_encerrada": "101"}),
        ("100", {"xMotivo": "guardado", "consulta_encerrada": "101"}),
    ):
        _sefaz_responde(transporte_falso, chave, cstat)
        await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
        assert _sem_o_instante((await _gravado(chave)).resposta_bruta) == esperado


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
    from app.nfe.evento_servico import registrar_consulta

    tipo, xml, _ = PDF_V2["nfe"]
    documento = await _documento(
        sessao_db, tenant_pronto, tipo, xml(), ambiente=AmbienteFiscal.PRODUCAO
    )
    envelope = etree.fromstring(ret_cons_sit_nfe(documento.chave or "", cstat="101"))
    resposta = etree.tostring(envelope.find(".//{*}retConsSitNFe"))
    for ambiente, esperado in (
        (AmbienteFiscal.HOMOLOGACAO, None),
        (AmbienteFiscal.PRODUCAO, {"consulta_encerrada": "101"}),
    ):
        await registrar_consulta(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=documento.chave or "",
            ambiente=ambiente,
            resposta=resposta,
            origem=ORIGEM,
        )
        gravado = await _gravado(documento.chave or "")
        assert _sem_o_instante(gravado.resposta_bruta) == esperado


def _de_outro_ambiente(transporte_falso) -> None:
    """A mesma resposta, com o `tpAmb` de produção."""
    original = transporte_falso["impl"]

    async def responder(**pedido: Any) -> bytes:
        resposta = await original(**pedido)
        assert b"<tpAmb>2</tpAmb>" in resposta
        return resposta.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>", 1)

    transporte_falso["impl"] = responder


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nota_com_resposta_de_outro_ambiente_nao_grava_nada(
    cliente, sessao_db, tenant_pronto, transporte_falso, modelo
) -> None:
    chave, _ = await _nota(sessao_db, tenant_pronto, modelo)
    _sefaz_responde(transporte_falso, chave, "101")
    _de_outro_ambiente(transporte_falso)
    resposta = await cliente.get(
        f"/v1/{modelo}/{chave}/situacao", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL", resposta.text
    assert "outro ambiente" in resposta.json()["detail"]
    assert (await _gravado(chave)).resposta_bruta is None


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


async def _consultar(cliente, tenant, tipo: TipoDocumento, chave: str, ambiente: str = "2") -> Any:
    return await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": tipo.value, "chave": chave, "uf": "GO", "ambiente": ambiente},
        headers=tenant["cabecalho"],
    )


@pytest.mark.parametrize("com_protocolo", [True, False], ids=["com protocolo", "sem protocolo"])
@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_transporte_encerrado_na_consulta_sai_a_confirmar_mesmo_depois_de_um_100(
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
    assert await _pdf(cliente, tenant_pronto, rota) == marcado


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


@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_transporte_consultado_em_outro_ambiente_nao_marca(
    cliente, sessao_db, tenant_pronto, sefaz, modelo
) -> None:
    """O documento é de homologação: o que a produção responde sobre a chave não fala dele."""
    tipo = TRANSPORTES[modelo]
    doc = await autorizado(cliente, tenant_pronto, modelo)
    antes = await _gravado(doc["chave"])

    def producao(raiz: etree._Element) -> None:
        _encerra("101", com_protocolo=False)(raiz)
        raiz.find("{*}tpAmb").text = "1"

    sefaz.troca_na_consulta = producao
    divergente = await _consultar(cliente, tenant_pronto, tipo, doc["chave"])
    assert divergente.status_code == 422, divergente.text
    servico, fiscal = {
        TipoDocumento.CTE: (ServicoSefaz.CTE_CONSULTA_PROTOCOLO, "57"),
        TipoDocumento.CTE_OS: (ServicoSefaz.CTE_CONSULTA_PROTOCOLO, "67"),
        TipoDocumento.MDFE: (ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, "58"),
    }[tipo]
    await _endpoints(sessao_db, servico, modelo=fiscal)
    outro = await _consultar(cliente, tenant_pronto, tipo, doc["chave"], ambiente="1")
    assert outro.status_code == 404, outro.text
    assert "no ambiente consultado" in outro.json()["detail"]
    depois = await _gravado(doc["chave"])
    assert depois.resposta_bruta == antes.resposta_bruta and _prova(depois) == _prova(antes)


@pytest.mark.parametrize("ordem", [("101", "100"), ("100", "101")], ids="-".join)
@pytest.mark.parametrize("modelo", ["nfe", "cte"])
async def test_consultas_ao_mesmo_tempo_guardam_o_encerramento(
    cliente, sessao_db, tenant_pronto, transporte_falso, sefaz, modelo, ordem
) -> None:
    """As duas respostas já chegaram e disputam a linha travada; em qualquer ordem o sinal fica."""
    if modelo == "nfe":
        chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    else:
        chave = (await autorizado(cliente, tenant_pronto, "cte"))["chave"]

    async def consultar(cstat: str) -> None:
        if modelo == "nfe":
            _sefaz_responde(transporte_falso, chave, cstat)
            await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
            return
        sefaz.troca_na_consulta = _encerra(cstat, com_protocolo=True)
        resposta = await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, chave)
        assert resposta.status_code == 200, resposta.text

    esperando = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock'"
    )
    pedidos = []
    async with obter_sessionmaker()() as trava, obter_sessionmaker()() as olho:
        await trava.execute(
            select(FiscalDocument.id).where(FiscalDocument.chave == chave).with_for_update()
        )
        for posicao, cstat in enumerate(ordem, start=1):
            pedidos.append(asyncio.create_task(consultar(cstat)))
            async with asyncio.timeout(60):
                while await olho.scalar(esperando) < posicao:
                    assert not pedidos[-1].done(), pedidos[-1].result()
                    await olho.rollback()
                    await asyncio.sleep(0.01)
                await olho.rollback()
        await trava.commit()
        await asyncio.gather(*pedidos)
    assert (await _gravado(chave)).resposta_bruta["consulta_encerrada"] == "101"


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


# --------------------------------------------------------------------------- NFCom, NFAg, NFGás e NF3e


def _producao(resposta: bytes) -> bytes:
    assert b"<tpAmb>2</tpAmb>" in resposta
    return resposta.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>", 1)


@pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)
async def test_nucleo_com_resposta_de_outro_ambiente_nao_grava_nada(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await emitir_do_nucleo(cliente, tenant, transporte_falso, doc)
    antes = _prova(await _gravado(chave))
    for troca, status in ((_producao, 504), (bytes, 200)):
        doc.autorizador(
            transporte_falso,
            consulta=lambda corpo, troca=troca: troca(doc.comum.ret_cons_sit(chave, cstat="101")),
        )
        resposta = await cliente.post(
            f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"]
        )
        assert resposta.status_code == status, resposta.text
        assert (_prova(await _gravado(chave)) == antes) is (status == 504)


async def test_nf3e_com_resposta_de_outro_ambiente_nao_grava_nada(
    cliente, sessao_db, app_teste
) -> None:
    sessao_db.add_all(nf3e.endpoints())
    await sessao_db.commit()
    tenant = await tenant_nf3e(cliente, sessao_db, "nf3e-a")
    falso = nf3e.AutorizadorFalso(recepcao=lambda chave: nf3e.ret_nf3e(chave))
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    chave = (await emitir_nf3e(cliente, tenant)).json()["chave"]
    antes = _prova(await _gravado(chave))
    certa = nf3e.ret_cons_sit(chave, "101")
    for resposta, status in ((_producao(certa), 504), (certa, 200)):
        falso.respostas["consulta"] = resposta
        consulta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=tenant["cabecalho"])
        assert consulta.status_code == status, consulta.text
        assert (_prova(await _gravado(chave)) == antes) is (status == 504)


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


async def test_reconsulta_do_evento_nao_desfaz_o_que_outro_gravou_durante_a_consulta(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    pedido, _ = await r._evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )

    async def responder(**_: Any) -> bytes:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(FiscalDocument)
                .where(FiscalDocument.chave == doc["chave"])
                .values(resposta_bruta={"de_outro": "1"})
            )
            await outra.commit()
        return ret_cons_sit_nfe(doc["chave"], cstat="101")

    transporte_falso["impl"] = responder
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert _sem_o_instante((await _gravado(doc["chave"])).resposta_bruta) == {
        "de_outro": "1",
        "consulta_encerrada": "101",
    }


async def test_reconsulta_da_nfe_com_resposta_de_outro_ambiente_nao_grava_nada(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    pedido, _ = await r._evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    antes = (await _gravado(doc["chave"])).resposta_bruta
    _sefaz_responde(transporte_falso, doc["chave"], "101")
    _de_outro_ambiente(transporte_falso)
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 504, resposta.text
    assert (await _gravado(doc["chave"])).resposta_bruta == antes


async def test_reconciliacao_com_resposta_de_outro_ambiente_nao_grava_nada(
    sessao_db, tenant_pronto
) -> None:
    from tests import test_reconciliacao_corrida as c

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await c._documento(sessao_db, tenant_id)

    async def nada() -> None: ...

    resposta = c._consulta("100").replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")
    with pytest.raises(ValueError, match="outro ambiente"):
        await c._reconciliar(sessao_db, tenant_id, c.Transporte(nada, resposta))
    assert (await _gravado(c.CHAVE_CONSULTA)).codigo_status == "SEM_CONF"


async def test_prova_completada_por_consulta_que_diz_cancelada_nasce_a_confirmar(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    protocolo = r.prot_nfe(
        doc["chave"], await r._digest(sessao_db, doc["chave"]), nprot=doc["prova"]["nProt"]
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
    resultado = await c._reconciliar(
        sessao_db,
        tenant_id,
        c.Transporte(lambda: c.gravar(documento.id, **c.AUTORIZADA), c._consulta("101")),
    )
    # O resultado descreve a autorização gravada, como sempre: aqui ninguém pediu a confirmação.
    assert (resultado.autorizada, resultado.confirmacao) == (True, False)
    gravado = await _gravado(c.CHAVE_CONSULTA)
    assert gravado.codigo_status == "AUTORIZADA" and gravado.protocolo == c.PROTOCOLO
    assert (gravado.resposta_bruta or {}).get("consulta_encerrada") == "101"
