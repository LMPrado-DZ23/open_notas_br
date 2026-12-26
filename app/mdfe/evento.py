"""Eventos do MDF-e 3.00: cancelamento, encerramento, inclusão de condutor e de DF-e (emitente), pagamento da
operação (110116, emitente) e confirmação do serviço (110117, **contratante**).

Tudo aqui vem de duas fontes, e nenhuma é a memória:

| O quê | Valor | Onde está fixado |
|---|---|---|
| parte genérica (`eventoMDFe`) | ordem e tipos de `infEvento` | `eventoMDFeTiposBasico_v3.00.xsd` |
| cancelamento `110111` | `evCancMDFe`, `descEvento` = `Cancelamento` | `evCancMDFe_v3.00.xsd` |
| encerramento `110112` | `evEncMDFe`, `descEvento` = `Encerramento` | `evEncMDFe_v3.00.xsd` |
| inclusão de condutor `110114` | `evIncCondutorMDFe`, `descEvento` = `Inclusao Condutor` | `evIncCondutorMDFe_v3.00.xsd` |
| inclusão de DF-e `110115` | `evIncDFeMDFe`, `descEvento` = `Inclusao DF-e` | `evInclusaoDFeMDFe_v3.00.xsd` |
| pagamento da operação `110116` | `evPagtoOperMDFe`, `descEvento` = `Pagamento Operacao MDF-e` | `evPagtoOperMDFe_v3.00.xsd` (MOC 6.5) |
| confirmação do serviço `110117` | `evConfirmaServMDFe`, `descEvento` = `Confirmacao Servico Transporte` | `evConfirmaServMDFe_v3.00.xsd` (MOC 6.6) |
| alteração do pagamento `110118` | `evAlteracaoPagtoServMDFe`, `descEvento` = `Alteracao Pagamento Servico MDFe` | `evAlteracaoPagtoServMDFe_v3.00.xsd` (MOC 6.7) |
| serviço, método e wrapper | `MDFeRecepcaoEvento`, `mdfeRecepcaoEvento`, `mdfeDadosMsg` | MOC MDF-e 3.00b, itens 4.2 e 5 |
| formação do `Id` | `ID` + tipo + chave + sequência em 2 (até 99) ou 3 dígitos | MOC MDF-e 3.00b, item 5.1.1 (GP04) |

Duas armadilhas do leiaute, as duas descobertas lendo o schema:

- o arquivo do evento de DF-e chama `evInclusaoDFeMDFe`, mas o **elemento** é `evIncDFeMDFe`;
- `detEvento` é `xs:any processContents="skip"`: o schema do `eventoMDFe` **não valida** a parte específica.
  Validar só o envelope deixaria passar um `evCancMDFe` torto; por isso `_validar` confere também o filho de
  `detEvento` contra o XSD do tipo (é o que o autorizador faz na regra J06 do MOC).

O que este módulo não faz: decidir se o evento é permitido (prazo de 24 horas do cancelamento, MDF-e já
encerrado, CPF com dígito inválido). Essas regras são do autorizador e voltam com `cStat` e motivo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from lxml import etree

from app.core import servicos_soap
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.cte.comum import chave_possivel
from app.mdfe import rodoviario
from app.nfe.transporte import ClienteSefaz, RespostaSefaz
from notasbr.cadastros import PADRAO_CNPJ
from notasbr.chave import PADRAO_CHAVE

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
#: Envelope, action e retorno do serviço: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.MDFE_RECEPCAO_EVENTO
VERSAO = "3.00"

TIPO_CANCELAMENTO = "110111"
TIPO_ENCERRAMENTO = "110112"
TIPO_INCLUSAO_CONDUTOR = "110114"
TIPO_INCLUSAO_DFE = "110115"
TIPO_PAGAMENTO_OPERACAO = "110116"
TIPO_CONFIRMACAO_SERVICO = "110117"
TIPO_ALTERACAO_PAGAMENTO = "110118"

DESC_CANCELAMENTO = "Cancelamento"
DESC_ENCERRAMENTO = "Encerramento"
DESC_INCLUSAO_CONDUTOR = "Inclusao Condutor"
#: O XSD aceita `Inclusão DF-e` e `Inclusao DF-e`; a forma sem acento não depende de como o assinador
#: serializa caracteres fora do ASCII.
DESC_INCLUSAO_DFE = "Inclusao DF-e"
DESC_PAGAMENTO_OPERACAO = "Pagamento Operacao MDF-e"
DESC_CONFIRMACAO_SERVICO = "Confirmacao Servico Transporte"
DESC_ALTERACAO_PAGAMENTO = "Alteracao Pagamento Servico MDFe"

#: Schema da parte específica, por tipo de evento (MOC, regra J06: tpEvento + versaoEvento escolhem o schema).
SCHEMA_DO_TIPO = {
    TIPO_CANCELAMENTO: "evCancMDFe_v3.00.xsd",
    TIPO_ENCERRAMENTO: "evEncMDFe_v3.00.xsd",
    TIPO_INCLUSAO_CONDUTOR: "evIncCondutorMDFe_v3.00.xsd",
    TIPO_INCLUSAO_DFE: "evInclusaoDFeMDFe_v3.00.xsd",
    TIPO_PAGAMENTO_OPERACAO: "evPagtoOperMDFe_v3.00.xsd",
    TIPO_CONFIRMACAO_SERVICO: "evConfirmaServMDFe_v3.00.xsd",
    TIPO_ALTERACAO_PAGAMENTO: "evAlteracaoPagtoServMDFe_v3.00.xsd",
}
SCHEMA_EVENTO = "eventoMDFe_v3.00.xsd"

JUSTIFICATIVA_MIN = 15
JUSTIFICATIVA_MAX = 255
NOME_MIN = 2
NOME_MAX = 60
SEQUENCIA_MAX = 999
#: `nSeqEvento` permitido por tipo quando o MOC limita abaixo de 999: pagamento da operação (=1, §6.5.1 K01) e
#: confirmação do serviço (1 a 99, §6.6.1 K01) e alteração do pagamento (1 a 99, §6.7.1 K01), rejeição 636.
SEQUENCIA_MAX_DO_TIPO = {"110116": 1, "110117": 99, "110118": 99}

#: Padrões de `tiposGeralMDFe_v3.00.xsd` (TChMDFe/TChNFe, TCnpj, TCpf, TProt, TCodMunIBGE). Chave e CNPJ vêm da função
#: comum (`notasbr.chave`, `notasbr.cadastros`): mesma expressão do XSD, com o CNPJ alfanumérico.
PADRAO_CPF = r"[0-9]{11}"
PADRAO_PROTOCOLO = r"[0-9]{15}"
PADRAO_MUNICIPIO = r"[0-9]{7}"


class ErroEventoMDFe(ValueError):
    """Evento fora do que o leiaute aceita: chave torta, motivo curto, sequência inválida."""


@dataclass(frozen=True, slots=True)
class Cancelamento:
    """Pedido de cancelamento (`evCancMDFe`)."""

    justificativa: str


@dataclass(frozen=True, slots=True)
class Encerramento:
    """Pedido de encerramento (`evEncMDFe`): quando e onde a viagem terminou."""

    data: date
    c_uf: str
    c_mun: str


@dataclass(frozen=True, slots=True)
class InclusaoCondutor:
    """Pedido de inclusão de condutor (`evIncCondutorMDFe`)."""

    nome: str
    cpf: str


@dataclass(frozen=True, slots=True)
class DocumentoIncluido:
    """Um `infDoc` da inclusão de DF-e: a NF-e e o município onde ela será descarregada."""

    c_mun_descarga: str
    x_mun_descarga: str
    chave_nfe: str


@dataclass(frozen=True, slots=True)
class InclusaoDFe:
    """Pedido de inclusão de DF-e (`evIncDFeMDFe`), para MDF-e com carregamento posterior."""

    c_mun_carrega: str
    x_mun_carrega: str
    documentos: tuple[DocumentoIncluido, ...]


@dataclass(frozen=True, slots=True)
class PagamentoOperacao:
    """Pedido de pagamento da operação de transporte (`evPagtoOperMDFe`, 110116): o `infPag` informado tarde."""

    quantidade_viagens: int
    numero_viagem: int
    pagamentos: tuple[rodoviario.Pagamento, ...]


@dataclass(frozen=True, slots=True)
class AlteracaoPagamento:
    """Pedido de alteração do pagamento do serviço (`evAlteracaoPagtoServMDFe`, 110118): um `infPag` (MOC 1-1)."""

    pagamento: rodoviario.Pagamento


Pedido = (
    Cancelamento
    | Encerramento
    | InclusaoCondutor
    | InclusaoDFe
    | PagamentoOperacao
    | AlteracaoPagamento
)

TIPO_DO_PEDIDO: dict[type, str] = {
    AlteracaoPagamento: TIPO_ALTERACAO_PAGAMENTO,
    PagamentoOperacao: TIPO_PAGAMENTO_OPERACAO,
    Cancelamento: TIPO_CANCELAMENTO,
    Encerramento: TIPO_ENCERRAMENTO,
    InclusaoCondutor: TIPO_INCLUSAO_CONDUTOR,
    InclusaoDFe: TIPO_INCLUSAO_DFE,
}


def _assinar(xml: bytes, certificado: Any) -> bytes:
    from app.nfe.assinatura import assinar_nfe

    return assinar_nfe(xml, certificado)


@lru_cache(maxsize=8)
def _schema(arquivo: str) -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / "mdfe-3.00" / arquivo), parser))


def _validar(xml: bytes) -> None:
    """Valida o evento no XSD genérico **e** a parte específica no XSD do tipo.

    O segundo passo não é zelo: `detEvento` é `xs:any` com `processContents="skip"`, então o primeiro schema
    aceita qualquer coisa ali dentro.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    raiz = etree.fromstring(xml, parser)
    generico = _schema(SCHEMA_EVENTO)
    if not generico.validate(raiz):
        raise ErroEventoMDFe(
            f"evento recusado pelo schema: {falha_do_xsd(generico.error_log.last_error)}"
        )

    tipo = raiz.findtext(f"{{{NS_MDFE}}}infEvento/{{{NS_MDFE}}}tpEvento") or ""
    arquivo = SCHEMA_DO_TIPO.get(tipo)
    if arquivo is None:
        raise ErroEventoMDFe(f"tipo de evento sem schema neste motor: {tipo!r}")
    detalhe = raiz.find(f"{{{NS_MDFE}}}infEvento/{{{NS_MDFE}}}detEvento")
    # O schema genérico já garantiu `detEvento` com exatamente um filho.
    especifico = etree.fromstring(etree.tostring(detalhe[0]), parser)
    schema = _schema(arquivo)
    if not schema.validate(especifico):
        raise ErroEventoMDFe(
            f"detalhe do evento {tipo} recusado pelo schema: {falha_do_xsd(schema.error_log.last_error)}"
        )


def _agora() -> str:
    """Data do evento no fuso de Brasília, no formato `TDateTimeUTC` do leiaute."""
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")


def _exigir(padrao: str, valor: str, rotulo: str) -> str:
    if not re.fullmatch(padrao, valor):
        raise ErroEventoMDFe(f"{rotulo} fora do formato do leiaute ({padrao}): {valor!r}")
    return valor


def _texto(valor: str, *, minimo: int, maximo: int, rotulo: str) -> str:
    """Normaliza espaços (o `TString` recusa espaço nas pontas) e confere o tamanho do schema."""
    texto = " ".join(valor.split())
    if not (minimo <= len(texto) <= maximo):
        raise ErroEventoMDFe(
            f"{rotulo} precisa ter de {minimo} a {maximo} caracteres: {len(texto)}"
        )
    return texto


def identificador(*, tipo: str, chave: str, n_seq: int) -> str:
    """`Id` do `infEvento`: sequência em 2 dígitos até 99 e em 3 a partir de 100 (MOC 5.1.1, GP04)."""
    largura = 2 if n_seq <= 99 else 3
    return f"ID{tipo}{chave}{n_seq:0{largura}d}"


def _cabecalho_evento(
    *, chave: str, tipo: str, cnpj: str, n_seq: int, ambiente: str, dh_evento: str | None
) -> tuple[etree._Element, etree._Element]:
    _exigir(PADRAO_CHAVE, chave, "chave do MDF-e")
    # O CNPJ é do emitente gravado, nunca literal: hardcodar aqui emitiria evento em nome de outra empresa.
    _exigir(PADRAO_CNPJ, cnpj, "CNPJ do autor")
    if ambiente not in ("1", "2"):
        raise ErroEventoMDFe(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    maximo = SEQUENCIA_MAX_DO_TIPO.get(tipo, SEQUENCIA_MAX)
    if not 1 <= n_seq <= maximo:
        # `nSeqEvento` é `[0-9]{1,3}` no schema; alguns tipos têm limite menor (rejeição 636).
        raise ErroEventoMDFe(
            f"rejeição 636: sequência do evento {tipo} vai de 1 a {maximo}: {n_seq}"
        )

    raiz = etree.Element(f"{{{NS_MDFE}}}eventoMDFe", nsmap={None: NS_MDFE}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS_MDFE}}}infEvento")
    inf.set("Id", identificador(tipo=tipo, chave=chave, n_seq=n_seq))
    # Órgão de recepção: a UF do emitente, que são os dois primeiros dígitos da chave (tabela do IBGE).
    etree.SubElement(inf, f"{{{NS_MDFE}}}cOrgao").text = chave[:2]
    etree.SubElement(inf, f"{{{NS_MDFE}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS_MDFE}}}CNPJ").text = cnpj
    etree.SubElement(inf, f"{{{NS_MDFE}}}chMDFe").text = chave
    etree.SubElement(inf, f"{{{NS_MDFE}}}dhEvento").text = dh_evento or _agora()
    etree.SubElement(inf, f"{{{NS_MDFE}}}tpEvento").text = tipo
    etree.SubElement(inf, f"{{{NS_MDFE}}}nSeqEvento").text = str(n_seq)
    det = etree.SubElement(inf, f"{{{NS_MDFE}}}detEvento")
    det.set("versaoEvento", VERSAO)
    return raiz, det


def _serializar(raiz: etree._Element) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz, encoding="utf-8")


def _protocolo(protocolo: str) -> str:
    # Sem protocolo não há autorização sobre a qual registrar o evento.
    return _exigir(PADRAO_PROTOCOLO, protocolo.strip(), "protocolo de autorização do MDF-e")


def montar_cancelamento(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    justificativa: str,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de cancelamento (ainda **sem** assinatura)."""
    texto = _texto(
        justificativa, minimo=JUSTIFICATIVA_MIN, maximo=JUSTIFICATIVA_MAX, rotulo="justificativa"
    )
    numero = _protocolo(protocolo)
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_CANCELAMENTO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evCancMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_CANCELAMENTO
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    etree.SubElement(dados, f"{{{NS_MDFE}}}xJust").text = texto
    return _serializar(raiz)


def montar_encerramento(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    data: date,
    c_uf: str,
    c_mun: str,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de encerramento (ainda **sem** assinatura).

    `indEncPorTerceiro` fica de fora: ele marca encerramento feito por transportador terceiro, diferente do
    emitente, e este motor só registra evento em nome de quem emitiu.
    """
    numero = _protocolo(protocolo)
    _exigir(r"[0-9]{2}", c_uf, "UF de encerramento")
    _exigir(PADRAO_MUNICIPIO, c_mun, "município de encerramento")
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_ENCERRAMENTO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evEncMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_ENCERRAMENTO
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    etree.SubElement(dados, f"{{{NS_MDFE}}}dtEnc").text = data.isoformat()
    etree.SubElement(dados, f"{{{NS_MDFE}}}cUF").text = c_uf
    etree.SubElement(dados, f"{{{NS_MDFE}}}cMun").text = c_mun
    return _serializar(raiz)


def montar_inclusao_condutor(
    *,
    chave: str,
    cnpj: str,
    nome: str,
    cpf: str,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de inclusão de condutor (ainda **sem** assinatura)."""
    texto = _texto(nome, minimo=NOME_MIN, maximo=NOME_MAX, rotulo="nome do condutor")
    _exigir(PADRAO_CPF, cpf, "CPF do condutor")
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_INCLUSAO_CONDUTOR,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evIncCondutorMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_INCLUSAO_CONDUTOR
    condutor = etree.SubElement(dados, f"{{{NS_MDFE}}}condutor")
    etree.SubElement(condutor, f"{{{NS_MDFE}}}xNome").text = texto
    etree.SubElement(condutor, f"{{{NS_MDFE}}}CPF").text = cpf
    return _serializar(raiz)


def montar_inclusao_dfe(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    c_mun_carrega: str,
    x_mun_carrega: str,
    documentos: tuple[DocumentoIncluido, ...],
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de inclusão de DF-e (ainda **sem** assinatura)."""
    numero = _protocolo(protocolo)
    _exigir(PADRAO_MUNICIPIO, c_mun_carrega, "município de carregamento")
    carrega = _texto(
        x_mun_carrega, minimo=NOME_MIN, maximo=NOME_MAX, rotulo="nome do município de carregamento"
    )
    if not documentos:
        raise ErroEventoMDFe("inclusão de DF-e exige ao menos um documento")
    linhas = [
        (
            _exigir(PADRAO_MUNICIPIO, doc.c_mun_descarga, "município de descarga"),
            _texto(
                doc.x_mun_descarga,
                minimo=NOME_MIN,
                maximo=NOME_MAX,
                rotulo="nome do município de descarga",
            ),
            _nfe_incluida(doc.chave_nfe),
        )
        for doc in documentos
    ]

    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_INCLUSAO_DFE,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evIncDFeMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_INCLUSAO_DFE
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    etree.SubElement(dados, f"{{{NS_MDFE}}}cMunCarrega").text = c_mun_carrega
    etree.SubElement(dados, f"{{{NS_MDFE}}}xMunCarrega").text = carrega
    for c_mun, x_mun, chave_nfe in linhas:
        item = etree.SubElement(dados, f"{{{NS_MDFE}}}infDoc")
        etree.SubElement(item, f"{{{NS_MDFE}}}cMunDescarga").text = c_mun
        etree.SubElement(item, f"{{{NS_MDFE}}}xMunDescarga").text = x_mun
        etree.SubElement(item, f"{{{NS_MDFE}}}chNFe").text = chave_nfe
    return _serializar(raiz)


def _nfe_incluida(chave: str) -> str:
    """K10 (709): DV, modelo 55, ano e mês (MOC MDF-e 3.00b, Visão Geral, p. 58)."""
    if not chave_possivel(_exigir(PADRAO_CHAVE, chave, "chave da NF-e"), "55"):
        raise ErroEventoMDFe(
            "rejeição 709: chave de acesso da NF-e inválida (dígito verificador, UF, ano, mês, CNPJ, número ou forma de "
            f"emissão impossível, ou modelo diferente de 55) [chNFe: {chave}]"
        )
    return chave


def montar_pagamento_operacao(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    quantidade_viagens: int,
    numero_viagem: int,
    pagamentos: tuple[rodoviario.Pagamento, ...],
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de pagamento da operação (110116), ainda **sem** assinatura."""
    numero = _protocolo(protocolo)
    for rotulo, valor in (("qtdViagens", quantidade_viagens), ("nroViagem", numero_viagem)):
        if not 1 <= valor <= 99999:
            raise ErroEventoMDFe(f"{rotulo} vai de 1 a 99999 (5 dígitos no XSD): {valor}")
    if not pagamentos:
        raise ErroEventoMDFe("pagamento da operação exige ao menos um infPag")
    if any(pagamento.alto_desempenho for pagamento in pagamentos):
        raise ErroEventoMDFe(
            "indAltoDesemp não existe no leiaute do evento de pagamento da operação"
        )
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_PAGAMENTO_OPERACAO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evPagtoOperMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_PAGAMENTO_OPERACAO
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    viagens = etree.SubElement(dados, f"{{{NS_MDFE}}}infViagens")
    etree.SubElement(viagens, f"{{{NS_MDFE}}}qtdViagens").text = f"{quantidade_viagens:05d}"
    etree.SubElement(viagens, f"{{{NS_MDFE}}}nroViagem").text = f"{numero_viagem:05d}"
    for pagamento in pagamentos:
        rodoviario.xml_pagamento(dados, pagamento)
    return _serializar(raiz)


def montar_alteracao_pagamento(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    pagamento: rodoviario.Pagamento,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de alteração do pagamento (110118), ainda **sem** assinatura."""
    numero = _protocolo(protocolo)
    if pagamento.alto_desempenho:
        raise ErroEventoMDFe(
            "indAltoDesemp não existe no leiaute do evento de alteração do pagamento"
        )
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_ALTERACAO_PAGAMENTO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evAlteracaoPagtoServMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_ALTERACAO_PAGAMENTO
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    rodoviario.xml_pagamento(dados, pagamento)
    return _serializar(raiz)


def montar_confirmacao_servico(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoMDFe` de confirmação do serviço (110117), ainda **sem** assinatura."""
    numero = _protocolo(protocolo)
    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_CONFIRMACAO_SERVICO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_MDFE}}}evConfirmaServMDFe")
    etree.SubElement(dados, f"{{{NS_MDFE}}}descEvento").text = DESC_CONFIRMACAO_SERVICO
    etree.SubElement(dados, f"{{{NS_MDFE}}}nProt").text = numero
    return _serializar(raiz)


def _de_cancelamento(pedido: Cancelamento, comum: dict[str, Any], protocolo: str) -> bytes:
    return montar_cancelamento(protocolo=protocolo, justificativa=pedido.justificativa, **comum)


def _de_encerramento(pedido: Encerramento, comum: dict[str, Any], protocolo: str) -> bytes:
    return montar_encerramento(
        protocolo=protocolo, data=pedido.data, c_uf=pedido.c_uf, c_mun=pedido.c_mun, **comum
    )


def _de_condutor(pedido: InclusaoCondutor, comum: dict[str, Any], protocolo: str) -> bytes:
    # O leiaute do condutor não leva `nProt`: o protocolo é ignorado de propósito.
    return montar_inclusao_condutor(nome=pedido.nome, cpf=pedido.cpf, **comum)


def _de_dfe(pedido: InclusaoDFe, comum: dict[str, Any], protocolo: str) -> bytes:
    return montar_inclusao_dfe(
        protocolo=protocolo,
        c_mun_carrega=pedido.c_mun_carrega,
        x_mun_carrega=pedido.x_mun_carrega,
        documentos=pedido.documentos,
        **comum,
    )


def _de_pagamento(pedido: PagamentoOperacao, comum: dict[str, Any], protocolo: str) -> bytes:
    return montar_pagamento_operacao(
        protocolo=protocolo,
        quantidade_viagens=pedido.quantidade_viagens,
        numero_viagem=pedido.numero_viagem,
        pagamentos=pedido.pagamentos,
        **comum,
    )


def _de_alteracao(pedido: AlteracaoPagamento, comum: dict[str, Any], protocolo: str) -> bytes:
    return montar_alteracao_pagamento(protocolo=protocolo, pagamento=pedido.pagamento, **comum)


_MONTADORES: dict[type, Any] = {
    AlteracaoPagamento: _de_alteracao,
    PagamentoOperacao: _de_pagamento,
    Cancelamento: _de_cancelamento,
    Encerramento: _de_encerramento,
    InclusaoCondutor: _de_condutor,
    InclusaoDFe: _de_dfe,
}


def montar(
    pedido: Pedido,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    n_seq: int = 1,
    ambiente: str,
    dh_evento: str | None = None,
) -> bytes:
    """Monta o evento do pedido, qualquer que seja o tipo. É a porta que o serviço usa."""
    comum = {
        "chave": chave,
        "cnpj": cnpj,
        "n_seq": n_seq,
        "ambiente": ambiente,
        "dh_evento": dh_evento,
    }
    return _MONTADORES[type(pedido)](pedido, comum, protocolo)


def detalhe_canonico(xml: bytes | str) -> bytes:
    """O `detEvento` em forma canônica: a identidade do pedido entre duas tentativas.

    Comparar o XML inteiro não serve — `dhEvento` e a assinatura mudam a cada tentativa. O que diz se dois
    eventos pedem a mesma coisa é a parte específica (justificativa, condutor, documentos).
    """
    bruto = xml.encode("utf-8") if isinstance(xml, str) else xml
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    detalhe = etree.fromstring(bruto, parser).find(f"{{{NS_MDFE}}}infEvento/{{{NS_MDFE}}}detEvento")
    return etree.tostring(detalhe, method="c14n")


def assinar(xml: bytes, certificado: Any) -> bytes:
    """Assina o evento e valida nos dois XSD — o schema exige `Signature` dentro do `eventoMDFe`."""
    assinado = _assinar(xml, certificado)
    _validar(assinado)
    return assinado


async def enviar_evento(sefaz: ClienteSefaz, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Envia o evento já assinado. `url` vem da tabela oficial; nenhum literal de endereço aqui."""
    # Procura a tag como ela aparece em bytes (`<Signature xmlns=...>`), não na forma Clark.
    if b"<Signature" not in evento_assinado:
        raise ErroEventoMDFe("evento precisa estar assinado antes do envio")
    return await sefaz.chamar(
        url=url,
        xml_fiscal=evento_assinado,
        servico=SERVICO,
    )


__all__ = [
    "DESC_ALTERACAO_PAGAMENTO",
    "DESC_CANCELAMENTO",
    "DESC_CONFIRMACAO_SERVICO",
    "DESC_ENCERRAMENTO",
    "DESC_INCLUSAO_CONDUTOR",
    "DESC_INCLUSAO_DFE",
    "DESC_PAGAMENTO_OPERACAO",
    "JUSTIFICATIVA_MAX",
    "JUSTIFICATIVA_MIN",
    "NOME_MAX",
    "NOME_MIN",
    "NS_MDFE",
    "PADRAO_CHAVE",
    "PADRAO_CPF",
    "PADRAO_MUNICIPIO",
    "SCHEMA_DO_TIPO",
    "SEQUENCIA_MAX",
    "SEQUENCIA_MAX_DO_TIPO",
    "SERVICO",
    "TIPO_ALTERACAO_PAGAMENTO",
    "TIPO_CANCELAMENTO",
    "TIPO_CONFIRMACAO_SERVICO",
    "TIPO_DO_PEDIDO",
    "TIPO_ENCERRAMENTO",
    "TIPO_INCLUSAO_CONDUTOR",
    "TIPO_INCLUSAO_DFE",
    "TIPO_PAGAMENTO_OPERACAO",
    "AlteracaoPagamento",
    "Cancelamento",
    "DocumentoIncluido",
    "Encerramento",
    "ErroEventoMDFe",
    "InclusaoCondutor",
    "InclusaoDFe",
    "PagamentoOperacao",
    "Pedido",
    "assinar",
    "detalhe_canonico",
    "enviar_evento",
    "identificador",
    "montar",
    "montar_alteracao_pagamento",
    "montar_cancelamento",
    "montar_confirmacao_servico",
    "montar_encerramento",
    "montar_inclusao_condutor",
    "montar_inclusao_dfe",
    "montar_pagamento_operacao",
]
