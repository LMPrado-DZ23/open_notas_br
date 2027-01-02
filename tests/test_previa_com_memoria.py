"""Prévia de cálculo com memória, versão da regra e fonte com hash (V7 §10.6).

Toda resposta das rotas de prévia por regime (`POST /v1/tributario/simples/previa` e
`POST /v1/tributario/regime/calcular`) tem de trazer, no mesmo corpo:

- **memória**: os passos da conta e o fundamento, linha a linha; no tributo `pendente` (dado faltante), o `motivo`
  e a `fonte_faltante` no lugar dos passos, nunca zero;
- **versão da regra**: identificador da regra aplicada (e, no Simples, a vigência da tabela);
- **fonte com hash**: arquivo versionado em `sources/` e SHA-256 que confere com os bytes do arquivo e com
  `sources/manifest.yaml`. O teste não confia na citação: recalcula o hash.

O inventário no fim obriga cada rota de cálculo do motor a ter a prova acima: não existe rota de cálculo sem memória, versão da regra e fonte com hash.
"""

from __future__ import annotations

import hashlib
import re
from functools import cache
from pathlib import Path

import pytest
import yaml
from app.main import criar_app
from app.tributario import regimes
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parent.parent
HEX64 = re.compile(r"^[0-9a-f]{64}$")
#: HTML que o git normaliza no commit (`text=auto`): o byte publicado só existe no hash do manifesto.
NORMALIZADAS_PELO_GIT = {
    "sources/oficiais/confaz-cv142-18-20261201.html",
    "sources/oficiais/insumos-2026-12-03/legislacao/lcp116-2003-lista-servicos-ISS.htm",
    "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm",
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


#: Fatos do grupo ISSQN da NF-e (cMunFG, cListServ, indISS, indIncentivo): Goiânia, item 14.01, exigível.
ISSQN_FATOS = {
    "municipio_fato_gerador": "5208707",
    "item_lista_servico": "14.01",
    "exigibilidade": "1",
    "incentivo_fiscal": False,
}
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
    "servico": {"tributos": ["ISS"], "iss": {"aliquota": "3", **ISSQN_FATOS}},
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
            "sublimite_estadual": "3600000.00",
        }
        resposta = await cliente.post(
            "/v1/tributario/simples/previa", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "SIMPLES_NAO_SUPORTADO"
        assert resposta.json()["motivo"] and resposta.json()["fonte_faltante"]


class TestAritmeticaEIbsCbs:
    """`/calcular`, `/simular` e `/tax/simular`: rota que devolve cálculo ao chamador é prévia."""

    @pytest.fixture
    def moc_tem_as_duas_casas(self) -> None:
        """A fonte citada para as 2 casas diz mesmo isso (nota de rodapé (*4) do MOC 7.0, Anexo I)."""
        arquivo = RAIZ / regimes.MOC_ANEXO_I.arquivo
        for pagina in PdfReader(arquivo).pages:
            texto = " ".join((pagina.extract_text() or "").split())
            if "deve ser arredondado para um valor numérico com duas casas decimais" in texto:
                return
        pytest.fail("o MOC não traz a regra das duas casas decimais")

    async def test_calcular_traz_passos_versao_fonte_com_hash_e_o_que_falta(
        self, cliente, tenant_pronto, moc_tem_as_duas_casas
    ) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "ICMS", "base": "1000.00", "aliquota": "18"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        assert dados["valor"] == "180.00"
        assert dados["passos"] == [
            f"{dados['base']} x {dados['aliquota']}% = {dados['valor']} "
            f"({dados['casas']} casas, {dados['modo']})"
        ]
        assert dados["versao_regra"].strip() and dados["fontes"]
        for fonte in dados["fontes"]:
            _fonte_confere(fonte)
        assert "ADR-009" in dados["fonte_faltante"]

    async def test_simular_traz_memoria_versao_fonte_com_hash_e_o_que_falta(
        self, cliente, tenant_pronto
    ) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "2", "valor_unitario": "50.00"}],
                "tributos": [{"tributo": "ICMS", "aliquota": "18"}],
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        assert dados["memoria"]["modo"] == "ROUND_HALF_UP" and dados["memoria"]["casas"] == "2"
        assert dados["versao_regra"].strip() and dados["fontes"]
        for fonte in dados["fontes"]:
            _fonte_confere(fonte)
        assert "ADR-009" in dados["fonte_faltante"]

    async def test_tax_simular_com_aliquota_de_referencia_diz_que_a_calculadora_nao_tem_hash(
        self, cliente, tenant_pronto
    ) -> None:
        resposta = await cliente.post(
            "/v1/tax/simular",
            json={"valor_servico": "1000.00", "ano_fato_gerador": 2026},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        assert dados["passos"] == [
            "base de cálculo = 1000.00",
            "CBS = 1000.00 x 0.9% = 9.00",
            "IBS = 1000.00 x 0.1% = 1.00",
        ]
        assert dados["versao_regra"].strip() and dados["fontes"]
        for fonte in dados["fontes"]:
            _fonte_confere(fonte)
        assert "calculadora oficial da Receita" in dados["fonte_faltante"]

    async def test_tax_simular_com_so_uma_aliquota_e_recusado(self, cliente, tenant_pronto) -> None:
        for informada in ("aliquota_cbs", "aliquota_ibs"):
            resposta = await cliente.post(
                "/v1/tax/simular",
                json={"valor_servico": "1000.00", "ano_fato_gerador": 2026, informada: "0.005"},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 422, resposta.text

    async def test_tax_simular_com_aliquota_informada_nao_acusa_fonte_faltante(
        self, cliente, tenant_pronto
    ) -> None:
        resposta = await cliente.post(
            "/v1/tax/simular",
            json={
                "valor_servico": "1000.00",
                "ano_fato_gerador": 2030,
                "aliquota_cbs": "0.009",
                "aliquota_ibs": "0.001",
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        assert dados["fonte_faltante"] is None and dados["fontes"]
        for fonte in dados["fontes"]:
            _fonte_confere(fonte)


#: Rotas de cálculo do motor. Toda rota que devolve cálculo ao chamador é prévia e traz memória, versão da regra e
#: fonte com hash (provado acima); rota nova sob estes prefixos obriga a decidir aqui.
PREVIAS = {
    "POST /v1/tributario/simples/previa",
    "POST /v1/tributario/simples/apuracao",  # provada em test_simples_apuracao_rota.py
    "POST /v1/tributario/regime/calcular",
    "POST /v1/tributario/devolucao/calcular",  # provada em test_tributos_devolucao.py
    "POST /v1/tributario/venda/calcular",  # provada em test_tributos_venda.py
    "POST /v1/tributario/calcular",
    "POST /v1/tributario/simular",
    "POST /v1/tax/simular",
}


def test_toda_rota_de_calculo_e_previa_provada() -> None:
    encontradas = {
        f"{metodo.upper()} {caminho}"
        for caminho, operacoes in criar_app().openapi()["paths"].items()
        if caminho.startswith(("/v1/tributario/", "/v1/tax/"))
        for metodo in operacoes
        if metodo == "post"
    }
    assert encontradas == PREVIAS, (
        "rota de cálculo sem prova de memória, versão da regra e fonte com hash: "
        f"{sorted(encontradas ^ PREVIAS)}"
    )
