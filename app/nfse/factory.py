"""Escolha do adapter NFS-e: dublê quando configurado, real quando não.

Existe para não repetir a decisão em três módulos (lote, integrações, worker) — repetição que já
produziu um defeito real: cada cópia montava `SefinNacionalClient(settings)` e passava `Settings`
no parâmetro `ambiente`, que espera `AmbienteFiscal`. Como `sefin_url()` decidia por
`ambiente is AmbienteFiscal.PRODUCAO`, qualquer outra coisa caía em **homologação**, sem erro (hoje é
`ValueError`).

O cliente real precisa de duas coisas que só o serviço de emissão conhece: o `AmbienteFiscal` do
tenant (`TenantFiscalConfig.ambiente`) e o certificado A1 dele. Por isso esta fábrica devolve
`None` no caminho real — `None` significa "o serviço monta o cliente", com os dados do tenant.

`cliente_sefin` é esse "o serviço monta o cliente", num lugar só: com o adaptador que veio, ele; com
`NFSE_ADAPTER=mock`, o dublê; só fora disso o cliente real. Antes cada serviço fazia `adapter or
SefinNacionalClient(...)`, e quem chamava sem adaptador (um teste, o varredor) ganhava o cliente real
mesmo com o dublê configurado.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1
from app.core.config import Settings
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.nfse.adapter import RespostaEmissao, SefinAdapter, SefinMockAdapter, SefinNacionalClient
from app.nfse.constants import VersaoLeiaute, host_permitido


def montar_adapter(
    settings: Settings, ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
) -> SefinAdapter | None:
    """Dublê apenas quando `NFSE_ADAPTER=mock`; caso contrário, `None`.

    Nunca devolve cliente real: quem monta o cliente real é
    `app.nfse.servico.emitir`, que tem ambiente do tenant e certificado em mãos.
    """
    if settings.nfse_adapter == "mock":
        return SefinMockAdapter(ambiente)
    return None


def cliente_sefin(
    adapter: SefinAdapter | None,
    conf: Settings,
    ambiente: AmbienteFiscal,
    certificado: CertificadoA1,
    versao: VersaoLeiaute,
) -> SefinAdapter:
    """O cliente da SEFIN para este pedido: o adaptador que veio, o dublê configurado ou o cliente real."""
    if adapter is not None:
        return adapter
    if conf.nfse_adapter == "mock":
        return SefinMockAdapter(ambiente)
    return SefinNacionalClient(
        ambiente,
        certificado,
        base_url=conf.sefin_base_url or None,
        adn_base_url=None,
        permitir_host_nao_oficial=bool(conf.sefin_permitir_host_nao_oficial),
        versao_leiaute=versao,
    )


def _espelho_do_danfse(conf: Settings, ambiente: AmbienteFiscal) -> bool:
    """Documento de produção nunca vai a espelho: fora dos hosts oficiais, só homologação com a flag ligada."""
    return conf.sefin_permitir_host_nao_oficial and ambiente is AmbienteFiscal.HOMOLOGACAO


def base_do_danfse_permitida(conf: Settings, ambiente: AmbienteFiscal, base: str) -> bool:
    """Se a `base` do operador é um destino que o cliente aceitaria; conferida antes de abrir o certificado."""
    return host_permitido(
        base,
        permitir_override=_espelho_do_danfse(conf, ambiente),
        hosts_allowlist=tuple(conf.sefin_hosts_override_allowlist.split(",")),
    )


def cliente_do_danfse(
    conf: Settings,
    ambiente: AmbienteFiscal,
    certificado: CertificadoA1,
    versao: VersaoLeiaute,
    *,
    base: str,
) -> SefinNacionalClient:
    """O cliente real que busca o DANFSe no ADN, na `base` que o operador configurou (nunca uma inferida)."""
    return SefinNacionalClient(
        ambiente,
        certificado,
        base_url=conf.sefin_base_url or None,
        danfse_base_url=base,
        permitir_host_nao_oficial=_espelho_do_danfse(conf, ambiente),
        versao_leiaute=versao,
    )


async def duble_da_nota(
    sessao: AsyncSession, invoice: Invoice, documento: FiscalDocument | None = None
) -> SefinMockAdapter:
    """O dublê com os eventos já registrados nesta nota e, com `documento`, a própria NFS-e autorizada.

    Cada requisição cria o seu, e quem numera o evento é a SEFIN: sem memória, o segundo evento do mesmo tipo sairia
    com `nSeqEvento` 1, o do primeiro, e não provaria o pedido.
    """
    duble = SefinMockAdapter(invoice.ambiente)
    linhas = await sessao.scalars(
        select(InvoiceEvent).where(
            InvoiceEvent.invoice_id == invoice.id,
            InvoiceEvent.tipo.like("evento_%"),
            InvoiceEvent.status == "registrado",
        )
    )
    for linha in linhas:
        requisicao = linha.requisicao or {}
        chave = (str(requisicao.get("chave")), str(requisicao.get("codigo")), linha.sequencia)
        duble._eventos[chave] = (linha.xml_evento or "").encode()
    if documento is not None and documento.chave and documento.xml_autorizado:
        duble._emitidas[documento.chave] = RespostaEmissao(
            chave_acesso=documento.chave, nfse_xml=documento.xml_autorizado.encode()
        )
    return duble
