"""`det/DFeReferenciado` (grupo VC): o documento a que o item se refere (NT 2025.002-RTC v1.62, p. 84 a 86).

As regras com data seguem o cronograma da v1.60 (p. 6 e 7). Ficam fora: a chave igual à da própria nota (1328), que só
existe depois da numeração; a nota de débito (1327, 1332 a 1335) e a de crédito (1042), que o motor não monta; o documento
inexistente, cancelado ou de outra finalidade (1343 e 1344), que dependem da base da SEFAZ. Duplicidade (1072) e `nItem`
ausente (1048) são de implementação futura e viram aviso. A devolução sem referência nenhuma (321) está em `regras`, o
`tpImp` da nota referenciada (679) em `referencias`.
"""

from __future__ import annotations

from datetime import date

from app.contrato_v2.regras import (
    Contexto,
    Registrar,
    _regra,
    _texto,
    da_nfce,
    referencias_do_item,
)
from app.contrato_v2.regras_complementos import SERIES_DA_AVULSA
from app.contrato_v2.regras_referencias import modelo_da_chave
from app.contrato_v2.regras_rtc import ETAPA_2, ETAPA_3, Etapa
from app.cte.comum import chave_possivel
from app.nfe.totais import caminho
from notasbr.cadastros import cnpj_valido, cpf_valido

NT = "NT 2025.002-RTC v1.62"
#: VC02-40 (679): "Implantação em Produção em 14/12/2026".
VAREJO_NO_ITEM = Etapa(NT, homologacao=date(2026, 12, 7), producao=date(2026, 12, 14))
VC02_40 = (
    f"{NT}, VC02-40 (679): NF-e de saída, salvo a complementar e a de devolução, não referencia no item NFC-e, CF-e nem "
    "NF-e com DANFE Simplificado Tipo 2"
)


def saida_sem_varejo(tp_nf: str, fin_nfe: str, emissao: date, ambiente: str) -> bool:
    """Condição da VC02-40."""
    return tp_nf == "1" and fin_nfe not in {"2", "4"} and VAREJO_NO_ITEM.vigente(emissao, ambiente)


def _raiz(documento: str) -> str:
    """CNPJ base, ou o CPF inteiro. O CPF vem com zeros à esquerda até 14 posições, como na chave de acesso."""
    cpf = documento.startswith("000") and cpf_valido(documento[3:]) and not cnpj_valido(documento)
    return documento if cpf else documento[:8]


def _emitente(chave: str) -> str | None:
    """CNPJ base ou CPF do emitente; `None` na nota avulsa, cuja chave leva o CNPJ da SEFAZ."""
    return None if int(chave[22:25]) in SERIES_DA_AVULSA else _raiz(chave[6:20])


def emitente_de_fora(chave: str, emitente: str, destinatario: str | None) -> bool:
    """VC02-70 e VC02-72: na devolução de saída, a nota referenciada é do destinatário (se ela foi de saída) ou do próprio
    emitente (se foi de entrada). Sem CNPJ ou CPF no destinatário não há o que comparar."""
    autor = _emitente(chave)
    if autor is None or not destinatario:
        return False
    return autor not in {_raiz(emitente), _raiz(destinatario.zfill(14))}


def documento_do_destinatario(ctx: Contexto) -> str | None:
    return _texto(caminho(ctx.destinatario, "CNPJ") or caminho(ctx.destinatario, "CPF")) or None


def _do_item(ctx: Contexto, ambiente: str, n: int, det: object, registrar: Registrar) -> None:
    refs = referencias_do_item(det)
    if not refs:
        estorno = caminho(det, "imposto", "IBSCBS", "gEstornoCred") is not None
        usado = caminho(det, "prod", "indBemMovelUsado") is not None and ctx.ide["tpNF"] == "1"
        if (estorno or usado) and ETAPA_3.vigente(ctx.data_emissao, ambiente):
            _regra(
                registrar,
                f"{NT}, VC01-30 (1038): bem móvel usado na saída ou estorno de crédito sem o documento referenciado no item",
                item=n,
                tag="DFeReferenciado",
                recebido=None,
                esperado="informado",
            )
        return
    if ctx.nfref:
        _regra(
            registrar,
            f"{NT}, VC01-20 (1010): documento referenciado na nota e no item ao mesmo tempo",
            item=n,
            tag="DFeReferenciado",
            recebido="informado com NFref",
            esperado="só NFref ou só o item",
        )
    marco = ETAPA_2.vigente(ctx.data_emissao, ambiente)
    if marco and len(refs) > 1:
        _regra(
            registrar,
            f"{NT}, VC01-60 (1326): mais de um documento referenciado no item",
            item=n,
            tag="DFeReferenciado",
            recebido=len(refs),
            esperado=1,
        )
    varejo = saida_sem_varejo(ctx.ide["tpNF"], ctx.ide["finNFe"], ctx.data_emissao, ambiente)
    abril = ETAPA_3.vigente(ctx.data_emissao, ambiente)
    for indice, ref in enumerate(refs, start=1):
        chave, tag = _texto(ref.get("chaveAcesso")), f"DFeReferenciado[{indice}]"
        if marco and "indRefPerda" in ref:
            _regra(
                registrar,
                f"{NT}, VC04-10 (1331): indRefPerda fora da nota de débito de perda em estoque",
                item=n,
                tag=f"{tag}/indRefPerda",
                recebido=ref["indRefPerda"],
            )
        if varejo and modelo_da_chave(chave) in {"59", "65"}:
            _regra(
                registrar,
                VC02_40,
                item=n,
                tag=f"{tag}/chaveAcesso",
                recebido=f"modelo {modelo_da_chave(chave)}",
                esperado="NF-e modelo 55",
            )
        if not abril:
            continue
        if not chave_possivel(chave, None):
            _regra(
                registrar,
                f"{NT}, VC02-03 (1329): chave de acesso do documento referenciado no item inválida",
                item=n,
                tag=f"{tag}/chaveAcesso",
                recebido=chave,
                esperado="chave com UF, ano, mês, documento, número e dígito válidos",
            )
        elif (ctx.ide["finNFe"], ctx.ide["tpNF"]) == ("4", "1") and emitente_de_fora(
            chave, ctx.cnpj_emitente, documento_do_destinatario(ctx)
        ):
            _regra(
                registrar,
                f"{NT}, VC02-70 (1194) e VC02-72 (1330): a nota devolvida não é do destinatário nem do emitente",
                item=n,
                tag=f"{tag}/chaveAcesso",
                recebido="outro emitente",
                esperado="CNPJ base ou CPF do destinatário ou do emitente",
            )


def _da_nota(ctx: Contexto, ambiente: str, registrar: Registrar) -> None:
    """VC02-30 (1130) fora da devolução; VC02-60 (1193) nela."""
    chaves = [
        (n, _texto(ref.get("chaveAcesso")))
        for n, det in enumerate(ctx.det, start=1)
        for ref in referencias_do_item(det)
    ]
    if ctx.ide["finNFe"] != "4":
        outra = next(((n, c) for n, c in chaves if c != chaves[0][1]), None)
        if outra is not None:
            _regra(
                registrar,
                f"{NT}, VC02-30 (1130): mais de um documento fiscal referenciado nos itens",
                item=outra[0],
                tag="DFeReferenciado/chaveAcesso",
                recebido=outra[1],
                esperado=chaves[0][1],
            )
        return
    if not ETAPA_2.vigente(ctx.data_emissao, ambiente):
        return
    emitentes = [(n, autor) for n, chave in chaves if (autor := _emitente(chave)) is not None]
    outro = next(((n, a) for n, a in emitentes if a != emitentes[0][1]), None)
    if outro is not None:
        _regra(
            registrar,
            f"{NT}, VC02-60 (1193): emitentes diferentes nas notas referenciadas nos itens",
            item=outro[0],
            tag="DFeReferenciado/chaveAcesso",
            recebido=outro[1],
            esperado=emitentes[0][1],
        )


def conferir(ctx: Contexto, ambiente: str, registrar: Registrar) -> None:
    if ctx.modelo == "65" or ctx.tipo_2:
        destino = da_nfce(registrar) if ctx.tipo_2 else registrar
        for n, det in enumerate(ctx.det, start=1):
            if referencias_do_item(det):
                _regra(
                    destino,
                    f"{NT}, VC01-10 (708): NFC-e não pode referenciar documento fiscal no item",
                    item=n,
                    tag="DFeReferenciado",
                    recebido="informado",
                )
        return
    for n, det in enumerate(ctx.det, start=1):
        _do_item(ctx, ambiente, n, det, registrar)
    _da_nota(ctx, ambiente, registrar)


__all__ = [
    "VC02_40",
    "conferir",
    "documento_do_destinatario",
    "emitente_de_fora",
    "saida_sem_varejo",
]
