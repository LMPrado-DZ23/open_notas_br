"""Rotação da chave-mestra: reabre e re-sela todo material cifrado.

**Por que existe.** Trocar `MASTER_ENCRYPTION_KEY` sem re-selar torna ilegível tudo que está selado. Este módulo re-sela
com a chave nova, sem tocar nos dados em claro. O que ele percorre é o inventário único (`app/segredos_selados.py`), com
o contexto (AAD) da mesma função que o serviço usa ao selar.

**Garantias que o código impõe:**

- **uma transação**: metade migrado é pior que nada migrado. Uma linha que não abre aborta tudo, sem gravar nada, e o erro
  diz tabela, coluna e id, nunca o conteúdo;
- **escrita travada**: as tabelas do inventário ficam travadas contra escrita até o fim. Segredo gravado antes é lido;
  gravado durante, espera;
- **pode rodar de novo**: envelope que já abre com a chave nova fica como está. É o que alcança o que um serviço ainda com
  a chave antiga gravou **depois** da rotação, e o que a versão de antes de 2026-12-19 deixou para trás;
- **verifica depois**: reabre cada envelope com a chave nova antes do commit;
- `updated_at` não muda: o CSRT em uso é o último gravado pelo tenant, não o último re-selado;
- não imprime conteúdo nem chave — só contagens.

Uso, com a API e o worker **parados** (chaves por variável de ambiente; nunca por argumento de linha de comando):

    MASTER_ENCRYPTION_KEY=<antiga> \
    MASTER_ENCRYPTION_KEY_NOVA=<nova> \
    python -m scripts.rotacionar_chave_mestra

Depois: `MASTER_ENCRYPTION_KEY` do serviço = nova, `MASTER_ENCRYPTION_KEYS_ANTERIORES` = antiga (trilha de auditoria),
reinicie e confira, só lendo:

    MASTER_ENCRYPTION_KEY=<nova> python -m scripts.rotacionar_chave_mestra --conferir

Sobra selada por uma chave ainda mais velha entra por `MASTER_ENCRYPTION_KEYS_ANTERIORES` na execução da rotação.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.config import decodificar_chave_mestra as decodificar_chave
from app.core.crypto import Cofre, ErroDeCriptografia
from app.segredos_selados import INVENTARIO, Selado
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

#: Espera pelas escritas em andamento antes de desistir (nada foi gravado até ali).
ESPERA_DA_TRAVA = "30s"


class EnvelopeIlegivel(ErroDeCriptografia):
    """Envelope que nenhuma das chaves informadas abre. Diz onde está, nunca o conteúdo."""

    def __init__(self, selado: Selado, coluna: str, linha: Any) -> None:
        super().__init__(
            f"{selado.tabela}.{coluna} id={linha.id}: não abre com as chaves informadas"
        )


@dataclass(frozen=True, slots=True)
class Resultado:
    por_tabela: dict[str, int]
    #: Envelopes que já abriam com a chave nova (a rotação já tinha passado por eles).
    ja_na_nova: int = 0

    @property
    def total(self) -> int:
        return sum(self.por_tabela.values())


async def _travar_escrita(sessao: AsyncSession) -> None:
    """`EXCLUSIVE` deixa ler e barra também o `SELECT ... FOR UPDATE`: quem travou a linha para gravar depois termina
    antes, em vez de ficar em impasse com a re-selagem da mesma linha."""
    tabelas = ", ".join(selado.tabela for selado in INVENTARIO)
    await sessao.execute(text(f"SET LOCAL lock_timeout = '{ESPERA_DA_TRAVA}'"))
    await sessao.execute(text(f"LOCK TABLE {tabelas} IN EXCLUSIVE MODE"))


async def _envelopes(sessao: AsyncSession) -> AsyncIterator[tuple[Selado, Any, dict[str, bytes]]]:
    """Cada linha com as colunas seladas preenchidas, como estão no banco agora. Vazio (`b""`) é segredo apagado."""
    for selado in INVENTARIO:
        consulta = select(selado.modelo).execution_options(populate_existing=True)
        for linha in (await sessao.scalars(consulta)).all():
            cheias = {c: getattr(linha, c) for c in selado.colunas if getattr(linha, c)}
            if cheias:
                yield selado, linha, cheias


def _abrir(
    selado: Selado, coluna: str, linha: Any, envelope: bytes, cofres: Sequence[Cofre]
) -> bytes:
    for cofre in cofres:
        try:
            return selado.abrir(cofre, envelope, linha)
        except ErroDeCriptografia:
            continue
    raise EnvelopeIlegivel(selado, coluna, linha)


async def rotacionar(
    sessao: AsyncSession, *, antiga: bytes, nova: bytes, anteriores: Sequence[bytes] = ()
) -> Resultado:
    """Re-sela com `nova` todo envelope do inventário que `antiga` (ou uma das `anteriores`) abre.

    Não faz commit: quem chama decide.
    """
    if antiga == nova:
        raise ValueError("a chave nova é igual à antiga; nada a fazer")
    novo = Cofre(nova)
    velhos = [Cofre(chave) for chave in (antiga, *anteriores) if chave != nova]
    await _travar_escrita(sessao)
    resultado = {selado.tabela: 0 for selado in INVENTARIO}
    ja_na_nova = 0
    async for selado, linha, cheias in _envelopes(sessao):
        contexto = selado.aad(linha)
        valores: dict[str, Any] = {}
        for coluna, envelope in cheias.items():
            try:
                novo.abrir(envelope, aad=contexto)
            except ErroDeCriptografia:
                claro = _abrir(selado, coluna, linha, envelope, [*velhos, novo])
                valores[coluna] = novo.selar(claro, aad=contexto)
            else:
                ja_na_nova += 1
        if valores:
            modelo = selado.modelo
            await sessao.execute(
                update(modelo)
                .where(modelo.id == linha.id)
                .values(**valores, updated_at=modelo.updated_at)
            )
            resultado[selado.tabela] += len(valores)
    return Resultado(por_tabela=resultado, ja_na_nova=ja_na_nova)


async def verificar(sessao: AsyncSession, *, nova: bytes) -> int:
    """Reabre com a chave nova todo envelope do inventário, lido do banco. Devolve quantos abriram."""
    ilegiveis = await conferir(sessao, chave=nova)
    if ilegiveis.erros:
        raise ilegiveis.erros[0]
    return ilegiveis.abertos


@dataclass(frozen=True, slots=True)
class Conferencia:
    abertos: int
    erros: tuple[EnvelopeIlegivel, ...]


async def conferir(sessao: AsyncSession, *, chave: bytes) -> Conferencia:
    """Só lê: o que a chave abre, e cada envelope que ela não abre (tabela, coluna e id)."""
    cofre = Cofre(chave)
    abertos = 0
    erros: list[EnvelopeIlegivel] = []
    async for selado, linha, cheias in _envelopes(sessao):
        for coluna, envelope in cheias.items():
            try:
                _abrir(selado, coluna, linha, envelope, [cofre])
            except EnvelopeIlegivel as exc:
                erros.append(exc)
            else:
                abertos += 1
    return Conferencia(abertos, tuple(erros))


def _do_ambiente(nome: str) -> bytes:
    return decodificar_chave(os.environ.get(nome, ""), nome=nome)


async def executar() -> int:
    """Fluxo de linha de comando: lê as chaves do ambiente e aplica em uma transação."""
    from app.db.session import obter_sessionmaker

    try:
        antiga = _do_ambiente("MASTER_ENCRYPTION_KEY")
        nova = _do_ambiente("MASTER_ENCRYPTION_KEY_NOVA")
        anteriores = Settings().master_keys_anteriores()
    except ValueError as exc:
        print(f"recusando rodar: {exc}", file=sys.stderr)
        return 2

    print("[..] re-selagem da chave-mestra")
    async with obter_sessionmaker()() as sessao:
        try:
            resultado = await rotacionar(sessao, antiga=antiga, nova=nova, anteriores=anteriores)
            abertos = await verificar(sessao, nova=nova)
        except (ErroDeCriptografia, ValueError) as exc:
            await sessao.rollback()
            print(f"falhou: {exc}. Nada foi gravado.", file=sys.stderr)
            return 1
        except DBAPIError as exc:
            await sessao.rollback()
            print(
                f"falhou no banco ({type(exc.orig).__name__}): há escrita em andamento? Pare a API e o worker e rode "
                "de novo. Nada foi gravado.",
                file=sys.stderr,
            )
            return 1
        await sessao.commit()

    for tabela, quantidade in resultado.por_tabela.items():
        print(f"  {tabela}: {quantidade} campo(s) re-selado(s)")
    print(
        f"[OK] {resultado.total} campo(s) re-selado(s), {resultado.ja_na_nova} já na chave nova; "
        f"{abertos} reaberto(s) com a chave nova"
    )
    print(
        "Agora: MASTER_ENCRYPTION_KEY = nova, MASTER_ENCRYPTION_KEYS_ANTERIORES com a antiga no fim da lista, reinicie "
        "API e worker e rode de novo com --conferir."
    )
    return 0


async def executar_conferencia() -> int:
    """`--conferir`: lista o que a chave atual não abre. Sai 1 se houver algum."""
    from app.db.session import obter_sessionmaker

    try:
        chave = _do_ambiente("MASTER_ENCRYPTION_KEY")
    except ValueError as exc:
        print(f"recusando rodar: {exc}", file=sys.stderr)
        return 2
    async with obter_sessionmaker()() as sessao:
        resultado = await conferir(sessao, chave=chave)
    for erro in resultado.erros:
        print(f"ilegível: {erro}", file=sys.stderr)
    print(f"{resultado.abertos} envelope(s) abrem com a chave atual; {len(resultado.erros)} não")
    return 1 if resultado.erros else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--conferir", action="store_true", help="só lê: lista o que a chave atual não abre"
    )
    argumentos = parser.parse_args(argv)
    return asyncio.run(executar_conferencia() if argumentos.conferir else executar())


if __name__ == "__main__":
    raise SystemExit(main())
