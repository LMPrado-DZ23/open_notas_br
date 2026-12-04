from __future__ import annotations

import pytest
from app.cte.consulta_situacao import interpretar_retorno as interpretar_cte
from app.cte.consulta_situacao import montar_cons_sit_cte
from app.mdfe.consulta_situacao import interpretar_retorno as interpretar_mdfe
from app.mdfe.consulta_situacao import montar_cons_sit_mdfe
from lxml import etree

CHAVE = "5" * 44


def envelope(documento: str, protocolo: str = "protCTe", cstat: str = "100") -> bytes:
    ns = (
        "http://www.portalfiscal.inf.br/cte"
        if documento == "cte"
        else "http://www.portalfiscal.inf.br/mdfe"
    )
    chave = "chCTe" if documento == "cte" else "chMDFe"
    raiz = "retConsSitCTe" if documento == "cte" else "retConsSitMDFe"
    prot = "protCTe" if documento == "cte" else "protMDFe"
    return (
        f'<{raiz} xmlns="{ns}"><tpAmb>2</tpAmb><cStat>{cstat}</cStat>'
        f"<xMotivo>Motivo externo</xMotivo>"
        f'<{prot} versao="4.00"><infProt><{chave}>{CHAVE}</{chave}>'
        f"<nProt>135260000000001</nProt><cStat>{cstat}</cStat>"
        f"<xMotivo>Motivo do protocolo</xMotivo></infProt></{prot}></{raiz}>"
    ).encode()


class TestPedidos:
    def test_cte_valida_no_xsd(self) -> None:
        xml = montar_cons_sit_cte(chave=CHAVE)
        schema = etree.XMLSchema(etree.parse("src/notasbr/schemas/cte-4.00/consSitCTe_v4.00.xsd"))
        assert schema.validate(etree.fromstring(xml))

    def test_mdfe_valida_no_xsd(self) -> None:
        xml = montar_cons_sit_mdfe(chave=CHAVE)
        schema = etree.XMLSchema(etree.parse("src/notasbr/schemas/mdfe-3.00/consSitMDFe_v3.00.xsd"))
        assert schema.validate(etree.fromstring(xml))

    @pytest.mark.parametrize("func", [montar_cons_sit_cte, montar_cons_sit_mdfe])
    def test_chave_e_ambiente_invalidos(self, func) -> None:
        with pytest.raises(ValueError):
            func(chave="1")
        with pytest.raises(ValueError, match="ambiente"):
            func(chave=CHAVE, ambiente="9")


class TestRetornos:
    def test_cte_preserva_protocolo(self) -> None:
        resultado = interpretar_cte(envelope("cte"), chave=CHAVE)
        assert resultado.autorizada is True
        assert resultado.protocolo == "135260000000001"
        assert b"protCTe" in (resultado.protocolo_xml or b"")
        assert resultado.motivo == "Motivo do protocolo"

    def test_mdfe_rejeitado_nao_autoriza(self) -> None:
        resultado = interpretar_mdfe(envelope("mdfe", cstat="244"), chave=CHAVE)
        assert resultado.autorizada is False
        assert resultado.cstat == "244"

    @pytest.mark.parametrize(
        "func, nome", [(interpretar_cte, "retConsSitCTe"), (interpretar_mdfe, "retConsSitMDFe")]
    )
    def test_retorno_malformado_e_doctype(self, func, nome: str) -> None:
        with pytest.raises(ValueError, match="não é"):
            func(b"<outro />", chave=CHAVE)
        with pytest.raises(ValueError, match="DOCTYPE"):
            func(b"<!DOCTYPE x><x />", chave=CHAVE)
        with pytest.raises(ValueError, match="mal formada"):
            func(b"<x", chave=CHAVE)

    def test_retorno_sem_protocolo_nao_autoriza(self) -> None:
        resultado = interpretar_cte(
            b'<retConsSitCTe xmlns="http://www.portalfiscal.inf.br/cte"><cStat>100</cStat>'
            b"<xMotivo>ok</xMotivo></retConsSitCTe>",
            chave=CHAVE,
        )
        assert resultado.autorizada is False
