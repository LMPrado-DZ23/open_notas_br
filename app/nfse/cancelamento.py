"""Cancelamento de NFS-e: montar o evento, assinar, registrar e persistir.

Regras de negócio que o serviço garante:

- **Só cancela documento autorizado.** Cancelar rascunho ou nota rejeitada é
  operação sem sentido — e, pior, criaria evento para chave inexistente na SEFIN.
- **O autor do evento é o CNPJ do certificado ativo**, não o do tenant no banco.
  Quem assina é quem responde pelo pedido: usar o CNPJ do cadastro permitiria
  assinar por outra pessoa jurídica se os dois divergirem.
- **Cancelamento é idempotente por chave.** Segunda chamada no mesmo documento já
  cancelado devolve o estado atual em vez de reenviar evento.
- **Pedido gravado antes da rede** (`app/nfse/cancelamento_em_voo.py`). Nada fica travado enquanto o autorizador não
  responde. Se o processo cair depois do cancelamento aceito, a repetição consulta e grava o cancelamento com a prova.
- **A nota continua guardada.** Cancelar muda status e registra evento; o XML
  autorizado permanece para auditoria — nota cancelada ainda precisa ser
  demonstrável.

NFS-e municipal ABRASF 2.04 (`resposta_bruta["rota"]`) não tem evento nacional: o cancelamento vai ao
município por `CancelarNfse` (`app/nfse/emissao_municipal.py`), com os códigos do XSD 2.04.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core.ambiente import tp_amb
from app.core.config import Settings, get_settings
from app.core.transmissao import (
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    exigir_producao_habilitada,
)
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse import cancelamento_em_voo
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import RespostaEvento, SefinAdapter
from app.nfse.documento_autorizado import DocumentoAutorizado
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.evento import (
    MOTIVOS_CANCELAMENTO,
    TIPO_CANCELAMENTO,
    ErroDeEvento,
    PedidoCancelamento,
    assinar_pedido_evento,
    construir_pedido_evento,
    id_pedido_evento,
    prova_do_evento,
)
from app.nfse.executor import em_thread
from app.nfse.servico import como_ambiguo, sem_veredito_da_sefin

logger = logging.getLogger(__name__)


class ErroDeCancelamento(Exception):
    """Cancelamento não pode ser realizado."""


class FalhaLocalDeCancelamento(ErroDeCancelamento):
    """O pedido não saiu (leiaute ou assinatura); a tentativa fica registrada como `cancelamento_falhou`."""


class DocumentoNaoAutorizado(ErroDeCancelamento):
    """Só é possível cancelar NFS-e autorizada."""


class MotivoInvalido(ErroDeCancelamento):
    """Motivo fora do que o leiaute aceita."""


async def _documento_autorizado(
    sessao: AsyncSession, tenant_id: Any, invoice: Invoice
) -> DocumentoAutorizado:
    resultado = await sessao.execute(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.invoice_id == invoice.id,
            FiscalDocument.chave.is_not(None),
        )
    )
    documento = resultado.scalars().first()
    if documento is None or not documento.chave:
        raise DocumentoNaoAutorizado(
            "a fatura não tem documento autorizado com chave; não há o que cancelar"
        )
    return DocumentoAutorizado(documento=documento, chave=documento.chave)


def validar_motivo(c_motivo: str, x_motivo: str) -> None:
    """Valida o motivo antes de qualquer chamada externa.

    Falhar aqui devolve erro claro ao usuário em vez de rejeição da SEFIN com
    `E` genérico — e evita gastar chamada em pedido que já sabemos inválido.
    """
    if c_motivo not in MOTIVOS_CANCELAMENTO:
        aceitos = ", ".join(sorted(MOTIVOS_CANCELAMENTO))
        raise MotivoInvalido(f"cMotivo deve ser um de {aceitos}; recebeu {c_motivo!r}")
    try:
        # Pedido descartável, só para a regra do motivo: o ambiente não entra nela, mas o campo não tem
        # padrão — vai um valor válido da fonte única, e o pedido real usa o ambiente do documento.
        PedidoCancelamento(
            chave="0" * 50,
            cnpj_autor="0" * 14,
            c_motivo=c_motivo,
            x_motivo=x_motivo,
            ambiente=tp_amb(AmbienteFiscal.HOMOLOGACAO),
        ).validar()
    except ErroDeEvento as exc:
        raise MotivoInvalido(str(exc)) from exc


async def cancelar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    c_motivo: str,
    x_motivo: str,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> RespostaEvento:
    """Cancela a NFS-e da fatura e registra o evento."""
    from app.nfse import emissao_municipal

    conf = settings or get_settings()

    if invoice.status is StatusFatura.CANCELADA:
        raise ErroDeCancelamento("esta fatura já está cancelada")

    alvo = await _documento_autorizado(sessao, tenant.id, invoice)
    documento, chave = alvo.documento, alvo.chave
    municipal = emissao_municipal.eh_municipal(documento)
    # Cancelar em produção também é transmitir: a flag desligada vale antes do certificado e do envio.
    exigir_producao_habilitada(
        tenant,
        modelo=MODELO_NFSE_MUNICIPAL if municipal else MODELO_NFSE_NACIONAL,
        ambiente=documento.ambiente,
    )
    if municipal:
        return await emissao_municipal.cancelar(
            sessao,
            tenant,
            invoice,
            documento,
            c_motivo=c_motivo,
            x_motivo=x_motivo,
            transporte=transporte_municipal
            or TransporteAbrasfDoTenant(
                sessao, tenant.id, ambiente=documento.ambiente.value, settings=conf
            ),
            settings=conf,
        )
    validar_motivo(c_motivo, x_motivo)
    # Só a nota nacional tem versão de leiaute nacional; a ABRASF já saiu acima (o XML dela é 2.04).
    versao = alvo.versao_leiaute

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise ErroDeCancelamento(
            "nenhum certificado A1 ativo: o pedido de cancelamento precisa ser "
            "assinado por quem responde pela nota"
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="cancelamento", settings=conf
    )
    if not certificado.cnpj:
        # Sem CNPJ no titular não há autor identificável no XML assinado. Falhar aqui,
        # antes de qualquer chamada, evita mandar pedido inválido e gastar a tentativa.
        raise ErroDeCancelamento(
            "o certificado A1 ativo não identifica CNPJ no titular; "
            "o pedido de cancelamento precisa de autor"
        )

    pedido = PedidoCancelamento(
        chave=chave,
        cnpj_autor=certificado.cnpj,
        c_motivo=c_motivo,
        x_motivo=x_motivo,
        ambiente=tp_amb(documento.ambiente),
        versao=versao,
    )
    try:
        pedido_xml = construir_pedido_evento(pedido)
        assinado = assinar_pedido_evento(pedido_xml, certificado)
    except ErroDeEvento as exc:
        raise MotivoInvalido(str(exc)) from exc

    requisicao = {
        "id_pedido": id_pedido_evento(chave, TIPO_CANCELAMENTO, versao),
        "c_motivo": c_motivo,
        "x_motivo": x_motivo,
        "chave": chave,
        "cnpj_autor": pedido.cnpj_autor,
        "ambiente": pedido.ambiente,
        "versao_leiaute": versao.value,
    }
    cliente = adapter
    if cliente is None:
        from app.nfse.adapter import SefinNacionalClient

        cliente = SefinNacionalClient(
            documento.ambiente,
            certificado,
            base_url=conf.sefin_base_url or None,
            adn_base_url=None,
            permitir_host_nao_oficial=bool(conf.sefin_permitir_host_nao_oficial),
            versao_leiaute=versao,
        )

    try:
        em_voo = await cancelamento_em_voo.iniciar(
            sessao, tenant, invoice, requisicao=requisicao, xml=assinado
        )
        if em_voo is None:
            raise ErroDeCancelamento("esta fatura já está cancelada")
        resposta, erro = await _cancelar_na_sefin(
            cliente,
            chave,
            assinado,
            ambiente=tp_amb(documento.ambiente),
            consultar_antes=em_voo.consultar_antes,
        )
    finally:
        if adapter is None:
            cliente.fechar()

    invoice, dona = await cancelamento_em_voo.depois_da_rede(sessao, tenant, invoice.id, em_voo)
    if invoice.status is StatusFatura.CANCELADA:
        # Outra requisição gravou o cancelamento enquanto esta esperava: ele vale, e nada é gravado de novo.
        return resposta or RespostaEvento(evento_xml=b"")
    if resposta is None:
        assert erro is not None  # sem resposta só se a SEFIN falhou ou recusou
        if not dona:
            raise cancelamento_em_voo.concluido_por_outra()
        await _registrar_falha_de_cancelamento(sessao, invoice, erro)
        raise erro
    if erro is not None:
        logger.warning(
            "cancelamento_recuperado_por_consulta",
            extra={"invoice_id": str(invoice.id), "chave": chave},
        )

    invoice.status = StatusFatura.CANCELADA
    invoice.erro = None
    documento.cancelado_em = datetime.now(UTC)
    sessao.add(
        InvoiceEvent(
            tenant_id=tenant.id,
            invoice_id=invoice.id,
            fiscal_document_id=documento.id,
            tipo=cancelamento_em_voo.REGISTRADO,
            sequencia=1,
            status="registrado",
            mensagem=f"cMotivo {c_motivo}: {x_motivo}"[:500],
            xml_evento=resposta.evento_xml.decode("utf-8", errors="replace")[:20000],
            requisicao=requisicao,
            resposta={"data_processamento": resposta.data_processamento},
        )
    )
    await sessao.flush()
    logger.info(
        "nfse_cancelada",
        extra={"invoice_id": str(invoice.id), "chave": chave},
    )
    return resposta


async def _cancelar_na_sefin(
    cliente: SefinAdapter, chave: str, assinado: bytes, *, ambiente: str, consultar_antes: bool
) -> tuple[RespostaEvento | None, ErroSefin | None]:
    """Toda a rede do cancelamento, sem trava nenhuma: `(evento registrado ou None, erro ou None)`.

    Com pedido anterior sem desfecho, a SEFIN é consultada antes. Só o 404 do evento libera um novo envio: consulta que
    falhou não prova nada, e o erro devolvido é ambíguo, para o próximo pedido consultar de novo. O mesmo vale para o evento
    de outra nota, tipo ou ambiente (`prova_do_evento`).
    """
    if consultar_antes:
        try:
            registrado = await _evento_registrado(cliente, chave, ambiente)
        except ErroSefin as erro:
            return None, ErroSefin(
                TipoErroFiscal.AMBIGUO,
                "o cancelamento anterior ficou sem desfecho e a consulta do evento não respondeu; nada foi reenviado",
                erro.mensagens,
                http_status=erro.http_status,
                ambiente=erro.ambiente,
            )
        if registrado is not None:
            return registrado, None
    try:
        resposta = await em_thread(cliente.registrar_evento, chave, assinado)
        _exigir_prova(resposta.evento_xml, chave, ambiente)
        return resposta, None
    except ErroSefin as falha:
        # A conexão caiu depois do envio, ou a resposta não diz o que houve: o evento pode estar registrado. Depois de
        # um pedido sem desfecho, a recusa também é conferida: pode ser a de evento que já existe.
        sem_veredito = sem_veredito_da_sefin(falha)
        if not (sem_veredito or consultar_antes):
            return None, falha
        try:
            registrado = await _evento_registrado(cliente, chave, ambiente)
            return registrado, como_ambiguo(falha) if sem_veredito else falha
        except ErroSefin:
            return None, como_ambiguo(falha)


def _exigir_prova(xml: bytes, chave: str, ambiente: str) -> None:
    if not prova_do_evento(xml, chave=chave, tipo=TIPO_CANCELAMENTO, ambiente=ambiente):
        raise ErroSefin(
            TipoErroFiscal.RESPOSTA_INVALIDA,
            "o evento devolvido pela SEFIN não prova o cancelamento desta nota",
            ambiente=ambiente,
        )


async def _evento_registrado(
    cliente: SefinAdapter, chave: str, ambiente: str
) -> RespostaEvento | None:
    """O evento de cancelamento que a SEFIN registrou; `None` se ela diz que não existe. `ErroSefin` não diz nada."""
    xml = await em_thread(cliente.consultar_evento, chave, TIPO_CANCELAMENTO, 1)
    if not xml:
        return None
    _exigir_prova(xml, chave, ambiente)
    return RespostaEvento(evento_xml=xml)


async def _registrar_falha_de_cancelamento(
    sessao: AsyncSession, invoice: Invoice, erro: ErroSefin
) -> None:
    """Preserva a tentativa que falhou, sem mudar o status da nota."""
    sessao.add(
        InvoiceEvent(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            tipo=cancelamento_em_voo.FALHOU,
            sequencia=1,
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
