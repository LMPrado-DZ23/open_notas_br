"""Excesso de bagagem (110117) com o grupo `IBSCBS` e o `vTotDFe` do evento: a fonte resolve por completo (XSD
`evExcessoBagagem_v1.00.xsd`, NT BP-e 2025.001 RTC v1.14a e NT BP-e 2026.004 v1.02 §4), então entram e são
conferidos: aritmética NBR 5891, `vIBS` = UF + município e `vTotDFe` por data (até 28/02/2027: `vTotBag`; 01/03/2027 em diante soma o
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
M2027 = datetime(2027, 3, 1, 0, 0, tzinfo=BRASILIA)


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


@pytest.mark.parametrize("com_ibs", [True, False], ids=["CRT-1", "CRT-2"])
def test_gtribsn_do_simples_no_evento(com_ibs: bool) -> None:
    """O `TTribBPe` do evento é o do bilhete: o `gTribSN` vai depois do `gIBSCBS`, com o que o pedido traz."""
    simples = {"gCBSSN": {"pCBSSN_ppm": 4560, "vCBSSN_cents": 23}}
    if com_ibs:
        simples["gIBSSN"] = {"pIBSSN_ppm": 1230, "vIBSSN_cents": 6}
    especifico = etree.fromstring(
        _montar(_dados(IBSCBS={"CST": "000", "cClassTrib": "000001", "gTribSN": simples}))
    ).find(f".//{{{c.NS}}}detEvento")[0]
    lidos = [e.text for e in especifico.findall(f".//{{{c.NS}}}gTribSN/*/*")]
    assert lidos == (["0.1230", "0.06"] if com_ibs else []) + ["0.4560", "0.23"]
    assert erros_xsd(etree.tostring(especifico), "bpe-1.00/evExcessoBagagem_v1.00.xsd") == []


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


def test_vtotdfe_e_o_vtotbag_ate_a_incidencia_e_depois_soma_ibs_e_cbs() -> None:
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


def _relogio(monkeypatch, agora: datetime) -> None:
    from app.bpe import servico

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return agora.astimezone(tz)

    monkeypatch.setattr(servico, "datetime", Relogio)


@pytest.mark.parametrize(("agora", "total"), [(M2026, 5000), (M2027, 5050)], ids=["2026", "2027"])
async def test_centavos_em_texto_no_evento_novo_e_422_e_na_repeticao_reenvia_o_gravado(
    cliente, tenant, sessao_db, transporte_falso, monkeypatch, agora, total
) -> None:
    """De 01/03/2027 em diante a conferência do `vTotDFe` relê o `IBSCBS`: o texto continua a ser 422, nunca 500."""
    from app.db.models.invoice import NfeEvento
    from sqlalchemy import func, select, update

    from tests.test_bpe_rotas_v1 import _autorizado, _autorizador

    chave = await _autorizado(cliente, tenant, transporte_falso)
    _relogio(monkeypatch, agora)
    enviados: list[bytes] = []

    def responde(corpo: bytes) -> bytes:
        enviados.append(corpo)
        if len(enviados) == 1:
            raise TimeoutError("sem resposta")
        return c.ret_evento(chave, tpEvento="110117", nSeqEvento="1")

    _autorizador(transporte_falso, evento=responde)
    inteiro = _dados(vTotDFe_cents=total)
    texto = _dados(vTotDFe_cents=total)
    texto["IBSCBS"]["gIBSCBS"]["vBC_cents"] = "5000.00"

    async def pedir(dados: dict):
        return await cliente.post(
            f"/v1/bpe/{chave}/eventos",
            json={"tipo": "excesso_bagagem", "dados": dados},
            headers=tenant["cabecalho"],
        )

    async def gravados() -> int:
        return await sessao_db.scalar(select(func.count()).select_from(NfeEvento))

    recusado = await pedir(texto)
    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE" and "vBC_cents" in recusado.text
    assert enviados == [] and await gravados() == 0

    assert (await pedir(inteiro)).status_code == 504
    # A reserva da tentativa que caiu já venceu: a repetição pode sair.
    await sessao_db.execute(update(NfeEvento).values(reservado_ate=None))
    await sessao_db.commit()
    repetido = await pedir(texto)

    assert repetido.status_code == 200 and repetido.json()["aceito"] is True, repetido.text
    assert await gravados() == 1 and len(enviados) == 2
    primeiro, segundo = (etree.tostring(c.pedido_do_envio(corpo)) for corpo in enviados)
    assert primeiro == segundo
