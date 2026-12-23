"""Regras de plataforma do contrato (ONB-074, ONB-080 e ONB-221) pela rota, com PostgreSQL real e dublês de autorizador.

Os ids que o `sefin` e o `an` não cobrem usam os mesmos auxiliares dos testes da NFS-e v2 e dos recebidos.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from app.api.v1 import nfe_dfe, nfe_emissao
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.core.middleware_corpo import LimiteDoCorpo
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import DfeControle, Invoice
from app.db.models.municipio import MunicipioNFSe
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.trilha import transacao_da_trilha
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.contrato_v2_transportes_comum import contar
from tests.recebidos_comum import URL_DIST_HOMOLOGACAO, ret_dist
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
from tests.test_integracoes import pronto
from tests.test_recebidos_rotas import _sincronizar, an, endpoints_an

__all__ = ["an", "endpoints_an", "pronto", "sefin", "tenant"]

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


@pytest.mark.parametrize(
    ("provedor", "codigo"),
    [
        (None, "MUNICIPIO_SEM_DRIVER"),
        ("abrasf_1_0", "MUNICIPIO_SEM_DRIVER"),
        ("abrasf_2_04", "MUNICIPIO_NAO_ADERENTE"),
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
    assert resposta.json()["codigo"] == codigo
    assert await contar(Invoice) == 0


def test_onb_080_autorizador_inacessivel_so_manda_repetir_quando_nada_saiu() -> None:
    definicao = CATALOGO[CodigoErro.AUTORIZADOR_INACESSIVEL]
    assert "pode ter sido recebido" not in definicao.mensagem
    assert "`pode_ter_sido_processada` for false" in definicao.proxima_acao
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
    assert barrada.json()["proxima_consulta_em"] == (inicio + timedelta(hours=1)).isoformat()
    assert barrada.headers["retry-after"] == str(30 * 60)
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 20

    # A recusa não conta, e o `distNSU` contínuo não é consulta pontual.
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    # A janela desliza: uma hora depois da primeira há uma vaga, e só uma.
    an.relogio["agora"] = inicio + timedelta(hours=1)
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
        text("SELECT jsonb_array_length(consultas_pontuais) FROM dfe_distribuicao_controle")
    )
    assert contadas == 1
