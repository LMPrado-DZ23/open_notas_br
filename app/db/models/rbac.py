"""Identidade e RBAC: usuários do provedor, papéis, permissões e credenciais de serviço.

Escopo corrigido (ADR-015): o motor **não** autentica pessoas com senha nem coleta fator MFA. Ele recebe a
**identidade já provada** pelo provedor dos sistemas DZ23/consumidores e decide **o que ela pode fazer**. Serviços
usam credencial própria.

Modelo:

- `usuarios` — identidade externa (`provedor` + `sujeito`), única por tenant. `mfa_verificado_em` guarda a evidência
  (`amr`/`acr`) da última autenticação forte; o motor **valida**, não coleta;
- `papeis` — globais (`tenant_id IS NULL`) ou do tenant (papéis personalizados);
- `papel_permissoes` — permissões por papel, em código (`app/rbac/permissoes.py`), sem texto livre;
- `usuario_papeis` — vínculo com **escopo**: tenant, empresa e estabelecimento. É o que permite AUTHORIZATION
  granular sem multiplicar usuários;
- `credenciais_servico` — máquina a máquina: hash da chave, escopos, expiração e revogação.

`UNIQUE (tenant_id, provedor, sujeito)` impede a mesma pessoa duplicada; `UNIQUE (usuario_id, papel_id, escopo…)`
impede vínculo repetido.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class Usuario(Base, MixinId, MixinTimestamps):
    """Pessoa identificada por um provedor de identidade, vinculada a **um** tenant."""

    __tablename__ = "usuarios"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Provedor que emitiu a identidade (ex.: `dz23-core`, `brizu`, `oidc:google`).
    provedor: Mapped[str] = mapped_column(String(64), nullable=False)
    #: `sub` do token — identificador **do provedor**, não e-mail.
    sujeito: Mapped[str] = mapped_column(String(255), nullable=False)
    nome: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Quando o provedor apresentou evidência de MFA pela última vez. `NULL` = sem evidência.
    mfa_verificado_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: `acr`/`amr` observados na última autenticação, para auditoria (nunca segredo).
    mfa_contexto: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant_id", "provedor", "sujeito", name="uq_usuarios_identidade"),
        Index("ix_usuarios_tenant_email", "tenant_id", "email"),
        # Alvo da FK composta de `usuario_papeis` (0045): o vínculo carrega o tenant do usuário.
        UniqueConstraint("id", "tenant_id", name="uq_usuarios_id_tenant"),
    )


class Papel(Base, MixinId, MixinTimestamps):
    """Papel: global (sistema) ou personalizado do tenant."""

    __tablename__ = "papeis"

    #: `NULL` para papéis de sistema, que valem para todos os tenants.
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True
    )
    nome: Mapped[str] = mapped_column(String(64), nullable=False)
    descricao: Mapped[str | None] = mapped_column(Text, nullable=True)
    sistema: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "nome", name="uq_papeis_tenant_nome"),
        Index("ix_papeis_tenant", "tenant_id"),
    )


class PapelPermissao(Base, MixinId, MixinTimestamps):
    """Permissão concedida a um papel. `permissao` é código do catálogo, não texto livre."""

    __tablename__ = "papel_permissoes"

    papel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papeis.id", ondelete="CASCADE"), nullable=False
    )
    permissao: Mapped[str] = mapped_column(String(96), nullable=False)

    __table_args__ = (UniqueConstraint("papel_id", "permissao", name="uq_papel_permissoes_par"),)


class UsuarioPapel(Base, MixinId, MixinTimestamps):
    """Vínculo usuário↔papel **com escopo**: o mesmo usuário pode ser operador em uma empresa e auditor em outra."""

    __tablename__ = "usuario_papeis"

    usuario_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False
    )
    papel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papeis.id", ondelete="CASCADE"), nullable=False
    )
    #: Tenant do usuário, repetido de propósito (0045): é o que amarra o escopo ao **mesmo** tenant pelas FKs
    #: compostas abaixo. Quem não informa (código anterior) recebe o do usuário pelo gatilho
    #: `usuario_papeis_tenant_do_usuario`; informado diferente do do usuário, a FK composta recusa.
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    #: Escopo do vínculo. `NULL` significa "todo o tenant" — poder amplo, concedido apenas a papéis de sistema
    #: administrativos. FK **composta** com o tenant para a hierarquia do multiconsumidor (0045): um papel do tenant A
    #: não aponta para empresa do tenant B. `CASCADE`: apagar a empresa apaga o papel restrito a ela — `SET NULL`
    #: transformaria um papel estreito em papel de tenant inteiro.
    empresa_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    estabelecimento_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    valido_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "usuario_id",
            "papel_id",
            "empresa_id",
            "estabelecimento_id",
            name="uq_usuario_papeis_vinculo",
        ),
        Index("ix_usuario_papeis_usuario", "usuario_id"),
        ForeignKeyConstraint(
            ["usuario_id", "tenant_id"],
            ["usuarios.id", "usuarios.tenant_id"],
            name="fk_usuario_papeis_usuario_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["empresa_id", "tenant_id"],
            ["empresas.id", "empresas.tenant_id"],
            name="fk_usuario_papeis_empresa_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["estabelecimento_id", "tenant_id"],
            ["estabelecimentos.id", "estabelecimentos.tenant_id"],
            name="fk_usuario_papeis_estabelecimento_tenant",
            ondelete="CASCADE",
        ),
    )


class CredencialServico(Base, MixinId, MixinTimestamps):
    """Credencial máquina a máquina. Substitui MFA interativo para integrações (ADR-015)."""

    __tablename__ = "credenciais_servico"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Hash da chave. A chave em claro só existe no momento da criação — nunca é recuperável.
    chave_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Prefixo público (8 caracteres) para localizar a credencial sem revelar a chave.
    prefixo: Mapped[str] = mapped_column(String(12), nullable=False)
    #: Escopos granulares (ex.: `nfe:emitir`, `dfe:ler`, `admin:tenant`).
    escopos: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False, default=list)
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Quantas vezes a credencial foi rotacionada — histórico sem guardar chaves antigas.
    rotacoes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("chave_hash", name="uq_credenciais_servico_hash"),
        Index("ix_credenciais_servico_tenant", "tenant_id", "nome"),
    )


__all__ = ["CredencialServico", "Papel", "PapelPermissao", "Usuario", "UsuarioPapel"]
