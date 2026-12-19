"""ONB-060: rotação do segredo de webhook com janela de dois segredos válidos (72 h).

Sem relógio real: o momento da rotação e o da entrega vêm de `service._agora`, substituído no teste.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import assinatura, standard
from app.webhooks import service as webhooks
from sqlalchemy import select

ROTACAO = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def relogio(monkeypatch):
    estado = {"agora": ROTACAO - timedelta(days=1)}
    monkeypatch.setattr(webhooks, "_agora", lambda: estado["agora"])

    async def dns_publico(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "_resolver_dns", dns_publico)
    return estado


async def _configurar(cliente, tenant, *, rotacionar: bool) -> str:
    resposta = await cliente.post(
        "/v1/me/webhook",
        json={"url": "https://erp.example.com/webhook", "rotacionar_segredo": rotacionar},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code in (200, 201), resposta.text
    return resposta.json()["segredo"]


async def _entregar(sessao_db, tenant_id) -> httpx.Request:
    tenant = await sessao_db.get(Tenant, tenant_id)
    entrega = await webhooks.enfileirar(
        sessao_db, tenant, tipo_evento="documento.estado_alterado", payload={"estado": "x"}
    )
    recebidos: list[httpx.Request] = []

    def receptor(requisicao: httpx.Request) -> httpx.Response:
        recebidos.append(requisicao)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http:
        await webhooks.entregar(sessao_db, entrega, cliente=http)
    await sessao_db.commit()
    return recebidos[0]


def _aceita(segredo_hex: str, requisicao: httpx.Request, momento: datetime) -> dict[str, bool]:
    """Os dois verificadores, o legado (`X-Notasbr-Signature`) e o padrão (`webhook-signature`)."""
    segredo = segredo_hex.encode()
    corpo = requisicao.content
    t = int(requisicao.headers["webhook-timestamp"])
    legado = requisicao.headers["X-Notasbr-Signature"]
    t_legado = int(legado.split(",", 1)[0].removeprefix("t="))
    resultado = {}
    try:
        assinatura.verificar(segredo, corpo, legado, agora=t_legado)
        resultado["legado"] = True
    except assinatura.AssinaturaInvalida:
        resultado["legado"] = False
    try:
        standard.verificar(
            standard.de_bytes(segredo),
            corpo,
            entrega_id=requisicao.headers["webhook-id"],
            timestamp=t,
            assinatura=requisicao.headers["webhook-signature"],
            agora=t,
        )
        resultado["padrao"] = True
    except standard.AssinaturaInvalida:
        resultado["padrao"] = False
    return resultado


async def test_rotacao_mantem_os_dois_segredos_por_72_horas(
    cliente, tenant_pronto, sessao_db, relogio
):
    import uuid

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    antigo = await _configurar(cliente, tenant_pronto, rotacionar=False)
    relogio["agora"] = ROTACAO
    novo = await _configurar(cliente, tenant_pronto, rotacionar=True)
    assert novo != antigo

    # Dentro da janela: os dois segredos verificam, nos dois cabeçalhos.
    relogio["agora"] = ROTACAO + timedelta(hours=71, minutes=59)
    dentro = await _entregar(sessao_db, tenant_id)
    assert _aceita(antigo, dentro, relogio["agora"]) == {"legado": True, "padrao": True}
    assert _aceita(novo, dentro, relogio["agora"]) == {"legado": True, "padrao": True}
    assert dentro.headers["X-Notasbr-Signature"].count("v1=") == 2
    # O atual vem por último: leitor que guarda só o último `v1` funciona com o segredo novo.
    ultimo = dentro.headers["X-Notasbr-Signature"].rsplit("v1=", 1)[1]
    t = int(dentro.headers["X-Notasbr-Signature"].split(",", 1)[0].removeprefix("t="))
    assert ultimo == assinatura.assinar(novo.encode(), dentro.content, timestamp=t)

    # Passadas 72 h, só o novo.
    relogio["agora"] = ROTACAO + timedelta(hours=72)
    fora = await _entregar(sessao_db, tenant_id)
    assert _aceita(antigo, fora, relogio["agora"]) == {"legado": False, "padrao": False}
    assert _aceita(novo, fora, relogio["agora"]) == {"legado": True, "padrao": True}
    assert fora.headers["X-Notasbr-Signature"].count("v1=") == 1


async def test_confirmar_a_troca_encerra_a_janela_antes(cliente, tenant_pronto, sessao_db, relogio):
    import uuid

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    antigo = await _configurar(cliente, tenant_pronto, rotacionar=False)
    sem_rotacao = await cliente.post(
        "/v1/me/webhook/confirmar-rotacao", headers=tenant_pronto["cabecalho"]
    )
    assert sem_rotacao.json()["confirmada"] is False
    relogio["agora"] = ROTACAO
    novo = await _configurar(cliente, tenant_pronto, rotacionar=True)

    confirmada = await cliente.post(
        "/v1/me/webhook/confirmar-rotacao", headers=tenant_pronto["cabecalho"]
    )

    assert confirmada.status_code == 200 and confirmada.json()["confirmada"] is True
    relogio["agora"] = ROTACAO + timedelta(hours=1)
    requisicao = await _entregar(sessao_db, tenant_id)
    assert _aceita(antigo, requisicao, relogio["agora"]) == {"legado": False, "padrao": False}
    assert _aceita(novo, requisicao, relogio["agora"]) == {"legado": True, "padrao": True}
    # Nada do segredo na resposta nem no corpo entregue.
    assert novo not in confirmada.text and novo not in json.dumps(dict(requisicao.headers))


async def test_primeira_configuracao_nao_abre_janela(cliente, tenant_pronto, sessao_db, relogio):
    import uuid

    await _configurar(cliente, tenant_pronto, rotacionar=False)
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    assert tenant.webhook_secret_anterior_selado is None
    assert len(webhooks.obter_segredos(tenant, agora=ROTACAO)) == 1


async def test_tenant_sem_segredo_nao_tem_segredo_valido(sessao_db, tenant_id):
    tenant = await sessao_db.get(Tenant, tenant_id)
    assert webhooks.obter_segredos(tenant) == ()
    entregas = (await sessao_db.scalars(select(WebhookDelivery))).all()
    assert entregas == []


def test_cabecalho_legado_aceita_qualquer_v1_e_recusa_sem_nenhum():
    corpo = b"{}"
    cab = assinatura.cabecalhos((b"a", b"b"), corpo, evento="x", entrega_id="1", timestamp=100)
    valor = cab[assinatura.CABECALHO_ASSINATURA]
    assinatura.verificar(b"a", corpo, valor, agora=100)
    assinatura.verificar(b"b", corpo, valor, agora=100)
    with pytest.raises(assinatura.AssinaturaInvalida):
        assinatura.verificar(b"c", corpo, valor, agora=100)
    with pytest.raises(assinatura.AssinaturaInvalida):
        assinatura.verificar(b"a", corpo, "t=100", agora=100)


async def test_segredo_anterior_ilegivel_nao_derruba_a_entrega(
    cliente, tenant_pronto, sessao_db, relogio, caplog
):
    """Contraprova DeepSeek [ALTO]: anterior indecifrável na janela → assina com o atual e registra no log."""
    import logging
    import uuid

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _configurar(cliente, tenant_pronto, rotacionar=False)
    relogio["agora"] = ROTACAO
    novo = await _configurar(cliente, tenant_pronto, rotacionar=True)
    tenant = await sessao_db.get(Tenant, tenant_id)
    tenant.webhook_secret_anterior_selado = b"lixo-que-nao-abre"
    await sessao_db.commit()
    caplog.set_level(logging.WARNING)

    relogio["agora"] = ROTACAO + timedelta(hours=1)
    requisicao = await _entregar(sessao_db, tenant_id)

    assert _aceita(novo, requisicao, relogio["agora"]) == {"legado": True, "padrao": True}
    assert requisicao.headers["X-Notasbr-Signature"].count("v1=") == 1
    assert "webhook_segredo_anterior_ilegivel" in caplog.text
    entrega = await sessao_db.scalar(
        select(WebhookDelivery).order_by(WebhookDelivery.created_at.desc())
    )
    assert entrega.status.value == "delivered"


@pytest.mark.parametrize("sinal", [1, -1])
def test_tolerancia_do_relogio_e_de_cinco_minutos_exatos(sinal: int) -> None:
    """O prazo está no contrato do webhook: 300 s passam e 301 s não, para trás e para a frente, nos dois formatos."""
    corpo, agora = b"{}", 1_800_000_000
    segredo = standard.PREFIXO + "c2VncmVkby1kZS10ZXN0ZQ=="

    def conferir(momento: int) -> None:
        cabecalho = assinatura.cabecalhos(
            b"s", corpo, evento="e", entrega_id="i", timestamp=momento
        )
        assinatura.verificar(b"s", corpo, cabecalho[assinatura.CABECALHO_ASSINATURA], agora=agora)

    def conferir_padrao(momento: int) -> None:
        assinada = standard.assinar(segredo, corpo, entrega_id="i", timestamp=momento)
        standard.verificar(
            segredo, corpo, entrega_id="i", timestamp=momento, assinatura=assinada, agora=agora
        )

    for chamada, erro in (
        (conferir, assinatura.AssinaturaInvalida),
        (conferir_padrao, standard.AssinaturaInvalida),
    ):
        chamada(agora + sinal * 300)
        with pytest.raises(erro, match="replay"):
            chamada(agora + sinal * 301)
