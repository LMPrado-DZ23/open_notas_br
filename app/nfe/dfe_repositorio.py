"""Persistência do DF-e: guardar documento recebido sem duplicar, e controlar o NSU.

Duas regras do aceite de F19 dependem deste módulo:

1. **sem duplicata sob reprocessamento** — pedir o mesmo intervalo de NSU duas vezes é comportamento normal do
   autorizador, e o `UNIQUE (tenant_id, cnpj, ambiente, nsu)` faz o banco recusar a segunda cópia. A inserção é
   idempotente: reprocessar não duplica nem falha. Tudo aqui é **por interessado e ambiente**, que é o escopo do NSU;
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
    CSTAT_COM_DOCUMENTO,
    CSTAT_SEM_DOCUMENTO,
    MAX_DOCUMENTOS_POR_LOTE,
    LoteDFeComNSURepetido,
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


async def controle_do_par(
    db: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, ambiente: str, persistir: bool = True
) -> DfeControle:
    """Controle do interessado no ambiente, no inicial se ainda não existir (sem exigir passo de onboarding).

    `persistir=False` devolve o objeto em memória sem gravar. É o que a **leitura** usa: `GET` que grava é efeito
    colateral escondido — e num pedido que não comita, o registro nem existiria depois.
    """
    controle = await db.scalar(
        select(DfeControle).where(
            DfeControle.tenant_id == tenant_id,
            DfeControle.cnpj == cnpj,
            DfeControle.ambiente == ambiente,
        )
    )
    if controle is not None:
        return controle
    controle = _controle_zerado(tenant_id, cnpj, ambiente)
    if persistir:
        db.add(controle)
        await db.flush()
    return controle


def _controle_zerado(tenant_id: uuid.UUID, cnpj: str | None, ambiente: str | None) -> DfeControle:
    return DfeControle(
        tenant_id=tenant_id,
        cnpj=cnpj,
        ambiente=ambiente,
        ultimo_nsu=NSU_INICIAL,
        max_nsu=NSU_INICIAL,
    )


async def controle_para_leitura(
    db: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str | None, ambiente: str | None
) -> DfeControle:
    """O controle como o cliente o vê: o do interessado (e do ambiente, se pedido) consultado mais recentemente.

    Enquanto nenhum par tem cursor próprio (`nsu` em `cursores`, de um `distNSU` aceito), o cursor de antes da 0088
    continua à vista: um 429, um 656 ou uma consulta pontual não o zeram. Nada é gravado.
    """
    linhas = sorted(
        (await db.scalars(select(DfeControle).where(DfeControle.tenant_id == tenant_id))).all(),
        key=_recencia,
        reverse=True,
    )
    pares = [linha for linha in linhas if linha.cnpj is not None]
    antigo = next((linha for linha in linhas if linha.cnpj is None), None)
    do_pedido = next(
        (
            linha
            for linha in pares
            if (cnpj is None or linha.cnpj == cnpj)
            and (ambiente is None or linha.ambiente == ambiente)
        ),
        None,
    )
    if antigo is None or any(
        "nsu" in cursor for linha in pares for cursor in linha.cursores.values()
    ):
        return do_pedido or _controle_zerado(tenant_id, cnpj, ambiente)
    if do_pedido is None:
        return antigo
    return DfeControle(
        tenant_id=tenant_id,
        cnpj=do_pedido.cnpj,
        ambiente=do_pedido.ambiente,
        ultimo_nsu=max(antigo.ultimo_nsu, do_pedido.ultimo_nsu),
        max_nsu=max(antigo.max_nsu, do_pedido.max_nsu),
        cursores=do_pedido.cursores,
        intervalos_pulados=[*antigo.intervalos_pulados, *do_pedido.intervalos_pulados],
        barrado_desde=do_pedido.barrado_desde or antigo.barrado_desde,
        barrado_motivo=do_pedido.barrado_motivo or antigo.barrado_motivo,
    )


def _recencia(linha: DfeControle) -> tuple[datetime, str, str, str]:
    """Ordem das consultas. A 0088 copia o mesmo `updated_at` para os pares: aí decide o `em` do cursor."""
    em = max((cursor.get("em", "") for cursor in linha.cursores.values()), default="")
    return (linha.updated_at, em, linha.ambiente or "", linha.cnpj or "")


async def travar_controle(
    db: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, ambiente: str
) -> None:
    """Trava os controles do tenant até o commit e relê o do par.

    Chamar **depois** da rede: outra consulta do par pode tê-lo gravado desde a leitura que esta fez antes de sair.
    """
    await travar(db, tenant_id, "dfe:consulta")
    await db.scalar(
        select(DfeControle)
        .where(
            DfeControle.tenant_id == tenant_id,
            DfeControle.cnpj == cnpj,
            DfeControle.ambiente == ambiente,
        )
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
    cnpj: str,
    ambiente: str,
    resultado: ResultadoDistDFe,
    nsu_pedido: str | None = None,
    pontual: bool = False,
    por_chave: bool = False,
) -> ResumoPersistencia:
    """Grava os documentos do lote e atualiza o controle do par — idempotente por NSU do interessado no ambiente.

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

    # O `/v1` não valida o XSD: `NSU` que não é número vale como `docZip` sem `NSU`. Na consulta por chave o `NSU` é
    # facultativo (NT 2014.002 v1.40 §3.7, p. 10; `use="optional"` no `retDistDFeInt_v1.01.xsd`): só o presente e não
    # numérico recusa. O legível é conferido em qualquer consulta; o ilegível só conta na fila.
    conferir = recebidos if pontual else (*recebidos, *resultado.ilegiveis)
    if por_chave:
        conferir = tuple(nsu for nsu in conferir if nsu)
    if (por_chave and resultado.nsu_vazio) or not all(
        nsu.isascii() and nsu.isdigit() and len(nsu) <= 15 for nsu in conferir
    ):
        raise LoteDFeSemNSU()
    por_nsu: dict[str, bytes] = {}
    for documento in resultado.documentos:
        nsu = _normalizar(documento.nsu)
        if nsu != NSU_INICIAL and por_nsu.setdefault(nsu, documento.xml) != documento.xml:
            raise LoteDFeComNSURepetido(nsu)

    # Conferência do lote primeiro, com o controle só lido: a recusa não pode deixar nem a linha de controle
    # nova para trás.
    atual = await controle_do_par(db, tenant_id, cnpj=cnpj, ambiente=ambiente, persistir=False)
    # Só o `distNSU` segue a sequência (NT 2014.002 §3.11.4.1): o `ultNSU` de uma consulta por NSU ou chave é o que
    # foi pesquisado (campo B08), e tratá-lo como cursor pularia tudo o que há no meio.
    faltando_no_lote = (
        ()
        if pontual
        else lacunas_do_lote(
            # O `NSU` zero não é posição na fila: não marca onde o lote começa.
            recebidos=tuple(nsu for nsu in recebidos if _normalizar(nsu) != NSU_INICIAL),
            nsu_pedido=atual.ultimo_nsu if nsu_pedido is None else _normalizar(nsu_pedido),
            ultimo_nsu=_normalizar(resultado.ultimo_nsu),
            ilegiveis=resultado.ilegiveis,
        )
    )

    controle = await controle_do_par(db, tenant_id, cnpj=cnpj, ambiente=ambiente)
    do_par = (
        DfeDocumento.tenant_id == tenant_id,
        DfeDocumento.cnpj == cnpj,
        DfeDocumento.ambiente == ambiente,
    )

    # A identidade do documento do par é o `NSU`; sem ele, o conteúdo.
    numeros = [_normalizar(nsu) for nsu in recebidos if _normalizar(nsu) != NSU_INICIAL]
    ocupados: dict[str, str] = {
        nsu: xml
        for nsu, xml in (
            await db.execute(
                select(DfeDocumento.nsu, DfeDocumento.xml).where(
                    *do_par, DfeDocumento.nsu.in_(numeros)
                )
            )
        ).all()
    }
    conteudos = [
        documento.xml.decode("utf-8", errors="replace") for documento in resultado.documentos
    ]
    sem_numero = set(
        await db.scalars(
            select(DfeDocumento.xml).where(
                *do_par, DfeDocumento.nsu == NSU_INICIAL, DfeDocumento.xml.in_(conteudos)
            )
        )
    )

    # Repetição de intervalo já gravado: um NSU descartado nesta resposta (docZip ilegível) pode estar no banco
    # de uma resposta anterior. Lacuna é o que falta *na base deste interessado* (NT 2014.002 §3.6), então o que já
    # está gravado **para ele** sai da lista (documento de identidade desconhecida não prova). Consulta limitada: `faltando_no_lote` tem no máximo um lote.
    if faltando_no_lote:
        ja_gravados = set(
            (
                await db.execute(
                    select(DfeDocumento.nsu).where(
                        *do_par,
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

    # Reentrega de documento gravado antes da 0088 (sem identidade): com o mesmo XML no mesmo NSU, a linha passa a ser
    # deste par, em vez de entrar outra igual. XML diferente é outro documento, e é gravado.
    herdados = {
        (linha.nsu, linha.xml): linha
        for linha in (
            await db.scalars(
                select(DfeDocumento).where(
                    DfeDocumento.tenant_id == tenant_id,
                    DfeDocumento.cnpj.is_(None),
                    DfeDocumento.nsu.in_([_normalizar(nsu) for nsu in recebidos] or [NSU_INICIAL]),
                )
            )
        ).all()
    }

    novos = 0
    repetidos = 0
    for documento in resultado.documentos:
        nsu = _normalizar(documento.nsu)
        xml = documento.xml.decode("utf-8", errors="replace")
        # Número já ocupado por outro conteúdo (um deles foi deduzido no `consNSU`, ou o AN repetiu o NSU): o
        # documento entra sem número. Contá-lo como repetido o perderia sem aviso.
        if ocupados.get(nsu, xml) != xml:
            nsu = NSU_INICIAL
        ja_esta = xml in sem_numero if nsu == NSU_INICIAL else nsu in ocupados
        if ja_esta:
            repetidos += 1
            continue
        # O mesmo documento outra vez no lote conta como repetido.
        if nsu == NSU_INICIAL:
            sem_numero.add(xml)
        else:
            ocupados[nsu] = xml
        if (herdado := herdados.pop((nsu, xml), None)) is not None:
            herdado.cnpj, herdado.ambiente = cnpj, ambiente
            repetidos += 1
            continue
        db.add(
            DfeDocumento(
                tenant_id=tenant_id,
                cnpj=cnpj,
                ambiente=ambiente,
                nsu=nsu,
                schema=documento.schema or "desconhecido",
                chave=chave_do_xml(documento.xml),
                xml=xml,
            )
        )
        novos += 1

    # O controle segue o que o autorizador disse; nunca "avança" para um NSU que não veio.
    if not pontual and int(_normalizar(resultado.ultimo_nsu)) >= int(controle.ultimo_nsu):
        controle.ultimo_nsu = _normalizar(resultado.ultimo_nsu)
    # O máximo que a 0088 copiou para vários pares vale só até o AN informar o do próprio par.
    herdado_de_outros = (
        not pontual
        and resultado.cstat in (CSTAT_SEM_DOCUMENTO, CSTAT_COM_DOCUMENTO)
        and (controle.cursores or {}).get(f"{ambiente}:{cnpj}", {}).get("max_herdado")
    )
    if herdado_de_outros:
        controle.max_nsu = max(_normalizar(resultado.max_nsu), controle.ultimo_nsu)
    elif int(_normalizar(resultado.max_nsu)) >= int(controle.max_nsu):
        controle.max_nsu = _normalizar(resultado.max_nsu)

    # A consulta pontual não dá cursor ao par: o que se mostra pode ainda ser o de antes da 0088.
    if pontual:
        controle = await controle_para_leitura(db, tenant_id, cnpj=cnpj, ambiente=ambiente)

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


async def registrar_tentativa(
    db: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, ambiente: str
) -> None:
    """Grava só o instante de uma consulta cujo lote foi recusado — nenhum NSU, nenhum documento.

    É o que arma o intervalo mínimo entre consultas: sem isto, repetir o pedido logo depois de um lote
    inconsistente iria ao autorizador de novo, receberia o mesmo lote e se aproximaria do consumo indevido (656).
    """
    controle = await controle_do_par(db, tenant_id, cnpj=cnpj, ambiente=ambiente)
    controle.updated_at = datetime.now(UTC)
    await db.flush()


async def documentos_do_tenant(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limite: int | None = 50,
    par: tuple[str, str] | None = None,
    chave: str | None = None,
) -> list[DfeDocumento]:
    """Documentos recebidos, do NSU mais recente para o mais antigo; com `par` (CNPJ, ambiente), só os dele.

    Com `chave` e `limite=None`, todos os da chave: o documento sem `NSU` é o último na ordem e o teto o esconderia.
    """
    consulta = select(DfeDocumento).where(DfeDocumento.tenant_id == tenant_id)
    if par is not None:
        consulta = consulta.where(DfeDocumento.cnpj == par[0], DfeDocumento.ambiente == par[1])
    if chave is not None:
        consulta = consulta.where(DfeDocumento.chave == chave)
    resultado = await db.execute(
        consulta.order_by(DfeDocumento.nsu.desc(), DfeDocumento.created_at.desc()).limit(limite)
    )
    return list(resultado.scalars().all())


__all__ = [
    "NSU_INICIAL",
    "ResumoPersistencia",
    "chave_do_xml",
    "controle_do_par",
    "controle_para_leitura",
    "documentos_do_tenant",
    "guardar",
    "registrar_tentativa",
]
