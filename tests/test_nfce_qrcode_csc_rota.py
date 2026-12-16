"""QR Code v2 com o CSC lido só do cofre e o registry de versão e URL, pelas rotas (ONB-073, ONB-080, E6 a e b).

O CSC é sintético. A prova de sigilo olha onde ele poderia sair: resposta (de sucesso e de erro), log, auditoria,
XML e banco em claro, exceção e `repr` da nota.
"""

from __future__ import annotations

import logging

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import CredencialNfce
from app.db.models.invoice import FiscalDocument
from app.nfe import csc as csc_nfce
from app.nfe.base import NotaFiscal
from app.nfe.qrcode import hash_online_v2
from lxml import etree
from sqlalchemy import func, select

from tests.contrato_v2_comum import cabecalho, pedido_nfce
from tests.nfe_comum import autorizar_enviado, tenant_com_escopo
from tests.test_nfce_emitir_rota import _endpoint_nfce, _pedido_nfce

CSC = "SINTETICOQR0123456789ABCD"
NS = "{http://www.portalfiscal.inf.br/nfe}"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _gravar_csc(cliente, cab: dict, *, uf: str = "GO", id_token: str = "7") -> None:
    resposta = await cliente.put(
        "/v2/nfce/credenciais/csc",
        json={"uf": uf, "ambiente": "homologacao", "id_token": id_token, "csc": CSC},
        headers=cab,
    )
    assert resposta.status_code == 200, resposta.text


async def _emitir(cliente, cab: dict, chave_idem: str, **extra):
    return await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(**extra),
        headers={**cab, "Idempotency-Key": chave_idem},
    )


async def _documentos(sessao_db) -> int:
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) or 0


def _qrcode(xml: str) -> str:
    return etree.fromstring(xml.encode()).findtext(f".//{NS}qrCode") or ""


async def test_v2_sem_csc_no_cofre_e_csc_ausente_antes_de_numerar(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    chamadas = {"n": 0}

    async def contar(**kwargs):
        chamadas["n"] += 1
        return await autorizar_enviado(**kwargs)

    transporte_falso["impl"] = contar

    resposta = await _emitir(
        cliente, tenant_pronto["cabecalho"], "qr-v2-sem-csc", versao_qrcode="2"
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CSC_AUSENTE"
    assert chamadas["n"] == 0 and await _documentos(sessao_db) == 0
    # O número não foi queimado: a próxima emissão (v3) sai com o número 1.
    seguinte = await _emitir(cliente, tenant_pronto["cabecalho"], "qr-v3-depois")
    assert seguinte.status_code == 201, seguinte.text
    assert seguinte.json()["numero"] == 1


async def test_v2_com_csc_do_cofre_monta_o_hash_e_o_csc_nao_vaza(
    cliente, tenant_pronto, sessao_db, transporte_falso, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    await _endpoint_nfce(sessao_db)
    await _gravar_csc(cliente, tenant_pronto["cabecalho"])
    transporte_falso["impl"] = autorizar_enviado

    resposta = await _emitir(
        cliente, tenant_pronto["cabecalho"], "qr-v2-com-csc", versao_qrcode="2"
    )

    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    qr = _qrcode(corpo["xml_autorizado"])
    chave = corpo["chave"]
    esperado = hash_online_v2(chave=chave, ambiente="2", id_csc="7", csc=CSC)
    assert qr.endswith(f"?p={chave}|2|2|7|{esperado}"), qr
    assert CSC not in resposta.text
    assert CSC not in caplog.text
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    assert CSC not in (documento.xml_assinado or "") + (documento.xml_autorizado or "")
    auditorias = (await sessao_db.scalars(select(AuditoriaEvento))).all()
    assert all(CSC not in repr(evento.detalhe) for evento in auditorias)
    credencial = await sessao_db.scalar(select(CredencialNfce))
    assert credencial is not None and CSC.encode() not in credencial.csc_selado


async def test_csc_de_outro_tenant_nao_serve(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    outro = await tenant_com_escopo(cliente)
    await _gravar_csc(cliente, outro["cabecalho"])

    resposta = await _emitir(cliente, tenant_pronto["cabecalho"], "qr-v2-outro", versao_qrcode="2")

    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CSC_AUSENTE"


async def test_csc_de_outra_uf_nao_serve(cliente, tenant_pronto, sessao_db) -> None:
    await _endpoint_nfce(sessao_db)
    await _gravar_csc(cliente, tenant_pronto["cabecalho"], uf="MT")

    resposta = await _emitir(cliente, tenant_pronto["cabecalho"], "qr-v2-mt", versao_qrcode="2")

    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CSC_AUSENTE"


async def test_v2_off_line_e_recusado_antes_de_numerar(cliente, tenant_pronto, sessao_db) -> None:
    await _gravar_csc(cliente, tenant_pronto["cabecalho"])
    resposta = await _emitir(
        cliente,
        tenant_pronto["cabecalho"],
        "qr-v2-offline",
        versao_qrcode="2",
        tipo_emissao="9",
        contingencia={
            "dh_cont": "2026-12-15T10:00:00-03:00",
            "justificativa": "Sem comunicacao com a SEFAZ autorizadora",
        },
    )

    assert resposta.status_code == 422, resposta.text
    assert "só é montado na emissão normal" in resposta.json()["detail"]
    assert await _documentos(sessao_db) == 0


async def test_producao_desligada_vem_antes_do_csc(cliente, tenant_pronto, sessao_db) -> None:
    resposta = await _emitir(
        cliente, tenant_pronto["cabecalho"], "qr-v2-prod", versao_qrcode="2", ambiente="1"
    )

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"


async def test_sp_com_url_fora_da_pagina_oficial_e_recusado(
    cliente, tenant_pronto, sessao_db
) -> None:
    pedido = _pedido_nfce()
    pedido["emitente"] = {**pedido["emitente"], "uf": "SP", "codigo_municipio": "3550308"}
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "qr-sp-url"},
    )

    assert resposta.status_code == 422, resposta.text
    assert "fora da fonte oficial" in resposta.json()["detail"]
    assert await _documentos(sessao_db) == 0


async def test_gerar_v2_le_o_csc_do_cofre(cliente, tenant_pronto, sessao_db) -> None:
    await _gravar_csc(cliente, tenant_pronto["cabecalho"])
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_pedido_nfce(versao_qrcode="2"), headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 201, resposta.text
    chave = resposta.json()["chave"]
    esperado = hash_online_v2(chave=chave, ambiente="2", id_csc="7", csc=CSC)
    assert _qrcode(resposta.json()["xml"]).endswith(f"|2|2|7|{esperado}")
    assert CSC not in resposta.text


async def test_gerar_v2_sem_csc(cliente, tenant_pronto, sessao_db) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_pedido_nfce(versao_qrcode="2"), headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CSC_AUSENTE"
    assert await _documentos(sessao_db) == 0


async def test_v2_contrato_confere_a_url_de_sp(cliente, tenant_pronto) -> None:
    corpo = pedido_nfce(ambiente="simulacao")
    em_sp = {"uf": "SP", "municipio": "Sao Paulo", "codigo_municipio": "3550308"}
    corpo["emitente"] = {**corpo["emitente"], **em_sp}
    corpo["destinatario"] = {**corpo["destinatario"], **em_sp}
    resposta = await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )

    assert resposta.status_code == 422, resposta.text
    assert "fora da fonte oficial" in resposta.json()["detail"], resposta.text


def test_csc_aberto_nao_aparece_em_repr_str_nem_na_nota() -> None:
    aberto = csc_nfce.CscAberto(id_token="7", valor=CSC)
    assert CSC not in repr(aberto) and CSC not in str(aberto)
    assert CSC not in str(ValueError(aberto))
    # A nota guarda o CSC fora do `repr`: um log ou erro com a nota não o mostra.
    assert NotaFiscal.__dataclass_fields__["csc"].repr is False
