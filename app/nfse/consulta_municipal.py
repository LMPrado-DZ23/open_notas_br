"""Consultas de leitura ao webservice municipal ABRASF 2.04: serviços prestados, tomados e faixa.

`ConsultarNfseServicoPrestado`, `ConsultarNfseServicoTomado` e `ConsultarNfsePorFaixa` (manual 7.2.8 a
7.2.10). Só leem: nada é gravado além do que a consulta já grava (o uso do certificado A1 que abre o mTLS).

**Isolamento por tenant**: quem consulta é sempre o prestador (ou consulente) da própria configuração fiscal
do tenant, com o CNPJ do seu certificado ativo. O pedido não aceita CNPJ de outro contribuinte para o
`Prestador`/`Consulente`: perguntar pelas notas de terceiros seria usar o certificado de um tenant para ler os
dados de outro. Os demais filtros (tomador, intermediário, prestador na consulta de tomadas) só restringem.

**Produção**: consultar abre o A1 contra o webservice de produção do município, então exige o escopo de
emissão mesmo sendo `GET` (`exigir_escopo_de_consulta`, a régua da consulta da NF-e), antes do certificado e da
rede. Não passa pela habilitação do modelo: consultar não emite, não cancela nem consome número.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core.config import Settings
from app.core.transmissao import exigir_escopo_de_consulta
from app.core.vault import obter_cofre
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.nfse.abrasf204.driver import DriverAbrasf204, TransporteSoapAbrasf
from app.nfse.abrasf204.modelo import IdentificacaoPessoa
from app.nfse.abrasf204.roteamento import emissor_do_registro
from app.nfse.emissao_municipal import CREDENCIAL_SUPORTADA, _ambiente, _cpf_cnpj
from app.nfse.servico import (
    CertificadoAusente,
    RepresentacaoNaoAutorizada,
    _config_do_tenant,
)
from notasbr.cadastros import normalizar_cnpj


def pessoa(documento: str | None, *, papel: str) -> IdentificacaoPessoa | None:
    """Filtro opcional da consulta: CPF ou CNPJ (`ErroDeEmissao` se não for um dos dois)."""
    return None if documento is None else IdentificacaoPessoa(_cpf_cnpj(documento, papel=papel))


async def preparar(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    ambiente: AmbienteFiscal,
    municipio_ibge: str | None,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
) -> tuple[DriverAbrasf204, IdentificacaoPessoa]:
    """O driver do município da configuração fiscal e o prestador (o próprio tenant) que consulta."""
    exigir_escopo_de_consulta(tenant, ambiente=ambiente)
    titular = await certificados.ativo(sessao, tenant.id)
    config = await _config_do_tenant(
        sessao,
        tenant.id,
        ambiente,
        municipio_ibge,
        certificado_cnpj=titular.cnpj if titular is not None else None,
    )
    emissor = await emissor_do_registro(
        sessao,
        codigo_ibge=config.municipio_ibge,
        ambiente=_ambiente(config.ambiente.value),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=CREDENCIAL_SUPORTADA,
    )
    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise CertificadoAusente(
            "nenhum certificado A1 ativo. Envie o .pfx em POST /v1/me/certificados."
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="consulta_nfse_municipal", settings=settings
    )
    cnpj = (config.cnpj_prestador or "").strip() or certificado.cnpj or ""
    if normalizar_cnpj(cnpj) != normalizar_cnpj(certificado.cnpj):
        raise RepresentacaoNaoAutorizada(
            "rota municipal ABRASF: o certificado não é do prestador e o padrão 2.04 não prevê "
            "procuração",
            situacao="MUNICIPAL_SEM_PROCURACAO",
        )
    prestador = IdentificacaoPessoa(
        _cpf_cnpj(cnpj, papel="prestador"),
        inscricao_municipal=config.inscricao_municipal or emissor.inscricao_municipal,
    )
    return emissor.montar_driver(transporte=transporte), prestador
