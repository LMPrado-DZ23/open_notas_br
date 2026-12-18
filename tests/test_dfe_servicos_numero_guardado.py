"""Núcleo dos DF-e de serviços: o que o autorizador já tem na base dele ("Validações de Banco de Dados" do Anexo I de
cada MOC), pela rota da NFCom, da NFAg e da NFGás.

- duplicidade (204 e 539): o documento pode existir lá. Nem rejeição nem autorização: situação incerta, próxima ação
  consultar, na v1, no v2 e na transmissão da contingência;
- 218 (já cancelada), 224 (já substituída), 101, 102 e a duplicidade: o autorizador guarda o número, e a tentativa
  nova do v2 (`substitui_referencia`) ganha outro; a rejeição comum devolve o número, como antes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

CHAVE = "venda-2026-0002"
MENSAGENS = {
    "204": "Duplicidade de ",
    "539": "com diferença na Chave de Acesso",
    "218": "já está cancelada na base de dados da SEFAZ",
    "224": "já está substituída na base de dados da SEFAZ",
}

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


def _responde(doc: Doc, estado, cstat: str | None, enviados: list[str] | None = None) -> None:
    """A recepção responde `cstat` (sem protocolo) ou autoriza (`None`)."""

    def recepcao(corpo: bytes) -> bytes:
        if cstat is None:
            return doc.autoriza(corpo)
        return doc.ret_autorizacao(
            doc.comum.chave_do_envio(corpo), cstat=cstat, com_protocolo=False
        )

    doc.autorizador(estado, recepcao=recepcao, enviados=enviados)


async def _v2(cliente, tenant, doc: Doc, **extra) -> tuple[str, dict]:
    corpo = doc.pedido_v2(ambiente="homologacao", **extra)
    resposta = await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
    )
    return corpo["referencia"], resposta.json()


def test_codigos_sao_os_da_tabela_oficial_do_documento(doc) -> None:
    tabela = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "rejeicoes.json").read_text("utf-8")
    )
    oficiais = {r["codigo"]: r["mensagem"] for r in tabela["rejeicoes"] if r["fonte"] == doc.slug}
    for codigo, trecho in MENSAGENS.items():
        assert trecho in oficiais[codigo], (codigo, oficiais[codigo])


@pytest.mark.parametrize("cstat", ["218", "224", "101", "102"])
async def test_numero_guardado_no_autorizador_nao_volta(
    cliente, sessao_db, transporte_falso, doc, cstat
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _responde(doc, transporte_falso, cstat)
    anterior, recusada = await _v2(cliente, tenant, doc)
    assert (recusada["estado"], recusada["numero"]) == ("rejeitado", 1), recusada

    _responde(doc, transporte_falso, None)
    _, nova = await _v2(cliente, tenant, doc, substitui_referencia=anterior)
    _, seguinte = await _v2(cliente, tenant, doc)

    assert nova["estado"] == seguinte["estado"] == "autorizado", (nova, seguinte)
    assert (nova["numero"], seguinte["numero"]) == (2, 3)


async def test_rejeicao_comum_devolve_o_numero(cliente, sessao_db, transporte_falso, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _responde(doc, transporte_falso, "407")
    anterior, recusada = await _v2(cliente, tenant, doc)

    _responde(doc, transporte_falso, None)
    _, nova = await _v2(cliente, tenant, doc, substitui_referencia=anterior)
    _, seguinte = await _v2(cliente, tenant, doc)

    assert recusada["estado"] == "rejeitado"
    assert (nova["numero"], seguinte["numero"]) == (1, 2)


@pytest.mark.parametrize("cstat", ["204", "539"])
async def test_v2_duplicidade_e_incerta_e_o_numero_nao_volta(
    cliente, sessao_db, transporte_falso, doc, cstat
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _responde(doc, transporte_falso, cstat)
    anterior, duplicada = await _v2(cliente, tenant, doc)
    assert (duplicada["estado"], duplicada["rejeicao"]) == ("situacao_incerta", None), duplicada

    _responde(doc, transporte_falso, None)
    _, cedo = await _v2(cliente, tenant, doc, substitui_referencia=anterior)
    assert cedo["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", cedo

    # "Não consta" esta chave: a tentativa pode ser substituída, mas o número é de outro documento na base dele.
    doc.autorizador(
        transporte_falso,
        consulta=lambda corpo: doc.comum.ret_cons_sit(
            duplicada["chave"], cstat="217", com_protocolo=False
        ),
    )
    reconsulta = await cliente.post(
        f"/v2/{doc.slug}/documentos/{anterior}/reconsultar", headers=tenant["cabecalho"]
    )
    assert reconsulta.json()["estado"] == "erro_envio", reconsulta.text
    _responde(doc, transporte_falso, None)
    _, nova = await _v2(cliente, tenant, doc, substitui_referencia=anterior)
    _, seguinte = await _v2(cliente, tenant, doc)

    assert (duplicada["numero"], nova["numero"], seguinte["numero"]) == (1, 2, 3)


@pytest.mark.parametrize("cstat", ["204", "539"])
async def test_v1_duplicidade_manda_consultar_e_a_consulta_decide(
    cliente, sessao_db, transporte_falso, doc, cstat
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados: list[str] = []
    _responde(doc, transporte_falso, cstat, enviados)

    async def emitir() -> dict:
        resposta = await cliente.post(
            f"/v1/{doc.slug}/emitir",
            json=doc.corpo_v1(),
            headers=com_chave(tenant["cabecalho"], CHAVE),
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    duplicada = await emitir()
    repetida = await emitir()

    chave = duplicada["chave"]
    consultar = f"/v1/{doc.slug}/{chave}/consultar"
    assert (duplicada["cstat"], duplicada["autorizado"]) == (cstat, False)
    assert duplicada["sem_confirmacao"] is True
    assert duplicada["proxima_acao"] == f"POST {consultar}"
    assert repetida == {**duplicada, "ja_existia": True} and enviados == ["recepcao"]
    assert (await _unico(Invoice)).status is StatusFatura.PROCESSANDO

    doc.autorizador(transporte_falso, consulta=lambda corpo: doc.comum.ret_cons_sit(chave))
    resolvida = (await cliente.post(consultar, headers=tenant["cabecalho"])).json()
    assert (resolvida["autorizado"], resolvida["sem_confirmacao"]) == (True, False), resolvida
    assert resolvida["proxima_acao"] is None
    assert (await _unico(Invoice)).status is StatusFatura.AUTORIZADA


@pytest.mark.parametrize("cstat", ["204", "539"])
async def test_contingencia_em_duplicidade_nao_e_rejeitada(
    cliente, sessao_db, transporte_falso, doc, cstat
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _responde(doc, transporte_falso, cstat)
    offline = await cliente.post(
        f"/v1/{doc.slug}/emitir",
        json={
            **doc.corpo_v1(),
            "tipo_emissao": "2",
            "dhEmi": "2026-12-11T10:00:00-03:00",
            "contingencia": {
                "dh_cont": "2026-12-11T09:30:00-03:00",
                "justificativa": "queda do link com o autorizador",
            },
        },
        headers=com_chave(tenant["cabecalho"]),
    )
    chave = offline.json()["chave"]

    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )

    corpo = transmitida.json()
    assert (corpo["cstat"], corpo["autorizado"]) == (cstat, False), transmitida.text
    assert f"/v1/{doc.slug}/{chave}/consultar" in corpo["proxima_acao"]
    assert corpo["contingencia"]["status"] != "rejeitada"
    assert (await _unico(FiscalDocument)).protocolo is None
    assert (await _unico(Invoice)).status is StatusFatura.PROCESSANDO
