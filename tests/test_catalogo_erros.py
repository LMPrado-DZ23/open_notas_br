"""Catálogo de erros de cliente: código estável, mensagem em pt-BR e próxima ação.

O que estes testes prendem:

- todo código do catálogo tem status, mensagem e `proxima_acao` (**nenhum `None`**);
- o corpo do erro traz `codigo` — comparar mensagem seria frágil; o ERP compara código;
- `retryable` separa "não insista" de "tente de novo";
- a rota que já existe (escopo) devolve o código no corpo, não só o 403.
"""

from __future__ import annotations

import json

import pytest
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente, definicao, problema

#: Status aceitos no catálogo. `504` entrou em F1 para autorizador inacessível (resultado de cliente
#: documentado e retentável); `404` entrou com a consulta por chave, para chave de outro tenant —
#: isolamento não é erro de servidor e não pode virar 500. `500` continua proibido.
#: 502: o autorizador respondeu e recusou (`AUTORIZADOR_RECUSOU`), distinto do 504 de quem não respondeu.
#: 410: exportação expirada (ADR 0025) — o recurso existiu e foi apagado de propósito; 404 diria "nunca existiu".
#: 400: o corpo do envio da importação não é um formulário legível (`IMPORTACAO_ENVIO_ILEGIVEL`).
#: 408: o arquivo da importação não chegou inteiro no prazo (`IMPORTACAO_ENVIO_LENTO`); nada foi criado e o cliente pode repetir.
STATUS_ACEITOS = (400, 403, 404, 408, 409, 410, 413, 422, 429, 501, 502, 503, 504)


def test_todo_codigo_tem_definicao_completa() -> None:
    for codigo in CodigoErro:
        item = definicao(codigo)
        assert item.status in STATUS_ACEITOS, f"{codigo}: status inesperado"
        assert item.titulo.strip(), f"{codigo}: título vazio"
        assert item.mensagem.strip(), f"{codigo}: mensagem vazia"
        assert item.proxima_acao.strip(), f"{codigo}: sem próxima ação"
        assert item.proxima_acao != item.mensagem, f"{codigo}: próxima ação repetiu a mensagem"


def test_catalogo_e_um_a_um_com_o_enum() -> None:
    """Mutação que derruba: acrescentar código ao enum e esquecer a definição."""
    assert set(CATALOGO) == set(CodigoErro)


def test_retryable_e_falso_para_o_que_o_cliente_nao_deve_repetir() -> None:
    nao_insistir = (
        CodigoErro.ESCOPO_INSUFICIENTE,
        CodigoErro.CERTIFICADO_AUSENTE,
        CodigoErro.CERTIFICADO_VENCIDO,
        CodigoErro.NFCE_NAO_SUPORTADA,
        CodigoErro.NFE_REFORMA_SEM_FONTE,
        CodigoErro.REPRESENTACAO_BLOQUEADA,
        CodigoErro.CONTINGENCIA_NAO_SUPORTADA,
    )
    for codigo in nao_insistir:
        assert definicao(codigo).retryable is False, codigo


def test_corpo_do_problema_tem_codigo_e_proxima_acao() -> None:
    corpo = problema(CodigoErro.CERTIFICADO_AUSENTE).para_dict()
    assert corpo["status"] == 422
    assert corpo["codigo"] == "CERTIFICADO_AUSENTE"
    assert corpo["proxima_acao"].startswith("envie o A1")
    assert corpo["type"].endswith("/certificado-ausente")
    assert corpo["retryable"] is False


def test_certificado_vencido_tem_codigo_proprio_no_corpo() -> None:
    corpo = problema(CodigoErro.CERTIFICADO_VENCIDO, detalhe="venceu em 28/11/2026").para_dict()
    assert corpo["codigo"] == "CERTIFICADO_VENCIDO"
    assert corpo["status"] == 422
    assert corpo["detail"] == "venceu em 28/11/2026"
    assert "A1" in corpo["proxima_acao"]


def test_detalhe_especifico_nao_muda_o_codigo() -> None:
    corpo = problema(
        CodigoErro.ESCOPO_INSUFICIENTE, detalhe="faltou emissao", escopos=["leitura"]
    ).para_dict()
    assert corpo["codigo"] == "ESCOPO_INSUFICIENTE"
    assert corpo["detail"] == "faltou emissao"
    assert corpo["escopos"] == ["leitura"]


def test_excecao_carrega_codigo_e_extras() -> None:
    erro = ErroDeCliente(CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe="procurador", adr="0005")
    assert erro.codigo is CodigoErro.REPRESENTACAO_BLOQUEADA
    assert erro.detalhe == "procurador"
    assert erro.extras == {"adr": "0005"}
    assert str(erro) == "procurador"


@pytest.mark.asyncio
async def test_handler_de_certificado_com_codigo_devolve_catalogo() -> None:
    """O caminho HTTP do certificado vencido precisa sair com `codigo` no corpo, não só 422."""
    from app.certificates.cofre import ErroCertificado
    from app.main import criar_app
    from starlette.requests import Request

    handler = criar_app().exception_handlers[ErroCertificado]
    requisicao = Request({"type": "http", "method": "POST", "path": "/v1/emissoes", "headers": []})

    resposta = await handler(
        requisicao, ErroCertificado("o certificado venceu", codigo="CERTIFICADO_VENCIDO")
    )

    assert resposta.status_code == 422
    corpo = json.loads(resposta.body)
    assert corpo["codigo"] == "CERTIFICADO_VENCIDO"
    assert corpo["proxima_acao"]
    assert corpo["detail"] == "o certificado venceu"


@pytest.mark.asyncio
async def test_escopo_insuficiente_devolve_codigo_no_corpo(cliente) -> None:
    """Integração: a chave com `[]` nega tudo e o corpo diz por quê, com código."""
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "escopo-fase1", "nome": "Escopo FASE1"}
    )
    assert criado.status_code in (200, 201), criado.text
    tenant = criado.json()

    # Rotaciona para uma chave sem escopo nenhum: `[]` nega tudo (bug histórico fechado).
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": []},
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    chave_nova = rotacao.json()["api_key"]

    resposta = await cliente.get("/v1/me", headers={"X-API-Key": chave_nova})
    assert resposta.status_code == 403
    assert resposta.headers["content-type"].startswith("application/problem+json")
    corpo = resposta.json()
    assert corpo["codigo"] == "ESCOPO_INSUFICIENTE"
    assert corpo["proxima_acao"]
    assert corpo["retryable"] is False
    assert "leitura" in corpo["detail"]
