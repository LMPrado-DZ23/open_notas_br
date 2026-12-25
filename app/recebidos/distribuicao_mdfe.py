"""O motor do MDF-e na distribuição DF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002 v1.03).

As regras de NSU, lacuna, espera, retomada e concorrência são as comuns (`app.recebidos.distribuicao`), conferidas
na NT do MDF-e (§3.4 a §3.6 dizem o mesmo que a da NF-e). O que é próprio do MDF-e:

| O quê | MDF-e | Fonte |
|---|---|---|
| pedido | `distDFeInt` 1.00, namespace `.../mdfe`, sem `cUFAutor` nem consulta por chave | `app.mdfe.dfe`, XSD `mdfe-distdfe-1.00` |
| retorno | `retDistDFeInt` 1.00 validado em `retDistDFeInt_v1.00.xsd` antes de ser lido | NT §3.2 |
| conteúdo do `docZip` | `mdfeProc` e `procEventoMDFe` | `app.recebidos.leitura_mdfe` |
| sem documentos | 137, ou `ultNSU == maxNSU`: espera de uma hora | NT §3.5 |
| consumo indevido | `678`; a NT (§3.11) **não fixa prazo**: o motor repete o piso de uma hora da §3.5 | escolha operacional, declarada |
| `docZip` ilegível | o documento fica de fora e o NSU vira lacuna, pedível por `consNSU` | regra 3 comum |

O `/v1` (`app.mdfe.dfe_servico`) recusa o lote inteiro quando um `docZip` é ilegível; aqui ele vira lacuna, como na
NF-e: recusar o lote travaria a distribuição para sempre, porque o mesmo pedido devolve o mesmo lote. Os dois
caminhos dividem o mesmo controle de NSU (mesma tabela, mesmo escopo, mesma trava).
"""

from __future__ import annotations

from datetime import timedelta

from lxml import etree

from app.mdfe import dfe
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe, descomprimir_doc_zip
from app.nfe.validacao import ErroValidacaoNFe
from app.recebidos import leitura_mdfe
from app.recebidos.distribuicao import Motor

DOCUMENTO = "mdfe"
#: NT MDF-e 2015.002 §3.11 não fixa prazo para o 678: piso operacional de uma hora, o mesmo da §3.5.
ESPERA_CONSUMO_INDEVIDO = timedelta(hours=1)
_NS = {"mdfe": dfe.NS}


def interpretar_retorno(raiz: etree._Element) -> ResultadoDistDFe:
    """Lê o `retDistDFeInt` do MDF-e já validado no XSD. `docZip` ilegível fica de fora (vira lacuna)."""

    def texto(campo: str) -> str:
        # Os quatro campos são obrigatórios no `retDistDFeInt_v1.00.xsd`, já conferido antes desta leitura.
        return (raiz.findtext(f"mdfe:{campo}", namespaces=_NS) or "").strip()

    documentos: list[DocumentoDFe] = []
    ilegiveis: list[str] = []
    nos = list(raiz.iterfind("mdfe:loteDistDFeInt/mdfe:docZip", namespaces=_NS))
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
    servico=dfe.SERVICO,
    montar_dist_nsu=dfe.montar_dist_nsu,
    montar_cons_nsu=dfe.montar_cons_nsu,
    schema_retorno=(dfe.DIR_SCHEMAS, dfe.SCHEMA_RETORNO),
    interpretar=interpretar_retorno,
    ler=leitura_mdfe.ler,
    cstat_consumo_indevido=dfe.CSTAT_CONSUMO_INDEVIDO,
    espera_consumo_indevido=ESPERA_CONSUMO_INDEVIDO,
    leiaute_cnpj_numerico=dfe.LEIAUTE,
)

__all__ = ["DOCUMENTO", "ESPERA_CONSUMO_INDEVIDO", "MOTOR", "interpretar_retorno"]
