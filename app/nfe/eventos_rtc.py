"""Eventos da reforma tributária (RTC, NT 2025.002) emitidos pelo **contribuinte**.

Escopo declarado: os cinco eventos do **emitente** (`1121xx`). Os eventos do adquirente (`2111xx`), das
manifestações de transferência de crédito (`2121xx`) e os do **Fisco** (`4121xx`) não são gerados aqui — os do Fisco
não são emitidos por contribuinte, e os demais exigem dados que ainda não têm modelo. Ficam listados em
`EVENTOS_PENDENTES` para ninguém supor cobertura que não existe.

Campos lidos do XSD oficial de cada evento (`src/notasbr/schemas/nfe-eventos-rtc-1.00/`):

| `tpEvento` | `descEvento` | Campo específico |
|---|---|---|
| 112110 | Informação de efetivo pagamento integral para liberar crédito presumido do adquirente | `indQuitacao` |
| 112120 | Importação em ALC/ZFM não convertida em isenção | `gConsumo` |
| 112130 | Perecimento, perda, roubo ou furto durante o transporte contratado pelo fornecedor | `gPerecimento` |
| 112140 | Fornecimento não realizado com pagamento antecipado | `gItemNaoFornecido` |
| 112150 | Atualização da Data de Previsão de Entrega | `dPrevEntrega` |

O `descEvento` é **literal do `enumeration`** — comparado com o schema pelo teste, não digitado de memória. A
assinatura é por evento, como em todos os eventos da NF-e.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from lxml import etree

from app.core import xml_seguro
from app.core.fiscal import dh_emi
from app.core.schemas import raiz_schemas
from app.core.ufs import codigo_de
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO

NS = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "1.00"
PASTA = "nfe-eventos-rtc-1.00"

#: `tpEvento` → (descrição literal do `enumeration`, arquivo do schema).
EVENTOS: dict[str, tuple[str, str]] = {
    "112110": (
        "Informação de efetivo pagamento integral para liberar crédito presumido do adquirente",
        "e112110_v1.00.xsd",
    ),
    "112120": ("Importação em ALC/ZFM não convertida em isenção", "e112120_v1.00.xsd"),
    "112130": (
        "Perecimento, perda, roubo ou furto durante o transporte contratado pelo fornecedor",
        "e112130_v1.00.xsd",
    ),
    "112140": (
        "Fornecimento não realizado com pagamento antecipado",
        "e112140_v1.00.xsd",
    ),
    "112150": ("Atualização da Data de Previsão de Entrega", "e112150_v1.00.xsd"),
}

#: Eventos que existem no pacote e **não** são gerados por este módulo, com o motivo.
EVENTOS_PENDENTES: dict[str, str] = {
    "211110": "apropriação de crédito presumido pelo adquirente: sem modelo de dados ainda",
    "211124": "perecimento informado pelo adquirente: sem modelo de dados ainda",
    "211128": "aceite de débito: sem modelo de dados ainda",
    "211130": "imobilização de item: sem modelo de dados ainda",
    "211140": "crédito de combustível: sem modelo de dados ainda",
    "211150": "crédito de bens e serviços: sem modelo de dados ainda",
    "212110": "manifestação sobre transferência de crédito de IBS: fluxo de sucessão não modelado",
    "212120": "manifestação sobre transferência de crédito de CBS: fluxo de sucessão não modelado",
    "412120": "manifestação do Fisco: não é emitida por contribuinte",
    "412130": "manifestação do Fisco: não é emitida por contribuinte",
}


class ErroEventoRTC(ValueError):
    """Evento fora do leiaute ou tipo não suportado por este módulo."""


@dataclass(frozen=True, slots=True)
class ResultadoEventoRTC:
    cstat_lote: str
    motivo_lote: str | None
    cstat_evento: str | None
    motivo_evento: str | None
    protocolo: str | None

    @property
    def aceito(self) -> bool:
        return self.cstat_lote == "128" and self.cstat_evento in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO


def _validar_det(det: etree._Element, arquivo: str) -> None:
    """Valida o `detEvento` contra o XSD **do tipo de evento**.

    Cada `e1121xx_v1.00.xsd` declara só `detEvento` — não o envelope. Validar o `envEvento` inteiro contra ele
    falharia sempre ("No matching global declaration available for envEvento"), que foi o primeiro erro que
    apareceu. O envelope é validado pelo schema genérico de eventos (`envEvento_v1.00.xsd`), cujo `detEvento` é
    `xs:any processContents="skip"`.
    """
    alvo = raiz_schemas() / PASTA / arquivo
    if not alvo.is_file():
        raise ErroEventoRTC(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(det):
        raise ErroEventoRTC(f"{arquivo} recusou o detEvento: {schema.error_log.last_error}")


def _validar_envelope(xml: bytes) -> None:
    alvo = raiz_schemas() / "nfe-evento-1.00" / "envEvento_v1.00.xsd"
    if not alvo.is_file():
        raise ErroEventoRTC(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroEventoRTC(f"envEvento recusado: {schema.error_log.last_error}")


def _dec(valor: Decimal | str | int, *, rotulo: str) -> str:
    try:
        numero = Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception as exc:
        raise ErroEventoRTC(f"{rotulo} não é número: {valor!r}") from exc
    if numero < 0:
        raise ErroEventoRTC(f"{rotulo} não pode ser negativo")
    return f"{numero:.2f}"


def _quantidade(valor: object, *, rotulo: str) -> str:
    """Quantidade com 4 casas, como `TDec_1104` pede. Ausente é erro, não zero."""
    if valor is None:
        raise ErroEventoRTC(f"o evento exige {rotulo}")
    try:
        numero = Decimal(str(valor))
    except Exception as exc:
        raise ErroEventoRTC(f"{rotulo} não é número: {valor!r}") from exc
    if numero <= 0:
        raise ErroEventoRTC(f"{rotulo} precisa ser maior que zero")
    return f"{numero:.4f}"


def _numero_item(valor: str | None) -> str:
    """`nItem` é **atributo obrigatório** nesses grupos: é o número do item da NF-e."""
    if not valor:
        raise ErroEventoRTC("o evento exige o número do item da NF-e (nItem)")
    return str(valor)


def _unidade(valor: str | None) -> str:
    if not valor:
        raise ErroEventoRTC("o evento exige a unidade de medida")
    return valor


def montar_evento(
    *,
    tipo: str,
    chave: str,
    cnpj: str,
    uf: str,
    ambiente: str,
    sequencia: int = 1,
    ver_aplic: str = "open_notas_br",
    dh_evento: str | None = None,
    # 112110
    ind_quitacao: str | None = None,
    # 112120
    valor_ibs: Decimal | str | int | None = None,
    valor_cbs: Decimal | str | int | None = None,
    # 112120 / 112130 / 112140
    numero_item: str | None = None,
    quantidade: Decimal | str | int | None = None,
    unidade: str | None = None,
    # 112130: valores de crédito a estornar (obrigatórios dentro do controle de estoque)
    valor_ibs_estorno: Decimal | str | int = "0.00",
    valor_cbs_estorno: Decimal | str | int = "0.00",
    # 112150
    data_previsao_entrega: str | None = None,
) -> etree._Element:
    """Monta o `evento` de um evento RTC do emitente, na ordem do XSD."""
    if tipo not in EVENTOS:
        pendente = EVENTOS_PENDENTES.get(tipo)
        raise ErroEventoRTC(
            f"tipo {tipo!r} não é gerado por este módulo"
            + (f": {pendente}" if pendente else " (tipo desconhecido)")
        )
    if len(chave) != 44 or not chave.isdigit():
        raise ErroEventoRTC(f"chave da NF-e precisa ter 44 dígitos: {chave!r}")
    if len(cnpj) != 14 or not cnpj.isdigit():
        raise ErroEventoRTC(f"CNPJ do autor precisa ter 14 dígitos: {cnpj!r}")
    if ambiente not in {"1", "2"}:
        raise ErroEventoRTC(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    if not 1 <= sequencia <= 20:
        raise ErroEventoRTC(f"sequência do evento vai de 1 a 20: {sequencia}")

    descricao, _arquivo = EVENTOS[tipo]
    momento = dh_evento or dh_emi(datetime.now(UTC))

    evento = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(evento, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:02d}")
    etree.SubElement(inf, f"{{{NS}}}cOrgao").text = codigo_de(uf)
    etree.SubElement(inf, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS}}}CNPJ").text = cnpj
    etree.SubElement(inf, f"{{{NS}}}chNFe").text = chave
    etree.SubElement(inf, f"{{{NS}}}dhEvento").text = momento
    etree.SubElement(inf, f"{{{NS}}}tpEvento").text = tipo
    etree.SubElement(inf, f"{{{NS}}}nSeqEvento").text = str(sequencia)
    etree.SubElement(inf, f"{{{NS}}}verEvento").text = VERSAO

    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versao", VERSAO)
    etree.SubElement(det, f"{{{NS}}}descEvento").text = descricao
    etree.SubElement(det, f"{{{NS}}}cOrgaoAutor").text = codigo_de(uf)
    etree.SubElement(det, f"{{{NS}}}tpAutor").text = "1"  # 1 = emitente
    etree.SubElement(det, f"{{{NS}}}verAplic").text = ver_aplic

    if tipo == "112110":
        etree.SubElement(det, f"{{{NS}}}indQuitacao").text = ind_quitacao or "1"
    elif tipo == "112120":
        consumo = etree.SubElement(det, f"{{{NS}}}gConsumo")
        consumo.set("nItem", _numero_item(numero_item))
        etree.SubElement(consumo, f"{{{NS}}}vIBS").text = _dec(valor_ibs or 0, rotulo="vIBS")
        etree.SubElement(consumo, f"{{{NS}}}vCBS").text = _dec(valor_cbs or 0, rotulo="vCBS")
        # `gControleEstoque` é obrigatório neste evento (XSD): quantidade e unidade do que foi consumido.
        estoque = etree.SubElement(consumo, f"{{{NS}}}gControleEstoque")
        etree.SubElement(estoque, f"{{{NS}}}qtde").text = _quantidade(quantidade, rotulo="qtde")
        etree.SubElement(estoque, f"{{{NS}}}unidade").text = _unidade(unidade)
    elif tipo == "112130":
        perecimento = etree.SubElement(det, f"{{{NS}}}gPerecimento")
        perecimento.set("nItem", _numero_item(numero_item))
        etree.SubElement(perecimento, f"{{{NS}}}vIBS").text = _dec(valor_ibs or 0, rotulo="vIBS")
        etree.SubElement(perecimento, f"{{{NS}}}vCBS").text = _dec(valor_cbs or 0, rotulo="vCBS")
        estoque = etree.SubElement(perecimento, f"{{{NS}}}gControleEstoque")
        etree.SubElement(estoque, f"{{{NS}}}qPerecimento").text = _quantidade(
            quantidade, rotulo="qPerecimento"
        )
        etree.SubElement(estoque, f"{{{NS}}}uPerecimento").text = _unidade(unidade)
        # Crédito a estornar: o XSD exige os dois valores dentro do controle de estoque.
        etree.SubElement(estoque, f"{{{NS}}}vIBS").text = _dec(
            valor_ibs_estorno, rotulo="vIBS (estorno)"
        )
        etree.SubElement(estoque, f"{{{NS}}}vCBS").text = _dec(
            valor_cbs_estorno, rotulo="vCBS (estorno)"
        )
    elif tipo == "112140":
        item = etree.SubElement(det, f"{{{NS}}}gItemNaoFornecido")
        item.set("nItem", _numero_item(numero_item))
        etree.SubElement(item, f"{{{NS}}}vIBS").text = _dec(valor_ibs or 0, rotulo="vIBS")
        etree.SubElement(item, f"{{{NS}}}vCBS").text = _dec(valor_cbs or 0, rotulo="vCBS")
        estoque = etree.SubElement(item, f"{{{NS}}}gControleEstoque")
        etree.SubElement(estoque, f"{{{NS}}}qNaoFornecida").text = _quantidade(
            quantidade, rotulo="qNaoFornecida"
        )
        etree.SubElement(estoque, f"{{{NS}}}uNaoFornecida").text = _unidade(unidade)
    else:  # 112150 — `EVENTOS` tem exatamente estes cinco tipos, então não há fall-through
        if not data_previsao_entrega:
            raise ErroEventoRTC("112150 exige a nova data de previsão de entrega")
        etree.SubElement(det, f"{{{NS}}}dPrevEntrega").text = data_previsao_entrega

    _validar_det(det, EVENTOS[tipo][1])
    return evento


def montar_env_evento(eventos: tuple[etree._Element, ...], *, id_lote: str) -> bytes:
    """Envelope `envEvento` (o schema de cada evento exige `Signature`, validado após assinar)."""
    if not eventos:
        raise ErroEventoRTC("o lote precisa de ao menos um evento")
    if len(eventos) > 20:
        raise ErroEventoRTC("o lote aceita no máximo 20 eventos")
    if not id_lote.isdigit() or not 1 <= len(id_lote) <= 15:
        raise ErroEventoRTC(f"idLote precisa ter de 1 a 15 dígitos: {id_lote!r}")
    raiz = etree.Element(f"{{{NS}}}envEvento", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}idLote").text = id_lote
    for evento in eventos:
        raiz.append(evento)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar_env_evento(xml: bytes, certificado) -> bytes:
    """Assina cada evento e valida no XSD do **tipo do primeiro evento**."""
    from app.nfe.assinatura import assinar_nfe

    raiz = etree.fromstring(xml)
    tipos: set[str] = set()
    for evento in raiz.findall(f"{{{NS}}}evento"):
        tipos.add(evento.findtext(f"{{{NS}}}infEvento/{{{NS}}}tpEvento") or "")
        assinado = assinar_nfe(etree.tostring(evento), certificado)
        raiz.replace(evento, etree.fromstring(assinado))
    if len(tipos) != 1:
        raise ErroEventoRTC("o lote mistura tipos de evento: valide um tipo por lote")
    final = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    _validar_envelope(final)
    return final


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoEventoRTC:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroEventoRTC("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroEventoRTC(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados
    if raiz.tag != f"{{{NS}}}retEnvEvento":
        internos = raiz.xpath(".//nfe:retEnvEvento", namespaces={"nfe": NS})
        if not internos:
            raise ErroEventoRTC("resposta não é retEnvEvento")
        raiz = internos[0]

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces={"nfe": NS})
        return valores[0].strip() if valores else None

    return ResultadoEventoRTC(
        cstat_lote=texto("./nfe:cStat") or "",
        motivo_lote=texto("./nfe:xMotivo"),
        cstat_evento=texto("./nfe:retEvento/nfe:infEvento/nfe:cStat"),
        motivo_evento=texto("./nfe:retEvento/nfe:infEvento/nfe:xMotivo"),
        protocolo=texto("./nfe:retEvento/nfe:infEvento/nfe:nProt"),
    )


__all__ = [
    "EVENTOS",
    "EVENTOS_PENDENTES",
    "PASTA",
    "ErroEventoRTC",
    "ResultadoEventoRTC",
    "assinar_env_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
]
