"""cClass 9000101 ("Ajuste de Valor Negativo"), comum a NF3e, NFCom, NFAg e NFGás: IT DFe 2027.001 v1.00, p. 3.

O que o item tem de ser e quando ele cabe é a rejeição 1093 da NT 2027.001 v1.00: NF3e e NFAg §§5.2 a 5.3.1 (pp. 8 e 9), NFCom §§8.2 a
8.3.1 (pp. 11 a 13) e NFGás §§7.2 a 7.3.1 (pp. 9 e 10). Com S a soma do `vProd` dos demais itens, A o `vProd` do ajuste e T o IBS mais a CBS
do `vTotDFe`: S < 0, A = -S e A <= T. A regra 365 tira A do `vTotDFe`. T é zero até 28/02/2027, e o item só cabe depois.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.rtc import tabelas
from scripts import extrair_tabelas_rtc as extrator

from tests.notas_fatura_comum import (
    AJUSTE,
    DEDUCAO,
    IBS_E_CBS,
    MODELOS,
    VPROD,
    devolver,
    documento_v2,
    emitir_v2,
    imposto,
    informar,
    itens,
    linha,
    pedido,
    prod,
    reais,
    total,
)
from tests.test_aviso_total_dfe import INCIDENCIA, VESPERA, _preparar
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture
async def cabecalho(cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str) -> Any:
    return await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)


def _com_ajuste(modelo: str, valor: int, quando: str = INCIDENCIA) -> dict[str, Any]:
    """O item do modelo, uma dedução que passa dele em `valor` e o ajuste que zera o `vProd`."""
    return pedido(
        modelo,
        quando,
        linha(modelo, VPROD[modelo] + valor, cclass=DEDUCAO[modelo]),
        linha(modelo, valor, cclass=AJUSTE),
        v_prod=0,
    )


@pytest.mark.parametrize("sobra", [0, 1, 300])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_o_ajuste_zera_o_vprod_e_sai_do_total(
    cliente, cabecalho, modelo: str, sobra: int
) -> None:
    corpo = _com_ajuste(modelo, IBS_E_CBS[modelo] - sobra)
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
    assert (total(raiz, "vProd"), total(raiz, "vNF")) == ("0.00", "0.00")
    assert total(raiz, "vTotDFe") == reais(sobra)
    ultimo = raiz.findall(".//{*}det")[-1]
    assert ultimo.findtext(".//{*}prod/{*}cClass") == AJUSTE
    assert (ultimo.find(".//{*}indSemCST") is None) is (modelo == "nfag")


@pytest.mark.parametrize("modelo", MODELOS)
async def test_o_ajuste_nao_passa_do_ibs_mais_a_cbs(cliente, cabecalho, modelo: str) -> None:
    corpo = _com_ajuste(modelo, IBS_E_CBS[modelo] + 1)
    recusada = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert _motivos(recusada) == ["não pode passar do IBS mais a CBS"]


@pytest.mark.parametrize("modelo", MODELOS)
async def test_o_ajuste_nao_cabe_antes_da_incidencia(cliente, cabecalho, modelo: str) -> None:
    recusada = await emitir_v2(cliente, modelo, cabecalho, _com_ajuste(modelo, 100, VESPERA))
    assert _motivos(recusada) == ["não pode passar do IBS mais a CBS"]
    assert "zero até 28/02/2027" in recusada.text


#: Trecho do motivo de cada condição da 1093.
MOTIVOS = (
    "só um item de ajuste",
    "CST 410 e cClassTrib 410999",
    "leva indSemCST",
    "não é devolução",
    "não leva valor líquido",
    "a quantidade é 1",
    "não leva valor de tributo",
    "dos demais itens é negativa",
    "tem de zerar a soma",
    "não pode passar do IBS mais a CBS",
)


def _motivos(resposta: Any) -> list[str]:
    """Os motivos da 1093 citados na recusa, sem repetir; os outros detalhes não contam."""
    assert resposta.status_code == 422, resposta.text
    regras = [d["regra"] for d in resposta.json()["detalhes"] if "1093" in d.get("regra", "")]
    return [m for m in MOTIVOS if any(m in r for r in regras)]


def _ajuste(modelo: str, corpo: dict[str, Any]) -> dict[str, Any]:
    return itens(modelo, corpo)[-1]


def _dois(modelo: str, corpo: dict[str, Any]) -> None:
    metade = _ajuste(modelo, corpo)
    prod(modelo, metade).update(vItem_dec="1.00", vProd_cents=100)
    itens(modelo, corpo).append(copy.deepcopy(metade))


def _outra_classificacao(modelo: str, corpo: dict[str, Any]) -> None:
    imposto(modelo, _ajuste(modelo, corpo))["IBSCBS"]["cClassTrib"] = "410001"


def _outro_cst(modelo: str, corpo: dict[str, Any]) -> None:
    imposto(modelo, _ajuste(modelo, corpo))["IBSCBS"]["CST"] = "400"


def _com_icms(modelo: str, corpo: dict[str, Any]) -> None:
    grupo = imposto(modelo, _ajuste(modelo, corpo))
    del grupo["indSemCST"]
    grupo |= {
        "nf3e": {"ICMS": {"CST": "41"}},
        "nfcom": {"ICMS40": {"CST": "41"}},
        "nfgas": {"orig": "0", "ICMS40": {"CST": "41"}},
    }[modelo]


def _devolvido(modelo: str, corpo: dict[str, Any]) -> None:
    devolver(modelo, _ajuste(modelo, corpo))


def _liquido(modelo: str, corpo: dict[str, Any]) -> None:
    dados = prod(modelo, _ajuste(modelo, corpo))
    dados |= {"vItemLiq_dec": dados["vItem_dec"], "vProdLiq_cents": dados["vProd_cents"]}


def _quantidade(modelo: str, corpo: dict[str, Any]) -> None:
    prod(modelo, _ajuste(modelo, corpo)).update(qFaturada_dec="2", vItem_dec="1.00")


def _com_tributo(modelo: str, corpo: dict[str, Any]) -> None:
    imposto(modelo, _ajuste(modelo, corpo))["PIS"] = {
        "CST": "01",
        "vBC_cents": 200,
        "pPIS_ppm": 10000,
        "vPIS_cents": 2,
    }


def _sem_deducao(modelo: str, corpo: dict[str, Any]) -> None:
    del itens(modelo, corpo)[-2]
    v_prod = VPROD[modelo] + 200
    informar(modelo, corpo, vProd_cents=v_prod, vNF_cents=v_prod)


def _soma_zero(modelo: str, corpo: dict[str, Any]) -> None:
    base = VPROD[modelo]
    prod(modelo, itens(modelo, corpo)[-2]).update(vItem_dec=reais(base), vProd_cents=base)
    informar(modelo, corpo, vProd_cents=200, vNF_cents=200)


def _maior_que_a_soma(modelo: str, corpo: dict[str, Any]) -> None:
    prod(modelo, _ajuste(modelo, corpo)).update(vItem_dec="2.01", vProd_cents=201)
    informar(modelo, corpo, vProd_cents=1, vNF_cents=1)


TODOS = MODELOS
CONDICOES = [
    (_dois, ["só um item de ajuste", "tem de zerar a soma"], TODOS),
    (_outra_classificacao, ["CST 410 e cClassTrib 410999"], TODOS),
    (_outro_cst, ["CST 410 e cClassTrib 410999"], TODOS),
    (_com_icms, ["leva indSemCST"], ("nf3e", "nfcom", "nfgas")),
    (_devolvido, ["não é devolução"], TODOS),
    (_liquido, ["não leva valor líquido"], ("nfag", "nfgas")),
    (_quantidade, ["a quantidade é 1"], TODOS),
    (_com_tributo, ["não leva valor de tributo"], TODOS),
    (_sem_deducao, ["dos demais itens é negativa"], TODOS),
    (_soma_zero, ["dos demais itens é negativa"], TODOS),
    (_maior_que_a_soma, ["tem de zerar a soma"], TODOS),
]


@pytest.mark.parametrize(
    ("modelo", "defeito", "motivos"),
    [
        pytest.param(modelo, defeito, motivos, id=f"{modelo}-{defeito.__name__.strip('_')}")
        for defeito, motivos, modelos in CONDICOES
        for modelo in modelos
    ],
)
async def test_rejeicao_1093_condicao_a_condicao(
    cliente, cabecalho, modelo: str, defeito: Any, motivos: list[str]
) -> None:
    corpo = _com_ajuste(modelo, 200)
    defeito(modelo, corpo)
    recusada = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert _motivos(recusada) == motivos


@pytest.mark.parametrize("modelo", ["nf3e"])
async def test_nf3e_ajuste_sem_ibscbs_e_recusado(cliente, cabecalho, modelo: str) -> None:
    """Na NF3e o grupo é opcional no pedido; nos outros modelos o ajuste sem ele também cai na 1093 ou no esquema."""
    corpo = _com_ajuste(modelo, 200)
    del _ajuste(modelo, corpo)["IBSCBS"]
    assert _motivos(await emitir_v2(cliente, modelo, cabecalho, corpo)) == [
        "CST 410 e cClassTrib 410999"
    ]


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas"])
def test_a_tabela_traz_o_codigo_sem_indicador_nenhum(modelo: str) -> None:
    dados = json.loads(extrator.ARQUIVO_VERSIONADO.read_text(encoding="utf-8"))
    achado = dados["cclass"][modelo]["9000101"]
    assert achado.pop("descricao") == "Ajuste de Valor Negativo"
    assert (achado.pop("grupo"), achado.pop("tipo_servico")) == ("900", "0")
    assert not any(achado.values())
    assert tabelas.CCLASS_AJUSTE == extrator.CCLASS_AJUSTE == "9000101"


def test_o_codigo_sai_do_informe_versionado(monkeypatch) -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f}
    caminho = extrator.CCLASS_AJUSTE_IT
    sha = hashlib.sha256(caminho.read_bytes()).hexdigest()
    assert manifesto[caminho.relative_to(RAIZ).as_posix()] == sha
    assert sha == extrator.SHA256_CCLASS_AJUSTE_IT
    monkeypatch.setattr(extrator, "SHA256_CCLASS_AJUSTE_IT", "0" * 64)
    with pytest.raises(extrator.ErroExtracao, match="sha256 diferente"):
        extrator._cclass_de_ajuste({"0100101": {"descricao": "x"}})
