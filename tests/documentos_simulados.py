"""Um documento de cada modelo emitido pelo `/v2` em simulação, e o registro do que chegaria à rede.

`Rede` toma o lugar do transporte com o certificado do tenant (`transporte_do_tenant`) e do cliente da SEFIN. As
dependências das rotas ficam as de produção: o que se mede é o caminho inteiro, e nada sai da máquina.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from app.api.v1 import nfe_emissao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import select

from tests import (
    bpe_comum,
    contrato_v2_comum,
    contrato_v2_transportes_comum,
    dce_comum,
    test_bpe_v2,
    test_bpe_variantes_v2,
    test_dce_v2,
    test_nf3e_contrato_v2,
)
from tests.dfe_servicos_comum import DOCUMENTOS

MODELO_DO_PREFIXO = {
    "NFe": ("55", "65"),
    "CTeRecepcaoOS": ("67",),
    "CTe": ("57", "67"),
    "MDFe": ("58",),
    "BPe": ("63",),
    "NFCom": ("62",),
    "NFAg": ("75",),
    "NFGas": ("76",),
    "NF3e": ("66",),
}


@dataclass
class Rede:
    """O que chegou ao transporte real, em ordem. `resposta` decide o retorno; sem ela, a conexão cai."""

    envios: list[tuple[str, bytes]] = field(default_factory=list)
    resposta: Callable[[bytes], Awaitable[bytes]] | None = None

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.envios.append((url, corpo))
        if self.resposta is None:
            raise ConnectionError("a rede do teste não responde")
        return await self.resposta(corpo)


@dataclass(frozen=True)
class Emitido:
    modelo: str
    cabecalho: dict[str, str]
    referencia: str
    chave: str
    invoice_id: str | None = None


def instalar_rede(app: Any, monkeypatch: Any) -> Rede:
    """Volta às dependências de produção e põe o registro no lugar da conexão com o certificado."""
    rede = Rede()

    async def aberto(*_: Any, **__: Any) -> Rede:
        return rede

    app.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
    monkeypatch.setattr("app.nfe.transporte_tenant.transporte_do_tenant", aberto)
    return rede


async def cadastrar_todos_os_enderecos(sessao: Any) -> None:
    """Um endereço por serviço, modelo, UF e ambiente: a recusa medida nunca é por falta de cadastro."""
    ja = {
        (linha.uf, linha.modelo, linha.ambiente, linha.servico)
        for linha in await sessao.scalars(select(WebserviceSefaz))
    }
    for servico, uf, ambiente in product(ServicoSefaz, ("GO", "RS", "SP", "AN"), ("1", "2")):
        modelos = next((m for p, m in MODELO_DO_PREFIXO.items() if servico.startswith(p)), ())
        for modelo in modelos:
            if (uf, modelo, ambiente, servico) not in ja:
                sessao.add(
                    WebserviceSefaz(
                        uf=uf,
                        modelo=modelo,
                        ambiente=ambiente,
                        servico=servico,
                        url=f"https://autorizador.invalid/{modelo}/{servico.value}",
                        versao_soap="1.2",
                        versao_layout="4.00",
                        fonte_url="https://www.gov.br/",
                        autorizador="SVRS" if uf == "RS" else uf,
                    )
                )
    await sessao.commit()


async def _emitir(
    cliente: Any, sessao: Any, modelo: str, cabecalho: dict[str, str], corpo: dict[str, Any]
) -> Emitido:
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": corpo["referencia"]},
    )
    assert resposta.status_code in (201, 504), resposta.text
    achado = (
        await sessao.execute(
            select(FiscalDocument.chave, FiscalDocument.invoice_id)
            .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
            .where(DocumentoV2.referencia == corpo["referencia"])
        )
    ).one()
    return Emitido(modelo, cabecalho, corpo["referencia"], achado.chave, str(achado.invoice_id))


async def emitir_simulado(
    modelo: str, cliente: Any, sessao: Any, tenant_pronto: dict[str, Any], **extra: Any
) -> Emitido:
    """Emite pelo `/v2` em simulação e devolve a chave. O tenant é o do modelo, com o certificado do emitente."""
    if modelo in ("nfe", "nfce"):
        monta = contrato_v2_comum.pedido if modelo == "nfe" else contrato_v2_comum.pedido_nfce
        return await _emitir(cliente, sessao, modelo, tenant_pronto["cabecalho"], monta(**extra))
    if modelo in contrato_v2_transportes_comum.MODELOS:
        corpo = contrato_v2_transportes_comum.pedido(modelo, **{"ambiente": "simulacao", **extra})
        return await _emitir(cliente, sessao, modelo, tenant_pronto["cabecalho"], corpo)
    if modelo == "nf3e":
        corpo = test_nf3e_contrato_v2._corpo("simulacao", **extra)
        return await _emitir(cliente, sessao, modelo, tenant_pronto["cabecalho"], corpo)
    if modelo == "dce":
        dados = await dce_comum.tenant_dce(cliente, sessao)
        return await _emitir(
            cliente, sessao, modelo, dados["cabecalho"], test_dce_v2.pedido(**extra)
        )
    if modelo.startswith("bpe"):
        dados = await bpe_comum.tenant_bpe(cliente, sessao)
        corpo = (
            test_bpe_v2.pedido(**extra)
            if modelo == "bpe"
            else test_bpe_variantes_v2.pedido(modelo.removeprefix("bpe-"), **extra)
        )
        return await _emitir(cliente, sessao, modelo, dados["cabecalho"], corpo)
    (doc,) = [d for d in DOCUMENTOS if d.slug == modelo]
    dados = await getattr(doc.comum, f"tenant_{modelo}")(cliente, sessao)
    return await _emitir(cliente, sessao, modelo, dados["cabecalho"], doc.pedido_v2(**extra))


__all__ = [
    "Emitido",
    "Rede",
    "cadastrar_todos_os_enderecos",
    "emitir_simulado",
    "instalar_rede",
]
