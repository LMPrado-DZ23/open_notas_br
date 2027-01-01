"""Contratos do multiconsumidor (ADR 0015).

Chave em claro aparece **só** nas respostas de emissão (`ConsumidorCriadoOut`, `CredencialConsumidorEmitidaOut`,
`TenantDoConsumidorCriadoOut`, `VinculoCredencialOut`). Nenhuma saída traz hash, e a visão de tenant para o
consumidor não traz o prefixo da chave do dono.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.consumidores.escopos import (
    ESCOPOS_CONSUMIDOR_PADRAO,
    ESCOPOS_DA_EMPRESA,
    ESCOPOS_DELEGADOS,
    EscopoConsumidor,
    EscopoDaEmpresa,
    EscopoDeChaveAdicional,
    EscopoVinculo,
)
from app.consumidores.service import Relacao
from app.contrato_v2.tipos import Estrito
from app.core.ufs import siglas
from app.exportacao.tipos import Direcao, Documento
from app.tenants.schemas import EscopoDeChave, TenantCreate, TenantKeyRotacionadaOut
from app.tenants.service import SOBREPOSICAO_MAXIMA_S
from notasbr.cadastros import cnpj_valido, normalizar_cnpj

_PADRAO_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_PADRAO_RAIZ = re.compile(r"^[0-9A-Z]{8}$")


def _slug(valor: str) -> str:
    normalizado = valor.strip().lower()
    if not _PADRAO_SLUG.match(normalizado):
        raise ValueError(
            "slug deve conter apenas minúsculas, dígitos e hífen, sem começar ou terminar com hífen"
        )
    return normalizado


class ConsumidorCreate(Estrito):
    """Consumidor novo (operação de plataforma).

    Sem `escopos`, a primeira credencial recebe `leitura`, `tenants`, `vinculos`, `credenciais` e `webhooks`. Os demais, como
    `chaves`, só entram quando pedidos.
    """

    slug: str = Field(..., min_length=2, max_length=64, examples=["brizu"])
    nome: str = Field(..., min_length=2, max_length=200, examples=["Brizu"])
    escopos: list[EscopoConsumidor] = Field(default_factory=lambda: list(ESCOPOS_CONSUMIDOR_PADRAO))

    @field_validator("slug")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        return _slug(valor)


class ConsumidorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    nome: str
    status: str
    created_at: datetime
    #: Cota própria por minuto (2ª fatia). Nula = padrão da configuração.
    limite_requisicoes_por_minuto: int | None = None


class ConsumidorAjustadoOut(ConsumidorOut):
    lotes_interrompidos: int = Field(
        description="Lotes deste consumidor, na fila ou em curso, que a mudança de situação parou"
    )


class PaginaConsumidores(BaseModel):
    total: int
    limite: int
    deslocamento: int
    itens: list[ConsumidorOut]


class ConsumidorAjusteIn(Estrito):
    """Ajuste de plataforma: suspender/reativar e definir a cota. Campo ausente não muda; `null` na cota volta ao
    padrão da configuração. Suspender desliga a credencial do consumidor **e** as chaves dos tenants dele."""

    status: Literal["ativo", "suspenso"] | None = None
    limite_requisicoes_por_minuto: int | None = Field(default=None, ge=1, le=1_000_000)


class CredencialConsumidorIn(Estrito):
    """Credencial adicional. `escopos` vazio é aceito e nega tudo — ausência não vira acesso amplo."""

    nome: str = Field(..., min_length=1, max_length=120)
    escopos: list[EscopoConsumidor]
    dias_validade: int | None = Field(default=None, ge=1, le=3650)


class CredencialConsumidorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    nome: str
    prefixo: str
    escopos: list[str]
    expira_em: datetime | None = None
    revogada_em: datetime | None = None
    created_at: datetime


class CredencialConsumidorEmitidaOut(CredencialConsumidorOut):
    chave: str = Field(
        ...,
        description="Chave em claro. Guarde agora: o servidor guarda só o hash e não a exibe de novo.",
    )


class ConsumidorCriadoOut(ConsumidorOut):
    ja_existia: bool = Field(
        default=False,
        description="Repetição com a mesma `Idempotency-Key`: nada foi criado de novo",
    )
    credencial: CredencialConsumidorEmitidaOut | None = Field(
        description=(
            "A primeira credencial. Nula só na repetição, quando a credencial da criação já foi usada, trocada ou passou "
            "de 15 minutos: emita outra em `POST /v1/admin/consumidores/{consumidor_id}/credenciais`"
        )
    )


class SubstituirCredenciaisIn(CredencialConsumidorIn):
    """A credencial nova e o que fazer com o resto."""

    poupar_integracao: bool = Field(
        default=False,
        description=(
            "Mantém a credencial que não tem `credenciais` **e** foi emitida pela plataforma ou por chave de serviço. A emitida "
            "por outra credencial do consumidor cai sempre, e a de origem desconhecida também"
        ),
    )
    revogar_chaves_criadas: bool = Field(
        default=False,
        description=(
            "Corta também as chaves de empresa de `origem: credencial_encerrada`, menos a principal. Sem ele, elas só aparecem"
        ),
    )


OrigemDoDeixado = Annotated[
    Literal["credencial_encerrada", "desconhecida"],
    Field(
        description="`credencial_encerrada`: veio de credencial já encerrada, ou de chave que ela emitiu. `desconhecida`: anterior ao "
        "registro de origem"
    ),
]


class ChaveDeixadaOut(BaseModel):
    """Chave de empresa que valia quando as credenciais foram encerradas."""

    tenant_id: uuid.UUID
    tipo: Literal["principal", "adicional", "anterior", "vinculo"] = Field(
        description="`anterior`: principal trocada, em sobreposição. `vinculo`: a chave do consumidor em empresa de outro dono"
    )
    chave_id: uuid.UUID | None = Field(description="Nulo na principal; no vínculo, o id do vínculo")
    prefixo: str
    origem: OrigemDoDeixado
    revogada: bool = Field(description="Cortada por este pedido")


class VinculoDeixadoOut(BaseModel):
    """Autorização a outro consumidor, ainda de pé, em empresa deste."""

    vinculo_id: uuid.UUID
    tenant_id: uuid.UUID
    origem: OrigemDoDeixado


class WebhookDeixadoOut(BaseModel):
    """Webhook configurado, sem o endereço nem o segredo."""

    tipo: Literal["consumidor", "empresa"]
    tenant_id: uuid.UUID | None = Field(description="Nulo no do consumidor")
    origem: OrigemDoDeixado


class CredenciaisSubstituidasOut(BaseModel):
    consumidor_id: uuid.UUID
    ja_existia: bool = Field(
        description="Repetição: outra credencial no lugar da que ninguém usou. As listas são as da primeira vez"
    )
    credencial: CredencialConsumidorEmitidaOut
    credenciais_encerradas: list[uuid.UUID]
    credenciais_poupadas: list[uuid.UUID]
    chaves: list[ChaveDeixadaOut]
    vinculos_deixados: list[VinculoDeixadoOut] = Field(
        description="Seguem valendo: confira e revogue em `DELETE /v1/me/vinculos/{vinculo_id}`, com a chave da empresa"
    )
    total_vinculos_deixados: int
    webhooks_deixados: list[WebhookDeixadoOut] = Field(
        description="Seguem recebendo avisos: confira o endereço e configure de novo, com `rotacionar_segredo`"
    )
    total_webhooks_deixados: int


class TenantDoConsumidorOut(BaseModel):
    """O tenant como o consumidor o enxerga: `relacao` diz se ele é dono ou vinculado."""

    id: uuid.UUID
    slug: str
    nome: str
    status: str
    relacao: Relacao
    created_at: datetime


class TenantDoConsumidorCriadoOut(TenantDoConsumidorOut):
    ja_existia: bool = Field(
        default=False,
        description="Repetição com a mesma `Idempotency-Key`: nada foi criado de novo",
    )
    api_key: str | None = Field(
        ...,
        description=(
            "Chave do tenant, em claro, exibida uma única vez. Nula só na repetição, quando a chave da criação já foi usada, "
            "trocada ou passou de 15 minutos: gere outra em `POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave`"
        ),
    )
    api_key_prefix: str
    api_key_escopos: list[str] | None = None
    api_key_expira_em: datetime | None = None
    webhook_secret: str | None = None


class TenantDoConsumidorIn(TenantCreate):
    """Empresa nova do consumidor. A chave dela nasce com escopos declarados e sem `producao`, e o prazo nunca passa do
    da credencial que a cria."""

    escopos: list[EscopoDaEmpresa] = Field(
        default_factory=lambda: list(ESCOPOS_DA_EMPRESA),
        min_length=1,
        description="Escopos da chave. Sem o campo: leitura, emissao, eventos e recebidos",
    )
    dias_validade: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="Prazo da chave. Sem o campo, vale o da credencial que cria a empresa",
    )


class ChaveAdicionalIn(Estrito):
    """Chave adicional da empresa. Os três campos são obrigatórios: acesso amplo ou sem prazo é escolha escrita."""

    nome: str = Field(..., min_length=1, max_length=120, examples=["IA do cliente"])
    escopos: list[EscopoDeChaveAdicional] = Field(
        ...,
        min_length=1,
        description=(
            'Só leitura: `["leitura"]`. `webhook` (`/v1/me/webhook` e `/v2/webhooks`) e `cadastro_fiscal` '
            "(`/v1/me/config-fiscal`, sem trocar de ambiente) só entram quando pedidos"
        ),
    )
    dias_validade: int | None = Field(
        ...,
        ge=1,
        le=3650,
        description="`null` = sem prazo próprio: vale o da credencial que cria a chave, se ela tiver",
    )


class ChaveAdicionalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    nome: str
    prefixo: str
    escopos: list[str] | None = None
    expira_em: datetime | None = None
    revogada_em: datetime | None = None
    principal_anterior: bool = Field(
        default=False,
        description="A chave principal que foi trocada e ainda vale até `expira_em` (sobreposição da troca)",
    )
    created_at: datetime


class ChaveAdicionalCriadaOut(ChaveAdicionalOut):
    api_key: str = Field(
        ...,
        description="Chave em claro (`X-API-Key`). Guarde agora: o servidor guarda só o hash e não a exibe de novo.",
    )


class ChavePrincipalOut(BaseModel):
    """A chave principal da empresa, sem segredo."""

    prefixo: str
    escopos: list[str] | None = Field(description="Nulo = chave antiga, sem escopos declarados")
    expira_em: datetime | None
    revogada_em: datetime | None


class ChavesDaEmpresaOut(BaseModel):
    principal: ChavePrincipalOut
    adicionais: list[ChaveAdicionalOut]
    registro_pendente: bool = Field(
        description=(
            "Há revogação já feita que ainda não entrou na trilha. O acesso está cortado do mesmo jeito; a próxima criação, "
            "troca ou revogação de chave completa o registro"
        )
    )


class TrocarChaveIn(Estrito):
    """Troca da chave principal pelo consumidor dono, sem a atual. O que for omitido é herdado."""

    escopos: list[EscopoDeChave] | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sem o campo, os da atual; se ela não tem escopos declarados, `leitura`, `emissao`, `eventos` e `recebidos`. "
            "`producao` só é aceito se a atual já tem, e só passa adiante com ela em vigor; vencida ou revogada, a nova sai "
            "sem `producao` e `producao_retirada` diz isso"
        ),
    )
    dias_validade: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description=(
            "Sem o campo, o prazo da atual (vencida: `422`). `null` = sem prazo próprio. Com `producao`, o vencimento nunca "
            "passa do da atual: `null` fica com o dela, e mais que isso é `403`"
        ),
    )
    sobreposicao_segundos: int = Field(
        default=0,
        ge=0,
        le=SOBREPOSICAO_MAXIMA_S,
        description=(
            "Por quanto tempo a chave anterior ainda opera documentos. Ela não administra a empresa nem troca chave nesse "
            "intervalo. Sem o campo, deixa de valer na hora"
        ),
    )


class ChaveTrocadaOut(TenantKeyRotacionadaOut):
    chave_anterior_valida_ate: datetime | None = None
    producao_retirada: bool = Field(
        default=False,
        description=(
            "A anterior tinha `producao` (ou não tinha escopos declarados) e a nova não tem. Quem a concede de novo é a "
            "plataforma"
        ),
    )


class EmpresaIn(Estrito):
    """Empresa pelo CNPJ raiz (8 posições; alfanumérico a partir de julho/2026)."""

    cnpj_raiz: str = Field(..., min_length=8, max_length=10, examples=["11222333"])
    nome: str = Field(..., min_length=2, max_length=200)

    @field_validator("cnpj_raiz")
    @classmethod
    def _raiz(cls, valor: str) -> str:
        normalizado = normalizar_cnpj(valor)
        if not _PADRAO_RAIZ.match(normalizado):
            raise ValueError("cnpj_raiz deve ter 8 posições (dígitos ou letras maiúsculas)")
        return normalizado


class EmpresaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    cnpj_raiz: str
    nome: str
    created_at: datetime


class EstabelecimentoIn(Estrito):
    cnpj: str = Field(..., min_length=14, max_length=18, examples=["11222333000181"])
    nome: str | None = Field(default=None, max_length=200)
    uf: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("cnpj")
    @classmethod
    def _cnpj(cls, valor: str) -> str:
        if not cnpj_valido(valor):
            raise ValueError("cnpj inválido (dígito verificador)")
        return normalizar_cnpj(valor)

    @field_validator("uf")
    @classmethod
    def _uf(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        if valor.upper() not in siglas():
            raise ValueError("uf desconhecida")
        return valor.upper()


class EstabelecimentoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    empresa_id: uuid.UUID
    cnpj: str
    nome: str | None = None
    uf: str | None = None
    created_at: datetime


class DelegacaoIn(Estrito):
    """Acesso delegado (o "módulo do contador", ADR 0025): o que o terceiro pode ler e exportar.

    Sem `inicio`/`fim`, qualquer período; com eles, a exportação pedida precisa caber na janela.
    """

    documentos: list[Documento] = Field(..., min_length=1)
    direcoes: list[Direcao] = Field(..., min_length=1)
    inicio: AwareDatetime | None = None
    fim: AwareDatetime | None = None

    @model_validator(mode="after")
    def _validar_janela(self) -> Self:
        if self.inicio is not None and self.fim is not None and self.fim < self.inicio:
            raise ValueError("`fim` da delegação é anterior ao `inicio`")
        return self

    def para_banco(self) -> dict[str, object]:
        return {
            "documentos": sorted(set(self.documentos)),
            "direcoes": sorted(set(self.direcoes)),
            "inicio": self.inicio.astimezone(UTC).isoformat() if self.inicio else None,
            "fim": self.fim.astimezone(UTC).isoformat() if self.fim else None,
        }


class VinculoIn(Estrito):
    """O tenant autoriza outro consumidor. `escopos` precisa de pelo menos um: vínculo sem escopo não serve.

    Com `delegacao`, é **acesso delegado** (ADR 0025): só `leitura` e `exportacao`, só as rotas de exportação, só os
    documentos, direções e período da delegação. `exportacao` exige `delegacao`. `expira_em` vale para qualquer
    vínculo: vencido, a credencial deixa de autenticar.
    """

    consumidor: str = Field(..., min_length=2, max_length=64, examples=["brizu"])
    escopos: list[EscopoVinculo] = Field(..., min_length=1)
    expira_em: AwareDatetime | None = Field(
        default=None, description="Prazo do vínculo; vencido, a credencial deixa de valer"
    )
    delegacao: DelegacaoIn | None = None

    @field_validator("consumidor")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        return _slug(valor)

    @field_validator("expira_em")
    @classmethod
    def _validar_prazo(cls, valor: AwareDatetime | None) -> AwareDatetime | None:
        if valor is not None and valor <= datetime.now(UTC):
            raise ValueError("`expira_em` precisa estar no futuro")
        return valor

    @model_validator(mode="after")
    def _validar_delegacao(self) -> Self:
        if self.delegacao is not None:
            fora = sorted(set(self.escopos) - ESCOPOS_DELEGADOS)
            if fora:
                raise ValueError(
                    "acesso delegado só aceita os escopos `leitura` e `exportacao`; recusados: "
                    + ", ".join(fora)
                )
        elif "exportacao" in self.escopos:
            raise ValueError(
                "o escopo `exportacao` só existe no acesso delegado: informe `delegacao`"
            )
        return self


class VinculoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    consumidor_id: uuid.UUID | None = Field(
        description=(
            "Para o tenant, nulo até o consumidor emitir a credencial do vínculo: antes disso, a autorização não diz se o "
            "identificador informado existe"
        )
    )
    consumidor: str | None = Field(
        default=None, description="Identificador do consumidor, como o tenant o informou"
    )
    escopos: list[str]
    autorizado_por: str
    created_at: datetime
    revogado_em: datetime | None = None
    chave_prefixo: str | None = None
    chave_emitida_em: datetime | None = None
    expira_em: datetime | None = None
    delegacao: dict[str, object] | None = None


class AcessoRevogadoOut(BaseModel):
    tenant_id: uuid.UUID
    chaves_encerradas: int = Field(
        description="Chaves que caíram além da principal: adicionais e anteriores ainda em sobreposição"
    )
    vinculos_encerrados: list[VinculoOut]
    vinculos_ativos: list[VinculoOut] = Field(
        description="Autorizações a outros consumidores que **continuam valendo**; `encerrar_vinculos=true` as encerra"
    )
    lotes_interrompidos: int = Field(
        description="Lotes pedidos pelo acesso cortado que estavam na fila ou em curso: as linhas ainda não emitidas não serão"
    )
    producao_retirada: bool = Field(
        description="Caiu chave que valia e tinha `producao`: a empresa parou de emitir em produção"
    )
    registro_pendente: bool = Field(
        description=(
            "O acesso está cortado, mas a trilha não respondeu a tempo. Repita a chamada: ela só completa o registro, com "
            "o autor da primeira"
        )
    )


class VinculoCredencialOut(VinculoOut):
    api_key: str = Field(
        ...,
        description=(
            "Chave de tenant (X-API-Key) deste consumidor para o tenant vinculado, exibida uma única vez. Emitir "
            "de novo invalida a anterior."
        ),
    )


class UsoItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dia: date
    tenant_id: uuid.UUID | None = None
    operacao: str
    total: int


class RelatorioUsoOut(BaseModel):
    consumidor_id: uuid.UUID
    inicio: date
    fim: date
    total_leitura: int
    total_escrita: int
    itens: list[UsoItemOut]


class EventoAuditoriaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID | None = None
    acao: str
    recurso_tipo: str
    recurso_id: str | None = None
    ator: str
    resultado: str | None = None
    criado_em: datetime
