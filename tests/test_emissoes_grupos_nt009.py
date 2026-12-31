"""Grupos da NT 009 pelo contrato `POST /v1/emissoes` (ADR 0017: "a biblioteca monta, a rota ainda não recebe").

`ajuste_bc` (itens 2.3 e 2.13), `atividade_evento` (2.14), `imovel` (2.6), `bens_moveis` (2.7) e `condominios`
(2.15 e 2.19). Rota real, PostgreSQL real e dublê da SEFIN: a DPS que sai é validada no XSD oficial. Forma de cada
campo é recusada pelo contrato (422 do pydantic); regra entre campos, pela montagem da DPS **antes** da reserva de
número (422, nada transmitido, número intacto).
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.adapter import SefinMockAdapter
from app.nfse.constants import NS_NFSE, VersaoLeiaute
from app.nfse.leiaute import versao_do_xml
from app.nfse.resiliencia import registro_padrao
from lxml import etree
from sqlalchemy import select, update

from tests.test_emissoes_ramos import (
    EXTRA_IBS_CBS,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
)
from tests.test_nfse_emissao_municipal import prestador, sem_nacional, transporte  # noqa: F401
from tests.test_nfse_leiaute_102 import CHAVE_102, _erros, _schema

N = f"{{{NS_NFSE}}}"

#: Operação condominial (99.05) com os grupos que ela aceita: valor = soma das cobranças. O serviço não tem ISSQN, então
#: o ajuste de base é só o do IBS/CBS (tipos 101 a 199, E0435). `gLocacao` e `atvEvento` são de outros subitens.
GRUPOS: dict[str, Any] = {
    "valor": "300.00",
    "descricao": "Taxa condominial de dezembro",
    "ajuste_bc": {
        "documentos": [
            {
                "tp_ajuste": "101",
                "v_tot_doc": "10.00",
                "v_ajuste_aplic": "5.00",
                "dt_emi_doc": "2026-12-01",
                "dfe_nacional": {"tipo_chave": "1", "chave": CHAVE_102},
                "fornecedor": {"documento": "11144477735", "nome": "Fornecedor Exemplo"},
            },
            {
                "tp_ajuste": "199",
                "x_tp_ajuste": "Outro reembolso",
                "v_tot_doc": "10.00",
                "v_ajuste_aplic": "10.00",
                "doc_fiscal_outro": {
                    "c_mun": "3550308",
                    "numero": "123",
                    "descricao": "Nota municipal",
                },
            },
            {
                "tp_ajuste": "102",
                "v_tot_doc": "3.00",
                "v_ajuste_aplic": "1.00",
                "doc_outro": {"numero": "7", "descricao": "Recibo"},
            },
        ],
    },
    "imovel": {
        "c_mun": "5200258",
        "unidades": [
            {
                "c_cib": "ABC1234X",
                "insc_imob_fisc": "123",
                "ajustes": [{"tp_ajuste": "01", "valor": "10.00", "descricao": "Agua"}],
            },
            {
                "endereco": {
                    "cep": "01001-000",
                    "logradouro": "Rua B",
                    "numero": "5",
                    "complemento": "ap 1",
                    "bairro": "Centro",
                }
            },
        ],
    },
    "bens_moveis": [{"ncm": "84713012", "descricao": "Notebook", "quantidade": 2}],
    "condominios": {
        "d_venc_orig": "2026-12-10",
        "cobrancas": [
            {
                "tp_cobranca": "01",
                "valor": "250.00",
                "descricao": "Ordinario",
                "detalhes": [{"tp_detalhe": "007", "valor": "50.00", "descricao": "Energia"}],
            },
            {"tp_cobranca": "05", "valor": "50.00"},
        ],
    },
}


@pytest.fixture
def sefin(monkeypatch) -> SefinMockAdapter:
    duble = SefinMockAdapter()
    monkeypatch.setattr("app.api.v1.emissoes.SefinMockAdapter", lambda *_a, **_k: duble)
    return duble


@pytest.fixture
async def tenant(cliente, app_teste, sessao_db, sefin) -> dict[str, Any]:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()
    dados = await criar_tenant(cliente, "grupos-nt009")
    await configurar(cliente, dados, codigo_tributacao_nacional="990501")
    await enviar_certificado(cliente, dados)
    await _extra(sessao_db, dados, EXTRA_IBS_CBS)
    yield dados
    app_teste.dependency_overrides.clear()


async def _extra(sessao, tenant, extra: dict[str, str] | None) -> None:
    await sessao.execute(
        update(TenantFiscalConfig)
        .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
        .values(extra=extra)
    )
    await sessao.commit()


async def _contador(sessao, tenant) -> int:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig.proximo_numero_dps).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


def _enviadas(sefin: SefinMockAdapter) -> list[bytes]:
    return [dps for nome, dps in sefin.chamadas if nome == "emitir"]


class TestGruposNaDps:
    async def test_todos_os_grupos_saem_na_dps_e_validam_no_xsd(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        resposta = await emitir(cliente, tenant, "grupos-0001", **GRUPOS)

        assert resposta.status_code == 201, resposta.text
        dps = _enviadas(sefin)[0]
        versao = versao_do_xml(dps)
        assert versao is VersaoLeiaute.V1_02
        assert _erros(_schema(versao, "DPS"), dps) == []
        inf = etree.fromstring(dps).find(f"{N}infDPS")
        assert len(inf.findall(f"{N}valores/{N}vAjusteBC/{N}documentos/{N}docAjusteBC")) == 3
        assert inf.findtext(f"{N}IBSCBS/{N}imovel/{N}gUnidImob/{N}cCIB") == "ABC1234X"
        assert inf.findtext(f"{N}IBSCBS/{N}bensMoveis/{N}qtdNCMBemMovel") == "2"
        assert len(inf.findall(f"{N}IBSCBS/{N}condominios/{N}gCobranca")) == 2

        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura.payload["bens_moveis"] == GRUPOS["bens_moveis"]

    async def test_reenvio_identico_devolve_a_mesma_emissao(self, cliente, tenant, sefin) -> None:
        primeira = await emitir(cliente, tenant, "grupos-0002", **GRUPOS)

        segunda = await emitir(cliente, tenant, "grupos-0002", **GRUPOS)

        assert segunda.status_code == 200
        assert segunda.json()["invoice_id"] == primeira.json()["invoice_id"]
        assert len(_enviadas(sefin)) == 1

    async def test_pedido_gravado_antes_dos_grupos_continua_idempotente(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        """Pedido gravado com o contrato antigo (sem as chaves novas, com `None` explícito) não vira 409."""
        primeira = await emitir(cliente, tenant, "grupos-antigo-01")
        antigo = {
            "valor": "10.00",
            "descricao": "Servico de teste",
            "competencia": None,
            "tomador_documento": None,
            "tomador_nome": None,
            "tomador_email": None,
            "referencia_externa": None,
            "origem": "api",
            "ambiente": "homologacao",
            "municipio_ibge": None,
        }
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == uuid.UUID(primeira.json()["invoice_id"]))
            .values(payload=antigo)
        )
        await sessao_db.commit()

        de_novo = await emitir(cliente, tenant, "grupos-antigo-01")

        assert de_novo.status_code == 200, de_novo.text


class TestRecusa:
    @pytest.mark.parametrize(
        ("caminho", "valor"),
        [
            (("ajuste_bc", "documentos", 0, "tp_ajuste"), "1"),
            (("bens_moveis", 0, "quantidade"), 0),
            (("bens_moveis", 0, "ncm"), "8471"),
            (("imovel", "c_mun"), "52002"),
            (("condominios", "cobrancas", 0, "detalhes", 0, "tp_detalhe"), "037"),
            (("imovel", "inexistente"), "x"),
        ],
    )
    async def test_forma_invalida_e_recusada_pelo_contrato(
        self, cliente, tenant, sefin, caminho, valor
    ) -> None:
        corpo = copy.deepcopy(GRUPOS)
        alvo: Any = corpo
        for parte in caminho[:-1]:
            alvo = alvo[parte]
        alvo[caminho[-1]] = valor

        resposta = await emitir(cliente, tenant, "grupos-forma-01", **corpo)

        assert resposta.status_code == 422
        assert _enviadas(sefin) == []

    async def test_regra_entre_campos_recusa_sem_gastar_numero(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        antes = await _contador(sessao_db, tenant)

        resposta = await emitir(cliente, tenant, "grupos-regra-01", **{**GRUPOS, "valor": "299.00"})

        assert resposta.status_code == 422
        assert "99.05" in resposta.text
        assert _enviadas(sefin) == []
        assert await _contador(sessao_db, tenant) == antes
        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura.status is StatusFatura.ERRO
        tipos = (
            await sessao_db.execute(
                select(InvoiceEvent.tipo).where(InvoiceEvent.invoice_id == fatura.id)
            )
        ).scalars()
        assert "erro_local" in list(tipos)

    async def test_grupos_do_ibscbs_exigem_a_classificacao(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        await _extra(sessao_db, tenant, None)
        antes = await _contador(sessao_db, tenant)

        resposta = await emitir(
            cliente,
            tenant,
            "grupos-sem-ibs-1",
            valor="10.00",
            descricao="Locacao",
            **{"bens_moveis": GRUPOS["bens_moveis"]},
        )

        assert resposta.status_code == 422
        assert "c_nbs" in resposta.text
        assert await _contador(sessao_db, tenant) == antes

    async def test_grupos_fora_do_ibscbs_nao_exigem_a_classificacao(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        await configurar(cliente, tenant)
        await _extra(sessao_db, tenant, None)

        resposta = await emitir(
            cliente,
            tenant,
            "grupos-so-ajuste",
            valor="10.00",
            descricao="Servico",
            ajuste_bc={"p_ajuste_issqn": "12.50"},
        )

        assert resposta.status_code == 201, resposta.text
        assert b"<pAjusteBCISSQN>12.50</pAjusteBCISSQN>" in _enviadas(sefin)[0]

    @pytest.mark.parametrize(
        "local",
        [
            {"id_atv_evt": "EVENTO-2026-01"},
            {
                "endereco": {
                    "cep": "74000-000",
                    "logradouro": "Avenida C",
                    "numero": "10",
                    "bairro": "Setor Sul",
                }
            },
        ],
        ids=["identificador", "endereco"],
    )
    async def test_atividade_de_evento_sai_na_dps_e_valida_no_xsd(
        self, cliente, sessao_db, tenant, sefin, local
    ) -> None:
        await configurar(cliente, tenant, codigo_tributacao_nacional="121301")
        await _extra(sessao_db, tenant, None)
        evento = {
            "nome": "Mostra de teatro",
            "dt_ini": "2026-12-10",
            "dt_fim": "2026-12-12",
            "c_mun": "5208707",
            **local,
        }

        resposta = await emitir(
            cliente,
            tenant,
            "grupos-evento",
            valor="10.00",
            descricao="Producao de espetaculo",
            atividade_evento=evento,
        )

        assert resposta.status_code == 201, resposta.text
        dps = _enviadas(sefin)[0]
        assert _erros(_schema(versao_do_xml(dps), "DPS"), dps) == []
        grupo = etree.fromstring(dps).find(f"{N}infDPS/{N}serv/{N}atvEvento")
        assert [grupo.findtext(f"{N}{c}") for c in ("xNome", "dtIni", "dtFim", "cMun")] == [
            "Mostra de teatro",
            "2026-12-10",
            "2026-12-12",
            "5208707",
        ]
        assert grupo.findtext(f"{N}idAtvEvt") == local.get("id_atv_evt")
        assert (grupo.find(f"{N}end") is not None) == ("endereco" in local)


class TestRotaMunicipal:
    async def test_nota_municipal_nao_tem_os_grupos(self, cliente, prestador, transporte) -> None:  # noqa: F811
        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "municipal-grupos-1",
                "valor": "10.00",
                "descricao": "Servico",
                "bens_moveis": GRUPOS["bens_moveis"],
            },
            headers={"X-API-Key": prestador["api_key"]},
        )

        assert resposta.status_code == 422
        assert "ABRASF" in resposta.text
        assert transporte.operacoes() == []
