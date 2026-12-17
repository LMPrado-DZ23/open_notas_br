"""O cancelamento lido pela consulta passa pela mesma conferência da resposta direta.

O `retConsSitDCe` traz o `procEventoDCe` num `xs:any`: ele pode ser válido no XSD e falar de outra DC-e, de outro
evento ou de outro pedido. Cada comprovante adulterado abaixo é listado pela consulta com o 101, pelos quatro caminhos
que a leem (`/v1`, `/v2`, reconsulta do evento no `/v2` e a DC-e de contingência): nenhum cancela nem fica gravado. O
comprovante íntegro, no fim do mesmo caminho, cancela.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.contrato_v2 import EventoV2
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


def _involucro(conteudo: str, atributos: str = 'versao="1.00"') -> str:
    return f"<procEventoDCe {atributos}>{conteudo}</procEventoDCe>"


#: Eventos fora do leiaute, no retorno da consulta: cada um é ignorado, com rastro, sem derrubar a resposta.
FORA_DO_LEIAUTE: dict[str, Callable[[str], str]] = {
    "sequência que não é número": lambda proc: _involucro(
        _no_retorno("nSeqEvento", "x")(_no_pedido("nSeqEvento", "x")(proc))
    ),
    "outro conteúdo no invólucro": lambda _proc: _involucro("<outro>x</outro>"),
    "invólucro vazio": lambda _proc: _involucro(""),
    "invólucro sem versão": lambda proc: _involucro(_sem_o_cancelamento(proc), ""),
    "dois eventos no invólucro": lambda proc: _involucro(_sem_o_cancelamento(proc) * 2),
    "mesmo Id, com o retorno de outra DC-e": lambda proc: _involucro(
        _no_retorno("chDCe", OUTRA_CHAVE)(proc)
    ),
}


@pytest.mark.parametrize("adulterar", FORA_DO_LEIAUTE.values(), ids=FORA_DO_LEIAUTE)
async def test_evento_fora_do_leiaute_nao_derruba_a_consulta_nem_esconde_o_valido(
    cliente, tenant, transporte_falso, caplog, adulterar: Callable[[str], str]
) -> None:
    chave = await r.autorizada(cliente, tenant, transporte_falso)
    integro = c.proc_cancelamento(await r.unico(FiscalDocument))
    ruim = adulterar(integro)
    rota = f"/v1/dce/{chave}/consultar"

    r.responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, crus=ruim))
    with caplog.at_level(logging.WARNING, logger="app.dce.servico"):
        so_o_ruim = await r.post(cliente, tenant, rota)
    assert so_o_ruim.status_code == 200, so_o_ruim.text
    assert so_o_ruim.json()["autorizado"] is True
    rastros = [x for x in caplog.records if x.message == "dce_evento_da_consulta_sem_prova"]
    assert rastros and all(x.campo for x in rastros)
    assert all(OUTRA_CHAVE not in str(x.__dict__) and chave not in x.campo for x in rastros)

    r.responder(
        transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101", crus=ruim, eventos=integro)
    )
    com_o_valido = await r.post(cliente, tenant, rota)
    assert com_o_valido.json()["cancelado"] is True, com_o_valido.text
    assert (await r.unico(NfeEvento)).protocolo_evento == c.PROTOCOLO_EVENTO


async def test_evento_sem_o_involucro_tambem_e_lido(cliente, tenant, transporte_falso) -> None:
    chave = await r.autorizada(cliente, tenant, transporte_falso)
    solto = c.proc_cancelamento(await r.unico(FiscalDocument))
    r.responder(transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="101", crus=solto))
    consulta = await r.post(cliente, tenant, f"/v1/dce/{chave}/consultar")
    assert consulta.json()["cancelado"] is True, consulta.text


@pytest.mark.parametrize(
    "adulterar",
    [_no_retorno("nProt", None), _de_outra_dce, _sem_o_cancelamento],
    ids=["sem-protocolo", "de-outra-dce", "fora-do-leiaute"],
)
async def test_v2_evento_listado_sem_prova_nao_libera_o_reenvio(
    cliente, tenant, transporte_falso, adulterar: Callable[[str], str]
) -> None:
    """Listado sem prova não é ausente. Só a consulta que não lista evento nenhum dá `nao_registrado`."""
    rota = await _v2_evento(cliente, tenant, transporte_falso)
    documento = await r.unico(FiscalDocument)
    proc = adulterar(c.proc_cancelamento(documento))
    await r.mudar(EventoV2, created_at=datetime.now(UTC) - timedelta(minutes=11))

    r.responder(transporte_falso, lambda _c: c.ret_cons_sit(documento.chave, eventos=proc))
    assert (await r.post(cliente, tenant, rota)).json()["estado"] == "situacao_incerta"

    r.responder(transporte_falso, lambda _c: c.ret_cons_sit(documento.chave))
    assert (await r.post(cliente, tenant, rota)).json()["estado"] == "nao_registrado"


@pytest.mark.parametrize(
    ("retorno", "campo"),
    [
        ({"chDCe": OUTRA_CHAVE}, "chDCe"),
        ({"tp_amb": "1"}, "tpAmb"),
        ({"tpEvento": "110112"}, "tpEvento"),
        ({"nSeqEvento": None}, "nSeqEvento"),
    ],
)
async def test_recusa_da_resposta_direta_diz_o_campo_sem_o_valor(
    cliente, tenant, transporte_falso, caplog, retorno: dict, campo: str
) -> None:
    """A chave de outra DC-e embute o CNPJ de outro emitente."""
    chave = await r.autorizada(cliente, tenant, transporte_falso)
    r.responder(transporte_falso, lambda _c: c.ret_evento(chave, **retorno))
    resposta = await r.post(cliente, tenant, f"/v1/dce/{chave}/cancelar", r.JUSTIFICATIVA)
    assert resposta.status_code == 504 and campo in resposta.text, resposta.text
    for texto in (resposta.text, caplog.text):
        assert OUTRA_CHAVE not in texto and "110112" not in texto
