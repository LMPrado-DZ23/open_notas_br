"""Leitura dos retornos ABRASF 2.04.

Cada operação tem um elemento de resposta próprio no XSD (manual, itens 7.2.x e 9.2.x). O retorno é
validado contra a errata **antes** de qualquer leitura: campo lido de XML fora do leiaute é palpite.

Erro x alerta, como o XSD define:

- `ListaMensagemRetorno` aparece **no lugar** do resultado (choice): é erro, a operação não foi feita;
- `ListaMensagemRetornoLote` traz erro **por RPS** (`tcMensagemRetornoLote`, com `IdentificacaoRps`);
- `ListaMensagemAlertaRetorno` aparece **junto** de `ListaNfse`: é alerta, a NFS-e foi gerada.

Datas de retorno (`xsd:dateTime`, formato `AAAA-MM-DDTHH:mm:ss` no manual 8.1) ficam como **texto**: o
leiaute não traz fuso, e atribuir um seria inventar o horário do município.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

from lxml import etree

from app.nfse.abrasf204.esquema import NS_NFSE, ler_xml, validar
from app.nfse.abrasf204.soap import Operacao

#: Elemento de resposta de cada operação (manual 7.2.x: "XML de Resposta é validado pelo elemento...").
ELEMENTO_RESPOSTA: Final[dict[Operacao, str]] = {
    Operacao.GERAR_NFSE: "GerarNfseResposta",
    Operacao.RECEPCIONAR_LOTE_RPS: "EnviarLoteRpsResposta",
    Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO: "EnviarLoteRpsSincronoResposta",
    Operacao.CONSULTAR_NFSE_POR_RPS: "ConsultarNfseRpsResposta",
    Operacao.CONSULTAR_LOTE_RPS: "ConsultarLoteRpsResposta",
    Operacao.CANCELAR_NFSE: "CancelarNfseResposta",
}


class SituacaoLote(StrEnum):
    """`tsSituacaoLoteRps`."""

    NAO_RECEBIDO = "1"
    NAO_PROCESSADO = "2"
    PROCESSADO_COM_ERRO = "3"
    PROCESSADO_COM_SUCESSO = "4"


@dataclass(frozen=True, slots=True)
class Mensagem:
    """`tcMensagemRetorno` / `tcMensagemRetornoLote`."""

    codigo: str
    mensagem: str
    correcao: str | None = None
    #: Só em `ListaMensagemRetornoLote`: `numero/serie/tipo` do RPS com erro.
    rps: tuple[str, str, str] | None = None


@dataclass(frozen=True, slots=True)
class NfseRetornada:
    """O essencial de um `CompNfse`, mais o XML do próprio `CompNfse` para guarda."""

    numero: str
    codigo_verificacao: str
    data_emissao: str
    xml: bytes
    #: `numero/serie/tipo` do RPS que originou a nota, quando presente.
    rps: tuple[str, str, str] | None
    cancelada: bool


@dataclass(frozen=True, slots=True)
class RetornoAbrasf:
    """Retorno normalizado de qualquer operação."""

    operacao: Operacao
    sucesso: bool
    erros: tuple[Mensagem, ...] = ()
    alertas: tuple[Mensagem, ...] = ()
    nfses: tuple[NfseRetornada, ...] = ()
    protocolo: str | None = None
    numero_lote: str | None = None
    data_recebimento: str | None = None
    situacao_lote: SituacaoLote | None = None
    data_hora_cancelamento: str | None = None


def _q(*nomes: str) -> str:
    return "/".join(f"{{{NS_NFSE}}}{nome}" for nome in nomes)


def _texto(raiz: etree._Element, *caminho: str) -> str | None:
    alvo = raiz.find(_q(*caminho))
    return None if alvo is None else (alvo.text or "").strip()


def _ident_rps(raiz: etree._Element, *caminho: str) -> tuple[str, str, str] | None:
    grupo = raiz.find(_q(*caminho))
    if grupo is None:
        return None
    return (
        _texto(grupo, "Numero") or "",
        _texto(grupo, "Serie") or "",
        _texto(grupo, "Tipo") or "",
    )


def _mensagens(raiz: etree._Element, lista: str) -> tuple[Mensagem, ...]:
    return tuple(
        Mensagem(
            codigo=_texto(item, "Codigo") or "",
            mensagem=_texto(item, "Mensagem") or "",
            correcao=_texto(item, "Correcao"),
            rps=_ident_rps(item, "IdentificacaoRps"),
        )
        for grupo in raiz.iter(_q(lista))
        for item in grupo.iterfind(_q("MensagemRetorno"))
    )


def _nfse(comp: etree._Element) -> NfseRetornada:
    inf = comp.find(_q("Nfse", "InfNfse"))
    # O XSD exige `Nfse/InfNfse` em `tcCompNfse`; a validação anterior garante a presença.
    return NfseRetornada(
        numero=_texto(inf, "Numero") or "",
        codigo_verificacao=_texto(inf, "CodigoVerificacao") or "",
        data_emissao=_texto(inf, "DataEmissao") or "",
        xml=etree.tostring(comp, encoding="UTF-8"),
        rps=_ident_rps(
            inf,
            "DeclaracaoPrestacaoServico",
            "InfDeclaracaoPrestacaoServico",
            "Rps",
            "IdentificacaoRps",
        ),
        cancelada=comp.find(_q("NfseCancelamento")) is not None,
    )


def _sucesso(operacao: Operacao, retorno: RetornoAbrasf) -> bool:
    if retorno.erros:
        return False
    if operacao is Operacao.RECEPCIONAR_LOTE_RPS:
        return retorno.protocolo is not None
    if operacao is Operacao.CANCELAR_NFSE:
        return retorno.data_hora_cancelamento is not None
    return bool(retorno.nfses)


def interpretar(operacao: Operacao, xml: bytes) -> RetornoAbrasf:
    """Valida o retorno no XSD da operação e devolve o resultado normalizado."""
    raiz = ler_xml(xml, contexto=f"retorno de {operacao.value}")
    validar(raiz, elemento=ELEMENTO_RESPOSTA[operacao])

    situacao = _texto(raiz, "Situacao")
    parcial = RetornoAbrasf(
        operacao=operacao,
        sucesso=False,
        erros=_mensagens(raiz, "ListaMensagemRetorno")
        + _mensagens(raiz, "ListaMensagemRetornoLote"),
        alertas=_mensagens(raiz, "ListaMensagemAlertaRetorno"),
        nfses=tuple(_nfse(comp) for comp in raiz.iter(_q("CompNfse"))),
        protocolo=_texto(raiz, "Protocolo"),
        numero_lote=_texto(raiz, "NumeroLote"),
        data_recebimento=_texto(raiz, "DataRecebimento"),
        situacao_lote=None if situacao is None else SituacaoLote(situacao),
        data_hora_cancelamento=_texto(
            raiz, "RetCancelamento", "NfseCancelamento", "Confirmacao", "DataHora"
        ),
    )
    return replace(parcial, sucesso=_sucesso(operacao, parcial))
