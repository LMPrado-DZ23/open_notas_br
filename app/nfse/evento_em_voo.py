"""Pedido de evento de NFS-e "em voo": o que o cancelamento e os eventos do catálogo têm em comum.

O mesmo desenho da emissão (`app/nfse/tentativa.py`), sem coluna nova. `Passos` diz com que nomes cada série grava a
trilha (`cancelamento_*` ou `evento_<código>_*`):

- **antes da rede**, com a fatura travada, o passo `iniciado` guarda o pedido assinado e a sequência reservada; o commit
  confirma e solta as travas. Se o processo cair depois de o autorizador aceitar, sobra o registro do pedido;
- **enquanto ele vale** (`RESERVA`), outro pedido da mesma série recebe `IDEMPOTENCIA_EM_ANDAMENTO`, e nada é enviado;
- **sem desfecho conhecido** (vencido, ou encerrado em dúvida), o pedido seguinte consulta o autorizador antes de enviar,
  na mesma sequência, e só manda de novo se ele afirmar que o evento não existe;
- **depois da rede**, a fatura é relida com trava. O `id` do passo é a identidade do dono: só ele grava falha.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from lxml import etree
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.xml_seguro import XmlComDtd, ler_xml_externo
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse.adapter import RespostaEvento, SefinAdapter
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.executor import em_thread
from app.nfse.tentativa import RESERVA


@dataclass(frozen=True, slots=True)
class Passos:
    """Os nomes de uma série de pedidos na trilha da fatura (`invoice_events.tipo`) e nas mensagens."""

    iniciado: str
    falhou: str
    registrado: str
    #: "o cancelamento", "o evento 202201".
    assunto: str
    #: A série muda o status da nota e só cabe uma vez: com a fatura já cancelada não há o que pedir.
    cancela: bool = False


def do_evento(codigo: str) -> Passos:
    tipo = f"evento_{codigo}"
    return Passos(f"{tipo}_iniciado", f"{tipo}_falhou", tipo, f"o evento {codigo}")


@dataclass(frozen=True, slots=True)
class EmVoo:
    """O pedido gravado por esta requisição."""

    evento_id: uuid.UUID
    #: Houve um pedido anterior sem desfecho conhecido: o evento já pode existir lá fora.
    consultar_antes: bool
    #: Reservada por esta requisição: a seguinte à última registrada.
    sequencia: int = 1


async def _ultimo(
    sessao: AsyncSession, invoice_id: uuid.UUID, passos: Passos
) -> tuple[InvoiceEvent, bool] | None:
    """O último passo da série e se ele está dentro da reserva, pelo relógio do banco."""
    linha = (
        await sessao.execute(
            select(InvoiceEvent, InvoiceEvent.created_at > func.now() - RESERVA)
            .where(
                InvoiceEvent.invoice_id == invoice_id,
                InvoiceEvent.tipo.in_((passos.iniciado, passos.falhou, passos.registrado)),
            )
            .order_by(InvoiceEvent.created_at.desc(), InvoiceEvent.id)
            .limit(1)
        )
    ).first()
    return None if linha is None else (linha[0], bool(linha[1]))


async def travar(sessao: AsyncSession, tenant: Tenant, invoice_id: uuid.UUID) -> Invoice:
    fatura: Invoice = (
        await sessao.scalars(
            select(Invoice)
            .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return fatura


async def registrada(
    sessao: AsyncSession, invoice_id: uuid.UUID, passos: Passos, sequencia: int | None = None
) -> InvoiceEvent | None:
    """A linha do evento registrado na `sequencia`; sem ela, a da última."""
    consulta = select(InvoiceEvent).where(
        InvoiceEvent.invoice_id == invoice_id,
        InvoiceEvent.tipo == passos.registrado,
        InvoiceEvent.status == "registrado",
    )
    if sequencia is not None:
        consulta = consulta.where(InvoiceEvent.sequencia == sequencia)
    linha: InvoiceEvent | None = await sessao.scalar(
        consulta.order_by(InvoiceEvent.sequencia.desc()).limit(1)
    )
    return linha


async def iniciar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    passos: Passos,
    requisicao: dict[str, Any],
    xml: bytes,
) -> EmVoo | None:
    """Grava o pedido em voo e **confirma**. `None`: outra requisição cancelou a nota enquanto esta se preparava."""
    invoice = await travar(sessao, tenant, invoice.id)
    if passos.cancela and invoice.status is StatusFatura.CANCELADA:
        return None
    ultimo = await _ultimo(sessao, invoice.id, passos)
    consultar_antes = False
    if ultimo is not None:
        anterior, recente = ultimo
        if anterior.tipo == passos.iniciado and recente:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=(
                    f"{passos.assunto} desta nota já foi enviado por outra requisição e a resposta ainda não chegou; nada "
                    "foi reenviado. Repita o pedido em alguns minutos para ver o desfecho"
                ),
            )
        consultar_antes = anterior.tipo == passos.iniciado or (
            anterior.tipo == passos.falhou
            and (anterior.resposta or {}).get("tipo") == TipoErroFiscal.AMBIGUO.value
        )
    ultima = None if passos.cancela else await registrada(sessao, invoice.id, passos)
    sequencia = 1 if ultima is None else ultima.sequencia + 1
    evento = InvoiceEvent(
        tenant_id=tenant.id,
        invoice_id=invoice.id,
        tipo=passos.iniciado,
        sequencia=sequencia,
        status="enviando",
        mensagem=f"pedido gravado antes do envio: {passos.assunto}",
        requisicao=requisicao,
        xml_evento=xml.decode("utf-8"),
        created_at=func.clock_timestamp(),
    )
    sessao.add(evento)
    await sessao.commit()
    return EmVoo(evento_id=evento.id, consultar_antes=consultar_antes, sequencia=sequencia)


async def depois_da_rede(
    sessao: AsyncSession, tenant: Tenant, invoice_id: uuid.UUID, em_voo: EmVoo, *, passos: Passos
) -> tuple[Invoice, bool]:
    """A fatura relida com trava e se o pedido desta requisição ainda é o último."""
    invoice = await travar(sessao, tenant, invoice_id)
    ultimo = await _ultimo(sessao, invoice_id, passos)
    return invoice, ultimo is not None and ultimo[0].id == em_voo.evento_id


def concluido_por_outra(passos: Passos) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe=(
            f"outra requisição retomou {passos.assunto} desta nota enquanto esta aguardava o autorizador; repita o pedido "
            "para ver o desfecho"
        ),
        # Ao contrário do 409 de `iniciar`, aqui o pedido desta requisição saiu.
        pode_ter_sido_processada=True,
    )


def campos_do_evento(xml: bytes, codigo: str) -> dict[str, str] | None:
    """Os campos que a SEFIN registrou no grupo do tipo (`e202205`...), sem o `xDesc`, que é do catálogo.

    `None`: o XML não tem o grupo deste tipo, ou não é legível; não prova o evento.
    """
    try:
        grupo = next(ler_xml_externo(xml).iter(f"{{*}}e{codigo}"), None)
    except (etree.XMLSyntaxError, XmlComDtd):
        return None
    if grupo is None:
        return None
    return {
        etree.QName(no).localname: (no.text or "").strip()
        for no in grupo.iterchildren(tag=etree.Element)
        if etree.QName(no).localname != "xDesc"
    }


async def consultar(
    cliente: SefinAdapter, chave: str, *, codigo: str, sequencia: int, passos: Passos
) -> RespostaEvento | None:
    """O evento que a SEFIN registrou; `None` se ela diz que não existe (404). `ErroSefin` não diz nada.

    Fora do cancelamento, o XML tem de trazer o grupo do tipo: é dele que saem os campos que dizem de qual pedido ele é.
    """
    xml = await em_thread(cliente.consultar_evento, chave, codigo, sequencia)
    if not xml:
        return None
    if not passos.cancela and campos_do_evento(xml, codigo) is None:
        raise ErroSefin(
            TipoErroFiscal.RESPOSTA_INVALIDA, f"a SEFIN devolveu um XML que não é d{passos.assunto}"
        )
    return RespostaEvento(evento_xml=xml, da_consulta=True)


async def pedir_a_sefin(
    cliente: SefinAdapter,
    chave: str,
    assinado: bytes,
    *,
    codigo: str,
    passos: Passos,
    em_voo: EmVoo,
    operacao: str | None = None,
) -> tuple[RespostaEvento | None, ErroSefin | None]:
    """Toda a rede do pedido, sem trava nenhuma: `(evento registrado ou None, erro ou None)`.

    Com pedido anterior sem desfecho, a SEFIN é consultada antes. Só o 404 do evento libera um novo envio: consulta que
    falhou não prova nada, e o erro devolvido é ambíguo, para o próximo pedido consultar de novo.
    """
    from app.nfse.servico import como_ambiguo, sem_veredito_da_sefin

    async def existente() -> RespostaEvento | None:
        return await consultar(
            cliente, chave, codigo=codigo, sequencia=em_voo.sequencia, passos=passos
        )

    if em_voo.consultar_antes:
        try:
            achado = await existente()
        except ErroSefin as erro:
            return None, ErroSefin(
                TipoErroFiscal.AMBIGUO,
                f"{passos.assunto} anterior ficou sem desfecho e a consulta não respondeu; nada foi reenviado",
                erro.mensagens,
                http_status=erro.http_status,
                ambiente=erro.ambiente,
            )
        if achado is not None:
            return achado, None
    nome = {} if operacao is None else {"operacao": operacao}
    try:
        return await em_thread(cliente.registrar_evento, chave, assinado, **nome), None
    except ErroSefin as falha:
        # A conexão caiu depois do envio, ou a resposta não diz o que houve: o evento pode estar registrado. Depois de
        # um pedido sem desfecho, a recusa também é conferida: pode ser a de evento que já existe.
        sem_veredito = sem_veredito_da_sefin(falha)
        if not (sem_veredito or em_voo.consultar_antes):
            return None, falha
        try:
            achado = await existente()
            return achado, como_ambiguo(falha) if sem_veredito else falha
        except ErroSefin:
            return None, como_ambiguo(falha)


async def registrar_falha(
    sessao: AsyncSession,
    invoice: Invoice,
    erro: ErroSefin,
    *,
    passos: Passos,
    sequencia: int = 1,
    fiscal_document_id: uuid.UUID | None = None,
) -> None:
    """Preserva a tentativa que falhou, sem mudar o status da nota."""
    sessao.add(
        InvoiceEvent(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            fiscal_document_id=fiscal_document_id,
            tipo=passos.falhou,
            sequencia=sequencia,
            status="falhou",
            mensagem=str(erro)[:500],
            resposta={
                "tipo": erro.tipo.value,
                "http_status": erro.http_status,
                "mensagens": [m.texto() for m in erro.mensagens],
                "transitorio": erro.transitorio,
            },
        )
    )
    await sessao.flush()


__all__ = [
    "EmVoo",
    "Passos",
    "campos_do_evento",
    "concluido_por_outra",
    "consultar",
    "depois_da_rede",
    "do_evento",
    "iniciar",
    "pedir_a_sefin",
    "registrada",
    "registrar_falha",
    "travar",
]
