"""Cliente SOAP do DF-e: envelope de dois níveis, modos do pedido, persistência e consumo indevido.

O que se prova, e por que cada item importa:

- **estrutura do envelope**: `nfeDistDFeInteresse` > `nfeDadosMsg` > `distDFeInt`, namespace padrão do serviço.
  É a estrutura em que NFePHP e Zeus DFe.NET concordam; um teste fixa a forma para ninguém "simplificar" depois;
- **três modos, exatamente um**: `distNSU`, `consNSU`, `consChNFe`; dois ao mesmo tempo é pedido inválido;
- **persistência**: o que voltou é gravado; reprocessar não duplica;
- **656 (consumo indevido)** não vira retentativa: `deve_continuar` fica falso, porque repetir agrava o bloqueio;
- **sem persistir** (`persistir=False`) não grava nada — usado em diagnóstico.
"""

from __future__ import annotations

import base64
import gzip

import pytest
from app.db.models.invoice import DfeDocumento
from app.db.models.tenant import Tenant
from app.nfe.dfe import CSTAT_CONSUMO_INDEVIDO
from app.nfe.dfe_servico import (
    NS_SERVICO,
    OPERACAO,
    SOAP_ACTION,
    ConsultaDFeInvalida,
    PedidoDFe,
    consultar,
    montar_pedido,
)
from app.nfe.transporte import TransporteSOAP
from sqlalchemy import select

NS = "http://www.portalfiscal.inf.br/nfe"
CNPJ = "11222333000181"
CHAVE = "52261211222333000181550010000000011000000019"


def retorno(*, cstat: str = "138", documentos: tuple[tuple[str, bytes], ...] = ()) -> bytes:
    lote = ""
    if documentos:
        itens = "".join(
            f'<docZip NSU="{nsu}" schema="resNFe_v1.01.xsd">'
            f"{base64.b64encode(gzip.compress(xml)).decode()}</docZip>"
            for nsu, xml in documentos
        )
        lote = f"<loteDistDFeInt>{itens}</loteDistDFeInt>"
    interno = (
        f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Documento localizado</xMotivo>"
        "<dhResp>2026-12-03T10:00:00-03:00</dhResp><ultNSU>000000000000010</ultNSU>"
        f"<maxNSU>000000000000010</maxNSU>{lote}</retDistDFeInt>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno.encode()
        + b"</soap:Body></soap:Envelope>"
    )


class Transporte(TransporteSOAP):
    """Guarda o corpo enviado e devolve uma resposta fixa."""

    def __init__(self, resposta: bytes) -> None:
        self.resposta = resposta
        self.corpo: bytes | None = None
        self.url: str | None = None

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.url = url
        self.corpo = corpo
        return self.resposta


async def _tenant(sessao_db) -> Tenant:
    tenant = Tenant(
        slug="dfe-servico", nome="DF-e Serviço", api_key_prefix="dfs", api_key_hash="hash-dfs"
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


class TestContratoDoEnvelope:
    def test_estrutura_de_dois_niveis(self) -> None:
        """`nfeDistDFeInteresse` contendo `nfeDadosMsg`: é a forma corroborada nas duas implementações."""
        xml = montar_pedido(cnpj=CNPJ, pedido=PedidoDFe(ult_nsu="10"), ambiente="2", uf="GO")
        from app.nfe.soap import envelopar

        envelope = envelopar(
            xml,
            ns_servico=NS_SERVICO,
            elemento_dados="nfeDadosMsg",
            elemento_servico=OPERACAO,
        ).decode()
        assert f'<nfeDistDFeInteresse xmlns="{NS_SERVICO}">' in envelope
        assert "<nfeDadosMsg>" in envelope
        assert "<distDFeInt" in envelope
        assert f"{NS_SERVICO}/nfeDistDFeInteresse" == SOAP_ACTION

    def test_envelope_nao_usa_prefixo_no_wrapper(self) -> None:
        """ASMX antigo do AN: o wrapper sai com namespace padrão, como no pedido documentado."""
        from app.nfe.soap import envelopar

        xml = montar_pedido(cnpj=CNPJ, pedido=PedidoDFe(nsu="5"), ambiente="2", uf=None)
        envelope = envelopar(
            xml, ns_servico=NS_SERVICO, elemento_dados="nfeDadosMsg", elemento_servico=OPERACAO
        ).decode()
        assert "ns0:" not in envelope


class TestModos:
    def test_dist_nsu(self) -> None:
        assert b"<distNSU>" in montar_pedido(
            cnpj=CNPJ, pedido=PedidoDFe(ult_nsu="000000000000010"), ambiente="2", uf="GO"
        )

    def test_cons_nsu(self) -> None:
        assert b"<consNSU>" in montar_pedido(
            cnpj=CNPJ, pedido=PedidoDFe(nsu="000000000000042"), ambiente="2", uf=None
        )

    def test_cons_chave(self) -> None:
        assert CHAVE.encode() in montar_pedido(
            cnpj=CNPJ, pedido=PedidoDFe(chave=CHAVE), ambiente="2", uf=None
        )

    def test_dois_modos_recusa(self) -> None:
        with pytest.raises(ConsultaDFeInvalida, match="exatamente um modo"):
            PedidoDFe(ult_nsu="1", nsu="2")

    def test_nenhum_modo_recusa(self) -> None:
        with pytest.raises(ConsultaDFeInvalida, match="exatamente um modo"):
            PedidoDFe()


class TestConsulta:
    async def test_consulta_persiste(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        transporte = Transporte(
            retorno(documentos=(("000000000000010", b'<resNFe xmlns="' + NS.encode() + b'"/>'),))
        )

        resumo = await consultar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ,
            pedido=PedidoDFe(ult_nsu="0"),
            url="https://hom.exemplo.invalid/dfe",
            ambiente="2",
            transporte=transporte,
        )

        assert resumo.resultado.cstat == "138"
        assert resumo.persistencia.novos == 1
        assert resumo.persistencia.ultimo_nsu == "000000000000010"
        assert transporte.url == "https://hom.exemplo.invalid/dfe"
        assert transporte.corpo is not None
        assert b"nfeDistDFeInteresse" in transporte.corpo

        gravados = (
            (
                await sessao_db.execute(
                    select(DfeDocumento).where(DfeDocumento.tenant_id == tenant.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(gravados) == 1

    async def test_reprocessar_nao_duplica(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        transporte = Transporte(
            retorno(documentos=(("000000000000010", b'<resNFe xmlns="' + NS.encode() + b'"/>'),))
        )
        for _ in range(2):
            resumo = await consultar(
                sessao_db,
                tenant_id=tenant.id,
                cnpj=CNPJ,
                pedido=PedidoDFe(ult_nsu="0"),
                url="https://hom.exemplo.invalid/dfe",
                ambiente="2",
                transporte=transporte,
            )
        assert resumo.persistencia.novos == 0
        assert resumo.persistencia.repetidos == 1

    async def test_sem_persistir_nao_grava(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        transporte = Transporte(
            retorno(documentos=(("000000000000010", b'<resNFe xmlns="' + NS.encode() + b'"/>'),))
        )
        resumo = await consultar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ,
            pedido=PedidoDFe(ult_nsu="0"),
            url="https://hom.exemplo.invalid/dfe",
            ambiente="2",
            transporte=transporte,
            persistir=False,
        )
        assert resumo.persistencia.novos == 0
        assert (
            await sessao_db.scalar(select(DfeDocumento).where(DfeDocumento.tenant_id == tenant.id))
        ) is None

    async def test_consumo_indevido_para_a_continuacao(self, sessao_db) -> None:
        """`656` não pode virar laço: repetir de imediato agrava o bloqueio."""
        tenant = await _tenant(sessao_db)
        transporte = Transporte(retorno(cstat=CSTAT_CONSUMO_INDEVIDO))

        resumo = await consultar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ,
            pedido=PedidoDFe(ult_nsu="0"),
            url="https://hom.exemplo.invalid/dfe",
            ambiente="2",
            transporte=transporte,
        )

        assert resumo.consumo_indevido is True
        assert resumo.deve_continuar is False

    async def test_137_nao_e_erro(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        transporte = Transporte(retorno(cstat="137"))
        resumo = await consultar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ,
            pedido=PedidoDFe(ult_nsu="0"),
            url="https://hom.exemplo.invalid/dfe",
            ambiente="2",
            transporte=transporte,
        )
        assert resumo.resultado.tem_documento is False
        assert resumo.consumo_indevido is False
