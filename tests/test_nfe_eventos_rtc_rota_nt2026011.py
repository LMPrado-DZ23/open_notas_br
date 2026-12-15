"""Rota `POST /v1/nfe/{chave}/eventos-rtc` com os eventos 211122 e 211134 (NT 2026.011 v1.00).

Contraprova DeepSeek (2026-12-14, delta 00fb047): os dois eventos existiam no módulo e não na API. Aqui a rota os
aceita, valida os campos na entrada (Literal de `tpAutor` e `indAceitacao`, sigla de UF, crédito com até 2 casas) e
manda o 211122 para o endpoint do Ambiente Nacional. Nada é transmitido: transporte falso.
"""

from __future__ import annotations

import inspect
from datetime import datetime
from typing import Any

import pytest
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import eventos_rtc, eventos_rtc_servico
from app.nfe.eventos_rtc import ErroEventoRTC, montar_evento, montar_proc_evento
from sqlalchemy import delete

from tests.eventos_rtc_comum import CHAVE, URL_SVRS, endpoints_svrs, retorno_evento

NS = "http://www.portalfiscal.inf.br/nfe"
URL_AN = "https://homologacao.an.invalido/nfe/evento"


@pytest.fixture(autouse=True)
def _congela_relogio_do_servidor_em_18_01_2027(monkeypatch):
    monkeypatch.setattr(
        eventos_rtc, "_agora", lambda: datetime.fromisoformat("2027-01-18T12:00:00-03:00")
    )


@pytest.fixture(autouse=True)
async def _svrs_cadastrada(sessao_db):
    await endpoints_svrs(sessao_db, ("2",))


@pytest.fixture
def capturado(app_teste):
    from app.api.v1 import nfe_eventos_rtc

    estado: dict[str, list] = {"urls": [], "corpos": []}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["urls"].append(url)
            estado["corpos"].append(corpo)
            tipo = "211122" if b"<tpEvento>211122<" in corpo else "211134"
            return retorno_evento(tipo=tipo)

    app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: Duble()
    yield estado
    app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)


@pytest.fixture
async def endpoint_an(sessao_db):
    await sessao_db.execute(
        delete(WebserviceSefaz).where(
            WebserviceSefaz.uf == "AN",
            WebserviceSefaz.ambiente == "2",
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    sessao_db.add(
        WebserviceSefaz(
            uf="AN",
            ambiente="2",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url=URL_AN,
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def _post(cliente, tenant_pronto, corpo: dict):
    return await cliente.post(
        f"/v1/nfe/{CHAVE}/eventos-rtc", json=corpo, headers=tenant_pronto["cabecalho"]
    )


async def test_211122_pela_rota_vai_ao_ambiente_nacional(
    cliente, tenant_pronto, capturado, endpoint_an
):
    resposta = await _post(
        cliente,
        tenant_pronto,
        {
            "tipo": "211122",
            "tipo_autor": "2",
            "uf_autor": "SP",
            "creditos_cbs": [
                {"numero_item": "1", "valor": "12.30"},
                {"numero_item": "2", "valor": "0.7"},
            ],
        },
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["tipo_evento"] == "211122"
    assert capturado["urls"] == [URL_AN]
    enviado = capturado["corpos"][0]
    assert b"<cOrgao>91</cOrgao>" in enviado and b"<cOrgaoAutor>35</cOrgaoAutor>" in enviado
    assert b'<gCreditoCBS nItem="2"><vCredCBS>0.70</vCredCBS>' in enviado


async def test_211134_pela_rota_vai_a_svrs(cliente, tenant_pronto, capturado):
    """NT 2026.011, 2.1: autorizado na SVRS; cOrgao segue a UF da chave (P08: "código da UF para este evento").

    A linha da UF da chave (GO, `tenant_pronto`) existe e não é usada.
    """
    resposta = await _post(
        cliente, tenant_pronto, {"tipo": "211134", "uf_autor": "GO", "ind_aceitacao": "0"}
    )
    assert resposta.status_code == 200, resposta.text
    assert capturado["urls"] == [URL_SVRS["2"]]
    assert b"<indAceitacao>0</indAceitacao>" in capturado["corpos"][0]
    assert b"<cOrgao>52</cOrgao>" in capturado["corpos"][0]


async def test_eventos_da_nt_2026_011_nunca_vao_a_uf_da_chave(cliente, tenant_pronto, capturado):
    resposta = await _post(
        cliente, tenant_pronto, {"tipo": "112150", "data_previsao_entrega": "2027-02-01"}
    )
    assert resposta.status_code == 200, resposta.text
    assert capturado["urls"] == [URL_SVRS["2"]]


async def test_211122_sem_endpoint_do_an_nao_inventa_host(
    cliente, tenant_pronto, capturado, sessao_db
):
    await sessao_db.execute(
        delete(WebserviceSefaz).where(
            WebserviceSefaz.uf == "AN",
            WebserviceSefaz.modelo == "55",
            WebserviceSefaz.ambiente == "2",
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    await sessao_db.commit()
    resposta = await _post(
        cliente,
        tenant_pronto,
        {"tipo": "211122", "tipo_autor": "1", "creditos_cbs": [{"numero_item": "1", "valor": "1"}]},
    )
    assert resposta.status_code == 501 and capturado["urls"] == []
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    assert "AN no ambiente 2" in resposta.json()["detail"]


@pytest.mark.parametrize(
    "corpo",
    [
        {"tipo": "211134", "tipo_autor": "3"},
        {"tipo": "211134", "tipo_autor": ""},
        {"tipo": "211134", "uf_autor": "sp"},
        {"tipo": "211134", "uf_autor": ""},
        {"tipo": "211134", "ind_aceitacao": "2"},
        {"tipo": "211122", "creditos_cbs": [{"numero_item": "1", "valor": "1.001"}]},
        {"tipo": "211122", "creditos_cbs": [{"numero_item": "1", "valor": "-1"}]},
        {"tipo": "211122", "creditos_cbs": [{"numero_item": "0", "valor": "1"}]},
        {"tipo": "211122", "creditos_cbs": [{"numero_item": "²", "valor": "1"}]},
        {"tipo": "211122", "creditos_cbs": []},
    ],
)
async def test_campos_validados_na_entrada(cliente, tenant_pronto, capturado, corpo):
    resposta = await _post(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 422 and capturado["urls"] == []


async def test_credito_repetido_e_recusado_com_codigo(
    cliente, tenant_pronto, capturado, endpoint_an
):
    resposta = await _post(
        cliente,
        tenant_pronto,
        {
            "tipo": "211122",
            "tipo_autor": "1",
            "creditos_cbs": [
                {"numero_item": "1", "valor": "1"},
                {"numero_item": "1", "valor": "2"},
            ],
        },
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert capturado["urls"] == []


async def test_erro_do_montador_vira_pedido_invalido(
    cliente, tenant_pronto, capturado, endpoint_an
):
    """211122 sem tipo_autor: o montador recusa e a rota devolve {codigo, detail}, sem enviar."""
    resposta = await _post(
        cliente,
        tenant_pronto,
        {"tipo": "211122", "creditos_cbs": [{"numero_item": "1", "valor": "1"}]},
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "tipo_autor" in resposta.json()["detail"] and capturado["urls"] == []


# ------------------------------------------------------------------ montador: vazio, Unicode e presença


def _evento(**extra: Any):
    base: dict[str, Any] = {
        "tipo": "211134",
        "chave": CHAVE,
        "cnpj": "11222333000181",
        "uf": "GO",
        "ambiente": "2",
    }
    if extra.get("tipo", "211134") == "211134":  # autor destinatário: a UF dele é obrigatória
        base |= {"ind_aceitacao": "1", "uf_autor": "GO"}
    base.update(extra)
    return montar_evento(**base)


@pytest.mark.parametrize(
    ("extra", "erro"),
    [({"tipo_autor": ""}, "tpAutor"), ({"uf_autor": ""}, "tabela do IBGE"),
     ({"tipo": "211122", "tipo_autor": "", "creditos_cbs": {"1": "1"}}, "tpAutor")],
)  # fmt: skip
def test_vazio_nao_cai_no_padrao(extra, erro):
    with pytest.raises(ErroEventoRTC, match=erro):
        _evento(**extra)


@pytest.mark.parametrize("n_item", ["²", "\u0661", "001", " 1"])
def test_numero_do_item_so_digitos_ascii_sem_erro_500(n_item):
    with pytest.raises(ErroEventoRTC, match="1 a 990"):
        _evento(tipo="211122", tipo_autor="1", creditos_cbs={n_item: "1"})


def test_proc_evento_exige_os_campos_de_pareamento_presentes():
    vazio = f'<envEvento xmlns="{NS}"><evento><infEvento/></evento></envEvento>'.encode()
    ret = f'<retEnvEvento xmlns="{NS}"><retEvento><infEvento><cStat>135</cStat></infEvento></retEvento></retEnvEvento>'
    with pytest.raises(ErroEventoRTC, match="evento enviado sem chNFe") as erro:
        montar_proc_evento(vazio, ret.encode())
    assert "None" not in str(erro.value)  # sem repr do Python no detail do 422
    so_ret = f'<envEvento xmlns="{NS}"><evento><infEvento><chNFe>{CHAVE}</chNFe></infEvento></evento></envEvento>'
    with pytest.raises(ErroEventoRTC, match="retEvento sem chNFe"):
        montar_proc_evento(so_ret.encode(), ret.encode())


def test_parametros_do_registrar_sao_so_por_nome():
    parametros = list(inspect.signature(eventos_rtc_servico.registrar).parameters.values())
    assert parametros[0].name == "sessao"
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parametros[1:])


def test_vcredcbs_negativo_ja_era_recusado():
    """Achado que não procede: `_dec` recusa negativo (também em test_211122_valor_do_credito_tipo_e_escala)."""
    with pytest.raises(ErroEventoRTC, match="negativo"):
        _evento(tipo="211122", tipo_autor="1", creditos_cbs={"1": "-0.01"})


def test_uf_autor_com_o_emitente_como_autor_e_recusa():
    """Contraprova DeepSeek: com tpAutor 1 o cOrgaoAutor é a UF da chave; outra UF divergiria do autor."""
    with pytest.raises(ErroEventoRTC, match="uf_autor só com tpAutor 2"):
        _evento(tipo="211122", tipo_autor="1", uf_autor="SP", creditos_cbs={"1": "1"})
    det = _evento(tipo="211122", tipo_autor="1", uf_autor=None, creditos_cbs={"1": "1"})
    assert det.findtext(f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}cOrgaoAutor") == "52"


async def test_uf_autor_com_o_emitente_pela_rota_e_422(
    cliente, tenant_pronto, capturado, endpoint_an
):
    resposta = await _post(
        cliente,
        tenant_pronto,
        {
            "tipo": "211122",
            "tipo_autor": "1",
            "uf_autor": "SP",
            "creditos_cbs": [{"numero_item": "1", "valor": "1"}],
        },
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert capturado["urls"] == []
