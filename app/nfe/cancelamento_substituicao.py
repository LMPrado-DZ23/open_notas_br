"""Cancelamento por substituição da NFC-e (evento 110112): quando cabe, conferido antes de enviar.

Fonte: NT 2018.004 v1.00 (`sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2018.004-v.1.00.pdf`) e o
pacote oficial "Evento NFC-e cancelamento por substituição" (`Evento_CancSubst_v1.01`, instalado em
`src/notasbr/schemas/nfe-cancsubst-1.00/`). O MOC 7.0 lista o evento na Tabela 3-1 (eventos do emitente).

O caso (NT §2, Ajuste SINIEF 07/18, cláusula décima quinta-A do Ajuste 19/16): a NFC-e 1 sai em emissão normal e
fica sem retorno; para não parar a venda, a NFC-e 2 é emitida **em contingência** para a mesma operação. Depois se
descobre que a 1 também foi autorizada. A 1 é cancelada referenciando a 2, em até 168 horas da autorização.

O que o motor confere aqui, com a regra da NT e o código que a SEFAZ devolveria (o código vai em `regra`, nunca no
campo `cstat`: quem recusou foi o motor, não a autoridade):

| Regra NT 2018.004 §2.7 | Conferência |
|---|---|
| 580 / 2P12-22 | a nota a cancelar tem prova de autorização (100 ou 150) e não está cancelada |
| P23 (`nProt`) | protocolo da cancelada com 15 posições: o leiaute do 110112 não aceita as 17 |
| 920 / P15-10 | `tpEmis` da chave cancelada = 1 (normal) e da substituta = 9 (contingência off-line) |
| 501 / 2P12-18 | autorização da cancelada há no máximo 168 horas (a UF pode reduzir: o autorizador decide) |
| 912 / 5P31-10 | a substituta existe — para este tenant — e tem prova de autorização |
| 913 / 5P31-14 | a substituta não está cancelada |
| 910 / P31-14 | dígito verificador da chave substituta, antes de ir ao banco |
| 911 / P31-38 a P31-52 | chaves diferentes, mesma UF, mesmo CNPJ e mesmo modelo (65) |
| 914 / 5P31-20 | emissão da substituta no máximo 2 horas depois da emissão da cancelada |
| 915, 916 / 5P31-24, 5P31-28 | mesmo `vNF` e mesmo `vICMS` |
| 917 / 5P31-32 | destinatário identificado na cancelada: mesma identificação (CNPJ/CPF/idEstrangeiro e IE) |
| 918, 919 / 5P31-36, 5P31-40 | mesma quantidade de itens e, item a item, `cProd`, `cEAN`, `xProd`, `NCM`, `CFOP`, `uCom`, `qCom`, `vUnCom`, `vProd` e `indTot` |

`tpAutor` 1, `cOrgaoAutor` = UF da chave e `nSeqEvento` 1 saem do próprio leiaute (`app.nfe.evento`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import prova as provas
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe.base import digito_verificador
from app.nfe.evento import SEM_110112_COM_17
from app.nfe.reconciliacao import cstat_da_prova, foi_cancelada
from app.nfe.validacao import _parse_xml

NS: Final = "http://www.portalfiscal.inf.br/nfe"
#: NT 2018.004 §2 (Ajuste SINIEF 07/18) e regra 2P12-18 (rejeição 501).
PRAZO: Final = timedelta(hours=168)
FONTE_PRAZO: Final = "NT 2018.004 §2 e regra 2P12-18 (168 horas da autorização; a UF pode reduzir)"
#: Regra 5P31-20 (rejeição 914).
JANELA_EMISSAO: Final = timedelta(hours=2)
#: Regra 5P31-40 (rejeição 919): campos do item comparados.
CAMPOS_ITEM: Final = (
    "cProd",
    "cEAN",
    "xProd",
    "NCM",
    "CFOP",
    "uCom",
    "qCom",
    "vUnCom",
    "vProd",
    "indTot",
)
#: Prova de autorização de uso: 100, ou 150 (autorizada fora de prazo, que continua sendo autorização).
CSTAT_AUTORIZADA: Final = frozenset({"100", "150"})
TPEMIS_NORMAL: Final = "1"
TPEMIS_OFFLINE: Final = "9"
MODELO_NFCE: Final = "65"


class SubstituicaoRecusada(ValueError):
    """O pedido não atende a NT 2018.004: nada é assinado nem enviado."""

    def __init__(self, regra: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.regra = regra
        self.mensagem = mensagem


@dataclass(frozen=True, slots=True)
class Par:
    """A nota a cancelar e a substituta, as duas do mesmo tenant."""

    cancelada: FiscalDocument
    substituta: FiscalDocument


def _tp_emis(chave: str) -> str:
    return chave[34]


def _raiz(documento: FiscalDocument) -> etree._Element:
    return _parse_xml((documento.xml_assinado or "").encode("utf-8"), contexto="NFC-e gravada")


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    valor = raiz.findtext(caminho.replace("n:", f"{{{NS}}}"))
    return valor.strip() if valor is not None else None


def _decimal(valor: str | None) -> Decimal | None:
    try:
        return Decimal(valor or "")
    except InvalidOperation:
        return None


def _destinatario(raiz: etree._Element) -> tuple[str | None, ...]:
    return tuple(
        _texto(raiz, f".//n:dest/n:{campo}") for campo in ("CNPJ", "CPF", "idEstrangeiro", "IE")
    )


def _itens(raiz: etree._Element) -> list[tuple[str | None, ...]]:
    return [
        tuple(_texto(det, f"./n:prod/n:{campo}") for campo in CAMPOS_ITEM)
        for det in raiz.iter(f"{{{NS}}}det")
    ]


def _autorizada(documento: FiscalDocument) -> bool:
    return bool(documento.protocolo) and cstat_da_prova(documento) in CSTAT_AUTORIZADA


def _recusar(regra: str, mensagem: str) -> SubstituicaoRecusada:
    return SubstituicaoRecusada(f"NT 2018.004 {regra}", mensagem)


def conferir(par: Par, *, agora: datetime) -> None:
    """Confere a NT 2018.004 sobre as notas gravadas; recusa com a regra da NT, sem enviar nada."""
    cancelada, substituta = par.cancelada, par.substituta
    chave = cancelada.chave or ""
    referencia = substituta.chave or ""
    if foi_cancelada(cancelada) or not _autorizada(cancelada):
        raise _recusar(
            "2P12-22 (580)", "a NFC-e a cancelar não está autorizada ou já foi cancelada"
        )
    if len(cancelada.protocolo or "") == 17:
        raise _recusar("P23 (nProt)", SEM_110112_COM_17)
    if _tp_emis(chave) != TPEMIS_NORMAL:
        raise _recusar(
            "P15-10 (920)",
            "a NFC-e a cancelar precisa ter sido emitida em emissão normal (tpEmis 1)",
        )
    autorizada_em = provas.instante(provas.extrair_prova(cancelada.xml_autorizado)["dhRecbto"])
    if autorizada_em is None:
        raise _recusar(
            "2P12-18 (501)",
            "a prova de autorização da NFC-e a cancelar não traz a data e hora (dhRecbto): sem ela não há "
            "como conferir o prazo",
        )
    if agora - autorizada_em > PRAZO:
        raise _recusar(
            "2P12-18 (501)", "prazo de cancelamento superior a 168 horas da autorização da NFC-e"
        )
    if referencia == chave:
        raise _recusar("P31-38 (911)", "a NFC-e substituta não pode ser a própria NFC-e cancelada")
    for inicio, fim, campo in ((0, 2, "código da UF"), (6, 20, "CNPJ"), (20, 22, "modelo")):
        if referencia[inicio:fim] != chave[inicio:fim]:
            raise _recusar(
                "P31-42 a P31-52 (911)",
                f"a NFC-e substituta tem {campo} diferente da NFC-e a cancelar",
            )
    if _tp_emis(referencia) != TPEMIS_OFFLINE:
        raise _recusar(
            "P15-10 (920)",
            "a NFC-e substituta precisa ter sido emitida em contingência off-line (tpEmis 9)",
        )
    if foi_cancelada(substituta):
        raise _recusar("5P31-14 (913)", "a NFC-e substituta está cancelada")
    if not _autorizada(substituta):
        raise _recusar(
            "5P31-10 (912)",
            "a NFC-e substituta ainda não tem autorização gravada: transmita-a antes "
            f"(POST /v1/contingencia/{referencia}/transmitir)",
        )

    raiz_c, raiz_s = _raiz(cancelada), _raiz(substituta)
    emissao_c = provas.instante(_texto(raiz_c, ".//n:ide/n:dhEmi"))
    emissao_s = provas.instante(_texto(raiz_s, ".//n:ide/n:dhEmi"))
    # A regra é só de limite superior: "Data de emissão da NF-e substituta (chNFeRef) maior que 2 horas da data de
    # emissão da NF-e a ser cancelada (chNFe)" (5P31-20). Substituta emitida antes da cancelada não é recusada aqui.
    if emissao_c is None or emissao_s is None or emissao_s - emissao_c > JANELA_EMISSAO:
        raise _recusar(
            "5P31-20 (914)",
            "a emissão da NFC-e substituta passa de 2 horas da emissão da NFC-e a cancelar",
        )
    for campo, regra, rotulo in (
        ("vNF", "5P31-24 (915)", "valor total"),
        ("vICMS", "5P31-28 (916)", "valor total do ICMS"),
    ):
        caminho = f".//n:total/n:ICMSTot/n:{campo}"
        if _decimal(_texto(raiz_c, caminho)) != _decimal(_texto(raiz_s, caminho)):
            raise _recusar(regra, f"o {rotulo} da NFC-e substituta difere da NFC-e a cancelar")
    destinatario = _destinatario(raiz_c)
    if any(destinatario[:3]) and destinatario != _destinatario(raiz_s):
        raise _recusar(
            "5P31-32 (917)",
            "a identificação do destinatário da NFC-e substituta difere da NFC-e a cancelar",
        )
    itens_c, itens_s = _itens(raiz_c), _itens(raiz_s)
    if len(itens_c) != len(itens_s):
        raise _recusar(
            "5P31-36 (918)",
            "a quantidade de itens da NFC-e substituta difere da NFC-e a cancelar",
        )
    for numero, (item_c, item_s) in enumerate(zip(itens_c, itens_s, strict=True), start=1):
        for campo, valor_c, valor_s in zip(CAMPOS_ITEM, item_c, item_s, strict=True):
            if valor_c != valor_s:
                raise _recusar(
                    "5P31-40 (919)",
                    f"o item {numero} da NFC-e substituta difere no campo {campo}",
                )


def erro_de_cliente(recusa: SubstituicaoRecusada) -> ErroDeCliente:
    """Recusa local no catálogo: prazo (409), estado da nota (409) ou regra da NT (422), com a regra citada."""
    if "(501)" in recusa.regra:
        codigo = CodigoErro.EVENTO_FORA_DO_PRAZO
    elif "(580)" in recusa.regra:
        codigo = CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO
    else:
        codigo = CodigoErro.REGRA_LEIAUTE
    return ErroDeCliente(
        codigo,
        detalhe=recusa.mensagem,
        detalhes=[{"regra": recusa.regra, "recebido": recusa.mensagem}],
    )


async def localizar(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, chave_substituta: str
) -> Par:
    """As duas NFC-e do tenant. A substituta de outro tenant é tratada como inexistente (não confirma a chave).

    O dígito verificador da substituta é conferido antes de qualquer consulta (regra P31-14, rejeição 910).
    """
    if digito_verificador(chave_substituta[:43]) != chave_substituta[43:]:
        raise _recusar(
            "P31-14 (910)", "a chave de acesso da NFC-e substituta tem dígito verificador inválido"
        )

    async def nfce(alvo: str) -> FiscalDocument | None:
        return await sessao.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.chave == alvo,
                FiscalDocument.tipo_documento == TipoDocumento.NFCE,
            )
        )

    cancelada = await nfce(chave)
    if cancelada is None:
        raise LookupError(chave)
    substituta = await nfce(chave_substituta)
    if substituta is None:
        raise _recusar(
            "5P31-10 (912)", "não há NFC-e substituta com esta chave para este tenant e emitente"
        )
    return Par(cancelada=cancelada, substituta=substituta)


__all__ = [
    "CAMPOS_ITEM",
    "FONTE_PRAZO",
    "JANELA_EMISSAO",
    "PRAZO",
    "Par",
    "SubstituicaoRecusada",
    "conferir",
    "erro_de_cliente",
    "localizar",
]
