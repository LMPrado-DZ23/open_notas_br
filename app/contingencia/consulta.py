"""Consulta da chave antes de retransmitir o documento emitido em contingência.

Um envio que ficou sem desfecho (queda da rede, processo que caiu) pode ter sido autorizado. Antes de reenviar, a rota
`/v1/contingencia/{chave}/transmitir` pergunta ao autorizador pela chave, com o serviço e a leitura que cada modelo já
tem: NF-e e NFC-e em `app.nfe.reconciliacao`; CT-e, CT-e OS e MDF-e em `app.transportes.reconciliacao`. A autorização
achada é gravada no documento por elas, com a prova (protocolo e `proc`); aqui só se diz o `cStat` a quem decide.

Só o 217 (não consta na base do autorizador) autoriza o reenvio.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from types import ModuleType

from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import servico as contingencia
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import autorizacao as cte_autorizacao
from app.cte import consulta_situacao as cte_consulta
from app.cteos import autorizacao as cteos_autorizacao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.webservice_sefaz import ServicoSefaz
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe import consulta_situacao as mdfe_consulta
from app.nfe import reconciliacao as reconciliacao_nfe
from app.nfe.consulta import CSTAT_NAO_CONSTA
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from app.transportes import reconciliacao as reconciliacao_transporte

#: Transporte: tipo do documento, serviço de consulta, módulo da consulta e módulo da prova (o mesmo de
#: `GET /v1/transportes/consulta`).
_TRANSPORTE: dict[str, tuple[str, ServicoSefaz, ModuleType, ModuleType]] = {
    "57": ("cte", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cte_autorizacao),
    "67": ("cteos", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cteos_autorizacao),
    "58": ("mdfe", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, mdfe_consulta, mdfe_autorizacao),
}
#: Queda, recusa do envelope, circuito aberto, resposta fora do leiaute, de outra chave ou com prova que não confere:
#: a consulta não disse nada sobre o documento.
_SEM_DESFECHO = (
    ErroTransporte,
    ErroSefazDefinitivo,
    CircuitoAberto,
    ErroValidacaoNFe,
    NfeProcInvalido,
    reconciliacao_transporte.RetornoInconsistente,
    ValueError,
)


class ConsultaSemDesfecho(Exception):
    """A consulta não respondeu sobre a chave: nada pode ser reenviado."""


@dataclass(frozen=True, slots=True)
class AlvoDaConsulta:
    """O que a consulta precisa, lido da linha antes de soltar a trava."""

    tenant_id: uuid.UUID
    modelo: str
    chave: str
    uf: str
    ambiente: str
    url: str


async def alvo_da_linha(sessao: AsyncSession, linha: DocumentoContingencia) -> AlvoDaConsulta:
    """Endpoint de consulta do autorizador normal; sem ele, 501 `TRANSMISSAO_NAO_DISPONIVEL` (nada é reenviado)."""
    servico = (
        _TRANSPORTE[linha.modelo][1]
        if linha.modelo in _TRANSPORTE
        else ServicoSefaz.NFE_CONSULTA_PROTOCOLO
    )
    url = await contingencia.url_do_servico(
        sessao,
        uf=linha.uf,
        modelo=linha.modelo,
        ambiente=linha.ambiente,
        servico=servico,
        rotulo="consulta da situação, que vem antes de reenviar",
    )
    return AlvoDaConsulta(
        tenant_id=linha.tenant_id,
        modelo=linha.modelo,
        chave=linha.chave,
        uf=linha.uf,
        ambiente=linha.ambiente,
        url=url,
    )


async def consultar(sessao: AsyncSession, alvo: AlvoDaConsulta, transporte: TransporteSOAP) -> str:
    """`cStat` da situação da chave; a autorização, se houver, já sai gravada no documento."""

    async def chamada() -> str:
        if alvo.modelo not in _TRANSPORTE:
            resultado = await reconciliacao_nfe.reconciliar(
                sessao,
                tenant_id=alvo.tenant_id,
                chave=alvo.chave,
                transporte=transporte,
                url=alvo.url,
                ambiente=alvo.ambiente,
                modelo_esperado=alvo.modelo,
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
            retorno=modulo.interpretar_retorno(resposta.elemento, chave=alvo.chave),
            montar_proc=autorizacao.montar_proc,
            validar_proc=autorizacao.validar_proc,
        )
        return aplicado.cstat

    try:
        return await executar(
            registro_padrao,
            chave_sefaz(alvo.uf, "consulta_situacao"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except _SEM_DESFECHO as exc:
        raise ConsultaSemDesfecho(type(exc).__name__) from exc


__all__ = [
    "CSTAT_NAO_CONSTA",
    "AlvoDaConsulta",
    "ConsultaSemDesfecho",
    "alvo_da_linha",
    "consultar",
]
