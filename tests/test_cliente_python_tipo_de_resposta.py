"""O cliente Python aceita o tipo de resposta que o contrato declara (JSON, XML ou PDF).

Um método que exige `%PDF` de uma rota que devolve XML falha sempre em produção e passa nos testes, porque o dublê
responde o que o teste escreveu (foi o caso de `gerar_cte` e `gerar_mdfe`). Aqui o dublê responde o que o
`openapi.json` declara, para **cada** método público do cliente, sem lista de rotas: o método é chamado com argumentos
mínimos, a rota que ele pediu é achada no contrato e as respostas 2xx dela dizem o que ele deve aceitar.

- corpo do tipo declarado → o método tem de ter sucesso (ao menos um dos tipos, quando a rota declara mais de um);
- corpo de outro tipo (entre JSON, XML e PDF) → o método tem de falhar com `ErroDeRede`.
"""

from __future__ import annotations

import contextlib
import inspect
import re
from typing import Any

import pytest
from app.main import criar_app

from notasbr import Cliente, ErroDeRede
from notasbr.cliente import Resposta

BASE = "https://api.invalida"

#: Corpo representativo de cada tipo de conteúdo que a API declara.
AMOSTRAS: dict[str, bytes] = {
    "application/json": b'{"a": 1}',
    "application/xml": b"<?xml version='1.0'?><a/>",
    "text/xml": b"<?xml version='1.0'?><a/>",
    "application/pdf": b"%PDF-1.4 conteudo",
    "application/zip": b"PK\x03\x04conteudo",
    "text/plain": b"texto",
    "text/markdown": b"# texto",
    "text/csv": b"referencia;motivo",
}
#: Os tipos que o cliente confere (os demais, `zip`/`text`, ele devolve como estão).
CONFERIDOS = {
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
    "application/pdf": "pdf",
}

PARAMETROS: dict[str, Any] = {
    "chave": "35260112345678000195550010000000011000000011",
    "uf": "GO",
    "documento": "cte",
    "justificativa": "justificativa com mais de quinze caracteres",
    "municipio_ibge": "5208707",
    "nome": "FULANO",
    "cpf": "52998224725",
    "tributo": "ibs",
    "base": "100",
    "aliquota": "1",
    "cstat": "100",
    "recibo": "123456789012345",
    "inicio": "2026-01-01",
    "fim": "2026-01-31",
    # Métodos que chegaram com a rede livre (BP-e e Integra Contador).
    "variante": "bpe",
    "teto_requisicoes": 10,
    "orcamento_centavos": 1000,
    "anexo": "I",
    "competencia": "2026-01",
    "rbt12": "100000",
    "receita_mes": "1000",
    "tipo": "210200",
    "grupo": "cst",
    "codigo": "NFE_CHAVE_INVALIDA",
    "exportacao_id": "e1",
    "protocolo_comprovante": "123456789012345",
    "protocolo_insucesso": "123456789012345",
    "chave_substituta": "35260112345678000195550010000000021000000022",
    "nome_arquivo": "notas.csv",
    "conteudo": b"referencia",
}


def _valor(nome: str, anotacao: str) -> Any:
    if nome in PARAMETROS:
        return PARAMETROS[nome]
    if anotacao.startswith("list"):
        return [{}]
    if anotacao.startswith("dict") or anotacao == "Any":
        return {}
    if anotacao.startswith("str"):
        return "x"
    raise AssertionError(f"sem valor de teste para {nome}: {anotacao}")


def _chamar(nome: str, transporte: Any) -> Any:
    cliente = Cliente(base_url=BASE, api_key="k" * 32, transporte=transporte)
    metodo = getattr(cliente, nome)
    argumentos = {
        n: _valor(n, str(p.annotation))
        for n, p in inspect.signature(metodo).parameters.items()
        if p.default is inspect.Parameter.empty
    }
    if "idempotency_key" in argumentos:
        argumentos["idempotency_key"] = "chave-de-idempotencia-0001"
    return metodo(**argumentos)


def _modelo(caminho_modelo: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\{[^/]+\}", "[^/]+", caminho_modelo) + "$")


CONTRATO = criar_app().openapi()
ROTAS = [(_modelo(c), c, ops) for c, ops in CONTRATO["paths"].items()]
METODOS = sorted(
    n for n, f in inspect.getmembers(Cliente, inspect.isfunction) if not n.startswith("_")
)


def _operacao(metodo_http: str, url: str) -> tuple[str, dict[str, Any]]:
    caminho = url.removeprefix(BASE).split("?")[0]
    candidatas = [
        (modelo_caminho, ops[metodo_http.lower()])
        for padrao, modelo_caminho, ops in ROTAS
        if padrao.match(caminho) and metodo_http.lower() in ops
    ]
    assert candidatas, f"{metodo_http} {caminho} não existe no contrato"
    # A mais específica (menos parâmetros) vence: `/a/status` contra `/a/{x}`.
    return min(candidatas, key=lambda c: c[0].count("{"))


def _declarados(operacao: dict[str, Any]) -> set[str]:
    tipos: set[str] = set()
    for status, resposta in operacao["responses"].items():
        if status.startswith("2"):
            tipos |= set((resposta.get("content") or {}).keys())
    return tipos


class Sonda:
    """Responde 200 com um corpo e anota a requisição que o método fez."""

    def __init__(self, corpo: bytes) -> None:
        self.corpo = corpo
        self.pedidos: list[tuple[str, str]] = []

    def __call__(self, metodo, url, *, corpo, cabecalhos, timeout):
        self.pedidos.append((metodo, url))
        return Resposta(status=200, corpo=self.corpo, cabecalhos={})


def _sucesso(nome: str, corpo: bytes) -> bool:
    """O método tem sucesso com esse corpo. JSON vale como objeto ou como lista (há rotas que devolvem lista)."""
    variantes = [corpo, b"[]"] if corpo == AMOSTRAS["application/json"] else [corpo]
    for variante in variantes:
        try:
            _chamar(nome, Sonda(variante))
        except ErroDeRede:
            continue
        return True
    return False


@pytest.mark.parametrize("nome", METODOS)
def test_metodo_aceita_o_que_o_contrato_declara_e_recusa_o_resto(nome: str) -> None:
    sonda = Sonda(AMOSTRAS["application/json"])
    # O corpo JSON da sonda pode não servir (método de XML): o pedido já foi anotado.
    with contextlib.suppress(ErroDeRede):
        _chamar(nome, sonda)
    assert sonda.pedidos, f"{nome}() não fez requisição"
    metodo_http, url = sonda.pedidos[0]
    rota, operacao = _operacao(metodo_http, url)
    declarados = _declarados(operacao)
    if not declarados:
        # Rota que só responde 204: o método não lê o corpo, e nenhum corpo muda o que ele devolve.
        sucessos = {status for status in operacao["responses"] if status.startswith("2")}
        assert sucessos == {"204"}, (
            f"{nome}() ({metodo_http} {rota}) sem tipo declarado: {sucessos}"
        )
        for corpo in (b"", *AMOSTRAS.values()):
            assert _chamar(nome, Sonda(corpo)) is None, (nome, corpo[:20])
        return

    aceitos = [t for t in declarados if _sucesso(nome, AMOSTRAS[t])]
    assert aceitos, (
        f"{nome}() ({metodo_http} {rota}) não aceita nenhum dos tipos declarados {sorted(declarados)}"
    )

    declarados_conferidos = {CONFERIDOS[t] for t in declarados if t in CONFERIDOS}
    if declarados_conferidos != {CONFERIDOS.get(t) for t in declarados}:
        return  # a rota declara tipo que o cliente devolve cru (zip/text): sem recusa a exigir
    for tipo, classe in (
        ("application/json", "json"),
        ("application/xml", "xml"),
        ("application/pdf", "pdf"),
    ):
        if classe not in declarados_conferidos:
            assert not _sucesso(nome, AMOSTRAS[tipo]), (
                f"{nome}() ({metodo_http} {rota}) aceitou {tipo}, que o contrato não declara "
                f"(declara {sorted(declarados)})"
            )


def test_todo_metodo_publico_e_conferido() -> None:
    assert len(METODOS) > 80
