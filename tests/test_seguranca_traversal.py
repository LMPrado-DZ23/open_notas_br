"""Path traversal: nenhuma rota monta caminho de arquivo a partir de entrada (E9, classe 4).

Inventário do código (feito antes de escrever este teste): os caminhos de arquivo do `app/` são todos
constantes do pacote (`data/*.json`, `app/tax/data/*`, schemas XSD com nome fixo em `validar_xml`) ou
diretório temporário próprio (`cofre._diretorio_privado`). O único ponto que serve arquivo do disco por
caminho vindo da requisição é o `StaticFiles` do painel, que confina ao diretório.

Como isso pode mudar sem ninguém perceber, a prova é pela superfície, não pela leitura do código:
toda rota `/v1` com parâmetro de caminho (enumerada do app vivo) recebe payloads de traversal, e o painel
também. Nenhuma pode responder 2xx nem 5xx, e nenhuma resposta pode trazer conteúdo de arquivo do
servidor.
"""

from __future__ import annotations

import re

import pytest

from tests.nfe_comum import tenant_com_escopo

PAYLOADS = [
    "..%2F..%2F..%2F..%2Fpyproject.toml",
    "%2e%2e%2f%2e%2e%2f%2e%2e%2fpyproject.toml",
    "..%5C..%5C..%5Cpyproject.toml",
    "....%2F%2F....%2F%2Fpyproject.toml",
    "%252e%252e%252fpyproject.toml",
    "..",
]

#: Trechos que só aparecem se um arquivo do repositório/servidor vazar na resposta.
MARCAS_DE_ARQUIVO = ("[project]", "[tool.ruff]", "root:x:0:0", "[extensions]", "BEGIN PRIVATE KEY")


#: Rota que aceita valor livre de propósito e responde dado **constante**: UF fora do cadastro recebe o
#: roteiro genérico de "demais UFs" (`data/credenciamento_ufs.json`). A entrada só é ecoada, em
#: maiúsculas, no campo `uf`; não participa de caminho de arquivo. Prova-se que a resposta é a mesma da
#: UF inexistente comum.
ECO_DE_DADO_CONSTANTE = {
    ("GET", "/v1/cadastro/credenciamento/{uf}"): "/v1/cadastro/credenciamento/ZZ"
}


#: Rota cujo parâmetro é o último segmento logo abaixo de outra rota GET real: com o payload `..`, o cliente HTTP
#: remove o segmento de ponto antes de enviar (RFC 3986, §5.2.4) e o servidor recebe a rota-mãe, não `..`.
#: A resposta é a da rota-mãe, conferida aqui pelo caminho que saiu e pelo corpo idêntico ao da chamada direta.
SEGMENTO_DE_PONTO_RESOLVIDO = {
    ("GET", "/v1/me/aliquotas-ibscbs/{ano}"): "/v1/me",
    ("GET", "/v1/me/logos/{documento}"): "/v1/me",
}


#: Rota que descarta, antes do banco, o parâmetro sem forma de CNPJ ou CPF e responde o mesmo que ao documento sem
#: cadastro (`app/api/v1/logos.py`): status e corpo exatos.
SEM_CADASTRO = {
    ("GET", "/v1/me/logos/{documento}"): (200, '{"tem_logo":false}'),
    ("DELETE", "/v1/me/logos/{documento}"): (204, ""),
}


def _rotas_com_parametro() -> list[tuple[str, str]]:
    from app.main import criar_app

    rotas: list[tuple[str, str]] = []
    for caminho, operacoes in criar_app().openapi()["paths"].items():
        # `/v2/recebidos` entra junto: a chave do caminho é a primeira rota v2 com identificador livre aqui.
        if caminho.startswith(("/v1", "/v2/recebidos")) and "{" in caminho:
            rotas.extend((metodo.upper(), caminho) for metodo in operacoes)
    return sorted(rotas)


ROTAS = _rotas_com_parametro()


def test_inventario_nao_esta_vazio() -> None:
    """Sem isto, uma mudança na enumeração deixaria o teste abaixo sem nenhum caso."""
    assert len(ROTAS) >= 40, ROTAS


@pytest.mark.parametrize(("metodo", "molde"), ROTAS)
async def test_parametro_de_caminho_nao_vira_caminho_de_arquivo(
    cliente, sessao_db, metodo: str, molde: str
) -> None:
    tenant = await tenant_com_escopo(cliente)
    referencia = ECO_DE_DADO_CONSTANTE.get((metodo, molde))
    for payload in PAYLOADS:
        caminho = re.sub(r"\{[^}]+\}", payload, molde)
        resposta = await cliente.request(
            metodo, caminho, params={"uf": "GO"}, json={}, headers=tenant["cabecalho"]
        )

        for marca in MARCAS_DE_ARQUIVO:
            assert marca not in resposta.text, (metodo, caminho)
        mae = SEGMENTO_DE_PONTO_RESOLVIDO.get((metodo, molde))
        if mae is not None and payload == "..":
            assert resposta.request.url.path == mae, (metodo, caminho, resposta.request.url.path)
            direta = await cliente.get(mae, headers=tenant["cabecalho"])
            assert (resposta.status_code, resposta.json()) == (200, direta.json()), caminho
            continue
        if referencia is not None and resposta.status_code == 200:
            comum = await cliente.get(referencia, headers=tenant["cabecalho"])
            assert {**resposta.json(), "uf": "ZZ"} == comum.json(), caminho
            continue
        if SEM_CADASTRO.get((metodo, molde)) == (resposta.status_code, resposta.text):
            continue
        assert 400 <= resposta.status_code < 500, (
            metodo,
            caminho,
            resposta.status_code,
            resposta.text,
        )


@pytest.mark.parametrize(
    "caminho",
    [
        "/painel/%2e%2e/%2e%2e/pyproject.toml",
        "/painel/..%2F..%2Fpyproject.toml",
        "/painel/%2e%2e/main.py",
        "/painel/..%5C..%5Cpyproject.toml",
        "/painel/%252e%252e/main.py",
    ],
)
async def test_painel_nao_sai_do_proprio_diretorio(cliente, caminho: str) -> None:
    resposta = await cliente.get(caminho)

    assert resposta.status_code == 404, (caminho, resposta.status_code)
    assert "def criar_app" not in resposta.text
    for marca in MARCAS_DE_ARQUIVO:
        assert marca not in resposta.text
