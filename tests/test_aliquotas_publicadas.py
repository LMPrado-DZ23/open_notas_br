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
from app.rtc import regras
from app.tributario import aliquotas_publicadas as publicadas
from scripts import extrair_tabelas_rtc as extrator

from tests.test_rtc_regras import MANAUS, _ctx, _grupo

RAIZ = Path(__file__).resolve().parent.parent
CNPJ = "11222333000181"
PRIMEIRO_DIA, ULTIMO_DIA = date(2027, 1, 1), date(2027, 12, 31)
VESPERA, DIA_SEGUINTE = date(2026, 12, 31), date(2028, 1, 1)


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


@pytest.mark.parametrize("quando", [PRIMEIRO_DIA, date(2027, 2, 28), date(2027, 3, 1), ULTIMO_DIA])
def test_cbs_de_2027_e_conferida_pela_tabela(quando: date) -> None:
    assert _aliquotas(104_000, emissao=quando) == []
    for errada in (9_000, 103_999, 104_001, 105_000, 0):
        assert _aliquotas(errada, emissao=quando) == [[104_000]]


def test_sem_numero_publicado_ou_sem_aliquota_padrao_fica_com_o_autorizador() -> None:
    assert _aliquotas(12_345, emissao=DIA_SEGUINTE) == []
    assert _aliquotas(12_345, emissao=PRIMEIRO_DIA, padrao=False) == []


def test_excecoes_de_2027() -> None:
    """Tributação regular e `gALCZFMCBS` levam zero, com ou sem alíquota padrão. A área incentivada sozinha não: a
    exceção da área, sem o grupo, é da regra de 2026."""
    for padrao in (True, False):
        assert _aliquotas(0, emissao=PRIMEIRO_DIA, regular=True, padrao=padrao) == []
        assert _aliquotas(104_000, emissao=PRIMEIRO_DIA, regular=True, padrao=padrao) == [[0]]
        assert _aliquotas(0, emissao=PRIMEIRO_DIA, alczfm=True, padrao=padrao) == []
        assert _aliquotas(104_000, emissao=PRIMEIRO_DIA, alczfm=True, padrao=padrao) == [[0]]
    na_zfm = {"cmun_fg": MANAUS, "cmun_emit": MANAUS}
    assert _aliquotas(0, emissao=VESPERA, **na_zfm) == []
    assert _aliquotas(0, emissao=PRIMEIRO_DIA, **na_zfm) == [[104_000]]


def test_2026_nao_muda_em_producao_e_aceita_a_de_2027_em_homologacao() -> None:
    assert _aliquotas(9_000, emissao=VESPERA) == []
    assert _aliquotas(104_000, emissao=VESPERA) == [[9_000]]
    for aceita in (9_000, 104_000):
        assert _aliquotas(aceita, emissao=VESPERA, homologacao=True) == []
    assert _aliquotas(105_000, emissao=VESPERA, homologacao=True) == [[9_000, 104_000]]
    assert _aliquotas(9_000, emissao=PRIMEIRO_DIA, homologacao=True) == [[104_000]]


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
    assert _aliquotas(aceita, emissao=PRIMEIRO_DIA, compra_gov=compra) == []
    outra = 104_000 if ente == "1" else 105_000
    assert _aliquotas(outra, emissao=PRIMEIRO_DIA, compra_gov=compra) == [[aceita]]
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
