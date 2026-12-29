"""Emissão de NF-e/NFC-e: reservar número, gerar, assinar, validar, transmitir e registrar.

A ordem importa e é a mesma do leiaute:

1. **reserva o número** (transação, `tenant + série + modelo`) — antes de montar o XML, porque `nNF` entra
   na chave de acesso;
2. **gera e assina** o XML (`app.nfe.pedido` + `app.nfe.assinatura`);
3. **valida no XSD 4.00** — rejeição de leiaute é erro nosso, e cada uma custa numeração;
4. **persiste o documento como `PROCESSANDO` antes de enviar** — se o timeout acontecer no meio do envio, o
   registro existe e a reconciliação consegue consultar a situação em vez de reenviar às cegas;
5. **transmite** e, conforme o `cStat`, fecha como autorizada (100, 120 ou 150), em processamento (105) ou rejeitada.

Autorização só existe com **protocolo** do autorizador; `cStat 107` (serviço em operação) e resposta de mock
não são autorização (A5). O `procNFe` persistido é o XML de distribuição (NFe + protNFe), que é a prova.

Enquanto o envio espera a rede, a reconciliação pode autorizar o mesmo documento. O desfecho do envio só é gravado
depois de reler a linha com trava, e nunca por cima de uma autorização.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe import numeracao, responsavel_tecnico_servico
from app.nfe.assinatura import gerar_e_assinar_nfe
from app.nfe.base import NS_NFE, VERSAO, NotaFiscal
from app.nfe.lote import montar_enviNFe
from app.nfe.nfeproc_verificacao import NfeProcInvalido, conferir_protocolo
from app.nfe.pedido import PedidoNfceIn, PedidoNfeIn, _extrair_chave, montar_nota
from app.nfe.reconciliacao import (
    cstat_gravado,
    digest_assinado,
    foi_cancelada,
    registrar_autorizacao,
    tem_autorizacao,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.nfe.validacao import validar_xsd
from app.nfe.veredito import (
    CSTAT_AUTORIZADA,
    CSTAT_SEM_PROVA,
    Alerta,
    ler_alertas,
    texto_do_protocolo,
)

NS = f"{{{NS_NFE}}}"

#: Lote aceito e em processamento assíncrono: existe recibo, não existe protocolo ainda.
CSTAT_EM_PROCESSAMENTO = frozenset({"103", "105"})


@dataclass(frozen=True, slots=True)
class ResultadoEmissao:
    """O que a rota devolve e o que fica no banco, sem inventar campo."""

    chave: str
    numero: int
    serie: int
    cstat: str
    autorizada: bool
    protocolo: str | None
    recibo: str | None
    motivo: str | None
    xml_autorizado: bytes | None
    documento_id: uuid.UUID
    #: Autorizada e cancelada por outras requisições durante o envio: não é autorizada nem rejeitada.
    cancelada: bool = False
    #: Os que vieram com a rejeição; os da autorização estão no `xml_autorizado`.
    alertas: tuple[Alerta, ...] = ()

    @property
    def sem_prova(self) -> bool:
        """O autorizador diz que autorizou ou processou, e a prova não veio: a nota pode valer, e não é rejeitada."""
        return not (self.autorizada or self.cancelada) and self.cstat in CSTAT_SEM_PROVA


def _texto(elemento: etree._Element, tag: str) -> str | None:
    alvo = elemento.find(f".//{NS}{tag}")
    return ((alvo.text or "").strip() or None) if alvo is not None else None


def _protocolo_da_nota(resposta: RespostaSefaz, chave: str) -> etree._Element | None:
    """Aceita somente um protocolo com uma informação vinculada à nota enviada."""
    protocolos = resposta.elemento.findall(f"{NS}protNFe")
    if len(protocolos) != 1:
        return None
    informacoes = protocolos[0].findall(f"{NS}infProt")
    if len(informacoes) != 1:
        return None
    if texto_do_protocolo(informacoes[0], "chNFe") != chave:
        return None
    return protocolos[0]


def _e_da_nota(inf_prot: etree._Element, assinada: bytes) -> bool:
    """O protocolo é do ambiente e do XML enviados? A chave igual não basta: o autorizador pode ter, com ela, outro XML."""
    try:
        conferir_protocolo(
            inf_prot,
            tp_amb=_texto(etree.fromstring(assinada, parser_endurecido()), "tpAmb") or "",
            digest=digest_assinado(assinada.decode("utf-8")),
        )
    except NfeProcInvalido:
        return False
    return True


def _montar_procnfe(nota_assinada: bytes, protocolo: etree._Element) -> bytes:
    """Monta a distribuição com o protocolo selecionado, preservando a resposta original."""

    raiz = etree.Element(f"{NS}nfeProc", nsmap={None: NS_NFE}, versao=VERSAO)
    nfe = etree.fromstring(nota_assinada)
    raiz.append(nfe)
    raiz.append(deepcopy(protocolo))
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")


@dataclass(frozen=True, slots=True)
class RetornoAutorizacao:
    """O que o retorno do `NFeAutorizacao` diz sobre **uma** nota, já com a prova montada quando houver."""

    cstat: str
    motivo: str | None
    recibo: str | None
    protocolo: str | None
    procnfe: bytes | None
    #: Os da nota, também na rejeição (NT 2026.002 v1.11, §2.2, p. 5).
    alertas: tuple[Alerta, ...] = ()


def interpretar_autorizacao(
    resposta: RespostaSefaz, assinada: bytes, chave: str
) -> RetornoAutorizacao:
    """Lê `retEnviNFe`: lote (`cStat`), protocolo da nota enviada e o `procNFe` quando autorizada.

    Usado pela emissão e pela transmissão posterior da contingência (mesma chave, mesmo XML assinado): as duas
    precisam da mesma regra — autorização só com `protNFe` da chave enviada, `cStat` de autorização (`app.nfe.veredito`),
    `nProt` (A5) e o ambiente e o `digVal` da nota enviada (`_e_da_nota`). Autorização que não confere não é autorização nem
    rejeição: o `cStat` que sai é o que já significa "sem prova", e a consulta da chave decide.
    """
    cstat = (resposta.elemento.findtext(f"{NS}cStat") or "").strip()
    motivo = resposta.elemento.findtext(f"{NS}xMotivo")
    recibo = _texto(resposta.elemento, "nRec")
    protocolo_xml = _protocolo_da_nota(resposta, chave)
    protocolo = None
    procnfe = None
    alertas: tuple[Alerta, ...] = ()
    if protocolo_xml is not None and cstat in CSTAT_AUTORIZADA | {"104"}:
        inf = protocolo_xml.find(f"{NS}infProt")
        assert inf is not None  # garantido por _protocolo_da_nota
        cstat_nota = texto_do_protocolo(inf, "cStat")
        numero_protocolo = texto_do_protocolo(inf, "nProt")
        alertas = ler_alertas(inf)
        if cstat_nota in CSTAT_AUTORIZADA and numero_protocolo and _e_da_nota(inf, assinada):
            cstat = cstat_nota
            motivo = inf.findtext(f"{NS}xMotivo")
            protocolo = numero_protocolo
            procnfe = _montar_procnfe(assinada, protocolo_xml)
        elif cstat == "104" and cstat_nota and cstat_nota not in CSTAT_AUTORIZADA:
            cstat = cstat_nota
            motivo = inf.findtext(f"{NS}xMotivo")
    return RetornoAutorizacao(
        cstat=cstat,
        motivo=motivo,
        recibo=recibo,
        protocolo=protocolo,
        procnfe=procnfe,
        alertas=alertas,
    )


async def emitir(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID | None = None,
    pedido: PedidoNfeIn,
    certificado,
    transporte: TransporteSOAP,
    url: str,
    ambiente: AmbienteFiscal,
    serie: int = 1,
    numero: int | None = None,
    ajustar_nota: Callable[[NotaFiscal], None] | None = None,
    ao_persistir: Callable[[FiscalDocument], None] | None = None,
    antes_do_envio: Callable[[], Awaitable[None]] | None = None,
) -> ResultadoEmissao:
    """Uma NF-e/NFC-e, do pedido ao protocolo, com transporte injetável.

    `antes_do_envio` roda na transação que grava o documento, depois de tudo o que espera a rede e logo antes do commit
    que antecede o envio: o que ela recusar (levantando) desfaz o documento e o número, e nada sai.

    `numero` é o já escolhido e conferido por quem chama nesta transação (`app.contrato_v2.numeracao.preparar`); sem ele, a
    série dá o próximo.

    `ajustar_nota` recebe a nota já montada e antes do XML (o contrato v2 põe ali os tributos prontos e o
    `dhEmi`). `ao_persistir` recebe o documento com `id` antes do commit que antecede o envio: é o que
    permite ao chamador ligar o seu registro ao documento mesmo que o envio estoure no meio.

    Se a reconciliação autorizou o documento durante o envio, o resultado é todo o da autorização gravada, seja
    qual for a resposta do envio. Se também já foi cancelado, é `cancelada=True` e `autorizada=False`, com `cStat`
    vazio. Sem resposta (queda de rede), o documento fica como está, mas o erro de
    transporte sobe mesmo assim: quem emitiu tem de consultar a situação.
    """
    if isinstance(pedido, PedidoNfceIn) and pedido.tipo_emissao == "9":
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="transmissão de NFC-e em contingência não disponível neste serviço",
        )
    # O contrato específico habilita o modelo65; um PedidoNfeIn comum continua restrito ao55.
    eh_nfce = isinstance(pedido, PedidoNfceIn)
    modelo = 65 if eh_nfce else 55
    if numero is None:
        numero = await numeracao.reservar(
            sessao,
            tenant_id,
            emitente=pedido.emitente.identificador,
            ambiente=tp_amb(ambiente),
            serie=serie,
            modelo=modelo,
        )

    nota: NotaFiscal = montar_nota(pedido, numero=numero, serie=serie, permitir_nfce=eh_nfce)
    # `tpAmb` do XML pela fonte única: o enum da API usa palavra; o leiaute usa dígito.
    nota.ambiente = tp_amb(ambiente)
    # `infRespTec` em toda nota do tenant que configurou o responsável técnico (V7 §10.10, NT 2018.005).
    nota.responsavel_tecnico = await responsavel_tecnico_servico.do_tenant(
        sessao, tenant_id, uf=nota.emitente.uf
    )
    if ajustar_nota is not None:
        ajustar_nota(nota)
    assinada = gerar_e_assinar_nfe(nota, certificado)
    validar_xsd(assinada)

    # A chave nasce dentro do gerador (com `cnf` aleatório); ler do XML é a fonte única.
    chave = _extrair_chave(assinada)
    documento = FiscalDocument(
        tenant_id=tenant_id,
        invoice_id=invoice_id,
        tipo_documento=TipoDocumento.NFCE if eh_nfce else TipoDocumento.NFE,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        xml_assinado=assinada.decode("utf-8", errors="replace"),
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    if ao_persistir is not None:
        await sessao.flush()
        ao_persistir(documento)
    if antes_do_envio is not None:
        await antes_do_envio()
    # Commit ANTES de enviar: se o timeout acontecer no meio do envio, o registro já existe e a
    # reconciliação consegue consultar a situação. Sem isso, o rollback apagaria a intenção de emitir.
    await sessao.commit()
    await sessao.refresh(documento)

    sincrono = pedido.sincrono if isinstance(pedido, PedidoNfceIn) else True
    envelope = montar_enviNFe([assinada], id_lote=str(numero), sincrono=sincrono)

    deste_documento = (FiscalDocument.id == documento.id, FiscalDocument.chave == chave)
    try:
        resposta = await ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=envelope,
            servico=servicos_soap.NFE_AUTORIZACAO,
        )
    except Exception as exc:
        # Envio sem confirmação: o documento fica em PROCESSANDO de propósito. A reconciliação consulta a
        # situação antes de qualquer reenvio — reenviar às cegas é como se cria duplicidade.
        # `codigo_status` é VARCHAR(10): sentinela curto, motivo completo em `mensagem_status`.
        # Documento já autorizado pela reconciliação, ou removido: nada a gravar, e a falha sobe igual.
        atual = await reler_com_trava(sessao, tenant_id, *deste_documento)
        if atual is not None and not tem_autorizacao(atual):
            atual.codigo_status = "SEM_CONF"
            atual.mensagem_status = f"envio sem confirmação: {type(exc).__name__}"[:500]
        await sessao.commit()
        raise

    retorno = interpretar_autorizacao(resposta, assinada, chave)
    cstat, motivo, recibo = retorno.cstat, retorno.motivo, retorno.recibo
    protocolo, procnfe = retorno.protocolo, retorno.procnfe

    atual = await reler_com_trava(sessao, tenant_id, *deste_documento)
    if atual is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=(
                f"o documento {chave} foi removido durante o envio; o autorizador respondeu {cstat or 'sem cStat'} "
                "e nada foi gravado"
            ),
        )
    documento = atual
    if tem_autorizacao(documento):
        cancelada = foi_cancelada(documento)
        return ResultadoEmissao(
            chave=chave,
            numero=numero,
            serie=serie,
            cstat=cstat_gravado(documento),
            autorizada=not cancelada,
            cancelada=cancelada,
            protocolo=documento.protocolo,
            recibo=documento.recibo,
            motivo=documento.mensagem_status,
            xml_autorizado=(
                documento.xml_autorizado.encode("utf-8") if documento.xml_autorizado else None
            ),
            documento_id=documento.id,
        )

    documento.codigo_status = cstat[:10]
    documento.mensagem_status = (motivo or "")[:500] or None
    if cstat in CSTAT_EM_PROCESSAMENTO and recibo:
        documento.recibo = recibo[:15]
    if procnfe is not None:
        await registrar_autorizacao(
            sessao, documento, protocolo=protocolo, xml_autorizado=procnfe.decode("utf-8")
        )
        documento.emitido_em = datetime.now(UTC)
        return ResultadoEmissao(
            chave=chave,
            numero=numero,
            serie=serie,
            cstat=cstat,
            autorizada=True,
            protocolo=protocolo,
            recibo=recibo,
            motivo=None,
            xml_autorizado=procnfe,
            documento_id=documento.id,
        )

    return ResultadoEmissao(
        chave=chave,
        numero=numero,
        serie=serie,
        cstat=cstat,
        autorizada=False,
        protocolo=protocolo,
        recibo=recibo,
        motivo=motivo,
        xml_autorizado=None,
        documento_id=documento.id,
        alertas=retorno.alertas,
    )


def valor_total(nota: NotaFiscal) -> Decimal:
    """Soma dos itens, para conferência de quem chama (sem arredondar por conta própria)."""
    return sum((item.valor_total for item in nota.itens), Decimal("0"))


__all__ = [
    "CSTAT_EM_PROCESSAMENTO",
    "ResultadoEmissao",
    "RetornoAutorizacao",
    "StatusFatura",
    "emitir",
    "interpretar_autorizacao",
    "valor_total",
]
