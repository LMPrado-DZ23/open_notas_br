"""Agregador de rotas da API v1."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    aliquotas_ibscbs,
    apuracoes,
    auditoria,
    cadastro,
    certificados,
    cnpj,
    consulta,
    consumidores,
    contingencia,
    credenciais,
    emissoes,
    emissoes_substituicao,
    erros,
    fretes,
    health,
    identidade,
    integracoes,
    lotes,
    municipios,
    nfce,
    nfe,
    nfe_consulta,
    nfe_danfe,
    nfe_dfe,
    nfe_documentos,
    nfe_emissao,
    nfe_eventos,
    nfe_eventos_rtc,
    nfe_inutilizacao,
    nfe_manifestacao,
    nfe_recibo,
    nfse_lotes_rps,
    nfse_municipal,
    observabilidade,
    regras_documento,
    representacoes,
    responsavel_tecnico,
    tabelas,
    tax,
    tenants,
    transportes,
    transportes_consulta,
    transportes_cteos,
    transportes_eventos,
    transportes_eventos_mdfe,
    transportes_mdfe_dfe,
    transportes_mdfe_nao_encerrados,
    transportes_status,
    transportes_transmissao,
    tributario,
    vinculos,
)

router = APIRouter()
router.include_router(health.router)
router.include_router(consulta.router)
router.include_router(municipios.router)
router.include_router(cadastro.router)
router.include_router(erros.router)
router.include_router(credenciais.router)
router.include_router(observabilidade.router)
router.include_router(admin.router)
router.include_router(fretes.router)
router.include_router(tenants.router)
router.include_router(consumidores.router)
router.include_router(consumidores.router_admin)
router.include_router(vinculos.router)
router.include_router(certificados.router)
router.include_router(emissoes.router)
router.include_router(emissoes_substituicao.router)
router.include_router(nfse_lotes_rps.router)
router.include_router(nfse_municipal.router)
router.include_router(cnpj.router)
router.include_router(tax.router)
router.include_router(aliquotas_ibscbs.router)
router.include_router(responsavel_tecnico.router)
router.include_router(regras_documento.router)
router.include_router(tabelas.router)
router.include_router(nfe.router)
router.include_router(nfce.router)
router.include_router(contingencia.router)
router.include_router(nfe_consulta.router)
router.include_router(nfe_danfe.router)
router.include_router(nfe_dfe.router)
router.include_router(nfe_manifestacao.router)
router.include_router(nfe_eventos_rtc.router)
router.include_router(identidade.router)
router.include_router(nfe_documentos.router)
router.include_router(nfe_eventos.router)
router.include_router(nfe_inutilizacao.router)
router.include_router(tributario.router)
router.include_router(nfe_recibo.router)
router.include_router(nfe_emissao.router)
router.include_router(auditoria.router)
router.include_router(apuracoes.router)
router.include_router(lotes.router)
router.include_router(integracoes.router)
router.include_router(representacoes.router)

__all__ = ["router"]
router.include_router(transportes.router)
router.include_router(transportes_eventos.router)
router.include_router(transportes_eventos_mdfe.router)
router.include_router(transportes_transmissao.router)
router.include_router(transportes_cteos.router)
router.include_router(transportes_status.router)
router.include_router(transportes_consulta.router)
router.include_router(transportes_mdfe_nao_encerrados.router)
router.include_router(transportes_mdfe_dfe.router)
