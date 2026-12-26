"""Grupo H do CT-e OS conferido com o pedido e as tabelas versionadas (`app.cteos.grupo_h`).

Fontes: MOC CT-e 4.00, Anexo I, item 2.2 (H029, H058, H085 a H093, H117 a H120); NT CT-e 2025.001 v1.14b §15, p. 20
(lista de UF da H093). Cada regra tem um pedido recusado e o vizinho aceito, pela rota, com tenant sem certificado: a
recusa vem antes do certificado, do número e da rede, e o aceito para no certificado.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from app.core.fiscal import FUSO_BRASILIA
from app.cteos.gerador import validar_regras
from app.cteos.grupo_h import conferir_chave_do_bpe
from app.cteos.schemas import CTeOSIn
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from sqlalchemy import func, select

from tests.cteos_comum import EMISSAO, chave_bpe, pedido
from tests.nfe_comum import tenant_com_escopo

ROTA = "/v1/transportes/cte-os"
MOC = "MOC CT-e 4.00, Anexo I"
CPF = "11144477735"


def _com(parte: str, **mudar: Any) -> dict[str, Any]:
    """Pedido de exemplo com campos trocados em `parte` ("tomador", "tomador.endereco", "fim", ...)."""
    corpo = pedido()
    alvo = corpo
    for nome in parte.split("."):
        alvo = alvo[nome]
    alvo.update(mudar)
    return corpo


def _tomador_cpf(cpf: str) -> dict[str, Any]:
    corpo = pedido(ind_ie_tomador="9")
    corpo["tomador"].pop("cnpj")
    corpo["tomador"].pop("ie")
    corpo["tomador"]["cpf"] = cpf
    return corpo


def _ie(indicador: str, ie: str | None, uf: str = "GO") -> dict[str, Any]:
    municipio = {"GO": "5208707", "RS": "4314902", "RJ": "3304557", "PI": "2211001"}[uf]
    corpo = pedido(ind_ie_tomador=indicador)
    corpo["tomador"]["ie"] = ie
    corpo["tomador"]["endereco"].update(municipio_ibge=municipio, uf=uf)
    return corpo


def _bagagem(chave: str) -> dict[str, Any]:
    return pedido(
        tipo_servico="8",
        tomador=None,
        inicio=None,
        fim=None,
        tributos_federais=None,
        modal={"nro_reg_estadual": "1" * 25},
        documentos_referenciados=[{"chave_bpe": chave}],
    )


SP, GOIAS_SEM_MUNICIPIO, DF_SEM_MUNICIPIO = "3550308", "5299999", "5399999"
CASOS = {
    "676": (
        lambda: pedido(cfop="6102"),
        lambda: pedido(cfop="6949"),
        "cfop",
        f"{MOC}, H058",
    ),
    "712": (
        lambda: _com("emitente.endereco", municipio_ibge=SP),
        lambda: _com("emitente.endereco", municipio_ibge="5201405"),
        "emitente.endereco.municipio_ibge",
        f"{MOC}, H085",
    ),
    "713": (
        lambda: _com("emitente.endereco", municipio_ibge=GOIAS_SEM_MUNICIPIO),
        pedido,
        "emitente.endereco.municipio_ibge",
        f"{MOC}, H086",
    ),
    "444": (
        lambda: _com("tomador", cnpj="11222333000182"),
        lambda: _com("tomador", cnpj="11444777000161"),
        "tomador.cnpj",
        f"{MOC}, H087",
    ),
    "445": (
        lambda: _tomador_cpf("11144477736"),
        lambda: _tomador_cpf(CPF),
        "tomador.cpf",
        f"{MOC}, H088",
    ),
    "447": (
        lambda: _com("tomador.endereco", municipio_ibge=SP),
        lambda: _com("tomador.endereco", municipio_ibge=SP, uf="SP"),
        "tomador.endereco.municipio_ibge",
        f"{MOC}, H089",
    ),
    "536": (
        lambda: _com("tomador.endereco", municipio_ibge=GOIAS_SEM_MUNICIPIO),
        pedido,
        "tomador.endereco.municipio_ibge",
        f"{MOC}, H090",
    ),
    "481": (lambda: _ie("1", None), lambda: _ie("9", None), "tomador.ie", f"{MOC}, H091"),
    "481-isento": (lambda: _ie("1", "ISENTO"), lambda: _ie("1", "1"), "tomador.ie", f"{MOC}, H091"),
    "482": (
        lambda: _ie("2", "123", "RS"),
        lambda: _ie("2", "ISENTO", "RS"),
        "tomador.ie",
        f"{MOC}, H092",
    ),
    "482-sem-ie": (
        lambda: _ie("2", None, "RS"),
        lambda: _ie("9", "123"),
        "tomador.ie",
        f"{MOC}, H092",
    ),
    "617": (lambda: _ie("2", "ISENTO"), lambda: _ie("1", "123"), "tomador.ie", "§15, H093"),
    # RJ e PI só estão na lista da NT 2025.001, não na do MOC
    "617-rj": (
        lambda: _ie("2", "ISENTO", "RJ"),
        lambda: _ie("1", "1", "RJ"),
        "tomador.ie",
        "§15, H093",
    ),
    "617-pi": (
        lambda: _ie("2", "ISENTO", "PI"),
        lambda: _ie("1", "1", "PI"),
        "tomador.ie",
        "§15, H093",
    ),
    "456": (
        lambda: _com("inicio", municipio_ibge=SP),
        lambda: _com("inicio", municipio_ibge="5201405"),
        "inicio.municipio_ibge",
        f"{MOC}, H117",
    ),
    "541": (
        lambda: _com("inicio", municipio_ibge=GOIAS_SEM_MUNICIPIO),
        lambda: _com("inicio", municipio_ibge="9999999", municipio="EXTERIOR", uf="EX"),
        "inicio.municipio_ibge",
        f"{MOC}, H118",
    ),
    "414": (
        lambda: _com("fim", municipio_ibge=SP),
        lambda: _com("fim", municipio_ibge=SP, uf="SP"),
        "fim.municipio_ibge",
        f"{MOC}, H119",
    ),
    "542": (
        lambda: _com("fim", municipio_ibge=DF_SEM_MUNICIPIO),
        lambda: _com("fim", municipio_ibge="9999999", municipio="EXTERIOR", uf="EX"),
        "fim.municipio_ibge",
        f"{MOC}, H120",
    ),
    "891": (
        lambda: _bagagem(chave_bpe(modelo="62")),
        lambda: _bagagem(chave_bpe()),
        "documentos_referenciados[1].chave_bpe",
        f"{MOC}, H029",
    ),
}


@pytest.mark.parametrize("sufixo", ["", "/emitir"])
@pytest.mark.parametrize("caso", CASOS)
async def test_rota_recusa_a_regra_e_aceita_o_vizinho(
    cliente, sessao_db, transporte_falso, caso, sufixo
) -> None:
    async def rede(**_chamada: object) -> bytes:
        raise AssertionError("o pedido chegou ao transporte")

    transporte_falso["impl"] = rede
    recusado, aceito, campo, fonte = CASOS[caso]
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    resposta = await cliente.post(f"{ROTA}{sufixo}", json=recusado(), headers=cab)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE", resposta.text
    detalhes = resposta.json()["detalhes"]
    assert detalhes[0]["campo"] == campo, detalhes
    assert f"rejeição {caso.split('-')[0]}:" in detalhes[0]["regra"]
    assert fonte in detalhes[0]["regra"]
    for tabela in (FiscalDocument, NumeracaoIdentidade):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0
    resposta = await cliente.post(f"{ROTA}{sufixo}", json=aceito(), headers=cab)
    assert resposta.status_code == 422 and "rejeição" not in resposta.text, resposta.text
    assert "certificado" in resposta.text.lower()


@pytest.mark.parametrize("caso", CASOS)
def test_gerador_repete_a_regra(caso) -> None:
    recusado, aceito, _campo, fonte = CASOS[caso]
    with pytest.raises(ValueError, match=f"rejeição {caso.split('-')[0]}:") as exc:
        validar_regras(CTeOSIn(**recusado()).para_dominio(ambiente="2"))
    assert fonte in str(exc.value)
    validar_regras(CTeOSIn(**aceito()).para_dominio(ambiente="2"))


def test_todas_as_recusas_voltam_juntas() -> None:
    corpo = _com("tomador", cnpj="11222333000182", ie=None)
    corpo.update(cfop="6102")
    corpo["inicio"]["municipio_ibge"] = SP
    with pytest.raises(ValueError) as exc:
        validar_regras(CTeOSIn(**corpo).para_dominio(ambiente="2"))
    assert [r for r in ("676", "444", "481", "456") if f"rejeição {r}:" in str(exc.value)] == [
        "676",
        "444",
        "481",
        "456",
    ]


@pytest.mark.parametrize(
    ("mudar", "motivo"),
    [
        ({"c_uf": "99"}, "UF inválida"),
        ({"aamm": "1612"}, "ano antes de 2017"),
        ({"aamm": "2701"}, "maior que o atual"),
        ({"aamm": "2600"}, "mês inválido"),
        ({"aamm": "2613"}, "mês inválido"),
        ({"cnpj": "0" * 14}, "CNPJ zerado ou inválido"),
        ({"cnpj": "11222333000182"}, "CNPJ zerado ou inválido"),
        ({"numero": "0"}, "número zerado"),
        ({"tp_emis": "3"}, "tipo de emissão inválido"),
        ({"modelo": "55"}, "modelo diferente de 63"),
    ],
)
def test_891_diz_o_motivo(mudar, motivo) -> None:
    with pytest.raises(ValueError, match=f"rejeição 891: .*{motivo}"):
        conferir_chave_do_bpe(chave_bpe(**mudar), ate_o_ano=2026, emissao=EMISSAO)


@pytest.mark.parametrize(
    "mudar", [{"aamm": "1701"}, {"aamm": "2612"}, {"tp_emis": "2"}, {"c_uf": "43"}]
)
def test_891_aceita_os_limites(mudar) -> None:
    ano = 2000 + int(mudar.get("aamm", "2611")[:2])
    conferir_chave_do_bpe(
        chave_bpe(**mudar), ate_o_ano=2026, emissao=EMISSAO.replace(year=ano, month=7)
    )


def test_891_digito_errado_e_ano_da_emissao() -> None:
    chave = chave_bpe()
    with pytest.raises(ValueError, match="rejeição 891"):
        conferir_chave_do_bpe(
            chave[:-1] + str((int(chave[-1]) + 1) % 10), ate_o_ano=2026, emissao=EMISSAO
        )
    # O ano aceito vai até o maior entre o de hoje e o da emissão (a autorização nunca é antes dela).
    seguinte = datetime.now(FUSO_BRASILIA).year + 1
    corpo = _bagagem(chave_bpe(aamm=f"{seguinte % 100:02d}01"))
    with pytest.raises(ValueError, match="rejeição 891"):
        validar_regras(CTeOSIn(**corpo).para_dominio(ambiente="2"))
    corpo["data_emissao"] = f"{seguinte}-01-10T12:00:00-03:00"
    validar_regras(CTeOSIn(**corpo).para_dominio(ambiente="2"))
