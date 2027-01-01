"""ONB-071: duas filiais do tenant emitem NFS-e no mesmo município, cada uma com a sua configuração e a sua sequência.

Pela rota da v1 e do v2, com PostgreSQL real e a SEFIN de teste: o que se confere é a DPS que saiu.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
from app.contrato_v2.prova import nota_da_dps, prestador_da_dps, prova_nfse_completa
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.adapter import _chave_simulada
from app.nfse.constants import VersaoLeiaute
from app.nfse.leiaute import perfil
from app.nfse.servico import ConfiguracaoFiscalAmbigua, _config_do_tenant
from lxml import etree
from sqlalchemy import select, update

from tests import test_contrato_v2_nfse as nfse_v2
from tests import test_nfse_substituicao_nacional as substituicao
from tests.test_contrato_v2_nfse import pronto, sefin, tenant  # noqa: F401 - fixtures

MATRIZ = "11222333000181"
FILIAL = "11222333000262"
DE_FORA = "11444777000161"


async def _config(cliente, quem, **campos: Any):
    atual = (await cliente.get("/v1/me/config-fiscal", headers=nfse_v2.cabecalho(quem))).json()[0]
    corpo = {
        "municipio_ibge": atual["municipio_ibge"],
        "uf": atual["uf"],
        "ambiente": atual["ambiente"],
        "codigo_tributacao_nacional": atual["codigo_tributacao_nacional"],
        "simples_nacional": atual["simples_nacional"],
        "regime_tributario": atual["regime_tributario"],
        "aderente_emissor_nacional": atual["aderente_emissor_nacional"],
        **campos,
    }
    resposta = await cliente.put(
        "/v1/me/config-fiscal", json=corpo, headers=nfse_v2.cabecalho(quem)
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _emitir(cliente, quem, versao: str, cnpj: str | None):
    extra = {} if cnpj is None else {"prestador_cnpj": cnpj}
    if versao == "v2":
        return await nfse_v2.emitir(cliente, quem, nfse_v2.pedido(**extra))
    corpo = {"valor": "150.50", "descricao": "Corte e barba", **extra}
    return await cliente.post(
        "/v1/emissoes",
        json=corpo,
        headers={**nfse_v2.cabecalho(quem), "Idempotency-Key": uuid.uuid4().hex},
    )


async def _dps(sessao_db) -> list[tuple[str, str, str]]:
    sessao_db.expire_all()
    documentos = await sessao_db.scalars(select(FiscalDocument).order_by(FiscalDocument.created_at))
    achados = []
    for documento in documentos:
        inf = etree.fromstring(documento.xml_assinado.encode()).find("{*}infDPS")
        achados.append(
            (
                inf.findtext("{*}prest/{*}CNPJ"),
                inf.findtext("{*}prest/{*}IM") or "",
                inf.findtext("{*}nDPS"),
            )
        )
    return achados


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_onb_071_filiais_no_mesmo_municipio_emitem_com_a_configuracao_de_cada_uma(
    versao,
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    matriz = await _config(cliente, pronto, cnpj_prestador=MATRIZ, inscricao_municipal="111")
    filial = await _config(
        cliente, pronto, cnpj_prestador=FILIAL, inscricao_municipal="222", proximo_numero_dps=50
    )
    assert matriz["id"] != filial["id"], "a segunda filial tomou o lugar da primeira"

    for cnpj in (MATRIZ, FILIAL, MATRIZ, FILIAL):
        resposta = await _emitir(cliente, pronto, versao, cnpj)
        assert resposta.status_code == 201, resposta.text
    assert await _dps(sessao_db) == [
        (MATRIZ, "111", "1"),
        (FILIAL, "222", "50"),
        (MATRIZ, "111", "2"),
        (FILIAL, "222", "51"),
    ]


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_onb_071_sem_dizer_a_filial_a_nota_nao_escolhe(
    versao,
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
) -> None:
    await _config(cliente, pronto, cnpj_prestador=MATRIZ)
    await _config(cliente, pronto, cnpj_prestador=FILIAL)
    ambigua = await _emitir(cliente, pronto, versao, None)
    assert ambigua.status_code == 422 and "prestador_cnpj" in ambigua.text, ambigua.text
    assert MATRIZ in ambigua.text and FILIAL in ambigua.text
    desconhecida = await _emitir(cliente, pronto, versao, DE_FORA)
    assert desconhecida.status_code == 422 and DE_FORA in desconhecida.text
    assert sefin.chamadas["emitir"] == 0


async def test_onb_071_configuracao_sem_cnpj_vale_so_para_o_titular_do_certificado(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    """Quem já emitia sem `cnpj_prestador` continua igual, dizendo ou não o próprio CNPJ; o da filial é recusado."""
    for cnpj in (None, MATRIZ):
        assert (await _emitir(cliente, pronto, "v2", cnpj)).status_code == 201
    outra = await _emitir(cliente, pronto, "v2", FILIAL)
    assert outra.status_code == 422 and "PUT /v1/me/config-fiscal" in outra.text, outra.text
    assert [d[0] for d in await _dps(sessao_db)] == [MATRIZ, MATRIZ]


async def test_onb_071_o_put_completa_a_configuracao_antiga_e_nao_volta_o_numero_da_dps(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    assert (await _emitir(cliente, pronto, "v2", None)).status_code == 201
    antiga = await _config(cliente, pronto)
    com_cnpj = await _config(cliente, pronto, cnpj_prestador=MATRIZ)
    assert com_cnpj["id"] == antiga["id"]
    assert com_cnpj["proximo_numero_dps"] == antiga["proximo_numero_dps"] == 2
    await _config(cliente, pronto, cnpj_prestador=FILIAL)
    # Com duas filiais, o pedido sem CNPJ não mexe em nenhuma delas: é a configuração do titular do certificado.
    await _config(cliente, pronto)
    configs = await sessao_db.scalars(select(TenantFiscalConfig))
    assert {c.cnpj_prestador for c in configs} == {None, MATRIZ, FILIAL}


async def test_onb_071_repeticao_com_outra_filial_e_conflito(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
) -> None:
    await _config(cliente, pronto, cnpj_prestador=MATRIZ)
    await _config(cliente, pronto, cnpj_prestador=FILIAL)
    corpo = nfse_v2.pedido(prestador_cnpj=MATRIZ)
    assert (await nfse_v2.emitir(cliente, pronto, corpo)).status_code == 201
    outra = await nfse_v2.emitir(cliente, pronto, {**corpo, "prestador_cnpj": FILIAL})
    assert outra.status_code == 409 and outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def test_certificado_de_outra_empresa_continua_exigindo_procuracao(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    """A dispensa é do CNPJ-base (E0718): prestador de outra raiz segue pela ADR 0016."""
    await sessao_db.execute(update(TenantFiscalConfig).values(cnpj_prestador=DE_FORA))
    await sessao_db.commit()
    resposta = await _emitir(cliente, pronto, "v2", DE_FORA)
    assert resposta.status_code == 409, resposta.text
    assert sefin.chamadas["emitir"] == 0


async def test_exportacao_traz_todas_as_configuracoes(
    cliente,
    pronto,  # noqa: F811 - fixture
) -> None:
    await _config(cliente, pronto, cnpj_prestador=MATRIZ)
    await _config(cliente, pronto, cnpj_prestador=FILIAL)
    pacote = (await cliente.get("/v1/me/exportacao", headers=nfse_v2.cabecalho(pronto))).json()
    assert pacote["configuracao_fiscal"]["cnpj_prestador"] == MATRIZ
    assert [c["cnpj_prestador"] for c in pacote["configuracoes_fiscais"]] == [MATRIZ, FILIAL]


async def test_onb_071_a_substituta_sai_pela_filial_da_nota(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    await _config(cliente, pronto, cnpj_prestador=MATRIZ, inscricao_municipal="111")
    await _config(cliente, pronto, cnpj_prestador=FILIAL, inscricao_municipal="222")
    original = await _emitir(cliente, pronto, "v1", FILIAL)
    assert original.status_code == 201, original.text
    trocada = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json={**substituicao.CORPO, "valor": "150.50"},
        headers={**nfse_v2.cabecalho(pronto), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert trocada.status_code == 201, trocada.text
    assert await _dps(sessao_db) == [(FILIAL, "222", "1"), (FILIAL, "222", "2")]


async def test_onb_071_a_substituta_nao_sai_pela_configuracao_de_outra_filial(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    """A única configuração do município passou a ser de outra filial: E0042, antes de reservar número e de enviar."""
    original = await _emitir(cliente, pronto, "v1", None)
    assert original.status_code == 201, original.text
    await sessao_db.execute(update(TenantFiscalConfig).values(cnpj_prestador=FILIAL))
    await sessao_db.commit()
    trocada = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json={**substituicao.CORPO, "valor": "150.50"},
        headers={**nfse_v2.cabecalho(pronto), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert trocada.status_code == 422 and "E0042" in trocada.text, trocada.text
    assert sefin.chamadas["emitir"] == 1
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 2


async def test_substituta_de_nota_sem_prestador_legivel_e_recusada(
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    """Sem o CNPJ do prestador na DPS guardada não há como conferir E0042: recusa, em vez de seguir sem conferir."""
    original = await _emitir(cliente, pronto, "v1", None)
    assert original.status_code == 201, original.text
    documento = await sessao_db.scalar(select(FiscalDocument))
    for coluna in ("xml_autorizado", "xml_assinado"):
        xml = getattr(documento, coluna)
        setattr(documento, coluna, re.sub(r"<prest><CNPJ>[0-9]+</CNPJ>", "<prest>", xml, count=1))
    await sessao_db.commit()
    trocada = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json={**substituicao.CORPO, "valor": "150.50"},
        headers={**nfse_v2.cabecalho(pronto), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert trocada.status_code == 422 and "E0042" in trocada.text, trocada.text
    assert sefin.chamadas["emitir"] == 1


async def test_onb_071_na_rota_municipal_vale_o_prestador_do_certificado(
    cliente,
    pronto,  # noqa: F811 - fixture
    sessao_db,
) -> None:
    """O padrão ABRASF não tem procurador: com duas filiais, a configuração é a do titular do A1; sem ela, é ambíguo."""
    da_matriz = await _config(cliente, pronto, cnpj_prestador=MATRIZ)
    await _config(cliente, pronto, cnpj_prestador=FILIAL)
    tenant_id, homologacao = uuid.UUID(pronto["id"]), AmbienteFiscal.HOMOLOGACAO
    config = await _config_do_tenant(sessao_db, tenant_id, homologacao, preferir_cnpj=MATRIZ)
    assert str(config.id) == da_matriz["id"]
    with pytest.raises(ConfiguracaoFiscalAmbigua, match="mais de um prestador"):
        await _config_do_tenant(sessao_db, tenant_id, homologacao, preferir_cnpj=DE_FORA)


@pytest.mark.parametrize(
    ("dps", "esperado"),
    [
        (None, ""),
        ("<DPS/>", ""),
        ("<DPS><infDPS>", ""),
        (f"<DPS><infDPS><prest><CNPJ>{FILIAL}</CNPJ></prest></infDPS></DPS>", FILIAL),
        ("<DPS><infDPS><prest><CPF>11144477735</CPF></prest></infDPS></DPS>", "11144477735"),
        ("<DPS><infDPS><prest/></infDPS></DPS>", ""),
        (
            "<DPS><infDPS><tpEmit>2</tpEmit><prest><NIF>1</NIF></prest>"
            f"<toma><CNPJ>{FILIAL}</CNPJ></toma></infDPS></DPS>",
            FILIAL,
        ),
        (
            "<DPS><infDPS><tpEmit>3</tpEmit><prest><NIF>1</NIF></prest>"
            "<toma><CPF>00000000191</CPF></toma></infDPS></DPS>",
            "",
        ),
    ],
)
def test_onb_031_prestador_lido_da_dps(dps, esperado) -> None:
    assert prestador_da_dps(dps) == esperado


@pytest.mark.parametrize(
    ("nota", "dps", "mesma"),
    [
        ('<NFSe><DPS><infDPS Id="DPS1"/></DPS></NFSe>', '<DPS><infDPS Id="DPS1"/></DPS>', True),
        ('<NFSe><DPS><infDPS Id="DPS2"/></DPS></NFSe>', '<DPS><infDPS Id="DPS1"/></DPS>', False),
        ("<NFSe><DPS><infDPS/></DPS></NFSe>", "<DPS><infDPS/></DPS>", False),
        ("<NFSe/>", "<DPS/>", False),
        ('<NFSe><DPS><infDPS Id="DPS1"/></DPS></NFSe>', None, False),
        (None, '<DPS><infDPS Id="DPS1"/></DPS>', False),
    ],
)
def test_onb_031_a_nota_traz_a_dps_enviada(nota, dps, mesma) -> None:
    assert nota_da_dps(nota, dps) is mesma


def test_onb_031_sem_prestador_nao_ha_prova_e_so_a_simulacao_declarada_dispensa() -> None:
    chave = _chave_simulada(f"DPS52087072{FILIAL}00001{1:015d}", versao=VersaoLeiaute.V1_01)
    prova: dict[str, str | None] = {
        "chave": chave,
        "cStat": "100",
        "nNFSe": "1",
        "dhProc": "2026-12-01T12:00:00-03:00",
        "tpAmb": "2",
    }

    def completa(**quem: Any) -> bool:
        return prova_nfse_completa(prova, xml='<NFSe versao="1.01"/>', tp_amb="2", **quem)

    assert completa(prestador=FILIAL)
    assert not completa(prestador="") and not completa(prestador=MATRIZ)
    assert completa(prestador="", simulacao=True)
    # Prestador vazio não confere nem com a chave de inscrição zerada.
    prova["chave"] = chave[:9] + "0" * 14 + chave[23:]
    assert not completa(prestador="")
    with pytest.raises(TypeError):
        completa()


def test_chave_do_duble_leva_o_prestador_e_respeita_o_xsd() -> None:
    padrao = perfil(VersaoLeiaute.V1_01)
    for inscricao, na_chave in ((FILIAL, True), ("12ABC34501DE35", False)):
        chave = _chave_simulada(f"DPS52087072{inscricao}00001{1:015d}", versao=VersaoLeiaute.V1_01)
        assert padrao.chave_valida(chave)
        assert (chave[9:23] == inscricao) is na_chave
    assert padrao.chave_valida(_chave_simulada(None, versao=VersaoLeiaute.V1_01))


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_tomador_com_documento_e_sem_nome_e_recusado(
    versao,
    cliente,
    pronto,  # noqa: F811 - fixture
    sefin,  # noqa: F811 - fixture
) -> None:
    """O nome do tomador era preenchido com "Consumidor não identificado" sem que o emissor o declarasse."""
    tomador = {"tomador_documento": "11144477735"}
    if versao == "v2":
        corpo = nfse_v2.pedido(**tomador)
        del corpo["tomador_nome"]
        resposta = await nfse_v2.emitir(cliente, pronto, corpo)
    else:
        resposta = await cliente.post(
            "/v1/emissoes",
            json={"valor": "10.00", "descricao": "Corte", **tomador},
            headers={**nfse_v2.cabecalho(pronto), "Idempotency-Key": uuid.uuid4().hex},
        )
    assert resposta.status_code == 422 and "sem nome" in resposta.text, resposta.text
    assert sefin.chamadas["emitir"] == 0
