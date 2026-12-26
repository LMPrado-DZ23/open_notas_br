"""Propriedades que só o banco real prova: numeração e idempotência sob concorrência, e cursor forjado na rota.

Cada exemplo gera um **plano** de requisições simultâneas e o executa com `asyncio.gather`, cada uma no próprio
contexto de banco. O que vale para todo plano gerado:

- **numeração** (`app.nfe.numeracao.reservar`): por série, os números das transações que fizeram commit são
  exatamente `1..C`, sem repetir e sem lacuna, qualquer que seja a mistura de commits e rollbacks; o próximo
  número é `C + 1`;
- **idempotência** (`POST /v1/emissoes` com `Idempotency-Key`): por chave há **um** documento; uma resposta
  cria (201), as repetições com o mesmo corpo devolvem o mesmo documento (200) e as com outro corpo recebem
  409, nunca 5xx nem exceção. O 409 retentável de trava ocupada é repetido até resolver, como o cliente faz;
- **cursor forjado** (`GET /v1/nfe/documentos` e `GET /v2/recebidos`): qualquer texto no `cursor` dá 200 ou
  422, nunca 500.
"""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections import defaultdict

from app.db.models.invoice import Invoice
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.session import obter_sessionmaker
from app.nfe import numeracao
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import func, select

from tests.propriedades import BANCO
from tests.test_idempotencia_concorrencia import CORPO, pronto  # noqa: F401 - fixture
from tests.test_numeracao_nfe import CNPJ, _tenant

PLANO_NUMERACAO = st.lists(
    st.tuples(st.integers(1, 3), st.booleans()),  # (série, faz commit?)
    min_size=1,
    max_size=8,
)


@BANCO
@given(plano=PLANO_NUMERACAO)
async def test_numeracao_sem_repetir_nem_pular_em_todo_plano(
    sessao_db, plano: list[tuple[int, bool]]
) -> None:
    tenant_id = await _tenant(sessao_db)
    fabrica = obter_sessionmaker()

    async def reservar(serie: int, commit: bool) -> tuple[int, int, bool]:
        async with fabrica() as sessao:
            numero = await numeracao.reservar(
                sessao, tenant_id, emitente=CNPJ, ambiente="2", serie=serie
            )
            await (sessao.commit() if commit else sessao.rollback())
            return serie, numero, commit

    resultados = await asyncio.gather(*(reservar(s, c) for s, c in plano))

    confirmados: dict[int, list[int]] = defaultdict(list)
    for serie, numero, commit in resultados:
        if commit:
            confirmados[serie].append(numero)
    for serie in {s for s, _ in plano}:
        numeros = sorted(confirmados[serie])
        assert numeros == list(range(1, len(numeros) + 1)), (serie, resultados)
        async with fabrica() as sessao:
            assert (
                await numeracao.proximo(sessao, tenant_id, emitente=CNPJ, ambiente="2", serie=serie)
                == len(numeros) + 1
            )
    async with fabrica() as sessao:
        linhas = await sessao.scalar(
            select(func.count())
            .select_from(NumeracaoIdentidade)
            .where(NumeracaoIdentidade.tenant_id == tenant_id)
        )
    assert linhas == len({s for s, c in plano if c})


CORPOS = (CORPO, {**CORPO, "valor": "99.00", "descricao": "Outro servico, mesmo pedido"})
PLANO_IDEMPOTENCIA = st.lists(
    st.tuples(st.integers(0, 1), st.integers(0, 1)),  # (chave, corpo)
    min_size=2,
    max_size=4,
)


def _trava_ocupada(resposta) -> bool:
    """O 409 retentável da trava ocupada. O 409 de corpo divergente do `/v1/emissoes` não traz `codigo`."""
    if resposta.status_code != 409:
        return False
    corpo = resposta.json()
    return corpo.get("codigo") == "IDEMPOTENCIA_EM_ANDAMENTO" and corpo.get("retryable") is True


@BANCO
@given(plano=PLANO_IDEMPOTENCIA)
@example(plano=[(0, 0), (0, 0)])
@example(plano=[(0, 0), (0, 1)])
async def test_idempotencia_um_documento_por_chave_em_todo_plano(
    cliente,
    pronto,  # noqa: F811 - fixture importada
    sessao_db,
    plano: list[tuple[int, int]],
) -> None:
    prefixo = uuid.uuid4().hex[:12]
    chaves = [f"prop-{prefixo}-{i}" for i in range(2)]

    async def pedir(chave: int, corpo: int):
        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": chaves[chave]}
        resposta = await cliente.post("/v1/emissoes", json=CORPOS[corpo], headers=cabecalho)
        while _trava_ocupada(resposta):
            resposta = await cliente.post("/v1/emissoes", json=CORPOS[corpo], headers=cabecalho)
        return resposta

    respostas = await asyncio.gather(*(pedir(k, c) for k, c in plano), return_exceptions=True)
    assert not [r for r in respostas if isinstance(r, BaseException)], respostas

    for indice, chave in enumerate(chaves):
        do_plano = [(c, r) for (k, c), r in zip(plano, respostas, strict=True) if k == indice]
        if not do_plano:
            continue
        criadas = [(c, r) for c, r in do_plano if r.status_code == 201]
        assert len(criadas) == 1, [r.status_code for _, r in do_plano]
        corpo_criado, criada = criadas[0]
        for corpo, resposta in do_plano:
            if resposta is criada:
                continue
            if corpo == corpo_criado:
                assert resposta.status_code == 200, resposta.text
                assert resposta.json()["invoice_id"] == criada.json()["invoice_id"]
            else:
                assert resposta.status_code == 409, resposta.text
                assert "corpo diferente" in resposta.json()["detail"], resposta.text
        total = await sessao_db.scalar(
            select(func.count()).select_from(Invoice).where(Invoice.idempotency_key == chave)
        )
        assert total == 1


def _b64(texto: str) -> str:
    return base64.urlsafe_b64encode(texto.encode()).decode()


CURSOR = st.one_of(
    st.text(max_size=60),
    st.text(max_size=60).map(_b64),
    st.builds(lambda d, u: _b64(f"{d.isoformat()}|{u}"), st.datetimes(), st.uuids()),
    st.builds(lambda n, u: _b64(f"{n}:{u}").rstrip("="), st.text(max_size=16), st.uuids()),
)


@BANCO
@given(cursor=CURSOR)
@example(cursor=_b64("2026-01-01T00:00:00|00000000-0000-0000-0000-000000000001"))
@example(cursor=_b64("0001-01-01T00:00:00+14:00|00000000-0000-0000-0000-000000000001"))
async def test_cursor_forjado_nunca_da_500(cliente, tenant_pronto, cursor: str) -> None:
    for rota in ("/v1/nfe/documentos", "/v2/recebidos"):
        resposta = await cliente.get(
            rota, params={"cursor": cursor}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code in (200, 422), (rota, cursor, resposta.text)
