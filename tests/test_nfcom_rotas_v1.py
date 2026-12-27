"""NFCom (modelo 62) pela rota real `/v1/nfcom`, PostgreSQL real e transporte falso (nada sai da máquina).

Prova, por célula da matriz da NFCom:

- **geração**: XML conferido campo a campo contra o pedido, chave do MOC §2.1.3 (cNF de 7, site 0), `xMun` da tabela
  do IBGE quando o pedido não o traz (ONB-T24) e QR Code da página oficial (§9.2.1);
- **validação XSD**: o XML da rota passa no `nfcom_v1.00.xsd` carregado pelo teste (`tests.verificacao_xmldsig`);
  fora do leiaute é `422 REGRA_LEIAUTE` sem gravar e sem consumir número;
- **assinatura**: DigestValue e SignatureValue recalculados sem `signxml` com a chave do A1 de teste;
- **transmissão e autorização**: envelope SOAP 1.2 com a NFCom em GZip + Base64 (§3.4.1) para a URL do catálogo;
  só `100`/`150` com `nProt` de 16 dígitos autoriza e grava o `nfcomProc` válido no XSD; rejeição, sem protocolo,
  timeout (sem confirmação: `cstat` nulo e `sem_confirmacao`), SOAP Fault e circuito aberto;
- **consulta**: completa a prova de NFCom sem confirmação; o 101 sem o evento do cancelamento deixa a situação incerta;
- **cancelamento**: 135 com `procEventoNFCom`, 631, rejeição, retorno de outro evento, timeout e repetição;
- **numeração**: cinco requisições simultâneas, cada uma com app e sessão próprios, recebem 1 a 5;
- **armazenamento**: XML relido depois de descartar o pool, igual byte a byte à resposta, e isolado por tenant;
- **produção desligada por padrão**: sem o modelo habilitado e sem o escopo `producao`, recusa antes de numerar.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import uuid

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import dispose_engine
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import select

from tests import nfcom_comum as c
from tests.idempotencia_comum import com_chave
from tests.verificacao_xmldsig import adulterar_um_byte, erros_xsd, verificar_assinatura

NS = f"{{{c.NS}}}"


def _pedido(**extra) -> dict:
    return {"serie": 1, "emitente": c.emitente(), "documento": c.documento(), **extra}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    """O registro de circuitos é global: falhas de um teste não podem abrir o circuito do seguinte."""
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _autorizador(estado, *, recepcao=None, consulta=None, evento=None, enviados=None):
    """Transporte falso que responde por tipo de pedido, com a chave que saiu no envelope."""

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append({"url": url, "corpo": corpo})
        if b"eventoNFCom" in corpo:
            return evento(corpo)
        if b"consSitNFCom" in corpo:
            return consulta(corpo)
        return recepcao(corpo)

    estado["impl"] = responder


async def _emitir(cliente, tenant, **extra):
    return await cliente.post(
        "/v1/nfcom/emitir", json=_pedido(**extra), headers=com_chave(tenant["cabecalho"])
    )


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


class TestGeracao:
    async def test_xml_da_rota_confere_com_o_pedido_e_passa_no_xsd_oficial(
        self, cliente, tenant
    ) -> None:
        resposta = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        xml = resposta.content
        assert erros_xsd(xml, "nfcom-1.00/nfcom_v1.00.xsd") == []
        raiz = etree.fromstring(xml)
        inf = raiz.find(f"{NS}infNFCom")
        chave = inf.attrib["Id"][5:]
        # MOC §2.1.3: cUF, AAMM, CNPJ, 62, série, número, tpEmis 1, site 0, cNF de 7, DV.
        assert chave[:2] == "43" and chave[6:20] == c.emitente()["CNPJ"] and chave[20:22] == "62"
        assert chave[22:25] == "001" and chave[25:34] == "000000001" and chave[34:36] == "10"
        assert inf.findtext(f"{NS}ide/{NS}cNF") == chave[36:43]
        assert inf.findtext(f"{NS}ide/{NS}cDV") == chave[43]
        assert inf.findtext(f"{NS}ide/{NS}tpAmb") == "2"
        assert inf.findtext(f"{NS}emit/{NS}enderEmit/{NS}xMun") == "Porto Alegre"
        assert inf.findtext(f"{NS}det/{NS}prod/{NS}vProd") == "100.00"
        assert inf.findtext(f"{NS}det/{NS}imposto/{NS}ICMS00/{NS}pICMS") == "18.00"
        assert inf.findtext(f"{NS}det/{NS}imposto/{NS}PIS/{NS}pPIS") == "0.65"
        assert inf.findtext(f"{NS}total/{NS}vNF") == "100.00"
        assert inf.findtext(f"{NS}total/{NS}vTotDFe") == "100.00"
        assert inf.findtext(f"{NS}gFat/{NS}CompetFat") == "202612"
        assert raiz.findtext(f"{NS}infNFComSupl/{NS}qrCodNFCom") == (
            f"https://dfe-portal.svrs.rs.gov.br/nfcom/qrCode?chNFCom={chave}&tpAmb=2"
        )

    async def test_assinatura_recalculada_sem_signxml_e_byte_adulterado_invalida(
        self, cliente, tenant
    ) -> None:
        from tests.verificacao_xmldsig import AssinaturaInvalida

        xml = (await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])).content

        alvo = verificar_assinatura(xml, tenant["cert_der"])
        assert alvo.tag == f"{NS}infNFCom"
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), tenant["cert_der"])

    async def test_fora_do_xsd_recusa_sem_consumir_numero(self, cliente, tenant) -> None:
        documento = c.documento()
        # pICMS é TDec_0302 (duas casas): 18,005 % não cabe no leiaute.
        imposto = documento["det"][0]["imposto"]["ICMS00"]
        # 100,00 x 18,005 % = 18,005 -> 18,00 (NBR 5891, empate para o par): a conta confere, o leiaute não.
        imposto["pICMS_ppm"] = 180050

        recusado = await cliente.post(
            "/v1/nfcom", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
        assert "nfcom_v1.00.xsd" in recusado.json()["detalhes"][0]["regra"]

        aceito = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        assert etree.fromstring(aceito.content).find(f"{NS}infNFCom/{NS}ide/{NS}nNF").text == "1"

    async def test_data_que_nao_existe_e_recusada_na_entrada_sem_consumir_numero(
        self, cliente, tenant
    ) -> None:
        # TData do XSD (tiposGeralNFCom_v1.00.xsd): só dias do calendário; 30/02 casa com AAAA-MM-DD.
        documento = c.documento()
        documento["gFat"]["dVencFat"] = "2026-02-30"

        recusado = await cliente.post(
            "/v1/nfcom", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["detail"][0]["loc"] == ["body", "documento", "gFat", "dVencFat"]

        aceito = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        assert etree.fromstring(aceito.content).find(f"{NS}infNFCom/{NS}ide/{NS}nNF").text == "1"

    async def test_serie_esgotada_recusa_sem_gravar(self, cliente, tenant, sessao_db) -> None:
        from app.db.models import NumeracaoIdentidade

        assert (
            await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        ).status_code == 200
        contador = (await sessao_db.scalars(select(NumeracaoIdentidade))).one()
        contador.proximo_numero = 1_000_000_000
        await sessao_db.commit()

        recusado = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])

        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "use outra série" in recusado.json()["detail"]
        assert len((await sessao_db.scalars(select(FiscalDocument))).all()) == 1

    async def test_dhemi_em_utc_na_virada_do_ano_usa_a_data_de_brasilia(
        self, cliente, tenant
    ) -> None:
        # 01/01/2027 01:30 UTC = 31/12/2026 22:30 em Brasília: a chave (AAMM) e o dhEmi são de dezembro de 2026.
        resposta = await cliente.post(
            "/v1/nfcom",
            json=_pedido(dhEmi="2027-01-01T01:30:00+00:00"),
            headers=tenant["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        inf = etree.fromstring(resposta.content).find(f"{NS}infNFCom")
        assert inf.attrib["Id"][7:11] == "2612"
        assert inf.findtext(f"{NS}ide/{NS}dhEmi") == "2026-12-31T22:30:00-03:00"

    async def test_uf_sem_autorizador_publicado_e_recusada(self, cliente, tenant) -> None:
        emitente = c.emitente()
        emitente["enderEmit"].update({"cMun": "3550308", "UF": "SP", "CEP": "01001000"})

        resposta = await cliente.post(
            "/v1/nfcom", json=_pedido(emitente=emitente), headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
        assert "não diz qual autorizador atende SP" in resposta.json()["detail"]

    async def test_mg_em_homologacao_sem_url_de_qrcode_e_recusada(self, cliente, tenant) -> None:
        emitente = c.emitente()
        emitente["enderEmit"].update({"cMun": "3106200", "UF": "MG", "CEP": "30110000"})

        resposta = await cliente.post(
            "/v1/nfcom", json=_pedido(emitente=emitente), headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 409, resposta.text
        assert "não publica a URL de QR Code" in resposta.json()["detail"]

    async def test_sem_certificado_e_certificado_de_outro_cnpj(
        self, cliente, sessao_db, tenant
    ) -> None:
        from app.db.models.tenant import TenantCertificate

        emitente = c.emitente(CNPJ="99888777000190")
        outro = await cliente.post(
            "/v1/nfcom", json=_pedido(emitente=emitente), headers=tenant["cabecalho"]
        )
        assert outro.status_code == 422, outro.text
        assert outro.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"

        for certificado in (await sessao_db.scalars(select(TenantCertificate))).all():
            await sessao_db.delete(certificado)
        await sessao_db.commit()
        sem = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        assert sem.json()["codigo"] == "CERTIFICADO_AUSENTE"


class TestEmissao:
    async def test_100_grava_nfcomproc_valido_e_envelope_compactado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)),
            enviados=enviados,
        )

        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["protocolo"] == c.PROTOCOLO
        assert corpo["cstat"] == "100" and corpo["numero"] == 1
        (enviado,) = enviados
        assert enviado["url"] == c.URL_RECEPCAO
        dados = etree.fromstring(enviado["corpo"]).find(".//{*}NFComDadosMsg")
        assert dados.tag == "{http://www.portalfiscal.inf.br/NFCom/wsdl/NFComRecepcao}NFComDadosMsg"
        nfcom = etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))
        assert nfcom.findtext(f".//{NS}ide/{NS}tpAmb") == "2"
        documento = await _documento(sessao_db, corpo["chave"])
        assert documento.tipo_documento == "nfcom"
        assert erros_xsd(documento.xml_autorizado.encode(), "nfcom-1.00/procNFCom_v1.00.xsd") == []

    @pytest.mark.parametrize(
        ("resposta", "cstat"),
        [
            (lambda chave: c.ret_nfcom(chave, cstat="280", com_protocolo=False), "280"),
            (lambda chave: c.ret_nfcom(chave, com_protocolo=False), None),
            (lambda chave: c.ret_nfcom(chave, protocolo=None), None),
            (lambda chave: c.ret_nfcom(chave, protocolo="343260000000012"), None),
            (
                lambda chave: c.ret_nfcom(chave).replace(
                    b"SVRS</verAplic><chNFCom>", b"</verAplic><chNFCom>"
                ),
                None,
            ),
            (lambda chave: c.ret_nfcom(chave[:25] + "000000099" + chave[34:]), None),
            (lambda chave: c.ret_nfcom(chave, tp_amb="1"), None),
        ],
        ids=[
            "rejeicao",
            "100-sem-protNFCom",
            "100-sem-nProt",
            "nProt-15-digitos",
            "protNFCom-fora-do-xsd",
            "protocolo-de-outra-chave",
            "protocolo-de-producao-para-homologacao",
        ],
    )
    async def test_sem_prova_nao_autoriza(
        self, cliente, tenant, transporte_falso, sessao_db, resposta, cstat
    ) -> None:
        _autorizador(transporte_falso, recepcao=lambda corpo: resposta(c.chave_do_envio(corpo)))

        emitida = await _emitir(cliente, tenant)

        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["autorizado"] is False and emitida.json()["cstat"] == cstat
        # Sem prova, o cStat de autorização recebido não volta como cStat: o rótulo interno também não.
        assert emitida.json()["sem_confirmacao"] is (cstat is None)
        documento = await _documento(sessao_db, emitida.json()["chave"])
        assert documento.xml_autorizado is None and documento.protocolo is None

    async def test_timeout_grava_sem_confirmacao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        assert documento.codigo_status == "SEM_CONF" and documento.xml_assinado
        assert resposta.json()["chave"] == documento.chave

    async def test_soap_fault_e_504_como_a_queda(self, cliente, tenant, transporte_falso) -> None:
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code><soap:Reason><soap:Text>"
            b"falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
        )

        resposta = await _emitir(cliente, tenant)

        # O Fault não prova que a NFCom não foi recebida: como a queda, consultável pela chave.
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        gravada = await cliente.get(
            f"/v1/nfcom/{resposta.json()['chave']}", headers=tenant["cabecalho"]
        )
        assert gravada.json()["motivo"].startswith("SOAP Fault")
        assert gravada.json()["autorizado"] is False

    async def test_circuito_aberto_nao_envia(self, cliente, tenant, monkeypatch) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dfe_servicos import servico

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]
        chave = resposta.json()["chave"]
        assert (
            await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
        ).status_code == 200

    async def test_sem_endpoint_recusa_antes_de_numerar(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        tenant = await c.tenant_nfcom(cliente, sessao_db)

        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []


class TestProducaoDesligadaPorPadrao:
    async def test_sem_habilitacao_e_sem_escopo_recusa_e_com_os_dois_transmite_em_producao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        nao_habilitada = await _emitir(cliente, tenant, ambiente="producao")
        assert nao_habilitada.status_code == 403, nao_habilitada.text
        assert nao_habilitada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

        registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
        registro.producao_modelos = ["nfcom"]
        await sessao_db.commit()
        sem_escopo = await _emitir(cliente, tenant, ambiente="producao")
        assert sem_escopo.json()["codigo"] == "ESCOPO_INSUFICIENTE"

        registro.api_key_escopos = ["leitura", "emissao", "producao"]
        await sessao_db.commit()
        await c.cadastrar_endpoints(sessao_db, ambiente="1")
        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo), tp_amb="1"),
            enviados=enviados,
        )
        producao = await _emitir(cliente, tenant, ambiente="producao")

        assert producao.status_code == 200, producao.text
        assert producao.json()["ambiente"] == "producao" and producao.json()["numero"] == 1
        nfcom = etree.fromstring(
            gzip.decompress(
                base64.b64decode(
                    etree.fromstring(enviados[0]["corpo"]).find(".//{*}NFComDadosMsg").text
                )
            )
        )
        assert nfcom.findtext(f".//{NS}ide/{NS}tpAmb") == "1"
        assert nfcom.findtext(f".//{NS}qrCodNFCom").endswith("&tpAmb=1")


class TestConsulta:
    async def test_consulta_completa_a_prova_e_o_101_sem_o_evento_deixa_incerta(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        await _emitir(cliente, tenant)
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        chave = documento.chave

        sem_resposta = await cliente.post(
            f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"]
        )
        assert sem_resposta.status_code == 504, sem_resposta.text

        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave))
        consultada = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])
        assert consultada.status_code == 200, consultada.text
        assert consultada.json()["autorizado"] is True
        assert consultada.json()["protocolo"] == c.PROTOCOLO

        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101"))
        cancelada = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])
        # 101 sozinho não prova o cancelamento (tests/test_nfcom_cancelamento_prova.py): fica incerta.
        assert cancelada.json()["cancelado"] is False
        assert cancelada.json()["situacao_incerta"] is True

        situacao = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
        assert situacao.json()["cancelado"] is False and situacao.json()["situacao_incerta"] is True

    async def test_consulta_de_outra_chave_nao_troca_a_prova(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_nfcom("1" * 44, cstat="280", com_protocolo=False),
        )
        emitida = await _emitir(cliente, tenant)
        chave = emitida.json()["chave"]
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit("4" * 44))

        consultada = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultada.json()["autorizado"] is False

        # Protocolo desta chave, mas de produção: a NFCom é de homologação.
        _autorizador(
            transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, tp_amb_protocolo="1")
        )
        de_producao = await cliente.post(
            f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"]
        )

        assert de_producao.json()["autorizado"] is False
        assert (await _documento(sessao_db, chave)).xml_autorizado is None


class TestXmlDanfeEArmazenamento:
    async def test_xml_relido_depois_do_pool_e_isolado_por_tenant(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        sem_prova = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        chave_local = etree.fromstring(sem_prova.content).find(f"{NS}infNFCom").attrib["Id"][5:]
        recusado = await cliente.get(f"/v1/nfcom/{chave_local}/xml", headers=tenant["cabecalho"])
        assert recusado.status_code == 409
        assert recusado.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"

        _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
        chave = (await _emitir(cliente, tenant)).json()["chave"]
        await dispose_engine()
        xml = await cliente.get(f"/v1/nfcom/{chave}/xml", headers=tenant["cabecalho"])
        assert xml.status_code == 200
        documento = await _documento(sessao_db, chave)
        assert xml.content == documento.xml_autorizado.encode()
        assert xml.headers["x-sha256"] in xml.headers["etag"]

        outro = await c.tenant_nfcom(cliente, sessao_db)
        alheio = await cliente.get(f"/v1/nfcom/{chave}/xml", headers=outro["cabecalho"])
        assert alheio.status_code == 404

    async def test_danfecom_em_pdf(self, cliente, tenant, transporte_falso) -> None:
        _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
        chave = (await _emitir(cliente, tenant)).json()["chave"]

        pdf = await cliente.get(f"/v1/nfcom/{chave}/danfecom", headers=tenant["cabecalho"])

        assert pdf.status_code == 200
        assert pdf.content.startswith(b"%PDF")


class TestCancelamento:
    async def _autorizada(self, cliente, tenant, transporte_falso) -> str:
        _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
        return (await _emitir(cliente, tenant)).json()["chave"]

    async def _cancelar(self, cliente, tenant, chave: str):
        return await cliente.post(
            f"/v1/nfcom/{chave}/cancelar",
            json={"justificativa": "erro de faturamento do periodo"},
            headers=tenant["cabecalho"],
        )

    async def test_135_grava_proc_e_repeticao_nao_reenvia(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)

        resposta = await self._cancelar(cliente, tenant, chave)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["aceito"] is True and corpo["comprovado"] is True
        assert corpo["protocolo"] == c.PROTOCOLO_EVENTO and corpo["sequencia"] == 1
        evento_enviado = etree.fromstring(enviados[0]["corpo"]).find(f".//{NS}eventoNFCom")
        assert evento_enviado.find(f"{NS}infEvento").attrib["Id"] == f"ID110111{chave}001"
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (
            erros_xsd(registro.proc_evento.encode(), "nfcom-1.00/procEventoNFCom_v1.00.xsd") == []
        )
        assert (await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ]

        repetido = await self._cancelar(cliente, tenant, chave)
        assert repetido.json()["duplicado"] is True and len(enviados) == 1

    async def test_631_sem_prova_nao_e_aceite(self, cliente, tenant, transporte_falso) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(chave, cstat="631", protocolo=None),
            consulta=lambda corpo: c.ret_cons_sit(chave),
        )

        resposta = await self._cancelar(cliente, tenant, chave)

        assert resposta.json()["aceito"] is False and resposta.json()["comprovado"] is False

    async def test_rejeicao_nao_cancela_e_permite_nova_tentativa(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso, evento=lambda corpo: c.ret_evento(chave, cstat="220", protocolo=None)
        )
        rejeitado = await self._cancelar(cliente, tenant, chave)
        assert rejeitado.json()["aceito"] is False and rejeitado.json()["cstat"] == "220"

        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave))
        aceito = await self._cancelar(cliente, tenant, chave)
        assert aceito.json()["aceito"] is True

    @pytest.mark.parametrize(
        "campos",
        [{"chNFCom": "4" * 44}, {"tpEvento": "240140"}, {"nSeqEvento": "2"}, {"tp_amb": "1"}],
        ids=["outra-chave", "outro-tipo", "outra-sequencia", "outro-ambiente"],
    )
    async def test_retorno_de_outro_evento_nao_e_gravado(
        self, cliente, tenant, transporte_falso, sessao_db, campos
    ) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, **campos))

        resposta = await self._cancelar(cliente, tenant, chave)

        assert resposta.status_code == 504, resposta.text
        assert "não corresponde" in resposta.json()["detail"]
        assert (await sessao_db.scalars(select(NfeEvento))).one().cstat is None

    async def test_135_com_retorno_fora_do_leiaute_fica_pendente(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)
        invalido = c.ret_evento(chave).replace(
            b"<xEvento>Cancelamento</xEvento>", b"<xEvento>X</xEvento>"
        )
        _autorizador(transporte_falso, evento=lambda corpo: invalido)

        resposta = await self._cancelar(cliente, tenant, chave)

        assert resposta.status_code == 504, resposta.text
        assert (await sessao_db.scalars(select(NfeEvento))).one().cstat is None

    async def test_timeout_fault_circuito_e_estado(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dfe_servicos import servico

        local = await cliente.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
        chave_local = etree.fromstring(local.content).find(f"{NS}infNFCom").attrib["Id"][5:]
        sem_protocolo = await self._cancelar(cliente, tenant, chave_local)
        assert sem_protocolo.status_code == 409
        assert sem_protocolo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"

        chave = await self._autorizada(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (await self._cancelar(cliente, tenant, chave)).status_code == 504
        transporte_falso["impl"] = None
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )
        assert (
            await self._cancelar(cliente, tenant, chave)
        ).status_code == 504  # o Fault no evento é como a queda

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(10)

        monkeypatch.setattr(servico, "executar", aberto)
        assert (await self._cancelar(cliente, tenant, chave)).status_code == 504

    async def test_justificativa_fora_do_xsd_do_evento_e_regra_de_leiaute(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await self._autorizada(cliente, tenant, transporte_falso)

        resposta = await cliente.post(
            f"/v1/nfcom/{chave}/cancelar",
            json={"justificativa": "erro de faturamento do periodo "},
            headers=tenant["cabecalho"],
        )

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []

    async def test_justificativa_curta_e_documento_inexistente(self, cliente, tenant) -> None:
        curta = await cliente.post(
            f"/v1/nfcom/{'4' * 44}/cancelar",
            json={"justificativa": "curta"},
            headers=tenant["cabecalho"],
        )
        assert curta.status_code == 422
        inexistente = await self._cancelar(cliente, tenant, "4" * 44)
        assert inexistente.status_code == 404


async def test_numeracao_concorrente_em_contextos_independentes_sem_repetir_nem_pular(
    tenant, sessao_db
) -> None:
    from app.main import criar_app

    async def gerar() -> int:
        async with AsyncClient(
            transport=ASGITransport(app=criar_app()), base_url="http://test"
        ) as http:
            resposta = await http.post("/v1/nfcom", json=_pedido(), headers=tenant["cabecalho"])
            assert resposta.status_code == 200, resposta.text
            return int(etree.fromstring(resposta.content).findtext(f"{NS}infNFCom/{NS}ide/{NS}nNF"))

    numeros = await asyncio.gather(*(gerar() for _ in range(5)))

    assert sorted(numeros) == [1, 2, 3, 4, 5]
    sessao_db.expire_all()
    gravados = (await sessao_db.scalars(select(FiscalDocument.numero))).all()
    assert sorted(int(n) for n in gravados) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("cstat", ["134", "136"])
async def test_evento_registrado_sem_vinculo_nao_cancela_a_nfcom(
    cliente, tenant, transporte_falso, sessao_db, cstat
) -> None:
    """MOC NFCom 1.00a §5.1.7: só o 135 vincula o cancelamento à NFCom autorizada; 134 e 136 registram o evento."""
    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    chave = (await _emitir(cliente, tenant)).json()["chave"]
    _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, cstat=cstat))

    resposta = await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": "erro de faturamento do periodo"},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["aceito"] is True and resposta.json()["cstat"] == cstat
    consulta = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
    assert consulta.json()["cancelado"] is False
    assert (await _documento(sessao_db, chave)).cancelado_em is None


async def test_consulta_recusada_por_soap_fault_e_502_e_nao_grava(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_nfcom(
            c.chave_do_envio(corpo), cstat="280", com_protocolo=False
        ),
    )
    chave = (await _emitir(cliente, tenant)).json()["chave"]
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = (
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
        b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
        b"</soap:Envelope>"
    )

    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 502, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"
    assert (await _documento(sessao_db, chave)).codigo_status == "280"


async def test_consulta_completa_a_prova_do_cancelamento_aceito_por_631(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """MOC NFCom 1.00a §4.3.2: a consulta lista os `procEventoNFCom`; só o do cancelamento vinculado (135) desta
    chave e deste ambiente, válido no XSD, vira a prova do cancelamento que o 631 deixou sem prova."""
    from app.core import servicos_soap
    from app.nfcom import evento
    from app.nfe.soap import desenvelopar

    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    chave = (await _emitir(cliente, tenant)).json()["chave"]
    _autorizador(
        transporte_falso,
        evento=lambda corpo: c.ret_evento(chave, cstat="631", protocolo=None),
        consulta=lambda corpo: c.ret_cons_sit(chave),
    )
    await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": "erro de faturamento do periodo"},
        headers=tenant["cabecalho"],
    )
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.cstat == "631" and registro.proc_evento is None
    assinado, id_registro = registro.xml_evento.encode(), registro.id

    def proc(**campos) -> str:
        retorno = desenvelopar(c.ret_evento(chave, **campos), servicos_soap.NFCOM_RECEPCAO_EVENTO)
        xml = evento.montar_proc(assinado, retorno)
        return xml.decode().split("?>", 1)[1]

    async def consultar(eventos: str) -> None:
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101", eventos=eventos),
        )
        resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        sessao_db.expire_all()

    # Evento do fisco, cancelamento fora do XSD, 136 (não vinculado) e de produção: nenhum é a prova.
    fisco = '<procEventoNFCom versao="1.00"><eventoNFCom versao="1.00"><infEvento Id="x">'
    fisco += "<tpEvento>240140</tpEvento></infEvento></eventoNFCom></procEventoNFCom>"
    fora_do_xsd = fisco.replace("240140", "110111")
    await consultar(fisco + fora_do_xsd + proc(cstat="136") + proc(tp_amb="1"))
    assert (await sessao_db.get(NfeEvento, id_registro)).proc_evento is None

    await consultar(proc())
    gravado = await sessao_db.get(NfeEvento, id_registro)
    assert gravado.cstat == "135" and gravado.protocolo_evento == c.PROTOCOLO_EVENTO
    assert erros_xsd(gravado.proc_evento.encode(), "nfcom-1.00/procEventoNFCom_v1.00.xsd") == []

    # Já com prova, outra consulta não troca nada.
    await consultar(proc(protocolo="3432600000009999"))
    assert (await sessao_db.get(NfeEvento, id_registro)).protocolo_evento == c.PROTOCOLO_EVENTO


async def test_cancelamento_concorrente_nao_apaga_a_prova_gravada_pelo_outro_pedido(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """A trava do cancelamento cai no commit da intenção. Se outro pedido grava o `procEventoNFCom` enquanto este
    espera a resposta (que então é 631), este não troca a prova por um aceite sem prova."""
    from app.core import servicos_soap
    from app.nfcom import evento
    from app.nfe.soap import desenvelopar
    from sqlalchemy import update

    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    chave = (await _emitir(cliente, tenant)).json()["chave"]

    async def outro_pedido_ganha(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        assinado = (await sessao_db.scalars(select(NfeEvento.xml_evento))).one().encode()
        retorno = desenvelopar(c.ret_evento(chave), servicos_soap.NFCOM_RECEPCAO_EVENTO)
        await sessao_db.execute(
            update(NfeEvento).values(
                cstat="135",
                protocolo_evento=c.PROTOCOLO_EVENTO,
                proc_evento=evento.montar_proc(assinado, retorno).decode(),
            )
        )
        await sessao_db.commit()
        return c.ret_evento(chave, cstat="631", protocolo=None)

    transporte_falso["impl"] = outro_pedido_ganha
    resposta = await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": "erro de faturamento do periodo"},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["duplicado"] is True
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.cstat == "135" and registro.protocolo_evento == c.PROTOCOLO_EVENTO
    assert registro.proc_evento is not None


def _com_aliquotas_de_2027() -> dict:
    """IBS 0,05 % + 0,05 % (alíquotas de 2027) num documento de 2026."""
    documento = c.documento()
    documento["det"][0]["imposto"]["IBSCBS"] = {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": 10000,
            "gIBSUF": {"pIBSUF_ppm": 500, "vIBSUF_cents": 5},
            "gIBSMun": {"pIBSMun_ppm": 500, "vIBSMun_cents": 5},
            "vIBS_cents": 10,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 90},
        },
    }
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 10000,
        "gIBS": {
            "gIBSUF": {"vIBSUF_cents": 5},
            "gIBSMun": {"vIBSMun_cents": 5},
            "vIBS_cents": 10,
        },
        "gCBS": {"vCBS_cents": 90},
    }
    return documento


async def test_aliquotas_de_2027_em_2026_dependem_do_ambiente_do_pedido(
    cliente, tenant, sessao_db, transporte_falso
) -> None:
    """NT NFCom 2026.004 v1.02 §3 pela rota: homologação e simulação aceitam, produção recusa antes da rede."""
    from tests.test_nfcom_v2 import _emitir as emitir_v2
    from tests.test_nfcom_v2 import pedido as pedido_v2

    quando = "2026-12-14T10:00:00-03:00"
    documento = _com_aliquotas_de_2027()
    chamadas: list[bytes] = []

    async def autoriza(*, url, corpo, timeout_s):
        chamadas.append(corpo)
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    v1 = await _emitir(cliente, tenant, dhEmi=quando, documento=documento)
    v2 = await emitir_v2(cliente, tenant, pedido_v2(dhEmi=quando, documento=documento))
    assert v1.status_code == 200 and v1.json()["autorizado"] is True, v1.text
    assert v2.json()["estado"] == "autorizado", v2.text

    gerada = await cliente.post(
        "/v1/nfcom",
        json={"serie": 1, "dhEmi": quando, "emitente": c.emitente(), "documento": documento},
        headers=tenant["cabecalho"],
    )
    assert gerada.status_code == 200, gerada.text

    em_producao = await c.tenant_nfcom(
        cliente, sessao_db, escopos=("leitura", "emissao", "producao")
    )
    await c.cadastrar_endpoints(sessao_db, ambiente="1")
    linha = await sessao_db.get(Tenant, uuid.UUID(em_producao["id"]))
    linha.producao_modelos = ["nfcom"]
    await sessao_db.commit()
    antes = len(chamadas)
    recusada = await _emitir(
        cliente, em_producao, dhEmi=quando, documento=documento, ambiente="producao"
    )

    assert recusada.status_code == 422, recusada.text
    assert [d["regra"] for d in recusada.json()["detalhes"]] == [
        "NT NFCom 2026.004 v1.02 §3 (rejeição 316, pp. 6-7)",
        "NT NFCom 2026.004 v1.02 §3 (rejeição 321, p. 7)",
    ]
    assert len(chamadas) == antes
