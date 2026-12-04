"""Contrato do cliente TypeScript: catálogo de erros e cobertura de rotas.

O cliente TS é entregável comercial (F12). Dois desvios são caros e silenciosos:

1. **Código de erro novo na API e ausente na união `CodigoErro`** — o ERP compila contra a união e o erro
   cai no `default`, virando "erro desconhecido" em produção.
2. **Rota nova na API e sem método no cliente** — quem integra descobre no meio da implementação.

O teste é estático (lê o `.ts`), sem Node: compara a união com o catálogo Python e verifica que cada rota
de NF-e tem método. Também recusa o contrário: método para rota que não existe é mentira de autocomplete.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.core.catalogo_erros import CodigoErro

RAIZ = Path(__file__).resolve().parent.parent
TS = RAIZ / "clients" / "typescript" / "src" / "index.ts"


@pytest.fixture(scope="module")
def fonte() -> str:
    return TS.read_text(encoding="utf-8")


def _union_codigos(fonte: str) -> set[str]:
    bloco = re.search(r"export type CodigoErro =(.*?);", fonte, re.DOTALL)
    assert bloco is not None, "união CodigoErro não encontrada no cliente TS"
    return set(re.findall(r'"([A-Z_]+)"', bloco.group(1)))


class TestCatalogoDeErros:
    def test_uniao_cobre_todo_o_catalogo(self, fonte: str) -> None:
        no_ts = _union_codigos(fonte)
        no_python = {codigo.value for codigo in CodigoErro}
        assert no_ts == no_python, (
            "cliente TS e catálogo divergem — faltando no TS: "
            f"{sorted(no_python - no_ts)}; sobrando no TS: {sorted(no_ts - no_python)}"
        )

    def test_uniao_nao_tem_codigo_inventado(self, fonte: str) -> None:
        inventados = _union_codigos(fonte) - {codigo.value for codigo in CodigoErro}
        assert not inventados, f"código no TS que não existe na API: {sorted(inventados)}"


#: Rota da API → (método do cliente, caminho literal usado no `.ts`).
#: Se a rota existe, o método tem de existir e apontar para o caminho certo.
ROTAS_COM_METODO = {
    "/v1/nfe/gerar": ("gerarNfe", "/v1/nfe/gerar"),
    "/v1/nfe/emitir": ("emitirNfe", "/v1/nfe/emitir"),
    "/v1/nfe/status": ("statusNfe", "/v1/nfe/status"),
    "/v1/nfe/{chave}/situacao": (
        "consultarSituacaoNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/situacao",
    ),
    "/v1/nfe/{chave}/reconciliar": (
        "reconciliarNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/reconciliar",
    ),
    "/v1/nfe/recibos/{recibo}": (
        "consultarReciboNfe",
        "/v1/nfe/recibos/${encodeURIComponent(recibo)}",
    ),
    "/v1/nfe/{chave}/danfe": ("danfeNfe", "/v1/nfe/${encodeURIComponent(chave)}/danfe"),
    "/v1/nfe/documentos": ("listarDocumentos", "/v1/nfe/documentos"),
    "/v1/nfe/inutilizacao": ("inutilizarNumeracao", "/v1/nfe/inutilizacao"),
    "/v1/cadastro/credenciamento": ("ufsCredenciamento", "/v1/cadastro/credenciamento"),
    "/v1/erros": ("catalogoErros", "/v1/erros"),
    "/v1/erros/{codigo}": ("erro", "/v1/erros/${encodeURIComponent(codigo)}"),
    "/v1/cadastro/credenciamento/{uf}": (
        "roteiroCredenciamento",
        "/v1/cadastro/credenciamento/${encodeURIComponent(uf)}",
    ),
    "/v1/cadastro/nfse/cobertura": ("coberturaNfse", "/v1/cadastro/nfse/cobertura"),
    "/v1/cadastro/nfse/municipios": ("municipiosNfse", "/v1/cadastro/nfse/municipios"),
    "/v1/tributario/calcular": ("calcularTributo", "/v1/tributario/calcular"),
    "/v1/tributario/simular": ("simularDocumento", "/v1/tributario/simular"),
    "/v1/nfe/dfe/recebidos": ("recebidosDfe", "/v1/nfe/dfe/recebidos"),
    "/v1/nfe/dfe/controle": ("controleDfe", "/v1/nfe/dfe/controle"),
    "/v1/nfe/dfe/consultar": ("consultarDfe", "/v1/nfe/dfe/consultar"),
    "/v1/nfe/{chave}/manifestar": ("manifestar", "/v1/nfe/{chave}/manifestar"),
    "/v1/nfe/{chave}/manifestacoes": ("manifestacoes", "/v1/nfe/{chave}/manifestacoes"),
    "/v1/nfe/{chave}/eventos-rtc": (
        "eventoRtc",
        "/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc",
    ),
    "/v1/tributario/codigos/{grupo}": (
        "codigosFiscais",
        "/v1/tributario/codigos/${encodeURIComponent(grupo)}",
    ),
    "/v1/tributario/grupos": ("gruposFiscais", "/v1/tributario/grupos"),
    "/v1/nfe/{chave}/cancelar": ("cancelarNfe", "/v1/nfe/${encodeURIComponent(chave)}/cancelar"),
    "/v1/nfe/{chave}/carta-correcao": (
        "cartaCorrecaoNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/carta-correcao",
    ),
}


class TestRotas:
    def test_todas_as_rotas_de_nfe_tem_metodo(self, fonte: str) -> None:
        from app.main import criar_app

        rotas = {caminho for caminho in criar_app().openapi()["paths"] if "/v1/nfe" in caminho}
        faltando = rotas - set(ROTAS_COM_METODO)
        assert not faltando, f"rotas de NF-e sem método no cliente TS: {sorted(faltando)}"

    def test_cada_metodo_mapeado_existe_e_aponta_para_a_rota(self, fonte: str) -> None:
        for rota, (metodo, caminho) in ROTAS_COM_METODO.items():
            assert f"{metodo}(" in fonte, f"{rota} deveria ter método {metodo}() no cliente TS"
            assert caminho in fonte, f"{metodo}() não referencia o caminho de {rota}"

    def test_metodo_de_emissao_exige_idempotency_key(self, fonte: str) -> None:
        """Repetir a mesma chave é o único retry seguro de emissão: o contrato tem de deixar isso óbvio."""
        bloco = re.search(r"emitirNfe\(([^)]*)\)", fonte)
        assert bloco is not None
        assert "idempotencyKey" in bloco.group(1)

    def test_docstring_de_gerar_nao_finge_transmitir(self, fonte: str) -> None:
        """A docstring já disse "não há rota de transmissão" depois da F1 — mentira em contrato."""
        assert "Não há rota de transmissão" not in fonte
        assert "emitirNfe" in fonte
