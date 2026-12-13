"""Rotas v1 da NF3e (modelo 66) com PostgreSQL real e autorizador dublê: nada sai da máquina.

Prova, pela rota HTTP: numeração transacional por tenant + CNPJ + série + ambiente (sem duplicidade sob
concorrência, número devolvido na recusa local), geração validada no XSD oficial, assinatura conferida, envio
compactado ao `NF3eRecepcaoSinc`, `nf3eProc` validado só com protocolo, desfechos sem resposta (gravado como
`SEM_CONF`, reconsultável), recusa de envelope, resposta fora do leiaute e circuito aberto (nada gravado),
produção desligada por padrão, isolamento entre tenants, reconsulta e cancelamento (110111).
"""

from __future__ import annotations

import asyncio
import base64
import gzip
from uuid import UUID

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.nf3e import SCHEMA_PROC, ler_xml, validar, validar_no_schema
from app.nf3e.autorizacao import chave_valida
from app.nfe.transporte import ErroSefazDefinitivo
from lxml import etree
from sqlalchemy import select, update

from tests.nf3e_comum import (
    NS,
    PROTOCOLO,
    AutorizadorFalso,
    endpoints,
    item,
    pedido,
    ret_cons_sit,
    ret_evento,
    ret_nf3e,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
JUSTIFICATIVA = "Cancelamento por erro na leitura do medidor"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _tenant(
    cliente, sessao_db, slug: str, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    from app.certificates import service as certificados

    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": slug})
    assert criado.status_code == 201, criado.text
    corpo = criado.json()
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": list(escopos)},
        headers={"X-API-Key": corpo["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    await certificados.registrar(
        sessao_db, UUID(corpo["id"]), apelido="a1", pfx=gerar_pfx(), senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {"cabecalho": {"X-API-Key": rotacao.json()["api_key"]}, "tenant_id": UUID(corpo["id"])}


@pytest.fixture(autouse=True)
async def _endpoints(sessao_db):
    sessao_db.add_all(endpoints())
    await sessao_db.commit()


@pytest.fixture
async def emissor(cliente, sessao_db):
    return await _tenant(cliente, sessao_db, "nf3e-a")


@pytest.fixture
def autorizador(app_teste):
    falso = AutorizadorFalso(
        recepcao=lambda chave: ret_nf3e(chave),
        consulta=lambda chave: ret_cons_sit(chave),
        evento=lambda chave: ret_evento(chave),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    return falso


async def _documentos():
    from app.db.models.invoice import FiscalDocument
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(FiscalDocument).order_by(FiscalDocument.numero))).all()


async def _emitir(cliente, emissor, **extra):
    return await cliente.post("/v1/nf3e/emitir", json=pedido(**extra), headers=emissor["cabecalho"])


class TestEmissao:
    async def test_autorizada_grava_nf3eproc_validado_e_assinado(
        self, cliente, emissor, autorizador
    ) -> None:
        resposta = await _emitir(cliente, emissor)

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["situacao"] == "autorizado" and corpo["autorizado"] is True
        assert corpo["protocolo"] == PROTOCOLO and corpo["cstat"] == "100"
        assert corpo["numero"] == "1" and corpo["serie"] == "1" and corpo["ambiente"] == "homologacao"
        chave = corpo["chave"]
        assert chave_valida(chave) and chave[:2] == "43" and chave[20:22] == "66"
        assert chave[6:20] == "11222333000181" and chave[22:25] == "001" and chave[25:34] == "000000001"

        (documento,) = await _documentos()
        validar(documento.xml_assinado.encode())
        validar_no_schema(ler_xml(documento.xml_autorizado.encode()), SCHEMA_PROC, rotulo="nf3eProc")
        raiz = ler_xml(documento.xml_assinado.encode())
        referencia = raiz.find(f".//{{{NS_DSIG}}}Reference")
        assert referencia is not None and referencia.get("URI") == f"#NF3e{chave}"
        assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpAmb") == "2"
        assert raiz.findtext(f".//{{{NS}}}total/{{{NS}}}vNF") == "120.00"
        assert raiz.findtext(f".//{{{NS}}}total/{{{NS}}}vTotDFe") == "120.00"
        qrcode = raiz.findtext(f".//{{{NS}}}qrCodNF3e")
        assert qrcode == f"https://dfe-portal.svrs.rs.gov.br/nf3e/qrCode?chNF3e={chave}&tpAmb=2"

        # O envio foi o compactado do NF3eRecepcaoSinc, com a NF3e assinada que ficou gravada.
        (servico, envio), *_ = autorizador.chamadas
        assert servico == "recepcao"
        dados = next(e for e in etree.fromstring(envio).iter() if etree.QName(e).localname == "nf3eDadosMsg")
        assert gzip.decompress(base64.b64decode(dados.text)) == documento.xml_assinado.encode()

    async def test_rejeitada_grava_o_motivo_sem_prova(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", motivo="Rejeicao: Data de Emissao muito atrasada", com_protocolo=False
        )
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["situacao"], corpo["cstat"], corpo["autorizado"]) == ("nao_autorizado", "228", False)
        (documento,) = await _documentos()
        assert documento.xml_autorizado is None and documento.protocolo is None
