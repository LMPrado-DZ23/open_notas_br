"""Importação de serviço: a DPS que o tomador ou o intermediário emite (`tpEmit` 2 e 3), pela rota e com PostgreSQL real.

Anexo I v1.02, aba "RN DPS_NFS-e 1.02": E0027 a E0031 (linhas 171 a 173), prestador no exterior (210 a 245), emitente sem
nome nem endereço (269 a 283 e 339 a 353), NBS (381), comércio exterior (386), documento de referência (441) e ISSQN
tributável e retido por quem emite (529, 560 e 561).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from app.core.fiscal import hoje_em_brasilia
from app.danfse.parser import parse_danfse
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.constants import VersaoLeiaute
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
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
from tests.test_nfse_filiais import FILIAL, _config
from tests.test_nfse_leiaute_102 import _erros, _schema
from tests.test_nfse_rede_livre import _vencer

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
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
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
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []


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


@pytest.mark.parametrize(
    ("da_original", "da_substituta"), [("2", "1"), ("3", "1"), ("1", "2"), ("2", "3")]
)
async def test_a_substituta_nao_muda_quem_emite(
    da_original, da_substituta, cliente, normal, sefin, sessao_db
) -> None:
    def campos(tp_emit: str) -> dict[str, Any]:
        return {} if tp_emit == "1" else _campos(tp_emit)

    antiga = corpo(**campos(da_original))
    assert (await emitir(cliente, normal, antiga)).status_code == 201
    numero = await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps))
    nova = substituta(**campos(da_substituta))
    recusada = await substituir(cliente, normal, antiga["referencia"], nova)
    assert recusada.status_code == 422, recusada.text
    assert (
        f"tpEmit {da_original} na substituída" in recusada.text
        and f"{da_substituta} na substituta" in recusada.text
    )
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == numero
    assert (await contar(Invoice), await contar(DocumentoV2)) == (1, 1)
    assert len(dps_enviadas(sefin)) == 1
    velha = await ler(cliente, normal, antiga["referencia"])
    assert velha.json()["estado"] == "autorizado"

    certa = substituta(**campos(da_original))
    assert (await substituir(cliente, normal, antiga["referencia"], certa)).status_code == 201


@pytest.mark.parametrize("tp_emit", ["2", "3"])
async def test_a_v1_nao_substitui_a_importacao(tp_emit, cliente, normal, sefin, sessao_db) -> None:
    """A `/v1` não tem `tpEmit`: a substituta sairia como serviço prestado por quem o comprou."""
    antiga = importacao(tp_emit)
    # A configuração casa com a nota: só quem emite muda, e nenhuma outra regra recusa no lugar da que se testa.
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            codigo_tributacao_nacional=antiga["documento"]["serv"]["cServ"]["cTribNac"],
            extra={"c_nbs": "115011000", "c_ind_op": "100301", "c_class_trib": "000001"},
        )
    )
    await sessao_db.commit()
    assert (await emitir(cliente, normal, antiga)).status_code == 201
    fatura = await sessao_db.scalar(select(Invoice.id))
    numero = await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps))
    recusada = await cliente.post(
        f"/v1/emissoes/{fatura}/substituicao",
        json={
            "codigo_cancelamento": "99",
            "motivo": "Valor do servico informado errado",
            "valor": "150.50",
            "descricao": "Consultoria",
        },
        headers={**cabecalho(normal), "Idempotency-Key": "v1-da-importacao"},
    )
    assert recusada.status_code == 422, recusada.text
    assert "/v2/nfse-nacional/documentos/{referencia}/substituicao" in recusada.text
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == numero
    assert await contar(Invoice) == 1 and len(dps_enviadas(sefin)) == 1
    velha = await ler(cliente, normal, antiga["referencia"])
    assert velha.json()["estado"] == "autorizado"


ME_EPP = {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}
MEI = {"opSimpNac": "2", "regEspTrib": "0"}


async def _regime_de_quem_emite(sessao_db, reg_trib: dict[str, str]) -> None:
    await sessao_db.execute(
        update(TenantFiscalConfig).values(simples_nacional=True, optante_mei=reg_trib is MEI)
    )
    await sessao_db.commit()


@pytest.mark.parametrize("tp_emit", ["2", "3"])
@pytest.mark.parametrize(
    ("reg_trib", "total", "na_dps"),
    [
        (ME_EPP, {"pTotTribSN_ppm": 60000}, {"pTotTribSN": "6.00"}),
        (MEI, {"indTotTrib": "0"}, {"indTotTrib": "0"}),
    ],
)
async def test_total_dos_tributos_segue_o_regime_de_quem_emite(
    reg_trib, total, na_dps, tp_emit, cliente, normal, sefin, sessao_db
) -> None:
    """E0710, E0712 e E0713 (linhas 602 a 605) falam do emitente da DPS, e não do prestador do exterior."""
    await _regime_de_quem_emite(sessao_db, reg_trib)
    pedido = importacao(
        tp_emit, emitente__regTrib=reg_trib, documento__valores__trib__totTrib=total
    )
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    folhas = tags(dps)
    assert _dentro(folhas, "valores/trib/totTrib") == na_dps
    assert folhas["prest/regTrib/opSimpNac"] == "1"
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []


@pytest.mark.parametrize("tp_emit", ["2", "3"])
@pytest.mark.parametrize(
    ("reg_trib", "trocas", "regra"),
    [
        (MEI, {"documento__valores__trib__tribFed": {"vRetIRRF_cents": 100}}, "E0676"),
        (MEI, {"documento__valores__trib__totTrib": {"pTotTribSN_ppm": 60000}}, "E0710"),
        (MEI, {"documento__serv__cServ__cTribMun": "777"}, "E0313"),
        (ME_EPP, {"documento__valores__trib__totTrib": {"indTotTrib": "0"}}, "E0712"),
    ],
)
async def test_regra_do_simples_vale_para_quem_emite(
    reg_trib, trocas, regra, tp_emit, cliente, normal, sefin, sessao_db
) -> None:
    await _regime_de_quem_emite(sessao_db, reg_trib)
    total = {"documento__valores__trib__totTrib": {"indTotTrib": "0"}} if reg_trib is MEI else {}
    pedido = importacao(tp_emit, emitente__regTrib=reg_trib, **{**total, **trocas})
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detalhes"][0]["regra"] == regra, resposta.text
    assert not dps_enviadas(sefin) and await contar(Invoice) == 0


async def test_cada_filial_importa_com_a_sua_configuracao(cliente, normal, sefin) -> None:
    await _config(cliente, normal, cnpj_prestador=CNPJ, simples_nacional=False)
    await _config(
        cliente, normal, cnpj_prestador=FILIAL, simples_nacional=False, proximo_numero_dps=50
    )
    pedidos = [importacao(emitente__CNPJ=cnpj) for cnpj in (CNPJ, FILIAL, CNPJ, FILIAL)]
    for pedido in pedidos:
        resposta = await emitir(cliente, normal, pedido)
        assert resposta.status_code == 201, resposta.text
        assert pedido["emitente"]["CNPJ"] in resposta.json()["chave"]
    enviadas = [tags(dps) for dps in dps_enviadas(sefin)]
    assert [(f["toma/CNPJ"], f["nDPS"]) for f in enviadas] == [
        (CNPJ, "1"),
        (FILIAL, "50"),
        (CNPJ, "2"),
        (FILIAL, "51"),
    ]
    # Cada município tem uma configuração por emitente: a substituta da nota da filial não sai pela matriz.
    da_matriz = substituta(**_campos(emitente__CNPJ=CNPJ))
    recusada = await substituir(cliente, normal, pedidos[1]["referencia"], da_matriz)
    assert recusada.status_code == 422 and "emitente.CNPJ" in recusada.text, recusada.text
    da_filial = substituta(**_campos(emitente__CNPJ=FILIAL))
    trocada = await substituir(cliente, normal, pedidos[1]["referencia"], da_filial)
    assert trocada.status_code == 201, trocada.text


@pytest.mark.parametrize("onde", ["antes de gravar", "antes da sefin", "depois da sefin"])
async def test_queda_do_processo_na_importacao_nao_duplica_a_nota(
    onde, cliente, normal, sefin, monkeypatch, sessao_db
) -> None:
    """O número reservado e não gravado volta; o gravado fica com a DPS dele, e a reconsulta diz se a nota existe."""
    aceitar = SefinMockAdapter.emitir

    def cair(*dps: Any, **_k: Any) -> Any:
        if onde == "depois da sefin":
            aceitar(sefin, *dps)
        raise QuedaDoProcesso

    pedido = importacao()
    with monkeypatch.context() as queda:
        if onde == "antes de gravar":
            queda.setattr("app.nfse.servico.tentativa.iniciar", cair)
        else:
            queda.setattr(sefin, "emitir", cair)
        await derrubada(emitir(cliente, normal, pedido))
    sessao_db.expire_all()
    proximo = await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps))
    lida = await ler(cliente, normal, pedido["referencia"])
    if onde == "antes de gravar":
        assert proximo == 1 and lida.status_code == 404
        assert await contar(Invoice) == 0
        de_novo = await emitir(cliente, normal, pedido)
        assert (de_novo.status_code, de_novo.json()["numero"]) == (201, 1), de_novo.text
        assert len(dps_enviadas(sefin)) == 1
        return
    assert proximo == 2 and lida.json()["estado"] == "processando"
    enviadas = len(dps_enviadas(sefin))
    repetida = await emitir(cliente, normal, pedido)
    assert (repetida.status_code, repetida.json()["ja_existia"]) == (200, True), repetida.text
    await _vencer()
    achada = await ler(cliente, normal, f"{pedido['referencia']}/reconsultar", "post")
    esperado = "autorizado" if onde == "depois da sefin" else "erro_envio"
    assert achada.json()["estado"] == esperado, achada.text
    assert len(dps_enviadas(sefin)) == enviadas and await contar(Invoice) == 1


def _totais(apuracao: dict[str, Any]) -> tuple[Any, ...]:
    campos = ("total_servicos", "total_iss", "total_tributos", "quantidade_documentos")
    return tuple(apuracao[campo] for campo in campos)


def _ibs_cbs_do_mes(competencia: str) -> tuple[str | None, str, str]:
    """O que a apuração de uma nota de 150,50 deve no mês: o começo do aviso, e o `total_tributos` só com o serviço
    prestado e depois com o comprado em que a empresa é o tomador."""
    if competencia < "2027-01":
        return None, "1.48", "2.96"
    if competencia < "2027-03":
        # Comunicado conjunto RFB/CGIBS de 23/12/2026: em 01 e 02/2027 o destaque é teste, sem recolhimento.
        aviso = f"CBS e IBS de {competencia} zerados: a incidência começa em 01/03/2027"
        return aviso, "0.00", "0.00"
    return "CBS de 10,4% em 2027: ", "15.49", "30.98"


async def test_a_apuracao_nao_soma_o_servico_comprado(cliente, normal, sefin, sessao_db) -> None:
    """Importação não é faturamento. Quem emite deve o ISS que reteve (E0650 e E0652), e o adquirente é o contribuinte do
    IBS e da CBS (LC 214/2025, art. 64, § 5º, V): o tomador, e não o intermediário."""

    competencia = hoje_em_brasilia().isoformat()[:7]
    inicio_do_aviso, so_prestado, com_o_comprado = _ibs_cbs_do_mes(competencia)

    async def apurar() -> dict[str, Any]:
        resposta = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": competencia},
            headers=cabecalho(normal),
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    prestado = {"tribISSQN": "1", "tpRetISSQN": "1", "pAliq_ppm": 20000}
    pedido = corpo(documento__valores__trib__tribMun=prestado)
    assert (await emitir(cliente, normal, pedido)).status_code == 201
    so_o_prestado = await apurar()
    do_mes = so_o_prestado["avisos"]
    assert len(do_mes) == (0 if inicio_do_aviso is None else 1), do_mes
    assert all(aviso.startswith(inicio_do_aviso) for aviso in do_mes), do_mes
    esperado = [("150.50", "3.01", so_prestado, 1)]
    achado = [_totais(so_o_prestado)]
    for tp_emit, totais in (
        ("2", ("150.50", "6.02", com_o_comprado, 2)),
        ("3", ("150.50", "9.03", com_o_comprado, 3)),
    ):
        assert (await emitir(cliente, normal, importacao(tp_emit))).status_code == 201
        apurada = await apurar()
        achado.append(_totais(apurada))
        esperado.append(totais)
        *anteriores, aviso = apurada["avisos"]
        assert anteriores == do_mes
        assert aviso.startswith(f"{int(tp_emit) - 1} NFS-e de importação de serviço")
        assert apurada["status"] == "closed"
    assert achado == esperado


async def test_nota_com_outra_dps_dentro_nao_prova_a_autorizacao(
    cliente, normal, sefin, sessao_db
) -> None:
    """ONB-031: mesmo emitente e mesma chave válida, mas a nota devolvida é a de outra DPS."""
    pedido = corpo()
    assert (await emitir(cliente, normal, pedido)).json()["estado"] == "autorizado"
    documento = await sessao_db.scalar(select(FiscalDocument))
    certa = documento.xml_autorizado
    for errada in (
        re.sub(r'(<infDPS[^>]* Id="DPS[0-9]{27})[0-9]{15}"', r'\g<1>000000000000777"', certa),
        re.sub(r'(<infDPS[^>]*) Id="DPS[0-9]{42}"', r"\1", certa),
    ):
        assert errada != certa
        documento.xml_autorizado = errada
        await sessao_db.commit()
        lida = await ler(cliente, normal, pedido["referencia"])
        assert lida.json()["estado"] == "situacao_incerta", lida.text
    documento.xml_autorizado = certa
    await sessao_db.commit()
    assert (await ler(cliente, normal, pedido["referencia"])).json()["estado"] == "autorizado"


async def test_capacidade_de_importacao_disponivel(cliente, normal) -> None:
    resposta = await cliente.get("/v2/capacidades", headers=cabecalho(normal))
    (nacional,) = [m for m in resposta.json()["modelos"] if m["modelo"] == "nfse-nacional"]
    capacidade = nacional["conteudo_fiscal"]["importacao_de_servico"]
    assert capacidade["disponivel"] is True and "E0031" in capacidade["fonte"]
