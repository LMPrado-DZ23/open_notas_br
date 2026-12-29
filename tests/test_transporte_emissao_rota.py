"""`POST /v1/transportes/cte` e `/mdfe`: o caminho feliz que faltava (§25, §42).

Até aqui as rotas de emissão só tinham teste de auth e de OpenAPI. A lacuna estava declarada
em `tests/test_transporte_rotas.py` ("não é fingido aqui") — e declarar não é testar: foi
exatamente essa lacuna que escondeu o 500 da rota de status (§41).

O que este arquivo prova: tenant da API key → A1 do cofre → XML gerado, assinado e validado
contra o XSD oficial, devolvido como `application/xml`. **Nada é transmitido** ao autorizador.
"""

from __future__ import annotations

import base64
from uuid import UUID

import pytest
from lxml import etree

from notasbr.chave import ChaveAcesso, calcular_dv
from tests.ordem_das_travas_comum import gravador
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import TestMDFeIn, cte

__all__ = ["gravador"]

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture
async def ambiente_emissao(cliente, sessao_db):
    """Tenant com A1 ativo no cofre, e o PEM do mesmo A1 para conferência."""
    from app.certificates import service as certificados
    from app.certificates.cofre import CertificadoA1

    criado = await cliente.post("/v1/tenants", json={"slug": "emissao-a", "nome": "Emissao A"})
    assert criado.status_code == 201, criado.text
    corpo = criado.json()

    pfx = gerar_pfx()
    await certificados.registrar(
        sessao_db, UUID(corpo["id"]), apelido="a1", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()

    esperado = CertificadoA1.de_pfx(pfx, SENHA.decode())
    _, cadeia_pem = esperado.material_para_assinatura()
    certificado_der = base64.b64decode(
        "".join(cadeia_pem[0].splitlines()[1:-1])  # tira BEGIN/END do PEM
    )

    return {
        "cabecalho": {"X-API-Key": corpo["api_key"]},
        "cert_der": certificado_der,
    }


def _x509_do_xml(xml: bytes) -> bytes:
    """DER do `X509Certificate` embutido na assinatura."""
    raiz = etree.fromstring(xml)
    no = raiz.find(f".//{{{NS_DSIG}}}X509Certificate")
    assert no is not None and no.text, "assinatura sem X509Certificate"
    return base64.b64decode("".join(no.text.split()))


class TestCTe:
    async def test_numero_omitido_e_extraido_da_chave_compatibilidade(
        self, cliente, ambiente_emissao
    ) -> None:
        payload = cte(data_emissao="2026-11-26T12:00:00")
        payload.pop("numero")
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=payload,
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text

    async def test_numero_fora_da_sequencia_recusa_sem_consumir(
        self, cliente, ambiente_emissao
    ) -> None:
        payload = cte(data_emissao="2026-11-26T12:00:00")
        payload["numero"] = 2
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=payload,
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 409, resposta.text

    async def test_reserva_numero_e_compoe_chave_quando_identidade_omitida(
        self, cliente, ambiente_emissao
    ) -> None:
        payload = cte(data_emissao="2026-11-26T12:00:00")
        payload.pop("numero")
        payload.pop("chave")
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=payload,
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        identificador = etree.fromstring(resposta.content).find("{*}infCte").get("Id")
        assert identificador is not None
        chave = ChaveAcesso.parse(identificador.removeprefix("CTe"))
        assert chave.modelo == "57"
        assert chave.numero_int == 1
        assert chave.c_uf == "52"

    async def test_devolve_xml_assinado(self, cliente, ambiente_emissao) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")

        corpo = resposta.content
        assert b"Signature" in corpo, "sem assinatura o CT-e e invalido pelo schema"

        raiz = etree.fromstring(corpo)
        assert etree.QName(raiz).namespace == NS_CTE
        assert etree.QName(raiz).localname == "CTe"
        inf = raiz.find(f"{{{NS_CTE}}}infCte")
        assert inf is not None and inf.get("Id", "").startswith("CTe")

        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker
        from sqlalchemy import select

        async with obter_sessionmaker()() as sessao:
            documento = await sessao.scalar(
                select(FiscalDocument).where(FiscalDocument.chave == cte()["chave"])
            )
        assert documento is not None
        assert documento.tipo_documento.value == "cte"
        assert documento.xml_assinado == resposta.content.decode("utf-8")
        assert documento.emitido_em is not None
        assert documento.protocolo is None

    async def test_assinatura_usa_o_certificado_do_tenant(self, cliente, ambiente_emissao) -> None:
        """O `X509Certificate` embutido é o DER do A1 do tenant — não um literal."""
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=ambiente_emissao["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert _x509_do_xml(resposta.content) == ambiente_emissao["cert_der"]

    async def test_sem_certificado_vira_422(self, cliente) -> None:
        criado = await cliente.post(
            "/v1/tenants", json={"slug": "emissao-sem-cert", "nome": "Sem Certificado"}
        )
        assert criado.status_code == 201, criado.text

        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers={"X-API-Key": criado.json()["api_key"]},
        )
        assert resposta.status_code == 422, resposta.text
        assert "certificado A1 ativo" in resposta.json()["detail"]


class TestMDFe:
    async def test_reserva_numero_e_compoe_chave_quando_identidade_omitida(
        self, cliente, ambiente_emissao
    ) -> None:
        payload = TestMDFeIn().base()
        payload.pop("numero")
        payload.pop("chave")
        resposta = await cliente.post(
            "/v1/transportes/mdfe",
            json=payload,
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        raiz = etree.fromstring(resposta.content)
        identificador = raiz.find("{*}infMDFe").get("Id")
        assert identificador is not None
        chave = ChaveAcesso.parse(identificador.removeprefix("MDFe"))
        assert chave.modelo == "58"
        assert chave.numero_int == 1
        assert chave.c_uf == "52"

    async def test_devolve_xml_assinado(self, cliente, ambiente_emissao) -> None:
        resposta = await cliente.post(
            "/v1/transportes/mdfe",
            json=TestMDFeIn().base(),
            headers=ambiente_emissao["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        assert b"Signature" in resposta.content

        raiz = etree.fromstring(resposta.content)
        assert etree.QName(raiz).namespace == NS_MDFE
        assert etree.QName(raiz).localname == "MDFe"

        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker
        from sqlalchemy import select

        async with obter_sessionmaker()() as sessao:
            documento = await sessao.scalar(
                select(FiscalDocument).where(FiscalDocument.chave == TestMDFeIn().base()["chave"])
            )
        assert documento is not None
        assert documento.tipo_documento.value == "mdfe"
        assert documento.xml_assinado == resposta.content.decode("utf-8")
        assert documento.emitido_em is not None
        assert documento.protocolo is None

    async def test_chave_de_contingencia_recusada_pelo_qrcode(
        self, cliente, ambiente_emissao
    ) -> None:
        """Chave com tpEmis 2 sem a forma de emissão de contingência (que exige `sign`, MOC MDF-e 3.00b §9.2.2,
        F117) é recusada com 422 antes de assinar."""
        chave = TestMDFeIn().base()["chave"]
        contingencia = chave[:34] + "2" + chave[35:43]
        contingencia += calcular_dv(contingencia)
        resposta = await cliente.post(
            "/v1/transportes/mdfe",
            json=TestMDFeIn().base(chave=contingencia),
            headers=ambiente_emissao["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "tpEmis da chave" in resposta.json()["detail"]

    async def test_assinatura_usa_o_certificado_do_tenant(self, cliente, ambiente_emissao) -> None:
        resposta = await cliente.post(
            "/v1/transportes/mdfe",
            json=TestMDFeIn().base(),
            headers=ambiente_emissao["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert _x509_do_xml(resposta.content) == ambiente_emissao["cert_der"]


class TestEmitenteDiferenteDoCertificado:
    """O A1 do tenant não assina CT-e/MDF-e de outro CNPJ: recusa antes de reservar número e de gravar."""

    OUTRO_CNPJ = "11444777000161"

    async def _sem_documentos(self) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker
        from sqlalchemy import select

        async with obter_sessionmaker()() as sessao:
            assert await sessao.scalar(select(FiscalDocument.id)) is None

    async def test_cte_recusa_sem_consumir_numero(self, cliente, ambiente_emissao) -> None:
        payload = cte(data_emissao="2026-11-26T12:00:00")
        payload.pop("numero")
        payload.pop("chave")
        divergente = {**payload, "emitente": {**payload["emitente"], "cnpj": self.OUTRO_CNPJ}}

        recusada = await cliente.post(
            "/v1/transportes/cte", json=divergente, headers=ambiente_emissao["cabecalho"]
        )
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "não pertence ao CNPJ do emitente" in recusada.json()["detail"]
        await self._sem_documentos()

        correta = await cliente.post(
            "/v1/transportes/cte", json=payload, headers=ambiente_emissao["cabecalho"]
        )
        assert correta.status_code == 200, correta.text
        identificador = etree.fromstring(correta.content).find("{*}infCte").get("Id")
        assert ChaveAcesso.parse(identificador.removeprefix("CTe")).numero_int == 1

    async def test_mdfe_recusa_sem_consumir_numero(self, cliente, ambiente_emissao) -> None:
        payload = TestMDFeIn().base()
        payload.pop("numero")
        payload.pop("chave")
        divergente = {**payload, "emitente": {**payload["emitente"], "cnpj": self.OUTRO_CNPJ}}

        recusada = await cliente.post(
            "/v1/transportes/mdfe", json=divergente, headers=ambiente_emissao["cabecalho"]
        )
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "não pertence ao CNPJ do emitente" in recusada.json()["detail"]
        await self._sem_documentos()

        correta = await cliente.post(
            "/v1/transportes/mdfe", json=payload, headers=ambiente_emissao["cabecalho"]
        )
        assert correta.status_code == 200, correta.text
        identificador = etree.fromstring(correta.content).find("{*}infMDFe").get("Id")
        assert ChaveAcesso.parse(identificador.removeprefix("MDFe")).numero_int == 1


async def test_a_emissao_trava_o_contador_na_ordem(cliente, ambiente_emissao, gravador) -> None:
    dados = cte(data_emissao="2026-11-26T12:00:00")
    del dados["numero"], dados["chave"]
    resposta = await cliente.post(
        "/v1/transportes/cte", json=dados, headers=ambiente_emissao["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    gravador.conferir_o_contador()
