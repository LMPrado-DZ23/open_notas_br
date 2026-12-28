"""Estado com prova (ONB-030 a ONB-033): `autorizado` só existe com prova completa.

Prova de autorização de NF-e/NFC-e (ONB-031; MOC 7.0, itens 2.2.6.2, 4.3.5 e 5.2): `cStat` 100, 120 ou 150
(`app.nfe.veredito`),
protocolo `nProt` de 15 dígitos, chave de 44 posições com DV módulo 11 válido e o modelo certo nas
posições 21-22, `tpAmb` igual ao ambiente pedido e `dhRecbto`. Faltou qualquer peça: `situacao_incerta`,
nunca `autorizado`.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from lxml import etree

from app.nfe import veredito
from app.nfse.constants import GRUPO_DO_EMITENTE
from app.nfse.leiaute import perfil, versao_do_xml
from notasbr import chave as notasbr_chave
from notasbr.chave import forma_chave, modelo_da_chave

NS = "http://www.portalfiscal.inf.br/nfe"
#: Uso autorizado nos DF-e fora da NF-e e da NFC-e, que têm a tabela delas em `app.nfe.veredito`.
CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Uso denegado (NF-e/NFC-e): MOC 7.0, tabela de códigos de retorno.
CSTAT_DENEGADA = frozenset({"110", "301", "302", "303"})
#: O transporte não tem denegação: a do CT-e acabou pela NT CT-e 2023.001 v1.03, §1 (p. 5), e o MDF-e nunca a teve. No MDF-e,
#: 301 a 303 são rejeição (NT MDF-e 2025.001 v1.03, p. 4), como a 303 no CT-e (NT CT-e 2025.001 v1.14b, p. 14).
MODELOS_SEM_DENEGACAO = frozenset({"57", "58", "67"})
#: Duplicidade: a nota pode existir na autoridade. Não é rejeição nem autorização (ONB-030).
CSTAT_INCERTA = frozenset({"204", "539"})
CSTAT_PROCESSANDO = frozenset({"103", "105"})

#: XML guardado é lido sem entidades, sem rede e sem DTD (mesma política da ADR 0013).
PARSER_SEGURO = etree.XMLParser(
    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
)

#: `infNFSe/cStat` da NFS-e nacional. O XSD enumera as situações possíveis, e todas são de nota gerada: 100 "NFS-e
#: Gerada", 102 "NFS-e de Decisão Judicial", 103 "NFS-e Avulsa" e 107 "NFS-e MEI" (`TStat`, `tiposSimples_v1.01.xsd` e
#: `tiposSimples_v1.02.xsd`, em `src/notasbr/schemas/nfse-1.0x/`).
CSTAT_NFSE_GERADA = frozenset({"100", "102", "103", "107"})

CAMPOS_PROVA = ("cStat", "xMotivo", "nProt", "chave", "tpAmb", "dhRecbto", "digVal")


def chave_valida(chave: str | None, modelo: str) -> bool:
    """Forma da chave (CNPJ alfanumérico aceito), DV módulo 11 conferido e o modelo nas posições 21-22."""
    return (
        forma_chave(chave)
        and notasbr_chave.chave_valida(chave)
        and modelo_da_chave(chave) == modelo
    )


def prova_vazia() -> dict[str, str | None]:
    return dict.fromkeys(CAMPOS_PROVA)


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """Lê o `infProt` do `nfeProc`. Campo ausente vira `None`, nunca string vazia (ONB-032)."""
    prova = prova_vazia()
    if not xml_autorizado:
        return prova
    raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    inf = raiz.find(f".//{{{NS}}}infProt")
    if inf is None:
        return prova
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", "chNFe"),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        texto = (inf.findtext(f"{{{NS}}}{tag}") or "").strip()
        prova[campo] = texto or None
    return prova


def extrair_prova_de_transporte(xml_autorizado: str | None) -> dict[str, str | None]:
    """O mesmo `infProt` no `cteProc`, `cteOSProc`, `cteSimpProc` e `mdfeProc` (chave em `chCTe` ou `chMDFe`)."""
    prova = prova_vazia()
    if not xml_autorizado:
        return prova
    inf = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO).find(".//{*}infProt")
    if inf is None:
        return prova
    for campo in CAMPOS_PROVA:
        tags = ("chCTe", "chMDFe") if campo == "chave" else (campo,)
        textos = ((inf.findtext(f"{{*}}{tag}") or "").strip() for tag in tags)
        prova[campo] = next((texto for texto in textos if texto), None)
    return prova


def extrair_prova_nfse(xml_autorizado: str | None) -> dict[str, str | None]:
    """A prova da NFS-e nacional (ONB-031), lida do `infNFSe`: chave, número, `dhProc`, `cStat` e o `tpAmb` da DPS."""
    prova: dict[str, str | None] = {**prova_vazia(), "nNFSe": None, "dhProc": None}
    if not xml_autorizado:
        return prova
    try:
        raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    except etree.XMLSyntaxError:
        # Nota gravada que não se lê não prova nada: fica `situacao_incerta`, reconsultável.
        return prova
    inf = next(raiz.iter("{*}infNFSe"), None)
    if inf is None:
        return prova

    def texto(caminho: str) -> str | None:
        return (inf.findtext(caminho) or "").strip() or None

    identificador = inf.get("Id") or ""
    prova["chave"] = identificador[3:] if identificador.startswith("NFS") else None
    prova["cStat"] = texto("{*}cStat")
    prova["nNFSe"] = texto("{*}nNFSe")
    prova["dhProc"] = texto("{*}dhProc")
    prova["tpAmb"] = texto("{*}DPS/{*}infDPS/{*}tpAmb")
    return prova


#: `TSDec*V2` do leiaute da NFS-e: até 15 inteiros e 2 casas.
_DECIMAL_NFSE = re.compile(r"[0-9]{1,15}(\.[0-9]{2})?")


def apurado_pela_autoridade_nfse(xml_autorizado: str | None) -> dict[str, Any] | None:
    """O que a SEFIN calculou e devolveu (ONB-014 e ONB-123): `infNFSe/valores` e `infNFSe/IBSCBS`, fora da DPS.

    Cada campo tem o nome da tag e o sufixo da unidade: `v*` em `_cents`, `p*` em `_ppm`, e o resto (código, nome) como
    veio. Valor fora do tipo do leiaute não é interpretado: o campo some, e o estado da nota não muda.
    """
    if not xml_autorizado:
        return None
    try:
        raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    except etree.XMLSyntaxError:
        # XML gravado ilegível: não se declara o que não se leu, como o `leiaute` da mesma resposta.
        return None
    inf = next(raiz.iter("{*}infNFSe"), None)
    if inf is None:
        return None
    apurado: dict[str, Any] = {}
    municipio = (inf.findtext("{*}cLocIncid") or "").strip()
    if municipio:
        apurado["cLocIncid"] = municipio
    valores, ibscbs = inf.find("{*}valores"), inf.find("{*}IBSCBS")
    if valores is not None:
        apurado |= _com_unidades(valores)
    if ibscbs is not None:
        apurado["IBSCBS"] = _com_unidades(ibscbs)
    return apurado or None


def totais_do_ibs_cbs_nfse(apurado: dict[str, Any]) -> dict[str, int | None]:
    """`vIBSUF`, `vIBSMun`, `vIBSTot`, `vCBS` e `vTotNF` de `IBSCBS/totCIBS`; o que a nota não traz é `None`, nunca zero."""
    totais = _grupo(_grupo(apurado, "IBSCBS"), "totCIBS")
    ibs = _grupo(totais, "gIBS")
    return {
        "vIBSUF_cents": _grupo(ibs, "gIBSUFTot").get("vIBSUF_cents"),
        "vIBSMun_cents": _grupo(ibs, "gIBSMunTot").get("vIBSMun_cents"),
        "vIBSTot_cents": ibs.get("vIBSTot_cents"),
        "vCBS_cents": _grupo(totais, "gCBS").get("vCBS_cents"),
        "vTotNF_cents": totais.get("vTotNF_cents"),
    }


def _grupo(campos: dict[str, Any], nome: str) -> dict[str, Any]:
    """O grupo filho; vazio quando falta ou quando veio sem filhos (que se lê como texto)."""
    grupo = campos.get(nome)
    return grupo if isinstance(grupo, dict) else {}


def _com_unidades(grupo: etree._Element) -> dict[str, Any]:
    campos: dict[str, Any] = {}
    for filho in grupo.iterchildren(tag=etree.Element):
        nome = etree.QName(filho).localname
        texto = (filho.text or "").strip()
        if len(filho):
            campos[nome] = _com_unidades(filho)
        elif not re.match(r"[vp][A-Z]", nome):
            campos[nome] = texto
        elif _DECIMAL_NFSE.fullmatch(texto):
            casas, sufixo = (2, "_cents") if nome[0] == "v" else (4, "_ppm")
            campos[nome + sufixo] = int(Decimal(texto).scaleb(casas))
    return campos


def prestador_da_dps(dps: str | None) -> str:
    """CNPJ ou CPF de quem emitiu a DPS que o motor assinou e enviou; vazio, que não confere com chave nenhuma, sem ela.

    É o prestador ou, na importação de serviço (`tpEmit` 2 e 3), o tomador ou o intermediário: a chave leva a inscrição do
    emitente (Anexo I v1.02, linha 7).
    """
    if not dps:
        return ""
    try:
        raiz = etree.fromstring(dps.encode("utf-8"), PARSER_SEGURO)
    except etree.XMLSyntaxError:
        # DPS gravada ilegível: sem prestador lido, não há prova (como o XML ilegível da nota).
        return ""
    tp_emit = next(raiz.iter("{*}tpEmit"), None)
    grupo = GRUPO_DO_EMITENTE.get("" if tp_emit is None else tp_emit.text or "", "prest")
    emitente = next(raiz.iter(f"{{*}}{grupo}"), None)
    if emitente is None:
        return ""
    return (emitente.findtext("{*}CNPJ") or emitente.findtext("{*}CPF") or "").strip()


def nota_da_dps(nota: str | None, dps: str | None) -> bool:
    """A NFS-e traz dentro a DPS enviada? Compara o `Id`: município, inscrição de quem emite, série e número.

    Só depois de `prova_nfse_completa`, que já leu os dois XML.
    """
    if not nota or not dps:
        return False
    ids = []
    for xml in (nota, dps):
        inf = next(etree.fromstring(xml.encode("utf-8"), PARSER_SEGURO).iter("{*}infDPS"), None)
        ids.append(None if inf is None else inf.get("Id"))
    return ids[0] is not None and ids[0] == ids[1]


def prova_nfse_completa(
    prova: dict[str, str | None],
    *,
    xml: str | None,
    tp_amb: str,
    prestador: str,
    simulacao: bool = False,
) -> bool:
    """Chave no padrão `TSChaveNFSe` da versão do XML, com a inscrição do prestador da DPS enviada nas posições 10 a 23
    (CPF com zeros à esquerda); situação de nota gerada, número, `dhProc` e o ambiente pedido (ONB-031).

    Sem o prestador não há prova. Só a `simulacao`, declarada por quem chama, dispensa a inscrição: a chave é do dublê e não
    diz de quem é a nota."""
    try:
        chave_valida_no_leiaute = perfil(versao_do_xml(xml)).chave_valida(prova["chave"] or "")
    except ValueError:
        # Versão de leiaute que o motor não conhece: não há padrão com que conferir a chave.
        return False
    return (
        chave_valida_no_leiaute
        and (simulacao or (bool(prestador) and (prova["chave"] or "")[9:23] == prestador.zfill(14)))
        and prova["cStat"] in CSTAT_NFSE_GERADA
        and (prova["nNFSe"] or "").isascii()
        and (prova["nNFSe"] or "").isdigit()
        and instante(prova["dhProc"]) is not None
        and prova["tpAmb"] == tp_amb
    )


def extrair_prova_nfse_municipal(xml_autorizado: str | None) -> dict[str, str | None]:
    """A prova da NFS-e ABRASF (ONB-031), do `InfNfse` que o município devolveu: número, código de verificação e data."""
    prova: dict[str, str | None] = dict.fromkeys(("numero", "codigo_verificacao", "data_emissao"))
    if not xml_autorizado:
        return prova
    try:
        raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    except etree.XMLSyntaxError:
        # XML gravado ilegível: sem prova, e o estado fica `situacao_incerta`, como na nacional.
        return prova
    inf = next(raiz.iter("{*}InfNfse"), None)
    if inf is not None:
        for campo, tag in (
            ("numero", "Numero"),
            ("codigo_verificacao", "CodigoVerificacao"),
            ("data_emissao", "DataEmissao"),
        ):
            prova[campo] = (inf.findtext(f"{{*}}{tag}") or "").strip() or None
    return prova


def prova_nfse_municipal_completa(prova: dict[str, str | None]) -> bool:
    """Os três campos. O leiaute já foi conferido no XSD, e a identidade da nota (RPS e prestador), pelo driver."""
    return all(prova.values())


#: `TProt` por modelo: na NF-e e na NFC-e, 15 posições ou 17 (`tiposBasico_v4.00.xsd`); nos demais, 15.
_PROTOCOLO_DA_NFE = r"[0-9]{15}|[0-9]{17}"


def cstat_que_autoriza(modelo: str) -> frozenset[str]:
    """Os `cStat` de uso autorizado do modelo: o 120 (com alerta) só existe na NF-e e na NFC-e."""
    return veredito.CSTAT_AUTORIZADA if modelo in veredito.MODELOS else CSTAT_AUTORIZADA


def prova_completa(prova: dict[str, str | None], *, modelo: str, tp_amb: str) -> bool:
    return (
        prova["cStat"] in cstat_que_autoriza(modelo)
        and bool(
            re.fullmatch(
                _PROTOCOLO_DA_NFE if modelo in {"55", "65"} else r"[0-9]{15}", prova["nProt"] or ""
            )
        )
        and chave_valida(prova["chave"], modelo)
        and prova["tpAmb"] == tp_amb
        and instante(prova["dhRecbto"]) is not None
    )


def instante(texto: str | None) -> datetime | None:
    """`dhRecbto`/`dhRegEvento` (ISO 8601 com fuso) em `datetime`; inválido ou sem fuso = `None`."""
    if not texto:
        return None
    try:
        valor = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return valor if valor.tzinfo is not None else None


def denegada(modelo: str, cstat: str | None) -> bool:
    return modelo not in MODELOS_SEM_DENEGACAO and cstat in CSTAT_DENEGADA


def estado_do_desfecho(*, cstat: str, autorizada: bool, prova_ok: bool) -> str:
    """Traduz o desfecho da autorização da NF-e e da NFC-e para o vocabulário da ONB-030."""
    if autorizada:
        return "autorizado" if prova_ok else "situacao_incerta"
    if cstat in CSTAT_PROCESSANDO:
        return "processando"
    if cstat in CSTAT_DENEGADA:
        return "denegado"
    if cstat in CSTAT_INCERTA | veredito.CSTAT_SEM_PROVA:
        return "situacao_incerta"
    return "rejeitado"


__all__ = [
    "CAMPOS_PROVA",
    "apurado_pela_autoridade_nfse",
    "chave_valida",
    "cstat_que_autoriza",
    "denegada",
    "estado_do_desfecho",
    "extrair_prova",
    "extrair_prova_de_transporte",
    "extrair_prova_nfse",
    "extrair_prova_nfse_municipal",
    "instante",
    "nota_da_dps",
    "prestador_da_dps",
    "prova_completa",
    "prova_nfse_completa",
    "prova_nfse_municipal_completa",
    "prova_vazia",
    "totais_do_ibs_cbs_nfse",
]
