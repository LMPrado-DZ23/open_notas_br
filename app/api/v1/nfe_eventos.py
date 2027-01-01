"""Eventos de NF-e: cancelamento e carta de correção.

A UF vem da **chave**, não do corpo: aceitar UF do cliente permitiria pedir o cancelamento de uma nota do
Paraná ao autorizador de Goiás. O CNPJ do autor do evento vem do XML assinado do próprio documento — é o
emitente que existe de fato, não um campo que o chamador escolhe.

Autorização de acesso: a mesma das rotas de transmissão (`exigir_escopo_de_transmissao`) — cancelar é ato
fiscal, não leitura. Circuito por UF **separado do de consulta**: se o autorizador de evento cai, a consulta
continua funcionando.

Sem retentativa automática: evento repetido é tratado pelo autorizador com 573 (já registrado), e nós
devolvemos isso como sucesso idempotente. Repetir às cegas com sequência nova só produziria lixo.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from lxml import etree
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.nfe_emissao import obter_transporte
from app.certificates import service as certificados
from app.contingencia import svc
from app.contrato_v2.tipos import Estrito
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.identificadores import chave_da_rota
from app.core.marca_simulada import SobreDocumento
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import fault_no_evento
from app.core.transmissao import MODELO_NFCE as SLUG_NFCE
from app.core.transmissao import MODELO_NFE as SLUG_NFE
from app.core.transmissao import (
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.evento import TP_CANCELAMENTO, TP_CARTA_CORRECAO
from app.nfe.evento_servico import (
    DocumentoJaCancelado,
    DocumentoNaoAutorizado,
    EventoRecusado,
    cancelamento_com_prova,
    registrar,
)
from app.nfe.identidade import Identidade, do_xml, exigir_certificado_do_emitente
from app.nfe.transporte import (
    ErroSefazDefinitivo,
    ErroTransporte,
    TransporteSOAP,
    extrair_uf_emitente,
)
from app.nfe.validacao import ErroValidacaoNFe
from app.rbac.deps import Sujeito, exigir_permissao, sujeito_atual
from app.rbac.permissoes import Permissao

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
MODELO_NFCE = "65"


class CancelamentoIn(Estrito):
    justificativa: str = Field(
        min_length=15,
        max_length=255,
        description="15 a 255 caracteres (MOC 7.0 §4.9.1) — vai inteira para a SEFAZ",
    )


class CartaCorrecaoIn(Estrito):
    correcao: str = Field(
        min_length=15,
        max_length=1000,
        description="15 a 1000 caracteres (MOC 7.0 §4.10.1)",
    )


class EventoOut(SobreDocumento):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    registrado: bool = Field(description="true quando o evento está registrado no autorizador")
    ja_estava_registrado: bool = Field(
        default=False, description="true quando o autorizador respondeu 573 (duplicidade)"
    )
    cancelamento_a_confirmar: bool = Field(
        default=False,
        description=(
            "true quando o autorizador diz que o cancelamento já consta (573), ou o registra (135 ou 155) "
            "sem a prova completa, e a consulta de situação não trouxe a prova do evento: a nota não foi marcada como cancelada. Repita o pedido para consultar de novo"
        ),
    )


async def _url_evento(
    db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal, modelo: str = MODELO_NFE
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint de evento do modelo {modelo} para UF {uf} no ambiente {ambiente.value}"
            ),
        )
    return url


async def _url_consulta(
    db: AsyncSession, *, chave: str, uf: str, ambiente: AmbienteFiscal, modelo: str = MODELO_NFE
) -> str | None:
    """Consulta de situação, para provar o cancelamento que volta 573; sem endpoint, o cancelamento fica a confirmar.

    A NF-e autorizada pela SVC é consultada na SVC, que é quem tem o evento dela (a NFC-e não tem SVC).
    """
    if modelo == MODELO_NFE:
        try:
            destino = await svc.destino_da_chave(
                db,
                chave=chave,
                uf=uf,
                ambiente=tp_amb(ambiente),
                servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            )
        except ErroDeCliente:
            return None
        if destino is not None:
            return destino.url
    url: str | None = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        )
    )
    return url


async def _documento(
    db: AsyncSession, *, tenant_id: uuid.UUID, chave: str, tipo_documento: str = "nfe"
) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == tipo_documento,
        )
    )
    if documento is None:
        # 404, não 403: 403 confirmaria que a chave existe para outro tenant.
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=f"chave {chave}")
    return documento


def _emitente(documento: FiscalDocument) -> tuple[Identidade, str]:
    """Emitente (CNPJ ou CPF) e UF, lidos do XML assinado (não do pedido)."""
    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe="documento sem XML assinado: não há emitente para assinar o evento",
        )
    try:
        raiz = etree.fromstring(documento.xml_assinado.encode("utf-8"))
    except etree.XMLSyntaxError as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"XML do documento inválido: {exc}"
        ) from exc
    emitente = do_xml(raiz)
    uf = extrair_uf_emitente(raiz)
    if emitente is None or not uf:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe="XML do documento sem emit/CNPJ (ou emit/CPF) ou emit/enderEmit/UF",
        )
    return emitente, uf


async def registrar_evento(
    *,
    chave: str,
    tipo: str,
    texto: str,
    tenant: Tenant,
    ator: str,
    db: AsyncSession,
    transporte: TransporteSOAP,
    modelo: str = MODELO_NFE,
) -> EventoOut:
    """Registro de evento com prova, comum à NF-e (`/v1/nfe/{chave}/...`) e à NFC-e (`/v1/nfce/{chave}/cancelamento`):
    o modelo escolhe o documento, o endereço do autorizador e a trava de produção."""
    tipo_documento = "nfce" if modelo == MODELO_NFCE else "nfe"
    exigir_escopo_de_transmissao(tenant)
    chave = chave_da_rota(chave)  # forma canônica (aceita letras); o cOrgao do evento sai da chave
    documento = await _documento(
        db, tenant_id=tenant.id, chave=chave, tipo_documento=tipo_documento
    )
    documento_id, ambiente = documento.id, documento.ambiente
    exigir_producao_habilitada(
        tenant,
        modelo=SLUG_NFCE if modelo == MODELO_NFCE else SLUG_NFE,
        ambiente=documento.ambiente,
    )
    emitente, uf = _emitente(documento)
    # MOC 7.0 Anexo III §2.1.3.4 c) e d): a SVC registra só o cancelamento (110111) e só da NF-e que ela autorizou
    # (tpEmis 6/7 na chave); CC-e, demais eventos e a NFC-e (sem SVC) continuam no ambiente normal da UF.
    destino = (
        await svc.destino_da_chave(
            db,
            chave=chave,
            uf=uf,
            ambiente=tp_amb(documento.ambiente),
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
        if tipo == TP_CANCELAMENTO and modelo == MODELO_NFE
        else None
    )
    url = (
        destino.url
        if destino
        else await _url_evento(db, uf=uf, ambiente=documento.ambiente, modelo=modelo)
    )
    circuito = destino.svc if destino else uf
    url_consulta = await _url_consulta(
        db, chave=chave, uf=uf, ambiente=documento.ambiente, modelo=modelo
    )

    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    # Como na /v2, no CT-e e no MDF-e: CNPJ-base do emitente (213) ou o e-CPF dele (NT 2018.001 v1.10, 10.1 e 11.1).
    exigir_certificado_do_emitente(certificado, emitente)

    async def chamada():
        return await registrar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            tipo=tipo,
            texto=texto,
            cnpj=emitente.documento,
            url=url,
            id_lote=str(int(uuid.uuid4().int % 10**15)),
            certificado=certificado,
            transporte=transporte,
            tipo_documento=tipo_documento,
            url_consulta=url_consulta,
        )

    try:
        resultado = await executar(
            registro_padrao,
            chave_sefaz(circuito, "evento", ambiente=ambiente, modelo=modelo),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except ErroValidacaoNFe as exc:
        # O evento montado não passou na conferência local: nada saiu.
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=str(exc),
            detalhes=[{"regra": "leiaute do evento", "recebido": str(exc)[:500]}],
        ) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {circuito}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador de eventos não respondeu",
            pode_ter_sido_processada=True,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: não prova que o evento ficou de fora; a intenção fica, sem desfecho, até a consulta.
        raise fault_no_evento(exc) from None
    except DocumentoJaCancelado as exc:
        # A nota já está cancelada (pedido repetido ou concorrente): nada sai de novo. A repetição do mesmo evento
        # devolve o registro gravado; cancelada por outro evento (110112), não há o que cancelar.
        await db.rollback()
        # O rollback expira os objetos da sessão; quem chamou ainda usa o tenant (webhook, escopo).
        await db.refresh(tenant)
        gravado = await cancelamento_com_prova(db, documento_id, tipo)
        if gravado is None:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"a nota {chave} já foi cancelada por outro evento; nada foi enviado",
            ) from exc
        return EventoOut(
            chave=chave,
            tipo_evento=tipo,
            sequencia=gravado.sequencia,
            cstat=gravado.cstat or "",
            motivo=gravado.motivo,
            protocolo=gravado.protocolo_evento,
            registrado=True,
            ja_estava_registrado=True,
        )
    except DocumentoNaoAutorizado as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=f"documento {exc} não tem protocolo de autorização: não há o que cancelar",
        ) from exc
    except EventoRecusado as exc:
        await auditoria.registrar(
            db,
            acao=f"{tipo_documento}.evento.{tipo}.recusado",
            recurso_tipo=tipo_documento,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant.id,
            resultado="desfecho_pendente" if exc.desfecho_pendente else "recusado",
            detalhe={"cstat": exc.cstat, "motivo": exc.motivo},
        )
        await db.commit()
        if exc.desfecho_pendente:
            rota_da_consulta = "nfce" if tipo_documento == "nfce" else "nfe"
            raise exc.em_duvida(consultar=f"GET /v1/{rota_da_consulta}/{chave}/situacao") from exc
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"evento recusado pela SEFAZ (cStat {exc.cstat}): {exc.motivo or ''}".strip(),
        ) from exc

    await auditoria.registrar(
        db,
        acao=f"{tipo_documento}.evento.{tipo}.registrado",
        recurso_tipo=tipo_documento,
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant.id,
        resultado="a_confirmar" if resultado.cancelamento_a_confirmar else "registrado",
        detalhe={
            "cstat": resultado.cstat,
            "protocolo": resultado.protocolo,
            "sequencia": resultado.sequencia,
        },
    )
    await db.commit()
    metricas.registrar_evento(tipo=tipo, cstat=resultado.cstat)

    return EventoOut(
        chave=resultado.chave,
        tipo_evento=resultado.tipo_evento,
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


def _tenant_do_sujeito(sujeito: Sujeito) -> Tenant:
    """O tenant resolvido pela identidade (token ou API key). Sem tenant, é bug de dependência."""
    if sujeito.tenant is None:  # pragma: no cover - `sujeito_atual` sempre resolve um tenant
        raise RuntimeError("identidade sem tenant")
    return sujeito.tenant


@router.post(
    "/{chave}/cancelar",
    response_model=EventoOut,
    summary="Cancela a NF-e (evento 110111) — transmite ao autorizador",
    dependencies=[Depends(exigir_permissao(Permissao.NFE_CANCELAR))],
)
async def cancelar_nfe(
    chave: str,
    pedido: CancelamentoIn,
    sujeito: Sujeito = Depends(sujeito_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await registrar_evento(
        chave=chave,
        tipo=TP_CANCELAMENTO,
        texto=pedido.justificativa,
        tenant=_tenant_do_sujeito(sujeito),
        ator=sujeito.ator,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/{chave}/carta-correcao",
    response_model=EventoOut,
    dependencies=[Depends(exigir_permissao(Permissao.NFE_CARTA_CORRECAO))],
    summary="Registra carta de correção (evento 110110) — transmite ao autorizador",
)
async def carta_correcao_nfe(
    chave: str,
    pedido: CartaCorrecaoIn,
    sujeito: Sujeito = Depends(sujeito_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await registrar_evento(
        chave=chave,
        tipo=TP_CARTA_CORRECAO,
        texto=pedido.correcao,
        tenant=_tenant_do_sujeito(sujeito),
        ator=sujeito.ator,
        db=db,
        transporte=transporte,
    )


__all__ = ["router"]
