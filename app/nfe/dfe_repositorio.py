"""Persistência do DF-e: guardar documento recebido sem duplicar, e controlar o NSU.

Duas regras do aceite de F19 dependem deste módulo:

1. **sem duplicata sob reprocessamento** — pedir o mesmo intervalo de NSU duas vezes é comportamento normal do
   autorizador, e o `UNIQUE (tenant_id, nsu)` faz o banco recusar a segunda cópia. A inserção é idempotente:
   reprocessar não duplica nem falha;
2. **sem lacuna** — `ultNSU` gravado é o que o autorizador devolveu, não "o maior NSU que chegou". É com ele que
   a próxima consulta continua, e é a diferença entre ele e o `maxNSU` que revela o que faltou;
3. **lote inconsistente é recusado inteiro** — se o lote deixaria mais NSUs faltando entre o NSU pedido e o
   `ultNSU` do que um lote do leiaute comporta (50, NT 2014.002 §3.5), nada é gravado: nem documento, nem
   controle. A conta é feita antes de qualquer lista e antes de qualquer escrita.

O módulo não fala com a rede: recebe `ResultadoDistDFe` já interpretado. Isso o torna testável sem autorizador e
mantém a fronteira de responsabilidade clara.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.db.models.invoice import DfeControle, DfeDocumento
from app.nfe.dfe import (
    MAX_DOCUMENTOS_POR_LOTE,
    LoteDFeSemNSU,
    ResultadoDistDFe,
    lacunas,
    lacunas_do_lote,
    tamanho_lacuna,
)
from notasbr.chave import forma_chave

NSU_INICIAL = "000000000000000"


@dataclass(frozen=True, slots=True)
class ResumoPersistencia:
    """O que entrou, o que já existia e o que ficou devendo."""

    novos: int
    repetidos: int
    ultimo_nsu: str
    max_nsu: str
    #: No máximo `MAX_DOCUMENTOS_POR_LOTE`, do menor NSU. O total pela conta está em `lacunas_total`.
    lacunas: tuple[str, ...]
    lacunas_total: int = 0

    @property
    def ha_lacuna(self) -> bool:
        return bool(self.lacunas)

    @property
    def lacunas_truncadas(self) -> bool:
        """A lista mostra menos NSUs do que faltam: quem chama não pode tratar a lista como completa."""
        return self.lacunas_total > len(self.lacunas)


def _normalizar(nsu: str) -> str:
    """NSU sempre com 15 dígitos, como o leiaute exige; vazio/ inválido vira o inicial."""
    if not (nsu.isascii() and nsu.isdigit()):
        return NSU_INICIAL
    return nsu.zfill(15)


async def controle_do_tenant(
    db: AsyncSession, tenant_id: uuid.UUID, *, persistir: bool = True
) -> DfeControle:
    """Controle do tenant, no inicial se ainda não existir (sem exigir passo de onboarding).

    `persistir=False` devolve o objeto em memória sem gravar. É o que a **leitura** usa: `GET` que grava é efeito
    colateral escondido — e num pedido que não comita, o registro nem existiria depois.
    """
    controle = await db.scalar(select(DfeControle).where(DfeControle.tenant_id == tenant_id))
    if controle is not None:
        return controle
    controle = DfeControle(tenant_id=tenant_id, ultimo_nsu=NSU_INICIAL, max_nsu=NSU_INICIAL)
    if persistir:
        db.add(controle)
        await db.flush()
    return controle


async def travar_controle(db: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Trava o controle do tenant até o commit e o relê.

    Chamar **depois** da rede: a linha é uma só para os dois ambientes, e outra consulta pode tê-la gravado desde a
    leitura que esta fez antes de sair.
    """
    await travar(db, tenant_id, "dfe:consulta")
    await db.scalar(
        select(DfeControle)
        .where(DfeControle.tenant_id == tenant_id)
        .execution_options(populate_existing=True)
    )


def chave_do_xml(xml: bytes) -> str | None:
    """Extrai a chave de acesso do XML recebido, quando ele traz uma.

    `resEvento` traz `chNFe`, `resNFe`/`procNFe` trazem `chNFe` ou `chave`; quando não há, o documento é
    guardado sem chave em vez de inventar uma.
    """
    from lxml import etree

    from app.core import xml_seguro

    try:
        raiz = xml_seguro.ler_xml_externo(xml)
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd):
        return None
    for candidato in raiz.iter():
        nome = etree.QName(candidato).localname
        if nome in {"chNFe", "chCTe", "chave"} and candidato.text:
            valor = candidato.text.strip()
            if forma_chave(valor):
                return valor
    return None


async def guardar(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    resultado: ResultadoDistDFe,
    nsu_pedido: str | None = None,
    pontual: bool = False,
) -> ResumoPersistencia:
    """Grava os documentos do lote e atualiza o controle — idempotente por NSU.

    `nsu_pedido` é o `ultNSU` enviado no `distNSU`; sem ele, vale o controle gravado. `pontual` é a consulta por NSU ou
    chave: grava os documentos e **não anda o cursor**. O lote
    que deixaria mais NSUs faltando do que o leiaute permite levanta `LoteDFeInconsistente` **antes** de
    qualquer escrita: quem chama desfaz a transação e nada fica gravado.
    """
    # Duas consultas simultâneas do mesmo intervalo não veem a linha uma da outra (READ COMMITTED) e
    # colidem na unicidade ao inserir o mesmo NSU. Serializa por tenant, como a emissão faz com a
    # Idempotency-Key; a trava é liberada no commit/rollback de quem chamou.
    await travar(db, tenant_id, "dfe:consulta")
    recebidos = tuple(documento.nsu for documento in resultado.documentos)

    # O `/v1` não valida o XSD: `NSU` do ilegível que não é número vale como `docZip` sem `NSU`.
    ruins_sem_numero = any(
        not (nsu.isascii() and nsu.isdigit() and len(nsu) <= 15) for nsu in resultado.ilegiveis
    )
    if not pontual and (ruins_sem_numero or not all(recebidos)):
        raise LoteDFeSemNSU()

    # Conferência do lote primeiro, com o controle só lido: a recusa não pode deixar nem a linha de controle
    # nova para trás.
    atual = await controle_do_tenant(db, tenant_id, persistir=False)
    # Só o `distNSU` segue a sequência (NT 2014.002 §3.11.4.1): o `ultNSU` de uma consulta por NSU ou chave é o que
    # foi pesquisado (campo B08), e tratá-lo como cursor pularia tudo o que há no meio.
    faltando_no_lote = (
        ()
        if pontual
        else lacunas_do_lote(
            recebidos=recebidos,
            nsu_pedido=atual.ultimo_nsu if nsu_pedido is None else _normalizar(nsu_pedido),
            ultimo_nsu=_normalizar(resultado.ultimo_nsu),
            ilegiveis=resultado.ilegiveis,
        )
    )

    controle = await controle_do_tenant(db, tenant_id)

    existentes = set(
        (
            await db.execute(
                select(DfeDocumento.nsu).where(
                    DfeDocumento.tenant_id == tenant_id,
                    DfeDocumento.nsu.in_([_normalizar(nsu) for nsu in recebidos] or [NSU_INICIAL]),
                )
            )
        )
        .scalars()
        .all()
    )

    # Repetição de intervalo já gravado: um NSU descartado nesta resposta (docZip ilegível) pode estar no banco
    # de uma resposta anterior. Lacuna é o que falta *na base deste tenant* (NT 2014.002 §3.6), então o que já
    # está gravado sai da lista. Consulta limitada: `faltando_no_lote` tem no máximo um lote.
    if faltando_no_lote:
        ja_gravados = set(
            (
                await db.execute(
                    select(DfeDocumento.nsu).where(
                        DfeDocumento.tenant_id == tenant_id,
                        DfeDocumento.nsu.in_([_normalizar(nsu) for nsu in faltando_no_lote]),
                    )
                )
            )
            .scalars()
            .all()
        )
        faltando_no_lote = tuple(
            nsu for nsu in faltando_no_lote if _normalizar(nsu) not in ja_gravados
        )

    novos = 0
    repetidos = 0
    for documento in resultado.documentos:
        nsu = _normalizar(documento.nsu)
        if nsu in existentes:
            repetidos += 1
            continue
        db.add(
            DfeDocumento(
                tenant_id=tenant_id,
                nsu=nsu,
                schema=documento.schema or "desconhecido",
                chave=chave_do_xml(documento.xml),
                xml=documento.xml.decode("utf-8", errors="replace"),
            )
        )
        novos += 1

    # O controle segue o que o autorizador disse; nunca "avança" para um NSU que não veio.
    if not pontual and int(_normalizar(resultado.ultimo_nsu)) >= int(controle.ultimo_nsu):
        controle.ultimo_nsu = _normalizar(resultado.ultimo_nsu)
    if int(_normalizar(resultado.max_nsu)) >= int(controle.max_nsu):
        controle.max_nsu = _normalizar(resultado.max_nsu)

    # Pendentes entre o `ultNSU` e o `maxNSU`: a lista tem o teto de um lote, nunca o tamanho do intervalo.
    pendentes = lacunas(
        recebidos=recebidos,
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
    )
    # Os dois intervalos são disjuntos — `(NSU pedido, ultNSU]` e `(ultNSU, maxNSU]` —, então o total é a soma.
    # A lista sai com o teto de um lote; o total diz quando ela foi truncada.
    total = len(faltando_no_lote) + tamanho_lacuna(
        recebidos=recebidos, ultimo_nsu=controle.ultimo_nsu, max_nsu=controle.max_nsu
    )
    faltando = tuple(sorted(set(faltando_no_lote) | set(pendentes), key=int))[
        :MAX_DOCUMENTOS_POR_LOTE
    ]
    await db.flush()
    return ResumoPersistencia(
        novos=novos,
        repetidos=repetidos,
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
        lacunas=faltando,
        lacunas_total=total,
    )


async def registrar_tentativa(db: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Grava só o instante de uma consulta cujo lote foi recusado — nenhum NSU, nenhum documento.

    É o que arma o intervalo mínimo entre consultas: sem isto, repetir o pedido logo depois de um lote
    inconsistente iria ao autorizador de novo, receberia o mesmo lote e se aproximaria do consumo indevido (656).
    """
    controle = await controle_do_tenant(db, tenant_id)
    controle.updated_at = datetime.now(UTC)
    await db.flush()


async def documentos_do_tenant(
    db: AsyncSession, tenant_id: uuid.UUID, *, limite: int = 50
) -> list[DfeDocumento]:
    """Documentos recebidos, do NSU mais recente para o mais antigo."""
    resultado = await db.execute(
        select(DfeDocumento)
        .where(DfeDocumento.tenant_id == tenant_id)
        .order_by(DfeDocumento.nsu.desc())
        .limit(limite)
    )
    return list(resultado.scalars().all())


__all__ = [
    "NSU_INICIAL",
    "ResumoPersistencia",
    "chave_do_xml",
    "controle_do_tenant",
    "documentos_do_tenant",
    "guardar",
    "registrar_tentativa",
]
