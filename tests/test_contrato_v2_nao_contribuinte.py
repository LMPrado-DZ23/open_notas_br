"""Operação com não contribuinte (`indIEDest` 9) na NF-e: E16a-40 (696) e N12a-70 (600), as duas obrigatórias.

Fonte: MOC 7.0, Anexo I, p. 86 (E16a-40, da NT 2019.001); NT 2024.003 v1.10, p. 9 e 10 (N12a-70 com as exceções 1 a 5).
A exceção 4 é a critério da UF: a nota passa com aviso. A 3 (emissão anterior a 01/07/2016) não se alcança no leiaute 4.00.
"""

from __future__ import annotations

import pytest
from app.contrato_v2.avisos import avisos_do_pedido
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import ErroDeCliente

from tests.contrato_v2_comum import item, pedido

E16A_40 = "MOC 7.0, Anexo I, E16a-40 (696)"
N12A_70 = "MOC 7.0, Anexo I, N12a-70 (600; NT 2024.003 v1.10)"
CONTRIBUINTE = {"indIEDest": "1", "IE": "1098765432"}


def _corpo(
    *,
    crt: str = "1",
    csosn: str = "102",
    cfop: str = "5102",
    icms: dict | None = None,
    destinatario: dict | None = None,
    **extra,
) -> dict:
    grupo = {"orig": "0", "CSOSN": csosn, **(icms or {})}
    corpo = pedido(itens=[item(CFOP=cfop, ICMS=grupo)], **extra)
    corpo["emitente"]["crt"] = crt
    corpo["destinatario"].update(destinatario or {})
    return corpo


def _regras(modelo: str = "55", **campos) -> list[str]:
    """As regras citadas na recusa do pedido (vazio = aceito)."""
    try:
        converter(PedidoV2In.model_validate(_corpo(**campos)), modelo_codigo=modelo)
    except ErroDeCliente as exc:
        return [str(d.get("regra", "")) for d in exc.extras["detalhes"]]
    return []


def _entrada(**campos) -> list[str]:
    return _regras(tpNF="0", cfop="1102", csosn="900", **campos)


def test_saida_a_nao_contribuinte_sem_consumidor_final_e_recusada_696():
    assert _regras(indFinal="0") == [E16A_40]


@pytest.mark.parametrize(
    "campos",
    [
        {},
        {"indFinal": "0", "destinatario": CONTRIBUINTE},
        {"indFinal": "0", "destinatario": {"indIEDest": "2"}},
        {"indFinal": "0", "tpNF": "0", "cfop": "1102"},
    ],
    ids=["consumidor-final", "contribuinte", "isento", "entrada"],
)
def test_696_so_alcanca_a_saida_a_nao_contribuinte(campos):
    assert _regras(**campos) == []


def test_696_nao_alcanca_a_operacao_com_exterior():
    assert E16A_40 not in _regras(indFinal="0", idDest="3", cfop="7102", csosn="300")


CREDITO = {"pCredSN_ppm": 25000, "vCredICMSSN_cents": 250}
ST = {"modBCST": "4", "pMVAST_ppm": 0, "vBCST_cents": 0, "pICMSST_ppm": 0, "vICMSST_cents": 0}
#: CSOSN fora da lista da N12a-70, com os campos que o grupo de cada um exige no leiaute.
FORA_DA_LISTA = {"101": CREDITO, "201": {**ST, **CREDITO}, "202": ST, "203": ST, "900": {}}


@pytest.mark.parametrize("csosn", FORA_DA_LISTA)
def test_csosn_fora_da_lista_a_nao_contribuinte_e_recusado_600(csosn):
    assert _regras(csosn=csosn, icms=FORA_DA_LISTA[csosn]) == [N12A_70]


@pytest.mark.parametrize("csosn", ["102", "103", "300", "400"])
def test_csosn_da_lista_a_nao_contribuinte_e_aceito(csosn):
    assert _regras(csosn=csosn) == []


def test_csosn_500_a_nao_contribuinte_esta_na_lista():
    """O 500 pede o grupo do ST retido, que este item não leva; só a 600 não pode aparecer."""
    assert N12A_70 not in _regras(csosn="500")


def test_600_cita_o_item_o_csosn_e_os_aceitos():
    with pytest.raises(ErroDeCliente) as exc:
        converter(PedidoV2In.model_validate(_corpo(csosn="900")), modelo_codigo="55")
    assert exc.value.extras["detalhes"] == [
        {
            "item": 1,
            "tag": "CSOSN",
            "regra": N12A_70,
            "esperado": ["102", "103", "300", "400", "500"],
            "recebido": "900",
        }
    ]


def test_600_nao_alcanca_o_destinatario_contribuinte():
    assert _regras(csosn="900", destinatario=CONTRIBUINTE) == []


def test_600_excecao_1_entrada():
    assert _entrada() == []


@pytest.mark.parametrize("cfop", ["5915", "5916", "5912", "5913"])
def test_600_excecao_2_conserto_e_demonstracao(cfop):
    assert _regras(csosn="900", cfop=cfop) == []


@pytest.mark.parametrize("cfop", ["6915", "6916"])
def test_600_excecao_2_conserto_interestadual(cfop):
    interestadual = {"uf": "SP", "municipio": "Sao Paulo", "codigo_municipio": "3550308"}
    assert _regras(csosn="900", cfop=cfop, destinatario=interestadual, idDest="2") == []


@pytest.mark.parametrize("cfop", ["5910", "5914", "5917"])
def test_600_cfop_vizinho_nao_e_excecao(cfop):
    assert _regras(csosn="900", cfop=cfop) == [N12A_70]


def test_600_excecao_5_mei_no_cfop_5551():
    assert _regras(crt="4", csosn="900", cfop="5551") == []


def test_600_excecao_5_e_so_do_mei():
    assert _regras(crt="1", csosn="900", cfop="5551") == [N12A_70]


def _avisos(**campos) -> list[tuple[str, int | None, str]]:
    avisos = avisos_do_pedido(PedidoV2In.model_validate(_corpo(**campos)))
    return [(a.codigo, a.item, a.fonte) for a in avisos if a.codigo == "CSOSN_900_DO_MEI"]


def test_600_excecao_4_a_criterio_da_uf_passa_com_aviso():
    campos = {"crt": "4", "csosn": "900", "cfop": "5904"}
    assert _regras(**campos) == []
    assert _avisos(**campos) == [("CSOSN_900_DO_MEI", 1, f"{N12A_70}, exceção 4")]


@pytest.mark.parametrize(
    "campos",
    [
        {"crt": "4", "csosn": "102", "cfop": "5904"},
        {"crt": "4", "csosn": "900", "cfop": "5904", "destinatario": CONTRIBUINTE},
        {"crt": "4", "csosn": "900", "cfop": "5904", "tpNF": "0"},
        {"crt": "1", "csosn": "900", "cfop": "5904"},
        {"crt": "4", "csosn": "900", "cfop": "5551"},
    ],
    ids=["outro-csosn", "contribuinte", "entrada", "simples-sem-mei", "excecao-5"],
)
def test_aviso_da_excecao_4_so_no_caso_dela(campos):
    assert _avisos(**campos) == []


def test_crt_1_no_cfop_5904_continua_recusado():
    assert _regras(crt="1", csosn="900", cfop="5904") == [N12A_70]


def test_nfce_nao_recebe_as_regras_da_nfe():
    """E16a-40 e N12a-70 são do modelo 55; a NFC-e tem as dela (716 e N12a-20)."""
    citadas = _regras(
        "65",
        csosn="900",
        indFinal="0",
        nfce={
            "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
            "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        },
    )
    assert E16A_40 not in citadas and N12A_70 not in citadas
