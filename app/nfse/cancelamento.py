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
from app.nfse import cancelamento_em_voo, evento_em_voo
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import RespostaEvento, SefinAdapter
from app.nfse.constants import VersaoLeiaute
from app.nfse.documento_autorizado import DocumentoAutorizado
from app.nfse.errors import ErroSefin, mensagem_oficial
from app.nfse.evento import (
    MOTIVOS_CANCELAMENTO,
    TIPO_CANCELAMENTO,
    ErroDeEvento,
    PedidoCancelamento,
    assinar_pedido_evento,
    construir_pedido_evento,
    id_pedido_evento,
)
from app.nfse.eventos_tipos import ErroDeEventoCatalogo, conferir_no_xsd
from app.nfse.servico import avisar_cancelamento
from app.nfse.simulada import adapter_da_nota, transporte_da_nota

logger = logging.getLogger(__name__)


class ErroDeCancelamento(Exception):
    """Cancelamento não pode ser realizado."""


class CancelamentoImpedidoPorEvento(ErroDeCancelamento):
    """E0840: um evento já vinculado à NFS-e impede o cancelamento; nada foi assinado nem enviado."""


#: Eventos que, já vinculados à NFS-e, impedem o pedido de cancelamento (regra E0840 do Anexo II v1.02, aba
#: "RN EVENTO_PED.REG.EVENTO", linha 40, que remete à aba "RN EVENTOSxEVENTOS": na coluna "Cancelamento de NFS-e",
#: as linhas 6 a 14, 18 e 19 trazem "X"). O código é o da aba "TIPO EVENTOS DE NFSe". O bloqueio por ofício (linha
#: 20, "X/V") depende do que foi bloqueado e fica com a SEFIN. As rejeições (linhas 15 a 17) não impedem.
EVENTOS_QUE_IMPEDEM_CANCELAMENTO: dict[str, str] = {
    "101101": "cancelamento de NFS-e",
    "105102": "cancelamento de NFS-e por substituição",
    "101103": "solicitação de análise fiscal para cancelamento",
    "105104": "cancelamento deferido por análise fiscal",
    "105105": "cancelamento indeferido por análise fiscal",
    "202201": "confirmação do prestador",
    "203202": "confirmação do tomador",
    "204203": "confirmação do intermediário",
    "205204": "confirmação tácita",
    "205208": "anulação da rejeição",
    "305101": "cancelamento de NFS-e por ofício",
}


async def _conferir_eventos_vinculados(sessao: AsyncSession, invoice: Invoice) -> None:
    """E0840 antes do certificado: evento registrado nesta base que a matriz de eventos não deixa cancelar."""
    tipos = {f"evento_{codigo}": codigo for codigo in EVENTOS_QUE_IMPEDEM_CANCELAMENTO}
    vinculado = await sessao.scalar(
        select(InvoiceEvent.tipo)
        .where(InvoiceEvent.invoice_id == invoice.id, InvoiceEvent.tipo.in_(tipos))
        .order_by(InvoiceEvent.tipo)
        .limit(1)
    )
    if vinculado is not None:
        codigo = tipos[vinculado]
        raise CancelamentoImpedidoPorEvento(
            "E0840 (Anexo II v1.02): "
            + str(
                mensagem_oficial(
                    "E0840", evento=f"{EVENTOS_QUE_IMPEDEM_CANCELAMENTO[codigo]} ({codigo})"
                )
            )
        )


class FalhaLocalDeCancelamento(ErroDeCancelamento):
    """O pedido não saiu (leiaute ou assinatura); a tentativa fica registrada como `cancelamento_falhou`."""


class DocumentoNaoAutorizado(ErroDeCancelamento):
    """Só é possível cancelar NFS-e autorizada."""


class CertificadoAusenteNoCancelamento(ErroDeCancelamento):
    """Sem A1 ativo: nada foi assinado nem enviado. A rota responde `CERTIFICADO_AUSENTE`."""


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
        # Pedido descartável, só para a regra do motivo: ambiente e versão não entram nela, mas os campos não têm
        # padrão — vão valores válidos, e o pedido real usa o ambiente do documento.
        PedidoCancelamento(
            chave="0" * 50,
            cnpj_autor="0" * 14,
            c_motivo=c_motivo,
            x_motivo=x_motivo,
            ambiente=tp_amb(AmbienteFiscal.HOMOLOGACAO),
            versao=VersaoLeiaute.V1_02,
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
        transporte = transporte_municipal or TransporteAbrasfDoTenant(
            sessao, tenant.id, ambiente=documento.ambiente.value, settings=conf
        )
        return await emissao_municipal.cancelar(
            sessao,
            tenant,
            invoice,
            documento,
            c_motivo=c_motivo,
            x_motivo=x_motivo,
            transporte=await transporte_da_nota(sessao, invoice, transporte),
            settings=conf,
        )
    adapter = await adapter_da_nota(sessao, invoice, adapter)
    validar_motivo(c_motivo, x_motivo)
    await _conferir_eventos_vinculados(sessao, invoice)
    # Só a nota nacional tem versão de leiaute nacional; a ABRASF já saiu acima (o XML dela é 2.04).
    versao = alvo.versao_leiaute

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise CertificadoAusenteNoCancelamento(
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
        conferir_no_xsd(pedido_xml, versao)
        assinado = assinar_pedido_evento(pedido_xml, certificado)
    except (ErroDeEvento, ErroDeEventoCatalogo) as exc:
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
    from app.nfse.factory import cliente_sefin

    cliente = cliente_sefin(adapter, conf, documento.ambiente, certificado, versao)

    try:
        em_voo = await cancelamento_em_voo.iniciar(
            sessao, tenant, invoice, requisicao=requisicao, xml=assinado
        )
        if em_voo is None:
            raise ErroDeCancelamento("esta fatura já está cancelada")
        resposta, erro = await evento_em_voo.pedir_a_sefin(
            cliente,
            chave,
            assinado,
            codigo=TIPO_CANCELAMENTO,
            passos=cancelamento_em_voo.PASSOS,
            em_voo=em_voo,
            tp_amb=pedido.ambiente,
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

    cancelamento_em_voo.gravar_cancelamento(
        sessao, invoice, documento, requisicao=requisicao, resposta=resposta
    )
    await sessao.flush()
    await avisar_cancelamento(sessao, tenant, invoice, documento)
    logger.info(
        "nfse_cancelada",
        extra={"invoice_id": str(invoice.id), "chave": chave},
    )
    return resposta


async def _registrar_falha_de_cancelamento(
    sessao: AsyncSession, invoice: Invoice, erro: ErroSefin, *, xml_recebido: bytes | None = None
) -> None:
    """Preserva a tentativa que falhou, sem mudar o status da nota."""
    await evento_em_voo.registrar_falha(
        sessao, invoice, erro, passos=cancelamento_em_voo.PASSOS, xml_recebido=xml_recebido
    )
