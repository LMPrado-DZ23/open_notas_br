"""Eventos do CT-e OS (modelo 67): cancelamento (110111) e carta de correção (110110).

O XML do evento, a assinatura, os dois XSD e o envio são os do CT-e 57 (`app.cte.evento`): o MOC CT-e 4.00
§3.7.1 define os dois eventos para os modelos 57 e 67, com o mesmo `eventoCTe` e o mesmo serviço
`CTeRecepcaoEventoV4`. O que este módulo acrescenta é o que o CT-e OS exige e o registro à prova de repetição.

Regras, com a fonte de cada uma (MOC CT-e 4.00, Visão Geral):

1. **o CT-e OS tem de existir, estar autorizado e não estar cancelado no tenant** — a consulta é sempre por
   `tenant_id` + `chave` + tipo `cteos`; outro tenant, ou um CT-e 57 de mesma chave, não é achado;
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
7. **recusas que o MOC fixa e que dá para conferir aqui não vão ao autorizador**: CT-e OS cancelado não
   recebe evento (§6.2.1 O05 e §6.4.1 O06, rejeição 218) e cancelamento é vedado com carta de correção
   registrada (§6.2.1 O14, rejeição 523). Prazo de cancelamento (O06, 168 h) **não** é conferido aqui: o fisco
   pode liberá-lo por evento próprio que este sistema não enxerga;
8. **XML fora do XSD** é 422 `REGRA_LEIAUTE`, sem gravar e sem transmitir;
9. **a intenção é gravada antes do envio** e o retorno é conferido com o que foi enviado (ambiente, chave,
   tipo e sequência, só os que vierem). Registro grava o `procEventoCTe` validado no XSD;
10. **falha de transporte é 504 `AUTORIZADOR_INACESSIVEL`** (retentável, a tentativa fica pendente); SOAP Fault é
    502 `AUTORIZADOR_RECUSOU` (não retentável); recusa
    do autorizador volta como resposta com `aceito = false`, sem retentativa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import sigla_de
from app.cte import evento as construtor
from app.cte.evento import Correcao, ErroEventoCTe
from app.cte.evento_retorno import (
    ResultadoEventoCTe,
    interpretar_retorno,
    montar_proc,
    validar_proc,
)
from app.cteos import MODELO, NS
from app.cteos.autorizacao import CSTAT_AUTORIZADA
from app.db.models.enums import AmbienteFiscal, TipoDocumento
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

TIPO_DOCUMENTO = TipoDocumento.CTE_OS.value
#: MOC 4.00 §5 (campos obrigatórios "no caso de homologação do evento cStat=135, 134 ou cStat=136").
CSTAT_REGISTRADO = frozenset({"135", "134", "136"})
#: MOC 4.00 §5, regra N16: "Rejeição: Duplicidade de evento".
CSTAT_DUPLICADO = frozenset({"631"})
CSTAT_OCUPA_SEQUENCIA = CSTAT_REGISTRADO | CSTAT_DUPLICADO
#: O que este repositório grava em `codigo_status` de CT-e OS autorizado: o `cStat` da emissão ou o rótulo da
#: reconciliação por consulta (`app.transportes.reconciliacao`).
STATUS_AUTORIZADO = frozenset(CSTAT_AUTORIZADA) | {"AUTORIZADA"}
#: Maior `nSeqEvento` permitido por tipo: §6.2.1 O01 (=1) e §6.4.1 O01 (1-20).
SEQUENCIA_MAXIMA = {construtor.TIPO_CANCELAMENTO: 1, construtor.TIPO_CARTA_CORRECAO: 20}


@dataclass(frozen=True, slots=True)
class Cancelamento:
    justificativa: str


@dataclass(frozen=True, slots=True)
class CartaCorrecao:
    correcoes: tuple[Correcao, ...]


Pedido = Cancelamento | CartaCorrecao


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


def _tipo(pedido: Pedido) -> str:
    if isinstance(pedido, Cancelamento):
        return construtor.TIPO_CANCELAMENTO
    return construtor.TIPO_CARTA_CORRECAO


async def _documento(db: AsyncSession, *, tenant_id, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TIPO_DOCUMENTO,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"CT-e OS {chave} não encontrado para este tenant",
        )
    return documento


def _ambiente(documento: FiscalDocument, pedido: str | None) -> AmbienteFiscal:
    """Ambiente do CT-e OS gravado; o do pedido, se vier, tem de ser o mesmo."""
    ambiente = AmbienteFiscal(documento.ambiente)
    if pedido is not None and AmbienteFiscal(pedido) is not ambiente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"ambiente do pedido ({pedido}) diverge do CT-e OS gravado ({ambiente.value}): "
                "o evento vai ao ambiente em que o CT-e OS foi autorizado"
            ),
        )
    return ambiente


def _exigir_autorizado(documento: FiscalDocument) -> None:
    """Sem protocolo e status de autorização gravados não há sobre o que registrar evento."""
    if not documento.protocolo or documento.codigo_status not in STATUS_AUTORIZADO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o CT-e OS não está autorizado (status gravado: "
                f"{documento.codigo_status or 'nenhum'}, protocolo: {documento.protocolo or 'nenhum'}): "
                "não recebe eventos"
            ),
            proxima_acao="consulte a situação do CT-e OS em GET /v1/transportes/consulta antes do evento",
        )


def _exigir_vivo(documento: FiscalDocument, *, tipo: str, anteriores: list[NfeEvento]) -> None:
    """Recusa, sem chamar o autorizador, o que o MOC rejeita e este sistema consegue conferir."""
    if documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o CT-e OS está cancelado: o autorizador recusa novos eventos com 218 (MOC CT-e 4.00 "
                "§6.2.1 O05 e §6.4.1 O06); nada foi enviado"
            ),
        )
    if tipo == construtor.TIPO_CANCELAMENTO and any(
        item.tipo_evento == construtor.TIPO_CARTA_CORRECAO and item.cstat in CSTAT_REGISTRADO
        for item in anteriores
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o CT-e OS tem carta de correção registrada: o autorizador veda o cancelamento com 523 "
                "(MOC CT-e 4.00 §6.2.1 O14); nada foi enviado"
            ),
        )


def _cnpj_do_documento(documento: FiscalDocument) -> str:
    """CNPJ do emitente, do XML assinado do próprio CT-e OS (a linha do documento não o guarda)."""
    raiz = etree.fromstring((documento.xml_assinado or "").encode("utf-8"))
    return (raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}emit/{{{NS}}}CNPJ") or "").strip()


def _exigir_certificado_do_emitente(certificado, cnpj_emitente: str) -> None:
    do_certificado = re.sub(r"[^0-9A-Z]", "", (getattr(certificado, "cnpj", None) or "").upper())
    if do_certificado[:8] != cnpj_emitente[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                "o evento do CT-e OS é assinado com certificado do CNPJ base do emitente (MOC CT-e 4.00 "
                f"§6.2 e §6.4): certificado {do_certificado or 'sem CNPJ'}, emitente {cnpj_emitente}"
            ),
        )


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == str(MODELO),
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de evento de CT-e OS para {uf} no ambiente {ambiente.value}",
        )
    return url


def _confere_com_o_enviado(
    resultado: ResultadoEventoCTe, *, ambiente: str, chave: str, tipo: str, sequencia: int
) -> bool:
    """O retorno fala deste evento? `chCTe`, `tpEvento` e `nSeqEvento` são opcionais no `TRetEvento`."""
    numero = resultado.sequencia
    return (
        resultado.ambiente in (None, ambiente)
        and resultado.chave in (None, chave)
        and resultado.tipo_evento in (None, tipo)
        and (numero is None or (numero.isdigit() and int(numero) == sequencia))
    )


def _resposta(evento: NfeEvento, *, chave: str, aceito: bool, duplicado: bool) -> EventoRegistrado:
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


def _repete(evento: NfeEvento, detalhe: bytes) -> bool:
    return construtor.detalhe_canonico(evento.xml_evento or "") == detalhe


def _sequencia(
    *, tipo: str, anteriores: list[NfeEvento], detalhe: bytes
) -> tuple[int, NfeEvento | None]:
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
                f"a carta de correção deste CT-e OS chegou a {SEQUENCIA_MAXIMA[tipo]} sequências, o máximo "
                "do MOC CT-e 4.00 (§6.4.1 O01, rejeição 636)"
            ),
        )
    return sequencia, None


def _ja_registrado(tipo: str, anteriores: list[NfeEvento], detalhe: bytes) -> NfeEvento | None:
    """Evento igual já aceito: o cancelamento (único) ou a carta de correção igual à última registrada."""
    ocupadas = [item for item in anteriores if item.cstat in CSTAT_OCUPA_SEQUENCIA]
    if tipo == construtor.TIPO_CANCELAMENTO:
        return ocupadas[-1] if ocupadas else None
    registradas = [item for item in ocupadas if item.cstat in CSTAT_REGISTRADO]
    if registradas and _repete(registradas[-1], detalhe):
        return registradas[-1]
    return None


def _montar(
    pedido: Pedido, *, chave: str, cnpj: str, protocolo: str, n_seq: int, ambiente: str
) -> bytes:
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


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ambiente: str | None = None,
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoCTe`)."""
    tipo = _tipo(pedido)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    documento = await _documento(db, tenant_id=tenant_id, chave=chave)
    documento_id = documento.id
    ambiente_fiscal = _ambiente(documento, ambiente)
    tp_amb_evento = tp_amb(ambiente_fiscal)
    cnpj = _cnpj_do_documento(documento)

    def montar(n_seq: int) -> bytes:
        try:
            return _montar(
                pedido,
                chave=chave,
                cnpj=cnpj,
                protocolo=documento.protocolo or "",
                n_seq=n_seq,
                ambiente=tp_amb_evento,
            )
        except ErroEventoCTe as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    _exigir_autorizado(documento)
    trava = f"evento:{TIPO_DOCUMENTO}:{chave}:{tipo}"
    await travar(db, tenant_id, trava)
    anteriores = await _anteriores(db, documento_id)
    do_tipo = [item for item in anteriores if item.tipo_evento == tipo]
    # O detalhe não depende da sequência: identifica o pedido entre tentativas.
    detalhe = construtor.detalhe_canonico(montar(1))

    gravado = _ja_registrado(tipo, do_tipo, detalhe)
    if gravado is not None:
        # Já existe no autorizador: devolve o que está gravado, sem transmitir de novo.
        return _resposta(gravado, chave=chave, aceito=True, duplicado=True)
    _exigir_vivo(documento, tipo=tipo, anteriores=anteriores)

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    _exigir_certificado_do_emitente(certificado, cnpj)

    sequencia, repetida = _sequencia(tipo=tipo, anteriores=do_tipo, detalhe=detalhe)
    # Fora do XSD, `assinar` levanta `ErroLeiauteEventoCTe` (a rota responde `REGRA_LEIAUTE`): nada foi
    # gravado nem transmitido até aqui.
    assinado = construtor.assinar(montar(sequencia), certificado)

    # A chave começa pelo cUF (código IBGE); a tabela de endpoints é por sigla.
    uf = sigla_de(chave[:2])
    url = await _url_evento(db, uf=uf, ambiente=ambiente_fiscal)

    # Intenção antes do envio. Linha pendente que já existe não é tocada: o XML dela é o da tentativa que pode
    # estar no autorizador, e só um desfecho conhecido a substitui. Linha recusada é reaproveitada.
    registro = next((item for item in do_tipo if item.sequencia == sequencia), None)
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento_id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
    elif registro.cstat is not None:
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
    await db.commit()

    # O commit soltou a trava; retoma antes do envio. Se outra requisição resolveu a linha nesse intervalo,
    # esta desiste em vez de enviar por cima.
    await travar(db, tenant_id, trava)
    await db.refresh(registro)
    if registro.cstat is not None:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe="outra requisição concluiu este mesmo evento enquanto esta aguardava; repita o pedido",
        )

    async def chamada() -> RespostaSefaz:
        return await construtor.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=assinado
        )

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf, "cteos-evento"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou o pedido. Não é falha de transporte, e repetir o
        # mesmo pedido daria a mesma recusa.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o pedido de evento ({exc}); nada foi registrado",
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o autorizador não respondeu ({exc}); a tentativa ficou gravada com desfecho desconhecido. "
                "Repita o MESMO pedido para conferir o desfecho"
            ),
        ) from exc

    try:
        resultado = interpretar_retorno(resposta.elemento)
        if not resultado.cstat:
            # `cStat` é obrigatório no `TRetEvento`: sem ele não há desfecho a gravar.
            raise ErroValidacaoNFe("retEventoCTe sem cStat")
    except ErroValidacaoNFe as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador ilegível ({exc}); o desfecho do evento é desconhecido",
        ) from exc
    registrado = resultado.cstat in CSTAT_REGISTRADO
    duplicado = resultado.cstat in CSTAT_DUPLICADO
    if (registrado or duplicado) and not _confere_com_o_enviado(
        resultado, ambiente=tp_amb_evento, chave=chave, tipo=tipo, sequencia=sequencia
    ):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o autorizador respondeu {resultado.cstat}, mas o retorno não corresponde ao evento "
                "enviado (ambiente, chave, tipo ou sequência): o desfecho não será gravado como aceite"
            ),
        )
    proc: bytes | None = None
    if registrado:
        proc = montar_proc(assinado, resposta.elemento)
        try:
            validar_proc(proc)
        except ErroValidacaoNFe as exc:
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"o autorizador respondeu {resultado.cstat}, mas o procEventoCTe não passa no XSD ({exc}): "
                    "sem prova, o desfecho não será gravado como aceite"
                ),
            ) from exc

    aceito = registrado or (
        duplicado and (tipo == construtor.TIPO_CANCELAMENTO or repetida is not None)
    )
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo
    registro.proc_evento = proc.decode("utf-8") if proc is not None else None
    if not duplicado:
        # Registro ou rejeição: a resposta é sobre o XML enviado agora. No 631 fica o da tentativa pendente.
        registro.xml_evento = assinado.decode("utf-8")
    if aceito and tipo == construtor.TIPO_CANCELAMENTO:
        documento.cancelado_em = datetime.now(UTC)

    await auditoria.registrar(
        db,
        acao="cteos.evento",
        recurso_tipo=TIPO_DOCUMENTO,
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
                f"o autorizador acusou duplicidade na sequência {sequencia} da carta de correção, e não há "
                "tentativa pendente deste sistema com o mesmo conteúdo: o evento deste pedido NÃO foi "
                "registrado; o próximo pedido sai na sequência seguinte"
            ),
        )

    return _resposta(registro, chave=chave, aceito=aceito, duplicado=duplicado)


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "SEQUENCIA_MAXIMA",
    "Cancelamento",
    "CartaCorrecao",
    "EventoRegistrado",
    "Pedido",
    "registrar",
]
