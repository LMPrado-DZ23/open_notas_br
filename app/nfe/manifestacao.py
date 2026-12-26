"""Manifestação do destinatário (eventos 210200, 210210, 210220 e 210240).

**O mapeamento código → texto vem da documentação dentro do XSD oficial**, e contraria boa parte das referências de
terceiros:

| `tpEvento` | `descEvento` (literal do schema) | `xJust` |
|---|---|---|
| **210200** | `Confirmacao da Operacao` | não |
| **210210** | `Ciencia da Operacao` | não |
| **210220** | `Desconhecimento da Operacao` | opcional |
| **210240** | `Operacao nao Realizada` | **sim** |

Ou seja: **ciência é 210210**, não 210200. Quem troca os dois manda a manifestação errada, e o autorizador registra
outra coisa. Os quatro textos são copiados do `enumeration` de cada `e2102xx_v1.00.xsd` e há teste que confere
contra o schema.

O envelope é `envEvento` (`idLote` de 1 a 15 dígitos, até 20 eventos), e cada `evento` precisa de `Signature`
dentro do `infEvento`. `cOrgao` é o código IBGE da UF da chave; para o Ambiente Nacional, o schema manda usar 90.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.fiscal import em_brasilia
from app.core.schemas import raiz_schemas
from app.nfe.identidade import tag_do_documento
from app.nfe.validacao import ErroValidacaoNFe
from notasbr.cadastros import (
    CnpjAlfanumericoNaoAceito,
    exigir_cnpj_numerico,
)
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, exigir_chave_numerica, forma_chave

NS = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "1.00"
ORGAO_AMBIENTE_NACIONAL = "90"
#: Leiaute vigente da manifestação: `e210200_v1.00.xsd` e irmãos do `PL_EventoManDest_v1.01`
#: (`sources/oficiais/nfe/manifestacao-v1.01/`), com `TChNFe` e `TCnpj` ainda só numéricos.
LEIAUTE = "da Manifestação do Destinatário (PL_EventoManDest_v1.01, eventos 2102xx v1.00)"

TIPO_CONFIRMACAO = "210200"
TIPO_CIENCIA = "210210"
TIPO_DESCONHECIMENTO = "210220"
TIPO_NAO_REALIZADA = "210240"

DESCRICOES = {
    TIPO_CONFIRMACAO: "Confirmacao da Operacao",
    TIPO_CIENCIA: "Ciencia da Operacao",
    TIPO_DESCONHECIMENTO: "Desconhecimento da Operacao",
    TIPO_NAO_REALIZADA: "Operacao nao Realizada",
}
#: NT 2020.001 v1.60, regra H01 (rejeição 595): só a "Operação não Realizada" exige justificativa. No desconhecimento
#: o `e210220_v1.00.xsd` traz `xJust` com `minOccurs="0"`; nos outros dois ela não existe.
EXIGEM_JUSTIFICATIVA = frozenset({TIPO_NAO_REALIZADA})
ACEITAM_JUSTIFICATIVA = frozenset({TIPO_DESCONHECIMENTO, TIPO_NAO_REALIZADA})
#: As manifestações finais (Ajuste SINIEF 07/05, cl. 15ª-C, caput). A ciência não é uma delas.
CONCLUSIVAS = frozenset({TIPO_CONFIRMACAO, TIPO_DESCONHECIMENTO, TIPO_NAO_REALIZADA})
#: Ajuste SINIEF 07/05, cl. 15ª-C, §2º ("até duas vezes cada") e NT 2020.001 v1.60, 3.E e regra H02 (rejeição 594:
#: `nSeqEvento` no máximo 2, que vale para todo evento do destinatário).
MAXIMO_POR_TIPO = 2
FONTE_LIMITE = (
    "Ajuste SINIEF 07/05, cl. 15ª-C, §2º; NT 2020.001 v1.60, item 3.E e regra H02 (rejeição 594)"
)
#: Dias corridos da autorização: Ajuste SINIEF 07/05, cl. 15ª-C, caput (redação do Ajuste 14/26, desde 01/06/2026) e §4º;
#: NT 2020.001 v1.60, item 4. Antes de 01/06/2026 o caput dava 180 dias, já vencidos para toda nota daquele tempo.
PRAZO_CONCLUSIVA = timedelta(days=90)
PRAZO_CIENCIA = timedelta(days=10)
#: Cl. 15ª-C, §3º: retificação em até 30 dias da primeira manifestação.
PRAZO_RETIFICACAO = timedelta(days=30)
FONTE_PRAZO = "Ajuste SINIEF 07/05, cl. 15ª-C; NT 2020.001 v1.60, item 4 e regra H03 (rejeição 596)"
JUSTIFICATIVA_MIN = 15
JUSTIFICATIVA_MAX = 255
MAXIMO_EVENTOS = 20


def ultimo_dia(tipo: str, autorizada_em: datetime, primeira_em: datetime | None = None) -> date:
    """Último dia (Brasília) em que o autorizador ainda recebe a manifestação.

    A retificação tem prazo próprio, da primeira manifestação, e a NT manda observar os dois: vale o que vence depois. Só o
    que passou dos dois é recusado aqui; o resto quem decide é o autorizador.
    """
    if tipo not in CONCLUSIVAS:
        return em_brasilia(autorizada_em).date() + PRAZO_CIENCIA
    limite = em_brasilia(autorizada_em).date() + PRAZO_CONCLUSIVA
    if primeira_em is None:
        return limite
    return max(limite, em_brasilia(primeira_em).date() + PRAZO_RETIFICACAO)


class ErroManifestacao(ValueError):
    """Evento fora do leiaute ou combinação que o autorizador não aceita."""


class ErroManifestacaoCnpjAlfa(ErroManifestacao):
    """Chave ou CNPJ alfanumérico: o leiaute da manifestação ainda só aceita dígitos."""


@dataclass(frozen=True, slots=True)
class ResultadoManifestacao:
    cstat_lote: str
    motivo_lote: str | None
    eventos: tuple[dict[str, str | None], ...]

    @property
    def registrados(self) -> int:
        """Quantos eventos voltaram com `135` (registrado) ou `573` (duplicado, já estava)."""
        return sum(1 for evento in self.eventos if evento.get("cstat") in {"135", "573"})


def _agora() -> str:
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")


def _validar(xml: bytes) -> None:
    alvo = raiz_schemas() / "nfe-manifestacao-1.00" / "envConfRecebto_v1.00.xsd"
    if not alvo.is_file():
        raise ErroValidacaoNFe(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroValidacaoNFe(
            f"envEvento recusado pelo schema: {falha_do_xsd(schema.error_log.last_error)}"
        )


def montar_evento(
    *,
    chave: str,
    cnpj: str,
    tipo: str,
    sequencia: int = 1,
    ambiente: str,
    justificativa: str | None = None,
    c_orgao: str | None = None,
    dh_evento: str | None = None,
) -> etree._Element:
    """Monta um `evento` (não assinado) da manifestação."""
    if tipo not in DESCRICOES:
        raise ErroManifestacao(f"tipo de evento inválido: {tipo!r} (aceitos {sorted(DESCRICOES)})")
    if not forma_chave(chave):
        raise ErroManifestacao(f"{MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    # NT 2020.001 v1.60, P10/P11: o autor da manifestação é o CNPJ ou o CPF do destinatário.
    tag_autor = tag_do_documento(cnpj, ErroManifestacao, "destinatário")
    try:
        exigir_chave_numerica(chave, leiaute=LEIAUTE)
        exigir_cnpj_numerico(cnpj, leiaute=LEIAUTE)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroManifestacaoCnpjAlfa(str(erro)) from erro
    if not 1 <= sequencia <= MAXIMO_POR_TIPO:
        raise ErroManifestacao(
            f"sequência do evento vai de 1 a {MAXIMO_POR_TIPO}: {sequencia} ({FONTE_LIMITE})"
        )
    if ambiente not in {"1", "2"}:
        raise ErroManifestacao(f"ambiente precisa ser '1' ou '2': {ambiente!r}")

    texto_justificativa = " ".join((justificativa or "").split())
    if tipo in EXIGEM_JUSTIFICATIVA or (tipo in ACEITAM_JUSTIFICATIVA and texto_justificativa):
        if not (JUSTIFICATIVA_MIN <= len(texto_justificativa) <= JUSTIFICATIVA_MAX):
            raise ErroManifestacao(
                f"justificativa do evento {tipo} precisa ter de {JUSTIFICATIVA_MIN} a "
                f"{JUSTIFICATIVA_MAX} caracteres"
            )
    elif texto_justificativa:
        # Mandar `xJust` onde o schema não previu é recusado pelo XSD; recusar aqui dá erro compreensível.
        raise ErroManifestacao(f"o evento {tipo} não aceita justificativa")

    evento = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(evento, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:02d}")
    etree.SubElement(inf, f"{{{NS}}}cOrgao").text = c_orgao or ORGAO_AMBIENTE_NACIONAL
    etree.SubElement(inf, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS}}}{tag_autor}").text = cnpj
    etree.SubElement(inf, f"{{{NS}}}chNFe").text = chave
    etree.SubElement(inf, f"{{{NS}}}dhEvento").text = dh_evento or _agora()
    etree.SubElement(inf, f"{{{NS}}}tpEvento").text = tipo
    etree.SubElement(inf, f"{{{NS}}}nSeqEvento").text = str(sequencia)
    etree.SubElement(inf, f"{{{NS}}}verEvento").text = VERSAO

    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versao", VERSAO)
    etree.SubElement(det, f"{{{NS}}}descEvento").text = DESCRICOES[tipo]
    if texto_justificativa:
        etree.SubElement(det, f"{{{NS}}}xJust").text = texto_justificativa
    return evento


def montar_env_evento(eventos: tuple[etree._Element, ...], *, id_lote: str) -> bytes:
    """Junta os eventos no `envEvento` e valida no XSD (a assinatura entra antes de enviar)."""
    if not eventos:
        raise ErroManifestacao("o lote precisa de ao menos um evento")
    if len(eventos) > MAXIMO_EVENTOS:
        raise ErroManifestacao(f"o lote aceita no máximo {MAXIMO_EVENTOS} eventos")
    if not (id_lote.isascii() and id_lote.isdigit()) or not 1 <= len(id_lote) <= 15:
        raise ErroManifestacao(f"idLote precisa ter de 1 a 15 dígitos: {id_lote!r}")

    raiz = etree.Element(f"{{{NS}}}envEvento", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}idLote").text = id_lote
    for evento in eventos:
        raiz.append(evento)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar_env_evento(xml: bytes, certificado) -> bytes:
    """Assina cada `evento` do lote e valida no XSD.

    A assinatura é **por evento**, não do envelope: o schema pede `Signature` dentro de cada `infEvento`. Assinar
    o envelope inteiro produziria lote recusado.
    """
    from app.nfe.assinatura import assinar_nfe

    raiz = etree.fromstring(xml)
    for evento in raiz.findall(f"{{{NS}}}evento"):
        assinado = assinar_nfe(etree.tostring(evento), certificado)
        raiz.replace(evento, etree.fromstring(assinado))
    final = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    _validar(final)
    return final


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

    if raiz.tag == f"{{{NS}}}retEnvEvento":
        return raiz
    internos = raiz.xpath(".//nfe:retEnvEvento", namespaces={"nfe": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retEnvEvento")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoManifestacao:
    """Lê `retEnvEvento`. `cStat` do lote (`128`) não é o do evento (`135`/`573`)."""
    raiz = _raiz(dados)
    ns = {"nfe": NS}

    def texto(no: etree._Element, caminho: str) -> str | None:
        valores = no.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    eventos: list[dict[str, str | None]] = []
    for ret_evento in raiz.xpath("./nfe:retEvento", namespaces=ns):
        inf = ret_evento.find(f"{{{NS}}}infEvento")
        if inf is None:
            continue
        eventos.append(
            {
                "cstat": texto(inf, "./nfe:cStat"),
                "motivo": texto(inf, "./nfe:xMotivo"),
                "chave": texto(inf, "./nfe:chNFe"),
                "tipo_evento": texto(inf, "./nfe:tpEvento"),
                "sequencia": texto(inf, "./nfe:nSeqEvento"),
                "protocolo": texto(inf, "./nfe:nProt"),
            }
        )

    return ResultadoManifestacao(
        cstat_lote=texto(raiz, "./nfe:cStat") or "",
        motivo_lote=texto(raiz, "./nfe:xMotivo"),
        eventos=tuple(eventos),
    )


__all__ = [
    "ACEITAM_JUSTIFICATIVA",
    "CONCLUSIVAS",
    "DESCRICOES",
    "EXIGEM_JUSTIFICATIVA",
    "MAXIMO_EVENTOS",
    "MAXIMO_POR_TIPO",
    "ORGAO_AMBIENTE_NACIONAL",
    "TIPO_CIENCIA",
    "TIPO_CONFIRMACAO",
    "TIPO_DESCONHECIMENTO",
    "TIPO_NAO_REALIZADA",
    "ErroManifestacao",
    "ResultadoManifestacao",
    "assinar_env_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
    "ultimo_dia",
]
