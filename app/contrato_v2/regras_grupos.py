"""Local de entrega (grupo G), autorizados a baixar o XML (GA) e informações de compra (ZB): o que recusa sem consultar a
autoridade.

Fontes: MOC 7.0, Anexo I (p. 88 e 127) e NT 2026.002 v1.11 (p. 19). Ficam fora: o país da entrega (970) e o dígito da IE
de quem recebe (971), sem tabela nem roteiro versionado; o CNPJ e o CPF da entrega (514 e 541) e a nota de empenho (359),
facultativas, que viram aviso; o contador exigido pela UF (486 e 487) e a UF que veda o motivo da desoneração (360 e 361),
que dependem do cadastro da SEFAZ. A UF da entrega nas regras de ICMS está em `regras` e em `regras_cfop`.
"""

from __future__ import annotations

from app.contrato_v2.regras import (
    MOC,
    NT_TIPO_2,
    Contexto,
    Registrar,
    _documento_valido,
    _regra,
    _texto,
    da_nfce,
)
from app.danfse import localidades
from app.nfe.base import UF_CODIGO
from app.nfe.totais import caminho

#: `cMun` do local no exterior (MOC 7.0, Anexo I, G07-10).
MUNICIPIO_DO_EXTERIOR = "9999999"


def _entrega(ctx: Contexto, registrar: Registrar) -> None:
    if ctx.entrega is None:
        return
    uf, municipio = _texto(ctx.entrega.get("UF")), _texto(ctx.entrega.get("cMun"))
    if uf == "EX":
        if municipio != MUNICIPIO_DO_EXTERIOR:
            _regra(
                registrar,
                f"{MOC}, G07-10 (515): entrega no exterior com município diferente de 9999999",
                tag="entrega/cMun",
                recebido=municipio,
                esperado=MUNICIPIO_DO_EXTERIOR,
            )
        return
    if localidades.municipio(municipio) is None:
        _regra(
            registrar,
            f"{MOC}, G07-20 (278): município da entrega inexistente na tabela do IBGE",
            tag="entrega/cMun",
            recebido=municipio,
            esperado="código do IBGE",
        )
    elif municipio[:2] != UF_CODIGO.get(uf):
        _regra(
            registrar,
            f"{MOC}, G07-30 (279): município da entrega difere da UF do local de entrega",
            tag="entrega/cMun",
            recebido=municipio,
            esperado=f"município de {uf}",
        )


def _aut_xml(ctx: Contexto, registrar: Registrar) -> None:
    for indice, autorizado in enumerate(ctx.aut_xml, start=1):
        for tag, invalido, igual in (("CNPJ", "323", "324"), ("CPF", "325", "326")):
            documento = _texto(autorizado.get(tag))
            if not documento:
                continue
            if not _documento_valido(documento):
                regra = f"GA ({invalido}): {tag} autorizado a baixar o XML inválido"
            elif documento == caminho(ctx.destinatario, tag):
                regra = f"GA ({igual}): {tag} autorizado a baixar o XML igual ao do destinatário"
            else:
                continue
            _regra(
                registrar,
                f"{MOC}, {regra}",
                tag=f"autXML[{indice}]/{tag}",
                recebido=documento,
                esperado="documento válido e diferente do destinatário",
            )


def _compra(ctx: Contexto, registrar: Registrar) -> None:
    if ctx.compra is None or not (ctx.modelo == "65" or ctx.tipo_2):
        return
    _regra(
        da_nfce(registrar) if ctx.tipo_2 else registrar,
        f"{MOC}, ZB01-10 (762), e {NT_TIPO_2}: NFC-e com dados de compras",
        tag="compra",
        recebido="informado",
    )


def conferir(ctx: Contexto, registrar: Registrar) -> None:
    _entrega(ctx, registrar)
    _aut_xml(ctx, registrar)
    _compra(ctx, registrar)


__all__ = ["conferir"]
