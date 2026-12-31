"""Processamento de lote: cada linha vira uma emissão, com relatório por linha.

Regras de produto:

- **Uma linha com problema não para o lote.** O relatório diz qual linha falhou e
  por quê; o resto é processado.
- **Idempotência por linha.** Reprocessar o mesmo lote não duplica nota: a
  `idempotency_key` da linha é a mesma e a emissão devolve "já existia".
- **O relatório é gravado mesmo quando tudo falha.** Lote sem relatório é lote que
  o usuário não consegue auditar.
- O status do lote reflete o conjunto: `CONCLUIDO` com falhas parciais continua
  concluído, mas com contagem explícita de sucesso e falha.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, String, and_, any_, cast, func, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.batches.csv import LinhaLote, LoteLido, ler_csv
from app.core import idempotencia_corpo
from app.core.erro_seguro import descrever_erro
from app.core.fiscal import hoje_em_brasilia
from app.core.idempotencia import travar
from app.db.models.consumidor import Consumidor, StatusConsumidor
from app.db.models.enums import FATURA_ENCERRADA, StatusFatura, StatusLote, TipoDocumento
from app.db.models.invoice import Invoice
from app.db.models.ops import BatchJob
from app.db.models.tenant import Tenant
from app.nfse.adapter import SefinAdapter
from app.nfse.competencia import CAMPO, conferir_ou_completar, ler_data, mes_pedido
from app.nfse.errors import ErroSefin

logger = logging.getLogger(__name__)


class ErroDeLote(Exception):
    """Falha ao criar ou processar lote."""


class LoteJaFinalizado(ErroDeLote):
    """O lote já tem relatório final, que não se refaz: ele perderia o que cada linha virou."""


#: Motivo gravado no lote e em cada linha que não chegou a ser emitida.
ACESSO_REVOGADO = "o acesso que pediu este lote foi revogado; a linha não foi emitida"
CONSUMIDOR_SUSPENSO = "o consumidor que pediu este lote foi suspenso; a linha não foi emitida"
#: E na linha cuja nota já existia, sem desfecho, quando o lote parou.
NOTA_SEM_DESFECHO = (
    "o lote parou com a nota desta linha por concluir: consulte `invoice_id` antes de pedir outra"
)


async def _parar(sessao: AsyncSession, motivo: str, *quais: ColumnElement[bool]) -> int:
    """Marca os lotes por processar ou em curso. Sempre na mesma ordem: suspensão e revogação podem parar os mesmos ao mesmo tempo."""
    abertos = (
        select(BatchJob.id)
        .where(BatchJob.status.in_((StatusLote.PENDENTE, StatusLote.PROCESSANDO)), *quais)
        .order_by(BatchJob.id)
        .with_for_update()
    )
    feito = await sessao.scalars(
        update(BatchJob)
        .where(BatchJob.id.in_(abertos))
        .values(status=StatusLote.FALHOU, erro=motivo)
        .returning(BatchJob.id)
    )
    return len(feito.all())


async def interromper(sessao: AsyncSession, tenant: Tenant, *, dos_vinculos: bool) -> int:
    """Para os lotes por processar ou em curso pedidos com chave da empresa e, com `dos_vinculos`, os de outro consumidor.

    O lote é emissão nova feita depois, sem chave na mão. `processar` relê a situação antes de cada linha.
    """
    quais = [BatchJob.tenant_id == tenant.id]
    if not dos_vinculos:
        quais.append(
            or_(BatchJob.consumidor_id.is_(None), BatchJob.consumidor_id == tenant.consumidor_id)
        )
    return await _parar(sessao, ACESSO_REVOGADO, *quais)


async def interromper_do_consumidor(sessao: AsyncSession, consumidor_id: uuid.UUID) -> int:
    """Para os lotes abertos que este consumidor pediu, em qualquer empresa: na suspensão e, na reativação, o que tenha entrado
    junto com ela. Lote sem consumidor gravado é do dono da empresa."""
    empresas = select(Tenant.id).where(Tenant.consumidor_id == consumidor_id)
    return await _parar(
        sessao,
        CONSUMIDOR_SUSPENSO,
        or_(
            BatchJob.consumidor_id == consumidor_id,
            and_(BatchJob.consumidor_id.is_(None), BatchJob.tenant_id.in_(empresas)),
        ),
    )


async def _motivo_da_parada(sessao: AsyncSession, job: BatchJob) -> str | None:
    """Por que nada mais do lote se emite, se for o caso: alguém o interrompeu, ou quem o pediu está suspenso."""
    situacao, erro, do_consumidor = (
        await sessao.execute(
            select(BatchJob.status, BatchJob.erro, Consumidor.status)
            .join(Tenant, Tenant.id == BatchJob.tenant_id)
            .join(
                Consumidor,
                Consumidor.id == func.coalesce(BatchJob.consumidor_id, Tenant.consumidor_id),
            )
            .where(BatchJob.id == job.id)
        )
    ).one()
    if situacao is StatusLote.FALHOU:
        return erro
    return None if do_consumidor == StatusConsumidor.ATIVO else CONSUMIDOR_SUSPENSO


async def _com_nota(sessao: AsyncSession, tenant: Tenant, lote: LoteLido) -> set[str]:
    """As chaves de idempotência do lote que já têm fatura: a linha delas não pode ser dada como não emitida."""
    chaves = [linha.idempotency_key for linha in lote.linhas if linha.valida]
    achadas = await sessao.scalars(
        select(Invoice.idempotency_key).where(
            Invoice.tenant_id == tenant.id,
            Invoice.idempotency_key == any_(cast(chaves, ARRAY(String))),
        )
    )
    return {chave for chave in achadas if chave is not None}


def _agora() -> datetime:
    return datetime.now(UTC)


def _dados_da_linha(linha: LinhaLote) -> dict[str, Any]:
    """O que a linha manda emitir, como fica no relatório do lote."""
    return {
        "valor": str(linha.valor) if linha.valor is not None else None,
        "descricao": linha.descricao,
        "competencia": linha.competencia,
        CAMPO: linha.data_competencia,
        "tomador_nome": linha.tomador_nome,
        "tomador_documento": linha.tomador_documento,
    }


async def criar(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    nome_arquivo: str,
    conteudo: bytes,
) -> tuple[BatchJob, LoteLido]:
    """Lê o CSV e registra o lote como pendente."""
    lote = ler_csv(conteudo)
    job = BatchJob(
        tenant_id=tenant.id,
        tipo="nfse",
        status=StatusLote.PENDENTE,
        nome_arquivo=nome_arquivo[:255],
        total_linhas=lote.total,
        processadas=0,
        sucesso=0,
        falhas=0,
        relatorio=[
            {
                "linha": linha.numero_linha,
                "status": "ignorada" if not linha.valida else "pendente",
                "erro": linha.erro,
                "idempotency_key": linha.idempotency_key,
                # A linha viaja com o lote: o CSV não é persistido (é dado do cliente) e o
                # worker reidrata daqui. Sem estes campos ele não tem o que emitir.
                **_dados_da_linha(linha),
            }
            for linha in lote.linhas
        ],
    )
    sessao.add(job)
    await sessao.flush()
    return job, lote


def linhas_do_job(job: BatchJob) -> LoteLido:
    """Reidrata as linhas gravadas na criação.

    O CSV original não é persistido, então o relatório da criação carrega a linha inteira — é dele
    que o worker tira o que emitir. Função única para worker e teste: reidratar em dois lugares já
    produziu lote que não emitia nada.
    """
    return LoteLido(
        linhas=[
            LinhaLote(
                numero_linha=item.get("linha", 0),
                idempotency_key=item.get("idempotency_key") or "",
                erro=item.get("erro"),
                valor=Decimal(str(item["valor"])) if item.get("valor") else None,
                descricao=item.get("descricao") or "",
                competencia=item.get("competencia"),
                data_competencia=item.get(CAMPO),
                tomador_nome=item.get("tomador_nome"),
                tomador_documento=item.get("tomador_documento"),
            )
            for item in (job.relatorio or [])
        ]
    )


async def processar(
    sessao: AsyncSession,
    job: BatchJob,
    lote: LoteLido,
    tenant: Tenant,
    *,
    adapter: SefinAdapter | None = None,
) -> BatchJob:
    """Processa cada linha válida e grava o relatório final.

    `adapter` é passado explicitamente para que o teste use o dublê sem tocar em
    rede, e para que a escolha de adapter seja decisão do chamador.

    Cada linha é confirmada sozinha, e a emissão confirma a fatura antes da rede (`app/nfse/tentativa.py`): nada do
    lote fica travado enquanto a SEFIN não responde. O relatório, que traz as linhas a processar, só é trocado no
    fim: se o processo cair no meio, o lote roda de novo e cada linha já emitida volta como `ja_existia`, ou é
    consultada antes de qualquer reenvio. Lote finalizado não se refaz: `LoteJaFinalizado`.

    Interrompido pela revogação do acesso ou pela suspensão de quem o pediu, nada mais é emitido; a linha que já tem nota diz a situação dela.
    """
    from app.nfse import servico as emissao_service

    # Com trava, para a situação gravada aqui não apagar a interrupção que chega ao mesmo tempo.
    await sessao.refresh(job, ["status", "erro", "finalizado_em"], with_for_update=True)
    if job.finalizado_em is not None:
        raise LoteJaFinalizado("já finalizado")
    parada = job.erro if job.status is StatusLote.FALHOU else None
    if parada is None:
        job.status = StatusLote.PROCESSANDO
    job.iniciado_em = _agora()
    job.processadas = job.sucesso = job.falhas = 0
    await sessao.commit()

    relatorio: list[dict[str, Any]] = []
    sucesso = 0
    falhas = 0
    com_nota: set[str] | None = None

    for linha in lote.linhas:
        parada = parada or await _motivo_da_parada(sessao, job)
        if parada and com_nota is None:
            com_nota = await _com_nota(sessao, tenant, lote)
        if not linha.valida or (parada and linha.idempotency_key not in (com_nota or ())):
            relatorio.append(
                {
                    "linha": linha.numero_linha,
                    "status": "ignorada",
                    "erro": linha.erro or parada,
                    "idempotency_key": linha.idempotency_key,
                }
            )
            falhas += 1
            continue

        # Cada linha tem a transação dela: falha de uma não desfaz as anteriores, já confirmadas.
        try:
            desfecho = await _processar_linha(
                sessao,
                tenant,
                linha,
                emissao_service=emissao_service,
                adapter=adapter,
                interrompido=parada is not None,
            )
            await sessao.commit()
        except Exception as exc:
            if isinstance(exc, ErroSefin):
                # O documento saiu: a fatura e o desfecho (recusa ou dúvida) ficam gravados.
                await sessao.commit()
            else:
                await _desfazer_linha(sessao, job, tenant)
            logger.warning(
                "lote_linha_falhou",
                extra={"linha": linha.numero_linha, "erro": descrever_erro(exc, limite=200)},
            )
            desfecho = {
                "linha": linha.numero_linha,
                "status": "falhou",
                "idempotency_key": linha.idempotency_key,
                "erro": descrever_erro(exc, limite=500),
            }
            if isinstance(exc, emissao_service.RegraDpsRecusada) and exc.campo == CAMPO:
                # Falta só a data do serviço: a linha continua no relatório, para ser reenviada com ela.
                desfecho |= _dados_da_linha(linha)
        relatorio.append(desfecho)
        if desfecho["status"] in ("autorizado", "ja_existia"):
            sucesso += 1
        else:
            falhas += 1

        job.processadas += 1
        job.sucesso = sucesso
        job.falhas = falhas
        await sessao.commit()

    # JSONB não é rastreado por mutação: sem `flag_modified`, o SQLAlchemy pode não marcar a coluna como alterada.
    job.relatorio = list(relatorio)
    flag_modified(job, "relatorio")
    job.processadas = lote.total
    job.sucesso = sucesso
    job.falhas = falhas
    job.finalizado_em = _agora()
    # `PARCIAL` existe justamente para lote com falha: chamar de CONCLUIDO
    # esconderia que alguma linha não virou nota.
    if parada:
        job.status = StatusLote.FALHOU
        job.erro = parada
    else:
        job.status = StatusLote.CONCLUIDO if falhas == 0 else StatusLote.PARCIAL
        # A interrupção que chegou na última linha não deixou nenhuma por emitir.
        job.erro = None
        flag_modified(job, "erro")
    await sessao.flush()
    logger.info(
        "lote_processado",
        extra={
            "job_id": str(job.id),
            "total": job.total_linhas,
            "sucesso": sucesso,
            "falhas": falhas,
        },
    )
    return job


async def _desfazer_linha(sessao: AsyncSession, job: BatchJob, tenant: Tenant) -> None:
    """Desfaz só a linha. O `rollback` expira os objetos da sessão: lote e tenant são relidos para a próxima."""
    await sessao.rollback()
    for objeto in (job, tenant):
        if objeto in sessao:
            await sessao.refresh(objeto)


async def _processar_linha(
    sessao: AsyncSession,
    tenant: Tenant,
    linha: LinhaLote,
    *,
    emissao_service: Any,
    adapter: SefinAdapter | None,
    interrompido: bool,
) -> dict[str, Any]:
    """Emite uma linha e devolve o registro para o relatório. Com o lote interrompido, só conta a nota que já existe."""
    assert linha.valor is not None  # garantido por LinhaLote.valida
    data = ler_data(linha.data_competencia) if linha.data_competencia else None

    # Reprocessar o lote não pode duplicar nota: se a chave já foi usada, a
    # linha entra no relatório como "já existia" e reaproveita o documento.
    # A trava usa a MESMA chave da rota de emissão: dois lotes diferentes com a mesma
    # Idempotency-Key (ou lote + API) serializam aqui, em vez de colidir na constraint.
    await travar(sessao, tenant.id, linha.idempotency_key)
    existente = await sessao.execute(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id,
            Invoice.idempotency_key == linha.idempotency_key,
        )
    )
    fatura_anterior = existente.scalars().first()
    idempotencia_corpo.recusar_chave_do_v2(
        linha.idempotency_key, gravada=fatura_anterior is not None
    )
    if fatura_anterior is not None:
        # A linha com a chave de uma fatura que é de outro pedido (ou de outro tipo de documento) é conflito:
        # "já existia" só vale para a mesma linha reprocessada.
        campos: dict[str, Any] = {
            "valor_servico": linha.valor,
            "descricao_servico": linha.descricao,
            "tomador_nome": linha.tomador_nome,
            "tomador_documento": linha.tomador_documento,
        }
        if linha.competencia:
            campos["competencia"] = linha.competencia
        idempotencia_corpo.conferir_campos(fatura_anterior, tipo=TipoDocumento.NFSE, campos=campos)
        conferir_ou_completar(fatura_anterior, data)
    if fatura_anterior is not None and fatura_anterior.status in FATURA_ENCERRADA:
        return {
            "linha": linha.numero_linha,
            "status": "ja_existia",
            "situacao": fatura_anterior.status.value,
            "invoice_id": str(fatura_anterior.id),
            "chave": None,
            "idempotency_key": linha.idempotency_key,
            "erro": None,
        }
    if fatura_anterior is not None and interrompido:
        return {
            "linha": linha.numero_linha,
            "status": "ignorada",
            "situacao": fatura_anterior.status.value,
            "invoice_id": str(fatura_anterior.id),
            "idempotency_key": linha.idempotency_key,
            "erro": NOTA_SEM_DESFECHO,
        }

    invoice = fatura_anterior or Invoice(
        tenant_id=tenant.id,
        idempotency_key=linha.idempotency_key,
        status=StatusFatura.PENDENTE,
        valor_servico=str(linha.valor),
        descricao_servico=linha.descricao,
        competencia=mes_pedido(linha.competencia, data, hoje_em_brasilia()),
        tomador_nome=linha.tomador_nome,
        tomador_documento=linha.tomador_documento,
        payload={CAMPO: data.isoformat()} if data else None,
    )
    if fatura_anterior is None:
        sessao.add(invoice)
        await sessao.flush()

    documento = await emissao_service.emitir(sessao, tenant, invoice, adapter=adapter)
    return {
        "linha": linha.numero_linha,
        "status": "autorizado",
        "invoice_id": str(invoice.id),
        "chave": documento.chave,
        "idempotency_key": linha.idempotency_key,
        "erro": None,
    }


async def listar(
    sessao: AsyncSession, tenant_id: Any, *, limite: int = 50, deslocamento: int = 0
) -> list[BatchJob]:
    resultado = await sessao.execute(
        select(BatchJob)
        .where(BatchJob.tenant_id == tenant_id)
        .order_by(BatchJob.created_at.desc())
        .limit(limite)
        .offset(deslocamento)
    )
    return list(resultado.scalars().all())


async def por_id(sessao: AsyncSession, tenant_id: Any, job_id: Any) -> BatchJob:
    resultado = await sessao.execute(
        select(BatchJob).where(BatchJob.tenant_id == tenant_id, BatchJob.id == job_id)
    )
    job = resultado.scalars().first()
    if job is None:
        raise ErroDeLote("lote não encontrado")
    return job
