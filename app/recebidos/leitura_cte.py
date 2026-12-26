"""O que vem dentro de cada `docZip` da distribuição do CT-e, validado no XSD oficial antes de valer.

A NT CT-e 2015.002 v1.00a (§2, tabela de distribuição; §2.2, B13) diz o que o interessado recebe: o **CT-e** e
os eventos de **cancelamento**, **carta de correção**, **EPEC** e **MDF-e autorizado/cancelado**, com `schema`
como `procCTe_v2.00.xsd` e `procEventoCTe_v2.00.xsd` (exemplos da versão da época). Não há resumo: o documento
chega sempre inteiro. Os conteúdos têm XSD oficial no pacote `cte-4.00`:

| Raiz | Schema | Modelo |
|---|---|---|
| `cteProc` | `procCTe_v4.00.xsd` | 57 |
| `cteSimpProc` | `procCTeSimp_v4.00.xsd` | 57 |
| `cteOSProc` | `procCTeOS_v4.00.xsd` | 67 |
| `procEventoCTe` | `procEventoCTe_v4.00.xsd` | 57 e 67 |

**CT-e OS (`cteOSProc`) e CT-e Simplificado (`cteSimpProc`).** A NT é de 2015/2016, anterior aos dois, e não os cita; a
§2.5 diz que "o lote poderá conter qualquer tipo de documento válido". O leitor os aceita porque o conteúdo tem XSD
oficial e recusá-lo tornaria o NSU uma lacuna permanente (o `consNSU` devolveria o mesmo documento). Que o Ambiente
Nacional distribua o modelo 67 e o simplificado **não** está provado por fonte oficial: é escolha declarada, não regra da
NT. A GTV-e fica de fora (sem leitor nem representação): vira lacuna.

Conteúdo com outra raiz, que não valida no schema, ou com protocolo que não é de uso autorizado
(`app.cte.autorizacao.CSTAT_AUTORIZADA`) é recusado aqui (`DocumentoRecebidoInvalido`): quem chama não grava o
documento e o NSU dele vira lacuna.

O valor do item na visão por chave é o `vTPrest` (valor total da prestação do serviço): em `vPrest` no CT-e e no CT-e
OS, em `total` no simplificado. Um evento é registrado quando o `retEventoCTe` traz um dos `cStat` de homologação do evento do
MOC CT-e 4.00 §5 (135, 134 ou 136, `app.cteos.evento_servico.CSTAT_REGISTRADO`); o de `tpEvento` 110111 cancela o
CT-e. Os outros (carta de correção, EPEC, MDF-e autorizado) não mudam a situação: aparecem nos eventos do detalhe.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.cte.autorizacao import CSTAT_AUTORIZADA
from app.cteos.evento_servico import CSTAT_REGISTRADO
from app.recebidos.conteudo import (
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    data,
    decimal,
    grupo,
    obrigatorio,
    raiz,
    schema,
    texto,
)

NS = "http://www.portalfiscal.inf.br/cte"
_NS = {"cte": NS}
PASTA = "cte-4.00"
SCHEMAS: dict[str, tuple[str, str]] = {
    "cteProc": (PASTA, "procCTe_v4.00.xsd"),
    "cteSimpProc": (PASTA, "procCTeSimp_v4.00.xsd"),
    "cteOSProc": (PASTA, "procCTeOS_v4.00.xsd"),
    "procEventoCTe": (PASTA, "procEventoCTe_v4.00.xsd"),
}
#: Elemento do documento dentro do `proc` e onde fica o valor da prestação, por raiz.
_DOCUMENTO = {
    "cteProc": ("CTe", "cte:vPrest/cte:vTPrest"),
    "cteSimpProc": ("CTeSimp", "cte:total/cte:vTPrest"),
    "cteOSProc": ("CTeOS", "cte:vPrest/cte:vTPrest"),
}

_texto = partial(texto, ns=_NS)
_obrigatorio = partial(obrigatorio, ns=_NS)
_grupo = partial(grupo, ns=_NS)


def validar(xml: bytes) -> etree._Element:
    """Raiz do documento, já conferida contra o XSD oficial da raiz."""
    elemento = raiz(xml)
    qname = etree.QName(elemento)
    if qname.namespace != NS or qname.localname not in SCHEMAS:
        raise DocumentoRecebidoInvalido(
            f"conteúdo {qname.localname!r} fora do leiaute da distribuição do CT-e"
        )
    pasta, arquivo = SCHEMAS[qname.localname]
    xsd = schema(pasta, arquivo)
    if not xsd.validate(elemento):
        raise DocumentoRecebidoInvalido(
            f"recusado por {arquivo}: {falha_do_xsd(xsd.error_log.last_error)}"
        )
    return elemento


def _documento(no: etree._Element) -> str:
    return _texto(no, "cte:CNPJ") or _obrigatorio(no, "cte:CPF")


def _conhecimento(elemento: etree._Element) -> NotaRecebida:
    documento, valor = _DOCUMENTO[etree.QName(elemento).localname]
    inf = _grupo(elemento, f"cte:{documento}/cte:infCte")
    prot = _grupo(elemento, "cte:protCTe/cte:infProt")
    chave = _obrigatorio(prot, "cte:chCTe")
    if inf.get("Id") != f"CTe{chave}":
        raise DocumentoRecebidoInvalido(f"a chave do protocolo não é a do {documento} do proc")
    cstat = _obrigatorio(prot, "cte:cStat")
    if cstat not in CSTAT_AUTORIZADA:
        raise DocumentoRecebidoInvalido(f"protocolo {cstat} não é de uso autorizado do CT-e")
    emitente = _grupo(inf, "cte:emit")
    return NotaRecebida(
        tipo="completo",
        chave=chave,
        emitente_documento=_documento(emitente),
        emitente_nome=_obrigatorio(emitente, "cte:xNome"),
        emissao=data(_obrigatorio(inf, "cte:ide/cte:dhEmi")),
        valor=decimal(_obrigatorio(inf, valor)),
        situacao="autorizada",
        protocolo=_texto(prot, "cte:nProt"),
        autorizado_em=data(_obrigatorio(prot, "cte:dhRecbto")),
    )


def _evento(elemento: etree._Element) -> EventoRecebido:
    inf = _grupo(elemento, "cte:eventoCTe/cte:infEvento")
    ret = _grupo(elemento, "cte:retEventoCTe/cte:infEvento")
    return EventoRecebido(
        chave=_obrigatorio(inf, "cte:chCTe"),
        tipo_evento=_obrigatorio(inf, "cte:tpEvento"),
        sequencia=int(_obrigatorio(inf, "cte:nSeqEvento")),
        autor_documento=_documento(inf),
        ocorrido_em=data(_obrigatorio(inf, "cte:dhEvento")),
        protocolo=_texto(ret, "cte:nProt"),
        # `detEvento` é `xs:any`: a descrição mora no grupo do evento (`evCancCTe/descEvento`, ...).
        descricao=_texto(inf, "cte:detEvento/*/cte:descEvento"),
        registrado=_texto(ret, "cte:cStat") in CSTAT_REGISTRADO,
    )


_LEITORES: dict[str, Callable[[etree._Element], NotaRecebida | EventoRecebido]] = {
    "cteProc": _conhecimento,
    "cteSimpProc": _conhecimento,
    "cteOSProc": _conhecimento,
    "procEventoCTe": _evento,
}


def ler(xml: bytes) -> NotaRecebida | EventoRecebido:
    """Valida no XSD oficial e extrai o que a visão por chave precisa."""
    elemento = validar(xml)
    return _LEITORES[etree.QName(elemento).localname](elemento)


def modelo_da_chave(chave: str) -> str:
    """Modelo do documento pela chave de acesso (posições 21-22): `57` CT-e, `67` CT-e OS."""
    return chave[20:22]


__all__ = ["NS", "SCHEMAS", "ler", "modelo_da_chave", "validar"]
