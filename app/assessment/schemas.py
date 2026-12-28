"""Contratos de apuração e guia."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.contrato_v2.tipos import Estrito
from app.core.competencia import Competencia
from app.db.models.enums import AmbienteFiscal, ProvedorGuia, StatusApuracao


class ApuracaoIn(Estrito):
    """Pedido de consolidação de uma competência."""

    competencia: Competencia = Field(
        ...,
        description="AAAA-MM. Só documentos autorizados na competência entram.",
        examples=["2026-11"],
    )
    provedor: ProvedorGuia = ProvedorGuia.MAN
    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO


class GuiaOut(BaseModel):
    """Guia gerada pelo provedor."""

    provedor: str
    numero: str
    vencimento: date
    valor: str
    linha_digitavel: str | None = None
    observacao: str | None = None
    dados: dict = Field(default_factory=dict)


class PendenciaApuracaoOut(BaseModel):
    """Fatura cujo tributo não pôde ser apurado — o motivo de a apuração estar `pending`."""

    fatura_id: uuid.UUID
    codigo: str = Field(
        ...,
        description=(
            "Código do catálogo de erros: ALIQUOTA_REFERENCIA_AUSENTE, ALIQUOTA_ISS_AUSENTE ou "
            "CALCULO_TRIBUTARIO_INVALIDO."
        ),
    )
    detalhe: str


class FonteAliquotaIbsCbsOut(BaseModel):
    """De onde veio a alíquota de IBS/CBS usada na consolidação — copiada no momento em que ela rodou."""

    origem: Literal["oficial", "informada_pelo_contribuinte", "padrao_do_comunicado"] = Field(
        ...,
        description=(
            "`oficial`: tabela de referência da calculadora da Receita para o ano. "
            "`informada_pelo_contribuinte`: alíquota gravada em PUT /v1/me/aliquotas-ibscbs/{ano}. "
            "`padrao_do_comunicado`: 2027 sem alíquota gravada (CBS 10,4%, Tabela de Alíquotas da CBS e "
            "comunicado conjunto RFB/CGIBS de 23/12/2026; IBS 0,1%)."
        ),
    )
    ano: int
    aliquota_cbs: str = Field(..., description="Fração (0.104 = 10,4%).")
    aliquota_ibs: str = Field(..., description="Fração (0.001 = 0,1%).")
    fonte: str = Field(..., description="Fonte legível: a da tabela oficial ou o ato informado.")
    fonte_ato: str | None = Field(
        None, description="Ato ou norma informado pelo contribuinte; nulo na origem oficial."
    )
    informado_por: str | None = Field(
        None, description="Prefixo da API key que gravou a alíquota; nulo na origem oficial."
    )
    informada_em: datetime | None = Field(
        None,
        description="Última gravação da alíquota informada que a consolidação usou; nulo na origem oficial.",
    )


class AliquotaIbsCbsIn(Estrito):
    """Alíquotas de CBS e IBS de um ano sem referência oficial, com o ato que as sustenta."""

    model_config = ConfigDict(str_strip_whitespace=True)

    aliquota_cbs: Decimal = Field(
        ...,
        ge=0,
        le=1,
        max_digits=7,
        decimal_places=6,
        description="Fração de 0 a 1 (0.104 = 10,4%), até 6 casas.",
        examples=["0.104"],
    )
    aliquota_ibs: Decimal = Field(
        ...,
        ge=0,
        le=1,
        max_digits=7,
        decimal_places=6,
        description="Fração de 0 a 1 (0.001 = 0,1%), até 6 casas. IBS consolidado (UF + município).",
        examples=["0.001"],
    )
    fonte_ato: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Ato ou norma que sustenta as alíquotas (lei, resolução, ato do Senado). Obrigatório.",
        examples=["LC 214/2025, art. 294, III, a"],
    )


class AliquotaIbsCbsOut(BaseModel):
    """Alíquota de IBS/CBS informada pelo tenant para um ano."""

    ano: int
    aliquota_cbs: str
    aliquota_ibs: str
    fonte_ato: str
    informado_por: str = Field(..., description="Prefixo da API key que gravou por último.")
    ignorada_pela_referencia_oficial: bool = Field(
        ...,
        description=(
            "Verdadeiro quando o ano passou a ter referência oficial depois da gravação: a apuração usa a "
            "oficial e este registro fica sem efeito."
        ),
    )
    created_at: datetime
    updated_at: datetime


class ApuracaoOut(BaseModel):
    """Apuração consolidada."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    competencia: str
    provedor: ProvedorGuia
    status: StatusApuracao
    total_servicos: str = Field(
        ...,
        description=(
            "Soma do valor dos serviços prestados. A NFS-e de importação de serviço (`tpEmit` 2 e 3) fica de fora: quem a "
            "emite comprou o serviço."
        ),
    )
    total_iss: str | None = Field(
        ...,
        description=(
            "Nulo quando `status` é `pending` e alguma fatura tem ISS indeterminado (desconto acima do valor "
            "do serviço: base de ISS negativa; ou município sem alíquota de ISS configurada: "
            "ALIQUOTA_ISS_AUSENTE; ver `pendencias`). Somar o ISS negativo reduziria o das outras faturas, e "
            "o da alíquota ausente não é zero; nunca 0,00 no lugar."
        ),
    )
    total_tributos: str | None = Field(
        ...,
        description=(
            "Nulo quando `status` é `pending`: o IBS/CBS de alguma fatura não pôde ser calculado (ver "
            "`pendencias`), e a soma das outras não é o total da competência. Nunca 0,00 no lugar. Em 01 e 02/2027 é "
            "0.00 apurado: a CBS e o IBS só incidem a partir de 01/03/2027."
        ),
    )
    quantidade_documentos: int
    avisos: list[str] = Field(
        default_factory=list,
        description=(
            "Avisos da consolidação, que não impedem o fechamento: CBS e IBS zerados em 01 e 02/2027, alíquota "
            "padrão de 2027, NFS-e de importação de serviço fora de `total_servicos` e o motivo de cada fatura "
            "pendente."
        ),
    )
    pendencias: list[PendenciaApuracaoOut] = Field(
        default_factory=list,
        description="Faturas que impedem o fechamento. Vazia em apuração fechada.",
    )
    fonte_aliquota_ibscbs: FonteAliquotaIbsCbsOut | None = Field(
        None,
        description=(
            "Origem da alíquota de IBS/CBS usada na consolidação (oficial ou informada pelo contribuinte, com "
            "o ato). Nula quando não havia alíquota para o ano (apuração pendente), em 01 e 02/2027 (sem incidência) ou na apuração consolidada "
            "antes deste campo existir. Mudar a alíquota depois não altera este registro: só reconsolidar."
        ),
    )
    guia_numero: str | None = None
    vencimento: date | None = None
    linha_digitavel: str | None = None
    erro: str | None = None
    created_at: datetime
    updated_at: datetime


class ApuracaoDetalheOut(ApuracaoOut):
    """Apuração com o payload de auditoria (avisos, alíquota usada, faturas)."""

    payload: dict | None = None
