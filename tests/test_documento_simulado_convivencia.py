"""A nota de simulação pela `/v1`, ao lado da chave que cai no meio e da faixa inutilizada (ONB-070, J14 e J47).

As dependências são as de produção; `Rede` fica no lugar da conexão com o certificado.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.contrato_v2 import documento_simulado
from app.contrato_v2.documento_simulado import ler_assunto
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import NfeEvento, NfeInutilizacao
from app.db.session import obter_sessionmaker
from app.tenants import chaves
from sqlalchemy import select

from tests.contingencia_v2_comum import ENTRADA
from tests.contrato_v2_comum import pedido, referencia
from tests.documentos_simulados import (
    Emitido,
    Rede,
    cadastrar_todos_os_enderecos,
    emitir_simulado,
    instalar_rede,
)
from tests.test_contrato_v2_operacoes import JUSTIFICATIVA, _inutilizar, _pedido_inut
from tests.test_documento_simulado import _circuitos_limpos
from tests.test_inutilizacao_emissao_corrida import inutiliza

__all__ = ["_circuitos_limpos"]

SERIE = 40


@pytest.fixture
async def rede(app_teste, monkeypatch, sessao_db, tenant_pronto) -> Rede:
    await cadastrar_todos_os_enderecos(sessao_db)
    montada = instalar_rede(app_teste, monkeypatch)
    responder = inutiliza()

    async def so_a_inutilizacao(corpo: bytes) -> bytes:
        assert b"<inutNFe" in corpo, "só a inutilização real chega à rede"
        return responder(corpo)

    montada.resposta = so_a_inutilizacao
    return montada


async def _com_chave_adicional(tenant: dict[str, Any]) -> tuple[uuid.UUID, dict[str, str]]:
    async with obter_sessionmaker()() as sessao:
        chave, valor = await chaves.criar(
            sessao,
            uuid.UUID(tenant["tenant"]["id"]),
            nome="loja",
            escopos=["leitura", "emissao"],
            expira_em=None,
            ator="teste",
        )
        await sessao.commit()
        return chave.id, {"X-API-Key": valor}


async def _consultar(cliente: Any, doc: Emitido, cabecalho: dict[str, str]) -> Any:
    return await cliente.get(
        f"/v1/{doc.modelo}/{doc.chave}/situacao", params={"uf": "GO"}, headers=cabecalho
    )


async def _cancelar(cliente: Any, doc: Emitido, cabecalho: dict[str, str]) -> Any:
    rota = "cancelar" if doc.modelo == "nfe" else "cancelamento"
    return await cliente.post(
        f"/v1/{doc.modelo}/{doc.chave}/{rota}",
        json={"justificativa": "Cancelamento da nota de teste"},
        headers=cabecalho,
    )


async def _baixar(cliente: Any, doc: Emitido, cabecalho: dict[str, str]) -> Any:
    """A `/v1` só tem impresso da NF-e; o da NFC-e sai pelo `/v2`."""
    rota = f"/v1/nfe/{doc.chave}/danfe"
    if doc.modelo == "nfce":
        rota = f"/v2/nfce/documentos/{doc.referencia}/pdf"
    return await cliente.get(rota, headers=cabecalho)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_a_chave_revogada_durante_o_cancelamento_da_nota_simulada(
    cliente, sessao_db, tenant_pronto, rede, monkeypatch, modelo
) -> None:
    """O evento que já estava com o simulador é gravado; o pedido seguinte com a chave morta não passa da entrada, nem diz de
    que ambiente é a nota. Nada vai à rede."""
    doc = await emitir_simulado(modelo, cliente, sessao_db, tenant_pronto)
    chave_id, cabecalho = await _com_chave_adicional(tenant_pronto)
    consulta = await _consultar(cliente, doc, cabecalho)
    assert (consulta.status_code, consulta.json()["codigo"]) == (409, "DOCUMENTO_DE_SIMULACAO")
    assert consulta.json()["simulada"] is True
    baixada = await _baixar(cliente, doc, cabecalho)
    assert baixada.status_code == 200, baixada.text

    class CaiNoMeio(documento_simulado.SefazSimulada):
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            async with obter_sessionmaker()() as sessao:
                empresa = uuid.UUID(tenant_pronto["tenant"]["id"])
                await chaves.revogar(sessao, empresa, chave_id, ator="teste")
                await sessao.commit()
            return await super().enviar(url=url, corpo=corpo, timeout_s=timeout_s)

    monkeypatch.setattr(documento_simulado, "SefazSimulada", CaiNoMeio)
    feita = await _cancelar(cliente, doc, cabecalho)
    assert feita.status_code in (200, 201), feita.text
    assert feita.json()["simulada"] is True and "SIMULACAO:" in feita.text
    (evento,) = await sessao_db.scalars(select(NfeEvento))
    assert evento.cstat == "135"

    for pedir in (_consultar, _baixar, _cancelar):
        recusa = await pedir(cliente, doc, cabecalho)
        assert recusa.status_code == 401, recusa.text
        assert "simulada" not in recusa.json()
    # A principal continua valendo e vê a nota cancelada.
    lida = await cliente.get(
        f"/v2/{modelo}/documentos/{doc.referencia}", headers=tenant_pronto["cabecalho"]
    )
    assert lida.status_code == 200, lida.text
    assert (await _baixar(cliente, doc, tenant_pronto["cabecalho"])).status_code == 200
    assert rede.envios == []


async def _faixa(cliente: Any, tenant: dict[str, Any], ambiente: str, inicio: int, fim: int) -> Any:
    corpo = _pedido_inut(ambiente, serie=SERIE, numero_inicial=inicio, numero_final=fim)
    return await _inutilizar(cliente, tenant, corpo)


async def test_a_faixa_simulada_nao_muda_a_nota_simulada_nem_responde_pela_real(
    cliente, sessao_db, tenant_pronto, rede
) -> None:
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto, serie=SERIE)
    numero = int(doc.chave[25:34])
    simulada = await _faixa(cliente, tenant_pronto, "simulacao", numero + 1, numero + 2)
    assert simulada.json()["estado"] == "homologada", simulada.text
    assert rede.envios == []

    cabecalho = tenant_pronto["cabecalho"]
    assert (await _consultar(cliente, doc, cabecalho)).json()["codigo"] == "DOCUMENTO_DE_SIMULACAO"
    assert (await _cancelar(cliente, doc, cabecalho)).json()["simulada"] is True
    baixada = await _baixar(cliente, doc, cabecalho)
    assert baixada.status_code == 200, baixada.text
    assert rede.envios == []

    # A mesma faixa pela /v1 é a real: a simulada não responde por ela, e o pedido vai à SEFAZ.
    real = await cliente.post(
        "/v1/nfe/inutilizacao",
        json={
            "uf": "GO",
            "ano": "26",
            "modelo": "55",
            "serie": str(SERIE),
            "numero_inicial": numero + 1,
            "numero_final": numero + 2,
            "justificativa": JUSTIFICATIVA,
        },
        headers=cabecalho,
    )
    assert real.status_code == 200 and "simulada" not in real.json(), real.text
    ((_, corpo),) = rede.envios
    assert ler_assunto(corpo) is None
    faixas = await sessao_db.scalars(select(NfeInutilizacao.simulada))
    assert sorted(faixas) == [False, True]


async def test_a_contingencia_simulada_pela_v1_nao_vai_a_rede_nem_e_trocada_por_real(
    cliente, sessao_db, tenant_pronto, rede
) -> None:
    """O EPEC e a transmissão da nota simulada pela `/v1`; depois, a nota de homologação que tenta entrar no lugar dela."""
    doc = await emitir_simulado(
        "nfe", cliente, sessao_db, tenant_pronto, serie=SERIE, tpEmis="4", **ENTRADA
    )
    cabecalho = tenant_pronto["cabecalho"]
    for acao in ("epec", "transmitir"):
        feita = await cliente.post(f"/v1/contingencia/{doc.chave}/{acao}", headers=cabecalho)
        assert feita.status_code == 200, feita.text
        dados = feita.json().get("contingencia", feita.json())
        assert dados["simulada"] is True, feita.text
    assert dados["status"] == "autorizada", feita.text
    assert rede.envios == []

    rejeitada = await emitir_simulado(
        "nfe", cliente, sessao_db, tenant_pronto, serie=SERIE, cenario_simulacao="rejeitar"
    )
    corpo = pedido(
        ambiente="homologacao",
        serie=SERIE,
        referencia=referencia(),
        substitui_referencia=rejeitada.referencia,
    )
    recusa = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": corpo["referencia"]},
    )
    assert (recusa.status_code, recusa.json()["codigo"]) == (422, "PEDIDO_INVALIDO"), recusa.text
    assert rede.envios == []
    ambientes = await sessao_db.scalars(select(DocumentoV2.ambiente))
    assert set(ambientes) == {"simulacao"}
