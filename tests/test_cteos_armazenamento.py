"""O CT-e OS gravado, lido por chave e tenant: `GET /v1/transportes/cte-os/{chave}` e `/{chave}/xml`.

Rota HTTP real, PostgreSQL real, transporte SOAP falso. O que se prova:

- o XML devolvido é o guardado, byte a byte, relido depois de descartar o pool: o `cteOSProc` (válido no
  `procCTeOS_v4.00.xsd`) quando autorizado, o `CTeOS` assinado quando não;
- a situação acompanha o ciclo (gerado, sem confirmação, não autorizado, autorizado, cancelado) e lista os
  eventos com o desfecho de cada um;
- **isolamento**: outro tenant recebe 404, e um CT-e 57 de mesma chave não é lido como CT-e OS;
- o DACTE OS sai pela rota de representações a partir do XML que esta rota devolve (ponta a ponta, sem
  montar XML à mão).
"""

from __future__ import annotations

from uuid import UUID

import pytest
from app.core.resiliencia import registro_padrao
from app.cteos import SCHEMA_PROC, validar
from lxml import etree

from tests.cteos_comum import (
    CHAVE,
    NS,
    PROTOCOLO,
    PROTOCOLO_EVENTO,
    endpoints_cteos,
    pedido,
    ret_cteos,
    ret_evento,
)
from tests.golden_pdf import colapsar, texto_normalizado

BASE = f"/v1/transportes/cte-os/{CHAVE}"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    for linha in endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()


async def _emitir(cliente, cabecalho, transporte_falso, resposta) -> None:
    if isinstance(resposta, BaseException):

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise resposta

        transporte_falso["impl"] = cai
    else:
        transporte_falso["resposta"] = resposta
    emitido = await cliente.post("/v1/transportes/cte-os/emitir", json=pedido(), headers=cabecalho)
    assert emitido.status_code in (200, 504), emitido.text
    transporte_falso["impl"] = None


async def _relido(campo: str) -> str:
    """Valor gravado, lido numa conexão nova depois de descartar o pool (nada vem de cache)."""
    from app.db.models.invoice import FiscalDocument
    from app.db.session import obter_engine, obter_sessionmaker
    from sqlalchemy import select

    await obter_engine().dispose()
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(
            select(FiscalDocument).where(
                FiscalDocument.chave == CHAVE, FiscalDocument.tipo_documento == "cteos"
            )
        )
        return getattr(documento, campo)


class TestXml:
    async def test_autorizado_devolve_o_proc_guardado_byte_a_byte(
        self, cliente, tenant_pronto, transporte_falso, endpoints
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, ret_cteos())

        resposta = await cliente.get(f"{BASE}/xml", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        assert resposta.content == (await _relido("xml_autorizado")).encode("utf-8")
        proc = etree.fromstring(resposta.content)
        assert etree.XMLSchema(etree.parse(str(SCHEMA_PROC))).validate(proc)
        assert proc.findtext(f"{{{NS}}}protCTe/{{{NS}}}infProt/{{{NS}}}nProt") == PROTOCOLO

    async def test_gerado_devolve_o_assinado_da_geracao(
        self, cliente, tenant_pronto, endpoints
    ) -> None:
        gerado = await cliente.post(
            "/v1/transportes/cte-os", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert gerado.status_code == 200, gerado.text

        resposta = await cliente.get(f"{BASE}/xml", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.content == gerado.content
        assert resposta.content == (await _relido("xml_assinado")).encode("utf-8")
        validar(resposta.content)

    async def test_outro_tenant_e_404(
        self, cliente, tenant_pronto, transporte_falso, endpoints
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, ret_cteos())
        outro = await tenant_com_escopo(cliente)

        for rota in (BASE, f"{BASE}/xml"):
            resposta = await cliente.get(rota, headers=outro["cabecalho"])
            assert resposta.status_code == 404, resposta.text
            assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_cte_57_de_mesma_chave_nao_e_lido_como_cte_os(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument

        sessao_db.add(
            FiscalDocument(
                tenant_id=UUID(tenant_pronto["tenant"]["id"]),
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                xml_assinado=f'<CTe xmlns="{NS}"/>',
            )
        )
        await sessao_db.commit()

        for rota in (BASE, f"{BASE}/xml"):
            assert (await cliente.get(rota, headers=tenant_pronto["cabecalho"])).status_code == 404

    async def test_gravado_sem_xml_nenhum_e_409_e_nunca_200_vazio(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        """`xml_assinado` aceita nulo no modelo: a rota não depende do invariante das rotas que gravam."""
        from app.db.models.invoice import FiscalDocument

        sessao_db.add(
            FiscalDocument(
                tenant_id=UUID(tenant_pronto["tenant"]["id"]),
                tipo_documento="cteos",
                ambiente="homologacao",
                chave=CHAVE,
                codigo_status="SEM_CONF",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.get(f"{BASE}/xml", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        assert "sem XML" in resposta.json()["detail"]

    async def test_chave_torta_e_422_e_sem_credencial_e_401(self, cliente, tenant_pronto) -> None:
        torta = await cliente.get(
            "/v1/transportes/cte-os/123/xml", headers=tenant_pronto["cabecalho"]
        )
        assert torta.status_code == 422
        assert (await cliente.get(f"{BASE}/xml")).status_code == 401


class TestSituacao:
    async def test_acompanha_emissao_e_cancelamento(
        self, cliente, tenant_pronto, transporte_falso, endpoints
    ) -> None:
        cabecalho = tenant_pronto["cabecalho"]
        await _emitir(cliente, cabecalho, transporte_falso, ret_cteos())

        autorizado = await cliente.get(BASE, headers=cabecalho)
        assert autorizado.status_code == 200, autorizado.text
        assert autorizado.json() == {
            "chave": CHAVE,
            "numero": "1",
            "serie": "1",
            "ambiente": "homologacao",
            "situacao": "autorizado",
            "cstat": "100",
            "motivo": "Autorizado o uso do CT-e",
            "protocolo": PROTOCOLO,
            "autorizado": True,
            "cancelado_em": None,
            "eventos": [],
            "avisos": [],
        }

        transporte_falso["resposta"] = ret_evento(
            "220", motivo="Rejeicao: CT-e autorizado ha mais de 7 dias", protocolo=None
        )
        justificativa = {"justificativa": "servico de fretamento nao realizado"}
        await cliente.post(f"{BASE}/cancelar", json=justificativa, headers=cabecalho)
        transporte_falso["resposta"] = ret_evento()
        await cliente.post(f"{BASE}/cancelar", json=justificativa, headers=cabecalho)

        cancelado = (await cliente.get(BASE, headers=cabecalho)).json()
        assert cancelado["situacao"] == "cancelado"
        assert cancelado["cancelado_em"] is not None
        assert cancelado["motivo"] == "documento cancelado"
        assert cancelado["eventos"] == [
            {
                "tipo_evento": "110111",
                "sequencia": 1,
                "situacao": "registrado",
                "cstat": "135",
                "motivo": "Evento registrado e vinculado ao CT-e",
                "protocolo": PROTOCOLO_EVENTO,
                "comprovado": True,
            }
        ]

    @pytest.mark.parametrize(
        ("resposta", "situacao", "cstat"),
        [
            (TimeoutError("queda"), "sem_confirmacao", None),
            (
                ret_cteos("539", com_protocolo=False, motivo="Rejeicao: Duplicidade"),
                "nao_autorizado",
                "539",
            ),
        ],
        ids=["queda", "rejeicao"],
    )
    async def test_desfechos_sem_autorizacao(
        self, cliente, tenant_pronto, transporte_falso, endpoints, resposta, situacao, cstat
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, resposta)

        corpo = (await cliente.get(BASE, headers=tenant_pronto["cabecalho"])).json()

        assert (corpo["situacao"], corpo["cstat"], corpo["autorizado"]) == (situacao, cstat, False)
        xml = await cliente.get(f"{BASE}/xml", headers=tenant_pronto["cabecalho"])
        assert etree.QName(etree.fromstring(xml.content)).localname == "CTeOS"

    async def test_gerado_e_eventos_pendente_duplicado_e_recusado(
        self, cliente, tenant_pronto, transporte_falso, endpoints, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument, NfeEvento
        from sqlalchemy import select

        gerado = await cliente.post(
            "/v1/transportes/cte-os", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert gerado.status_code == 200, gerado.text
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == CHAVE)
        )
        for sequencia, cstat in ((1, None), (2, "631"), (3, "681")):
            sessao_db.add(
                NfeEvento(
                    tenant_id=documento.tenant_id,
                    fiscal_document_id=documento.id,
                    tipo_evento="110110",
                    sequencia=sequencia,
                    cstat=cstat,
                    xml_evento="<eventoCTe/>",
                )
            )
        await sessao_db.commit()

        corpo = (await cliente.get(BASE, headers=tenant_pronto["cabecalho"])).json()

        assert corpo["situacao"] == "gerado"
        assert corpo["cstat"] is None and corpo["autorizado"] is False
        assert [(e["sequencia"], e["situacao"]) for e in corpo["eventos"]] == [
            (1, "pendente"),
            (2, "duplicado"),
            (3, "recusado"),
        ]


class TestRepresentacao:
    async def test_dacte_os_pela_rota_a_partir_do_xml_guardado(
        self, cliente, tenant_pronto, transporte_falso, endpoints
    ) -> None:
        """Ponta a ponta: emite, lê o `cteOSProc` guardado e gera o DACTE OS pela rota existente."""
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, ret_cteos())
        xml = (await cliente.get(f"{BASE}/xml", headers=tenant_pronto["cabecalho"])).content

        pdf = await cliente.post(
            "/v1/representacoes?formato=dacte_os",
            files={"arquivo": ("cteos.xml", xml, "application/xml")},
            headers=tenant_pronto["cabecalho"],
        )

        assert pdf.status_code == 200, pdf.text
        assert pdf.headers["content-type"] == "application/pdf"
        corpo = colapsar(texto_normalizado(pdf.content))
        chave_em_blocos = " ".join(CHAVE[i : i + 4] for i in range(0, 44, 4))
        assert chave_em_blocos in corpo
        assert f"Protocolo de Autorização de Uso {PROTOCOLO} 26/11/2026 12:00:05" in corpo
        assert "MODELO 67 SÉRIE 1 NÚMERO 1" in corpo
        assert "TIPO DO SERVIÇO 6-Transporte de Pessoas" in corpo
        # Emitido em homologação: o impresso leva a marca do Anexo II, item 2.20.
        assert f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {chr(0x2013)} SEM VALOR FISCAL" in corpo

    async def test_formato_listado_no_catalogo(self, cliente) -> None:
        resposta = await cliente.get("/v1/representacoes")
        assert {"documento": "cteos", "formato": "dacte_os"} in resposta.json()

    async def test_xml_que_nao_e_cte_os_e_422(self, cliente, tenant_pronto) -> None:
        from tests.golden_documentos import cte_dacte

        resposta = await cliente.post(
            "/v1/representacoes?formato=dacte_os",
            files={"arquivo": ("cte.xml", cte_dacte(), "application/xml")},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "não é de CT-e OS" in resposta.json()["detail"]
