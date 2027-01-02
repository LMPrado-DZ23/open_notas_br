"""O papel é o documento: nenhuma frase do projeto sai no PDF. O que faltou no XML vai na resposta da rota."""

from __future__ import annotations

import re
from collections.abc import Callable
from io import BytesIO

import pytest
from app.danfe import gerar
from app.danfe.avisos_do_impresso import CABECALHO, coletar
from app.main import criar_app
from pypdf import PdfReader

from tests import golden_documentos as g
from tests.construir import sem_campo
from tests.damdfe_modais import MODAIS, mdfe_do_modal
from tests.impressos_comum import VARIANTES, XML_POR_REPRESENTACAO, ler_paginas
from tests.test_contrato_v2_nfse import tenant
from tests.test_integracoes import cabecalho

__all__ = ["tenant"]

#: Frases nossas, sobre o sistema e não sobre a operação.
TECNICAS = re.compile(
    r"XML|open_notas_br|A VALIDAR|\bMOC\b|[Ii]mpresso gerado|[Gg]erado (localmente|por)|prevalece|"
    r"não encontrados|não presente|leiaute",
)
INF = "MDFe/infMDFe"

#: Os impressos já no modelo; cada lote acrescenta os seus.
IMPRESSOS: dict[str, tuple[str, str, Callable[[], bytes]]] = {
    "damdfe": ("mdfe", "damdfe", g.mdfe_damdfe),
    "damdfe_sem_campo": ("mdfe", "damdfe", lambda: sem_campo(g.mdfe_damdfe(), f"{INF}/ide/UFIni")),
    "damdfe_sem_qr": (
        "mdfe",
        "damdfe",
        lambda: sem_campo(g.mdfe_damdfe(), "MDFe/infMDFeSupl/qrCodMDFe"),
    ),
    "damdfe_sem_protocolo": ("mdfe", "damdfe", lambda: g.mdfe_damdfe(com_protocolo=False)),
    **{f"damdfe_{m}": ("mdfe", "damdfe", lambda m=m: mdfe_do_modal(m)) for m in MODAIS},
    "dacte": ("cte", "dacte", g.cte_dacte),
    "dacte_sem_protocolo": ("cte", "dacte", lambda: g.cte_dacte(com_protocolo=False)),
    "dacte_os": ("cteos", "dacte_os", g.cteos_dacte_os),
    "dacte_os_sem_qr": (
        "cteos",
        "dacte_os",
        lambda: sem_campo(g.cteos_dacte_os(), "CTeOS/infCTeSupl"),
    ),
}


@pytest.mark.parametrize("caso", IMPRESSOS)
def test_nenhuma_frase_tecnica_no_pdf(caso) -> None:
    documento, formato, xml = IMPRESSOS[caso]
    paginas = ler_paginas(gerar(documento, xml(), formato=formato))
    assert [t.texto for p in paginas for t in p.textos if TECNICAS.search(t.texto)] == []


@pytest.mark.parametrize(
    ("caso", "campo"),
    [
        ("damdfe_sem_campo", "uf_inicio"),
        ("damdfe_sem_qr", "qr_code"),
        ("dacte_os_sem_qr", "qr_code"),
    ],
)
def test_o_que_falta_no_xml_e_coletado_como_aviso(caso, campo) -> None:
    documento, formato, xml = IMPRESSOS[caso]
    with coletar() as ausentes:
        gerar(documento, xml(), formato=formato)
    assert campo in ausentes


async def test_a_rota_devolve_o_aviso_no_cabecalho_da_resposta(cliente, tenant) -> None:
    for caso, esperado in (("damdfe", None), ("damdfe_sem_campo", "uf_inicio")):
        resposta = await cliente.post(
            "/v1/representacoes?formato=damdfe",
            headers=cabecalho(tenant),
            files={"arquivo": ("mdfe.xml", IMPRESSOS[caso][2](), "application/xml")},
        )
        assert resposta.status_code == 200, resposta.text
        if esperado:
            assert resposta.headers[CABECALHO] == f"campos ausentes no XML: {esperado}"
        else:
            assert CABECALHO not in resposta.headers


def test_o_openapi_declara_o_cabecalho_de_avisos_nas_rotas_de_impresso() -> None:
    sem = []
    for caminho, metodos in criar_app().openapi()["paths"].items():
        for metodo, operacao in metodos.items():
            ok = operacao["responses"].get("200", {})
            if "application/pdf" in ok.get("content", {}) and CABECALHO not in ok.get(
                "headers", {}
            ):
                sem.append(f"{metodo} {caminho}")
    assert sem == []


#: Marcas de trabalho e recados do projeto: não saem em modelo nenhum, nem no texto nem nos metadados do arquivo.
INTERNO = re.compile(
    r"open.?notas|A VALIDAR|\bTODO\b|\bFIXME\b|\bONB\b|Campos não encontrados|prevalece|"
    r"[Gg]erado (localmente|por)|\bno XML\b",
)
TODOS = [
    *((f"{d}/{f}", d, f, xml) for (d, f), xml in XML_POR_REPRESENTACAO.items()),
    *((f"{d}/{f}/variante", d, f, xml) for (d, f), xml in VARIANTES.items()),
]


@pytest.mark.parametrize(
    ("documento", "formato", "xml"), [c[1:] for c in TODOS], ids=[c[0] for c in TODOS]
)
def test_nenhum_modelo_imprime_texto_interno(documento, formato, xml) -> None:
    leitor = PdfReader(BytesIO(gerar(documento, xml(), formato=formato)))
    escrito = " ".join(pagina.extract_text() for pagina in leitor.pages)
    metadados = " ".join(str(v) for k, v in (leitor.metadata or {}).items() if k != "/Producer")
    assert INTERNO.findall(escrito) == []
    assert INTERNO.findall(metadados) == [], metadados
