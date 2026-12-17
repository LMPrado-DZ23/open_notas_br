"""Reprodução: dois eventos simultâneos do mesmo tipo colidem na sequência.

`registrar` lê `max(sequencia)` e insere o próximo número sem trava. Duas chamadas simultâneas leem o
mesmo máximo, calculam a mesma sequência e a segunda viola
`uq_nfe_eventos_documento_tipo_sequencia` — 500 no lugar de um evento com sequência 2.

Assinar e transmitir são substituídos por dublês: o que se prova aqui é a janela entre ler o máximo e
commitar o insert. A sequência é provada com a carta de correção (110110), que admite vários eventos; dois
cancelamentos (110111 e 110112) dividem uma trava só, e o segundo não sai (último teste).
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import evento_servico

from tests.test_nfe_eventos_transmissao import CHAVE
from tests.trava_controlada import ate, controlar_trava

TP_CARTA = "110110"
TP_CANCELAMENTO = "110111"
TP_SUBSTITUICAO = "110112"


@pytest.fixture
async def preparado(sessao_db) -> dict:
    tenant = Tenant(
        slug=f"evento-{uuid.uuid4().hex[:8]}",
        nome="Evento LTDA",
        api_key_prefix="even",
        api_key_hash="5" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.flush()
    documento = FiscalDocument(
        tenant_id=tenant.id,
        chave=CHAVE,
        tipo_documento="nfe",
        serie="1",
        numero="1",
        protocolo="135260000000001",
        ambiente="homologacao",
        codigo_status="100",
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    return {"tenant_id": tenant.id, "documento_id": documento.id}


def _dublês(
    monkeypatch, na_rede: asyncio.Event, liberar: asyncio.Event, *, tipo: str = TP_CARTA
) -> dict[str, int]:
    monkeypatch.setattr(evento_servico, "assinar_evento", lambda xml, cert: b"<evento/>")
    monkeypatch.setattr(evento_servico, "montar_env_evento", lambda *a, **k: b"<envEvento/>")
    monkeypatch.setattr(evento_servico, "validar_env_evento", lambda *a, **k: None)
    monkeypatch.setattr(evento_servico, "validar_env_evento_substituicao", lambda *a, **k: None)

    chamadas = {"n": 0}

    async def chamar(self, **kwargs):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            # O primeiro evento segura a trava "na rede" até o teste ver o segundo esperando.
            na_rede.set()
            await liberar.wait()
        return SimpleNamespace(elemento=b"<retEnvEvento/>")

    monkeypatch.setattr(evento_servico.ClienteSefaz, "chamar", chamar)

    def interpretar(_elemento):
        item = SimpleNamespace(
            chave=CHAVE,
            tp_evento=tipo,
            cstat="135",
            motivo="Evento registrado",
            protocolo="135260000000002",
            evento_xml=None,
        )
        return SimpleNamespace(
            cstat="128", motivo="Lote processado", eventos=[item], protocolo=None
        )

    monkeypatch.setattr(evento_servico, "interpretar_retorno", interpretar)
    return chamadas


async def test_dois_eventos_simultaneos_nao_colidem(preparado, monkeypatch) -> None:
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    _dublês(monkeypatch, na_rede, liberar)
    # Sem relógio: o segundo espera a trava sem prazo, e a ordem é imposta por eventos, não por sleep.
    trava = controlar_trava(monkeypatch)
    fabrica = obter_sessionmaker()

    async def registrar_e_commitar(sessao) -> str:
        try:
            await evento_servico.registrar(
                sessao,
                tenant_id=preparado["tenant_id"],
                chave=CHAVE,
                tipo=TP_CARTA,
                texto="Correcao do endereco do destinatario na nota",
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                id_lote="1",
                certificado=object(),
                transporte=object(),
            )
            await sessao.commit()
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return type(exc).__name__

    async with fabrica() as a, fabrica() as b:
        tarefa_a = asyncio.create_task(registrar_e_commitar(a))
        await ate(na_rede, tarefa_a)
        tarefa_b = asyncio.create_task(registrar_e_commitar(b))
        await trava.ate_ficar_ocupada(tarefa_b)
        liberar.set()

        primeiro = await tarefa_a
        segundo = await tarefa_b

    assert primeiro == "ok"
    assert segundo == "ok", f"o segundo evento não foi registrado: {segundo}"


async def test_cancelamento_e_substituicao_dividem_a_trava_e_o_segundo_nao_sai(
    preparado, monkeypatch
) -> None:
    """110111 na rede e 110112 pedido ao mesmo tempo: o 110112 espera a mesma trava, relê a nota já cancelada e
    nada envia (a NT 2018.004 só admite um cancelamento; outro envio seria 573, 594 ou rejeição)."""
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    chamadas = _dublês(monkeypatch, na_rede, liberar, tipo=TP_CANCELAMENTO)
    trava = controlar_trava(monkeypatch)
    fabrica = obter_sessionmaker()

    async def registrar(sessao, tipo: str) -> str:
        try:
            await evento_servico.registrar(
                sessao,
                tenant_id=preparado["tenant_id"],
                chave=CHAVE,
                tipo=tipo,
                texto="Cancelamento por erro na emissao do documento",
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                id_lote="1",
                certificado=object(),
                transporte=object(),
                chave_substituta="5" * 44 if tipo == TP_SUBSTITUICAO else None,
            )
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return type(exc).__name__

    async with fabrica() as a, fabrica() as b:
        tarefa_a = asyncio.create_task(registrar(a, TP_CANCELAMENTO))
        await ate(na_rede, tarefa_a)
        tarefa_b = asyncio.create_task(registrar(b, TP_SUBSTITUICAO))
        await trava.ate_ficar_ocupada(tarefa_b)
        liberar.set()
        primeiro, segundo = await tarefa_a, await tarefa_b

    assert (primeiro, segundo) == ("ok", "DocumentoJaCancelado")
    assert chamadas["n"] == 1, "o segundo cancelamento foi transmitido"
    async with fabrica() as leitura:
        documento = await leitura.get(FiscalDocument, preparado["documento_id"])
        assert documento is not None and documento.codigo_status == "CANCELADA"
