"""Chave de serviço (`nbs_`): o que ela abre, o alcance, os limites de cada rota e a recusa de todo o resto."""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import pytest
from app.api.admin_operador import (
    exigir_bootstrap_ou_operador,
    exigir_operador_da_plataforma,
    exigir_operador_ou_servico,
    exigir_super_admin,
)
from app.api.porta_do_servico import ROTAS_ABERTAS
from app.consumidores import cota
from app.core.config import Settings
from app.core.metrics import registro as metricas
from app.core.security import hash_api_key
from app.db.base import Base
from app.db.models.consumidor import Consumidor
from app.db.models.servico import ChaveDeServico
from app.db.models.tenant import Tenant
from app.servicos import service as servicos
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from tests import seguranca_sonda as sonda
from tests.consumidor_comum import (
    CAB_ADMIN,
    CHAVE_ADMIN,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.servico_comum import (
    OPERACIONAIS,
    PRODUCAO,
    Servico,
    configurar,
    consumidor_do,
    emitir,
    eventos,
    fixture_contagem,  # noqa: F401
    fixture_servico,  # noqa: F401
    novo_servico,
    o_que_o_motor_guardou,
    outra_chave,
)
from tests.test_transporte_inventario import _dependencias, _rotas_do_app

#: Tudo o que a chave de serviço abre. Rota nova entra aqui e em `ROTAS_ABERTAS` só por decisão, com o limite dela testado neste arquivo.
ABERTAS = {
    ("POST", "/admin/consumidores"),
    ("PATCH", "/admin/consumidores/{consumidor_id}"),
    ("POST", "/admin/consumidores/{consumidor_id}/credenciais"),
    ("POST", "/admin/consumidores/{consumidor_id}/credenciais/substituir"),
    ("POST", "/admin/tenants/{tenant_id}/chave"),
    ("POST", "/admin/tenants/{tenant_id}/revogar-chave"),
}
PORTOES = {
    exigir_operador_da_plataforma,
    exigir_operador_ou_servico,
    exigir_super_admin,
    exigir_bootstrap_ou_operador,
}


def _caminho(molde: str) -> str:
    return "/v1" + re.sub(r"\{[^}]+\}", str(uuid.uuid4()), molde)


def _administrativas() -> dict[tuple[str, str], set[Any]]:
    return {
        (metodo, rota.path): PORTOES & set(_dependencias(rota.dependant))
        for rota in _rotas_do_app()
        if rota.path.startswith("/admin")
        for metodo in rota.methods
    }


def _sem_o_pedido(resposta) -> tuple[int, dict[str, Any], str | None]:
    """A resposta sem o que identifica o pedido: o caminho e a correlação."""
    corpo = {
        k: v for k, v in resposta.json().items() if k not in {"instance", "trace_id", "request_id"}
    }
    return resposta.status_code, corpo, resposta.headers.get("WWW-Authenticate")


def _inteira(resposta) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Situação, corpo e todos os cabeçalhos, menos os que identificam o pedido."""
    situacao, corpo, _ = _sem_o_pedido(resposta)
    do_pedido = {"x-request-id", "traceparent"}
    return situacao, corpo, {k: v for k, v in resposta.headers.items() if k not in do_pedido}


async def _trocar_principal(cliente, cab: dict, tenant_id: str, **corpo: Any):
    return await cliente.post(
        f"/v1/admin/tenants/{tenant_id}/chave",
        json={"escopos": OPERACIONAIS, "dias_validade": None, **corpo},
        headers=cab,
    )


async def _me(cliente, chave: str) -> int:
    return (await cliente.get("/v1/me", headers={"X-API-Key": chave})).status_code


@pytest.fixture
async def conta(cliente, servico: Servico) -> dict[str, Any]:
    """Consumidor do serviço com uma empresa."""
    dono = await consumidor_do(cliente, servico)
    return {"dono": dono, "tenant": await criar_tenant(cliente, dono)}


# ------------------------------------------------------------------------------------------------ inventário
class TestInventario:
    def test_toda_rota_administrativa_tem_portao_e_so_as_da_lista_abrem_para_o_servico(
        self,
    ) -> None:
        """Rota aberta ao serviço sem estar na lista reprova aqui; sem estar nela, para ele não existe."""
        portoes = _administrativas()
        assert len(portoes) > 20
        # As sem eles exigem pessoa identificada (`app/api/v1/identidade.py`).
        assert {r for r, achados in portoes.items() if not achados} == {
            ("GET", "/admin/permissoes"),
            ("GET", "/admin/tenants-alvo"),
        }
        assert {(metodo, f"/v1{molde}") for metodo, molde in ABERTAS} == ROTAS_ABERTAS
        assert {r for r, a in portoes.items() if exigir_operador_ou_servico in a} == ABERTAS

    def test_o_servico_nao_entra_por_rota_fora_de_admin(self) -> None:
        fora = [
            rota.path
            for rota in _rotas_do_app()
            if not rota.path.startswith("/admin")
            and exigir_operador_ou_servico in _dependencias(rota.dependant)
        ]
        assert fora == []

    @pytest.mark.parametrize("ambiente", ["teste", "producao"])
    async def test_fora_da_lista_e_como_caminho_que_nao_existe(
        self,
        ambiente,
        cliente,
        app_teste,
        servico,
    ) -> None:
        # O limite por chave é menor que o inventário.
        extra = PRODUCAO if ambiente == "producao" else {}
        configurar(app_teste, **extra, admin_servico_por_minuto=10_000)
        # Fora de `/v1/admin`, para comparar com o que o roteador responde sozinho.
        inexistente = _inteira(await cliente.get("/v1/nao-existe-mesmo", headers=servico.cab))
        assert inexistente[0] == 404
        fechadas = sorted(set(_administrativas()) - ABERTAS)
        pedidos = [(metodo, _caminho(molde), b"{}") for metodo, molde in fechadas]
        pedidos += [
            ("GET", "/v1/admin/nao-existe-mesmo", b""),
            ("POST", "/v1/admin/servicos", b"{malformado"),
            ("DELETE", "/v1/admin/servicos", b""),
            ("OPTIONS", "/v1/admin/servicos", b""),
            ("GET", "/v1/admin/servicos/", b""),
            ("GET", "/v1/admin", b""),
            ("POST", "/v1/admin/consumidores/", b"{}"),
            ("DELETE", "/v1/admin/consumidores", b""),
            ("POST", _caminho("/admin/consumidores/{consumidor_id}"), b"{malformado"),
        ]
        vistas = {}
        for metodo, caminho, corpo in pedidos:
            resposta = await cliente.request(
                metodo,
                caminho,
                content=corpo,
                headers={**servico.cab, "Content-Type": "application/json"},
            )
            vistas[f"{metodo} {caminho} {corpo!r}"] = _inteira(resposta)
        assert {r: v for r, v in vistas.items() if v != inexistente} == {}
        recusas = await eventos("servico.recusa")
        assert len(recusas) == len(vistas)
        assert {(e.ator, e.detalhe["motivo"]) for e in recusas} == {(servico.prefixo, "rota")}

    async def test_caractere_de_controle_no_caminho_e_como_caminho_que_nao_existe(
        self, cliente, app_teste, servico
    ) -> None:
        configurar(app_teste, admin_servico_por_minuto=10_000)
        inexistente = _inteira(await cliente.get("/v1/nao-existe-mesmo", headers=servico.cab))
        controles = [quote(chr(n)) for n in (*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029)]
        assert len(controles) == 67
        id_ = str(uuid.uuid4())
        empresa = "/v1/admin/tenants"
        pedidos = [
            (metodo, _caminho(molde).replace("-", "%0A", 1))
            for metodo, molde in sorted(_administrativas())
            if "{" in molde
        ]
        for controle in controles:
            pedidos += [
                ("GET", f"{empresa}/{id_}{controle}/chaves"),
                ("GET", f"{empresa}/{id_}{quote(controle)}/chaves"),
                ("POST", f"{empresa}/{controle}{id_}/chave"),
                ("POST", f"/v1/admin/consumidores{controle}"),
            ]
        vistas = {}
        for metodo, caminho in pedidos:
            vistas[f"{metodo} {caminho}"] = _inteira(
                await cliente.request(metodo, caminho, json={}, headers=servico.cab)
            )
        assert {r: v for r, v in vistas.items() if v != inexistente} == {}
        assert len(vistas) == len(pedidos)
        assert len(await eventos("servico.recusa")) == len(pedidos)

    async def test_caminho_com_quebra_de_linha_conta_no_limite_da_chave(
        self, cliente, app_teste, servico
    ) -> None:
        configurar(app_teste, admin_servico_por_minuto=2)
        codigos = [
            (await cliente.get("/v1/admin/tenants/a%0Ab/chaves", headers=servico.cab)).status_code
            for _ in range(3)
        ]
        assert codigos == [404, 404, 429]

    async def test_a_recusa_de_credencial_e_a_mesma_na_fechada_e_na_inexistente(
        self, cliente, servico
    ) -> None:
        ruim = {"X-Admin-Key": "nbs_" + "z" * 40}
        fechada = await cliente.post("/v1/admin/servicos", content=b"{malformado", headers=ruim)
        inventada = await cliente.get("/v1/admin/nao-existe-mesmo", headers=ruim)
        assert _inteira(fechada) == _inteira(inventada)
        assert fechada.status_code == 401

    async def test_para_os_outros_as_rotas_seguem_como_eram(self, cliente, servico) -> None:
        assert (await cliente.get("/v1/admin/consumidores", headers=CAB_ADMIN)).status_code == 200
        metodo = await cliente.delete("/v1/admin/consumidores", headers=CAB_ADMIN)
        assert metodo.status_code == 405
        assert await eventos("servico.recusa") == []

    async def test_nao_abre_rota_de_consumidor_nem_de_empresa(self, cliente, servico) -> None:
        for cab in (servico.cab, {"X-API-Key": servico.chave}):
            assert (await cliente.get("/v1/consumidor", headers=cab)).status_code == 401
            assert (await cliente.get("/v1/me", headers=cab)).status_code == 401
            assert (await cliente.post("/mcp", json={}, headers=cab)).status_code == 401
        # O contrato publicado é de todos, e a chave não muda a resposta.
        for caminho in ("/openapi.json", "/docs", "/redoc", "/llms.txt", "/api.md"):
            com, sem = [await cliente.get(caminho, headers=cab) for cab in (servico.cab, {})]
            assert com.status_code == 200 and com.content == sem.content
        assert await eventos("servico.recusa") == []


# --------------------------------------------------------------------------------------------- a credencial
class TestCredencial:
    async def test_desconhecida_revogada_vencida_e_de_outra_origem_tem_a_mesma_recusa(
        self,
        cliente,
        app_teste,
        sessao_db,
        servico,
    ) -> None:
        revogada, vencida = await outra_chave(servico), await novo_servico("outro")
        await servicos.revogar_chave(sessao_db, servico.id, revogada.chave_id, ator="teste")
        await sessao_db.execute(
            update(ChaveDeServico)
            .where(ChaveDeServico.id == vencida.chave_id)
            .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        inventada = {"X-Admin-Key": "nbs_" + "x" * 40}
        respostas = [
            await cliente.post("/v1/admin/consumidores", json={}, headers=cab)
            for cab in (inventada, revogada.cab, vencida.cab)
        ]
        configurar(app_teste, admin_servico_origens="10.0.0.0/8")
        respostas.append(await cliente.post("/v1/admin/consumidores", json={}, headers=servico.cab))
        vistas = [_sem_o_pedido(r) for r in respostas]
        assert vistas == [vistas[0]] * 4
        assert vistas[0][0] == 401 and vistas[0][1]["detail"] == "credencial inválida"
        recusas = await eventos("servico.recusa")
        assert [(e.ator, e.detalhe["motivo"], e.recurso_id) for e in recusas] == [
            ("servico", "desconhecida", None),
            (revogada.prefixo, "revogada", str(revogada.chave_id)),
            (vencida.prefixo, "vencida", str(vencida.chave_id)),
            (servico.prefixo, "origem", str(servico.chave_id)),
        ]

    async def test_a_origem_liberada_passa(self, cliente, app_teste, servico) -> None:
        configurar(app_teste, admin_servico_origens="10.0.0.0/8, 127.0.0.1")
        await consumidor_do(cliente, servico)

    @pytest.mark.parametrize(
        ("origens", "endereco", "aceito"),
        [
            ("", None, True),
            (" , ", "203.0.113.9", True),
            ("10.1.0.0/16,203.0.113.9", "10.1.2.3", True),
            ("10.1.0.0/16,203.0.113.9", "::ffff:203.0.113.9", True),
            ("10.1.0.0/16,", "10.2.0.1", False),
            ("10.1.0.0/16", None, False),
            ("10.1.0.0/16", "nao-e-endereco", False),
            ("2001:db8::/32", "2001:db8::1", True),
            ("2001:db8::/32", "10.1.2.3", False),
        ],
    )
    def test_enderecos_aceitos(self, origens, endereco, aceito) -> None:
        conf = Settings(_env_file=None, environment="test", admin_servico_origens=origens)
        assert conf.servico_aceito_de(endereco) is aceito

    def test_origem_ilegivel_impede_a_subida(self) -> None:
        with pytest.raises(ValueError, match="admin_servico_origens"):
            Settings(_env_file=None, environment="test", admin_servico_origens="10.0.0.0/8,painel")

    async def test_com_token_de_pessoa_a_chave_de_servico_nao_e_lida(
        self,
        cliente,
        servico,
    ) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores",
            json={"slug": "pela-pessoa", "nome": "Conta"},
            headers={**servico.cab, "Authorization": "Bearer nao-e-token"},
        )
        assert resposta.status_code == 403, resposta.text
        assert await eventos("servico.recusa") == []

    async def test_administracao_desligada_esconde_tudo(self, cliente, app_teste, servico) -> None:
        configurar(app_teste, admin_habilitado=False)
        for metodo, molde in sorted(_administrativas()):
            resposta = await cliente.request(metodo, _caminho(molde), json={}, headers=servico.cab)
            assert resposta.status_code == 404
        assert await eventos("servico.recusa") == []

    async def test_duas_chaves_do_servico_tem_o_mesmo_alcance(
        self,
        cliente,
        conta,
        servico,
    ) -> None:
        nova = await outra_chave(servico, dias=30)
        assert await emitir(cliente, nova, conta["dono"], ["leitura"])
        async with _sessao() as sessao:
            await servicos.revogar_chave(sessao, servico.id, servico.chave_id, ator="teste")
            await sessao.commit()
        assert await emitir(cliente, nova, conta["dono"], ["leitura"])
        antiga = await cliente.post(
            f"/v1/admin/consumidores/{conta['dono']['id']}/credenciais",
            json={"nome": "x", "escopos": ["leitura"]},
            headers=servico.cab,
        )
        assert antiga.status_code == 401

    async def test_nenhum_segredo_na_trilha_nem_no_log(
        self,
        cliente,
        conta,
        servico,
        caplog,
    ) -> None:
        digitada = "nbs_" + uuid.uuid4().hex * 2
        with caplog.at_level(logging.DEBUG):
            await cliente.post("/v1/admin/consumidores", json={}, headers={"X-Admin-Key": digitada})
            nova = await _trocar_principal(cliente, servico.cab, conta["tenant"]["id"])
            outra = await emitir(cliente, servico, conta["dono"], ["leitura"])
            await cliente.get("/v1/admin/consumidores", headers=servico.cab)
        guardado = await o_que_o_motor_guardou() + caplog.text
        assert servico.prefixo in guardado
        for segredo in (digitada, servico.chave, nova.json()["api_key"], outra["chave"]):
            assert segredo not in guardado
            assert hash_api_key(segredo) not in guardado
        assert digitada[:12] not in guardado


# -------------------------------------------------------------------------------------------------- limites
def _de(app_teste, endereco: str) -> AsyncClient:
    """Cliente que conecta de `endereco`."""
    transporte = ASGITransport(app=app_teste, client=(endereco, 1))
    return AsyncClient(transport=transporte, base_url="http://t")


class TestLimiteDeTentativas:
    async def test_recusas_do_endereco_viram_429_sem_trilha_e_a_boa_continua(
        self,
        cliente,
        app_teste,
        servico,
    ) -> None:
        configurar(app_teste, admin_servico_recusas_por_minuto=3)
        ruim = {"X-Admin-Key": "nbs_" + "z" * 40}
        codigos = [
            (await cliente.post("/v1/admin/consumidores", json={}, headers=ruim)).status_code
            for _ in range(5)
        ]
        assert codigos == [401, 401, 401, 429, 429]
        assert len(await eventos("servico.recusa")) == 3
        await consumidor_do(cliente, servico)

    async def test_teto_por_chave(self, cliente, app_teste, servico) -> None:
        configurar(app_teste, admin_servico_por_minuto=2)
        nova = await outra_chave(servico)
        respostas = [
            await cliente.get("/v1/admin/consumidores", headers=servico.cab) for _ in range(3)
        ]
        assert [r.status_code for r in respostas] == [404, 404, 429]
        assert int(respostas[2].headers["Retry-After"]) > 0
        # A contagem é de cada chave.
        assert (await cliente.get("/v1/admin/consumidores", headers=nova.cab)).status_code == 404

    async def test_a_resposta_da_rota_aberta_traz_o_limite_da_chave(
        self, cliente, app_teste, servico
    ) -> None:
        configurar(app_teste, admin_servico_por_minuto=2)
        resposta = await cliente.post("/v1/admin/consumidores", json={}, headers=servico.cab)
        assert resposta.headers["X-RateLimit-Limit"] == "2"

    async def test_recusas_de_muitos_enderecos_tem_teto_na_trilha_e_todas_contam(
        self, app_teste, sessao_db, servico
    ) -> None:
        configurar(app_teste, admin_servico_recusas_na_trilha_por_minuto=3)
        metricas.limpar()
        revogada = await outra_chave(servico)
        await servicos.revogar_chave(sessao_db, servico.id, revogada.chave_id, ator="teste")
        await sessao_db.commit()
        ruim = {"X-Admin-Key": "nbs_" + "z" * 40}
        for n in range(5):
            async with _de(app_teste, f"2001:db8:0:{n:x}::1") as outro:
                for cab in (ruim, revogada.cab):
                    recusa = await outro.post("/v1/admin/consumidores", json={}, headers=cab)
                    assert recusa.status_code == 401
        recusas = await eventos("servico.recusa")
        # As desconhecidas não gastam o teto da chave reconhecida.
        for ator in ("servico", revogada.prefixo):
            desta = [e.detalhe.get("teto_da_trilha") for e in recusas if e.ator == ator]
            assert desta == [None, None, "atingido"]
        contadas = metricas.renderizar()
        for motivo in ("desconhecida", "revogada"):
            assert f'opennotas_servico_recusas_total{{motivo="{motivo}"}} 5' in contadas
        async with _de(app_teste, "2001:db8:0:1::1") as mesmo_endereco:
            await consumidor_do(mesmo_endereco, servico)

    async def test_ipv6_conta_pela_rede(self, app_teste, servico) -> None:
        configurar(app_teste, admin_servico_recusas_por_minuto=2)
        metricas.limpar()
        ruim = {"X-Admin-Key": "nbs_" + "z" * 40}
        enderecos = ["2001:db8::1", "2001:db8::ffff:2", "2001:db8::3", "2001:db8:0:1::1"]
        enderecos += ["::ffff:203.0.113.9", "203.0.113.9", "203.0.113.9", "painel"]
        codigos = []
        for endereco in enderecos:
            async with _de(app_teste, endereco) as outro:
                recusa = await outro.post("/v1/admin/consumidores", json={}, headers=ruim)
                codigos.append(recusa.status_code)
        assert codigos == [401, 401, 429, 401, 401, 401, 429, 401]
        assert 'motivo="desconhecida"} 8' in metricas.renderizar(), "a barrada também conta"
        async with _de(app_teste, "2001:db8::4") as mesma_rede:
            await consumidor_do(mesma_rede, servico)

    async def test_com_o_contador_fora_ninguem_passa_e_o_log_avisa(
        self, cliente, monkeypatch, caplog, servico
    ) -> None:
        class Fora:
            async def incrementar(self, chave: str, ttl_s: int) -> int:
                raise TimeoutError

        monkeypatch.setattr(cota, "ARMAZENAMENTO", Fora())
        for cab in (servico.cab, {"X-Admin-Key": "nbs_" + "z" * 40}):
            resposta = await cliente.post("/v1/admin/consumidores", json={}, headers=cab)
            assert resposta.status_code == 503 and "Retry-After" in resposta.headers
        avisos = [r for r in caplog.records if r.getMessage() == "limitador_sem_armazenamento"]
        assert len(avisos) == 2
        assert servico.chave not in caplog.text


# ------------------------------------------------------------------------------------------------- alcance
_CREDENCIAL = {"nome": "x", "escopos": ["leitura"]}
#: O pedido de cada rota aberta que recebe identificador, que dá certo no recurso do próprio serviço.
PEDIDOS_POR_ID: dict[str, dict[str, Any]] = {
    "PATCH /v1/admin/consumidores/{consumidor_id}": {"json": {"status": "suspenso"}},
    "POST /v1/admin/consumidores/{consumidor_id}/credenciais": {"json": _CREDENCIAL},
    "POST /v1/admin/consumidores/{consumidor_id}/credenciais/substituir": {
        "json": _CREDENCIAL,
        "headers": {"Idempotency-Key": "troca-0001"},
    },
    "POST /v1/admin/tenants/{tenant_id}/chave": {
        "json": {"escopos": ["leitura"], "dias_validade": None}
    },
    "POST /v1/admin/tenants/{tenant_id}/revogar-chave": {},
}


async def _pedir(cliente, rota: str, id_: str, cab: dict, **troca: Any):
    metodo, molde = rota.split(" ")
    pedido = {**PEDIDOS_POR_ID[rota], **troca}
    pedido["headers"] = {**pedido.get("headers", {}), **cab}
    return await cliente.request(metodo, re.sub(r"\{[^}]+\}", id_, molde), **pedido)


def _sem_a_contagem(resposta, id_: str) -> tuple[int, dict[str, Any], dict[str, str]]:
    """`_inteira` sem o identificador pedido e sem o quanto resta do limite, que anda a cada pedido."""
    situacao, corpo, cabecalhos = _inteira(resposta)
    del cabecalhos["x-ratelimit-remaining"]
    return situacao, json.loads(json.dumps(corpo).replace(id_, "<ID>")), cabecalhos


async def _foto() -> dict[str, list[str]]:
    """O banco inteiro, menos a trilha e o registro de uso das chaves de serviço."""
    async with _sessao() as sessao:
        return {
            tabela.name: sorted(map(repr, await sessao.execute(select(tabela))))
            for tabela in Base.metadata.sorted_tables
            if tabela.name not in {"auditoria_eventos", "auditoria_cadeias", "chaves_servico"}
        }


@pytest.fixture
async def de_fora(cliente, conta, servico) -> dict[str, list[str]]:
    """O que não é do serviço: de outro serviço, da plataforma (e a empresa em que o consumidor dele é só vinculado) e o inexistente."""
    do_vizinho = await consumidor_do(cliente, await novo_servico("vizinho"))
    da_plataforma = await criar_consumidor(cliente)
    empresa = await criar_tenant(cliente, da_plataforma)
    await vincular(cliente, empresa, conta["dono"], ["leitura"])
    return {
        "consumidores": [do_vizinho["id"], da_plataforma["id"], str(uuid.uuid4())],
        "tenants": [
            (await criar_tenant(cliente, do_vizinho))["id"],
            empresa["id"],
            str(uuid.uuid4()),
        ],
    }


@pytest.fixture
def do_servico(conta) -> dict[str, str]:
    return {"consumidores": conta["dono"]["id"], "tenants": conta["tenant"]["id"]}


@pytest.mark.parametrize("rota", sorted(PEDIDOS_POR_ID))
class TestAlcance:
    async def test_recurso_de_fora_e_como_inexistente(
        self, cliente, de_fora, do_servico, servico, rota
    ) -> None:
        tipo = rota.split("/")[3]
        antes = await _foto()
        vistas = [
            _sem_a_contagem(await _pedir(cliente, rota, id_, servico.cab), id_)
            for id_ in de_fora[tipo]
        ]
        assert vistas == [vistas[0]] * 3
        esperado = {"consumidores": "consumidor", "tenants": "tenant"}[tipo]
        assert vistas[0][0] == 404 and vistas[0][1]["detail"] == f"{esperado} não encontrado"
        assert await _foto() == antes
        assert [e.detalhe["motivo"] for e in await eventos("servico.recusa")] == ["404"] * 3
        # O mesmo pedido no que é dele dá certo e grava.
        feito = await _pedir(cliente, rota, do_servico[tipo], servico.cab)
        assert feito.status_code in (200, 201), feito.text
        assert await _foto() != antes

    async def test_toda_consulta_pelo_identificador_confere_o_servico(
        self, cliente, do_servico, servico, rota
    ) -> None:
        id_ = do_servico[rota.split("/")[3]]
        with sonda.ouvindo("consumidores", "tenants", dono=sonda.DO_SERVICO) as escuta:
            assert (await _pedir(cliente, rota, id_, servico.cab)).is_success
        pedido = {"caminho": [id_]}
        assert escuta.escolhem(pedido) == {"caminho"}
        assert escuta.sem_empresa(pedido) == set()

    async def test_identificador_codificado_duas_vezes(
        self, cliente, de_fora, do_servico, servico, rota
    ) -> None:
        """O caminho é decodificado uma vez só: o que sobra não é identificador nem muda de rota."""
        tipo = rota.split("/")[3]
        antes = await _foto()

        def codificado(id_: str) -> list[str]:
            return [
                f"%25{ord(id_[0]):02X}{id_[1:]}",
                f"%2525{ord(id_[0]):02X}{id_[1:]}",
                f"{id_}%252F",
                f"{id_}%252Fchaves",
                f"{id_}%253F",
                f"{id_}%2500",
                f"{id_}%250A",
                f"{id_}%25FF",
                f"{id_}%25",
                f"..%252F..%252F{tipo}%252F{id_}",
                f"%252E%252E%252Fservicos%252F{id_}",
            ]

        ids = [do_servico[tipo], *de_fora[tipo]]
        for formas in zip(*map(codificado, ids), strict=True):
            vistas = []
            for id_, forma in zip(ids, formas, strict=True):
                resposta = await _pedir(cliente, rota, forma, servico.cab)
                situacao, corpo, cabecalhos = _sem_a_contagem(resposta, id_)
                # O resto do valor recusado também é o que foi pedido.
                vistas.append((situacao, corpo["type"], sorted(corpo), sorted(cabecalhos)))
            assert vistas == [vistas[0]] * 4, formas[0]
            assert vistas[0][0] == 422, formas[0]
        assert await _foto() == antes
        assert await eventos("servico.recusa") == []

    async def test_a_ordem_das_camadas(
        self, cliente, app_teste, de_fora, do_servico, servico, rota
    ) -> None:
        """Texto do pedido, credencial e limite respondem antes do alcance: nenhum deles diz de quem é o recurso."""
        tipo = rota.split("/")[3]
        ids = [do_servico[tipo], *de_fora[tipo]]
        antes = await _foto()
        ruim = {"X-Admin-Key": "nbs_" + "z" * 40}
        sujo = {"params": {"x": "a\x00b"}}
        for cab, troca, codigo in (
            (servico.cab, sujo, 422),
            (ruim, sujo, 422),
            (ruim, {}, 401),
        ):
            vistas = [_inteira(await _pedir(cliente, rota, id_, cab, **troca))[:2] for id_ in ids]
            assert vistas == [vistas[0]] * 4
            assert vistas[0][0] == codigo, vistas[0]
        # O texto recusado antes da credencial não conta como tentativa.
        assert len(await eventos("servico.recusa")) == 4
        configurar(app_teste, admin_servico_por_minuto=1)
        # A criação da conta já gastou o limite de um por minuto.
        cheias = [await _pedir(cliente, rota, id_, servico.cab) for id_ in ids]
        cheias.append(await cliente.get("/v1/admin/servicos", headers=servico.cab))
        vistas = [_sem_o_pedido(r)[:2] for r in cheias]
        assert vistas == [vistas[0]] * 5 and vistas[0][0] == 429
        assert await _foto() == antes


class TestEmpresasDeMesmoSlug:
    async def test_cada_consumidor_tem_a_sua(self, cliente, servico) -> None:
        """O slug da empresa é de cada consumidor: trocar ou cortar o acesso de uma não alcança a outra."""
        empresas = []
        for _ in range(2):
            dono = await consumidor_do(cliente, servico)
            criada = await cliente.post(
                "/v1/consumidor/tenants",
                json={"slug": "matriz", "nome": "Matriz"},
                headers=dono["cab"],
            )
            assert criada.status_code == 201, criada.text
            empresas.append(criada.json())
        uma, outra = empresas
        troca = await _trocar_principal(cliente, servico.cab, uma["id"])
        assert troca.status_code == 201 and await _me(cliente, outra["api_key"]) == 200
        corte = await cliente.post(
            f"/v1/admin/tenants/{uma['id']}/revogar-chave", headers=servico.cab
        )
        assert corte.status_code == 200 and await _me(cliente, outra["api_key"]) == 200
        assert await _me(cliente, troca.json()["api_key"]) == 401


# ------------------------------------------------------------------------------------- limites de cada rota
class TestCriarConsumidor:
    async def test_sem_escopos_da_os_quatro_e_registra_de_quem_e(
        self,
        cliente,
        sessao_db,
        servico,
    ) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores", json={"slug": "conta-1", "nome": "Conta"}, headers=servico.cab
        )
        assert resposta.status_code == 201
        assert resposta.headers["Cache-Control"] == "no-store"
        assert resposta.json()["credencial"]["escopos"] == [
            "leitura",
            "tenants",
            "vinculos",
            "credenciais",
        ]
        criado = await sessao_db.get_one(Consumidor, uuid.UUID(resposta.json()["id"]))
        assert criado.servico_id == servico.id
        [evento] = await eventos("consumidor.criar")
        assert evento.ator == servico.prefixo

    async def test_escopo_fora_da_lista_nunca(self, cliente, servico) -> None:
        for rota, corpo in (
            ("/v1/admin/consumidores", {"slug": "conta-2", "nome": "Conta"}),
            ("/v1/admin/consumidores", {"slug": "conta-3", "nome": "Conta"}),
        ):
            resposta = await cliente.post(
                rota, json={**corpo, "escopos": ["leitura", "webhooks"]}, headers=servico.cab
            )
            assert resposta.status_code == 403
            assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
            assert resposta.json()["escopos_a_mais"] == ["webhooks"]

    @pytest.mark.parametrize(
        "escopo", ["producao", "certificados", "assinatura_leitura", "assinatura_envio"]
    )
    async def test_escopo_que_consumidor_nao_tem_e_422(self, cliente, escopo, servico) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores",
            json={"slug": "conta-4", "nome": "Conta", "escopos": [escopo]},
            headers=servico.cab,
        )
        assert resposta.status_code == 422

    async def test_idempotencia_e_de_cada_servico_e_a_reposicao_de_cada_chave(
        self,
        cliente,
        servico,
    ) -> None:
        cabecalho = {"Idempotency-Key": "conta-0001"}
        vizinho, segunda = await novo_servico("vizinho"), await outra_chave(servico)

        async def criar(cab: dict, slug: str = "conta"):
            return await cliente.post(
                "/v1/admin/consumidores",
                json={"slug": slug, "nome": "Conta"},
                headers={**cab, **cabecalho},
            )

        primeira = await criar(servico.cab)
        assert primeira.status_code == 201
        repetida = await criar(servico.cab)
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
        assert repetida.json()["id"] == primeira.json()["id"]
        reposta = repetida.json()["credencial"]["chave"]
        perdida = {"X-API-Key": primeira.json()["credencial"]["chave"]}
        assert (await cliente.get("/v1/consumidor", headers=perdida)).status_code == 401
        com_a_outra = await criar(segunda.cab)
        assert com_a_outra.status_code == 200 and com_a_outra.json()["credencial"] is None
        assert (await criar(vizinho.cab, "do-vizinho")).status_code == 201
        assert (await criar(CAB_ADMIN, "da-plataforma")).status_code == 201
        # Usada, não se repõe, mesmo que a requisição tenha sido recusada.
        recusada = await cliente.post(
            "/v1/consumidor/webhook",
            json={"url": "https://x.example"},
            headers={"X-API-Key": reposta},
        )
        assert recusada.status_code == 403
        assert (await criar(servico.cab)).json()["credencial"] is None

    async def test_slug_em_uso_e_a_mesma_recusa_de_quem_quer_que_seja(
        self, cliente, conta, servico
    ) -> None:
        do_vizinho = await consumidor_do(cliente, await novo_servico("vizinho"))
        vistas = []
        for dono in (conta["dono"], do_vizinho, await criar_consumidor(cliente)):
            resposta = await cliente.post(
                "/v1/admin/consumidores",
                json={"slug": dono["slug"], "nome": "Conta"},
                headers=servico.cab,
            )
            vistas.append(_sem_a_contagem(resposta, dono["slug"]))
        assert vistas == [vistas[0]] * 3 and vistas[0][0] == 409

    async def test_repeticao_de_quem_saiu_do_alcance_e_404(
        self,
        cliente,
        sessao_db,
        servico,
    ) -> None:
        pedido = {
            "json": {"slug": "conta", "nome": "Conta"},
            "headers": {**servico.cab, "Idempotency-Key": "conta-0001"},
        }
        criado = await cliente.post("/v1/admin/consumidores", **pedido)
        await servicos.soltar(sessao_db, servico.id, uuid.UUID(criado.json()["id"]), ator="teste")
        await sessao_db.commit()
        repetida = await cliente.post("/v1/admin/consumidores", **pedido)
        assert repetida.status_code == 404
        assert repetida.json()["detail"] == "consumidor não encontrado"


class TestSuspender:
    async def _mudar(self, cliente, cab: dict, conta: dict, **corpo: Any):
        return await cliente.patch(
            f"/v1/admin/consumidores/{conta['dono']['id']}", json=corpo, headers=cab
        )

    async def test_o_servico_suspende_e_reativa_o_que_ele_suspendeu(
        self,
        cliente,
        conta,
        servico,
    ) -> None:
        for _ in range(2):
            suspenso = await self._mudar(cliente, servico.cab, conta, status="suspenso")
            assert suspenso.status_code == 200 and suspenso.json()["status"] == "suspenso"
        assert (
            await cliente.get("/v1/consumidor", headers=conta["dono"]["cab"])
        ).status_code == 401
        for _ in range(2):
            assert (
                await self._mudar(cliente, servico.cab, conta, status="ativo")
            ).status_code == 200
        assert (
            await cliente.get("/v1/consumidor", headers=conta["dono"]["cab"])
        ).status_code == 200

    @pytest.mark.parametrize("valor", [None, 10])
    async def test_a_cota_e_da_plataforma(self, cliente, conta, valor, servico) -> None:
        resposta = await self._mudar(
            cliente, servico.cab, conta, status="suspenso", limite_requisicoes_por_minuto=valor
        )
        assert resposta.status_code == 403 and resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert (
            await cliente.get("/v1/consumidor", headers=conta["dono"]["cab"])
        ).status_code == 200

    @pytest.mark.parametrize("antes", ["ativo", "suspenso pelo serviço"])
    async def test_o_que_a_plataforma_suspendeu_so_ela_reativa(
        self,
        cliente,
        conta,
        antes,
        servico,
    ) -> None:
        if antes != "ativo":
            await self._mudar(cliente, servico.cab, conta, status="suspenso")
        await self._mudar(cliente, CAB_ADMIN, conta, status="suspenso")
        recusada = await self._mudar(cliente, servico.cab, conta, status="ativo")
        assert recusada.status_code == 409
        assert recusada.json()["codigo"] == "SUSPENSO_PELA_PLATAFORMA"
        # Pedir `suspenso` não toma a suspensão para o serviço.
        assert (
            await self._mudar(cliente, servico.cab, conta, status="suspenso")
        ).status_code == 200
        assert (await self._mudar(cliente, servico.cab, conta, status="ativo")).status_code == 409
        # Nem a plataforma mudar a cota muda o autor.
        await self._mudar(cliente, CAB_ADMIN, conta, limite_requisicoes_por_minuto=50)
        assert (await self._mudar(cliente, servico.cab, conta, status="ativo")).status_code == 409
        assert (await self._mudar(cliente, CAB_ADMIN, conta, status="ativo")).status_code == 200
        # Depois da reativação, o serviço volta a poder os dois.
        for situacao in ("suspenso", "ativo"):
            assert (
                await self._mudar(cliente, servico.cab, conta, status=situacao)
            ).status_code == 200

    async def test_suspensao_sem_autor_conta_como_da_plataforma(
        self,
        cliente,
        conta,
        sessao_db,
        servico,
    ) -> None:
        await sessao_db.execute(
            update(Consumidor)
            .where(Consumidor.id == uuid.UUID(conta["dono"]["id"]))
            .values(status="suspenso")
        )
        await sessao_db.commit()
        assert (
            await self._mudar(cliente, servico.cab, conta, status="suspenso")
        ).status_code == 200
        assert (await self._mudar(cliente, servico.cab, conta, status="ativo")).status_code == 409


class TestCredencialDoConsumidor:
    async def test_escopos_que_ela_da(self, cliente, conta, servico) -> None:
        todos = ["leitura", "tenants", "vinculos", "credenciais"]
        assert (await emitir(cliente, servico, conta["dono"], todos))["escopos"] == todos
        for caminho in ("credenciais", "credenciais/substituir"):
            for escopo in ("webhooks", "chaves"):
                resposta = await cliente.post(
                    f"/v1/admin/consumidores/{conta['dono']['id']}/{caminho}",
                    json={"nome": "x", "escopos": ["leitura", escopo]},
                    headers={**servico.cab, "Idempotency-Key": "troca-0001"},
                )
                assert resposta.status_code == 403
                assert resposta.json()["escopos_a_mais"] == [escopo]


class TestChaveDaEmpresa:
    async def test_troca_e_a_anterior_cai(self, cliente, conta, sessao_db, servico) -> None:
        resposta = await _trocar_principal(
            cliente, servico.cab, conta["tenant"]["id"], dias_validade=30
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.headers["Cache-Control"] == "no-store"
        assert resposta.json()["api_key_escopos"] == OPERACIONAIS
        assert resposta.json()["producao_retirada"] is False
        assert await _me(cliente, resposta.json()["api_key"]) == 200
        assert (await cliente.get("/v1/me", headers=conta["tenant"]["cab"])).status_code == 401
        tenant = await sessao_db.get_one(Tenant, uuid.UUID(conta["tenant"]["id"]))
        assert tenant.api_key_origem == f"servico:{servico.chave_id}"

    @pytest.mark.parametrize("escopos", [None, ["producao"], ["leitura", "producao"]])
    async def test_producao_nunca_nem_por_escopo_nulo(
        self,
        cliente,
        conta,
        escopos,
        servico,
    ) -> None:
        resposta = await _trocar_principal(
            cliente,
            servico.cab,
            conta["tenant"]["id"],
            escopos=escopos,
            confirmar_perda_de_producao=True,
        )
        assert resposta.status_code == 403 and resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert resposta.json()["escopos_a_mais"] == (["producao"] if escopos else [])
        assert (await cliente.get("/v1/me", headers=conta["tenant"]["cab"])).status_code == 200

    async def _com_producao(self, cliente, conta) -> str:
        """A plataforma dá `producao` à principal."""
        resposta = await _trocar_principal(
            cliente, CAB_ADMIN, conta["tenant"]["id"], escopos=[*OPERACIONAIS, "producao"]
        )
        assert resposta.status_code == 201 and resposta.json()["producao_retirada"] is False
        return resposta.json()["api_key"]

    async def test_tirar_producao_pede_confirmacao(self, cliente, conta, servico) -> None:
        atual = await self._com_producao(cliente, conta)
        recusada = await _trocar_principal(cliente, servico.cab, conta["tenant"]["id"])
        assert recusada.status_code == 409
        assert recusada.json()["codigo"] == "PRODUCAO_SERIA_PERDIDA"
        assert await _me(cliente, atual) == 200, "a recusa não troca nada"
        feita = await _trocar_principal(
            cliente, servico.cab, conta["tenant"]["id"], confirmar_perda_de_producao=True
        )
        assert feita.status_code == 201 and feita.json()["producao_retirada"] is True
        assert "producao" not in feita.json()["api_key_escopos"]
        assert await _me(cliente, atual) == 401

    async def test_producao_da_que_esta_em_sobreposicao_tambem_pede(
        self,
        cliente,
        conta,
        servico,
    ) -> None:
        anterior = await self._com_producao(cliente, conta)
        dona = await emitir(cliente, CAB_ADMIN, conta["dono"], ["chaves"])
        troca = await cliente.post(
            f"/v1/consumidor/tenants/{conta['tenant']['id']}/rotacionar-chave",
            json={"escopos": OPERACIONAIS, "sobreposicao_segundos": 600},
            headers=dona["cab"],
        )
        assert troca.status_code == 200, troca.text
        recusada = await _trocar_principal(cliente, servico.cab, conta["tenant"]["id"])
        assert recusada.status_code == 409
        # Em sobreposição ela autentica (403, sem administrar a empresa); encerrada, 401.
        assert await _me(cliente, anterior) == 403
        feita = await _trocar_principal(
            cliente, servico.cab, conta["tenant"]["id"], confirmar_perda_de_producao=True
        )
        assert feita.json()["producao_retirada"] is True and await _me(cliente, anterior) == 401

    @pytest.mark.parametrize("como", ["vencida", "revogada"])
    async def test_producao_que_ja_nao_vale_nao_pede(
        self,
        cliente,
        conta,
        como,
        sessao_db,
        servico,
    ) -> None:
        await self._com_producao(cliente, conta)
        id_ = conta["tenant"]["id"]
        if como == "vencida":
            await sessao_db.execute(
                update(Tenant)
                .where(Tenant.id == uuid.UUID(id_))
                .values(api_key_expira_em=datetime.now(UTC) - timedelta(minutes=1))
            )
            await sessao_db.commit()
        else:
            revogada = await cliente.post(
                f"/v1/admin/tenants/{id_}/revogar-chave", headers=servico.cab
            )
            assert revogada.json()["producao_retirada"] is True
            de_novo = await cliente.post(
                f"/v1/admin/tenants/{id_}/revogar-chave", headers=servico.cab
            )
            assert de_novo.json()["producao_retirada"] is False
        feita = await _trocar_principal(cliente, servico.cab, id_)
        assert feita.status_code == 201 and feita.json()["producao_retirada"] is False

    async def test_empresa_inexistente_tambem_para_a_plataforma(self, cliente, conta) -> None:
        resposta = await _trocar_principal(cliente, CAB_ADMIN, str(uuid.uuid4()))
        assert resposta.status_code == 404

    async def test_a_plataforma_troca_sem_confirmar_e_a_resposta_avisa(
        self, cliente, conta
    ) -> None:
        await self._com_producao(cliente, conta)
        feita = await _trocar_principal(cliente, CAB_ADMIN, conta["tenant"]["id"], escopos=None)
        assert feita.status_code == 201 and feita.json()["producao_retirada"] is True

    @pytest.mark.parametrize("por", ["servico", "plataforma"])
    async def test_funciona_com_o_dono_suspenso(self, cliente, conta, por, servico) -> None:
        cab = servico.cab if por == "servico" else CAB_ADMIN
        rota = f"/v1/admin/consumidores/{conta['dono']['id']}"
        assert (
            await cliente.patch(rota, json={"status": "suspenso"}, headers=cab)
        ).status_code == 200
        feita = await _trocar_principal(cliente, servico.cab, conta["tenant"]["id"])
        assert feita.status_code == 201
        chave = feita.json()["api_key"]
        assert await _me(cliente, chave) in (401, 403), "só vale depois da reativação"
        await cliente.patch(rota, json={"status": "ativo"}, headers=cab)
        assert await _me(cliente, chave) == 200
        assert (await cliente.get("/v1/me", headers=conta["tenant"]["cab"])).status_code == 401

    async def test_a_chave_dela_administra_a_empresa_como_a_principal(
        self,
        cliente,
        conta,
        servico,
    ) -> None:
        cab = {
            "X-API-Key": (
                await _trocar_principal(cliente, servico.cab, conta["tenant"]["id"])
            ).json()["api_key"]
        }
        assert (await cliente.get("/v1/me/webhook", headers=cab)).status_code == 200
        assert (await cliente.get("/v1/me/certificados", headers=cab)).status_code == 200
        parceiro = await consumidor_do(cliente, servico)
        autorizado = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": parceiro["slug"], "escopos": ["leitura"]},
            headers=cab,
        )
        assert autorizado.status_code == 201, autorizado.text
        # Escrita no webhook e no cofre passa da autorização: a recusa é do conteúdo.
        assert (await cliente.post("/v1/me/webhook", json={}, headers=cab)).status_code == 422
        assert (await cliente.post("/v1/me/certificados", headers=cab)).status_code == 422
        girada = await cliente.post("/v1/me/rotacionar-chave", headers=cab)
        assert girada.status_code == 200 and girada.json()["api_key_escopos"] == OPERACIONAIS

    async def test_revogar_o_acesso_com_e_sem_vinculos(self, cliente, conta, servico) -> None:
        parceiro = await consumidor_do(cliente, servico)
        vinculo = await vincular(cliente, conta["tenant"], parceiro, ["leitura"])
        rota = f"/v1/admin/tenants/{conta['tenant']['id']}/revogar-chave"
        so_chave = await cliente.post(rota, headers=servico.cab)
        assert so_chave.status_code == 200, so_chave.text
        assert [v["id"] for v in so_chave.json()["vinculos_ativos"]] == [vinculo["id"]]
        assert so_chave.json()["producao_retirada"] is False
        assert (await cliente.get("/v1/me", headers=conta["tenant"]["cab"])).status_code == 401
        com = await cliente.post(rota, params={"encerrar_vinculos": True}, headers=servico.cab)
        assert [v["id"] for v in com.json()["vinculos_encerrados"]] == [vinculo["id"]]
        [evento] = await eventos("tenant.revogar_chave")
        assert evento.ator == servico.prefixo


# ------------------------------------------------------------------------------------------------- produção
class TestEmProducao:
    async def test_as_seis_rotas_valem_sem_mfa_e_a_estatica_continua_recusada(
        self,
        cliente,
        app_teste,
        servico,
    ) -> None:
        configurar(app_teste, **PRODUCAO)
        dono = await consumidor_do(cliente, servico)
        tenant = await criar_tenant(cliente, dono)
        base = f"/v1/admin/consumidores/{dono['id']}"
        credencial = {"nome": "x", "escopos": ["leitura"]}
        corpo_chave = {"escopos": ["leitura"], "dias_validade": None}
        pedidos = [
            ("PATCH", base, {"status": "suspenso"}, 200),
            ("PATCH", base, {"status": "ativo"}, 200),
            ("POST", f"{base}/credenciais", credencial, 201),
            ("POST", f"{base}/credenciais/substituir", credencial, 201),
            ("POST", f"/v1/admin/tenants/{tenant['id']}/chave", corpo_chave, 201),
            ("POST", f"/v1/admin/tenants/{tenant['id']}/revogar-chave", None, 200),
        ]
        for metodo, caminho, corpo, esperado in pedidos:
            estatica = await cliente.request(
                metodo, caminho, json=corpo, headers={**CAB_ADMIN, "Idempotency-Key": "troca-0001"}
            )
            assert estatica.status_code == 404, f"{metodo} {caminho}"
            dela = await cliente.request(
                metodo,
                caminho,
                json=corpo,
                headers={**servico.cab, "Idempotency-Key": "troca-0001"},
            )
            assert dela.status_code == esperado, dela.text
        assert CHAVE_ADMIN not in await o_que_o_motor_guardou()


async def test_fora_de_producao_a_estatica_segue_valendo(cliente, app_teste) -> None:
    ligar_admin(app_teste)
    consumidor = await criar_consumidor(cliente)
    assert (await cliente.get("/v1/admin/consumidores", headers=CAB_ADMIN)).status_code == 200
    assert await emitir(cliente, CAB_ADMIN, consumidor, ["webhooks"])


def _sessao():
    from app.db.session import obter_sessionmaker

    return obter_sessionmaker()()
