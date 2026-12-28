"""Comprovante de Entrega da NF-e (110130) e o cancelamento dele (110131) pelo `/v2`: NT 2021.001 v1.01.

O autorizador é o dublê de `tests/test_contrato_v2_econf.py`, onde está provado o que os eventos com leiaute próprio dividem.
"""

from __future__ import annotations

import logging

import pytest
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import EventoV2
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_comum import NS, cabecalho, pedido, referencia
from tests.test_contrato_v2_ator_interessado import URL_AN, nacional
from tests.test_contrato_v2_econf import (
    _circuitos_limpos,
    _emitida,
    _pedir,
    _proc,
    _rede_sem_trava_estrita,
    _tag,
    _tags,
    enderecos,
    sefaz,
)
from tests.test_contrato_v2_insucesso_entrega import (
    CANCELAR_NOTA,
    LATITUDE,
    LONGITUDE,
    _agora,
    _hash,
    _insucesso,
)

__all__ = ["_circuitos_limpos", "_rede_sem_trava_estrita", "enderecos", "nacional", "sefaz"]

RECEBEDOR, IDENTIDADE = "Recebedora de Teste", "RG 1234567-8"


def _comprovante(chave: str = "", **mudar) -> dict:
    dados = {
        "dhEntrega": _agora(),
        "nDoc": IDENTIDADE,
        "xNome": RECEBEDOR,
        "hashComprovante": _hash(chave),
        **mudar,
    }
    return {"tipo": "comprovante_entrega", "idempotencia": referencia(), "dados": dados}


def _cancelar(protocolo: str) -> dict:
    return {
        "tipo": "cancelamento_comprovante",
        "idempotencia": referencia(),
        "dados": {"nProtEvento": protocolo},
    }


async def test_comprovante_vai_ao_ambiente_nacional_sem_dado_pessoal_fora_do_xml(
    cliente, tenant_pronto, nacional, sefaz, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    quando = _agora()
    corpo = _comprovante(
        chave,
        dhEntrega=quando,
        xNome=f" {RECEBEDOR} ",
        latGPS=LATITUDE,
        longGPS=LONGITUDE,
        dhHashComprovante=quando,
    )
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    ((url, evento),) = sefaz.eventos
    assert url == URL_AN
    raiz = etree.fromstring(evento.encode())
    assert raiz.find(f"{{{NS}}}infEvento").attrib["Id"] == f"ID110130{chave}01"
    assert _tag(evento, "cOrgao") == "91"
    assert _tags(raiz.find(f".//{{{NS}}}detEvento")) == [
        ("descEvento", "Comprovante de Entrega da NF-e"),
        ("cOrgaoAutor", chave[:2]),
        ("tpAutor", "1"),
        ("verAplic", "open_notas_br"),
        ("dhEntrega", quando),
        ("nDoc", IDENTIDADE),
        ("xNome", RECEBEDOR),
        ("latGPS", LATITUDE),
        ("longGPS", LONGITUDE),
        ("hashComprovante", _hash(chave)),
        ("dhHashComprovante", quando),
    ]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/comprovante_entrega/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procEventoNFe_v1.00.xsd", versao="evento-1.00")
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfe.evento")
    )
    assert trilha.ator and trilha.detalhe["tipo_evento"] == "110130"
    for guardado in (str(trilha.detalhe), resposta.text, caplog.text):
        for pessoal in (LATITUDE, LONGITUDE, RECEBEDOR, IDENTIDADE):
            assert pessoal not in guardado


async def test_o_retorno_com_o_orgao_autor_tambem_e_prova_nos_dois_eventos(
    cliente, tenant_pronto, nacional, sefaz, transporte_falso
) -> None:
    """A NT diz que o Ambiente Nacional devolve `cOrgaoAutor`, que o XSD do pacote não aceita no retorno."""
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")

    async def com_orgao(*, url, corpo, timeout_s):
        bruto = await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        assert bruto.count(b"<dhRegEvento>") == 1
        return bruto.replace(
            b"<dhRegEvento>", f"<cOrgaoAutor>{chave[:2]}</cOrgaoAutor><dhRegEvento>".encode()
        )

    transporte_falso["impl"] = com_orgao
    resposta = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave))
    assert resposta.json().get("estado") == "registrado", resposta.text
    protocolo = resposta.json()["prova_evento"]["nProt"]
    cancelado = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert cancelado.json().get("estado") == "registrado", cancelado.text


@pytest.mark.parametrize(
    ("campo", "mudar", "regra"),
    [
        ("dhEntrega", {"minutes": 1}, "P30-10 (821)"),
        ("dhHashComprovante", {"minutes": 1}, "P36-10 (822)"),
        ("dhEntrega", {"days": -2}, "2P30-10 (823)"),
        ("dhHashComprovante", {"days": -2}, "2P36-10 (824)"),
    ],
)
async def test_datas_fora_da_janela_sao_recusadas_antes_do_envio(
    cliente, tenant_pronto, nacional, sefaz, sessao_db, campo, mudar, regra
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(
        cliente, tenant_pronto, ref, _comprovante(chave, **{campo: _agora(**mudar)})
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == regra
    assert campo in resposta.json()["detail"] and "NT 2021.001 v1.01" in resposta.json()["detail"]
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


@pytest.mark.parametrize(
    "mudar",
    [
        {"dhEntrega": 1767225600},
        {"dhEntrega": "2026-12-27T10:00:00"},
        {"nDoc": "1"},
        {"nDoc": "1" * 21},
        {"xNome": "A"},
        {"xNome": "A" * 61},
        {"xNome": None},
        {"latGPS": "-16.68"},
        {"longGPS": "181.000000"},
        {"hashComprovante": "a" * 28},
        {"imagem": "Zm90bw=="},
    ],
)
async def test_corpo_fora_da_forma_e_422(cliente, tenant_pronto, nacional, sefaz, mudar) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave, **mudar))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][:2] == ["body", "dados"]
    assert RECEBEDOR not in resposta.text and "Zm90bw" not in resposta.text
    assert sefaz.eventos == []


async def test_cancelamento_na_mesma_sequencia_e_novo_comprovante_na_seguinte(
    cliente, tenant_pronto, nacional, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    primeiro = (await _pedir(cliente, tenant_pronto, ref, _comprovante(chave))).json()
    protocolo = primeiro["prova_evento"]["nProt"]
    errado = _cancelar("343260000000777")
    errado["dados"]["nSeqEvento"] = 1
    recusado = await _pedir(cliente, tenant_pronto, ref, errado)
    assert recusado.json()["detalhes"][0]["regra"] == "4P23-10 (460)", recusado.text

    resposta = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    url, evento = sefaz.eventos[-1]
    assert (url, _tag(evento, "cOrgao")) == (URL_AN, "91")
    assert _tags(etree.fromstring(evento.encode()).find(f".//{{{NS}}}detEvento")) == [
        ("descEvento", "Cancelamento Comprovante de Entrega da NF-e"),
        ("cOrgaoAutor", chave[:2]),
        ("tpAutor", "1"),
        ("verAplic", "open_notas_br"),
        ("nProtEvento", protocolo),
    ]
    novo = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave))
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 2)


async def test_a_simulacao_recusa_como_o_autorizador(cliente, tenant_pronto, sefaz) -> None:
    corpo = pedido()
    emitida = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    ref, chave = corpo["referencia"], emitida.json()["chave"]
    primeiro = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave))
    assert primeiro.json()["estado"] == "registrado", primeiro.text
    segundo = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave))
    assert segundo.json()["rejeicao"]["cStat"] == "825", segundo.text
    nota = await _pedir(cliente, tenant_pronto, ref, CANCELAR_NOTA)
    assert nota.json()["rejeicao"]["cStat"] == "826", nota.text
    # O insucesso é outro tipo: a regra 825 é por tipo de evento.
    insucesso = await _pedir(cliente, tenant_pronto, ref, _insucesso(chave))
    assert insucesso.json()["estado"] == "registrado", insucesso.text
    protocolo = primeiro.json()["prova_evento"]["nProt"]
    cancelado = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert cancelado.json()["estado"] == "registrado", cancelado.text
    assert sefaz.eventos == [] and sefaz.consultas == []


async def test_a_nfce_nao_tem_comprovante(cliente, tenant_pronto, nacional, sefaz) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfce")
    resposta = await _pedir(cliente, tenant_pronto, ref, _comprovante(chave), "nfce")
    assert resposta.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO", resposta.text


async def test_sem_resposta_a_repeticao_reenvia_o_mesmo_xml(
    cliente, tenant_pronto, nacional, sefaz
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _comprovante(chave)
    sefaz.respostas = [TimeoutError("sem resposta"), "573"]
    queda = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (queda.status_code, queda.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    sefaz.listados = (_proc(sefaz.eventos[0][1]),)
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.json()["estado"] == "registrado", repetido.text
    assert sefaz.eventos[0] == sefaz.eventos[1]
