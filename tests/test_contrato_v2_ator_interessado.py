"""Ator Interessado na NF-e, Transportador (110150) pelo `/v2`: NT 2020.007 v1.10.

O autorizador é o dublê de `tests/test_contrato_v2_econf.py`, onde está provado o que os eventos com leiaute próprio dividem.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe import ator_interessado
from app.nfe.evento_proprio import Contexto, ler_nota
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import DESTINATARIO, NS, cabecalho, pedido, referencia
from tests.test_contrato_v2_econf import (
    CNPJ_LOJA,
    _circuitos_limpos,
    _emitida,
    _endereco,
    _envelhecer,
    _pedir,
    _reconsultar,
    _rede_sem_trava_estrita,
    _tag,
    _tags,
    enderecos,
    sefaz,
)

__all__ = ["_circuitos_limpos", "_rede_sem_trava_estrita", "enderecos", "sefaz"]

URL_AN = "https://homologacao.nacional.invalida/nfe/evento"
TRANSPORTADORA = "11444777000161"
MOTORISTA = "52998224725"


@pytest.fixture
async def nacional(sessao_db, enderecos) -> None:
    sessao_db.add(_endereco(ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_AN, uf="AN", autorizador="AN"))
    await sessao_db.commit()


def _ator(permite: str = "0", **autorizado) -> dict:
    return {
        "tipo": "ator_interessado",
        "idempotencia": referencia(),
        "dados": {
            "autXML": autorizado or {"CNPJ": TRANSPORTADORA},
            "tpAutorizacao": permite,
        },
    }


async def test_o_ator_vai_ao_ambiente_nacional_e_o_documento_nao_vai_para_a_trilha(
    cliente, tenant_pronto, nacional, sefaz, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator("1", CPF=MOTORISTA))
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    ((url, evento),) = sefaz.eventos
    assert url == URL_AN
    raiz = etree.fromstring(evento.encode())
    assert raiz.find(f"{{{NS}}}infEvento").attrib["Id"] == f"ID110150{chave}01"
    assert _tag(evento, "cOrgao") == "91"
    detalhe = raiz.find(f".//{{{NS}}}detEvento")
    autorizado = detalhe.find(f"{{{NS}}}autXML")
    assert _tags(autorizado) == [("CPF", MOTORISTA)]
    detalhe.remove(autorizado)
    assert _tags(detalhe) == [
        ("descEvento", "Ator interessado na NF-e"),
        ("cOrgaoAutor", chave[:2]),
        ("tpAutor", "1"),
        ("verAplic", "open_notas_br"),
        ("tpAutorizacao", "1"),
        ("xCondUso", ator_interessado.CONDICAO_DE_USO),
    ]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/ator_interessado/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procEventoAtorInteressado_v1.00.xsd", versao="ator-1.00")
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfe.evento")
    )
    assert trilha.ator and trilha.detalhe["tipo_evento"] == "110150"
    for guardado in (str(trilha.detalhe), resposta.text, caplog.text):
        assert MOTORISTA not in guardado


async def test_varias_transportadoras_e_a_mesma_nao_repete(
    cliente, tenant_pronto, nacional, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    primeira = await _pedir(cliente, tenant_pronto, ref, _ator())
    segunda = await _pedir(cliente, tenant_pronto, ref, _ator(CPF=MOTORISTA))
    assert [r.json()["sequencia"] for r in (primeira, segunda)] == [1, 2], segunda.text
    assert "xCondUso" not in sefaz.eventos[0][1]
    for autorizado in ({"CNPJ": TRANSPORTADORA}, {"CPF": MOTORISTA}):
        repetida = await _pedir(cliente, tenant_pronto, ref, _ator(**autorizado))
        assert repetida.json()["detalhes"][0]["regra"] == "3P15-10 (423)", repetida.text
        assert next(iter(autorizado.values())) not in repetida.text
    assert len(sefaz.eventos) == 2


@pytest.mark.parametrize(
    ("autorizado", "regra"),
    [
        ({"CNPJ": "11444777000160"}, "P24-10 (323)"),
        ({"CPF": "52998224726"}, "P25-10 (325)"),
        ({"CNPJ": CNPJ_LOJA}, "2P24-10 (421)"),
        ({"CPF": DESTINATARIO["documento"]}, "P24-14 (422)"),
    ],
)
async def test_regras_do_autorizado_antes_do_envio(
    cliente, tenant_pronto, nacional, sefaz, sessao_db, autorizado, regra
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator(**autorizado))
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == regra
    assert next(iter(autorizado.values())) not in resposta.text
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


async def test_quem_ja_esta_no_aut_xml_da_nota(sessao_db) -> None:
    nota = ler_nota(
        f'<NFe xmlns="{NS}"><infNFe><emit><CNPJ>{CNPJ_LOJA}</CNPJ></emit>'
        f"<autXML><CNPJ>{TRANSPORTADORA}</CNPJ></autXML></infNFe></NFe>"
    )
    contexto = Contexto(
        sessao=sessao_db, documento=FiscalDocument(), nota=nota, agora=datetime.now(UTC)
    )
    with pytest.raises(ErroDeCliente) as erro:
        await ator_interessado.conferir_autorizado(contexto, "CNPJ", TRANSPORTADORA)
    assert erro.value.extras["detalhes"][0]["regra"] == "P24-18 (423)"


async def test_cnpj_alfanumerico_nao_cabe_no_xsd(cliente, tenant_pronto, nacional, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator(CNPJ="12ABC34501DE35"))
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        422,
        "CNPJ_ALFANUMERICO_NAO_ACEITO",
    )
    assert sefaz.eventos == []


@pytest.mark.parametrize(
    "dados",
    [
        {"autXML": {}, "tpAutorizacao": "0"},
        {"autXML": {"CNPJ": TRANSPORTADORA, "CPF": MOTORISTA}, "tpAutorizacao": "0"},
        {"autXML": {"CPF": "1"}, "tpAutorizacao": "0"},
        {"autXML": {"CNPJ": TRANSPORTADORA}},
        {"autXML": {"CNPJ": TRANSPORTADORA}, "tpAutorizacao": "2"},
        {"autXML": {"CNPJ": TRANSPORTADORA}, "tpAutorizacao": "0", "tpAutor": "2"},
    ],
)
async def test_corpo_fora_da_forma_e_422(cliente, tenant_pronto, nacional, sefaz, dados) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, {**_ator(), "dados": dados})
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][:2] == ["body", "dados"]
    assert sefaz.eventos == []


async def test_so_a_nfe_tem_o_evento(cliente, tenant_pronto, nacional, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfce")
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator(), "nfce")
    assert resposta.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO", resposta.text


async def test_sem_endereco_do_ambiente_nacional_nao_escolhe_outro(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator())
    assert (resposta.status_code, resposta.json()["codigo"]) == (501, "TRANSMISSAO_NAO_DISPONIVEL")
    assert "AN" in resposta.json()["detail"]
    assert sefaz.eventos == []


async def test_a_sequencia_para_em_20(cliente, tenant_pronto, nacional, sefaz, sessao_db) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    await _pedir(cliente, tenant_pronto, ref, _ator())
    await sessao_db.execute(update(NfeEvento).values(sequencia=20))
    await sessao_db.commit()
    resposta = await _pedir(cliente, tenant_pronto, ref, _ator(CPF=MOTORISTA))
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert "1..20" in resposta.json()["detail"]
    assert len(sefaz.eventos) == 1


async def test_na_simulacao_registra_sem_endereco(cliente, tenant_pronto, sefaz) -> None:
    corpo = pedido()
    await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    resposta = await _pedir(cliente, tenant_pronto, corpo["referencia"], _ator("1"))
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert resposta.json()["prova_evento"]["nProt"].startswith("9")
    assert sefaz.eventos == [] and sefaz.consultas == []


async def test_sem_resposta_reenvia_o_mesmo_xml_e_a_ausencia_na_uf_nao_prova(
    cliente, tenant_pronto, nacional, sefaz, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _ator()
    sefaz.respostas = [TimeoutError("sem resposta")]
    queda = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (queda.status_code, queda.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    await _envelhecer(sessao_db)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert consulta.json()["estado"] == "situacao_incerta", consulta.text
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (repetido.json()["estado"], repetido.json()["sequencia"]) == ("registrado", 1)
    assert sefaz.eventos[0] == sefaz.eventos[1]


async def test_autorizar_em_outra_nota_nao_impede(cliente, tenant_pronto, nacional, sefaz) -> None:
    primeira, _ = await _emitida(cliente, tenant_pronto, "nfe")
    outra, _ = await _emitida(cliente, tenant_pronto, "nfe")
    for ref in (primeira, outra):
        resposta = await _pedir(cliente, tenant_pronto, ref, _ator())
        assert resposta.json()["estado"] == "registrado", resposta.text


async def test_evento_sem_registro_nao_conta_como_autorizado(
    cliente, tenant_pronto, nacional, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = ["371"]
    recusado = await _pedir(cliente, tenant_pronto, ref, _ator())
    assert recusado.json()["rejeicao"]["cStat"] == "371", recusado.text
    novo = await _pedir(cliente, tenant_pronto, ref, _ator())
    assert novo.json()["estado"] == "registrado", novo.text


async def test_evento_sem_resposta_nao_conta_como_autorizado(
    cliente, tenant_pronto, nacional, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, _ator())).status_code == 504
    novo = await _pedir(cliente, tenant_pronto, ref, _ator())
    assert (novo.status_code, novo.json()["sequencia"]) == (201, 2), novo.text


async def test_o_circuito_e_o_do_ambiente_nacional(cliente, tenant_pronto, nacional, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    registro_padrao._circuitos.clear()
    await _pedir(cliente, tenant_pronto, ref, _ator())
    assert [nome.split(":")[1] for nome in registro_padrao.estados()] == ["AN"]
