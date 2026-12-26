"""Prova de integração do CT-e (57), do CT-e OS (67) e do MDF-e (58) pelas rotas de geração.

Mesmo critério de `tests/test_integracao_nfe_nfce.py`: rota HTTP real, PostgreSQL real, nada transmitido. Por
documento, prova-se:

- **geração**: pedido pela API → XML conferido campo a campo contra o pedido;
- **validação XSD**: o XML que saiu validado no XSD oficial versionado (documento e modal rodoviário, que o
  leiaute valida à parte), carregado pelo próprio teste; um pedido que gera XML fora do leiaute é recusado
  com 422 `REGRA_LEIAUTE` antes de gravar e sem consumir número;
- **assinatura**: verificação independente (`tests/verificacao_xmldsig.py`) com a chave pública do A1 de TESTE
  gerado aqui; um byte adulterado invalida;
- **armazenamento** (CT-e e MDF-e): XML relido depois de descartar o pool, byte a byte igual à resposta, e o
  tenant B recebe 404 onde o tenant A alcança o documento gravado;
- **numeração** (CT-e e MDF-e): cinco requisições simultâneas, cada uma com app, cliente e sessão próprios,
  recebem 1 a 5 sem repetir nem pular.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.session import dispose_engine, obter_sessionmaker
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import func, select

from notasbr.chave import ChaveAcesso
from tests.cteos_comum import CHAVE_BPE, gtves
from tests.cteos_comum import pedido as pedido_cteos
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import TestMDFeIn, cte
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

NS_CTE = "{http://www.portalfiscal.inf.br/cte}"
NS_MDFE = "{http://www.portalfiscal.inf.br/mdfe}"


def _sem_identidade(payload: dict[str, Any]) -> dict[str, Any]:
    """O motor reserva o número e compõe a chave: é o caminho que a numeração precisa provar."""
    return {k: v for k, v in payload.items() if k not in ("numero", "chave")}


PERFIS: dict[str, dict[str, Any]] = {
    "cte": {
        "rota": "/v1/transportes/cte",
        "pedido": lambda: _sem_identidade(cte(data_emissao="2026-11-26T12:00:00")),
        "ns": NS_CTE,
        "inf": "infCte",
        "prefixo": "CTe",
        "modelo": "57",
        "xsd": "cte-4.00/cte_v4.00.xsd",
        "modal": ("rodo", "cte-4.00/cteModalRodoviario_v4.00.xsd"),
    },
    "cteos": {
        "rota": "/v1/transportes/cte-os",
        "pedido": lambda: _sem_identidade(pedido_cteos()),
        "ns": NS_CTE,
        "inf": "infCte",
        "prefixo": "CTe",
        "modelo": "67",
        "xsd": "cte-4.00/cteOS_v4.00.xsd",
        "modal": ("rodoOS", "cte-4.00/cteModalRodoviarioOS_v4.00.xsd"),
    },
    "mdfe": {
        "rota": "/v1/transportes/mdfe",
        "pedido": lambda: _sem_identidade(TestMDFeIn().base()),
        "ns": NS_MDFE,
        "inf": "infMDFe",
        "prefixo": "MDFe",
        "modelo": "58",
        "xsd": "mdfe-3.00/mdfe_v3.00.xsd",
        # O pedido-base leva o modal mínimo do XSD (veículo de tração com um condutor); o pedido com todos os
        # grupos do modal é provado em tests/test_mdfe_modal_rodoviario.py.
        "modal": ("rodo", "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd"),
    },
}


async def _tenant_com_a1(cliente, sessao_db, slug: str) -> dict[str, Any]:
    from app.certificates import service as certificados

    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": slug.upper()})
    assert criado.status_code == 201, criado.text
    # Chave com escopo explícito: as rotas de evento (usadas para provar o isolamento) recusam chave legada.
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": ["leitura", "emissao"]},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    pfx = gerar_pfx()
    await certificados.registrar(
        sessao_db, uuid.UUID(criado.json()["id"]), apelido="a1", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {
        "id": criado.json()["id"],
        "cabecalho": {"X-API-Key": rotacao.json()["api_key"]},
        "cert_der": certificado_der(pfx, SENHA.decode()),
    }


@pytest.fixture
async def tenants(cliente, sessao_db) -> dict[str, dict[str, Any]]:
    return {
        "a": await _tenant_com_a1(cliente, sessao_db, f"transp-a-{uuid.uuid4().hex[:6]}"),
        "b": await _tenant_com_a1(cliente, sessao_db, f"transp-b-{uuid.uuid4().hex[:6]}"),
    }


async def _gerar(cliente, tenant, perfil: str, payload: dict | None = None):
    corpo = PERFIS[perfil]["pedido"]() if payload is None else payload
    resposta = await cliente.post(PERFIS[perfil]["rota"], json=corpo, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"].startswith("application/xml")
    return resposta.content


def _inf(xml: bytes, perfil: str) -> etree._Element:
    raiz = etree.fromstring(xml)
    inf = raiz.find(f"{PERFIS[perfil]['ns']}{PERFIS[perfil]['inf']}")
    assert inf is not None
    return inf


def _t(elemento: etree._Element, caminho: str, ns: str) -> str | None:
    return elemento.findtext("/".join(f"{ns}{parte}" for parte in caminho.split("/")))


def _chave(xml: bytes, perfil: str) -> ChaveAcesso:
    return ChaveAcesso.parse(
        _inf(xml, perfil).get("Id", "").removeprefix(PERFIS[perfil]["prefixo"])
    )


def _conferir_identificacao(xml: bytes, perfil: str, *, numero: int) -> etree._Element:
    inf = _inf(xml, perfil)
    chave = _chave(xml, perfil)
    assert (chave.modelo, chave.numero_int, chave.c_uf) == (PERFIS[perfil]["modelo"], numero, "52")
    assert chave.cnpj == "11222333000181"
    return inf


class TestGeracaoCampoACampo:
    async def test_cte(self, cliente, tenants) -> None:
        pedido = PERFIS["cte"]["pedido"]()
        xml = await _gerar(cliente, tenants["a"], "cte", pedido)
        inf = _conferir_identificacao(xml, "cte", numero=1)
        ns = NS_CTE
        esperado = {
            "ide/cUF": "52",
            "ide/mod": "57",
            "ide/serie": str(pedido["serie"]),
            "ide/nCT": "1",
            "ide/tpAmb": "2",
            "ide/CFOP": pedido["cfop"],
            "ide/natOp": pedido["natureza_operacao"],
            "ide/tpCTe": pedido["tipo_cte"],
            "ide/tpServ": pedido["tipo_servico"],
            "ide/modal": pedido["modal"],
            "ide/retira": pedido["retira"],
            "ide/indIEToma": pedido["ind_ie_tomador"],
            "ide/cMunIni": pedido["inicio"]["municipio_ibge"],
            "ide/UFIni": pedido["inicio"]["uf"],
            "ide/cMunFim": pedido["fim"]["municipio_ibge"],
            "ide/UFFim": pedido["fim"]["uf"],
            "emit/CNPJ": pedido["emitente"]["cnpj"],
            "emit/IE": pedido["emitente"]["ie"],
            "emit/xNome": pedido["emitente"]["nome"],
            "emit/enderEmit/cMun": pedido["emitente"]["endereco"]["municipio_ibge"],
            "emit/enderEmit/xMun": pedido["emitente"]["endereco"]["municipio"],
            "emit/CRT": pedido["emitente"]["crt"],
            "rem/CNPJ": pedido["remetente"]["cnpj"],
            "dest/CNPJ": pedido["destinatario"]["cnpj"],
            "dest/xNome": pedido["destinatario"]["nome"],
            "imp/ICMS/ICMS00/pICMS": pedido["icms"]["aliquota"],
            "imp/ICMS/ICMS00/vICMS": pedido["icms"]["valor"],
            "infCTeNorm/infCarga/proPred": pedido["carga"]["produto_predominante"],
            "infCTeNorm/infCarga/infQ/tpMed": pedido["carga"]["quantidades"][0]["tipo_medida"],
            "infCTeNorm/infDoc/infNFe/chave": pedido["chaves_documentos"][0],
            "infCTeNorm/infModal/rodo/RNTRC": pedido["rntrc"],
        }
        for caminho, valor in esperado.items():
            assert _t(inf, caminho, ns) == valor, caminho
        assert _t(inf, "ide/toma3/toma", ns) == pedido["papel_tomador"]
        assert Decimal(_t(inf, "vPrest/vTPrest", ns) or "-1") == Decimal(pedido["valor_total"])
        assert Decimal(_t(inf, "vPrest/vRec", ns) or "-1") == Decimal(pedido["valor_receber"])
        # A carga tem valor próprio: nada de repetir o valor do frete.
        assert Decimal(_t(inf, "infCTeNorm/infCarga/vCarga", ns) or "-1") == Decimal(
            pedido["carga"]["valor"]
        )
        assert pedido["carga"]["valor"] != pedido["valor_total"]
        assert Decimal(_t(inf, "infCTeNorm/infCarga/infQ/qCarga", ns) or "-1") == Decimal(
            pedido["carga"]["quantidades"][0]["quantidade"]
        )
        assert (_t(inf, "ide/dhEmi", ns) or "").startswith("2026-11-26T12:00:00")

    async def test_cteos(self, cliente, tenants) -> None:
        pedido = PERFIS["cteos"]["pedido"]()
        xml = await _gerar(cliente, tenants["a"], "cteos", pedido)
        inf = _conferir_identificacao(xml, "cteos", numero=1)
        ns = NS_CTE
        esperado = {
            "ide/mod": "67",
            "ide/nCT": "1",
            "ide/tpAmb": "2",
            "ide/CFOP": pedido["cfop"],
            "ide/natOp": pedido["natureza_operacao"],
            "ide/tpServ": pedido["tipo_servico"],
            "ide/cMunIni": pedido["inicio"]["municipio_ibge"],
            "ide/UFIni": pedido["inicio"]["uf"],
            "ide/cMunFim": pedido["fim"]["municipio_ibge"],
            "ide/UFFim": pedido["fim"]["uf"],
            "emit/CNPJ": pedido["emitente"]["cnpj"],
            "emit/IE": pedido["emitente"]["ie"],
            "emit/xNome": pedido["emitente"]["nome"],
            "emit/enderEmit/xLgr": pedido["emitente"]["endereco"]["logradouro"],
            "emit/enderEmit/CEP": pedido["emitente"]["endereco"]["cep"],
            "toma/CNPJ": pedido["tomador"]["cnpj"],
            "toma/xNome": pedido["tomador"]["nome"],
            "vPrest/Comp/xNome": pedido["componentes"][0]["nome"],
            "imp/ICMS/ICMS00/CST": "00",
            "infCTeNorm/infServico/xDescServ": pedido["descricao_servico"],
            "infCTeNorm/infModal/rodoOS/TAF": pedido["modal"]["taf"],
        }
        for caminho, valor in esperado.items():
            assert _t(inf, caminho, ns) == valor, caminho
        decimais = {
            "vPrest/vTPrest": pedido["valor_total"],
            "vPrest/vRec": pedido["valor_receber"],
            "vPrest/Comp/vComp": pedido["componentes"][0]["valor"],
            "imp/ICMS/ICMS00/vBC": pedido["icms"]["base"],
            "imp/ICMS/ICMS00/pICMS": pedido["icms"]["aliquota"],
            "imp/ICMS/ICMS00/vICMS": pedido["icms"]["valor"],
            "imp/infTribFed/vINSS": pedido["tributos_federais"]["inss"],
            "infCTeNorm/infServico/infQ/qCarga": pedido["quantidade"],
        }
        for caminho, valor in decimais.items():
            assert Decimal(_t(inf, caminho, ns) or "-1") == Decimal(valor), caminho

    async def test_mdfe(self, cliente, tenants) -> None:
        pedido = PERFIS["mdfe"]["pedido"]()
        xml = await _gerar(cliente, tenants["a"], "mdfe", pedido)
        inf = _conferir_identificacao(xml, "mdfe", numero=1)
        ns = NS_MDFE
        carga = pedido["municipios_carregamento"][0]
        descarga = pedido["descargas"][0]
        esperado = {
            "ide/cUF": "52",
            "ide/tpAmb": "2",
            "ide/mod": "58",
            "ide/serie": str(pedido["serie"]),
            "ide/nMDF": "1",
            "ide/UFIni": pedido["uf_inicio"],
            "ide/UFFim": pedido["uf_fim"],
            "ide/infMunCarrega/cMunCarrega": carga["codigo_ibge"],
            "ide/infMunCarrega/xMunCarrega": carga["nome"],
            "emit/CNPJ": pedido["emitente"]["cnpj"],
            "emit/IE": pedido["emitente"]["ie"],
            "emit/xNome": pedido["emitente"]["nome"],
            "infDoc/infMunDescarga/cMunDescarga": descarga["codigo_ibge"],
            "infDoc/infMunDescarga/xMunDescarga": descarga["nome"],
            "infDoc/infMunDescarga/infNFe/chNFe": descarga["chaves_nfe"][0],
            "tot/cUnid": "01",
        }
        for caminho, valor in esperado.items():
            assert _t(inf, caminho, ns) == valor, caminho
        assert Decimal(_t(inf, "tot/vCarga", ns) or "-1") == Decimal(pedido["valor_carga"])
        assert Decimal(_t(inf, "tot/qCarga", ns) or "-1") == Decimal(pedido["peso"])
        assert (_t(inf, "ide/dhEmi", ns) or "").startswith("2026-11-26T12:00:00")


_TIPOS_SERVICO_OS: dict[str, dict[str, Any]] = {
    # Transporte de pessoas: o pedido-base de tests/cteos_comum.py (modal rodoOS com TAF e fretamento).
    "6": {},
    # Transporte de valores: sem modal (829), sem percurso, com tomador (757) e com o fim da prestação (380).
    "7": {
        "tipo_servico": "7",
        "modal": None,
        "inicio": None,
        "fim": {"municipio_ibge": "5208707", "municipio": "GOIANIA", "uf": "GO"},
        "tributos_federais": None,
        "cfop": "5357",
        "natureza_operacao": "TRANSPORTE DE VALORES",
        "gtves": gtves(),
    },
    # Excesso de bagagem: modal obrigatório (798), BP-e referenciado obrigatório, tomador opcional.
    "8": {
        "tipo_servico": "8",
        "tomador": None,
        "inicio": None,
        "fim": None,
        "tributos_federais": None,
        "modal": {"nro_reg_estadual": "1" * 25},
        "documentos_referenciados": [{"chave_bpe": CHAVE_BPE}],
    },
}


@pytest.mark.parametrize("tp_serv", sorted(_TIPOS_SERVICO_OS))
async def test_cteos_por_tipo_de_servico_sai_da_rota_no_leiaute_com_qrcode(
    cliente, tenants, tp_serv: str
) -> None:
    """tpServ 6, 7 e 8 pela rota: campos próprios de cada tipo, XSD do documento e do modal, QR Code e assinatura."""
    from app.cte.qrcode import url_consulta

    pedido = {**PERFIS["cteos"]["pedido"](), **_TIPOS_SERVICO_OS[tp_serv]}
    xml = await _gerar(cliente, tenants["a"], "cteos", pedido)
    inf = _conferir_identificacao(xml, "cteos", numero=1)
    ns = NS_CTE
    chave = inf.get("Id", "").removeprefix("CTe")
    raiz = etree.fromstring(xml)

    assert _t(inf, "ide/tpServ", ns) == tp_serv
    assert _t(inf, "ide/CFOP", ns) == pedido["cfop"]
    assert _t(inf, "ide/natOp", ns) == pedido["natureza_operacao"]
    modal = raiz.find(f".//{ns}infModal/{ns}rodoOS")
    if tp_serv == "6":
        assert modal is not None and _t(modal, "TAF", ns) == pedido["modal"]["taf"]
        assert _t(inf, "toma/CNPJ", ns) == pedido["tomador"]["cnpj"]
    elif tp_serv == "7":
        assert raiz.find(f".//{ns}infModal") is None
        assert inf.find(f"{ns}ide/{ns}cMunIni") is None
        assert _t(inf, "toma/CNPJ", ns) == pedido["tomador"]["cnpj"]
    else:
        assert modal is not None and _t(modal, "NroRegEstadual", ns) == "1" * 25
        assert inf.find(f"{ns}toma") is None
        assert _t(inf, "infCTeNorm/infDocRef/chBPe", ns) == CHAVE_BPE

    # QR Code (H128): fora de `infCte`, `<url oficial da UF>?chCTe=<chave>&tpAmb=<tpAmb>` (MOC 4.00 §9.2.1).
    qrcode = raiz.findtext(f"{ns}infCTeSupl/{ns}qrCodCTe") or ""
    assert qrcode.startswith("https://")
    assert qrcode == f"{url_consulta(uf='GO', ambiente='2')}?chCTe={chave}&tpAmb=2"

    assert erros_xsd(xml, PERFIS["cteos"]["xsd"]) == []
    if modal is not None:
        assert erros_xsd(modal, "cte-4.00/cteModalRodoviarioOS_v4.00.xsd") == []
    verificar_assinatura(xml, tenants["a"]["cert_der"])


@pytest.mark.parametrize("perfil", ["cte", "cteos", "mdfe"])
class TestXsdEAssinatura:
    async def test_xml_da_rota_passa_no_xsd_oficial_e_no_modal(
        self, cliente, tenants, perfil: str
    ) -> None:
        xml = await _gerar(cliente, tenants["a"], perfil)
        assert erros_xsd(xml, PERFIS[perfil]["xsd"]) == []
        if PERFIS[perfil]["modal"] is not None:
            tag_modal, xsd_modal = PERFIS[perfil]["modal"]
            modal = etree.fromstring(xml).find(f".//{PERFIS[perfil]['ns']}{tag_modal}")
            assert modal is not None, f"sem grupo do modal {tag_modal}"
            assert erros_xsd(modal, xsd_modal) == []

    async def test_xml_fora_do_leiaute_recusa_sem_gravar_nem_consumir_numero(
        self, cliente, tenants, perfil: str, sessao_db
    ) -> None:
        # Passa na borda HTTP (Pydantic), mas o XSD recusa: `xNome` não pode começar nem terminar com espaço.
        pedido = PERFIS[perfil]["pedido"]()
        invalido = {**pedido, "emitente": {**pedido["emitente"], "nome": " EMITENTE COM ESPACO "}}
        resposta = await cliente.post(
            PERFIS[perfil]["rota"], json=invalido, headers=tenants["a"]["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.headers["content-type"].startswith("application/problem+json")
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert resposta.json()["detalhes"][0]["regra"].startswith("XSD oficial")
        assert "xNome" in resposta.json()["detail"]
        sessao_db.expire_all()
        assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0

        xml = await _gerar(cliente, tenants["a"], perfil, pedido)
        assert _chave(xml, perfil).numero_int == 1

    async def test_assinatura_confere_com_a_chave_publica_do_tenant(
        self, cliente, tenants, perfil: str
    ) -> None:
        xml = await _gerar(cliente, tenants["a"], perfil)
        alvo = verificar_assinatura(xml, tenants["a"]["cert_der"])
        assert etree.QName(alvo).localname == PERFIS[perfil]["inf"]
        with pytest.raises(AssinaturaInvalida, match="DigestValue"):
            verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), tenants["a"]["cert_der"])
        with pytest.raises(AssinaturaInvalida, match="SignatureValue"):
            verificar_assinatura(
                adulterar_um_byte(xml, b"<SignatureValue>"), tenants["a"]["cert_der"]
            )
        with pytest.raises(AssinaturaInvalida, match="certificado do tenant"):
            verificar_assinatura(xml, tenants["b"]["cert_der"])


async def _documento_apos_reinicio(chave: str) -> FiscalDocument:
    await dispose_engine()
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None, "documento perdido depois do reinício"
    return documento


@pytest.mark.parametrize(
    ("perfil", "evento", "corpo", "status_sem_protocolo"),
    [
        # CT-e: o registro de evento é o do CT-e OS, e documento sem autorização é 409
        # `EVENTO_NAO_PERMITIDO_NO_ESTADO` (antes, 422 `PEDIDO_INVALIDO`).
        ("cte", "cancelar", {"justificativa": "cancelamento de teste de isolamento"}, 409),
        ("mdfe", "cancelar", {"justificativa": "cancelamento de teste de isolamento"}, 422),
    ],
)
async def test_armazenamento_byte_a_byte_sobrevive_ao_reinicio_e_isola_o_tenant(
    cliente, tenants, perfil: str, evento: str, corpo: dict, status_sem_protocolo: int
) -> None:
    xml = await _gerar(cliente, tenants["a"], perfil)
    chave = _inf(xml, perfil).get("Id", "").removeprefix(PERFIS[perfil]["prefixo"])

    documento = await _documento_apos_reinicio(chave)
    assert str(documento.tenant_id) == tenants["a"]["id"]
    assert documento.xml_assinado.encode("utf-8") == xml
    assert (documento.numero, documento.serie, documento.protocolo) == ("1", "1", None)
    verificar_assinatura(documento.xml_assinado.encode("utf-8"), tenants["a"]["cert_der"])

    # Outra requisição procura o documento gravado pela chave, antes de qualquer envio: o B não o encontra;
    # o A encontra e recebe a recusa de quem não tem protocolo (nada é transmitido em nenhum dos dois).
    rota = f"/v1/transportes/{perfil}/{chave}/{evento}"
    de_b = await cliente.post(rota, json=corpo, headers=tenants["b"]["cabecalho"])
    assert de_b.status_code == 404, de_b.text
    assert de_b.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
    de_a = await cliente.post(rota, json=corpo, headers=tenants["a"]["cabecalho"])
    assert de_a.status_code == status_sem_protocolo, de_a.text
    assert "protocolo" in de_a.json()["detail"]


@pytest.mark.parametrize("perfil", ["cte", "mdfe"])
async def test_numeracao_concorrente_em_contextos_independentes_sem_repetir_nem_pular(
    tenants, sessao_db, perfil: str
) -> None:
    from app.main import criar_app

    async def gerar() -> int:
        transporte = ASGITransport(app=criar_app())
        async with AsyncClient(transport=transporte, base_url="http://test") as http:
            xml = await _gerar(http, tenants["a"], perfil)
            return _chave(xml, perfil).numero_int

    numeros = await asyncio.gather(*(gerar() for _ in range(5)))
    assert sorted(numeros) == [1, 2, 3, 4, 5]

    sessao_db.expire_all()
    gravados = (
        await sessao_db.scalars(
            select(FiscalDocument.numero).where(
                FiscalDocument.tenant_id == uuid.UUID(tenants["a"]["id"])
            )
        )
    ).all()
    assert sorted(int(n) for n in gravados) == [1, 2, 3, 4, 5]
