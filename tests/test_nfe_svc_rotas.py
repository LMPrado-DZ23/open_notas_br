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
from app.core.resiliencia import chave_sefaz, registro_padrao
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select, update

from notasbr.chave import montar_chave
from tests.contrato_v2_comum import situacao
from tests.nfe_comum import NS, retorno_evento, retorno_stat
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
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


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
        return retorno_evento(chave=chave.group(1).decode(), tipo=tipo.group(1).decode())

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
        assert registro_padrao.obter(chave_sefaz(svc, "autorizacao"))._falhas == 1
        assert registro_padrao.obter(chave_sefaz(uf, "autorizacao"))._falhas == 0

    async def test_uf_na_svc_diferente_da_que_a_pagina_diz_no_ambiente_e_501_sem_enviar(
        self, cliente, tenant_pronto, catalogo, sefaz
    ) -> None:
        """PI: SVC-AN em produção e SVC-RS em homologação (páginas oficiais). `tpEmis` 6 em homologação não vai à SVC-RS."""
        pedido = _pedido("GO", "6")
        for parte in ("emitente", "destinatario"):
            pedido[parte]["uf"] = "PI"
            pedido[parte]["codigo_municipio"] = "2211001"
        resposta = await cliente.post("/v1/nfe/emitir", json=pedido, headers=_cab(tenant_pronto))
        assert resposta.status_code == 501, resposta.text
        assert "SVC-RS" in resposta.json()["detail"]
        assert sefaz.enviados == []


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
        assert registro_padrao.obter(chave_sefaz(svc, "consulta"))._falhas == 0
        # o circuito da UF nem foi criado para esta consulta
        assert chave_sefaz(uf, "consulta") not in _circuitos()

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
        sefaz.situacao = situacao(documento.chave, cstat="217")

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
        assert registro_padrao.obter(chave_sefaz("GO", "consulta"))._falhas == 0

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
        assert chave_sefaz(svc, "evento") in _circuitos()
        assert chave_sefaz(uf, "evento") not in _circuitos()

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
        assert chave_sefaz(uf, "evento") in _circuitos()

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
         ("6", "65", None), ("7", "57", None)],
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

    async def test_linha_sem_autorizador_vale_e_com_outro_e_recusada(
        self, sessao_db, catalogo
    ) -> None:
        await sessao_db.execute(
            update(WebserviceSefaz)
            .where(
                WebserviceSefaz.uf == "GO",
                WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC,
                WebserviceSefaz.ambiente == "2",
            )
            .values(autorizador=None)
        )
        await sessao_db.commit()
        url = await roteamento.url_na_svc(
            sessao_db,
            svc="SVC-AN",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC,
            rotulo="consulta",
        )
        assert url == _url_svc("SVC-RS", "2", "NFeConsultaProtocoloSVC")
