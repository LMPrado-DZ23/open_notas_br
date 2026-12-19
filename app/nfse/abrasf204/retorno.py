"""Leitura dos retornos ABRASF 2.04.

Cada operação tem um elemento de resposta próprio no XSD (manual, itens 7.2.x e 9.2.x). O retorno é
validado contra a errata **antes** de qualquer leitura: campo lido de XML fora do leiaute é palpite.

Erro x alerta, como o XSD define:

- `ListaMensagemRetorno` aparece **no lugar** do resultado (choice): é erro, a operação não foi feita;
- `ListaMensagemRetornoLote` traz erro **por RPS** (`tcMensagemRetornoLote`, com `IdentificacaoRps`);
- `ListaMensagemAlertaRetorno` aparece **junto** de `ListaNfse`: é alerta, a NFS-e foi gerada.

Datas de retorno (`xsd:dateTime`, formato `AAAA-MM-DDTHH:mm:ss` no manual 8.1) ficam como **texto**: o
leiaute não traz fuso, e atribuir um seria inventar o horário do município.

Cada item é lido **só no caminho que o XSD define** para o elemento de resposta (filhos diretos da
raiz ou de `ListaNfse`), nunca por busca em descendentes: uma `ListaMensagemRetorno` dentro de
`Signature/Object` (conteúdo `any` do XMLDSig) não pode transformar nota gerada em falha.

Limite conhecido: a assinatura do município no retorno (`Nfse/Signature`, `NfseCancelamento/Signature`)
**não é verificada**. Verificá-la exigiria o certificado de cada administração municipal, que não está
em nenhuma fonte versionada; a conferência feita aqui é de leiaute e de correspondência com o pedido.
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
    Operacao.SUBSTITUIR_NFSE: "SubstituirNfseResposta",
    Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO: "ConsultarNfseServicoPrestadoResposta",
    Operacao.CONSULTAR_NFSE_SERVICO_TOMADO: "ConsultarNfseServicoTomadoResposta",
    Operacao.CONSULTAR_NFSE_POR_FAIXA: "ConsultarNfseFaixaResposta",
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
    #: CNPJ ou CPF do `Prestador` da declaração que originou a nota.
    prestador: str | None = None
    #: CNPJ ou CPF do tomador e do intermediário da declaração, quando identificados.
    tomador: str | None = None
    intermediario: str | None = None
    #: `(número, CPF/CNPJ)` da nota que o `NfseCancelamento` deste `CompNfse` diz cancelada.
    cancelamento_de: tuple[str, str] | None = None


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
    #: `numero/cpf_cnpj/codigo_municipio` da nota cuja confirmação de cancelamento veio no retorno.
    nfse_cancelada: tuple[str, str, str] | None = None
    #: `NfseSubstituida` do `SubstituirNfse`; a substituta (`NfseSubstituidora`) é a única de `nfses`.
    nfse_substituida: NfseRetornada | None = None
    #: `Pagina` de `ListaNfse` nas consultas por filtro.
    pagina: str | None = None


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


def _cpf_cnpj(raiz: etree._Element, *caminho: str) -> str:
    """`tcCpfCnpj` obrigatório nos caminhos lidos (o XSD já validado garante a presença)."""
    grupo = raiz.find(_q(*caminho, "CpfCnpj"))
    return _texto(grupo, "Cnpj") or _texto(grupo, "Cpf") or ""


def _documento_opcional(raiz: etree._Element, *caminho: str) -> str | None:
    """`CpfCnpj` de um grupo que pode não existir na declaração (tomador e intermediário)."""
    grupo = raiz.find(_q(*caminho, "CpfCnpj"))
    return None if grupo is None else _texto(grupo, "Cnpj") or _texto(grupo, "Cpf")


def _mensagens(raiz: etree._Element, *caminho: str) -> tuple[Mensagem, ...]:
    """`MensagemRetorno` da lista no caminho exato do XSD (`raiz/<caminho>/MensagemRetorno`)."""
    return tuple(
        Mensagem(
            codigo=_texto(item, "Codigo") or "",
            mensagem=_texto(item, "Mensagem") or "",
            correcao=_texto(item, "Correcao"),
            rps=_ident_rps(item, "IdentificacaoRps"),
        )
        for item in raiz.iterfind(_q(*caminho, "MensagemRetorno"))
    )


#: `tcCancelamentoNfse` do XSD 2.04: a confirmação e, dentro dela, a nota que o pedido identifica.
CONFIRMACAO = ("NfseCancelamento", "Confirmacao")
NOTA_CANCELADA = ("Pedido", "InfPedidoCancelamento", "IdentificacaoNfse")


def _nfse(comp: etree._Element) -> NfseRetornada:
    inf = comp.find(_q("Nfse", "InfNfse"))
    # O XSD exige `Nfse/InfNfse` em `tcCompNfse`; a validação anterior garante a presença.
    declaracao = ("DeclaracaoPrestacaoServico", "InfDeclaracaoPrestacaoServico")
    cancelada = comp.find(_q(*CONFIRMACAO, *NOTA_CANCELADA))
    return NfseRetornada(
        numero=_texto(inf, "Numero") or "",
        codigo_verificacao=_texto(inf, "CodigoVerificacao") or "",
        data_emissao=_texto(inf, "DataEmissao") or "",
        xml=etree.tostring(comp, encoding="UTF-8"),
        rps=_ident_rps(inf, *declaracao, "Rps", "IdentificacaoRps"),
        # `NfseCancelamento` é opcional no `CompNfse`, mas a identificação da nota é obrigatória dentro dele.
        cancelada=cancelada is not None,
        cancelamento_de=None
        if cancelada is None
        else (_texto(cancelada, "Numero") or "", _cpf_cnpj(cancelada)),
        prestador=_cpf_cnpj(inf, *declaracao, "Prestador"),
        tomador=_documento_opcional(inf, *declaracao, "TomadorServico", "IdentificacaoTomador"),
        intermediario=_documento_opcional(
            inf, *declaracao, "Intermediario", "IdentificacaoIntermediario"
        ),
    )


def _sucesso(operacao: Operacao, retorno: RetornoAbrasf) -> bool:
    if retorno.erros:
        return False
    if operacao is Operacao.RECEPCIONAR_LOTE_RPS:
        return retorno.protocolo is not None
    if operacao is Operacao.CANCELAR_NFSE:
        return retorno.data_hora_cancelamento is not None
    if operacao is Operacao.CONSULTAR_LOTE_RPS:
        # tsSituacaoLoteRps: só 4 (Processado com Sucesso) é sucesso; 3 com ListaNfse continua erro.
        return retorno.situacao_lote is SituacaoLote.PROCESSADO_COM_SUCESSO and bool(retorno.nfses)
    return bool(retorno.nfses)


def interpretar(operacao: Operacao, xml: bytes) -> RetornoAbrasf:
    """Valida o retorno no XSD da operação e devolve o resultado normalizado."""
    raiz = ler_xml(xml, contexto=f"retorno de {operacao.value}")
    validar(raiz, elemento=ELEMENTO_RESPOSTA[operacao])

    situacao = _texto(raiz, "Situacao")
    # `CompNfse` é filho direto em ConsultarNfseRpsResposta e filho de `ListaNfse` nas demais.
    substituicao = ("RetSubstituicao",)
    compostos = [
        *raiz.iterfind(_q("CompNfse")),
        *raiz.iterfind(_q("ListaNfse", "CompNfse")),
        *raiz.iterfind(_q(*substituicao, "NfseSubstituidora", "CompNfse")),
    ]
    substituida = raiz.find(_q(*substituicao, "NfseSubstituida", "CompNfse"))
    cancelamento = ("RetCancelamento", *CONFIRMACAO)
    pedido = (*cancelamento, *NOTA_CANCELADA)
    identificacao = raiz.find(_q(*pedido))
    parcial = RetornoAbrasf(
        operacao=operacao,
        sucesso=False,
        erros=_mensagens(raiz, "ListaMensagemRetorno")
        + _mensagens(raiz, "ListaMensagemRetornoLote"),
        alertas=_mensagens(raiz, "ListaNfse", "ListaMensagemAlertaRetorno")
        + _mensagens(raiz, *substituicao, "NfseSubstituida", "ListaMensagemAlertaRetorno"),
        nfses=tuple(_nfse(comp) for comp in compostos),
        nfse_substituida=None if substituida is None else _nfse(substituida),
        pagina=_texto(raiz, "ListaNfse", "Pagina"),
        protocolo=_texto(raiz, "Protocolo"),
        numero_lote=_texto(raiz, "NumeroLote"),
        data_recebimento=_texto(raiz, "DataRecebimento"),
        situacao_lote=None if situacao is None else SituacaoLote(situacao),
        data_hora_cancelamento=_texto(raiz, *cancelamento, "DataHora"),
        nfse_cancelada=None
        if identificacao is None
        else (
            _texto(identificacao, "Numero") or "",
            _cpf_cnpj(identificacao),
            _texto(identificacao, "CodigoMunicipio") or "",
        ),
    )
    return replace(parcial, sucesso=_sucesso(operacao, parcial))
