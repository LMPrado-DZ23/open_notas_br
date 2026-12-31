"""Envio de evento sem travar durante a rede: reserva da tentativa e retorno que não serve de prova.

**Reserva.** A trava do evento (advisory lock) só vale dentro da transação, e a rede não pode rodar com ela aberta.
Sem mais nada, duas requisições iguais ao mesmo tempo achariam a mesma linha pendente e as duas transmitiriam. Por
isso, sob a trava e antes da rede, a linha pendente é *reservada*: `reservado_ate` vai para `agora + RESERVA_DO_EVENTO`
e o commit grava a reserva (o mesmo desenho de `RESERVA_DE_ENTREGA` em `app/webhooks/service.py`). Quem acha linha
pendente com reserva vigente responde `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar. A reserva é solta quando a tentativa
termina (resposta ou erro, porque aí nada dela está mais em voo) e vence sozinha se o processo cair: então o MESMO
evento pode ser reenviado, e o 631 do autorizador resolve a dúvida.

**Depois da rede**, a trava volta e a linha é relida: o desfecho já gravado por outra requisição nunca é sobrescrito.
A única troca permitida é a prova (135 com `procEvento` no XSD) no lugar de um desfecho sem prova (o 631 ou a
rejeição de outra tentativa do mesmo evento assinado, que respondeu antes).

**Recusa da repetição.** A recusa (108, por exemplo) de um envio que repete tentativa sem resposta fala só dele: não diz
se o envio anterior foi registrado. A linha segue pendente, com o XML que tinha, e a resposta avisa (`desfecho_pendente`).
Gravá-la encerraria a dúvida, e o 631 seguinte seria lido como evento de outra origem, com um segundo evento na sequência
seguinte. O mesmo vale quando a dúvida nasce no meio: a reserva venceu, outra tentativa do mesmo evento a tomou e enviou, e a
resposta desta chega depois (`Duvida`). A dúvida só acaba com o registro, o 631 ou a consulta que prova a ausência.

**Prova da ausência.** A consulta que não lista o evento só o prova ausente se nenhum envio dele, de rota nenhuma (`/v1`, `/v2`
ou worker), começou nos 10 minutos antes de ela sair ou depois disso (`limite_da_ausencia`). A reserva não serve para isso: o
timeout a solta. Por isso `reservar`, por onde todo envio passa, grava também `ultimo_envio_em`, pelo relógio do banco e no commit
que antecede a rede; quem apaga, marca ou fecha a tentativa relê esse instante sob a trava, depois da resposta (`enviado_desde`).

**Retorno sem prova.** O autorizador respondeu (135/136 sem `procEvento` válido no XSD, retorno de outro evento,
`retEvento` ilegível): isso não vira aceite, mas o retorno bruto não se perde. Fica na linha pendente (`motivo`,
`cstat` nulo), para a consulta ou o operador resolverem.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from lxml import etree
from sqlalchemy import delete, func, select
from sqlalchemy import inspect as inspecionar
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento

MARCA = "retorno do autorizador sem prova (não é aceite): "
#: `motivo` da linha sem desfecho que a consulta provou não estar no autorizador, quando ela não pode ser apagada (o pedido
#: do `/v2/recebidos` depende dela). A tentativa seguinte a reaproveita como linha recusada, e limpa a marca.
AUSENTE = "a consulta ao autorizador provou que este evento não está registrado"
CSTAT_DUPLICIDADE = "631"
#: Um só por documento: o que está registrado é o do pedido, seja de quando for e com que texto for. Os outros se repetem.
EVENTOS_UNICOS = frozenset({"cancelamento", "cancelamento_substituicao", "encerramento"})
#: O retorno de um evento é pequeno; o teto só impede uma resposta absurda de inchar a linha.
LIMITE = 64_000
#: Quanto uma tentativa em mãos fica reservada. O timeout do transporte é de 30 s (`ClienteSefaz`) e a chamada não
#: tem nova tentativa: 3 minutos dão uma margem de seis vezes; só vence se o processo caiu no meio.
RESERVA_DO_EVENTO = timedelta(minutes=3)
#: Por quanto tempo um envio que começou ainda pode chegar ao autorizador, ou aparecer na consulta dele.
JANELA_DO_ENVIO = timedelta(minutes=10)
#: `mensagem_status` da linha gravada **antes** da rede: a tentativa está com o autorizador. Com `SEM_CONF` (o
#: desfecho ainda não é conhecido) e `updated_at` dentro de `RESERVA_DA_EMISSAO`, a repetição responde
#: `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar; vencida (o processo caiu no meio), vale o `SEM_CONF`: consultar a chave.
EM_VOO = "transmissão em andamento: aguardando o autorizador"
#: O mesmo prazo da reserva do evento (`RESERVA_DO_EVENTO`): seis vezes o timeout do transporte, sem nova
#: tentativa; só vence se o processo caiu no meio.
RESERVA_DA_EMISSAO = RESERVA_DO_EVENTO


def agora() -> datetime:
    """O relógio da reserva (os testes o movem em vez de dormir)."""
    return datetime.now(UTC)


class RetornoSemProva(ErroDeCliente):
    """`AUTORIZADOR_INACESSIVEL` (504) mantido pelo contrato, com o retorno bruto para gravar."""

    def __init__(self, *, detalhe: str, elemento: etree._Element) -> None:
        super().__init__(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=detalhe, pode_ter_sido_processada=True
        )
        self.bruto = etree.tostring(elemento, encoding="unicode")[:LIMITE]


def _concluida_por_outra() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe="outra requisição concluiu este mesmo evento enquanto esta aguardava; repita o pedido",
    )


#: Recusas que o serviço do evento faz antes de qualquer envio: certificado (inclusive o que falta ao abrir o transporte),
#: trava de produção, estado do documento, leiaute, CNPJ que o leiaute não aceita e texto diferente do pedido sem
#: desfecho. Nada saiu na tentativa.
RECUSAS_ANTES_DA_REDE = frozenset(
    {
        CodigoErro.CERTIFICADO_AUSENTE,
        CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
        CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
        CodigoErro.IDEMPOTENCIA_CONFLITO,
        CodigoErro.REGRA_LEIAUTE,
        CodigoErro.CAPACIDADE_INDISPONIVEL,
        CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO,
    }
)


def nada_saiu(erro: BaseException) -> bool:
    """A falha do envio garante que o evento não está no autorizador: o A1 não abriu a conexão (`ErroCertificado`), o
    circuito estava aberto ou o serviço recusou antes da rede (`RECUSAS_ANTES_DA_REDE`). Queda, timeout, resposta
    ilegível e SOAP Fault não entram: o evento pode ter chegado. O Fault `soap:Receiver` acusa o processamento no
    servidor e não diz se o evento foi gravado (SOAP 1.2, parte 1, §5.4.6), e a DC-e já decidiu assim."""
    # Na chamada: os certificados dependem do núcleo.
    from app.certificates.cofre import ErroCertificado
    from app.core.circuit import CircuitoAberto

    if isinstance(erro, ErroCertificado | CircuitoAberto):
        return True
    return isinstance(erro, ErroDeCliente) and (
        erro.codigo in RECUSAS_ANTES_DA_REDE
        # O circuito aberto que o serviço do evento já traduziu.
        or erro.extras.get("pode_ter_sido_processada") is False
    )


def detalhe_do_evento(evento: str | bytes | etree._Element | None) -> bytes:
    """O `detEvento` do pedido em C14N exclusiva: o que o evento pede, igual dentro ou fora do envelope do autorizador
    (`procEvento*`) e sem `dhEvento`, sequência nem assinatura. A comparação única de conteúdo dos eventos: dois pedidos
    são o mesmo evento só com o mesmo detalhe (a carta de correção de outro texto, a vinculação de outro pagamento, o
    desacordo de outro motivo não são). Vazio sem XML legível ou sem `detEvento`."""
    if evento is None:
        return b""
    if isinstance(evento, etree._Element):
        raiz = evento
    else:
        bruto = evento.encode("utf-8") if isinstance(evento, str) else evento
        try:
            # Na chamada: o parser endurecido mora fora do núcleo do evento.
            from app.core.xml_seguro import parser_endurecido

            raiz = etree.fromstring(bruto, parser_endurecido())
        except etree.XMLSyntaxError:
            return b""
    detalhe = next(raiz.iterfind(".//{*}detEvento"), None)
    return b"" if detalhe is None else etree.tostring(detalhe, method="c14n", exclusive=True)


def _resumo_do_detalhe(xml: str | None) -> str:
    return hashlib.sha256(detalhe_do_evento(xml)).hexdigest()


def ligar_pedido(pedido: EventoV2, linha: NfeEvento, enviado: str | None = None) -> None:
    """Na transação que grava a intenção, antes da rede: a linha e o conteúdo dela passam a ser os deste pedido. `enviado` é o
    XML que vai à rede quando a linha guarda o de outro pedido (dois cancelamentos do mesmo evento dividem a linha)."""
    pedido.nfe_evento_id = linha.id
    pedido.detalhe_sha256 = _resumo_do_detalhe(enviado or linha.xml_evento)


def conteudo_do_pedido(pedido: EventoV2, linha: NfeEvento) -> bool:
    """O conteúdo da linha ainda é o que este pedido mandou? Ela pode ter passado a outro: a consulta provou que a sequência é
    de evento de outro sistema, ou a recusa deste a deixou livre. O evento único cumpre o pedido com qualquer texto. O pedido
    de antes da coluna não guardou o conteúdo, e vale a ligação."""
    return (
        pedido.tipo in EVENTOS_UNICOS
        or pedido.detalhe_sha256 is None
        or pedido.detalhe_sha256 == _resumo_do_detalhe(linha.xml_evento)
    )


def soltar_pedido(pedido: EventoV2, duplicidade: str | None) -> None:
    """O registrado na sequência é de outro pedido, e este não foi registrado: a repetição vai à seguinte."""
    pedido.nfe_evento_id = None
    pedido.estado = "nao_registrado"
    pedido.rejeicao = {
        "cStat": duplicidade,
        "xMotivo": "a sequência já tem, no autorizador, evento de outro conteúdo",
    }


def registrar_pedido(pedido: EventoV2, linha: NfeEvento, *, duplicidade: str) -> bool:
    """A única passagem de um pedido do `/v2` a `registrado`, com a linha que tem a prova. Falso, e o pedido solto, se a prova
    é de outro conteúdo: não depende de quem chegou primeiro à trava."""
    registrado = conteudo_do_pedido(pedido, linha)
    if registrado:
        pedido.nfe_evento_id = linha.id
        pedido.estado = "registrado"
        pedido.rejeicao = None
    else:
        soltar_pedido(pedido, duplicidade)
    # Gravada sempre: outra transação pode ter zerado a ligação depois de este pedido ser lido.
    flag_modified(pedido, "nfe_evento_id")
    return registrado


async def desligar_pedidos(
    db: AsyncSession, linha_id: uuid.UUID, *, duplicidade: str
) -> set[uuid.UUID]:
    """A consulta provou que a sequência desta linha é, no autorizador, de um evento de outro conteúdo: a linha passa a ser
    a dele, e a prova dele não registra os pedidos do `/v2` que ela tinha. O que este sistema enviou nessa sequência não foi
    registrado, nem será: os pedidos sem desfecho ficam `nao_registrado`, e a repetição vai à sequência seguinte.

    Não serve ao evento único (cancelamento, encerramento), que o do outro sistema cumpre; menos no CT-e e no MDF-e, em que a
    consulta só dá ao pedido o cancelamento que ele enviou. Devolve os pedidos que
    ficaram `nao_registrado`.
    """
    soltos: set[uuid.UUID] = set()
    pedidos = await db.scalars(
        select(EventoV2)
        .where(EventoV2.nfe_evento_id == linha_id)
        # Quem está gravando o pedido pode esperar o documento, que esta transação tem: ele não espera por ela. O pulado sai
        # em `registrar_pedido`.
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    for pedido in pedidos.all():
        if pedido.estado == "situacao_incerta":
            soltar_pedido(pedido, duplicidade)
            soltos.add(pedido.id)
        pedido.nfe_evento_id = None
    return soltos


def recusa_em_duvida(
    cstat: str | None, motivo: str | None, *, consultar: str | None = None
) -> ErroDeCliente:
    """A resposta da v1 à recusa da repetição de uma tentativa sem resposta (`desfecho_pendente`): 504, como a queda.

    Uma regra só para a v1, em todo modelo: a dúvida nunca sai com status de sucesso, que quem olha só o status tomaria
    por aceite. `consultar` é a rota que consulta o documento e solta a tentativa ausente; sem ela (a consulta do modelo
    não a solta), a saída é repetir o mesmo pedido."""
    if consultar is not None:
        acao = (
            f"repita o MESMO pedido ou consulte o documento ({consultar}): a consulta que mostra o documento autorizado "
            "sem o evento, 10 minutos depois do último envio, solta a tentativa"
        )
    else:
        acao = (
            "repita o MESMO pedido: registrado agora (135) ou já registrado antes (631), o desfecho fecha; o evento pedido "
            "por /v2 se decide em POST .../eventos/{idempotencia}/reconsultar"
        )
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=(
            f"o autorizador recusou a repetição (cStat {cstat}), e a recusa não diz se a tentativa anterior, sem "
            "resposta, foi registrada: o evento segue sem desfecho"
        ),
        cstat=cstat,
        motivo=motivo,
        pode_ter_sido_processada=True,
        desfecho_pendente=True,
        proxima_acao=acao,
    )


def fault_no_evento(erro: BaseException, **extras: Any) -> ErroDeCliente:
    """O SOAP Fault no envio de um evento: não prova que o autorizador deixou de registrá-lo (`soap:Receiver` acusa o
    servidor), então o evento fica sem desfecho, com a intenção guardada, como na queda. Regra única do Fault em evento."""
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=(
            "o autorizador respondeu SOAP Fault ao evento, e o Fault não prova que ele ficou de fora: o evento ficou "
            "sem desfecho. Repita o MESMO pedido (reenvia a mesma intenção) ou consulte o documento antes de pedir "
            "outro texto"
        ),
        motivo=str(erro),
        pode_ter_sido_processada=True,
        **extras,
    )


class _Linha(Protocol):
    cstat: str | None
    motivo: str | None
    proc_evento: str | None
    reservado_ate: datetime | None


class _LinhaEnviada(Protocol):
    ultimo_envio_em: Any
    created_at: Any


class _LinhaDeEvento(Protocol):
    tenant_id: Any
    tipo_evento: str
    sequencia: int
    cstat: str | None
    xml_evento: str | None


#: O que a linha recusada tinha antes de a nova tentativa a reaproveitar.
CAMPOS_DO_DESFECHO = ("cstat", "motivo", "protocolo_evento", "proc_evento", "xml_evento")


def foto_do_desfecho(linha: Any) -> dict[str, Any]:
    """Tirada antes de a linha recusada virar a intenção da nova tentativa; `transmitir` a devolve se nada saiu."""
    return {campo: getattr(linha, campo) for campo in CAMPOS_DO_DESFECHO}


def pode_estar_registrado(linha: _Linha | None) -> bool:
    """Há tentativa anterior nesta linha, sem desfecho e sem a prova da ausência: o evento pode estar no autorizador."""
    return linha is not None and linha.cstat is None and linha.motivo != AUSENTE


@dataclass(slots=True)
class Duvida:
    """Outra tentativa do mesmo evento pode tê-lo registrado: a recusa desta não encerra a linha."""

    #: Começa com `pode_estar_registrado`; `transmitir` a liga se outra tentativa tomou a reserva durante a rede.
    existe: bool


async def sem_os_de_outra_origem[L: _LinhaDeEvento](
    db: AsyncSession, linhas: Sequence[L], *, chave: str
) -> list[L]:
    """As linhas, menos o 631 que a trilha registrou como não aceito: a sequência é de outra origem.

    Hoje essa linha fica sem XML, e isso basta. A gravada antes de 2026-12-25 guardou o XML do pedido recusado, igual ao do
    631 aceito; quem as separa é o `aceito` da trilha, gravado na mesma transação. Sem a trilha (dado eliminado a pedido
    do titular), a linha conta como nossa."""
    em_631 = [item for item in linhas if item.cstat == CSTAT_DUPLICIDADE and item.xml_evento]
    if not em_631:
        return list(linhas)
    alheias = set(
        await db.scalars(
            select(AuditoriaEvento.detalhe["sequencia"].as_integer()).where(
                AuditoriaEvento.tenant_id == em_631[0].tenant_id,
                AuditoriaEvento.recurso_id == chave,
                AuditoriaEvento.resultado == CSTAT_DUPLICIDADE,
                AuditoriaEvento.detalhe["tipo_evento"].as_string() == em_631[0].tipo_evento,
                AuditoriaEvento.detalhe["aceito"].as_boolean().is_(False),
            )
        )
    )
    return [item for item in linhas if item not in em_631 or item.sequencia not in alheias]


class _Resultado(Protocol):
    @property
    def registrado(self) -> bool: ...


def exigir_sem_reserva_vigente(linha: _Linha | None) -> None:
    """Linha pendente com reserva vigente é tentativa em voo: esta requisição não envia."""
    if linha is None or linha.cstat is not None or linha.reservado_ate is None:
        return
    if linha.reservado_ate > agora():
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "este evento já está sendo enviado ao autorizador por outra requisição; nada foi reenviado. "
                "Repita o mesmo pedido em instantes para ver o desfecho"
            ),
        )


async def travar_linhas_do_evento(db: AsyncSession, documento_id: uuid.UUID) -> None:
    """Antes de gravar a intenção, com a trava do evento: o documento fiscal e o registro do `/v2` dele, nessa ordem
    (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`). A linha do evento e o pedido pedem as duas pela chave estrangeira, e dois
    eventos do mesmo documento se esperariam, cada um com uma parte."""
    await db.execute(
        select(FiscalDocument.id).where(FiscalDocument.id == documento_id).with_for_update()
    )
    await db.execute(
        select(DocumentoV2.id)
        .where(DocumentoV2.fiscal_document_id == documento_id)
        .order_by(DocumentoV2.id)
        .with_for_update()
    )


def reservar(linha: _Linha) -> datetime:
    """Reserva a tentativa; o commit que se segue a grava e solta a trava.

    Devolve o instante gravado: ele é a identidade do dono. Só quem reservou (o valor relido sob a trava ainda é
    este) solta a reserva ou escreve na linha pendente; se a reserva já é de outra tentativa, a antiga não a toca.
    """
    dono = agora() + RESERVA_DO_EVENTO
    linha.reservado_ate = dono
    if hasattr(type(linha), "ultimo_envio_em"):  # a manifestação da NF-e tem o `enviado_em` dela
        cast(Any, linha).ultimo_envio_em = func.clock_timestamp()
    return dono


async def limite_da_ausencia(db: AsyncSession) -> datetime:
    """Chamar **antes** de perguntar ao autorizador: envio que começou deste instante em diante pode não estar na resposta."""
    momento: datetime = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    return momento - JANELA_DO_ENVIO


def enviado_desde(linha: _LinhaEnviada, limite: datetime) -> bool:
    """Algum envio desta linha, de qualquer rota, começou depois do `limite`. A linha tem de vir relida, sob a trava. Sem o
    instante (gravada por versão anterior), vale a data de criação."""
    return bool((linha.ultimo_envio_em or linha.created_at) >= limite)


def _e_dono(linha: _Linha, dono: datetime) -> bool:
    return linha.cstat is None and linha.reservado_ate == dono


async def _soltar(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
    *,
    volta: Mapping[str, Any] | None = None,
) -> None:
    """Fim de uma tentativa que não resolveu a linha: solta a reserva SE ainda for dela, sob a trava e com a linha
    relida. Reserva de outra tentativa (ou linha já resolvida) não é tocada. `volta`: o desfecho a devolver."""
    await retomar_trava()
    await db.refresh(linha)
    if _e_dono(linha, dono):
        for campo, valor in (volta or {}).items():
            setattr(linha, campo, valor)
        linha.reservado_ate = None
        await db.commit()
    else:
        await db.rollback()


async def guardar(
    db: AsyncSession,
    linha: _Linha,
    erro: RetornoSemProva,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
) -> None:
    """Grava o retorno bruto na linha pendente, com a trava retomada e a linha relida, SE a reserva ainda é desta
    tentativa. Se é de outra, nada é gravado e esta responde o erro dela. Se outra requisição já resolveu a linha,
    o resultado dela vale e a resposta é `IDEMPOTENCIA_EM_ANDAMENTO`.
    """
    await retomar_trava()
    await db.refresh(linha)
    if _e_dono(linha, dono):
        linha.motivo = MARCA + erro.bruto
        linha.reservado_ate = None
        await db.commit()
        return
    resolvida = linha.cstat is not None  # antes do rollback: depois dele o atributo expira
    await db.rollback()
    if resolvida:
        raise _concluida_por_outra()


async def retomar_e_reler(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    *,
    prova: bool = False,
) -> None:
    """Depois da rede: retoma a trava e relê a linha. Se outra requisição já a resolveu, o desfecho dela vale e esta
    responde que o evento já foi concluído. Exceção: a prova (`prova`) substitui desfecho sem prova.

    Resposta com desfecho vale mesmo com a reserva vencida (a linha ainda pendente): a de quem estiver em voo
    depois dela encontra a linha resolvida e não a sobrescreve.
    """
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is None or (prova and linha.proc_evento is None):
        return
    await db.rollback()
    raise _concluida_por_outra()


async def transmitir[R: _Resultado](
    db: AsyncSession,
    linha: _Linha,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
    enviar: Callable[[], Awaitable[tuple[R, bytes | None]]],
    dono: datetime,
    nova: bool = False,
    recusada: Mapping[str, Any] | None = None,
    duvida: Duvida | None = None,
) -> tuple[R, bytes | None]:
    """Envia e lê o desfecho SEM trava; a trava volta depois, com a linha relida e a reserva solta.

    `nova`: a linha nasceu nesta tentativa. Se a falha garante que nada saiu (`nada_saiu`), ela some, se a reserva ainda é
    desta tentativa e ela continua sem desfecho, como na NF-e: só a intenção que a própria tentativa gravou, nunca a de
    outra nem a que a consulta provou no meio. O que pode ter chegado ao autorizador fica, com a reserva solta.

    `recusada`: o desfecho (`foto_do_desfecho`) da linha que esta tentativa reaproveitou. Se nada saiu, ele volta: sem isso
    a linha ficaria pendente, e a próxima recusa seria lida como dúvida sobre um envio que não houve.

    `duvida`: ligada aqui se, relida a linha sob a trava, a reserva já não é desta tentativa: outra enviou o mesmo evento.
    A reserva da outra fica como está; quem chama a limpa se gravar o desfecho."""

    try:
        resultado, proc = await enviar()
    except RetornoSemProva as sem_prova:
        await guardar(db, linha, sem_prova, retomar_trava=retomar_trava, dono=dono)
        raise
    except Exception as erro:
        if nova and nada_saiu(erro):
            await retomar_trava()
            estado = inspecionar(linha)
            modelo = estado.mapper.class_
            apagada = await db.execute(
                delete(modelo)
                .where(
                    modelo.id == estado.identity[0],
                    modelo.reservado_ate == dono,
                    modelo.cstat.is_(None),
                    modelo.proc_evento.is_(None),
                )
                # Quem decide é o banco: a linha da sessão pode estar velha (outra tentativa tomou a reserva).
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if cast(Any, apagada).rowcount:
                raise
        await _soltar(db, linha, retomar_trava, dono, volta=recusada if nada_saiu(erro) else None)
        raise
    await retomar_e_reler(
        db,
        linha,
        retomar_trava,
        prova=bool(resultado.registrado and proc is not None),
    )
    if duvida is not None and not _e_dono(linha, dono):
        duvida.existe = True
    else:
        linha.reservado_ate = None
    return resultado, proc


@asynccontextmanager
async def concluindo(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
) -> AsyncIterator[None]:
    """Envolve a gravação do desfecho (campos, auditoria, commit): se ela falhar, nada do desfecho fica gravado e a
    reserva é solta (se ainda for desta tentativa), em vez de segurar a repetição pelo prazo inteiro."""
    try:
        yield
    except Exception:
        await db.rollback()
        await _soltar(db, linha, retomar_trava, dono)
        raise


__all__ = [
    "AUSENTE",
    "EM_VOO",
    "EVENTOS_UNICOS",
    "JANELA_DO_ENVIO",
    "RESERVA_DA_EMISSAO",
    "RESERVA_DO_EVENTO",
    "Duvida",
    "RetornoSemProva",
    "agora",
    "concluindo",
    "conteudo_do_pedido",
    "desligar_pedidos",
    "detalhe_do_evento",
    "enviado_desde",
    "exigir_sem_reserva_vigente",
    "foto_do_desfecho",
    "guardar",
    "ligar_pedido",
    "limite_da_ausencia",
    "pode_estar_registrado",
    "recusa_em_duvida",
    "registrar_pedido",
    "reservar",
    "retomar_e_reler",
    "sem_os_de_outra_origem",
    "transmitir",
]
