"""DC-e (modelo 99) pela rota real `/v1/dce`, PostgreSQL real e transporte falso (nada sai da máquina).

Prova, por célula da matriz da DC-e:

- **geração e XSD**: o XML da rota passa no `dce_v1.00.xsd` carregado pelo teste; fora do leiaute é 422 sem consumir
  número; certificado de outro CNPJ-base é recusado (F03/F05);
- **transmissão e autorização**: envelope SOAP 1.2 com a DC-e em XML puro no `dceDadosMsg` e o QR em CDATA (ZX02-10)
  para a URL da página oficial; só 100 com `nProt` de 16 dígitos desta chave e ambiente autoriza; rejeição, 100 sem
  protocolo, duplicidade 452, timeout, SOAP Fault e circuito aberto;
- **consulta e status**; **cancelamento** com `procEventoDCe`, 573, rejeição, retorno de outro evento e repetição;
- **produção desligada por padrão** e **dado pessoal** fora de log e de mensagem de erro.
"""

from __future__ import annotations

import logging

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.dce import servico
from lxml import etree
from sqlalchemy import select

from tests import dce_comum as c
from tests.disputa import outro_envio_no_meio
from tests.ordem_das_travas_comum import gravador
from tests.verificacao_xmldsig import erros_xsd

__all__ = ["gravador"]

NS = f"{{{c.NS}}}"
URL_HOMOLOGACAO = "https://homologacao.dce.fazenda.pr.gov.br/dce"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
    b"</soap:Envelope>"
)


def _pedido(**extra) -> dict:
    return {"serie": 1, "emissor": c.emissor(), "documento": c.documento(), **extra}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


def _autorizador(estado, *, recepcao=None, consulta=None, evento=None, status=None, enviados=None):
    """Transporte falso que responde por tipo de pedido, com a chave que saiu no envelope."""

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append({"url": url, "corpo": corpo})
        if b"eventoDCe" in corpo:
            return evento(corpo)
        if b"consSitDCe" in corpo:
            return consulta(corpo)
        if b"consStatServDCe" in corpo:
            return status(corpo)
        return recepcao(corpo)

    estado["impl"] = responder


def _chave_evento(corpo: bytes) -> str:
    return etree.fromstring(corpo).findtext(f".//{NS}chDCe")


async def _emitir(cliente, tenant, **extra):
    return await cliente.post(
        "/v1/dce/emitir", json=_pedido(**extra), headers=c.com_idempotencia(tenant["cabecalho"])
    )


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


async def _autorizada(cliente, tenant, transporte_falso) -> str:
    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
    resposta = await _emitir(cliente, tenant)
    assert resposta.json()["autorizado"] is True, resposta.text
    return resposta.json()["chave"]


class TestGeracao:
    async def test_xml_da_rota_passa_no_xsd_e_a_chave_e_do_assinante(self, cliente, tenant) -> None:
        resposta = await cliente.post("/v1/dce", json=_pedido(), headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert erros_xsd(resposta.content, "dce-1.00/dce_v1.00.xsd") == []
        inf = etree.fromstring(resposta.content).find(f"{NS}infDCe")
        chave = inf.attrib["Id"][3:]
        assert chave[:2] == "41" and chave[6:20] == c.CNPJ and chave[20:22] == "99"
        assert chave[25:34] == "000000001" and chave[34:37] == "110"

    async def test_fora_do_xsd_recusa_sem_consumir_numero(self, cliente, tenant) -> None:
        documento = c.documento()
        documento["emit"]["xNome"] = "NOME COM ESPACO "
        recusado = await cliente.post(
            "/v1/dce", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
        assert "/DCe/infDCe/emit/xNome" in recusado.json()["detail"]
        aceito = await cliente.post("/v1/dce", json=_pedido(), headers=tenant["cabecalho"])
        assert etree.fromstring(aceito.content).findtext(f"{NS}infDCe/{NS}ide/{NS}nDC") == "1"

    async def test_certificado_de_outro_cnpj_base_e_recusado(self, cliente, tenant) -> None:
        documento = c.documento()
        documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ_OUTRO}
        resposta = await cliente.post(
            "/v1/dce",
            json=_pedido(emissor={"tipo": "emissao_propria"}, documento=documento),
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert "F03/F05/F05a" in resposta.json()["detail"]

    async def test_sem_certificado_e_recusado(self, cliente, sessao_db, transporte_falso) -> None:
        from tests.nfe_comum import tenant_com_escopo

        dados = await tenant_com_escopo(cliente)
        resposta = await cliente.post("/v1/dce", json=_pedido(), headers=dados["cabecalho"])
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_fisco_e_ect_sao_409(self, cliente, tenant) -> None:
        resposta = await cliente.post(
            "/v1/dce", json=_pedido(emissor={"tipo": "ect"}), headers=tenant["cabecalho"]
        )
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


class TestEmissao:
    async def test_autorizada_grava_o_proc_e_o_envelope_leva_cdata(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_dce(c.chave_do_envio(corpo)),
            enviados=enviados,
        )
        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["cstat"] == "100"
        assert corpo["protocolo"] == c.PROTOCOLO and corpo["tp_emis"] == "1"
        (envio,) = enviados
        assert envio["url"] == f"{URL_HOMOLOGACAO}/DCeAutorizacao"
        assert (
            b'<dceDadosMsg xmlns="http://www.portalfiscal.inf.br/dce/wsdl/DCeAutorizacao">'
            in envio["corpo"]
        )
        assert b"<qrCodDCe><![CDATA[" in envio["corpo"]
        documento = await _documento(sessao_db, corpo["chave"])
        assert erros_xsd(documento.xml_autorizado.encode(), "dce-1.00/procDCe_v1.00.xsd") == []
        xml = await cliente.get(f"/v1/dce/{corpo['chave']}/xml", headers=tenant["cabecalho"])
        assert xml.status_code == 200 and xml.headers["etag"].strip('"') == xml.headers["x-sha256"]

    @pytest.mark.parametrize(
        ("retorno", "cstat", "sem_confirmacao"),
        [
            (lambda chave: c.ret_dce(chave, cstat="215", com_protocolo=False), "215", False),
            (lambda chave: c.ret_dce(chave, protocolo=None), None, True),
            (lambda chave: c.ret_dce(chave, cstat="452"), "452", True),
            (lambda chave: c.ret_dce(c.outra_chave(chave)), None, True),
            (lambda chave: c.ret_dce(c.outra_chave(chave), cstat="215"), None, True),
            (lambda chave: c.ret_dce(chave, tp_amb="1"), None, True),
        ],
        ids=[
            "rejeicao",
            "100-sem-protocolo",
            "duplicidade-452",
            "outra-chave",
            "rejeicao-de-outra-chave",
            "outro-ambiente",
        ],
    )
    async def test_so_100_com_prova_desta_chave_autoriza(
        self, cliente, tenant, transporte_falso, retorno, cstat, sem_confirmacao
    ) -> None:
        _autorizador(transporte_falso, recepcao=lambda corpo: retorno(c.chave_do_envio(corpo)))
        resposta = await _emitir(cliente, tenant)
        corpo = resposta.json()
        assert corpo["autorizado"] is False
        assert corpo["cstat"] == cstat, "rótulo interno nunca sai como cStat"
        assert corpo["sem_confirmacao"] is sem_confirmacao
        xml = await cliente.get(f"/v1/dce/{corpo['chave']}/xml", headers=tenant["cabecalho"])
        assert xml.status_code == 409

    @pytest.mark.parametrize(
        ("antes", "depois"),
        [
            (b"<dhRecbto>2026-12-15", b"<dhRecbto>2026-13-15"),
            (c.PROTOCOLO.encode(), c.PROTOCOLO[:15].encode()),
        ],
        ids=["data", "protocolo-15"],
    )
    async def test_retorno_fora_do_xsd_nao_e_prova(
        self, cliente, tenant, transporte_falso, antes: bytes, depois: bytes
    ) -> None:
        def recepcao(corpo):
            return c.ret_dce(c.chave_do_envio(corpo)).replace(antes, depois)

        _autorizador(transporte_falso, recepcao=recepcao)
        resposta = await _emitir(cliente, tenant)
        assert resposta.status_code == 504, resposta.text
        rota = resposta.json()["proxima_acao"].removeprefix("POST ").removesuffix("/consultar")
        corpo = (await cliente.get(rota, headers=tenant["cabecalho"])).json()
        assert corpo["autorizado"] is False and corpo["sem_confirmacao"] is True
        assert corpo["cstat"] is None and corpo["proxima_acao"] == f"POST {rota}/consultar"

    async def test_timeout_fault_e_circuito(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dce import servico

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        resposta = await _emitir(cliente, tenant)
        assert resposta.status_code == 504 and "consultar" in resposta.json()["proxima_acao"]
        assert f"/{resposta.json()['chave']}/" in resposta.json()["proxima_acao"]

        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        falha = await _emitir(cliente, tenant)
        # O Fault não prova que a DC-e não foi recebida: 504, como a queda.
        assert falha.status_code == 504 and falha.json()["pode_ter_sido_processada"] is True
        gravada = await cliente.get(f"/v1/dce/{falha.json()['chave']}", headers=tenant["cabecalho"])
        assert gravada.json()["motivo"].startswith("SOAP Fault")

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        fechado = await _emitir(cliente, tenant)
        assert "circuito aberto" in fechado.json()["detail"]

    async def test_producao_desligada_por_padrao(self, cliente, tenant, sessao_db) -> None:
        resposta = await _emitir(cliente, tenant, ambiente="producao")
        assert resposta.status_code in (403, 409), resposta.text
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []

    async def test_chave_que_nao_e_do_tenant(
        self, cliente, tenant, sessao_db, transporte_falso
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        outro = await c.tenant_dce(cliente, sessao_db)
        for rota in ("", "/xml", "/dace"):
            resposta = await cliente.get(f"/v1/dce/{chave}{rota}", headers=outro["cabecalho"])
            assert resposta.status_code == 404, rota


class TestStatusEConsulta:
    async def test_status_do_servico(self, cliente, tenant, transporte_falso) -> None:
        enviados: list[dict] = []

        def status(_corpo):
            return c.envelope(
                f'<retConsStatServDCe xmlns="{c.NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>PR</verAplic>'
                "<cStat>107</cStat><xMotivo>Servico em Operacao</xMotivo><cUF>41</cUF>"
                f"<dhRecbto>{c.DH_RECEBIMENTO}</dhRecbto><tMed>1</tMed><xObs>ok</xObs></retConsStatServDCe>",
                "DCeStatusServico",
            )

        _autorizador(transporte_falso, status=status, enviados=enviados)
        resposta = await cliente.get("/v1/dce/status?uf=pr", headers=tenant["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "autorizador": "Ambiente Nacional da DCe",
            "ambiente": "homologacao",
            "cstat": "107",
            "motivo": "Servico em Operacao",
            "em_operacao": True,
            "tempo_medio_s": 1,
            "observacao": "ok",
        }
        assert enviados[0]["url"] == f"{URL_HOMOLOGACAO}/DCeStatusServico"
        assert b"<cUF>41</cUF>" in enviados[0]["corpo"]

    async def test_status_erros(self, cliente, tenant, transporte_falso, monkeypatch) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dce import servico

        assert (
            await cliente.get("/v1/dce/status?uf=XX", headers=tenant["cabecalho"])
        ).status_code == 422
        transporte_falso["resposta"] = FAULT
        assert (
            await cliente.get("/v1/dce/status?uf=PR", headers=tenant["cabecalho"])
        ).status_code == 502

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (
            await cliente.get("/v1/dce/status?uf=PR", headers=tenant["cabecalho"])
        ).status_code == 504

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        resposta = await cliente.get("/v1/dce/status?uf=PR", headers=tenant["cabecalho"])
        assert "circuito aberto" in resposta.json()["detail"]

    async def test_consulta_completa_a_prova_e_marca_o_cancelamento(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_dce(c.chave_do_envio(corpo), protocolo=None),
        )
        chave = (await _emitir(cliente, tenant)).json()["chave"]
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(_chave_evento(corpo)))
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.json()["autorizado"] is True and resposta.json()["cstat"] == "100"

        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(_chave_evento(corpo), cstat="101"),
        )
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        # 101 sem o evento com prova: nem autorizada, nem cancelada.
        corpo = resposta.json()
        assert (corpo["autorizado"], corpo["cancelado"], corpo["sem_confirmacao"]) == (
            False,
            False,
            True,
        )
        assert corpo["cstat"] == "101"
        proc = c.proc_cancelamento(await _documento(sessao_db, chave))
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(_chave_evento(corpo), cstat="101", eventos=proc),
        )
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        corpo = resposta.json()
        assert corpo["cancelado"] is True and corpo["autorizado"] is False
        assert corpo["cstat"] is None, "a cancelada não devolve o 100 da autorização"
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert erros_xsd(registro.xml_evento.encode(), "dce-1.00/eventoDCe_v1.00.xsd") == []
        assert registro.protocolo_evento == c.PROTOCOLO_EVENTO

    async def test_consulta_101_sem_prova_nao_cancela(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_dce(c.chave_do_envio(corpo), protocolo=None),
        )
        chave = (await _emitir(cliente, tenant)).json()["chave"]
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                _chave_evento(corpo), cstat="101", com_protocolo=False
            ),
        )
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.json()["cancelado"] is False and resposta.json()["sem_confirmacao"] is True

    async def test_consulta_fault_e_timeout(self, cliente, tenant, transporte_falso) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.status_code == 502

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        resposta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        assert resposta.status_code == 504

    async def test_dace_completa_e_resumida(self, cliente, tenant, transporte_falso) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        for modelo in ("completa", "resumida"):
            resposta = await cliente.get(
                f"/v1/dce/{chave}/dace?modelo={modelo}", headers=tenant["cabecalho"]
            )
            assert resposta.status_code == 200 and resposta.content.startswith(b"%PDF-")


class TestCancelamento:
    async def _cancelar(self, cliente, tenant, chave: str):
        return await cliente.post(
            f"/v1/dce/{chave}/cancelar",
            json={"justificativa": "DESISTENCIA DO ENVIO PELO REMETENTE"},
            headers=tenant["cabecalho"],
        )

    async def test_registrado_grava_o_proc_e_repetir_nao_reenvia(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        enviados: list[dict] = []
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(_chave_evento(corpo)),
            enviados=enviados,
        )
        resposta = await self._cancelar(cliente, tenant, chave)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json() | {"motivo": None} == {
            "chave": chave,
            "tipo_evento": "110111",
            "sequencia": 1,
            "cstat": "135",
            "motivo": None,
            "protocolo": c.PROTOCOLO_EVENTO,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
            "proxima_acao": None,
        }
        assert enviados[0]["url"] == f"{URL_HOMOLOGACAO}/DCeRecepcaoEvento"
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert erros_xsd(registro.proc_evento.encode(), "dce-1.00/procEventoDCe_v1.00.xsd") == []
        assert (await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ]
        repetido = await self._cancelar(cliente, tenant, chave)
        assert repetido.json()["duplicado"] is True and len(enviados) == 1

    async def test_573_nao_e_aceite_sem_prova_e_a_consulta_completa(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(_chave_evento(corpo), cstat="573", protocolo=None),
        )
        resposta = await self._cancelar(cliente, tenant, chave)
        corpo = resposta.json()
        assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (False, True, False)
        assert corpo["proxima_acao"] == f"POST /v1/dce/{chave}/consultar"
        assert (await _documento(sessao_db, chave)).cancelado_em is None

        evento_assinado = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento
        corpo_evento = etree.fromstring(evento_assinado.encode())
        retorno = etree.fromstring(c.ret_evento(chave)).find(f".//{NS}retEventoDCe")
        proc = (
            f'<procEventoDCe xmlns="{c.NS}" versao="1.00">'.encode()
            + etree.tostring(corpo_evento)
            + etree.tostring(retorno)
            + b"</procEventoDCe>"
        )
        # Primeiro só eventos que não provam o cancelamento: outro tipo e um processado fora do XSD.
        outro_tipo = proc.decode().replace(
            "<tpEvento>110111</tpEvento>", "<tpEvento>110112</tpEvento>", 1
        )
        fora_do_xsd = (
            proc.decode()
            .replace("<xEvento>", "<xEvento>X", 1)
            .replace("<dhRegEvento>2026-12-15", "<dhRegEvento>2026-13-15", 1)
        )
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                chave, cstat="101", eventos=outro_tipo + fora_do_xsd
            ),
        )
        await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        sessao_db.expire_all()
        assert (await sessao_db.scalars(select(NfeEvento))).one().proc_evento is None
        _autorizador(
            transporte_falso,
            consulta=lambda corpo: c.ret_cons_sit(
                chave, cstat="101", eventos=outro_tipo + proc.decode()
            ),
        )
        await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
        sessao_db.expire_all()
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert registro.protocolo_evento == c.PROTOCOLO_EVENTO and registro.proc_evento

    async def test_rejeicao_nao_cancela(self, cliente, tenant, transporte_falso) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(_chave_evento(corpo), cstat="501", protocolo=None),
        )
        resposta = await self._cancelar(cliente, tenant, chave)
        assert resposta.json()["aceito"] is False and resposta.json()["cstat"] == "501"
        assert (await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ] is False

    @pytest.mark.parametrize("duvida", ["queda", "573"])
    async def test_recusa_da_repeticao_nao_encerra_a_duvida(
        self, cliente, tenant, transporte_falso, sessao_db, duvida
    ) -> None:
        """Sem resposta (ou 573) e depois 108: o cancelamento pode estar registrado, e só a consulta decide."""
        chave = await _autorizada(cliente, tenant, transporte_falso)
        respostas: list[str | None] = [None if duvida == "queda" else "573", "108"]

        def responder(corpo: bytes) -> bytes:
            cstat = respostas.pop(0)
            if cstat is None:
                raise TimeoutError("sem resposta")
            return c.ret_evento(_chave_evento(corpo), cstat=cstat, protocolo=None)

        _autorizador(transporte_falso, evento=responder)
        await self._cancelar(cliente, tenant, chave)
        xml = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento

        recusado = await self._cancelar(cliente, tenant, chave)
        # A v1 nunca devolve a dúvida com status de sucesso: 504, em todo modelo.
        assert recusado.status_code == 504, recusado.text
        corpo = recusado.json()
        assert (corpo["cstat"], corpo["desfecho_pendente"]) == ("108", True)
        assert "repita o MESMO pedido" in corpo["proxima_acao"]
        sessao_db.expire_all()
        linha = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (linha.cstat, linha.xml_evento, linha.reservado_ate) == (None, xml, None)

    async def test_recusa_de_quem_perdeu_a_reserva_nao_encerra_a_duvida_da_outra(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """A primeira passa do prazo na rede; a segunda envia e fica sem resposta; a primeira recebe 108."""
        chave = await _autorizada(cliente, tenant, transporte_falso)
        enviados, do_outro = outro_envio_no_meio(
            monkeypatch,
            transporte_falso,
            lambda: self._cancelar(cliente, tenant, chave),
            [c.ret_evento(chave, cstat="108", protocolo=None), TimeoutError("sem resposta")],
        )
        primeira = await self._cancelar(cliente, tenant, chave)
        assert do_outro[0].status_code == 504 and len(enviados) == 2
        assert primeira.json()["cstat"] == "108", primeira.text
        assert primeira.status_code == 504 and primeira.json()["desfecho_pendente"] is True
        sessao_db.expire_all()
        linha = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (linha.cstat, linha.reservado_ate) == (None, None)

    async def test_circuito_aberto_devolve_o_cancelamento_recusado_ao_que_era(
        self, cliente, tenant, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto

        chave = await _autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(_chave_evento(corpo), cstat="501", protocolo=None),
        )
        assert "desfecho_pendente" not in (await self._cancelar(cliente, tenant, chave)).json()
        linha = (await sessao_db.scalars(select(NfeEvento))).one()
        antes = (linha.cstat, linha.motivo, linha.xml_evento)

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(10)

        monkeypatch.setattr(servico, "executar", aberto)
        assert (await self._cancelar(cliente, tenant, chave)).status_code == 504
        sessao_db.expire_all()
        linha = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (linha.cstat, linha.motivo, linha.xml_evento) == antes
        assert linha.reservado_ate is None

    async def test_retorno_de_outro_evento_nao_e_aceite(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        _autorizador(
            transporte_falso,
            evento=lambda corpo: c.ret_evento(_chave_evento(corpo), nSeqEvento="2"),
        )
        resposta = await self._cancelar(cliente, tenant, chave)
        assert resposta.status_code == 504, resposta.text
        assert (await sessao_db.scalars(select(NfeEvento))).one().cstat is None

    async def test_estado_e_falhas_de_rede(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dce import servico

        local = await cliente.post("/v1/dce", json=_pedido(), headers=tenant["cabecalho"])
        chave_local = etree.fromstring(local.content).find(f"{NS}infDCe").attrib["Id"][3:]
        assert (await self._cancelar(cliente, tenant, chave_local)).status_code == 409

        chave = await _autorizada(cliente, tenant, transporte_falso)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (await self._cancelar(cliente, tenant, chave)).status_code == 504
        transporte_falso["impl"] = None
        transporte_falso["resposta"] = FAULT
        assert (
            await self._cancelar(cliente, tenant, chave)
        ).status_code == 504  # o Fault no evento é como a queda

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(10)

        monkeypatch.setattr(servico, "executar", aberto)
        assert (await self._cancelar(cliente, tenant, chave)).status_code == 504

    async def test_justificativa_fora_do_xsd_do_evento(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        resposta = await cliente.post(
            f"/v1/dce/{chave}/cancelar",
            json={"justificativa": "desistencia do envio "},
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["errors"][0]["loc"] == ["body", "justificativa"]
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []

    async def test_servico_recusa_o_que_o_xsd_do_evento_recusa(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        """A rota já confere a forma; quem chama o serviço direto tem a mesma recusa, pelo XSD, sem nada gravado."""
        chave = await _autorizada(cliente, tenant, transporte_falso)
        documento = (
            await sessao_db.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
        ).one()
        dono = await sessao_db.get(Tenant, documento.tenant_id)
        assert dono is not None
        with pytest.raises(ErroDeCliente) as recusa:
            await servico.cancelar(
                sessao_db,
                tenant=dono,
                documento=documento,
                justificativa="desistencia do envio ",
                transporte=None,  # a recusa vem antes da rede
                url="",
            )
        await sessao_db.rollback()
        assert recusa.value.codigo == "REGRA_LEIAUTE"
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []


class TestPrivacidade:
    """CPF, nome e endereço não vão para log, métrica nem mensagem de erro (tarefa, item 3; ADR 0030)."""

    async def test_log_e_metricas_sem_dado_pessoal(
        self, cliente, tenant, transporte_falso, caplog
    ) -> None:
        from app.core.logging import BIBLIOTECAS_QUE_VAZAM_DADO, configurar_logging

        # A configuração do app com LOG_LEVEL=DEBUG (o pior caso): o log que o `signxml` faria do XML canonicalizado
        # fica abaixo do nível das bibliotecas que vazam dado.
        raiz = logging.getLogger()
        anteriores = (raiz.level, list(raiz.handlers))
        niveis = {nome: logging.getLogger(nome).level for nome in BIBLIOTECAS_QUE_VAZAM_DADO}
        configurar_logging("DEBUG", json_output=True)
        raiz.addHandler(caplog.handler)
        caplog.handler.setLevel(logging.DEBUG)
        try:
            await self._emitir_duas(cliente, tenant, transporte_falso)
        finally:
            for manipulador in list(raiz.handlers):
                raiz.removeHandler(manipulador)
            for manipulador in anteriores[1]:
                raiz.addHandler(manipulador)
            raiz.setLevel(anteriores[0])
            for nome, nivel in niveis.items():
                logging.getLogger(nome).setLevel(nivel)
        metricas = await cliente.get("/metrics")
        textos = caplog.text + metricas.text
        assert "requisicao" in caplog.text, "o log da requisição foi capturado"
        for valor in c.DADOS_PESSOAIS:
            assert valor not in textos, valor

    async def _emitir_duas(self, cliente, tenant, transporte_falso) -> None:
        _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        await _emitir(cliente, tenant)
        await _emitir(cliente, tenant, documento={**c.documento(), "total": {"vDC_cents": 1}})

    async def test_422_de_esquema_nao_ecoa_o_corpo(self, cliente, tenant) -> None:
        documento = c.documento()
        documento["emit"]["CPF"] = c.CPF_REMETENTE + "9"
        documento["dest"]["enderDest"]["CEP"] = c.RUA_REMETENTE
        for rota in ("/v1/dce", "/v1/dce/emitir"):
            resposta = await cliente.post(
                rota, json=_pedido(documento=documento), headers=tenant["cabecalho"]
            )
            assert resposta.status_code == 422
            for valor in c.DADOS_PESSOAIS:
                assert valor not in resposta.text, (rota, valor)

    async def test_recusa_de_regra_nao_ecoa_o_corpo(self, cliente, tenant) -> None:
        documento = c.documento()
        documento["emit"]["CPF"] = "11144477736"
        documento["dest"]["CPF"] = "52998224726"
        resposta = await cliente.post(
            "/v1/dce", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        for valor in (*c.DADOS_PESSOAIS, "11144477736", "52998224726"):
            assert valor not in resposta.text


async def test_xml_relido_depois_do_pool_igual_byte_a_byte(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    from app.db.session import dispose_engine

    chave = await _autorizada(cliente, tenant, transporte_falso)
    await dispose_engine()
    xml = await cliente.get(f"/v1/dce/{chave}/xml", headers=tenant["cabecalho"])
    assert xml.status_code == 200
    assert xml.content == (await _documento(sessao_db, chave)).xml_autorizado.encode()


async def test_numeracao_concorrente_em_contextos_independentes_sem_repetir_nem_pular(
    tenant, sessao_db
) -> None:
    import asyncio

    from app.main import criar_app
    from httpx import ASGITransport, AsyncClient

    async def gerar() -> int:
        async with AsyncClient(
            transport=ASGITransport(app=criar_app()), base_url="http://test"
        ) as http:
            resposta = await http.post("/v1/dce", json=_pedido(), headers=tenant["cabecalho"])
            assert resposta.status_code == 200, resposta.text
            return int(etree.fromstring(resposta.content).findtext(f"{NS}infDCe/{NS}ide/{NS}nDC"))

    numeros = await asyncio.gather(*(gerar() for _ in range(5)))

    assert sorted(numeros) == [1, 2, 3, 4, 5]
    sessao_db.expire_all()
    gravados = (await sessao_db.scalars(select(FiscalDocument.numero))).all()
    assert sorted(int(n) for n in gravados) == [1, 2, 3, 4, 5]


async def test_series_e_ambientes_tem_sequencias_proprias(
    cliente, tenant, transporte_falso
) -> None:
    async def numero(**extra) -> str:
        resposta = await cliente.post("/v1/dce", json=_pedido(**extra), headers=tenant["cabecalho"])
        return etree.fromstring(resposta.content).findtext(f"{NS}infDCe/{NS}ide/{NS}nDC")

    assert [await numero(), await numero(serie=2), await numero()] == ["1", "1", "2"]
    serie_910 = await cliente.post("/v1/dce", json=_pedido(serie=910), headers=tenant["cabecalho"])
    assert serie_910.status_code == 422


async def test_a_emissao_trava_o_contador_na_ordem(
    cliente, tenant, transporte_falso, gravador
) -> None:
    await _autorizada(cliente, tenant, transporte_falso)
    gravador.conferir_o_contador()
