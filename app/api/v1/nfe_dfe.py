"""Notas recebidas: o que o DF-e trouxe, e o estado do controle de NSU.

O DZ23 precisa mostrar ao usuário **o que chegou** — e precisa saber se há lacuna de NSU antes de dizer que a
lista está completa. Por isso são duas rotas, não uma: a lista sozinha mente por omissão quando o controle diz que
faltam NSUs.

Decisão de contrato: `lacuna` sai como **lista explícita** de NSUs faltantes, não como booleano. Um `true` faria o
integrador procurar quais são; a lista diz exatamente o que pedir com `consNSU`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.contrato_v2.tipos import Estrito
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.transmissao import MODELO_NFE as SLUG_NFE
from app.core.transmissao import RESPOSTA_SEM_PRODUCAO, exigir_producao_habilitada
from app.db.models.invoice import DfeControle
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.dfe import (
    CSTAT_CONSUMO_INDEVIDO,
    LoteDFeInconsistente,
    ResultadoDistDFe,
)
from app.nfe.dfe_repositorio import (
    controle_do_par,
    controle_para_leitura,
    documentos_do_tenant,
    registrar_tentativa,
    travar_controle,
)
from app.nfe.dfe_servico import ConsultaDFeInvalida, PedidoDFe, consultar, par
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.recebidos import distribuicao_nfe, intervalos
from app.recebidos.distribuicao import (
    CSTAT_COM_DOCUMENTO,
    CSTAT_SEM_DOCUMENTO,
    ESPERA_SEM_DOCUMENTOS,
)
from app.recebidos.intervalos import IntervaloPuladoOut
from app.recebidos.uso_do_an import (
    ESPERAS_DO_AN,
    EmEspera,
    Interessado,
    recusa_da_espera,
    vez_no_an,
)
from notasbr.cadastros import normalizar_cnpj
from notasbr.chave import PADRAO_CHAVE

router = APIRouter(prefix="/nfe/dfe", tags=["nfe"])

LIMITE_PADRAO = 20
LIMITE_MAXIMO = 100
MODELO_NFE = "55"
#: UF de registro do Ambiente Nacional na tabela `webservices_sefaz`.
UF_AMBIENTE_NACIONAL = "AN"
#: Guarda **operacional** (não é regra fiscal): evita laço de consulta. O intervalo oficial do autorizador não
#: está fixado em fonte lida — inventá-lo seria pior do que ter um piso conservador e explícito.
INTERVALO_MINIMO_SEGUNDOS = 60


class DocumentoRecebidoOut(BaseModel):
    nsu: str
    schema_: str = Field(serialization_alias="schema")
    chave: str | None
    recebido_em: datetime
    xml: str = Field(description="XML descomprimido, como veio no docZip")

    model_config = {"populate_by_name": True}


class RecebidosOut(BaseModel):
    total: int
    documentos: list[DocumentoRecebidoOut]


class ControleOut(BaseModel):
    ultimo_nsu: str
    max_nsu: str
    lacunas: list[str] = Field(
        description=(
            "NSUs faltantes entre ultimo_nsu e max_nsu — pedir cada um com consNSU. "
            "No máximo 50 por resposta (um lote, NT 2014.002 §3.5), do menor NSU"
        )
    )
    lacunas_total: int = Field(description="quantos NSUs faltam ao todo, pela conta")
    lacunas_truncadas: bool = Field(
        description="true quando `lacunas` mostra menos que `lacunas_total`: a lista não está completa"
    )
    intervalos_pulados: list[IntervaloPuladoOut] = Field(default_factory=list)
    ultima_consulta_em: datetime | None = Field(
        default=None,
        description="quando o AN respondeu o último `distNSU` deste interessado no ambiente",
    )
    barrado_desde: datetime | None = Field(
        default=None, description="desde quando o pedido é recusado sem chegar ao AN"
    )
    barrado_motivo: str | None = None


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte HTTP real com o A1 do tenant (mTLS), montado pelo ponto único do cofre.

    Testes sobrescrevem esta dependência. Abertura preguiçosa: sem A1 ativo, `CERTIFICADO_AUSENTE` na primeira
    chamada de rede, antes de conectar.
    """
    return TransporteDoTenant(db, tenant.id, operacao="consulta_dfe")


class ConsultaIn(Estrito):
    ult_nsu: str | None = Field(
        default=None, description="distNSU: a partir do último NSU recebido"
    )
    nsu: str | None = Field(
        default=None,
        description=(
            "consNSU: um NSU específico, só para fechar lacuna. Não anda `ultimo_nsu`: para seguir a fila, use `ult_nsu`"
        ),
    )
    chave: str | None = Field(default=None, description="consChNFe: uma NF-e pela chave")
    # `str` com `pattern` em vez de `Literal`: o valor entra em funções que esperam `str` (URL e serviço), e um
    # `Literal` obrigaria conversão em cada chamada. O `pattern` dá o mesmo 422 para valor inválido.
    ambiente: str = Field(default="2", pattern="^[12]$", description="1 produção, 2 homologação")


class ConsultaOut(BaseModel):
    cstat: str
    motivo: str | None
    ultimo_nsu: str
    max_nsu: str
    documentos_gravados: int
    documentos_repetidos: int
    lacunas: list[str] = Field(
        description="NSUs faltantes, no máximo 50 por resposta (um lote, NT 2014.002 §3.5), do menor NSU"
    )
    lacunas_total: int = Field(description="quantos NSUs faltam ao todo, pela conta")
    lacunas_truncadas: bool = Field(
        description="true quando `lacunas` mostra menos que `lacunas_total`: a lista não está completa"
    )
    consumo_indevido: bool
    deve_continuar: bool
    ultimo_nsu_do_an: str | None = Field(
        default=None,
        description=(
            "só no consumo indevido (656): o `ultNSU` que o AN devolveu; num `distNSU`, retome a partir dele"
        ),
    )
    intervalos_pulados: list[IntervaloPuladoOut] = Field(default_factory=list)


async def _url_distribuicao(db: AsyncSession, *, ambiente: str) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.uf == UF_AMBIENTE_NACIONAL,
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_DISTRIBUICAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                "sem endpoint de NFeDistribuicaoDFe cadastrado para o Ambiente Nacional no ambiente "
                f"{ambiente}: rode scripts.registrar_endpoints_an"
            ),
        )
    return url


@router.post(
    "/consultar",
    response_model=ConsultaOut,
    summary="Consulta a distribuição DF-e no Ambiente Nacional e grava o que voltou",
    description=(
        "Um pedido por vez: `ult_nsu` (distNSU, a fila), `nsu` (consNSU) ou `chave` (consChNFe).\n\n"
        "**Mudança de contrato:** `nsu` e `chave` gravam o documento e **não andam mais `ultimo_nsu`** (o `ultNSU` dessas "
        "respostas é o NSU pesquisado, NT 2014.002, campo B08). Quem fazia laço com `nsu = ultimo_nsu + 1` recebe sempre o "
        "mesmo número: siga a fila com `ult_nsu = ultimo_nsu`, enquanto `deve_continuar`, e use `nsu` só para os números "
        "de `lacunas` e `intervalos_pulados`."
    ),
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def consultar_dfe(
    pedido: ConsultaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> ConsultaOut:
    exigir_producao_habilitada(tenant, modelo=SLUG_NFE, ambiente=ambiente_fiscal(pedido.ambiente))
    try:
        alvo = PedidoDFe(ult_nsu=pedido.ult_nsu, nsu=pedido.nsu, chave=pedido.chave)
    except ConsultaDFeInvalida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    registro_certificado = await certificados.ativo(db, tenant.id)
    if registro_certificado is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="a consulta ao Ambiente Nacional exige certificado A1 ativo (mTLS)",
        )
    # O CNPJ vem do cadastro do A1: o PFX só é aberto quando a consulta vai sair.
    cnpj = normalizar_cnpj(registro_certificado.cnpj)
    if not cnpj:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="certificado sem CNPJ no titular: não há interessado para consultar o DF-e",
        )

    controle = await controle_do_par(
        db, tenant.id, cnpj=cnpj, ambiente=pedido.ambiente, persistir=False
    )
    if controle.updated_at is not None:
        desde = datetime.now(UTC) - controle.updated_at
        if desde.total_seconds() < INTERVALO_MINIMO_SEGUNDOS:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    "consulta em intervalo menor que "
                    f"{INTERVALO_MINIMO_SEGUNDOS}s: repetir de imediato é o que provoca consumo indevido (656)"
                ),
            )

    url = await _url_distribuicao(db, ambiente=pedido.ambiente)
    # Guardado antes: o rollback do lote recusado expira o objeto do tenant.
    tenant_id = tenant.id
    momento = datetime.now(UTC)

    if isinstance(transporte, TransporteDoTenant):
        await transporte.conferir_validade()
    espera_ate: datetime | None = None
    try:
        # A vez, a cota e as esperas são do interessado no AN, as mesmas de `/v2/recebidos`.
        async with vez_no_an(
            db,
            Interessado(distribuicao_nfe.DOCUMENTO, cnpj, pedido.ambiente),
            agora=momento,
            distribuicao=alvo.ult_nsu is not None,
            # O limite da NT é um só para `consNSU` e `consChNFe`.
            limite=None
            if alvo.ult_nsu is not None
            else distribuicao_nfe.CONSULTAS_PONTUAIS_POR_HORA,
            # O A1 só é aberto (e o uso gravado) com a vez tomada; o que não abre não gasta a cota.
            abrir=transporte.abrir if isinstance(transporte, TransporteDoTenant) else None,
        ) as vez:

            async def chegou() -> None:
                if alvo.ult_nsu is not None:
                    await vez.distribuiu(datetime.now(UTC))

            async def registrar(resultado: ResultadoDistDFe) -> None:
                nonlocal espera_ate
                espera_ate = await vez.respondida(
                    instante=datetime.now(UTC),
                    bloqueio=distribuicao_nfe.ESPERA_CONSUMO_INDEVIDO
                    if resultado.cstat == CSTAT_CONSUMO_INDEVIDO
                    else None,
                    sem_documentos=ESPERA_SEM_DOCUMENTOS
                    if alvo.ult_nsu is not None and resultado.cstat == CSTAT_SEM_DOCUMENTO
                    else None,
                )

            resumo = await consultar(
                db,
                tenant_id=tenant_id,
                cnpj=cnpj,
                pedido=alvo,
                url=url,
                ambiente=pedido.ambiente,
                transporte=transporte,
                uf=None,
                ao_chegar=chegou,
                ao_responder=registrar,
            )
            # O lote gravado entregou o último NSU: a espera do 137 vale também para a próxima contínua.
            if (
                alvo.ult_nsu is not None
                and resumo.resultado.cstat == CSTAT_COM_DOCUMENTO
                and not resumo.resultado.ha_mais
            ):
                espera_ate = await vez.fila_esgotada(
                    instante=datetime.now(UTC), espera=ESPERA_SEM_DOCUMENTOS
                )
            await _anotar_espera(db, tenant_id, cnpj, pedido.ambiente, espera_ate)
        await db.commit()
    except EmEspera as exc:
        await _anotar_recusa(db, tenant_id, cnpj, pedido.ambiente, exc)
        raise recusa_da_espera(exc, agora=momento) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"falha de transporte no DF-e: {exc}",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o AN recusou o pedido, e nada foi gravado; a mesma resposta do `/v2/recebidos`. A vez já voltou.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="distribuição DF-e: o autorizador recusou o pedido (SOAP Fault)",
            motivo=str(exc),
        ) from exc
    except LoteDFeInconsistente as exc:
        # Determinístico: o mesmo pedido devolve o mesmo lote. Código próprio e não retentável — não é falha de
        # rede. Do lote nada fica; fica só o instante da tentativa, que arma o intervalo mínimo e impede a
        # repetição imediata de ir ao autorizador.
        await db.rollback()
        await registrar_tentativa(db, tenant_id, cnpj=cnpj, ambiente=pedido.ambiente)
        # A espera que esta resposta criou é deste tenant, mesmo com o lote recusado.
        await _anotar_espera(db, tenant_id, cnpj, pedido.ambiente, espera_ate)
        await db.commit()
        raise ErroDeCliente(CodigoErro.LOTE_DFE_INCONSISTENTE, detalhe=str(exc)) from exc

    return ConsultaOut(
        cstat=resumo.resultado.cstat,
        motivo=resumo.resultado.motivo,
        ultimo_nsu=resumo.persistencia.ultimo_nsu,
        max_nsu=resumo.persistencia.max_nsu,
        documentos_gravados=resumo.persistencia.novos,
        documentos_repetidos=resumo.persistencia.repetidos,
        lacunas=list(resumo.persistencia.lacunas),
        lacunas_total=resumo.persistencia.lacunas_total,
        lacunas_truncadas=resumo.persistencia.lacunas_truncadas,
        consumo_indevido=resumo.consumo_indevido,
        deve_continuar=resumo.deve_continuar,
        ultimo_nsu_do_an=resumo.resultado.ultimo_nsu if resumo.consumo_indevido else None,
        intervalos_pulados=intervalos.saida(
            (
                await controle_para_leitura(db, tenant_id, cnpj=cnpj, ambiente=pedido.ambiente)
            ).intervalos_pulados
            or []
        ),
    )


async def _anotar_espera(
    db: AsyncSession, tenant_id: uuid.UUID, cnpj: str, ambiente: str, ate: datetime | None
) -> None:
    """Guarda a espera que a resposta deste tenant criou: a recusa que ela causar não é por consulta alheia.

    Vale para qualquer resposta que crie espera, mesmo que ela não comprove consulta nenhuma (656 no primeiro
    `distNSU`, ou num `consNSU`).
    """
    if ate is None:
        return
    await travar_controle(db, tenant_id, cnpj=cnpj, ambiente=ambiente)
    controle = await controle_do_par(db, tenant_id, cnpj=cnpj, ambiente=ambiente, persistir=False)
    chave = par(ambiente, cnpj)
    cursor = {**(controle.cursores or {}).get(chave, {}), "espera_ate": ate.isoformat()}
    controle.cursores = {**(controle.cursores or {}), chave: cursor}


async def _anotar_recusa(
    db: AsyncSession, tenant_id: uuid.UUID, cnpj: str, ambiente: str, espera: EmEspera
) -> None:
    """Como `distribuicao.anotar_recusa`, no controle do `/v1`."""
    await db.rollback()
    controle = await controle_do_par(db, tenant_id, cnpj=cnpj, ambiente=ambiente, persistir=False)
    propria = (controle.cursores or {}).get(par(ambiente, cnpj), {}).get("espera_ate")
    if (
        espera.motivo in ESPERAS_DO_AN
        and propria is not None
        and datetime.fromisoformat(propria) >= espera.ate
    ):
        return
    agora = datetime.now(UTC)
    # `updated_at` arma o intervalo mínimo entre consultas: uma recusa não é consulta e não o move.
    novo = insert(DfeControle).values(
        tenant_id=tenant_id,
        cnpj=cnpj,
        ambiente=ambiente,
        barrado_desde=agora,
        barrado_motivo=espera.motivo,
        updated_at=datetime(1970, 1, 1, tzinfo=UTC),
    )
    await db.execute(
        novo.on_conflict_do_update(
            constraint="uq_dfe_controle_par",
            set_={
                "barrado_desde": func.coalesce(
                    DfeControle.barrado_desde, novo.excluded.barrado_desde
                ),
                "barrado_motivo": novo.excluded.barrado_motivo,
                "updated_at": DfeControle.updated_at,
            },
        )
    )
    await db.commit()


@router.get(
    "/recebidos",
    response_model=RecebidosOut,
    summary="Documentos fiscais recebidos por distribuição DF-e, do NSU mais recente",
)
async def listar_recebidos(
    limite: int = Query(default=LIMITE_PADRAO, ge=1, le=LIMITE_MAXIMO),
    chave: str | None = Query(
        default=None,
        pattern=f"^{PADRAO_CHAVE}$",
        description=(
            "chave de acesso (44 posições): traz todos os documentos dela, de todos os pares do tenant; `limite` não "
            "se aplica"
        ),
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RecebidosOut:
    documentos = await documentos_do_tenant(
        db, tenant.id, limite=limite if chave is None else None, chave=chave
    )
    return RecebidosOut(
        total=len(documentos),
        documentos=[
            DocumentoRecebidoOut(
                nsu=documento.nsu,
                schema_=documento.schema,
                chave=documento.chave,
                recebido_em=documento.created_at,
                xml=documento.xml,
            )
            for documento in documentos
        ],
    )


@router.get(
    "/controle",
    response_model=ControleOut,
    summary="Último NSU, lacunas e intervalos pulados; lacunas vazias não provam que nada falta",
)
async def consultar_controle(
    ambiente: str | None = Query(
        default=None,
        pattern="^[12]$",
        description="1 produção, 2 homologação; sem ele, o da consulta mais recente",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ControleOut:
    from app.nfe.dfe import lacunas, tamanho_lacuna

    try:
        certificado = await certificados.ativo(db, tenant.id)
    except certificados.CertificadoAmbiguo:
        certificado = None
    controle = await controle_para_leitura(
        db,
        tenant.id,
        cnpj=None if certificado is None else normalizar_cnpj(certificado.cnpj) or None,
        ambiente=ambiente,
    )
    # Só documento do mesmo interessado e ambiente dispensa um NSU; o de identidade desconhecida, nenhum.
    documentos = (
        []
        if controle.cnpj is None or controle.ambiente is None
        else await documentos_do_tenant(
            db, tenant.id, limite=LIMITE_MAXIMO, par=(controle.cnpj, controle.ambiente)
        )
    )
    recebidos = tuple(documento.nsu for documento in documentos)
    faltando = lacunas(
        recebidos=recebidos, ultimo_nsu=controle.ultimo_nsu, max_nsu=controle.max_nsu
    )
    total = tamanho_lacuna(
        recebidos=recebidos, ultimo_nsu=controle.ultimo_nsu, max_nsu=controle.max_nsu
    )
    return ControleOut(
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
        lacunas=list(faltando),
        lacunas_total=total,
        lacunas_truncadas=total > len(faltando),
        intervalos_pulados=intervalos.saida(controle.intervalos_pulados or []),
        ultima_consulta_em=max(
            (
                datetime.fromisoformat(c["em"])
                for c in (controle.cursores or {}).values()
                if "em" in c
            ),
            default=None,
        ),
        barrado_desde=controle.barrado_desde,
        barrado_motivo=controle.barrado_motivo,
    )


__all__ = ["ControleOut", "DocumentoRecebidoOut", "RecebidosOut", "router"]
