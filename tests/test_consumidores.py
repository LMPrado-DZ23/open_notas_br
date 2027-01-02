"""Multiconsumidor (ADR 0015): consumidor, credenciais e escopos, hierarquia navegável, uso e auditoria.

Células da matriz que este módulo sustenta (junto com os de vínculo e isolamento):

- "hierarquia consumidor → tenant → empresa → estabelecimento": consumidor cria tenant e a hierarquia dele e a
  percorre por rota, até o estabelecimento;
- "credenciais e escopos por consumidor": chave guardada só como hash, escopo exigido por rota, rotação, revogação,
  expiração e suspensão;
- "migração expand-contract compatível com /v1": o tenant criado pelo `POST /v1/tenants` de sempre pertence ao
  consumidor padrão da migration 0043 e continua operando com a chave de sempre;
- "auditoria e relatório de uso por consumidor".

Tudo por HTTP, contra PostgreSQL real.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import (
    CONSUMIDOR_PADRAO_ID,
    Consumidor,
    CredencialConsumidor,
    Estabelecimento,
    UsoConsumidor,
)
from app.db.models.tenant import Tenant
from sqlalchemy import select, update

from tests.consumidor_comum import (
    CAB_ADMIN,
    CNPJ_FILIAL,
    CNPJ_MATRIZ,
    criar_consumidor,
    criar_hierarquia,
    criar_tenant,
    ligar_admin,
)


@pytest.fixture
def admin(app_teste):
    ligar_admin(app_teste)
    yield
    app_teste.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Consumidor e credenciais
# ---------------------------------------------------------------------------


class TestPlataforma:
    async def test_cria_consumidor_com_chave_so_em_hash(self, cliente, admin, sessao_db) -> None:
        consumidor = await criar_consumidor(cliente, "brizu")

        assert consumidor["chave"].startswith("nbc_")
        credencial = (
            await sessao_db.execute(
                select(CredencialConsumidor).where(
                    CredencialConsumidor.consumidor_id == consumidor["id"]
                )
            )
        ).scalar_one()
        assert credencial.chave_hash == hashlib.sha256(consumidor["chave"].encode()).hexdigest()
        assert consumidor["chave"] not in repr(
            [getattr(credencial, c.key) for c in CredencialConsumidor.__table__.columns]
        )
        assert sorted(credencial.escopos) == [
            "credenciais",
            "leitura",
            "tenants",
            "vinculos",
            "webhooks",
        ]
        evento = (
            await sessao_db.execute(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "consumidor.criar")
            )
        ).scalar_one()
        assert str(evento.consumidor_id) == consumidor["id"]
        assert evento.ator == "admin"

    async def test_rota_de_plataforma_desligada_responde_404(self, cliente) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores", json={"slug": "x-y", "nome": "XY"}, headers=CAB_ADMIN
        )
        assert resposta.status_code == 404

    async def test_chave_de_admin_errada_responde_401(self, cliente, admin) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores",
            json={"slug": "x-y", "nome": "XY"},
            headers={"X-Admin-Key": "errada"},
        )
        assert resposta.status_code == 401

    async def test_slug_repetido_e_conflito(self, cliente, admin) -> None:
        await criar_consumidor(cliente, "repetido")
        resposta = await cliente.post(
            "/v1/admin/consumidores", json={"slug": "repetido", "nome": "Outro"}, headers=CAB_ADMIN
        )
        assert resposta.status_code == 409

    async def test_slug_invalido_e_422(self, cliente, admin) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores", json={"slug": "-Ruim-", "nome": "Ruim"}, headers=CAB_ADMIN
        )
        assert resposta.status_code == 422

    async def test_credencial_para_o_consumidor_padrao_alcanca_os_tenants_do_v1(
        self, cliente, admin, sessao_db
    ) -> None:
        """Expand-contract: o tenant do `POST /v1/tenants` de sempre é do consumidor padrão, sem rota nova."""
        legado = await cliente.post("/v1/tenants", json={"slug": "legado", "nome": "Legado LTDA"})
        assert legado.status_code == 201, legado.text
        assert set(legado.json()) == {
            "id",
            "slug",
            "nome",
            "status",
            "email_contato",
            "api_key_prefix",
            "webhook_url",
            "created_at",
            "api_key",
            "webhook_secret",
        }, "o contrato do POST /v1/tenants mudou"
        assert (
            await cliente.get("/v1/me", headers={"X-API-Key": legado.json()["api_key"]})
        ).status_code == 200

        tenant = (
            await sessao_db.execute(select(Tenant).where(Tenant.slug == "legado"))
        ).scalar_one()
        assert tenant.consumidor_id == CONSUMIDOR_PADRAO_ID

        emitida = await cliente.post(
            f"/v1/admin/consumidores/{CONSUMIDOR_PADRAO_ID}/credenciais",
            json={"nome": "operacao", "escopos": ["leitura"]},
            headers=CAB_ADMIN,
        )
        assert emitida.status_code == 201, emitida.text
        cab = {"X-API-Key": emitida.json()["chave"]}
        tenants = (await cliente.get("/v1/consumidor/tenants", headers=cab)).json()
        assert [(t["slug"], t["relacao"]) for t in tenants] == [("legado", "dono")]

    async def test_credencial_de_plataforma_para_consumidor_inexistente_e_404(
        self, cliente, admin
    ) -> None:
        resposta = await cliente.post(
            "/v1/admin/consumidores/00000000-0000-4000-8000-0000000000ff/credenciais",
            json={"nome": "x", "escopos": []},
            headers=CAB_ADMIN,
        )
        assert resposta.status_code == 404


class TestCredenciais:
    async def test_consumidor_se_ve(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente, "dz23-core")
        resposta = await cliente.get("/v1/consumidor", headers=consumidor["cab"])
        assert resposta.status_code == 200
        assert resposta.json()["slug"] == "dz23-core"
        assert resposta.json()["status"] == "ativo"

    async def test_emite_lista_e_revoga(self, cliente, admin, sessao_db) -> None:
        consumidor = await criar_consumidor(cliente)
        emitida = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "leitura", "escopos": ["leitura"], "dias_validade": 30},
            headers=consumidor["cab"],
        )
        assert emitida.status_code == 201, emitida.text
        nova = emitida.json()
        assert nova["chave"].startswith("nbc_") and nova["expira_em"] is not None

        listadas = (
            await cliente.get("/v1/consumidor/credenciais", headers=consumidor["cab"])
        ).json()
        assert [c["nome"] for c in listadas] == ["inicial", "leitura"]
        assert all("chave" not in c and "chave_hash" not in c for c in listadas)

        cab_nova = {"X-API-Key": nova["chave"]}
        assert (await cliente.get("/v1/consumidor", headers=cab_nova)).status_code == 200
        revogada = await cliente.delete(
            f"/v1/consumidor/credenciais/{nova['id']}", headers=consumidor["cab"]
        )
        assert revogada.status_code == 200
        assert revogada.json()["revogada_em"] is not None
        assert (await cliente.get("/v1/consumidor", headers=cab_nova)).status_code == 401
        # Revogar de novo não falha nem "desrevoga".
        de_novo = await cliente.delete(
            f"/v1/consumidor/credenciais/{nova['id']}", headers=consumidor["cab"]
        )
        assert de_novo.json()["revogada_em"] == revogada.json()["revogada_em"]

        acoes = (
            await sessao_db.execute(
                select(AuditoriaEvento.acao, AuditoriaEvento.consumidor_id).where(
                    AuditoriaEvento.recurso_tipo == "credencial_consumidor"
                )
            )
        ).all()
        assert {a for a, _ in acoes} == {
            "consumidor.credencial.emitir",
            "consumidor.credencial.revogar",
        }
        assert {str(c) for _, c in acoes} == {consumidor["id"]}

    async def test_escopo_e_exigido_por_rota(self, cliente, admin) -> None:
        so_leitura = await criar_consumidor(cliente, escopos=["leitura"])
        criar = await cliente.post(
            "/v1/consumidor/tenants",
            json={"slug": "nao-pode", "nome": "Não pode"},
            headers=so_leitura["cab"],
        )
        assert criar.status_code == 403
        assert criar.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert criar.json()["escopo_exigido"] == "tenants"
        assert (
            await cliente.get("/v1/consumidor/credenciais", headers=so_leitura["cab"])
        ).status_code == 403
        assert (
            await cliente.get("/v1/consumidor/tenants", headers=so_leitura["cab"])
        ).status_code == 200

    async def test_credencial_nova_so_recebe_escopos_que_a_emissora_tem(
        self, cliente, admin, sessao_db
    ) -> None:
        consumidor = await criar_consumidor(cliente, escopos=["credenciais", "leitura"])
        cab = consumidor["cab"]

        subconjunto = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "so-leitura", "escopos": ["leitura"]},
            headers=cab,
        )
        assert subconjunto.status_code == 201, subconjunto.text
        iguais = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "iguais", "escopos": ["credenciais", "leitura"]},
            headers=cab,
        )
        assert iguais.status_code == 201

        antes = (
            (
                await sessao_db.execute(
                    select(CredencialConsumidor.id).where(
                        CredencialConsumidor.consumidor_id == consumidor["id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        escalada = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "escalada", "escopos": ["leitura", "tenants", "vinculos"]},
            headers=cab,
        )
        assert escalada.status_code == 403, escalada.text
        assert escalada.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert escalada.json()["escopos_a_mais"] == ["tenants", "vinculos"]
        sessao_db.expire_all()
        depois = (
            (
                await sessao_db.execute(
                    select(CredencialConsumidor.id).where(
                        CredencialConsumidor.consumidor_id == consumidor["id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(depois) == sorted(antes), "pedido recusado não pode criar credencial"

        ampliada = await cliente.post(
            f"/v1/admin/consumidores/{consumidor['id']}/credenciais",
            json={"nome": "ampliada", "escopos": ["leitura", "tenants", "vinculos"]},
            headers=CAB_ADMIN,
        )
        assert ampliada.status_code == 201, ampliada.text
        cab_ampla = {"X-API-Key": ampliada.json()["chave"]}
        criado = await cliente.post(
            "/v1/consumidor/tenants",
            json={"slug": "pela-ampliada", "nome": "Ampliada"},
            headers=cab_ampla,
        )
        assert criado.status_code == 201

    async def test_lista_vazia_de_escopos_nega_tudo(self, cliente, admin) -> None:
        nenhum = await criar_consumidor(cliente, escopos=[])
        assert (await cliente.get("/v1/consumidor", headers=nenhum["cab"])).status_code == 403

    @pytest.mark.parametrize(
        "cabecalho",
        [
            {},
            {"X-API-Key": "nbc_" + "x" * 40},
            {"X-API-Key": "nbc_curta"},
            {"X-API-Key": "nb_" + "y" * 40},
        ],
        ids=["ausente", "desconhecida", "curta", "chave-de-tenant"],
    )
    async def test_credencial_invalida_e_401(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/consumidor", headers=cabecalho)
        assert resposta.status_code == 401

    async def test_chave_de_tenant_nao_abre_rota_de_consumidor(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        assert (await cliente.get("/v1/consumidor", headers=tenant["cab"])).status_code == 401

    async def test_chave_de_consumidor_nao_abre_rota_de_tenant(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        assert (await cliente.get("/v1/me", headers=consumidor["cab"])).status_code == 401

    async def test_expirada_e_401(self, cliente, admin, sessao_db) -> None:
        consumidor = await criar_consumidor(cliente)
        await sessao_db.execute(
            update(CredencialConsumidor)
            .where(CredencialConsumidor.id == consumidor["credencial_id"])
            .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        assert (await cliente.get("/v1/consumidor", headers=consumidor["cab"])).status_code == 401

    async def test_revogada_no_banco_sem_troca_de_hash_e_401(
        self, cliente, admin, sessao_db
    ) -> None:
        """A revogação pela rota troca o hash; a marca `revogada_em` sozinha (carga manual, incidente) também
        tem de bastar."""
        consumidor = await criar_consumidor(cliente)
        await sessao_db.execute(
            update(CredencialConsumidor)
            .where(CredencialConsumidor.id == consumidor["credencial_id"])
            .values(revogada_em=datetime.now(UTC))
        )
        await sessao_db.commit()
        assert (await cliente.get("/v1/consumidor", headers=consumidor["cab"])).status_code == 401

    async def test_consumidor_suspenso_e_401(self, cliente, admin, sessao_db) -> None:
        consumidor = await criar_consumidor(cliente)
        await sessao_db.execute(
            update(Consumidor).where(Consumidor.id == consumidor["id"]).values(status="suspenso")
        )
        await sessao_db.commit()
        assert (await cliente.get("/v1/consumidor", headers=consumidor["cab"])).status_code == 401

    async def test_motivo_da_recusa_vai_para_o_log_e_a_chave_nao(
        self, cliente, admin, caplog
    ) -> None:
        consumidor = await criar_consumidor(cliente)
        chave_falsa = "nbc_" + "z" * 40
        with caplog.at_level("WARNING"):
            await cliente.get("/v1/consumidor", headers={"X-API-Key": chave_falsa})
            await cliente.get("/v1/consumidor", headers=consumidor["cab"])
        texto = caplog.text
        assert "credencial_consumidor_recusada motivo=desconhecida" in texto
        assert chave_falsa not in texto and consumidor["chave"] not in texto


# ---------------------------------------------------------------------------
# Hierarquia
# ---------------------------------------------------------------------------


class TestHierarquia:
    async def test_consumidor_navega_ate_o_estabelecimento(self, cliente, admin, sessao_db) -> None:
        consumidor = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        assert (await cliente.get("/v1/me", headers=tenant["cab"])).json()["id"] == tenant["id"]
        assert (
            await sessao_db.execute(select(Tenant.consumidor_id).where(Tenant.id == tenant["id"]))
        ).scalar_one().hex == consumidor["id"].replace("-", "")

        ids = await criar_hierarquia(cliente, consumidor, tenant)
        cab = consumidor["cab"]
        base = f"/v1/consumidor/tenants/{tenant['id']}"

        assert (await cliente.get(base, headers=cab)).json()["relacao"] == "dono"
        [tenant_listado] = (await cliente.get("/v1/consumidor/tenants", headers=cab)).json()
        assert tenant_listado["id"] == tenant["id"] and "api_key_prefix" not in tenant_listado

        empresas = (await cliente.get(f"{base}/empresas", headers=cab)).json()
        assert [(e["id"], e["cnpj_raiz"]) for e in empresas] == [(ids["empresa_id"], "11222333")]
        empresa = (await cliente.get(f"{base}/empresas/{ids['empresa_id']}", headers=cab)).json()
        assert empresa["tenant_id"] == tenant["id"]

        filial = await cliente.post(
            f"{base}/empresas/{ids['empresa_id']}/estabelecimentos",
            json={"cnpj": "11.222.333/0002-62", "uf": None},
            headers=cab,
        )
        assert filial.status_code == 201, filial.text
        assert filial.json()["cnpj"] == CNPJ_FILIAL and filial.json()["uf"] is None

        estabelecimentos = (
            await cliente.get(f"{base}/empresas/{ids['empresa_id']}/estabelecimentos", headers=cab)
        ).json()
        assert [e["cnpj"] for e in estabelecimentos] == [CNPJ_MATRIZ, CNPJ_FILIAL]
        matriz = (
            await cliente.get(
                f"{base}/empresas/{ids['empresa_id']}/estabelecimentos/{ids['estabelecimento_id']}",
                headers=cab,
            )
        ).json()
        assert (matriz["cnpj"], matriz["uf"], matriz["empresa_id"]) == (
            CNPJ_MATRIZ,
            "GO",
            ids["empresa_id"],
        )
        linhas = (
            (
                await sessao_db.execute(
                    select(Estabelecimento.tenant_id).where(
                        Estabelecimento.empresa_id == ids["empresa_id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {str(t) for t in linhas} == {tenant["id"]}

        acoes = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento.acao).where(
                        AuditoriaEvento.consumidor_id == consumidor["id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {"tenant.criar", "empresa.criar", "estabelecimento.criar"} <= set(acoes)

    async def test_conflitos_e_validacoes(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        ids = await criar_hierarquia(cliente, consumidor, tenant)
        cab = consumidor["cab"]
        base = f"/v1/consumidor/tenants/{tenant['id']}/empresas"
        estabs = f"{base}/{ids['empresa_id']}/estabelecimentos"

        mesma_raiz = await cliente.post(
            base, json={"cnpj_raiz": "11222333", "nome": "De novo"}, headers=cab
        )
        assert mesma_raiz.status_code == 409
        mesmo_cnpj = await cliente.post(estabs, json={"cnpj": CNPJ_MATRIZ}, headers=cab)
        assert mesmo_cnpj.status_code == 409
        outra_raiz = await cliente.post(estabs, json={"cnpj": "11444777000161"}, headers=cab)
        assert outra_raiz.status_code == 409, outra_raiz.text
        assert (
            await cliente.post(estabs, json={"cnpj": "11222333000100"}, headers=cab)
        ).status_code == 422
        assert (
            await cliente.post(estabs, json={"cnpj": CNPJ_FILIAL, "uf": "XX"}, headers=cab)
        ).status_code == 422
        assert (
            await cliente.post(base, json={"cnpj_raiz": "1122-333", "nome": "Raiz"}, headers=cab)
        ).status_code == 422
        # Raiz alfanumérica (julho/2026) é aceita e normalizada para caixa alta.
        alfa = await cliente.post(base, json={"cnpj_raiz": "12abc345", "nome": "Alfa"}, headers=cab)
        assert alfa.status_code == 201 and alfa.json()["cnpj_raiz"] == "12ABC345"

        slug_repetido = await cliente.post(
            "/v1/consumidor/tenants", json={"slug": tenant["slug"], "nome": "Repetido"}, headers=cab
        )
        assert slug_repetido.status_code == 409

    async def test_slug_e_unico_dentro_do_consumidor(self, cliente, admin) -> None:
        """O nome é do dono da empresa: cada consumidor tem os seus."""
        do_primeiro = await criar_tenant(cliente, await criar_consumidor(cliente))
        segundo = await criar_consumidor(cliente)
        respostas = [
            await cliente.post(
                "/v1/consumidor/tenants",
                json={"slug": slug, "nome": "Empresa"},
                headers=segundo["cab"],
            )
            for slug in (do_primeiro["slug"], f"livre-{uuid.uuid4().hex[:8]}")
        ]
        assert [r.status_code for r in respostas] == [201, 201], respostas[0].text
        assert respostas[0].json().keys() == respostas[1].json().keys()
        assert respostas[0].json()["slug"] == do_primeiro["slug"]
        lista = await cliente.get(
            "/v1/consumidor/tenants", params={"slug": do_primeiro["slug"]}, headers=segundo["cab"]
        )
        assert do_primeiro["id"] not in lista.text and respostas[0].json()["id"] in lista.text

    async def test_recurso_inexistente_e_404(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        ids = await criar_hierarquia(cliente, consumidor, tenant)
        cab = consumidor["cab"]
        nada = "00000000-0000-4000-8000-00000000abcd"
        base = f"/v1/consumidor/tenants/{tenant['id']}/empresas"
        for caminho in (
            f"/v1/consumidor/tenants/{nada}",
            f"{base}/{nada}",
            f"{base}/{nada}/estabelecimentos",
            f"{base}/{ids['empresa_id']}/estabelecimentos/{nada}",
        ):
            assert (await cliente.get(caminho, headers=cab)).status_code == 404, caminho
        assert (
            await cliente.delete(f"/v1/consumidor/credenciais/{nada}", headers=cab)
        ).status_code == 404


# ---------------------------------------------------------------------------
# Uso e auditoria
# ---------------------------------------------------------------------------


class TestUsoEAuditoria:
    async def test_relatorio_conta_requisicoes_por_tenant_e_operacao(
        self, cliente, admin, sessao_db
    ) -> None:
        consumidor = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        for _ in range(3):
            assert (await cliente.get("/v1/me", headers=tenant["cab"])).status_code == 200
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "5200258",
                "uf": "GO",
            },
            headers=tenant["cab"],
        )

        relatorio = (await cliente.get("/v1/consumidor/uso", headers=consumidor["cab"])).json()
        hoje = datetime.now(UTC).date()
        assert relatorio["consumidor_id"] == consumidor["id"]
        assert relatorio["fim"] == hoje.isoformat()
        assert relatorio["inicio"] == (hoje - timedelta(days=30)).isoformat()
        por_tenant = {(i["tenant_id"], i["operacao"]): i["total"] for i in relatorio["itens"]}
        assert por_tenant[(tenant["id"], "leitura")] == 3
        assert por_tenant[(tenant["id"], "escrita")] == 1
        # As rotas do próprio consumidor (criar tenant e este GET) entram com tenant nulo.
        assert por_tenant[(None, "escrita")] == 1
        assert por_tenant[(None, "leitura")] == 1
        assert relatorio["total_leitura"] == 4 and relatorio["total_escrita"] == 2

        linhas = (
            (
                await sessao_db.execute(
                    select(UsoConsumidor).where(UsoConsumidor.consumidor_id == consumidor["id"])
                )
            )
            .scalars()
            .all()
        )
        assert len(linhas) == 4, "o ON CONFLICT tem de somar na mesma linha, não criar outra"

    async def test_periodo_explicito_e_invalido(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        cab = consumidor["cab"]
        passado = await cliente.get(
            "/v1/consumidor/uso", params={"inicio": "2020-01-01", "fim": "2020-01-31"}, headers=cab
        )
        assert passado.status_code == 200 and passado.json()["itens"] == []
        invertido = await cliente.get(
            "/v1/consumidor/uso", params={"inicio": "2026-02-01", "fim": "2026-01-01"}, headers=cab
        )
        assert invertido.status_code == 422
        assert invertido.json()["codigo"] == "PEDIDO_INVALIDO"
        longo = await cliente.get(
            "/v1/consumidor/uso", params={"inicio": "2024-01-01", "fim": "2025-01-01"}, headers=cab
        )
        assert longo.status_code == 422
        um_ano = await cliente.get(
            "/v1/consumidor/uso",
            params={"inicio": date(2025, 1, 1).isoformat(), "fim": date(2025, 12, 31).isoformat()},
            headers=cab,
        )
        assert um_ano.status_code == 200

    async def test_auditoria_traz_so_as_acoes_do_consumidor(self, cliente, admin) -> None:
        consumidor = await criar_consumidor(cliente)
        outro = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, consumidor)
        await criar_tenant(cliente, outro)

        eventos = (
            await cliente.get(
                "/v1/consumidor/auditoria", params={"limite": 10}, headers=consumidor["cab"]
            )
        ).json()
        assert [(e["acao"], e["tenant_id"]) for e in eventos] == [
            ("tenant.criar", tenant["id"]),
            ("consumidor.criar", None),
        ]
        assert eventos[0]["ator"].startswith("nbc_")
