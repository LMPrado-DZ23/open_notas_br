"""Tenant, suas configurações fiscais e seus certificados A1.

O tenant é a fronteira de isolamento de todo o sistema. Nenhuma consulta de
recurso fiscal pode sair daqui sem `tenant_id` no filtro.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
from app.db.models.enums import (
    AmbienteFiscal,
    ProvedorFiscal,
    StatusTenant,
    coluna_enum,
)


class Tenant(Base, MixinId, MixinTimestamps):
    """Conta isolada. Cada tenant tem suas próprias notas, certificados e guias."""

    __tablename__ = "tenants"

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Consumidor **dono** do tenant (ADR 0015). O `server_default` é o consumidor padrão da migration 0043:
    #: código que insere tenant sem informar o consumidor (deploy em andamento, carga manual) continua válido.
    consumidor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("consumidores.id", ondelete="RESTRICT"),
        nullable=False,
        server_default=text(f"'{CONSUMIDOR_PADRAO_ID}'::uuid"),
        index=True,
    )
    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    email_contato: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[StatusTenant] = mapped_column(
        coluna_enum(StatusTenant, nome="status_tenant"),
        nullable=False,
        default=StatusTenant.ATIVO,
        server_default=StatusTenant.ATIVO.value,
    )

    # Credencial: guardamos apenas hash e um prefixo visível para identificação.
    api_key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    api_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    api_key_rotacionada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Quando a chave atual deixa de valer por tempo (`NULL` = sem prazo).
    api_key_expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Modelos do contrato v2 com produção habilitada pelo operador (ONB-070/074). `None` = nenhum.
    producao_modelos: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    #: Papéis em que o tenant assina DC-e, declarados pelo operador (ONB-181). `None` = não declarado: `/v2/capacidades`
    #: diz que não sabe e a emissão segue sem essa trava. Lista vazia = nenhum papel.
    papeis_dce: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    #: Escopos da chave (`leitura`, `emissao`). `None` = sem restrição: compatibilidade com chaves
    #: emitidas antes deste campo existir — ausência de escopo não pode virar ausência de acesso.
    api_key_escopos: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    #: Quando a chave foi **revogada** (vazamento, desligamento). Revogar grava um hash aleatório
    #: inutilizável, então a chave antiga deixa de casar até na busca do próprio dono.
    api_key_revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: O que emitiu a chave (`app/consumidores/origem.py`). A rotação pela própria chave mantém a origem dela.
    api_key_origem: Mapped[str | None] = mapped_column(String(60))
    #: Última vez que a plataforma cortou o acesso (`app/tenants/revogacao.py`). Não se apaga ao emitir chave nova: é o que diz
    #: a um pedido de chave que esperava pela trava que houve um corte no meio.
    acesso_revogado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Revogações já feitas que ainda não entraram na trilha (`app/tenants/revogacao.py`). `None` = nenhuma.
    revogacoes_a_registrar: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True)
    )

    # Endpoint e segredo de webhook de saída. O segredo é selado (AES-256-GCM).
    webhook_url: Mapped[str | None] = mapped_column(String(500))
    #: O que emitiu a credencial que o configurou por último (`app/consumidores/origem.py`).
    webhook_origem: Mapped[str | None] = mapped_column(String(60))
    webhook_secret_selado: Mapped[bytes | None] = mapped_column(LargeBinary)
    #: Rotação com janela (ONB-060): o segredo anterior, selado, vale junto com o atual por 72 h a partir de
    #: `webhook_secret_rotacionado_em`, ou até o tenant confirmar a troca.
    webhook_secret_anterior_selado: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_secret_rotacionado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    configuracoes: Mapped[list[TenantFiscalConfig]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan", lazy="selectin"
    )
    certificados: Mapped[list[TenantCertificate]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        # Por consumidor: o slug é o nome que o dono dá à empresa.
        UniqueConstraint("consumidor_id", "slug", name="uq_tenants_consumidor_slug"),
        # Parcial para a troca do hash não esperar por quem grava linha da empresa (`app/db/empresa_travada.py`).
        Index(
            "uq_tenants_api_key_hash",
            "api_key_hash",
            unique=True,
            postgresql_where=text("api_key_hash IS NOT NULL"),
        ),
        Index("ix_tenants_status", "status"),
    )

    def __repr__(self) -> str:  # pragma: no cover - depuração
        return f"<Tenant {self.slug}>"


class ChaveDeTenant(Base, MixinId, MixinTimestamps):
    """Chave adicional da empresa: nome, escopos, prazo e revogação próprios, sem tocar na principal (`Tenant.api_key_*`).

    Quem cria e revoga é o consumidor dono ou a plataforma. Guarda só o SHA-256, como a principal. Com
    `principal_anterior`, é a principal que foi trocada e ainda vale pela sobreposição pedida na troca.
    """

    __tablename__ = "chaves_tenant"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    prefixo: Mapped[str] = mapped_column(String(16), nullable=False)
    chave_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    #: Nulo só na principal anterior de antes de existir escopo: vale o que valia, sem restrição e sem transmitir.
    escopos: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: O que a criou (`app/consumidores/origem.py`).
    origem: Mapped[str | None] = mapped_column(String(60))
    principal_anterior: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    __table_args__ = (
        CheckConstraint("principal_anterior OR escopos IS NOT NULL", name="escopos_declarados"),
        CheckConstraint(
            "NOT principal_anterior OR expira_em IS NOT NULL", name="anterior_com_prazo"
        ),
    )


class TenantFiscalConfig(Base, MixinId, MixinTimestamps):
    """Parâmetros fiscais do tenant para um município e ambiente.

    Um tenant pode emitir para mais de um município; por isso a chave natural é
    ``(tenant_id, municipio_ibge, ambiente)``.
    """

    __tablename__ = "tenant_fiscal_configs"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    municipio_ibge: Mapped[str] = mapped_column(String(7), nullable=False)
    municipio_nome: Mapped[str | None] = mapped_column(String(120))
    uf: Mapped[str | None] = mapped_column(String(2))

    # [A VALIDAR] A lista oficial de municípios aderentes não foi verificada.
    # Decisão de rota: `aderente=True` -> SEFIN; `False` -> municipal, exceto MEI
    # e itens do grupo 99, que vão sempre para a SEFIN (premissa do briefing).
    aderente_emissor_nacional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Quando o valor acima foi conferido em fonte oficial (NULL = não consultado). Separa aviso de
    #: bloqueio: sem confirmação, o sistema não bloqueia produção por um booleano digitado à mão.
    aderente_confirmado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: URL/documento e versão de onde o valor veio (ex.: Painel Municipal, data da consulta).
    aderente_fonte: Mapped[str | None] = mapped_column(Text)
    provedor: Mapped[ProvedorFiscal] = mapped_column(
        coluna_enum(ProvedorFiscal, nome="provedor_fiscal"),
        nullable=False,
        default=ProvedorFiscal.NACIONAL,
        server_default=ProvedorFiscal.NACIONAL.value,
    )
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_fiscal"),
        nullable=False,
        default=AmbienteFiscal.HOMOLOGACAO,
        server_default=AmbienteFiscal.HOMOLOGACAO.value,
    )

    # Regime: CRT 1/2/4 = Simples/MEI, 3 = regime normal.
    regime_tributario: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    simples_nacional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    optante_mei: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Desde quando vale o regime acima. NULL = o tenant não disse: ele só é conhecido no mês corrente
    #: (`app/nfse/regime.py`).
    regime_inicio: Mapped[date | None] = mapped_column(Date)
    #: Regimes anteriores: `[{"inicio", "fim", "simples_nacional", "optante_mei"}]`, datas em AAAA-MM-DD.
    regimes_anteriores: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    aliquota_iss: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))

    serie_dps: Mapped[str] = mapped_column(String(5), nullable=False, default="1")
    proximo_numero_dps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    #: CNPJ de quem responde pela NFS-e. Vazio = o próprio titular do certificado (sem representação). Quando
    #: diverge do certificado, a emissão exige procuração vigente (ADR-016).
    cnpj_prestador: Mapped[str | None] = mapped_column(String(14))
    inscricao_municipal: Mapped[str | None] = mapped_column(String(30))
    cnae_principal: Mapped[str | None] = mapped_column(String(9))
    codigo_tributacao_nacional: Mapped[str | None] = mapped_column(String(10))

    # Campos que ainda não têm coluna própria e o layout exige.
    extra: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    tenant: Mapped[Tenant] = relationship(back_populates="configuracoes")

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "cnpj_prestador",
            "municipio_ibge",
            "ambiente",
            name="uq_tenant_fiscal_configs_prestador_municipio_ambiente",
            # Sem CNPJ, o prestador é o titular do certificado: uma só por município e ambiente.
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_tenant_fiscal_configs_tenant_ambiente", "tenant_id", "ambiente"),
    )


class TenantCertificate(Base, MixinId, MixinTimestamps):
    """Certificado digital A1 selado com AES-256-GCM.

    O PFX em claro **nunca** é persistido e **nunca** é logado. A coluna
    `pfx_selado` contém apenas o envelope; a abertura acontece em memória, no
    momento da assinatura.
    """

    __tablename__ = "tenant_certificates"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    apelido: Mapped[str] = mapped_column(String(100), nullable=False)
    # CNPJ alfanumérico (julho/2026) cabe aqui: 14 caracteres + margem.
    cnpj: Mapped[str | None] = mapped_column(String(20))
    subject_cn: Mapped[str | None] = mapped_column(String(255))
    emissor: Mapped[str | None] = mapped_column(String(255))
    numero_serie: Mapped[str | None] = mapped_column(String(120))
    valido_de: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valido_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fingerprint_sha256: Mapped[str | None] = mapped_column(String(64))

    pfx_selado: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    senha_selada: Mapped[bytes | None] = mapped_column(LargeBinary)
    ativo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    tenant: Mapped[Tenant] = relationship(back_populates="certificados")

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "fingerprint_sha256", name="uq_tenant_certificates_tenant_fingerprint"
        ),
        Index("ix_tenant_certificates_tenant_ativo", "tenant_id", "ativo"),
        Index("ix_tenant_certificates_valido_ate", "valido_ate"),
    )
