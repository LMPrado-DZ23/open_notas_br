"""`GET /v2/pendentes` pelo estado efetivo: o que a leitura do documento v2 mostra, não o estado gravado no registro.

Os serviços da v1 concluem a fatura ou o documento fiscal sem tocar em `documentos_v2.estado`:
`POST /v1/emissoes/{id}/reconciliar` (`app.nfse.servico.reconciliar_emissao`, o mesmo do varredor) autoriza a NFS-e
incerta, e `POST /v1/contingencia/{chave}/transmitir` regulariza o transporte emitido off-line. Depois disso a leitura do documento v2 já diz `autorizado`; a lista de
pendentes tem de dizer o mesmo, com `total` e paginação coerentes. Nada sai para autoridade: SEFIN e autorizador são
os dublês dos testes do v2.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.core import resiliencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.nfse.resiliencia import registro_padrao as registro_nfse
from sqlalchemy import select

from tests.contrato_v2_transportes_comum import emitir as emitir_transporte
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.contrato_v2_transportes_comum import preparar
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import _ambiguo, _envelhecer, sefin, tenant
from tests.test_contrato_v2_nfse import emitir as emitir_nfse
from tests.test_contrato_v2_nfse import pedido as pedido_nfse
from tests.test_integracoes import cabecalho, pronto

__all__ = ["pronto", "sefin", "tenant"]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    registro_nfse.resetar()
    yield
    resiliencia.registro_padrao.resetar()
    registro_nfse.resetar()


async def _pendentes(cliente, cab: dict[str, str], consulta: str = "") -> dict[str, Any]:
    resposta = await cliente.get(f"/v2/pendentes{consulta}", headers=cab)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def _referencias(lista: dict[str, Any]) -> list[tuple[str, str]]:
    return [(i["referencia"], i["estado"]) for i in lista["itens"] if i["origem"] == "documento_v2"]


async def _incerta(cliente, pronto) -> str:
    corpo = pedido_nfse()
    caiu = await emitir_nfse(cliente, pronto, corpo)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    return corpo["referencia"]


async def test_nfse_incerta_reconciliada_pela_v1_sai_da_lista_e_do_total(
    cliente, sessao_db, pronto, sefin
) -> None:
    """(a) e (c): o varredor da v1 autoriza uma; a outra, sem resposta da SEFIN, continua pendente."""
    cab = cabecalho(pronto)
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _ambiguo()
    resolvida = await _incerta(cliente, pronto)
    antes = await _pendentes(cliente, cab, "?modelo=nfse-nacional")
    assert antes["total"] == 1 and _referencias(antes) == [(resolvida, "situacao_incerta")]

    sefin.erro_da_consulta = None
    await _envelhecer()  # a tentativa sai da reserva: a v1 só reconcilia o que não está mais em voo
    fatura = await sessao_db.scalar(
        select(Invoice.id).where(Invoice.idempotency_key == f"v2:nfse-nacional:{resolvida}")
    )
    reconciliada = await cliente.post(f"/v1/emissoes/{fatura}/reconciliar", headers=cab)
    assert reconciliada.status_code == 200, reconciliada.text
    assert reconciliada.json()["status"] == StatusFatura.AUTORIZADA.value
    lida = await cliente.get(f"/v2/nfse-nacional/documentos/{resolvida}", headers=cab)
    assert lida.json()["estado"] == "autorizado", "a leitura do v2 já vê a nota autorizada"

    sefin.processa = False  # a próxima DPS não vira nota: continua incerta de verdade
    continua = await _incerta(cliente, pronto)
    depois = await _pendentes(cliente, cab, "?modelo=nfse-nacional")
    assert depois["total"] == 1 and _referencias(depois) == [(continua, "situacao_incerta")]
    assert resolvida not in str(depois)
    tudo = await _pendentes(cliente, cab)
    assert tudo["total"] == 1 and tudo["itens"] == depois["itens"]


async def test_transporte_regularizado_pela_v1_sai_e_o_pendente_de_verdade_fica(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """(b), (c) e (d): o CT-e transmitido pela v1 sai; o outro, ainda off-line, fica; outro tenant não vê nada."""
    await preparar(sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    off_line = {
        "tipo_emissao": "2",
        "contingencia": {
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "Sem conexao com a internet",
        },
    }
    docs = []
    for _ in range(2):
        corpo = pedido_transporte("cte", **off_line)
        resposta = await emitir_transporte(cliente, tenant_pronto, "cte", corpo)
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "em_contingencia"
        docs.append(resposta.json())
    regularizado, ainda = docs
    antes = await _pendentes(cliente, cab, "?modelo=cte")
    assert sorted(_referencias(antes)) == sorted((d["referencia"], "em_contingencia") for d in docs)
    assert antes["total"] == 4, "cada CT-e aparece no v2 e na contingência"

    transmitida = await cliente.post(
        f"/v1/contingencia/{regularizado['chave']}/transmitir", headers=cab
    )
    assert transmitida.status_code == 200, transmitida.text
    lida = await cliente.get(f"/v2/cte/documentos/{regularizado['referencia']}", headers=cab)
    assert lida.json()["estado"] == "autorizado"

    depois = await _pendentes(cliente, cab, "?modelo=cte")
    assert _referencias(depois) == [(ainda["referencia"], "em_contingencia")]
    assert [i["chave"] for i in depois["itens"]] == [ainda["chave"], ainda["chave"]]
    assert depois["total"] == 2 and regularizado["referencia"] not in str(depois)
    # Paginação sobre o estado efetivo: o total não conta o que saiu, e a página não fica com buraco.
    pagina = await _pendentes(cliente, cab, "?modelo=cte&limite=1&deslocamento=1")
    assert pagina["total"] == 2 and pagina["itens"] == depois["itens"][1:]
    vazia = await _pendentes(cliente, cab, "?modelo=cte&limite=1&deslocamento=2")
    assert vazia["total"] == 2 and vazia["itens"] == []

    outro = await tenant_com_escopo(cliente)
    assert await _pendentes(cliente, outro["cabecalho"]) == {
        "total": 0,
        "limite": 50,
        "deslocamento": 0,
        "itens": [],
    }
