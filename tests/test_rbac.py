"""RBAC: catálogo, decisão e os ataques que o Adendo F7 exige cobrir.

Os testes de ataque aqui são o ponto: escalonamento vertical e horizontal, vínculo vencido, escopo de empresa,
fronteira de tenant e MFA ausente. Um RBAC que só "deixa passar o caso feliz" não é RBAC.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.rbac.autorizacao import (
    AcessoNegado,
    ContextoAcesso,
    Vinculo,
    exige_mfa_recente,
    exigir,
    pode,
    pode_conceder,
)
from app.rbac.permissoes import (
    PAPEIS,
    PAPEIS_DE_SISTEMA,
    Permissao,
    permissoes_desconhecidas,
    permissoes_do_papel,
)

AGORA = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
TENANT = "t-1"
OUTRO_TENANT = "t-2"


def contexto(*vinculos: Vinculo, tenant: str = TENANT, **extra: object) -> ContextoAcesso:
    base: dict[str, object] = {
        "usuario_id": "u-1",
        "tenant_id": tenant,
        "vinculos": tuple(vinculos),
    }
    base.update(extra)
    return ContextoAcesso(**base)  # type: ignore[arg-type]


class TestCatalogo:
    def test_papeis_iniciais_do_adendo(self) -> None:
        esperados = {
            "SUPER_ADMIN",
            "TENANT_ADMIN",
            "FISCAL_MANAGER",
            "FISCAL_OPERATOR",
            "ACCOUNTANT",
            "FINANCE",
            "AUDITOR",
            "SUPPORT",
            "PDV_OPERATOR",
            "PRIVACY_OFFICER",
            "API_SERVICE",
        }
        assert set(PAPEIS) == esperados
        assert set(PAPEIS_DE_SISTEMA) == esperados

    def test_papel_desconhecido_e_erro_de_configuracao(self) -> None:
        with pytest.raises(ValueError, match="papel desconhecido"):
            permissoes_do_papel("ADMIN_FANTASMA")

    def test_permissao_inexistente_e_reportada(self) -> None:
        assert permissoes_desconhecidas(["nfe:emitir", "nfe:teletransportar"]) == [
            "nfe:teletransportar"
        ]

    def test_pdv_operator_so_emite_nfse(self) -> None:
        """Papel mínimo: se PDV ganhar permissão de cancelar NF-e, alguém vai descobrir em produção."""
        assert permissoes_do_papel("PDV_OPERATOR") == {Permissao.NFSE_EMITIR, Permissao.NFSE_LER}

    def test_support_nao_ve_certificado_nem_admin(self) -> None:
        permissoes = permissoes_do_papel("SUPPORT")
        assert Permissao.CERTIFICADO_GERENCIAR not in permissoes
        assert Permissao.ADMIN_DLQ_REPROCESSAR not in permissoes
        assert Permissao.USUARIO_GERENCIAR not in permissoes

    def test_auditor_nao_altera(self) -> None:
        permissoes = permissoes_do_papel("AUDITOR")
        assert Permissao.NFE_EMITIR not in permissoes
        assert Permissao.NFE_CANCELAR not in permissoes
        assert Permissao.USUARIO_GERENCIAR not in permissoes

    def test_super_admin_tem_tudo(self) -> None:
        assert permissoes_do_papel("SUPER_ADMIN") == set(Permissao)

    def test_somente_super_admin_atravessa_tenants(self) -> None:
        assert [nome for nome, definicao in PAPEIS.items() if definicao.atravessa_tenants] == [
            "SUPER_ADMIN"
        ]


class TestDecisao:
    def test_deny_by_default(self) -> None:
        assert pode(contexto(), Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is False

    def test_papel_concede(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR"))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is True
        assert pode(ctx, Permissao.NFE_CANCELAR, tenant_id=TENANT, agora=AGORA) is False

    def test_vinculo_vencido_nao_conta(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR", valido_ate=AGORA - timedelta(seconds=1)))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is False

    def test_vinculo_futuro_ainda_vale(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR", valido_ate=AGORA + timedelta(days=1)))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is True

    def test_papel_desconhecido_nao_concede(self) -> None:
        ctx = contexto(Vinculo(papel="PAPEL_QUE_NAO_EXISTE"))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is False

    def test_papel_desconhecido_nao_derruba_requisicao(self) -> None:
        """Papel ruim no banco (dado legado) não pode estourar exceção e derrubar a requisição."""
        ctx = contexto(Vinculo(papel="PAPEL_QUE_NAO_EXISTE"), Vinculo(papel="FISCAL_OPERATOR"))
        assert ctx.permissoes_em(AGORA) == permissoes_do_papel("FISCAL_OPERATOR")
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA) is True

    def test_super_admin_ativo_passa_por_atalho(self) -> None:
        """No próprio tenant, `SUPER_ADMIN` não depende de escopo de empresa."""
        ctx = contexto(Vinculo(papel="SUPER_ADMIN"))
        assert (
            pode(ctx, Permissao.RETENCAO_ELIMINAR, tenant_id=TENANT, empresa_id="e-1", agora=AGORA)
            is True
        )

    def test_exigir_passa_quando_autorizado(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR"))
        exigir(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA)

    def test_exigir_levanta(self) -> None:
        with pytest.raises(AcessoNegado, match="acesso negado"):
            exigir(contexto(), Permissao.NFE_EMITIR, tenant_id=TENANT, agora=AGORA)


class TestFronteiraDeTenant:
    def test_vinculo_de_um_tenant_nao_autoriza_outro(self) -> None:
        """Escalonamento horizontal: é o ataque que mais importa aqui."""
        ctx = contexto(Vinculo(papel="TENANT_ADMIN"))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=OUTRO_TENANT, agora=AGORA) is False

    def test_super_admin_atravessa(self) -> None:
        ctx = contexto(Vinculo(papel="SUPER_ADMIN"))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=OUTRO_TENANT, agora=AGORA) is True

    def test_super_admin_vencido_nao_atravessa(self) -> None:
        ctx = contexto(Vinculo(papel="SUPER_ADMIN", valido_ate=AGORA - timedelta(days=1)))
        assert pode(ctx, Permissao.NFE_EMITIR, tenant_id=OUTRO_TENANT, agora=AGORA) is False


class TestEscopoDeEmpresa:
    def test_vinculo_de_empresa_nao_vale_para_outra(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR", empresa_id="e-1"))
        assert (
            pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, empresa_id="e-1", agora=AGORA) is True
        )
        assert (
            pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, empresa_id="e-2", agora=AGORA)
            is False
        )

    def test_vinculo_sem_empresa_vale_para_todas(self) -> None:
        ctx = contexto(Vinculo(papel="TENANT_ADMIN"))
        assert (
            pode(ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, empresa_id="e-9", agora=AGORA) is True
        )

    def test_escopo_de_estabelecimento(self) -> None:
        ctx = contexto(
            Vinculo(papel="FISCAL_OPERATOR", empresa_id="e-1", estabelecimento_id="est-1")
        )
        assert (
            pode(
                ctx,
                Permissao.NFE_EMITIR,
                tenant_id=TENANT,
                empresa_id="e-1",
                estabelecimento_id="est-1",
                agora=AGORA,
            )
            is True
        )
        assert (
            pode(
                ctx,
                Permissao.NFE_EMITIR,
                tenant_id=TENANT,
                empresa_id="e-1",
                estabelecimento_id="est-2",
                agora=AGORA,
            )
            is False
        )

    def test_vinculo_por_estabelecimento_sem_empresa_cobre_qualquer_empresa_daquele_estabelecimento(
        self,
    ) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR", estabelecimento_id="est-1"))
        assert (
            pode(
                ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, estabelecimento_id="est-1", agora=AGORA
            )
            is True
        )
        assert (
            pode(
                ctx, Permissao.NFE_EMITIR, tenant_id=TENANT, estabelecimento_id="est-2", agora=AGORA
            )
            is False
        )


class TestEscalonamento:
    def test_nao_concede_papel_que_nao_tem(self) -> None:
        ctx = contexto(Vinculo(papel="FISCAL_OPERATOR"))
        assert pode_conceder(ctx, "TENANT_ADMIN", agora=AGORA) is False

    def test_tenant_admin_nao_cria_super_admin(self) -> None:
        """Escalonamento vertical clássico: admin de empresa virando admin de plataforma."""
        ctx = contexto(Vinculo(papel="TENANT_ADMIN"))
        assert pode_conceder(ctx, "SUPER_ADMIN", agora=AGORA) is False

    def test_super_admin_concede(self) -> None:
        ctx = contexto(Vinculo(papel="SUPER_ADMIN"))
        assert pode_conceder(ctx, "SUPER_ADMIN", agora=AGORA) is True

    def test_concede_papel_que_esta_contido_no_seu(self) -> None:
        ctx = contexto(Vinculo(papel="TENANT_ADMIN"))
        assert pode_conceder(ctx, "FISCAL_OPERATOR", agora=AGORA) is True

    def test_nao_concede_papel_inexistente(self) -> None:
        assert (
            pode_conceder(contexto(Vinculo(papel="SUPER_ADMIN")), "PAPEL_X", agora=AGORA) is False
        )


class TestMFA:
    def test_servico_nao_precisa_de_mfa_interativo(self) -> None:
        ctx = contexto(servico="dz23-core")
        assert exige_mfa_recente(ctx, janela_minutos=15, agora=AGORA) is True

    def test_humano_sem_evidencia_falha(self) -> None:
        assert exige_mfa_recente(contexto(), janela_minutos=15, agora=AGORA) is False

    def test_evidencia_recente_passa(self) -> None:
        ctx = contexto(mfa_em=AGORA - timedelta(minutes=5))
        assert exige_mfa_recente(ctx, janela_minutos=15, agora=AGORA) is True

    def test_evidencia_velha_falha(self) -> None:
        ctx = contexto(mfa_em=AGORA - timedelta(minutes=30))
        assert exige_mfa_recente(ctx, janela_minutos=15, agora=AGORA) is False

    def test_evidencia_no_futuro_falha(self) -> None:
        """Relógio adiantado não pode virar passe livre: evidência no futuro é inválida."""
        ctx = contexto(mfa_em=AGORA + timedelta(minutes=5))
        assert exige_mfa_recente(ctx, janela_minutos=15, agora=AGORA) is False
