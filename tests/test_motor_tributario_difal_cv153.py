"""DIFAL com o benefício de redução de base do destino (Convênio ICMS 153/2015), pela rota real.

O Convênio ICMS 236/2021 (cl. 2ª, §5º) manda considerar no DIFAL os benefícios de redução de base nos termos do
Convênio ICMS 153/2015, agora versionado (`sources/oficiais/motor-tributario-3-2026-12-14/`, sha256 no manifesto):

- cl. 1ª, §1º: a redução concedida na operação interna do destino entra no cálculo, sem prejuízo da alíquota
  interna. O benefício e o percentual são da lei da UF: o chamador informa `difal.reducao_base_destino`;
- cl. 1ª, §2º: a redução concedida na origem não diminui o devido ao destino; a base dessa diferença não está no
  convênio, então o DIFAL fica pendente com a fonte que falta;
- se a redução alcança o FCP do destino é lei da UF: com FCP maior que zero, pendente;
- na entrada de outra UF (contribuinte) o convênio não se aplica: pendente.
"""

from __future__ import annotations

import pytest
from app.tributario import regimes

from tests import nfe_conteudo_comum as c
from tests.test_motor_tributario_regimes import NS, _calcular, _emitir_v2, _item, _linhas, _valores

VENDA = {
    "regime": "lucro_real",
    "tributos": ["ICMS", "DIFAL"],
    "operacao": {"valor_produto": "1000.00"},
    "icms": {"origem": "0", "aliquota": "12"},
}


def _difal(**campos: str) -> dict:
    return {
        **VENDA,
        "difal": {
            "metodo": "base_unica",
            "aliquota_interna_destino": "18",
            "aliquota_fcp_destino": "0",
            **campos,
        },
    }


async def test_base_unica_com_reducao_do_destino(cliente, tenant_pronto) -> None:
    """ICMS de origem 1.000,00 x 12% = 120,00. Base única reduzida em 10%: 1.000,00 x 0,90 = 900,00; ICMS pela
    alíquota interna 900,00 x 18% = 162,00; DIFAL 162,00 - 120,00 = 42,00. O grupo ICMSUFDest leva a base
    reduzida, e o `/v2` com o XSD 4.00 aceitam."""
    corpo = await _calcular(cliente, tenant_pronto, _difal(reducao_base_destino="10"))
    assert _valores(corpo) == {"ICMS": "120.00", "DIFAL": "42.00", "FCP_UF_DESTINO": "0.00"}
    difal = _linhas(corpo)["DIFAL"]
    assert (difal["base"], difal["reducao_base"]) == ("900.00", "10.0000")
    assert "Convênio ICMS 153/2015, cl. 1ª, §1º" in difal["passos"][1]
    assert "1000.00 x (1 - 10%) = 900.00" in difal["passos"][1]
    assert {f["arquivo"]: f["sha256"] for f in difal["fontes"]}[
        regimes.CV153.arquivo
    ] == regimes.CV153.sha256
    assert corpo["grupos_nfe"]["ICMSUFDest"]["vBCUFDest_cents"] == 90000
    assert corpo["grupos_nfe"]["ICMSUFDest"]["vICMSUFDest_cents"] == 4200

    total = {
        "vBC_cents": 100000,
        "vICMS_cents": 12000,
        "vICMSUFDest_cents": 4200,
        "vICMSUFRemet_cents": 0,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 100000,
    }
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("6102", 100000, corpo["grupos_nfe"], **c.NT),
        total,
        destinatario=c.interestadual_difal()["destinatario"],
        idDest="2",
        indPres="2",
        indIntermed="0",
        pag={"detPag": [{"tPag": "17", "vPag_cents": 100000}]},
    )
    assert nfe.findtext(f".//{NS}ICMSUFDest/{NS}vBCUFDest") == "900.00"
    assert nfe.findtext(f".//{NS}ICMSUFDest/{NS}vICMSUFDest") == "42.00"


async def test_base_dupla_com_reducao_do_destino(cliente, tenant_pronto) -> None:
    """Base dupla: (1.000,00 - 120,00) / (1 - 18%) = 1.073,1707 -> 1.073,17; reduzida em 10%: 965,853 -> 965,85;
    x 18% = 173,853 -> 173,85; DIFAL 173,85 - 120,00 = 53,85."""
    corpo = await _calcular(
        cliente, tenant_pronto, _difal(metodo="base_dupla", reducao_base_destino="10")
    )
    assert _valores(corpo)["DIFAL"] == "53.85"
    assert _linhas(corpo)["DIFAL"]["base"] == "965.85"
    assert "1073.17 x (1 - 10%) = 965.85" in _linhas(corpo)["DIFAL"]["passos"][1]


async def test_sem_reducao_a_memoria_nao_cita_o_convenio_153(cliente, tenant_pronto) -> None:
    corpo = await _calcular(cliente, tenant_pronto, _difal())
    difal = _linhas(corpo)["DIFAL"]
    assert (difal["valor"], difal["reducao_base"]) == ("60.00", "0.0000")
    assert regimes.CV153.arquivo not in {f["arquivo"] for f in difal["fontes"]}
    assert "153/2015" not in difal["fundamento"]


async def test_reducao_que_deixa_o_destino_abaixo_da_origem_e_pendente(
    cliente, tenant_pronto
) -> None:
    """Redução de 50%: 500,00 x 18% = 90,00, abaixo dos 120,00 da origem: o DIFAL não é negativo."""
    corpo = await _calcular(cliente, tenant_pronto, _difal(reducao_base_destino="50"))
    assert _linhas(corpo)["DIFAL"]["motivo"] == "DIFAL_NEGATIVO"
    assert corpo["grupos_nfe"] is None


@pytest.mark.parametrize(
    ("pedido", "motivo", "trecho"),
    [
        (
            _difal(reducao_base_destino="10", aliquota_fcp_destino="2"),
            "DIFAL_REDUCAO_COM_FCP_DO_DESTINO_SEM_REGRA",
            "lei da UF de destino sobre a redução na base do FCP",
        ),
        (
            {**_difal(), "icms": {"origem": "0", "aliquota": "12", "reducao_base": "20"}},
            "DIFAL_COM_REDUCAO_NA_ORIGEM",
            "lei da UF de destino com a base do DIFAL quando a origem reduz a base",
        ),
    ],
)
async def test_sem_regra_no_convenio_fica_pendente(
    cliente, tenant_pronto, pedido, motivo, trecho
) -> None:
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    difal = _linhas(corpo)["DIFAL"]
    assert (difal["situacao"], difal["motivo"], difal["valor"]) == ("pendente", motivo, None)
    assert trecho in difal["fonte_faltante"]
    assert regimes.CV153.arquivo in {f["arquivo"] for f in difal["fontes"]}
    assert corpo["grupos_nfe"] is None


@pytest.mark.parametrize("regime", ["simples_nacional", "mei", "lucro_real"])
async def test_entrada_de_outra_uf_com_reducao_fica_pendente(
    cliente, tenant_pronto, regime
) -> None:
    """O Convênio 153/2015 é da venda a não contribuinte; na entrada do contribuinte a redução é lei da UF."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": regime,
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "0",
                "reducao_base_destino": "10",
            },
        },
    )
    difal = _linhas(corpo)["DIFAL"]
    assert difal["motivo"] == "DIFAL_ENTRADA_COM_REDUCAO_SEM_REGRA"
    assert difal["valor"] is None


@pytest.mark.parametrize("reducao", ["-1", "100", "10.12345"])
async def test_reducao_fora_do_contrato_e_422(cliente, tenant_pronto, reducao) -> None:
    resposta = await cliente.post(
        "/v1/tributario/regime/calcular",
        json=_difal(reducao_base_destino=reducao),
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text
