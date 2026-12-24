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

**NFC-e (modelo 65)**: o mesmo evento 110140 com o leiaute da NT 2014.003 v1.01 da SEFAZ-SP (pacote oficial
"Evento EPEC NFC-e", `src/notasbr/schemas/nfe-epec-nfce-0.01/`): `detEvento` sem `vST`, `tpNF` fixo em 1, `dest`
opcional (UF e CNPJ, CPF ou idEstrangeiro) e `vNF`/`vICMS` no nível do `detEvento`, não dentro de `dest`. A versão é
a do nome do schema (`eventoEPEC_v0.01.xsd`; MOC 7.0 §4.4.3: a versão vai no nome do arquivo, depois de `_v`). O
cabeçalho do evento, a assinatura por evento e a leitura do retorno são os mesmos da NF-e.

Escopo: este módulo **monta, assina e valida** o pedido, e lê o retorno. O envio ao Web Service de Registro de
Eventos do Ambiente Nacional e o fluxo da contingência (emissão com tpEmis 4, DANFE e transmissão posterior da NF-e
com a mesma chave) estão em `app.contingencia.nfe` e na rota `/v1/nfe/emitir`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import cnpj_recebido, falha_do_xsd
from app.core.fiscal import dh_emi as formatar_dh_fiscal
from app.core.schemas import raiz_schemas
from app.core.ufs import codigo_de
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    CnpjAlfanumericoNaoAceito,
    apenas_digitos,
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

ARQUIVO_ENVELOPE = "envEPEC_v1.00.xsd"

#: EPEC da NFC-e (NT 2014.003 v1.01). Versão do nome do schema oficial (`eventoEPEC_v0.01.xsd`).
VERSAO_NFCE = "0.01"
PASTA_NFCE = "nfe-epec-nfce-0.01"
ARQUIVO_ENVELOPE_NFCE = "eventoEPEC_v0.01.xsd"
#: Sucesso do EPEC da NFC-e: só `136` (NT 2014.003 §03.10; "não existe a possibilidade do retorno 135"). O `573`
#: não é retorno previsto pela NT: a repetição da mesma numeração volta `485`.
CSTAT_EPEC_NFCE_ACEITO = frozenset({"136"})
#: "Duplicidade de numeração do EPEC", regra 3P12-10 da NF-e (MOC 7.0 Visão Geral, validações do EPEC) e da NFC-e (NT
#: 2014.003 §03.9): o EPEC da numeração já existe, mas a resposta não diz de que chave nem traz o protocolo dele.
CSTAT_EPEC_DUPLICIDADE_DE_NUMERO = "485"
#: "Ambiente de Contingência EPEC bloqueado para o Emitente" (NT 2014.003 §03.9, 2P10-10), com `chNFePend`.
CSTAT_EPEC_BLOQUEADO = "142"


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
    #: `chNFePend`: chaves de EPEC pendentes de conciliação, que vêm com a rejeição 142.
    pendentes: tuple[str, ...] = ()
    #: `nSeqEvento` e `tpAmb` de `retEvento/infEvento`: com chave e tipo, identificam a qual EPEC o retorno se refere.
    sequencia: str | None = None
    tp_amb: str | None = None

    def divergencia(self, *, chave: str, ambiente: str, sequencia: int = 1) -> str | None:
        """Por que o retorno não prova o desfecho **deste** EPEC; `None` = lote processado e identificação completa.

        `chNFe`, `tpEvento` e `nSeqEvento` são `minOccurs=0` em `retEvento/infEvento` (leiauteEPEC_v1.00.xsd e
        retEventoEPEC_v0.01.xsd): o schema deixa de fora, mas sem eles o retorno pode ser de outra nota. Para valer
        como registro ou duplicidade, os quatro campos têm de vir e bater com o enviado; faltando ou divergindo, o
        desfecho fica a confirmar pela consulta. Nenhum dos dois XSD diz que o campo não vem num código específico.
        """
        if self.cstat_lote != "128":
            return f"lote não processado (cStat do lote {self.cstat_lote or 'ausente'})"
        recebida = self.sequencia
        if recebida is not None and (recebida.isascii() and recebida.isdigit()):
            recebida = str(int(recebida))
        for rotulo, valor, esperado in (
            ("chNFe", self.chave, chave),
            ("tpEvento", self.tp_evento, TIPO_EVENTO),
            ("nSeqEvento", recebida, str(sequencia)),
            ("tpAmb", self.tp_amb, ambiente),
        ):
            if valor is None:
                return f"{rotulo} ausente no retorno"
            if valor != esperado:
                return f"{rotulo} do retorno ({valor}) difere do enviado ({esperado})"
        return None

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


def _validar(xml: bytes, arquivo: str, pasta: str = PASTA) -> None:
    alvo = raiz_schemas() / pasta / arquivo
    if not alvo.is_file():
        raise ErroEPEC(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroEPEC(f"{arquivo} recusou o XML: {falha_do_xsd(schema.error_log.last_error)}")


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


def _cabecalho(
    *,
    chave: str,
    cnpj: str,
    uf: str,
    ambiente: str,
    sequencia: int,
    dh_evento: str | None,
    dh_emi: str | None,
    ver_aplic: str,
    versao: str,
) -> tuple[etree._Element, etree._Element]:
    """`evento` com o `infEvento` e o começo do `detEvento` (até `dhEmi`), comuns à NF-e e à NFC-e."""
    momento = dh_evento or formatar_dh_fiscal(datetime.now(UTC))
    emissao = dh_emi or formatar_dh_fiscal(datetime.now(UTC))

    evento = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=versao)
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
    etree.SubElement(inf, f"{{{NS}}}verEvento").text = versao

    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versao", versao)
    etree.SubElement(det, f"{{{NS}}}descEvento").text = DESC_EVENTO
    etree.SubElement(det, f"{{{NS}}}cOrgaoAutor").text = codigo_de(uf)
    etree.SubElement(det, f"{{{NS}}}tpAutor").text = AUTOR_EMITENTE
    etree.SubElement(det, f"{{{NS}}}verAplic").text = ver_aplic
    etree.SubElement(det, f"{{{NS}}}dhEmi").text = emissao
    return evento, det


def _conferir_base(chave: str, cnpj: str, ie: str, ambiente: str, sequencia: int) -> None:
    if not forma_chave(chave):
        raise ErroEPEC(f"{MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    if not forma_cnpj(cnpj):
        raise ErroEPEC(f"CNPJ do autor: {MENSAGEM_CNPJ_INVALIDO} {cnpj_recebido(cnpj)}")
    if not ie.strip():
        raise ErroEPEC("EPEC exige a IE do autor (campo obrigatório no leiaute)")
    if ambiente not in {"1", "2"}:
        raise ErroEPEC(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    if not 1 <= sequencia <= 20:
        raise ErroEPEC(f"sequência do evento vai de 1 a 20: {sequencia}")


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
    dest_id_estrangeiro: str | None = None,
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
    _conferir_base(chave, cnpj, ie, ambiente, sequencia)
    if tp_nf not in {"0", "1"}:
        raise ErroEPEC(f"tpNF precisa ser '0' (entrada) ou '1' (saída): {tp_nf!r}")
    if sum(map(bool, (dest_cnpj, dest_cpf, dest_id_estrangeiro))) != 1:
        raise ErroEPEC(
            "informe exatamente um identificador do destinatário: CNPJ, CPF ou idEstrangeiro"
        )
    if dest_cnpj and not forma_cnpj(dest_cnpj):
        raise ErroEPEC(f"CNPJ do destinatário: {MENSAGEM_CNPJ_INVALIDO} {cnpj_recebido(dest_cnpj)}")
    try:
        exigir_chave_numerica(chave, leiaute=LEIAUTE)
        exigir_cnpj_numerico(cnpj, leiaute=LEIAUTE)
        exigir_cnpj_numerico(dest_cnpj, leiaute=LEIAUTE)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroEPECCnpjAlfa(str(erro)) from erro
    if dest_cpf and (len(dest_cpf) != 11 or apenas_digitos(dest_cpf) != dest_cpf):
        raise ErroEPEC(
            f"CPF do destinatário precisa ter 11 dígitos (recebido com {len(dest_cpf)} posições)"
        )

    evento, det = _cabecalho(
        chave=chave,
        cnpj=cnpj,
        uf=uf,
        ambiente=ambiente,
        sequencia=sequencia,
        dh_evento=dh_evento,
        dh_emi=dh_emi,
        ver_aplic=ver_aplic,
        versao=VERSAO,
    )
    etree.SubElement(det, f"{{{NS}}}tpNF").text = tp_nf
    etree.SubElement(det, f"{{{NS}}}IE").text = ie

    destinatario = etree.SubElement(det, f"{{{NS}}}dest")
    etree.SubElement(destinatario, f"{{{NS}}}UF").text = dest_uf.upper()
    if dest_cnpj:
        etree.SubElement(destinatario, f"{{{NS}}}CNPJ").text = dest_cnpj
    elif dest_cpf:
        etree.SubElement(destinatario, f"{{{NS}}}CPF").text = dest_cpf
    else:
        etree.SubElement(destinatario, f"{{{NS}}}idEstrangeiro").text = dest_id_estrangeiro
    if dest_ie:
        etree.SubElement(destinatario, f"{{{NS}}}IE").text = dest_ie
    etree.SubElement(destinatario, f"{{{NS}}}vNF").text = _dec(valor_nf, rotulo="vNF")
    etree.SubElement(destinatario, f"{{{NS}}}vICMS").text = _dec(valor_icms, rotulo="vICMS")
    etree.SubElement(destinatario, f"{{{NS}}}vST").text = _dec(valor_st, rotulo="vST")
    return evento


def montar_evento_nfce(
    *,
    chave: str,
    cnpj: str,
    uf: str,
    ie: str,
    valor_nf: str | int,
    valor_icms: str | int,
    ambiente: str,
    dh_emi: str,
    dest_uf: str | None = None,
    dest_cnpj: str | None = None,
    dest_cpf: str | None = None,
    dest_id_estrangeiro: str | None = None,
    ver_aplic: str = "open_notas_br",
    dh_evento: str | None = None,
) -> etree._Element:
    """`evento` do EPEC da NFC-e (NT 2014.003 v1.01 §03.2), não assinado, na ordem do `eventoEPEC_v0.01.xsd`.

    Conferências locais da NT §03.9: modelo 65 e tpEmis 4 na chave (P12-30 e P12-50, rejeições 618 e 484) e
    `nSeqEvento` 1 (P20-10, 594). O destinatário é opcional; informado, vai com um só identificador (v1.01).
    """
    _conferir_base(chave, cnpj, ie, ambiente, 1)
    if chave[20:22] != "65":
        raise ErroEPEC(f"EPEC da NFC-e exige chave de modelo 65 (NT 2014.003, P12-30): {chave!r}")
    if chave[34] != "4":
        raise ErroEPEC(
            f"EPEC exige tpEmis 4 na posição 35 da chave (NT 2014.003, P12-50): {chave!r}"
        )
    identificadores = [v for v in (dest_cnpj, dest_cpf, dest_id_estrangeiro) if v]
    if dest_uf and len(identificadores) != 1:
        raise ErroEPEC(
            "destinatário do EPEC informado exige exatamente um: CNPJ, CPF ou idEstrangeiro"
        )
    if identificadores and not dest_uf:
        raise ErroEPEC("destinatário do EPEC informado exige a UF dele")
    evento, det = _cabecalho(
        chave=chave,
        cnpj=cnpj,
        uf=uf,
        ambiente=ambiente,
        sequencia=1,
        dh_evento=dh_evento,
        dh_emi=dh_emi,
        ver_aplic=ver_aplic,
        versao=VERSAO_NFCE,
    )
    etree.SubElement(det, f"{{{NS}}}tpNF").text = "1"
    etree.SubElement(det, f"{{{NS}}}IE").text = ie
    if dest_uf:
        destinatario = etree.SubElement(det, f"{{{NS}}}dest")
        etree.SubElement(destinatario, f"{{{NS}}}UF").text = dest_uf.upper()
        for tag, valor in (
            ("CNPJ", dest_cnpj),
            ("CPF", dest_cpf),
            ("idEstrangeiro", dest_id_estrangeiro),
        ):
            if valor:
                etree.SubElement(destinatario, f"{{{NS}}}{tag}").text = valor
    etree.SubElement(det, f"{{{NS}}}vNF").text = _dec(valor_nf, rotulo="vNF")
    etree.SubElement(det, f"{{{NS}}}vICMS").text = _dec(valor_icms, rotulo="vICMS")
    return evento


def montar_env_evento(
    eventos: tuple[etree._Element, ...], *, id_lote: str, versao: str = VERSAO
) -> bytes:
    """Envelope `envEvento` do EPEC, validado no XSD oficial."""
    if not eventos:
        raise ErroEPEC("o lote precisa de ao menos um evento")
    if len(eventos) > 20:
        raise ErroEPEC("o lote aceita no máximo 20 eventos")
    if not (id_lote.isascii() and id_lote.isdigit()) or not 1 <= len(id_lote) <= 15:
        raise ErroEPEC(f"idLote precisa ter de 1 a 15 dígitos: {id_lote!r}")

    raiz = etree.Element(f"{{{NS}}}envEvento", nsmap={None: NS}, versao=versao)
    etree.SubElement(raiz, f"{{{NS}}}idLote").text = id_lote
    for evento in eventos:
        raiz.append(evento)
    # Sem validar aqui: o XSD do envelope **exige** `Signature` em cada evento, então um lote ainda não assinado
    # é inválido por definição. A validação acontece em `assinar_env_evento`, depois da assinatura — validar antes
    # só produziria erro garantido (e foi o que aconteceu na primeira tentativa).
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar_env_evento(
    xml: bytes, certificado, *, pasta: str = PASTA, arquivo: str = ARQUIVO_ENVELOPE
) -> bytes:
    """Assina **cada evento** e valida no XSD do envelope (o da NF-e ou, com `pasta`/`arquivo`, o da NFC-e)."""
    from app.nfe.assinatura import assinar_nfe

    raiz = etree.fromstring(xml)
    for evento in raiz.findall(f"{{{NS}}}evento"):
        assinado = assinar_nfe(etree.tostring(evento), certificado)
        raiz.replace(evento, etree.fromstring(assinado))
    final = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    _validar(final, arquivo, pasta)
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
        sequencia=texto("./nfe:retEvento/nfe:infEvento/nfe:nSeqEvento"),
        tp_amb=texto("./nfe:retEvento/nfe:infEvento/nfe:tpAmb"),
        pendentes=tuple(
            str(valor).strip()
            for valor in raiz.xpath(
                "./nfe:retEvento/nfe:infEvento/nfe:chNFePend/text()", namespaces=ns
            )
        ),
    )


__all__ = [
    "ARQUIVO_ENVELOPE_NFCE",
    "AUTOR_EMITENTE",
    "CSTAT_EPEC_ACEITO",
    "CSTAT_EPEC_BLOQUEADO",
    "CSTAT_EPEC_DUPLICIDADE_DE_NUMERO",
    "CSTAT_EPEC_NFCE_ACEITO",
    "DESC_EVENTO",
    "PASTA",
    "PASTA_NFCE",
    "TIPO_EVENTO",
    "VERSAO_NFCE",
    "ErroEPEC",
    "ResultadoEPEC",
    "assinar_env_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
    "montar_evento_nfce",
]
