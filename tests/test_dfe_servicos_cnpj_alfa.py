"""CNPJ com letras na NFAg e na NFGás, pela rota: emitir, ler pela chave, baixar, cancelar e repetir.

Fonte: MOC NFAg 1.00l e NFGas 1.00g, Visão Geral, "Cálculo do dígito verificador do CNPJ Alfanumérico" e "da chave de
acesso" (as letras valem ASCII - 48). A NFCom fica de fora: a NT 2025.001 RTC v1.14a §15 manda não usar as letras até
nova NT (`tests/test_nfcom_contraprova.py` prova a recusa).
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import select

from notasbr.chave import chave_valida, cnpj_da_chave
from tests.dfe_servicos_comum import DOCUMENTOS, Doc
from tests.idempotencia_comum import com_chave
from tests.test_cnpj_alfa_fluxos import (
    DESTINATARIO,
    DESTINATARIO_NA_ENTRADA,
    EMITENTE,
    EMITENTE_NA_ENTRADA,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

COM_LETRAS = [doc for doc in DOCUMENTOS if doc.slug != "nfcom"]

pytestmark = pytest.mark.parametrize("doc", COM_LETRAS, ids=[doc.slug for doc in COM_LETRAS])


async def _tenant(cliente, sessao_db, doc: Doc) -> dict:
    tenant = await doc.tenant(cliente, sessao_db)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(cnpj=EMITENTE), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1-alfa"},
        headers=tenant["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return tenant


def _corpo(doc: Doc, emitente: str = EMITENTE_NA_ENTRADA) -> dict:
    corpo = doc.corpo_v1(CNPJ=emitente)
    corpo["documento"]["dest"].pop("CPF", None)
    corpo["documento"]["dest"]["CNPJ"] = DESTINATARIO_NA_ENTRADA
    return corpo


async def test_ciclo_com_emitente_e_destinatario_de_cnpj_com_letras(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await _tenant(cliente, sessao_db, doc)
    cabecalho = tenant["cabecalho"]
    doc.autorizador(
        transporte_falso,
        recepcao=doc.autoriza,
        evento=lambda corpo: doc.comum.ret_evento(chave),
    )

    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=_corpo(doc), headers=com_chave(cabecalho, "venda-alfa-1")
    )
    # Com ou sem máscara é o mesmo pedido: a repetição devolve a mesma nota.
    repetida = await cliente.post(
        f"/v1/{doc.slug}/emitir",
        json=_corpo(doc, EMITENTE),
        headers=com_chave(cabecalho, "venda-alfa-1"),
    )

    assert emitida.status_code == 200 and emitida.json()["autorizado"] is True, emitida.text
    chave = emitida.json()["chave"]
    assert cnpj_da_chave(chave) == EMITENTE and chave_valida(chave)
    assert repetida.json() == {**emitida.json(), "ja_existia": True}
    gravada = (await sessao_db.scalars(select(FiscalDocument))).one()
    raiz = etree.fromstring(gravada.xml_assinado.encode())
    ns = doc.ns
    assert raiz.findtext(f".//{{{ns}}}emit/{{{ns}}}CNPJ") == EMITENTE
    assert raiz.findtext(f".//{{{ns}}}dest/{{{ns}}}CNPJ") == DESTINATARIO

    lida = await cliente.get(f"/v1/{doc.slug}/{chave.lower()}", headers=cabecalho)
    assert lida.status_code == 200 and lida.json()["chave"] == chave, lida.text
    auxiliar = {"nfag": "danfag", "nfgas": "danfgas"}[doc.slug]
    pdf = await cliente.get(f"/v1/{doc.slug}/{chave}/{auxiliar}", headers=cabecalho)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF"), pdf.text
    cancelada = await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": "erro de faturamento do periodo"},
        headers=cabecalho,
    )
    assert cancelada.status_code == 200 and cancelada.json()["comprovado"] is True, cancelada.text


async def test_v2_emite_e_o_certificado_de_outra_raiz_e_recusado(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await _tenant(cliente, sessao_db, doc)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao", emitente=doc.comum.emitente(CNPJ=EMITENTE))
    emitido = await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
    )
    assert emitido.json()["estado"] == "autorizado", emitido.text
    assert cnpj_da_chave(emitido.json()["chave"]) == EMITENTE

    de_outro = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert de_outro.status_code == 422, de_outro.text
    assert de_outro.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
