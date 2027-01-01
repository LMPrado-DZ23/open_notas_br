"""Papel de treino (`POST /v2/{modelo}/previa`): o PDF do pedido, sem transmitir, sem A1, sem número e sem gravar."""

from __future__ import annotations

import asyncio
import copy
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any

import pytest
import redis.asyncio as redis_asyncio
from app.api.v1 import nfe_emissao
from app.contingencia import regras
from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.previa import (
    URL_QR_PREVIA,
    certificado_descartavel,
    chave_de_previa,
    para_impresso,
)
from app.core.cache_por_thread import CachePorThread
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.metrics import registro
from app.cte import ErroCTe
from app.danfe import ErroRepresentacao
from app.db.base import Base
from app.db.models.consumidor import Empresa, Estabelecimento
from app.db.models.tenant import TenantFiscalConfig
from app.db.session import obter_engine, obter_sessionmaker
from app.nfe.numeracao import travar_serie_de_cpf
from app.nfe.transporte import ClienteSefaz
from app.nfe.validacao import ErroValidacaoNFe
from app.nfse import factory
from pypdf import PdfReader
from sqlalchemy import select, text, update

from notasbr.cadastros import CnpjAlfanumericoNaoAceito
from notasbr.chave import ChaveAcesso, dv_modulo11
from tests import contrato_v2_comum, contrato_v2_nfse_comum, contrato_v2_transportes_comum
from tests.impressos_comum import ler_paginas, marcas
from tests.nfe_comum import autorizar_enviado, tenant_com_escopo
from tests.test_emissoes_grupos_nt009 import GRUPOS
from tests.test_emissoes_ramos import EXTRA_IBS_CBS
from tests.test_produtor_rural_rotas import CPF, IE, SERIE, _subir_certificado, pfx_e_cpf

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
    # Nenhuma chave nova; a que outro teste deixou pode vencer no meio.
    assert set(depois["redis"]) <= set(antes["redis"])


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
    escrito = conferir_papel(resposta)
    conferir_chave(escrito, contrato_v2_transportes_comum.CODIGO[modelo])
    if modelo == "mdfe":
        # O texto é o do documento real; só o conteúdo do QR Code é o da prévia.
        assert "Consulte em https://dfe-portal.svrs.rs.gov.br/MDFe/consulta" in escrito
        assert "previa.invalid" not in escrito


# ---------------------------------------------------------------------------- NFS-e


async def configurar_municipio(cliente, cabecalho: dict[str, str], **regime: Any) -> None:
    dono = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            **regime,
            "municipio_ibge": contrato_v2_nfse_comum.MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "cnpj_prestador": contrato_v2_nfse_comum.CNPJ,
        },
        headers=cabecalho,
    )
    assert dono.status_code == 200, dono.text


@pytest.fixture
async def com_config(cliente, app_teste, chave_api) -> dict[str, str]:
    """Configuração fiscal do município, ainda sem certificado."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="sefin"
    )
    await configurar_municipio(cliente, chave_api, simples_nacional=False, regime_tributario=3)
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


async def test_nfse_nao_se_diz_de_producao_e_mostra_o_iss_que_o_pedido_declara(
    cliente, com_config
) -> None:
    """NT 008: `tpAmb` sem valor sai como traço. A alíquota vem do pedido, quando a emissão a leva."""
    await configurar_municipio(cliente, com_config, simples_nacional=True, regime_tributario=1)
    corpo = nota(
        emitente__regTrib={"opSimpNac": "3", "regApTribSN": "2", "regEspTrib": "0"},
        documento__valores__trib__tribMun__pAliq_ppm=20000,
        documento__valores__trib__totTrib={"pTotTribSN_ppm": 60000},
    )
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    escrito = " ".join(conferir_papel(resposta).split())
    assert "Tipo de Ambiente: -" in escrito
    assert "Produção" not in escrito
    assert "2,00%" in escrito and "R$ 3,01" in escrito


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


async def _em_producao(cliente, sessao_db, com_config) -> None:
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


async def test_nfse_em_producao_nao_exige_habilitacao(cliente, sessao_db, com_config) -> None:
    await _em_producao(cliente, sessao_db, com_config)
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


@pytest.mark.parametrize("campo", ["xNome", "xLgr", "nro", "xBairro"])
@pytest.mark.parametrize("branco", ["   ", "\u00ad\u00ad"], ids=["espaco", "hifen-invisivel"])
async def test_nfse_so_com_espacos_e_o_mesmo_que_sem(cliente, com_config, campo, branco) -> None:
    troca = (
        {"emitente__xNome": branco}
        if campo == "xNome"
        else {"emitente__end": {**ENDERECO, campo: branco}}
    )
    resposta = await cliente.post(
        "/v2/nfse-nacional/previa", json=nota(**troca), headers=com_config
    )
    assert resposta.status_code == 422, resposta.text
    sufixo = campo if campo == "xNome" else f"end.{campo}"
    assert resposta.json()["campo"] == f"emitente.{sufixo}"


@pytest.mark.parametrize("modelo", ["nfe", *TRANSPORTES])
async def test_nome_so_com_espacos_e_recusado_nos_outros_modelos(
    cliente, chave_api, modelo
) -> None:
    """Neles o nome vai no XML: o XSD já não aceita."""
    if modelo == "nfe":
        corpo = pedido_nfe()
        corpo["emitente"]["nome"] = "   "
    else:
        corpo = contrato_v2_transportes_comum.pedido(modelo)
        emitente = corpo.get("emitente") or corpo["emit"]
        emitente["xNome"] = "   "
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    assert resposta.status_code == 422, resposta.text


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


# ------------------------------------------------- nada da emissão espera pela prévia


def _emitente_cpf() -> dict[str, Any]:
    emitente = {k: v for k, v in contrato_v2_comum.EMITENTE.items() if k != "cnpj"}
    return {**emitente, "cpf": CPF, "ie": IE}


def pedido_cpf() -> dict[str, Any]:
    return pedido_nfe(emitente=_emitente_cpf(), serie=SERIE)


async def _presos() -> dict[str, int]:
    """O que o banco e o pool têm preso neste instante, visto de outra sessão."""
    async with obter_sessionmaker()() as outra:
        linha = (
            await outra.execute(
                text(
                    "SELECT (SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND database = "
                    "(SELECT oid FROM pg_database WHERE datname = current_database())), "
                    "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%')"
                )
            )
        ).one()
        presas = obter_engine().pool.checkedout() - 1
    return {"travas": linha[0], "transacoes": linha[1], "conexoes": presas}


NADA_PRESO = {"travas": 0, "transacoes": 0, "conexoes": 0}


def _durante(monkeypatch, agir) -> list[str]:
    """Chama `agir` dentro da montagem e dentro do desenho da prévia; devolve as etapas vistas."""
    from app.api.v2 import previa
    from app.danfe import fora_do_laco

    etapas: list[str] = []
    montar, desenhar = previa._montar, fora_do_laco.executar

    async def _montando(funcao):
        etapas.append("montagem")
        await agir()
        return await montar(funcao)

    async def _desenhando(*args: Any, **kwargs: Any) -> bytes:
        etapas.append("desenho")
        await agir()
        return await desenhar(*args, **kwargs)

    monkeypatch.setattr(previa, "_montar", _montando)
    monkeypatch.setattr(fora_do_laco, "executar", _desenhando)
    return etapas


@pytest.mark.parametrize("modelo", ["nfe", "nfce", *TRANSPORTES, "nfse-nacional", "nfe-cpf"])
async def test_nada_preso_enquanto_monta_e_desenha(
    cliente, sessao_db, com_config, monkeypatch, modelo
) -> None:
    if modelo == "nfe-cpf":
        cadastro = await cliente.put(
            f"/v1/me/produtores-rurais/{SERIE}",
            json={"cpf": CPF, "uf": "GO", "ie": IE},
            headers=com_config,
        )
        assert cadastro.status_code == 200, cadastro.text
        caminho, corpo = "nfe", pedido_cpf()
    elif modelo == "nfce":
        caminho, corpo = modelo, contrato_v2_comum.pedido_nfce(ambiente="homologacao")
    elif modelo == "nfe":
        caminho, corpo = modelo, pedido_nfe()
    elif modelo == "nfse-nacional":
        caminho, corpo = modelo, nota()
    else:
        caminho, corpo = modelo, contrato_v2_transportes_comum.pedido(modelo)
    vistos: list[dict[str, int]] = []

    async def _olhar() -> None:
        vistos.append(await _presos())

    await sessao_db.rollback()
    etapas = _durante(monkeypatch, _olhar)
    resposta = await cliente.post(f"/v2/{caminho}/previa", json=corpo, headers=com_config)
    assert resposta.status_code == 200, resposta.text
    assert etapas == (["desenho"] if caminho == "nfse-nacional" else ["montagem", "desenho"])
    assert vistos == [NADA_PRESO] * len(etapas)


async def test_emissao_e_cadastro_da_serie_respondem_durante_a_previa(
    cliente, tenant_pronto, transporte_falso, monkeypatch
) -> None:
    dono = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, dono, pfx_e_cpf())
    cadastro = {"cpf": CPF, "uf": "GO", "ie": IE}
    rota = f"/v1/me/produtores-rurais/{SERIE}"
    assert (await cliente.put(rota, json=cadastro, headers=dono)).status_code == 200
    transporte_falso["impl"] = autorizar_enviado
    respostas: list[int] = []

    async def _emitir_e_cadastrar() -> None:
        corpo = pedido_cpf()
        corpo["ambiente"] = "homologacao"
        emitida = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=contrato_v2_comum.cabecalho(dono, corpo)
        )
        assert emitida.status_code == 201, emitida.text
        refeito = await cliente.put(rota, json=cadastro, headers=dono)
        respostas.append(refeito.status_code)

    etapas: list[str] = []
    from app.danfe import fora_do_laco

    desenhar = fora_do_laco.executar

    async def _desenhando(*args: Any, **kwargs: Any) -> bytes:
        etapas.append("desenho")
        await _emitir_e_cadastrar()
        return await desenhar(*args, **kwargs)

    monkeypatch.setattr(fora_do_laco, "executar", _desenhando)
    resposta = await cliente.post("/v2/nfe/previa", json=pedido_cpf(), headers=dono)
    assert resposta.status_code == 200, resposta.text
    assert (etapas, respostas) == (["desenho"], [200])


async def test_previa_nao_espera_a_serie_travada_pela_emissao(cliente, tenant_pronto) -> None:
    """A emissão em curso segura a trava da série do CPF; a prévia só confere o cadastro, sem a trava."""
    dono = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, dono, pfx_e_cpf())
    cadastro = await cliente.put(
        f"/v1/me/produtores-rurais/{SERIE}",
        json={"cpf": CPF, "uf": "GO", "ie": IE},
        headers=dono,
    )
    assert cadastro.status_code == 200, cadastro.text
    async with obter_sessionmaker()() as emissao:
        await travar_serie_de_cpf(emissao, uuid.UUID(tenant_pronto["tenant"]["id"]), SERIE)
        resposta = await cliente.post("/v2/nfe/previa", json=pedido_cpf(), headers=dono)
    conferir_papel(resposta)


# ------------------------------------------------- montagem: fora do laço, com vaga própria


async def test_montagem_em_thread_com_vagas_proprias(cliente, chave_api, monkeypatch) -> None:
    from app.api.v2 import previa
    from app.danfe import fora_do_laco

    assert previa._montagens() is not fora_do_laco._gerador()
    montar = previa.montar_nota
    juntas, maximo, threads = [], [0], set()

    def _devagar(*args: Any, **kwargs: Any):
        threads.add(threading.get_ident())
        juntas.append(1)
        maximo[0] = max(maximo[0], len(juntas))
        time.sleep(0.3)
        juntas.pop()
        return montar(*args, **kwargs)

    monkeypatch.setattr(previa, "montar_nota", _devagar)
    antes = await cliente.get("/health/live")
    respostas = await asyncio.gather(
        *[cliente.post("/v2/nfe/previa", json=pedido_nfe(), headers=chave_api) for _ in range(3)]
    )
    assert antes.status_code == 200
    assert [r.status_code for r in respostas] == [200, 200, 200]
    assert threading.get_ident() not in threads
    assert maximo[0] == get_settings().pdf_geracoes_por_empresa


async def test_montagem_sem_vaga_e_503(cliente, chave_api, monkeypatch) -> None:
    from app.api.v2 import previa

    async def _cheia(funcao):
        raise ErroDeCliente(CodigoErro.GERADOR_DE_PDF_OCUPADO, retry_after=5)

    monkeypatch.setattr(previa, "_montar", _cheia)
    for caminho, corpo in (
        ("nfe", pedido_nfe()),
        ("cte", contrato_v2_transportes_comum.pedido("cte")),
    ):
        resposta = await cliente.post(f"/v2/{caminho}/previa", json=corpo, headers=chave_api)
        assert resposta.status_code == 503, resposta.text


# ------------------------------------------------- cada proteção, com a recusa da emissão


async def _recusa_igual(cliente, tenant_pronto, modelo: str, corpo: dict, status: int) -> str:
    emissao = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=corpo,
        headers=contrato_v2_comum.cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    previa = await cliente.post(
        f"/v2/{modelo}/previa", json=corpo, headers=tenant_pronto["cabecalho"]
    )
    assert previa.status_code == status, previa.text
    mesmo_erro(previa, emissao)
    return previa.text


async def test_recusa_cpf_sem_serie_cadastrada(cliente, tenant_pronto) -> None:
    await _subir_certificado(cliente, tenant_pronto["cabecalho"], pfx_e_cpf())
    texto = await _recusa_igual(cliente, tenant_pronto, "nfe", pedido_cpf(), 422)
    assert "EMITENTE_CPF_NAO_CADASTRADO" in texto


async def test_recusa_epec_sem_servico(cliente, tenant_pronto) -> None:
    corpo = pedido_nfe(
        "homologacao",
        tpEmis="4",
        dhCont=contrato_v2_comum.DH,
        xJust="Autorizador da UF fora do ar desde cedo",
    )
    await _recusa_igual(cliente, tenant_pronto, "nfe", corpo, 501)


async def test_recusa_svc_da_uf_sem_endereco(cliente, tenant_pronto) -> None:
    """Goiás usa a SVC-RS (tpEmis 7): sem o endereço dela, a recusa é a da emissão, e não um papel que não sairia."""
    corpo = pedido_nfe(
        "homologacao",
        tpEmis="7",
        dhCont=contrato_v2_comum.DH,
        xJust="Autorizador da UF fora do ar desde cedo",
    )
    assert "SVC-RS" in await _recusa_igual(cliente, tenant_pronto, "nfe", corpo, 501)


async def test_recusa_svc_de_outra_uf_na_nfe(cliente, tenant_pronto) -> None:
    # Goiás usa a SVC-RS (tpEmis 7); a SVC-AN (6) não é a da UF.
    corpo = pedido_nfe(
        "homologacao",
        tpEmis="6",
        dhCont=contrato_v2_comum.DH,
        xJust="Autorizador da UF fora do ar desde cedo",
    )
    await _recusa_igual(cliente, tenant_pronto, "nfe", corpo, 422)


@pytest.mark.parametrize("tp_emis", ["7", "8"])
async def test_transporte_em_svc_da_uf_e_de_outra(cliente, tenant_pronto, tp_emis) -> None:
    corpo = contrato_v2_transportes_comum.pedido("cte", tipo_emissao=tp_emis)
    try:
        regras.conferir_svc("57", corpo["emitente"]["endereco"]["uf"], tp_emis)
        da_uf = True
    except regras.ContingenciaInvalida:
        da_uf = False
    if da_uf:
        previa = await cliente.post(
            "/v2/cte/previa", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        conferir_papel(previa)
    else:
        assert "SVC" in await _recusa_igual(cliente, tenant_pronto, "cte", corpo, 422)


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado"])
async def test_recusa_do_conferir_do_transporte(cliente, tenant_pronto, modelo) -> None:
    corpo = contrato_v2_transportes_comum.pedido(modelo)
    alvo = corpo["entregas"][0] if modelo == "cte-simplificado" else corpo
    alvo["ibscbs"] = {"cst": "999", "c_class_trib": "999999"}
    texto = await _recusa_igual(cliente, tenant_pronto, modelo, corpo, 422)
    assert "cClassTrib" in texto or "999999" in texto


async def test_recusa_da_regra_da_dps(cliente, tenant_pronto) -> None:
    """E0202: o tomador não pode ser o próprio prestador. Quem pega é a conferência da DPS antes de assinar."""
    dono = tenant_pronto["cabecalho"]
    configurado = await cliente.put(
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
        headers=dono,
    )
    assert configurado.status_code == 200, configurado.text
    corpo = {**antigo(), **PAPEL, "tomador_documento": contrato_v2_nfse_comum.CNPJ}
    resposta = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=dono)
    assert resposta.status_code == 422, resposta.text
    assert "E0202" in resposta.text


def test_para_impresso_refaz_o_cdv() -> None:
    chave = "52261211222333000181550010000000011000000017"
    nova = chave_de_previa(chave)
    errado = str((int(nova[-1]) + 1) % 10)
    xml = f'<NFe><infNFe Id="NFe{chave}"><ide><cDV>{errado}</cDV></ide></infNFe></NFe>'
    assert f"<cDV>{nova[-1]}</cDV>".encode() in para_impresso(xml.encode())


# ------------------------------------------------- métrica de emissão


async def test_previa_nao_conta_na_metrica_de_emissao(cliente, com_config, monkeypatch) -> None:
    contadas: list[str] = []
    monkeypatch.setattr(
        registro, "registrar_emissao", lambda **kwargs: contadas.append(kwargs["resultado"])
    )
    corpo = {**antigo(), "competencia": "2020-01"}
    previa = await cliente.post("/v2/nfse-nacional/previa", json=corpo, headers=com_config)
    assert previa.status_code == 422 and contadas == []
    await cliente.post(
        "/v2/nfse-nacional/documentos",
        json=corpo,
        headers={**com_config, "Idempotency-Key": corpo["referencia"]},
    )
    assert contadas == ["local"]


# ------------------------------------------------- a faixa em todo modelo, formato e folha


def _chaves(quantas: int) -> list[str]:
    bases = [f"5226111122233300018155001{n:09d}1{n:08d}"[:43] for n in range(1, quantas + 1)]
    return [base + dv_modulo11(base) for base in bases]


def _muitos(modelo: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Caminho, parâmetros e um pedido longo, em produção: sem o aviso de homologação, só a faixa diz que não vale."""
    itens = [contrato_v2_comum.item(cProd=f"SKU{n}") for n in range(120)]
    if modelo.startswith("nfe"):
        formato = {"formato": modelo.split("-")[1]}
        return "nfe", formato, pedido_nfe("producao", itens=itens)
    if modelo.startswith("nfce"):
        corpo = contrato_v2_comum.pedido(ambiente="producao", itens=itens, nfce={})
        return "nfce", {"largura": modelo.split("-")[1]}, corpo
    if modelo == "nfse-nacional":
        return modelo, {}, nota(ambiente="producao")
    corpo = contrato_v2_transportes_comum.pedido(modelo, ambiente="producao")
    return modelo, {}, corpo


def _com_muitos_documentos(modelo: str, corpo: dict[str, Any]) -> None:
    if modelo == "cte":
        corpo["chaves_documentos"] = _chaves(200)
    elif modelo == "mdfe":
        (descarga,) = corpo["descargas"]
        descarga["chaves_nfe"] = _chaves(300)


FOLHAS = [
    "nfe-a4",
    "nfe-simplificado",
    "nfce-58",
    "nfce-80",
    "cte",
    "cteos",
    "cte-simplificado",
    "mdfe",
    "nfse-nacional",
]


@pytest.mark.parametrize("modelo", FOLHAS)
async def test_faixa_em_toda_folha_de_todo_modelo_em_producao(
    cliente, sessao_db, com_config, modelo
) -> None:
    caminho, parametros, corpo = _muitos(modelo)
    if caminho == "nfse-nacional":
        await _em_producao(cliente, sessao_db, com_config)
    elif caminho in TRANSPORTES:
        _com_muitos_documentos(caminho, corpo)
    resposta = await cliente.post(
        f"/v2/{caminho}/previa", params=parametros, json=corpo, headers=com_config
    )
    conferir_papel(resposta)
    paginas = ler_paginas(resposta.content)
    if modelo in ("nfe-a4", "cte", "mdfe"):
        assert len(paginas) > 1
    # A bobina repete a faixa ao longo da folha comprida.
    assert [{m.texto for m in marcas(pagina)} for pagina in paginas] == [{FAIXA}] * len(paginas)


def test_schema_em_cache_e_um_por_thread() -> None:
    """O `XMLSchema` guarda o erro no próprio objeto: a thread da prévia não divide o da emissão."""
    criado = CachePorThread(lambda nome: object())
    daqui = criado("x")
    assert criado("x") is daqui
    with ThreadPoolExecutor(1) as outra:
        assert outra.submit(criado, "x").result() is not daqui
    criado.cache_clear()
    assert criado("x") is not daqui


@pytest.mark.parametrize(
    ("erro", "codigo"),
    [(ErroCTe, "REGRA_LEIAUTE"), (ValueError, "PEDIDO_INVALIDO")],
    ids=["leiaute", "geracao"],
)
async def test_recusa_do_gerador_do_transporte_e_a_da_emissao(
    cliente, tenant_pronto, monkeypatch, erro, codigo
) -> None:
    from app.api.v1 import transportes_transmissao

    def _recusa(*_a: Any, **_k: Any) -> bytes:
        raise erro("o gerador não aceita este pedido")

    monkeypatch.setattr(transportes_transmissao, "gerar_cte", _recusa)
    corpo = contrato_v2_transportes_comum.pedido("cte")
    texto = await _recusa_igual(cliente, tenant_pronto, "cte", corpo, 422)
    assert codigo in texto


@pytest.mark.parametrize("largura", ["58", "80"])
@pytest.mark.parametrize(("tp_emis", "tem_protocolo"), [("1", True), ("9", False)])
async def test_cupom_de_treino_leva_o_protocolo_vazio_salvo_em_contingencia(
    cliente, chave_api, largura, tp_emis, tem_protocolo
) -> None:
    """Manual do DANFE NFC-e 6.0, item 3.1.7: o rótulo e a data como no cupom autorizado; em contingência, suprimidos."""
    agora = datetime.now(timezone(timedelta(hours=-3))).isoformat(timespec="seconds")
    contingencia = {"tpEmis": "9", "dhCont": agora, "xJust": "SEM CONEXAO COM A SEFAZ DO ESTADO"}
    extra = {} if tp_emis == "1" else contingencia
    resposta = await cliente.post(
        "/v2/nfce/previa",
        params={"largura": largura},
        json=contrato_v2_comum.pedido_nfce(ambiente="homologacao", **extra),
        headers=chave_api,
    )
    conferir_papel(resposta)
    linhas = [
        linha.strip()
        for pagina in PdfReader(BytesIO(resposta.content)).pages
        for linha in pagina.extract_text().splitlines()
    ]
    assert ("Protocolo de autorização:" in linhas) is tem_protocolo
    assert ("Data de autorização" in linhas) is tem_protocolo


#: Espaço não separável e hífen discricionário: o XSD aceita e o papel não mostra nada.
INVISIVEIS = ["\u00a0\u00a0", "\u00ad\u00ad", "\u00a0\u00ad"]


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize("campo", ["nome", "logradouro", "numero", "bairro"])
@pytest.mark.parametrize("invisivel", INVISIVEIS)
async def test_emitente_so_com_invisivel_da_venda(
    cliente, chave_api, modelo, campo, invisivel
) -> None:
    pedido = contrato_v2_comum.pedido_nfce if modelo == "nfce" else contrato_v2_comum.pedido
    corpo = pedido(ambiente="homologacao")
    corpo["emitente"][campo] = invisivel
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    assert resposta.status_code == 422, resposta.text[:300]
    assert resposta.json()["campo"] == "emitente"


@pytest.mark.parametrize("modelo", sorted(TRANSPORTES))
@pytest.mark.parametrize("campo", ["xNome", "xLgr", "nro", "xBairro"])
@pytest.mark.parametrize("invisivel", INVISIVEIS)
async def test_emitente_so_com_invisivel_do_transporte(
    cliente, chave_api, modelo, campo, invisivel
) -> None:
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
    alvo = corpo["emitente"] if campo == "xNome" else corpo["emitente"]["enderEmit"]
    alvo[campo] = invisivel
    resposta = await cliente.post(f"/v2/{modelo}/previa", json=corpo, headers=chave_api)
    assert resposta.status_code == 422, resposta.text[:300]
    assert campo in resposta.text
