"""Suspensão do consumidor e FK do escopo de RBAC para a hierarquia (ADR 0015, 2ª fatia) — PostgreSQL real.

Decisão (ADR 0015): suspender o consumidor desliga **toda** credencial que age por ele — a credencial `nbc_`, a
chave de cada tenant de que ele é dono, a credencial de vínculo que ele usa em tenant de outro e o token de pessoa
nos tenants dele. Antes a suspensão só alcançava a `nbc_`, e as chaves dos tenants continuavam emitindo. O vinculado
de outro consumidor, num tenant cujo dono foi suspenso, continua: o vínculo foi autorizado pelo tenant, e quem foi
suspenso é o produto dono, não o outro produto nem a empresa.
"""

from __future__ import annotations

import uuid

import pytest
from app.api.deps import consumidor_ativo
from app.db.models import Papel, Usuario, UsuarioPapel
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID, Consumidor, Empresa, Estabelecimento
from app.tenants.service import TenantSuspenso
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from tests.consumidor_comum import (
    ajustar_consumidor,
    criar_consumidor,
    criar_hierarquia,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.test_identidade_api import _vincular, idp, token  # noqa: F401 - `idp` é fixture


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, f"susp-d-{uuid.uuid4().hex[:6]}")
    outro = await criar_consumidor(cliente, f"susp-o-{uuid.uuid4().hex[:6]}")
    tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
    tenant_do_outro = await criar_tenant(cliente, outro, escopos=["leitura", "emissao"])
    vinculo_do_outro = await vincular(cliente, tenant, outro, ["leitura"])
    vinculo_do_dono = await vincular(cliente, tenant_do_outro, dono, ["leitura"])
    yield {
        "dono": dono,
        "outro": outro,
        "tenant": tenant,
        "vinculo_do_outro": vinculo_do_outro,
        "vinculo_do_dono": vinculo_do_dono,
    }
    app_teste.dependency_overrides.clear()


class TestSuspensao:
    async def test_suspender_o_dono_desliga_as_chaves_dele_e_reativar_religa(
        self, cliente, cenario
    ) -> None:
        """Mutação que derruba: autenticar a chave de tenant sem conferir o consumidor que age."""
        await ajustar_consumidor(cliente, cenario["dono"], status="suspenso")

        chave_do_tenant = await cliente.get("/v1/me", headers=cenario["tenant"]["cab"])
        credencial = await cliente.get("/v1/consumidor", headers=cenario["dono"]["cab"])
        vinculo_usado_pelo_dono = await cliente.get(
            "/v1/emissoes", headers=cenario["vinculo_do_dono"]["cab"]
        )
        vinculado_no_tenant_do_dono = await cliente.get(
            "/v1/emissoes", headers=cenario["vinculo_do_outro"]["cab"]
        )

        assert chave_do_tenant.status_code == 403, chave_do_tenant.text
        assert chave_do_tenant.json()["detail"] == "conta suspensa"
        assert credencial.status_code == 401
        assert vinculo_usado_pelo_dono.status_code == 403
        assert vinculado_no_tenant_do_dono.status_code == 200, (
            "o outro produto, vinculado pelo tenant, não é o consumidor suspenso"
        )

        await ajustar_consumidor(cliente, cenario["dono"], status="ativo")
        assert (await cliente.get("/v1/me", headers=cenario["tenant"]["cab"])).status_code == 200
        assert (
            await cliente.get("/v1/consumidor", headers=cenario["dono"]["cab"])
        ).status_code == 200

    async def test_consumidor_inexistente_conta_como_suspenso(self, sessao_db) -> None:
        with pytest.raises(TenantSuspenso):
            await consumidor_ativo(sessao_db, uuid.uuid4())

    async def test_tenant_sempre_tem_consumidor(self, sessao_db) -> None:
        """`tenants.consumidor_id` é `NOT NULL` com o consumidor padrão como `DEFAULT` (0043): tenant legado ou criado
        sem consumidor cai no padrão, e nulo é recusado pelo banco — `consumidor_ativo` nunca recebe `None`."""
        from app.db.models.tenant import Tenant

        sem_consumidor = uuid.uuid4()
        await sessao_db.execute(
            text(
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                "values (:id, :slug, 'Legado', 'leg0001', :hash)"
            ),
            {"id": sem_consumidor, "slug": f"legado-{sem_consumidor.hex[:8]}", "hash": "h-legado"},
        )
        await sessao_db.commit()
        legado = await sessao_db.get(Tenant, sem_consumidor)
        assert legado is not None and legado.consumidor_id == CONSUMIDOR_PADRAO_ID

        with pytest.raises(IntegrityError):
            await sessao_db.execute(
                text(
                    "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash, consumidor_id) "
                    "values (:id, 'nulo', 'Nulo', 'nul0001', 'h-nulo', null)"
                ),
                {"id": uuid.uuid4()},
            )
        await sessao_db.rollback()

    async def test_token_de_pessoa_no_tenant_do_consumidor_suspenso_e_recusado(
        self,
        cliente,
        sessao_db,
        tenant_pronto,
        idp,  # noqa: F811 - fixture importada
    ) -> None:
        from app.db.models.tenant import Tenant

        tenant = await sessao_db.scalar(
            select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
        )
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR")
        cabecalho = {"Authorization": f"Bearer {token(str(tenant.id))}"}
        assert (await cliente.get("/v1/eu", headers=cabecalho)).status_code == 200

        padrao = await sessao_db.get(Consumidor, CONSUMIDOR_PADRAO_ID)
        padrao.status = "suspenso"
        await sessao_db.commit()
        recusado = await cliente.get("/v1/eu", headers=cabecalho)

        assert recusado.status_code == 403
        assert recusado.json()["detail"] == "conta suspensa"


class TestEscopoDeRbacNaHierarquia:
    async def test_papel_so_aponta_para_empresa_e_estabelecimento_que_existem(
        self, cliente, sessao_db, cenario
    ) -> None:
        """FK da 0045: escopo de RBAC com empresa inventada é recusado pelo banco; apagar a empresa apaga o papel
        restrito a ela (nunca o transforma em papel de tenant inteiro)."""
        hierarquia = await criar_hierarquia(cliente, cenario["dono"], cenario["tenant"])
        tenant_id = uuid.UUID(cenario["tenant"]["id"])
        usuario = Usuario(tenant_id=tenant_id, provedor="idp", sujeito="u-1", nome="U")
        papel = Papel(nome="FISCAL_OPERATOR", sistema=True)
        sessao_db.add_all([usuario, papel])
        await sessao_db.flush()
        usuario_id, papel_id = usuario.id, papel.id
        empresa_id = uuid.UUID(hierarquia["empresa_id"])
        estabelecimento_id = uuid.UUID(hierarquia["estabelecimento_id"])
        await sessao_db.commit()

        for campo in ("empresa_id", "estabelecimento_id"):
            with pytest.raises(IntegrityError):
                async with sessao_db.begin_nested():
                    sessao_db.add(
                        UsuarioPapel(
                            usuario_id=usuario_id, papel_id=papel_id, **{campo: uuid.uuid4()}
                        )
                    )
                    await sessao_db.flush()
        await sessao_db.rollback()

        sessao_db.add(
            UsuarioPapel(
                usuario_id=usuario_id,
                papel_id=papel_id,
                empresa_id=empresa_id,
                estabelecimento_id=estabelecimento_id,
            )
        )
        await sessao_db.commit()

        await sessao_db.delete(await sessao_db.get(Estabelecimento, estabelecimento_id))
        await sessao_db.delete(await sessao_db.get(Empresa, empresa_id))
        await sessao_db.commit()

        sessao_db.expire_all()
        restantes = (
            await sessao_db.scalars(
                select(UsuarioPapel).where(UsuarioPapel.usuario_id == usuario_id)
            )
        ).all()
        assert restantes == [], "papel restrito à empresa apagada não pode sobrar com escopo nulo"

    async def test_papel_nao_aponta_para_empresa_nem_estabelecimento_de_outro_tenant(
        self, cliente, sessao_db, cenario
    ) -> None:
        """FK composta com o tenant (0045): o papel de um usuário do tenant A com escopo numa empresa ou estabelecimento
        que **existe**, mas é do tenant B, é recusado pelo banco; e o tenant do vínculo é sempre o do usuário.
        Mutação que derruba: FK simples `empresa_id → empresas(id)` (a versão anterior)."""
        tenant_b = await criar_tenant(cliente, cenario["outro"])
        hierarquia_b = await criar_hierarquia(cliente, cenario["outro"], tenant_b)
        hierarquia_a = await criar_hierarquia(cliente, cenario["dono"], cenario["tenant"])
        tenant_a = uuid.UUID(cenario["tenant"]["id"])
        usuario = Usuario(tenant_id=tenant_a, provedor="idp", sujeito="u-cruzado", nome="U")
        papel = Papel(nome="PAPEL_ESCOPO_CRUZADO", sistema=True)
        sessao_db.add_all([usuario, papel])
        await sessao_db.commit()
        usuario_id, papel_id = usuario.id, papel.id

        for escopo in (
            {"empresa_id": uuid.UUID(hierarquia_b["empresa_id"])},
            {"estabelecimento_id": uuid.UUID(hierarquia_b["estabelecimento_id"])},
            # Tenant informado à mão diferente do do usuário: a FK `(usuario_id, tenant_id)` recusa.
            {
                "tenant_id": uuid.UUID(tenant_b["id"]),
                "empresa_id": uuid.UUID(hierarquia_b["empresa_id"]),
            },
        ):
            with pytest.raises(IntegrityError):
                async with sessao_db.begin_nested():
                    sessao_db.add(UsuarioPapel(usuario_id=usuario_id, papel_id=papel_id, **escopo))
                    await sessao_db.flush()
        await sessao_db.rollback()

        sessao_db.add(
            UsuarioPapel(
                usuario_id=usuario_id,
                papel_id=papel_id,
                empresa_id=uuid.UUID(hierarquia_a["empresa_id"]),
                estabelecimento_id=uuid.UUID(hierarquia_a["estabelecimento_id"]),
            )
        )
        await sessao_db.commit()
        sessao_db.expire_all()
        aceito = await sessao_db.scalar(
            select(UsuarioPapel).where(UsuarioPapel.usuario_id == usuario_id)
        )
        assert aceito is not None and aceito.tenant_id == tenant_a, (
            "sem tenant informado, o vínculo recebe o tenant do usuário (gatilho)"
        )
