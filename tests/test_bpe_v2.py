"""`/v2/bpe/documentos`: o BP-e no contrato v2 do DZ23, com cada ONB aplicável citado no teste que o prova.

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

from tests import bpe_comum as c
from tests.golden_pdf import faixa_em_toda_folha
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
JUSTIFICATIVA = {"justificativa": "passageiro desistiu da viagem"}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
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
        # Emissão no instante fixo dos testes: o embarque é relativo a ele, e o relógio não decide o resultado.
        "dhEmi": c.MOMENTO.isoformat(),
        "emitente": c.emitente(),
        "documento": c.documento(),
    }
    corpo.update(extra)
    return corpo


async def _emitir(cliente, tenant, corpo, *, chave_idempotencia: str | None = None):
    return await cliente.post(
        "/v2/bpe/documentos",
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
    async def test_onb_210_onb_031_simulacao_autoriza_com_prova_de_15_digitos(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        resposta = await _emitir(cliente, tenant, corpo)

        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["modelo"] == "bpe" and saida["estado"] == "autorizado"
        assert saida["autoridade"] == "simulador" and saida["ambiente"] == "simulacao"
        assert saida["leiaute"] == {
            "versao": "1.00",
            "pacote": "PL_BPe_100b NT2026.005 RTC SN 1.01",
        }
        prova = saida["prova"]
        assert (
            prova["cStat"] == "100" and len(prova["nProt"]) == 15 and prova["nProt"].startswith("9")
        )
        assert prova["chave"][20:22] == "63" and prova["tpAmb"] == "2" and prova["dhRecbto"]
        assert saida["numero"] == 1 and saida["serie"] == 1 and saida["calculo"] == corpo["calculo"]
        # ONB-060: um aviso por mudança de estado (recebido -> autorizado), com sequência crescente.
        assert (await sessao_db.scalars(select(DocumentoV2))).one().sequencia_aviso == 1

    async def test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag(self, cliente, tenant) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)

        xml = await cliente.get(
            f"/v2/bpe/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
        )

        assert xml.status_code == 200
        assert erros_xsd(xml.content, "bpe-1.00/procBPe_v1.00.xsd") == []
        assert xml.headers["x-sha256"] in xml.headers["etag"]
        consulta = await cliente.get(
            f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert consulta.json()["estado"] == "autorizado"

    async def test_onb_051_pdf_dabpe_com_marca_de_simulacao_e_304(self, cliente, tenant) -> None:
        from pypdf import PdfReader

        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        rota = f"/v2/bpe/documentos/{corpo['referencia']}/pdf"

        pdf = await cliente.get(rota, headers=tenant["cabecalho"])

        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        import io

        texto = "".join(
            pagina.extract_text() for pagina in PdfReader(io.BytesIO(pdf.content)).pages
        )
        assert faixa_em_toda_folha(pdf.content) and "Documento Auxiliar do Bilhete" in " ".join(
            texto.split()
        )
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
        rota = f"/v2/bpe/documentos/{corpo['referencia']}"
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
            f"/v2/bpe/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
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
        rota = f"/v2/bpe/documentos/{corpo['referencia']}/reconsultar"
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
                f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
            )
        ).json()["chave"]
        _autorizador(transporte_falso, lambda pedido_xml: c.ret_cons_sit(chave))
        reconsultada = await cliente.post(rota, headers=tenant["cabecalho"])

        assert reconsultada.json()["estado"] == "autorizado"
        assert reconsultada.json()["autoridade"] == "sefaz"

    async def test_retorno_sem_cstat_fica_incerto_e_nao_rejeitado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """Contraprova: resposta sem `cStat` não é desfecho; "rejeitado" é final e liberaria o número."""
        _autorizador(
            transporte_falso,
            lambda corpo: c.envelope(
                f'<retBPe xmlns="{c.NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF>'
                "<verAplic>SVRS</verAplic></retBPe>"
            ),
        )

        resposta = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))

        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "situacao_incerta"
        assert resposta.json()["rejeicao"] is None

    async def test_reconsulta_102_nao_da_o_bilhete_substituido_por_autorizado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """Contraprova: a ONB-030 não tem estado de substituição; o bilhete substituído é "Documento Inválido -
        Sem Valor Fiscal" (MOC BP-e 1.00b §11.3), como o cancelado, e sai `cancelado` com a prova da autorização."""

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).status_code == 504
        rota = f"/v2/bpe/documentos/{corpo['referencia']}"
        chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
        _autorizador(transporte_falso, lambda pedido_xml: c.ret_cons_sit(chave, cstat="102"))

        reconsultada = await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])

        assert reconsultada.status_code == 200, reconsultada.text
        assert reconsultada.json()["estado"] == "cancelado"
        assert reconsultada.json()["prova"]["cStat"] == "100"

    async def test_homologacao_fault_circuito_e_duplicidade(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )
        fault = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))
        # O Fault não prova que o bilhete não foi recebido: sem desfecho, como a queda.
        assert fault.status_code == 504 and fault.json()["pode_ter_sido_processada"] is True

        _autorizador(
            transporte_falso,
            lambda corpo: c.ret_bpe(c.chave_do_envio(corpo), cstat="539", com_protocolo=False),
        )
        duplicada = await _emitir(cliente, tenant, pedido(ambiente="homologacao"))
        assert duplicada.json()["estado"] == "situacao_incerta"

        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(15)

        monkeypatch.setattr(servico, "executar", aberto)
        corpo = pedido(ambiente="homologacao")
        circuito = await _emitir(cliente, tenant, corpo)
        assert circuito.status_code == 504 and circuito.json()["pode_ter_sido_processada"] is False
        estado = await cliente.get(
            f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert estado.json()["estado"] == "erro_envio"

    async def test_autorizada_com_tpamb_diferente_do_pedido_fica_incerta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo), tp_amb="1"))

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
                producao_modelos=["bpe"], api_key_escopos=["leitura", "emissao", "producao"]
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
            f"/v2/bpe/documentos/{referencia}/eventos", json=corpo, headers=tenant["cabecalho"]
        )

    async def test_recusa_da_repeticao_sem_resposta_deixa_o_pedido_incerto(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """O cancelamento ficou sem resposta; a repetição do MESMO pedido recebe 108, que não diz se o primeiro foi
        registrado: o pedido segue `situacao_incerta`, com o cStat da recusa, nunca `rejeitado`."""
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"
        rota = f"/v2/bpe/documentos/{corpo['referencia']}"
        chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]

        def cai(_corpo: bytes) -> bytes:
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, cai)
        assert (await self._evento(cliente, tenant, corpo["referencia"])).status_code == 504
        _autorizador(transporte_falso, lambda _c: c.ret_evento(chave, cstat="108", protocolo=None))
        repetido = await self._evento(cliente, tenant, corpo["referencia"])
        assert repetido.json()["estado"] == "situacao_incerta", repetido.text
        assert repetido.json()["rejeicao"]["cStat"] == "108"

    async def test_recusa_sem_duvida_anterior_rejeita_o_pedido(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"
        rota = f"/v2/bpe/documentos/{corpo['referencia']}"
        chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
        _autorizador(transporte_falso, lambda _c: c.ret_evento(chave, cstat="220", protocolo=None))
        rejeitado = await self._evento(cliente, tenant, corpo["referencia"])
        assert rejeitado.json()["estado"] == "rejeitado", rejeitado.text
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()[
            "estado"
        ] == "autorizado"

    async def test_evento_listado_sem_prova_continua_incerto_e_a_repeticao_registra(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """Retorno 135 que não prova este evento (a chave é de outro bilhete) não rejeita nem libera outro pedido: o
        evento fica `situacao_incerta`, com o retorno bruto na linha, e o MESMO pedido, repetido, registra."""
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"
        rota = f"/v2/bpe/documentos/{corpo['referencia']}"
        chave_do_bilhete = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
        outra = "43261211222333000181630010000000991999999990"

        _autorizador(transporte_falso, lambda corpo: c.ret_evento(chave_do_bilhete, chBPe=outra))
        sem_prova = await self._evento(cliente, tenant, corpo["referencia"])
        assert sem_prova.status_code == 504, sem_prova.text
        assert sem_prova.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert outra not in sem_prova.text
        linha = await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])
        assert [item["estado"] for item in linha.json()] == ["situacao_incerta"]

        _autorizador(transporte_falso, lambda corpo: c.ret_evento(chave_do_bilhete))
        repetido = await self._evento(cliente, tenant, corpo["referencia"])
        assert repetido.status_code == 201 and repetido.json()["estado"] == "registrado", (
            repetido.text
        )
        linha = await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])
        assert [item["estado"] for item in linha.json()] == ["registrado"]

    @pytest.mark.parametrize(
        ("tipo", "dados", "estado_final"),
        [
            ("excesso_bagagem", {"qBagagem": "2", "vTotBag_cents": "4550"}, "autorizado"),
            ("cancelamento", JUSTIFICATIVA, "cancelado"),
        ],
    )
    async def test_queda_depois_do_servico_nao_registra_outro_evento_na_repeticao(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch, tipo, dados, estado_final
    ) -> None:
        """O serviço gravou o evento aceito e o processo caiu antes de fechar o pedido do v2: a repetição com a mesma
        `idempotencia` acha o evento ligado à intenção, em vez de registrar outra sequência (o excesso de bagagem
        admite várias)."""
        from app.api.v2 import bpe as rota_bpe
        from app.db.models.contrato_v2 import EventoV2
        from app.db.models.invoice import NfeEvento

        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        ).json()["chave"]
        enviados: list[str] = []

        def responde(pedido_xml: bytes) -> bytes:
            inf = c.pedido_do_envio(pedido_xml).find(f"{NS}infEvento")
            enviados.append(inf.findtext(f"{NS}nSeqEvento"))
            return c.ret_evento(
                chave,
                tpEvento=inf.findtext(f"{NS}tpEvento"),
                nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
            )

        _autorizador(transporte_falso, responde)
        original = rota_bpe.avisar_registrado
        quedas: list[int] = []

        async def cai_uma_vez(*args, **kwargs):
            if not quedas:
                quedas.append(1)
                raise RuntimeError("o processo caiu")
            return await original(*args, **kwargs)

        monkeypatch.setattr(rota_bpe, "avisar_registrado", cai_uma_vez)
        extra = {"tipo": tipo, "idempotencia": "queda-0001", "dados": dados}
        with pytest.raises(RuntimeError, match="caiu"):
            await cliente.post(
                f"/v2/bpe/documentos/{ref}/eventos", json=extra, headers=tenant["cabecalho"]
            )
        sessao_db.expire_all()
        assert len((await sessao_db.scalars(select(NfeEvento))).all()) == 1

        repetido = await cliente.post(
            f"/v2/bpe/documentos/{ref}/eventos", json=extra, headers=tenant["cabecalho"]
        )

        assert repetido.status_code == 201, repetido.text
        assert repetido.json()["estado"] == "registrado"
        assert repetido.json()["sequencia"] == 1
        assert enviados == ["1"], "a repetição não reenvia nem registra outra sequência"
        sessao_db.expire_all()
        assert len((await sessao_db.scalars(select(NfeEvento))).all()) == 1
        (item,) = (await sessao_db.scalars(select(EventoV2))).all()
        assert item.estado == "registrado" and item.nfe_evento_id is not None
        documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == estado_final

    async def test_fault_depois_de_perder_a_reserva_nao_le_objeto_expirado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A tentativa perdeu a reserva (outra a retomou): o envio termina em `rollback()`, que expira `tenant`,
        `registro` e `item` mesmo com `expire_on_commit=False`. O SOAP Fault segue como a queda (`AUTORIZADOR_TIMEOUT`,
        pedido sem desfecho), em vez de `MissingGreenlet`."""
        from datetime import UTC, datetime, timedelta

        from app.db.models.invoice import NfeEvento
        from sqlalchemy import update

        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"

        async def fault_com_reserva_roubada(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            await sessao_db.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(hours=1))
            )
            await sessao_db.commit()
            return (
                b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
                b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
                b"</soap:Envelope>"
            )

        transporte_falso["impl"] = fault_com_reserva_roubada
        resposta = await self._evento(cliente, tenant, corpo["referencia"])

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        linha = await cliente.get(
            f"/v2/bpe/documentos/{corpo['referencia']}/eventos", headers=tenant["cabecalho"]
        )
        assert [item["estado"] for item in linha.json()] == ["situacao_incerta"]

    async def test_onb_040_041_052_cancelamento_com_prova_e_xml_do_evento(
        self, cliente, tenant
    ) -> None:
        corpo = await self._autorizada(cliente, tenant)
        ref = corpo["referencia"]

        evento = await self._evento(cliente, tenant, ref)

        assert evento.status_code == 201, evento.text
        saida = evento.json()
        assert saida["estado"] == "registrado" and saida["sequencia"] == 1
        assert saida["prova_evento"]["cStat"] == "135" and len(saida["prova_evento"]["nProt"]) == 15
        assert saida["prova_evento"]["tpEvento"] == "110111"
        documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelado"
        xml = await cliente.get(
            f"/v2/bpe/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert xml.status_code == 200
        assert erros_xsd(xml.content, "bpe-1.00/procEventoBPe_v1.00.xsd") == []
        repetido = await self._evento(cliente, tenant, ref)
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        conflito = await self._evento(
            cliente, tenant, ref, dados={"justificativa": "outra justificativa longa"}
        )
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        linha = await cliente.get(f"/v2/bpe/documentos/{ref}/eventos", headers=tenant["cabecalho"])
        assert [e["estado"] for e in linha.json()] == ["registrado"]

    async def test_cancelado_pela_v1_e_pedido_pela_v2_devolve_o_registrado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """Pedido da coordenação (defeito visto na NF3e): cancelar pela /v1 e depois pela /v2, e repetir."""
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        ).json()["chave"]
        enviados: list[bytes] = []

        def responde(pedido_xml: bytes) -> bytes:
            enviados.append(pedido_xml)
            return c.ret_evento(chave)

        _autorizador(transporte_falso, responde)
        pela_v1 = await cliente.post(
            f"/v1/bpe/{chave}/eventos",
            json={"tipo": "cancelamento", "dados": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )
        assert pela_v1.status_code == 200 and pela_v1.json()["aceito"] is True

        pela_v2 = await self._evento(cliente, tenant, ref)
        repetido = await self._evento(cliente, tenant, ref)

        assert pela_v2.status_code == 201, pela_v2.text
        assert pela_v2.json()["estado"] == "registrado"
        assert pela_v2.json()["prova_evento"]["cStat"] == "135"
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        assert len(enviados) == 1
        documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelado"

    @pytest.mark.parametrize(
        ("tipo", "dados"),
        [
            ("excesso_bagagem", {"qBagagem": "2", "vTotBag_cents": "4550"}),
            (
                "vinculacao_pagamento",
                {
                    "nPag": "1",
                    "idTransacao": "E1234567820261215ABC",
                    "tpMeioPgto": "17",
                    "CNPJReceb": "11222333000181",
                    "CNPJBasePSP": "60701190",
                },
            ),
            ("cancelamento_vinculacao", {"nProtVincPgto": c.PROTOCOLO_EVENTO}),
        ],
    )
    async def test_evento_novo_pela_v1_depois_pela_v2_e_repetido(
        self, cliente, tenant, transporte_falso, tipo, dados
    ) -> None:
        """Pedido da coordenação: o mesmo evento pela /v1, depois pela /v2 e de novo pela /v2. Os três admitem
        mais de uma sequência: o da /v2 é outro registro, e a repetição devolve o mesmo, sem 500 nem reenvio."""
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        ).json()["chave"]
        enviados: list[str] = []

        def responde(pedido_xml: bytes) -> bytes:
            inf = c.pedido_do_envio(pedido_xml).find(f"{NS}infEvento")
            enviados.append(inf.findtext(f"{NS}nSeqEvento"))
            return c.ret_evento(
                chave,
                tpEvento=inf.findtext(f"{NS}tpEvento"),
                nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
            )

        _autorizador(transporte_falso, responde)
        dados_v1 = {k: int(v) if k.endswith("_cents") else v for k, v in dados.items()}
        pela_v1 = await cliente.post(
            f"/v1/bpe/{chave}/eventos",
            json={"tipo": tipo, "dados": dados_v1},
            headers=tenant["cabecalho"],
        )
        assert pela_v1.status_code == 200 and pela_v1.json()["aceito"] is True, pela_v1.text

        pela_v2 = await self._evento(
            cliente, tenant, ref, tipo=tipo, idempotencia="evento-0001", dados=dados
        )
        repetido = await self._evento(
            cliente, tenant, ref, tipo=tipo, idempotencia="evento-0001", dados=dados
        )

        assert pela_v2.status_code == 201, pela_v2.text
        assert pela_v2.json()["estado"] == "registrado" and pela_v2.json()["sequencia"] == 2
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        assert enviados == ["1", "2"]

    async def test_onb_041_evento_fora_do_modelo_e_estado(self, cliente, tenant) -> None:
        corpo = await self._autorizada(cliente, tenant)
        ref = corpo["referencia"]

        cce = await self._evento(cliente, tenant, ref, tipo="carta_correcao")
        assert cce.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
        curta = await self._evento(cliente, tenant, ref, dados={"justificativa": "curta"})
        assert curta.json()["codigo"] == "REGRA_LEIAUTE"

        rejeitada = pedido(cenario_simulacao="rejeitar")
        await _emitir(cliente, tenant, rejeitada)
        sem_nota = await self._evento(cliente, tenant, rejeitada["referencia"])
        assert sem_nota.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        sem_xml = await cliente.get(
            f"/v2/bpe/documentos/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        tipo_desconhecido = await cliente.get(
            f"/v2/bpe/documentos/{ref}/eventos/encerramento/1/xml", headers=tenant["cabecalho"]
        )
        assert tipo_desconhecido.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"

    async def test_cancelamento_em_homologacao_rejeitado_timeout_e_repeticao(
        self, cliente, tenant, transporte_falso, monkeypatch, sessao_db
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
        corpo = await self._autorizada(cliente, tenant, ambiente="homologacao")
        ref = corpo["referencia"]
        chave = (
            await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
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

        from app.bpe import servico
        from app.core.circuit import CircuitoAberto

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
        documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
        assert documento.json()["estado"] == "cancelamento_pendente"


class TestRotasGenericas:
    async def test_onb_003_rotas_sem_motor_do_bpe_recusam_e_capacidades_listam(
        self, cliente, tenant
    ) -> None:
        for rota in ("/v2/bpe/contingencia?uf=RS",):
            resposta = await cliente.get(rota, headers=tenant["cabecalho"])
            assert resposta.status_code == 409, resposta.text
            assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
        capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
        bpe = next(m for m in capacidades["modelos"] if m["modelo"] == "bpe")
        assert bpe["motor_v2"] is True and bpe["leiaute"]["versao"] == "1.00"
        assert bpe["servicos"]["inutilizacao"] is False
        assert [(e["tipo"], e["implementado"]) for e in bpe["eventos"]] == [
            ("cancelamento", True),
            ("nao_embarque", True),
            ("alteracao_poltrona", True),
            ("fornecimento_nao_realizado", True),
            ("excesso_bagagem", True),
            ("vinculacao_pagamento", True),
            ("cancelamento_vinculacao", True),
            ("confirmacao_embarque", False),
            ("cancelamento_confirmacao_embarque", False),
        ]
        indisponiveis = {
            i["capacidade"]: i["motivo"] for i in bpe["conteudo_fiscal"]["indisponiveis"]
        }
        assert "XSD da NT 2026.006" in indisponiveis["eventos 110130/110131"]
        # CNPJ alfanumérico (NT Conjunta DF-e 2025.001): aceito do pedido ao cancelamento, com a vigência por ambiente.
        assert "CNPJ alfanumérico do emitente" not in indisponiveis
        versao = (await cliente.get("/v2/version")).json()
        assert {
            "modelo": "bpe",
            "versao": "1.00",
            "pacote": "PL_BPe_100b NT2026.005 RTC SN 1.01",
        } in versao["leiautes"]

    async def test_documento_inexistente_e_sem_xml(self, cliente, tenant) -> None:
        inexistente = await cliente.get(
            f"/v2/bpe/documentos/{'b' * 32}", headers=tenant["cabecalho"]
        )
        assert inexistente.status_code == 404

        rejeitada = pedido(cenario_simulacao="rejeitar")
        await _emitir(cliente, tenant, rejeitada)
        sem_xml = await cliente.get(
            f"/v2/bpe/documentos/{rejeitada['referencia']}/xml", headers=tenant["cabecalho"]
        )
        assert sem_xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        # Sem prova, o PDF sai do XML assinado com a marca de sem valor fiscal.
        pdf = await cliente.get(
            f"/v2/bpe/documentos/{rejeitada['referencia']}/pdf", headers=tenant["cabecalho"]
        )
        assert pdf.status_code == 200

    async def test_pdf_sem_xml_gerado(self, cliente, tenant, sessao_db) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        await sessao_db.execute(update(DocumentoV2).values(fiscal_document_id=None))
        await sessao_db.commit()

        pdf = await cliente.get(
            f"/v2/bpe/documentos/{corpo['referencia']}/pdf", headers=tenant["cabecalho"]
        )

        assert pdf.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        reconsulta = await cliente.post(
            f"/v2/bpe/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )
        assert reconsulta.json()["chave"] is None


def test_onb_031_prova_exige_nprot_de_15_digitos() -> None:
    from app.api.v2.bpe import prova_completa

    prova = {
        "cStat": "100",
        "nProt": c.PROTOCOLO,
        "chave": "43261211222333000181630010000000011123456785",
        "tpAmb": "2",
        "dhRecbto": c.DH_RECEBIMENTO,
    }
    assert prova_completa(prova, tp_amb="2", chave=prova["chave"]) is True
    assert (
        prova_completa({**prova, "nProt": c.PROTOCOLO[:14]}, tp_amb="2", chave=prova["chave"])
        is False
    )
    assert prova_completa(prova, tp_amb="2", chave=prova["chave"][:43] + "0") is False


def test_motor_proprio_usa_so_a_interface_publica_de_documentos_e_tem_router(app_teste) -> None:
    """A NF3e vai usar o mesmo caminho: nada de função privada de `documentos.py`, e todo modelo registrado em
    `MOTORES_PROPRIOS` tem o router próprio montado."""
    import ast
    from pathlib import Path

    from app.api.v2 import documentos

    arvore = ast.parse(Path("app/api/v2/bpe.py").read_text(encoding="utf-8"))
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


async def test_evento_134_registra_sem_cancelar_o_bpe(cliente, tenant, transporte_falso) -> None:
    """MOC BP-e 1.00b §6: o 134 vincula o evento a um BP-e em situação diferente de autorizado."""
    _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
    corpo = await TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    ref = corpo["referencia"]
    chave = (await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])).json()[
        "chave"
    ]
    _autorizador(transporte_falso, lambda pedido_xml: c.ret_evento(chave, cstat="134"))

    evento = await TestEventos()._evento(cliente, tenant, ref)

    assert evento.status_code == 201, evento.text
    assert evento.json()["estado"] == "registrado"
    documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "autorizado"


async def test_soap_fault_na_primeira_tentativa_do_evento_fica_sem_desfecho(
    cliente, tenant, transporte_falso
) -> None:
    _autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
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
    eventos = await cliente.get(f"/v2/bpe/documentos/{ref}/eventos", headers=tenant["cabecalho"])
    assert [e["estado"] for e in eventos.json()] == ["situacao_incerta"]
    documento = await cliente.get(f"/v2/bpe/documentos/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "cancelamento_pendente"


async def test_reconsulta_de_bpe_ja_cancelado_nao_o_da_como_autorizado(
    cliente, tenant, transporte_falso
) -> None:
    """Defeito 2: a consulta prova a autorização e o cancelamento (101) do bilhete que ficou sem resposta; o estado é
    `cancelado`, nunca `autorizado`."""

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    corpo = pedido(ambiente="homologacao")
    assert (await _emitir(cliente, tenant, corpo)).status_code == 504
    rota = f"/v2/bpe/documentos/{corpo['referencia']}"
    chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
    _autorizador(transporte_falso, lambda pedido_xml: c.ret_cons_sit(chave, cstat="101"))

    reconsultada = await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])

    assert reconsultada.json()["estado"] == "cancelado"
    assert reconsultada.json()["prova"]["nProt"] == c.PROTOCOLO


async def _autorizar_no_banco(sessao_db, chave: str) -> None:
    """Outra transação grava a autorização do documento (a consulta, por exemplo)."""
    from app.bpe import autorizacao
    from app.core import servicos_soap
    from app.nfe.soap import desenvelopar

    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    retorno = autorizacao.interpretar_retorno(
        desenvelopar(c.ret_bpe(chave), servicos_soap.BPE_RECEPCAO)
    )
    proc = autorizacao.montar_proc(documento.xml_assinado.encode(), retorno.protocolo_xml)
    await sessao_db.execute(
        update(FiscalDocument).values(
            xml_autorizado=proc.decode(), protocolo=c.PROTOCOLO, codigo_status="100"
        )
    )
    await sessao_db.commit()


async def test_fault_depois_que_outra_transacao_autorizou_nao_vira_erro_envio(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    async def autoriza_e_recusa(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        await _autorizar_no_banco(sessao_db, c.chave_do_envio(corpo))
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )

    transporte_falso["impl"] = autoriza_e_recusa
    corpo = pedido(ambiente="homologacao")
    assert (await _emitir(cliente, tenant, corpo)).status_code == 504

    estado = await cliente.get(
        f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
    )
    assert estado.json()["estado"] == "autorizado"


async def test_reconsulta_nao_troca_o_veredito_gravado_durante_a_rede(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    corpo = pedido(ambiente="homologacao")
    assert (await _emitir(cliente, tenant, corpo)).status_code == 504
    rota = f"/v2/bpe/documentos/{corpo['referencia']}"
    chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]

    async def outra_reconsulta_conclui(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        await _autorizar_no_banco(sessao_db, chave)
        await sessao_db.execute(update(DocumentoV2).values(estado="autorizado"))
        await sessao_db.commit()
        return c.ret_cons_sit(chave, cstat="217", com_protocolo=False)

    transporte_falso["impl"] = outra_reconsulta_conclui
    reconsultada = await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])

    assert reconsultada.json()["estado"] == "autorizado"


async def test_bpeproc_gravado_sem_infprot_nao_derruba_a_leitura(
    cliente, tenant, sessao_db
) -> None:
    """Contraprova do ponto 9: o XML vem do banco, e `assert` sobre ele vira 500 (ou some com `python -O`). O que
    não traz o `infProt` não é prova: a leitura responde com a prova vazia."""
    corpo = pedido()
    await _emitir(cliente, tenant, corpo)
    await sessao_db.execute(
        update(FiscalDocument).values(
            xml_autorizado=f'<bpeProc xmlns="{c.NS}" versao="1.00"><BPe/></bpeProc>'
        )
    )
    await sessao_db.commit()

    resposta = await cliente.get(
        f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["prova"]["cStat"] is None and resposta.json()["prova"]["nProt"] is None
