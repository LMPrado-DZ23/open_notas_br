"""Avisos que o worker procura por conta própria (ML-4): prazo de contingência perto do fim e lacuna de numeração.

- `contingencia.prazo_proximo` — documento em contingência sem desfecho a até `ANTECEDENCIA_PRAZO` do prazo de
  transmissão (o do `/v1` também; o simulado e o substituído não). Um por chave; vencido o prazo, o aviso é o
  `contingencia.prazo_vencido`.
- `numeracao.lacuna` — faixa de números sem documento nem inutilização, ou com a inutilização sem resposta, há mais de `IDADE_DA_LACUNA`, por sequência
  (tenant, CNPJ, modelo, série e ambiente) de `numeracao_identidade`, nos modelos 55, 57, 58, 65 e 67. A situação da
  série é a da rota `GET /v2/{modelo}/series/{serie}` (`app.contrato_v2.serie`); o aviso só recorta dela o que já
  passou do prazo, a partir do primeiro número conhecido.

A marca de "já avisado" é a própria entrega (`chave_evento`, única por tenant): marcar e enfileirar são a mesma
linha, então a queda no meio não perde nem duplica. Por isso, tenant sem webhook não fica marcado. São avisos do
tenant: não vão ao consumidor vinculado. A antecedência e a idade são escolhas do produto, não prazos legais.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from itertools import accumulate

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Integer,
    String,
    cast,
    exists,
    func,
    literal,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import servico as contingencia
from app.contingencia.desfecho import status_efetivo
from app.contrato_v2 import contingencia as contrato
from app.contrato_v2.serie import (
    NUMERO,
    OCUPA,
    SIMULADO,
    Identidade,
    emitente_exibido,
    estado_da_serie,
    faixas_dos_documentos,
    lacunas,
)
from app.core.ambiente import ambiente_fiscal
from app.core.ufs import sigla_de
from app.db.models.contingencia import (
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.nfe import numeracao
from app.nfe.inutilizacao import tem_inutilizacao
from app.webhooks import service as webhooks
from app.webhooks.avisos import LIMIARES_DIAS, limiar_alcancado

logger = logging.getLogger(__name__)

ANTECEDENCIA_PRAZO = timedelta(hours=6)
MODELOS_COM_AVISO = frozenset({55, 57, 58, 65, 67})
IDADE_DA_LACUNA = timedelta(hours=24)

#: Contagem de faixas abertas da última rodada, para o `/metrics` não varrer as séries a cada scrape.
CHAVE_LACUNAS = "notasbr:metricas:numeracao_lacunas"
#: Séries que a última rodada não conseguiu processar.
CHAVE_SERIES_COM_ERRO = "notasbr:metricas:numeracao_series_com_erro"
TTL_LACUNAS_SEGUNDOS = 48 * 3600

#: Só a NF-e e a NFC-e têm inutilização (MOC 7.0 §5.3); o CT-e e o CT-e OS a perderam (NT CT-e 2023.001) e o MDF-e
#: também (Ajuste SINIEF 21/2010, cláusula décima quarta).
_COM_INUTILIZACAO = frozenset({55, 65})
ORIENTACAO_COM_INUTILIZACAO = "confira a faixa no seu sistema; reaproveite o número com `substitui_referencia` ou inutilize a faixa"
ORIENTACAO_SEM_RESPOSTA = (
    "o pedido de inutilização desta faixa ficou sem resposta do autorizador, e a emissão pula esses números: repita o mesmo "
    "pedido até ver o desfecho"
)
ORIENTACAO_SEM_INUTILIZACAO = "confira a faixa no seu sistema emissor; não há serviço de inutilização para este modelo nesta UF"


def _chave_do_prazo(chave: str, prazo: datetime) -> str:
    """Com o prazo: a nota refeita com a mesma chave e prazo novo é outro fato."""
    return f"contingencia:{chave}:contingencia.prazo_proximo:{int(prazo.timestamp())}"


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
            literal(":contingencia.prazo_proximo:"),
            cast(
                cast(
                    func.floor(func.extract("epoch", DocumentoContingencia.prazo_transmissao)),
                    BigInteger,
                ),
                String,
            ),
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
            chave_evento=_chave_do_prazo(linha.chave, linha.prazo_transmissao),
        )
        await sessao.commit()
        enfileirados += 1
    return enfileirados


def _fora_da_simulacao(identidade: Identidade) -> tuple[ColumnElement[bool], ...]:
    """Os documentos da sequência que aconteceram de verdade: a simulação ocupa número, mas não é fato."""
    simulado = exists().where(
        DocumentoV2.tenant_id == FiscalDocument.tenant_id,
        DocumentoV2.fiscal_document_id == FiscalDocument.id,
        DocumentoV2.ambiente == "simulacao",
    )
    return (*identidade.documentos(), ~simulado)


def _inutilizacoes_fora_da_simulacao(
    identidade: Identidade, situacao: ColumnElement[bool] = numeracao.INUTILIZADA
) -> tuple[ColumnElement[bool], ...]:
    return (*identidade.inutilizacoes(situacao), NfeInutilizacao.simulada.is_(False))


def _chave_da_faixa_presa(linha_id: object) -> str:
    """Fora do prefixo das lacunas: a faixa que a recusa soltar volta a ser lacuna, com aviso próprio."""
    return f"inutilizacao:{linha_id}:numeracao.lacuna"


async def _presas_a_avisar(
    sessao: AsyncSession, identidade: Identidade, momento: datetime
) -> list[tuple[int, int, str]]:
    """As inutilizações pedidas há mais de `IDADE_DA_LACUNA`, ainda sem resposta e sem aviso: (início, fim, chave do aviso)."""
    linhas = (
        await sessao.execute(
            select(numeracao.inicio_da_faixa, numeracao.fim_da_faixa, NfeInutilizacao.id)
            .where(
                *_inutilizacoes_fora_da_simulacao(identidade, numeracao.sem_resposta(momento)),
                NfeInutilizacao.created_at < momento - IDADE_DA_LACUNA,
            )
            .order_by(numeracao.inicio_da_faixa)
        )
    ).all()
    chaves = {_chave_da_faixa_presa(id_): (inicio, fim) for inicio, fim, id_ in linhas}
    avisadas = await sessao.scalars(
        select(WebhookDelivery.chave_evento).where(
            WebhookDelivery.tenant_id == identidade.tenant_id,
            WebhookDelivery.consumidor_id.is_(None),
            WebhookDelivery.chave_evento.in_(chaves),
        )
    )
    ja_avisadas = set(avisadas)
    return [(*faixa, chave) for chave, faixa in chaves.items() if chave not in ja_avisadas]


#: Avisos de lacuna por sequência e rodada; o resto sai nas rodadas seguintes.
MAX_AVISOS_POR_SERIE = 100


async def _faixas_a_avisar(
    sessao: AsyncSession, identidade: Identidade, lacunas: list[tuple[int, int]], corte: datetime
) -> list[tuple[int, int]]:
    """Das lacunas da série, as que já existiam antes de `corte`, a partir do primeiro número conhecido.

    "Primeiro conhecido" é o do registro mais antigo, não o menor: quem migrou de outro emissor e depois regulariza
    um número antigo não passa a dever o intervalo todo. A idade é a da lacuna: o número que um documento liberou
    há pouco (rejeição) espera o mesmo prazo do número pulado.
    """
    documentos = _fora_da_simulacao(identidade)
    inutilizacoes = _inutilizacoes_fora_da_simulacao(identidade)
    primeiros = [
        linha
        for consulta in (
            select(FiscalDocument.created_at, NUMERO)
            .where(*documentos)
            .order_by(FiscalDocument.created_at, NUMERO),
            select(NfeInutilizacao.created_at, cast(NfeInutilizacao.numero_inicial, Integer))
            .where(*inutilizacoes)
            .order_by(NfeInutilizacao.created_at, cast(NfeInutilizacao.numero_inicial, Integer)),
        )
        for linha in await sessao.execute(consulta.limit(1))
    ]
    maiores = (
        await sessao.scalar(
            select(func.max(NUMERO)).where(*documentos, FiscalDocument.created_at < corte)
        ),
        await sessao.scalar(
            select(func.max(cast(NfeInutilizacao.numero_final, Integer))).where(
                *inutilizacoes, NfeInutilizacao.created_at < corte
            )
        ),
    )
    ate = max((maior for maior in maiores if maior is not None), default=0)
    if not ate:
        return []
    primeiro = min(primeiros)[1]
    liberados = await faixas_dos_documentos(
        sessao, *documentos, ~func.coalesce(OCUPA, False), FiscalDocument.updated_at >= corte
    )
    recortadas = [(max(inicio, primeiro), min(fim, ate)) for inicio, fim in lacunas]
    recentes = _Alcance(liberados)
    return [
        (inicio, fim)
        for inicio, fim in recortadas
        if inicio <= fim and recentes.ate_onde(fim) < inicio
    ]


class _Alcance:
    """Até onde chegam as faixas que começam antes de um número, em tempo logarítmico (a série pode ter milhares)."""

    def __init__(self, faixas: list[tuple[int, int]]) -> None:
        ordenadas = sorted(faixas)
        self._inicios = [inicio for inicio, _ in ordenadas]
        self._fins = list(accumulate((fim for _, fim in ordenadas), max))

    def ate_onde(self, numero: int) -> int:
        """O maior fim entre as faixas que começam em `numero` ou antes; 0 se nenhuma."""
        posicao = bisect_right(self._inicios, numero)
        return self._fins[posicao - 1] if posicao else 0


async def _avisar_serie(
    sessao: AsyncSession, sequencia_id: str, identidade: Identidade, momento: datetime
) -> tuple[int, int]:
    """Os avisos de uma sequência. Devolve (enfileirados, faixas abertas)."""
    estado = await estado_da_serie(sessao, identidade)
    # O número de um documento simulado não se cobra, mesmo rejeitado: a rota da simulação o lista, o aviso não.
    simuladas = await faixas_dos_documentos(sessao, *identidade.documentos(), SIMULADO)
    buracos = lacunas(
        estado.proximo - 1,
        estado.ocupadas + estado.inutilizadas + estado.em_inutilizacao + simuladas,
    )
    faixas = (
        await _faixas_a_avisar(sessao, identidade, buracos, momento - IDADE_DA_LACUNA)
        if buracos
        else []
    )
    presas = await _presas_a_avisar(sessao, identidade, momento)
    if not faixas and not presas:
        return 0, 0
    tenant = await sessao.get(Tenant, identidade.tenant_id)
    assert tenant is not None  # chave estrangeira com CASCADE
    if not tenant.webhook_url:
        return 0, len(faixas)
    prefixo = f"numeracao:{sequencia_id}-"
    avisadas = [
        (int(corpo["inicio"]), int(corpo["fim"]))
        for corpo in await sessao.scalars(
            select(WebhookDelivery.payload).where(
                WebhookDelivery.tenant_id == identidade.tenant_id,
                WebhookDelivery.consumidor_id.is_(None),
                WebhookDelivery.chave_evento.startswith(prefixo),
            )
        )
    ]
    assert (
        identidade.emitente is not None and identidade.ambiente is not None
    )  # da linha do contador
    uf = sigla_de(estado.chave[:2]) if estado.chave else None
    com_inutilizacao = identidade.modelo in _COM_INUTILIZACAO and (
        uf is None or tem_inutilizacao(uf, hoje=momento.date())
    )
    anteriores = _Alcance(avisadas)
    ultimo_fato = max((de for de, _ in (*estado.ocupadas, *estado.inutilizadas)), default=0)
    orientacao = ORIENTACAO_COM_INUTILIZACAO if com_inutilizacao else ORIENTACAO_SEM_INUTILIZACAO
    avisos = [(inicio, fim, ORIENTACAO_SEM_RESPOSTA, chave) for inicio, fim, chave in presas]
    for inicio, fim in faixas:
        if anteriores.ate_onde(inicio) >= fim:
            continue
        # A faixa do fim da série cresce a cada rejeição: já avisada, só volta quando um número acima a fecha.
        if ultimo_fato <= fim and anteriores.ate_onde(fim) >= inicio:
            continue
        avisos.append((inicio, fim, orientacao, f"{prefixo}{inicio}-{fim}:numeracao.lacuna"))
    avisos = avisos[:MAX_AVISOS_POR_SERIE]
    for inicio, fim, orientacao, chave in avisos:
        await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="numeracao.lacuna",
            payload={
                "modelo": str(identidade.modelo),
                "serie": identidade.serie,
                "cnpj": emitente_exibido(identidade.serie, identidade.emitente),
                "ambiente": ambiente_fiscal(identidade.ambiente).value,
                "inicio": inicio,
                "fim": fim,
                "inutilizacao_disponivel": com_inutilizacao,
                "orientacao": orientacao,
                "ocorrido_em": momento.isoformat(timespec="seconds"),
            },
            chave_evento=chave,
        )
    return len(avisos), len(faixas)


async def avisar_lacunas(
    sessao: AsyncSession, *, agora: datetime | None = None
) -> tuple[int, int, int]:
    """`numeracao.lacuna` para cada faixa aberta ainda não avisada. Devolve (enfileirados, abertas, séries com erro).

    Uma faixa contida numa já avisada (o resto de uma inutilização parcial) não é aviso novo. O erro numa série não
    para as seguintes.
    """
    momento = agora or datetime.now(UTC)
    contador = NumeracaoIdentidade
    sequencias = (
        await sessao.execute(
            select(
                contador.id,
                contador.tenant_id,
                contador.modelo,
                contador.serie,
                contador.cnpj_emitente,
                contador.ambiente,
            )
            .where(contador.modelo.in_(MODELOS_COM_AVISO))
            .order_by(contador.tenant_id, contador.modelo, contador.serie, contador.id)
        )
    ).all()
    enfileirados = abertas = com_erro = 0
    for sequencia_id, tenant_id, modelo, serie, cnpj, ambiente in sequencias:
        identidade = Identidade(tenant_id, modelo, serie, cnpj, ambiente)
        try:
            novos, faixas = await _avisar_serie(sessao, str(sequencia_id), identidade, momento)
            await sessao.commit()
        except Exception as exc:
            await sessao.rollback()
            com_erro += 1
            logger.warning(
                "numeracao_lacunas_serie_falhou",
                extra={"sequencia": str(sequencia_id), "erro": type(exc).__name__},
            )
            continue
        enfileirados += novos
        abertas += faixas
    return enfileirados, abertas, com_erro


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
    "CHAVE_SERIES_COM_ERRO",
    "IDADE_DA_LACUNA",
    "ORIENTACAO_COM_INUTILIZACAO",
    "ORIENTACAO_SEM_INUTILIZACAO",
    "TTL_LACUNAS_SEGUNDOS",
    "avisar_lacunas",
    "avisar_prazos_proximos",
    "contar_estado",
]
