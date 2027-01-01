"""Papel de treino (`POST /v2/{modelo}/previa`): o PDF do pedido, sem transmitir, sem A1, sem número e sem gravar."""

from __future__ import annotations

import copy
import re
import uuid
from io import BytesIO
from typing import Any

import pytest
import redis.asyncio as redis_asyncio
from app.api.v1 import nfe_emissao
from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.previa import (
    URL_QR_PREVIA,
    certificado_descartavel,
    chave_de_previa,
    para_impresso,
)
from app.core.config import Settings, get_settings
from app.danfe import ErroRepresentacao
from app.db.base import Base
from app.db.models.consumidor import Empresa, Estabelecimento
from app.db.models.tenant import TenantFiscalConfig
from app.nfe.transporte import ClienteSefaz
from app.nfe.validacao import ErroValidacaoNFe
from app.nfse import factory
from pypdf import PdfReader
from sqlalchemy import select, text, update

from notasbr.cadastros import CnpjAlfanumericoNaoAceito
from notasbr.chave import ChaveAcesso
from tests import contrato_v2_comum, contrato_v2_nfse_comum, contrato_v2_transportes_comum
from tests.impressos_comum import ler_paginas, marcas
from tests.nfe_comum import tenant_com_escopo
from tests.test_emissoes_grupos_nt009 import GRUPOS
from tests.test_emissoes_ramos import EXTRA_IBS_CBS

FAIXA = "SEM VALOR FISCAL"
#: O tipo do documento e o caminho da prévia.
TRANSPORTES = contrato_v2_transportes_comum.MODELOS


@pytest.fixture
def sem_transporte(app_teste, monkeypatch):
    """Todo caminho até um autorizador falha se for chamado (além da trava de socket da suíte toda)."""

    def _proibido(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a prévia tentou falar com um autorizador")

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = _proibido
    monkeypatch.setattr(ClienteSefaz, "enviar", _proibido, raising=False)
    monkeypatch.setattr(factory, "cliente_sefin", _proibido)
    yield
    app_teste.dependency_overrides.clear()


@pytest.fixture
async def chave_api(cliente, sem_transporte) -> dict[str, str]:
    """Empresa com escopo de emissão, sem certificado, sem endpoint e sem nada cadastrado."""
    return (await tenant_com_escopo(cliente))["cabecalho"]


async def retrato(sessao) -> dict[str, Any]:
    """O conteúdo de cada tabela do banco e de cada chave do Redis: contagem e resumo das linhas."""
    tabelas = {}
    for tabela in Base.metadata.sorted_tables:
        tabelas[tabela.name] = (
            await sessao.execute(
                text(
                    f"SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) "
                    f'FROM "{tabela.name}" t'
                )
            )
        ).one()
    await sessao.rollback()
    banco = redis_asyncio.from_url(get_settings().redis_url)
    try:
        chaves = sorted([chave async for chave in banco.scan_iter()])
    finally:
        await banco.aclose()
    return {"tabelas": {nome: tuple(linha) for nome, linha in tabelas.items()}, "redis": chaves}


#: Contador de requisições autenticadas do consumidor, que a autenticação soma em toda rota, até num GET.
DA_AUTENTICACAO = "uso_consumidor"


def nada_mudou(antes: dict[str, Any], depois: dict[str, Any]) -> None:
    mudadas = {
        nome: (antes["tabelas"][nome], linha)
        for nome, linha in depois["tabelas"].items()
        if antes["tabelas"][nome] != linha and nome != DA_AUTENTICACAO
    }
    assert not mudadas
    assert depois["redis"] == antes["redis"]


def mesmo_erro(previa, emissao) -> None:
    """Status e corpo iguais; só o endereço pedido (`instance`) muda."""
    assert emissao.status_code >= 400, emissao.text
    assert previa.status_code == emissao.status_code, (previa.text, emissao.text)
    da_previa, da_emissao = previa.json(), emissao.json()
    da_previa.pop("instance", None)
    da_emissao.pop("instance", None)
    assert da_previa == da_emissao


def texto_do_pdf(conteudo: bytes) -> str:
    return " ".join(pagina.extract_text() for pagina in PdfReader(BytesIO(conteudo)).pages)


def conferir_papel(resposta) -> str:
    """É PDF, sem cache, com a faixa em toda folha; devolve o texto impresso."""
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/pdf"
    assert resposta.headers["cache-control"] == "no-store"
    paginas = ler_paginas(resposta.content)
    assert all(any(m.texto == FAIXA for m in marcas(pagina)) for pagina in paginas)
    escrito = texto_do_pdf(resposta.content)
    assert "SEM PROTOCOLO" not in escrito
    # Nada marcado como simulado nem texto de dublê: o papel é o do documento real.
    assert not re.search(r"simulad[oa]s?\b|dubl[eê]", escrito.replace(FAIXA, ""), re.I), escrito
    assert "Campos não encontrados" not in escrito
    return escrito


def chaves_impressas(escrito: str) -> set[str]:
    corrido = re.sub(r"(?<=\d{4}) (?=\d{4})", "", escrito)
    return set(re.findall(r"(?<!\d)\d{44}(?!\d)", corrido))


def conferir_chave(escrito: str, modelo: str) -> None:
    """A chave do próprio documento (as dos documentos que ele transporta saem como vieram)."""
    achadas = [c for c in chaves_impressas(escrito) if ChaveAcesso.parse(c).modelo == modelo]
    assert achadas
    for chave in achadas:
        assert chave[4:6] == "00", chave
        assert ChaveAcesso.parse(chave).valor == chave  # DV correto


# ---------------------------------------------------------------------------- NF-e e NFC-e


def pedido_nfe(ambiente: str = "homologacao", **extra: Any) -> dict[str, Any]:
    return contrato_v2_comum.pedido(ambiente=ambiente, **extra)


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
async def test_nfe_sem_certificado_em_qualquer_ambiente_sem_gravar(
    cliente, sessao_db, chave_api, ambiente
) -> None:
    antes = await retrato(sessao_db)
    resposta = await cliente.post("/v2/nfe/previa", json=pedido_nfe(ambiente), headers=chave_api)
    escrito = conferir_papel(resposta)
    conferir_chave(escrito, "55")
    nada_mudou(antes, await retrato(sessao_db))


@pytest.mark.parametrize("formato", ["a4", "simplificado"])
async def test_nfe_nos_formatos_do_impresso(cliente, chave_api, formato) -> None:
    resposta = await cliente.post(
        "/v2/nfe/previa", params={"formato": formato}, json=pedido_nfe(), headers=chave_api
    )
    escrito = conferir_papel(resposta)
    conferir_chave(escrito, "55")
    # Sem número no pedido, o papel leva o 1: nenhum é reservado.
    assert {int(ChaveAcesso.parse(c).numero) for c in chaves_impressas(escrito)} == {1}


@pytest.mark.parametrize("largura", [58, 80])
async def test_nfce_na_largura_da_bobina(cliente, sessao_db, chave_api, largura) -> None:
    antes = await retrato(sessao_db)
    resposta = await cliente.post(
        "/v2/nfce/previa",
        params={"largura": largura},
        json=contrato_v2_comum.pedido_nfce(ambiente="homologacao"),
        headers=chave_api,
    )
    escrito = conferir_papel(resposta)
    conferir_chave(escrito, "65")
    pagina = ler_paginas(resposta.content)[0]
    assert round(pagina.largura / 72 * 25.4) == largura
    nada_mudou(antes, await retrato(sessao_db))


async def test_numero_do_pedido_sai_no_papel(cliente, chave_api) -> None:
    resposta = await cliente.post(
        "/v2/nfe/previa",
        json=pedido_nfe(numero=4321, finalidade_numero="migracao", serie=7),
        headers=chave_api,
    )
    (chave,) = chaves_impressas(conferir_papel(resposta))
    assert int(ChaveAcesso.parse(chave).numero) == 4321


async def test_qr_code_da_previa_nao_leva_a_consulta(cliente, chave_api, monkeypatch) -> None:
    from app.api.v2 import previa

    vistos: list[bytes] = []

    def _espia(assinado: bytes) -> bytes:
        impresso = para_impresso(assinado)
        vistos.append(impresso)
        return impresso

    monkeypatch.setattr(previa, "para_impresso", _espia)
    resposta = await cliente.post(
        "/v2/nfce/previa",
        json=contrato_v2_comum.pedido(ambiente="producao", nfce={}),
        headers=chave_api,
    )
    assert resposta.status_code == 200, resposta.text
    (xml,) = vistos
    assert f"<qrCode>{URL_QR_PREVIA}</qrCode>".encode() in xml
    assert b"Signature" not in xml and b"protNFe" not in xml


@pytest.mark.parametrize(
    "trocas",
    [
        {"total": {"vNF_cents": 1}},
        {"itens": []},
        {"tpEmis": "9"},
        {"serie": 1000},
    ],
)
async def test_mesmo_erro_da_emissao_nfe(cliente, tenant_pronto, trocas) -> None:
    corpo = pedido_nfe(**trocas)
    emissao = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers=contrato_v2_comum.cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    previa = await cliente.post("/v2/nfe/previa", json=corpo, headers=tenant_pronto["cabecalho"])
    mesmo_erro(previa, emissao)


async def test_fora_do_xsd_e_recusado_como_na_emissao(cliente, chave_api) -> None:
    corpo = pedido_nfe()
    corpo["emitente"]["ie"] = "NAO-E-IE-123456789012345"
    resposta = await cliente.post("/v2/nfe/previa", json=corpo, headers=chave_api)
    assert resposta.status_code == 422, resposta.text


async def test_formato_e_largura_que_nao_cabem(cliente, chave_api) -> None:
    for parametros in ({"formato": "cupom"}, {"largura": 58}):
        resposta = await cliente.post(
            "/v2/nfe/previa", params=parametros, json=pedido_nfe(), headers=chave_api
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_modelo_sem_motor_generico(cliente, chave_api) -> None:
    resposta = await cliente.post("/v2/nfcom/previa", json=pedido_nfe(), headers=chave_api)
    emissao_equivalente = resposta.json()["codigo"]
    assert (resposta.status_code, emissao_equivalente) == (409, "CAPACIDADE_INDISPONIVEL")


# ---------------------------------------------------------------------------- CT-e e MDF-e


@pytest.mark.parametrize("modelo", TRANSPORTES)
@pytest.mark.parametrize("ambiente", ["homologacao", "producao"])
async def test_transporte_sem_certificado_e_sem_gravar(
    cliente, sessao_db, chave_api, modelo, ambiente
) -> None:
    corpo = contrato_v2_transportes_comum.pedido(modelo, ambiente=ambiente)
    antes = await retrato(sessao_db)
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    conferir_chave(conferir_papel(resposta), contrato_v2_transportes_comum.CODIGO[modelo])
    nada_mudou(antes, await retrato(sessao_db))


async def test_transporte_recusa_como_a_emissao(cliente, chave_api) -> None:
    corpo = contrato_v2_transportes_comum.pedido("cte", ambiente="simulacao", tipo_emissao="7")
    resposta = await cliente.post("/v2/cte/previa", json=corpo, headers=chave_api)
    assert resposta.status_code == 422, resposta.text
    assert "SVC" in resposta.json()["detail"]


@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_transporte_com_campos_nas_tags(cliente, chave_api, modelo) -> None:
    exemplo = {
        "cte": exemplos_transporte.CTE,
        "cteos": exemplos_transporte.CTEOS,
        "cte-simplificado": exemplos_transporte.CTE_SIMPLIFICADO,
        "mdfe": exemplos_transporte.MDFE,
    }[modelo]
    corpo = {
        **copy.deepcopy(exemplo),
        "referencia": contrato_v2_transportes_comum.referencia(),
        "ambiente": "homologacao",
    }
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    conferir_chave(conferir_papel(resposta), contrato_v2_transportes_comum.CODIGO[modelo])


# ---------------------------------------------------------------------------- NFS-e


@pytest.fixture
async def com_config(cliente, app_teste, chave_api) -> dict[str, str]:
    """Configuração fiscal do município, ainda sem certificado."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="sefin"
    )
    dono = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": False,
            "regime_tributario": 3,
            "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "cnpj_prestador": contrato_v2_nfse_comum.CNPJ,
        },
        headers=chave_api,
    )
    assert dono.status_code == 200, dono.text
    return chave_api


ENDERECO = {
    "xLgr": "Rua das Flores",
    "nro": "100",
    "xBairro": "Centro",
    "endNac": {"cMun": contrato_v2_nfse_comum.MUNICIPIO, "CEP": "01001000"},
}
#: O que só a prévia aceita no corpo obsoleto, que não diz quem emite.
PAPEL = {"emitente_do_papel": {"xNome": "Barbearia Exemplo Ltda", "end": ENDERECO}}


def nota(**trocas: Any) -> dict[str, Any]:
    """O corpo do leiaute com o endereço de quem emite, que o papel precisa."""
    return contrato_v2_nfse_comum.corpo(**{"emitente__end": ENDERECO, **trocas})


def antigo() -> dict[str, Any]:
    return {
        "referencia": contrato_v2_transportes_comum.referencia(),
        "ambiente": "homologacao",
        "valor": "150.50",
        "calculo": contrato_v2_nfse_comum.corpo()["calculo"],
        "descricao": "Corte e barba",
        "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
        "tomador_documento": "11144477735",
        "tomador_nome": "Ana Silva",
    }


@pytest.mark.parametrize("novo", [True, False], ids=["leiaute", "obsoleto"])
async def test_nfse_sem_certificado_e_sem_gravar(cliente, sessao_db, com_config, novo) -> None:
    corpo = nota() if novo else {**antigo(), **PAPEL}
    antes = await retrato(sessao_db)
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    escrito = conferir_papel(resposta)
    assert "11.222.333/0001-81" in escrito
    assert ("EMPRESA DE TESTE LTDA" if novo else "Barbearia Exemplo Ltda") in escrito
    assert "Rua das Flores, 100" in escrito
    # A descrição nacional do código é da SEFIN: o papel não a inventa.
    assert "Código de tributação nacional" not in escrito
    nada_mudou(antes, await retrato(sessao_db))


async def test_nfse_chave_com_mes_00_e_qr_da_previa(cliente, com_config, monkeypatch) -> None:
    from app.api.v2 import previa
    from app.danfse import service

    vistos = []
    real = service.gerar_danfse

    def _espia(dados, **kwargs):
        vistos.append(dados)
        return real(dados, **kwargs)

    monkeypatch.setattr(service, "gerar_danfse", _espia)
    assert previa.gerar_do_xml is service.gerar_do_xml
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=nota(), headers=com_config)
    assert resposta.status_code == 200, resposta.text
    (dados,) = vistos
    assert dados.qr_code_url == URL_QR_PREVIA
    # Chave da NFS-e: município(7) ambGer(1) tpInsc(1) inscrição(14) nNFSe(13) AAMM(4) código(9) DV(1).
    assert dados.chave_acesso[38:40] == "00", dados.chave_acesso


async def test_nfse_sem_configuracao_e_o_mesmo_erro_da_emissao(cliente, chave_api) -> None:
    corpo = nota()
    emissao = await cliente.post(
        "/v2/nfse-nacional/documentos",
        json=corpo,
        headers={**chave_api, "Idempotency-Key": corpo["referencia"]},
    )
    previa = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=chave_api)
    mesmo_erro(previa, emissao)


# ---------------------------------------------------------------------------- permissão e limites


async def test_sem_escopo_de_emissao(cliente, sessao_db, sem_transporte) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "previa-leitura", "nome": "Leitura"})
    dono = {"X-API-Key": criado.json()["api_key"]}
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave", json={"escopos": ["leitura"]}, headers=dono
    )
    leitura = {"X-API-Key": rotacao.json()["api_key"]}
    for caminho, corpo in (
        ("/v2/nfe/previa", pedido_nfe()),
        ("/v2/cte/previa", contrato_v2_transportes_comum.pedido("cte")),
        ("/v2/nfse-nacional/previa", contrato_v2_nfse_comum.corpo()),
    ):
        resposta = await cliente.post(caminho, json=corpo, headers=leitura)
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_chave_sem_escopos_declarados_tambem_e_recusada(cliente, sem_transporte) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "previa-antiga", "nome": "Antiga"})
    resposta = await cliente.post(
        "/v2/nfe/previa", json=pedido_nfe(), headers={"X-API-Key": criado.json()["api_key"]}
    )
    assert resposta.status_code == 403, resposta.text


async def test_sem_chave(cliente) -> None:
    assert (await cliente.post("/v2/nfe/previa", json=pedido_nfe())).status_code == 401


async def test_nada_de_outra_empresa(cliente, tenant_pronto, sem_transporte) -> None:
    """A referência e o logo são de quem pede: o pedido de outra empresa não muda nada na prévia."""
    corpo = pedido_nfe("simulacao")
    outra = (await tenant_com_escopo(cliente))["cabecalho"]
    resposta = await cliente.post("/v2/nfe/previa", json=corpo, headers=outra)
    conferir_papel(resposta)
    # A configuração fiscal de uma empresa não serve à prévia de NFS-e de outra.
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=nota(), headers=outra)
    assert resposta.status_code >= 400


async def test_passa_pelas_vagas_dos_pdfs(cliente, chave_api, monkeypatch) -> None:
    from app.danfe import fora_do_laco

    async def _cheio(*args: Any, **kwargs: Any) -> bytes:
        raise fora_do_laco.ErroDeClienteCheio

    chamadas = []
    real = fora_do_laco.executar

    async def _conta(*args: Any, **kwargs: Any) -> Any:
        chamadas.append(args[0])
        return await real(*args, **kwargs)

    monkeypatch.setattr(fora_do_laco, "executar", _conta)
    resposta = await cliente.post("/v2/nfe/previa", json=pedido_nfe(), headers=chave_api)
    assert resposta.status_code == 200, resposta.text
    assert chamadas


def test_chave_de_previa_mantem_o_resto_e_refaz_o_dv() -> None:
    original = "52261211222333000181550010000000011000000017"[:43]
    nova = chave_de_previa(original + "0")
    assert nova[:4] == original[:4] and nova[4:6] == "00" and nova[6:43] == original[6:43]
    assert ChaveAcesso.parse(nova).valor == nova


def test_certificado_descartavel_e_um_so_por_processo() -> None:
    certificado = certificado_descartavel()
    assert certificado is certificado_descartavel()
    assert certificado.emissor == certificado.razao_social or "SEM VALOR" in certificado.emissor


async def test_nfse_em_producao_nao_exige_habilitacao(cliente, sessao_db, com_config) -> None:
    producao = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": False,
            "regime_tributario": 3,
            "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "producao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "cnpj_prestador": contrato_v2_nfse_comum.CNPJ,
        },
        headers=com_config,
    )
    assert producao.status_code == 200, producao.text
    # A rota do município conferida em fonte oficial é do cadastro, e a emissão em produção também a exige.
    sem_rota = await cliente.post(
        "/v2/nfse-nacional/previa",
        json=nota(ambiente="producao"),
        headers=com_config,
    )
    assert sem_rota.json()["codigo"] == "NFSE_ROTA_INDEFINIDA", sem_rota.text
    await sessao_db.execute(
        text(
            "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = true, "
            "aderente_confirmado_em = now()"
        )
    )
    await sessao_db.commit()
    antes = await retrato(sessao_db)
    resposta = await cliente.post(
        "/v2/nfse-nacional/previa",
        json=nota(ambiente="producao"),
        headers=com_config,
    )
    conferir_papel(resposta)
    nada_mudou(antes, await retrato(sessao_db))


async def test_impresso_que_nao_sai_e_409(cliente, chave_api, monkeypatch) -> None:
    from app.api.v2 import previa

    def _quebrado(*args: Any, **kwargs: Any) -> bytes:
        raise ErroRepresentacao("dado que o impresso exige")

    monkeypatch.setattr(previa, "gerar_representacao", _quebrado)
    resposta = await cliente.post("/v2/nfe/previa", json=pedido_nfe(), headers=chave_api)
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


@pytest.mark.parametrize("tp_emis", ["4", "7"])
async def test_nfe_em_contingencia_confere_como_a_emissao(cliente, tenant_pronto, tp_emis) -> None:
    corpo = pedido_nfe(
        tpEmis=tp_emis,
        dhCont=contrato_v2_comum.DH,
        xJust="Autorizador da UF fora do ar desde cedo",
    )
    previa = await cliente.post("/v2/nfe/previa", json=corpo, headers=tenant_pronto["cabecalho"])
    if previa.status_code == 200:
        conferir_papel(previa)
        return
    emissao = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers=contrato_v2_comum.cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    mesmo_erro(previa, emissao)


@pytest.mark.parametrize("tp_emis", ["7", "8"])
async def test_transporte_em_svc(cliente, chave_api, tp_emis) -> None:
    corpo = contrato_v2_transportes_comum.pedido(
        "cte",
        tipo_emissao=tp_emis,
        contingencia={
            "data_hora": contrato_v2_comum.DH,
            "justificativa": "Autorizador da UF fora do ar desde cedo",
        },
    )
    resposta = await cliente.post("/v2/cte/previa", json=corpo, headers=chave_api)
    assert resposta.status_code in (200, 422), resposta.text


@pytest.mark.parametrize("modelo", ["nfe", "cte"])
async def test_instalacao_em_producao(cliente, chave_api, monkeypatch, modelo) -> None:
    """A simulação é recusada na instalação em produção sem a trava ligada; a prévia não é simulação."""
    monkeypatch.setattr(get_settings(), "environment", "production")
    monkeypatch.setattr(get_settings(), "simulacao_fiscal_habilitada", False)
    corpo = (
        pedido_nfe("producao")
        if modelo == "nfe"
        else contrato_v2_transportes_comum.pedido("cte", ambiente="producao")
    )
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    conferir_papel(resposta)


async def _extra(sessao, extra: dict[str, str]) -> None:
    await sessao.execute(update(TenantFiscalConfig).values(extra=extra))
    await sessao.commit()


@pytest.mark.parametrize("valor", ["300.00", "299.00"])
async def test_nfse_confere_os_grupos_como_a_emissao(cliente, sessao_db, com_config, valor) -> None:
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": False,
            "regime_tributario": 3,
            "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "990501",
            "serie_dps": "1",
            "cnpj_prestador": contrato_v2_nfse_comum.CNPJ,
        },
        headers=com_config,
    )
    await _extra(sessao_db, EXTRA_IBS_CBS)
    corpo = {**antigo(), **PAPEL, **GRUPOS, "valor": valor}
    antes = await retrato(sessao_db)
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    if valor == "300.00":
        conferir_papel(resposta)
    else:
        assert resposta.status_code == 422, resposta.text
        assert "99.05" in resposta.text
    nada_mudou(antes, await retrato(sessao_db))


async def test_nfse_indicador_de_operacao_recusado(cliente, sessao_db, com_config) -> None:
    await _extra(sessao_db, {**EXTRA_IBS_CBS, "c_ind_op": "999999"})
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=antigo(), headers=com_config)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "NFSE_CINDOP_INVALIDO"


async def test_xml_recusado_no_xsd_sai_como_na_emissao(cliente, chave_api, monkeypatch) -> None:
    from app.api.v2 import previa

    def _fora(xml: bytes) -> None:
        raise ErroValidacaoNFe("elemento fora do leiaute")

    monkeypatch.setattr(previa, "validar_xsd", _fora)
    resposta = await cliente.post("/v2/nfe/previa", json=pedido_nfe(), headers=chave_api)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"


async def test_nfse_prestador_que_nao_e_o_do_certificado(cliente, tenant_pronto) -> None:
    """Configuração sem `cnpj_prestador` vale para o titular do A1, na prévia como na emissão."""
    dono = tenant_pronto["cabecalho"]
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": False,
            "regime_tributario": 3,
            "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=dono,
    )
    corpo = nota(emitente__CNPJ="11444777000161")
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=dono)
    assert resposta.status_code == 422, resposta.text
    assert "não é o prestador pedido" in resposta.json()["detail"]


async def test_nfse_competencia_sem_o_dia_e_o_mesmo_erro(cliente, com_config) -> None:
    corpo = {**antigo(), "competencia": "2020-01"}
    emissao = await cliente.post(
        "/v2/nfse-nacional/documentos",
        json=corpo,
        headers={**com_config, "Idempotency-Key": corpo["referencia"]},
    )
    previa = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    mesmo_erro(previa, emissao)


async def test_qr_code_fora_da_fonte_e_o_mesmo_erro(cliente, tenant_pronto) -> None:
    corpo = contrato_v2_comum.pedido(
        ambiente="homologacao", nfce={"url_qrcode": "https://exemplo.invalid/qr"}
    )
    emissao = await cliente.post(
        "/v2/nfce/documentos",
        json=corpo,
        headers=contrato_v2_comum.cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    previa = await cliente.post("/v2/nfce/previa", json=corpo, headers=tenant_pronto["cabecalho"])
    mesmo_erro(previa, emissao)


async def test_transporte_com_cnpj_alfanumerico(cliente, chave_api) -> None:
    """Letra no CNPJ: o papel sai quando o leiaute aceita, e a recusa é a de leiaute quando não aceita."""
    corpo = contrato_v2_transportes_comum.pedido("cte")
    corpo["emitente"]["cnpj"] = "12ABC34501DE35"
    resposta = await cliente.post("/v2/cte/previa", json=corpo, headers=chave_api)
    assert resposta.status_code in (200, 422), resposta.text
    if resposta.status_code == 422:
        assert resposta.json()["codigo"] in ("REGRA_LEIAUTE", "PEDIDO_INVALIDO")


async def test_assinador_que_nao_aceita_cnpj_com_letra(cliente, chave_api, monkeypatch) -> None:
    from app.api.v1 import transportes_transmissao

    def _recusa(*_a, **_k):
        raise CnpjAlfanumericoNaoAceito("este leiaute não aceita CNPJ com letra")

    monkeypatch.setattr(transportes_transmissao, "gerar_cte", _recusa)
    resposta = await cliente.post(
        "/v2/cte/previa", json=contrato_v2_transportes_comum.pedido("cte"), headers=chave_api
    )
    assert resposta.status_code == 422, resposta.text
    assert "não aceita CNPJ com letra" in resposta.json()["detail"]


async def _estabelecimento(sessao, slug_cnpj: str, *, nome: str | None, empresa: str) -> None:
    """Cadastra o estabelecimento na conta que tem a configuração fiscal."""
    dono = (await sessao.execute(select(TenantFiscalConfig.tenant_id))).scalars().first()
    raiz = Empresa(tenant_id=dono, cnpj_raiz=slug_cnpj[:8], nome=empresa)
    sessao.add(raiz)
    await sessao.flush()
    sessao.add(Estabelecimento(tenant_id=dono, empresa_id=raiz.id, cnpj=slug_cnpj, nome=nome))
    await sessao.commit()


@pytest.mark.parametrize(
    ("corpo", "grupo"),
    [
        (lambda: contrato_v2_nfse_comum.corpo(emitente__xNome=None), "emitente"),
        (antigo, "emitente_do_papel"),
    ],
    ids=["leiaute", "obsoleto"],
)
async def test_nfse_sem_nome_nem_endereco_diz_o_que_falta(
    cliente, sessao_db, com_config, corpo, grupo
) -> None:
    antes = await retrato(sessao_db)
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo(), headers=com_config)
    assert resposta.status_code == 422, resposta.text
    erro = resposta.json()
    assert erro["codigo"] == "PEDIDO_INVALIDO"
    assert erro["campo"] == f"{grupo}.xNome"
    assert f"`{grupo}.xNome`" in erro["detail"] and f"`{grupo}.end`" in erro["detail"]
    nada_mudou(antes, await retrato(sessao_db))


async def test_nfse_so_sem_endereco(cliente, com_config) -> None:
    resposta = await cliente.post(
        "/v2/nfse-nacional/previa", json=contrato_v2_nfse_comum.corpo(), headers=com_config
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["campo"] == "emitente.end"
    assert "emitente.xNome" not in resposta.json()["detail"]


async def test_nfse_municipio_do_emitente_desconhecido(cliente, com_config) -> None:
    corpo = nota(emitente__end={**ENDERECO, "endNac": {"cMun": "9999999", "CEP": "01001000"}})
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["campo"] == "emitente.end.endNac.cMun"


@pytest.mark.parametrize("com_nome", [True, False], ids=["estabelecimento", "empresa"])
async def test_nfse_nome_vem_do_cadastro_so_para_ler(
    cliente, sessao_db, com_config, com_nome
) -> None:
    await _estabelecimento(
        sessao_db,
        contrato_v2_nfse_comum.CNPJ,
        nome="Filial Cadastrada" if com_nome else None,
        empresa="Matriz Cadastrada",
    )
    antes = await retrato(sessao_db)
    resposta = await cliente.post(
        "/v2/nfse-nacional/previa",
        json=nota(emitente__xNome=None, emitente__fone="1133334444"),
        headers=com_config,
    )
    escrito = conferir_papel(resposta)
    assert ("Filial Cadastrada" if com_nome else "Matriz Cadastrada") in escrito
    nada_mudou(antes, await retrato(sessao_db))


async def test_nfse_nome_do_pedido_vale_sobre_o_cadastro(cliente, sessao_db, com_config) -> None:
    await _estabelecimento(
        sessao_db, contrato_v2_nfse_comum.CNPJ, nome="Filial Cadastrada", empresa="Matriz"
    )
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=nota(), headers=com_config)
    escrito = conferir_papel(resposta)
    assert "EMPRESA DE TESTE LTDA" in escrito and "Filial Cadastrada" not in escrito


async def test_emissao_nao_tem_o_campo_da_previa(cliente, com_config) -> None:
    corpo = {**antigo(), **PAPEL}
    resposta = await cliente.post(
        "/v2/nfse-nacional/documentos",
        json=corpo,
        headers={**com_config, "Idempotency-Key": corpo["referencia"]},
    )
    assert resposta.status_code == 422, resposta.text
    assert "emitente_do_papel" in resposta.text


async def test_nfse_nome_nunca_vem_do_cadastro_de_outra_conta(
    cliente, sessao_db, com_config
) -> None:
    outra = await tenant_com_escopo(cliente)
    dono = uuid.UUID(outra["tenant"]["id"])
    empresa = Empresa(
        tenant_id=dono, cnpj_raiz=contrato_v2_nfse_comum.CNPJ[:8], nome="Empresa Alheia"
    )
    sessao_db.add(empresa)
    await sessao_db.flush()
    sessao_db.add(
        Estabelecimento(
            tenant_id=dono,
            empresa_id=empresa.id,
            cnpj=contrato_v2_nfse_comum.CNPJ,
            nome="Filial Alheia",
        )
    )
    await sessao_db.commit()
    resposta = await cliente.post(
        "/v2/nfse-nacional/previa", json=nota(emitente__xNome=None), headers=com_config
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["campo"] == "emitente.xNome"
    assert "Alheia" not in resposta.text
