"""Gerador de MDF-e: gera, assina e valida contra o schema oficial 3.00."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.mdfe import ErroMDFe, validar
from app.mdfe.gerador import (
    DadosMDFe,
    Descarga,
    Emitente,
    MunicipioCarregamento,
    gerar,
    gerar_assinado,
)
from app.mdfe.schemas import ModalRodoviarioIn
from lxml import etree

from notasbr.chave import montar_chave
from tests.mdfe_comum import modal_minimo
from tests.test_transporte_schemas import CHAVE_DOC

NS = "http://www.portalfiscal.inf.br/mdfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def dados(**extra) -> DadosMDFe:
    chave = montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj="11222333000181",
        modelo="58",
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="23456789",
    )
    base = {
        "numero": 1,
        "serie": 1,
        "chave": chave,
        "emitente": Emitente(
            cnpj="11222333000181",
            nome="EMPRESA TESTE",
            ie="123456789",
            municipio_ibge="5208707",
            municipio="GOIANIA",
            uf="GO",
            logradouro="RUA A",
            numero="S/N",
            bairro="CENTRO",
        ),
        "uf_inicio": "GO",
        "uf_fim": "GO",
        "municipios_carregamento": (MunicipioCarregamento("5208707", "GOIANIA"),),
        "valor_carga": Decimal("1000.00"),
        "peso": Decimal("10.00"),
        "data_emissao": datetime(2026, 11, 26, 12, 0),
        "descargas": (Descarga("5208707", "GOIANIA", (CHAVE_DOC,)),),
        "ambiente": "2",
        "modal_rodoviario": ModalRodoviarioIn(**modal_minimo()).para_dominio(),
        "tipo_emitente": "2",
    }
    base.update(extra)
    return DadosMDFe(**base)


class TestAmbiente:
    """`tpAmb` vem do pedido, não de constante: produção declara 1 no `ide` e no QR Code."""

    @pytest.mark.parametrize("ambiente", ["1", "2"])
    def test_ide_e_qrcode_levam_o_ambiente_pedido(self, certificado, ambiente) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(ambiente=ambiente), certificado))
        assert raiz.findtext(f"{{{NS}}}infMDFe/{{{NS}}}ide/{{{NS}}}tpAmb") == ambiente
        qr = raiz.findtext(f"{{{NS}}}infMDFeSupl/{{{NS}}}qrCodMDFe")
        assert qr.endswith(f"&tpAmb={ambiente}")

    @pytest.mark.parametrize("ambiente", ["", "3", "producao", None])
    def test_ambiente_invalido_e_erro_estavel_antes_de_assinar(self, monkeypatch, ambiente) -> None:
        from app.mdfe import gerador

        assinaturas: list[object] = []
        monkeypatch.setattr("app.nfe.assinatura.assinar_nfe", lambda *a: assinaturas.append(a))
        with pytest.raises(ValueError, match="ambiente do MDF-e"):
            gerador.gerar_assinado(dados(ambiente=ambiente), object())
        assert assinaturas == []


class TestGeracao:
    def test_mdfe_assinado_valida_contra_o_schema(self, certificado) -> None:
        xml = gerar_assinado(dados(), certificado)
        raiz = etree.fromstring(xml)
        assert etree.QName(raiz).localname == "MDFe"
        assert raiz.find(f".//{{{NS_DSIG}}}Signature") is not None

    def test_estrutura_obrigatoria(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        inf = raiz.find(f"{{{NS}}}infMDFe")
        for grupo in ("ide", "emit", "infModal", "infDoc", "tot"):
            assert inf.find(f"{{{NS}}}{grupo}") is not None, grupo

    def test_municipio_de_carregamento_e_descarga(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        carrega = raiz.find(f".//{{{NS}}}infMunCarrega/{{{NS}}}cMunCarrega")
        descarga = raiz.find(f".//{{{NS}}}infMunDescarga/{{{NS}}}cMunDescarga")
        assert carrega is not None and carrega.text == "5208707"
        assert descarga is not None and descarga.text == "5208707"


class TestRecusas:
    def test_sem_descarga_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="descarga"):
            gerar_assinado(dados(descargas=()), certificado)

    def test_descarga_sem_chave_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="F26"):
            gerar_assinado(dados(descargas=(Descarga("5208707", "GOIANIA", ()),)), certificado)

    def test_chave_curta_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="44"):
            gerar_assinado(dados(chave="123"), certificado)

    def test_chave_de_modelo_incompativel_recusa(self, certificado) -> None:
        chave_cte = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo="57",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="23456789",
        )
        with pytest.raises(ValueError, match="modelo 58"):
            gerar_assinado(dados(chave=chave_cte), certificado)

    def test_numero_divergente_da_chave_recusa(self, certificado) -> None:
        chave_outro_numero = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo="58",
            serie="1",
            numero="2",
            tp_emis="1",
            c_nf="23456789",
        )
        with pytest.raises(ValueError, match="série/número"):
            gerar_assinado(dados(chave=chave_outro_numero), certificado)

    def test_sem_municipio_de_carregamento_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="carregamento"):
            gerar_assinado(dados(municipios_carregamento=()), certificado)

    def test_chave_com_digito_verificador_invalido_recusa(self, certificado) -> None:
        chave_invalida = dados().chave[:-1] + ("0" if dados().chave[-1] != "0" else "1")
        with pytest.raises(ValueError, match="verificador"):
            gerar_assinado(dados(chave=chave_invalida), certificado)

    def test_cnpj_divergente_da_chave_recusa(self, certificado) -> None:
        emitente = Emitente(
            cnpj="11444777000161",
            nome="EMPRESA TESTE",
            ie="123456789",
            municipio_ibge="5208707",
            municipio="GOIANIA",
            uf="GO",
            logradouro="RUA A",
            numero="S/N",
            bairro="CENTRO",
        )
        with pytest.raises(ValueError, match="CNPJ"):
            gerar_assinado(dados(emitente=emitente), certificado)


class TestValidacaoIndependente:
    def test_mdfe_nao_assinado_e_recusado(self) -> None:
        xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(gerar(dados()))
        with pytest.raises(ErroMDFe):
            validar(xml)
