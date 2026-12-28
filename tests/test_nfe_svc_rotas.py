"""NF-e autorizada na SVC: consulta e cancelamento vão à SVC que a autorizou, pelas rotas reais.

MOC 7.0 Anexo III §2.1.3.4 (`sources/oficiais/insumos-2026-12-03/nfe/manuais/Anexo-III-Manual-de-Contingncia-NF-e.pdf`):
c) o cancelamento 110111 na SVC está sempre disponível, só para a NF-e que a própria SVC autorizou; d) CC-e e outros
eventos a SVC não atende; e) inutilização não; f) a consulta da situação está sempre disponível para a NF-e da SVC.
O ambiente normal da UF é justamente o que está fora do ar quando se usa a SVC.

O catálogo é o da carga (`data/endpoints_nfe_oficial.json` com as linhas da SVC, e `data/endpoints_an.json`). O
transporte é simulado e registra (tipo de envelope, URL); nenhum endereço é chamado. O endereço esperado vem do dado
extraído da página, não da linha carregada.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest
from app.contingencia import svc as roteamento
from app.core.catalogo_erros import ErroDeCliente
from app.core.resiliencia import chave_sefaz, registro_padrao
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, func, select, update

from notasbr.chave import montar_chave
from tests.contrato_v2_comum import evento_enviado, ret_evento, situacao
from tests.nfe_comum import NS, ecoar, habilitar_producao, retorno_evento, retorno_stat
from tests.test_contingencia_nfce import autorizar_com_protocolo_completo
from tests.test_contingencia_nfe import CONTINGENCIA
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_nfe_eventos_endpoints_rotas import catalogo

__all__ = ["catalogo"]

RAIZ = Path(__file__).resolve().parent.parent
CNPJ = "11222333000181"
ROTULO = {
    "NFeAutorizacaoSVC": "NFeAutorizacao",
    "NFeConsultaProtocoloSVC": "NfeConsultaProtocolo",
    "NFeRecepcaoEventoSVC": "RecepcaoEvento",
    "NFeStatusServicoSVC": "NfeStatusServico",
}
NORMAL = {
    "consulta": "NfeConsultaProtocolo",
    "evento": "RecepcaoEvento",
    "autorizacao": "NFeAutorizacao",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos(monkeypatch) -> None:
    """Registro vazio por teste: `resetar` fecha os circuitos, mas os nomes deixados por outros testes ficam."""
    monkeypatch.setattr(registro_padrao, "_circuitos", {})


def _dado() -> dict:
    return json.loads((RAIZ / "data" / "nfe_servicos_oficial.json").read_text(encoding="utf-8"))


def _url_svc(svc: str, ambiente: str, servico: str) -> str:
    achadas = [
        s["url"]
        for s in _dado()["servicos"]
        if s["modelo"] == "55"
        and s["autorizador"] == svc
        and s["ambiente"] == ambiente
        and s["servico"] == ROTULO[servico]
    ]
    assert len(achadas) == 1
    return achadas[0]


def _url_normal(uf: str, ambiente: str, servico: str) -> str:
    autorizador = _dado()["uf_autorizador"][uf]
    achadas = [
        s["url"]
        for s in _dado()["servicos"]
        if s["modelo"] == "55"
        and s["autorizador"] == autorizador
        and s["ambiente"] == ambiente
        and s["servico"] == NORMAL[servico]
    ]
    assert len(achadas) == 1
    return achadas[0]


#: UF -> (tpEmis, SVC) em homologação e produção para as duas UF do teste.
CASOS = {"GO": ("7", "SVC-RS", "5208707"), "MG": ("6", "SVC-AN", "3106200")}


def _pedido(uf: str, tp_emis: str) -> dict:
    pedido = json.loads(json.dumps(PEDIDO))
    for parte in ("emitente", "destinatario"):
        pedido[parte]["uf"] = uf
        pedido[parte]["codigo_municipio"] = CASOS[uf][2]
    pedido.update({"tipo_emissao": tp_emis, "contingencia": CONTINGENCIA} if tp_emis != "1" else {})
    return pedido


def _cab(tenant_pronto) -> dict:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": f"svc-{uuid.uuid4().hex}"}


class Sefaz:
    """Transporte falso: classifica o envelope pelo corpo e registra (tipo, URL)."""

    def __init__(self) -> None:
        self.enviados: list[tuple[str, str]] = []
        self.autorizacao: str = "autoriza"  # ou "cai"
        self.situacao: bytes | None = None
        self.evento_cstat = "135"
        self.eventos: list[str] = []

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consStatServ" in corpo:
            self.enviados.append(("status", url))
            return retorno_stat(
                "<tpAmb>2</tpAmb><cStat>107</cStat><xMotivo>Servico SVC em Operacao</xMotivo>"
            )
        if b"<enviNFe" in corpo:
            self.enviados.append(("autorizacao", url))
            if self.autorizacao == "cai":
                raise TimeoutError("sem resposta")
            return await autorizar_com_protocolo_completo(url=url, corpo=corpo, timeout_s=timeout_s)
        if b"<consSitNFe" in corpo:
            self.enviados.append(("consulta", url))
            assert self.situacao is not None
            return self.situacao
        self.enviados.append(("evento", url))
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        tipo = re.search(rb"<tpEvento>(\d{6})</tpEvento>", corpo)
        assert chave is not None and tipo is not None
        self.eventos.append(evento_enviado(corpo))
        return ecoar(retorno_evento(chave=chave.group(1).decode(), cstat=self.evento_cstat), corpo)

    def tipos(self) -> list[str]:
        return [tipo for tipo, _ in self.enviados]

    def urls(self) -> list[str]:
        return [url for _, url in self.enviados]


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falso = Sefaz()
    transporte_falso["impl"] = falso
    return falso


async def _emitir_na_svc(cliente, tenant_pronto, uf: str) -> dict:
    tp_emis = CASOS[uf][0]
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido(uf, tp_emis), headers=_cab(tenant_pronto)
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["chave"][34] == tp_emis
    return resposta.json()


def _protocolo(documento: FiscalDocument) -> str:
    raiz = etree.fromstring(documento.xml_assinado.encode())
    digest = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
    return (
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVC</verAplic>'
        f"<chNFe>{documento.chave}</chNFe><dhRecbto>2026-12-13T10:00:00-03:00</dhRecbto>"
        f"<nProt>135260000000042</nProt><digVal>{digest}</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


class TestEmissaoNaSvc:
    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_status_e_autorizacao_vao_a_svc_da_uf_nunca_a_sefaz_da_uf(
        self, uf, cliente, tenant_pronto, catalogo, sefaz
    ) -> None:
        _, svc, _ = CASOS[uf]
        await _emitir_na_svc(cliente, tenant_pronto, uf)
        assert sefaz.enviados == [
            ("status", _url_svc(svc, "2", "NFeStatusServicoSVC")),
            ("autorizacao", _url_svc(svc, "2", "NFeAutorizacaoSVC")),
        ]
        assert _url_normal(uf, "2", "autorizacao") not in sefaz.urls()

    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_svc_que_cai_sem_resposta_e_504_e_o_circuito_e_o_da_svc(
        self, uf, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        _, svc, _ = CASOS[uf]
        sefaz.autorizacao = "cai"
        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_pedido(uf, CASOS[uf][0]), headers=_cab(tenant_pronto)
        )
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert sefaz.urls() == [
            _url_svc(svc, "2", "NFeStatusServicoSVC"),
            _url_svc(svc, "2", "NFeAutorizacaoSVC"),
        ]
        assert (
            registro_padrao.obter(
                chave_sefaz(svc, "autorizacao", ambiente="2", modelo="55")
            )._falhas
            == 1
        )
        assert (
            registro_padrao.obter(chave_sefaz(uf, "autorizacao", ambiente="2", modelo="55"))._falhas
            == 0
        )

    @pytest.mark.parametrize(
        ("uf", "municipio", "ambiente", "tp_emis", "svc"),
        [
            # PI: a página de produção o põe na SVC-AN e a de homologação na SVC-RS.
            ("PI", "2211001", "2", "7", "SVC-RS"),
            ("PI", "2211001", "1", "6", "SVC-AN"),
            # MG não diverge: SVC-AN nos dois ambientes.
            ("MG", "3106200", "2", "6", "SVC-AN"),
            ("MG", "3106200", "1", "6", "SVC-AN"),
        ],
    )
    async def test_emite_na_svc_que_a_pagina_do_ambiente_diz(
        self,
        uf,
        municipio,
        ambiente,
        tp_emis,
        svc,
        cliente,
        tenant_pronto,
        catalogo,
        sefaz,
        sessao_db,
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
        pedido = _pedido("GO", tp_emis)
        pedido["ambiente"] = ambiente
        for parte in ("emitente", "destinatario"):
            pedido[parte]["uf"] = uf
            pedido[parte]["codigo_municipio"] = municipio

        resposta = await cliente.post("/v1/nfe/emitir", json=pedido, headers=_cab(tenant_pronto))

        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["contingencia"]["autorizador"] == svc
        assert sefaz.enviados == [
            ("status", _url_svc(svc, ambiente, "NFeStatusServicoSVC")),
            ("autorizacao", _url_svc(svc, ambiente, "NFeAutorizacaoSVC")),
        ]

    @pytest.mark.parametrize(
        ("ambiente", "tp_emis", "svc_certa"), [("2", "6", "SVC-RS"), ("1", "7", "SVC-AN")]
    )
    async def test_pi_com_o_tpemis_da_outra_svc_do_ambiente_e_422_sem_enviar_nem_gastar_numero(
        self, ambiente, tp_emis, svc_certa, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
        pedido = _pedido("GO", tp_emis)
        pedido["ambiente"] = ambiente
        for parte in ("emitente", "destinatario"):
            pedido[parte]["uf"] = "PI"
            pedido[parte]["codigo_municipio"] = "2211001"
        resposta = await cliente.post("/v1/nfe/emitir", json=pedido, headers=_cab(tenant_pronto))
        assert resposta.status_code == 422, resposta.text
        assert svc_certa in resposta.json()["detail"]
        assert sefaz.enviados == []
        # Nenhum número gasto: nem documento, nem fatura, nem contador de numeração.
        for tabela in (FiscalDocument, Invoice, NumeracaoIdentidade):
            assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0, tabela


class TestConsultaNaSvc:
    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_situacao_da_nfe_da_svc_vai_a_svc_e_o_circuito_e_o_dela(
        self, uf, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        _, svc, _ = CASOS[uf]
        sefaz.autorizacao = "cai"
        await cliente.post(
            "/v1/nfe/emitir", json=_pedido(uf, CASOS[uf][0]), headers=_cab(tenant_pronto)
        )
        documento = await sessao_db.scalar(select(FiscalDocument))
        sefaz.enviados.clear()
        sefaz.situacao = situacao(documento.chave, protocolo=_protocolo(documento))

        resposta = await cliente.get(
            f"/v1/nfe/{documento.chave}/situacao?uf={uf}", headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizada"] is True
        assert sefaz.enviados == [("consulta", _url_svc(svc, "2", "NFeConsultaProtocoloSVC"))]
        assert _url_normal(uf, "2", "consulta") not in sefaz.urls()
        assert (
            registro_padrao.obter(chave_sefaz(svc, "consulta", ambiente="2", modelo="55"))._falhas
            == 0
        )
        # o circuito da UF nem foi criado para esta consulta
        assert chave_sefaz(uf, "consulta", ambiente="2", modelo="55") not in _circuitos()

    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_reconciliacao_na_svc_que_autoriza_grava_o_protocolo(
        self, uf, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        _, svc, _ = CASOS[uf]
        sefaz.autorizacao = "cai"
        await cliente.post(
            "/v1/nfe/emitir", json=_pedido(uf, CASOS[uf][0]), headers=_cab(tenant_pronto)
        )
        documento = await sessao_db.scalar(select(FiscalDocument))
        assert documento.protocolo is None
        sefaz.enviados.clear()
        sefaz.situacao = situacao(documento.chave, protocolo=_protocolo(documento))

        resposta = await cliente.post(
            f"/v1/nfe/{documento.chave}/reconciliar?uf={uf}", headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizada"] is True
        assert sefaz.enviados == [("consulta", _url_svc(svc, "2", "NFeConsultaProtocoloSVC"))]
        await sessao_db.refresh(documento)
        assert documento.protocolo == "135260000000042"

    async def test_producao_da_svc_vai_a_url_de_producao_da_svc(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        await _emitir_na_svc(cliente, tenant_pronto, "MG")
        documento = await sessao_db.scalar(select(FiscalDocument))
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.id == documento.id)
            .values(ambiente="producao")
        )
        await sessao_db.commit()
        sefaz.enviados.clear()
        retorno = situacao(documento.chave, cstat="217")
        assert retorno.count(b"<tpAmb>2</tpAmb>") == 1
        sefaz.situacao = retorno.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")

        resposta = await cliente.get(
            f"/v1/nfe/{documento.chave}/situacao?uf=MG", headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert sefaz.enviados == [("consulta", _url_svc("SVC-AN", "1", "NFeConsultaProtocoloSVC"))]
        assert sefaz.urls() != [_url_svc("SVC-AN", "2", "NFeConsultaProtocoloSVC")]

    async def test_nfe_normal_continua_na_sefaz_da_uf(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_pedido("GO", "1"), headers=_cab(tenant_pronto)
        )
        assert resposta.status_code == 201, resposta.text
        chave = resposta.json()["chave"]
        assert chave[34] == "1"
        sefaz.enviados.clear()
        sefaz.situacao = situacao(chave, cstat="217")
        consulta = await cliente.get(
            f"/v1/nfe/{chave}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert consulta.status_code == 200
        assert sefaz.enviados == [("consulta", _url_normal("GO", "2", "consulta"))]
        assert (
            registro_padrao.obter(chave_sefaz("GO", "consulta", ambiente="2", modelo="55"))._falhas
            == 0
        )

    async def test_sem_linha_da_svc_a_consulta_e_501_dizendo_que_e_da_svc(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        await _emitir_na_svc(cliente, tenant_pronto, "GO")
        documento = await sessao_db.scalar(select(FiscalDocument))
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC
            )
        )
        await sessao_db.commit()
        sefaz.enviados.clear()
        resposta = await cliente.get(
            f"/v1/nfe/{documento.chave}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501
        assert "SVC-RS" in resposta.json()["detail"] and "tpEmis 7" in resposta.json()["detail"]
        assert sefaz.enviados == []


def _circuitos() -> set[str]:
    return set(registro_padrao._circuitos)


class TestCancelamentoNaSvc:
    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_cancelamento_da_nfe_da_svc_vai_a_svc_e_o_circuito_e_o_dela(
        self, uf, cliente, tenant_pronto, catalogo, sefaz
    ) -> None:
        _, svc, _ = CASOS[uf]
        emitida = await _emitir_na_svc(cliente, tenant_pronto, uf)
        sefaz.enviados.clear()

        resposta = await cliente.post(
            f"/v1/nfe/{emitida['chave']}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["tipo_evento"] == "110111"
        assert sefaz.enviados == [("evento", _url_svc(svc, "2", "NFeRecepcaoEventoSVC"))]
        assert _url_normal(uf, "2", "evento") not in sefaz.urls()
        assert chave_sefaz(svc, "evento", ambiente="2", modelo="55") in _circuitos()
        assert chave_sefaz(uf, "evento", ambiente="2", modelo="55") not in _circuitos()

    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_573_da_svc_e_provado_pela_consulta_na_propria_svc(
        self, uf, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        """O evento já estava registrado na SVC: a prova está nela, e a SEFAZ da UF (fora do ar) não é chamada."""
        _, svc, _ = CASOS[uf]
        chave = (await _emitir_na_svc(cliente, tenant_pronto, uf))["chave"]
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == chave)
        )
        sefaz.evento_cstat = "573"
        sefaz.situacao = situacao(chave, cstat="100", protocolo=_protocolo(documento))
        corpo = {"justificativa": "Cliente desistiu da compra antes da entrega"}
        rota, cabecalho = f"/v1/nfe/{chave}/cancelar", tenant_pronto["cabecalho"]

        sem_prova = await cliente.post(rota, json=corpo, headers=cabecalho)
        assert sem_prova.json()["cancelamento_a_confirmar"] is True, sem_prova.text

        registrado = sefaz.eventos[0] + ret_evento(chave, nprot="135260000000077")
        sefaz.situacao = situacao(
            chave, cstat="101", protocolo=_protocolo(documento), eventos=(registrado,)
        )
        sefaz.enviados.clear()
        provado = await cliente.post(rota, json=corpo, headers=cabecalho)

        assert provado.status_code == 200, provado.text
        assert provado.json()["cancelamento_a_confirmar"] is False
        assert provado.json()["protocolo"] == "135260000000077"
        assert sefaz.enviados == [
            ("evento", _url_svc(svc, "2", "NFeRecepcaoEventoSVC")),
            ("consulta", _url_svc(svc, "2", "NFeConsultaProtocoloSVC")),
        ]

    async def test_573_sem_consulta_da_svc_no_catalogo_fica_a_confirmar(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        chave = (await _emitir_na_svc(cliente, tenant_pronto, "GO"))["chave"]
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC
            )
        )
        await sessao_db.commit()
        sefaz.evento_cstat = "573"
        sefaz.enviados.clear()
        resposta = await cliente.post(
            f"/v1/nfe/{chave}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.json()["cancelamento_a_confirmar"] is True, resposta.text
        assert sefaz.tipos() == ["evento"]

    @pytest.mark.parametrize("uf", sorted(CASOS))
    async def test_carta_de_correcao_da_nfe_da_svc_continua_no_autorizador_normal(
        self, uf, cliente, tenant_pronto, catalogo, sefaz
    ) -> None:
        """Anexo III §2.1.3.4 d): a SVC não atende CC-e."""
        emitida = await _emitir_na_svc(cliente, tenant_pronto, uf)
        sefaz.enviados.clear()

        resposta = await cliente.post(
            f"/v1/nfe/{emitida['chave']}/carta-correcao",
            json={"correcao": "Correcao do endereco de entrega do destinatario"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert sefaz.enviados == [("evento", _url_normal(uf, "2", "evento"))]
        assert chave_sefaz(uf, "evento", ambiente="2", modelo="55") in _circuitos()

    async def test_nfe_normal_cancela_no_autorizador_normal(
        self, cliente, tenant_pronto, catalogo, sefaz
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_pedido("GO", "1"), headers=_cab(tenant_pronto)
        )
        chave = resposta.json()["chave"]
        sefaz.enviados.clear()
        cancelada = await cliente.post(
            f"/v1/nfe/{chave}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )
        assert cancelada.status_code == 200, cancelada.text
        assert sefaz.enviados == [("evento", _url_normal("GO", "2", "evento"))]

    async def test_producao_cancela_na_url_de_producao_da_svc(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
        emitida = await _emitir_na_svc(cliente, tenant_pronto, "GO")
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == emitida["chave"])
            .values(ambiente="producao")
        )
        await sessao_db.commit()
        sefaz.enviados.clear()
        resposta = await cliente.post(
            f"/v1/nfe/{emitida['chave']}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert sefaz.enviados == [("evento", _url_svc("SVC-RS", "1", "NFeRecepcaoEventoSVC"))]

    async def test_uf_atendida_por_outra_svc_no_ambiente_e_501_sem_enviar(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        """PI em homologação é da SVC-RS; chave com tpEmis 6 (SVC-AN) não vai ao endereço da SVC-RS."""
        chave = montar_chave(
            c_uf="22",
            aamm="2612",
            cnpj=CNPJ,
            modelo="55",
            serie=1,
            numero=1,
            tp_emis="6",
            c_nf="00000001",
        )
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        xml = (
            f'<NFe xmlns="{NS}"><infNFe Id="NFe{chave}" versao="4.00"><emit><CNPJ>{CNPJ}</CNPJ>'
            "<xNome>E</xNome><enderEmit><xLgr>R</xLgr><nro>1</nro><xMun>M</xMun><UF>PI</UF></enderEmit></emit>"
            "</infNFe></NFe>"
        )
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant_id,
                tipo_documento="nfe",
                ambiente="homologacao",
                chave=chave,
                numero="1",
                serie="1",
                codigo_status="AUTORIZADA",
                protocolo="135260000000001",
                xml_assinado=xml,
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{chave}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 501, resposta.text
        assert "PI" in resposta.json()["detail"] and "SVC-RS" in resposta.json()["detail"]
        assert sefaz.enviados == []


class TestRoteamentoPelaChave:
    @pytest.mark.parametrize(
        ("tp_emis", "modelo", "esperado"),
        [("6", "55", "SVC-AN"), ("7", "55", "SVC-RS"), ("1", "55", None), ("4", "55", None),
         ("6", "65", None), ("7", "57", "SVC-RS"), ("8", "67", "SVC-SP"), ("6", "57", None)],
    )  # fmt: skip
    def test_svc_da_chave(self, tp_emis, modelo, esperado) -> None:
        chave = montar_chave(
            c_uf="52",
            aamm="2612",
            cnpj=CNPJ,
            modelo=modelo,
            serie=1,
            numero=1,
            tp_emis=tp_emis,
            c_nf="00000001",
        )
        assert roteamento.svc_da_chave(chave) == esperado

    async def test_destino_na_svc_so_para_nf_e(self) -> None:
        """Regra única de `svc_da_chave` (NF-e, CT-e e CT-e OS); a consulta e o evento daqui são só da NF-e."""
        from app.db.models.webservice_sefaz import ServicoSefaz

        chave_cte = montar_chave(
            c_uf="52",
            aamm="2612",
            cnpj=CNPJ,
            modelo="57",
            serie=1,
            numero=1,
            tp_emis="7",
            c_nf="00000001",
        )
        destino = await roteamento.destino_da_chave(
            None,
            chave=chave_cte,
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        )
        assert destino is None

    @pytest.mark.parametrize("chave", ["", "123", "x" * 44, "6" * 43])
    def test_chave_invalida_nao_e_da_svc(self, chave) -> None:
        assert roteamento.svc_da_chave(chave) is None

    async def test_chave_normal_nao_tem_destino_na_svc(self, sessao_db, catalogo) -> None:
        chave = montar_chave(
            c_uf="52",
            aamm="2612",
            cnpj=CNPJ,
            modelo="55",
            serie=1,
            numero=1,
            tp_emis="1",
            c_nf="00000001",
        )
        assert (
            await roteamento.destino_da_chave(
                sessao_db,
                chave=chave,
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            )
            is None
        )

    async def test_linha_sem_autorizador_e_recusada_e_pede_recarregar_os_enderecos(
        self, sessao_db, catalogo
    ) -> None:
        await _sem_autorizador(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC)
        with pytest.raises(ErroDeCliente) as erro:
            await roteamento.url_na_svc(
                sessao_db,
                svc="SVC-AN",
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC,
                rotulo="consulta",
            )
        assert erro.value.codigo.name == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "não diz qual SVC" in erro.value.detalhe
        assert "importar_catalogo data/endpoints_nfe_oficial.json" in erro.value.detalhe

    async def test_linha_de_outra_svc_e_recusada_e_a_da_svc_certa_vale(
        self, sessao_db, catalogo
    ) -> None:
        argumentos = {
            "uf": "GO",
            "ambiente": "2",
            "servico": ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC,
            "rotulo": "consulta",
        }
        with pytest.raises(ErroDeCliente, match="atendida pela SVC-RS"):
            await roteamento.url_na_svc(sessao_db, svc="SVC-AN", **argumentos)
        assert await roteamento.url_na_svc(sessao_db, svc="SVC-RS", **argumentos) == _url_svc(
            "SVC-RS", "2", "NFeConsultaProtocoloSVC"
        )


async def _sem_autorizador(sessao_db, *servicos: ServicoSefaz) -> None:
    await sessao_db.execute(
        update(WebserviceSefaz)
        .where(WebserviceSefaz.servico.in_(servicos), WebserviceSefaz.modelo == "55")
        .values(autorizador=None)
    )
    await sessao_db.commit()


@pytest.fixture
def sem_certificado_aberto(monkeypatch):
    """Falha o teste se a rota chegar a abrir o certificado do tenant (a recusa tem de vir antes)."""
    from app.certificates import service as certificados

    async def nao_abrir(*args, **kwargs):
        raise AssertionError("certificado aberto antes de recusar a linha sem autorizador")

    monkeypatch.setattr(certificados, "abrir_para_uso", nao_abrir)


class TestLinhaSemAutorizador:
    """Linha dos serviços `*SVC` sem `autorizador` não é conferível: 501 antes de certificado, número e rede."""

    @pytest.mark.parametrize(
        "servico", [ServicoSefaz.NFE_AUTORIZACAO_SVC, ServicoSefaz.NFE_STATUS_SVC]
    )
    async def test_emissao_recusa_antes_de_abrir_certificado_gastar_numero_ou_chamar_a_rede(
        self, servico, cliente, tenant_pronto, catalogo, sefaz, sessao_db, sem_certificado_aberto
    ) -> None:
        await _sem_autorizador(sessao_db, servico)
        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_pedido("GO", "7"), headers=_cab(tenant_pronto)
        )
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "recarregue os endereços" in resposta.json()["detail"]
        assert sefaz.enviados == []
        assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0
        assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 0

    async def test_cancelamento_recusa_antes_de_abrir_certificado_ou_chamar_a_rede(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db, monkeypatch
    ) -> None:
        emitida = await _emitir_na_svc(cliente, tenant_pronto, "GO")
        await _sem_autorizador(sessao_db, ServicoSefaz.NFE_RECEPCAO_EVENTO_SVC)
        sefaz.enviados.clear()
        from app.certificates import service as certificados

        async def nao_abrir(*args, **kwargs):
            raise AssertionError("certificado aberto")

        monkeypatch.setattr(certificados, "abrir_para_uso", nao_abrir)
        resposta = await cliente.post(
            f"/v1/nfe/{emitida['chave']}/cancelar",
            json={"justificativa": "Cliente desistiu da compra antes da entrega"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501, resposta.text
        assert "recarregue os endereços" in resposta.json()["detail"]
        assert sefaz.enviados == []

    async def test_consulta_recusa_sem_chamar_a_rede(
        self, cliente, tenant_pronto, catalogo, sefaz, sessao_db
    ) -> None:
        emitida = await _emitir_na_svc(cliente, tenant_pronto, "GO")
        await _sem_autorizador(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC)
        sefaz.enviados.clear()
        resposta = await cliente.get(
            f"/v1/nfe/{emitida['chave']}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501, resposta.text
        assert "recarregue os endereços" in resposta.json()["detail"]
        assert sefaz.enviados == []
