"""Contratos de emissão.

`idempotency_key` é obrigatória e por tenant: é o que impede que um webhook de
pagamento reentregue gere duas notas. Todo o resto do contrato é dado de negócio.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.db.models.enums import AmbienteFiscal, OrigemFatura, StatusFatura


class EmissaoIn(BaseModel):
    """Pedido de emissão de NFS-e.

    Campo desconhecido é **recusado**, não ignorado: sem `extra="forbid"` um
    chamador que envia `{"tomador": {...}}` (objeto aninhado, em vez dos campos
    planos) recebe 201 e a nota sai **sem tomador** — perda silenciosa de dado
    fiscal. Descoberto na primeira emissão real em Produção Restrita; ver
    docs/REFERENCIAS.md §14.
    """

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(
        default=None,
        min_length=8,
        max_length=128,
        description=(
            "Chave única por tenant. Pode vir no body (compatibilidade) ou no header "
            "`Idempotency-Key`; o header tem precedência. Reenvio com a mesma chave "
            "devolve a emissão existente."
        ),
        examples=["dz23-venda-8842"],
    )
    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descricao: str = Field(..., min_length=1, max_length=2000)
    competencia: str | None = Field(
        default=None, pattern=r"^\d{4}-\d{2}$", description="AAAA-MM; vazio usa a data atual"
    )
    tomador_documento: str | None = Field(default=None, max_length=20)
    tomador_nome: str | None = Field(default=None, max_length=200)
    tomador_email: EmailStr | None = None
    referencia_externa: str | None = Field(
        default=None,
        max_length=255,
        description="Id no sistema de origem (venda no DZ23, atendimento no Brizu).",
    )
    origem: OrigemFatura = OrigemFatura.API
    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
    municipio_ibge: str | None = Field(
        default=None,
        pattern=r"^\d{7}$",
        description=(
            "Município de incidência (7 dígitos). Obrigatório quando o tenant tem "
            "configuração fiscal para mais de um município no mesmo ambiente: a nota "
            "não escolhe município por conta própria."
        ),
    )

    @field_validator("referencia_externa")
    @classmethod
    def _referencia_nao_vazia(cls, valor: str | None) -> str | None:
        if valor is not None and not valor.strip():
            return None
        return valor


class DocumentoOut(BaseModel):
    """Documento fiscal gerado."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tipo_documento: str
    ambiente: str
    chave: str | None = None
    emitido_em: datetime | None = None
    tem_xml_autorizado: bool = False


class EmissaoOut(BaseModel):
    """Resultado de uma emissão."""

    invoice_id: uuid.UUID
    status: StatusFatura
    valor: Decimal
    idempotency_key: str
    documento: DocumentoOut | None = None
    chave: str | None = None
    erro: str | None = None
    ja_existia: bool = Field(
        default=False, description="True quando a idempotency_key já tinha sido processada."
    )


class SubstituicaoIn(BaseModel):
    """Substituição de NFS-e: o serviço da nota nova (a substituta) e o motivo da troca.

    Contrato único de `POST /v1/emissoes/{id}/substituicao`, para a NFS-e nacional e a municipal ABRASF 2.04: os
    campos de negócio são os de `EmissaoIn`; o ambiente, o município e o prestador são os da nota substituída.
    O domínio de `codigo_cancelamento` depende do leiaute da nota substituída e é conferido por ele.
    """

    model_config = ConfigDict(extra="forbid")

    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descricao: str = Field(..., min_length=1, max_length=2000)
    competencia: str | None = Field(
        default=None,
        pattern=r"^[0-9]{4}-[0-9]{2}$",
        description=(
            "AAAA-MM. NFS-e nacional: a substituta mantém a competência da substituída (regras E0059 a E0064 do "
            "Anexo I); vazio usa a dela, e outro mês é recusado."
        ),
    )
    tomador_documento: str | None = Field(default=None, max_length=20)
    tomador_nome: str | None = Field(default=None, max_length=200)
    tomador_email: EmailStr | None = None
    referencia_externa: str | None = Field(default=None, max_length=255)
    codigo_cancelamento: str = Field(
        ...,
        pattern=r"^(0[1-5]|99|[1-5])$",
        description=(
            "NFS-e nacional: `cMotivo` da substituição (`TSCodJustSubst`): 01 desenquadramento do Simples "
            "Nacional, 02 enquadramento no Simples Nacional, 03 inclusão retroativa de imunidade/isenção, 04 "
            "exclusão retroativa de imunidade/isenção, 05 rejeição pelo tomador ou intermediário responsável pelo "
            "recolhimento, 99 outros. NFS-e municipal ABRASF 2.04: `tsCodigoCancelamentoNfse` de 1 a 5."
        ),
        examples=["99"],
    )
    motivo: str | None = Field(
        default=None,
        min_length=15,
        max_length=255,
        description="NFS-e nacional: `xMotivo` (15 a 255 caracteres), obrigatório com `codigo_cancelamento` 99.",
    )


class VinculoSubstituicaoOut(BaseModel):
    """As duas pontas de uma substituição, vistas de qualquer uma delas."""

    substitui_invoice_id: uuid.UUID | None = Field(
        default=None, description="Fatura da NFS-e que esta substituiu."
    )
    substitui_chave: str | None = None
    substituida_por_invoice_id: uuid.UUID | None = Field(
        default=None, description="Fatura da NFS-e que substituiu esta."
    )
    substituida_por_chave: str | None = None
    situacao: str | None = Field(
        default=None,
        description=(
            "`substituida`: o autorizador cancelou esta nota pela substituta; `a_confirmar`: a substituta existe, "
            "mas o cancelamento desta ainda não foi confirmado; `aguardando_autorizador`: a substituta ainda "
            "não tem desfecho."
        ),
    )


class EmissaoDetalheOut(EmissaoOut):
    """Emissão com o XML autorizado, para conferência e download."""

    xml_autorizado: str | None = None
    substituicao: VinculoSubstituicaoOut | None = None
