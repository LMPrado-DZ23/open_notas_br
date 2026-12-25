"""Vinculação de pagamento (110300) e o cancelamento dela (110301) da NFGas pela v1: NT NFGas 2026.001 v1.01.

Fonte: `sources/oficiais/nfag-nfgas-nts-2026-12-15/NFGas_Nota_Tecnica_2026_001_RTC_VinculacaoPgto_v1.01.pdf` (§3 e §4,
cronograma na p. 3) e os XSD `evVincPgto_v1.00.xsd`/`evCancVincPgto_v1.00.xsd` do PL NT2026.004 RTC 1.02.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.invoice import NfeEvento
from app.dfe_servicos import vinculacao
from app.nfgas.perfil import PERFIL
from lxml import etree
from sqlalchemy import select

from tests import nfgas_comum as c
from tests.test_nfgas_rotas_v1 import _autorizada, _autorizador
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
PGTO = {
    "nPag": 1,
    "idTransacao": "BOLETO-0001",
    "tpMeioPgto": "15",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}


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


@pytest.mark.parametrize(
    ("tp_amb", "momento", "vale"),
    [
        ("2", "2026-04-05T23:59:59-03:00", False),
        ("2", "2026-04-06T00:00:00-03:00", True),
        ("1", "2026-05-03T23:59:59-03:00", False),
        ("1", "2026-05-04T00:00:00-03:00", True),
        # 04/05/2026 02:00 UTC ainda é 03/05 em Brasília.
        ("1", "2026-05-04T02:00:00+00:00", False),
    ],
)
def test_vigencia_pelo_cronograma_da_nt(tp_amb: str, momento: str, vale: bool) -> None:
    quando = datetime.fromisoformat(momento)
    if vale:
        vinculacao.exigir_vigencia(PERFIL, tp_amb, quando)
    else:
        with pytest.raises(ErroDeCliente) as recusa:
            vinculacao.exigir_vigencia(PERFIL, tp_amb, quando)
        assert "NT 2026.001 v1.01" in recusa.value.detalhe


async def test_vincula_cancela_e_repete_sem_reenviar(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )

    vinculo = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento",
        json={"pgto": PGTO},
        headers=tenant["cabecalho"],
    )

    assert vinculo.status_code == 200, vinculo.text
    assert vinculo.json()["tipo_evento"] == "110300" and vinculo.json()["comprovado"] is True
    pedido = etree.fromstring(enviados[0]["corpo"]).find(f".//{NS}eventoNFGas")
    assert pedido.findtext(f"{NS}infEvento/{NS}tpEvento") == "110300"
    grupo = pedido.find(f".//{NS}evVincPgto")
    assert grupo.findtext(f"{NS}nProt") == c.PROTOCOLO
    assert grupo.find(f"{NS}pgto").attrib == {"nPag": "1", "idTransacao": "BOLETO-0001"}
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert erros_xsd(registro.proc_evento.encode(), "nfgas-1.00/procEventoNFGas_v1.00.xsd") == []

    cancelamento = {"protocolo_vinculacao": c.PROTOCOLO_EVENTO}
    cancelado = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar-vinculacao", json=cancelamento, headers=tenant["cabecalho"]
    )
    assert cancelado.status_code == 200, cancelado.text
    assert cancelado.json()["tipo_evento"] == "110301"
    envio = etree.fromstring(enviados[1]["corpo"]).find(f".//{NS}evCancVincPgto")
    assert envio.findtext(f"{NS}nProtVincPgto") == c.PROTOCOLO_EVENTO
    de_novo = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar-vinculacao", json=cancelamento, headers=tenant["cabecalho"]
    )
    assert de_novo.json()["duplicado"] is True and len(enviados) == 2
    situacao = (await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])).json()
    assert situacao["cancelado"] is False


async def test_recusas_antes_da_rede(cliente, tenant, transporte_falso) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list = []
    _autorizador(
        transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
    )
    rota = f"/v1/nfgas/{chave}"

    cnpj = await cliente.post(
        f"{rota}/vincular-pagamento",
        json={"pgto": {**PGTO, "CNPJReceb": "11222333000180"}},
        headers=tenant["cabecalho"],
    )
    q05 = await cliente.post(
        f"{rota}/cancelar-vinculacao",
        json={"protocolo_vinculacao": "3432600000000999"},
        headers=tenant["cabecalho"],
    )

    assert cnpj.json()["codigo"] == "REGRA_LEIAUTE" and "1001" in cnpj.text
    assert q05.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "Q05" in q05.text
    assert enviados == []


async def test_nota_cancelada_nao_vincula(cliente, tenant, transporte_falso) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    _autorizador(transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo))
    await cliente.post(
        f"/v1/nfgas/{chave}/cancelar",
        json={"justificativa": "Fatura emitida em duplicidade"},
        headers=tenant["cabecalho"],
    )

    resposta = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )

    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO" and "218" in resposta.text


@pytest.mark.parametrize("falha", ["timeout", "fault", "circuito"])
async def test_falha_de_rede_deixa_so_a_intencao_que_pode_ter_chegado(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, falha
) -> None:
    from app.core.circuit import CircuitoAberto
    from app.nfe.transporte import ErroSefazDefinitivo

    chave = await _autorizada(cliente, tenant, transporte_falso)
    if falha == "circuito":
        # O envio do evento do núcleo é o de app.dfe_servicos.servico (enviar_evento), com o circuito.
        from app.dfe_servicos import servico as modulo

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(modulo, "executar", aberto)
    else:

        def erro(corpo):
            if falha == "timeout":
                raise TimeoutError("sem resposta")
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, evento=erro)

    resposta = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )

    assert resposta.status_code in (502, 504), resposta.text
    if falha == "circuito":
        # Circuito aberto: o evento certamente não está no autorizador, e a intenção desta tentativa sai. O Fault, como
        # o timeout, não garante isso: a intenção fica, e a consulta completa a prova.
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []
        return
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.proc_evento is None and registro.cstat is None
    # A consulta lista o procEventoNFGas da vinculação: a prova é gravada sem reenviar.
    proc = (
        f'<procEventoNFGas xmlns="{c.NS}" versao="1.00">'
        + etree.tostring(etree.fromstring(registro.xml_evento.encode())).decode()
        + c.ret_evento(chave, tpEvento="110300", nSeqEvento="1")
        .decode()
        .split("<nfgasResultMsg", 1)[1]
        .split(">", 1)[1]
        .rsplit("</nfgasResultMsg>", 1)[0]
        + "</procEventoNFGas>"
    )
    _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, eventos=proc))
    await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.cstat == "135" and registro.proc_evento is not None
