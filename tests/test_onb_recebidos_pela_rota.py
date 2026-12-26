"""ONB-221, 222 e 224 pela rota `/v2/recebidos`: PostgreSQL real, Ambiente Nacional de mentira, relógio controlado.

Texto dos requisitos em `open-notas-br-requisitos-dz23.md` §4. O `an` e o `endpoints_an` são os de
`tests/test_recebidos_rotas.py`: o transporte guarda tudo o que o motor mandaria ao AN.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.recebidos.manifestacao_nfe import TIPOS
from lxml import etree
from sqlalchemy import update

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_EMITENTE,
    CPF_EMITENTE,
    NS,
    URL_DIST_HOMOLOGACAO,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    nota_completa,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_recebidos_rotas import AGORA, _sincronizar, an, endpoints_an

__all__ = ["an", "endpoints_an"]

_ = rota  # a fixture `an` troca as dependências deste módulo


# ------------------------------------------------------------------------------------------ ONB-221


async def test_onb_221_sem_documento_a_proxima_consulta_espera_uma_hora_sem_tocar_o_an(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["motivo_espera"] == "sem_documentos"
    assert primeira.json()["proxima_consulta_em"] == (
        (AGORA + timedelta(hours=1, minutes=2)).isoformat().replace("+00:00", "Z")
    )
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1

    for minutos in (0, 1, 59, 61):
        an.relogio["agora"] = AGORA + timedelta(minutes=minutos)
        barrada = await _sincronizar(cliente, cab)
        assert barrada.status_code == 429, (minutos, barrada.text)
        assert barrada.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1, "a espera é local: o AN não é consultado"

    an.relogio["agora"] = AGORA + timedelta(hours=1, minutes=2)
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    liberada = await _sincronizar(cliente, cab)
    assert liberada.status_code == 200, liberada.text
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


@pytest.mark.parametrize("pedido", [{}, {"nsu": "5"}], ids=["distnsu", "consnsu"])
async def test_onb_221_consumo_indevido_656_barra_os_dois_modos_ate_passar_a_espera(
    cliente, tenant_pronto, endpoints_an, an, pedido
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido"))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.status_code == 200 and primeira.json()["motivo_espera"] == "consumo_indevido"

    an.relogio["agora"] = AGORA + timedelta(minutes=30)
    barrada = await _sincronizar(cliente, cab, **pedido)
    assert barrada.status_code == 429, barrada.text
    assert barrada.json()["motivo_espera"] == "consumo_indevido"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1

    an.relogio["agora"] = AGORA + timedelta(hours=1, minutes=2)
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    assert (await _sincronizar(cliente, cab, **pedido)).status_code == 200
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


async def test_onb_221_com_documentos_ainda_por_buscar_nao_ha_espera(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """`ultNSU < maxNSU`: o motor manda continuar e a chamada seguinte sai na hora (a espera é só de fila vazia)."""
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.json()["deve_continuar"] is True and primeira.json()["motivo_espera"] is None
    an.distribuicao.append(ret_dist("138", ult=2, maximo=2, docs=((2, res_nfe(chave(2))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


# ------------------------------------------------------------------------------------------ ONB-222


@pytest.mark.parametrize(
    ("justificativa", "aceita"),
    [("x" * 14, False), ("x" * 15, True), ("x" * 255, True), ("x" * 256, False)],
    ids=["14", "15", "255", "256"],
)
async def test_onb_222_nao_realizada_exige_justificativa_de_15_a_255(
    cliente, tenant_pronto, endpoints_an, an, justificativa, aceita
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    an.eventos.append(ret_env_evento(chave(1), tipo="210240"))

    resposta = await cliente.post(
        f"/v2/recebidos/{chave(1)}/manifestacao",
        json={"tipo": "nao_realizada", "justificativa": justificativa},
        headers=cab,
    )

    if aceita:
        assert resposta.status_code == 200, resposta.text
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 1
        enviado = etree.fromstring(an.pedidos[-1][1])
        assert enviado.findtext(f".//{{{NS}}}xJust") == justificativa
    else:
        assert resposta.status_code == 422, resposta.text
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0


async def _recebida(cliente, cab, an, *documentos: bytes) -> None:
    docs = tuple(enumerate(documentos, start=1))
    an.distribuicao.append(ret_dist("138", ult=len(docs), maximo=9, docs=docs))
    resposta = await _sincronizar(cliente, cab)
    assert resposta.status_code == 200, resposta.text


async def _manifestar(cliente, cab, an, tipo: str, *, sequencia: int = 1, **corpo):
    an.eventos.append(ret_env_evento(chave(1), tipo=TIPOS[tipo], sequencia=sequencia))
    resposta = await cliente.post(
        f"/v2/recebidos/{chave(1)}/manifestacao", json={"tipo": tipo, **corpo}, headers=cab
    )
    if resposta.status_code != 200 or resposta.json()["ja_estava_registrada"]:
        an.eventos.pop()
    return resposta


@pytest.mark.parametrize("justificativa", [None, "Compra que esta empresa nunca fez"])
async def test_onb_222_desconhecimento_sai_com_ou_sem_justificativa(
    cliente, tenant_pronto, endpoints_an, an, justificativa
) -> None:
    """NT 2020.001 v1.60, H01: só a operação não realizada exige; no desconhecimento, `xJust` é opcional no XSD."""
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)))
    corpo = {} if justificativa is None else {"justificativa": justificativa}
    resposta = await _manifestar(cliente, cab, an, "desconhecimento", **corpo)
    assert resposta.status_code == 200, resposta.text
    enviado = etree.fromstring(an.pedidos[-1][1])
    assert enviado.findtext(f".//{{{NS}}}tpEvento") == "210220"
    assert enviado.findtext(f".//{{{NS}}}xJust") == justificativa


async def test_onb_222_dois_eventos_de_cada_tipo_e_vale_o_ultimo(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """Ajuste SINIEF 07/05, cl. 15ª-C, §2º, com o exemplo da NT 2020.001 v1.60 (3.E): confirmar, desconhecer, confirmar."""
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)))
    for tipo, sequencia in (
        ("confirmacao", 1),
        ("desconhecimento", 1),
        ("confirmacao", 2),
        ("desconhecimento", 2),
    ):
        resposta = await _manifestar(cliente, cab, an, tipo, sequencia=sequencia)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["sequencia"] == sequencia
        assert resposta.json()["documento"]["manifestacao"] == tipo
        enviado = etree.fromstring(an.pedidos[-1][1])
        assert enviado.findtext(f".//{{{NS}}}nSeqEvento") == str(sequencia)

    repetida = await _manifestar(cliente, cab, an, "desconhecimento")
    assert repetida.json()["ja_estava_registrada"] is True
    terceira = await _manifestar(cliente, cab, an, "confirmacao")
    assert terceira.status_code == 409, terceira.text
    assert terceira.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert "594" in terceira.json()["fonte"]
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 4


#: As notas de `recebidos_comum` são autorizadas em 01/12/2026, 10:00:05 em Brasília.
FIM_DA_CIENCIA = datetime(2026, 12, 12, 2, 59, tzinfo=UTC)  # 11/12, 23:59 em Brasília
FIM_DA_CONCLUSIVA = datetime(2027, 3, 2, 2, 59, tzinfo=UTC)  # 01/03/2027, 23:59 em Brasília


async def test_onb_222_prazo_da_autorizacao(cliente, tenant_pronto, endpoints_an, an) -> None:
    """Ciência em 10 dias (cl. 15ª-C, §4º; o §1º só afasta o prazo do caput): o último dia vale, o seguinte não sai."""
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)))
    an.relogio["agora"] = FIM_DA_CIENCIA + timedelta(minutes=1)
    tarde = await _manifestar(cliente, cab, an, "ciencia")
    assert tarde.status_code == 409, tarde.text
    assert tarde.json()["codigo"] == "EVENTO_FORA_DO_PRAZO"
    assert tarde.json()["prazo"] == "2026-12-11" and "§4º" in tarde.json()["fonte"]
    assert tarde.json()["proxima_acao"].startswith("registre a manifestação final")
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0
    an.relogio["agora"] = FIM_DA_CIENCIA
    assert (await _manifestar(cliente, cab, an, "ciencia")).status_code == 200


@pytest.mark.parametrize("tipo", ["confirmacao", "desconhecimento", "nao_realizada"])
async def test_onb_222_final_depois_dos_90_dias_e_enviada_e_o_autorizador_decide(
    cliente, tenant_pronto, endpoints_an, an, tipo
) -> None:
    """O prazo do caput não vale nas situações do Anexo II (cl. 15ª-C, §1º), que o motor não reconhece."""
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)))
    corpo = {"justificativa": "Mercadoria devolvida"} if tipo == "nao_realizada" else {}
    an.relogio["agora"] = FIM_DA_CONCLUSIVA + timedelta(minutes=1)
    an.eventos.append(ret_env_evento(chave(1), tipo=TIPOS[tipo], cstat="596"))
    recusada = await cliente.post(
        f"/v2/recebidos/{chave(1)}/manifestacao", json={"tipo": tipo, **corpo}, headers=cab
    )
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 1, "saiu, e quem recusou foi o autorizador"
    assert recusada.status_code == 422, recusada.text
    assert (recusada.json()["codigo"], recusada.json()["cstat"]) == ("MANIFESTACAO_RECUSADA", "596")
    assert recusada.json()["orientacao"]["classe"] == "CORRIGIR_PEDIDO"
    assert "prazo" in recusada.json()["orientacao"]["causa"].lower()
    assert "substitui_referencia" not in recusada.json()["orientacao"]["acao"]
    # A nota do Anexo II passa: a mesma manifestação, na mesma data, registrada.
    aceita = await _manifestar(cliente, cab, an, tipo, **corpo)
    assert (aceita.status_code, aceita.json()["estado"]) == (200, "registrado"), aceita.text


async def test_onb_222_retificacao_em_30_dias_da_primeira(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    """Cl. 15ª-C, §3º: a retificação também sai depois dos dois prazos; quem os confere é o autorizador."""
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)))
    assert (await _manifestar(cliente, cab, an, "confirmacao")).status_code == 200
    await sessao_db.execute(
        # A primeira manifestação conta do envio que a registrou.
        update(NfeManifestacao).values(enviado_em=FIM_DA_CONCLUSIVA - timedelta(days=1))
    )
    await sessao_db.commit()
    an.relogio["agora"] = FIM_DA_CONCLUSIVA + timedelta(days=29, minutes=1)
    tarde = await _manifestar(cliente, cab, an, "desconhecimento")
    assert (tarde.status_code, tarde.json()["sequencia"]) == (200, 1), tarde.text
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 2


# ------------------------------------------------------------------------------------------ ONB-220


async def test_onb_220_cnpj_do_emitente_e_prazo_da_manifestacao(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _recebida(cliente, cab, an, res_nfe(chave(1)), res_nfe(chave(2), cpf=True))
    itens = {
        i["chave"]: i for i in (await cliente.get("/v2/recebidos", headers=cab)).json()["itens"]
    }
    empresa, pessoa = itens[chave(1)], itens[chave(2)]
    assert empresa["emitente"]["CNPJ"] == empresa["emitente"]["documento"] == CNPJ_EMITENTE
    assert pessoa["emitente"]["CNPJ"] is None and "*" in pessoa["emitente"]["documento"]
    assert CPF_EMITENTE not in str(pessoa["emitente"])
    assert empresa["prazo_manifestacao"] == "2027-03-01"
    detalhe = (await cliente.get(f"/v2/recebidos/{chave(1)}", headers=cab)).json()
    assert detalhe["prazo_manifestacao"] == "2027-03-01"

    # Autorizada na vigência do Ajuste SINIEF 44/20 (até 31/05/2026): 180 dias.
    await sessao_db.execute(
        update(DocumentoRecebido).values(autorizado_em=datetime(2026, 5, 31, 15, 0, tzinfo=UTC))
    )
    await sessao_db.commit()
    antiga = (await cliente.get(f"/v2/recebidos/{chave(1)}", headers=cab)).json()
    assert antiga["prazo_manifestacao"] == "2026-11-27"

    await sessao_db.execute(update(DocumentoRecebido).values(autorizado_em=None))
    await sessao_db.commit()
    sem_data = (await cliente.get(f"/v2/recebidos/{chave(1)}", headers=cab)).json()
    assert sem_data["prazo_manifestacao"] is None


# ------------------------------------------------------------------------------------------ ONB-224


async def test_onb_224_xml_completo_so_depois_da_ciencia_e_com_o_hash_do_proprio_corpo(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    chave_nfe, proc = nota_completa()
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave_nfe)),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    resumo = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
    assert resumo.status_code == 409 and resumo.json()["codigo"] == "RECEBIDO_SEM_XML_COMPLETO"
    assert "manifestacao" in resumo.json()["proxima_acao"]

    an.eventos.append(ret_env_evento(chave_nfe, tipo="210210"))
    ciencia = await cliente.post(
        f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
    )
    assert ciencia.status_code == 200, ciencia.text
    an.distribuicao.append(ret_dist("138", ult=2, maximo=2, docs=((2, proc),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    xml = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
    assert xml.status_code == 200
    assert xml.content == proc, "o XML completo, byte a byte"
    sha = hashlib.sha256(xml.content).hexdigest()
    assert xml.headers["x-sha256"] == sha and xml.headers["etag"] == f'"{sha}"'
    igual = await cliente.get(
        f"/v2/recebidos/{chave_nfe}/xml", headers={**cab, "If-None-Match": xml.headers["etag"]}
    )
    assert igual.status_code == 304

    # Outro tenant não alcança a nota: igual a inexistente.
    outro = await tenant_com_escopo(cliente)
    alheio = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=outro["cabecalho"])
    assert alheio.status_code == 404
    inexistente = await cliente.get(f"/v2/recebidos/{chave(9)}/xml", headers=cab)
    assert inexistente.status_code == 404
