"""Consulta da chave antes de retransmitir o documento emitido em contingência.

Um envio que ficou sem desfecho (queda da rede, processo que caiu) pode ter sido autorizado. Antes de reenviar, a rota
`/v1/contingencia/{chave}/transmitir` pergunta ao autorizador pela chave, com o serviço e a leitura que cada modelo já
tem: NF-e e NFC-e em `app.nfe.reconciliacao`; CT-e, CT-e OS e MDF-e em `app.transportes.reconciliacao`; NFCom, NFAg e
NFGás em `app.dfe_servicos.servico`; NF3e em `app.nf3e.servico`; BP-e e DC-e em `app.bpe.servico` e `app.dce.servico`. A autorização achada é gravada no documento por elas, com a
prova (protocolo e `proc`); aqui só se diz o `cStat` a quem decide.

Só o 217 (não consta na base do autorizador) autoriza o reenvio.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from types import ModuleType

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bpe import ErroBPe
from app.bpe import servico as bpe
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import NUCLEO
from app.contrato_v2.simulador_contingencia import URL_SIMULADOR, circuito_simulado
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import autorizacao as cte_autorizacao
from app.cte import consulta_situacao as cte_consulta
from app.cteos import autorizacao as cteos_autorizacao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dce import ErroDCe
from app.dce import servico as dce
from app.dce import servicos as dce_servicos
from app.dfe_servicos import servico as nucleo
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe import consulta_situacao as mdfe_consulta
from app.nf3e import MODELO as MODELO_NF3E
from app.nf3e import ErroNF3e
from app.nf3e import servico as nf3e
from app.nfe import reconciliacao as reconciliacao_nfe
from app.nfe.consulta import CSTAT_NAO_CONSTA
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import ErroValidacaoNFe
from app.transportes import reconciliacao as reconciliacao_transporte

#: Transporte: tipo do documento, serviço de consulta, módulo da consulta e módulo da prova (o mesmo de
#: `GET /v1/transportes/consulta`).
_TRANSPORTE: dict[str, tuple[str, ServicoSefaz, ModuleType, ModuleType]] = {
    "57": ("cte", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cte_autorizacao),
    "67": ("cteos", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cteos_autorizacao),
    "58": ("mdfe", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, mdfe_consulta, mdfe_autorizacao),
}
#: Serviço de consulta de cada modelo; os que faltam (55 e 65) são os da NF-e.
_SERVICO: dict[str, ServicoSefaz] = {
    **{modelo: servico for modelo, (_, servico, _, _) in _TRANSPORTE.items()},
    **{modelo: perfil.ws_consulta for modelo, perfil in NUCLEO.items()},
    str(MODELO_NF3E): ServicoSefaz.NF3E_CONSULTA,
    "63": ServicoSefaz.BPE_CONSULTA,
}
#: Modelos com a consulta e a prova no serviço do próprio documento.
_DE_SERVICOS = {*NUCLEO, str(MODELO_NF3E), "63", "99"}
#: Queda, recusa do envelope, circuito aberto, resposta fora do leiaute, de outra chave ou com prova que não confere:
#: a consulta não disse nada sobre o documento. Nem a que terminou com a chave em outro documento.
_SEM_DESFECHO = (
    ErroTransporte,
    ErroSefazDefinitivo,
    CircuitoAberto,
    ErroValidacaoNFe,
    ErroNF3e,
    ErroBPe,
    ErroDCe,
    NfeProcInvalido,
    reconciliacao_nfe.DocumentoNaoEncontrado,
    reconciliacao_transporte.RetornoInconsistente,
    ValueError,
)


class ConsultaSemDesfecho(Exception):
    """A consulta não respondeu sobre a chave: nada pode ser reenviado."""


class ChaveDeOutroXml(ConsultaSemDesfecho):
    """A chave está autorizada para um XML que nenhuma tentativa da venda assinou (`app.api.v2.devolucao`)."""


@dataclass(frozen=True, slots=True)
class AlvoDaConsulta:
    """O que a consulta precisa, lido da linha antes de soltar a trava."""

    tenant_id: uuid.UUID
    modelo: str
    chave: str
    uf: str
    ambiente: str
    url: str
    #: Circuito próprio (a simulação do `/v2`); sem ele, o do autorizador da UF.
    circuito: str | None = None


async def alvo_da_linha(
    sessao: AsyncSession, linha: DocumentoContingencia, *, simulada: bool = False
) -> AlvoDaConsulta:
    """Endpoint de consulta do autorizador normal; sem ele, 501 `TRANSMISSAO_NAO_DISPONIVEL` (nada é reenviado)."""
    if simulada:
        url = URL_SIMULADOR
    elif linha.modelo == "99":
        # A DC-e tem autorizador único, fora de `webservices_sefaz` (ADR 0030).
        url = dce_servicos.url(dce_servicos.CONSULTA, tp_amb=linha.ambiente)
    else:
        url = await contingencia.url_do_servico(
            sessao,
            uf=linha.uf,
            modelo=linha.modelo,
            ambiente=linha.ambiente,
            servico=_SERVICO.get(linha.modelo, ServicoSefaz.NFE_CONSULTA_PROTOCOLO),
            rotulo="consulta da situação, que vem antes de reenviar",
        )
    return AlvoDaConsulta(
        tenant_id=linha.tenant_id,
        modelo=linha.modelo,
        chave=linha.chave,
        uf=linha.uf,
        ambiente=linha.ambiente,
        url=url,
        circuito=circuito_simulado("consulta") if simulada else None,
    )


async def _consultar_de_servicos(
    sessao: AsyncSession, alvo: AlvoDaConsulta, transporte: TransporteSOAP, ator: str
) -> str:
    """NFCom, NFAg, NFGás, NF3e, BP-e e DC-e: a reconsulta do próprio documento, que relê com trava e grava o que a resposta prova."""
    documento = (
        await sessao.scalars(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == alvo.tenant_id, FiscalDocument.chave == alvo.chave
            )
        )
    ).one()
    if alvo.modelo in NUCLEO:
        situacao = await nucleo.consultar(
            NUCLEO[alvo.modelo], sessao, documento, transporte=transporte, url=alvo.url
        )
        await sessao.commit()
        return situacao.cstat
    if alvo.modelo in ("63", "99"):
        servico = bpe if alvo.modelo == "63" else dce
        cstat = (
            await servico.consultar(sessao, documento, transporte=transporte, url=alvo.url)
        ).cstat
        await sessao.commit()
        return cstat
    return (
        await nf3e.reconsultar(sessao, documento, transporte=transporte, url=alvo.url, ator=ator)
    ).cstat


async def consultar(
    sessao: AsyncSession,
    alvo: AlvoDaConsulta,
    transporte: TransporteSOAP,
    *,
    origem: Origem,
) -> str:
    """`cStat` da situação da chave; a autorização, se houver, já sai gravada no documento (na NF-e e na NFC-e, no da
    tentativa que assinou o XML autorizado, com a chave: `app.api.v2.devolucao`). `origem` vai para a trilha da devolução,
    do cancelamento que a consulta achar e do pedido de evento que ela soltar."""

    async def chamada() -> str:
        if alvo.modelo in _DE_SERVICOS:
            return await _consultar_de_servicos(sessao, alvo, transporte, origem.ator)
        if alvo.modelo not in _TRANSPORTE:
            resultado = await reconciliacao_nfe.reconciliar(
                sessao,
                tenant_id=alvo.tenant_id,
                chave=alvo.chave,
                transporte=transporte,
                url=alvo.url,
                ambiente=alvo.ambiente,
                modelo_esperado=alvo.modelo,
                origem=origem,
            )
            return resultado.cstat
        tipo, _, modulo, autorizacao = _TRANSPORTE[alvo.modelo]
        resposta = await modulo.consultar_situacao(
            ClienteSefaz(transporte), url=alvo.url, chave=alvo.chave, ambiente=alvo.ambiente
        )
        aplicado = await reconciliacao_transporte.aplicar_retorno(
            sessao,
            tenant_id=alvo.tenant_id,
            tipo_documento=tipo,
            chave=alvo.chave,
            ambiente=alvo.ambiente,
            retorno=modulo.interpretar_retorno(
                resposta.elemento, chave=alvo.chave, ambiente=alvo.ambiente
            ),
            montar_proc=autorizacao.montar_proc,
            validar_proc=autorizacao.validar_proc,
            origem=origem,
        )
        return aplicado.cstat

    try:
        return await executar(
            registro_padrao,
            alvo.circuito
            or chave_sefaz(
                alvo.uf, "consulta_situacao", ambiente=alvo.ambiente, modelo=alvo.modelo
            ),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except reconciliacao_nfe.ProtocoloDeOutraAssinatura as exc:
        raise ChaveDeOutroXml(type(exc).__name__) from exc
    except _SEM_DESFECHO as exc:
        raise ConsultaSemDesfecho(type(exc).__name__) from exc


__all__ = [
    "CSTAT_NAO_CONSTA",
    "AlvoDaConsulta",
    "ChaveDeOutroXml",
    "ConsultaSemDesfecho",
    "alvo_da_linha",
    "consultar",
]
