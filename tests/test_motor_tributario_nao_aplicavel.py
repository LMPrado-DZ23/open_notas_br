"""MEI x {ICMS, ISS, IPI, PIS, COFINS}: não há cálculo por operação, e a lei diz por quê.

A matriz marca cinco células do MEI como `NOT_APPLICABLE`. A fonte é a LC 123/2006, art. 18-A, §3º, lida
aqui nos bytes versionados (`sources/oficiais/lc123/lcp123.htm`, sha256 do manifesto), não na citação:

| Tributo | Dispositivo | O que diz |
|---|---|---|
| ICMS | §3º, V, b | o MEI recolhe "valor fixo mensal": R$ 1,00 de ICMS, caso seja contribuinte |
| ISS | §3º, V, c | R$ 5,00 de ISS, caso seja contribuinte |
| IPI, PIS, COFINS | §3º, VI | "terá isenção dos tributos referidos nos incisos I a VI do caput" do art. 13 (II = IPI, IV = COFINS, V = PIS), "sem prejuízo do disposto nos §§ 1º a 3º do art. 13" |

O §1º do art. 13 continua valendo (importação, ICMS-ST, DIFAL): por isso DIFAL, FCP e FECOP do MEI **não** são
N/A (o DIFAL da entrada e o FCP do destino são calculados, `tests/test_motor_tributario_simples_mei.py`). O
ICMS-ST do MEI é N/A por outra norma, a Resolução CGSN 140/2018, art. 103, V (o MEI não é substituto), e IBS e
CBS do MEI são N/A pela LC 214/2025 (art. 348, III, c, em 2026; valor fixo do art. 18-A, §3º, V, d, da LC 123 de
2027 em diante): os três têm a própria evidência. A rota de cálculo por item recusa com erro estável o que o MEI
recolhe em valor fixo.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from functools import cache
from pathlib import Path

import pytest
from app.tributario import regimes
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
LC123 = RAIZ / regimes.LC123.arquivo
EVIDENCIA = "tests/test_motor_tributario_nao_aplicavel.py"


@cache
def _art_18a_par3() -> str:
    texto = LC123.read_bytes().decode("cp1252", errors="replace")
    inicio = texto.index('name="art18a"')
    trecho = html.unescape(re.sub(r"<[^>]+>", " ", texto[inicio : inicio + 60000]))
    trecho = " ".join(trecho.split())
    return trecho[trecho.index("Na vigência da opção pela sistemática") :][:4000]


def test_bytes_da_lc_123_sao_os_do_manifesto() -> None:
    assert hashlib.sha256(LC123.read_bytes()).hexdigest() == regimes.LC123.sha256


def test_icms_e_iss_do_mei_sao_valor_fixo_mensal() -> None:
    paragrafo = _art_18a_par3()
    assert "valor fixo mensal correspondente à soma das seguintes parcelas" in paragrafo
    assert (
        "b) R$ 1,00 (um real), a título do imposto referido no inciso VII do caput do art. 13"
        in (paragrafo)
    )
    assert "caso seja contribuinte do ICMS" in paragrafo
    assert (
        "c) R$ 5,00 (cinco reais), a título do imposto referido no inciso VIII do caput"
        in paragrafo
    )
    assert "caso seja contribuinte do ISS" in paragrafo


def test_ipi_pis_e_cofins_do_mei_sao_isentos() -> None:
    assert (
        "VI - sem prejuízo do disposto nos §§ 1 o a 3 o do art. 13 , o MEI terá isenção dos tributos "
        "referidos nos incisos I a VI do caput daquele artigo"
    ) in _art_18a_par3()


def test_incisos_do_art_13_sao_ipi_cofins_e_pis() -> None:
    texto = " ".join(
        html.unescape(
            re.sub(r"<[^>]+>", " ", LC123.read_bytes().decode("cp1252", errors="replace"))
        ).split()
    )
    caput = texto[texto.index("Art. 13. O Simples Nacional implica o recolhimento mensal") :][:1500]
    assert "II - Imposto sobre Produtos Industrializados - IPI" in caput
    assert "IV - Contribuição para o Financiamento da Seguridade Social - COFINS" in caput
    assert "V - Contribuição para o PIS/Pasep" in caput
    assert "VII - Imposto sobre Operações Relativas à Circulação de Mercadorias" in caput
    assert "VIII - Imposto sobre Serviços de Qualquer Natureza - ISS" in caput


@pytest.mark.parametrize("tributo", ["ICMS", "ISS", "IPI", "PIS", "COFINS"])
def test_matriz_marca_nao_aplicavel_com_fonte_e_esta_evidencia(tributo: str) -> None:
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and c.escopo.regime == "MEI"
        and c.escopo.tributo == tributo
    )
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == EVIDENCIA
    assert celula.fonte.startswith("LC 123/2006, art. 18-A, §3º")


@pytest.mark.parametrize("tributo", ["DIFAL", "FCP", "FECOP", "IS"])
def test_mei_fora_do_das_nao_e_marcado_nao_aplicavel(tributo: str) -> None:
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and c.escopo.regime == "MEI"
        and c.escopo.tributo == tributo
    )
    assert celula.implementacao is not matriz.Implementacao.NOT_APPLICABLE


async def test_rota_recusa_o_mei_com_erro_estavel(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        "/v1/tributario/regime/calcular",
        json={"regime": "mei", "tributos": ["PIS"], "operacao": {"valor_produto": "10.00"}},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "TRIBUTO_NAO_SUPORTADO"
    assert "art. 18-A, §3º, V e VI" in resposta.json()["detail"]


@pytest.mark.parametrize(
    ("tributo", "evidencia", "dispositivo"),
    [
        ("ICMS-ST", "tests/test_motor_tributario_simples_mei.py", "art. 103, V"),
        ("CBS", "tests/test_motor_tributario_ibs_cbs.py", "art. 348, III, c"),
        ("IBS", "tests/test_motor_tributario_ibs_cbs.py", "art. 348, III, c"),
    ],
)
def test_mei_nao_aplicavel_por_outra_norma_tem_fonte_e_evidencia(
    tributo: str, evidencia: str, dispositivo: str
) -> None:
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and c.escopo.regime == "MEI"
        and c.escopo.tributo == tributo
    )
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == evidencia
    assert dispositivo in celula.fonte


@cache
def _texto_do_arquivo(arquivo: str) -> str:
    """Texto corrido do ato: HTML do Planalto (cp1252) sem tags, ou os segmentos do JSON do Sistema Normas."""
    caminho = RAIZ / arquivo
    if caminho.suffix == ".json":
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        brutos = [s.get("textoIntegra") or "" for s in dados["outrosSegmentos"]]
    else:
        brutos = [caminho.read_bytes().decode("cp1252", errors="replace")]
    return " ".join(
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", bruto)).split()) for bruto in brutos
    )


def _celulas_mei_nao_aplicaveis() -> list[matriz.Celula]:
    return [
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and c.escopo.regime == "MEI"
        and c.implementacao is matriz.Implementacao.NOT_APPLICABLE
    ]


def test_toda_celula_nao_aplicavel_do_mei_tem_trecho_legal() -> None:
    """Uma célula N/A do MEI sem trecho do repositório teria de virar pendência; aqui não sobra nenhuma."""
    tributos = {c.escopo.tributo for c in _celulas_mei_nao_aplicaveis()}
    assert tributos == {"ICMS", "ISS", "IPI", "PIS", "COFINS", "ICMS-ST", "CBS", "IBS"}
    assert tributos == set(matriz.TRECHOS_MEI_NAO_APLICAVEL)


@pytest.mark.parametrize(
    ("tributo", "trecho"),
    [
        (tributo, trecho)
        for tributo, trechos in sorted(matriz.TRECHOS_MEI_NAO_APLICAVEL.items())
        for trecho in trechos
    ],
    ids=lambda valor: valor if isinstance(valor, str) else valor.dispositivo,
)
def test_trecho_do_mei_esta_no_ato_versionado_e_na_celula(
    tributo: str, trecho: matriz.TrechoLegal
) -> None:
    assert trecho.arquivo.startswith("sources/oficiais/")
    assert trecho.trecho in _texto_do_arquivo(trecho.arquivo), trecho.dispositivo
    celula = next(c for c in _celulas_mei_nao_aplicaveis() if c.escopo.tributo == tributo)
    assert f'{trecho.dispositivo}: "{trecho.trecho}"' in celula.nota
