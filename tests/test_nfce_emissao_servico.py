"""Emissão NFC-e pelo serviço com transporte e certificados exclusivamente sintéticos."""

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe import numeracao
from app.nfe.pedido import PedidoNfceIn, PedidoNfeIn
from app.nfe.servico import emitir
from lxml import etree

from tests.test_nfe_emissao_servico import (
    PEDIDO,
    TransporteDerivaChave,
    TransporteFalso,
    _autorizada,
    _retorno,
    _tenant,
)
from tests.test_nfe_emissao_servico import certificado as certificado
from tests.test_numeracao_nfe import CNPJ


async def test_emissao_nfce_duas_consecutivas(sessao_db, certificado):
    tenant_id = await _tenant(sessao_db)
    transporte = TransporteDerivaChave(
        lambda chave: _autorizada(chave).replace(b"<cStat>100</cStat>", b"<cStat>104</cStat>", 1)
    )
    pedido = PedidoNfceIn.model_validate(
        {
            **PEDIDO,
            "modelo": "65",
            "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
            "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        }
    )
    for numero in (1, 2):
        resposta = await emitir(
            sessao_db,
            tenant_id=tenant_id,
            pedido=pedido,
            certificado=certificado,
            transporte=transporte,
            url="https://sefaz.example.invalid/ws",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )
        await sessao_db.commit()
        sessao_db.expire_all()
        documento = await sessao_db.get(FiscalDocument, resposta.documento_id)
        assert documento is not None
        assert resposta.autorizada is True
        assert resposta.numero == numero
        assert resposta.chave[20:22] == "65"
        assert documento.tipo_documento is TipoDocumento.NFCE
        assert documento.protocolo == resposta.protocolo
        assert documento.chave == resposta.chave
        assert documento.xml_autorizado == resposta.xml_autorizado.decode()
        xml = etree.fromstring(resposta.xml_autorizado)
        ns = {"n": "http://www.portalfiscal.inf.br/nfe"}
        assert xml.findtext(".//n:ide/n:mod", namespaces=ns) == "65"
        assert xml.findtext(".//n:qrCode", namespaces=ns)
    assert len(transporte.enviados) == 2


async def test_nfce_offline_recusa_antes_de_numerar(sessao_db, certificado):
    tenant_id = await _tenant(sessao_db)
    transporte = TransporteFalso(_retorno("<cStat>100</cStat>"))
    pedido = PedidoNfceIn.model_validate(
        {
            **PEDIDO,
            "modelo": "65",
            "tipo_emissao": "9",
            "contingencia": {
                "dh_cont": "2026-01-02T08:00:00-03:00",
                "justificativa": "SEFAZ sem resposta no PDV",
            },
            "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
            "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        }
    )
    with pytest.raises(ErroDeCliente) as erro:
        await emitir(
            sessao_db,
            tenant_id=tenant_id,
            pedido=pedido,
            certificado=certificado,
            transporte=transporte,
            url="https://sefaz.example.invalid/ws",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )
    assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO
    assert transporte.enviados == []
    assert (
        await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=65) == 1
    )
    assert (
        await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=55) == 1
    )


async def test_pedido_nfe_com_modelo65_continua_recusado(sessao_db, certificado):
    tenant_id = await _tenant(sessao_db)
    transporte = TransporteFalso(_retorno("<cStat>100</cStat>"))
    pedido = PedidoNfeIn.model_validate({**PEDIDO, "modelo": "65"})
    with pytest.raises(ErroDeCliente) as erro:
        await emitir(
            sessao_db,
            tenant_id=tenant_id,
            pedido=pedido,
            certificado=certificado,
            transporte=transporte,
            url="https://sefaz.example.invalid/ws",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )
    assert erro.value.codigo is CodigoErro.NFCE_NAO_SUPORTADA
    assert transporte.enviados == []
