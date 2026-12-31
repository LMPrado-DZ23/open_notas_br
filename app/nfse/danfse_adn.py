"""A fonte do DANFSe oficial no ADN (manual do ADN v2.1, seção 1.5), desligada enquanto a base não tem fonte.

O manual dá a rota relativa (`GET /danfse/{chaveAcesso}`) e nenhuma fonte versionada dá a base
(`app.nfse.adapter.PENDENCIA_ROTA_DANFSE`). Sem `NFSE_DANFSE_BASE_URL_<AMBIENTE>`, nada é consultado, nem o certificado
aberto: o DANFSe sai da geração própria com o motivo `rota-sem-fonte`.

Com a base, `NFSE_ADAPTER=mock` usa o dublê com a nota gravada, que nunca toca a rede; o modo real é mTLS com o A1 ativo
do tenant. Cada impedimento local tem o seu motivo, que vai no cabeçalho `X-DANFSe-Reserva`.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.certificates.service import ErroDeCertificadoDeTenant
from app.core.config import Settings
from app.danfe.marca_dagua import SituacaoImpressa
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.nfse.constants import LeiauteIndisponivel
from app.nfse.factory import base_do_danfse_permitida, cliente_do_danfse, duble_da_nota
from app.nfse.leiaute import versao_do_xml
from app.nfse.simulada import nota_simulada

ROTA_SEM_FONTE = "rota-sem-fonte"
HOST_NAO_PERMITIDO = "host-nao-permitido"
SEM_XML_AUTORIZADO = "sem-xml-autorizado"
XML_ILEGIVEL = "xml-ilegivel"
SEM_CERTIFICADO = "sem-certificado"
CERTIFICADO_INUTILIZAVEL = "certificado-inutilizavel"
LEIAUTE_SEM_ENDPOINT = "leiaute-sem-endpoint"
#: Nota cancelada, substituída ou de situação incerta: nada garante que o PDF do ADN traga a marca d'água; sai o nosso.
NOTA_NAO_VIGENTE = "nota-nao-vigente"


class ClienteDanfse(Protocol):
    """O que a rota usa do cliente: buscar o PDF e fechar a conexão."""

    def danfse(self, chave: str) -> bytes | None: ...

    def fechar(self) -> None: ...


@dataclass(frozen=True, slots=True)
class FonteDoAdn:
    """O cliente do ADN ou, sem ele, o motivo."""

    cliente: ClienteDanfse | None
    motivo: str = ""


def _base(settings: Settings, ambiente: AmbienteFiscal) -> str:
    if ambiente is AmbienteFiscal.PRODUCAO:
        return settings.nfse_danfse_base_url_producao
    return settings.nfse_danfse_base_url_homologacao


async def fonte_do_adn(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    settings: Settings,
    *,
    situacao: SituacaoImpressa = SituacaoImpressa.VIGENTE,
) -> FonteDoAdn:
    """O cliente do ADN para o DANFSe deste documento, ou o motivo de não haver um."""
    base = _base(settings, documento.ambiente)
    if not base:
        return FonteDoAdn(None, ROTA_SEM_FONTE)
    if not base_do_danfse_permitida(settings, documento.ambiente, base):
        return FonteDoAdn(None, HOST_NAO_PERMITIDO)
    if situacao is not SituacaoImpressa.VIGENTE:
        return FonteDoAdn(None, NOTA_NAO_VIGENTE)
    if not documento.xml_autorizado:
        # Sem XML autorizado não há DANFSe, nem do ADN: a geração própria responde com a recusa.
        return FonteDoAdn(None, SEM_XML_AUTORIZADO)
    try:
        versao = versao_do_xml(documento.xml_autorizado)
    except ValueError:
        return FonteDoAdn(None, XML_ILEGIVEL)
    if settings.nfse_adapter == "mock" or await nota_simulada(sessao, invoice):
        return FonteDoAdn(await duble_da_nota(sessao, invoice, documento))
    try:
        registro = await certificados.ativo(sessao, tenant.id)
        if registro is None:
            return FonteDoAdn(None, SEM_CERTIFICADO)
        certificado = await certificados.abrir_para_uso(
            sessao, registro, operacao="danfse_adn", settings=settings
        )
    except (ErroCertificado, ErroDeCertificadoDeTenant):
        # A tentativa de uso que falhou também fica na trilha do certificado.
        await sessao.commit()
        return FonteDoAdn(None, CERTIFICADO_INUTILIZAVEL)
    # O uso do certificado fica gravado já: a consulta vem a seguir e nada espera a rede travado.
    await sessao.commit()
    try:
        cliente = cliente_do_danfse(settings, documento.ambiente, certificado, versao, base=base)
    except LeiauteIndisponivel:
        return FonteDoAdn(None, LEIAUTE_SEM_ENDPOINT)
    except (ErroCertificado, ssl.SSLError):
        # O contexto do mTLS não carrega o par (chave que não é do certificado, cadeia corrompida).
        return FonteDoAdn(None, CERTIFICADO_INUTILIZAVEL)
    return FonteDoAdn(cliente)
