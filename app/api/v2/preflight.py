"""`GET /v2/preflight` — o que falta para a empresa emitir o documento pretendido (V7 §10.3, ADR 0016).

Só leitura: nada é reservado, aberto do cofre nem enviado. Cada item diz a situação e se **bloqueia**:

- `ok` — conferido pelo motor (certificado, CSC, configuração, série, regra de rota);
- `falta` — o motor sabe que falta (bloqueia), com a ação e a dependência da matriz;
- `pendente_confirmacao_oficial` — a fonte oficial não confirmou a regra (bloqueia): RJ, SE, RR, AL, AP, PA e PB
  na NF-e/NFC-e, e o município sem par seguro na planilha de adesão na NFS-e. Não aparecem como prontas;
- `acao_externa` — ato fora do motor que ele não consegue ver (credenciamento na SEFAZ, adesão municipal): não
  bloqueia, mas o roteiro e a fonte vão no detalhe;
- `opcional` e `nao_se_aplica` — não bloqueiam.

As regras vêm dos dados versionados (`data/ufs-credenciamento.json`, `data/municipios-nfse.json`) e das mesmas
funções que a emissão usa (`exigir_ambiente` do `/v2`, `decidir_rota`, `exigir_rota` e `registro_utilizavel` da
NFS-e): o item que a emissão recusaria leva o `codigo` e a `proxima_acao` dela.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v2 import documentos
from app.assessment.service import competencia_de
from app.cadastro import credenciamento, municipios
from app.certificates import service as certificados
from app.contrato_v2.modelos import ModeloV2
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, definicao
from app.core.config import Settings, get_settings
from app.core.identificadores import Cnpj
from app.core.transmissao import (
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    exigir_producao_habilitada,
)
from app.core.ufs import siglas
from app.danfse import localidades
from app.db.models.consumidor import Empresa, Estabelecimento
from app.db.models.contrato_v2 import CredencialNfce
from app.db.models.credencial_municipal import CredencialMunicipalTenant
from app.db.models.enums import AmbienteFiscal
from app.db.models.responsavel_tecnico import CsrtTenant, ResponsavelTecnicoTenant
from app.db.models.tenant import Tenant, TenantCertificate, TenantFiscalConfig
from app.db.session import get_session
from app.nfe import numeracao
from app.nfse import emissao_municipal
from app.nfse import regime as regimes
from app.nfse.abrasf204.roteamento import CodigoRotaMunicipal, ErroRotaMunicipal
from app.nfse.atendimento import (
    FONTE_ADESAO,
    codigo_do_contrato,
    exigir_rota,
    registro_utilizavel,
)
from app.nfse.roteamento import DecisaoRota, decidir_rota
from notasbr.cadastros import cnpj_valido, mesma_raiz, raiz_cnpj

router = APIRouter(tags=["preflight"])

Situacao = Literal[
    "ok", "falta", "pendente_confirmacao_oficial", "acao_externa", "opcional", "nao_se_aplica"
]
BLOQUEIAM = frozenset({"falta", "pendente_confirmacao_oficial"})
CODIGO_DO_MODELO = {"nfe": "55", "nfce": "65"}


class ItemOut(BaseModel):
    item: str
    situacao: Situacao
    bloqueia: bool
    detalhe: str
    dependencia: str | None = Field(
        default=None, description="dependência da matriz de capacidades"
    )
    fonte: str | None = None
    codigo: str | None = Field(
        default=None, description="o código do catálogo com que a emissão recusaria hoje"
    )
    proxima_acao: str | None = None


class PreflightOut(BaseModel):
    modelo: str
    ambiente: str
    cnpj: str
    uf: str
    municipio: str | None = None
    pronto: bool = Field(description="nenhum item bloqueia")
    itens: list[ItemOut]


def _item(
    item: str,
    situacao: Situacao,
    detalhe: str,
    *,
    dependencia: str | None = None,
    fonte: str | None = None,
    codigo: CodigoErro | None = None,
) -> ItemOut:
    return ItemOut(
        item=item,
        situacao=situacao,
        bloqueia=situacao in BLOQUEIAM,
        detalhe=detalhe,
        dependencia=dependencia,
        fonte=fonte,
        codigo=codigo,
        proxima_acao=definicao(codigo).proxima_acao if codigo else None,
    )


def _invalido(detalhe: str) -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=detalhe)


# ------------------------------------------------------------------------------------------- itens


def _rota_da_nfse(config: TenantFiscalConfig) -> DecisaoRota:
    """A decisão que a emissão toma, com a configuração fiscal do município."""
    return decidir_rota(
        aderente_emissor_nacional=config.aderente_emissor_nacional,
        aderente_confirmado=config.aderente_confirmado_em is not None,
        simples_nacional=config.simples_nacional,
        optante_mei=config.optante_mei,
        competencia=competencia_de(),
        ambiente=config.ambiente.value,
    )


def _producao_da_nfse(tenant: Tenant, config: TenantFiscalConfig | None) -> ItemOut:
    """A mesma trava da emissão (`exigir_producao_habilitada`), no modelo da rota que ela usaria."""
    if config is None:
        return _item(
            "ambiente",
            "falta",
            "sem a configuração fiscal do município em produção não há rota para conferir: "
            "PUT /v1/me/config-fiscal",
        )
    decisao = _rota_da_nfse(config)
    if decisao.rota == "indefinida":
        # Sem rota não há modelo cuja habilitação conferir.
        return _item("ambiente", "falta", f"{decisao.motivo}: {decisao.pendencia}")
    modelo = MODELO_NFSE_MUNICIPAL if decisao.rota == "municipal" else MODELO_NFSE_NACIONAL
    try:
        exigir_producao_habilitada(tenant, modelo=modelo, ambiente=config.ambiente)
    except ErroDeCliente as exc:
        return _item("ambiente", "falta", str(exc), dependencia="AUTORIZACAO_DO_DONO")
    return _item("ambiente", "ok", f"producao disponível para {modelo} neste tenant")


def _ambiente(
    modelo: str,
    ambiente: str,
    tenant: Tenant,
    settings: Settings,
    config: TenantFiscalConfig | None = None,
) -> ItemOut:
    if modelo == "nfse":
        if ambiente == "simulacao":
            return _item(
                "ambiente",
                "falta",
                "simulação é do contrato v2: confira `nfse-nacional` ou `nfse-municipal`",
            )
        if ambiente == "producao":
            return _producao_da_nfse(tenant, config)
        return _item("ambiente", "ok", "homologação (Produção Restrita do Emissor Nacional)")
    try:
        documentos.exigir_ambiente(ambiente, settings, tenant, ModeloV2(modelo))
    except ErroDeCliente as exc:
        return _item("ambiente", "falta", str(exc), dependencia="AUTORIZACAO_DO_DONO")
    return _item("ambiente", "ok", f"{ambiente} disponível para {modelo} neste tenant")


async def _certificado(db: AsyncSession, tenant: Tenant, cnpj: str) -> ItemOut:
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        return _item(
            "certificado",
            "falta",
            "nenhum certificado A1 ativo: envie o .pfx em POST /v1/me/certificados",
            dependencia="CERTIFICADO_A1",
        )
    if registro.valido_ate is not None and registro.valido_ate <= datetime.now(UTC):
        return _item(
            "certificado",
            "falta",
            f"certificado ativo venceu em {registro.valido_ate.date().isoformat()}",
            dependencia="CERTIFICADO_A1",
        )
    base_certificado = raiz_cnpj(registro.cnpj)
    if not mesma_raiz(registro.cnpj, cnpj):
        return _item(
            "certificado",
            "falta",
            f"CNPJ-base do certificado ({base_certificado or 'ausente'}) ≠ CNPJ-base do emitente "
            f"({raiz_cnpj(cnpj)}): regra 213 do MOC 7.0",
            dependencia="CERTIFICADO_A1",
        )
    return _item("certificado", "ok", f"A1 ativo do CNPJ-base {raiz_cnpj(cnpj)}")


def _credenciamento_uf(modelo: str, uf: str) -> ItemOut:
    codigo = CODIGO_DO_MODELO[modelo]
    tipo, nota = credenciamento.credenciamento_nfe(uf)
    fonte = credenciamento.fonte_credenciamento_nfe()
    if tipo == "pendente_confirmacao_oficial":
        return _item(
            "credenciamento",
            "pendente_confirmacao_oficial",
            f"a regra de credenciamento em {uf} não foi confirmada em fonte oficial: confira no portal da "
            f"SEFAZ da UF antes de emitir",
            dependencia="CREDENCIAMENTO",
            fonte=fonte,
        )
    pendencia = credenciamento.acao_da_software_house(uf, codigo)
    if pendencia is not None:
        return _item(
            "credenciamento",
            "falta",
            f"{uf} exige ação da software house para o modelo {codigo}: {pendencia}",
            dependencia="CREDENCIAMENTO",
            fonte=credenciamento.fonte_acoes_da_software_house(),
        )
    return _item(
        "credenciamento",
        "acao_externa",
        f"credenciamento {tipo} do emitente na SEFAZ de {uf} (o motor não enxerga o cadastro da SEFAZ); "
        f"roteiro em GET /v1/cadastro/credenciamento/{uf}" + (f". {nota}" if nota else ""),
        dependencia="CREDENCIAMENTO",
        fonte=fonte,
    )


def _adesao_municipal(municipio: str) -> ItemOut:
    adesao = municipios.por_ibge(municipio)
    if adesao is None:
        return _item(
            "credenciamento",
            "pendente_confirmacao_oficial",
            f"o município {municipio} não tem par seguro na planilha de adesão: confirme a adesão no portal "
            "da NFS-e",
            fonte=FONTE_ADESAO,
        )
    if adesao.atende_padrao_nacional:
        return _item(
            "credenciamento",
            "ok",
            f"{adesao.nome}/{adesao.uf} aderente ao Emissor Nacional",
            fonte=FONTE_ADESAO,
        )
    return _item(
        "credenciamento",
        "acao_externa",
        f"{adesao.nome}/{adesao.uf} sem Emissor Nacional ({adesao.status_convenio}): a emissão segue a "
        "integração municipal (item cadastro_municipal)",
        fonte=FONTE_ADESAO,
    )


async def _csc(
    db: AsyncSession, tenant: Tenant, modelo: str, uf: str, ambiente: str, versao_qrcode: str
) -> ItemOut:
    if modelo != "nfce":
        return _item("csc", "nao_se_aplica", "CSC é só da NFC-e")
    if versao_qrcode != "2":
        # O QR Code v3 não usa CSC (NT 2025.001 §02.1; Manual DANFE NFC-e v6.0 §4.4, Observação 1).
        return _item("csc", "nao_se_aplica", "o QR Code v3 não usa CSC; só o v2 o exige")
    if ambiente == "simulacao":
        return _item("csc", "nao_se_aplica", "a SEFAZ simulada não confere o CSC")
    existe = await db.scalar(
        select(CredencialNfce.id).where(
            CredencialNfce.tenant_id == tenant.id,
            CredencialNfce.uf == uf,
            CredencialNfce.ambiente == tp_amb_do_contrato_v2(ambiente),
        )
    )
    if existe is None:
        return _item(
            "csc",
            "falta",
            f"sem CSC de {uf} em {ambiente}: gere no portal da UF e grave em PUT /v2/nfce/credenciais/csc",
            dependencia="CSC",
        )
    return _item("csc", "ok", f"CSC de {uf} em {ambiente} no cofre")


async def _responsavel_tecnico(db: AsyncSession, tenant: Tenant, modelo: str, uf: str) -> ItemOut:
    """Só NF-e/NFC-e: o infRespTec é do leiaute delas (NT 2018.005)."""
    fonte = credenciamento.fonte_responsavel_tecnico()
    dados = await db.scalar(
        select(ResponsavelTecnicoTenant.id).where(ResponsavelTecnicoTenant.tenant_id == tenant.id)
    )
    if dados is None:
        if credenciamento.responsavel_tecnico_exigido(uf):
            return _item(
                "responsavel_tecnico",
                "falta",
                f"{uf} valida o grupo infRespTec (ZD01-10): grave em PUT /v1/me/responsavel-tecnico",
                dependencia="OUTRA_DEPENDENCIA",
                fonte=fonte,
            )
        return _item(
            "responsavel_tecnico",
            "opcional",
            f"{uf} ainda não valida o infRespTec; sem os dados (D23) o grupo não sai",
            fonte=fonte,
        )
    exigencia = credenciamento.csrt_exigido(uf, CODIGO_DO_MODELO[modelo])
    tem_csrt = await db.scalar(
        select(CsrtTenant.id).where(CsrtTenant.tenant_id == tenant.id, CsrtTenant.uf == uf).limit(1)
    )
    if exigencia is not None and tem_csrt is None:
        return _item(
            "responsavel_tecnico",
            "falta",
            f"{uf} exige o CSRT no modelo {CODIGO_DO_MODELO[modelo]}: grave em "
            "PUT /v1/me/responsavel-tecnico/csrt",
            dependencia="CSRT",
            fonte=exigencia,
        )
    return _item(
        "responsavel_tecnico",
        "ok",
        "infRespTec configurado" + (" com CSRT da UF" if tem_csrt is not None else ""),
        fonte=fonte,
    )


async def _config_fiscal(
    db: AsyncSession, tenant: Tenant, ambiente: str, municipio: str, cnpj: str
) -> TenantFiscalConfig | None:
    """A configuração do estabelecimento conferido; sem uma dele, a que não diz o prestador, e por fim outra."""
    return await db.scalar(
        select(TenantFiscalConfig)
        .where(
            TenantFiscalConfig.tenant_id == tenant.id,
            TenantFiscalConfig.ambiente == AmbienteFiscal(ambiente),
            TenantFiscalConfig.municipio_ibge == municipio,
        )
        .order_by(
            case(
                (TenantFiscalConfig.cnpj_prestador == cnpj, 0),
                (TenantFiscalConfig.cnpj_prestador.is_(None), 1),
                else_=2,
            ),
            TenantFiscalConfig.created_at,
        )
        .limit(1)
    )


async def _cadastro_municipal(
    db: AsyncSession,
    tenant: Tenant,
    modelo: str,
    config: TenantFiscalConfig | None,
    municipio: str,
) -> ItemOut:
    if config is None:
        return _item(
            "cadastro_municipal",
            "falta",
            f"sem configuração fiscal do município {municipio} neste ambiente: PUT /v1/me/config-fiscal",
        )
    if modelo != "nfse":
        try:
            # No contrato v2 o modelo diz a rota: a mesma recusa da emissão.
            # O regime atual, como `_rota_da_nfse`: o preflight responde pela competência corrente.
            exigir_rota(
                config,
                competencia_de(),
                regimes.atual(config),
                municipal=modelo == ModeloV2.NFSE_MUNICIPAL,
            )
        except ErroDeCliente as exc:
            return _item("cadastro_municipal", "falta", str(exc), codigo=exc.codigo)
    decisao = _rota_da_nfse(config)
    if decisao.rota == "municipal":
        try:
            # As mesmas recusas da emissão: registro, provedor, URL do ambiente, homologação e credencial sem mecanismo
            # de envio.
            registro = await registro_utilizavel(db, municipio, config.ambiente)
        except ErroRotaMunicipal as exc:
            return _item(
                "cadastro_municipal",
                "falta",
                f"{exc}. Pendência: {exc.pendencia}",
                dependencia="CREDENCIAL_MUNICIPAL"
                if exc.codigo is CodigoRotaMunicipal.CREDENCIAL_SEM_MECANISMO
                else "CONTRATO_MUNICIPAL",
                codigo=codigo_do_contrato(exc.codigo),
            )
        credencial = await db.scalar(
            select(CredencialMunicipalTenant.id).where(
                CredencialMunicipalTenant.tenant_id == tenant.id,
                CredencialMunicipalTenant.codigo_ibge == municipio,
                CredencialMunicipalTenant.ativa.is_(True),
            )
        )
        if registro.exige_credencial_municipal and credencial is None:
            return _item(
                "cadastro_municipal",
                "falta",
                f"o município {municipio} exige credencial municipal: POST /v1/credenciais-municipais",
                dependencia="CREDENCIAL_MUNICIPAL",
                codigo=CodigoErro.CREDENCIAL_MUNICIPAL_AUSENTE,
            )
        faltando = emissao_municipal.declaracoes_faltando(
            dict(config.extra or {}), do_pedido=modelo == ModeloV2.NFSE_MUNICIPAL
        )
        if faltando:
            # A mesma recusa da emissão: declaração do RPS que a configuração não traz e que não é presumida.
            return _item(
                "cadastro_municipal",
                "falta",
                "configuração fiscal da rota municipal sem "
                + ", ".join(f"`{c}`" for c in faltando)
                + ": PUT /v1/me/config-fiscal (extra)",
                codigo=CodigoErro.PEDIDO_INVALIDO,
            )
        return _item("cadastro_municipal", "ok", f"rota municipal ABRASF 2.04 de {registro.nome}")
    if not decisao.permitido:
        return _item(
            "cadastro_municipal",
            "falta",
            f"{decisao.motivo}: {decisao.pendencia}",
            codigo=CodigoErro.NFSE_ROTA_INDEFINIDA,
        )
    return _item("cadastro_municipal", "ok", decisao.motivo)


async def _serie(
    db: AsyncSession,
    tenant: Tenant,
    modelo: str,
    serie: int,
    config: TenantFiscalConfig | None,
    *,
    cnpj: str,
    ambiente: str,
) -> ItemOut:
    if modelo in CODIGO_DO_MODELO:
        proximo = await numeracao.proximo(
            db,
            tenant.id,
            emitente=cnpj,
            ambiente=tp_amb_do_contrato_v2(ambiente),
            serie=serie,
            modelo=int(CODIGO_DO_MODELO[modelo]),
        )
        return _item("serie", "ok", f"série {serie}: próximo número {proximo} (nada foi reservado)")
    if config is None:
        return _item("serie", "falta", "a série da DPS vem da configuração fiscal do município")
    return _item(
        "serie",
        "ok",
        f"série da DPS {config.serie_dps}: próximo número {config.proximo_numero_dps}",
    )


async def _emitente_do_tenant(db: AsyncSession, tenant: Tenant, cnpj: str) -> bool:
    """O CNPJ é do tenant: estabelecimento, empresa (raiz), prestador da configuração fiscal ou certificado.

    Só consulta linhas deste tenant: a resposta não depende de o CNPJ existir em outro.
    """
    cadastrado = await db.scalar(
        select(
            or_(
                exists().where(
                    Estabelecimento.tenant_id == tenant.id, Estabelecimento.cnpj == cnpj
                ),
                exists().where(
                    Empresa.tenant_id == tenant.id, Empresa.cnpj_raiz == raiz_cnpj(cnpj)
                ),
                exists().where(
                    TenantFiscalConfig.tenant_id == tenant.id,
                    TenantFiscalConfig.cnpj_prestador == cnpj,
                ),
            )
        )
    )
    if cadastrado:
        return True
    certificados_do_tenant = await db.scalars(
        select(TenantCertificate.cnpj).where(TenantCertificate.tenant_id == tenant.id)
    )
    return any(mesma_raiz(c, cnpj) for c in certificados_do_tenant)


# ------------------------------------------------------------------------------------------- rota


@router.get(
    "/preflight",
    response_model=PreflightOut,
    summary="O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente",
    responses={422: {"description": "CNPJ, UF ou município inválido para o modelo"}},
)
async def preflight(
    modelo: Annotated[
        Literal["nfe", "nfce", "nfse", "nfse-nacional", "nfse-municipal"],
        Query(
            description=(
                "`nfse`: a rota que a v1 escolhe pela configuração fiscal; `nfse-nacional` e `nfse-municipal`: o modelo "
                "do contrato v2, com a recusa que a emissão daria se o município for da outra rota"
            )
        ),
    ],
    ambiente: Literal["simulacao", "homologacao", "producao"],
    cnpj: Annotated[
        Cnpj,
        Query(
            description=(
                "CNPJ do emitente, 14 posições (alfanumérico aceito; máscara e minúscula normalizadas); "
                "tem de ser do tenant"
            ),
        ),
    ],
    uf: str | None = Query(
        default=None,
        pattern=r"^[A-Za-z]{2}$",
        description="UF do emitente: obrigatória na NF-e/NFC-e; na NFS-e, se vier, tem de ser a do município",
    ),
    municipio: str | None = Query(
        default=None, pattern=r"^[0-9]{7}$", description="código IBGE: obrigatório na NFS-e"
    ),
    serie: int = Query(
        default=1,
        ge=1,
        le=999,
        description="série da NF-e/NFC-e; na NFS-e a série é a da configuração fiscal do município",
    ),
    versao_qrcode: Literal["2", "3"] = Query(
        default="3",
        description="versão do QR Code da NFC-e que será emitida: o CSC só é conferido no v2",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PreflightOut:
    if not cnpj_valido(cnpj):
        raise _invalido("cnpj inválido (dígito verificador)")
    if not await _emitente_do_tenant(db, tenant, cnpj):
        # Mesma resposta para CNPJ de outro tenant e CNPJ de ninguém: nada aqui olha fora deste tenant.
        raise _invalido(
            "cnpj não é emitente deste tenant: cadastre a empresa ou o estabelecimento, ou o certificado"
        )
    config: TenantFiscalConfig | None = None
    if modelo not in CODIGO_DO_MODELO:
        localidade = localidades.municipio(municipio) if municipio else None
        if municipio is None or localidade is None:
            raise _invalido("NFS-e: informe `municipio` com o código IBGE de 7 dígitos")
        _nome, sigla = localidade
        if uf is not None and uf.upper() != sigla:
            raise _invalido(f"NFS-e: a UF {uf.upper()} não é a do município {municipio} ({sigla})")
        if modelo != "nfse" or ambiente != "simulacao":
            config = await _config_fiscal(
                db, tenant, str(ambiente_do_contrato_v2(ambiente)), municipio, cnpj
            )
        itens = [
            _ambiente(modelo, ambiente, tenant, settings, config),
            await _certificado(db, tenant, cnpj),
            _adesao_municipal(municipio),
            await _cadastro_municipal(db, tenant, modelo, config, municipio),
            await _serie(db, tenant, modelo, serie, config, cnpj=cnpj, ambiente=ambiente),
        ]
    else:
        if uf is None or uf.upper() not in siglas():
            raise _invalido(f"{modelo}: informe `uf` com a sigla da UF do emitente")
        sigla = uf.upper()
        itens = [
            _ambiente(modelo, ambiente, tenant, settings),
            await _certificado(db, tenant, cnpj),
            _credenciamento_uf(modelo, sigla),
            await _csc(db, tenant, modelo, sigla, ambiente, versao_qrcode),
            await _responsavel_tecnico(db, tenant, modelo, sigla),
            await _serie(db, tenant, modelo, serie, config, cnpj=cnpj, ambiente=ambiente),
        ]
    return PreflightOut(
        modelo=modelo,
        ambiente=ambiente,
        cnpj=cnpj,
        uf=sigla,
        municipio=municipio,
        pronto=not any(item.bloqueia for item in itens),
        itens=itens,
    )


__all__ = ["BLOQUEIAM", "router"]
