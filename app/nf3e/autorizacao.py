"""Retorno da NF3e: lê o `retNF3e`, monta o `nf3eProc` e extrai a prova de autorização.

Leiaute do retorno: MOC NF3e 1.00a, Visão Geral §4.3 (BR01 a BR08, PR01 a PR16) e `retNF3e_v1.00.xsd`. A
recepção é síncrona e sem lote: quando há `protNF3e`, o `cStat` de `infProt` é o da nota.

`cStat` 100 ou 150 (§6 da NT 2026.004: "autorizado o uso, autorização fora de prazo") **com** `nProt` é
autorização. Sem protocolo não há documento autorizado, mesmo com 100. O `nf3eProc` (`procNF3e_v1.00.xsd`) é o
par NF3e assinada + `protNF3e` **desta** NF3e: `chNF3e` e `tpAmb` do protocolo iguais aos da nota (o XSD não
liga os dois), e o par validado no XSD antes de existir para quem chamou.

**Prova** (ONB-031, `prova_completa`): `cStat` de autorização, `nProt` de **16** posições (`TProt` do pacote,
`[0-9]{16}`; Visão Geral §7.6: tipo de autorizador, UF, ano, site e sequencial de 10), chave de 44 posições com
modelo 66 e DV válido, `tpAmb` do ambiente pedido e `dhRecbto`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.nf3e import MODELO, NS, SCHEMA_PROC, VERSAO, ErroNF3e, ler_xml, validar_no_schema
from app.nf3e.gerador import dv_chave

CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Duplicidade (MOC NF3e 1.00a, Anexo I: 204, G46; 539, G45): a nota pode existir no autorizador. Não é rejeição nem
#: autorização (ONB-030); a consulta da chave decide.
CSTAT_INCERTA = frozenset({"204", "539"})
_PROTOCOLO = re.compile(r"[0-9]{16}")
_CHAVE = re.compile(r"[0-9]{6}[A-Z0-9]{12}[0-9]{26}")
#: Campos da prova, na ordem da ONB-032.
CAMPOS_PROVA = ("cStat", "xMotivo", "nProt", "chave", "tpAmb", "dhRecbto", "digVal")


@dataclass(frozen=True, slots=True)
class ResultadoNF3e:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None = None
    #: Síncrona e sem lote: não existe "lote em processamento" a acompanhar.
    em_processamento: bool = False

    @property
    def autorizada(self) -> bool:
        """O autorizador **disse** que autorizou. Provar exige `proc()`: sem protocolo ele devolve `None`."""
        return self.cstat in CSTAT_AUTORIZADA

    def proc(self, nf3e_assinada: bytes) -> bytes | None:
        """`nf3eProc` = NF3e assinada + `protNF3e`, conferido e validado (`montar_proc`). Sem autorização com
        `nProt`, não há documento."""
        if not self.autorizada or self.protocolo_xml is None or self.protocolo is None:
            return None
        return montar_proc(nf3e_assinada, self.protocolo_xml)


def _texto(pai: etree._Element, caminho: str) -> str | None:
    valor = pai.findtext(caminho, namespaces={"n": NS})
    return (valor or "").strip() or None


def interpretar_retorno(elemento: etree._Element) -> ResultadoNF3e:
    """Lê o `retNF3e` desenvelopado e classifica o desfecho, preservando o `protNF3e` recebido."""
    if elemento.tag != f"{{{NS}}}retNF3e":
        raise ErroNF3e(f"resposta não é retNF3e: {etree.QName(elemento).localname}")
    cstat = _texto(elemento, "n:cStat") or ""
    motivo = _texto(elemento, "n:xMotivo")
    protocolo = elemento.find(f"{{{NS}}}protNF3e")
    if protocolo is None:
        return ResultadoNF3e(cstat=cstat, motivo=motivo, chave=None, protocolo=None)
    return ResultadoNF3e(
        cstat=_texto(protocolo, "n:infProt/n:cStat") or cstat,
        motivo=_texto(protocolo, "n:infProt/n:xMotivo") or motivo,
        chave=_texto(protocolo, "n:infProt/n:chNF3e"),
        protocolo=_texto(protocolo, "n:infProt/n:nProt"),
        protocolo_xml=etree.tostring(protocolo),
    )


def montar_proc(nf3e_assinada: bytes, protocolo: bytes) -> bytes:
    """Junta `NF3e` assinada e `protNF3e` em `nf3eProc`, na ordem do `procNF3e_v1.00.xsd`, e valida no XSD.

    Protocolo de outra chave ou de outro ambiente não é prova desta nota: `ErroNF3e`, nada é montado.
    """
    documento = ler_xml(nf3e_assinada)
    if documento.tag != f"{{{NS}}}NF3e":
        raise ErroNF3e("documento para o nf3eProc não é NF3e")
    protocolo_xml = ler_xml(protocolo)
    enviada = (
        str(documento.xpath("string(n:infNF3e/@Id)", namespaces={"n": NS})).removeprefix("NF3e"),
        _texto(documento, "n:infNF3e/n:ide/n:tpAmb"),
    )
    recebida = (
        _texto(protocolo_xml, "n:infProt/n:chNF3e"),
        _texto(protocolo_xml, "n:infProt/n:tpAmb"),
    )
    if recebida != enviada:
        raise ErroNF3e(
            f"protocolo de outra NF3e (chave {recebida[0]}, tpAmb {recebida[1]}); "
            f"a nota é a {enviada[0]}, tpAmb {enviada[1]}"
        )
    raiz = etree.Element(f"{{{NS}}}nf3eProc", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    raiz.append(documento)
    raiz.append(protocolo_xml)
    validar_no_schema(raiz, SCHEMA_PROC, rotulo="nf3eProc")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """Campos da prova do `nf3eProc` gravado; ausente = `None`, nunca string vazia (ONB-032)."""
    vazia: dict[str, str | None] = dict.fromkeys(CAMPOS_PROVA)
    if not xml_autorizado:
        return vazia
    inf = ler_xml(xml_autorizado.encode("utf-8")).find(f"{{{NS}}}protNF3e/{{{NS}}}infProt")
    if inf is None:
        return vazia
    return {
        "cStat": _texto(inf, "n:cStat"),
        "xMotivo": _texto(inf, "n:xMotivo"),
        "nProt": _texto(inf, "n:nProt"),
        "chave": _texto(inf, "n:chNF3e"),
        "tpAmb": _texto(inf, "n:tpAmb"),
        "dhRecbto": _texto(inf, "n:dhRecbto"),
        "digVal": _texto(inf, "n:digVal"),
    }


def chave_valida(chave: str | None) -> bool:
    """44 posições no padrão `TChDFe`, modelo 66 nas posições 21-22 e DV que confere."""
    if not chave or not _CHAVE.fullmatch(chave):
        return False
    return chave[20:22] == str(MODELO) and dv_chave(chave[:43]) == chave[43]


def prova_completa(prova: dict[str, str | None], *, tp_amb: str) -> bool:
    """ONB-031 para a NF3e; sem prova completa o estado é `situacao_incerta`, nunca `autorizado`."""
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(_PROTOCOLO.fullmatch(prova["nProt"] or ""))
        and chave_valida(prova["chave"])
        and prova["tpAmb"] == tp_amb
        and prova["dhRecbto"] is not None
    )


__all__ = [
    "CAMPOS_PROVA",
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "ResultadoNF3e",
    "chave_valida",
    "extrair_prova",
    "interpretar_retorno",
    "montar_proc",
    "prova_completa",
]
