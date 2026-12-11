"""Eventos de CT-e 4.00: cancelamento (110111) e carta de correção (110110).

Os três textos que o leiaute **fixa** vêm do XSD, não de memória:

| Campo | Valor | Onde está fixado |
|---|---|---|
| `descEvento` do cancelamento | `Cancelamento` | `evCancCTe_v4.00.xsd` (enumeração) |
| `descEvento` da CC-e | `Carta de Correção` / `Carta de Correcao` | `evCCeCTe_v4.00.xsd` (enumeração) |
| `xCondUso` da CC-e | literal do art. 58-B do Convênio SINIEF 06/89 | `evCCeCTe_v4.00.xsd` (enumeração) |

O `xCondUso` é copiado **byte a byte** da enumeração do schema: é texto legal, e "corrigir" a acentuação faria
o autorizador recusar. Por isso ele é uma constante com o texto do XSD e um teste que confere contra o schema.

O que este módulo não faz: decidir se o evento é permitido (prazo de cancelamento, por exemplo). Essa regra é do
autorizador e vem na resposta com `cStat` e motivo — inventar prazo aqui seria regra fiscal sem fonte.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from lxml import etree

from app.core.schemas import raiz_schemas
from app.nfe.transporte import ClienteSefaz, RespostaSefaz

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoEventoV4"
ACAO = f"{NS_SERVICO}/cteRecepcaoEvento"
ELEMENTO_DADOS = "cteDadosMsg"
SOAP_VERSAO = "1.2"
VERSAO = "4.00"

TIPO_CANCELAMENTO = "110111"
TIPO_CARTA_CORRECAO = "110110"

DESC_CANCELAMENTO = "Cancelamento"
DESC_CCE = "Carta de Correção"

#: Literal do art. 58-B do Convênio SINIEF 06/89, copiado da enumeração de `evCCeCTe_v4.00.xsd`.
X_COND_USO = (
    "A Carta de Correção é disciplinada pelo Art. 58-B do CONVÊNIO/SINIEF 06/89: Fica permitida a utilização "
    "de carta de correção, para regularização de erro ocorrido na emissão de documentos fiscais relativos à "
    "prestação de serviço de transporte, desde que o erro não esteja relacionado com: I - as variáveis que "
    "determinam o valor do imposto tais como: base de cálculo, alíquota, diferença de preço, quantidade, valor "
    "da prestação;II - a correção de dados cadastrais que implique mudança do emitente, tomador, remetente ou "
    "do destinatário;III - a data de emissão ou de saída."
)

JUSTIFICATIVA_MIN = 15
JUSTIFICATIVA_MAX = 255
GRUPO_MAX = 20
CAMPO_MAX = 20
VALOR_MAX = 500


class ErroEventoCTe(ValueError):
    """Evento fora do que o leiaute aceita: motivo curto, sequência inválida, correção vazia."""


@dataclass(frozen=True, slots=True)
class Correcao:
    """Uma linha da carta de correção: grupo, campo, valor novo e, opcionalmente, o item."""

    grupo: str
    campo: str
    valor: str
    item: int | None = None


def _assinar(xml: bytes, certificado) -> bytes:
    from app.nfe.assinatura import assinar_nfe

    return assinar_nfe(xml, certificado)


def _validar(xml: bytes) -> None:
    """Valida no XSD do evento. Sem isso, um `descEvento` errado só apareceria na recusa da SEFAZ."""
    alvo = raiz_schemas() / "cte-4.00" / "eventoCTe_v4.00.xsd"
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroEventoCTe(f"evento recusado pelo schema: {schema.error_log.last_error}")


def _agora() -> str:
    """Data do evento no fuso de Brasília, no formato que o leiaute exige."""
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")


def _cabecalho_evento(
    *, chave: str, tipo: str, cnpj: str, n_seq: int, ambiente: str, dh_evento: str | None
) -> tuple[etree._Element, etree._Element]:
    if len(chave) != 44 or not chave.isdigit():
        raise ErroEventoCTe(f"chave do CT-e precisa ter 44 dígitos: {chave!r}")
    if len(cnpj) != 14 or not cnpj.isdigit():
        # O CNPJ é do tenant, nunca literal: hardcodar aqui emitiria evento em nome de outra empresa.
        raise ErroEventoCTe(f"CNPJ precisa ter 14 dígitos: {cnpj!r}")
    if not 1 <= n_seq <= 999:
        # `nSeqEvento` é `[0-9]{1,3}` no schema; o Id usa 3 dígitos (ver comentário abaixo).
        raise ErroEventoCTe(f"sequência do evento vai de 1 a 999: {n_seq}")

    raiz = etree.Element(f"{{{NS_CTE}}}eventoCTe", nsmap={None: NS_CTE}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS_CTE}}}infEvento")
    # O XSD documenta "ID + tpEvento + chave + nSeqEvento", mas o `pattern` do atributo exige
    # `ID[0-9]{12}[A-Z0-9]{12}[0-9]{29}` — 53 caracteres depois de "ID". Com 6 do tipo e 44 da chave, só fecha
    # com a sequência em **3 dígitos**. Sequência com 1 ou 2 dígitos é recusada pelo próprio schema: foi o que a
    # validação mostrou na primeira tentativa (o evento não passava do XSD). As larguras de tipo, chave e
    # sequência já são validadas acima, então o comprimento aqui é consequência, não condição.
    inf.set("Id", f"ID{tipo}{chave}{n_seq:03d}")
    etree.SubElement(inf, f"{{{NS_CTE}}}cOrgao").text = chave[:2]
    etree.SubElement(inf, f"{{{NS_CTE}}}tpAmb").text = ambiente
    etree.SubElement(inf, f"{{{NS_CTE}}}CNPJ").text = cnpj
    etree.SubElement(inf, f"{{{NS_CTE}}}chCTe").text = chave
    etree.SubElement(inf, f"{{{NS_CTE}}}dhEvento").text = dh_evento or _agora()
    etree.SubElement(inf, f"{{{NS_CTE}}}tpEvento").text = tipo
    etree.SubElement(inf, f"{{{NS_CTE}}}nSeqEvento").text = str(n_seq)
    det = etree.SubElement(inf, f"{{{NS_CTE}}}detEvento")
    det.set("versaoEvento", VERSAO)
    return raiz, det


def montar_cancelamento(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    justificativa: str,
    n_seq: int = 1,
    ambiente: str = "2",
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoCTe` de cancelamento (ainda **sem** assinatura)."""
    texto = " ".join(justificativa.split())
    if not (JUSTIFICATIVA_MIN <= len(texto) <= JUSTIFICATIVA_MAX):
        raise ErroEventoCTe(
            f"justificativa precisa ter de {JUSTIFICATIVA_MIN} a {JUSTIFICATIVA_MAX} caracteres: "
            f"{len(texto)}"
        )
    if not protocolo.strip():
        # Sem protocolo não há autorização para cancelar; aceitar vazio geraria recusa incompreensível.
        raise ErroEventoCTe("cancelamento exige o protocolo de autorização do CT-e")

    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_CANCELAMENTO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_CTE}}}evCancCTe")
    etree.SubElement(dados, f"{{{NS_CTE}}}descEvento").text = DESC_CANCELAMENTO
    etree.SubElement(dados, f"{{{NS_CTE}}}nProt").text = protocolo.strip()
    etree.SubElement(dados, f"{{{NS_CTE}}}xJust").text = texto
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def montar_carta_correcao(
    *,
    chave: str,
    cnpj: str,
    correcoes: tuple[Correcao, ...],
    n_seq: int = 1,
    ambiente: str = "2",
    dh_evento: str | None = None,
) -> bytes:
    """Monta o `eventoCTe` de carta de correção (ainda **sem** assinatura)."""
    if not correcoes:
        raise ErroEventoCTe("carta de correção exige ao menos uma correção")
    for correcao in correcoes:
        _validar_correcao(correcao)

    raiz, det = _cabecalho_evento(
        chave=chave,
        tipo=TIPO_CARTA_CORRECAO,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = etree.SubElement(det, f"{{{NS_CTE}}}evCCeCTe")
    etree.SubElement(dados, f"{{{NS_CTE}}}descEvento").text = DESC_CCE
    for correcao in correcoes:
        item = etree.SubElement(dados, f"{{{NS_CTE}}}infCorrecao")
        etree.SubElement(item, f"{{{NS_CTE}}}grupoAlterado").text = correcao.grupo
        etree.SubElement(item, f"{{{NS_CTE}}}campoAlterado").text = correcao.campo
        etree.SubElement(item, f"{{{NS_CTE}}}valorAlterado").text = correcao.valor
        if correcao.item is not None:
            etree.SubElement(item, f"{{{NS_CTE}}}nroItemAlterado").text = str(correcao.item)
    etree.SubElement(dados, f"{{{NS_CTE}}}xCondUso").text = X_COND_USO
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def _validar_correcao(correcao: Correcao) -> None:
    if not (1 <= len(correcao.grupo) <= GRUPO_MAX):
        raise ErroEventoCTe(f"grupo alterado precisa ter de 1 a {GRUPO_MAX} caracteres")
    if not (1 <= len(correcao.campo) <= CAMPO_MAX):
        raise ErroEventoCTe(f"campo alterado precisa ter de 1 a {CAMPO_MAX} caracteres")
    if not (1 <= len(correcao.valor) <= VALOR_MAX):
        raise ErroEventoCTe(f"valor alterado precisa ter de 1 a {VALOR_MAX} caracteres")
    if correcao.item is not None and correcao.item < 1:
        raise ErroEventoCTe("item alterado começa em 1")


def assinar(xml: bytes, certificado) -> bytes:
    """Assina o evento e valida no XSD — o schema exige `Signature` dentro do `eventoCTe`."""
    assinado = _assinar(xml, certificado)
    _validar(assinado)
    return assinado


async def enviar_evento(sefaz: ClienteSefaz, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Envia o evento já assinado. `url` vem da tabela oficial; nenhum literal de endereço aqui."""
    # Procura a tag como ela aparece no XML (`<Signature xmlns=...>`). A forma Clark
    # (`{namespace}Signature`) nunca aparece em bytes — foi o erro que fez o envio recusar evento assinado.
    if b"<Signature" not in evento_assinado:
        raise ErroEventoCTe("evento precisa estar assinado antes do envio")
    return await sefaz.chamar(
        url=url,
        xml_fiscal=evento_assinado,
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
    )


__all__ = [
    "ACAO",
    "DESC_CANCELAMENTO",
    "DESC_CCE",
    "ELEMENTO_DADOS",
    "NS_SERVICO",
    "SOAP_VERSAO",
    "TIPO_CANCELAMENTO",
    "TIPO_CARTA_CORRECAO",
    "X_COND_USO",
    "Correcao",
    "ErroEventoCTe",
    "assinar",
    "enviar_evento",
    "montar_cancelamento",
    "montar_carta_correcao",
]
