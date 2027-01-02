"""`GET /v2/capacidades` por UF, município, ambiente e data (ONB-003, ONB-133), o preflight dos modelos da NFS-e e as
recusas `MUNICIPIO_NAO_ADERENTE` e `MUNICIPIO_SEM_DRIVER` (ONB-080), pela rota e com PostgreSQL real."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from app.core.fiscal import hoje_em_brasilia
from app.danfse import localidades
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import Invoice
from app.db.models.municipio import ProvedorNFSe
from app.db.models.tenant import TenantFiscalConfig
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfse import emissao_municipal
from app.nfse.atendimento import atendimento
from sqlalchemy import func, select, update

from tests.apoio_abrasf204 import FONTE_FICTICIA
from tests.apoio_emissao_municipal import registrar_municipio, remover_municipio
from tests.contrato_v2_transportes_comum import referencia
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import CNPJ as CNPJ_TESTE

GOIANIA = "5208707"  # aderente ao Emissor Nacional desde 31/12/2025, na planilha
FORTALEZA = "2304400"  # conveniado, sem Emissor Nacional
SEM_PAR = "5203500"  # sem a tabela de equivalência, a grafia não casa com a do IBGE
#: Muquém do São Francisco (BA) e Graccho Cardoso (SE): na planilha, sem data de início de vigência.
SEM_VIGENCIA = ("2922250", "2802601")


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    return await tenant_com_escopo(cliente)


@pytest.fixture
async def sem_fortaleza(sessao_db):
    """`municipios_nfse` não é truncada entre testes."""
    await remover_municipio(sessao_db, FORTALEZA)
    yield
    await remover_municipio(sessao_db, FORTALEZA)


async def _capacidades(cliente, tenant, status: int = 200, **filtros: Any) -> dict[str, Any]:
    resposta = await cliente.get("/v2/capacidades", params=filtros, headers=tenant["cabecalho"])
    assert resposta.status_code == status, resposta.text
    return resposta.json()


async def _nfse(cliente, tenant, **filtros: Any) -> dict[str, Any]:
    return (await _capacidades(cliente, tenant, **filtros))["nfse_no_municipio"]


def _modelo(corpo: dict[str, Any], slug: str) -> dict[str, Any]:
    return next(m for m in corpo["modelos"] if m["modelo"] == slug)


async def _configurar(cliente, sessao, tenant, municipio: str, *, confirmado: bool, **campos: Any):
    corpo = {
        "municipio_ibge": municipio,
        "ambiente": "homologacao",
        "simples_nacional": False,
        "regime_tributario": 3,
        "cnpj_prestador": CNPJ_TESTE,
        **campos,
    }
    resposta = await cliente.put("/v1/me/config-fiscal", json=corpo, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    if confirmado:
        await sessao.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["tenant"]["id"]))
            .values(aderente_confirmado_em=datetime.now(UTC), aderente_fonte=FONTE_FICTICIA)
        )
        await sessao.commit()


# --------------------------------------------------------------------------------- município


async def test_onb_133_municipio_aderente_sai_nacional_com_a_base(cliente, tenant) -> None:
    corpo = await _capacidades(cliente, tenant, municipio=GOIANIA)
    dados = corpo["nfse_no_municipio"]
    assert (dados["emissao"], dados["uf"], dados["nome"]) == ("nacional", "GO", "Goiânia")
    assert "planilha" in dados["base"] and "municipios-nfse.json" in dados["fonte"]
    assert dados["pendencia"] is None and dados["codigo"] is None
    assert corpo["filtros"]["uf"] == "GO" and corpo["filtros"]["ambiente"] == "homologacao"
    assert _modelo(corpo, "nfse-nacional")["atende_o_municipio"] is True
    assert _modelo(corpo, "nfse-municipal")["atende_o_municipio"] is False
    assert _modelo(corpo, "nfe")["atende_o_municipio"] is None

    # Em produção a emissão exige o parâmetro confirmado na configuração: a planilha sozinha não basta.
    producao = await _nfse(cliente, tenant, municipio=GOIANIA, ambiente="producao")
    assert producao["codigo"] == "NFSE_ROTA_INDEFINIDA"
    assert producao["pendencia"].startswith("PARAMETRO_MUNICIPAL")


async def test_onb_133_municipio_sem_caminho_e_com_driver(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    corpo = await _capacidades(cliente, tenant, municipio=FORTALEZA)
    sem = corpo["nfse_no_municipio"]
    assert (sem["emissao"], sem["codigo"]) == ("municipal_sem_driver", "MUNICIPIO_SEM_DRIVER")
    assert sem["pendencia"].startswith("CONTRATO_MUNICIPAL")
    assert {
        _modelo(corpo, m)["atende_o_municipio"] for m in ("nfse-nacional", "nfse-municipal")
    } == {False}

    await registrar_municipio(sessao_db, FORTALEZA, provedor=ProvedorNFSe.GINFES)
    outro = await _nfse(cliente, tenant, municipio=FORTALEZA)
    assert (outro["emissao"], outro["codigo"]) == ("municipal_sem_driver", "MUNICIPIO_SEM_DRIVER")

    await registrar_municipio(sessao_db, FORTALEZA)
    corpo = await _capacidades(cliente, tenant, municipio=FORTALEZA)
    com = corpo["nfse_no_municipio"]
    assert (com["emissao"], com["fonte"]) == ("municipal_com_driver", FONTE_FICTICIA)
    assert _modelo(corpo, "nfse-municipal")["atende_o_municipio"] is True
    # A planilha diz o caminho; a emissão ainda pede o parâmetro confirmado.
    assert com["codigo"] == "NFSE_ROTA_INDEFINIDA"

    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=False)
    assert await _nfse(cliente, tenant, municipio=FORTALEZA) == com
    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=True)
    confirmado = await _nfse(cliente, tenant, municipio=FORTALEZA)
    assert (confirmado["emissao"], confirmado["pendencia"], confirmado["codigo"]) == (
        "municipal_com_driver",
        None,
        None,
    )
    # Registro não homologado não atende produção.
    producao = await _nfse(cliente, tenant, municipio=FORTALEZA, ambiente="producao")
    assert (producao["emissao"], producao["codigo"]) == (
        "municipal_sem_driver",
        "NFSE_MUNICIPIO_NAO_HOMOLOGADO",
    )


async def test_onb_133_credencial_sem_mecanismo_nao_aparece_como_driver(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    await registrar_municipio(sessao_db, FORTALEZA, exige_credencial_municipal=True)
    dados = await _nfse(cliente, tenant, municipio=FORTALEZA)
    assert (dados["emissao"], dados["codigo"]) == (
        "municipal_sem_driver",
        "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO",
    )


async def test_onb_133_o_que_a_fonte_nao_diz_sai_indefinido(cliente, tenant, monkeypatch) -> None:
    from app.cadastro import municipios

    monkeypatch.setattr(municipios, "_equivalencias", dict)
    sem_par = await _capacidades(cliente, tenant, municipio=SEM_PAR)
    dados = sem_par["nfse_no_municipio"]
    assert dados["emissao"] == "indefinida" and dados["pendencia"].startswith("ADESAO_MUNICIPAL")
    assert {
        _modelo(sem_par, m)["atende_o_municipio"] for m in ("nfse-nacional", "nfse-municipal")
    } == {None}
    # A planilha só descreve Goiânia a partir de 31/12/2025.
    antes = await _nfse(cliente, tenant, municipio=GOIANIA, data="2025-12-30")
    assert antes["emissao"] == "indefinida" and "2025-12-31" in antes["base"]
    no_dia = await _nfse(cliente, tenant, municipio=GOIANIA, data="2025-12-31")
    assert no_dia["emissao"] == "nacional"
    # Fora da produção a emissão nacional segue sem o par confirmado: nenhum código de recusa.
    assert (dados["codigo"], antes["codigo"]) == (None, None)
    producao = await _nfse(cliente, tenant, municipio=SEM_PAR, ambiente="producao")
    assert producao["codigo"] == "NFSE_ROTA_INDEFINIDA"


@pytest.mark.parametrize("municipio", SEM_VIGENCIA)
async def test_onb_133_planilha_sem_inicio_de_vigencia_e_indefinida(
    cliente, tenant, municipio
) -> None:
    """Nunca 500: sem a data de início, a fonte não diz desde quando, e a pendência fica nomeada."""
    dados = await _nfse(cliente, tenant, municipio=municipio)
    assert dados["emissao"] == "indefinida" and "início de vigência" in dados["base"]
    assert dados["pendencia"].startswith("VIGENCIA_ADESAO") and dados["codigo"] is None
    producao = await _nfse(cliente, tenant, municipio=municipio, ambiente="producao")
    assert producao["codigo"] == "NFSE_ROTA_INDEFINIDA"


async def test_onb_133_todo_municipio_do_ibge_responde_sem_erro(sessao_db) -> None:
    """Toda a tabela do IBGE contra a planilha: resposta para cada um, e pendência quando a fonte não diz."""
    codigos = sorted(localidades._tabela())
    for codigo in codigos:
        dados = await atendimento(
            sessao_db,
            codigo_ibge=codigo,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            quando=date(2026, 12, 23),
            config=None,
        )
        assert dados is not None, codigo
        assert dados.emissao != "indefinida" or dados.pendencia, codigo
    assert len(codigos) > 5000


async def test_onb_133_regime_do_tenant_decide_pela_data(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    """ME/EPP do Simples: nacional a partir da competência 11/2026, com o município fora do Emissor Nacional."""
    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=True, simples_nacional=True)
    antes = await _nfse(cliente, tenant, municipio=FORTALEZA, data="2026-10-31")
    depois = await _nfse(cliente, tenant, municipio=FORTALEZA, data="2026-11-01")
    assert antes["emissao"] == "municipal_sem_driver"
    assert depois["emissao"] == "nacional" and "Simples" in depois["base"]
    assert depois["fonte"] == FONTE_FICTICIA


async def test_onb_133_regime_da_data_e_nao_o_atual_decide_o_atendimento(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    """Fora do Simples desde este mês; ME/EPP antes: em 11/2026 o atendimento é o do regime de então (nacional)."""
    inicio = hoje_em_brasilia().replace(day=1)
    await _configurar(
        cliente,
        sessao_db,
        tenant,
        FORTALEZA,
        confirmado=True,
        regime_inicio=inicio.isoformat(),
        regimes_anteriores=[
            {
                "inicio": "2020-01-01",
                "fim": (inicio - timedelta(days=1)).isoformat(),
                "simples_nacional": True,
                "optante_mei": False,
            }
        ],
    )
    assert (await _nfse(cliente, tenant, municipio=FORTALEZA, data="2026-11-15"))[
        "emissao"
    ] == "nacional"
    assert (await _nfse(cliente, tenant, municipio=FORTALEZA))["emissao"] == "municipal_sem_driver"


async def test_onb_080_preflight_da_municipal_usa_o_regime_do_cadastro(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    """MEI no cadastro: a NFS-e sai pelo Emissor Nacional, e o preflight da municipal diz isso (E0039)."""
    await _configurar(
        cliente,
        sessao_db,
        tenant,
        FORTALEZA,
        confirmado=True,
        simples_nacional=True,
        optante_mei=True,
    )
    item = await _preflight(cliente, tenant, "nfse-municipal", FORTALEZA)
    assert (item["situacao"], item["codigo"]) == ("falta", "PEDIDO_INVALIDO"), item
    assert "Emissor Nacional" in item["detalhe"]


async def test_onb_003_a_configuracao_de_outro_tenant_nao_decide(
    cliente, sessao_db, tenant, sem_fortaleza
) -> None:
    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=True, simples_nacional=True)
    vizinho = await tenant_com_escopo(cliente)
    assert (await _nfse(cliente, tenant, municipio=FORTALEZA))["emissao"] == "nacional"
    assert (await _nfse(cliente, vizinho, municipio=FORTALEZA))["emissao"] == "municipal_sem_driver"


# ------------------------------------------------------------------------- UF, ambiente e data


@pytest.mark.parametrize(
    ("filtros", "trecho"),
    [
        ({"uf": "ZZ"}, "UF desconhecida"),
        ({"municipio": "9999999"}, "tabela do IBGE"),
        ({"municipio": GOIANIA, "uf": "SP"}, "não é a do município"),
    ],
)
async def test_onb_003_filtro_invalido_e_recusado(cliente, tenant, filtros, trecho) -> None:
    corpo = await _capacidades(cliente, tenant, 422, **filtros)
    assert corpo["codigo"] == "PEDIDO_INVALIDO" and trecho in corpo["detail"]


@pytest.mark.parametrize("filtros", [{"data": "19/12/2026"}, {"municipio": "52"}, {"uf": "G"}])
async def test_onb_003_filtro_fora_do_formato_nao_e_ignorado(cliente, tenant, filtros) -> None:
    await _capacidades(cliente, tenant, 422, **filtros)


async def test_onb_003_servicos_da_uf_e_do_ambiente(cliente, sessao_db, tenant) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="57",
            ambiente="2",
            servico=ServicoSefaz.CTE_STATUS,
            url="https://cte.invalid/ws",
            fonte_url="https://cte.invalid/fonte",
        )
    )
    await sessao_db.commit()
    go = await _capacidades(cliente, tenant, uf="go")
    assert go["filtros"]["uf"] == "GO" and go["nfse_no_municipio"] is None
    assert _modelo(go, "cte")["servicos_registrados"] == ["CTeStatusServico"]
    assert _modelo(go, "dce")["servicos_registrados"] is None
    producao = await _capacidades(cliente, tenant, uf="GO", ambiente="producao")
    assert _modelo(producao, "cte")["servicos_registrados"] == []
    assert _modelo(await _capacidades(cliente, tenant), "cte")["servicos_registrados"] is None


async def test_onb_090_leiaute_pela_data_e_pelo_ambiente(cliente, tenant) -> None:
    async def versao(**filtros: Any) -> str:
        corpo = await _capacidades(cliente, tenant, **filtros)
        return _modelo(corpo, "nfse-nacional")["leiaute"]["versao"]

    assert await versao() == "1.02"  # a Produção Restrita só recebe o 1.02 (ADR 0017)
    # Início do 1.02 em produção pela notícia das releases da NT 009 (DECISOES, 2026-12-31).
    assert await versao(ambiente="producao", data="2026-12-07") == "1.01"
    assert await versao(ambiente="producao", data="2026-12-08") == "1.02"

    hoje = _modelo(await _capacidades(cliente, tenant), "nfe")["leiaute"]
    assert (hoje["vigencia"], hoje["pendencia"]) == ("vigente", None)
    # A vigência é a da tabela (`app/contrato_v2/vigencia.py`): o PL_010i vale em homologação desde 07/12/2026, com a
    # fonte, e antes dele a tabela não tem pacote: `desconhecida`, com o pacote instalado e a pendência.
    depois = _modelo(await _capacidades(cliente, tenant, data="2030-01-01"), "nfe")["leiaute"]
    assert (depois["vigencia"], depois["pacote"], depois["pendencia"]) == (
        "vigente",
        "PL_010i",
        None,
    )
    assert "NT 2025.002-RTC" in depois["base"]
    antes = _modelo(await _capacidades(cliente, tenant, data="2026-12-01"), "nfe")["leiaute"]
    assert antes["vigencia"] == "desconhecida" and antes["versao"] == "4.00"
    assert antes["pendencia"].startswith("VIGENCIA_DO_LEIAUTE")
    assert _modelo(await _capacidades(cliente, tenant), "gtve")["leiaute"] is None


async def test_onb_003_evento_com_inicio_por_ambiente(cliente, tenant) -> None:
    async def vinculacao(**filtros: Any) -> tuple[Any, Any]:
        corpo = await _capacidades(cliente, tenant, **filtros)
        evento = next(
            e for e in _modelo(corpo, "nfcom")["eventos"] if e["tipo"] == "vinculacao_pagamento"
        )
        return evento["vigente_desde"], evento["vigente_na_data"]

    assert await vinculacao(data="2026-04-06") == ("2026-04-06", True)
    assert await vinculacao(data="2026-04-06", ambiente="producao") == ("2026-05-04", False)
    cancelamento = _modelo(await _capacidades(cliente, tenant), "nfcom")["eventos"][0]
    assert (cancelamento["vigente_desde"], cancelamento["vigente_na_data"]) == (None, None)


# ------------------------------------------------------------------------ recusas e preflight


async def _emitir_nacional(cliente, tenant, municipio: str):
    ref = referencia()
    return await cliente.post(
        "/v2/nfse-nacional/documentos",
        json={
            "referencia": ref,
            "ambiente": "homologacao",
            "calculo": {"id": "snap-1", "motor": "m", "arredondamento": "r"},
            "valor": "100.00",
            "descricao": "Suporte técnico",
            "municipio_ibge": municipio,
        },
        headers={**tenant["cabecalho"], "Idempotency-Key": ref},
    )


async def _preflight(cliente, tenant, modelo: str, municipio: str) -> dict[str, Any]:
    resposta = await cliente.get(
        "/v2/preflight",
        params={
            "modelo": modelo,
            "ambiente": "homologacao",
            "cnpj": CNPJ_TESTE,
            "municipio": municipio,
        },
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    return next(i for i in resposta.json()["itens"] if i["item"] == "cadastro_municipal")


@pytest.mark.parametrize("confirmado", [True, False])
async def test_onb_080_133_municipio_nao_aderente_na_emissao_e_no_preflight(
    cliente, sessao_db, tenant, sem_fortaleza, confirmado
) -> None:
    """Com o parâmetro confirmado ou só pela planilha: a SEFIN recusaria com E0312, e aqui nada é gravado nem enviado."""
    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=confirmado)
    recusa = await _emitir_nacional(cliente, tenant, FORTALEZA)
    assert recusa.status_code == 422, recusa.text
    corpo = recusa.json()
    assert corpo["codigo"] == "MUNICIPIO_NAO_ADERENTE" and FORTALEZA in corpo["detail"]
    assert "/v2/nfse-municipal/documentos" in corpo["proxima_acao"]
    assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 0

    item = await _preflight(cliente, tenant, "nfse-nacional", FORTALEZA)
    assert (item["codigo"], item["bloqueia"]) == ("MUNICIPIO_NAO_ADERENTE", True)
    assert item["proxima_acao"] == corpo["proxima_acao"]


async def test_onb_080_133_municipio_sem_driver_no_preflight(
    cliente, sessao_db, tenant, sem_fortaleza, monkeypatch
) -> None:
    await _configurar(cliente, sessao_db, tenant, FORTALEZA, confirmado=True)
    sem = await _preflight(cliente, tenant, "nfse-municipal", FORTALEZA)
    assert (sem["codigo"], sem["dependencia"]) == ("MUNICIPIO_SEM_DRIVER", "CONTRATO_MUNICIPAL")
    assert "prefeitura" in sem["proxima_acao"]

    # Em homologação o registro não precisa ter passado por emissão real: é a regra da emissão.
    await registrar_municipio(sessao_db, FORTALEZA)
    # Sem `incentivo_fiscal` a emissão recusa (o RPS o exige e o corpo não o tem): o preflight diz o mesmo.
    sem_incentivo = await _preflight(cliente, tenant, "nfse-municipal", FORTALEZA)
    assert (sem_incentivo["situacao"], sem_incentivo["codigo"]) == ("falta", "PEDIDO_INVALIDO")
    assert "`incentivo_fiscal`" in sem_incentivo["detalhe"]
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={"incentivo_fiscal": False}))
    await sessao_db.commit()
    pronto = await _preflight(cliente, tenant, "nfse-municipal", FORTALEZA)
    assert (pronto["situacao"], pronto["codigo"]) == ("ok", None)

    await registrar_municipio(sessao_db, FORTALEZA, exige_credencial_municipal=True)
    monkeypatch.setattr(emissao_municipal, "CREDENCIAL_SUPORTADA", True)
    credencial = await _preflight(cliente, tenant, "nfse-municipal", FORTALEZA)
    assert credencial["codigo"] == "CREDENCIAL_MUNICIPAL_AUSENTE"


async def test_onb_133_preflight_do_modelo_errado_para_a_rota(cliente, sessao_db, tenant) -> None:
    await _configurar(cliente, sessao_db, tenant, GOIANIA, confirmado=False)
    nacional = await _preflight(cliente, tenant, "nfse-nacional", GOIANIA)
    assert nacional["situacao"] == "ok"
    indefinida = await _preflight(cliente, tenant, "nfse-municipal", GOIANIA)
    assert (indefinida["codigo"], indefinida["bloqueia"]) == ("NFSE_ROTA_INDEFINIDA", True)

    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            aderente_emissor_nacional=True, aderente_confirmado_em=datetime.now(UTC)
        )
    )
    await sessao_db.commit()
    outra = await _preflight(cliente, tenant, "nfse-municipal", GOIANIA)
    assert outra["codigo"] == "PEDIDO_INVALIDO" and "nfse-nacional" in outra["detalhe"]


async def test_onb_133_preflight_em_producao_sem_parametro_confirmado(
    cliente, sessao_db, tenant
) -> None:
    await _configurar(cliente, sessao_db, tenant, GOIANIA, confirmado=False, ambiente="producao")
    config = await sessao_db.scalar(select(TenantFiscalConfig))
    assert config.ambiente is AmbienteFiscal.PRODUCAO
    for modelo in ("nfse", "nfse-nacional"):
        resposta = await cliente.get(
            "/v2/preflight",
            params={
                "modelo": modelo,
                "ambiente": "producao",
                "cnpj": CNPJ_TESTE,
                "municipio": GOIANIA,
            },
            headers=tenant["cabecalho"],
        )
        itens = {i["item"]: i for i in resposta.json()["itens"]}
        assert itens["cadastro_municipal"]["codigo"] == "NFSE_ROTA_INDEFINIDA"
        assert itens["ambiente"]["situacao"] == "falta"


def test_onb_133_nao_aderente_sem_inicio_de_vigencia_nao_decide(monkeypatch) -> None:
    """Planilha que diz "não aderente" sem a data: não decide a recusa da emissão, nem quebra."""
    from types import SimpleNamespace

    from app.cadastro import municipios
    from app.nfse import atendimento as modulo

    sem_data = municipios.Municipio(
        "CE", "FORTALEZA", "0" * 14, "Conveniado", False, False, None, ""
    )
    monkeypatch.setattr(municipios, "por_ibge", lambda _codigo: sem_data)
    config = SimpleNamespace(municipio_ibge=FORTALEZA)
    assert modulo._nao_aderente(config) is False  # type: ignore[arg-type]
    com_data = municipios.Municipio(
        "CE", "FORTALEZA", "0" * 14, "Conveniado", False, False, None, "01/01/2026"
    )
    monkeypatch.setattr(municipios, "por_ibge", lambda _codigo: com_data)
    assert modulo._nao_aderente(config) is True  # type: ignore[arg-type]
