"""Decisão de autorização: deny-by-default, escopo por empresa/estabelecimento e sem escalonamento.

Regras que valem para **toda** chamada, inclusive worker, fila e storage:

1. **Sem vínculo, sem acesso.** Permissão que não veio de papel ativo não existe.
2. **Tenant é fronteira dura.** Vínculo de um tenant não autoriza nada em outro — exceto `SUPER_ADMIN`, que é
   explicitamente de plataforma e auditado.
3. **Escopo reduz, nunca amplia.** Vínculo com `empresa_id` só vale para aquela empresa; vínculo sem escopo vale
   para o tenant (e é concedido apenas a papéis administrativos). Pedir acesso a empresa diferente do vínculo é
   negado, mesmo com a permissão.
4. **Vínculo vencido não conta.** `valido_ate` no passado é inativo.
5. **Ninguém concede o que não tem.** Conceder papel exige que todas as permissões do papel estejam no conjunto de
   quem concede — é o que impede escalonamento vertical.

A função é pura sobre dados resolvidos: quem chama traz o contexto (uma query), a decisão é testável sem banco.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.rbac.permissoes import PAPEIS, Permissao, permissoes_do_papel

SUPER_ADMIN = "SUPER_ADMIN"


class AcessoNegado(Exception):
    """Autorização negada. `motivo` é para log/auditoria; a resposta ao cliente não revela detalhe."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class Vinculo:
    """Papel concedido a um usuário, com escopo opcional."""

    papel: str
    empresa_id: str | None = None
    estabelecimento_id: str | None = None
    valido_ate: datetime | None = None

    def ativo_em(self, quando: datetime) -> bool:
        return self.valido_ate is None or self.valido_ate > quando

    def cobre(self, empresa_id: str | None, estabelecimento_id: str | None) -> bool:
        """O vínculo cobre o recurso pedido? Escopo `None` no vínculo significa "todo o tenant"."""
        if self.empresa_id is not None and empresa_id != self.empresa_id:
            return False
        # Escopo de estabelecimento é mais estreito que o de empresa: comparação direta, sem "herdar" empresa.
        return self.estabelecimento_id is None or estabelecimento_id == self.estabelecimento_id


@dataclass(frozen=True, slots=True)
class ContextoAcesso:
    """Quem está pedindo, em qual tenant, com quais vínculos."""

    usuario_id: str
    tenant_id: str
    vinculos: tuple[Vinculo, ...] = ()
    #: Serviço (API key / credencial de serviço) quando a chamada é máquina a máquina.
    servico: str | None = None
    #: Preenchido pelo provedor quando houve MFA. O motor não coleta fator, só valida a evidência.
    mfa_em: datetime | None = None
    extras: dict[str, str] = field(default_factory=dict)

    def eh_super_admin(self, quando: datetime) -> bool:
        """`SUPER_ADMIN` **ativo** — vínculo vencido não atravessa tenant."""
        return any(
            vinculo.papel == SUPER_ADMIN and vinculo.ativo_em(quando) for vinculo in self.vinculos
        )

    def papeis_ativos(self, quando: datetime) -> frozenset[str]:
        return frozenset(v.papel for v in self.vinculos if v.ativo_em(quando))

    def permissoes_em(self, quando: datetime) -> frozenset[Permissao]:
        """União das permissões dos papéis ativos. Papel desconhecido é ignorado — e isso é conservador."""
        resultado: set[Permissao] = set()
        for papel in self.papeis_ativos(quando):
            try:
                resultado |= permissoes_do_papel(papel)
            except ValueError:
                continue
        return frozenset(resultado)


def _tem_permissao_escopada(
    contexto: ContextoAcesso,
    permissao: Permissao,
    *,
    empresa_id: str | None,
    estabelecimento_id: str | None,
    agora: datetime,
) -> bool:
    for vinculo in contexto.vinculos:
        if not vinculo.ativo_em(agora):
            continue
        if not vinculo.cobre(empresa_id, estabelecimento_id):
            continue
        try:
            concedidas = permissoes_do_papel(vinculo.papel)
        except ValueError:
            # Papel desconhecido no banco (dado legado ou erro de gravação) **não** concede nada. Ignorar é
            # conservador; estourar a exceção derrubaria a requisição por dado ruim, o que é pior.
            continue
        if permissao in concedidas:
            return True
    return False


def pode(
    contexto: ContextoAcesso,
    permissao: Permissao,
    *,
    tenant_id: str,
    empresa_id: str | None = None,
    estabelecimento_id: str | None = None,
    agora: datetime | None = None,
) -> bool:
    """Decisão binária, deny-by-default. Não levanta exceção: quem chama decide o status HTTP."""
    momento = agora or datetime.now(UTC)

    if tenant_id != contexto.tenant_id:
        # Fronteira de tenant: só `SUPER_ADMIN` ativo atravessa, e a auditoria registra o tenant alvo.
        return contexto.eh_super_admin(momento)

    if contexto.eh_super_admin(momento):
        return True

    return _tem_permissao_escopada(
        contexto,
        permissao,
        empresa_id=empresa_id,
        estabelecimento_id=estabelecimento_id,
        agora=momento,
    )


def exigir(
    contexto: ContextoAcesso,
    permissao: Permissao,
    *,
    tenant_id: str,
    empresa_id: str | None = None,
    estabelecimento_id: str | None = None,
    agora: datetime | None = None,
) -> None:
    """Como `pode`, mas levanta `AcessoNegado`. A mensagem não revela qual permissão faltou ao cliente."""
    if not pode(
        contexto,
        permissao,
        tenant_id=tenant_id,
        empresa_id=empresa_id,
        estabelecimento_id=estabelecimento_id,
        agora=agora,
    ):
        raise AcessoNegado(
            f"acesso negado: permissao={permissao.value} tenant={tenant_id} "
            f"empresa={empresa_id} estabelecimento={estabelecimento_id} usuario={contexto.usuario_id}"
        )


def pode_conceder(
    contexto: ContextoAcesso, papel_novo: str, *, agora: datetime | None = None
) -> bool:
    """Impede **escalonamento vertical**: só concede papel quem já tem todas as permissões dele."""
    momento = agora or datetime.now(UTC)
    try:
        requeridas = permissoes_do_papel(papel_novo)
    except ValueError:
        return False
    # Papel de plataforma só `SUPER_ADMIN` concede — senão um admin de tenant criaria acesso global.
    if PAPEIS[papel_novo].atravessa_tenants and not contexto.eh_super_admin(momento):
        return False
    atuais = contexto.permissoes_em(momento)
    return requeridas <= atuais


def exige_mfa_recente(
    contexto: ContextoAcesso, *, janela_minutos: int, agora: datetime | None = None
) -> bool:
    """Operação humana crítica exige evidência de MFA dentro da janela (o motor valida, não coleta)."""
    if contexto.servico is not None:
        # Integração máquina a máquina não faz MFA interativo (ADR-015): usa credencial de serviço.
        return True
    if contexto.mfa_em is None:
        return False
    momento = agora or datetime.now(UTC)
    decorrido = (momento - contexto.mfa_em).total_seconds()
    return 0 <= decorrido <= janela_minutos * 60


__all__ = [
    "SUPER_ADMIN",
    "AcessoNegado",
    "ContextoAcesso",
    "Vinculo",
    "exige_mfa_recente",
    "exigir",
    "pode",
    "pode_conceder",
]
