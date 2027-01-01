"""Estado da regularização de cada documento emitido em contingência (`documentos_contingencia`).

Sempre por tenant + chave: nenhuma consulta procura chave global (isolamento entre tenants). A linha nasce junto
com o documento — no mesmo commit — para não existir documento em contingência sem prazo registrado.

**Envio em voo.** Antes da rede a linha é marcada (`reservar_envio`) e confirmada: `sem_confirmacao`, com `EM_VOO` no
motivo e o prazo da reserva em `proxima_tentativa`, a mesma coluna que o worker da NFC-e usa para a reserva dele. Nada
fica travado enquanto o autorizador não responde; quem chega com o envio vigente recebe `IDEMPOTENCIA_EM_ANDAMENTO`, e
quem chega depois de vencido consulta a chave antes de reenviar. O instante gravado é a identidade do dono, como em
`app/core/retorno_de_evento.py`.

**Reserva do worker** (`reservar_para_o_worker`). Usa a mesma coluna, mas não é envio: quem diz que há um é o motivo. O
worker só escolhe linha com o prazo vencido; a marca de envio que ela ainda traga é de quem caiu, e sai na reserva.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import regras
from app.core import retorno_de_evento
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_EPEC_RECUSADO,
    STATUS_PENDENTE,
    STATUS_REJEITADA,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import numeracao, veredito
from app.nfe.identidade import SERIES_CHAVE_CPF

#: `ultimo_motivo` da linha marcada antes da rede; todo desfecho o troca.
EM_VOO = "transmissão em andamento: aguardando o autorizador"
#: O EPEC já está no autorizador, mas a resposta não trouxe o protocolo: 573 (NF-e) e 485 (NF-e e NFC-e de SP).
CSTAT_EPEC_JA_REGISTRADO = frozenset({"573", "485"})
#: "EPEC Autorizado": a consulta da chave quando só o evento existe (MOC 7.0 §3.3.16). Gravado em `epec_cstat` enquanto ela não
#: traz o protocolo.
CSTAT_SO_O_EPEC = "124"
#: O autorizador tem o EPEC, mesmo sem o protocolo gravado aqui.
_CSTAT_EPEC_EXISTE = CSTAT_EPEC_JA_REGISTRADO | {CSTAT_SO_O_EPEC}
#: "NF-e já está inutilizada na base da SEFAZ": a nota não sai mais com este número.
CSTAT_NUMERO_INUTILIZADO = "206"
#: `epec_motivo` da linha enquanto o EPEC está na rede. O estado da linha não muda: EPEC não é autorização da nota.
EPEC_EM_VOO = "EPEC em andamento: aguardando a resposta do autorizador"
#: Por quanto tempo o envio da rota fica reservado: o mesmo da reserva do evento. Cobre a consulta da chave e o envio,
#: cada um com timeout de 30 s e sem nova tentativa.
RESERVA_DO_ENVIO = retorno_de_evento.RESERVA_DO_EVENTO
#: De quanto em quanto tempo a nota encerrada sem EPEC é consultada, até o fim do prazo dela.
VIGIA_DO_EPEC = timedelta(hours=24)


class ContingenciaOut(SobreDocumento):
    """Estado da contingência de um documento. `status=autorizada` só existe com protocolo no documento."""

    chave: ChaveDeAcesso
    modelo: str
    tp_emis: str = Field(description="tpEmis do XML (faz parte da chave de acesso)")
    modalidade: str = Field(description="SVC-AN, SVC-RS, SVC-SP, EPEC, FS-DA ou off-line")
    autorizador: str = Field(
        description="quem autoriza: a SVC, ou `normal` (transmissão posterior)"
    )
    status: str = Field(
        description="pendente, autorizada, rejeitada, sem_confirmacao ou epec_recusado"
    )
    dh_cont: datetime | None = None
    justificativa: str | None = None
    emitido_em: datetime
    prazo_transmissao: datetime | None = Field(
        default=None, description="limite do manual para chegar ao autorizador normal"
    )
    prazo_regra: str = ""
    fora_do_prazo: bool = False
    tentativas: int = 0
    ultimo_cstat: str | None = None
    ultimo_motivo: str | None = None
    transmitido_em: datetime | None = None
    autorizado_em: datetime | None = None
    epec_cstat: str | None = None
    epec_motivo: str | None = None
    epec_protocolo: str | None = None
    epec_registrado_em: datetime | None = None
    fonte: str = Field(default="", description="seção do manual oficial da modalidade")


async def url_do_servico(
    sessao: AsyncSession, *, uf: str, modelo: str, ambiente: str, servico: ServicoSefaz, rotulo: str
) -> str:
    """Endpoint da tabela oficial (`webservices_sefaz`); sem linha, 501 `TRANSMISSAO_NAO_DISPONIVEL`."""
    url: str | None = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {rotulo} para {uf.upper()} (modelo {modelo}, tpAmb {ambiente})",
        )
    return url


def status_vigente(linha: DocumentoContingencia) -> str:
    """O gravado, salvo a NF-e ou NFC-e `rejeitada` com `cStat` de autorização: a autorizada com alerta (120) que o motor
    não reconhecia. Ela pode valer na SEFAZ, e o desfecho é por consulta, como em toda linha sem confirmação."""
    if (
        linha.status == STATUS_REJEITADA
        and linha.modelo in veredito.MODELOS
        and linha.ultimo_cstat in veredito.CSTAT_SEM_PROVA
    ):
        return STATUS_SEM_CONFIRMACAO
    return linha.status


def rejeitada_sem_veredito() -> Any:
    """Condição SQL das linhas que `status_vigente` devolve à consulta."""
    return and_(
        DocumentoContingencia.status == STATUS_REJEITADA,
        DocumentoContingencia.modelo.in_(veredito.MODELOS),
        DocumentoContingencia.ultimo_cstat.in_(veredito.CSTAT_SEM_PROVA),
    )


def na_fila() -> Any:
    """Condição SQL das linhas que um worker ainda tem de resolver: as sem desfecho e as rejeitadas por engano."""
    return or_(
        DocumentoContingencia.status.in_((STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO)),
        rejeitada_sem_veredito(),
    )


def encerrada_sem_epec(linha: DocumentoContingencia) -> bool:
    """A nota terminou porque o EPEC dela nunca foi registrado (`encerrar_sem_epec`), e não por recusa do autorizador."""
    return linha.status == STATUS_REJEITADA and linha.epec_ausente_desde is not None


def vigiada() -> Any:
    """Condição SQL das encerradas sem EPEC que ainda são consultadas: o evento pode aparecer com atraso."""
    return and_(
        DocumentoContingencia.status == STATUS_REJEITADA,
        DocumentoContingencia.epec_ausente_desde.is_not(None),
        DocumentoContingencia.proxima_tentativa.is_not(None),
    )


def marcar_vigia(linha: DocumentoContingencia) -> None:
    """A próxima consulta da encerrada: uma por dia e a última no fim do prazo, quando o EPEC sem a nota passaria a
    bloquear o emitente (MOC 7.0 §3.3.8). Vencido o prazo antes, a vigia dura um dia desde o primeiro 217."""
    desde, prazo, agora = (
        linha.epec_ausente_desde,
        linha.prazo_transmissao,
        retorno_de_evento.agora(),
    )
    assert desde is not None and prazo is not None  # encerrada, e o EPEC tem prazo
    fim = max(prazo, desde + VIGIA_DO_EPEC)
    linha.proxima_tentativa = min(agora + VIGIA_DO_EPEC, fim) if agora < fim else None


def encerrar_sem_epec(linha: DocumentoContingencia, *, cstat: str, motivo: str | None) -> None:
    linha.status = STATUS_REJEITADA
    linha.ultimo_cstat = cstat
    linha.ultimo_motivo = (motivo or "")[:500] or None
    # A marca de um envio abandonado, com a reserva vencida.
    linha.epec_motivo = None
    marcar_vigia(linha)


def reabrir_encerrada(linha: DocumentoContingencia) -> None:
    """O EPEC da encerrada apareceu: ela volta à fila já."""
    linha.status = STATUS_PENDENTE
    linha.ultimo_cstat = linha.ultimo_motivo = linha.proxima_tentativa = None


async def exigir_numeros_livres(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
    modelo: str,
    serie: int,
    numero_inicial: int,
    numero_final: int,
    da_origem: ColumnElement[bool],
) -> None:
    """Antes de inutilizar a faixa: 409 se um número é de nota em contingência ainda sem desfecho, que já pode ter sido
    entregue, ou com EPEC registrado. Inutilizado, o EPEC fica sem a nota que o concilia (MOC 7.0 §3.3.17.2 B).
    `da_origem`: só as linhas da simulação, ou só as outras, conforme o pedido; as duas usam o mesmo `tpAmb`."""
    # Posições da chave de acesso: CNPJ 7 a 20, série 23 a 25 e número 26 a 34.
    chave = DocumentoContingencia.chave
    presa = await sessao.scalar(
        select(chave)
        .where(
            DocumentoContingencia.tenant_id == tenant_id,
            DocumentoContingencia.modelo == modelo,
            DocumentoContingencia.ambiente == ambiente,
            da_origem,
            func.substr(chave, 7, 14) == cnpj,
            func.substr(chave, 23, 3) == f"{serie:03d}",
            func.substr(chave, 26, 9).between(f"{numero_inicial:09d}", f"{numero_final:09d}"),
            or_(
                na_fila(),
                DocumentoContingencia.epec_motivo == EPEC_EM_VOO,
                and_(
                    or_(
                        DocumentoContingencia.epec_protocolo.is_not(None),
                        DocumentoContingencia.epec_cstat.in_(_CSTAT_EPEC_EXISTE),
                    ),
                    DocumentoContingencia.status != STATUS_AUTORIZADA,
                ),
            ),
        )
        .order_by(chave)
        .limit(1)
    )
    if presa is not None:
        raise ErroDeCliente(
            CodigoErro.NUMERO_EM_USO,
            detalhe=(
                f"a faixa tem o número da nota {presa}, emitida em contingência e ainda sem desfecho: nada foi enviado"
            ),
            proxima_acao=f"consulte GET /v1/contingencia/{presa}",
        )


def _da_chave(chave: str) -> tuple[str, int, int, int] | None:
    """Emitente, modelo, série e número da nota que pode cair numa faixa de inutilização; `None` na que não pode: só a NF-e e a
    NFC-e têm inutilização, e não a do emitente pessoa física."""
    # Posições da chave de acesso: CNPJ 7 a 20, modelo 21 e 22, série 23 a 25 e número 26 a 34.
    modelo, serie = int(chave[20:22]), int(chave[22:25])
    if modelo not in numeracao.COM_INUTILIZACAO or serie in SERIES_CHAVE_CPF:
        return None
    return chave[6:20], modelo, serie, int(chave[25:34])


async def travar_contador(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, ambiente: str
) -> None:
    """Para quem vai reservar o envio da nota já numerada (ou do EPEC dela), entre a trava da chave e a da linha: o contador da
    série até o commit da reserva, como na inutilização (ordem em `app.contrato_v2.venda`)."""
    if (partes := _da_chave(chave)) is not None:
        emitente, modelo, serie, _ = partes
        await numeracao.travar_contador(
            sessao, tenant_id, emitente=emitente, ambiente=ambiente, serie=serie, modelo=modelo
        )


async def exigir_fora_de_inutilizacao(
    sessao: AsyncSession, linha: DocumentoContingencia, *, simulada: bool
) -> None:
    """Antes de reservar o envio, com `travar_contador` já tomada: 409 com o número em inutilização. A recusada liberou o
    número, e o pedido dele pode estar na rede. A faixa simulada só barra a nota `simulada`, e a real, a real."""
    if (partes := _da_chave(linha.chave)) is None:
        return
    emitente, modelo, serie, numero = partes
    if await numeracao.em_faixa(
        sessao,
        linha.tenant_id,
        and_(numeracao.EM_INUTILIZACAO, NfeInutilizacao.simulada.is_(simulada)),
        emitente=emitente,
        ambiente=linha.ambiente,
        serie=serie,
        modelo=modelo,
        numero=numero,
    ):
        raise ErroDeCliente(
            CodigoErro.NUMERO_EM_USO,
            detalhe=(
                f"o número {numero} da série {serie} está num pedido de inutilização ainda sem desfecho: nada foi enviado"
            ),
            proxima_acao="repita o pedido de inutilização da faixa para ver o desfecho; recusado, a nota pode ser enviada",
        )


def para_saida(linha: DocumentoContingencia, *, agora: datetime | None = None) -> ContingenciaOut:
    """Contrato estável da linha; `fora_do_prazo` é calculado na hora, nunca gravado."""
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    momento = agora or datetime.now(UTC)
    fora = (
        linha.status != STATUS_AUTORIZADA
        and linha.prazo_transmissao is not None
        and momento > linha.prazo_transmissao
    )
    return ContingenciaOut(
        chave=linha.chave,
        modelo=linha.modelo,
        tp_emis=linha.tp_emis,
        modalidade=regra.nome,
        autorizador=linha.autorizador,
        status=status_vigente(linha),
        dh_cont=linha.dh_cont,
        justificativa=linha.justificativa,
        emitido_em=linha.emitido_em,
        prazo_transmissao=linha.prazo_transmissao,
        prazo_regra=regra.prazo_regra,
        fora_do_prazo=fora,
        tentativas=linha.tentativas,
        ultimo_cstat=linha.ultimo_cstat,
        ultimo_motivo=linha.ultimo_motivo,
        transmitido_em=linha.transmitido_em,
        autorizado_em=linha.autorizado_em,
        epec_cstat=linha.epec_cstat,
        epec_motivo=linha.epec_motivo,
        epec_protocolo=linha.epec_protocolo,
        epec_registrado_em=linha.epec_registrado_em,
        fonte=regra.fonte,
    )


def registrar(
    sessao: AsyncSession,
    *,
    documento: FiscalDocument,
    modelo: str,
    tp_emis: str,
    uf: str,
    ambiente: str,
    emitido_em: datetime,
    autorizador: str = regras.AUTORIZADOR_NORMAL,
    dh_cont: datetime | None = None,
    justificativa: str | None = None,
    refeita: DocumentoContingencia | None = None,
) -> DocumentoContingencia:
    """Cria a linha do documento (sem commit: o chamador grava junto com o documento).

    `refeita` é a linha da nota rejeitada na transmissão posterior que este documento corrige: "gerar novamente o arquivo
    com a mesma numeração e série, sanando a irregularidade e transmitir novamente" (MOC 7.0 Anexo IV §5). A chave pode ser
    a mesma, e o EPEC registrado é dela: a linha continua, com o documento novo.
    """
    regras.modalidade(modelo, tp_emis)  # recusa combinação que o manual não prevê
    linha = refeita or DocumentoContingencia(tenant_id=documento.tenant_id, tentativas=0)
    linha.fiscal_document_id = documento.id
    linha.modelo = modelo
    linha.chave = documento.chave or ""
    linha.tp_emis = tp_emis
    linha.uf = uf.upper()
    linha.ambiente = ambiente
    linha.autorizador = autorizador
    linha.dh_cont = dh_cont
    linha.justificativa = justificativa
    linha.emitido_em = emitido_em
    linha.prazo_transmissao = regras.prazo_de(modelo, tp_emis, emitido_em)
    linha.status = STATUS_PENDENTE
    linha.ultimo_cstat = linha.ultimo_motivo = None
    linha.proxima_tentativa = linha.prazo_avisado_em = linha.epec_ausente_desde = None
    sessao.add(linha)
    return linha


async def obter(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    para_atualizar: bool = False,
    reler: bool = False,
) -> DocumentoContingencia | None:
    """`para_atualizar`: relida e travada. `reler`: o que está gravado agora, sem travar."""
    consulta = select(DocumentoContingencia).where(
        DocumentoContingencia.tenant_id == tenant_id,
        DocumentoContingencia.chave == chave,
    )
    if para_atualizar or reler:
        # Depois da rede o objeto da sessão é de antes dela; vale o que está gravado agora.
        consulta = consulta.execution_options(populate_existing=True)
    if para_atualizar:
        consulta = consulta.with_for_update()
    linha: DocumentoContingencia | None = await sessao.scalar(consulta)
    return linha


async def listar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    status: str | None = None,
    modelo: str | None = None,
) -> list[DocumentoContingencia]:
    consulta = select(DocumentoContingencia).where(DocumentoContingencia.tenant_id == tenant_id)
    if status is not None:
        consulta = consulta.where(DocumentoContingencia.status == status)
    if modelo is not None:
        consulta = consulta.where(DocumentoContingencia.modelo == modelo)
    consulta = consulta.order_by(
        DocumentoContingencia.prazo_transmissao.asc().nulls_last(),
        DocumentoContingencia.emitido_em.asc(),
        DocumentoContingencia.chave.asc(),  # desempate: a chave é única por tenant (ordem estável)
    )
    return list((await sessao.scalars(consulta)).all())


def anotar_tentativa(
    linha: DocumentoContingencia,
    *,
    cstat: str,
    motivo: str | None,
    autorizada: bool,
    agora: datetime | None = None,
) -> None:
    """Registra o desfecho de uma transmissão ao autorizador (normal ou SVC).

    Autorizada não regride: a prova já gravada (protocolo e `proc`) vale mais que um retorno posterior.
    """
    if linha.status == STATUS_AUTORIZADA:
        return
    momento = agora or datetime.now(UTC)
    linha.tentativas += 1
    linha.transmitido_em = momento
    linha.ultimo_cstat = cstat[:4] or None
    linha.ultimo_motivo = (motivo or "")[:500] or None
    if autorizada:
        linha.status = STATUS_AUTORIZADA
        linha.autorizado_em = momento
    else:
        linha.status = STATUS_REJEITADA


def anotar_transmissao(linha: DocumentoContingencia, *, cstat: str, motivo: str | None) -> None:
    """A transmissão cuja resposta chegou depois de a linha fechar autorizada (a prova veio por outro caminho, a v1, no
    meio do envio): registra a tentativa (quantas, quando, `cStat`) sem mexer no desfecho."""
    linha.tentativas += 1
    linha.transmitido_em = datetime.now(UTC)
    linha.ultimo_cstat = cstat[:4] or None
    linha.ultimo_motivo = (motivo or "")[:500] or None


def anotar_duplicidade(linha: DocumentoContingencia, *, cstat: str, motivo: str | None) -> None:
    """O autorizador já tem a chave (204), ou diz que autorizou sem a prova: desfecho por consulta, nunca `rejeitada`."""
    linha.tentativas += 1
    linha.transmitido_em = datetime.now(UTC)
    linha.status = STATUS_SEM_CONFIRMACAO
    linha.ultimo_cstat = cstat[:4] or None
    linha.ultimo_motivo = (motivo or "")[:500] or None


def anotar_autorizada_por_consulta(linha: DocumentoContingencia) -> None:
    """O documento recebeu protocolo por consulta/reconciliação: a linha passa a autorizada, e sai da fila."""
    if linha.ultimo_motivo == EM_VOO:
        linha.ultimo_motivo = None
    linha.status = STATUS_AUTORIZADA
    linha.autorizado_em = datetime.now(UTC)
    linha.proxima_tentativa = None


def anotar_sem_confirmacao(linha: DocumentoContingencia, *, motivo: str) -> None:
    linha.tentativas += 1
    linha.transmitido_em = datetime.now(UTC)
    linha.status = STATUS_SEM_CONFIRMACAO
    linha.ultimo_cstat = None
    linha.ultimo_motivo = motivo[:500] or None


@dataclass(frozen=True, slots=True)
class EnvioReservado:
    """O envio em voo: o dono (o prazo gravado) e o que a linha era, para voltar a ser se nada sair."""

    dono: datetime
    status: str
    ultimo_motivo: str | None
    proxima_tentativa: datetime | None


def envio_vigente(linha: DocumentoContingencia) -> bool:
    """Há um envio desta linha em voo (a transmissão, da rota ou do worker, ou o EPEC) dentro do prazo da reserva."""
    transmissao = linha.status == STATUS_SEM_CONFIRMACAO and linha.ultimo_motivo == EM_VOO
    return (
        (transmissao or linha.epec_motivo == EPEC_EM_VOO)
        and linha.proxima_tentativa is not None
        and linha.proxima_tentativa > retorno_de_evento.agora()
    )


def exigir_sem_envio_vigente(linha: DocumentoContingencia) -> None:
    if envio_vigente(linha):
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "este documento já está sendo transmitido por outra requisição; nada foi reenviado. Repita o mesmo "
                "pedido em instantes para ver o desfecho"
            ),
        )


def reservar_envio(linha: DocumentoContingencia, *, ate: datetime) -> EnvioReservado:
    """Marca o envio em voo (sem commit). Se o processo cair, a linha já diz que o desfecho não é conhecido."""
    reservado = EnvioReservado(
        dono=ate,
        status=linha.status,
        ultimo_motivo=linha.ultimo_motivo,
        proxima_tentativa=linha.proxima_tentativa,
    )
    linha.status = STATUS_SEM_CONFIRMACAO
    linha.ultimo_motivo = EM_VOO
    linha.proxima_tentativa = ate
    return reservado


def reservar_para_o_worker(linha: DocumentoContingencia, *, ate: datetime) -> None:
    """Tira da fila a linha livre e vencida (sem commit). A marca do envio abandonado sai, para o prazo novo não a
    revalidar; `sem_confirmacao` fica, e com ele a consulta da chave antes de reenviar."""
    if linha.ultimo_motivo == EM_VOO:
        linha.ultimo_motivo = None
    if linha.epec_motivo == EPEC_EM_VOO:
        linha.epec_motivo = None
    linha.proxima_tentativa = ate


def e_dono(linha: DocumentoContingencia, dono: datetime) -> bool:
    """A linha relida ainda é desta tentativa? Só o dono grava recusa, dúvida ou espera."""
    return linha.proxima_tentativa == dono


def desfazer_envio(linha: DocumentoContingencia, reservado: EnvioReservado) -> None:
    """Nada saiu (ou a consulta não deu desfecho): a linha volta a ser o que era."""
    linha.status = reservado.status
    linha.ultimo_motivo = reservado.ultimo_motivo
    linha.proxima_tentativa = reservado.proxima_tentativa


def reservar_epec(linha: DocumentoContingencia, *, ate: datetime) -> EnvioReservado:
    """Marca o EPEC em voo (sem commit); `ultimo_motivo` guarda o `epec_motivo` de antes.

    Documento com EPEC não está na fila do worker: fora do envio, `proxima_tentativa` é sempre nula.
    """
    reservado = EnvioReservado(
        dono=ate,
        status=linha.status,
        ultimo_motivo=None if linha.epec_motivo == EPEC_EM_VOO else linha.epec_motivo,
        proxima_tentativa=None,
    )
    linha.epec_motivo = EPEC_EM_VOO
    # O 217 de antes não fala deste envio.
    linha.epec_ausente_desde = None
    linha.proxima_tentativa = ate
    return reservado


def reabrir_epec(linha: DocumentoContingencia) -> None:
    """O EPEC recusado foi enviado de novo e a resposta não veio: a linha volta a esperar o registro."""
    linha.status = STATUS_PENDENTE
    linha.epec_cstat = None
    linha.epec_motivo = None


def soltar_abandonado(linha: DocumentoContingencia, rejeicao: dict[str, Any]) -> None:
    """O processo caiu com o reenvio de uma recusada na rede, a reserva venceu e a consulta não conhece a chave: a linha
    volta à recusa de antes, cujo motivo a marca do envio tinha coberto (`rejeicao`, a que o registro do `/v2` guarda)."""
    if linha.epec_motivo == EPEC_EM_VOO:
        linha.epec_motivo = rejeicao["xMotivo"]
    else:
        linha.status = STATUS_REJEITADA
        linha.ultimo_motivo = rejeicao["xMotivo"]
    linha.proxima_tentativa = None


def devolver_a_fila(linha: DocumentoContingencia) -> None:
    """Fim do envio da rota: solta a reserva. A NFC-e off-line sem desfecho volta já à fila do worker."""
    na_fila = linha.modelo == "65" and linha.tp_emis == "9"
    sem_desfecho = linha.status == STATUS_SEM_CONFIRMACAO
    linha.proxima_tentativa = retorno_de_evento.agora() if na_fila and sem_desfecho else None


def instante_do_registro(valor: str | None) -> datetime | None:
    """`dhRegEvento` (AAAA-MM-DDThh:mm:ssTZD) como instante; sem fuso ou fora do formato, `None`."""
    try:
        instante = datetime.fromisoformat(valor or "")
    except ValueError:
        return None
    return instante if instante.tzinfo is not None else None


def epec_registro(linha: DocumentoContingencia) -> tuple[str, datetime] | None:
    """`(protocolo, data/hora do registro)` do EPEC; `None` sem os dois (o EPEC só conta registrado com ambos)."""
    if linha.epec_protocolo and linha.epec_registrado_em is not None:
        return linha.epec_protocolo, linha.epec_registrado_em
    return None


def epec_no_autorizador(linha: DocumentoContingencia) -> bool:
    """O autorizador tem o EPEC, com o protocolo gravado aqui ou não."""
    return epec_registro(linha) is not None or linha.epec_cstat in _CSTAT_EPEC_EXISTE


def epec_preso_na_sefaz(linha: DocumentoContingencia) -> bool:
    """O EPEC está lá e a nota não tem como sair por aqui: a consulta não devolve o registro dele (124 sem o protocolo), ou o
    número da nota foi inutilizado (206)."""
    if linha.status == STATUS_AUTORIZADA or not epec_no_autorizador(linha):
        return False
    return linha.epec_cstat == CSTAT_SO_O_EPEC or (
        linha.status == STATUS_REJEITADA and linha.ultimo_cstat == CSTAT_NUMERO_INUTILIZADO
    )


def pedir_liberacao_do_epec(linha: DocumentoContingencia) -> str:
    return (
        f"peça à SEFAZ da sua UF a liberação do EPEC da chave {linha.chave}: sem a NF-e dele autorizada, a contingência EPEC "
        "fica bloqueada para o emitente depois do prazo (MOC 7.0, Visão Geral, §3.3.17.2, pp. 41-42)"
    )


def anotar_epec_sem_protocolo(linha: DocumentoContingencia, motivo: str | None) -> None:
    """A consulta diz que o EPEC existe (124) e não traz o registro. O recusado guarda a recusa dele."""
    if linha.status != STATUS_EPEC_RECUSADO:
        linha.epec_cstat, linha.epec_motivo = CSTAT_SO_O_EPEC, (motivo or "")[:500] or None


def esquecer_epec_sem_protocolo(linha: DocumentoContingencia) -> None:
    """A consulta seguinte não conhece a chave (217): o 124 de antes não vale mais."""
    if linha.epec_cstat == CSTAT_SO_O_EPEC:
        linha.epec_cstat = linha.epec_motivo = None


def anotar_epec(
    linha: DocumentoContingencia,
    *,
    aceito: bool,
    cstat: str | None,
    motivo: str | None,
    protocolo: str | None,
    registrado_em: datetime | None = None,
) -> None:
    """Resultado do registro do EPEC. Recusado: o documento não pode circular com DANFE de EPEC.

    `573` (duplicidade) também é aceite: o EPEC já estava registrado, e o retorno pode vir sem `nProt`. O que já
    está guardado não é apagado por uma resposta que não o repete.

    O DANFE de EPEC leva "número e data e hora do protocolo" (MOC 7.0 Anexo II §3.9.3): protocolo e data/hora do
    registro só são gravados juntos. Retorno com um sem o outro não grava nenhum e não inventa a hora.
    """
    linha.epec_cstat = (cstat or "")[:4] or None
    linha.epec_motivo = (motivo or "")[:500] or None
    if not aceito:
        linha.status = STATUS_EPEC_RECUSADO
        return
    if protocolo and registrado_em is not None:
        linha.epec_protocolo = protocolo[:20]
        linha.epec_registrado_em = registrado_em
    elif epec_registro(linha) is None:
        linha.epec_motivo = (
            f"EPEC não registrado: retorno sem protocolo ou sem data/hora do registro ({linha.epec_motivo or 'sem motivo'})"
        )[:500]
    linha.status = STATUS_PENDENTE


def anotar_epec_a_confirmar(
    linha: DocumentoContingencia, *, cstat: str | None, motivo: str | None, falta: str
) -> None:
    """Retorno de sucesso ou duplicidade que não identifica este EPEC: nada é afirmado, a consulta decide.

    A linha fica pendente, sem protocolo novo (o que já estava gravado fica) e sem virar recusa.
    """
    anotar_epec(
        linha,
        aceito=True,
        cstat=cstat,
        motivo=(
            f"retorno {cstat or ''} sem identificar este EPEC ({falta}); a confirmar pela consulta da situação "
            f"({motivo or 'sem motivo'})"
        ),
        protocolo=None,
    )


__all__ = [
    "CSTAT_EPEC_JA_REGISTRADO",
    "CSTAT_SO_O_EPEC",
    "EM_VOO",
    "EPEC_EM_VOO",
    "RESERVA_DO_ENVIO",
    "ContingenciaOut",
    "EnvioReservado",
    "anotar_autorizada_por_consulta",
    "anotar_duplicidade",
    "anotar_epec",
    "anotar_epec_a_confirmar",
    "anotar_epec_sem_protocolo",
    "anotar_sem_confirmacao",
    "anotar_tentativa",
    "desfazer_envio",
    "devolver_a_fila",
    "e_dono",
    "encerrada_sem_epec",
    "encerrar_sem_epec",
    "envio_vigente",
    "epec_no_autorizador",
    "epec_preso_na_sefaz",
    "epec_registro",
    "esquecer_epec_sem_protocolo",
    "exigir_fora_de_inutilizacao",
    "exigir_numeros_livres",
    "exigir_sem_envio_vigente",
    "instante_do_registro",
    "listar",
    "marcar_vigia",
    "obter",
    "para_saida",
    "pedir_liberacao_do_epec",
    "reabrir_encerrada",
    "reabrir_epec",
    "registrar",
    "reservar_envio",
    "reservar_epec",
    "reservar_para_o_worker",
    "soltar_abandonado",
    "travar_contador",
    "url_do_servico",
    "vigiada",
]
