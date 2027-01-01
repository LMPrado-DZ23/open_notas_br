"""`/v2/nfcom/documentos`: a NFCom no contrato v2 do DZ23, com cada ONB aplicável citado no teste que o prova.

Rota real, PostgreSQL real; o autorizador é o simulador em processo (`simulacao`) ou o transporte falso
(`homologacao`). Nada sai da máquina.
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from sqlalchemy import select, update

from tests import nfcom_comum as c
from tests.golden_pdf import faixa_em_toda_folha
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
JUSTIFICATIVA = {"justificativa": "erro de faturamento do periodo"}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def pedido(**extra) -> dict:
    corpo = {
        "referencia": uuid.uuid4().hex,
        "ambiente": "simulacao",
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "emitente": c.emitente(),
        "documento": c.documento(),
    }
    corpo.update(extra)
    return corpo


async def _emitir(cliente, tenant, corpo, *, chave_idempotencia: str | None = None):
    return await cliente.post(
        "/v2/nfcom/documentos",
        json=corpo,
        headers={
            **tenant["cabecalho"],
            "Idempotency-Key": chave_idempotencia or corpo["referencia"],
        },
    )


def _autorizador(estado, resposta):
    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return resposta(corpo)

    estado["impl"] = responder


class TestEmissaoComProva:
    async def test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        resposta = await _emitir(cliente, tenant, corpo)

        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["modelo"] == "nfcom" and saida["estado"] == "autorizado"
        assert saida["autoridade"] == "simulador" and saida["ambiente"] == "simulacao"
        assert saida["leiaute"] == {
            "versao": "1.00",
            "pacote": "PL_NFCOM_1.00 NT2026.005 RTC SN 1.01",
        }
        prova = saida["prova"]
        assert (
            prova["cStat"] == "100" and len(prova["nProt"]) == 16 and prova["nProt"].startswith("9")
        )
        assert prova["chave"][20:22] == "62" and prova["tpAmb"] == "2" and prova["dhRecbto"]
        assert saida["numero"] == 1 and saida["serie"] == 1 and saida["calculo"] == corpo["calculo"]
        # ONB-060: um aviso por mudança de estado (recebido -> autorizado), com sequência crescente.
        assert (await sessao_db.scalars(select(DocumentoV2))).one().sequencia_aviso == 1

    async def test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag(self, cliente, tenant) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)

        xml = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
        )

        assert xml.status_code == 200
        assert erros_xsd(xml.content, "nfcom-1.00/procNFCom_v1.00.xsd") == []
        assert xml.headers["x-sha256"] in xml.headers["etag"]
        consulta = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert consulta.json()["estado"] == "autorizado"

    async def test_onb_051_pdf_danfecom_com_marca_de_simulacao_e_304(self, cliente, tenant) -> None:
        from pypdf import PdfReader

        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        rota = f"/v2/nfcom/documentos/{corpo['referencia']}/pdf"

        pdf = await cliente.get(rota, headers=tenant["cabecalho"])

        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        import io

        texto = "".join(
            pagina.extract_text() for pagina in PdfReader(io.BytesIO(pdf.content)).pages
        )
        assert faixa_em_toda_folha(pdf.content) and "DOCUMENTO AUXILIAR DA NOTA FISCAL" in texto
        nao_mudou = await cliente.get(
            rota, headers={**tenant["cabecalho"], "If-None-Match": pdf.headers["etag"]}
        )
        assert nao_mudou.status_code == 304


class TestIdempotencia:
    async def test_onb_020_mesma_referencia_mesmo_corpo_devolve_o_mesmo(
        self, cliente, tenant
    ) -> None:
        corpo = pedido()
        primeira = await _emitir(cliente, tenant, corpo)
        segunda = await _emitir(cliente, tenant, corpo)

        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["chave"] == primeira.json()["chave"]

    async def test_onb_020_outro_corpo_e_conflito_e_cabecalho_divergente(
        self, cliente, tenant
    ) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        outro = {**corpo, "serie": 2}

        assert (await _emitir(cliente, tenant, outro)).json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        divergente = await _emitir(cliente, tenant, pedido(), chave_idempotencia="x" * 32)
        assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"

    async def test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero(
        self, cliente, tenant
    ) -> None:
        rejeitada = pedido(cenario_simulacao="rejeitar")
        saida = (await _emitir(cliente, tenant, rejeitada)).json()
        assert saida["estado"] == "rejeitado" and saida["rejeicao"]["cStat"] == "999"

        nova = pedido(substitui_referencia=rejeitada["referencia"])
        autorizada = (await _emitir(cliente, tenant, nova)).json()
        assert autorizada["estado"] == "autorizado" and autorizada["numero"] == saida["numero"]
        assert autorizada["substitui_referencia"] == rejeitada["referencia"]

        # Uma venda, uma nota (lote onb-venda-modelos): a segunda substituta da mesma rejeitada daria a segunda nota.
        terceira = (
            await _emitir(cliente, tenant, pedido(substitui_referencia=rejeitada["referencia"]))
        ).json()
        assert (terceira["codigo"], terceira["referencia"]) == (
            "TENTATIVA_ANTERIOR_NAO_FINAL",
            nova["referencia"],
        )

    async def test_onb_022_a_rejeitada_nao_cede_o_numero_duas_vezes(self, cliente, tenant) -> None:
        """A rejeitada cede o número à primeira substituta; se essa também é rejeitada, a seguinte (da mesma venda) sai
        com número novo."""
        rejeitada = pedido(cenario_simulacao="rejeitar")
        saida = (await _emitir(cliente, tenant, rejeitada)).json()
        segunda = pedido(cenario_simulacao="rejeitar", substitui_referencia=rejeitada["referencia"])
        recusada = (await _emitir(cliente, tenant, segunda)).json()
        assert (recusada["estado"], recusada["numero"]) == ("rejeitado", saida["numero"])
        terceira = (
            await _emitir(cliente, tenant, pedido(substitui_referencia=rejeitada["referencia"]))
        ).json()
        assert terceira["estado"] == "autorizado" and terceira["numero"] == 2

    async def test_onb_021_substituicao_invalida(self, cliente, tenant) -> None:
        autorizada = pedido()
        await _emitir(cliente, tenant, autorizada)

        inexistente = await _emitir(cliente, tenant, pedido(substitui_referencia="a" * 32))
        assert inexistente.json()["codigo"] == "PEDIDO_INVALIDO"
        nao_final = await _emitir(
            cliente, tenant, pedido(substitui_referencia=autorizada["referencia"])
        )
        assert nao_final.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"

    async def test_onb_022_outra_serie_nao_reaproveita(self, cliente, tenant) -> None:
        rejeitada = pedido(cenario_simulacao="rejeitar", serie=3)
        await _emitir(cliente, tenant, rejeitada)

        nova = (
            await _emitir(cliente, tenant, pedido(substitui_referencia=rejeitada["referencia"]))
        ).json()

        assert nova["serie"] == 1 and nova["numero"] == 1


class TestSemRespostaEReconsulta:
    async def test_onb_030_sem_resposta_fica_incerta_e_reconsulta_resolve(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido(cenario_simulacao="sem_resposta")
        resposta = await _emitir(cliente, tenant, corpo)
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()[
            "estado"
        ] == "situacao_incerta"

        reconsultada = await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])

        assert reconsultada.json()["estado"] == "erro_envio"
        assert reconsultada.json()["rejeicao"]["cStat"] == "217"
        # Estado final: reconsultar de novo não pergunta nada à autoridade.
        assert (await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])).json()[
            "estado"
        ] == ("erro_envio")

    async def test_processando_recente_nao_vira_erro_envio_com_217(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido(cenario_simulacao="sem_resposta")
        await _emitir(cliente, tenant, corpo)
        await sessao_db.execute(update(DocumentoV2).values(estado="processando"))
        await sessao_db.commit()

        reconsultada = await cliente.post(
            f"/v2/nfcom/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )

        assert reconsultada.json()["estado"] == "processando"

    async def test_homologacao_timeout_e_reconsulta_com_protocolo(
        self, cliente, tenant, transporte_falso
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).status_code == 504
        rota = f"/v2/nfcom/documentos/{corpo['referencia']}/reconsultar"
        assert (await cliente.post(rota, headers=tenant["cabecalho"])).status_code == 504

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )
        recusada = await cliente.post(rota, headers=tenant["cabecalho"])
        assert recusada.status_code == 502 and recusada.json()["codigo"] == "AUTORIZADOR_RECUSOU"

        chave = (
            await cliente.get(
                f"/v2/nfcom/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
            )
        ).json()["chave"]
        _autorizador(transporte_falso, lambda pedido_xml: c.ret_cons_sit(chave))
        reconsultada = await cliente.post(rota, headers=tenant["cabecalho"])

        assert reconsultada.json()["estado"] == "autorizado"
        assert reconsultada.json()["autoridade"] == "sefaz"

    async def test_homologacao_fault_circuito_e_duplicidade(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )
        fault = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))
        # O Fault não prova que o documento não foi recebido: sem desfecho, como a queda.
        assert fault.status_code == 504 and fault.json()["pode_ter_sido_processada"] is True

        _autorizador(
            transporte_falso,
            lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo), cstat="539", com_protocolo=False),
        )
        duplicada = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))
        assert duplicada.json()["estado"] == "situacao_incerta"

        from app.core.circuit import CircuitoAberto
        from app.dfe_servicos import servico

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(15)

        monkeypatch.setattr(servico, "executar", aberto)
        corpo = pedido(ambiente="homologacao")
        circuito = await _emitir(cliente, tenant, corpo)
        assert circuito.status_code == 504 and circuito.json()["pode_ter_sido_processada"] is False
        estado = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert estado.json()["estado"] == "erro_envio"

    async def test_autorizada_com_tpamb_diferente_do_pedido_fica_incerta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(
            transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo), tp_amb="1")
        )

        resposta = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))

        assert resposta.json()["estado"] == "situacao_incerta"


class TestAmbientes:
    async def test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real(
        self, cliente, tenant, sessao_db
    ) -> None:
        nao_habilitada = await _emitir(cliente, tenant, pedido(ambiente="producao"))
        assert nao_habilitada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

        await sessao_db.execute(
            update(Tenant).values(
                producao_modelos=["nfcom"], api_key_escopos=["leitura", "emissao", "producao"]
            )
        )
        await sessao_db.commit()
        habilitada = await _emitir(cliente, tenant, pedido(ambiente="producao"))
        assert habilitada.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []


class TestEventos:
    async def _autorizada(self, cliente, tenant, **extra) -> dict:
        corpo = pedido(**extra)
        assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"
        return corpo

    async def _evento(self, cliente, tenant, referencia: str, **extra):
        corpo = {
            "tipo": "cancelamento",
            "idempotencia": "cancel-0001",
            "dados": JUSTIFICATIVA,
            **extra,
        }
        return await cliente.post(
            f"/v2/nfcom/documentos/{referencia}/eventos", json=corpo, headers=tenant["cabecalho"]
        )

    async def test_onb_040_041_052_cancelamento_com_prova_e_xml_do_evento(
        self, cliente, tenant
    ) -> None:
        corpo = await self._autorizada(cliente, tenant)
        ref = corpo["referencia"]

        evento = await self._evento(cliente, tenant, ref)

        assert evento.status_code == 201, evento.text
        saida = evento.json()
        assert saida["estado"] == "registrado" and saida["sequencia"] == 1
        assert saida["prova_evento"]["cStat"] == "135" and len(saida["prova_evento"]["nProt"]) == 16
        assert saida["prova_evento"]["tpEvento"] == "110111"
        documento = await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelado"
        xml = await cliente.get(
            f"/v2/nfcom/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert xml.status_code == 200
        assert erros_xsd(xml.content, "nfcom-1.00/procEventoNFCom_v1.00.xsd") == []
        repetido = await self._evento(cliente, tenant, ref)
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        conflito = await self._evento(
            cliente, tenant, ref, dados={"justificativa": "outra justificativa longa"}
        )
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        linha = await cliente.get(
            f"/v2/nfcom/documentos/{ref}/eventos", headers=tenant["cabecalho"]
        )
        assert [e["estado"] for e in linha.json()] == ["registrado"]

    async def test_onb_041_evento_fora_do_modelo_e_estado(self, cliente, tenant) -> None:
        corpo = await self._autorizada(cliente, tenant)
        ref = corpo["referencia"]

        cce = await self._evento(cliente, tenant, ref, tipo="carta_correcao")
        assert cce.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
        curta = await self._evento(cliente, tenant, ref, dados={"justificativa": "curta"})
        assert curta.json()["codigo"] == "PEDIDO_INVALIDO"

        rejeitada = pedido(cenario_simulacao="rejeitar")
        await _emitir(cliente, tenant, rejeitada)
        sem_nota = await self._evento(cliente, tenant, rejeitada["referencia"])
        assert sem_nota.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        sem_xml = await cliente.get(
            f"/v2/nfcom/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        tipo_desconhecido = await cliente.get(
            f"/v2/nfcom/documentos/{ref}/eventos/encerramento/1/xml", headers=tenant["cabecalho"]
        )
        assert tipo_desconhecido.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"

    async def test_cancelamento_em_homologacao_rejeitado_timeout_e_repeticao(
        self, cliente, tenant, transporte_falso, monkeypatch, sessao_db
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])
        ).json()["chave"]

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        incerto = await self._evento(cliente, tenant, ref)
        assert incerto.status_code == 504 and incerto.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        assert (await sessao_db.scalars(select(EventoV2))).one().estado == "situacao_incerta"

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )
        # O Fault na repetição também fica sem desfecho, como a queda.
        assert (await self._evento(cliente, tenant, ref)).json()["codigo"] == "AUTORIZADOR_TIMEOUT"

        from app.core.circuit import CircuitoAberto
        from app.dfe_servicos import servico

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(15)

        with monkeypatch.context() as remendo:
            remendo.setattr(servico, "executar", aberto)
            assert (await self._evento(cliente, tenant, ref)).status_code == 504

        _autorizador(
            transporte_falso, lambda pedido_xml: c.ret_evento(chave, cstat="220", protocolo=None)
        )
        # A recusa da repetição não diz se a tentativa sem resposta foi registrada: segue incerto, com o cStat dela.
        rejeitado = await self._evento(cliente, tenant, ref)
        assert rejeitado.json()["estado"] == "situacao_incerta"
        assert rejeitado.json()["rejeicao"] == {"cStat": "220", "xMotivo": "Evento 220"}
        documento = await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelamento_pendente"


class TestRotasGenericas:
    async def test_onb_003_rotas_sem_motor_da_nfcom_recusam_e_capacidades_listam(
        self, cliente, tenant
    ) -> None:
        # O status do serviço agora existe na NFCom, como na NFAg e na NFGás (test_dfe_servicos_fisco).
        # Série e status (por modelo) e a contingência do /v2 têm motor: nenhuma das rotas genéricas recusa mais.
        contingencia = await cliente.get(
            "/v2/nfcom/contingencia?uf=RS", headers=tenant["cabecalho"]
        )
        assert contingencia.status_code == 200, contingencia.text
        assert "2" in {m["tpEmis"] for m in contingencia.json()["modalidades"]}
        capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
        nfcom = next(m for m in capacidades["modelos"] if m["modelo"] == "nfcom")
        assert nfcom["motor_v2"] is True and nfcom["leiaute"]["versao"] == "1.00"
        assert nfcom["servicos"]["inutilizacao"] is False
        assert nfcom["servicos"]["status_servico"] is True
        assert [e["tipo"] for e in nfcom["eventos"]] == [
            "cancelamento",
            "vinculacao_pagamento",
            "cancelamento_vinculacao",
        ]
        assert nfcom["contingencia"] == ["offline"]
        assert not any(
            "tpEmis" in i["capacidade"] for i in nfcom["conteudo_fiscal"]["indisponiveis"]
        )
        assert not any("CNPJ" in i["capacidade"] for i in nfcom["conteudo_fiscal"]["indisponiveis"])
        versao = (await cliente.get("/v2/version")).json()
        assert {
            "modelo": "nfcom",
            "versao": "1.00",
            "pacote": "PL_NFCOM_1.00 NT2026.005 RTC SN 1.01",
        } in versao["leiautes"]

    async def test_documento_inexistente_e_sem_xml(self, cliente, tenant) -> None:
        inexistente = await cliente.get(
            f"/v2/nfcom/documentos/{'b' * 32}", headers=tenant["cabecalho"]
        )
        assert inexistente.status_code == 404

        rejeitada = pedido(cenario_simulacao="rejeitar")
        await _emitir(cliente, tenant, rejeitada)
        sem_xml = await cliente.get(
            f"/v2/nfcom/documentos/{rejeitada['referencia']}/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        # Sem prova, o PDF sai do XML assinado com a marca de sem valor fiscal.
        pdf = await cliente.get(
            f"/v2/nfcom/documentos/{rejeitada['referencia']}/pdf", headers=tenant["cabecalho"]
        )
        assert pdf.status_code == 200

    async def test_pdf_sem_xml_gerado(self, cliente, tenant, sessao_db) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        await sessao_db.execute(update(DocumentoV2).values(fiscal_document_id=None))
        await sessao_db.commit()

        pdf = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}/pdf", headers=tenant["cabecalho"]
        )

        assert pdf.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        reconsulta = await cliente.post(
            f"/v2/nfcom/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )
        assert reconsulta.json()["chave"] is None


def test_onb_031_prova_exige_nprot_de_16_digitos() -> None:
    from app.api.v2.nfcom import prova_completa

    prova = {
        "cStat": "100",
        "nProt": c.PROTOCOLO,
        "chave": "43261211222333000181620010000000011012345671",
        "tpAmb": "2",
        "dhRecbto": c.DH_RECEBIMENTO,
    }
    assert prova_completa(prova, tp_amb="2", chave=prova["chave"]) is True
    assert (
        prova_completa({**prova, "nProt": c.PROTOCOLO[:15]}, tp_amb="2", chave=prova["chave"])
        is False
    )
    assert prova_completa(prova, tp_amb="2", chave=prova["chave"][:43] + "0") is False


def test_motor_proprio_usa_so_a_interface_publica_de_documentos_e_tem_router(app_teste) -> None:
    """A NF3e vai usar o mesmo caminho: nada de função privada de `documentos.py`, e todo modelo registrado em
    `MOTORES_PROPRIOS` tem o router próprio montado."""
    import ast
    from pathlib import Path

    from app.api.v2 import documentos

    arvore = ast.parse(Path("app/api/v2/nfcom.py").read_text(encoding="utf-8"))
    importados = {
        nome.name
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and no.module == "app.api.v2.documentos"
        for nome in no.names
    }
    assert importados and not {n for n in importados if n.startswith("_")}
    caminhos = set(app_teste.openapi()["paths"])
    for modelo in documentos.MOTORES_PROPRIOS:
        assert f"/v2/{modelo}/documentos" in caminhos


async def test_evento_134_registra_sem_cancelar_a_nfcom(cliente, tenant, transporte_falso) -> None:
    """MOC NFCom 1.00a §5.1.7: o 134 vincula o evento a uma NFCom em situação diferente de autorizada."""
    _autorizador(transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    corpo = await TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    ref = corpo["referencia"]
    chave = (await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])).json()[
        "chave"
    ]
    _autorizador(transporte_falso, lambda pedido_xml: c.ret_evento(chave, cstat="134"))

    evento = await TestEventos()._evento(cliente, tenant, ref)

    assert evento.status_code == 201, evento.text
    assert evento.json()["estado"] == "registrado"
    documento = await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "autorizado"


async def test_soap_fault_na_primeira_tentativa_do_evento_fica_sem_desfecho(
    cliente, tenant, transporte_falso
) -> None:
    _autorizador(transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    corpo = await TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    ref = corpo["referencia"]
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = (
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
        b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
        b"</soap:Envelope>"
    )

    fault = await TestEventos()._evento(cliente, tenant, ref)

    # Regra única do Fault: não prova que o autorizador não registrou. Fica sem desfecho, como a queda.
    assert (fault.status_code, fault.json()["codigo"]) == (504, "AUTORIZADOR_TIMEOUT")
    assert fault.json()["pode_ter_sido_processada"] is True
    eventos = await cliente.get(f"/v2/nfcom/documentos/{ref}/eventos", headers=tenant["cabecalho"])
    assert [e["estado"] for e in eventos.json()] == ["situacao_incerta"]
    documento = await cliente.get(f"/v2/nfcom/documentos/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "cancelamento_pendente"


async def test_rejeicao_do_anexo_i_da_nfcom_vem_com_a_orientacao_do_catalogo(
    cliente, tenant, transporte_falso
) -> None:
    """V7 §10.5: o cStat do autorizador ganha causa e ação do Anexo I da NFCom (regra G16, rejeição 203)."""
    _autorizador(
        transporte_falso,
        lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo), cstat="203", com_protocolo=False),
    )

    resposta = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))

    assert resposta.json()["estado"] == "rejeitado", resposta.text
    rejeicao = resposta.json()["rejeicao"]
    assert rejeicao["cStat"] == "203"
    assert rejeicao["orientacao"]["fonte"] == "nfcom"
    assert rejeicao["orientacao"]["classe"] == "CORRIGIR_PEDIDO"
    assert rejeicao["orientacao"]["causa"].startswith("Emitente não credenciado")
