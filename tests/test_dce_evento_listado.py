"""O cancelamento lido pela consulta passa pela mesma conferência da resposta direta.

O `retConsSitDCe` traz o `procEventoDCe` num `xs:any`: ele pode ser válido no XSD e falar de outra DC-e, de outro
evento ou de outro pedido. Cada comprovante adulterado abaixo é listado pela consulta com o 101, pelos quatro caminhos
que a leem (`/v1`, `/v2`, reconsulta do evento no `/v2` e a DC-e de contingência): nenhum cancela nem fica gravado. O
comprovante íntegro, no fim do mesmo caminho, cancela.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento

from tests import dce_comum as c
from tests import test_dce_regras_comuns as r

circuitos_limpos = r.circuitos_limpos
tenant = r.tenant

OUTRA_CHAVE = "41261211222333000181990010000000991101234569"
OUTRO_PROTOCOLO = "3412600000000999"


def _no_pedido(tag: str, valor: str) -> Callable[[str], str]:
    """Troca o campo só no `eventoDCe` (que vem antes do retorno)."""
    return lambda proc: re.sub(rf"<{tag}>[^<]*</{tag}>", f"<{tag}>{valor}</{tag}>", proc, count=1)


def _no_retorno(tag: str, valor: str | None) -> Callable[[str], str]:
    novo = "" if valor is None else f"<{tag}>{valor}</{tag}>"

    def trocar(proc: str) -> str:
        pedido, separador, retorno = proc.partition("<retEventoDCe")
        assert f"<{tag}>" in retorno, tag
        return pedido + separador + re.sub(rf"<{tag}>[^<]*</{tag}>", novo, retorno, count=1)

    return trocar


def _de_outra_dce(proc: str) -> str:
    """Comprovante inteiro (pedido e retorno coerentes) de outra DC-e."""
    chave = re.search(r"<chDCe>([^<]*)</chDCe>", proc)
    assert chave is not None
    return proc.replace(chave[1], OUTRA_CHAVE)


def _sem_o_cancelamento(proc: str) -> str:
    return re.sub(r"<evCancDCe>.*</evCancDCe>", "<evOutro>x</evOutro>", proc, flags=re.S)


ADULTERADOS: dict[str, Callable[[str], str]] = {
    "pedido de outra chave": _no_pedido("chDCe", OUTRA_CHAVE),
    "pedido de outro ambiente": _no_pedido("tpAmb", "1"),
    "pedido de outro tipo": _no_pedido("tpEvento", "110112"),
    "pedido de outra sequência": _no_pedido("nSeqEvento", "2"),
    "pedido de outro autor": _no_pedido("CNPJAutor", c.CNPJ_OUTRO),
    "pedido com outro protocolo": _no_pedido("nProt", OUTRO_PROTOCOLO),
    "pedido sem o evCancDCe": _sem_o_cancelamento,
    "evCancDCe fora do XSD": _no_pedido("xJust", "curta"),
    "retorno de outra chave": _no_retorno("chDCe", OUTRA_CHAVE),
    "retorno de outro ambiente": _no_retorno("tpAmb", "1"),
    "retorno de outro tipo": _no_retorno("tpEvento", "110112"),
    "retorno de outra sequência": _no_retorno("nSeqEvento", "2"),
    "retorno sem a chave": _no_retorno("chDCe", None),
    "retorno sem protocolo": _no_retorno("nProt", None),
    "retorno com protocolo de 15": _no_retorno("nProt", "341260000000045"),
    "retorno de duplicidade": _no_retorno("cStat", "573"),
    "comprovante de outra DC-e": _de_outra_dce,
}


async def _v1(cliente, tenant, transporte) -> str:
    return f"/v1/dce/{await r.autorizada(cliente, tenant, transporte)}/consultar"


async def _v2_incerta(cliente, tenant, transporte) -> str:
    r.cair(transporte)
    corpo = r.v2.pedido(ambiente="homologacao")
    resposta = await r.v2._emitir(cliente, tenant, corpo)
    assert resposta.status_code == 504, resposta.text
    return f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"


async def _v2_evento(cliente, tenant, transporte) -> str:
    referencia, _ = await r.autorizada_v2(cliente, tenant, transporte)
    r.cair(transporte)
    assert (await r.evento_v2(cliente, tenant, referencia)).status_code == 504
    return f"/v2/dce/documentos/{referencia}/eventos/cancel-0001/reconsultar"


async def _contingencia(cliente, tenant, transporte) -> str:
    chave = (await r.emitir(cliente, tenant, contingencia_offline=True)).json()["chave"]
    r.cair(transporte)
    await r.post(cliente, tenant, f"/v1/contingencia/{chave}/transmitir")
    return f"/v1/dce/{chave}/consultar"


@pytest.mark.parametrize(
    "preparar", [_v1, _v2_incerta, _v2_evento, _contingencia], ids=lambda f: f.__name__
)
async def test_comprovante_adulterado_nao_cancela_por_nenhum_caminho(
    cliente, tenant, transporte_falso, preparar
) -> None:
    rota = await preparar(cliente, tenant, transporte_falso)
    documento = await r.unico(FiscalDocument)
    integro = c.proc_cancelamento(documento)

    async def consultar(proc: str) -> dict:
        r.responder(
            transporte_falso,
            lambda _c: c.ret_cons_sit(documento.chave, cstat="101", eventos=proc),
        )
        resposta = await r.post(cliente, tenant, rota)
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    for nome, adulterar in ADULTERADOS.items():
        proc = adulterar(integro)
        assert proc != integro, nome
        corpo = await consultar(proc)
        assert corpo.get("cancelado") is not True, nome
        assert corpo.get("estado") in (None, "situacao_incerta"), (nome, corpo)
        gravado = await r.unico(FiscalDocument)
        assert (gravado.codigo_status, gravado.cancelado_em) == ("101", None), nome
        assert all(e.proc_evento is None for e in await r.todos(NfeEvento)), nome

    corpo = await consultar(integro)
    assert corpo.get("cancelado") is True or corpo["estado"] in ("cancelado", "registrado"), corpo
    assert (await r.unico(FiscalDocument)).cancelado_em is not None
    assert (await r.unico(NfeEvento)).protocolo_evento == c.PROTOCOLO_EVENTO
