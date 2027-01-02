"""Multiconsumidor: consumidor → tenant → empresa → estabelecimento, credenciais e vínculos (V7 §10, ADR 0015).

O **consumidor** é o produto que integra o motor (DZ23 Core, DZ23 Barber, Brizu...). Ele fica **acima** do tenant:
cada tenant tem exatamente um consumidor **dono** (`tenants.consumidor_id`), e o tenant continua sendo a fronteira
de isolamento de todo recurso fiscal — certificado, cofre, numeração, documentos e filas são do tenant, não do
consumidor. O consumidor só **chega** a um tenant por dois caminhos, ambos verificados no banco:

1. é o dono (`tenants.consumidor_id = consumidor.id`); ou
2. tem um **vínculo** ativo (`vinculos_consumidor`) que o próprio tenant autorizou com a chave dele.

O vínculo é o que permite à mesma empresa ser atendida por dois consumidores **sem duplicar** certificado, cofre
ou numeração: o segundo consumidor recebe uma credencial própria para o **mesmo** tenant, com escopo próprio,
revogável sem afetar o dono, e cada uso fica atribuído a ele na auditoria e no relatório de uso.

`empresas` e `estabelecimentos` são âncoras de identidade (CNPJ raiz e CNPJ completo), não cadastro mestre: o
consumidor continua enviando os dados fiscais em cada operação (V7 §2). Existem para a hierarquia ser navegável
e para o escopo de autorização (RBAC por empresa/estabelecimento) apontar para algo que existe.

Compatibilidade com quem já usa o `/v1` e o `/v2` (expand-contract, migration 0043): todo tenant que existia passa
a pertencer ao **consumidor padrão**, criado pela própria migration com o id fixo `CONSUMIDOR_PADRAO_ID`; a coluna
nasce com esse valor como `server_default`, então código antigo que insere tenant sem consumidor continua
funcionando durante o deploy. A chave de API de tenant (`X-API-Key`) não muda em nada.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.consumidores import contexto as contexto_consumidor
from app.db.base import Base, MixinId, MixinTimestamps

#: Consumidor ao qual a migration 0043 atribui todo tenant pré-existente. Id fixo e conhecido: é o
#: `server_default` de `tenants.consumidor_id`, o que mantém o `INSERT` de código antigo válido.
CONSUMIDOR_PADRAO_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
CONSUMIDOR_PADRAO_SLUG = "padrao"


def consumidor_de_origem(*, ondelete: str = "SET NULL") -> Mapped[uuid.UUID | None]:
    """Coluna `consumidor_id` de atribuição (migration 0045): o consumidor que originou a linha.

    O valor padrão é o consumidor que a autenticação desta requisição resolveu (`app.consumidores.contexto`), ou o
    que o worker restaurou do trabalho que está processando. Assim os pontos que criam documento, lote ou item de
    DLQ não mudam de assinatura, e nenhum deles pode esquecer a atribuição. Fora de contexto fica nulo.
    """
    return mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("consumidores.id", ondelete=ondelete),
        default=contexto_consumidor.atual,
    )


class StatusConsumidor(enum.StrEnum):
    ATIVO = "ativo"
    SUSPENSO = "suspenso"


class AutorDaSuspensao(enum.StrEnum):
    PLATAFORMA = "plataforma"
    CHAVE_DE_SERVICO = "servico"


class Consumidor(Base, MixinId, MixinTimestamps):
    """Produto integrador. Dono de tenants, credenciais próprias e vínculos autorizados."""

    __tablename__ = "consumidores"

    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=StatusConsumidor.ATIVO.value
    )
    #: Quem suspendeu. Nulo no suspenso = de antes deste registro: vale como da plataforma.
    suspenso_por: Mapped[str | None] = mapped_column(String(16))
    #: O serviço que o administra (`app/db/models/servico.py`). Nulo = só a plataforma.
    servico_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("servicos.id", ondelete="RESTRICT"), index=True
    )
    #: Cota de requisições autenticadas por minuto, somada em todos os tenants que o consumidor opera (dono ou
    #: vinculado). Nula = padrão da configuração (`RATE_LIMIT_POR_MINUTO`, só com `RATE_LIMIT_HABILITADO`);
    #: preenchida vale mesmo com o limitador global desligado. Definida pela plataforma, nunca pelo consumidor.
    limite_requisicoes_por_minuto: Mapped[int | None] = mapped_column(Integer)
    #: Webhook **do consumidor**: recebe os avisos dos documentos que ele criou pela credencial de vínculo. O dono
    #: do tenant continua recebendo tudo no webhook do tenant. Segredo selado como o do tenant (AES-256-GCM, AAD
    #: `consumidor:<id>:webhook`), com o anterior valendo na janela de rotação.
    webhook_url: Mapped[str | None] = mapped_column(String(500))
    #: A credencial que o configurou por último (`app/consumidores/origem.py`).
    webhook_origem: Mapped[str | None] = mapped_column(String(60))
    webhook_secret_selado: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_secret_anterior_selado: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_secret_rotacionado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('ativo', 'suspenso')", name="status"),
        CheckConstraint(
            "limite_requisicoes_por_minuto IS NULL OR limite_requisicoes_por_minuto > 0",
            name="limite_positivo",
        ),
        CheckConstraint("suspenso_por IN ('plataforma', 'servico')", name="suspenso_por"),
    )


class CredencialConsumidor(Base, MixinId, MixinTimestamps):
    """Chave de API **do consumidor** (prefixo `nbc_`). Guardamos só o SHA-256, como a chave de tenant.

    Um consumidor pode ter várias: rotação sem janela de indisponibilidade é emitir a nova e revogar a antiga.
    `escopos` é lista fechada (`app/consumidores/escopos.py`); lista vazia nega tudo.
    """

    __tablename__ = "credenciais_consumidor"

    consumidor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE"), nullable=False
    )
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    prefixo: Mapped[str] = mapped_column(String(16), nullable=False)
    chave_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    escopos: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: O que a emitiu (`app/consumidores/origem.py`).
    origem: Mapped[str | None] = mapped_column(String(60))
    #: Quando autenticou pela primeira vez, mesmo que a requisição tenha sido recusada depois.
    primeiro_uso_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_credenciais_consumidor_consumidor", "consumidor_id"),)


class Empresa(Base, MixinId, MixinTimestamps):
    """Empresa (CNPJ raiz) dentro de um tenant. Âncora de identidade, sem cadastro mestre."""

    __tablename__ = "empresas"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: As 8 primeiras posições do CNPJ (alfanumérico a partir de julho/2026, sempre em caixa alta).
    cnpj_raiz: Mapped[str] = mapped_column(String(8), nullable=False)
    nome: Mapped[str] = mapped_column(String(200), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "cnpj_raiz", name="uq_empresas_tenant_cnpj_raiz"),
        # Alvo da FK composta de `estabelecimentos`: amarra o estabelecimento à empresa **e** ao tenant.
        UniqueConstraint("id", "tenant_id", name="uq_empresas_id_tenant"),
    )


class Estabelecimento(Base, MixinId, MixinTimestamps):
    """Estabelecimento (CNPJ completo) de uma empresa. `tenant_id` repetido de propósito: toda consulta filtra
    por ele sem depender de join, e a FK composta garante que o estabelecimento é da empresa **do mesmo**
    tenant."""

    __tablename__ = "estabelecimentos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    empresa_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    nome: Mapped[str | None] = mapped_column(String(200))
    uf: Mapped[str | None] = mapped_column(String(2))

    __table_args__ = (
        UniqueConstraint("tenant_id", "cnpj", name="uq_estabelecimentos_tenant_cnpj"),
        ForeignKeyConstraint(
            ["empresa_id", "tenant_id"],
            ["empresas.id", "empresas.tenant_id"],
            name="fk_estabelecimentos_empresa_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_estabelecimentos_empresa", "empresa_id"),
        # Alvo da FK composta do escopo de RBAC (`usuario_papeis`, 0045): o papel aponta para estabelecimento do
        # **mesmo** tenant.
        UniqueConstraint("id", "tenant_id", name="uq_estabelecimentos_id_tenant"),
    )


class VinculoConsumidor(Base, MixinId, MixinTimestamps):
    """Autorização explícita de um tenant para que **outro** consumidor opere sobre ele.

    Quem autoriza é o tenant, com a chave dele (o dono dos dados consente); quem recebe a credencial é o
    consumidor vinculado, pela credencial de consumidor. A credencial do vínculo é chave de tenant (prefixo
    `nb_`) com escopo próprio, guardada só como hash. Revogar o vínculo mata a credencial na hora.
    """

    __tablename__ = "vinculos_consumidor"

    consumidor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE")
    )
    #: O identificador pedido quando nenhum consumidor o tem. A autorização fica gravada e não dá acesso a ninguém,
    #: nem a quem vier a usar o identificador depois: a resposta não diz ao tenant se o consumidor existe.
    consumidor_slug: Mapped[str | None] = mapped_column(String(64))
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Escopos de chave de tenant (`leitura`, `emissao`, `eventos`, `recebidos`) concedidos pelo tenant.
    escopos: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    #: Prefixo da credencial do tenant que autorizou (quem consentiu), para a trilha.
    autorizado_por: Mapped[str] = mapped_column(String(16), nullable=False)
    #: O que emitiu a chave que autorizou (`app/consumidores/origem.py`).
    autorizacao_origem: Mapped[str | None] = mapped_column(String(60))
    revogado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chave_prefixo: Mapped[str | None] = mapped_column(String(16))
    chave_hash: Mapped[str | None] = mapped_column(String(64))
    chave_emitida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: O que emitiu a chave (`app/consumidores/origem.py`).
    chave_origem: Mapped[str | None] = mapped_column(String(60))
    #: Prazo do vínculo (ADR 0025): vencido, a credencial deixa de autenticar como se tivesse sido revogada.
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Acesso delegado (o "módulo do contador", ADR 0025): `{"documentos", "direcoes", "inicio", "fim"}`. Com ela,
    #: o vínculo só lê e exporta (escopos `leitura`/`exportacao`) e só alcança as rotas de exportação.
    #: `none_as_null`: sem delegação é SQL `NULL` (não o JSON `null`), que é o que os `CHECK` abaixo testam.
    delegacao: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        # O acesso delegado nunca emite, cancela nem transmite: o banco recusa escopo de escrita nele, e recusa
        # `exportacao` fora dele (exportar sem a restrição de documentos da delegação).
        CheckConstraint(
            "delegacao IS NULL OR NOT (escopos ?| array['emissao', 'eventos', 'recebidos'])",
            name="delegacao_somente_leitura",
        ),
        CheckConstraint(
            "delegacao IS NOT NULL OR NOT (escopos ? 'exportacao')",
            name="exportacao_so_delegada",
        ),
        # Parcial para a revogação não esperar por quem grava exportação do vínculo (`app/db/empresa_travada.py`).
        Index(
            "uq_vinculos_consumidor_chave_hash",
            "chave_hash",
            unique=True,
            postgresql_where=text("chave_hash IS NOT NULL"),
        ),
        # Um vínculo ativo por par: autorizar de novo sem revogar é conflito, não duplicata silenciosa.
        Index(
            "uq_vinculos_consumidor_ativo",
            "consumidor_id",
            "tenant_id",
            unique=True,
            postgresql_where=text("revogado_em IS NULL"),
        ),
        CheckConstraint(
            "(consumidor_id IS NULL) <> (consumidor_slug IS NULL)", name="consumidor_ou_slug"
        ),
        Index(
            "uq_vinculos_consumidor_sem_consumidor",
            "tenant_id",
            "consumidor_slug",
            unique=True,
            postgresql_where=text("revogado_em IS NULL AND consumidor_id IS NULL"),
        ),
        Index("ix_vinculos_consumidor_tenant", "tenant_id"),
    )


class CriacaoIdempotente(Base, MixinId, MixinTimestamps):
    """Criação de empresa ou de consumidor pedida com `Idempotency-Key`: a repetição acha o que já foi criado.

    Da chave de idempotência e do corpo, só o resumo. `consumidor_id` nulo = a plataforma.
    """

    __tablename__ = "criacoes_idempotentes"

    consumidor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE")
    )
    chave_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    impressao: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Da última credencial entregue por esta criação.
    prefixo: Mapped[str] = mapped_column(String(16), nullable=False)
    #: A credencial (id) ou o operador: só ela recebe a reposta.
    pedida_por: Mapped[str] = mapped_column(String(80), nullable=False)
    #: A entregue já chegou em requisição recusada, que não entra no contador de uso.
    em_uso_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    consumidor_criado_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE")
    )

    __table_args__ = (
        UniqueConstraint(
            "consumidor_id",
            "chave_hash",
            name="uq_criacoes_idempotentes_chave",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("(tenant_id IS NULL) <> (consumidor_criado_id IS NULL)", name="um_recurso"),
    )


class EncerramentoDeCredenciais(Base, MixinId, MixinTimestamps):
    """Troca de todas as credenciais do consumidor por uma, pedida com `Idempotency-Key` (`app/consumidores/encerramento.py`).

    Da chave de idempotência e do corpo, só o resumo; do resultado, só ids e prefixos.
    """

    __tablename__ = "encerramentos_credenciais"

    consumidor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE"), nullable=False
    )
    chave_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    impressao: Mapped[str] = mapped_column(String(64), nullable=False)
    #: A última que este pedido emitiu.
    credencial_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("credenciais_consumidor.id", ondelete="CASCADE"),
        nullable=False,
    )
    resultado: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint("consumidor_id", "chave_hash", name="uq_encerramentos_credenciais_chave"),
    )


class UsoConsumidor(Base, MixinId):
    """Contador diário de requisições autenticadas, por consumidor e tenant (relatório de uso).

    `tenant_id` nulo = rota do próprio consumidor (`/v1/consumidor`). A unicidade usa `NULLS NOT DISTINCT`
    (PostgreSQL 15+) para o `ON CONFLICT` somar também essas linhas.
    """

    __tablename__ = "uso_consumidor"

    consumidor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("consumidores.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    dia: Mapped[date] = mapped_column(Date, nullable=False)
    #: `leitura` (GET/HEAD/OPTIONS) ou `escrita` (o resto).
    operacao: Mapped[str] = mapped_column(String(8), nullable=False)
    total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "consumidor_id",
            "tenant_id",
            "dia",
            "operacao",
            name="uq_uso_consumidor_chave",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("operacao IN ('leitura', 'escrita')", name="operacao"),
    )


__all__ = [
    "CONSUMIDOR_PADRAO_ID",
    "CONSUMIDOR_PADRAO_SLUG",
    "AutorDaSuspensao",
    "Consumidor",
    "CredencialConsumidor",
    "CriacaoIdempotente",
    "Empresa",
    "EncerramentoDeCredenciais",
    "Estabelecimento",
    "StatusConsumidor",
    "UsoConsumidor",
    "VinculoConsumidor",
]
