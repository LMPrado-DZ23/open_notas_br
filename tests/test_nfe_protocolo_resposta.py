"""Prova de autorização vinculada à emissão, com respostas exclusivamente sintéticas."""

from copy import deepcopy

import pytest
from app.db.models.invoice import FiscalDocument
from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
from app.nfe.reconciliacao import montar_procnfe
from app.nfe.servico import _montar_procnfe
from app.nfe.validacao import MAX_XML_BYTES
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from tests.test_nfe_emissao_servico import (
    NS_NFE,
    TransporteDerivaChave,
    TransporteFalso,
    _autorizada,
    _emitir,
    _retorno,
    _tenant,
)
from tests.test_nfe_emissao_servico import certificado as certificado

NS = {"n": NS_NFE}


def test_montagem_nfeproc_recusa_doctype_antes_de_compor_o_artefato() -> None:
    nfe_com_doctype = (
        b'<!DOCTYPE NFe [<!ENTITY conteudo "nao resolver">]>'
        b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe>&conteudo;</infNFe></NFe>'
    )
    protocolo = (
        b'<protNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">'
        b"<infProt><chNFe>" + b"5" * 44 + b"</chNFe></infProt></protNFe>"
    )

    with pytest.raises(NfeProcInvalido, match="xml_malformado"):
        montar_procnfe(nfe_com_doctype, protocolo)


def test_montagem_nfeproc_recusa_artefato_acima_do_limite() -> None:
    with pytest.raises(NfeProcInvalido, match="tamanho"):
        montar_procnfe(b" " * (MAX_XML_BYTES + 1), b"")


@pytest.mark.parametrize("cstat_interno", ["100", "150"])
async def test_lote104_protocolo_autorizado(sessao_db, certificado, cstat_interno):
    tenant_id = await _tenant(sessao_db)

    def montar_resposta(chave):
        raiz = etree.fromstring(_autorizada(chave))
        raiz.find(".//n:retEnviNFe/n:cStat", NS).text = "104"
        raiz.find(".//n:infProt/n:cStat", NS).text = cstat_interno
        return etree.tostring(raiz)

    r = await _emitir(sessao_db, tenant_id, certificado, TransporteDerivaChave(montar_resposta))
    await sessao_db.commit()
    sessao_db.expire_all()
    documento = await sessao_db.get(FiscalDocument, r.documento_id)
    assert r.autorizada is True
    assert r.cstat == documento.codigo_status == cstat_interno
    assert r.protocolo == documento.protocolo == "135260000000001"
    assert r.xml_autorizado.decode() == documento.xml_autorizado
    proc = etree.fromstring(r.xml_autorizado)
    assert proc.find("n:NFe/n:infNFe", NS).get("Id") == f"NFe{r.chave}"
    assert proc.findtext("n:protNFe/n:infProt/n:chNFe", namespaces=NS) == r.chave
    _, cadeia = certificado.material_para_assinatura()
    XMLVerifier().verify(
        proc.find("n:NFe", NS),
        x509_cert=cadeia[0],
        expect_config=SignatureConfiguration(
            signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
            digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
        ),
    )


async def test_lote104_rejeicao_204_sem_nprot(sessao_db, certificado):
    tenant_id = await _tenant(sessao_db)
    transporte = TransporteDerivaChave(
        lambda chave: _retorno(
            "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
            f"<protNFe><infProt><chNFe>{chave}</chNFe><cStat>204</cStat>"
            "<xMotivo>Duplicidade</xMotivo></infProt></protNFe>"
        )
    )
    r = await _emitir(sessao_db, tenant_id, certificado, transporte)
    await sessao_db.commit()
    sessao_db.expire_all()
    d = await sessao_db.get(FiscalDocument, r.documento_id)
    assert r.cstat == d.codigo_status == "204"
    assert r.motivo == d.mensagem_status == "Duplicidade"
    assert r.autorizada is False
    assert r.protocolo is d.protocolo is None
    assert r.xml_autorizado is d.xml_autorizado is None


async def test_nfeproc_verificado_exige_xsd_e_assinatura(sessao_db, certificado):
    class TransporteProcValido:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raiz = etree.fromstring(corpo)
            inf = raiz.find(f".//{{{NS_NFE}}}infNFe")
            assert inf is not None
            chave = inf.get("Id", "")[3:]
            digest = inf.getparent().findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
            tp_amb = inf.findtext(f"{{{NS_NFE}}}ide/{{{NS_NFE}}}tpAmb")
            assert digest and tp_amb
            return _retorno(
                "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
                f'<protNFe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb>'
                "<verAplic>TESTE</verAplic>"
                f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-05T10:00:00-03:00</dhRecbto>"
                "<nProt>135260000000001</nProt>"
                f"<digVal>{digest}</digVal><cStat>100</cStat>"
                "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
            )

    tenant_id = await _tenant(sessao_db)
    resultado = await _emitir(sessao_db, tenant_id, certificado, TransporteProcValido())
    assert resultado.xml_autorizado is not None

    verificado = verificar_nfeproc(
        resultado.xml_autorizado,
        chave_esperada=resultado.chave,
        tp_amb_esperado="2",
    )

    assert verificado.chave == resultado.chave
    assert verificado.protocolo == "135260000000001"
    assert verificado.autenticidade == "integridade_xml_dsig"


async def test_nfeproc_verificacao_recusa_chave_de_protocolo_divergente(sessao_db, certificado):
    class TransporteProcValido:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raiz = etree.fromstring(corpo)
            inf = raiz.find(f".//{{{NS_NFE}}}infNFe")
            assert inf is not None
            chave = inf.get("Id", "")[3:]
            digest = inf.getparent().findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
            assert digest
            return _retorno(
                "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
                '<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb>'
                "<verAplic>TESTE</verAplic>"
                f"<chNFe>{chave}</chNFe>"
                "<dhRecbto>2026-12-05T10:00:00-03:00</dhRecbto>"
                "<nProt>135260000000001</nProt>"
                f"<digVal>{digest}</digVal><cStat>100</cStat>"
                "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
            )

    tenant_id = await _tenant(sessao_db)
    resultado = await _emitir(sessao_db, tenant_id, certificado, TransporteProcValido())
    assert resultado.xml_autorizado is not None
    adulterado = resultado.xml_autorizado.replace(
        f"<chNFe>{resultado.chave}</chNFe>".encode(),
        f"<chNFe>{'9' * 44}</chNFe>".encode(),
    )

    with pytest.raises(NfeProcInvalido, match="chave_divergente"):
        verificar_nfeproc(
            adulterado,
            chave_esperada=resultado.chave,
            tp_amb_esperado="2",
        )


async def test_lote103_preserva_recibo(sessao_db, certificado):
    tenant_id = await _tenant(sessao_db)
    transporte = TransporteFalso(
        _retorno("<cStat>103</cStat><infRec><nRec>351000000123456</nRec></infRec>")
    )
    r = await _emitir(sessao_db, tenant_id, certificado, transporte)
    assert r.cstat == "103"
    assert r.recibo == "351000000123456"
    assert r.autorizada is False
    assert r.protocolo is r.xml_autorizado is None


@pytest.mark.parametrize(
    "caso",
    [
        "chave_divergente",
        "sem_chave",
        "dois_protocolos",
        "dois_infprot",
        "sem_infprot",
        "nprot_externo",
        "sem_cstat_nota",
        "sem_cstat_lote",
        "lote_rejeitado",
        "lote104_sem_nprot",
    ],
)
async def test_protocolo_inconsistente_nao_autoriza(sessao_db, certificado, caso):
    tenant_id = await _tenant(sessao_db)

    def resposta(chave):
        raiz = etree.fromstring(_autorizada(chave))
        lote = raiz.find(".//n:retEnviNFe", NS)
        protocolo = lote.find("n:protNFe", NS)
        inf = protocolo.find("n:infProt", NS)
        if caso == "chave_divergente":
            inf.find("n:chNFe", NS).text = "9" * 44
        elif caso == "sem_chave":
            inf.remove(inf.find("n:chNFe", NS))
        elif caso == "dois_protocolos":
            lote.append(deepcopy(protocolo))
        elif caso == "dois_infprot":
            protocolo.append(deepcopy(inf))
        elif caso == "sem_infprot":
            protocolo.remove(inf)
        elif caso == "nprot_externo":
            lote.append(inf.find("n:nProt", NS))
        elif caso == "sem_cstat_nota":
            inf.remove(inf.find("n:cStat", NS))
        elif caso == "sem_cstat_lote":
            lote.remove(lote.find("n:cStat", NS))
        elif caso == "lote_rejeitado":
            lote.find("n:cStat", NS).text = "225"
        elif caso == "lote104_sem_nprot":
            lote.find("n:cStat", NS).text = "104"
            inf.remove(inf.find("n:nProt", NS))
        return etree.tostring(raiz)

    r = await _emitir(sessao_db, tenant_id, certificado, TransporteDerivaChave(resposta))
    await sessao_db.commit()
    sessao_db.expire_all()
    d = await sessao_db.get(FiscalDocument, r.documento_id)
    assert r.autorizada is False
    assert r.protocolo is d.protocolo is None
    assert r.xml_autorizado is d.xml_autorizado is None


def test_montagem_nao_remove_protocolo_da_resposta():
    raiz = etree.fromstring(_autorizada("9" * 44))
    antes = etree.tostring(raiz)
    protocolo = raiz.find(".//n:protNFe", NS)
    _montar_procnfe(f'<NFe xmlns="{NS_NFE}"/>'.encode(), protocolo)
    assert etree.tostring(raiz) == antes
