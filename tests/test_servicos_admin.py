"""Administração das chaves de serviço, a revogação no meio do pedido e o comando local."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.consumidores import service as consumidores
from app.core.config import Settings
from app.core.security import hash_api_key
from app.db.models.consumidor import (
    CONSUMIDOR_PADRAO_ID,
    AutorDaSuspensao,
    Consumidor,
    CredencialConsumidor,
)
from app.db.models.servico import ChaveDeServico, Servico
from app.db.models.tenant import Tenant
from app.db.session import dispose_engine, obter_sessionmaker
from app.servicos import service as servicos
from app.tenants import service as tenants
from scripts import criar_servico_local
from sqlalchemy import func, select, update

from tests.consumidor_comum import CAB_ADMIN, criar_consumidor, criar_tenant
from tests.servico_comum import (
    OPERACIONAIS,
    PRODUCAO,
    ate_esperar_por,
    configurar,
    consumidor_do,
    eventos,
    fixture_contagem,  # noqa: F401
    fixture_servico,  # noqa: F401
    novo_servico,
    o_que_o_motor_guardou,
)
from tests.test_admin_producao import _operador
from tests.test_identidade_api import AUDIENCE, ISSUER, PUBLICA

OIDC = {"oidc_issuer": ISSUER, "oidc_audience": AUDIENCE, "oidc_chave_publica": PUBLICA}


def _rotas() -> list[tuple[str, str]]:
    base = f"/v1/admin/servicos/{uuid.uuid4()}"
    return [
        ("POST", "/v1/admin/servicos"),
        ("GET", "/v1/admin/servicos"),
        ("POST", f"{base}/chaves"),
        ("DELETE", f"{base}/chaves/{uuid.uuid4()}"),
        ("POST", f"{base}/consumidores"),
        ("DELETE", f"{base}/consumidores/{uuid.uuid4()}"),
    ]


@pytest.fixture
async def pessoa(app_teste, sessao_db, tenant_pronto, contagem) -> dict[str, str]:
    """`SUPER_ADMIN` com MFA, em produção."""
    configurar(app_teste, **PRODUCAO, **OIDC)
    return await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN")


async def _criar(cliente, cab: dict, nome: str = "painel", dias: int | None = None):
    return await cliente.post(
        "/v1/admin/servicos", json={"nome": nome, "dias_validade": dias}, headers=cab
    )


class TestQuemAdministra:
    async def test_so_pessoa_super_admin_com_mfa(
        self, cliente, app_teste, sessao_db, tenant_pronto, contagem
    ) -> None:
        configurar(app_teste, **OIDC)
        servico = await novo_servico("existente")
        recusados = {
            "sem mfa": (await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN", mfa=False), 403),
            "outro papel": (await _operador(sessao_db, tenant_pronto, "TENANT_ADMIN"), 403),
            "chave estática": (CAB_ADMIN, 403),
            "chave de serviço": (servico.cab, 404),
            "nada": ({}, 401),
        }
        for quem, (cab, esperado) in recusados.items():
            for metodo, caminho in _rotas():
                resposta = await cliente.request(metodo, caminho, json={}, headers=cab)
                assert resposta.status_code == esperado, f"{quem}: {metodo} {caminho}"
        assert await sessao_db.scalar(select(func.count()).select_from(Servico)) == 1

    async def test_em_producao_a_estatica_nem_e_lida(self, cliente, pessoa) -> None:
        for metodo, caminho in _rotas():
            resposta = await cliente.request(metodo, caminho, json={}, headers=CAB_ADMIN)
            assert resposta.status_code == 404


class TestServicoEChaves:
    async def test_ciclo_de_vida(self, cliente, pessoa, sessao_db) -> None:
        criado = await _criar(cliente, pessoa)
        assert criado.status_code == 201, criado.text
        assert criado.headers["Cache-Control"] == "no-store"
        corpo = criado.json()
        primeira = corpo["chave"]
        assert primeira["chave"].startswith("nbs_") and primeira["expira_em"] is None
        guardada = await sessao_db.scalar(select(ChaveDeServico.chave_hash))
        assert guardada == hash_api_key(primeira["chave"])
        assert (await _criar(cliente, pessoa)).status_code == 409

        rota = f"/v1/admin/servicos/{corpo['id']}/chaves"
        segunda = await cliente.post(rota, json={"dias_validade": 365}, headers=pessoa)
        assert segunda.status_code == 201 and segunda.json()["expira_em"]
        assert segunda.headers["Cache-Control"] == "no-store"
        terceira = await cliente.post(rota, json={"dias_validade": None}, headers=pessoa)
        assert terceira.status_code == 409 and terceira.json()["codigo"] == "CHAVES_LIMITE"
        assert "serviço" in terceira.json()["detail"]

        for _ in range(2):
            revogada = await cliente.delete(f"{rota}/{primeira['id']}", headers=pessoa)
            assert revogada.status_code == 200 and revogada.json()["revogada_em"]
        assert len(await eventos("servico.chave.revogar")) == 1
        for valor, esperado in ((primeira["chave"], 401), (segunda.json()["chave"], 201)):
            resposta = await cliente.post(
                "/v1/admin/consumidores",
                json={"slug": "conta", "nome": "Conta"},
                headers={"X-Admin-Key": valor},
            )
            assert resposta.status_code == esperado, resposta.text
        assert (
            await cliente.post(rota, json={"dias_validade": None}, headers=pessoa)
        ).status_code == 201

        lista = await cliente.get("/v1/admin/servicos", headers=pessoa)
        [servico] = lista.json()
        assert servico["nome"] == "painel" and servico["consumidores"] == 1
        assert len(servico["chaves"]) == 3 and all("chave" not in c for c in servico["chaves"])
        guardado = lista.text + await o_que_o_motor_guardou()
        for valor in (primeira["chave"], segunda.json()["chave"]):
            assert valor not in guardado and hash_api_key(valor) not in guardado
        assert {e.ator for e in await eventos("servico.chave.emitir")} != {"teste"}

    async def test_prazo_e_obrigatorio_e_o_inexistente_e_404(self, cliente, pessoa) -> None:
        sem_prazo = await cliente.post("/v1/admin/servicos", json={"nome": "x1"}, headers=pessoa)
        assert sem_prazo.status_code == 422
        corpos = [
            None,
            None,
            {"dias_validade": None},
            None,
            {"consumidor_ids": [str(uuid.uuid4())]},
            None,
        ]
        for (metodo, caminho), corpo in list(zip(_rotas(), corpos, strict=True))[2:]:
            resposta = await cliente.request(metodo, caminho, json=corpo, headers=pessoa)
            assert resposta.status_code == 404, f"{metodo} {caminho}: {resposta.text}"

    async def test_emissoes_simultaneas_nao_furam_o_teto(self, cliente, pessoa) -> None:
        id_ = (await _criar(cliente, pessoa)).json()["id"]
        async with obter_sessionmaker()() as sessao:
            await servicos.emitir_chave(sessao, uuid.UUID(id_), dias_validade=1, ator="teste")
            pedido = asyncio.create_task(
                cliente.post(
                    f"/v1/admin/servicos/{id_}/chaves", json={"dias_validade": 1}, headers=pessoa
                )
            )
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        resposta = await pedido
        assert resposta.status_code == 409 and resposta.json()["codigo"] == "CHAVES_LIMITE"


class TestAdocao:
    async def test_adotar_e_soltar(self, cliente, app_teste, pessoa) -> None:
        servico = await novo_servico()
        configurar(app_teste)
        antigos = [await criar_consumidor(cliente) for _ in range(2)]
        configurar(app_teste, **PRODUCAO, **OIDC)
        rota = f"/v1/admin/servicos/{servico.id}/consumidores"
        ids = [c["id"] for c in antigos]

        async def suspender(consumidor: dict) -> int:
            return (
                await cliente.patch(
                    f"/v1/admin/consumidores/{consumidor['id']}",
                    json={"status": "ativo"},
                    headers=servico.cab,
                )
            ).status_code

        assert await suspender(antigos[0]) == 404
        um = await cliente.post(rota, json={"consumidor_ids": ids[:1]}, headers=pessoa)
        assert um.status_code == 200
        assert um.json() == {"servico_id": str(servico.id), "adotados": ids[:1], "ja_eram": []}
        ambos = await cliente.post(rota, json={"consumidor_ids": [*ids, ids[0]]}, headers=pessoa)
        assert (ambos.json()["adotados"], ambos.json()["ja_eram"]) == (ids[1:], ids[:1])
        de_novo = await cliente.post(rota, json={"consumidor_ids": ids}, headers=pessoa)
        assert de_novo.json()["adotados"] == []
        assert [await suspender(c) for c in antigos] == [200, 200]
        assert len(await eventos("servico.consumidores")) == 2

        solto = await cliente.delete(f"{rota}/{ids[0]}", headers=pessoa)
        assert solto.status_code == 200 and solto.json()["consumidor_id"] == ids[0]
        assert [await suspender(c) for c in antigos] == [404, 200]
        assert (await cliente.delete(f"{rota}/{ids[0]}", headers=pessoa)).status_code == 404

    async def test_tudo_ou_nada(self, cliente, app_teste, pessoa, sessao_db) -> None:
        servico, vizinho = await novo_servico(), await novo_servico("vizinho")
        do_vizinho = await consumidor_do(cliente, vizinho)
        configurar(app_teste)
        livre = await criar_consumidor(cliente)
        configurar(app_teste, **PRODUCAO, **OIDC)
        rota = f"/v1/admin/servicos/{servico.id}/consumidores"
        recusada = await cliente.post(
            rota,
            json={"consumidor_ids": [livre["id"], do_vizinho["id"], str(CONSUMIDOR_PADRAO_ID)]},
            headers=pessoa,
        )
        assert recusada.status_code == 409
        assert recusada.json()["codigo"] == "CONSUMIDOR_NAO_ADOTAVEL"
        assert set(recusada.json()["recusados"]) == {do_vizinho["id"], str(CONSUMIDOR_PADRAO_ID)}
        inexistente = await cliente.post(
            rota, json={"consumidor_ids": [livre["id"], str(uuid.uuid4())]}, headers=pessoa
        )
        assert inexistente.status_code == 404
        muitos = [str(uuid.uuid4()) for _ in range(201)]
        for ids in ([], muitos):
            resposta = await cliente.post(rota, json={"consumidor_ids": ids}, headers=pessoa)
            assert resposta.status_code == 422
        dele = await sessao_db.scalar(
            select(Consumidor.servico_id).where(Consumidor.id == uuid.UUID(livre["id"]))
        )
        assert dele is None


# --------------------------------------------------------------- a chave, o alcance e o acesso mudam no meio
def _pedidos(conta: dict[str, Any]) -> dict[str, tuple[str, str, dict | None]]:
    base = f"/v1/admin/consumidores/{conta['dono']['id']}"
    empresa = f"/v1/admin/tenants/{conta['tenant']['id']}"
    credencial = {"nome": "x", "escopos": ["leitura"]}
    return {
        "criar": ("POST", "/v1/admin/consumidores", {"slug": "nova-conta", "nome": "Conta"}),
        "suspender": ("PATCH", base, {"status": "suspenso"}),
        "emitir": ("POST", f"{base}/credenciais", credencial),
        "substituir": ("POST", f"{base}/credenciais/substituir", credencial),
        "chave": ("POST", f"{empresa}/chave", {"escopos": OPERACIONAIS, "dias_validade": None}),
        "revogar": ("POST", f"{empresa}/revogar-chave", None),
    }


class TestNoMeioDoPedido:
    @pytest.fixture
    async def conta(self, cliente, servico) -> dict[str, Any]:
        dono = await consumidor_do(cliente, servico)
        return {"dono": dono, "tenant": await criar_tenant(cliente, dono)}

    def _pedir(self, cliente, servico, conta, qual: str) -> asyncio.Task:
        metodo, caminho, corpo = _pedidos(conta)[qual]
        return asyncio.create_task(
            cliente.request(
                metodo,
                caminho,
                json=corpo,
                headers={**servico.cab, "Idempotency-Key": "pedido-0001"},
            )
        )

    async def _foto(self) -> list[Any]:
        async with obter_sessionmaker()() as sessao:
            return [
                sorted(map(str, (await sessao.execute(consulta)).all()))
                for consulta in (
                    select(Consumidor.id, Consumidor.status),
                    select(CredencialConsumidor.id, CredencialConsumidor.revogada_em),
                    select(Tenant.id, Tenant.api_key_hash),
                )
            ]

    @pytest.mark.parametrize("como", ["revogada", "vencida"])
    @pytest.mark.parametrize(
        "qual", ["criar", "suspender", "emitir", "substituir", "chave", "revogar"]
    )
    async def test_chave_que_cai_no_meio_nao_grava_nada(
        self, cliente, conta, servico, qual, como
    ) -> None:
        antes = await self._foto()
        async with obter_sessionmaker()() as sessao:
            if como == "revogada":
                await servicos.revogar_chave(sessao, servico.id, servico.chave_id, ator="teste")
            else:
                await sessao.execute(
                    update(ChaveDeServico)
                    .where(ChaveDeServico.id == servico.chave_id)
                    .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
                )
            pedido = self._pedir(cliente, servico, conta, qual)
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        resposta = await pedido
        assert resposta.status_code == 401, resposta.text
        assert resposta.json()["detail"] == "credencial inválida"
        assert await self._foto() == antes
        [recusa] = await eventos("servico.recusa")
        assert recusa.ator == servico.prefixo and recusa.detalhe["motivo"] == "401"

    async def test_a_repeticao_da_criacao_tambem_confere_de_novo(
        self, cliente, conta, servico
    ) -> None:
        assert (await self._pedir(cliente, servico, conta, "criar")).status_code == 201
        antes = await self._foto()
        async with obter_sessionmaker()() as sessao:
            await servicos.revogar_chave(sessao, servico.id, servico.chave_id, ator="teste")
            pedido = self._pedir(cliente, servico, conta, "criar")
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        assert (await pedido).status_code == 401 and await self._foto() == antes

    @pytest.mark.parametrize("qual", ["suspender", "emitir", "substituir", "chave", "revogar"])
    async def test_consumidor_que_sai_do_alcance_no_meio_e_404(
        self, cliente, conta, servico, qual
    ) -> None:
        antes = await self._foto()
        async with obter_sessionmaker()() as sessao:
            await servicos.soltar(sessao, servico.id, uuid.UUID(conta["dono"]["id"]), ator="teste")
            pedido = self._pedir(cliente, servico, conta, qual)
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        resposta = await pedido
        assert resposta.status_code == 404, resposta.text
        assert await self._foto() == antes

    async def test_acesso_cortado_pela_plataforma_durante_a_troca(
        self, cliente, conta, servico
    ) -> None:
        async with obter_sessionmaker()() as sessao:
            await tenants.revogar_chaves(sessao, uuid.UUID(conta["tenant"]["id"]), ator="teste")
            pedido = self._pedir(cliente, servico, conta, "chave")
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        resposta = await pedido
        assert resposta.status_code == 409 and resposta.json()["codigo"] == "REVOGACAO_SIMULTANEA"

    async def test_producao_dada_durante_a_troca_nao_se_perde(
        self, cliente, conta, servico
    ) -> None:
        async with obter_sessionmaker()() as sessao:
            dada = await tenants.emitir_chave(
                sessao,
                uuid.UUID(conta["tenant"]["id"]),
                ator="teste",
                dias_validade=None,
                escopos=[*OPERACIONAIS, "producao"],
            )
            pedido = self._pedir(cliente, servico, conta, "chave")
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        resposta = await pedido
        assert resposta.status_code == 409 and resposta.json()["codigo"] == "PRODUCAO_SERIA_PERDIDA"
        assert (await cliente.get("/v1/me", headers={"X-API-Key": dada.chave})).status_code == 200

    @pytest.mark.parametrize("quem_espera", ["servico reativa", "plataforma suspende"])
    async def test_suspensao_da_plataforma_ganha_da_reativacao_simultanea(
        self, cliente, conta, servico, quem_espera
    ) -> None:
        id_ = uuid.UUID(conta["dono"]["id"])
        rota = f"/v1/admin/consumidores/{id_}"
        suspenso = await cliente.patch(rota, json={"status": "suspenso"}, headers=servico.cab)
        assert suspenso.status_code == 200
        do_servico = quem_espera == "servico reativa"
        async with obter_sessionmaker()() as sessao:
            consumidor = await consumidores.travar_consumidor(sessao, id_)
            consumidor.status = "suspenso" if do_servico else "ativo"
            consumidor.suspenso_por = AutorDaSuspensao.PLATAFORMA if do_servico else None
            await sessao.flush()
            pedido = asyncio.create_task(
                cliente.patch(
                    rota,
                    json={"status": "ativo" if do_servico else "suspenso"},
                    headers=servico.cab if do_servico else CAB_ADMIN,
                )
            )
            await ate_esperar_por(sessao, pedido)
            await sessao.commit()
        assert (await pedido).status_code == (409 if do_servico else 200)
        async with obter_sessionmaker()() as sessao:
            final = await sessao.get_one(Consumidor, id_)
            assert (final.status, final.suspenso_por) == ("suspenso", "plataforma")


# ------------------------------------------------------------------------------------------- comando local
def _local(**extra: Any) -> Settings:
    valores = {
        "_env_file": None,
        "environment": "test",
        "database_url": "postgresql+asyncpg://u:s@127.0.0.1:5432/b",
        **extra,
    }
    return Settings(**valores)


class TestComandoLocal:
    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
    @pytest.mark.parametrize("ambiente", ["development", "test"])
    def test_aceita_so_esta_maquina(self, ambiente, host) -> None:
        criar_servico_local.recusar_fora_desta_maquina(
            _local(environment=ambiente, database_url=f"postgresql+asyncpg://u:s@{host}:5432/b")
        )

    @pytest.mark.parametrize(
        ("extra", "motivo"),
        [
            ({**PRODUCAO}, "ENVIRONMENT"),
            ({"environment": "staging"}, "ENVIRONMENT"),
            ({"database_url": "postgresql+asyncpg://u:s@banco.example:5432/b"}, "banco"),
            ({"database_url": "postgresql+asyncpg://u:s@/b"}, "banco"),
            (
                {"database_url": "postgresql+asyncpg://u:s@127.0.0.1/b?host=banco.example"},
                "banco",
            ),
        ],
    )
    def test_recusa_o_resto_sem_opcao_para_contornar(self, extra, motivo, monkeypatch) -> None:
        conf = Settings.model_construct(**{**_local().model_dump(), **extra})
        monkeypatch.setattr(criar_servico_local, "get_settings", lambda: conf)
        with pytest.raises(SystemExit, match=motivo):
            criar_servico_local.main(["--nome", "painel", "--dias-validade", "1"])

    async def test_cria_repete_e_adota(self, cliente, app_teste, contagem, capsys) -> None:
        configurar(app_teste)
        antigo = await criar_consumidor(cliente)
        comando = ["--nome", "painel", "--dias-validade", "30"]

        async def rodar(*extra: str) -> tuple[int, str, str]:
            # O comando tem o laço dele, e a conexão do laço do teste não serve.
            await dispose_engine()
            codigo = await asyncio.to_thread(criar_servico_local.main, [*comando, *extra])
            saida = capsys.readouterr()
            return codigo, saida.out.strip(), saida.err

        codigo, primeira, _ = await rodar()
        assert codigo == 0 and primeira.startswith("nbs_")
        codigo, segunda, _ = await rodar("--adotar", antigo["id"])
        assert codigo == 0 and segunda != primeira
        for chave in (primeira, segunda):
            resposta = await cliente.patch(
                f"/v1/admin/consumidores/{antigo['id']}",
                json={"status": "ativo"},
                headers={"X-Admin-Key": chave},
            )
            assert resposta.status_code == 200, resposta.text
        codigo, saida, erro = await rodar()
        assert codigo == 1 and saida == "" and "nada foi criado" in erro
        assert {e.ator for e in await eventos("servico.chave.emitir")} == {
            "script:criar_servico_local"
        }
