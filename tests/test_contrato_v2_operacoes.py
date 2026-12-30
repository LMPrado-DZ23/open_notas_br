"""ONB-042/043: inutilização, série, status do autorizador e contingência pelo `/v2`.

Sem autoridade real: `simulacao` usa a SEFAZ simulada; `homologacao` usa o dublê `transporte_falso` com
retornos sintéticos no leiaute oficial (`retInutNFe`, `retConsStatServ`).
"""

from __future__ import annotations

import uuid

import pytest
from app.contrato_v2 import serie as serie_do_modelo
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import InutilizacaoV2
from app.db.models.invoice import NfeInutilizacao
from sqlalchemy import func, select

from tests.contrato_v2_comum import cabecalho, pedido, referencia
from tests.nfe_comum import retorno_stat, tenant_com_escopo

NS = "http://www.portalfiscal.inf.br/nfe"
JUSTIFICATIVA = "Numeracao pulada por falha no sistema do emissor"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def _pedido_inut(ambiente: str = "simulacao", **extra) -> dict:
    corpo = {
        "referencia": referencia(),
        "ambiente": ambiente,
        "uf": "GO",
        "serie": 40,
        "numero_inicial": 10,
        "numero_final": 12,
        "justificativa": JUSTIFICATIVA,
        "ano": "26",
    }
    corpo.update(extra)
    return corpo


async def _inutilizar(cliente, tenant, corpo, modelo="nfe"):
    return await cliente.post(
        f"/v2/{modelo}/inutilizacoes", json=corpo, headers=tenant["cabecalho"]
    )


def _ret_inut(cstat: str = "102", nprot: str | None = "152260000000123") -> bytes:
    protocolo = f"<nProt>{nprot}</nProt>" if nprot else ""
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + (
            f'<retInutNFe xmlns="{NS}" versao="4.00"><infInut><tpAmb>2</tpAmb>'
            f"<verAplic>SVRS</verAplic><cStat>{cstat}</cStat><xMotivo>Retorno</xMotivo>"
            "<cUF>52</cUF><dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto>"
            f"{protocolo}</infInut></retInutNFe>"
        ).encode()
        + b"</soap:Body></soap:Envelope>"
    )


def _responde(transporte_falso, conteudo: bytes) -> None:
    async def responde(*, url, corpo, timeout_s):
        return conteudo

    transporte_falso["impl"] = responde


# ------------------------------------------------------------------ inutilização (ONB-042)


async def test_inutilizacao_em_simulacao_homologa_com_prova_e_e_idempotente(
    cliente, tenant_pronto, sessao_db
):
    corpo = _pedido_inut()

    resposta = await _inutilizar(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 201, resposta.text
    dados = resposta.json()
    assert dados["estado"] == "homologada" and dados["ja_existia"] is False
    assert dados["prova"]["cStat"] == "102" and dados["prova"]["dhRecbto"]
    assert dados["prova"]["nProt"].startswith("9") and len(dados["prova"]["nProt"]) == 15
    repetida = await _inutilizar(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert repetida.json()["prova"] == dados["prova"]
    assert await sessao_db.scalar(select(func.count()).select_from(NfeInutilizacao)) == 1
    outro = await _inutilizar(cliente, tenant_pronto, {**corpo, "numero_final": 13})
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def test_inutilizacao_recusada_vira_estado_e_nao_retransmite(
    cliente, tenant_pronto, transporte_falso
):
    _responde(transporte_falso, _ret_inut(cstat="241", nprot=None))
    corpo = _pedido_inut(ambiente="homologacao")

    resposta = await _inutilizar(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "rejeitada"
    assert resposta.json()["rejeicao"]["cStat"] == "241"
    assert (
        resposta.json()["rejeicao"]["orientacao"]["causa"] == "Um número da faixa já foi utilizado"
    )

    async def proibido(*, url, corpo, timeout_s):
        raise AssertionError("não devia retransmitir")

    transporte_falso["impl"] = proibido
    repetida = await _inutilizar(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200 and repetida.json()["estado"] == "rejeitada"


async def test_inutilizacao_com_soap_fault_fica_incerta_como_a_queda(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """O Fault não prova que a inutilização ficou de fora: incerta, 504 com `pode_ter_sido_processada` (antes, 500)."""

    async def fault(*, url, corpo, timeout_s):
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
        )

    transporte_falso["impl"] = fault
    corpo = _pedido_inut(ambiente="homologacao")
    resposta = await _inutilizar(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    gravado = await sessao_db.scalar(
        select(InutilizacaoV2.estado).where(InutilizacaoV2.referencia == corpo["referencia"])
    )
    assert gravado == "situacao_incerta"


async def test_inutilizacao_sem_resposta_e_incerta_e_a_repeticao_resolve(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    corpo = _pedido_inut(ambiente="homologacao")
    resposta = await _inutilizar(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    assert resposta.json()["pode_ter_sido_processada"] is True
    gravado = await sessao_db.scalar(
        select(InutilizacaoV2.estado).where(InutilizacaoV2.referencia == corpo["referencia"])
    )
    assert gravado == "situacao_incerta"

    # O autorizador já tinha registrado: a repetição recebe 563, que é o mesmo fato.
    _responde(transporte_falso, _ret_inut(cstat="563"))
    resolvida = await _inutilizar(cliente, tenant_pronto, corpo)
    assert resolvida.status_code == 201, resolvida.text
    assert resolvida.json()["estado"] == "homologada"
    assert resolvida.json()["prova"]["cStat"] == "563"


async def test_resposta_ilegivel_tambem_fica_incerta(cliente, tenant_pronto, transporte_falso):
    _responde(transporte_falso, retorno_stat("<cStat>107</cStat>"))
    resposta = await _inutilizar(cliente, tenant_pronto, _pedido_inut(ambiente="homologacao"))
    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is True


async def test_homologacao_sem_protocolo_nao_grava_prova_e_a_repeticao_vai_ao_autorizador(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """102 sem `nProt` não prova nada: incerto e repetível. A repetição da faixa que o autorizador já inutilizou volta
    563 (pedido igual já registrado, não um segundo 102); sem protocolo ela também não prova: incerta, sem inventar."""
    _responde(transporte_falso, _ret_inut(cstat="102", nprot=None))
    corpo = _pedido_inut(ambiente="homologacao")
    primeira = await _inutilizar(cliente, tenant_pronto, corpo)
    assert primeira.status_code == 504, primeira.text
    assert primeira.json()["pode_ter_sido_processada"] is True
    reservada = (await sessao_db.scalars(select(NfeInutilizacao))).one()
    assert (reservada.cstat, reservada.protocolo) == (None, None)
    gravado = await sessao_db.scalar(
        select(InutilizacaoV2.estado).where(InutilizacaoV2.referencia == corpo["referencia"])
    )
    assert gravado == "situacao_incerta"

    idas: list[bytes] = []

    async def ja_inutilizada(*, url, corpo, timeout_s):
        idas.append(corpo)
        return _ret_inut(cstat="563", nprot=None)

    transporte_falso["impl"] = ja_inutilizada
    segunda = await _inutilizar(cliente, tenant_pronto, corpo)
    assert len(idas) == 1, "a repetição vai ao autorizador: a faixa reservada não é prova"
    assert segunda.status_code == 201, segunda.text
    assert segunda.json()["estado"] == "situacao_incerta"
    assert segunda.json()["prova"]["cStat"] == "563"


async def test_ja_inutilizada_sem_protocolo_fica_incerta_e_faixa_gravada_e_o_mesmo_fato(
    cliente, tenant_pronto, transporte_falso
):
    _responde(transporte_falso, _ret_inut(cstat="563", nprot=None))
    corpo = _pedido_inut(ambiente="homologacao")
    primeira = await _inutilizar(cliente, tenant_pronto, corpo)
    assert primeira.json()["estado"] == "situacao_incerta"
    # Repetida: a faixa já está gravada; o resultado continua sem prova completa, nada é retransmitido.
    segunda = await _inutilizar(cliente, tenant_pronto, corpo)
    assert segunda.status_code == 201 and segunda.json()["estado"] == "situacao_incerta"
    # Outra referência para a mesma faixa liga ao mesmo fato.
    outra = await _inutilizar(cliente, tenant_pronto, {**corpo, "referencia": referencia()})
    assert outra.json()["prova"]["cStat"] == "563"


async def test_circuito_aberto_nao_grava_nada(cliente, tenant_pronto, sessao_db):
    circuito = registro_padrao.obter("simulador:inutilizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    corpo = _pedido_inut()

    resposta = await _inutilizar(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is False
    assert await sessao_db.scalar(select(func.count()).select_from(InutilizacaoV2)) == 0
    circuito.resetar()
    assert (await _inutilizar(cliente, tenant_pronto, corpo)).status_code == 201


@pytest.mark.parametrize(
    ("extra", "trecho"),
    [
        ({"numero_inicial": 20, "numero_final": 10}, "numero_final"),
        ({"uf": "ZZ"}, "ZZ"),
        ({"justificativa": "curta" + " " * 20}, "justificativa"),
    ],
    ids=["faixa_invertida", "uf_desconhecida", "justificativa_em_branco"],
)
async def test_pedido_de_inutilizacao_invalido(cliente, tenant_pronto, sessao_db, extra, trecho):
    resposta = await _inutilizar(cliente, tenant_pronto, _pedido_inut(**extra))
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert await sessao_db.scalar(select(func.count()).select_from(InutilizacaoV2)) == 0


async def test_inutilizacao_sem_certificado(cliente, transporte_falso):
    tenant = await tenant_com_escopo(cliente)
    resposta = await _inutilizar(cliente, tenant, _pedido_inut())
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"


@pytest.mark.parametrize(
    ("modelo", "status"),
    [("gtve", 501), *((m, 409) for m in ("cte", "cteos", "cte-simplificado", "mdfe"))],
)
async def test_onb_042_inutilizacao_de_modelo_sem_motor_ou_sem_o_servico(
    modelo, status, cliente, tenant_pronto
):
    """ONB-042: sem motor é 501; CT-e e MDF-e têm motor, e a inutilização não existe neles (409, sem fingir)."""
    resposta = await _inutilizar(cliente, tenant_pronto, _pedido_inut(), modelo=modelo)
    assert resposta.status_code == status


# ------------------------------------------------------------------ série (ONB-042, ONB-022)


async def _emitir(cliente, tenant, corpo):
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code in (201, 504), resposta.text
    return resposta


async def test_serie_mostra_proximo_ultimo_autorizado_e_lacunas(cliente, tenant_pronto):
    for cenario in ("rejeitar", "autorizar", "denegar"):
        await _emitir(cliente, tenant_pronto, pedido(serie=31, cenario_simulacao=cenario))
    await _emitir(cliente, tenant_pronto, pedido(serie=31, numero=6, finalidade_numero="migracao"))
    await _emitir(cliente, tenant_pronto, pedido(serie=31, cenario_simulacao="sem_resposta"))
    cab = tenant_pronto["cabecalho"]

    serie = (await cliente.get("/v2/nfe/series/31", headers=cab)).json()

    assert serie["proximo_numero"] == 8
    assert serie["ultimo_autorizado"] == 6
    assert serie["denegados"] == [3] and serie["em_aberto"] == [7]
    assert serie["lacunas"] == [{"inicio": 1, "fim": 1}, {"inicio": 4, "fim": 5}]

    inutilizada = await _inutilizar(
        cliente, tenant_pronto, _pedido_inut(serie=31, numero_inicial=4, numero_final=5)
    )
    assert inutilizada.json()["estado"] == "homologada"
    depois = (await cliente.get("/v2/nfe/series/31", headers=cab)).json()
    assert depois["inutilizadas"] == [{"inicio": 4, "fim": 5}]
    assert depois["lacunas"] == [{"inicio": 1, "fim": 1}]


async def test_serie_vazia(cliente, tenant_pronto):
    serie = (await cliente.get("/v2/nfce/series/0", headers=tenant_pronto["cabecalho"])).json()
    assert serie == {
        "modelo": "nfce",
        "serie": 0,
        "emitente": None,
        "tp_amb": None,
        "inutilizacao_disponivel": None,
        "proximo_numero": 1,
        "ultimo_autorizado": None,
        "denegados": [],
        "em_aberto": [],
        "inutilizadas": [],
        "em_inutilizacao": [],
        "lacunas": [],
    }


def test_lacunas_por_faixa_sem_enumerar():
    assert serie_do_modelo.lacunas(10, [(1, 2), (2, 3), (8, 20)]) == [(4, 7)]
    assert serie_do_modelo.lacunas(0, []) == []
    assert serie_do_modelo.lacunas(5, [(3, 3)]) == [(1, 2), (4, 5)]


# ------------------------------------------------------------------ status do serviço


async def test_status_servico_em_simulacao(cliente, tenant_pronto):
    resposta = await cliente.get(
        "/v2/nfe/status-servico",
        params={"uf": "go", "ambiente": "simulacao"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert dados["cStat"] == "107" and dados["autoridade"] == "simulador"
    assert dados["uf"] == "GO" and dados["circuito"] == "fechado"


async def test_status_servico_em_homologacao(cliente, tenant_pronto, transporte_falso):
    transporte_falso["resposta"] = retorno_stat(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>107</cStat>"
        "<xMotivo>Servico em Operacao</xMotivo><cUF>52</cUF>"
        "<dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto>"
    )
    dados = (
        await cliente.get(
            "/v2/nfe/status-servico", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autoridade"] == "sefaz" and dados["xMotivo"] == "Servico em Operacao"


async def test_status_servico_com_soap_fault_e_502_e_repetir_e_seguro(
    cliente, tenant_pronto, transporte_falso
):
    """O status só lê: o Fault é 502, com `retryable` e a próxima ação de repetir (antes, a exceção saía crua: 500)."""

    async def fault(*, url, corpo, timeout_s):
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
        )

    transporte_falso["impl"] = fault
    resposta = await cliente.get(
        "/v2/nfe/status-servico", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 502, resposta.text
    assert (resposta.json()["codigo"], resposta.json()["retryable"]) == (
        "AUTORIZADOR_RECUSOU",
        True,
    )


async def test_status_servico_sem_resposta_e_504(cliente, tenant_pronto, transporte_falso):
    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.get(
        "/v2/nfe/status-servico", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 504
    assert resposta.json()["pode_ter_sido_processada"] is False


@pytest.mark.parametrize(
    ("modelo", "params", "status"),
    [
        ("nfe", {"uf": "ZZ"}, 422),
        ("nfce", {"uf": "GO"}, 501),
        ("nfe", {"uf": "GO", "ambiente": "producao"}, 403),
    ],
    ids=["uf_desconhecida", "sem_endpoint", "producao"],
)
async def test_status_servico_recusas(cliente, tenant_pronto, modelo, params, status):
    resposta = await cliente.get(
        f"/v2/{modelo}/status-servico", params=params, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == status, resposta.text


# ------------------------------------------------------------------ contingência (ONB-043)


async def test_contingencia_da_nfe_lista_svc_e_epec_com_transmissao(cliente, tenant_pronto):
    dados = (
        await cliente.get(
            "/v2/nfe/contingencia", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autorizador_contingencia"] in {"SVC-AN", "SVC-RS"}
    capacidades = {m["capacidade"]: m for m in dados["modalidades"]}
    assert set(capacidades) == {
        "contingencia.svc_an",
        "contingencia.svc_rs",
        "contingencia.epec",
        "contingencia.fs_da",
    }
    assert all(m["transmite"] for m in dados["modalidades"])
    assert "app/nfe/epec.py" in capacidades["contingencia.epec"]["no_motor"]
    assert "tipo_emissao 7" in capacidades["contingencia.svc_rs"]["no_motor"]


@pytest.mark.parametrize(
    ("ambiente", "svc"), [(None, "SVC-AN"), ("producao", "SVC-AN"), ("homologacao", "SVC-RS")]
)
async def test_contingencia_diz_a_svc_do_ambiente(cliente, tenant_pronto, ambiente, svc):
    """O PI usa uma SVC em produção e outra em homologação (páginas oficiais)."""
    filtros = {"uf": "PI"} | ({"ambiente": ambiente} if ambiente else {})
    resposta = await cliente.get(
        "/v2/nfe/contingencia", params=filtros, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.json()["autorizador_contingencia"] == svc


async def test_contingencia_da_nfce_e_offline_local(cliente, tenant_pronto):
    dados = (
        await cliente.get(
            "/v2/nfce/contingencia", params={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autorizador_contingencia"] is None
    # O EPEC existe só em SP, e a transmissão espera a fonte do serviço.
    assert {m["tpEmis"]: m["transmite"] for m in dados["modalidades"]} == {"9": True, "4": False}


async def test_contingencia_de_uf_sem_autorizador_mapeado(cliente, tenant_pronto):
    dados = (
        await cliente.get(
            "/v2/nfe/contingencia", params={"uf": "ZZ"}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autorizador_contingencia"] is None


async def test_faixa_inutilizada_pelo_v1_e_o_mesmo_fato(cliente, tenant_pronto, sessao_db):
    sessao_db.add(
        NfeInutilizacao(
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            cuf="52",
            ano="26",
            cnpj="11222333000181",
            modelo="55",
            serie="40",
            numero_inicial="10",
            numero_final="12",
            justificativa=JUSTIFICATIVA,
            cstat="102",
            protocolo="152260000000555",
        )
    )
    await sessao_db.commit()

    resposta = await _inutilizar(cliente, tenant_pronto, _pedido_inut("homologacao"))

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "homologada"
    assert resposta.json()["prova"]["nProt"] == "152260000000555"
