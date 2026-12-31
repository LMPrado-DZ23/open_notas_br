"""`POST /v1/nfce/{chave}/cancelamento-substituicao` — evento 110112 da NFC-e, transmitido com prova.

NT 2018.004: a NFC-e emitida em emissão normal que ficou sem retorno e depois apareceu autorizada é cancelada
referenciando a NFC-e emitida em contingência off-line para a mesma operação (`chave_substituta`, o `chNFeRef`).
As regras da NT são conferidas antes de assinar (`app.nfe.cancelamento_substituicao`); o envelope passa no XSD
genérico e no schema próprio do evento; o envio e a gravação são os do registro de evento da NF-e
(`app.nfe.evento_servico`), com o endereço de evento do **modelo 65** da UF do emitente.

- sucesso (135): o `procEventoNFe` fica gravado, a nota cancelada vira `CANCELADA`, a fatura dela fecha como
  cancelada e o webhook `nfce.cancelada` sai; a substituta não muda;
- rejeição: `cStat` e `xMotivo` da autoridade, nada muda na nota;
- queda ou SOAP Fault: 504 com `pode_ter_sido_processada`; repetir o mesmo pedido é seguro (só existe `nSeqEvento`
  1: o autorizador responde 573 se o primeiro chegou);
- repetição depois do sucesso, ou dois pedidos ao mesmo tempo: devolve o evento já registrado, sem novo envio.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_consulta import _validar_chave
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.nfe_eventos import _emitente
from app.certificates import service as certificados
from app.contingencia.servico import url_do_servico
from app.contrato_v2.reconsulta import CSTAT_CANCELAMENTO_HOMOLOGADO
from app.core import auditoria, xml_seguro
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import fault_no_evento
from app.core.transmissao import MODELO_NFCE as SLUG_NFCE
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.db.documento_travado import reler_com_trava
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfe import cancelamento_substituicao as substituicao
from app.nfe import evento_servico
from app.nfe.evento import NS, TP_CANCELAMENTO_SUBSTITUICAO
from app.nfe.identidade import exigir_certificado_do_emitente
from app.nfe.reconciliacao import foi_cancelada
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from app.webhooks import service as webhooks

router = APIRouter(prefix="/nfce", tags=["nfce"])

MODELO_NFCE = "65"


class CancelamentoSubstituicaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    justificativa: str = Field(
        min_length=15, max_length=255, description="xJust, 15 a 255 caracteres (NT 2018.004 P30)"
    )
    chave_substituta: ChaveDeAcesso = Field(
        description="chave da NFC-e emitida em contingência off-line para a mesma operação (chNFeRef, P31)",
    )


class CancelamentoSubstituicaoOut(SobreDocumento):
    chave: str
    chave_substituta: str
    tipo_evento: str = TP_CANCELAMENTO_SUBSTITUICAO
    sequencia: int
    cstat: str = Field(description="cStat literal da autoridade (135 registrado, 573 duplicidade)")
    motivo: str | None = None
    protocolo: str | None = None
    registrado: bool = Field(description="true quando o evento está registrado no autorizador")
    ja_estava_registrado: bool = Field(
        default=False,
        description="true quando nada foi enviado agora: o evento já estava registrado (repetição) ou o "
        "autorizador respondeu 573",
    )
    cancelamento_a_confirmar: bool = Field(
        default=False,
        description=(
            "true quando o autorizador diz que o evento já consta (573), ou o registra (135 ou 155) sem a "
            "prova completa, e a consulta de situação não a trouxe: a nota não foi marcada como cancelada. Repita o pedido para consultar de novo"
        ),
    )


def _chave_referenciada(evento: NfeEvento) -> str | None:
    raiz = etree.fromstring(
        (evento.xml_evento or "<x/>").encode("utf-8"), xml_seguro.parser_endurecido()
    )
    return raiz.findtext(f".//{{{NS}}}chNFeRef")


async def _ja_registrado(
    db: AsyncSession, *, documento_id: uuid.UUID, chave: str, chave_substituta: str
) -> CancelamentoSubstituicaoOut | None:
    """O mesmo cancelamento por substituição já registrado com prova (135 ou 155): a repetição devolve o mesmo evento."""
    registrados = (
        await db.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.tipo_evento == TP_CANCELAMENTO_SUBSTITUICAO,
                NfeEvento.cstat.in_(CSTAT_CANCELAMENTO_HOMOLOGADO),
                NfeEvento.protocolo_evento.is_not(None),
            )
        )
    ).all()
    for evento in registrados:
        if _chave_referenciada(evento) == chave_substituta:
            return CancelamentoSubstituicaoOut(
                chave=chave,
                chave_substituta=chave_substituta,
                sequencia=evento.sequencia,
                cstat=evento.cstat,
                motivo=evento.motivo,
                protocolo=evento.protocolo_evento,
                registrado=True,
                ja_estava_registrado=True,
            )
    return None


async def _url_consulta(db: AsyncSession, *, uf: str, ambiente: str) -> str | None:
    """Consulta de situação, para provar o 110112 que volta 573; sem endpoint, o cancelamento fica a confirmar."""
    try:
        return await url_do_servico(
            db,
            uf=uf,
            modelo=MODELO_NFCE,
            ambiente=ambiente,
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            rotulo="consulta de NFC-e",
        )
    except ErroDeCliente:
        return None


@router.post(
    "/{chave}/cancelamento-substituicao",
    response_model=CancelamentoSubstituicaoOut,
    status_code=201,
    summary="Cancela a NFC-e por substituição (evento 110112, NT 2018.004) — transmite ao autorizador",
    responses={
        200: {"description": "Já estava registrado: nada foi enviado de novo"},
        404: {"description": "NFC-e inexistente para este tenant"},
        409: {
            "description": (
                "Prazo de 168 h vencido, NFC-e sem autorização / já cancelada, ou IDEMPOTENCIA_EM_ANDAMENTO (outro "
                "cancelamento desta nota está na rede)"
            )
        },
        422: {"description": "Regra da NT 2018.004 violada ou evento recusado pela autoridade"},
        504: {
            "description": "Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto"
        },
    },
)
async def cancelar_por_substituicao(
    chave: str,
    pedido: CancelamentoSubstituicaoIn,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> CancelamentoSubstituicaoOut:
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    try:
        par = await substituicao.localizar(
            db, tenant_id=tenant.id, chave=chave, chave_substituta=pedido.chave_substituta
        )
    except LookupError as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"NFC-e {chave} não existe para este tenant",
        ) from exc
    except substituicao.SubstituicaoRecusada as exc:
        raise substituicao.erro_de_cliente(exc) from exc
    documento_id = par.cancelada.id
    anterior = await _ja_registrado(
        db, documento_id=documento_id, chave=chave, chave_substituta=pedido.chave_substituta
    )
    if anterior is not None:
        response.status_code = 200
        return anterior
    # Produção (E9): depois de devolver o evento já registrado e antes das regras, do certificado e da rede.
    exigir_producao_habilitada(tenant, modelo=SLUG_NFCE, ambiente=par.cancelada.ambiente)
    try:
        substituicao.conferir(par, agora=datetime.now(UTC))
    except substituicao.SubstituicaoRecusada as exc:
        raise substituicao.erro_de_cliente(exc) from exc

    documento = par.cancelada
    emitente, uf = _emitente(documento)
    url = await url_do_servico(
        db,
        uf=uf,
        modelo=MODELO_NFCE,
        ambiente=tp_amb(documento.ambiente),
        servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
        rotulo="evento de NFC-e",
    )
    url_consulta = await _url_consulta(db, uf=uf, ambiente=tp_amb(documento.ambiente))
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    # Como no 110111: o autor do evento é o emitente da nota (MOC, G08, rejeição 574), CNPJ ou CPF.
    exigir_certificado_do_emitente(certificado, emitente)

    async def chamada() -> evento_servico.ResultadoRegistro:
        return await evento_servico.registrar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            tipo=TP_CANCELAMENTO_SUBSTITUICAO,
            texto=pedido.justificativa,
            cnpj=emitente.documento,
            url=url,
            id_lote=str(int(uuid.uuid4().int % 10**15)),
            certificado=certificado,
            transporte=transporte,
            tipo_documento=documento.tipo_documento,
            chave_substituta=pedido.chave_substituta,
            url_consulta=url_consulta,
        )

    try:
        resultado = await executar(
            registro_padrao,
            chave_sefaz(uf, "evento", ambiente=documento.ambiente, modelo=MODELO_NFCE),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except evento_servico.DocumentoJaCancelado as exc:
        # Outro pedido registrou enquanto este esperava a trava: o mesmo evento é devolvido, nada sai de novo.
        await db.rollback()
        anterior = await _ja_registrado(
            db, documento_id=documento_id, chave=chave, chave_substituta=pedido.chave_substituta
        )
        if anterior is None:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"a NFC-e {chave} já foi cancelada por outro evento",
            ) from exc
        response.status_code = 200
        return anterior
    except ErroValidacaoNFe as exc:
        # O envelope montado não passou num dos dois XSD: nada saiu.
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=str(exc),
            detalhes=[{"regra": "leiaute do evento 110112", "recebido": str(exc)[:500]}],
        ) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador de eventos não respondeu",
            pode_ter_sido_processada=True,
            proxima_acao=(
                "repita o mesmo pedido: se o primeiro envio chegou, o autorizador responde 573 (duplicidade)"
            ),
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: não prova que o evento ficou de fora; a intenção fica, sem desfecho, até a consulta.
        raise fault_no_evento(exc) from None
    except evento_servico.EventoRecusado as exc:
        await auditoria.registrar(
            db,
            acao="nfce.evento.110112.recusado",
            recurso_tipo="nfce",
            recurso_id=chave,
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="desfecho_pendente" if exc.desfecho_pendente else "recusado",
            detalhe={
                "cstat": exc.cstat,
                "motivo": exc.motivo,
                "chave_substituta": pedido.chave_substituta,
            },
        )
        await db.commit()
        if exc.desfecho_pendente:
            raise exc.em_duvida(consultar=f"GET /v1/nfce/{chave}/situacao") from exc
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"evento recusado pela SEFAZ (cStat {exc.cstat}): {exc.motivo or ''}".strip(),
            cstat=exc.cstat,
            motivo=exc.motivo,
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfce.evento.110112.registrado",
        recurso_tipo="nfce",
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="a_confirmar" if resultado.cancelamento_a_confirmar else "registrado",
        detalhe={
            "cstat": resultado.cstat,
            "protocolo": resultado.protocolo,
            "sequencia": resultado.sequencia,
            "chave_substituta": pedido.chave_substituta,
        },
    )
    # O aviso segue o estado gravado da nota, não o cStat desta resposta: é a nota cancelada com prova que conta
    # (135 agora ou, depois de um 573, a prova que o registro comum vier a gravar).
    gravada = await reler_com_trava(db, tenant.id, FiscalDocument.id == documento_id)
    # Inalcançável sem documento: o `NfeEvento` gravado acima tem chave estrangeira com CASCADE para ele.
    assert gravada is not None
    if foi_cancelada(gravada):
        await webhooks.enfileirar(
            db,
            tenant,
            tipo_evento="nfce.cancelada",
            payload={
                "chave": chave,
                "tipo_evento": TP_CANCELAMENTO_SUBSTITUICAO,
                "chave_substituta": pedido.chave_substituta,
                "protocolo": resultado.protocolo,
                "cstat": resultado.cstat,
            },
        )
    await db.commit()
    return CancelamentoSubstituicaoOut(
        chave=chave,
        chave_substituta=pedido.chave_substituta,
        sequencia=resultado.sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        # Registrado só com a prova gravada: o 573 sem ela fica `cancelamento_a_confirmar`, não registrado.
        registrado=resultado.registrado
        or (resultado.ja_estava_registrado and not resultado.cancelamento_a_confirmar),
        ja_estava_registrado=resultado.ja_estava_registrado,
        cancelamento_a_confirmar=resultado.cancelamento_a_confirmar,
    )


__all__ = ["router"]
