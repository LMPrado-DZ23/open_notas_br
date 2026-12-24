"""Cliente SOAP do `NFeDistribuicaoDFe`: consulta, persiste e respeita o consumo.

**Procedência do contrato, explicitamente separada** (detalhe em `docs/INVESTIGACAO-WSDL-DFE.md`):

| Elemento | Onde veio |
|---|---|
| endpoint de produção `www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/...asmx`, serviço 1.00 | **página oficial** do portal NF-e (sha256 registrado em `sources/`) |
| endpoint de homologação `hom1.nfe.fazenda.gov.br/...` | **página oficial** do portal NF-e de homologação (`sources/oficiais/webservices-nfe-2026-12-15`); o `hom.nfe...` informado antes pelo dono não consta nela |
| namespace, operação, `nfeDadosMsg`, SOAP 1.2, wrapper `nfeDistDFeInteresse` | **duas implementações independentes** (NFePHP e Zeus DFe.NET) que concordam entre si |
| `distDFeInt`, `docZip`, `cStat` | **XSD oficial** do leiaute 1.01 (já no repositório) |

O WSDL oficial em si não foi obtido: os hosts do Ambiente Nacional respondem **403** a cliente automatizado
(homologação e produção, GET e POST, com e sem cookies/Referer). O 403 é de HTTP, não de mTLS: o aperto de mão TLS
conclui com o certificado do servidor e **sem exigir certificado de cliente** — não há A1 no ambiente para testar
mTLS de qualquer forma (D27-A).

Controle de consumo: `656` (consumo indevido) **não é retentado**. Repetir de imediato é exatamente o que agrava o
bloqueio; o retorno traz a marca e quem chama decide quando voltar.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.nfe import dfe_repositorio
from app.nfe.dfe import (
    CSTAT_COM_DOCUMENTO,
    CSTAT_CONSUMO_INDEVIDO,
    CSTAT_SEM_DOCUMENTO,
    ResultadoDistDFe,
    interpretar_retorno,
    montar_cons_chave,
    montar_cons_nsu,
    montar_dist_nsu,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.recebidos.intervalos import retomar_do_an, sem_nsu
from app.recebidos.uso_do_an import no_prazo

#: Envelope de dois níveis, action e retorno: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.NFE_DISTRIBUICAO_DFE


class ConsultaDFeInvalida(ValueError):
    """Pedido mal formado: dois modos ao mesmo tempo, ou nenhum."""


@dataclass(frozen=True, slots=True)
class PedidoDFe:
    """Um dos três modos do leiaute. Exatamente um campo preenchido."""

    ult_nsu: str | None = None
    nsu: str | None = None
    chave: str | None = None

    def __post_init__(self) -> None:
        preenchidos = [campo for campo in (self.ult_nsu, self.nsu, self.chave) if campo]
        if len(preenchidos) != 1:
            raise ConsultaDFeInvalida(
                "informe exatamente um modo: ult_nsu (distNSU), nsu (consNSU) ou chave (consChNFe)"
            )


@dataclass(frozen=True, slots=True)
class ResumoConsulta:
    resultado: ResultadoDistDFe
    persistencia: dfe_repositorio.ResumoPersistencia
    xml_pedido: bytes

    @property
    def consumo_indevido(self) -> bool:
        return self.resultado.cstat == CSTAT_CONSUMO_INDEVIDO

    @property
    def deve_continuar(self) -> bool:
        """Ainda há NSU a buscar: quem chama pode pedir outro lote (respeitando o intervalo oficial)."""
        return self.resultado.ha_mais and not self.consumo_indevido


def montar_pedido(*, cnpj: str, pedido: PedidoDFe, ambiente: str, uf: str | None) -> bytes:
    if pedido.ult_nsu is not None:
        return montar_dist_nsu(cnpj=cnpj, ult_nsu=pedido.ult_nsu, ambiente=ambiente, uf=uf)
    if pedido.nsu is not None:
        return montar_cons_nsu(cnpj=cnpj, nsu=pedido.nsu, ambiente=ambiente, uf=uf)
    return montar_cons_chave(cnpj=cnpj, chave=pedido.chave or "", ambiente=ambiente, uf=uf)


async def consultar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    pedido: PedidoDFe,
    url: str,
    ambiente: str,
    transporte: TransporteSOAP,
    uf: str | None = None,
    persistir: bool = True,
    ao_responder: Callable[[ResultadoDistDFe], Awaitable[None]] | None = None,
) -> ResumoConsulta:
    """Monta o pedido, envia ao autorizador, interpreta o retorno e persiste o que veio.

    `ao_responder` vê o retorno antes de qualquer conferência do lote. No consumo indevido (656) nada do lote é
    gravado; o `ultNSU` de um `distNSU` é o ponto de retomada (NT 2014.002 §3.11.4.1, p. 15) e o controle o adota,
    registrando o intervalo pulado (`app.recebidos.intervalos`).
    """
    xml = montar_pedido(cnpj=cnpj, pedido=pedido, ambiente=ambiente, uf=uf)
    resposta: RespostaSefaz = await no_prazo(
        ClienteSefaz(transporte).chamar(url=url, xml_fiscal=xml, servico=SERVICO)
    )
    resultado = interpretar_retorno(resposta.elemento)
    if ao_responder is not None:
        await ao_responder(resultado)

    if resultado.cstat == CSTAT_CONSUMO_INDEVIDO and persistir:
        # A tentativa arma o intervalo mínimo entre consultas.
        await dfe_repositorio.registrar_tentativa(sessao, tenant_id)
        if pedido.ult_nsu is not None:
            await retomar_do_an(
                sessao,
                await dfe_repositorio.controle_do_tenant(sessao, tenant_id),
                do_an=resultado.ultimo_nsu,
                max_do_an=resultado.max_nsu,
                pedido=pedido.ult_nsu,
                tenant_id=tenant_id,
                modelo="nfe",
                interessado=cnpj,
                ambiente=ambiente,
            )
        await sessao.commit()
        persistir = False

    if persistir:
        resumo = await dfe_repositorio.guardar(
            sessao, tenant_id=tenant_id, resultado=resultado, nsu_pedido=pedido.ult_nsu
        )
        if pedido.nsu is not None and resultado.cstat in (CSTAT_SEM_DOCUMENTO, CSTAT_COM_DOCUMENTO):
            controle_atual = await dfe_repositorio.controle_do_tenant(sessao, tenant_id)
            controle_atual.intervalos_pulados = sem_nsu(
                controle_atual.intervalos_pulados, pedido.nsu
            )
        # `guardar` só faz `flush`; sem commit a consulta responderia 200 e o documento sumiria ao fechar a
        # sessão. Custou um teste para aparecer: a rota dizia "1 documento gravado" e a listagem vinha vazia.
        await sessao.commit()
    else:
        controle = await dfe_repositorio.controle_do_tenant(sessao, tenant_id, persistir=False)
        resumo = dfe_repositorio.ResumoPersistencia(
            novos=0,
            repetidos=len(resultado.documentos),
            ultimo_nsu=controle.ultimo_nsu,
            max_nsu=controle.max_nsu,
            lacunas=(),
        )
    return ResumoConsulta(resultado=resultado, persistencia=resumo, xml_pedido=xml)


__all__ = [
    "SERVICO",
    "ConsultaDFeInvalida",
    "PedidoDFe",
    "ResumoConsulta",
    "consultar",
    "montar_pedido",
]
