"""Ambiente fiscal pela fonte única (`app.core.ambiente`): os irmãos de `tp_amb` e os fluxos que fixavam "2".

Cada teste de rota monta **dois** endpoints por serviço, com URLs distintas (`URL["1"]`, `URL["2"]`), e um
transporte que só grava o que recebeu: o teste vê para qual endpoint o pedido foi e com qual `tpAmb`. Nada sai
para a rede.

Defeitos que estes testes fecharam (todos vermelhos antes da correção):

- reconciliação de NF-e/NFC-e de **produção**: a rota consultava sempre homologação com `tpAmb=2`, e o serviço
  recusava ("ambiente da consulta diverge") — documento de produção em `SEM_CONF` não tinha saída;
- situação de NF-e/NFC-e e recibo de lote: só existiam em homologação; o cliente de produção recebia a
  resposta do ambiente errado (`217`, "não consta");
- evento de CT-e sem `ambiente` no corpo ia para homologação com `tpAmb=2` mesmo com o CT-e gravado em
  produção.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.ambiente import ambiente_do_contrato_v2, ambiente_fiscal, tp_amb
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_CTE = "http://www.portalfiscal.inf.br/cte"
URL = {"1": "https://producao.sefaz.invalida/ws", "2": "https://homologacao.sefaz.invalida/ws"}
CHAVE_NFE = "5" * 44
CHAVE_NFCE = "5" * 20 + "65" + "5" * 22


# ------------------------------------------------------------------------------------- os irmãos de tp_amb
def test_ambiente_fiscal_e_o_inverso_de_tp_amb() -> None:
    for ambiente in AmbienteFiscal:
        assert ambiente_fiscal(tp_amb(ambiente)) is ambiente
    assert ambiente_fiscal("1") is AmbienteFiscal.PRODUCAO
    assert ambiente_fiscal("2") is AmbienteFiscal.HOMOLOGACAO


@pytest.mark.parametrize("valor", ["0", "3", "", "producao", "homologacao", " 1"])
def test_ambiente_fiscal_recusa_codigo_fora_do_leiaute(valor: str) -> None:
    """O mapeamento local fazia `PRODUCAO if x == "1" else HOMOLOGACAO`: qualquer outra coisa virava
    homologação. Aqui é erro."""
    with pytest.raises(ValueError, match="tpAmb"):
        ambiente_fiscal(valor)


@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("producao", AmbienteFiscal.PRODUCAO),
        ("homologacao", AmbienteFiscal.HOMOLOGACAO),
        # O simulador em processo responde como homologação: `tpAmb=2` e prova sintética (ADR 0014).
        ("simulacao", AmbienteFiscal.HOMOLOGACAO),
    ],
)
def test_ambiente_do_contrato_v2(nome: str, esperado: AmbienteFiscal) -> None:
    assert ambiente_do_contrato_v2(nome) is esperado


@pytest.mark.parametrize("valor", ["1", "2", "", "Producao", "teste"])
def test_ambiente_do_contrato_v2_recusa_nome_desconhecido(valor: str) -> None:
    with pytest.raises(ValueError, match="contrato v2"):
        ambiente_do_contrato_v2(valor)


# ------------------------------------------------------------------------------------------- utilitários
async def _endpoints(sessao_db, servico: ServicoSefaz, *, modelo: str) -> None:
    await sessao_db.execute(
        delete(WebserviceSefaz).where(
            WebserviceSefaz.servico == servico,
            WebserviceSefaz.uf == "GO",
            WebserviceSefaz.modelo == modelo,
        )
    )
    for codigo, url in URL.items():
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf="GO",
                ambiente=codigo,
                servico=servico,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


def _gravador(transporte_falso, resposta: bytes) -> list[tuple[str, bytes]]:
    enviados: list[tuple[str, bytes]] = []

    async def gravar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append((url, corpo))
        return resposta

    transporte_falso["impl"] = gravar
    return enviados


def _envelope(retorno: bytes) -> bytes:
    if retorno.startswith(b"<?xml"):
        retorno = retorno[retorno.index(b"?>") + 2 :].lstrip()
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + retorno
        + b"</soap:Body></soap:Envelope>"
    )


def _tp_amb(corpo: bytes, elemento: str, ns: str = NS_NFE) -> str | None:
    no = etree.fromstring(corpo).find(f".//{{{ns}}}{elemento}")
    assert no is not None, elemento
    return no.findtext(f"{{{ns}}}tpAmb")


async def _documento(
    sessao_db, tenant_id: uuid.UUID, *, chave: str, tipo: str, ambiente: AmbienteFiscal
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=ambiente,
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="SEM_CONF",
        xml_assinado=f'<?xml version="1.0"?><NFe xmlns="{NS_NFE}"><infNFe Id="NFe{chave}"/></NFe>',
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    return documento


def _nao_consta(chave: str) -> bytes:
    return _envelope(
        f'<retConsSitNFe xmlns="{NS_NFE}" versao="4.00"><tpAmb>1</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>217</cStat><xMotivo>Nao consta</xMotivo><cUF>52</cUF>"
        f"<dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto><chNFe>{chave}</chNFe></retConsSitNFe>".encode()
    )


# ------------------------------------------------------------------------- reconciliação: ambiente do documento
@pytest.mark.parametrize(
    ("rota", "chave", "tipo"),
    [("nfe", CHAVE_NFE, "nfe"), ("nfce", CHAVE_NFCE, "nfce")],
)
@pytest.mark.parametrize("ambiente", [AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO])
async def test_reconciliar_consulta_no_ambiente_do_documento(
    rota, chave, tipo, ambiente, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    documento = await _documento(sessao_db, tenant_id, chave=chave, tipo=tipo, ambiente=ambiente)
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    resposta = await cliente.post(
        f"/v1/{rota}/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[tp_amb(ambiente)]
    assert _tp_amb(corpo, "consSitNFe") == tp_amb(ambiente)
    await sessao_db.refresh(documento)
    assert documento.codigo_status == "NAO_CONSTA"


# ------------------------------------------------------- situação e recibo: o ambiente vem do pedido (query)
@pytest.mark.parametrize(("rota", "chave"), [("nfe", CHAVE_NFE), ("nfce", CHAVE_NFCE)])
@pytest.mark.parametrize("codigo", ["1", "2"])
async def test_situacao_consulta_o_ambiente_pedido(
    rota, chave, codigo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    resposta = await cliente.get(
        f"/v1/{rota}/{chave}/situacao",
        params={"uf": "GO", "ambiente": codigo},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[codigo]
    assert _tp_amb(corpo, "consSitNFe") == codigo


@pytest.mark.parametrize("rota", ["nfe", "nfce"])
async def test_situacao_recusa_ambiente_fora_do_leiaute(rota, cliente, tenant_pronto) -> None:
    chave = CHAVE_NFE if rota == "nfe" else CHAVE_NFCE
    resposta = await cliente.get(
        f"/v1/{rota}/{chave}/situacao",
        params={"uf": "GO", "ambiente": "3"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422


@pytest.mark.parametrize("codigo", ["1", "2"])
async def test_recibo_consulta_o_ambiente_pedido(
    codigo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_nfe_recibo import RECIBO, retorno

    await _endpoints(sessao_db, ServicoSefaz.NFE_RET_AUTORIZACAO, modelo="55")
    enviados = _gravador(transporte_falso, _envelope(retorno(cstat="105", chaves=())))

    resposta = await cliente.post(
        f"/v1/nfe/recibos/{RECIBO}",
        params={"uf": "GO", "ambiente": codigo},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[codigo]
    assert _tp_amb(corpo, "consReciNFe") == codigo


# -------------------------------------------------------------------------- evento de CT-e: ambiente do CT-e
@pytest.mark.parametrize("ambiente", [AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO])
async def test_evento_de_cte_sem_ambiente_no_corpo_vai_ao_ambiente_do_documento(
    ambiente, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_cte_evento_rotas import CHAVE, JUSTIFICATIVA, _emitir_cte, ret_evento

    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_SINC, modelo="57")
    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_EVENTO, modelo="57")
    transporte_falso["resposta"] = _autorizacao_cte(CHAVE)
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    documento.ambiente = ambiente
    await sessao_db.commit()

    enviados = _gravador(transporte_falso, ret_evento())
    resposta = await cliente.post(
        f"/v1/transportes/cte/{CHAVE}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[tp_amb(ambiente)]
    assert _tp_amb(corpo, "infEvento", NS_CTE) == tp_amb(ambiente)


async def test_evento_de_cte_com_ambiente_divergente_do_documento_e_recusado(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_cte_evento_rotas import CHAVE, JUSTIFICATIVA, _emitir_cte

    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_SINC, modelo="57")
    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_EVENTO, modelo="57")
    transporte_falso["resposta"] = _autorizacao_cte(CHAVE)
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])

    enviados = _gravador(transporte_falso, b"")
    resposta = await cliente.post(
        f"/v1/transportes/cte/{CHAVE}/cancelar",
        json={"justificativa": JUSTIFICATIVA, "ambiente": "producao"},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    assert enviados == []


def _autorizacao_cte(chave: str) -> bytes:
    return (
        f'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
        "<verAplic>SVRS</verAplic><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
        '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{chave}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
        "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado</xMotivo></infProt></protCTe></retCTe>"
        "</soap:Body></soap:Envelope>"
    ).encode()


# ------------------------------------------------------- pedido de NF-e/NFC-e: tpAmb fora do leiaute é 422
@pytest.mark.parametrize(
    ("rota", "modelo"),
    [("/v1/nfe/emitir", "55"), ("/v1/nfce/emitir", "65"), ("/v1/nfce/gerar", "65")],
)
async def test_pedido_com_tpamb_fora_do_leiaute_e_recusado_sem_envio(
    rota, modelo, cliente, tenant_pronto, transporte_falso
) -> None:
    """`PRODUCAO if ambiente == "1" else HOMOLOGACAO` escolhia o endpoint de homologação para "3"; agora é 422
    antes de reservar número, escolher endpoint ou transmitir."""
    from tests.test_nfce_emitir_rota import _pedido_nfce
    from tests.test_nfe_emissao_servico import PEDIDO

    pedido = {**(PEDIDO if modelo == "55" else _pedido_nfce()), "ambiente": "3"}
    enviados = _gravador(transporte_falso, b"")

    resposta = await cliente.post(
        rota,
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": f"amb-3-{modelo}-x"},
    )

    assert resposta.status_code == 422, resposta.text
    assert "tpAmb" in resposta.json()["detail"]
    assert enviados == []


@pytest.mark.parametrize("codigo", ["1", "2"])
async def test_status_da_nfe_devolve_o_nome_do_ambiente_consultado(
    codigo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.nfe_comum import retorno_stat

    await _endpoints(sessao_db, ServicoSefaz.NFE_STATUS, modelo="55")
    enviados = _gravador(
        transporte_falso, retorno_stat("<cStat>107</cStat><xMotivo>Servico em Operacao</xMotivo>")
    )

    resposta = await cliente.get(
        "/v1/nfe/status",
        params={"uf": "GO", "ambiente": codigo},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["ambiente"] == ambiente_fiscal(codigo).value
    (url, _), *_ = enviados
    assert url == URL[codigo]
