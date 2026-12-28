"""Eventos da NF-e: cancelamento (110111), carta de correção (110110) e o que os outros eventos do emitente dividem.

Envelope e estrutura vêm do **schema oficial** (pacote 010d, `envEvento_v1.00.xsd`). Os campos do `detEvento`
vêm da **MOC 7.0** §4.9.1 e §4.10.1 — e isso precisa ficar explícito, porque o schema usa `xs:any` no
detalhe: ele **não valida** o conteúdo do evento, só o envelope. Quem garante o detalhe é o teste campo a
campo contra a tabela da MOC (`tests/test_nfe_evento.py`).

Regras que o código impõe (e que a MOC exige):

- `Id` do `infEvento` = `ID` + `tpEvento` + `chave` + `nSeqEvento` com dois dígitos;
- `nSeqEvento` de 1 a 20 (o schema limita a 2 dígitos; a MOC usa 1..20 na prática);
- cancelamento: `nProt` (protocolo da NF-e) e `xJust` de **15 a 255** caracteres;
- CC-e: `xCorrecao` de **15 a 1000** e `xCondUso` com o texto **literal** do Convênio S/N (com ou sem acento).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from lxml import etree

from app.core import xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.assinatura import assinar_nfe
from app.nfe.identidade import tag_do_documento
from app.nfe.validacao import ErroValidacaoNFe, validar_xml
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS: Final = "http://www.portalfiscal.inf.br/nfe"
VERSAO_EVENTO: Final = "1.00"
VERSAO_ENV: Final = "1.00"

TP_CANCELAMENTO: Final = "110111"
TP_CARTA_CORRECAO: Final = "110110"
#: Cancelamento por substituição da NFC-e (NT 2018.004 §2; no MDF-e o 110112 é outro evento, o encerramento).
TP_CANCELAMENTO_SUBSTITUICAO: Final = "110112"
#: Literal do `descEvento` no `e110112_v1.00.xsd` (enumeration, sem acento).
DESC_CANCELAMENTO_SUBSTITUICAO: Final = "Cancelamento por substituicao"
#: `tpAutor` 1 = Empresa Emitente: único valor do `e110112_v1.00.xsd` (NT 2018.004 §2.1, P21).
AUTOR_EMITENTE: Final = "1"
#: `verAplic` do autor (P22, `TVerAplic`, 1 a 20 caracteres), o mesmo literal do EPEC da NF-e.
VERSAO_APLICATIVO: Final = "open_notas_br"
#: Pacote oficial "Evento NFC-e cancelamento por substituição" (Evento_CancSubst_v1.01), instalado sem alteração.
PASTA_CANCSUBST: Final = "cancsubst-1.00"
#: Conciliação financeira (ECONF) e o cancelamento dela (NT 2024.002): regras em `app.nfe.econf`.
TP_ECONF: Final = "110750"
TP_CANCELAMENTO_ECONF: Final = "110751"
#: Insucesso na entrega e o cancelamento dele (NT 2023.005): regras em `app.nfe.entrega`.
TP_INSUCESSO: Final = "110192"
TP_CANCELAMENTO_INSUCESSO: Final = "110193"
#: Comprovante de entrega e o cancelamento dele (NT 2021.001): regras em `app.nfe.entrega`.
TP_COMPROVANTE: Final = "110130"
TP_CANCELAMENTO_COMPROVANTE: Final = "110131"
#: Transportador autorizado a baixar o XML (NT 2020.007): regras em `app.nfe.ator_interessado`.
TP_ATOR_INTERESSADO: Final = "110150"
#: Prorrogação da suspensão do ICMS e o cancelamento de cada prazo (NT 2015.001): regras em `app.nfe.prorrogacao`.
TP_PRORROGACAO_1: Final = "111500"
TP_PRORROGACAO_2: Final = "111501"
TP_CANCELAMENTO_PRORROGACAO_1: Final = "111502"
TP_CANCELAMENTO_PRORROGACAO_2: Final = "111503"
#: Eventos cujo pacote oficial traz envelope e `evento` próprios, que fecham o `detEvento` (o genérico tem
#: `xs:any`): pasta, XSD do envelope e XSD do evento.
LEIAUTE_PROPRIO: Final[dict[str, tuple[str, str, str]]] = {
    TP_CANCELAMENTO_SUBSTITUICAO: (
        PASTA_CANCSUBST,
        "envEventoCancSubst_v1.00.xsd",
        "eventoCancSubst_v1.00.xsd",
    ),
    TP_ECONF: ("econf-1.00", "envEventoEConf_v1.00.xsd", "EventoEConf_v1.00.xsd"),
    TP_CANCELAMENTO_ECONF: (
        "econf-1.00",
        "envEventoCancEConf_v1.00.xsd",
        "EventoCancEConf_v1.00.xsd",
    ),
    TP_ATOR_INTERESSADO: (
        "ator-1.00",
        "envEventoAtorInteressado_v1.00.xsd",
        "eventoAtorInteressado_v1.00.xsd",
    ),
    TP_COMPROVANTE: ("entrega-1.00", "envEventoEntregaNFe_v1.00.xsd", "EventoEntregaNFe_v1.00.xsd"),
    TP_CANCELAMENTO_COMPROVANTE: (
        "entrega-1.00",
        "envEventoCancEntregaNFe_v1.00.xsd",
        "EventoCancEntregaNFe_v1.00.xsd",
    ),
    TP_INSUCESSO: (
        "insucesso-1.00",
        "envEventoInsucessoNFe_v1.00.xsd",
        "EventoInsucessoNFe_v1.00.xsd",
    ),
    TP_CANCELAMENTO_INSUCESSO: (
        "insucesso-1.00",
        "envEventoCancInsucessoNFe_v1.00.xsd",
        "EventoCancInsucessoNFe_v1.00.xsd",
    ),
    **dict.fromkeys(
        (
            TP_PRORROGACAO_1,
            TP_PRORROGACAO_2,
            TP_CANCELAMENTO_PRORROGACAO_1,
            TP_CANCELAMENTO_PRORROGACAO_2,
        ),
        ("prorrogacao-1.00", "envRemIndus_v1.00.xsd", "eventoRemIndus_v1.00.xsd"),
    ),
}
#: Pacote cujo envelope deixa o `detEvento` em `xs:any`: o XSD que o fecha é outro, com o `detEvento` na raiz.
DETALHE_PROPRIO: Final[dict[str, str]] = {
    tipo: f"e{tipo}_v1.00.xsd"
    for tipo in (
        TP_PRORROGACAO_1,
        TP_PRORROGACAO_2,
        TP_CANCELAMENTO_PRORROGACAO_1,
        TP_CANCELAMENTO_PRORROGACAO_2,
    )
}

#: Texto literal exigido pela MOC §4.10.1 (variante com acentuação, que é a usada pela maioria das UFs).
X_COND_USO: Final = (
    "A Carta de Correcao e disciplinada pelo paragrafo 1o-A do art. 7o do Convenio S/N, de 15 de "
    "dezembro de 1970 e pode ser utilizada para regularizacao de erro ocorrido na emissao de "
    "documento fiscal, desde que o erro nao esteja relacionado com: I - as variaveis que determinam "
    "o valor do imposto tais como: base de calculo, aliquota, diferenca de preco, quantidade, valor "
    "da operacao ou da prestacao; II - a correcao de dados cadastrais que implique mudanca do "
    "remetente ou do destinatario; III - a data de emissao ou de saida."
)

#: Faixas de tamanho da MOC. Fora delas a SEFAZ rejeita (e cada rejeição de evento consome sequência).
MIN_JUSTIFICATIVA: Final = 15
MAX_JUSTIFICATIVA: Final = 255
MIN_CORRECAO: Final = 15
MAX_CORRECAO: Final = 1000
MAX_SEQUENCIA: Final = 20


#: Conteúdo do `detEvento` na ordem do leiaute: tag e texto, ou tag e os grupos repetidos dela, em que `@nome` é atributo.
type Detalhe = dict[str, str | list[dict[str, str]]]


#: `TProt` do `tiposBasico_v4.00.xsd` e do `tiposBasico_v1.03.xsd` dos eventos: 15 posições, ou 17 conforme o modelo e a UF
#: (NT 2026.011-RTC v1.01, P24; NT 2025.002-RTC v1.62: a SEFAZ-SP, na NFC-e).
PADRAO_PROTOCOLO: Final = r"[0-9]{15}|[0-9]{17}"
#: O `TProt` do pacote do 110112 (`nfe-cancsubst-1.00/tiposBasico_v1.03.xsd`) parou nas 15: o que fazer com a NFC-e de 17.
SEM_110112_COM_17: Final = (
    "o protocolo da NFC-e a cancelar tem 17 posições, e o leiaute oficial do cancelamento por substituição (110112) só "
    "aceita 15 (NT 2018.004, P23; e110112_v1.00.xsd): nada foi enviado. O cancelamento comum (110111) aceita as 17: peça-o, "
    "se a UF ainda o aceitar para esta nota, ou trate com a SEFAZ da UF"
)


@dataclass(frozen=True, slots=True)
class Evento:
    """Dados comuns aos eventos do emitente."""

    chave: str
    #: Autor do evento: CNPJ (14) ou, para o emitente pessoa física, CPF (11), que sai na tag `CPF` do XML (o único
    #: lugar onde vai: não é gravado em coluna, logado nem devolvido fora do XML do evento). Fora do `repr`.
    cnpj: str = field(repr=False)
    tp_amb: str
    tp_evento: str
    descricao: str
    detalhe: Detalhe
    sequencia: int = 1
    quando: datetime | None = None
    #: Órgão que recebe o evento, quando não é a UF do emitente (92 = SVRS, 91 = Ambiente Nacional).
    orgao: str | None = None

    @property
    def id(self) -> str:
        """`ID` + tpEvento + chave + sequência (2 dígitos) — regra do schema e da MOC."""
        return f"ID{self.tp_evento}{self.chave}{self.sequencia:02d}"

    @property
    def c_orgao(self) -> str:
        """Órgão de recepção = UF do emitente, que são os dois primeiros dígitos da chave, salvo o `orgao` do evento.

        Fixar 91 ("ambiente nacional") seria errado para SEFAZ estadual: o evento de cancelamento é
        recebido pela UF do emitente, e é essa UF que aparece no `cOrgao`.
        """
        return self.orgao or self.chave[:2]


def validar_comum(
    chave: str, cnpj: str, sequencia: int, tp_amb: str, *, maximo: int = MAX_SEQUENCIA
) -> None:
    if not forma_chave(chave):
        raise ErroValidacaoNFe(f"chave da NF-e inválida ({MENSAGEM_CHAVE_INVALIDA}): {chave!r}")
    # `leiauteEvento_v1.00.xsd`: o autor é CNPJ ou CPF (emitente pessoa física, NT 2018.001 v1.10, 10.1 e 11.1).
    tag_do_documento(cnpj, ErroValidacaoNFe, "autor do evento")
    if not 1 <= sequencia <= maximo:
        raise ErroValidacaoNFe(f"sequência do evento fora de 1..{maximo}: {sequencia}")
    if tp_amb not in {"1", "2"}:
        raise ErroValidacaoNFe(f"ambiente inválido: {tp_amb!r}")
    if not 11 <= int(chave[:2]) <= 53:
        raise ErroValidacaoNFe(f"código de UF inválido na chave: {chave[:2]!r}")


def cancelamento(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    justificativa: str,
    tp_amb: str,
    sequencia: int = 1,
    quando: datetime | None = None,
) -> Evento:
    """Evento 110111 — MOC §4.9.1: `descEvento`, `nProt`, `xJust` (15 a 255)."""
    validar_comum(chave, cnpj, sequencia, tp_amb)
    texto = justificativa.strip()
    if not MIN_JUSTIFICATIVA <= len(texto) <= MAX_JUSTIFICATIVA:
        raise ErroValidacaoNFe(
            f"justificativa do cancelamento precisa ter {MIN_JUSTIFICATIVA} a "
            f"{MAX_JUSTIFICATIVA} caracteres (MOC §4.9.1); recebido {len(texto)}"
        )
    if not re.fullmatch(PADRAO_PROTOCOLO, protocolo):
        raise ErroValidacaoNFe(
            f"protocolo da NF-e inválido: {protocolo!r}; o leiaute aceita 15 ou 17 posições"
        )

    return Evento(
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        tp_evento=TP_CANCELAMENTO,
        descricao="Cancelamento",
        detalhe={"nProt": protocolo, "xJust": texto},
        sequencia=sequencia,
        quando=quando,
    )


def cancelamento_substituicao(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    justificativa: str,
    chave_substituta: str,
    tp_amb: str,
    sequencia: int = 1,
    quando: datetime | None = None,
) -> Evento:
    """Evento 110112 — NT 2018.004 §2.1: `cOrgaoAutor`, `tpAutor`, `verAplic`, `nProt`, `xJust`, `chNFeRef`.

    A ordem do dicionário é a ordem do `e110112_v1.00.xsd`. `cOrgaoAutor` é a UF da chave (regra P20-10, 455).
    """
    validar_comum(chave, cnpj, sequencia, tp_amb)
    if len(protocolo) == 17:
        raise ErroValidacaoNFe(SEM_110112_COM_17)
    evento = cancelamento(
        chave=chave,
        cnpj=cnpj,
        protocolo=protocolo,
        justificativa=justificativa,
        tp_amb=tp_amb,
        sequencia=sequencia,
        quando=quando,
    )
    if not forma_chave(chave_substituta):
        raise ErroValidacaoNFe(f"chave da NFC-e substituta inválida: {chave_substituta!r}")
    return Evento(
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        tp_evento=TP_CANCELAMENTO_SUBSTITUICAO,
        descricao=DESC_CANCELAMENTO_SUBSTITUICAO,
        detalhe={
            "cOrgaoAutor": chave[:2],
            "tpAutor": AUTOR_EMITENTE,
            "verAplic": VERSAO_APLICATIVO,
            "nProt": evento.detalhe["nProt"],
            "xJust": evento.detalhe["xJust"],
            "chNFeRef": chave_substituta,
        },
        sequencia=sequencia,
        quando=quando,
    )


def carta_correcao(
    *,
    chave: str,
    cnpj: str,
    correcao: str,
    tp_amb: str,
    sequencia: int = 1,
    quando: datetime | None = None,
) -> Evento:
    """Evento 110110 — MOC §4.10.1: `descEvento`, `xCorrecao` (15 a 1000), `xCondUso` literal."""
    validar_comum(chave, cnpj, sequencia, tp_amb)
    texto = correcao.strip()
    if not MIN_CORRECAO <= len(texto) <= MAX_CORRECAO:
        raise ErroValidacaoNFe(
            f"correção precisa ter {MIN_CORRECAO} a {MAX_CORRECAO} caracteres "
            f"(MOC §4.10.1); recebido {len(texto)}"
        )

    return Evento(
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        tp_evento=TP_CARTA_CORRECAO,
        descricao="Carta de Correção",
        detalhe={"xCorrecao": texto, "xCondUso": X_COND_USO},
        sequencia=sequencia,
        quando=quando,
    )


def _acrescentar(pai: etree._Element, detalhe: Detalhe) -> None:
    for tag, valor in detalhe.items():
        if isinstance(valor, str):
            etree.SubElement(pai, f"{{{NS}}}{tag}").text = valor
            continue
        for grupo in valor:
            no = etree.SubElement(pai, f"{{{NS}}}{tag}")
            for filha, texto in grupo.items():
                if filha.startswith("@"):
                    no.set(filha[1:], texto)
                else:
                    etree.SubElement(no, f"{{{NS}}}{filha}").text = texto


def _data_hora(quando: datetime | None) -> str:
    instante = quando or datetime.now(UTC)
    if instante.tzinfo is None:
        instante = instante.replace(tzinfo=UTC)
    return instante.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def montar_evento(evento: Evento) -> bytes:
    """`evento` (sem assinatura): infEvento na ordem do schema + detEvento com os campos da MOC."""
    raiz = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao=VERSAO_EVENTO)
    info = etree.SubElement(raiz, f"{{{NS}}}infEvento", Id=evento.id)
    etree.SubElement(info, f"{{{NS}}}cOrgao").text = evento.c_orgao
    etree.SubElement(info, f"{{{NS}}}tpAmb").text = evento.tp_amb
    etree.SubElement(
        info, f"{{{NS}}}{'CPF' if len(evento.cnpj) == 11 else 'CNPJ'}"
    ).text = evento.cnpj
    etree.SubElement(info, f"{{{NS}}}chNFe").text = evento.chave
    etree.SubElement(info, f"{{{NS}}}dhEvento").text = _data_hora(evento.quando)
    etree.SubElement(info, f"{{{NS}}}tpEvento").text = evento.tp_evento
    etree.SubElement(info, f"{{{NS}}}nSeqEvento").text = str(evento.sequencia)
    etree.SubElement(info, f"{{{NS}}}verEvento").text = VERSAO_EVENTO

    detalhe = etree.SubElement(info, f"{{{NS}}}detEvento", versao=VERSAO_EVENTO)
    etree.SubElement(detalhe, f"{{{NS}}}descEvento").text = evento.descricao
    _acrescentar(detalhe, evento.detalhe)

    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def assinar_evento(xml: bytes, certificado) -> bytes:
    """Assina o `evento`: a `Signature` é **filha** de `evento`, e o schema a exige.

    Reaproveita `assinar_nfe` porque o padrão de assinatura da NF-e é o mesmo (RSA-SHA1 + C14N 1.0): o
    assinador escolhe o primeiro elemento com `Id`, que aqui é o `infEvento` — exatamente o alvo correto.
    """
    return assinar_nfe(xml, certificado)


def montar_env_evento(eventos: list[bytes], *, id_lote: str) -> bytes:
    """`envEvento` com até 20 eventos (limite do schema)."""
    if not eventos:
        raise ErroValidacaoNFe("lote de eventos vazio")
    if len(eventos) > 20:
        raise ErroValidacaoNFe(f"lote com {len(eventos)} eventos; o schema aceita no máximo 20")
    if not (id_lote.isascii() and id_lote.isdigit()) or not 1 <= len(id_lote) <= 15:
        raise ErroValidacaoNFe(f"idLote inválido: {id_lote!r}")

    raiz = etree.Element(f"{{{NS}}}envEvento", nsmap={None: NS}, versao=VERSAO_ENV)
    etree.SubElement(raiz, f"{{{NS}}}idLote").text = id_lote
    for bruto in eventos:
        raiz.append(etree.fromstring(bruto))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_env_evento(xml: bytes, *, schemas_dir=None) -> None:
    """Valida o envelope no schema oficial (`envEvento_v1.00.xsd`).

    Lembrete que o código não esconde: este schema usa `xs:any` em `detEvento`, então ele valida a
    **estrutura do envelope**, não os campos do evento. O detalhe é testado contra a MOC.
    """
    validar_xml(
        xml,
        arquivo="envEvento_v1.00.xsd",
        schemas_dir=schemas_dir,
        versao="evento-1.00",
    )


def validar_env_evento_proprio(xml: bytes, *, tipo: str, schemas_dir=None) -> None:
    """Valida o envelope no schema próprio do evento (`LEIAUTE_PROPRIO`), quando ele tem um.

    Diferente do envelope genérico, estes schemas fecham o `detEvento`: campo a mais, fora de ordem ou
    `descEvento` com outra acentuação é recusado aqui, antes de sair.
    """
    if tipo in LEIAUTE_PROPRIO:
        pasta, envelope, _ = LEIAUTE_PROPRIO[tipo]
        validar_xml(xml, arquivo=envelope, schemas_dir=schemas_dir, versao=pasta)
        if tipo in DETALHE_PROPRIO:
            for detalhe in xml_seguro.ler_xml_externo(xml).iterfind(f".//{{{NS}}}detEvento"):
                validar_xml(
                    etree.tostring(detalhe),
                    arquivo=DETALHE_PROPRIO[tipo],
                    schemas_dir=schemas_dir,
                    versao=pasta,
                )


def proc_evento_valido(xml: bytes, *, tipo: str) -> bool:
    """`procEventoNFe` válido no schema oficial, com o `evento` válido também no schema próprio do tipo, se ele tem um.

    O `retEvento` fica com o schema geral. Os próprios divergem da NT nele: `nProt` só de 15 posições, quando pode ter 17
    (NT 2025.002-RTC v1.62, §5.5, R51), e `cOrgaoAutor` proibido ou exigido, quando é opcional (R22). Recusar a prova
    deixaria como não registrado o evento que o autorizador registrou.
    """
    try:
        validar_xml(xml, arquivo="procEventoNFe_v1.00.xsd", versao="evento-1.00")
        if tipo in LEIAUTE_PROPRIO:
            pasta, _, proprio = LEIAUTE_PROPRIO[tipo]
            evento = xml_seguro.ler_xml_externo(xml).find(f"{{{NS}}}evento")
            validar_xml(etree.tostring(evento), arquivo=proprio, versao=pasta)
    except ErroValidacaoNFe:
        return False
    return True


def fala_do_evento(
    inf_evento: etree._Element | None, *, chave: str, tipo: str, sequencia: int, tp_amb: str
) -> bool:
    """O `infEvento` (do pedido ou do `retEvento`) é deste evento: chave, tipo, sequência e ambiente vindos e iguais.

    `chNFe`, `tpEvento` e `nSeqEvento` são opcionais no `retEvento` (`leiauteEvento_v1.00.xsd`): sem um deles, o retorno não
    diz de que nota nem de que evento fala, e não prova nada.
    """
    if inf_evento is None:
        return False

    def campo(tag: str) -> str:
        return (inf_evento.findtext(f"{{{NS}}}{tag}") or "").strip()

    return (
        campo("chNFe") == chave
        and campo("tpEvento") == tipo
        and campo("tpAmb") == tp_amb
        and re.fullmatch(f"0*{sequencia}", campo("nSeqEvento")) is not None
    )


def exigir_retorno_do_evento(
    retorno: etree._Element,
    *,
    chave: str,
    tipo: str,
    sequencia: int,
    tp_amb: str,
    com_protocolo: bool,
) -> None:
    """O `retEnvEvento` de um evento só tem de trazer o `retEvento` dele (`fala_do_evento`), e o registro, o protocolo.

    Sem isso o desfecho é desconhecido (504): quem chama não grava nada, e a repetição do pedido usa a mesma sequência.
    """
    achados = retorno.findall(f".//{{{NS}}}retEvento/{{{NS}}}infEvento")
    protocolo = (achados[0].findtext(f"{{{NS}}}nProt") or "").strip() if achados else ""
    if (
        len(achados) != 1
        or not fala_do_evento(
            achados[0], chave=chave, tipo=tipo, sequencia=sequencia, tp_amb=tp_amb
        )
        or (com_protocolo and not re.fullmatch(PADRAO_PROTOCOLO, protocolo))
    ):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o retorno não corresponde ao evento enviado (chave, tipo, sequência, ambiente ou protocolo ausente ou "
                "divergente) e não o prova; nada foi gravado. Repita o mesmo pedido"
            ),
            pode_ter_sido_processada=True,
        )


@dataclass(frozen=True, slots=True)
class ResultadoEvento:
    """Desfecho de um evento no retorno do lote."""

    chave: str
    tp_evento: str
    cstat: str
    motivo: str | None
    protocolo: str | None
    evento_xml: bytes | None = None
    #: `nSeqEvento` (0-1 no `TRetEvento`) e `tpAmb` (1) do retorno: com a chave e o tipo, casam o retorno com o pedido.
    sequencia: str | None = None
    tp_amb: str | None = None

    @property
    def registrado(self) -> bool:
        return self.cstat == "135"

    @property
    def duplicado(self) -> bool:
        return self.cstat == "573"


@dataclass(frozen=True, slots=True)
class ResultadoLoteEventos:
    id_lote: str | None
    cstat: str
    motivo: str | None
    eventos: tuple[ResultadoEvento, ...] = ()

    @property
    def processado(self) -> bool:
        """128 = lote de evento processado (é só com ele que há desfecho por evento)."""
        return self.cstat == "128"


def _raiz_retorno(dados: bytes | etree._Element) -> etree._Element:
    """Aceita o XML cru **ou** o elemento já desenvelopado, e devolve o `retEnvEvento`.

    O transporte entrega o elemento desenvelopado; os testes e o replay entregam bytes. Aceitar os dois sem
    duplicar a leitura evita o defeito sutil de comparar `tag` de um envelope SOAP com `retEnvEvento`.
    """
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    ns = {"nfe": NS}
    if raiz.tag == f"{{{NS}}}retEnvEvento":
        return raiz
    # Envelope SOAP: o retorno está dentro do Body.
    internos = raiz.xpath(".//nfe:retEnvEvento", namespaces=ns)
    if not internos:
        raise ErroValidacaoNFe("resposta não é retEnvEvento")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoLoteEventos:
    """Lê o `retEnvEvento` (bytes crus ou elemento desenvelopado)."""
    raiz = _raiz_retorno(dados)
    ns = {"nfe": NS}

    def texto(no: etree._Element, caminho: str) -> str | None:
        valores = no.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    resultados: list[ResultadoEvento] = []
    for retorno in raiz.xpath("./nfe:retEvento", namespaces=ns):
        info = retorno.xpath("./nfe:infEvento", namespaces=ns)
        if not info:
            continue
        alvo = info[0]
        resultados.append(
            ResultadoEvento(
                chave=texto(alvo, "./nfe:chNFe") or "",
                tp_evento=texto(alvo, "./nfe:tpEvento") or "",
                cstat=texto(alvo, "./nfe:cStat") or "",
                motivo=texto(alvo, "./nfe:xMotivo"),
                protocolo=texto(alvo, "./nfe:nProt"),
                evento_xml=etree.tostring(retorno, encoding="utf-8"),
                sequencia=texto(alvo, "./nfe:nSeqEvento"),
                tp_amb=texto(alvo, "./nfe:tpAmb"),
            )
        )

    return ResultadoLoteEventos(
        id_lote=texto(raiz, "./nfe:idLote"),
        cstat=texto(raiz, "./nfe:cStat") or "",
        motivo=texto(raiz, "./nfe:xMotivo"),
        eventos=tuple(resultados),
    )


__all__ = [
    "DETALHE_PROPRIO",
    "LEIAUTE_PROPRIO",
    "MAX_CORRECAO",
    "MAX_JUSTIFICATIVA",
    "MAX_SEQUENCIA",
    "MIN_CORRECAO",
    "MIN_JUSTIFICATIVA",
    "TP_ATOR_INTERESSADO",
    "TP_CANCELAMENTO",
    "TP_CANCELAMENTO_COMPROVANTE",
    "TP_CANCELAMENTO_ECONF",
    "TP_CANCELAMENTO_INSUCESSO",
    "TP_CANCELAMENTO_PRORROGACAO_1",
    "TP_CANCELAMENTO_PRORROGACAO_2",
    "TP_CANCELAMENTO_SUBSTITUICAO",
    "TP_CARTA_CORRECAO",
    "TP_COMPROVANTE",
    "TP_ECONF",
    "TP_INSUCESSO",
    "TP_PRORROGACAO_1",
    "TP_PRORROGACAO_2",
    "VERSAO_EVENTO",
    "X_COND_USO",
    "Detalhe",
    "Evento",
    "ResultadoEvento",
    "ResultadoLoteEventos",
    "cancelamento",
    "cancelamento_substituicao",
    "carta_correcao",
    "exigir_retorno_do_evento",
    "fala_do_evento",
    "interpretar_retorno",
    "montar_env_evento",
    "montar_evento",
    "proc_evento_valido",
    "validar_comum",
    "validar_env_evento",
    "validar_env_evento_proprio",
]
