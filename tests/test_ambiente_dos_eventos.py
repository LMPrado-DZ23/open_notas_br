"""Ambiente fiscal → `tpAmb`: uma fonte só (`app.core.ambiente.tp_amb`), e o XML e o endpoint concordam.

O defeito que fechou este teste estava no evento de NF-e (cancelamento/CC-e): o `tpAmb` saía sempre `2`, mesmo
para documento de produção mandado ao endpoint de produção (`tests/test_nfe_eventos_transmissao.py`,
`TestAmbienteDoEvento`). Aqui se varre o mesmo erro nos outros serviços do lote — manifestação, eventos RTC e
inutilização mandam, para cada ambiente, o `tpAmb` dele **ao** endpoint dele; o evento de CT-e escolhe o endpoint
pelo mesmo mapeamento.
"""

from __future__ import annotations

import pytest
from app.core.ambiente import tp_amb
from app.db.models.enums import AmbienteFiscal
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree

from tests.nfe_comum import habilitar_producao

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"
URL = {"1": "https://producao.sefaz.invalida/ws", "2": "https://homologacao.sefaz.invalida/ws"}


def test_tp_amb_e_o_codigo_do_leiaute() -> None:
    assert tp_amb(AmbienteFiscal.PRODUCAO) == "1"
    assert tp_amb(AmbienteFiscal.HOMOLOGACAO) == "2"
    assert tp_amb("producao") == "1"
    assert tp_amb("homologacao") == "2"


@pytest.mark.parametrize("valor", ["1", "2", "simulacao", ""])
def test_tp_amb_recusa_o_que_nao_e_nome_de_ambiente(valor: str) -> None:
    """Código no lugar do nome (o erro que dava sempre 2) é erro, nunca homologação por omissão."""
    with pytest.raises(ValueError):
        tp_amb(valor)


async def _endpoints(
    sessao_db, servico: ServicoSefaz, *, modelo: str = "55", uf: str = "GO"
) -> None:
    """Uma linha por ambiente, com URL distinta: o teste vê para qual o pedido foi."""
    from sqlalchemy import delete

    await sessao_db.execute(
        delete(WebserviceSefaz).where(WebserviceSefaz.servico == servico, WebserviceSefaz.uf == uf)
    )
    for ambiente, url in URL.items():
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf=uf,
                ambiente=ambiente,
                servico=servico,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


def _capturar(app_teste, dependencia, resposta: bytes) -> list[tuple[str, bytes]]:
    enviados: list[tuple[str, bytes]] = []

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append((url, corpo))
            return resposta

    app_teste.dependency_overrides[dependencia] = lambda: Duble()
    return enviados


def _tp_amb_enviado(corpo: bytes, elemento: str) -> str | None:
    no = etree.fromstring(corpo).find(f".//{{{NS}}}{elemento}")
    assert no is not None, elemento
    return no.findtext(f"{{{NS}}}tpAmb")


@pytest.mark.parametrize("ambiente", ["1", "2"])
async def test_manifestacao_vai_ao_endpoint_do_ambiente_com_o_tp_amb_dele(
    ambiente, cliente, app_teste, sessao_db, tenant_pronto
) -> None:
    from app.api.v1 import nfe_manifestacao

    from tests.test_nfe_manifestacao_rota import retorno_evento

    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
    # Manifestação (`cOrgao` 90): o endpoint é o do Ambiente Nacional, não o da UF da chave (GO).
    await _endpoints(sessao_db, ServicoSefaz.NFE_RECEPCAO_EVENTO, uf="AN")
    enviados = _capturar(app_teste, nfe_manifestacao.obter_transporte, retorno_evento())
    try:
        await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210", "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_manifestacao.obter_transporte, None)
    (url, corpo), *_ = enviados
    assert url == URL[ambiente]
    assert _tp_amb_enviado(corpo, "infEvento") == ambiente


@pytest.mark.parametrize("ambiente", ["1", "2"])
async def test_evento_rtc_vai_ao_endpoint_do_ambiente_com_o_tp_amb_dele(
    ambiente, cliente, app_teste, sessao_db, tenant_pronto
) -> None:
    from app.api.v1 import nfe_eventos_rtc

    from tests.eventos_rtc_comum import URL_SVRS, endpoints_svrs, retorno_evento

    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
    # NT 2026.011, 2.1: o evento da reforma vai à SVRS (linha com autorizador SVRS), não à UF da chave (GO).
    await _endpoints(sessao_db, ServicoSefaz.NFE_RECEPCAO_EVENTO)
    await endpoints_svrs(sessao_db)
    enviados = _capturar(app_teste, nfe_eventos_rtc.obter_transporte, retorno_evento())
    try:
        await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            # 112150: o 112110 só existe em produção a partir de 2028 (NT 2026.011, P01-01, 1354).
            json={"tipo": "112150", "data_previsao_entrega": "2027-02-01", "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)
    (url, corpo), *_ = enviados
    assert url == URL_SVRS[ambiente]
    assert _tp_amb_enviado(corpo, "infEvento") == ambiente


@pytest.mark.parametrize(("ambiente", "codigo"), [("producao", "1"), ("homologacao", "2")])
async def test_inutilizacao_vai_ao_endpoint_do_ambiente_com_o_tp_amb_dele(
    ambiente, codigo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_nfe_inutilizacao_rota import _corpo, _retorno

    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
    await _endpoints(sessao_db, ServicoSefaz.NFE_INUTILIZACAO)
    enviados: list[tuple[str, bytes]] = []

    async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append((url, corpo))
        return _retorno()

    transporte_falso["impl"] = capturar
    await cliente.post(
        "/v1/nfe/inutilizacao",
        json=_corpo(ambiente=ambiente),
        headers=tenant_pronto["cabecalho"],
    )
    (url, corpo), *_ = enviados
    assert url == URL[codigo]
    assert _tp_amb_enviado(corpo, "infInut") == codigo


@pytest.mark.parametrize(
    ("ambiente", "codigo"), [(AmbienteFiscal.PRODUCAO, "1"), (AmbienteFiscal.HOMOLOGACAO, "2")]
)
async def test_evento_de_cte_escolhe_o_endpoint_pelo_mesmo_mapeamento(
    ambiente, codigo, sessao_db
) -> None:
    from app.cte import evento_servico

    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_EVENTO, modelo="57")
    assert await evento_servico._url_evento(sessao_db, uf="go", ambiente=ambiente) == URL[codigo]


# ------------------------------------------------------------------- MDF-e: a mesma fonte, sem omissão em "2"
@pytest.mark.parametrize("valor", ["1", "2", "producao_x", "", "simulacao"])
def test_transmissao_do_mdfe_recusa_ambiente_fora_do_dominio(valor: str) -> None:
    """O `_ambiente` da transmissão caía em homologação para valor desconhecido: agora levanta erro, e o
    `tpAmb` vem da fonte única."""
    from app.api.v1 import transportes_transmissao as rota

    with pytest.raises(ValueError):
        rota._ambiente(valor)


def test_transmissao_do_mdfe_mapeia_os_dois_ambientes() -> None:
    from app.api.v1 import transportes_transmissao as rota

    assert tp_amb(rota._ambiente("producao")) == "1"
    assert tp_amb(rota._ambiente("homologacao")) == "2"
