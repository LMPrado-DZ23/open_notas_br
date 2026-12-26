"""Avisos que o worker procura por conta própria (ML-4): prazo de contingência perto do fim e lacuna de numeração.

- `contingencia.prazo_proximo` — documento em contingência sem desfecho a até `ANTECEDENCIA_PRAZO` do prazo de
  transmissão (o do `/v1` também; o simulado e o substituído não). Um por chave; vencido o prazo, o aviso é o
  `contingencia.prazo_vencido`.
- `numeracao.lacuna` — faixa de números sem documento nem inutilização há mais de `IDADE_DA_LACUNA`, nas séries de
  `numeracao_nfe` (55, 57, 58, 65 e 67).

A marca de "já avisado" é a própria entrega (`chave_evento`, única por tenant): marcar e enfileirar são a mesma
linha, então a queda no meio não perde nem duplica. Por isso, tenant sem webhook não fica marcado. São avisos do
tenant: não vão ao consumidor vinculado. A antecedência e a idade são escolhas do produto, não prazos legais.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Integer, cast, exists, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.operacoes import (
    CSTAT_DENEGADA,
    CSTAT_INUTILIZADA,
    STATUS_EM_ABERTO,
    _faixas,
    _lacunas,
)
from app.contingencia import servico as contingencia
from app.contingencia.desfecho import status_efetivo
from app.contrato_v2 import contingencia as contrato
from app.contrato_v2.numeracao import CSTAT_NUMERO_PRESO
from app.db.models.contingencia import (
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2, InutilizacaoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoNFe
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.webhooks import service as webhooks
from app.webhooks.avisos import LIMIARES_DIAS, limiar_alcancado

ANTECEDENCIA_PRAZO = timedelta(hours=6)
IDADE_DA_LACUNA = timedelta(hours=24)

#: Contagem de faixas abertas da última rodada, para o `/metrics` não varrer as séries a cada scrape.
CHAVE_LACUNAS = "notasbr:metricas:numeracao_lacunas"
TTL_LACUNAS_SEGUNDOS = 48 * 3600

_TIPO_DO_MODELO = {
    55: TipoDocumento.NFE,
    57: TipoDocumento.CTE,
    58: TipoDocumento.MDFE,
    65: TipoDocumento.NFCE,
    67: TipoDocumento.CTE_OS,
}
#: Só a NF-e e a NFC-e têm inutilização (MOC 7.0 §5.3); o CT-e e o CT-e OS a perderam (NT CT-e 2023.001) e o MDF-e
#: também (Ajuste SINIEF 21/2010, cláusula décima quarta).
_COM_INUTILIZACAO = frozenset({55, 65})
ORIENTACAO_COM_INUTILIZACAO = "confira a faixa no seu sistema; reaproveite o número com `substitui_referencia` ou inutilize a faixa"
ORIENTACAO_SEM_INUTILIZACAO = (
    "confira a faixa no seu sistema emissor; este modelo não tem serviço de inutilização"
)
_OCUPA_SEM_PROTOCOLO = CSTAT_DENEGADA | STATUS_EM_ABERTO | CSTAT_NUMERO_PRESO


def _na_fila() -> tuple[ColumnElement[bool], ...]:
    """Contingência sem desfecho que ainda vai ao autorizador real."""
    return (
        DocumentoContingencia.status.in_((STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO)),
        ~contrato.simulada(),
        ~contrato.substituida(),
    )


async def avisar_prazos_proximos(sessao: AsyncSession, *, agora: datetime | None = None) -> int:
    """Um `contingencia.prazo_proximo` por chave perto do prazo. Devolve quantos; confirma cada um."""
    momento = agora or datetime.now(UTC)
    ja_avisado = exists().where(
        WebhookDelivery.tenant_id == DocumentoContingencia.tenant_id,
        WebhookDelivery.consumidor_id.is_(None),
        WebhookDelivery.chave_evento
        == func.concat(
            literal("contingencia:"),
            DocumentoContingencia.chave,
            literal(":contingencia.prazo_proximo:prazo_proximo"),
        ),
    )
    linhas = (
        await sessao.execute(
            select(DocumentoContingencia, FiscalDocument, Tenant)
            .join(FiscalDocument, FiscalDocument.id == DocumentoContingencia.fiscal_document_id)
            .join(Tenant, Tenant.id == DocumentoContingencia.tenant_id)
            .where(
                *_na_fila(),
                DocumentoContingencia.prazo_transmissao >= momento,
                DocumentoContingencia.prazo_transmissao <= momento + ANTECEDENCIA_PRAZO,
                Tenant.webhook_url.is_not(None),
                ~ja_avisado,
            )
            .order_by(DocumentoContingencia.id)
        )
    ).all()
    enfileirados = 0
    for linha, documento, tenant in linhas:
        # Autorizado por outro caminho (consulta, reconciliação) antes de a linha acompanhar.
        if status_efetivo(linha, documento) != linha.status:
            continue
        assert linha.prazo_transmissao is not None  # filtrado na consulta
        await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="contingencia.prazo_proximo",
            payload={
                "chave": linha.chave,
                "modelo": linha.modelo,
                "prazo_transmissao": linha.prazo_transmissao.isoformat(),
                "prazo_regra": contingencia.para_saida(linha, agora=momento).prazo_regra,
            },
        )
        await sessao.commit()
        enfileirados += 1
    return enfileirados


async def _faixas_abertas(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, serie: int, modelo: int, corte: datetime
) -> list[tuple[int, int]]:
    """Lacunas da série que já existiam antes de `corte`, contadas do primeiro número conhecido.

    "Primeiro conhecido" é o do registro mais antigo, não o menor: quem migrou de outro emissor e depois regulariza
    um número antigo não passa a dever o intervalo todo. Simulação ocupa número (o contador é o mesmo), mas não é
    fato: não abre a série nem envelhece lacuna.
    """
    simulado = exists().where(
        DocumentoV2.tenant_id == FiscalDocument.tenant_id,
        DocumentoV2.fiscal_document_id == FiscalDocument.id,
        DocumentoV2.ambiente == "simulacao",
    )
    documentos = (
        await sessao.execute(
            select(
                cast(FiscalDocument.numero, Integer),
                FiscalDocument.protocolo,
                FiscalDocument.codigo_status,
                FiscalDocument.created_at,
                simulado,
            ).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.tipo_documento == _TIPO_DO_MODELO[modelo],
                FiscalDocument.serie == str(serie),
                FiscalDocument.numero.is_not(None),
            )
        )
    ).all()
    inutilizacao_simulada = exists().where(
        InutilizacaoV2.tenant_id == NfeInutilizacao.tenant_id,
        InutilizacaoV2.nfe_inutilizacao_id == NfeInutilizacao.id,
        InutilizacaoV2.ambiente == "simulacao",
    )
    inutilizacoes = (
        await sessao.execute(
            select(
                NfeInutilizacao.numero_inicial,
                NfeInutilizacao.numero_final,
                NfeInutilizacao.created_at,
                inutilizacao_simulada,
            ).where(
                NfeInutilizacao.tenant_id == tenant_id,
                NfeInutilizacao.modelo == str(modelo),
                cast(NfeInutilizacao.serie, Integer) == serie,
                NfeInutilizacao.cstat.in_(CSTAT_INUTILIZADA),
            )
        )
    ).all()
    # (quando, menor número, maior número) do que aconteceu de verdade.
    fatos = [(d[3], d[0], d[0]) for d in documentos if not d[4]]
    fatos += [(i[2], int(i[0]), int(i[1])) for i in inutilizacoes if not i[3]]
    ate = max((maior for quando, _, maior in fatos if quando < corte), default=0)
    if not ate:
        return []
    primeiro = min(fatos)[1]
    ocupados = [
        numero
        for numero, protocolo, cstat, _, da_simulacao in documentos
        if da_simulacao or protocolo or cstat is None or cstat in _OCUPA_SEM_PROTOCOLO
    ]
    ocupadas = [(int(i[0]), int(i[1])) for i in inutilizacoes]
    return _lacunas(ate, [(1, primeiro - 1), *_faixas(ocupados), *ocupadas])


async def avisar_lacunas(sessao: AsyncSession, *, agora: datetime | None = None) -> tuple[int, int]:
    """`numeracao.lacuna` para cada faixa aberta ainda não avisada. Devolve (enfileirados, faixas abertas).

    Uma faixa contida numa já avisada (o resto de uma inutilização parcial) não é aviso novo.
    """
    momento = agora or datetime.now(UTC)
    series = (
        await sessao.execute(
            select(NumeracaoNFe.tenant_id, NumeracaoNFe.serie, NumeracaoNFe.modelo)
            .where(NumeracaoNFe.modelo.in_(_TIPO_DO_MODELO))
            .order_by(NumeracaoNFe.tenant_id, NumeracaoNFe.modelo, NumeracaoNFe.serie)
        )
    ).all()
    enfileirados = abertas = 0
    for tenant_id, serie, modelo in series:
        faixas = await _faixas_abertas(
            sessao, tenant_id, serie=serie, modelo=modelo, corte=momento - IDADE_DA_LACUNA
        )
        abertas += len(faixas)
        if not faixas:
            continue
        tenant = await sessao.get(Tenant, tenant_id)
        assert tenant is not None  # chave estrangeira com CASCADE
        if not tenant.webhook_url:
            continue
        avisadas = [
            (int(corpo["inicio"]), int(corpo["fim"]))
            for corpo in await sessao.scalars(
                select(WebhookDelivery.payload).where(
                    WebhookDelivery.tenant_id == tenant_id,
                    WebhookDelivery.consumidor_id.is_(None),
                    WebhookDelivery.tipo_evento == "numeracao.lacuna",
                )
            )
            if corpo["modelo"] == str(modelo) and corpo["serie"] == serie
        ]
        com_inutilizacao = modelo in _COM_INUTILIZACAO
        for inicio, fim in faixas:
            if any(de <= inicio and fim <= ate for de, ate in avisadas):
                continue
            await webhooks.enfileirar(
                sessao,
                tenant,
                tipo_evento="numeracao.lacuna",
                payload={
                    "modelo": str(modelo),
                    "serie": serie,
                    "inicio": inicio,
                    "fim": fim,
                    "inutilizacao_disponivel": com_inutilizacao,
                    "orientacao": ORIENTACAO_COM_INUTILIZACAO
                    if com_inutilizacao
                    else ORIENTACAO_SEM_INUTILIZACAO,
                    "ocorrido_em": momento.isoformat(timespec="seconds"),
                },
                chave_evento=f"numeracao:{modelo}-{serie}-{inicio}-{fim}:numeracao.lacuna",
            )
            enfileirados += 1
        await sessao.commit()
    return enfileirados, abertas


async def contar_estado(
    sessao: AsyncSession, *, agora: datetime | None = None
) -> tuple[dict[int, int], dict[tuple[str, str], int]]:
    """Certificados ativos por limiar e contingência sem desfecho por modelo e situação, de todos os tenants."""
    momento = agora or datetime.now(UTC)
    certificados = dict.fromkeys(LIMIARES_DIAS, 0)
    for vence in await sessao.scalars(
        select(TenantCertificate.valido_ate).where(
            TenantCertificate.ativo.is_(True),
            TenantCertificate.valido_ate <= momento + timedelta(days=max(LIMIARES_DIAS)),
        )
    ):
        assert vence is not None  # a comparação exclui o nulo
        limiar = limiar_alcancado((vence - momento).total_seconds() / 86400)
        assert limiar is not None  # filtrado na consulta
        certificados[limiar] += 1
    pendentes = (
        await sessao.execute(
            select(DocumentoContingencia.modelo, DocumentoContingencia.status, func.count())
            .where(*_na_fila())
            .group_by(DocumentoContingencia.modelo, DocumentoContingencia.status)
        )
    ).all()
    return certificados, {(modelo, status): total for modelo, status, total in pendentes}


__all__ = [
    "ANTECEDENCIA_PRAZO",
    "CHAVE_LACUNAS",
    "IDADE_DA_LACUNA",
    "ORIENTACAO_COM_INUTILIZACAO",
    "ORIENTACAO_SEM_INUTILIZACAO",
    "TTL_LACUNAS_SEGUNDOS",
    "avisar_lacunas",
    "avisar_prazos_proximos",
    "contar_estado",
]
