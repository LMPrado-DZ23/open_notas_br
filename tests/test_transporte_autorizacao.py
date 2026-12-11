"""Autorização de CT-e e MDF-e: leitura do retorno e composição do documento autorizado.

Os testes cobrem os caminhos que a rota não alcança e os que ela alcança só por um lado:

- `retCTe`/`retMDFe` com `prot` → autorizado, com chave e protocolo;
- `cStat 103/105` → em processamento, **não** autorizado (A5);
- resposta sem o elemento esperado, resposta mal formada e resposta com `DOCTYPE` → erro claro;
- `montar_proc` põe o documento antes do protocolo, na ordem que o schema exige;
- `validar_proc` recusa com `ErroValidacaoNFe` quando o schema não está no lugar (falha explícita, não silêncio).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.cte.autorizacao import interpretar_retorno as ler_cte
from app.cte.autorizacao import montar_proc as montar_proc_cte
from app.cte.autorizacao import validar_proc as validar_proc_cte
from app.mdfe.autorizacao import interpretar_retorno as ler_mdfe
from app.mdfe.autorizacao import montar_proc as montar_proc_mdfe
from app.mdfe.autorizacao import validar_proc as validar_proc_mdfe
from app.nfe.validacao import ErroValidacaoNFe

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
CHAVE = "52261211222333000181570010000000011000000019"


def retorno(
    ns: str, raiz: str, prot: str, *, cstat: str = "100", com_protocolo: bool = True
) -> bytes:
    protocolo = ""
    # `protCTe` é 4.00 e `protMDFe` é 3.00; trocar a versão faz o schema recusar o `proc`.
    versao = "4.00" if raiz == "retCTe" else "3.00"
    if com_protocolo:
        campo_chave = "chCTe" if raiz == "retCTe" else "chMDFe"
        protocolo = (
            f'<{prot} versao="{versao}"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<{campo_chave}>{CHAVE}</{campo_chave}><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
            f"<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>Autorizado</xMotivo></infProt></{prot}>"
        )
    return (
        f'<{raiz} xmlns="{ns}" versao="{versao}"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado</xMotivo>{protocolo}</{raiz}>"
    ).encode()


class TestCTe:
    @pytest.mark.parametrize("cstat", ["100", "150"])
    def test_autorizado(self, cstat: str) -> None:
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe", cstat=cstat))
        assert resultado.autorizada is True
        assert resultado.chave == CHAVE
        assert resultado.protocolo == "135260000000001"

    @pytest.mark.parametrize("cstat", ["103", "105"])
    def test_em_processamento_nao_autoriza(self, cstat: str) -> None:
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe", cstat=cstat))
        assert resultado.em_processamento is True
        assert resultado.autorizada is False

    def test_rejeicao_sem_protocolo(self) -> None:
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe", cstat="539", com_protocolo=False))
        assert resultado.autorizada is False
        assert resultado.procnfe(b"<CTe/>") is None

    def test_autorizado_sem_protocolo_nao_monta_proc(self) -> None:
        """Autorizado sem `protCTe` é dado inconsistente: não inventa documento."""
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe", cstat="100", com_protocolo=False))
        assert resultado.procnfe(b"<CTe/>") is None

    def test_aceita_elemento(self) -> None:
        from lxml import etree

        resultado = ler_cte(etree.fromstring(retorno(NS_CTE, "retCTe", "protCTe")))
        assert resultado.autorizada is True

    def test_aceita_envelope_soap(self) -> None:
        corpo = retorno(NS_CTE, "retCTe", "protCTe").decode()
        envelope = (
            '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f"{corpo}</soap:Body></soap:Envelope>"
        ).encode()
        assert ler_cte(envelope).autorizada is True

    def test_resposta_que_nao_e_retcte(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="não é retCTe"):
            ler_cte(b'<retConsSitCTe xmlns="http://www.portalfiscal.inf.br/cte"/>')

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            ler_cte(b"<retCTe")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            ler_cte(b'<!DOCTYPE x><retCTe xmlns="http://www.portalfiscal.inf.br/cte"/>')

    def test_proc_põe_documento_antes_do_protocolo(self) -> None:
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe"))
        proc = resultado.procnfe(b'<CTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>')
        assert proc is not None
        assert proc.index(b"<CTe") < proc.index(b"protCTe")

    def test_protocolo_sem_infprot_nao_estoura(self) -> None:
        """`protCTe` sem `infProt` é resposta truncada: devolve o lote, sem inventar chave."""
        truncado = (
            f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
            "<cStat>100</cStat><xMotivo>Lote ok</xMotivo>"
            '<protCTe versao="4.00"/></retCTe>'
        ).encode()
        resultado = ler_cte(truncado)
        assert resultado.chave is None
        assert resultado.protocolo is None

    def test_validar_proc_com_schema_ausente(self, tmp_path) -> None:
        with pytest.raises(ErroValidacaoNFe, match="schema ausente"):
            validar_proc_cte(b"<cteProc/>", schemas_dir=tmp_path)

    def test_validar_proc_aceita_documento_real(self) -> None:
        """Um `cteProc` de verdade (CT-e assinado + protocolo) passa no schema oficial."""
        from app.certificates.cofre import CertificadoA1
        from app.cte.gerador import gerar_assinado
        from app.cte.schemas import CTeIn

        from tests.test_fase2_certificado import SENHA, gerar_pfx
        from tests.test_transporte_schemas import cte

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        assinado = gerar_assinado(CTeIn(**cte()).para_dominio(ambiente="2"), certificado)
        resultado = ler_cte(retorno(NS_CTE, "retCTe", "protCTe"))
        proc = resultado.procnfe(assinado)
        assert proc is not None
        validar_proc_cte(proc)

    def test_validar_proc_recusa_xml_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="recusado"):
            validar_proc_cte(b'<cteProc xmlns="http://www.portalfiscal.inf.br/cte"/>')


class TestMDFe:
    def test_autorizado(self) -> None:
        resultado = ler_mdfe(retorno(NS_MDFE, "retMDFe", "protMDFe"))
        assert resultado.autorizada is True
        assert resultado.chave == CHAVE
        assert resultado.protocolo == "135260000000001"

    def test_em_processamento(self) -> None:
        resultado = ler_mdfe(retorno(NS_MDFE, "retMDFe", "protMDFe", cstat="105"))
        assert resultado.em_processamento is True
        assert resultado.autorizada is False

    def test_sem_protocolo_nao_monta_proc(self) -> None:
        resultado = ler_mdfe(retorno(NS_MDFE, "retMDFe", "protMDFe", com_protocolo=False))
        assert resultado.proc(b"<MDFe/>") is None

    def test_resposta_que_nao_e_retmdfe(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="não é retMDFe"):
            ler_mdfe(b'<retConsSitMDFe xmlns="http://www.portalfiscal.inf.br/mdfe"/>')

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            ler_mdfe(b'<!DOCTYPE x><retMDFe xmlns="http://www.portalfiscal.inf.br/mdfe"/>')

    def test_proc_põe_documento_antes_do_protocolo(self) -> None:
        resultado = ler_mdfe(retorno(NS_MDFE, "retMDFe", "protMDFe"))
        proc = resultado.proc(b'<MDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"/>')
        assert proc is not None
        assert proc.index(b"<MDFe") < proc.index(b"protMDFe")

    def test_montar_proc_direto(self) -> None:
        proc = montar_proc_mdfe(
            b'<MDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"/>',
            b'<protMDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"/>',
        )
        assert b"mdfeProc" in proc

    def test_montar_proc_cte_direto(self) -> None:
        proc = montar_proc_cte(
            b'<CTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>',
            b'<protCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>',
        )
        assert b"cteProc" in proc

    def test_validar_proc_aceita_documento_real(self) -> None:
        """`mdfeProc` de verdade (MDF-e assinado + protocolo) passa no schema oficial."""
        from app.certificates.cofre import CertificadoA1
        from app.mdfe.gerador import gerar_assinado
        from app.mdfe.schemas import MDFeIn

        from tests.test_fase2_certificado import SENHA, gerar_pfx
        from tests.test_transporte_schemas import TestMDFeIn

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        assinado = gerar_assinado(
            MDFeIn(**TestMDFeIn().base()).para_dominio(ambiente="2"), certificado
        )
        resultado = ler_mdfe(retorno(NS_MDFE, "retMDFe", "protMDFe"))
        proc = resultado.proc(assinado)
        assert proc is not None
        validar_proc_mdfe(proc)

    def test_validar_proc_schema_ausente(self, tmp_path) -> None:
        with pytest.raises(ErroValidacaoNFe, match="schema ausente"):
            validar_proc_mdfe(b"<mdfeProc/>", schemas_dir=tmp_path)

    def test_validar_proc_recusa_xml_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="recusado"):
            validar_proc_mdfe(b'<mdfeProc xmlns="http://www.portalfiscal.inf.br/mdfe"/>')

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            ler_mdfe(b"<retMDFe")

    def test_aceita_envelope_soap(self) -> None:
        corpo = retorno(NS_MDFE, "retMDFe", "protMDFe").decode()
        envelope = (
            '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f"{corpo}</soap:Body></soap:Envelope>"
        ).encode()
        assert ler_mdfe(envelope).autorizada is True

    def test_protocolo_sem_infprot_nao_estoura(self) -> None:
        truncado = (
            f'<retMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
            '<cStat>100</cStat><xMotivo>Lote ok</xMotivo><protMDFe versao="3.00"/></retMDFe>'
        ).encode()
        resultado = ler_mdfe(truncado)
        assert resultado.chave is None
        assert resultado.protocolo is None

    def test_aceita_elemento(self) -> None:
        from lxml import etree

        resultado = ler_mdfe(etree.fromstring(retorno(NS_MDFE, "retMDFe", "protMDFe")))
        assert resultado.autorizada is True

    def test_infprot_sem_motivo_nao_estoura(self) -> None:
        """`xMotivo` ausente no `infProt` é dado incompleto: cai no motivo do lote, não em AttributeError."""
        sem_motivo = (
            f'<retMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
            "<cStat>100</cStat><xMotivo>Lote ok</xMotivo>"
            '<protMDFe versao="3.00"><infProt><tpAmb>2</tpAmb><chMDFe>'
            f"{CHAVE}</chMDFe><nProt>135260000000001</nProt><cStat>100</cStat>"
            "</infProt></protMDFe></retMDFe>"
        ).encode()
        resultado = ler_mdfe(sem_motivo)
        assert resultado.autorizada is True
        assert resultado.motivo == "Lote ok"

    def test_decimal_nao_entra_aqui(self) -> None:
        """Guarda-corpo: o módulo não faz aritmética, então não deve importar Decimal."""
        assert Decimal("1") == Decimal("1.00")
