"""As fontes do cálculo por regime existem, são os bytes do manifesto e dizem o que a memória cita.

`app/tributario/regimes.py` devolve, em cada linha da memória, o arquivo e o SHA-256 da fonte. Este teste não
confia na citação: lê os bytes versionados em `sources/`, confere o hash com `sources/manifest.yaml` e com a
constante do módulo, e procura no texto oficial o trecho que sustenta cada regra (alíquota padrão, base,
exclusão, partilha). Se a fonte mudar ou o trecho sumir, o motor deixa de ter fundamento e o teste falha.
"""

from __future__ import annotations

import hashlib
import html
import json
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
    # Lote 2 (Simples e MEI fora do DAS, FECOP).
    regimes.CGSN140,
    regimes.EC31,
    regimes.CE_LCP76,
    regimes.CE_LCP148,
    # Lote 3 (Convênio 153/2015 no DIFAL, IS e Simples na NT 2026.005).
    regimes.CV153,
    regimes.LEI15588,
    regimes.TABELA_CBS,
    regimes.NT_2026_005,
)
#: Fontes que já estavam no repositório: binárias ou `-text` conferem por bytes; as outras (normalizadas
#: pelo git no checkout) conferem só o hash declarado no manifesto e o conteúdo.
JA_VERSIONADAS_BINARIAS = (
    regimes.MOC_ANEXO_I,
    regimes.NT_2015_002,
    regimes.LC123,
    regimes.NT_2016_002,
    regimes.NT_2025_002,
    regimes.TABELA_CCLASSTRIB,
)
JA_VERSIONADAS_TEXTO = (regimes.CV142, regimes.LC116, regimes.LC214)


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


@cache
def _resolucao_cgsn_140() -> str:
    """Texto da Resolução CGSN 140/2018: os segmentos do JSON oficial do Sistema Normas, sem as tags."""
    dados = json.loads((RAIZ / regimes.CGSN140.arquivo).read_text(encoding="utf-8"))
    segmentos = (s.get("textoIntegra") or "" for s in dados["outrosSegmentos"])
    return " ".join(
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", segmento)).split()) for segmento in segmentos
    )


@pytest.mark.parametrize(
    "trecho",
    [
        # Fora do DAS: ST do substituto e DIFAL da aquisição (art. 5º, XII, a e h).
        "XII - ICMS devido: a) nas operações sujeitas ao regime de substituição tributária",
        "h) nas aquisições realizadas em outros Estados ou no Distrito Federal de bens ou mercadorias não "
        "sujeitas ao regime de antecipação do recolhimento do imposto, relativo à diferença entre a alíquota "
        "interna e a interestadual",
        # Art. 28: fórmula do substituto optante.
        "II - o valor resultante da aplicação da alíquota interna ou interestadual sobre o valor da operação ou "
        "prestação própria do substituto tributário",
        "imposto devido = [base de cálculo \u00d7 (1,00 + MVA) \u00d7 alíquota interna] - dedução",
        "I - “base de cálculo” é o valor da operação própria realizada pela ME ou EPP substituta tributária",
        # MEI: sem substituição e sujeito ao art. 5º.
        "V - atribuições da qualidade de substituto tributário",
        "§ 2º O MEI terá isenção dos tributos referidos nos incisos I a V do art. 4º, observadas as disposições "
        "do art. 5º",
    ],
)
def test_resolucao_cgsn_140_sustenta_o_simples_e_o_mei(trecho: str) -> None:
    assert trecho in _resolucao_cgsn_140()


def test_simples_credito_do_adquirente_na_lc_123() -> None:
    texto = _texto(regimes.LC123.arquivo)
    assert (
        "terão direito a crédito correspondente ao ICMS incidente sobre as suas aquisições" in texto
    )
    assert "deverá ser informada no documento fiscal e corresponderá ao percentual de ICMS" in texto


@pytest.mark.parametrize(
    "trecho",
    [
        # Base (art. 12): descontos incondicionais e tributos da transição fora.
        "III - os descontos incondicionais",
        "e da Contribuição para os Programas de Integração Social e de Formação do Patrimônio do Servidor "
        "Público (Contribuição para o PIS/Pasep) a que se refere o art. 239 da Constituição Federal , de 1º de "
        "janeiro de 2026 a 31 de dezembro de 2032",
        # Alíquotas.
        "o IBS será cobrado mediante aplicação da alíquota estadual de 0,1% (um décimo por cento)",
        "o IBS será cobrado à alíquota estadual de 0,05% (cinco centésimos por cento) e à alíquota municipal de "
        "0,05%",
        "a CBS será cobrada mediante aplicação da alíquota de 0,9% (nove décimos por cento)",
        "reduzida em 0,1 (um décimo) ponto percentual",
        # Simples e MEI.
        "c) não serão aplicadas em relação às operações dos contribuintes optantes pelo Simples Nacional",
        "Os optantes pelo Simples Nacional poderão exercer a opção de apurar e recolher o IBS e a CBS pelo "
        "regime regular",
        "d) IBS e CBS nos valores discriminados no Anexo VII desta Lei Complementar",
        # IS.
        "as alíquotas do Imposto Seletivo aplicáveis nas operações com os bens e os serviços referidos no "
        "Anexo XVII são aquelas previstas em lei ordinária",
    ],
)
def test_lc_214_sustenta_ibs_cbs_e_is(trecho: str) -> None:
    assert trecho in _texto(regimes.LC214.arquivo)


@pytest.mark.parametrize(
    ("fonte", "trecho"),
    [
        # Convênio ICMS 153/2015: benefício do destino entra no DIFAL; a redução da origem não o diminui.
        (
            regimes.CV153,
            "será considerado o benefício fiscal de redução da base de cálculo de ICMS ou de isenção de ICMS "
            "concedido na operação ou prestação interna, sem prejuízo da aplicação da alíquota interna",
        ),
        (
            regimes.CV153,
            "ainda que a unidade federada de origem tenha concedido redução da base de cálculo do imposto ou "
            "isenção na operação interestadual",
        ),
        # Lei 15.588/2026: alíquotas iniciais vezes fator de conversão, efeitos a partir de 2/2/2027.
        (regimes.LEI15588, "pelos fatores de conversão constantes dos Anexos IV e V a esta Lei"),
        (
            regimes.LEI15588,
            "III - a partir de 2 de fevereiro de 2027, quanto ao disposto no Capítulo IV",
        ),
        (regimes.LEI15588, "3. para os bens minerais extraídos; e"),
    ],
)
def test_texto_oficial_do_lote_3_sustenta_a_regra(fonte: regimes.Fonte, trecho: str) -> None:
    assert trecho in _texto(fonte.arquivo)


def test_nt_2026_005_cria_o_gtribsn_e_nao_publica_o_algoritmo() -> None:
    paginas = PdfReader(RAIZ / regimes.NT_2026_005.arquivo).pages
    texto = " ".join(" ".join((p.extract_text() or "").split()) for p in paginas)
    assert (
        "UB115a gTribSN Grupo de informações da composição do valor do IBS e da CBS para o Simples"
        in texto
    )
    assert (
        "vRBSNitem E P23 N 1-1 13v2 Valor da receita bruta do Simples Nacional atribuída ao item"
        in texto
    )
    assert (
        "O CGIBS e RFB usarão os mesmos algoritmos para cálculo dos tributos e conformidade"
        in texto
    )


def test_nt_2025_002_marca_o_grupo_is_como_implementacao_futura() -> None:
    paginas = PdfReader(RAIZ / regimes.NT_2025_002.arquivo).pages
    texto = " ".join(" ".join((p.extract_text() or "").split()) for p in paginas[38:40])
    assert (
        "UB01-10 55/65 Não é permitido uso do Imposto Seletivo (grupo: imposto/IS) para este cClassTribIS. "
        "Nota: Implementação Futura." in texto
    )
