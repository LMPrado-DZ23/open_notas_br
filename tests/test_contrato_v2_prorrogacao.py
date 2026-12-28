"""Prorrogação da suspensão do ICMS na remessa para industrialização (111500 a 111503) pelo `/v2`: NT 2015.001 v1.30.

O autorizador é o dublê de `tests/test_contrato_v2_econf.py`, onde está provado o que os eventos com leiaute próprio dividem.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from unittest.mock import DEFAULT, patch

import pytest
from app.api.v2.documentos import EventoNfeV2In
from app.contrato_v2.prorrogacao import DadosProrrogacaoIn
from app.db.models.contrato_v2 import EventoV2
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_engine
from app.nfe import evento as evento_nfe
from app.nfe.validacao import ErroValidacaoNFe, validar_xml
from app.recebidos import leitura_nfe
from lxml import etree
from sqlalchemy import event, select

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE, NS, cabecalho, item, pedido, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import proc_evento
from tests.test_contrato_v2_econf import (
    _circuitos_limpos,
    _emitida,
    _endereco,
    _envelhecer,
    _pedir,
    _proc,
    _reconsultar,
    _rede_sem_trava_estrita,
    _tag,
    _tags,
    enderecos,
    sefaz,
)
from tests.test_nfe_recebidos_integracao import AGORA, _AmbienteNacional, _ligar, endpoints_an

__all__ = ["_circuitos_limpos", "_rede_sem_trava_estrita", "enderecos", "endpoints_an", "sefaz"]

PACOTE = Path("sources/oficiais/nfe-eventos-2026-12-27/Evento_Prorrog_Indust_1.0.zip")
PRAZOS = {"1": "111500", "2": "111501"}
CANCELAMENTOS = {"1": "111502", "2": "111503"}
UFS = {"SP": ("35", "3550308", "Sao Paulo"), "MG": ("31", "3106200", "Belo Horizonte")}


def _url(uf: str, servico: str = "evento") -> str:
    return f"https://homologacao.{uf.lower()}.invalida/nfe/{servico}"


@pytest.fixture(autouse=True)
async def ufs(sessao_db, enderecos) -> None:
    for uf in UFS:
        for servico, nome in (
            (ServicoSefaz.NFE_AUTORIZACAO, "ws"),
            (ServicoSefaz.NFE_CONSULTA_PROTOCOLO, "consulta"),
            (ServicoSefaz.NFE_RECEPCAO_EVENTO, "evento"),
        ):
            sessao_db.add(_endereco(servico, _url(uf, nome), uf=uf, autorizador=uf))
    await sessao_db.commit()


def _na_uf(uf: str) -> dict:
    """Emitente e destinatário da mesma UF."""
    _, codigo, municipio = UFS[uf]
    endereco = {"uf": uf, "codigo_municipio": codigo, "municipio": municipio}
    return {"emitente": {**EMITENTE, **endereco}, "destinatario": {**DESTINATARIO, **endereco}}


async def _remessa(cliente, tenant, uf: str = "SP") -> tuple[str, str]:
    """NF-e de remessa com dois itens: 2 e 5 unidades."""
    itens = [item(), item(cProd="SKU2", qCom_dec="5", vUnCom_cents=2000)]
    ref, chave = await _emitida(cliente, tenant, "nfe", **_na_uf(uf), itens=itens)
    assert chave[:2] == UFS[uf][0]
    return ref, chave


def _prorrogar(prazo: str = "1", itens: dict[int, str] | None = None) -> dict:
    return {
        "tipo": f"prorrogacao_{prazo}_prazo",
        "idempotencia": referencia(),
        "dados": {
            "itemPedido": [
                {"numItem": numero, "qtdeItem_dec": quantidade}
                for numero, quantidade in (itens or {1: "2"}).items()
            ]
        },
    }


def _cancelar(prazo: str, protocolo: str, **dados) -> dict:
    return {
        "tipo": f"cancelamento_prorrogacao_{prazo}",
        "idempotencia": referencia(),
        "dados": {"nProtEvento": protocolo, **dados},
    }


def _itens(evento: str) -> list[tuple[str, str]]:
    raiz = etree.fromstring(evento.encode())
    return [
        (no.attrib["numItem"], no.findtext(f"{{{NS}}}qtdeItem"))
        for no in raiz.iterfind(f".//{{{NS}}}itemPedido")
    ]


# ------------------------------------------------------------------ pedido


@pytest.mark.parametrize("prazo", ["1", "2"])
async def test_o_pedido_vai_a_uf_da_nota_com_o_protocolo_dela(
    cliente, tenant_pronto, sefaz, sessao_db, prazo
) -> None:
    ref, chave = await _remessa(cliente, tenant_pronto)
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar(prazo, {1: "1", 2: "3.5000"}))
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    ((url, evento),) = sefaz.eventos
    assert url == _url("SP")
    raiz = etree.fromstring(evento.encode())
    assert raiz.find(f"{{{NS}}}infEvento").attrib["Id"] == f"ID{PRAZOS[prazo]}{chave}01"
    assert _tag(evento, "cOrgao") == "35"
    detalhe = raiz.find(f".//{{{NS}}}detEvento")
    # Sem `cOrgaoAutor`, `tpAutor` nem `verAplic`: este leiaute não os tem.
    assert [tag for tag, _ in _tags(detalhe)] == ["descEvento", "nProt", "itemPedido", "itemPedido"]
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert _tag(documento.xml_autorizado, "nProt") == _tag(evento, "nProt")
    assert _tag(evento, "descEvento") == "Pedido de Prorrogação"
    assert _itens(evento) == [("1", "1"), ("2", "3.5000")]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/prorrogacao_{prazo}_prazo/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procRemIndus_v1.00.xsd", versao="prorrogacao-1.00")


async def test_o_conteudo_e_o_do_exemplo_oficial(cliente, tenant_pronto, sefaz, sessao_db) -> None:
    """EPP1.xml do pacote: os três itens com quantidade 1. Só a descrição (com ou sem acento) é escolha de quem emite."""
    ref, chave = await _emitida(
        cliente,
        tenant_pronto,
        "nfe",
        **_na_uf("SP"),
        itens=[item(cProd=f"SKU{n}") for n in (1, 2, 3)],
    )
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    protocolo = _tag(documento.xml_autorizado, "nProt")
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar("1", {1: "1", 2: "1", 3: "1"}))
    assert resposta.status_code == 201, resposta.text

    def canonico(texto: str) -> bytes:
        no = etree.fromstring(texto.encode(), etree.XMLParser(remove_blank_text=True))
        return etree.tostring(no, method="c14n", exclusive=True)

    exemplo = zipfile.ZipFile(PACOTE).read("Schemas/EPP1.xml").decode()
    esperado = exemplo.replace("000000000000001", protocolo).replace("Prorrogacao", "Prorrogação")
    enviado = etree.fromstring(sefaz.eventos[0][1].encode()).find(f".//{{{NS}}}detEvento")
    assert canonico(etree.tostring(enviado, encoding="unicode")) == canonico(esperado)


async def test_em_minas_so_o_pedido_completo(cliente, tenant_pronto, sefaz) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto, "MG")
    for parcial in ({1: "2"}, {1: "2", 2: "4"}):
        resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar("1", parcial))
        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
        assert resposta.json()["detalhes"][0]["regra"] == "§3.1", resposta.text
    completo = await _pedir(cliente, tenant_pronto, ref, _prorrogar("1", {2: "5.0", 1: "2.0000"}))
    assert completo.status_code == 201, completo.text
    ((url, evento),) = sefaz.eventos
    assert (url, _tag(evento, "cOrgao")) == (_url("MG"), "31")


async def test_uf_que_nao_adotou_a_norma_e_recusada(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar())
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == "§1"
    assert "MG e SP" in resposta.json()["detail"] and "GO" in resposta.json()["detail"]
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


@pytest.mark.parametrize(
    ("itens", "campo"),
    [({3: "1"}, "3"), ({1: "2.0001"}, "1"), ({2: "0"}, "2"), ({2: "0.0000"}, "2")],
)
async def test_item_e_quantidade_sao_os_da_nota(
    cliente, tenant_pronto, sefaz, itens, campo
) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar("1", itens))
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    detalhe = resposta.json()["detalhes"][0]
    assert detalhe["regra"] in {"P21", "P22"} and f"item {campo}" in detalhe["recebido"]
    assert sefaz.eventos == []


@pytest.mark.parametrize(
    "itens",
    [
        [],
        [{"numItem": 1}],
        [{"qtdeItem_dec": "1"}],
        [{"numItem": 0, "qtdeItem_dec": "1"}],
        [{"numItem": 991, "qtdeItem_dec": "1"}],
        [{"numItem": "1", "qtdeItem_dec": "1"}],
        [{"numItem": 1, "qtdeItem_dec": 1}],
        [{"numItem": 1, "qtdeItem_dec": "01"}],
        [{"numItem": 1, "qtdeItem_dec": "1,5"}],
        [{"numItem": 1, "qtdeItem_dec": "1.00000"}],
        [{"numItem": 1, "qtdeItem_dec": "123456789012"}],
        [{"numItem": 1, "qtdeItem_dec": "1", "outro": 1}],
        [{"numItem": 1, "qtdeItem_dec": "1"}, {"numItem": 1, "qtdeItem_dec": "1"}],
    ],
)
async def test_corpo_fora_da_forma_e_422(cliente, tenant_pronto, sefaz, itens) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    corpo = {**_prorrogar(), "dados": {"itemPedido": itens}}
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][:2] == ["body", "dados"]
    assert sefaz.eventos == []


def test_ate_990_itens() -> None:
    itens = [{"numItem": n, "qtdeItem_dec": "1"} for n in range(1, 991)]
    base = {**_prorrogar(), "dados": {"itemPedido": itens}}
    assert isinstance(EventoNfeV2In.model_validate(base).dados, DadosProrrogacaoIn)
    descricao = EventoNfeV2In.model_json_schema()["$defs"]["DadosProrrogacaoIn"]
    assert descricao["properties"]["itemPedido"]["maxItems"] == 990


async def test_pedidos_cumulativos_seguem_a_sequencia_do_tipo(
    cliente, tenant_pronto, sefaz
) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    saidas = [
        await _pedir(cliente, tenant_pronto, ref, corpo)
        for corpo in (_prorrogar("1"), _prorrogar("1"), _prorrogar("2"))
    ]
    assert [s.json()["sequencia"] for s in saidas] == [1, 2, 1], [s.text for s in saidas]


async def test_a_nfce_nao_tem_o_evento(cliente, tenant_pronto, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfce")
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar(), "nfce")
    assert resposta.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO", resposta.text


async def test_o_136_nao_existe_nesta_norma_mas_e_registro(cliente, tenant_pronto, sefaz) -> None:
    """A NT só prevê o 135. O 136 tem o mesmo sentido dos outros eventos: registrado."""
    ref, _ = await _remessa(cliente, tenant_pronto)
    sefaz.respostas = ["136"]
    resposta = await _pedir(cliente, tenant_pronto, ref, _prorrogar())
    assert resposta.json()["estado"] == "registrado", resposta.text


@pytest.mark.parametrize("tipo", ["111500", "111502"])
def test_o_det_evento_e_conferido_no_xsd_dele(tipo) -> None:
    """O envelope do pacote aceita qualquer `detEvento` (`xs:any`)."""
    xml = (
        f'<envEvento xmlns="{NS}"><detEvento versao="1.00"><nProt>1</nProt></detEvento></envEvento>'
    )
    with patch.object(evento_nfe, "validar_xml", wraps=evento_nfe.validar_xml) as conferir:
        conferir.side_effect = [None, DEFAULT]
        with pytest.raises(ErroValidacaoNFe):
            evento_nfe.validar_env_evento_proprio(xml.encode(), tipo=tipo)
    assert conferir.call_args.kwargs["arquivo"] == f"e{tipo}_v1.00.xsd"


# ------------------------------------------------------------------ cancelamento


@pytest.mark.parametrize("prazo", ["1", "2"])
async def test_cancelamento_aponta_o_pedido_e_tem_sequencia_propria(
    cliente, tenant_pronto, sefaz, prazo
) -> None:
    ref, chave = await _remessa(cliente, tenant_pronto)
    for _ in range(2):
        pedido_ = await _pedir(cliente, tenant_pronto, ref, _prorrogar(prazo))
    protocolo = pedido_.json()["prova_evento"]["nProt"]
    corpo = _cancelar(prazo, protocolo)
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 201, resposta.text
    # NT §7.7, P1314 (594): último + 1 do tipo, e não a sequência do pedido cancelado.
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    url, evento = sefaz.eventos[-1]
    assert (url, _tag(evento, "tpEvento")) == (_url("SP"), CANCELAMENTOS[prazo])
    detalhe = etree.fromstring(evento.encode()).find(f".//{{{NS}}}detEvento")
    assert _tags(detalhe) == [
        ("descEvento", "Cancelamento de Pedido de Prorrogação"),
        ("idPedidoCancelado", f"ID{PRAZOS[prazo]}{chave}02"),
        ("nProt", protocolo),
    ]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/{corpo['tipo']}/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procRemIndus_v1.00.xsd", versao="prorrogacao-1.00")


async def _registrado(cliente, tenant, ref: str, prazo: str = "1") -> str:
    """Um pedido de prorrogação registrado: o protocolo dele."""
    resposta = await _pedir(cliente, tenant, ref, _prorrogar(prazo))
    assert resposta.json()["estado"] == "registrado", resposta.text
    return resposta.json()["prova_evento"]["nProt"]


@pytest.mark.parametrize("prazo", ["1", "2"])
async def test_o_pedido_de_prorrogacao_so_tem_um_cancelamento(
    cliente, tenant_pronto, sefaz, prazo
) -> None:
    """NT §7: "O registro de um Cancelamento de Pedido de Prorrogação é único para cada Pedido de Prorrogação"."""
    ref, _ = await _remessa(cliente, tenant_pronto)
    protocolos = [await _registrado(cliente, tenant_pronto, ref, prazo) for _ in range(2)]
    corpo = _cancelar(prazo, protocolos[0])
    primeiro = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert primeiro.json()["estado"] == "registrado", primeiro.text
    enviados = len(sefaz.eventos)
    segundo = await _pedir(cliente, tenant_pronto, ref, _cancelar(prazo, protocolos[0]))
    assert (segundo.status_code, segundo.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    ), segundo.text
    assert segundo.json()["detalhes"][0]["regra"] == "§7"
    assert f"{CANCELAMENTOS[prazo]} de sequência 1" in segundo.json()["detail"]
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (repetido.status_code, repetido.json()["prova_evento"]) == (
        200,
        primeiro.json()["prova_evento"],
    )
    assert len(sefaz.eventos) == enviados
    outro = await _pedir(cliente, tenant_pronto, ref, _cancelar(prazo, protocolos[1]))
    assert (outro.json()["estado"], outro.json()["sequencia"]) == ("registrado", 2), outro.text


async def test_cancelamento_recusado_ou_nunca_registrado_nao_conta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    protocolo = await _registrado(cliente, tenant_pronto, ref)
    sefaz.respostas = ["222"]
    recusado = await _pedir(cliente, tenant_pronto, ref, _cancelar("1", protocolo))
    assert recusado.json()["estado"] == "rejeitado", recusado.text
    perdido = _cancelar("1", protocolo)
    sefaz.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, perdido)).status_code == 504
    await _envelhecer(sessao_db)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, perdido)
    assert consulta.json()["estado"] == "nao_registrado", consulta.text
    novo = await _pedir(cliente, tenant_pronto, ref, _cancelar("1", protocolo))
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 1), novo.text


async def test_cancelamento_sem_resposta_e_retomado_por_outro_pedido_com_o_mesmo_xml(
    cliente, tenant_pronto, sefaz
) -> None:
    """O primeiro pode estar registrado: outra sequência seria o segundo cancelamento do mesmo pedido."""
    ref, _ = await _remessa(cliente, tenant_pronto)
    protocolos = [await _registrado(cliente, tenant_pronto, ref) for _ in range(2)]
    um, outro = _cancelar("1", protocolos[0]), _cancelar("1", protocolos[0])
    sefaz.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, um)).status_code == 504
    # O cancelamento de outro pedido de prorrogação não é esse, e tem a sua sequência.
    alheio = await _pedir(cliente, tenant_pronto, ref, _cancelar("1", protocolos[1]))
    assert (alheio.json()["estado"], alheio.json()["sequencia"]) == ("registrado", 2), alheio.text
    retomado = await _pedir(cliente, tenant_pronto, ref, outro)
    assert (retomado.json()["estado"], retomado.json()["sequencia"]) == ("registrado", 1)
    assert sefaz.eventos[-1] == sefaz.eventos[-3]
    enviados = len(sefaz.eventos)
    fechado = await _pedir(cliente, tenant_pronto, ref, um)
    assert fechado.json()["prova_evento"] == retomado.json()["prova_evento"], fechado.text
    assert len(sefaz.eventos) == enviados


async def test_cancelamento_registrado_por_outro_sistema_tambem_conta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A prova que veio da consulta da nota vale como a daqui."""
    ref, _ = await _remessa(cliente, tenant_pronto)
    protocolos = [await _registrado(cliente, tenant_pronto, ref) for _ in range(2)]
    corpo = _cancelar("1", protocolos[0])
    sefaz.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    # Na sequência 1 o autorizador tem o cancelamento do outro pedido.
    de_fora = sefaz.eventos[-1][1].replace(
        f"01</idPedidoCancelado><nProt>{protocolos[0]}",
        f"02</idPedidoCancelado><nProt>{protocolos[1]}",
    )
    assert de_fora != sefaz.eventos[-1][1]
    sefaz.listados = (_proc(de_fora),)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert consulta.json()["estado"] == "nao_registrado", consulta.text
    barrado = await _pedir(cliente, tenant_pronto, ref, _cancelar("1", protocolos[1]))
    assert barrado.status_code == 409, barrado.text
    novo = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 2), novo.text


async def test_protocolo_do_pedido_a_cancelar(cliente, tenant_pronto, sefaz) -> None:
    ref, chave = await _remessa(cliente, tenant_pronto)
    protocolo = (await _pedir(cliente, tenant_pronto, ref, _prorrogar("1"))).json()["prova_evento"][
        "nProt"
    ]
    outro = "343260000000077"
    for corpo, regra in (
        # O protocolo é o do 1º prazo, e o cancelamento é do 2º.
        (_cancelar("2", protocolo), "P19 (640)"),
        (_cancelar("1", outro), "P19 (640)"),
        (_cancelar("1", outro, nSeqEvento=1), "P1920 (222)"),
        (_cancelar("1", protocolo, nSeqEvento=2), "P1920 (222)"),
    ):
        resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["detalhes"][0]["regra"] == regra, resposta.text
    assert len(sefaz.eventos) == 1
    # Pedido registrado por outro sistema: a sequência vem de quem pede, e quem confere é o autorizador.
    externo = await _pedir(cliente, tenant_pronto, ref, _cancelar("1", outro, nSeqEvento=12))
    assert externo.status_code == 201, externo.text
    assert _tag(sefaz.eventos[-1][1], "idPedidoCancelado") == f"ID111500{chave}12"


async def test_a_sequencia_do_pedido_cancelado_reconhece_o_cancelamento(
    cliente, tenant_pronto, sefaz
) -> None:
    """O pedido informou a sequência 12, e o cancelamento dele saiu na 1."""
    ref, _ = await _remessa(cliente, tenant_pronto)
    corpo = _cancelar("1", "343260000000077", nSeqEvento=12)
    sefaz.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 504
    sefaz.listados = (_proc(sefaz.eventos[-1][1]),)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert (consulta.json()["estado"], consulta.json()["sequencia"]) == ("registrado", 1)


# ------------------------------------------------------------------ desfecho


async def test_sem_resposta_reenvia_o_mesmo_xml_e_a_uf_prova_o_registro_e_a_ausencia(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    corpo = _prorrogar()
    sefaz.respostas = [TimeoutError("sem resposta"), "594"]
    queda = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (queda.status_code, queda.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert queda.json()["pode_ter_sido_processada"] is True
    # O primeiro envio pode ter ocupado a sequência: a 594 da repetição não decide.
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.status_code == 504 and repetido.json()["cstat"] == "594", repetido.text
    assert sefaz.eventos[0] == sefaz.eventos[1]
    sefaz.listados = (_proc(sefaz.eventos[0][1]),)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert consulta.json()["estado"] == "registrado", consulta.text
    assert set(sefaz.consultas) == {_url("SP", "consulta")}

    ausente = _prorrogar()
    sefaz.respostas, sefaz.listados = [TimeoutError("sem resposta")], ()
    await _pedir(cliente, tenant_pronto, ref, ausente)
    await _envelhecer(sessao_db)
    consulta = await _reconsultar(cliente, tenant_pronto, ref, ausente)
    assert consulta.json()["estado"] == "nao_registrado", consulta.text
    novo = await _pedir(cliente, tenant_pronto, ref, ausente)
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 2), novo.text


async def test_recusa_do_autorizador_nao_gasta_a_sequencia(cliente, tenant_pronto, sefaz) -> None:
    ref, _ = await _remessa(cliente, tenant_pronto)
    sefaz.respostas = ["638"]
    recusado = await _pedir(cliente, tenant_pronto, ref, _prorrogar())
    assert recusado.json()["estado"] == "rejeitado"
    assert recusado.json()["rejeicao"]["cStat"] == "638"
    novo = await _pedir(cliente, tenant_pronto, ref, _prorrogar())
    assert (novo.json()["estado"], novo.json()["sequencia"]) == ("registrado", 1), novo.text


async def test_a_nota_tem_99_eventos_de_prorrogacao_em_conjunto(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """NT §5: "até 99 eventos de prorrogação de 1º prazo, 2º. prazo, e cancelamento, em conjunto"."""
    ref, chave = await _remessa(cliente, tenant_pronto)
    protocolo = await _registrado(cliente, tenant_pronto, ref)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    for tipo, quantos, primeira in (("111500", 40, 2), ("111501", 50, 1), ("111503", 7, 1)):
        for sequencia in range(primeira, primeira + quantos):
            sessao_db.add(
                NfeEvento(
                    tenant_id=documento.tenant_id,
                    fiscal_document_id=documento.id,
                    tipo_evento=tipo,
                    sequencia=sequencia,
                    cstat="135",
                    protocolo_evento=f"{tipo}{sequencia:09d}",
                )
            )
    # Evento de outra natureza não entra na conta.
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110110",
            sequencia=1,
        )
    )
    await sessao_db.commit()
    # O 99º fica sem resposta, e a repetição dele não é o 100º.
    ultimo = _cancelar("1", protocolo)
    sefaz.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, ultimo)).status_code == 504
    enviados = len(sefaz.eventos)
    for corpo in (_prorrogar("1"), _prorrogar("2"), _cancelar("2", "111501000000003")):
        resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
        assert resposta.json()["detalhes"][0]["regra"] == "§5", resposta.text
        assert "99" in resposta.json()["detail"]
    assert len(sefaz.eventos) == enviados
    repetido = await _pedir(cliente, tenant_pronto, ref, ultimo)
    assert repetido.json()["estado"] == "registrado", repetido.text
    outra, _ = await _remessa(cliente, tenant_pronto)
    await _registrado(cliente, tenant_pronto, outra)


@pytest.mark.parametrize(("uf", "estado"), [("SP", 201), ("GO", 422)])
async def test_na_simulacao_segue_as_mesmas_regras(
    cliente, tenant_pronto, sefaz, uf, estado
) -> None:
    corpo = pedido(**(_na_uf("SP") if uf == "SP" else {}))
    await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    resposta = await _pedir(cliente, tenant_pronto, corpo["referencia"], _prorrogar())
    assert resposta.status_code == estado, resposta.text
    if estado == 201:
        protocolo = resposta.json()["prova_evento"]["nProt"]
        assert re.fullmatch(r"9\d{14}", protocolo)
        cancelado = await _pedir(
            cliente, tenant_pronto, corpo["referencia"], _cancelar("1", protocolo)
        )
        assert cancelado.json()["estado"] == "registrado", cancelado.text
    assert sefaz.eventos == [] and sefaz.consultas == []


# ------------------------------------------------------------------ resposta do Fisco


def test_a_resposta_do_fisco_chega_pela_distribuicao_e_e_lida() -> None:
    """ERP1.xml do pacote, dentro do `procEventoNFe` que o Ambiente Nacional distribui. O exemplo repete o item 1, e o XSD do
    411500 o recusa por isso; a distribuição é conferida no `procEventoNFe` geral."""
    exemplo = zipfile.ZipFile(PACOTE).read("Schemas/ERP1.xml")
    detalhe = etree.fromstring(exemplo)
    chave = detalhe.findtext(f"{{{NS}}}idPedido")[8:52]
    raiz = etree.fromstring(proc_evento(chave, tipo="411500"))
    anterior = raiz.find(f".//{{{NS}}}detEvento")
    anterior.getparent().replace(anterior, detalhe)
    lido = leitura_nfe.ler(etree.tostring(raiz, encoding="utf-8"))
    assert (lido.chave, lido.tipo_evento, lido.registrado) == (chave, "411500", True)
    assert lido.descricao == "Fisco - Prorrogacao ICMS remessa para industrializacao"


#: Evento pedido → o que o Fisco responde.
RESPOSTAS = {"111500": "411500", "111501": "411501", "111502": "411502", "111503": "411503"}


def _resposta_do_fisco(
    pedido_: str, conteudo: str, *, sequencia: int = 1, tipo: str | None = None, cstat: str = "135"
) -> bytes:
    """`procEventoNFe` com a resposta ao evento de `Id` `pedido_`, com o `detEvento` conferido no XSD dela."""
    tipo = tipo or RESPOSTAS[pedido_[2:8]]
    detalhe = (
        f'<detEvento xmlns="{NS}" versao="1.00">'
        "<descEvento>Fisco - Prorrogação ICMS remessa para industrialização</descEvento>"
        f"<idPedido>{pedido_}</idPedido>{conteudo}</detEvento>"
    )
    validar_xml(detalhe.encode(), arquivo=f"e{tipo}_v1.00.xsd", versao="prorrogacao-1.00")
    xml = re.sub(
        "<detEvento.*</detEvento>",
        lambda _: detalhe,
        proc_evento(pedido_[8:52], tipo=tipo, cstat=cstat).decode(),
    )
    xml = xml.replace("<nSeqEvento>1<", f"<nSeqEvento>{sequencia}<")
    return xml.encode()


def _itens_respondidos(*itens: tuple[int, int, int, str]) -> str:
    return (
        "<respPedido><statPrazo>1</statPrazo>"
        + "".join(
            f'<itemPedido numItem="{n}"><statPedido>{s}</statPedido><justStatus>{j}</justStatus>{outra}</itemPedido>'
            for n, s, j, outra in itens
        )
        + "</respPedido>"
    )


async def _eventos(cliente, tenant, ref: str) -> dict[str, dict]:
    lista = await cliente.get(f"/v2/nfe/documentos/{ref}/eventos", headers=tenant["cabecalho"])
    assert lista.status_code == 200, lista.text
    return {f"{e['tipo']}/{e['sequencia']}": e for e in lista.json()}


async def test_a_resposta_do_fisco_aparece_no_evento_respondido(
    cliente, app_teste, tenant_pronto, endpoints_an, sefaz, rede_sem_trava
) -> None:
    ref, chave = await _remessa(cliente, tenant_pronto)
    protocolos = [await _registrado(cliente, tenant_pronto, ref) for _ in range(2)]
    corpo = _cancelar("1", protocolos[1])
    cancelado = await _pedir(cliente, tenant_pronto, ref, corpo)
    # Registrado, e o Fisco ainda não respondeu.
    assert cancelado.json()["respostas_fisco"] == []
    deferido = _itens_respondidos(
        (1, 1, 1, ""), (2, 2, 10, "<justStaOutra>Sem saldo</justStaOutra>")
    )
    revertido = _itens_respondidos((1, 2, 9, ""))
    do_cancelamento = (
        "<respCancPedido><statCancPedido>2</statCancPedido><justStatus>5</justStatus>"
        "<justStaOutra>Fora do regime</justStaOutra></respCancPedido>"
    )
    autorizador = _AmbienteNacional(
        {
            # A reversão chega antes: a ordem é a do Fisco, e não a de chegada.
            1: _resposta_do_fisco(f"ID111500{chave}01", revertido, sequencia=2),
            2: _resposta_do_fisco(f"ID111500{chave}01", deferido),
            3: _resposta_do_fisco(f"ID111502{chave}01", do_cancelamento),
        },
        por_lote=3,
    )
    _ligar(app_teste, autorizador, {"agora": AGORA})
    lote = await cliente.post(
        "/v2/recebidos/sincronizar", json={}, headers=tenant_pronto["cabecalho"]
    )
    assert lote.status_code == 200, lote.text
    # A distribuição espera a rede com a vez do interessado travada, de propósito (`app.recebidos.distribuicao`).
    assert all(aviso.startswith("SOAP nfe.distribuicao_dfe ") for aviso in rede_sem_trava.avisos)
    rede_sem_trava.avisos.clear()

    eventos = await _eventos(cliente, tenant_pronto, ref)
    primeira, segunda = eventos["prorrogacao_1_prazo/1"]["respostas_fisco"]
    comum = {
        "tpEvento": "411500",
        "dhEvento": "2026-12-02T11:00:00-03:00",
        "nProt": "152260000000003",
        "statPrazo": "1",
        "statCancPedido": None,
        "justStatus": None,
        "justStaOutra": None,
    }
    um = {"numItem": "1", "statPedido": "1", "justStatus": "1", "justStaOutra": None}
    dois = {"numItem": "2", "statPedido": "2", "justStatus": "10", "justStaOutra": "Sem saldo"}
    assert primeira == {**comum, "nSeqEvento": "1", "itemPedido": [um, dois]}
    assert segunda == {
        **comum,
        "nSeqEvento": "2",
        "itemPedido": [{**um, "statPedido": "2", "justStatus": "9"}],
    }
    assert eventos["prorrogacao_1_prazo/2"]["respostas_fisco"] == []
    assert eventos["cancelamento_prorrogacao_1/1"]["respostas_fisco"] == [
        {
            **comum,
            "tpEvento": "411502",
            "nSeqEvento": "1",
            "statPrazo": None,
            "itemPedido": [],
            "statCancPedido": "2",
            "justStatus": "5",
            "justStaOutra": "Fora do regime",
        }
    ]
    # A distribuição é lida uma vez por listagem, e não por evento; sem prorrogação na nota, nenhuma.
    outra, _ = await _remessa(cliente, tenant_pronto)
    lidas: list[str] = []

    def contar(conn, cursor, statement, parameters, context, executemany) -> None:
        if "from dfe_distribuicao_documentos" in statement.lower():
            lidas.append(statement)

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", contar)
    try:
        assert len(await _eventos(cliente, tenant_pronto, ref)) == 3
        assert len(lidas) == 1
        await _eventos(cliente, tenant_pronto, outra)
        assert len(lidas) == 1
    finally:
        event.remove(motor, "after_cursor_execute", contar)
    # O pedido repetido também a traz.
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert len(repetido.json()["respostas_fisco"]) == 1, repetido.text


async def test_so_aparece_a_resposta_deste_evento_deste_tenant_e_deste_ambiente(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref, chave = await _remessa(cliente, tenant_pronto)
    await _registrado(cliente, tenant_pronto, ref)
    carta = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": "Texto de teste com tamanho suficiente"},
    }
    assert (await _pedir(cliente, tenant_pronto, ref, carta)).json()["respostas_fisco"] is None
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    outro = await tenant_com_escopo(cliente)
    respondido = _itens_respondidos((1, 1, 1, ""))
    deste = f"ID111500{chave}01"
    certa = _resposta_do_fisco(deste, respondido)

    def distribuido(nsu: int, xml: bytes, **campos) -> DistribuicaoDfeDocumento:
        return DistribuicaoDfeDocumento(
            **{
                "tenant_id": documento.tenant_id,
                "documento": "nfe",
                "cnpj": EMITENTE["cnpj"],
                "ambiente": "2",
                "nsu": f"{nsu:015d}",
                "schema": "procEventoNFe_v1.00.xsd",
                "chave": chave,
                "xml": xml.decode(),
                **campos,
            }
        )

    async def respostas() -> list[dict]:
        await sessao_db.commit()
        eventos = await _eventos(cliente, tenant_pronto, ref)
        return eventos["prorrogacao_1_prazo/1"]["respostas_fisco"]

    sessao_db.add_all(
        [
            distribuido(1, certa, tenant_id=outro["tenant"]["id"]),
            distribuido(2, certa, ambiente="1"),
            distribuido(3, certa, documento="cte"),
            distribuido(4, certa, chave=chave[::-1]),
            distribuido(5, _resposta_do_fisco(deste, respondido, tipo="411501")),
            distribuido(6, _resposta_do_fisco(deste, respondido, cstat="573")),
            distribuido(7, _resposta_do_fisco(f"ID111500{chave}02", respondido)),
            # O pedido do próprio emitente volta na distribuição com o `Id` dele, e não é resposta.
            distribuido(8, certa.replace(f"<idPedido>{deste}<".encode(), b"<idPedido><")),
            distribuido(9, proc_evento(chave, tipo="111500")),
        ]
    )
    assert await respostas() == []
    # A mesma resposta veio a dois interessados deste tenant.
    sessao_db.add_all(
        [distribuido(10, certa), distribuido(10, certa, cnpj=DESTINATARIO["documento"])]
    )
    assert [r["nSeqEvento"] for r in await respostas()] == ["1"]
