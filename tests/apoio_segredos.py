"""Todo segredo selado do banco, gravado e lido pelo caminho do próprio serviço (rotação da chave-mestra)."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.certificates import service as certificados
from app.core.config import get_settings, reload_settings
from app.core.vault import obter_cofre
from app.db.models.consumidor import Consumidor
from app.db.models.tenant import Tenant, TenantCertificate
from app.frete import service as frete
from app.frete.oauth import TokenOAuth
from app.integra_contador import servico as integra
from app.nfe import csc
from app.nfe import responsavel_tecnico_servico as responsavel
from app.nfse import credenciais
from app.tenants import service as tenants
from app.tenants.schemas import TenantCreate
from app.transportes import registro
from app.webhooks import service as webhooks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.apoio_emissao_municipal import IBGE_FICTICIO as IBGE
from tests.apoio_emissao_municipal import registrar_municipio
from tests.test_contrato_v2_credenciais import CSC
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_integra_contador_rotas import CHAVE, CONTRATANTE, _configurar, _tenant
from tests.test_integra_contador_servicos import CONTRIBUINTE, PROCURADOR, _termo
from tests.test_responsavel_tecnico import CSRT

RNTRC = "87654321"
URL = "https://destino.example/hook"

Leitor = Callable[[AsyncSession], Awaitable[Any]]


@dataclass
class Segredo:
    """`coluna` como está no inventário; `ler` abre pelo serviço com a chave-mestra vigente."""

    coluna: str
    valor: Any
    ler: Leitor


def b64(chave: bytes) -> str:
    return base64.b64encode(chave).decode()


def usar_chave(monkeypatch, chave: bytes, *anteriores: bytes) -> None:
    """O que o operador faz ao fim da rotação: troca a variável e reinicia o serviço."""
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", b64(chave))
    monkeypatch.setenv("MASTER_ENCRYPTION_KEYS_ANTERIORES", ",".join(map(b64, anteriores)))
    reload_settings()


async def gravar_todos(cliente, sessao: AsyncSession) -> list[Segredo]:
    """Um segredo de cada coluna selada, gravado como em produção (rota, quando a selagem está nela)."""
    api = await _tenant(cliente, ["leitura", "emissao", "eventos"])
    cab = {"X-API-Key": api["X-API-Key"]}
    tenant_id = uuid.UUID(api["id"])
    await _configurar(cliente, api)
    for rota, corpo in (
        ("/v2/nfce/credenciais/csc", {"uf": "GO", "ambiente": "homologacao", "csc": CSC}),
        ("/v1/me/responsavel-tecnico/csrt", {"uf": "GO", "csrt": CSRT}),
    ):
        ident = {"id_token": "1"} if "csc" in rota else {"id_csrt": "01"}
        resposta = await cliente.put(rota, json={**corpo, **ident}, headers=cab)
        assert resposta.status_code == 200, resposta.text
    transportador = await cliente.put(
        "/v2/transportador/credenciais",
        json={"cnpj": CONTRATANTE, "tipo": "rntrc", "numero": RNTRC},
        headers=cab,
    )
    assert transportador.status_code == 200, transportador.text
    dados = await cliente.put(
        "/v1/me/responsavel-tecnico",
        json={
            "cnpj": CONTRATANTE,
            "contato": "Suporte",
            "email": "suporte@example.com",
            "fone": "6232001234",
        },
        headers=cab,
    )
    assert dados.status_code == 200, dados.text
    termo = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": _termo(),
        },
        headers=cab,
    )
    assert termo.status_code == 200, termo.text

    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None
    certificado = await certificados.registrar(
        sessao, tenant_id, apelido="a1", pfx=gerar_pfx(), senha=SENHA.decode()
    )
    antigo = await webhooks.configurar_endpoint(sessao, tenant, URL)
    novo = await webhooks.configurar_endpoint(sessao, tenant, URL, rotacionar=True)
    consumidor = (await sessao.scalars(select(Consumidor))).first()
    assert consumidor is not None
    c_antigo = await webhooks.configurar_endpoint(sessao, consumidor, URL)
    c_novo = await webhooks.configurar_endpoint(sessao, consumidor, URL, rotacionar=True)
    await registrar_municipio(sessao)
    await credenciais.salvar(
        sessao,
        cofre=obter_cofre(),
        tenant_id=tenant_id,
        codigo_ibge=IBGE,
        usuario_ws="usuario-ws",
        senha_ws="senha-ws",
        token_ws="token-ws",
    )
    await frete.salvar(
        sessao,
        tenant_id,
        TokenOAuth("acesso-frete", "renovacao-frete", datetime.now(UTC) + timedelta(days=5)),
        sandbox=True,
    )
    criado, _, do_cadastro = await tenants.criar_tenant(
        sessao, TenantCreate(slug=f"wh-{uuid.uuid4().hex[:8]}", nome="Com webhook", webhook_url=URL)
    )
    await sessao.commit()
    procurador_token = await integra.token_do_procurador(sessao, tenant, get_settings(), PROCURADOR)

    certificado_id, impressao = certificado.id, certificado.fingerprint_sha256
    consumidor_id, criado_id = consumidor.id, criado.id

    async def abrir_a1(s: AsyncSession) -> str:
        registro = await s.get(TenantCertificate, certificado_id)
        assert registro is not None
        return certificados.abrir_em_memoria(registro).fingerprint_sha256

    def do_webhook(modelo: type[Any], dono: uuid.UUID) -> Leitor:
        async def ler(s: AsyncSession) -> list[str]:
            titular = await s.get(modelo, dono)
            return [parte.decode() for parte in webhooks.obter_segredos(titular)]

        return ler

    def municipal(campo: str) -> Leitor:
        async def ler(s: AsyncSession) -> str | None:
            linha = await credenciais.por_municipio(s, tenant_id=tenant_id, codigo_ibge=IBGE)
            assert linha is not None
            return credenciais.segredo(linha, campo, cofre=obter_cofre())

        return ler

    async def do_frete(s: AsyncSession) -> tuple[str, str]:
        linha = await frete.por_tenant(s, tenant_id)
        assert linha is not None and linha.refresh_token_selado is not None
        valido = await frete._token_valido(s, linha, get_settings())
        aad = frete.aad_do_tenant(tenant_id)
        return valido.access_token, obter_cofre().abrir(
            linha.refresh_token_selado, aad=aad
        ).decode()

    async def do_csc(s: AsyncSession) -> str:
        return (await csc.do_cofre(s, tenant_id=tenant_id, uf="GO", tp_amb="2")).valor

    async def do_transportador(s: AsyncSession) -> str | None:
        return await registro.do_cofre(s, tenant_id, cnpj=CONTRATANTE, tipo="rntrc")

    async def do_csrt(s: AsyncSession) -> str | None:
        dados = await responsavel.do_tenant(s, tenant_id, uf="GO")
        assert dados is not None
        return dados.csrt

    async def da_integra(s: AsyncSession) -> tuple[str, str]:
        dono = await s.get(Tenant, tenant_id)
        assert dono is not None
        aberta = await integra.credencial_do_tenant(s, dono, get_settings())
        return aberta.contratante, aberta.consumer_key

    async def do_procurador(s: AsyncSession) -> str:
        dono = await s.get(Tenant, tenant_id)
        assert dono is not None
        return await integra.token_do_procurador(s, dono, get_settings(), PROCURADOR)

    par_do_frete = ("acesso-frete", "renovacao-frete")
    return [
        Segredo("tenant_certificates.pfx_selado", impressao, abrir_a1),
        Segredo(
            "tenants.webhook_secret_anterior_selado", [antigo, novo], do_webhook(Tenant, tenant_id)
        ),
        Segredo("tenants.webhook_secret_selado", [do_cadastro], do_webhook(Tenant, criado_id)),
        Segredo(
            "consumidores.webhook_secret_selado",
            [c_antigo, c_novo],
            do_webhook(Consumidor, consumidor_id),
        ),
        Segredo(
            "consumidores.webhook_secret_anterior_selado",
            [c_antigo, c_novo],
            do_webhook(Consumidor, consumidor_id),
        ),
        Segredo(
            "credenciais_municipais.usuario_ws_criptografado", "usuario-ws", municipal("usuario_ws")
        ),
        Segredo("credenciais_municipais.senha_ws_criptografada", "senha-ws", municipal("senha_ws")),
        Segredo("credenciais_municipais.token_ws_criptografado", "token-ws", municipal("token_ws")),
        Segredo("frete_credenciais.access_token_selado", par_do_frete, do_frete),
        Segredo("frete_credenciais.refresh_token_selado", par_do_frete, do_frete),
        Segredo("credenciais_nfce.csc_selado", CSC, do_csc),
        Segredo("credenciais_transportador.numero_selado", RNTRC, do_transportador),
        Segredo("csrt_tenant.csrt_selado", CSRT, do_csrt),
        Segredo("integra_contador_credenciais.credencial_selada", (CONTRATANTE, CHAVE), da_integra),
        Segredo("integra_contador_procuradores.token_selado", procurador_token, do_procurador),
    ]


async def lidos(sessao: AsyncSession, segredos: list[Segredo]) -> dict[str, str]:
    """`coluna -> "ok"` ou o tipo da falha, abrindo cada um pelo serviço."""
    resultado: dict[str, str] = {}
    sessao.expire_all()
    for segredo in segredos:
        try:
            valor = await segredo.ler(sessao)
        except Exception as exc:
            resultado[segredo.coluna] = type(exc).__name__
        else:
            resultado[segredo.coluna] = "ok" if valor == segredo.valor else "outro valor"
    return resultado
