"""Contratos de entrada e saída de tenant.

`TenantCriadoOut` é o **único** lugar onde a API key aparece em claro. Depois
disso, só o prefixo é recuperável — o segredo não é armazenado.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.contrato_v2.tipos import Estrito
from app.core.fiscal import hoje_em_brasilia
from app.db.models.enums import (
    AmbienteFiscal,
    ProvedorFiscal,
    StatusTenant,
)
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    cnpj_alfanumerico,
    cnpj_valido,
    forma_cnpj,
    normalizar_cnpj,
)

#: Slug: minúsculas, dígitos e hífen; não começa nem termina com hífen.
_PADRAO_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


class TenantCreate(Estrito):
    """Dados para abrir uma conta."""

    slug: str = Field(..., min_length=2, max_length=64, examples=["barbearia-centro"])
    nome: str = Field(..., min_length=2, max_length=200, examples=["Barbearia Centro LTDA"])
    email_contato: EmailStr | None = None
    webhook_url: str | None = Field(default=None, max_length=500)

    @field_validator("slug")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        normalizado = valor.strip().lower()
        if not _PADRAO_SLUG.match(normalizado):
            raise ValueError(
                "slug deve conter apenas minúsculas, dígitos e hífen, "
                "sem começar ou terminar com hífen"
            )
        return normalizado

    @field_validator("webhook_url")
    @classmethod
    def _validar_webhook(cls, valor: str | None) -> str | None:
        if valor and not valor.startswith(("http://", "https://")):
            raise ValueError("webhook_url deve começar com http:// ou https://")
        if valor:
            # A mesma regra de SSRF de `POST /v1/me/webhook`: antes, a criação só olhava o esquema e
            # gravava `http://169.254.169.254/...` como destino. A resolução de DNS fica para a
            # entrega, que revalida (`validar_destino_resolvido`).
            from app.webhooks.service import ErroWebhook, validar_destino

            try:
                validar_destino(valor)
            except ErroWebhook as exc:
                raise ValueError(str(exc)) from exc
        return valor


class TenantOut(BaseModel):
    """Visão pública do tenant. Nunca inclui hash nem segredo."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    nome: str
    status: StatusTenant
    email_contato: str | None = None
    api_key_prefix: str
    webhook_url: str | None = None
    created_at: datetime


class TenantCriadoOut(TenantOut):
    """Resposta da criação: inclui a API key em claro, uma única vez."""

    api_key: str = Field(
        ...,
        description=(
            "API key em claro. Guarde agora: o servidor armazena apenas o hash e "
            "não consegue exibir este valor novamente."
        ),
    )
    webhook_secret: str | None = Field(
        default=None,
        description="Segredo HMAC para o webhook do tenant. Também exibido uma única vez.",
    )


EscopoDeChave = Literal["leitura", "emissao", "eventos", "recebidos", "producao"]


class RotacionarChaveIn(Estrito):
    """Parâmetros opcionais da rotação. O que for omitido é herdado da chave atual.

    A chave nova nunca pode mais que a atual: `escopos` cabe nos dela e o prazo não passa do dela. Chave sem escopos
    declarados pode pedir qualquer um, menos `producao`, que só a plataforma concede; lista vazia é "nenhum".

    `escopos`: `leitura` (GET/HEAD/OPTIONS) e `emissao` (escritas). ONB-074 acrescenta três: `eventos` (pede
    eventos do `/v2` sem poder emitir), `recebidos` (manifestação e distribuição de DF-e sem poder emitir) e
    `producao` (exigido, junto com a produção habilitada do tenant, para `ambiente=producao`).
    """

    dias_validade: int | None = Field(default=None, ge=1, le=3650)
    escopos: list[EscopoDeChave] | None = None


class EmitirChaveIn(Estrito):
    """Chave nova emitida pela plataforma para um tenant que já existe. Pode ampliar o que a atual tem.

    Os dois campos são obrigatórios, para ninguém dar acesso amplo por esquecimento: `null` em `escopos` é chave sem
    restrição, e em `dias_validade`, sem prazo. Lista vazia é "nenhum escopo".

    Com a chave de serviço, `escopos` é lista, sem `producao`.
    """

    dias_validade: int | None = Field(ge=1, le=3650)
    escopos: list[EscopoDeChave] | None
    confirmar_perda_de_producao: bool = Field(
        default=False,
        description=(
            "Só a chave de serviço precisa: sem ele, a troca que tiraria `producao` de chave em vigor é "
            "`409 PRODUCAO_SERIA_PERDIDA`"
        ),
    )


class TenantKeyRotacionadaOut(BaseModel):
    """Nova API key após rotação. A anterior deixa de funcionar imediatamente."""

    tenant_id: uuid.UUID
    api_key: str
    api_key_prefix: str
    api_key_expira_em: datetime | None = None
    api_key_escopos: list[str] | None = None


class ChaveEmitidaOut(TenantKeyRotacionadaOut):
    producao_retirada: bool = Field(
        description="A chave que deixou de valer tinha `producao`, e a nova não tem"
    )


class RegimeAnterior(Estrito):
    """Um regime que o prestador já teve, com o primeiro e o último dia."""

    inicio: date
    fim: date
    simples_nacional: bool
    optante_mei: bool = False

    @model_validator(mode="after")
    def _na_ordem(self) -> Self:
        if self.fim < self.inicio:
            raise ValueError("o fim do regime anterior é antes do início")
        return self


class TenantFiscalConfigIn(Estrito):
    """Configuração fiscal de um município para o tenant."""

    municipio_ibge: str = Field(..., min_length=7, max_length=7, pattern=r"^[0-9]{7}$")
    municipio_nome: str | None = Field(default=None, max_length=120)
    uf: str | None = Field(default=None, min_length=2, max_length=2)
    aderente_emissor_nacional: bool = False
    provedor: ProvedorFiscal = ProvedorFiscal.NACIONAL
    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
    regime_tributario: int = Field(
        ge=1,
        le=4,
        description="CRT do prestador: 1 Simples, 2 Simples com excesso de sublimite, 3 regime normal, 4 MEI; declare",
    )
    simples_nacional: bool = Field(
        description=(
            "Optante do Simples Nacional: vira opSimpNac da DPS e OptanteSimplesNacional do RPS; declare, o motor não "
            "presume o regime. Na NFS-e nacional, ME/EPP precisa informar o valor aproximado dos tributos (regra E0712). "
            "Sem `p_tot_trib_sn` no `extra` da configuração fiscal (alíquota nominal da faixa do Simples, 0 a 99,99 com "
            "até 2 casas; FAQ NFS-e v1.5, 20.5; gravado pelo operador, sem campo nesta API), os percentuais saem 0,00 e "
            "a nota informa carga tributária zero ao consumidor."
        ),
    )
    optante_mei: bool = False
    regime_inicio: date | None = Field(
        default=None,
        description=(
            "Desde quando vale o regime atual (`simples_nacional` e `optante_mei`). Sem ela, ele só é conhecido no mês "
            "corrente e a NFS-e com competência de mês anterior é recusada: o motor não presume o regime do passado. "
            "Omitida numa atualização, continua como está, a não ser que o regime mude: aí volta a ser desconhecida."
        ),
    )
    regimes_anteriores: list[RegimeAnterior] | None = Field(
        default=None,
        max_length=50,
        description=(
            "Regimes que o prestador já teve, sem sobreposição, para a NFS-e de competência retroativa. Omitidos numa "
            "atualização, continuam como estão."
        ),
    )
    aliquota_iss: Decimal | None = Field(default=None, ge=0, le=1)
    serie_dps: str = Field(default="1", max_length=5)
    proximo_numero_dps: int = Field(default=1, ge=1)
    #: CNPJ do prestador quando quem assina é procurador (ADR-016). Alfanumérico aceito, gravado na forma canônica;
    #: vazio = mesmo do certificado.
    cnpj_prestador: str | None = Field(default=None, min_length=14, max_length=18)
    inscricao_municipal: str | None = Field(default=None, max_length=30)
    cnae_principal: str | None = Field(default=None, max_length=9)
    codigo_tributacao_nacional: str | None = Field(default=None, max_length=10)

    @field_validator("cnpj_prestador")
    @classmethod
    def _cnpj_canonico(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        canonico = normalizar_cnpj(valor)
        if not forma_cnpj(canonico):
            raise ValueError(f"cnpj_prestador: {MENSAGEM_CNPJ_INVALIDO}")
        # Com letra, o DV precisa conferir; o de dígitos segue como antes (o cadastro nunca o conferiu).
        if cnpj_alfanumerico(canonico) and not cnpj_valido(canonico):
            raise ValueError(
                f"cnpj_prestador: {MENSAGEM_CNPJ_INVALIDO} (dígito verificador não confere)"
            )
        return canonico

    @model_validator(mode="after")
    def _vigencias_do_regime(self) -> Self:
        hoje = hoje_em_brasilia()
        if self.regime_inicio is not None and self.regime_inicio > hoje:
            raise ValueError("regime_inicio é de um regime que já vale: não pode ser data futura")
        anteriores = sorted(self.regimes_anteriores or [], key=lambda periodo: periodo.inicio)
        if any(seguinte.inicio <= periodo.fim for periodo, seguinte in pairwise(anteriores)):
            raise ValueError("regimes_anteriores com períodos sobrepostos")
        if anteriores and anteriores[-1].fim >= (self.regime_inicio or hoje):
            raise ValueError("regimes_anteriores têm de terminar antes do regime atual")
        return self

    @field_validator("uf")
    @classmethod
    def _uf_maiuscula(cls, valor: str | None) -> str | None:
        return valor.upper() if valor else valor


class TenantFiscalConfigOut(TenantFiscalConfigIn):
    """Configuração fiscal persistida."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")

    id: uuid.UUID
    tenant_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class PaginaTenants(BaseModel):
    """Página de tenants."""

    total: int
    limite: int
    deslocamento: int
    itens: list[TenantOut]
