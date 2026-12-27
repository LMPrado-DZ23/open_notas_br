"""CBS de 2027 e redutor de compras governamentais, publicados no Portal da NF-e em 24/12/2026.

Fontes (`sources/oficiais/portal-nfe-2026-12-26/`): Tabela de Alíquotas da CBS (IT 2026.002 v2.00) e tabela do redutor de
compras governamentais (IT 2026.005 v1.00). Regras: NT 2025.002-RTC v1.61, UB56-20 (rejeição 1037) e NT 2026.004 v1.02 §3
(rejeição 326): "A partir de 2027, a alíquota da CBS deve ser igual a alíquota vigente ... Consultar Tabela de Alíquotas da
CBS"; na compra da União, "a soma das alíquotas de IBSUF, IBSMun e CBS vigentes na data de emissão".
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.dfe_servicos.leiaute import CompraGovIn, conferir_compra_gov
from app.nfag.pedido import ROTULOS_IBSCBS as NFAG
from app.nfgas.pedido import ROTULOS_IBSCBS as NFGAS
from app.rtc import regras
from app.tributario import aliquotas_publicadas as publicadas
from scripts import extrair_tabelas_rtc as extrator

from tests.test_rtc_regras import MANAUS, _ctx, _grupo

RAIZ = Path(__file__).resolve().parent.parent
CNPJ = "11222333000181"
PRIMEIRO_DIA, ULTIMO_DIA = date(2027, 1, 1), date(2027, 12, 31)
VESPERA, DIA_SEGUINTE = date(2026, 12, 31), date(2028, 1, 1)
FEVEREIRO, INCIDENCIA = date(2027, 2, 28), date(2027, 3, 1)


# --------------------------------------------------------------------------------------- as tabelas


def _planilha(fonte: publicadas.Publicacao) -> list[dict[str, str]]:
    return [
        linha
        for linha in extrator.ler_planilha(RAIZ / fonte.arquivo, fonte.sha256, "Planilha1")
        if linha
    ]


def test_a_cbs_do_motor_e_a_da_planilha() -> None:
    _titulo, cabecalho, de_2026, de_2027 = _planilha(publicadas.TABELA_CBS)
    assert cabecalho["B"] == "Alíquota a ser informada nos Documentos Fiscais"
    assert (de_2026["A"], round(Decimal(de_2026["B"]), 6)) == ("2026", Decimal("0.009"))
    assert (de_2027["A"], de_2027["B"]) == ("2027", "0.104")
    assert "Resolução nº 61/2026 do Senado Federal" in de_2027["C"]
    assert "alíquota 10,5%" in de_2027["C"] and "art. 347 da LC 214/25" in de_2027["C"]


def test_o_redutor_do_motor_e_o_da_planilha() -> None:
    _titulo, cabecalho, unica = _planilha(publicadas.TABELA_REDUTOR)
    assert cabecalho["B"] == "Redutor para compras governamentais"
    assert (unica["A"], round(Decimal(unica["B"]), 6)) == ("2027", Decimal("0.397"))
    assert "Resolução nº 61/2026 do Senado Federal" in unica["C"]


def test_fontes_estao_no_manifesto() -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f}
    for fonte in (publicadas.TABELA_CBS, publicadas.TABELA_REDUTOR):
        assert manifesto[fonte.arquivo] == fonte.sha256


@pytest.mark.parametrize(
    ("quando", "cbs", "redutor"),
    [
        (VESPERA, None, None),
        (PRIMEIRO_DIA, Decimal("10.4"), Decimal("39.7")),
        (ULTIMO_DIA, Decimal("10.4"), Decimal("39.7")),
        (DIA_SEGUINTE, None, None),
    ],
)
def test_vigencia_por_data(quando: date, cbs: Decimal | None, redutor: Decimal | None) -> None:
    assert publicadas.cbs_publicada(quando) == cbs
    assert publicadas.cbs_publicada(quando.year) == cbs
    achado = publicadas.redutor_compra_governamental(quando)
    assert (achado and achado.percentual) == redutor
    if achado is not None:
        assert achado.ppm == 397_000
        assert achado.fonte is publicadas.TABELA_REDUTOR
        assert "61/2026" in achado.fundamento and "art. 472" in achado.fundamento


@pytest.mark.parametrize(
    ("quando", "ppm", "aceito"),
    [
        (PRIMEIRO_DIA, 397_000, True),
        (PRIMEIRO_DIA, 0, True),  # exceções do parágrafo único do art. 472
        (PRIMEIRO_DIA, 396_999, False),
        (PRIMEIRO_DIA, 397_001, False),
        (ULTIMO_DIA, 50_000, False),
        (VESPERA, 50_000, None),
        (DIA_SEGUINTE, 50_000, None),
    ],
)
def test_comparacao_do_redutor_informado(quando: date, ppm: int, aceito: bool | None) -> None:
    assert publicadas.redutor_confere(ppm, quando) is aceito


def test_aviso_da_origem_cita_a_tabela_e_a_resolucao() -> None:
    aviso = publicadas.aviso_da_aliquota(2027)
    assert aviso == (
        "CBS de 10,4% em 2027: Tabela de Alíquotas da CBS (IT 2026.002 v2.00), que aplica a Resolução do Senado Federal "
        "61/2026 (10,5%) menos 0,1 ponto percentual (LC 214/2025, art. 347), sem redução nem redutor"
    )
    assert publicadas.aviso_da_aliquota(2026) is None and publicadas.aviso_da_aliquota(2028) is None


# --------------------------------------------------------------------------- a alíquota no documento


def _aliquotas(
    cbs: int, *, padrao: bool = True, regular: bool = False, alczfm: bool = False, **ctx: Any
) -> list[Any]:
    """Alíquotas aceitas para a CBS quando a informada é recusada; vazia quando passa."""
    recusas: list[Any] = []

    def registrar(_codigo: Any, **d: Any) -> None:
        if d["grupo"] == "gCBS.pCBS_ppm":
            assert "rejeição 326" in d["regra"]
            recusas.append(d["esperado"])

    def mudar(d: dict[str, Any]) -> None:
        d["gCBS"]["pCBS_ppm"] = cbs

    regras.conferir_aliquotas(
        registrar,
        1,
        _grupo(mudar),
        _ctx(**ctx),
        NFAG,
        regular=regular,
        alczfm=alczfm,
        cbs_zero_cclass=None,
        aliquota_padrao=padrao,
    )
    return recusas


#: Rejeição da alíquota do ano, por ente (NT 2026.004 v1.02 §3).
REJEICAO = {"UF": "rejeição 316", "Mun": "rejeição 321", "CBS": "rejeição 326"}


def _recusas(
    aliquotas: dict[str, int],
    quando: date,
    *,
    rotulos: regras.Rotulos = NFAG,
    regra: str | None = None,
    **ctx: Any,
) -> dict[str, Any]:
    """Ente -> alíquotas aceitas, para cada alíquota recusada; `regra` separa a rejeição pedida das outras."""
    recusas: dict[str, Any] = {}

    def registrar(_codigo: Any, **d: Any) -> None:
        ente = {"gIBSUF": "UF", "gIBSMun": "Mun", "gCBS": "CBS"}[d["grupo"].split(".")[0]]
        if (regra or REJEICAO[ente]) in d["regra"]:
            recusas[ente] = d["esperado"]

    def mudar(d: dict[str, Any]) -> None:
        for ente, tag in (("UF", "gIBSUF"), ("Mun", "gIBSMun"), ("CBS", "gCBS")):
            d[tag][f"p{tag[1:]}_ppm"] = aliquotas[ente]

    regras.conferir_aliquotas(
        registrar,
        1,
        _grupo(mudar),
        _ctx(emissao=quando, **ctx),
        rotulos,
        regular=False,
        alczfm=False,
        cbs_zero_cclass=None,
        aliquota_padrao=True,
    )
    return recusas


@pytest.mark.parametrize("quando", [INCIDENCIA, ULTIMO_DIA])
@pytest.mark.parametrize("homologacao", [False, True])
def test_cbs_de_2027_e_conferida_pela_tabela(quando: date, homologacao: bool) -> None:
    assert _aliquotas(104_000, emissao=quando, homologacao=homologacao) == []
    for errada in (9_000, 103_999, 104_001, 105_000, 0):
        assert _aliquotas(errada, emissao=quando, homologacao=homologacao) == [[104_000]]


@pytest.mark.parametrize("quando", [PRIMEIRO_DIA, FEVEREIRO])
@pytest.mark.parametrize("homologacao", [False, True])
@pytest.mark.parametrize("uf", [1_000, 500])
@pytest.mark.parametrize("mun", [0, 500])
@pytest.mark.parametrize("cbs", [9_000, 104_000])
def test_ate_fevereiro_de_2027_valem_as_de_2026_e_as_de_2027(
    quando: date, homologacao: bool, uf: int, mun: int, cbs: int
) -> None:
    """NT 2027.001 v1.00, p. 3: "0.9 ou 10.40", "0.1 ou 0.05" e "0.0 ou 0.05", cada uma com o seu "ou": as oito
    combinações passam, nos dois ambientes."""
    assert _recusas({"UF": uf, "Mun": mun, "CBS": cbs}, quando, homologacao=homologacao) == {}


@pytest.mark.parametrize("quando", [PRIMEIRO_DIA, FEVEREIRO])
@pytest.mark.parametrize("homologacao", [False, True])
def test_na_transicao_outra_aliquota_e_recusada(quando: date, homologacao: bool) -> None:
    assert _recusas({"UF": 0, "Mun": 1_000, "CBS": 0}, quando, homologacao=homologacao) == {
        "UF": [500, 1_000],
        "Mun": [0, 500],
        "CBS": [9_000, 104_000],
    }


@pytest.mark.parametrize("homologacao", [False, True])
def test_desde_a_incidencia_so_as_de_2027(homologacao: bool) -> None:
    assert (
        _recusas({"UF": 500, "Mun": 500, "CBS": 104_000}, INCIDENCIA, homologacao=homologacao) == {}
    )
    assert _recusas({"UF": 1_000, "Mun": 0, "CBS": 9_000}, INCIDENCIA, homologacao=homologacao) == {
        "UF": [500],
        "Mun": [500],
        "CBS": [104_000],
    }


#: Regra 347 (NT 2027.001, última seção): tpEnteGov -> entes zerados de 01/03/2027 a 2032.
ZERADOS = {
    "1": {"UF", "Mun"},
    "2": {"Mun"},
    "3": {"Mun"},
    "4": {"UF"},
    "5": set(),
    "6": set(),
}


@pytest.mark.parametrize("ente", ZERADOS)
@pytest.mark.parametrize("rotulos", [NFAG, NFGAS], ids=["nfag", "nfgas"])
def test_compra_governamental_zera_os_outros_entes_desde_a_incidencia(ente: str, rotulos) -> None:
    compra = regras.CompraGov(tpEnteGov=ente, pRedutor_ppm=397_000)
    cheias = {"UF": 500, "Mun": 500, "CBS": 104_000}
    ctx = {"compra_gov": compra, "rotulos": rotulos}
    for antes in (PRIMEIRO_DIA, FEVEREIRO):
        assert _recusas(cheias, antes, regra="rejeição", **ctx) == {}
    for depois in (INCIDENCIA, date(2032, 12, 31)):
        recusas = _recusas(cheias, depois, regra="rejeição 347", **ctx)
        assert recusas == dict.fromkeys(ZERADOS[ente], 0)
    # Em 2033 a mesma regra zera também a CBS dos entes 2, 3 e 4.
    em_2033 = ZERADOS[ente] | ({"CBS"} if ente in "234" else set())
    assert _recusas(cheias, date(2033, 1, 1), regra="rejeição 347", **ctx) == dict.fromkeys(
        em_2033, 0
    )


def test_na_transicao_a_compra_da_uniao_tem_tambem_a_soma_das_aliquotas() -> None:
    """NT 2026.004 v1.02 §3 (10,5% da União), que a NT 2027.001 não revoga, com as duas da transição."""
    compra = regras.CompraGov(tpEnteGov="1", pRedutor_ppm=397_000)
    for aceita in (9_000, 104_000, 105_000):
        assert _aliquotas(aceita, emissao=FEVEREIRO, compra_gov=compra) == []
    assert _aliquotas(0, emissao=FEVEREIRO, compra_gov=compra) == [[9_000, 104_000, 105_000]]


def test_sem_numero_publicado_ou_sem_aliquota_padrao_fica_com_o_autorizador() -> None:
    assert _aliquotas(12_345, emissao=DIA_SEGUINTE) == []
    assert _aliquotas(12_345, emissao=PRIMEIRO_DIA, padrao=False) == []


def test_excecoes_de_2027() -> None:
    """Tributação regular e `gALCZFMCBS` levam zero, com ou sem alíquota padrão. A área incentivada sozinha não: a
    exceção da área, sem o grupo, é da regra de 2026."""
    for padrao in (True, False):
        assert _aliquotas(0, emissao=INCIDENCIA, regular=True, padrao=padrao) == []
        assert _aliquotas(104_000, emissao=INCIDENCIA, regular=True, padrao=padrao) == [[0]]
        assert _aliquotas(0, emissao=INCIDENCIA, alczfm=True, padrao=padrao) == []
        assert _aliquotas(104_000, emissao=INCIDENCIA, alczfm=True, padrao=padrao) == [[0]]
    na_zfm = {"cmun_fg": MANAUS, "cmun_emit": MANAUS}
    for quando in (VESPERA, PRIMEIRO_DIA, FEVEREIRO):
        assert _aliquotas(0, emissao=quando, **na_zfm) == []
    assert _aliquotas(0, emissao=INCIDENCIA, **na_zfm) == [[104_000]]


@pytest.mark.parametrize("cbs", [0, 9_000, 104_000])
def test_na_transicao_o_galczfmcbs_aceita_zero_e_as_duas_aliquotas(cbs: int) -> None:
    for quando in (PRIMEIRO_DIA, FEVEREIRO):
        assert _aliquotas(cbs, emissao=quando, alczfm=True) == []
        assert _aliquotas(12_345, emissao=quando, alczfm=True) == [[0, 9_000, 104_000]]


def test_2026_nao_muda_em_producao_e_aceita_a_de_2027_em_homologacao() -> None:
    assert _aliquotas(9_000, emissao=VESPERA) == []
    assert _aliquotas(104_000, emissao=VESPERA) == [[9_000]]
    for aceita in (9_000, 104_000):
        assert _aliquotas(aceita, emissao=VESPERA, homologacao=True) == []
    assert _aliquotas(105_000, emissao=VESPERA, homologacao=True) == [[9_000, 104_000]]
    assert _aliquotas(9_000, emissao=PRIMEIRO_DIA, homologacao=True) == []


@pytest.mark.parametrize(
    ("ente", "aceita"),
    [
        ("1", 105_000),  # 10,4% + 0,05% + 0,05%
        ("2", 104_000),
        ("3", 104_000),
        ("4", 104_000),
        ("5", 104_000),
        ("6", 104_000),
    ],
)
def test_compra_governamental_de_2027(ente: str, aceita: int) -> None:
    compra = regras.CompraGov(tpEnteGov=ente, pRedutor_ppm=397_000)
    assert _aliquotas(aceita, emissao=INCIDENCIA, compra_gov=compra) == []
    outra = 104_000 if ente == "1" else 105_000
    assert _aliquotas(outra, emissao=INCIDENCIA, compra_gov=compra) == [[aceita]]
    assert _aliquotas(12_345, emissao=DIA_SEGUINTE, compra_gov=compra) == []


# ------------------------------------------------------------------------------------- o redutor


def _redutor(
    ppm: int, *, ano: int = 2027, ente: str = "1", operacao: str = "1"
) -> list[tuple[str, Any, Any]]:
    achados: list[tuple[str, Any, Any]] = []

    class Coletor:
        def add(self, _codigo: Any, **d: Any) -> None:
            if d["campo"] == "ide.gCompraGov.pRedutor_ppm":
                achados.append((d["regra"], d["esperado"], d["recebido"]))

    compra = CompraGovIn.model_validate(
        {"tpEnteGov": ente, "pRedutor_ppm": ppm, "tpOperGov": operacao}
    )
    conferir_compra_gov(Coletor(), compra, cnpj_emit=CNPJ, fonte="Anexo I", ano_atual=ano)  # type: ignore[arg-type]
    return achados


def test_redutor_fora_da_tabela_e_recusado_com_o_motivo() -> None:
    ((regra, esperado, recebido),) = _redutor(50_000)
    assert "IT 2026.005 v1.00" in regra and "Resolução do Senado Federal 61/2026" in regra
    assert (esperado, recebido) == ([0, 397_000], 50_000)


@pytest.mark.parametrize("ente", ["1", "2", "3", "4"])
def test_redutor_da_administracao_direta_autarquica_e_fundacional(ente: str) -> None:
    assert _redutor(397_000, ente=ente) == [] and _redutor(0, ente=ente) == []
    assert len(_redutor(396_000, ente=ente)) == 1


def test_redutor_que_a_tabela_nao_decide_fica_com_o_autorizador() -> None:
    # Consórcio público e Comitê Gestor do IBS não estão no art. 2º da resolução.
    assert _redutor(50_000, ente="5") == [] and _redutor(50_000, ente="6") == []
    # tpOperGov 2 e 3 seguem um documento anterior, que pode ser de outro ano.
    assert _redutor(50_000, operacao="2") == [] and _redutor(50_000, operacao="3") == []
    assert len(_redutor(50_000, operacao="4")) == 1
    assert _redutor(50_000, ano=2026) == [] and _redutor(50_000, ano=2028) == []


async def test_rota_de_aliquotas_traz_o_redutor_so_em_2027(cliente, tenant_pronto) -> None:
    resposta = await cliente.get("/v1/tax/aliquotas", headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200
    com_redutor = {
        a["ano"]: a["redutor_compra_governamental"]
        for a in resposta.json()
        if a["redutor_compra_governamental"] is not None
    }
    assert com_redutor == {2027: "0.397"}
