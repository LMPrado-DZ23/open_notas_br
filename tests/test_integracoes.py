"""Testes dos conectores DZ23 e Brizu.

O ponto crítico é idempotência entre sistemas: o parceiro reenvia o mesmo evento
(webhook repetido, retry de rede). Isso não pode gerar segunda nota — e não pode
devolver erro 500, porque o parceiro vai continuar tentando.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from app.certificates.service import ErroDeCertificadoDeTenant
from app.core.config import Settings, get_settings
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.integrations.base import ErroDeIntegracao, para_decimal
from app.integrations.brizu.conector import ConectorBrizu
from app.integrations.dz23.conector import ConectorDz23
from app.nfse import servico
from app.nfse.adapter import SefinMockAdapter
from app.nfse.emissao_municipal import ROTA_ABRASF
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import select, update

from tests.test_fase2_certificado import SENHA, gerar_pfx


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "parceiro-tenant", "nome": "Parceiro LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


PEDIDO = {
    "evento_id": "venda-sem-cert-1",
    "valor": 150.5,
    "descricao": "Corte + barba",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "cliente": {"nome": "Ana Silva", "documento": "11144477735"},
    "pedido_id": "PED-99",
}


def cabecalho(tenant: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": tenant["api_key"]}


@pytest.fixture
async def pronto(cliente, tenant, app_teste) -> dict[str, Any]:
    """Tenant com config fiscal e certificado, emitindo com dublê."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": True,
            "regime_tributario": 1,
            "municipio_ibge": "3550308",
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=cabecalho(tenant),
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho(tenant),
    )
    yield tenant
    app_teste.dependency_overrides.clear()


class TestConectorDz23:
    def test_payload_completo(self) -> None:
        pedido = ConectorDz23().interpretar(
            {
                "evento_id": "venda-900",
                "valor": 150.5,
                "descricao": "Corte + barba",
                "competencia": "2026-11",
                "data_competencia": "2026-11-28",
                "cliente": {
                    "nome": "Ana Silva",
                    "documento": "11144477735",
                    "email": "ana@exemplo.test",
                },
                "pedido_id": "PED-77",
            }
        )
        assert pedido.parceiro == "dz23"
        assert pedido.idempotency_key == "dz23:venda-900"
        assert pedido.valor == para_decimal(150.5, "valor")
        assert pedido.tomador_nome == "Ana Silva"
        assert pedido.referencia_externa == "PED-77"

    def test_sem_evento_id(self) -> None:
        with pytest.raises(ErroDeIntegracao, match="evento_id"):
            ConectorDz23().interpretar({"valor": 10, "descricao": "x"})

    def test_sem_valor(self) -> None:
        with pytest.raises(ErroDeIntegracao, match="valor"):
            ConectorDz23().interpretar({"evento_id": "e1", "descricao": "x"})

    def test_valor_zero(self) -> None:
        with pytest.raises(ErroDeIntegracao, match="maior que zero"):
            ConectorDz23().interpretar({"evento_id": "e1", "valor": 0, "descricao": "x"})

    def test_cliente_nao_objeto(self) -> None:
        with pytest.raises(ErroDeIntegracao, match="cliente"):
            ConectorDz23().interpretar(
                {"evento_id": "e1", "valor": 10, "descricao": "x", "cliente": "Ana"}
            )

    def test_valor_em_texto_brasileiro(self) -> None:
        pedido = ConectorDz23().interpretar(
            {"evento_id": "e2", "valor": "R$ 1.234,56", "descricao": "x"}
        )
        assert str(pedido.valor) == "1234.56"

    def test_sem_cliente_ainda_e_valido(self) -> None:
        pedido = ConectorDz23().interpretar(
            {"evento_id": "e3", "valor": 10, "descricao": "serviço"}
        )
        assert pedido.tomador_nome is None


class TestConectorBrizu:
    def test_usa_servico_como_descricao(self) -> None:
        pedido = ConectorBrizu().interpretar(
            {"evento_id": "ag-1", "valor": 90, "servico": "Corte feminino"}
        )
        assert pedido.descricao == "Corte feminino"
        assert pedido.idempotency_key == "brizu:ag-1"

    def test_exige_servico(self) -> None:
        with pytest.raises(ErroDeIntegracao, match="servico"):
            ConectorBrizu().interpretar({"evento_id": "ag-2", "valor": 90})

    def test_prefixo_diferente_do_dz23(self) -> None:
        dz = ConectorDz23().interpretar({"evento_id": "X1", "valor": 10, "descricao": "a"})
        bz = ConectorBrizu().interpretar({"evento_id": "X1", "valor": 10, "servico": "a"})
        assert dz.idempotency_key != bz.idempotency_key, (
            "mesmo id em parceiros diferentes não pode colidir"
        )


class TestEndpointDz23:
    async def test_emite_na_primeira_chamada(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/integracoes/dz23/vendas",
            json={
                "evento_id": "dz-e2e-1",
                "valor": 100.00,
                "descricao": "Serviço",
                "cliente": {"nome": "Cliente DZ"},
            },
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["ja_existia"] is False
        assert len(corpo["chave"]) == 50

    @pytest.mark.parametrize("chave", ["conteudo_v2", "dps"])
    async def test_chave_do_contrato_v2_no_evento_e_recusada(
        self, cliente, pronto, sessao_db, chave
    ) -> None:
        """O corpo do parceiro entra no `payload` da fatura: a chave em que o v2 guarda o pedido não pode vir dele."""
        resposta = await cliente.post(
            "/v1/integracoes/dz23/vendas",
            json={"evento_id": f"dz-reservada-{chave}", "valor": 10.0, "descricao": "x", chave: {}},
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 422, resposta.text
        assert chave in resposta.text and "reservado" in resposta.text
        assert (await sessao_db.scalars(select(Invoice))).all() == []

    def test_as_chaves_reservadas_sao_as_do_contrato(self) -> None:
        from app.contrato_v2 import nfse_municipal
        from app.nfse import pedido_v2, servico

        assert {pedido_v2.CHAVE, nfse_municipal.CHAVE} == servico.CHAVES_DO_CONTRATO_V2

    async def test_reenvio_devolve_200(self, cliente, pronto) -> None:
        payload = {"evento_id": "dz-e2e-2", "valor": 50.00, "descricao": "Serviço"}
        primeira = await cliente.post(
            "/v1/integracoes/dz23/vendas", json=payload, headers=cabecalho(pronto)
        )
        segunda = await cliente.post(
            "/v1/integracoes/dz23/vendas", json=payload, headers=cabecalho(pronto)
        )
        assert primeira.status_code == 201
        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["invoice_id"] == primeira.json()["invoice_id"]

    async def test_payload_invalido_422(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/integracoes/dz23/vendas",
            json={"valor": 10},
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 422
        assert "evento_id" in str(resposta.json()["detail"])


@pytest.mark.parametrize("rota", ["brizu/atendimentos", "dz23/vendas"])
class TestValorEmCentavos:
    @pytest.mark.parametrize("valor", [0.001, "0,0049", -0.001])
    async def test_que_arredonda_para_zero_e_recusado_sem_gravar(
        self, cliente, pronto, sessao_db, rota, valor
    ) -> None:
        resposta = await _atender(cliente, pronto, "meio-centavo", rota, valor=valor)
        assert resposta.status_code == 422, resposta.text
        assert "maior que zero" in resposta.text
        assert (await sessao_db.scalars(select(Invoice.id))).all() == []

    async def test_com_mais_casas_sai_arredondado_e_repete_sem_conflito(
        self, cliente, pronto, sessao_db, rota
    ) -> None:
        primeira = await _atender(cliente, pronto, "tres-casas", rota, valor=10.005)
        segunda = await _atender(cliente, pronto, "tres-casas", rota, valor=10.005)
        assert (primeira.status_code, segunda.status_code) == (201, 200), primeira.text
        nota = await sessao_db.get(Invoice, uuid.UUID(primeira.json()["invoice_id"]))
        assert str(nota.valor_servico) == "10.01"


class TestEndpointBrizu:
    async def test_emite_com_servico(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/integracoes/brizu/atendimentos",
            json={
                "evento_id": "bz-e2e-1",
                "valor": 90.00,
                "servico": "Escova",
                "agendamento_id": "AG-9",
            },
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["parceiro"] == "brizu"

    async def test_reenvio_idempotente(self, cliente, pronto) -> None:
        payload = {"evento_id": "bz-e2e-2", "valor": 30.00, "servico": "Corte"}
        await cliente.post(
            "/v1/integracoes/brizu/atendimentos", json=payload, headers=cabecalho(pronto)
        )
        segunda = await cliente.post(
            "/v1/integracoes/brizu/atendimentos", json=payload, headers=cabecalho(pronto)
        )
        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True


def _duble(monkeypatch, **opcoes) -> SefinMockAdapter:
    duble = SefinMockAdapter(**opcoes)
    monkeypatch.setattr("app.nfse.factory.SefinMockAdapter", lambda *_a, **_k: duble)
    return duble


def _envios(duble: SefinMockAdapter) -> int:
    return [nome for nome, _ in duble.chamadas].count("emitir")


async def _atender(cliente, pronto, evento: str, rota: str = "brizu/atendimentos", **campos):
    corpo = {"evento_id": evento, "valor": 40.0, "servico": "Corte", "descricao": "Corte", **campos}
    return await cliente.post(f"/v1/integracoes/{rota}", json=corpo, headers=cabecalho(pronto))


async def _fatura(sessao_db, evento: str, parceiro: str = "brizu") -> Invoice:
    consulta = select(Invoice).where(Invoice.idempotency_key == f"{parceiro}:{evento}")
    return (await sessao_db.scalars(consulta.execution_options(populate_existing=True))).one()


async def _vencer_a_reserva(sessao_db) -> None:
    await sessao_db.execute(
        update(InvoiceEvent).values(created_at=InvoiceEvent.created_at - timedelta(minutes=11))
    )
    await sessao_db.commit()


class TestDesfechoDesconhecido:
    """Queda depois do envio: 504 com o `invoice_id`, e o mesmo evento nunca emite outra nota."""

    @pytest.mark.parametrize(
        ("rota", "parceiro"), [("brizu/atendimentos", "brizu"), ("dz23/vendas", "dz23")]
    )
    async def test_504_com_o_invoice_id(
        self, cliente, pronto, monkeypatch, sessao_db, rota, parceiro
    ) -> None:
        _duble(monkeypatch, falhar_timeout=True)
        resposta = await _atender(cliente, pronto, "queda-1", rota)

        assert resposta.status_code == 504, resposta.text
        corpo = resposta.json()
        fatura = await _fatura(sessao_db, "queda-1", parceiro)
        assert corpo["codigo"] == "AUTORIZADOR_TIMEOUT" and corpo["motivo"] == "ambiguo"
        assert corpo["invoice_id"] == str(fatura.id) and corpo["pode_ter_sido_processada"] is True
        assert f"/v1/emissoes/{fatura.id}/reconciliar" in corpo["proxima_acao"]
        assert fatura.status is StatusFatura.PROCESSANDO

    async def test_reenvio_concilia_sem_transmitir_de_novo(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        duble = _duble(monkeypatch)
        emitir, consultar = duble.emitir, duble.consultar_dps

        def emitir_e_cair(dps: bytes):
            emitir(dps)
            raise ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")

        def sem_consulta(_id: str):
            raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora")

        monkeypatch.setattr(duble, "emitir", emitir_e_cair)
        monkeypatch.setattr(duble, "consultar_dps", sem_consulta)
        assert (await _atender(cliente, pronto, "queda-2")).status_code == 504

        # Ainda sem consulta: continua desconhecido, sem novo envio.
        repetida = await _atender(cliente, pronto, "queda-2")
        assert repetida.status_code == 504, repetida.text
        assert "nada foi reenviado" in repetida.json()["detail"]

        monkeypatch.setattr(duble, "consultar_dps", consultar)
        conciliada = await _atender(cliente, pronto, "queda-2")
        assert conciliada.status_code == 200, conciliada.text
        assert conciliada.json()["ja_existia"] is True and conciliada.json()["chave"]
        assert conciliada.json()["status"] == "authorized"
        assert _envios(duble) == 1

    async def test_reserva_vencida_reenvia_o_mesmo_documento(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        duble = _duble(monkeypatch, falhar_timeout=True)
        assert (await _atender(cliente, pronto, "queda-3")).status_code == 504
        await _vencer_a_reserva(sessao_db)
        duble.falhar_timeout = False

        resposta = await _atender(cliente, pronto, "queda-3")

        assert resposta.status_code == 200, resposta.text
        enviados = [dps for nome, dps in duble.chamadas if nome == "emitir"]
        assert len(enviados) == 2 and enviados[0] == enviados[1]

    async def test_concluida_por_outra_durante_a_conciliacao(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        _duble(monkeypatch, falhar_timeout=True)
        assert (await _atender(cliente, pronto, "queda-4")).status_code == 504
        real = servico.reconciliar_emissao

        async def outra_concluiu(db, **kwargs):
            await db.execute(update(Invoice).values(status=StatusFatura.ERRO, erro="sem nota"))
            await db.commit()
            return await real(db, **kwargs)

        monkeypatch.setattr(servico, "reconciliar_emissao", outra_concluiu)
        resposta = await _atender(cliente, pronto, "queda-4")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["mensagem"] == "sem nota" and resposta.json()["invoice_id"]

    async def test_recusa_certa_e_422_com_invoice_id(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        _duble(monkeypatch, falhar_emissao=ErroSefin(TipoErroFiscal.REJEICAO, "recusada"))
        resposta = await _atender(cliente, pronto, "recusa-1")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["mensagem"] == "recusada"
        assert resposta.json()["invoice_id"] == str((await _fatura(sessao_db, "recusa-1")).id)

    async def test_eventos_simultaneos_transmitem_uma_vez(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        duble = _duble(monkeypatch)
        emitir = duble.emitir

        def devagar(dps: bytes):
            time.sleep(0.5)  # roda em thread: dá tempo de os outros chegarem com o envio em voo
            return emitir(dps)

        monkeypatch.setattr(duble, "emitir", devagar)
        respostas = await asyncio.gather(*[_atender(cliente, pronto, "junto-1") for _ in range(4)])

        codigos = sorted(r.status_code for r in respostas)
        assert codigos.count(201) == 1 and set(codigos) <= {200, 201, 409}, codigos
        assert _envios(duble) == 1
        assert (await _fatura(sessao_db, "junto-1")).status is StatusFatura.AUTORIZADA


class TestRecusaLocal:
    """O que falta no cadastro volta como recusa certa: nada gravado, e sem `invoice_id`."""

    @pytest.mark.parametrize(
        ("erro", "motivo"),
        [
            (servico.ConfiguracaoFiscalAusente, "tenant_sem_pre_requisito"),
            (ErroDeCertificadoDeTenant, "certificado_invalido"),
            (servico.ErroDeEmissao, "pedido_recusado"),
        ],
    )
    async def test_motivo_e_nada_gravado(
        self, cliente, pronto, monkeypatch, sessao_db, erro, motivo
    ) -> None:
        async def recusar(*_a: Any, **_k: Any) -> Any:
            raise erro("falta no cadastro")

        monkeypatch.setattr(servico, "emitir", recusar)

        resposta = await _atender(cliente, pronto, "falta-1")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["motivo"] == motivo and "invoice_id" not in resposta.json()
        assert (await sessao_db.scalars(select(Invoice))).all() == []


class TestProducao:
    """As mesmas travas de `/v1/emissoes`: sem as duas nada sai, e o evento sem `ambiente` nunca vai à produção."""

    async def _preparar(self, cliente, pronto, sessao_db, *, modelos, escopos) -> None:
        resposta = await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "3550308",
                "regime_inicio": "2020-01-01",
                "uf": "SP",
                "ambiente": "producao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "1",
            },
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 200, resposta.text
        await sessao_db.execute(
            update(Tenant).values(producao_modelos=modelos, api_key_escopos=escopos)
        )
        await sessao_db.commit()

    @pytest.mark.parametrize(
        ("modelos", "escopos", "codigo"),
        [
            ([], ["emissao", "producao"], "AMBIENTE_PRODUCAO_NAO_HABILITADO"),
            (["nfse-municipal"], ["emissao", "producao"], "AMBIENTE_PRODUCAO_NAO_HABILITADO"),
            (["nfse-nacional"], ["emissao"], "ESCOPO_INSUFICIENTE"),
            (["nfse-nacional"], None, "ESCOPO_INSUFICIENTE"),
        ],
    )
    @pytest.mark.parametrize("rota", ["brizu/atendimentos", "dz23/vendas"])
    async def test_sem_as_travas_nada_sai(
        self, cliente, pronto, monkeypatch, sessao_db, modelos, escopos, codigo, rota
    ) -> None:
        duble = _duble(monkeypatch)
        await self._preparar(cliente, pronto, sessao_db, modelos=modelos, escopos=escopos)

        resposta = await _atender(cliente, pronto, "prod-1", rota, ambiente="producao")

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == codigo
        assert duble.chamadas == []
        assert (await sessao_db.scalars(select(Invoice))).all() == []

    @pytest.mark.parametrize("pedido", [{}, {"ambiente": ""}, {"ambiente": "homologacao"}])
    async def test_evento_de_teste_nunca_sai_em_producao(
        self, cliente, pronto, monkeypatch, sessao_db, pedido
    ) -> None:
        """Mesmo com tudo habilitado e cadastro de produção."""
        ambientes = []
        monkeypatch.setattr(
            "app.nfse.factory.SefinMockAdapter",
            lambda ambiente, **_k: ambientes.append(ambiente) or SefinMockAdapter(ambiente),
        )
        await self._preparar(
            cliente, pronto, sessao_db, modelos=["nfse-nacional"], escopos=["emissao", "producao"]
        )

        resposta = await _atender(cliente, pronto, "teste-1", **pedido)

        assert resposta.status_code == 201, resposta.text
        fatura = await _fatura(sessao_db, "teste-1")
        assert fatura.ambiente is AmbienteFiscal.HOMOLOGACAO
        assert ambientes == [AmbienteFiscal.HOMOLOGACAO]
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        assert documento.ambiente is AmbienteFiscal.HOMOLOGACAO

    async def test_habilitada_emite_em_producao_e_nao_muda_de_ambiente(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        await self._preparar(
            cliente, pronto, sessao_db, modelos=["nfse-nacional"], escopos=["emissao", "producao"]
        )

        resposta = await _atender(cliente, pronto, "prod-2", ambiente="producao")

        assert resposta.status_code == 201, resposta.text
        assert (await _fatura(sessao_db, "prod-2")).ambiente is AmbienteFiscal.PRODUCAO
        outro = await _atender(cliente, pronto, "prod-2", ambiente="homologacao")
        assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    async def test_conciliar_em_producao_exige_a_trava(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        duble = _duble(monkeypatch, falhar_timeout=True)
        await self._preparar(
            cliente, pronto, sessao_db, modelos=["nfse-nacional"], escopos=["emissao", "producao"]
        )
        assert (await _atender(cliente, pronto, "prod-3", ambiente="producao")).status_code == 504
        await sessao_db.execute(update(Tenant).values(api_key_escopos=["emissao"]))
        await sessao_db.commit()
        antes = len(duble.chamadas)

        resposta = await _atender(cliente, pronto, "prod-3", ambiente="producao")

        assert resposta.status_code == 403, resposta.text
        assert len(duble.chamadas) == antes

    async def test_conciliar_nota_municipal_exige_o_modelo_municipal(
        self, cliente, pronto, monkeypatch, sessao_db
    ) -> None:
        """A trava é a do modelo por onde o envio saiu: habilitar só o nacional não libera a consulta municipal."""
        duble = _duble(monkeypatch, falhar_timeout=True)
        await self._preparar(
            cliente, pronto, sessao_db, modelos=["nfse-nacional"], escopos=["emissao", "producao"]
        )
        assert (await _atender(cliente, pronto, "prod-5", ambiente="producao")).status_code == 504
        # A última tentativa é o evento do desfecho, que repete a `requisicao` do envio: os dois mudam.
        for evento in await sessao_db.scalars(select(InvoiceEvent)):
            if evento.requisicao:
                evento.requisicao = {**evento.requisicao, "rota": ROTA_ABRASF}
        await sessao_db.commit()
        antes = len(duble.chamadas)

        resposta = await _atender(cliente, pronto, "prod-5", ambiente="producao")

        assert resposta.status_code == 403, resposta.text
        assert "nfse-municipal" in resposta.json()["detail"]
        assert len(duble.chamadas) == antes

    async def test_ambiente_desconhecido_e_recusado(self, cliente, pronto) -> None:
        resposta = await _atender(cliente, pronto, "prod-4", ambiente="Producao")

        assert resposta.status_code == 422, resposta.text
        assert "ambiente" in resposta.text


class TestIsolamento:
    async def test_mesmo_evento_em_tenants_diferentes(self, cliente, pronto, app_teste) -> None:
        payload = {"evento_id": "compartilhado-1", "valor": 10.00, "descricao": "x"}
        primeira = await cliente.post(
            "/v1/integracoes/dz23/vendas", json=payload, headers=cabecalho(pronto)
        )
        assert primeira.status_code == 201

        outro = await cliente.post(
            "/v1/tenants", json={"slug": "outro-parceiro", "nome": "Outro LTDA"}
        )
        outra_chave = outro.json()["api_key"]
        # Outro tenant sem config/certificado: a emissão falha por falta de
        # certificado, mas o evento NÃO pode reaproveitar a nota do primeiro.
        segunda = await cliente.post(
            "/v1/integracoes/dz23/vendas",
            json=payload,
            headers={"X-API-Key": outra_chave},
        )
        assert segunda.status_code != 200 or segunda.json()["ja_existia"] is False


class TestSemCertificado:
    """Pré-requisito do tenant: o parceiro precisa de 4xx com código, não de 500."""

    async def test_venda_sem_certificado_devolve_codigo(self, cliente, tenant, app_teste) -> None:
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", nfse_adapter="mock"
        )
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "3550308",
                "regime_inicio": "2020-01-01",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "1",
                "aliquota_iss": 0.05,
            },
            headers=cabecalho(tenant),
        )

        resposta = await cliente.post(
            "/v1/integracoes/dz23/vendas", json=PEDIDO, headers=cabecalho(tenant)
        )

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "CERTIFICADO_AUSENTE"
        assert corpo["proxima_acao"]
        app_teste.dependency_overrides.clear()
