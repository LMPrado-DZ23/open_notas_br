"""EPEC — Evento Prévio de Emissão em Contingência (tpEvento 110140).

Resolve a pendência D28: o pacote oficial `Evento EPEC v1.01` (30/05/2014) foi baixado do portal da NF-e e os XSDs
estão em `src/notasbr/schemas/nfe-epec-1.00/` com hash em `data/xsd_manifest.json`.

O que o leiaute exige, lido do XSD (`e110140_v1.00.xsd`) e não de memória:

| Campo | Origem |
|---|---|
| `descEvento` | literal **`EPEC`** (`enumeration`) |
| `tpAutor` | `1` = Empresa Emitente (o XSD aceita outros valores; aqui só o emitente faz sentido) |
| `verAplic` | versão do aplicativo do autor do evento |
| `dhEmi` | data de emissão em UTC (`AAAA-MM-DDThh:mm:ssTZD`) |
| `tpNF` | `0` entrada, `1` saída |
| `cOrgaoAutor` | código IBGE do órgão do autor |
| `IE`, `UF`, `vNF`, `vICMS`, `vST` | identificação e valores do documento |
| `dest` | destinatário (CNPJ/CPF/idEstrangeiro) |

**Assinatura é por evento** (dentro de `infEvento`), como nos demais eventos da NF-e. O envelope `envEvento` é
validado no `envEPEC_v1.00.xsd` antes de sair.

Escopo: este módulo **monta, assina e valida** o pedido, e lê o retorno. O envio ao Web Service de Registro de
Eventos do Ambiente Nacional e o fluxo da contingência (emissão com tpEmis 4, DANFE e transmissão posterior da NF-e
com a mesma chave) estão em `app.contingencia.nfe` e na rota `/v1/nfe/emitir`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree

from app.core import xml_seguro
from app.core.fiscal import dh_emi as formatar_dh_fiscal
from app.core.schemas import raiz_schemas
from app.core.ufs import codigo_de
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    CnpjAlfanumericoNaoAceito,
    exigir_cnpj_numerico,
    forma_cnpj,
)
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, exigir_chave_numerica, forma_chave

NS = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "1.00"
TIPO_EVENTO = "110140"
DESC_EVENTO = "EPEC"
#: Sucesso do EPEC no AN: `136` (registrado, sem NF-e vinculada) e `573` (duplicidade: já registrado).
CSTAT_EPEC_ACEITO = frozenset({"136", "573"})
#: `tpAutor` 1 = Empresa Emitente, conforme o XSD.
AUTOR_EMITENTE = "1"
PASTA = "nfe-epec-1.00"
#: O pacote `Evento EPEC v1.01` (2014) ainda tem `TChNFe` e `TCnpj` só numéricos (`nfe-epec-1.00/tiposBasico`):
#: emitente ou destinatário com CNPJ alfanumérico não registra EPEC até sair leiaute novo.
LEIAUTE = "do EPEC da NF-e (Evento EPEC v1.01, e110140 v1.00)"


class ErroEPEC(ValueError):
    """Pedido de EPEC fora do leiaute."""


class ErroEPECCnpjAlfa(ErroEPEC):
    """Chave ou CNPJ alfanumérico: o leiaute do EPEC ainda só aceita dígitos."""


@dataclass(frozen=True, slots=True)
class ResultadoEPEC:
    cstat_lote: str
    motivo_lote: str | None
    cstat_evento: str | None
    motivo_evento: str | None
    protocolo: str | None
    chave: str | None = None
    tp_evento: str | None = None
    #: `dhRegEvento` do retorno: data e hora do protocolo do EPEC, que o DANFE imprime (Anexo II §3.9.3).
    dh_registro: str | None = None

    @property
    def aceito(self) -> bool:
        """`128` = lote processado; `136` = EPEC registrado; `573` = já estava registrado.

        O EPEC nunca volta `135`: "não existe a possibilidade do retorno '135 - Evento registrado e vinculado a
        NF-e' porque este evento somente é autorizado se não existir uma NF-e" (MOC 7.0 §5.12.4). A versão anterior
        aceitava `135` e recusava o `136`, que é justamente o sucesso.
        """
        # `chNFe` e `tpEvento` são opcionais em `retEvento/infEvento` (leiauteEPEC_v1.00.xsd, minOccurs=0): ausente
        # não recusa; presente e diferente, sim. Quem conhece a chave enviada confere a igualdade.
        return (
            self.cstat_lote == "128"
            and self.cstat_evento in CSTAT_EPEC_ACEITO
            and self.tp_evento in (None, TIPO_EVENTO)
        )


def _validar(xml: bytes, arquivo: str) -> None:
    alvo = raiz_schemas() / PASTA / arquivo
    if not alvo.is_file():
        raise ErroEPEC(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroEPEC(f"{arquivo} recusou o XML: {schema.error_log.last_error}")


def _dec(valor: str | int, *, rotulo: str) -> str:
    """Valor monetário com 2 casas, sem separador de milhar."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

    try:
        numero = Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise ErroEPEC(f"{rotulo} não é número: {valor!r}") from exc
    if numero < 0:
        raise ErroEPEC(f"{rotulo} não pode ser negativo")
    return f"{numero:.2f}"


def montar_evento(
    *,
    chave: str,
    cnpj: str,
    uf: str,
    ie: str,
    valor_nf: str | int,
    dest_uf: str,
    dest_cnpj: str | None = None,
    dest_cpf: str | None = None,
    dest_ie: str | None = None,
    valor_icms: str | int = "0.00",
    valor_st: str | int = "0.00",
    tp_nf: str = "1",
    ambiente: str,
    ver_aplic: str = "open_notas_br",
    sequencia: int = 1,
    dh_emi: str | None = None,
    dh_evento: str | None = None,
) -> etree._Element:
    """Monta o `evento` do EPEC (não assinado), na ordem do XSD oficial.

    A ordem e a hierarquia não são óbvias e foram lidas do schema: `detEvento` traz `descEvento`, `cOrgaoAutor`,
    `tpAutor`, `verAplic`, `dhEmi`, `tpNF`, `IE` e **`dest`**, e é dentro de `dest` que ficam `UF`, CNPJ/CPF e os
    valores `vNF`, `vICMS`, `vST`. Colocar os valores no nível de `detEvento` faz o schema recusar — aconteceu na
    primeira tentativa.
    """
    if not forma_chave(chave):
        raise ErroEPEC(f"{MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    if not forma_cnpj(cnpj):
        raise ErroEPEC(f"CNPJ do autor: {MENSAGEM_CNPJ_INVALIDO}: {cnpj!r}")
    if not ie.strip():
        raise ErroEPEC("EPEC exige a IE do autor (campo obrigatório no leiaute)")
    if tp_nf not in {"0", "1"}:
        raise ErroEPEC(f"tpNF precisa ser '0' (entrada) ou '1' (saída): {tp_nf!r}")
    if ambiente not in {"1", "2"}:
        raise ErroEPEC(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    if not 1 <= sequencia <= 20:
        raise ErroEPEC(f"sequência do evento vai de 1 a 20: {sequencia}")
    if bool(dest_cnpj) == bool(dest_cpf):
        raise ErroEPEC("informe exatamente um identificador do destinatário: CNPJ ou CPF")
    if dest_cnpj and not forma_cnpj(dest_cnpj):
        raise ErroEPEC(f"CNPJ do destinatário: {MENSAGEM_CNPJ_INVALIDO}: {dest_cnpj!r}")
    try:
        exigir_chave_numerica(chave, leiaute=LEIAUTE)
        exigir_cnpj_numerico(cnpj, leiaute=LEIAUTE)
        exigir_cnpj_numerico(dest_cnpj, leiaute=LEIAUTE)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroEPECCnpjAlfa(str(erro)) from erro
    if dest_cpf and (len(dest_cpf) != 11 or not dest_cpf.isdigit()):
        raise ErroEPEC(f"CPF do destinatário precisa ter 11 dígitos: {dest_cpf!r}")

    momento = dh_evento or formatar_dh_fiscal(datetime.now(UTC))
    emissao = dh_emi or formatar_dh_fiscal(datetime.now(UTC))

    evento = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(evento, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{TIPO_EVENTO}{chave}{sequencia:02d}")
    # `cOrgao` do EPEC é a UF do autor (o evento nasce no emitente), não o Ambiente Nacional.
    etree.SubElement(inf, f"{{{NS}}}cOrgao").text = codigo_de(uf)
    etree.SubElement(inf, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS}}}CNPJ").text = cnpj
    etree.SubElement(inf, f"{{{NS}}}chNFe").text = chave
    etree.SubElement(inf, f"{{{NS}}}dhEvento").text = momento
    etree.SubElement(inf, f"{{{NS}}}tpEvento").text = TIPO_EVENTO
    etree.SubElement(inf, f"{{{NS}}}nSeqEvento").text = str(sequencia)
    etree.SubElement(inf, f"{{{NS}}}verEvento").text = VERSAO

    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versao", VERSAO)
    etree.SubElement(det, f"{{{NS}}}descEvento").text = DESC_EVENTO
    etree.SubElement(det, f"{{{NS}}}cOrgaoAutor").text = codigo_de(uf)
    etree.SubElement(det, f"{{{NS}}}tpAutor").text = AUTOR_EMITENTE
    etree.SubElement(det, f"{{{NS}}}verAplic").text = ver_aplic
    etree.SubElement(det, f"{{{NS}}}dhEmi").text = emissao
    etree.SubElement(det, f"{{{NS}}}tpNF").text = tp_nf
    etree.SubElement(det, f"{{{NS}}}IE").text = ie

    destinatario = etree.SubElement(det, f"{{{NS}}}dest")
    etree.SubElement(destinatario, f"{{{NS}}}UF").text = dest_uf.upper()
    if dest_cnpj:
        etree.SubElement(destinatario, f"{{{NS}}}CNPJ").text = dest_cnpj
    else:
        etree.SubElement(destinatario, f"{{{NS}}}CPF").text = dest_cpf or ""
    if dest_ie:
        etree.SubElement(destinatario, f"{{{NS}}}IE").text = dest_ie
    etree.SubElement(destinatario, f"{{{NS}}}vNF").text = _dec(valor_nf, rotulo="vNF")
    etree.SubElement(destinatario, f"{{{NS}}}vICMS").text = _dec(valor_icms, rotulo="vICMS")
    etree.SubElement(destinatario, f"{{{NS}}}vST").text = _dec(valor_st, rotulo="vST")
    return evento


def montar_env_evento(eventos: tuple[etree._Element, ...], *, id_lote: str) -> bytes:
    """Envelope `envEvento` do EPEC, validado no XSD oficial."""
    if not eventos:
        raise ErroEPEC("o lote precisa de ao menos um evento")
    if len(eventos) > 20:
        raise ErroEPEC("o lote aceita no máximo 20 eventos")
    if not id_lote.isdigit() or not 1 <= len(id_lote) <= 15:
        raise ErroEPEC(f"idLote precisa ter de 1 a 15 dígitos: {id_lote!r}")

    raiz = etree.Element(f"{{{NS}}}envEvento", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}idLote").text = id_lote
    for evento in eventos:
        raiz.append(evento)
    # Sem validar aqui: o XSD do envelope **exige** `Signature` em cada evento, então um lote ainda não assinado
    # é inválido por definição. A validação acontece em `assinar_env_evento`, depois da assinatura — validar antes
    # só produziria erro garantido (e foi o que aconteceu na primeira tentativa).
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar_env_evento(xml: bytes, certificado) -> bytes:
    """Assina **cada evento** e valida no XSD do envelope."""
    from app.nfe.assinatura import assinar_nfe

    raiz = etree.fromstring(xml)
    for evento in raiz.findall(f"{{{NS}}}evento"):
        assinado = assinar_nfe(etree.tostring(evento), certificado)
        raiz.replace(evento, etree.fromstring(assinado))
    final = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    _validar(final, "envEPEC_v1.00.xsd")
    return final


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroEPEC("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroEPEC(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados
    if raiz.tag == f"{{{NS}}}retEnvEvento":
        return raiz
    internos = raiz.xpath(".//nfe:retEnvEvento", namespaces={"nfe": NS})
    if not internos:
        raise ErroEPEC("resposta não é retEnvEvento")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoEPEC:
    raiz = _raiz(dados)
    ns = {"nfe": NS}

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    return ResultadoEPEC(
        cstat_lote=texto("./nfe:cStat") or "",
        motivo_lote=texto("./nfe:xMotivo"),
        cstat_evento=texto("./nfe:retEvento/nfe:infEvento/nfe:cStat"),
        motivo_evento=texto("./nfe:retEvento/nfe:infEvento/nfe:xMotivo"),
        protocolo=texto("./nfe:retEvento/nfe:infEvento/nfe:nProt"),
        chave=texto("./nfe:retEvento/nfe:infEvento/nfe:chNFe"),
        tp_evento=texto("./nfe:retEvento/nfe:infEvento/nfe:tpEvento"),
        dh_registro=texto("./nfe:retEvento/nfe:infEvento/nfe:dhRegEvento"),
    )


__all__ = [
    "AUTOR_EMITENTE",
    "CSTAT_EPEC_ACEITO",
    "DESC_EVENTO",
    "PASTA",
    "TIPO_EVENTO",
    "ErroEPEC",
    "ResultadoEPEC",
    "assinar_env_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
]
