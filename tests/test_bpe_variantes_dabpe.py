"""Documento auxiliar das variantes: o DABPE do BP-e TA sai do Anexo II com o que o XML do TA tem (sem inventar rótulo
de voo), e o BP-e TM não tem documento auxiliar (a fonte não define). Sem banco."""

from __future__ import annotations

import io

import pytest
from app.bpe import gerador, gerador_ta, gerador_tm
from app.bpe import pedido_ta as pta
from app.bpe import pedido_tm as ptm
from app.bpe.pedido import EmitenteBPeIn
from app.certificates.cofre import CertificadoA1
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.bpe import extrair_dabpe
from lxml import etree
from pypdf import PdfReader

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_fase2_certificado import SENHA, gerar_pfx


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _identificacao() -> gerador.Identificacao:
    return gerador.Identificacao(
        serie=1, numero=42, cbp="12345678", ambiente="2", dh_emissao=c.MOMENTO
    )


def _ta(certificado) -> bytes:
    emit = pta.EmitenteTAIn.model_validate(v.emitente_ta())
    doc = pta.DocumentoTAIn.model_validate(v.documento_ta())
    totais = pta.conferir(emit, doc, dh_emissao=c.MOMENTO, ambiente="homologacao")
    return gerador_ta.gerar_assinado(emit, doc, _identificacao(), totais, certificado, cuf="43")[1]


def _tm(certificado) -> bytes:
    emit = EmitenteBPeIn.model_validate(v.emitente_tm())
    doc = ptm.DocumentoTMIn.model_validate(v.documento_tm())
    totais = ptm.conferir(emit, doc, dh_emissao=c.MOMENTO, ambiente="homologacao")
    return gerador_tm.gerar_assinado(emit, doc, _identificacao(), totais, certificado, cuf="43")[1]


def _texto(pdf: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def test_ta_dados_do_dabpe_saem_do_xml_do_ta(certificado) -> None:
    dados = extrair_dabpe(_ta(certificado))

    assert dados.origem.endswith("RS") and dados.destino.endswith("SC")
    assert [x[0] for x in dados.componentes] == ["TARIFA", "TAXA EMBARQUE"]
    assert dados.trechos[0].tipo == "COMERCIAL" and dados.trechos[0].linha == ""
    assert dados.valor_total == "500,00" and dados.passageiro.startswith("PASSAGEIRO: DOC: RG")
    assert dados.qr_code.startswith("https://") and dados.chave[20:22] == "63"


def test_ta_pdf_sem_protocolo_leva_a_marca_de_sem_valor_fiscal(certificado) -> None:
    pdf = gerar_representacao("bpe", _ta(certificado), formato="dabpe")
    assert pdf.startswith(b"%PDF")
    texto = _texto(pdf)
    assert "SEM VALOR FISCAL" in texto and "TARIFA" in texto


def test_ta_com_protocolo_imprime_o_protocolo_do_protbpe(certificado) -> None:
    assinado = _ta(certificado)
    chave = etree.fromstring(assinado).find(f"{{{c.NS}}}infBPe").get("Id")[3:]
    entrada = etree.Element("entradaDabpe")
    entrada.append(etree.fromstring(assinado))
    entrada.append(etree.fromstring(c.prot_bpe(chave).encode()))
    dados = extrair_dabpe(etree.tostring(entrada))
    assert dados.protocolo == c.PROTOCOLO and dados.status == "100"


def test_tm_nao_tem_documento_auxiliar(certificado) -> None:
    xml = _tm(certificado)
    with pytest.raises(ErroRepresentacao, match="TM não tem documento auxiliar"):
        gerar_representacao("bpe", xml, formato="dabpe")
    envolto = (
        f'<bpeTMProc xmlns="{c.NS}" versao="1.00">'.encode()
        + xml.split(b"?>", 1)[1]
        + b"</bpeTMProc>"
    )
    with pytest.raises(ErroRepresentacao, match="TM não tem documento auxiliar"):
        extrair_dabpe(envolto)


def test_xml_sem_raiz_de_bpe_e_recusado() -> None:
    with pytest.raises(ErroRepresentacao, match="não é um BP-e"):
        extrair_dabpe(b"<qualquer/>")
