"""Consulta de situação e reconciliação de `SEM_CONF` — a rota que evita reenvio às cegas.

Dois caminhos:

- `POST /v1/nfe/{chave}/reconciliar`: consulta a chave, grava o protocolo e o `procNFe` se a SEFAZ disser que
  está autorizada, marca `NAO_CONSTA` quando a chave não existe, e deixa o resto como veio. É o que resolve o
  documento que ficou `SEM_CONF` por timeout.
- `GET /v1/nfe/{chave}/situacao`: só consulta e devolve o que a SEFAZ respondeu, sem alterar nada.

A consulta é **idempotente**, então usa retentativa e circuito. Autorização continua sem retry.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.contingencia import svc
from app.core import auditoria, servicos_soap
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.identificadores import chave_da_rota
from app.core.marca_simulada import SobreDocumento
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import evento_servico, reconciliacao
from app.nfe.consulta import SituacaoNFe, interpretar_retorno, montar_consSitNFe, validar_pedido
from app.nfe.retentativa import RetentativasEsgotadas, com_retentativa
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from notasbr.chave import modelo_da_chave

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"

#: `tpAmb` pedido na situação e no recibo. Régua (`ambiente_da_consulta`): documento do tenant gravado → o
#: ambiente dele, e o pedido só confirma; sem documento → homologação, a consulta pública de sempre; produção
#: exige documento do tenant e o escopo da transmissão.
TpAmbConsulta = Literal["1", "2"]
AMBIENTE_CONSULTA = Query(
    None,
    description=(
        "tpAmb consultado: 1 produção, 2 homologação. Omitido, vale o ambiente do documento deste tenant; "
        "sem documento, homologação. Produção exige documento deste tenant e chave com escopo `emissao`; "
        "valor divergente do documento é 422"
    ),
)
#: Consulta sem documento gravado: a situação pública que estas rotas sempre fizeram, só em homologação.
AMBIENTE_SEM_DOCUMENTO = AmbienteFiscal.HOMOLOGACAO


class SituacaoOut(SobreDocumento):
    chave: str = Field(min_length=44, max_length=44)
    cstat: str
    motivo: str | None = None
    autorizada: bool = False
    protocolo: str | None = None


class ReconciliacaoOut(SituacaoOut):
    xml_autorizado: str | None = Field(
        default=None, description="procNFe montado a partir do XML assinado + protNFe da consulta"
    )
    documento_autorizado: bool = Field(
        default=False, description="true só quando havia protocolo e o documento foi atualizado"
    )


async def _url_consulta(
    db: AsyncSession,
    *,
    uf: str,
    ambiente: AmbienteFiscal,
    modelo: str = MODELO_NFE,
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de consulta do modelo {modelo} para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def _destino_da_chave(
    db: AsyncSession, *, chave: str, uf: str, ambiente: AmbienteFiscal
) -> tuple[str, str]:
    """(URL, circuito) da consulta da NF-e: a SVC que a autorizou (`tpEmis` 6/7 da chave) ou a SEFAZ da UF.

    MOC 7.0 Anexo III §2.1.3.4 f): a SVC atende a consulta das NF-e que ela mesma autorizou, e o ambiente normal
    (o que está fora do ar quando se usa a SVC) não as conhece. O circuito acompanha o destino.
    """
    destino = await svc.destino_da_chave(
        db,
        chave=chave,
        uf=uf,
        ambiente=tp_amb(ambiente),
        servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
    )
    if destino is not None:
        return destino.url, destino.svc
    return await _url_consulta(db, uf=uf, ambiente=ambiente), uf


def ambiente_da_consulta(
    tenant: Tenant, *, gravado: AmbienteFiscal | None, pedido: str | None
) -> AmbienteFiscal:
    """Ambiente da situação/recibo: o do documento gravado do tenant; sem ele, homologação.

    O pedido divergente do documento é 422; produção sem documento do tenant é 404 (a chave ou o recibo não
    é deste tenant) — nunca homologação por omissão para um documento de produção, nem oráculo de produção
    com chave alheia.
    """
    if gravado is not None:
        if pedido is not None and ambiente_fiscal(pedido) is not gravado:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    f"ambiente pedido (tpAmb {pedido}) diverge do documento gravado ({gravado.value})"
                ),
            )
        ambiente = gravado
    elif pedido is None:
        ambiente = AMBIENTE_SEM_DOCUMENTO
    else:
        ambiente = ambiente_fiscal(pedido)
        if ambiente is AmbienteFiscal.PRODUCAO:
            raise ErroDeCliente(
                CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
                detalhe="consulta em produção exige documento deste tenant com esta chave ou recibo",
            )
    exigir_escopo_de_consulta(tenant, ambiente=ambiente)
    return ambiente


async def ambiente_gravado(db: AsyncSession, *condicoes) -> AmbienteFiscal | None:
    """Ambiente do primeiro documento que casa com as condições (sempre filtradas por tenant pelo chamador)."""
    valor = await db.scalar(select(FiscalDocument.ambiente).where(*condicoes).limit(1))
    return None if valor is None else AmbienteFiscal(valor)


def _validar_chave(chave: str, *, modelo: str | None = None, rotulo: str = "NF-e") -> str:
    chave = chave_da_rota(chave)
    if modelo is not None and modelo_da_chave(chave) != modelo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"chave de acesso não é {rotulo} modelo {modelo}",
        )
    return chave


def _validar_consulta(chave: str, bruto: bytes, *, ambiente: AmbienteFiscal) -> SituacaoNFe:
    # Raiz errada, DOCTYPE ou XML mal formado não chegam aqui: o `desenvelopar` do `ClienteSefaz` só entrega o
    # `retConsSitNFe` do serviço (registro de serviços) e recusa o resto como resposta inesperada (504 mapeado).
    situacao = interpretar_retorno(bruto)
    if situacao.chave != chave:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o autorizador devolveu situação para outra chave",
        )
    if situacao.ambiente != tp_amb(ambiente):
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador respondeu a consulta por outro ambiente; nada foi gravado",
        )
    return situacao


async def _protegido(
    *,
    uf_circuito: str,
    ambiente: AmbienteFiscal,
    modelo: str,
    chamada,
    transporte: TransporteSOAP,
) -> bytes:
    """Executa a chamada sob circuito + retentativa (consulta é idempotente) e devolve o XML fiscal."""
    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf_circuito, "consulta", ambiente=ambiente, modelo=modelo),
            lambda: com_retentativa(chamada),
            erros_transitorios=(ErroTransporte, RetentativasEsgotadas),
        )
    except CircuitoAberto as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf_circuito.upper()}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou. Não é repetido e nada é gravado. A exceção já vem só com o
        # código do Fault, desde `app/nfe/transporte.py` (`ClienteSefaz`): o texto, que pode repetir a chave com CPF,
        # não chega aqui.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta com SOAP Fault; nada foi gravado",
            motivo=f"SOAP Fault {exc.codigo or 'sem código'}",
            retryable=True,
        ) from None
    except (ErroTransporte, RetentativasEsgotadas) as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
        ) from exc
    return resposta.xml_fiscal


def falha_da_consulta(exc: Exception, *, consultar: str) -> ErroDeCliente:
    """A falha do autorizador numa consulta, que só lê e pode ser repetida. `pode_ter_sido_processada` fala da operação
    fiscal da nota, não desta consulta: sem resposta, a nota pode estar no autorizador, então é verdadeiro, e não se emite
    de novo até a consulta responder. Queda ou resposta que não se lê (HTML) são 504; o SOAP Fault é
    502 `AUTORIZADOR_RECUSOU`, retentável. O texto do Fault não chega aqui (só o código, `ClienteSefaz`)."""
    if isinstance(exc, ErroSefazDefinitivo):
        return consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta com SOAP Fault; nada foi gravado",
            motivo=f"SOAP Fault {exc.codigo or 'sem código'}",
            retryable=True,
            rota=consultar,
        )
    return consulta_sem_resposta(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=str(exc) or "o autorizador não respondeu",
        rota=consultar,
    )


@router.get(
    "/{chave}/situacao",
    response_model=SituacaoOut,
    summary="Consulta a situação da NF-e na SEFAZ",
)
async def situacao_nfe(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    ambiente: TpAmbConsulta | None = AMBIENTE_CONSULTA,
) -> SituacaoOut:
    """Se a chave é de uma NF-e sua, já autorizada aqui, a consulta que lista o cancelamento registrado grava a prova dele: a
    nota passa a cancelada, como no cancelamento pedido aqui. O 101, 102, 151 ou 155 sem o evento não muda o estado: o PDF
    passa a sair com "SITUAÇÃO A CONFIRMAR", e o 100 de outra consulta não tira a marca. Para a nota válida marcada por
    engano, `POST /v1/nfe/{chave}/reconciliar`. Resposta com o protocolo de outra autorização não grava nada."""
    chave = _validar_chave(chave)
    efetivo = ambiente_da_consulta(
        tenant,
        gravado=await ambiente_gravado(
            db,
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFE,
        ),
        pedido=ambiente,
    )
    url, circuito = await _destino_da_chave(db, chave=chave, uf=uf, ambiente=efetivo)
    pedido = montar_consSitNFe(chave=chave, ambiente=tp_amb(efetivo))
    validar_pedido(pedido)
    bruto = await _protegido(
        uf_circuito=circuito,
        ambiente=efetivo,
        modelo=MODELO_NFE,
        transporte=transporte,
        chamada=lambda: ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=pedido,
            servico=servicos_soap.NFE_CONSULTA_PROTOCOLO,
        ),
    )
    situacao = _validar_consulta(chave, bruto, ambiente=efetivo)
    await evento_servico.registrar_consulta(
        db,
        tenant_id=tenant.id,
        chave=chave,
        ambiente=efetivo,
        resposta=bruto,
        origem=Origem(tenant.api_key_prefix, "nfe.situacao"),
    )
    return SituacaoOut(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=situacao.autorizada,
        protocolo=situacao.protocolo,
    )


@router.post(
    "/{chave}/reconciliar",
    response_model=ReconciliacaoOut,
    summary="Reconcilia documento sem confirmação: consulta a chave e grava o veredito",
)
async def reconciliar_nfe(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> ReconciliacaoOut:
    """Também é por aqui que o emitente confirma a NF-e autorizada que uma consulta disse encerrada (101, 102, 151 ou 155) e
    cujo PDF sai com "SITUAÇÃO A CONFIRMAR". A marca só sai se a consulta nova responde 100 ou 150 com o protocolo gravado e não
    lista nenhum cancelamento; se ela lista o cancelamento registrado, a nota passa a cancelada; em qualquer outro caso a
    marca fica, e a resposta traz o código dela com `autorizada` falso. O pedido fica na trilha de auditoria. Nota
    autorizada sem a marca é 422.

    Nota sem resposta que o Fisco já cancelou (101, 151 ou 155): termina cancelada, se a resposta traz o protocolo da autorização
    e o evento de cancelamento. Faltando um dos dois, nada é gravado; consulte de novo mais tarde, sem reenviar a nota.
    """
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave)

    try:
        # O ambiente é o do documento gravado: documento de produção consulta produção.
        ambiente = await reconciliacao.ambiente_do_documento(
            db, tenant_id=tenant.id, chave=chave, modelo_esperado=MODELO_NFE
        )
        url, circuito = await _destino_da_chave(db, chave=chave, uf=uf, ambiente=ambiente)
        # Uma única chamada: quem consulta e grava é o serviço. Consultar aqui antes gastaria duas
        # requisições no autorizador para a mesma pergunta.
        resultado = await reconciliacao.reconciliar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            transporte=transporte,
            url=url,
            ambiente=tp_amb(ambiente),
            modelo_esperado=MODELO_NFE,
            confirmar=True,
            origem=Origem(tenant.api_key_prefix, "nfe.reconciliar"),
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a documento deste tenant",
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        raise falha_da_consulta(exc, consultar=f"POST /v1/nfe/{chave}/reconciliar") from None
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    if not (resultado.cancelada or resultado.confirmacao):
        metricas.registrar_emissao(
            autorizador=circuito.upper(),
            resultado="autorizada" if resultado.autorizada else "rejeitada",
        )
    await auditoria.registrar(
        db,
        acao="nfe.reconciliar",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=resultado.desfecho,
        detalhe={"chave": chave, "cstat": resultado.cstat, "uf": uf.upper()},
    )
    await db.commit()

    return ReconciliacaoOut(
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8") if resultado.xml_autorizado else None
        ),
        documento_autorizado=resultado.autorizada,
    )


__all__ = [
    "AMBIENTE_CONSULTA",
    "ReconciliacaoOut",
    "SituacaoOut",
    "TpAmbConsulta",
    "_protegido",
    "_url_consulta",
    "_validar_chave",
    "_validar_consulta",
    "ambiente_da_consulta",
    "ambiente_gravado",
    "router",
]
