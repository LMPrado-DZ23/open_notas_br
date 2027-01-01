"""Prova de integração da NFS-e nacional: geração da DPS, armazenamento e representação (DANFSe) pela rota.

Mesmo critério de `tests/test_integracao_nfe_nfce.py`. `POST /v1/emissoes` com `NFSE_ADAPTER=mock` usa o dublê
`SefinMockAdapter` no lugar da SEFIN — nenhuma chamada sai da máquina. O dublê é envolvido aqui só para
**capturar** os bytes da DPS que saíram para o autorizador.

- **geração**: a DPS que saiu conferida campo a campo contra o pedido e a configuração fiscal, validada no
  `DPS_v1.02.xsd` oficial carregado pelo teste, e assinada com o certificado de TESTE do tenant (verificação
  independente em `tests/verificacao_xmldsig.py`);
- **armazenamento**: depois de descartar o pool, a DPS gravada é byte a byte a que saiu e o XML autorizado
  servido por `GET /v1/emissoes/{id}` é byte a byte o gravado; o tenant B recebe 404 para a emissão do A;
- **representação**: `GET /v1/emissoes/{id}/danfse` desenha o PDF a partir do XML gravado e o texto do PDF traz
  chave, prestador, descrição e valor do pedido; o B recebe 404. A fidelidade campo a campo contra o gerador
  oficial da Receita está em `tests/test_danfse_oraculo_oficial.py`.
"""

from __future__ import annotations

import re
import uuid
from decimal import Decimal
from io import BytesIO

import pytest
from app.api.v1 import emissoes as rota_emissoes
from app.core.config import Settings, get_settings
from app.db.models.invoice import FiscalDocument
from app.db.session import dispose_engine, obter_sessionmaker
from app.nfse.adapter import SefinMockAdapter
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import select

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

NS = "{http://www.sped.fazenda.gov.br/nfse}"
CONFIG = {
    "municipio_ibge": "3550308",
    "regime_inicio": "2020-01-01",
    "uf": "SP",
    "ambiente": "homologacao",
    "codigo_tributacao_nacional": "010701",
    "serie_dps": "7",
    "aliquota_iss": 0.05,
    "simples_nacional": False,
    "regime_tributario": 3,
}
PEDIDO = {
    "valor": "1234.56",
    "descricao": "Consultoria em integracao fiscal",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "municipio_ibge": "3550308",
}


@pytest.fixture
def dps_enviadas(monkeypatch) -> list[bytes]:
    """Captura a DPS assinada no ponto em que ela sai para o autorizador (o dublê da SEFIN)."""
    enviadas: list[bytes] = []

    class Capturador(SefinMockAdapter):
        def emitir(self, dps_assinada: bytes):
            enviadas.append(dps_assinada)
            return super().emitir(dps_assinada)

    monkeypatch.setattr(rota_emissoes, "SefinMockAdapter", Capturador)
    return enviadas


async def _prestador(cliente, slug: str) -> dict:
    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": f"{slug} LTDA"})
    assert criado.status_code == 201, criado.text
    cabecalho = {"X-API-Key": criado.json()["api_key"]}
    config = await cliente.put("/v1/me/config-fiscal", json=CONFIG, headers=cabecalho)
    assert config.status_code in (200, 201), config.text
    pfx = gerar_pfx()
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {
        "id": criado.json()["id"],
        "cabecalho": cabecalho,
        "cert_der": certificado_der(pfx, SENHA.decode()),
    }


@pytest.fixture
async def prestadores(cliente, app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    yield {
        "a": await _prestador(cliente, f"nfse-a-{uuid.uuid4().hex[:6]}"),
        "b": await _prestador(cliente, f"nfse-b-{uuid.uuid4().hex[:6]}"),
    }
    app_teste.dependency_overrides.clear()


async def _emitir(cliente, prestador: dict, chave: str) -> dict:
    resposta = await cliente.post(
        "/v1/emissoes", json=PEDIDO, headers={**prestador["cabecalho"], "Idempotency-Key": chave}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def _t(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext("/".join(f"{NS}{parte}" for parte in caminho.split("/")))


async def test_geracao_da_dps_confere_campo_a_campo_no_xsd_e_na_assinatura(
    cliente, prestadores, dps_enviadas
) -> None:
    await _emitir(cliente, prestadores["a"], "nfse-integ-0001")
    assert len(dps_enviadas) == 1
    dps = dps_enviadas[0]
    raiz = etree.fromstring(dps)
    assert raiz.tag == f"{NS}DPS"
    inf = raiz.find(f"{NS}infDPS")
    assert inf is not None

    esperado = {
        "tpAmb": "2",
        "serie": CONFIG["serie_dps"],
        "nDPS": "1",
        "cLocEmi": CONFIG["municipio_ibge"],
        "prest/CNPJ": "11222333000181",
        "serv/locPrest/cLocPrestacao": PEDIDO["municipio_ibge"],
        "serv/cServ/cTribNac": CONFIG["codigo_tributacao_nacional"],
        "serv/cServ/xDescServ": PEDIDO["descricao"],
    }
    for caminho, valor in esperado.items():
        assert _t(inf, caminho) == valor, caminho
    assert Decimal(_t(inf, "valores/vServPrest/vServ") or "-1") == Decimal(PEDIDO["valor"])
    # A competência é a data do serviço pedida, não a da emissão.
    assert _t(inf, "dCompet") == PEDIDO["data_competencia"]
    # O Id da DPS carrega município, CNPJ, série e número (leiaute: "DPS" + 42 dígitos).
    identificador = inf.get("Id", "")
    assert re.fullmatch(r"DPS\d{42}", identificador), identificador
    assert identificador[3:10] == CONFIG["municipio_ibge"]
    assert identificador[11:25] == "11222333000181"
    assert int(identificador[25:30]) == int(CONFIG["serie_dps"])
    assert int(identificador[30:]) == 1

    assert erros_xsd(dps, "nfse-1.02/DPS_v1.02.xsd") == []

    alvo = verificar_assinatura(dps, prestadores["a"]["cert_der"])
    assert alvo.get("Id") == inf.get("Id")
    with pytest.raises(AssinaturaInvalida, match="DigestValue"):
        verificar_assinatura(adulterar_um_byte(dps, b"<xDescServ>"), prestadores["a"]["cert_der"])
    with pytest.raises(AssinaturaInvalida, match="certificado do tenant"):
        verificar_assinatura(dps, prestadores["b"]["cert_der"])


async def test_armazenamento_byte_a_byte_sobrevive_ao_reinicio_e_isola_o_tenant(
    cliente, prestadores, dps_enviadas
) -> None:
    emitida = await _emitir(cliente, prestadores["a"], "nfse-integ-0002")
    invoice_id = emitida["invoice_id"]

    await dispose_engine()
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(
            select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(invoice_id))
        )
    assert documento is not None, "documento perdido depois do reinício"
    assert str(documento.tenant_id) == prestadores["a"]["id"]
    assert documento.xml_assinado.encode("utf-8") == dps_enviadas[0]
    assert documento.xml_autorizado

    consulta = await cliente.get(
        f"/v1/emissoes/{invoice_id}", headers=prestadores["a"]["cabecalho"]
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["xml_autorizado"] == documento.xml_autorizado
    assert consulta.json()["chave"] == documento.chave

    de_b = await cliente.get(f"/v1/emissoes/{invoice_id}", headers=prestadores["b"]["cabecalho"])
    assert de_b.status_code == 404, de_b.text
    lista_b = await cliente.get("/v1/emissoes", headers=prestadores["b"]["cabecalho"])
    assert lista_b.status_code == 200 and lista_b.json() == []


async def test_danfse_da_rota_traz_os_dados_do_documento_gravado(
    cliente, prestadores, dps_enviadas
) -> None:
    emitida = await _emitir(cliente, prestadores["a"], "nfse-integ-0003")
    invoice_id = emitida["invoice_id"]

    await dispose_engine()
    resposta = await cliente.get(
        f"/v1/emissoes/{invoice_id}/danfse", headers=prestadores["a"]["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/pdf"
    texto = " ".join(pagina.extract_text() for pagina in PdfReader(BytesIO(resposta.content)).pages)
    compacto = re.sub(r"\s+", "", texto)
    chave = emitida["chave"]
    assert chave in compacto
    assert "11.222.333/0001-81" in texto
    assert PEDIDO["descricao"] in texto
    assert "1.234,56" in texto

    de_b = await cliente.get(
        f"/v1/emissoes/{invoice_id}/danfse", headers=prestadores["b"]["cabecalho"]
    )
    assert de_b.status_code == 404, de_b.text
