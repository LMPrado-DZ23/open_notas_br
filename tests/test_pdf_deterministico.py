"""PDF determinístico: o mesmo XML gera os mesmos bytes, com a data do PDF tirada do documento.

Vale para todos os geradores: DANFE (A4, simplificado, etiquetas), DANFCe, DACTE, DAMDFE e DANFSe. A data de
criação e de modificação do PDF é o `dhRecbto` do protocolo; sem protocolo, `dhEmi` (ou `dhProc` na NFS-e).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
from app.danfe import deterministico, gerar
from app.danfe.nfe import registrar_todas
from app.danfse.service import gerar_pdf_do_documento
from pypdf import PdfReader

from tests.construir import nfe
from tests.golden_documentos import cte_dacte, mdfe_damdfe, nfce_cupom, nfe_danfe
from tests.test_danfse import NFSE_XML

CASOS = [
    ("nfe", "danfe", nfe_danfe),
    ("nfe", "danfe_simplificado", nfe),
    ("nfe", "etiquetas", nfe),
    ("nfce", "cupom", nfce_cupom),
    ("cte", "dacte", cte_dacte),
    ("mdfe", "damdfe", mdfe_damdfe),
    ("nfse", "danfse", lambda: NFSE_XML.encode()),
]


def _data_do_pdf(pdf: bytes) -> str:
    return str(PdfReader(BytesIO(pdf)).metadata["/CreationDate"])


@pytest.mark.parametrize(("documento", "formato", "construir"), CASOS, ids=[c[1] for c in CASOS])
def test_mesmo_xml_mesmos_bytes(documento, formato, construir):
    registrar_todas()
    xml = construir()
    primeiro = gerar(documento, xml, formato=formato)
    segundo = gerar(documento, xml, formato=formato)
    assert hashlib.sha256(primeiro).hexdigest() == hashlib.sha256(segundo).hexdigest()
    leitor = PdfReader(BytesIO(primeiro))
    assert leitor.metadata["/CreationDate"] == leitor.metadata["/ModDate"]


def test_data_do_pdf_e_o_recebimento_do_protocolo():
    xml = nfe_danfe()
    esperado = deterministico.momento_do_xml(xml)
    assert esperado is not None
    utc = esperado.astimezone(UTC)
    assert _data_do_pdf(gerar("nfe", xml, formato="danfe")).startswith(f"D:{utc:%Y%m%d%H%M%S}")


def test_danfse_pelo_servico_usa_o_dh_proc():
    pdf = gerar_pdf_do_documento(SimpleNamespace(xml_autorizado=NFSE_XML))
    assert _data_do_pdf(pdf).startswith("D:20261125161243")
    assert pdf == gerar_pdf_do_documento(SimpleNamespace(xml_autorizado=NFSE_XML))


@pytest.mark.parametrize(
    ("xml", "esperado"),
    [
        (b"<a><infProt><dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto></infProt>"
         b"<dhEmi>2026-12-09T10:00:00-03:00</dhEmi></a>", datetime(2026, 12, 10, 13, tzinfo=UTC)),
        (b"<a><dhEmi>2026-12-09T10:00:00-03:00</dhEmi></a>", datetime(2026, 12, 9, 13, tzinfo=UTC)),
        (b"<a><dhEmi>2026-12-09T10:00:00</dhEmi></a>", datetime(2026, 12, 9, 10, tzinfo=UTC)),
        (b"<a><dhRecbto>ontem</dhRecbto><dhEmi>2026-12-09T10:00:00Z</dhEmi></a>",
         datetime(2026, 12, 9, 10, tzinfo=UTC)),
        (b"<a><outro/></a>", None),
        (b"<a", None),
    ],
    ids=["protocolo", "dh_emi", "sem_fuso", "data_invalida", "sem_data", "xml_quebrado"],
)  # fmt: skip
def test_momento_do_xml(xml, esperado):
    assert deterministico.momento_do_xml(xml) == esperado
    assert deterministico.momento_do_xml(xml.decode()) == esperado


def test_sem_data_no_documento_a_data_e_fixa_e_nao_o_relogio():
    buffer = BytesIO()
    with deterministico.com_momento_do_xml("<a/>"):
        pdf = deterministico.novo_canvas(buffer)
    pdf.drawString(10, 10, "x")
    pdf.save()
    assert _data_do_pdf(buffer.getvalue()).startswith("D:20000101000000")


_COM_TPAMB = [c for c in CASOS if c[0] != "nfse"]


@pytest.mark.parametrize(
    ("documento", "formato", "construir"), _COM_TPAMB, ids=[c[1] for c in _COM_TPAMB]
)
def test_marca_de_simulacao_distinta_da_de_homologacao(documento, formato, construir):
    from app.danfe.comum import TEXTO_HOMOLOGACAO, TEXTO_SIMULACAO

    from tests.golden_pdf import colapsar, texto_normalizado
    from tests.test_golden_representacoes import sobreposicoes

    registrar_todas()
    xml = construir()
    simulado = gerar(documento, xml, formato=formato, simulacao=True)
    texto = colapsar(texto_normalizado(simulado))
    assert colapsar(TEXTO_SIMULACAO) in texto
    assert colapsar(TEXTO_HOMOLOGACAO[documento]) not in texto
    assert sobreposicoes(simulado) == []
    normal = colapsar(texto_normalizado(gerar(documento, xml, formato=formato)))
    assert colapsar(TEXTO_SIMULACAO) not in normal
