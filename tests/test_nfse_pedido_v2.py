"""Tradução e conferência do pedido v2 da NFS-e (`app/nfse/pedido_v2.py`) e leitura do apurado, sem banco nem rede."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from app.contrato_v2.nfse import ConteudoNfseV2In, PedidoNfseV2In
from app.contrato_v2.prova import apurado_pela_autoridade_nfse
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import AmbienteFiscal
from app.nfse import pedido_v2
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import dps_para_bytes
from app.nfse.leiaute import versao_para_emissao
from app.nfse.servico import ErroDeEmissao, entrada_da_dps
from lxml import etree

from tests.contrato_v2_nfse_comum import MUNICIPIO, corpo

AGORA = datetime(2026, 12, 19, 12, 0, tzinfo=FUSO_BR)
PIS = {
    "CST": "01",
    "vBCPisCofins_cents": 10050,
    "pAliqPis_ppm": 6500,
    "pAliqCofins_ppm": 30000,
    "vPis_cents": 65,
    "vCofins_cents": 302,
}


def _config(**campos: Any) -> Any:
    base = {
        "ambiente": AmbienteFiscal.HOMOLOGACAO,
        "municipio_ibge": MUNICIPIO,
        "serie_dps": "7",
        "simples_nacional": False,
        "optante_mei": False,
        "regime_inicio": date(2020, 1, 1),
        "regimes_anteriores": None,
    }
    return SimpleNamespace(**{**base, **campos})


def _pedido(**trocas: Any) -> PedidoNfseV2In:
    base = {"documento__dCompet": "2026-12-19", **trocas}
    return PedidoNfseV2In.model_validate(corpo(**base))


def _conferir(config: Any = None, **trocas: Any) -> None:
    pedido_v2.conferir(
        _pedido(**trocas), config or _config(), agora=AGORA, versao=VersaoLeiaute.V1_02
    )


def test_onb_011_centavos_e_ppm_viram_reais_e_percentual_exatos() -> None:
    pedido = _pedido(
        documento__valores__vServPrest__vServ_cents=10**15 - 1,
        documento__valores__trib__tribMun={"tribISSQN": "1", "tpRetISSQN": "1", "pAliq_ppm": 29300},
    )
    entrada = pedido_v2.montar(
        pedido, _config(), numero_dps=42, enviada_em=AGORA, versao_leiaute=VersaoLeiaute.V1_02
    )
    assert entrada.valor == Decimal("9999999999999.99")
    assert entrada.tributacao.p_aliq == Decimal("2.93")
    assert entrada.tributacao.p_tot_trib_fed == Decimal("13.45")
    assert (entrada.serie, entrada.n_dps, entrada.dh_emi) == (7, 42, AGORA)


def test_onb_031_dps_do_v2_nao_sai_no_nome_de_outro_prestador() -> None:
    """Última barreira antes da assinatura: a configuração pode ter mudado depois que o pedido foi gravado."""
    conteudo = _pedido()
    gravado = conteudo.model_dump(mode="json", include=set(ConteudoNfseV2In.model_fields))
    fatura = SimpleNamespace(payload={pedido_v2.CHAVE: gravado})
    montar = partial(
        entrada_da_dps,
        fatura,
        _config(),
        numero_dps=1,
        settings=None,
        agora=AGORA,
        versao_leiaute=VersaoLeiaute.V1_02,
        d_compet=conteudo.documento.dCompet,
        regime=None,
    )
    assert montar(prestador_cnpj=conteudo.emitente.CNPJ).n_dps == 1
    with pytest.raises(ErroDeEmissao, match=r"emitente\.CNPJ não é o prestador"):
        montar(prestador_cnpj="11444777000161")


def test_campos_da_fatura_sao_os_do_pedido() -> None:
    campos = pedido_v2.campos_da_fatura(
        _pedido(documento__toma={"CPF": "11144477735", "xNome": "N" * 250})
    )
    assert campos["tomador_nome"] == "N" * 200 and campos["tomador_documento"] == "11144477735"
    sem_tomador = pedido_v2.campos_da_fatura(_pedido(documento__toma=None))
    assert (sem_tomador["tomador_nome"], sem_tomador["tomador_documento"]) == (None, None)
    assert pedido_v2.do_payload(None) is None and pedido_v2.do_payload({"valor": "1"}) is None


def test_emissao_no_horario_de_brasilia() -> None:
    em_utc = _pedido(dhEmi="2026-12-19T01:30:00Z")
    assert pedido_v2.emissao_em(em_utc, AGORA).isoformat() == "2026-12-18T22:30:00-03:00"
    assert pedido_v2.emissao_em(_pedido(), AGORA) == AGORA


def test_e0008_so_no_futuro() -> None:
    _conferir(dhEmi=AGORA.isoformat())
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(dhEmi=(AGORA + timedelta(seconds=1)).isoformat())
    assert recusa.value.extras["detalhes"][0]["regra"] == "E0008"


def test_onb_013_pis_e_cofins_conferidos_sem_inventar_o_arredondamento() -> None:
    """100,50 x 0,65% = 0,65325 e 100,50 x 3% = 3,015.

    As linhas 585 e 586 não dizem o arredondamento: no empate (3,015) valem 3,01 e 3,02; fora dele, só o mais próximo.
    """
    _conferir(documento__valores__trib__tribFed={"piscofins": PIS})
    _conferir(documento__valores__trib__tribFed={"piscofins": {**PIS, "vCofins_cents": 301}})
    sem_aliquota = {"CST": "01", "vPis_cents": 1, "vCofins_cents": 1}
    _conferir(documento__valores__trib__tribFed={"piscofins": sem_aliquota})
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(
            documento__valores__trib__tribFed={
                "piscofins": {**PIS, "vPis_cents": 66, "vCofins_cents": 303}
            }
        )
    assert recusa.value.extras["detalhes"] == [
        {"regra": "E0694", "tag": "vPis", "esperado": 65, "recebido": 66},
        {"regra": "E0696", "tag": "vCofins", "esperado": 302, "recebido": 303},
    ]
    # Empate (3,015) com o valor ausente: recusa, sem quebrar a conta.
    sem_cofins = {campo: valor for campo, valor in PIS.items() if campo != "vCofins_cents"}
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento__valores__trib__tribFed={"piscofins": sem_cofins})
    assert recusa.value.extras["detalhes"] == [
        {"regra": "E0696", "tag": "vCofins", "esperado": 302, "recebido": None}
    ]
    sem_base = {campo: valor for campo, valor in PIS.items() if campo != "vBCPisCofins_cents"}
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento__valores__trib__tribFed={"piscofins": sem_base})
    assert [d["esperado"] for d in recusa.value.extras["detalhes"]] == [0, 0]
    # Sem base, o valor é zero com qualquer alíquota (até 99,99 %).
    alta = {"CST": "01", "pAliqPis_ppm": 600000, "vPis_cents": 0}
    _conferir(documento__valores__trib__tribFed={"piscofins": alta})


@pytest.mark.parametrize(
    ("pessoa", "campos", "regra"),
    [
        ("toma", {"CNPJ": "00000000000192"}, "E0188"),
        ("toma", {"CPF": "11144477736"}, "E0206"),
        ("interm", {"CNPJ": "00000000000192"}, "E0248"),
        ("interm", {"CPF": "11144477736"}, "E0266"),
        ("dest", {"CNPJ": "00000000000192"}, "E0911"),
        ("dest", {"CPF": "11144477736"}, "E0913"),
    ],
)
def test_digito_verificador_de_cada_pessoa(pessoa: str, campos: dict[str, str], regra: str) -> None:
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(**{f"documento__{pessoa}": {**campos, "xNome": "X"}})
    (detalhe,) = recusa.value.extras["detalhes"]
    assert detalhe == {"regra": regra, "tag": f"{pessoa}.{next(iter(campos))}"}


def test_regime_do_pedido_contra_o_do_cadastro() -> None:
    simples = {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}
    _conferir(_config(simples_nacional=True), emitente__regTrib=simples)
    with pytest.raises(ErroDeCliente, match="opSimpNac 3 e o cadastro do tenant diz 1"):
        _conferir(emitente__regTrib=simples)
    # Data que o cadastro não cobre: vale o que o cliente declara.
    _conferir(
        _config(regime_inicio=None), emitente__regTrib=simples, documento__dCompet="2026-11-30"
    )


def test_substituta_de_outro_municipio_e_recusada() -> None:
    with pytest.raises(ErroDeCliente, match="município emissor"):
        _conferir(_config(municipio_ibge="5208707"))


def _nfse(conteudo: str) -> str:
    return f'<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe>{conteudo}</infNFSe></NFSe>'


@pytest.mark.parametrize(
    ("xml", "esperado"),
    [
        (None, None),
        ("<outra/>", None),
        (_nfse("<nNFSe>1</nNFSe>"), None),
        (_nfse("<cLocIncid> </cLocIncid>"), None),
        (_nfse("<cLocIncid>3550308</cLocIncid>"), {"cLocIncid": "3550308"}),
        (
            _nfse(
                "<valores><vBC>1</vBC><vISSQN>0.29</vISSQN><pAliqAplic>2.93</pAliqAplic><vLiq>1,5</vLiq></valores>"
            ),
            {"vBC_cents": 100, "vISSQN_cents": 29, "pAliqAplic_ppm": 29300},
        ),
        (
            _nfse(
                "<IBSCBS><xLocalidadeIncid>São Paulo</xLocalidadeIncid><totCIBS><vTotNF>10.10</vTotNF></totCIBS></IBSCBS>"
            ),
            {"IBSCBS": {"xLocalidadeIncid": "São Paulo", "totCIBS": {"vTotNF_cents": 1010}}},
        ),
        # O que o emissor declarou na DPS não é apuração da autoridade.
        (
            _nfse("<DPS><infDPS><valores><vServ>9.00</vServ></valores></infDPS></DPS>"),
            None,
        ),
    ],
)
def test_onb_014_123_leitura_do_que_a_sefin_apurou(
    xml: str | None, esperado: dict[str, Any] | None
) -> None:
    assert apurado_pela_autoridade_nfse(xml) == esperado


def test_digito_verificador_do_emitente() -> None:
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(emitente__CNPJ="00000000000192")
    assert recusa.value.extras["detalhes"] == [{"regra": "E0080", "tag": "emitente.CNPJ"}]


def test_grupo_de_obra_fora_dos_subitens_de_obra() -> None:
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento__serv__obra={"cObra": "1"})
    assert recusa.value.codigo is CodigoErro.REGRA_LEIAUTE
    assert recusa.value.extras["detalhes"][0]["regra"] == "E0372"


@pytest.mark.parametrize(
    ("interm", "recusa"),
    [
        ({"CNPJ": "11444777000161"}, False),
        ({"CPF": "11144477735"}, False),
        ({"NIF": "US123", "end": None}, True),
    ],
)
def test_e0292_nome_do_intermediario_so_com_nif(interm: dict[str, Any], recusa: bool) -> None:
    """Linha 350 do Anexo I: o intermediário com CNPJ ou CPF pode vir sem `xNome` (no XSD ele é opcional)."""
    pessoa = {campo: valor for campo, valor in interm.items() if valor is not None}
    if not recusa:
        _conferir(documento__interm=pessoa)
        return
    with pytest.raises(ErroDeCliente, match="nome do intermediário"):
        _conferir(documento__interm=pessoa)


def test_reg_esp_trib_9_outros_e_regime_especial() -> None:
    """`TSRegEspTrib` tem o 9 (Outros); as regras do regime especial valem para ele (E0604, linha 568)."""
    outros = {"opSimpNac": "1", "regEspTrib": "9"}
    entrada = pedido_v2.montar(
        _pedido(emitente__regTrib=outros),
        _config(),
        numero_dps=1,
        enviada_em=AGORA,
        versao_leiaute=VersaoLeiaute.V1_02,
    )
    assert entrada.prestador.reg_esp_trib == "9"
    _conferir(emitente__regTrib=outros)
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(
            emitente__regTrib=outros,
            documento__valores__trib__tribMun={
                "tribISSQN": "1",
                "tpRetISSQN": "1",
                "pAliq_ppm": 20000,
            },
        )
    assert recusa.value.extras["detalhes"][0]["regra"] == "E0604"


@pytest.mark.parametrize(
    ("trocas", "tag"),
    [
        ({"documento__valores__trib__tribFed": {"piscofins": {**PIS, "CST": "10"}}}, "CST"),
        ({"documento__serv__infoCompl": {"xInfComp": "Fulano de Tal"}}, None),
        ({"documento__serv__infoCompl": {"xInfComp": "Fulano de Tal "}}, "xInfComp"),
        ({"documento__serv__infoCompl": {"xInfComp": " "}}, "xInfComp"),
    ],
)
def test_m5_dps_do_pedido_validada_no_xsd_antes_do_numero(
    trocas: dict[str, Any], tag: str | None
) -> None:
    """O que o XSD recusa não vira DPS numerada; a recusa diz a tag, nunca o valor."""
    if tag is None:
        _conferir(**trocas)
        return
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(**trocas)
    assert recusa.value.codigo is CodigoErro.REGRA_LEIAUTE
    detalhes = recusa.value.extras["detalhes"]
    assert {(d["regra"], d["tag"]) for d in detalhes} == {("XSD", tag)}
    assert "Fulano" not in str(detalhes)


def test_m6_dh_emi_antigo_nao_escolhe_leiaute_do_passado() -> None:
    """Produção em 23/12 com `dhEmi` de 30/11 (antes da NT 009): a estrutura é a de hoje, e nada do pedido some."""
    enviada = datetime(2026, 12, 23, 10, 0, tzinfo=FUSO_BR)
    versao = versao_para_emissao(
        AmbienteFiscal.PRODUCAO, enviada, preferencia_producao=VersaoLeiaute.V1_01
    )
    pedido = _pedido(
        dhEmi="2026-11-30T10:00:00-03:00",
        documento__dCompet="2026-11-30",
        documento__serv__cServ={
            "cTribNac": "010701",
            "cNBS": "101011100",
            "cIntContrib": "ABC123",
            "xDescServ": "Suporte",
        },
    )
    entrada = pedido_v2.montar(
        pedido,
        _config(ambiente=AmbienteFiscal.PRODUCAO),
        numero_dps=1,
        enviada_em=enviada,
        versao_leiaute=versao,
    )
    folhas = {
        etree.QName(no).localname: no.text
        for no in etree.fromstring(dps_para_bytes(entrada)).iter()
    }
    assert folhas["dhEmi"].startswith("2026-11-30T10:00:00")
    assert folhas["cIntContrib"] == "ABC123"
    assert "finNFSe" in folhas
