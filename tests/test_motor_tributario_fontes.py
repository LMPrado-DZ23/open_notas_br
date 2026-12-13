"""As fontes do cálculo por regime existem, são os bytes do manifesto e dizem o que a memória cita.

`app/tributario/regimes.py` devolve, em cada linha da memória, o arquivo e o SHA-256 da fonte. Este teste não
confia na citação: lê os bytes versionados em `sources/`, confere o hash com `sources/manifest.yaml` e com a
constante do módulo, e procura no texto oficial o trecho que sustenta cada regra (alíquota padrão, base,
exclusão, partilha). Se a fonte mudar ou o trecho sumir, o motor deixa de ter fundamento e o teste falha.
"""

from __future__ import annotations

import hashlib
import html
import re
from functools import cache
from pathlib import Path

import pytest
import yaml
from app.tributario import regimes
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parent.parent

#: Fontes baixadas para o E11 (bytes como publicados; `.gitattributes` marca `-text`).
BAIXADAS = (
    regimes.LC87,
    regimes.EC87,
    regimes.CV236,
    regimes.LEI9715,
    regimes.LEI9718,
    regimes.LEI10637,
    regimes.LEI10833,
    regimes.RIPI,
)
#: Fontes que já estavam no repositório: binárias ou `-text` conferem por bytes; as outras (normalizadas
#: pelo git no checkout) conferem só o hash declarado no manifesto e o conteúdo.
JA_VERSIONADAS_BINARIAS = (regimes.MOC_ANEXO_I, regimes.NT_2015_002, regimes.LC123)
JA_VERSIONADAS_TEXTO = (regimes.CV142, regimes.LC116)


@cache
def _manifesto() -> dict[str, str]:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    return {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f and "sha256" in f}


@cache
def _texto(arquivo: str) -> str:
    bruto = (RAIZ / arquivo).read_bytes()
    try:
        texto = bruto.decode("utf-8")
    except UnicodeDecodeError:
        texto = bruto.decode("cp1252", errors="replace")
    texto = html.unescape(re.sub(r"<[^>]+>", " ", texto))
    return " ".join(texto.split())


@pytest.mark.parametrize("fonte", BAIXADAS + JA_VERSIONADAS_BINARIAS, ids=lambda f: f.arquivo)
def test_bytes_sao_os_do_manifesto_e_da_constante(fonte: regimes.Fonte) -> None:
    calculado = hashlib.sha256((RAIZ / fonte.arquivo).read_bytes()).hexdigest()
    assert calculado == fonte.sha256 == _manifesto()[fonte.arquivo]


@pytest.mark.parametrize("fonte", JA_VERSIONADAS_TEXTO, ids=lambda f: f.arquivo)
def test_fonte_normalizada_declara_o_hash_do_manifesto(fonte: regimes.Fonte) -> None:
    assert (RAIZ / fonte.arquivo).is_file()
    assert fonte.sha256 == _manifesto()[fonte.arquivo]


@pytest.mark.parametrize(
    ("fonte", "trecho"),
    [
        # ICMS: base, imposto por dentro, desconto sob condição, IPI fora entre contribuintes.
        (
            regimes.LC87,
            "o montante do próprio imposto, constituindo o respectivo destaque mera indicação",
        ),
        (regimes.LC87, "descontos concedidos sob condição"),
        (
            regimes.LC87,
            "Não integra a base de cálculo do imposto o montante do Imposto sobre Produtos "
            "Industrializados, quando a operação, realizada entre contribuintes e relativa a produto "
            "destinado à industrialização ou à comercialização",
        ),
        # ST: base e diferença.
        (regimes.LC87, "a margem de valor agregado, inclusive lucro, relativa às operações"),
        (
            regimes.LC87,
            "e o valor do imposto devido pela operação ou prestação própria do substituto",
        ),
        (
            regimes.CV142,
            "preço praticado pelo remetente acrescido dos valores correspondentes a frete, seguro, "
            "impostos, contribuições e outros encargos",
        ),
        # DIFAL: diferença, base do destino pela alíquota interna (base dupla), base única do convênio.
        (
            regimes.LC87,
            "o imposto a pagar ao Estado de destino será o valor correspondente à diferença entre a "
            "alíquota interna do Estado de destino e a interestadual",
        ),
        (
            regimes.LC87,
            "a alíquota prevista para a operação ou prestação interna, para estabelecer a base de cálculo "
            "da operação ou prestação no Estado de destino",
        ),
        (regimes.CV236, "é única e corresponde ao valor da operação ou o preço do serviço"),
        (
            regimes.CV236,
            "utilizar a alíquota interna prevista na unidade federada de destino para calcular o ICMS "
            "total devido na operação",
        ),
        (
            regimes.CV236,
            "destinado ao financiamento dos fundos estaduais e distrital de combate à pobreza",
        ),
        (regimes.CV236, "nos termos do Convênio ICMS nº 153, de 11 de dezembro de 2015"),
        (regimes.EC87, "a partir do ano de 2019: 100% (cem por cento) para o Estado de destino"),
        # PIS/COFINS: alíquotas padrão e regime.
        (regimes.LEI9715, "zero vírgula sessenta e cinco por cento sobre o faturamento"),
        (regimes.LEI9718, "Fica elevada para três por cento a alíquota da COFINS"),
        (regimes.LEI9718, "as vendas canceladas e os descontos incondicionais concedidos"),
        (
            regimes.LEI10637,
            "a alíquota de 1,65% (um inteiro e sessenta e cinco centésimos por cento)",
        ),
        (regimes.LEI10637, "relativas ao valor do ICMS que tenha incidido sobre a operação"),
        (
            regimes.LEI10637,
            "as pessoas jurídicas tributadas pelo imposto de renda com base no lucro presumido ou arbitrado",
        ),
        (regimes.LEI10833, "a alíquota de 7,6% (sete inteiros e seis décimos por cento)"),
        (regimes.LEI10833, "relativas ao valor do ICMS que tenha incidido sobre a operação"),
        (
            regimes.LEI10833,
            "as pessoas jurídicas tributadas pelo imposto de renda com base no lucro presumido ou arbitrado",
        ),
        # IPI: valor tributável e o texto do §3º que deixa o desconto pendente.
        (
            regimes.RIPI,
            "compreende o preço do produto, acrescido do valor do frete e das demais despesas acessórias",
        ),
        (
            regimes.RIPI,
            "Não podem ser deduzidos do valor da operação os descontos, diferenças ou abatimentos",
        ),
        # ISS: base e teto.
        (regimes.LC116, "A base de cálculo do imposto é o preço do serviço"),
        (regimes.LC116, "5% (cinco por cento)"),
    ],
)
def test_texto_oficial_sustenta_a_regra(fonte: regimes.Fonte, trecho: str) -> None:
    assert trecho in _texto(fonte.arquivo)


def test_enquadramento_999_e_tributacao_normal_na_nt_2015_002() -> None:
    paginas = PdfReader(RAIZ / regimes.NT_2015_002.arquivo).pages
    texto = " ".join(" ".join((p.extract_text() or "").split()) for p in paginas[40:50])
    assert "999 Outros Tributação normal IPI; Outros;" in texto
    assert regimes.ENQUADRAMENTO_IPI_PADRAO == "999"


def test_aliquotas_interestaduais_sao_a_enumeracao_do_xsd() -> None:
    xsd = (RAIZ / "src/notasbr/schemas/nfe-4.00/leiauteNFe_v4.00.xsd").read_text(encoding="utf-8")
    bloco = xsd[xsd.index('name="pICMSInter"') :][:900]
    enumeradas = set(re.findall(r'<xs:enumeration value="([\d.]+)"/>', bloco))
    assert {str(int(a)) + ".00" for a in regimes.ALIQUOTAS_INTERESTADUAIS} == enumeradas


def test_toda_fonte_citada_pela_memoria_tem_arquivo() -> None:
    for fonte in BAIXADAS + JA_VERSIONADAS_BINARIAS + JA_VERSIONADAS_TEXTO:
        assert (RAIZ / fonte.arquivo).is_file(), fonte.arquivo
