"""Regularização da NFC-e off-line (tpEmis 9) pelo worker: fila das pendentes, reserva por prazo, espera crescente.

O mesmo desenho da entrega de webhook (`app.webhooks.service.processar_pendentes`): o item é escolhido com
`FOR UPDATE SKIP LOCKED`, reservado (`proxima_tentativa` = agora + `RESERVA`) e a reserva vai para o banco num
commit **antes** da rede. Nada fica travado durante o envio; outro worker não pega o item reservado; o worker que cai
no meio devolve o item quando a reserva vence.

Regras, cada uma com a razão:

- **prazo legal**: a NFC-e off-line tem de chegar ao autorizador até o fim do primeiro dia útil seguinte à emissão
  (MOC 7.0 Anexo IV §2 e §3; `app.contingencia.regras`). Vencido o prazo, sai uma vez o aviso
  `contingencia.prazo_vencido`, e a transmissão continua (a autorização sai "fora de prazo", 150, regra B09-50);
- **sem desfecho conhecido, consulta antes de reenviar**: antes de cada envio a linha passa a `sem_confirmacao`. Se a
  resposta não volta (ou o worker cai), o próximo passo consulta a chave: autorizada, a linha acompanha; "não
  consta" (217), transmite; qualquer outra resposta, espera e consulta de novo. Nunca reenvia às cegas;
- **espera crescente** entre tentativas (`ESPERAS`), como no webhook;
- **trava de produção e escopo**: o worker não transmite em nome de tenant que a rota recusaria
  (`exigir_emissao_da_empresa`, `exigir_producao_habilitada`); o item espera a maior espera;
- **rejeitada não volta à fila**: rejeição é veredito; a correção é outro documento (a rota manual continua valendo).

O envio em voo é marcado na linha como o da rota (`contingencia.EM_VOO`), e a reserva é a identidade do dono: a rota
`/v1/contingencia/{chave}/transmitir` responde 409 enquanto o worker transmite, e o worker não envia nem grava recusa,
dúvida ou espera numa linha que a rota assumiu.

Ordem das travas na gravação, depois da rede: trava `contingencia:{chave}` (a mesma da rota de transmissão), linha,
documento — a mesma ordem da rota, para não haver impasse entre as duas.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto
from app.contingencia import desfecho
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import perfil_de
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2.venda import conferir_documento_e_soltar
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import MODELO_NFCE as SLUG_NFCE
from app.core.transmissao import exigir_producao_habilitada
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe import reconciliacao
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import ErroValidacaoNFe
from app.tenants.chaves import exigir_emissao_da_empresa
from app.webhooks import service as webhooks

logger = logging.getLogger(__name__)

MODELO = "65"
TPEMIS_OFFLINE = "9"
#: Por quanto tempo o item fica com o worker que o pegou. Maior que o tempo de uma rodada (envio com timeout,
#: consulta e gravação); se o worker cair, o item volta à fila quando ela vence.
RESERVA = timedelta(minutes=5)
#: Espera crescente entre tentativas sem desfecho (1, 5, 15 e 60 min); a última se repete.
ESPERAS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
)
ATOR = "worker:regularizacao-nfce"
AVISO_PRAZO = "contingencia.prazo_vencido"
#: "Rejeição: NF-e não consta na base de dados da SEFAZ" (MOC 7.0 Anexo I): pode transmitir.
CSTAT_NAO_CONSTA = "217"
#: O que a consulta devolve sem veredito (queda, recusa do envelope, resposta fora do leiaute ou `nfeProc` que não
#: confere): espera e consulta de novo. O resto é inesperado e fica visível na linha (`_anotar_falha`).
_ERROS_DA_CONSULTA = (ErroTransporte, ErroSefazDefinitivo, ErroValidacaoNFe, NfeProcInvalido)


def espera(tentativas: int) -> timedelta:
    return ESPERAS[min(max(tentativas, 1), len(ESPERAS)) - 1]


def relogio_do_sistema() -> datetime:
    return datetime.now(UTC)


def _fora_da_fila() -> tuple[Any, ...]:
    """O que nasceu na simulação do `/v2` não vai ao autorizador real, e a venda que já tem outra referência não tem duas
    notas."""
    return ~contingencia_v2.simulada(), ~contingencia_v2.substituida()


async def reservar(sessao: AsyncSession, agora: datetime) -> DocumentoContingencia | None:
    """A NFC-e off-line mais antiga livre e vencida, reservada até `agora + RESERVA` (sem commit)."""
    linha: DocumentoContingencia | None = await sessao.scalar(
        select(DocumentoContingencia)
        .where(
            DocumentoContingencia.modelo == MODELO,
            DocumentoContingencia.tp_emis == TPEMIS_OFFLINE,
            contingencia.na_fila(),
            *_fora_da_fila(),
            or_(
                DocumentoContingencia.proxima_tentativa.is_(None),
                DocumentoContingencia.proxima_tentativa <= agora,
            ),
        )
        .order_by(
            DocumentoContingencia.proxima_tentativa.asc().nulls_first(),
            DocumentoContingencia.emitido_em.asc(),
            DocumentoContingencia.chave.asc(),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if linha is not None:
        contingencia.reservar_para_o_worker(linha, ate=agora + RESERVA)
    return linha


async def _reler(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> tuple[DocumentoContingencia, FiscalDocument]:
    """Depois da rede: trava da chave, linha e documento, nessa ordem (a da rota de transmissão)."""
    await travar(sessao, tenant_id, f"contingencia:{chave}")
    linha = await contingencia.obter(sessao, tenant_id=tenant_id, chave=chave, para_atualizar=True)
    # Inalcançável sem linha: só o CASCADE do tenant a apaga, e com ela o documento.
    assert linha is not None
    documento = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.id == linha.fiscal_document_id
    )
    assert documento is not None
    return linha, documento


async def _adiar(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str, agora: datetime, motivo: str
) -> str:
    linha, _documento = await _reler(sessao, tenant_id, chave)
    if contingencia.e_dono(linha, agora + RESERVA):
        linha.proxima_tentativa = agora + espera(linha.tentativas)
    await sessao.commit()
    logger.info("regularizacao_nfce_adiada", extra={"chave": chave, "motivo": motivo})
    return "adiadas"


async def avisar_prazo(
    sessao: AsyncSession, tenant: Tenant, linha: DocumentoContingencia, agora: datetime
) -> int:
    prazo = linha.prazo_transmissao
    if prazo is None or agora <= prazo or linha.prazo_avisado_em is not None:
        return 0
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento=AVISO_PRAZO,
        payload={
            "chave": linha.chave,
            "modelo": linha.modelo,
            "prazo_transmissao": prazo.isoformat(),
            "prazo_regra": contingencia.para_saida(linha, agora=agora).prazo_regra,
        },
    )
    linha.prazo_avisado_em = agora
    return 1


async def _uma(
    sessao: AsyncSession,
    linha: DocumentoContingencia,
    *,
    transporte: TransporteSOAP,
    agora: datetime,
    contagem: dict[str, int],
) -> str:
    tenant_id, chave = linha.tenant_id, linha.chave
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None  # a linha tem chave estrangeira com CASCADE para o tenant
    # Relido com trava (linha, depois documento: a ordem da rota): outra transação pode tê-lo autorizado agora.
    # Antes do prazo e do escopo: com a prova gravada não há o que avisar nem transmitir.
    documento = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.id == linha.fiscal_document_id
    )
    assert documento is not None and documento.xml_assinado
    if await desfecho.sincronizar(
        sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
    ):
        return "autorizadas"
    contagem["avisos"] += await avisar_prazo(sessao, tenant, linha, agora)
    try:
        # A mesma trava da rota: o worker não transmite o que o tenant não poderia transmitir.
        await exigir_emissao_da_empresa(sessao, tenant)
        exigir_producao_habilitada(
            tenant, modelo=SLUG_NFCE, ambiente=ambiente_fiscal(linha.ambiente)
        )
    except ErroDeCliente as exc:
        linha.proxima_tentativa = agora + ESPERAS[-1]
        await sessao.commit()
        logger.info(
            "regularizacao_nfce_bloqueada", extra={"chave": chave, "codigo": exc.codigo.value}
        )
        return "bloqueadas"

    perfil = perfil_de(MODELO)
    try:
        url = await contingencia.url_do_servico(
            sessao,
            uf=linha.uf,
            modelo=MODELO,
            ambiente=linha.ambiente,
            servico=perfil.servico,
            rotulo="autorização de NFC-e",
        )
        url_consulta = await contingencia.url_do_servico(
            sessao,
            uf=linha.uf,
            modelo=MODELO,
            ambiente=linha.ambiente,
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            rotulo="consulta de NFC-e",
        )
    except ErroDeCliente:
        linha.proxima_tentativa = agora + ESPERAS[-1]
        await sessao.commit()
        return "bloqueadas"
    await desfecho.normalizar(sessao, linha, documento)
    sem_desfecho = linha.status == STATUS_SEM_CONFIRMACAO
    uf, ambiente, assinado = linha.uf, linha.ambiente, documento.xml_assinado.encode("utf-8")
    # Reserva gravada: daqui em diante nada fica travado até a resposta.
    await sessao.commit()

    try:
        resolvida = await desfecho.resolver_anterior(
            sessao, linha=linha, transporte=transporte, ator=ATOR
        )
    except ErroDeCliente as exc:
        await sessao.rollback()
        return await _adiar(sessao, tenant_id, chave, agora, f"tentativa anterior: {exc.codigo}")
    if resolvida:
        # A chave pode ter voltado à anterior, autorizada, com esta linha.
        linha, documento = await _reler(sessao, tenant_id, chave)
        if await desfecho.sincronizar(
            sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
        ):
            return "autorizadas"
        await sessao.commit()

    if sem_desfecho:
        # Pode já estar no autorizador: consulta a chave antes de qualquer reenvio.
        try:
            consultado = await reconciliacao.reconciliar(
                sessao,
                tenant_id=tenant_id,
                chave=chave,
                transporte=transporte,
                url=url_consulta,
                ambiente=ambiente,
                modelo_esperado=MODELO,
                origem=Origem(ATOR, "contingencia.regularizar"),
            )
        except _ERROS_DA_CONSULTA as exc:
            await sessao.rollback()
            return await _adiar(
                sessao, tenant_id, chave, agora, f"consulta sem desfecho: {exc!r}"[:200]
            )
        if consultado.autorizada or consultado.cancelada:
            linha, documento = await _reler(sessao, tenant_id, chave)
            await desfecho.sincronizar(
                sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
            )
            return "autorizadas"
        if consultado.cstat != CSTAT_NAO_CONSTA:
            return await _adiar(sessao, tenant_id, chave, agora, f"consulta: {consultado.cstat}")

    # Antes da rede, a linha diz que há envio sem desfecho: se o worker cair, quem pegar o item consulta antes.
    linha, documento = await _reler(sessao, tenant_id, chave)
    if await desfecho.sincronizar(
        sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
    ):
        return "autorizadas"
    if not contingencia.e_dono(linha, agora + RESERVA):
        # A rota de transmissão assumiu a linha (ou já gravou o desfecho) enquanto o worker consultava.
        await sessao.commit()
        return "adiadas"
    reservado = contingencia.reservar_envio(linha, ate=agora + RESERVA)
    transmitido_antes, documento_id = linha.transmitido_em, documento.id
    linha.transmitido_em = agora
    await sessao.commit()

    async def sem_envio(exc: Exception) -> str:
        """Nada saiu: a linha volta ao que era, para a próxima tentativa."""
        linha, _documento = await _reler(sessao, tenant_id, chave)
        if contingencia.e_dono(linha, reservado.dono):
            contingencia.desfazer_envio(linha, reservado)
            linha.transmitido_em = transmitido_antes
            linha.proxima_tentativa = agora + espera(linha.tentativas + 1)
        await sessao.commit()
        logger.info(
            "regularizacao_nfce_sem_envio", extra={"chave": chave, "erro": type(exc).__name__}
        )
        return "adiadas"

    try:
        # Uma venda, uma nota: a prova de outra tentativa pode ter chegado depois que a nota foi emitida.
        await conferir_documento_e_soltar(sessao, tenant_id, documento_id)
    except ErroDeCliente as exc:
        return await sem_envio(exc)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf, perfil.circuito, ambiente=ambiente, modelo=MODELO),
            lambda: perfil.enviar(transporte, url, assinado),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        # O circuito aberto não envia. O SOAP Fault não prova que a nota ficou de fora e segue como a queda, abaixo.
        return await sem_envio(exc)
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        linha, documento = await _reler(sessao, tenant_id, chave)
        if await desfecho.sincronizar(
            sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
        ):
            return "autorizadas"
        if not contingencia.e_dono(linha, reservado.dono):
            await sessao.commit()
            return "adiadas"
        contingencia.anotar_sem_confirmacao(linha, motivo=str(exc) or "sem resposta")
        documento.codigo_status = "SEM_CONF"
        await desfecho.acompanhar_v2(sessao, linha, documento)
        linha.proxima_tentativa = agora + espera(linha.tentativas)
        await sessao.commit()
        return "sem_confirmacao"

    retorno = perfil.interpretar(resposta, assinado, chave)
    linha, documento = await _reler(sessao, tenant_id, chave)
    if await desfecho.sincronizar(
        sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
    ):
        return "autorizadas"
    if not (retorno.autorizada or contingencia.e_dono(linha, reservado.dono)):
        await sessao.commit()
        return "adiadas"
    await desfecho.gravar_retorno(
        sessao,
        ator=ATOR,
        tenant_id=tenant_id,
        tipo_documento=perfil.tipo_documento,
        linha=linha,
        documento=documento,
        retorno=retorno,
    )
    pendente = linha.status == STATUS_SEM_CONFIRMACAO
    linha.proxima_tentativa = agora + espera(linha.tentativas) if pendente else None
    await sessao.commit()
    if linha.status == STATUS_AUTORIZADA:
        return "autorizadas"
    return "sem_confirmacao" if pendente else "rejeitadas"


async def _anotar_falha(
    sessao: AsyncSession, linha_id: uuid.UUID, agora: datetime, exc: Exception
) -> None:
    linha = await sessao.scalar(
        select(DocumentoContingencia)
        .where(DocumentoContingencia.id == linha_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if linha is None:
        # O documento (e a linha, em cascata) saiu durante a rodada: não há o que anotar.
        return
    minha = contingencia.e_dono(linha, agora + RESERVA)
    if not minha and (
        contingencia.envio_vigente(linha)
        or linha.status not in (STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO)
    ):
        # A rota assumiu a linha ou gravou o desfecho: a falha do worker não escreve por cima.
        await sessao.rollback()
        return
    # Frase estável com o tipo só: o texto da exceção pode trazer XML, chave ou documento, e o GET devolve o motivo.
    # O detalhe fica no log (`logger.exception` de quem chamou).
    linha.ultimo_motivo = (
        f"falha inesperada no worker ({type(exc).__name__}); detalhe no log do worker"
    )
    linha.proxima_tentativa = agora + ESPERAS[-1]
    await sessao.commit()


async def regularizar_agora(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    transporte: TransporteSOAP,
    relogio: Callable[[], datetime] = relogio_do_sistema,
) -> DocumentoContingencia | None:
    """O mesmo passo do worker para uma chave do tenant, agora (`POST /v1/nfce/{chave}/regularizacao`).

    Respeita a reserva e a espera da linha: item com outro worker ou ainda na espera não sai de novo, e a resposta é o
    estado gravado. Devolve a linha relida, ou `None` se a chave não é NFC-e off-line deste tenant."""
    agora = relogio()
    linha: DocumentoContingencia | None = await sessao.scalar(
        select(DocumentoContingencia)
        .where(
            DocumentoContingencia.tenant_id == tenant_id,
            DocumentoContingencia.chave == chave,
            DocumentoContingencia.modelo == MODELO,
            DocumentoContingencia.tp_emis == TPEMIS_OFFLINE,
            contingencia.na_fila(),
            *_fora_da_fila(),
            or_(
                DocumentoContingencia.proxima_tentativa.is_(None),
                DocumentoContingencia.proxima_tentativa <= agora,
            ),
        )
        .with_for_update(skip_locked=True)
    )
    if linha is not None:
        contingencia.reservar_para_o_worker(linha, ate=agora + RESERVA)
        linha_id = linha.id
        contagem = dict.fromkeys(("avisos",), 0)
        try:
            await _uma(sessao, linha, transporte=transporte, agora=agora, contagem=contagem)
        except Exception as exc:
            logger.exception("regularizacao_nfce_inesperada", extra={"chave": chave})
            await sessao.rollback()
            await _anotar_falha(sessao, linha_id, agora, exc)
    await sessao.rollback()
    return await sessao.scalar(
        select(DocumentoContingencia)
        .where(
            DocumentoContingencia.tenant_id == tenant_id,
            DocumentoContingencia.chave == chave,
            DocumentoContingencia.modelo == MODELO,
            DocumentoContingencia.tp_emis == TPEMIS_OFFLINE,
        )
        .execution_options(populate_existing=True)
    )


def transporte_do_tenant(sessao: AsyncSession, tenant_id: uuid.UUID) -> TransporteSOAP:
    """mTLS com o A1 do próprio tenant, aberto só no primeiro envio (`app.nfe.transporte_tenant`)."""
    from app.nfe.transporte_tenant import TransporteDoTenant

    return TransporteDoTenant(sessao, tenant_id)


async def processar_pendentes(
    sessao: AsyncSession,
    *,
    transporte_de: Callable[[AsyncSession, uuid.UUID], TransporteSOAP] = transporte_do_tenant,
    limite: int = 20,
    relogio: Callable[[], datetime] = relogio_do_sistema,
) -> dict[str, int]:
    """Até `limite` NFC-e off-line, uma por vez, cada uma com commits próprios. Devolve a contagem por desfecho.

    O transporte é o do tenant dono do item (`transporte_de`): o certificado de um tenant nunca transmite o
    documento de outro."""
    contagem = {
        "autorizadas": 0,
        "rejeitadas": 0,
        "sem_confirmacao": 0,
        "adiadas": 0,
        "bloqueadas": 0,
        "falhas": 0,
        "avisos": 0,
    }
    for _ in range(limite):
        agora = relogio()
        linha = await reservar(sessao, agora)
        if linha is None:
            break
        chave, linha_id = linha.chave, linha.id
        try:
            tenant = await sessao.get_one(Tenant, linha.tenant_id)
            with contexto.usando(contexto.atual(), tenant.id, tenant.consumidor_id):
                desfecho_item = await _uma(
                    sessao,
                    linha,
                    transporte=transporte_de(sessao, linha.tenant_id),
                    agora=agora,
                    contagem=contagem,
                )
        except Exception as exc:
            # Isolamento por item: a fila segue. A linha guarda o motivo (visível em GET /v1/contingencia/{chave}) e
            # espera a maior espera; a que ficou em `sem_confirmacao` é consultada antes de qualquer reenvio.
            logger.exception("regularizacao_nfce_inesperada", extra={"chave": chave})
            await sessao.rollback()
            await _anotar_falha(sessao, linha_id, agora, exc)
            desfecho_item = "falhas"
        contagem[desfecho_item] += 1
    return contagem


__all__ = [
    "AVISO_PRAZO",
    "ESPERAS",
    "RESERVA",
    "avisar_prazo",
    "espera",
    "processar_pendentes",
    "regularizar_agora",
    "relogio_do_sistema",
    "reservar",
    "transporte_do_tenant",
]
