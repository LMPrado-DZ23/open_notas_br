"""Um lote da distribuição DF-e com NSU contínuo e espera persistida, para qualquer documento com motor.

O escopo de um NSU é **tenant + documento + CNPJ interessado + ambiente**: o Ambiente Nacional "gera um número
sequencial único (NSU) para cada interessado" (NT NF-e 2014.002 v1.40 §3.4; NT MDF-e 2015.002 v1.03 §3.4; NT
CT-e 2015.002 v1.00a §2.4), e produção e homologação são bases diferentes. O controle mora em
`dfe_distribuicao_controle` (`documento` = `Motor.documento`). O que muda de um documento para outro — leiaute do pedido e do retorno, serviço SOAP, leitor
do conteúdo, código e prazo do consumo indevido — vem do `Motor` (`distribuicao_nfe.MOTOR`,
`distribuicao_mdfe.MOTOR`, `distribuicao_cte.MOTOR`). As regras, iguais nas três NTs (na do CT-e, §2.4 a §2.6 no
lugar de §3.4 a §3.6):

1. **NSU contínuo** — o `distNSU` sai sempre do `ultimo_nsu` gravado (NT NF-e §3.11.4.1 item 2; NT MDF-e §3.4
   a.1: "informar o último número sequencial único (ultNSU) que possui"), e o `ultimo_nsu` só anda para frente:
   um `ultNSU` menor que o pedido não o faz voltar.
2. **Sem duplicata** — o NSU é único no escopo (`dfe_distribuicao_documentos`) e a chave é única na visão por
   documento (`documentos_recebidos`); repetir o mesmo lote não grava nada de novo.
3. **Sem lacuna** — o AN "gera NSU sem lacunas" (§3.6 nas duas NTs): NSU que falta entre o pedido e o `ultNSU`,
   ou que chegou ilegível ou fora do XSD, vira pendência em `lacunas`, pedida com `consNSU`. O `consNSU` a fecha
   com o documento (138) ou sem ele (137: "o interessado deve desconsiderá-lo", §3.6). O AN entrega "a partir
   do primeiro disponível" quando o NSU pedido é anterior a ele (§3.4 a.1/§3.5), então a contagem começa no
   primeiro NSU entregue.
4. **Espera persistida** — "A empresa deverá aguardar um tempo mínimo de uma hora para efetuar uma nova
   solicitação de distribuição caso receba [a indicação de que não existem mais documentos] [...] Se o NSU
   informado (ultNSU) for igual ao maior NSU do Ambiente Nacional (maxNSU), então não existem mais documentos"
   (§3.5 nas duas NTs): o `distNSU` com 137 ("não existe documentos fiscais para o CNPJ/CPF informado") ou com
   `ultNSU == maxNSU` grava `proxima_consulta_em = agora + 1 h`, motivo `sem_documentos`, que barra o próximo
   `distNSU` sem tocar o transporte (o `consNSU` de lacuna continua livre: a regra é da distribuição). O consumo
   indevido (`Motor.cstat_consumo_indevido`) grava `Motor.espera_consumo_indevido`, motivo `consumo_indevido`,
   e barra os dois modos. Na NF-e, o `ultNSU` que o 656 de um `distNSU` devolve é o da retomada (§3.11.4.1, p. 15): o
   controle o adota e registra o intervalo pulado (`app.recebidos.intervalos`); nos outros documentos, não.
5. **Retomada** — documentos, visão por chave, avisos de webhook e controle vão numa transação: falha no meio do
   lote não deixa nada, o `ultimo_nsu` não anda e o mesmo pedido grava tudo uma vez só.
6. **Concorrência** — uma trava por escopo (`pg_advisory_xact_lock`) serializa duas sincronizações do mesmo
   interessado: a segunda lê o controle que a primeira gravou. A chave da trava é a mesma do `/v1` do MDF-e
   (`app.mdfe.dfe_servico`), então as duas rotas também se serializam.
7. **Rejeição não mexe no NSU** — outro `cStat` só fica em `ultimo_cstat`.
8. **Aviso único** — cada chave que ganha linha na visão por documento vira **um** `recebido.novo`
   (`app.webhooks.avisos.avisar_recebidos_novos`); atualização de linha, NSU repetido e reprocessamento não avisam.

Só faz `flush`: quem chama comita.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from lxml import etree
from sqlalchemy import ColumnElement, String, any_, func, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.erro_seguro import falha_do_xsd
from app.core.idempotencia import travar
from app.core.servicos_soap import ServicoSoap
from app.db.models.distribuicao_dfe import (
    NSU_ZERO,
    DistribuicaoDfeControle,
    DistribuicaoDfeDocumento,
)
from app.db.models.documento_recebido import DocumentoRecebido
from app.nfe.dfe import MAX_DOCUMENTOS_POR_LOTE, DocumentoDFe
from app.nfe.identidade import mascarar
from app.nfe.transporte import ClienteSefaz
from app.recebidos import repositorio
from app.recebidos.conteudo import (
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    schema,
)
from app.recebidos.intervalos import (
    NSU_NEGADO,
    ORIENTACAO,
    ilegivel,
    recortar,
    retomar_do_an,
    sem_nsu,
)
from app.recebidos.repositorio import Escopo
from app.recebidos.uso_do_an import (
    CONSUMO_INDEVIDO,
    ESPERAS_DO_AN,
    SEM_DOCUMENTOS,
    EmEspera,
    Interessado,
    Vez,
    vez_no_an,
)
from app.webhooks.avisos import (
    avisar_nsu_corrigido,
    avisar_nsu_negado,
    avisar_nsu_pulado,
    avisar_recebidos_novos,
)

CSTAT_SEM_DOCUMENTO = "137"
CSTAT_COM_DOCUMENTO = "138"
#: "NSU informado superior ao maior NSU do Ambiente Nacional" (NT 2014.002 §3.10.2, regra H06).
CSTAT_ACIMA_DO_MAIOR = "589"
#: §3.5 nas duas NTs: uma hora depois de "não existem mais documentos" (a folga é a de `uso_do_an`).
ESPERA_SEM_DOCUMENTOS = timedelta(hours=1)

Conteudo = NotaRecebida | EventoRecebido


#: A saída de quem teve o lote recusado. Nada no controle impõe a espera: repetir em seguida vai mesmo ao AN.
ESPERE_ANTES_DE_REPETIR = "não repita em seguida, que cada pedido vai ao Ambiente Nacional e arrisca o 656: espere uma hora"
#: O mesmo, no `Retry-After` das rotas em que o erro é repetível.
ESPERA_DO_LOTE_RECUSADO_S = 3600


class RetornoForaDoLeiaute(Exception):
    """O `retDistDFeInt` não valida no XSD oficial: nada do lote é aproveitado."""


class LoteIncoerente(Exception):
    """O lote não bate com o pedido (NSU fora do intervalo, fora de ordem, lacunas demais): determinístico, o
    mesmo pedido devolve o mesmo lote. Nada é gravado."""

    #: A espera que esta mesma resposta criou (137): quem recusa o lote a grava como própria.
    espera_ate: datetime | None = None


class ResultadoLote(Protocol):
    """O `retDistDFeInt` lido: o que `app.nfe.dfe.ResultadoDistDFe` e o leitor do MDF-e devolvem."""

    @property
    def cstat(self) -> str: ...
    @property
    def motivo(self) -> str | None: ...
    @property
    def ultimo_nsu(self) -> str: ...
    @property
    def max_nsu(self) -> str: ...
    @property
    def documentos(self) -> tuple[DocumentoDFe, ...]: ...
    @property
    def ilegiveis(self) -> tuple[str, ...]: ...

    @property
    def nsus(self) -> tuple[str, ...]:
        """O `NSU` de todo `docZip`, legível ou não, na ordem em que veio."""
        ...


@dataclass(frozen=True, slots=True)
class Motor:
    """O que é próprio de um documento na distribuição DF-e; o resto é desta regra comum."""

    #: `dfe_distribuicao_controle.documento` e `documentos_recebidos.modelo`.
    documento: str
    servico: ServicoSoap
    #: `(cnpj=, ult_nsu=, ambiente=)` → pedido validado no XSD do documento.
    montar_dist_nsu: Callable[..., bytes]
    #: `(cnpj=, nsu=, ambiente=)` → pedido validado no XSD do documento.
    montar_cons_nsu: Callable[..., bytes]
    #: `(pasta, arquivo)` do `retDistDFeInt` em `src/notasbr/schemas`.
    schema_retorno: tuple[str, str]
    interpretar: Callable[[etree._Element], ResultadoLote]
    ler: Callable[[bytes], Conteudo]
    cstat_consumo_indevido: str
    espera_consumo_indevido: timedelta
    #: Nome do leiaute quando o `TCnpj` do pedido ainda é só numérico (`None`: CNPJ alfanumérico aceito).
    leiaute_cnpj_numerico: str | None = None
    #: Consultas por NSU ou chave que a NT do documento admite por hora (`None`: a NT não fixa).
    consultas_pontuais_por_hora: int | None = None
    #: A NT do documento diz que o 656 do `distNSU` traz o `ultNSU` de onde retomar.
    retoma_do_656: bool = False


@dataclass(frozen=True, slots=True)
class ResumoSincronizacao:
    modo: str
    cstat: str
    motivo: str | None
    ultimo_nsu: str
    max_nsu: str
    #: NSUs gravados agora na distribuição (cada `docZip` válido e ainda não gravado).
    gravados: int
    #: NSUs do lote que já estavam gravados.
    repetidos: int
    #: NSUs do lote recusados (ilegíveis ou fora do XSD): viram lacuna.
    recusados: tuple[str, ...]
    #: Chaves que ganharam linha na visão por documento.
    documentos_novos: int
    #: Chaves já existentes que o lote atualizou (resumo → completo, cancelamento).
    documentos_atualizados: int
    lacunas: tuple[str, ...]
    proxima_consulta_em: datetime | None
    motivo_espera: str | None
    #: `ultNSU` que veio no consumo indevido, adotado ou não.
    ultimo_nsu_do_an: str | None
    intervalos_pulados: tuple[dict[str, str], ...]

    @property
    def deve_continuar(self) -> bool:
        """Há NSU a buscar e nada manda esperar: quem chama pode pedir o lote seguinte."""
        return self.proxima_consulta_em is None and int(self.ultimo_nsu) < int(self.max_nsu)


def validar_retorno(motor: Motor, elemento: etree._Element) -> etree._Element:
    """O `retDistDFeInt` que o `ClienteSefaz` desembrulhou, conferido no XSD oficial do documento."""
    pasta, arquivo = motor.schema_retorno
    xsd = schema(pasta, arquivo)
    if not xsd.validate(elemento):
        raise RetornoForaDoLeiaute(
            f"retDistDFeInt recusado pelo schema {arquivo}: {falha_do_xsd(xsd.error_log.last_error)}"
        )
    return elemento


def _do_escopo(escopo: Escopo) -> tuple[ColumnElement[bool], ...]:
    return (
        DistribuicaoDfeControle.tenant_id == escopo.tenant_id,
        DistribuicaoDfeControle.documento == escopo.modelo,
        DistribuicaoDfeControle.tipo_interessado == escopo.tipo,
        DistribuicaoDfeControle.cnpj == escopo.cnpj,
        DistribuicaoDfeControle.ambiente == escopo.ambiente,
    )


async def ler_controle(sessao: AsyncSession, escopo: Escopo) -> DistribuicaoDfeControle | None:
    # Relido do banco: uma recusa pode ter anotado o controle enquanto a consulta estava na rede.
    return await sessao.scalar(
        select(DistribuicaoDfeControle)
        .where(*_do_escopo(escopo))
        .execution_options(populate_existing=True)
    )


async def controle_ou_novo(sessao: AsyncSession, escopo: Escopo) -> DistribuicaoDfeControle:
    """Controle do escopo, criado no zero na primeira consulta (sem passo de onboarding)."""
    atual = await ler_controle(sessao, escopo)
    if atual is not None:
        return atual
    novo = DistribuicaoDfeControle(
        tenant_id=escopo.tenant_id,
        documento=escopo.modelo,
        tipo_interessado=escopo.tipo,
        cnpj=escopo.cnpj,
        ambiente=escopo.ambiente,
        ultimo_nsu=NSU_ZERO,
        max_nsu=NSU_ZERO,
        lacunas=[],
    )
    sessao.add(novo)
    await sessao.flush()
    return novo


def _conferir_lote(
    resultado: ResultadoLote, *, pedido: int, por_nsu: str | None
) -> tuple[int, int]:
    """O lote bate com o pedido, ou nada; e o tamanho da regra 3. Devolve o intervalo coberto.

    `ultNSU` menor que o pedido não é recusa, é "nada novo": o Exemplo 2 da NT NF-e (§5) mostra o 137 com
    `ultNSU` zerado. O controle simplesmente não anda (regra 1); um documento fora do intervalo, esse sim, é
    recusa.
    """
    if not all(resultado.nsus):
        # `NSU` é opcional no `docZip` só para o `consChNFe` (NT NF-e v1.15); por NSU ele sempre vem.
        raise LoteIncoerente("docZip sem NSU numa consulta por NSU")
    # Todo `docZip` conta, legível ou não: a conferência parte do que o AN mandou, e não do que sobrou.
    numeros = [int(nsu) for nsu in resultado.nsus]
    if numeros != sorted(set(numeros)):
        raise LoteIncoerente("lote com NSU repetido ou fora da ordem crescente (NT §3.5)")
    if por_nsu is not None:
        if numeros not in ([], [int(por_nsu)]):
            raise LoteIncoerente(f"consNSU {por_nsu} devolveu outro NSU: {numeros}")
        return 0, 0
    ultimo = int(resultado.ultimo_nsu)
    if any(numero <= pedido or numero > ultimo for numero in numeros):
        raise LoteIncoerente(f"lote com NSU fora de ({pedido:015d}, {resultado.ultimo_nsu}]")
    inicio = max(pedido, numeros[0] - 1) if numeros else pedido
    # Conta antes de enumerar: um ultNSU absurdo (15 dígitos) é recusado aqui, sem montar a lista.
    if (ultimo - inicio) - len(numeros) > MAX_DOCUMENTOS_POR_LOTE:
        raise LoteIncoerente(
            f"lote deixaria {(ultimo - inicio) - len(numeros)} NSUs sem documento entre {inicio} e "
            f"{ultimo}, mais do que cabe num lote ({MAX_DOCUMENTOS_POR_LOTE}, NT §3.5)"
        )
    return inicio, ultimo


async def projetar(
    sessao: AsyncSession, escopo: Escopo, itens: list[tuple[str, Conteudo, str]]
) -> tuple[list[DocumentoRecebido], int]:
    """Visão por chave dos conteúdos `(nsu, conteudo, xml)` já gravados na distribuição, em ordem de NSU.

    Devolve as linhas novas (já com o aviso `recebido.novo` enfileirado na mesma transação) e quantas linhas
    existentes mudaram. Também é o caminho do `/v1` do MDF-e (`app.mdfe.dfe_servico`), que grava a distribuição
    do seu jeito e projeta aqui o que valida no XSD.
    """
    novas: list[DocumentoRecebido] = []
    atualizados = 0
    lote: dict[str, DocumentoRecebido] = {}
    for nsu, conteudo, xml in itens:
        if isinstance(conteudo, NotaRecebida):
            nova = await repositorio.aplicar_nota(
                sessao, escopo, nsu=nsu, nota=conteudo, xml=xml, lote=lote
            )
            if nova is None:
                atualizados += 1
            else:
                novas.append(nova)
        else:
            atualizados += await repositorio.aplicar_evento(
                sessao, escopo, nsu=nsu, evento=conteudo, lote=lote
            )
    await avisar_recebidos_novos(sessao, escopo.tenant_id, novas)
    return novas, atualizados


async def _gravar(
    sessao: AsyncSession,
    escopo: Escopo,
    aceitos: list[tuple[DocumentoDFe, Conteudo]],
) -> tuple[int, int, list[DocumentoRecebido], int]:
    """Distribuição (por NSU) e visão por chave. Devolve gravados, repetidos, linhas novas e atualizadas."""
    existentes = set(
        (
            await sessao.execute(
                select(DistribuicaoDfeDocumento.nsu).where(
                    DistribuicaoDfeDocumento.tenant_id == escopo.tenant_id,
                    DistribuicaoDfeDocumento.documento == escopo.modelo,
                    DistribuicaoDfeDocumento.tipo_interessado == escopo.tipo,
                    DistribuicaoDfeDocumento.cnpj == escopo.cnpj,
                    DistribuicaoDfeDocumento.ambiente == escopo.ambiente,
                    DistribuicaoDfeDocumento.nsu.in_(
                        [documento.nsu for documento, _ in aceitos] or [NSU_ZERO]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    itens: list[tuple[str, Conteudo, str]] = []
    for documento, conteudo in aceitos:
        if documento.nsu in existentes:
            continue
        xml = documento.xml.decode("utf-8")
        sessao.add(
            DistribuicaoDfeDocumento(
                tenant_id=escopo.tenant_id,
                documento=escopo.modelo,
                tipo_interessado=escopo.tipo,
                cnpj=escopo.cnpj,
                ambiente=escopo.ambiente,
                nsu=documento.nsu,
                schema=documento.schema or "desconhecido",
                chave=conteudo.chave,
                xml=xml,
            )
        )
        itens.append((documento.nsu, conteudo, xml))
    novas, atualizados = await projetar(sessao, escopo, itens)
    return len(itens), len(aceitos) - len(itens), novas, atualizados


def _validar_documentos(
    motor: Motor, resultado: ResultadoLote
) -> tuple[list[tuple[DocumentoDFe, Conteudo]], list[str]]:
    """Separa os documentos que passam no XSD oficial dos que não passam (que viram lacuna)."""
    aceitos: list[tuple[DocumentoDFe, Conteudo]] = []
    recusados: list[str] = []
    for documento in resultado.documentos:
        try:
            aceitos.append((documento, motor.ler(documento.xml)))
        except DocumentoRecebidoInvalido:
            recusados.append(documento.nsu)
    return aceitos, recusados


async def sincronizar(
    sessao: AsyncSession,
    escopo: Escopo,
    *,
    motor: Motor,
    url: str,
    cliente: ClienteSefaz,
    agora: datetime,
    nsu: str | None = None,
    relogio: Callable[[], datetime] | None = None,
    abrir: Callable[[], Awaitable[object]] | None = None,
) -> ResumoSincronizacao:
    """Um pedido (`distNSU` a partir do controle, ou `consNSU` de `nsu`) e a gravação do que voltou.

    `relogio` é lido depois da resposta: é dela que contam as esperas (sem ele, `agora`).
    """
    try:
        async with vez_no_an(
            sessao,
            Interessado(escopo.modelo, escopo.cnpj, escopo.ambiente),
            agora=agora,
            distribuicao=nsu is None,
            limite=None if nsu is None else motor.consultas_pontuais_por_hora,
            abrir=abrir,
        ) as vez:
            return await _na_vez(
                sessao,
                escopo,
                vez,
                motor=motor,
                url=url,
                cliente=cliente,
                agora=agora,
                nsu=nsu,
                relogio=relogio or (lambda: agora),
            )
    except (RetornoForaDoLeiaute, LoteIncoerente) as exc:
        # Resposta do AN que não se aplica desmente a prova. Decidido aqui, e não na rota: quem consulta passa por aqui.
        await anotar_espera_propria(sessao, escopo, getattr(exc, "espera_ate", None))
        raise


async def _retomar(
    sessao: AsyncSession, escopo: Escopo, estado: DistribuicaoDfeControle, resultado: ResultadoLote
) -> bool:
    """O `ultNSU` do 656 de um `distNSU` (NT 2014.002 §3.11.4.1): adiante, adota e registra o intervalo pulado.

    Devolve `True` quando o cursor recuou.

    Atrás, só vale contra um NSU **declarado** pelo cliente e ainda não confirmado por documento: é o único caso em
    que o cursor recua, com trilha e aviso.
    """
    do_an = resultado.ultimo_nsu.zfill(15)
    declarado = estado.nsu_informado
    if declarado is not None and estado.ultimo_nsu == declarado and 0 < int(do_an) < int(declarado):
        estado.ultimo_nsu = do_an
        estado.max_nsu = max(do_an, resultado.max_nsu.zfill(15))
        await auditoria.registrar(
            sessao,
            acao="corrigir_nsu_inicial_pelo_an",
            recurso_tipo="distribuicao_dfe",
            recurso_id=mascarar(escopo.cnpj),
            ator="sistema",
            tenant_id=escopo.tenant_id,
            resultado="corrigido",
            detalhe={
                "modelo": escopo.modelo,
                "ambiente": escopo.ambiente,
                "numero": do_an,
                "motivo": f"o AN desmentiu o NSU declarado {declarado}",
            },
        )
        await avisar_nsu_corrigido(
            sessao,
            escopo.tenant_id,
            controle_id=estado.id,
            modelo=escopo.modelo,
            interessado=escopo.cnpj,
            ambiente=escopo.ambiente,
            de=declarado,
            para=do_an,
        )
        limpar_negativa(estado)
        return True
    await retomar_do_an(
        sessao,
        estado,
        gravados=await nsus_gravados(sessao, escopo, estado.ultimo_nsu, do_an),
        do_an=do_an,
        max_do_an=resultado.max_nsu,
        ja_coberto=estado.ultimo_nsu,
        tenant_id=escopo.tenant_id,
        modelo=escopo.modelo,
        interessado=escopo.cnpj,
        ambiente=escopo.ambiente,
    )
    return False


async def nsus_gravados(sessao: AsyncSession, escopo: Escopo, de: str, ate: str) -> list[int]:
    """NSUs deste escopo já gravados entre `de` e `ate` (15 dígitos: o texto ordena como o número)."""
    resultado = await sessao.execute(
        select(DistribuicaoDfeDocumento.nsu).where(
            DistribuicaoDfeDocumento.tenant_id == escopo.tenant_id,
            DistribuicaoDfeDocumento.documento == escopo.modelo,
            DistribuicaoDfeDocumento.tipo_interessado == escopo.tipo,
            DistribuicaoDfeDocumento.cnpj == escopo.cnpj,
            DistribuicaoDfeDocumento.ambiente == escopo.ambiente,
            DistribuicaoDfeDocumento.nsu.between(de, ate),
        )
    )
    return [int(nsu) for nsu in resultado.scalars()]


async def gravados_entre_as(sessao: AsyncSession, escopo: Escopo, nsus: set[str]) -> set[str]:
    """Quais destes NSUs já estão gravados neste escopo. Um parâmetro só (array), qualquer que seja a lista."""
    resultado = await sessao.execute(
        select(DistribuicaoDfeDocumento.nsu).where(
            DistribuicaoDfeDocumento.tenant_id == escopo.tenant_id,
            DistribuicaoDfeDocumento.documento == escopo.modelo,
            DistribuicaoDfeDocumento.tipo_interessado == escopo.tipo,
            DistribuicaoDfeDocumento.cnpj == escopo.cnpj,
            DistribuicaoDfeDocumento.ambiente == escopo.ambiente,
            DistribuicaoDfeDocumento.nsu == any_(literal(sorted(nsus), ARRAY(String))),
        )
    )
    return set(resultado.scalars())


def limpar_negativa(estado: DistribuicaoDfeControle) -> None:
    estado.nsu_negado_cstat = estado.nsu_negado_motivo = None
    estado.nsu_negado_max = estado.nsu_negado_em = estado.nsu_negado_declarado = None
    estado.nsu_negado_teto = None


def pode_declarar(estado: DistribuicaoDfeControle) -> bool:
    """O NSU inicial é declaração do cliente, e se corrige até chegar o primeiro documento pela fila."""
    return not estado.recebeu_da_fila


def declarar(
    estado: DistribuicaoDfeControle, nsu: str, *, instante: datetime | None = None
) -> None:
    """O cliente diz que já recebeu até `nsu`: nada do AN o comprova ainda.

    Repetir o número vigente não muda nada. A negativa que o AN deu não se apaga por uma declaração menor: fica
    **suspensa** (`nsu_negado_em` vazio) e volta a valer quando é declarado um número acima de `nsu_negado_teto`, o
    maior que o AN pode ter pelo que respondeu: o `maxNSU` informado ou, num 589 sem ele, o anterior ao número negado.
    """
    if estado.nsu_informado == nsu and estado.ultimo_nsu == nsu:
        return
    estado.ultimo_nsu = estado.max_nsu = estado.nsu_informado = nsu
    estado.ultimo_cstat = estado.consultado_em = None
    if estado.nsu_negado_cstat is None:
        return
    assert estado.nsu_negado_teto is not None
    if nsu > estado.nsu_negado_teto:
        estado.nsu_negado_declarado = nsu
        estado.nsu_negado_em = estado.nsu_negado_em or instante or datetime.now(UTC)
    else:
        estado.nsu_negado_em = None


def declarado_em_aberto(estado: DistribuicaoDfeControle) -> str | None:
    """O NSU declarado, enquanto ele ainda é o cursor e nenhum documento da fila chegou."""
    return estado.nsu_informado if estado.ultimo_nsu == estado.nsu_informado else None


async def acertar_declaracao(
    sessao: AsyncSession,
    escopo: Escopo,
    estado: DistribuicaoDfeControle,
    resultado: ResultadoLote,
    *,
    pedido_declarado: str | None,
    chegou_da_fila: bool,
    instante: datetime,
) -> None:
    """O **único** ponto que abre e fecha a declaração e a negativa, depois de toda resposta a um `distNSU`.

    - Negativa aberta: fecha quando o cursor passa do número negado (138 da fila, 656 adiante) ou quando um 137/138
      mostra que o AN já chegou a ele. Até ele nada veio pela distribuição: entra como intervalo pulado.
    - Sem negativa: o AN **nega** o número pedido com 589 ("NSU superior ao maior", NT 2014.002 §3.10.2, regra H06) ou
      com um 137 de `maxNSU` atrás dele. O zero do Exemplo 2 não diz nada, e o 656 não é juízo sobre o NSU (§3.11.4.1:
      consumo indevido); o cursor não recua por 137 nem por 589.
    - A declaração acaba quando o cursor sai do número declarado ou chega documento pela fila.
    """
    maximo = int(resultado.max_nsu)
    # Negativa suspensa (declaração menor) não fecha nem registra nada; só o `maxNSU` dela continua a ser anotado.
    negado = None if estado.nsu_negado_em is None else estado.nsu_negado_declarado
    if negado is not None:
        alcancou = resultado.cstat in (CSTAT_COM_DOCUMENTO, CSTAT_SEM_DOCUMENTO) and (
            max(int(resultado.ultimo_nsu), maximo) >= int(negado)
        )
        if int(estado.ultimo_nsu) > int(negado) or alcancou:
            await _pular_ate_o_negado(sessao, escopo, estado, negado)
    elif (
        pedido_declarado is not None
        and estado.ultimo_nsu == pedido_declarado
        and (
            resultado.cstat == CSTAT_ACIMA_DO_MAIOR
            or (resultado.cstat == CSTAT_SEM_DOCUMENTO and 0 < maximo < int(pedido_declarado))
        )
    ):
        estado.nsu_negado_declarado = pedido_declarado
        estado.nsu_negado_em = instante
        estado.nsu_negado_max = None
        estado.nsu_negado_teto = f"{maximo or int(pedido_declarado) - 1:015d}"
        await avisar_nsu_negado(
            sessao,
            escopo.tenant_id,
            controle_id=estado.id,
            modelo=escopo.modelo,
            interessado=escopo.cnpj,
            ambiente=escopo.ambiente,
            declarado=pedido_declarado,
            cstat=resultado.cstat,
        )
    if estado.nsu_negado_declarado is not None:
        if estado.nsu_negado_em is not None and resultado.cstat in (
            CSTAT_ACIMA_DO_MAIOR,
            CSTAT_SEM_DOCUMENTO,
        ):
            estado.nsu_negado_cstat = resultado.cstat
            estado.nsu_negado_motivo = None if resultado.motivo is None else resultado.motivo[:255]
        # Toda resposta informa até onde o AN tem, o 656 também: é o que diz se outro número declarado cabe.
        if maximo > 0:
            estado.nsu_negado_max = max(estado.nsu_negado_max or "", f"{maximo:015d}")
            # O número informado substitui o estimado de um 589 sem `maxNSU`, mesmo menor que ele.
            estado.nsu_negado_teto = estado.nsu_negado_max
    if chegou_da_fila:
        estado.recebeu_da_fila = True
    if chegou_da_fila or estado.ultimo_nsu != estado.nsu_informado:
        estado.nsu_informado = None


async def _pular_ate_o_negado(
    sessao: AsyncSession, escopo: Escopo, estado: DistribuicaoDfeControle, negado: str
) -> None:
    primeiro = f"{1:015d}"
    gravados = await nsus_gravados(sessao, escopo, primeiro, negado)
    partes = recortar(primeiro, negado, estado.intervalos_pulados, gravados, {})
    estado.intervalos_pulados = [
        *estado.intervalos_pulados,
        *({**parte, "motivo": NSU_NEGADO} for parte in partes),
    ]
    limpar_negativa(estado)
    if partes:
        await avisar_nsu_pulado(
            sessao,
            escopo.tenant_id,
            controle_id=estado.id,
            modelo=escopo.modelo,
            interessado=escopo.cnpj,
            ambiente=escopo.ambiente,
            orientacao=ORIENTACAO,
            motivo=NSU_NEGADO,
            de=partes[0]["de"],
            ate=partes[-1]["ate"],
        )


async def anotar_espera_propria(sessao: AsyncSession, escopo: Escopo, ate: datetime | None) -> None:
    """O lote foi recusado: o controle deixa de valer como prova, e a espera que o AN mandou fica como deste tenant.

    O AN respondeu com algo que não foi aplicado, então o controle não se afirma em dia. Sem a espera anotada, a chamada
    seguinte, barrada por ela, seria anotada como recusa por consulta alheia.
    """
    await sessao.rollback()
    await sessao.execute(
        update(DistribuicaoDfeControle)
        .where(*_do_escopo(escopo))
        .values(consultado_em=None)
        .execution_options(synchronize_session=False)
    )
    if ate is None:
        await sessao.commit()
        return
    novo = insert(DistribuicaoDfeControle).values(
        tenant_id=escopo.tenant_id,
        documento=escopo.modelo,
        cnpj=escopo.cnpj,
        tipo_interessado=escopo.tipo,
        ambiente=escopo.ambiente,
        proxima_consulta_em=ate,
        motivo_espera=SEM_DOCUMENTOS,
    )
    await sessao.execute(
        novo.on_conflict_do_update(
            constraint="uq_dfe_distribuicao_controle_escopo",
            set_={
                "proxima_consulta_em": novo.excluded.proxima_consulta_em,
                "motivo_espera": novo.excluded.motivo_espera,
            },
        )
    )
    await sessao.commit()


def comprova(estado: DistribuicaoDfeControle, max_do_an: str) -> bool:
    """A resposta serve de prova do que o controle tem?

    Não serve quando o NSU ainda é o **declarado** e o `maxNSU` do AN está atrás dele: o AN não conhece o que o cliente
    disse ter (NT 2014.002 §3.11.4.1: `ultNSU` igual ao `maxNSU` é que quer dizer que não há mais documentos).
    """
    return declarado_em_aberto(estado) is None or int(max_do_an) >= int(estado.ultimo_nsu)


async def anotar_recusa(sessao: AsyncSession, escopo: Escopo, espera: EmEspera) -> None:
    """O pedido foi recusado sem sair: fica no controle desde quando e por quê, se a espera não é a dele mesmo.

    Desfaz a transação da recusa e confirma a anotação. Sem isto, quem é sempre barrado pela consulta de outro tenant
    veria o controle parado como se estivesse em dia.
    """
    await sessao.rollback()
    estado = await ler_controle(sessao, escopo)
    propria = None if estado is None else estado.proxima_consulta_em
    if espera.motivo in ESPERAS_DO_AN and propria is not None and propria >= espera.ate:
        return
    novo = insert(DistribuicaoDfeControle).values(
        tenant_id=escopo.tenant_id,
        documento=escopo.modelo,
        cnpj=escopo.cnpj,
        tipo_interessado="CPF" if len(escopo.cnpj) == 11 else "CNPJ",
        ambiente=escopo.ambiente,
        barrado_desde=datetime.now(UTC),
        barrado_motivo=espera.motivo,
    )
    # Sem a trava do tenant, que a consulta em curso dele segura durante a rede: o banco resolve a concorrência.
    await sessao.execute(
        novo.on_conflict_do_update(
            constraint="uq_dfe_distribuicao_controle_escopo",
            set_={
                "barrado_desde": func.coalesce(
                    DistribuicaoDfeControle.barrado_desde, novo.excluded.barrado_desde
                ),
                "barrado_motivo": novo.excluded.barrado_motivo,
            },
        )
    )
    await sessao.commit()


def _resumo_superado(
    resultado: ResultadoLote, estado: DistribuicaoDfeControle
) -> ResumoSincronizacao:
    return ResumoSincronizacao(
        modo="distNSU",
        cstat=resultado.cstat,
        motivo="resposta descartada: o NSU inicial foi declarado de novo durante a consulta",
        ultimo_nsu=estado.ultimo_nsu,
        max_nsu=estado.max_nsu,
        gravados=0,
        repetidos=0,
        recusados=(),
        documentos_novos=0,
        documentos_atualizados=0,
        lacunas=tuple(estado.lacunas),
        proxima_consulta_em=estado.proxima_consulta_em,
        motivo_espera=estado.motivo_espera,
        ultimo_nsu_do_an=None,
        intervalos_pulados=tuple(estado.intervalos_pulados),
    )


async def _na_vez(
    sessao: AsyncSession,
    escopo: Escopo,
    vez: Vez,
    *,
    motor: Motor,
    url: str,
    cliente: ClienteSefaz,
    agora: datetime,
    nsu: str | None,
    relogio: Callable[[], datetime],
) -> ResumoSincronizacao:
    # Sem o tipo na chave: 11 ou 14 posições já separam CPF de CNPJ, e worker da versão anterior trava na mesma.
    await travar(
        sessao,
        escopo.tenant_id,
        f"dfe:{escopo.modelo}:{escopo.cnpj}:{escopo.ambiente}",
    )
    # A linha do tenant só é criada depois da resposta: a espera do 137, confirmada antes da conferência do lote, não
    # pode levar junto um controle de um pedido que pode ser recusado.
    estado = await ler_controle(sessao, escopo)
    espera = None if estado is None else estado.proxima_consulta_em
    if (
        estado is not None
        and espera is not None
        and agora < espera
        and (nsu is None or estado.motivo_espera == CONSUMO_INDEVIDO)
    ):
        raise EmEspera(espera, estado.motivo_espera or SEM_DOCUMENTOS)

    por_nsu = nsu.zfill(15) if nsu is not None else None
    if por_nsu is None:
        ja_recebido = NSU_ZERO if estado is None else estado.ultimo_nsu
        pedido = int(ja_recebido)
        xml = motor.montar_dist_nsu(cnpj=escopo.cnpj, ult_nsu=ja_recebido, ambiente=escopo.ambiente)
    else:
        pedido = int(por_nsu)
        xml = motor.montar_cons_nsu(cnpj=escopo.cnpj, nsu=por_nsu, ambiente=escopo.ambiente)
    resposta = await cliente.chamar(url=url, xml_fiscal=xml, servico=motor.servico)
    resultado = motor.interpretar(validar_retorno(motor, resposta.elemento))
    consumo_indevido = resultado.cstat == motor.cstat_consumo_indevido
    # A espera do 656 e a do 137 são gravadas antes de qualquer conferência do lote: um lote recusado não as apaga.
    instante = relogio()
    espera_ate = await vez.respondida(
        instante=instante,
        bloqueio=motor.espera_consumo_indevido if consumo_indevido else None,
        sem_documentos=ESPERA_SEM_DOCUMENTOS
        if por_nsu is None and resultado.cstat == CSTAT_SEM_DOCUMENTO
        else None,
    )
    # A resposta confirmou a transação e soltou a trava do tenant: ela é retomada antes de aplicar o que voltou.
    await travar(sessao, escopo.tenant_id, f"dfe:{escopo.modelo}:{escopo.cnpj}:{escopo.ambiente}")
    estado = await controle_ou_novo(sessao, escopo)
    if por_nsu is None and estado.ultimo_nsu != ja_recebido:
        # O dono declarou outro NSU enquanto o pedido estava na rede: a resposta é do pedido antigo.
        if espera_ate is not None:
            # A espera que ela criou é deste tenant: sem anotá-la, a próxima recusa pareceria alheia.
            estado.proxima_consulta_em = espera_ate
            estado.motivo_espera = CONSUMO_INDEVIDO if consumo_indevido else SEM_DOCUMENTOS
        await vez.distribuiu(instante)
        await sessao.flush()
        return _resumo_superado(resultado, estado)
    estado.ultimo_cstat = resultado.cstat

    # Lido antes de a resposta mexer no controle: é o que o `distNSU` pediu.
    declarado = declarado_em_aberto(estado) if por_nsu is None else None
    gravados = repetidos = atualizados = 0
    novas: list[DocumentoRecebido] = []
    recusados: list[str] = []
    if consumo_indevido:
        estado.proxima_consulta_em = espera_ate
        estado.motivo_espera = CONSUMO_INDEVIDO
        if por_nsu is None and motor.retoma_do_656:
            await _retomar(sessao, escopo, estado, resultado)
    elif resultado.cstat in (CSTAT_COM_DOCUMENTO, CSTAT_SEM_DOCUMENTO):
        try:
            inicio, ultimo = _conferir_lote(resultado, pedido=pedido, por_nsu=por_nsu)
        except LoteIncoerente as exc:
            exc.espera_ate = espera_ate
            raise
        aceitos, recusados = _validar_documentos(motor, resultado)
        recusados = sorted([*recusados, *(f"{int(numero):015d}" for numero in resultado.ilegiveis)])
        gravados, repetidos, novas, atualizados = await _gravar(sessao, escopo, aceitos)
        entregues = {int(documento.nsu) for documento, _ in aceitos}
        lacunas = set(estado.lacunas) | {
            f"{numero:015d}" for numero in range(inicio + 1, ultimo + 1) if numero not in entregues
        }
        # O que chegou agora não é lacuna, nem o que já estava gravado (por `consNSU`, ou repetido pela fila).
        lacunas -= {f"{numero:015d}" for numero in entregues}
        if lacunas:
            lacunas -= await gravados_entre_as(sessao, escopo, lacunas)
        for numero in entregues:
            estado.intervalos_pulados = sem_nsu(estado.intervalos_pulados, numero)
        if por_nsu is not None:
            # O NSU só se fecha gravado, ou quando o AN diz que não há documento (137, §3.6). O que voltou ilegível ou
            # fora do XSD continua pendente, com o motivo.
            if resultado.cstat == CSTAT_SEM_DOCUMENTO or int(por_nsu) in entregues:
                lacunas.discard(por_nsu)
                estado.intervalos_pulados = sem_nsu(estado.intervalos_pulados, por_nsu)
            else:
                estado.intervalos_pulados = ilegivel(estado.intervalos_pulados, por_nsu)
        else:
            # Os dois têm 15 dígitos (`TNSU`, já conferido no XSD): comparar o texto é comparar o número.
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
            escopo,
            estado,
            resultado,
            pedido_declarado=declarado,
            # Só o da fila confirma: o documento de um `consNSU` não diz nada sobre o cursor.
            chegou_da_fila=gravados + repetidos > 0,
            instante=instante,
        )
        estado.an_respondeu_em = instante
        await vez.distribuiu(instante)
    # Um `flush` só para o lote inteiro (documentos, visão por chave, avisos e controle): ou entra tudo, ou nada.
    await sessao.flush()
    return ResumoSincronizacao(
        modo="consNSU" if por_nsu is not None else "distNSU",
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        ultimo_nsu=estado.ultimo_nsu,
        max_nsu=estado.max_nsu,
        gravados=gravados,
        repetidos=repetidos,
        recusados=tuple(recusados),
        documentos_novos=len(novas),
        documentos_atualizados=atualizados,
        lacunas=tuple(estado.lacunas),
        proxima_consulta_em=estado.proxima_consulta_em,
        motivo_espera=estado.motivo_espera,
        ultimo_nsu_do_an=resultado.ultimo_nsu if consumo_indevido else None,
        intervalos_pulados=tuple(estado.intervalos_pulados),
    )


__all__ = [
    "CONSUMO_INDEVIDO",
    "CSTAT_COM_DOCUMENTO",
    "CSTAT_SEM_DOCUMENTO",
    "ESPERA_SEM_DOCUMENTOS",
    "SEM_DOCUMENTOS",
    "Conteudo",
    "EmEspera",
    "LoteIncoerente",
    "Motor",
    "ResultadoLote",
    "ResumoSincronizacao",
    "RetornoForaDoLeiaute",
    "ler_controle",
    "projetar",
    "sincronizar",
    "validar_retorno",
]
