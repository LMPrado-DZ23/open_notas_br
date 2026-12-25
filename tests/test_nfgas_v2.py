"""`/v2/nfgas/documentos`: a NFGas no contrato v2, com cada ONB aplicável citado no teste que o prova.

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

from tests import nfgas_comum as c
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
    dados = await c.tenant_nfgas(cliente, sessao_db)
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
        "/v2/nfgas/documentos",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


def _autorizador(estado, resposta):
    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return resposta(corpo)

    estado["impl"] = responder


async def _evento(cliente, tenant, referencia, tipo, dados, idempotencia=None):
    return await cliente.post(
        f"/v2/nfgas/documentos/{referencia}/eventos",
        json={"tipo": tipo, "idempotencia": idempotencia or uuid.uuid4().hex, "dados": dados},
        headers=tenant["cabecalho"],
    )


class TestEmissao:
    async def test_onb_190_031_simulacao_autoriza_com_prova_e_xml_pdf(
        self, cliente, tenant, sessao_db
    ) -> None:
        corpo = pedido()
        resposta = await _emitir(cliente, tenant, corpo)

        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["modelo"] == "nfgas" and saida["estado"] == "autorizado"
        assert saida["leiaute"] == {"versao": "1.00", "pacote": "PL_NFGas NT2026.004 RTC 1.02"}
        prova = saida["prova"]
        assert (
            prova["cStat"] == "100" and len(prova["nProt"]) == 16 and prova["chave"][20:22] == "76"
        )
        assert (await sessao_db.scalars(select(DocumentoV2))).one().sequencia_aviso == 1
        rota = f"/v2/nfgas/documentos/{corpo['referencia']}"
        xml = await cliente.get(f"{rota}/xml", headers=tenant["cabecalho"])
        assert erros_xsd(xml.content, "nfgas-1.00/procNFGas_v1.00.xsd") == []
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
            f"/v2/nfgas/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )

        assert reconsulta.status_code == 200, reconsulta.text
        assert reconsulta.json()["estado"] == "erro_envio"

    async def test_homologacao_transmite_para_o_endpoint_e_recusa_regra(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
        assert (await _emitir(cliente, tenant, pedido(ambiente="homologacao"))).json()[
            "estado"
        ] == "autorizado"
        documento = c.documento()
        documento["total"]["vNF_cents"] = 1
        recusada = await _emitir(cliente, tenant, pedido(documento=documento))
        assert recusada.status_code == 422 and recusada.json()["codigo"] == "TOTAL_DIVERGENTE"

    async def test_status_servico_e_capacidades(self, cliente, tenant, transporte_falso) -> None:
        simulado = await cliente.get(
            "/v2/nfgas/status-servico",
            params={"uf": "RS", "ambiente": "simulacao"},
            headers=tenant["cabecalho"],
        )
        assert simulado.status_code == 200, simulado.text
        assert simulado.json()["cStat"] == "107" and simulado.json()["em_operacao"] is True
        _autorizador(transporte_falso, lambda corpo: c.ret_status("109"))
        real = await cliente.get(
            "/v2/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        assert real.json()["em_operacao"] is False
        for falha, codigo in ((TimeoutError("x"), "AUTORIZADOR_INACESSIVEL"),):

            def erro(corpo, falha=falha):
                raise falha

            _autorizador(transporte_falso, erro)
            assert (
                await cliente.get(
                    "/v2/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
                )
            ).json()["codigo"] == codigo

        capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
        nfgas = next(m for m in capacidades["modelos"] if m["modelo"] == "nfgas")
        assert nfgas["motor_v2"] is True and nfgas["codigo"] == "76"
        assert (
            nfgas["servicos"]["status_servico"] is True
            and nfgas["servicos"]["inutilizacao"] is False
        )
        assert [e["codigo"] for e in nfgas["eventos"]] == ["110111", "110300", "110301"]
        # Nenhum grupo com fonte é recusado, e a contingência off-line também sai pelo /v2.
        assert nfgas["conteudo_fiscal"]["indisponiveis"] == []
        assert nfgas["contingencia"] == ["offline"]

    async def test_status_recusado_pelo_autorizador(
        self, cliente, tenant, transporte_falso
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        def fault(corpo):
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, fault)
        resposta = await cliente.get(
            "/v2/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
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
        rota = f"/v2/nfgas/documentos/{corpo['referencia']}"
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()[
            "estado"
        ] == "cancelado"
        xml = await cliente.get(f"{rota}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"])
        assert erros_xsd(xml.content, "nfgas-1.00/procEventoNFGas_v1.00.xsd") == []
        assert len((await cliente.get(f"{rota}/eventos", headers=tenant["cabecalho"])).json()) == 1

    async def test_cancelada_pela_v1_e_pedida_de_novo_pela_v2_nao_quebra(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """A NF3e dava 500 aqui: o serviço devolve "já registrado" sem commit e a rota relia um evento não
        gravado. Pela rota real: a v1 cancela, e o mesmo cancelamento pedido pela v2 volta registrado."""
        _autorizador(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
        corpo = pedido(ambiente="homologacao")
        chave = (await _emitir(cliente, tenant, corpo)).json()["chave"]
        _autorizador(transporte_falso, lambda corpo: c.ret_do_evento_enviado(corpo))
        v1 = await cliente.post(
            f"/v1/nfgas/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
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
        rota = f"/v2/nfgas/documentos/{referencia}"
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
        assert erros_xsd(xml.content, "nfgas-1.00/procEventoNFGas_v1.00.xsd") == []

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
        _autorizador(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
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

        _autorizador(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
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
            f"/v2/nfgas/documentos/{corpo['referencia']}/eventos", headers=tenant["cabecalho"]
        )
        assert lista.json()[0]["estado"] == "situacao_incerta"

    async def test_rejeicao_do_evento_e_gravada(self, cliente, tenant, transporte_falso) -> None:
        _autorizador(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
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
