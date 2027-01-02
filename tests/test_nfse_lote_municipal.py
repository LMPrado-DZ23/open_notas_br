"""Lote de RPS da NFS-e municipal ABRASF 2.04 pela rota real: `RecepcionarLoteRps` + `ConsultarLoteRps`.

Contra Postgres real e o app inteiro (`POST /v1/nfse/lotes-rps` e vizinhas); a única coisa trocada é o
transporte do webservice municipal (`obter_transporte_municipal`), que devolve retornos no leiaute oficial
(validados na errata do XSD 2.04). Cada teste afirma o efeito que uma regra do manual 2.04 (5.2 e 6.1.2)
exige: sem a regra, o teste falha.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.certificates.service import CertificadoAmbiguo
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import lote_municipal
from app.nfse.abrasf204.driver import DriverAbrasf204, ErroTransporteAbrasf
from app.nfse.abrasf204.esquema import NS_NFSE, ErroLeiauteAbrasf, validar
from app.nfse.abrasf204.soap import Operacao
from app.nfse.servico import ConfiguracaoFiscalAmbigua
from app.webhooks import service as webhooks
from sqlalchemy import select

from tests.apoio_abrasf204 import CNPJ_PRESTADOR, IBGE_FICTICIO
from tests.apoio_emissao_municipal import (
    PROTOCOLO,
    QuedaDoProcesso,
    cabecalho,
    chave_do_rps,
    configurar_municipal,
    consulta_lote,
    consulta_ok,
    consulta_sem_nota,
    criar_tenant,
    dados_do_envio,
    derrubada,
    enviar_certificado,
    enviar_lote,
    lote_com_erro,
    lote_processado,
    lote_sincrono_ok,
    lote_sincrono_recusado,
    numero_nfse,
    recepcao_ok,
    recepcao_recusada,
    registrar_municipio,
    sondar_travas,
    travada,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

N = f"{{{NS_NFSE}}}"
ROTA = "/v1/nfse/lotes-rps"

pytest_plugins = ["tests.apoio_fixtures_municipal"]


@pytest.fixture
def avisos(monkeypatch) -> list[tuple[str, str]]:
    """Cada webhook pedido: o tipo e a fatura."""
    pedidos: list[tuple[str, str]] = []

    async def enfileirar(_db, _tenant, *, tipo_evento, payload, **_extra):
        pedidos.append((tipo_evento, payload["invoice_id"]))

    monkeypatch.setattr(webhooks, "enfileirar", enfileirar)
    return pedidos


async def _lote(sessao, lote_id: str) -> NfseLoteMunicipal:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(NfseLoteMunicipal).where(NfseLoteMunicipal.id == uuid.UUID(lote_id))
        )
    ).scalar_one()


async def _faturas(sessao, lote_id: str) -> list[Invoice]:
    """As faturas do lote, na ordem dos itens."""
    lote = await _lote(sessao, lote_id)
    return [
        (
            await sessao.execute(select(Invoice).where(Invoice.id == uuid.UUID(item["invoice_id"])))
        ).scalar_one()
        for item in lote.itens
    ]


async def _eventos(sessao, invoice_id: uuid.UUID) -> list[InvoiceEvent]:
    return list(
        (
            await sessao.execute(
                select(InvoiceEvent)
                .where(InvoiceEvent.invoice_id == invoice_id)
                .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
            )
        ).scalars()
    )


async def _documentos(sessao) -> list[FiscalDocument]:
    sessao.expire_all()
    return list((await sessao.execute(select(FiscalDocument))).scalars())


async def _config(sessao, tenant) -> TenantFiscalConfig:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


async def _nada_gravado(sessao, tenant) -> None:
    """Recusa local: nenhuma fatura, nenhum lote e o contador de RPS intacto."""
    sessao.expire_all()
    assert (await sessao.execute(select(Invoice))).scalars().all() == []
    assert (await sessao.execute(select(NfseLoteMunicipal))).scalars().all() == []
    assert (await _config(sessao, tenant)).proximo_numero_dps == 1


class TestRecepcao:
    async def test_envia_o_lote_assinado_valido_e_guarda_o_protocolo(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        resposta = await enviar_lote(cliente, prestador, "lote-0001-aaaa")

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == "enviado"
        assert corpo["protocolo"] == PROTOCOLO
        assert corpo["numero_lote"] == 1
        assert corpo["municipio_ibge"] == IBGE_FICTICIO
        assert [item["status"] for item in corpo["itens"]] == ["processing", "processing"]
        assert [item["rps_numero"] for item in corpo["itens"]] == [1, 2]
        assert "simulada" not in resposta.text  # só o lote de simulação traz a marca
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/RecepcionarLoteRps"
        dados = dados_do_envio(envio["corpo"], Operacao.RECEPCIONAR_LOTE_RPS)
        validar(dados, elemento="EnviarLoteRpsEnvio")
        lote_xml = dados.find(f"{N}LoteRps")
        assert lote_xml.findtext(f"{N}NumeroLote") == "1"
        assert lote_xml.findtext(f"{N}QuantidadeRps") == "2"
        assert lote_xml.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        rps = lote_xml.findall(f"{N}ListaRps/{N}Rps")
        assert [
            r.findtext(f"{N}InfDeclaracaoPrestacaoServico/{N}Rps/{N}IdentificacaoRps/{N}Numero")
            for r in rps
        ] == ["1", "2"]
        assert all(r.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None for r in rps)
        assert dados.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None

        lote = await _lote(sessao_db, corpo["id"])
        assert lote.protocolo == PROTOCOLO
        assert lote.status is StatusLoteMunicipal.ENVIADO
        assert "EnviarLoteRpsEnvio" in lote.xml_enviado
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 3
        for fatura in await _faturas(sessao_db, corpo["id"]):
            assert fatura.status is StatusFatura.PROCESSANDO
            evento = (await _eventos(sessao_db, fatura.id))[-1]
            assert evento.tipo == "lote_recepcionado"
            assert evento.requisicao["protocolo"] == PROTOCOLO
        assert await _documentos(sessao_db) == []

    async def test_recepcao_recusada_rejeita_todas_as_faturas(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [recepcao_recusada("E10")]

        resposta = await enviar_lote(cliente, prestador, "lote-recusa-aaaa")

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == "rejeitado"
        assert corpo["protocolo"] is None
        assert "E10" in corpo["mensagem"]
        assert [item["status"] for item in corpo["itens"]] == ["rejected", "rejected"]
        assert all("E10" in item["erro"] for item in corpo["itens"])
        assert transporte.operacoes() == ["RecepcionarLoteRps"], "recusa definitiva não consulta"

    async def test_mesma_chave_devolve_o_lote_sem_reenviar(
        self, cliente, prestador, transporte
    ) -> None:
        primeira = await enviar_lote(cliente, prestador, "lote-idem-aaaa")
        segunda = await enviar_lote(cliente, prestador, "lote-idem-aaaa")

        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["id"] == primeira.json()["id"]
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

    async def test_mesma_chave_com_outro_conteudo_e_conflito(
        self, cliente, prestador, transporte
    ) -> None:
        await enviar_lote(cliente, prestador, "lote-conflito-aaaa", itens=2)
        diferente = await enviar_lote(cliente, prestador, "lote-conflito-aaaa", itens=3)

        assert diferente.status_code == 409
        assert "já foi usada com um lote diferente" in diferente.json()["detail"]
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

    async def test_lote_vazio_ou_grande_demais_nao_chega_ao_servico(
        self, cliente, prestador, transporte
    ) -> None:
        vazio = await enviar_lote(cliente, prestador, "lote-vazio-aaaa", itens=0)
        grande = await enviar_lote(cliente, prestador, "lote-grande-aaaa", itens=51)
        chave_curta = await enviar_lote(cliente, prestador, "curta")

        assert (vazio.status_code, grande.status_code, chave_curta.status_code) == (422, 422, 422)
        assert transporte.envios == []


class TestSincrono:
    """`RecepcionarLoteRpsSincrono`: sem protocolo; as notas voltam na própria chamada."""

    async def test_as_notas_voltam_na_chamada_e_o_lote_ja_nasce_processado(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        resposta = await enviar_lote(cliente, prestador, "lote-sinc-aaaa", sincrono=True)

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == "processado"
        assert corpo["protocolo"] is None
        assert [(i["status"], i["chave"]) for i in corpo["itens"]] == [
            ("authorized", chave_do_rps(1)),
            ("authorized", chave_do_rps(2)),
        ]
        assert transporte.operacoes() == ["RecepcionarLoteRpsSincrono"]
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/RecepcionarLoteRpsSincrono"
        dados = dados_do_envio(envio["corpo"], Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO)
        validar(dados, elemento="EnviarLoteRpsSincronoEnvio")
        assert dados.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None
        documentos = await _documentos(sessao_db)
        assert {d.numero for d in documentos} == {numero_nfse(1), numero_nfse(2)}
        assert all("EnviarLoteRpsSincronoEnvio" in d.xml_assinado for d in documentos)

    async def test_recusa_do_lote_rejeita_todas_as_faturas(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRpsSincrono"] = [lote_sincrono_recusado((2, "E50"))]

        corpo = (await enviar_lote(cliente, prestador, "lote-sinc-bbbb", sincrono=True)).json()

        assert corpo["status"] == "rejeitado"
        assert [i["status"] for i in corpo["itens"]] == ["rejected", "rejected"]
        assert "E50" in corpo["itens"][1]["erro"]
        assert "RPS 2:" in corpo["itens"][0]["erro"] and "RPS 2:" not in corpo["itens"][1]["erro"]

    async def test_desfecho_ambiguo_consulta_cada_rps_e_nao_reenvia(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRpsSincrono"] = [ErroTransporteAbrasf("caiu")]

        corpo = (await enviar_lote(cliente, prestador, "lote-sinc-cccc", sincrono=True)).json()

        assert corpo["status"] == "ambiguo"
        assert transporte.operacoes() == [
            "RecepcionarLoteRpsSincrono",
            *["ConsultarNfsePorRps"] * 2,
        ]

    async def test_nota_de_outro_rps_no_retorno_nao_conclui(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRpsSincrono"] = [lote_sincrono_ok(1, 7)]

        corpo = (await enviar_lote(cliente, prestador, "lote-sinc-dddd", sincrono=True)).json()

        assert corpo["status"] == "ambiguo", (
            "retorno que não corresponde ao pedido é desfecho ambíguo"
        )
        assert all(i["chave"] is None for i in corpo["itens"])

    async def test_o_modo_faz_parte_da_chave_de_idempotencia(
        self, cliente, prestador, transporte
    ) -> None:
        await enviar_lote(cliente, prestador, "lote-sinc-eeee", sincrono=True)
        outro_modo = await enviar_lote(cliente, prestador, "lote-sinc-eeee", sincrono=False)
        assert outro_modo.status_code == 409


class TestRecusaLocal:
    """Falha local: nada sai, nada fica gravado e o número do RPS volta."""

    async def test_um_item_fora_do_leiaute_rejeita_o_lote_inteiro(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        resposta = await cliente.post(
            ROTA,
            json={
                "itens": [
                    {"valor": "10.00", "descricao": "Item bom"},
                    {
                        "valor": "20.00",
                        "descricao": "Item com tomador inválido",
                        "tomador_documento": "123456789",
                        "tomador_nome": "X",
                    },
                ]
            },
            headers={**cabecalho(prestador), "Idempotency-Key": "lote-local-aaaa"},
        )

        assert resposta.status_code == 422, resposta.text
        assert "item 2" in resposta.json()["detail"]
        assert transporte.envios == []
        await _nada_gravado(sessao_db, prestador)

    async def test_falha_local_do_driver_desfaz_faturas_e_numeracao(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        def lote_fora_do_leiaute(self, lote, *, sincrono):
            raise ErroLeiauteAbrasf("lote fora do leiaute")

        monkeypatch.setattr(DriverAbrasf204, "preparar_lote", lote_fora_do_leiaute)
        resposta = await enviar_lote(cliente, prestador, "lote-driver-aaaa")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["detail"] == "lote fora do leiaute"
        assert transporte.envios == []
        await _nada_gravado(sessao_db, prestador)

    async def test_rota_nacional_nao_aceita_lote_abrasf(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        config = await _config(sessao_db, prestador)
        config.aderente_emissor_nacional = True
        await sessao_db.commit()

        resposta = await enviar_lote(cliente, prestador, "lote-nacional-aaaa")

        assert resposta.status_code == 422, resposta.text
        assert "só atende a rota municipal" in resposta.json()["detail"]
        assert transporte.envios == []
        await _nada_gravado(sessao_db, prestador)

    async def test_municipio_sem_registro_recusa_antes_do_numero(
        self, cliente, sessao_db, sem_nacional, transporte
    ) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant, codigo="9999960")
        await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)

        resposta = await enviar_lote(cliente, tenant, "lote-sem-registro-aaaa")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "NFSE_MUNICIPIO_SEM_REGISTRO"
        assert transporte.envios == []
        await _nada_gravado(sessao_db, tenant)

    async def test_sem_certificado(self, cliente, sessao_db, sem_nacional, transporte) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant)
        await registrar_municipio(sessao_db)

        resposta = await enviar_lote(cliente, tenant, "lote-sem-cert-aaaa")

        assert resposta.status_code == 422, resposta.text
        assert "certificado A1" in resposta.json()["detail"]
        await _nada_gravado(sessao_db, tenant)

    async def test_certificado_de_outro_cnpj_sem_procuracao_no_padrao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        config = await _config(sessao_db, prestador)
        config.cnpj_prestador = "99888777000166"
        await sessao_db.commit()

        resposta = await enviar_lote(cliente, prestador, "lote-procuracao-aaaa")

        assert resposta.status_code == 409, resposta.text
        assert "MUNICIPAL_SEM_PROCURACAO" in resposta.json()["detail"]
        assert resposta.headers["X-Codigo-Erro"] == "REPRESENTACAO_BLOQUEADA"
        await _nada_gravado(sessao_db, prestador)

    async def test_configuracao_ambigua_e_certificado_ambiguo(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        async def ambigua(*_args, **_kwargs):
            raise ConfiguracaoFiscalAmbigua("informe o município")

        async def certificados(*_args, **_kwargs):
            raise CertificadoAmbiguo("há mais de um certificado ativo")

        monkeypatch.setattr(lote_municipal, "enviar", ambigua)
        assert (await enviar_lote(cliente, prestador, "lote-ambigua-aaaa")).status_code == 422
        monkeypatch.setattr(lote_municipal, "enviar", certificados)
        assert (await enviar_lote(cliente, prestador, "lote-ambigua-bbbb")).status_code == 409


class TestConsulta:
    async def test_consulta_ate_o_fim_conclui_cada_nota_pelo_seu_rps(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-consulta-aaaa")).json()["id"]
        # Situação 2 (não processado), 2 de novo, e então 4 com as notas em ordem trocada.
        transporte.respostas["ConsultarLoteRps"] = [
            consulta_lote(2),
            consulta_lote(2),
            lote_processado(2, 1),
        ]

        primeira = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        segunda = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert [primeira.json()["status"], segunda.json()["status"]] == ["enviado", "enviado"]
        assert primeira.json()["situacao_municipio"] == "2"
        assert "NAO_PROCESSADO" in primeira.json()["mensagem"]
        assert await _documentos(sessao_db) == []

        final = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert final.status_code == 200, final.text
        corpo = final.json()
        assert corpo["status"] == "processado"
        assert corpo["situacao_municipio"] == "4"
        assert corpo["mensagem"] is None
        assert [(i["status"], i["chave"]) for i in corpo["itens"]] == [
            ("authorized", chave_do_rps(1)),
            ("authorized", chave_do_rps(2)),
        ]
        consulta = dados_do_envio(transporte.envios[-1]["corpo"], Operacao.CONSULTAR_LOTE_RPS)
        assert consulta.findtext(f"{N}Protocolo") == PROTOCOLO
        assert consulta.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert transporte.operacoes() == ["RecepcionarLoteRps", *["ConsultarLoteRps"] * 3]

        documentos = {d.numero: d for d in await _documentos(sessao_db)}
        assert set(documentos) == {numero_nfse(1), numero_nfse(2)}
        for rps, documento in ((1, documentos[numero_nfse(1)]), (2, documentos[numero_nfse(2)])):
            assert documento.protocolo == PROTOCOLO
            assert documento.resposta_bruta["rps"]["numero"] == rps
            assert "EnviarLoteRpsEnvio" in documento.xml_assinado
            assert "<CompNfse" in documento.xml_autorizado

        # Lote concluído não fala mais com o município.
        de_novo = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert de_novo.json()["status"] == "processado"
        assert transporte.operacoes().count("ConsultarLoteRps") == 3

    async def test_situacao_3_rejeita_o_lote_inteiro_com_o_erro_de_cada_rps(
        self, cliente, sessao_db, prestador, transporte, avisos
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-erro-aaaa")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [lote_com_erro((2, "E50"))]

        resposta = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        corpo = resposta.json()
        assert corpo["status"] == "rejeitado"
        assert corpo["situacao_municipio"] == "3"
        assert "E50" in corpo["mensagem"]
        primeiro, segundo = corpo["itens"]
        assert (primeiro["status"], segundo["status"]) == ("rejected", "rejected")
        assert "um único erro rejeita todos os RPS" in primeiro["erro"]
        # O item 1 não tem erro próprio, mas o lote inteiro caiu por causa do RPS 2: o código aparece nos dois.
        assert "RPS 2: Erro E50 no RPS 2" in primeiro["erro"]
        assert "[E50] Erro E50 no RPS 2" in segundo["erro"]
        assert "RPS 2:" not in segundo["erro"], "o erro do próprio RPS não leva prefixo"
        assert await _documentos(sessao_db) == []
        # Um aviso por nota recusada, mesmo consultando o lote de novo.
        await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert sorted(avisos) == sorted(("nfse.rejeitada", i["invoice_id"]) for i in corpo["itens"])

    async def test_resposta_ilegivel_ou_divergente_nao_conclui_nada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-diverge-aaaa")).json()["id"]

        transporte.respostas["ConsultarLoteRps"] = [ErroTransporteAbrasf("conexão caiu")]
        caiu = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert caiu.json()["status"] == "enviado"
        assert "conexão caiu" in caiu.json()["mensagem"]

        # Situação 4 com a nota de OUTRO RPS (7) no lugar da 2: não é sucesso e nada é persistido.
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 7)]
        divergente = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert divergente.json()["status"] == "enviado"
        assert "retorno não corresponde ao pedido" in divergente.json()["mensagem"]
        assert divergente.json()["situacao_municipio"] == "4"
        assert all(i["status"] == "processing" for i in divergente.json()["itens"])
        assert await _documentos(sessao_db) == []

    async def test_lote_de_outro_tenant_nao_existe(self, cliente, prestador, transporte) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-isolado-aaaa")).json()["id"]
        outro = await criar_tenant(cliente)

        for chamada in (
            cliente.get(f"{ROTA}/{lote_id}", headers=cabecalho(outro)),
            cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(outro)),
        ):
            assert (await chamada).status_code == 404
        assert (
            await cliente.get(f"{ROTA}/{lote_id}", headers=cabecalho(prestador))
        ).status_code == 200
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

    async def test_consulta_do_lote_sem_registro_do_municipio(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-registro-aaaa")).json()["id"]
        await registrar_municipio(sessao_db, provedor="ginfes")

        resposta = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"
        await registrar_municipio(sessao_db)


class TestDesfechoAmbiguo:
    """Sem protocolo legível o município pode ter recebido o lote: perguntar por RPS, nunca reenviar."""

    async def _ambiguo(self, cliente, tenant, transporte, chave, falha):
        transporte.respostas["RecepcionarLoteRps"] = [falha]
        return await enviar_lote(cliente, tenant, chave)

    @pytest.mark.parametrize(
        "falha",
        [ErroTransporteAbrasf("conexão caiu"), b"<html>502</html>", recepcao_ok(numero_lote=9)],
        ids=["transporte", "ilegivel", "numero-de-lote-diferente"],
    )
    async def test_consulta_cada_rps_e_nao_reenvia(
        self, cliente, sessao_db, prestador, transporte, falha
    ) -> None:
        resposta = await self._ambiguo(cliente, prestador, transporte, "lote-ambiguo-aaaa", falha)

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == "ambiguo"
        assert corpo["protocolo"] is None
        assert corpo["mensagem"]
        assert transporte.operacoes() == [
            "RecepcionarLoteRps",
            "ConsultarNfsePorRps",
            "ConsultarNfsePorRps",
        ]
        for fatura in await _faturas(sessao_db, corpo["id"]):
            assert fatura.status is StatusFatura.PROCESSANDO
            evento = (await _eventos(sessao_db, fatura.id))[-1]
            assert evento.tipo == "timeout_ambiguo"
            assert evento.requisicao["rota"] == "abrasf_2_04"
            assert evento.requisicao["ambiente"] == "homologacao"

        # A mesma chave devolve o lote que existe: não há segundo envio.
        de_novo = await enviar_lote(cliente, prestador, "lote-ambiguo-aaaa")
        assert de_novo.status_code == 200
        assert transporte.operacoes().count("RecepcionarLoteRps") == 1

    async def test_o_municipio_ja_gerou_as_notas(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_ok(numero_nfse(2), rps=2),
        ]

        resposta = await self._ambiguo(
            cliente, prestador, transporte, "lote-achou-aaaa", ErroTransporteAbrasf("caiu")
        )

        corpo = resposta.json()
        assert corpo["status"] == "processado"
        assert corpo["mensagem"] is None
        assert [(i["status"], i["chave"]) for i in corpo["itens"]] == [
            ("authorized", chave_do_rps(1)),
            ("authorized", chave_do_rps(2)),
        ]
        assert [
            e.tipo for e in await _eventos(sessao_db, uuid.UUID(corpo["itens"][0]["invoice_id"]))
        ][-1] == "autorizada"

    async def test_nota_a_nota_ate_concluir_o_lote(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_sem_nota(),
        ]
        resposta = await self._ambiguo(
            cliente, prestador, transporte, "lote-parcial-aaaa", ErroTransporteAbrasf("caiu")
        )
        corpo = resposta.json()
        assert corpo["status"] == "ambiguo"
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "processing"]
        eventos_2 = await _eventos(sessao_db, uuid.UUID(corpo["itens"][1]["invoice_id"]))
        assert [e.tipo for e in eventos_2] == ["envio_iniciado", "timeout_ambiguo"]

        # Ainda sem a segunda nota: pergunta só por ela e segue ambíguo, sem novo evento.
        ainda = await cliente.post(f"{ROTA}/{corpo['id']}/consultar", headers=cabecalho(prestador))
        assert ainda.json()["status"] == "ambiguo"
        assert transporte.operacoes()[-1:] == ["ConsultarNfsePorRps"]
        assert transporte.operacoes().count("ConsultarNfsePorRps") == 3
        assert len(await _eventos(sessao_db, uuid.UUID(corpo["itens"][1]["invoice_id"]))) == 2

        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(2), rps=2)]
        final = await cliente.post(f"{ROTA}/{corpo['id']}/consultar", headers=cabecalho(prestador))
        assert final.json()["status"] == "processado"
        assert [i["chave"] for i in final.json()["itens"]] == [chave_do_rps(1), chave_do_rps(2)]
        assert "ConsultarLoteRps" not in transporte.operacoes(), (
            "sem protocolo, a consulta é por RPS"
        )

    async def test_a_reconciliacao_da_fatura_conclui_o_item_do_lote(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        corpo = (
            await self._ambiguo(
                cliente, prestador, transporte, "lote-reconcilia-aaaa", ErroTransporteAbrasf("caiu")
            )
        ).json()
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(1), rps=1)]

        concluida = await cliente.post(
            f"/v1/emissoes/{corpo['itens'][0]['invoice_id']}/reconciliar",
            headers=cabecalho(prestador),
        )

        assert concluida.status_code == 200, concluida.text
        assert concluida.json()["status"] == "authorized"
        assert concluida.json()["chave"] == chave_do_rps(1)


class TestExcecaoDoTransporte:
    """Exceção que não é `ErroTransporteAbrasf` não pode desfazer o lote: o município pode ter recebido."""

    async def test_excecao_no_envio_grava_o_lote_ambiguo_e_a_mesma_chave_nao_reenvia(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [RuntimeError("socket fechado no meio")]

        resposta = await enviar_lote(cliente, prestador, "lote-excecao-aaaa")

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == "ambiguo"
        assert "RuntimeError" in corpo["mensagem"] and "socket fechado" not in resposta.text
        assert transporte.operacoes() == ["RecepcionarLoteRps", *["ConsultarNfsePorRps"] * 2]
        lote = await _lote(sessao_db, corpo["id"])
        assert lote.status is StatusLoteMunicipal.AMBIGUO
        for fatura in await _faturas(sessao_db, corpo["id"]):
            assert (await _eventos(sessao_db, fatura.id))[-1].tipo == "timeout_ambiguo"

        de_novo = await enviar_lote(cliente, prestador, "lote-excecao-aaaa")
        assert de_novo.status_code == 200
        assert transporte.operacoes().count("RecepcionarLoteRps") == 1

    async def test_excecao_na_consulta_por_rps_deixa_o_lote_ambiguo(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [RuntimeError("tls")]

        corpo = (await enviar_lote(cliente, prestador, "lote-excecao-bbbb")).json()

        assert corpo["status"] == "ambiguo"
        assert [i["status"] for i in corpo["itens"]] == ["processing", "processing"]

    async def test_excecao_na_consulta_do_lote_mantem_o_lote_enviado(
        self, cliente, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-excecao-cccc")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [RuntimeError("tls")]

        resposta = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == "enviado"
        assert "RuntimeError" in resposta.json()["mensagem"]


class TestCrash:
    """A intenção é gravada e commitada ANTES da rede: crash antes/depois do commit e do envio (V7 §12)."""

    async def test_crash_antes_do_commit_nao_deixa_nada_e_a_mesma_chave_envia_normalmente(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        def cai(self, lote, *, sincrono):
            raise QuedaDoProcesso

        with monkeypatch.context() as m:
            m.setattr(DriverAbrasf204, "preparar_lote", cai)
            await derrubada(enviar_lote(cliente, prestador, "lote-crash-aaaa"))
        assert transporte.envios == []
        await _nada_gravado(sessao_db, prestador)

        refeita = await enviar_lote(cliente, prestador, "lote-crash-aaaa")
        assert refeita.status_code == 201 and refeita.json()["status"] == "enviado"

    async def test_crash_depois_do_commit_e_antes_da_resposta_a_consulta_fecha_o_lote(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [QuedaDoProcesso()]

        await derrubada(enviar_lote(cliente, prestador, "lote-crash-bbbb"))

        lote = (await sessao_db.execute(select(NfseLoteMunicipal))).scalar_one()
        lote_id = str(lote.id)
        assert lote.status is StatusLoteMunicipal.ENVIANDO and lote.protocolo is None
        assert "EnviarLoteRpsEnvio" in lote.xml_enviado and lote.numero_lote == 1
        for fatura in await _faturas(sessao_db, lote_id):
            assert fatura.status is StatusFatura.PROCESSANDO
            assert [e.tipo for e in await _eventos(sessao_db, fatura.id)] == ["envio_iniciado"]
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 3

        # A mesma chave devolve o lote em `enviando`: nunca reenvia.
        de_novo = await enviar_lote(cliente, prestador, "lote-crash-bbbb")
        assert (de_novo.status_code, de_novo.json()["status"]) == (200, "enviando")
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

        # A consulta pergunta por RPS (a prefeitura já gerou as notas) e fecha o lote.
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_ok(numero_nfse(2), rps=2),
        ]
        fechado = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))
        assert fechado.status_code == 200, fechado.text
        assert fechado.json()["status"] == "processado"
        assert [i["chave"] for i in fechado.json()["itens"]] == [chave_do_rps(1), chave_do_rps(2)]
        assert transporte.operacoes().count("RecepcionarLoteRps") == 1

    async def test_crash_com_a_prefeitura_sem_notas_deixa_o_lote_ambiguo_e_reconciliavel(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [QuedaDoProcesso()]
        await derrubada(enviar_lote(cliente, prestador, "lote-crash-cccc"))
        lote_id = str((await sessao_db.execute(select(NfseLoteMunicipal.id))).scalar_one())

        ainda = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert ainda.json()["status"] == "ambiguo"
        assert "interrompido" in ainda.json()["mensagem"]
        for fatura in await _faturas(sessao_db, lote_id):
            tipos = [e.tipo for e in await _eventos(sessao_db, fatura.id)]
            assert tipos == ["envio_iniciado", "timeout_ambiguo"]
        # E a reconciliação da própria fatura (que só conhecia o `envio_iniciado`) também fecha.
        primeira = (await _faturas(sessao_db, lote_id))[0]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(1), rps=1)]
        concluida = await cliente.post(
            f"/v1/emissoes/{primeira.id}/reconciliar", headers=cabecalho(prestador)
        )
        assert concluida.json()["status"] == "authorized"

    async def test_crash_depois_do_envio_e_antes_de_registrar_o_protocolo(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        from app.nfse import lote_municipal as servico

        original = servico._registrar_evento

        async def cai_ao_gravar_o_protocolo(sessao, fatura, tipo, **campos):
            if tipo == "lote_recepcionado":
                raise QuedaDoProcesso
            return await original(sessao, fatura, tipo, **campos)

        monkeypatch.setattr(servico, "_registrar_evento", cai_ao_gravar_o_protocolo)
        await derrubada(enviar_lote(cliente, prestador, "lote-crash-dddd"))

        lote = (await sessao_db.execute(select(NfseLoteMunicipal))).scalar_one()
        assert lote.status is StatusLoteMunicipal.ENVIANDO and lote.protocolo is None
        de_novo = await enviar_lote(cliente, prestador, "lote-crash-dddd")
        assert (de_novo.status_code, de_novo.json()["status"]) == (200, "enviando")
        assert transporte.operacoes() == ["RecepcionarLoteRps"], (
            "o município recebeu; nada é reenviado"
        )


class TestEscopoDoLote:
    async def test_o_lote_so_junta_faturas_que_ele_mesmo_cria_do_prestador_da_configuracao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """Não há como indicar fatura existente (nem de outra empresa do tenant): o item não aceita `invoice_id`."""
        alheia = await cliente.post(
            ROTA,
            json={"itens": [{"valor": "10.00", "descricao": "x", "invoice_id": str(uuid.uuid4())}]},
            headers={**cabecalho(prestador), "Idempotency-Key": "lote-escopo-aaaa"},
        )
        assert alheia.status_code == 422
        assert transporte.envios == []

        corpo = (await enviar_lote(cliente, prestador, "lote-escopo-bbbb", itens=3)).json()
        lote = await _lote(sessao_db, corpo["id"])
        dados = dados_do_envio(transporte.envios[0]["corpo"], Operacao.RECEPCIONAR_LOTE_RPS)
        prestadores = {
            p.text
            for p in dados.iterfind(
                f".//{N}InfDeclaracaoPrestacaoServico/{N}Prestador/{N}CpfCnpj/{N}Cnpj"
            )
        }
        assert prestadores == {CNPJ_PRESTADOR} == {lote.prestador["cnpj"]}
        assert {f.tenant_id for f in await _faturas(sessao_db, corpo["id"])} == {lote.tenant_id}

    async def test_consultas_simultaneas_do_mesmo_lote_gravam_as_notas_uma_so_vez(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """As duas consultas se encontram na rede por uma barreira, não por um `sleep`: numa máquina carregada a
        segunda podia chegar depois de a primeira gravar e nem perguntar ao município."""
        lote_id = (await enviar_lote(cliente, prestador, "lote-conc-aaaa")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
        transporte.segurar("ConsultarLoteRps", asyncio.Barrier(2).wait)

        primeira, segunda = await asyncio.gather(
            cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador)),
            cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador)),
        )

        assert (primeira.status_code, segunda.status_code) == (200, 200)
        # Trava não atravessa a rede: as duas perguntam ao município, mas só a primeira a travar o lote depois
        # da resposta grava; a segunda acha o lote já `processado` e devolve o que está gravado.
        assert transporte.operacoes().count("ConsultarLoteRps") == 2
        assert primeira.json()["status"] == segunda.json()["status"] == "processado"
        assert len(await _documentos(sessao_db)) == 2
        for fatura in await _faturas(sessao_db, lote_id):
            tipos = [e.tipo for e in await _eventos(sessao_db, fatura.id)]
            assert tipos.count("autorizada") == 1


class TestDetalhe:
    async def test_detalhe_nao_transmite(self, cliente, prestador, transporte) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-detalhe-aaaa")).json()["id"]

        resposta = await cliente.get(f"{ROTA}/{lote_id}", headers=cabecalho(prestador))

        assert resposta.status_code == 200
        assert resposta.json()["protocolo"] == PROTOCOLO
        assert resposta.json()["ja_existia"] is False
        assert transporte.operacoes() == ["RecepcionarLoteRps"]

    async def test_lote_inexistente(self, cliente, prestador, transporte) -> None:
        resposta = await cliente.get(f"{ROTA}/{uuid.uuid4()}", headers=cabecalho(prestador))
        assert resposta.status_code == 404


async def _no_meio_do_envio(transporte, operacao: str, acao) -> None:
    """Roda `acao` enquanto a chamada `operacao` está na rede: a resposta dela chega depois."""
    original = transporte.enviar

    async def enviar(**kwargs):
        if kwargs["acao_soap"].rsplit("/", 1)[1] == operacao:
            await acao()
        return await original(**kwargs)

    transporte.enviar = enviar


async def _lote_da_chave(sessao, chave: str) -> NfseLoteMunicipal:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(NfseLoteMunicipal).where(NfseLoteMunicipal.idempotency_key == chave)
        )
    ).scalar_one()


class TestRespostaAtrasada:
    """A resposta do envio chega depois de outra requisição já ter concluído o lote ou um item.

    Quem grava o desfecho relê o lote e as faturas com trava depois da rede; nada concluído é sobrescrito.
    """

    async def _reconciliar_o_primeiro_item(self, cliente, sessao_db, prestador, transporte, chave):
        async def reconciliar() -> None:
            lote = await _lote_da_chave(sessao_db, chave)
            transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(numero_nfse(1), rps=1)]
            feita = await cliente.post(
                f"/v1/emissoes/{lote.itens[0]['invoice_id']}/reconciliar",
                headers=cabecalho(prestador),
            )
            assert feita.status_code == 200, feita.text

        await _no_meio_do_envio(transporte, "RecepcionarLoteRpsSincrono", reconciliar)

    async def test_recusa_atrasada_nao_desfaz_o_item_ja_autorizado(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-atraso-recusa"
        await self._reconciliar_o_primeiro_item(cliente, sessao_db, prestador, transporte, chave)
        transporte.respostas["RecepcionarLoteRpsSincrono"] = [lote_sincrono_recusado((2, "E50"))]

        corpo = (await enviar_lote(cliente, prestador, chave, sincrono=True)).json()

        assert [i["status"] for i in corpo["itens"]] == ["authorized", "rejected"]
        assert corpo["itens"][0]["chave"] == chave_do_rps(1)
        assert corpo["itens"][0]["erro"] is None
        assert len(await _documentos(sessao_db)) == 1

    async def test_sucesso_atrasado_nao_grava_segundo_documento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-atraso-sucesso"
        await self._reconciliar_o_primeiro_item(cliente, sessao_db, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave, sincrono=True)).json()

        assert corpo["status"] == "processado"
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "authorized"]
        assert sorted(d.numero for d in await _documentos(sessao_db)) == [
            numero_nfse(1),
            numero_nfse(2),
        ]
        for fatura in await _faturas(sessao_db, corpo["id"]):
            tipos = [e.tipo for e in await _eventos(sessao_db, fatura.id)]
            assert tipos.count("autorizada") == 1

    async def test_protocolo_atrasado_nao_reabre_o_lote_que_a_consulta_fechou(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-atraso-protocolo"

        async def consultar() -> None:
            lote = await _lote_da_chave(sessao_db, chave)
            transporte.respostas["ConsultarNfsePorRps"] = [
                consulta_ok(numero_nfse(1), rps=1),
                consulta_ok(numero_nfse(2), rps=2),
            ]
            feita = await cliente.post(f"{ROTA}/{lote.id}/consultar", headers=cabecalho(prestador))
            assert feita.json()["status"] == "processado", feita.text

        await _no_meio_do_envio(transporte, "RecepcionarLoteRps", consultar)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert corpo["status"] == "processado"
        assert corpo["protocolo"] is None
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "authorized"]
        for fatura in await _faturas(sessao_db, corpo["id"]):
            tipos = [e.tipo for e in await _eventos(sessao_db, fatura.id)]
            assert "lote_recepcionado" not in tipos


class TestRespostaDefinitivaDepoisDaConsulta:
    """O POST idempotente repetido devolve o lote em `enviando` enquanto o envio está na rede; o cliente consulta, a
    consulta por RPS não acha nota e o lote vira `ambiguo`. A resposta do envio que chega depois:

    - definitiva (protocolo, notas do síncrono, recusa) resolve o lote, só nos itens ainda pendentes;
    - ambígua não mexe no lote que já saiu de `enviando`.

    A ordem é imposta pela rede segurada (`TransporteMunicipal.segurar`): o envio só responde depois da consulta.
    """

    async def _consultar_durante_o_envio(
        self, cliente, prestador, transporte, chave: str, *, sincrono: bool = False
    ) -> None:
        async def repetir_e_consultar() -> None:
            repetido = await enviar_lote(cliente, prestador, chave, sincrono=sincrono)
            assert (repetido.status_code, repetido.json()["status"]) == (200, "enviando")
            consulta = await cliente.post(
                f"{ROTA}/{repetido.json()['id']}/consultar", headers=cabecalho(prestador)
            )
            assert consulta.json()["status"] == "ambiguo", consulta.text

        operacao = "RecepcionarLoteRpsSincrono" if sincrono else "RecepcionarLoteRps"
        transporte.segurar(operacao, repetir_e_consultar)

    async def _tipos(self, sessao_db, lote_id: str) -> list[list[str]]:
        return [
            [e.tipo for e in await _eventos(sessao_db, fatura.id)]
            for fatura in await _faturas(sessao_db, lote_id)
        ]

    async def test_protocolo_atrasado_resolve_o_lote_ambiguo(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-protocolo"
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert (corpo["status"], corpo["protocolo"], corpo["mensagem"]) == (
            "enviado",
            PROTOCOLO,
            None,
        )
        assert (
            await self._tipos(sessao_db, corpo["id"])
            == [["envio_iniciado", "timeout_ambiguo", "lote_recepcionado"]] * 2
        )
        # O protocolo leva o lote até o fim pela consulta normal.
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
        fim = await cliente.post(f"{ROTA}/{corpo['id']}/consultar", headers=cabecalho(prestador))
        assert fim.json()["status"] == "processado", fim.text
        assert len(await _documentos(sessao_db)) == 2

    async def test_protocolo_atrasado_nao_toca_a_nota_que_a_consulta_autorizou(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-protocolo-parcial"
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_sem_nota(),
        ]
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert (corpo["status"], corpo["protocolo"]) == ("enviado", PROTOCOLO)
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "processing"]
        autorizada, pendente = await self._tipos(sessao_db, corpo["id"])
        assert "lote_recepcionado" not in autorizada
        assert pendente == ["envio_iniciado", "timeout_ambiguo", "lote_recepcionado"]
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
        fim = await cliente.post(f"{ROTA}/{corpo['id']}/consultar", headers=cabecalho(prestador))
        assert fim.json()["status"] == "processado", fim.text
        assert sorted(d.numero for d in await _documentos(sessao_db)) == [
            numero_nfse(1),
            numero_nfse(2),
        ]

    async def test_notas_do_sincrono_atrasadas_resolvem_o_lote_ambiguo(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-sincrono"
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave, sincrono=True)

        corpo = (await enviar_lote(cliente, prestador, chave, sincrono=True)).json()

        assert (corpo["status"], corpo["mensagem"]) == ("processado", None)
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "authorized"]
        assert len(await _documentos(sessao_db)) == 2
        for tipos in await self._tipos(sessao_db, corpo["id"]):
            assert tipos[:2] == ["envio_iniciado", "timeout_ambiguo"]
            assert tipos.count("autorizada") == 1

    async def test_recusa_atrasada_rejeita_os_itens_pendentes(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-recusa"
        transporte.respostas["RecepcionarLoteRps"] = [recepcao_recusada("E10")]
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert corpo["status"] == "rejeitado"
        assert "E10" in corpo["mensagem"]
        assert [i["status"] for i in corpo["itens"]] == ["rejected", "rejected"]
        assert all("E10" in i["erro"] for i in corpo["itens"])
        assert (
            await self._tipos(sessao_db, corpo["id"])
            == [["envio_iniciado", "timeout_ambiguo", "rejeitada"]] * 2
        )

    async def test_resposta_ambigua_atrasada_nao_mexe_no_lote(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-ambigua"
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("conexão caiu")]
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert corpo["status"] == "ambiguo"
        assert corpo["mensagem"] == lote_municipal.MENSAGEM_ENVIO_INTERROMPIDO
        assert [i["status"] for i in corpo["itens"]] == ["processing", "processing"]
        assert (
            await self._tipos(sessao_db, corpo["id"]) == [["envio_iniciado", "timeout_ambiguo"]] * 2
        )

    async def test_recusa_atrasada_nao_rejeita_a_nota_que_a_consulta_autorizou(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        chave = "lote-def-recusa-parcial"
        transporte.respostas["RecepcionarLoteRps"] = [recepcao_recusada("E10")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_sem_nota(),
        ]
        await self._consultar_durante_o_envio(cliente, prestador, transporte, chave)

        corpo = (await enviar_lote(cliente, prestador, chave)).json()

        assert corpo["status"] == "rejeitado"
        assert [i["status"] for i in corpo["itens"]] == ["authorized", "rejected"]
        assert corpo["itens"][0]["chave"] == chave_do_rps(1)
        assert corpo["itens"][0]["erro"] is None
        assert len(await _documentos(sessao_db)) == 1
        autorizada, rejeitada = await self._tipos(sessao_db, corpo["id"])
        assert "rejeitada" not in autorizada and autorizada.count("autorizada") == 1
        assert rejeitada == ["envio_iniciado", "timeout_ambiguo", "rejeitada"]


class TestNotaCancelada:
    """Nota que o município devolve já cancelada não é autorização: a fatura fica `cancelled`."""

    async def test_consulta_por_rps_que_acha_a_nota_cancelada(
        self, cliente, sessao_db, prestador, transporte, avisos
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1, cancelada=True),
            consulta_ok(numero_nfse(2), rps=2),
        ]

        corpo = (await enviar_lote(cliente, prestador, "lote-cancelada-aaaa")).json()

        assert [(i["status"], i["chave"]) for i in corpo["itens"]] == [
            ("cancelled", chave_do_rps(1)),
            ("authorized", chave_do_rps(2)),
        ]
        primeira = uuid.UUID(corpo["itens"][0]["invoice_id"])
        tipos = [e.tipo for e in await _eventos(sessao_db, primeira)]
        assert "autorizada" not in tipos
        assert tipos[-1] == "cancelada_no_municipio"
        documento = next(d for d in await _documentos(sessao_db) if d.invoice_id == primeira)
        assert documento.cancelado_em is not None
        assert [t for t, fatura in avisos if fatura == str(primeira)] == ["nfse.cancelada"]

    async def test_reconciliacao_do_item_que_acha_a_nota_cancelada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        corpo = (await enviar_lote(cliente, prestador, "lote-cancelada-bbbb")).json()
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1, cancelada=True)
        ]

        feita = await cliente.post(
            f"/v1/emissoes/{corpo['itens'][0]['invoice_id']}/reconciliar",
            headers=cabecalho(prestador),
        )

        assert feita.status_code == 200, feita.text
        assert feita.json()["status"] == "cancelled"


class TestTravaNaoAtravessaARede:
    """Nenhuma trava do lote fica aberta enquanto o município responde (`app/db/documento_travado.py`)."""

    def _sonda(self, sessao, chave: str):
        async def sonda() -> list[bool]:
            lote = await _lote_da_chave(sessao, chave)
            lote_id, faturas = lote.id, [uuid.UUID(item["invoice_id"]) for item in lote.itens]
            return [await travada(sessao, NfseLoteMunicipal, lote_id)] + [
                await travada(sessao, Invoice, fatura) for fatura in faturas
            ]

        return sonda

    async def test_envio_ambiguo_consulta_cada_rps_sem_trava(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        achados = sondar_travas(
            transporte, "ConsultarNfsePorRps", self._sonda(sessao_db, "lote-trava-aaaa")
        )

        corpo = (await enviar_lote(cliente, prestador, "lote-trava-aaaa")).json()

        assert corpo["status"] == "ambiguo"
        assert achados == [[False, False, False]] * 2

    async def test_consulta_do_lote_sem_trava(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "lote-trava-bbbb")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
        achados = sondar_travas(
            transporte, "ConsultarLoteRps", self._sonda(sessao_db, "lote-trava-bbbb")
        )

        final = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert final.json()["status"] == "processado"
        assert achados == [[False, False, False]]

    async def test_consulta_por_rps_do_lote_ambiguo_sem_trava(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        lote_id = (await enviar_lote(cliente, prestador, "lote-trava-cccc")).json()["id"]
        transporte.respostas["ConsultarNfsePorRps"] = [
            consulta_ok(numero_nfse(1), rps=1),
            consulta_ok(numero_nfse(2), rps=2),
        ]
        achados = sondar_travas(
            transporte, "ConsultarNfsePorRps", self._sonda(sessao_db, "lote-trava-cccc")
        )

        final = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert final.json()["status"] == "processado"
        assert achados == [[False, False, False]] * 2


class TestConsultaQueChegaDepois:
    async def test_o_que_outra_consulta_gravou_enquanto_o_municipio_respondia_prevalece(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """A consulta relê o lote com trava depois da rede: se outra já o concluiu, não o reabre."""
        lote_id = (await enviar_lote(cliente, prestador, "lote-depois-aaaa")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
        original = transporte.enviar
        primeira_vez = [True]

        async def enviar(**kwargs):
            if kwargs["acao_soap"].endswith("/ConsultarLoteRps") and primeira_vez.pop():
                # Outra consulta, inteira, enquanto esta espera: o município diz "processado com erro".
                transporte.respostas["ConsultarLoteRps"] = [
                    lote_com_erro((1, "E50")),
                    lote_processado(1, 2),
                ]
                primeira_vez.append(False)
                outra = await cliente.post(
                    f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador)
                )
                assert outra.json()["status"] == "rejeitado", outra.text
            return await original(**kwargs)

        transporte.enviar = enviar

        atrasada = await cliente.post(f"{ROTA}/{lote_id}/consultar", headers=cabecalho(prestador))

        assert atrasada.json()["status"] == "rejeitado"
        assert [i["status"] for i in atrasada.json()["itens"]] == ["rejected", "rejected"]
        assert await _documentos(sessao_db) == []
