"""NFAg: casos reais do núcleo comum e do gerador que os demais arquivos não alcançam.

Cada teste é uma situação que um cliente ou um autorizador produz: pedido com regra do Anexo I quebrada, medição sem
leitura, retorno com `prot*` fora do leiaute, consulta que lista evento de outro tipo ou fora do leiaute, evento
pedido para nota já cancelada pela consulta, justificativa que o XSD recusa.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import select

from tests import nfag_comum as c
from tests import test_nfag_v2 as v2
from tests.idempotencia_comum import com_chave
from tests.test_nfag_prova_evento import _consulta_completa, _proc
from tests.test_nfag_rotas_v1 import _autorizada, _autorizador, _emitir, _pedido
from tests.test_nfag_vinculacao import PGTO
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
    dados = await c.tenant_nfag(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfag", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


# ------------------------------------------------------------------------------------------ pedido


def _id_outros_com_ie(documento: dict) -> None:
    documento["dest"].pop("CPF")
    documento["dest"].update(idOutros="EXTERIOR-001", IE="ISENTO")


def _municipio_de_outra_uf(documento: dict) -> None:
    documento["dest"]["enderDest"]["UF"] = "SP"


def _so_deducao(documento: dict) -> None:
    """Item de dedução sozinho: a soma de `vProd` fica negativa (o total informado não aceita sinal)."""
    prod = documento["det"][0]["prod"]
    prod.update({"cClass": "5901001", "xProd": "DESCONTO"})
    documento["total"].update({"vProd_cents": 0, "vNF_cents": 0})


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        (_id_outros_com_ie, "G24"),
        (_municipio_de_outra_uf, "G25/G26"),
        (_so_deducao, "soma negativa"),
    ],
    ids=["idoutros-com-ie", "municipio-de-outra-uf", "soma-negativa"],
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
        "/v1/nfag", json=_pedido(emitente=emitente), headers=tenant["cabecalho"]
    )

    assert recusado.status_code == 422, recusado.text
    assert "UF fora da tabela do IBGE" in recusado.text


# ----------------------------------------------------------------------------------------- gerador


async def test_medicao_sem_leitura_ligacao_e_gmed_ausentes_e_indicador_de_doacao(
    cliente, tenant
) -> None:
    """`tpMotNaoLeitura` no lugar da medida (choice do XSD), sem `ligacao` nem `gMed`, e `indDoacao`."""
    documento = c.documento()
    documento.pop("ligacao")
    documento["gMed"] = [
        {"nMed": "01", "idMedidor": "HID-0001", "dMedAnt": "2026-11-10", "dMedAtu": "2026-12-10"}
    ]
    documento["det"][0]["prod"]["gMedicao"] = {"nMed": "01", "tpMotNaoLeitura": "1"}
    documento["det"][0]["imposto"]["IBSCBS"]["indDoacao"] = "1"

    gerada = await _gerar(cliente, tenant, documento)

    assert gerada.status_code == 200, gerada.text
    assert erros_xsd(gerada.content, "nfag-1.00/nfag_v1.00.xsd") == []
    raiz = etree.fromstring(gerada.content)
    assert raiz.findtext(f".//{NS}gMedicao/{NS}tpMotNaoLeitura") == "1"
    assert raiz.find(f".//{NS}gMedicao/{NS}gMedida") is None
    assert raiz.find(f".//{NS}ligacao") is None
    assert raiz.findtext(f".//{NS}IBSCBS/{NS}indDoacao") == "1"


async def test_documento_sem_gmed_nem_medicao_no_item(cliente, tenant) -> None:
    documento = c.documento()
    documento.pop("gMed")
    documento["det"][0]["prod"].pop("gMedicao")

    gerada = await _gerar(cliente, tenant, documento)

    assert gerada.status_code == 200, gerada.text
    assert etree.fromstring(gerada.content).find(f".//{NS}gMed") is None


# -------------------------------------------------------------------------- retorno e consulta (núcleo)


async def test_prot_fora_do_leiaute_nao_e_autorizacao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """`cStat` 100 com `nProt` bom, mas o `protNFAg` não monta um `nfagProc` válido: sem prova, sem confirmação."""

    def resposta(corpo):
        chave = c.chave_do_envio(corpo)
        return c.ret_nfag(chave).replace(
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
        f"/v1/nfag/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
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
        assert erros_xsd(proc.encode(), "nfag-1.00/procEventoNFAg_v1.00.xsd") == []
    outro = por_tipo + por_sequencia
    # O do tipo certo, mas o `retEventoNFAg` não cabe no XSD do evento processado.
    torto = _proc(registro, chave, tpEvento="110300", cstat="ABC")
    _autorizador(
        transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, eventos=outro + torto)
    )
    consulta = await cliente.post(f"/v1/nfag/{chave}/consultar", headers=tenant["cabecalho"])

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
    await cliente.post(f"/v1/nfag/{chave}/consultar", headers=tenant["cabecalho"])
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    recusado = await cliente.post(
        f"/v1/nfag/{chave}/cancelar",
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
        f"/v1/nfag/{chave}/cancelar",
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
            proc_evento="<procEventoNFAg/>",
            protocolo_evento=c.PROTOCOLO_EVENTO,
            xml_evento="<eventoNFAg/>",
        )
    )
    await sessao_db.commit()
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    recusado = await cliente.post(
        f"/v1/nfag/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )

    assert recusado.status_code == 409, recusado.text
    assert (
        recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "L02/Q02" in recusado.text
    )
    assert enviados == []


async def test_endereco_com_municipio_inexistente_e_recusado(cliente, tenant) -> None:
    documento = c.documento()
    documento["dest"]["enderDest"]["cMun"] = "9999999"

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert "município inexistente" in recusado.text


async def test_repeticao_do_pedido_sem_desfecho_reenvia_a_mesma_intencao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Vinculação e cancelamento que ficaram sem resposta: o mesmo pedido volta a enviar o evento já assinado."""
    chave = await _autorizada(cliente, tenant, transporte_falso)

    def sem_resposta(corpo):
        raise TimeoutError("sem resposta")

    _autorizador(transporte_falso, evento=sem_resposta)
    for rota, pedido in (
        ("vincular-pagamento", {"pgto": PGTO}),
        ("cancelar", {"justificativa": "Fatura emitida em duplicidade"}),
    ):
        queda = await cliente.post(
            f"/v1/nfag/{chave}/{rota}", json=pedido, headers=tenant["cabecalho"]
        )
        assert queda.status_code == 504, queda.text
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    for rota, pedido in (
        ("vincular-pagamento", {"pgto": PGTO}),
        ("cancelar", {"justificativa": "Fatura emitida em duplicidade"}),
    ):
        ok = await cliente.post(
            f"/v1/nfag/{chave}/{rota}", json=pedido, headers=tenant["cabecalho"]
        )
        assert ok.status_code == 200 and ok.json()["comprovado"] is True, ok.text

    sessao_db.expire_all()
    registros = (await sessao_db.scalars(select(NfeEvento))).all()
    assert sorted((r.tipo_evento, r.sequencia) for r in registros) == [("110111", 1), ("110300", 1)]
    assert len(enviados) == 2


async def test_cancelar_a_segunda_vinculacao_passa_pelo_cancelamento_da_primeira(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    protocolos = iter(
        ["3432600000000501", "3432600000000502", "3432600000000503", "3432600000000504"]
    )
    _autorizador(
        transporte_falso,
        evento=lambda corpo: c.ret_do_evento_enviado(corpo, protocolo=next(protocolos)),
    )
    cab = tenant["cabecalho"]
    for n in (1, 2):
        vinculo = await cliente.post(
            f"/v1/nfag/{chave}/vincular-pagamento",
            json={"pgto": {**PGTO, "idTransacao": f"BOLETO-000{n}"}},
            headers=cab,
        )
        assert vinculo.json()["comprovado"] is True, vinculo.text
    primeiro = await cliente.post(
        f"/v1/nfag/{chave}/cancelar-vinculacao",
        json={"protocolo_vinculacao": "3432600000000501"},
        headers=cab,
    )
    assert primeiro.status_code == 200, primeiro.text

    segundo = await cliente.post(
        f"/v1/nfag/{chave}/cancelar-vinculacao",
        json={"protocolo_vinculacao": "3432600000000502"},
        headers=cab,
    )

    assert segundo.status_code == 200 and segundo.json()["duplicado"] is False, segundo.text
    assert segundo.json()["sequencia"] == 2


CHAVE_QUALQUER = "43261211222333000181750010000000011073628669"


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        ("/v1/nfag/emitir", _pedido()),
        ("/v1/nfag", _pedido()),
        (f"/v1/nfag/{CHAVE_QUALQUER}/consultar", None),
        (f"/v1/nfag/{CHAVE_QUALQUER}/cancelar", {"justificativa": "Fatura emitida em duplicidade"}),
        (f"/v1/nfag/{CHAVE_QUALQUER}/vincular-pagamento", {"pgto": PGTO}),
        (
            f"/v1/nfag/{CHAVE_QUALQUER}/cancelar-vinculacao",
            {"protocolo_vinculacao": "3432600000000456"},
        ),
        (f"/v2/nfag/documentos/{'a' * 32}/reconsultar", None),
        (
            f"/v2/nfag/documentos/{'a' * 32}/eventos",
            {"tipo": "cancelamento", "idempotencia": "e" * 32, "dados": v2.JUSTIFICATIVA},
        ),
    ],
)
async def test_chave_so_de_leitura_nao_emite_nem_transmite_evento(
    cliente, sessao_db, transporte_falso, rota, corpo
) -> None:
    """Toda rota que fala com o autorizador exige o escopo de emissão: a chave de leitura recebe 403."""
    leitura = await c.tenant_nfag(cliente, sessao_db, escopos=("leitura",))
    await c.cadastrar_endpoints(sessao_db)
    enviados: list = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)),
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
    leitura = await c.tenant_nfag(cliente, sessao_db, escopos=("leitura",))
    corpo = v2.pedido(ambiente="homologacao")

    resposta = await v2._emitir(cliente, leitura, corpo)

    assert resposta.status_code == 403, resposta.text


async def test_producao_exige_o_modelo_habilitado_e_o_escopo_de_producao(
    cliente, tenant, transporte_falso
) -> None:
    enviados: list = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)),
        enviados=enviados,
    )

    v1 = await cliente.post(
        "/v1/nfag/emitir", json=_pedido(ambiente="producao"), headers=com_chave(tenant["cabecalho"])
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
        f"/v1/nfag/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=cab
    )
    assert vinculo.json()["protocolo"] == c.PROTOCOLO_EVENTO

    recusado = await cliente.post(
        f"/v1/nfag/{chave}/cancelar-vinculacao",
        json={"protocolo_vinculacao": "3432600000000999"},
        headers=cab,
    )

    assert recusado.status_code == 409, recusado.text
    assert recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "Q05" in recusado.text
    assert len(enviados) == 1
