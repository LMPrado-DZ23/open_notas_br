"""Prévia de cálculo com memória, versão da regra e fonte com hash (V7 §10.6).

Toda resposta das rotas de prévia por regime (`POST /v1/tributario/simples/previa` e
`POST /v1/tributario/regime/calcular`) tem de trazer, no mesmo corpo:

- **memória**: os passos da conta e o fundamento, linha a linha; no tributo `pendente` (dado faltante), o `motivo`
  e a `fonte_faltante` no lugar dos passos, nunca zero;
- **versão da regra**: identificador da regra aplicada (e, no Simples, a vigência da tabela);
- **fonte com hash**: arquivo versionado em `sources/` e SHA-256 que confere com os bytes do arquivo e com
  `sources/manifest.yaml`. O teste não confia na citação: recalcula o hash.

O inventário no fim obriga cada rota de cálculo do motor a declarar se é prévia por regime ou primitiva.
"""

from __future__ import annotations

import hashlib
import re
from functools import cache
from pathlib import Path

import pytest
import yaml
from app.main import criar_app

RAIZ = Path(__file__).resolve().parent.parent
HEX64 = re.compile(r"^[0-9a-f]{64}$")
#: HTML que o git normaliza no commit (`text=auto`): o byte publicado só existe no hash do manifesto.
NORMALIZADAS_PELO_GIT = {
    "sources/oficiais/confaz-cv142-18-20261201.html",
    "sources/oficiais/insumos-2026-12-03/legislacao/lcp116-2003-lista-servicos-ISS.htm",
}


@cache
def _manifesto() -> dict[str, str]:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    return {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f and "sha256" in f}


def _fonte_confere(fonte: dict) -> None:
    assert HEX64.match(fonte["sha256"]), fonte
    arquivo = RAIZ / fonte["arquivo"]
    assert arquivo.is_file(), f"fonte citada não existe: {fonte['arquivo']}"
    assert _manifesto()[fonte["arquivo"]] == fonte["sha256"], fonte
    if fonte["arquivo"] not in NORMALIZADAS_PELO_GIT:
        assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == fonte["sha256"], fonte


def _prova_do_regime(corpo: dict, *, calculado: bool) -> None:
    assert corpo["versao_regra"].strip()
    assert corpo["regra_arredondamento"].strip()
    assert corpo["tributos"]
    for linha in corpo["tributos"]:
        assert linha["fundamento"].strip(), linha["tributo"]
        assert linha["fontes"], f"{linha['tributo']} sem fonte"
        for fonte in linha["fontes"]:
            _fonte_confere(fonte)
        if calculado:
            assert linha["situacao"] == "calculado", linha["tributo"]
            assert linha["passos"], f"{linha['tributo']} sem memória de cálculo"
        else:
            assert linha["situacao"] == "pendente" and linha["valor"] is None, linha["tributo"]
            assert linha["motivo"] and linha["fonte_faltante"], linha["tributo"]


OPERACAO = {"valor_produto": "1000.00", "frete": "50.00"}
#: Parâmetros que completam cada grupo de tributos.
COMPLETOS = {
    "mercadoria": {
        "tributos": ["ICMS", "IPI", "PIS", "COFINS"],
        "icms": {"origem": "0", "aliquota": "18", "ipi_na_base": True},
        "ipi": {"aliquota": "10"},
        "pis_cofins": {"excluir_icms": True},
    },
    "substituicao": {
        "tributos": ["ICMS", "ICMS_ST", "FCP"],
        "icms": {"origem": "0", "aliquota": "12", "ipi_na_base": False},
        "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
        "fcp": {"aliquota": "2", "aliquota_st": "2"},
    },
    "difal": {
        "tributos": ["ICMS", "DIFAL"],
        "icms": {"origem": "0", "aliquota": "12", "ipi_na_base": False},
        "difal": {
            "metodo": "base_unica",
            "aliquota_interna_destino": "18",
            "aliquota_fcp_destino": "0",
        },
    },
    "servico": {"tributos": ["ISS"], "iss": {"aliquota": "3"}},
}
#: Os mesmos tributos sem parâmetro: o motor não chuta alíquota.
PENDENTES = {
    "mercadoria": {"tributos": ["ICMS", "IPI", "PIS", "COFINS"]},
    "substituicao": {"tributos": ["ICMS_ST", "FCP"]},
    "difal": {"tributos": ["DIFAL"]},
    "servico": {"tributos": ["ISS"]},
}


class TestRegime:
    @pytest.mark.parametrize("regime", ["lucro_presumido", "lucro_real"])
    @pytest.mark.parametrize("grupo", list(COMPLETOS))
    async def test_calculado_traz_memoria_versao_e_fonte_com_hash(
        self, cliente, tenant_pronto, regime, grupo
    ) -> None:
        corpo = {"regime": regime, "operacao": OPERACAO, **COMPLETOS[grupo]}
        resposta = await cliente.post(
            "/v1/tributario/regime/calcular", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        _prova_do_regime(resposta.json(), calculado=True)

    @pytest.mark.parametrize("regime", ["lucro_presumido", "lucro_real"])
    @pytest.mark.parametrize("grupo", list(PENDENTES))
    async def test_pendente_traz_motivo_versao_e_fonte_com_hash(
        self, cliente, tenant_pronto, regime, grupo
    ) -> None:
        corpo = {"regime": regime, "operacao": OPERACAO, **PENDENTES[grupo]}
        resposta = await cliente.post(
            "/v1/tributario/regime/calcular", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        _prova_do_regime(resposta.json(), calculado=False)


class TestSimples:
    @pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
    async def test_previa_traz_memoria_versao_vigencia_e_fonte_com_hash(
        self, cliente, tenant_pronto, anexo
    ) -> None:
        corpo = {
            "anexo": anexo,
            "competencia": "2026-11",
            "rbt12": "240000.00",
            "receita_mes": "20000.00",
        }
        resposta = await cliente.post(
            "/v1/tributario/simples/previa", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        assert dados["passos"] and dados["formula"].strip() and dados["fonte_formula"].strip()
        assert dados["regra_arredondamento"].strip()
        assert dados["versao_regra"].strip()
        assert dados["vigencia_inicio"] <= "2026-11-01" < dados["vigencia_fim_exclusivo"]
        assert dados["fontes"]
        for fonte in dados["fontes"]:
            assert fonte["documento"].strip() and fonte["referencia"].strip()
            _fonte_confere(fonte)

    async def test_recusa_diz_o_motivo_e_a_fonte_que_falta_em_vez_de_zero(
        self, cliente, tenant_pronto
    ) -> None:
        corpo = {
            "anexo": "III",
            "competencia": "2026-11",
            "rbt12": "240000.00",
            "receita_mes": "20000.00",
            "fator_r": "0.30",
        }
        resposta = await cliente.post(
            "/v1/tributario/simples/previa", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "SIMPLES_NAO_SUPORTADO"
        assert resposta.json()["motivo"] and resposta.json()["fonte_faltante"]


#: Rotas de cálculo do motor e o que cada uma é. Rota nova sob estes prefixos obriga a decidir aqui.
PREVIAS_POR_REGIME = {
    "POST /v1/tributario/simples/previa",
    "POST /v1/tributario/regime/calcular",
}
PRIMITIVAS = {
    # Aritmética sobre base e alíquota informadas pelo chamador, sem regra legal embutida.
    "POST /v1/tributario/calcular",
    "POST /v1/tributario/simular",
    # Simulação de IBS/CBS por alíquota de referência ou informada; não é prévia por regime.
    "POST /v1/tax/simular",
}


def test_toda_rota_de_calculo_tem_decisao() -> None:
    encontradas = {
        f"{metodo.upper()} {caminho}"
        for caminho, operacoes in criar_app().openapi()["paths"].items()
        if caminho.startswith(("/v1/tributario/", "/v1/tax/"))
        for metodo in operacoes
        if metodo == "post"
    }
    assert encontradas == PREVIAS_POR_REGIME | PRIMITIVAS, (
        "rota de cálculo sem decisão: classifique como prévia por regime (com memória, versão e fonte "
        f"com hash, provada acima) ou como primitiva: {sorted(encontradas ^ (PREVIAS_POR_REGIME | PRIMITIVAS))}"
    )
