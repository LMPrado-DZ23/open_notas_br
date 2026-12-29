"""Contrato v2 de CT-e, CT-e OS, CT-e Simplificado e MDF-e (ONB-140 a 144, 150, 151, 160, 170, 171, 173, 174).

Pelas rotas, com PostgreSQL real e autorizador falso que conta cada envio. Cada teste cita a ONB que prova.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import MOTORES_PROPRIOS
from app.contrato_v2.modelos import MODELOS as CATALOGO
from app.contrato_v2.modelos import ModeloV2
from app.core import resiliencia
from app.core.cota_emissao import EmissaoCota
from app.danfe.comum import TEXTO_CTE_CONTINGENCIA, TEXTO_MDFE_CONTINGENCIA
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select, update

from tests.contingencia_v2_comum import (
    avisos,
    com_webhook,
    retransmissao_no_meio,
    rodar_worker,
)
from tests.contrato_v2_transportes_comum import (
    CODIGO,
    JUSTIFICATIVA,
    MODELOS,
    Autorizador,
    DocumentoV2,
    EventoV2,
    autorizado,
    cab,
    contar,
    emitir,
    envelhecer,
    gravar,
    ler,
    linha,
    pedido,
    pedir,
    preparar,
    referencia,
)
from tests.golden_pdf import colapsar, faixa_em_toda_folha, texto_normalizado
from tests.test_contingencia_cte import _linha_ws, ret_status

CANCELAR = {"justificativa": JUSTIFICATIVA}


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    """Nada travado no banco durante a rede: aqui o aviso do vigia também falha."""
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


async def _proximo(modelo: str) -> int | None:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(
            select(NumeracaoIdentidade.proximo_numero).where(
                NumeracaoIdentidade.modelo == int(CODIGO[modelo])
            )
        )


# ---------------------------------------------------------------------------- emissão


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_020_030_031_032_emite_com_prova_e_le_de_volta(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-003/020/023/030/031/032 (ONB-140, 150, 160, 170): número e chave do serviço, estado com prova separada."""
    corpo = pedido(modelo)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)

    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["autoridade"], doc["ambiente"]) == (
        "autorizado",
        "sefaz",
        "homologacao",
    )
    assert doc["numero"] == 1 and doc["chave"][20:22] == CODIGO[modelo]
    prova = doc["prova"]
    assert (prova["cStat"], prova["chave"], prova["tpAmb"]) == ("100", doc["chave"], "2")
    assert len(prova["nProt"]) == 15 and prova["dhRecbto"]
    assert doc["rejeicao"] is None and doc["calculo"] == corpo["calculo"]
    assert doc["leiaute"] == MOTORES_PROPRIOS[ModeloV2(modelo)].leiaute

    lido = await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{corpo['referencia']}")
    assert lido.status_code == 200 and lido.json() == doc
    gravado = await linha(FiscalDocument)
    assert gravado.chave == doc["chave"] and gravado.protocolo == prova["nProt"]


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_repeticao_devolve_o_mesmo_e_outro_corpo_e_conflito(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-021 (ONB-141, 174): mesma referência não retransmite; corpo diferente é 409 com os dois hashes."""
    corpo = pedido(modelo)
    primeira = await emitir(cliente, tenant_pronto, modelo, corpo)
    segunda = await emitir(cliente, tenant_pronto, modelo, corpo)
    outro = await emitir(
        cliente,
        tenant_pronto,
        modelo,
        {**corpo, "emitente": {**corpo["emitente"], "nome": "OUTRO NOME"}},
    )

    assert segunda.status_code == 200 and segunda.json() == {**primeira.json(), "ja_existia": True}
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert outro.json()["hash_guardado"] != outro.json()["hash_recebido"]
    assert sefaz.envios["documento"] == 1 and await contar(FiscalDocument) == 1


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_duas_requisicoes_simultaneas_enviam_uma_vez(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-021: a segunda não envia; recebe o documento em processamento (ou já o desfecho)."""
    corpo = pedido(modelo)
    sefaz.espera = asyncio.Event()
    primeira = asyncio.create_task(emitir(cliente, tenant_pronto, modelo, corpo))
    for _ in range(500):
        if sefaz.envios["documento"]:
            break
        await asyncio.sleep(0.01)
    segunda = await emitir(cliente, tenant_pronto, modelo, corpo)
    sefaz.espera.set()
    resposta = await primeira

    assert segunda.status_code == 200, segunda.text
    assert (segunda.json()["estado"], segunda.json()["ja_existia"]) == ("processando", True)
    assert resposta.status_code == 201 and resposta.json()["estado"] == "autorizado"
    assert segunda.json()["chave"] == resposta.json()["chave"]
    assert sefaz.envios["documento"] == 1 and await contar(DocumentoV2) == 1


async def test_onb_020_cabecalho_diferente_da_referencia(cliente, tenant_pronto, sefaz) -> None:
    corpo = pedido("cte")
    resposta = await cliente.post(
        "/v2/cte/documentos",
        json=corpo,
        headers={**cab(tenant_pronto, corpo), "Idempotency-Key": referencia()},
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"


@pytest.mark.parametrize("modelo", MODELOS)
@pytest.mark.parametrize("campo", [{"numero": 5}, {"chave": "5" * 44}, {"inventado": 1}])
async def test_onb_023_numero_e_chave_sao_do_servico(
    campo, modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-023: o cliente não escolhe número nem chave, e campo desconhecido não é ignorado em silêncio."""
    resposta = await emitir(cliente, tenant_pronto, modelo, pedido(modelo, **campo))
    assert resposta.status_code == 422 and next(iter(campo)) in resposta.text
    assert await contar(DocumentoV2) == 0


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_022_033_rejeicao_e_estado_e_a_nova_tentativa_reusa_o_numero(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-021/022/033: rejeitado vem em 201 com o cStat literal; a substituta leva o mesmo número, uma vez só."""
    sefaz.cstat, sefaz.motivo = "203", "Rejeicao: Emissor nao habilitado"
    corpo = pedido(modelo)
    rejeitada = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()
    assert rejeitada["estado"] == "rejeitado" and rejeitada["prova"]["nProt"] is None
    assert rejeitada["rejeicao"]["cStat"] == "203"
    assert rejeitada["rejeicao"]["xMotivo"] == "Rejeicao: Emissor nao habilitado"
    assert "orientacao" in rejeitada["rejeicao"]

    sefaz.cstat = "100"
    nova = pedido(modelo, substitui_referencia=corpo["referencia"])
    emitida = await emitir(cliente, tenant_pronto, modelo, nova)
    assert emitida.status_code == 201, emitida.text
    assert (emitida.json()["estado"], emitida.json()["numero"]) == ("autorizado", 1)
    assert emitida.json()["substitui_referencia"] == corpo["referencia"]
    assert emitida.json()["chave"] != rejeitada["chave"]

    terceira = await emitir(
        cliente, tenant_pronto, modelo, pedido(modelo, substitui_referencia=corpo["referencia"])
    )
    assert terceira.status_code == 409
    assert terceira.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert (await emitir(cliente, tenant_pronto, modelo, pedido(modelo))).json()["numero"] == 2


async def test_onb_022_outra_serie_nao_herda_o_numero(cliente, tenant_pronto, sefaz) -> None:
    sefaz.cstat = "203"
    corpo = pedido("cte", serie=1)
    await emitir(cliente, tenant_pronto, "cte", pedido("cte", serie=2))
    await emitir(cliente, tenant_pronto, "cte", corpo)
    nova = await emitir(
        cliente,
        tenant_pronto,
        "cte",
        pedido("cte", serie=2, substitui_referencia=corpo["referencia"]),
    )
    assert (nova.json()["serie"], nova.json()["numero"]) == (2, 2)


async def test_onb_021_substitui_referencia_inexistente_ou_viva(
    cliente, tenant_pronto, sefaz
) -> None:
    inexistente = await emitir(
        cliente, tenant_pronto, "mdfe", pedido("mdfe", substitui_referencia=referencia())
    )
    assert inexistente.status_code == 422 and "não existe" in inexistente.text
    vivo = await autorizado(cliente, tenant_pronto, "mdfe")
    recusada = await emitir(
        cliente, tenant_pronto, "mdfe", pedido("mdfe", substitui_referencia=vivo["referencia"])
    )
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_030_timeout_e_incerto_e_a_reconsulta_acha_a_prova(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-030/031: a queda depois do envio é 504 e `situacao_incerta`; a reconsulta grava a prova sem reenviar."""
    sefaz.cai = True
    corpo = pedido(modelo)
    caiu = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert caiu.status_code == 504, caiu.text
    assert caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    assert caiu.json()["pode_ter_sido_processada"] is True
    rota = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    incerto = (await ler(cliente, tenant_pronto, rota)).json()
    assert incerto["estado"] == "situacao_incerta" and incerto["rejeicao"] is None
    assert (await ler(cliente, tenant_pronto, f"{rota}/xml")).json()[
        "codigo"
    ] == "DOCUMENTO_SEM_XML_AUTORIZADO"

    reconsultado = await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")
    assert reconsultado.status_code == 200, reconsultado.text
    assert reconsultado.json()["estado"] == "autorizado"
    assert reconsultado.json()["prova"]["chave"] == incerto["chave"]
    assert reconsultado.json()["sequencia_aviso"] == incerto["sequencia_aviso"] + 1
    assert dict(sefaz.envios) == {"documento": 1, "consulta": 1}
    # Final: reconsultar de novo não pergunta nada.
    assert (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).status_code == 200
    assert sefaz.envios["consulta"] == 1


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_nao_consta_so_vale_depois_que_a_emissao_terminou(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-021/022: 217 depois da queda encerra a tentativa e devolve o número à substituta."""
    sefaz.cai, sefaz.processa = True, False
    corpo = pedido(modelo)
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).status_code == 504
    rota = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    depois = (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()
    assert depois["estado"] == "erro_envio" and depois["rejeicao"]["cStat"] == "217"

    sefaz.cai, sefaz.processa = False, True
    nova = pedido(modelo, substitui_referencia=corpo["referencia"])
    assert (await emitir(cliente, tenant_pronto, modelo, nova)).json()["numero"] == 1


async def test_onb_030_processando_em_voo_nao_vira_erro_com_217(
    cliente, tenant_pronto, sefaz
) -> None:
    """O 217 durante o envio não prova nada: o lote pode estar a caminho."""
    corpo = pedido("cte")
    rota = f"/v2/cte/documentos/{corpo['referencia']}"
    vistos: list[str] = []

    async def durante() -> None:
        sefaz.durante = None
        resposta = await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")
        vistos.append(resposta.json()["estado"])

    sefaz.durante = durante
    resposta = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert vistos == ["processando"] and resposta.json()["estado"] == "autorizado"


@pytest.mark.parametrize(("cstat", "reusa"), [("204", True), ("539", False)])
async def test_onb_022_030_duplicidade_e_incerta_e_o_539_prende_o_numero(
    cstat, reusa, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-030/022: duplicidade não é rejeição; com 539 o número é de outro documento e não volta."""
    sefaz.cstat, sefaz.motivo = cstat, "Rejeicao: Duplicidade de CT-e"
    corpo = pedido("cte")
    resposta = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "situacao_incerta"
    assert resposta.json()["rejeicao"]["cStat"] == cstat
    assert (
        await emitir(
            cliente, tenant_pronto, "cte", pedido("cte", substitui_referencia=corpo["referencia"])
        )
    ).json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"

    rota = f"/v2/cte/documentos/{corpo['referencia']}/reconsultar"
    assert (await ler(cliente, tenant_pronto, rota, "post")).json()["estado"] == "erro_envio"
    sefaz.cstat = "100"
    nova = await emitir(
        cliente, tenant_pronto, "cte", pedido("cte", substitui_referencia=corpo["referencia"])
    )
    assert nova.json()["numero"] == (1 if reusa else 2)


@pytest.mark.parametrize("cstat", ["218", "609"])
async def test_onb_022_numero_que_o_autorizador_guarda_nao_volta(
    cstat, cliente, tenant_pronto, sefaz
) -> None:
    """218 (já cancelado) e 609 (já encerrado): o autorizador tem o MDF-e deste número."""
    sefaz.cstat = cstat
    corpo = pedido("mdfe")
    assert (await emitir(cliente, tenant_pronto, "mdfe", corpo)).json()["estado"] == "rejeitado"
    sefaz.cstat = "100"
    nova = pedido("mdfe", substitui_referencia=corpo["referencia"])
    assert (await emitir(cliente, tenant_pronto, "mdfe", nova)).json()["numero"] == 2


async def test_onb_031_100_sem_protocolo_nao_e_autorizado(cliente, tenant_pronto, sefaz) -> None:
    sefaz.com_protocolo = False
    corpo = pedido("mdfe")
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    lido = await ler(cliente, tenant_pronto, f"/v2/mdfe/documentos/{corpo['referencia']}")
    assert lido.json()["estado"] == "situacao_incerta"


async def test_onb_030_lote_em_processamento(cliente, tenant_pronto, sefaz) -> None:
    sefaz.cstat = "103"
    corpo = pedido("cte")
    assert (await emitir(cliente, tenant_pronto, "cte", corpo)).json()["estado"] == "processando"


async def test_onb_031_prova_incompleta_no_gravado_e_incerta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Sem `dhRecbto` a prova da ONB-031 não fecha, mesmo com protocolo: nunca `autorizado`."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    gravado = await linha(FiscalDocument)
    xml = etree.fromstring(gravado.xml_autorizado.encode())
    no = next(xml.iter("{*}dhRecbto"))
    no.getparent().remove(no)
    await sessao_db.execute(
        update(FiscalDocument).values(xml_autorizado=etree.tostring(xml, encoding="unicode"))
    )
    await sessao_db.commit()
    lido = await ler(cliente, tenant_pronto, f"/v2/cte/documentos/{doc['referencia']}")
    assert lido.json()["estado"] == "situacao_incerta" and lido.json()["prova"]["dhRecbto"] is None


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_030_soap_fault_fica_sem_desfecho_e_o_numero_preso(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-022/030: o SOAP Fault não prova que o documento não foi recebido. Fica sem desfecho (504), com o número preso:
    a substituta não sai antes de a reconsulta decidir."""
    sefaz.fault = True
    corpo = pedido(modelo)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 504, resposta.text
    lido = (
        await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{corpo['referencia']}")
    ).json()
    assert (lido["estado"], lido["numero"], lido["prova"]["nProt"]) == ("situacao_incerta", 1, None)

    sefaz.fault = False
    nova = pedido(modelo, substitui_referencia=corpo["referencia"])
    barrada = await emitir(cliente, tenant_pronto, modelo, nova)
    assert barrada.status_code == 409, barrada.text


async def test_onb_022_recusa_local_devolve_o_numero_e_a_referencia(
    cliente, tenant_pronto, sefaz
) -> None:
    """Fora do XSD nada sai: número, registro e referência voltam, e o pedido corrigido usa a mesma referência."""
    corpo = pedido("cte")
    ruim = {**corpo, "emitente": {**corpo["emitente"], "nome": " ESPACO NAS PONTAS "}}
    recusada = await emitir(cliente, tenant_pronto, "cte", ruim)
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "REGRA_LEIAUTE"
    assert await contar(DocumentoV2) == 0 and await contar(FiscalDocument) == 0
    certa = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert certa.status_code == 201 and certa.json()["numero"] == 1


async def test_cota_depois_da_repeticao_e_sem_gastar_numero(
    cliente, tenant_pronto, sefaz, app_teste
) -> None:
    """Cota esgotada: a repetição ainda devolve o documento; a emissão nova é 429 e não deixa número nem registro."""
    cota = EmissaoCota.padrao(limite=1)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    try:
        corpo = pedido("cteos")
        assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 201
        assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 200
        negada = await emitir(cliente, tenant_pronto, "cteos", pedido("cteos"))
        assert negada.status_code == 429 and negada.json()["codigo"] == "COTA_EXCEDIDA"
        assert int(negada.headers["retry-after"]) >= 1
        assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 200
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)
    assert await _proximo("cteos") == 2 and await contar(DocumentoV2) == 1


# ---------------------------------------------------------------------------- ambientes


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_070_simulacao_sem_rede_com_marca_e_eventos(
    modelo, cliente, tenant_pronto, transporte_falso
) -> None:
    """ONB-070: sem endpoint cadastrado e sem chamar o transporte real; a prova sintética é marcada."""

    async def proibido(**_: Any) -> bytes:
        raise AssertionError("a simulação não pode chamar o autorizador")

    transporte_falso["impl"] = proibido
    doc = await autorizado(cliente, tenant_pronto, modelo, ambiente="simulacao")
    assert doc["autoridade"] == "simulador" and doc["prova"]["xMotivo"].startswith("SIMULACAO:")
    assert doc["prova"]["nProt"].startswith("9")
    pdf = await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{doc['referencia']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    evento = await pedir(
        cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR
    )
    assert evento.status_code == 201, evento.text
    assert evento.json()["estado"] == "registrado"


async def test_onb_070_cenarios_da_simulacao(cliente, tenant_pronto, transporte_falso) -> None:
    rejeitado = await emitir(
        cliente,
        tenant_pronto,
        "cte",
        pedido("cte", ambiente="simulacao", cenario_simulacao="rejeitar"),
    )
    assert rejeitado.json()["estado"] == "rejeitado"
    corpo = pedido("cte", ambiente="simulacao", cenario_simulacao="sem_resposta")
    assert (await emitir(cliente, tenant_pronto, "cte", corpo)).status_code == 504
    depois = await ler(
        cliente, tenant_pronto, f"/v2/cte/documentos/{corpo['referencia']}/reconsultar", "post"
    )
    assert depois.json()["estado"] == "erro_envio"
    svc = await emitir(
        cliente, tenant_pronto, "cte", pedido("cte", ambiente="simulacao", tipo_emissao="7")
    )
    assert svc.status_code == 422 and "SVC" in svc.text


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_074_106_producao_travada_por_modelo(
    modelo, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Produção: sem habilitação do modelo é 403; com tudo habilitado, o v2 ainda recusa até a homologação real."""
    corpo = pedido(modelo, ambiente="producao")
    sem = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert sem.status_code == 403
    assert sem.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    from app.db.models.tenant import Tenant

    await sessao_db.execute(
        update(Tenant).values(
            producao_modelos=[CATALOGO[ModeloV2(modelo)].modelo_de_producao],
            api_key_escopos=["leitura", "emissao", "producao"],
        )
    )
    await sessao_db.commit()
    com = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert com.status_code == 409 and com.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert sefaz.envios["documento"] == 0 and await contar(FiscalDocument) == 0


# ---------------------------------------------------------------------------- contingência


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_043_142_173_offline_fica_em_contingencia_ate_a_regularizacao(
    modelo, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """ONB-043/050 (142, 150, 160, 173): o off-line é `em_contingencia`, com XML, e a v1 o regulariza."""
    await com_webhook(cliente, tenant_pronto)
    extra: dict[str, Any] = {"tipo_emissao": "2"}
    if modelo != "mdfe":
        extra["contingencia"] = {
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "Sem conexao com a internet",
        }
    corpo = pedido(modelo, **extra)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "em_contingencia" and doc["chave"][34] == "2"
    assert doc["prova"]["nProt"] is None and sefaz.envios["documento"] == 0
    rota = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    assert (await ler(cliente, tenant_pronto, f"{rota}/xml")).status_code == 200
    assert (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()[
        "estado"
    ] == "em_contingencia"
    assert sefaz.envios["consulta"] == 0

    transmitida = await cliente.post(
        f"/v1/contingencia/{doc['chave']}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    depois = (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()
    assert depois["estado"] == "autorizado" and depois["prova"]["nProt"]
    assert depois["contingencia"]["modalidade"] == "offline"
    assert depois["contingencia"]["situacao"] == "autorizada"
    # ONB-060: a mudança sai na regularização, e não na reconsulta seguinte, com a entrada e a saída da contingência.
    ref = corpo["referencia"]
    assert await avisos(sessao_db, ref) == [
        ("documento.estado_alterado", "em_contingencia"),
        ("contingencia.entrou", "em_contingencia"),
        ("documento.estado_alterado", "autorizado"),
        ("contingencia.saiu", "autorizado"),
    ]


def _offline(modelo: str, **extra: Any) -> dict[str, Any]:
    if modelo != "mdfe":
        extra["contingencia"] = {
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "Sem conexao com a internet",
        }
    return pedido(modelo, tipo_emissao="2", **extra)


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_043_217_depois_da_queda_na_regularizacao_do_transporte(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O 217 não devolve a `erro_envio` o documento off-line que já circula: a substituição daria dois documentos."""
    corpo = _offline(modelo)
    ref = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()["referencia"]
    rota = f"/v2/{modelo}/documentos/{ref}"
    sefaz.cai, sefaz.processa = True, False
    assert (await ler(cliente, tenant_pronto, f"{rota}/regularizar", "post")).status_code == 504
    consultada = (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()
    assert consultada["estado"] == "em_contingencia" and sefaz.envios["consulta"] == 1
    nova = _offline(modelo, substitui_referencia=ref)
    recusada = await emitir(cliente, tenant_pronto, modelo, nova)
    assert recusada.status_code == 409
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    sefaz.cai, sefaz.processa = False, True
    final = await ler(cliente, tenant_pronto, f"{rota}/regularizar", "post")
    assert final.json()["estado"] == "autorizado", final.text


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_043_retransmissao_que_comecou_antes_da_trava_impede_a_substituicao(
    modelo, cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    ref = (await emitir(cliente, tenant_pronto, modelo, _offline(modelo))).json()["referencia"]
    sefaz.cstat = "203"
    rejeitada = await ler(
        cliente, tenant_pronto, f"/v2/{modelo}/documentos/{ref}/regularizar", "post"
    )
    assert rejeitada.json()["estado"] == "rejeitado", rejeitada.text
    sefaz.cstat = "100"
    retransmissao_no_meio(monkeypatch)
    nova = pedido(modelo, substitui_referencia=ref)
    recusada = await emitir(cliente, tenant_pronto, modelo, nova)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert sefaz.envios["documento"] == 1


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_043_worker_regulariza_o_transporte_do_v2(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    ref = (await emitir(cliente, tenant_pronto, modelo, _offline(modelo))).json()["referencia"]
    assert (await rodar_worker(sefaz))["autorizadas"] == 1
    lido = (await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{ref}")).json()
    assert lido["estado"] == "autorizado"


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_051_070_offline_simulado_do_transporte(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A regularização do documento simulado fica no simulador, e o impresso leva a expressão da contingência."""
    corpo = _offline(modelo, ambiente="simulacao")
    ref = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()["referencia"]
    rota = f"/v2/{modelo}/documentos/{ref}"
    pdf = await ler(cliente, tenant_pronto, f"{rota}/pdf")
    texto = colapsar(texto_normalizado(pdf.content))
    assert faixa_em_toda_folha(pdf.content)
    assert (TEXTO_MDFE_CONTINGENCIA if modelo == "mdfe" else TEXTO_CTE_CONTINGENCIA) in texto
    assert pedido(modelo)["emitente"]["cnpj"][:2] in texto
    final = await ler(cliente, tenant_pronto, f"{rota}/regularizar", "post")
    assert final.json()["estado"] == "autorizado", final.text
    assert sum(sefaz.envios.values()) == 0


async def test_onb_043_142_svc_do_cte_pelo_v2(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """SVC-SP (tpEmis 8) em GO: status 113 e autorização na SVC, sem passar por `em_contingencia`."""
    chamadas: list[str] = []
    base = Autorizador()
    for servico in (ServicoSefaz.CTE_STATUS, ServicoSefaz.CTE_RECEPCAO_SINC):
        sessao_db.add(_linha_ws("57", "SP", servico, f"https://svsp.invalido/{servico}", "SVSP"))
    await sessao_db.commit()

    async def svc(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas.append(url.rsplit("/", 1)[-1])
        if b"consStatServ" in corpo:
            return ret_status("113")
        return await base(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = svc
    corpo = pedido("cte", tipo_emissao="8")
    doc = (await emitir(cliente, tenant_pronto, "cte", corpo)).json()
    assert doc["estado"] == "autorizado" and doc["chave"][34] == "8", doc
    assert (doc["contingencia"]["modalidade"], doc["contingencia"]["autorizador"]) == (
        "svc",
        "SVC-SP",
    )
    assert chamadas == ["CTeStatusServico", "CTeRecepcaoSinc"]


# ---------------------------------------------------------------------------- xml e pdf


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_050_051_xml_e_pdf_com_hash(modelo, cliente, tenant_pronto, sefaz) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}"
    xml = await ler(cliente, tenant_pronto, f"{rota}/xml")
    resumo = hashlib.sha256(xml.content).hexdigest()
    assert xml.headers["x-sha256"] == resumo and xml.headers["etag"] == f'"{resumo}"'
    assert etree.QName(etree.fromstring(xml.content)).localname in (
        "cteProc",
        "cteOSProc",
        "cteSimpProc",
        "mdfeProc",
    )
    pdf = await ler(cliente, tenant_pronto, f"{rota}/pdf")
    assert pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    igual = await cliente.get(
        f"{rota}/pdf",
        headers={**tenant_pronto["cabecalho"], "If-None-Match": pdf.headers["etag"]},
    )
    assert igual.status_code == 304 and igual.content == b""


async def test_onb_051_pdf_sem_xml_e_xml_ilegivel(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    from app.api.v1 import transportes_transmissao
    from app.core.circuit import CircuitoAberto

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    # Circuito aberto: nada saiu, e o documento volta ao que era, sem XML.
    monkeypatch.setattr(transportes_transmissao, "executar", aberto)
    corpo = pedido("cte")
    await emitir(cliente, tenant_pronto, "cte", corpo)
    monkeypatch.undo()
    rota = f"/v2/cte/documentos/{corpo['referencia']}/pdf"
    sem = await ler(cliente, tenant_pronto, rota)
    assert sem.status_code == 409 and sem.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
    await sessao_db.execute(update(FiscalDocument).values(xml_assinado="<quebrado"))
    await sessao_db.commit()
    ruim = await ler(cliente, tenant_pronto, rota)
    assert ruim.status_code == 409 and ruim.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


async def test_referencia_de_outro_tenant_ou_de_outro_modelo_e_404(
    cliente, tenant_pronto, sefaz
) -> None:
    from tests.nfe_comum import tenant_com_escopo

    doc = await autorizado(cliente, tenant_pronto, "cte")
    outro = await tenant_com_escopo(cliente)
    for modelo, quem in (("cte", outro), ("cte-simplificado", tenant_pronto)):
        rota = f"/v2/{modelo}/documentos/{doc['referencia']}"
        for metodo, sufixo in (
            ("get", ""),
            ("post", "/reconsultar"),
            ("get", "/xml"),
            ("get", "/pdf"),
            ("get", "/eventos"),
            ("post", "/eventos/evento-0001/reconsultar"),
            ("get", "/eventos/cancelamento/1/xml"),
        ):
            resposta = await ler(cliente, quem, rota + sufixo, metodo)
            assert resposta.status_code == 404, (modelo, sufixo, resposta.text)


async def test_onb_021_reconsulta_sem_resposta_ou_de_outra_chave_nao_muda_nada(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.cai = True
    corpo = pedido("cte")
    await emitir(cliente, tenant_pronto, "cte", corpo)
    rota = f"/v2/cte/documentos/{corpo['referencia']}"

    sefaz.cai_na_consulta = True
    sem = await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")
    assert sem.status_code == 504 and sem.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    def outra_chave(raiz: etree._Element) -> None:
        next(raiz.iter("{*}infProt")).find("{*}chCTe").text = "9" * 44

    sefaz.cai_na_consulta, sefaz.fault_na_consulta = False, True
    recusada = await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")
    assert recusada.status_code == 502 and recusada.json()["codigo"] == "AUTORIZADOR_RECUSOU"
    sefaz.fault_na_consulta, sefaz.troca_na_consulta = False, outra_chave
    outra = await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")
    assert outra.status_code == 504 and "resposta inválida" in outra.json()["detail"]
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "situacao_incerta"


# ---------------------------------------------------------------------------- eventos


CONDUTOR = {"nome": "JOAO DA SILVA", "cpf": "52998224725"}


def _evento_do_modelo(modelo: str) -> list[tuple[str, str, dict[str, Any]]]:
    correcao = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]}
    if modelo == "mdfe":
        return [
            ("inclusao_condutor", "110114", CONDUTOR),
            ("encerramento", "110112", {"municipio_ibge": "5208707"}),
        ]
    return [("carta_correcao", "110110", correcao)]


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_040_041_052_eventos_com_prova_xml_e_linha_do_tempo(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-040/041/052 (142, 151, 171) e T28/T30: prova com chave e ambiente, `procEvento` por rota e listagem."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}"
    feitos = _evento_do_modelo(modelo)
    for n, (tipo, codigo, dados) in enumerate(feitos):
        idem = f"evento-{n:04d}"
        feito = await pedir(
            cliente, tenant_pronto, modelo, doc["referencia"], tipo, dados, idem=idem
        )
        assert feito.status_code == 201, feito.text
        corpo = feito.json()
        assert (corpo["estado"], corpo["sequencia"], corpo["idempotencia"]) == (
            "registrado",
            1,
            idem,
        )
        prova = corpo["prova_evento"]
        assert (prova["cStat"], prova["tpEvento"], prova["nSeqEvento"]) == ("135", codigo, "1")
        assert (prova["chave"], prova["tpAmb"]) == (doc["chave"], "2")
        assert len(prova["nProt"]) == 15 and prova["dhRegEvento"]
        repetido = await pedir(
            cliente, tenant_pronto, modelo, doc["referencia"], tipo, dados, idem=idem
        )
        assert repetido.status_code == 200 and repetido.json() == {**corpo, "ja_existia": True}
        xml = await ler(cliente, tenant_pronto, f"{rota}/eventos/{tipo}/1/xml")
        assert xml.status_code == 200 and prova["nProt"].encode() in xml.content
        assert xml.headers["x-sha256"] == hashlib.sha256(xml.content).hexdigest()
        assert etree.fromstring(xml.content).tag.split("}")[1].startswith("procEvento")
    assert sefaz.envios["evento"] == len(feitos)
    lista = (await ler(cliente, tenant_pronto, f"{rota}/eventos")).json()
    assert [(e["tipo"], e["estado"]) for e in lista] == [(t, "registrado") for t, _, _ in feitos]
    final = (await ler(cliente, tenant_pronto, rota)).json()["estado"]
    assert final == ("encerrado" if modelo == "mdfe" else "autorizado")
    sem = await ler(cliente, tenant_pronto, f"{rota}/eventos/{feitos[0][0]}/9/xml")
    assert sem.status_code == 409


async def test_onb_142_eventos_da_prestacao_do_cte(cliente, tenant_pronto, sefaz) -> None:
    """ONB-142: comprovante de entrega (110180) e o cancelamento dele (110181), com os dados da rota v1."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    ref = doc["referencia"]
    entrega = {
        "data_hora": "2026-12-01T10:00:00-03:00",
        "documento_recebedor": "52998224725",
        "nome_recebedor": "MARIA",
        "imagem_base64": "aGVsbG8=",
        "data_hora_hash": "2026-12-01T10:05:00-03:00",
    }
    gravado = await linha(FiscalDocument)
    nfe = [n.text for n in etree.fromstring(gravado.xml_assinado.encode()).iter("{*}infNFe")]
    chaves = [
        n.text
        for n in etree.fromstring(gravado.xml_assinado.encode()).iter("{*}chave")
        if n.text and len(n.text) == 44
    ]
    assert nfe is not None
    feito = await pedir(
        cliente,
        tenant_pronto,
        "cte",
        ref,
        "comprovante_entrega",
        {**entrega, "chaves_nfe": chaves[:1]},
    )
    assert feito.status_code == 201, feito.text
    protocolo = feito.json()["prova_evento"]["nProt"]
    desfeito = await pedir(
        cliente,
        tenant_pronto,
        "cte",
        ref,
        "cancelamento_comprovante",
        {"protocolo_comprovante": protocolo},
        idem="evento-0002",
    )
    assert desfeito.status_code == 201, desfeito.text
    assert desfeito.json()["prova_evento"]["tpEvento"] == "110181"


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_040_cancelamento_com_prova_cancela_o_documento(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    feito = await pedir(cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    assert feito.status_code == 201 and feito.json()["estado"] == "registrado", feito.text
    rota = f"/v2/{modelo}/documentos/{ref}"
    lido = (await ler(cliente, tenant_pronto, rota)).json()
    assert lido["estado"] == "cancelado" and lido["prova"]["nProt"]
    # Autorizado, evento registrado e cancelado: três avisos (ONB-060).
    assert lido["sequencia_aviso"] == 3
    assert (await ler(cliente, tenant_pronto, f"{rota}/xml")).status_code == 200
    outro = await pedir(
        cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR, idem="evento-0002"
    )
    assert outro.status_code == 409
    assert outro.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefaz.envios["evento"] == 1


FORA_DO_LEIAUTE = {
    "espaco-na-ponta": "  {}",
    "fora-do-latin": "{} \u20ac \u2013",
    "controle": "{} \x07",
    "nulo": "{}\x00",
    "quebra": "{}\n",
}


@pytest.mark.parametrize("forma", FORA_DO_LEIAUTE)
@pytest.mark.parametrize(
    ("modelo", "tipo", "dados", "campo"),
    [
        *((modelo, "cancelamento", CANCELAR, "justificativa") for modelo in MODELOS),
        ("mdfe", "inclusao_condutor", CONDUTOR, "nome"),
    ],
)
async def test_onb_040_dados_fora_do_leiaute_nao_ficam_na_linha_do_tempo(
    modelo, tipo, dados, campo, forma, cliente, tenant_pronto, sefaz
) -> None:
    """Texto que passa na forma do pedido e não no XSD: 422, nada gravado nem enviado, e a correção usa a mesma chave."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    ruim = {**dados, campo: FORA_DO_LEIAUTE[forma].format(dados[campo])}
    recusa = await pedir(cliente, tenant_pronto, modelo, ref, tipo, ruim)
    if recusa.status_code == 201:  # o serviço normalizou o texto: o que saiu cabe no leiaute
        assert recusa.json()["estado"] == "registrado"
        return
    assert recusa.status_code == 422, recusa.text
    lista = await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{ref}/eventos")
    assert lista.json() == [] and sefaz.envios["evento"] == 0
    assert (await pedir(cliente, tenant_pronto, modelo, ref, tipo, dados)).status_code == 201


async def test_onb_040_conflito_tipo_inexistente_e_dados_invalidos(
    cliente, tenant_pronto, sefaz
) -> None:
    """ONB-040: mesma chave com outro corpo, evento fora do modelo, não transmitido e `dados` sem ecoar o recebido."""
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    ref = doc["referencia"]
    assert (
        await pedir(cliente, tenant_pronto, "mdfe", ref, "inclusao_condutor", CONDUTOR)
    ).status_code == 201
    conflito = await pedir(
        cliente,
        tenant_pronto,
        "mdfe",
        ref,
        "inclusao_condutor",
        {**CONDUTOR, "nome": "OUTRO NOME"},
    )
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    fora = await pedir(cliente, tenant_pronto, "mdfe", ref, "carta_correcao", {}, idem="evento-02")
    assert fora.status_code == 422 and fora.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
    epec = await pedir(cliente, tenant_pronto, "cte", ref, "epec", {}, idem="evento-03")
    assert epec.status_code == 409 and epec.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    invalido = await pedir(
        cliente,
        tenant_pronto,
        "mdfe",
        ref,
        "inclusao_condutor",
        {"nome": "JOSE DE TAL", "cpf": "123"},
        idem="evento-04",
    )
    assert invalido.status_code == 422 and invalido.json()["codigo"] == "PEDIDO_INVALIDO"
    assert invalido.json()["detalhes"][0]["campo"] == "dados.cpf"
    assert "JOSE" not in invalido.text and '"123"' not in invalido.text
    sobra = await pedir(
        cliente,
        tenant_pronto,
        "mdfe",
        ref,
        "cancelamento",
        {**CANCELAR, "ambiente": "producao"},
        idem="evento-05",
    )
    assert sobra.status_code == 422 and "ambiente" in sobra.text
    assert sefaz.envios["evento"] == 1


async def test_onb_040_recusa_local_do_servico_nao_prende_a_idempotencia(
    cliente, tenant_pronto, sefaz
) -> None:
    """O serviço recusa antes de gravar (comprovante que não existe): nada fica, e a chave serve para o certo."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    errado = await pedir(
        cliente,
        tenant_pronto,
        "cte",
        doc["referencia"],
        "cancelamento_comprovante",
        {"protocolo_comprovante": "1" * 15},
    )
    assert 400 <= errado.status_code < 500, errado.text
    assert await contar(EventoV2) == 0 and sefaz.envios["evento"] == 0
    # Fora do XSD do evento (`nroItemAlterado` além do leiaute): `REGRA_LEIAUTE`, também sem rastro.
    correcao = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "T", "item": 1000}]}
    leiaute = await pedir(
        cliente, tenant_pronto, "cte", doc["referencia"], "carta_correcao", correcao
    )
    assert leiaute.status_code == 422 and leiaute.json()["codigo"] == "REGRA_LEIAUTE", leiaute.text
    assert await contar(EventoV2) == 0 and sefaz.envios["evento"] == 0


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_040_evento_rejeitado_e_a_recusa_aparece_na_lista(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """ONB-040 e T30: a recusa da autoridade fica na listagem, com a `idempotencia`; o documento segue autorizado."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    sefaz.cstat_evento = "220"
    feito = await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR)
    assert feito.status_code == 201, feito.text
    assert feito.json()["estado"] == "rejeitado" and feito.json()["rejeicao"]["cStat"] == "220"
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}"
    lista = (await ler(cliente, tenant_pronto, f"{rota}/eventos")).json()
    assert [(e["idempotencia"], e["estado"], e["sequencia"]) for e in lista] == [
        ("evento-0001", "rejeitado", 1)
    ]
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "autorizado"
    sefaz.cstat_evento = "135"
    de_novo = await pedir(
        cliente,
        tenant_pronto,
        modelo,
        doc["referencia"],
        "cancelamento",
        CANCELAR,
        idem="evento-0002",
    )
    assert de_novo.json()["estado"] == "registrado"


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_040_evento_incerto_e_provado_pela_consulta(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """Queda com o evento registrado lá: 504, incerto, e a reconsulta grava o `procEvento` sem reenviar."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    sefaz.cai_no_evento = True
    caiu = await pedir(cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    rota = f"/v2/{modelo}/documentos/{ref}"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "cancelamento_pendente"
    reconsulta = f"{rota}/eventos/evento-0001/reconsultar"
    feito = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert feito.status_code == 200 and feito.json()["estado"] == "registrado", feito.text
    assert feito.json()["prova_evento"]["chave"] == doc["chave"]
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "cancelado"
    assert (
        await ler(cliente, tenant_pronto, f"{rota}/eventos/cancelamento/1/xml")
    ).status_code == 200
    assert sefaz.envios["evento"] == 1
    # Decidido: perguntar de novo não vai à rede.
    assert (await ler(cliente, tenant_pronto, reconsulta, "post")).json()["ja_existia"] is True
    assert sefaz.envios["consulta"] == 1


async def test_onb_171_encerramento_incerto_provado_pela_consulta(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    sefaz.cai_no_evento = True
    dados = {"municipio_ibge": "5208707"}
    await pedir(cliente, tenant_pronto, "mdfe", doc["referencia"], "encerramento", dados)
    rota = f"/v2/mdfe/documentos/{doc['referencia']}"
    await ler(cliente, tenant_pronto, f"{rota}/eventos/evento-0001/reconsultar", "post")
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "encerrado"
    # ONB-050: o encerrado também tem XML, com o hash.
    xml = await ler(cliente, tenant_pronto, f"{rota}/xml")
    assert xml.headers["x-sha256"] == hashlib.sha256(xml.content).hexdigest()
    assert xml.headers["content-type"].startswith("application/xml")


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_onb_040_nao_registrado_so_depois_da_transmissao_e_a_mesma_chave_volta(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O autorizador não lista o evento: incerto enquanto o envio pode estar vivo; depois, `nao_registrado`."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    sefaz.cai_no_evento, sefaz.processa = True, False
    await pedir(cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    reconsulta = f"/v2/{modelo}/documentos/{ref}/eventos/evento-0001/reconsultar"
    cedo = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert cedo.json()["estado"] == "situacao_incerta"
    await envelhecer()
    depois = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert depois.json()["estado"] == "nao_registrado"

    sefaz.cai_no_evento, sefaz.processa = False, True
    de_novo = await pedir(cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    assert de_novo.status_code == 201 and de_novo.json()["estado"] == "registrado", de_novo.text
    assert await contar(EventoV2) == 1 and await contar(NfeEvento) == 1


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_onb_040_evento_listado_sem_prova_nao_libera_o_reenvio(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O autorizador lista o cancelamento, mas o `procEvento` não prova (sem protocolo): continua incerto."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    sefaz.cai_no_evento = True
    await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR)
    (_, retorno), *_ = sefaz.eventos
    for protocolo in list(retorno.iter("{*}nProt")):
        protocolo.getparent().remove(protocolo)
    await envelhecer()
    reconsulta = f"/v2/{modelo}/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    depois = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert depois.json()["estado"] == "situacao_incerta"


async def test_onb_031_duplicidade_do_evento_nao_e_prova(cliente, tenant_pronto, sefaz) -> None:
    """631: o cancelamento existe lá, mas sem protocolo fica incerto e o documento `cancelamento_pendente`."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    ref = doc["referencia"]
    sefaz.cai_no_evento = True
    await pedir(cliente, tenant_pronto, "cte", ref, "cancelamento", CANCELAR)
    # A v1 repete o mesmo pedido pendente e recebe a duplicidade.
    sefaz.cai_no_evento, sefaz.cstat_evento, sefaz.prova_do_evento = False, "631", False
    v1 = await cliente.post(
        f"/v1/transportes/cte/{doc['chave']}/cancelar",
        json=CANCELAR,
        headers=tenant_pronto["cabecalho"],
    )
    assert v1.status_code == 200 and v1.json()["comprovado"] is False, v1.text
    rota = f"/v2/cte/documentos/{ref}"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "cancelamento_pendente"
    eventos, sefaz.eventos = sefaz.eventos, []
    await envelhecer()
    reconsulta = f"{rota}/eventos/evento-0001/reconsultar"
    sem = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert sem.json()["estado"] == "situacao_incerta"  # nunca `nao_registrado` com 631 gravado
    sefaz.eventos = eventos
    com = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert com.json()["estado"] == "registrado"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "cancelado"


async def test_onb_031_pedido_direto_com_631_fica_incerto(cliente, tenant_pronto, sefaz) -> None:
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    sefaz.cstat_evento, sefaz.prova_do_evento = "631", False
    feito = await pedir(cliente, tenant_pronto, "mdfe", doc["referencia"], "cancelamento", CANCELAR)
    assert feito.status_code == 201 and feito.json()["estado"] == "situacao_incerta", feito.text
    assert feito.json()["prova_evento"]["nProt"] is None


async def test_onb_040_sequencia_ocupada_por_outra_origem_nao_prende_o_pedido(
    cliente, tenant_pronto, sefaz
) -> None:
    """631 num evento em série: o que existe lá não é o nosso; 409, e a mesma chave sai na sequência seguinte."""
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    sefaz.cstat_evento, sefaz.prova_do_evento = "631", False
    ocupada = await pedir(
        cliente, tenant_pronto, "mdfe", doc["referencia"], "inclusao_condutor", CONDUTOR
    )
    assert ocupada.status_code == 409 and ocupada.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
    assert await contar(EventoV2) == 0
    sefaz.cstat_evento, sefaz.prova_do_evento = "135", True
    feito = await pedir(
        cliente, tenant_pronto, "mdfe", doc["referencia"], "inclusao_condutor", CONDUTOR
    )
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2)


async def test_onb_040_soap_fault_no_evento_fica_sem_desfecho(
    cliente, tenant_pronto, sefaz
) -> None:
    """O Fault não prova que o evento ficou de fora: o pedido fica sem desfecho, e a repetição do mesmo pedido devolve o
    pedido gravado, sem reenviar (a reconsulta decide)."""
    doc = await autorizado(cliente, tenant_pronto, "cteos")
    sefaz.fault_no_evento = True
    incerto = await pedir(
        cliente, tenant_pronto, "cteos", doc["referencia"], "cancelamento", CANCELAR
    )
    assert incerto.status_code == 504 and incerto.json()["pode_ter_sido_processada"] is True
    assert (await linha(EventoV2)).estado == "situacao_incerta"
    sefaz.fault_no_evento = False
    repetido = await pedir(
        cliente, tenant_pronto, "cteos", doc["referencia"], "cancelamento", CANCELAR
    )
    assert repetido.json()["estado"] == "situacao_incerta", repetido.text


@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_onb_040_recusa_da_repeticao_nao_decide_o_evento_sem_resposta(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """Fault, e outra `idempotencia` recebe 108: nenhum dos dois pedidos está decidido, e o cancelamento segue pendente."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    argumentos = (cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR)
    sefaz.fault_no_evento = True
    assert (await pedir(*argumentos)).status_code == 504
    sefaz.fault_no_evento, sefaz.cstat_evento = False, "108"
    sefaz.prova_do_evento = False

    recusado = await pedir(*argumentos, idem="evento-0002")

    assert recusado.status_code == 201, recusado.text
    assert recusado.json()["estado"] == "situacao_incerta"
    assert recusado.json()["rejeicao"]["cStat"] == "108"
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}"
    lista = (await ler(cliente, tenant_pronto, f"{rota}/eventos")).json()
    assert [e["estado"] for e in lista] == ["situacao_incerta"] * 2
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "cancelamento_pendente"


async def test_onb_040_evento_ja_registrado_pela_v1_nao_e_reenviado(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")
    correcao = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]}
    v1 = await cliente.post(
        f"/v1/transportes/cte/{doc['chave']}/carta-correcao",
        json=correcao,
        headers=tenant_pronto["cabecalho"],
    )
    assert v1.status_code == 200, v1.text
    feito = await pedir(
        cliente, tenant_pronto, "cte", doc["referencia"], "carta_correcao", correcao
    )
    assert feito.json()["estado"] == "registrado" and sefaz.envios["evento"] == 1


async def test_onb_040_dois_pedidos_simultaneos_do_mesmo_evento(
    cliente, tenant_pronto, sefaz
) -> None:
    """Mesma `idempotencia` ao mesmo tempo: um envio; a segunda vê o evento ainda incerto."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.espera = asyncio.Event()
    argumentos = (cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    primeira = asyncio.create_task(pedir(*argumentos))
    for _ in range(500):
        if sefaz.envios["evento"]:
            break
        await asyncio.sleep(0.01)
    segunda = await pedir(*argumentos)
    outra = await pedir(*argumentos, idem="evento-0002")
    sefaz.espera.set()
    assert (await primeira).json()["estado"] == "registrado"
    assert (segunda.status_code, segunda.json()["estado"]) == (200, "situacao_incerta")
    assert outra.status_code == 409 and outra.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert sefaz.envios["evento"] == 1 and await contar(EventoV2) == 1


async def test_onb_040_reconsulta_decide_enquanto_o_envio_espera(
    cliente, tenant_pronto, sefaz
) -> None:
    """A consulta prova o evento antes de a resposta do envio chegar: a resposta atrasada não regrava nem avisa."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    ref = doc["referencia"]
    estados: list[str] = []

    async def durante() -> None:
        sefaz.durante = None
        # O autorizador já registrou; a consulta ainda não o lista para o v2: incerto, sem mexer no envio em curso.
        resposta = await ler(
            cliente,
            tenant_pronto,
            f"/v2/cte/documentos/{ref}/eventos/evento-0001/reconsultar",
            "post",
        )
        estados.append(resposta.json()["estado"])

    sefaz.durante = durante
    feito = await pedir(cliente, tenant_pronto, "cte", ref, "cancelamento", CANCELAR)
    assert estados == ["situacao_incerta"] and feito.json()["estado"] == "registrado"


@pytest.mark.parametrize(
    "estraga",
    [
        ("retEventoCTe", "nSeqEvento", "2"),
        ("retEventoCTe", "tpEvento", "110110"),
        ("retEventoCTe", "chCTe", "9" * 44),
        ("retEventoCTe", "tpAmb", "1"),
        ("retEventoCTe", "cStat", "220"),
        ("retEventoCTe", "nProt", ""),
        ("retEventoCTe", "nProt", None),
        ("eventoCTe", "xJust", "Outra justificativa qualquer aqui"),
        ("retEventoCTe", "verAplic", ""),
    ],
)
async def test_onb_031_prova_da_consulta_que_nao_e_deste_evento_nao_vale(
    estraga, cliente, tenant_pronto, sefaz
) -> None:
    """Sequência, tipo, chave, ambiente, cStat, protocolo ou XSD divergente: continua incerto. Conteúdo divergente é outro
    cancelamento, registrado na sequência deste: o documento está cancelado, e este pedido não foi registrado."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.cai_no_evento = True
    await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    parte, tag, valor = estraga

    def trocar(raiz: etree._Element) -> None:
        proc = next(raiz.iter("{*}procEventoCTe"))
        no = next(proc.find(f"{{*}}{parte}").iter(f"{{*}}{tag}"))
        if valor is None:  # a tag é opcional no XSD: sem ela o retorno é válido e não prova nada
            no.getparent().remove(no)
        else:
            no.text = valor

    sefaz.troca_na_consulta = trocar
    resposta = await ler(
        cliente,
        tenant_pronto,
        f"/v2/cte/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar",
        "post",
    )
    esperado = "nao_registrado" if tag == "xJust" else "situacao_incerta"
    assert resposta.json()["estado"] == esperado, resposta.text


@pytest.mark.parametrize("modelo", MODELOS)
async def test_queda_ao_desfazer_o_pedido_que_nao_saiu_fica_reconsultavel(
    modelo, cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    """Circuito aberto: a intenção já saiu do banco e o processo cai antes de o pedido sair. O pedido fica incerto e sem
    linha ligada, e a reconsulta o decide: `nao_registrado`, passada a janela do envio."""
    from app.api.v2 import transportes

    from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada

    doc = await autorizado(cliente, tenant_pronto, modelo)
    obter = resiliencia.registro_padrao.obter

    def aberto(chave: str):
        circuito = obter(chave)
        for _ in range(circuito.limite_falhas):
            circuito.registrar_falha()
        return circuito

    async def cai(*_a, **_k) -> None:
        raise QuedaDoProcesso()

    with monkeypatch.context() as queda:
        queda.setattr(resiliencia.registro_padrao, "obter", aberto)
        queda.setattr(transportes, "desfazer_tentativa", cai)
        await derrubada(
            pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR)
        )
    resiliencia.registro_padrao.resetar()
    assert sefaz.envios["evento"] == 0 and await contar(NfeEvento) == 0

    rota = f"/v2/{modelo}/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    recente = await ler(cliente, tenant_pronto, rota, "post")
    assert recente.status_code == 200, recente.text
    assert recente.json()["estado"] == "situacao_incerta"
    await envelhecer()
    decidido = await ler(cliente, tenant_pronto, rota, "post")
    assert decidido.json()["estado"] == "nao_registrado", decidido.text
    repetido = await pedir(
        cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", CANCELAR
    )
    assert repetido.json()["estado"] == "registrado", repetido.text


def test_sem_linha_ligada_qualquer_evento_do_tipo_listado_impede_dizer_que_falta() -> None:
    """Sem a sequência do pedido, o evento do mesmo tipo pode ser o dele, no CT-e e na NF3e."""
    from types import SimpleNamespace

    from app.api.v2 import transportes
    from app.nf3e.consulta import EventoConsultado, Situacao

    retorno = etree.fromstring(
        '<retConsSitCTe xmlns="http://www.portalfiscal.inf.br/cte"><procEventoCTe><eventoCTe><infEvento>'
        "<tpEvento>110111</tpEvento><nSeqEvento>2</nSeqEvento></infEvento></eventoCTe></procEventoCTe>"
        "</retConsSitCTe>"
    )
    doc = SimpleNamespace(leiaute=transportes._CTE)
    listado = EventoConsultado("110111", 2, "135", None, None, b"")
    nf3e = Situacao(
        ambiente="2",
        cstat="100",
        motivo=None,
        protocolo_xml=None,
        protocolo=None,
        chave_protocolo=None,
        eventos=(listado,),
    )
    for tipo, esperado in (("110111", True), ("110110", False)):
        assert transportes._pode_listar(doc, retorno, tipo, None) is esperado
        assert nf3e.pode_listar(tipo, None) is esperado


async def test_onb_040_reconsulta_do_evento_sem_resposta_valida(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.cai_no_evento = True
    await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    rota = f"/v2/cte/documentos/{doc['referencia']}/eventos"

    def outra(raiz: etree._Element) -> None:
        next(raiz.iter("{*}infProt")).find("{*}chCTe").text = "9" * 44

    sefaz.troca_na_consulta = outra
    ruim = await ler(cliente, tenant_pronto, f"{rota}/evento-0001/reconsultar", "post")
    assert ruim.status_code == 504 and "resposta inválida" in ruim.text
    sem = await ler(cliente, tenant_pronto, f"{rota}/evento-9999/reconsultar", "post")
    assert sem.status_code == 404 and sem.json()["codigo"] == "EVENTO_NAO_ENCONTRADO"


async def test_onb_040_duas_reconsultas_do_evento_ao_mesmo_tempo(
    cliente, tenant_pronto, sefaz
) -> None:
    """As duas podem perguntar; só a primeira grava e avisa."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.cai_no_evento = True
    await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    rota = f"/v2/cte/documentos/{doc['referencia']}"
    reconsulta = f"{rota}/eventos/evento-0001/reconsultar"

    async def durante() -> None:
        sefaz.durante = None
        assert (await ler(cliente, tenant_pronto, reconsulta, "post")).json()[
            "estado"
        ] == "registrado"

    sefaz.durante = durante
    fora = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert (fora.json()["estado"], fora.json()["ja_existia"]) == ("registrado", True)
    assert (await ler(cliente, tenant_pronto, rota)).json()["sequencia_aviso"] == 4


async def test_onb_040_consulta_prova_antes_da_resposta_do_envio(
    cliente, tenant_pronto, sefaz
) -> None:
    """O autorizador registrou e a reconsulta gravou a prova primeiro: o envio atrasado não regrava nem avisa."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    rota = f"/v2/cte/documentos/{doc['referencia']}"

    async def depois() -> None:
        sefaz.depois = None
        reconsulta = f"{rota}/eventos/evento-0001/reconsultar"
        assert (await ler(cliente, tenant_pronto, reconsulta, "post")).json()[
            "estado"
        ] == "registrado"

    sefaz.depois = depois
    atrasada = await pedir(
        cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR
    )
    assert atrasada.status_code == 409
    assert atrasada.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    lido = (await ler(cliente, tenant_pronto, rota)).json()
    assert (lido["estado"], lido["sequencia_aviso"]) == ("cancelado", 3)


@pytest.mark.parametrize("fault", [False, True])
async def test_onb_040_resposta_que_chega_depois_da_decisao_nao_a_muda(
    fault, cliente, tenant_pronto, sefaz
) -> None:
    """O envio demorou além da janela e o evento já foi decidido: a resposta atrasada não troca a decisão."""
    doc = await autorizado(cliente, tenant_pronto, "cte")

    async def depois() -> None:
        sefaz.depois = None
        await gravar("UPDATE eventos_v2 SET estado = 'nao_registrado'")

    sefaz.depois, sefaz.fault_no_evento = depois, fault
    resposta = await pedir(
        cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR
    )
    assert resposta.status_code == (504 if fault else 201), resposta.text
    assert (await linha(EventoV2)).estado == "nao_registrado"


async def test_onb_040_queda_entre_a_prova_e_o_registro_do_v2(
    cliente, tenant_pronto, sefaz
) -> None:
    """O serviço gravou o `procEvento` e o processo caiu antes de o v2 marcar: a reconsulta usa a prova local."""
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    ref = doc["referencia"]
    await pedir(cliente, tenant_pronto, "mdfe", ref, "cancelamento", CANCELAR)
    await gravar("UPDATE eventos_v2 SET estado = 'situacao_incerta'")
    sefaz.eventos = []  # nem o autorizador os lista: a prova é a gravada aqui
    feito = await ler(
        cliente, tenant_pronto, f"/v2/mdfe/documentos/{ref}/eventos/evento-0001/reconsultar", "post"
    )
    assert feito.json()["estado"] == "registrado" and feito.json()["prova_evento"]["nProt"]


def test_prova_de_xml_sem_protocolo_e_vazia() -> None:
    from app.contrato_v2 import prova

    assert prova.extrair_prova_de_transporte("<x/>") == prova.prova_vazia()
    assert set(prova.extrair_prova_nfse("<x/>").values()) == {None}


async def test_documento_removido_deixa_o_registro_responder(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A linha fiscal apagada (retenção) não derruba a leitura: vale o estado do registro, sem prova."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    gravado = await linha(FiscalDocument)
    await sessao_db.delete(await sessao_db.get(FiscalDocument, gravado.id))
    await sessao_db.commit()
    rota = f"/v2/cte/documentos/{doc['referencia']}"
    lido = (await ler(cliente, tenant_pronto, rota)).json()
    assert (lido["estado"], lido["chave"], lido["numero"]) == ("autorizado", None, None)
    assert (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).status_code == 200


# ---------------------------------------------------------------------------- capacidades


async def test_onb_003_041_capacidades_dizem_o_que_o_motor_faz(cliente, tenant_pronto) -> None:
    corpo = (await ler(cliente, tenant_pronto, "/v2/capacidades")).json()
    modelos = {m["modelo"]: m for m in corpo["modelos"]}
    for modelo in MODELOS:
        item = modelos[modelo]
        assert item["motor_v2"] and item["ambientes"] == ["simulacao", "homologacao"]
        assert item["servicos"] == {
            "inutilizacao": False,
            "series": True,
            "status_servico": True,
            "contingencia_transmitida": True,
            "inutilizacao_encerrada": {},
            "inutilizacao_fonte": None,
        }
        assert item["conteudo_fiscal"]["tributos"] == "pedido"
        assert item["leiaute"]["versao"] in ("4.00", "3.00")
    implementados = {e["tipo"] for e in modelos["mdfe"]["eventos"] if e["implementado"]}
    assert implementados == {
        "cancelamento",
        "encerramento",
        "inclusao_condutor",
        "inclusao_dfe",
        "pagamento_operacao",
        "alteracao_pagamento",
    }
    versoes = (await ler(cliente, tenant_pronto, "/v2/version")).json()["leiautes"]
    assert set(MODELOS) <= {v["modelo"] for v in versoes}


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_042_operacao_que_o_modelo_nao_tem_e_409(modelo, cliente, tenant_pronto) -> None:
    """ONB-042: CT-e e MDF-e não têm inutilização; a rota genérica recusa, sem fingir."""
    resposta = await cliente.post(
        f"/v2/{modelo}/inutilizacoes",
        json={
            "referencia": "a" * 32,
            "ambiente": "homologacao",
            "uf": "GO",
            "serie": 1,
            "numero_inicial": 1,
            "numero_final": 1,
            "justificativa": "Numero pulado por falha do sistema",
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 409 and resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


@pytest.mark.parametrize(
    ("modelo", "esperado"),
    [("cte-simplificado", {"2", "7", "8"}), ("mdfe", {"2"})],
)
async def test_onb_043_contingencia_por_modelo(modelo, esperado, cliente, tenant_pronto) -> None:
    corpo = (await ler(cliente, tenant_pronto, f"/v2/{modelo}/contingencia?uf=GO")).json()
    assert {m["tpEmis"] for m in corpo["modalidades"]} == esperado
    assert all(f"/v2/{modelo}/documentos" in m["no_motor"] for m in corpo["modalidades"])


@pytest.mark.parametrize("modelo", MODELOS)
def test_o_catalogo_e_o_motor_tem_os_mesmos_eventos(modelo) -> None:
    from app.api.v2.transportes import DOCUMENTOS

    doc = next(d for d in DOCUMENTOS if d.modelo == modelo)
    eventos = CATALOGO[ModeloV2(modelo)].eventos
    implementados = {e.tipo for e in eventos if e.implementado}
    # O corpo do evento revogado fica só para reconhecer a repetição do que foi registrado antes.
    revogados = {e.tipo for e in eventos if e.revogado is not None}
    assert revogados == ({"gtv"} if modelo == "cteos" else set()) and not implementados & revogados
    assert set(doc.eventos) == implementados | revogados


async def test_consulta_de_chave_fora_do_leiaute_nao_sai() -> None:
    from app.api.v1.transportes_consulta import Destino, perguntar
    from app.core.catalogo_erros import CodigoErro, ErroDeCliente

    class Proibido:
        async def enviar(self, **_: Any) -> bytes:
            raise AssertionError("nada pode sair")

    alvo = Destino("cte", "9" * 43, "2", "https://cte.invalido/ws", "simulador:teste")
    with pytest.raises(ErroDeCliente) as erro:
        await perguntar(alvo, Proibido())
    assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO


@pytest.mark.parametrize("repetido", [True, False])
async def test_onb_040_a1_que_nao_abre_antes_da_intencao_nao_mexe_no_pedido_decidido(
    cliente, tenant_pronto, sefaz, monkeypatch, repetido
) -> None:
    """O pedido foi dado por não registrado (`nao_registrado`) e é repetido; o A1 não abre antes de a intenção nova ser
    gravada. Nada saiu nem foi gravado: o pedido segue `nao_registrado`, e a repetição seguinte transmite. O pedido novo
    não deixa linha."""
    from app.certificates import service as certificados
    from app.certificates.cofre import ErroCertificado

    doc = await autorizado(cliente, tenant_pronto, "cte")
    if repetido:
        sefaz.fault_no_evento = True
        await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
        sefaz.fault_no_evento = False
        await gravar("UPDATE eventos_v2 SET estado = 'nao_registrado'")
    abrir = certificados.abrir_para_uso

    async def nao_abre(*args, **kwargs):
        raise ErroCertificado("o A1 não abriu")

    monkeypatch.setattr(certificados, "abrir_para_uso", nao_abre)
    falhou = await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    assert falhou.status_code == 422, falhou.text
    if repetido:
        assert (await linha(EventoV2)).estado == "nao_registrado"
    else:
        assert await contar(EventoV2) == 0
    monkeypatch.setattr(certificados, "abrir_para_uso", abrir)
    feito = await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", CANCELAR)
    assert feito.json()["estado"] == "registrado", feito.text


@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_onb_040_provada_a_ausencia_a_rejeicao_seguinte_fecha_o_pedido(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    """Queda, `nao_registrado` e o mesmo pedido, agora rejeitado de vez: não sobra dúvida sobre o primeiro envio."""
    await com_webhook(cliente, tenant_pronto)
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    rota = f"/v2/{modelo}/documentos/{ref}"
    argumentos = (cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    sefaz.cai_no_evento, sefaz.processa = True, False
    assert (await pedir(*argumentos)).status_code == 504
    await envelhecer()
    reconsulta = f"{rota}/eventos/evento-0001/reconsultar"
    ausente = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert ausente.json()["estado"] == "nao_registrado", ausente.text
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "autorizado"
    assert await contar(NfeEvento) == 0, "a intenção provada ausente sai"

    sefaz.cai_no_evento, sefaz.cstat_evento = False, "220"
    rejeitado = await pedir(*argumentos)
    assert rejeitado.status_code == 201, rejeitado.text
    assert rejeitado.json()["estado"] == "rejeitado", rejeitado.text
    assert rejeitado.json()["rejeicao"]["cStat"] == "220"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "autorizado"
    assert ("evento.rejeitado", "autorizado") in await avisos(sessao_db, ref)

    if modelo == "mdfe":
        antes = sefaz.envios["evento"]
        sefaz.cstat_evento, sefaz.processa = "135", True
        encerrado = await pedir(
            cliente,
            tenant_pronto,
            modelo,
            ref,
            "encerramento",
            {"municipio_ibge": "5208707"},
            idem="encerra-0001",
        )
        assert encerrado.json()["estado"] == "registrado", encerrado.text
        assert sefaz.envios["evento"] == antes + 1


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_onb_040_ausencia_nao_apaga_a_intencao_de_outra_tentativa_que_pode_estar_a_caminho(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """Dois pedidos do mesmo evento, uma linha só: o recente (ou a reserva vigente, da v1) a mantém, e nada se decide."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    argumentos = (cliente, tenant_pronto, modelo, ref, "cancelamento", CANCELAR)
    sefaz.cai_no_evento, sefaz.processa = True, False
    assert (await pedir(*argumentos)).status_code == 504
    await envelhecer()
    assert (await pedir(*argumentos, idem="evento-0002")).status_code == 504
    assert await contar(NfeEvento) == 1
    rota = f"/v2/{modelo}/documentos/{ref}"

    async def estado(idem: str) -> str:
        caminho = f"{rota}/eventos/{idem}/reconsultar"
        return (await ler(cliente, tenant_pronto, caminho, "post")).json()["estado"]

    assert await estado("evento-0001") == "situacao_incerta", "o segundo envio é recente"
    await envelhecer()
    await gravar("UPDATE nfe_eventos SET reservado_ate = now() + interval '1 minute'")
    assert await estado("evento-0001") == "situacao_incerta", "há uma tentativa na rede"
    assert await contar(NfeEvento) == 1
    await gravar("UPDATE nfe_eventos SET reservado_ate = now() - interval '1 minute'")
    assert await estado("evento-0001") == "nao_registrado"
    assert await contar(NfeEvento) == 0
    lista = (await ler(cliente, tenant_pronto, f"{rota}/eventos")).json()
    assert [e["estado"] for e in lista] == ["nao_registrado"] * 2, "a prova vale para os dois"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == "autorizado"


async def test_onb_040_pedido_incerto_na_linha_de_evento_alheio_nao_foi_registrado(
    cliente, tenant_pronto, sefaz
) -> None:
    """O processo caiu entre gravar o 631 de outra origem (sem XML) e desfazer o pedido: não há conteúdo a procurar na
    consulta, e este pedido foi recusado."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    ref = doc["referencia"]
    correcao = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]}
    argumentos = (cliente, tenant_pronto, "cte", ref, "carta_correcao", correcao)
    sefaz.cai_no_evento = True
    assert (await pedir(*argumentos)).status_code == 504
    await gravar("UPDATE nfe_eventos SET cstat = '631', xml_evento = NULL")
    reconsulta = f"/v2/cte/documentos/{ref}/eventos/evento-0001/reconsultar"
    decidido = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert decidido.status_code == 200, decidido.text
    assert decidido.json()["estado"] == "nao_registrado"
    assert set(decidido.json()["prova_evento"].values()) == {None}
    assert await contar(NfeEvento) == 1, "a sequência segue ocupada pelo evento alheio"
