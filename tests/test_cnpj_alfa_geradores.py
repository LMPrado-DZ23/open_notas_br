"""CNPJ alfanumérico nos geradores e montadores de pedido, sem HTTP: forma, vigência por data e leiaute numérico.

Fonte: NT Conjunta DF-e 2025.001 v1.00 (cronograma: homologação 06/04/2026, produção 06/07/2026; §4 e §5) e os XSD
versionados de cada documento (`src/notasbr/schemas/*`): o gerador sai validado no XSD com as letras no CNPJ e na
chave; os leiautes de pedido que ainda são `[0-9]{14}`/`[0-9]{44}` recusam com mensagem que nomeia o leiaute.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from app.cte.gerador import Parte
from app.cte.gerador import gerar as gerar_cte
from app.cteos.gerador import gerar as gerar_cteos
from app.danfe.a4 import _documento
from app.mdfe import dfe as mdfe_dfe
from app.mdfe.gerador import gerar as gerar_mdfe
from app.nfe import dfe as nfe_dfe
from app.nfe.base import ErroDeNFe, digito_verificador
from app.nfe.epec import ErroEPECCnpjAlfa
from app.nfe.epec import montar_evento as montar_epec
from app.nfe.gerador import gerar_nfe
from app.nfe.manifestacao import ErroManifestacaoCnpjAlfa
from app.nfe.manifestacao import montar_evento as montar_manifestacao
from app.recebidos import distribuicao_cte
from lxml import etree

from notasbr.cadastros import CnpjAlfanumericoNaoAceito
from notasbr.chave import montar_chave
from tests import cteos_comum
from tests.test_cte_gerador import dados as dados_cte
from tests.test_mdfe_gerador import dados as dados_mdfe
from tests.test_nfe_gerador import destinatario, emitente, nota

EMITENTE = "12ABC34501DE35"
DESTINATARIO = "ZX9KM2PQ000133"
NS_NFE = "{http://www.portalfiscal.inf.br/nfe}"


def _chave(modelo: str, *, aamm: str = "2611", cnpj: str = EMITENTE) -> str:
    return montar_chave(
        c_uf="52",
        aamm=aamm,
        cnpj=cnpj,
        modelo=modelo,
        serie=1,
        numero=1,
        tp_emis="1",
        c_nf="12345678",
    )


# ------------------------------------------------------------------------------------------------- NF-e


def _nota_alfa(**extra):
    emit = emitente()
    emit.cnpj = EMITENTE
    dest = destinatario()
    dest.documento = DESTINATARIO
    return nota(emitente=emit, destinatario=dest, **extra)


class TestNFe:
    def test_xml_com_letras_no_cnpj_e_na_chave_valida_no_xsd(self) -> None:
        raiz = etree.fromstring(gerar_nfe(_nota_alfa()))
        inf = raiz.find(f"{NS_NFE}infNFe")
        assert inf.get("Id")[3:][6:20] == EMITENTE
        assert raiz.findtext(f".//{NS_NFE}emit/{NS_NFE}CNPJ") == EMITENTE
        assert raiz.findtext(f".//{NS_NFE}dest/{NS_NFE}CNPJ") == DESTINATARIO
        assert raiz.findtext(f".//{NS_NFE}cDV") == inf.get("Id")[-1]

    @pytest.mark.parametrize(
        ("ambiente", "dia", "aceita"),
        [("2", datetime(2026, 4, 5, 12), False), ("2", datetime(2026, 4, 6, 12), True),
         ("1", datetime(2026, 7, 5, 12), False), ("1", datetime(2026, 7, 6, 12), True)],
    )  # fmt: skip
    def test_vigencia_por_ambiente(self, ambiente: str, dia: datetime, aceita: bool) -> None:
        alvo = _nota_alfa(ambiente=ambiente, dh_emissao=dia)
        if aceita:
            alvo.validar()
        else:
            with pytest.raises(ErroDeNFe, match="só é aceito em NF-e/NFC-e emitido a partir de"):
                alvo.validar()

    def test_destinatario_alfanumerico_antes_da_vigencia_tambem_recusa(self) -> None:
        dest = destinatario()
        dest.documento = DESTINATARIO
        with pytest.raises(ErroDeNFe, match=DESTINATARIO):
            nota(destinatario=dest, dh_emissao=datetime(2026, 1, 5, 12)).validar()

    def test_cnpj_fora_da_forma_recusa(self) -> None:
        emit = emitente()
        emit.cnpj = "12abc34501de35"  # a forma canônica é maiúscula: quem normaliza é a borda
        with pytest.raises(ErroDeNFe, match="CNPJ do emitente"):
            nota(emitente=emit).validar()

    def test_digito_verificador_da_chave_com_letra(self) -> None:
        chave = _chave("55")
        assert digito_verificador(chave[:43]) == chave[43]


# ---------------------------------------------------------------------------------------- CT-e e MDF-e


class TestTransporte:
    def test_cte_com_letras_valida_no_xsd(self) -> None:
        dados = dados_cte(
            chave=_chave("57"),
            emitente=Parte(nome="EMPRESA TESTE", cnpj=EMITENTE, ie="123456789"),
            destinatario=Parte(nome="DESTINO TESTE", cnpj=DESTINATARIO),
            chaves_documentos=(_chave("55", cnpj=DESTINATARIO),),
        )
        xml = etree.tostring(gerar_cte(dados))
        assert (
            f"<CNPJ>{EMITENTE}</CNPJ>".encode() in xml
            and f"<CNPJ>{DESTINATARIO}</CNPJ>".encode() in xml
        )
        assert f'Id="CTe{dados.chave}"'.encode() in xml

    def test_cte_antes_da_vigencia_recusa(self) -> None:
        dados = dados_cte(
            chave=_chave("57", aamm="2603"),
            emitente=Parte(nome="EMPRESA TESTE", cnpj=EMITENTE, ie="123456789"),
            data_emissao=datetime(2026, 3, 30, 12),
        )
        with pytest.raises(ValueError, match="só é aceito em CT-e emitido a partir de 06/04/2026"):
            gerar_cte(dados)

    def test_cteos_antes_da_vigencia_recusa(self) -> None:
        base = cteos_comum.dados()
        fuso = timezone(timedelta(hours=-3))
        chave = _chave("67", aamm="2603")
        dados = replace(
            base,
            chave=chave,
            emitente=replace(base.emitente, cnpj=EMITENTE),
            data_emissao=datetime(2026, 3, 30, 12, tzinfo=fuso),
            modal=replace(
                base.modal,
                fretamento=replace(
                    base.modal.fretamento, dh_viagem=datetime(2026, 3, 31, tzinfo=fuso)
                ),
            ),
        )
        with pytest.raises(
            ValueError, match="só é aceito em CT-e OS emitido a partir de 06/04/2026"
        ):
            gerar_cteos(dados)

    def test_mdfe_de_emitente_alfanumerico_recusa_pelo_id_numerico_do_xsd(self) -> None:
        """`infMDFe/@Id` é `MDFe[0-9]{44}` no mdfeTiposBasico_v3.00.xsd (pacotes 1.03 e 1.05): sem leiaute novo."""
        base = dados_mdfe()
        dados = replace(base, chave=_chave("58"), emitente=replace(base.emitente, cnpj=EMITENTE))
        with pytest.raises(CnpjAlfanumericoNaoAceito, match=r"MDF-e 3\.00 .*infMDFe/@Id"):
            gerar_mdfe(dados)

    def test_mdfe_leva_chave_de_nfe_alfanumerica(self) -> None:
        base = dados_mdfe()
        descarga = replace(base.descargas[0], chaves_nfe=(_chave("55", cnpj=DESTINATARIO),))
        xml = etree.tostring(gerar_mdfe(replace(base, descargas=(descarga,))))
        assert f"<chNFe>{_chave('55', cnpj=DESTINATARIO)}</chNFe>".encode() in xml


# ------------------------------------------------------------------------------- leiautes ainda numéricos


class TestLeiauteNumerico:
    def test_distribuicao_da_nfe_aceita_alfanumerico(self) -> None:
        xml = nfe_dfe.montar_dist_nsu(cnpj=EMITENTE, ambiente="2", uf="GO")
        assert f"<CNPJ>{EMITENTE}</CNPJ>".encode() in xml
        assert EMITENTE.encode() in nfe_dfe.montar_cons_chave(
            cnpj=EMITENTE, chave=_chave("55"), ambiente="2"
        )

    def test_distribuicao_do_cte_recusa_alfanumerico(self) -> None:
        with pytest.raises(distribuicao_cte.PedidoForaDoLeiaute, match="distribuição DF-e do CT-e"):
            distribuicao_cte.montar_dist_nsu(cnpj=EMITENTE, ult_nsu="0", ambiente="2", uf="GO")

    def test_distribuicao_do_mdfe_recusa_alfanumerico(self) -> None:
        with pytest.raises(mdfe_dfe.ErroDistribuicao, match="distribuição DF-e do MDF-e"):
            mdfe_dfe.montar_dist_nsu(cnpj=EMITENTE, ult_nsu="0", ambiente="2")

    def test_manifestacao_recusa_chave_e_cnpj_alfanumericos(self) -> None:
        with pytest.raises(ErroManifestacaoCnpjAlfa, match="Manifestação do Destinatário"):
            montar_manifestacao(
                chave=_chave("55"), cnpj="11222333000181", tipo="210210", ambiente="2"
            )
        numerica = _chave("55", cnpj="11222333000181")
        with pytest.raises(ErroManifestacaoCnpjAlfa, match="CNPJ alfanumérico"):
            montar_manifestacao(chave=numerica, cnpj=EMITENTE, tipo="210210", ambiente="2")

    def test_epec_recusa_emitente_e_destinatario_alfanumericos(self) -> None:
        comum = {"uf": "GO", "ie": "123", "valor_nf": "1.00", "dest_uf": "GO", "ambiente": "2"}
        with pytest.raises(ErroEPECCnpjAlfa, match="EPEC"):
            montar_epec(chave=_chave("55"), cnpj=EMITENTE, dest_cnpj="11222333000181", **comum)
        numerica = _chave("55", cnpj="11222333000181")
        with pytest.raises(ErroEPECCnpjAlfa, match="EPEC"):
            montar_epec(chave=numerica, cnpj="11222333000181", dest_cnpj=DESTINATARIO, **comum)


def test_danfe_formata_cnpj_alfanumerico_e_cpf() -> None:
    assert _documento(EMITENTE) == "12.ABC.345/01DE-35"
    assert _documento("11144477735") == "111.444.777-35"
    assert _documento("sem documento") == "sem documento"
