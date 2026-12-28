"""`SubstituirNfse` pela rota real: `POST /v1/emissoes/{invoice_id}/substituicao` (manual ABRASF 2.04, 6.1.5 e 7.2.5).

Contra Postgres real e o app inteiro; só o transporte do município é o dublê, com retornos no leiaute oficial.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tax import CalculoAudit
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import substituicao_municipal
from app.nfse.abrasf204.driver import DriverAbrasf204, ErroTransporteAbrasf
from app.nfse.abrasf204.esquema import NS_NFSE, ErroLeiauteAbrasf, validar
from app.nfse.abrasf204.soap import Operacao
from app.nfse.servico import ConfiguracaoFiscalAmbigua
from sqlalchemy import select, update

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    envelope_soap,
    lista_erros,
    resposta,
    retorno_substituicao,
)
from tests.apoio_emissao_municipal import (
    QuedaDoProcesso,
    cabecalho,
    cancelamento_ok,
    chave_do_rps,
    consulta_ok,
    consulta_sem_nota,
    dados_do_envio,
    derrubada,
    emitir,
    gerar_ok,
    gerar_recusado,
    numero_nfse,
    sondar_travas,
    travada,
)

pytest_plugins = ["tests.apoio_fixtures_municipal"]

N = f"{{{NS_NFSE}}}"
CORPO = {"valor": "1800.00", "descricao": "Serviço refeito", "codigo_cancelamento": "1"}


def _substituir(cliente, tenant, invoice_id, chave="subst-0001-aaaa", **corpo):
    return cliente.post(
        f"/v1/emissoes/{invoice_id}/substituicao",
        json={**CORPO, **corpo},
        headers={**cabecalho(tenant), "Idempotency-Key": chave},
    )


async def _original(cliente, tenant, chave="original-0001") -> str:
    resposta_emissao = await emitir(cliente, tenant, chave)
    assert resposta_emissao.status_code == 201, resposta_emissao.text
    return resposta_emissao.json()["invoice_id"]


async def _fatura(sessao, invoice_id) -> Invoice:
    sessao.expire_all()
    return (
        await sessao.execute(select(Invoice).where(Invoice.id == uuid.UUID(str(invoice_id))))
    ).scalar_one()


async def _eventos(sessao, invoice_id) -> list[InvoiceEvent]:
    return list(
        (
            await sessao.execute(
                select(InvoiceEvent)
                .where(InvoiceEvent.invoice_id == uuid.UUID(str(invoice_id)))
                .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
            )
        ).scalars()
    )


async def _documento(sessao, invoice_id) -> FiscalDocument:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(str(invoice_id)))
        )
    ).scalar_one()


async def _contador(sessao, tenant) -> int:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig.proximo_numero_dps).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


class TestSubstituicao:
    async def test_substitui_a_nota_e_cancela_a_substituida(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        corpo = resposta_http.json()
        assert corpo["status"] == StatusFatura.AUTORIZADA.value
        assert corpo["chave"] == chave_do_rps(2)
        assert corpo["invoice_id"] != original
        assert transporte.operacoes() == ["GerarNfse", "SubstituirNfse"]

        envio = transporte.envios[1]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/SubstituirNfse"
        dados = dados_do_envio(envio["corpo"], Operacao.SUBSTITUIR_NFSE)
        validar(dados, elemento="SubstituirNfseEnvio")
        grupo = dados.find(f"{N}SubstituicaoNfse")
        pedido = grupo.find(f"{N}Pedido/{N}InfPedidoCancelamento")
        assert pedido.findtext(f"{N}IdentificacaoNfse/{N}Numero") == numero_nfse(1)
        assert pedido.findtext(f"{N}IdentificacaoNfse/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert pedido.findtext(f"{N}CodigoCancelamento") == "1"
        rps = grupo.find(f"{N}Rps/{N}InfDeclaracaoPrestacaoServico")
        assert rps.findtext(f"{N}Rps/{N}IdentificacaoRps/{N}Numero") == "2"
        assert rps.findtext(f"{N}Servico/{N}Valores/{N}ValorServicos") == "1800.00"
        assert grupo.find(f"{N}Pedido/{{http://www.w3.org/2000/09/xmldsig#}}Signature") is not None
        assert grupo.find(f"{N}Rps/{{http://www.w3.org/2000/09/xmldsig#}}Signature") is not None

        antiga = await _fatura(sessao_db, original)
        assert antiga.status is StatusFatura.CANCELADA
        assert (await _documento(sessao_db, original)).cancelado_em is not None
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao"
        assert evento.requisicao["substituta_invoice_id"] == corpo["invoice_id"]
        assert evento.resposta == {"confirmado_por": "SubstituirNfse"}
        assert "<NfseSubstituida>" in evento.xml_evento

        nova = await _documento(sessao_db, corpo["invoice_id"])
        assert nova.numero == numero_nfse(2)
        assert "SubstituirNfseEnvio" in nova.xml_assinado
        assert (await _contador(sessao_db, prestador)) == 3
        laudos = (
            await sessao_db.execute(
                select(CalculoAudit.invoice_id).where(
                    CalculoAudit.invoice_id == uuid.UUID(corpo["invoice_id"])
                )
            )
        ).all()
        assert len(laudos) == 1, "a substituta é uma emissão: deixa o laudo, como a unitária"

    async def test_onb_071_configuracao_de_outra_filial_nao_serve_a_substituta(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """A série, o número e a inscrição municipal seriam os da outra: recusa antes de numerar e de enviar."""
        original = await _original(cliente, prestador)
        await sessao_db.execute(update(TenantFiscalConfig).values(cnpj_prestador="11222333000262"))
        await sessao_db.commit()
        resposta_http = await _substituir(cliente, prestador, original)
        assert resposta_http.status_code == 422, resposta_http.text
        assert "é de outro prestador" in resposta_http.text
        assert transporte.operacoes() == ["GerarNfse"]
        assert await _contador(sessao_db, prestador) == 2
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA

    async def test_reenvio_idempotente_nao_transmite_de_novo(
        self, cliente, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        primeira = await _substituir(cliente, prestador, original)
        segunda = await _substituir(cliente, prestador, original)

        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["invoice_id"] == primeira.json()["invoice_id"]
        assert transporte.operacoes().count("SubstituirNfse") == 1

        outro_corpo = await _substituir(cliente, prestador, original, valor="1.00")
        assert outro_corpo.status_code == 409

    async def test_recusa_do_municipio_mantem_a_substituida(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE, resposta("SubstituirNfseResposta", lista_erros("E80"))
            )
        ]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 502, resposta_http.text
        assert "E80" in str(resposta_http.json()["detail"])
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        assert nova.status is StatusFatura.REJEITADA
        assert (await _eventos(sessao_db, nova.id))[-1].tipo == "rejeitada"
        assert transporte.operacoes() == ["GerarNfse", "SubstituirNfse"], "recusa não consulta"

    @pytest.mark.parametrize("cancelada_no_meio", [False, True])
    async def test_a1_que_nao_abre_no_mtls_nao_bloqueia_a_nota(
        self, cancelada_no_meio, cliente, sessao_db, prestador, transporte
    ) -> None:
        """Nada saiu: a substituta fica `ERRO`, e a antiga aceita outra substituição. Desfecho de outra não muda."""
        original = await _original(cliente, prestador)

        async def outra_grava() -> None:
            await sessao_db.execute(
                update(Invoice)
                .where(Invoice.idempotency_key == "subst-0001-aaaa")
                .values(status=StatusFatura.REJEITADA)
            )
            await sessao_db.commit()

        if cancelada_no_meio:
            transporte.segurar("SubstituirNfse", outra_grava)
        transporte.respostas["SubstituirNfse"] = [ErroCertificado("não carregou")]
        resposta = await _substituir(cliente, prestador, original)
        assert 400 <= resposta.status_code < 500, resposta.text
        assert "ConsultarNfsePorRps" not in transporte.operacoes()
        nova = await sessao_db.scalar(
            select(Invoice)
            .where(Invoice.idempotency_key == "subst-0001-aaaa")
            .execution_options(populate_existing=True)
        )
        assert nova.status is (StatusFatura.REJEITADA if cancelada_no_meio else StatusFatura.ERRO)

    async def test_ambiguo_com_a_nota_achada_conclui_a_troca(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert resposta_http.json()["chave"] == chave_do_rps(2)
        assert transporte.operacoes() == [
            "GerarNfse",
            "SubstituirNfse",
            "ConsultarNfsePorRps",
            "ConsultarNfsePorRps",
        ]
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.resposta == {"confirmado_por": "ConsultarNfsePorRps"}
        assert evento.xml_evento is None

    async def test_ambiguo_sem_nota_fica_processando_e_a_reconciliacao_fecha_a_troca(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 502, resposta_http.text
        assert "pode_ter_sido_processada=True" in resposta_http.json()["detail"]
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        assert nova.status is StatusFatura.PROCESSANDO
        evento = (await _eventos(sessao_db, nova.id))[-1]
        assert evento.tipo == "timeout_ambiguo"
        assert evento.requisicao["substitui"] == {
            "invoice_id": original,
            "numero_nfse": numero_nfse(1),
        }
        assert evento.requisicao["rps"]["numero"] == 2

        # Nunca reenvia: a mesma chave devolve a substituta pendente, e só a reconciliação conclui.
        de_novo = await _substituir(cliente, prestador, original)
        assert de_novo.status_code == 200
        assert transporte.operacoes().count("SubstituirNfse") == 1

        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]
        concluida = await cliente.post(
            f"/v1/emissoes/{nova.id}/reconciliar", headers=cabecalho(prestador)
        )
        assert concluida.status_code == 200, concluida.text
        assert concluida.json()["status"] == StatusFatura.AUTORIZADA.value
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao"

    async def test_nota_nova_achada_mas_antiga_nao_cancelada_fica_a_confirmar(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """Achar a nota nova não prova o cancelamento da antiga: sem a consulta dela, nada é inferido."""
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1),
        ]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao_a_confirmar"
        assert evento.status == "a_confirmar"
        assert "POST /v1/emissoes/{id}/cancelamento" in evento.mensagem
        assert evento.requisicao["substituta_invoice_id"] == resposta_http.json()["invoice_id"]

    async def test_cancelamento_manual_no_meio_nao_gera_segundo_evento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        await _substituir(cliente, prestador, original)
        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        # O operador cancela a antiga pela rota de cancelamento antes de a reconciliação rodar.
        transporte.respostas["CancelarNfse"] = [cancelamento_ok()]
        cancelada = await cliente.post(
            f"/v1/emissoes/{original}/cancelamento",
            json={"c_motivo": "1", "x_motivo": "Cancelada pelo operador"},
            headers=cabecalho(prestador),
        )
        assert cancelada.status_code == 200, cancelada.text
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]

        await cliente.post(f"/v1/emissoes/{nova.id}/reconciliar", headers=cabecalho(prestador))

        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("cancelamento") == 1 and "substituicao" not in tipos

    async def test_excecao_inesperada_do_transporte_e_desfecho_ambiguo_e_nao_500(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [RuntimeError("socket fechado no meio")]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 502, resposta_http.text
        assert "pode_ter_sido_processada=True" in resposta_http.json()["detail"]
        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        assert nova.status is StatusFatura.PROCESSANDO, (
            "a substituta foi gravada e espera reconciliação"
        )
        assert (await _eventos(sessao_db, nova.id))[-1].tipo == "timeout_ambiguo"
        assert "socket fechado" not in resposta_http.text, "só o tipo da exceção, nunca o texto"

    async def test_reconciliacao_de_emissao_comum_nao_cancela_ninguem(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        await emitir(cliente, prestador, "comum-ambiguo-1")
        invoice_id = (await sessao_db.execute(select(Invoice.id))).scalar_one()
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]

        concluida = await cliente.post(
            f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
        )

        assert concluida.json()["status"] == StatusFatura.AUTORIZADA.value
        assert [e.tipo for e in await _eventos(sessao_db, invoice_id)].count("substituicao") == 0


class TestConcorrenciaEIdempotencia:
    async def test_duas_substituicoes_simultaneas_da_mesma_nota_mandam_um_so_pedido(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        # O pedido que chega ao município fica lá até a outra requisição responder: evento, não `sleep`.
        respondida = asyncio.Event()
        transporte.segurar("SubstituirNfse", respondida.wait)

        async def substituir(chave: str):
            try:
                return await _substituir(cliente, prestador, original, chave=chave)
            finally:
                respondida.set()

        primeira, segunda = await asyncio.gather(
            substituir("subst-conc-aaaa"), substituir("subst-conc-bbbb")
        )

        assert sorted([primeira.status_code, segunda.status_code]) == [201, 409]
        assert transporte.operacoes().count("SubstituirNfse") == 1
        recusada = primeira if primeira.status_code == 409 else segunda
        # A primeira gravou a intenção antes da rede: a segunda a vê pendente e não manda outro pedido.
        assert "aguardando o município" in recusada.json()["detail"]
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA

    async def test_outra_substituicao_espera_a_pendente_ser_reconciliada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        assert (await _substituir(cliente, prestador, original)).status_code == 502

        outra = await _substituir(cliente, prestador, original, chave="subst-outra-aaaa")

        assert outra.status_code == 409, outra.text
        assert "aguardando o município" in outra.json()["detail"]
        assert transporte.operacoes().count("SubstituirNfse") == 1

    async def test_mesma_chave_e_mesmo_corpo_em_outra_fatura_e_conflito(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [gerar_ok(), gerar_ok(numero_nfse(2), rps=2)]
        primeira_nota = await _original(cliente, prestador, "original-0001")
        segunda_nota = await _original(cliente, prestador, "original-0002")
        transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE,
                retorno_substituicao(
                    substituida=numero_nfse(1), substituidora=numero_nfse(3), rps_substituta=3
                ),
            )
        ]
        primeira = await _substituir(cliente, prestador, primeira_nota, chave="subst-mesma-chave")

        outra_fatura = await _substituir(
            cliente, prestador, segunda_nota, chave="subst-mesma-chave"
        )
        repeticao = await _substituir(cliente, prestador, primeira_nota, chave="subst-mesma-chave")

        assert primeira.status_code == 201, primeira.text
        assert outra_fatura.status_code == 409
        assert "outra substituição" in outra_fatura.json()["detail"]
        assert (repeticao.status_code, repeticao.json()["ja_existia"]) == (200, True)
        assert transporte.operacoes().count("SubstituirNfse") == 1


class TestCrash:
    """Intenção gravada e commitada antes da rede: crash antes/depois do commit e do envio (V7 §12)."""

    async def test_crash_antes_do_commit_nao_deixa_substituta_nem_gasta_numero(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        original = await _original(cliente, prestador)

        def cai(self, pedido, rps):
            raise QuedaDoProcesso

        with monkeypatch.context() as m:
            m.setattr(DriverAbrasf204, "preparar_substituicao", cai)
            await derrubada(_substituir(cliente, prestador, original))
        assert len((await sessao_db.execute(select(Invoice))).scalars().all()) == 1
        assert (await _contador(sessao_db, prestador)) == 2

        refeita = await _substituir(cliente, prestador, original)
        assert refeita.status_code == 201, refeita.text

    async def test_crash_depois_do_commit_e_antes_da_resposta_a_reconciliacao_fecha_a_troca(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [QuedaDoProcesso()]

        await derrubada(_substituir(cliente, prestador, original))

        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        nova_id = nova.id
        assert nova.status is StatusFatura.PROCESSANDO
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        evento = (await _eventos(sessao_db, nova_id))[-1]
        assert evento.tipo == "envio_iniciado"
        assert evento.requisicao["substitui"]["invoice_id"] == original
        assert (await _contador(sessao_db, prestador)) == 3

        # Mesma chave: devolve a substituta pendente. Outra chave: espera. Nenhuma reenvia.
        mesma = await _substituir(cliente, prestador, original)
        outra = await _substituir(cliente, prestador, original, chave="subst-crash-outra")
        assert (mesma.status_code, outra.status_code) == (200, 409)
        assert transporte.operacoes().count("SubstituirNfse") == 1

        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]
        concluida = await cliente.post(
            f"/v1/emissoes/{nova_id}/reconciliar", headers=cabecalho(prestador)
        )
        assert concluida.status_code == 200, concluida.text
        assert concluida.json()["status"] == StatusFatura.AUTORIZADA.value
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA

    async def test_crash_depois_do_envio_e_antes_de_gravar_o_resultado(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        from app.nfse import substituicao_municipal as servico

        original = await _original(cliente, prestador)

        async def cai_ao_gravar_a_nota(*_args, **_kwargs):
            raise QuedaDoProcesso

        monkeypatch.setattr(servico, "_persistir", cai_ao_gravar_a_nota)
        await derrubada(_substituir(cliente, prestador, original))

        nova = (
            await sessao_db.execute(
                select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        assert nova.status is StatusFatura.PROCESSANDO, (
            "o município respondeu, mas o motor não gravou"
        )
        de_novo = await _substituir(cliente, prestador, original)
        assert de_novo.status_code == 200
        assert transporte.operacoes().count("SubstituirNfse") == 1


class TestRecusaAntesDeEnviar:
    @pytest.mark.parametrize("codigo", ["01", "05", "99"])
    async def test_codigo_do_leiaute_nacional_e_recusado_e_nao_convertido(
        self, cliente, sessao_db, prestador, transporte, codigo
    ) -> None:
        """A rota é única e aceita a união dos domínios; a nota municipal só aceita o tsCodigoCancelamentoNfse."""
        original = await _original(cliente, prestador)

        resposta_http = await _substituir(
            cliente,
            prestador,
            original,
            codigo_cancelamento=codigo,
            motivo="Motivo do leiaute nacional, que aqui nao vale",
        )

        assert resposta_http.status_code == 422, resposta_http.text
        assert "tsCodigoCancelamentoNfse" in resposta_http.text
        assert transporte.operacoes() == ["GerarNfse"]
        assert (await _contador(sessao_db, prestador)) == 2
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA

    async def test_grupo_da_dps_nacional_e_recusado_pelo_nome(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)

        resposta_http = await _substituir(cliente, prestador, original, obra={"c_obra": "1"})

        assert resposta_http.status_code == 422, resposta_http.text
        assert "ABRASF" in resposta_http.text and "obra" in resposta_http.text
        assert transporte.operacoes() == ["GerarNfse"]
        assert (await _contador(sessao_db, prestador)) == 2

    async def test_documento_municipal_sem_a_referencia_gravada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.invoice_id == uuid.UUID(original))
            .values(resposta_bruta={"rota": "abrasf_2_04"})
        )
        await sessao_db.commit()

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 409, resposta_http.text
        assert "numero_nfse" in resposta_http.text
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_emissao_inexistente_ou_de_outro_tenant(
        self, cliente, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        from tests.apoio_emissao_municipal import criar_tenant

        outro = await criar_tenant(cliente)

        assert (await _substituir(cliente, prestador, uuid.uuid4())).status_code == 404
        assert (
            await _substituir(cliente, outro, original, chave="subst-outro-aaa")
        ).status_code == 404
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_so_nfse_municipal_autorizada_e_nao_cancelada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [gerar_recusado("E1")]
        recusada = await emitir(cliente, prestador, "recusada-0001")
        assert recusada.status_code == 502
        sem_nota = (await sessao_db.execute(select(Invoice.id))).scalar_one()
        transporte.respostas["GerarNfse"] = [gerar_ok(numero_nfse(2), rps=2)]
        autorizada = await _original(cliente, prestador, "autorizada-0002")
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == uuid.UUID(autorizada))
            .values(status=StatusFatura.CANCELADA)
        )
        await sessao_db.commit()

        sem_documento = await _substituir(cliente, prestador, sem_nota, chave="subst-semdoc-aa")
        cancelada = await _substituir(cliente, prestador, autorizada, chave="subst-cancel-aa")

        assert sem_documento.status_code == 409
        # Sem documento não há caminho municipal: a rota única responde pelo nacional, sem falar com ninguém.
        assert "não tem NFS-e" in sem_documento.json()["detail"]
        assert cancelada.status_code == 409
        assert "só NFS-e autorizada" in cancelada.json()["detail"]
        assert "SubstituirNfse" not in transporte.operacoes()

    async def test_rps_da_substituta_fora_do_leiaute_nao_gasta_numero(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)

        resposta_http = await _substituir(
            cliente, prestador, original, tomador_documento="123456789", tomador_nome="X"
        )

        assert resposta_http.status_code == 422, resposta_http.text
        assert "9 caracteres" in resposta_http.json()["detail"]
        assert (await _contador(sessao_db, prestador)) == 2
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_sem_certificado_ativo(self, cliente, sessao_db, prestador, transporte) -> None:
        from app.db.models.tenant import TenantCertificate

        original = await _original(cliente, prestador)
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 422, resposta_http.text
        assert "certificado" in resposta_http.json()["detail"]

    async def test_certificado_de_outro_cnpj_sem_procuracao_no_padrao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        documento = await _documento(sessao_db, original)
        bruta = dict(documento.resposta_bruta)
        bruta["prestador"] = {**bruta["prestador"], "cnpj": "99888777000166"}
        documento.resposta_bruta = bruta
        await sessao_db.commit()

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 409, resposta_http.text
        assert "MUNICIPAL_SEM_PROCURACAO" in resposta_http.json()["detail"]
        assert resposta_http.headers["X-Codigo-Erro"] == "REPRESENTACAO_BLOQUEADA"

    async def test_falha_local_do_driver_desfaz_a_substituta_e_o_numero(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        def fora_do_leiaute(self, pedido, rps):
            raise ErroLeiauteAbrasf("fora do leiaute")

        monkeypatch.setattr(DriverAbrasf204, "preparar_substituicao", fora_do_leiaute)
        original = await _original(cliente, prestador)

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 422, resposta_http.text
        assert resposta_http.json()["detail"] == "fora do leiaute"
        assert (await _contador(sessao_db, prestador)) == 2
        assert len((await sessao_db.execute(select(Invoice))).scalars().all()) == 1
        assert transporte.operacoes() == ["GerarNfse"]

    @pytest.mark.parametrize(
        ("erro", "status"),
        [
            (ConfiguracaoFiscalAmbigua("informe o município"), 422),
            (CertificadoAmbiguo("há mais de um certificado ativo"), 409),
        ],
        ids=["configuracao-ambigua", "certificado-ambiguo"],
    )
    async def test_estados_ambiguos_do_tenant(
        self, cliente, prestador, transporte, monkeypatch, erro, status
    ) -> None:
        original = await _original(cliente, prestador)

        async def levanta(*_args, **_kwargs):
            raise erro

        monkeypatch.setattr(substituicao_municipal, "substituir", levanta)
        assert (await _substituir(cliente, prestador, original)).status_code == status


class TestRespostaAtrasada:
    """A resposta do `SubstituirNfse` chega depois de a reconciliação já ter fechado a troca.

    A substituta é relida com trava depois da rede: o que já foi concluído não é sobrescrito nem duplicado.
    """

    async def _reconciliar_no_meio(self, cliente, sessao_db, prestador, transporte) -> None:
        original_enviar = transporte.enviar

        async def enviar(**kwargs):
            if kwargs["acao_soap"].endswith("/SubstituirNfse"):
                sessao_db.expire_all()
                nova = (
                    await sessao_db.execute(
                        select(Invoice).where(Invoice.idempotency_key == "subst-0001-aaaa")
                    )
                ).scalar_one()
                transporte.respostas["ConsultarNfsePorRps"] = [
                    consulta_ok(numero_nfse(2), rps=2),
                    consulta_ok(numero_nfse(1), rps=1, cancelada=True),
                ]
                feita = await cliente.post(
                    f"/v1/emissoes/{nova.id}/reconciliar", headers=cabecalho(prestador)
                )
                assert feita.status_code == 200, feita.text
            return await original_enviar(**kwargs)

        transporte.enviar = enviar

    async def test_recusa_atrasada_nao_desfaz_a_substituta_concluida(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        await self._reconciliar_no_meio(cliente, sessao_db, prestador, transporte)
        transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE, resposta("SubstituirNfseResposta", lista_erros("E80"))
            )
        ]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert resposta_http.json()["status"] == StatusFatura.AUTORIZADA.value
        nova = await _fatura(sessao_db, resposta_http.json()["invoice_id"])
        assert nova.status is StatusFatura.AUTORIZADA
        assert "rejeitada" not in [e.tipo for e in await _eventos(sessao_db, nova.id)]
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA

    async def test_sucesso_atrasado_nao_grava_segundo_documento_nem_segundo_evento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        await self._reconciliar_no_meio(cliente, sessao_db, prestador, transporte)

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert (await _documento(sessao_db, resposta_http.json()["invoice_id"])).numero == (
            numero_nfse(2)
        )
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao") == 1

    async def test_cancelamento_manual_durante_o_envio_nao_ganha_evento_de_substituicao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """A substituída é relida com trava: cancelada no meio do envio, não recebe um segundo cancelamento."""
        original = await _original(cliente, prestador)
        original_enviar = transporte.enviar

        async def enviar(**kwargs):
            if kwargs["acao_soap"].endswith("/SubstituirNfse"):
                transporte.respostas["CancelarNfse"] = [cancelamento_ok()]
                feita = await cliente.post(
                    f"/v1/emissoes/{original}/cancelamento",
                    json={"c_motivo": "1", "x_motivo": "Cancelada pelo operador"},
                    headers=cabecalho(prestador),
                )
                assert feita.status_code == 200, feita.text
            return await original_enviar(**kwargs)

        transporte.enviar = enviar

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("cancelamento") == 1 and "substituicao" not in tipos


class TestSubstitutaCancelada:
    async def test_substituta_achada_ja_cancelada_nao_e_autorizada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2, cancelada=True),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert resposta_http.json()["status"] == StatusFatura.CANCELADA.value
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA


class TestTravaNaoAtravessaARede:
    """Nem a substituta nem a substituída ficam travadas enquanto o município responde."""

    async def test_desfecho_ambiguo_consulta_as_duas_notas_sem_trava(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = uuid.UUID(await _original(cliente, prestador))
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]

        async def sonda() -> list[bool]:
            sessao_db.expire_all()
            nova = (
                await sessao_db.execute(
                    select(Invoice.id).where(Invoice.idempotency_key == "subst-0001-aaaa")
                )
            ).scalar_one()
            return [
                await travada(sessao_db, Invoice, nova),
                await travada(sessao_db, Invoice, original),
            ]

        achados = sondar_travas(transporte, "ConsultarNfsePorRps", sonda)

        resposta_http = await _substituir(cliente, prestador, original)

        assert resposta_http.status_code == 201, resposta_http.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert achados == [[False, False], [False, False]]

    async def test_reconciliacao_confirma_a_substituida_sem_trava_nela(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original = uuid.UUID(await _original(cliente, prestador))
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        await _substituir(cliente, prestador, original)
        nova = (
            await sessao_db.execute(
                select(Invoice.id).where(Invoice.idempotency_key == "subst-0001-aaaa")
            )
        ).scalar_one()
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
        ]

        async def sonda() -> bool:
            return await travada(sessao_db, Invoice, original)

        achados = sondar_travas(transporte, "ConsultarNfsePorRps", sonda)

        feita = await cliente.post(f"/v1/emissoes/{nova}/reconciliar", headers=cabecalho(prestador))

        assert feita.status_code == 200, feita.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert achados == [False, False]


class TestTrocaAConfirmar:
    """Substituta autorizada sem a prova da troca (`substituicao_a_confirmar` na antiga) bloqueia outra substituição.

    Mesma regra da nacional (e87df26): só a reconciliação da substituta libera, provando que a antiga foi cancelada
    (vira `cancelled`) ou que continua ativa no município (`substituicao_nao_ocorreu`). Consulta sem resposta não
    muda nada.
    """

    async def _a_confirmar(self, cliente, sessao_db, prestador, transporte) -> tuple[str, str]:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(2), rps=2),
            consulta_ok(numero_nfse(1), rps=1),
        ]
        primeira = await _substituir(cliente, prestador, original)
        assert primeira.status_code == 201, primeira.text
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
        return original, primeira.json()["invoice_id"]

    async def test_segunda_substituicao_fica_bloqueada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, _ = await self._a_confirmar(cliente, sessao_db, prestador, transporte)

        segunda = await _substituir(cliente, prestador, original, chave="subst-0002-bbbb")

        assert segunda.status_code == 409, segunda.text
        assert "a confirmar" in segunda.json()["detail"]
        assert transporte.operacoes().count("SubstituirNfse") == 1

    async def test_reconciliar_a_substituta_prova_a_troca(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1, cancelada=True)
        ]

        feita = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)
        )

        assert feita.status_code == 200, feita.text
        assert feita.json()["status"] == StatusFatura.AUTORIZADA.value
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao"
        de_novo = await _substituir(cliente, prestador, original, chave="subst-0003-cccc")
        assert de_novo.status_code == 409
        assert transporte.operacoes().count("SubstituirNfse") == 1

    async def test_antiga_ativa_no_municipio_libera_outra_substituicao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(1), rps=1)]

        feita = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)
        )

        assert feita.status_code == 200, feita.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao_nao_ocorreu"
        assert evento.requisicao["substituta_invoice_id"] == substituta
        transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE,
                retorno_substituicao(substituidora=numero_nfse(3), rps_substituta=3),
            )
        ]
        outra = await _substituir(cliente, prestador, original, chave="subst-0004-dddd")
        assert outra.status_code != 409, outra.text
        assert transporte.operacoes().count("SubstituirNfse") == 2

    async def test_consulta_sem_resposta_nao_muda_nada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [ErroTransporteAbrasf("caiu de novo")]

        feita = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)
        )

        assert feita.status_code == 200, feita.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
        segunda = await _substituir(cliente, prestador, original, chave="subst-0005-eeee")
        assert segunda.status_code == 409

    async def test_reconciliacao_da_troca_sem_trava_na_rede(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1, cancelada=True)
        ]

        async def sonda() -> list[bool]:
            return [
                await travada(sessao_db, Invoice, uuid.UUID(substituta)),
                await travada(sessao_db, Invoice, uuid.UUID(original)),
            ]

        achados = sondar_travas(transporte, "ConsultarNfsePorRps", sonda)

        feita = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)
        )

        assert feita.status_code == 200, feita.text
        assert achados == [[False, False]]

    async def test_duas_reconciliacoes_da_troca_gravam_um_desfecho(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(1), rps=1)]
        transporte.segurar("ConsultarNfsePorRps", asyncio.Barrier(2).wait)

        primeira, segunda = await asyncio.gather(
            cliente.post(f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)),
            cliente.post(f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)),
        )

        assert (primeira.status_code, segunda.status_code) == (200, 200)
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao_nao_ocorreu") == 1

    @pytest.mark.parametrize(
        "retorno",
        [
            b"<html>502 Bad Gateway</html>",
            consulta_sem_nota(),
            consulta_ok(numero_nfse(1), rps=5),
            consulta_ok("2026000099", rps=1),
        ],
        ids=["ilegivel", "sem-nota", "outro-rps", "outro-numero"],
    )
    async def test_retorno_que_nao_prova_nada_nao_libera(
        self, cliente, sessao_db, prestador, transporte, retorno
    ) -> None:
        """Só a NFS-e antiga, pelo RPS, prestador e número dela, decide. O resto é inconclusivo, não negativa."""
        original, substituta = await self._a_confirmar(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [retorno]

        feita = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(prestador)
        )

        assert feita.status_code == 200, feita.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
        segunda = await _substituir(cliente, prestador, original, chave="subst-0006-ffff")
        assert segunda.status_code == 409
        assert transporte.operacoes().count("SubstituirNfse") == 1


class TestVinculoComDuasTentativas:
    """A tentativa A recusada pelo município (RPS 2) e a B que vale depois (RPS 3): cada fatura mostra a sua pelo GET.

    O caminho municipal grava `substituta_invoice_id` nos eventos da original, e o vínculo lê só os da substituta.
    """

    async def _a_recusada(self, cliente, prestador, transporte) -> tuple[str, str]:
        original = await _original(cliente, prestador)
        transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE, resposta("SubstituirNfseResposta", lista_erros("E80"))
            ),
            envelope_soap(
                Operacao.SUBSTITUIR_NFSE,
                retorno_substituicao(substituidora=numero_nfse(3), rps_substituta=3),
            ),
        ]
        recusada = await _substituir(cliente, prestador, original)
        assert recusada.status_code == 502, recusada.text
        corpo = (await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(prestador))).json()
        return original, str(corpo["substituicao"]["substituida_por_invoice_id"])

    async def _vinculos(self, cliente, prestador, *ids: str) -> list[dict]:
        return [
            (await cliente.get(f"/v1/emissoes/{i}", headers=cabecalho(prestador))).json()[
                "substituicao"
            ]
            for i in ids
        ]

    async def test_a_recusada_e_b_confirmada(self, cliente, prestador, transporte) -> None:
        original, a = await self._a_recusada(cliente, prestador, transporte)
        b = await _substituir(cliente, prestador, original, chave="subst-0002-bbbb")
        assert b.status_code == 201, b.text
        b = b.json()["invoice_id"]

        vinculo_a, vinculo_b, vinculo_original = await self._vinculos(
            cliente, prestador, a, b, original
        )

        assert (vinculo_a["substitui_invoice_id"], vinculo_a["situacao"]) == (
            original,
            "nao_substituida",
        )
        assert (vinculo_b["substitui_invoice_id"], vinculo_b["situacao"]) == (
            original,
            "substituida",
        )
        assert (vinculo_original["substituida_por_invoice_id"], vinculo_original["situacao"]) == (
            b,
            "substituida",
        )

    async def test_a_recusada_e_b_a_confirmar(self, cliente, prestador, transporte) -> None:
        original, a = await self._a_recusada(cliente, prestador, transporte)
        transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(3), rps=3),
            consulta_ok(numero_nfse(1), rps=1),
        ]
        b = await _substituir(cliente, prestador, original, chave="subst-0002-bbbb")
        assert b.status_code == 201, b.text
        b = b.json()["invoice_id"]

        vinculo_a, vinculo_b, vinculo_original = await self._vinculos(
            cliente, prestador, a, b, original
        )

        assert vinculo_a["situacao"] == "nao_substituida"
        assert vinculo_b["situacao"] == "a_confirmar"
        assert (vinculo_original["substituida_por_invoice_id"], vinculo_original["situacao"]) == (
            b,
            "a_confirmar",
        )
