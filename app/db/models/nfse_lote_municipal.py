"""Lote de RPS enviado ao webservice municipal ABRASF 2.04 (`RecepcionarLoteRps`, assíncrono).

O lote ABRASF é tudo-ou-nada (manual 2.04, 5.2: "um único erro provoca a rejeição de todo o lote") e só
devolve um protocolo: as NFS-e saem depois, em `ConsultarLoteRps`. Esta linha guarda o protocolo e o que
foi enviado para a consulta poder acontecer horas depois, em outra requisição. Ela **não** é autorização:
a nota existe quando o `FiscalDocument` da fatura do item existe.
"""

from __future__ import annotations

import enum
import uuid
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, String, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.enums import AmbienteFiscal, coluna_enum


class StatusLoteMunicipal(enum.StrEnum):
    """Onde o lote está. `ENVIANDO`, `ENVIADO` e `AMBIGUO` aceitam nova consulta ao município."""

    #: A intenção está gravada (com o XML) e o envio começou; a resposta ainda não foi registrada. Se o
    #: processo cair aqui, o município pode ter recebido: a consulta por RPS resolve, nunca um reenvio.
    ENVIANDO = "enviando"

    #: O município devolveu o protocolo; o resultado sai em `ConsultarLoteRps`.
    ENVIADO = "enviado"
    #: Situação 4 do município: todas as NFS-e do lote foram persistidas.
    PROCESSADO = "processado"
    #: O município recusou o lote inteiro (na recepção ou na situação 3 da consulta), ou nada chegou a ser enviado
    #: (o A1 não abriu para o mTLS); a mensagem diz qual.
    REJEITADO = "rejeitado"
    #: A recepção não teve desfecho legível e as consultas por RPS não acharam todas as notas.
    AMBIGUO = "ambiguo"


class NfseLoteMunicipal(Base, MixinId, MixinTimestamps):
    """Um lote de RPS enviado, com o protocolo e os itens (fatura + identificação do RPS)."""

    __tablename__ = "nfse_lotes_municipais"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    codigo_ibge: Mapped[str] = mapped_column(String(7), nullable=False)
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_lote_municipal"), nullable=False
    )
    #: `NumeroLote` do envio: numeração do contribuinte (manual 2.04, 5.2), aqui o número do 1º RPS.
    numero_lote: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[StatusLoteMunicipal] = mapped_column(
        coluna_enum(StatusLoteMunicipal, nome="status_lote_municipal"), nullable=False
    )
    #: `Protocolo` da recepção; ausente enquanto o desfecho do envio é ambíguo.
    protocolo: Mapped[str | None] = mapped_column(String(50))
    #: Última `tsSituacaoLoteRps` lida (1 a 4).
    situacao_municipio: Mapped[str | None] = mapped_column(String(1))
    #: Última mensagem relevante: pendência do município, falha de transporte, divergência ou recusa.
    mensagem: Mapped[str | None] = mapped_column(Text)
    #: `[{"invoice_id", "rps": {"numero", "serie", "tipo"}}]`, na ordem do lote.
    itens: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    #: Pedido original, para recusar a mesma chave de idempotência com outro conteúdo.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: `EnviarLoteRpsEnvio` assinado, como saiu.
    xml_enviado: Mapped[str | None] = mapped_column(Text)
    #: Prestador do lote (CNPJ e inscrição municipal), para consultar sem reabrir a configuração.
    prestador: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_nfse_lotes_municipais_tenant_chave"
        ),
        UniqueConstraint(
            "tenant_id",
            "codigo_ibge",
            "ambiente",
            "numero_lote",
            name="uq_nfse_lotes_municipais_numero",
        ),
    )


__all__ = ["NfseLoteMunicipal", "StatusLoteMunicipal"]
