"""Borda HTTP do CT-e Simplificado (`CTeSimplificadoIn`) e o DACTE do simplificado montado do XML.

O pedido é recusado com 422 de campo antes do gerador (chave de outro modelo, autorizado que não é CNPJ/CPF, grupo de
modal de outro modal, `tpMed` fora do código do `TCTeSimp`). O DACTE imprime o que o XML traz: CT-e anteriores e NF-e
da prestação parcial de cada entrega, a falta do QR Code e a falta do protocolo (listada no rodapé).
"""

from __future__ import annotations

from io import BytesIO

import pytest
from app.certificates.cofre import CertificadoA1
from app.ctesimp.gerador import gerar_assinado, validar_regras
from app.ctesimp.schemas import CTeSimplificadoIn
from app.danfe.base import ErroRepresentacao
from app.danfe.ctesimp import extrair_dacte_simplificado, gerar_dacte_simplificado
from app.danfe.nfe import Dacte
from lxml import etree
from pydantic import ValidationError
from pypdf import PdfReader

from notasbr.chave import montar_chave
from tests.cte_comum import CNPJ_DESTINATARIO, chave_nfe
from tests.ctesimp_comum import NS, entrega, pedido
from tests.test_fase2_certificado import SENHA, gerar_pfx

CHAVE_ANTERIOR = montar_chave(
    c_uf="53",
    aamm="2611",
    cnpj=CNPJ_DESTINATARIO,
    modelo="57",
    serie="1",
    numero="7",
    tp_emis="1",
    c_nf="11112222",
)


def _texto(pdf: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages)


class TestPedido:
    @pytest.mark.parametrize(
        ("extra", "mensagem"),
        [
            ({"chave": "1" * 44}, "dígito verificador"),
            ({"chave": chave_nfe(1)}, "modelo diferente de 57"),
            ({"autorizados_xml": ["123"]}, r"CNPJ \(14 posições, letras aceitas\) ou CPF"),
            (
                {
                    "aquaviario": {
                        "valor_prestacao": "1.00",
                        "afrmm": "0.00",
                        "navio": "N",
                        "direcao": "N",
                        "irin": "I",
                    }
                },
                "informe só o grupo do próprio modal",
            ),
            (
                {
                    "carga": {
                        "valor": "1.00",
                        "produto_predominante": "X",
                        "quantidades": [
                            {"unidade": "01", "tipo_medida": "PESO", "quantidade": "1"}
                        ],
                    }
                },
                "tipo_medida",
            ),
            ({"tomador": {**pedido()["tomador"], "nome_fantasia": "X"}}, "nome_fantasia"),
        ],
    )
    def test_recusa_de_campo(self, extra, mensagem) -> None:
        with pytest.raises(ValidationError, match=mensagem):
            CTeSimplificadoIn(**pedido(**extra))

    def test_chave_nula_fica_para_a_numeracao(self) -> None:
        assert CTeSimplificadoIn(**pedido(chave=None)).chave is None

    def test_sem_numero_nao_converte(self) -> None:
        dados = pedido()
        dados.pop("numero")
        with pytest.raises(ValueError, match="número e chave"):
            CTeSimplificadoIn(**dados).para_dominio(ambiente="2")

    def test_documentos_anteriores_e_autorizados_chegam_ao_dominio(self) -> None:
        anterior = {"chave": CHAVE_ANTERIOR, "tipo_prestacao": "2", "nfes_parciais": [chave_nfe(1)]}
        modelo = CTeSimplificadoIn(
            **pedido(
                tipo_servico="1",
                entregas=[entrega(documentos_nfe=[], documentos_anteriores=[anterior])],
                autorizados_xml=["11144477735"],
                valor_total="50.00",
                valor_receber="50.00",
                valor_total_dfe="50.00",
            )
        )
        dados = modelo.para_dominio(ambiente="2")
        (documento,) = dados.entregas[0].documentos_anteriores
        assert (documento.chave, documento.tipo_prestacao, documento.nfes_parciais) == (
            CHAVE_ANTERIOR,
            "2",
            (chave_nfe(1),),
        )
        validar_regras(dados)

    def test_cnpj_do_emitente_invalido_e_207(self) -> None:
        from dataclasses import replace

        invalido = "11222333000100"
        chave = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=invalido,
            modelo="57",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="12345678",
        )
        dados = CTeSimplificadoIn(**pedido()).para_dominio(ambiente="2")
        dados = replace(dados, chave=chave, emitente=replace(dados.emitente, cnpj=invalido))
        with pytest.raises(ValueError, match="rejeição 207"):
            validar_regras(dados)


@pytest.fixture(scope="module")
def assinado_com_anterior() -> bytes:
    anterior = {"chave": CHAVE_ANTERIOR, "tipo_prestacao": "2", "nfes_parciais": [chave_nfe(1)]}
    modelo = CTeSimplificadoIn(
        **pedido(
            tipo_servico="1",
            entregas=[entrega(documentos_nfe=[], documentos_anteriores=[anterior])],
            valor_total="50.00",
            valor_receber="50.00",
            valor_total_dfe="50.00",
        )
    )
    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    return gerar_assinado(modelo.para_dominio(ambiente="2"), certificado)


class TestDacte:
    def test_cte_anterior_e_nfe_parcial_na_entrega(self, assinado_com_anterior) -> None:
        dados = extrair_dacte_simplificado(assinado_com_anterior)
        assert dados.ausentes == ["protocolo"]
        texto = _texto(gerar_dacte_simplificado(dados))
        for esperado in (CHAVE_ANTERIOR, "prestação 2-Parcial", chave_nfe(1), "1-Subcontratação"):
            assert esperado in texto, esperado
        assert "Campos não encontrados" not in texto

    def test_sem_qr_code_e_sem_chave(self, assinado_com_anterior) -> None:
        raiz = etree.fromstring(assinado_com_anterior)
        raiz.remove(raiz.find(f"{{{NS}}}infCTeSupl"))
        raiz.find(f"{{{NS}}}infCte").set("Id", "")
        dados = extrair_dacte_simplificado(etree.tostring(raiz).decode())
        assert dados.chave == ""
        texto = _texto(gerar_dacte_simplificado(dados))
        assert "não presente" not in texto and CHAVE_ANTERIOR in texto

    def test_xml_de_outro_documento_e_recusado(self) -> None:
        with pytest.raises(ErroRepresentacao, match="não é de CT-e Simplificado"):
            extrair_dacte_simplificado(f'<cteSimpProc xmlns="{NS}"/>'.encode())

    def test_representacao_dacte_escolhe_pelo_documento(self, assinado_com_anterior) -> None:
        assert "de Transporte Eletrônico Simplificado" in _texto(
            Dacte().gerar(assinado_com_anterior)
        )
