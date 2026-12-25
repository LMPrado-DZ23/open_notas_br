"""NF3e nas regras comuns do projeto que nasceram depois do lote dela.

- **produção**: cancelar (v1) e pedir evento (v2) passam pela habilitação do modelo `nf3e` depois da repetição e
  antes de certificado e rede; a consulta em produção (v1 e v2) exige o escopo de emissão;
- **envio único do evento**, com a reserva comum (`app.core.retorno_de_evento`): reserva vencida (processo que caiu)
  libera a tentativa; recusa do envelope e circuito aberto tiram a intenção e devolvem a sequência;
- **prova**: retorno 135 sem chave, tipo, sequência ou ambiente deste evento não registra nem cancela, e 631 sem prova
  não é aceite;
- **envio único da emissão no v1**: a `Idempotency-Key` repetida devolve a NF3e gravada; em voo é 409; outro corpo, 409;
- texto de exceção de transporte não vai na resposta.

PostgreSQL real e autorizador dublê.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.api.v1.nf3e import ROTA_EMITIR, NF3eEmissaoIn
from app.core.idempotencia_corpo import impressao, marca
from app.core.resiliencia import chave_sefaz, registro_padrao
from app.core.retorno_de_evento import EM_VOO, RESERVA_DA_EMISSAO
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte
from sqlalchemy import delete, func, select, update

from tests import test_nf3e_contrato_v2 as v2
from tests.nf3e_comum import endpoints, pedido, ret_cons_sit, ret_evento, ret_nf3e
from tests.test_nf3e_rotas_v1 import (
    JUSTIFICATIVA,
    _autorizada,
    _endpoints,
    _eventos,
    _tenant,
    autorizador,
    emissor,
)

__all__ = ["_endpoints", "autorizador", "emissor"]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _cancelar(cliente, emissor, chave):
    return await cliente.post(
        f"/v1/nf3e/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=emissor["cabecalho"],
    )


async def _em_producao(chave: str) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(ambiente=AmbienteFiscal.PRODUCAO)
        )
        await sessao.commit()


async def _chave_legada(tenant_id) -> None:
    """Chave sem lista de escopos: passa pela porta geral da API e só a regra da consulta em produção a recusa."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(Tenant).where(Tenant.id == tenant_id).values(api_key_escopos=None)
        )
        await sessao.commit()


class TestProducao:
    async def test_cancelar_exige_habilitacao_e_devolve_o_ja_cancelado(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        await _em_producao(chave)
        recusada = await _cancelar(cliente, emissor, chave)
        assert recusada.status_code == 403
        assert recusada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert await _eventos() == [] and autorizador.servicos().count("evento") == 0

        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == emissor["tenant_id"])
            .values(producao_modelos=["nf3e"])
        )
        await sessao_db.commit()
        sem_escopo = await _cancelar(cliente, emissor, chave)
        assert sem_escopo.json()["codigo"] == "ESCOPO_INSUFICIENTE"

        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(FiscalDocument)
                .where(FiscalDocument.chave == chave)
                .values(cancelado_em=datetime.now(UTC))
            )
            await sessao.commit()
        repetida = await _cancelar(cliente, emissor, chave)
        assert repetida.status_code == 200 and repetida.json()["situacao"] == "cancelado"
        assert autorizador.servicos().count("evento") == 0

    async def test_consultar_em_producao_exige_o_escopo_de_emissao(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        await _em_producao(chave)
        await _chave_legada(emissor["tenant_id"])
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert autorizador.servicos().count("consulta") == 0

    async def test_v2_evento_e_reconsultas_em_producao(
        self, cliente, tenant_pronto, sessao_db, app_teste, monkeypatch
    ) -> None:
        """Documento v2 de produção não nasce hoje (409 até a homologação real): semeado, as regras valem."""
        from app.api.v1 import nfe_emissao

        from tests.nf3e_comum import AutorizadorFalso

        falso = AutorizadorFalso()
        monkeypatch.setitem(
            app_teste.dependency_overrides, nfe_emissao.obter_transporte, lambda: falso
        )
        tenant_id = tenant_pronto["tenant"]["id"]
        async with obter_sessionmaker()() as sessao:
            documento = FiscalDocument(
                tenant_id=tenant_id,
                tipo_documento="nf3e",
                ambiente=AmbienteFiscal.PRODUCAO,
                chave="43261211222333000181660010000000011123456710",
                codigo_status="SEM_CONF",
                xml_assinado="<NF3e/>",
            )
            sessao.add(documento)
            await sessao.flush()
            registro = DocumentoV2(
                tenant_id=tenant_id,
                modelo="nf3e",
                referencia="prod-ref",
                hash_pedido="0" * 64,
                ambiente="producao",
                estado="processando",
                fiscal_document_id=documento.id,
                calculo={},
                sequencia_aviso=0,
            )
            sessao.add(registro)
            await sessao.flush()
            sessao.add(
                EventoV2(
                    tenant_id=tenant_id,
                    documento_id=registro.id,
                    tipo="cancelamento",
                    idempotencia="ev-1",
                    hash_pedido="0" * 64,
                    estado="situacao_incerta",
                )
            )
            await sessao.commit()
        cabecalho = tenant_pronto["cabecalho"]
        evento = await cliente.post(
            "/v2/nf3e/documentos/prod-ref/eventos", json=v2._evento(), headers=cabecalho
        )
        assert evento.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", evento.text
        await _chave_legada(tenant_id)
        for caminho in (
            "/v2/nf3e/documentos/prod-ref/reconsultar",
            "/v2/nf3e/documentos/prod-ref/eventos/ev-1/reconsultar",
        ):
            resposta = await cliente.post(caminho, headers=cabecalho)
            assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE", resposta.text
        assert falso.chamadas == []


class TestEventoUnico:
    async def test_reserva_vencida_libera_a_tentativa(self, cliente, emissor, autorizador) -> None:
        """Processo que caiu com a intenção reservada: depois do prazo, o mesmo cancelamento é transmitido."""
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = ErroTransporte("host.interno:443 caiu")
        primeira = await _cancelar(cliente, emissor, chave)
        assert primeira.status_code == 504
        assert "host.interno" not in primeira.text
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=2))
            )
            await sessao.commit()
        presa = await _cancelar(cliente, emissor, chave)
        assert presa.status_code == 409
        assert presa.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) - timedelta(seconds=1))
            )
            await sessao.commit()
        autorizador.respostas["evento"] = lambda c: ret_evento(c)
        assert (await _cancelar(cliente, emissor, chave)).json()["situacao"] == "cancelado"
        assert autorizador.servicos().count("evento") == 2

    async def test_cancelada_enquanto_esperava_a_trava_devolve_o_registro(
        self, cliente, emissor, autorizador, monkeypatch
    ) -> None:
        """A rota leu a nota ainda autorizada; na trava, acha o cancelamento de outro pedido e não transmite."""
        from app.nf3e import servico

        chave = await _autorizada(cliente, emissor)
        travar = servico.travar

        async def depois_do_outro(db, tenant_id, trava) -> None:
            monkeypatch.setattr(servico, "travar", travar)
            assert (await _cancelar(cliente, emissor, chave)).status_code == 200
            await travar(db, tenant_id, trava)

        monkeypatch.setattr(servico, "travar", depois_do_outro)
        assert (await _cancelar(cliente, emissor, chave)).status_code == 200
        assert autorizador.servicos().count("evento") == 1

    async def test_resposta_atrasada_nao_troca_o_desfecho_de_outra_tentativa(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)

        async def rede(c: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(
                    update(NfeEvento).values(cstat="999", motivo="Rejeicao: outra")
                )
                await sessao.commit()
            return ret_evento(c, "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None)

        autorizador.respostas["evento"] = rede
        resposta = await _cancelar(cliente, emissor, chave)
        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "IDEMPOTENCIA_EM_ANDAMENTO",
        )
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.motivo) == ("999", "Rejeicao: outra")

    async def test_circuito_aberto_tira_a_intencao_e_o_fault_a_guarda(
        self, cliente, emissor, autorizador
    ) -> None:
        """Circuito aberto: nada saiu, e a intenção sai. SOAP Fault (`Sender` inclusive): não prova que o evento ficou de
        fora, e a intenção fica, sem reserva, como na queda."""
        chave = await _autorizada(cliente, emissor)
        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-evento", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        assert (await _cancelar(cliente, emissor, chave)).status_code == 504
        assert await _eventos() == []
        registro_padrao.resetar()
        autorizador.respostas["evento"] = ErroSefazDefinitivo("soap:Sender")
        fault = await _cancelar(cliente, emissor, chave)
        assert fault.status_code == 504 and fault.json()["pode_ter_sido_processada"] is True
        (gravado,) = await _eventos()
        assert gravado.cstat is None and gravado.reservado_ate is None

    async def test_fault_sobre_tentativa_anterior_mantem_a_linha(
        self, cliente, emissor, autorizador
    ) -> None:
        """A linha de uma tentativa anterior (que pode estar no autorizador) não é apagada por um fault novo."""
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = ErroTransporte("queda")
        assert (await _cancelar(cliente, emissor, chave)).status_code == 504
        autorizador.respostas["evento"] = ErroSefazDefinitivo("soap:Sender")
        assert (await _cancelar(cliente, emissor, chave)).status_code == 504
        (gravado,) = await _eventos()
        assert gravado.cstat is None and gravado.reservado_ate is None

    async def test_v2_fault_deixa_o_pedido_sem_desfecho(
        self, cliente, tenant_pronto, sessao_db, app_teste
    ) -> None:
        from app.api.v1 import nfe_emissao

        from tests.nf3e_comum import AutorizadorFalso, ret_nf3e

        falso = AutorizadorFalso(
            recepcao=lambda c: ret_nf3e(c), evento=ErroSefazDefinitivo("soap:Sender")
        )
        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
        corpo = await v2._autorizada(cliente, tenant_pronto)
        evento = v2._evento()
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos"
        incerto = await cliente.post(rota, json=evento, headers=tenant_pronto["cabecalho"])
        assert incerto.status_code == 504 and incerto.json()["pode_ter_sido_processada"] is True
        async with obter_sessionmaker()() as sessao:
            assert (await sessao.scalar(select(EventoV2.estado))) == "situacao_incerta"
            assert await sessao.scalar(select(func.count()).select_from(NfeEvento)) == 1
        falso.respostas["evento"] = lambda c: ret_evento(c)
        # A repetição devolve o pedido gravado, sem reenviar: quem decide é a reconsulta.
        de_novo = await cliente.post(rota, json=evento, headers=tenant_pronto["cabecalho"])
        assert de_novo.status_code == 200 and de_novo.json()["estado"] == "situacao_incerta"


class TestProva:
    @pytest.mark.parametrize(
        "trocar",
        [
            lambda r, c: r.replace(f"<chNF3e>{c}</chNF3e>".encode(), b""),
            lambda r, _c: r.replace(b"<nSeqEvento>1<", b"<nSeqEvento>2<"),
            lambda r, _c: r.replace(b"<tpEvento>110111<", b"<tpEvento>110300<"),
            lambda r, _c: r.replace(b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<"),
        ],
        ids=["sem chave", "outra sequência", "outro tipo", "outro ambiente"],
    )
    async def test_135_sem_prova_deste_evento_nao_cancela(
        self, cliente, emissor, autorizador, trocar
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: trocar(ret_evento(c), c)
        resposta = await _cancelar(cliente, emissor, chave)
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.proc_evento, gravado.reservado_ate) == (None, None, None)
        assert gravado.motivo.startswith("retorno do autorizador sem prova")
        situacao = await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])
        assert situacao.json()["situacao"] == "autorizado"

    async def test_631_sem_prova_nao_e_aceite(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(
            c, "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )
        resposta = await _cancelar(cliente, emissor, chave)
        assert resposta.status_code == 200
        assert resposta.json()["situacao"] == "autorizado"
        (evento,) = resposta.json()["eventos"]
        assert (evento["cstat"], evento["registrado"]) == ("631", False)


async def test_outro_tenant_nao_transmite_evento(cliente, sessao_db, emissor, autorizador) -> None:
    chave = await _autorizada(cliente, emissor)
    outro = await _tenant(cliente, sessao_db, "nf3e-b")
    for metodo, caminho, corpo in (
        ("POST", f"/v1/nf3e/{chave}/cancelar", {"justificativa": JUSTIFICATIVA}),
        ("POST", f"/v1/nf3e/{chave}/consultar", None),
    ):
        resposta = await cliente.request(metodo, caminho, json=corpo, headers=outro["cabecalho"])
        assert resposta.status_code == 404
    assert autorizador.servicos() == ["recepcao"]


async def test_v2_reconsultas_nao_seguram_a_trava_durante_a_rede(
    cliente, tenant_pronto, app_teste
) -> None:
    """A trava da referência (e a do evento) é solta antes da consulta: outra requisição não espera a rede."""
    from app.api.v1 import nfe_emissao
    from app.core.idempotencia import identificador

    from tests.nf3e_comum import AutorizadorFalso, ret_cons_sit, ret_nf3e

    tenant_id = tenant_pronto["tenant"]["id"]
    cabecalho = tenant_pronto["cabecalho"]
    livres: list[bool] = []
    travas: list[str] = []

    async def consultando(c: str) -> bytes:
        async with obter_sessionmaker()() as sessao:
            livre = await sessao.scalar(
                select(func.pg_try_advisory_xact_lock(identificador(tenant_id, travas[-1])))
            )
            await sessao.rollback()
        livres.append(livre)
        return ret_cons_sit(c)

    falso = AutorizadorFalso(
        recepcao=ErroTransporte("queda"),
        consulta=consultando,
        evento=ErroTransporte("queda"),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    corpo = v2._corpo()
    await v2._emitir(cliente, tenant_pronto, corpo)
    travas.append(f"v2:nf3e:{corpo['referencia']}")
    rota = f"/v2/nf3e/documentos/{corpo['referencia']}"
    reconsulta = await cliente.post(f"{rota}/reconsultar", headers=cabecalho)
    assert reconsulta.json()["estado"] == "autorizado", reconsulta.text

    falso.respostas["recepcao"] = lambda c: ret_nf3e(c)
    evento = v2._evento()
    assert (
        await cliente.post(f"{rota}/eventos", json=evento, headers=cabecalho)
    ).status_code == 504
    registro = await v2._registro(corpo["referencia"])
    travas.append(f"v2ev:{registro.id}:{evento['idempotencia']}")
    resposta = await cliente.post(
        f"{rota}/eventos/{evento['idempotencia']}/reconsultar", headers=cabecalho
    )
    assert resposta.status_code == 200, resposta.text
    assert livres == [True, True]


CHAVE_DO_PEDIDO = "conta-2026-12-uc-123456"


async def _emitir_com_chave(cliente, emissor, chave=CHAVE_DO_PEDIDO, **extra):
    return await cliente.post(
        "/v1/nf3e/emitir",
        json=pedido(**extra),
        headers={**emissor["cabecalho"], "Idempotency-Key": chave},
    )


async def _faturas() -> list[Invoice]:
    async with obter_sessionmaker()() as sessao:
        return list((await sessao.scalars(select(Invoice))).all())


async def _documentos() -> list[FiscalDocument]:
    async with obter_sessionmaker()() as sessao:
        return list((await sessao.scalars(select(FiscalDocument))).all())


class TestEmissaoUnica:
    @pytest.mark.parametrize("chave", [None, "curta-7", "x" * 121], ids=["sem", "7", "121"])
    async def test_sem_chave_valida_e_422_antes_de_tudo(
        self, cliente, sessao_db, emissor, autorizador, monkeypatch, chave
    ) -> None:
        from app.nf3e import servico

        async def nao_chega(*_a, **_k):
            raise AssertionError("certificado aberto antes da recusa")

        monkeypatch.setattr(servico, "certificado_do_emitente", nao_chega)
        cabecalho = dict(emissor["cabecalho"])
        if chave is not None:
            cabecalho["Idempotency-Key"] = chave
        resposta = await cliente.post("/v1/nf3e/emitir", json=pedido(), headers=cabecalho)
        assert resposta.status_code == 422, resposta.text
        assert "idempotency-key" in resposta.text.lower()
        assert await _documentos() == [] and await _faturas() == []
        assert (await sessao_db.scalars(select(NumeracaoIdentidade))).all() == []
        assert autorizador.chamadas == []

    async def test_repetida_devolve_a_mesma_nota_e_a_situacao_de_agora(
        self, cliente, emissor, autorizador
    ) -> None:
        primeira = await _emitir_com_chave(cliente, emissor)
        assert primeira.status_code == 201, primeira.text
        repetida = await _emitir_com_chave(cliente, emissor)
        assert repetida.status_code == 200 and repetida.json() == primeira.json()
        chave = primeira.json()["chave"]
        assert [f.status for f in await _faturas()] == [StatusFatura.AUTORIZADA]

        assert (await _cancelar(cliente, emissor, chave)).status_code == 200
        depois = await _emitir_com_chave(cliente, emissor)
        assert (depois.json()["chave"], depois.json()["situacao"]) == (chave, "cancelado")
        assert [f.status for f in await _faturas()] == [StatusFatura.CANCELADA]
        assert autorizador.servicos().count("recepcao") == 1

    async def test_durante_a_rede_a_repetida_recebe_409_e_nada_fica_travado(
        self, cliente, emissor, autorizador
    ) -> None:
        vistos = []

        async def rede(c: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                # NOWAIT: a linha do documento e o contador do número têm de estar livres durante a rede.
                await sessao.execute(select(FiscalDocument).with_for_update(nowait=True))
                await sessao.execute(select(NumeracaoIdentidade).with_for_update(nowait=True))
                await sessao.rollback()
            vistos.append(await _emitir_com_chave(cliente, emissor))
            return ret_nf3e(c)

        autorizador.respostas["recepcao"] = rede
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201
        assert [(r.status_code, r.json()["codigo"]) for r in vistos] == [
            (409, "IDEMPOTENCIA_EM_ANDAMENTO")
        ]
        assert autorizador.servicos() == ["recepcao"]

    async def test_simultaneas_emitem_uma_so(self, cliente, emissor, autorizador) -> None:
        respostas = await asyncio.gather(*(_emitir_com_chave(cliente, emissor) for _ in range(4)))
        assert {r.status_code for r in respostas} <= {200, 201, 409}
        assert [r.status_code for r in respostas].count(201) == 1
        assert autorizador.servicos() == ["recepcao"] and len(await _documentos()) == 1

    async def test_processo_que_caiu_sai_de_voo_no_prazo_sem_reenviar(
        self, cliente, emissor, autorizador
    ) -> None:
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201

        async def em_voo_ha(tempo: timedelta) -> None:
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(
                    update(FiscalDocument).values(
                        codigo_status="SEM_CONF",
                        mensagem_status=EM_VOO,
                        protocolo=None,
                        xml_autorizado=None,
                        updated_at=datetime.now(UTC) - tempo,
                    )
                )
                await sessao.commit()

        await em_voo_ha(RESERVA_DA_EMISSAO - timedelta(minutes=1))
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 409
        await em_voo_ha(RESERVA_DA_EMISSAO + timedelta(minutes=1))
        repetida = await _emitir_com_chave(cliente, emissor)
        assert (repetida.status_code, repetida.json()["situacao"]) == (200, "sem_confirmacao")
        assert autorizador.servicos() == ["recepcao"]

    @pytest.mark.parametrize(
        ("resposta", "status", "situacao", "fatura"),
        [
            (ErroTransporte("host.interno"), 504, "sem_confirmacao", StatusFatura.PENDENTE),
            (b"<html/>", 504, "sem_confirmacao", StatusFatura.PENDENTE),
            (
                lambda c: ret_nf3e(c).replace(b"<cUF>43</cUF>", b""),
                504,
                "sem_confirmacao",
                StatusFatura.PENDENTE,
            ),
            (lambda c: ret_nf3e(c, protocolo=None), 201, "sem_confirmacao", StatusFatura.PENDENTE),
            # O Fault não prova que a NF3e não foi recebida: como a queda.
            (ErroSefazDefinitivo("soap:Sender"), 504, "sem_confirmacao", StatusFatura.PENDENTE),
            (
                lambda c: ret_nf3e(c, "228", motivo="Rejeicao: teste", com_protocolo=False),
                201,
                "nao_autorizado",
                StatusFatura.REJEITADA,
            ),
        ],
        ids=[
            "sem resposta",
            "não é SOAP",
            "fora do XSD",
            "100 sem protocolo",
            "fault",
            "rejeitada",
        ],
    )
    async def test_desfecho_sem_nota_e_devolvido_logo_sem_reenviar(
        self, cliente, emissor, autorizador, resposta, status, situacao, fatura
    ) -> None:
        autorizador.respostas["recepcao"] = resposta
        primeira = await _emitir_com_chave(cliente, emissor)
        assert primeira.status_code == status, primeira.text
        repetida = await _emitir_com_chave(cliente, emissor)
        assert (repetida.status_code, repetida.json()["situacao"]) == (200, situacao)
        assert (repetida.json()["proxima_acao"] is None) is (situacao == "nao_autorizado")
        assert "host.interno" not in primeira.text + repetida.text
        assert autorizador.servicos() == ["recepcao"]
        assert [f.status for f in await _faturas()] == [fatura]

    @pytest.mark.parametrize(
        ("consulta", "situacao", "fatura"),
        [
            (lambda c: ret_cons_sit(c), "autorizado", StatusFatura.AUTORIZADA),
            (
                lambda c: ret_cons_sit(c, "217", com_protocolo=False),
                "nao_autorizado",
                StatusFatura.REJEITADA,
            ),
        ],
        ids=["autorizada", "não consta"],
    )
    async def test_a_consulta_resolve_o_pedido_incerto(
        self, cliente, emissor, autorizador, consulta, situacao, fatura
    ) -> None:
        autorizador.respostas["recepcao"] = ErroTransporte("queda")
        await _emitir_com_chave(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = consulta
        await cliente.post(f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"])
        repetida = await _emitir_com_chave(cliente, emissor)
        assert (repetida.status_code, repetida.json()["situacao"]) == (200, situacao)
        assert [f.status for f in await _faturas()] == [fatura]

    async def test_outro_corpo_e_409_e_outro_tenant_tem_a_propria_chave(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201
        conflito = await _emitir_com_chave(cliente, emissor, serie=2)
        assert (conflito.status_code, conflito.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")
        outro = await _tenant(cliente, sessao_db, "nf3e-b")
        assert (await _emitir_com_chave(cliente, outro)).status_code == 201
        assert autorizador.servicos() == ["recepcao"] * 2

    async def test_chave_usada_por_outro_tipo_de_documento_e_conflito(
        self, cliente, emissor, autorizador
    ) -> None:
        async with obter_sessionmaker()() as sessao:
            sessao.add(
                Invoice(
                    tenant_id=emissor["tenant_id"],
                    idempotency_key=CHAVE_DO_PEDIDO,
                    tipo_documento=TipoDocumento.NFE,
                    valor_servico=0,
                    descricao_servico="outra emissão",
                )
            )
            await sessao.commit()
        resposta = await _emitir_com_chave(cliente, emissor)
        assert (resposta.status_code, resposta.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")
        assert await _documentos() == [] and autorizador.chamadas == []

    async def test_o_modo_de_emissao_nao_muda_a_venda(self, cliente, emissor, autorizador) -> None:
        """A mesma chave refeita em contingência, depois de um envio incerto, devolve a nota: não emite outra."""
        autorizador.respostas["recepcao"] = ErroTransporte("queda")
        await _emitir_com_chave(cliente, emissor)
        off_line = await _emitir_com_chave(
            cliente,
            emissor,
            tipo_emissao="2",
            contingencia={
                "dh_cont": "2026-12-10T09:50:00-03:00",
                "justificativa": "Sem acesso a internet na distribuidora",
            },
        )
        assert (off_line.status_code, off_line.json()["situacao"]) == (200, "sem_confirmacao")
        assert len(await _documentos()) == 1

    async def test_recusa_antes_do_envio_devolve_a_chave_e_o_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-autorizacao", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 504
        assert await _faturas() == [] and await _documentos() == []
        registro_padrao.resetar()
        de_novo = await _emitir_com_chave(cliente, emissor)
        assert (de_novo.status_code, de_novo.json()["numero"]) == (201, "1")

    async def test_contingencia_repetida_devolve_a_mesma(
        self, cliente, emissor, autorizador
    ) -> None:
        extra = {
            "tipo_emissao": "2",
            "contingencia": {
                "dh_cont": "2026-12-10T09:50:00-03:00",
                "justificativa": "Sem acesso a internet na distribuidora",
            },
        }
        primeira = await _emitir_com_chave(cliente, emissor, **extra)
        assert primeira.status_code == 201, primeira.text
        repetida = await _emitir_com_chave(cliente, emissor, **extra)
        assert repetida.status_code == 200, repetida.text
        # O gravado volta do banco em UTC: mesmo instante, outro fuso.
        antes, depois = primeira.json(), repetida.json()
        for campo in ("dh_cont", "emitido_em", "prazo_transmissao"):
            inicio, agora = (c["contingencia"].pop(campo) for c in (antes, depois))
            assert datetime.fromisoformat(inicio) == datetime.fromisoformat(agora), campo
        assert depois == antes
        assert len(await _documentos()) == 1 and autorizador.chamadas == []

    async def test_repeticao_de_producao_nao_passa_pela_trava(
        self, cliente, emissor, autorizador
    ) -> None:
        """A repetição só devolve o gravado: vale mesmo com a habilitação de produção retirada."""
        corpo = pedido(ambiente="producao")
        assinatura = impressao(ROTA_EMITIR, NF3eEmissaoIn.model_validate(corpo))
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(Invoice).values(payload=marca(ROTA_EMITIR, assinatura)))
            await sessao.execute(update(FiscalDocument).values(ambiente=AmbienteFiscal.PRODUCAO))
            await sessao.commit()
        repetida = await _emitir_com_chave(cliente, emissor, ambiente="producao")
        assert repetida.status_code == 200, repetida.text
        nova = await _emitir_com_chave(cliente, emissor, "outra-chave", ambiente="producao")
        assert nova.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert autorizador.servicos() == ["recepcao"]


async def test_retorno_bruto_sem_prova_nao_sai_como_motivo(cliente, emissor, autorizador) -> None:
    chave = await _autorizada(cliente, emissor)
    autorizador.respostas["evento"] = lambda c: ret_evento(c, sequencia=2)
    assert (await _cancelar(cliente, emissor, chave)).status_code == 504
    situacao = await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])
    assert [(e["cstat"], e["motivo"]) for e in situacao.json()["eventos"]] == [(None, None)]


def test_os_esquemas_da_nf3e_nao_renomeiam_os_dos_outros_documentos(app_teste) -> None:
    """Classe de mesmo nome em dois módulos faz o FastAPI trocar o nome das duas no OpenAPI, e o cliente gerado do
    contrato publicado quebra: as da NF3e têm nome próprio."""
    nomes = set(app_teste.openapi()["components"]["schemas"])
    assert [n for n in nomes if "nf3e__" in n] == []
    publicados = {"CofinsIn", "DestinatarioIn", "EnderecoIn", "IcmsIn", "ItemIn", "PisIn"}
    assert publicados <= nomes


async def _perder_a_reserva() -> None:
    """Outra tentativa tomou a reserva durante a rede: o comum faz rollback, e o rollback expira a sessão toda."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=9))
        )
        await sessao.commit()


@pytest.mark.parametrize(
    ("falha", "status"),
    [
        (ErroTransporte("queda"), 504),
        (ErroSefazDefinitivo("soap:Sender"), 504),  # o Fault no evento é tratado como a queda
        ("outro evento", 504),
        ("resolvida por outra", 409),
    ],
    ids=["sem resposta", "fault", "sem prova", "resolvida por outra"],
)
@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_rollback_no_meio_do_evento_nao_vira_500(
    cliente, tenant_pronto, emissor, autorizador, versao, falha, status
) -> None:
    """Depois do rollback, `tenant` e `documento` estão expirados: nenhuma rota pode lê-los sem reler (um atributo
    expirado fora do greenlet é `MissingGreenlet`, 500)."""

    async def rede(c: str) -> bytes:
        await _perder_a_reserva()
        if isinstance(falha, Exception):
            raise falha
        if falha == "resolvida por outra":
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(update(NfeEvento).values(cstat="999"))
                await sessao.commit()
            return ret_evento(c, "631", protocolo=None)
        return ret_evento(c, sequencia=2)

    if versao == "v1":
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = rede
        resposta = await _cancelar(cliente, emissor, chave)
    else:
        corpo = await v2._autorizada(cliente, tenant_pronto)
        autorizador.respostas["evento"] = rede
        resposta = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/eventos",
            json=v2._evento(),
            headers=tenant_pronto["cabecalho"],
        )
    assert resposta.status_code == status, resposta.text


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_documento_removido_durante_a_emissao_e_404(
    cliente, tenant_pronto, emissor, autorizador, versao
) -> None:
    """`relido` faz rollback quando a linha sumiu: a resposta é a do catálogo, não a do atributo expirado."""

    async def rede(c: str) -> bytes:
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(delete(FiscalDocument).where(FiscalDocument.chave == c))
            await sessao.commit()
        return ret_nf3e(c)

    autorizador.respostas["recepcao"] = rede
    if versao == "v1":
        resposta = await _emitir_com_chave(cliente, emissor)
    else:
        resposta = await v2._emitir(cliente, tenant_pronto, v2._corpo())
    assert (resposta.status_code, resposta.json()["codigo"]) == (404, "DOCUMENTO_NAO_ENCONTRADO")
    if versao == "v1":
        repetida = await _emitir_com_chave(cliente, emissor)
        assert repetida.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO", repetida.text
        assert autorizador.servicos() == ["recepcao"]


def test_so_as_rotas_travadas_transmitem_nf3e() -> None:
    """Quem alcança o envio da NF3e: as rotas (inventário de `test_producao_trava`) e o perfil da contingência, que
    só `POST /v1/contingencia/{chave}/transmitir` usa para o modelo 66. O worker de regularização é só da NFC-e e
    confere a habilitação de produção, não apenas o escopo."""
    raiz = Path(__file__).resolve().parent.parent
    fontes = {
        str(p.relative_to(raiz).as_posix()): p.read_text(encoding="utf-8")
        for pasta in ("app", "scripts")
        for p in (raiz / pasta).rglob("*.py")
        if not p.is_relative_to(raiz / "app" / "nf3e")
    }
    envio = re.compile(
        r"servico\.(emitir|cancelar|registrar_de_pagamento)\(|from app\.nf3e\.(transmissao|evento|servico) import"
        r"|from app\.nf3e import .*(transmissao|evento)\b"
    )
    da_nf3e = {a for a, t in fontes.items() if "app.nf3e" in t and envio.search(t)}
    assert da_nf3e == {
        "app/api/v1/nf3e.py",
        "app/api/v2/nf3e.py",
        "app/contingencia/transmissao.py",
    }
    perfis = {a for a, t in fontes.items() if re.search(r"\bperfil_(de|do_documento)\(", t)}
    # `desfecho.py` não transmite: lê do perfil só os `cStat` de autorização sem prova.
    assert perfis == {
        "app/api/v1/contingencia.py",
        "app/contingencia/desfecho.py",
        "app/contingencia/regularizacao_nfce.py",
        "app/contingencia/transmissao.py",
    }
    from app.contingencia import regularizacao_nfce

    assert regularizacao_nfce.MODELO == "65"
    assert "exigir_producao_habilitada(" in fontes["app/contingencia/regularizacao_nfce.py"]


@pytest.mark.parametrize("marca", ["101", "102", "218", "224", "CANCELADA"])
async def test_numero_de_nota_que_existiu_no_autorizador_nao_e_reaproveitado(
    cliente, tenant_pronto, autorizador, marca
) -> None:
    """101 (cancelada) e 102 (substituída) sem `nf3eProc`, 218 e 224 (MOC NF3e 1.00a, Anexo I, G47 e G48) deixam o
    registro v2 `rejeitado`, que é substituível: a guarda do número é que impede uma segunda NF3e com ele."""
    cstat = marca if marca.isdigit() else "228"
    autorizador.respostas["recepcao"] = lambda c: ret_nf3e(c, cstat, com_protocolo=False)
    anterior = v2._corpo()
    assert (await v2._emitir(cliente, tenant_pronto, anterior)).json()["estado"] == "rejeitado"
    if marca == "CANCELADA":
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(FiscalDocument).values(codigo_status=marca))
            await sessao.commit()
    autorizador.respostas["recepcao"] = lambda c: ret_nf3e(c)
    nova = await v2._emitir(
        cliente, tenant_pronto, v2._corpo(substitui_referencia=anterior["referencia"])
    )
    assert nova.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", nova.text
    assert autorizador.servicos() == ["recepcao"] and len(await _documentos()) == 1


class TestDuplicidadeNaEmissao:
    """204 (G46) e 539 (G45): a nota pode existir no autorizador. Nem rejeitada nem autorizada, até a consulta."""

    @staticmethod
    def _duplicada(cstat: str):
        return lambda c: ret_nf3e(
            c, cstat, motivo="Rejeicao: Duplicidade de NF3e", com_protocolo=False
        )

    @pytest.mark.parametrize("cstat", ["204", "539"])
    async def test_v1_fica_incerta_e_a_consulta_resolve(
        self, cliente, emissor, autorizador, cstat
    ) -> None:
        autorizador.respostas["recepcao"] = self._duplicada(cstat)
        emitida = await _emitir_com_chave(cliente, emissor)
        saida = emitida.json()
        assert (saida["situacao"], saida["cstat"], saida["autorizado"]) == (
            "sem_confirmacao",
            cstat,
            False,
        )
        assert saida["proxima_acao"].startswith(f"POST /v1/nf3e/{saida['chave']}/consultar")
        assert [f.status for f in await _faturas()] == [StatusFatura.PENDENTE]
        assert (await _emitir_com_chave(cliente, emissor)).json() == saida
        resolvida = await cliente.post(
            f"/v1/nf3e/{saida['chave']}/consultar", headers=emissor["cabecalho"]
        )
        assert resolvida.json()["situacao"] == "autorizado"
        assert resolvida.json()["proxima_acao"] is None
        assert autorizador.servicos().count("recepcao") == 1

    @pytest.mark.parametrize("cstat", ["204", "539"])
    async def test_v2_fica_incerta_sem_rejeicao_e_a_reconsulta_resolve(
        self, cliente, tenant_pronto, autorizador, cstat
    ) -> None:
        autorizador.respostas["recepcao"] = self._duplicada(cstat)
        corpo = v2._corpo()
        saida = (await v2._emitir(cliente, tenant_pronto, corpo)).json()
        assert (saida["estado"], saida["rejeicao"]) == ("situacao_incerta", None)
        presa = await v2._emitir(
            cliente, tenant_pronto, v2._corpo(substitui_referencia=corpo["referencia"])
        )
        assert presa.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
        resolvida = await cliente.post(
            f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar",
            headers=tenant_pronto["cabecalho"],
        )
        assert resolvida.json()["estado"] == "autorizado"
        assert autorizador.servicos().count("recepcao") == 1

    @pytest.mark.parametrize(
        ("cstat", "numeros"), [("539", [1, 2, 3]), ("204", [1, 1, 2])], ids=["539", "204"]
    )
    async def test_v2_depois_do_217_so_o_numero_do_204_volta(
        self, cliente, tenant_pronto, autorizador, cstat, numeros
    ) -> None:
        """539: o número é de outra nota, e o 217 da nossa chave encerra a tentativa sem liberá-lo. 204: a chave era a
        nossa, e o 217 prova que ela não está lá."""
        cabecalho = tenant_pronto["cabecalho"]
        autorizador.respostas["recepcao"] = self._duplicada(cstat)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "217", com_protocolo=False)
        colidida = v2._corpo()
        primeira = (await v2._emitir(cliente, tenant_pronto, colidida)).json()
        encerrada = (
            await cliente.post(
                f"/v2/nf3e/documentos/{colidida['referencia']}/reconsultar", headers=cabecalho
            )
        ).json()
        assert (encerrada["estado"], encerrada["rejeicao"]["cStat"]) == ("erro_envio", "217")
        assert ("proxima_acao" in encerrada["rejeicao"]) is (cstat == "539")

        autorizador.respostas["recepcao"] = lambda c: ret_nf3e(c)
        substituta = await v2._emitir(
            cliente, tenant_pronto, v2._corpo(substitui_referencia=colidida["referencia"])
        )
        assert substituta.json()["estado"] == "autorizado", substituta.text
        seguinte = (await v2._emitir(cliente, tenant_pronto, v2._corpo())).json()
        assert [n["numero"] for n in (primeira, substituta.json(), seguinte)] == numeros

    async def test_v1_depois_do_539_e_do_217_manda_emitir_com_numero_novo(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = self._duplicada("539")
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "217", com_protocolo=False)
        chave = (await _emitir_com_chave(cliente, emissor)).json()["chave"]
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.json()["situacao"] == "nao_autorizado"
        assert "outro número" in resposta.json()["proxima_acao"]
        autorizador.respostas["recepcao"] = lambda c: ret_nf3e(c)
        nova = await _emitir_com_chave(cliente, emissor, "pedido-novo")
        assert (nova.json()["numero"], nova.json()["proxima_acao"]) == ("2", None)

    @pytest.mark.parametrize("cstat", ["204", "218", "224", "539"])
    def test_a_guarda_do_numero_continua_no_servico(self, cstat) -> None:
        """No v2 o estado incerto já barra o 204 e o 539; a guarda do número não depende dele."""
        from app.core.catalogo_erros import CodigoErro, ErroDeCliente
        from app.nf3e.pedido import NF3eIn
        from app.nf3e.servico import numero_reaproveitavel

        conteudo = NF3eIn.model_validate(pedido())
        anterior = FiscalDocument(
            chave=f"432612{conteudo.emit.CNPJ}660010000000011012345670",
            numero="1",
            serie=str(conteudo.serie),
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            codigo_status=cstat,
        )
        with pytest.raises(ErroDeCliente) as recusa:
            numero_reaproveitavel(anterior, pedido=conteudo, tp_amb_emissao="2")
        assert recusa.value.codigo is CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL
        anterior.codigo_status = "228"
        assert numero_reaproveitavel(anterior, pedido=conteudo, tp_amb_emissao="2") == 1


AJUSTE = "Ajuste de NF3e homologado"


class TestAjusteHomologadoNaConsulta:
    """110 na consulta (Visão Geral §4.5, p. 42): situação de nota que existe, com o protocolo da autorização dela. Só
    o `protNF3e` autoriza."""

    @pytest.mark.parametrize("autorizacao", ["100", "150"])
    async def test_v1_com_a_prova_fica_autorizada(
        self, cliente, emissor, autorizador, autorizacao
    ) -> None:
        from app.exportacao.processamento import _arquivo_emitido

        autorizador.respostas["recepcao"] = ErroTransporte("queda")
        await _emitir_com_chave(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "110", motivo=AJUSTE).replace(
            b"<cStat>100</cStat>", f"<cStat>{autorizacao}</cStat>".encode()
        )
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        saida = resposta.json()
        assert (saida["situacao"], saida["cstat"], saida["motivo"]) == (
            "autorizado",
            autorizacao,
            # O motivo é o do protocolo que deu o `cstat`, não o do 110 da consulta.
            "Autorizado o uso da NF3e",
        )
        (gravado,) = await _documentos()
        arquivo = _arquivo_emitido(gravado, False)
        assert arquivo is not None and arquivo.situacao == "autorizado"

    @pytest.mark.parametrize("antes", ["sem resposta", "fault", "rejeitada"])
    async def test_v1_sem_o_protocolo_fica_incerta_com_a_mensagem(
        self, cliente, emissor, autorizador, antes
    ) -> None:
        autorizador.respostas["recepcao"] = {
            "sem resposta": ErroTransporte("queda"),
            "fault": ErroSefazDefinitivo("soap:Sender"),
            "rejeitada": lambda c: ret_nf3e(c, "228", com_protocolo=False),
        }[antes]
        await _emitir_com_chave(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "110", motivo=AJUSTE, com_protocolo=False
        )
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        saida = resposta.json()
        assert (saida["situacao"], saida["autorizado"]) == ("sem_confirmacao", False)
        assert "cStat 110" in saida["motivo"] and AJUSTE in saida["motivo"]
        assert "/consultar" in saida["proxima_acao"]

    @pytest.mark.parametrize(
        "trocar",
        [
            lambda r: r.replace(b"<infProt><tpAmb>2", b"<infProt><tpAmb>1"),
            lambda r: r.replace(b"<cStat>100</cStat>", b"<cStat>228</cStat>"),
        ],
        ids=["outro ambiente", "protocolo de rejeição"],
    )
    async def test_v1_protocolo_que_nao_prova_nao_autoriza(
        self, cliente, emissor, autorizador, trocar
    ) -> None:
        autorizador.respostas["recepcao"] = ErroTransporte("queda")
        await _emitir_com_chave(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: trocar(ret_cons_sit(c, "110", motivo=AJUSTE))
        await cliente.post(f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"])
        situacao = await cliente.get(f"/v1/nf3e/{documento.chave}", headers=emissor["cabecalho"])
        assert (situacao.json()["situacao"], situacao.json()["protocolo"]) == (
            "sem_confirmacao",
            None,
        )

    async def test_v1_a_ja_autorizada_continua_como_esta(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "110", motivo=AJUSTE, com_protocolo=False
        )
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert (resposta.json()["situacao"], resposta.json()["cstat"]) == ("autorizado", "100")

    @pytest.mark.parametrize(
        "envio",
        [ErroTransporte("queda"), ErroSefazDefinitivo("soap:Sender")],
        ids=["queda", "fault"],
    )
    async def test_v2_incerta_sem_prova_e_autorizada_com_ela(
        self, cliente, tenant_pronto, autorizador, envio
    ) -> None:
        autorizador.respostas["recepcao"] = envio
        corpo = v2._corpo()
        await v2._emitir(cliente, tenant_pronto, corpo)
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/reconsultar"
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "110", motivo=AJUSTE, com_protocolo=False
        )
        sem = (await cliente.post(rota, headers=tenant_pronto["cabecalho"])).json()
        assert (sem["estado"], sem["rejeicao"]) == ("situacao_incerta", None)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "110", motivo=AJUSTE)
        com = (await cliente.post(rota, headers=tenant_pronto["cabecalho"])).json()
        assert (com["estado"], com["prova"]["cStat"]) == ("autorizado", "100")


async def test_sem_xml_guardado_o_xml_e_o_pdf_dao_o_mesmo_erro(
    cliente, emissor, autorizador
) -> None:
    """A coluna aceita nulo: o vazio é erro do catálogo, nunca 200 sem corpo."""
    chave = await _autorizada(cliente, emissor)
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(update(FiscalDocument).values(xml_assinado=None, xml_autorizado=None))
        await sessao.commit()
    xml, pdf = [
        await cliente.get(f"/v1/nf3e/{chave}/{rota}", headers=emissor["cabecalho"])
        for rota in ("xml", "pdf")
    ]
    assert xml.json()["codigo"] == pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
    assert xml.status_code == pdf.status_code >= 400


class TestCotaDeEmissao:
    @staticmethod
    def _cota(app_teste, limite: int = 1, **extra):
        from app.api.v1 import nfe_emissao
        from app.core.cota_emissao import EmissaoCota

        cota = EmissaoCota.padrao(limite=limite, **extra)
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota

    async def test_excedida_e_429_antes_de_numero_certificado_e_rede(
        self, cliente, app_teste, emissor, autorizador, monkeypatch
    ) -> None:
        from app.nf3e import servico

        self._cota(app_teste)
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201

        async def nao_chega(*_a, **_k):
            raise AssertionError("certificado aberto depois da cota excedida")

        monkeypatch.setattr(servico, "certificado_do_emitente", nao_chega)
        barrada = await _emitir_com_chave(cliente, emissor, "outro-pedido")
        assert (barrada.status_code, barrada.json()["codigo"]) == (429, "COTA_EXCEDIDA")
        assert len(await _documentos()) == 1 and len(await _faturas()) == 1
        assert autorizador.servicos() == ["recepcao"]

    async def test_limitador_fora_e_503_sem_emitir(
        self, cliente, app_teste, emissor, autorizador
    ) -> None:
        class Fora:
            async def incrementar(self, *_a, **_k):
                raise ConnectionError("redis fora do ar")

        self._cota(app_teste, armazenamento=Fora())
        resposta = await _emitir_com_chave(cliente, emissor)
        assert (resposta.status_code, resposta.json()["codigo"]) == (503, "LIMITADOR_INDISPONIVEL")
        assert await _documentos() == [] and autorizador.chamadas == []

    async def test_repeticao_nao_gasta_nem_e_barrada(
        self, cliente, app_teste, emissor, autorizador
    ) -> None:
        self._cota(app_teste, limite=2)
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 201
        for _ in range(3):
            assert (await _emitir_com_chave(cliente, emissor)).status_code == 200
        # As repetições não gastaram: ainda cabe a segunda emissão, e só a terceira é barrada.
        assert (await _emitir_com_chave(cliente, emissor, "segundo-pedido")).status_code == 201
        assert (await _emitir_com_chave(cliente, emissor, "terceiro-pedido")).status_code == 429
        assert (await _emitir_com_chave(cliente, emissor)).status_code == 200


async def test_reenvio_do_que_nunca_saiu_confere_a_producao_de_novo(
    cliente, sessao_db, autorizador
) -> None:
    """Circuito aberto não grava nada: a mesma chave é uma emissão nova, e passa outra vez pela trava de produção."""
    emissor = await _tenant(
        cliente, sessao_db, "nf3e-prod", escopos=("leitura", "emissao", "producao")
    )

    async def habilitar(modelos: list[str]) -> None:
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(Tenant)
                .where(Tenant.id == emissor["tenant_id"])
                .values(producao_modelos=modelos)
            )
            await sessao.commit()

    sessao_db.add_all(endpoints(ambiente="1"))
    await sessao_db.commit()
    await habilitar(["nf3e"])
    circuito = registro_padrao.obter(
        chave_sefaz("RS", "nf3e-autorizacao", ambiente="1", modelo="66")
    )
    for _ in range(10):
        circuito.registrar_falha()
    aberta = await _emitir_com_chave(cliente, emissor, ambiente="producao")
    assert aberta.json()["pode_ter_sido_processada"] is False, aberta.text
    assert await _documentos() == [] and await _faturas() == []

    registro_padrao.resetar()
    await habilitar([])
    recusada = await _emitir_com_chave(cliente, emissor, ambiente="producao")
    assert recusada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert autorizador.chamadas == []
    await habilitar(["nf3e"])
    # Rejeição basta para provar o envio: o protocolo do dublê é do ambiente 2.
    autorizador.respostas["recepcao"] = lambda c: ret_nf3e(c, "228", com_protocolo=False)
    enviada = await _emitir_com_chave(cliente, emissor, ambiente="producao")
    assert (enviada.json()["numero"], enviada.json()["ambiente"]) == ("1", "producao")
    assert autorizador.servicos() == ["recepcao"]


async def test_fatura_da_nf3e_nao_entra_na_varredura_da_nfse(
    cliente, sessao_db, emissor, autorizador, monkeypatch
) -> None:
    """A varredura pega fatura `PROCESSANDO`; a da NF3e sem desfecho fica `PENDENTE`, e quem a resolve é a consulta."""
    from app.nfse import servico as nfse

    autorizador.respostas["recepcao"] = ErroTransporte("queda")
    await _emitir_com_chave(cliente, emissor)
    vistas: list[object] = []

    async def espiar(*_a, invoice_id, **_k):
        vistas.append(invoice_id)

    monkeypatch.setattr(nfse, "reconciliar_emissao", espiar)
    await nfse.reconciliar_pendentes(sessao_db, idade_min=-1)
    assert vistas == []


class TestCnpjAlfanumerico:
    ALFA = "12ABC34501DE35"

    def test_mascara_e_minuscula_viram_a_forma_do_leiaute(self) -> None:
        corpo = pedido()
        corpo["emit"]["CNPJ"] = "12.abc.345/01de-35"
        assert NF3eEmissaoIn.model_validate(corpo).emit.CNPJ == self.ALFA

    @pytest.mark.parametrize("parte", ["emit", "dest"])
    @pytest.mark.parametrize(
        ("tp_amb", "dia", "aceito"),
        [
            ("2", "2026-04-05", False),
            ("2", "2026-04-06", True),
            ("1", "2026-07-05", False),
            ("1", "2026-07-06", True),
        ],
    )
    def test_so_vale_a_partir_da_implantacao_no_ambiente(self, parte, tp_amb, dia, aceito) -> None:
        """NT Conjunta 2025.001, cronograma: homologação 06/04/2026, produção 06/07/2026; a nota cita a NF3e."""
        from app.core.catalogo_erros import CodigoErro, ErroDeCliente
        from app.nf3e.gerador import Identidade, _conferir_vigencia_do_cnpj
        from app.nf3e.pedido import NF3eIn

        corpo = pedido(dhEmi=f"{dia}T10:00:00-03:00")
        corpo[parte].pop("CPF", None)
        corpo[parte]["CNPJ"] = self.ALFA
        conteudo = NF3eIn.model_validate(corpo)
        identidade = Identidade(numero=1, tp_amb=tp_amb, c_nf="0000001")
        if aceito:
            _conferir_vigencia_do_cnpj(conteudo, identidade)
            return
        with pytest.raises(ErroDeCliente) as recusa:
            _conferir_vigencia_do_cnpj(conteudo, identidade)
        assert recusa.value.codigo is CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO

    async def test_a_recusa_sai_pela_rota_sem_gastar_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        corpo = pedido(dhEmi="2026-04-05T10:00:00-03:00")
        corpo["dest"].pop("CPF")
        corpo["dest"]["CNPJ"] = self.ALFA
        resposta = await cliente.post(
            "/v1/nf3e/emitir",
            json=corpo,
            headers={**emissor["cabecalho"], "Idempotency-Key": CHAVE_DO_PEDIDO},
        )
        assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO", resposta.text
        assert await _documentos() == [] and autorizador.chamadas == []
