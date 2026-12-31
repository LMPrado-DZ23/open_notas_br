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

import re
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
from app.nfse.constants import NS_NFSE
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


def _em_duvida(evento: InvoiceEvent, passos: Passos) -> bool:
    """O passo não diz se o evento foi registrado: pedido sem resposta, ou encerrado sem veredito."""
    return evento.tipo == passos.iniciado or (
        evento.tipo == passos.falhou
        and (evento.resposta or {}).get("tipo") == TipoErroFiscal.AMBIGUO.value
    )


async def sem_desfecho(sessao: AsyncSession, invoice_id: uuid.UUID, passos: Passos) -> bool:
    """O último pedido da série pode estar registrado no autorizador, e ninguém sabe ainda."""
    ultimo = await _ultimo(sessao, invoice_id, passos)
    return ultimo is not None and _em_duvida(ultimo[0], passos)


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
        consultar_antes = _em_duvida(anterior, passos)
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


class EventoSemProva(ErroSefin):
    """O XML que a SEFIN devolveu não prova o evento pedido: nem sucesso nem recusa. O XML vai para a trilha."""

    def __init__(self, motivo: str, xml: bytes) -> None:
        super().__init__(
            TipoErroFiscal.AMBIGUO, f"o XML que a SEFIN devolveu não prova o evento: {motivo}"
        )
        self.xml = xml


def texto_do_xml(xml: bytes) -> str:
    """O XML inteiro, para coluna `Text`. Sem perda no que `conferir_prova` aceitou, que é UTF-8 válido."""
    return xml.decode("utf-8", errors="replace").replace("\x00", "\ufffd")


def campos_normais(campos: dict[str, Any] | None) -> dict[str, str]:
    """Os campos do grupo sem a diferença que é só de forma: espaços nas pontas, repetidos ou quebra de linha."""
    return {nome: " ".join(str(valor).split()) for nome, valor in (campos or {}).items()}


def conferir_prova(
    xml: bytes,
    *,
    chave: str,
    codigo: str,
    sequencia: int,
    tp_amb: str,
    campos: dict[str, str] | None = None,
) -> dict[str, str]:
    """Os campos do evento registrado, se o XML prova que é **este**; senão `EventoSemProva`.

    Tudo o que é conferido é obrigatório nas duas versões do leiaute (`evento_v1.01.xsd` e `evento_v1.02.xsd`, tipos em
    `tiposEventos_v1.0x.xsd`, em `src/notasbr/schemas/nfse-1.0x/`):

    - raiz `evento` no namespace da NFS-e (`TCEvento`);
    - `infEvento/nSeqEvento` (`TCInfEvento`), comparado como número: "1" e "001" são a mesma sequência;
    - `infEvento/@Id` (`TSIdEvento`): "EVT" + chave + tipo + número do pedido. Os três últimos dígitos são o
      `nPedRegEvento`, que o leiaute não iguala ao `nSeqEvento`, e não entram na conta;
    - `pedRegEvento/infPedReg/tpAmb` e `chNFSe` (`TCInfPedReg`);
    - um só grupo de evento (o `choice` do `TCInfPedReg`), o do tipo: `e<código>`;
    - com `campos` (os do pedido), os do grupo, sem o `xDesc`, que é texto fixo do catálogo.

    A assinatura e o restante do XSD não são conferidos: diferença que não toca a identidade não reprova.
    """

    def exigir(condicao: bool, motivo: str) -> None:
        if not condicao:
            raise EventoSemProva(motivo, xml)

    def unico(no: etree._Element, nome: str) -> etree._Element:
        achados = no.findall(f"{{{NS_NFSE}}}{nome}")
        exigir(len(achados) == 1, f"{len(achados)} elementos {nome}, esperado 1")
        return achados[0]

    def texto(no: etree._Element, nome: str) -> str:
        return (unico(no, nome).text or "").strip()

    try:
        xml.decode("utf-8")
        raiz = ler_xml_externo(xml)
    except (etree.XMLSyntaxError, XmlComDtd, ValueError) as exc:
        raise EventoSemProva(f"ilegível ({type(exc).__name__})", xml) from exc
    exigir(raiz.tag == f"{{{NS_NFSE}}}evento", "a raiz não é o evento da NFS-e")
    inf = unico(raiz, "infEvento")
    recebida = texto(inf, "nSeqEvento")
    exigir(
        recebida.isascii() and recebida.isdigit() and int(recebida) == sequencia,
        f"nSeqEvento {recebida[:10]!r}, esperado {sequencia}",
    )
    pedido = unico(unico(inf, "pedRegEvento"), "infPedReg")
    exigir(texto(pedido, "chNFSe") == chave, "chNFSe de outra nota")
    exigir(
        (inf.get("Id") or "").strip().startswith(f"EVT{chave}{codigo}"),
        "infEvento/@Id de outra nota ou de outro tipo",
    )
    exigir(texto(pedido, "tpAmb") == tp_amb, "tpAmb de outro ambiente")
    grupos = [
        no
        for no in pedido.iterchildren(tag=etree.Element)
        if re.fullmatch(r"e[0-9]{6}", etree.QName(no).localname)
    ]
    exigir(
        [no.tag for no in grupos] == [f"{{{NS_NFSE}}}e{codigo}"], f"não traz só o grupo e{codigo}"
    )
    lidos = campos_normais(
        {
            etree.QName(no).localname: no.text or ""
            for no in grupos[0].iterchildren(tag=etree.Element)
            if etree.QName(no).localname != "xDesc"
        }
    )
    exigir(campos is None or lidos == campos_normais(campos), "campos diferentes dos do pedido")
    return lidos


async def consultar(
    cliente: SefinAdapter, chave: str, *, codigo: str, sequencia: int, tp_amb: str
) -> RespostaEvento | None:
    """O evento que a SEFIN registrou, provado; `None` se ela diz que não existe (404 com o envelope de erro dela). `ErroSefin` não diz nada.

    Os campos não são conferidos aqui: o evento pode ser o de um pedido anterior, e quem grava compara.
    """
    xml = await em_thread(cliente.consultar_evento, chave, codigo, sequencia)
    if xml is None:
        return None
    conferir_prova(xml, chave=chave, codigo=codigo, sequencia=sequencia, tp_amb=tp_amb)
    return RespostaEvento(evento_xml=xml)


async def pedir_a_sefin(
    cliente: SefinAdapter,
    chave: str,
    assinado: bytes,
    *,
    codigo: str,
    passos: Passos,
    em_voo: EmVoo,
    tp_amb: str,
    campos: dict[str, str] | None = None,
    operacao: str | None = None,
) -> tuple[RespostaEvento | None, ErroSefin | None]:
    """Toda a rede do pedido, sem trava nenhuma: `(evento registrado ou None, erro ou None)`.

    Com pedido anterior sem desfecho, a SEFIN é consultada antes. Só o 404 com o envelope da SEFIN libera um novo envio: consulta que
    falhou não prova nada, e o erro devolvido é ambíguo, para o próximo pedido consultar de novo. O mesmo vale para o XML
    que não prova o evento (`conferir_prova`), na consulta e na resposta do envio, aí também com os `campos` do pedido.
    """
    from app.nfse.servico import como_ambiguo, sem_veredito_da_sefin

    async def existente() -> RespostaEvento | None:
        return await consultar(
            cliente, chave, codigo=codigo, sequencia=em_voo.sequencia, tp_amb=tp_amb
        )

    def em_duvida(falha: ErroSefin) -> ErroSefin:
        return falha if isinstance(falha, EventoSemProva) else como_ambiguo(falha)

    if em_voo.consultar_antes:
        try:
            achado = await existente()
        except EventoSemProva as erro:
            return None, erro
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
        resposta = await em_thread(cliente.registrar_evento, chave, assinado, **nome)
        conferir_prova(
            resposta.evento_xml,
            chave=chave,
            codigo=codigo,
            sequencia=em_voo.sequencia,
            tp_amb=tp_amb,
            campos=campos,
        )
        return resposta, None
    except ErroSefin as falha:
        # A conexão caiu depois do envio, ou a resposta não diz o que houve: o evento pode estar registrado. Depois de
        # um pedido sem desfecho, a recusa também é conferida: pode ser a de evento que já existe.
        sem_veredito = sem_veredito_da_sefin(falha)
        if not (sem_veredito or em_voo.consultar_antes):
            return None, falha
        try:
            achado = await existente()
            return achado, em_duvida(falha) if sem_veredito else falha
        except EventoSemProva as sem_prova:
            return None, sem_prova
        except ErroSefin:
            return None, em_duvida(falha)


async def registrar_falha(
    sessao: AsyncSession,
    invoice: Invoice,
    erro: ErroSefin,
    *,
    passos: Passos,
    sequencia: int = 1,
    fiscal_document_id: uuid.UUID | None = None,
    xml_recebido: bytes | None = None,
) -> None:
    """Preserva a tentativa que falhou, sem mudar o status da nota.

    O XML que não provou o evento fica em `resposta["xml_recebido"]`, e não em `xml_evento`, que é de prova.
    """
    if isinstance(erro, EventoSemProva):
        xml_recebido = erro.xml
    recebido = {} if xml_recebido is None else {"xml_recebido": texto_do_xml(xml_recebido)}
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
                **recebido,
            },
        )
    )
    await sessao.flush()


async def guardar_sem_prova(
    sessao: AsyncSession,
    invoice: Invoice,
    erro: EventoSemProva,
    *,
    passos: Passos,
    sequencia: int,
    fiscal_document_id: uuid.UUID,
) -> None:
    """O XML sem prova que uma **reconsulta** recebeu, uma vez só por conteúdo. Com a fatura travada.

    Passo fora da série: a reconsulta não é um pedido, e um pedido em voo continua sendo o último.
    """
    tipo, recebido = f"{passos.registrado}_sem_prova", texto_do_xml(erro.xml)
    anteriores = await sessao.scalars(
        select(InvoiceEvent).where(InvoiceEvent.invoice_id == invoice.id, InvoiceEvent.tipo == tipo)
    )
    if any((item.resposta or {}).get("xml_recebido") == recebido for item in anteriores):
        return
    sessao.add(
        InvoiceEvent(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            fiscal_document_id=fiscal_document_id,
            tipo=tipo,
            sequencia=sequencia,
            status="sem_prova",
            mensagem=str(erro)[:500],
            resposta={"tipo": erro.tipo.value, "xml_recebido": recebido},
        )
    )
    await sessao.flush()


__all__ = [
    "EmVoo",
    "EventoSemProva",
    "Passos",
    "campos_normais",
    "concluido_por_outra",
    "conferir_prova",
    "consultar",
    "depois_da_rede",
    "do_evento",
    "guardar_sem_prova",
    "iniciar",
    "pedir_a_sefin",
    "registrada",
    "registrar_falha",
    "sem_desfecho",
    "texto_do_xml",
    "travar",
]
