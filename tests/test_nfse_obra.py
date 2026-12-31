"""Grupo de informações de obra (`serv/obra`, `TCInfoObra`) da NFS-e nacional, pela rota e com PostgreSQL real.

Anexo I v1.02, aba "RN DPS_NFS-e 1.02", linhas 401 a 410 (E0370 a E0386), e NT 008 v1.03, notas 9 e 10 (impresso).
A SEFIN é um dublê só para o teste inteiro: o que se confere é a DPS que saiu para ele.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from app.api.v2.nfse import hash_do_pedido
from app.contrato_v2.nfse import PedidoNfseV2In
from app.core.fiscal import hoje_em_brasilia
from app.danfse.parser import parse_danfse
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.constants import VersaoLeiaute
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.schemas import GruposNt009In
from sqlalchemy import select, update

from tests.contrato_v2_nfse_comum import MUNICIPIO, corpo
from tests.contrato_v2_transportes_comum import contar
from tests.exportacao_comum import baixar, manifesto, pedir, processar
from tests.test_contrato_v2_nfse_conteudo import (
    BASE,
    IBSCBS,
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
from tests.test_integracoes import cabecalho
from tests.test_nfse_emissao_municipal import prestador, sem_nacional, transporte
from tests.test_nfse_leiaute_102 import _erros, _schema

__all__ = ["normal", "prestador", "pronto", "sefin", "sem_nacional", "tenant", "transporte"]

OBRA_NACIONAL = {"cTribNac": "070201", "cNBS": "101011100", "xDescServ": "Execução de obra"}
ENDERECO = {"xLgr": "Rua da Obra", "nro": "S/N", "xCpl": "Lote 3", "xBairro": "Centro"}
NO_EXTERIOR = {"cEndPost": "10001", "xCidade": "New York", "xEstProvReg": "NY"}
COMEX = {
    "mdPrestacao": "1",
    "vincPrest": "0",
    "tpMoeda": "220",
    "mecAFComexP": "01",
    "mecAFComexT": "01",
    "movTempBens": "1",
    "mdic": "0",
}
FORA_DO_PAIS = {
    "documento__serv__locPrest": {"cPaisPrestacao": "US"},
    "documento__serv__comExt": COMEX,
    "documento__valores__trib__tribMun": {"tribISSQN": "3", "tpRetISSQN": "1"},
}


def da_obra(obra: dict[str, Any] | None, **trocas: Any) -> dict[str, Any]:
    return corpo(documento__serv__cServ=dict(OBRA_NACIONAL), documento__serv__obra=obra, **trocas)


# ------------------------------------------------------------------------------------------- contrato v2


@pytest.mark.parametrize(
    ("obra", "esperado", "impresso", "trocas"),
    [
        (
            {"inscImobFisc": "123.456-7", "cObra": "12.345.67890/12"},
            {"inscImobFisc": "123.456-7", "cObra": "12.345.67890/12"},
            ["Inf. Obra - Cód. Obra: 12.345.67890/12", "Insc. Imob.: 123.456-7"],
            {},
        ),
        ({"cCIB": "ABC1234X"}, {"cCIB": "ABC1234X"}, ["Inf. Obra - CIB: ABC1234X"], {}),
        (
            {"end": {"CEP": "01001000", **ENDERECO}},
            {"end/CEP": "01001000", **{f"end/{tag}": valor for tag, valor in ENDERECO.items()}},
            ["Inf. Obra - CEP: 01001000"],
            {},
        ),
        (
            {"end": {"endExt": NO_EXTERIOR, "xLgr": "Main", "nro": "1", "xBairro": "Down"}},
            {
                **{f"end/endExt/{tag}": valor for tag, valor in NO_EXTERIOR.items()},
                "end/xLgr": "Main",
                "end/nro": "1",
                "end/xBairro": "Down",
            },
            ["Inf. Obra - CEP Ext.: 10001"],
            FORA_DO_PAIS,
        ),
    ],
    ids=["codigo", "cib", "endereco", "exterior"],
)
async def test_cada_alternativa_da_obra_sai_na_dps_e_no_danfse(
    obra, esperado, impresso, trocas, cliente, normal, sefin
) -> None:
    pedido = da_obra(obra, **trocas)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []
    enviado = {
        tag.removeprefix("serv/obra/"): valor
        for tag, valor in tags(dps).items()
        if tag.startswith("serv/obra/")
    }
    assert enviado == esperado

    xml = await ler(cliente, normal, f"{pedido['referencia']}/xml")
    itens = parse_danfse(xml.content).informacoes_complementares
    assert [item for item in itens if "Obra" in item or "Imob" in item] == impresso
    pdf = await ler(cliente, normal, f"{pedido['referencia']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    # O reenvio do mesmo pedido devolve a mesma nota; outra obra na mesma referência é outro pedido.
    repetido = await emitir(cliente, normal, pedido)
    assert repetido.status_code == 200 and repetido.json()["chave"] == resposta.json()["chave"]
    outra = {**pedido, "documento": da_obra({"cObra": "outra"})["documento"]}
    assert (await emitir(cliente, normal, outra)).json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert len(dps_enviadas(sefin)) == 1


async def test_obra_opcional_no_99_01_01(cliente, normal, sefin) -> None:
    servico = {**OBRA_NACIONAL, "cTribNac": "990101"}
    sem_issqn = {"tribISSQN": "4", "tpRetISSQN": "1"}
    for obra in ({"cObra": "1"}, None):
        resposta = await emitir(
            cliente,
            normal,
            corpo(
                documento__serv__cServ=servico,
                documento__serv__obra=obra,
                documento__valores__trib__tribMun=sem_issqn,
            ),
        )
        assert resposta.status_code == 201, resposta.text
    com, sem = (tags(dps) for dps in dps_enviadas(sefin))
    assert com["serv/obra/cObra"] == "1"
    assert not [tag for tag in sem if tag.startswith("serv/obra")]


async def test_obra_com_ibscbs_e_cindop_de_imovel_sai_sem_o_grupo_imovel(
    cliente, normal, sefin
) -> None:
    """E0931, linha 621: nos subitens de obra o grupo `imovel` é proibido, seja qual for o cIndOp (E0932, linha 622)."""
    com_ibscbs = {**IBSCBS, "cIndOp": "020101"}
    aceito = await emitir(cliente, normal, da_obra({"cObra": "1"}, documento__IBSCBS=com_ibscbs))
    assert aceito.status_code == 201, aceito.text
    com_ibscbs["imovel"] = {"cMun": MUNICIPIO, "gUnidImob": [{"cCIB": "ABC1234X"}]}
    recusado = await emitir(cliente, normal, da_obra({"cObra": "1"}, documento__IBSCBS=com_ibscbs))
    assert recusado.json()["detalhes"][0]["regra"] == "E0931", recusado.text


NO_BRASIL = {"end": {"CEP": "01001000", **ENDERECO}}
FORA = {"end": {"endExt": NO_EXTERIOR, "xLgr": "Main", "nro": "1", "xBairro": "Down"}}


@pytest.mark.parametrize(
    ("obra", "trocas", "regra", "tag"),
    [
        (None, {}, "E0370", "c_trib_nac"),
        (
            {"cObra": "1"},
            {"documento__serv__cServ__cTribNac": "010701"},
            "E0372",
            "obra",
        ),
        (NO_BRASIL, FORA_DO_PAIS, "E0382", "CEP"),
        ({"cObra": "1"}, FORA_DO_PAIS, "E0384", "endExt"),
        ({"cCIB": "ABC1234X"}, FORA_DO_PAIS, "E0384", "endExt"),
        (FORA, {}, "E0386", "endExt"),
        (
            {"cObra": "1"},
            {"documento__serv__locPrest": {"cLocPrestacao": "3550309"}},
            "E0302",
            "cLocPrestacao",
        ),
        ({"cObra": "obra \U0001f3d7"}, {}, None, None),
        ({"end": {"CEP": "01001000", **ENDERECO, "xLgr": "Rua \U0001f3d7"}}, {}, "XSD", "xLgr"),
        ({"end": {"CEP": "01001000", **ENDERECO, "xCpl": " fundos"}}, {}, "XSD", "xCpl"),
    ],
)
async def test_regra_da_obra_recusa_antes_do_envio(
    obra, trocas, regra, tag, cliente, normal, sefin
) -> None:
    pedido = da_obra(obra, **trocas)
    resposta = await emitir(cliente, normal, pedido)
    if regra is None:
        # `TSCodObra` só tem tamanho: o emoji é texto válido no leiaute.
        assert resposta.status_code == 201, resposta.text
        (dps,) = dps_enviadas(sefin)
        assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []
        return
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE", resposta.text
    detalhe = resposta.json()["detalhes"][0]
    assert (detalhe["regra"], detalhe["tag"]) == (regra, tag)
    assert not dps_enviadas(sefin)
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0


@pytest.mark.parametrize(
    "obra",
    [
        {},
        {"inscImobFisc": "1"},
        {"cObra": "1", "cCIB": "ABC1234X"},
        {"cObra": "1", **NO_BRASIL},
        {"cObra": ""},
        {"cObra": "   "},
        {"cObra": "1" * 31},
        {"cObra": "1", "inscImobFisc": " "},
        {"cObra": "1", "inscImobFisc": "1" * 31},
        {"cCIB": "ABC1234"},
        {"cCIB": "ABC12345X"},
        {"cCIB": "        "},
        {"cObra": "nul\x00"},
        {"cObra": "controle\x01"},
        {"cObra": 1},
        {"cObra": "1", "cno": "1"},
        {"end": ENDERECO},
        {"end": {"CEP": "01001-000", **ENDERECO}},
        {"end": {"CEP": "01001000", "endExt": NO_EXTERIOR, **ENDERECO}},
        "obra",
        [],
    ],
)
async def test_forma_invalida_da_obra_e_422(obra, cliente, normal, sefin) -> None:
    resposta = await emitir(cliente, normal, da_obra(obra))
    assert resposta.status_code == 422, resposta.text
    assert not dps_enviadas(sefin) and await contar(Invoice) == 0


async def test_texto_livre_da_obra_vai_escapado(cliente, normal, sefin) -> None:
    livre = {"cObra": "Ç & <a> \"b\" 'c'", "inscImobFisc": "é&<"}
    resposta = await emitir(cliente, normal, da_obra(livre))
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert {f"serv/obra/{tag}": valor for tag, valor in livre.items()}.items() <= tags(dps).items()
    assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []


async def test_capacidade_de_obra_disponivel(cliente, normal) -> None:
    resposta = await cliente.get("/v2/capacidades", headers=cabecalho(normal))
    (nacional,) = [m for m in resposta.json()["modelos"] if m["modelo"] == "nfse-nacional"]
    obra = nacional["conteudo_fiscal"]["obra"]
    assert obra["disponivel"] is True and "E0370" in obra["fonte"]


# --------------------------------------------------------------- substituição, eventos, reconsulta e exportação


async def test_substituicao_leva_a_obra_da_substituta(cliente, normal, sefin) -> None:
    antiga = da_obra({"cObra": "OBRA-1"})
    emitida = (await emitir(cliente, normal, antiga)).json()
    sem_obra = substituta(documento__serv__cServ=dict(OBRA_NACIONAL))
    recusada = await substituir(cliente, normal, antiga["referencia"], sem_obra)
    assert recusada.json()["detalhes"][0]["regra"] == "E0370", recusada.text

    nova = substituta(
        documento__serv__cServ=dict(OBRA_NACIONAL), documento__serv__obra={"cCIB": "ABC1234X"}
    )
    resposta = await substituir(cliente, normal, antiga["referencia"], nova)
    assert resposta.status_code == 201, resposta.text
    dps = dps_enviadas(sefin)[-1]
    assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []
    enviado = tags(dps)
    assert enviado["serv/obra/cCIB"] == "ABC1234X" and "serv/obra/cObra" not in enviado
    assert enviado["subst/chSubstda"] == emitida["chave"]
    velha = (await ler(cliente, normal, antiga["referencia"])).json()
    assert velha["estado"] == "cancelado"
    assert velha["substituicao"]["substituida_por_chave"] == resposta.json()["chave"]
    repetida = await substituir(cliente, normal, antiga["referencia"], nova)
    assert repetida.status_code == 200 and len(dps_enviadas(sefin)) == 2


async def test_cancelamento_consulta_e_exportacao_da_nota_com_obra(cliente, normal, sefin) -> None:
    pedido = da_obra({"inscImobFisc": "77", **NO_BRASIL})
    emitida = (await emitir(cliente, normal, pedido)).json()
    ref = pedido["referencia"]
    cancelada = await cliente.post(
        f"{BASE}/{ref}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "evento-0001",
            "dados": {"c_motivo": "1", "x_motivo": "Obra informada com o endereco errado"},
        },
        headers=cabecalho(normal),
    )
    assert cancelada.status_code == 201, cancelada.text
    consultada = (await ler(cliente, normal, ref)).json()
    assert (consultada["estado"], consultada["chave"]) == ("cancelado", emitida["chave"])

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
    itens = {item["tipo"]: item["arquivo"] for item in manifesto(arquivo)["itens"]}
    xml = (await ler(cliente, normal, f"{ref}/xml")).content
    assert arquivo.read(itens["documento"]) == xml
    assert b"<obra><inscImobFisc>77</inscImobFisc><end><CEP>01001000</CEP>" in xml
    assert b"e101101" in arquivo.read(itens["evento"])


async def test_queda_na_emissao_reenvia_a_mesma_dps_com_a_obra(
    cliente, normal, sefin, monkeypatch
) -> None:
    aceitar = SefinMockAdapter.emitir

    def cair(dps: bytes) -> RespostaEmissao:
        aceitar(sefin, dps)
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

    def muda(_id_dps: str) -> str | None:
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "sem resposta")

    pedido = da_obra({"cObra": "OBRA-1"})
    with monkeypatch.context() as queda:
        queda.setattr(sefin, "emitir", cair)
        queda.setattr(sefin, "consultar_dps", muda)
        caiu = await emitir(cliente, normal, pedido)
        assert caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    achada = await ler(cliente, normal, f"{pedido['referencia']}/reconsultar", "post")
    assert achada.json()["estado"] == "autorizado", achada.text
    xml = (await ler(cliente, normal, f"{pedido['referencia']}/xml")).content
    assert b"<obra><cObra>OBRA-1</cObra></obra>" in xml
    assert len(dps_enviadas(sefin)) == 1


# ------------------------------------------------------------------------------------------- contrato v1


@pytest.fixture
async def construtora(normal, sessao_db) -> dict[str, Any]:
    await sessao_db.execute(
        update(TenantFiscalConfig).values(codigo_tributacao_nacional="070201", extra={})
    )
    await sessao_db.commit()
    return normal


async def _na_v1(cliente, quem, chave: str, **campos: Any):
    return await cliente.post(
        "/v1/emissoes",
        json={"idempotency_key": chave, "valor": "10.00", "descricao": "Obra", **campos},
        headers=cabecalho(quem),
    )


ENDERECO_V1 = {"logradouro": "Rua da Obra", "numero": "S/N", "bairro": "Centro"}


@pytest.mark.parametrize(
    ("obra", "esperado"),
    [
        (
            {"insc_imob_fisc": "77", "c_obra": "OBRA-1"},
            {"inscImobFisc": "77", "cObra": "OBRA-1"},
        ),
        ({"c_cib": "ABC1234X"}, {"cCIB": "ABC1234X"}),
        (
            {"endereco": {"cep": "01001-000", "complemento": "Lote 3", **ENDERECO_V1}},
            {
                "end/CEP": "01001000",
                "end/xLgr": "Rua da Obra",
                "end/nro": "S/N",
                "end/xCpl": "Lote 3",
                "end/xBairro": "Centro",
            },
        ),
    ],
    ids=["codigo", "cib", "endereco"],
)
async def test_v1_emite_e_substitui_com_obra(obra, esperado, cliente, construtora, sefin) -> None:
    resposta = await _na_v1(cliente, construtora, "obra-v1-0001", obra=obra)
    assert resposta.status_code == 201, resposta.text
    repetida = await _na_v1(cliente, construtora, "obra-v1-0001", obra=obra)
    assert repetida.status_code == 200
    assert repetida.json()["invoice_id"] == resposta.json()["invoice_id"]
    outra = await _na_v1(cliente, construtora, "obra-v1-0001", obra={"c_obra": "outra"})
    assert outra.status_code == 409

    async def substituir_v1(**campos: Any):
        return await cliente.post(
            f"/v1/emissoes/{resposta.json()['invoice_id']}/substituicao",
            json={
                "valor": "11.00",
                "descricao": "Obra",
                "codigo_cancelamento": "05",
                **campos,
            },
            headers={**cabecalho(construtora), "Idempotency-Key": "obra-v1-0002"},
        )

    sem_obra = await substituir_v1()
    assert sem_obra.status_code == 422 and "obra" in sem_obra.text, sem_obra.text
    trocada = await substituir_v1(obra=obra)
    assert trocada.status_code == 201, trocada.text
    assert (await substituir_v1(obra=obra)).status_code == 200
    assert (await substituir_v1(obra={"c_obra": "outra"})).status_code == 409

    enviadas = dps_enviadas(sefin)
    assert len(enviadas) == 2
    for dps in enviadas:
        assert _erros(_schema(VersaoLeiaute.V1_01, "DPS"), dps) == []
        enviado = {
            tag.removeprefix("serv/obra/"): valor
            for tag, valor in tags(dps).items()
            if tag.startswith("serv/obra/")
        }
        assert enviado == esperado


@pytest.mark.parametrize(
    ("obra", "texto"),
    [
        (None, "obra"),
        ({"c_obra": "1", "c_cib": "ABC1234X"}, "exatamente um"),
        ({"insc_imob_fisc": "1"}, "exatamente um"),
        ({"c_obra": "  "}, "cObra"),
        ({"c_obra": "1", "insc_imob_fisc": " "}, "inscImobFisc"),
        ({"c_cib": "        "}, "cCIB"),
        ({"c_obra": "1", "cno": "1"}, "cno"),
        ({"endereco": ENDERECO_V1}, "CEP"),
        (
            {
                "endereco": {
                    "exterior": {"codigo_postal": "1", "cidade": "NY", "estado_provincia": "NY"},
                    **ENDERECO_V1,
                }
            },
            "exterior",
        ),
        ({"endereco": {"cep": "01001000", **ENDERECO_V1, "logradouro": "R \U0001f3d7"}}, "xLgr"),
        ({"endereco": {"cep": "01001000", **ENDERECO_V1, "bairro": "  "}}, "xBairro"),
        ({"c_obra": "nul\x00"}, "XML 1.0"),
    ],
)
async def test_v1_recusa_a_obra_sem_gastar_numero(
    obra, texto, cliente, construtora, sefin, sessao_db
) -> None:
    campos = {} if obra is None else {"obra": obra}
    resposta = await _na_v1(cliente, construtora, "obra-v1-0001", **campos)
    assert resposta.status_code == 422, resposta.text
    assert texto in resposta.text
    assert not dps_enviadas(sefin)
    sessao_db.expire_all()
    assert (await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps))) == 1


async def test_v1_substituicao_recusa_o_que_o_xsd_nao_aceita(cliente, construtora, sefin) -> None:
    emitida = await _na_v1(cliente, construtora, "obra-v1-0001", obra={"c_obra": "1"})
    for grupos, texto in (
        ({"obra": {"endereco": {"cep": "01001000", **ENDERECO_V1, "numero": "\U0001f3d7"}}}, "nro"),
        (
            {
                "obra": {"c_obra": "1"},
                "bens_moveis": [{"ncm": "84713012", "descricao": "Notebook", "quantidade": 2}],
            },
            "c_nbs",
        ),
    ):
        resposta = await cliente.post(
            f"/v1/emissoes/{emitida.json()['invoice_id']}/substituicao",
            json={"valor": "11.00", "descricao": "Obra", "codigo_cancelamento": "05", **grupos},
            headers={**cabecalho(construtora), "Idempotency-Key": f"subst-{uuid.uuid4()}"},
        )
        assert resposta.status_code == 422 and texto in resposta.text, resposta.text
    assert len(dps_enviadas(sefin)) == 1


async def test_nota_municipal_nao_leva_a_obra(cliente, prestador, transporte) -> None:
    quem = {"X-API-Key": prestador["api_key"]}
    corpo_v1 = {"valor": "10.00", "descricao": "Obra", "obra": {"c_obra": "1"}}
    resposta = await cliente.post(
        "/v1/emissoes", json={"idempotency_key": "municipal-obra-1", **corpo_v1}, headers=quem
    )
    assert resposta.status_code == 422 and "ABRASF" in resposta.text, resposta.text
    assert "obra" in resposta.json()["detail"]
    assert transporte.operacoes() == []


# ------------------------------------------------------------------------------------------- pedidos antigos

#: Impressões calculadas pelo código da base e9f6abb9, sem o grupo `obra`: repetir pedido antigo não pode ser conflito.
FIXO = {
    "referencia": "0" * 31 + "1",
    "calculo": {
        "id": "00000000-0000-4000-8000-000000000001",
        "motor": "fiscal-engine:v1",
        "arredondamento": "nbr5891-half-even-v1",
    },
    "documento__dCompet": "2026-12-01",
}
#: Os grupos que a substituição da v1 ganhou: a base não os tinha no pedido dela.
GRUPOS = set(GruposNt009In.model_fields)
IMPRESSAO_DA_BASE = "e2495c41b7632cb816523062f64e5d8af12d083e1379b935d28ab3c0b2d5c3a9"


def test_pedido_antigo_tem_a_impressao_da_base() -> None:
    pedido = PedidoNfseV2In.model_validate(corpo(**FIXO))
    assert hash_do_pedido(pedido) == IMPRESSAO_DA_BASE
    com_nulo = corpo(**FIXO)
    com_nulo["documento"]["serv"]["obra"] = None
    assert hash_do_pedido(PedidoNfseV2In.model_validate(com_nulo)) == IMPRESSAO_DA_BASE


async def test_v1_pedido_gravado_antes_do_campo_repete_sem_conflito(
    cliente, normal, sefin, sessao_db
) -> None:
    """A base gravava o pedido sem as chaves novas: emissão e substituição repetidas devolvem a mesma fatura."""
    emitida = await _na_v1(cliente, normal, "antigo-v1-0001")
    assert emitida.status_code == 201, emitida.text

    async def trocar():
        return await cliente.post(
            f"/v1/emissoes/{emitida.json()['invoice_id']}/substituicao",
            json={"valor": "11.00", "descricao": "Obra", "codigo_cancelamento": "05"},
            headers={**cabecalho(normal), "Idempotency-Key": "antigo-v1-0002"},
        )

    trocada = await trocar()
    assert trocada.status_code == 201, trocada.text
    sessao_db.expire_all()
    for fatura in (await sessao_db.scalars(select(Invoice))).all():
        # A emissão grava o corpo sem os campos nulos, como a base; a substituição grava todos.
        gravadas = GRUPOS & fatura.payload.keys()
        assert gravadas == (set() if fatura.idempotency_key == "antigo-v1-0001" else GRUPOS)
        fatura.payload = {k: v for k, v in fatura.payload.items() if k not in GRUPOS}
    await sessao_db.commit()
    repetida = await _na_v1(cliente, normal, "antigo-v1-0001")
    assert repetida.status_code == 200 and repetida.json()["chave"] == emitida.json()["chave"]
    de_novo = await trocar()
    assert de_novo.status_code == 200 and de_novo.json()["chave"] == trocada.json()["chave"]
