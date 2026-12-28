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

import re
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
    """Responde pelo ambiente perguntado, como o autorizador."""
    enviados: list[tuple[str, bytes]] = []

    async def gravar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append((url, corpo))
        perguntado = re.search(rb"<tpAmb>[12]</tpAmb>", corpo)
        assert perguntado
        return re.sub(rb"<tpAmb>[12]</tpAmb>", perguntado[0], resposta, count=1)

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
    sessao_db,
    tenant_id: uuid.UUID,
    *,
    chave: str,
    tipo: str,
    ambiente: AmbienteFiscal,
    recibo: str | None = None,
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        recibo=recibo,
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


# ----------------------------------------------------------------- situação e recibo: qual ambiente é consultado
# Régua: documento do tenant gravado → o ambiente dele (o pedido, se vier, só confirma: divergente é 422). Sem
# documento → homologação, a consulta pública de sempre (qualquer chave). Produção exige documento do tenant
# (sem ele, 404: nada de oráculo de chave alheia em produção) e chave com escopo `emissao`, como a transmissão.
ROTAS_SITUACAO = [("nfe", CHAVE_NFE, "nfe"), ("nfce", CHAVE_NFCE, "nfce")]


async def _situacao(cliente, cabecalho, rota: str, chave: str, **params: str):
    return await cliente.get(
        f"/v1/{rota}/{chave}/situacao", params={"uf": "GO", **params}, headers=cabecalho
    )


async def _tenant(sessao_db, tenant_pronto):
    from app.db.models.tenant import Tenant

    return await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))


@pytest.mark.parametrize(("rota", "chave", "tipo"), ROTAS_SITUACAO)
@pytest.mark.parametrize("ambiente", [AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO])
@pytest.mark.parametrize("pedido", [None, "confirma"])
async def test_situacao_de_documento_gravado_consulta_o_ambiente_dele(
    rota, chave, tipo, ambiente, pedido, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Sem `ambiente`, a chave de documento de produção não cai em homologação por omissão."""
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _documento(sessao_db, tenant_id, chave=chave, tipo=tipo, ambiente=ambiente)
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    enviados = _gravador(transporte_falso, _nao_consta(chave))
    params = {} if pedido is None else {"ambiente": tp_amb(ambiente)}

    resposta = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave, **params)

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[tp_amb(ambiente)]
    assert _tp_amb(corpo, "consSitNFe") == tp_amb(ambiente)


@pytest.mark.parametrize(("rota", "chave", "tipo"), ROTAS_SITUACAO)
@pytest.mark.parametrize(
    ("gravado", "pedido"), [(AmbienteFiscal.PRODUCAO, "2"), (AmbienteFiscal.HOMOLOGACAO, "1")]
)
async def test_situacao_com_ambiente_divergente_do_documento_e_422_sem_envio(
    rota, chave, tipo, gravado, pedido, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _documento(sessao_db, tenant_id, chave=chave, tipo=tipo, ambiente=gravado)
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    resposta = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave, ambiente=pedido)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert enviados == []


@pytest.mark.parametrize(("rota", "chave", "tipo"), ROTAS_SITUACAO)
async def test_situacao_sem_documento_e_a_consulta_publica_em_homologacao(
    rota, chave, tipo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Por desenho, a situação aceita chave de terceiro — só em homologação, com ou sem `ambiente=2`."""
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    omitido = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave)
    explicito = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave, ambiente="2")

    assert (omitido.status_code, explicito.status_code) == (200, 200)
    assert [url for url, _ in enviados] == [URL["2"], URL["2"]]


@pytest.mark.parametrize(("rota", "chave", "tipo"), ROTAS_SITUACAO)
async def test_situacao_em_producao_de_chave_alheia_e_404_sem_envio(
    rota, chave, tipo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """BOLA: a chave é de documento de produção do tenant A; o tenant B não consulta produção com ela."""
    from tests.nfe_comum import tenant_com_escopo

    dono = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _documento(sessao_db, dono, chave=chave, tipo=tipo, ambiente=AmbienteFiscal.PRODUCAO)
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    outro = await tenant_com_escopo(cliente)
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    resposta = await _situacao(cliente, outro["cabecalho"], rota, chave, ambiente="1")

    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
    assert enviados == []


@pytest.mark.parametrize(("rota", "chave", "tipo"), ROTAS_SITUACAO)
@pytest.mark.parametrize("escopos", [None, ["leitura"]])
async def test_situacao_em_producao_exige_o_escopo_da_transmissao(
    rota, chave, tipo, escopos, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Chave legada (sem escopo declarado) ou só de leitura não consulta produção com o A1 do tenant."""
    tenant = await _tenant(sessao_db, tenant_pronto)
    await _documento(sessao_db, tenant.id, chave=chave, tipo=tipo, ambiente=AmbienteFiscal.PRODUCAO)
    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo=chave[20:22])
    tenant.api_key_escopos = escopos
    await sessao_db.commit()
    enviados = _gravador(transporte_falso, _nao_consta(chave))

    resposta = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave)

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    assert enviados == []


@pytest.mark.parametrize("rota", ["nfe", "nfce"])
async def test_situacao_recusa_ambiente_fora_do_leiaute(rota, cliente, tenant_pronto) -> None:
    chave = CHAVE_NFE if rota == "nfe" else CHAVE_NFCE
    resposta = await _situacao(cliente, tenant_pronto["cabecalho"], rota, chave, ambiente="3")
    assert resposta.status_code == 422


async def _recibo(cliente, cabecalho, **params: str):
    from tests.test_nfe_recibo import RECIBO

    return await cliente.post(
        f"/v1/nfe/recibos/{RECIBO}", params={"uf": "GO", **params}, headers=cabecalho
    )


@pytest.mark.parametrize("ambiente", [AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO])
@pytest.mark.parametrize("pedido", [None, "confirma"])
async def test_recibo_de_lote_gravado_consulta_o_ambiente_dele(
    ambiente, pedido, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_nfe_recibo import RECIBO, retorno

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _documento(
        sessao_db, tenant_id, chave=CHAVE_NFE, tipo="nfe", ambiente=ambiente, recibo=RECIBO
    )
    await _endpoints(sessao_db, ServicoSefaz.NFE_RET_AUTORIZACAO, modelo="55")
    enviados = _gravador(transporte_falso, _envelope(retorno(cstat="105", chaves=())))
    params = {} if pedido is None else {"ambiente": tp_amb(ambiente)}

    resposta = await _recibo(cliente, tenant_pronto["cabecalho"], **params)

    assert resposta.status_code == 200, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[tp_amb(ambiente)]
    assert _tp_amb(corpo, "consReciNFe") == tp_amb(ambiente)


async def test_recibo_com_ambiente_divergente_do_lote_e_422_sem_envio(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_nfe_recibo import RECIBO

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    await _documento(
        sessao_db,
        tenant_id,
        chave=CHAVE_NFE,
        tipo="nfe",
        ambiente=AmbienteFiscal.PRODUCAO,
        recibo=RECIBO,
    )
    await _endpoints(sessao_db, ServicoSefaz.NFE_RET_AUTORIZACAO, modelo="55")
    enviados = _gravador(transporte_falso, b"")

    resposta = await _recibo(cliente, tenant_pronto["cabecalho"], ambiente="2")

    assert resposta.status_code == 422, resposta.text
    assert enviados == []


@pytest.mark.parametrize(("pedido", "esperado"), [(None, 200), ("2", 200), ("1", 404)])
async def test_recibo_sem_lote_gravado_so_consulta_homologacao(
    pedido, esperado, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.test_nfe_recibo import retorno

    await _endpoints(sessao_db, ServicoSefaz.NFE_RET_AUTORIZACAO, modelo="55")
    enviados = _gravador(transporte_falso, _envelope(retorno(cstat="105", chaves=())))
    params = {} if pedido is None else {"ambiente": pedido}

    resposta = await _recibo(cliente, tenant_pronto["cabecalho"], **params)

    assert resposta.status_code == esperado, resposta.text
    assert [url for url, _ in enviados] == ([URL["2"]] if esperado == 200 else [])


# -------------------------------------------------------------------------- evento de CT-e: ambiente do CT-e
@pytest.mark.parametrize("ambiente", [AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO])
async def test_evento_de_cte_sem_ambiente_no_corpo_vai_ao_ambiente_do_documento(
    ambiente, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.nfe_comum import habilitar_producao
    from tests.test_cte_evento_rotas import CHAVE, JUSTIFICATIVA, _emitir_cte, ret_evento

    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_SINC, modelo="57")
    await _endpoints(sessao_db, ServicoSefaz.CTE_RECEPCAO_EVENTO, modelo="57")
    transporte_falso["resposta"] = _autorizacao_cte(CHAVE)
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    documento.ambiente = ambiente
    await sessao_db.commit()
    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "cte")

    # O retorno do autorizador ecoa o `tpAmb` do evento; o serviço confere os dois.
    enviados = _gravador(transporte_falso, ret_evento(tp_amb=tp_amb(ambiente)))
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
    from tests.nfe_comum import habilitar_producao, retorno_stat

    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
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
