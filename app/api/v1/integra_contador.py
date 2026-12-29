"""Integra Contador (Serpro) — credencial do contrato e PGDAS-D (`/v1/me/integra-contador`, `/v1/integra-contador`).

Só o dono do tenant: `/v1/me` e `/v1/integra-contador` estão em `app.api.deps.ROTAS_SO_DO_DONO` (a credencial de
vínculo recebe 403). A chave do dono passa pelo escopo de sempre: `GET` exige `leitura`, `POST` exige `emissao`, e
`ambiente=producao` exige ainda o modelo `integra-contador` habilitado pelo operador e o escopo `producao`
(`exigir_producao_habilitada`). Desenho em `docs/adr/0042-conector-integra-contador.md`.

- `ambiente=simulacao`: o simulador em processo (`app.integra_contador.simulador`), com prova marcada como
  sintética; bloqueado fora de teste como toda simulação fiscal (`SIMULACAO_FISCAL_HABILITADA`).
- `ambiente=producao`: o gateway real, com a credencial do cofre e o e-CNPJ do contratante em mTLS. Sem credencial
  configurada a recusa é `INTEGRA_CONTADOR_CREDENCIAL_AUSENTE`, antes de qualquer conexão.
- **declarar** é ato oficial perante a Receita: exige `confirmacao` com o CNPJ e o período do próprio pedido,
  `Idempotency-Key`, e em produção a chave `INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA` (desligada por padrão). O
  motor sempre manda `indicadorComparacao=true`: a Receita só transmite se o valor devido for igual ao conferido.
- resposta perdida (`INTEGRA_CONTADOR_RESULTADO_INDETERMINADO`) só se resolve em
  `POST /v1/integra-contador/operacoes/{id}/reconciliar`, que consulta e nunca reenvia.

Consultas e a guia são cobradas pelo Serpro por requisição (D37); o `/calculo` também (é o caminho `/Declarar`).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import reconferir_credencial, tenant_atual
from app.api.v1.tributario import erro_do_simples
from app.contrato_v2.pedido import hash_canonico
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, OrigemErro, definicao
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.core.identificadores import REGEX_CNPJ
from app.db.models.integra_contador import (
    CredencialIntegraContador,
    LimiteIntegraContador,
    OperacaoIntegraContador,
)
from app.db.models.tenant import Tenant
from app.db.session import get_session, obter_sessionmaker
from app.integra_contador import catalogo, conferencia_simples, consumo, contratos, pgdasd
from app.integra_contador import servico as integra
from app.integra_contador.cliente import Identificacao, Resposta
from app.integra_contador.identificadores import Cnpj, Ni, exigir_numerico
from app.tributario.simples import ErroSimples
from notasbr.cadastros import cnpj_valido, normalizar_cnpj

router = APIRouter(tags=["integra-contador"])

ROTA_CREDENCIAL = "/me/integra-contador/credencial"
PREFIXO = "/integra-contador"

Ambiente = Literal["simulacao", "producao"]
Periodo = Annotated[str, StringConstraints(pattern=r"^20[0-9]{2}(0[1-9]|1[0-2])$")]
NumeroDe17 = Annotated[str, StringConstraints(pattern=r"^[0-9]{17}$")]


def obter_fabrica_transporte() -> integra.FabricaTransporte:
    """O transporte do gateway real. Teste sobrescreve esta dependência; nada aqui abre rede sem credencial."""
    return integra.transporte_real


# -- esquemas ---------------------------------------------------------------------------------------------------


class IntegraCredencialIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contratante_cnpj: str = Field(
        description="CNPJ do contratante (o do e-CNPJ usado na contratação)"
    )
    #: `SecretStr`: o valor não aparece em `repr`, log nem erro de validação.
    consumer_key: SecretStr = Field(min_length=1, max_length=200, description="nunca é devolvida")
    consumer_secret: SecretStr = Field(
        min_length=1, max_length=200, description="nunca é devolvido"
    )


class IntegraCredencialOut(BaseModel):
    configurada: bool
    contratante_cnpj: str | None = None
    atualizada_em: datetime | None = None


class IntegraMensagemOut(BaseModel):
    codigo: str
    texto: str


class IntegraConsultaOut(BaseModel):
    ambiente: Ambiente
    id_servico: str
    mensagens: list[IntegraMensagemOut]
    dados: Any = Field(description="objeto `dados` oficial, decodificado da string JSON")
    resposta_sha256: str = Field(description="sha256 do corpo como chegou")
    http_status: int = Field(
        default=200,
        description="200; 202 ou 204 = em processamento (esperar `tempoEspera`); 304 = em cache (ver `etag`)",
    )
    cabecalhos: dict[str, str] = Field(
        default_factory=dict,
        description="`etag`, `expires` e `cache-control` do Serpro (304 e 204 trazem o conteúdo só aqui)",
    )


class ConferenciaPrevia(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rbt12: Annotated[
        Decimal, Field(gt=0, description="receita bruta dos 12 meses anteriores ao PA")
    ]
    anexos: dict[int, pgdasd.Anexo] = Field(
        description=(
            "anexo de cada `idAtividade` declarada; se não for o da atividade no PGDAS-D, a conferência recusa com "
            "ANEXO_DIVERGENTE. No Fator R (10, 11 e 12) é III ou V, fato do contribuinte"
        )
    )
    sublimite_excedido: bool | None = Field(
        default=None,
        description=(
            "obrigatório para calcular: `false` declara que nem a receita do ano anterior nem a acumulada neste ano "
            "passou do sublimite de ICMS e ISS da UF de nenhum estabelecimento (no ano de início de atividade, o "
            "proporcional). Sem ele a recusa é SUBLIMITE_NAO_INFORMADO; com `true`, ou com RBT12 mais a receita do PA "
            "acima do menor sublimite do ano, SUBLIMITE_EXCEDIDO: informe `conferencia.valores`"
        ),
    )


class Conferencia(BaseModel):
    """Os valores devidos que a Receita tem de calcular igual para transmitir (regra f, `indicadorComparacao`)."""

    model_config = ConfigDict(extra="forbid")

    previa: ConferenciaPrevia | None = Field(
        default=None,
        description=(
            "calcular pelo motor do Simples, uma parcela por item de `receitasAtividade` (apuração segregada, "
            "arredondada por tributo); nas atividades 2 e 5 cada receita traz em `qualificacoesTributarias` a "
            "substituição (8), a monofásica (9) ou a antecipação (10) de cada tributo; o lançamento de ofício (3) só cabe "
            "com auto de infração da receita, e o motor não o confere; nas atividades com retenção do ISS, envie a "
            "qualificação 11 em todas as receitas; o que a fonte não resolve com "
            "os dados do pedido não é conferido, e a recusa diz o motivo"
        ),
    )
    valores: list[pgdasd.ValorDevido] | None = Field(
        default=None, description="valores informados por quem declara, por código de tributo"
    )

    @model_validator(mode="after")
    def _uma_origem(self) -> Conferencia:
        if (self.previa is None) == (self.valores is None):
            raise ValueError("informe exatamente um de `previa` ou `valores`")
        return self


class Confirmacao(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contribuinte: str
    periodo_apuracao: str


class ConfirmacaoAto(BaseModel):
    """Repete o que o ato faz: o contribuinte e a referência (ano-calendário ou período) do próprio pedido."""

    model_config = ConfigDict(extra="forbid")

    contribuinte: str
    referencia: str = Field(description="ano (AAAA) ou período (AAAAMM) do pedido")


class DeclaracaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    contribuinte: Cnpj = Field(description="CNPJ do contribuinte (`cnpjCompleto`)")
    periodo_apuracao: Periodo = Field(description="AAAAMM")
    tipo: Literal["original", "retificadora"]
    declaracao: pgdasd.Declaracao = Field(
        description="objeto `declaracao` oficial, sem `tipoDeclaracao`"
    )
    conferencia: Conferencia
    confirmacao: Confirmacao | None = Field(
        default=None,
        description="obrigatória para transmitir: repete o CNPJ e o período do pedido (ato oficial)",
    )


class DasIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    contribuinte: Cnpj
    tipo: Literal["mensal", "cobranca", "processo", "avulso"] = Field(
        description="GERARDAS12, GERARDASCOBRANCA17, GERARDASPROCESSO18 ou GERARDASAVULSO19"
    )
    periodo_apuracao: Periodo | None = None
    data_consolidacao: Annotated[str, StringConstraints(pattern=r"^[0-9]{8}$")] | None = Field(
        default=None, description="AAAAMMDD (mensal e avulso)"
    )
    numero_processo: Annotated[int, Field(ge=0, le=99999999999999999)] | None = None
    tributos: list[pgdasd.TributoAvulso] | None = Field(default=None, description="só avulso")
    prorrogacao_especial: Annotated[int, Field(ge=1, le=4)] | None = Field(
        default=None, description="só avulso (`dados_de_dominio`, Tipos de Prorrogação Especial)"
    )

    @model_validator(mode="after")
    def _campos_do_tipo(self) -> DasIn:
        exigidos = {
            "mensal": {"periodo_apuracao"},
            "cobranca": {"periodo_apuracao"},
            "processo": {"numero_processo"},
            "avulso": {"periodo_apuracao", "tributos"},
        }[self.tipo]
        permitidos = (
            exigidos
            | {
                "mensal": {"data_consolidacao"},
                "cobranca": set(),
                "processo": set(),
                "avulso": {"data_consolidacao", "prorrogacao_especial"},
            }[self.tipo]
        )
        preenchidos = {
            nome
            for nome in (
                "periodo_apuracao",
                "data_consolidacao",
                "numero_processo",
                "tributos",
                "prorrogacao_especial",
            )
            if getattr(self, nome) is not None
        }
        if exigidos - preenchidos or preenchidos - permitidos:
            raise ValueError(
                f"DAS {self.tipo}: exige {sorted(exigidos)} e aceita também {sorted(permitidos - exigidos)}"
            )
        return self


class IntegraProvaOut(BaseModel):
    sha256: str
    corpo: str = Field(description="resposta da Receita como chegou")


class IntegraOperacaoOut(BaseModel):
    operacao_id: uuid.UUID
    situacao: str = Field(description="enviando, concluida, recusada, nao_enviada ou indeterminada")
    ambiente: str = Field(description="simulacao ou producao")
    id_servico: str
    contribuinte: str
    periodo_apuracao: str | None
    numero_declaracao: str | None
    numero_das: str | None
    http_status: int | None
    codigo_erro: str | None
    mensagens: list[IntegraMensagemOut]
    dados: Any = Field(description="`dados` oficial da resposta que concluiu a operação")
    confirmado_em: datetime | None
    concluido_em: datetime | None
    prova: IntegraProvaOut | None
    aviso: str | None = Field(
        default=None,
        description="presente quando a operação continua sem desfecho depois da consulta",
    )


class IntegraCalculoOut(BaseModel):
    ambiente: Ambiente
    valores_conferidos: list[pgdasd.ValorDevido] = Field(
        description="o que o motor mandou comparar"
    )
    mensagens: list[IntegraMensagemOut]
    dados: Any = Field(description="saída da Receita sem transmissão (`valoresDevidos`)")


# -- saída ------------------------------------------------------------------------------------------------------


def _mensagens(resposta: Resposta) -> list[IntegraMensagemOut]:
    return [IntegraMensagemOut(codigo=m.codigo, texto=m.texto) for m in resposta.mensagens]


def _consulta(
    ambiente: Ambiente, servico: catalogo.Servico, resposta: Resposta
) -> IntegraConsultaOut:
    return IntegraConsultaOut(
        ambiente=ambiente,
        id_servico=servico.id_servico,
        mensagens=_mensagens(resposta),
        dados=resposta.dados,
        resposta_sha256=resposta.corpo_sha256,
        http_status=resposta.http_status,
        cabecalhos={
            nome: valor
            for nome, valor in resposta.cabecalhos.items()
            if nome in CABECALHOS_REPASSADOS
        },
    )


def _dados_da_prova(corpo: str | None) -> Any:
    if corpo is None:
        return None
    dados = json.loads(corpo).get("dados")
    return json.loads(dados) if isinstance(dados, str) else dados


def _operacao(operacao: OperacaoIntegraContador) -> IntegraOperacaoOut:
    # Na indeterminada, `resposta` é só a forma do que veio, para diagnóstico: não é prova.
    corpo = operacao.resposta if operacao.situacao == "concluida" else None
    return IntegraOperacaoOut(
        operacao_id=operacao.id,
        situacao=operacao.situacao,
        ambiente=operacao.ambiente,
        id_servico=operacao.id_servico,
        contribuinte=operacao.contribuinte,
        periodo_apuracao=operacao.periodo_apuracao,
        numero_declaracao=operacao.numero_declaracao,
        numero_das=operacao.numero_das,
        http_status=operacao.http_status,
        codigo_erro=operacao.codigo_erro,
        mensagens=[IntegraMensagemOut(**m) for m in operacao.mensagens or []],
        dados=_dados_da_prova(corpo),
        confirmado_em=operacao.confirmado_em,
        concluido_em=operacao.concluido_em,
        prova=(
            IntegraProvaOut(sha256=operacao.resposta_sha256 or "", corpo=corpo)
            if corpo is not None
            else None
        ),
    )


def _desfecho(operacao: OperacaoIntegraContador) -> IntegraOperacaoOut:
    """Operação já registrada para a chave: concluída volta; recusa e indeterminado voltam como o erro de antes."""
    if operacao.situacao == "concluida":
        return _operacao(operacao)
    if operacao.situacao == "recusada":
        raise ErroDeCliente(
            CodigoErro(str(operacao.codigo_erro)),
            operacao_id=str(operacao.id),
            mensagens=operacao.mensagens or [],
        )
    if operacao.situacao == "enviando":
        # A linha `enviando` é a reserva de uma requisição em voo: esta não envia, e a chamada original decide.
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO, operacao_id=str(operacao.id))
    raise ErroDeCliente(
        CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO, operacao_id=str(operacao.id)
    )


# -- credencial -------------------------------------------------------------------------------------------------


async def _credencial(db: AsyncSession, tenant: Tenant) -> CredencialIntegraContador | None:
    return await db.scalar(
        select(CredencialIntegraContador).where(CredencialIntegraContador.tenant_id == tenant.id)
    )


def _credencial_out(registro: CredencialIntegraContador | None) -> IntegraCredencialOut:
    if registro is None:
        return IntegraCredencialOut(configurada=False)
    return IntegraCredencialOut(
        configurada=True,
        contratante_cnpj=registro.contratante_cnpj,
        atualizada_em=registro.updated_at,
    )


@router.put(
    ROTA_CREDENCIAL,
    response_model=IntegraCredencialOut,
    summary="Grava (ou troca) a credencial do contrato do Integra Contador; consumer key e secret nunca voltam",
    responses={
        422: {"description": "CNPJ do contratante inválido (o segredo recebido não é ecoado)"}
    },
)
async def gravar_credencial(
    dados: IntegraCredencialIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> IntegraCredencialOut:
    cnpj = normalizar_cnpj(dados.contratante_cnpj)
    if not cnpj_valido(cnpj):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="CNPJ do contratante com dígito verificador inválido",
            detalhes=[{"campo": "contratante_cnpj", "esperado": "CNPJ válido"}],
        )
    await travar(db, tenant.id, "integra-contador:credencial")
    registro = await _credencial(db, tenant)
    if registro is None:
        registro = CredencialIntegraContador(tenant_id=tenant.id)
        db.add(registro)
    registro.contratante_cnpj = cnpj
    registro.credencial_selada = integra.selar_credencial(
        settings,
        tenant.id,
        cnpj,
        dados.consumer_key.get_secret_value(),
        dados.consumer_secret.get_secret_value(),
    )
    await auditoria.registrar(
        db,
        acao="integra_contador.credencial.gravar",
        recurso_tipo="integra_contador_credencial",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=cnpj,
        resultado="gravada",
    )
    await db.commit()
    await db.refresh(registro)
    return _credencial_out(registro)


@router.get(
    ROTA_CREDENCIAL,
    response_model=IntegraCredencialOut,
    summary="Diz se a credencial do Integra Contador está configurada e de qual contratante (sem segredo)",
)
async def ler_credencial(
    tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> IntegraCredencialOut:
    return _credencial_out(await _credencial(db, tenant))


@router.delete(
    ROTA_CREDENCIAL,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Apaga a credencial do Integra Contador; idempotente",
)
async def apagar_credencial(
    tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    registro = await _credencial(db, tenant)
    if registro is not None:
        await db.delete(registro)
        await auditoria.registrar(
            db,
            acao="integra_contador.credencial.apagar",
            recurso_tipo="integra_contador_credencial",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=registro.contratante_cnpj,
            resultado="apagada",
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# -- consultas do PGDAS-D ---------------------------------------------------------------------------------------


CABECALHO_CONSUMO = "X-Integra-Contador-Consumo"
#: Cabeçalhos do Serpro que carregam conteúdo (protocolo do SITFIS, token do termo, nova espera).
CABECALHOS_REPASSADOS = frozenset({"etag", "expires", "cache-control"})
CABECALHO_AVISO = "X-Integra-Contador-Aviso"


def _identificacao(numero: str) -> Identificacao:
    numero = exigir_numerico(
        numero
    )  # CNPJ alfanumérico: sem fonte do Serpro, recusa antes de qualquer chamada
    return Identificacao(numero, contratos.tipo_ni(numero))


class _Contexto:
    """Tenant, sessão, configuração e fábrica do transporte de uma rota do Integra Contador.

    Em produção o medidor do tenant (D37) conta cada pedido e devolve o consumo da janela nos cabeçalhos
    `X-Integra-Contador-Consumo` e, a partir do percentual do dono, `X-Integra-Contador-Aviso`.
    """

    def __init__(
        self,
        request: Request,
        response: Response,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        settings: Settings = Depends(get_settings),
        fabrica: integra.FabricaTransporte = Depends(obter_fabrica_transporte),
    ) -> None:
        self.request = request
        self.response = response
        self.tenant = tenant
        self.db = db
        self.settings = settings
        self.fabrica = fabrica

    async def reconferir(self, ambiente: str) -> None:
        """Depois da rede e antes de guardar acesso: a credencial e a habilitação do ambiente, como na entrada."""
        await reconferir_credencial(self.request, self.db)
        integra.exigir_ambiente(cast(Ambiente, ambiente), self.tenant, self.settings)

    def _medido(self, atual: consumo.Consumo) -> None:
        self.response.headers[CABECALHO_CONSUMO] = (
            f"requisicoes={atual.requisicoes}/{atual.limite.teto_requisicoes}; "
            f"custo_centavos={atual.custo_centavos}/{atual.limite.orcamento_centavos}; "
            f"janela={atual.inicio.isoformat()}"
        )
        if atual.aviso is not None:
            self.response.headers[CABECALHO_AVISO] = atual.aviso

    async def chamada(
        self, ambiente: str, contribuinte: str, autor: str | None = None
    ) -> integra.Chamada:
        cliente = await integra.cliente_para(
            self.db,
            self.tenant,
            cast(Ambiente, ambiente),
            self.settings,
            self.fabrica,
            medidor=consumo.MedidorDoTenant(
                self.tenant.id, obter_sessionmaker(), ao_medir=self._medido
            ),
        )
        pronta = await integra.chamada_para(
            self.db,
            self.tenant,
            self.settings,
            cliente,
            _identificacao(contribuinte),
            _identificacao(autor) if autor is not None else None,
        )
        # As leituras da credencial e do termo abriram transação; a rede não pode rodar com ela aberta.
        await self.db.commit()
        return pronta

    async def ler(
        self,
        ambiente: Ambiente,
        servico: catalogo.Servico,
        contribuinte: str,
        dados: dict[str, Any],
        autor: str | None = None,
    ) -> IntegraConsultaOut:
        chamada = await self.chamada(ambiente, contribuinte, autor)
        return _consulta(ambiente, servico, await integra.ler(chamada, servico, dados))


def _exigir_escrita_habilitada(contexto: _Contexto, ambiente: str) -> None:
    """Em produção, `/Declarar` e `/Emitir` gastam (e geram documento ou ato na Receita): só com a chave do
    operador ligada (D38), antes de credencial, preflight de procuração e orçamento."""
    if ambiente == "producao" and not contexto.settings.integra_contador_transmissao_habilitada:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA)


_AMBIENTE = Query(description="simulacao (simulador em processo) ou producao (gateway do Serpro)")
_CONTRIBUINTE = Query(pattern=REGEX_CNPJ, description="CNPJ do contribuinte (só dígitos)")


@router.get(
    f"{PREFIXO}/pgdasd/declaracoes",
    response_model=IntegraConsultaOut,
    summary="Índice das declarações e DAS do PGDAS-D por ano-calendário ou período (CONSDECLARACAO13)",
)
async def consultar_declaracoes(
    ambiente: Ambiente = _AMBIENTE,
    contribuinte: str = _CONTRIBUINTE,
    ano_calendario: Annotated[str | None, Query(pattern=r"^20[0-9]{2}$")] = None,
    periodo_apuracao: Annotated[str | None, Query(pattern=r"^20[0-9]{2}(0[1-9]|1[0-2])$")] = None,
    contexto: _Contexto = Depends(),
) -> IntegraConsultaOut:
    if (ano_calendario is None) == (periodo_apuracao is None):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="informe exatamente um de `ano_calendario` ou `periodo_apuracao` (MSG_ISN_006 e 007)",
        )
    dados = (
        {"anoCalendario": ano_calendario}
        if ano_calendario is not None
        else {"periodoApuracao": periodo_apuracao}
    )
    return await contexto.ler(ambiente, catalogo.CONSULTAR_DECLARACOES, contribuinte, dados)


@router.get(
    f"{PREFIXO}/pgdasd/declaracoes/ultima",
    response_model=IntegraConsultaOut,
    summary="Última declaração e recibo do período, em PDF base64 (CONSULTIMADECREC14)",
)
async def consultar_ultima_declaracao(
    periodo_apuracao: Annotated[str, Query(pattern=r"^20[0-9]{2}(0[1-9]|1[0-2])$")],
    ambiente: Ambiente = _AMBIENTE,
    contribuinte: str = _CONTRIBUINTE,
    contexto: _Contexto = Depends(),
) -> IntegraConsultaOut:
    return await contexto.ler(
        ambiente,
        catalogo.CONSULTAR_ULTIMA_DECLARACAO,
        contribuinte,
        {"periodoApuracao": periodo_apuracao},
    )


@router.get(
    f"{PREFIXO}/pgdasd/declaracoes/{{numero_declaracao}}",
    response_model=IntegraConsultaOut,
    summary="Declaração e recibo pelo número, em PDF base64 (CONSDECREC15)",
)
async def consultar_declaracao(
    numero_declaracao: NumeroDe17 = Path(),
    ambiente: Ambiente = _AMBIENTE,
    contribuinte: str = _CONTRIBUINTE,
    contexto: _Contexto = Depends(),
) -> IntegraConsultaOut:
    return await contexto.ler(
        ambiente,
        catalogo.CONSULTAR_DECLARACAO,
        contribuinte,
        {"numeroDeclaracao": numero_declaracao},
    )


@router.get(
    f"{PREFIXO}/pgdasd/das/{{numero_das}}/extrato",
    response_model=IntegraConsultaOut,
    summary="Extrato do DAS, em PDF base64 (CONSEXTRATO16)",
)
async def consultar_extrato_das(
    numero_das: NumeroDe17 = Path(),
    ambiente: Ambiente = _AMBIENTE,
    contribuinte: str = _CONTRIBUINTE,
    contexto: _Contexto = Depends(),
) -> IntegraConsultaOut:
    return await contexto.ler(
        ambiente, catalogo.CONSULTAR_EXTRATO_DAS, contribuinte, {"numeroDas": numero_das}
    )


# -- declaração -------------------------------------------------------------------------------------------------


def _valores(pedido: DeclaracaoIn) -> list[pgdasd.ValorDevido]:
    conferencia = pedido.conferencia
    if conferencia.previa is None:
        return list(conferencia.valores or [])
    try:
        return conferencia_simples.valores_devidos(
            pa=int(pedido.periodo_apuracao),
            declaracao=pedido.declaracao,
            rbt12=conferencia.previa.rbt12,
            anexos=conferencia.previa.anexos,
            sublimite_excedido=conferencia.previa.sublimite_excedido,
        )
    except ErroSimples as exc:
        raise erro_do_simples(exc) from exc
    except pgdasd.ConferenciaNaoSuportada as exc:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA,
            detalhe=str(exc),
            motivo=exc.motivo,
        ) from exc


def _dados_da_entrega(
    pedido: DeclaracaoIn, valores: list[pgdasd.ValorDevido], *, transmitir: bool
) -> dict[str, Any]:
    return pgdasd.dados_da_entrega(
        contribuinte=pedido.contribuinte,
        pa=int(pedido.periodo_apuracao),
        tipo=pedido.tipo,
        declaracao=pedido.declaracao,
        valores=valores,
        transmitir=transmitir,
    )


@router.post(
    f"{PREFIXO}/pgdasd/declaracoes/calculo",
    response_model=IntegraCalculoOut,
    summary="Valores devidos pela Receita sem transmitir (TRANSDECLARACAO11 com indicadorTransmissao=false)",
    responses={422: {"description": "Conferência que o motor não cobre, ou recusa da Receita"}},
)
async def calcular_declaracao(
    pedido: DeclaracaoIn, contexto: _Contexto = Depends()
) -> IntegraCalculoOut:
    valores = _valores(pedido)
    chamada = await contexto.chamada(pedido.ambiente, pedido.contribuinte)
    # Sem transmissão não há efeito na Receita: resposta perdida é falha de rede (`integra.ler`).
    resposta = await integra.ler(
        chamada,
        catalogo.TRANSMITIR_DECLARACAO,
        _dados_da_entrega(pedido, valores, transmitir=False),
    )
    return IntegraCalculoOut(
        ambiente=pedido.ambiente,
        valores_conferidos=valores,
        mensagens=_mensagens(resposta),
        dados=resposta.dados,
    )


def _hash_da_declaracao(pedido: DeclaracaoIn) -> str:
    """Campo que o contrato ganhou depois só entra quando informado: o pedido gravado antes dele continua o mesmo."""
    corpo = pedido.model_dump(mode="json")
    previa = corpo["conferencia"]["previa"]
    if previa is not None and previa["sublimite_excedido"] is None:
        del previa["sublimite_excedido"]
    return hash_canonico(corpo)


@router.post(
    f"{PREFIXO}/pgdasd/declaracoes",
    response_model=IntegraOperacaoOut,
    summary="Transmite a declaração do PGDAS-D (original ou retificadora) com confirmação e idempotência",
    responses={
        403: {"description": "Transmissão em produção desligada ou sem habilitação"},
        409: {
            "description": "Chave com outro corpo, operação em aberto no período ou tipo divergente"
        },
        422: {"description": "Sem confirmação, conferência não suportada ou recusa da Receita"},
        504: {"description": "Resultado indeterminado: reconciliar, nunca reenviar"},
    },
)
async def declarar(
    pedido: DeclaracaoIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    contexto: _Contexto = Depends(),
) -> IntegraOperacaoOut:
    confirmacao = pedido.confirmacao
    if (
        confirmacao is None
        or normalizar_cnpj(confirmacao.contribuinte) != pedido.contribuinte
        or confirmacao.periodo_apuracao != pedido.periodo_apuracao
    ):
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE)
    _exigir_escrita_habilitada(contexto, pedido.ambiente)
    hash_pedido = _hash_da_declaracao(pedido)
    # Antes da conferência: o reenvio idêntico responde pelo que já foi feito, mesmo que a regra de hoje o recusasse.
    existente = await integra.operacao_da_chave(
        contexto.db, contexto.tenant, idempotency_key, hash_pedido
    )
    if existente is not None and existente.situacao != "nao_enviada":
        return _desfecho(existente)
    valores = _valores(pedido)
    chamada = await contexto.chamada(pedido.ambiente, pedido.contribuinte)
    operacao = await integra.escrever(
        contexto.db,
        contexto.tenant,
        chamada,
        integra.PedidoDeEscrita(
            ambiente=pedido.ambiente,
            chave=idempotency_key,
            hash_pedido=hash_pedido,
            servico=catalogo.TRANSMITIR_DECLARACAO,
            contribuinte=pedido.contribuinte,
            periodo=pedido.periodo_apuracao,
            dados=_dados_da_entrega(pedido, valores, transmitir=True),
            reconciliacao=integra.DECLARACAO_PGDASD,
            grupo=integra.GRUPO_PGDASD,
            tipo_declaracao=pedido.tipo,
            confirmado=True,
        ),
    )
    return _desfecho(operacao)


# -- DAS --------------------------------------------------------------------------------------------------------

_SERVICO_DO_DAS = {
    "mensal": catalogo.GERAR_DAS,
    "cobranca": catalogo.GERAR_DAS_COBRANCA,
    "processo": catalogo.GERAR_DAS_PROCESSO,
    "avulso": catalogo.GERAR_DAS_AVULSO,
}


def _dados_do_das(pedido: DasIn) -> dict[str, Any]:
    """`dados` de cada serviço com o tipo da tabela de entrada da página (String ou Number)."""
    if pedido.tipo == "processo":
        return {"numeroProcesso": pedido.numero_processo}
    if pedido.tipo == "cobranca":
        return {"periodoApuracao": int(str(pedido.periodo_apuracao))}
    dados: dict[str, Any] = {"periodoApuracao": pedido.periodo_apuracao}
    if pedido.tipo == "avulso":
        dados["listaTributos"] = [t.model_dump(exclude_none=True) for t in pedido.tributos or []]
        if pedido.prorrogacao_especial is not None:
            dados["prorrogacaoEspecial"] = pedido.prorrogacao_especial
        if pedido.data_consolidacao is not None:
            dados["dataConsolidacao"] = int(pedido.data_consolidacao)
    elif pedido.data_consolidacao is not None:
        dados["dataConsolidacao"] = pedido.data_consolidacao
    return dados


@router.post(
    f"{PREFIXO}/pgdasd/das",
    response_model=IntegraOperacaoOut,
    summary="Gera o DAS (mensal, cobrança, processo ou avulso) com idempotência e prova",
    responses={
        403: {"description": "Emissão em produção desligada ou sem habilitação"},
        409: {"description": "Chave com outro corpo ou operação em aberto no período"},
        422: {"description": "Recusa da Receita"},
        504: {"description": "Resultado indeterminado: reconciliar, nunca gerar outro às cegas"},
    },
)
async def gerar_das(
    pedido: DasIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    contexto: _Contexto = Depends(),
) -> IntegraOperacaoOut:
    servico = _SERVICO_DO_DAS[pedido.tipo]
    _exigir_escrita_habilitada(contexto, pedido.ambiente)
    chamada = await contexto.chamada(pedido.ambiente, pedido.contribuinte)
    operacao = await integra.escrever(
        contexto.db,
        contexto.tenant,
        chamada,
        integra.PedidoDeEscrita(
            ambiente=pedido.ambiente,
            chave=idempotency_key,
            hash_pedido=hash_canonico(pedido.model_dump(mode="json")),
            servico=servico,
            contribuinte=pedido.contribuinte,
            periodo=pedido.periodo_apuracao,
            dados=_dados_do_das(pedido),
            reconciliacao=contratos.RECONCILIACOES.get(servico.id_servico),
            grupo=integra.GRUPO_PGDASD,
        ),
    )
    return _desfecho(operacao)


# -- operações --------------------------------------------------------------------------------------------------


@router.get(
    f"{PREFIXO}/operacoes/{{operacao_id}}",
    response_model=IntegraOperacaoOut,
    summary="Situação e prova de uma declaração ou guia",
)
async def ler_operacao(
    operacao_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> IntegraOperacaoOut:
    return _operacao(await integra.operacao_do_tenant(db, tenant, operacao_id))


class ReconciliarIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    liberar_reenvio: bool = Field(
        default=False,
        description=(
            "decisão de quem opera, auditada: se a consulta não achar declaração ou DAS novo, a operação "
            "indeterminada passa a `nao_enviada` e a mesma Idempotency-Key volta a enviar. Ausência na consulta "
            "não prova que a Receita não recebeu: confira no portal antes"
        ),
    )


AVISO_SEM_DESFECHO = (
    "a consulta ao índice do período não mostrou declaração ou DAS novo, o que não prova que a Receita não "
    "recebeu (persistência tardia, F-IC-TIMEOUT); consulte de novo mais tarde. Só confirme no Portal do Simples "
    "e chame de novo com liberar_reenvio=true se tiver certeza de que nada foi transmitido"
)


@router.post(
    f"{PREFIXO}/operacoes/{{operacao_id}}/reconciliar",
    response_model=IntegraOperacaoOut,
    summary="Decide a operação sem desfecho consultando a Receita; nunca reenvia",
)
async def reconciliar_operacao(
    operacao_id: uuid.UUID,
    corpo: ReconciliarIn | None = None,
    contexto: _Contexto = Depends(),
) -> IntegraOperacaoOut:
    operacao = await integra.operacao_do_tenant(contexto.db, contexto.tenant, operacao_id)
    chamada = await contexto.chamada(operacao.ambiente, operacao.contribuinte, operacao.autor)
    resultado = await integra.reconciliar(
        contexto.db,
        contexto.tenant,
        chamada,
        operacao,
        contratos.RECONCILIACOES.get(operacao.id_servico),
        liberar_reenvio=corpo is not None and corpo.liberar_reenvio,
        sem_consulta=contratos.SEM_CONSULTA.get(operacao.id_servico, ""),
    )
    saida = _operacao(resultado)
    if resultado.situacao in integra.ABERTAS:
        saida.aviso = AVISO_SEM_DESFECHO
    return saida


# -- teto, orçamento e consumo (D37) --------------------------------------------------------------------------------

ROTA_LIMITES = "/me/integra-contador/limites"


class IntegraLimitesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    janela: Literal["dia", "mes"] = Field(
        description="janela do teto e do orçamento (calendário de Brasília)"
    )
    teto_requisicoes: Annotated[int, Field(ge=0, le=10_000_000)] = Field(
        description="pedidos ao gateway por janela, bilhetados ou não (cada tentativa conta)"
    )
    orcamento_centavos: Annotated[int, Field(ge=0, le=1_000_000_000)] = Field(
        description=(
            "gasto máximo estimado por janela, pelo preço da faixa mais cara da Loja (Consulta 24, Emissão 32, "
            "Declaração 40 centavos; /Apoiar e /Monitorar 0)"
        )
    )
    aviso_percentual: Annotated[int, Field(ge=1, le=100)] = Field(
        default=80, description="a partir deste percentual a resposta traz X-Integra-Contador-Aviso"
    )


class IntegraLimitesOut(BaseModel):
    configurado: bool
    janela: str | None = None
    teto_requisicoes: int | None = None
    orcamento_centavos: int | None = None
    aviso_percentual: int | None = None


class IntegraConsumoOut(BaseModel):
    configurado: bool
    inicio_janela: str | None = None
    requisicoes: int = 0
    custo_centavos: int = 0
    teto_requisicoes: int | None = None
    orcamento_centavos: int | None = None
    aviso: str | None = None
    preco_centavos: dict[str, int] = Field(description="preço estimado por tipo de caminho")


def _limites_out(limite: LimiteIntegraContador | None) -> IntegraLimitesOut:
    if limite is None:
        return IntegraLimitesOut(configurado=False)
    return IntegraLimitesOut(
        configurado=True,
        janela=limite.janela,
        teto_requisicoes=limite.teto_requisicoes,
        orcamento_centavos=limite.orcamento_centavos,
        aviso_percentual=limite.aviso_percentual,
    )


@router.put(
    ROTA_LIMITES,
    response_model=IntegraLimitesOut,
    summary="Define o teto de requisições e o orçamento do Integra Contador em produção (D37, só o dono)",
)
async def gravar_limites(
    dados: IntegraLimitesIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> IntegraLimitesOut:
    await travar(db, tenant.id, "integra-contador:limites")
    limite = await consumo.limite_do_tenant(db, tenant.id)
    if limite is None:
        limite = LimiteIntegraContador(tenant_id=tenant.id)
        db.add(limite)
    limite.janela = dados.janela
    limite.teto_requisicoes = dados.teto_requisicoes
    limite.orcamento_centavos = dados.orcamento_centavos
    limite.aviso_percentual = dados.aviso_percentual
    await auditoria.registrar(
        db,
        acao="integra_contador.limites.gravar",
        recurso_tipo="integra_contador_limites",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=str(tenant.id),
        resultado="gravado",
        detalhe={
            "motivo": (
                f"janela={dados.janela}; teto={dados.teto_requisicoes}; "
                f"orcamento_centavos={dados.orcamento_centavos}; aviso={dados.aviso_percentual}%"
            )
        },
    )
    await db.commit()
    return _limites_out(limite)


@router.get(
    ROTA_LIMITES,
    response_model=IntegraLimitesOut,
    summary="Teto e orçamento do Integra Contador definidos pelo dono",
)
async def ler_limites(
    tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> IntegraLimitesOut:
    return _limites_out(await consumo.limite_do_tenant(db, tenant.id))


@router.get(
    f"{PREFIXO}/consumo",
    response_model=IntegraConsumoOut,
    summary="Consumo da janela atual contra o teto e o orçamento (consulte antes de gastar)",
)
async def ler_consumo(
    tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> IntegraConsumoOut:
    precos = {tipo.value: preco for tipo, preco in consumo.PRECO_CENTAVOS.items()}
    limite = await consumo.limite_do_tenant(db, tenant.id)
    if limite is None:
        return IntegraConsumoOut(configurado=False, preco_centavos=precos)
    atual = await consumo.consumo_atual(db, tenant.id, limite, consumo.hoje_em_brasilia())
    return IntegraConsumoOut(
        configurado=True,
        inicio_janela=atual.inicio.isoformat(),
        requisicoes=atual.requisicoes,
        custo_centavos=atual.custo_centavos,
        teto_requisicoes=limite.teto_requisicoes,
        orcamento_centavos=limite.orcamento_centavos,
        aviso=atual.aviso,
        preco_centavos=precos,
    )


# -- Autentica Procurador -----------------------------------------------------------------------------------------

NiPessoa = Ni


class TermoProcuradorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    procurador: NiPessoa = Field(
        description="CPF ou CNPJ do procurador que assinou o termo (autor do pedido)"
    )
    contribuinte: NiPessoa = Field(description="CPF ou CNPJ do contribuinte do envelope")
    xml_base64: Annotated[str, StringConstraints(min_length=1, max_length=2_000_000)] = Field(
        description=(
            "termo de autorização assinado pelo procurador (XMLDSig, e-CPF ou e-CNPJ A1/A3), em base64, sem "
            "alteração; o motor não guarda o XML nem o certificado"
        )
    )


class TermoProcuradorOut(BaseModel):
    procurador: str
    expira_em: datetime = Field(
        description="validade do token (meia-noite do dia seguinte, Brasília)"
    )


@router.post(
    f"{PREFIXO}/procuradores/termo",
    response_model=TermoProcuradorOut,
    summary="Envia o termo de autorização do procurador (ENVIOXMLASSINADO81) e guarda o token selado",
    responses={422: {"description": "Termo que não é XML base64 com raiz termoDeAutorizacao"}},
)
async def enviar_termo_procurador(
    pedido: TermoProcuradorIn, contexto: _Contexto = Depends()
) -> TermoProcuradorOut:
    integra.validar_termo(pedido.xml_base64)
    cliente = (await contexto.chamada(pedido.ambiente, pedido.contribuinte)).cliente
    registro = await integra.autenticar_procurador(
        contexto.db,
        contexto.tenant,
        contexto.settings,
        cliente,
        procurador=_identificacao(pedido.procurador),
        contribuinte=_identificacao(pedido.contribuinte),
        xml_base64=pedido.xml_base64,
        antes_de_gravar=lambda: contexto.reconferir(pedido.ambiente),
    )
    return TermoProcuradorOut(procurador=registro.procurador, expira_em=registro.expira_em)


# -- serviços pelas rotas genéricas -------------------------------------------------------------------------------


class IntegraConsultaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    contribuinte: NiPessoa = Field(description="CPF ou CNPJ do contribuinte")
    autor: NiPessoa | None = Field(
        default=None,
        description="procurador em nome de quem o contratante pede (exige termo enviado antes)",
    )
    pedido: contratos.Consulta = Field(
        description="`servico` (idServico) e os campos de `dados` da página oficial do serviço"
    )


class TransmissaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    contribuinte: Cnpj = Field(description="CNPJ do contribuinte")
    autor: NiPessoa | None = Field(
        default=None, description="procurador (exige termo enviado antes)"
    )
    pedido: contratos.Transmissao
    confirmacao: ConfirmacaoAto | None = Field(
        default=None,
        description="obrigatória: repete o CNPJ e a referência (ano ou período) do pedido (ato oficial)",
    )


@router.post(
    f"{PREFIXO}/consultas",
    response_model=IntegraConsultaOut,
    summary="Consulta um serviço do Integra Contador (procurações, regime, DEFIS, MEI...)",
)
async def consultar_servico(
    corpo: IntegraConsultaIn, contexto: _Contexto = Depends()
) -> IntegraConsultaOut:
    pedido = corpo.pedido
    # Recusas do próprio motor, antes de credencial, preflight de procuração ou orçamento.
    if isinstance(pedido, contratos.DetalharMensagem) and not pedido.confirmar_ciencia:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA)
    if corpo.ambiente == "producao" and pedido.SERVICO.id_servico in catalogo.FORA_DO_CATALOGO:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO,
            detalhe=(
                f"{pedido.SERVICO.id_servico}: falta o Catálogo de Serviços oficial que o liste (tipo de caminho "
                "e procuração); só o simulador o atende"
            ),
        )
    dados = pedido.dados_para(corpo.contribuinte)
    if isinstance(pedido, contratos.DetalharMensagem):
        return await _detalhar_com_trilha(contexto, corpo, pedido, dados)
    return await contexto.ler(
        corpo.ambiente, pedido.SERVICO, corpo.contribuinte, dados, corpo.autor
    )


async def _trilha_ciencia(
    contexto: _Contexto,
    corpo: IntegraConsultaIn,
    pedido: contratos.DetalharMensagem,
    resultado: str,
) -> None:
    await auditoria.registrar(
        contexto.db,
        acao="integra_contador.caixapostal.ciencia",
        recurso_tipo="integra_contador_mensagem",
        ator=contexto.tenant.api_key_prefix,
        tenant_id=contexto.tenant.id,
        recurso_id=pedido.isn,
        resultado=resultado,
        detalhe={
            "ambiente": corpo.ambiente,
            "motivo": f"confirmar_ciencia=true por {contexto.tenant.api_key_prefix}",
        },
    )
    await contexto.db.commit()


def _prova_de_ciencia(saida: IntegraConsultaOut) -> bool:
    """A página de mensagens do 62 dá `Sucesso-CAIXAPOSTAL-00` ("Requisição efetuada com sucesso") e a tabela de
    saída, `codigo` "00" ("Resultado da Requisição"). Sem os dois, a resposta não afirma que a ciência foi registrada
    (o campo `dataCiencia` não serve: o exemplo oficial o traz vazio)."""
    return (
        any(m.codigo == "Sucesso-CAIXAPOSTAL-00" for m in saida.mensagens)
        and isinstance(saida.dados, dict)
        and saida.dados.get("codigo") == "00"
    )


#: Respostas em que o Serpro ou a Receita recusou o pedido: a mensagem não foi aberta.
_RECUSA_DA_CIENCIA = frozenset(
    {
        CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO,
        CodigoErro.INTEGRA_CONTADOR_ENTRADA_INVALIDA,
        CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO,
        CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE,
    }
)


def _desfecho_da_ciencia(erro: Exception) -> str:
    """`recusada` e `nao_enviada` só quando o código prova; qualquer outra falha é `indeterminada`, porque a ciência
    pode ter ocorrido antes de a resposta se perder."""
    if isinstance(erro, ErroDeCliente):
        if erro.codigo in _RECUSA_DA_CIENCIA:
            return "recusada"
        if (
            erro.codigo is CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA
            or definicao(erro.codigo).origem is OrigemErro.VALIDACAO
        ):
            return "nao_enviada"
    return "indeterminada"


async def _detalhar_com_trilha(
    contexto: _Contexto,
    corpo: IntegraConsultaIn,
    pedido: contratos.DetalharMensagem,
    dados: dict[str, Any],
) -> IntegraConsultaOut:
    """`MSGDETALHAMENTO62` registra a ciência da intimação na Receita: a trilha grava o pedido **antes** de enviar
    e o desfecho depois. `registrada` só com a prova da página; os outros desfechos estão em `_desfecho_da_ciencia`."""
    await _trilha_ciencia(contexto, corpo, pedido, "solicitada")
    try:
        saida = await contexto.ler(
            corpo.ambiente, pedido.SERVICO, corpo.contribuinte, dados, corpo.autor
        )
    except Exception as erro:
        await _trilha_ciencia(contexto, corpo, pedido, _desfecho_da_ciencia(erro))
        raise
    await _trilha_ciencia(
        contexto,
        corpo,
        pedido,
        "registrada" if _prova_de_ciencia(saida) else "sem_prova_de_ciencia",
    )
    return saida


@router.post(
    f"{PREFIXO}/transmissoes",
    response_model=IntegraOperacaoOut,
    summary="Transmite declaração ou opção (DEFIS, regime, DASN-SIMEI, benefício do MEI) com confirmação",
    responses={
        403: {"description": "Transmissão em produção desligada ou sem habilitação"},
        409: {"description": "Chave com outro corpo ou operação em aberto na referência"},
        422: {"description": "Sem confirmação, ou recusa da Receita"},
        504: {"description": "Resultado indeterminado: reconciliar, nunca reenviar"},
    },
)
async def transmitir(
    corpo: TransmissaoIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    contexto: _Contexto = Depends(),
) -> IntegraOperacaoOut:
    pedido = corpo.pedido
    referencia = pedido.periodo()
    confirmacao = corpo.confirmacao
    if (
        confirmacao is None
        or normalizar_cnpj(confirmacao.contribuinte) != corpo.contribuinte
        or confirmacao.referencia != referencia
    ):
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE)
    _exigir_escrita_habilitada(contexto, corpo.ambiente)
    chamada = await contexto.chamada(corpo.ambiente, corpo.contribuinte, corpo.autor)
    operacao = await integra.escrever(
        contexto.db,
        contexto.tenant,
        chamada,
        integra.PedidoDeEscrita(
            ambiente=corpo.ambiente,
            chave=idempotency_key,
            hash_pedido=hash_canonico(corpo.model_dump(mode="json")),
            servico=pedido.SERVICO,
            contribuinte=corpo.contribuinte,
            periodo=referencia,
            dados=pedido.dados_para(corpo.contribuinte),
            reconciliacao=contratos.RECONCILIACOES.get(pedido.SERVICO.id_servico),
            grupo=pedido.GRUPO,
            confirmado=True,
        ),
    )
    return _desfecho(operacao)


class IntegraEmissaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiente: Ambiente
    contribuinte: NiPessoa = Field(description="CPF ou CNPJ do contribuinte")
    autor: NiPessoa | None = Field(
        default=None, description="procurador (exige termo enviado antes)"
    )
    pedido: contratos.Emissao


@router.post(
    f"{PREFIXO}/emissoes",
    response_model=IntegraOperacaoOut,
    summary="Gera guia ou documento (DAS do MEI, CCMEI, DAS de excesso) com idempotência e prova",
    responses={
        403: {"description": "Emissão em produção desligada ou sem habilitação"},
        409: {"description": "Chave com outro corpo ou operação em aberto no período"},
        422: {"description": "Recusa da Receita"},
        504: {"description": "Resultado indeterminado: reconciliar, nunca gerar outro às cegas"},
    },
)
async def emitir(
    corpo: IntegraEmissaoIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    contexto: _Contexto = Depends(),
) -> IntegraOperacaoOut:
    pedido = corpo.pedido
    _exigir_escrita_habilitada(contexto, corpo.ambiente)
    chamada = await contexto.chamada(corpo.ambiente, corpo.contribuinte, corpo.autor)
    operacao = await integra.escrever(
        contexto.db,
        contexto.tenant,
        chamada,
        integra.PedidoDeEscrita(
            ambiente=corpo.ambiente,
            chave=idempotency_key,
            hash_pedido=hash_canonico(corpo.model_dump(mode="json")),
            servico=pedido.SERVICO,
            contribuinte=corpo.contribuinte,
            periodo=pedido.periodo(),
            dados=pedido.dados_para(corpo.contribuinte),
            reconciliacao=contratos.RECONCILIACOES.get(pedido.SERVICO.id_servico),
            grupo=pedido.GRUPO,
        ),
    )
    return _desfecho(operacao)


__all__ = ["obter_fabrica_transporte", "router"]
