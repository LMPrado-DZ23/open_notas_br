"""A nota sai com a competência pedida, ou não sai.

O defeito: `POST /v1/emissoes` aceitava `competencia` de outro mês, gravava esse mês na fatura e emitia a DPS com
`dCompet` no dia da emissão. O primeiro teste pede o mês anterior e lê o `dCompet` do XML enviado.

Fontes: leiaute da DPS (Anexo I v1.02, aba "LEIAUTE DPS_NFS-e 1.02", linha 114): `dCompet` é "Ano, Mês e Dia
(AAAA-MM-DD)" e "a data da prestação do serviço"; aba "RN DPS_NFS-e 1.02", linha 164 (E0015): a competência é anterior
ou igual à data de emissão; FAQ NFS-e v1.5, 23.1: "o sistema aceita competências passadas, nunca futuras"; ABRASF 2.04
(`nfse-v2-04-errata.xsd`): `Competencia` é `xsd:date` obrigatório.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.batches.csv import ler_csv
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.fiscal import FUSO_BRASILIA, hoje_em_brasilia
from app.core.idempotencia_corpo import sem_nulos
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.models.vendas import Venda
from app.integrations.base import ErroDeIntegracao
from app.integrations.brizu.conector import ConectorBrizu
from app.nfse import competencia, servico
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.soap import Operacao
from app.nfse.resiliencia import registro_padrao
from app.nfse.schemas import EmissaoIn, ItemRpsIn, SubstituicaoIn
from app.tax import indicadores_operacao
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import select, text, update

from tests.apoio_emissao_municipal import QuedaDoProcesso, cabecalho, dados_do_envio, derrubada
from tests.apoio_relogio import acertar_relogio
from tests.consumidor_comum import preparar_emissao_nfse
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import BASE as BASE_V2
from tests.test_contrato_v2_nfse import pedido as pedido_v2
from tests.test_emissoes_ramos import (
    EXTRA_IBS_CBS,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
)
from tests.test_integracoes import PEDIDO
from tests.test_nfse_rede_livre import _vencer, sefin
from tests.test_vendas import REGRA_NFSE, _pagar, _registrar, _regras, venda

__all__ = ["sefin"]
pytest_plugins = ["tests.apoio_fixtures_municipal"]

N = f"{{{NS_NFSE}}}"
#: 31/12/2026, 22h em Brasília: em UTC já é 01/01/2027.
VESPERA = datetime(2027, 1, 1, 1, 0, tzinfo=UTC)
#: 01/01/2027, 0h30 em Brasília.
ANO_NOVO = datetime(2027, 1, 1, 3, 30, tzinfo=UTC)
CABECALHO_CSV = (
    "idempotency_key,valor,descricao,competencia,data_competencia,tomador_nome,tomador_documento"
)


def no_mes_anterior() -> date:
    """Dia 15 do mês anterior ao de hoje em Brasília."""
    return (hoje_em_brasilia().replace(day=1) - timedelta(days=1)).replace(day=15)


def mes(data: date) -> str:
    return f"{data:%Y-%m}"


def d_compet(xml: str | bytes) -> str | None:
    return etree.fromstring(xml.encode() if isinstance(xml, str) else xml).findtext(".//{*}dCompet")


async def _faturas(sessao) -> list[Invoice]:
    sessao.expire_all()
    return list(await sessao.scalars(select(Invoice).order_by(Invoice.created_at)))


async def _documento(sessao) -> FiscalDocument:
    sessao.expire_all()
    return (await sessao.scalars(select(FiscalDocument))).one()


async def _nada_feito(sessao) -> None:
    """Nem certificado aberto, nem número reservado."""
    sessao.expire_all()
    assert list(await sessao.scalars(select(CertificadoUso))) == []
    assert await sessao.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1


@pytest.fixture(autouse=True)
def circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def nacional(cliente, app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    criado = await criar_tenant(cliente, "competencia")
    await configurar(cliente, criado)
    await enviar_certificado(cliente, criado)
    yield criado
    app_teste.dependency_overrides.clear()


class TestSemBanco:
    @pytest.mark.parametrize(
        "valor",
        [
            "2026-13-01",
            "2026-11-31",
            "20261115",
            "2026-11-15T00:00:00",
            1764547200,
            "",
            "2026-11-1\u0665",
        ],
    )
    def test_data_fora_do_formato_ou_do_calendario(self, valor: Any) -> None:
        with pytest.raises(ValidationError, match="AAAA-MM-DD"):
            EmissaoIn.model_validate({"valor": 1, "descricao": "x", "data_competencia": valor})

    def test_instante_nao_e_data(self) -> None:
        with pytest.raises(competencia.ErroCompetencia):
            competencia.ler_data(datetime(2026, 11, 15))

    @pytest.mark.parametrize(
        ("modelo", "extra"),
        [(EmissaoIn, {}), (ItemRpsIn, {}), (SubstituicaoIn, {"codigo_cancelamento": "1"})],
    )
    def test_os_tres_contratos_exigem_o_mesmo_mes(self, modelo, extra) -> None:
        corpo = {"valor": 1, "descricao": "x", "data_competencia": "2026-11-15", **extra}
        assert modelo.model_validate({**corpo, "competencia": "2026-11"}).data_competencia == date(
            2026, 11, 15
        )
        with pytest.raises(ValidationError, match="meses diferentes"):
            modelo.model_validate({**corpo, "competencia": "2026-10"})

    @pytest.mark.parametrize("valor", ["2026-13", "0000-06", "2026-1"])
    def test_mes_fora_do_calendario(self, valor: str) -> None:
        with pytest.raises(ValidationError):
            EmissaoIn.model_validate({"valor": 1, "descricao": "x", "competencia": valor})

    def test_data_da_nota(self) -> None:
        hoje = date(2026, 12, 19)
        assert competencia.data_da_nota(None, None, hoje) == hoje
        assert competencia.data_da_nota("2026-12", None, hoje) == hoje
        assert competencia.data_da_nota(None, date(2026, 11, 3), hoje) == date(2026, 11, 3)
        for outro in ("2026-11", "2027-01", "2025-12"):
            with pytest.raises(competencia.ErroCompetencia, match="data_competencia"):
                competencia.data_da_nota(outro, None, hoje)

    @pytest.mark.parametrize(
        ("gravada", "status", "pedida", "aceita"),
        [
            (None, StatusFatura.AUTORIZADA, None, True),
            ("2026-11-15", StatusFatura.AUTORIZADA, date(2026, 11, 15), True),
            (None, StatusFatura.PENDENTE, date(2026, 11, 15), True),
            (None, StatusFatura.ERRO, date(2026, 11, 15), True),
            (None, StatusFatura.AUTORIZADA, date(2026, 11, 15), False),
            (None, StatusFatura.PROCESSANDO, date(2026, 11, 15), False),
            ("2026-11-15", StatusFatura.PENDENTE, date(2026, 11, 16), False),
            ("2026-11-15", StatusFatura.PENDENTE, None, False),
        ],
    )
    def test_so_a_fatura_nao_transmitida_recebe_a_data(
        self, gravada, status, pedida, aceita
    ) -> None:
        payload = {"origem": "dz23", "data_competencia": gravada}
        fatura: Any = SimpleNamespace(payload=dict(payload), status=status)
        if not aceita:
            with pytest.raises(ErroDeCliente):
                competencia.conferir_ou_completar(fatura, pedida)
            assert fatura.payload == payload
            return
        competencia.conferir_ou_completar(fatura, pedida)
        assert competencia.data_gravada(fatura) == pedida
        assert fatura.payload["origem"] == "dz23"

    def test_sem_nulos_em_qualquer_nivel(self) -> None:
        assert sem_nulos({"a": None, "b": [{"c": None, "d": 1}, None]}) == {"b": [{"d": 1}, None]}

    def test_conector_recusa_mes_e_data_invalidos(self) -> None:
        base = {"evento_id": "ag-1", "valor": 10, "servico": "Corte"}
        conector = ConectorBrizu()
        assert conector.interpretar({**base, "data_competencia": ""}).data_competencia is None
        for extra in (
            {"competencia": "2026-13"},
            {"data_competencia": "15/11/2026"},
            {"competencia": "2026-10", "data_competencia": "2026-11-15"},
        ):
            with pytest.raises(ErroDeIntegracao, match="competencia"):
                conector.interpretar({**base, **extra})

    def test_csv_confere_a_data(self) -> None:
        linhas = [
            "chave-data-1,10.00,Corte,,2026-11-15,,",
            "chave-data-2,10.00,Corte,2026-10,2026-11-15,,",
            "chave-data-3,10.00,Corte,,15/11/2026,,",
        ]
        boa, *ruins = ler_csv("\n".join([CABECALHO_CSV, *linhas]).encode()).linhas
        assert boa.valida and boa.data_competencia == "2026-11-15"
        assert "meses diferentes" in (ruins[0].erro or "")
        assert "AAAA-MM-DD" in (ruins[1].erro or "")


class TestRotaV1:
    async def test_nota_nao_sai_com_outro_mes(self, cliente, nacional, sessao_db) -> None:
        """Pedido só com o mês anterior: antes, a nota saía com `dCompet` no dia de hoje."""
        pedido = {"competencia": mes(no_mes_anterior())}

        resposta = await emitir(cliente, nacional, "competencia-mes", **pedido)

        documento = await sessao_db.scalar(select(FiscalDocument))
        if documento is not None:
            assert (d_compet(documento.xml_assinado) or "")[:7] == pedido["competencia"]
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["campo"] == "data_competencia"
        assert "data_competencia" in resposta.json()["detail"]
        await _nada_feito(sessao_db)

        # Nada foi gravado: a mesma chave serve para o pedido com a data.
        assert await _faturas(sessao_db) == []
        com_data = await emitir(
            cliente,
            nacional,
            "competencia-mes",
            **pedido,
            data_competencia=no_mes_anterior().isoformat(),
        )
        assert com_data.status_code == 201, com_data.text

    async def test_data_vai_para_o_dcompet_e_a_fatura_fica_no_mes_dela(
        self, cliente, nacional, sessao_db
    ) -> None:
        data = no_mes_anterior()

        resposta = await emitir(
            cliente, nacional, "competencia-data", data_competencia=data.isoformat()
        )

        assert resposta.status_code == 201, resposta.text
        xml = (await _documento(sessao_db)).xml_assinado
        assert d_compet(xml) == data.isoformat()
        emissao = etree.fromstring(xml.encode()).findtext(".//{*}dhEmi")
        assert emissao[:10] == hoje_em_brasilia().isoformat()
        [fatura] = await _faturas(sessao_db)
        assert fatura.competencia == mes(data) and fatura.status is StatusFatura.AUTORIZADA
        assert fatura.payload["data_competencia"] == data.isoformat()

        # O laudo continua com a data da emissão.
        laudo = await sessao_db.scalar(text("SELECT data_emissao FROM calculo_audit"))
        assert laudo == hoje_em_brasilia()

    async def test_repeticao_compara_a_data(self, cliente, nacional, sessao_db) -> None:
        data = no_mes_anterior()
        primeira = await emitir(
            cliente, nacional, "competencia-idem", data_competencia=data.isoformat()
        )
        repetida = await emitir(
            cliente, nacional, "competencia-idem", data_competencia=data.isoformat()
        )
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["invoice_id"] == primeira.json()["invoice_id"]

        outra = await emitir(
            cliente,
            nacional,
            "competencia-idem",
            data_competencia=(data - timedelta(days=1)).isoformat(),
        )
        assert outra.status_code == 409, outra.text
        assert len(await _faturas(sessao_db)) == 1

    async def test_fatura_antiga_de_outro_mes_continua_repetivel(
        self, cliente, nacional, sessao_db
    ) -> None:
        """Nota autorizada antes do campo, com `competencia` de outro mês e sem a data: a repetição a devolve."""
        assert (await emitir(cliente, nacional, "competencia-velha")).status_code == 201
        [fatura] = await _faturas(sessao_db)
        antigo = {**fatura.payload, "competencia": mes(no_mes_anterior())}
        await sessao_db.execute(
            update(Invoice).values(payload=antigo, competencia=mes(no_mes_anterior()))
        )
        await sessao_db.commit()

        repetida = await emitir(
            cliente, nacional, "competencia-velha", competencia=mes(no_mes_anterior())
        )

        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["ja_existia"] is True

    async def test_data_futura_e_recusada_antes_do_certificado(
        self, cliente, nacional, sessao_db
    ) -> None:
        amanha = hoje_em_brasilia() + timedelta(days=1)
        resposta = await emitir(
            cliente, nacional, "competencia-e0015", data_competencia=amanha.isoformat()
        )
        assert resposta.status_code == 422 and "E0015" in resposta.json()["detail"]
        await _nada_feito(sessao_db)

    async def test_ibscbs_so_a_partir_de_2026(self, cliente, nacional, sessao_db) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=EXTRA_IBS_CBS))
        await sessao_db.commit()

        recusada = await emitir(
            cliente, nacional, "competencia-e0850", data_competencia="2025-12-31"
        )
        assert recusada.status_code == 422 and "E0850" in recusada.json()["detail"]
        await _nada_feito(sessao_db)

    async def test_cindop_e_conferido_na_competencia(
        self, cliente, nacional, sessao_db, monkeypatch
    ) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=EXTRA_IBS_CBS))
        await sessao_db.commit()
        datas: list[date] = []
        original = indicadores_operacao.situacao

        def situacao(codigo, *, quando):
            datas.append(quando)
            return original(codigo, quando=quando)

        monkeypatch.setattr(indicadores_operacao, "situacao", situacao)
        data = no_mes_anterior()

        resposta = await emitir(
            cliente, nacional, "competencia-cindop", data_competencia=data.isoformat()
        )

        assert resposta.status_code == 201, resposta.text
        assert datas == [data]

    async def test_notas_antigas_divergentes_sao_achadas_pela_consulta_documentada(
        self, cliente, nacional, sessao_db
    ) -> None:
        assert (await emitir(cliente, nacional, "competencia-certa")).status_code == 201
        assert (await emitir(cliente, nacional, "competencia-torta")).status_code == 201
        torta = (await _faturas(sessao_db))[1].id
        await sessao_db.execute(
            update(Invoice).where(Invoice.id == torta).values(competencia=mes(no_mes_anterior()))
        )
        texto = (Path(__file__).parents[1] / "docs" / "DECISOES.md").read_text(encoding="utf-8")
        secao = texto.partition("## 2026-12-19 — A nota sai com a competência pedida")[2]
        bloco = re.search(r"```sql\n(.*?);\n```", secao, re.S)
        assert bloco is not None

        linhas = (await sessao_db.connection()).exec_driver_sql
        achadas = (await linhas(bloco.group(1))).all()

        assert [linha[0] for linha in achadas] == [torta]
        assert achadas[0][2] == hoje_em_brasilia().isoformat()


class TestViradaEmBrasilia:
    """O mês da emissão é o de Brasília: o servidor roda em UTC."""

    async def test_vespera_de_ano_novo_ainda_e_dezembro(
        self, cliente, nacional, sessao_db, monkeypatch
    ) -> None:
        acertar_relogio(monkeypatch, VESPERA)

        adiantada = await emitir(cliente, nacional, "virada-000", competencia="2027-01")
        assert adiantada.status_code == 422, adiantada.text
        assert (await emitir(cliente, nacional, "virada-001")).status_code == 201
        declarada = await emitir(cliente, nacional, "virada-002", competencia="2026-12")
        assert declarada.status_code == 201, declarada.text

        assert [f.competencia for f in await _faturas(sessao_db)] == ["2026-12", "2026-12"]
        for documento in await sessao_db.scalars(select(FiscalDocument)):
            assert d_compet(documento.xml_assinado) == "2026-12-31"

    async def test_ano_novo_exige_a_data_de_dezembro(
        self, cliente, nacional, sessao_db, monkeypatch
    ) -> None:
        acertar_relogio(monkeypatch, ANO_NOVO)

        sem_data = await emitir(cliente, nacional, "virada-003", competencia="2026-12")
        assert sem_data.status_code == 422, sem_data.text
        com_data = await emitir(cliente, nacional, "virada-004", data_competencia="2026-12-31")
        assert com_data.status_code == 201, com_data.text

        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2026-12-31"
        assert (await _faturas(sessao_db))[0].competencia == "2026-12"


class TestRetomada:
    async def test_a_data_sobrevive_a_queda_e_ao_reenvio(
        self, cliente, nacional, sefin, sessao_db
    ) -> None:
        data = no_mes_anterior().isoformat()
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(emitir(cliente, nacional, "competencia-queda", data_competencia=data))
        await _vencer()
        sefin.processa, sefin.erro = True, None

        retomada = await emitir(cliente, nacional, "competencia-queda", data_competencia=data)

        assert retomada.status_code == 200, retomada.text
        assert len(sefin.enviadas) == 2 and sefin.enviadas[0] == sefin.enviadas[1]
        assert d_compet(sefin.enviadas[1]) == data
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data

    async def test_fatura_de_outro_mes_gravada_sem_a_data_nao_sai(
        self, cliente, nacional, sessao_db
    ) -> None:
        """Fatura pendente de antes do campo: o serviço recusa, não emite com a data de hoje."""
        fatura = Invoice(
            tenant_id=uuid.UUID(nacional["id"]),
            idempotency_key="competencia-pendente",
            status=StatusFatura.PENDENTE,
            valor_servico="10.00",
            descricao_servico="Servico",
            competencia=mes(no_mes_anterior()),
        )
        sessao_db.add(fatura)
        await sessao_db.flush()
        with pytest.raises(servico.RegraDpsRecusada) as erro:
            await servico.emitir(sessao_db, SimpleNamespace(id=fatura.tenant_id), fatura)
        assert (erro.value.regra, erro.value.campo) == ("dCompet", "data_competencia")


class TestV2EVenda:
    @pytest.fixture
    async def quem(self, cliente):
        dados = await tenant_com_escopo(cliente)
        await preparar_emissao_nfse(cliente, dados["cabecalho"])
        return dados["cabecalho"]

    async def _emitir(self, cliente, cab, corpo):
        return await cliente.post(
            BASE_V2, json=corpo, headers={**cab, "Idempotency-Key": corpo["referencia"]}
        )

    async def test_v2_emite_com_a_data_e_recusa_so_o_mes(self, cliente, quem, sessao_db) -> None:
        data = no_mes_anterior()
        corpo = pedido_v2(competencia=mes(data))

        recusada = await self._emitir(cliente, quem, corpo)
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "data_competencia" in recusada.json()["detail"]
        assert await _faturas(sessao_db) == []

        aceita = await self._emitir(cliente, quem, {**corpo, "data_competencia": data.isoformat()})
        assert aceita.status_code == 201, aceita.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data.isoformat()

    async def test_v2_sem_competencia_decide_a_rota_pelo_mes_corrente(
        self, cliente, quem, sessao_db
    ) -> None:
        """ME/EPP em município não aderente: nacional a partir de 11/2026, municipal antes (E0039)."""
        await sessao_db.execute(
            update(TenantFiscalConfig).values(
                simples_nacional=True,
                aderente_emissor_nacional=False,
                aderente_confirmado_em=datetime.now(UTC),
            )
        )
        await sessao_db.commit()

        assert (await self._emitir(cliente, quem, pedido_v2())).status_code == 201
        antes = await self._emitir(cliente, quem, pedido_v2(data_competencia="2026-10-31"))
        # A rota municipal tem modelo próprio no v2: a recusa aponta para ele, que diz se há driver (ONB-080).
        assert antes.status_code == 422, antes.text
        assert antes.json()["codigo"] == "MUNICIPIO_NAO_ADERENTE"

    async def test_venda_de_outro_mes_so_entra_com_a_data(self, cliente, quem, sessao_db) -> None:
        data = no_mes_anterior()
        await _regras(cliente, quem, REGRA_NFSE)
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        corpo["servico"].pop("data_competencia", None)
        corpo["servico"]["competencia"] = mes(data)

        recusada = await _registrar(cliente, quem, corpo)
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["detalhes"][0]["campo"] == "servico.data_competencia"
        assert list(await sessao_db.scalars(select(Venda))) == []

        corpo["servico"]["data_competencia"] = data.isoformat()
        assert (await _registrar(cliente, quem, corpo)).status_code == 201
        paga = await _pagar(cliente, quem, corpo["referencia"])
        assert paga.status_code == 200, paga.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data.isoformat()


class TestVendaAdiada:
    """Venda registrada em 31/12/2026 e paga em 02/01/2027: o corpo gravado tem de servir na emissão do mês seguinte."""

    REGISTRO = datetime(2026, 12, 31, 22, 0, tzinfo=FUSO_BRASILIA)
    PAGAMENTO = datetime(2027, 1, 2, 10, 0, tzinfo=FUSO_BRASILIA)

    @pytest.fixture
    async def quem(self, cliente):
        dados = await tenant_com_escopo(cliente)
        await preparar_emissao_nfse(cliente, dados["cabecalho"])
        await _regras(cliente, dados["cabecalho"], REGRA_NFSE)
        return dados["cabecalho"]

    def _venda(self, **servico: Any) -> dict[str, Any]:
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        corpo["servico"] = {
            k: v for k, v in {**corpo["servico"], **servico}.items() if v is not None
        }
        return corpo

    async def _pagar(self, cliente, cab, referencia: str, corpo: dict[str, Any] | None = None):
        return await cliente.post(
            f"/v2/vendas/{referencia}/pagamento-confirmado", json=corpo, headers=cab
        )

    async def _registrar_em(self, cliente, quem, monkeypatch, corpo):
        acertar_relogio(monkeypatch, self.REGISTRO)
        return await _registrar(cliente, quem, corpo)

    async def test_com_a_data_sai_com_ela(self, cliente, quem, sessao_db, monkeypatch) -> None:
        corpo = self._venda(competencia="2026-12", data_competencia="2026-12-31")
        assert (await self._registrar_em(cliente, quem, monkeypatch, corpo)).status_code == 201

        acertar_relogio(monkeypatch, self.PAGAMENTO)
        paga = await self._pagar(cliente, quem, corpo["referencia"])

        assert paga.status_code == 200, paga.text
        assert paga.json()["documento"]["estado"] == StatusFatura.AUTORIZADA.value
        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2026-12-31"
        assert (await _faturas(sessao_db))[0].competencia == "2026-12"

    async def test_sem_competencia_sai_no_mes_da_emissao(
        self, cliente, quem, sessao_db, monkeypatch
    ) -> None:
        corpo = self._venda(competencia=None, data_competencia=None)
        assert (await self._registrar_em(cliente, quem, monkeypatch, corpo)).status_code == 201

        acertar_relogio(monkeypatch, self.PAGAMENTO)
        paga = await self._pagar(cliente, quem, corpo["referencia"])

        assert paga.status_code == 200, paga.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2027-01-02"
        assert (await _faturas(sessao_db))[0].competencia == "2027-01"

    async def test_so_o_mes_e_recusado_na_venda_adiada(
        self, cliente, quem, sessao_db, monkeypatch
    ) -> None:
        corpo = self._venda(competencia="2026-12", data_competencia=None)

        recusada = await self._registrar_em(cliente, quem, monkeypatch, corpo)

        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
        assert recusada.json()["detalhes"][0]["campo"] == "servico.data_competencia"
        assert "omita `servico.competencia`" in recusada.json()["proxima_acao"]
        assert list(await sessao_db.scalars(select(Venda))) == []

    async def test_so_o_mes_com_emissao_no_registro_continua_valendo(
        self, cliente, quem, sessao_db, monkeypatch
    ) -> None:
        await _regras(cliente, quem, {**REGRA_NFSE, "gatilho": "venda_registrada"})
        corpo = self._venda(competencia="2026-12", data_competencia=None)

        registrada = await self._registrar_em(cliente, quem, monkeypatch, corpo)

        assert registrada.status_code == 201, registrada.text
        assert registrada.json()["documento"]["estado"] == StatusFatura.AUTORIZADA.value
        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2026-12-31"

    async def _formato_antigo(self, sessao_db, quem) -> str:
        """Venda gravada antes da regra: serviço só com o mês, aguardando o pagamento."""
        corpo = self._venda(competencia="2026-12", data_competencia=None)
        tenant = (await sessao_db.scalars(select(Tenant))).one()
        sessao_db.add(
            Venda(
                tenant_id=tenant.id,
                referencia=corpo["referencia"],
                hash_pedido="0" * 64,
                estado="aguardando_gatilho",
                corpo=corpo,
            )
        )
        await sessao_db.commit()
        return corpo["referencia"]

    async def test_formato_antigo_pede_a_data_e_sai_com_ela(
        self, cliente, quem, sessao_db, monkeypatch
    ) -> None:
        referencia = await self._formato_antigo(sessao_db, quem)
        acertar_relogio(monkeypatch, self.PAGAMENTO)

        sem_data = await self._pagar(cliente, quem, referencia)
        assert sem_data.status_code == 422, sem_data.text
        assert sem_data.json()["detalhes"][0]["campo"] == "data_competencia"
        assert "data_competencia" in sem_data.json()["proxima_acao"]
        estado = (await cliente.get(f"/v2/vendas/{referencia}", headers=quem)).json()
        assert (
            estado["estado"] == "aguardando_gatilho" and estado["pagamento_confirmado_em"] is None
        )

        outro_mes = await self._pagar(cliente, quem, referencia, {"data_competencia": "2027-01-02"})
        assert outro_mes.status_code == 422 and "meses diferentes" in outro_mes.text
        assert await _faturas(sessao_db) == []

        paga = await self._pagar(cliente, quem, referencia, {"data_competencia": "2026-12-31"})
        assert paga.status_code == 200, paga.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2026-12-31"
        sessao_db.expire_all()
        gravada = await sessao_db.scalar(select(Venda))
        assert gravada.corpo["servico"]["data_competencia"] == "2026-12-31"
        repetida = await self._pagar(cliente, quem, referencia, {"data_competencia": "2026-12-31"})
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True

    async def test_formato_antigo_no_mesmo_mes_dispensa_a_data(
        self, cliente, quem, sessao_db, monkeypatch
    ) -> None:
        referencia = await self._formato_antigo(sessao_db, quem)
        acertar_relogio(monkeypatch, self.REGISTRO)

        paga = await self._pagar(cliente, quem, referencia)

        assert paga.status_code == 200, paga.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == "2026-12-31"

    @pytest.mark.parametrize("caso", ["com_data", "mercadoria"])
    async def test_data_na_confirmacao_so_para_venda_sem_ela(
        self, cliente, quem, sessao_db, monkeypatch, caso: str
    ) -> None:
        if caso == "com_data":
            corpo = self._venda(competencia="2026-12", data_competencia="2026-12-30")
        else:
            corpo = venda()
            await _regras(cliente, quem, REGRA_NFSE)
        assert (await self._registrar_em(cliente, quem, monkeypatch, corpo)).status_code == 201

        recusada = await self._pagar(
            cliente, quem, corpo["referencia"], {"data_competencia": "2026-12-31"}
        )

        assert recusada.status_code == 422, recusada.text
        assert "só vale para venda de serviço gravada sem ela" in recusada.json()["detail"]


class TestParceiro:
    ROTA = "/v1/integracoes/dz23/vendas"

    async def _enviar(self, cliente, quem, **campos):
        corpo = {**PEDIDO, "evento_id": "venda-competencia", **campos}
        corpo = {k: v for k, v in corpo.items() if v is not None}
        return await cliente.post(self.ROTA, json=corpo, headers=cabecalho(quem))

    async def test_so_o_mes_e_recusado_e_o_mesmo_evento_volta_com_a_data(
        self, cliente, nacional, sessao_db
    ) -> None:
        data = no_mes_anterior()
        so_mes = {"competencia": mes(data), "data_competencia": None}

        recusado = await self._enviar(cliente, nacional, **so_mes)
        assert recusado.status_code == 422, recusado.text
        assert "data_competencia" in recusado.text
        assert await _faturas(sessao_db) == []
        await _nada_feito(sessao_db)

        com_data = {"competencia": mes(data), "data_competencia": data.isoformat()}
        aceito = await self._enviar(cliente, nacional, **com_data)
        assert aceito.status_code == 201, aceito.text
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data.isoformat()
        assert (await self._enviar(cliente, nacional, **com_data)).status_code == 200
        outra = {**com_data, "data_competencia": data.replace(day=1).isoformat()}
        assert (await self._enviar(cliente, nacional, **outra)).status_code == 409

    async def test_sem_competencia_a_fatura_fica_no_mes_da_nota(
        self, cliente, nacional, sessao_db
    ) -> None:
        sem = {"competencia": None, "data_competencia": None}
        assert (await self._enviar(cliente, nacional, **sem)).status_code == 201
        assert (await _faturas(sessao_db))[0].competencia == mes(hoje_em_brasilia())
        assert (await self._enviar(cliente, nacional, **sem)).status_code == 200

    async def test_so_com_a_data(self, cliente, nacional, sessao_db) -> None:
        data = no_mes_anterior()
        so_data = {"competencia": None, "data_competencia": data.isoformat()}
        assert (await self._enviar(cliente, nacional, **so_data)).status_code == 201
        assert (await _faturas(sessao_db))[0].competencia == mes(data)

    async def test_fatura_pendente_sem_a_data_e_completada_sem_perder_o_payload(
        self, cliente, nacional, sessao_db
    ) -> None:
        data = no_mes_anterior()
        sessao_db.add(
            Invoice(
                tenant_id=uuid.UUID(nacional["id"]),
                idempotency_key="dz23:venda-competencia",
                status=StatusFatura.PENDENTE,
                valor_servico="150.50",
                descricao_servico=PEDIDO["descricao"],
                competencia=mes(data),
                tomador_nome="Ana Silva",
                tomador_documento="11144477735",
                referencia_externa="PED-99",
                payload={"origem": "dz23", "so_do_parceiro": "guardado"},
            )
        )
        await sessao_db.commit()

        assert (
            await self._enviar(cliente, nacional, competencia=mes(data), data_competencia=None)
        ).status_code == 422
        [fatura] = await _faturas(sessao_db)
        assert fatura.payload == {"origem": "dz23", "so_do_parceiro": "guardado"}

        aceito = await self._enviar(
            cliente, nacional, competencia=mes(data), data_competencia=data.isoformat()
        )
        assert aceito.status_code == 201, aceito.text
        [fatura] = await _faturas(sessao_db)
        assert fatura.payload["so_do_parceiro"] == "guardado"
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data.isoformat()


class TestCsv:
    async def _enviar(self, cliente, quem, *linhas: str) -> list[dict[str, Any]]:
        conteudo = "\n".join([CABECALHO_CSV, *linhas]).encode()
        resposta = await cliente.post(
            "/v1/lotes?processar_agora=true",
            files={"arquivo": ("lote.csv", conteudo, "text/csv")},
            headers=cabecalho(quem),
        )
        assert resposta.status_code in (200, 201), resposta.text
        return resposta.json()["relatorio"]

    async def test_cada_linha_sai_com_a_data_dela(self, cliente, nacional, sessao_db) -> None:
        data = no_mes_anterior()

        com_data, so_mes = await self._enviar(
            cliente,
            nacional,
            f"csv-comp-1,10.00,Corte,{mes(data)},{data},Ana,11144477735",
            f"csv-comp-2,20.00,Barba,{mes(data)},,Ana,11144477735",
        )

        assert com_data["status"] == "autorizado", com_data
        assert d_compet((await _documento(sessao_db)).xml_assinado) == data.isoformat()
        assert so_mes["status"] == "falhou" and "data_competencia" in so_mes["erro"]
        # A linha recusada não se perde: o relatório guarda o que reenviar.
        assert so_mes["valor"] == "20.00" and so_mes["descricao"] == "Barba"
        assert so_mes["competencia"] == mes(data) and so_mes["tomador_documento"] == "11144477735"

        repetida, emitida = await self._enviar(
            cliente,
            nacional,
            f"csv-comp-1,10.00,Corte,{mes(data)},{data},Ana,11144477735",
            f"csv-comp-2,20.00,Barba,,{data},Ana,11144477735",
        )
        assert (repetida["status"], emitida["status"]) == ("ja_existia", "autorizado")
        assert [f.competencia for f in await _faturas(sessao_db)] == [mes(data)] * 2

    async def test_a_mesma_chave_com_outra_data_e_conflito(
        self, cliente, nacional, sessao_db
    ) -> None:
        data = no_mes_anterior()
        await self._enviar(cliente, nacional, f"csv-comp-3,10.00,Corte,,{data},,")
        [outra] = await self._enviar(
            cliente, nacional, f"csv-comp-3,10.00,Corte,,{data.replace(day=1)},,"
        )
        assert outra["status"] == "falhou"
        assert "descricao" not in outra, "só a recusa por falta da data guarda a linha"
        assert len(await _faturas(sessao_db)) == 1


class TestMunicipal:
    async def _emitir(self, cliente, quem, chave: str, **campos):
        return await cliente.post(
            "/v1/emissoes",
            json={"valor": "1500.00", "descricao": "Suporte", **campos},
            headers={**cabecalho(quem), "Idempotency-Key": chave},
        )

    async def _lote(self, cliente, quem, chave: str, *itens: dict[str, str]):
        return await cliente.post(
            "/v1/nfse/lotes-rps",
            json={"itens": [{"valor": "10.00", "descricao": "Serviço", **i} for i in itens]},
            headers={**cabecalho(quem), "Idempotency-Key": chave},
        )

    async def _regime_desde_2020(self, sessao_db) -> None:
        """A competência de outro mês pede o regime daquela data no cadastro (`regime_inicio`)."""
        await sessao_db.execute(update(TenantFiscalConfig).values(regime_inicio=date(2020, 1, 1)))
        await sessao_db.commit()

    async def test_rps_leva_a_data_pedida(self, cliente, prestador, transporte, sessao_db) -> None:
        data = no_mes_anterior()
        await self._regime_desde_2020(sessao_db)

        resposta = await self._emitir(
            cliente, prestador, "municipal-data", data_competencia=data.isoformat()
        )

        assert resposta.status_code == 201, resposta.text
        rps = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE)
        assert rps.findtext(f".//{N}Competencia") == data.isoformat()
        assert rps.findtext(f".//{N}DataEmissao") == hoje_em_brasilia().isoformat()
        assert (await _faturas(sessao_db))[0].competencia == mes(data)

    #: Antes de 11/2026: ME/EPP do Simples ainda pode emitir pelo município (E0039); depois, só pelo nacional.
    ANTES_DA_E0039 = date(2026, 10, 15)

    async def _simples_ate_o_mes_passado(self, sessao_db) -> None:
        """Fora do Simples desde o mês corrente; antes, ME/EPP do Simples."""
        inicio = hoje_em_brasilia().replace(day=1)
        await sessao_db.execute(
            update(TenantFiscalConfig).values(
                simples_nacional=False,
                optante_mei=False,
                regime_inicio=inicio,
                regimes_anteriores=[
                    {
                        "inicio": "2020-01-01",
                        "fim": (inicio - timedelta(days=1)).isoformat(),
                        "simples_nacional": True,
                        "optante_mei": False,
                    }
                ],
            )
        )
        await sessao_db.commit()

    async def test_rps_declara_o_regime_da_competencia(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        """`OptanteSimplesNacional` é o regime na data de competência, como o `opSimpNac` da DPS, e não o de hoje."""
        await self._simples_ate_o_mes_passado(sessao_db)

        resposta = await self._emitir(
            cliente,
            prestador,
            "municipal-regime",
            data_competencia=self.ANTES_DA_E0039.isoformat(),
        )

        assert resposta.status_code == 201, resposta.text
        rps = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE)
        assert rps.findtext(f".//{N}OptanteSimplesNacional") == "1"

    async def test_rps_do_mes_corrente_declara_o_regime_atual(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        await self._simples_ate_o_mes_passado(sessao_db)

        resposta = await self._emitir(cliente, prestador, "municipal-regime-hoje")

        assert resposta.status_code == 201, resposta.text
        rps = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE)
        assert rps.findtext(f".//{N}OptanteSimplesNacional") == "2"

    async def test_lote_declara_o_regime_da_competencia_de_cada_item(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        await self._simples_ate_o_mes_passado(sessao_db)

        resposta = await self._lote(
            cliente,
            prestador,
            "lote-regime",
            {"data_competencia": self.ANTES_DA_E0039.isoformat()},
            {},
        )

        assert resposta.status_code == 201, resposta.text
        lote = dados_do_envio(transporte.envios[0]["corpo"], Operacao.RECEPCIONAR_LOTE_RPS)
        assert [e.text for e in lote.iter(f"{N}OptanteSimplesNacional")] == ["1", "2"]

    async def test_regime_desconhecido_na_competencia_recusa_antes_do_rps(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        """Sem `regime_inicio` nem período anterior, o mês passado não tem regime conhecido: recusa, nada enviado."""
        await sessao_db.execute(
            update(TenantFiscalConfig).values(regime_inicio=None, regimes_anteriores=None)
        )
        await sessao_db.commit()

        resposta = await self._emitir(
            cliente,
            prestador,
            "municipal-sem-regime",
            data_competencia=no_mes_anterior().isoformat(),
        )

        assert resposta.status_code == 422, resposta.text
        assert "regime_inicio" in resposta.text
        assert transporte.operacoes() == []

    async def test_lote_leva_a_data_de_cada_item(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        data = no_mes_anterior()
        await self._regime_desde_2020(sessao_db)

        resposta = await self._lote(
            cliente, prestador, "lote-competencia", {"data_competencia": data.isoformat()}, {}
        )

        assert resposta.status_code == 201, resposta.text
        lote = dados_do_envio(transporte.envios[0]["corpo"], Operacao.RECEPCIONAR_LOTE_RPS)
        datas = [e.text for e in lote.iter(f"{N}Competencia")]
        assert datas == [data.isoformat(), hoje_em_brasilia().isoformat()]
        assert {f.competencia for f in await _faturas(sessao_db)} == {
            mes(data),
            mes(hoje_em_brasilia()),
        }

    async def test_lote_com_item_so_do_mes_anterior_nao_sai(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        resposta = await self._lote(
            cliente, prestador, "lote-so-mes-aa", {}, {"competencia": mes(no_mes_anterior())}
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["detail"].startswith("item 2: ")
        assert "data_competencia" in resposta.json()["detail"]
        assert transporte.envios == [] and await _faturas(sessao_db) == []
        await _nada_feito(sessao_db)

    async def test_lote_gravado_antes_do_campo_continua_repetivel(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        criado = await self._lote(cliente, prestador, "lote-antigo-aaa", {})
        assert criado.status_code == 201, criado.text
        lote = (await sessao_db.scalars(select(NfseLoteMunicipal))).one()
        itens = [
            {k: v for k, v in item.items() if k != "data_competencia"}
            for item in lote.payload["itens"]
        ]
        await sessao_db.execute(
            update(NfseLoteMunicipal).values(payload={**lote.payload, "itens": itens})
        )
        await sessao_db.commit()

        repetido = await self._lote(cliente, prestador, "lote-antigo-aaa", {})

        assert repetido.status_code == 200, repetido.text
        assert repetido.json()["id"] == criado.json()["id"]

    async def _substituir(self, cliente, quem, original: str, chave: str, **campos):
        return await cliente.post(
            f"/v1/emissoes/{original}/substituicao",
            json={
                "valor": "1800.00",
                "descricao": "Serviço refeito",
                "codigo_cancelamento": "1",
                **campos,
            },
            headers={**cabecalho(quem), "Idempotency-Key": chave},
        )

    async def test_substituta_leva_a_data_pedida(
        self, cliente, prestador, transporte, sessao_db
    ) -> None:
        data = no_mes_anterior()
        await self._regime_desde_2020(sessao_db)
        original = (await self._emitir(cliente, prestador, "original-comp")).json()["invoice_id"]
        usos = len(list(await sessao_db.scalars(select(CertificadoUso))))

        recusada = await self._substituir(
            cliente, prestador, original, "subst-comp-mes", competencia=mes(data)
        )
        assert recusada.status_code == 422, recusada.text
        assert "data_competencia" in recusada.json()["detail"]
        assert len(list(await sessao_db.scalars(select(CertificadoUso)))) == usos

        aceita = await self._substituir(
            cliente, prestador, original, "subst-comp-data", data_competencia=data.isoformat()
        )
        assert aceita.status_code == 201, aceita.text
        envio = dados_do_envio(transporte.envios[-1]["corpo"], Operacao.SUBSTITUIR_NFSE)
        assert envio.findtext(f".//{N}Competencia") == data.isoformat()
        nova = next(f for f in await _faturas(sessao_db) if str(f.id) != original)
        assert nova.competencia == mes(data)


class TestSubstitutaNacional:
    async def _substituir(self, cliente, quem, original: str, chave: str, **campos):
        return await cliente.post(
            f"/v1/emissoes/{original}/substituicao",
            json={
                "valor": "10.00",
                "descricao": "Servico refeito",
                "codigo_cancelamento": "99",
                "motivo": "Descricao do servico informada errada",
                **campos,
            },
            headers={**cabecalho(quem), "Idempotency-Key": chave},
        )

    async def test_mantem_a_data_da_substituida(
        self, cliente, nacional, sefin, sessao_db, monkeypatch
    ) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=EXTRA_IBS_CBS))
        await sessao_db.commit()
        data = no_mes_anterior()
        original = await emitir(
            cliente, nacional, "original-nac", data_competencia=data.isoformat()
        )
        assert original.status_code == 201, original.text
        invoice_id = original.json()["invoice_id"]
        datas: list[date] = []
        real = indicadores_operacao.situacao
        monkeypatch.setattr(
            indicadores_operacao,
            "situacao",
            lambda codigo, *, quando: datas.append(quando) or real(codigo, quando=quando),
        )

        outra = await self._substituir(
            cliente,
            nacional,
            invoice_id,
            "subst-nac-outra",
            data_competencia=data.replace(day=1).isoformat(),
        )
        assert outra.status_code == 422, outra.text
        assert "E0059 a E0064" in outra.json()["detail"]

        mesma = await self._substituir(
            cliente, nacional, invoice_id, "subst-nac-mesma", data_competencia=data.isoformat()
        )
        assert mesma.status_code == 201, mesma.text
        assert d_compet(sefin.enviadas[-1]) == data.isoformat()
        assert len(sefin.enviadas) == 2
        assert datas == [data], "o cIndOp é conferido na competência da substituída"
