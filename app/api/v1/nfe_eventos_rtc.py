"""Rota dos eventos RTC da reforma: registrar e consultar o histórico por chave.

Mesma estrutura da manifestação: a URL vem da tabela `webservices_sefaz` (`NFeRecepcaoEvento`) e, se não houver
linha para a UF/ambiente, a rota **recusa** com `TRANSMISSAO_NAO_DISPONIVEL` em vez de inventar host (A4).

O que o motor **não** decide: `CST` e `cClassTrib` da nota (vêm da emissão) e o `nItem`. O evento é sobre um item
que já existe; a rota não escolhe item por conta própria.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.contrato_v2.tipos import Estrito
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import chave_da_rota
from app.core.retorno_de_evento import fault_no_evento
from app.core.transmissao import MODELO_NFE as SLUG_NFE
from app.core.transmissao import exigir_producao_habilitada
from app.core.ufs import sigla_de
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.eventos_rtc import AMBIENTE_NACIONAL, EVENTOS, ErroEventoRTC
from app.nfe.eventos_rtc_servico import (
    EventoRTCRecusado,
    eventos_da_chave,
    registrar,
)
from app.nfe.identidade import do_certificado, exigir_cpf_cadastrado
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.rbac.deps import Sujeito, exigir_permissao, sujeito_atual
from app.rbac.permissoes import Permissao

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
TipoEventoRTC = Literal["112110", "112120", "112130", "112140", "112150", "211122", "211134"]
#: NT 2026.011 v1.00, seção 2.1 (p. 6): "Os eventos desta NT serão autorizados na SVRS (SEFAZ Virtual do Rio Grande do
#: Sul), com exceção do evento 211122 [...], que será autorizado no Ambiente Nacional da NF-e". Todos os tipos desta
#: rota estão na lista da seção 2.1: 112110 a 112150 e 211134 vão à SVRS; o 211122 vai ao AN (linha `AN`). O endpoint
#: da SVRS é a linha de `NFeRecepcaoEvento` (modelo 55) com `autorizador = 'SVRS'`, nunca a UF da chave.
UF_AMBIENTE_NACIONAL = "AN"
AUTORIZADOR_SVRS = "SVRS"


class CreditoCbsIn(Estrito):
    """`gCreditoCBS` do 211122 (NT 2026.011, 2.13): um por item da NF-e."""

    numero_item: str = Field(pattern=r"^[1-9][0-9]{0,2}$", description="nItem da NF-e (1 a 990)")
    valor: Decimal = Field(
        ge=0, max_digits=15, decimal_places=2, description="vCredCBS, até 2 casas"
    )


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte HTTP real com o A1 do tenant (mTLS), montado pelo ponto único do cofre.

    O tenant é o que a rota já autenticou (token ou API key). Testes sobrescrevem esta dependência.
    Abertura preguiçosa: sem A1 ativo, `CERTIFICADO_AUSENTE` na primeira chamada de rede, antes de conectar.
    """
    return TransporteDoTenant(db, tenant.id, operacao="evento_rtc")


class EventoRTCIn(Estrito):
    tipo: TipoEventoRTC = Field(
        description=(
            "112110 efetivo pagamento; 112120 importação ALC/ZFM; 112130 perecimento no transporte do "
            "fornecedor; 112140 fornecimento não realizado; 112150 nova previsão de entrega; 211122 "
            "crédito de CBS na devolução de venda anterior a 2027 (Ambiente Nacional); 211134 aceite de crédito "
            "por nota de débito (NT 2026.011 v1.00)"
        )
    )
    numero_item: str | None = Field(
        default=None,
        max_length=3,
        description="nItem da NF-e; obrigatório em 112120, 112130 e 112140",
    )
    quantidade: Decimal | None = Field(default=None, description="obrigatória em 112120/130/140")
    unidade: str | None = Field(
        default=None, max_length=6, description="obrigatória em 112120/130/140"
    )
    valor_ibs: Decimal | None = Field(
        default=None, description="vIBS do item no evento; obrigatório em 112120/130/140"
    )
    valor_cbs: Decimal | None = Field(
        default=None, description="vCBS do item no evento; obrigatório em 112120/130/140"
    )
    valor_ibs_estorno: Decimal | None = Field(
        default=None, description="obrigatório em 112130: crédito a estornar"
    )
    valor_cbs_estorno: Decimal | None = Field(
        default=None, description="obrigatório em 112130: crédito a estornar"
    )
    ind_quitacao: str | None = Field(default=None, max_length=1, description="só 112110")
    data_previsao_entrega: str | None = Field(
        default=None, max_length=10, description="só 112150, no formato AAAA-MM-DD"
    )
    tipo_autor: Literal["1", "2"] | None = Field(
        default=None,
        description="211122 e 211134: 1 emitente, 2 destinatário (obrigatório no 211122; o 211134 é sempre 2)",
    )
    uf_autor: str | None = Field(
        default=None,
        pattern=r"^[A-Z]{2}$",
        description="UF do autor quando ele é o destinatário (tpAutor 2): vira o cOrgaoAutor",
    )
    ind_aceitacao: Literal["0", "1"] | None = Field(
        default=None, description="só 211134: 0 não aceite, 1 aceite"
    )
    creditos_cbs: list[CreditoCbsIn] | None = Field(
        default=None, min_length=1, max_length=990, description="só 211122: crédito de CBS por item"
    )
    ambiente: Literal["1", "2"] = "2"


class EventoRTCOut(BaseModel):
    chave: str
    tipo_evento: str
    descricao: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    ja_estava_registrado: bool


class EventoRTCRegistradoOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    registrado_em: datetime


class HistoricoRtcOut(BaseModel):
    chave: str
    eventos: list[EventoRTCRegistradoOut]


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: str) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint de eventos de NF-e cadastrado para {uf} no ambiente {ambiente}: "
                "o evento da reforma não é enviado para host inventado"
            ),
        )
    return url


async def _url_svrs(db: AsyncSession, *, ambiente: str) -> str:
    """Endpoint de eventos da SVRS (NT 2026.011, 2.1): única URL das linhas com `autorizador = 'SVRS'`.

    Sem linha, ou com URLs diferentes entre as linhas (tabela incoerente), recusa: não escolhe host (A4).
    """
    urls = set(
        await db.scalars(
            select(WebserviceSefaz.url).where(
                WebserviceSefaz.modelo == MODELO_NFE,
                WebserviceSefaz.ambiente == ambiente,
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.autorizador == AUTORIZADOR_SVRS,
            )
        )
    )
    if len(urls) != 1:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint único de eventos da SVRS no ambiente {ambiente} ({len(urls)} cadastrado(s)): os "
                "eventos da reforma são autorizados na SVRS (NT 2026.011, 2.1) e o host não é inventado"
            ),
        )
    return urls.pop()


def _chave_valida(chave: str) -> str:
    return chave_da_rota(chave)


def _tenant_do_sujeito(sujeito: Sujeito) -> Tenant:
    """Tenant resolvido pela identidade (token ou API key)."""
    if sujeito.tenant is None:  # pragma: no cover
        raise RuntimeError("identidade sem tenant")
    return sujeito.tenant


@router.post(
    "/{chave}/eventos-rtc",
    response_model=EventoRTCOut,
    dependencies=[Depends(exigir_permissao(Permissao.NFE_EVENTO_RTC))],
    summary="Registra um evento da reforma (IBS/CBS) na NF-e já emitida",
)
async def registrar_evento_rtc(
    pedido: EventoRTCIn,
    chave: str = Path(min_length=44, max_length=44),
    sujeito: Sujeito = Depends(sujeito_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoRTCOut:
    chave = _chave_valida(chave)
    tenant = _tenant_do_sujeito(sujeito)
    exigir_producao_habilitada(tenant, modelo=SLUG_NFE, ambiente=ambiente_fiscal(pedido.ambiente))

    registro_certificado = await certificados.ativo(db, tenant.id)
    if registro_certificado is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento é assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_certificado, operacao="assinatura")
    # Autor do evento = titular do certificado: CNPJ (e-CNPJ) ou CPF (e-CPF). NT 2026.011 v1.00: P10/P11 e, nos 7
    # eventos gerados aqui, "CNPJ/CPF do Autor" nas regras de validação; o CPF tem de estar cadastrado no tenant.
    titular = do_certificado(certificado)
    if titular is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="certificado sem CNPJ nem CPF no titular: não há autor para assinar o evento",
        )
    if titular.tipo == "CPF":
        await exigir_cpf_cadastrado(db, tenant.id, titular.documento)
    cnpj = titular.documento

    uf = sigla_de(chave[:2])
    url = (
        await _url_evento(db, uf=UF_AMBIENTE_NACIONAL, ambiente=pedido.ambiente)
        if pedido.tipo in AMBIENTE_NACIONAL
        else await _url_svrs(db, ambiente=pedido.ambiente)
    )
    creditos = (
        {credito.numero_item: credito.valor for credito in pedido.creditos_cbs}
        if pedido.creditos_cbs is not None
        else None
    )
    if pedido.creditos_cbs is not None and len(creditos or {}) != len(pedido.creditos_cbs):
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="creditos_cbs repete numero_item")

    try:
        resultado = await registrar(
            db,
            tenant_id=_tenant_do_sujeito(sujeito).id,
            chave=chave,
            tipo=pedido.tipo,
            cnpj=cnpj,
            uf=uf,
            url=url,
            ambiente=pedido.ambiente,
            certificado=certificado,
            transporte=transporte,
            numero_item=pedido.numero_item,
            quantidade=pedido.quantidade,
            unidade=pedido.unidade,
            valor_ibs=pedido.valor_ibs,
            valor_cbs=pedido.valor_cbs,
            valor_ibs_estorno=pedido.valor_ibs_estorno,
            valor_cbs_estorno=pedido.valor_cbs_estorno,
            ind_quitacao=pedido.ind_quitacao,
            data_previsao_entrega=pedido.data_previsao_entrega,
            tipo_autor=pedido.tipo_autor,
            uf_autor=pedido.uf_autor,
            ind_aceitacao=pedido.ind_aceitacao,
            creditos_cbs=creditos,
        )
    except ErroEventoRTC as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    except EventoRTCRecusado as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"autorizador recusou o evento da reforma: {exc.cstat} {exc.motivo or ''}".strip(),
        ) from exc
    except ErroSefazDefinitivo as exc:
        # O SOAP Fault não prova que o evento ficou de fora (regra única do Fault no evento).
        raise fault_no_evento(exc) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"falha de transporte ao registrar evento da reforma: {exc}",
            pode_ter_sido_processada=True,
        ) from exc

    return EventoRTCOut(
        chave=resultado.chave,
        tipo_evento=resultado.tipo_evento,
        descricao=EVENTOS[resultado.tipo_evento][0],
        sequencia=resultado.sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        ja_estava_registrado=resultado.ja_estava_registrado,
    )


@router.get(
    "/{chave}/eventos-rtc",
    response_model=HistoricoRtcOut,
    summary="Histórico de eventos da reforma registrados do tenant para a chave",
)
async def historico_rtc(
    chave: str = Path(min_length=44, max_length=44),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> HistoricoRtcOut:
    chave = _chave_valida(chave)
    registros = await eventos_da_chave(db, tenant.id, chave)
    return HistoricoRtcOut(
        chave=chave,
        eventos=[
            EventoRTCRegistradoOut(
                chave=registro.chave,
                tipo_evento=registro.tipo_evento,
                sequencia=registro.sequencia,
                cstat=registro.cstat,
                motivo=registro.motivo,
                protocolo=registro.protocolo,
                registrado_em=registro.created_at,
            )
            for registro in registros
        ],
    )
