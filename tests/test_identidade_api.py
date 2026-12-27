"""Identidade na API: token Bearer, API key, permissão e os ataques que importam.

O que se prova aqui, em ordem de risco:

- **token válido autentica** e o tenant vem do **token**; `X-Tenant-Id` do frontend não muda nada (ADR-015);
- **sem permissão é 403**, com a mesma mensagem para permissão ausente e para papel inexistente;
- **API key continua funcionando** (contrato DZ23/Brizu) e vira `API_SERVICE`, não superusuário;
- **token inválido/expirado é 401**, sem revelar o motivo;
- rota que exige permissão **não** libera para `SUPPORT`/`PDV_OPERATOR`;
- `tenants-alvo` nega outro tenant para quem não é `SUPER_ADMIN` (escalonamento horizontal).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.db.models import Papel, Usuario, UsuarioPapel
from app.db.models.enums import StatusTenant
from app.db.models.tenant import Tenant
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

ISSUER = "https://sso.dz23.test"
AUDIENCE = "open-notas-br"
NS = "http://www.portalfiscal.inf.br/nfe"

CHAVE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLICA = (
    CHAVE.public_key()
    .public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    .decode()
)


def token(
    tenant: str,
    *,
    sujeito: str = "usuario-token",
    minutos: int = 10,
    mfa: bool = False,
    perfil: bool = True,
) -> str:
    agora = datetime.now(UTC)
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sujeito,
        "tenant": tenant,
        "iat": int(agora.timestamp()),
        "exp": int((agora + timedelta(minutes=minutos)).timestamp()),
    }
    if perfil:
        claims["email"] = "usuario@dz23.test"
        claims["name"] = "Usuario Teste"
    if mfa:
        claims["amr"] = ["pwd", "otp"]
        claims["auth_time"] = int(agora.timestamp())
    return jwt.encode(claims, CHAVE, algorithm="RS256")


@pytest.fixture
def idp(app_teste):
    """Liga o provedor de identidade de teste na configuração **da dependência**."""
    from app.core.config import Settings, get_settings

    base = get_settings()

    def cfg() -> Settings:
        return base.model_copy(
            update={
                "oidc_issuer": ISSUER,
                "oidc_audience": AUDIENCE,
                "oidc_chave_publica": PUBLICA,
            }
        )

    app_teste.dependency_overrides[get_settings] = cfg
    yield
    app_teste.dependency_overrides.pop(get_settings, None)


async def _tenant(sessao_db, dados: dict) -> Tenant:
    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant


async def _vincular(sessao_db, tenant: Tenant, *, sujeito: str, papel: str) -> Usuario:
    """Cria usuário e vínculo de papel como o RBAC espera."""
    usuario = await sessao_db.scalar(
        select(Usuario).where(Usuario.tenant_id == tenant.id, Usuario.sujeito == sujeito)
    )
    if usuario is None:
        usuario = Usuario(
            tenant_id=tenant.id, provedor=ISSUER, sujeito=sujeito, nome="Usuario Teste"
        )
        sessao_db.add(usuario)
        await sessao_db.flush()
    definicao = await sessao_db.scalar(
        select(Papel).where(Papel.tenant_id.is_(None), Papel.nome == papel)
    )
    if definicao is None:
        definicao = Papel(nome=papel, sistema=True)
        sessao_db.add(definicao)
        await sessao_db.flush()
    sessao_db.add(UsuarioPapel(usuario_id=usuario.id, papel_id=definicao.id))
    await sessao_db.commit()
    return usuario


class TestToken:
    async def test_token_valido_autentica(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR")

        resposta = await cliente.get(
            "/v1/eu",
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["tenant"] == str(tenant.id)
        assert corpo["origem"] == "token"
        assert "FISCAL_OPERATOR" in corpo["papeis"]
        assert "nfe:emitir" in corpo["permissoes"]

    async def test_empresa_suspensa_recusa_a_pessoa_como_recusa_a_chave(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="SUPER_ADMIN")
        cabecalhos = [
            {"Authorization": f"Bearer {token(str(tenant.id), mfa=True)}"},
            tenant_pronto["cabecalho"],
        ]
        for estado, esperado in ((StatusTenant.SUSPENSO, 403), (StatusTenant.ATIVO, 200)):
            tenant.status = estado
            await sessao_db.commit()
            respostas = [await cliente.get("/v1/eu", headers=c) for c in cabecalhos]
            assert [r.status_code for r in respostas] == [esperado, esperado], estado
            if esperado == 403:
                assert [r.json()["detail"] for r in respostas] == ["conta suspensa"] * 2

    async def test_tenant_do_header_e_ignorado(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """O ataque clássico de frontend: mandar `X-Tenant-Id` de outro tenant."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR")
        outro = uuid.uuid4()

        resposta = await cliente.get(
            "/v1/eu",
            headers={
                "Authorization": f"Bearer {token(str(tenant.id))}",
                "X-Tenant-Id": str(outro),
            },
        )

        assert resposta.status_code == 200
        assert resposta.json()["tenant"] == str(tenant.id)

    async def test_token_sem_claim_de_tenant_e_401(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        assinado = jwt.encode(
            {
                "iss": ISSUER,
                "aud": AUDIENCE,
                "sub": "x",
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
            },
            CHAVE,
            algorithm="RS256",
        )
        resposta = await cliente.get("/v1/eu", headers={"Authorization": f"Bearer {assinado}"})
        assert resposta.status_code == 401

    async def test_token_expirado_e_401(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        resposta = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token(str(tenant.id), minutos=-30)}"}
        )
        assert resposta.status_code == 401

    async def test_token_de_outra_chave_e_401(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        outra = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        assinado = jwt.encode(
            {
                "iss": ISSUER,
                "aud": AUDIENCE,
                "sub": "x",
                "tenant": str(uuid.uuid4()),
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
            },
            outra,
            algorithm="RS256",
        )
        resposta = await cliente.get("/v1/eu", headers={"Authorization": f"Bearer {assinado}"})
        assert resposta.status_code == 401

    async def test_provedor_nao_configurado_recusa(self, cliente, sessao_db, tenant_pronto) -> None:
        """Sem `issuer`/`audience`, o caminho de token não existe — não passa por omissão."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        resposta = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token(str(tenant.id))}"}
        )
        assert resposta.status_code == 403

    async def test_sem_credencial_e_401(self, cliente, tenant_pronto) -> None:
        assert (await cliente.get("/v1/eu")).status_code == 401


class TestTenantDoSujeito:
    async def test_propriedade_tenant_id(self, cliente, tenant_pronto) -> None:
        from app.rbac.autorizacao import ContextoAcesso
        from app.rbac.deps import Sujeito

        sujeito = Sujeito(
            tenant=None,
            contexto=ContextoAcesso(usuario_id="u", tenant_id="t-1"),
        )
        assert sujeito.tenant_id == "t-1"


class TestUsuarioConciliado:
    async def test_perfil_e_mfa_atualizados_no_segundo_acesso(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """O mesmo `(tenant, provedor, sujeito)` não duplica usuário; perfil e MFA são atualizados."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR")

        primeiro = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token(str(tenant.id))}"}
        )
        assert primeiro.status_code == 200
        segundo = await cliente.get(
            "/v1/eu",
            headers={"Authorization": f"Bearer {token(str(tenant.id), mfa=True)}"},
        )
        assert segundo.status_code == 200
        assert segundo.json()["mfa_em"] is not None

        usuarios = list(
            (
                await sessao_db.execute(
                    select(Usuario).where(
                        Usuario.tenant_id == tenant.id, Usuario.sujeito == "usuario-token"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(usuarios) == 1
        assert usuarios[0].email == "usuario@dz23.test"
        assert usuarios[0].mfa_contexto is not None

    async def test_token_com_tenant_malformado_e_401(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """Claim de tenant que não é UUID: 401, não 500."""
        resposta = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token('nao-e-uuid')}"}
        )
        assert resposta.status_code == 401

    async def test_tenant_inexistente_no_token_e_401(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """Token assinado para tenant que não existe: credencial inválida, não 500."""
        resposta = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token(str(uuid.uuid4()))}"}
        )
        assert resposta.status_code == 401


class TestPerfilParcial:
    async def test_token_sem_nome_nem_email_nao_apaga_perfil(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """Token sem `name`/`email` não zera o perfil já conhecido."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        usuario = await _vincular(
            sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR"
        )
        usuario.nome = "Nome Antigo"
        usuario.email = "antigo@dz23.test"
        await sessao_db.commit()

        resposta = await cliente.get(
            "/v1/eu",
            headers={"Authorization": f"Bearer {token(str(tenant.id), perfil=False)}"},
        )
        assert resposta.status_code == 200
        await sessao_db.refresh(usuario)
        assert usuario.nome == "Nome Antigo"
        assert usuario.email == "antigo@dz23.test"


class TestAPIKey:
    async def test_api_key_autentica_como_servico(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/eu", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["origem"] == "servico"
        assert corpo["papeis"] == ["API_SERVICE"]
        assert "nfe:emitir" in corpo["permissoes"]

    async def test_api_key_nao_vira_super_admin(self, cliente, tenant_pronto) -> None:
        """Serviço tem escopo de serviço, não acesso irrestrito."""
        resposta = await cliente.get("/v1/admin/permissoes", headers=tenant_pronto["cabecalho"])
        # `API_SERVICE` não tem `usuario:ler`.
        assert resposta.status_code == 403


class TestPermissao:
    async def test_com_permissao_acessa(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="TENANT_ADMIN")

        resposta = await cliente.get(
            "/v1/admin/permissoes",
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert "nfe:emitir" in corpo["permissoes"]
        assert any(papel["nome"] == "SUPER_ADMIN" for papel in corpo["papeis"])

    async def test_sem_permissao_e_403(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="SUPPORT")

        resposta = await cliente.get(
            "/v1/admin/permissoes",
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )

        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        # A mensagem não diz qual permissão faltou.
        assert "usuario:ler" not in resposta.json()["detail"]

    async def test_usuario_sem_papel_nao_acessa(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        """Identidade válida sem vínculo: deny-by-default."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        resposta = await cliente.get(
            "/v1/admin/permissoes",
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )
        assert resposta.status_code == 403


class TestMFAERotinas:
    async def test_operacao_critica_sem_mfa_e_recusada(self) -> None:
        """`exigir_permissao(..., mfa_janela_minutos=...)`: permissão sozinha não basta."""
        from app.core.catalogo_erros import ErroDeCliente
        from app.rbac.autorizacao import ContextoAcesso, Vinculo
        from app.rbac.deps import Sujeito, exigir_permissao
        from app.rbac.permissoes import Permissao

        dep = exigir_permissao(Permissao.RETENCAO_ELIMINAR, mfa_janela_minutos=15)
        sem_mfa = Sujeito(
            tenant=None,
            contexto=ContextoAcesso(
                usuario_id="u-mfa",
                tenant_id=str(uuid.uuid4()),
                vinculos=(Vinculo(papel="PRIVACY_OFFICER"),),
            ),
        )
        with pytest.raises(ErroDeCliente) as erro:
            await dep(sem_mfa)
        assert "autenticação forte" in erro.value.detalhe

        com_mfa = Sujeito(
            tenant=None,
            contexto=ContextoAcesso(
                usuario_id="u-mfa",
                tenant_id=sem_mfa.contexto.tenant_id,
                vinculos=(Vinculo(papel="PRIVACY_OFFICER"),),
                mfa_em=datetime.now(UTC),
            ),
        )
        assert (await dep(com_mfa)) is com_mfa

    async def test_servico_nao_exige_mfa_interativo(self) -> None:
        from app.rbac.autorizacao import ContextoAcesso, Vinculo
        from app.rbac.deps import Sujeito, exigir_permissao
        from app.rbac.permissoes import Permissao

        dep = exigir_permissao(Permissao.RETENCAO_ELIMINAR, mfa_janela_minutos=15)
        servico = Sujeito(
            tenant=None,
            contexto=ContextoAcesso(
                usuario_id="servico:x",
                tenant_id=str(uuid.uuid4()),
                vinculos=(Vinculo(papel="PRIVACY_OFFICER"),),
                servico="x",
            ),
        )
        assert (await dep(servico)) is servico

    async def test_usuario_inativo_e_recusado(self, cliente, sessao_db, tenant_pronto, idp) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        usuario = await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="TENANT_ADMIN")
        usuario.ativo = False
        await sessao_db.commit()

        resposta = await cliente.get(
            "/v1/eu", headers={"Authorization": f"Bearer {token(str(tenant.id))}"}
        )
        assert resposta.status_code == 403


def _xml_autorizado(chave: str) -> str:
    """XML com o emitente completo: o cancelamento extrai CNPJ **e** UF do `emit/enderEmit`."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<NFe xmlns="{NS}"><infNFe Id="NFe{chave}" versao="4.00"><emit>'
        "<CNPJ>11222333000181</CNPJ><xNome>Empresa Teste</xNome>"
        "<enderEmit><xLgr>Rua A</xLgr><nro>1</nro><xMun>Goiania</xMun><UF>GO</UF></enderEmit>"
        "</emit></infNFe></NFe>"
    )


async def _documento_autorizado(sessao, tenant, chave: str):
    from app.db.models.invoice import FiscalDocument

    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="AUTORIZADA",
        protocolo="135260000000001",
        xml_assinado=_xml_autorizado(chave),
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


class TestPermissaoNasRotasDeOperacao:
    """As rotas que gastam passaram a exigir permissão — sem quebrar a chave legada (A2)."""

    CHAVE_OPERACAO = "52261211222333000181550010000000011000000077"

    async def test_api_key_legada_ainda_cancela(
        self, cliente, sessao_db, tenant_pronto, transporte_falso
    ) -> None:
        """Contrato DZ23/Brizu: chave com escopo `emissao` continua podendo cancelar."""
        from tests.nfe_comum import retorno_evento

        tenant = await _tenant(sessao_db, tenant_pronto)
        await _documento_autorizado(sessao_db, tenant, self.CHAVE_OPERACAO)
        transporte_falso["resposta"] = retorno_evento(chave=self.CHAVE_OPERACAO)

        resposta = await cliente.post(
            f"/v1/nfe/{self.CHAVE_OPERACAO}/cancelar",
            json={"justificativa": "cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text

    async def test_usuario_de_token_sem_papel_e_403_na_operacao(
        self, cliente, sessao_db, tenant_pronto, idp, transporte_falso
    ) -> None:
        """Token válido, sem vínculo de papel: deny-by-default na rota de operação."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _documento_autorizado(sessao_db, tenant, self.CHAVE_OPERACAO)
        resposta = await cliente.post(
            f"/v1/nfe/{self.CHAVE_OPERACAO}/cancelar",
            json={"justificativa": "cliente desistiu da compra antes da entrega"},
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"

    async def test_operador_fiscal_nao_cancela(
        self, cliente, sessao_db, tenant_pronto, idp, transporte_falso
    ) -> None:
        """`FISCAL_OPERATOR` não tem `nfe:cancelar` (só o manager tem): 403 é o comportamento certo."""
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_OPERATOR")
        await _documento_autorizado(sessao_db, tenant, self.CHAVE_OPERACAO)
        resposta = await cliente.post(
            f"/v1/nfe/{self.CHAVE_OPERACAO}/cancelar",
            json={"justificativa": "cliente desistiu da compra antes da entrega"},
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )
        assert resposta.status_code == 403

    async def test_gerente_fiscal_passa_da_autorizacao(
        self, cliente, sessao_db, tenant_pronto, idp, transporte_falso
    ) -> None:
        from tests.nfe_comum import retorno_evento

        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="FISCAL_MANAGER")
        await _documento_autorizado(sessao_db, tenant, self.CHAVE_OPERACAO)
        transporte_falso["resposta"] = retorno_evento(chave=self.CHAVE_OPERACAO)

        resposta = await cliente.post(
            f"/v1/nfe/{self.CHAVE_OPERACAO}/cancelar",
            json={"justificativa": "cliente desistiu da compra antes da entrega"},
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )
        assert resposta.status_code == 200, resposta.text


class TestEscalonamento:
    async def test_tenant_alvo_negado_para_admin_de_tenant(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="TENANT_ADMIN")

        resposta = await cliente.get(
            "/v1/admin/tenants-alvo",
            params={"tenant_alvo": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )

        assert resposta.status_code == 200
        assert resposta.json()["permitido"] is False

    async def test_super_admin_pode_atravessar(
        self, cliente, sessao_db, tenant_pronto, idp
    ) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        await _vincular(sessao_db, tenant, sujeito="usuario-token", papel="SUPER_ADMIN")

        resposta = await cliente.get(
            "/v1/admin/tenants-alvo",
            params={"tenant_alvo": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {token(str(tenant.id))}"},
        )

        assert resposta.status_code == 200
        assert resposta.json()["permitido"] is True
