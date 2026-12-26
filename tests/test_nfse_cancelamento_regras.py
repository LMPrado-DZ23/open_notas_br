"""Cancelamento de NFS-e nacional: as regras do Anexo II v1.02 que se conferem antes da rede, e as que não.

Fonte: `sources/oficiais/nfse-nacional-v102-2026-12-14/anexo-ii-sefin-adn-pedregevt-evt-snnfse-v1.02-20261208.xlsx`,
aba "RN EVENTO_PED.REG.EVENTO" (linha da planilha citada em cada caso).

- E0822 (linha 33, prazo), E0823 (linha 34, valor), E0824 (linha 35, sem tomador) e E0827 (linha 36, tributo
  recolhido) são de nível 3: "conforme parametrização do município". Não há prazo de 730 dias nem valor-limite na
  fonte: cada município parametriza o seu, e o motor não tem essa parametrização. Ficam com a SEFIN, com mensagem
  oficial e orientação no catálogo.
- E0840 (linha 40) remete à aba "RN EVENTOSxEVENTOS": na coluna "Cancelamento de NFS-e", as linhas 6 a 14, 18 e 19
  trazem "X". O evento já registrado **nesta base** decide localmente: recusa antes do certificado, sem pedido.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.core.config import Settings, get_settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.nfse import cancelamento as cancelamento_service
from app.nfse.cancelamento import EVENTOS_QUE_IMPEDEM_CANCELAMENTO, CancelamentoImpedidoPorEvento
from app.nfse.errors import REGRAS_REMOTAS, TipoErroFiscal, mensagem_oficial, orientacao
from app.nfse.transport import ResultadoHTTP, erro_http
from sqlalchemy import select, update

from tests.test_fase2_certificado import SENHA, gerar_pfx

MOTIVO_OK = "Cancelamento solicitado pelo cliente apos emissao"


@pytest.fixture
async def emitida(cliente, app_teste):
    """Tenant ME/EPP (padrão do cadastro) com uma NFS-e nacional autorizada pelo dublê."""
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "cancel-regras", "nome": "Regras LTDA"}
    )
    tenant = criado.json()
    cabecalho = {"X-API-Key": tenant["api_key"]}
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
        headers=cabecalho,
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    emissao = await cliente.post(
        "/v1/emissoes",
        json={
            "idempotency_key": "cancel-regras-001",
            "valor": "100.00",
            "descricao": "Servico a cancelar",
            "competencia": "2026-11",
            "data_competencia": "2026-11-28",
        },
        headers=cabecalho,
    )
    assert emissao.status_code == 201, emissao.text
    yield {"cabecalho": cabecalho, "invoice_id": emissao.json()["invoice_id"]}
    app_teste.dependency_overrides.clear()


async def _vincular(sessao_db, invoice_id: str, codigo: str) -> None:
    fatura = await sessao_db.get(Invoice, invoice_id)
    sessao_db.add(
        InvoiceEvent(tenant_id=fatura.tenant_id, invoice_id=fatura.id, tipo=f"evento_{codigo}")
    )
    await sessao_db.commit()


class TestE0840:
    def test_matriz_e_a_da_coluna_cancelamento(self) -> None:
        assert set(EVENTOS_QUE_IMPEDEM_CANCELAMENTO) == {
            "101101",
            "105102",
            "101103",
            "105104",
            "105105",
            "202201",
            "203202",
            "204203",
            "205204",
            "205208",
            "305101",
        }
        # Rejeições (202205, 203206, 204207) não impedem: "V" na coluna.
        assert not {"202205", "203206", "204207"} & set(EVENTOS_QUE_IMPEDEM_CANCELAMENTO)

    @pytest.mark.parametrize("codigo", ["202201", "105102", "101103", "205204", "305101"])
    async def test_evento_vinculado_recusa_antes_do_certificado(
        self, cliente, emitida, sessao_db, monkeypatch, codigo: str
    ) -> None:
        await _vincular(sessao_db, emitida["invoice_id"], codigo)

        async def sem_certificado(*_a, **_k):
            raise AssertionError("E0840 decide antes de abrir o certificado")

        monkeypatch.setattr(cancelamento_service.certificados, "ativo", sem_certificado)
        monkeypatch.setattr(cancelamento_service.certificados, "abrir_para_uso", sem_certificado)

        resposta = await cliente.post(
            f"/v1/emissoes/{emitida['invoice_id']}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO_OK},
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 409, resposta.text
        assert "E0840" in resposta.text and codigo in resposta.text
        assert EVENTOS_QUE_IMPEDEM_CANCELAMENTO[codigo] in resposta.text
        assert "nome_evento" not in resposta.text
        sessao_db.expire_all()
        fatura = await sessao_db.get(Invoice, emitida["invoice_id"])
        assert fatura.status is StatusFatura.AUTORIZADA
        pedidos = (
            await sessao_db.execute(
                select(InvoiceEvent.tipo).where(InvoiceEvent.tipo.like("cancelamento%"))
            )
        ).all()
        assert pedidos == [], "nenhum pedido de cancelamento gravado nem enviado"

    async def test_rejeicao_do_tomador_nao_impede(self, cliente, emitida, sessao_db) -> None:
        await _vincular(sessao_db, emitida["invoice_id"], "203206")

        resposta = await cliente.post(
            f"/v1/emissoes/{emitida['invoice_id']}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO_OK},
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == "cancelled"

    def test_erro_e_de_cancelamento(self) -> None:
        assert issubclass(CancelamentoImpedidoPorEvento, cancelamento_service.ErroDeCancelamento)


#: Nível 3 do Anexo II ("conforme parametrização do município"): sem a parametrização, nada se decide aqui.
PARAMETRIZADAS = ("E0822", "E0823", "E0824", "E0827")


class TestRegrasDoMunicipio:
    @pytest.mark.parametrize("codigo", (*PARAMETRIZADAS, "E0840"))
    def test_catalogo_tem_mensagem_oficial_e_orientacao(self, codigo: str) -> None:
        assert "NFS-e" in (mensagem_oficial(codigo) or "")
        assert orientacao(codigo)

    @pytest.mark.parametrize("codigo", (*PARAMETRIZADAS, "E0840"))
    def test_recusa_do_evento_volta_classificada(self, codigo: str) -> None:
        corpo = {"erros": [{"codigo": codigo, "descricao": mensagem_oficial(codigo)}]}
        resultado = ResultadoHTTP(
            status_code=400, json=corpo, texto=json.dumps(corpo), duracao_ms=1.0
        )
        erro = erro_http(resultado, "a SEFIN recusou o cancelamento", ambiente="2")

        assert erro.tipo is TipoErroFiscal.REJEICAO
        assert erro.codigos == [codigo]
        assert erro.pode_ter_sido_processada is False

    def test_marcador_da_e0840_nunca_sai(self) -> None:
        assert "evento de outro evento já está vinculado" in (mensagem_oficial("E0840") or "")
        assert "evento de confirmação já está" in (
            mensagem_oficial("E0840", evento="confirmação") or ""
        )
        for codigo in REGRAS_REMOTAS:
            assert "<" not in (mensagem_oficial(codigo) or "")

    async def test_nota_de_tres_anos_nao_e_recusada_aqui(self, cliente, emitida, sessao_db) -> None:
        """Não há prazo no Anexo II (E0822 é do município): o pedido de nota antiga sai e quem decide é a SEFIN."""
        antiga = datetime.now(UTC) - timedelta(days=3 * 366)
        documento = await sessao_db.scalar(select(FiscalDocument))
        xml = re.sub(
            r"<(dhProc|dhEmi|dCompet)>[0-9]{4}", rf"<\1>{antiga.year}", documento.xml_autorizado
        )
        assert xml != documento.xml_autorizado
        await sessao_db.execute(
            update(FiscalDocument).values(xml_autorizado=xml, emitido_em=antiga, created_at=antiga)
        )
        await sessao_db.execute(
            update(Invoice).values(created_at=antiga, competencia=f"{antiga:%Y-%m}")
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/emissoes/{emitida['invoice_id']}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO_OK},
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == "cancelled"
