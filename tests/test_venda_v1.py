"""Uma venda, uma nota, e as rotas da v1.

A v1 não tem identificador de venda: nenhum corpo dela diz qual tentativa outra emissão substitui, e duas emissões com
chaves diferentes são dois pedidos. O que ela não pode é mandar ao autorizador um documento **do `/v2`** sem a conferência
da venda dele. Aqui: o que cada rota da v1 alcança do que o `/v2` gravou, e a conferência onde ela alcança. Nada sai da
máquina."""

from __future__ import annotations

from typing import Any

import pytest
from app.contrato_v2 import venda
from app.core import resiliencia
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select

from tests import contrato_v2_transportes_comum as transportes
from tests.idempotencia_comum import com_chave
from tests.test_transportes_repeticao import ROTAS
from tests.test_venda_transportes import _nao_consta
from tests.venda_comum import PEDIDOS, Venda, barrada, registro_de


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await transportes.preparar(sessao_db, transporte_falso)


@pytest.fixture(params=transportes.MODELOS)
def modelo(request) -> str:
    return request.param


async def _documento(referencia: str) -> FiscalDocument:
    registro = await registro_de(referencia)
    assert registro is not None
    async with obter_sessionmaker()() as outra:
        return await outra.get_one(FiscalDocument, registro.fiscal_document_id)


async def _pela_v1(cliente, tenant, modelo: str, referencia: str):
    """O documento que o `/v2` numerou, transmitido de novo pela rota da v1, com a mesma chave de acesso."""
    documento = await _documento(referencia)
    rota = ROTAS[transportes.DA_V1[modelo]]
    corpo = {
        **rota.corpo(),
        "ambiente": "homologacao",
        "numero": int(documento.numero),
        "chave": documento.chave,
    }
    return await cliente.post(rota.caminho, json=corpo, headers=com_chave(tenant["cabecalho"]))


async def test_o_reenvio_pela_v1_nao_da_a_segunda_nota(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    a = await _nao_consta(cliente, tenant_pronto, sefaz, modelo, processa=True)
    b = (await transportes.autorizado(cliente, tenant_pronto, modelo, substitui_referencia=a))[
        "referencia"
    ]
    antes = await _documento(a)
    envios = sefaz.envios["documento"]
    barrada(await _pela_v1(cliente, tenant_pronto, modelo, a), b)
    assert sefaz.envios["documento"] == envios
    depois = await _documento(a)
    assert (depois.codigo_status, depois.mensagem_status, depois.xml_assinado) == (
        antes.codigo_status,
        antes.mensagem_status,
        antes.xml_assinado,
    ), "a barrada volta ao que era"
    assert depois.codigo_status == "217"


async def test_o_reenvio_pela_v1_na_rede_barra_a_substituta(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A é o 217 e B, que a substitui, foi rejeitada. Com A de novo na rede, pela v1, nem A nem B têm substituta."""
    a = await _nao_consta(cliente, tenant_pronto, sefaz, modelo, processa=True)
    sefaz.cstat = "203"
    b = transportes.pedido(modelo, substitui_referencia=a)
    recusada = await transportes.emitir(cliente, tenant_pronto, modelo, b)
    assert recusada.json()["estado"] == "rejeitado", recusada.text
    sefaz.cstat = "100"

    async def substituir(anterior: str):
        corpo = transportes.pedido(modelo, substitui_referencia=anterior)
        return await transportes.emitir(cliente, tenant_pronto, modelo, corpo)

    visto: list[Any] = []

    async def substitutas() -> None:
        sefaz.durante = None
        visto.extend([await substituir(b["referencia"]), await substituir(a)])

    sefaz.durante = substitutas
    envios = sefaz.envios["documento"]
    enviada = await _pela_v1(cliente, tenant_pronto, modelo, a)
    assert enviada.status_code == 200, enviada.text
    barrada(visto[0], a)
    assert venda.REENVIADA_SEM_DESFECHO in visto[0].json()["detail"]
    assert visto[1].json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", visto[1].text
    barrada(await substituir(b["referencia"]), a)
    assert sefaz.envios["documento"] == envios + 1


async def test_o_reenvio_pela_v1_sai_quando_a_venda_nao_tem_outra(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A irmã rejeitada não barra, e o documento da própria v1, que não tem venda, segue como sempre."""
    a = await _nao_consta(cliente, tenant_pronto, sefaz, modelo, processa=True)
    sefaz.cstat = "203"
    corpo = transportes.pedido(modelo, substitui_referencia=a)
    recusada = await transportes.emitir(cliente, tenant_pronto, modelo, corpo)
    assert recusada.json()["estado"] == "rejeitado", recusada.text
    sefaz.cstat = "100"
    enviada = await _pela_v1(cliente, tenant_pronto, modelo, a)
    assert enviada.status_code == 200, enviada.text
    assert (await _documento(a)).xml_autorizado


def _propriedades(esquema: Any, definicoes: dict[str, Any], vistos: set[str]) -> set[str]:
    """Todo nome de campo alcançável a partir do esquema de um corpo."""
    if isinstance(esquema, list):
        return {nome for item in esquema for nome in _propriedades(item, definicoes, vistos)}
    if not isinstance(esquema, dict):
        return set()
    nomes = set(esquema.get("properties", {}))
    referencia = esquema.get("$ref")
    if isinstance(referencia, str) and referencia not in vistos:
        vistos.add(referencia)
        nomes |= _propriedades(definicoes[referencia.rsplit("/", 1)[1]], definicoes, vistos)
    for valor in esquema.values():
        nomes |= _propriedades(valor, definicoes, vistos)
    return nomes


def test_nenhum_corpo_da_v1_identifica_a_venda() -> None:
    from app.main import app

    documento = app.openapi()
    definicoes = documento["components"]["schemas"]
    com_venda: dict[str, set[str]] = {"/v1": set(), "/v2": set()}
    for caminho, operacoes in documento["paths"].items():
        corpo = operacoes.get("post", {}).get("requestBody")
        if corpo and "substitui_referencia" in _propriedades(corpo, definicoes, set()):
            com_venda[caminho[:3]].add(caminho)
    assert com_venda["/v1"] == set()
    assert len(com_venda["/v2"]) >= 15, "o conferente enxerga o campo no `/v2`"


@pytest.mark.parametrize("modelo", [m for m in PEDIDOS if m not in transportes.MODELOS])
async def test_a_v1_nao_alcanca_o_documento_do_v2(
    modelo, cliente, tenant_pronto, transporte_falso
) -> None:
    """A v1 destes modelos acha o próprio documento pela fatura da `Idempotency-Key`; o do `/v2` não tem fatura, e por isso
    nenhuma rota de emissão da v1 o devolve nem o reenvia."""
    referencia = await Venda(cliente, tenant_pronto, modelo).rejeitada()
    assert (await _documento(referencia)).invoice_id is None
    async with obter_sessionmaker()() as outra:
        assert await outra.scalar(select(func.count()).select_from(Invoice)) == 0
