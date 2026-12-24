"""Regras de plataforma do contrato (ONB-074, ONB-080 e ONB-221) pela rota, com PostgreSQL real e dublês de autorizador.

Os ids que o `sefin` e o `an` não cobrem usam os mesmos auxiliares dos testes da NFS-e v2 e dos recebidos.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from app.api.v1 import nfe_dfe, nfe_emissao
from app.certificates import service as certificados
from app.contrato_v2 import exemplos_transporte as exemplos
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.core.crypto import ErroDeCriptografia
from app.core.middleware_corpo import LimiteDoCorpo
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import DfeControle, Invoice
from app.db.models.municipio import MunicipioNFSe
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.db.trilha import transacao_da_trilha
from app.mdfe import dfe_servico as servico_mdfe
from app.recebidos import uso_do_an
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from tests.contrato_v2_transportes_comum import cab as cab_transporte
from tests.contrato_v2_transportes_comum import contar, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import CNPJ_INTERESSADO, URL_DIST_HOMOLOGACAO, ret_dist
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
from tests.test_mdfe_dfe import _consultar as consultar_mdfe
from tests.test_mdfe_dfe import _Duble as DubleMdfe
from tests.test_mdfe_dfe import ret_dist as ret_mdfe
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
    fila = [
        {"type": "http.request", "body": pedaco, "more_body": indice < len(pedacos) - 1}
        for indice, pedaco in enumerate(pedacos)
    ]
    enviados: list[dict] = []

    async def receive():
        return fila.pop(0)

    async def send(mensagem):
        enviados.append(mensagem)

    scope = {"type": "http", "path": "/v2/nfe/documentos", "headers": cabecalhos}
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
    assert resposta.status_code != 413, resposta.text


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
    ("registro", "saida"),
    [
        ({"url_homologacao": "https://prefeitura.example/ws"}, "use POST /v1/emissoes"),
        ({}, "o /v1 também não o atende ainda"),
    ],
    ids=["o-v1-atende", "o-v1-nao-atende"],
)
async def test_onb_080_so_manda_ao_v1_o_municipio_que_o_v1_atende(
    cliente, pronto, sefin, sessao_db, registro, saida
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
    assert saida in resposta.json()["detail"]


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


async def test_onb_221_o_bloqueio_do_656_so_aumenta_e_o_novo_vale_depois_do_vencido(
    sessao_db,
) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    await uso_do_an.bloquear(sessao_db, quem, ate=agora - timedelta(hours=1))
    await uso_do_an.conferir_bloqueio(sessao_db, quem, agora=agora)
    await uso_do_an.bloquear(sessao_db, quem, ate=agora + timedelta(hours=1))
    await uso_do_an.bloquear(sessao_db, quem, ate=agora + timedelta(minutes=1))
    with pytest.raises(uso_do_an.EmEspera) as espera:
        await uso_do_an.conferir_bloqueio(sessao_db, quem, agora=agora)
    assert espera.value.ate == agora + timedelta(hours=1)


async def test_onb_221_consultas_simultaneas_nao_passam_do_limite(banco_limpo) -> None:
    agora = datetime.now(UTC)
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")

    async def pedir() -> bool:
        async with obter_sessionmaker()() as sessao:
            try:
                await uso_do_an.reservar_consulta_pontual(sessao, quem, limite=3, agora=agora)
            except uso_do_an.EmEspera:
                return False
            return True

    assert sorted(await asyncio.gather(*(pedir() for _ in range(8)))) == [False] * 5 + [True] * 3
