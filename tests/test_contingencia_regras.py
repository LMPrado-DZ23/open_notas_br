"""Regras de contingência por modelo (`app.contingencia.regras`), conferidas nos arquivos oficiais versionados.

- prazos: fim do 1º dia útil seguinte (NFC-e, MOC 7.0 Anexo IV §2) e 168 h (MDF-e §11.1; CT-e §11.5.1; EPEC
  §3.3.8), com os trechos lidos dos PDFs oficiais;
- mapa UF → SVC do CT-e: extraído da página oficial do portal do CT-e (SHA-256 do manifesto), sem digitação.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import pytest
from app.contingencia import regras
from app.core.fiscal import FUSO_BRASILIA
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parent.parent
MANUAIS = RAIZ / "sources/oficiais/insumos-2026-12-03"


@cache
def _texto_pdf(relativo: str) -> str:
    leitor = PdfReader(str(MANUAIS / relativo))
    return " ".join(" ".join((p.extract_text() or "").split()) for p in leitor.pages)


@pytest.mark.parametrize(
    ("arquivo", "trecho"),
    [
        (
            "nfe/manuais/Anexo-IV-Manual-de-Contingncia-NFC-e.pdf",
            "o final do primeiro dia útil subsequente contado a partir de sua emissão",
        ),
        (
            "nfe/manuais/Anexo-IV-Manual-de-Contingncia-NFC-e.pdf",
            "Nos casos de contingências 4 e 9 o contribuinte deverá preencher, obrigatoriamente",
        ),
        (
            "nfe/manuais/Anexo-IV-Manual-de-Contingncia-NFC-e.pdf",
            "“Via do Estabelecimento”",
        ),
        (
            "mdfe/manuais/MOC-MDFe-VisaoGeral-v3.00b.pdf",
            "até 168 horas contadas a partir de sua emissão em contingência",
        ),
        (
            "cte/manuais/CTe-MOC-CT-e-Viso-Geral-Verso-4.0-fevereiro-2023.pdf",
            "observando o prazo limite de 168 horas a partir da emissão do documento",
        ),
        (
            "nfe/manuais/MOC-MOC-verso-7.0-NF-e-e-NFC-e.pdf",
            "não existe a possibilidade do retorno",
        ),
        (
            "nfe/manuais/Anexo-III-Manual-de-Contingncia-NF-e.pdf",
            "As NF-e emitidas com uma das SVC não precisam ser transmitidas para a SEFAZ de origem",
        ),
    ],
)
def test_trecho_citado_existe_no_manual_oficial(arquivo: str, trecho: str) -> None:
    assert " ".join(trecho.split()) in _texto_pdf(arquivo)


def test_primeiro_dia_util_pula_o_fim_de_semana() -> None:
    sexta = datetime(2026, 12, 11, 22, 0, tzinfo=FUSO_BRASILIA)
    assert regras.fim_do_primeiro_dia_util_seguinte(sexta) == datetime(
        2026, 12, 14, 23, 59, 59, tzinfo=FUSO_BRASILIA
    )
    terca_utc = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    assert regras.fim_do_primeiro_dia_util_seguinte(terca_utc).day == 16


def test_168_horas_e_svc_sem_prazo() -> None:
    agora = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert regras.prazo_de("57", "5", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("55", "4", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("55", "6", agora) is None


def test_modalidade_fora_do_manual_e_recusada() -> None:
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: 4, 6, 7"):
        regras.modalidade("55", "9")
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: nenhum"):
        regras.modalidade("99", "1")
    assert regras.modalidade("67", "5").nome == "FS-DA"
    assert (
        "67",
        "4",
    ) not in regras.MODALIDADES  # EPEC é "Apenas modelo 57" (MOC CT-e 4.00 §11.3.4)


@pytest.mark.parametrize(
    ("modelo", "uf", "esperado"),
    [
        ("55", "SP", ("SVC-AN", "6")),
        ("55", "go", ("SVC-RS", "7")),
        ("57", "SP", ("SVC-RS", "7")),
        ("57", "GO", ("SVC-SP", "8")),
        ("67", "PE", ("SVC-RS", "7")),
        ("67", "MG", ("SVC-SP", "8")),
    ],
)
def test_svc_da_uf(modelo: str, uf: str, esperado: tuple[str, str]) -> None:
    assert regras.svc_da_uf(modelo, uf) == esperado


@pytest.mark.parametrize(("modelo", "uf"), [("55", "ZZ"), ("57", "ZZ"), ("65", "SP")])
def test_uf_sem_svc_e_recusada(modelo: str, uf: str) -> None:
    with pytest.raises(regras.ContingenciaInvalida, match="sem SVC"):
        regras.svc_da_uf(modelo, uf)


def test_conferir_svc() -> None:
    assert regras.conferir_svc("55", "SP", "6") == "SVC-AN"
    with pytest.raises(regras.ContingenciaInvalida, match="outra SVC"):
        regras.conferir_svc("55", "SP", "7")


def test_mapa_do_cte_e_o_da_pagina_oficial() -> None:
    dados = json.loads(regras.ARQUIVO_SVC_CTE.read_text(encoding="utf-8"))
    origem = RAIZ / dados["arquivo_origem"]
    assert hashlib.sha256(origem.read_bytes()).hexdigest() == dados["fonte_sha256"]
    texto = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", origem.read_text("utf-8"))))

    def ufs(rotulo: str) -> set[str]:
        achado = re.search(rf"{rotulo}: ((?:[A-Z]{{2}}, )*[A-Z]{{2}})", texto)
        assert achado, rotulo
        return set(achado.group(1).split(", "))

    svsp = ufs("Estados que utilizam a SVSP - Sefaz Virtual de São Paulo")
    svrs = ufs("Estados que utilizam a SVRS - Sefaz Virtual do RS")
    assert "Aqueles que autorizam na SVRS, MG, PR, RS" in texto
    assert "Aqueles que autorizam na SVSP, MT, MS, SP" in texto
    assert set(dados["svc_sp"]) == svrs | {"MG", "PR", "RS"}
    assert set(dados["svc_rs"]) == svsp | {"MT", "MS", "SP"}
    assert len(set(dados["svc_sp"]) | set(dados["svc_rs"])) == 27


# --- domínio da NF-e: `dhCont`/`xJust` (MOC 7.0 Anexo III §2.1.3.5 e §2.1.4; Anexo IV §3) -----------------


def _nota(**extra):
    from tests.test_nfe_gerador import nota

    return nota(**extra)


DH_CONT = datetime(2026, 11, 25, 8, 0, tzinfo=UTC)
JUST = "SEFAZ de origem fora do ar"


@pytest.mark.parametrize(
    ("extra", "trecho"),
    [
        ({"tipo_emissao": "9"}, "NF-e aceita tpEmis 1"),
        ({"tipo_emissao": "5"}, "NF-e aceita tpEmis 1"),
        ({"dh_contingencia": DH_CONT}, "só existem em emissão de contingência"),
        ({"justificativa_contingencia": JUST}, "só existem em emissão de contingência"),
        ({"tipo_emissao": "4"}, "exige dhCont e xJust"),
        ({"tipo_emissao": "4", "dh_contingencia": DH_CONT}, "exige dhCont e xJust"),
        (
            {
                "tipo_emissao": "6",
                "dh_contingencia": DH_CONT,
                "justificativa_contingencia": "curta",
            },
            "15 a 256",
        ),
        (
            {
                "tipo_emissao": "6",
                "dh_contingencia": datetime(2026, 11, 25, 8, 0),
                "justificativa_contingencia": JUST,
            },
            "fuso",
        ),
        (
            {
                "tipo_emissao": "7",
                "dh_emissao": datetime(2026, 11, 25, 7, 0, tzinfo=UTC),
                "dh_contingencia": DH_CONT,
                "justificativa_contingencia": JUST,
            },
            "posterior à emissão",
        ),
    ],
)
def test_contingencia_incoerente_e_recusada(extra: dict, trecho: str) -> None:
    from app.nfe.base import ErroDeNFe

    with pytest.raises(ErroDeNFe, match=trecho):
        _nota(**extra).validar()


def test_dhcont_com_emissao_sem_fuso_nao_e_comparado() -> None:
    _nota(tipo_emissao="4", dh_contingencia=DH_CONT, justificativa_contingencia=JUST).validar()


def test_dh_registro_do_epec_fora_do_formato_vira_hora_local() -> None:
    from app.contingencia.nfe import _instante

    assert _instante("2026-12-02T12:00:00-03:00") == datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    assert _instante("ontem") is None
    assert _instante(None) is None


def test_conteudo_pronto_tambem_leva_dhcont_e_xjust() -> None:
    """Contrato v2 (conteúdo pronto): `dhCont`/`xJust` entram no `ide` pelo montador do XSD."""
    from app.nfe.gerador import gerar_nfe
    from app.nfe.validacao import validar_xsd
    from lxml import etree

    from tests.test_nfe_conteudo_pronto import _conteudo
    from tests.test_nfe_conteudo_pronto import _nota as nota_pronta

    xml = gerar_nfe(
        nota_pronta(
            _conteudo(),
            tipo_emissao="6",
            dh_contingencia=DH_CONT,
            justificativa_contingencia=JUST,
        )
    )
    ide = etree.fromstring(xml).find(".//{*}ide")
    assert ide.findtext("{*}tpEmis") == "6"
    assert ide.findtext("{*}dhCont") == "2026-11-25T05:00:00-03:00"
    assert ide.findtext("{*}xJust") == JUST
    from app.certificates.cofre import CertificadoA1
    from app.nfe.assinatura import assinar_nfe

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    validar_xsd(assinar_nfe(xml, CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())))
