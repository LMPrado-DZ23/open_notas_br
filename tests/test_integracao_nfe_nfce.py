"""Prova de integração da NF-e (55) e da NFC-e (65): geração, XSD, assinatura, armazenamento e numeração.

Critério da matriz para `TESTED_INTEGRATION` (ver `scripts/gerar_matriz.py` e a célula de numeração da NFS-e):
o caminho inteiro pela **rota HTTP real**, com **PostgreSQL real**, transporte falso quando há transmissão e
**nenhuma** chamada a ambiente oficial. Aqui:

- **geração**: pedido pela API → XML conferido campo a campo contra o pedido;
- **validação XSD**: o XML que saiu da rota validado no XSD oficial versionado, carregado pelo próprio teste
  (os casos negativos — XML fora do leiaute recusado com `REGRA_LEIAUTE`, nada gravado, número intacto — estão
  em `tests/test_nfe_rotas_v1_leiaute.py`);
- **assinatura**: `DigestValue` e `SignatureValue` recalculados por `tests/verificacao_xmldsig.py` (lxml +
  cryptography, sem `signxml`) com a chave pública do certificado de TESTE gerado aqui; um byte adulterado
  invalida;
- **armazenamento**: o XML gravado relido por outra sessão depois de descartar o pool (reinício), byte a byte
  igual ao que saiu, e o tenant B não alcança o documento do tenant A pela API;
- **numeração (NFC-e)**: cinco requisições simultâneas, cada uma com app, cliente e sessão de banco próprios:
  números 1 a 5, sem repetição nem buraco.
"""

from __future__ import annotations

import asyncio
import uuid
from copy import deepcopy
from decimal import Decimal

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import dispose_engine, obter_sessionmaker
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import select

from notasbr.chave import ChaveAcesso
from tests.nfe_comum import ITEM_DECLARADO, NOTA_DECLARADA, autorizar_enviado, tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

NS = "http://www.portalfiscal.inf.br/nfe"
N = f"{{{NS}}}"
XSD_NFE = "nfe-4.00/nfe_v4.00.xsd"
XSD_ENVI = "nfe-4.00/enviNFe_v4.00.xsd"

EMITENTE = {
    "cnpj": "11222333000181",
    "nome": "Emitente Integracao",
    "ie": "1234567890",
    "crt": "3",
    "logradouro": "Rua das Notas",
    "numero": "55",
    "bairro": "Setor Fiscal",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000100",
}
DESTINATARIO = {
    "documento": "11144477735",
    "indicador_ie": "9",
    "nome": "Consumidor Integracao",
    "logradouro": "Avenida B",
    "numero": "200",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000200",
}
ITENS = [
    {
        **ITEM_DECLARADO,
        "codigo": "SKU-1",
        "descricao": "Cerveja lata",
        "ncm": "22030000",
        "cfop": "5102",
        "unidade": "UN",
        "quantidade": "2",
        "valor_unitario": "5.00",
    },
    {
        **ITEM_DECLARADO,
        "codigo": "SKU-2",
        "descricao": "Refrigerante",
        "ncm": "22021000",
        "cfop": "5102",
        "unidade": "UN",
        "quantidade": "3",
        "valor_unitario": "2.50",
        "desconto": "0.50",
    },
]
PEDIDO_NFE = {
    **NOTA_DECLARADA,
    "emitente": EMITENTE,
    "destinatario": DESTINATARIO,
    "itens": ITENS,
}
URL_QRCODE = "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe"
URL_CONSULTA = "www.sefaz.go.gov.br/nfce/consulta"
PEDIDO_NFCE = {
    **PEDIDO_NFE,
    "modelo": "65",
    "serie": 3,
    "url_qrcode": URL_QRCODE,
    "url_consulta": URL_CONSULTA,
}


async def _emissor(cliente, sessao_db) -> dict:
    """Tenant com escopo de emissão, A1 de TESTE gerado aqui e endpoints de homologação de GO."""
    dados = await tenant_com_escopo(cliente)
    pfx = gerar_pfx()
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {**dados, "cert_der": certificado_der(pfx, SENHA.decode())}


@pytest.fixture
async def emissores(cliente, sessao_db, transporte_falso):
    for modelo in ("55", "65"):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo=modelo,
                ambiente="2",
                servico=ServicoSefaz.NFE_AUTORIZACAO,
                url=f"https://homologacao.sefaz.invalida/{modelo}/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()
    return {"a": await _emissor(cliente, sessao_db), "b": await _emissor(cliente, sessao_db)}


def _canonico(elemento: etree._Element) -> bytes:
    return etree.tostring(deepcopy(elemento), method="c14n")


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext(caminho.replace("n:", N))


def _conferir_campos(nfe: etree._Element, pedido: dict, *, modelo: str, numero: int) -> str:
    """Confere o XML contra o pedido, campo a campo; devolve a chave do `Id`."""
    inf = nfe.find(f"{N}infNFe")
    assert inf is not None
    chave = inf.get("Id", "").removeprefix("NFe")
    partes = ChaveAcesso.parse(chave)
    assert (partes.modelo, partes.numero_int, partes.c_uf) == (modelo, numero, "52")
    assert partes.cnpj == pedido["emitente"]["cnpj"]

    ide = {
        "n:ide/n:cUF": "52",
        "n:ide/n:mod": modelo,
        "n:ide/n:serie": str(pedido.get("serie", 1)),
        "n:ide/n:nNF": str(numero),
        "n:ide/n:natOp": NOTA_DECLARADA["natureza_operacao"],
        "n:ide/n:tpAmb": "2",
        "n:ide/n:cMunFG": pedido["emitente"]["codigo_municipio"],
    }
    emitente = pedido["emitente"]
    campos_emitente = {
        "n:emit/n:CNPJ": emitente["cnpj"],
        "n:emit/n:xNome": emitente["nome"],
        "n:emit/n:IE": emitente["ie"],
        "n:emit/n:CRT": emitente["crt"],
        "n:emit/n:enderEmit/n:xLgr": emitente["logradouro"],
        "n:emit/n:enderEmit/n:nro": emitente["numero"],
        "n:emit/n:enderEmit/n:xBairro": emitente["bairro"],
        "n:emit/n:enderEmit/n:cMun": emitente["codigo_municipio"],
        "n:emit/n:enderEmit/n:xMun": emitente["municipio"],
        "n:emit/n:enderEmit/n:UF": emitente["uf"],
        "n:emit/n:enderEmit/n:CEP": emitente["cep"],
    }
    destinatario = pedido["destinatario"]
    campos_destinatario = {
        "n:dest/n:CPF": destinatario["documento"],
        "n:dest/n:enderDest/n:xLgr": destinatario["logradouro"],
        "n:dest/n:enderDest/n:nro": destinatario["numero"],
        "n:dest/n:enderDest/n:cMun": destinatario["codigo_municipio"],
        "n:dest/n:enderDest/n:UF": destinatario["uf"],
        "n:dest/n:enderDest/n:CEP": destinatario["cep"],
    }
    for caminho, esperado in {**ide, **campos_emitente, **campos_destinatario}.items():
        assert _texto(inf, caminho) == esperado, caminho

    detalhes = inf.findall(f"{N}det")
    assert [d.get("nItem") for d in detalhes] == [
        str(i) for i in range(1, len(pedido["itens"]) + 1)
    ]
    total_produtos = Decimal("0")
    total_desconto = Decimal("0")
    for det, item in zip(detalhes, pedido["itens"], strict=True):
        quantidade = Decimal(item["quantidade"])
        unitario = Decimal(item["valor_unitario"])
        bruto = (quantidade * unitario).quantize(Decimal("0.01"))
        desconto = Decimal(item.get("desconto", "0"))
        assert _texto(det, "n:prod/n:cProd") == item["codigo"]
        assert _texto(det, "n:prod/n:xProd") == item["descricao"]
        assert _texto(det, "n:prod/n:NCM") == item["ncm"]
        assert _texto(det, "n:prod/n:CFOP") == item["cfop"]
        assert _texto(det, "n:prod/n:uCom") == item["unidade"]
        assert Decimal(_texto(det, "n:prod/n:qCom") or "-1") == quantidade
        assert Decimal(_texto(det, "n:prod/n:vUnCom") or "-1") == unitario
        assert Decimal(_texto(det, "n:prod/n:vProd") or "-1") == bruto
        assert Decimal(_texto(det, "n:prod/n:vDesc") or "0") == desconto
        total_produtos += bruto
        total_desconto += desconto
    assert Decimal(_texto(inf, "n:total/n:ICMSTot/n:vProd") or "-1") == total_produtos
    assert Decimal(_texto(inf, "n:total/n:ICMSTot/n:vDesc") or "-1") == total_desconto
    assert (
        Decimal(_texto(inf, "n:total/n:ICMSTot/n:vNF") or "-1") == total_produtos - total_desconto
    )
    return chave


async def _documento_apos_reinicio(chave: str) -> FiscalDocument:
    """Relê o documento depois de descartar o pool: nada do processo anterior sobrevive além do banco."""
    await dispose_engine()
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None, "documento perdido depois do reinício"
    return documento


def _conferir_assinatura(xml: bytes, emissores: dict, marcador: bytes) -> None:
    alvo = verificar_assinatura(xml, emissores["a"]["cert_der"])
    assert etree.QName(alvo).localname == "infNFe"
    with pytest.raises(AssinaturaInvalida, match="DigestValue"):
        verificar_assinatura(adulterar_um_byte(xml, marcador), emissores["a"]["cert_der"])
    with pytest.raises(AssinaturaInvalida, match="SignatureValue"):
        verificar_assinatura(
            adulterar_um_byte(xml, b"<SignatureValue>"), emissores["a"]["cert_der"]
        )
    with pytest.raises(AssinaturaInvalida, match="certificado do tenant"):
        verificar_assinatura(xml, emissores["b"]["cert_der"])


class TestNFe:
    async def test_geracao_pela_rota_confere_campo_a_campo_e_passa_no_xsd(
        self, cliente, emissores
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/gerar", json=PEDIDO_NFE, headers=emissores["a"]["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["assinado"], corpo["transmitido"]) == (True, False)

        xml = corpo["xml"].encode("utf-8")
        nfe = etree.fromstring(xml)
        assert nfe.tag == f"{N}NFe"
        assert _conferir_campos(nfe, PEDIDO_NFE, modelo="55", numero=1) == corpo["chave"]
        assert erros_xsd(xml, XSD_NFE) == []

    async def test_assinatura_da_rota_confere_com_a_chave_publica_do_tenant(
        self, cliente, emissores
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/gerar", json=PEDIDO_NFE, headers=emissores["a"]["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        _conferir_assinatura(resposta.json()["xml"].encode("utf-8"), emissores, b"<xProd>")

    async def test_emissao_grava_o_xml_que_saiu_e_o_tenant_b_nao_alcanca(
        self, cliente, emissores, transporte_falso
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

        transporte_falso["impl"] = capturar
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=PEDIDO_NFE,
            headers={**emissores["a"]["cabecalho"], "Idempotency-Key": "integ-nfe-0001"},
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["autorizada"] is True
        assert len(enviados) == 1

        documento = await _documento_apos_reinicio(corpo["chave"])
        assert str(documento.tenant_id) == emissores["a"]["tenant"]["id"]
        assert (documento.numero, documento.serie, documento.protocolo) == (
            "1",
            "1",
            corpo["protocolo"],
        )
        gravado = documento.xml_assinado.encode("utf-8")
        assert gravado.startswith(b"<?xml")
        # O envelope SOAP reserializa a NF-e; a comparação justa é a forma canônica (C14N) dos dois.
        nfe_enviada = etree.fromstring(enviados[0]).find(f".//{N}NFe")
        assert nfe_enviada is not None
        assert _canonico(etree.fromstring(gravado)) == _canonico(nfe_enviada), (
            "o XML gravado não é o que saiu para o autorizador"
        )
        assert documento.xml_autorizado == corpo["xml_autorizado"]

        # O que foi gravado é o documento: confere no leiaute, no envelope e na assinatura do tenant.
        assert (
            _conferir_campos(etree.fromstring(gravado), PEDIDO_NFE, modelo="55", numero=1)
            == (corpo["chave"])
        )
        assert erros_xsd(gravado, XSD_NFE) == []
        assert erros_xsd(etree.fromstring(enviados[0]).find(f".//{N}enviNFe"), XSD_ENVI) == []
        _conferir_assinatura(gravado, emissores, b"<xNome>")

        # Outra requisição relê do banco; o tenant B não vê nem alcança o documento do A.
        lista_a = await cliente.get("/v1/nfe/documentos", headers=emissores["a"]["cabecalho"])
        assert [item["chave"] for item in lista_a.json()["itens"]] == [corpo["chave"]]
        assert lista_a.json()["itens"][0]["protocolo"] == corpo["protocolo"]
        lista_b = await cliente.get("/v1/nfe/documentos", headers=emissores["b"]["cabecalho"])
        assert lista_b.json()["itens"] == []
        danfe_b = await cliente.get(
            f"/v1/nfe/{corpo['chave']}/danfe", headers=emissores["b"]["cabecalho"]
        )
        assert danfe_b.status_code == 404, danfe_b.text
        assert danfe_b.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


class TestNFCe:
    async def test_geracao_pela_rota_confere_campo_a_campo_e_passa_no_xsd(
        self, cliente, emissores
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfce/gerar", json=PEDIDO_NFCE, headers=emissores["a"]["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["assinado"], corpo["transmitido"]) == (True, False)

        xml = corpo["xml"].encode("utf-8")
        nfe = etree.fromstring(xml)
        chave = _conferir_campos(nfe, PEDIDO_NFCE, modelo="65", numero=1)
        assert chave == corpo["chave"]
        assert _texto(nfe, "n:infNFe/n:ide/n:tpEmis") == "1"
        assert _texto(nfe, "n:infNFe/n:ide/n:tpImp") == "4"
        qrcode = _texto(nfe, "n:infNFeSupl/n:qrCode") or ""
        # QR Code v3 on-line (NT 2025.001): `?p=<chave>|3|<tpAmb>`.
        assert qrcode == f"{URL_QRCODE}?p={chave}|3|2"
        assert _texto(nfe, "n:infNFeSupl/n:urlChave") == URL_CONSULTA
        assert erros_xsd(xml, XSD_NFE) == []

    async def test_assinatura_da_rota_confere_com_a_chave_publica_do_tenant(
        self, cliente, emissores
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfce/gerar", json=PEDIDO_NFCE, headers=emissores["a"]["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        _conferir_assinatura(resposta.json()["xml"].encode("utf-8"), emissores, b"<xProd>")

    async def test_armazenamento_byte_a_byte_sobrevive_ao_reinicio_e_isola_o_tenant(
        self, cliente, emissores
    ) -> None:
        offline = {
            **PEDIDO_NFCE,
            "tipo_emissao": "9",
            "assinatura_qrcode": "YXNzaW5hdHVyYQ==",
            "contingencia": {
                "dh_cont": "2026-01-02T08:00:00-03:00",
                "justificativa": "SEFAZ sem resposta no PDV",
            },
        }
        resposta = await cliente.post(
            "/v1/nfce/gerar", json=offline, headers=emissores["a"]["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()

        documento = await _documento_apos_reinicio(corpo["chave"])
        assert str(documento.tenant_id) == emissores["a"]["tenant"]["id"]
        assert documento.xml_assinado.encode("utf-8") == corpo["xml"].encode("utf-8")
        assert (documento.numero, documento.serie, documento.protocolo) == ("1", "3", None)
        _conferir_assinatura(documento.xml_assinado.encode("utf-8"), emissores, b"<xNome>")

        # Outra requisição lê o documento gravado pela chave: o A alcança, o B recebe 404.
        de_b = await cliente.post(
            f"/v1/nfce/{corpo['chave']}/regularizacao?uf=GO",
            headers=emissores["b"]["cabecalho"],
        )
        assert de_b.status_code == 404, de_b.text
        assert de_b.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        de_a = await cliente.post(
            f"/v1/nfce/{corpo['chave']}/regularizacao?uf=GO",
            headers=emissores["a"]["cabecalho"],
        )
        assert de_a.status_code == 200, de_a.text
        assert de_a.json()["chave"] == corpo["chave"]

    async def test_numeracao_concorrente_em_contextos_independentes_sem_repetir_nem_pular(
        self, emissores, sessao_db
    ) -> None:
        from app.main import criar_app

        async def gerar() -> str:
            transporte = ASGITransport(app=criar_app())
            async with AsyncClient(transport=transporte, base_url="http://test") as http:
                resposta = await http.post(
                    "/v1/nfce/gerar", json=PEDIDO_NFCE, headers=emissores["a"]["cabecalho"]
                )
                assert resposta.status_code == 201, resposta.text
                return resposta.json()["chave"]

        chaves = await asyncio.gather(*(gerar() for _ in range(5)))
        assert sorted(ChaveAcesso.parse(c).numero_int for c in chaves) == [1, 2, 3, 4, 5]

        tenant_id = uuid.UUID(emissores["a"]["tenant"]["id"])
        sessao_db.expire_all()
        gravados = (
            await sessao_db.scalars(
                select(FiscalDocument.numero).where(FiscalDocument.tenant_id == tenant_id)
            )
        ).all()
        assert sorted(int(n) for n in gravados) == [1, 2, 3, 4, 5]
        proximo = await sessao_db.scalar(
            select(NumeracaoIdentidade.proximo_numero).where(
                NumeracaoIdentidade.tenant_id == tenant_id,
                NumeracaoIdentidade.serie == 3,
                NumeracaoIdentidade.modelo == 65,
            )
        )
        assert proximo == 6
