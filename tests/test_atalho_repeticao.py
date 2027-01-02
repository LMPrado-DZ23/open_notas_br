"""Repetir o evento depois de um `504`, com qualquer falha local, nunca diz que a nota não existe.

Vale para os atalhos de todos os parceiros: toda falha num evento cuja fatura pode ter nota sai com `invoice_id`,
`pode_ter_sido_processada` e a ação de repetir o mesmo evento; `422` e `500` só quando é certo que não há nota.
"""

# ruff: noqa: F811 - as fixtures importadas voltam como nome de argumento
from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from app.api.v1 import integracoes
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo, ErroDeCertificadoDeTenant
from app.core.circuit import CircuitoAberto
from app.core.crypto import ErroDeCriptografia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.db.models.tenant import TenantCertificate
from app.nfse import servico, tentativa
from app.nfse.abrasf204.roteamento import CodigoRotaMunicipal, ErroRotaMunicipal
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError

from tests.test_emissoes_ramos import cabecalho, criar_tenant
from tests.test_nfse_substituicao_nacional import sefin, tenant  # noqa: F401 - fixtures

ROTAS = {
    "brizu": ("/v1/integracoes/brizu/atendimentos", "servico"),
    "dz23": ("/v1/integracoes/dz23/vendas", "descricao"),
}

REFERENCIA = {"brizu": "agendamento_id", "dz23": "pedido_id"}

#: As causas locais: o nome, a falha, o status sem nota (o de sempre) e o status com a nota em dúvida e a reserva vencida.
CAUSAS: list[tuple[str, Any, int, int]] = [
    ("sem_certificado", lambda: servico.CertificadoAusente("sem A1"), 422, 504),
    (
        "certificado_vencido",
        lambda: ErroCertificado("vencido", codigo="CERTIFICADO_VENCIDO"),
        422,
        504,
    ),
    ("certificado_ambiguo", lambda: CertificadoAmbiguo("dois A1"), 422, 504),
    ("cofre", lambda: ErroDeCertificadoDeTenant("cofre"), 422, 504),
    ("cadastro", lambda: servico.ConfiguracaoFiscalAusente("sem cadastro"), 422, 504),
    ("recusa_local", lambda: servico.ErroDeEmissao("leiaute desconhecido"), 422, 504),
    (
        "municipio_removido",
        lambda: ErroRotaMunicipal(
            CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO, "sem registro", pendencia="registrar"
        ),
        422,
        504,
    ),
    ("circuito", lambda: CircuitoAberto(30.0), 503, 503),
    ("envelope", lambda: ErroDeCriptografia("chave trocada"), 422, 504),
    ("banco", lambda: OperationalError("SELECT 1", {}, Exception("caiu")), 500, 504),
    ("imprevista", lambda: RuntimeError("bug"), 500, 504),
]


def _evento(parceiro: str, evento_id: str = "rep-1", **extra: Any) -> dict[str, Any]:
    return {"evento_id": evento_id, "valor": 40.0, ROTAS[parceiro][1]: "Corte", **extra}


async def _enviar(cliente, empresa, parceiro: str, corpo: dict[str, Any]):
    return await cliente.post(ROTAS[parceiro][0], json=corpo, headers=cabecalho(empresa))


async def _em_duvida(cliente, empresa, sefin, monkeypatch, parceiro: str) -> str:
    """O primeiro envio fica sem desfecho: `504` e a fatura em `processing`."""

    def cair(_dps: bytes):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu")

    def sem_consulta(_id: str):
        raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora")

    monkeypatch.setattr(sefin, "emitir", cair)
    monkeypatch.setattr(sefin, "consultar_dps", sem_consulta)
    monkeypatch.setattr("app.nfse.factory.SefinMockAdapter", lambda *_a, **_k: sefin)
    caiu = await _enviar(cliente, empresa, parceiro, _evento(parceiro))
    assert caiu.status_code == 504, caiu.text
    return caiu.json()["invoice_id"]


def _marcada(resposta, invoice_id: str, status: int) -> dict[str, Any]:
    assert resposta.status_code == status, resposta.text
    corpo = resposta.json()
    assert corpo["invoice_id"] == invoice_id, corpo
    assert corpo["pode_ter_sido_processada"] is True
    assert corpo["status"] == status
    assert "não emita outra" in corpo["proxima_acao"]
    return corpo


def _falhar(monkeypatch, alvo: str, falha) -> None:
    async def levantar(*_a: Any, **_k: Any) -> Any:
        raise falha()

    monkeypatch.setattr(servico, alvo, levantar)


@pytest.mark.parametrize("parceiro", sorted(ROTAS))
async def test_cada_causa_local_com_a_nota_em_duvida(
    cliente, tenant, sefin, monkeypatch, parceiro
) -> None:
    invoice_id = await _em_duvida(cliente, tenant, sefin, monkeypatch, parceiro)

    # Dentro da reserva: o que falha é a consulta, e a resposta é a de sempre para quem repete, 409.
    for nome, falha, _sem_nota, _vencida in CAUSAS:
        _falhar(monkeypatch, "reconciliar_emissao", falha)
        resposta = await _enviar(cliente, tenant, parceiro, _evento(parceiro))
        corpo = _marcada(resposta, invoice_id, 409)
        assert corpo["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", nome

    # Reserva vencida: a falha é a da retomada, com o código dela.
    monkeypatch.setattr(tentativa, "RESERVA", timedelta(0))
    for nome, falha, sem_nota, esperado in CAUSAS:
        _falhar(monkeypatch, "emitir", falha)
        resposta = await _enviar(cliente, tenant, parceiro, _evento(parceiro))
        corpo = _marcada(resposta, invoice_id, esperado)
        if corpo.get("codigo", "").startswith(("CERTIFICADO_", "NFSE_MUNICIPIO_")):
            assert "Para a repetição passar: " in corpo["proxima_acao"], nome
        # A mesma falha num evento novo, sem nota: o status de sempre e nenhuma marca.
        pedido = _enviar(cliente, tenant, parceiro, _evento(parceiro, f"novo-{nome}"))
        if sem_nota == 500:
            # Sem fatura, a falha segue como sempre: o 500 do app (o cliente de teste a relança).
            with pytest.raises((OperationalError, RuntimeError)):
                await pedido
            continue
        novo = await pedido
        assert novo.status_code == sem_nota, (nome, novo.text)
        assert "invoice_id" not in novo.json(), nome
        assert novo.json().get("codigo") == corpo.get("codigo"), nome


@pytest.mark.parametrize("parceiro", sorted(ROTAS))
async def test_causas_reais_da_repeticao(
    cliente, tenant, sessao_db, sefin, monkeypatch, parceiro
) -> None:
    invoice_id = await _em_duvida(cliente, tenant, sefin, monkeypatch, parceiro)
    campo = ROTAS[parceiro][1]

    async def repetir(**extra: Any):
        return await _enviar(cliente, tenant, parceiro, _evento(parceiro, **extra))

    # Cadastro do cliente mudou no parceiro.
    conflito = _marcada(await repetir(**{campo: "Outro"}), invoice_id, 409)
    assert conflito["codigo"] == "IDEMPOTENCIA_CONFLITO"
    # Evento que deixou de passar na conferência do atalho: 422 num evento novo, nunca neste.
    _marcada(await repetir(valor=0), invoice_id, 504)
    _marcada(await repetir(ambiente="outro"), invoice_id, 504)
    _marcada(await repetir(dps={}), invoice_id, 504)
    invalido = await _enviar(cliente, tenant, parceiro, _evento(parceiro, "novo-1", valor=0))
    assert invalido.status_code == 422 and "invoice_id" not in invalido.json()

    await sessao_db.execute(
        delete(TenantCertificate).where(TenantCertificate.tenant_id == uuid.UUID(tenant["id"]))
    )
    await sessao_db.commit()
    # Na reserva o dublê responde a consulta sem certificado: segue sem desfecho.
    _marcada(await repetir(), invoice_id, 504)
    monkeypatch.setattr(tentativa, "RESERVA", timedelta(0))
    _marcada(await repetir(), invoice_id, 504)
    assert await sessao_db.scalar(select(func.count(Invoice.id))) == 1


async def test_quem_nao_e_da_empresa_nao_ve_a_fatura(cliente, tenant, sefin, monkeypatch) -> None:
    await _em_duvida(cliente, tenant, sefin, monkeypatch, "brizu")
    outra = await criar_tenant(cliente, "terceiro")

    sem_chave = await cliente.post(ROTAS["brizu"][0], json=_evento("brizu", valor=0))
    alheia = await _enviar(cliente, outra, "brizu", _evento("brizu", valor=0))

    assert sem_chave.status_code == 401 and "invoice_id" not in sem_chave.text
    assert alheia.status_code == 422 and "invoice_id" not in alheia.text


@pytest.mark.parametrize("situacao", [StatusFatura.AUTORIZADA, StatusFatura.CANCELADA])
async def test_nota_ja_existente_nunca_responde_422(cliente, tenant, sessao_db, situacao) -> None:
    emitida = await _enviar(cliente, tenant, "brizu", _evento("brizu"))
    assert emitida.status_code == 201, emitida.text
    await sessao_db.execute(update(Invoice).values(status=situacao))
    await sessao_db.commit()

    corpo = (await _enviar(cliente, tenant, "brizu", _evento("brizu", valor=0))).json()

    assert corpo["status"] == 409 and corpo["invoice_id"] == emitida.json()["invoice_id"]
    assert "já existe" in corpo["proxima_acao"]

    # Conteúdo diferente: conflito sem o número da outra nota, e sem mandar usar chave nova para a mesma venda.
    conflito = (await _enviar(cliente, tenant, "brizu", _evento("brizu", valor=99))).json()
    assert conflito["codigo"] == "IDEMPOTENCIA_CONFLITO" and "invoice_id" not in conflito
    assert conflito["proxima_acao"] == integracoes.CONFLITO_COM_NOTA


async def test_falha_que_nao_nega_a_nota_sai_como_sempre(cliente, tenant, monkeypatch) -> None:
    assert (await _enviar(cliente, tenant, "brizu", _evento("brizu"))).status_code == 201

    async def aberto(*_a: Any, **_k: Any) -> Any:
        raise CircuitoAberto(30.0)

    monkeypatch.setattr(integracoes, "travar", aberto)
    resposta = await _enviar(cliente, tenant, "brizu", _evento("brizu"))

    assert resposta.status_code == 503 and "invoice_id" not in resposta.json()
    assert resposta.headers["retry-after"] == "30"


async def test_sem_banco_para_conferir_vale_o_que_ja_tinha_sido_visto(
    cliente, tenant, sefin, monkeypatch
) -> None:
    invoice_id = await _em_duvida(cliente, tenant, sefin, monkeypatch, "brizu")
    monkeypatch.setattr(tentativa, "RESERVA", timedelta(0))
    _falhar(monkeypatch, "emitir", lambda: RuntimeError("bug"))

    async def fora(*_a: Any, **_k: Any) -> Any:
        raise OperationalError("SELECT 1", {}, Exception("caiu"))

    monkeypatch.setattr(integracoes, "_nota_do_evento", fora)

    _marcada(await _enviar(cliente, tenant, "brizu", _evento("brizu")), invoice_id, 504)
    novo = await _enviar(cliente, tenant, "brizu", _evento("brizu", "nunca-visto", valor=0))
    assert novo.status_code == 422


@pytest.mark.parametrize("parceiro", sorted(ROTAS))
async def test_evento_de_antes_do_ambiente_devolve_a_nota_que_existe(
    cliente, tenant, sessao_db, parceiro
) -> None:
    """Quem já mandava `producao` recebeu nota de homologação; o reenvio devolve essa nota, sem emitir outra."""
    emitida = await _enviar(cliente, tenant, parceiro, _evento(parceiro))
    assert emitida.status_code == 201, emitida.text
    fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
    fatura.payload = {**fatura.payload, "ambiente": "producao"}
    await sessao_db.commit()

    reenvio = await _enviar(cliente, tenant, parceiro, _evento(parceiro, ambiente="producao"))

    assert reenvio.status_code == 200, reenvio.text
    assert reenvio.json()["invoice_id"] == emitida.json()["invoice_id"]
    assert reenvio.json()["ambiente"] == "homologacao", "o pedido diz produção; a nota é de teste"


async def test_mesmo_evento_que_trocou_para_producao_continua_conflito(cliente, tenant) -> None:
    assert (await _enviar(cliente, tenant, "brizu", _evento("brizu"))).status_code == 201

    trocado = await _enviar(cliente, tenant, "brizu", _evento("brizu", ambiente="producao"))

    assert trocado.status_code == 409 and trocado.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


#: Cada campo do pedido com o que não cabe nele. `DESCRICAO` e `REFERENCIA` viram o nome do campo do parceiro.
FORA_DA_FAIXA: list[dict[str, Any]] = [
    {"evento_id": "e" * 200},
    {"evento_id": 7},
    {"valor": "NaN"},
    {"valor": float("nan")},
    {"valor": "Infinity"},
    {"valor": 1e30},
    {"valor": "1e999999999"},
    {"valor": "9999999999999.999"},
    {"valor": 10**40},
    {"DESCRICAO": 7},
    {"DESCRICAO": "d" * 5000},
    {"competencia": 202701},
    {"data_competencia": 20270101},
    {"data_competencia": "9999-12-31"},
    {"ambiente": ["producao"]},
    {"cliente": "fulano"},
    {"cliente": {"nome": "n" * 900}},
    {"cliente": {"documento": "1" * 40}},
    {"cliente": {"email": "a" * 300}},
    {"cliente": {"nome": {"x": 1}}},
    {"REFERENCIA": "r" * 400},
    {"extra": float("inf")},
]


@pytest.mark.parametrize("parceiro", sorted(ROTAS))
async def test_campo_fora_da_faixa_e_recusa_e_nunca_erro_interno(
    cliente, tenant, sessao_db, parceiro
) -> None:
    nomes = {"DESCRICAO": ROTAS[parceiro][1], "REFERENCIA": REFERENCIA[parceiro]}
    for indice, mudanca in enumerate(FORA_DA_FAIXA):
        corpo = _evento(parceiro, f"faixa-{indice}")
        corpo.update({nomes.get(chave, chave): valor for chave, valor in mudanca.items()})
        # `json.dumps` daqui escreve `NaN` e `Infinity`, que o leitor da API aceita.
        resposta = await cliente.post(
            ROTAS[parceiro][0],
            content=json.dumps(corpo),
            headers={**cabecalho(tenant), "Content-Type": "application/json"},
        )
        assert resposta.status_code == 422, (mudanca.keys(), str(mudanca)[:80], resposta.text[:300])
    assert await sessao_db.scalar(select(func.count(Invoice.id))) == 0
