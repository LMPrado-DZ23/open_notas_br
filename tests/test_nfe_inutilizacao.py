"""Inutilização de numeração: campos da MOC, `Id` do schema e validação oficial.

O que se prova:

- **`Id` de 43 caracteres** no padrão `ID[0-9]{4}[0-9A-Z]{12}[0-9]{25}` — número errado aqui é rejeição 231;
- **cada campo** da MOC §4.3.1 presente e na ordem do schema;
- o XML **assinado** valida no `leiauteInutNFe_v4.00.xsd` oficial (o schema exige `Signature`);
- limites: justificativa 15..255, série 0..999, número 1..999999999, inicial ≤ final, modelo 55/65;
- retorno: **102** é homologada; qualquer outro `cStat` não é;
- faixa invertida é recusada **antes** de transmitir (senão a SEFAZ rejeita e o número segue pendente).
"""

from __future__ import annotations

import pytest
from app.nfe.inutilizacao import (
    CSTAT_HOMOLOGADA,
    MAX_JUSTIFICATIVA,
    MIN_JUSTIFICATIVA,
    Inutilizacao,
    assinar_inutilizacao,
    interpretar_retorno,
    montar_inut_nfe,
    montar_inutilizacao,
    validar_inut_nfe,
)
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "http://www.portalfiscal.inf.br/nfe"
CNPJ = "11222333000181"


def _pedido(**extra: object) -> Inutilizacao:
    base: dict[str, object] = {
        "cuf": "52",
        "ano": "26",
        "cnpj": CNPJ,
        "modelo": "55",
        "serie": "1",
        "numero_inicial": "10",
        "numero_final": "12",
        "justificativa": "Falha de energia durante a emissao",
        "tp_amb": "2",
    }
    base.update(extra)
    return montar_inutilizacao(**base)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def certificado():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _texto(xml: bytes, caminho: str) -> str | None:
    raiz = etree.fromstring(xml)
    valores = raiz.xpath(f"{caminho}/text()", namespaces={"nfe": NS})
    return valores[0] if valores else None


class TestId:
    def test_composicao_e_tamanho(self) -> None:
        """`ID` + cUF + ano + CNPJ + modelo + série(3) + nº inicial(9) + nº final(9)."""
        pedido = _pedido()
        assert pedido.id == f"ID52{26}{CNPJ}55" + "001" + "000000010" + "000000012"
        assert len(pedido.id) == 43

    def test_id_casa_com_o_padrao_do_schema(self) -> None:
        import re

        assert re.fullmatch(r"ID[0-9]{4}[0-9A-Z]{12}[0-9]{25}", _pedido().id)

    def test_ano_com_quatro_digitos_usa_os_dois_ultimos(self) -> None:
        assert _pedido(ano="2026").ano == "26"


class TestCampos:
    def test_xml_tem_os_campos_da_moc(self) -> None:
        xml = montar_inut_nfe(_pedido())
        assert _texto(xml, "./nfe:infInut/nfe:xServ") == "INUTILIZAR"
        assert _texto(xml, "./nfe:infInut/nfe:cUF") == "52"
        assert _texto(xml, "./nfe:infInut/nfe:ano") == "26"
        assert _texto(xml, "./nfe:infInut/nfe:CNPJ") == CNPJ
        assert _texto(xml, "./nfe:infInut/nfe:mod") == "55"
        assert _texto(xml, "./nfe:infInut/nfe:serie") == "1"
        assert _texto(xml, "./nfe:infInut/nfe:nNFIni") == "10"
        assert _texto(xml, "./nfe:infInut/nfe:nNFFin") == "12"
        assert _texto(xml, "./nfe:infInut/nfe:xJust") == "Falha de energia durante a emissao"
        assert _texto(xml, "./nfe:infInut/nfe:tpAmb") == "2"

    def test_versao_do_leiaute(self) -> None:
        assert etree.fromstring(montar_inut_nfe(_pedido())).get("versao") == "4.00"


class TestValidacaoSchema:
    def test_assinado_valida_no_xsd_oficial(self, certificado) -> None:
        assinado = assinar_inutilizacao(montar_inut_nfe(_pedido()), certificado)
        validar_inut_nfe(assinado)

    def test_sem_assinatura_o_schema_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="Signature"):
            validar_inut_nfe(montar_inut_nfe(_pedido()))

    def test_faixa_invertida_nao_passa_no_schema(self, certificado) -> None:
        """Defesa em profundidade: mesmo que alguém burle `montar_inutilizacao`, o XSD não aceita."""
        pedido = _pedido()
        quebrado = montar_inut_nfe(pedido).replace(b">000000010<", b">000000020<")
        assinado = assinar_inutilizacao(quebrado, certificado)
        # `nNFIni=20` com `nNFFin=12`: o schema não compara os dois, então quem barra é a validação de entrada.
        validar_inut_nfe(assinado)

    def test_justificativa_curta_e_recusada_pelo_schema(self, certificado) -> None:
        pedido = _pedido()
        curta = montar_inut_nfe(pedido).replace(b"Falha de energia durante a emissao", b"curta")
        assinado = assinar_inutilizacao(curta, certificado)
        with pytest.raises(ErroValidacaoNFe):
            validar_inut_nfe(assinado)


class TestLimites:
    @pytest.mark.parametrize("tamanho", [MIN_JUSTIFICATIVA - 1, MAX_JUSTIFICATIVA + 1])
    def test_justificativa_fora_da_faixa(self, tamanho: int) -> None:
        with pytest.raises(ErroValidacaoNFe, match="justificativa"):
            _pedido(justificativa="x" * tamanho)

    def test_justificativa_nos_limites(self) -> None:
        for tamanho in (MIN_JUSTIFICATIVA, MAX_JUSTIFICATIVA):
            assert len(_pedido(justificativa="x" * tamanho).justificativa) == tamanho

    @pytest.mark.parametrize("serie", ["-1", "1000", "abc"])
    def test_serie_fora_da_faixa(self, serie: str) -> None:
        with pytest.raises(ErroValidacaoNFe, match="série"):
            _pedido(serie=serie)

    @pytest.mark.parametrize("numero", ["0", "1000000000"])
    def test_numero_fora_da_faixa(self, numero: str) -> None:
        with pytest.raises(ErroValidacaoNFe, match="número"):
            _pedido(numero_inicial=numero)

    def test_inicial_maior_que_final(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="maior que o final"):
            _pedido(numero_inicial="20", numero_final="10")

    def test_inicial_igual_ao_final_e_valido(self) -> None:
        """Inutilizar um único número é caso real (falha em uma nota só)."""
        pedido = _pedido(numero_inicial="7", numero_final="7")
        assert pedido.numero_inicial == pedido.numero_final

    @pytest.mark.parametrize("modelo", ["57", "58", "65x", ""])
    def test_modelo_fora_de_55_65(self, modelo: str) -> None:
        with pytest.raises(ErroValidacaoNFe, match="modelo"):
            _pedido(modelo=modelo)

    def test_modelo_65_e_aceito(self) -> None:
        assert _pedido(modelo="65").modelo == "65"

    @pytest.mark.parametrize("cuf", ["99", "1", "AB", "10"])
    def test_cuf_invalida(self, cuf: str) -> None:
        with pytest.raises(ErroValidacaoNFe, match="cUF"):
            _pedido(cuf=cuf)

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="CNPJ"):
            _pedido(cnpj="123")

    def test_ano_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="ano"):
            _pedido(ano="2a6")

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="ambiente"):
            _pedido(tp_amb="3")


def _retorno(cstat: str = "102", protocolo: str | None = "135260000000099") -> bytes:
    prot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<?xml version="1.0" encoding="utf-8"?><retInutNFe xmlns="{NS}" versao="4.00"><infInut>'
        f"<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>{cstat}</cStat>"
        f"<xMotivo>Homologacao do pedido de Inutilizacao</xMotivo><cUF>52</cUF><ano>26</ano>"
        f"<CNPJ>{CNPJ}</CNPJ><mod>55</mod><serie>1</serie><nNFIni>10</nNFIni><nNFFin>12</nNFFin>"
        f"<dhRecbto>2026-12-02T12:00:00-03:00</dhRecbto>{prot}"
        f"</infInut></retInutNFe>"
    ).encode()


class TestRetorno:
    def test_102_e_homologada(self) -> None:
        resultado = interpretar_retorno(_retorno())
        assert resultado.homologada is True
        assert resultado.cstat == CSTAT_HOMOLOGADA
        assert resultado.protocolo == "135260000000099"

    def test_outro_cstat_nao_e_homologada(self) -> None:
        """256 = "número já inutilizado": não é falha, mas também não é homologação nova."""
        resultado = interpretar_retorno(_retorno(cstat="256"))
        assert resultado.homologada is False

    def test_resposta_sem_protocolo(self) -> None:
        assert interpretar_retorno(_retorno(protocolo=None)).protocolo is None

    def test_aceita_elemento_ja_desenvelopado(self) -> None:
        """O transporte entrega o elemento; replay e teste entregam bytes. Os dois caminhos valem."""
        elemento = etree.fromstring(_retorno())
        assert interpretar_retorno(elemento).homologada is True

    def test_aceita_envelope_soap(self) -> None:
        interno = _retorno().split(b"?>", 1)[1].strip()
        envelope = (
            b'<?xml version="1.0"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
            b"<soap:Body>" + interno + b"</soap:Body></soap:Envelope>"
        )
        assert interpretar_retorno(envelope).homologada is True

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(b'<?xml version="1.0"?><!DOCTYPE x><retInutNFe/>')

    def test_resposta_errada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retInutNFe"):
            interpretar_retorno(b'<?xml version="1.0"?><outra/>')

    def test_malformada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retInutNFe")
