"""Contrato local de autorização assíncrona e consulta de recibo NFC-e."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.db.models.enums import StatusConsultaReciboNfce
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_consulta_recibo import NfceConsultaRecibo
from app.nfe import consulta_recibo_nfce_offline
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import retorno_nfe, tenant_com_escopo
from tests.test_nfce_emitir_rota import _endpoint_nfce, _pedido_nfce

RECIBO = "123456789012345"


async def _retorno_assincrono(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
    raiz = etree.fromstring(corpo)
    assert raiz.xpath("//*[local-name()='indSinc']/text()") == ["0"]
    return retorno_nfe(
        f"<cStat>105</cStat><xMotivo>Lote em processamento</xMotivo><nRec>{RECIBO}</nRec>"
    )


async def test_nfce_assincrona_persiste_recibo_e_simula_consulta(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = _retorno_assincrono

    emissao = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(sincrono=False),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-recibo-0001"},
    )

    assert emissao.status_code == 201, emissao.text
    corpo_emissao = emissao.json()
    assert corpo_emissao["autorizada"] is False
    assert corpo_emissao["cstat"] == "105"
    assert corpo_emissao["recibo"] == RECIBO
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == corpo_emissao["chave"])
    )
    assert documento is not None
    assert documento.recibo == RECIBO
    assert documento.protocolo is None

    enfileirada = await cliente.post(
        f"/v1/nfce/{corpo_emissao['chave']}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    assert enfileirada.status_code == 200, enfileirada.text
    assert enfileirada.json()["status"] == StatusConsultaReciboNfce.PENDENTE.value

    processada = await cliente.post(
        f"/v1/nfce/{corpo_emissao['chave']}/recibo/simular",
        json={"cstat": "104", "motivo": "Lote processado sinteticamente"},
        headers=tenant_pronto["cabecalho"],
    )
    assert processada.status_code == 200, processada.text
    assert processada.json()["status"] == StatusConsultaReciboNfce.SIMULADO_PROCESSADO.value
    assert processada.json()["autorizada"] is False

    autorizada = await cliente.post(
        f"/v1/nfce/{corpo_emissao['chave']}/recibo/simular",
        json={"cstat": "100", "motivo": "Autorização sintética"},
        headers=tenant_pronto["cabecalho"],
    )
    assert autorizada.status_code == 200, autorizada.text
    assert autorizada.json()["status"] == StatusConsultaReciboNfce.SIMULADO_AUTORIZADO.value
    assert autorizada.json()["autorizada"] is False
    assert autorizada.json()["protocolo"] is None

    await sessao_db.refresh(documento)
    assert documento.protocolo is None
    assert documento.xml_autorizado is None
    consulta = await sessao_db.scalar(
        select(NfceConsultaRecibo).where(NfceConsultaRecibo.chave == corpo_emissao["chave"])
    )
    assert consulta is not None
    assert consulta.tentativas == 2
    assert consulta.simulada is True


async def test_nfce_consulta_recibo_e_idempotente_e_rejeita_recibo_divergente(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = _retorno_assincrono
    emissao = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(sincrono=False),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-recibo-0002"},
    )
    chave = emissao.json()["chave"]
    primeira = await cliente.post(
        f"/v1/nfce/{chave}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    segunda = await cliente.post(
        f"/v1/nfce/{chave}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    divergente = await cliente.post(
        f"/v1/nfce/{chave}/recibo",
        json={"recibo": "999999999999999"},
        headers=tenant_pronto["cabecalho"],
    )

    assert primeira.status_code == 200
    assert segunda.status_code == 200
    assert segunda.json()["status"] == StatusConsultaReciboNfce.PENDENTE.value
    assert divergente.status_code == 422

    outro_tenant = await tenant_com_escopo(cliente)
    vazia = await cliente.get(
        f"/v1/nfce/{chave}/recibo",
        headers=outro_tenant["cabecalho"],
    )
    assert vazia.status_code == 404


async def test_nfce_consulta_recibo_nao_substitui_desfecho_final(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = _retorno_assincrono
    emissao = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(sincrono=False),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-recibo-0003"},
    )
    chave = emissao.json()["chave"]
    await cliente.post(
        f"/v1/nfce/{chave}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    await cliente.post(
        f"/v1/nfce/{chave}/recibo/simular",
        json={"cstat": "106"},
        headers=tenant_pronto["cabecalho"],
    )
    conflito = await cliente.post(
        f"/v1/nfce/{chave}/recibo/simular",
        json={"cstat": "100"},
        headers=tenant_pronto["cabecalho"],
    )
    assert conflito.status_code == 422


async def test_nfce_consulta_recibo_exige_documento_em_processamento(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_nfe("<cStat>225</cStat><xMotivo>Rejeitada</xMotivo>")
    emissao = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-recibo-0004"},
    )
    resposta = await cliente.post(
        f"/v1/nfce/{emissao.json()['chave']}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422


async def test_nfce_consulta_recibo_cobre_validacoes_e_rejeicao_sintetica(
    cliente, tenant_pronto, sessao_db, transporte_falso, monkeypatch
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = _retorno_assincrono
    emissao = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(sincrono=False),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-recibo-0005"},
    )
    chave = emissao.json()["chave"]
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    chave_inexistente = "0" * 20 + "65" + "0" * 22

    with pytest.raises(consulta_recibo_nfce_offline.ConsultaReciboInvalida):
        await consulta_recibo_nfce_offline.enfileirar(
            sessao_db, tenant_id=tenant_id, chave="55", recibo=RECIBO
        )
    with pytest.raises(consulta_recibo_nfce_offline.ConsultaReciboInvalida):
        await consulta_recibo_nfce_offline.enfileirar(
            sessao_db, tenant_id=tenant_id, chave=chave, recibo="invalido"
        )
    with pytest.raises(consulta_recibo_nfce_offline.DocumentoNaoEncontrado):
        await consulta_recibo_nfce_offline.enfileirar(
            sessao_db, tenant_id=tenant_id, chave=chave_inexistente, recibo=RECIBO
        )

    ausente = await cliente.post(
        f"/v1/nfce/{chave_inexistente}/recibo",
        json={"recibo": RECIBO},
        headers=tenant_pronto["cabecalho"],
    )
    assert ausente.status_code == 404
    simular_ausente = await cliente.post(
        f"/v1/nfce/{chave_inexistente}/recibo/simular",
        json={"cstat": "105"},
        headers=tenant_pronto["cabecalho"],
    )
    assert simular_ausente.status_code == 404

    await consulta_recibo_nfce_offline.enfileirar(
        sessao_db, tenant_id=tenant_id, chave=chave, recibo=RECIBO
    )

    async def obter_com_recibo_divergente(*args, **kwargs):
        return SimpleNamespace(recibo="999999999999999")

    with monkeypatch.context() as contexto:
        contexto.setattr(consulta_recibo_nfce_offline, "obter", obter_com_recibo_divergente)
        with pytest.raises(consulta_recibo_nfce_offline.ConflitoConsultaRecibo):
            await consulta_recibo_nfce_offline.enfileirar(
                sessao_db, tenant_id=tenant_id, chave=chave, recibo=RECIBO
            )

    consulta = await cliente.get(f"/v1/nfce/{chave}/recibo", headers=tenant_pronto["cabecalho"])
    assert consulta.status_code == 200
    rejeitada = await consulta_recibo_nfce_offline.simular_retorno(
        sessao_db, tenant_id=tenant_id, chave=chave, cstat="999"
    )
    assert rejeitada.status == StatusConsultaReciboNfce.SIMULADO_REJEITADO
    with pytest.raises(consulta_recibo_nfce_offline.ConsultaReciboInvalida):
        await consulta_recibo_nfce_offline.simular_retorno(
            sessao_db, tenant_id=tenant_id, chave=chave, cstat="99"
        )

    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    documento.protocolo = "100000000000001"
    await sessao_db.commit()
    with pytest.raises(consulta_recibo_nfce_offline.ConsultaReciboInvalida):
        await consulta_recibo_nfce_offline.enfileirar(
            sessao_db, tenant_id=tenant_id, chave=chave, recibo=RECIBO
        )


def test_consulta_recibo_cobre_modelo_invalido_e_lote_em_processamento() -> None:
    chave_nfe = "5" * 20 + "55" + "5" * 22
    with pytest.raises(consulta_recibo_nfce_offline.ConsultaReciboInvalida, match="não é NFC-e"):
        consulta_recibo_nfce_offline._validar_chave(chave_nfe)
    assert (
        consulta_recibo_nfce_offline._status_do_retorno("103")
        == StatusConsultaReciboNfce.SIMULADO_PROCESSANDO
    )
