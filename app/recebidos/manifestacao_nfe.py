"""Manifestação do destinatário ligada ao documento recebido (ONB-222).

Reaproveita o envio que já existe (`app.nfe.manifestacao_servico.manifestar`: monta, assina por evento, valida no
`envConfRecebto_v1.00.xsd`, envia e grava em `nfe_manifestacoes` só o que o autorizador aceitou). O que muda é
de onde saem os dados: a chave, o **CNPJ do interessado** (quem recebeu a nota) e o **ambiente** vêm da linha
recebida, nunca do pedido. Manifestar nota que não está entre as recebidas do tenant é 404.

O endpoint é o `NFeRecepcaoEvento` do **Ambiente Nacional** (`webservices_sefaz`, UF `AN`): o evento vai com
`cOrgao` 90, que o `leiauteConfRecebto` manda usar para o AN, e a página oficial do portal lista o
`RecepcaoEvento` 4.00 na seção Ambiente Nacional (`data/endpoints_an.json`). A rota v1 usa a UF da chave; aqui
vale o AN, que é quem processa o evento de `cOrgao` 90.

Idempotência: repetir a manifestação que **vale** (mesmo tipo e justificativa da última conclusiva registrada, ou a
ciência já registrada) devolve o registro gravado sem transmitir. Repetir uma que outra já substituiu é evento novo: é o
exemplo da NT 2020.001 v1.60, item 3.E (confirma, desconhece e confirma de novo). O limite de 2 de cada tipo é do serviço.
A repetição também acerta a linha recebida, se o processo caiu entre o aceite e a atualização dela.

O 573 não prova nada (`app.nfe.manifestacao_servico`): a linha não vira manifestada, e o próximo pedido igual sai na
sequência seguinte.

Depois do aceite a linha recebida passa a mostrar a manifestação. A NF-e completa não vem daqui: o AN a entrega
na **próxima distribuição** depois da ciência (NT 2014.002 v1.40, §2, nota 1), e é a sincronização que
transforma o resumo em nota completa na mesma linha.
"""

from __future__ import annotations

from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.prova import instante
from app.core.idempotencia import travar
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.nfe.manifestacao import (
    CONCLUSIVAS,
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    TIPO_DESCONHECIMENTO,
    TIPO_NAO_REALIZADA,
)
from app.nfe.manifestacao_servico import CSTAT_REGISTRADO, manifestar
from app.nfe.transporte import TransporteSOAP
from app.recebidos.leitura_nfe import NS, PARSER

#: Vocabulário do contrato (ONB-222) → `tpEvento` do leiaute (`leiauteConfRecebto_v1.00.xsd`).
TIPOS: dict[str, str] = {
    "ciencia": TIPO_CIENCIA,
    "confirmacao": TIPO_CONFIRMACAO,
    "desconhecimento": TIPO_DESCONHECIMENTO,
    "nao_realizada": TIPO_NAO_REALIZADA,
}


def _justificativa(xml_evento: str) -> str:
    raiz = etree.fromstring(xml_evento.encode("utf-8"), PARSER)
    return " ".join("".join(raiz.itertext(f"{{{NS}}}xJust")).split())


async def _vigente(
    sessao: AsyncSession, linha: DocumentoRecebido, tipo_evento: str
) -> NfeManifestacao | None:
    """O registro que vale hoje: a última conclusiva ou, para a ciência, a última ciência."""
    tipos = CONCLUSIVAS if tipo_evento in CONCLUSIVAS else {tipo_evento}
    achado: NfeManifestacao | None = await sessao.scalar(
        select(NfeManifestacao)
        .where(
            NfeManifestacao.tenant_id == linha.tenant_id,
            NfeManifestacao.chave == linha.chave,
            NfeManifestacao.tipo_evento.in_(tipos),
            NfeManifestacao.ambiente == linha.ambiente,
            NfeManifestacao.cstat.in_(CSTAT_REGISTRADO),
        )
        .order_by(NfeManifestacao.created_at.desc(), NfeManifestacao.sequencia.desc())
        .limit(1)
    )
    return achado


def registrada_em(registro: NfeManifestacao) -> datetime:
    """`dhRegEvento` da autoridade; no registro anterior à migration 0081, a data em que foi gravado."""
    texto = (
        etree.fromstring(registro.proc_evento.encode("utf-8"), PARSER).findtext(
            f"{{{NS}}}retEvento/{{{NS}}}infEvento/{{{NS}}}dhRegEvento"
        )
        if registro.proc_evento
        else None
    )
    return (instante(texto) or registro.created_at).astimezone(UTC)


async def manifestar_recebido(
    sessao: AsyncSession,
    linha: DocumentoRecebido,
    *,
    tipo: str,
    justificativa: str | None,
    url: str,
    certificado: object,
    transporte: TransporteSOAP,
    quando: datetime,
) -> tuple[NfeManifestacao, bool]:
    """Envia (ou reconhece já enviada) a manifestação e atualiza a linha recebida. Comita.

    Devolve o registro e se ele já existia no autorizador.
    """
    tipo_evento = TIPOS[tipo]
    # Antes de olhar o que já foi registrado: duas iguais ao mesmo tempo gastariam as duas sequências do tipo.
    await travar(sessao, linha.tenant_id, linha.chave)
    vigente = await _vigente(sessao, linha, tipo_evento)
    if (
        vigente is not None
        and vigente.tipo_evento == tipo_evento
        and _justificativa(vigente.xml_evento) == " ".join((justificativa or "").split())
    ):
        # A ciência não substitui a conclusiva que a linha já mostra.
        if tipo_evento in CONCLUSIVAS or linha.manifestacao is None:
            linha.manifestacao = tipo
            linha.manifestacao_em = registrada_em(vigente)
        await sessao.commit()
        return vigente, True

    enviada = await manifestar(
        sessao,
        tenant_id=linha.tenant_id,
        chave=linha.chave,
        tipo=tipo_evento,
        cnpj=linha.cnpj,
        url=url,
        ambiente=linha.ambiente,
        certificado=certificado,
        transporte=transporte,
        justificativa=justificativa,
        quando=quando,
    )
    if enviada.cstat in CSTAT_REGISTRADO:
        linha.manifestacao = tipo
        linha.manifestacao_em = registrada_em(enviada.registro)
        await sessao.commit()
    return enviada.registro, enviada.ja_estava_registrada


__all__ = ["TIPOS", "manifestar_recebido", "registrada_em"]
