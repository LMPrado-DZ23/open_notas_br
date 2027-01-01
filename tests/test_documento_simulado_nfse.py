"""A ação sobre a NFS-e de simulação não sai pelo cliente da SEFIN nem pelo webservice do município (ONB-070).

`Sefin` entra no lugar do cliente real que `app.nfse.factory` monta, e `Rede` no do transporte com o certificado: as
dependências das rotas são as de produção.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from app.api.v1 import emissoes
from app.core.config import Settings, get_settings
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.nfse import servico, simulada
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.simulador import MunicipioSimulado
from app.nfse.adapter import SefinMockAdapter
from app.nfse.injecao import MODELO_NFSE, OPERACAO_CANCELAMENTO, UF_NACIONAL
from app.nfse.resiliencia import chave_sefaz, registro_padrao
from app.nfse.schemas import EmissaoIn
from app.webhooks import service as webhooks
from sqlalchemy import select

from tests import test_contrato_v2_nfse as nacional
from tests import test_contrato_v2_nfse_conteudo as conteudo
from tests import test_nfse_municipal_v2 as municipal
from tests.apoio_emissao_municipal import registrar_municipio, remover_municipio
from tests.documentos_simulados import instalar_rede
from tests.nfe_comum import tenant_com_escopo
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
    assert resposta.json().get("simulada", False) is (ambiente == "simulacao")
    lida = await cliente.get(f"/v1/emissoes/{fatura.id}", headers=cabecalho(pronto))
    (na_lista,) = (await cliente.get("/v1/emissoes", headers=cabecalho(pronto))).json()
    for dados in (lida.json(), na_lista):
        assert dados.get("simulada", False) is (ambiente == "simulacao")


async def _sem_desfecho(cliente, quem, sessao, monkeypatch, pedido: dict[str, Any]) -> Invoice:
    """A nota em `PROCESSANDO`: a resposta da emissão se perdeu, e a tentativa já venceu."""

    def cai(*_: Any) -> Any:
        raise nacional._ambiguo()

    with monkeypatch.context() as troca:
        troca.setattr(SefinMockAdapter, "emitir", cai)
        await nacional.emitir(cliente, quem, pedido)
    await nacional._envelhecer()
    return await _fatura(sessao, pedido["referencia"])


async def _repetir(sessao, fatura: Invoice) -> None:
    """A emissão repetida pelo serviço: pergunta pela tentativa anterior e reenvia o mesmo XML."""
    dono = await sessao.get(Tenant, fatura.tenant_id)
    documento = await servico.emitir(
        sessao, dono, fatura, settings=Settings(environment="test", nfse_adapter="nacional")
    )
    assert documento.chave


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
@pytest.mark.parametrize("por", ["rota", "worker"])
async def test_onb_070_a_reconciliacao_da_nota_simulada_nao_pergunta_a_sefin(
    por, ambiente, cliente, pronto, sefin, sessao_db, monkeypatch
) -> None:
    fatura = await _sem_desfecho(
        cliente, pronto, sessao_db, monkeypatch, nacional.pedido(ambiente=ambiente)
    )
    sefin.clear()
    if por == "rota":
        resposta = await cliente.post(
            f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(pronto)
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json().get("simulada", False) is (ambiente == "simulacao")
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


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_a_repeticao_sem_desfecho_segue_a_natureza_da_nota(
    ambiente, cliente, pronto, sefin, sessao_db, monkeypatch
) -> None:
    pedido = nacional.pedido(ambiente=ambiente)
    fatura = await _sem_desfecho(cliente, pronto, sessao_db, monkeypatch, pedido)
    sefin.clear()
    await _repetir(sessao_db, fatura)
    assert len(sefin) == (0 if ambiente == "simulacao" else 1)


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_a_substituicao_do_v2_segue_a_natureza_da_nota(
    ambiente, cliente, pronto, sefin
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente=ambiente)
    sefin.clear()
    trocada = await conteudo.substituir(
        cliente, pronto, doc["referencia"], conteudo.substituta(emitente__regTrib=REGIME)
    )
    assert (trocada.status_code, trocada.json()["ambiente"]) == (201, ambiente), trocada.text
    assert len(sefin) == (0 if ambiente == "simulacao" else 1)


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
    assert resposta.json()["simulada"] is True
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
    assert resposta.json()["simulada"] is True
    assert rede.envios == []


@pytest.mark.parametrize("caminho", ["reconciliar", "lote", "repeticao"])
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
    if caminho == "repeticao":
        await _repetir(sessao_db, fatura)
        assert rede.envios == []
        return
    lote_id = await sessao_db.scalar(select(NfseLoteMunicipal.id))
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/reconciliar"
        if caminho == "reconciliar"
        else f"/v1/nfse/lotes-rps/{lote_id}/consultar",
        headers={"X-API-Key": quem["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["simulada"] is True
    assert all(item["simulada"] is True for item in resposta.json().get("itens", []))
    assert rede.envios == []


async def test_onb_070_a_resposta_do_municipio_simulado_nao_conta_no_circuito_real(
    cliente, prestador, sessao_db
) -> None:
    quem, _ = prestador
    doc = await municipal.autorizada(cliente, quem, **EM_FORTALEZA)
    fatura = await _fatura(sessao_db, doc["referencia"])
    chave = chave_sefaz(
        UF_NACIONAL, OPERACAO_CANCELAMENTO, ambiente=fatura.ambiente, modelo=MODELO_NFSE
    )
    # Uma falha a menos que o limite: se a resposta do simulador zerasse a conta, a próxima não abriria o circuito.
    circuito = registro_padrao.obter(chave)
    for _ in range(circuito.limite_falhas - 1):
        circuito.registrar_falha()
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/cancelamento",
        json={**CANCELAR, "c_motivo": "2"},
        headers={"X-API-Key": quem["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    assert circuito.permite()
    circuito.registrar_falha()
    assert not circuito.permite()


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_o_adaptador_recebido_nao_atende_a_nota_simulada(
    ambiente, cliente, pronto, sefin, sessao_db
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente=ambiente)
    fatura = await _fatura(sessao_db, doc["referencia"])
    recebido: Any = object()
    dado: Any = await simulada.adapter_da_nota(sessao_db, fatura, recebido)
    assert (dado is recebido) is (ambiente == "homologacao")
    assert (type(dado) is SefinMockAdapter) is (ambiente == "simulacao")


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_o_aviso_da_nota_diz_se_e_simulacao(
    ambiente, cliente, pronto, sefin, sessao_db
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente=ambiente)
    fatura = await _fatura(sessao_db, doc["referencia"])
    empresa = (await sessao_db.scalars(select(Tenant).where(Tenant.id == fatura.tenant_id))).one()
    empresa.webhook_url = "https://cliente.invalido/aviso"
    corpo = {"invoice_id": str(fatura.id), "substituta_invoice_id": "outra"}
    await webhooks.enfileirar(sessao_db, empresa, tipo_evento="nfse.substituida", payload=corpo)
    aviso = await sessao_db.scalar(
        select(WebhookDelivery.payload).where(WebhookDelivery.tipo_evento == "nfse.substituida")
    )
    assert aviso == ({**corpo, "simulada": True} if ambiente == "simulacao" else corpo)


# ---------------------------------------------------------------------------- a chave que liga a nota ao registro

REGIME = {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}
DO_V2 = "v2:nfse-nacional:7c9e6679742540de944be07fc1f90ae7"


async def _emitir_v1(cliente, quem, chave: str) -> Any:
    return await cliente.post(
        "/v1/emissoes",
        json={"valor": "10.00", "descricao": "Servico de teste"},
        headers={**cabecalho(quem), "Idempotency-Key": chave},
    )


async def test_onb_070_a_v1_recusa_chave_nova_com_o_comeco_das_do_v2(
    cliente, pronto, sefin, sessao_db
) -> None:
    """O registro acha a fatura pela chave: aceita, a nota real do cliente responderia pela simulação de outro pedido."""
    original = await _emitir_v1(cliente, pronto, "nota-real-0001")
    assert original.status_code == 201, original.text
    sefin.clear()
    pelo_corpo = await cliente.post(
        "/v1/emissoes",
        json={"valor": "10.00", "descricao": "Servico", "idempotency_key": DO_V2},
        headers=cabecalho(pronto),
    )
    troca = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json=SUBSTITUIR,
        headers={**cabecalho(pronto), "Idempotency-Key": DO_V2},
    )
    lote = await cliente.post(
        "/v1/nfse/lotes-rps",
        json={"itens": [{"valor": "10.00", "descricao": "Servico"}]},
        headers={**cabecalho(pronto), "Idempotency-Key": DO_V2},
    )
    for resposta in (await _emitir_v1(cliente, pronto, DO_V2), pelo_corpo, troca, lote):
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert resposta.json()["proxima_acao"] == "use outra Idempotency-Key para este pedido"
    assert sefin == []
    assert len((await sessao_db.scalars(select(Invoice))).all()) == 1


async def test_onb_070_a_chave_gravada_antes_da_regra_continua_repetindo(
    cliente, pronto, sefin, sessao_db
) -> None:
    primeira = await _emitir_v1(cliente, pronto, "nota-real-0001")
    fatura = await sessao_db.get(Invoice, uuid.UUID(primeira.json()["invoice_id"]))
    fatura.idempotency_key = DO_V2
    await sessao_db.commit()
    sefin.clear()
    repetida = await _emitir_v1(cliente, pronto, DO_V2)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json() == {
        **primeira.json(),
        "idempotency_key": DO_V2,
        "ja_existia": True,
    }
    assert sefin == []

    # E o `/v2` não a toma como dele: o registro nasceria dizendo a natureza da nota de outro pedido.
    referencia = DO_V2.removeprefix("v2:nfse-nacional:")
    nova = await nacional.emitir(
        cliente, pronto, nacional.pedido(referencia=referencia, ambiente="simulacao")
    )
    assert (nova.status_code, nova.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO"), nova.text
    doc = await nacional.autorizada(cliente, pronto, ambiente="simulacao")
    trocada = await conteudo.substituir(
        cliente,
        pronto,
        doc["referencia"],
        conteudo.substituta(referencia=referencia, emitente__regTrib=REGIME),
    )
    assert (trocada.status_code, trocada.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO"), (
        trocada.text
    )
    sessao_db.expire_all()
    registros = await sessao_db.scalars(select(DocumentoV2.referencia))
    assert registros.all() == [doc["referencia"]]


async def test_onb_070_a_referencia_de_outra_empresa_nao_ocupa_a_desta(
    cliente, pronto, sefin, sessao_db
) -> None:
    outra = (await tenant_com_escopo(cliente))["tenant"]["id"]
    sessao_db.add(
        Invoice(
            tenant_id=uuid.UUID(outra),
            idempotency_key=DO_V2,
            valor_servico=Decimal("10.00"),
            descricao_servico="Servico de teste",
        )
    )
    await sessao_db.commit()
    referencia = DO_V2.removeprefix("v2:nfse-nacional:")
    doc = await nacional.autorizada(cliente, pronto, referencia=referencia, ambiente="simulacao")
    assert doc["referencia"] == referencia


async def test_onb_070_a_repeticao_pela_chave_do_v2_diz_que_a_nota_e_de_simulacao(
    cliente, pronto, sefin, sessao_db
) -> None:
    doc = await nacional.autorizada(cliente, pronto, ambiente="simulacao")
    fatura = await _fatura(sessao_db, doc["referencia"])
    corpo = {"valor": "10.00", "descricao": "Servico de teste"}
    fatura.payload = {k: v for k, v in EmissaoIn(**corpo).model_dump(mode="json").items() if v}
    chave = fatura.idempotency_key
    await sessao_db.commit()
    repetida = await _emitir_v1(cliente, pronto, chave)
    assert repetida.status_code == 200, repetida.text
    assert (repetida.json()["ja_existia"], repetida.json()["simulada"]) == (True, True)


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
