"""Município simulado: o ambiente `simulacao` do contrato v2 (ONB-070) para a NFS-e ABRASF 2.04.

É um **transporte** em processo, sem rede: montagem, assinatura, XSD, envelope e leitura do retorno são os reais, e só a
prefeitura é trocada. As notas saem do próprio pedido, no leiaute oficial, com as marcas da simulação: código de
verificação `SIMULACAO` e razão social do prestador `SIMULACAO - SEM VALOR FISCAL`. Sem memória entre chamadas: serve às
operações síncronas (emissão, lote síncrono, substituição e cancelamento); a consulta responde que o RPS não existe.
"""

from __future__ import annotations

import copy
import hashlib
from datetime import datetime

from lxml import etree

from app.core.fiscal import FUSO_BRASILIA
from app.core.ufs import sigla_de
from app.nfse.abrasf204.driver import CredencialWs
from app.nfse.abrasf204.esquema import NS_NFSE, VERSAO_LEIAUTE, parser_seguro
from app.nfse.abrasf204.soap import NS_SOAP11, NS_WS, Operacao

CODIGO_VERIFICACAO = "SIMULACAO"
MARCA = "SIMULACAO - SEM VALOR FISCAL"
_N = f"{{{NS_NFSE}}}"


def _no(pai: etree._Element, nome: str, texto: str | None = None) -> etree._Element:
    filho = etree.SubElement(pai, f"{_N}{nome}")
    filho.text = texto
    return filho


def _agora() -> str:
    return datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%dT%H:%M:%S")


def _achar(raiz: etree._Element, caminho: str) -> etree._Element:
    """O elemento do pedido, que já saiu validado no XSD."""
    no = raiz.find(".//" + "/".join(f"{_N}{parte}" for parte in caminho.split("/")))
    assert no is not None
    return no


def _texto(raiz: etree._Element, caminho: str) -> str:
    return _achar(raiz, caminho).text or ""


def _numero(rps: etree._Element) -> str:
    """13 dígitos estáveis por prestador, série e RPS, com prefixo 9."""
    partes = (
        _texto(rps, "Prestador/CpfCnpj/Cnpj"),
        _texto(rps, "IdentificacaoRps/Serie"),
        _texto(rps, "IdentificacaoRps/Numero"),
    )
    resumo = int(hashlib.sha256("|".join(partes).encode()).hexdigest(), 16)
    return f"9{resumo % 10**12:012d}"


def _nota(rps: etree._Element, numero: str | None = None) -> etree._Element:
    """`CompNfse` da declaração recebida, com o número dado ou o derivado do RPS."""
    municipio = _texto(rps, "Servico/CodigoMunicipio")
    uf = sigla_de(municipio[:2])
    numero = numero or _numero(rps)
    comp = etree.Element(f"{_N}CompNfse", nsmap={None: NS_NFSE})
    nfse = _no(comp, "Nfse")
    nfse.set("versao", VERSAO_LEIAUTE)
    inf = _no(nfse, "InfNfse")
    inf.set("Id", f"nfse{numero}")
    _no(inf, "Numero", numero)
    _no(inf, "CodigoVerificacao", CODIGO_VERIFICACAO)
    _no(inf, "DataEmissao", _agora())
    valores = _no(inf, "ValoresNfse")
    for nome in ("BaseCalculo", "Aliquota", "ValorIss"):
        _no(valores, nome, "0.00")  # a simulação não apura o ISS
    _no(valores, "ValorLiquidoNfse", _texto(rps, "Valores/ValorServicos"))
    prestador = _no(inf, "PrestadorServico")
    _no(prestador, "RazaoSocial", MARCA)
    endereco = _no(prestador, "Endereco")
    for nome, texto in (
        ("Endereco", MARCA),
        ("Numero", "0"),
        ("Bairro", MARCA),
        ("CodigoMunicipio", municipio),
        ("Uf", uf),
        ("Cep", "00000000"),
    ):
        _no(endereco, nome, texto)
    orgao = _no(inf, "OrgaoGerador")
    _no(orgao, "CodigoMunicipio", municipio)
    _no(orgao, "Uf", uf)
    declaracao = copy.deepcopy(rps)
    declaracao.tag = f"{_N}DeclaracaoPrestacaoServico"
    inf.append(declaracao)
    return comp


def _cancelamento(pai: etree._Element, pedido: etree._Element) -> None:
    cancelamento = _no(pai, "NfseCancelamento")
    cancelamento.set("versao", VERSAO_LEIAUTE)
    confirmacao = _no(cancelamento, "Confirmacao")
    confirmacao.append(copy.deepcopy(pedido))
    _no(confirmacao, "DataHora", _agora())


def _responder(operacao: Operacao, pedido: etree._Element) -> etree._Element:
    def raiz(nome: str) -> etree._Element:
        return etree.Element(f"{_N}{nome}", nsmap={None: NS_NFSE})

    if operacao is Operacao.GERAR_NFSE:
        resposta = raiz("GerarNfseResposta")
        _no(resposta, "ListaNfse").append(_nota(_achar(pedido, "Rps")))
    elif operacao is Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO:
        resposta = raiz("EnviarLoteRpsSincronoResposta")
        _no(resposta, "NumeroLote", _texto(pedido, "NumeroLote"))
        lista = _no(resposta, "ListaNfse")
        for rps in _achar(pedido, "ListaRps"):
            lista.append(_nota(rps))
    elif operacao is Operacao.CANCELAR_NFSE:
        resposta = raiz("CancelarNfseResposta")
        _cancelamento(_no(resposta, "RetCancelamento"), _achar(pedido, "Pedido"))
    elif operacao is Operacao.SUBSTITUIR_NFSE:
        rps, cancelar = _achar(pedido, "Rps"), _achar(pedido, "Pedido")
        resposta = raiz("SubstituirNfseResposta")
        troca = _no(resposta, "RetSubstituicao")
        antiga = _nota(rps, _texto(cancelar, "IdentificacaoNfse/Numero"))
        _cancelamento(antiga, cancelar)
        _no(troca, "NfseSubstituida").append(antiga)
        _no(troca, "NfseSubstituidora").append(_nota(rps))
    else:
        resposta = raiz("ConsultarNfseRpsResposta")
        mensagem = _no(_no(resposta, "ListaMensagemRetorno"), "MensagemRetorno")
        _no(mensagem, "Codigo", "E4")
        _no(mensagem, "Mensagem", "SIMULACAO: RPS nao consta na base de dados")
    return resposta


class MunicipioSimulado:
    """`TransporteSoapAbrasf` em processo."""

    async def enviar(
        self,
        *,
        url: str,
        corpo: bytes,
        acao_soap: str,
        versao_soap: str,
        credencial: CredencialWs | None,
    ) -> bytes:
        operacao = Operacao(acao_soap.rsplit("/", 1)[1])
        dados = etree.fromstring(corpo, parser_seguro()).find(".//nfseDadosMsg")
        assert dados is not None  # `soap.envelopar` sempre escreve
        pedido = etree.fromstring((dados.text or "").encode("utf-8"), parser_seguro())
        envelope = etree.Element(f"{{{NS_SOAP11}}}Envelope", nsmap={"soap": NS_SOAP11})
        retorno = etree.SubElement(
            etree.SubElement(envelope, f"{{{NS_SOAP11}}}Body"), f"{{{NS_WS}}}{operacao}Response"
        )
        etree.SubElement(retorno, "outputXML").text = etree.tostring(
            _responder(operacao, pedido), encoding="unicode"
        )
        return etree.tostring(envelope, encoding="UTF-8", xml_declaration=True)


__all__ = ["CODIGO_VERIFICACAO", "MARCA", "MunicipioSimulado"]
