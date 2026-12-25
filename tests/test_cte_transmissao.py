"""`POST /v1/transportes/cte/emitir`: emissão de CT-e com protocolo gravado.

O que este arquivo garante, e por que cada item importa:

- **`cStat 100` grava `cteProc`** (CT-e assinado + `protCTe`) e marca autorizado. Autorização sem prova é o
  que a regra A5 proíbe;
- **`cStat 100` sem `protCTe` não vira autorizado** — vira erro, porque autorização sem protocolo não existe;
- **rejeição (`cStat 539`)** persiste o documento com o motivo e diz `autorizado=false`: o cliente precisa do
  motivo, não de um 500;
- **timeout grava `SEM_CONF`**, e a mensagem manda consultar a chave antes de reenviar (reenviar às cegas
  duplica documento);
- **sem certificado** é 422 com a rota que resolve; **sem endpoint** é 422 com a UF no texto;
- **isolamento**: o CT-e é gravado no tenant da API key, nunca em outro.
"""

from __future__ import annotations

import base64
import gzip
from uuid import UUID

import pytest
from lxml import etree

from tests.nfe_comum import habilitar_producao
from tests.test_transporte_schemas import cte

NS_CTE = "http://www.portalfiscal.inf.br/cte"


def ret_cte(cstat: str = "100", *, com_protocolo: bool = True, chave: str | None = None) -> bytes:
    chave = chave or cte()["chave"]
    protocolo = ""
    if com_protocolo:
        protocolo = (
            f'<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chCTe>{chave}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
            f"<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
        )
    # Envelope SOAP: o dublê devolve o que o transporte real devolveria, e o cliente do transporte
    # desenvelopa. Retornar o `retCTe` cru faz o desenvelope falhar com erro de transporte - foi o que
    # aconteceu na primeira versão deste teste, e o sintoma (504) não parecia falta de envelope.
    retorno = (
        f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo>{protocolo}</retCTe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


@pytest.fixture
async def endpoint_cte(sessao_db):
    """Semeia o endpoint oficial de CT-e de GO em homologação."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    sessao_db.add(
        WebserviceSefaz(
            modelo="57",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.CTE_RECEPCAO_SINC,
            url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()
    return {"uf": "GO"}


class TestAutorizacao:
    async def test_cstat_100_grava_proc_e_marca_autorizado(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        transporte_falso["resposta"] = ret_cte()

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True
        assert corpo["cstat"] == "100"
        assert corpo["protocolo"] == "135260000000001"

        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.chave == corpo["chave"])
            )
        ).scalar_one()
        assert documento.tipo_documento == "cte"
        assert documento.codigo_status == "100"
        assert documento.xml_autorizado is not None
        assert "<cteProc" in documento.xml_autorizado
        assert "protCTe" in documento.xml_autorizado

    async def test_cstat_100_sem_protcte_nao_marca_autorizado(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso
    ) -> None:
        """Autorização sem protocolo não é autorização: melhor erro que prova falsa."""
        transporte_falso["resposta"] = ret_cte(com_protocolo=False)

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert "sem protocolo" in resposta.json()["detail"]

    async def test_rejeicao_persiste_motivo_e_nao_autoriza(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        transporte_falso["resposta"] = ret_cte(cstat="539", com_protocolo=False)

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is False
        assert corpo["cstat"] == "539"

        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.chave == corpo["chave"])
            )
        ).scalar_one()
        assert documento.codigo_status == "539"
        assert documento.xml_autorizado is None

    async def test_timeout_grava_sem_confirmacao(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.nfe.transporte import ErroTransporte
        from sqlalchemy import select

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroTransporte("timeout")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert "consulte a chave" in resposta.json()["detail"]

        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.chave == cte()["chave"])
            )
        ).scalar_one()
        assert documento.codigo_status == "SEM_CONF"


class TestRecusas:
    async def test_sem_certificado_e_422(self, cliente, sessao_db, endpoint_cte) -> None:
        """Tenant sem A1: recusa antes de gerar, com a rota que resolve."""
        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=sem_certificado["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_sem_endpoint_e_501_com_a_uf(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "GO" in resposta.json()["detail"]

    async def test_payload_invalido_e_422(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso
    ) -> None:
        dados = cte(data_emissao="2026-11-26T12:00:00")
        dados["rntrc"] = "abc"
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir", json=dados, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_ambiente_de_producao_sem_endpoint_e_501(
        self, cliente, sessao_db, tenant_pronto, endpoint_cte, transporte_falso
    ) -> None:
        """Produção sem credenciamento tem de recusar antes de qualquer chamada externa (A6)."""
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "cte")
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json={**cte(data_emissao="2026-11-26T12:00:00"), "ambiente": "producao"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir", json=cte(data_emissao="2026-11-26T12:00:00")
        )
        assert resposta.status_code == 401


class TestFalhasDoCaminho:
    async def test_gerador_recusando_vira_422(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, monkeypatch
    ) -> None:
        """Dado que passa no Pydantic e o schema recusa é erro do cliente (`REGRA_LEIAUTE`), não 500."""
        from app.api.v1 import transportes_transmissao
        from app.cte import ErroCTe

        def explode(*_args, **_kwargs):
            raise ErroCTe("schema recusou o CT-e")

        monkeypatch.setattr(transportes_transmissao, "gerar_cte", explode)

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert resposta.json()["detalhes"][0]["regra"].startswith("XSD oficial do CT-e 4.00")

    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, monkeypatch
    ) -> None:
        """Autorizador com circuito aberto não pode parecer erro de dados."""
        from app.api.v1 import transportes_transmissao
        from app.core.circuit import CircuitoAberto

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(transportes_transmissao, "executar", abre)

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert "circuito aberto" in resposta.json()["detail"]


class TestIsolamento:
    async def test_documento_fica_no_tenant_da_chave(
        self, cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        transporte_falso["resposta"] = ret_cte()
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text

        outro = await cliente.post("/v1/tenants", json={"slug": "outro", "nome": "Outro"})
        assert outro.status_code == 201

        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.chave == cte()["chave"])
            )
        ).scalar_one()
        assert isinstance(documento.tenant_id, UUID)
        assert str(documento.tenant_id) != outro.json()["id"]


URL_CTE_HOMOLOGACAO = (
    "https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx"
)
URL_CTE_PRODUCAO = "https://cte.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx"


@pytest.fixture
async def endpoints_cte_dois_ambientes(sessao_db):
    """Os dois endpoints de GO, com URLs distintas: o teste prova qual deles recebeu o envio."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for ambiente, url in (("2", URL_CTE_HOMOLOGACAO), ("1", URL_CTE_PRODUCAO)):
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente=ambiente,
                servico=ServicoSefaz.CTE_RECEPCAO_SINC,
                url=url,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


def _capturar_envios(transporte_falso) -> list[tuple[str, bytes]]:
    """Guarda (url, CT-e descompactado do `cteDadosMsg`) de cada chamada ao autorizador."""
    enviados: list[tuple[str, bytes]] = []

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        dados = etree.fromstring(corpo).find(".//{*}cteDadosMsg")
        cte_enviado = gzip.decompress(base64.b64decode(dados.text))
        enviados.append((url, cte_enviado))
        # O protocolo responde pelo ambiente do CT-e enviado: o de outro `tpAmb` não prova nada (A5).
        tp_amb = etree.fromstring(cte_enviado).findtext(".//{*}ide/{*}tpAmb")
        return ret_cte().replace(b"<tpAmb>2</tpAmb>", f"<tpAmb>{tp_amb}</tpAmb>".encode())

    transporte_falso["impl"] = impl
    return enviados


def _tp_amb_e_qrcode(xml: bytes) -> tuple[str | None, str | None]:
    raiz = etree.fromstring(xml)
    tp_amb = raiz.findtext(f"{{{NS_CTE}}}infCte/{{{NS_CTE}}}ide/{{{NS_CTE}}}tpAmb")
    qr = raiz.findtext(f"{{{NS_CTE}}}infCTeSupl/{{{NS_CTE}}}qrCodCTe")
    return tp_amb, qr


class TestAmbienteDeEmissao:
    """`ide/tpAmb`, QR Code, endpoint e ambiente gravado saem do mesmo valor pedido."""

    @pytest.mark.parametrize(
        ("ambiente", "tp_amb", "url"),
        [("producao", "1", URL_CTE_PRODUCAO), ("homologacao", "2", URL_CTE_HOMOLOGACAO)],
    )
    async def test_ambiente_pedido_e_o_mesmo_no_xml_no_qrcode_no_endpoint_e_no_banco(
        self,
        cliente,
        tenant_pronto,
        endpoints_cte_dois_ambientes,
        transporte_falso,
        sessao_db,
        ambiente,
        tp_amb,
        url,
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "cte")
        enviados = _capturar_envios(transporte_falso)
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json={**cte(data_emissao="2026-11-26T12:00:00"), "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text

        assert len(enviados) == 1
        url_usada, xml_enviado = enviados[0]
        assert url_usada == url
        tp_amb_enviado, qr_enviado = _tp_amb_e_qrcode(xml_enviado)
        assert tp_amb_enviado == tp_amb
        assert qr_enviado is not None and qr_enviado.endswith(f"&tpAmb={tp_amb}")

        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.chave == cte()["chave"])
            )
        ).scalar_one()
        assert documento.ambiente == ambiente
        assert documento.xml_assinado == xml_enviado.decode("utf-8")
        assert _tp_amb_e_qrcode(documento.xml_assinado.encode("utf-8"))[0] == tp_amb

    async def test_sem_ambiente_no_pedido_vale_homologacao(
        self, cliente, tenant_pronto, endpoints_cte_dois_ambientes, transporte_falso
    ) -> None:
        enviados = _capturar_envios(transporte_falso)
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert [url for url, _ in enviados] == [URL_CTE_HOMOLOGACAO]
        assert _tp_amb_e_qrcode(enviados[0][1])[0] == "2"

    @pytest.mark.parametrize("ambiente", ["1", "2", "PRODUCAO", "teste", "", None])
    async def test_ambiente_invalido_e_recusado_sem_transmitir_nem_gravar(
        self,
        cliente,
        tenant_pronto,
        endpoints_cte_dois_ambientes,
        transporte_falso,
        sessao_db,
        ambiente,
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.models.numeracao import NumeracaoIdentidade
        from sqlalchemy import func, select

        enviados = _capturar_envios(transporte_falso)
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json={**cte(data_emissao="2026-11-26T12:00:00"), "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert enviados == []
        total = await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))
        assert total == 0
        # Nenhuma sequência fiscal foi tocada: o número continua livre para o próximo pedido válido.
        assert await sessao_db.scalar(select(func.count()).select_from(NumeracaoIdentidade)) == 0


class TestGeracaoLocalEmHomologacao:
    async def test_rota_de_geracao_grava_homologacao_e_tpamb_2(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        """`POST /cte` só gera localmente: o documento sai e fica em homologação, sem exceção."""
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=cte(numero=None, chave=None, data_emissao="2026-11-26T12:00:00"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        tp_amb, qr = _tp_amb_e_qrcode(resposta.content)
        assert tp_amb == "2"
        assert qr is not None and qr.endswith("&tpAmb=2")
        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.tipo_documento == "cte")
            )
        ).scalar_one()
        assert documento.ambiente == "homologacao"


class TestTpAmbExaustivo:
    @pytest.mark.parametrize(("ambiente", "esperado"), [("producao", "1"), ("homologacao", "2")])
    def test_cada_ambiente_tem_o_seu_tpamb(self, ambiente, esperado) -> None:
        from app.core.ambiente import tp_amb
        from app.db.models.enums import AmbienteFiscal

        assert tp_amb(AmbienteFiscal(ambiente)) == esperado

    @pytest.mark.parametrize("desconhecido", ["simulacao", "", None, "2", 1])
    def test_ambiente_desconhecido_e_recusado_e_nao_vira_homologacao(self, desconhecido) -> None:
        from app.core.ambiente import tp_amb

        with pytest.raises(ValueError):
            tp_amb(desconhecido)  # type: ignore[arg-type]
