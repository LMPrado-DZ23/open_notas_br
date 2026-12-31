"""NF3e pelo contrato `/v2` (Emenda 01 da missão, §3): uma prova por `ONB` aplicável, citado no nome do teste.

`simulacao` usa o autorizador simulado em processo (`app.nf3e.simulador`); `homologacao` usa o dublê de
transporte (`AutorizadorFalso`). Nada sai da máquina. PostgreSQL real.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nf3e import SCHEMA_PROC, SCHEMA_PROC_EVENTO, ler_xml, validar_no_schema
from app.nfe.transporte import ErroSefazDefinitivo
from sqlalchemy import select, update

from tests.contrato_v2_comum import envelhecer_envios
from tests.nf3e_comum import (
    AutorizadorFalso,
    endpoints,
    pedido,
    ret_cons_sit,
    ret_evento,
    ret_nf3e,
)

JUSTIFICATIVA = "Cancelamento por erro na leitura do medidor"
CALCULO = {
    "id": "c5d8a3f0-0000-4000-8000-000000000001",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def emissor(tenant_pronto, sessao_db):
    sessao_db.add_all(endpoints())
    await sessao_db.commit()
    return tenant_pronto


@pytest.fixture
def autorizador(app_teste):
    falso = AutorizadorFalso(
        recepcao=lambda chave: ret_nf3e(chave),
        consulta=lambda chave: ret_cons_sit(chave),
        evento=lambda chave: ret_evento(chave),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    return falso


def _corpo(ambiente: str = "homologacao", **extra) -> dict:
    return {
        **pedido(),
        "referencia": uuid4().hex,
        "ambiente": ambiente,
        "calculo": CALCULO,
        **extra,
    }


async def _emitir(cliente, emissor, corpo: dict):
    return await cliente.post(
        "/v2/nf3e/documentos",
        json=corpo,
        headers={**emissor["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


#: `hash_canonico` do pedido-base que a versão 0edb9caf gravava, antes de o item ganhar `indDevolucao` e `indSemCST`.
HASH_ANTERIOR = "5f67321887943c0838ed34f63851e42daf6ab1fc9da4aeb20571e766f1f25eb7"


async def test_onb_021_pedido_gravado_antes_dos_campos_novos_do_item_continua_o_mesmo(
    cliente, emissor, autorizador, sessao_db
) -> None:
    """O registro com o hash da versão anterior responde 200 com a mesma nota; com um campo novo informado, 409."""
    corpo = _corpo(referencia="a" * 32)
    primeira = await _emitir(cliente, emissor, corpo)
    assert primeira.status_code == 201, primeira.text
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(hash_pedido=HASH_ANTERIOR)
    )
    await sessao_db.commit()

    repetida = await _emitir(cliente, emissor, corpo)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]

    corpo["itens"][0]["indDevolucao"] = "1"
    outra = await _emitir(cliente, emissor, corpo)
    assert outra.status_code == 409 and outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def _registro(referencia: str) -> DocumentoV2:
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as sessao:
        registro = await sessao.scalar(
            select(DocumentoV2).where(DocumentoV2.referencia == referencia)
        )
        assert registro is not None
        return registro


class TestCatalogo:
    async def test_onb_003_capacidades_lista_nf3e_com_motor(self, cliente, tenant_pronto) -> None:
        corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
        nf3e = next(m for m in corpo["modelos"] if m["modelo"] == "nf3e")
        assert (nf3e["codigo"], nf3e["motor_v2"], nf3e["motor_v1"]) == ("66", True, True)
        assert nf3e["ambientes"] == ["simulacao", "homologacao"]
        assert nf3e["leiaute"]["versao"] == "1.00"
        assert nf3e["servicos"] == {
            "inutilizacao": False,
            "series": True,
            "status_servico": True,
            "contingencia_transmitida": False,
            "inutilizacao_encerrada": {},
            "inutilizacao_fonte": None,
        }
        assert {e["tipo"]: e["implementado"] for e in nf3e["eventos"]} == {
            "cancelamento": True,
            "vinculacao_pagamento": True,
            "cancelamento_vinculacao": True,
        }
        assert any(i["capacidade"] == "finNF3e=3" for i in nf3e["conteudo_fiscal"]["indisponiveis"])

    def test_onb_003_conteudo_fiscal_e_imutavel(self) -> None:
        """O mesmo valor serve a todos os pedidos: alterá-lo por referência é recusado."""
        from app.api.v2.documentos import MOTORES_PROPRIOS
        from app.contrato_v2.modelos import ModeloV2
        from app.nf3e.pedido import CAPACIDADES
        from pydantic import ValidationError

        do_motor = MOTORES_PROPRIOS[ModeloV2.NF3E].conteudo_fiscal
        assert do_motor == CAPACIDADES.model_dump(mode="json")
        with pytest.raises(ValidationError):
            CAPACIDADES.grupos = ()
        with pytest.raises(ValidationError):
            CAPACIDADES.indisponiveis[0].motivo = "outro"
        assert isinstance(CAPACIDADES.grupos, tuple)

    async def test_onb_002_version_declara_o_leiaute_da_nf3e(self, cliente) -> None:
        leiautes = (await cliente.get("/v2/version")).json()["leiautes"]
        assert any(item["modelo"] == "nf3e" and item["versao"] == "1.00" for item in leiautes)

    async def test_onb_042_operacao_que_a_nf3e_nao_tem_e_409(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v2/nf3e/inutilizacoes",
            json={
                "referencia": "a" * 32,
                "ambiente": "homologacao",
                "uf": "RS",
                "serie": 1,
                "numero_inicial": 1,
                "numero_final": 1,
                "justificativa": "Numero pulado por falha do sistema",
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


class TestEmissao:
    async def test_onb_070_simulacao_roda_o_caminho_real(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo("simulacao")
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert (saida["estado"], saida["autoridade"], saida["ambiente"]) == (
            "autorizado",
            "simulador",
            "simulacao",
        )
        assert saida["prova"]["nProt"].startswith("9") and len(saida["prova"]["nProt"]) == 16
        assert saida["prova"]["tpAmb"] == "2" and saida["calculo"] == CALCULO
        assert autorizador.chamadas == [], "simulação não usa o transporte real"
        xml = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/xml", headers=emissor["cabecalho"]
        )
        validar_no_schema(ler_xml(xml.content), SCHEMA_PROC, rotulo="nf3eProc")
        pdf = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/pdf", headers=emissor["cabecalho"]
        )
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    async def test_onb_031_homologacao_autorizada_com_prova_completa(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        saida = (await _emitir(cliente, emissor, corpo)).json()
        assert saida["estado"] == "autorizado" and saida["autoridade"] == "sefaz"
        assert saida["prova"]["cStat"] == "100" and saida["numero"] == 1 and saida["serie"] == 1
        assert saida["chave"][20:22] == "66" and saida["prova"]["chave"] == saida["chave"]
        assert saida["leiaute"]["pacote"].startswith("PL_NF3E")
        assert autorizador.servicos() == ["recepcao"]

    async def test_onb_031_cstat_100_sem_protocolo_fica_incerto(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.models.auditoria import AuditoriaEvento
        from app.db.session import obter_sessionmaker

        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave, protocolo=None)
        saida = (await _emitir(cliente, emissor, _corpo())).json()
        assert saida["estado"] == "situacao_incerta" and saida["prova"]["nProt"] is None
        # O que sai (resposta e auditoria) é o gravado (`SEM_CONF`), não o 100 que o autorizador disse.
        async with obter_sessionmaker()() as sessao:
            auditoria = await sessao.scalar(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nf3e.emitir")
            )
        assert auditoria is not None and auditoria.detalhe["cstat"] == "SEM_CONF"

    @pytest.mark.parametrize("alvo", ["outro_ambiente", "outra_chave"])
    async def test_onb_031_protocolo_de_outra_nota_fica_incerto_sem_prova(
        self, cliente, emissor, autorizador, alvo
    ) -> None:
        """O protocolo de outro ambiente ou de outra chave não é prova desta nota: nada é montado nem gravado."""

        def retorno(chave: str) -> bytes:
            if alvo == "outro_ambiente":
                return ret_nf3e(chave).replace(b"<infProt><tpAmb>2", b"<infProt><tpAmb>1")
            outra = chave[:-1] + ("1" if chave[-1] != "1" else "2")
            return ret_nf3e(chave).replace(f"<chNF3e>{chave}".encode(), f"<chNF3e>{outra}".encode())

        autorizador.respostas["recepcao"] = retorno
        corpo = _corpo()
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        saida = (
            await cliente.get(
                f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
            )
        ).json()
        assert saida["estado"] == "situacao_incerta" and saida["prova"]["nProt"] is None

    async def test_onb_033_rejeicao_e_estado_com_texto_literal(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo("simulacao", cenario_simulacao="rejeitar")
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 201
        saida = resposta.json()
        assert saida["estado"] == "rejeitado"
        assert saida["rejeicao"] == {
            "cStat": "999",
            "xMotivo": "SIMULACAO: Rejeicao: Erro nao catalogado",
        }

    async def test_onb_021_mesma_referencia_mesmo_corpo_nao_retransmite(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        primeira = await _emitir(cliente, emissor, corpo)
        segunda = await _emitir(cliente, emissor, corpo)
        assert (primeira.status_code, segunda.status_code) == (201, 200)
        assert (
            segunda.json()["ja_existia"] is True
            and segunda.json()["chave"] == primeira.json()["chave"]
        )
        assert autorizador.servicos() == ["recepcao"]

    async def test_onb_021_mesma_referencia_outro_corpo_e_409(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        resposta = await _emitir(cliente, emissor, {**corpo, "vNF_cents": 1})
        assert resposta.status_code == 409 and resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    async def test_onb_020_cabecalho_divergente(self, cliente, emissor, autorizador) -> None:
        corpo = _corpo()
        resposta = await cliente.post(
            "/v2/nf3e/documentos",
            json=corpo,
            headers={**emissor["cabecalho"], "Idempotency-Key": "outra"},
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"

    async def test_onb_021_022_substituicao_reaproveita_o_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", com_protocolo=False
        )
        rejeitada = _corpo()
        assert (await _emitir(cliente, emissor, rejeitada)).json()["estado"] == "rejeitado"
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave)
        nova = _corpo(substitui_referencia=rejeitada["referencia"])
        saida = (await _emitir(cliente, emissor, nova)).json()
        assert saida["estado"] == "autorizado" and saida["numero"] == 1
        assert saida["substitui_referencia"] == rejeitada["referencia"]
        terceira = await _emitir(
            cliente, emissor, _corpo(substitui_referencia=rejeitada["referencia"])
        )
        assert terceira.status_code == 409
        assert terceira.json()["referencia"] == nova["referencia"]
        assert (await _emitir(cliente, emissor, _corpo())).json()["numero"] == 2

    async def test_onb_021_substituicao_de_autorizada_ou_inexistente(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizada = _corpo()
        await _emitir(cliente, emissor, autorizada)
        nao_final = await _emitir(
            cliente, emissor, _corpo(substitui_referencia=autorizada["referencia"])
        )
        assert (
            nao_final.status_code == 409
            and nao_final.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
        )
        inexistente = await _emitir(cliente, emissor, _corpo(substitui_referencia=uuid4().hex))
        assert inexistente.status_code == 422 and inexistente.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_onb_022_fault_so_libera_o_numero_depois_do_217(
        self, cliente, emissor, autorizador
    ) -> None:
        """SOAP Fault não prova que a NF3e ficou de fora: o número só é reaproveitado depois que a reconsulta
        traz "não consta" (217)."""
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        anterior = _corpo()
        await _emitir(cliente, emissor, anterior)
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave)
        cedo = await _emitir(cliente, emissor, _corpo(substitui_referencia=anterior["referencia"]))
        assert cedo.status_code == 409 and cedo.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
        assert "situacao_incerta" in cedo.json()["detail"]

        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "217", com_protocolo=False)
        reconsulta = await cliente.post(
            f"/v2/nf3e/documentos/{anterior['referencia']}/reconsultar",
            headers=emissor["cabecalho"],
        )
        assert reconsulta.json()["estado"] == "erro_envio"
        assert reconsulta.json()["rejeicao"]["cStat"] == "217"
        nova = await _emitir(cliente, emissor, _corpo(substitui_referencia=anterior["referencia"]))
        assert nova.status_code == 201, nova.text
        assert nova.json()["numero"] == 1 and nova.json()["estado"] == "autorizado"

    async def test_onb_022_fault_que_a_reconsulta_acha_autorizada(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        anterior = _corpo()
        await _emitir(cliente, emissor, anterior)
        reconsulta = await cliente.post(
            f"/v2/nf3e/documentos/{anterior['referencia']}/reconsultar",
            headers=emissor["cabecalho"],
        )
        assert reconsulta.json()["estado"] == "autorizado"

    async def test_onb_023_substituicao_de_outra_serie_e_recusada(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", com_protocolo=False
        )
        rejeitada = _corpo()
        await _emitir(cliente, emissor, rejeitada)
        outra = await _emitir(
            cliente, emissor, _corpo(serie=2, substitui_referencia=rejeitada["referencia"])
        )
        assert outra.status_code == 422 and outra.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "outra identidade" in outra.json()["detail"]

    async def test_onb_022_substituicao_de_erro_envio_sem_documento_reserva_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        """Tentativa terminada em `erro_envio` sem documento fiscal ligado: não há número a reaproveitar."""
        anterior = _corpo()
        await _emitir(cliente, emissor, anterior)
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(DocumentoV2)
                .where(DocumentoV2.referencia == anterior["referencia"])
                .values(estado="erro_envio", fiscal_document_id=None)
            )
            await sessao.commit()
        saida = (
            await _emitir(cliente, emissor, _corpo(substitui_referencia=anterior["referencia"]))
        ).json()
        assert saida["numero"] == 2

    async def test_onb_013_conferencia_recusa_sem_gravar(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo(vNF_cents=1)
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "TOTAL_DIVERGENTE"
        consulta = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert consulta.status_code == 404

    async def test_onb_013_xsd_recusa_com_regra_leiaute(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        corpo["itens"][0]["ICMS"] = {"CST": "00"}
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"

    async def test_onb_070_producao_recusada(self, cliente, emissor, autorizador) -> None:
        resposta = await _emitir(cliente, emissor, _corpo("producao"))
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

    async def test_onb_021_timeout_fica_incerto_e_reconsulta(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
        assert (await _registro(corpo["referencia"])).estado == "situacao_incerta"
        reconsulta = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar", headers=emissor["cabecalho"]
        )
        assert reconsulta.status_code == 200, reconsulta.text
        assert reconsulta.json()["estado"] == "autorizado"
        assert reconsulta.json()["prova"]["nProt"] == "1432600000000001"

    async def test_onb_021_nao_consta_vira_erro_envio_e_pode_ser_substituida(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "217", com_protocolo=False)
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar"

        async def processando(desde: datetime) -> None:
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(
                    update(DocumentoV2)
                    .where(DocumentoV2.referencia == corpo["referencia"])
                    .values(estado="processando", updated_at=desde)
                )
                await sessao.commit()

        # Queda do processo no meio do envio: `processando` recente pode ter o lote a caminho, e o 217 não
        # prova nada; o estado fica como está.
        await processando(datetime.now(UTC))
        saida = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert saida["estado"] == "processando"
        await processando(datetime.now(UTC) - timedelta(hours=1))
        saida = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert saida["estado"] == "erro_envio" and saida["rejeicao"]["cStat"] == "217"
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave)
        nova = await _emitir(cliente, emissor, _corpo(substitui_referencia=corpo["referencia"]))
        assert nova.status_code == 201, nova.text
        assert nova.json()["numero"] == 1

    async def test_onb_070_simulacao_sem_resposta_e_reconsulta_nao_consta(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo("simulacao", cenario_simulacao="sem_resposta")
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 504
        saida = (
            await cliente.post(
                f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar",
                headers=emissor["cabecalho"],
            )
        ).json()
        assert saida["estado"] == "erro_envio" and saida["rejeicao"]["cStat"] == "217"
        assert autorizador.chamadas == []

    async def test_onb_031_reconsulta_traz_autorizacao_e_cancelamento(
        self, cliente, emissor, autorizador
    ) -> None:
        from datetime import datetime as dt

        from app.certificates.cofre import CertificadoA1
        from app.nf3e import evento as evento_nf3e

        from tests.test_fase2_certificado import SENHA, gerar_pfx
        from tests.test_nf3e_rotas_v1 import _proc_evento

        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            chave = await sessao.scalar(select(FiscalDocument.chave))
        assinado = evento_nf3e.montar_cancelamento(
            chave=chave,
            tp_amb="2",
            protocolo="1432600000000001",
            justificativa=JUSTIFICATIVA,
            dh_evento=dt.now().astimezone(),
            certificado=CertificadoA1.de_pfx(gerar_pfx(), SENHA),
        )
        proc = _proc_evento(assinado.decode(), chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=proc)
        saida = (
            await cliente.post(
                f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar",
                headers=emissor["cabecalho"],
            )
        ).json()
        assert saida["estado"] == "cancelado" and saida["prova"]["cStat"] == "100"

    async def test_onb_032_reconsulta_de_estado_final_nao_vai_a_autoridade(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        reconsulta = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar", headers=emissor["cabecalho"]
        )
        assert reconsulta.json()["estado"] == "autorizado" and autorizador.servicos() == [
            "recepcao"
        ]

    async def test_reconsulta_sem_resposta_e_504(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        autorizador.respostas["consulta"] = ConnectionError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        resposta = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 504

    async def test_reconsulta_com_soap_fault_e_502_e_o_estado_fica(
        self, cliente, emissor, autorizador
    ) -> None:
        """SOAP Fault na consulta: 502, nada gravado, o documento segue sem desfecho (antes, 500)."""
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        autorizador.respostas["consulta"] = ErroSefazDefinitivo("soap:Receiver")
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar"
        resposta = await cliente.post(rota, headers=emissor["cabecalho"])
        assert (resposta.status_code, resposta.json()["codigo"]) == (502, "AUTORIZADOR_RECUSOU")
        assert (await _registro(corpo["referencia"])).estado == "situacao_incerta"

    async def test_fault_soap_fica_sem_desfecho(self, cliente, emissor, autorizador) -> None:
        """O SOAP Fault não prova que a NF3e não foi recebida: sem desfecho, como a queda."""
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        corpo = _corpo()
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is True
        registro = await _registro(corpo["referencia"])
        assert registro.estado == "situacao_incerta"

    async def test_erro_envio_de_antes_do_fault_sem_desfecho_que_a_consulta_desmente(
        self, cliente, emissor, autorizador
    ) -> None:
        """Nota gravada quando o SOAP Fault da emissão era `erro_envio` (documento `FAULT`): a consulta diz que ela existe,
        sem o protocolo. Deixa de ser "não saiu", e o número não pode ir para outra nota."""
        from app.db.session import obter_sessionmaker

        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(DocumentoV2).values(estado="erro_envio", rejeicao={"cStat": "FAULT"})
            )
            await sessao.execute(update(FiscalDocument).values(codigo_status="FAULT"))
            await sessao.commit()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, com_protocolo=False)

        saida = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar", headers=emissor["cabecalho"]
        )

        assert saida.status_code == 200, saida.text
        assert (saida.json()["estado"], saida.json()["rejeicao"]) == ("situacao_incerta", None)
        substituta = await _emitir(
            cliente, emissor, _corpo(substitui_referencia=corpo["referencia"])
        )
        assert substituta.status_code == 409, substituta.text
        assert substituta.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"

    async def test_circuito_aberto_nao_grava(self, cliente, emissor, autorizador) -> None:
        from app.core.resiliencia import chave_sefaz

        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-autorizacao", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        corpo = _corpo()
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is False
        consulta = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert consulta.status_code == 404

    async def test_onb_060_aviso_por_mudanca_de_estado(self, cliente, emissor, autorizador) -> None:
        corpo = _corpo()
        saida = (await _emitir(cliente, emissor, corpo)).json()
        assert saida["sequencia_aviso"] == 1
        evento = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos",
            json={
                "tipo": "cancelamento",
                "idempotencia": uuid4().hex,
                "dados": {"justificativa": JUSTIFICATIVA},
            },
            headers=emissor["cabecalho"],
        )
        assert evento.json()["estado"] == "registrado"
        # evento.registrado + documento.estado_alterado (cancelado)
        assert (await _registro(corpo["referencia"])).sequencia_aviso == 3


class TestLeitura:
    async def test_onb_050_xml_so_com_prova(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", com_protocolo=False
        )
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        xml = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/xml", headers=emissor["cabecalho"]
        )
        assert xml.status_code == 409 and xml.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
        # ONB-051: sem prova o DANF3E sai do XML assinado, com a marca de sem valor fiscal.
        pdf = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/pdf", headers=emissor["cabecalho"]
        )
        assert pdf.status_code == 200 and pdf.headers["x-sha256"]

    async def test_onb_051_pdf_sem_xml_e_409(self, cliente, emissor, autorizador) -> None:
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(DocumentoV2).values(fiscal_document_id=None))
            await sessao.commit()
        pdf = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/pdf", headers=emissor["cabecalho"]
        )
        assert pdf.status_code == 409

    async def test_onb_051_pdf_de_xml_quebrado_e_409(self, cliente, emissor, autorizador) -> None:
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(FiscalDocument).values(xml_autorizado="<x/>"))
            await sessao.commit()
        pdf = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/pdf", headers=emissor["cabecalho"]
        )
        assert pdf.status_code == 409 and pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"

    async def test_onb_071_outro_tenant_nao_ve(self, cliente, emissor, autorizador) -> None:
        from tests.nfe_comum import tenant_com_escopo

        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        outro = await tenant_com_escopo(cliente)
        resposta = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=outro["cabecalho"]
        )
        assert resposta.status_code == 404


async def _autorizada(cliente, emissor, ambiente: str = "homologacao") -> dict:
    corpo = _corpo(ambiente)
    saida = (await _emitir(cliente, emissor, corpo)).json()
    assert saida["estado"] == "autorizado"
    return corpo


def _evento(idempotencia: str | None = None, **dados) -> dict:
    return {
        "tipo": "cancelamento",
        "idempotencia": idempotencia or uuid4().hex,
        "dados": {"justificativa": JUSTIFICATIVA, **dados},
    }


class TestEventos:
    async def _pedir(self, cliente, emissor, referencia, evento):
        return await cliente.post(
            f"/v2/nf3e/documentos/{referencia}/eventos", json=evento, headers=emissor["cabecalho"]
        )

    async def test_onb_040_052_cancelamento_com_prova_e_xml_por_rota(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        evento = _evento()
        resposta = await self._pedir(cliente, emissor, corpo["referencia"], evento)
        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["estado"] == "registrado" and saida["sequencia"] == 1
        assert saida["prova_evento"]["nProt"] == "1432600000000099"
        assert saida["prova_evento"]["tpEvento"] == "110111"
        documento = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert documento.json()["estado"] == "cancelado"
        xml = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
            headers=emissor["cabecalho"],
        )
        validar_no_schema(ler_xml(xml.content), SCHEMA_PROC_EVENTO, rotulo="procEventoNF3e")
        repetido = await self._pedir(cliente, emissor, corpo["referencia"], evento)
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        conflito = await self._pedir(
            cliente,
            emissor,
            corpo["referencia"],
            {**evento, "dados": {"justificativa": JUSTIFICATIVA + "!"}},
        )
        assert conflito.status_code == 409
        lista = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos", headers=emissor["cabecalho"]
        )
        assert [e["estado"] for e in lista.json()] == ["registrado"]
        assert autorizador.servicos().count("evento") == 1

    async def test_onb_070_cancelamento_em_simulacao(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor, "simulacao")
        saida = (await self._pedir(cliente, emissor, corpo["referencia"], _evento())).json()
        assert saida["estado"] == "registrado" and saida["prova_evento"]["nProt"].startswith("9")
        assert autorizador.chamadas == []

    async def test_onb_041_evento_inexistente(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor)
        inexistente = await self._pedir(
            cliente, emissor, corpo["referencia"], {**_evento(), "tipo": "encerramento"}
        )
        assert (
            inexistente.status_code == 422
            and inexistente.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
        )

    async def test_justificativa_curta_e_422(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor)
        resposta = await self._pedir(
            cliente, emissor, corpo["referencia"], _evento(justificativa="curta")
        )
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_justificativa_fora_do_xsd_e_regra_leiaute(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        resposta = await self._pedir(
            cliente, emissor, corpo["referencia"], _evento(justificativa=JUSTIFICATIVA + " ")
        )
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"

    async def test_onb_040_evento_em_documento_nao_autorizado(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", com_protocolo=False
        )
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        resposta = await self._pedir(cliente, emissor, corpo["referencia"], _evento())
        assert (
            resposta.status_code == 409
            and resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        )

    async def test_evento_rejeitado(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(
            c, "220", motivo="Rejeicao: prazo", protocolo=None
        )
        saida = (await self._pedir(cliente, emissor, corpo["referencia"], _evento())).json()
        assert saida["estado"] == "rejeitado" and saida["rejeicao"] == {
            "cStat": "220",
            "xMotivo": "Rejeicao: prazo",
        }

    async def test_circuito_aberto_apaga_o_pedido(self, cliente, emissor, autorizador) -> None:
        from app.core.resiliencia import chave_sefaz

        corpo = await _autorizada(cliente, emissor)
        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-evento", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        resposta = await self._pedir(cliente, emissor, corpo["referencia"], _evento())
        assert resposta.status_code == 504
        lista = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos", headers=emissor["cabecalho"]
        )
        assert lista.json() == []

    async def test_onb_040_incerto_reconsultado_vira_registrado(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        evento = _evento()
        resposta = await self._pedir(cliente, emissor, corpo["referencia"], evento)
        assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"

        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            gravado = await sessao.scalar(select(NfeEvento))
        from tests.test_nf3e_rotas_v1 import _proc_evento

        proc = _proc_evento(gravado.xml_evento, gravado.xml_evento.split("<chNF3e>")[1][:44])
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=proc)
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar"
        saida = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert saida["estado"] == "registrado"
        de_novo = (await cliente.post(rota, headers=emissor["cabecalho"])).json()
        assert de_novo["ja_existia"] is True and de_novo["estado"] == "registrado"

    async def test_recusa_da_repeticao_sem_resposta_deixa_o_pedido_incerto(
        self, cliente, emissor, autorizador
    ) -> None:
        """O cancelamento ficou sem resposta; o pedido seguinte reenvia e recebe 108, que não diz se o primeiro foi
        registrado: o pedido segue `situacao_incerta`, com o cStat da recusa, nunca `rejeitado`."""
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        assert (
            await self._pedir(cliente, emissor, corpo["referencia"], _evento())
        ).status_code == 504
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "108", protocolo=None)
        outro = (await self._pedir(cliente, emissor, corpo["referencia"], _evento())).json()
        assert outro["estado"] == "situacao_incerta" and outro["rejeicao"]["cStat"] == "108", outro

    async def test_reconsulta_do_evento_com_soap_fault_e_502_e_nada_muda(
        self, cliente, emissor, autorizador
    ) -> None:
        """SOAP Fault na consulta do evento: ela só lê; 502, o pedido segue sem desfecho (não 500)."""
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        evento = _evento()
        await self._pedir(cliente, emissor, corpo["referencia"], evento)
        autorizador.respostas["consulta"] = ErroSefazDefinitivo("soap:Receiver")
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar"
        resposta = await cliente.post(rota, headers=emissor["cabecalho"])
        assert (resposta.status_code, resposta.json()["codigo"]) == (502, "AUTORIZADOR_RECUSOU")
        # O Fault não prova nada sobre o evento: pode estar registrado (revisão fault4, R2).
        assert (resposta.json()["pode_ter_sido_processada"], resposta.json()["retryable"]) == (
            True,
            True,
        )
        lista = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos", headers=emissor["cabecalho"]
        )
        assert [e["estado"] for e in lista.json()] == ["situacao_incerta"]

    async def test_reconsulta_do_evento_toma_a_trava_do_evento_antes_do_documento(
        self, cliente, emissor, autorizador
    ) -> None:
        """Revisão fault4, R1: a reconsulta do evento pelo `/v2` toma a trava de quem envia o evento antes da do
        documento, como a v1 e os transportes. Com a trava do evento em outra conexão, ela espera sem segurar o
        documento; antes, seguia direto, travava o documento e podia descartar a linha sob quem a reservava."""
        import asyncio

        from app.core.idempotencia import travar
        from app.db.session import obter_sessionmaker
        from sqlalchemy.exc import DBAPIError

        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        evento = _evento()
        await self._pedir(cliente, emissor, corpo["referencia"], evento)
        async with obter_sessionmaker()() as sessao:
            gravado = await sessao.scalar(select(NfeEvento))
            documento = await sessao.get(FiscalDocument, gravado.fiscal_document_id)
            chave, tenant_id, documento_id = documento.chave, documento.tenant_id, documento.id
            tipo = gravado.tipo_evento
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "100")
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar"

        async with obter_sessionmaker()() as dono:
            await travar(dono, tenant_id, f"evento:nf3e:{chave}:{tipo}")
            tarefa = asyncio.create_task(cliente.post(rota, headers=emissor["cabecalho"]))
            await asyncio.sleep(1.5)
            esperando = not tarefa.done()
            async with obter_sessionmaker()() as outra:
                try:
                    await outra.execute(
                        select(FiscalDocument.id)
                        .where(FiscalDocument.id == documento_id)
                        .with_for_update(nowait=True)
                    )
                    documento_livre = True
                except DBAPIError:
                    documento_livre = False
                await outra.rollback()
            await dono.rollback()
        resposta = await tarefa
        assert esperando and documento_livre
        assert resposta.status_code == 200, resposta.text

    async def _envelhecer(self) -> None:
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2).values(created_at=EventoV2.created_at - timedelta(hours=1))
            )
            await envelhecer_envios(sessao)
            await sessao.commit()

    async def test_provado_nao_registrado_e_depois_recusado_e_rejeitado(
        self, cliente, emissor, autorizador
    ) -> None:
        """Como nos outros seis modelos: a reconsulta provou a ausência do primeiro cancelamento, e a recusa do pedido
        seguinte é `rejeitado`, com o documento `autorizado`. Antes, a linha provada ausente ficava, o pedido seguinte a
        reenviava como dúvida e a recusa voltava a `situacao_incerta`, com o documento em `cancelamento_pendente`."""
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        primeiro = _evento()
        await self._pedir(cliente, emissor, corpo["referencia"], primeiro)
        await self._envelhecer()
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{primeiro['idempotencia']}/reconsultar"
        assert (await cliente.post(rota, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "nao_registrado"
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "220", protocolo=None)
        segundo = (await self._pedir(cliente, emissor, corpo["referencia"], _evento())).json()
        assert segundo["estado"] == "rejeitado", segundo
        documento = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert documento.json()["estado"] == "autorizado"

    async def test_queda_ao_desfazer_o_pedido_que_nao_saiu_fica_reconsultavel(
        self, cliente, emissor, autorizador, monkeypatch
    ) -> None:
        """Circuito aberto: a intenção já saiu do banco e o processo cai antes de o pedido sair. O pedido fica incerto e
        sem linha ligada, e a reconsulta o decide como nos outros modelos: `nao_registrado`, passada a janela do envio."""
        from app.api.v2 import nf3e as rota_nf3e
        from app.core.resiliencia import chave_sefaz

        from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada

        corpo = await _autorizada(cliente, emissor)
        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-evento", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()

        async def cai(*_a, **_k) -> None:
            raise QuedaDoProcesso()

        evento = _evento()
        with monkeypatch.context() as queda:
            queda.setattr(rota_nf3e, "desfazer_tentativa", cai)
            await derrubada(self._pedir(cliente, emissor, corpo["referencia"], evento))
        assert "evento" not in autorizador.servicos(), "nada saiu"

        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar"
        recente = await cliente.post(rota, headers=emissor["cabecalho"])
        assert recente.status_code == 200, recente.text
        assert recente.json()["estado"] == "situacao_incerta"
        await self._envelhecer()
        decidido = await cliente.post(rota, headers=emissor["cabecalho"])
        assert decidido.json()["estado"] == "nao_registrado", decidido.text
        documento = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert documento.json()["estado"] == "autorizado"
        registro_padrao.resetar()
        repetido = await self._pedir(cliente, emissor, corpo["referencia"], evento)
        assert repetido.json()["estado"] == "registrado", repetido.text

    async def test_dois_pedidos_da_mesma_intencao_sao_decididos_juntos(
        self, cliente, emissor, autorizador
    ) -> None:
        """O pedido A ficou sem resposta há uma hora; o B (outra `idempotencia`) reenviou a mesma intenção, sem
        resposta. A reconsulta de A não o decide pela idade dele; passada a janela de B, os dois saem juntos."""
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        a, b = _evento(), _evento()
        await self._pedir(cliente, emissor, corpo["referencia"], a)
        await self._envelhecer()
        await self._pedir(cliente, emissor, corpo["referencia"], b)
        base = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos"
        rota_a = f"{base}/{a['idempotencia']}/reconsultar"
        assert (await cliente.post(rota_a, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "situacao_incerta"
        await self._envelhecer()
        assert (await cliente.post(rota_a, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "nao_registrado"
        lista = (await cliente.get(base, headers=emissor["cabecalho"])).json()
        assert [e["estado"] for e in lista] == ["nao_registrado", "nao_registrado"]

    async def test_onb_040_duplicidade_fica_incerta_e_nao_consta_vira_nao_registrado(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(
            c, "631", motivo="Duplicidade", protocolo=None
        )
        evento = _evento()
        saida = (await self._pedir(cliente, emissor, corpo["referencia"], evento)).json()
        assert saida["estado"] == "situacao_incerta"
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar"
        # A consulta conhece a NF3e e não lista o evento; com a transmissão recente, continua incerto.
        assert (await cliente.post(rota, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "situacao_incerta"
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2).values(created_at=datetime.now(UTC) - timedelta(hours=1))
            )
            await envelhecer_envios(sessao)
            await sessao.commit()
        assert (await cliente.post(rota, headers=emissor["cabecalho"])).json()[
            "estado"
        ] == "nao_registrado"
        # `nao_registrado`: a mesma idempotência transmite de novo.
        autorizador.respostas["evento"] = lambda c: ret_evento(c)
        assert (await self._pedir(cliente, emissor, corpo["referencia"], evento)).json()[
            "estado"
        ] == "registrado"

    async def test_reconsulta_de_evento_desconhecido_e_sem_resposta(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        desconhecido = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{uuid4().hex}/reconsultar",
            headers=emissor["cabecalho"],
        )
        assert (
            desconhecido.status_code == 404
            and desconhecido.json()["codigo"] == "EVENTO_NAO_ENCONTRADO"
        )
        autorizador.respostas["evento"] = TimeoutError("caiu")
        evento = _evento()
        await self._pedir(cliente, emissor, corpo["referencia"], evento)
        autorizador.respostas["consulta"] = ConnectionError("caiu")
        resposta = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar",
            headers=emissor["cabecalho"],
        )
        assert resposta.status_code == 504

    async def test_onb_052_xml_de_evento_inexistente(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor)
        for rota in ("cancelamento/1", "cancelamento/2", "encerramento/1"):
            resposta = await cliente.get(
                f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/{rota}/xml",
                headers=emissor["cabecalho"],
            )
            assert resposta.status_code == 409, rota

    async def test_xml_de_evento_sem_documento_fiscal(self, cliente, emissor, autorizador) -> None:
        corpo = await _autorizada(cliente, emissor)
        from app.db.session import obter_sessionmaker

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(DocumentoV2).values(fiscal_document_id=None))
            await sessao.commit()
        resposta = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
            headers=emissor["cabecalho"],
        )
        assert resposta.status_code == 409


class TestRespostaAtrasada:
    """Estado do v2 relido com trava depois da rede (documento fiscal primeiro, registro depois): resposta
    atrasada não desfaz autorização nem cancelamento, e nota cancelada nunca sai como `autorizado`."""

    async def test_emissao_atrasada_nao_desfaz_o_cancelamento(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = _corpo()
        referencia, cabecalho = corpo["referencia"], emissor["cabecalho"]

        async def rede_lenta(chave: str) -> bytes:
            reconsulta = await cliente.post(
                f"/v2/nf3e/documentos/{referencia}/reconsultar", headers=cabecalho
            )
            assert reconsulta.json()["estado"] == "autorizado", reconsulta.text
            cancelamento = await cliente.post(
                f"/v2/nf3e/documentos/{referencia}/eventos", json=_evento(), headers=cabecalho
            )
            assert cancelamento.json()["estado"] == "registrado", cancelamento.text
            raise TimeoutError("caiu")

        autorizador.respostas["recepcao"] = rede_lenta
        resposta = await _emitir(cliente, emissor, corpo)
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "cancelado"
        registro = await _registro(referencia)
        assert registro.estado == "cancelado"
        # Avisos da reconsulta (autorizado), do evento registrado e do cancelado; a resposta atrasada não
        # regrava nem avisa de novo.
        assert registro.sequencia_aviso == resposta.json()["sequencia_aviso"] == 3

    async def test_reconsulta_atrasada_traz_o_cancelamento_feito_no_meio(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        cabecalho = emissor["cabecalho"]

        async def nao_consta_atrasado(chave: str) -> bytes:
            autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c)
            consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=cabecalho)
            assert consultada.json()["situacao"] == "autorizado", consultada.text
            cancelada = await cliente.post(
                f"/v1/nf3e/{chave}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=cabecalho,
            )
            assert cancelada.json()["situacao"] == "cancelado", cancelada.text
            return ret_cons_sit(chave, "217", motivo="NF3e nao consta", com_protocolo=False)

        autorizador.respostas["consulta"] = nao_consta_atrasado
        saida = (
            await cliente.post(
                f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar", headers=cabecalho
            )
        ).json()
        assert (saida["estado"], saida["rejeicao"]) == ("cancelado", None)
        assert (await _registro(corpo["referencia"])).estado == "cancelado"

    async def test_cancelada_pelo_v1_nao_sai_autorizada_nem_na_repeticao(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = await _autorizada(cliente, emissor)
        chave = (
            await cliente.get(
                f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
            )
        ).json()["chave"]
        cancelada = await cliente.post(
            f"/v1/nf3e/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=emissor["cabecalho"],
        )
        assert cancelada.json()["situacao"] == "cancelado", cancelada.text
        consulta = await cliente.get(
            f"/v2/nf3e/documentos/{corpo['referencia']}", headers=emissor["cabecalho"]
        )
        assert consulta.json()["estado"] == "cancelado"
        repetida = await _emitir(cliente, emissor, corpo)
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
        assert repetida.json()["estado"] == "cancelado"

    async def test_101_sem_o_evento_fica_incerto(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "101", motivo="Cancelamento de NF3e homologado"
        )
        saida = (
            await cliente.post(
                f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar",
                headers=emissor["cabecalho"],
            )
        ).json()
        assert saida["estado"] == "situacao_incerta"

    async def test_reconsulta_atrasada_nao_regrava_o_estado_com_prova(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        corpo = _corpo()
        await _emitir(cliente, emissor, corpo)
        referencia, cabecalho = corpo["referencia"], emissor["cabecalho"]

        async def autorizada_por_outra(chave: str) -> bytes:
            # Outra requisição levou o registro a `autorizado` (e avisou) enquanto esta esperava a rede.
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(
                    update(DocumentoV2)
                    .where(DocumentoV2.referencia == referencia)
                    .values(estado="autorizado", sequencia_aviso=DocumentoV2.sequencia_aviso + 1)
                )
                await sessao.commit()
            return ret_cons_sit(chave)

        autorizador.respostas["consulta"] = autorizada_por_outra
        antes = (await _registro(referencia)).sequencia_aviso
        saida = (
            await cliente.post(f"/v2/nf3e/documentos/{referencia}/reconsultar", headers=cabecalho)
        ).json()
        assert saida["estado"] == "autorizado"
        assert (await _registro(referencia)).sequencia_aviso == antes + 1, "sem aviso repetido"

    async def test_evento_atrasado_nao_regrava_o_que_a_reconsulta_decidiu(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        from tests.test_nf3e_rotas_v1 import _proc_evento

        corpo = await _autorizada(cliente, emissor)
        referencia, cabecalho = corpo["referencia"], emissor["cabecalho"]
        evento = _evento()

        async def duplicidade_atrasada(chave: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                intencao = await sessao.scalar(select(NfeEvento.xml_evento))
            proc = _proc_evento(intencao, chave)
            autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=proc)
            rota = f"/v2/nf3e/documentos/{referencia}/eventos/{evento['idempotencia']}/reconsultar"
            reconsulta = await cliente.post(rota, headers=cabecalho)
            assert reconsulta.json()["estado"] == "registrado", reconsulta.text
            return ret_evento(
                chave, "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
            )

        autorizador.respostas["evento"] = duplicidade_atrasada
        antes = (await _registro(referencia)).sequencia_aviso
        resposta = await cliente.post(
            f"/v2/nf3e/documentos/{referencia}/eventos", json=evento, headers=cabecalho
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "registrado"
        registro = await _registro(referencia)
        assert registro.estado == "cancelado"
        assert registro.sequencia_aviso == antes + 2, "evento registrado e cancelado, uma vez cada"

    async def test_reconsulta_de_evento_decidido_no_meio_nao_regrava(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.session import obter_sessionmaker

        corpo = await _autorizada(cliente, emissor)
        referencia, cabecalho = corpo["referencia"], emissor["cabecalho"]
        autorizador.respostas["evento"] = TimeoutError("caiu")
        evento = _evento()
        await cliente.post(
            f"/v2/nf3e/documentos/{referencia}/eventos", json=evento, headers=cabecalho
        )

        async def decidido_por_outra(chave: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(
                    update(EventoV2)
                    .where(EventoV2.idempotencia == evento["idempotencia"])
                    .values(estado="nao_registrado")
                )
                await envelhecer_envios(sessao)
                await sessao.commit()
            return ret_cons_sit(chave)

        autorizador.respostas["consulta"] = decidido_por_outra
        rota = f"/v2/nf3e/documentos/{referencia}/eventos/{evento['idempotencia']}/reconsultar"
        saida = (await cliente.post(rota, headers=cabecalho)).json()
        assert (saida["estado"], saida["ja_existia"]) == ("nao_registrado", True)
