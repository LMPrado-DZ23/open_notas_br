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
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import islice

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.ufs import codigo_de
from app.nfe.identidade import tag_do_documento
from app.nfe.validacao import ErroValidacaoNFe
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "1.01"
CSTAT_SEM_DOCUMENTO = "137"
CSTAT_COM_DOCUMENTO = "138"
CSTAT_CONSUMO_INDEVIDO = "656"
#: Tetos de segurança do `docZip` — operacionais deste motor, não do leiaute.
MAX_DOCZIP_B64 = 8 * 1024 * 1024
MAX_DOCZIP_BYTES = 4 * 1024 * 1024
#: Documentos por lote do `distNSU`: NT 2014.002 v1.40, §3.5 ("Quantidade máxima de documentos no lote:
#: 50 documentos"), e o leiaute — `loteDistDFeInt` em `retDistDFeInt_v1.01.xsd` é `<xs:sequence
#: maxOccurs="50">`. Como o Ambiente Nacional gera NSU sem lacuna (§3.6), um lote consistente nunca deixa
#: mais que isso de NSUs faltando no intervalo que cobre; é também o teto de qualquer lista de lacunas.
MAX_DOCUMENTOS_POR_LOTE = 50


class LoteDFeInconsistente(ErroValidacaoNFe):
    """O lote deixaria mais NSUs faltando do que um lote do leiaute comporta: resposta inconsistente.

    Recusar o lote inteiro é o que impede o controle de saltar para um `ultNSU` absurdo (e perder tudo entre
    o NSU pedido e ele) e impede a enumeração de um intervalo de até 15 dígitos.
    """

    def __init__(self, *, tamanho: int, limite: int, inicio: int, fim: int) -> None:
        self.tamanho = tamanho
        self.limite = limite
        super().__init__(
            f"lote DF-e inconsistente: {tamanho} NSUs faltando entre {inicio} e {fim} excede o limite de "
            f"{limite} documentos por lote (NT 2014.002 §3.5); nada foi gravado"
        )


class LoteDFeSemNSU(LoteDFeInconsistente):
    """Um `docZip` sem `NSU` numa consulta por NSU: não há como saber o que veio, e o cursor não anda."""

    def __init__(self) -> None:
        ErroValidacaoNFe.__init__(
            self, "lote DF-e inconsistente: docZip sem NSU numa consulta por NSU"
        )


class LoteDFeComNSURepetido(LoteDFeInconsistente):
    """Dois documentos diferentes com o mesmo `NSU` no lote: gravar um só perderia o outro."""

    def __init__(self, nsu: str) -> None:
        Exception.__init__(
            self,
            f"o lote traz dois documentos diferentes com o NSU {nsu}: nenhum documento dele foi gravado. Busque "
            f"por `nsu` os outros NSUs do lote e siga a fila com `ult_nsu` igual a {nsu}",
        )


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
    #: `NSU` de cada `docZip` que não se deixou ler (vazio, base64 ou gzip inválido): o número está no elemento, fora
    #: do conteúdo compactado, e sem ele o documento sumiria em silêncio. Sem o atributo, fica `""`.
    ilegiveis: tuple[str, ...] = ()
    #: O `NSU` de todo `docZip`, na ordem em que veio.
    #: Sem padrão: um leitor que o esquecesse passaria o lote sem conferência.
    nsus: tuple[str, ...] = field(kw_only=True)
    #: Algum `docZip` legível trouxe o atributo `NSU` vazio: diferente de ausente, que o leiaute permite.
    nsu_vazio: bool = False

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
        raise ErroValidacaoNFe(
            f"distDFeInt recusado pelo schema: {falha_do_xsd(schema.error_log.last_error)}"
        )


def _base(*, cnpj: str, ambiente: str, uf: str | None) -> etree._Element:
    # NT 2014.002 v1.40, 3.4.2 e A05/A06: o interessado é o CNPJ da empresa ou o CPF da pessoa física. O `TCnpj` do
    # `tiposDistDFe_v1.01.xsd` (PL_NFeDistDFe_104) é `[0-9A-Z]{12}[0-9]{2}`: CNPJ alfanumérico aceito.
    tag = tag_do_documento(cnpj, ErroValidacaoNFe, "interessado")
    if ambiente not in {"1", "2"}:
        raise ErroValidacaoNFe(f"ambiente precisa ser '1' ou '2': {ambiente!r}")

    raiz = etree.Element(f"{{{NS}}}distDFeInt", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    if uf:
        # `cUFAutor` é código IBGE, não sigla: o schema é `TCodUfIBGE`.
        etree.SubElement(raiz, f"{{{NS}}}cUFAutor").text = codigo_de(uf)
    etree.SubElement(raiz, f"{{{NS}}}{tag}").text = cnpj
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
    if not (valor.isascii() and valor.isdigit()) or len(valor) > 15:
        raise ErroValidacaoNFe(f"{rotulo} precisa ter até 15 dígitos: {valor!r}")
    return valor.zfill(15)


def montar_dist_nsu(
    *, cnpj: str, ult_nsu: str = "0", ambiente: str, uf: str | None = None
) -> bytes:
    """Pedido `distNSU`: a partir do último NSU recebido."""
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}distNSU")
    etree.SubElement(grupo, f"{{{NS}}}ultNSU").text = _nsu(ult_nsu, rotulo="ultNSU")
    return _montar(raiz)


def montar_cons_nsu(*, cnpj: str, nsu: str, ambiente: str, uf: str | None = None) -> bytes:
    """Pedido `consNSU`: um NSU específico — é como se fecha lacuna."""
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}consNSU")
    etree.SubElement(grupo, f"{{{NS}}}NSU").text = _nsu(nsu, rotulo="NSU")
    return _montar(raiz)


def montar_cons_chave(*, cnpj: str, chave: str, ambiente: str, uf: str | None = None) -> bytes:
    """Pedido `consChNFe`: uma NF-e pela chave de acesso."""
    if not forma_chave(chave):
        raise ErroValidacaoNFe(f"{MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    raiz = _base(cnpj=cnpj, ambiente=ambiente, uf=uf)
    grupo = etree.SubElement(raiz, f"{{{NS}}}consChNFe")
    etree.SubElement(grupo, f"{{{NS}}}chNFe").text = chave
    return _montar(raiz)


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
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


def descomprimir_doc_zip(
    conteudo: str, *, max_bytes: int = MAX_DOCZIP_BYTES, max_entrada: int = MAX_DOCZIP_B64
) -> bytes:
    """`docZip` = base64 de gzip, **com teto de descompressão**.

    `gzip.decompress` sem limite é bomba de descompressão: alguns KB viram gigabytes e derrubam o processo antes
    de qualquer validação. Aqui a saída é lida em blocos por `zlib.decompressobj`, que para no teto.

    Os limites são **operacionais deste motor**, não do leiaute: 8 MB de base64 e 4 MB de XML descomprimido —
    acima do maior `procNFe` plausível e muito abaixo de qualquer coisa que ameace a memória.
    """
    if len(conteudo) > max_entrada:
        raise ErroValidacaoNFe(
            f"docZip com {len(conteudo)} caracteres excede o limite de {max_entrada}"
        )
    try:
        bruto = base64.b64decode(conteudo, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ErroValidacaoNFe("docZip não é base64 válido") from exc

    descompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    saida = bytearray()
    pendente = bruto
    try:
        while pendente:
            pedaco = descompressor.decompress(pendente, max_bytes + 1 - len(saida))
            saida.extend(pedaco)
            if len(saida) > max_bytes:
                raise ErroValidacaoNFe(f"docZip descomprime acima do limite de {max_bytes} bytes")
            pendente = descompressor.unconsumed_tail
            if descompressor.eof:
                break
    except zlib.error as exc:
        raise ErroValidacaoNFe("docZip não é gzip válido") from exc
    if not descompressor.eof:
        raise ErroValidacaoNFe("docZip truncado: o fluxo gzip não terminou")
    return bytes(saida)


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoDistDFe:
    raiz = _raiz(dados)
    ns = {"nfe": NS}

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    documentos: list[DocumentoDFe] = []
    ilegiveis: list[str] = []
    nsu_vazio = False
    nos = list(raiz.xpath("./nfe:loteDistDFeInt/nfe:docZip", namespaces=ns))
    for no in nos:
        conteudo = (no.text or "").strip()
        if not conteudo:
            ilegiveis.append(no.get("NSU") or "")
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
            ilegiveis.append(no.get("NSU") or "")
            continue
        nsu_vazio = nsu_vazio or no.get("NSU") == ""

    return ResultadoDistDFe(
        cstat=texto("./nfe:cStat") or "",
        motivo=texto("./nfe:xMotivo"),
        ultimo_nsu=texto("./nfe:ultNSU") or "0",
        max_nsu=texto("./nfe:maxNSU") or "0",
        documentos=tuple(documentos),
        ilegiveis=tuple(ilegiveis),
        nsus=tuple(no.get("NSU") or "" for no in nos),
        nsu_vazio=nsu_vazio,
    )


def _intervalo(inicio: str, fim: str) -> tuple[int, int] | None:
    try:
        return int(inicio), int(fim)
    except ValueError:
        return None


def _presentes(recebidos: Iterable[str]) -> set[int]:
    # `isascii`: "²".isdigit() é verdadeiro e `int("²")` explode — NSU vem de atributo do XML de terceiro.
    return {int(item) for item in recebidos if item.isascii() and item.isdigit()}


def tamanho_lacuna(*, recebidos: tuple[str, ...], ultimo_nsu: str, max_nsu: str) -> int:
    """Quantos NSUs de `(ultimo_nsu, max_nsu]` não chegaram — **pela conta**, sem percorrer o intervalo.

    O intervalo pode ter 15 dígitos; o custo aqui é o do número de documentos recebidos, nunca o do intervalo.
    """
    limites = _intervalo(ultimo_nsu, max_nsu)
    if limites is None or limites[1] <= limites[0]:
        return 0
    inicio, fim = limites
    dentro = sum(1 for nsu in _presentes(recebidos) if inicio < nsu <= fim)
    return (fim - inicio) - dentro


def lacunas(
    *,
    recebidos: tuple[str, ...],
    ultimo_nsu: str,
    max_nsu: str,
    limite: int = MAX_DOCUMENTOS_POR_LOTE,
) -> tuple[str, ...]:
    """NSUs faltantes entre `ultimo_nsu` e `max_nsu`, fora os recebidos — **no máximo `limite`**, do menor.

    Serve para o controle de NSU **sem lacuna**: depois de uma consulta, o que ficou de fora é pedido um a um com
    `consNSU`. O percurso é preguiçoso e para no teto: o trabalho é limitado a `limite + len(recebidos)` passos,
    qualquer que seja o tamanho do intervalo.
    """
    limites = _intervalo(ultimo_nsu, max_nsu)
    if limites is None:
        return ()
    inicio, fim = limites
    presentes = _presentes(recebidos)
    faltantes = (nsu for nsu in range(inicio + 1, fim + 1) if nsu not in presentes)
    return tuple(str(nsu) for nsu in islice(faltantes, limite))


def lacunas_do_lote(
    *,
    recebidos: tuple[str, ...],
    nsu_pedido: str,
    ultimo_nsu: str,
    ilegiveis: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Lacunas do intervalo que o lote cobre, `(nsu_pedido, ultNSU]`; recusa o lote se forem mais que um lote.

    O tamanho é calculado pela conta **antes** de qualquer lista. Acima de `MAX_DOCUMENTOS_POR_LOTE` a resposta
    é inconsistente (o AN não gera NSU com lacuna e entrega no máximo 50 documentos) e o lote inteiro é recusado
    com `LoteDFeInconsistente`.

    Exceção da NT 2014.002 §3.5: NSU pedido anterior ao primeiro disponível faz o AN começar pelo mais antigo dos
    últimos 90 dias. O trecho antes do primeiro documento entregue não é lacuna — não há o que pedir com
    `consNSU` — e contá-lo recusaria a primeira sincronização de quem tem histórico.
    """
    limites = _intervalo(nsu_pedido, ultimo_nsu)
    if limites is None:
        return ()
    inicio, fim = limites
    # O ilegível foi entregue: conta para saber onde o lote começa e o que falta, e continua por buscar.
    mandados = (*recebidos, *ilegiveis)
    presentes = _presentes(mandados)
    if presentes:
        inicio = max(inicio, min(presentes) - 1)
    tamanho = tamanho_lacuna(recebidos=mandados, ultimo_nsu=str(inicio), max_nsu=str(fim))
    if tamanho > MAX_DOCUMENTOS_POR_LOTE:
        raise LoteDFeInconsistente(
            tamanho=tamanho, limite=MAX_DOCUMENTOS_POR_LOTE, inicio=inicio, fim=fim
        )
    return lacunas(
        recebidos=recebidos,
        ultimo_nsu=str(inicio),
        max_nsu=str(fim),
        limite=MAX_DOCUMENTOS_POR_LOTE + len(ilegiveis),
    )


__all__ = [
    "CSTAT_COM_DOCUMENTO",
    "CSTAT_CONSUMO_INDEVIDO",
    "CSTAT_SEM_DOCUMENTO",
    "MAX_DOCUMENTOS_POR_LOTE",
    "MAX_DOCZIP_B64",
    "MAX_DOCZIP_BYTES",
    "DocumentoDFe",
    "LoteDFeComNSURepetido",
    "LoteDFeInconsistente",
    "LoteDFeSemNSU",
    "ResultadoDistDFe",
    "descomprimir_doc_zip",
    "interpretar_retorno",
    "lacunas",
    "lacunas_do_lote",
    "montar_cons_chave",
    "montar_cons_nsu",
    "montar_dist_nsu",
    "tamanho_lacuna",
]
