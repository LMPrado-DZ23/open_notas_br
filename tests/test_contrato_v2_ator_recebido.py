"""Ator interessado (110150) sobre NF-e **recebida**, por `/v2/recebidos/{chave}/eventos`: NT 2020.007 v1.10, `tpAutor` 2 e 3.

O autor sai da nota e do CNPJ que a recebeu, nunca do pedido. Rota HTTP e PostgreSQL de verdade; o Ambiente Nacional é o dublê
de `tests/test_contrato_v2_econf.py`, com a memória do que registrou.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api.v2 import recebidos as rota
from app.api.v2 import recebidos_eventos
from app.certificates.cofre import ErroCertificado
from app.contrato_v2.modelos import EVENTOS_DO_RECEBIDO, ModeloV2
from app.core.circuit import CircuitoAberto
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.documento_recebido import EventoRecebido, PedidoEventoRecebido
from app.nfe import ator_interessado, ator_recebido
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.contrato_v2_comum import NS, evento_enviado, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_EMITENTE,
    CNPJ_INTERESSADO,
    CPF_EMITENTE,
    URL_EVENTO_HOMOLOGACAO,
    nota_completa,
)
from tests.test_contrato_v2_econf import (
    _circuitos_limpos,
    _proc,
    _rede_sem_trava_estrita,
    _tag,
    _tags,
    enderecos,
    sefaz,
)
from tests.test_onb_desacordo_pela_rota import envelhecer
from tests.test_produtor_rural_rotas import CPF, _cadastrar, _subir_certificado, pfx_e_cpf
from tests.test_recebidos_rotas import _linha, _tenant_id, endpoints_an

__all__ = [
    "_circuitos_limpos",
    "_rede_sem_trava_estrita",
    "enderecos",
    "endpoints_an",
    "sefaz",
]

TRANSPORTADORA = "60701190000104"
MOTORISTA = "52998224725"
OUTRO_DESTINATARIO = "33000167000101"
AUTORIZADA_EM = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)


@pytest.fixture
def nacional(app_teste, sefaz, enderecos, endpoints_an):
    """O dublê com memória: a mesma chave e sequência duas vezes é 573."""
    sefaz.registrados = Counter()
    sefaz.latencia = 0.0
    sefaz.no_envio = None

    class Transporte:
        async def enviar(self, *, url, corpo, timeout_s):
            if b"<envEvento" in corpo:
                if sefaz.no_envio is not None:
                    no_envio, sefaz.no_envio = sefaz.no_envio, None
                    await no_envio()
                enviado = evento_enviado(corpo)
                alvo = (_tag(enviado, "chNFe"), _tag(enviado, "nSeqEvento"))
                if not sefaz.respostas and alvo in sefaz.registrados:
                    sefaz.respostas = ["573"]
                if not sefaz.respostas or sefaz.respostas[0] == "135":
                    sefaz.registrados[alvo] += 1
            resposta = await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
            await asyncio.sleep(sefaz.latencia)
            return resposta

    app_teste.dependency_overrides[rota.obter_transporte] = Transporte
    yield sefaz
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)


async def _receber(
    sessao_db,
    tenant,
    *,
    numero: int = 7,
    papel: str = "destinatario",
    frete: str = "1",
    transporta: str = "",
    **campos,
) -> str:
    chave, proc = nota_completa(numero)
    xml = proc.decode().replace(
        "<modFrete>9</modFrete>", f"<modFrete>{frete}</modFrete>{transporta}"
    )
    if papel != "destinatario":
        xml = xml.replace(f"<dest><CNPJ>{CNPJ_INTERESSADO}<", f"<dest><CNPJ>{OUTRO_DESTINATARIO}<")
        assert CNPJ_INTERESSADO not in xml or transporta
    padrao = {"tipo": "completo", "xml_completo": xml, "autorizado_em": AUTORIZADA_EM}
    sessao_db.add(
        _linha(
            await _tenant_id(sessao_db, tenant),
            chave,
            **{**padrao, "nsu": f"{numero:015d}", **campos},
        )
    )
    await sessao_db.commit()
    return chave


def _transporta(uf: str = "<UF>MG</UF>") -> str:
    return f"<transporta><CNPJ>{CNPJ_INTERESSADO}</CNPJ><xNome>TRANSPORTES</xNome>{uf}</transporta>"


def _ator(permite: str | None = "0", *, uf: str | None = None, **autorizado) -> dict:
    dados: dict = {"autXML": autorizado or {"CNPJ": TRANSPORTADORA}}
    if permite is not None:
        dados["tpAutorizacao"] = permite
    if uf is not None:
        dados["ufAutor"] = uf
    return {"tipo": "ator_interessado", "idempotencia": referencia(), "dados": dados}


async def _pedir(cliente, tenant, chave: str, corpo: dict):
    return await cliente.post(
        f"/v2/recebidos/{chave}/eventos", json=corpo, headers=tenant["cabecalho"]
    )


async def _reconsultar(cliente, tenant, chave: str, corpo: dict):
    return await cliente.post(
        f"/v2/recebidos/{chave}/eventos/{corpo['idempotencia']}/reconsultar",
        headers=tenant["cabecalho"],
    )


async def _gravados(sessao_db) -> list[tuple]:
    linhas = (
        await sessao_db.execute(
            select(
                EventoRecebido.sequencia, EventoRecebido.cstat, EventoRecebido.protocolo_evento
            ).order_by(EventoRecebido.sequencia)
        )
    ).all()
    await sessao_db.rollback()
    return [tuple(linha) for linha in linhas]


# ------------------------------------------------------------------ o que sai


async def test_o_destinatario_autoriza_a_transportadora_que_contratou(
    cliente, tenant_pronto, nacional, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator("1", CPF=MOTORISTA)
    feito = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert feito.status_code == 201, feito.text
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 1)
    assert feito.json()["prova_evento"]["tpEvento"] == "110150"
    ((url, evento),) = nacional.eventos
    assert url == URL_EVENTO_HOMOLOGACAO
    assert (_tag(evento, "cOrgao"), _tag(evento, "tpAmb")) == ("91", "2")
    raiz = etree.fromstring(evento.encode())
    inf = raiz.find(f"{{{NS}}}infEvento")
    assert inf.attrib["Id"] == f"ID110150{chave}01"
    assert inf.findtext(f"{{{NS}}}CNPJ") == CNPJ_INTERESSADO
    detalhe = inf.find(f"{{{NS}}}detEvento")
    autorizado = detalhe.find(f"{{{NS}}}autXML")
    assert _tags(autorizado) == [("CPF", MOTORISTA)]
    detalhe.remove(autorizado)
    assert _tags(detalhe) == [
        ("descEvento", "Ator interessado na NF-e"),
        ("cOrgaoAutor", "52"),
        ("tpAutor", "2"),
        ("verAplic", "open_notas_br"),
        ("tpAutorizacao", "1"),
        ("xCondUso", ator_interessado.CONDICAO_DE_USO),
    ]
    xml = await cliente.get(
        f"/v2/recebidos/{chave}/eventos/ator_interessado/1/xml", headers=tenant_pronto["cabecalho"]
    )
    validar_xml(xml.content, arquivo="procEventoAtorInteressado_v1.00.xsd", versao="ator-1.00")
    lista = await cliente.get(f"/v2/recebidos/{chave}/eventos", headers=tenant_pronto["cabecalho"])
    assert [(e["tipo"], e["tipo_evento"], e["estado"]) for e in lista.json()] == [
        ("ator_interessado", "110150", "registrado")
    ]
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "nfe.evento_recebido")
    )
    assert trilha.ator and trilha.recurso_id == chave
    for guardado in (str(trilha.detalhe), feito.text, lista.text, caplog.text):
        assert MOTORISTA not in guardado

    repetido = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (repetido.status_code, repetido.json()) == (200, {**feito.json(), "ja_existia": True})
    assert len(nacional.eventos) == 1


async def test_o_produtor_rural_que_recebeu_com_cpf_assina_com_o_dele(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, cab, pfx_e_cpf())
    assert (await _cadastrar(cliente, cab)).status_code == 200
    chave = await _receber(sessao_db, tenant_pronto, tipo_interessado="CPF", cnpj=CPF)
    linha = await sessao_db.scalar(select(rota.DocumentoRecebido))
    linha.xml_completo = linha.xml_completo.replace(
        f"<dest><CNPJ>{CNPJ_INTERESSADO}</CNPJ>", f"<dest><CPF>{CPF}</CPF>"
    )
    await sessao_db.commit()
    feito = await _pedir(cliente, tenant_pronto, chave, _ator())
    assert feito.json()["estado"] == "registrado", feito.text
    evento = nacional.eventos[0][1]
    assert (_tag(evento, "tpAutor"), _tag(evento, "CPF")) == ("2", CPF)
    assert CPF not in feito.text


@pytest.mark.parametrize(
    ("transporta", "uf", "orgao"),
    [(_transporta(), None, "31"), (_transporta(""), "SP", "35"), ("", "MG", "31")],
)
async def test_o_transportador_autoriza_o_subcontratado(
    cliente, tenant_pronto, nacional, sessao_db, transporta, uf, orgao
) -> None:
    """Sem `tpAutorizacao`, que é do emitente e do destinatário (828), e com a UF dele, não a da nota."""
    chave = await _receber(sessao_db, tenant_pronto, papel="transportador", transporta=transporta)
    feito = await _pedir(cliente, tenant_pronto, chave, _ator(None, uf=uf))
    assert feito.json()["estado"] == "registrado", feito.text
    evento = nacional.eventos[0][1]
    assert (_tag(evento, "tpAutor"), _tag(evento, "cOrgaoAutor")) == ("3", orgao)
    assert _tag(evento, "CNPJ") == CNPJ_INTERESSADO
    assert "tpAutorizacao" not in evento and "xCondUso" not in evento


async def test_sequencias_seguem_e_a_recusada_volta_a_ser_usada(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    nacional.respostas = ["371"]
    recusado = await _pedir(cliente, tenant_pronto, chave, _ator())
    assert (recusado.status_code, recusado.json()["estado"]) == (201, "rejeitado")
    # O 371 do CT-e é outro erro: a orientação dele não aparece aqui.
    assert set(recusado.json()["rejeicao"]) == {"cStat", "xMotivo"}
    assert recusado.json()["rejeicao"]["cStat"] == "371"
    for esperada, corpo in ((1, _ator()), (2, _ator(CPF=MOTORISTA))):
        feito = await _pedir(cliente, tenant_pronto, chave, corpo)
        assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", esperada)
    outra = await _pedir(cliente, tenant_pronto, chave, _ator())
    assert (outra.status_code, outra.json()["sequencia"]) == (201, 1), "já registrada: nada sai"
    assert len(nacional.eventos) == 3


# ------------------------------------------------------------------ o que é recusado antes do envio


@pytest.mark.parametrize(
    ("nota", "corpo", "regra"),
    [
        ({"frete": "0"}, _ator(), "2P21-14 (449)"),
        ({"frete": "9"}, _ator(), "2P21-14 (449)"),
        ({"situacao": "cancelada"}, _ator(), "2P12-22 (580)"),
        ({}, _ator(None), "P26-10 (827)"),
        ({}, _ator(uf="SP"), "P20"),
        ({}, _ator(CNPJ=CNPJ_EMITENTE), "2P24-10 (421)"),
        ({}, _ator(CNPJ=CNPJ_INTERESSADO), "P24-14 (422)"),
        ({}, _ator(CNPJ="60701190000105"), "P24-10 (323)"),
        ({"papel": "transportador", "transporta": _transporta()}, _ator("0"), "P26-20 (828)"),
        ({"papel": "transportador"}, _ator(None), "P20"),
        (
            {"autorizado_em": datetime.now(UTC) + timedelta(hours=1)},
            _ator(),
            "2P13-14 (579)",
        ),
    ],
)
async def test_regras_antes_do_envio(
    cliente, tenant_pronto, nacional, sessao_db, nota, corpo, regra
) -> None:
    chave = await _receber(sessao_db, tenant_pronto, **nota)
    resposta = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert resposta.json()["detalhes"][0]["regra"] == regra, resposta.text
    assert resposta.status_code == (409 if "580" in regra else 422)
    assert nacional.eventos == []
    assert (await sessao_db.scalars(select(PedidoEventoRecebido))).all() == []


async def test_quem_um_evento_ja_autorizou_nao_e_autorizado_de_novo_com_outra_permissao(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    assert (await _pedir(cliente, tenant_pronto, chave, _ator("0"))).status_code == 201
    resposta = await _pedir(cliente, tenant_pronto, chave, _ator("1"))
    assert resposta.json()["detalhes"][0]["regra"] == "3P15-10 (423)", resposta.text
    assert len(nacional.eventos) == 1


async def test_o_frete_proprio_do_destinatario_tambem_e_dele(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto, frete="4")
    assert (await _pedir(cliente, tenant_pronto, chave, _ator())).status_code == 201


@pytest.mark.parametrize("tipo", ["ciencia", "inexistente"])
async def test_outros_eventos_da_nfe_nao_saem_por_aqui(
    cliente, tenant_pronto, nacional, sessao_db, tipo
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    resposta = await _pedir(cliente, tenant_pronto, chave, {**_ator(), "tipo": tipo})
    assert resposta.json()["codigo"] == (
        "PEDIDO_INVALIDO" if tipo == "ciencia" else "EVENTO_INEXISTENTE_NO_MODELO"
    )


@pytest.mark.parametrize(
    "dados",
    [
        {"autXML": {"CNPJ": TRANSPORTADORA, "CPF": MOTORISTA}, "tpAutorizacao": "0"},
        {"autXML": {"CNPJ": TRANSPORTADORA}, "tpAutorizacao": "2"},
        {"autXML": {"CNPJ": TRANSPORTADORA}, "ufAutor": "XX"},
        {"autXML": {"CNPJ": TRANSPORTADORA}, "tpAutor": "1"},
        {},
    ],
)
async def test_dados_fora_da_forma(cliente, tenant_pronto, nacional, sessao_db, dados) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    resposta = await _pedir(cliente, tenant_pronto, chave, {**_ator(), "dados": dados})
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    assert TRANSPORTADORA not in resposta.text


async def test_so_o_resumo_nao_diz_quem_e_o_autor(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto, tipo="resumo", xml_completo=None)
    resposta = await _pedir(cliente, tenant_pronto, chave, _ator())
    assert (resposta.status_code, resposta.json()["codigo"]) == (409, "RECEBIDO_SEM_XML_COMPLETO")


async def test_o_limite_de_vinte_eventos(cliente, tenant_pronto, nacional, sessao_db) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    assert (await _pedir(cliente, tenant_pronto, chave, _ator())).json()["sequencia"] == 1
    await sessao_db.execute(update(EventoRecebido).values(sequencia=19))
    await sessao_db.commit()
    vigesima = await _pedir(cliente, tenant_pronto, chave, _ator(CPF=MOTORISTA))
    assert (vigesima.json()["estado"], vigesima.json()["sequencia"]) == ("registrado", 20)
    resposta = await _pedir(cliente, tenant_pronto, chave, _ator(CPF=CPF_EMITENTE))
    assert resposta.json()["detalhes"][0]["regra"] == "P15-10 (594)", resposta.text


# ------------------------------------------------------------------ quem pode agir


@pytest.mark.parametrize(
    ("troca", "regra"),
    [
        ((f"<emit><CNPJ>{CNPJ_EMITENTE}<", "<emit><CNPJ>11222333000262<"), "P13-10 (574)"),
        ((f"<dest><CNPJ>{CNPJ_INTERESSADO}<", "<dest><CNPJ>11222333000262<"), "2P21-10 (575)"),
    ],
)
async def test_outro_estabelecimento_da_mesma_empresa_nao_assina_como_transportador(
    cliente, tenant_pronto, nacional, sessao_db, troca, regra
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    linha = await sessao_db.scalar(select(rota.DocumentoRecebido))
    assert troca[0] in linha.xml_completo
    linha.xml_completo = linha.xml_completo.replace(*troca)
    if "emit" in troca[0]:
        linha.xml_completo = linha.xml_completo.replace(
            f"<dest><CNPJ>{CNPJ_INTERESSADO}<", f"<dest><CNPJ>{OUTRO_DESTINATARIO}<"
        )
    await sessao_db.commit()
    resposta = await _pedir(cliente, tenant_pronto, chave, _ator(None, uf="GO"))
    assert resposta.json()["detalhes"][0]["regra"] == regra, resposta.text
    assert nacional.eventos == []


async def test_a_nota_de_outra_empresa_nao_existe_para_esta(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    assert (await _pedir(cliente, tenant_pronto, chave, corpo)).status_code == 201
    outra = await tenant_com_escopo(cliente)
    for resposta in (
        await _pedir(cliente, outra, chave, corpo),
        await _reconsultar(cliente, outra, chave, corpo),
        await cliente.get(f"/v2/recebidos/{chave}/eventos", headers=outra["cabecalho"]),
        await cliente.get(
            f"/v2/recebidos/{chave}/eventos/ator_interessado/1/xml", headers=outra["cabecalho"]
        ),
    ):
        assert resposta.status_code == 404, resposta.text
    assert len(nacional.eventos) == 1


async def test_a_nota_recebida_por_cnpj_de_outra_raiz_nao_sai_com_este_certificado(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto, cnpj=OUTRO_DESTINATARIO)
    resposta = await _pedir(cliente, tenant_pronto, chave, _ator(None, uf="GO"))
    assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE", resposta.text
    assert nacional.eventos == []


# ------------------------------------------------------------------ sem resposta, 573 e queda


@pytest.mark.parametrize("falha", [TimeoutError("sem resposta"), "fault"])
async def test_sem_resposta_a_repeticao_manda_o_mesmo_xml_na_mesma_sequencia(
    cliente, tenant_pronto, nacional, sessao_db, falha
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [falha]
    caiu = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (caiu.status_code, caiu.json()["codigo"]) == (504, "AUTORIZADOR_TIMEOUT")
    assert caiu.json()["pode_ter_sido_processada"] is True
    assert "repita" in caiu.json()["detail"]
    # Assinado de novo, o evento levaria outra hora.
    await asyncio.sleep(1.1)
    feito = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (feito.status_code, feito.json()["estado"]) == (201, "registrado"), feito.text
    primeiro, segundo = (evento for _, evento in nacional.eventos)
    assert primeiro == segundo


async def test_recusa_da_repeticao_nao_decide_a_tentativa_sem_resposta(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [TimeoutError("sem resposta"), "594"]
    assert (await _pedir(cliente, tenant_pronto, chave, corpo)).status_code == 504
    recusada = (await _pedir(cliente, tenant_pronto, chave, corpo)).json()
    assert (recusada["estado"], recusada["rejeicao"]["cStat"]) == ("situacao_incerta", "594")
    assert await _gravados(sessao_db) == [(1, None, None)]


async def test_573_depois_da_duvida_espera_a_prova_da_consulta(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [TimeoutError("sem resposta"), "573"]
    assert (await _pedir(cliente, tenant_pronto, chave, corpo)).status_code == 504
    for _ in range(2):
        incerta = await _pedir(cliente, tenant_pronto, chave, corpo)
        assert incerta.json()["estado"] == "situacao_incerta", incerta.text
    assert incerta.status_code == 200 and incerta.json()["ja_existia"] is True
    assert len(nacional.eventos) == 2, "depois do 573 nada mais sai"
    lista = await cliente.get(f"/v2/recebidos/{chave}/eventos", headers=tenant_pronto["cabecalho"])
    assert [e["estado"] for e in lista.json()] == ["situacao_incerta"]

    enviado = nacional.eventos[0][1]
    for listados in (
        (),
        (_proc(enviado).replace(TRANSPORTADORA, OUTRO_DESTINATARIO),),
        (re.sub(r"<nProt>[0-9]+</nProt>", "", _proc(enviado)),),
        (_proc(enviado.replace("<nSeqEvento>1<", "<nSeqEvento>2<"), sequencia=2),),
    ):
        nacional.listados = listados
        ainda = await _reconsultar(cliente, tenant_pronto, chave, corpo)
        assert ainda.json()["estado"] == "situacao_incerta", ainda.text
    nacional.listados = (_proc(enviado),)
    feito = await _reconsultar(cliente, tenant_pronto, chave, corpo)
    assert feito.json()["estado"] == "registrado", feito.text
    assert feito.json()["prova_evento"]["nProt"] == "343260000000099"
    xml = await cliente.get(
        f"/v2/recebidos/{chave}/eventos/ator_interessado/1/xml", headers=tenant_pronto["cabecalho"]
    )
    validar_xml(xml.content, arquivo="procEventoAtorInteressado_v1.00.xsd", versao="ator-1.00")


async def test_a_consulta_que_nao_lista_o_evento_antigo_nao_prova_a_ausencia(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    """Quem registra é o Ambiente Nacional, e quem responde a consulta é a UF."""
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, chave, corpo)
    await envelhecer(sessao_db)
    ainda = await _reconsultar(cliente, tenant_pronto, chave, corpo)
    assert ainda.json()["estado"] == "situacao_incerta", ainda.text
    assert await _gravados(sessao_db) == [(1, None, None)]


async def test_a_nota_autorizada_na_svc_e_consultada_la(
    cliente, tenant_pronto, nacional, sessao_db, monkeypatch
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, chave, corpo)

    async def na_svc(*args, **kwargs):
        return SimpleNamespace(url="https://homologacao.svc.invalida/consulta")

    monkeypatch.setattr(recebidos_eventos.svc, "destino_da_chave", na_svc)
    await _reconsultar(cliente, tenant_pronto, chave, corpo)
    assert nacional.consultas == ["https://homologacao.svc.invalida/consulta"]


async def test_573_no_primeiro_envio_e_a_sequencia_de_outro_sistema(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    """A duplicidade é por chave, tipo, sequência e UF do autor: o emitente da mesma UF pode ter usado a primeira."""
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.registrados[(chave, "1")] = 1
    ocupada = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (ocupada.status_code, ocupada.json()["codigo"]) == (409, "EVENTO_SEQUENCIA_EM_USO")
    feito = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2), feito.text


def _sem_o_evento(retorno: bytes) -> bytes:
    return retorno[: retorno.index(b"<retEvento")] + retorno[retorno.index(b"</retEnvEvento>") :]


@pytest.mark.parametrize(
    ("cstat", "estraga"),
    [
        *(
            (cstat, estraga)
            for cstat in ("135", "594")
            for estraga in (
                lambda r: r.replace(b"<nSeqEvento>1<", b"<nSeqEvento>2<"),
                lambda r: r.replace(b"<tpEvento>110150<", b"<tpEvento>110111<"),
                lambda r: r.replace(b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<"),
                _sem_o_evento,
            )
        ),
        # A data do registro só é prova no registro.
        ("135", lambda r: re.sub(rb"<dhRegEvento>[^<]+</dhRegEvento>", b"", r)),
        ("155", lambda r: r),
        ("594", lambda r: re.sub(rb"<chNFe>\d{44}<", b"<chNFe>" + b"5" * 44 + b"<", r)),
    ],
)
async def test_retorno_que_nao_e_deste_evento_nao_decide(
    cliente, tenant_pronto, nacional, sessao_db, app_teste, estraga, cstat
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [cstat]
    inteiro = app_teste.dependency_overrides[rota.obter_transporte]()

    class Estragado:
        async def enviar(self, **pedido):
            return estraga(await inteiro.enviar(**pedido))

    with pytest.MonkeyPatch.context() as troca:
        troca.setitem(app_teste.dependency_overrides, rota.obter_transporte, Estragado)
        resposta = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_TIMEOUT")
    assert await _gravados(sessao_db) == [(1, None, None)]


async def test_lote_recusado_nao_registrou_nada(
    cliente, tenant_pronto, nacional, sessao_db, app_teste
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    inteiro = app_teste.dependency_overrides[rota.obter_transporte]()

    class Parado:
        async def enviar(self, **pedido):
            retorno = _sem_o_evento(await inteiro.enviar(**pedido))
            return retorno.replace(b"<cStat>128<", b"<cStat>108<")

    with pytest.MonkeyPatch.context() as troca:
        troca.setitem(app_teste.dependency_overrides, rota.obter_transporte, Parado)
        resposta = await _pedir(cliente, tenant_pronto, chave, _ator())
    assert (resposta.json()["estado"], resposta.json()["rejeicao"]["cStat"]) == ("rejeitado", "108")


@pytest.mark.parametrize("incerto", [False, True])
@pytest.mark.parametrize("falha", [CircuitoAberto(30.0), ErroCertificado("vencido")])
async def test_o_que_nao_saiu_deixa_o_pedido_como_estava(
    cliente, tenant_pronto, nacional, sessao_db, monkeypatch, incerto, falha
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    if incerto:
        nacional.respostas = [TimeoutError("sem resposta")]
        await _pedir(cliente, tenant_pronto, chave, corpo)

    async def nao_sai(*args, **kwargs):
        raise falha

    with monkeypatch.context() as troca:
        troca.setattr(ator_recebido, "executar", nao_sai)
        resposta = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert resposta.status_code >= 400
    pedidos = (await sessao_db.scalars(select(PedidoEventoRecebido.estado))).all()
    assert pedidos == (["situacao_incerta"] if incerto else [])
    await sessao_db.rollback()
    assert await _gravados(sessao_db) == ([(1, None, None)] if incerto else [])
    feito = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 1)


async def test_a_queda_depois_da_prova_fecha_na_repeticao_sem_rede(
    cliente, tenant_pronto, nacional, sessao_db, monkeypatch
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()

    def cai(*args):
        raise RuntimeError("caiu entre os dois commits")

    with monkeypatch.context() as troca:
        troca.setattr(recebidos_eventos, "_decidir", cai)
        with pytest.raises(RuntimeError, match="entre os dois commits"):
            await _pedir(cliente, tenant_pronto, chave, corpo)
    assert [linha[:2] for linha in await _gravados(sessao_db)] == [(1, "135")]
    # A nota foi cancelada depois: a regra que recusaria o evento não esconde o que já foi registrado.
    await sessao_db.execute(update(rota.DocumentoRecebido).values(situacao="cancelada"))
    await sessao_db.commit()
    repetida = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (repetida.status_code, repetida.json()["estado"]) == (200, "registrado"), repetida.text
    assert repetida.json()["ja_existia"] is True and repetida.json()["prova_evento"]["nProt"]
    assert len(nacional.eventos) == 1


# ------------------------------------------------------------------ ao mesmo tempo


@pytest.mark.parametrize("latencia", [0.0, 0.15])
@pytest.mark.parametrize("mesma_chave_de_idempotencia", [True, False])
async def test_oito_pares_simultaneos_registram_um_evento_cada(
    cliente, tenant_pronto, nacional, sessao_db, latencia, mesma_chave_de_idempotencia
) -> None:
    nacional.latencia = latencia
    for numero, atraso in enumerate((0, 0, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3), start=20):
        chave = await _receber(sessao_db, tenant_pronto, numero=numero)
        corpo = _ator()
        outro = corpo if mesma_chave_de_idempotencia else _ator()

        async def segundo(chave=chave, outro=outro, atraso=atraso):
            await asyncio.sleep(atraso)
            return await _pedir(cliente, tenant_pronto, chave, outro)

        par = await asyncio.gather(_pedir(cliente, tenant_pronto, chave, corpo), segundo())
        for resposta in par:
            saida = resposta.json()
            assert (saida.get("estado"), saida.get("codigo")) in {
                ("registrado", None),
                (None, "IDEMPOTENCIA_EM_ANDAMENTO"),
            }, (atraso, resposta.text)
        assert any(resposta.status_code < 300 for resposta in par)
        for repetido in (corpo, outro):
            final = await _pedir(cliente, tenant_pronto, chave, repetido)
            assert (final.json()["estado"], final.json()["sequencia"]) == ("registrado", 1)
        assert [n for (c, _), n in nacional.registrados.items() if c == chave] == [1]


async def test_a_repeticao_com_a_primeira_na_rede_espera(
    cliente, tenant_pronto, nacional, sessao_db
) -> None:
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    no_meio = []

    async def repetir():
        no_meio.append(await _pedir(cliente, tenant_pronto, chave, corpo))
        no_meio.append(await _pedir(cliente, tenant_pronto, chave, _ator(CPF=MOTORISTA)))

    nacional.no_envio = repetir
    primeira = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (primeira.json()["estado"], primeira.json()["sequencia"]) == ("registrado", 1)
    assert no_meio[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert (no_meio[1].json()["estado"], no_meio[1].json()["sequencia"]) == ("registrado", 2)


@pytest.mark.parametrize(("segunda", "final"), [(None, "registrado"), ("371", "rejeitado")])
async def test_a_recusa_da_primeira_nao_apaga_o_que_a_repeticao_gravou(
    cliente, tenant_pronto, nacional, sessao_db, monkeypatch, segunda, final
) -> None:
    """A repetição chega com a recusa da primeira gravada na linha e ainda não no pedido."""
    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    original, no_meio = AsyncSession.refresh, []

    async def refresh(sessao, objeto, *args, **kwargs):
        if isinstance(objeto, PedidoEventoRecebido) and not no_meio:
            no_meio.append(None)
            nacional.respostas = [segunda] if segunda else []
            no_meio[0] = await _pedir(cliente, tenant_pronto, chave, corpo)
        await original(sessao, objeto, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "refresh", refresh)
    nacional.respostas = ["371"]
    primeira = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert no_meio[0].json()["estado"] == final, no_meio[0].text
    assert primeira.json()["estado"] == final, primeira.text
    ultima = await _pedir(cliente, tenant_pronto, chave, corpo)
    assert (ultima.status_code, ultima.json()["estado"]) == (200, final)
    assert (ultima.json()["rejeicao"] is None) is (segunda is None)
    assert len(nacional.eventos) == 2


@pytest.mark.parametrize(
    ("resposta_da_consulta", "codigo"),
    [(None, "AUTORIZADOR_INACESSIVEL"), ("fault", "AUTORIZADOR_RECUSOU")],
)
async def test_consulta_que_nao_responde_nao_grava_nada(
    cliente, tenant_pronto, nacional, sessao_db, monkeypatch, resposta_da_consulta, codigo
) -> None:
    from app.nfe.transporte import ErroSefazDefinitivo

    chave = await _receber(sessao_db, tenant_pronto)
    corpo = _ator()
    nacional.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, chave, corpo)
    nacional.listados = None
    if resposta_da_consulta == "fault":

        async def fault(*args, **kwargs):
            raise ErroSefazDefinitivo("soap:Receiver")

        monkeypatch.setattr(recebidos_eventos.reconsulta, "consultar", fault)
    resposta = await _reconsultar(cliente, tenant_pronto, chave, corpo)
    assert resposta.json()["codigo"] == codigo, resposta.text
    assert await _gravados(sessao_db) == [(1, None, None)]


def test_a_nfe_recebida_declara_o_evento() -> None:
    declarado = {e.tipo: (e.codigo, e.implementado) for e in EVENTOS_DO_RECEBIDO[ModeloV2.NFE]}
    assert declarado["ator_interessado"] == ("110150", True)
