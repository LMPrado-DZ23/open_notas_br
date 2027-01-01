"""Registro de eventos do CT-e (57) e do CT-e OS (67): cancelamento (110111) e carta de correção (110110).

Os dois modelos usam o mesmo evento: o MOC CT-e 4.00 §3.7.1 define 110110 e 110111 para os modelos 57 e 67,
com o mesmo `eventoCTe`, o mesmo XSD e o mesmo serviço `CTeRecepcaoEventoV4`. O XML, a assinatura e o envio
estão em `app.cte.evento`; este módulo é o registro à prova de repetição, igual para os dois. O que muda de um
modelo para o outro cabe em `PerfilEvento` (tipo gravado, modelo da tabela de endpoints, rótulo das mensagens,
ação de auditoria e chave do circuito).

Regras, com a fonte de cada uma (MOC CT-e 4.00, Visão Geral):

1. **o documento tem de existir, estar autorizado e não estar cancelado no tenant** — a consulta é sempre por
   `tenant_id` + `chave` + tipo do perfil; outro tenant, ou o documento do outro modelo de mesma chave, não é
   achado;
2. **protocolo, CNPJ e ambiente vêm do documento gravado**; o ambiente do pedido, quando vem, só confirma;
3. **o certificado é do CNPJ base do emitente** (§6.2 e §6.4: "assinada com o certificado digital que tenha o
   CNPJ base do Emissor");
4. **sequência**: cancelamento só com `nSeqEvento = 1` (§6.2.1, regra O01) e carta de correção de 1 a 20
   (§6.4.1, O01). Rejeição não consome sequência. Tentativa pendente de mesmo conteúdo sai na mesma
   sequência; pendente de outro conteúdo é pulada (a duplicidade é por `cOrgao + tpEvento + chCTe +
   nSeqEvento`, §5 regra N16, e não há regra de continuidade);
5. **registrado é 135, 134 ou 136** (§5, retorno do evento) e **duplicidade é 631** (§5, N16). 631 só vale como
   aceite no cancelamento (evento único) ou quando repete tentativa pendente nossa de mesmo conteúdo; fora
   disso é 409 `EVENTO_SEQUENCIA_EM_USO` e a sequência fica marcada como ocupada;
6. **o mesmo evento repetido não é transmitido de novo**: cancelamento já aceito, ou carta de correção igual
   à última registrada, devolve o que está gravado sem chamar o autorizador;
7. **recusas que o MOC fixa e que dá para conferir aqui não vão ao autorizador**: documento cancelado não
   recebe evento (§6.2.1 O05 e §6.4.1 O06, rejeição 218) e cancelamento é vedado com carta de correção
   registrada (§6.2.1 O14, rejeição 523), em MDF-e autorizado (Q15, 528) ou com comprovante de entrega (Q16,
   862). O prazo de 168 h (O06) só avisa: o fisco pode liberá-lo por evento que este sistema não enxerga
   (`app.cte.cancelamento`, com o que é certo e o que só avisa);
8. **XML fora do XSD** levanta `ErroLeiauteEventoCTe` (a rota responde 422 `REGRA_LEIAUTE`), sem gravar e sem
   transmitir;
9. **a intenção é gravada antes do envio** e o retorno é conferido com o que foi enviado (ambiente, chave,
   tipo e sequência, só os que vierem). Registro grava o `procEventoCTe` validado no XSD;
10. **falha de transporte é 504 `AUTORIZADOR_INACESSIVEL`** (retentável, a tentativa fica pendente); SOAP Fault
    é tratado como a queda (504 `AUTORIZADOR_INACESSIVEL`, desfecho desconhecido); recusa do autorizador volta como resposta com
    `aceito = false`, sem retentativa.

`travar` e `executar` chegam por parâmetro: cada serviço (`app.cte.evento_servico`,
`app.cteos.evento_servico`) passa os seus, e os testes que trocam um deles no módulo do serviço continuam
valendo.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contingencia import cte as contingencia_cte
from app.contrato_v2.simulador_transporte import URL_SIMULADOR
from app.core import auditoria, xml_seguro
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, registro_padrao
from app.core.retorno_de_evento import (
    Duvida,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    sem_os_de_outra_origem,
    transmitir,
    travar_linhas_do_evento,
)
from app.core.transmissao import exigir_producao_habilitada, modelo_do_codigo
from app.core.ufs import sigla_de
from app.cte import NS, cancelamento, eventos_prestacao
from app.cte import evento as construtor
from app.cte.evento import Correcao, ErroEventoCTe
from app.cte.evento_retorno import (
    CSTAT_DUPLICADO,
    CSTAT_OCUPA_SEQUENCIA,
    CSTAT_REGISTRADO,
    ResultadoEventoCTe,
    interpretar_retorno,
    montar_proc,
    validar_proc,
)
from app.db.models.documento_recebido import EventoRecebido
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
)
from app.nfe.validacao import ErroValidacaoNFe
from app.tributario.aviso_total_dfe import AvisoOut
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

#: Linha de evento gravada: do documento emitido (`nfe_eventos`) ou do recebido (`eventos_recebido`), com as
#: mesmas colunas do registro.
EventoGravado = NfeEvento | EventoRecebido
#: Maior `nSeqEvento` permitido por tipo: §6.2.1 O01 (=1) e §6.4.1 O01 (1-20), mais os da prestação
#: (`app.cte.eventos_prestacao.SEQUENCIA_MAXIMA`, cada um com a sua fonte).
SEQUENCIA_MAXIMA = {
    construtor.TIPO_CANCELAMENTO: 1,
    construtor.TIPO_CARTA_CORRECAO: 20,
    **eventos_prestacao.SEQUENCIA_MAXIMA,
    #: Confirmação do serviço do MDF-e (110117), registrada pelo contratante: MOC MDF-e 3.00b §6.6.1 K01 (1 a 99).
    "110117": 99,
}

Travar = Callable[[AsyncSession, Any, str], Awaitable[None]]
Executar = Callable[..., Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class PerfilEvento:
    """O que muda entre o CT-e 57 e o CT-e OS 67. O resto do registro é comum."""

    #: `tipo_documento` gravado em `FiscalDocument` (`cte` ou `cteos`).
    tipo_documento: str
    #: `modelo` da tabela `webservices_sefaz`.
    modelo: str
    #: Nome do documento nas mensagens ("CT-e", "CT-e OS").
    rotulo: str
    acao_auditoria: str
    #: Sufixo da chave do circuito por UF.
    circuito: str
    #: O que este repositório grava em `codigo_status` de documento autorizado: o `cStat` da emissão ou o
    #: rótulo da reconciliação por consulta (`app.transportes.reconciliacao`).
    status_autorizado: frozenset[str]


@dataclass(frozen=True, slots=True)
class Cancelamento:
    justificativa: str


@dataclass(frozen=True, slots=True)
class CartaCorrecao:
    correcoes: tuple[Correcao, ...]


@dataclass(frozen=True, slots=True)
class LeituraCTe:
    """O que o registro lê do CT-e gravado para montar e conferir um evento da prestação."""

    chave: str
    cnpj: str
    protocolo: str
    #: `tpAmb` do CT-e gravado (`1` ou `2`), o do evento.
    ambiente: str
    #: Raiz do XML assinado do documento (`CTe`), para as conferências de conteúdo.
    raiz: etree._Element
    #: Nome do documento nas mensagens ("CT-e", "CT-e OS").
    rotulo: str

    @property
    def emissao(self) -> datetime:
        """`ide/dhEmi` do CT-e, com fuso. Só os eventos que comparam datas a leem."""
        texto = (self.raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}dhEmi") or "").strip()
        try:
            emissao = datetime.fromisoformat(texto)
            if emissao.tzinfo is None:
                raise ValueError("sem fuso")
        except ValueError as exc:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"{self.rotulo} gravado sem data de emissão com fuso (infCte/ide/dhEmi)",
            ) from exc
        return emissao


@dataclass(frozen=True, slots=True)
class Prestacao:
    """Evento da prestação (`app.cte.eventos_prestacao`) que passa pelo mesmo registro do cancelamento.

    A montagem do XML e as recusas que o MOC fixa e que dá para conferir sem o autorizador chegam por aqui; o
    registro continua único (intenção antes do envio, prova, repetição, retomada).
    """

    tipo: str
    #: Nome do evento nas mensagens ("comprovante de entrega").
    nome: str
    montar: Callable[[LeituraCTe, int], bytes]
    #: Recusas locais, sobre o CT-e e sobre os eventos já gravados dele (todos os tipos, em ordem).
    verificar: Callable[[LeituraCTe, list[NfeEvento]], None]
    #: Protocolos de evento deste tipo já cancelados por evento próprio registrado: não contam como ativos.
    revogados: Callable[[list[NfeEvento]], frozenset[str]] = lambda _eventos: frozenset()


Pedido = Cancelamento | CartaCorrecao | Prestacao


@dataclass(frozen=True, slots=True)
class EventoRegistrado:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    #: Há `procEventoCTe` gravado (evento + retorno de registro). Aceite por 631 não tem.
    comprovado: bool
    #: Recusa da repetição de tentativa sem resposta: não diz se a anterior foi registrada, e a linha segue pendente.
    desfecho_pendente: bool = False
    #: Só no cancelamento que vai ao autorizador (`app.cte.cancelamento`): não impedem o envio.
    avisos: tuple[AvisoOut, ...] = ()


def _tipo(pedido: Pedido) -> str:
    if isinstance(pedido, Prestacao):
        return pedido.tipo
    if isinstance(pedido, Cancelamento):
        return construtor.TIPO_CANCELAMENTO
    return construtor.TIPO_CARTA_CORRECAO


async def _documento(
    db: AsyncSession, *, perfil: PerfilEvento, tenant_id, chave: str
) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == perfil.tipo_documento,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"{perfil.rotulo} {chave} não encontrado para este tenant",
        )
    return documento


def _ambiente(
    documento: FiscalDocument, pedido: str | None, *, perfil: PerfilEvento
) -> AmbienteFiscal:
    """Ambiente do documento gravado; o do pedido, se vier, tem de ser o mesmo."""
    ambiente = AmbienteFiscal(documento.ambiente)
    if pedido is not None and AmbienteFiscal(pedido) is not ambiente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"ambiente do pedido ({pedido}) diverge do {perfil.rotulo} gravado ({ambiente.value}): "
                f"o evento vai ao ambiente em que o {perfil.rotulo} foi autorizado"
            ),
        )
    return ambiente


def _exigir_autorizado(documento: FiscalDocument, *, perfil: PerfilEvento) -> None:
    """Sem protocolo e status de autorização gravados não há sobre o que registrar evento."""
    if not documento.protocolo or documento.codigo_status not in perfil.status_autorizado:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o {perfil.rotulo} não está autorizado (status gravado: "
                f"{documento.codigo_status or 'nenhum'}, protocolo: {documento.protocolo or 'nenhum'}): "
                "não recebe eventos"
            ),
            proxima_acao=(
                f"consulte a situação do {perfil.rotulo} em GET /v1/transportes/consulta antes do evento"
            ),
        )


def _exigir_vivo(
    documento: FiscalDocument, *, perfil: PerfilEvento, tipo: str, anteriores: list[NfeEvento]
) -> None:
    """Recusa, sem chamar o autorizador, o que o MOC rejeita e este sistema consegue conferir."""
    if documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o {perfil.rotulo} está cancelado: o autorizador recusa novos eventos com 218 (MOC CT-e "
                "4.00 §6.2.1 O05 e §6.4.1 O06); nada foi enviado"
            ),
        )
    if tipo == construtor.TIPO_CANCELAMENTO and any(
        item.tipo_evento == construtor.TIPO_CARTA_CORRECAO and item.cstat in CSTAT_REGISTRADO
        for item in anteriores
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o {perfil.rotulo} tem carta de correção registrada: o autorizador veda o cancelamento "
                "com 523 (MOC CT-e 4.00 §6.2.1 O14); nada foi enviado"
            ),
        )


def _raiz_do_documento(documento: FiscalDocument, *, perfil: PerfilEvento) -> etree._Element:
    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o {perfil.rotulo} gravado não tem XML assinado: não é possível identificar o emitente"
            ),
        )
    try:
        return xml_seguro.ler_xml_externo(documento.xml_assinado.encode("utf-8"))
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd) as exc:
        # XML gravado ilegível (corrompido, só espaço, com DOCTYPE): é erro do catálogo, não 500.
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o XML assinado gravado do {perfil.rotulo} não é legível ({exc}): "
                "não é possível identificar o emitente"
            ),
        ) from exc


def _cnpj_do_documento(raiz: etree._Element, *, perfil: PerfilEvento) -> str:
    """CNPJ do emitente, do XML assinado do próprio documento (a linha do documento não o guarda).

    Ler de lá é melhor que aceitar o CNPJ no corpo da requisição: o evento tem de sair em nome de quem emitiu.
    """
    cnpj = (raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}emit/{{{NS}}}CNPJ") or "").strip()
    if not cnpj:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"{perfil.rotulo} gravado sem CNPJ do emitente no XML (infCte/emit/CNPJ)",
        )
    return cnpj


def _exigir_certificado_do_emitente(
    certificado, cnpj_emitente: str, *, perfil: PerfilEvento
) -> None:
    do_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    if not mesma_raiz(do_certificado, cnpj_emitente):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"o evento do {perfil.rotulo} é assinado com certificado do CNPJ base do emitente (MOC "
                f"CT-e 4.00 §6.2 e §6.4): certificado {do_certificado or 'sem CNPJ'}, emitente "
                f"{cnpj_emitente}"
            ),
        )


async def url_evento(
    db: AsyncSession, *, perfil: PerfilEvento, uf: str, ambiente: AmbienteFiscal
) -> str:
    """URL do `CTeRecepcaoEventoV4` na tabela oficial, por modelo, UF e ambiente; nunca um literal."""
    sigla = uf.upper()
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == perfil.modelo,
            WebserviceSefaz.uf == sigla,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de evento de {perfil.rotulo} para {sigla} no ambiente {ambiente.value}",
        )
    return url


def _confere_com_o_enviado(
    resultado: ResultadoEventoCTe, *, ambiente: str, chave: str, tipo: str, sequencia: int
) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa `chCTe`, `tpEvento` e `nSeqEvento` opcionais: o retorno sem eles é válido no XSD, mas não
    diz de qual documento nem de qual evento fala, e não prova o registro. Faltando ou divergindo um deles num
    retorno de aceite, a tentativa fica pendente (o mesmo desfecho da queda de rede) e quem fecha é a consulta
    ou a repetição. Retorno de rejeição não passa por aqui: pode vir sem os campos e continua rejeição.
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo_evento == tipo
        and resultado.sequencia == str(sequencia)
    )


def resposta_do_evento(
    evento: EventoGravado, *, chave: str, aceito: bool, duplicado: bool
) -> EventoRegistrado:
    return EventoRegistrado(
        chave=chave,
        tipo_evento=evento.tipo_evento,
        sequencia=evento.sequencia,
        cstat=evento.cstat or "",
        motivo=evento.motivo,
        protocolo=evento.protocolo_evento,
        aceito=aceito,
        duplicado=duplicado,
        comprovado=evento.proc_evento is not None,
    )


def _repete(evento: EventoGravado, detalhe: bytes) -> bool:
    return construtor.detalhe_canonico(evento.xml_evento or "") == detalhe


def proxima_sequencia(
    *, perfil: PerfilEvento, tipo: str, anteriores: Sequence[EventoGravado], detalhe: bytes
) -> tuple[int, EventoGravado | None]:
    """Sequência do pedido e a tentativa pendente de mesmo conteúdo que ele repete, se houver."""
    pendentes = [item for item in anteriores if item.cstat is None]
    repetida = next((item for item in pendentes if _repete(item, detalhe)), None)
    if repetida is not None:
        return repetida.sequencia, repetida
    if tipo == construtor.TIPO_CANCELAMENTO:
        return 1, None
    ocupadas = [item for item in anteriores if item.cstat in CSTAT_OCUPA_SEQUENCIA]
    sequencia = max((item.sequencia for item in ocupadas + pendentes), default=0) + 1
    if sequencia > SEQUENCIA_MAXIMA[tipo]:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o evento {tipo} deste {perfil.rotulo} chegou a {SEQUENCIA_MAXIMA[tipo]} sequências, "
                "o máximo do MOC CT-e 4.00 (regra O01 do evento, rejeição 636)"
            ),
        )
    return sequencia, None


def ja_registrado(
    tipo: str, anteriores: Sequence[EventoGravado], detalhe: bytes, *, revogados: frozenset[str]
) -> EventoGravado | None:
    """Evento igual já aceito: o cancelamento (único) ou o evento igual ao último registrado e ainda ativo.

    O 631 de tentativa nossa conta como registrado: o evento está no autorizador, sem a prova. O de outra origem fica
    gravado sem XML e nunca repete o pedido.

    Evento revogado por cancelamento próprio (comprovante e insucesso de entrega) não conta: pedir o mesmo
    conteúdo depois do cancelamento é um evento novo, e devolver o revogado como aceito seria dar por vigente
    o que o autorizador já anulou.
    """
    ocupadas = [item for item in anteriores if item.cstat in CSTAT_OCUPA_SEQUENCIA]
    if tipo == construtor.TIPO_CANCELAMENTO:
        return ocupadas[-1] if ocupadas else None
    registradas = [
        item
        for item in ocupadas
        if item.cstat in CSTAT_REGISTRADO | (CSTAT_DUPLICADO if item.xml_evento else frozenset())
        and item.protocolo_evento not in revogados
    ]
    if registradas and _repete(registradas[-1], detalhe):
        return registradas[-1]
    return None


async def ultimo_registrado(
    db: AsyncSession,
    *,
    perfil: PerfilEvento,
    tenant_id: Any,
    chave: str,
    tipo: str,
    ambiente: str | None,
    repete: Callable[[str], bool],
) -> EventoRegistrado | None:
    """O último evento registrado do `tipo` neste documento, quando `repete` reconhece o XML dele.

    É a repetição do evento que o motor não monta mais (110170): devolve o gravado, sem transmitir."""
    evento = await db.scalar(
        select(NfeEvento)
        .join(FiscalDocument, FiscalDocument.id == NfeEvento.fiscal_document_id)
        .where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == perfil.tipo_documento,
            FiscalDocument.ambiente == (ambiente or FiscalDocument.ambiente),
            NfeEvento.tipo_evento == tipo,
            NfeEvento.cstat.in_(CSTAT_REGISTRADO),
        )
        .order_by(NfeEvento.sequencia.desc())
        .limit(1)
    )
    if evento is None or not repete(evento.xml_evento or ""):
        return None
    return resposta_do_evento(evento, chave=chave, aceito=True, duplicado=True)


def _montar(pedido: Pedido, leitura: LeituraCTe, n_seq: int) -> bytes:
    chave, cnpj, protocolo, ambiente = (
        leitura.chave,
        leitura.cnpj,
        leitura.protocolo,
        leitura.ambiente,
    )
    if isinstance(pedido, Prestacao):
        return pedido.montar(leitura, n_seq)
    if isinstance(pedido, Cancelamento):
        return construtor.montar_cancelamento(
            chave=chave,
            cnpj=cnpj,
            protocolo=protocolo,
            justificativa=pedido.justificativa,
            n_seq=n_seq,
            ambiente=ambiente,
        )
    return construtor.montar_carta_correcao(
        chave=chave, cnpj=cnpj, correcoes=pedido.correcoes, n_seq=n_seq, ambiente=ambiente
    )


async def _anteriores(db: AsyncSession, documento_id) -> list[NfeEvento]:
    return list(
        (
            await db.execute(
                select(NfeEvento)
                .where(NfeEvento.fiscal_document_id == documento_id)
                .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )


async def enviar_evento(
    *,
    transporte: TransporteSOAP,
    executar: Executar,
    circuito: str,
    autorizador: str,
    url: str,
    assinado: bytes,
) -> RespostaSefaz:
    async def chamada() -> RespostaSefaz:
        return await construtor.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=assinado
        )

    return await pelo_circuito(executar, circuito, autorizador, chamada)


async def pelo_circuito(
    executar: Executar,
    circuito: str,
    autorizador: str,
    chamada: Callable[[], Awaitable[RespostaSefaz]],
) -> RespostaSefaz:
    """Envia o evento assinado pelo circuito do autorizador; cada falha vira o erro de cliente certo."""
    try:
        return await executar(
            registro_padrao, circuito, chamada, erros_transitorios=(ErroTransporte,)
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {autorizador}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o evento ficou de fora; ele fica sem desfecho até a consulta.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o autorizador não respondeu ({exc}); a tentativa ficou gravada com desfecho desconhecido. "
                "Repita o MESMO pedido para conferir o desfecho"
            ),
            pode_ter_sido_processada=True,
        ) from exc


def ler_desfecho(
    resposta: RespostaSefaz,
    *,
    assinado: bytes,
    ambiente: str,
    chave: str,
    tipo: str,
    sequencia: int,
) -> tuple[ResultadoEventoCTe, bytes | None]:
    """Lê o retorno e só devolve prova de registro (`procEventoCTe` no XSD) quando ele fala deste evento."""
    try:
        resultado = interpretar_retorno(resposta.elemento)
        if not resultado.cstat:
            # `cStat` é obrigatório no `TRetEvento`: sem ele não há desfecho a gravar.
            raise ErroValidacaoNFe("retEventoCTe sem cStat")
    except ErroValidacaoNFe as exc:
        raise RetornoSemProva(
            detalhe=f"resposta do autorizador ilegível ({exc}); o desfecho do evento é desconhecido",
            elemento=resposta.elemento,
        ) from exc
    if (resultado.registrado or resultado.duplicado) and not _confere_com_o_enviado(
        resultado, ambiente=ambiente, chave=chave, tipo=tipo, sequencia=sequencia
    ):
        raise RetornoSemProva(
            detalhe=(
                f"o autorizador respondeu {resultado.cstat}, mas o retorno não corresponde ao evento "
                "enviado (ambiente, chave, tipo e sequência têm de vir e bater): o desfecho não será "
                "gravado como aceite, o retorno fica guardado na tentativa pendente"
            ),
            elemento=resposta.elemento,
        )
    proc: bytes | None = None
    if resultado.registrado:
        proc = montar_proc(assinado, resposta.elemento)
        try:
            validar_proc(proc)
        except ErroValidacaoNFe as exc:
            raise RetornoSemProva(
                detalhe=(
                    f"o autorizador respondeu {resultado.cstat}, mas o procEventoCTe não passa no XSD ({exc}): "
                    "sem prova, o desfecho não será gravado como aceite; o retorno fica guardado na "
                    "tentativa pendente"
                ),
                elemento=resposta.elemento,
            ) from exc
    return resultado, proc


async def registrar(
    db: AsyncSession,
    *,
    perfil: PerfilEvento,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ambiente: str | None,
    travar: Travar,
    executar: Executar,
    ao_reservar: Callable[[NfeEvento], None] | None = None,
    simulado: bool = False,
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoCTe`).

    `ao_reservar` recebe a linha da intenção na transação que a confirma, antes da rede. `simulado` (ambiente
    `simulacao` do v2) troca o endereço e o circuito, e mais nada.
    """
    tipo = _tipo(pedido)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    documento = await _documento(db, perfil=perfil, tenant_id=tenant_id, chave=chave)
    documento_id = documento.id
    ambiente_fiscal = _ambiente(documento, ambiente, perfil=perfil)
    tp_amb_evento = tp_amb(ambiente_fiscal)
    raiz = _raiz_do_documento(documento, perfil=perfil)
    cnpj = _cnpj_do_documento(raiz, perfil=perfil)
    leitura = LeituraCTe(
        chave=chave,
        cnpj=cnpj,
        protocolo=documento.protocolo or "",
        ambiente=tp_amb_evento,
        raiz=raiz,
        rotulo=perfil.rotulo,
    )

    def montar(n_seq: int) -> bytes:
        try:
            return _montar(pedido, leitura, n_seq)
        except ErroEventoCTe as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    _exigir_autorizado(documento, perfil=perfil)
    trava = f"evento:{perfil.tipo_documento}:{chave}:{tipo}"
    await travar(db, tenant_id, trava)
    anteriores = await _anteriores(db, documento_id)
    do_tipo = [item for item in anteriores if item.tipo_evento == tipo]
    # O detalhe não depende da sequência: identifica o pedido entre tentativas.
    detalhe = construtor.detalhe_canonico(montar(1))

    revogados = pedido.revogados(anteriores) if isinstance(pedido, Prestacao) else frozenset()
    proprios = await sem_os_de_outra_origem(db, do_tipo, chave=chave)
    gravado = ja_registrado(tipo, proprios, detalhe, revogados=revogados)
    if gravado is not None:
        # Já existe no autorizador: devolve o que está gravado, sem transmitir de novo.
        return resposta_do_evento(gravado, chave=chave, aceito=True, duplicado=True)
    # Produção (E9) depois da repetição, que só devolve o gravado, e antes do certificado e da rede.
    exigir_producao_habilitada(
        tenant, modelo=modelo_do_codigo(perfil.modelo), ambiente=ambiente_fiscal
    )
    _exigir_vivo(documento, perfil=perfil, tipo=tipo, anteriores=anteriores)
    if isinstance(pedido, Prestacao):
        pedido.verificar(leitura, anteriores)
    avisos: tuple[AvisoOut, ...] = ()
    if tipo == construtor.TIPO_CANCELAMENTO:
        avisos = await cancelamento.conferir(
            db,
            documento=documento,
            rotulo=perfil.rotulo,
            eventos=anteriores,
            pendente=any(pode_estar_registrado(item) for item in do_tipo),
            # Só o `/v2` liga o pedido à linha do evento: é por aí que a próxima ação sai no contrato certo.
            contrato_v2=ao_reservar is not None,
            simulado=simulado,
        )

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    _exigir_certificado_do_emitente(certificado, cnpj, perfil=perfil)

    sequencia, _repetida = proxima_sequencia(
        perfil=perfil, tipo=tipo, anteriores=do_tipo, detalhe=detalhe
    )
    # Fora do XSD, `assinar` levanta `ErroLeiauteEventoCTe` (a rota responde `REGRA_LEIAUTE`): nada foi
    # gravado nem transmitido até aqui.
    assinado = construtor.assinar(montar(sequencia), certificado)

    # A chave começa pelo cUF (código IBGE); a tabela de endpoints é por sigla.
    uf = sigla_de(chave[:2])
    # O cancelamento do que a SVC autorizou vai à SVC; os outros eventos ela recusa (MOC CT-e 4.00, N09, 530).
    svc = contingencia_cte.svc_da_chave(chave) if tipo == construtor.TIPO_CANCELAMENTO else None
    autorizador = svc or uf
    if simulado:
        url = URL_SIMULADOR
    elif svc is None:
        url = await url_evento(db, perfil=perfil, uf=uf, ambiente=ambiente_fiscal)
    else:
        url = await contingencia_cte.url_da_svc(
            db,
            svc=svc,
            modelo=perfil.modelo,
            ambiente=tp_amb(ambiente_fiscal),
            servico=ServicoSefaz.CTE_RECEPCAO_EVENTO,
        )

    # Intenção antes do envio. Linha pendente que já existe não é tocada: o XML dela é o da tentativa que pode
    # estar no autorizador, e só um desfecho conhecido a substitui. Linha recusada é reaproveitada.
    registro = next((item for item in do_tipo if item.sequencia == sequencia), None)
    exigir_sem_reserva_vigente(registro)
    nova = registro is None
    # Tentativa anterior nossa nesta sequência, sem resposta: pode estar registrada.
    duvida = Duvida(pode_estar_registrado(registro))
    recusada: dict[str, Any] | None = None
    await travar_linhas_do_evento(db, documento_id)
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento_id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
    elif not duvida.existe:
        recusada = foto_do_desfecho(registro)
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
    dono = reservar(registro)
    if ao_reservar is not None:
        await db.flush()
        ao_reservar(registro)
    await db.commit()

    # O commit soltou a trava e ela NÃO é retomada antes do envio: nada fica travado durante a rede. A tentativa
    # fica reservada (`reservado_ate`); a trava volta depois da resposta, com a linha relida.
    async def enviar() -> tuple[ResultadoEventoCTe, bytes | None]:
        resposta = await enviar_evento(
            transporte=transporte,
            executar=executar,
            circuito=f"simulador:{perfil.circuito}"
            if simulado
            else chave_sefaz(
                autorizador, perfil.circuito, ambiente=ambiente_fiscal, modelo=perfil.modelo
            ),
            autorizador=autorizador,
            url=url,
            assinado=assinado,
        )
        return ler_desfecho(
            resposta,
            assinado=assinado,
            ambiente=tp_amb_evento,
            chave=chave,
            tipo=tipo,
            sequencia=sequencia,
        )

    resultado, proc = await transmitir(
        db,
        registro,
        retomar_trava=lambda: travar(db, tenant_id, trava),
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    async with concluindo(db, registro, lambda: travar(db, tenant_id, trava), dono):
        registrado = resultado.registrado
        duplicado = resultado.duplicado

        aceito = registrado or (
            duplicado and (tipo == construtor.TIPO_CANCELAMENTO or duvida.existe)
        )
        # A recusa de uma nova tentativa não diz se a anterior, sem resposta, foi registrada: a linha segue pendente.
        em_duvida = duvida.existe and not aceito
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = proc.decode("utf-8") if proc is not None else None
            if not duplicado:
                # Registro ou rejeição: a resposta é sobre o XML enviado agora. No 631 fica o da tentativa pendente.
                registro.xml_evento = assinado.decode("utf-8")
            elif not aceito:
                # O evento desta sequência é de outra origem: o conteúdo dele não é o que este pedido enviou.
                registro.xml_evento = None
        # O 631 não diz qual autorização o cancelamento de lá cita: só o evento registrado agora, ou o que a consulta lista
        # com o `nProt` desta (`app.transportes.eventos_da_consulta`), cancela o documento.
        if registrado and tipo == construtor.TIPO_CANCELAMENTO:
            documento.cancelado_em = datetime.now(UTC)

        await auditoria.registrar(
            db,
            acao=perfil.acao_auditoria,
            recurso_tipo=perfil.tipo_documento,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": tipo,
                "sequencia": sequencia,
                "cstat": resultado.cstat,
                "aceito": aceito,
            },
        )
        await db.commit()

    if duplicado and not aceito:
        raise ErroDeCliente(
            CodigoErro.EVENTO_SEQUENCIA_EM_USO,
            detalhe=(
                f"o autorizador acusou duplicidade na sequência {sequencia} do evento {tipo}, e não há "
                "tentativa pendente deste sistema com o mesmo conteúdo: o evento deste pedido NÃO foi "
                "registrado; o próximo pedido sai na sequência seguinte"
            ),
        )

    resposta = replace(
        resposta_do_evento(registro, chave=chave, aceito=aceito, duplicado=duplicado), avisos=avisos
    )
    if em_duvida:
        return replace(
            resposta, cstat=resultado.cstat, motivo=resultado.motivo, desfecho_pendente=True
        )
    return resposta


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_OCUPA_SEQUENCIA",
    "CSTAT_REGISTRADO",
    "SEQUENCIA_MAXIMA",
    "Cancelamento",
    "CartaCorrecao",
    "EventoGravado",
    "EventoRegistrado",
    "LeituraCTe",
    "Pedido",
    "PerfilEvento",
    "Prestacao",
    "enviar_evento",
    "ja_registrado",
    "ler_desfecho",
    "proxima_sequencia",
    "registrar",
    "resposta_do_evento",
    "url_evento",
]
