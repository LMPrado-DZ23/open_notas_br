"""O cliente do ADN que busca o DANFSe oficial de uma NFS-e já autorizada (manual do ADN v2.1, seção 1.5).

Com `NFSE_ADAPTER=mock` a fonte é o dublê (`SefinMockAdapter.danfse`), que nunca toca a rede. No modo real a consulta
é mTLS com o certificado A1 ativo do tenant, como toda chamada ao ADN; sem certificado utilizável, sem endpoint
publicado para o par (ambiente, versão) ou com XML ilegível, não há fonte, e o DANFSe sai da geração própria.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.certificates.service import ErroDeCertificadoDeTenant
from app.core.config import Settings
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.nfse.adapter import SefinMockAdapter, SefinNacionalClient
from app.nfse.leiaute import versao_do_xml


class FonteDanfseAdn(Protocol):
    """O que a rota usa da fonte: buscar o PDF e fechar a conexão."""

    def danfse(self, chave: str) -> bytes | None: ...

    def fechar(self) -> None: ...


async def fonte_do_adn(
    sessao: AsyncSession, tenant: Tenant, documento: FiscalDocument, settings: Settings
) -> FonteDanfseAdn | None:
    """O cliente do ADN para o DANFSe deste documento, ou `None` quando não há como consultá-lo."""
    if settings.nfse_adapter == "mock":
        return SefinMockAdapter(documento.ambiente)
    try:
        versao = versao_do_xml(documento.xml_autorizado)
        registro = await certificados.ativo(sessao, tenant.id)
        if registro is None:
            return None
        certificado = await certificados.abrir_para_uso(
            sessao, registro, operacao="danfse_adn", settings=settings
        )
        return SefinNacionalClient(documento.ambiente, certificado, versao_leiaute=versao)
    except (ValueError, ErroCertificado, ErroDeCertificadoDeTenant):
        # `LeiauteIndisponivel` é `ValueError`: o par (ambiente, versão) sem endpoint publicado também cai aqui.
        return None


__all__ = ["FonteDanfseAdn", "fonte_do_adn"]
