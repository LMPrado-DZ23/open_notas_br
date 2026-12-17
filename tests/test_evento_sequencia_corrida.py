"""Dois eventos simultâneos do mesmo tipo: sequência única e nada enviado em dobro.

`registrar` lia o maior `nSeqEvento` e inseria o próximo com a trava na mão durante a rede. Agora a linha nasce reservada
antes do envio, e a trava sai: cartas diferentes usam sequências diferentes sem esperar uma pela outra; o mesmo evento, ou
o outro cancelamento da nota (110111 e 110112 dividem a reserva), recebe 409.

Assinar e transmitir são dublês: o que se prova é a janela entre ler a sequência e confirmar a reserva.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import evento_servico

from tests.test_nfe_eventos_transmissao import CHAVE
from tests.trava_controlada import ate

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
    monkeypatch.setattr(evento_servico, "assinar_evento", lambda xml, cert: xml)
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
    # A prova do retorno tem teste próprio (`tests/test_prova_do_evento.py`); aqui importa quem envia.
    monkeypatch.setattr(evento_servico, "_prova_completa", lambda *a, **k: True)
    return chamadas


def _registrar(sessao, preparado, tipo: str, texto: str):
    return evento_servico.registrar(
        sessao,
        tenant_id=preparado["tenant_id"],
        chave=CHAVE,
        tipo=tipo,
        texto=texto,
        cnpj="11222333000181",
        url="https://exemplo.invalido/ws",
        id_lote="1",
        certificado=object(),
        transporte=object(),
        chave_substituta="5" * 44 if tipo == TP_SUBSTITUICAO else None,
    )


async def _com_o_primeiro_na_rede(monkeypatch, preparado, primeiro, segundo, *, tipo: str):
    """`primeiro` fica na rede; `segundo` roda inteiro, sem esperar a trava; depois o primeiro termina."""
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    chamadas = _dublês(monkeypatch, na_rede, liberar, tipo=tipo)
    fabrica = obter_sessionmaker()
    async with fabrica() as a, fabrica() as b:
        tarefa = asyncio.create_task(_registrar(a, preparado, *primeiro))
        await ate(na_rede, tarefa)
        try:
            resultado: object = await asyncio.wait_for(_registrar(b, preparado, *segundo), 30)
        except ErroDeCliente as exc:
            await b.rollback()  # como a dependência da rota: a recusa solta a trava
            resultado = exc.codigo
        finally:
            liberar.set()
        return await tarefa, resultado, chamadas


async def test_dois_eventos_simultaneos_nao_colidem(preparado, monkeypatch) -> None:
    """Cartas diferentes: a segunda vê a reserva da primeira e usa a sequência seguinte, sem esperar a rede dela."""
    primeiro, segundo, chamadas = await _com_o_primeiro_na_rede(
        monkeypatch,
        preparado,
        (TP_CARTA, "Correcao do endereco do destinatario na nota"),
        (TP_CARTA, "Correcao do numero do pedido do destinatario"),
        tipo=TP_CARTA,
    )
    assert (primeiro.sequencia, segundo.sequencia) == (1, 2)
    assert chamadas["n"] == 2


async def test_a_mesma_carta_ao_mesmo_tempo_sai_uma_vez(preparado, monkeypatch) -> None:
    carta = (TP_CARTA, "Correcao do endereco do destinatario na nota")
    primeiro, segundo, chamadas = await _com_o_primeiro_na_rede(
        monkeypatch, preparado, carta, carta, tipo=TP_CARTA
    )
    assert primeiro.sequencia == 1 and segundo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO
    assert chamadas["n"] == 1


async def test_cancelamento_e_substituicao_dividem_a_reserva_e_o_segundo_nao_sai(
    preparado, monkeypatch
) -> None:
    """110111 na rede e 110112 pedido ao mesmo tempo: nada sai (a NT 2018.004 só admite um cancelamento). Depois do
    desfecho, o 110112 relê a nota já cancelada."""
    texto = "Cancelamento por erro na emissao do documento"
    primeiro, segundo, chamadas = await _com_o_primeiro_na_rede(
        monkeypatch,
        preparado,
        (TP_CANCELAMENTO, texto),
        (TP_SUBSTITUICAO, texto),
        tipo=TP_CANCELAMENTO,
    )
    assert primeiro.registrado and segundo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO
    async with obter_sessionmaker()() as sessao:
        with pytest.raises(evento_servico.DocumentoJaCancelado):
            await _registrar(sessao, preparado, TP_SUBSTITUICAO, texto)
        await sessao.rollback()
        documento = await sessao.get(FiscalDocument, preparado["documento_id"])
        assert documento is not None and documento.codigo_status == "CANCELADA"
    assert chamadas["n"] == 1, "o segundo cancelamento foi transmitido"
