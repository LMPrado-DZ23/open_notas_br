"""Rotas de frete e cofre de token do Melhor Envio.

O que se verifica aqui é o que quebra em produção: `state` forjado, token vencido,
token de outro tenant (o `aad` do cofre) e autorização ausente.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from app.core.config import Settings, get_settings
from app.db.models.tenant import Tenant
from app.frete import service as frete_service
from sqlalchemy import update

from tests.consumidor_comum import criar_tenant
from tests.nfe_comum import tenant_com_escopo
from tests.servico_comum import consumidor_do, fixture_contagem, novo_servico  # noqa: F401

CONF = Settings(
    environment="test",
    melhor_envio_client_id="9001778",
    melhor_envio_client_secret="segredo",
    melhor_envio_redirect_uri="http://127.0.0.1:8081/v1/fretes/oauth/callback",
    melhor_envio_sandbox=True,
)


class TestEstado:
    def test_ida_e_volta(self) -> None:
        tenant = uuid.uuid4()
        estado = frete_service.gerar_estado(tenant, CONF)
        assert frete_service.ler_estado(estado, CONF) == tenant

    def test_state_forjado_recusado(self) -> None:
        tenant = uuid.uuid4()
        estado = frete_service.gerar_estado(tenant, CONF)
        partes = estado.split(".")
        partes[0] = str(uuid.uuid4())  # troca o tenant, mantém a assinatura
        with pytest.raises(frete_service.EstadoInvalido, match="assinatura"):
            frete_service.ler_estado(".".join(partes), CONF)

    def test_state_de_outra_chave_recusado(self) -> None:
        tenant = uuid.uuid4()
        estado = frete_service.gerar_estado(tenant, CONF)
        import base64

        outra = Settings(
            environment="test",
            master_encryption_key=base64.b64encode(b"z" * 32).decode(),
        )
        with pytest.raises(frete_service.EstadoInvalido):
            frete_service.ler_estado(estado, outra)

    def test_state_expirado_recusado(self) -> None:
        tenant = uuid.uuid4()
        payload = f"{tenant}.{int(time.time()) - frete_service.VALIDADE_ESTADO - 10}.s"
        estado = f"{payload}.{frete_service._assinar(payload, CONF)}"
        with pytest.raises(frete_service.EstadoInvalido, match="expirado"):
            frete_service.ler_estado(estado, CONF)

    def test_state_malformado(self) -> None:
        with pytest.raises(frete_service.EstadoInvalido, match="malformado"):
            frete_service.ler_estado("abc", CONF)

    def test_state_vazio(self) -> None:
        with pytest.raises(frete_service.EstadoInvalido):
            frete_service.ler_estado("", CONF)


@pytest.fixture
async def tenant_db(sessao_db):
    """Tenant real: a credencial tem FK para tenants, então UUID solto não serve."""
    from app.db.models.tenant import Tenant

    t = Tenant(
        slug=f"frete-{uuid.uuid4().hex[:8]}",
        nome="Frete LTDA",
        api_key_prefix=uuid.uuid4().hex[:8],
        api_key_hash=uuid.uuid4().hex,
    )
    sessao_db.add(t)
    await sessao_db.flush()
    return t.id


class TestPedidoDeAutorizacao:
    """O `state` vale uma vez, para a empresa e a chave que o pediram, e só o último pedido vale."""

    @pytest.fixture(autouse=True)
    def provedor(self, app_teste, monkeypatch) -> list[str]:
        app_teste.dependency_overrides[get_settings] = lambda: CONF
        trocados: list[str] = []

        def trocar(code: str, *_: object) -> frete_service.TokenOAuth:
            trocados.append(code)
            return frete_service.TokenOAuth("acesso", "renovacao", None, "shipping-calculate")

        monkeypatch.setattr(frete_service, "trocar_codigo_por_token", trocar)
        return trocados

    async def pedir(self, cliente, tenant: dict) -> str:
        resposta = await cliente.get("/v1/fretes/oauth/iniciar", headers=tenant["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        return parse_qs(urlsplit(resposta.json()["url"]).query)["state"][0]

    async def retornar(self, cliente, state: str, code: str = "codigo") -> int:
        parametros = {"code": code, "state": state}
        return (await cliente.get("/v1/fretes/oauth/callback", params=parametros)).status_code

    async def autorizado(self, cliente, tenant: dict) -> bool:
        resposta = await cliente.get("/v1/fretes/status", headers=tenant["cabecalho"])
        return resposta.json()["autorizado"]

    async def test_o_pedido_e_de_uso_unico(self, cliente, provedor) -> None:
        tenant, outro = await tenant_com_escopo(cliente), await tenant_com_escopo(cliente)
        state = await self.pedir(cliente, tenant)
        assert await self.retornar(cliente, state, "primeiro") == 200
        assert await self.retornar(cliente, state, "segundo") == 400
        assert provedor == ["primeiro"]
        assert await self.autorizado(cliente, tenant)
        assert not await self.autorizado(cliente, outro)

    async def test_retornos_simultaneos_so_um_vale(self, cliente, provedor) -> None:
        state = await self.pedir(cliente, await tenant_com_escopo(cliente))
        respostas = await asyncio.gather(*(self.retornar(cliente, state, c) for c in "abc"))
        assert sorted(respostas) == [200, 400, 400]
        assert len(provedor) == 1

    async def test_pedido_novo_encerra_o_anterior(self, cliente, provedor, monkeypatch) -> None:
        """Também no mesmo segundo: o relógio fica parado entre os dois."""
        agora = time.time()
        monkeypatch.setattr(frete_service.time, "time", lambda: agora)
        tenant = await tenant_com_escopo(cliente)
        antigo = await self.pedir(cliente, tenant)
        novo = await self.pedir(cliente, tenant)
        assert await self.retornar(cliente, antigo) == 400
        assert await self.retornar(cliente, novo) == 200

    async def test_state_assinado_sem_pedido_gravado_nao_vale(self, cliente, provedor) -> None:
        tenant = await tenant_com_escopo(cliente)
        assert (
            await self.retornar(
                cliente, frete_service.gerar_estado(uuid.UUID(tenant["tenant"]["id"]), CONF)
            )
            == 400
        )
        assert provedor == []

    async def test_chave_trocada_encerra_o_pedido(self, cliente, provedor) -> None:
        tenant = await tenant_com_escopo(cliente)
        state = await self.pedir(cliente, tenant)
        troca = await cliente.post("/v1/me/rotacionar-chave", json={}, headers=tenant["cabecalho"])
        assert troca.status_code == 200, troca.text
        assert await self.retornar(cliente, state) == 400
        nova = {"cabecalho": {"X-API-Key": troca.json()["api_key"]}}
        assert not await self.autorizado(cliente, nova)

    @pytest.mark.parametrize("acao", ["chave", "revogar-chave"])
    async def test_chave_trocada_ou_cortada_pelo_servico_encerra_o_pedido(
        self, cliente, app_teste, provedor, contagem, acao
    ) -> None:
        conf = CONF.model_copy(update={"admin_habilitado": True})
        app_teste.dependency_overrides[get_settings] = lambda: conf
        servico = await novo_servico()
        empresa = await criar_tenant(cliente, await consumidor_do(cliente, servico))
        state = await self.pedir(cliente, {"cabecalho": empresa["cab"]})
        feito = await cliente.post(
            f"/v1/admin/tenants/{empresa['id']}/{acao}",
            json={"escopos": ["leitura"], "dias_validade": None},
            headers=servico.cab,
        )
        assert feito.is_success, feito.text
        assert await self.retornar(cliente, state) == 400

    async def test_chave_vencida_encerra_o_pedido(self, cliente, sessao_db, provedor) -> None:
        tenant = await tenant_com_escopo(cliente)
        state = await self.pedir(cliente, tenant)
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == uuid.UUID(tenant["tenant"]["id"]))
            .values(api_key_expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        assert await self.retornar(cliente, state) == 400


class TestCofreDoToken:
    async def test_token_selado_nao_fica_em_claro(self, sessao_db, tenant_db) -> None:
        from app.db.models.frete import FreteCredencial
        from app.frete.oauth import TokenOAuth

        tenant = tenant_db
        token = TokenOAuth(
            access_token="TOKEN-SUPER-SECRETO",
            refresh_token="REFRESH-SECRETO",
            expira_em=datetime.now(UTC) + timedelta(days=30),
        )
        credencial = await frete_service.salvar(
            sessao_db, tenant, token, sandbox=True, settings=CONF
        )
        assert b"TOKEN-SUPER-SECRETO" not in credencial.access_token_selado
        assert b"REFRESH-SECRETO" not in (credencial.refresh_token_selado or b"")
        assert isinstance(credencial, FreteCredencial)

    async def test_blob_de_outro_tenant_nao_abre(self, sessao_db, tenant_db) -> None:
        from app.core.crypto import Cofre, aad_do_tenant
        from app.frete.oauth import TokenOAuth

        tenant = tenant_db
        token = TokenOAuth(access_token="abc", refresh_token="def", expira_em=datetime.now(UTC))
        credencial = await frete_service.salvar(
            sessao_db, tenant, token, sandbox=True, settings=CONF
        )
        cofre = Cofre(CONF.master_key())
        # Mesmo blob, outro tenant: o AAD impede a abertura.
        from app.core.crypto import ErroDeCriptografia

        with pytest.raises(ErroDeCriptografia):
            cofre.abrir(credencial.access_token_selado, aad=aad_do_tenant(uuid.uuid4()))

    async def test_revogar_apaga_os_tokens(self, sessao_db, tenant_db) -> None:
        from app.frete.oauth import TokenOAuth

        tenant = tenant_db
        await frete_service.salvar(
            sessao_db,
            tenant,
            TokenOAuth(access_token="a", refresh_token="b", expira_em=None),
            sandbox=True,
            settings=CONF,
        )
        assert await frete_service.revogar(sessao_db, tenant) is True
        credencial = await frete_service.por_tenant(sessao_db, tenant)
        assert credencial is not None
        assert credencial.ativo is False
        assert credencial.access_token_selado == b""
        assert credencial.refresh_token_selado is None

    async def test_revogar_sem_credencial(self, sessao_db) -> None:
        assert await frete_service.revogar(sessao_db, uuid.uuid4()) is False


class TestCliente:
    async def test_sem_credencial_nao_autoriza(self, sessao_db) -> None:
        with pytest.raises(frete_service.NaoAutorizado, match="autorizou"):
            await frete_service.cliente_para(sessao_db, uuid.uuid4(), CONF)

    async def test_token_valido_entrega_cliente(self, sessao_db, tenant_db) -> None:
        from app.frete.oauth import TokenOAuth

        tenant = tenant_db
        await frete_service.salvar(
            sessao_db,
            tenant,
            TokenOAuth(
                access_token="valido",
                refresh_token="r",
                expira_em=datetime.now(UTC) + timedelta(days=10),
            ),
            sandbox=True,
            settings=CONF,
        )
        cliente = await frete_service.cliente_para(sessao_db, tenant, CONF)
        assert cliente is not None

    async def test_token_vencido_sem_refresh_pede_autorizacao(self, sessao_db, tenant_db) -> None:
        from app.frete.oauth import TokenOAuth

        tenant = tenant_db
        # Salva uma vez e depois zera o refresh para simular credencial antiga:
        # `salvar` faz upsert, então chamar de novo geraria outra linha.
        await frete_service.salvar(
            sessao_db,
            tenant,
            TokenOAuth(
                access_token="velho",
                refresh_token=None,
                expira_em=datetime.now(UTC) - timedelta(days=1),
            ),
            sandbox=True,
            settings=CONF,
        )
        credencial = await frete_service.por_tenant(sessao_db, tenant)
        credencial.refresh_token_selado = None
        await sessao_db.flush()
        with pytest.raises(frete_service.NaoAutorizado, match="refaça a autorização"):
            await frete_service.cliente_para(sessao_db, tenant, CONF)


class TestSemCredenciaisDoApp:
    def test_sem_client_id_da_erro_claro(self) -> None:
        # Passar os campos vazios de propósito: sem isso o `Settings` lê o `.env`
        # local, que tem credencial real, e o teste faria chamada de verdade à API
        # do Melhor Envio com um `code` inventado.
        vazia = Settings(
            environment="test", melhor_envio_client_id="", melhor_envio_client_secret=""
        )
        with pytest.raises(frete_service.ErroDeFrete, match="MELHOR_ENVIO_CLIENT_ID"):
            frete_service.trocar_codigo_por_token("code", True, vazia)


class TestCotacaoSchema:
    def test_item_exige_dimensoes_positivas(self) -> None:
        import pydantic
        from app.api.v1.fretes import ItemCarrinho

        with pytest.raises(pydantic.ValidationError):
            ItemCarrinho(
                peso_kg=Decimal("0"),
                altura_cm=Decimal("10"),
                largura_cm=Decimal("10"),
                comprimento_cm=Decimal("10"),
                valor=Decimal("10"),
            )

    def test_carrinho_vazio_recusado(self) -> None:
        import pydantic
        from app.api.v1.fretes import CotacaoIn

        with pytest.raises(pydantic.ValidationError):
            CotacaoIn(cep_destino="01001000", itens=[])
