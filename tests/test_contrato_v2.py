"""Contrato v2 do DZ23 (`/v2`): uma prova por linha dos requisitos P0.

Cada teste cita o `ONB-NNN` que prova. Nenhum teste fala com autoridade real: `simulacao` usa a SEFAZ
simulada em processo; `homologacao` usa o dublê de transporte do `conftest` (`transporte_falso`).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_emissao
from app.core.config import Settings, get_settings
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import cabecalho, item, pedido, pedido_nfce, referencia, totais
from tests.nfe_comum import retorno_evento, retorno_nfe

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    for chave in ("simulador:autorizacao", "simulador:evento"):
        registro_padrao.obter(chave).resetar()


async def _emitir(cliente, tenant, corpo, modelo="nfe"):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def _emitido(cliente, tenant, **extra):
    corpo = pedido(**extra)
    resposta = await _emitir(cliente, tenant, corpo)
    assert resposta.status_code == 201, resposta.text
    return corpo, resposta.json()


def _abrir(chave: str) -> None:
    circuito = registro_padrao.obter(chave)
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()


# ------------------------------------------------------------------ versão e capacidades (ONB-002/003/210)


async def test_version_declara_contrato_2(cliente):
    corpo = (await cliente.get("/v2/version")).json()
    assert corpo["contrato"] == 2
    assert {"modelo": "nfe", "versao": "4.00", "pacote": "PL_010i"} in corpo["leiautes"]


async def test_capacidades_lista_todos_os_modelos_e_quem_tem_motor(cliente, tenant_pronto):
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    por_modelo = {m["modelo"]: m for m in corpo["modelos"]}
    assert {m for m, v in por_modelo.items() if v["motor_v2"]} == {
        "nfe",
        "nfce",
        "nfse-nacional",
        "nfse-municipal",
        "cte",
        "cteos",
        "cte-simplificado",
        "mdfe",
        "bpe",
        "bpe-tm",
        "bpe-ta",
        "nfcom",
        "nfag",
        "nfgas",
        "nf3e",
        "dce",
    }
    # ONB-210: modelos futuros aparecem com motor desligado, sem rota que finja funcionar.
    for futuro in ("gtve",):
        assert por_modelo[futuro]["motor_v2"] is False
        assert por_modelo[futuro]["ambientes"] == []
    cancelamento = next(e for e in por_modelo["nfe"]["eventos"] if e["tipo"] == "cancelamento")
    assert cancelamento["prazo_horas"] == 24
    assert por_modelo["nfce"]["eventos"][0]["prazo_horas"] is None
    assert por_modelo["nfe"]["producao_habilitada"] is False


@pytest.mark.parametrize("modelo", ["gtve"])
async def test_onb_003_modelo_sem_motor_responde_501_em_toda_rota(cliente, tenant_pronto, modelo):
    cab = tenant_pronto["cabecalho"]
    corpo = pedido()
    documento = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    evento = {"tipo": "cancelamento", "idempotencia": "evento-0001", "dados": {}}
    faixa = {
        "referencia": "a" * 32,
        "ambiente": "homologacao",
        "uf": "GO",
        "serie": 1,
        "numero_inicial": 1,
        "numero_final": 1,
        "justificativa": "Numero pulado por falha do sistema",
    }
    for resposta in (
        await cliente.post(f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo)),
        await cliente.get(documento, headers=cab),
        await cliente.post(f"{documento}/reconsultar", headers=cab),
        await cliente.get(f"{documento}/xml", headers=cab),
        await cliente.get(f"{documento}/pdf", headers=cab),
        await cliente.get(f"{documento}/eventos", headers=cab),
        await cliente.post(f"{documento}/eventos", json=evento, headers=cab),
        await cliente.get(f"{documento}/eventos/cancelamento/1/xml", headers=cab),
        await cliente.post(f"/v2/{modelo}/inutilizacoes", json=faixa, headers=cab),
        await cliente.get(f"/v2/{modelo}/series/1", headers=cab),
        await cliente.get(f"/v2/{modelo}/status-servico?uf=GO", headers=cab),
        await cliente.get(f"/v2/{modelo}/contingencia?uf=GO", headers=cab),
    ):
        assert resposta.status_code == 501, (str(resposta.request.url), resposta.text)
        assert resposta.json()["codigo"] == "MODELO_SEM_MOTOR"


async def test_modelo_desconhecido_e_recusado_pelo_esquema(cliente, tenant_pronto):
    corpo = pedido()
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo="nf-inventada")
    assert resposta.status_code == 422


# ------------------------------------------------------------------ emissão e prova (ONB-010/030/031/032)


async def test_emissao_em_simulacao_autoriza_com_prova_completa(cliente, tenant_pronto):
    # ONB-032: bloco `prova` separado do `estado`, com autoridade e ambiente.
    corpo, doc = await _emitido(cliente, tenant_pronto)
    assert doc["estado"] == "autorizado"
    assert doc["autoridade"] == "simulador" and doc["ambiente"] == "simulacao"
    prova = doc["prova"]
    assert prova["cStat"] == "100" and len(prova["nProt"]) == 15 and prova["nProt"].startswith("9")
    assert prova["chave"] == doc["chave"] and doc["chave"][20:22] == "55"
    assert prova["tpAmb"] == "2" and prova["dhRecbto"] and prova["digVal"]
    assert doc["calculo"] == corpo["calculo"]  # ONB-015: devolvido como veio
    assert doc["rejeicao"] is None and doc["ja_existia"] is False


async def test_xml_do_documento_tem_os_tributos_exatamente_como_vieram(cliente, tenant_pronto):
    itens = [
        item(),
        item(
            cProd="SKU2",
            qCom_dec="3",
            vUnCom_cents=None,
            vUnCom_dec="3.3333333333",
            vProd_cents=1000,
            vDesc_cents=100,
            ICMS={
                "orig": "1",
                "CST": "20",
                "modBC": "3",
                "pRedBC_ppm": 333300,
                "vBC_cents": 667,
                "pICMS_ppm": 120000,
                "vICMS_cents": 80,
            },
            PIS={"CST": "07"},
            COFINS={"CST": "99", "vBC_cents": 1000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 30},
        ),
        item(
            cProd="SKU3",
            ICMS={"orig": "0", "CST": "41"},
            PIS={"CST": "49", "vBC_cents": 10000, "pPIS_ppm": 6500, "vPIS_cents": 65},
            COFINS={"CST": "04"},
        ),
    ]
    _, doc = await _emitido(cliente, tenant_pronto, itens=itens)
    xml = await cliente.get(
        f"/v2/nfe/documentos/{doc['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 200
    raiz = etree.fromstring(xml.content)
    dets = raiz.findall(f".//{{{NS}}}det")
    assert dets[0].findtext(f".//{{{NS}}}ICMS00/{{{NS}}}pICMS") == "17.0000"
    assert dets[0].findtext(f".//{{{NS}}}PISAliq/{{{NS}}}vPIS") == "1.65"
    assert dets[1].findtext(f".//{{{NS}}}ICMS20/{{{NS}}}pRedBC") == "33.3300"
    assert dets[1].findtext(f".//{{{NS}}}ICMS20/{{{NS}}}orig") == "1"
    assert dets[1].find(f".//{{{NS}}}PISNT") is not None
    assert dets[1].findtext(f".//{{{NS}}}COFINSOutr/{{{NS}}}vCOFINS") == "0.30"
    assert dets[2].find(f".//{{{NS}}}ICMS40") is not None
    assert dets[2].find(f".//{{{NS}}}PISOutr") is not None
    assert dets[2].find(f".//{{{NS}}}COFINSNT") is not None
    tot = raiz.find(f".//{{{NS}}}ICMSTot")
    esperado = totais(itens)
    assert tot.findtext(f"{{{NS}}}vBC") == f"{esperado['vBC_cents'] / 100:.2f}"
    assert tot.findtext(f"{{{NS}}}vICMS") == f"{esperado['vICMS_cents'] / 100:.2f}"
    assert tot.findtext(f"{{{NS}}}vPIS") == f"{esperado['vPIS_cents'] / 100:.2f}"
    assert tot.findtext(f"{{{NS}}}vCOFINS") == f"{esperado['vCOFINS_cents'] / 100:.2f}"
    assert tot.findtext(f"{{{NS}}}vNF") == f"{esperado['vNF_cents'] / 100:.2f}"
    # ONB-050: hash no cabeçalho é o do corpo servido.
    resumo = hashlib.sha256(xml.content).hexdigest()
    assert xml.headers["X-Sha256"] == resumo and xml.headers["ETag"] == f'"{resumo}"'


async def test_simples_nacional_com_csosn(cliente, tenant_pronto):
    emitente = {**pedido()["emitente"], "crt": "1"}
    _, doc = await _emitido(
        cliente,
        tenant_pronto,
        emitente=emitente,
        itens=[item(ICMS={"orig": "0", "CSOSN": "102"})],
    )
    assert doc["estado"] == "autorizado"
    xml = await cliente.get(
        f"/v2/nfe/documentos/{doc['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    raiz = etree.fromstring(xml.content)
    assert raiz.findtext(f".//{{{NS}}}ICMSSN102/{{{NS}}}CSOSN") == "102"
    assert raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CRT") == "1"


async def test_dh_emi_do_pedido_vai_para_o_xml(cliente, tenant_pronto):
    _, doc = await _emitido(cliente, tenant_pronto, dhEmi="2026-12-10T14:30:00-03:00")
    xml = await cliente.get(
        f"/v2/nfe/documentos/{doc['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert b"<dhEmi>2026-12-10T14:30:00-03:00</dhEmi>" in xml.content


async def test_nfce_em_simulacao_autoriza_com_modelo_65_na_chave(cliente, tenant_pronto):
    corpo = pedido_nfce()
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo="nfce")
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "autorizado" and doc["chave"][20:22] == "65"


async def test_nfce_sem_o_grupo_nfce_diz_que_ele_pode_ser_vazio(cliente, tenant_pronto):
    corpo = pedido_nfce()
    del corpo["nfce"]
    recusada = await _emitir(cliente, tenant_pronto, corpo, modelo="nfce")

    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["detalhes"] == [
        {"campo": "nfce", "esperado": "obrigatório no modelo 65 (`{}` usa as URLs oficiais da UF)"}
    ]
    aceita = await _emitir(cliente, tenant_pronto, {**corpo, "nfce": {}}, modelo="nfce")
    assert aceita.status_code == 201, aceita.text


@pytest.mark.parametrize(
    ("cenario", "estado", "cstat", "classe"),
    [
        ("rejeitar", "rejeitado", "999", "NAO_CATALOGADO"),
        ("denegar", "denegado", "302", "DENEGADO"),
    ],
)
async def test_rejeicao_e_denegacao_sao_estado_nao_erro_http(
    cliente, tenant_pronto, cenario, estado, cstat, classe
):
    """ONB-033: a recusa da autoridade é estado do documento com cStat/xMotivo literais."""
    _, doc = await _emitido(cliente, tenant_pronto, cenario_simulacao=cenario)
    assert doc["estado"] == estado
    assert doc["rejeicao"]["cStat"] == cstat and doc["rejeicao"]["xMotivo"].startswith("SIMULACAO")
    assert doc["rejeicao"]["orientacao"]["classe"] == classe
    assert doc["prova"]["nProt"] is None


# ------------------------------------------------------------------ idempotência (ONB-020/021)


async def test_mesma_referencia_e_mesmo_corpo_devolve_o_mesmo_documento(
    cliente, tenant_pronto, sessao_db
):
    corpo, doc = await _emitido(cliente, tenant_pronto)
    repetido = await _emitir(cliente, tenant_pronto, corpo)
    assert repetido.status_code == 200
    assert repetido.json()["ja_existia"] is True and repetido.json()["chave"] == doc["chave"]
    total = await sessao_db.scalar(
        select(FiscalDocument.id).where(FiscalDocument.chave == doc["chave"])
    )
    assert total is not None


async def test_mesma_referencia_com_corpo_diferente_e_conflito(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    outro = {**corpo, "natOp": "OUTRA NATUREZA"}
    resposta = await _emitir(cliente, tenant_pronto, outro)
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert resposta.json()["hash_guardado"] != resposta.json()["hash_recebido"]


async def test_cabecalho_diferente_da_referencia_e_recusado(cliente, tenant_pronto):
    corpo = pedido()
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": referencia()},
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"


async def test_orientacao_de_espera_bate_com_o_que_a_rota_faz(
    cliente, tenant_pronto, transporte_falso
):
    """108 manda esperar e tentar de novo; na emissão, a mesma referência só devolve o gravado."""
    enviados = []

    async def paralisado(*, url, corpo, timeout_s):
        enviados.append(corpo)
        return _resposta_homologacao(corpo, cstat="108")

    transporte_falso["impl"] = paralisado
    corpo = pedido(ambiente="homologacao")
    primeira = await _emitir(cliente, tenant_pronto, corpo)
    assert primeira.status_code == 201, primeira.text
    rejeicao = primeira.json()["rejeicao"]
    orientacao = rejeicao["orientacao"]
    assert primeira.json()["estado"] == "rejeitado" and rejeicao["cStat"] == "108"
    assert orientacao["classe"] == "ESPERAR" and orientacao["retentavel"] is True
    assert "referência nova" in orientacao["acao"] and "substitui_referencia" in orientacao["acao"]

    repetida = await _emitir(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert len(enviados) == 1, "a mesma referência não pode falar com o autorizador de novo"

    nova = pedido(ambiente="homologacao", substitui_referencia=corpo["referencia"])
    tentativa = await _emitir(cliente, tenant_pronto, nova)
    assert tentativa.status_code == 201 and len(enviados) == 2
    assert tentativa.json()["substitui_referencia"] == corpo["referencia"]


async def test_tentativa_nova_de_rejeitado_usa_substitui_referencia(cliente, tenant_pronto):
    """ONB-021: sem "referência queimada" — a tentativa nova liga-se à anterior."""
    anterior, rejeitado = await _emitido(cliente, tenant_pronto, cenario_simulacao="rejeitar")
    _, novo = await _emitido(cliente, tenant_pronto, substitui_referencia=anterior["referencia"])
    assert novo["estado"] == "autorizado"
    assert novo["substitui_referencia"] == rejeitado["referencia"]


async def test_substituir_documento_autorizado_e_recusado(cliente, tenant_pronto):
    anterior, _ = await _emitido(cliente, tenant_pronto)
    corpo = pedido(substitui_referencia=anterior["referencia"])
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"


async def test_substituir_referencia_inexistente_e_recusado(cliente, tenant_pronto):
    corpo = pedido(substitui_referencia=referencia())
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_xml_recusado_pelo_xsd_e_422_e_nao_queima_a_referencia(cliente, tenant_pronto):
    """O XSD oficial é a última barreira: espaço nas pontas do `natOp` viola o tipo do leiaute."""
    corpo = pedido(natOp=" VENDA")
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"
    corpo["natOp"] = "VENDA"
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 201


async def test_pedido_invalido_nao_queima_a_referencia(cliente, tenant_pronto):
    corpo = pedido()
    corpo["total"]["vNF_cents"] += 1
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 422
    corpo["total"]["vNF_cents"] -= 1
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 201


# ------------------------------------------------------------------ ambientes e acesso (ONB-070/072/074)


async def test_producao_nao_habilitada(cliente, tenant_pronto):
    resposta = await _emitir(cliente, tenant_pronto, pedido(ambiente="producao"))
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"


async def test_simulacao_desligada_recusa(cliente, tenant_pronto, app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        simulacao_fiscal_habilitada=False
    )
    try:
        resposta = await _emitir(cliente, tenant_pronto, pedido())
    finally:
        app_teste.dependency_overrides.pop(get_settings, None)
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "SIMULACAO_FISCAL_DESABILITADA"


async def test_chave_sem_escopo_explicito_nao_emite(cliente, tenant_pronto):
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"legado-{referencia()[:8]}", "nome": "Tenant Legado"}
    )
    corpo = pedido()
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers={"X-API-Key": criado.json()["api_key"], "Idempotency-Key": corpo["referencia"]},
    )
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_sem_certificado(cliente, transporte_falso):
    from tests.nfe_comum import tenant_com_escopo

    dados = await tenant_com_escopo(cliente)
    resposta = await _emitir(cliente, dados, pedido())
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"


async def test_cnpj_base_do_certificado_diferente_do_emitente(cliente, tenant_pronto):
    # ONB-072: certificado escolhido pelo CNPJ-base; divergente é 422 antes de transmitir.
    emitente = {**pedido()["emitente"], "cnpj": "99888777000100"}
    resposta = await _emitir(cliente, tenant_pronto, pedido(emitente=emitente))
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"


async def test_isolamento_entre_tenants(cliente, tenant_pronto, transporte_falso):
    from tests.nfe_comum import tenant_com_escopo

    corpo, _ = await _emitido(cliente, tenant_pronto)
    outro = await tenant_com_escopo(cliente)
    for rota in ("", "/xml", "/eventos"):
        resposta = await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}{rota}", headers=outro["cabecalho"]
        )
        assert resposta.status_code == 404
    # Escrita também falha fechada: outro tenant não reconsulta nem pede evento.
    reconsulta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=outro["cabecalho"]
    )
    assert reconsulta.status_code == 404
    evento, _ = await _evento(cliente, outro, corpo["referencia"])
    assert evento.status_code == 404
    proprio = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert proprio.json()["estado"] == "autorizado"


async def test_sem_chave_de_api_e_401(cliente):
    corpo = pedido()
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers={"Idempotency-Key": corpo["referencia"]}
    )
    assert resposta.status_code == 401


@pytest.mark.parametrize(
    ("erro", "codigo"),
    [
        (CotaDeEmissaoExcedida(retry_after_s=7), "COTA_EXCEDIDA"),
        (LimitadorIndisponivel(retry_after_s=3), "LIMITADOR_INDISPONIVEL"),
    ],
)
async def test_cota(cliente, tenant_pronto, app_teste, erro, codigo):
    class Cota:
        async def verificar(self, chave):
            raise erro

    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: Cota()
    try:
        resposta = await _emitir(cliente, tenant_pronto, pedido())
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)
    assert resposta.json()["codigo"] == codigo
    assert resposta.headers["retry-after"] == str(erro.retry_after_s)


# ------------------------------------------------------------------ falha de envio e reconsulta


async def test_sem_resposta_vira_situacao_incerta_e_reconsulta_resolve(cliente, tenant_pronto):
    """ONB-021/080: timeout depois de enviar → 504 com `pode_ter_sido_processada`; nunca reenvia."""
    corpo = pedido(cenario_simulacao="sem_resposta")
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    assert resposta.json()["pode_ter_sido_processada"] is True
    cab = tenant_pronto["cabecalho"]
    consulta = await cliente.get(f"/v2/nfe/documentos/{corpo['referencia']}", headers=cab)
    assert consulta.json()["estado"] == "situacao_incerta" and consulta.json()["chave"]
    assert (await _emitir(cliente, tenant_pronto, corpo)).json()["ja_existia"] is True
    reconsulta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=cab
    )
    assert reconsulta.status_code == 200
    assert reconsulta.json()["estado"] == "erro_envio"
    assert reconsulta.json()["rejeicao"]["cStat"] == "217"
    # Terminou sem nota: agora pode ser substituída por tentativa nova.
    _, novo = await _emitido(cliente, tenant_pronto, substitui_referencia=corpo["referencia"])
    assert novo["estado"] == "autorizado"


async def test_circuito_aberto_e_erro_envio_sem_documento(cliente, tenant_pronto):
    _abrir("simulador:autorizacao")
    corpo = pedido()
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 504
    assert resposta.json()["pode_ter_sido_processada"] is False
    consulta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.json()["estado"] == "erro_envio" and consulta.json()["chave"] is None
    reconsulta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert reconsulta.json()["estado"] == "erro_envio"

    # Repetir o mesmo pedido só devolve o gravado, sem transmitir: a ação do catálogo precisa dizer o caminho.
    repetida = await _emitir(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200, repetida.text
    assert (repetida.json()["ja_existia"], repetida.json()["estado"]) == (True, "erro_envio")
    assert "substitui_referencia" in resposta.json()["proxima_acao"]
    registro_padrao.obter(
        "simulador:autorizacao"
    ).resetar()  # o caminho novo, com o circuito já fechado
    _, novo = await _emitido(cliente, tenant_pronto, substitui_referencia=corpo["referencia"])
    assert novo["estado"] == "autorizado"


async def test_reconsultar_documento_final_nao_vai_a_autoridade(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    reconsulta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert reconsulta.json()["estado"] == "autorizado"


async def test_documento_inexistente(cliente, tenant_pronto):
    cab = tenant_pronto["cabecalho"]
    for resposta in (
        await cliente.get(f"/v2/nfe/documentos/{referencia()}", headers=cab),
        await cliente.post(f"/v2/nfe/documentos/{referencia()}/reconsultar", headers=cab),
    ):
        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_xml_de_documento_sem_prova_e_409(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto, cenario_simulacao="rejeitar")
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"


# ------------------------------------------------------------------ homologação (dublê de transporte)


def _resposta_homologacao(corpo_enviado: bytes, *, cstat: str = "100", tp_amb: str = "2") -> bytes:
    # Recebido agora: o prazo de 24 h do cancelamento conta daqui (não de uma data fixa).
    from tests.contrato_v2_comum import DH as agora

    raiz = etree.fromstring(corpo_enviado)
    chave = raiz.find(f".//{{{NS}}}infNFe").attrib["Id"][3:]
    digest = raiz.findtext(f".//{{{NS_DSIG}}}DigestValue")
    return retorno_nfe(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f"<cUF>52</cUF><dhRecbto>{agora}</dhRecbto>"
        f'<protNFe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>{agora}</dhRecbto>"
        f"<nProt>152260000000001</nProt><digVal>{digest}</digVal><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


async def test_homologacao_autoriza_pela_sefaz_com_prova(cliente, tenant_pronto, transporte_falso):
    async def autorizar(*, url, corpo, timeout_s):
        return _resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    _, doc = await _emitido(cliente, tenant_pronto, ambiente="homologacao")
    assert doc["estado"] == "autorizado" and doc["autoridade"] == "sefaz"
    assert doc["prova"]["nProt"] == "152260000000001"


@pytest.mark.parametrize("campo", ["tpAmb", "dhRecbto"])
async def test_protocolo_incompleto_nao_vira_autorizado(
    campo, cliente, tenant_pronto, transporte_falso
):
    """ONB-031: `protNFe` com 100 mas sem `tpAmb` ou sem `dhRecbto` não é prova completa."""

    async def sem_o_campo(*, url, corpo, timeout_s):
        lote, protocolo = _resposta_homologacao(corpo).split(b"<infProt>")
        tag = campo.encode()
        return lote + b"<infProt>" + re.sub(b"<%s>[^<]+</%s>" % (tag, tag), b"", protocolo)

    transporte_falso["impl"] = sem_o_campo
    _, doc = await _emitido(cliente, tenant_pronto, ambiente="homologacao")
    assert doc["estado"] == "situacao_incerta"
    # A reconsulta que completa (ou não) essa prova está em `test_contrato_v2_reconsulta.py`.


async def test_homologacao_sem_endpoint_e_501(cliente, tenant_pronto):
    corpo = pedido_nfce(ambiente="homologacao")
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo="nfce")
    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


async def test_lote_em_processamento_e_reconsulta_com_autorizacao(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    for servico in (ServicoSefaz.NFE_CONSULTA_PROTOCOLO,):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                ambiente="2",
                servico=servico,
                url="https://homologacao.sefaz.invalida/nfe/consulta",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()
    transporte_falso["resposta"] = retorno_nfe(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>103</cStat>"
        "<xMotivo>Lote recebido com sucesso</xMotivo><cUF>52</cUF>"
        "<dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto>"
        "<infRec><nRec>521000000000001</nRec><tMed>1</tMed></infRec>"
    )
    corpo, doc = await _emitido(cliente, tenant_pronto, ambiente="homologacao")
    assert doc["estado"] == "processando" and doc["rejeicao"] is None

    xml_assinado = await sessao_db.scalar(
        select(FiscalDocument.xml_assinado).where(FiscalDocument.chave == doc["chave"])
    )
    digest = etree.fromstring(xml_assinado.encode()).findtext(f".//{{{NS_DSIG}}}DigestValue")
    chave = doc["chave"]

    def situacao(cstat: str, com_protocolo: bool) -> bytes:
        protocolo = (
            f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto>"
            f"<nProt>152260000000002</nProt><digVal>{digest}</digVal><cStat>100</cStat>"
            "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
            if com_protocolo
            else ""
        )
        return (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + (
                f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
                f"<cStat>{cstat}</cStat><xMotivo>Situacao</xMotivo><cUF>52</cUF>"
                f"<dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto><chNFe>{chave}</chNFe>{protocolo}"
                "</retConsSitNFe>"
            ).encode()
            + b"</soap:Body></soap:Envelope>"
        )

    cab = tenant_pronto["cabecalho"]
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar"
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = situacao("105", False)
    assert (await cliente.post(rota, headers=cab)).json()["estado"] == "processando"

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    falha = await cliente.post(rota, headers=cab)
    assert falha.status_code == 504 and falha.json()["pode_ter_sido_processada"] is True

    transporte_falso["impl"] = None
    transporte_falso["resposta"] = situacao("100", True)
    resolvido = (await cliente.post(rota, headers=cab)).json()
    assert resolvido["estado"] == "autorizado"
    assert resolvido["prova"]["nProt"] == "152260000000002"


async def test_reconsulta_com_protocolo_de_outro_ambiente_fica_incerta(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    from app.api.v2 import documentos

    async def falsa(*args, chave, **kwargs):
        do_documento = await sessao_db.scalar(
            select(FiscalDocument.id).where(FiscalDocument.chave == chave)
        )

        class R:
            documento_id = do_documento
            autorizada = True
            cstat = "100"
            motivo = None

        return R()

    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>103</cStat><xMotivo>Lote recebido</xMotivo><infRec><nRec>521</nRec></infRec>"
    )
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            url="https://homologacao.sefaz.invalida/nfe/consulta",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()
    corpo, _ = await _emitido(cliente, tenant_pronto, ambiente="homologacao")
    monkeypatch.setattr(documentos, "reconciliar", falsa)
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    # A "autorização" sem nfeProc gravado não tem prova: continua incerta, nunca autorizado.
    assert resposta.json()["estado"] == "situacao_incerta"


def _consulta_nao_consta(corpo_enviado: bytes) -> bytes:
    chave = etree.fromstring(corpo_enviado).findtext(f".//{{{NS}}}chNFe")
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + (
            f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            "<cStat>217</cStat><xMotivo>NF-e nao consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>52</cUF><dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto><chNFe>{chave}</chNFe>"
            "</retConsSitNFe>"
        ).encode()
        + b"</soap:Body></soap:Envelope>"
    )


async def _consulta_cadastrada(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            url="https://homologacao.sefaz.invalida/nfe/consulta",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def test_reconsulta_durante_a_emissao_nao_libera_a_referencia(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Corrida real: a reconsulta chega enquanto a emissão original ainda espera a SEFAZ.

    A emissão grava `processando` e faz commit antes da rede; a consulta responde 217 porque o lote ainda
    não chegou. Esse 217 não prova nada: o estado fica `processando`, a substituição é recusada e, quando
    a emissão volta, o documento é autorizado. Sem a correção, a referência virava `erro_envio` e uma
    segunda nota podia ser emitida para a mesma venda.
    """
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    corpo = pedido(ambiente="homologacao")
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar"
    no_meio: dict[str, object] = {}

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if b"consSitNFe" in corpo:
            return _consulta_nao_consta(corpo)
        reconsulta = await cliente.post(rota, headers=cab)
        no_meio["reconsulta"] = reconsulta.json()
        substituta = pedido(ambiente="homologacao", substitui_referencia=corpo_pedido["referencia"])
        no_meio["substituta"] = await _emitir(cliente, tenant_pronto, substituta)
        return _resposta_homologacao(corpo)

    corpo_pedido = corpo
    transporte_falso["impl"] = sefaz
    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert no_meio["reconsulta"]["estado"] == "processando"
    assert no_meio["reconsulta"]["rejeicao"] is None
    substituta = no_meio["substituta"]
    assert substituta.status_code == 409
    assert substituta.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert resposta.status_code == 201 and resposta.json()["estado"] == "autorizado"


async def test_reconsulta_217_de_emissao_abandonada_libera_a_referencia(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """`processando` parado além do teto: a emissão morreu sem gravar desfecho e o 217 vale."""
    await _consulta_cadastrada(sessao_db)
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>103</cStat><xMotivo>Lote recebido</xMotivo><infRec><nRec>521</nRec></infRec>"
    )
    corpo, doc = await _emitido(cliente, tenant_pronto, ambiente="homologacao")
    assert doc["estado"] == "processando"

    async def nao_consta(*, url, corpo: bytes, timeout_s):
        return _consulta_nao_consta(corpo)

    transporte_falso["impl"] = nao_consta
    cab = tenant_pronto["cabecalho"]
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar"
    recente = (await cliente.post(rota, headers=cab)).json()
    assert recente["estado"] == "processando" and recente["rejeicao"] is None

    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(updated_at=datetime.now(UTC) - timedelta(minutes=11))
    )
    await sessao_db.commit()
    antiga = (await cliente.post(rota, headers=cab)).json()
    assert antiga["estado"] == "erro_envio"
    assert antiga["rejeicao"]["cStat"] == "217"


# ------------------------------------------------------------------ eventos (ONB-040/041/052)


async def _evento(cliente, tenant, ref, modelo="nfe", **corpo):
    padrao = {
        "tipo": "cancelamento",
        "idempotencia": referencia(),
        "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
    }
    padrao.update(corpo)
    return await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/eventos", json=padrao, headers=tenant["cabecalho"]
    ), padrao


async def test_cancelamento_registra_com_protocolo_e_xml_do_evento(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    ref = corpo["referencia"]
    resposta, pedido_evento = await _evento(cliente, tenant_pronto, ref)
    assert resposta.status_code == 201, resposta.text
    evento = resposta.json()
    assert evento["estado"] == "registrado" and evento["sequencia"] == 1
    assert evento["prova_evento"]["cStat"] == "135" and len(evento["prova_evento"]["nProt"]) == 15
    assert evento["prova_evento"]["tpEvento"] == "110111" and evento["prova_evento"]["dhRegEvento"]
    cab = tenant_pronto["cabecalho"]
    doc = (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()
    assert doc["estado"] == "cancelado"
    # XML do documento continua servido; XML do evento é procEventoNFe com o protocolo.
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}/xml", headers=cab)).status_code == 200
    xml = await cliente.get(f"/v2/nfe/documentos/{ref}/eventos/cancelamento/1/xml", headers=cab)
    assert xml.status_code == 200
    raiz = etree.fromstring(xml.content)
    assert raiz.tag == f"{{{NS}}}procEventoNFe"
    assert raiz.find(f"{{{NS}}}evento") is not None and raiz.find(f"{{{NS}}}retEvento") is not None
    assert xml.headers["X-Sha256"] == hashlib.sha256(xml.content).hexdigest()
    # Repetir com a mesma chave devolve o mesmo evento; com corpo diferente, conflito.
    repetido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos", json=pedido_evento, headers=cab
    )
    assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
    diferente = {**pedido_evento, "dados": {"justificativa": "Outra justificativa qualquer aqui"}}
    conflito = await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=diferente, headers=cab)
    assert conflito.status_code == 409 and conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    # Cancelado não cancela de novo.
    de_novo, _ = await _evento(cliente, tenant_pronto, ref)
    assert de_novo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    linha = (await cliente.get(f"/v2/nfe/documentos/{ref}/eventos", headers=cab)).json()
    assert [e["tipo"] for e in linha] == ["cancelamento"]


async def test_carta_de_correcao_nao_muda_o_estado(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    resposta, _ = await _evento(
        cliente,
        tenant_pronto,
        corpo["referencia"],
        tipo="carta_correcao",
        dados={"correcao": "Corrigir o endereco do destinatario para Rua C"},
    )
    assert resposta.json()["estado"] == "registrado"
    doc = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert doc.json()["estado"] == "autorizado"


async def test_cancelamento_de_nfce(cliente, tenant_pronto):
    # ONB-111: cancelamento da NFC-e transmitido pelo `/v2`.
    corpo = pedido_nfce()
    assert (await _emitir(cliente, tenant_pronto, corpo, modelo="nfce")).status_code == 201
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"], modelo="nfce")
    assert resposta.json()["estado"] == "registrado"


@pytest.mark.parametrize(
    ("tipo", "status", "codigo"),
    [
        ("encerramento", 422, "EVENTO_INEXISTENTE_NO_MODELO"),
        ("epec", 409, "CAPACIDADE_INDISPONIVEL"),
    ],
)
async def test_evento_fora_do_catalogo(cliente, tenant_pronto, tipo, status, codigo):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"], tipo=tipo)
    assert resposta.status_code == status and resposta.json()["codigo"] == codigo


async def test_evento_de_referencia_inexistente(cliente, tenant_pronto):
    resposta, _ = await _evento(cliente, tenant_pronto, referencia())
    assert resposta.status_code == 404


async def test_evento_sem_texto_obrigatorio(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"], dados={})
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"


@pytest.mark.parametrize(
    ("tipo", "dados", "limites"),
    [
        ("cancelamento", {"justificativa": "abc"}, "15 a 255"),
        ("cancelamento", {"justificativa": "x" * 256}, "15 a 255"),
        ("cancelamento", {"justificativa": "   curta demais    "}, "15 a 255"),
        ("carta_correcao", {"correcao": "abc"}, "15 a 1000"),
        ("carta_correcao", {"correcao": "x" * 1001}, "15 a 1000"),
    ],
)
async def test_texto_do_evento_fora_do_leiaute_e_422_sem_gravar_nada(
    cliente, tenant_pronto, tipo, dados, limites
):
    """Texto inválido é recusado antes de gravar o registro de idempotência: nada fica incerto."""
    corpo, _ = await _emitido(cliente, tenant_pronto)
    ref = corpo["referencia"]
    resposta, pedido_evento = await _evento(cliente, tenant_pronto, ref, tipo=tipo, dados=dados)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert limites in resposta.json()["detail"]
    # A mesma idempotência, agora com texto válido, segue o caminho normal (nada ficou preso).
    campo = next(iter(dados))
    valido = {campo: "Texto valido com mais de quinze caracteres"}
    repetido, _ = await _evento(
        cliente,
        tenant_pronto,
        ref,
        tipo=tipo,
        idempotencia=pedido_evento["idempotencia"],
        dados=valido,
    )
    assert repetido.status_code == 201, repetido.text
    assert repetido.json()["estado"] == "registrado"
    lista = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos", headers=tenant_pronto["cabecalho"]
    )
    assert [e["estado"] for e in lista.json()] == ["registrado"]


async def test_evento_recusado_na_validacao_local_nao_fica_incerto(
    cliente, tenant_pronto, monkeypatch
):
    """Defesa em profundidade: se a montagem do evento falhar na validação local, nada saiu."""
    from app.nfe import evento_servico
    from app.nfe.validacao import ErroValidacaoNFe

    corpo, _ = await _emitido(cliente, tenant_pronto)
    original = evento_servico.registrar

    async def recusa(*args, **kwargs):
        raise ErroValidacaoNFe("CNPJ do autor do evento inválido")

    monkeypatch.setattr(evento_servico, "registrar", recusa)
    resposta, pedido_evento = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"

    monkeypatch.setattr(evento_servico, "registrar", original)
    repetido, _ = await _evento(
        cliente, tenant_pronto, corpo["referencia"], idempotencia=pedido_evento["idempotencia"]
    )
    assert repetido.status_code == 201 and repetido.json()["estado"] == "registrado"


async def test_cancelamento_fora_do_prazo(cliente, tenant_pronto, sessao_db):
    corpo, doc = await _emitido(cliente, tenant_pronto)
    antigo = (datetime.now(UTC) - timedelta(hours=25)).astimezone().isoformat(timespec="seconds")
    xml = await sessao_db.scalar(
        select(FiscalDocument.xml_autorizado).where(FiscalDocument.chave == doc["chave"])
    )
    novo = xml.replace(doc["prova"]["dhRecbto"], antigo)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == doc["chave"])
        .values(xml_autorizado=novo)
    )
    await sessao_db.commit()
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "EVENTO_FORA_DO_PRAZO"
    assert resposta.json()["prazo_horas"] == 24


async def test_evento_rejeitado_pela_autoridade(cliente, tenant_pronto, transporte_falso):
    async def autorizar(*, url, corpo, timeout_s):
        return _resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    corpo, doc = await _emitido(cliente, tenant_pronto, ambiente="homologacao")

    async def recusar(*, url, corpo, timeout_s):
        return retorno_evento(chave=doc["chave"], cstat="580", motivo="Rejeicao de teste")

    transporte_falso["impl"] = recusar
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.status_code == 201
    evento = resposta.json()
    assert evento["estado"] == "rejeitado" and evento["rejeicao"]["cStat"] == "580"
    assert evento["rejeicao"]["orientacao"]["causa"] == "O evento exige uma NF-e autorizada"
    assert evento["rejeicao"]["orientacao"]["retentavel"] is False
    assert evento["sequencia"] is None and evento["prova_evento"]["nProt"] is None
    sem_xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    assert sem_xml.status_code == 409


async def test_evento_sem_resposta_e_504_incerto(cliente, tenant_pronto, transporte_falso):
    async def autorizar(*, url, corpo, timeout_s):
        return _resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    corpo, _ = await _emitido(cliente, tenant_pronto, ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta, pedido_evento = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    repetido = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json=pedido_evento,
        headers=tenant_pronto["cabecalho"],
    )
    assert repetido.json()["estado"] == "situacao_incerta"


async def test_evento_com_circuito_aberto_libera_a_idempotencia(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    _abrir("simulador:evento")
    resposta, pedido_evento = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is False
    registro_padrao.obter("simulador:evento").resetar()
    de_novo = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json=pedido_evento,
        headers=tenant_pronto["cabecalho"],
    )
    assert de_novo.status_code == 201


async def test_xml_de_evento_inexistente(cliente, tenant_pronto):
    corpo, _ = await _emitido(cliente, tenant_pronto)
    cab = tenant_pronto["cabecalho"]
    for rota in ("cancelamento/1", "inventado/1"):
        resposta = await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{rota}/xml", headers=cab
        )
        assert resposta.status_code == 409
    _abrir("simulador:autorizacao")
    sem_doc = pedido()
    await _emitir(cliente, tenant_pronto, sem_doc)
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{sem_doc['referencia']}/eventos/cancelamento/1/xml", headers=cab
    )
    assert resposta.status_code == 409


# ------------------------------------------------------------------ webhook (ONB-060)


async def test_aviso_de_webhook_tem_corpo_minimo_e_sequencia_crescente(
    cliente, tenant_pronto, sessao_db
):
    cab = tenant_pronto["cabecalho"]
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    assert configurado.status_code in (200, 201), configurado.text
    corpo, _ = await _emitido(cliente, tenant_pronto)
    await _evento(cliente, tenant_pronto, corpo["referencia"])
    entregas = (
        await sessao_db.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at))
    ).all()
    avisos = [e.payload for e in entregas if e.payload.get("referencia") == corpo["referencia"]]
    assert [a["sequencia_aviso"] for a in avisos] == [1, 2, 3]
    assert [a["estado"] for a in avisos] == ["autorizado", "cancelamento_pendente", "cancelado"]
    assert {e.tipo_evento for e in entregas} >= {"documento.estado_alterado", "evento.registrado"}
    # Corpo mínimo: sem XML, sem dado de pessoa, só o que manda reconsultar.
    assert set(avisos[0]) == {"modelo", "referencia", "estado", "sequencia_aviso", "ocorrido_em"}
    assert "documento" not in json.dumps(avisos)
    registro = await sessao_db.scalar(
        select(DocumentoV2).where(DocumentoV2.referencia == corpo["referencia"])
    )
    assert registro.sequencia_aviso == 3


async def test_evento_sem_prova_gravada_fica_incerto_e_nao_cancela(
    cliente, tenant_pronto, monkeypatch
):
    """Achado crítico da revisão DeepSeek: sem `NfeEvento` gravado não há "registrado" nem "cancelado"."""
    from app.api.v2 import documentos
    from app.nfe.evento_servico import ResultadoRegistro

    corpo, doc = await _emitido(cliente, tenant_pronto)

    async def sem_gravar(*args, **kwargs):
        return ResultadoRegistro(
            chave=doc["chave"],
            tipo_evento="110111",
            sequencia=1,
            cstat="135",
            motivo=None,
            protocolo="135260000000099",
            proc_evento=None,
            ja_estava_registrado=False,
        )

    monkeypatch.setattr(documentos.evento_servico, "registrar", sem_gravar)
    resposta, _ = await _evento(cliente, tenant_pronto, corpo["referencia"])
    assert resposta.json()["estado"] == "situacao_incerta"
    consulta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.json()["estado"] == "cancelamento_pendente"
