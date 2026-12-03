"""Distribuição de DF-e (`NFeDistribuicaoDFe`): pedido e leitura do retorno.

O que o **schema oficial** diz, e que contraria a suposição comum:

- `distDFeInt_v1.01.xsd` **não tem `ds:Signature`**. O pedido não é assinado no XML: a autenticação é o
  **certificado no mTLS** do transporte. Assinar aqui só produziria um XML inválido.
- o pedido é **um de três**: `distNSU` (a partir do último NSU), `consNSU` (NSU específico, para fechar lacuna) ou
  `consChNFe` (chave).
- `cUFAutor` é opcional e é o **código IBGE** da UF de quem consulta.

O retorno traz `ultNSU` e `maxNSU`. A regra de controle é essa: guardar `ultNSU`, e pedir `distNSU` com ele na
próxima vez. **Lacuna** aparece quando `ultNSU` salvo < `ultNSU` devolvido sem que todos os NSUs tenham chegado —
por isso o controle é por NSU recebido, não por "última consulta".

`docZip` é **base64 de gzip**: descomprimir é obrigatório, e o conteúdo pode ser `resNFe` (resumo),
`procNFe` (nota inteira) ou `resEvento` (evento).
"""

from __future__ import annotations

import base64
import binascii
import gzip
from dataclasses import dataclass

from lxml import etree

from app.core.ufs import codigo_de
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "1.01"
CSTAT_SEM_DOCUMENTO = "137"
CSTAT_COM_DOCUMENTO = "138"
CSTAT_CONSUMO_INDEVIDO = "656"


@dataclass(frozen=True, slots=True)
class DocumentoDFe:
    """Um documento recebido: NSU, tipo (`resNFe`, `procNFe`, `resEvento`) e XML descomprimido."""

    nsu: str
    schema: str
    xml: bytes


@dataclass(frozen=True, slots=True)
class ResultadoDistDFe:
    cstat: str
    motivo: str | None
    ultimo_nsu: str
    max_nsu: str
    documentos: tuple[DocumentoDFe, ...] = ()

    @property
    def tem_documento(self) -> bool:
        return bool(self.documentos)

    @property
    def consumo_indevido(self) -> bool:
        """`656` significa consulta em excesso: repetir de imediato piora o bloqueio."""
        return self.cstat == CSTAT_CONSUMO_INDEVIDO

    @property
    def ha_mais(self) -> bool:
        """Ainda há NSU a buscar (`ultNSU` atrás de `maxNSU`)."""
        try:
            return int(self.ultimo_nsu) < int(self.max_nsu)
        except ValueError:
            return False


def _validar(xml: bytes) -> None:
    from app.core.schemas import raiz_schemas

    alvo = raiz_schemas() / "nfe-distdfe-1.01" / "distDFeInt_v1.01.xsd"
    if not alvo.is_file():
        raise ErroValidacaoNFe(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroValidacaoNFe(f"distDFeInt recusado pelo schema: {schema.error_log.last_error}")


def _base(*, cnpj: str, ambiente: str, uf: str | None) -> etree._Element:
    if len(cnpj) != 14 or not cnpj.isdigit():
        raise ErroValidacaoNFe(f"CNPJ do interessado precisa ter 14 dígitos: {cnpj!r}")
    if ambiente not in {"1", "2"}:
        raise ErroValidacaoNFe(f"ambiente precisa ser '1' ou '2': {ambiente!r}")

    raiz = etree.Element(f"{{{NS}}}distDFeInt", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    if uf:
        # `cUFAutor` é código IBGE, não sigla: o schema é `TCodUfIBGE`.
        etree.SubElement(raiz, f"{{{NS}}}cUFAutor").text = codigo_de(uf)
    etree.SubElement(raiz, f"{{{NS}}}CNPJ").text = cnpj
    return raiz


def _montar(raiz: etree._Element) -> bytes:
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    _validar(xml)
    return xml


def _nsu(valor: str, *, rotulo: str) -> str:
    """NSU no formato do schema: **15 dígitos com zeros à esquerda**.

    `TNSU` tem `pattern="[0-9]{15}"`. Mandar `"0"` é recusado pelo próprio XSD — foi o que a validação mostrou
    na primeira tentativa; o valor precisa ser `000000000000000`.
    """
    if not valor.isdigit() or len(valor) > 15:
        raise ErroValidacaoNFe(f"{rotulo} precisa ter até 15 dígitos: {valor!r}")
    return valor.zfill(15)


def montar_dist_nsu(
    *, cnpj: str, ult_nsu: str = "0", ambiente: str = "2", uf: str | None = None
) -> bytes:
    """Pedido `distNSU`: a partir do último NSU recebido."""
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}distNSU")
    etree.SubElement(grupo, f"{{{NS}}}ultNSU").text = _nsu(ult_nsu, rotulo="ultNSU")
    return _montar(raiz)


def montar_cons_nsu(*, cnpj: str, nsu: str, ambiente: str = "2", uf: str | None = None) -> bytes:
    """Pedido `consNSU`: um NSU específico — é como se fecha lacuna."""
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}consNSU")
    etree.SubElement(grupo, f"{{{NS}}}NSU").text = _nsu(nsu, rotulo="NSU")
    return _montar(raiz)


def montar_cons_chave(
    *, cnpj: str, chave: str, ambiente: str = "2", uf: str | None = None
) -> bytes:
    """Pedido `consChNFe`: uma NF-e pela chave de acesso."""
    if len(chave) != 44 or not chave.isdigit():
        raise ErroValidacaoNFe(f"chave da NF-e precisa ter 44 dígitos: {chave!r}")
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}consChNFe")
    etree.SubElement(grupo, f"{{{NS}}}chNFe").text = chave
    return _montar(raiz)


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        if b"<!DOCTYPE" in dados.upper():
            raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR-005)")
        try:
            raiz = etree.fromstring(dados)
        except etree.XMLSyntaxError as exc:
            raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    if raiz.tag == f"{{{NS}}}retDistDFeInt":
        return raiz
    internos = raiz.xpath(".//nfe:retDistDFeInt", namespaces={"nfe": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retDistDFeInt")
    return internos[0]


def descomprimir_doc_zip(conteudo: str) -> bytes:
    """`docZip` = base64 de gzip. Erro aqui é dado corrompido, não "sem documento"."""
    try:
        bruto = base64.b64decode(conteudo, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ErroValidacaoNFe("docZip não é base64 válido") from exc
    try:
        return gzip.decompress(bruto)
    except (OSError, EOFError) as exc:
        raise ErroValidacaoNFe("docZip não é gzip válido") from exc


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoDistDFe:
    raiz = _raiz(dados)
    ns = {"nfe": NS}

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    documentos: list[DocumentoDFe] = []
    for no in raiz.xpath("./nfe:loteDistDFeInt/nfe:docZip", namespaces=ns):
        conteudo = (no.text or "").strip()
        if not conteudo:
            continue
        try:
            documentos.append(
                DocumentoDFe(
                    nsu=no.get("NSU") or "",
                    schema=no.get("schema") or "",
                    xml=descomprimir_doc_zip(conteudo),
                )
            )
        except ErroValidacaoNFe:
            # Um documento corrompido não invalida o lote: o resto continua aproveitável, e o NSU ruim fica
            # visível como ausente para nova tentativa por `consNSU`.
            continue

    return ResultadoDistDFe(
        cstat=texto("./nfe:cStat") or "",
        motivo=texto("./nfe:xMotivo"),
        ultimo_nsu=texto("./nfe:ultNSU") or "0",
        max_nsu=texto("./nfe:maxNSU") or "0",
        documentos=tuple(documentos),
    )


def lacunas(*, recebidos: tuple[str, ...], ultimo_nsu: str, max_nsu: str) -> tuple[str, ...]:
    """NSUs faltantes entre `ultimo_nsu` e `max_nsu`, fora os recebidos.

    Serve para o controle de NSU **sem lacuna**: depois de uma consulta, o que ficou de fora é pedido um a um com
    `consNSU`.
    """
    try:
        inicio = int(ultimo_nsu)
        fim = int(max_nsu)
    except ValueError:
        return ()
    presentes = {int(item) for item in recebidos if item.isdigit()}
    return tuple(str(nsu) for nsu in range(inicio + 1, fim + 1) if nsu not in presentes)


__all__ = [
    "CSTAT_COM_DOCUMENTO",
    "CSTAT_CONSUMO_INDEVIDO",
    "CSTAT_SEM_DOCUMENTO",
    "DocumentoDFe",
    "ResultadoDistDFe",
    "descomprimir_doc_zip",
    "interpretar_retorno",
    "lacunas",
    "montar_cons_chave",
    "montar_cons_nsu",
    "montar_dist_nsu",
]
