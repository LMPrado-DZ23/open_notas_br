"""BP-e (modelo 63) pela rota real `/v1/bpe`, PostgreSQL real e transporte falso (nada sai da máquina).

Prova, por célula da matriz do BP-e:

- **geração e XSD**: XML da rota no `bpe_v1.00.xsd` carregado pelo teste, chave do MOC §2.1, QR Code da página
  oficial, `xMun` do IBGE; fora do leiaute é `422 REGRA_LEIAUTE` sem gravar e sem consumir número;
- **assinatura**: DigestValue e SignatureValue recalculados sem `signxml`; um byte adulterado invalida;
- **transmissão e autorização**: envelope SOAP 1.2 com o BP-e em GZip + Base64 (§3.4) para a URL do catálogo; só
  `100`/`150` com `nProt` de 15 dígitos desta chave e deste `tpAmb` autoriza; rejeição, sem protocolo, timeout,
  SOAP Fault e circuito aberto; resposta atrasada não troca a prova gravada por outra transação;
- **consulta e status**: completa a prova, marca o cancelamento (101), status 107;
- **eventos**: cancelamento, não embarque, alteração de poltrona (sequências) e fornecimento não realizado, com
  `procEventoBPe`; 631, 134/136, rejeição, retorno de outro evento, timeout e repetição; NT 2026.006 recusada;
- **contingência off-line**: `tpEmis` 2 sem transmitir, linha de regularização e transmissão posterior;
- **numeração**: cinco requisições simultâneas recebem 1 a 5; produção desligada por padrão.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import uuid
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from app.bpe import evento
from app.core import servicos_soap
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.session import dispose_engine
from app.nfe.soap import desenvelopar
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import select, update

from tests import bpe_comum as c
from tests.impressos_comum import ler_paginas, marcas
from tests.ordem_das_travas_comum import gravador
from tests.test_fase2_certificado import SENHA
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

__all__ = ["gravador"]

NS = f"{{{c.NS}}}"
JUSTIFICATIVA = "passageiro desistiu da viagem"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code><soap:Reason><soap:Text>"
    b"recusado</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)


def _pedido(**extra) -> dict:
    return {
        "serie": 1,
        "dhEmi": c.MOMENTO.isoformat(),
        "emitente": c.emitente(),
        "documento": c.documento(),
        **extra,
    }


@pytest.fixture(autouse=True)
def circuitos_limpos():
    """O registro de circuitos é global: falhas de um teste não podem abrir o circuito do seguinte."""
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _autorizador(estado, *, recepcao=None, consulta=None, evento=None, status=None, enviados=None):
    """Transporte falso que responde por tipo de pedido."""

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append({"url": url, "corpo": corpo})
        if b"eventoBPe" in corpo:
            return evento(corpo)
        if b"consSitBPe" in corpo:
            return consulta(corpo)
        if b"consStatServBPe" in corpo:
            return status(corpo)
        return recepcao(corpo)

    estado["impl"] = responder


def _autoriza(estado, **extra) -> None:
    _autorizador(estado, recepcao=lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)), **extra)


async def _emitir(cliente, tenant, **extra):
    chave_idem = extra.pop("chave_idem", None)
    return await cliente.post(
        "/v1/bpe/emitir",
        json=_pedido(**extra),
        headers={**tenant["cabecalho"], **c.idem(chave_idem)},
    )


async def _autorizado(cliente, tenant, transporte_falso) -> str:
    _autoriza(transporte_falso)
    resposta = await _emitir(cliente, tenant)
    assert resposta.status_code == 200 and resposta.json()["autorizado"], resposta.text
    return resposta.json()["chave"]


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


async def _evento(cliente, tenant, chave: str, tipo: str = "cancelamento", **dados):
    dados = dados or {"justificativa": JUSTIFICATIVA}
    return await cliente.post(
        f"/v1/bpe/{chave}/eventos", json={"tipo": tipo, "dados": dados}, headers=tenant["cabecalho"]
    )


class TestGeracao:
    async def test_xml_da_rota_passa_no_xsd_e_a_assinatura_confere(self, cliente, tenant) -> None:
        resposta = await cliente.post("/v1/bpe", json=_pedido(), headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        xml = resposta.content
        assert erros_xsd(xml, "bpe-1.00/bpe_v1.00.xsd") == []
        raiz = etree.fromstring(xml)
        inf = raiz.find(f"{NS}infBPe")
        chave = inf.attrib["Id"][3:]
        # MOC §2.1: cUF, AAMM, CNPJ, 63, série, número, tpEmis 1, cBP de 8, DV.
        assert (
            chave[:6] == "432612" and chave[6:20] == c.emitente()["CNPJ"] and chave[20:22] == "63"
        )
        assert chave[22:25] == "001" and chave[25:34] == "000000001" and chave[34] == "1"
        assert inf.findtext(f"{NS}ide/{NS}cBP") == chave[35:43]
        assert inf.findtext(f"{NS}emit/{NS}enderEmit/{NS}xMun") == "Porto Alegre"
        assert raiz.findtext(f"{NS}infBPeSupl/{NS}qrCodBPe") == (
            f"https://dfe-portal.svrs.rs.gov.br/bpe/qrCode?chBPe={chave}&tpAmb=2"
        )
        der = certificado_der(tenant["pfx"], SENHA.decode())
        assert verificar_assinatura(xml, der).tag == f"{NS}infBPe"
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), der)

    async def test_fora_do_xsd_recusa_sem_consumir_numero(self, cliente, tenant, sessao_db) -> None:
        documento = c.documento()
        # pRedBC é TDec_0302Opc: zero não cabe no leiaute; a conta da base e do imposto confere.
        documento["imp"] = {
            "ICMS20": {
                "CST": "20",
                "pRedBC_ppm": 0,
                "vBC_cents": 8500,
                "pICMS_ppm": 120000,
                "vICMS_cents": 1020,
            }
        }
        recusado = await cliente.post(
            "/v1/bpe", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
        assert "bpe_v1.00.xsd" in recusado.json()["detalhes"][0]["regra"]
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []
        seguinte = await cliente.post("/v1/bpe", json=_pedido(), headers=tenant["cabecalho"])
        assert etree.fromstring(seguinte.content).findtext(f".//{NS}nBP") == "1"

    async def test_uf_sem_autorizador_publicado_e_capacidade_indisponivel(
        self, cliente, tenant, sessao_db
    ) -> None:
        goiania = "5208707"
        emitente = c.emitente()
        emitente["enderEmit"].update({"cMun": goiania, "UF": "GO"})
        documento = c.documento()
        documento["ide"].update(
            {"UFIni": "GO", "cMunIni": goiania, "UFFim": "GO", "cMunFim": goiania}
        )

        resposta = await cliente.post(
            "/v1/bpe",
            json=_pedido(emitente=emitente, documento=documento),
            headers=tenant["cabecalho"],
        )

        assert resposta.status_code == 409, resposta.text
        assert (
            resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
            and "GO" in resposta.json()["detail"]
        )
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []

    async def test_certificado_de_outro_cnpj_base_e_recusado(self, cliente, tenant) -> None:
        resposta = await cliente.post(
            "/v1/bpe",
            json=_pedido(emitente=c.emitente(CNPJ="11444777000161")),
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"

    async def test_sem_certificado_e_recusado(self, cliente, tenant, sessao_db) -> None:
        from app.db.models.tenant import TenantCertificate

        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()
        resposta = await cliente.post("/v1/bpe", json=_pedido(), headers=tenant["cabecalho"])
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE", resposta.text

    async def test_serie_esgotada_recusa(self, cliente, tenant, sessao_db) -> None:
        sessao_db.add(
            NumeracaoIdentidade(
                tenant_id=uuid.UUID(tenant["id"]),
                cnpj_emitente=c.emitente()["CNPJ"],
                modelo=63,
                serie=1,
                ambiente="2",
                proximo_numero=1_000_000_000,
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post("/v1/bpe", json=_pedido(), headers=tenant["cabecalho"])

        assert resposta.status_code == 422, resposta.text
        assert (
            resposta.json()["codigo"] == "PEDIDO_INVALIDO"
            and "use outra série" in resposta.json()["detail"]
        )


class TestTransmissao:
    async def test_autoriza_com_protocolo_de_15_digitos_e_grava_o_bpeproc(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados: list[dict] = []
        _autoriza(transporte_falso, enviados=enviados)

        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["cstat"] == "100"
        assert corpo["protocolo"] == c.PROTOCOLO and corpo["tp_emis"] == "1"
        assert enviados[0]["url"] == c.URL_RECEPCAO
        envelope = etree.fromstring(enviados[0]["corpo"])
        dados = envelope.find(".//{http://www.portalfiscal.inf.br/bpe/wsdl/BPeRecepcao}bpeDadosMsg")
        assert dados is not None and dados.text
        bpe = etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))
        assert bpe.tag == f"{NS}BPe"
        documento = await _documento(sessao_db, corpo["chave"])
        assert erros_xsd(documento.xml_autorizado.encode(), "bpe-1.00/procBPe_v1.00.xsd") == []

        await dispose_engine()
        xml = await cliente.get(f"/v1/bpe/{corpo['chave']}/xml", headers=tenant["cabecalho"])
        assert xml.status_code == 200 and xml.content == documento.xml_autorizado.encode()
        assert xml.headers["x-sha256"] and xml.headers["etag"]
        situacao = await cliente.get(f"/v1/bpe/{corpo['chave']}", headers=tenant["cabecalho"])
        assert situacao.json()["autorizado"] is True

    @pytest.mark.parametrize(
        ("resposta", "cstat"),
        [
            (lambda chave: c.ret_bpe(chave, cstat="539", com_protocolo=False), "539"),
            (lambda chave: c.ret_bpe(chave, cstat="100", protocolo=None), ""),
            (lambda chave: c.ret_bpe(chave, protocolo="3432600000001234"), ""),
            (lambda chave: c.ret_bpe("4" * 44), ""),
            (lambda chave: c.ret_bpe(chave, tp_amb="1"), ""),
            (lambda chave: c.ret_bpe(chave, cstat="999"), "999"),
            # protBPe desta chave, mas fora do leiaute: o bpeProc não monta e não é prova.
            (lambda chave: c.ret_bpe(chave).replace(c.DH_RECEBIMENTO.encode(), b"ontem"), ""),
        ],
    )
    async def test_sem_prova_da_autorizacao_nao_autoriza(
        self, cliente, tenant, transporte_falso, sessao_db, resposta, cstat
    ) -> None:
        """Rejeição, 100 sem nProt, nProt de 16, protocolo de outra chave ou de outro tpAmb não são prova; e o
        `cstat` da resposta nunca é o rótulo interno (SEM_CONF)."""
        _autorizador(transporte_falso, recepcao=lambda corpo: resposta(c.chave_do_envio(corpo)))

        emitida = await _emitir(cliente, tenant)

        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["autorizado"] is False and emitida.json()["cstat"] == cstat
        documento = await _documento(sessao_db, emitida.json()["chave"])
        assert documento.xml_autorizado is None and documento.protocolo is None
        sem_xml = await cliente.get(
            f"/v1/bpe/{emitida.json()['chave']}/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.status_code == 409

    async def test_timeout_fault_e_circuito(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        sem_resposta = await _emitir(cliente, tenant)
        assert sem_resposta.status_code == 504, sem_resposta.text
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        assert documento.codigo_status == "SEM_CONF" and documento.xml_assinado
        assert sem_resposta.json()["chave"] == documento.chave

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        # O SOAP Fault não prova que o bilhete não foi recebido: como a queda, sem confirmação e consultável.
        recusada = await _emitir(cliente, tenant)
        assert recusada.status_code == 504, recusada.text
        gravada = await _documento(sessao_db, recusada.json()["chave"])
        assert gravada.codigo_status == "SEM_CONF" and gravada.mensagem_status.startswith(
            "SOAP Fault"
        )
        situacao = await cliente.get(f"/v1/bpe/{gravada.chave}", headers=tenant["cabecalho"])
        assert situacao.json()["cstat"] == "" and situacao.json()["autorizado"] is False

        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        fechado = await _emitir(cliente, tenant)
        assert fechado.status_code == 504 and "circuito aberto" in fechado.json()["detail"]
        # Nada saiu: o documento não fica "em voo" prometendo uma resposta que não virá.
        sessao_db.expire_all()
        gravado = (
            await sessao_db.scalars(
                select(FiscalDocument).order_by(FiscalDocument.created_at.desc())
            )
        ).first()
        assert gravado.codigo_status is None and gravado.mensagem_status is None

    async def test_circuito_aberto_nao_desfaz_o_que_outra_transacao_autorizou(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """O "em voo" só é desfeito se ninguém gravou a prova nesse meio-tempo: autorização gravada vale."""
        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

        async def autoriza_e_abre(*args, **kwargs):
            await sessao_db.execute(
                update(FiscalDocument).values(
                    xml_autorizado="<bpeProc/>",
                    protocolo=c.PROTOCOLO,
                    codigo_status="100",
                    mensagem_status="Autorizado o uso do BP-e",
                )
            )
            await sessao_db.commit()
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", autoriza_e_abre)
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 504 and "circuito aberto" in resposta.json()["detail"]
        sessao_db.expire_all()
        gravado = (await sessao_db.scalars(select(FiscalDocument))).one()
        assert gravado.codigo_status == "100" and gravado.protocolo == c.PROTOCOLO

    async def test_resposta_atrasada_nao_troca_a_autorizacao_gravada_por_outra_transacao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """Defeito 1: enquanto o envio espera, a consulta grava a autorização; a resposta (rejeição) chega depois e
        não a apaga, porque o documento é relido com trava antes de gravar."""
        from app.bpe import autorizacao

        async def consulta_ganha(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chave = c.chave_do_envio(corpo)
            documento = (await sessao_db.scalars(select(FiscalDocument))).one()
            retorno = autorizacao.interpretar_retorno(
                desenvelopar(c.ret_bpe(chave), servicos_soap.BPE_RECEPCAO)
            )
            proc = autorizacao.montar_proc(documento.xml_assinado.encode(), retorno.protocolo_xml)
            await sessao_db.execute(
                update(FiscalDocument).values(
                    xml_autorizado=proc.decode(),
                    protocolo=c.PROTOCOLO,
                    codigo_status="100",
                    mensagem_status="Autorizado o uso do BP-e",
                )
            )
            await sessao_db.commit()
            return c.ret_bpe(chave, cstat="999", com_protocolo=False)

        transporte_falso["impl"] = consulta_ganha
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True and resposta.json()["cstat"] == "100"
        gravado = await _documento(sessao_db, resposta.json()["chave"])
        assert gravado.protocolo == c.PROTOCOLO
        # Nada da resposta atrasada entra na linha: nem o cStat, nem o motivo.
        assert gravado.codigo_status == "100"
        assert gravado.mensagem_status == "Autorizado o uso do BP-e"

    async def test_queda_depois_que_outra_transacao_autorizou_nao_rebaixa(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        from app.bpe import autorizacao

        async def autoriza_e_cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            documento = (await sessao_db.scalars(select(FiscalDocument))).one()
            retorno = autorizacao.interpretar_retorno(
                desenvelopar(c.ret_bpe(c.chave_do_envio(corpo)), servicos_soap.BPE_RECEPCAO)
            )
            proc = autorizacao.montar_proc(documento.xml_assinado.encode(), retorno.protocolo_xml)
            await sessao_db.execute(
                update(FiscalDocument).values(
                    xml_autorizado=proc.decode(), protocolo=c.PROTOCOLO, codigo_status="100"
                )
            )
            await sessao_db.commit()
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = autoriza_e_cai
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 504
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        sessao_db.expire_all()
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        assert documento.codigo_status == "100" and documento.protocolo == c.PROTOCOLO

    async def test_sem_endpoint_recusa_antes_de_numerar(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)

        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []

    async def test_emitir_exige_escopo_de_transmissao(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db, escopos=("leitura",))
        resposta = await _emitir(cliente, tenant)
        assert resposta.status_code == 403, resposta.text


class TestProducaoDesligadaPorPadrao:
    async def test_sem_habilitacao_e_sem_escopo_recusa_e_com_os_dois_transmite(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        nao_habilitada = await _emitir(cliente, tenant, ambiente="producao")
        assert nao_habilitada.status_code == 403, nao_habilitada.text
        assert nao_habilitada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

        registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
        registro.producao_modelos = ["bpe"]
        await sessao_db.commit()
        sem_escopo = await _emitir(cliente, tenant, ambiente="producao")
        assert sem_escopo.json()["codigo"] == "ESCOPO_INSUFICIENTE"

        registro.api_key_escopos = ["leitura", "emissao", "producao"]
        await sessao_db.commit()
        await c.cadastrar_endpoints(sessao_db, ambiente="1")
        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_bpe(c.chave_do_envio(corpo), tp_amb="1"),
            enviados=enviados,
        )
        producao = await _emitir(cliente, tenant, ambiente="producao")

        assert producao.status_code == 200, producao.text
        assert producao.json()["ambiente"] == "producao" and producao.json()["numero"] == 1
        bpe = c.bpe_do_envio(enviados[0]["corpo"])
        assert bpe.findtext(f".//{NS}ide/{NS}tpAmb") == "1"
        assert bpe.findtext(f".//{NS}qrCodBPe").endswith("&tpAmb=1")


class TestContingencia:
    CONTINGENCIA: ClassVar[dict[str, str]] = {
        "dhCont": "2026-12-15T09:50:00-03:00",
        "xJust": "falha de comunicacao com a sefaz",
    }

    async def test_offline_nao_transmite_e_regulariza_pela_rota_de_contingencia(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados: list[dict] = []
        _autoriza(transporte_falso, enviados=enviados)

        emitida = await _emitir(cliente, tenant, contingencia=self.CONTINGENCIA)

        assert emitida.status_code == 200, emitida.text
        corpo = emitida.json()
        assert corpo["tp_emis"] == "2" and corpo["autorizado"] is False and corpo["cstat"] == ""
        assert corpo["proxima_acao"] == f"POST /v1/contingencia/{corpo['chave']}/transmitir"
        assert enviados == []
        linha = (await sessao_db.scalars(select(DocumentoContingencia))).one()
        assert (linha.modelo, linha.tp_emis, linha.status, linha.uf) == (
            "63",
            "2",
            "pendente",
            "RS",
        )
        # MOC §12: até o fim do primeiro dia útil seguinte (15/12/2026 é terça).
        assert linha.prazo_transmissao.isoformat() == "2026-12-17T02:59:59+00:00"
        listada = await cliente.get(
            f"/v1/contingencia/{corpo['chave']}", headers=tenant["cabecalho"]
        )
        assert listada.json()["modalidade"] == "off-line" and "MOC BP-e" in listada.json()["fonte"]

        impresso = await cliente.get(
            f"/v1/contingencia/{corpo['chave']}/representacao", headers=tenant["cabecalho"]
        )
        assert impresso.status_code == 200 and impresso.content.startswith(b"%PDF")
        segunda_via = await cliente.get(
            f"/v1/contingencia/{corpo['chave']}/representacao",
            params={"via": "estabelecimento"},
            headers=tenant["cabecalho"],
        )
        assert segunda_via.status_code == 200 and segunda_via.content != impresso.content

        transmitida = await cliente.post(
            f"/v1/contingencia/{corpo['chave']}/transmitir", headers=tenant["cabecalho"]
        )
        assert transmitida.status_code == 200, transmitida.text
        assert (
            transmitida.json()["autorizado"] is True
            and transmitida.json()["protocolo"] == c.PROTOCOLO
        )
        # A mesma chave e o mesmo XML assinado da emissão (MOC §12.1).
        assert c.chave_do_envio(enviados[0]["corpo"]) == corpo["chave"]
        documento = await _documento(sessao_db, corpo["chave"])
        assert erros_xsd(documento.xml_autorizado.encode(), "bpe-1.00/procBPe_v1.00.xsd") == []
        assert (await cliente.get(f"/v1/bpe/{corpo['chave']}", headers=tenant["cabecalho"])).json()[
            "autorizado"
        ]

        documento.cancelado_em = datetime.now(UTC)
        await sessao_db.commit()
        for via in ("consumidor", "estabelecimento"):
            cancelado = await cliente.get(
                f"/v1/contingencia/{corpo['chave']}/representacao",
                params={"via": via},
                headers=tenant["cabecalho"],
            )
            assert {m.texto for p in ler_paginas(cancelado.content) for m in marcas(p)} == {
                "CANCELADA"
            }

    @pytest.mark.parametrize(
        ("resposta", "status"),
        [
            (lambda chave: c.ret_bpe(chave, cstat="204", com_protocolo=False), "sem_confirmacao"),
            (lambda chave: c.ret_bpe(chave, cstat="999", com_protocolo=True), "rejeitada"),
            # Autorização sem a prova que confere: o BP-e pode estar autorizado, o desfecho é por consulta.
            (lambda chave: c.ret_bpe(chave, tp_amb="1"), "sem_confirmacao"),
            (lambda chave: c.ret_bpe(chave, com_protocolo=False), "sem_confirmacao"),
            (
                lambda chave: c.ret_bpe(chave[:-1] + "0" if chave[-1] != "0" else chave[:-1] + "1"),
                "sem_confirmacao",
            ),
            (lambda chave: c.ret_bpe(chave, cstat="150", protocolo=None), "sem_confirmacao"),
            (lambda chave: c.ret_bpe(chave, cstat="539", com_protocolo=False), "sem_confirmacao"),
        ],
    )
    async def test_transmissao_posterior_sem_prova(
        self, cliente, tenant, transporte_falso, sessao_db, resposta, status
    ) -> None:
        chave = (await _emitir(cliente, tenant, contingencia=self.CONTINGENCIA)).json()["chave"]
        _autorizador(transporte_falso, recepcao=lambda corpo: resposta(chave))

        transmitida = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )

        assert transmitida.status_code == 200, transmitida.text
        assert transmitida.json()["autorizado"] is False
        assert transmitida.json()["contingencia"]["status"] == status
        if status == "sem_confirmacao":
            assert transmitida.json()["proxima_acao"].endswith(f"POST /v1/bpe/{chave}/consultar")


class TestConsultaEStatus:
    async def test_fault_na_consulta_nao_devolve_nem_grava_o_texto_do_autorizador(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """O Fault pode repetir o pedido (aqui, um CPF): a resposta e o documento levam só o código do Fault."""
        from app.api.v1 import bpe as rota_bpe
        from app.core.catalogo_erros import ErroDeCliente

        from tests.test_fault_sem_texto import CPF, FAULT_COM_CPF, sem_o_cpf_na_cadeia

        original = rota_bpe.consultar_documento
        levantados: list[ErroDeCliente] = []

        async def espia(*args, **kwargs):
            try:
                return await original(*args, **kwargs)
            except ErroDeCliente as erro:
                levantados.append(erro)
                raise

        await _emitir(cliente, tenant)
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        transporte_falso["resposta"] = FAULT_COM_CPF
        rota_bpe.consultar_documento = espia
        try:
            recusada = await cliente.post(
                f"/v1/bpe/{documento.chave}/consultar", headers=tenant["cabecalho"]
            )
        finally:
            rota_bpe.consultar_documento = original

        (erro,) = levantados
        sem_o_cpf_na_cadeia(erro)

        assert recusada.status_code == 502, recusada.text
        assert recusada.json()["motivo"] == "SOAP Fault soap:Sender"
        assert CPF not in recusada.text and "sem cadastro" not in recusada.text
        await sessao_db.refresh(documento)
        gravado = " ".join(
            str(v)
            for v in (documento.codigo_status, documento.mensagem_status, documento.xml_autorizado)
        )
        assert CPF not in gravado and "sem cadastro" not in gravado

    async def test_consulta_completa_a_prova_e_marca_cancelamento(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        await _emitir(cliente, tenant)
        chave = (await sessao_db.scalars(select(FiscalDocument.chave))).one()
        sem_resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        assert sem_resposta.status_code == 504, sem_resposta.text

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        recusada = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        assert recusada.status_code == 502, recusada.text

        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave))
        consultada = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        assert consultada.status_code == 200, consultada.text
        assert consultada.json()["autorizado"] is True and consultada.json()["cstat"] == "100"

        # Prova já gravada não é trocada por outra resposta.
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101", tp_amb_protocolo="2"),
        )
        cancelada = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        assert cancelada.json()["cancelado"] is True and cancelada.json()["autorizado"] is False
        documento = await _documento(sessao_db, chave)
        assert documento.codigo_status == "CANCELADA" and cancelada.json()["cstat"] == ""

    async def test_consulta_102_completa_a_prova_sem_dar_o_bilhete_por_autorizado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """Contraprova: o `protBPe` da consulta é o da autorização (cStat 100) também no bilhete substituído; a
        situação 102 ("Substituição do BP-e homologada", MOC §4.2) é o que vale, e o bilhete não recebe evento
        (J06, §6)."""

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        await _emitir(cliente, tenant)
        chave = (await sessao_db.scalars(select(FiscalDocument.chave))).one()
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="102"))

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is False and corpo["substituido"] is True
        assert corpo["cancelado"] is False and corpo["protocolo"] == c.PROTOCOLO
        documento = await _documento(sessao_db, chave)
        assert documento.codigo_status == "102" and documento.xml_autorizado is not None
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)
        evento_recusado = await _evento(cliente, tenant, chave)
        assert evento_recusado.status_code == 409 and enviados == []
        assert "substituído" in evento_recusado.json()["detail"]

    async def test_consulta_que_grava_registra_auditoria(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """Contraprova: a consulta grava protocolo e cancelamento; como a reconciliação da NF-e, deixa auditoria."""
        from app.db.models.auditoria import AuditoriaEvento

        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101"))

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.status_code == 200 and resposta.json()["cancelado"] is True
        sessao_db.expire_all()
        registros = (
            await sessao_db.scalars(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "bpe.consulta")
            )
        ).all()
        assert [(r.recurso_id, r.resultado) for r in registros] == [(chave, "101")]

    @pytest.mark.parametrize("cstat", ["101", "102"])
    async def test_situacao_de_outro_ambiente_nao_cancela_nem_substitui(
        self, cstat, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """O `retConsSitBPe` não repete a chave: o ambiente é o que confere que a situação é deste bilhete."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat=cstat).replace(
                b"<tpAmb>2</tpAmb><verAplic>", b"<tpAmb>1</tpAmb><verAplic>", 1
            ),
        )

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["cancelado"] is False
        assert corpo["substituido"] is False
        documento = await _documento(sessao_db, chave)
        assert documento.cancelado_em is None and documento.codigo_status == "100"

    @pytest.mark.parametrize("cstat", ["101", "102"])
    async def test_situacao_com_o_protocolo_de_outra_chave_nao_cancela_nem_substitui(
        self, cstat, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """O `retConsSitBPe` não traz a chave no nível de cima: o `protBPe` de outra chave não prova que a situação é
        deste bilhete, e sem o protocolo também não."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        for resposta in (
            c.ret_cons_sit(OUTRA_CHAVE, cstat=cstat),
            c.ret_cons_sit(chave, cstat=cstat, com_protocolo=False),
        ):
            _autorizador(transporte_falso, consulta=lambda corpo, r=resposta: r)

            consultado = await cliente.post(
                f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"]
            )

            assert consultado.status_code == 200, consultado.text
            corpo = consultado.json()
            assert (corpo["autorizado"], corpo["cancelado"], corpo["substituido"]) == (
                True,
                False,
                False,
            )
            documento = await _documento(sessao_db, chave)
            assert documento.cancelado_em is None and documento.codigo_status == "100"

    async def test_101_com_o_evento_de_cancelamento_desta_chave_cancela_sem_o_protocolo(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """Cancelado por outro caminho (sem evento gravado aqui): o `procEventoBPe` do cancelamento, homologado e com a
        chave e o ambiente deste bilhete, prova a situação 101."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        proc = _proc_do_cancelamento(chave)
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                chave, cstat="101", com_protocolo=False, eventos=proc
            ),
        )

        consultado = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultado.status_code == 200, consultado.text
        assert consultado.json()["cancelado"] is True
        assert (await _documento(sessao_db, chave)).cancelado_em is not None

    @pytest.mark.parametrize(
        "com_protocolo", [False, True], ids=["so-o-cancelamento", "protocolo-e-cancelamento"]
    )
    async def test_102_com_o_cancelamento_deste_bilhete_nao_substitui(
        self, com_protocolo, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A prova tem de combinar com o desfecho: o cancelamento não prova a substituição, e o 102 que lista o
        cancelamento deste bilhete é contraditório (o autorizador não substitui bilhete cancelado: MOC §5.3, F78, 451)."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        proc = _proc_do_cancelamento(chave)
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                chave, cstat="102", com_protocolo=com_protocolo, eventos=proc
            ),
        )

        consultado = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultado.status_code == 200, consultado.text
        corpo = consultado.json()
        assert (corpo["substituido"], corpo["cancelado"]) == (False, False)
        documento = await _documento(sessao_db, chave)
        assert (documento.codigo_status, documento.cancelado_em) == ("100", None)

    @pytest.mark.parametrize(
        ("campo", "de", "para"),
        [
            ("retorno", "chave", "outra"),
            ("retorno", "<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>"),
            ("retorno", "<cStat>135</cStat>", "<cStat>136</cStat>"),
            ("pedido", "chave", "outra"),
            ("pedido", "<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>"),
            ("pedido", "<tpEvento>110111</tpEvento>", "<tpEvento>110115</tpEvento>"),
            ("ambos", "<tpEvento>110111</tpEvento>", "<tpEvento>110115</tpEvento>"),
        ],
    )
    async def test_101_com_evento_que_nao_e_o_cancelamento_desta_chave_nao_cancela(
        self, campo, de, para, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        proc = _proc_do_cancelamento(chave)
        pedido, retorno = proc.split("<retEventoBPe", 1)
        de, para = (chave, OUTRA_CHAVE) if de == "chave" else (de, para)
        if campo in ("pedido", "ambos"):
            assert de in pedido
            pedido = pedido.replace(de, para)
        if campo in ("retorno", "ambos"):
            assert de in retorno
            retorno = retorno.replace(de, para)
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                chave, cstat="101", com_protocolo=False, eventos=f"{pedido}<retEventoBPe{retorno}"
            ),
        )

        consultado = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultado.status_code == 200, consultado.text
        assert consultado.json()["cancelado"] is False
        assert (await _documento(sessao_db, chave)).cancelado_em is None

    async def test_bilhete_autorizado_que_a_consulta_da_como_substituido(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="102"))

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.json()["autorizado"] is False and resposta.json()["substituido"] is True
        situacao = await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])
        assert situacao.json()["substituido"] is True and situacao.json()["cstat"] == "102"

    async def test_consulta_de_outro_ambiente_nao_completa_a_prova(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_bpe(
                c.chave_do_envio(corpo), cstat="204", com_protocolo=False
            ),
        )
        chave = (await _emitir(cliente, tenant)).json()["chave"]
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101", tp_amb_protocolo="1"),
        )

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.json()["autorizado"] is False and resposta.json()["cancelado"] is False
        assert (await _documento(sessao_db, chave)).xml_autorizado is None

    async def test_status_do_servico(self, cliente, tenant, transporte_falso, monkeypatch) -> None:
        enviados: list[dict] = []
        _autorizador(transporte_falso, status=lambda corpo: c.ret_status(), enviados=enviados)

        resposta = await cliente.get(
            "/v1/bpe/status", params={"uf": "rs"}, headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "107" and corpo["em_operacao"] is True and corpo["uf"] == "RS"
        assert corpo["tempo_medio_s"] == "1" and corpo["recebido_em"] == c.DH_RECEBIMENTO
        assert enviados[0]["url"] == c.URL_STATUS
        pedido = c.pedido_do_envio(enviados[0]["corpo"])
        assert pedido.findtext(f"{NS}xServ") == "STATUS" and pedido.findtext(f"{NS}tpAmb") == "2"

        _autorizador(transporte_falso, status=lambda corpo: c.ret_status("108"))
        paralisado = await cliente.get(
            "/v1/bpe/status", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert paralisado.json()["em_operacao"] is False

        invalida = await cliente.get(
            "/v1/bpe/status", params={"uf": "XX"}, headers=tenant["cabecalho"]
        )
        assert invalida.status_code == 422 and invalida.json()["codigo"] == "PEDIDO_INVALIDO"
        sem_endpoint = await cliente.get(
            "/v1/bpe/status", params={"uf": "SP"}, headers=tenant["cabecalho"]
        )
        assert sem_endpoint.status_code == 501

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        recusado = await cliente.get(
            "/v1/bpe/status", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert recusado.status_code == 502

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        sem_resposta = await cliente.get(
            "/v1/bpe/status", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert sem_resposta.status_code == 504

        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        fechado = await cliente.get(
            "/v1/bpe/status", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert fechado.status_code == 504 and "circuito aberto" in fechado.json()["detail"]

    async def test_dabpe_do_xml_gravado(self, cliente, tenant, transporte_falso) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        pdf = await cliente.get(f"/v1/bpe/{chave}/dabpe", headers=tenant["cabecalho"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        inexistente = await cliente.get(f"/v1/bpe/{'4' * 44}", headers=tenant["cabecalho"])
        assert inexistente.status_code == 404


class TestEventos:
    async def test_cancelamento_135_com_prova_e_repeticao_sem_reenvio(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)

        resposta = await _evento(cliente, tenant, chave)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["aceito"] and corpo["comprovado"] and corpo["protocolo"] == c.PROTOCOLO_EVENTO
        assert (corpo["tipo_evento"], corpo["sequencia"]) == ("110111", 1)
        pedido = c.pedido_do_envio(enviados[0]["corpo"])
        inf = pedido.find(f"{NS}infEvento")
        assert inf.get("Id") == f"ID110111{chave}01" and len(inf.get("Id")) == 54
        assert inf.findtext(f"{NS}detEvento/{NS}evCancBPe/{NS}nProt") == c.PROTOCOLO
        assert enviados[0]["url"] == c.URL_EVENTO
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert erros_xsd(registro.proc_evento.encode(), "bpe-1.00/procEventoBPe_v1.00.xsd") == []
        situacao = await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])
        assert situacao.json()["cancelado"] is True and situacao.json()["autorizado"] is False

        repetido = await _evento(cliente, tenant, chave)
        assert repetido.json()["duplicado"] is True and len(enviados) == 1
        # BP-e cancelado não recebe outro evento.
        embarque = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA
        )
        assert (
            embarque.status_code == 409
            and embarque.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        )
        lista = await cliente.get(f"/v1/bpe/{chave}/eventos", headers=tenant["cabecalho"])
        assert [(e["tipo_evento"], e["comprovado"]) for e in lista.json()] == [("110111", True)]

    @pytest.mark.parametrize("cstat", ["134", "136"])
    async def test_registrado_sem_vinculo_nao_cancela(
        self, cliente, tenant, transporte_falso, cstat
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, cstat=cstat))

        resposta = await _evento(cliente, tenant, chave)

        assert resposta.json()["aceito"] is True and resposta.json()["cstat"] == cstat
        assert (await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ] is False

    async def test_retorno_que_nao_forma_proc_valido_nao_e_aceite(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """135 com a chave, o tipo e a sequência certos, mas que não vira `procEventoBPe` válido no XSD: sem prova
        não há aceite (504), o BP-e não é cancelado e a tentativa fica pendente com o retorno bruto."""
        from app.bpe import ErroBPe

        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave))

        def fora_do_xsd(*args, **kwargs):
            raise ErroBPe("fora do leiaute", regra="XSD")

        monkeypatch.setattr(evento, "montar_proc", fora_do_xsd)
        resposta = await _evento(cliente, tenant, chave)

        assert (
            resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        )
        sessao_db.expire_all()
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert registro.cstat is None and registro.proc_evento is None
        assert registro.motivo.startswith("retorno do autorizador sem prova")
        assert (await _documento(sessao_db, chave)).cancelado_em is None

    async def test_631_sem_prova_nao_e_aceite_e_a_consulta_completa(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso, evento=lambda corpo: c.ret_evento(chave, cstat="631", protocolo=None)
        )
        duplicidade = await _evento(cliente, tenant, chave)
        # Duplicidade sem prova não é aceite: 504, a tentativa fica pendente com o retorno bruto e o BP-e não é
        # marcado cancelado; a consulta (que traz o `procEventoBPe`) é quem fecha.
        assert (
            duplicidade.status_code == 504
            and duplicidade.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        )
        sessao_db.expire_all()
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (
            registro.cstat is None
            and registro.proc_evento is None
            and registro.reservado_ate is None
        )
        assert registro.motivo is not None and registro.motivo.startswith(
            "retorno do autorizador sem prova"
        )
        assinado, id_registro = registro.xml_evento.encode(), registro.id
        assert (await _documento(sessao_db, chave)).cancelado_em is None

        def proc(**campos) -> str:
            retorno = desenvelopar(c.ret_evento(chave, **campos), servicos_soap.BPE_RECEPCAO_EVENTO)
            return evento.montar_proc(assinado, retorno).decode().split("?>", 1)[1]

        async def consultar(eventos: str) -> None:
            _autorizador(
                transporte_falso,
                consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101", eventos=eventos),
            )
            resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
            assert resposta.status_code == 200, resposta.text
            sessao_db.expire_all()

        outro = '<procEventoBPe versao="1.00"><eventoBPe versao="1.00"><infEvento Id="x">'
        outro += "<tpEvento>110111</tpEvento><nSeqEvento>1</nSeqEvento></infEvento></eventoBPe></procEventoBPe>"
        outro_tipo = outro.replace("110111", "110115")
        await consultar(
            outro + outro_tipo + proc(cstat="136") + proc(tp_amb="1") + proc(nSeqEvento="2")
        )
        assert (await sessao_db.get(NfeEvento, id_registro)).proc_evento is None

        await consultar(proc())
        gravado = await sessao_db.get(NfeEvento, id_registro)
        assert gravado.cstat == "135" and gravado.protocolo_evento == c.PROTOCOLO_EVENTO

    async def test_rejeicao_retorno_de_outro_evento_e_timeout(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso, evento=lambda corpo: c.ret_evento(chave, cstat="220", protocolo=None)
        )
        rejeitado = await _evento(cliente, tenant, chave)
        assert rejeitado.status_code == 200 and rejeitado.json()["aceito"] is False
        assert rejeitado.json()["cstat"] == "220"

        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, tpEvento="110115"))
        outro = await _evento(cliente, tenant, chave)
        assert outro.status_code == 504 and outro.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        sem_resposta = await _evento(cliente, tenant, chave)
        assert sem_resposta.status_code == 504
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert registro.cstat is None and registro.sequencia == 1

        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave))
        repetido = await _evento(cliente, tenant, chave)
        assert repetido.json()["aceito"] is True and repetido.json()["sequencia"] == 1

    async def test_fault_e_circuito(self, cliente, tenant, transporte_falso, monkeypatch) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        # O Fault no evento não prova que ele ficou de fora: 504, como a queda, e pode ter sido processado.
        falhou = await _evento(cliente, tenant, chave)
        assert falhou.status_code == 504 and falhou.json()["pode_ter_sido_processada"] is True

        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        fechado = await _evento(cliente, tenant, chave)
        assert fechado.status_code == 504 and "circuito aberto" in fechado.json()["detail"]

    async def test_nao_embarque_impede_cancelamento_e_fornecimento_antes_da_rede(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """MOC §7.1 J09 (504) e NT 2026.004 §6 J07 (1084): o motor confere antes de enviar."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []

        def responde(corpo: bytes) -> bytes:
            inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
            return c.ret_evento(
                chave,
                tpEvento=inf.findtext(f"{NS}tpEvento"),
                nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
            )

        _autorizador(transporte_falso, evento=responde, enviados=enviados)
        assert (
            await _evento(cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA)
        ).status_code == 200
        cancelamento = await _evento(cliente, tenant, chave, "cancelamento")
        fornecimento = await _evento(
            cliente, tenant, chave, "fornecimento_nao_realizado", vIBS_cents=1, vCBS_cents=1
        )
        assert cancelamento.status_code == 409 and "504" in cancelamento.json()["detail"]
        assert fornecimento.status_code == 409 and "1084" in fornecimento.json()["detail"]
        assert len(enviados) == 1

    async def test_fornecimento_nao_realizado_impede_o_cancelamento(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """NT 2026.004 §6 (rejeição 1086)."""
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, tpEvento="112140"))
        aceito = await _evento(
            cliente, tenant, chave, "fornecimento_nao_realizado", vIBS_cents=1, vCBS_cents=1
        )
        assert aceito.status_code == 200
        cancelamento = await _evento(cliente, tenant, chave, "cancelamento")
        assert cancelamento.status_code == 409 and "1086" in cancelamento.json()["detail"]

    async def test_nao_embarque_poltrona_e_fornecimento(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []

        def responde(corpo: bytes) -> bytes:
            inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
            return c.ret_evento(
                chave,
                tpEvento=inf.findtext(f"{NS}tpEvento"),
                nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
            )

        _autorizador(transporte_falso, evento=responde, enviados=enviados)
        # O 112140 vem antes do não embarque: com não embarque registrado o autorizador o recusa (NT 2026.004, J07).
        fornecimento = await _evento(
            cliente, tenant, chave, "fornecimento_nao_realizado", vIBS_cents=8, vCBS_cents=76
        )
        primeira = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        segunda = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="16")
        embarque = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA
        )

        assert [r.json()["tipo_evento"] for r in (fornecimento, primeira, segunda, embarque)] == [
            "112140",
            "110116",
            "110116",
            "110115",
        ]
        assert [primeira.json()["sequencia"], segunda.json()["sequencia"]] == [1, 2]
        assert all(r.json()["comprovado"] for r in (embarque, primeira, segunda, fornecimento))
        poltrona = c.pedido_do_envio(enviados[2]["corpo"])
        assert poltrona.find(f"{NS}infEvento").get("Id") == f"ID110116{chave}02"
        assert poltrona.findtext(f".//{NS}evAlteracaoPoltrona/{NS}poltrona") == "16"
        tributos = c.pedido_do_envio(enviados[0]["corpo"])
        assert tributos.findtext(f".//{NS}evFornNaoRealizBPe/{NS}vCBS") == "0.76"
        assert (await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ] is False

    async def test_poltrona_pendente_e_pedido_diferente_e_recusado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (
            await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        ).status_code == 504
        outra = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="20")
        assert outra.status_code == 409 and outra.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(chave, tpEvento="110116", nSeqEvento="1"),
        )
        mesma = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        assert mesma.json()["aceito"] is True and mesma.json()["sequencia"] == 1

    async def test_consulta_completa_a_prova_da_poltrona_sem_cancelar(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        retorno = desenvelopar(
            c.ret_evento(chave, tpEvento="110116"), servicos_soap.BPE_RECEPCAO_EVENTO
        )
        proc = evento.montar_proc(registro.xml_evento.encode(), retorno).decode().split("?>", 1)[1]
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, eventos=proc))

        resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

        assert resposta.json()["cancelado"] is False and resposta.json()["autorizado"] is True
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento))).one().proc_evento is not None

    async def test_sequencia_maxima_da_poltrona(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        documento = await _documento(sessao_db, chave)
        sessao_db.add(
            NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento="110116",
                sequencia=99,
                cstat="135",
                proc_evento="<procEventoBPe/>",
            )
        )
        await sessao_db.commit()
        resposta = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        assert resposta.status_code == 409 and "sequência máxima 99" in resposta.json()["detail"]

    @pytest.mark.parametrize(
        ("tipo", "dados", "status", "codigo", "trecho"),
        [
            (
                "confirmacao_embarque",
                {"x": "1"},
                409,
                "CAPACIDADE_INDISPONIVEL",
                "XSD da NT 2026.006",
            ),
            (
                "cancelamento_confirmacao_embarque",
                {"x": "1"},
                409,
                "CAPACIDADE_INDISPONIVEL",
                "XSD da NT 2026.006",
            ),
            ("excesso_bagagem", {"qBagagem": "1"}, 422, "REGRA_LEIAUTE", "vTotBag_cents"),
            ("excesso_bagagem", {"qBagagem": "um"}, 422, "REGRA_LEIAUTE", "qBagagem"),
            ("vinculacao_pagamento", {"nPag": "1"}, 422, "REGRA_LEIAUTE", "idTransacao"),
            (
                "cancelamento_vinculacao",
                {"nProtVincPgto": "123"},
                422,
                "REGRA_LEIAUTE",
                "nProtVincPgto",
            ),
            ("substituicao", {"x": "1"}, 422, "EVENTO_INEXISTENTE_NO_MODELO", "substituicao"),
            ("cancelamento", {"justificativa": "curta"}, 422, "REGRA_LEIAUTE", "justificativa"),
            ("alteracao_poltrona", {"poltrona": "007"}, 422, "REGRA_LEIAUTE", "poltrona"),
            ("fornecimento_nao_realizado", {"vIBS_cents": "8"}, 422, "REGRA_LEIAUTE", "vIBS_cents"),
        ],
    )
    async def test_evento_recusado_antes_de_enviar(
        self, cliente, tenant, transporte_falso, tipo, dados, status, codigo, trecho
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)

        resposta = await _evento(cliente, tenant, chave, tipo, **dados)

        assert resposta.status_code == status, resposta.text
        assert resposta.json()["codigo"] == codigo and trecho in str(resposta.json())
        assert enviados == []

    async def test_evento_de_bpe_sem_protocolo_e_recusado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_bpe(
                c.chave_do_envio(corpo), cstat="999", com_protocolo=False
            ),
        )
        chave = (await _emitir(cliente, tenant)).json()["chave"]
        resposta = await _evento(cliente, tenant, chave)
        assert (
            resposta.status_code == 409
            and resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        )

    async def test_consulta_que_grava_o_desfecho_durante_a_rede_nao_e_trocada(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A consulta trava o documento, não a chave do evento: se ela grava a prova do cancelamento enquanto este
        pedido espera a resposta (que então é 631), a prova fica e a resposta tardia não a troca."""
        chave = await _autorizado(cliente, tenant, transporte_falso)

        async def consulta_ganha(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            assinado = (await sessao_db.scalars(select(NfeEvento.xml_evento))).one().encode()
            retorno = desenvelopar(c.ret_evento(chave), servicos_soap.BPE_RECEPCAO_EVENTO)
            await sessao_db.execute(
                update(NfeEvento).values(
                    cstat="135",
                    protocolo_evento=c.PROTOCOLO_EVENTO,
                    proc_evento=evento.montar_proc(assinado, retorno).decode(),
                )
            )
            await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
            await sessao_db.commit()
            return c.ret_evento(chave, cstat="631", protocolo=None)

        transporte_falso["impl"] = consulta_ganha
        resposta = await _evento(cliente, tenant, chave)

        # O desfecho que a consulta gravou vale: a resposta tardia (631 sem prova) não o sobrescreve, e este pedido
        # responde que o evento já foi concluído.
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        sessao_db.expire_all()
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert registro.cstat == "135" and registro.protocolo_evento == c.PROTOCOLO_EVENTO
        assert registro.proc_evento is not None


class TestUfSemAutorizadorPublicado:
    """Contraprova do ponto 6: `SemFonteOficial` (QR Code sem autorizador na página oficial) vira 409, nunca 500, em
    toda rota que gera o bilhete."""

    @staticmethod
    def _goias() -> dict:
        endereco = {**c.emitente()["enderEmit"], "UF": "GO", "cMun": "5208707", "CEP": "74000000"}
        return c.emitente(enderEmit=endereco)

    @staticmethod
    def _viagem_em_goias() -> dict:
        documento = c.documento()
        documento["ide"].update(
            {"UFIni": "GO", "cMunIni": "5208707", "UFFim": "GO", "cMunFim": "5201108"}
        )
        return documento

    async def test_gerar_e_contingencia_pela_v1(self, cliente, tenant, sessao_db) -> None:
        gerado = await cliente.post(
            "/v1/bpe",
            json=_pedido(emitente=self._goias(), documento=self._viagem_em_goias()),
            headers=tenant["cabecalho"],
        )
        contingencia = await _emitir(
            cliente,
            tenant,
            emitente=self._goias(),
            documento=self._viagem_em_goias(),
            contingencia={
                "dhCont": c.MOMENTO.isoformat(),
                "xJust": "falha de comunicacao com o autorizador",
            },
        )

        assert gerado.status_code == 409, gerado.text
        assert gerado.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
        assert "GO" in gerado.json()["detail"]
        # Na emissão o endpoint da UF vem antes do número: sem autorizador cadastrado a recusa é a do endpoint, e nem
        # a contingência off-line gasta número com um bilhete que não teria como ser regularizado.
        assert contingencia.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "GO" in contingencia.json()["detail"]
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []

    async def test_simulacao_pela_v2(self, cliente, tenant) -> None:
        corpo = {
            "referencia": uuid.uuid4().hex,
            "ambiente": "simulacao",
            "calculo": {
                "id": str(uuid.uuid4()),
                "motor": "fiscal-engine:v1",
                "arredondamento": "nbr5891-half-even-v1",
            },
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": self._goias(),
            "documento": self._viagem_em_goias(),
        }
        resposta = await cliente.post(
            "/v2/bpe/documentos",
            json=corpo,
            headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


class TestEventoSerializadoPorBilhete:
    """Contraprova: a trava do evento é do bilhete (não do código do evento) e o estado é conferido depois dela."""

    async def test_cancelamento_durante_outro_evento_espera_a_trava_do_bilhete(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.core import idempotencia

        monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.3)
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[str] = []
        concorrente: dict = {}

        async def responde(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            tipo = c.pedido_do_envio(corpo).findtext(f"{NS}infEvento/{NS}tpEvento")
            enviados.append(tipo)
            if tipo == "110115" and not concorrente:
                # Durante a rede do não embarque, o cancelamento do mesmo bilhete chega.
                concorrente["resposta"] = await _evento(cliente, tenant, chave)
            return c.ret_evento(chave, tpEvento=tipo)

        transporte_falso["impl"] = responde
        embarque = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA
        )

        assert embarque.status_code == 200 and embarque.json()["aceito"] is True
        cancelamento = concorrente["resposta"]
        assert cancelamento.status_code == 409, cancelamento.text
        assert cancelamento.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert enviados == ["110115"]

    async def test_cancelamento_gravado_antes_da_trava_recusa_o_evento(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.bpe import servico

        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)
        original = servico.travar
        chamadas = {"n": 0}

        async def cancela_antes(db, tenant_id, chave_trava):
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                # Outra transação cancelou depois que a rota leu o documento e antes desta trava.
                await sessao_db.execute(
                    update(FiscalDocument).values(cancelado_em=datetime.now(UTC))
                )
                await sessao_db.commit()
            await original(db, tenant_id, chave_trava)

        monkeypatch.setattr(servico, "travar", cancela_antes)
        resposta = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert enviados == []
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []


class TestEventoUnicoComparaOPedido:
    """Contraprova: evento de sequência única não é dado como duplicado de outro conteúdo, e a tentativa pendente
    não tem o XML trocado."""

    async def test_registrado_com_outro_conteudo_e_recusado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)
        assert (await _evento(cliente, tenant, chave)).json()["aceito"] is True

        outro = await _evento(cliente, tenant, chave, justificativa="outra justificativa qualquer")
        igual = await _evento(cliente, tenant, chave)

        assert outro.status_code == 409, outro.text
        assert outro.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "outro conteúdo" in outro.json()["detail"]
        assert igual.status_code == 200 and igual.json()["duplicado"] is True
        assert len(enviados) == 1

    async def test_pendente_com_outro_conteudo_e_recusado_e_o_mesmo_reenvia_o_xml_gravado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        primeira = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA
        )
        assert primeira.status_code == 504
        gravado = (await sessao_db.scalars(select(NfeEvento.xml_evento))).one()

        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(chave, tpEvento="110115"),
            enviados=enviados,
        )
        outra = await _evento(
            cliente, tenant, chave, "nao_embarque", justificativa="outra justificativa qualquer"
        )
        assert outra.status_code == 409, outra.text
        assert outra.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert enviados == []
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento.xml_evento))).one() == gravado

        mesma = await _evento(cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA)
        assert mesma.status_code == 200 and mesma.json()["aceito"] is True
        # Reenviado igual: os bytes da tentativa que pode ter chegado ao autorizador, sem nova assinatura.
        assert etree.tostring(
            c.pedido_do_envio(enviados[0]["corpo"]), method="c14n", exclusive=True
        ) == etree.tostring(etree.fromstring(gravado.encode()), method="c14n", exclusive=True)


async def test_numeracao_concorrente_em_contextos_independentes_sem_repetir_nem_pular(
    tenant, sessao_db
) -> None:
    from app.main import criar_app

    async def gerar() -> int:
        async with AsyncClient(
            transport=ASGITransport(app=criar_app()), base_url="http://test"
        ) as http:
            resposta = await http.post("/v1/bpe", json=_pedido(), headers=tenant["cabecalho"])
            assert resposta.status_code == 200, resposta.text
            return int(etree.fromstring(resposta.content).findtext(f"{NS}infBPe/{NS}ide/{NS}nBP"))

    numeros = await asyncio.gather(*(gerar() for _ in range(5)))

    assert sorted(numeros) == [1, 2, 3, 4, 5]
    sessao_db.expire_all()
    gravados = (await sessao_db.scalars(select(FiscalDocument.numero))).all()
    assert sorted(int(n) for n in gravados) == [1, 2, 3, 4, 5]


def test_protocolo_de_16_digitos_nao_e_prova_nem_antes_do_xsd() -> None:
    """MOC BP-e 1.00b §8.5: o protocolo tem 15 dígitos; o de 16 (NFCom, NF3e) não autoriza este bilhete."""
    from app.bpe.autorizacao import interpretar_retorno

    chave = "4" * 44
    for protocolo, autorizada in ((c.PROTOCOLO, True), (c.PROTOCOLO + "1", False)):
        resultado = interpretar_retorno(
            desenvelopar(c.ret_bpe(chave, protocolo=protocolo), servicos_soap.BPE_RECEPCAO)
        )
        assert resultado.autorizada is autorizada


async def test_catalogo_oficial_carregado_pelo_importador_de_producao_atende_a_emissao(
    cliente, sessao_db, transporte_falso
) -> None:
    """Contraprova do ponto 8: as linhas do modelo 63 entram pelo caminho de produção
    (`python -m scripts.importar_catalogo data/endpoints_bpe_oficial.json --aplicar`: `carregar`, `validar_lote`,
    `planejar_endpoints_sefaz` e `aplicar_endpoints_sefaz`), não só pelo `cadastrar_endpoints` dos testes, e a
    emissão encontra a URL de recepção que a página oficial dá ao RS."""
    from pathlib import Path

    from app.catalogo import aplicar_endpoints_sefaz, planejar_endpoints_sefaz, validar_lote
    from scripts.importar_catalogo import carregar

    arquivo = Path(__file__).resolve().parent.parent / "data" / "endpoints_bpe_oficial.json"
    brutas = carregar(arquivo)
    validas, erros = validar_lote(brutas)
    assert erros == [] and len(validas) == len(brutas) == 50
    plano = await planejar_endpoints_sefaz(sessao_db, validas)
    await aplicar_endpoints_sefaz(sessao_db, plano, dry_run=False)
    await sessao_db.commit()
    esperada = next(
        r["url"]
        for r in brutas
        if (r["uf"], r["ambiente"], r["servico"]) == ("RS", "2", "BPeRecepcao")
    )
    dados = await c.tenant_bpe(cliente, sessao_db)
    enviados: list[dict] = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)),
        enviados=enviados,
    )

    resposta = await _emitir(cliente, dados)

    assert resposta.status_code == 200 and resposta.json()["autorizado"] is True, resposta.text
    assert [e["url"] for e in enviados] == [esperada]
    # Repetir a importação não duplica nem troca nada.
    assert len((await planejar_endpoints_sefaz(sessao_db, validas)).inalterado) == 50


async def test_evento_pendente_gravado_sem_det_evento_nao_derruba_o_pedido(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Contraprova do ponto 9 (mesma natureza): o XML do evento vem do banco; sem `detEvento` nenhum pedido é a
    repetição dele, e a resposta é 409, não 500."""
    chave = await _autorizado(cliente, tenant, transporte_falso)
    documento = await _documento(sessao_db, chave)
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110115",
            sequencia=1,
            xml_evento=f'<eventoBPe xmlns="{c.NS}" versao="1.00"><infEvento/></eventoBPe>',
        )
    )
    await sessao_db.commit()
    enviados: list[dict] = []
    _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)

    resposta = await _evento(cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA)

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO" and enviados == []


def _responde_o_enviado(chave: str, enviados: list[dict]):
    def responde(corpo: bytes) -> bytes:
        enviados.append({"corpo": corpo})
        inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
        return c.ret_evento(
            chave,
            tpEvento=inf.findtext(f"{NS}tpEvento"),
            nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
        )

    return responde


PAGAMENTO = {
    "nPag": "1",
    "idTransacao": "E1234567820261215ABC",
    "tpMeioPgto": "17",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "60701190",
}


class TestEventosDasNotasTecnicas:
    """Excesso de bagagem (NT 2020.001 v1.01) e vinculação do pagamento (NT 2026.001 v1.01), pela rota real."""

    async def test_excesso_de_bagagem_com_prova_e_sequencia(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=_responde_o_enviado(chave, enviados))

        primeira = await _evento(
            cliente, tenant, chave, "excesso_bagagem", qBagagem="2", vTotBag_cents=4550
        )
        segunda = await _evento(
            cliente, tenant, chave, "excesso_bagagem", qBagagem="1", vTotBag_cents=1000
        )

        assert primeira.status_code == 200, primeira.text
        assert (primeira.json()["tipo_evento"], primeira.json()["sequencia"]) == ("110117", 1)
        assert segunda.json()["sequencia"] == 2 and segunda.json()["comprovado"] is True
        pedido = c.pedido_do_envio(enviados[0]["corpo"])
        assert pedido.find(f"{NS}infEvento").get("Id") == f"ID110117{chave}01"
        detalhe = pedido.find(f".//{NS}evExcessoBagagem")
        assert [(etree.QName(n).localname, n.text) for n in detalhe] == [
            ("descEvento", "Excesso Bagagem"),
            ("nProt", c.PROTOCOLO),
            ("qBagagem", "2"),
            ("vTotBag", "45.50"),
        ]
        for registro in (await sessao_db.scalars(select(NfeEvento))).all():
            assert (
                erros_xsd(registro.proc_evento.encode(), "bpe-1.00/procEventoBPe_v1.00.xsd") == []
            )

    async def test_excesso_de_bagagem_com_nao_embarque_registrado_nao_sai(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=_responde_o_enviado(chave, enviados))
        await _evento(cliente, tenant, chave, "nao_embarque", justificativa=JUSTIFICATIVA)

        resposta = await _evento(
            cliente, tenant, chave, "excesso_bagagem", qBagagem="2", vTotBag_cents=4550
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "705" in resposta.json()["detail"] and len(enviados) == 1

    async def test_vinculacao_do_pagamento_e_o_cancelamento_dela(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=_responde_o_enviado(chave, enviados))

        vinculo = await _evento(cliente, tenant, chave, "vinculacao_pagamento", **PAGAMENTO)
        cancelado = await _evento(
            cliente,
            tenant,
            chave,
            "cancelamento_vinculacao",
            nProtVincPgto=c.PROTOCOLO_EVENTO,
        )

        assert vinculo.status_code == 200, vinculo.text
        assert (vinculo.json()["tipo_evento"], vinculo.json()["comprovado"]) == ("110300", True)
        assert (cancelado.json()["tipo_evento"], cancelado.json()["sequencia"]) == ("110301", 1)
        pgto = c.pedido_do_envio(enviados[0]["corpo"]).find(f".//{NS}evVincPgto/{NS}pgto")
        assert dict(pgto.attrib) == {"nPag": "1", "idTransacao": "E1234567820261215ABC"}
        assert [n.text for n in pgto] == ["17", "11222333000181", "60701190"]
        desc = c.pedido_do_envio(enviados[0]["corpo"]).findtext(f".//{NS}descEvento")
        assert desc == "Vinculação do Pagamento"
        cancelamento = c.pedido_do_envio(enviados[1]["corpo"])
        assert cancelamento.findtext(f".//{NS}nProtVincPgto") == c.PROTOCOLO_EVENTO
        # O BP-e continua autorizado: nenhum dos dois cancela o bilhete.
        situacao = await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])
        assert situacao.json()["autorizado"] is True

    async def test_vinculacao_pendente_com_outro_pgto_e_recusada(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (
            await _evento(cliente, tenant, chave, "vinculacao_pagamento", **PAGAMENTO)
        ).status_code == 504
        enviados: list[dict] = []
        _autorizador(transporte_falso, evento=_responde_o_enviado(chave, enviados))

        outro = await _evento(
            cliente, tenant, chave, "vinculacao_pagamento", **{**PAGAMENTO, "nPag": "2"}
        )
        mesmo = await _evento(cliente, tenant, chave, "vinculacao_pagamento", **PAGAMENTO)

        assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert mesmo.status_code == 200 and mesmo.json()["sequencia"] == 1
        assert len(enviados) == 1


def test_vigencia_da_vinculacao_pelo_dia_de_brasilia() -> None:
    """NT BP-e 2026.001 v1.01, cronograma: homologação 06/04/2026, produção 04/05/2026."""
    from datetime import timedelta, timezone

    from app.bpe import ErroBPe

    brasilia = timezone(timedelta(hours=-3))
    vinculo = evento.POR_TIPO["vinculacao_pagamento"]
    evento.exigir_vigencia(vinculo, tp_amb="2", momento=datetime(2026, 4, 6, 0, 0, tzinfo=brasilia))
    with pytest.raises(ErroBPe, match="implantado em 06/04/2026"):
        # 02:59 UTC do dia 6 ainda é dia 5 em Brasília.
        evento.exigir_vigencia(vinculo, tp_amb="2", momento=datetime(2026, 4, 6, 2, 59, tzinfo=UTC))
    with pytest.raises(ErroBPe, match="implantado em 04/05/2026"):
        evento.exigir_vigencia(
            evento.POR_TIPO["cancelamento_vinculacao"],
            tp_amb="1",
            momento=datetime(2026, 5, 3, 23, 59, tzinfo=brasilia),
        )
    # Evento do MOC não tem data de implantação a conferir.
    evento.exigir_vigencia(
        evento.POR_TIPO["cancelamento"], tp_amb="1", momento=datetime(2019, 1, 1, tzinfo=UTC)
    )


OUTRA_CHAVE = "43261211222333000181630010000000991123456780"


def _proc_do_cancelamento(chave: str) -> str:
    """`procEventoBPe` do cancelamento desta chave, como a consulta o lista (o pedido não é assinado aqui: o motor confere
    o leiaute e a identidade, não a assinatura do autorizador)."""
    from app.bpe import evento
    from app.core import servicos_soap
    from app.nfe.soap import desenvelopar

    retorno = desenvelopar(c.ret_evento(chave), servicos_soap.BPE_RECEPCAO_EVENTO)
    return evento.montar_proc(_evento_de_cancelamento(chave), retorno).decode().split("?>", 1)[1]


def _evento_de_cancelamento(chave: str) -> bytes:
    """O 110111 desta chave, montado e assinado com o certificado de teste do emitente."""
    from datetime import UTC, datetime

    from app.bpe import evento
    from app.certificates.cofre import CertificadoA1

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return evento.assinar(
        evento.montar(
            evento.POR_CODIGO["110111"],
            chave=chave,
            cnpj=chave[6:20],
            protocolo=c.PROTOCOLO,
            dados={"justificativa": "passageiro desistiu da viagem"},
            tp_amb="2",
            momento=datetime.now(UTC),
            sequencia=1,
        ),
        CertificadoA1.de_pfx(gerar_pfx(), SENHA),
    )


class TestRecusaEmDuvida:
    """A recusa da repetição de um evento sem resposta não diz se ele foi registrado (`app.core.retorno_de_evento`)."""

    async def test_sem_resposta_108_631_a_consulta_prova_a_primeira(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        enviados: list[bytes] = []
        respostas = [None, "108", "631"]

        def sefaz(corpo: bytes) -> bytes:
            enviados.append(corpo)
            cstat = respostas.pop(0)
            if cstat is None:
                raise TimeoutError("registrado no autorizador, resposta perdida")
            return c.ret_evento(chave, cstat=cstat, protocolo=None, tpEvento="110116")

        _autorizador(transporte_falso, evento=sefaz)
        assert (
            await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        ).status_code == 504
        sessao_db.expire_all()
        primeira = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento
        duvida = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        # A v1 nunca devolve a dúvida com status de sucesso: 504, como a queda.
        assert duvida.status_code == 504, duvida.text
        assert (duvida.json()["desfecho_pendente"], duvida.json()["cstat"]) == (True, "108")
        sessao_db.expire_all()
        linha = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (linha.cstat, linha.reservado_ate, linha.xml_evento) == (None, None, primeira)
        # O 631 fala da primeira: sem a prova, segue pendente, e a consulta traz a prova dela.
        assert (
            await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        ).status_code == 504
        retorno = desenvelopar(
            c.ret_evento(chave, tpEvento="110116"), servicos_soap.BPE_RECEPCAO_EVENTO
        )
        proc = evento.montar_proc(primeira.encode(), retorno).decode().split("?>", 1)[1]
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat="100", eventos=proc),
        )
        consultada = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        assert consultada.status_code == 200, consultada.text
        sessao_db.expire_all()
        [gravado] = (await sessao_db.scalars(select(NfeEvento))).all()
        assert (gravado.sequencia, gravado.protocolo_evento) == (1, c.PROTOCOLO_EVENTO)
        assert len(enviados) == 3 and respostas == []

    async def test_v1_a_consulta_solta_a_tentativa_que_nao_chegou(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """O evento caiu e não chegou; a repetição só recebe recusa. A consulta que mostra o bilhete autorizado e sem o
        evento, fora da janela, solta a tentativa; outro pedido recebe 409 com a ação certa até lá."""
        from datetime import timedelta

        chave = await _autorizado(cliente, tenant, transporte_falso)

        def cai(corpo: bytes) -> bytes:
            raise TimeoutError("não chegou")

        _autorizador(transporte_falso, evento=cai)
        assert (
            await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        ).status_code == 504
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(
                chave, cstat="290", protocolo=None, tpEvento="110116"
            ),
            consulta=lambda corpo: c.ret_cons_sit(chave, cstat="100"),
        )
        assert (await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")).json()[
            "desfecho_pendente"
        ] is True
        outro = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="16")
        assert (
            outro.status_code == 409
            and f"/v1/bpe/{chave}/consultar" in outro.json()["proxima_acao"]
        )
        consultar = f"/v1/bpe/{chave}/consultar"
        assert (await cliente.post(consultar, headers=tenant["cabecalho"])).status_code == 200
        sessao_db.expire_all()
        assert len((await sessao_db.scalars(select(NfeEvento))).all()) == 1, (
            "dentro da janela, fica"
        )
        await sessao_db.execute(
            update(NfeEvento).values(
                created_at=datetime.now(UTC) - timedelta(days=1),
                ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
            )
        )
        await sessao_db.commit()
        assert (await cliente.post(consultar, headers=tenant["cabecalho"])).status_code == 200
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []
        _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave, tpEvento="110116"))
        registrado = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="16")
        assert registrado.json()["comprovado"] is True, registrado.text

    async def test_a_consulta_descarta_com_o_documento_travado(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """O descarte da intenção ausente pela consulta da v1 acontece com o bilhete travado, de outra conexão: quem
        envia o evento espera (revisão fault4)."""
        from datetime import timedelta

        from tests.trava_do_documento import vigiar_o_descarte

        chave = await _autorizado(cliente, tenant, transporte_falso)

        def cai(corpo: bytes) -> bytes:
            raise TimeoutError("não chegou")

        _autorizador(transporte_falso, evento=cai)
        assert (
            await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        ).status_code == 504
        await sessao_db.execute(
            update(NfeEvento).values(
                created_at=datetime.now(UTC) - timedelta(days=1),
                ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
            )
        )
        await sessao_db.commit()
        vistos = vigiar_o_descarte(monkeypatch)
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="100"))
        assert (
            await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
        ).status_code == 200
        assert vistos == [True]
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []

    async def test_recusa_sem_duvida_anterior_continua_encerrando(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizado(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(
                chave, cstat="108", protocolo=None, tpEvento="110116"
            ),
        )
        recusada = await _evento(cliente, tenant, chave, "alteracao_poltrona", poltrona="15")
        assert recusada.status_code == 200, recusada.text
        assert (recusada.json()["cstat"], recusada.json()["aceito"]) == ("108", False)
        sessao_db.expire_all()
        assert [e.cstat for e in (await sessao_db.scalars(select(NfeEvento))).all()] == ["108"]


async def test_a_emissao_trava_o_contador_na_ordem(
    cliente, tenant, transporte_falso, gravador
) -> None:
    await _autorizado(cliente, tenant, transporte_falso)
    gravador.conferir_o_contador()
