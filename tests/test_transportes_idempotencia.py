"""`Idempotency-Key` nas rotas v1 de transporte (CT-e, CT-e OS, CT-e Simplificado e MDF-e).

O mesmo mecanismo da NF-e (`app/api/v1/transportes_idempotencia.py`): mesma chave e mesmo corpo devolvem o mesmo
documento (uma linha, um envio, nenhum número novo); outro corpo é `409 IDEMPOTENCIA_CONFLITO`. A chave é opcional nas
rotas que já existiam antes dela (cte, cte-os, mdfe: sem o cabeçalho nada muda) e obrigatória no CT-e Simplificado,
que é novo. Pelas rotas HTTP reais, com PostgreSQL real e transporte falso que conta cada envio.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from sqlalchemy import func, select

from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transportes_repeticao import GERAR, ROTAS, _linhas, _preparar

#: As rotas que já existiam antes da chave (a chave é opcional) e a nova (obrigatória).
ANTIGAS = ("cte", "cte-os", "mdfe")
CHAVE = "chave-de-idempotencia-0001"
OUTRA_CHAVE = "chave-de-idempotencia-0002"


def _cab(tenant_pronto, chave: str | None = CHAVE) -> dict[str, str]:
    cab = dict(tenant_pronto["cabecalho"])
    if chave is not None:
        cab["Idempotency-Key"] = chave
    return cab


def _outro(corpo: dict[str, Any]) -> dict[str, Any]:
    """Mesmo documento (mesma chave de acesso), pedido diferente."""
    novo = {**corpo}
    novo["emitente"] = {**corpo["emitente"], "nome": "OUTRO NOME DO EMITENTE"}
    return novo


async def _faturas(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(Invoice))


# ------------------------------------------------------------------------------------ rotas que emitem


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_emitir_mesma_chave_e_mesmo_corpo_devolve_o_mesmo_documento(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    segunda = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    assert primeira.status_code == 200 and segunda.status_code == 200, segunda.text
    assert segunda.json() == primeira.json()
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1, 1)
    documento = await sessao_db.scalar(select(FiscalDocument))
    fatura = await sessao_db.scalar(select(Invoice))
    assert documento.invoice_id == fatura.id and fatura.payload["chave"] == documento.chave


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_emitir_mesma_chave_com_outro_corpo_e_conflito_sem_enviar(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    conflito = await cliente.post(
        rota.caminho, json=_outro(rota.corpo()), headers=_cab(tenant_pronto)
    )

    assert primeira.status_code == 200 and conflito.status_code == 409, conflito.text
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_emitir_duas_requisicoes_simultaneas_enviam_uma_vez(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    solta = asyncio.Event()

    async def demora() -> None:
        await solta.wait()

    autorizador.demora = demora()
    primeira = asyncio.create_task(
        cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    )
    for _ in range(300):
        if autorizador.chamadas:
            break
        await asyncio.sleep(0.01)
    segunda = asyncio.create_task(
        cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    )
    await asyncio.sleep(0.3)
    solta.set()
    respostas = [await primeira, await segunda]

    assert respostas[0].status_code == 200, respostas[0].text
    # A segunda não espera a rede nem envia: responde que a primeira está em andamento (ou já o documento dela).
    assert respostas[1].status_code in (200, 409), respostas[1].text
    if respostas[1].status_code == 409:
        assert respostas[1].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    else:
        assert respostas[1].json() == respostas[0].json()
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1, 1)
    depois = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    assert depois.status_code == 200 and depois.json() == respostas[0].json()


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_emitir_repeticao_depois_de_queda_nao_reenvia(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    autorizador.cai = True

    caiu = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    repetida = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    assert caiu.status_code == 504 and repetida.status_code == 504, (caiu.text, repetida.text)
    assert rota.chave in repetida.json()["proxima_acao"]
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1, 1)


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_emitir_sem_o_cabecalho_segue_como_antes_nas_rotas_antigas(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    cab = _cab(tenant_pronto, None)

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)
    segunda = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)

    assert primeira.status_code == 200 and segunda.json() == primeira.json()
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1, 0)


async def test_cte_simplificado_exige_o_cabecalho_ao_emitir(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS["cte-simplificado"]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)

    resposta = await cliente.post(
        rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto, None)
    )

    assert resposta.status_code == 422, resposta.text
    assert "Idempotency-Key" in resposta.text
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (0, 0)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_chaves_diferentes_com_a_mesma_chave_de_acesso_nao_duplicam(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """A chave de acesso continua sendo a identidade do documento, com ou sem `Idempotency-Key`."""
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    segunda = await cliente.post(
        rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto, OUTRA_CHAVE)
    )

    assert segunda.status_code == 200 and segunda.json() == primeira.json()
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


def _proibido() -> Any:
    async def chamado(**_k: Any) -> bytes:
        raise AssertionError("o autorizador não pode ser chamado: o documento já está gravado")

    return chamado


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_chave_nova_sobre_documento_gravado_fica_presa_a_ele(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """Codex P2: a chave nova que recebeu o documento já gravado fica gravada com ele. Outro corpo com ela é 409, sem
    transmitir; o mesmo corpo devolve o gravado."""
    rota = ROTAS[nome]
    await _preparar(rota, sessao_db, transporte_falso)
    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    assert primeira.status_code == 200, primeira.text
    transporte_falso["impl"] = _proibido()
    nova = _cab(tenant_pronto, OUTRA_CHAVE)

    gravado = await cliente.post(rota.caminho, json=rota.corpo(), headers=nova)
    conflito = await cliente.post(rota.caminho, json=_outro(rota.corpo()), headers=nova)
    repetido = await cliente.post(rota.caminho, json=rota.corpo(), headers=nova)

    assert gravado.status_code == 200 and gravado.json() == primeira.json(), gravado.text
    assert conflito.status_code == 409, conflito.text
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert repetido.status_code == 200 and repetido.json() == primeira.json(), repetido.text
    assert await _linhas(sessao_db) == 1
    fatura = await sessao_db.scalar(select(Invoice).where(Invoice.idempotency_key == OUTRA_CHAVE))
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert fatura is not None and fatura.payload["chave"] == documento.chave


async def test_a_chave_vale_por_tenant(cliente, tenant_pronto, sessao_db, transporte_falso) -> None:
    rota = ROTAS["cte"]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    outro = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=outro["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    cab_outro = {**outro["cabecalho"], "Idempotency-Key": CHAVE}
    resposta = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab_outro)

    assert resposta.status_code == 200, resposta.text
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (2, 2, 2)


async def test_a_mesma_chave_em_outra_rota_e_conflito(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS["cte"]
    await _preparar(rota, sessao_db, transporte_falso)
    caminho, corpo = GERAR["cte"]
    gerado = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    assert gerado.status_code == 200, gerado.text

    emitido = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    assert emitido.status_code == 409, emitido.text
    assert emitido.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


# ----------------------------------------------------------------------- rotas que só geram (reservam número)


@pytest.mark.parametrize("nome", sorted(GERAR))
async def test_gerar_mesma_chave_e_mesmo_corpo_devolve_o_mesmo_xml_sem_gastar_numero(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    caminho, corpo = GERAR[nome]

    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    segunda = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert primeira.status_code == 200 and segunda.status_code == 200, segunda.text
    assert segunda.content == primeira.content
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)
    # O número não foi gasto de novo: o próximo pedido, com outra chave, sai com o número seguinte.
    seguinte = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto, OUTRA_CHAVE))
    assert seguinte.status_code == 200 and seguinte.content != primeira.content
    assert await _linhas(sessao_db) == 2


@pytest.mark.parametrize("nome", sorted(GERAR))
async def test_gerar_mesma_chave_com_outro_corpo_e_conflito(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    caminho, corpo = GERAR[nome]
    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    conflito = await cliente.post(caminho, json=_outro(corpo()), headers=_cab(tenant_pronto))

    assert primeira.status_code == 200 and conflito.status_code == 409, conflito.text
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert await _linhas(sessao_db) == 1


@pytest.mark.parametrize("nome", sorted(GERAR))
async def test_gerar_duas_requisicoes_simultaneas_gravam_uma_linha(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    caminho, corpo = GERAR[nome]

    respostas = await asyncio.gather(
        *(cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto)) for _ in range(2))
    )

    assert [r.status_code for r in respostas] == [200, 200], [r.text for r in respostas]
    assert respostas[0].content == respostas[1].content
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_gerar_sem_o_cabecalho_segue_como_antes_nas_rotas_antigas(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    caminho, corpo = GERAR[nome]
    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto, None))
    segunda = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto, None))
    assert primeira.status_code == 200 and segunda.status_code == 200
    assert primeira.content != segunda.content
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (2, 0)


async def test_cte_simplificado_exige_o_cabecalho_ao_gerar(
    cliente, tenant_pronto, sessao_db
) -> None:
    caminho, corpo = GERAR["cte-simplificado"]
    resposta = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto, None))
    assert resposta.status_code == 422 and "Idempotency-Key" in resposta.text
    assert await _linhas(sessao_db) == 0


@pytest.mark.parametrize("nome", sorted(GERAR))
async def test_gerar_pedido_recusado_nao_prende_a_chave(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    """Recusa (422) antes de gravar volta o número e a fatura: a mesma chave serve para o pedido corrigido."""
    caminho, corpo = GERAR[nome]
    base = corpo()
    # Certificado de outro CNPJ: o pedido é recusado depois de a fatura da chave ser aberta.
    errado = {**base, "emitente": {**base["emitente"], "cnpj": "11444777000161"}}

    recusado = await cliente.post(caminho, json=errado, headers=_cab(tenant_pronto))
    certo = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert recusado.status_code == 422, recusado.text
    assert certo.status_code == 200, certo.text
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", sorted(GERAR))
async def test_gerar_numero_fora_da_sequencia_devolve_409_e_nao_prende_a_chave(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    """O `rollback` expira `tenant` e a fatura: nada lê atributo deles depois (sem `MissingGreenlet`/500)."""
    caminho, corpo = GERAR[nome]
    fora = {**corpo(), "numero": 7}

    recusado = await cliente.post(caminho, json=fora, headers=_cab(tenant_pronto))
    certo = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert recusado.status_code in (409, 422), recusado.text
    assert certo.status_code == 200, certo.text
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)


# ------------------------------------------------------------- chave que já existe por outro caminho (fatura)


@pytest.mark.parametrize(
    ("tipo", "payload"),
    [
        (
            TipoDocumento.NFE,
            {"hash": "x", "rota": "POST /v1/nfe/emitir"},
        ),  # fatura de outro tipo de documento
        (
            TipoDocumento.CTE,
            {},
        ),  # fatura da mesma chave aberta por outra emissão (sem a marca desta)
    ],
)
async def test_chave_ja_usada_por_outra_emissao_e_conflito(
    tipo, payload, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS["cte"]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    tenant = await sessao_db.scalar(select(Tenant))
    sessao_db.add(
        Invoice(
            tenant_id=tenant.id,
            idempotency_key=CHAVE,
            tipo_documento=tipo,
            valor_servico="0",
            descricao_servico="aberta por outra emissão",
            payload=payload,
        )
    )
    await sessao_db.commit()

    resposta = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (0, 0)


@pytest.mark.parametrize("com_chave_de_acesso_sem_documento", [False, True])
async def test_chave_aberta_sem_documento_vale_o_corpo_desta_vez(
    com_chave_de_acesso_sem_documento, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """A fatura da chave existe e nenhum documento foi gravado (recusa/reserva desfeita): nada foi emitido."""
    rota = ROTAS["cte"]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    tenant = await sessao_db.scalar(select(Tenant))
    payload: dict[str, Any] = {"hash": "de-outro-corpo", "rota": "POST /v1/transportes/cte/emitir"}
    if com_chave_de_acesso_sem_documento:
        payload["chave"] = "0" * 44
    sessao_db.add(
        Invoice(
            tenant_id=tenant.id,
            idempotency_key=CHAVE,
            tipo_documento=TipoDocumento.CTE,
            valor_servico="0",
            descricao_servico="aberta e sem documento",
            payload=payload,
        )
    )
    await sessao_db.commit()

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    segunda = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    outro = await cliente.post(rota.caminho, json=_outro(rota.corpo()), headers=_cab(tenant_pronto))

    assert primeira.status_code == 200 and segunda.json() == primeira.json(), primeira.text
    assert outro.status_code == 409, outro.text  # agora a chave tem documento e o corpo é outro
    assert (autorizador.chamadas, await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1, 1)


@pytest.mark.parametrize("nome", ["cte", "cte-os"])
async def test_gerar_fora_do_leiaute_e_regra_leiaute_e_nao_prende_a_chave(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    """O XSD recusa (espaço nas pontas de `xNome`): 422 `REGRA_LEIAUTE`, número devolvido, chave livre."""
    caminho, corpo = GERAR[nome]
    base = corpo()
    ruim = {**base, "emitente": {**base["emitente"], "nome": " EMITENTE COM ESPACO "}}

    recusado = await cliente.post(caminho, json=ruim, headers=_cab(tenant_pronto))
    certo = await cliente.post(caminho, json=base, headers=_cab(tenant_pronto))

    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
    assert certo.status_code == 200, certo.text
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)


def test_impressao_depende_da_rota_e_do_corpo_e_ignora_campos_nulos() -> None:
    from app.core.idempotencia_corpo import impressao
    from pydantic import BaseModel

    class Corpo(BaseModel):
        a: int
        b: str | None = None

    base = impressao("POST /x", Corpo(a=1))
    assert base == impressao("POST /x", Corpo(a=1, b=None))
    assert base != impressao("POST /y", Corpo(a=1))
    assert base != impressao("POST /x", Corpo(a=2))


async def conferir_idempotencia_offline(
    cliente, tenant_pronto, sessao_db, rota: str, corpo: dict
) -> None:
    """Emissão em contingência off-line (grava e não transmite): a chave também prende o documento.

    Mesma chave e mesmo corpo devolvem o mesmo documento (uma linha); outro corpo é `IDEMPOTENCIA_CONFLITO`, e o
    pedido recusado não troca o que a chave guarda.
    """
    cab = _cab(tenant_pronto)
    primeira = await cliente.post(rota, json=corpo, headers=cab)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["contingencia"]["status"] == "pendente"
    segunda = await cliente.post(rota, json=corpo, headers=cab)
    # A repetição responde pelo gravado (o texto do `motivo` é o da consulta): o mesmo documento, ainda pendente.
    assert segunda.status_code == 200, segunda.text
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert segunda.json()["contingencia"]["status"] == "pendente"

    outro = await cliente.post(rota, json=_outro(corpo), headers=cab)
    assert outro.status_code == 409, outro.text
    assert outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    de_novo = await cliente.post(rota, json=corpo, headers=cab)
    assert de_novo.json()["chave"] == primeira.json()["chave"]  # a chave não trocou de corpo
    assert (await _linhas(sessao_db), await _faturas(sessao_db)) == (1, 1)
    documento = await sessao_db.scalar(select(FiscalDocument))
    fatura = await sessao_db.scalar(select(Invoice))
    assert documento.invoice_id == fatura.id and fatura.payload["chave"] == documento.chave
