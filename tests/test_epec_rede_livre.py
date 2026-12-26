"""EPEC da NF-e sem trava durante a rede (`POST /v1/contingencia/{chave}/epec` e a emissão com tpEmis 4).

A rota segurava a linha e a trava da chave enquanto o Ambiente Nacional não respondia. PostgreSQL real, transporte falso
e o vigia de `tests/rede_sem_trava.py` sempre no modo estrito.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app.certificates.cofre import ErroCertificado
from app.contingencia import nfe as contingencia_nfe
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
from tests.nfe_comum import retorno_evento
from tests.test_contingencia_nfe import (
    URL_AN,
    _cab,
    _chave_do_epec,
    _pedido,
    endpoints,
    epec_136,
    roteador,
)
from tests.test_contingencia_rede_livre import (
    OUTRO,
    _circuitos_limpos,
    _conferir_livre,
    _estrito,
    _gravar,
    _vencer,
)
from tests.test_nfce_regularizacao_worker import FAULT, _linha

__all__ = ["_circuitos_limpos", "_estrito", "endpoints", "roteador"]

EPEC_EM_VOO = "EPEC em andamento: aguardando a resposta do autorizador"


@pytest.fixture
async def chave(cliente, tenant_pronto, endpoints, roteador) -> str:
    """NF-e numerada e gravada, com o EPEC sem resposta."""
    roteador.respostas[URL_AN] = TimeoutError("AN fora do ar")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-rede-livre")
    )
    assert resposta.status_code == 504, resposta.text
    chave = _chave_do_epec(roteador.enviados[-1][1])
    roteador.enviados.clear()
    return chave


async def _epec(cliente, tenant_pronto, chave: str):
    return await cliente.post(f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"])


def _durante(resposta: Any, acao) -> Any:
    """O AN responde `resposta`, mas antes outra transação age."""

    async def responder(**kwargs: Any) -> bytes:
        await acao()
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta if isinstance(resposta, bytes) else await resposta(**kwargs)

    return responder


def _recusa(chave: str) -> bytes:
    return retorno_evento(chave=chave, tipo="110140", cstat="142", motivo="EPEC bloqueado")


async def test_na_rede_nada_travado_e_os_outros_pedidos_esperam(
    cliente, tenant_pronto, chave, roteador
) -> None:
    visto: list[Any] = []

    async def durante() -> None:
        await _conferir_livre(chave)
        assert (await _linha(chave)).epec_motivo == EPEC_EM_VOO
        visto.append(await _epec(cliente, tenant_pronto, chave))
        visto.append(
            await cliente.post(
                f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
            )
        )

    roteador.respostas[URL_AN] = _durante(epec_136(), durante)
    resposta = await _epec(cliente, tenant_pronto, chave)
    assert resposta.status_code == 200, resposta.text
    assert [(r.status_code, r.json()["codigo"]) for r in visto] == [
        (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    ] * 2
    linha = await _linha(chave)
    assert (linha.status, linha.epec_protocolo, linha.proxima_tentativa) == (
        "pendente",
        "891260000000001",
        None,
    )
    assert len(roteador.enviados) == 1


async def test_na_emissao_tambem_nada_fica_travado(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    async def responder(**kwargs: Any) -> bytes:
        await _conferir_livre(_chave_do_epec(kwargs["corpo"]))
        return await epec_136()(**kwargs)

    roteador.respostas[URL_AN] = responder
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-emissao-livre")
    )
    assert resposta.status_code == 201, resposta.text


async def test_duas_ao_mesmo_tempo_enviam_uma_vez(cliente, tenant_pronto, chave, roteador) -> None:
    roteador.respostas[URL_AN] = _durante(epec_136(), lambda: asyncio.sleep(0.5))
    respostas = await asyncio.gather(*(_epec(cliente, tenant_pronto, chave) for _ in range(2)))
    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert len(roteador.enviados) == 1


async def test_queda_depois_de_registrado_a_repeticao_volta_573(
    cliente, tenant_pronto, chave, roteador
) -> None:
    roteador.respostas[URL_AN] = _durante(QuedaDoProcesso(), lambda: asyncio.sleep(0))
    await derrubada(_epec(cliente, tenant_pronto, chave))
    assert (await _epec(cliente, tenant_pronto, chave)).status_code == 409
    await _vencer(chave)
    roteador.respostas[URL_AN] = retorno_evento(
        chave=chave, tipo="110140", cstat="573", motivo="Duplicidade de evento"
    )
    resposta = await _epec(cliente, tenant_pronto, chave)
    assert resposta.status_code == 200 and resposta.json()["epec_cstat"] == "573"
    linha = await _linha(chave)
    assert (linha.status, linha.proxima_tentativa) == ("pendente", None)


@pytest.mark.parametrize(
    ("falha", "status"),
    # O Fault do EPEC não prova que ele ficou de fora: 504, como a queda.
    [(FAULT, 504), (TimeoutError("sem resposta"), 504), (ErroCertificado("não carregou"), 422)],
    ids=["fault", "queda", "a1"],
)
async def test_sem_resposta_a_linha_volta_ao_que_era(
    falha, status, cliente, tenant_pronto, chave, roteador
) -> None:
    antes = await _linha(chave)
    assert antes.epec_motivo is None
    roteador.respostas[URL_AN] = _durante(falha, lambda: asyncio.sleep(0))
    assert (await _epec(cliente, tenant_pronto, chave)).status_code == status
    depois = await _linha(chave)
    for campo in ("status", "epec_motivo", "epec_cstat", "proxima_tentativa"):
        assert getattr(depois, campo) == getattr(antes, campo), campo


async def test_quem_perdeu_o_epec_nao_grava_a_recusa(
    cliente, tenant_pronto, chave, roteador
) -> None:
    async def outra() -> None:
        await _gravar(chave, epec_motivo="da outra", proxima_tentativa=OUTRO)

    roteador.respostas[URL_AN] = _durante(_recusa(chave), outra)
    assert (await _epec(cliente, tenant_pronto, chave)).status_code == 409
    linha = await _linha(chave)
    assert (linha.status, linha.epec_motivo, linha.proxima_tentativa) == (
        "pendente",
        "da outra",
        OUTRO,
    )


async def test_registro_do_epec_vale_e_nao_regride_a_nota_autorizada(
    cliente, tenant_pronto, chave, roteador
) -> None:
    async def outra() -> None:
        await _gravar(chave, status="autorizada", proxima_tentativa=None)

    roteador.respostas[URL_AN] = _durante(epec_136(), outra)
    assert (await _epec(cliente, tenant_pronto, chave)).status_code == 200
    linha = await _linha(chave)
    assert (linha.status, linha.epec_protocolo) == ("autorizada", "891260000000001")


async def test_recusa_do_epec_grava_e_libera(cliente, tenant_pronto, chave, roteador) -> None:
    roteador.respostas[URL_AN] = _recusa(chave)
    assert (await _epec(cliente, tenant_pronto, chave)).json()["status"] == "epec_recusado"
    roteador.respostas[URL_AN] = epec_136()
    assert (await _epec(cliente, tenant_pronto, chave)).json()["status"] == "pendente"


async def test_o_servico_confere_a_marca_mesmo_sem_a_rota(chave, roteador) -> None:
    """A emissão com tpEmis 4 chama o serviço depois do commit dela: outro pedido pode ter marcado a linha antes."""
    await _gravar(chave, epec_motivo=EPEC_EM_VOO, proxima_tentativa=OUTRO)
    async with obter_sessionmaker()() as sessao:
        linha = (await sessao.scalars(select(DocumentoContingencia))).one()
        documento = await sessao.get(FiscalDocument, linha.fiscal_document_id)
        with pytest.raises(ErroDeCliente, match="nada foi reenviado"):
            await contingencia_nfe.registrar_epec_da_nfe(
                sessao,
                tenant_id=linha.tenant_id,
                ator="teste",
                linha=linha,
                documento=documento,
                certificado=object(),
                transporte=object(),  # type: ignore[arg-type]
            )
    assert roteador.enviados == []
