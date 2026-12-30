"""Fatura, documento fiscal e evento.

Separar `Invoice` (a intenção de negócio: cobrar por um serviço) de
`FiscalDocument` (o documento fiscal que existe ou não) resolve três problemas:

- idempotência fica na fatura, que é o que o parceiro reenvia;
- uma fatura pode gerar mais de um documento (reenvio, substituição, nota de
  correção), sem perder o vínculo;
- o XML autorizado é imutável e mora no documento, não na fatura.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
from app.db.models.consumidor import consumidor_de_origem
from app.db.models.enums import (
    AmbienteFiscal,
    OrigemFatura,
    StatusFatura,
    TipoDocumento,
    coluna_enum,
)


class Invoice(Base, MixinId, MixinTimestamps):
    """Intenção de emitir documento fiscal para um serviço prestado."""

    __tablename__ = "invoices"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    #: Consumidor que criou a fatura (0045): decide se o vinculado recebe o aviso da nota no webhook dele.
    consumidor_id: Mapped[uuid.UUID | None] = consumidor_de_origem()

    #: Chave de idempotência por tenant. Reenvio do parceiro devolve a mesma
    #: fatura em vez de criar nota duplicada.
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)

    status: Mapped[StatusFatura] = mapped_column(
        coluna_enum(StatusFatura, nome="status_fatura"),
        nullable=False,
        default=StatusFatura.PENDENTE,
        server_default=StatusFatura.PENDENTE.value,
    )
    tipo_documento: Mapped[TipoDocumento] = mapped_column(
        coluna_enum(TipoDocumento, nome="tipo_documento"),
        nullable=False,
        default=TipoDocumento.NFSE,
        server_default=TipoDocumento.NFSE.value,
    )
    origem: Mapped[OrigemFatura] = mapped_column(
        coluna_enum(OrigemFatura, nome="origem_fatura"),
        nullable=False,
        default=OrigemFatura.API,
        server_default=OrigemFatura.API.value,
    )
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_fatura"),
        nullable=False,
        default=AmbienteFiscal.HOMOLOGACAO,
        server_default=AmbienteFiscal.HOMOLOGACAO.value,
    )

    valor_servico: Mapped[Decimal] = mapped_column(Numeric(15, 2), nullable=False)
    valor_desconto: Mapped[Decimal] = mapped_column(
        Numeric(15, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    descricao_servico: Mapped[str] = mapped_column(Text, nullable=False)
    competencia: Mapped[str | None] = mapped_column(String(7))  # AAAA-MM

    # Documento do tomador: aceita CNPJ alfanumérico, então sem CHECK numérico.
    tomador_documento: Mapped[str | None] = mapped_column(String(20))
    tomador_nome: Mapped[str | None] = mapped_column(String(200))
    tomador_email: Mapped[str | None] = mapped_column(String(255))

    #: Identificador no sistema de origem (id da venda no DZ23, do atendimento no
    #: Brizu). Serve para reconciliar, não para deduplicar — deduplicar é papel da
    #: `idempotency_key`.
    referencia_externa: Mapped[str | None] = mapped_column(String(255))

    #: Carga completa recebida, preservada para auditoria e reprocessamento.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    erro: Mapped[str | None] = mapped_column(Text)
    processada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    documentos: Mapped[list[FiscalDocument]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", lazy="selectin"
    )
    eventos: Mapped[list[InvoiceEvent]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_invoices_tenant_idempotency_key"),
        Index("ix_invoices_tenant_status", "tenant_id", "status"),
        Index("ix_invoices_tenant_referencia", "tenant_id", "referencia_externa"),
        Index("ix_invoices_tenant_competencia", "tenant_id", "competencia"),
        # A fatura que substitui outra, achada pela substituída (`app.contrato_v2.venda`, `app.nfse.substituicao`).
        Index(
            "ix_invoices_tenant_substitui",
            "tenant_id",
            text("(payload ->> 'substitui_invoice_id')"),
            postgresql_where=text("payload ->> 'substitui_invoice_id' IS NOT NULL"),
        ),
    )


#: A chave que o documento substitui, lida do XML assinado: `infCteSub/chCte` (CT-e, CT-e OS) e `gSub/ch*` (NFCom, NFAg,
#: NFGás, NF3e). Literal, sem parâmetro: o PostgreSQL só usa o índice da migration 0098 com a mesma expressão.
CHAVE_SUBSTITUIDA = "substring(xml_assinado, 'Sub><ch[A-Za-z0-9]+>([^<]{1,60})<')"


class FiscalDocument(Base, MixinId, MixinTimestamps):
    """Documento fiscal efetivamente gerado e/ou autorizado."""

    __tablename__ = "fiscal_documents"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        index=True,
    )

    tipo_documento: Mapped[TipoDocumento] = mapped_column(
        coluna_enum(TipoDocumento, nome="tipo_documento_fiscal"),
        nullable=False,
        default=TipoDocumento.NFSE,
        server_default=TipoDocumento.NFSE.value,
    )
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_documento"),
        nullable=False,
        default=AmbienteFiscal.HOMOLOGACAO,
        server_default=AmbienteFiscal.HOMOLOGACAO.value,
    )

    #: Chave de acesso. NF-e/CT-e têm 44 dígitos; a NFS-e nacional usa outro
    #: identificador (o Id da DPS tem 45 posições). Por isso a coluna é texto
    #: largo e o tipo é que define a validação — nunca um CHECK de 44 dígitos.
    chave: Mapped[str | None] = mapped_column(String(60))
    numero: Mapped[str | None] = mapped_column(String(20))
    serie: Mapped[str | None] = mapped_column(String(5))
    #: Número do recibo do lote assíncrono (`nRec`), nunca um protocolo.
    recibo: Mapped[str | None] = mapped_column(String(15))
    protocolo: Mapped[str | None] = mapped_column(String(60))

    #: `cStat`/código de retorno do provedor, quando houver.
    codigo_status: Mapped[str | None] = mapped_column(String(10))
    mensagem_status: Mapped[str | None] = mapped_column(String(500))

    xml_assinado: Mapped[str | None] = mapped_column(Text)
    xml_autorizado: Mapped[str | None] = mapped_column(Text)
    resposta_bruta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    emitido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: MDF-e encerrado (evento 110112 aceito): a partir daqui o MOC MDF-e 3.00b recusa cancelamento e inclusões
    #: (rejeição 609). Mesmo tratamento de `cancelado_em`: marcado só com aceite do autorizador (migration 0036).
    encerrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    invoice: Mapped[Invoice | None] = relationship(back_populates="documentos")

    __table_args__ = (
        UniqueConstraint("tenant_id", "chave", name="uq_fiscal_documents_tenant_chave"),
        UniqueConstraint("tenant_id", "id", name="uq_fiscal_documents_tenant_id"),
        Index("ix_fiscal_documents_tenant_tipo", "tenant_id", "tipo_documento"),
        Index("ix_fiscal_documents_tenant_emitido", "tenant_id", "emitido_em"),
        Index(
            "ix_fiscal_documents_chave_substituida",
            "tenant_id",
            text(f"({CHAVE_SUBSTITUIDA})"),
            postgresql_where=text(f"{CHAVE_SUBSTITUIDA} IS NOT NULL"),
        ),
    )


class InvoiceEvent(Base, MixinId):
    """Trilha de eventos da fatura: emissão, rejeição, cancelamento, webhook.

    Funciona como log de auditoria consultável. Guarda requisição e resposta
    porque, em disputa fiscal, o que existia no momento da chamada importa.
    """

    __tablename__ = "invoice_events"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("fiscal_documents.id", ondelete="SET NULL"),
    )

    tipo: Mapped[str] = mapped_column(String(40), nullable=False)
    sequencia: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[str | None] = mapped_column(String(40))
    mensagem: Mapped[str | None] = mapped_column(Text)
    xml_evento: Mapped[str | None] = mapped_column(Text)
    requisicao: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resposta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    invoice: Mapped[Invoice] = relationship(back_populates="eventos")

    __table_args__ = (
        Index("ix_invoice_events_tenant_tipo", "tenant_id", "tipo"),
        Index("ix_invoice_events_tenant_created", "tenant_id", "created_at"),
    )


class NfeEvento(Base, MixinId):
    """Evento de NF-e registrado no autorizador (cancelamento 110111, CC-e 110110).

    Guarda o XML assinado **e** o `procEventoNFe` devolvido: é o par que prova o registro. `cStat` e
    `protocolo_evento` ficam em colunas porque a listagem e a auditoria consultam por eles — procurar dentro
    de XML não escala.
    """

    __tablename__ = "nfe_eventos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    fiscal_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("fiscal_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: Código oficial do evento (`110111`, `110110`) — nunca um rótulo nosso.
    tipo_evento: Mapped[str] = mapped_column(String(6), nullable=False)
    sequencia: Mapped[int] = mapped_column(Integer, nullable=False)
    cstat: Mapped[str | None] = mapped_column(String(4))
    motivo: Mapped[str | None] = mapped_column(Text)
    #: 15 posições no CT-e e no MDF-e; 15 ou 17 na NF-e e na NFC-e (`TProt`, migration 0089); 16 na NF3e, NFCom, NFAg, NFGás
    #: e DC-e (`TProt` `[0-9]{16}`, migration 0050).
    protocolo_evento: Mapped[str | None] = mapped_column(String(17))
    xml_evento: Mapped[str | None] = mapped_column(Text)
    proc_evento: Mapped[str | None] = mapped_column(Text)
    #: Tentativa em voo: pendente (`cstat` nulo) com reserva vigente não é reenviada (`app.core.retorno_de_evento`).
    reservado_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Quando começou o último envio desta linha, por qualquer rota, pelo relógio do banco (`retorno_de_evento.reservar`).
    #: Não é zerado: é o que impede a consulta de dar por ausente o evento que acabou de sair. Nulo: versão anterior à 0082.
    ultimo_envio_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "fiscal_document_id",
            "tipo_evento",
            "sequencia",
            name="uq_nfe_eventos_documento_tipo_sequencia",
        ),
        Index("ix_nfe_eventos_tenant_tipo", "tenant_id", "tipo_evento"),
        Index("ix_nfe_eventos_documento", "fiscal_document_id", "created_at"),
    )


class NfeInutilizacao(Base, MixinId):
    """Inutilização de faixa de numeração (modelos 55/65), com o protocolo do autorizador.

    A linha é gravada antes do envio, sem `cstat`: a faixa está na rede ou ficou sem resposta, e os números dela não se
    emitem. A faixa é única por emitente, ambiente, série e ano: duas linhas contariam a mesma história. A de simulação é
    outra: tem o `tpAmb` da homologação e não prova nada dela.
    """

    __tablename__ = "nfe_inutilizacoes"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    cuf: Mapped[str] = mapped_column(String(2), nullable=False)
    ano: Mapped[str] = mapped_column(String(2), nullable=False)
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    modelo: Mapped[str] = mapped_column(String(2), nullable=False)
    serie: Mapped[str] = mapped_column(String(3), nullable=False)
    numero_inicial: Mapped[str] = mapped_column(String(9), nullable=False)
    numero_final: Mapped[str] = mapped_column(String(9), nullable=False)
    justificativa: Mapped[str] = mapped_column(String(255), nullable=False)
    cstat: Mapped[str | None] = mapped_column(String(4))
    motivo: Mapped[str | None] = mapped_column(Text)
    #: `TProt` da NF-e e da NFC-e: 15 posições ou 17 (migration 0089).
    protocolo: Mapped[str | None] = mapped_column(String(17))
    xml_pedido: Mapped[str | None] = mapped_column(Text)
    #: `tpAmb` do pedido, lido dele pelo banco; nulo na linha antiga, gravada sem o pedido.
    ambiente: Mapped[str | None] = mapped_column(
        String(1),
        Computed("\"substring\"(xml_pedido, '<tpAmb>([12])</tpAmb>'::text)", persisted=True),
    )
    #: Pedido de `simulacao` do `/v2`: nenhuma autoridade o recebeu.
    simulada: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    proc_inutilizacao: Mapped[str | None] = mapped_column(Text)
    #: Até quando o envio em andamento vale; nulo sem envio. Vence sozinha se o processo cair.
    reservada_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "cnpj",
            "modelo",
            "serie",
            "ano",
            "numero_inicial",
            "numero_final",
            "ambiente",
            "simulada",
            name="uq_nfe_inutilizacoes_faixa",
        ),
        Index("ix_nfe_inutilizacoes_tenant", "tenant_id", "created_at"),
    )


class DfeDocumento(Base, MixinId, MixinTimestamps):
    """Documento recebido por distribuição DF-e (resumo, nota inteira ou evento).

    O NSU é uma sequência do Ambiente Nacional por interessado e por ambiente: a unicidade é
    `(tenant_id, cnpj, ambiente, nsu)`, e é ela a regra de "sem duplicata sob reprocessamento". Linha gravada antes da
    migration 0088 tem `cnpj` e `ambiente` nulos (identidade desconhecida): é listada, e não serve de prova de nada.
    """

    __tablename__ = "dfe_documentos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    cnpj: Mapped[str | None] = mapped_column(String(14))
    ambiente: Mapped[str | None] = mapped_column(String(1))
    #: NSU com 15 dígitos, como vem no `docZip` (`[0-9]{15}` no leiaute).
    nsu: Mapped[str] = mapped_column(String(15), nullable=False)
    #: `resNFe`, `procNFe`, `resEvento` — o `schema` declarado no `docZip`.
    schema: Mapped[str] = mapped_column(String(40), nullable=False)
    chave: Mapped[str | None] = mapped_column(String(44))
    xml: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        # Sem `NSU` (consulta por chave) fica fora: zero quer dizer "sem número", não um número repetido.
        Index(
            "uq_dfe_documentos_par_nsu",
            "tenant_id",
            "cnpj",
            "ambiente",
            "nsu",
            unique=True,
            postgresql_where=text("nsu <> '000000000000000'"),
        ),
        Index("ix_dfe_documentos_tenant_chave", "tenant_id", "chave"),
    )


class DfeControle(Base, MixinId, MixinTimestamps):
    """Último NSU conhecido de um interessado num ambiente — é o que evita lacuna e repetição.

    Uma linha por `(tenant_id, cnpj, ambiente)`. `ultimo_nsu` é o que o autorizador devolveu em `ultNSU`, não "o maior
    que chegou": quando o autorizador devolve menos do que entregou, a diferença é justamente a lacuna a fechar com
    `consNSU`. A linha com `cnpj` nulo é a de antes da migration 0088, por tenant: não se sabe de quem é o cursor.
    """

    __tablename__ = "dfe_controle"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    cnpj: Mapped[str | None] = mapped_column(String(14))
    ambiente: Mapped[str | None] = mapped_column(String(1))
    ultimo_nsu: Mapped[str] = mapped_column(
        String(15), nullable=False, server_default="000000000000000"
    )
    max_nsu: Mapped[str] = mapped_column(
        String(15), nullable=False, server_default="000000000000000"
    )
    #: Por `ambiente:interessado`: até onde o `distNSU` chegou (`nsu`), quando o AN respondeu (`em`) e a espera própria
    #: (`espera_ate`). A linha é de um par só; a chave repete o par.
    cursores: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    #: Desde quando o pedido é recusado antes de sair por consulta que não é deste tenant, e por quê.
    barrado_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    barrado_motivo: Mapped[str | None] = mapped_column(String(32))
    #: Intervalos de NSU (`{de, ate, ambiente, interessado}`) que a retomada pelo `ultNSU` de um 656 deixou sem buscar.
    intervalos_pulados: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "cnpj", "ambiente", name="uq_dfe_controle_par"),
    )


class NfeManifestacao(Base, MixinId, MixinTimestamps):
    """Manifestação do destinatário (210200, 210210, 210220, 210240) sobre NF-e de terceiro.

    Tabela própria, e não `nfe_eventos`, por um motivo concreto: `nfe_eventos.fiscal_document_id` é
    **NOT NULL** e aponta para documento emitido **por nós**. Manifestação é sobre nota **recebida** — criar um
    `fiscal_document` falso para caber ali seria mentir sobre a origem do documento.

    `UNIQUE (tenant_id, chave, ambiente, tipo_evento, sequencia)` impede registrar duas vezes a mesma manifestação sob
    reprocessamento.
    """

    __tablename__ = "nfe_manifestacoes"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    #: Código oficial (`210200` confirmação, `210210` ciência, `210220` desconhecimento, `210240` não realizada).
    tipo_evento: Mapped[str] = mapped_column(String(6), nullable=False)
    sequencia: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False, default="2")
    #: Nulo: intenção gravada antes da rede, sem desfecho conhecido (`app.nfe.manifestacao_servico`).
    cstat: Mapped[str | None] = mapped_column(String(4))
    motivo: Mapped[str | None] = mapped_column(Text)
    protocolo: Mapped[str | None] = mapped_column(String(20))
    #: Evento assinado, como foi enviado — é o que prova o que pedimos.
    xml_evento: Mapped[str] = mapped_column(Text, nullable=False)
    #: `procEventoNFe` (evento e `retEvento`): a prova do registro. Nulo no 573 e no que veio antes da migration 0081.
    proc_evento: Mapped[str | None] = mapped_column(Text)
    #: Tentativa em voo (`app.core.retorno_de_evento`).
    reservado_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Último envio que pode ter registrado o evento, gravado antes da rede: é a ordem da vigência entre as manifestações.
    enviado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    #: O destinatário declarou querer esta sequência com a anterior em 573, sem prova (`registrar_nova_sequencia`).
    sequencia_declarada: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "chave",
            "ambiente",
            "tipo_evento",
            "sequencia",
            name="uq_nfe_manifestacoes_evento",
        ),
        Index("ix_nfe_manifestacoes_tenant_chave", "tenant_id", "chave"),
    )


class NfeEventoRTC(Base, MixinId, MixinTimestamps):
    """Evento da reforma tributária (RTC) registrado no autorizador, vinculado à NF-e emitida por nós.

    Tabela própria pelo mesmo motivo da manifestação: `nfe_eventos.fiscal_document_id` aponta para documento
    nosso, mas o evento RTC carrega dados que `nfe_eventos` não modela (item, quantidade, valores de IBS/CBS).
    Guardar o XML assinado é o que permite provar o que foi enviado — e é o que a F6 exige como evidência.

    `UNIQUE (tenant_id, chave, tipo_evento, sequencia)` impede registrar o mesmo evento duas vezes em
    reprocessamento.
    """

    __tablename__ = "nfe_eventos_rtc"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    #: `112110`..`112150` (eventos do emitente, os que este motor gera).
    tipo_evento: Mapped[str] = mapped_column(String(6), nullable=False)
    sequencia: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False, default="2")
    cstat: Mapped[str] = mapped_column(String(4), nullable=False)
    motivo: Mapped[str | None] = mapped_column(Text, nullable=True)
    protocolo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    xml_evento: Mapped[str] = mapped_column(Text, nullable=False)

    # Declaração de schema, não estado de instância: a tupla é somente leitura (RUF012).
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "chave", "tipo_evento", "sequencia", name="uq_nfe_eventos_rtc_evento"
        ),
        # Declarado aqui também: sem isto o `alembic check` do CI pede para **remover** o índice que a migration
        # 0022 cria, e a divergência só aparece no CI — o teste local de migration não compara com os modelos.
        Index("ix_nfe_eventos_rtc_tenant_chave", "tenant_id", "chave"),
    )

    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012 - dict literal imutável na prática
