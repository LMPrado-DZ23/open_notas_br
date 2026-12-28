"""Insucesso na entrega da NF-e (110192) e o cancelamento dele (110193) pelo `/v2`: NT 2023.005 v1.02.

O autorizador é o dublê de `tests/test_contrato_v2_econf.py`. O que os eventos com leiaute próprio dividem (reserva, repetição,
573, reconsulta) está provado lá; aqui, o que é deste evento e que ele usa o mesmo caminho.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from datetime import UTC, datetime, timedelta

import pytest
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import EventoV2
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_comum import NS, cabecalho, pedido, referencia
from tests.test_contrato_v2_econf import (
    URL_SVRS,
    _circuitos_limpos,
    _emitida,
    _pedir,
    _proc,
    _reconsultar,
    _rede_sem_trava_estrita,
    _tag,
    _tags,
    enderecos,
    sefaz,
)
from tests.test_produtor_rural_rotas import CPF, SERIE, _emitente, produtor

__all__ = ["_circuitos_limpos", "_rede_sem_trava_estrita", "enderecos", "produtor", "sefaz"]

JUSTIFICATIVA = "Portaria fechada por obra na rua inteira"
LATITUDE, LONGITUDE = "-16.686891", "-49.264794"
CANCELAR_NOTA = {
    "tipo": "cancelamento",
    "idempotencia": "cancela-a-nota",
    "dados": {"justificativa": "Cancelamento por erro de digitacao"},
}


def _hash(chave: str) -> str:
    """A conta da NT (P36): SHA-1, em Base64, da chave seguida da imagem em Base64."""
    imagem = base64.b64encode(b"foto da fachada").decode()
    return base64.b64encode(hashlib.sha1((chave + imagem).encode()).digest()).decode()


def _agora(**mudar) -> str:
    return (datetime.now(FUSO_BRASILIA) + timedelta(**mudar)).isoformat(timespec="seconds")


def _insucesso(chave: str = "", **mudar) -> dict:
    dados = {
        "dhTentativaEntrega": _agora(),
        "tpMotivo": "1",
        "hashTentativaEntrega": _hash(chave),
        **mudar,
    }
    return {"tipo": "insucesso_entrega", "idempotencia": referencia(), "dados": dados}


def _cancelar(protocolo: str, **dados) -> dict:
    return {
        "tipo": "cancelamento_insucesso",
        "idempotencia": referencia(),
        "dados": {"nProtEvento": protocolo, **dados},
    }


async def test_insucesso_vai_a_svrs_com_todos_os_campos_e_sem_dado_pessoal_na_trilha(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    quando = _agora()
    corpo = _insucesso(
        chave,
        dhTentativaEntrega=quando,
        nTentativa=2,
        tpMotivo="4",
        xJustMotivo=f"  {JUSTIFICATIVA} ",
        latGPS=LATITUDE,
        longGPS=LONGITUDE,
        dhHashTentativaEntrega=quando,
    )
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 201, resposta.text
    saida = resposta.json()
    assert (saida["estado"], saida["sequencia"]) == ("registrado", 1)
    assert saida["prova_evento"]["tpEvento"] == "110192"

    ((url, evento),) = sefaz.eventos
    assert url == URL_SVRS
    raiz = etree.fromstring(evento.encode())
    assert raiz.find(f"{{{NS}}}infEvento").attrib["Id"] == f"ID110192{chave}01"
    assert _tag(evento, "cOrgao") == "92"
    assert _tags(raiz.find(f".//{{{NS}}}detEvento")) == [
        ("descEvento", "Insucesso na Entrega da NF-e"),
        ("cOrgaoAutor", chave[:2]),
        ("verAplic", "open_notas_br"),
        ("dhTentativaEntrega", quando),
        ("nTentativa", "2"),
        ("tpMotivo", "4"),
        ("xJustMotivo", JUSTIFICATIVA),
        ("latGPS", LATITUDE),
        ("longGPS", LONGITUDE),
        ("hashTentativaEntrega", _hash(chave)),
        ("dhHashTentativaEntrega", quando),
    ]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/insucesso_entrega/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procEventoInsucessoNFe_v1.00.xsd", versao="insucesso-1.00")

    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfe.evento")
    )
    assert trilha.ator and trilha.detalhe["tipo_evento"] == "110192"
    for guardado in (str(trilha.detalhe), resposta.text, caplog.text):
        assert LATITUDE not in guardado and LONGITUDE not in guardado
        assert JUSTIFICATIVA not in guardado


async def test_so_os_obrigatorios_e_a_hora_sai_no_fuso_de_brasilia(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _insucesso(chave, dhTentativaEntrega=_agora())
    local = corpo["dados"]["dhTentativaEntrega"]
    corpo["dados"]["dhTentativaEntrega"] = datetime.fromisoformat(local).astimezone(UTC).isoformat()
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "registrado", resposta.text
    detalhe = etree.fromstring(sefaz.eventos[0][1].encode()).find(f".//{{{NS}}}detEvento")
    assert _tags(detalhe)[3:] == [
        ("dhTentativaEntrega", local),
        ("tpMotivo", "1"),
        ("hashTentativaEntrega", _hash(chave)),
    ]


@pytest.mark.parametrize(
    ("campo", "mudar", "regra"),
    [
        ("dhTentativaEntrega", {"minutes": 1}, "P30-10 (821)"),
        ("dhHashTentativaEntrega", {"minutes": 1}, "P37-10 (822)"),
        ("dhTentativaEntrega", {"days": -2}, "2P30-10 (823)"),
        ("dhHashTentativaEntrega", {"days": -2}, "2P36-10 (824)"),
    ],
)
async def test_datas_fora_da_janela_sao_recusadas_antes_do_envio(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, campo, mudar, regra
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _insucesso(chave, **{campo: _agora(**mudar)})
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == regra
    assert campo in resposta.json()["detail"] and "NT 2023.005 v1.02" in resposta.json()["detail"]
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


@pytest.mark.parametrize(
    "mudar",
    [
        {"dhTentativaEntrega": 1767225600},
        {"dhTentativaEntrega": "2026-12-27T10:00:00"},
        {"nTentativa": "2"},
        {"nTentativa": 1000},
        {"tpMotivo": "5"},
        {"tpMotivo": "4"},
        {"xJustMotivo": JUSTIFICATIVA},
        {"tpMotivo": "4", "xJustMotivo": "curta"},
        {"tpMotivo": "4", "xJustMotivo": "x" * 251},
        {"latGPS": "-16.68"},
        {"latGPS": "91.000000"},
        {"latGPS": -16.686891},
        {"longGPS": "181.000000"},
        {"hashTentativaEntrega": "a" * 28},
        {"hashTentativaEntrega": "qUqP5cyxm6YcTAhz05Hph5gvu9N="},
        {"imagem": "Zm90bw=="},
    ],
)
async def test_corpo_fora_da_forma_e_422_e_nao_repete_o_valor(
    cliente, tenant_pronto, enderecos, sefaz, mudar
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave, **mudar))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][:2] == ["body", "dados"]
    assert "Zm90bw" not in resposta.text and "-16.68" not in resposta.text
    assert sefaz.eventos == []


async def test_texto_fora_do_leiaute_e_422_sem_o_valor(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _insucesso(chave, tpMotivo="4", xJustMotivo=JUSTIFICATIVA + " \u20ac")
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert "xJustMotivo" in resposta.text and JUSTIFICATIVA not in resposta.text
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


async def test_a_nfce_nao_tem_insucesso_na_entrega(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfce")
    resposta = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave), "nfce")
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        422,
        "EVENTO_INEXISTENTE_NO_MODELO",
    )
    assert sefaz.eventos == []


async def test_cancelamento_na_mesma_sequencia_e_novo_insucesso_na_seguinte(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    primeiro = (await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))).json()
    protocolo = primeiro["prova_evento"]["nProt"]
    errado = await _pedir(cliente, tenant_pronto, ref, _cancelar("343260000000777", nSeqEvento=1))
    assert errado.json()["detalhes"][0]["regra"] == "4P22-10 (460)", errado.text
    desconhecido = await _pedir(cliente, tenant_pronto, ref, _cancelar("343260000000777"))
    assert desconhecido.json()["detalhes"][0]["regra"] == "4P15-10 (459)"

    resposta = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    url, evento = sefaz.eventos[-1]
    assert url == URL_SVRS
    assert _tag(evento, "cOrgao") == "92"
    assert _tags(etree.fromstring(evento.encode()).find(f".//{{{NS}}}detEvento")) == [
        ("descEvento", "Cancelamento Insucesso na Entrega da NF-e"),
        ("cOrgaoAutor", chave[:2]),
        ("verAplic", "open_notas_br"),
        ("nProtEvento", protocolo),
    ]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/cancelamento_insucesso/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procEventoNFe_v1.00.xsd", versao="evento-1.00")
    repetido = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert repetido.json()["detalhes"][0]["regra"] == "3P15-10 (573)"

    novo = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 2)


async def test_outro_insucesso_valendo_quem_recusa_e_o_autorizador(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    """O anterior pode ter sido cancelado por outro sistema: o motor envia, e o 825 volta como rejeição."""
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    sefaz.respostas = ["825", "826"]
    segundo = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert (segundo.json()["estado"], segundo.json()["rejeicao"]["cStat"]) == ("rejeitado", "825")
    nota = await _pedir(cliente, tenant_pronto, ref, CANCELAR_NOTA)
    assert (nota.json()["estado"], nota.json()["rejeicao"]["cStat"]) == ("rejeitado", "826")
    documento = await cliente.get(f"/v2/nfe/documentos/{ref}", headers=tenant_pronto["cabecalho"])
    assert documento.json()["estado"] == "autorizado"


async def test_a_simulacao_recusa_como_o_autorizador(cliente, tenant_pronto, sefaz) -> None:
    corpo = pedido()
    emitida = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    ref, chave = corpo["referencia"], emitida.json()["chave"]
    primeiro = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert primeiro.json()["estado"] == "registrado", primeiro.text
    protocolo = primeiro.json()["prova_evento"]["nProt"]
    assert protocolo.startswith("9")

    segundo = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert segundo.json()["estado"] == "rejeitado", segundo.text
    assert segundo.json()["rejeicao"]["cStat"] == "825"
    assert segundo.json()["rejeicao"]["xMotivo"].startswith("SIMULACAO:")
    recusado = await _pedir(cliente, tenant_pronto, ref, CANCELAR_NOTA)
    assert recusado.json()["estado"] == "rejeitado", recusado.text
    assert recusado.json()["rejeicao"]["cStat"] == "826"

    cancelado = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert cancelado.json().get("estado") == "registrado", cancelado.text
    outro = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert (outro.json()["estado"], outro.json()["sequencia"]) == ("registrado", 2), outro.text
    await _pedir(cliente, tenant_pronto, ref, _cancelar(outro.json()["prova_evento"]["nProt"]))
    nota = await _pedir(
        cliente, tenant_pronto, ref, {**CANCELAR_NOTA, "idempotencia": "cancela-de-novo"}
    )
    assert nota.json()["estado"] == "registrado", nota.text
    assert sefaz.eventos == [] and sefaz.consultas == []


async def test_na_simulacao_o_insucesso_de_uma_nota_nao_impede_cancelar_outra(
    cliente, tenant_pronto, sefaz
) -> None:
    referencias = []
    for _ in range(2):
        corpo = pedido()
        emitida = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
        )
        referencias.append((corpo["referencia"], emitida.json()["chave"]))
    (com_insucesso, chave), (outra, _) = referencias
    await _pedir(cliente, tenant_pronto, com_insucesso, _insucesso(chave))
    cancelada = await _pedir(cliente, tenant_pronto, outra, CANCELAR_NOTA)
    assert cancelada.json()["estado"] == "registrado", cancelada.text


async def test_o_circuito_e_o_de_quem_recebe_o_evento(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    """A SVRS fora do ar não pode fechar o caminho da UF, nem o contrário."""
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    registro_padrao._circuitos.clear()
    await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert [nome.split(":")[1] for nome in registro_padrao.estados()] == ["SVRS"]


async def test_sem_resposta_a_repeticao_reenvia_o_mesmo_xml(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _insucesso(chave)
    sefaz.respostas = [TimeoutError("sem resposta"), "573"]
    queda = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (queda.status_code, queda.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert queda.json()["pode_ter_sido_processada"] is True
    sefaz.listados = (_proc(sefaz.eventos[0][1]),)
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.json()["estado"] == "registrado", repetido.text
    assert sefaz.eventos[0][1] == sefaz.eventos[1][1]


async def test_reconsulta_com_prova_registra(cliente, tenant_pronto, enderecos, sefaz) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _insucesso(chave)
    sefaz.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (await _reconsultar(cliente, tenant_pronto, ref, corpo)).json()[
        "estado"
    ] == "situacao_incerta"
    sefaz.listados = (_proc(sefaz.eventos[0][1]),)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "registrado", resposta.text


async def test_produtor_rural_assina_com_o_cpf(cliente, produtor) -> None:
    corpo = pedido(emitente=_emitente(), serie=SERIE)
    emitida = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(produtor["cabecalho"], corpo)
    )
    ref = corpo["referencia"]
    resposta = await _pedir(cliente, produtor, ref, _insucesso(emitida.json()["chave"]))
    assert resposta.json()["estado"] == "registrado", resposta.text
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/insucesso_entrega/1/xml",
        headers=produtor["cabecalho"],
    )
    assert _tag(xml.text.split("?>")[-1], "CPF") == CPF
