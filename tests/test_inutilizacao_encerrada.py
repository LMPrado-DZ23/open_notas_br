"""ONB-042: AC, BA e SP não têm mais a inutilização de NF-e e NFC-e (NT 2023.002 v1.02, 11/11/2026).

Pela rota da v1, do v2 e pela ferramenta MCP: recusa local com a fonte, sem tocar o autorizador nem gravar nada. O v2 diz a
data por UF em `/v2/capacidades`, e a série dessas UFs não sugere inutilizar.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import InutilizacaoV2
from app.db.models.invoice import NfeInutilizacao
from app.nfe import inutilizacao
from sqlalchemy import func, select, update

from tests.contrato_v2_comum import EMITENTE, cabecalho, pedido
from tests.test_contrato_v2_operacoes import _inutilizar, _pedido_inut
from tests.test_mcp_operacional import _confirmado

UFS = ("AC", "BA", "SP")
JUSTIFICATIVA = "faixa pulada por falha no sistema do emissor"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _sem_rede(**_: Any) -> bytes:
    raise AssertionError("a recusa é local: nada pode ser enviado")


def _confere(corpo: dict[str, Any], uf: str) -> None:
    assert corpo["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert f"eliminada em {uf} em 11/11/2026" in corpo["detail"]
    assert corpo["fonte"] == inutilizacao.FONTE_INUTILIZACAO_ENCERRADA
    assert "não exige pedido" in corpo["proxima_acao"]


@pytest.mark.parametrize("uf", UFS)
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_onb_042_v1_v2_e_mcp_recusam_com_a_fonte_sem_enviar(
    modelo, uf, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    transporte_falso["impl"] = _sem_rede
    cab = tenant_pronto["cabecalho"]
    v1 = await cliente.post(
        "/v1/nfe/inutilizacao",
        json={
            "uf": uf,
            "ano": "26",
            "serie": 1,
            "numero_inicial": 4,
            "numero_final": 5,
            "justificativa": JUSTIFICATIVA,
            "modelo": {"nfe": "55", "nfce": "65"}[modelo],
        },
        headers=cab,
    )
    assert v1.status_code == 409, v1.text
    _confere(v1.json(), uf)

    for ambiente in ("simulacao", "homologacao"):
        v2 = await _inutilizar(cliente, tenant_pronto, _pedido_inut(ambiente, uf=uf), modelo=modelo)
        assert v2.status_code == 409, v2.text
        _confere(v2.json(), uf)

    erro, mcp = await _confirmado(
        cliente, cab, "inutilizar_numeracao", modelo=modelo, **_pedido_inut(uf=uf)
    )
    assert erro
    _confere(mcp, uf)
    for tabela in (InutilizacaoV2, NfeInutilizacao):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0


async def test_onb_042_inutilizacao_gravada_antes_do_fim_continua_respondendo(
    cliente, tenant_pronto, monkeypatch, sessao_db
) -> None:
    """A referência homologada antes de 11/11 é fato: repetir devolve a prova. A que ficou sem resposta não é reenviada."""
    with monkeypatch.context() as antes:
        antes.setattr(inutilizacao, "INUTILIZACAO_ENCERRADA", {})
        corpo = _pedido_inut(uf="SP")
        primeira = await _inutilizar(cliente, tenant_pronto, corpo)
        assert primeira.status_code == 201, primeira.text
    repetida = await _inutilizar(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200
    assert repetida.json()["prova"] == primeira.json()["prova"]

    await sessao_db.execute(update(InutilizacaoV2).values(estado="situacao_incerta"))
    await sessao_db.commit()
    incerta = await _inutilizar(cliente, tenant_pronto, corpo)
    assert incerta.status_code == 409, incerta.text
    _confere(incerta.json(), "SP")


async def test_onb_042_capacidades_dizem_a_data_por_uf(cliente, tenant_pronto) -> None:
    resposta = await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])
    servicos = {m["modelo"]: m["servicos"] for m in resposta.json()["modelos"]}
    for modelo, servico in servicos.items():
        if modelo in ("nfe", "nfce"):
            assert servico["inutilizacao"] is True
            assert servico["inutilizacao_encerrada"] == dict.fromkeys(UFS, "2026-11-11")
            assert servico["inutilizacao_fonte"].startswith("NT 2023.002 v1.02")
        else:
            assert servico["inutilizacao"] is False
            assert (servico["inutilizacao_encerrada"], servico["inutilizacao_fonte"]) == ({}, None)


@pytest.mark.parametrize(
    ("uf", "municipio", "tem"), [("SP", "3550308", False), ("GO", "5208707", True)]
)
async def test_onb_042_serie_so_sugere_inutilizar_onde_o_servico_existe(
    uf, municipio, tem, cliente, tenant_pronto
) -> None:
    cab = tenant_pronto["cabecalho"]
    vazia = (await cliente.get("/v2/nfe/series/1", headers=cab)).json()
    assert vazia["inutilizacao_disponivel"] is None
    emitente = {**EMITENTE, "uf": uf, "codigo_municipio": municipio}
    corpo = pedido(emitente=emitente, idDest="1", cenario_simulacao="rejeitar")
    emitida = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    assert emitida.status_code == 201, emitida.text
    serie = (await cliente.get("/v2/nfe/series/1", headers=cab)).json()
    assert serie["lacunas"] == [{"inicio": 1, "fim": 1}]
    assert serie["inutilizacao_disponivel"] is tem


@pytest.mark.parametrize(
    ("uf", "hoje", "tem"),
    [
        *((uf, date(2026, 11, 10), True) for uf in UFS),
        *((uf, date(2026, 11, 11), False) for uf in UFS),
        ("sp", date(2027, 1, 1), False),
        ("GO", date(2027, 1, 1), True),
    ],
)
def test_onb_042_o_servico_acaba_no_dia_da_nt(uf, hoje, tem) -> None:
    assert inutilizacao.tem_inutilizacao(uf, hoje=hoje) is tem
