"""Excesso de bagagem (110117) com o grupo `IBSCBS` e o `vTotDFe` do evento: a fonte resolve por completo (XSD
`evExcessoBagagem_v1.00.xsd`, NT BP-e 2025.001 RTC v1.14a e NT BP-e 2026.004 v1.02 §4), então entram e são
conferidos: aritmética NBR 5891, `vIBS` = UF + município e `vTotDFe` por ano (2026: `vTotBag`; 2027 em diante soma o
IBS e a CBS)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from app.bpe import ErroBPe, evento
from lxml import etree

from tests import bpe_comum as c
from tests.verificacao_xmldsig import erros_xsd

BRASILIA = timezone(timedelta(hours=-3))
M2026 = datetime(2026, 12, 15, 10, 0, tzinfo=BRASILIA)
M2027 = datetime(2027, 1, 5, 10, 0, tzinfo=BRASILIA)


def _dados(**extra) -> dict:
    base = {
        "qBagagem": "2",
        "vTotBag_cents": 5000,
        "IBSCBS": {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 5000,
                "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 5},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 5,
                "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 45},
            },
        },
        "vTotDFe_cents": 5000,
    }
    base.update(extra)
    return base


def _montar(dados: dict, momento=M2026) -> bytes:
    definicao = evento.POR_TIPO["excesso_bagagem"]
    return evento.montar(
        definicao,
        chave="4" * 44,
        cnpj="11222333000181",
        protocolo=c.PROTOCOLO,
        dados=dados,
        tp_amb="2",
        momento=momento,
        sequencia=1,
    )


def test_evento_com_ibscbs_e_vtotdfe_valida_no_xsd_do_tipo() -> None:
    xml = _montar(_dados())
    especifico = etree.fromstring(xml).find(f".//{{{c.NS}}}evExcessoBagagem")
    assert [etree.QName(no).localname for no in especifico] == [
        "descEvento",
        "nProt",
        "qBagagem",
        "vTotBag",
        "IBSCBS",
        "vTotDFe",
    ]
    assert especifico.findtext(f"{{{c.NS}}}vTotDFe") == "50.00"
    assert especifico.findtext(f".//{{{c.NS}}}pCBS") == "0.90"
    assert erros_xsd(etree.tostring(especifico), "bpe-1.00/evExcessoBagagem_v1.00.xsd") == []


def test_ibscbs_sem_gibscbs_e_com_doacao() -> None:
    dados = _dados(IBSCBS={"CST": "410", "cClassTrib": "410999", "indDoacao": "1"})
    xml = _montar(dados)
    assert b"indDoacao" in xml and b"gIBSCBS" not in xml


def test_campos_gravados_voltam_ao_mesmo_valor_com_aninhamento() -> None:
    definicao = evento.POR_TIPO["excesso_bagagem"]
    xml = _montar(_dados())
    especifico = etree.fromstring(xml).find(f".//{{{c.NS}}}detEvento")[0]
    assert evento.campos_gravados(especifico) == definicao.campos(_dados())


@pytest.mark.parametrize(
    "ajuste",
    [
        {"IBSCBS": {"CST": "000"}},
        {"vTotDFe_cents": "x"},
    ],
)
def test_ibscbs_ou_total_fora_do_formato_e_erro_do_pedido(ajuste) -> None:
    with pytest.raises(ErroBPe):
        evento.POR_TIPO["excesso_bagagem"].campos(_dados(**ajuste))


@pytest.mark.parametrize(
    ("campo", "valor", "trecho"),
    [
        ("gIBSUF", {"pIBSUF_ppm": 1000, "vIBSUF_cents": 6}, "gIBSUF"),
        ("gIBSMun", {"pIBSMun_ppm": 0, "vIBSMun_cents": 1}, "gIBSMun"),
        ("gCBS", {"pCBS_ppm": 9000, "vCBS_cents": 46}, "gCBS"),
        ("vIBS_cents", 4, "vIBS"),
    ],
)
def test_aritmetica_do_ibscbs_do_evento_e_exata(campo, valor, trecho) -> None:
    dados = _dados()
    dados["IBSCBS"]["gIBSCBS"][campo] = valor
    with pytest.raises(ErroBPe, match=trecho):
        evento.POR_TIPO["excesso_bagagem"].campos(dados)


def test_vtotdfe_de_2026_e_o_vtotbag_e_de_2027_soma_ibs_e_cbs() -> None:
    evento.conferir_bagagem(_dados(), M2026)
    with pytest.raises(ErroBPe, match="deveria ser 5000"):
        evento.conferir_bagagem(_dados(vTotDFe_cents=5050), M2026)
    evento.conferir_bagagem(_dados(vTotDFe_cents=5050), M2027)
    with pytest.raises(ErroBPe, match="deveria ser 5050"):
        evento.conferir_bagagem(_dados(), M2027)


def test_sem_vtotdfe_nada_a_conferir_e_sem_ibscbs_o_total_e_o_vtotbag() -> None:
    evento.conferir_bagagem({"vTotBag_cents": 5000}, M2027)
    evento.conferir_bagagem({"vTotBag_cents": 5000, "vTotDFe_cents": 5000}, M2027)
    evento.conferir_bagagem(
        {
            "vTotBag_cents": 5000,
            "vTotDFe_cents": 5000,
            "IBSCBS": {"CST": "410", "cClassTrib": "410999"},
        },
        M2027,
    )


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def test_rota_aceita_o_excesso_com_ibscbs_e_recusa_o_total_errado(
    cliente, tenant, transporte_falso
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizado, _autorizador

    chave = await _autorizado(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []

    def responde(corpo: bytes) -> bytes:
        enviados.append(corpo)
        inf = c.pedido_do_envio(corpo).find(f"{{{c.NS}}}infEvento")
        return c.ret_evento(
            chave,
            tpEvento=inf.findtext(f"{{{c.NS}}}tpEvento"),
            nSeqEvento=inf.findtext(f"{{{c.NS}}}nSeqEvento"),
        )

    _autorizador(
        transporte_falso, recepcao=lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)), evento=responde
    )
    errado = await cliente.post(
        f"/v1/bpe/{chave}/eventos",
        json={"tipo": "excesso_bagagem", "dados": _dados(vTotDFe_cents=1)},
        headers=tenant["cabecalho"],
    )
    assert errado.status_code == 422 and errado.json()["codigo"] == "REGRA_LEIAUTE"
    assert enviados == []
    certo = await cliente.post(
        f"/v1/bpe/{chave}/eventos",
        json={"tipo": "excesso_bagagem", "dados": _dados()},
        headers=tenant["cabecalho"],
    )
    assert certo.status_code == 200 and certo.json()["aceito"] is True
    assert b"IBSCBS" in etree.tostring(c.pedido_do_envio(enviados[0]))
    repetido = await cliente.post(
        f"/v1/bpe/{chave}/eventos",
        json={"tipo": "excesso_bagagem", "dados": _dados()},
        headers=tenant["cabecalho"],
    )
    assert repetido.status_code == 200 and len(enviados) == 2


async def test_centavos_em_texto_no_evento_so_repetem_o_evento_gravado(
    cliente, sessao_db, transporte_falso
) -> None:
    from app.db.models.invoice import NfeEvento
    from sqlalchemy import func, select

    from tests.test_bpe_rotas_v1 import _autorizador, _emitir

    tenant = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    enviados: list[bytes] = []

    def sem_resposta(corpo: bytes) -> bytes:
        enviados.append(corpo)
        raise TimeoutError("sem resposta")

    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)),
        evento=sem_resposta,
    )
    chave = (await _emitir(cliente, tenant)).json()["chave"]
    texto = _dados()
    texto["IBSCBS"]["gIBSCBS"]["vBC_cents"] = "5000.00"

    async def pedir(dados: dict):
        return await cliente.post(
            f"/v1/bpe/{chave}/eventos",
            json={"tipo": "excesso_bagagem", "dados": dados},
            headers=tenant["cabecalho"],
        )

    recusado = await pedir(texto)
    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE" and "vBC_cents" in recusado.text
    assert enviados == []
    assert await sessao_db.scalar(select(func.count()).select_from(NfeEvento)) == 0

    assert (await pedir(_dados())).status_code == 504
    repetido = await pedir(texto)
    # A tentativa gravada é reenviada igual (ou aguarda a reserva dela): nunca um segundo evento nem 422.
    assert repetido.status_code in (409, 504), repetido.text
    assert await sessao_db.scalar(select(func.count()).select_from(NfeEvento)) == 1
