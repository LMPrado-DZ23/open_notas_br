"""Reconciliação de documento sem confirmação: perguntar antes de reenviar.

Fluxo que este módulo fecha (o item mais caro da F1):

1. o envio da NF-e estourou o tempo e o documento ficou em `SEM_CONF`;
2. reenviar às cegas pode duplicar (a SEFAZ talvez tenha autorizado);
3. então **consulta-se a chave**: `100`, `120` ou `150` → recupera protocolo e monta o `procNFe` a partir do XML assinado
   que já está guardado; `217` → a chave não existe, o documento nunca foi autorizado e o número pode ser
   reutilizado/reemitido; qualquer outro `cStat` → registra o motivo e mantém o estado.

Regra A5 respeitada por construção: o documento só vira autorizado quando a consulta traz `protNFe`. Sem
protocolo não há autorização — nem otimismo.

Resposta atrasada não degrada: outra transação pode autorizar (e até cancelar) o documento enquanto a consulta
espera a rede. Por isso o documento é relido com trava depois da resposta, e prova já gravada prevalece.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rejeicoes, servicos_soap
from app.core.ambiente import tp_amb
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe.consulta import (
    CSTAT_AUTORIZADA,
    CSTAT_NAO_CONSTA,
    SituacaoNFe,
    interpretar_retorno,
    modelo_da_chave,
    montar_consSitNFe,
    validar_pedido,
    validar_retorno,
)
from app.nfe.nfeproc_verificacao import (
    NfeProcInvalido,
    NfeProcVerificado,
    inf_prot_de,
    verificar_nfeproc,
)
from app.nfe.recibo import ResultadoRecibo
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import MAX_XML_BYTES, ErroValidacaoNFe, _parse_xml
from app.nfe.veredito import sem_espaco, texto_do_protocolo

logger = logging.getLogger(__name__)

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
    depois de ser dada como não enviada, ou já estava lá: `app.api.v2.devolucao` procura a dona da assinatura e lhe
    devolve a chave. A exceção só sai de `reconciliar` quando ninguém da venda assinou aquele XML.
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
    return sem_espaco(
        raiz.findtext(f".//{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}DigestValue")
    )


async def registrar_autorizacao(
    sessao: AsyncSession,
    documento: FiscalDocument,
    *,
    protocolo: str | None,
    xml_autorizado: str,
    ja_cancelada: bool = False,
) -> None:
    """O único ponto que grava a prova de autorização no documento fiscal: o processado (`nfeProc` e afins) e o
    protocolo. Sem commit, na transação de quem chama, que já travou o documento.

    O registro do `/v2` da NF-e ou NFC-e que terminara sem nota acompanha na mesma transação
    (`app.api.v2.documentos.registro_acompanha_prova`): recibo da v1, reconciliação, consulta, retorno do envio, SVC e
    regularização da contingência passam por aqui. Com `ja_cancelada`, quem chama cancela a nota em seguida, na mesma
    transação, e o registro vai de uma vez ao estado final, com um aviso só. `tests/test_prova_gravada_inventario.py` recusa outro ponto.
    """
    documento.protocolo = protocolo
    documento.xml_autorizado = xml_autorizado
    if ja_cancelada:
        return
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
    #: Cancelada, com prova: por outra requisição durante a consulta, ou pelo evento que a própria consulta listou.
    cancelada: bool = False
    #: O pedido foi confirmar a nota já autorizada que uma consulta disse encerrada: nada foi emitido.
    confirmacao: bool = False

    @property
    def desfecho(self) -> str:
        """O resultado que vai para a trilha."""
        if self.cancelada:
            return "cancelada"
        if self.confirmacao:
            return "marca_retirada" if self.autorizada else "marca_mantida"
        return "autorizada" if self.autorizada else "sem_autorizacao"


def _resultado_gravado(
    documento: FiscalDocument, marca: tuple[str, str | None] | None = None
) -> ResultadoReconciliacao:
    """O desfecho que está no banco, de um documento com a prova da autorização. `marca`: o sinal de encerramento que o
    pedido veio confirmar (`marca_da_consulta`)."""
    cancelada = foi_cancelada(documento)
    mantida = marca_da_consulta(documento) if marca is not None and not cancelada else None
    return ResultadoReconciliacao(
        chave=documento.chave or "",
        cstat=mantida[0] if mantida else cstat_gravado(documento),
        motivo=MOTIVO_A_CONFIRMAR if mantida else motivo_gravado(documento),
        autorizada=not cancelada and mantida is None,
        cancelada=cancelada,
        confirmacao=marca is not None,
        protocolo=documento.protocolo,
        xml_autorizado=(
            documento.xml_autorizado.encode("utf-8") if documento.xml_autorizado else None
        ),
        documento_id=documento.id,
    )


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


def _autorizacao_da_cancelada(documento: FiscalDocument, protocolo_xml: bytes) -> bytes | None:
    """O `nfeProc` da nota que a consulta diz cancelada, se o `protNFe` é de autorização e confere com o XML assinado daqui."""
    try:
        verificado = _verificar_procnfe(documento, protocolo_xml)
    except NfeProcInvalido:
        return None
    return verificado.xml_original if verificado.cstat in CSTAT_AUTORIZADA else None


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
_CONSULTA_ENCERRADA_EM = "consulta_encerrada_em"
#: `xMotivo` da confirmação que não tirou o sinal: a consulta anterior vale, e a nova não provou o contrário.
MOTIVO_A_CONFIRMAR = (
    "uma consulta disse o documento encerrado, sem o evento que o prove, e esta não provou que ele vale: a situação segue "
    "a confirmar"
)


def marca_da_consulta(documento: FiscalDocument) -> tuple[str, str] | None:
    """O `cStat` que disse o documento encerrado e o instante da última consulta que o disse; `None` sem o sinal."""
    bruto = documento.resposta_bruta or {}
    if _CONSULTA_ENCERRADA not in bruto:
        return None
    return bruto[_CONSULTA_ENCERRADA], bruto.get(_CONSULTA_ENCERRADA_EM, "")


def consulta_diz_encerrado(documento: FiscalDocument) -> bool:
    return marca_da_consulta(documento) is not None


def protocolo_diverge(documento: FiscalDocument, protocolo: str | None) -> bool:
    """A consulta trouxe protocolo, e ele não é o da autorização gravada: a resposta não fala desta autorização, e nada
    dela é gravado. O registro no log não leva chave nem protocolo."""
    if not protocolo or protocolo == documento.protocolo:
        return False
    logger.warning(
        "consulta de situação com protocolo de outra autorização; nada foi gravado",
        extra={"documento_id": str(documento.id), "tipo_documento": documento.tipo_documento},
    )
    return True


def anotar_consulta(documento: FiscalDocument, cstat: str) -> bool:
    """Guarda o que a consulta disse sobre um documento com prova de autorização, sem tocar a prova nem o estado.

    101, 102, 151 e 155 sem o evento não provam o cancelamento, e o impresso não pode sair como válido. Um 100 posterior
    não apaga o sinal: nenhum evento do emitente ou do Fisco desfaz o cancelamento ou a substituição (relações de eventos
    do MOC 7.0 e do MOC CT-e 4.00, Visão Geral, 3.7.1), e ele pode ser resposta mais velha, ou de autorizador ainda sem o
    evento. O sinal acaba com a prova do evento ou com a confirmação pedida pelo emitente (`retirar_marca`). Quem
    chama travou o documento e conferiu o `nProt` da resposta (`protocolo_diverge`). Responde se havia o que gravar.
    """
    if cstat not in CSTAT_ENCERRADO or not autorizacao_vigente(documento):
        return False
    marca = marca_da_consulta(documento)
    documento.resposta_bruta = {
        **(documento.resposta_bruta or {}),
        _CONSULTA_ENCERRADA: marca[0] if marca else cstat,
        _CONSULTA_ENCERRADA_EM: datetime.now(UTC).isoformat(),
    }
    return True


def retirar_marca(
    documento: FiscalDocument,
    marca: tuple[str, str] | None,
    *,
    cstat: str,
    protocolo: str | None,
    encerramento_listado: bool,
) -> bool:
    """A saída do documento válido marcado por uma consulta errada, só na confirmação que o emitente pede.

    `marca` é a de antes da consulta nova: se outra consulta tornou a dizer encerrado enquanto esta esperava a rede, o
    sinal fica. A resposta tem de dizer autorizado, com o protocolo gravado, e não listar cancelamento nem substituição,
    nem mesmo sem prova. Quem chama travou o documento."""
    if (
        marca is None
        or marca != marca_da_consulta(documento)
        or cstat not in CSTAT_AUTORIZADA
        or protocolo != documento.protocolo
        or encerramento_listado
    ):
        return False
    documento.resposta_bruta = {
        campo: valor
        for campo, valor in (documento.resposta_bruta or {}).items()
        if campo not in (_CONSULTA_ENCERRADA, _CONSULTA_ENCERRADA_EM)
    } or None
    return True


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
        cstat = (raiz.findtext(".//{*}infProt/{*}cStat") or "").strip()
        if cstat:
            return cstat
    codigo = documento.codigo_status or ""
    if codigo == "NAO_CONSTA":
        return CSTAT_NAO_CONSTA
    return codigo if (codigo.isascii() and codigo.isdigit()) else ""


def cstat_gravado(documento: FiscalDocument) -> str:
    """`cStat` que as respostas montadas do gravado devolvem: vazio na cancelada, onde o `cStat` do protocolo faria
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
    confirmar: bool = False,
    origem: Origem,
) -> ResultadoReconciliacao:
    """Consulta a situação da chave e atualiza o documento.

    Se outra transação autorizou o documento durante a consulta, nada é gravado e o resultado descreve a
    autorização que está no banco (`autorizada=True`, com o protocolo, o XML e o `cStat` dela), seja qual for a
    resposta da consulta.

    Se essa transação também já o cancelou, é `cancelada=True` e `autorizada=False`, com a mesma prova e `cStat`
    vazio: o banco não guarda o código de situação da nota cancelada.

    `confirmar` é o pedido explícito do emitente: a nota autorizada que uma consulta disse encerrada
    (`consulta_diz_encerrado`) também é consultada. O evento listado grava a prova do cancelamento; `retirar_marca` diz
    quando o sinal sai; se ele fica, o resultado traz o `cStat` dele e `autorizada=False`. Sem `confirmar` (worker), ou
    sem o sinal, documento com prova é recusado.

    O documento sem autorização gravada que a consulta diz cancelado termina cancelado se a resposta traz as duas provas: o
    `protNFe` de autorização, conferido com o XML assinado daqui, e o evento. Sem uma delas nada é gravado: o documento segue
    sem confirmação, e a saída é consultar de novo.

    `origem` é quem perguntou e por qual rota, para a trilha do cancelamento que a consulta achar e da devolução da chave.

    Se a chave está autorizada para o XML de outra tentativa da mesma venda, que a cedeu a este documento, ela volta à
    dona com a autorização (`app.api.v2.devolucao`), e o resultado é o do documento da dona (`documento_id`). Se
    ninguém da venda assinou aquele XML, é `ProtocoloDeOutraAssinatura`, e nada é autorizado.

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
    marca = marca_da_consulta(documento) if confirmar and autorizacao_vigente(documento) else None
    if tem_autorizacao(documento) and marca is None:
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
    if (
        situacao.protocolo_xml
        and texto_do_protocolo(inf_prot_de(situacao.protocolo_xml), "chNFe") != chave
    ):
        raise ValueError("protocolo de consulta pertence a outra chave")

    # Importados na chamada: os dois dependem deste módulo.
    from app.contrato_v2 import reconsulta
    from app.nfe import evento_servico

    eventos = reconsulta.eventos_da_resposta(resposta.xml_fiscal, chave=chave, tp_amb=ambiente)
    await evento_servico.travar_para_a_consulta(sessao, tenant_id, chave, eventos)
    atual = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.id == documento.id, FiscalDocument.chave == chave
    )
    if atual is None:
        raise DocumentoNaoEncontrado(chave)
    documento = atual
    if tem_autorizacao(documento):
        encerramento_listado = await evento_servico.aplicar_consulta(
            sessao,
            documento,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            eventos=eventos,
            origem=origem,
        )
        retirar_marca(
            documento,
            marca,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            encerramento_listado=encerramento_listado,
        )
        await sessao.commit()
        return _resultado_gravado(documento, marca)

    xml_autorizado: bytes | None = None
    ja_cancelada = evento_servico.cancelamento_provado(eventos, situacao.protocolo) is not None
    if situacao.cstat in CSTAT_ENCERRADO and situacao.protocolo_xml and ja_cancelada:
        xml_autorizado = _autorizacao_da_cancelada(documento, situacao.protocolo_xml)
    elif situacao.autorizada and situacao.protocolo_xml and documento.xml_assinado:
        try:
            xml_autorizado = _verificar_procnfe(documento, situacao.protocolo_xml).xml_original
        except NfeProcInvalido as exc:
            dig_val = texto_do_protocolo(inf_prot_de(situacao.protocolo_xml), "digVal")
            if exc.motivo != "digval_divergente" or not dig_val:
                raise
            outra = ProtocoloDeOutraAssinatura(
                chave=chave,
                dig_val=dig_val,
                protocolo_xml=situacao.protocolo_xml,
                protocolo=situacao.protocolo or "",
                motivo=situacao.motivo,
            )
            # Importado na chamada: o `/v2` depende deste módulo.
            from app.api.v2.devolucao import devolver_chave

            return _resultado_gravado(
                await devolver_chave(sessao, documento, outra, ator=origem.ator)
            )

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
            ja_cancelada=ja_cancelada,
        )
        await evento_servico.aplicar_consulta(
            sessao,
            documento,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            eventos=eventos,
            origem=origem,
        )
    cancelada = xml_autorizado is not None and foi_cancelada(documento)
    if xml_autorizado and not cancelada:
        # A fatura da v1 pode ter ficado em processamento, ou rejeitada pela versão que não reconhecia o 120. A da cancelada
        # já foi fechada com o cancelamento.
        await fechar_fatura(sessao, documento, StatusFatura.AUTORIZADA)
    await sessao.commit()

    return ResultadoReconciliacao(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=xml_autorizado is not None and not cancelada,
        cancelada=cancelada,
        protocolo=situacao.protocolo if xml_autorizado else None,
        xml_autorizado=xml_autorizado,
        documento_id=documento.id,
    )


__all__ = [
    "CSTAT_ENCERRADO",
    "MOTIVO_A_CONFIRMAR",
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
    "marca_da_consulta",
    "montar_procnfe",
    "motivo_gravado",
    "reconciliar",
    "registrar_autorizacao",
    "retirar_marca",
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
