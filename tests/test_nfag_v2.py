"""`/v2/nfag/documentos`: a NFAg no contrato v2, com cada ONB aplicável citado no teste que o prova.

Rota real, PostgreSQL real; o autorizador é o simulador em processo (`simulacao`) ou o transporte falso
(`homologacao`). Nada sai da máquina. Também prova a vinculação de pagamento (110300) e o cancelamento dela (110301)
pelo v2 (NT 2026.001 v1.01 §3 e §4).
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import NfeEvento
from sqlalchemy import select

from tests import nfag_comum as c
from tests.contrato_v2_comum import envelhecer_envios
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
JUSTIFICATIVA = {"justificativa": "erro de faturamento do periodo"}
PAGAMENTO = {
    "idTransacao": "PIX-0001",
    "tpMeioPgto": "17",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfag(cliente, sessao_db)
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
        "dhEmi": c.DH_EMI,
        "emitente": c.emitente(),
        "documento": c.documento(),
    }
    corpo.update(extra)
    return corpo


async def _emitir(cliente, tenant, corpo):
    return await cliente.post(
        "/v2/nfag/documentos",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


def _autorizador(estado, resposta):
    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return resposta(corpo)

    estado["impl"] = responder


async def _evento(cliente, tenant, referencia, tipo, dados, idempotencia=None):
    return await cliente.post(
        f"/v2/nfag/documentos/{referencia}/eventos",
        json={"tipo": tipo, "idempotencia": idempotencia or uuid.uuid4().hex, "dados": dados},
        headers=tenant["cabecalho"],
    )


class TestEmissao:
    async def test_onb_210_031_simulacao_autoriza_com_prova_e_xml_pdf(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        resposta = await _emitir(cliente, tenant, corpo)

        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["modelo"] == "nfag" and saida["estado"] == "autorizado"
        assert saida["leiaute"] == {"versao": "1.00", "pacote": "PL_NFAg NT2026.004 RTC 1.02"}
        prova = saida["prova"]
        assert (
            prova["cStat"] == "100" and len(prova["nProt"]) == 16 and prova["chave"][20:22] == "75"
        )
        assert (await sessao_db.scalars(select(DocumentoV2))).one().sequencia_aviso == 1
        rota = f"/v2/nfag/documentos/{corpo['referencia']}"
        xml = await cliente.get(f"{rota}/xml", headers=tenant["cabecalho"])
        assert erros_xsd(xml.content, "nfag-1.00/procNFAg_v1.00.xsd") == []
        pdf = await cliente.get(f"{rota}/pdf", headers=tenant["cabecalho"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        repetido = await _emitir(cliente, tenant, corpo)
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True

    async def test_onb_022_rejeitada_e_substituida_reaproveita_o_numero(
        self, cliente, tenant
    ) -> None:
        rejeitada = pedido(cenario_simulacao="rejeitar")
        assert (await _emitir(cliente, tenant, rejeitada)).json()["estado"] == "rejeitado"

        nova = pedido(substitui_referencia=rejeitada["referencia"])
        saida = (await _emitir(cliente, tenant, nova)).json()

        assert saida["estado"] == "autorizado" and saida["numero"] == 1

    async def test_onb_033_sem_resposta_fica_incerta_e_reconsulta_217_vira_erro_envio(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido(cenario_simulacao="sem_resposta")
        incerta = await _emitir(cliente, tenant, corpo)
        assert incerta.status_code == 504 and incerta.json()["pode_ter_sido_processada"] is True
        registro = (await sessao_db.scalars(select(DocumentoV2))).one()
        registro.created_at = registro.created_at.replace(year=2025)
        registro.updated_at = registro.updated_at.replace(year=2025)
        await sessao_db.commit()

        reconsulta = await cliente.post(
            f"/v2/nfag/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )

        assert reconsulta.status_code == 200, reconsulta.text
        assert reconsulta.json()["estado"] == "erro_envio"

    async def test_homologacao_transmite_para_o_endpoint_e_recusa_regra(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        assert (await _emitir(cliente, tenant, pedido(ambiente="homologacao"))).json()[
            "estado"
        ] == "autorizado"
        documento = c.documento()
        documento["total"]["vNF_cents"] = 1
        recusada = await _emitir(cliente, tenant, pedido(documento=documento))
        assert recusada.status_code == 422 and recusada.json()["codigo"] == "TOTAL_DIVERGENTE"

    async def test_status_servico_e_capacidades(self, cliente, tenant, transporte_falso) -> None:
        simulado = await cliente.get(
            "/v2/nfag/status-servico",
            params={"uf": "RS", "ambiente": "simulacao"},
            headers=tenant["cabecalho"],
        )
        assert simulado.status_code == 200, simulado.text
        assert simulado.json()["cStat"] == "107" and simulado.json()["em_operacao"] is True
        _autorizador(transporte_falso, lambda corpo: c.ret_status("109"))
        real = await cliente.get(
            "/v2/nfag/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert real.json()["em_operacao"] is False
        for falha, codigo in ((TimeoutError("x"), "AUTORIZADOR_INACESSIVEL"),):

            def erro(corpo, falha=falha):
                raise falha

            _autorizador(transporte_falso, erro)
            assert (
                await cliente.get(
                    "/v2/nfag/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
                )
            ).json()["codigo"] == codigo

        capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
        nfag = next(m for m in capacidades["modelos"] if m["modelo"] == "nfag")
        assert nfag["motor_v2"] is True and nfag["codigo"] == "75"
        assert (
            nfag["servicos"]["status_servico"] is True and nfag["servicos"]["inutilizacao"] is False
        )
        assert [e["codigo"] for e in nfag["eventos"]] == ["110111", "110300", "110301"]
        # Nenhum grupo com fonte é recusado, e a contingência off-line também sai pelo /v2.
        assert nfag["conteudo_fiscal"]["indisponiveis"] == []
        assert nfag["contingencia"] == ["offline"]

    async def test_status_recusado_pelo_autorizador(
        self, cliente, tenant, transporte_falso
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        def fault(corpo):
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, fault)
        resposta = await cliente.get(
            "/v2/nfag/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"


class TestEventos:
    async def test_onb_040_052_cancelamento_com_prova_e_xml(self, cliente, tenant) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)

        evento = await _evento(cliente, tenant, corpo["referencia"], "cancelamento", JUSTIFICATIVA)

        assert evento.status_code == 201, evento.text
        assert (
            evento.json()["estado"] == "registrado"
            and evento.json()["prova_evento"]["cStat"] == "135"
        )
        rota = f"/v2/nfag/documentos/{corpo['referencia']}"
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()[
            "estado"
        ] == "cancelado"
        xml = await cliente.get(f"{rota}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"])
        assert erros_xsd(xml.content, "nfag-1.00/procEventoNFAg_v1.00.xsd") == []
        assert len((await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()) == 1

    async def test_cancelada_pela_v1_e_pedida_de_novo_pela_v2_nao_quebra(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """A NF3e dava 500 aqui: o serviço devolve "já registrado" sem commit e a rota relia um evento não
        gravado. Pela rota real: a v1 cancela, e o mesmo cancelamento pedido pela v2 volta registrado."""
        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]
        _autorizador(transporte_falso, lambda corpo: c.ret_do_evento_enviado(corpo))
        v1 = await cliente.post(
            f"/v1/nfag/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
        )
        assert v1.status_code == 200, v1.text

        v2 = await _evento(cliente, tenant, corpo["referencia"], "cancelamento", JUSTIFICATIVA)

        assert v2.status_code == 201, v2.text
        assert v2.json()["estado"] == "registrado" and v2.json()["prova_evento"]["cStat"] == "135"

    async def test_vinculacao_e_cancelamento_da_vinculacao_pelo_v2(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)
        referencia = corpo["referencia"]

        vinculo = await _evento(
            cliente, tenant, referencia, "vinculacao_pagamento", PAGAMENTO, "vinc-0000000001"
        )
        assert vinculo.status_code == 201, vinculo.text
        assert vinculo.json()["estado"] == "registrado" and vinculo.json()["sequencia"] == 1
        segunda = await _evento(
            cliente,
            tenant,
            referencia,
            "vinculacao_pagamento",
            {**PAGAMENTO, "idTransacao": "PIX-0002"},
        )
        assert segunda.json()["sequencia"] == 2
        cancelado = await _evento(
            cliente,
            tenant,
            referencia,
            "cancelamento_vinculacao",
            {"idempotencia_vinculacao": "vinc-0000000001"},
        )
        assert cancelado.status_code == 201, cancelado.text
        assert cancelado.json()["estado"] == "registrado"
        # Só o cancelamento (110111) muda o estado da nota.
        rota = f"/v2/nfag/documentos/{referencia}"
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()[
            "estado"
        ] == "autorizado"
        tipos = sorted(
            (e.tipo_evento, e.sequencia) for e in (await sessao_db.scalars(select(NfeEvento))).all()
        )
        assert tipos == [("110300", 1), ("110300", 2), ("110301", 1)]
        xml = await cliente.get(
            f"{rota}/eventos/vinculacao_pagamento/2/xml", headers=tenant["cabecalho"]
        )
        assert erros_xsd(xml.content, "nfag-1.00/procEventoNFAg_v1.00.xsd") == []

    @pytest.mark.parametrize(
        ("tipo", "dados", "codigo"),
        [
            ("vinculacao_pagamento", {**PAGAMENTO, "CNPJReceb": "11222333000180"}, "REGRA_LEIAUTE"),
            ("vinculacao_pagamento", {**PAGAMENTO, "extra": "x"}, "PEDIDO_INVALIDO"),
            ("vinculacao_pagamento", {"idTransacao": "PIX-1"}, "PEDIDO_INVALIDO"),
            ("vinculacao_pagamento", {**PAGAMENTO, "nPag": "0"}, "PEDIDO_INVALIDO"),
            (
                "cancelamento_vinculacao",
                {"idempotencia_vinculacao": "nao-existe"},
                "EVENTO_NAO_PERMITIDO_NO_ESTADO",
            ),
            ("cancelamento", {"justificativa": "curta"}, "PEDIDO_INVALIDO"),
            ("carta_correcao", {}, "EVENTO_INEXISTENTE_NO_MODELO"),
        ],
        ids=[
            "cnpj-receb-l11",
            "dado-a-mais",
            "dado-faltando",
            "npag-zero",
            "q05",
            "xjust",
            "inexistente",
        ],
    )
    async def test_eventos_recusados_antes_da_rede(
        self, cliente, tenant, tipo, dados, codigo
    ) -> None:
        corpo = pedido()
        await _emitir(cliente, tenant, corpo)

        recusado = await _evento(cliente, tenant, corpo["referencia"], tipo, dados)

        assert recusado.json()["codigo"] == codigo, recusado.text

    async def test_evento_sem_resposta_repetido_reenvia_a_mesma_intencao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        await _emitir(cliente, tenant, corpo)

        def sem_resposta(corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, sem_resposta)
        primeira = await _evento(
            cliente,
            tenant,
            corpo["referencia"],
            "vinculacao_pagamento",
            PAGAMENTO,
            "vinc-0000000009",
        )
        assert primeira.status_code == 504
        enviados: list[bytes] = []

        def registra(corpo):
            enviados.append(corpo)
            return c.ret_do_evento_enviado(corpo)

        _autorizador(transporte_falso, registra)
        repetida = await _evento(
            cliente,
            tenant,
            corpo["referencia"],
            "vinculacao_pagamento",
            PAGAMENTO,
            "vinc-0000000009",
        )

        assert repetida.status_code == 201, repetida.text
        assert repetida.json()["sequencia"] == 1
        registros = (await sessao_db.scalars(select(NfeEvento))).all()
        assert len(registros) == 1 and registros[0].proc_evento is not None

    async def test_evento_com_fault_fica_sem_desfecho(
        self, cliente, tenant, transporte_falso
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        await _emitir(cliente, tenant, corpo)

        def fault(corpo):
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, fault)
        resposta = await _evento(
            cliente,
            tenant,
            corpo["referencia"],
            "vinculacao_pagamento",
            PAGAMENTO,
            "vinc-0000000007",
        )
        # O Fault não prova que a vinculação ficou de fora: o pedido fica sem desfecho, como na queda.
        assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        lista = await cliente.get(
            f"/v2/nfag/documentos/{corpo['referencia']}/eventos", headers=tenant["cabecalho"]
        )
        assert lista.json()[0]["estado"] == "situacao_incerta"

    @pytest.mark.parametrize("tipo", ["vinculacao_pagamento", "cancelamento"])
    async def test_dois_pedidos_da_mesma_linha_sao_decididos_juntos(
        self, cliente, tenant, transporte_falso, sessao_db, tipo
    ) -> None:
        """O pedido A ficou sem resposta há uma hora; o B (outra `idempotencia`) reenviou a mesma intenção, também sem
        resposta. A reconsulta não decide A pela idade dele: B ainda pode estar a caminho. Antes, A virava
        `nao_registrado`, a linha sumia e B ficava sem saída. Depois da janela, os dois são decididos juntos."""
        from datetime import timedelta

        from app.db.models.contrato_v2 import EventoV2
        from app.db.models.invoice import NfeEvento
        from sqlalchemy import update

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]

        def cai(_corpo):
            raise TimeoutError("sem resposta")

        dados = (
            PAGAMENTO
            if tipo == "vinculacao_pagamento"
            else {"justificativa": "erro de faturamento do periodo"}
        )
        _autorizador(transporte_falso, cai)
        assert (
            await _evento(cliente, tenant, corpo["referencia"], tipo, dados, "pedido-a-0001")
        ).status_code == 504
        await sessao_db.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
        )
        await envelhecer_envios(sessao_db)
        await sessao_db.commit()
        assert (
            await _evento(cliente, tenant, corpo["referencia"], tipo, dados, "pedido-b-0001")
        ).status_code == 504
        _autorizador(transporte_falso, lambda _corpo: c.ret_cons_sit(chave))
        rota = f"/v2/nfag/documentos/{corpo['referencia']}"
        await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])
        estados = [
            e["estado"]
            for e in (await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()
        ]
        assert estados == ["situacao_incerta", "situacao_incerta"]
        sessao_db.expire_all()
        assert len((await sessao_db.scalars(select(NfeEvento))).all()) == 1
        # Passada a janela do mais recente, a consulta que conhece a nota sem o evento decide os dois.
        await sessao_db.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
        )
        await envelhecer_envios(sessao_db)
        await sessao_db.commit()
        await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])
        estados = [
            e["estado"]
            for e in (await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()
        ]
        assert estados == ["nao_registrado", "nao_registrado"]
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []

    async def test_vinculacao_sem_desfecho_em_nota_cancelada_depois_e_decidida(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A vinculação ficou sem resposta e a nota foi cancelada depois. A reconsulta ainda consulta (antes, `cancelado`
        não era consultado e o pedido ficava `situacao_incerta` para sempre) e grava a prova que a consulta lista."""
        from app.db.models.invoice import NfeEvento
        from lxml import etree

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]

        def cai(_corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, cai)
        await _evento(cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO)
        vinculo = (await sessao_db.scalars(select(NfeEvento))).one()
        _autorizador(transporte_falso, lambda corpo: c.ret_do_evento_enviado(corpo))
        cancelado = await _evento(
            cliente,
            tenant,
            corpo["referencia"],
            "cancelamento",
            {"justificativa": "erro de faturamento do periodo"},
        )
        assert cancelado.json()["estado"] == "registrado", cancelado.text
        evento = etree.tostring(etree.fromstring(vinculo.xml_evento.encode())).decode()
        retorno = (
            c.ret_evento(chave, tpEvento=vinculo.tipo_evento, nSeqEvento=str(vinculo.sequencia))
            .decode()
            .split("<nfagResultMsg", 1)[1]
            .split(">", 1)[1]
            .rsplit("</nfagResultMsg>", 1)[0]
        )
        proc = f'<procEventoNFAg xmlns="{c.NS}" versao="1.00">{evento}{retorno}</procEventoNFAg>'
        consultas: list[bytes] = []

        def consulta(corpo_consulta: bytes) -> bytes:
            consultas.append(corpo_consulta)
            return c.ret_cons_sit(chave, cstat="101", eventos=proc)

        _autorizador(transporte_falso, consulta)
        rota = f"/v2/nfag/documentos/{corpo['referencia']}"
        assert (await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])).json()[
            "estado"
        ] == ("cancelado")
        assert len(consultas) == 1
        lista = (await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()
        assert [(e["tipo"], e["estado"]) for e in lista] == [
            ("vinculacao_pagamento", "registrado"),
            ("cancelamento", "registrado"),
        ]

    async def test_consulta_da_v1_nao_solta_a_linha_de_pedido_v2_recente(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A linha da vinculação é velha, mas um pedido do `/v2` recente está ligado a ela (a repetição reenviou a mesma
        intenção): a consulta da v1 não a solta."""
        from datetime import UTC, datetime, timedelta

        from app.db.models.invoice import NfeEvento
        from sqlalchemy import update

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]

        def cai(_corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, cai)
        await _evento(cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO)
        await sessao_db.execute(
            update(NfeEvento).values(
                created_at=datetime.now(UTC) - timedelta(days=1),
                ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
            )
        )
        await sessao_db.commit()
        _autorizador(transporte_falso, lambda _corpo: c.ret_cons_sit(chave))
        resposta = await cliente.post(f"/v1/nfag/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        sessao_db.expire_all()
        assert len((await sessao_db.scalars(select(NfeEvento))).all()) == 1

    async def test_631_gravado_nunca_vira_nao_registrado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A vinculação recebeu 631 sem a prova: o autorizador diz que ela está lá. A consulta que ainda não a lista não
        a dá por ausente, nem depois da janela."""
        from datetime import timedelta

        from app.db.models.contrato_v2 import EventoV2
        from sqlalchemy import update

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]
        _autorizador(transporte_falso, lambda corpo: c.ret_do_evento_enviado(corpo, cstat="631"))
        primeiro = await _evento(
            cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO
        )
        assert primeiro.json()["estado"] == "situacao_incerta", primeiro.text
        await sessao_db.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
        )
        await envelhecer_envios(sessao_db)
        await sessao_db.commit()
        _autorizador(transporte_falso, lambda _corpo: c.ret_cons_sit(chave))
        rota = f"/v2/nfag/documentos/{corpo['referencia']}"
        await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])
        lista = (await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()
        assert [e["estado"] for e in lista] == ["situacao_incerta"]

    async def test_recusa_da_repeticao_sem_resposta_deixa_o_pedido_incerto(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """A vinculação ficou sem resposta; o pedido seguinte do mesmo pagamento reenvia e recebe 108, que não diz se
        a primeira foi registrada: o pedido segue `situacao_incerta`, com o cStat da recusa, nunca `rejeitado`."""
        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        await _emitir(cliente, tenant, corpo)

        def cai(_corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, cai)
        caiu = await _evento(
            cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO
        )
        assert caiu.status_code == 504, caiu.text
        _autorizador(transporte_falso, lambda corpo: c.ret_do_evento_enviado(corpo, cstat="108"))
        outro = await _evento(
            cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO
        )
        assert outro.json()["estado"] == "situacao_incerta", outro.text
        assert outro.json()["rejeicao"]["cStat"] == "108"

    @pytest.mark.parametrize(
        ("caso", "estado"),
        [
            ("listado", "registrado"),
            ("ausente", "nao_registrado"),
            # A sequência listada com outro conteúdo: não é a prova deste pedido, nem a ausência dele.
            ("outro", "situacao_incerta"),
            # Tentativa ainda reservada (em voo): nada é decidido, nem a linha é apagada.
            ("reservado", "situacao_incerta"),
            # Dentro da janela de evento ativo, a ausência ainda não prova nada.
            ("recente", "situacao_incerta"),
            # Pedido sem linha ligada (de antes da intenção gravada): a idade dele decide.
            ("sem_linha", "nao_registrado"),
        ],
    )
    async def test_reconsulta_decide_a_vinculacao_sem_desfecho(
        self, cliente, tenant, transporte_falso, sessao_db, caso, estado
    ) -> None:
        """A vinculação (evento que não é cancelamento) ficou sem desfecho. A reconsulta do documento a decide: a consulta
        lista o `procEventoNFAg` dela, `registrado`; conhece a NFAg sem listar o evento, depois da janela,
        `nao_registrado`."""
        from datetime import UTC, datetime, timedelta

        from app.db.models.contrato_v2 import EventoV2
        from app.db.models.invoice import NfeEvento
        from lxml import etree
        from sqlalchemy import delete, update

        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]

        def cai(_corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, cai)
        await _evento(
            cliente,
            tenant,
            corpo["referencia"],
            "vinculacao_pagamento",
            PAGAMENTO,
            "vinc-0000000008",
        )
        gravado = (await sessao_db.scalars(select(NfeEvento))).one()
        evento = etree.tostring(etree.fromstring(gravado.xml_evento.encode())).decode()
        if caso == "outro":
            inicio = evento.index("<SignatureValue>") + len("<SignatureValue>")
            evento = (
                evento[:inicio] + ("B" if evento[inicio] == "A" else "A") + evento[inicio + 1 :]
            )
        retorno = (
            c.ret_evento(chave, tpEvento=gravado.tipo_evento, nSeqEvento=str(gravado.sequencia))
            .decode()
            .split("<nfagResultMsg", 1)[1]
            .split(">", 1)[1]
            .rsplit("</nfagResultMsg>", 1)[0]
        )
        proc = f'<procEventoNFAg xmlns="{c.NS}" versao="1.00">{evento}{retorno}</procEventoNFAg>'
        listado = caso in ("listado", "outro")
        _autorizador(
            transporte_falso, lambda _corpo: c.ret_cons_sit(chave, eventos=proc if listado else "")
        )
        if caso != "recente":
            await sessao_db.execute(
                update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
            )
            await envelhecer_envios(sessao_db)
        if caso == "reservado":
            await sessao_db.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=5))
            )
        if caso == "sem_linha":
            await sessao_db.execute(delete(NfeEvento))
        await sessao_db.commit()
        await cliente.post(
            f"/v2/nfag/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )
        lista = await cliente.get(
            f"/v2/nfag/documentos/{corpo['referencia']}/eventos", headers=tenant["cabecalho"]
        )
        assert lista.json()[0]["estado"] == estado
        sessao_db.expire_all()
        linhas = (await sessao_db.scalars(select(NfeEvento))).all()
        assert len(linhas) == (0 if caso in ("ausente", "sem_linha") else 1)

    async def test_rejeicao_do_evento_e_gravada(self, cliente, tenant, transporte_falso) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfag(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        await _emitir(cliente, tenant, corpo)
        _autorizador(
            transporte_falso,
            lambda corpo: c.ret_do_evento_enviado(corpo, cstat="1003", protocolo=None),
        )

        resposta = await _evento(
            cliente, tenant, corpo["referencia"], "vinculacao_pagamento", PAGAMENTO
        )

        assert resposta.json()["estado"] == "rejeitado"
        assert resposta.json()["rejeicao"]["cStat"] == "1003"
