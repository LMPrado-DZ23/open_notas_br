"""Regras de plataforma do contrato (ONB-074, ONB-080 e ONB-221) pela rota, com PostgreSQL real e dublês de autorizador.

Os ids que o `sefin` e o `an` não cobrem usam os mesmos auxiliares dos testes da NFS-e v2 e dos recebidos.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from app.api.v1 import nfe_dfe, nfe_emissao
from app.api.v1 import transportes_mdfe_dfe as rota_mdfe
from app.api.v2 import recebidos
from app.certificates import service as certificados
from app.contrato_v2 import exemplos_transporte as exemplos
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.core.crypto import ErroDeCriptografia
from app.core.middleware_corpo import LimiteDoCorpo
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeInteressado
from app.db.models.invoice import DfeControle, Invoice
from app.db.models.municipio import MunicipioNFSe
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.db.trilha import transacao_da_trilha
from app.mdfe import dfe_servico as servico_mdfe
from app.nfe import transporte_tenant
from app.nfe.transporte import ErroTransporte, TransporteHTTP
from app.recebidos import intervalos, uso_do_an
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from tests.contrato_v2_transportes_comum import cab as cab_transporte
from tests.contrato_v2_transportes_comum import contar, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_INTERESSADO,
    URL_DIST_HOMOLOGACAO,
    chave,
    res_nfe,
    ret_dist,
)
from tests.test_certificado_trilha_duravel import _registro
from tests.test_contrato_v2_nfse import (
    CANCELAR,
    _ambiguo,
    autorizada,
    emitir,
    ler,
    pedido,
    pedir,
    sefin,
    tenant,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_integracoes import pronto
from tests.test_mdfe_dfe import ROTA as ROTA_MDFE
from tests.test_mdfe_dfe import _consultar as consultar_mdfe
from tests.test_mdfe_dfe import _Duble as DubleMdfe
from tests.test_mdfe_dfe import catalogo_mdfe
from tests.test_mdfe_dfe import ret_dist as ret_mdfe
from tests.test_produtor_rural_rotas import CPF, OUTRO_CPF, _subir_certificado, pfx_e_cpf
from tests.test_recebidos_rotas import _sincronizar, an, endpoints_an

__all__ = ["an", "catalogo_mdfe", "endpoints_an", "pronto", "sefin", "tenant"]

UM_MIB = 1024 * 1024
ESCOPOS = ["leitura", "emissao"]
RAIZ = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------------------------------ ONB-074: corpo


async def _enviar(cliente, rota: str, bytes_: int, *, em_pedacos: bool = False):
    corpo = b"x" * bytes_

    async def pedacos() -> AsyncIterator[bytes]:
        for inicio in range(0, len(corpo), 256 * 1024):
            yield corpo[inicio : inicio + 256 * 1024]

    return await cliente.post(
        rota,
        content=pedacos() if em_pedacos else corpo,
        headers={"Content-Type": "application/json"},
    )


@pytest.mark.parametrize("em_pedacos", [False, True], ids=["content-length", "chunked"])
async def test_onb_074_corpo_acima_de_1_mib_e_413_e_o_de_1_mib_passa(cliente, em_pedacos) -> None:
    no_teto = await _enviar(cliente, "/v2/nfe/documentos", UM_MIB, em_pedacos=em_pedacos)
    assert no_teto.status_code in (401, 422), no_teto.text

    acima = await _enviar(cliente, "/v2/nfe/documentos", UM_MIB + 1, em_pedacos=em_pedacos)
    assert acima.status_code == 413, acima.text
    assert acima.headers["content-type"] == "application/problem+json"
    assert acima.json()["codigo"] == "CORPO_GRANDE_DEMAIS" and acima.json()["retryable"] is False
    assert acima.headers["x-request-id"]


@pytest.mark.parametrize(
    ("rota", "teto"),
    [
        ("/v1/me/certificados", 2 * UM_MIB),
        ("/v1/transportes/mdfe", 2 * UM_MIB),
        ("/v1/transportes/mdfe/emitir", 2 * UM_MIB),
        ("/v2/mdfe/documentos", 2 * UM_MIB),
        ("/v1/lotes", 6 * UM_MIB),
        ("/v1/representacoes", 6 * UM_MIB),
        ("/v1/integra-contador/procuradores/termo", 3 * UM_MIB),
        ("/v1/integra-contador/transmissoes", 9 * UM_MIB),
        ("/v1/transportes/cte/{chave}/comprovante-entrega", 15 * UM_MIB),
        ("/v1/transportes/cte/{chave}/insucesso-entrega", 15 * UM_MIB),
        ("/v2/cte/documentos/ref-1/eventos", 15 * UM_MIB),
        ("/v2/cte-simplificado/documentos/ref-1/eventos", 15 * UM_MIB),
    ],
)
async def test_onb_074_rota_de_arquivo_tem_teto_proprio(cliente, rota: str, teto: int) -> None:
    rota = rota.format(chave="5" * 44)
    assert (await _enviar(cliente, rota, teto)).status_code != 413
    acima = await _enviar(cliente, rota, teto + 1)
    assert acima.status_code == 413 and acima.json()["codigo"] == "CORPO_GRANDE_DEMAIS"


async def test_limite_do_corpo_nao_toca_no_que_nao_e_http() -> None:
    recebidos: list[str] = []

    async def aplicacao(scope, receive, send) -> None:
        recebidos.append(scope["type"])

    await LimiteDoCorpo(aplicacao)({"type": "lifespan"}, None, None)
    assert recebidos == ["lifespan"]


def test_onb_074_compose_publica_a_api_so_no_loopback_e_a_operacao_exige_tls_ou_rede_privada() -> (
    None
):
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))
    assert compose["services"]["api"]["ports"] == [
        "${API_HOST_BIND:-127.0.0.1}:${API_HOST_PORT:-8081}:8080"
    ]
    operacao = (RAIZ / "docs" / "OPERACAO.md").read_text(encoding="utf-8")
    assert "Nunca a publique em HTTP aberto na\ninternet" in operacao
    assert "rede privada, ou um proxy com TLS" in operacao


# ------------------------------------------------------------------------------------------ ONB-074/080: Retry-After


@pytest.mark.parametrize(
    ("erro", "status", "codigo"),
    [
        (CotaDeEmissaoExcedida(17), 429, "COTA_EXCEDIDA"),
        (LimitadorIndisponivel(19), 503, "LIMITADOR_INDISPONIVEL"),
    ],
)
async def test_onb_074_recusa_da_cota_de_emissao_traz_retry_after(
    cliente, pronto, sefin, app_teste, erro, status, codigo
) -> None:
    class Cota:
        async def verificar(self, chave: str) -> None:
            raise erro

    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: Cota()
    resposta = await emitir(cliente, pronto, pedido())
    assert (resposta.status_code, resposta.json()["codigo"]) == (status, codigo), resposta.text
    assert resposta.headers["retry-after"] == str(erro.retry_after_s)


# ------------------------------------------------------------------------------------------ ONB-080: NFS-e


async def _sem_certificado(sessao_db) -> None:
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()


async def test_onb_080_nfse_sem_certificado_e_certificado_ausente(
    cliente, pronto, sefin, sessao_db
) -> None:
    await _sem_certificado(sessao_db)
    resposta = await emitir(cliente, pronto, pedido())
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE", (
        resposta.text
    )
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0


async def test_onb_080_evento_da_nfse_sem_certificado_e_certificado_ausente(
    cliente, pronto, sefin, sessao_db
) -> None:
    doc = await autorizada(cliente, pronto)
    await _sem_certificado(sessao_db)
    resposta = await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE", (
        resposta.text
    )
    assert await contar(EventoV2) == 0 and sefin.chamadas["evento"] == 0


async def test_onb_080_reconsultas_sem_certificado_sao_certificado_ausente(
    cliente, pronto, sefin, sessao_db, app_teste
) -> None:
    """A reconsulta assina o transporte com o A1: sem ele, o código é o do certificado, na nota e no evento."""
    from app.core.config import Settings, get_settings

    nota = await autorizada(cliente, pronto)
    sefin.erro_do_evento, sefin.erro_da_consulta_do_evento = _ambiguo(), _ambiguo()
    sefin.processa = False
    incerto = await pedir(cliente, pronto, nota["referencia"], "cancelamento", CANCELAR)
    assert incerto.json()["codigo"] == "AUTORIZADOR_TIMEOUT", incerto.text
    sefin.processa = True
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _ambiguo()
    corpo = pedido()
    assert (await emitir(cliente, pronto, corpo)).status_code == 504

    await _sem_certificado(sessao_db)
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="nacional"
    )
    da_nota = await ler(cliente, pronto, f"{corpo['referencia']}/reconsultar", "post")
    assert da_nota.status_code == 422 and da_nota.json()["codigo"] == "CERTIFICADO_AUSENTE", (
        da_nota.text
    )
    do_evento = await ler(
        cliente, pronto, f"{nota['referencia']}/eventos/evento-0001/reconsultar", "post"
    )
    assert do_evento.status_code == 422, do_evento.text
    assert do_evento.json()["codigo"] == "CERTIFICADO_AUSENTE"


async def _cadastro_no_preflight_municipal(cliente, quem) -> dict[str, object]:
    """O item `cadastro_municipal` do preflight do modelo municipal, no município da configuração."""
    resposta = await cliente.get(
        "/v2/preflight",
        params={
            "modelo": "nfse-municipal",
            "ambiente": "homologacao",
            "cnpj": "11222333000181",
            "municipio": "3550308",
        },
        headers={"X-API-Key": quem["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    return next(i for i in resposta.json()["itens"] if i["item"] == "cadastro_municipal")


@pytest.mark.parametrize(
    ("provedor", "codigo"),
    [
        (None, "MUNICIPIO_SEM_DRIVER"),
        ("abrasf_1_0", "MUNICIPIO_SEM_DRIVER"),
        ("abrasf_2_04", None),
    ],
)
async def test_onb_080_nfse_de_municipio_nao_aderente_diz_se_ha_driver(
    cliente, pronto, sefin, sessao_db, provedor, codigo
) -> None:
    await sessao_db.execute(
        text(
            "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = false, simples_nacional = false, "
            "aderente_confirmado_em = now()"
        )
    )
    if provedor is not None:
        municipio_ibge = await sessao_db.scalar(
            text("SELECT municipio_ibge FROM tenant_fiscal_configs LIMIT 1")
        )
        sessao_db.add(
            MunicipioNFSe(
                codigo_ibge=municipio_ibge,
                nome="Municipio de Teste",
                uf="GO",
                provedor=provedor,
                fonte_url="https://prefeitura.example/manual",
            )
        )
    await sessao_db.commit()
    resposta = await emitir(cliente, pronto, pedido())
    assert resposta.status_code == 422, resposta.text
    # O nacional manda ao modelo municipal (decisão da junção do trem 1, docs/DECISOES.md 2026-12-26), e é ele que diz
    # se há driver: sem registro ou com outro provedor, `MUNICIPIO_SEM_DRIVER`.
    assert resposta.json()["codigo"] == "MUNICIPIO_NAO_ADERENTE"
    assert "/v2/nfse-municipal/documentos" in resposta.json()["proxima_acao"]
    assert await contar(Invoice) == 0
    item = await _cadastro_no_preflight_municipal(cliente, pronto)
    if codigo is None:
        assert item["codigo"] != "MUNICIPIO_SEM_DRIVER", item
    else:
        assert (item["codigo"], item["bloqueia"]) == (codigo, True), item


def test_onb_080_autorizador_inacessivel_so_manda_repetir_quando_nada_saiu() -> None:
    definicao = CATALOGO[CodigoErro.AUTORIZADOR_INACESSIVEL]
    assert "pode ter sido recebido" not in definicao.mensagem
    assert (
        "só é false com prova de que nada foi enviado (recusa do motor antes de qualquer envio): então repita a MESMA"
        in definicao.proxima_acao
    )
    assert "consulte a situação antes de reenviar" in definicao.proxima_acao


# ------------------------------------------------------------------------------------------ trilha


async def test_erro_de_programacao_na_trilha_nao_vira_indisponibilidade(banco_limpo) -> None:
    with pytest.raises(ProgrammingError):
        async with transacao_da_trilha() as sessao:
            await sessao.execute(text("SELECT coluna_que_nao_existe"))


async def test_erro_nosso_fora_do_banco_na_trilha_tambem_sobe(banco_limpo) -> None:
    with pytest.raises(TypeError):
        async with transacao_da_trilha():
            raise TypeError("bug")


async def test_banco_que_cancela_a_gravacao_continua_indisponibilidade(banco_limpo) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        async with transacao_da_trilha() as sessao:
            await sessao.execute(text("SET LOCAL statement_timeout = 10"))
            await sessao.execute(text("SELECT pg_sleep(1)"))
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL


async def test_conexao_derrubada_pelo_banco_continua_indisponibilidade(banco_limpo) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        async with transacao_da_trilha() as sessao:
            await sessao.execute(text("SELECT pg_terminate_backend(pg_backend_pid())"))
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL


async def test_conexao_invalidada_sem_sqlstate_continua_indisponibilidade(banco_limpo) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        async with transacao_da_trilha():
            raise DBAPIError("SELECT 1", None, Exception("fechada"), connection_invalidated=True)
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL


# ------------------------------------------------------------------------------------------ ONB-221


async def _consultar_v1(cliente, cabecalho, **corpo):
    return await cliente.post("/v1/nfe/dfe/consultar", json=corpo, headers=cabecalho)


def _sem_documento(nsu: int) -> bytes:
    return ret_dist("137", ult=nsu, maximo=nsu, motivo="Nenhum documento localizado")


async def test_onb_221_21a_consulta_por_nsu_em_uma_hora_e_429_sem_tocar_o_an(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    inicio = an.relogio["agora"]
    for numero in range(1, 21):
        an.relogio["agora"] = inicio + timedelta(minutes=numero - 1)
        an.distribuicao.append(_sem_documento(numero))
        resposta = await _sincronizar(cliente, cab, nsu=str(numero))
        assert resposta.status_code == 200, (numero, resposta.text)

    an.relogio["agora"] = inicio + timedelta(minutes=30)
    barrada = await _sincronizar(cliente, cab, nsu="21")
    assert barrada.status_code == 429, barrada.text
    assert barrada.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
    assert barrada.json()["motivo_espera"] == "limite_consultas"
    assert barrada.json()["proxima_consulta_em"] == (inicio + timedelta(minutes=62)).isoformat()
    assert barrada.headers["retry-after"] == str(32 * 60)
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 20

    # A recusa não conta, e o `distNSU` contínuo não é consulta pontual.
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    # Uma hora depois da primeira ainda não há vaga: a folga cobre o atraso entre gravar e o AN receber.
    an.relogio["agora"] = inicio + timedelta(hours=1)
    assert (await _sincronizar(cliente, cab, nsu="21")).status_code == 429

    # A janela desliza: passada a folga há uma vaga, e só uma.
    an.relogio["agora"] = inicio + timedelta(minutes=62)
    an.distribuicao.append(_sem_documento(21))
    assert (await _sincronizar(cliente, cab, nsu="21")).status_code == 200
    assert (await _sincronizar(cliente, cab, nsu="22")).status_code == 429


async def test_onb_221_contador_dividido_entre_v1_e_v2_e_separado_por_ambiente(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    for numero in range(1, 21):
        an.distribuicao.append(_sem_documento(numero))
        assert (await _sincronizar(cliente, cab, nsu=str(numero))).status_code == 200

    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    for corpo in ({"nsu": "21"}, {"chave": "5" * 44}):
        barrada = await _consultar_v1(cliente, cab, **corpo)
        assert barrada.status_code == 429, barrada.text
        assert barrada.json()["motivo_espera"] == "limite_consultas"
        assert int(barrada.headers["retry-after"]) > 0
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 20

    # Produção é outra base do AN: contador próprio.
    await sessao_db.execute(
        update(Tenant).values(producao_modelos=["nfe"], api_key_escopos=[*ESCOPOS, "producao"])
    )
    await sessao_db.commit()
    url_de_producao = await sessao_db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.servico == ServicoSefaz.NFE_DISTRIBUICAO,
            WebserviceSefaz.ambiente == "1",
        )
    )
    em_producao: list[str] = []

    class Producao:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            em_producao.append(url)
            return _sem_documento(0)

    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: Producao()
    producao = await _consultar_v1(cliente, cab, nsu="21", ambiente="1")
    assert producao.status_code != 429, producao.text
    assert em_producao == [url_de_producao]
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    # O intervalo mínimo de 60 s da v1 é outra guarda: sem o controle dela, a consulta contínua volta a sair.
    await sessao_db.execute(delete(DfeControle))
    await sessao_db.commit()
    an.distribuicao.append(_sem_documento(0))
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200


async def test_onb_221_consulta_que_falha_no_transporte_conta(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """O AN conta o que recebeu, e não dá para saber se recebeu: a consulta que caiu gasta a vaga."""
    from app.nfe.transporte import ErroTransporte

    cab = tenant_pronto["cabecalho"]
    for numero in range(1, 21):
        an.distribuicao.append(ErroTransporte("caiu"))
        assert (await _sincronizar(cliente, cab, nsu=str(numero))).status_code == 504
    assert (await _sincronizar(cliente, cab, nsu="21")).status_code == 429
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 20


async def test_onb_221_espera_do_656_nao_gasta_consulta(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido"))
    assert (await _sincronizar(cliente, cab, nsu="1")).status_code == 200
    barrada = await _sincronizar(cliente, cab, nsu="2")
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "consumo_indevido"
    contadas = await sessao_db.scalar(
        text("SELECT jsonb_array_length(consultas_pontuais) FROM dfe_uso_por_interessado")
    )
    assert contadas == 1


# ------------------------------------------------------------------------------------------ ONB-221: entre rotas e tenants


def _consumo_indevido() -> bytes:
    return ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido")


async def _sem_intervalo_da_v1(sessao_db) -> None:
    await sessao_db.execute(delete(DfeControle))
    await sessao_db.commit()


async def test_onb_221_656_recebido_no_v1_barra_o_v2_e_todo_tipo_no_v1(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(_consumo_indevido())
    recebido = await _consultar_v1(cliente, cab, nsu="1")
    assert recebido.status_code == 200 and recebido.json()["consumo_indevido"] is True

    for corpo in ({}, {"nsu": "2"}):
        barrada = await _sincronizar(cliente, cab, **corpo)
        assert barrada.status_code == 429, barrada.text
        assert barrada.json()["motivo_espera"] == "consumo_indevido"
    await _sem_intervalo_da_v1(sessao_db)
    for corpo in ({"ult_nsu": "0"}, {"nsu": "2"}, {"chave": "5" * 44}):
        barrada = await _consultar_v1(cliente, cab, **corpo)
        assert barrada.status_code == 429, (corpo, barrada.text)
        assert int(barrada.headers["retry-after"]) > 0
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1


async def test_onb_221_656_recebido_no_v2_barra_o_dist_nsu_do_v1(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(_consumo_indevido())
    assert (await _sincronizar(cliente, cab)).status_code == 200
    barrada = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert barrada.status_code == 429, barrada.text
    assert barrada.json()["motivo_espera"] == "consumo_indevido"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1


async def _outro_tenant_do_mesmo_cnpj(cliente) -> dict[str, str]:
    """Um segundo tenant com o mesmo A1 (a empresa e o seu contador, ou dois sistemas)."""
    cabecalho_de_b = (await tenant_com_escopo(cliente))["cabecalho"]
    enviado = await cliente.post(
        "/v1/me/certificados",
        headers=cabecalho_de_b,
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
    )
    assert enviado.status_code in (200, 201), enviado.text
    return cabecalho_de_b


@pytest.mark.parametrize("bloqueio", ["limite", "656"])
async def test_onb_221_dois_tenants_do_mesmo_cnpj_dividem_a_cota_e_o_bloqueio(
    cliente, tenant_pronto, endpoints_an, an, sessao_db, bloqueio
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    if bloqueio == "656":
        an.distribuicao.append(_consumo_indevido())
        assert (await _sincronizar(cliente, cab_a)).status_code == 200
    else:
        for numero in range(1, 21):
            an.distribuicao.append(_sem_documento(numero))
            assert (await _sincronizar(cliente, cab_a, nsu=str(numero))).status_code == 200
    chamadas = an.chamadas(URL_DIST_HOMOLOGACAO)

    barrada = await _sincronizar(cliente, cab_b, nsu="99")
    assert barrada.status_code == 429, barrada.text
    assert int(barrada.headers["retry-after"]) > 0
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == chamadas
    tenant_a = await sessao_db.scalar(
        select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
    )
    for segredo in (str(tenant_a.id), tenant_a.slug, tenant_a.nome):
        assert segredo not in barrada.text


# ------------------------------------------------------------------------------------------ ONB-074: middleware


async def _rota_de_ensaio(scope, receive, send) -> None:
    corpo = b""
    while True:
        mensagem = await receive()
        corpo += mensagem.get("body", b"")
        if not mensagem.get("more_body", False):
            break
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": str(len(corpo)).encode()})


async def _cru(cabecalhos: list[tuple[bytes, bytes]], pedacos: list[bytes]) -> tuple[int, int]:
    """Fala ASGI direto com o middleware, sem servidor que confira o cabeçalho; devolve (status, pedaços lidos)."""
    fila = deque(
        {"type": "http.request", "body": pedaco, "more_body": indice < len(pedacos) - 1}
        for indice, pedaco in enumerate(pedacos)
    )
    enviados: list[dict] = []

    async def receive():
        return fila.popleft()

    async def send(mensagem):
        enviados.append(mensagem)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v2/nfe/documentos",
        "headers": cabecalhos,
    }
    await LimiteDoCorpo(_rota_de_ensaio)(scope, receive, send)
    return enviados[0]["status"], len(pedacos) - len(fila)


@pytest.mark.parametrize(
    "cabecalhos",
    [
        [(b"content-length", b"5")],
        [(b"content-length", b"5"), (b"transfer-encoding", b"chunked")],
        [],
    ],
    ids=["menor-que-o-corpo", "com-chunked", "sem-cabecalho"],
)
async def test_onb_074_conta_os_bytes_recebidos_e_para_ao_passar_do_teto(cabecalhos) -> None:
    status, lidos = await _cru(cabecalhos, [b"x" * (512 * 1024)] * 6)
    assert (status, lidos) == (413, 3)


@pytest.mark.parametrize(
    "valores",
    [[b"abc"], [b"-1"], [b"+5"], [b""], [b"5 "], [b"9" * 5000], [b"5", b"5"], [b"5", b"6"]],
    ids=["texto", "negativo", "sinal", "vazio", "espaco", "enorme", "repetido", "divergente"],
)
async def test_onb_074_content_length_malformado_ou_repetido_e_400_sem_ler(valores) -> None:
    status, lidos = await _cru([(b"content-length", v) for v in valores], [b"x" * 5])
    assert (status, lidos) == (400, 0)


async def test_onb_074_content_length_acima_do_teto_recusa_sem_ler() -> None:
    assert await _cru([(b"content-length", b"1048577")], [b"x"]) == (413, 0)


async def test_onb_074_recusa_no_app_de_verdade_com_content_length_mentiroso(cliente) -> None:
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        content=b"x" * (3 * UM_MIB),
        headers={"Content-Type": "application/json", "Content-Length": "5"},
    )
    assert resposta.status_code == 413 and resposta.json()["codigo"] == "CORPO_GRANDE_DEMAIS"


async def test_onb_074_mdfe_com_20_mil_chaves_em_tags_passa_do_middleware(
    cliente, tenant_pronto
) -> None:
    corpo = copy.deepcopy(exemplos.MDFE)
    corpo["referencia"] = referencia()
    corpo["documento"]["infDoc"]["infMunDescarga"][0]["infNFe"] = [
        {"chNFe": f"{52261111222333000181550010000000000000000000 + n}"} for n in range(20_000)
    ]
    bruto = json.dumps(corpo, separators=(",", ":")).encode()
    assert UM_MIB < len(bruto) < 2 * UM_MIB
    resposta = await cliente.post(
        "/v2/mdfe/documentos",
        content=bruto,
        headers={
            **cab_transporte(tenant_pronto, corpo),
            "Content-Type": "application/json",
        },
    )
    # Passou do middleware e do contrato e chegou às regras: o total não bate com as 20.000 chaves.
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "TOTAL_DIVERGENTE"), (
        resposta.text
    )


def test_onb_074_toda_operacao_com_corpo_declara_o_413(app_teste) -> None:
    esquema = app_teste.openapi()
    com_corpo = [
        operacao
        for caminho in esquema["paths"].values()
        for operacao in caminho.values()
        if "requestBody" in operacao
    ]
    assert com_corpo and all("413" in operacao["responses"] for operacao in com_corpo)


# ------------------------------------------------------------------------------------------ trilha: transitórios


@pytest.mark.parametrize("sqlstate", ["0A000", "25P04"])
async def test_estado_transitorio_do_banco_continua_indisponibilidade(
    banco_limpo, sqlstate
) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        async with transacao_da_trilha() as sessao:
            await sessao.execute(
                text(f"DO $$ BEGIN RAISE EXCEPTION USING ERRCODE='{sqlstate}'; END $$")
            )
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL


async def test_erro_nosso_ao_registrar_a_falha_do_certificado_nao_encobre_o_erro_original(
    sessao_db, monkeypatch, caplog
) -> None:
    @asynccontextmanager
    async def quebrada():
        raise IntegrityError("insert", None, Exception("23503"))
        yield

    registro = await _registro(sessao_db, pfx_selado=b"envelope-invalido")
    monkeypatch.setattr(certificados, "transacao_da_trilha", quebrada)
    with pytest.raises(ErroDeCriptografia):
        await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
    (log,) = [r for r in caplog.records if r.message == "certificado_uso_nao_registrado"]
    assert log.falha_da_trilha == "IntegrityError"


@pytest.mark.parametrize(
    ("registro", "atende"),
    [
        ({"url_homologacao": "https://prefeitura.example/ws"}, True),
        ({}, False),
    ],
    ids=["o-municipal-atende", "o-municipal-nao-atende"],
)
async def test_onb_080_so_manda_ao_v1_o_municipio_que_o_v1_atende(
    cliente, pronto, sefin, sessao_db, registro, atende
) -> None:
    await sessao_db.execute(
        text(
            "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = false, simples_nacional = false, "
            "aderente_confirmado_em = now()"
        )
    )
    sessao_db.add(
        MunicipioNFSe(
            codigo_ibge=await sessao_db.scalar(
                text("SELECT municipio_ibge FROM tenant_fiscal_configs LIMIT 1")
            ),
            nome="Municipio de Teste",
            uf="GO",
            provedor="abrasf_2_04",
            fonte_url="https://prefeitura.example/manual",
            **registro,
        )
    )
    await sessao_db.commit()
    resposta = await emitir(cliente, pronto, pedido())
    assert resposta.json()["codigo"] == "MUNICIPIO_NAO_ADERENTE", resposta.text
    # O destino é o modelo municipal do v2, não mais a v1; é o preflight dele que diz se o registro o atende.
    assert "/v2/nfse-municipal/documentos" in resposta.json()["detail"]
    assert "/v1/emissoes" not in resposta.json()["detail"]
    item = await _cadastro_no_preflight_municipal(cliente, pronto)
    assert item["codigo"] != "MUNICIPIO_SEM_DRIVER", item
    if atende:
        assert item["codigo"] != "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO", item
    else:
        assert (item["codigo"], item["bloqueia"]) == ("NFSE_REGISTRO_MUNICIPAL_INCOMPLETO", True), (
            item
        )


async def test_onb_221_678_do_mdfe_barra_o_mesmo_cnpj_em_outro_tenant(sessao_db, tenant_id) -> None:
    outro = Tenant(slug="mdfe-mesmo-cnpj", nome="Outro", api_key_hash="h", api_key_prefix="p")
    sessao_db.add(outro)
    await sessao_db.commit()
    outro_id = outro.id
    an_do_mdfe = DubleMdfe(ret_mdfe("678", ult=0, maximo=0, motivo="Rejeicao: Consumo indevido"))

    await consultar_mdfe(sessao_db, tenant_id, an_do_mdfe)
    await sessao_db.commit()
    with pytest.raises(servico_mdfe.EmEspera) as espera:
        await consultar_mdfe(sessao_db, outro_id, an_do_mdfe, nsu="1")

    assert espera.value.motivo == "consumo_indevido"
    assert len(an_do_mdfe.pedidos) == 1


async def _na_vez(sessao, quem, agora, *, distribuicao=False, limite=None, resposta=None):
    """Uma consulta inteira pela vez: `resposta` é `(instante, 656?, 137?)`."""
    async with uso_do_an.vez_no_an(
        sessao, quem, agora=agora, distribuicao=distribuicao, limite=limite
    ) as vez:
        if resposta is not None:
            instante, consumo, vazia = resposta
            hora = timedelta(hours=1)
            await vez.respondida(
                instante=instante,
                bloqueio=hora if consumo else None,
                sem_documentos=hora if vazia else None,
            )
    await sessao.commit()


async def test_onb_221_o_bloqueio_do_656_so_aumenta_e_o_novo_vale_depois_do_vencido(
    sessao_db,
) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    antigo = agora - timedelta(hours=3)
    await _na_vez(sessao_db, quem, antigo, resposta=(antigo, True, False))
    await _na_vez(sessao_db, quem, agora, resposta=(agora, True, False))
    with pytest.raises(uso_do_an.EmEspera) as espera:
        await _na_vez(sessao_db, quem, agora)
    assert espera.value.ate == agora + timedelta(hours=1, minutes=2)
    await sessao_db.rollback()


async def test_onb_221_consultas_simultaneas_nao_passam_do_limite(banco_limpo) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")

    async def pedir() -> bool:
        async with obter_sessionmaker()() as sessao:
            try:
                await _na_vez(sessao, quem, agora, limite=3)
            except uso_do_an.EmEspera:
                return False
            return True

    assert sorted(await asyncio.gather(*(pedir() for _ in range(8)))) == [False] * 5 + [True] * 3


# ------------------------------------------------------------------------------------------ ONB-221: terceira rodada


class _Atrasado:
    """AN de mentira que só responde depois de `antes` (avança o relógio, espera um sinal ou dorme)."""

    def __init__(self, respostas: list[bytes], antes) -> None:
        self.respostas, self.antes, self.chamadas_feitas = list(respostas), antes, 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas_feitas += 1
        await self.antes()
        return self.respostas.pop(0)


async def _registro_do_an(sessao_db) -> DistribuicaoDfeInteressado:
    sessao_db.expire_all()
    registro = await sessao_db.scalar(select(DistribuicaoDfeInteressado))
    assert registro is not None
    return registro


@pytest.mark.parametrize("modo", [{"ult_nsu": "0"}, {"nsu": "1"}], ids=["distnsu", "consnsu"])
async def test_onb_221_656_do_v1_com_ult_nsu_distante_grava_o_bloqueio(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, modo
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(
        ret_dist("656", ult=500, maximo=500, motivo="Rejeicao: Consumo Indevido")
    )
    recebida = await _consultar_v1(cliente, cab, **modo)
    assert recebida.status_code == 200, recebida.text
    assert recebida.json()["consumo_indevido"] is True
    # Só o 656 do `distNSU` traz o ponto de retomada (NT §3.11.4.1, p. 15).
    adotado = f"{500:015d}" if "ult_nsu" in modo else "0" * 15
    assert recebida.json()["ultimo_nsu"] == adotado
    assert recebida.json()["ultimo_nsu_do_an"] == f"{500:015d}"
    assert [(i["de"], i["ate"]) for i in recebida.json()["intervalos_pulados"]] == (
        [(f"{1:015d}", f"{500:015d}")] if "ult_nsu" in modo else []
    )
    assert (await _registro_do_an(sessao_db)).bloqueado_ate is not None

    barrada = await _sincronizar(cliente, cab, nsu="7")
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "consumo_indevido"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1


async def test_onb_221_656_do_v2_conta_da_resposta_mais_a_folga(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab = tenant_pronto["cabecalho"]
    inicio = an.relogio["agora"]

    async def demora() -> None:
        an.relogio["agora"] = inicio + timedelta(seconds=40)

    lento = _Atrasado([ret_dist("656", ult=500, maximo=500, motivo="x")], demora)
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: lento
    recebida = await _sincronizar(cliente, cab)
    fim = inicio + timedelta(seconds=40, hours=1, minutes=2)
    assert recebida.json()["proxima_consulta_em"] == fim.isoformat().replace("+00:00", "Z")

    an.relogio["agora"] = fim - timedelta(seconds=1)
    assert (await _sincronizar(cliente, cab)).status_code == 429
    assert lento.chamadas_feitas == 1


async def test_onb_221_656_do_v1_conta_da_resposta_mais_a_folga(
    cliente, tenant_pronto, endpoints_an, app_teste, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    atraso = 1.5

    async def demora() -> None:
        await asyncio.sleep(atraso)

    lento = _Atrasado([ret_dist("656", ult=0, maximo=0, motivo="x")], demora)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: lento
    antes = datetime.now(UTC)
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    ate = (await _registro_do_an(sessao_db)).bloqueado_ate
    assert ate >= antes + timedelta(seconds=atraso, hours=1, minutes=2)


@pytest.mark.parametrize("primeiro", ["v1", "v2"])
async def test_onb_221_137_vale_por_interessado_nas_duas_rotas_e_nao_barra_o_cons_nsu(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, primeiro
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.relogio["agora"] = datetime.now(UTC)
    an.distribuicao.append(_sem_documento(0))
    if primeiro == "v1":
        assert (await _consultar_v1(cliente, cab_a, ult_nsu="0")).status_code == 200
    else:
        assert (await _sincronizar(cliente, cab_a)).status_code == 200

    await _sem_intervalo_da_v1(sessao_db)
    barradas = [
        await _consultar_v1(cliente, cab_a, ult_nsu="0"),
        await _sincronizar(cliente, cab_a),
        await _sincronizar(cliente, cab_b),
    ]
    for barrada in barradas:
        assert barrada.status_code == 429, barrada.text
        assert barrada.json()["motivo_espera"] == "sem_documentos"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1

    an.distribuicao.append(_sem_documento(1))
    assert (await _sincronizar(cliente, cab_b, nsu="1")).status_code == 200
    an.relogio["agora"] += timedelta(hours=1, minutes=3)
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab_b)).status_code == 200


async def test_onb_221_certificado_vencido_nao_gasta_a_cota_do_mesmo_cnpj(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab_b = (await tenant_com_escopo(cliente))["cabecalho"]
    enviado = await cliente.post(
        "/v1/me/certificados",
        headers=cab_b,
        files={"arquivo": ("c.pfx", gerar_pfx(dias_validade=-1), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "vencido"},
    )
    assert enviado.status_code in (200, 201), enviado.text

    # B usa o transporte de verdade, que abre o A1; a rede está barrada pela suíte.
    falso = app_teste.dependency_overrides.pop(recebidos.obter_transporte)
    for numero in range(1, 21):
        recusada = await _sincronizar(cliente, cab_b, nsu=str(numero))
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "CERTIFICADO_VENCIDO"
    # Vencido no cadastro nem entra na vez: nenhuma linha do interessado nasce do pedido dele.
    assert await sessao_db.scalar(text("SELECT count(*) FROM dfe_uso_por_interessado")) == 0
    v1 = await _consultar_v1(cliente, cab_b, nsu="1")
    assert v1.json()["codigo"] == "CERTIFICADO_VENCIDO", v1.text
    assert await sessao_db.scalar(text("SELECT count(*) FROM dfe_uso_por_interessado")) == 0
    app_teste.dependency_overrides[recebidos.obter_transporte] = falso

    an.distribuicao.append(_sem_documento(1))
    do_a = await _sincronizar(cliente, tenant_pronto["cabecalho"], nsu="1")
    assert do_a.status_code == 200, do_a.text
    assert len((await _registro_do_an(sessao_db)).consultas_pontuais) == 1


@pytest.mark.parametrize("pedido", [{}, {"nsu": "9"}], ids=["distnsu", "consnsu"])
async def test_onb_221_quem_espera_a_vez_ve_o_656_da_consulta_em_curso(
    cliente, tenant_pronto, endpoints_an, an, app_teste, pedido
) -> None:
    """Duas requisições (sessões distintas), tenants distintos: a segunda não transmite enquanto a primeira está no
    AN, e quando ela volta com 656 a segunda é barrada."""
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    liberar = asyncio.Event()
    preso = _Atrasado([ret_dist("656", ult=0, maximo=0, motivo="x")], liberar.wait)
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: preso

    primeira = asyncio.create_task(_sincronizar(cliente, cab_a, **pedido))
    while not preso.chamadas_feitas:
        await asyncio.sleep(0.01)
    segunda = asyncio.create_task(_sincronizar(cliente, cab_b, **pedido))
    await asyncio.sleep(0.5)
    assert preso.chamadas_feitas == 1 and not segunda.done()
    liberar.set()

    assert (await primeira).status_code == 200
    barrada = await segunda
    assert barrada.status_code == 429, barrada.text
    assert barrada.json()["motivo_espera"] == "consumo_indevido"
    assert preso.chamadas_feitas == 1


async def test_onb_221_vez_ocupada_por_tempo_demais_e_429_sem_contar(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, monkeypatch
) -> None:
    cab = tenant_pronto["cabecalho"]
    monkeypatch.setattr(uso_do_an, "ESPERA_PELA_VEZ_S", 0.2)
    liberar = asyncio.Event()
    preso = _Atrasado([_sem_documento(1)], liberar.wait)
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: preso
    primeira = asyncio.create_task(_sincronizar(cliente, cab, nsu="1"))
    while not preso.chamadas_feitas:
        await asyncio.sleep(0.01)

    desistiu = await _sincronizar(cliente, cab, nsu="2")
    assert desistiu.status_code == 429, desistiu.text
    assert desistiu.json()["motivo_espera"] == "consulta_em_andamento"
    assert int(desistiu.headers["retry-after"]) >= 1
    liberar.set()
    assert (await primeira).status_code == 200
    registro = await _registro_do_an(sessao_db)
    assert len(registro.consultas_pontuais) == 1 and registro.transmitindo_ate is None


async def test_onb_221_vez_abandonada_por_processo_morto_vence(sessao_db) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    sessao_db.add(
        DistribuicaoDfeInteressado(
            documento="nfe",
            interessado=CNPJ_INTERESSADO,
            ambiente="2",
            consultas_pontuais=[],
            transmitindo_ate=agora - timedelta(seconds=1),
        )
    )
    await sessao_db.commit()
    await _na_vez(sessao_db, quem, agora)
    assert (await _registro_do_an(sessao_db)).transmitindo_ate is None


# ------------------------------------------------------------------------------------------ ONB-074: tempo


async def test_onb_074_pedacos_minusculos_nao_custam_tempo_quadratico() -> None:
    """200 mil pedaços de 1 byte: linear leva menos de 1 s; com `list.pop(0)` passava de 20 s.

    Tempo de CPU da thread, e não de relógio: máquina ocupada não muda o custo do código.
    """
    inicio = time.thread_time()
    status, lidos = await _cru([], [b"x"] * 200_000)
    assert (status, lidos) == (200, 200_000)
    assert time.thread_time() - inicio < 8


@pytest.mark.parametrize("primeiro", ["v1", "v2"])
async def test_onb_221_137_de_lote_recusado_continua_gravado(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, primeiro
) -> None:
    """O lote que acompanha o 137 é recusado (422, nada do lote fica), mas a espera fica."""
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(ret_dist("137", ult=500, maximo=500, motivo="Nenhum documento"))
    if primeiro == "v1":
        recusado = await _consultar_v1(cliente, cab, ult_nsu="0")
    else:
        recusado = await _sincronizar(cliente, cab)
    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "LOTE_DFE_INCONSISTENTE"

    barrada = await _sincronizar(cliente, cab)
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "sem_documentos"
    registro = await _registro_do_an(sessao_db)
    assert registro.transmitindo_ate is None


async def test_onb_221_v1_que_entrega_o_ultimo_nsu_arma_a_espera(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.relogio["agora"] = datetime.now(UTC)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave(1))),)))
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200

    barrada = await _sincronizar(cliente, cab)
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "sem_documentos"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1


# ------------------------------------------------------------------------------------------ ONB-221: quarta rodada


@pytest.fixture
def an_de_verdade(app_teste, monkeypatch, an):
    """O transporte do tenant, com o A1 aberto pelo cofre e o uso gravado; só o `POST` HTTP é do AN de mentira."""

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return await an.enviar(url=url, corpo=corpo, timeout_s=timeout_s)

    monkeypatch.setattr(TransporteHTTP, "enviar", enviar)
    app_teste.dependency_overrides.pop(recebidos.obter_transporte)
    return an


async def _usos(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(
        select(func.count()).select_from(CertificadoUso).where(CertificadoUso.sucesso)
    )


@pytest.mark.parametrize("rota_", ["v1", "v2"])
async def test_onb_221_consulta_barrada_nao_abre_o_a1_nem_grava_uso(
    cliente, tenant_pronto, endpoints_an, an_de_verdade, sessao_db, rota_
) -> None:
    cab = tenant_pronto["cabecalho"]
    an_de_verdade.relogio["agora"] = datetime.now(UTC)
    antes = await _usos(sessao_db)
    an_de_verdade.distribuicao.append(_sem_documento(0))
    if rota_ == "v1":
        assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    else:
        assert (await _sincronizar(cliente, cab)).status_code == 200
    assert await _usos(sessao_db) == antes + 1

    await _sem_intervalo_da_v1(sessao_db)
    for _ in range(5):
        assert (await _sincronizar(cliente, cab)).status_code == 429
        assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 429
    assert await _usos(sessao_db) == antes + 1
    assert an_de_verdade.chamadas(URL_DIST_HOMOLOGACAO) == 1


class _Preso:
    """AN que segura cada envio até `liberar` e conta quantos estão dentro ao mesmo tempo."""

    def __init__(self) -> None:
        self.liberar = asyncio.Event()
        self.chamadas_feitas = self.dentro = self.maximo = 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas_feitas += 1
        self.dentro += 1
        self.maximo = max(self.maximo, self.dentro)
        try:
            await self.liberar.wait()
        finally:
            self.dentro -= 1
        return _sem_documento(self.chamadas_feitas)


async def test_onb_221_consulta_que_passa_do_teto_e_encerrada_antes_de_a_marca_vencer(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, monkeypatch
) -> None:
    cab = tenant_pronto["cabecalho"]
    monkeypatch.setattr(uso_do_an, "TETO_DA_CHAMADA_S", 3.0)
    preso = _Preso()
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: preso
    primeira = asyncio.create_task(_sincronizar(cliente, cab, nsu="1"))
    while not preso.chamadas_feitas:
        await asyncio.sleep(0.01)
    # A marca cobre a chamada inteira: 90 s contra o teto de 45 s.
    marca = (await _registro_do_an(sessao_db)).transmitindo_ate
    assert marca == an.relogio["agora"] + timedelta(seconds=90)

    assert (await primeira).status_code == 504
    assert preso.dentro == 0
    preso.liberar.set()
    assert (await _sincronizar(cliente, cab, nsu="2")).status_code == 200
    assert preso.maximo == 1
    registro = await _registro_do_an(sessao_db)
    assert len(registro.consultas_pontuais) == 2, "a que saiu e caiu continua contada"


def test_onb_221_o_teto_da_chamada_cabe_na_marca() -> None:
    assert timedelta(seconds=90) == uso_do_an.TRANSMISSAO_MAXIMA
    assert uso_do_an.TETO_DA_CHAMADA_S == 45.0


async def test_onb_221_quem_perdeu_a_vez_nao_apaga_a_marca_da_seguinte(banco_limpo) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    async with obter_sessionmaker()() as sessao_a, obter_sessionmaker()() as sessao_b:
        vencida = uso_do_an.vez_no_an(sessao_a, quem, agora=agora, distribuicao=True)
        await vencida.__aenter__()
        depois = agora + timedelta(seconds=91)
        seguinte = uso_do_an.vez_no_an(sessao_b, quem, agora=depois, distribuicao=True)
        await seguinte.__aenter__()

        await vencida.__aexit__(None, None, None)
        await sessao_a.commit()
        async with obter_sessionmaker()() as outra:
            marca = await outra.scalar(select(DistribuicaoDfeInteressado.transmitindo_ate))
        assert marca == depois + timedelta(seconds=90)

        await seguinte.__aexit__(None, None, None)
        await sessao_b.commit()


@pytest.mark.parametrize("campo", ["bloqueado_ate", "sem_documentos_ate"])
async def test_onb_221_resposta_antiga_nao_encurta_a_espera(sessao_db, campo) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    hora = timedelta(hours=1)
    consumo = campo == "bloqueado_ate"
    async with uso_do_an.vez_no_an(sessao_db, quem, agora=agora, distribuicao=False) as vez:
        for instante in (agora, agora - timedelta(minutes=30)):
            await vez.respondida(
                instante=instante,
                bloqueio=hora if consumo else None,
                sem_documentos=None if consumo else hora,
            )
    await sessao_db.commit()
    assert getattr(await _registro_do_an(sessao_db), campo) == agora + hora + uso_do_an.FOLGA


@pytest.mark.parametrize("motor_", ["v2", "mdfe"])
async def test_onb_221_espera_so_do_tenant_ainda_barra(
    cliente, tenant_pronto, endpoints_an, an, sessao_db, tenant_id, motor_
) -> None:
    """Réplica antiga, durante a troca de versão, grava a espera só no controle do tenant: ela continua valendo."""
    agora = datetime.now(UTC)
    if motor_ == "v2":
        dono = await sessao_db.scalar(
            select(Tenant.id).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
        )
    else:
        dono = tenant_id
    sessao_db.add(
        DistribuicaoDfeControle(
            tenant_id=dono,
            documento="nfe" if motor_ == "v2" else "mdfe",
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            lacunas=[],
            proxima_consulta_em=agora + timedelta(minutes=30),
            motivo_espera="sem_documentos",
        )
    )
    await sessao_db.commit()
    if motor_ == "v2":
        an.relogio["agora"] = agora
        barrada = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "sem_documentos"
        assert an.chamadas(URL_DIST_HOMOLOGACAO) == 0
    else:
        with pytest.raises(servico_mdfe.EmEspera):
            await consultar_mdfe(sessao_db, dono, DubleMdfe(), cnpj=CNPJ_INTERESSADO, agora=agora)


# ------------------------------------------------------------------------------------------ ONB-221: retomada


async def test_onb_221_656_no_v2_retoma_do_nsu_do_an_avisa_e_o_cons_nsu_encurta_o_intervalo(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/hook"))
    await sessao_db.commit()
    inicio = an.relogio["agora"]
    an.distribuicao.append(
        ret_dist("656", ult=500, maximo=500, motivo="Rejeicao: Consumo Indevido")
    )
    recebida = await _sincronizar(cliente, cab)
    assert recebida.json()["ultimo_nsu"] == f"{500:015d}"

    avisos_ = (
        await sessao_db.scalars(
            select(WebhookDelivery).where(WebhookDelivery.tipo_evento == "recebido.nsu_pulado")
        )
    ).all()
    assert [(a.payload["de"], a.payload["ate"]) for a in avisos_] == [(f"{1:015d}", f"{500:015d}")]
    assert "consNSU" in avisos_[0].payload["orientacao"]

    an.relogio["agora"] = inicio + timedelta(hours=1, minutes=3)
    an.distribuicao.append(_sem_documento(200))
    pontual = await _sincronizar(cliente, cab, nsu="200")
    assert [(i["de"], i["ate"]) for i in pontual.json()["intervalos_pulados"]] == [
        (f"{1:015d}", f"{199:015d}"),
        (f"{201:015d}", f"{500:015d}"),
    ]
    an.distribuicao.append(_sem_documento(500))
    seguinte = await _sincronizar(cliente, cab)
    assert seguinte.status_code == 200, seguinte.text
    assert f"<ultNSU>{500:015d}</ultNSU>".encode() in an.pedidos[-1][1]


async def test_onb_221_656_no_v1_adota_e_o_cons_nsu_fecha_o_intervalo(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(ret_dist("656", ult=2, maximo=2, motivo="x"))
    recebida = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert recebida.json()["ultimo_nsu"] == f"{2:015d}"

    # Passado o bloqueio: o mesmo 656 não registra de novo o que já está coberto.
    await sessao_db.execute(update(DistribuicaoDfeInteressado).values(bloqueado_ate=None))
    await sessao_db.execute(
        update(DfeControle).values(updated_at=datetime.now(UTC) - timedelta(minutes=5))
    )
    await sessao_db.commit()
    an.distribuicao.append(ret_dist("656", ult=2, maximo=2, motivo="x"))
    repetida = await _consultar_v1(cliente, cab, ult_nsu="2")
    assert len(repetida.json()["intervalos_pulados"]) == 1

    for numero in (1, 2):
        await sessao_db.execute(update(DistribuicaoDfeInteressado).values(bloqueado_ate=None))
        await sessao_db.execute(
            update(DfeControle).values(updated_at=datetime.now(UTC) - timedelta(minutes=5))
        )
        await sessao_db.commit()
        an.distribuicao.append(_sem_documento(numero))
        resposta = await _consultar_v1(cliente, cab, nsu=str(numero))
        assert resposta.status_code == 200, resposta.text
    assert resposta.json()["intervalos_pulados"] == []
    controle = await cliente.get("/v1/nfe/dfe/controle", headers=cab)
    assert controle.json()["intervalos_pulados"] == []


async def _configurar(cliente, cabecalho, **corpo):
    return await cliente.post("/v2/recebidos/configurar", json=corpo, headers=cabecalho)


async def test_onb_221_nsu_inicial_informado_com_trilha(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    for invalido in ("0", "000", "abc", "1" * 16):
        assert (await _configurar(cliente, cab, nsu_inicial=invalido)).status_code == 422, invalido

    configurado = await _configurar(cliente, cab, nsu_inicial="500")
    assert configurado.status_code == 200, configurado.text
    assert configurado.json()["ultimo_nsu"] == f"{500:015d}"

    an.distribuicao.append(_sem_documento(500))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert f"<ultNSU>{500:015d}</ultNSU>".encode() in an.pedidos[-1][1]
    eventos = (
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "configurar_nsu_inicial")
        )
    ).all()
    assert [e.detalhe["numero"] for e in eventos] == [f"{500:015d}"]


async def test_onb_221_producao_nao_habilitada_nao_configura(
    cliente, tenant_pronto, endpoints_an
) -> None:
    resposta = await _configurar(
        cliente, tenant_pronto["cabecalho"], nsu_inicial="5", ambiente="producao"
    )
    assert resposta.status_code == 403, resposta.text


# ------------------------------------------------------------------------------------------ ONB-221: controle


async def test_onb_221_controle_diz_por_que_o_outro_tenant_esta_barrado_sem_dizer_quem(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    an.relogio["agora"] = datetime(2026, 12, 12, 15, 0, 0, 123456, tzinfo=UTC)
    for numero in range(1, 21):
        an.distribuicao.append(_sem_documento(numero))
        assert (await _sincronizar(cliente, cab_a, nsu=str(numero))).status_code == 200
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab_a)).status_code == 200

    resposta = await cliente.get("/v2/recebidos/controle", headers=cab_b)
    (homologacao,) = resposta.json()["controles"]
    assert (homologacao["ambiente"], homologacao["ultimo_nsu"], homologacao["completo"]) == (
        "homologacao",
        "0" * 15,
        False,
    )
    # Arredondado para cima ao segundo: a fração diria quando o outro consultou.
    assert [(e["motivo"], e["ate"]) for e in homologacao["esperas"]] == [
        ("sem_documentos", "2026-12-12T16:02:01Z"),
        ("limite_consultas", "2026-12-12T16:02:01Z"),
    ]
    barrada = await _sincronizar(cliente, cab_b)
    assert barrada.json()["proxima_consulta_em"] == "2026-12-12T16:02:01+00:00"
    tenant_a = await sessao_db.scalar(
        select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
    )
    for segredo in (str(tenant_a.id), tenant_a.slug):
        assert segredo not in resposta.text

    do_a = (await cliente.get("/v2/recebidos/controle", headers=cab_a)).json()["controles"]
    assert [e["motivo"] for e in do_a[0]["esperas"]] == ["sem_documentos", "limite_consultas"]


async def test_onb_221_controle_mostra_a_vez_em_uso_e_nada_a_quem_nao_tem_o_certificado(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    preso = _Preso()
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: preso
    primeira = asyncio.create_task(_sincronizar(cliente, cab_a))
    while not preso.chamadas_feitas:
        await asyncio.sleep(0.01)

    do_b = (await cliente.get("/v2/recebidos/controle", headers=cab_b)).json()["controles"]
    assert [e["motivo"] for e in do_b[0]["esperas"]] == ["consulta_em_andamento"]
    sem_a1 = (await tenant_com_escopo(cliente))["cabecalho"]
    vazio = await cliente.get(
        "/v2/recebidos/controle", params={"interessado": CNPJ_INTERESSADO}, headers=sem_a1
    )
    assert vazio.json()["controles"] == []
    preso.liberar.set()
    assert (await primeira).status_code == 200


async def test_onb_221_controle_com_dois_certificados_ativos_segue_legivel_sem_as_esperas(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    """O certificado só autoriza ver as esperas do interessado; o cursor guardado é do tenant e não depende dele."""
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(_sem_documento(5))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (antes,) = (await cliente.get("/v2/recebidos/controle", headers=cab)).json()["controles"]
    assert [e["motivo"] for e in antes["esperas"]] == ["sem_documentos"]
    await _enviar_a1(cliente, cab)
    await sessao_db.execute(update(TenantCertificate).values(ativo=True))
    await sessao_db.commit()

    resposta = await cliente.get("/v2/recebidos/controle", headers=cab)

    assert resposta.status_code == 200, resposta.text
    (depois,) = resposta.json()["controles"]
    assert depois == {**antes, "esperas": []}


def test_onb_221_intervalos_encurtam_partem_e_somem() -> None:
    def pares(lista):
        return [(int(i["de"]), int(i["ate"])) for i in lista]

    base = [{"de": f"{1:015d}", "ate": f"{3:015d}"}, {"de": f"{9:015d}", "ate": f"{9:015d}"}]
    assert pares(intervalos.sem_nsu(base, "1")) == [(2, 3), (9, 9)]
    assert pares(intervalos.sem_nsu(base, "3")) == [(1, 2), (9, 9)]
    assert pares(intervalos.sem_nsu(base, "2")) == [(1, 1), (3, 3), (9, 9)]
    assert pares(intervalos.sem_nsu(base, "9")) == [(1, 3)]
    assert pares(intervalos.sem_nsu(base, "5")) == [(1, 3), (9, 9)]


@pytest.mark.parametrize("rota_", ["v1", "v2"])
async def test_onb_221_a1_que_nao_abre_devolve_a_vaga_e_a_vez(
    cliente, tenant_pronto, endpoints_an, an_de_verdade, sessao_db, monkeypatch, rota_
) -> None:
    """Falha na abertura, depois de tomada a vez: nada chegou ao AN, então nada fica contado nem marcado."""

    async def falha(*args, **kwargs):
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe="cofre indisponível")

    monkeypatch.setattr(transporte_tenant, "transporte_do_tenant", falha)
    cab = tenant_pronto["cabecalho"]
    if rota_ == "v1":
        resposta = await _consultar_v1(cliente, cab, nsu="1")
    else:
        resposta = await _sincronizar(cliente, cab, nsu="1")
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE", resposta.text
    registro = await _registro_do_an(sessao_db)
    assert (registro.consultas_pontuais, registro.transmitindo_ate) == ([], None)
    assert an_de_verdade.chamadas(URL_DIST_HOMOLOGACAO) == 0


@pytest.mark.parametrize(
    ("cnpj", "valido_ate", "interessado", "alcanca"),
    [
        (None, None, CPF, True),
        (None, None, OUTRO_CPF, False),
        (None, None, CNPJ_INTERESSADO, False),
        (CNPJ_INTERESSADO, None, CNPJ_INTERESSADO[:8] + "909", False),
        (CNPJ_INTERESSADO, -1, CNPJ_INTERESSADO, False),
        (CNPJ_INTERESSADO, 1, CNPJ_INTERESSADO, True),
        (CNPJ_INTERESSADO, None, "99999999000191", False),
    ],
)
def test_onb_221_quem_ve_as_esperas_de_um_interessado(
    monkeypatch, cnpj, valido_ate, interessado, alcanca
) -> None:
    agora = datetime.now(UTC)
    monkeypatch.setattr(certificados, "abrir_em_memoria", lambda registro: SimpleNamespace(cpf=CPF))
    registro = TenantCertificate(
        cnpj=cnpj, valido_ate=None if valido_ate is None else agora + timedelta(days=valido_ate)
    )
    assert recebidos._do_certificado(registro, interessado, agora) is alcanca
    assert recebidos._do_certificado(None, interessado, agora) is False


async def test_onb_221_e_cpf_nao_ve_a_espera_de_outro_cpf(
    cliente, tenant_pronto, endpoints_an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, cab, pfx_e_cpf())
    for documento in (CPF, OUTRO_CPF):
        sessao_db.add(
            DistribuicaoDfeInteressado(
                documento="nfe",
                interessado=documento,
                ambiente="2",
                consultas_pontuais=[],
                bloqueado_ate=datetime.now(UTC) + timedelta(minutes=30),
            )
        )
    await sessao_db.commit()

    async def ver(**parametros) -> list:
        resposta = await cliente.get("/v2/recebidos/controle", params=parametros, headers=cab)
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["controles"]

    assert await ver(interessado=OUTRO_CPF) == []
    (proprio,) = await ver(interessado=CPF)
    assert [e["motivo"] for e in proprio["esperas"]] == ["consumo_indevido"]


async def test_onb_221_validade_sem_certificado_fica_para_a_abertura(sessao_db, tenant_id) -> None:
    await transporte_tenant.TransporteDoTenant(sessao_db, tenant_id).conferir_validade()


def test_onb_221_prazo_ja_redondo_nao_muda() -> None:
    redondo = datetime(2026, 12, 12, 15, tzinfo=UTC)
    assert uso_do_an.ao_segundo(redondo) == redondo


async def test_onb_221_656_abaixo_do_que_foi_pedido_nao_registra_intervalo(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    """O cliente pede a partir do 800 e o AN responde 656 com o 500: nada ficou para trás, o controle não anda."""
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(ret_dist("656", ult=500, maximo=500, motivo="x"))
    recebida = await _consultar_v1(cliente, tenant_pronto["cabecalho"], ult_nsu="800")
    assert recebida.status_code == 200, recebida.text
    assert (recebida.json()["ultimo_nsu"], recebida.json()["intervalos_pulados"]) == ("0" * 15, [])
    assert recebida.json()["ultimo_nsu_do_an"] == f"{500:015d}"


# ------------------------------------------------------------------------------------------ ONB-221: quinta rodada

HORA_E_POUCO = timedelta(hours=1, minutes=3)


class _AnSequencial:
    """AN de mentira pela leitura da NT §3.11.4.1: `distNSU` fora do último número do CNPJ recebe 656 com ele."""

    def __init__(self, ultimo: int) -> None:
        self.ultimo = ultimo
        self.pedidos: list[int] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        pedido = int(corpo.split(b"<ultNSU>")[1].split(b"<")[0])
        self.pedidos.append(pedido)
        if pedido != self.ultimo:
            return ret_dist("656", ult=self.ultimo, maximo=self.ultimo, motivo="Consumo Indevido")
        return _sem_documento(self.ultimo)


async def _enviar_a1(cliente, cabecalho) -> None:
    enviado = await cliente.post(
        "/v1/me/certificados",
        headers=cabecalho,
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
    )
    assert enviado.status_code in (200, 201), enviado.text


async def _controle_v2(cliente, cabecalho, **parametros) -> list:
    resposta = await cliente.get("/v2/recebidos/controle", params=parametros, headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()["controles"]


async def _avisos(sessao_db, tipo: str) -> list:
    sessao_db.expire_all()
    consulta = select(WebhookDelivery).where(WebhookDelivery.tipo_evento == tipo)
    return [a.payload for a in (await sessao_db.scalars(consulta.order_by(WebhookDelivery.id)))]


async def _envelhecer_v1(sessao_db) -> None:
    """Passa o intervalo mínimo entre consultas do `/v1` sem apagar o controle."""
    await sessao_db.execute(
        update(DfeControle).values(updated_at=datetime.now(UTC) - timedelta(minutes=5))
    )
    await sessao_db.commit()


async def _passar_as_esperas(sessao_db) -> None:
    """Como se a hora tivesse passado, para o `/v1`, que lê o relógio de verdade."""
    await sessao_db.execute(
        update(DistribuicaoDfeInteressado).values(
            bloqueado_ate=None, sem_documentos_ate=None, consultas_pontuais=[]
        )
    )
    await _envelhecer_v1(sessao_db)


def _ilegivel(ret: bytes) -> bytes:
    """O mesmo retorno com o conteúdo do `docZip` corrompido."""
    inicio = ret.index(b">", ret.index(b"<docZip")) + 1
    return ret[:inicio] + b"AAAA" + ret[ret.index(b"</docZip>") :]


async def test_onb_221_nsu_inicial_alto_demais_e_desmentido_pelo_an_uma_vez(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/hook"))
    await sessao_db.commit()
    simulado = _AnSequencial(500)
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: simulado
    configurado = await _configurar(cliente, cab, nsu_inicial="5000")
    assert configurado.json()["completo"] is False, "nada do AN comprovou o número ainda"

    recusa = await _sincronizar(cliente, cab)
    assert (recusa.json()["cstat"], recusa.json()["ultimo_nsu"]) == ("656", f"{500:015d}")
    assert recusa.json()["intervalos_pulados"] == []
    (aviso,) = await _avisos(sessao_db, "recebido.nsu_corrigido")
    assert (aviso["de"], aviso["para"]) == (f"{5000:015d}", f"{500:015d}")
    (evento,) = (
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "corrigir_nsu_inicial_pelo_an")
        )
    ).all()
    assert evento.detalhe["numero"] == f"{500:015d}"

    an.relogio["agora"] += HORA_E_POUCO
    assert (await _sincronizar(cliente, cab)).json()["cstat"] == "137"
    assert simulado.pedidos == [5000, 500]
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["completo"] is True


@pytest.mark.parametrize("do_an", [0, 300], ids=["sem-numero", "segundo-recuo"])
async def test_onb_221_o_cursor_so_recua_contra_o_numero_declarado(
    cliente, tenant_pronto, endpoints_an, an, do_an
) -> None:
    cab = tenant_pronto["cabecalho"]
    assert (await _configurar(cliente, cab, nsu_inicial="5000")).status_code == 200
    esperado = 5000
    if do_an:
        an.distribuicao.append(ret_dist("656", ult=500, maximo=500, motivo="x"))
        await _sincronizar(cliente, cab)
        an.relogio["agora"] += HORA_E_POUCO
        esperado = 500
    an.distribuicao.append(ret_dist("656", ult=do_an, maximo=500, motivo="x"))
    resposta = await _sincronizar(cliente, cab)
    assert resposta.json()["ultimo_nsu"] == f"{esperado:015d}", resposta.text


async def test_onb_221_o_dono_corrige_o_nsu_inicial_ate_chegar_o_primeiro_documento(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    assert (await _configurar(cliente, cab, nsu_inicial="5000")).status_code == 200
    an.distribuicao.append(_sem_documento(5000))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    corrigido = await _configurar(cliente, cab, nsu_inicial="3")
    assert corrigido.status_code == 200, corrigido.text
    assert (corrigido.json()["ultimo_nsu"], corrigido.json()["completo"]) == (f"{3:015d}", False)
    eventos = (
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.acao == "configurar_nsu_inicial")
            .order_by(AuditoriaEvento.seq)
        )
    ).all()
    assert [e.detalhe["motivo"] for e in eventos] == [f"anterior {0:015d}", f"anterior {5000:015d}"]
    assert {e.recurso_id for e in eventos} == {CNPJ_INTERESSADO}

    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(ret_dist("138", ult=4, maximo=4, docs=((4, res_nfe(chave(4))),)))
    assert (await _sincronizar(cliente, cab)).json()["nsus_gravados"] == 1
    tarde = await _configurar(cliente, cab, nsu_inicial="2")
    assert tarde.status_code == 409 and tarde.json()["codigo"] == "DISTRIBUICAO_JA_CONFIGURADA"
    assert "/v2/recebidos/sincronizar" in tarde.json()["detail"]


async def test_onb_221_dois_656_seguidos_guardam_os_dois_intervalos(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    for ultimo in (5, 9):
        an.distribuicao.append(ret_dist("656", ult=ultimo, maximo=ultimo + 3, motivo="x"))
        resposta = await _sincronizar(cliente, cab)
        an.relogio["agora"] += HORA_E_POUCO
    assert [(i["de"], i["ate"]) for i in resposta.json()["intervalos_pulados"]] == [
        (f"{1:015d}", f"{5:015d}"),
        (f"{6:015d}", f"{9:015d}"),
    ]
    assert resposta.json()["max_nsu"] == f"{12:015d}", "o maxNSU acompanha a adoção"
    # O `ultNSU` no 656 de um `consNSU` não é ponto de retomada (§3.11.4.1 fala do `distNSU`).
    an.distribuicao.append(ret_dist("656", ult=20, maximo=20, motivo="x"))
    pontual = await _sincronizar(cliente, cab, nsu="2")
    assert pontual.json()["ultimo_nsu"] == f"{9:015d}", pontual.text


@pytest.mark.parametrize("via", ["v1", "v2"])
async def test_onb_221_intervalo_so_fecha_com_documento_gravado_ou_137(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, via
) -> None:
    cab = tenant_pronto["cabecalho"]
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an

    async def pedir(**pedido) -> dict:
        await _passar_as_esperas(sessao_db)
        if via == "v1":
            resposta = await _consultar_v1(cliente, cab, **pedido)
        else:
            an.relogio["agora"] += HORA_E_POUCO
            resposta = await _sincronizar(cliente, cab, **pedido)
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    def abertos(corpo: dict) -> list:
        return [(int(i["de"]), int(i["ate"]), i["motivo"]) for i in corpo["intervalos_pulados"]]

    an.distribuicao.append(ret_dist("656", ult=6, maximo=6, motivo="x"))
    corpo = await pedir(**({"ult_nsu": "0"} if via == "v1" else {}))
    assert abertos(corpo) == [(1, 6, None)]

    um = ret_dist("138", ult=1, maximo=6, docs=((1, res_nfe(chave(1))),))
    an.distribuicao.append(_ilegivel(um))
    corpo = await pedir(nsu="1")
    assert abertos(corpo) == [(1, 1, "documento_ilegivel"), (2, 6, None)]
    # Recusa do AN (589) não diz nada sobre o NSU.
    an.distribuicao.append(ret_dist("589", ult=0, maximo=0, motivo="Rejeicao"))
    assert abertos(await pedir(nsu="3")) == [(1, 1, "documento_ilegivel"), (2, 6, None)]
    an.distribuicao.append(_sem_documento(3))
    assert abertos(await pedir(nsu="3")) == [
        (1, 1, "documento_ilegivel"),
        (2, 2, None),
        (4, 6, None),
    ]
    an.distribuicao.append(um)
    assert abertos(await pedir(nsu="1")) == [(2, 2, None), (4, 6, None)]
    if via == "v1":
        # A releitura contínua que entrega o NSU também o fecha (só o `/v1` deixa pedir de um ponto anterior).
        an.distribuicao.append(ret_dist("138", ult=6, maximo=6, docs=((2, res_nfe(chave(2))),)))
        assert abertos(await pedir(ult_nsu="1")) == [(4, 6, None)]


async def test_onb_221_documento_fora_do_xsd_nao_fecha_o_intervalo_no_v2(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("656", ult=2, maximo=2, motivo="x"))
    await _sincronizar(cliente, cab)
    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, b"<resNFe/>"),)))
    corpo = (await _sincronizar(cliente, cab, nsu="1")).json()
    assert corpo["nsus_gravados"] == 0, corpo
    assert [(int(i["de"]), int(i["ate"]), i["motivo"]) for i in corpo["intervalos_pulados"]] == [
        (1, 1, "documento_ilegivel"),
        (2, 2, None),
    ]


async def test_onb_221_intervalos_do_v1_sao_por_ambiente(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, monkeypatch
) -> None:
    """Só a habilitação de produção e a URL são dubladas; nada sai da máquina."""
    cab = tenant_pronto["cabecalho"]
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    url_de_homologacao = nfe_dfe._url_distribuicao

    async def url(db, *, ambiente: str) -> str:
        return await url_de_homologacao(db, ambiente="2")

    monkeypatch.setattr(nfe_dfe, "exigir_producao_habilitada", lambda *a, **k: None)
    monkeypatch.setattr(nfe_dfe, "_url_distribuicao", url)

    async def pedir(ambiente: str, ret: bytes, **pedido) -> list:
        await _passar_as_esperas(sessao_db)
        if ambiente == "1":
            ret = ret.replace(b"<tpAmb>2<", b"<tpAmb>1<")
        an.distribuicao.append(ret)
        resposta = await _consultar_v1(cliente, cab, ambiente=ambiente, **pedido)
        assert resposta.status_code == 200, resposta.text
        return [
            (i["ambiente"], int(i["de"]), int(i["ate"]))
            for i in resposta.json()["intervalos_pulados"]
        ]

    def atraso(ult: int) -> bytes:
        return ret_dist("656", ult=ult, maximo=ult, motivo="x")

    assert await pedir("2", atraso(500), ult_nsu="0") == [("2", 1, 500)]
    # Cada ambiente responde com os intervalos dele.
    assert await pedir("1", atraso(300), ult_nsu="0") == [("1", 1, 300)]
    assert await pedir("1", _sem_documento(200), nsu="200") == [("1", 1, 199), ("1", 201, 300)]
    assert await pedir("2", _sem_documento(100), nsu="100") == [("2", 1, 99), ("2", 101, 500)]
    # O mesmo número de novo, no mesmo ambiente, não registra outra vez.
    assert len(await pedir("1", atraso(300), ult_nsu="0")) == 2


async def test_onb_221_quem_perde_a_vez_para_outro_tenant_nao_parece_em_dia(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    docs = tuple((n, res_nfe(chave(n))) for n in (1, 2, 3))
    an.distribuicao.append(ret_dist("138", ult=3, maximo=3, docs=docs))
    assert (await _sincronizar(cliente, cab_a)).status_code == 200
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert (a["completo"], a["barrado_desde"]) == (True, None)
    # Barrado pela própria espera não é atraso: nada a anotar.
    assert (await _sincronizar(cliente, cab_a)).status_code == 429
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert (a["completo"], a["barrado_desde"]) == (True, None)

    # B, que nunca consultou, é barrado pela espera de A.
    assert (await _sincronizar(cliente, cab_b)).status_code == 429
    (b,) = await _controle_v2(cliente, cab_b, ambiente="homologacao")
    assert (b["completo"], b["ultima_consulta_em"], b["barrado_motivo"]) == (
        False,
        None,
        "sem_documentos",
    )
    primeiro = b["barrado_desde"]
    assert primeiro is not None
    assert (await _sincronizar(cliente, cab_b)).status_code == 429
    (b,) = await _controle_v2(cliente, cab_b, ambiente="homologacao")
    assert b["barrado_desde"] == primeiro, "desde quando é a primeira recusa"


async def test_onb_221_consulta_alheia_tira_o_completo_e_a_propria_o_devolve(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    an.distribuicao.append(_sem_documento(0))
    await _sincronizar(cliente, cab_a)
    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(_sem_documento(0))
    await _sincronizar(cliente, cab_b)

    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert (a["completo"], a["ultimo_nsu"]) == (False, "0" * 15)
    lista = await cliente.get("/v2/recebidos", headers=cab_a)
    assert lista.json()["completo"] is False
    assert (await _sincronizar(cliente, cab_a)).status_code == 429
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert (a["completo"], a["barrado_motivo"]) == (False, "sem_documentos")
    assert a["ultima_consulta_em"] is not None

    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab_a)).status_code == 200
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert (a["completo"], a["barrado_desde"], a["barrado_motivo"]) == (True, None, None)


async def test_onb_221_controle_do_v1_tambem_diz_que_nao_consultou(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an

    async def controle(cab) -> dict:
        return (await cliente.get("/v1/nfe/dfe/controle", headers=cab)).json()

    assert (await controle(cab_a))["ultima_consulta_em"] is None, "nunca consultou"
    an.distribuicao.append(_sem_documento(0))
    assert (await _consultar_v1(cliente, cab_a, ult_nsu="0")).status_code == 200
    a = await controle(cab_a)
    assert a["barrado_desde"] is None
    assert a["ultima_consulta_em"] is not None
    await _envelhecer_v1(sessao_db)
    assert (await _consultar_v1(cliente, cab_a, ult_nsu="0")).status_code == 429
    assert (await controle(cab_a))["barrado_desde"] is None, "a própria espera não é atraso"

    assert (await _consultar_v1(cliente, cab_b, ult_nsu="0")).status_code == 429
    b = await controle(cab_b)
    assert (b["ultima_consulta_em"], b["barrado_motivo"]) == (None, "sem_documentos")
    primeiro = b["barrado_desde"]
    # A recusa não arma o intervalo mínimo entre consultas: continua 429, não 422.
    assert (await _consultar_v1(cliente, cab_b, ult_nsu="0")).status_code == 429
    assert (await controle(cab_b))["barrado_desde"] == primeiro

    await _passar_as_esperas(sessao_db)
    an.distribuicao.append(_sem_documento(0))
    assert (await _consultar_v1(cliente, cab_b, ult_nsu="0")).status_code == 200
    b = await controle(cab_b)
    assert b["barrado_desde"] is None and b["ultima_consulta_em"] is not None


async def test_onb_221_mdfe_anota_a_recusa_no_controle(
    cliente, catalogo_mdfe, app_teste, sessao_db
) -> None:
    cab_a = (await tenant_com_escopo(cliente))["cabecalho"]
    cab_b = (await tenant_com_escopo(cliente))["cabecalho"]
    for cab in (cab_a, cab_b):
        await _enviar_a1(cliente, cab)
    duble = DubleMdfe()
    duble.respostas.append(ret_mdfe("137", ult=0, maximo=0))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    assert (
        await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab_a)
    ).status_code == 200
    barrada = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab_b)
    assert barrada.status_code == 429, barrada.text
    linhas = (
        await sessao_db.execute(
            select(
                DistribuicaoDfeControle.barrado_motivo, DistribuicaoDfeControle.consultado_em
            ).order_by(DistribuicaoDfeControle.consultado_em)
        )
    ).all()
    assert [(motivo, em is not None) for motivo, em in linhas] == [
        (None, True),
        ("sem_documentos", False),
    ]
    assert (await _registro_do_an(sessao_db)).respondida_em is not None


@pytest.mark.parametrize("via", ["v2", "v1", "mdfe", "a1"])
async def test_onb_221_um_prazo_so_encerra_a_consulta(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, catalogo_mdfe, monkeypatch, via
) -> None:
    cab = tenant_pronto["cabecalho"]
    monkeypatch.setattr(uso_do_an, "TETO_DA_CHAMADA_S", 0.3)
    preso = _Preso()
    app_teste.dependency_overrides[recebidos.obter_transporte] = lambda: preso
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: preso
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: preso
    if via == "v2":
        pedido = _sincronizar(cliente, cab, nsu="1")
    elif via == "v1":
        pedido = _consultar_v1(cliente, cab, nsu="1")
    elif via == "mdfe":
        await _enviar_a1(cliente, cab)
        pedido = cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    else:

        async def abrir(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(transporte_tenant, "transporte_do_tenant", abrir)
        app_teste.dependency_overrides.pop(recebidos.obter_transporte)
        pedido = _sincronizar(cliente, cab, nsu="1")
    # Sem o prazo, o teste falha aqui em vez de travar a suíte.
    resposta = await asyncio.wait_for(pedido, 20)
    assert resposta.status_code == 504, resposta.text
    registro = await sessao_db.scalar(select(DistribuicaoDfeInteressado))
    assert (registro.transmitindo_ate, registro.transmitindo_por) == (None, None)
    contadas = 1 if via in ("v2", "v1") else 0
    assert len(registro.consultas_pontuais) == contadas, "a que não saiu devolve a vaga"


async def test_onb_221_abertura_transmissao_e_gravacao_dividem_o_mesmo_prazo(
    banco_limpo, monkeypatch
) -> None:
    monkeypatch.setattr(uso_do_an, "TETO_DA_CHAMADA_S", 0.6)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    async with obter_sessionmaker()() as sessao:
        with pytest.raises(ErroTransporte):
            async with uso_do_an.vez_no_an(
                sessao,
                quem,
                agora=datetime.now(UTC),
                distribuicao=True,
                abrir=lambda: asyncio.sleep(0.4),
            ):
                await asyncio.sleep(0.4)


async def test_onb_221_cancelar_em_qualquer_ponto_nao_prende_a_vez(banco_limpo) -> None:
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")

    async def consultar(numero: int) -> None:
        async with (
            obter_sessionmaker()() as sessao,
            uso_do_an.vez_no_an(
                sessao,
                quem,
                agora=datetime.now(UTC) + timedelta(microseconds=numero),
                distribuicao=False,
                limite=1000,
            ),
        ):
            await asyncio.sleep(0.01)

    async def estado() -> tuple:
        async with obter_sessionmaker()() as sessao:
            linha = await sessao.scalar(select(DistribuicaoDfeInteressado))
        return (None, []) if linha is None else (linha.transmitindo_por, linha.consultas_pontuais)

    for numero in range(60):
        tarefa = asyncio.create_task(consultar(numero))
        await asyncio.sleep(numero * 0.001)
        # Cancela e torna a cancelar, como um escopo do anyio faz a cada `await`.
        while not tarefa.done():
            tarefa.cancel()
            await asyncio.sleep(0.001)
        dono, _ = await estado()
        assert dono is None, f"marca presa no cancelamento {numero}"


async def test_onb_221_e_cnpj_nao_ve_a_espera_de_um_cpf_com_o_comeco_da_base(
    cliente, tenant_pronto, endpoints_an, sessao_db
) -> None:
    cpf = CNPJ_INTERESSADO[:8] + "909"
    sessao_db.add(
        DistribuicaoDfeInteressado(
            documento="nfe",
            interessado=cpf,
            ambiente="2",
            consultas_pontuais=[],
            bloqueado_ate=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    await sessao_db.commit()
    assert await _controle_v2(cliente, tenant_pronto["cabecalho"], interessado=cpf) == []


@pytest.mark.parametrize("via", ["v1", "v2"])
async def test_onb_221_cota_gasta_por_outro_tira_o_completo_de_quem_foi_recusado(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, via
) -> None:
    """A pontual de outro tenant não anda a sequência: só a recusa anotada diz que este não está em dia."""
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.relogio["agora"] = datetime.now(UTC)

    async def completo() -> bool:
        """No `/v1`, que não afirma `completo`, o que há a ver é a recusa anotada."""
        if via == "v1":
            corpo = (await cliente.get("/v1/nfe/dfe/controle", headers=cab_a)).json()
            return corpo["barrado_desde"] is None
        (controle,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
        return controle["completo"]

    async def pedir(cabecalho, **pedido):
        if via == "v1":
            await _envelhecer_v1(sessao_db)
            return await _consultar_v1(cliente, cabecalho, **pedido)
        return await _sincronizar(cliente, cabecalho, **pedido)

    an.distribuicao.append(_sem_documento(0))
    assert (await pedir(cab_a, **({"ult_nsu": "0"} if via == "v1" else {}))).status_code == 200
    assert await completo() is True
    for numero in range(1, 21):
        an.distribuicao.append(_sem_documento(numero))
        assert (await _sincronizar(cliente, cab_b, nsu=str(numero))).status_code == 200
    assert await completo() is True, "consulta por NSU de outro, sozinha, não muda nada"

    assert (await pedir(cab_a, nsu="30")).status_code == 429
    assert await completo() is False
