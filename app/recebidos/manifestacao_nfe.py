"""Manifestação do destinatário ligada ao documento recebido (ONB-222).

Reaproveita o envio que já existe (`app.nfe.manifestacao_servico.manifestar`: monta, assina por evento, valida no
`envConfRecebto_v1.00.xsd`, envia e grava em `nfe_manifestacoes` só o que o autorizador aceitou). O que muda é
de onde saem os dados: a chave, o **CNPJ do interessado** (quem recebeu a nota) e o **ambiente** vêm da linha
recebida, nunca do pedido. Manifestar nota que não está entre as recebidas do tenant é 404.

O endpoint é o `NFeRecepcaoEvento` do **Ambiente Nacional** (`webservices_sefaz`, UF `AN`): o evento vai com
`cOrgao` 90, que o `leiauteConfRecebto` manda usar para o AN, e a página oficial do portal lista o
`RecepcaoEvento` 4.00 na seção Ambiente Nacional (`data/endpoints_an.json`). A rota v1 usa a UF da chave; aqui
vale o AN, que é quem processa o evento de `cOrgao` 90.

Idempotência, vigência e dúvida são do serviço (`app.nfe.manifestacao_servico`): repetir a que vale não transmite; repetir
uma que outra já substituiu é evento novo (NT 2020.001 v1.60, item 3.E); e a que ficou sem resposta ou em 573 não é prova nem
gasta outra sequência. O que a nota mostra vem dos registros, e não da chamada que terminou por último (`acertar_nota`): a
ciência que volta depois da confirmação não a esconde, e a repetição acerta a linha se o processo caiu entre o registro e a
atualização dela. `incertas` diz de quais notas a última manifestação está em dúvida.

Depois do aceite a linha recebida passa a mostrar a manifestação. A NF-e completa não vem daqui: o AN a entrega
na **próxima distribuição** depois da ciência (NT 2014.002 v1.40, §2, nota 1), e é a sincronização que
transforma o resumo em nota completa na mesma linha.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1
from app.contrato_v2.prova import instante
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.nfe.manifestacao import (
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    TIPO_DESCONHECIMENTO,
    TIPO_NAO_REALIZADA,
)
from app.nfe.manifestacao_servico import em_duvida, manifestar, ultima_registrada
from app.nfe.transporte import TransporteSOAP
from app.recebidos.leitura_nfe import NS, PARSER
from app.recebidos.repositorio import MODELO_NFE

#: Vocabulário do contrato (ONB-222) → `tpEvento` do leiaute (`leiauteConfRecebto_v1.00.xsd`).
TIPOS: dict[str, str] = {
    "ciencia": TIPO_CIENCIA,
    "confirmacao": TIPO_CONFIRMACAO,
    "desconhecimento": TIPO_DESCONHECIMENTO,
    "nao_realizada": TIPO_NAO_REALIZADA,
}
NOMES = {codigo: nome for nome, codigo in TIPOS.items()}


async def incertas(sessao: AsyncSession, linhas: Sequence[DocumentoRecebido]) -> set[uuid.UUID]:
    """Das linhas dadas (todas do mesmo tenant), as de última manifestação sem prova."""
    notas = [linha for linha in linhas if linha.modelo == MODELO_NFE]
    if not notas:
        return set()
    gravadas = list(
        await sessao.scalars(
            select(NfeManifestacao).where(
                NfeManifestacao.tenant_id == notas[0].tenant_id,
                NfeManifestacao.chave.in_({linha.chave for linha in notas}),
            )
        )
    )
    return {
        linha.id
        for linha in notas
        if em_duvida(
            [
                item
                for item in gravadas
                if (item.chave, item.ambiente) == (linha.chave, linha.ambiente)
            ]
        )
    }


def registrada_em(registro: NfeManifestacao) -> datetime:
    """`dhRegEvento` da autoridade; no registro anterior à migration 0081, a data em que foi gravado."""
    texto = (
        etree.fromstring(registro.proc_evento.encode("utf-8"), PARSER).findtext(
            f"{{{NS}}}retEvento/{{{NS}}}infEvento/{{{NS}}}dhRegEvento"
        )
        if registro.proc_evento
        else None
    )
    return (instante(texto) or registro.enviado_em).astimezone(UTC)


async def acertar_nota(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str, ambiente: str
) -> None:
    """A nota recebida mostra a última manifestação registrada. Relida com trava: quem chega por último vê os registros das
    outras requisições, que comitam antes de chegar aqui. Comita."""
    linhas = list(
        await sessao.scalars(
            select(DocumentoRecebido)
            .where(
                DocumentoRecebido.tenant_id == tenant_id,
                DocumentoRecebido.modelo == MODELO_NFE,
                DocumentoRecebido.chave == chave,
                DocumentoRecebido.ambiente == ambiente,
            )
            .order_by(DocumentoRecebido.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    registrada = ultima_registrada(
        list(
            await sessao.scalars(
                select(NfeManifestacao).where(
                    NfeManifestacao.tenant_id == tenant_id,
                    NfeManifestacao.chave == chave,
                    NfeManifestacao.ambiente == ambiente,
                )
            )
        )
    )
    if registrada is not None:
        for linha in linhas:
            linha.manifestacao = NOMES[registrada.tipo_evento]
            linha.manifestacao_em = registrada_em(registrada)
    await sessao.commit()


async def manifestar_recebido(
    sessao: AsyncSession,
    linha: DocumentoRecebido,
    *,
    tipo: str,
    justificativa: str | None,
    url: str,
    certificado: CertificadoA1,
    transporte: TransporteSOAP,
    quando: datetime,
    ator: str,
    nova_sequencia: bool = False,
) -> tuple[NfeManifestacao, bool]:
    """Envia (ou reconhece já enviada) a manifestação e atualiza a linha recebida. Comita.

    Devolve o registro e se ele já existia no autorizador.
    """
    enviada = await manifestar(
        sessao,
        tenant_id=linha.tenant_id,
        chave=linha.chave,
        tipo=TIPOS[tipo],
        cnpj=linha.cnpj,
        url=url,
        ambiente=linha.ambiente,
        certificado=certificado,
        transporte=transporte,
        justificativa=justificativa,
        quando=quando,
        ator=ator,
        nova_sequencia=nova_sequencia,
    )
    await acertar_nota(sessao, linha.tenant_id, linha.chave, linha.ambiente)
    return enviada.registro, enviada.ja_estava_registrada


__all__ = ["TIPOS", "acertar_nota", "incertas", "manifestar_recebido", "registrada_em"]
