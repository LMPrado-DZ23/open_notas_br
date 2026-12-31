"""`/v2/dce/documentos`: a DC-e no contrato v2 do DZ23, com cada ONB aplicável citado no teste que o prova.

Rota real, PostgreSQL real; o autorizador é o simulador em processo (`simulacao`) ou o transporte falso
(`homologacao`). Nada sai da máquina.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from sqlalchemy import delete, select, update

from tests import dce_comum as c
from tests.contingencia_v2_comum import avisos, com_webhook
from tests.contrato_v2_comum import envelhecer_envios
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
    return await c.tenant_dce(cliente, sessao_db)


def pedido(**extra) -> dict:
    corpo = {
        "referencia": uuid.uuid4().hex,
        "ambiente": "simulacao",
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "emissor": c.emissor(),
        "documento": c.documento(),
    }
    corpo.update(extra)
    return corpo


async def _emitir(cliente, tenant, corpo, *, chave_idempotencia: str | None = None):
    return await cliente.post(
        "/v2/dce/documentos",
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
    async def test_onb_180_onb_031_simulacao_autoriza_com_prova_de_16_digitos(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        resposta = await _emitir(cliente, tenant, corpo)

        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["modelo"] == "dce" and saida["estado"] == "autorizado"
        assert saida["autoridade"] == "simulador" and saida["ambiente"] == "simulacao"
        assert saida["leiaute"] == {"versao": "1.00", "pacote": "PL_DCe_v1.00a NT2024.001 v1.00"}
        prova = saida["prova"]
        assert (
            prova["cStat"] == "100" and len(prova["nProt"]) == 16 and prova["nProt"].startswith("9")
        )
        assert prova["chave"][20:22] == "99" and prova["tpAmb"] == "2" and prova["dhRecbto"]
        assert saida["numero"] == 1 and saida["serie"] == 1 and saida["calculo"] == corpo["calculo"]
        # ONB-060: um aviso por mudança de estado (recebido -> autorizado), com sequência crescente.
        assert (await sessao_db.scalars(select(DocumentoV2))).one().sequencia_aviso == 1

    async def test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag(self, cliente, tenant) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)

        xml = await cliente.get(
            f"/v2/dce/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
        )

        assert xml.status_code == 200
        assert erros_xsd(xml.content, "dce-1.00/procDCe_v1.00.xsd") == []
        assert xml.headers["x-sha256"] in xml.headers["etag"]
        consulta = await cliente.get(
            f"/v2/dce/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert consulta.json()["estado"] == "autorizado"

    async def test_onb_051_pdf_dace_com_marca_de_simulacao_e_304(self, cliente, tenant) -> None:
        from pypdf import PdfReader

        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        rota = f"/v2/dce/documentos/{corpo['referencia']}/pdf"

        pdf = await cliente.get(rota, headers=tenant["cabecalho"])

        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        import io

        texto = "".join(
            pagina.extract_text() for pagina in PdfReader(io.BytesIO(pdf.content)).pages
        )
        assert faixa_em_toda_folha(pdf.content) and "DACE" in texto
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

        # Uma venda, uma nota (lote onb-venda-modelos): a segunda substituta da mesma rejeitada daria a segunda nota. O
        # número que não volta duas vezes está em `test_venda_modelos.py` (irmã sem nota).
        terceira = (
            await _emitir(cliente, tenant, pedido(substitui_referencia=rejeitada["referencia"]))
        ).json()
        assert (terceira["codigo"], terceira["referencia"]) == (
            "TENTATIVA_ANTERIOR_NAO_FINAL",
            nova["referencia"],
        )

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
        rota = f"/v2/dce/documentos/{corpo['referencia']}"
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
            f"/v2/dce/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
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
        rota = f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"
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
                f"/v2/dce/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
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
            lambda corpo: c.ret_dce(c.chave_do_envio(corpo), cstat="452", com_protocolo=False),
        )
        duplicada = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))
        assert duplicada.json()["estado"] == "situacao_incerta"

        from app.core.circuit import CircuitoAberto
        from app.dce import servico

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(15)

        monkeypatch.setattr(servico, "executar", aberto)
        corpo = pedido(ambiente="homologacao")
        circuito = await _emitir(cliente, tenant, corpo)
        assert circuito.status_code == 504 and circuito.json()["pode_ter_sido_processada"] is False
        estado = await cliente.get(
            f"/v2/dce/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert estado.json()["estado"] == "erro_envio"

    async def test_autorizada_com_tpamb_diferente_do_pedido_fica_incerta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo), tp_amb="1"))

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
                producao_modelos=["dce"], api_key_escopos=["leitura", "emissao", "producao"]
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
            f"/v2/dce/documentos/{referencia}/eventos", json=corpo, headers=tenant["cabecalho"]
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
        documento = await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelado"
        xml = await cliente.get(
            f"/v2/dce/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert xml.status_code == 200
        assert erros_xsd(xml.content, "dce-1.00/procEventoDCe_v1.00.xsd") == []
        repetido = await self._evento(cliente, tenant, ref)
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        conflito = await self._evento(
            cliente, tenant, ref, dados={"justificativa": "outra justificativa longa"}
        )
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        linha = await cliente.get(f"/v2/dce/documentos/{ref}/eventos", headers=tenant["cabecalho"])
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
            f"/v2/dce/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        tipo_desconhecido = await cliente.get(
            f"/v2/dce/documentos/{ref}/eventos/encerramento/1/xml", headers=tenant["cabecalho"]
        )
        assert tipo_desconhecido.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"

    async def test_cancelamento_em_homologacao_rejeitado_timeout_e_repeticao(
        self, cliente, tenant, transporte_falso, monkeypatch, sessao_db
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])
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
        from app.dce import servico

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(15)

        with monkeypatch.context() as remendo:
            remendo.setattr(servico, "executar", aberto)
            assert (await self._evento(cliente, tenant, ref)).status_code == 504

        _autorizador(
            transporte_falso, lambda pedido_xml: c.ret_evento(chave, cstat="501", protocolo=None)
        )
        # A recusa é da repetição: a primeira tentativa, sem resposta, pode estar registrada.
        em_duvida = await self._evento(cliente, tenant, ref)
        assert em_duvida.json()["estado"] == "situacao_incerta", em_duvida.text
        rejeicao = em_duvida.json()["rejeicao"]
        assert (rejeicao["cStat"], rejeicao["xMotivo"]) == ("501", "Evento 501")
        # V7 §10.5: o cStat ganha a orientação do Anexo I da DC-e (Visão Geral §5.5.3, prazo de cancelamento).
        assert rejeicao["orientacao"]["fonte"] == "dce"
        assert rejeicao["orientacao"]["classe"] == "CORRIGIR_PEDIDO"
        documento = await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelamento_pendente"

    async def test_cancelamento_recusado_sem_tentativa_anterior_e_rejeitado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        ref = (await self._autorizada(cliente, tenant, ambiente="homologacao"))["referencia"]
        rota = f"/v2/dce/documentos/{ref}"
        chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
        _autorizador(transporte_falso, lambda _: c.ret_evento(chave, cstat="501", protocolo=None))
        rejeitado = await self._evento(cliente, tenant, ref)
        assert rejeitado.json()["estado"] == "rejeitado", rejeitado.text
        assert rejeitado.json()["rejeicao"]["cStat"] == "501"
        documento = await cliente.get(rota, headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "autorizado"

    @pytest.mark.parametrize("duvida", ["queda", "573", "sem linha"])
    async def test_onb_040_provada_a_ausencia_a_rejeicao_seguinte_fecha_o_pedido(
        self, cliente, tenant, transporte_falso, sessao_db, duvida
    ) -> None:
        """Sem resposta (ou 573, ou o processo caiu antes de gravar a linha do evento), `nao_registrado` e o mesmo pedido,
        agora rejeitado de vez: não sobra dúvida."""
        await com_webhook(cliente, tenant)
        _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        ref = (await self._autorizada(cliente, tenant, ambiente="homologacao"))["referencia"]
        rota = f"/v2/dce/documentos/{ref}"
        cab = tenant["cabecalho"]
        chave = (await cliente.get(rota, headers=cab)).json()["chave"]
        estado: dict = {"evento": "573" if duvida == "573" else None}

        def responder(corpo: bytes) -> bytes:
            if b"consSitDCe" in corpo:
                return c.ret_cons_sit(chave)
            if estado["evento"] is None:
                raise TimeoutError("sem resposta")
            return c.ret_evento(chave, cstat=estado["evento"], protocolo=None)

        _autorizador(transporte_falso, responder)
        await self._evento(cliente, tenant, ref)
        await sessao_db.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
        )
        await envelhecer_envios(sessao_db)
        await sessao_db.execute(
            update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=1))
        )
        await sessao_db.commit()
        reconsulta = f"{rota}/eventos/cancel-0001/reconsultar"
        if duvida == "queda":
            na_rede = await cliente.post(reconsulta, headers=cab)
            assert na_rede.json()["estado"] == "situacao_incerta", "há uma tentativa na rede"
        if duvida == "sem linha":
            await sessao_db.execute(delete(NfeEvento))
        await sessao_db.execute(update(NfeEvento).values(reservado_ate=None))
        await sessao_db.commit()
        ausente = await cliente.post(reconsulta, headers=cab)
        assert ausente.json()["estado"] == "nao_registrado", ausente.text
        assert (await sessao_db.scalars(select(NfeEvento.id))).all() == []

        estado["evento"] = "501"
        rejeitado = await self._evento(cliente, tenant, ref)
        assert rejeitado.json()["estado"] == "rejeitado", rejeitado.text
        assert (await cliente.get(rota, headers=cab)).json()["estado"] == "autorizado"
        assert ("evento.rejeitado", "autorizado") in await avisos(sessao_db, ref)


class TestRotasGenericas:
    async def test_onb_003_rotas_sem_motor_da_dce_recusam_e_capacidades_listam(
        self, cliente, tenant
    ) -> None:
        # Série e status (por modelo) e a contingência do /v2 têm motor: nenhuma das rotas genéricas recusa mais.
        contingencia = await cliente.get("/v2/dce/contingencia?uf=PR", headers=tenant["cabecalho"])
        assert contingencia.status_code == 200, contingencia.text
        assert "2" in {m["tpEmis"] for m in contingencia.json()["modalidades"]}
        capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
        dce = next(m for m in capacidades["modelos"] if m["modelo"] == "dce")
        assert dce["motor_v2"] is True and dce["leiaute"]["versao"] == "1.00"
        assert dce["servicos"]["inutilizacao"] is False
        assert [e["tipo"] for e in dce["eventos"]] == ["cancelamento"]
        assert dce["conteudo_fiscal"]["aplicabilidade"].startswith("Declaração de conteúdo")
        indisponiveis = {i["capacidade"] for i in dce["conteudo_fiscal"]["indisponiveis"]}
        assert {"tpEmit=0", "tpEmit=4"} <= indisponiveis
        assert dce["contingencia"] == ["offline"]
        assert not any("tpEmis" in capacidade for capacidade in indisponiveis)
        versao = (await cliente.get("/v2/version")).json()
        assert {
            "modelo": "dce",
            "versao": "1.00",
            "pacote": "PL_DCe_v1.00a NT2024.001 v1.00",
        } in versao["leiautes"]

    async def test_documento_inexistente_e_sem_xml(self, cliente, tenant) -> None:
        inexistente = await cliente.get(
            f"/v2/dce/documentos/{'b' * 32}", headers=tenant["cabecalho"]
        )
        assert inexistente.status_code == 404

        rejeitada = pedido(cenario_simulacao="rejeitar")
        await _emitir(cliente, tenant, rejeitada)
        sem_xml = await cliente.get(
            f"/v2/dce/documentos/{rejeitada['referencia']}/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        # Sem prova, o PDF sai do XML assinado com a marca de sem valor fiscal.
        pdf = await cliente.get(
            f"/v2/dce/documentos/{rejeitada['referencia']}/pdf", headers=tenant["cabecalho"]
        )
        assert pdf.status_code == 200

    async def test_pdf_sem_xml_gerado(self, cliente, tenant, sessao_db) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        await sessao_db.execute(update(DocumentoV2).values(fiscal_document_id=None))
        await sessao_db.commit()

        pdf = await cliente.get(
            f"/v2/dce/documentos/{corpo['referencia']}/pdf", headers=tenant["cabecalho"]
        )

        assert pdf.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        evento = await cliente.get(
            f"/v2/dce/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
            headers=tenant["cabecalho"],
        )
        assert evento.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        reconsulta = await cliente.post(
            f"/v2/dce/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )
        assert reconsulta.json()["chave"] is None


def test_onb_031_prova_exige_nprot_de_16_digitos() -> None:
    from app.api.v2.dce import prova_completa

    prova = {
        "cStat": "100",
        "nProt": c.PROTOCOLO,
        "chave": "41261211222333000181990010000000011101234561",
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
    """O modelo com motor próprio usa o mesmo caminho: nada de função privada de `documentos.py`, e todo modelo registrado em
    `MOTORES_PROPRIOS` tem o router próprio montado."""
    import ast
    from pathlib import Path

    from app.api.v2 import documentos

    arvore = ast.parse(Path("app/api/v2/dce.py").read_text(encoding="utf-8"))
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


async def test_soap_fault_na_primeira_tentativa_do_evento_fica_sem_desfecho(
    cliente, tenant, transporte_falso
) -> None:
    _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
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
    eventos = await cliente.get(f"/v2/dce/documentos/{ref}/eventos", headers=tenant["cabecalho"])
    assert [e["estado"] for e in eventos.json()] == ["situacao_incerta"]
    documento = await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "cancelamento_pendente"


async def test_privacidade_o_422_do_v2_nao_ecoa_o_corpo(cliente, tenant) -> None:
    corpo = pedido()
    corpo["documento"]["emit"]["CPF"] = c.CPF_REMETENTE + "0"
    corpo["documento"]["dest"]["enderDest"]["CEP"] = c.RUA_REMETENTE
    resposta = await _emitir(cliente, tenant, corpo)
    assert resposta.status_code == 422
    for valor in c.DADOS_PESSOAIS:
        assert valor not in resposta.text, valor


async def test_substituicao_com_outro_assinante_nao_reaproveita_o_numero(cliente, tenant) -> None:
    rejeitada = pedido(cenario_simulacao="rejeitar")
    await _emitir(cliente, tenant, rejeitada)
    documento = c.documento()
    documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ_OUTRO}
    nova = pedido(
        substitui_referencia=rejeitada["referencia"],
        emissor={"tipo": "emissao_propria"},
        documento=documento,
    )
    resposta = await _emitir(cliente, tenant, nova)
    # Outro CNPJ na chave: o número da rejeitada não serve, e o certificado do tenant não assina por ele.
    assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"


async def test_cancelada_pela_v1_e_pedida_de_novo_pela_v2_sem_erro_500(
    cliente, tenant, transporte_falso
) -> None:
    """Pedido do coordenador (defeito visto na NF3e): cancelar pela /v1, depois pela /v2, e repetir a /v2."""
    _autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
    corpo = await TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    ref = corpo["referencia"]
    chave = (await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])).json()[
        "chave"
    ]
    enviados: list[bytes] = []

    async def evento(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return c.ret_evento(chave)

    transporte_falso["impl"] = evento
    v1 = await cliente.post(
        f"/v1/dce/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA["justificativa"]},
        headers=tenant["cabecalho"],
    )
    assert v1.status_code == 200 and v1.json()["comprovado"] is True, v1.text

    v2 = await TestEventos()._evento(cliente, tenant, ref)
    assert v2.status_code == 201, v2.text
    assert v2.json()["estado"] == "registrado"
    assert v2.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
    repetido = await TestEventos()._evento(cliente, tenant, ref)
    assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
    assert len(enviados) == 1, "o evento já registrado não volta ao autorizador"
    estado = await cliente.get(f"/v2/dce/documentos/{ref}", headers=tenant["cabecalho"])
    assert estado.json()["estado"] == "cancelado"
