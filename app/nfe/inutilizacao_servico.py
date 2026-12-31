"""Inutilização de NF-e/NFC-e: do pedido ao protocolo, com a faixa reservada no banco antes da rede.

Um número nunca está ao mesmo tempo em envio de emissão e em envio de inutilização. As duas reservam o número sob a mesma
trava, a linha do contador da série (`app.nfe.numeracao`), e confirmam a reserva antes de falar com o autorizador:

1. **`reservar_faixa`**, na transação de quem chama: assina e valida o pedido, trava o contador, recusa a faixa com nota
   ainda sem desfecho e grava a linha sem `cStat`. Dali em diante a emissão pula esses números;
2. **`transmitir`**, depois do commit e sem nada travado. 102 grava o protocolo; 563 diz que o autorizador já tinha a mesma
   faixa. A recusa apaga a linha, e os números voltam. 256 é recusa: a faixa cruza outra já inutilizada, e só os números que
   faltam se pedem. O cruzamento que o motor conhece é recusado na reserva;
3. **sem resposta** (queda, SOAP Fault, retorno ilegível ou de outra faixa), a linha fica sem `cStat` e os números seguem
   ocupados: o pedido pode estar registrado. Não há consulta de inutilização; a prova é a repetição do mesmo pedido, que
   volta 563 com o protocolo do primeiro (MOC 7.0 §5.3.5, p. 81), ou 102 se ele não tinha chegado.

A faixa é única por emitente, ambiente, série e ano (`UNIQUE`), e a simulada é outra: não responde pelo pedido real. O
CNPJ é o do certificado, quem assina, e não o do corpo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from lxml import etree
from sqlalchemy import ColumnElement, Integer, cast, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1
from app.contingencia import servico as contingencia
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2.serie import (
    EM_ABERTO,
    NUMERO,
    SEM_PROTOCOLO,
    SIMULADO,
    Identidade,
    lacunas,
)
from app.core import retorno_de_evento, servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.nfe import numeracao
from app.nfe.inutilizacao import (
    CSTAT_FAIXA_CRUZADA,
    CSTAT_HOMOLOGADA,
    CSTAT_INUTILIZADA,
    NS,
    Inutilizacao,
    assinar_inutilizacao,
    interpretar_retorno,
    montar_inut_nfe,
    validar_inut_nfe,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

#: "Número da faixa já utilizado".
CSTAT_NUMERO_UTILIZADO = "241"
#: O autorizador procura primeiro o pedido igual (563), depois a faixa que se cruza (256) e por fim o número usado (241)
#: (MOC 7.0 §5.3.3, regras I07, I07a e I08, p. 80): os dois provam que o envio anterior desta faixa não ficou registrado.
CSTAT_SEM_PEDIDO_IGUAL = frozenset({CSTAT_FAIXA_CRUZADA, CSTAT_NUMERO_UTILIZADO})
#: A orientação do 256, a mesma na `/v1` e na `/v2`.
PEDIR_SO_OS_QUE_FALTAM = (
    "algum número da faixa já estava inutilizado, e a SEFAZ não diz qual: nenhum foi inutilizado agora. Peça de novo só os "
    "números que faltam, em faixas menores; `GET /v2/{modelo}/series/{serie}` mostra as faixas que o motor conhece"
)


def proxima_acao_da_recusa(cstat: str | None) -> str | None:
    return PEDIR_SO_OS_QUE_FALTAM if cstat == CSTAT_FAIXA_CRUZADA else None


@dataclass(frozen=True, slots=True)
class ResultadoInutilizacaoRegistrada:
    """Desfecho já materializado: a rota responde com isto, sem tocar no ORM depois do commit."""

    id: uuid.UUID
    cuf: str
    ano: str
    serie: str
    numero_inicial: str
    numero_final: str
    cstat: str | None
    motivo: str | None
    protocolo: str | None

    @property
    def homologada(self) -> bool:
        return self.cstat == CSTAT_HOMOLOGADA


class FaixaJaInutilizada(Exception):
    """A faixa já foi pedida por este emitente; repetir só cria lixo."""

    def __init__(self, registro: NfeInutilizacao) -> None:
        super().__init__(
            f"faixa {registro.serie}/{registro.numero_inicial}-{registro.numero_final} "
            f"já inutilizada (cStat {registro.cstat})"
        )
        self.registro = registro


class InutilizacaoRecusada(Exception):
    """Autorizador recusou a inutilização; a mensagem carrega o `cStat`."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"inutilização recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


class RetornoDeOutraFaixa(ErroValidacaoNFe):
    """O `retInutNFe` não descreve a faixa pedida (outro modelo, série, ano, CNPJ, números ou ambiente).

    Resposta trocada ou atrasada: gravá-la seria registrar como inutilizada uma faixa que o autorizador não
    confirmou. A faixa segue reservada e o pedido pode ser repetido.
    """


class EnvioAnteriorSemDesfecho(ErroValidacaoNFe):
    """A repetição foi recusada antes de o autorizador procurar a faixa: nada diz do primeiro envio."""


@dataclass(frozen=True, slots=True)
class Reserva:
    """A faixa reservada para este envio (`reservar_faixa`)."""

    pedido: Inutilizacao
    xml: bytes
    #: Até quando vale, e a marca de quem a tomou: só o dono grava recusa.
    ate: datetime
    #: Um envio anterior da mesma faixa ficou sem resposta.
    repetida: bool
    simulada: bool


#: Campos do `infInut` do retorno que identificam a faixa (MOC 7.0 §5.3, `retInutNFe`), e o do pedido.
_CAMPOS_DA_FAIXA = (
    ("tpAmb", "tp_amb", False),
    ("cUF", "cuf", False),
    ("ano", "ano", False),
    ("CNPJ", "cnpj", False),
    ("mod", "modelo", False),
    ("serie", "serie", True),
    ("nNFIni", "numero_inicial", True),
    ("nNFFin", "numero_final", True),
)


def _conferir_faixa(elemento: etree._Element, pedido: Inutilizacao, *, aceita: bool) -> None:
    """Todo campo que o retorno traz tem de ser o do pedido, e no aceite (102) todos têm de vir.

    No XSD esses campos e o `nProt` são opcionais (`minOccurs=0`), mas 102 sem a faixa ou sem o protocolo não prova a
    inutilização. O 256 e o 563 podem vir sem eles.
    O `infInut` existe: quem chama só chega aqui com um destes cStat, e `interpretar_retorno` o lê
    de `retInutNFe/infInut/cStat` do mesmo `retInutNFe` (o próprio elemento, ou o primeiro descendente)
    que o caminho abaixo escolhe.
    """
    inf = elemento.xpath(
        "(descendant-or-self::nfe:retInutNFe)[1]/nfe:infInut", namespaces={"nfe": NS}
    )[0]
    if aceita and not (inf.findtext(f"{{{NS}}}nProt") or "").strip():
        raise RetornoDeOutraFaixa("cStat 102 sem nProt: não há protocolo que prove a inutilização")
    for campo, atributo, numerico in _CAMPOS_DA_FAIXA:
        valor = inf.findtext(f"{{{NS}}}{campo}")
        if valor is None:
            if aceita:
                raise RetornoDeOutraFaixa(
                    f"cStat 102 sem {campo}: não identifica a inutilização pedida"
                )
            continue
        valor = valor.strip()
        esperado = getattr(pedido, atributo)
        if numerico and not (valor.isascii() and valor.isdigit()):
            # Vazio ou não numérico: a resposta não se lê como faixa; depois da transmissão não é 500.
            raise RetornoDeOutraFaixa(f"retorno com {campo} ilegível: {valor!r}")
        igual = int(valor) == int(esperado) if numerico else valor == esperado
        if not igual:
            raise RetornoDeOutraFaixa(
                f"retorno de outra faixa: {campo} {valor} no lugar de {esperado}"
            )


def _identidade(tenant_id: uuid.UUID, pedido: Inutilizacao) -> Identidade:
    return Identidade(
        tenant_id, int(pedido.modelo), int(pedido.serie), pedido.cnpj, ambiente=pedido.tp_amb
    )


async def _travar_contador(
    sessao: AsyncSession, tenant_id: uuid.UUID, pedido: Inutilizacao
) -> None:
    await numeracao.travar_contador(
        sessao,
        tenant_id,
        emitente=pedido.cnpj,
        ambiente=pedido.tp_amb,
        serie=int(pedido.serie),
        modelo=int(pedido.modelo),
    )


async def _da_faixa(
    sessao: AsyncSession, tenant_id: uuid.UUID, pedido: Inutilizacao, *, simulada: bool
) -> NfeInutilizacao | None:
    linha: NfeInutilizacao | None = await sessao.scalar(
        select(NfeInutilizacao)
        .where(
            NfeInutilizacao.tenant_id == tenant_id,
            NfeInutilizacao.modelo == pedido.modelo,
            cast(NfeInutilizacao.serie, Integer) == int(pedido.serie),
            NfeInutilizacao.ano == pedido.ano,
            numeracao.inicio_da_faixa == int(pedido.numero_inicial),
            numeracao.fim_da_faixa == int(pedido.numero_final),
            NfeInutilizacao.simulada.is_(simulada),
            numeracao.inutilizacao_da_identidade(emitente=pedido.cnpj, ambiente=pedido.tp_amb),
        )
        .execution_options(populate_existing=True)
    )
    return linha


def _em_texto(faixas: list[tuple[int, int]]) -> str:
    return ", ".join(str(de) if de == ate else f"{de} a {ate}" for de, ate in faixas)


async def _exigir_sem_cruzamento(
    sessao: AsyncSession, tenant_id: uuid.UUID, pedido: Inutilizacao, *, simulada: bool
) -> None:
    """409 se a faixa nova cruza outra já inutilizada, em envio ou sem desfecho: a SEFAZ recusaria o pedido inteiro (256)."""
    inicial, final = int(pedido.numero_inicial), int(pedido.numero_final)

    async def cruzadas(situacao: ColumnElement[bool]) -> list[tuple[int, int]]:
        linhas = await sessao.execute(
            select(numeracao.inicio_da_faixa, numeracao.fim_da_faixa)
            .where(
                *_identidade(tenant_id, pedido).inutilizacoes(situacao),
                numeracao.inicio_da_faixa <= final,
                numeracao.fim_da_faixa >= inicial,
                NfeInutilizacao.simulada.is_(simulada),
            )
            .order_by(numeracao.inicio_da_faixa)
        )
        return [(de, ate) for de, ate in linhas]

    if em_envio := await cruzadas(numeracao.EM_INUTILIZACAO):
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                f"a faixa cruza outra com inutilização na rede ou sem resposta ({_em_texto(em_envio)}): nada foi enviado"
            ),
            proxima_acao=(
                "repita primeiro o pedido daquela faixa, igual ao que foi enviado, até o desfecho; depois peça só os números "
                "que faltarem"
            ),
        )
    if inutilizadas := await cruzadas(numeracao.INUTILIZADA):
        faltam = [
            (max(de, inicial), ate) for de, ate in lacunas(final, inutilizadas) if ate >= inicial
        ]
        raise ErroDeCliente(
            CodigoErro.NUMERO_EM_USO,
            detalhe=f"a faixa cruza outra já inutilizada ({_em_texto(inutilizadas)}): nada foi enviado",
            proxima_acao=(
                f"peça só os números que faltam: {_em_texto(faltam)}"
                if faltam
                else "nada a fazer: todos os números desta faixa já estão inutilizados"
            ),
            faltam=[{"inicio": de, "fim": ate} for de, ate in faltam],
        )


async def _exigir_sem_nota_em_aberto(
    sessao: AsyncSession, tenant_id: uuid.UUID, pedido: Inutilizacao, *, simulada: bool
) -> None:
    """409 se um número da faixa é de nota que está na rede ou ainda sem desfecho. A que tem linha de contingência é
    conferida por ela (`contingencia.exigir_numeros_livres`); a autorizada, pelo autorizador (241). A nota
    da simulação só barra o pedido da simulação, e a real, o real."""
    linha_simulada = contingencia_v2.simulada()
    await contingencia.exigir_numeros_livres(
        sessao,
        tenant_id=tenant_id,
        cnpj=pedido.cnpj,
        ambiente=pedido.tp_amb,
        modelo=pedido.modelo,
        serie=int(pedido.serie),
        numero_inicial=int(pedido.numero_inicial),
        numero_final=int(pedido.numero_final),
        da_origem=linha_simulada if simulada else ~linha_simulada,
    )
    em_contingencia = exists().where(
        DocumentoContingencia.tenant_id == FiscalDocument.tenant_id,
        DocumentoContingencia.fiscal_document_id == FiscalDocument.id,
    )
    aberta = (
        await sessao.execute(
            select(FiscalDocument.numero, FiscalDocument.chave)
            .where(
                *_identidade(tenant_id, pedido).documentos(),
                NUMERO.between(int(pedido.numero_inicial), int(pedido.numero_final)),
                SEM_PROTOCOLO,
                EM_ABERTO,
                SIMULADO if simulada else ~SIMULADO,
                or_(FiscalDocument.codigo_status.is_not(None), ~em_contingencia),
            )
            .order_by(NUMERO)
            .limit(1)
        )
    ).first()
    if aberta is not None:
        rota = "nfe" if pedido.modelo == "55" else "nfce"
        raise ErroDeCliente(
            CodigoErro.NUMERO_EM_USO,
            detalhe=(
                f"o número {aberta.numero} é da nota {aberta.chave}, ainda sem desfecho no autorizador: nada foi enviado"
            ),
            proxima_acao=(
                f"consulte a situação da nota (`POST /v1/{rota}/{aberta.chave}/reconciliar`, ou a reconsulta do `/v2`) e "
                "repita a inutilização se ela não existir lá"
            ),
        )


async def reservar_faixa(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    pedido: Inutilizacao,
    certificado: CertificadoA1,
    ja_enviada: bool = False,
    simulada: bool = False,
) -> Reserva:
    """Ocupa a faixa na transação de quem chama, que confirma antes de `transmitir`. Nada vai à rede.

    A faixa sem desfecho é tomada de novo, para repetir o pedido; com outro envio dela ainda na rede, é 409 retentável.
    `ja_enviada`: quem chama sabe de um envio anterior sem resposta, mesmo sem a linha (a versão anterior não a gravava).
    `simulada`: o pedido é da simulação, que não prova nada do real, nem o contrário."""
    assinado = assinar_inutilizacao(montar_inut_nfe(pedido), certificado)
    try:
        validar_inut_nfe(assinado)
    except ErroValidacaoNFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    await _travar_contador(sessao, tenant_id, pedido)
    linha = await _da_faixa(sessao, tenant_id, pedido, simulada=simulada)
    if linha is not None and linha.cstat is not None:
        if linha.cstat in CSTAT_INUTILIZADA:
            raise FaixaJaInutilizada(linha)
        # Gravada com 256 por uma versão anterior: não prova a faixa nem pedido igual na SEFAZ. Dá lugar ao pedido novo.
        await sessao.delete(linha)
        await sessao.flush()
        linha, ja_enviada = None, False
    agora = retorno_de_evento.agora()
    if linha is not None and linha.reservada_ate is not None and linha.reservada_ate > agora:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe="esta faixa já está sendo inutilizada por outra requisição; repita o pedido para ver o desfecho",
        )
    repetida = ja_enviada or linha is not None
    if not repetida:
        # A que já saiu tem de poder ser repetida: é a SEFAZ que dá o desfecho dela.
        await _exigir_sem_cruzamento(sessao, tenant_id, pedido, simulada=simulada)
    await _exigir_sem_nota_em_aberto(sessao, tenant_id, pedido, simulada=simulada)
    if linha is None:
        linha = _linha_nova(tenant_id, pedido, simulada=simulada)
        sessao.add(linha)
    linha.justificativa = pedido.justificativa
    linha.xml_pedido = assinado.decode("utf-8")
    linha.reservada_ate = agora + retorno_de_evento.RESERVA_DO_EVENTO
    await sessao.flush()
    return Reserva(pedido, assinado, linha.reservada_ate, repetida, simulada)


def _linha_nova(tenant_id: uuid.UUID, pedido: Inutilizacao, *, simulada: bool) -> NfeInutilizacao:
    return NfeInutilizacao(
        tenant_id=tenant_id,
        cuf=pedido.cuf,
        ano=pedido.ano,
        cnpj=pedido.cnpj,
        modelo=pedido.modelo,
        serie=pedido.serie,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
        justificativa=pedido.justificativa,
        simulada=simulada,
    )


async def _reler(
    sessao: AsyncSession, tenant_id: uuid.UUID, reserva: Reserva
) -> tuple[NfeInutilizacao | None, bool]:
    """A linha, com o contador travado, e se ela ainda é deste envio."""
    await _travar_contador(sessao, tenant_id, reserva.pedido)
    linha = await _da_faixa(sessao, tenant_id, reserva.pedido, simulada=reserva.simulada)
    return linha, linha is not None and linha.reservada_ate == reserva.ate


def erro_do_circuito_aberto(
    reserva: Reserva, espera_s: float, referencia: str | None = None
) -> ErroDeCliente:
    """O pedido não saiu. Se ele repete um envio sem resposta, esse envio ainda pode ter sido processado."""
    if reserva.repetida:
        return ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o envio anterior desta faixa ficou sem resposta, e a repetição não saiu: o autorizador está fora do ar. "
                f"Repita o pedido em {espera_s:.0f}s"
            ),
            pode_ter_sido_processada=True,
            referencia=referencia,
        )
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=f"circuito aberto; nada foi enviado. Tente em {espera_s:.0f}s",
        pode_ter_sido_processada=False,
        referencia=referencia,
    )


async def desistir(sessao: AsyncSession, tenant_id: uuid.UUID, reserva: Reserva) -> None:
    """Nada deste envio saiu: a faixa volta a ser o que era antes dele (com commit)."""
    linha, dona = await _reler(sessao, tenant_id, reserva)
    if linha is not None and dona:
        if reserva.repetida:
            linha.reservada_ate = None
        else:
            await sessao.delete(linha)
    await sessao.commit()


async def _sem_desfecho(sessao: AsyncSession, tenant_id: uuid.UUID, reserva: Reserva) -> None:
    """O pedido saiu e a resposta não prova nada: a faixa segue ocupada, livre para ser repetida (com commit)."""
    linha, dona = await _reler(sessao, tenant_id, reserva)
    if linha is not None and dona:
        linha.reservada_ate = None
    await sessao.commit()


async def transmitir(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    reserva: Reserva,
    url: str,
    transporte: TransporteSOAP,
) -> ResultadoInutilizacaoRegistrada:
    """Envia a faixa reservada e grava o desfecho (com commit). O erro de transporte e o de leitura da resposta sobem, com a
    faixa ainda ocupada."""
    pedido = reserva.pedido
    try:
        resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
            url=url, xml_fiscal=reserva.xml, servico=servicos_soap.NFE_INUTILIZACAO
        )
        resultado = interpretar_retorno(resposta.elemento)
        if resultado.cstat in (*CSTAT_INUTILIZADA, CSTAT_FAIXA_CRUZADA):
            _conferir_faixa(resposta.elemento, pedido, aceita=resultado.cstat == CSTAT_HOMOLOGADA)
    except Exception as exc:
        if retorno_de_evento.nada_saiu(exc):
            # O A1 não abriu para o mTLS, por exemplo: nenhuma conexão foi feita.
            await desistir(sessao, tenant_id, reserva)
        else:
            await _sem_desfecho(sessao, tenant_id, reserva)
        raise

    linha, dona = await _reler(sessao, tenant_id, reserva)
    if resultado.cstat not in CSTAT_INUTILIZADA:
        if linha is not None and linha.cstat is not None:
            # Outra requisição retomou a faixa e provou a inutilização antes desta resposta.
            await sessao.commit()
            raise FaixaJaInutilizada(linha)
        provada = not reserva.repetida or resultado.cstat in CSTAT_SEM_PEDIDO_IGUAL
        if linha is not None and not (dona and provada):
            if dona:
                linha.reservada_ate = None
            await sessao.commit()
            raise EnvioAnteriorSemDesfecho(
                f"cStat {resultado.cstat} {resultado.motivo or ''}".strip()
                + ": a recusa não diz se o envio anterior desta faixa foi registrado"
            )
        if linha is not None:
            await sessao.delete(linha)
        await sessao.commit()
        raise InutilizacaoRecusada(resultado.cstat, resultado.motivo)

    if linha is None:
        # Uma repetição recusada tinha devolvido a faixa: vale a prova que o autorizador mandou agora.
        linha = _linha_nova(tenant_id, pedido, simulada=reserva.simulada)
        linha.xml_pedido = reserva.xml.decode("utf-8")
        sessao.add(linha)
    if linha.cstat is None or resultado.cstat == CSTAT_HOMOLOGADA:
        linha.cstat, linha.motivo = resultado.cstat, resultado.motivo
        linha.protocolo = resultado.protocolo
        linha.proc_inutilizacao = (
            resultado.xml_retorno.decode("utf-8") if resultado.xml_retorno else None
        )
    linha.reservada_ate = None
    await sessao.commit()
    return ResultadoInutilizacaoRegistrada(
        id=linha.id,
        cuf=linha.cuf,
        ano=linha.ano,
        serie=linha.serie,
        numero_inicial=linha.numero_inicial,
        numero_final=linha.numero_final,
        cstat=linha.cstat,
        motivo=linha.motivo,
        protocolo=linha.protocolo,
    )


__all__ = [
    "EnvioAnteriorSemDesfecho",
    "FaixaJaInutilizada",
    "InutilizacaoRecusada",
    "Reserva",
    "ResultadoInutilizacaoRegistrada",
    "RetornoDeOutraFaixa",
    "desistir",
    "erro_do_circuito_aberto",
    "proxima_acao_da_recusa",
    "reservar_faixa",
    "transmitir",
]
