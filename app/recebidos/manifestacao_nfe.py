"""Manifestação do destinatário ligada ao documento recebido (ONB-222).

Reaproveita o envio que já existe (`app.nfe.manifestacao_servico.manifestar`: monta, assina por evento, valida no
`envConfRecebto_v1.00.xsd`, envia e grava em `nfe_manifestacoes` só o que o autorizador aceitou). O que muda é
de onde saem os dados: a chave, o **CNPJ do interessado** (quem recebeu a nota) e o **ambiente** vêm da linha
recebida, nunca do pedido. Manifestar nota que não está entre as recebidas do tenant é 404.

O endpoint é o `NFeRecepcaoEvento` do **Ambiente Nacional** (`webservices_sefaz`, UF `AN`): o evento vai com
`cOrgao` 90, que o `leiauteConfRecebto` manda usar para o AN, e a página oficial do portal lista o
`RecepcaoEvento` 4.00 na seção Ambiente Nacional (`data/endpoints_an.json`). A rota v1 usa a UF da chave; aqui
vale o AN, que é quem processa o evento de `cOrgao` 90.

Idempotência: a manifestação igual (tipo e justificativa) à que vale hoje no mesmo ambiente devolve o registro gravado
sem transmitir de novo (e preenche a linha se ela estiver vazia: caso de queda entre o aceite e a atualização). Igual a
uma anterior, já substituída por outra, é um evento novo: a NT 2020.001 v1.60 (3.E) dá o exemplo de confirmar,
desconhecer e confirmar de novo. O limite é de dois por tipo, e o prazo, o da cláusula 15ª-C (`manifestacao_servico`).

Depois do aceite a linha recebida passa a mostrar a manifestação. A NF-e completa não vem daqui: o AN a entrega
na **próxima distribuição** depois da ciência (NT 2014.002 v1.40, §2, nota 1), e é a sincronização que
transforma o resumo em nota completa na mesma linha.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.nfe.manifestacao import (
    CONCLUSIVAS,
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    TIPO_DESCONHECIMENTO,
    TIPO_NAO_REALIZADA,
)
from app.nfe.manifestacao_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO, manifestar
from app.nfe.transporte import TransporteSOAP
from app.recebidos.leitura_nfe import NS, PARSER

#: Vocabulário do contrato (ONB-222) → `tpEvento` do leiaute (`leiauteConfRecebto_v1.00.xsd`).
TIPOS: dict[str, str] = {
    "ciencia": TIPO_CIENCIA,
    "confirmacao": TIPO_CONFIRMACAO,
    "desconhecimento": TIPO_DESCONHECIMENTO,
    "nao_realizada": TIPO_NAO_REALIZADA,
}


@dataclass(frozen=True, slots=True)
class ManifestacaoDoRecebido:
    tipo: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    registrada_em: datetime
    ja_estava_registrada: bool


def _justificativa(xml_evento: str) -> str:
    raiz = etree.fromstring(xml_evento.encode("utf-8"), PARSER)
    return " ".join("".join(raiz.itertext(f"{{{NS}}}xJust")).split())


async def _ja_aceita(
    sessao: AsyncSession, linha: DocumentoRecebido, *, tipo_evento: str, justificativa: str
) -> NfeManifestacao | None:
    """A manifestação que vale hoje, se for a pedida. A ciência não disputa com as finais: é comparada só com ciência."""
    tipos = CONCLUSIVAS if tipo_evento in CONCLUSIVAS else {tipo_evento}
    atual = await sessao.scalar(
        select(NfeManifestacao)
        .where(
            NfeManifestacao.tenant_id == linha.tenant_id,
            NfeManifestacao.chave == linha.chave,
            NfeManifestacao.tipo_evento.in_(tipos),
            NfeManifestacao.ambiente == linha.ambiente,
            NfeManifestacao.cstat.in_(CSTAT_SUCESSO | CSTAT_JA_REGISTRADO),
        )
        .order_by(NfeManifestacao.created_at.desc(), NfeManifestacao.sequencia.desc())
        .limit(1)
    )
    if (
        atual is None
        or atual.tipo_evento != tipo_evento
        or _justificativa(atual.xml_evento) != " ".join(justificativa.split())
    ):
        return None
    return atual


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
) -> ManifestacaoDoRecebido:
    """Envia (ou reconhece já enviada) a manifestação e atualiza a linha recebida. Comita."""
    tipo_evento = TIPOS[tipo]
    anterior = await _ja_aceita(
        sessao, linha, tipo_evento=tipo_evento, justificativa=justificativa or ""
    )
    if anterior is not None:
        if linha.manifestacao is None:
            linha.manifestacao = tipo
            linha.manifestacao_em = anterior.created_at
        resultado = ManifestacaoDoRecebido(
            tipo=tipo,
            tipo_evento=tipo_evento,
            sequencia=anterior.sequencia,
            cstat=anterior.cstat,
            motivo=anterior.motivo,
            protocolo=anterior.protocolo,
            registrada_em=anterior.created_at,
            ja_estava_registrada=True,
        )
        await sessao.commit()
        return resultado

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
    resultado = ManifestacaoDoRecebido(
        tipo=tipo,
        tipo_evento=tipo_evento,
        sequencia=enviada.sequencia,
        cstat=enviada.cstat,
        motivo=enviada.motivo,
        protocolo=enviada.protocolo,
        registrada_em=quando,
        ja_estava_registrada=enviada.ja_estava_registrada,
    )
    # Vale a última manifestação aceita (ONB-222): a linha mostra o que acabou de ser registrado.
    linha.manifestacao = tipo
    linha.manifestacao_em = resultado.registrada_em
    await sessao.commit()
    return resultado


__all__ = ["TIPOS", "ManifestacaoDoRecebido", "manifestar_recebido"]
