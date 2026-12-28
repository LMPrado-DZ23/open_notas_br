"""Importação de serviço: a DPS que o tomador ou o intermediário emite (`tpEmit` 2 e 3), pela rota e com PostgreSQL real.

Anexo I v1.02, aba "RN DPS_NFS-e 1.02": E0027 a E0031 (linhas 171 a 173), prestador no exterior (210 a 245), emitente sem
nome nem endereço (269 a 283 e 339 a 353), NBS (381), comércio exterior (386), documento de referência (441) e ISSQN
tributável e retido por quem emite (529, 560 e 561).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from app.core.fiscal import hoje_em_brasilia
from app.danfse.parser import parse_danfse
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import Invoice
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.constants import VersaoLeiaute
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import select

from tests.contrato_v2_nfse_comum import CNPJ, MUNICIPIO, corpo
from tests.contrato_v2_transportes_comum import contar
from tests.exportacao_comum import baixar, manifesto, pedir, processar
from tests.test_contrato_v2_nfse_conteudo import (
    BASE,
    dps_enviadas,
    emitir,
    ler,
    normal,
    pronto,
    sefin,
    substituir,
    substituta,
    tags,
    tenant,
)
from tests.test_danfe import texto_do_pdf
from tests.test_integracoes import cabecalho
from tests.test_nfse_leiaute_102 import _erros, _schema

__all__ = ["normal", "pronto", "sefin", "tenant"]

ESTRANGEIRO = {
    "NIF": "US-123",
    "xNome": "Acme & Söhne <Inc>",
    "end": {
        "endExt": {
            "cPais": "US",
            "cEndPost": "10001",
            "xCidade": "New York",
            "xEstProvReg": "NY",
        },
        "xLgr": "Main St",
        "nro": "1",
        "xBairro": "Downtown",
    },
    "fone": "12125550100",
    "email": "contato@acme.example",
}
COMEX = {
    "mdPrestacao": "1",
    "vincPrest": "0",
    "tpMoeda": "220",
    "mecAFComexP": "01",
    "mecAFComexT": "01",
    "movTempBens": "1",
    "mdic": "0",
}
CLIENTE = {
    "CNPJ": "11444777000161",
    "xNome": "Cliente Ltda",
    "end": {
        "endNac": {"cMun": MUNICIPIO, "CEP": "01001000"},
        "xLgr": "Rua A",
        "nro": "1",
        "xBairro": "Centro",
    },
}


def _campos(tp_emit: str = "2", **trocas: Any) -> dict[str, Any]:
    return {
        "emitente__IM": "5566",
        "documento__tpEmit": tp_emit,
        "documento__cMotivoEmisTI": "1",
        "documento__prest": {**ESTRANGEIRO},
        "documento__toma": None if tp_emit == "2" else CLIENTE,
        "documento__serv__comExt": COMEX,
        "documento__serv__infoCompl": {"docRef": "INVOICE 42"},
        "documento__valores__trib__tribMun": {
            "tribISSQN": "1",
            "tpRetISSQN": tp_emit,
            "pAliq_ppm": 20000,
        },
        **trocas,
    }


def importacao(tp_emit: str = "2", **trocas: Any) -> dict[str, Any]:
    return corpo(**_campos(tp_emit, **trocas))


def _dentro(folhas: dict[str, str], grupo: str) -> dict[str, str]:
    return {
        tag.removeprefix(f"{grupo}/"): valor
        for tag, valor in folhas.items()
        if tag.startswith(f"{grupo}/")
    }


@pytest.mark.parametrize("tp_emit", ["2", "3"])
async def test_quem_importa_emite_a_dps(tp_emit, cliente, normal, sefin, sessao_db) -> None:
    pedido = importacao(tp_emit)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []
    folhas = tags(dps)
    assert (folhas["tpEmit"], folhas["cMotivoEmisTI"]) == (tp_emit, "1")
    assert _dentro(folhas, "prest") == {
        "NIF": "US-123",
        "xNome": ESTRANGEIRO["xNome"],
        "end/endExt/cPais": "US",
        "end/endExt/cEndPost": "10001",
        "end/endExt/xCidade": "New York",
        "end/endExt/xEstProvReg": "NY",
        "end/xLgr": "Main St",
        "end/nro": "1",
        "end/xBairro": "Downtown",
        "fone": "12125550100",
        "email": "contato@acme.example",
        # O prestador do exterior não está no Simples (E0160, linha 247) nem tem regime especial (E0179, linha 258).
        "regTrib/opSimpNac": "1",
        "regTrib/regEspTrib": "0",
    }
    # Quem emite vai só com a inscrição: sem nome (E0225 e E0295) nem endereço (E0236 e E0291).
    quem_emite = "toma" if tp_emit == "2" else "interm"
    assert _dentro(folhas, quem_emite) == {"CNPJ": CNPJ, "IM": "5566"}
    # O `Id` da DPS e a chave da nota levam a inscrição de quem emite (linhas 7 e 157).
    assert f'Id="DPS{MUNICIPIO}2{CNPJ}'.encode() in dps
    assert CNPJ in resposta.json()["chave"]
    if tp_emit == "2":
        assert await sessao_db.scalar(select(Invoice.tomador_documento)) == CNPJ

    xml = await ler(cliente, normal, f"{pedido['referencia']}/xml")
    impresso = parse_danfse(xml.content)
    assert (impresso.prestador.documento, impresso.prestador.nome) == (
        "US-123",
        ESTRANGEIRO["xNome"],
    )
    assert (impresso.prestador.municipio, impresso.prestador.cep) == ("New York", "10001")
    emitente = impresso.tomador if tp_emit == "2" else impresso.intermediario
    assert (emitente.documento, emitente.nome) == (CNPJ, "Emitente simulado")
    if tp_emit == "3":
        assert impresso.tomador.documento == CLIENTE["CNPJ"]
    pdf = await ler(cliente, normal, f"{pedido['referencia']}/pdf")
    assert pdf.status_code == 200
    # A UF do cabeçalho é a do município emissor, e não a do prestador, que é do exterior.
    assert "Município: São Paulo / SP" in " ".join(texto_do_pdf(pdf.content).split())

    repetido = await emitir(cliente, normal, pedido)
    assert repetido.status_code == 200 and repetido.json()["chave"] == resposta.json()["chave"]
    assert len(dps_enviadas(sefin)) == 1


async def test_prestador_sem_nif_com_o_motivo(cliente, normal, sefin) -> None:
    prest = {**ESTRANGEIRO, "cNaoNIF": "2"}
    del prest["NIF"]
    fora_do_pais = {"cPaisPrestacao": "US"}
    pedido = importacao(documento__prest=prest, documento__serv__locPrest=fora_do_pais)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    folhas = tags(dps_enviadas(sefin)[0])
    assert folhas["prest/cNaoNIF"] == "2" and folhas["serv/locPrest/cPaisPrestacao"] == "US"


def _prest(**trocas: Any) -> dict[str, Any]:
    return {**ESTRANGEIRO, **trocas}


NO_BRASIL = {
    "endNac": {"cMun": MUNICIPIO, "CEP": "01001000"},
    "xLgr": "Rua A",
    "nro": "1",
    "xBairro": "Centro",
}
SEM_ALIQUOTA = {"tribISSQN": "1", "tpRetISSQN": "1"}


@pytest.mark.parametrize(
    ("tp_emit", "trocas", "regra", "tag"),
    [
        ("1", {}, "E0112", "prest"),
        ("1", {"documento__prest": None}, "E0029", "cMotivoEmisTI"),
        ("2", {"documento__cMotivoEmisTI": None}, "E0031", "cMotivoEmisTI"),
        ("2", {"documento__cMotivoEmisTI": "3"}, "E0031", "cMotivoEmisTI"),
        ("2", {"documento__prest": None}, "E0129", "prest"),
        (
            "2",
            {"documento__prest": {**_prest(cNaoNIF="0"), "NIF": None}},
            "E0115",
            "prest.cNaoNIF",
        ),
        ("2", {"documento__prest": _prest(end=NO_BRASIL)}, "E0142", "prest.end"),
        (
            "2",
            {
                "documento__prest": _prest(
                    end={
                        **ESTRANGEIRO["end"],
                        "endExt": {**ESTRANGEIRO["end"]["endExt"], "cPais": "BR"},
                    }
                )
            },
            "E0146",
            "prest.end.cPais",
        ),
        (
            "2",
            {
                "documento__prest": _prest(
                    end={
                        **ESTRANGEIRO["end"],
                        "endExt": {**ESTRANGEIRO["end"]["endExt"], "cPais": "ZZ"},
                    }
                )
            },
            "E0146",
            "prest.end.cPais",
        ),
        ("2", {"documento__prest": _prest(email="sem-arroba")}, "E0148", "prest.email"),
        ("2", {"documento__toma": CLIENTE}, "E0225", "toma"),
        ("3", {"documento__interm": CLIENTE}, "E0295", "interm"),
        ("2", {"documento__serv__cServ__cNBS": None}, "E0320", "cNBS"),
        ("2", {"documento__serv__comExt": None}, "E0331", "comExt"),
        ("2", {"documento__serv__infoCompl": None}, "E0420", "docRef"),
        ("2", {"documento__serv__infoCompl": {"xInfComp": "x"}}, "E0420", "docRef"),
        (
            "2",
            {"documento__valores__trib__tribMun": {"tribISSQN": "2", "tpRetISSQN": "1"}},
            "E0531",
            "tribISSQN",
        ),
        ("2", {"documento__valores__trib__tribMun": SEM_ALIQUOTA}, "E0650", "tpRetISSQN"),
        ("3", {"documento__valores__trib__tribMun": SEM_ALIQUOTA}, "E0652", "tpRetISSQN"),
        ("2", {"emitente__CNPJ": "11222333000182"}, "E0188", "emitente.CNPJ"),
        ("3", {"emitente__CNPJ": "11222333000182"}, "E0248", "emitente.CNPJ"),
        (
            "2",
            {
                "documento__valores__trib__tribMun": {
                    "tribISSQN": "1",
                    "tpRetISSQN": "2",
                    "pAliq_ppm": 60000,
                }
            },
            "E0595",
            "pAliq",
        ),
    ],
)
async def test_regra_da_importacao_recusa_antes_do_envio(
    tp_emit, trocas, regra, tag, cliente, normal, sefin
) -> None:
    resposta = await emitir(cliente, normal, importacao(tp_emit, **trocas))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE", resposta.text
    detalhe = resposta.json()["detalhes"][0]
    assert (detalhe["regra"], detalhe["tag"]) == (regra, tag)
    assert not dps_enviadas(sefin)
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0


@pytest.mark.parametrize(
    "prest",
    [
        {},
        {**ESTRANGEIRO, "cNaoNIF": "1"},
        {**ESTRANGEIRO, "CNPJ": CNPJ},
        {**ESTRANGEIRO, "NIF": " "},
        {**ESTRANGEIRO, "xNome": None},
        {**ESTRANGEIRO, "xNome": "nul\x00"},
        {**ESTRANGEIRO, "end": None},
        "prest",
    ],
)
async def test_forma_invalida_do_prestador_e_422(prest, cliente, normal, sefin) -> None:
    pedido = importacao()
    pedido["documento"]["prest"] = prest
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 422, resposta.text
    assert not dps_enviadas(sefin) and await contar(Invoice) == 0


async def test_ajuste_do_comercio_exterior_vale_na_importacao(cliente, normal, sefin) -> None:
    """E0500, linha 521: com `tpEmit` 2 ou 3 o ajuste do comércio exterior vale na operação tributável."""
    ajuste = {"vAjusteBCIBSCBSComExt_cents": 100}
    resposta = await emitir(cliente, normal, importacao(documento__valores__vAjusteBC=ajuste))
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert tags(dps)["valores/vAjusteBC/vAjusteBCIBSCBSComExt"] == "1.00"
    assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []


async def test_importacao_se_substitui_cancela_e_exporta(cliente, normal, sefin) -> None:
    antiga = importacao()
    emitida = (await emitir(cliente, normal, antiga)).json()
    nova = substituta(**_campos(documento__serv__infoCompl={"docRef": "INVOICE 43"}))
    resposta = await substituir(cliente, normal, antiga["referencia"], nova)
    assert resposta.status_code == 201, resposta.text
    folhas = tags(dps_enviadas(sefin)[-1])
    assert folhas["subst/chSubstda"] == emitida["chave"]
    assert (folhas["tpEmit"], folhas["serv/infoCompl/docRef"]) == ("2", "INVOICE 43")
    velha = (await ler(cliente, normal, antiga["referencia"])).json()
    assert velha["estado"] == "cancelado"
    evento = await ler(
        cliente, normal, f"{antiga['referencia']}/eventos/cancelamento_substituicao/1/xml"
    )
    assert f"<CNPJAutor>{CNPJ}</CNPJAutor>".encode() in evento.content

    ref = resposta.json()["referencia"]
    cancelada = await cliente.post(
        f"{BASE}/{ref}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "evento-0001",
            "dados": {"c_motivo": "1", "x_motivo": "Fatura do exterior lancada em dobro"},
        },
        headers=cabecalho(normal),
    )
    assert cancelada.status_code == 201, cancelada.text

    hoje = hoje_em_brasilia()
    pedida = await pedir(
        cliente,
        cabecalho(normal),
        inicio=f"{hoje - timedelta(days=1)}T00:00:00-03:00",
        fim=f"{hoje}T23:59:59-03:00",
    )
    assert pedida.status_code == 201, pedida.text
    await processar()
    arquivo, _, _ = await baixar(cliente, cabecalho(normal), pedida.json()["id"])
    itens = manifesto(arquivo)["itens"]
    documentos = {arquivo.read(item["arquivo"]) for item in itens if item["tipo"] == "documento"}
    assert documentos == {
        (await ler(cliente, normal, f"{r}/xml")).content for r in (antiga["referencia"], ref)
    }


async def test_queda_na_importacao_reconsulta_sem_reenviar(
    cliente, normal, sefin, monkeypatch
) -> None:
    aceitar = SefinMockAdapter.emitir

    def cair(dps: bytes) -> RespostaEmissao:
        aceitar(sefin, dps)
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

    def muda(_id_dps: str) -> str | None:
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "sem resposta")

    pedido = importacao("3")
    with monkeypatch.context() as queda:
        queda.setattr(sefin, "emitir", cair)
        queda.setattr(sefin, "consultar_dps", muda)
        caiu = await emitir(cliente, normal, pedido)
        assert caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    achada = await ler(cliente, normal, f"{pedido['referencia']}/reconsultar", "post")
    assert achada.json()["estado"] == "autorizado", achada.text
    assert len(dps_enviadas(sefin)) == 1


async def test_capacidade_de_importacao_disponivel(cliente, normal) -> None:
    resposta = await cliente.get("/v2/capacidades", headers=cabecalho(normal))
    (nacional,) = [m for m in resposta.json()["modelos"] if m["modelo"] == "nfse-nacional"]
    capacidade = nacional["conteudo_fiscal"]["importacao_de_servico"]
    assert capacidade["disponivel"] is True and "E0031" in capacidade["fonte"]
