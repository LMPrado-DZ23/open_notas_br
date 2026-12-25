"""Eventos da reforma tributária (RTC) emitidos pelo **contribuinte**, pela NT 2026.011-RTC v1.00.

Fonte: `sources/oficiais/nfe-rtc-v161-2026-12-14/NT-2026.011-RTC-v1.00.pdf` (manifesto `F-NFE-NT-2026-011-RTC-V1-00`),
que **substitui** a parte de eventos da NT 2025.002 (removida dela na v1.60). Schemas: PL 010i v1.02, pasta `Evento/`.

Escopo declarado: os cinco eventos do **emitente** (`1121xx`) e dois eventos novos da NT 2026.011 que têm schema no
PL 010i: `211122` (apropriação de crédito de CBS na devolução de venda anterior a 2027, seção 2.13, autorizado no
**Ambiente Nacional**, `cOrgao` 91) e `211134` (aceite de crédito por nota de débito, seção 2.17, autor
destinatário). Os demais ficam em `EVENTOS_PENDENTES` com o motivo, para ninguém supor cobertura que não existe.

Disponibilidade (cronograma da NT 2026.011, página 4): o serviço dos eventos novos entra em teste e produção em
datas próprias (`DISPONIBILIDADE`); antes delas o evento é recusado aqui, sem chegar ao autorizador. O 112110 ganhou
a regra P01-01 (1354): em produção, só a partir de 2028.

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

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from lxml import etree

from app.core import xml_seguro
from app.core.ambiente import ambiente_fiscal
from app.core.erro_seguro import falha_do_xsd
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.core.schemas import raiz_schemas
from app.core.ufs import codigo_de
from app.db.models.enums import AmbienteFiscal
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO
from app.nfe.identidade import tag_do_documento
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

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
    "211122": (
        "Solicitação de Apropriação de Crédito de CBS relativo a bens recebidos em devolução de vendas anteriores a "
        "janeiro/2027",
        "e211122_v1.00.xsd",
    ),
    "211134": ("Aceite de crédito na apuração por emissão de nota de débito", "e211134_v1.00.xsd"),
}

#: `tpAutor` de cada evento (NT 2026.011): 1 = emitente; 2 = destinatário. O 211122 aceita os dois, e o autor depende
#: do `tpNF` da nota (2P21-30/40: saída -> 2, entrada -> 1): quem chama **tem** de informar (`EXIGE_AUTOR`).
AUTOR_PADRAO: dict[str, str] = {"211134": "2"}
EXIGE_AUTOR = frozenset({"211122"})
#: Tolerância do relógio para `dhEvento` à frente do servidor. A barreira de disponibilidade usa o relógio do
#: servidor (Brasília), nunca o `dhEvento` do chamador; `dhEvento` futuro além disto é recusado.
TOLERANCIA_RELOGIO = timedelta(minutes=5)
#: `nItem` (`TnItem`): 1 a 990 em dígitos ASCII. `str.isdigit` aceitaria "²", que `int()` não converte.
NITEM = re.compile(r"[1-9][0-9]{0,2}", re.ASCII)
AUTORES_ACEITOS: dict[str, frozenset[str]] = {
    "211122": frozenset({"1", "2"}),
    "211134": frozenset({"2"}),
}
#: Autorizado no Ambiente Nacional (NT 2026.011, seção 2.1 e regra P23-10, 1355): `cOrgao` 91.
AMBIENTE_NACIONAL = {"211122": "91"}
#: (teste, produção) do serviço, cronograma da NT 2026.011 v1.00 (página 4). Antes da data: recusa local.
DISPONIBILIDADE: dict[str, tuple[date, date]] = {
    "211122": (date(2027, 1, 11), date(2027, 1, 18)),
    "211134": (date(2027, 1, 11), date(2027, 1, 18)),
}
#: P01-01 do 112110 (NT 2026.011, seção 2.3.3, 1354): em produção só a partir deste ano.
ANO_112110_PRODUCAO = 2028

#: Eventos da NT 2026.011 **sem schema** no PL 010i v1.02: o leiaute da NT existe, a validação oficial não.
SEM_SCHEMA = "NT 2026.011 v1.00 define o leiaute, mas o PL 010i v1.02 não traz o schema; sem XSD não há validação"

#: Eventos que existem e **não** são gerados por este módulo, com o motivo.
EVENTOS_PENDENTES: dict[str, str] = {
    "112124": f"declaração de tributo de bem não internalizado (2.5): {SEM_SCHEMA}",
    "112160": f"informação de pagamento antecipado (2.9): {SEM_SCHEMA}",
    "211114": f"estorno de crédito presumido apropriado via nota (2.11): {SEM_SCHEMA}",
    "211118": f"estorno de crédito presumido apropriado via evento (2.12): {SEM_SCHEMA}",
    "211144": f"estorno de crédito de combustível (2.19): {SEM_SCHEMA}",
    "211154": f"estorno de crédito por atividade do adquirente, por solicitação (2.21): {SEM_SCHEMA}",
    "211158": f"estorno de crédito por atividade do adquirente, automático (2.22): {SEM_SCHEMA}",
    "211170": f"declaração de IBS na entrada em área incentivada (2.23): {SEM_SCHEMA}",
    "211180": f"percentuais de participação em consórcio (2.24): {SEM_SCHEMA}",
    "211190": f"estorno de crédito genérico (2.25): {SEM_SCHEMA}",
    "412150": "apresentação para desembaraço em área incentivada (2.30): autor Fisco, não é emitido por contribuinte",
    "412154": "conclusão do desembaraço em área incentivada (2.31): autor Fisco, não é emitido por contribuinte",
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
        raise ErroEventoRTC(
            f"{arquivo} recusou o detEvento: {falha_do_xsd(schema.error_log.last_error)}"
        )


def _validar_envelope(xml: bytes) -> None:
    alvo = raiz_schemas() / "nfe-evento-1.00" / "envEvento_v1.00.xsd"
    if not alvo.is_file():
        raise ErroEventoRTC(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroEventoRTC(f"envEvento recusado: {falha_do_xsd(schema.error_log.last_error)}")


def _dec(valor: Decimal | str | int | None, *, rotulo: str) -> str:
    if valor is None:
        raise ErroEventoRTC(f"o evento exige {rotulo}: informe 0 quando não houver valor")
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
    valor_ibs_estorno: Decimal | str | int | None = None,
    valor_cbs_estorno: Decimal | str | int | None = None,
    # 112150
    data_previsao_entrega: str | None = None,
    # 211122 e 211134: autor (1 emitente, 2 destinatário) e a UF dele (`cOrgaoAutor`, P20: "UF do autor")
    tipo_autor: str | None = None,
    uf_autor: str | None = None,
    # 211122: {nItem: vCredCBS}
    creditos_cbs: Mapping[str, Decimal | str | int] | None = None,
    # 211134: 0 = não aceite, 1 = aceite
    ind_aceitacao: str | None = None,
) -> etree._Element:
    """Monta o `evento` de um evento RTC, na ordem do XSD."""
    if tipo not in EVENTOS:
        pendente = EVENTOS_PENDENTES.get(tipo)
        raise ErroEventoRTC(
            f"tipo {tipo!r} não é gerado por este módulo"
            + (f": {pendente}" if pendente else " (tipo desconhecido)")
        )
    if not forma_chave(chave):
        raise ErroEventoRTC(f"{MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    # NT 2026.011 v1.00: P10/P11 da parte genérica (CNPJ ou CPF do autor) e, nos 7 eventos gerados aqui (2.3, 2.4, 2.6,
    # 2.7, 2.8, 2.13 e 2.17), a regra "CNPJ/CPF do Autor diverge do CNPJ/CPF do Emitente/Destinatário": todos aceitam CPF.
    tag_autor = tag_do_documento(cnpj, ErroEventoRTC, "autor")
    if ambiente not in {"1", "2"}:
        raise ErroEventoRTC(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    if not 1 <= sequencia <= 20:
        raise ErroEventoRTC(f"sequência do evento vai de 1 a 20: {sequencia}")

    descricao, _arquivo = EVENTOS[tipo]
    agora = _agora()
    momento = _dh_evento(dh_evento, agora)
    _conferir_disponibilidade(tipo, ambiente, agora.astimezone(FUSO_BRASILIA).date())
    if tipo in EXIGE_AUTOR and tipo_autor is None:
        raise ErroEventoRTC(
            f"{tipo} exige tipo_autor (1 emitente na NF-e de entrada, 2 destinatário na de saída)"
        )
    # `""` não é ausência: só `None` cai no padrão; vazio segue para a recusa do domínio abaixo.
    autor = tipo_autor if tipo_autor is not None else AUTOR_PADRAO.get(tipo, "1")
    if autor not in AUTORES_ACEITOS.get(tipo, frozenset({"1"})):
        raise ErroEventoRTC(f"tpAutor {autor!r} não é aceito no evento {tipo}")
    if autor == "2" and uf_autor is None:
        raise ErroEventoRTC(
            "com tpAutor 2 (destinatário), informe uf_autor: cOrgaoAutor é a UF do autor"
        )
    if autor == "1" and uf_autor is not None:
        # O emitente é da UF da chave (`uf`); aceitar outra UF faria o cOrgaoAutor divergir do autor do evento.
        raise ErroEventoRTC(
            "uf_autor só com tpAutor 2: com o emitente como autor, cOrgaoAutor é a UF da chave"
        )
    try:
        orgao_autor = codigo_de(uf_autor if uf_autor is not None else uf)
    except ValueError as exc:
        raise ErroEventoRTC(
            f"UF do autor fora da tabela do IBGE: {uf_autor if uf_autor is not None else uf!r}"
        ) from exc

    evento = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(evento, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:02d}")
    etree.SubElement(inf, f"{{{NS}}}cOrgao").text = AMBIENTE_NACIONAL.get(tipo) or codigo_de(uf)
    etree.SubElement(inf, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS}}}{tag_autor}").text = cnpj
    etree.SubElement(inf, f"{{{NS}}}chNFe").text = chave
    etree.SubElement(inf, f"{{{NS}}}dhEvento").text = momento
    etree.SubElement(inf, f"{{{NS}}}tpEvento").text = tipo
    etree.SubElement(inf, f"{{{NS}}}nSeqEvento").text = str(sequencia)
    etree.SubElement(inf, f"{{{NS}}}verEvento").text = VERSAO

    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versao", VERSAO)
    etree.SubElement(det, f"{{{NS}}}descEvento").text = descricao
    etree.SubElement(det, f"{{{NS}}}cOrgaoAutor").text = orgao_autor
    etree.SubElement(det, f"{{{NS}}}tpAutor").text = autor
    etree.SubElement(det, f"{{{NS}}}verAplic").text = ver_aplic

    if tipo == "112110":
        etree.SubElement(det, f"{{{NS}}}indQuitacao").text = ind_quitacao or "1"
    elif tipo == "112120":
        consumo = etree.SubElement(det, f"{{{NS}}}gConsumo")
        consumo.set("nItem", _numero_item(numero_item))
        etree.SubElement(consumo, f"{{{NS}}}vIBS").text = _dec(valor_ibs, rotulo="vIBS")
        etree.SubElement(consumo, f"{{{NS}}}vCBS").text = _dec(valor_cbs, rotulo="vCBS")
        # `gControleEstoque` é obrigatório neste evento (XSD): quantidade e unidade do que foi consumido.
        estoque = etree.SubElement(consumo, f"{{{NS}}}gControleEstoque")
        etree.SubElement(estoque, f"{{{NS}}}qtde").text = _quantidade(quantidade, rotulo="qtde")
        etree.SubElement(estoque, f"{{{NS}}}unidade").text = _unidade(unidade)
    elif tipo == "112130":
        perecimento = etree.SubElement(det, f"{{{NS}}}gPerecimento")
        perecimento.set("nItem", _numero_item(numero_item))
        etree.SubElement(perecimento, f"{{{NS}}}vIBS").text = _dec(valor_ibs, rotulo="vIBS")
        etree.SubElement(perecimento, f"{{{NS}}}vCBS").text = _dec(valor_cbs, rotulo="vCBS")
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
        etree.SubElement(item, f"{{{NS}}}vIBS").text = _dec(valor_ibs, rotulo="vIBS")
        etree.SubElement(item, f"{{{NS}}}vCBS").text = _dec(valor_cbs, rotulo="vCBS")
        estoque = etree.SubElement(item, f"{{{NS}}}gControleEstoque")
        etree.SubElement(estoque, f"{{{NS}}}qNaoFornecida").text = _quantidade(
            quantidade, rotulo="qNaoFornecida"
        )
        etree.SubElement(estoque, f"{{{NS}}}uNaoFornecida").text = _unidade(unidade)
    elif tipo == "211122":
        if not creditos_cbs:
            raise ErroEventoRTC("211122 exige ao menos um item com o crédito de CBS (gCreditoCBS)")
        for n_item, valor in creditos_cbs.items():
            if not NITEM.fullmatch(str(n_item)) or int(n_item) > 990:
                raise ErroEventoRTC(f"nItem do gCreditoCBS vai de 1 a 990: {n_item!r}")
            credito = etree.SubElement(det, f"{{{NS}}}gCreditoCBS")
            credito.set("nItem", str(int(n_item)))
            etree.SubElement(credito, f"{{{NS}}}vCredCBS").text = _centavos_exatos(valor)
    elif tipo == "211134":
        if ind_aceitacao not in {"0", "1"}:
            raise ErroEventoRTC(f"211134 exige indAceitacao 0 ou 1: {ind_aceitacao!r}")
        etree.SubElement(det, f"{{{NS}}}indAceitacao").text = ind_aceitacao
    else:  # 112150 — `EVENTOS` tem exatamente estes sete tipos, então não há fall-through
        if not data_previsao_entrega:
            raise ErroEventoRTC("112150 exige a nova data de previsão de entrega")
        etree.SubElement(det, f"{{{NS}}}dPrevEntrega").text = data_previsao_entrega

    _validar_det(det, EVENTOS[tipo][1])
    return evento


def _agora() -> datetime:
    """Relógio do servidor (ponto único, para o teste fixar a data)."""
    return datetime.now(UTC)


def _dh_evento(dh_evento: str | None, agora: datetime) -> str:
    """`dhEvento` informado: com fuso e não à frente do relógio do servidor além da tolerância."""
    if dh_evento is None:
        return dh_emi(agora)
    try:
        quando = datetime.fromisoformat(dh_evento)
    except ValueError as exc:
        raise ErroEventoRTC(f"dhEvento não é data e hora ISO 8601: {dh_evento!r}") from exc
    if quando.tzinfo is None:
        raise ErroEventoRTC(f"dhEvento precisa de fuso (AAAA-MM-DDThh:mm:ss-03:00): {dh_evento!r}")
    if quando > agora + TOLERANCIA_RELOGIO:
        raise ErroEventoRTC(f"dhEvento à frente do relógio do servidor: {dh_evento!r}")
    return dh_emi(quando)


def _centavos_exatos(valor: object) -> str:
    """`vCredCBS` (`TDec_1302`): número não negativo com no máximo 2 casas; mais casas é recusa, não arredondamento."""
    if isinstance(valor, bool) or not isinstance(valor, Decimal | str | int):
        raise ErroEventoRTC(f"vCredCBS precisa ser número: {valor!r}")
    try:
        numero = Decimal(str(valor))
    except Exception as exc:
        raise ErroEventoRTC(f"vCredCBS não é número: {valor!r}") from exc
    expoente = numero.as_tuple().exponent
    if not numero.is_finite() or (isinstance(expoente, int) and expoente < -2):
        raise ErroEventoRTC(f"vCredCBS tem no máximo 2 casas decimais: {valor!r}")
    return _dec(numero, rotulo="vCredCBS")


def _conferir_disponibilidade(tipo: str, ambiente: str, dia: date) -> None:
    """Recusa o evento antes de o serviço existir no ambiente (NT 2026.011, cronograma; P01-01 do 112110)."""
    producao_fiscal = ambiente_fiscal(ambiente) is AmbienteFiscal.PRODUCAO
    if tipo == "112110" and producao_fiscal and dia.year < ANO_112110_PRODUCAO:
        raise ErroEventoRTC(
            "112110 em produção só a partir de 2028 (NT 2026.011 v1.00, 2.3.3, P01-01, 1354: evento não disponível)"
        )
    if tipo not in DISPONIBILIDADE:
        return
    teste, producao = DISPONIBILIDADE[tipo]
    inicio = producao if producao_fiscal else teste
    if dia < inicio:
        raise ErroEventoRTC(
            f"evento {tipo} disponível a partir de {inicio:%d/%m/%Y} neste ambiente (NT 2026.011 v1.00, cronograma)"
        )


def montar_env_evento(eventos: tuple[etree._Element, ...], *, id_lote: str) -> bytes:
    """Envelope `envEvento` (o schema de cada evento exige `Signature`, validado após assinar)."""
    if not eventos:
        raise ErroEventoRTC("o lote precisa de ao menos um evento")
    if len(eventos) > 20:
        raise ErroEventoRTC("o lote aceita no máximo 20 eventos")
    if not (id_lote.isascii() and id_lote.isdigit()) or not 1 <= len(id_lote) <= 15:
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


def montar_proc_evento(env_assinado: bytes, retorno: bytes) -> bytes:
    """`procEventoNFe` = evento assinado + `retEvento` do autorizador, validado em `procEventoNFe_v1.00.xsd`.

    Só com o evento registrado (`cStat` 135/136, ou duplicidade 573): sem isso não há prova a guardar.
    """
    lidos = []
    for rotulo, xml in (("envEvento", env_assinado), ("resposta", retorno)):
        try:
            lidos.append(xml_seguro.ler_xml_externo(xml))
        except xml_seguro.XmlComDtd as exc:
            raise ErroEventoRTC(f"{rotulo} com DOCTYPE: recusado (ADR 0013)") from exc
    # `registrar` envia **um** evento por lote (NT 2026.011, 2.2: "não compor Lote"); a prova é de um evento só.
    eventos = lidos[0].findall(f"{{{NS}}}evento")
    rets = lidos[1].findall(f".//{{{NS}}}retEvento")
    if len(eventos) != 1 or len(rets) != 1:
        raise ErroEventoRTC(
            f"procEventoNFe é de um evento só: o lote tem {len(eventos)} evento(s) e {len(rets)} retEvento(s)"
        )
    evento, ret = eventos[0], rets[0]
    for campo in ("chNFe", "nSeqEvento", "tpEvento"):
        enviado = evento.findtext(f"{{{NS}}}infEvento/{{{NS}}}{campo}")
        recebido = ret.findtext(f"{{{NS}}}infEvento/{{{NS}}}{campo}")
        if enviado is None or recebido is None:
            lado = "evento enviado" if enviado is None else "retEvento"
            raise ErroEventoRTC(f"{lado} sem {campo}: não há como parear o retorno com o evento")
        if enviado != recebido:
            raise ErroEventoRTC(
                f"retEvento não é deste evento: {campo} {recebido} difere de {enviado}"
            )
    cstat = ret.findtext(f"{{{NS}}}infEvento/{{{NS}}}cStat")
    if cstat not in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO:
        raise ErroEventoRTC(f"evento não registrado (cStat {cstat}): não há procEventoNFe")
    raiz = etree.Element(f"{{{NS}}}procEventoNFe", nsmap={None: NS}, versao=VERSAO)
    raiz.append(evento)
    raiz.append(ret)
    alvo = raiz_schemas() / "nfe-evento-1.00" / "procEventoNFe_v1.00.xsd"
    schema = etree.XMLSchema(etree.parse(str(alvo), xml_seguro.parser_endurecido()))
    if not schema.validate(raiz):
        raise ErroEventoRTC(f"procEventoNFe recusado: {falha_do_xsd(schema.error_log.last_error)}")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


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
    "DISPONIBILIDADE",
    "EVENTOS",
    "EVENTOS_PENDENTES",
    "PASTA",
    "ErroEventoRTC",
    "ResultadoEventoRTC",
    "assinar_env_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
    "montar_proc_evento",
]
