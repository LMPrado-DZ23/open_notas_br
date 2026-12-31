"""Regras de contingência por modelo (`app.contingencia.regras`), conferidas nos arquivos oficiais versionados.

- prazos: fim do 1º dia útil seguinte (NFC-e, MOC 7.0 Anexo IV §2) e 168 h (MDF-e §11.1; EPEC §3.3.8; off-line do
  CT-e, NT CT-e 2026.004 v1.02 §6), com os trechos lidos dos PDFs oficiais;
- CT-e (57) e CT-e OS (67): off-line e SVC-RS/SVC-SP. As modalidades conferem com o `tpEmis` do XSD vigente
  (`cteTiposBasico_v4.00.xsd`) e com a NT CT-e 2026.004 v1.02 §6, que tirou a FS-DA (5) e o EPEC (4) — o N/A dos
  dois é conferido na NT, no schema e no MOC;
- mapa UF → SVC do CT-e: extraído da página oficial do portal do CT-e (SHA-256 do arquivo salvo), sem digitação.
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
MOC_CTE = "cte/manuais/CTe-MOC-CT-e-Viso-Geral-Verso-4.0-fevereiro-2023.pdf"
ANEXO_I_CTE = "cte/manuais/CTe-Anexo-I-Leiaute-RV.pdf"
XSD_CTE = RAIZ / "src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd"
NT_2026_004 = "../cte-nt-2026-004-2026-12-14/CTe-NT-2026.004-v1.02.pdf"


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
            "mdfe/manuais/MDFe-MOC-MDF-e-Viso-Geral-Verso-3.0b-Agosto-2022.pdf",
            "até 168 horas contadas a partir de sua emissão em contingência",
        ),
        (MOC_CTE, "EPEC \N{EN DASH} Evento Prévio de Emissão em Contingência (Apenas modelo 57)"),
        (MOC_CTE, "Campo tpEmis alterado para “7” (SVC-RS) ou “8” (SVC-SP)"),
        (MOC_CTE, "113 - Serviço SVC em operação"),
        (NT_2026_004, "O tipo de emissão (tpEmis) deixa de aceitar o valor 5"),
        (
            NT_2026_004,
            "O evento EPEC deixa de ser aceito pelo ambiente de autorização, mas o CTe com tipo de emissão EPEC "
            "continua sendo recepcionado para que os eventos já registrados possam ser conciliados",
        ),
        (NT_2026_004, "deverá ocorrer a rejeição de 629"),
        (
            NT_2026_004,
            "Novo tipo de emissão Contingência OffLine (tpEmis=2) passa a ser aceito no CTe de forma imediata",
        ),
        (
            NT_2026_004,
            "Se forma de emissão do CTe for igual a 2 (Contingência OffLine) 5 (FS-DA): dhCont e xJust devem ser "
            "informados",
        ),
        (NT_2026_004, "Autorizado Uso de CTe, autorização fora de prazo"),
        (
            NT_2026_004,
            "Se tipo de emissão for igual a Contingência OffLine (tpEmis=2) ou EPEC (tpEmis=4): O parâmetro sign "
            "deve informado no QR-Code",
        ),
        (NT_2026_004, "Até 26/10/2026 14/12/2026"),
        (
            ANEXO_I_CTE,
            "Se tipo de emissão for igual a Normal ou SVC: O parâmetro sign não deve ser informado no QR-Code",
        ),
        (ANEXO_I_CTE, "204 Rej. Rejeição: Duplicidade de CTe"),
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
    assert regras.prazo_de("58", "2", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("55", "4", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("57", "2", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("67", "2", agora) == agora + timedelta(hours=168)
    assert regras.prazo_de("55", "6", agora) is None
    assert regras.prazo_de("67", "8", agora) is None


def test_modalidade_fora_do_manual_e_recusada() -> None:
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: 4, 5, 6, 7"):
        regras.modalidade("55", "9")
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: nenhum"):
        regras.modalidade("64", "1")
    # DC-e (ADR 0030): só o off-line, tpEmis 2.
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: 2"):
        regras.modalidade("99", "9")


@cache
def _tp_emis_do_xsd(tipo: str) -> set[str]:
    """Enumeração de `ide/tpEmis` do tipo (`TCTe` ou `TCTeOS`) no XSD vigente do CT-e."""
    from lxml import etree

    xs = "{http://www.w3.org/2001/XMLSchema}"
    raiz = etree.parse(str(XSD_CTE))
    tp_emis = raiz.find(
        f".//{xs}complexType[@name='{tipo}']//{xs}element[@name='ide']//{xs}element[@name='tpEmis']"
    )
    return {item.get("value") for item in tp_emis.iter(f"{xs}enumeration")}


@pytest.mark.parametrize(
    ("modelo", "tipo", "esperado"),
    [("57", "TCTe", {"2", "7", "8"}), ("67", "TCTeOS", {"2", "7", "8"})],
)
def test_modalidades_do_cte_estao_no_tpemis_do_xsd_vigente(
    modelo: str, tipo: str, esperado: set[str]
) -> None:
    implementadas = {tp for m, tp in regras.MODALIDADES if m == modelo}
    assert implementadas == esperado
    assert implementadas <= _tp_emis_do_xsd(tipo)


@pytest.mark.parametrize(("modelo", "tipo"), [("57", "TCTe"), ("67", "TCTeOS")])
def test_fs_da_saiu_com_a_nt_2026_004_e_nao_e_modalidade(modelo: str, tipo: str) -> None:
    """N/A com fonte: o MOC 4.00 (fev/2023, §11.3.2) descrevia a FS-DA (5); a NT 2026.004 §6 e o XSD a tiraram."""
    assert "Aplicável aos modelos 57 e 67." in _texto_pdf(MOC_CTE)
    assert "O tipo de emissão (tpEmis) deixa de aceitar o valor 5" in _texto_pdf(NT_2026_004)
    assert "5" not in _tp_emis_do_xsd(tipo)
    with pytest.raises(regras.ContingenciaInvalida, match="tpEmis '5'"):
        regras.modalidade(modelo, "5")


@pytest.mark.parametrize("modelo", ["57", "67"])
def test_epec_nao_e_modalidade_do_cte_nem_do_cteos(modelo: str) -> None:
    """N/A com fonte: o CT-e OS nunca teve EPEC ("Aplicável ao modelo 57", MOC §11.2 d)); o do CT-e saiu com a NT
    2026.004 §6 ("O evento EPEC deixa de ser aceito"), embora o `TCTe` ainda liste o 4 para conciliação."""
    assert "Aplicável ao modelo 57." in _texto_pdf(MOC_CTE)
    assert "O evento EPEC deixa de ser aceito" in _texto_pdf(NT_2026_004)
    assert "4" not in _tp_emis_do_xsd("TCTeOS") and "4" in _tp_emis_do_xsd("TCTe")
    with pytest.raises(regras.ContingenciaInvalida, match="aceitos: 2, 7, 8"):
        regras.modalidade(modelo, "4")


def test_offline_do_cte_tem_dhcont_e_prazo_de_168h() -> None:
    for modelo in ("57", "67"):
        offline = regras.modalidade(modelo, "2")
        assert (
            offline.transmissao_posterior
            and offline.exige_justificativa
            and not offline.evento_previo
        )
        assert offline.fonte == "NT CT-e 2026.004 v1.02 §6" and "150" in offline.prazo_regra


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
    # A SVC atende nos endereços da SEFAZ virtual que a abriga (`app.contingencia.cte.AUTORIZADOR_DA_SVC`).
    assert (
        "Sefaz Virtual Rio Grande do Sul - (SVRS) e Sefaz Virtual de Contingência do RS (SVC-RS)"
        in texto
    )
    assert (
        "Sefaz Virtual São Paulo - (SVSP) e Sefaz Virtual de Contingência de SP (SVC-SP)" in texto
    )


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


# --- SVC da NF-e por ambiente (páginas oficiais de produção e de homologação) --------------------------------------


@pytest.mark.parametrize(
    ("uf", "ambiente", "esperado"),
    [
        ("PI", "1", ("SVC-AN", "6")),
        ("PI", "2", ("SVC-RS", "7")),
        ("SP", "1", ("SVC-AN", "6")),
        ("SP", "2", ("SVC-AN", "6")),
        ("GO", "1", ("SVC-RS", "7")),
        ("GO", "2", ("SVC-RS", "7")),
    ],
)
def test_svc_da_uf_da_nfe_pelo_ambiente(uf: str, ambiente: str, esperado: tuple[str, str]) -> None:
    assert regras.svc_da_uf("55", uf, ambiente) == esperado


def test_so_o_pi_muda_de_svc_entre_producao_e_homologacao() -> None:
    mudam = {
        uf
        for uf in sorted(UFS_BR)
        if regras.svc_da_uf("55", uf, "1") != regras.svc_da_uf("55", uf, "2")
    }
    assert mudam == {"PI"}


def test_producao_por_ambiente_e_o_arquivo_de_producao_do_projeto() -> None:
    for uf in UFS_BR:
        assert regras.svc_da_uf("55", uf, "1") == regras.svc_da_uf("55", uf)


@pytest.mark.parametrize("ambiente", ["1", "2"])
def test_uf_fora_da_pagina_do_ambiente_e_recusada(ambiente: str) -> None:
    with pytest.raises(regras.ContingenciaInvalida, match="sem SVC"):
        regras.svc_da_uf("55", "ZZ", ambiente)


def test_ambiente_invalido_e_recusado() -> None:
    with pytest.raises(regras.ContingenciaInvalida, match="tpAmb"):
        regras.svc_da_uf("55", "PI", "3")


def test_conferir_svc_da_nfe_usa_o_ambiente() -> None:
    assert regras.conferir_svc("55", "PI", "7", "2") == "SVC-RS"
    assert regras.conferir_svc("55", "PI", "6", "1") == "SVC-AN"
    with pytest.raises(regras.ContingenciaInvalida, match="SVC-RS"):
        regras.conferir_svc("55", "PI", "6", "2")
    with pytest.raises(regras.ContingenciaInvalida, match="SVC-AN"):
        regras.conferir_svc("55", "PI", "7", "1")


def test_ambiente_nao_muda_o_cte() -> None:
    """As páginas de produção e de homologação do portal CT-e trazem as mesmas linhas de SVC e as mesmas listas."""
    import re
    from pathlib import Path

    def linhas(ambiente: str) -> list[str]:
        pasta = Path("sources/oficiais/cte-distdfe-2026-12-13")
        texto = (pasta / f"cte-portal-webservices-{ambiente}.aspx").read_text(
            encoding="utf-8", errors="replace"
        )
        texto = " ".join(re.sub(r"<[^>]+>", " ", texto).split())
        inicio = texto.index("Estados que utilizam a SVSP")
        fim = texto.index("Autorizadores de contingência")
        fim = texto.index("Sefaz Mato Grosso - (MT)", fim)
        return [texto[inicio:fim]]

    assert linhas("producao") == linhas("homologacao")
    for uf in ("SP", "GO", "MG"):
        assert (
            regras.svc_da_uf("57", uf, "2")
            == regras.svc_da_uf("57", uf, "1")
            == regras.svc_da_uf("57", uf)
        )


UFS_BR = [
    "AC",
    "AL",
    "AM",
    "AP",
    "BA",
    "CE",
    "DF",
    "ES",
    "GO",
    "MA",
    "MG",
    "MS",
    "MT",
    "PA",
    "PB",
    "PE",
    "PI",
    "PR",
    "RJ",
    "RN",
    "RO",
    "RR",
    "RS",
    "SC",
    "SE",
    "SP",
    "TO",
]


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
        ({"tipo_emissao": "2"}, "NF-e aceita tpEmis 1"),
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


def test_dh_registro_do_epec_sem_fuso_ou_fora_do_formato_nao_vira_instante() -> None:
    from app.contingencia.servico import instante_do_registro

    assert instante_do_registro("2026-12-02T12:00:00-03:00") == datetime(
        2026, 12, 2, 15, 0, tzinfo=UTC
    )
    assert instante_do_registro("2026-12-02T12:00:00") is None
    assert instante_do_registro("ontem") is None
    assert instante_do_registro(None) is None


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
