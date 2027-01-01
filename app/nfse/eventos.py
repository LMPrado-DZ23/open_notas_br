"""Registro genérico de eventos da NFS-e, usando o catálogo do XSD.

Por que uma rota genérica além da rota de cancelamento: o leiaute tem 16 tipos e
criar 15 rotas quase idênticas só multiplicaria superfície. Aqui o tipo vem do
catálogo, com os campos que o schema exige.

**Cancelamento (101101) é exceção deliberada**: ele muda o status da nota e tem
regra própria de motivo. Manter dois caminhos para a mesma operação permitiria que
um deles esquecesse a mudança de status — o tipo é recusado aqui e aponta para a
rota dedicada.

Regras aplicadas a todos os tipos:

- **Só documento autorizado recebe evento.** Evento para chave inexistente é
  recusado pela SEFIN com código genérico, pior de diagnosticar.
- **O autor é o CNPJ do certificado ativo**, não o do cadastro: quem assina
  responde pelo pedido.
- **O evento é registrado como trilha**, com o XML que a SEFIN devolveu, para
  conferência posterior.
- **Pedido gravado antes da rede** (`app/nfse/evento_em_voo.py`), com a sequência reservada, como no cancelamento: o
  segundo pedido simultâneo é 409, e a repetição depois de uma queda consulta antes de reenviar.

O que este módulo **não** decide: se o tipo é cabível no caso concreto, e se o autor
tem permissão para aquele tipo (prestador só manifesta o que lhe cabe, por exemplo).
O schema não expressa essas regras.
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
from app.core.transmissao import MODELO_NFSE_NACIONAL, exigir_producao_habilitada
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse import cancelamento_em_voo, evento_em_voo
from app.nfse.adapter import RespostaEvento, SefinAdapter
from app.nfse.documento_autorizado import DocumentoAutorizado
from app.nfse.emissao_municipal import eh_municipal
from app.nfse.evento import assinar_pedido_evento
from app.nfse.eventos_tipos import (
    TIPOS_DO_CONTRIBUINTE,
    ErroDeEventoCatalogo,
    conferir_no_xsd,
    construir_evento,
    obter_tipo,
)
from app.nfse.leiaute import versao_do_xml, versao_no_ambiente
from app.nfse.simulada import adapter_da_nota

logger = logging.getLogger(__name__)

#: Tipo com rota dedicada: muda status e tem validação de motivo própria.
CANCELAMENTO = "101101"
#: Registrado pelo Sistema Nacional quando gera a substituta (Anexo II v1.02, autor "MEmis"), nunca pelo emitente.
CANCELAMENTO_POR_SUBSTITUICAO = "105102"


class ErroDeEvento(Exception):
    """Evento não pode ser registrado."""


class TipoReservado(ErroDeEvento):
    """O tipo tem caminho próprio e não deve passar por aqui."""


class EventoAnteriorConfirmado(ErroDeEvento):
    """A consulta achou um evento de outro pedido na sequência deste: ele foi gravado, e este não foi enviado."""


class EventoNaoAplicavel(ErroDeEvento):
    """Tipo de evento que o contribuinte não opera."""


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
        raise ErroDeEvento(
            "a fatura não tem documento autorizado com chave; não há nota para receber evento"
        )
    return DocumentoAutorizado(documento=documento, chave=documento.chave)


def validar_tipo(codigo: str, *, permitir_oficio: bool = False) -> None:
    """Recusa cancelamento e, por padrão, os tipos de ofício."""
    if codigo == CANCELAMENTO:
        raise TipoReservado(
            "cancelamento tem rota própria (POST /v1/emissoes/{id}/cancelamento): "
            "ele muda o status da nota e valida o motivo. Usar a rota dedicada."
        )
    if codigo == CANCELAMENTO_POR_SUBSTITUICAO:
        raise TipoReservado(
            "o cancelamento por substituição (105102) é registrado pelo Sistema Nacional ao gerar a substituta: "
            "use POST /v1/emissoes/{id}/substituicao, que envia a DPS com o grupo subst"
        )
    tipo = obter_tipo(codigo)  # levanta se não existir
    if not permitir_oficio and codigo not in TIPOS_DO_CONTRIBUINTE:
        raise EventoNaoAplicavel(
            f"o evento {codigo} ({tipo.grupo}) é de ofício — quem o dispara é o fisco, "
            "não o contribuinte. Tipos operáveis: " + ", ".join(TIPOS_DO_CONTRIBUINTE)
        )


def conferir_pedido(codigo: str, campos: dict[str, str], documento: FiscalDocument) -> None:
    """`ErroDeEventoCatalogo` se o pedido não cabe no leiaute em que o evento sai. Não grava, não assina e não envia.

    Para quem grava algo antes de chamar o serviço (o v2): o autor é só um CNPJ de forma válida, porque o certificado
    ainda não foi aberto, e o serviço confere de novo com o autor de verdade.
    """
    versao = versao_no_ambiente(documento.ambiente, versao_do_xml(documento.xml_autorizado))
    conferir_no_xsd(
        construir_evento(
            codigo,
            chave=documento.chave or "",
            cnpj_autor="0" * 14,
            campos=campos,
            ambiente=tp_amb(documento.ambiente),
            dh_evento=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
            versao=versao,
        ),
        versao,
    )


async def registrar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    codigo: str,
    campos: dict[str, str],
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    permitir_oficio: bool = False,
) -> RespostaEvento:
    """Registra um evento do catálogo na NFS-e da fatura."""
    conf = settings or get_settings()
    validar_tipo(codigo, permitir_oficio=permitir_oficio)

    alvo = await _documento_autorizado(sessao, tenant.id, invoice)
    documento, chave = alvo.documento, alvo.chave
    if eh_municipal(documento):
        raise EventoNaoAplicavel(
            "NFS-e municipal ABRASF 2.04 não tem os eventos do leiaute nacional; cancelamento é "
            "POST /v1/emissoes/{id}/cancelamento e os demais eventos não existem no padrão 2.04"
        )
    exigir_producao_habilitada(tenant, modelo=MODELO_NFSE_NACIONAL, ambiente=documento.ambiente)
    adapter = await adapter_da_nota(sessao, invoice, adapter)
    versao = alvo.versao_leiaute

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise ErroDeEvento(
            "nenhum certificado A1 ativo: o pedido de evento precisa ser assinado "
            "por quem responde pela nota"
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="evento", settings=conf
    )
    if not certificado.cnpj:
        raise ErroDeEvento(
            "o certificado A1 ativo não identifica CNPJ no titular; "
            "o pedido de evento precisa de autor"
        )

    try:
        pedido_xml = construir_evento(
            codigo,
            chave=chave,
            cnpj_autor=certificado.cnpj,
            campos=campos,
            ambiente=tp_amb(documento.ambiente),
            dh_evento=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
            versao=versao,
        )
        conferir_no_xsd(pedido_xml, versao)
        assinado = assinar_pedido_evento(pedido_xml, certificado)
    except ErroDeEventoCatalogo:
        # Erro de payload (campo ausente, valor fora do enum, motivo curto) é
        # problema da REQUISIÇÃO, não do estado da nota: sobe como está para a
        # borda HTTP responder 422. Engolir aqui virava 409, que sugeriria conflito
        # de estado e faria o cliente tentar de novo a mesma coisa.
        raise

    from app.nfse.factory import cliente_sefin

    cliente = cliente_sefin(adapter, conf, documento.ambiente, certificado, versao)

    passos = evento_em_voo.do_evento(codigo)
    requisicao = {
        "codigo": codigo,
        "campos": campos,
        "chave": chave,
        "cnpj_autor": certificado.cnpj,
        "id_pedido": f"PRE{chave}{codigo}",
        "versao_leiaute": versao.value,
    }
    try:
        em_voo = await evento_em_voo.iniciar(
            sessao, tenant, invoice, passos=passos, requisicao=requisicao, xml=assinado
        )
        assert em_voo is not None  # `None` só existe na série que cancela a nota
        resposta, erro = await evento_em_voo.pedir_a_sefin(
            cliente,
            chave,
            assinado,
            codigo=codigo,
            passos=passos,
            em_voo=em_voo,
            tp_amb=tp_amb(documento.ambiente),
            campos=campos,
            operacao=f"evento {codigo}",
        )
    finally:
        if adapter is None:
            cliente.fechar()

    invoice, dona = await evento_em_voo.depois_da_rede(
        sessao, tenant, invoice.id, em_voo, passos=passos
    )
    if resposta is None:
        assert erro is not None  # sem resposta só se a SEFIN falhou ou recusou
        if not dona:
            raise evento_em_voo.concluido_por_outra(passos)
        await evento_em_voo.registrar_falha(
            sessao,
            invoice,
            erro,
            passos=passos,
            sequencia=em_voo.sequencia,
            fiscal_document_id=documento.id,
        )
        raise erro
    gravado, nosso = await _gravar(
        sessao,
        invoice,
        documento,
        passos=passos,
        sequencia=em_voo.sequencia,
        requisicao=requisicao,
        xml=resposta.evento_xml,
        data_processamento=resposta.data_processamento,
    )
    if not nosso:
        await sessao.commit()
        raise EventoAnteriorConfirmado(
            f"a SEFIN já tinha o evento {codigo} na sequência {gravado.sequencia}, de um pedido anterior com outros "
            "campos; ele foi gravado com a prova. Se este pedido ainda vale, repita: sai na sequência seguinte"
        )
    logger.info(
        "nfse_evento_registrado",
        extra={"invoice_id": str(invoice.id), "codigo": codigo, "sequencia": gravado.sequencia},
    )
    return resposta


async def _gravar(
    sessao: AsyncSession,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    passos: evento_em_voo.Passos,
    sequencia: int,
    requisicao: dict[str, Any],
    xml: bytes,
    data_processamento: str | None,
) -> tuple[InvoiceEvent, bool]:
    """A linha do evento registrado, uma por sequência, e se ela é do pedido de `requisicao`. Com a fatura travada.

    O `xml` já passou por `conferir_prova`. Os campos gravados são os que ele traz: o da consulta pode ser de outro
    pedido.
    """
    gravado = await evento_em_voo.registrada(sessao, invoice.id, passos, sequencia)
    if gravado is None:
        campos = evento_em_voo.conferir_prova(
            xml,
            chave=documento.chave or "",
            codigo=requisicao["codigo"],
            sequencia=sequencia,
            tp_amb=tp_amb(documento.ambiente),
        )
        gravado = InvoiceEvent(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            fiscal_document_id=documento.id,
            tipo=passos.registrado,
            sequencia=sequencia,
            status="registrado",
            mensagem=f"evento {requisicao['codigo']} registrado",
            xml_evento=evento_em_voo.texto_do_xml(xml),
            requisicao={**requisicao, "campos": campos},
            resposta={"data_processamento": data_processamento},
        )
        sessao.add(gravado)
        await sessao.flush()
    normais = evento_em_voo.campos_normais
    do_gravado = normais((gravado.requisicao or {}).get("campos"))
    return gravado, do_gravado == normais(requisicao["campos"])


async def reconsultar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    iniciado: InvoiceEvent,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
) -> InvoiceEvent | None:
    """O desfecho do pedido `iniciado`: a linha registrada com a prova, ou `None` se a SEFIN não tem **este** evento.

    Serve ao cancelamento e aos eventos do catálogo. Só pergunta, nunca reenvia, e nenhuma trava atravessa a rede. Quem
    chama confirma a transação. `ErroSefin` quando a consulta não é conclusiva.
    """
    from app.nfse.servico import (
        CertificadoAusente,
        _cliente_da_reconciliacao,
        avisar_cancelamento,
    )

    requisicao = dict(iniciado.requisicao or {})
    sequencia = iniciado.sequencia
    cancelando = iniciado.tipo == cancelamento_em_voo.INICIADO
    codigo = CANCELAMENTO if cancelando else str(requisicao["codigo"])
    passos = cancelamento_em_voo.PASSOS if cancelando else evento_em_voo.do_evento(codigo)
    gravado = await evento_em_voo.registrada(sessao, invoice.id, passos, sequencia)
    xml: bytes | None = None
    if gravado is None:
        try:
            cliente, proprio = await _cliente_da_reconciliacao(
                sessao,
                tenant,
                documento.ambiente,
                await adapter_da_nota(sessao, invoice, adapter),
                settings or get_settings(),
                versao_do_xml(documento.xml_autorizado),
            )
        except CertificadoAusente as exc:
            raise ErroDeEvento(str(exc)) from exc
        await sessao.commit()
        try:
            achado = await evento_em_voo.consultar(
                cliente,
                documento.chave or "",
                codigo=codigo,
                sequencia=sequencia,
                tp_amb=tp_amb(documento.ambiente),
            )
            xml = None if achado is None else achado.evento_xml
        except evento_em_voo.EventoSemProva as erro:
            invoice = await evento_em_voo.travar(sessao, tenant, invoice.id)
            await evento_em_voo.guardar_sem_prova(
                sessao,
                invoice,
                erro,
                passos=passos,
                sequencia=sequencia,
                fiscal_document_id=documento.id,
            )
            await sessao.commit()
            raise
        finally:
            if proprio:
                cliente.fechar()
    invoice = await evento_em_voo.travar(sessao, tenant, invoice.id)
    gravado = await evento_em_voo.registrada(sessao, invoice.id, passos, sequencia)
    if cancelando:
        if gravado is None and xml is not None:
            gravado = cancelamento_em_voo.gravar_cancelamento(
                sessao,
                invoice,
                documento,
                requisicao=requisicao,
                resposta=RespostaEvento(evento_xml=xml),
            )
            await sessao.flush()
            await avisar_cancelamento(sessao, tenant, invoice, documento)
        return gravado
    if gravado is None and xml is None:
        return None
    linha, nosso = await _gravar(
        sessao,
        invoice,
        documento,
        passos=passos,
        sequencia=sequencia,
        requisicao=requisicao,
        xml=xml or b"",
        data_processamento=None,
    )
    return linha if nosso else None


def tipos_disponiveis(*, incluir_oficio: bool = False) -> list[str]:
    from app.nfse.eventos_tipos import TIPOS_EVENTO

    if incluir_oficio:
        return sorted(
            c for c in TIPOS_EVENTO if c not in (CANCELAMENTO, CANCELAMENTO_POR_SUBSTITUICAO)
        )
    return sorted(c for c in TIPOS_DO_CONTRIBUINTE if c != CANCELAMENTO)
