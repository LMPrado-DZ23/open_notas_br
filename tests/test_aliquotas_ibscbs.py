"""Alíquotas de IBS/CBS informadas pelo contribuinte para ano sem referência oficial.

Três regras que só o teste protege:

1. **a tabela oficial sempre vence** — gravar alíquota para ano que a tem é recusado, não sobreposto em silêncio;
2. **isolamento** — a alíquota de um tenant não aparece nem é usada no outro;
3. **toda gravação tem fonte e trilha** — `fonte_ato` obrigatório e evento na auditoria com a credencial.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from app.assessment import aliquotas
from app.core.catalogo_erros import CATALOGO, CodigoErro
from app.db.models.auditoria import AuditoriaEvento
from app.tax import rtc
from sqlalchemy import select

ROTA = "/v1/me/aliquotas-ibscbs"
CORPO = {
    "aliquota_cbs": "0.088",
    "aliquota_ibs": "0.001",
    "fonte_ato": "LC 214/2025, art. 294, III, a (IBS) e ato do Senado que fixar a referência da CBS",
}


async def _tenant(cliente, slug: str) -> dict[str, Any]:
    resposta = await cliente.post("/v1/tenants", json={"slug": slug, "nome": f"{slug} LTDA"})
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    return await _tenant(cliente, "aliquota-a")


def cabecalho(tenant: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": tenant["api_key"]}


class TestGravar:
    async def test_put_cria_e_get_devolve(self, cliente, tenant) -> None:
        criada = await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))

        assert criada.status_code == 200, criada.text
        corpo = criada.json()
        assert corpo["ano"] == 2027
        assert Decimal(corpo["aliquota_cbs"]) == Decimal("0.088")
        assert Decimal(corpo["aliquota_ibs"]) == Decimal("0.001")
        assert corpo["fonte_ato"] == CORPO["fonte_ato"]
        assert corpo["informado_por"] == tenant["api_key_prefix"]
        assert corpo["ignorada_pela_referencia_oficial"] is False

        lida = await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))
        assert lida.status_code == 200, lida.text
        assert lida.json() == corpo

    async def test_put_repetido_e_idempotente(self, cliente, tenant, sessao_db) -> None:
        primeira = await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        segunda = await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))

        assert segunda.status_code == 200, segunda.text
        assert segunda.json() == primeira.json(), "mesmo pedido, mesmo estado"
        eventos = await _eventos(sessao_db, tenant)
        assert [e.resultado for e in eventos] == ["criado", "inalterado"]

    async def test_put_com_outro_valor_atualiza(self, cliente, tenant, sessao_db) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        novo = {**CORPO, "aliquota_cbs": "0.0875"}

        resposta = await cliente.put(f"{ROTA}/2027", json=novo, headers=cabecalho(tenant))

        assert resposta.status_code == 200, resposta.text
        assert Decimal(resposta.json()["aliquota_cbs"]) == Decimal("0.0875")
        eventos = await _eventos(sessao_db, tenant)
        assert [e.resultado for e in eventos] == ["criado", "atualizado"]

    async def test_trilha_tem_credencial_ano_e_aliquotas(self, cliente, tenant, sessao_db) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))

        [evento] = await _eventos(sessao_db, tenant)
        assert evento.acao == "aliquota_ibscbs.definir"
        assert evento.recurso_tipo == "aliquota_ibscbs"
        assert evento.recurso_id == "2027"
        assert evento.ator == tenant["api_key_prefix"]
        assert evento.detalhe == {"ano": "2027", "aliquota_cbs": "0.088", "aliquota_ibs": "0.001"}

    @pytest.mark.parametrize(
        "corpo",
        [
            {**CORPO, "aliquota_cbs": "1.01"},
            {**CORPO, "aliquota_ibs": "-0.001"},
            {**CORPO, "aliquota_cbs": "0.0000001"},
            {**CORPO, "fonte_ato": "   "},
            {k: v for k, v in CORPO.items() if k != "fonte_ato"},
            {k: v for k, v in CORPO.items() if k != "aliquota_ibs"},
        ],
    )
    async def test_corpo_invalido_da_422(self, cliente, tenant, corpo) -> None:
        resposta = await cliente.put(f"{ROTA}/2027", json=corpo, headers=cabecalho(tenant))

        assert resposta.status_code == 422, resposta.text
        assert (await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))).status_code == 404

    @pytest.mark.parametrize("ano", [2025, 2101])
    async def test_ano_fora_da_faixa_da_422(self, cliente, tenant, ano: int) -> None:
        # Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346): alíquota informada seria tributo inventado.
        resposta = await cliente.put(f"{ROTA}/{ano}", json=CORPO, headers=cabecalho(tenant))

        assert resposta.status_code == 422, resposta.text


class TestPrecedenciaOficial:
    async def test_ano_com_referencia_oficial_e_recusado(self, cliente, tenant, sessao_db) -> None:
        resposta = await cliente.put(f"{ROTA}/2026", json=CORPO, headers=cabecalho(tenant))

        assert resposta.status_code == 409, resposta.text
        assert resposta.headers["content-type"].startswith("application/problem+json")
        erro = resposta.json()
        assert erro["codigo"] == "ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE"
        assert erro["retryable"] is False
        assert erro["ano"] == 2026
        definicao = CATALOGO[CodigoErro.ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE]
        assert erro["proxima_acao"] == definicao.proxima_acao
        assert (await cliente.get(f"{ROTA}/2026", headers=cabecalho(tenant))).status_code == 404
        assert await _eventos(sessao_db, tenant) == [], "recusa não grava nem audita gravação"

    async def test_registro_de_ano_que_ganhou_referencia_aparece_como_ignorado(
        self, cliente, tenant, monkeypatch
    ) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        # A Receita publica 2027 depois: a tabela oficial passa a valer e o registro fica sem uso.
        monkeypatch.setitem(
            rtc.TABELA_ALIQUOTAS,
            2027,
            rtc.AliquotaReferencia(
                ano=2027, cbs=Decimal("0.08"), ibs_uf=Decimal("0.0005"), ibs_mun=Decimal("0.0005")
            ),
        )

        lida = await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))

        assert lida.json()["ignorada_pela_referencia_oficial"] is True


class TestRemover:
    async def test_delete_remove_e_audita(self, cliente, tenant, sessao_db) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))

        resposta = await cliente.delete(f"{ROTA}/2027", headers=cabecalho(tenant))

        assert resposta.status_code == 204, resposta.text
        assert (await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))).status_code == 404
        eventos = await _eventos(sessao_db, tenant)
        assert [(e.acao, e.resultado) for e in eventos] == [
            ("aliquota_ibscbs.definir", "criado"),
            ("aliquota_ibscbs.remover", "removido"),
        ]
        assert eventos[1].detalhe == {
            "ano": "2027",
            "aliquota_cbs": "0.088",
            "aliquota_ibs": "0.001",
        }

    @pytest.mark.parametrize("metodo", ["get", "delete"])
    async def test_ausente_da_404_de_catalogo(self, cliente, tenant, metodo: str) -> None:
        resposta = await getattr(cliente, metodo)(f"{ROTA}/2028", headers=cabecalho(tenant))

        assert resposta.status_code == 404, resposta.text
        erro = resposta.json()
        assert erro["codigo"] == "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"
        assert erro["ano"] == 2028
        assert "PUT /v1/me/aliquotas-ibscbs/{ano}" in erro["proxima_acao"]


class TestIsolamentoEEscopo:
    async def test_outro_tenant_nao_le_nem_remove(self, cliente, tenant) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        outro = await _tenant(cliente, "aliquota-b")

        assert (await cliente.get(f"{ROTA}/2027", headers=cabecalho(outro))).status_code == 404
        assert (await cliente.delete(f"{ROTA}/2027", headers=cabecalho(outro))).status_code == 404
        # O do dono continua lá.
        assert (await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))).status_code == 200

    async def test_cada_tenant_tem_o_seu(self, cliente, tenant) -> None:
        outro = await _tenant(cliente, "aliquota-c")
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        diferente = {**CORPO, "aliquota_cbs": "0.05"}
        await cliente.put(f"{ROTA}/2027", json=diferente, headers=cabecalho(outro))

        meu = (await cliente.get(f"{ROTA}/2027", headers=cabecalho(tenant))).json()
        dele = (await cliente.get(f"{ROTA}/2027", headers=cabecalho(outro))).json()
        assert Decimal(meu["aliquota_cbs"]) == Decimal("0.088")
        assert Decimal(dele["aliquota_cbs"]) == Decimal("0.05")

    async def test_sem_chave_da_401(self, cliente) -> None:
        assert (await cliente.put(f"{ROTA}/2027", json=CORPO)).status_code == 401

    async def test_chave_so_de_leitura_le_mas_nao_grava(self, cliente, tenant) -> None:
        await cliente.put(f"{ROTA}/2027", json=CORPO, headers=cabecalho(tenant))
        rotacao = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["leitura"]}, headers=cabecalho(tenant)
        )
        assert rotacao.status_code == 200, rotacao.text
        leitura = {"X-API-Key": rotacao.json()["api_key"]}

        assert (await cliente.get(f"{ROTA}/2027", headers=leitura)).status_code == 200
        gravar = await cliente.put(f"{ROTA}/2027", json=CORPO, headers=leitura)
        assert gravar.status_code == 403
        assert gravar.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        apagar = await cliente.delete(f"{ROTA}/2027", headers=leitura)
        assert apagar.status_code == 403


class TestResolver:
    """Precedência sem HTTP: oficial → informada → nenhuma."""

    async def test_ano_oficial_nao_consulta_o_banco(self) -> None:
        class SemBanco:
            async def execute(self, *_a, **_k):
                raise AssertionError(
                    "ano com referência oficial não pode consultar alíquota informada"
                )

        fonte = await aliquotas.resolver(SemBanco(), uuid.uuid4(), 2026)

        assert fonte is not None
        assert fonte.origem == "oficial"
        assert fonte.informada is False
        assert (fonte.aliquota_cbs, fonte.aliquota_ibs) == (Decimal("0.0090"), Decimal("0.0010"))
        assert fonte.para_payload() == {
            "origem": "oficial",
            "ano": 2026,
            "aliquota_cbs": "0.0090",
            "aliquota_ibs": "0.0010",
            "fonte": rtc.TABELA_ALIQUOTAS[2026].fonte,
            "fonte_ato": None,
            "informado_por": None,
            "informada_em": None,
        }


async def _eventos(sessao_db, tenant: dict[str, Any]) -> list[AuditoriaEvento]:
    resultado = await sessao_db.execute(
        select(AuditoriaEvento)
        .where(
            AuditoriaEvento.tenant_id == uuid.UUID(tenant["id"]),
            AuditoriaEvento.recurso_tipo == "aliquota_ibscbs",
        )
        .order_by(AuditoriaEvento.criado_em)
    )
    return list(resultado.scalars().all())


def test_exemplo_da_cbs_informada_e_a_aliquota_publicada_de_2027() -> None:
    """A informada prevalece no cálculo: o exemplo copiado do contrato não pode ser uma estimativa antiga."""
    from app.assessment.schemas import AliquotaIbsCbsIn

    assert AliquotaIbsCbsIn.model_fields["aliquota_cbs"].examples == ["0.104"]
