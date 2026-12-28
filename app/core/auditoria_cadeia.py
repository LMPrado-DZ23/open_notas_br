"""Encadeamento da trilha de auditoria por HMAC: elo, verificação e eliminação de dado pessoal (ADR 0041).

**Partição.** Uma cadeia por tenant (`cadeia_id` = `tenant_id`); evento sem tenant vai para a cadeia da plataforma
(UUID nulo). A trava é da cabeça da cadeia (`auditoria_cadeias`), então tenants diferentes não esperam um pelo
outro.

**Forma canônica (versão 1).** Cada campo vira `tamanho:bytes` em UTF-8, nulo vira `~`; não há separador que um valor
possa imitar. O instante entra em microssegundos desde a época (independe de fuso e de `DateStyle`); UUID em texto
minúsculo com hífen. Nada depende da ordem física das linhas, de `ctid` nem da sessão: o mesmo evento dá o mesmo
hash depois de dump e restore.

**Chave.** HMAC-SHA256 com chave derivada da chave-mestra (HKDF, rótulo próprio). Está fora do banco: quem só tem o
banco consegue apagar, mas não consegue recalcular a cadeia para esconder o que apagou. `chave_id` identifica a
chave sem revelá-la.

**Dado pessoal.** `ator`, `recurso_id` e `detalhe` não entram no HMAC: entra o compromisso
`SHA-256(sal || forma canônica deles)`, com sal aleatório por evento. Eliminar = anular os campos **e o sal**; o elo
continua conferindo (o compromisso guardado não muda) e, sem o sal, o compromisso não serve para testar palpite.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol, cast

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import (
    and_,
    false,
    func,
    literal,
    not_,
    null,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import retencao
from app.core.config import Settings, get_settings
from app.db.empresa_travada import segurar_empresa
from app.db.models.auditoria import AuditoriaCadeia, AuditoriaEvento, AuditoriaMarco

VERSAO = 1
#: Cadeia dos eventos sem tenant (plataforma, worker).
CADEIA_PLATAFORMA = uuid.UUID(int=0)
#: `hash_anterior` do primeiro elo de toda cadeia. O mesmo valor que o trigger usa ao criar a cabeça.
GENESE = "0" * 64
_EPOCA = datetime(1970, 1, 1, tzinfo=UTC)
_ROTULO_CHAVE = b"open_notas_br:auditoria:cadeia:v1"
#: Chave própria do resumo de texto do chamador: a da cadeia só assina elos.
_ROTULO_RESUMO = b"open_notas_br:auditoria:resumo:v1"


def chave_hmac(conf: Settings | None = None) -> bytes:
    """Chave do HMAC, derivada da chave-mestra: nunca é a chave-mestra, nunca está no banco."""
    return _derivada(_ROTULO_CHAVE, conf)


def _derivada(rotulo: bytes, conf: Settings | None = None) -> bytes:
    return _derivar((conf or get_settings()).master_key(), rotulo)


def _derivar(mestra: bytes, rotulo: bytes = _ROTULO_CHAVE) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=rotulo).derive(mestra)


def resumo_do_chamador(tenant_id: uuid.UUID, texto: str) -> str:
    """Resumo de tamanho fixo (67 caracteres) de um texto livre do chamador, para a trilha nunca guardar o texto.

    HMAC com chave derivada da chave-mestra, e não SHA-256: o texto pode ser um CPF, e os cerca de um bilhão de CPFs
    válidos se testam em segundos contra um hash sem segredo. O sal do evento (`compromisso`) não serve: fica na
    mesma linha e muda a cada evento, e aqui duas chamadas com o mesmo texto têm de se correlacionar. O tenant entra
    na mensagem: o mesmo texto em dois tenants dá resumos sem relação.
    """
    mensagem_ = tenant_id.bytes + texto.encode("utf-8", "surrogatepass")
    return "h1:" + hmac.new(_derivada(_ROTULO_RESUMO), mensagem_, hashlib.sha256).hexdigest()


def id_da_chave(chave: bytes) -> str:
    return hashlib.sha256(b"auditoria:id:" + chave).hexdigest()[:16]


def _campo(valor: str | None) -> bytes:
    if valor is None:
        return b"~"
    bruto = valor.encode("utf-8")
    return str(len(bruto)).encode("ascii") + b":" + bruto


def _texto(valor: Any) -> str:
    if isinstance(valor, str):
        return valor
    return json.dumps(valor, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _uuid(valor: uuid.UUID | None) -> str | None:
    return None if valor is None else str(valor)


def microssegundos(instante: datetime) -> int:
    return (instante - _EPOCA) // timedelta(microseconds=1)


def canonico_pessoal(
    ator: str | None, recurso_id: str | None, detalhe: dict[str, Any] | None
) -> bytes:
    partes = [_campo(ator), _campo(recurso_id)]
    if detalhe is None:
        partes.append(b"~")
    else:
        itens = sorted(detalhe.items())
        partes.append(_campo(str(len(itens))))
        partes.extend(_campo(chave) + _campo(_texto(valor)) for chave, valor in itens)
    return b"".join(partes)


def compromisso(
    sal: bytes, ator: str | None, recurso_id: str | None, detalhe: dict[str, Any] | None
) -> str:
    return hashlib.sha256(sal + canonico_pessoal(ator, recurso_id, detalhe)).hexdigest()


def mensagem(evento: _Elo | AuditoriaEvento) -> bytes:
    """Forma canônica do que o HMAC cobre. Mudou o formato, muda `VERSAO`."""
    return b"".join(
        _campo(valor)
        for valor in (
            f"auditoria-v{evento.versao_hash}",
            _uuid(evento.cadeia_id),
            None if evento.seq is None else str(evento.seq),
            evento.hash_anterior,
            _uuid(evento.id),
            _uuid(evento.tenant_id),
            _uuid(evento.consumidor_id),
            evento.acao,
            evento.recurso_tipo,
            evento.resultado,
            str(microssegundos(evento.criado_em)),
            evento.compromisso_pessoal,
        )
    )


def assinar(evento: _Elo | AuditoriaEvento, chave: bytes) -> str:
    return hmac.new(chave, mensagem(evento), hashlib.sha256).hexdigest()


async def encadear(
    sessao: AsyncSession, evento: AuditoriaEvento, *, conf: Settings | None = None
) -> None:
    """Preenche o elo de `evento` (ainda não gravado) com a cabeça da cadeia travada.

    A trava fica até o fim da transação de quem chamou: dois eventos do mesmo tenant entram em fila, e o rollback
    devolve a cabeça junto. A trilha é a **última** trava que uma operação pega (depois do documento fiscal e do
    registro v2), para não inverter a ordem de outra transação. A empresa vem antes da cabeça: o evento a referencia.
    """
    if evento.tenant_id is not None:
        await segurar_empresa(sessao, evento.tenant_id)
    chave = chave_hmac(conf)
    cadeia_id = evento.tenant_id or CADEIA_PLATAFORMA
    await sessao.execute(
        insert(AuditoriaCadeia)
        .values(cadeia_id=cadeia_id, ultimo_seq=0, ultimo_hash=GENESE)
        .on_conflict_do_nothing(index_elements=[AuditoriaCadeia.cadeia_id])
    )
    cabeca = (
        await sessao.execute(
            select(AuditoriaCadeia.ultimo_seq, AuditoriaCadeia.ultimo_hash)
            .where(AuditoriaCadeia.cadeia_id == cadeia_id)
            .with_for_update()
        )
    ).one()
    sal = os.urandom(16)
    # `id` e `criado_em` entram no HMAC: saem daqui, não do `default` do ORM nem do relógio do banco no INSERT.
    evento.id = evento.id or uuid.uuid4()
    evento.criado_em = evento.criado_em or datetime.now(UTC)
    evento.cadeia_id = cadeia_id
    evento.seq = cabeca.ultimo_seq + 1
    evento.hash_anterior = cabeca.ultimo_hash
    evento.versao_hash = VERSAO
    evento.chave_id = id_da_chave(chave)
    evento.sal = sal
    evento.compromisso_pessoal = compromisso(sal, evento.ator, evento.recurso_id, evento.detalhe)
    evento.hash = assinar(evento, chave)


async def segura_cabeca(sessao: AsyncSession) -> bool:
    """A transação aberta de `sessao` já travou a cabeça de alguma cadeia (`encadear`)?

    A trava de linha não aparece em `pg_locks`, mas a da tabela, que o `FOR UPDATE` pega junto e só sai no fim da
    transação, aparece; leitura simples pega só `AccessShareLock`.
    """
    if not sessao.in_transaction():
        return False
    return bool(
        await sessao.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = pg_backend_pid() "
                "AND relation = 'auditoria_cadeias'::regclass AND mode <> 'AccessShareLock')"
            )
        )
    )


# ---------------------------------------------------------------------------
# Verificação
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Quebra:
    seq: int
    evento_id: str | None
    motivo: str


@dataclass
class RelatorioCadeia:
    cadeia_id: str
    eventos: int = 0
    eliminados: int = 0
    ultimo_seq: int = 0
    ultimo_hash: str = GENESE
    primeira_quebra: Quebra | None = None

    @property
    def integra(self) -> bool:
        return self.primeira_quebra is None


@dataclass
class Relatorio:
    cadeias: list[RelatorioCadeia] = field(default_factory=list)
    legado_encontrado: int = 0
    legado_esperado: int = 0
    #: Linhas que não são legado e que nenhuma cadeia conferiu (sem `cadeia_id` ou sem `seq`). A paginação por cadeia
    #: e `seq` não as enxerga; sem esta contagem, tirar um evento da sequência o escondia da verificação.
    fora_da_cadeia: int = 0
    primeiro_fora_da_cadeia: str | None = None

    @property
    def legado_confere(self) -> bool:
        return self.legado_encontrado == self.legado_esperado

    @property
    def integra(self) -> bool:
        return (
            self.legado_confere
            and self.fora_da_cadeia == 0
            and all(c.integra for c in self.cadeias)
        )

    def para_dict(self) -> dict[str, Any]:
        return {
            "integra": self.integra,
            "legado": {
                "encontrado": self.legado_encontrado,
                "esperado": self.legado_esperado,
                "confere": self.legado_confere,
            },
            "fora_da_cadeia": {
                "total": self.fora_da_cadeia,
                "primeiro_evento_id": self.primeiro_fora_da_cadeia,
            },
            "cadeias": [
                {
                    "cadeia_id": c.cadeia_id,
                    "integra": c.integra,
                    "eventos": c.eventos,
                    "eliminados": c.eliminados,
                    "ultimo_seq": c.ultimo_seq,
                    "ultimo_hash": c.ultimo_hash,
                    "primeira_quebra": None
                    if c.primeira_quebra is None
                    else {
                        "seq": c.primeira_quebra.seq,
                        "evento_id": c.primeira_quebra.evento_id,
                        "motivo": c.primeira_quebra.motivo,
                    },
                }
                for c in self.cadeias
            ],
        }


class _Elo(Protocol):
    """Colunas de um evento lidas para a verificação (linha de `select`, não instância ORM)."""

    id: uuid.UUID
    tenant_id: uuid.UUID | None
    consumidor_id: uuid.UUID | None
    acao: str
    recurso_tipo: str
    recurso_id: str | None
    ator: str | None
    resultado: str | None
    detalhe: dict[str, Any] | None
    criado_em: datetime
    cadeia_id: uuid.UUID | None
    seq: int | None
    hash_anterior: str | None
    hash: str | None
    versao_hash: int | None
    chave_id: str | None
    sal: bytes | None
    compromisso_pessoal: str | None
    pessoais_eliminados_em: datetime | None


_COLUNAS_DO_ELO = (
    AuditoriaEvento.id,
    AuditoriaEvento.tenant_id,
    AuditoriaEvento.consumidor_id,
    AuditoriaEvento.acao,
    AuditoriaEvento.recurso_tipo,
    AuditoriaEvento.recurso_id,
    AuditoriaEvento.ator,
    AuditoriaEvento.resultado,
    AuditoriaEvento.detalhe,
    AuditoriaEvento.criado_em,
    AuditoriaEvento.cadeia_id,
    AuditoriaEvento.seq,
    AuditoriaEvento.hash_anterior,
    AuditoriaEvento.hash,
    AuditoriaEvento.versao_hash,
    AuditoriaEvento.chave_id,
    AuditoriaEvento.sal,
    AuditoriaEvento.compromisso_pessoal,
    AuditoriaEvento.pessoais_eliminados_em,
)


def _defeito(evento: _Elo, esperado_seq: int, anterior: str, chave: bytes | None) -> str | None:
    """Primeiro defeito do elo, ou `None`. A ordem dos testes decide o motivo relatado. Sem `chave`, quem assinou não é
    nenhuma das chaves informadas."""
    if (evento.seq or 0) < 1:
        # A cadeia começa em 1: zero ou negativo só entra por SQL direto, com os triggers desligados.
        return "seq_invalido"
    if evento.seq != esperado_seq:
        return "seq_duplicado" if (evento.seq or 0) < esperado_seq else "elo_ausente"
    if evento.hash_anterior != anterior:
        return "encadeamento_quebrado"
    if evento.versao_hash != VERSAO:
        return "versao_desconhecida"
    if chave is None:
        return "chave_diferente"
    if evento.pessoais_eliminados_em is None:
        if evento.sal is None:
            return "sal_ausente"
        if compromisso(evento.sal, evento.ator, evento.recurso_id, evento.detalhe) != (
            evento.compromisso_pessoal
        ):
            return "conteudo_alterado"
    elif any(v is not None for v in (evento.sal, evento.ator, evento.recurso_id, evento.detalhe)):
        return "eliminacao_inconsistente"
    if not hmac.compare_digest(assinar(evento, chave), evento.hash or ""):
        return "hash_invalido"
    return None


class _Conferente:
    """Confere uma cadeia elo a elo, sem guardar os eventos: memória constante em cadeia longa."""

    def __init__(self, cadeia_id: uuid.UUID, chaves: Sequence[bytes]) -> None:
        self.relatorio = RelatorioCadeia(cadeia_id=str(cadeia_id))
        #: Da mais antiga à atual. Anda só para a frente: depois do primeiro elo de uma chave, a anterior não vale mais.
        self.chaves = {id_da_chave(chave): chave for chave in chaves}
        self.ordem = {chave_id: posicao for posicao, chave_id in enumerate(self.chaves)}
        self.posicao = 0
        self.esperado = 1

    def _motivo(self, evento: _Elo) -> str | None:
        chave_id = evento.chave_id or ""
        motivo = _defeito(
            evento, self.esperado, self.relatorio.ultimo_hash, self.chaves.get(chave_id)
        )
        if motivo is not None:
            return motivo
        if self.ordem[chave_id] < self.posicao:
            # O elo confere com a chave dele, mas ela já tinha sido substituída: ou as anteriores foram informadas fora
            # de ordem, ou alguém com a chave velha assinou depois da rotação. Reprova nos dois casos.
            return "chave_fora_da_ordem"
        self.posicao = self.ordem[chave_id]
        return None

    def passo(self, evento: _Elo) -> None:
        relatorio = self.relatorio
        relatorio.eventos += 1
        relatorio.eliminados += evento.pessoais_eliminados_em is not None
        if relatorio.primeira_quebra is None:
            motivo = self._motivo(evento)
            if motivo is not None:
                relatorio.primeira_quebra = Quebra(self.esperado, str(evento.id), motivo)
        relatorio.ultimo_seq, relatorio.ultimo_hash = evento.seq or 0, evento.hash or ""
        self.esperado = relatorio.ultimo_seq + 1

    def fechar(self, cabeca: tuple[int, str] | None) -> RelatorioCadeia:
        relatorio = self.relatorio
        if relatorio.primeira_quebra is None and cabeca != (
            relatorio.ultimo_seq,
            relatorio.ultimo_hash,
        ):
            # A cabeça não bate com o último elo que existe: a cauda foi apagada, ou a cabeça adulterada.
            relatorio.primeira_quebra = Quebra(relatorio.ultimo_seq + 1, None, "cauda_divergente")
        return relatorio


async def verificar(
    sessao: AsyncSession,
    *,
    cadeia_id: uuid.UUID | None = None,
    conf: Settings | None = None,
    lote: int = 1000,
) -> Relatorio:
    """Recalcula cada cadeia (ou só `cadeia_id`) e aponta o primeiro elo quebrado de cada uma.

    Lê em lotes pelo índice `(cadeia_id, seq)`, só colunas (nada entra no mapa de identidade da sessão).

    A leitura é de uma **foto só** do banco (`REPEATABLE READ`, em conexão própria): cabeça e elos vêm do mesmo instante.
    Sem isso, um evento confirmado no meio da conferência apareceria como cauda divergente numa trilha íntegra. Quem
    grava não espera: a foto não trava nada.

    A rotação da chave-mestra não reassina o passado: o elo escrito antes dela só confere com a chave anterior em
    `MASTER_ENCRYPTION_KEYS_ANTERIORES`; sem ela, sai como `chave_diferente`.
    """
    conf = conf or get_settings()
    chaves = [_derivar(mestra) for mestra in conf.master_keys_anteriores()] + [chave_hmac(conf)]
    async with AsyncSession(bind=sessao.bind, expire_on_commit=False) as foto:
        await foto.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        return await _verificar(foto, cadeia_id=cadeia_id, chaves=chaves, lote=lote)


async def _ler_cabecas(
    sessao: AsyncSession, cadeia_id: uuid.UUID | None
) -> dict[uuid.UUID, tuple[int, str]]:
    consulta = select(
        AuditoriaCadeia.cadeia_id, AuditoriaCadeia.ultimo_seq, AuditoriaCadeia.ultimo_hash
    )
    if cadeia_id is not None:
        consulta = consulta.where(AuditoriaCadeia.cadeia_id == cadeia_id)
    return {c: (seq, h) for c, seq, h in (await sessao.execute(consulta)).all()}


async def _verificar(
    sessao: AsyncSession, *, cadeia_id: uuid.UUID | None, chaves: Sequence[bytes], lote: int
) -> Relatorio:
    consulta_cadeias = select(AuditoriaEvento.cadeia_id).where(
        AuditoriaEvento.cadeia_id.is_not(None)
    )
    if cadeia_id is not None:
        consulta_cadeias = consulta_cadeias.where(AuditoriaEvento.cadeia_id == cadeia_id)
    cabecas = await _ler_cabecas(sessao, cadeia_id)
    # A consulta já exclui `cadeia_id` nulo (linha legada); o `cast` só registra isso para o verificador de tipos.
    com_eventos = set(
        cast(list[uuid.UUID], (await sessao.execute(consulta_cadeias.distinct())).scalars().all())
    )

    relatorio = Relatorio()
    for cadeia in sorted(com_eventos | set(cabecas), key=str):
        conferente = _Conferente(cadeia, chaves)
        # Sem piso na primeira página e com o `id` na chave da página: `seq` zero, negativo ou repetido na virada da
        # página só existe em banco adulterado, e tem de passar pela conferência.
        consulta = (
            select(*_COLUNAS_DO_ELO)
            .where(AuditoriaEvento.cadeia_id == cadeia, AuditoriaEvento.seq.is_not(None))
            .order_by(AuditoriaEvento.seq, AuditoriaEvento.id)
            .limit(lote)
        )
        seguinte = consulta
        while True:
            pagina = (await sessao.execute(seguinte)).all()
            for linha in pagina:
                conferente.passo(cast(_Elo, linha))
            if len(pagina) < lote:
                break
            seguinte = consulta.where(
                tuple_(AuditoriaEvento.seq, AuditoriaEvento.id)
                > tuple_(literal(pagina[-1].seq), literal(pagina[-1].id))
            )
        relatorio.cadeias.append(conferente.fechar(cabecas.get(cadeia)))

    marco = (
        await sessao.execute(select(AuditoriaMarco.legado_total, AuditoriaMarco.criado_em))
    ).one_or_none()
    relatorio.legado_esperado = marco.legado_total if marco else 0
    # Legado = linha sem nenhum campo do elo, gravada até o marco. Sem marco, nenhuma linha é legado.
    legado = and_(
        AuditoriaEvento.hash.is_(None),
        AuditoriaEvento.seq.is_(None),
        AuditoriaEvento.cadeia_id.is_(None),
        AuditoriaEvento.hash_anterior.is_(None),
        AuditoriaEvento.criado_em <= marco.criado_em if marco else false(),
    )
    relatorio.legado_encontrado = (
        await sessao.execute(select(func.count()).where(legado))
    ).scalar_one()
    # Só a linha com `cadeia_id` e `seq` passa pela conferência de uma cadeia (acima); a que não é legado e não tem os
    # dois não foi conferida por ninguém e reprova. Hash ausente com os dois quebra a própria cadeia.
    fora = and_(
        or_(AuditoriaEvento.cadeia_id.is_(None), AuditoriaEvento.seq.is_(None)), not_(legado)
    )
    relatorio.fora_da_cadeia = (await sessao.execute(select(func.count()).where(fora))).scalar_one()
    primeiro = (
        await sessao.execute(
            select(AuditoriaEvento.id)
            .where(fora)
            .order_by(AuditoriaEvento.criado_em, AuditoriaEvento.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    relatorio.primeiro_fora_da_cadeia = None if primeiro is None else str(primeiro)
    return relatorio


# ---------------------------------------------------------------------------
# Eliminação de dado pessoal (LGPD), sem quebrar a cadeia
# ---------------------------------------------------------------------------


class EliminacaoRecusada(Exception):
    """O evento ainda está no prazo de guarda, ou não existe."""


async def eliminar_dados_pessoais(
    sessao: AsyncSession, evento_id: uuid.UUID, *, hoje: date | None = None
) -> None:
    """Anula `ator`, `recurso_id`, `detalhe` e o sal do evento. Não faz commit.

    Só fora do prazo de guarda (`app/core/retencao.py`): o evento da trilha prova operação sobre documento fiscal e
    segue o prazo do documento. O banco aceita esta alteração e nenhuma outra (trigger da 0064).
    """
    evento = await sessao.get(AuditoriaEvento, evento_id)
    if evento is None:
        raise EliminacaoRecusada(f"evento de auditoria {evento_id} não encontrado")
    emitido_em = evento.criado_em.astimezone(UTC).date()
    if not retencao.pode_eliminar(emitido_em, hoje=hoje):
        raise EliminacaoRecusada(retencao.motivo_da_recusa(emitido_em))
    await sessao.execute(text("SELECT set_config('auditoria.eliminacao', 'autorizada', true)"))
    # Instrução direta, não atributo do ORM: o ORM gravaria `detalhe` como o JSON `null`, e o banco só aceita a
    # eliminação com SQL NULL.
    await sessao.execute(
        update(AuditoriaEvento)
        .where(AuditoriaEvento.id == evento_id)
        .values(
            ator=None,
            recurso_id=None,
            detalhe=null(),
            sal=None,
            pessoais_eliminados_em=datetime.now(UTC),
        )
    )
    sessao.expire(evento)
    await sessao.execute(text("SELECT set_config('auditoria.eliminacao', '', true)"))


__all__ = [
    "CADEIA_PLATAFORMA",
    "GENESE",
    "EliminacaoRecusada",
    "Quebra",
    "Relatorio",
    "RelatorioCadeia",
    "chave_hmac",
    "eliminar_dados_pessoais",
    "encadear",
    "segura_cabeca",
    "verificar",
]
