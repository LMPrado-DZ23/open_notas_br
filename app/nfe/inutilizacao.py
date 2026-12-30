"""Inutilização de numeração de NF-e (55) e NFC-e (65) — evita buracos na sequência.

Fonte: MOC 7.0 §4.3.1 (`sources/oficiais/MOC7_Visao_Geral.pdf`) e o schema oficial
`leiauteInutNFe_v4.00.xsd` (pacote 010d). Nada aqui é inferido:

- `xServ` é a literal `INUTILIZAR` (o schema enumera);
- `Id` = `ID` + cUF + ano(2) + CNPJ + modelo + série + nº inicial + nº final — 43 caracteres, padrão
  `ID[0-9]{4}[0-9A-Z]{12}[0-9]{25}` do próprio XSD;
- `xJust` tem 15 a 255 caracteres (`TJust`);
- série `0..999` (`TSerie`), número `1..999999999` (`TNF`);
- `Signature` é **obrigatória** dentro de `inutNFe`: validar antes de assinar é impossível, como nos eventos.

Por que inutilizar em vez de só "pular": número não usado e não inutilizado é número que a SEFAZ
considera pendente. Pular em silêncio é o tipo de economia que aparece na contabilidade depois.

**AC, BA e SP não têm mais o serviço.** O Ajuste SINIEF 07/05, cláusula décima quarta, §6º (NF-e, redação do Ajuste 40/26)
e o Ajuste SINIEF 19/16, cláusula décima sexta, §6º (NFC-e, Ajuste 38/26) dizem que o pedido de inutilização "não se
aplica" a esses Estados, e a NT 2023.002 v1.02 (§2.5 e regra I01a) desliga o serviço: 404 ou rejeição 998. Ali o número
pulado não gera pedido nenhum: a obrigação da cláusula não alcança o emitente, e a NT não criou outro procedimento.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

from lxml import etree

from app.core import xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.erro_seguro import cnpj_recebido
from app.core.fiscal import FUSO_BRASILIA
from app.nfe.assinatura import assinar_nfe
from app.nfe.validacao import ErroValidacaoNFe, validar_xml
from notasbr.cadastros import MENSAGEM_CNPJ_INVALIDO, forma_cnpj

NS: Final = "http://www.portalfiscal.inf.br/nfe"
VERSAO: Final = "4.00"
X_SERV: Final = "INUTILIZAR"

MIN_JUSTIFICATIVA: Final = 15
MAX_JUSTIFICATIVA: Final = 255
MODELOS: Final = {"55", "65"}

#: NT 2023.002 v1.02, §2.5 e cronograma: produção em 11/11/2026, homologação "até" essa data.
INUTILIZACAO_ENCERRADA: Final = {uf: date(2026, 11, 11) for uf in ("AC", "BA", "SP")}
FONTE_INUTILIZACAO_ENCERRADA: Final = "NT 2023.002 v1.02, §2.5 e regra I01a (rejeição 998); Ajuste SINIEF 07/05, cl. 14ª, §6º, e 19/16, cl. 16ª, §6º"

#: 102 = inutilização de número homologada. É o único desfecho que vale como sucesso.
CSTAT_HOMOLOGADA: Final = "102"
#: A faixa pedida está inteira fora de uso no autorizador: homologada agora (102) ou antes, por pedido igual, cujo protocolo a
#: resposta traz (563; MOC 7.0 §5.3.5, regra I07, p. 80-81).
CSTAT_INUTILIZADA: Final = (CSTAT_HOMOLOGADA, "563")
#: Recusa: algum número da faixa pertence a uma faixa anterior (regra I07a, p. 81). Não diz qual, e nada foi inutilizado agora.
CSTAT_FAIXA_CRUZADA: Final = "256"


@dataclass(frozen=True, slots=True)
class Inutilizacao:
    """Pedido de inutilização já validado nos limites do leiaute."""

    cuf: str
    ano: str
    cnpj: str
    modelo: str
    serie: str
    numero_inicial: str
    numero_final: str
    justificativa: str
    #: `tpAmb` (1 produção, 2 homologação), sem padrão: quem pede decide (`app.core.ambiente.tp_amb`).
    tp_amb: str

    @property
    def id(self) -> str:
        """`ID` + cUF + ano + CNPJ + modelo + série + nº inicial + nº final (43 caracteres)."""
        return (
            f"ID{self.cuf}{self.ano}{self.cnpj}{self.modelo}"
            f"{int(self.serie):03d}{int(self.numero_inicial):09d}{int(self.numero_final):09d}"
        )


def tem_inutilizacao(uf: str, *, hoje: date | None = None) -> bool:
    fim = INUTILIZACAO_ENCERRADA.get(uf.upper())
    return fim is None or (hoje or datetime.now(FUSO_BRASILIA).date()) < fim


def exigir_inutilizacao(uf: str) -> None:
    """Recusa antes de tocar o certificado: o pedido iria a um serviço que a SEFAZ da UF desligou."""
    if not tem_inutilizacao(uf):
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=(
                f"a inutilização de NF-e e NFC-e foi eliminada em {uf.upper()} em "
                f"{INUTILIZACAO_ENCERRADA[uf.upper()]:%d/%m/%Y}; nada foi enviado"
            ),
            fonte=FONTE_INUTILIZACAO_ENCERRADA,
            proxima_acao="não peça nada: nessa UF o número pulado não exige pedido de inutilização",
        )


def montar_inutilizacao(
    *,
    cuf: str,
    ano: str | int,
    cnpj: str,
    modelo: str,
    serie: str | int,
    numero_inicial: str | int,
    numero_final: str | int,
    justificativa: str,
    tp_amb: str,
) -> Inutilizacao:
    """Valida os limites da MOC/XSD e devolve o pedido pronto para virar XML."""
    cuf_txt = str(cuf)
    if (
        len(cuf_txt) != 2
        or not (cuf_txt.isascii() and cuf_txt.isdigit())
        or not 11 <= int(cuf_txt) <= 53
    ):
        raise ErroValidacaoNFe(f"cUF inválida: {cuf!r} (esperado código IBGE de 2 dígitos)")

    ano_txt = str(ano)
    if len(ano_txt) not in {2, 4} or not (ano_txt.isascii() and ano_txt.isdigit()):
        raise ErroValidacaoNFe(f"ano inválido: {ano!r} (dois dígitos, ex.: 26)")

    # `leiauteInutNFe_v4.00.xsd`: Id `ID[0-9]{4}[0-9A-Z]{12}[0-9]{25}` e `TCnpj` alfanumérico.
    if not forma_cnpj(cnpj):
        raise ErroValidacaoNFe(f"CNPJ inválido ({MENSAGEM_CNPJ_INVALIDO}) {cnpj_recebido(cnpj)}")

    if modelo not in MODELOS:
        raise ErroValidacaoNFe(f"modelo inválido: {modelo!r} (55 ou 65)")

    serie_txt = str(serie)
    if not (serie_txt.isascii() and serie_txt.isdigit()) or not 0 <= int(serie_txt) <= 999:
        raise ErroValidacaoNFe(f"série fora de 0..999: {serie!r}")

    inicial = int(numero_inicial)
    final = int(numero_final)
    for valor, rotulo in ((inicial, "número inicial"), (final, "número final")):
        if not 1 <= valor <= 999_999_999:
            raise ErroValidacaoNFe(f"{rotulo} fora de 1..999999999: {valor}")
    if inicial > final:
        raise ErroValidacaoNFe(
            f"número inicial ({inicial}) maior que o final ({final}): a faixa ficaria vazia"
        )

    texto = justificativa.strip()
    if not MIN_JUSTIFICATIVA <= len(texto) <= MAX_JUSTIFICATIVA:
        raise ErroValidacaoNFe(
            f"justificativa precisa ter {MIN_JUSTIFICATIVA} a {MAX_JUSTIFICATIVA} caracteres "
            f"(MOC §4.3.1); recebido {len(texto)}"
        )

    if tp_amb not in {"1", "2"}:
        raise ErroValidacaoNFe(f"ambiente inválido: {tp_amb!r}")

    return Inutilizacao(
        cuf=cuf_txt,
        ano=ano_txt[-2:],
        cnpj=cnpj,
        modelo=modelo,
        serie=serie_txt,
        numero_inicial=str(inicial),
        numero_final=str(final),
        justificativa=texto,
        tp_amb=tp_amb,
    )


def montar_inut_nfe(pedido: Inutilizacao) -> bytes:
    """`inutNFe` na ordem do schema: infInut com `Id` e os campos da MOC."""
    raiz = etree.Element(f"{{{NS}}}inutNFe", nsmap={None: NS}, versao=VERSAO)
    info = etree.SubElement(raiz, f"{{{NS}}}infInut", Id=pedido.id)
    etree.SubElement(info, f"{{{NS}}}tpAmb").text = pedido.tp_amb
    etree.SubElement(info, f"{{{NS}}}xServ").text = X_SERV
    etree.SubElement(info, f"{{{NS}}}cUF").text = pedido.cuf
    etree.SubElement(info, f"{{{NS}}}ano").text = pedido.ano
    etree.SubElement(info, f"{{{NS}}}CNPJ").text = pedido.cnpj
    etree.SubElement(info, f"{{{NS}}}mod").text = pedido.modelo
    etree.SubElement(info, f"{{{NS}}}serie").text = pedido.serie
    etree.SubElement(info, f"{{{NS}}}nNFIni").text = pedido.numero_inicial
    etree.SubElement(info, f"{{{NS}}}nNFFin").text = pedido.numero_final
    etree.SubElement(info, f"{{{NS}}}xJust").text = pedido.justificativa
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def assinar_inutilizacao(xml: bytes, certificado) -> bytes:
    """Assina o `inutNFe`: a `Signature` é filha da raiz e o schema a exige."""
    return assinar_nfe(xml, certificado)


def validar_inut_nfe(xml: bytes, *, schemas_dir=None) -> None:
    """Valida no schema oficial `leiauteInutNFe_v4.00.xsd` (que já declara o elemento `inutNFe`)."""
    validar_xml(xml, arquivo="inutNFe_v4.00.xsd", schemas_dir=schemas_dir, versao=VERSAO)


@dataclass(frozen=True, slots=True)
class ResultadoInutilizacao:
    cstat: str
    motivo: str | None
    protocolo: str | None
    homologada: bool = False
    #: O `retInutNFe` recebido, serializado: é o documento que prova o desfecho.
    xml_retorno: bytes | None = None


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoInutilizacao:
    """Lê o `retInutNFe` (bytes crus ou elemento já desenvelopado)."""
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
    if raiz.tag != f"{{{NS}}}retInutNFe":
        internos = raiz.xpath(".//nfe:retInutNFe", namespaces=ns)
        if not internos:
            raise ErroValidacaoNFe("resposta não é retInutNFe")
        raiz = internos[0]

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = texto("./nfe:infInut/nfe:cStat") or ""
    return ResultadoInutilizacao(
        cstat=cstat,
        motivo=texto("./nfe:infInut/nfe:xMotivo"),
        protocolo=texto("./nfe:infInut/nfe:nProt"),
        homologada=cstat == CSTAT_HOMOLOGADA,
        xml_retorno=etree.tostring(raiz, encoding="utf-8"),
    )


__all__ = [
    "CSTAT_FAIXA_CRUZADA",
    "CSTAT_HOMOLOGADA",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "MODELOS",
    "X_SERV",
    "Inutilizacao",
    "ResultadoInutilizacao",
    "assinar_inutilizacao",
    "interpretar_retorno",
    "montar_inut_nfe",
    "montar_inutilizacao",
    "validar_inut_nfe",
]
