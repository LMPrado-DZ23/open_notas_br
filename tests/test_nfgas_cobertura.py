"""NFGás: casos reais do núcleo comum e do gerador que os demais arquivos não alcançam.

Cada teste é uma situação que um cliente ou um autorizador produz: pedido com regra do Anexo I quebrada, medição sem
leitura, retorno com `prot*` fora do leiaute, consulta que lista evento de outro tipo ou fora do leiaute, evento
pedido para nota já cancelada pela consulta, justificativa que o XSD recusa.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import select

from tests import nfgas_comum as c
from tests import test_nfgas_v2 as v2
from tests.idempotencia_comum import com_chave
from tests.test_nfgas_prova_evento import _consulta_completa, _proc
from tests.test_nfgas_rotas_v1 import _autorizada, _autorizador, _emitir, _pedido
from tests.test_nfgas_vinculacao import PGTO
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


# ------------------------------------------------------------------------------------------ pedido


def _id_outros_com_ie(documento: dict) -> None:
    documento["dest"].pop("CPF")
    documento["dest"].update(idOutros="EXTERIOR-001", IE="ISENTO")


def _municipio_de_outra_uf(documento: dict) -> None:
    documento["dest"]["enderDest"]["UF"] = "SP"


def _so_deducao(documento: dict) -> None:
    """Item de dedução sozinho: as somas ficam negativas (o total informado não aceita sinal, vai zero)."""
    prod = documento["det"][0]["prod"]
    prod.update({"cClass": "5001001", "xProd": "DESCONTO"})
    documento["total"].update(
        {"vProd_cents": 0, "vNF_cents": 0, "vPIS_cents": 0, "vCOFINS_cents": 0}
    )
    documento["total"]["vTxReg_cents"] = 0
    documento["total"]["ICMSTot"].update({"vBC_cents": 0, "vICMS_cents": 0})


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        (_id_outros_com_ie, "G23"),
        (_municipio_de_outra_uf, "G24/G25"),
        (_so_deducao, "G148 (rejeição 514): soma negativa"),
        (_so_deducao, "G125 (rejeição 500): soma negativa"),
        (_so_deducao, "G127 (rejeição 501): soma negativa"),
        (_so_deducao, "G134 (rejeição 504): soma negativa"),
        (_so_deducao, "G136 (rejeição 505): soma negativa"),
        (_so_deducao, "G138 (rejeição 506): soma negativa"),
    ],
    ids=[
        "idoutros-com-ie",
        "municipio-de-outra-uf",
        "vprod-negativo",
        "bc-icms-negativa",
        "icms-negativo",
        "pis-negativo",
        "cofins-negativo",
        "taxa-regulatoria-negativa",
    ],
)
async def test_regras_do_anexo_i_recusam_o_pedido(cliente, tenant, mudar, trecho) -> None:
    documento = c.documento()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code in (409, 422), recusado.text
    assert trecho in recusado.text


async def test_uf_do_emitente_fora_da_tabela_do_ibge_e_recusada(cliente, tenant) -> None:
    emitente = c.emitente()
    emitente["enderEmit"]["UF"] = "XX"

    recusado = await cliente.post(
        "/v1/nfgas", json=_pedido(emitente=emitente), headers=tenant["cabecalho"]
    )

    assert recusado.status_code == 422, recusado.text
    assert "UF fora da tabela do IBGE" in recusado.text


# ----------------------------------------------------------------------------------------- gerador


async def test_documento_sem_instalacao_gmed_nem_medicao_e_com_indicador_de_doacao(
    cliente, tenant
) -> None:
    documento = c.documento()
    documento.pop("instalacao")
    documento.pop("gMed")
    documento["det"][0]["prod"].pop("gMedicao")
    documento["det"][0]["imposto"]["IBSCBS"]["indDoacao"] = "1"

    gerada = await _gerar(cliente, tenant, documento)

    assert gerada.status_code == 200, gerada.text
    assert erros_xsd(gerada.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    raiz = etree.fromstring(gerada.content)
    assert raiz.find(f".//{NS}gMed") is None and raiz.find(f".//{NS}instalacao") is None
    assert raiz.findtext(f".//{NS}IBSCBS/{NS}indDoacao") == "1"


# -------------------------------------------------------------------------- retorno e consulta (núcleo)


async def test_prot_fora_do_leiaute_nao_e_autorizacao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """`cStat` 100 com `nProt` bom, mas o `protNFGas` não monta um `nfgasProc` válido: sem prova, sem confirmação."""

    def resposta(corpo):
        chave = c.chave_do_envio(corpo)
        return c.ret_nfgas(chave).replace(
            f"<dhRecbto>{c.DH_RECEBIMENTO}</dhRecbto>".encode(), b"<dhRecbto>13/12/2026</dhRecbto>"
        )

    _autorizador(transporte_falso, recepcao=resposta)

    emitida = await _emitir(cliente, tenant)

    assert emitida.status_code == 200, emitida.text
    assert emitida.json()["autorizado"] is False and emitida.json()["sem_confirmacao"] is True
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert documento.xml_autorizado is None and documento.protocolo is None


async def test_consulta_ignora_evento_de_outro_tipo_ou_fora_do_leiaute(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)

    def sem_resposta(corpo):
        raise TimeoutError("sem resposta")

    _autorizador(transporte_falso, evento=sem_resposta)
    pedido = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )
    assert pedido.status_code == 504
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()

    # Evento de outro tipo ou de outra sequência no pedido assinado, mesmo com um retorno que repete o pendente:
    # não é o que está pendente.
    por_tipo = _proc(registro, chave, tipo_do_pedido="110301", tpEvento="110300")
    por_sequencia = _proc(registro, chave, sequencia_do_pedido="2", tpEvento="110300")
    # Os dois são válidos no XSD: só o tipo e a sequência do pedido assinado os afastam da tentativa pendente.
    for proc in (por_tipo, por_sequencia):
        assert erros_xsd(proc.encode(), "nfgas-1.00/procEventoNFGas_v1.00.xsd") == []
    outro = por_tipo + por_sequencia
    # O do tipo certo, mas o `retEventoNFGas` não cabe no XSD do evento processado.
    torto = _proc(registro, chave, tpEvento="110300", cstat="ABC")
    _autorizador(
        transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, eventos=outro + torto)
    )
    consulta = await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])

    assert consulta.status_code == 200, consulta.text
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.proc_evento is None and registro.cstat is None

    # A consulta com o procEvento certo ainda fecha a mesma tentativa.
    await _consulta_completa(
        cliente, tenant, transporte_falso, sessao_db, chave, cstat="100", tpEvento="110300"
    )
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(NfeEvento))).one().proc_evento is not None


# ----------------------------------------------------------------------------------------- eventos


async def test_cancelamento_de_nota_que_a_consulta_marcou_cancelada_e_recusado(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101"))
    await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    recusado = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar",
        json={"justificativa": "Fatura emitida em duplicidade"},
        headers=tenant["cabecalho"],
    )

    assert recusado.status_code == 409, recusado.text
    assert recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert enviados == []


async def test_justificativa_que_o_xsd_recusa_nao_sai(cliente, tenant, transporte_falso) -> None:
    """`xJust` não admite espaço nas pontas (TString): o evento não é assinado nem enviado."""
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    recusado = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar",
        json={"justificativa": "Fatura emitida em duplicidade "},
        headers=tenant["cabecalho"],
    )

    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
    assert enviados == []


async def test_v2_repetir_o_cancelamento_da_vinculacao_devolve_o_gravado(cliente, tenant) -> None:
    corpo = v2.pedido()
    await v2._emitir(cliente, tenant, corpo)
    referencia = corpo["referencia"]
    primeira = await v2._evento(
        cliente, tenant, referencia, "vinculacao_pagamento", v2.PAGAMENTO, "vinc-0000000001"
    )
    assert primeira.status_code == 201, primeira.text
    cancelamento = {"idempotencia_vinculacao": "vinc-0000000001"}
    um = await v2._evento(cliente, tenant, referencia, "cancelamento_vinculacao", cancelamento)
    assert um.status_code == 201, um.text

    outro = await v2._evento(cliente, tenant, referencia, "cancelamento_vinculacao", cancelamento)

    assert outro.status_code in (200, 201), outro.text
    assert outro.json()["estado"] == "registrado"
    assert outro.json()["sequencia"] == um.json()["sequencia"]


async def test_vinculacao_alem_da_sequencia_999_e_recusada(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """L02/Q02: a sequência do evento vai de 1 a 999; o milésimo 110300 da nota não é montado nem enviado."""
    chave = await _autorizada(cliente, tenant, transporte_falso)
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110300",
            sequencia=999,
            cstat="135",
            proc_evento="<procEventoNFGas/>",
            protocolo_evento=c.PROTOCOLO_EVENTO,
            xml_evento="<eventoNFGas/>",
        )
    )
    await sessao_db.commit()
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    recusado = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )

    assert recusado.status_code == 409, recusado.text
    assert (
        recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "L02/Q02" in recusado.text
    )
    assert enviados == []


CHAVE_QUALQUER = "43261211222333000181760010000000011073628669"


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        ("/v1/nfgas/emitir", _pedido()),
        ("/v1/nfgas", _pedido()),
        (f"/v1/nfgas/{CHAVE_QUALQUER}/consultar", None),
        (
            f"/v1/nfgas/{CHAVE_QUALQUER}/cancelar",
            {"justificativa": "Fatura emitida em duplicidade"},
        ),
        (f"/v1/nfgas/{CHAVE_QUALQUER}/vincular-pagamento", {"pgto": PGTO}),
        (
            f"/v1/nfgas/{CHAVE_QUALQUER}/cancelar-vinculacao",
            {"protocolo_vinculacao": "3432600000000456"},
        ),
        (f"/v2/nfgas/documentos/{'a' * 32}/reconsultar", None),
        (
            f"/v2/nfgas/documentos/{'a' * 32}/eventos",
            {"tipo": "cancelamento", "idempotencia": "e" * 32, "dados": v2.JUSTIFICATIVA},
        ),
    ],
)
async def test_chave_so_de_leitura_nao_emite_nem_transmite_evento(
    cliente, sessao_db, transporte_falso, rota, corpo
) -> None:
    """Toda rota que fala com o autorizador exige o escopo de emissão: a chave de leitura recebe 403."""
    leitura = await c.tenant_nfgas(cliente, sessao_db, escopos=("leitura",))
    await c.cadastrar_endpoints(sessao_db)
    enviados: list = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)),
        consulta=lambda corpo: c.ret_cons_sit(CHAVE_QUALQUER),
        evento=lambda corpo: c.ret_do_evento_enviado(corpo),
        enviados=enviados,
    )

    resposta = await cliente.post(rota, json=corpo, headers=com_chave(leitura["cabecalho"]))

    assert resposta.status_code == 403, resposta.text
    assert enviados == []


async def test_v2_emissao_com_chave_de_leitura_e_recusada(
    cliente, sessao_db, transporte_falso
) -> None:
    leitura = await c.tenant_nfgas(cliente, sessao_db, escopos=("leitura",))
    corpo = v2.pedido(ambiente="homologacao")

    resposta = await v2._emitir(cliente, leitura, corpo)

    assert resposta.status_code == 403, resposta.text


async def test_producao_exige_o_modelo_habilitado_e_o_escopo_de_producao(
    cliente, tenant, transporte_falso
) -> None:
    enviados: list = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)),
        enviados=enviados,
    )

    v1 = await cliente.post(
        "/v1/nfgas/emitir",
        json=_pedido(ambiente="producao"),
        headers=com_chave(tenant["cabecalho"]),
    )
    v2_resposta = await v2._emitir(cliente, tenant, v2.pedido(ambiente="producao"))

    assert v1.status_code in (403, 409), v1.text
    assert v2_resposta.status_code in (403, 409), v2_resposta.text
    assert enviados == []


async def test_cancelar_vinculacao_pede_o_protocolo_de_uma_vinculacao_registrada(
    cliente, tenant, transporte_falso
) -> None:
    """Q05: o protocolo tem de ser o de uma vinculação desta nota registrada, não o de qualquer outra."""
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )
    cab = tenant["cabecalho"]
    vinculo = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=cab
    )
    assert vinculo.json()["protocolo"] == c.PROTOCOLO_EVENTO

    recusado = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar-vinculacao",
        json={"protocolo_vinculacao": "3432600000000999"},
        headers=cab,
    )

    assert recusado.status_code == 409, recusado.text
    assert recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "Q05" in recusado.text
    assert len(enviados) == 1
