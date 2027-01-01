"""O motor dentro do próprio roteiro: configuração fixa em homologação, tabelas criadas e as rotas sem abrir porta."""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from urllib.parse import urlsplit

import httpx
from alembic import command
from alembic.config import Config
from app.certificates.cofre import CertificadoA1
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.danfe import fora_do_laco
from app.db.session import dispose_engine
from app.nfse.constants import enderecos
from app.nfse.errors import ErroSefin
from app.nfse.factory import cliente_sefin
from app.webhooks import avisos
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    load_pem_private_key,
)
from cryptography.hazmat.primitives.serialization.pkcs12 import serialize_key_and_certificates

from scripts.teste_restrita.conversa import Parada
from scripts.teste_restrita.dados import AMBIENTE, LEIAUTE
from scripts.teste_restrita.relatorio import RAIZ

HOST = "sefin.producaorestrita.nfse.gov.br"
#: Um proxy do ambiente levaria o pedido por outro caminho, fora da trava de produção.
_PROXIES = frozenset({"http_proxy", "https_proxy", "all_proxy", "no_proxy"})


@contextmanager
def sem_ambiente() -> Iterator[None]:
    """Nenhuma variável do computador configura o motor. Tudo volta ao sair."""
    antes = dict(os.environ)
    for nome in antes:
        if nome.lower() in Settings.model_fields or nome.lower() in _PROXIES:
            del os.environ[nome]
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(antes)


@contextmanager
def configurado(url_do_banco: str) -> Iterator[Settings]:
    """Só os valores daqui valem: nem `.env` nem variável do ambiente chegam ao motor. Tudo volta ao sair."""
    arquivo = Settings.model_config.get("env_file")
    with sem_ambiente():
        os.environ.update(
            ENVIRONMENT="development",
            NFSE_ADAPTER="sefin",
            DATABASE_URL=url_do_banco,
            # Nova a cada execução e só na memória: o certificado selado com ela não abre depois.
            MASTER_ENCRYPTION_KEY=base64.b64encode(secrets.token_bytes(32)).decode(),
        )
        Settings.model_config["env_file"] = None
        get_settings.cache_clear()
        try:
            conf = get_settings()
            conferir(conf)
            yield conf
        finally:
            Settings.model_config["env_file"] = arquivo
            get_settings.cache_clear()


def conferir(conf: Settings) -> None:
    """O destino é a Produção Restrita, e nada na configuração o desvia."""
    destino = urlsplit(conf.sefin_base_url or enderecos(AMBIENTE, LEIAUTE).sefin)
    if (
        AMBIENTE.value != "homologacao"
        or destino.scheme != "https"
        or destino.hostname != HOST
        or conf.is_production
        or conf.sefin_permitir_host_nao_oficial
    ):
        raise Parada("o destino não é a Produção Restrita", codigo="AMBIENTE")


def criar_tabelas() -> None:
    config = Config(str(RAIZ / "alembic.ini"))
    config.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(config, "head")


@asynccontextmanager
async def rotas() -> AsyncIterator[httpx.AsyncClient]:
    # Importado aqui: o módulo monta a aplicação com a configuração que encontra.
    from app.api.v1.nfe_emissao import obter_cota
    from app.main import criar_app

    aplicacao = criar_app()
    # A cota compartilhada é contada no Redis, que o roteiro não tem; aqui há um processo só.
    cota = EmissaoCota.padrao()
    aplicacao.dependency_overrides[obter_cota] = lambda: cota
    transporte = httpx.ASGITransport(app=aplicacao)
    try:
        async with httpx.AsyncClient(
            transport=transporte, base_url="http://roteiro", timeout=None
        ) as cliente:
            yield cliente
    finally:
        # O que o encerramento do servidor faria: aqui não há servidor.
        await avisos.esperar_avisos(avisos.PRAZO_NO_ENCERRAMENTO_S)
        await dispose_engine()
        await asyncio.to_thread(fora_do_laco.encerrar)


def pfx_em_memoria(certificado: CertificadoA1) -> tuple[bytes, str]:
    """O mesmo certificado num PKCS#12 de senha sorteada, para o cofre do motor selar no banco do teste."""
    folha, cadeia, _ = certificado.para_conferencia()
    chave = load_pem_private_key(certificado._key_pem, password=None)
    senha = secrets.token_urlsafe(32)
    pfx = serialize_key_and_certificates(
        b"teste",
        chave,  # type: ignore[arg-type]  # a conferência já exigiu RSA
        folha,
        list(cadeia),
        BestAvailableEncryption(senha.encode()),
    )
    return pfx, senha


def consulta_na_sefin(certificado: CertificadoA1, conf: Settings) -> Callable[[str], bytes]:
    """Pergunta a nota à SEFIN pela chave (`GET /nfse/{chave}`), pelo cliente do motor."""

    def consultar(chave: str) -> bytes:
        cliente = cliente_sefin(None, conf, AMBIENTE, certificado, LEIAUTE)
        try:
            return cliente.consultar_nfse(chave).nfse_xml
        except ErroSefin as exc:
            codigos = ", ".join(m.codigo for m in exc.mensagens if m.codigo)
            raise Parada(
                "a SEFIN não devolveu a nota na consulta. Ela foi autorizada: rode de novo mais tarde",
                codigo=codigos or "CONSULTA",
            ) from exc
        finally:
            cliente.fechar()

    return consultar
