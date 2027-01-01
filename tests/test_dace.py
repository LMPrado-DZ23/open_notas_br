"""DACE (`app.danfe.dce`, Manual DC-e, Anexo II): conteúdo extraído do XML, máscara do CPF (NT 2024.001 §9), textos
de homologação e de contingência, e os dois modelos (completa e resumida). Sem banco e sem rede.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from app.certificates.cofre import CertificadoA1
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.dce import (
    extrair_dace,
    mascarar_documento,
    moeda,
    numero_com_mascara,
    quantidade,
    texto_do_protocolo,
)
from app.dce import autorizacao, gerador
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, conferir
from lxml import etree
from pypdf import PdfReader

from tests import dce_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

MOMENTO = datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=-3)))


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _xml(
    certificado, *, ambiente="1", emissor=None, documento=None, tp_emis="1"
) -> tuple[str, bytes]:
    emissor_in = EmissorDCeIn.model_validate(emissor or c.emissor())
    documento_in = DocumentoDCeIn.model_validate(documento or c.documento())
    totais = conferir(emissor_in, documento_in, dh_emissao=MOMENTO, ambiente=ambiente, papeis=None)
    return gerador.gerar_assinado(
        emissor_in,
        documento_in,
        gerador.Identificacao(
            serie=3,
            numero=1234,
            cdc="123456",
            ambiente=ambiente,
            dh_emissao=MOMENTO,
            tp_emis=tp_emis,
        ),
        certificado,
        cuf="41",
        vdc=totais.vDC,
        sign=(lambda _chave: "QUJD") if tp_emis == "2" else None,
    )


def _texto(pdf: bytes) -> str:
    return "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def test_campos_da_dace_saem_do_xml_autorizado(certificado) -> None:
    chave, xml = _xml(certificado, documento=c.documento(infAdic={"infCpl": "FRAGIL"}))
    protocolo = etree.fromstring(c.ret_dce(chave, tp_amb="1")).find(f".//{{{c.NS}}}protDCe")
    proc = autorizacao.montar_proc(xml, etree.tostring(protocolo))
    dados = extrair_dace(proc)
    assert dados.chave == chave and dados.numero == "1234" and dados.serie == "3"
    assert dados.emissao == "15-12-2026 10:00:00"
    assert dados.modalidade == "0-Transporte pelos correios"
    assert dados.protocolo == c.PROTOCOLO and texto_do_protocolo(dados).startswith(c.PROTOCOLO)
    assert dados.remetente_documento == "111.***.***-35"
    assert dados.destinatario_documento == "529.***.***-25"
    assert dados.remetente_cidade == "Curitiba-PR"
    assert dados.emissor_rotulo == "MARKETPLACE" and dados.emissor_cnpj == "11.222.333/0001-81"
    assert [(i.numero, i.descricao, i.quantidade, i.valor) for i in dados.itens] == [
        ("1", "LIVRO USADO", "2", "R$ 50,00")
    ]
    assert dados.total == "R$ 50,00" and dados.informacoes_complementares == "FRAGIL"
    assert dados.observacoes == [gerador.X_OBS1, gerador.X_OBS2]
    texto = _texto(gerar_representacao("dce", proc, formato="dace"))
    assert "DACE" in texto and "111.***.***-35" in texto and c.CPF_REMETENTE not in texto
    assert "LIVRO USADO" in texto and "SEM VALOR FISCAL" not in texto


def test_resumida_nao_tem_itens(certificado) -> None:
    _, xml = _xml(certificado)
    texto = _texto(gerar_representacao("dce", xml, formato="dace_resumida"))
    assert "DACE RESUMIDA" in texto and "LIVRO USADO" not in texto


def test_homologacao_e_contingencia(certificado) -> None:
    _, homologacao = _xml(certificado, ambiente="2")
    assert "EMITIDA EM HOMOLOGAÇÃO" in _texto(
        gerar_representacao("dce", homologacao, formato="dace")
    )
    _, offline = _xml(certificado, tp_emis="2")
    dados = extrair_dace(offline)
    assert texto_do_protocolo(dados) == "EMITIDA EM CONTINGÊNCIA"
    _, sem_protocolo = _xml(certificado)
    assert texto_do_protocolo(extrair_dace(sem_protocolo)) == ""


def test_transportadora_cnpj_e_id_outros(certificado) -> None:
    documento = c.documento()
    documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ_OUTRO}
    documento["dest"] = {**documento["dest"], "CPF": None, "idOutros": "PASS-123"}
    _, xml = _xml(certificado, emissor=c.emissor("transportadora"), documento=documento)
    dados = extrair_dace(xml)
    assert dados.remetente_documento == "11.444.777/0001-61"
    assert dados.destinatario_documento == "PASS-123"
    assert dados.emissor_rotulo == "TRANSPORTADORA"


def test_emissao_propria_sem_grupo_d(certificado) -> None:
    documento = c.documento()
    documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ}
    _, xml = _xml(certificado, emissor={"tipo": "emissao_propria"}, documento=documento)
    dados = extrair_dace(xml)
    assert dados.emissor_rotulo == ""
    # O quadro é do modelo do Anexo II §2.5.1: sai em branco quando a DC-e não tem o grupo D.
    texto = _texto(gerar_representacao("dce", xml, formato="dace"))
    assert "IDENTIFICAÇÃO DO FISCO" in texto and "MARKETPLACE TESTE" not in texto


def test_xml_que_nao_e_dce() -> None:
    with pytest.raises(ErroRepresentacao):
        extrair_dace(b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')


def test_formatos() -> None:
    assert moeda("") == "" and moeda("1234567.8") == "R$ 1.234.567,80"
    assert quantidade("") == "" and quantidade("0.5000") == "0,5" and quantidade("10.0000") == "10"
    assert numero_com_mascara("1234") == "000.001.234" and numero_com_mascara("") == ""
    assert mascarar_documento(None) == ""


def test_sem_qr_code_nao_desenha_o_quadro() -> None:
    from app.danfe.dce import DadosDace, gerar_dace

    texto = _texto(gerar_dace(DadosDace(chave="4" * 44, numero="1", serie="1")))
    assert "DACE" in texto and "QR-CODE" not in texto
