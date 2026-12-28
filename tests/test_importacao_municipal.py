"""Importação em lote da NFS-e municipal (ABRASF 2.04) no `/v2`: mesma prévia, mesma fila, pelo transporte do município."""

from __future__ import annotations

from typing import Any

import pytest
from app.nfse.abrasf204.driver import ErroTransporteAbrasf

from tests.apoio_emissao_municipal import IBGE_FICTICIO
from tests.importacao_comum import (
    MUNICIPAL,
    confirmada,
    contar_documentos,
    linhas,
    nota,
    previa,
    recusadas,
    worker,
)
from tests.test_nfse_municipal_v2 import (
    INCIDENCIA,
    TransporteMunicipal,
    _estrito,
    gerar_ok,
    prestador,
    transporte,
)

__all__ = ["_estrito", "prestador", "transporte"]

DO_MUNICIPIO = {
    "base": MUNICIPAL,
    "emitente_municipio": IBGE_FICTICIO,
    "emitente_simples": "1",
    "emitente_simples_apuracao": "",
    "emitente_inscricao_municipal": "12345",
}


def municipal(**trocas: str) -> dict[str, str]:
    return nota(
        **{
            "municipio_prestacao": IBGE_FICTICIO,
            "municipio_incidencia": INCIDENCIA,
            "codigo_nbs": "115021000",
            **trocas,
        }
    )


async def test_previa_municipal_recusa_o_que_o_rps_nao_comporta(
    cliente, prestador, transporte: TransporteMunicipal
) -> None:
    saida = await previa(
        cliente,
        prestador,
        municipal(),
        municipal(municipio_incidencia=""),
        municipal(pis_cofins_cst="01"),
        municipal(informacoes_complementares="texto solto"),
        **DO_MUNICIPIO,
    )
    assert [linha["situacao"] for linha in saida["linhas"]] == ["valida"] + ["recusada"] * 3, saida
    assert [linha["erros"][0]["campo"] for linha in saida["linhas"][1:]] == [
        "municipio_incidencia",
        "pis_cofins_cst",
        "informacoes_complementares",
    ]
    assert transporte.envios == []


async def test_previa_municipal_com_municipio_sem_configuracao(cliente, prestador) -> None:
    opcoes_ = {**DO_MUNICIPIO, "emitente_municipio": "2304400"}
    saida = await previa(cliente, prestador, municipal(), **opcoes_)
    assert saida["linhas"][0]["situacao"] == "recusada"


async def test_municipal_emite_pelo_transporte_do_municipio(
    cliente, prestador, transporte: TransporteMunicipal
) -> None:
    uma = await confirmada(cliente, prestador, municipal(), **DO_MUNICIPIO)
    assert await worker(transporte) == 1
    (linha,) = await linhas(cliente, prestador, uma)
    assert (linha["situacao"], linha["documento"]["estado"]) == ("enviada", "autorizado")
    assert linha["documento"]["chave"] is None
    assert transporte.operacoes() == ["GerarNfse"]
    de_novo = await confirmada(
        cliente, prestador, municipal(referencia=linha["referencia"]), **DO_MUNICIPIO
    )
    assert de_novo["situacoes"] == {"na_fila": 1}
    assert await worker(transporte) == 1 and transporte.operacoes() == ["GerarNfse"]


FAULT = (
    b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
    b"<faultcode>s:Server</faultcode><faultstring>erro interno</faultstring></s:Fault></s:Body></s:Envelope>"
)


@pytest.mark.parametrize("resposta", [ErroTransporteAbrasf("queda"), FAULT], ids=["queda", "fault"])
async def test_municipio_sem_desfecho_fica_incerto_e_nao_repete(
    cliente, prestador, transporte: TransporteMunicipal, resposta: Any
) -> None:
    uma = await confirmada(cliente, prestador, municipal(), **DO_MUNICIPIO)
    transporte.respostas["GerarNfse"] = [resposta]
    assert await worker(transporte) == 1
    (linha,) = await linhas(cliente, prestador, uma)
    assert linha["situacao"] == "enviada"
    assert linha["documento"]["estado"] in ("situacao_incerta", "processando")
    assert await recusadas(cliente, prestador, uma) == []
    enviados = transporte.operacoes().count("GerarNfse")
    transporte.respostas["GerarNfse"] = [gerar_ok()]
    assert await worker(transporte) == 0
    assert transporte.operacoes().count("GerarNfse") == enviados == 1
    assert await contar_documentos() == 1
