"""O motor do CT-e na distribuição DF-e (`CTeDistribuicaoDFe`, NT CT-e 2015.002 v1.00a).

Fonte: a NT CT-e 2015.002 v1.00a ("Web Service de Distribuição de DF-e de Interesse dos Atores do CT-e (PF ou
PJ)") e o pacote `PL_CTeDistDFe_100` (`src/notasbr/schemas/cte-distdfe-1.00`), os dois do Portal SVRS do CT-e,
com cópia e SHA-256 em `sources/oficiais/cte-distdfe-2026-12-13` e no `sources/manifest.yaml`. As regras de NSU,
lacuna, espera, retomada e concorrência são as comuns (`app.recebidos.distribuicao`), conferidas nesta NT (§2.4 a
§2.6 dizem o mesmo que a da NF-e e a do MDF-e). O que é próprio do CT-e:

| O quê | CT-e | Fonte |
|---|---|---|
| pedido | `distDFeInt` 1.00, namespace `.../cte`, `cUFAutor` **obrigatório**, `distNSU` ou `consNSU` (sem consulta por chave) | NT §2.1 (A01-A10), `distDFeInt_v1.00.xsd` |
| retorno | `retDistDFeInt` 1.00 validado em `retDistDFeInt_v1.00.xsd` antes de ser lido | NT §2.2 (B01-B13) |
| conteúdo do `docZip` | `cteProc`, `cteSimpProc`, `cteOSProc` e `procEventoCTe` | `app.recebidos.leitura_cte` |
| lote | até 50 documentos em ordem crescente de NSU | NT §2.5 |
| sem documentos | 137, ou `ultNSU == maxNSU`: espera de uma hora ("aguardar um tempo mínimo de uma hora") | NT §2.5 |
| lacuna | `consNSU`; 137 = "o Ambiente Nacional não gerou o NSU e o interessado deve desconsiderá-lo" | NT §2.6 |
| consumo indevido | `656` ("Rejeição: Consumo Indevido"); a NT (§2.11) **não fixa prazo**: o motor repete o piso de uma hora da §2.5 | escolha operacional, declarada |
| `docZip` ilegível | o documento fica de fora e o NSU vira lacuna, pedível por `consNSU` | regra 3 comum |
| serviço, método | `CTeDistribuicaoDFe`, `cteDistDFeInteresse`, síncrono | NT §2; envelope em `app.core.servicos_soap.CTE_DISTRIBUICAO_DFE` |
| endereço | Ambiente Nacional do CT-e, "Relação de Serviços Web" do Portal do CT-e | NT §2.12, `data/endpoints_an.json` |

**`cUFAutor`.** O XSD do CT-e o exige (`TCodUfIBGE`, "Código da UF do Autor"); a NT não diz de onde ele vem nem
valida a UF contra nada (nenhuma regra H01-H06 o cita). A UF não sai do CNPJ nem do controle de NSU, então quem
sincroniza informa a sigla (`uf_autor` do `/v2/recebidos/sincronizar`), convertida para o código IBGE pela tabela
oficial (`app.core.ufs`). O `MOTOR` sem UF recusa montar o pedido: `com_uf` devolve o motor de uma chamada.

O pedido **não é assinado** (o XSD não tem `ds:Signature`): a autenticação é o certificado no mTLS (NT §2, "a
empresa será autenticada pelo CNPJ base").
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from functools import partial

from lxml import etree

from app.core import servicos_soap
from app.core.erro_seguro import falha_do_xsd
from app.core.ufs import codigo_de
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe, descomprimir_doc_zip
from app.nfe.validacao import ErroValidacaoNFe
from app.recebidos import leitura_cte
from app.recebidos.conteudo import schema
from app.recebidos.distribuicao import Motor
from notasbr.cadastros import CnpjAlfanumericoNaoAceito, exigir_cnpj_numerico

DOCUMENTO = "cte"
NS = leitura_cte.NS
VERSAO = "1.00"
PASTA_SCHEMAS = "cte-distdfe-1.00"
SCHEMA_PEDIDO = "distDFeInt_v1.00.xsd"
SCHEMA_RETORNO = "retDistDFeInt_v1.00.xsd"
#: `TCnpj` do `tiposDistDFe_v1.00.xsd` (PL_CTeDistDFe_100, `sources/oficiais/cte-distdfe-2026-12-13/`) ainda só
#: aceita dígitos: CNPJ alfanumérico não consulta a distribuição do CT-e até sair leiaute novo.
LEIAUTE = "da distribuição DF-e do CT-e (PL_CTeDistDFe_100, distDFeInt v1.00)"
#: NT CT-e 2015.002 §2.11 e §3: "656 Rejeição: Consumo Indevido".
CSTAT_CONSUMO_INDEVIDO = "656"
#: NT CT-e 2015.002 §2.11 não fixa prazo para o 656: piso operacional de uma hora, o mesmo da §2.5.
ESPERA_CONSUMO_INDEVIDO = timedelta(hours=1)
_NS = {"cte": NS}


class PedidoForaDoLeiaute(ValueError):
    """O pedido montado não valida no `distDFeInt_v1.00.xsd` do CT-e (ou falta a UF do autor)."""


def nsu_15(valor: str, *, rotulo: str) -> str:
    """NSU no formato `TNSU` (`[0-9]{15}`): até 15 dígitos, completado com zeros à esquerda."""
    if not (valor.isascii() and valor.isdigit()) or len(valor) > 15:
        raise PedidoForaDoLeiaute(f"{rotulo} precisa ter até 15 dígitos: {valor!r}")
    return valor.zfill(15)


def _montar(*, cnpj: str, ambiente: str, uf: str | None, grupo: str, campo: str, nsu: str) -> bytes:
    if uf is None:
        raise PedidoForaDoLeiaute(
            "o distDFeInt do CT-e exige cUFAutor: informe a UF do autor (motor de `com_uf`)"
        )
    try:
        cnpj = exigir_cnpj_numerico(cnpj, leiaute=LEIAUTE)
    except CnpjAlfanumericoNaoAceito as erro:
        raise PedidoForaDoLeiaute(str(erro)) from erro
    raiz = etree.Element(f"{{{NS}}}distDFeInt", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS}}}cUFAutor").text = codigo_de(uf)
    etree.SubElement(raiz, f"{{{NS}}}CNPJ").text = cnpj
    etree.SubElement(etree.SubElement(raiz, f"{{{NS}}}{grupo}"), f"{{{NS}}}{campo}").text = nsu_15(
        nsu, rotulo=campo
    )
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz, encoding="utf-8")
    xsd = schema(PASTA_SCHEMAS, SCHEMA_PEDIDO)
    if not xsd.validate(raiz):
        raise PedidoForaDoLeiaute(
            f"pedido recusado por {SCHEMA_PEDIDO}: {falha_do_xsd(xsd.error_log.last_error)}"
        )
    return xml


def montar_dist_nsu(*, cnpj: str, ult_nsu: str, ambiente: str, uf: str | None = None) -> bytes:
    """`distNSU`: o lote seguinte ao último NSU recebido (NT §2.4 a.1 e §2.5)."""
    return _montar(
        cnpj=cnpj, ambiente=ambiente, uf=uf, grupo="distNSU", campo="ultNSU", nsu=ult_nsu
    )


def montar_cons_nsu(*, cnpj: str, nsu: str, ambiente: str, uf: str | None = None) -> bytes:
    """`consNSU`: um NSU específico, para fechar lacuna (NT §2.4 a.2 e §2.6)."""
    return _montar(cnpj=cnpj, ambiente=ambiente, uf=uf, grupo="consNSU", campo="NSU", nsu=nsu)


def interpretar_retorno(raiz: etree._Element) -> ResultadoDistDFe:
    """Lê o `retDistDFeInt` do CT-e já validado no XSD. `docZip` ilegível fica de fora (vira lacuna)."""

    def texto(campo: str) -> str:
        # Os quatro campos são obrigatórios no `retDistDFeInt_v1.00.xsd`, já conferido antes desta leitura.
        return (raiz.findtext(f"cte:{campo}", namespaces=_NS) or "").strip()

    documentos: list[DocumentoDFe] = []
    ilegiveis: list[str] = []
    nos = list(raiz.iterfind("cte:loteDistDFeInt/cte:docZip", namespaces=_NS))
    for no in nos:
        try:
            xml = descomprimir_doc_zip((no.text or "").strip())
        except ErroValidacaoNFe:
            ilegiveis.append(no.get("NSU") or "")
            continue
        documentos.append(
            DocumentoDFe(nsu=no.get("NSU") or "", schema=no.get("schema") or "", xml=xml)
        )
    return ResultadoDistDFe(
        cstat=texto("cStat"),
        motivo=texto("xMotivo"),
        ultimo_nsu=texto("ultNSU"),
        max_nsu=texto("maxNSU"),
        documentos=tuple(documentos),
        ilegiveis=tuple(ilegiveis),
        nsus=tuple(no.get("NSU") or "" for no in nos),
    )


MOTOR = Motor(
    documento=DOCUMENTO,
    servico=servicos_soap.CTE_DISTRIBUICAO_DFE,
    montar_dist_nsu=montar_dist_nsu,
    montar_cons_nsu=montar_cons_nsu,
    schema_retorno=(PASTA_SCHEMAS, SCHEMA_RETORNO),
    interpretar=interpretar_retorno,
    ler=leitura_cte.ler,
    cstat_consumo_indevido=CSTAT_CONSUMO_INDEVIDO,
    espera_consumo_indevido=ESPERA_CONSUMO_INDEVIDO,
    leiaute_cnpj_numerico=LEIAUTE,
)


def com_uf(uf: str) -> Motor:
    """O motor de uma sincronização: os dois pedidos levam o `cUFAutor` da sigla `uf` (tabela do IBGE)."""
    codigo_de(uf)  # sigla fora da tabela oficial é recusada antes de qualquer pedido
    return replace(
        MOTOR,
        montar_dist_nsu=partial(montar_dist_nsu, uf=uf),
        montar_cons_nsu=partial(montar_cons_nsu, uf=uf),
    )


__all__ = [
    "CSTAT_CONSUMO_INDEVIDO",
    "DOCUMENTO",
    "ESPERA_CONSUMO_INDEVIDO",
    "MOTOR",
    "NS",
    "PedidoForaDoLeiaute",
    "com_uf",
    "interpretar_retorno",
    "montar_cons_nsu",
    "montar_dist_nsu",
]
