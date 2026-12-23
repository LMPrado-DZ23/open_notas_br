"""Modelo do pedido da NFS-e do contrato v2 (ONB-011, ONB-012 e ONB-120): nomes do leiaute, escalas e recusas de forma."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from app.contrato_v2.nfse import PedidoNfseV2In
from lxml import etree
from pydantic import ValidationError

from notasbr import schemas
from tests.contrato_v2_nfse_comum import corpo

XS = "{http://www.w3.org/2001/XMLSchema}"
SUFIXOS = ("_cents", "_ppm", "_dec")


def _tags_do_leiaute() -> set[str]:
    raiz = etree.parse(str(schemas.__path__[0] + "/nfse-1.02/tiposComplexos_v1.02.xsd")).getroot()
    return {e.get("name") for e in raiz.iter(XS + "element")}


def _campos(modelo: Any, vistos: set[Any]) -> set[str]:
    if modelo in vistos or not hasattr(modelo, "model_fields"):
        return set()
    vistos.add(modelo)
    nomes = set(modelo.model_fields)
    for campo in modelo.model_fields.values():
        for tipo in _modelos(campo.annotation):
            nomes |= _campos(tipo, vistos)
    return nomes


def _modelos(anotacao: Any) -> list[Any]:
    if hasattr(anotacao, "model_fields"):
        return [anotacao]
    return [m for arg in getattr(anotacao, "__args__", ()) for m in _modelos(arg)]


def test_onb_012_todo_campo_do_documento_e_tag_do_leiaute_com_sufixo_de_unidade() -> None:
    """ONB-012: nenhum nome inventado em `emitente` e `documento`."""
    tags = _tags_do_leiaute()
    vistos: set[Any] = set()
    for grupo in ("emitente", "documento"):
        for nome in _campos(PedidoNfseV2In.model_fields[grupo].annotation, vistos):
            tag = next((nome.removesuffix(s) for s in SUFIXOS if nome.endswith(s)), nome)
            assert tag in tags, nome


def test_onb_120_corpo_do_cliente_e_aceito_com_retencoes_e_ibscbs() -> None:
    pedido = PedidoNfseV2In.model_validate(
        corpo(
            documento__valores__trib__tribFed={
                "piscofins": {
                    "CST": "01",
                    "vBCPisCofins_cents": 15050,
                    "pAliqPis_ppm": 6500,
                    "pAliqCofins_ppm": 30000,
                    "vPis_cents": 98,
                    "vCofins_cents": 452,
                    "tpRetPisCofins": "0",
                },
                "vRetCP_cents": 1656,
                "vRetIRRF_cents": 226,
            },
            documento__IBSCBS={
                "indFinal": "1",
                "cIndOp": "100301",
                "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
            },
        )
    )
    trib = pedido.documento.valores.trib
    assert trib.tribFed is not None and trib.tribFed.vRetCP_cents == 1656
    assert pedido.documento.IBSCBS is not None
    assert pedido.documento.IBSCBS.valores.trib.cClassTrib == "000001"


@pytest.mark.parametrize(
    ("trocas", "campo"),
    [
        ({"documento__valores__trib__tribMun__pAliq_ppm": 20137}, "pAliq_ppm"),
        ({"documento__valores__trib__tribMun__pAliq_ppm": 0.05}, "pAliq_ppm"),
        ({"documento__valores__vServPrest__vServ_cents": 0}, "vServ_cents"),
        ({"documento__valores__vServPrest__vServ_cents": "150.50"}, "vServ_cents"),
        ({"documento__serv__cServ__cTribNac": None}, "cTribNac"),
        ({"documento__serv__locPrest": None}, "locPrest"),
        ({"documento__valores__trib__tribMun__tribISSQN": None}, "tribISSQN"),
        ({"documento__valores__trib__tribMun__tpRetISSQN": None}, "tpRetISSQN"),
        ({"emitente__regTrib": None}, "regTrib"),
        ({"emitente__regTrib__regEspTrib": None}, "regEspTrib"),
        ({"documento__dCompet": None}, "dCompet"),
        ({"documento__tpEmit": "2"}, "tpEmit"),
        ({"documento__serie": "1"}, "serie"),
    ],
)
def test_onb_011_120_forma_recusada_sem_completar_nem_arredondar(
    trocas: dict[str, Any], campo: str
) -> None:
    with pytest.raises(ValidationError) as recusa:
        PedidoNfseV2In.model_validate(corpo(**trocas))
    assert campo in {str(erro["loc"][-1]) for erro in recusa.value.errors()}


@pytest.mark.parametrize(
    ("trocas", "texto"),
    [
        ({"documento__toma__CNPJ": "11222333000181"}, "CNPJ, CPF, NIF, cNaoNIF"),
        ({"documento__toma__CPF": None}, "CNPJ, CPF, NIF, cNaoNIF"),
        ({"documento__serv__locPrest__cPaisPrestacao": "US"}, "cLocPrestacao, cPaisPrestacao"),
        ({"documento__valores__trib__totTrib__indTotTrib": "0"}, "indTotTrib"),
        ({"documento__valores__trib__totTrib": {}}, "indTotTrib"),
        (
            {
                "documento__toma__end": {
                    "xLgr": "Rua A",
                    "nro": "1",
                    "xBairro": "Centro",
                }
            },
            "endNac, endExt",
        ),
        (
            {
                "documento__valores__trib__tribMun__BM": {
                    "nBM": "1" * 14,
                    "vRedBCBM_cents": 1,
                    "pRedBCBM_ppm": 100,
                }
            },
            "não ambos",
        ),
    ],
)
def test_onb_120_escolhas_do_leiaute_sao_exclusivas(trocas: dict[str, Any], texto: str) -> None:
    with pytest.raises(ValidationError, match=texto):
        PedidoNfseV2In.model_validate(corpo(**trocas))


class _Leiaute:
    """Os tipos do XSD da DPS, para conferir os limites do modelo com a fonte."""

    def __init__(self) -> None:
        pasta = schemas.__path__[0] + "/nfse-1.02/"
        self.tipos: dict[str, Any] = {}
        for arquivo in ("tiposComplexos_v1.02.xsd", "tiposSimples_v1.02.xsd"):
            raiz = etree.parse(pasta + arquivo).getroot()
            self.tipos |= {no.get("name"): no for no in raiz if no.get("name")}

    def filho(self, pai: Any, tag: str) -> Any:
        tipo = self.tipos[pai.get("type")] if pai.get("type") else pai
        return next(no for no in tipo.iter(XS + "element") if no.get("name") == tag)

    def aceita(self, elemento: Any, texto: str) -> bool:
        tipo = elemento.get("type")
        no = self.tipos.get(tipo) if tipo else elemento.find(XS + "simpleType")
        while no is not None:
            restricao = no.find(XS + "restriction")
            padroes = [p.get("value") for p in restricao.iter(XS + "pattern")]
            if padroes and not any(re.fullmatch(p, texto) for p in padroes):
                return False
            for faceta, cabe in (
                ("minLength", lambda n: len(texto) >= n),
                ("maxLength", lambda n: len(texto) <= n),
                ("length", lambda n: len(texto) == n),
            ):
                achada = restricao.find(XS + faceta)
                if achada is not None and not cabe(int(achada.get("value"))):
                    return False
            no = self.tipos.get(restricao.get("base"))
        return True


def _limites(modelo: Any, pai: Any, leiaute: _Leiaute, caminho: str) -> Iterator[tuple[Any, ...]]:
    for nome, campo in modelo.model_fields.items():
        tag = next((nome.removesuffix(s) for s in SUFIXOS if nome.endswith(s)), nome)
        elemento = leiaute.filho(pai, tag)
        limites = {
            chave: valor
            for dado in campo.metadata
            # Limite numérico só no inteiro sem escala: o de `_cents` e `_ppm` não tem par no XSD.
            for chave in ("min_length", "max_length", *(("ge", "le") if nome == tag else ()))
            if (valor := getattr(dado, chave, None)) is not None
        }
        yield f"{caminho}.{nome}", elemento, limites, "list" in str(campo.annotation)
        for tipo in _modelos(campo.annotation):
            yield from _limites(tipo, elemento, leiaute, f"{caminho}.{nome}")


#: Limite mais estreito que o do XSD, e o motivo.
MAIS_ESTREITOS = {
    # `TSNum3Dig` aceita 0; a montagem do grupo da NT 009 (`app/nfse/dps.py`) já recusava quantidade zero antes do
    # `/v2`, e o pedido não pode aceitar o que a montagem recusa.
    "documento.IBSCBS.bensMoveis.qtdNCMBemMovel": {"ge": 1, "le": 999},
}


def test_onb_011_120_limites_de_tamanho_sao_os_do_xsd() -> None:
    leiaute = _Leiaute()
    inf = leiaute.tipos["TCInfDPS"]
    emitente = _modelos(PedidoNfseV2In.model_fields["emitente"].annotation)[0]
    documento = _modelos(PedidoNfseV2In.model_fields["documento"].annotation)[0]
    achados = [
        *_limites(emitente, leiaute.filho(inf, "prest"), leiaute, "emitente"),
        *_limites(documento, inf, leiaute, "documento"),
    ]
    diferentes = []
    conferidos = 0
    for caminho, elemento, limites, lista in achados:
        if not limites:
            continue
        conferidos += 1
        if caminho in MAIS_ESTREITOS:
            certo = limites == MAIS_ESTREITOS[caminho]
        elif lista:
            ocorrencias = (int(elemento.get("minOccurs", "1")), int(elemento.get("maxOccurs")))
            certo = (limites.get("min_length", 0), limites.get("max_length")) == ocorrencias
        elif "ge" in limites:
            menor, maior = limites["ge"], limites["le"]
            certo = [
                leiaute.aceita(elemento, str(valor))
                for valor in (menor - 1, menor, maior, maior + 1)
            ] == [False, True, True, False]
        else:
            menor, maior = limites["min_length"], limites["max_length"]
            certo = [
                leiaute.aceita(elemento, "1" * tamanho)
                for tamanho in (menor - 1, menor, maior, maior + 1)
            ] == [False, True, True, False]
        if not certo:
            diferentes.append((caminho, limites))
    assert diferentes == []
    assert conferidos > 60


def test_onb_010_120_o_modelo_guarda_cada_grupo_como_veio() -> None:
    """O conteúdo é gravado na fatura e relido na emissão: nenhum grupo some, muda ou ganha valor."""
    endereco = {"xLgr": "Rua A", "nro": "1", "xBairro": "Centro"}
    pedido = corpo(
        documento__toma__end={"endNac": {"cMun": "3550308", "CEP": "01001000"}, **endereco},
        documento__serv__atvEvento={
            "xNome": "Show",
            "dtIni": "2026-12-01",
            "dtFim": "2026-12-02",
            "end": {"CEP": "01001000", **endereco},
        },
        documento__valores__vAjusteBC={
            "documentos": {
                "docAjusteBC": [
                    {
                        "tpAjusteBC": "2",
                        "vTotDoc_cents": 100,
                        "vAjusteAplic_cents": 0,
                        "docOutro": {"nDoc": "1", "xDoc": "Recibo"},
                    }
                ]
            }
        },
        documento__IBSCBS={
            "imovel": {
                "cMun": "3550308",
                "gLocacao": {"pCopropriedade_ppm": 1000000, "vTotOper_cents": 15050},
                "gUnidImob": [{"cCIB": "12345678"}],
            },
            "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
        },
        documento__valores__trib__tribMun__BM={"nBM": "1" * 14, "pRedBCBM_ppm": 100000},
    )
    lido = PedidoNfseV2In.model_validate(pedido)
    for grupo in ("emitente", "documento"):
        guardado = getattr(lido, grupo).model_dump(mode="json", exclude_unset=True)
        assert guardado == pedido[grupo]
