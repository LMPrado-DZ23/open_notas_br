"""A ação sobre a NFS-e de simulação não sai pelo cliente da SEFIN nem pelo webservice do município (ONB-070).

`Sefin` entra no lugar do cliente real que `app.nfse.factory` monta, e `Rede` no do transporte com o certificado: as
dependências das rotas são as de produção.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.api.v1 import emissoes
from app.core.config import Settings, get_settings
from app.db.models.invoice import Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from app.nfse import servico
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.simulador import MunicipioSimulado
from app.nfse.adapter import SefinMockAdapter
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import select

from tests import test_contrato_v2_nfse as nacional
from tests import test_nfse_municipal_v2 as municipal
from tests.apoio_emissao_municipal import registrar_municipio, remover_municipio
from tests.documentos_simulados import instalar_rede
from tests.test_contrato_v2_nfse import tenant
from tests.test_integracoes import cabecalho, pronto

__all__ = ["pronto", "tenant"]

CANCELAR = {"c_motivo": "1", "x_motivo": "Servico nao foi prestado ao tomador"}
EM_FORTALEZA = {
    "ambiente": "simulacao",
    "documento__cLocEmi": municipal.FORTALEZA,
    "documento__serv__locPrest__cLocPrestacao": municipal.FORTALEZA,
}
SUBSTITUIR = {"valor": "10.00", "descricao": "Servico refeito", "codigo_cancelamento": "1"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
def sefin(app_teste, pronto, monkeypatch) -> list[Any]:
    """Cada cliente real montado; a configuração é a de quem fala com a SEFIN de verdade."""
    montados: list[Any] = []

    class Real(SefinMockAdapter):
        def __init__(self, ambiente: Any, *_: Any, **__: Any) -> None:
            super().__init__(ambiente)
            montados.append(self)

    monkeypatch.setattr("app.nfse.factory.SefinNacionalClient", Real)
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="nacional", simulacao_fiscal_habilitada=True
    )
    return montados


async def _fatura(sessao, referencia: str) -> Invoice:
    sessao.expire_all()
    fatura = await sessao.scalar(
        select(Invoice).where(Invoice.idempotency_key.endswith(f":{referencia}"))
    )
    assert fatura is not None
    return fatura


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
@pytest.mark.parametrize("rota", ["cancelamento", "eventos"])
async def test_onb_070_a_v1_nao_leva_a_nota_nacional_simulada_a_sefin(
    rota, ambiente, cliente, pronto, sefin, sessao_db
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente=ambiente)
    sefin.clear()
    fatura = await _fatura(sessao_db, doc["referencia"])
    corpo = CANCELAR if rota == "cancelamento" else {"codigo": "202201", "campos": {}}
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/{rota}", json=corpo, headers=cabecalho(pronto)
    )
    assert resposta.status_code in (200, 201), resposta.text
    assert len(sefin) == (0 if ambiente == "simulacao" else 1)


async def _sem_desfecho(cliente, quem, sessao, monkeypatch, ambiente: str) -> Invoice:
    """A nota em `PROCESSANDO`: a resposta da emissão se perdeu, e a tentativa já venceu."""

    def cai(*_: Any) -> Any:
        raise nacional._ambiguo()

    pedido = nacional.pedido(ambiente=ambiente)
    with monkeypatch.context() as troca:
        troca.setattr(SefinMockAdapter, "emitir", cai)
        await nacional.emitir(cliente, quem, pedido)
    await nacional._envelhecer()
    return await _fatura(sessao, pedido["referencia"])


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
@pytest.mark.parametrize("por", ["rota", "worker"])
async def test_onb_070_a_reconciliacao_da_nota_simulada_nao_pergunta_a_sefin(
    por, ambiente, cliente, pronto, sefin, sessao_db, monkeypatch
) -> None:
    fatura = await _sem_desfecho(cliente, pronto, sessao_db, monkeypatch, ambiente)
    sefin.clear()
    if por == "rota":
        resposta = await cliente.post(
            f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(pronto)
        )
        assert resposta.status_code == 200, resposta.text
    else:
        await servico.reconciliar_pendentes(
            sessao_db,
            settings=Settings(environment="test", nfse_adapter="nacional"),
            idade_min=5,
        )
    assert len(sefin) == (0 if ambiente == "simulacao" else 1)
    # O simulador não guarda estado: a nota continua sem desfecho, como na reconsulta do `/v2`.
    assert (await _fatura(sessao_db, str(fatura.idempotency_key).split(":")[-1])).status == (
        "processing"
    )


async def test_onb_070_a_v1_nao_troca_nota_simulada_por_real(
    cliente, pronto, sefin, sessao_db
) -> None:
    """A substituta nasceria sem o registro que diz que é simulação: a troca é pela rota que emitiu."""
    doc = await nacional.autorizada(cliente, pronto, ambiente="simulacao")
    sefin.clear()
    fatura = await _fatura(sessao_db, doc["referencia"])
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/substituicao",
        json={**SUBSTITUIR, "codigo_cancelamento": "99", "motivo": CANCELAR["x_motivo"]},
        headers={**cabecalho(pronto), "Idempotency-Key": "substituicao-0001"},
    )
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_DE_SIMULACAO"
    assert (
        f"/v2/nfse-nacional/documentos/{doc['referencia']}/substituicao"
        in (resposta.json()["proxima_acao"])
    )
    assert sefin == []
    assert len((await sessao_db.scalars(select(Invoice))).all()) == 1


@pytest.fixture
async def prestador(cliente, sessao_db, app_teste, monkeypatch):
    """Município real na UF (o simulador a escreve na nota), com o endereço fictício do registro."""
    quem = await municipal._tenant(cliente, sessao_db, municipal.FORTALEZA)
    await registrar_municipio(sessao_db, municipal.FORTALEZA)
    app_teste.dependency_overrides.pop(emissoes.obter_transporte_municipal, None)
    yield quem, instalar_rede(app_teste, monkeypatch)
    await remover_municipio(sessao_db, municipal.FORTALEZA)


@pytest.mark.parametrize("rota", ["cancelamento", "substituicao"])
async def test_onb_070_a_v1_nao_leva_a_nota_municipal_simulada_a_prefeitura(
    rota, cliente, prestador, sessao_db
) -> None:
    quem, rede = prestador
    doc = await municipal.autorizada(cliente, quem, **EM_FORTALEZA)
    fatura = await _fatura(sessao_db, doc["referencia"])
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/{rota}",
        json={**CANCELAR, "c_motivo": "2"} if rota == "cancelamento" else SUBSTITUIR,
        headers={"X-API-Key": quem["api_key"], "Idempotency-Key": "municipal-0001"},
    )
    assert resposta.status_code == (200 if rota == "cancelamento" else 409), resposta.text
    assert rede.envios == []


@pytest.mark.parametrize("caminho", ["reconciliar", "lote"])
async def test_onb_070_a_nota_municipal_simulada_sem_resposta_e_perguntada_ao_simulador(
    caminho, cliente, prestador, sessao_db, monkeypatch
) -> None:
    quem, rede = prestador

    async def cai(*_: Any, **__: Any) -> bytes:
        raise ErroTransporteAbrasf("queda")

    pedido, rota = municipal.corpo(**EM_FORTALEZA), municipal.BASE
    if caminho == "lote":
        pedido, rota = (
            municipal.lote(pedido, ambiente="simulacao", sincrono=True),
            municipal.LOTES,
        )
    with monkeypatch.context() as troca:
        troca.setattr(MunicipioSimulado, "enviar", cai)
        await municipal.emitir(cliente, quem, pedido, rota)
    await nacional._envelhecer()
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    lote_id = await sessao_db.scalar(select(NfseLoteMunicipal.id))
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/reconciliar"
        if caminho == "reconciliar"
        else f"/v1/nfse/lotes-rps/{lote_id}/consultar",
        headers={"X-API-Key": quem["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    assert rede.envios == []


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_o_impresso_da_nota_simulada_nao_e_pedido_ao_adn(
    ambiente, cliente, pronto, sefin, sessao_db, app_teste
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente=ambiente)
    sefin.clear()
    fatura = await _fatura(sessao_db, doc["referencia"])
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test",
        nfse_adapter="nacional",
        nfse_danfse_base_url_homologacao="https://adn.producaorestrita.nfse.gov.br/base-de-teste",
    )
    resposta = await cliente.get(f"/v1/emissoes/{fatura.id}/danfse", headers=cabecalho(pronto))
    assert resposta.status_code == 200, resposta.text
    assert len(sefin) == (0 if ambiente == "simulacao" else 1)
