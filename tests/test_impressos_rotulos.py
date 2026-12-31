"""Cada valor impresso nos DACTE e no DAMDFE, preso ao rótulo e ao quadro em que sai.

O XML leva um valor diferente em cada campo, e o golden guarda "rótulo = valor" na ordem da folha: valor trocado de
lugar, falsificado ou apagado muda uma linha. Os testes dirigidos de cada documento dizem o que a linha deve ser.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from xml.etree import ElementTree as ET

import pytest
from app.certificates.cofre import CertificadoA1
from app.ctesimp.gerador import gerar_assinado
from app.ctesimp.schemas import CTeSimplificadoIn
from app.danfe import gerar
from PIL import Image
from pypdf import PdfReader

from notasbr.xml_util import local
from tests import golden_documentos as g
from tests.construir import de_bytes, para_bytes, transformar
from tests.ctesimp_comum import pedido
from tests.damdfe_modais import MODAIS as MODAIS_DO_MDFE
from tests.damdfe_modais import mdfe_do_modal
from tests.golden_pdf import conferir_texto
from tests.impressos_comum import MM, ler_codigos_de_barras, ler_paginas
from tests.test_dacte_modelo import MODAIS, _do_modal
from tests.test_dacte_modelo import _completo as _completar_dacte
from tests.test_dacte_os_modelo import _completo as _completar_os
from tests.test_dacte_simp_modelo import _completo as _completar_simp
from tests.test_fase2_certificado import SENHA, gerar_pfx

#: Código de tabela: o valor escolhe o que se imprime, e trocá-lo mudaria o caso em vez do campo.
CODIGOS = frozenset(
    [
        "cUF",
        "mod",
        "serie",
        "tpAmb",
        "tpEmis",
        "tpCTe",
        "procEmi",
        "verProc",
        "modal",
        "tpServ",
        "tpImp",
        "cDV",
        "cCT",
        "cMDF",
        "retira",
        "indIEToma",
        "indGlobalizado",
        "toma",
        "UF",
        "UFIni",
        "UFFim",
        "UFEnv",
        "UFPer",
        "CST",
        "CSOSN",
        "cUnid",
        "tpMed",
        "respSeg",
        "tpProp",
        "tpRod",
        "tpCar",
        "tpEmit",
        "tpTransp",
        "cStat",
        "indSN",
        "cPais",
        "tpNav",
        "tpTraf",
        "respFat",
        "ferrEmi",
        "direc",
        "indNegociavel",
        "indAlteraPortoDescarga",
        "unidTransp",
        "tpUnidTransp",
        "tpUnidCarga",
    ]
)


def _cheio(xml: bytes) -> bytes:
    """O mesmo XML com um valor próprio em cada folha que não é código."""

    def trocar(raiz: ET.Element) -> None:
        folhas = [
            e
            for bloco in raiz.iter()
            if local(bloco.tag) not in ("Signature", "infCTeSupl", "infMDFeSupl")
            for e in bloco
            if not len(e) and (e.text or "").strip() and local(e.tag) not in CODIGOS
        ]
        for i, folha in enumerate(folhas, start=11):
            valor = folha.text or ""
            if casas := re.fullmatch(r"\d+\.(\d+)", valor):
                tamanho = len(casas[1])
                folha.text = f"{i}.{str(i).zfill(tamanho)[-tamanho:]}"
            elif valor.isdigit() and len(valor) >= 7:
                folha.text = f"{i:04d}{valor[4:]}"
            elif valor.isdigit():
                # Inteiro curto (`qCTe`, `qNFe`): sem valor próprio, trocar um pelo outro passaria.
                folha.text = str(i)
            elif re.search("[A-Za-z]", valor) and not re.match(r"\d{4}-\d\d-", valor):
                folha.text = f"{valor} {i}"

    return transformar(xml, trocar)


def _pontos(imagem: Image.Image) -> str:
    """Tamanho e resumo dos pontos da imagem, sem depender de como ela foi comprimida."""
    return (
        f"{imagem.width}x{imagem.height}:{sha256(imagem.convert('RGB').tobytes()).hexdigest()[:12]}"
    )


def rotulos(pdf: bytes) -> str:
    """Uma linha por texto, de cima para baixo: "o que está logo acima na mesma margem = texto"."""
    leitor = PdfReader(BytesIO(pdf))
    linhas = [f"título = {leitor.metadata.title}"]
    for numero, (pagina, folha) in enumerate(
        zip(ler_paginas(pdf), leitor.pages, strict=True), start=1
    ):
        # As imagens pelos pontos (o QR Code carrega o endereço; os bytes do PNG mudam com o zlib de cada sistema) e o
        # código de barras pelo que ele codifica.
        imagens = sorted(_pontos(i.image) for i in folha.images)
        linhas.append(f"--- folha {numero}, imagens: {' '.join(imagens)}")
        linhas += [f"barras = {c.texto}" for c in ler_codigos_de_barras(pagina)]
        for t in sorted(pagina.textos, key=lambda t: (-round(t.y, 1), t.x)):
            acima = [o for o in pagina.textos if abs(o.x - t.x) < 0.5 and 0 < o.y - t.y < 5 * MM]
            rotulo = min(acima, key=lambda o: o.y).texto if acima else ""
            linhas.append(f"{rotulo} = {t.texto}" if rotulo else t.texto)
    return "\n".join(linhas) + "\n"


def _simplificado() -> bytes:
    modelo = CTeSimplificadoIn(**pedido()).para_dominio(ambiente="2")
    xml = gerar_assinado(modelo, CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()))

    def mais(raiz: ET.Element) -> None:
        _completar_simp(raiz)

        def achar(nome: str) -> ET.Element:
            return next(e for e in raiz.iter() if local(e.tag) == nome)

        def por(pai: ET.Element, nome: str, texto: str | None = None) -> ET.Element:
            novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
            novo.text = texto
            return novo

        for det in [e for e in raiz.iter() if local(e.tag) == "det"]:
            por(det, "vPrestLiq", "1.00")
            for _ in range(5):
                comp = por(det, "Comp")
                por(comp, "xNome", "TAXA")
                por(comp, "vComp", "1.00")
        por(achar("total"), "vTPrestLiq", "1.00")
        por(achar("enderEmit"), "fone", "6233334444")
        por(achar("toma"), "fone", "6155556666")
        por(achar("enderToma"), "xPais", "BRASIL")
        por(por(achar("infCte"), "infCteSub"), "chCte", "5" * 44)
        por(achar("infCarga"), "vCargaAverb", "1.00")
        por(achar("imp"), "vTotTrib", "1.00")
        partilha = por(achar("imp"), "ICMSUFFim")
        for nome in (
            "vBCUFFim",
            "pFCPUFFim",
            "pICMSUFFim",
            "pICMSInter",
            "vFCPUFFim",
            "vICMSUFFim",
        ):
            por(partilha, nome, "1.00")

    return _cheio(_autorizado(transformar(xml, mais)))


def _autorizado(xml: bytes) -> bytes:
    """O `cteSimpProc` com um protocolo de exemplo."""
    raiz = de_bytes(xml)
    ns = raiz.tag.rsplit("}", 1)[0] + "}"
    proc = ET.Element(ns + "cteSimpProc")
    proc.append(raiz)
    protocolo = ET.SubElement(ET.SubElement(proc, ns + "protCTe"), ns + "infProt")
    for nome, texto in (
        ("tpAmb", "2"),
        ("dhRecbto", "2026-11-26T12:00:05-03:00"),
        ("nProt", "152260000000123"),
        ("cStat", "100"),
    ):
        ET.SubElement(protocolo, ns + nome).text = texto
    return para_bytes(proc)


#: O que o motor tolera faltar: sem eles, as condições de cada linha do desenho também são cobradas.
OPCIONAIS = frozenset(
    [
        "fone",
        "CEP",
        "IE",
        "ISUF",
        "xCpl",
        "infCTeSupl",
        "infMDFeSupl",
        "compl",
        "TAF",
        "NroRegEstadual",
        "RNTRC",
        "indGlobalizado",
        "protCTe",
        "protMDFe",
    ]
)


def _sem_opcionais(xml: bytes) -> bytes:
    def tirar(raiz: ET.Element) -> None:
        for pai in list(raiz.iter()):
            for filho in [e for e in pai if local(e.tag) in OPCIONAIS]:
                pai.remove(filho)

    return transformar(xml, tirar)


def _em_contingencia(xml: bytes, tp_emis: str) -> bytes:
    """O mesmo documento emitido em contingência, ainda sem protocolo."""

    def trocar(raiz: ET.Element) -> None:
        for pai in list(raiz.iter()):
            for filho in [e for e in pai if local(e.tag) in ("protCTe", "protMDFe")]:
                pai.remove(filho)
        ide = next(e for e in raiz.iter() if local(e.tag) == "ide")
        next(e for e in ide if local(e.tag) == "tpEmis").text = tp_emis
        ns = ide.tag.rsplit("}", 1)[0] + "}"
        ET.SubElement(ide, ns + "dhCont").text = "2026-11-26T11:00:00-03:00"
        ET.SubElement(ide, ns + "xJust").text = "SEM COMUNICAÇÃO COM A SEFAZ"

    return transformar(xml, trocar)


def _mdfe_com_outros() -> bytes:
    """Peso em tonelada e MDF-e referenciado, que o caso comum não tem."""

    def trocar(raiz: ET.Element) -> None:
        total = next(e for e in raiz.iter() if local(e.tag) == "tot")
        next(e for e in total if local(e.tag) == "cUnid").text = "02"
        ET.SubElement(total, total.tag.rsplit("}", 1)[0] + "}" + "qMDFe").text = "3"

    return _cheio(transformar(g.mdfe_damdfe(chaves_nfe=1), trocar))


CASOS: dict[str, tuple[str, str, Callable[[], bytes]]] = {
    "dacte_simplificado": ("cte", "dacte", _simplificado),
    "dacte": ("cte", "dacte", lambda: _cheio(transformar(g.cte_dacte(), _completar_dacte))),
    **{
        f"dacte_{m}": (
            "cte",
            "dacte",
            lambda m=m: _cheio(transformar(_do_modal(m), _completar_dacte)),
        )
        for m in MODAIS
    },
    "dacte_os": (
        "cteos",
        "dacte_os",
        lambda: _cheio(transformar(g.cteos_dacte_os(), _completar_os)),
    ),
    "damdfe": ("mdfe", "damdfe", lambda: _cheio(g.mdfe_damdfe(chaves_nfe=1))),
    **{
        f"damdfe_{m}": ("mdfe", "damdfe", lambda m=m: _cheio(mdfe_do_modal(m)))
        for m in MODAIS_DO_MDFE
    },
    "dacte_simplificado_nu": ("cte", "dacte", lambda: _sem_opcionais(_simplificado())),
    "dacte_nu": ("cte", "dacte", lambda: _sem_opcionais(_cheio(g.cte_dacte()))),
    "dacte_os_nu": ("cteos", "dacte_os", lambda: _sem_opcionais(_cheio(g.cteos_dacte_os()))),
    "damdfe_nu": ("mdfe", "damdfe", lambda: _sem_opcionais(_cheio(g.mdfe_damdfe()))),
    "damdfe_outros": ("mdfe", "damdfe", _mdfe_com_outros),
    "dacte_simplificado_contingencia": (
        "cte",
        "dacte",
        lambda: _em_contingencia(_simplificado(), "5"),
    ),
    "dacte_contingencia": ("cte", "dacte", lambda: _em_contingencia(_cheio(g.cte_dacte()), "5")),
    "dacte_offline": ("cte", "dacte", lambda: _em_contingencia(_cheio(g.cte_dacte()), "2")),
    "dacte_os_contingencia": (
        "cteos",
        "dacte_os",
        lambda: _em_contingencia(_cheio(g.cteos_dacte_os()), "5"),
    ),
    "damdfe_contingencia": (
        "mdfe",
        "damdfe",
        lambda: _em_contingencia(_cheio(g.mdfe_damdfe()), "2"),
    ),
}


@pytest.mark.parametrize("nome", list(CASOS))
def test_cada_valor_sai_sob_o_seu_rotulo(nome) -> None:
    documento, formato, xml = CASOS[nome]
    conferir_texto(f"rotulos_{nome}", rotulos(gerar(documento, xml(), formato=formato)))
