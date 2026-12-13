"""Um lote do `NFeDistribuicaoDFe` com NSU contínuo e espera persistida (NT 2014.002 v1.40).

O escopo de um NSU é **tenant + CNPJ interessado + ambiente** ("O Ambiente Nacional gera um número sequencial
único (NSU) para cada interessado", §3.4; produção e homologação são bases diferentes). O controle mora em
`dfe_distribuicao_controle` com `documento = 'nfe'`, a mesma tabela do MDF-e. As regras, cada uma com a fonte:

1. **NSU contínuo** — o `distNSU` sai sempre do `ultimo_nsu` gravado ("deve usar os valores do ultNSU retornados
   pelo serviço nas chamadas subsequentes", §3.11.4.1 item 2), e o `ultimo_nsu` só anda para frente: um lote que
   voltaria atrás é recusado inteiro, nada gravado.
2. **Sem duplicata** — o NSU é único no escopo (`dfe_distribuicao_documentos`) e a chave é única na visão por
   documento (`documentos_recebidos`); repetir o mesmo lote não grava nada de novo.
3. **Sem lacuna** — o AN "gera NSU sem lacunas" (§3.6): NSU que falta entre o pedido e o `ultNSU`, ou que chegou
   ilegível ou fora do XSD, vira pendência em `lacunas`, pedida com `consNSU`. O `consNSU` a fecha com o documento
   (138) ou sem ele (137: "o interessado deve desconsiderá-lo", §3.6). Na primeira consulta o AN começa pelos
   últimos 90 dias (§3.5), então a contagem começa no primeiro NSU entregue.
4. **Espera persistida** — "A empresa deverá aguardar um tempo mínimo de uma hora para efetuar uma nova
   solicitação de distribuição caso receba o retorno cStat=137 [...] Se o NSU informado (ultNSU) for igual ao
   maior NSU do Ambiente Nacional (maxNSU), então não existem mais documentos" (§3.5): o `distNSU` com 137 ou
   com `ultNSU == maxNSU` grava `proxima_consulta_em = agora + 1 h`, motivo `sem_documentos`, que barra o próximo
   `distNSU` sem tocar o transporte (o `consNSU` de lacuna continua livre: a regra é da distribuição). `656`
   (consumo indevido) grava a mesma hora com motivo `consumo_indevido` e barra os dois modos: "quando o usuário
   receber a mensagem 656 [...] deve aguardar 1hora", em quaisquer dos três tipos de consulta (§3.11.4.2).
   O `ultNSU` que o 656 devolve (§3.11.4.1, observação) **não** é adotado: saltar para ele perderia o intervalo.
5. **Retomada** — documentos, visão por chave e controle vão numa transação: falha no meio do lote não deixa
   nada, o `ultimo_nsu` não anda e o mesmo pedido grava tudo uma vez só.
6. **Concorrência** — uma trava por escopo (`pg_advisory_xact_lock`) serializa duas sincronizações do mesmo
   interessado: a segunda lê o controle que a primeira gravou.
7. **Rejeição não mexe no NSU** — outro `cStat` só fica em `ultimo_cstat`.

Só faz `flush`: quem chama comita.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.idempotencia import travar
from app.core.schemas import raiz_schemas
from app.db.models.distribuicao_dfe import (
    NSU_ZERO,
    DistribuicaoDfeControle,
    DistribuicaoDfeDocumento,
)
from app.db.models.documento_recebido import DocumentoRecebido
from app.nfe import dfe
from app.nfe.transporte import ClienteSefaz
from app.recebidos import repositorio
from app.recebidos.leitura_nfe import (
    PARSER,
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    ler,
)
from app.recebidos.repositorio import Escopo

DOCUMENTO = "nfe"
#: NT 2014.002 v1.40 §3.5 e §3.11.4.1 item 1: uma hora depois de "não existem mais documentos".
ESPERA_SEM_DOCUMENTOS = timedelta(hours=1)
#: NT 2014.002 v1.40 §3.11.4.1 e §3.11.4.2: "o CNPJ é bloqueado por 1 hora".
ESPERA_CONSUMO_INDEVIDO = timedelta(hours=1)
SEM_DOCUMENTOS = "sem_documentos"
CONSUMO_INDEVIDO = "consumo_indevido"
SCHEMA_RETORNO = ("nfe-distdfe-1.01", "retDistDFeInt_v1.01.xsd")


class EmEspera(Exception):
    """O autorizador mandou esperar e o prazo gravado ainda não passou: a consulta não sai."""

    def __init__(self, ate: datetime, motivo: str) -> None:
        super().__init__(f"aguarde até {ate.isoformat()} ({motivo})")
        self.ate = ate
        self.motivo = motivo


class RetornoForaDoLeiaute(Exception):
    """O `retDistDFeInt` não valida no XSD oficial: nada do lote é aproveitado."""


class LoteIncoerente(Exception):
    """O lote não bate com o pedido (NSU fora do intervalo, fora de ordem, `ultNSU` que volta atrás, lacunas
    demais): determinístico, o mesmo pedido devolve o mesmo lote. Nada é gravado."""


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


@lru_cache(maxsize=1)
def _schema_retorno() -> etree.XMLSchema:
    pasta, arquivo = SCHEMA_RETORNO
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / pasta / arquivo), PARSER))


def validar_retorno(elemento: etree._Element) -> etree._Element:
    """O `retDistDFeInt` que o `ClienteSefaz` desembrulhou, conferido no `retDistDFeInt_v1.01.xsd`."""
    schema = _schema_retorno()
    if not schema.validate(elemento):
        raise RetornoForaDoLeiaute(
            f"retDistDFeInt recusado pelo schema: {schema.error_log.last_error}"
        )
    return elemento


async def ler_controle(sessao: AsyncSession, escopo: Escopo) -> DistribuicaoDfeControle | None:
    return await sessao.scalar(
        select(DistribuicaoDfeControle).where(
            DistribuicaoDfeControle.tenant_id == escopo.tenant_id,
            DistribuicaoDfeControle.documento == DOCUMENTO,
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
        documento=DOCUMENTO,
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
    resultado: dfe.ResultadoDistDFe, *, pedido: int, por_nsu: str | None
) -> tuple[int, int]:
    """O lote bate com o pedido, ou nada; e o tamanho da regra 3. Devolve o intervalo coberto.

    `ultNSU` menor que o pedido não é recusa, é "nada novo": o Exemplo 2 da NT (§5) mostra o 137 com `ultNSU`
    zerado. O controle simplesmente não anda (regra 1); um documento fora do intervalo, esse sim, é recusa.
    """
    if any(not documento.nsu for documento in resultado.documentos):
        # `NSU` é opcional no `docZip` só para o `consChNFe` (NT v1.15); por NSU ele sempre vem.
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
    if (ultimo - inicio) - len(numeros) > dfe.MAX_DOCUMENTOS_POR_LOTE:
        raise LoteIncoerente(
            f"lote deixaria {(ultimo - inicio) - len(numeros)} NSUs sem documento entre {inicio} e "
            f"{ultimo}, mais do que cabe num lote ({dfe.MAX_DOCUMENTOS_POR_LOTE}, NT §3.5)"
        )
    return inicio, ultimo


async def _gravar(
    sessao: AsyncSession,
    escopo: Escopo,
    aceitos: list[tuple[dfe.DocumentoDFe, NotaRecebida | EventoRecebido]],
) -> tuple[int, int, int, int]:
    """Distribuição (por NSU) e visão por chave. Devolve gravados, repetidos, novos e atualizados."""
    existentes = set(
        (
            await sessao.execute(
                select(DistribuicaoDfeDocumento.nsu).where(
                    DistribuicaoDfeDocumento.tenant_id == escopo.tenant_id,
                    DistribuicaoDfeDocumento.documento == DOCUMENTO,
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
    gravados = repetidos = novos = atualizados = 0
    lote: dict[str, DocumentoRecebido] = {}
    for documento, conteudo in aceitos:
        if documento.nsu in existentes:
            repetidos += 1
            continue
        xml = documento.xml.decode("utf-8")
        sessao.add(
            DistribuicaoDfeDocumento(
                tenant_id=escopo.tenant_id,
                documento=DOCUMENTO,
                cnpj=escopo.cnpj,
                ambiente=escopo.ambiente,
                nsu=documento.nsu,
                schema=documento.schema or "desconhecido",
                chave=conteudo.chave,
                xml=xml,
            )
        )
        gravados += 1
        if isinstance(conteudo, NotaRecebida):
            nova = await repositorio.aplicar_nota(
                sessao, escopo, nsu=documento.nsu, nota=conteudo, xml=xml, lote=lote
            )
            novos += nova
            atualizados += not nova
        else:
            atualizados += await repositorio.aplicar_evento(
                sessao, escopo, nsu=documento.nsu, evento=conteudo, lote=lote
            )
    return gravados, repetidos, novos, atualizados


def _validar_documentos(
    resultado: dfe.ResultadoDistDFe,
) -> tuple[list[tuple[dfe.DocumentoDFe, NotaRecebida | EventoRecebido]], list[str]]:
    """Separa os documentos que passam no XSD oficial dos que não passam (que viram lacuna)."""
    aceitos: list[tuple[dfe.DocumentoDFe, NotaRecebida | EventoRecebido]] = []
    recusados: list[str] = []
    for documento in resultado.documentos:
        try:
            aceitos.append((documento, ler(documento.xml)))
        except DocumentoRecebidoInvalido:
            recusados.append(documento.nsu)
    return aceitos, recusados


async def sincronizar(
    sessao: AsyncSession,
    escopo: Escopo,
    *,
    url: str,
    cliente: ClienteSefaz,
    agora: datetime,
    nsu: str | None = None,
) -> ResumoSincronizacao:
    """Um pedido (`distNSU` a partir do controle, ou `consNSU` de `nsu`) e a gravação do que voltou."""
    await travar(sessao, escopo.tenant_id, f"dfe:{DOCUMENTO}:{escopo.cnpj}:{escopo.ambiente}")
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
        xml = dfe.montar_dist_nsu(
            cnpj=escopo.cnpj, ult_nsu=estado.ultimo_nsu, ambiente=escopo.ambiente
        )
    else:
        pedido = int(por_nsu)
        xml = dfe.montar_cons_nsu(cnpj=escopo.cnpj, nsu=por_nsu, ambiente=escopo.ambiente)
    resposta = await cliente.chamar(
        url=url, xml_fiscal=xml, servico=servicos_soap.NFE_DISTRIBUICAO_DFE
    )
    resultado = dfe.interpretar_retorno(validar_retorno(resposta.elemento))
    estado.ultimo_cstat = resultado.cstat

    gravados = repetidos = novos = atualizados = 0
    recusados: list[str] = []
    if resultado.cstat == dfe.CSTAT_CONSUMO_INDEVIDO:
        estado.proxima_consulta_em = agora + ESPERA_CONSUMO_INDEVIDO
        estado.motivo_espera = CONSUMO_INDEVIDO
    elif resultado.cstat in (dfe.CSTAT_COM_DOCUMENTO, dfe.CSTAT_SEM_DOCUMENTO):
        inicio, ultimo = _conferir_lote(resultado, pedido=pedido, por_nsu=por_nsu)
        aceitos, recusados = _validar_documentos(resultado)
        gravados, repetidos, novos, atualizados = await _gravar(sessao, escopo, aceitos)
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
            if resultado.cstat == dfe.CSTAT_SEM_DOCUMENTO or estado.ultimo_nsu == estado.max_nsu:
                estado.proxima_consulta_em = agora + ESPERA_SEM_DOCUMENTOS
                estado.motivo_espera = SEM_DOCUMENTOS
            else:
                estado.proxima_consulta_em = None
                estado.motivo_espera = None
        estado.lacunas = sorted(lacunas)
    # Um `flush` só para o lote inteiro (documentos, visão por chave e controle): ou entra tudo, ou nada.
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
        documentos_novos=novos,
        documentos_atualizados=atualizados,
        lacunas=tuple(estado.lacunas),
        proxima_consulta_em=estado.proxima_consulta_em,
        motivo_espera=estado.motivo_espera,
    )


__all__ = [
    "CONSUMO_INDEVIDO",
    "DOCUMENTO",
    "ESPERA_CONSUMO_INDEVIDO",
    "ESPERA_SEM_DOCUMENTOS",
    "SEM_DOCUMENTOS",
    "EmEspera",
    "LoteIncoerente",
    "ResumoSincronizacao",
    "RetornoForaDoLeiaute",
    "ler_controle",
    "sincronizar",
    "validar_retorno",
]
