"""Distribuição DF-e do MDF-e: consulta por NSU, controle sem lacuna nem duplicata e espera persistida.

O escopo de um NSU é **tenant + documento (`mdfe`) + CNPJ interessado + ambiente** (`app.db.models.distribuicao_dfe`).
As regras, cada uma com a fonte:

1. **Sem duplicata** — o NSU é único no escopo (constraint no banco) e o lote é gravado pulando o que já existe:
   pedir o mesmo intervalo de novo, que é o normal depois de uma falha, não duplica nem falha.
2. **Sem lacuna** — o lote inteiro (documentos + controle) vai numa transação só. Se algo falha no meio, nada fica:
   o `ultimo_nsu` não anda e o próximo `distNSU` pede o mesmo lote de novo (retomada). O `ultimo_nsu` gravado é o
   `ultNSU` que o autorizador devolveu, nunca "o maior que chegou" — e só anda para frente: um `ultNSU` menor que
   o pedido não o faz voltar (regra 1 da distribuição comum, `app.recebidos.distribuicao`).
3. **Lacuna detectada vira pendência** — o Ambiente Nacional "gera NSU sem lacunas" (NT 2015.002 §3.6); um número
   entre o primeiro NSU entregue e o `ultNSU` devolvido que não veio no lote vai para `lacunas`, para ser pedido com
   `consNSU`. `138` fecha a lacuna com o documento; `137` a fecha sem documento ("o interessado deve
   desconsiderá-lo", §3.6). A contagem começa no **primeiro NSU entregue**, nunca no pedido: o AN entrega "a partir
   do primeiro disponível" quando o NSU pedido é anterior a ele (§3.4 e §3.5), e na primeira consulta só os últimos
   6 meses (AP07). O intervalo antes do primeiro entregue é NSU que expirou ou não existe — marcá-lo como lacuna
   deixaria uma pendência que nunca fecha. É a mesma regra 3 da distribuição comum do `/v2`.
4. **`137` no `distNSU` é "sem documentos"** — "não existe documentos fiscais para o CNPJ/CPF informado" (§3.5): não
   abre lacuna, grava a espera da regra 6, e um `ultNSU` menor que o pedido (o retorno do 137 pode vir zerado) não é
   recusa nem faz o controle voltar.
5. **Lote inconsistente é recusado inteiro** — NSU fora de `(pedido, ultNSU]`, fora de ordem ou repetido, `maxNSU`
   menor que `ultNSU`, ou mais lacunas do que cabe num lote (50, §3.5): nada é gravado.
6. **Espera persistida** — "A empresa deverá aguardar um tempo mínimo de uma hora para efetuar uma nova solicitação
   de distribuição caso receba a indicação que não existem mais documentos [...] Se o NSU informado (ultNSU) for
   igual ao maior NSU do Ambiente Nacional (maxNSU)" (§3.5): o `137` ou `ultNSU == maxNSU` grava
   `proxima_consulta_em` = agora + 1 h, motivo `sem_documentos`, que barra o próximo `distNSU` (o `consNSU` de
   lacuna continua livre — a regra é da distribuição). `678` (consumo indevido, §3.11) barra os dois modos; a NT não
   fixa prazo para ele, e o motor usa o mesmo piso de uma hora da §3.5 (escolha operacional, declarada).
7. **Rejeição não mexe no NSU** — outro `cStat` só fica em `ultimo_cstat`.
8. **Mesma visão do `/v2`** — o documento novo que valida no XSD oficial (`app.recebidos.leitura_mdfe`) também
   entra na visão por chave de `GET /v2/recebidos?modelo=mdfe`, com o aviso `recebido.novo`
   (`app.recebidos.distribuicao.projetar`). O controle de NSU é o mesmo dos dois caminhos: o que o `/v1` buscou o
   `/v2` não busca de novo, e vice-versa. O que não valida continua gravado aqui como sempre foi (o `/v1` não
   recusa documento por XSD), mas fica fora da visão.

Uma trava por escopo (`pg_advisory_xact_lock`) serializa consultas simultâneas do mesmo interessado: duas ao mesmo
tempo consumiriam a mesma janela e disputariam a mesma linha.

**Por que o `/v1` não chama `app.recebidos.distribuicao.sincronizar`.** As regras de NSU (1, 3, 4 e 6) são as
mesmas, mas a resposta HTTP do `/v1` depende de duas diferenças que a troca apagaria: o `/v1` grava o documento que
não valida no XSD (o `/v2` o recusa e o devolve como lacuna, o que muda `documentos_gravados` e `lacunas`), e não
confere o `retDistDFeInt` no XSD (o `/v2` recusa o lote inteiro). Por isso a regra é aplicada aqui, no lugar.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.db.models.distribuicao_dfe import (
    NSU_ZERO,
    DistribuicaoDfeControle,
    DistribuicaoDfeDocumento,
)
from app.mdfe import dfe
from app.nfe.transporte import ClienteSefaz
from app.recebidos import leitura_mdfe
from app.recebidos.conteudo import DocumentoRecebidoInvalido
from app.recebidos.distribuicao import (
    Conteudo,
    acertar_declaracao,
    anotar_espera_propria,
    comprova,
    declarado_em_aberto,
    gravados_entre_as,
    projetar,
)
from app.recebidos.intervalos import sem_nsu
from app.recebidos.repositorio import Escopo
from app.recebidos.uso_do_an import (
    CONSUMO_INDEVIDO,
    SEM_DOCUMENTOS,
    EmEspera,
    Interessado,
    Vez,
    vez_no_an,
)

DOCUMENTO = "mdfe"
#: NT 2015.002 §3.5: espera mínima depois de "não existem mais documentos" (ultNSU == maxNSU).
ESPERA_SEM_DOCUMENTOS = timedelta(hours=1)
#: §3.11 não fixa prazo para o 678; o motor repete o piso da §3.5 (operacional, não regra fiscal).
ESPERA_CONSUMO_INDEVIDO = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class ResumoDistribuicao:
    cstat: str
    motivo: str | None
    ultimo_nsu: str
    max_nsu: str
    gravados: int
    repetidos: int
    lacunas: tuple[str, ...]
    proxima_consulta_em: datetime | None
    motivo_espera: str | None

    @property
    def deve_continuar(self) -> bool:
        """Ainda há NSU a buscar e nada manda esperar: quem chama pode pedir o lote seguinte."""
        return self.proxima_consulta_em is None and int(self.ultimo_nsu) < int(self.max_nsu)


async def ler_controle(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, cnpj: str, ambiente: str
) -> DistribuicaoDfeControle | None:
    """Controle do escopo, se já houve consulta.

    Relido do banco: uma recusa pode ter anotado o controle enquanto a consulta estava na rede.
    """
    return await sessao.scalar(
        select(DistribuicaoDfeControle)
        .where(
            DistribuicaoDfeControle.tenant_id == tenant_id,
            DistribuicaoDfeControle.documento == DOCUMENTO,
            DistribuicaoDfeControle.cnpj == cnpj,
            DistribuicaoDfeControle.ambiente == ambiente,
        )
        .execution_options(populate_existing=True)
    )


async def _controle_ou_novo(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, cnpj: str, ambiente: str
) -> DistribuicaoDfeControle:
    """Controle do escopo, gravado no zero na primeira consulta (sem passo de onboarding)."""
    atual = await ler_controle(sessao, tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente)
    if atual is not None:
        return atual
    novo = DistribuicaoDfeControle(
        tenant_id=tenant_id,
        documento=DOCUMENTO,
        cnpj=cnpj,
        ambiente=ambiente,
        ultimo_nsu=NSU_ZERO,
        max_nsu=NSU_ZERO,
        lacunas=[],
    )
    sessao.add(novo)
    await sessao.flush()
    return novo


def _conferir_lote(
    resultado: dfe.ResultadoDistMDFe, *, pedido: int, por_nsu: str | None
) -> tuple[str, ...]:
    """Regra 4: lote coerente com o pedido, ou nada. Devolve as lacunas que o lote abriu (regra 3)."""
    numeros = [int(documento.nsu) for documento in resultado.documentos]
    if numeros != sorted(set(numeros)):
        raise dfe.ErroDistribuicao("lote com NSU repetido ou fora da ordem crescente (NT §3.5)")
    if por_nsu is not None:
        if numeros not in ([], [int(por_nsu)]):
            raise dfe.ErroDistribuicao(f"consNSU {por_nsu} devolveu outro NSU: {numeros}")
        return ()
    ultimo = int(resultado.ultimo_nsu)
    if int(resultado.max_nsu) < ultimo:
        raise dfe.ErroDistribuicao(
            f"ultNSU {resultado.ultimo_nsu} / maxNSU {resultado.max_nsu} incoerentes com o pedido {pedido}"
        )
    if any(numero <= pedido or numero > ultimo for numero in numeros):
        raise dfe.ErroDistribuicao(f"lote com NSU fora de ({pedido}, {ultimo}]")
    # Regra 3: a contagem começa no primeiro NSU entregue (nunca antes do pedido). Sem documento, o 137 é "sem
    # documentos" e não abre lacuna (regra 4); um `ultimo` menor que o pedido dá intervalo vazio.
    if numeros:
        inicio = max(pedido, numeros[0] - 1)
    elif resultado.cstat == dfe.CSTAT_SEM_DOCUMENTO:
        inicio = ultimo
    else:
        inicio = pedido
    # Conta antes de enumerar: todo NSU entregue está em (inicio, ultimo], então as lacunas são o tamanho do
    # intervalo menos os entregues. Um ultNSU absurdo (15 dígitos) é recusado aqui, sem montar a lista.
    quantas = (ultimo - inicio) - len(numeros)
    if quantas > dfe.LOTE_MAXIMO:
        raise dfe.ErroDistribuicao(
            f"lote declara {quantas} NSUs sem documento, mais do que cabe num lote ({dfe.LOTE_MAXIMO})"
        )
    presentes = set(numeros)
    faltando = [numero for numero in range(inicio + 1, ultimo + 1) if numero not in presentes]
    return tuple(dfe.nsu_15(str(numero)) for numero in faltando)


async def _gravar_documentos(
    sessao: AsyncSession,
    resultado: dfe.ResultadoDistMDFe,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
) -> tuple[int, int]:
    """Põe na sessão os documentos novos do lote; o `flush` único é o de `consultar`, junto do controle."""
    existentes = set(
        (
            await sessao.execute(
                select(DistribuicaoDfeDocumento.nsu).where(
                    DistribuicaoDfeDocumento.tenant_id == tenant_id,
                    DistribuicaoDfeDocumento.documento == DOCUMENTO,
                    DistribuicaoDfeDocumento.cnpj == cnpj,
                    DistribuicaoDfeDocumento.ambiente == ambiente,
                    DistribuicaoDfeDocumento.nsu.in_(
                        [documento.nsu for documento in resultado.documentos] or [NSU_ZERO]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    gravados = 0
    validos: list[tuple[str, Conteudo, str]] = []
    for documento in resultado.documentos:
        if documento.nsu in existentes:
            continue
        xml = documento.xml.decode("utf-8", errors="replace")
        sessao.add(
            DistribuicaoDfeDocumento(
                tenant_id=tenant_id,
                documento=DOCUMENTO,
                cnpj=cnpj,
                ambiente=ambiente,
                nsu=documento.nsu,
                schema=documento.schema or "desconhecido",
                chave=dfe.chave_do_xml(documento.xml),
                xml=xml,
            )
        )
        gravados += 1
        try:
            validos.append((documento.nsu, leitura_mdfe.ler(documento.xml), xml))
        except DocumentoRecebidoInvalido:
            continue
    escopo = Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente, modelo=DOCUMENTO)
    await projetar(sessao, escopo, validos)
    return gravados, len(resultado.documentos) - gravados


async def consultar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
    url: str,
    cliente: ClienteSefaz,
    agora: datetime,
    nsu: str | None = None,
    relogio: Callable[[], datetime] | None = None,
    abrir: Callable[[], Awaitable[object]] | None = None,
) -> ResumoDistribuicao:
    """Um pedido (`distNSU` a partir do controle, ou `consNSU` de `nsu`) e a gravação do que voltou.

    Só faz `flush`: quem chama comita. Exceção no meio deixa a transação para o rollback — é a retomada da regra 2.
    Com o lote recusado, a transação já sai desfeita e a perda da prova, confirmada.

    `relogio` é lido depois da resposta: é dela que contam as esperas (sem ele, `agora`).
    """
    try:
        async with vez_no_an(
            sessao,
            Interessado(DOCUMENTO, cnpj, ambiente),
            agora=agora,
            distribuicao=nsu is None,
            abrir=abrir,
        ) as vez:
            return await _na_vez(
                sessao,
                vez,
                tenant_id=tenant_id,
                cnpj=cnpj,
                ambiente=ambiente,
                url=url,
                cliente=cliente,
                agora=agora,
                nsu=nsu,
                relogio=relogio or (lambda: agora),
            )
    except dfe.ErroDistribuicao as exc:
        # Como no `/v2`: resposta do AN que não se aplica desmente a prova (desfaz a transação e grava só isso).
        escopo = Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente, modelo=DOCUMENTO)
        await anotar_espera_propria(sessao, escopo, exc.espera_ate)
        raise


async def _na_vez(
    sessao: AsyncSession,
    vez: Vez,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
    url: str,
    cliente: ClienteSefaz,
    agora: datetime,
    nsu: str | None,
    relogio: Callable[[], datetime],
) -> ResumoDistribuicao:
    await travar(sessao, tenant_id, f"dfe:{DOCUMENTO}:{cnpj}:{ambiente}")
    # A linha do tenant só é criada depois da resposta: a espera do 137, confirmada antes da conferência do lote, não
    # pode levar junto um controle de um pedido que pode ser recusado.
    estado = await ler_controle(sessao, tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente)
    espera = None if estado is None else estado.proxima_consulta_em
    # A espera de "sem documentos" é da distribuição (§3.5): o `consNSU` de lacuna continua livre.
    if (
        estado is not None
        and espera is not None
        and agora < espera
        and (nsu is None or estado.motivo_espera == CONSUMO_INDEVIDO)
    ):
        raise EmEspera(espera, estado.motivo_espera or SEM_DOCUMENTOS)

    por_nsu = dfe.nsu_15(nsu) if nsu is not None else None
    if por_nsu is None:
        ja_recebido = NSU_ZERO if estado is None else estado.ultimo_nsu
        pedido = int(ja_recebido)
        xml = dfe.montar_dist_nsu(cnpj=cnpj, ult_nsu=ja_recebido, ambiente=ambiente)
    else:
        pedido = int(por_nsu)
        xml = dfe.montar_cons_nsu(cnpj=cnpj, nsu=por_nsu, ambiente=ambiente)
    resposta = await dfe.consultar(cliente, url=url, xml_pedido=xml)
    resultado = dfe.interpretar_retorno(resposta.elemento)
    consumo_indevido = resultado.cstat == dfe.CSTAT_CONSUMO_INDEVIDO
    # A espera do 656 e a do 137 são gravadas antes de qualquer conferência do lote: um lote recusado não as apaga.
    instante = relogio()
    espera_ate = await vez.respondida(
        instante=instante,
        bloqueio=ESPERA_CONSUMO_INDEVIDO if consumo_indevido else None,
        sem_documentos=ESPERA_SEM_DOCUMENTOS
        if por_nsu is None and resultado.cstat == dfe.CSTAT_SEM_DOCUMENTO
        else None,
    )
    # A resposta confirmou a transação e soltou a trava do tenant: ela é retomada antes de aplicar o que voltou.
    await travar(sessao, tenant_id, f"dfe:{DOCUMENTO}:{cnpj}:{ambiente}")
    estado = await _controle_ou_novo(sessao, tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente)
    if por_nsu is None and estado.ultimo_nsu != ja_recebido:
        # O dono declarou outro NSU enquanto o pedido estava na rede: a resposta é do pedido antigo.
        if espera_ate is not None:
            # A espera que ela criou é deste tenant: sem anotá-la, a próxima recusa pareceria alheia.
            estado.proxima_consulta_em = espera_ate
            estado.motivo_espera = CONSUMO_INDEVIDO if consumo_indevido else SEM_DOCUMENTOS
        await vez.distribuiu(instante)
        await sessao.flush()
        return ResumoDistribuicao(
            cstat=resultado.cstat,
            motivo="resposta descartada: o NSU inicial foi declarado de novo durante a consulta",
            ultimo_nsu=estado.ultimo_nsu,
            max_nsu=estado.max_nsu,
            gravados=0,
            repetidos=0,
            lacunas=tuple(estado.lacunas),
            proxima_consulta_em=estado.proxima_consulta_em,
            motivo_espera=estado.motivo_espera,
        )
    estado.ultimo_cstat = resultado.cstat

    declarado = declarado_em_aberto(estado) if por_nsu is None else None
    gravados = repetidos = 0
    if consumo_indevido:
        estado.proxima_consulta_em = espera_ate
        estado.motivo_espera = CONSUMO_INDEVIDO
    elif resultado.cstat in (dfe.CSTAT_COM_DOCUMENTO, dfe.CSTAT_SEM_DOCUMENTO):
        try:
            novas = _conferir_lote(resultado, pedido=pedido, por_nsu=por_nsu)
        except dfe.ErroDistribuicao as exc:
            exc.espera_ate = espera_ate
            raise
        gravados, repetidos = await _gravar_documentos(
            sessao, resultado, tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente
        )
        lacunas = set(estado.lacunas) | set(novas)
        # Como no `/v2`: o que chegou agora ou já estava gravado não é lacuna.
        lacunas -= {documento.nsu for documento in resultado.documentos}
        if lacunas:
            escopo = Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente, modelo=DOCUMENTO)
            lacunas -= await gravados_entre_as(sessao, escopo, lacunas)
        # Como no `/v2`: o que chegou sai dos intervalos pulados, e o 137 do `consNSU` fecha o NSU pedido.
        for documento in resultado.documentos:
            estado.intervalos_pulados = sem_nsu(estado.intervalos_pulados, documento.nsu)
        if por_nsu is not None:
            lacunas.discard(por_nsu)
            if resultado.cstat == dfe.CSTAT_SEM_DOCUMENTO:
                estado.intervalos_pulados = sem_nsu(estado.intervalos_pulados, por_nsu)
        else:
            # Os dois têm 15 dígitos (`nsu_15`): comparar o texto é comparar o número. O controle só anda para frente.
            estado.ultimo_nsu = max(estado.ultimo_nsu, resultado.ultimo_nsu)
            estado.max_nsu = max(resultado.max_nsu, estado.ultimo_nsu)
            estado.consultado_em = instante if comprova(estado, resultado.max_nsu) else None
            estado.barrado_desde = estado.barrado_motivo = None
            if espera_ate is None and estado.ultimo_nsu >= estado.max_nsu:
                espera_ate = await vez.fila_esgotada(
                    instante=instante, espera=ESPERA_SEM_DOCUMENTOS
                )
            if espera_ate is not None:
                estado.proxima_consulta_em = espera_ate
                estado.motivo_espera = SEM_DOCUMENTOS
            else:
                estado.proxima_consulta_em = None
                estado.motivo_espera = None
        estado.lacunas = sorted(lacunas)
    if por_nsu is None:
        await acertar_declaracao(
            sessao,
            Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente, modelo=DOCUMENTO),
            estado,
            resultado,
            pedido_declarado=declarado,
            chegou_da_fila=gravados + repetidos > 0,
            instante=instante,
        )
        estado.an_respondeu_em = instante
        await vez.distribuiu(instante)
    # Um `flush` só para o lote inteiro (documentos + controle): ou entra tudo, ou nada (regra 2).
    await sessao.flush()
    return ResumoDistribuicao(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        ultimo_nsu=estado.ultimo_nsu,
        max_nsu=estado.max_nsu,
        gravados=gravados,
        repetidos=repetidos,
        lacunas=tuple(estado.lacunas),
        proxima_consulta_em=estado.proxima_consulta_em,
        motivo_espera=estado.motivo_espera,
    )


async def controles_do_tenant(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, ambiente: str | None = None
) -> list[DistribuicaoDfeControle]:
    consulta = select(DistribuicaoDfeControle).where(
        DistribuicaoDfeControle.tenant_id == tenant_id,
        DistribuicaoDfeControle.documento == DOCUMENTO,
    )
    if ambiente is not None:
        consulta = consulta.where(DistribuicaoDfeControle.ambiente == ambiente)
    resultado = await sessao.execute(
        consulta.order_by(DistribuicaoDfeControle.cnpj, DistribuicaoDfeControle.ambiente)
    )
    return list(resultado.scalars().all())


async def documentos_do_tenant(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    ambiente: str | None = None,
    cnpj: str | None = None,
    limite: int = 50,
) -> list[DistribuicaoDfeDocumento]:
    """Documentos recebidos, do NSU mais recente para o mais antigo."""
    consulta = select(DistribuicaoDfeDocumento).where(
        DistribuicaoDfeDocumento.tenant_id == tenant_id,
        DistribuicaoDfeDocumento.documento == DOCUMENTO,
    )
    if ambiente is not None:
        consulta = consulta.where(DistribuicaoDfeDocumento.ambiente == ambiente)
    if cnpj is not None:
        consulta = consulta.where(DistribuicaoDfeDocumento.cnpj == cnpj)
    resultado = await sessao.execute(
        consulta.order_by(DistribuicaoDfeDocumento.nsu.desc()).limit(limite)
    )
    return list(resultado.scalars().all())


__all__ = [
    "CONSUMO_INDEVIDO",
    "ESPERA_CONSUMO_INDEVIDO",
    "ESPERA_SEM_DOCUMENTOS",
    "SEM_DOCUMENTOS",
    "EmEspera",
    "ResumoDistribuicao",
    "consultar",
    "controles_do_tenant",
    "documentos_do_tenant",
    "ler_controle",
]
