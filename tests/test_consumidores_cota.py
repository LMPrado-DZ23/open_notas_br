"""Cota e rate limit por consumidor, e isolamento cruzado em cache (ADR 0015, 2ª fatia) — Redis real.

O que se prova, cada item com o teste que falha se a regra sair:

1. a cota é **do consumidor que age**, contada depois da autenticação, com o id dele na chave do Redis: A esgota a
   própria cota e B continua atendido; o vinculado conta na cota dele, não na do dono do tenant;
2. a cota é configurável pela plataforma e vale mesmo com o limitador global desligado; `null` volta ao padrão;
3. o 429 é o mesmo problema do limitador (`type`, `title`, `Retry-After`, `X-RateLimit-*`);
4. o prefixo da chave (público) não serve mais para esgotar a cota de ninguém: chaves falsas com o prefixo de A
   esgotam só a cota do IP delas, e A continua atendido;
5. toda chave Redis que guarda contador ligado a consumidor/tenant leva o identificador no nome; a única chave
   sem identificador de consumidor/tenant é a do IP sem credencial (declarada abaixo), ao lado dos caches de dado
   público (CEP, CNPJ) e do batimento do worker.
"""

from __future__ import annotations

import hashlib
import re
import uuid

import pytest
from app.consumidores import contexto as contexto_consumidor
from app.consumidores import cota as cota_consumidor
from app.core.config import Settings, get_settings
from app.core.cota_emissao import CotaDeEmissaoExcedida, EmissaoCota
from app.core.ratelimit import ArmazenamentoRedis
from app.core.redis import obter_redis
from app.db.models.auditoria import AuditoriaEvento
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from redis.asyncio.client import Pipeline
from sqlalchemy import select

from tests.consumidor_comum import (
    CHAVE_ADMIN,
    ajustar_consumidor,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.servico_comum import fixture_contagem, novo_servico  # noqa: F401

PREFIXO_REDIS = "notasbr:rl:"
#: Chaves sem identificador de consumidor/tenant, e por quê. Qualquer outra chave precisa de um id no nome.
CHAVES_GLOBAIS_DECLARADAS = (
    # Cota de quem não provou quem é: por IP (hash), antes de existir consumidor.
    re.compile(r"^notasbr:rl:rl:tenant:ip:[0-9a-f]{16}$"),
    # Dado público: CEP e CNPJ são o mesmo para todo mundo (`app/cep/service.py`, `app/cnpj/service.py`).
    re.compile(r"^cep:[0-9]{8}$"),
    re.compile(r"^cnpj:[0-9A-Z]{14}$"),
    # Batimento do worker: estado do processo, sem dado de ninguém.
    re.compile(r"^notasbr:worker:heartbeat$"),
)
CHAVE_IP_LOCAL = f"{PREFIXO_REDIS}rl:tenant:ip:{hashlib.sha256(b'127.0.0.1').hexdigest()[:16]}"


def _chave_da_cota(consumidor_id: str) -> str:
    return f"{PREFIXO_REDIS}{cota_consumidor.PREFIXO}{consumidor_id}"


async def _contagem(chave: str) -> int:
    valor = await obter_redis().get(chave)
    return int(valor) if valor else 0


@pytest.fixture
async def ip_limpo():
    """A cota do IP local é uma só no Redis compartilhado: começa e termina zerada."""
    await obter_redis().delete(CHAVE_IP_LOCAL)
    yield
    await obter_redis().delete(CHAVE_IP_LOCAL)


@pytest.fixture
async def dois_consumidores(cliente, app_teste):
    ligar_admin(app_teste)
    a = await criar_consumidor(cliente, f"cota-a-{uuid.uuid4().hex[:6]}")
    b = await criar_consumidor(cliente, f"cota-b-{uuid.uuid4().hex[:6]}")
    tenant_a = await criar_tenant(cliente, a)
    tenant_b = await criar_tenant(cliente, b)
    yield {"a": a, "b": b, "tenant_a": tenant_a, "tenant_b": tenant_b}
    app_teste.dependency_overrides.clear()


class TestCotaPorConsumidor:
    async def test_a_esgota_a_propria_cota_e_b_continua_atendido(
        self, cliente, dois_consumidores
    ) -> None:
        """Mutação que derruba: chave da cota sem o id do consumidor (`verificar("todos")`)."""
        a, b = dois_consumidores["a"], dois_consumidores["b"]
        for consumidor in (a, b):
            ajustado = await ajustar_consumidor(
                cliente, consumidor, limite_requisicoes_por_minuto=2
            )
            assert ajustado["limite_requisicoes_por_minuto"] == 2
        cab_a = dois_consumidores["tenant_a"]["cab"]

        primeira = await cliente.get("/v1/me", headers=cab_a)
        segunda = await cliente.get("/v1/me", headers=cab_a)
        terceira = await cliente.get("/v1/me", headers=cab_a)

        assert (primeira.status_code, segunda.status_code) == (200, 200)
        assert primeira.headers["X-RateLimit-Limit"] == "2"
        assert (
            primeira.headers["X-RateLimit-Remaining"],
            segunda.headers["X-RateLimit-Remaining"],
        ) == (
            "1",
            "0",
        )
        assert terceira.status_code == 429, terceira.text
        assert terceira.headers["content-type"].startswith("application/problem+json")
        corpo = terceira.json()
        assert corpo["type"] == "https://opennotas.dev/errors/rate-limit"
        assert corpo["title"] == "Cota de requisições excedida"
        assert corpo["retryable"] is True
        assert "por consumidor" in corpo["detail"]
        assert int(terceira.headers["Retry-After"]) >= 1
        assert terceira.headers["X-RateLimit-Remaining"] == "0"

        resposta_b = await cliente.get("/v1/me", headers=dois_consumidores["tenant_b"]["cab"])
        assert resposta_b.status_code == 200, "a cota de A não pode alcançar B"
        assert resposta_b.headers["X-RateLimit-Remaining"] == "1"

        assert await _contagem(_chave_da_cota(a["id"])) == 3
        assert await _contagem(_chave_da_cota(b["id"])) == 1

    async def test_cota_soma_os_tenants_e_a_credencial_do_consumidor(
        self, cliente, dois_consumidores
    ) -> None:
        a = dois_consumidores["a"]
        await ajustar_consumidor(cliente, a, limite_requisicoes_por_minuto=3)
        outro_tenant = await criar_tenant(cliente, a)  # credencial de consumidor: 1ª da cota

        assert (
            await cliente.get("/v1/me", headers=dois_consumidores["tenant_a"]["cab"])
        ).status_code == 200
        assert (await cliente.get("/v1/me", headers=outro_tenant["cab"])).status_code == 200
        recusada = await cliente.get("/v1/consumidor", headers=a["cab"])

        assert recusada.status_code == 429, (
            "dois tenants e a credencial do consumidor somam na mesma cota"
        )

    async def test_vinculado_conta_na_propria_cota_e_nao_na_do_dono(
        self, cliente, dois_consumidores
    ) -> None:
        a, b = dois_consumidores["a"], dois_consumidores["b"]
        tenant_a = dois_consumidores["tenant_a"]
        vinculo = await vincular(cliente, tenant_a, b, ["leitura"])
        await ajustar_consumidor(cliente, a, limite_requisicoes_por_minuto=2)
        await ajustar_consumidor(cliente, b, limite_requisicoes_por_minuto=1)

        assert (await cliente.get("/v1/emissoes", headers=vinculo["cab"])).status_code == 200
        assert (await cliente.get("/v1/emissoes", headers=vinculo["cab"])).status_code == 429

        for _ in range(2):
            resposta = await cliente.get("/v1/emissoes", headers=tenant_a["cab"])
            assert resposta.status_code == 200, "o vinculado esgotou a própria cota, não a do dono"

    async def test_sem_cota_configurada_nada_e_contado(self, cliente, dois_consumidores) -> None:
        resposta = await cliente.get("/v1/me", headers=dois_consumidores["tenant_a"]["cab"])

        assert resposta.status_code == 200
        assert "X-RateLimit-Limit" not in resposta.headers
        assert await _contagem(_chave_da_cota(dois_consumidores["a"]["id"])) == 0

    async def test_cota_nula_volta_ao_padrao_e_ajuste_sem_campo_nao_muda(
        self, cliente, sessao_db, dois_consumidores
    ) -> None:
        a = dois_consumidores["a"]
        await ajustar_consumidor(cliente, a, limite_requisicoes_por_minuto=5)

        mantida = await ajustar_consumidor(cliente, a, status="ativo")
        zerada = await ajustar_consumidor(cliente, a, limite_requisicoes_por_minuto=None)
        suspensa = await ajustar_consumidor(cliente, a, status="suspenso")

        assert mantida["limite_requisicoes_por_minuto"] == 5
        assert zerada["limite_requisicoes_por_minuto"] is None
        assert suspensa["status"] == "suspenso"
        await ajustar_consumidor(cliente, a, status="ativo")
        lido = await cliente.get("/v1/consumidor", headers=a["cab"])
        assert lido.json()["limite_requisicoes_por_minuto"] is None

        trilha = (
            await sessao_db.scalars(
                select(AuditoriaEvento)
                .where(
                    AuditoriaEvento.acao == "consumidor.ajustar",
                    AuditoriaEvento.consumidor_id == uuid.UUID(a["id"]),
                )
                .order_by(AuditoriaEvento.criado_em)
            )
        ).all()
        assert [t.detalhe for t in trilha] == [
            {
                "status_anterior": "ativo",
                "status_novo": "ativo",
                "limite_anterior": "padrao",
                "limite_novo": "5",
            },
            {
                "status_anterior": "ativo",
                "status_novo": "ativo",
                "limite_anterior": "5",
                "limite_novo": "5",
            },
            {
                "status_anterior": "ativo",
                "status_novo": "ativo",
                "limite_anterior": "5",
                "limite_novo": "padrao",
            },
            {
                "status_anterior": "ativo",
                "status_novo": "suspenso",
                "limite_anterior": "padrao",
                "limite_novo": "padrao",
            },
            {
                "status_anterior": "suspenso",
                "status_novo": "ativo",
                "limite_anterior": "padrao",
                "limite_novo": "padrao",
            },
        ], "a trilha do ajuste de plataforma guarda o antes e o depois da situação e da cota"

    async def test_ajuste_de_consumidor_inexistente_e_404_e_exige_admin(
        self, cliente, dois_consumidores
    ) -> None:
        inexistente = await cliente.patch(
            f"/v1/admin/consumidores/{uuid.uuid4()}",
            json={"status": "suspenso"},
            headers={"X-Admin-Key": CHAVE_ADMIN},
        )
        sem_admin = await cliente.patch(
            f"/v1/admin/consumidores/{dois_consumidores['a']['id']}",
            json={"status": "suspenso"},
            headers=dois_consumidores["a"]["cab"],
        )

        assert inexistente.status_code == 404
        assert sem_admin.status_code in (401, 403, 404)

    async def test_resposta_de_erro_tambem_traz_os_cabecalhos(
        self, cliente, dois_consumidores
    ) -> None:
        await ajustar_consumidor(cliente, dois_consumidores["a"], limite_requisicoes_por_minuto=10)

        resposta = await cliente.get(
            f"/v1/emissoes/{uuid.uuid4()}", headers=dois_consumidores["tenant_a"]["cab"]
        )

        assert resposta.status_code == 404
        assert resposta.headers["X-RateLimit-Limit"] == "10"

    async def test_limitador_fora_recusa_com_503(
        self, cliente, dois_consumidores, monkeypatch
    ) -> None:
        class Quebrado:
            async def incrementar(self, chave: str, ttl_s: int) -> int:
                raise ConnectionError("redis fora")

            async def consultar(self, chave: str) -> int:
                raise ConnectionError("redis fora")

        await ajustar_consumidor(cliente, dois_consumidores["a"], limite_requisicoes_por_minuto=10)
        monkeypatch.setattr(cota_consumidor, "ARMAZENAMENTO", Quebrado())

        resposta = await cliente.get("/v1/me", headers=dois_consumidores["tenant_a"]["cab"])

        assert resposta.status_code == 503, resposta.text
        assert resposta.json()["title"] == "Limitador de cota indisponível"
        assert resposta.headers["Retry-After"]


@pytest.fixture
async def app_limitado(banco_limpo, monkeypatch, ip_limpo):
    """App real com o limitador global ligado (3/min), cota padrão do consumidor e do IP."""
    from app.main import criar_app

    conf = Settings(
        environment="test",
        nfse_adapter="mock",
        rate_limit_habilitado=True,
        rate_limit_por_minuto=3,
        admin_habilitado=True,
        admin_api_key=CHAVE_ADMIN,
    )
    monkeypatch.setattr("app.main.get_settings", lambda: conf)
    app = criar_app()
    app.dependency_overrides[get_settings] = lambda: conf
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http


class TestPrefixoNaoEsgotaCota:
    async def test_chaves_falsas_com_o_prefixo_de_a_nao_tocam_a_cota_de_a(
        self, app_limitado
    ) -> None:
        """Mutação que derruba: middleware voltando a contar pelo prefixo da chave antes da autenticação."""
        a = await criar_consumidor(app_limitado, f"pref-a-{uuid.uuid4().hex[:6]}")
        tenant = await criar_tenant(app_limitado, a)
        chave = tenant["cab"]["X-API-Key"]
        await obter_redis().delete(CHAVE_IP_LOCAL)

        falsas = [
            await app_limitado.get(
                "/v1/me", headers={"X-API-Key": f"{chave[:8]}{uuid.uuid4().hex}"}
            )
            for _ in range(5)
        ]

        assert [r.status_code for r in falsas[:3]] == [401, 401, 401]
        assert {r.status_code for r in falsas[3:]} == {429}, (
            "o IP das chaves falsas esgotou a cota dele"
        )
        assert "IP sem credencial válida" in falsas[-1].json()["detail"]
        for _ in range(2):  # a 1ª da cota do consumidor foi a criação do tenant
            verdadeira = await app_limitado.get("/v1/me", headers=tenant["cab"])
            assert verdadeira.status_code == 200, (
                "chave válida não é barrada pelo IP nem pelo prefixo"
            )
        assert verdadeira.headers["X-RateLimit-Limit"] == "3"

    async def test_credencial_de_consumidor_falsa_tambem_cai_na_cota_do_ip(
        self, app_limitado
    ) -> None:
        for _ in range(3):
            recusada = await app_limitado.get(
                "/v1/consumidor", headers={"X-API-Key": "nbc_falsa_00000000"}
            )
            assert recusada.status_code == 401
        barrada = await app_limitado.get(
            "/v1/consumidor", headers={"X-API-Key": "nbc_falsa_00000000"}
        )

        assert barrada.status_code == 429

    async def test_chave_de_servico_valida_nao_gasta_a_cota_do_ip_e_a_falsa_gasta(
        self, app_limitado, contagem
    ) -> None:
        servico = await novo_servico()
        boas = [
            await app_limitado.get("/v1/admin/consumidores", headers=servico.cab) for _ in range(5)
        ]
        assert [r.status_code for r in boas] == [404] * 5
        assert (await app_limitado.get("/version")).status_code == 200
        falsa = {"X-Admin-Key": f"nbs_{uuid.uuid4().hex}"}
        ruins = [await app_limitado.get("/v1/admin/consumidores", headers=falsa) for _ in range(2)]
        assert [r.status_code for r in ruins] == [401, 401]
        assert (await app_limitado.get("/version")).status_code == 429

    async def test_sem_chave_continua_contado_pelo_ip(self, app_limitado) -> None:
        respostas = [await app_limitado.get("/version") for _ in range(4)]

        assert [r.status_code for r in respostas] == [200, 200, 200, 429]
        assert "IP sem credencial" in respostas[-1].json()["detail"]
        assert respostas[0].headers["X-RateLimit-Limit"] == "3"

    async def test_rota_publica_com_chave_e_contada_no_ip(self, app_limitado) -> None:
        resposta = await app_limitado.get("/version", headers={"X-API-Key": "qualquer-coisa-123"})

        assert resposta.status_code == 200
        assert resposta.headers["X-RateLimit-Remaining"] == "2"
        assert await _contagem(CHAVE_IP_LOCAL) == 1

    async def test_consumidor_usa_a_cota_padrao_da_configuracao(self, app_limitado) -> None:
        a = await criar_consumidor(app_limitado, f"padrao-{uuid.uuid4().hex[:6]}")
        respostas = [await app_limitado.get("/v1/consumidor", headers=a["cab"]) for _ in range(4)]

        assert [r.status_code for r in respostas] == [200, 200, 200, 429]
        assert await _contagem(_chave_da_cota(a["id"])) == 4


@pytest.fixture
async def app_limitado_com_idp(banco_limpo, monkeypatch, ip_limpo):
    """O mesmo app limitado (3/min), com o provedor de identidade de teste ligado (token de pessoa)."""
    from app.main import criar_app

    from tests.test_identidade_api import AUDIENCE, ISSUER, PUBLICA

    conf = Settings(
        environment="test",
        nfse_adapter="mock",
        rate_limit_habilitado=True,
        rate_limit_por_minuto=3,
        admin_habilitado=True,
        admin_api_key=CHAVE_ADMIN,
        oidc_issuer=ISSUER,
        oidc_audience=AUDIENCE,
        oidc_chave_publica=PUBLICA,
    )
    monkeypatch.setattr("app.main.get_settings", lambda: conf)
    app = criar_app()
    app.dependency_overrides[get_settings] = lambda: conf
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http


class TestTokenDePessoa:
    async def test_token_valido_conta_so_na_cota_do_consumidor(
        self, app_limitado_com_idp, sessao_db
    ) -> None:
        """Sem contagem dupla: a requisição autenticada por token entra na cota do consumidor e não na do IP.
        Mutação que derruba: o middleware tratar quem manda só `Authorization` como requisição sem credencial."""
        from app.db.models.tenant import Tenant

        from tests.test_identidade_api import _vincular, token

        http = app_limitado_com_idp
        a = await criar_consumidor(http, f"tok-a-{uuid.uuid4().hex[:6]}")
        tenant = await criar_tenant(http, a)  # 1ª da cota do consumidor
        registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
        assert registro is not None
        await _vincular(sessao_db, registro, sujeito="usuario-token", papel="FISCAL_OPERATOR")
        cabecalho = {"Authorization": f"Bearer {token(tenant['id'])}"}
        await obter_redis().delete(CHAVE_IP_LOCAL)

        respostas = [await http.get("/v1/eu", headers=cabecalho) for _ in range(3)]

        assert [r.status_code for r in respostas] == [200, 200, 429], [r.text for r in respostas]
        assert "por consumidor" in respostas[-1].json()["detail"]
        assert await _contagem(CHAVE_IP_LOCAL) == 0, "token válido não conta na cota do IP"
        assert await _contagem(_chave_da_cota(a["id"])) == 4

    async def test_token_falso_cai_na_cota_do_ip_e_e_barrado_na_recusa(
        self, app_limitado_com_idp
    ) -> None:
        cabecalho = {"Authorization": "Bearer nao-e-um-token"}

        respostas = [await app_limitado_com_idp.get("/v1/eu", headers=cabecalho) for _ in range(4)]

        assert [r.status_code for r in respostas] == [401, 401, 401, 429]
        assert "IP sem credencial válida" in respostas[-1].json()["detail"]

    @pytest.mark.parametrize(
        "tenant_do_token", ["nao-e-uuid", "00000000-0000-4000-8000-00000000dead"]
    )
    async def test_token_de_tenant_invalido_tambem_e_barrado_pelo_ip(
        self, app_limitado_com_idp, tenant_do_token
    ) -> None:
        from tests.test_identidade_api import token

        cabecalho = {"Authorization": f"Bearer {token(tenant_do_token)}"}

        respostas = [await app_limitado_com_idp.get("/v1/eu", headers=cabecalho) for _ in range(4)]

        assert [r.status_code for r in respostas] == [401, 401, 401, 429]


class TestCotaDeEmissaoPorConsumidor:
    async def test_vinculado_nao_esgota_a_cota_de_emissao_do_dono_no_mesmo_tenant(self) -> None:
        """Mutação que derruba: chave da cota de emissão só com o tenant (sem o consumidor do contexto)."""
        tenant, dono, vinculado = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        cota = EmissaoCota.padrao(limite=1, armazenamento=ArmazenamentoRedis())

        with contexto_consumidor.usando(vinculado, tenant):
            await cota.verificar(str(tenant))
            with pytest.raises(CotaDeEmissaoExcedida):
                await cota.verificar(str(tenant))
        with contexto_consumidor.usando(dono, tenant):
            await cota.verificar(str(tenant))

        chaves = {
            chave
            async for chave in obter_redis().scan_iter(match=f"{PREFIXO_REDIS}rl:emissao:{tenant}*")
        }
        assert chaves == {
            f"{PREFIXO_REDIS}rl:emissao:{tenant}:consumidor:{vinculado}",
            f"{PREFIXO_REDIS}rl:emissao:{tenant}:consumidor:{dono}",
        }

    async def test_fora_de_requisicao_continua_por_tenant(self) -> None:
        tenant = uuid.uuid4()
        cota = EmissaoCota.padrao(limite=1, armazenamento=ArmazenamentoRedis())

        await cota.verificar(str(tenant))

        assert await _contagem(f"{PREFIXO_REDIS}rl:emissao:{tenant}") == 1


#: Comandos que só leem: a chave deles pode ser de outro.
SO_LEEM = frozenset({"GET", "MGET", "EXISTS", "TTL", "PTTL", "SCAN", "PING"})


@pytest.fixture
async def chaves_gravadas(monkeypatch):
    """As chaves que este teste gravou e que existem agora; ao fim, só elas são apagadas.

    Cada argumento de texto dos comandos de gravação é candidato, e vale o que existir como chave no Redis: o inventário não
    lê nem apaga o que é de outro processo no mesmo servidor.
    """
    candidatas: set[str] = set()

    def anotar(classe: type) -> None:
        original = classe.execute_command

        def executar(self, *args, **opcoes):
            if str(args[0]).upper() not in SO_LEEM:
                candidatas.update(a for a in args[1:] if isinstance(a, str))
            return original(self, *args, **opcoes)

        monkeypatch.setattr(classe, "execute_command", executar)

    anotar(Redis)
    anotar(Pipeline)

    async def existentes() -> list[str]:
        return [chave for chave in sorted(candidatas) if await obter_redis().exists(chave)]

    yield existentes
    for chave in await existentes():
        await obter_redis().delete(chave)


class TestInventarioDoCache:
    async def test_toda_chave_ligada_a_consumidor_ou_tenant_leva_o_identificador(
        self, chaves_gravadas, app_limitado
    ) -> None:
        a = await criar_consumidor(app_limitado, f"inv-a-{uuid.uuid4().hex[:6]}")
        b = await criar_consumidor(app_limitado, f"inv-b-{uuid.uuid4().hex[:6]}")
        tenant_a = await criar_tenant(app_limitado, a)
        tenant_b = await criar_tenant(app_limitado, b)
        cota = EmissaoCota.padrao(armazenamento=ArmazenamentoRedis())
        with contexto_consumidor.usando(uuid.UUID(a["id"]), uuid.UUID(tenant_a["id"])):
            await cota.verificar(tenant_a["id"])
        with contexto_consumidor.usando(uuid.UUID(b["id"]), uuid.UUID(tenant_b["id"])):
            await cota.verificar(tenant_b["id"])
        await app_limitado.get("/v1/me", headers=tenant_a["cab"])
        await app_limitado.get("/v1/me", headers=tenant_b["cab"])
        await app_limitado.get("/v1/me", headers={"X-API-Key": "nb_falsa_0000000000"})
        await app_limitado.get("/version")

        chaves = await chaves_gravadas()
        identificadores = {a["id"], b["id"], tenant_a["id"], tenant_b["id"]}
        sem_dono = [
            chave
            for chave in chaves
            if not any(ident in chave for ident in identificadores)
            and not any(padrao.match(chave) for padrao in CHAVES_GLOBAIS_DECLARADAS)
        ]
        assert sem_dono == [], f"chave sem identificador de consumidor/tenant: {sem_dono}"
        do_a = {c for c in chaves if a["id"] in c or tenant_a["id"] in c}
        do_b = {c for c in chaves if b["id"] in c or tenant_b["id"] in c}
        assert do_a and do_b and not do_a & do_b, "nenhuma chave é dividida entre A e B"
        assert all(b["id"] not in c and tenant_b["id"] not in c for c in do_a)
        assert _chave_da_cota(a["id"]) in chaves and _chave_da_cota(b["id"]) in chaves
