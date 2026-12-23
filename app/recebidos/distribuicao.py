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
   e barra os dois modos. O `ultNSU` que ele devolve **não** é adotado: saltar para ele perderia o intervalo.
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

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from typing import Protocol

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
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
from app.nfe.transporte import ClienteSefaz
from app.recebidos import repositorio
from app.recebidos.conteudo import (
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    schema,
)
from app.recebidos.repositorio import Escopo
from app.webhooks.avisos import avisar_recebidos_novos

CSTAT_SEM_DOCUMENTO = "137"
CSTAT_COM_DOCUMENTO = "138"
#: §3.5 nas duas NTs: uma hora depois de "não existem mais documentos".
ESPERA_SEM_DOCUMENTOS = timedelta(hours=1)
SEM_DOCUMENTOS = "sem_documentos"
CONSUMO_INDEVIDO = "consumo_indevido"
LIMITE_CONSULTAS = "limite_consultas"
#: Janela do limite de consultas por NSU ou chave (NT NF-e 2014.002 §3.11.4.2: "em 1h").
JANELA_DAS_CONSULTAS = timedelta(hours=1)

Conteudo = NotaRecebida | EventoRecebido


class EmEspera(Exception):
    """O autorizador mandou esperar e o prazo gravado ainda não passou: a consulta não sai."""

    def __init__(self, ate: datetime, motivo: str) -> None:
        super().__init__(f"aguarde até {ate.isoformat()} ({motivo})")
        self.ate = ate
        self.motivo = motivo


class RetornoForaDoLeiaute(Exception):
    """O `retDistDFeInt` não valida no XSD oficial: nada do lote é aproveitado."""


class LoteIncoerente(Exception):
    """O lote não bate com o pedido (NSU fora do intervalo, fora de ordem, lacunas demais): determinístico, o
    mesmo pedido devolve o mesmo lote. Nada é gravado."""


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


async def ler_controle(sessao: AsyncSession, escopo: Escopo) -> DistribuicaoDfeControle | None:
    return await sessao.scalar(
        select(DistribuicaoDfeControle).where(
            DistribuicaoDfeControle.tenant_id == escopo.tenant_id,
            DistribuicaoDfeControle.documento == escopo.modelo,
            DistribuicaoDfeControle.tipo_interessado == escopo.tipo,
            DistribuicaoDfeControle.cnpj == escopo.cnpj,
            DistribuicaoDfeControle.ambiente == escopo.ambiente,
        )
    )


async def _controle_ou_novo(sessao: AsyncSession, escopo: Escopo) -> DistribuicaoDfeControle:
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


async def reservar_consulta_pontual(
    sessao: AsyncSession, escopo: Escopo, *, limite: int, agora: datetime
) -> None:
    """Conta uma consulta por NSU ou chave do interessado no ambiente, ou `EmEspera` sem contar.

    Confirma a contagem antes de a consulta sair: o AN conta o que recebeu, e uma falha depois não devolve a vaga.
    """
    await travar(sessao, escopo.tenant_id, f"dfe:{escopo.modelo}:{escopo.cnpj}:{escopo.ambiente}")
    estado = await _controle_ou_novo(sessao, escopo)
    espera = estado.proxima_consulta_em
    if espera is not None and agora < espera and estado.motivo_espera == CONSUMO_INDEVIDO:
        raise EmEspera(espera, CONSUMO_INDEVIDO)
    desde = agora - JANELA_DAS_CONSULTAS
    recentes = [q for q in estado.consultas_pontuais if datetime.fromisoformat(q) > desde]
    if len(recentes) >= limite:
        primeira = min(datetime.fromisoformat(q) for q in recentes)
        raise EmEspera(primeira + JANELA_DAS_CONSULTAS, LIMITE_CONSULTAS)
    estado.consultas_pontuais = [*recentes, agora.isoformat()]
    await sessao.commit()
    # Outra requisição pode gravar o controle a partir daqui: a próxima leitura vem do banco.
    sessao.expire(estado)


def recusa_da_espera(espera: EmEspera, *, agora: datetime) -> ErroDeCliente:
    """429 `DISTRIBUICAO_EM_ESPERA` com `Retry-After`, para o `/v1` e o `/v2`."""
    causa = (
        "limite de consultas por NSU ou chave em uma hora (NT 2014.002 §3.11.4.2)"
        if espera.motivo == LIMITE_CONSULTAS
        else f"o Ambiente Nacional mandou esperar ({espera.motivo})"
    )
    return ErroDeCliente(
        CodigoErro.DISTRIBUICAO_EM_ESPERA,
        detalhe=f"{causa}: espere até {espera.ate.isoformat()}",
        retry_after=ceil((espera.ate - agora).total_seconds()),
        proxima_consulta_em=espera.ate.isoformat(),
        motivo_espera=espera.motivo,
    )


def _conferir_lote(
    resultado: ResultadoLote, *, pedido: int, por_nsu: str | None
) -> tuple[int, int]:
    """O lote bate com o pedido, ou nada; e o tamanho da regra 3. Devolve o intervalo coberto.

    `ultNSU` menor que o pedido não é recusa, é "nada novo": o Exemplo 2 da NT NF-e (§5) mostra o 137 com
    `ultNSU` zerado. O controle simplesmente não anda (regra 1); um documento fora do intervalo, esse sim, é
    recusa.
    """
    if any(not documento.nsu for documento in resultado.documentos):
        # `NSU` é opcional no `docZip` só para o `consChNFe` (NT NF-e v1.15); por NSU ele sempre vem.
        raise LoteIncoerente("docZip sem NSU numa consulta por NSU")
    numeros = [int(documento.nsu) for documento in resultado.documentos]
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
) -> ResumoSincronizacao:
    """Um pedido (`distNSU` a partir do controle, ou `consNSU` de `nsu`) e a gravação do que voltou."""
    if nsu is not None and motor.consultas_pontuais_por_hora is not None:
        await reservar_consulta_pontual(
            sessao, escopo, limite=motor.consultas_pontuais_por_hora, agora=agora
        )
    # Sem o tipo na chave: 11 ou 14 posições já separam CPF de CNPJ, e worker da versão anterior trava na mesma.
    await travar(
        sessao,
        escopo.tenant_id,
        f"dfe:{escopo.modelo}:{escopo.cnpj}:{escopo.ambiente}",
    )
    estado = await _controle_ou_novo(sessao, escopo)
    espera = estado.proxima_consulta_em
    if (
        espera is not None
        and agora < espera
        and (nsu is None or estado.motivo_espera == CONSUMO_INDEVIDO)
    ):
        raise EmEspera(espera, estado.motivo_espera or SEM_DOCUMENTOS)

    por_nsu = nsu.zfill(15) if nsu is not None else None
    if por_nsu is None:
        pedido = int(estado.ultimo_nsu)
        xml = motor.montar_dist_nsu(
            cnpj=escopo.cnpj, ult_nsu=estado.ultimo_nsu, ambiente=escopo.ambiente
        )
    else:
        pedido = int(por_nsu)
        xml = motor.montar_cons_nsu(cnpj=escopo.cnpj, nsu=por_nsu, ambiente=escopo.ambiente)
    resposta = await cliente.chamar(url=url, xml_fiscal=xml, servico=motor.servico)
    resultado = motor.interpretar(validar_retorno(motor, resposta.elemento))
    estado.ultimo_cstat = resultado.cstat

    gravados = repetidos = atualizados = 0
    novas: list[DocumentoRecebido] = []
    recusados: list[str] = []
    if resultado.cstat == motor.cstat_consumo_indevido:
        estado.proxima_consulta_em = agora + motor.espera_consumo_indevido
        estado.motivo_espera = CONSUMO_INDEVIDO
    elif resultado.cstat in (CSTAT_COM_DOCUMENTO, CSTAT_SEM_DOCUMENTO):
        inicio, ultimo = _conferir_lote(resultado, pedido=pedido, por_nsu=por_nsu)
        aceitos, recusados = _validar_documentos(motor, resultado)
        gravados, repetidos, novas, atualizados = await _gravar(sessao, escopo, aceitos)
        entregues = {int(documento.nsu) for documento, _ in aceitos}
        lacunas = set(estado.lacunas) | {
            f"{numero:015d}" for numero in range(inicio + 1, ultimo + 1) if numero not in entregues
        }
        if por_nsu is not None:
            # 138 com o documento válido fecha a lacuna; 137 também (NSU não gerado, §3.6). Documento que
            # voltou ilegível ou fora do XSD continua pendente.
            if por_nsu not in recusados:
                lacunas.discard(por_nsu)
        else:
            # Os dois têm 15 dígitos (`TNSU`, já conferido no XSD): comparar o texto é comparar o número.
            estado.ultimo_nsu = max(estado.ultimo_nsu, resultado.ultimo_nsu)
            estado.max_nsu = max(resultado.max_nsu, estado.ultimo_nsu)
            if resultado.cstat == CSTAT_SEM_DOCUMENTO or estado.ultimo_nsu == estado.max_nsu:
                estado.proxima_consulta_em = agora + ESPERA_SEM_DOCUMENTOS
                estado.motivo_espera = SEM_DOCUMENTOS
            else:
                estado.proxima_consulta_em = None
                estado.motivo_espera = None
        estado.lacunas = sorted(lacunas)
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
    )


__all__ = [
    "CONSUMO_INDEVIDO",
    "CSTAT_COM_DOCUMENTO",
    "CSTAT_SEM_DOCUMENTO",
    "ESPERA_SEM_DOCUMENTOS",
    "JANELA_DAS_CONSULTAS",
    "LIMITE_CONSULTAS",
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
    "recusa_da_espera",
    "reservar_consulta_pontual",
    "sincronizar",
    "validar_retorno",
]
