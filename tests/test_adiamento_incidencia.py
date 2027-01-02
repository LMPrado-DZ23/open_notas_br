"""Adiamento da incidência da CBS, do IBS e do IS para 01/03/2027 (comunicado conjunto RFB/CGIBS de 23/12/2026).

Cada ponto que lê `app.tributario.incidencia` é provado dos dois lados da fronteira: 28/02/2027 (ou competência 02/2027)
no regime de 2026 e 01/03/2027 (ou competência 03/2027) no regime novo. `PONTOS` reúne todos e prova também que mudar só
a data move todos juntos. As regras que vieram de nota técnica não leem a data: seguem o texto publicado.
"""

from __future__ import annotations

import ast
import hashlib
import html
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from app.api.v1 import tax as rota_tax
from app.assessment import service
from app.db.models.enums import AmbienteFiscal, StatusApuracao
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import ConferenciaNaoSuportada
from app.rtc import regras as regras_nt
from app.tax.rtc import TABELA_ALIQUOTAS, BaseCalculoNfse, calcular_ibscbs
from app.tributario import incidencia, regimes
from app.tributario.reforma import AliquotaNaoFixadaEmLei, aliquota_cbs
from app.tributario.regimes import Memoria, Operacao, ParamIbsCbs, Regime, TributoRegime
from app.tributario.simples import SimplesInvalido
from app.tributario.simples_apuracao import ResultadoApuracao, apurar
from app.tributario.simples_previa import PreviaSimples, calcular_previa, tabela_vigente
from app.tributario.simples_receita import RegimeReceita
from app.tributario.simples_regras import janela_da_receita, somar_meses
from pypdf import PdfReader

from tests.apoio_relogio import acertar_relogio
from tests.simples_comum import apuracao, d, estabelecimento, parcela, serie
from tests.test_apuracao import adapter_mock, cabecalho, preparar, tenant  # noqa: F401
from tests.test_assessment_service import SessaoFila, _fatura
from tests.test_integra_contador_conferencia_simples import _declaracao

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources/oficiais/adiamento-rtc-2026-12-24"
ORIGEM_DA_CBS = (
    "CBS de 10,4% em 2027: Tabela de Alíquotas da CBS (IT 2026.002 v2.00), que aplica a Resolução do Senado Federal "
    "61/2026 (10,5%) menos 0,1 ponto percentual (LC 214/2025, art. 347), sem redução nem redutor"
)
TODOS = frozenset({"ICMS", "FCP", "DIFAL", "PIS", "COFINS", "ISS"})
VESPERA, PRIMEIRO_DIA = date(2027, 2, 28), date(2027, 3, 1)


# ------------------------------------------------------------------------------------------ a fonte


def _comunicado() -> str:
    bruto = (RAIZ / incidencia.ARQUIVO).read_text(encoding="utf-8")
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", bruto)).split())


@pytest.mark.parametrize(
    "trecho",
    [
        "O início definitivo e improrrogável da incidência e cobrança da CBS, do IBS e do Imposto Seletivo, novos tributos "
        "criados na Reforma Tributária do Consumo, será em 1º de março de 2027",
        "Até 28/02/2027 continua a incidência e cobrança de PIS/Cofins, IPI e IOF-Seguros sujeitos a exatamente o mesmo "
        "regime jurídico e às mesmas obrigações tributárias vigentes atualmente",
        "continuará como teste até 28/02/2027, sem incidência ou recolhimento dos tributos até essa data",
        "com indicação das alíquotas reais da CBS (10,4%) e do IBS (0,1%)",
        "não há obrigatoriedade de destacar CBS e IBS em seus documentos fiscais até 28/02/2027",
        "a obrigatoriedade de destaque do imposto seletivo se inicia apenas em 01/03/2027",
        "Os ajustes necessários aos atos normativos e técnicos já publicados serão realizados nos próximos dias",
    ],
)
def test_comunicado_sustenta_cada_regra(trecho: str) -> None:
    assert trecho in _comunicado()


def test_a_data_do_motor_e_a_do_comunicado() -> None:
    """Voltar a constante para 01/01/2027, ou trocá-la sem trocar a fonte, reprova aqui."""
    achado = re.search(
        r"incidência e cobrança da CBS.{0,140}?será em 1º de (\w+) de (\d{4})", _comunicado()
    )
    assert achado is not None
    meses = {"janeiro": 1, "fevereiro": 2, "março": 3}
    assert date(int(achado[2]), meses[achado[1]], 1) == incidencia.INICIO_DA_INCIDENCIA


def test_ato_conjunto_27_dispensa_o_simples_ate_marco() -> None:
    paginas = PdfReader(RAIZ / regimes.ATO_CONJUNTO_27.arquivo).pages
    texto = " ".join(" ".join(p.extract_text() for p in paginas).split())
    assert "não optantes pelo regime regular da CBS e do IBS" in texto
    assert "iniciar-se-á em 1º de março de 2027" in texto


def test_bytes_das_fontes_conferem_com_o_manifesto() -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f}
    arquivos = sorted(PASTA.iterdir())
    assert len(arquivos) == 6  # comunicado, cronograma e os Atos Conjuntos 4, 5, 7 e 27
    for arquivo in arquivos:
        rotulo = arquivo.relative_to(RAIZ).as_posix()
        assert manifesto[rotulo] == hashlib.sha256(arquivo.read_bytes()).hexdigest()
    assert manifesto[incidencia.ARQUIVO] == incidencia.SHA256
    assert manifesto[regimes.ATO_CONJUNTO_27.arquivo] == regimes.ATO_CONJUNTO_27.sha256


@pytest.mark.parametrize(
    ("quando", "ha", "transicao"),
    [
        (date(2026, 12, 31), False, False),
        (date(2027, 1, 1), False, True),
        (VESPERA, False, True),
        (PRIMEIRO_DIA, True, False),
    ],
)
def test_fronteira_da_incidencia(quando: date, ha: bool, transicao: bool) -> None:
    assert (incidencia.ha_incidencia(quando), incidencia.em_transicao(quando)) == (ha, transicao)


# ------------------------------------------------------------------- os pontos, dos dois lados e com a data trocada


def _regime(
    quando: date, *tributos: str, regime: Regime = Regime.LUCRO_REAL, **ibs_cbs: Any
) -> dict[str, Memoria]:
    param = ParamIbsCbs(data_fato_gerador=quando, nao_incidentes=TODOS, **ibs_cbs)
    pedidos = [TributoRegime(t) for t in tributos]
    resultado = regimes.calcular(
        regime, pedidos, Operacao(valor_produto=d("1000.00")), ibs_cbs=param
    )
    return {linha.tributo: linha for linha in resultado.linhas}


def _previa(quando: date, anexo: str = "I", **extras: Any) -> PreviaSimples:
    return calcular_previa(
        anexo=anexo, competencia=f"{quando:%Y-%m}", rbt12="300000", receita_mes="100000", **extras
    )


def _das(quando: date, *parcelas: Any, **extras: Any) -> ResultadoApuracao:
    primeiro = quando.replace(day=1)
    historico = serie(f"{somar_meses(primeiro, -1):%Y-%m}", [25_000] * 24, folhas=[7_000] * 24)
    return apurar(apuracao(f"{quando:%Y-%m}", historico, estabelecimento(*parcelas), **extras))


def _aceita(chamada: Callable[[], object], codigo: str) -> bool:
    try:
        chamada()
    except SimplesInvalido as exc:
        assert getattr(exc, "codigo") == codigo  # noqa: B009
        return False
    return True


def _partilha(previa: PreviaSimples) -> set[str]:
    return {parte.tributo for parte in previa.partilha}


def _monofasica_tira_cbs_e_ibs(quando: date) -> bool:
    """A receita monofásica tira PIS e Cofins no regime de 2026 e CBS e IBS no novo; nunca sobra um deles no DAS."""
    assert _partilha(_previa(quando, monofasico=True)) == {"IRPJ", "CSLL", "CPP", "ICMS"}
    return _partilha(_previa(quando)) - {"IRPJ", "CSLL", "CPP", "ICMS"} == {"CBS", "IBS"}


def _trechos_do_excesso(quando: date) -> int:
    """R$ 50.000,00 acima do sublimite no mês: um trecho à parte no regime de 2026, tudo junto no novo."""
    previa = calcular_previa(
        anexo="I",
        competencia=f"{quando:%Y-%m}",
        rbt12="300000",
        receita_mes="3650000",
        receita_acumulada_ano="3650000",
        sublimite_estadual="3600000",
    )
    return max(1, sum(re.match(r"3\.\d+\. receita ", passo) is not None for passo in previa.passos))


def _no_pgdasd(quando: date) -> bool:
    """De 03/2027 em diante o PGDAS-D declara CBS e IBS, que a API não codifica: a conferência recusa."""
    try:
        conferencia_simples.valores_devidos(
            pa=int(f"{quando:%Y%m}"),
            declaracao=_declaracao((4, "1000.00")),
            rbt12=d("120000.00"),
            anexos={4: "II"},
            sublimite_excedido=False,
        )
    except ConferenciaNaoSuportada as exc:
        assert exc.motivo == "TRIBUTO_SEM_CODIGO_NO_PGDASD"
        return True
    return False


#: Ponto -> o regime novo vale na data? Todos têm de responder o mesmo que `ha_incidencia`.
PONTOS: dict[str, Callable[[date], bool]] = {
    "regime: destaque deixa de ser teste": lambda q: (
        q >= incidencia.INICIO_PREVISTO_NA_LEI
        and "destaque de teste" not in _regime(q, "IBS", "CBS")["CBS"].fundamento
    ),
    "regime: Simples sem opção recolhe no DAS": lambda q: (
        _regime(q, "IBS", "CBS", regime=Regime.SIMPLES_NACIONAL, simples_regime_regular=False)[
            "CBS"
        ].motivo
        == "IBS_CBS_SN_NO_DAS"
    ),
    "regime: MEI recolhe valor fixo": lambda q: (
        "valor fixo mensal" in _regime(q, "IBS", "CBS", regime=Regime.MEI)["IBS"].fundamento
    ),
    "regime: Imposto Seletivo": lambda q: _regime(q, "IS")["IS"].pendente,
    "Simples: tabela e partilha": lambda q: "CBS" in tabela_vigente(q).partilhas["I"].colunas,
    "Simples: prévia monofásica tira CBS e IBS": _monofasica_tira_cbs_e_ibs,
    "Simples: prévia tributa o excesso junto": lambda q: _trechos_do_excesso(q) == 1,
    "Simples: janela da RBT12": lambda q: (
        janela_da_receita(q, date(2010, 1, 1))[-1] == somar_meses(q, -2)
    ),
    "Simples: partilha da apuração": lambda q: (
        "CBS" in {t.tributo for t in _das(q, parcela("revenda", 1_000)).total_por_tributo}
    ),
    "Simples: indústria no Anexo I": lambda q: (
        _das(q, parcela("industria", 1_000)).parcelas[0].anexo == "I"
    ),
    "Simples: IBS e CBS no regime regular": lambda q: _aceita(
        lambda: _das(q, parcela("revenda", 1), ibs_cbs_regime_regular=True),
        "SIMPLES_CAMPO_DE_2027",
    ),
    "Simples: atividade só com IBS e CBS": lambda q: _aceita(
        lambda: _das(q, parcela("bens_sem_icms", 1)), "SIMPLES_CAMPO_DE_2027"
    ),
    "Simples: vigência da tabela na apuração": lambda q: (
        _das(q, parcela("revenda", 1)).vigencia_inicio == incidencia.INICIO_DA_INCIDENCIA
    ),
    "Integra Contador: conferência do PGDAS-D": _no_pgdasd,
}


@pytest.mark.parametrize("ponto", PONTOS)
@pytest.mark.parametrize(
    "quando",
    [date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1), PRIMEIRO_DIA, date(2027, 4, 1)],
    ids=str,
)
def test_ponto_dos_dois_lados_da_fronteira(ponto: str, quando: date) -> None:
    assert PONTOS[ponto](quando) is (quando >= PRIMEIRO_DIA)


@pytest.mark.parametrize("ponto", PONTOS)
@pytest.mark.parametrize("nova", [date(2027, 1, 1), date(2027, 6, 1), date(2027, 12, 1)], ids=str)
def test_trocar_so_a_data_move_todos_os_pontos(monkeypatch, ponto: str, nova: date) -> None:
    """Se o governo mudar a data de novo, a mudança é a constante (e a fonte)."""
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", nova)
    assert PONTOS[ponto](nova) is True
    assert PONTOS[ponto](somar_meses(nova, -1)) is False


def test_nenhuma_outra_constante_guarda_a_data() -> None:
    """No cálculo, `date(2027, 1, 1)` e `date(2027, 3, 1)` só existem no módulo da incidência e no fim do caixa."""
    achadas: dict[str, list[str]] = {}
    for pasta in ("tributario", "tax", "assessment", "integra_contador"):
        for arquivo in sorted((RAIZ / "app" / pasta).rglob("*.py")):
            for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if (
                    isinstance(no, ast.Call)
                    and isinstance(no.func, ast.Name)
                    and no.func.id == "date"
                    and [getattr(a, "value", None) for a in no.args] in ([2027, 1, 1], [2027, 3, 1])
                ):
                    achadas.setdefault(arquivo.name, []).append(ast.unparse(no))
                if isinstance(no, ast.ImportFrom) and no.module == "app.tributario.incidencia":
                    raise AssertionError(f"{arquivo.name}: importe o módulo, não a constante")
    assert achadas == {
        "incidencia.py": ["date(2027, 3, 1)", "date(2027, 1, 1)"],
        "simples_apuracao.py": ["date(2027, 1, 1)"],
    }


def test_o_contrato_publicado_cita_a_data_do_motor() -> None:
    """Textos do OpenAPI trazem a data por extenso: se a constante mudar, este teste cobra os textos."""
    texto = (RAIZ / "openapi.json").read_text(encoding="utf-8")
    inicio = incidencia.INICIO_DA_INCIDENCIA
    citadas = set(re.findall(r"de (\d\d/2027) em diante", texto))
    assert citadas == {f"{inicio:%m/%Y}"}
    assert set(re.findall(r"a partir de (\d\d/03/2027)", texto)) == {f"{inicio:%d/%m/%Y}"}


# --------------------------------------------------------------------------------------- por operação


@pytest.mark.parametrize("quando", [date(2027, 1, 1), VESPERA, PRIMEIRO_DIA, date(2027, 12, 31)])
def test_2027_com_as_aliquotas_publicadas(quando: date) -> None:
    """1.000,00: IBS 0,05% + 0,05% = 1,00 e CBS 10,4% = 104,00, sem alíquota informada."""
    linhas = _regime(quando, "IBS", "CBS")
    assert (linhas["IBS"].valor, linhas["CBS"].valor) == (d("1.00"), d("104.00"))
    assert linhas["CBS"].aliquota == d("10.4")
    assert regimes.TABELA_CBS in linhas["CBS"].fontes
    teste = quando < PRIMEIRO_DIA
    # O comunicado sustenta o destaque de teste, não o número.
    assert (regimes.COMUNICADO in linhas["CBS"].fontes) is teste
    for linha in linhas.values():
        assert any("nada se recolhe antes" in passo for passo in linha.passos) is teste
        assert ("destaque de teste" in linha.fundamento) is teste


@pytest.mark.parametrize("quando", [VESPERA, PRIMEIRO_DIA])
def test_calculo_por_item_avisa_a_origem_da_cbs(quando: date) -> None:
    def avisos(**ibs_cbs: Any) -> tuple[str, ...]:
        param = ParamIbsCbs(data_fato_gerador=quando, nao_incidentes=TODOS, **ibs_cbs)
        pedidos = [TributoRegime.IBS, TributoRegime.CBS]
        operacao = Operacao(valor_produto=d("100.00"))
        return regimes.calcular(Regime.LUCRO_REAL, pedidos, operacao, ibs_cbs=param).avisos

    assert avisos() == (ORIGEM_DA_CBS,)
    assert avisos(aliquota_cbs=d("8.8")) == ()


def test_sem_cbs_calculada_nao_ha_aviso_da_origem() -> None:
    operacao = Operacao(valor_produto=d("100.00"))
    for tributos, param in (
        ([TributoRegime.PIS], None),
        ([TributoRegime.IBS, TributoRegime.CBS], ParamIbsCbs()),
        ([TributoRegime.IBS, TributoRegime.CBS], ParamIbsCbs(data_fato_gerador=VESPERA)),
        (
            [TributoRegime.IBS, TributoRegime.CBS],
            ParamIbsCbs(data_fato_gerador=date(2026, 5, 1), nao_incidentes=TODOS),
        ),
    ):
        resultado = regimes.calcular(Regime.LUCRO_REAL, tributos, operacao, ibs_cbs=param)
        assert resultado.avisos == ()


def test_2026_nao_muda() -> None:
    linhas = _regime(date(2026, 12, 31), "IBS", "CBS")
    assert (linhas["IBS"].valor, linhas["CBS"].valor) == (d("1.00"), d("9.00"))
    assert regimes.COMUNICADO not in linhas["CBS"].fontes
    assert "teste" not in linhas["CBS"].fundamento


def test_aliquota_informada_prevalece_e_2028_continua_pendente() -> None:
    informada = _regime(VESPERA, "IBS", "CBS", aliquota_cbs=d("8.8"))["CBS"]
    assert informada.valor == d("88.00") and "informada pelo chamador" in informada.fundamento
    assert _regime(date(2028, 1, 1), "IBS", "CBS")["CBS"].pendente
    with pytest.raises(AliquotaNaoFixadaEmLei):
        aliquota_cbs(2027)  # a lei continua sem número: ele vem do comunicado


@pytest.mark.parametrize("quando", [date(2027, 1, 1), VESPERA])
def test_pis_cofins_e_ipi_continuam_na_transicao(quando: date) -> None:
    resultado = regimes.calcular(
        Regime.LUCRO_REAL,
        [TributoRegime(t) for t in ("PIS", "COFINS", "IPI", "IBS", "CBS")],
        Operacao(valor_produto=d("1000.00")),
        ipi=regimes.ParamIpi(aliquota=d("10")),
        pis_cofins=regimes.ParamPisCofins(excluir_icms=False),
        ibs_cbs=ParamIbsCbs(data_fato_gerador=quando, nao_incidentes=TODOS - {"PIS", "COFINS"}),
    )
    linhas = {linha.tributo: linha for linha in resultado.linhas}
    assert {t: linhas[t].valor for t in ("PIS", "COFINS", "IPI")} == {
        "PIS": d("16.50"),
        "COFINS": d("76.00"),
        "IPI": d("100.00"),
    }
    assert linhas["CBS"].base == d("907.50")  # 1.000,00 - 16,50 - 76,00


@pytest.mark.parametrize(
    ("quando", "opcao", "situacao", "motivo"),
    [
        (VESPERA, False, "nao_aplicavel", None),
        (VESPERA, True, "calculado", None),
        (VESPERA, None, "pendente", "IBS_CBS_SN_OPCAO_NAO_INFORMADA"),
        (PRIMEIRO_DIA, False, "pendente", "IBS_CBS_SN_NO_DAS"),
        (PRIMEIRO_DIA, True, "calculado", None),
        (PRIMEIRO_DIA, None, "pendente", "IBS_CBS_SN_OPCAO_NAO_INFORMADA"),
    ],
)
def test_optante_do_simples(
    quando: date, opcao: bool | None, situacao: str, motivo: str | None
) -> None:
    linhas = _regime(
        quando, "IBS", "CBS", regime=Regime.SIMPLES_NACIONAL, simples_regime_regular=opcao
    )
    for linha in linhas.values():
        assert (linha.situacao, linha.motivo) == (situacao, motivo)
        if situacao == "nao_aplicavel":
            assert "não é obrigado a destacá-los" in linha.fundamento
            assert linha.fontes == (regimes.COMUNICADO, regimes.ATO_CONJUNTO_27)
        if opcao is None:
            assert ("destaque de teste" in linha.fundamento) is (quando == VESPERA)


def test_imposto_seletivo_nao_entra_na_base_antes_da_incidencia() -> None:
    antes = _regime(VESPERA, "IS", "IBS", "CBS")
    assert (antes["IS"].situacao, antes["CBS"].valor) == ("nao_aplicavel", d("104.00"))
    assert "01/03/2027" in antes["IS"].fundamento
    depois = _regime(PRIMEIRO_DIA, "IS", "IBS", "CBS")
    assert depois["IS"].motivo == "IS_CALCULO_NAO_IMPLEMENTADO"
    assert depois["CBS"].motivo == "IBS_CBS_DEPENDE_DE_IS"


# ------------------------------------------------------------------------------------------- Simples


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_previa_da_transicao_e_a_de_2026(anexo: str) -> None:
    """300.000,00 de RBT12: mesmo valor e mesma partilha de 12/2026, com o aviso; 03/2027 troca PIS e Cofins."""
    dezembro = _previa(date(2026, 12, 1), anexo)
    for mes in (1, 2):
        previa = _previa(date(2027, mes, 1), anexo)
        assert (previa.valor_devido, previa.partilha) == (dezembro.valor_devido, dezembro.partilha)
        assert previa.versao_regra == dezembro.versao_regra == "LC123-LC155-2018"
        assert previa.vigencia_fim_exclusivo == PRIMEIRO_DIA
        [aviso] = previa.avisos
        assert "ajuste anunciado no item 5 não foi publicado" in aviso
        assert (
            "o regime de caixa segue encerrado em 12/2026 (Res. CGSN 140/2018, art. 144-C)" in aviso
        )
        assert (
            "o sublimite é o de 2027, R$ 3.600.000,00 em toda UF (Res. CGSN 140/2018, art. 9º, na "
            "redação da Res. CGSN 190/2026)"
        ) in aviso
        assert incidencia.ARQUIVO in {fonte.arquivo for fonte in previa.fontes}
    marco = _previa(PRIMEIRO_DIA, anexo)
    assert (dezembro.avisos, marco.avisos) == ((), ())
    assert _partilha(dezembro) - _partilha(marco) == {"PIS/Pasep", "Cofins"}
    assert _partilha(marco) - _partilha(dezembro) == {"CBS", "IBS"}
    assert (marco.vigencia_inicio, marco.versao_regra) == (
        PRIMEIRO_DIA,
        "CGSN196-ANEXOS-I-V-2027-2028",
    )


def test_apuracao_de_fevereiro_e_de_marco() -> None:
    """Mesma receita: 100.000 x 5,32%. O mês de início usa a própria receita em 02/2027 e a 1ª faixa em 03/2027."""
    fevereiro, marco = (_das(q, parcela("revenda", 100_000)) for q in (VESPERA, PRIMEIRO_DIA))
    assert fevereiro.valor_devido == marco.valor_devido == d("5320.00")
    tributos = {t.tributo: t.devido for t in fevereiro.total_por_tributo}
    assert tributos["Cofins"] == d("677.77") and tributos["PIS/Pasep"] == d("146.83")
    assert {t.tributo for t in marco.total_por_tributo} >= {"CBS", "IBS"}
    assert len(fevereiro.avisos) == 1 and marco.avisos == ()
    assert "cgsn-190" in " ".join(f.arquivo for f in fevereiro.fontes)

    def inicio(quando: date) -> ResultadoApuracao:
        local = estabelecimento(parcela("revenda", 50_000))
        return apurar(apuracao(f"{quando:%Y-%m}", (), local, inicio=quando))

    assert inicio(VESPERA).receitas[0].rbt12 == d("600000.00")  # 50.000 x 12
    assert inicio(PRIMEIRO_DIA).receitas[0].rbt12 is None


@pytest.mark.parametrize("quando", [date(2027, 1, 1), VESPERA, PRIMEIRO_DIA])
def test_caixa_segue_encerrado_ate_o_cgsn_ajustar(quando: date) -> None:
    """O art. 144-C já integrou em 12/2026 o que faltava receber: reabrir o caixa sem ato novo mudaria a base."""
    with pytest.raises(SimplesInvalido) as erro:
        _das(
            quando,
            parcela("revenda", 1),
            regime=RegimeReceita.CAIXA,
            recebida_interna=d("1.00"),
            recebida_externa=d("0.00"),
        )
    assert erro.value.codigo == "SIMPLES_CAIXA_EXTINTO"
    assert "o adiamento da CBS e do IBS não o reabre" in str(erro.value)


@pytest.mark.parametrize("quando", [date(2027, 1, 1), VESPERA, PRIMEIRO_DIA])
def test_sublimite_facultativo_acaba_no_ano_da_incidencia(quando: date) -> None:
    with pytest.raises(SimplesInvalido) as erro:
        _previa(quando, receita_acumulada_ano="100000", sublimite_estadual="1800000")
    assert erro.value.codigo == "SIMPLES_SUBLIMITE_INVALIDO"


# ---------------------------------------------------------------------------- simulação e apuração do tenant


def test_simulacao_acompanha_a_data(monkeypatch) -> None:
    """A referência de 2027 não muda com a data; a marca de teste, sim."""
    base = BaseCalculoNfse(valor_servico=d("1000.00"))
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 6, 1))
    assert any("01/06/2027" in a for a in calcular_ibscbs(base, ano_fato_gerador=2027).avisos)
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 1, 1))
    assert calcular_ibscbs(base, ano_fato_gerador=2027).avisos == [ORIGEM_DA_CBS]


async def test_simulacao_de_2027_usa_o_numero_publicado_e_avisa() -> None:
    linha = TABELA_ALIQUOTAS[2027]
    assert (linha.cbs, linha.ibs_uf, linha.ibs_mun) == (d("0.104"), d("0.0005"), d("0.0005"))
    saida = await rota_tax.simular(
        rota_tax.SimulacaoIn(valor_servico=d("1000.00"), ano_fato_gerador=2027)
    )
    assert (saida.valor_cbs, saida.valor_ibs, saida.valor_total) == ("104.00", "1.00", "105.00")
    assert saida.fonte_faltante is None
    assert {incidencia.ARQUIVO, regimes.TABELA_CBS.arquivo} <= {f.arquivo for f in saida.fontes}
    assert any("se o fato gerador for anterior a 01/03/2027" in aviso for aviso in saida.avisos)
    informada = await rota_tax.simular(
        rota_tax.SimulacaoIn(
            valor_servico=d("1000.00"),
            ano_fato_gerador=2027,
            aliquota_cbs=d("0.088"),
            aliquota_ibs=d("0.001"),
        )
    )
    assert not {incidencia.ARQUIVO, regimes.TABELA_CBS.arquivo} & {
        f.arquivo for f in informada.fontes
    }
    assert ORIGEM_DA_CBS in saida.avisos and ORIGEM_DA_CBS not in informada.avisos
    base = BaseCalculoNfse(valor_servico=d("1000.00"))
    assert calcular_ibscbs(base, ano_fato_gerador=2026).avisos == []


def _sessao(fatura: Any, informada: Any = None, iss: str | None = "0.05") -> SessaoFila:
    """Consultas da consolidação, na ordem: faturas, alíquota de ISS e a alíquota informada (só quando se pergunta)."""
    return SessaoFila(
        [fatura], [SimpleNamespace(aliquota_iss=iss)], [] if informada is None else [informada], []
    )


async def _consolidar(sessao: SessaoFila, competencia: str) -> Any:
    return await service.consolidar(
        sessao, uuid.uuid4(), competencia, ambiente=AmbienteFiscal.HOMOLOGACAO
    )


@pytest.mark.parametrize(
    ("competencia", "total", "origem", "avisos"),
    [
        ("2026-12", "9.50", "oficial", []),
        ("2027-01", "0.00", None, ["CBS e IBS de 2027-01 zerados"]),
        ("2027-02", "0.00", None, ["CBS e IBS de 2027-02 zerados"]),
        # 950,00 (1.000,00 - ISS 50,00): CBS 10,4% = 98,80 e IBS 0,1% = 0,95
        ("2027-03", "99.75", "padrao_do_comunicado", ["CBS de 10,4% em 2027"]),
    ],
)
async def test_apuracao_do_tenant_nao_cobra_cbs_e_ibs_antes_de_marco(
    competencia: str, total: str, origem: str | None, avisos: list[str]
) -> None:
    apurada = await _consolidar(_sessao(_fatura("1000.00")), competencia)
    assert apurada.status == StatusApuracao.FECHADA
    assert (apurada.total_iss, apurada.total_tributos) == (Decimal("50.00"), Decimal(total))
    fonte = apurada.payload["fonte_aliquota_ibscbs"]
    assert (fonte and fonte["origem"]) == origem
    assert len(apurada.payload["avisos"]) == len(avisos)
    for texto, comeco in zip(apurada.payload["avisos"], avisos, strict=True):
        assert texto.startswith(comeco)
    if origem is None:
        assert "PIS/Cofins, IPI e IOF-Seguros seguem devidos" in apurada.payload["avisos"][0]
    if origem == "padrao_do_comunicado":
        assert "PUT /v1/me/aliquotas-ibscbs/2027" in apurada.payload["avisos"][0]


REDUZIDA = {
    "aliquota_cbs": "0.0416",
    "aliquota_ibs": "0.0004",
    "fonte_ato": "alíquota do ano com redução de 60% (LC 214/2025)",
}


@pytest.mark.parametrize(
    ("dia", "total", "origem"),
    [
        # 950,00: CBS 4,16% = 39,52 e IBS 0,04% = 0,38
        (date(2027, 3, 10), "39.90", "informada_pelo_contribuinte"),
        (date(2027, 2, 10), "0.00", None),
    ],
)
async def test_a_aliquota_de_2027_do_tenant_prevalece_sobre_o_padrao(
    cliente,
    tenant,  # noqa: F811
    adapter_mock,  # noqa: F811
    dia: date,
    total: str,
    origem: str | None,
) -> None:
    """Caso da revisão: redução de 60% gravada pelo tenant. O PUT aceita, a apuração usa e diz de onde veio."""
    rota, competencia = "/v1/me/aliquotas-ibscbs/2027", f"{dia:%Y-%m}"
    await preparar(cliente, tenant)
    gravada = await cliente.put(rota, json=REDUZIDA, headers=cabecalho(tenant))
    assert gravada.status_code == 200, gravada.text
    assert gravada.json()["ignorada_pela_referencia_oficial"] is False
    with pytest.MonkeyPatch.context() as relogio:
        acertar_relogio(relogio, datetime(dia.year, dia.month, dia.day, 15, 0, tzinfo=UTC))
        emitida = await cliente.post(
            "/v1/emissoes",
            json={"idempotency_key": "reduzida-1", "valor": "1000.00", "descricao": "Serviço"},
            headers=cabecalho(tenant),
        )
    assert emitida.status_code == 201, emitida.text

    async def consolidar() -> dict[str, Any]:
        resposta = await cliente.post(
            "/v1/apuracoes", json={"competencia": competencia}, headers=cabecalho(tenant)
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    corpo = await consolidar()
    assert (corpo["status"], corpo["total_tributos"]) == ("closed", total)
    fonte = corpo["fonte_aliquota_ibscbs"]
    assert (fonte and fonte["origem"]) == origem
    # O aviso sai já no POST, igual ao do detalhe e ao da listagem.
    assert len(corpo["avisos"]) == (1 if origem is None else 0)
    detalhe = await cliente.get(f"/v1/apuracoes/{corpo['id']}", headers=cabecalho(tenant))
    assert detalhe.json()["avisos"] == corpo["avisos"] == detalhe.json()["payload"]["avisos"]
    [listada] = (await cliente.get("/v1/apuracoes", headers=cabecalho(tenant))).json()
    assert listada["avisos"] == corpo["avisos"]
    # Sem nada gravado, vale o padrão do comunicado, e a resposta diz isso.
    assert (await cliente.delete(rota, headers=cabecalho(tenant))).status_code == 204
    padrao = await consolidar()
    if origem is None:
        assert (padrao["total_tributos"], padrao["fonte_aliquota_ibscbs"]) == ("0.00", None)
        return
    assert padrao["total_tributos"] == "99.75"
    assert padrao["fonte_aliquota_ibscbs"]["origem"] == "padrao_do_comunicado"
    assert padrao["fonte_aliquota_ibscbs"]["fonte_ato"] is None
    assert padrao["avisos"][0].startswith(ORIGEM_DA_CBS)


@pytest.mark.parametrize("competencia", ["2027-01", "2027-02", "2027-03"])
@pytest.mark.parametrize(
    ("fatura", "iss", "codigo"),
    [
        (("100.00", "150.00"), "0.05", "CALCULO_TRIBUTARIO_INVALIDO"),
        (("100.00",), None, "ALIQUOTA_ISS_AUSENTE"),
    ],
    ids=["base-negativa", "sem-aliquota-de-iss"],
)
async def test_na_transicao_o_iss_indeterminado_continua_pendente(
    competencia: str, fatura: tuple[str, ...], iss: str | None, codigo: str
) -> None:
    """CBS e IBS zerados não fecham a apuração quando o ISS da fatura é indeterminado."""
    apurada = await _consolidar(_sessao(_fatura(*fatura), iss=iss), competencia)
    assert apurada.status == StatusApuracao.PENDENTE
    assert (apurada.total_iss, apurada.total_tributos) == (None, None)
    assert [p["codigo"] for p in apurada.payload["pendencias"]] == [codigo]


async def test_apuracao_do_tenant_acompanha_a_data(monkeypatch) -> None:
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 5, 1))
    for competencia, total in (("2027-04", "0.00"), ("2027-05", "99.75")):
        apurada = await _consolidar(_sessao(_fatura("1000.00")), competencia)
        assert apurada.total_tributos == Decimal(total)


@pytest.mark.parametrize(
    ("instante", "competencia", "total"),
    [
        (datetime(2027, 3, 1, 2, 59, tzinfo=UTC), "2027-02", "0.00"),  # 28/02 às 23h59 em Brasília
        (datetime(2027, 3, 1, 3, 0, tzinfo=UTC), "2027-03", "99.75"),  # 01/03 à 0h
    ],
)
async def test_virada_da_meia_noite_de_brasilia_pela_rota(
    cliente,
    tenant,  # noqa: F811
    adapter_mock,  # noqa: F811
    instante: datetime,
    competencia: str,
    total: str,
) -> None:
    await preparar(cliente, tenant)
    with pytest.MonkeyPatch.context() as relogio:
        acertar_relogio(relogio, instante)
        emitida = await cliente.post(
            "/v1/emissoes",
            json={"idempotency_key": "virada-0001", "valor": "1000.00", "descricao": "Serviço"},
            headers=cabecalho(tenant),
        )
    assert emitida.status_code == 201, emitida.text
    resposta = await cliente.post(
        "/v1/apuracoes", json={"competencia": competencia}, headers=cabecalho(tenant)
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["quantidade_documentos"], corpo["total_iss"]) == (1, "50.00")
    assert (corpo["status"], corpo["total_tributos"]) == ("closed", total)


# ------------------------------------------------------------------------ o que espera ato ainda não ajustado


def test_so_o_modulo_de_vigencias_da_nfe_le_a_data_do_adiamento() -> None:
    """A NT 2025.002-RTC v1.62 lê a data por `app.nfe.vigencias`; as etapas 2 e 3, a UB118a-30 e os eventos têm data própria.
    O cálculo dos tributos da venda e da devolução não aplica NT: pergunta à lei se o tributo é devido na data."""
    le_a_data = {
        arquivo.relative_to(RAIZ).as_posix()
        for pasta in ("contrato_v2", "nfe")
        for arquivo in (RAIZ / "app" / pasta).rglob("*.py")
        if re.search(r"tributario(\.| import )incidencia", arquivo.read_text(encoding="utf-8"))
    }
    assert le_a_data == {
        "app/nfe/vigencias.py",
        "app/contrato_v2/tributos_venda.py",
        "app/contrato_v2/tributos_devolucao.py",
    }


def test_a_data_de_marco_nao_esta_solta_nos_modelos() -> None:
    """As NTs 2027.001 (365 e 347) e a 2026.005 v1.02 mudam em 01/03/2027: a data é a de `incidencia`, e nenhum modelo a
    repete. A NFGás tem um início próprio no mesmo dia, o da NT 2026.004, p. 6."""
    dos_modelos = ("bpe", "cte", "cteos", "ctesimp", "dfe_servicos", "nf3e", "nfag", "nfcom", "rtc")
    for pasta in dos_modelos:
        for arquivo in (RAIZ / "app" / pasta).rglob("*.py"):
            texto = arquivo.read_text(encoding="utf-8")
            assert "date(2027, 3, 1)" not in texto and "date(2027, 2, 28)" not in texto, arquivo


@pytest.mark.parametrize("quando", [VESPERA, PRIMEIRO_DIA])
def test_cbs_de_2027_so_e_conferida_na_aliquota_padrao(quando: date) -> None:
    """O adiamento não muda a alíquota do documento: 10,4% antes e depois de 01/03/2027 (comunicado, item 3.1)."""
    rotulos = regras_nt.Rotulos(
        regra={},
        reducao_vedada_sem_aliquota=False,
        reducao_compra_gov_so_com_aliquota=False,
        compra_gov_uf=False,
    )
    aceitas = [
        regras_nt._aceitas_no_ano(
            "CBS",
            quando.year,
            homologacao=False,
            compra_gov=None,
            rotulos=rotulos,
            padrao=padrao,
        )
        for padrao in (True, False)
    ]
    assert aceitas == [frozenset({104_000}), None]
