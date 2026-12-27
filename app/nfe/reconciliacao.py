"""Reconciliação de documento sem confirmação: perguntar antes de reenviar.

Fluxo que este módulo fecha (o item mais caro da F1):

1. o envio da NF-e estourou o tempo e o documento ficou em `SEM_CONF`;
2. reenviar às cegas pode duplicar (a SEFAZ talvez tenha autorizado);
3. então **consulta-se a chave**: `100/150` → recupera protocolo e monta o `procNFe` a partir do XML assinado
   que já está guardado; `217` → a chave não existe, o documento nunca foi autorizado e o número pode ser
   reutilizado/reemitido; qualquer outro `cStat` → registra o motivo e mantém o estado.

Regra A5 respeitada por construção: o documento só vira autorizado quando a consulta traz `protNFe`. Sem
protocolo não há autorização — nem otimismo.

Resposta atrasada não degrada: outra transação pode autorizar (e até cancelar) o documento enquanto a consulta
espera a rede. Por isso o documento é relido com trava depois da resposta, e prova já gravada prevalece.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rejeicoes, servicos_soap
from app.core.ambiente import tp_amb
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe.consulta import (
    CSTAT_NAO_CONSTA,
    SituacaoNFe,
    interpretar_retorno,
    modelo_da_chave,
    montar_consSitNFe,
    validar_pedido,
    validar_retorno,
)
from app.nfe.nfeproc_verificacao import NfeProcInvalido, NfeProcVerificado, verificar_nfeproc
from app.nfe.recibo import ResultadoRecibo
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.validacao import MAX_XML_BYTES, ErroValidacaoNFe, _parse_xml

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
TIPOS_TRANSPORTE = frozenset({TipoDocumento.CTE, TipoDocumento.CTE_OS, TipoDocumento.MDFE})
MODELO_DO_TIPO: dict[str, str] = {
    TipoDocumento.NFE: "55",
    TipoDocumento.NFCE: "65",
    TipoDocumento.CTE: "57",
    TipoDocumento.CTE_OS: "67",
    TipoDocumento.MDFE: "58",
}
#: Tipo gravado de cada modelo da NF-e 4.00 (55 e 65): reconciliação, recibo e a rota de recibo usam este.
TIPO_DO_MODELO: dict[str, TipoDocumento] = {"55": TipoDocumento.NFE, "65": TipoDocumento.NFCE}


class DocumentoNaoEncontrado(Exception):
    """A chave não pertence a documento deste tenant."""


class ProtocoloDeOutraAssinatura(NfeProcInvalido):
    """O autorizador tem a chave autorizada, mas para outro XML: o `digVal` do protocolo não é o `DigestValue` do
    documento que tem a chave aqui.

    Acontece quando a tentativa que cedeu a chave à substituta (mesmo número, mesmo `cNF`) chega ao autorizador
    depois de ser dada como não enviada. Nada é gravado; quem chama procura o dono da assinatura.
    """

    def __init__(
        self, *, chave: str, dig_val: str, protocolo_xml: bytes, protocolo: str, motivo: str | None
    ) -> None:
        super().__init__("digval_divergente", "digVal do protocolo diverge do DigestValue assinado")
        self.chave = chave
        self.dig_val = dig_val
        self.protocolo_xml = protocolo_xml
        self.protocolo = protocolo
        self.motivo_autorizador = motivo


def digest_assinado(xml_assinado: str | None) -> str | None:
    """`DigestValue` da assinatura do XML gravado, comparável ao `digVal` do protocolo: lido pelo parser endurecido, no
    namespace XMLDSig (prefixo e atributos do elemento são os que o XML tiver)."""
    raiz = etree.fromstring((xml_assinado or "<x/>").encode("utf-8"), parser_endurecido())
    return raiz.findtext(
        f".//{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}DigestValue"
    )


async def registrar_autorizacao(
    sessao: AsyncSession, documento: FiscalDocument, *, protocolo: str | None, xml_autorizado: str
) -> None:
    """O único ponto que grava a prova de autorização no documento fiscal: o processado (`nfeProc` e afins) e o
    protocolo. Sem commit, na transação de quem chama, que já travou o documento.

    O registro do `/v2` da NF-e ou NFC-e que terminara sem nota acompanha na mesma transação
    (`app.api.v2.documentos.registro_acompanha_prova`): recibo da v1, reconciliação, consulta, retorno do envio, SVC e
    regularização da contingência passam por aqui. `tests/test_prova_gravada_inventario.py` recusa outro ponto.
    """
    documento.protocolo = protocolo
    documento.xml_autorizado = xml_autorizado
    # Importado na chamada: o `/v2` depende deste módulo.
    from app.api.v2.documentos import registro_acompanha_prova

    await registro_acompanha_prova(sessao, documento)


async def gravar_autorizacao(
    sessao: AsyncSession,
    documento: FiscalDocument,
    *,
    chave: str,
    protocolo_xml: bytes,
    protocolo: str,
    motivo: str | None,
) -> None:
    """Grava no documento a autorização da `chave` trazida pela consulta, depois de verificar o `nfeProc` inteiro com
    o XML assinado dele: chave do `infNFe`, ambiente, `digVal` e assinatura. Não mexe na coluna `chave` (quem chama a
    transfere); levanta `NfeProcInvalido` sem ter gravado nada se não confere. Sem commit."""
    xml_autorizado = verificar_nfeproc(
        montar_procnfe((documento.xml_assinado or "").encode("utf-8"), protocolo_xml),
        chave_esperada=chave,
        tp_amb_esperado=_tp_ambiente_documento(documento),
    ).xml_original
    documento.codigo_status = "AUTORIZADA"
    documento.mensagem_status = (motivo or "")[:500] or None
    await registrar_autorizacao(
        sessao, documento, protocolo=protocolo, xml_autorizado=xml_autorizado.decode("utf-8")
    )


@dataclass(frozen=True, slots=True)
class ResultadoReconciliacao:
    chave: str
    cstat: str
    motivo: str | None
    autorizada: bool
    protocolo: str | None
    xml_autorizado: bytes | None
    documento_id: uuid.UUID
    #: Cancelada por outra requisição durante a consulta: tem prova, mas não é autorizada.
    cancelada: bool = False


def montar_procnfe(nfe_assinada: bytes, protocolo_xml: bytes) -> bytes:
    """`nfeProc` = NFe assinada + `protNFe` da consulta, com a versão do leiaute."""
    if len(nfe_assinada) + len(protocolo_xml) > MAX_XML_BYTES:
        raise NfeProcInvalido("tamanho", f"nfeProc excede o limite de {MAX_XML_BYTES} bytes")
    raiz = etree.Element(f"{{{NS}}}nfeProc", nsmap={None: NS}, versao="4.00")
    raiz.append(_parsear_xml_proc(nfe_assinada, contexto="NFe assinada"))
    raiz.append(_parsear_xml_proc(protocolo_xml, contexto="protNFe"))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def _parsear_xml_proc(xml: bytes, *, contexto: str) -> etree._Element:
    """Parseia XML recebido na fronteira fiscal com os limites e bloqueios do validador NF-e."""
    try:
        return _parse_xml(xml, contexto=contexto)
    except ErroValidacaoNFe as exc:
        raise NfeProcInvalido("xml_malformado", f"{contexto} inválido") from exc


def _tp_ambiente_documento(documento: FiscalDocument) -> str:
    """Converte o ambiente persistido do documento para o código usado pelo leiaute NF-e."""
    return tp_amb(documento.ambiente)


def _verificar_procnfe(documento: FiscalDocument, protocolo_xml: bytes) -> NfeProcVerificado:
    """Monta e verifica o artefato usando chave e ambiente da mesma linha persistida."""
    if not documento.xml_assinado or not documento.chave:
        raise NfeProcInvalido("estrutura", "NF-e assinada ou chave persistida ausente")
    candidato = montar_procnfe(documento.xml_assinado.encode("utf-8"), protocolo_xml)
    return verificar_nfeproc(
        candidato,
        chave_esperada=documento.chave,
        tp_amb_esperado=_tp_ambiente_documento(documento),
    )


def tem_autorizacao(documento: FiscalDocument) -> bool:
    """Há prova de autorização gravada: nenhuma resposta posterior de consulta, recibo ou envio a substitui.

    Vale também para o documento cancelado, que guarda a prova da autorização.

    No transporte (CT-e, CT-e OS, MDF-e) só o XML é prova: a autorização grava XML e protocolo juntos, e há linha
    antiga de documento rejeitado com o `nProt` da rejeição em `protocolo`.
    """
    if documento.tipo_documento in TIPOS_TRANSPORTE:
        return bool(documento.xml_autorizado)
    return bool(documento.protocolo or documento.xml_autorizado)


def foi_cancelada(documento: FiscalDocument) -> bool:
    """Cancelamento registrado: rótulo na NF-e/NFC-e (`evento_servico.registrar` e o v2), data no transporte."""
    return documento.codigo_status == "CANCELADA" or documento.cancelado_em is not None


def autorizacao_vigente(documento: FiscalDocument) -> bool:
    """Autorizado e não cancelado: o que as respostas chamam de autorizado. MDF-e encerrado continua autorizado."""
    return tem_autorizacao(documento) and not foi_cancelada(documento)


#: Consulta que diz o documento encerrado: cancelado (101; 151 e 155, fora do prazo) ou substituído (102).
CSTAT_ENCERRADO = frozenset({"101", "102", "151", "155"})
_CONSULTA_ENCERRADA = "consulta_encerrada"


def anotar_consulta(documento: FiscalDocument, cstat: str) -> bool:
    """Guarda o que a consulta disse sobre um documento com prova de autorização, sem tocar a prova nem o estado.

    101, 102, 151 e 155 sem o evento não provam o cancelamento, e o impresso não pode sair como válido. O sinal é terminal:
    nenhum evento do emitente ou do Fisco desfaz o cancelamento ou a substituição (relações de eventos do MOC 7.0 e do MOC
    CT-e 4.00, Visão Geral, 3.7.1), então o 100 que chega depois é resposta mais velha, ou de autorizador ainda sem o
    evento, e não o apaga; só a prova do evento o resolve. Quem chama travou o documento. Responde se havia o que gravar.
    """
    if (
        cstat not in CSTAT_ENCERRADO
        or not autorizacao_vigente(documento)
        or consulta_diz_encerrado(documento)
    ):
        return False
    documento.resposta_bruta = {**(documento.resposta_bruta or {}), _CONSULTA_ENCERRADA: cstat}
    return True


def consulta_diz_encerrado(documento: FiscalDocument) -> bool:
    return _CONSULTA_ENCERRADA in (documento.resposta_bruta or {})


async def registrar_consulta(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, ambiente: AmbienteFiscal, cstat: str
) -> None:
    """`anotar_consulta` no documento do tenant com esta chave e ambiente, se houver, relido depois da rede."""
    documento = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.chave == chave, FiscalDocument.ambiente == ambiente
    )
    if documento is not None:
        anotar_consulta(documento, cstat)
    await sessao.commit()


def motivo_gravado(documento: FiscalDocument) -> str | None:
    """`xMotivo` gravado; o cancelamento do transporte não o troca, e ele ainda diria "autorizado"."""
    return "documento cancelado" if documento.cancelado_em else documento.mensagem_status


def cstat_da_prova(documento: FiscalDocument) -> str:
    """`cStat` do protocolo gravado (`protNFe`, `protMDFe`...); sem ele no XML, o `codigo_status` da linha.

    O rótulo interno (`AUTORIZADA`, `CANCELADA`) nunca sai daqui: não é `cStat`. Sem código, devolve vazio.
    `NAO_CONSTA` só é gravado quando a consulta responde 217, e é esse o código que sai.
    """
    if documento.xml_autorizado:
        raiz = _parse_xml(documento.xml_autorizado.encode("utf-8"), contexto="proc gravado")
        cstat = raiz.findtext(".//{*}infProt/{*}cStat")
        if cstat:
            return cstat
    codigo = documento.codigo_status or ""
    if codigo == "NAO_CONSTA":
        return CSTAT_NAO_CONSTA
    return codigo if (codigo.isascii() and codigo.isdigit()) else ""


def cstat_gravado(documento: FiscalDocument) -> str:
    """`cStat` que as respostas montadas do gravado devolvem: vazio na cancelada, onde o 100/150 do protocolo faria
    o cliente que só olha o código tratá-la como válida."""
    return "" if foi_cancelada(documento) else cstat_da_prova(documento)


def veredito_gravado(documento: FiscalDocument, cstat: str | None = None) -> bool:
    """O código gravado (ou `cstat`) é veredito sobre o documento (`rejeicoes.decide_o_documento`)."""
    codigo = cstat_da_prova(documento) if cstat is None else cstat
    return rejeicoes.decide_o_documento(MODELO_DO_TIPO.get(documento.tipo_documento, ""), codigo)


def consulta_registra(tipo_documento: str, cstat: str) -> bool:
    """A consulta sem autorização só grava o que decide sobre o documento (denegação) e o 217, que fica como
    informação; o resto (serviço, consumo indevido, recusa do pedido de consulta) não apaga o `SEM_CONF`."""
    return cstat == CSTAT_NAO_CONSTA or rejeicoes.decide_o_documento(
        MODELO_DO_TIPO.get(tipo_documento, ""), cstat, consulta=True
    )


async def _documento(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, modelo_esperado: str
) -> FiscalDocument:
    if modelo_da_chave(chave) != modelo_esperado:
        raise DocumentoNaoEncontrado(chave)
    tipo_esperado = TIPO_DO_MODELO.get(modelo_esperado)
    if tipo_esperado is None:
        raise ValueError(f"modelo fiscal não suportado para reconciliação: {modelo_esperado!r}")

    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == tipo_esperado,
        )
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)
    return documento


async def ambiente_do_documento(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, modelo_esperado: str
) -> AmbienteFiscal:
    """Ambiente gravado do documento: a reconciliação consulta **nele**, não num ambiente fixo da rota."""
    documento = await _documento(
        sessao, tenant_id=tenant_id, chave=chave, modelo_esperado=modelo_esperado
    )
    return AmbienteFiscal(documento.ambiente)


async def reconciliar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    transporte: TransporteSOAP,
    url: str,
    ambiente: str,
    modelo_esperado: str = "55",
) -> ResultadoReconciliacao:
    """Consulta a situação da chave e atualiza o documento.

    Se outra transação autorizou o documento durante a consulta, nada é gravado e o resultado descreve a
    autorização que está no banco (`autorizada=True`, com o protocolo, o XML e o `cStat` dela), seja qual for a
    resposta da consulta.

    Se essa transação também já o cancelou, é `cancelada=True` e `autorizada=False`, com a mesma prova e `cStat`
    vazio: o banco não guarda o código de situação da nota cancelada.

    Se o documento foi removido, ou a chave passou a outro documento, é `DocumentoNaoEncontrado`.

    `ambiente` é o `tpAmb` da consulta, sem padrão: tem de ser o do documento gravado (`ambiente_do_documento`),
    e a divergência é recusada antes de qualquer envio.

    O certificado não é parâmetro porque a consulta de situação **não é assinada** pelo leiaute: quem assina é
    a autorização. Manter o parâmetro aqui só criaria a impressão de que a assinatura é usada.
    """
    documento = await _documento(
        sessao, tenant_id=tenant_id, chave=chave, modelo_esperado=modelo_esperado
    )

    ambiente_documento = _tp_ambiente_documento(documento)
    if ambiente != ambiente_documento:
        raise ValueError("ambiente da consulta diverge do ambiente persistido do documento")
    if tem_autorizacao(documento):
        raise ValueError("documento já possui evidência persistida de autorização")

    pedido = montar_consSitNFe(chave=chave, ambiente=ambiente)
    validar_pedido(pedido)

    resposta = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=pedido,
        servico=servicos_soap.NFE_CONSULTA_PROTOCOLO,
    )
    validar_retorno(resposta.xml_fiscal)
    situacao: SituacaoNFe = interpretar_retorno(resposta.xml_fiscal)
    if situacao.chave != chave:
        raise ValueError("resposta de consulta pertence a outra chave")
    if situacao.ambiente != ambiente:
        raise ValueError("resposta de consulta pertence a outro ambiente")
    if situacao.protocolo_xml:
        protocolo_raiz = _parsear_xml_proc(situacao.protocolo_xml, contexto="protNFe")
        protocolo_chave = protocolo_raiz.findtext(f".//{{{NS}}}chNFe")
        if protocolo_chave != chave:
            raise ValueError("protocolo de consulta pertence a outra chave")

    atual = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.id == documento.id, FiscalDocument.chave == chave
    )
    if atual is None:
        raise DocumentoNaoEncontrado(chave)
    documento = atual
    if tem_autorizacao(documento):
        anotar_consulta(documento, situacao.cstat)
        await sessao.commit()
        cancelada = foi_cancelada(documento)
        return ResultadoReconciliacao(
            chave=chave,
            cstat=cstat_gravado(documento),
            motivo=motivo_gravado(documento),
            autorizada=not cancelada,
            cancelada=cancelada,
            protocolo=documento.protocolo,
            xml_autorizado=(
                documento.xml_autorizado.encode("utf-8") if documento.xml_autorizado else None
            ),
            documento_id=documento.id,
        )

    xml_autorizado: bytes | None = None
    if situacao.autorizada and situacao.protocolo_xml and documento.xml_assinado:
        try:
            xml_autorizado = _verificar_procnfe(documento, situacao.protocolo_xml).xml_original
        except NfeProcInvalido as exc:
            dig_val = _parsear_xml_proc(situacao.protocolo_xml, contexto="protNFe").findtext(
                f".//{{{NS}}}digVal"
            )
            if exc.motivo != "digval_divergente" or not dig_val:
                raise
            raise ProtocoloDeOutraAssinatura(
                chave=chave,
                dig_val=dig_val,
                protocolo_xml=situacao.protocolo_xml,
                protocolo=situacao.protocolo or "",
                motivo=situacao.motivo,
            ) from exc

    if xml_autorizado or consulta_registra(documento.tipo_documento, situacao.cstat):
        documento.codigo_status = (
            "AUTORIZADA"
            if xml_autorizado
            else ("NAO_CONSTA" if situacao.cstat == CSTAT_NAO_CONSTA else situacao.cstat[:10])
        )
        documento.mensagem_status = (situacao.motivo or "")[:500] or None
    if xml_autorizado:
        await registrar_autorizacao(
            sessao,
            documento,
            protocolo=situacao.protocolo,
            xml_autorizado=xml_autorizado.decode("utf-8"),
        )
    await sessao.commit()

    return ResultadoReconciliacao(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=xml_autorizado is not None,
        protocolo=situacao.protocolo if xml_autorizado else None,
        xml_autorizado=xml_autorizado,
        documento_id=documento.id,
    )


__all__ = [
    "CSTAT_ENCERRADO",
    "TIPO_DO_MODELO",
    "DocumentoNaoEncontrado",
    "ProtocoloDeOutraAssinatura",
    "ResultadoReconciliacao",
    "ambiente_do_documento",
    "anotar_consulta",
    "aplicar_recibo",
    "autorizacao_vigente",
    "consulta_diz_encerrado",
    "consulta_registra",
    "cstat_da_prova",
    "cstat_gravado",
    "digest_assinado",
    "foi_cancelada",
    "gravar_autorizacao",
    "montar_procnfe",
    "motivo_gravado",
    "reconciliar",
    "registrar_autorizacao",
    "registrar_consulta",
    "tem_autorizacao",
    "veredito_gravado",
]


async def aplicar_recibo(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    resultado: ResultadoRecibo,
    modelo: str = "55",
) -> list[uuid.UUID]:
    """Aplica o desfecho de um lote assíncrono aos documentos do tenant.

    Só atualiza chave que pertence ao tenant — o retorno da SEFAZ pode trazer chaves de outros emitentes
    quando o recibo é de lote compartilhado, e gravar isso seria escrever documento alheio. Só atualiza
    chave do `modelo` consultado (55 ou 65): o recibo é do autorizador daquele modelo.

    Devolve os ids dos documentos que passaram a autorizados.
    """
    tipo = TIPO_DO_MODELO[modelo]
    autorizados: list[uuid.UUID] = []
    # Ordem fixa: dois recibos com as mesmas notas travam as linhas na mesma sequência, sem deadlock.
    for item in sorted(resultado.resultados, key=lambda resposta: resposta.chave):
        try:
            modelo_da_chave_item = modelo_da_chave(item.chave)
        except ErroValidacaoNFe:
            continue
        if modelo_da_chave_item != modelo:
            continue

        documento = await reler_com_trava(
            sessao,
            tenant_id,
            FiscalDocument.chave == item.chave,
            FiscalDocument.tipo_documento == tipo,
        )
        if documento is None:
            continue
        if tem_autorizacao(documento):
            # Uma resposta tardia de recibo não pode degradar uma autorização já
            # persistida nem separar o protocolo do artefato processado.
            continue

        xml_autorizado: bytes | None = None
        if item.autorizada and item.protocolo_xml and documento.xml_assinado:
            try:
                xml_autorizado = _verificar_procnfe(documento, item.protocolo_xml).xml_original
            except NfeProcInvalido:
                # Um item inválido do lote não pode alterar o documento nem virar
                # autorização por confiança no cStat do retorno.
                continue

        documento.codigo_status = (
            "AUTORIZADA" if xml_autorizado else (item.cstat[:10] if item.cstat else None)
        )
        documento.mensagem_status = (item.motivo or "")[:500] or None
        if xml_autorizado:
            await registrar_autorizacao(
                sessao,
                documento,
                protocolo=item.protocolo,
                xml_autorizado=xml_autorizado.decode("utf-8"),
            )
            autorizados.append(documento.id)
        # A mesma chave pode vir de novo no lote, e reler descarta o que não foi enviado ao banco.
        await sessao.flush()

    await sessao.commit()
    return autorizados
