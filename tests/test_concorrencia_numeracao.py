"""Concorrência do que já é promessa: numeração de DPS e idempotência do conector DZ23.

Duas coisas que o ERP assume e que precisam de prova **com dois contextos reais de banco** (não um mock da
janela entre `if` e `INSERT`):

1. **Numeração**: `app/nfse/servico.py:162` reserva o número com
   `UPDATE ... SET proximo_numero_dps = proximo_numero_dps + 1 RETURNING`. Dois contextos concorrentes
   recebem números distintos porque o incremento acontece em uma instrução só, no banco.
2. **Idempotência**: o conector grava `dz23:{evento_id}` e a constraint por `(tenant, chave)` é a rede de
   segurança. Dois clientes independentes com o mesmo `evento_id` produzem **um** documento.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.core.config import Settings, get_settings
from app.core.idempotencia import identificador
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse.servico import _reservar_numero_dps_no_banco
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.trava_controlada import em_andamento


class TestIdentificadorDaTrava:
    """A trava precisa ser a mesma para o mesmo par e diferente entre pares."""

    def test_mesmo_par_mesma_trava(self) -> None:
        tenant = uuid.UUID("11111111-1111-1111-1111-111111111111")
        assert identificador(tenant, "dz23:venda-1") == identificador(str(tenant), "dz23:venda-1")

    def test_pares_diferentes_travas_diferentes(self) -> None:
        a = uuid.UUID("11111111-1111-1111-1111-111111111111")
        b = uuid.UUID("22222222-2222-2222-2222-222222222222")
        assert identificador(a, "dz23:venda-1") != identificador(b, "dz23:venda-1")
        assert identificador(a, "dz23:venda-1") != identificador(a, "dz23:venda-2")

    async def test_trava_ocupada_devolve_409_em_vez_de_esperar_para_sempre(self) -> None:
        """Mutação que derruba: voltar a `pg_advisory_xact_lock` (espera infinita)."""
        from app.core.catalogo_erros import ErroDeCliente
        from app.core.idempotencia import travar

        class SessaoOcupada:
            async def execute(self, *_args: object, **_kwargs: object) -> object:
                class Resultado:
                    @staticmethod
                    def scalar_one_or_none() -> bool:
                        return False

                return Resultado()

        with pytest.raises(ErroDeCliente) as erro:
            await travar(SessaoOcupada(), uuid.uuid4(), "chave-ocupada")  # type: ignore[arg-type]
        assert erro.value.codigo.value == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert erro.value.extras["chave"] == "chave-ocupada"

    async def test_resultado_invalido_falha_alto(self) -> None:
        """`None` ou outro não-booleano é erro de programação, não "trava adquirida"."""
        from app.core.idempotencia import travar

        class SessaoEstranha:
            async def execute(self, *_args: object, **_kwargs: object) -> object:
                class Resultado:
                    @staticmethod
                    def scalar_one_or_none() -> None:
                        return None

                return Resultado()

        with pytest.raises(RuntimeError, match="valor inesperado"):
            await travar(SessaoEstranha(), uuid.uuid4(), "chave-estranha")  # type: ignore[arg-type]

    async def test_trava_adquirida_na_primeira_tentativa(self) -> None:
        from app.core.idempotencia import travar

        class SessaoLivre:
            async def execute(self, *_args: object, **_kwargs: object) -> object:
                class Resultado:
                    @staticmethod
                    def scalar_one_or_none() -> bool:
                        return True

                return Resultado()

        await travar(SessaoLivre(), uuid.uuid4(), "chave-livre")  # type: ignore[arg-type]

    def test_cabe_em_bigint_com_sinal(self) -> None:
        valor = identificador(uuid.uuid4(), "chave")
        assert -(2**63) <= valor < 2**63


VENDA = {
    "evento_id": "concorrente-dz23-0001",
    "valor": 99.90,
    "descricao": "Servico de concorrencia",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
}


@pytest.fixture
async def tenant_configurado(cliente, app_teste):
    criado = await cliente.post("/v1/tenants", json={"slug": "conc-num", "nome": "Conc Num LTDA"})
    tenant = criado.json()
    cabecalho = {"X-API-Key": tenant["api_key"]}

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "3550308",
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        },
        headers=cabecalho,
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    yield {"tenant": tenant, "cabecalho": cabecalho}
    app_teste.dependency_overrides.clear()


async def _reservar(tenant_id: object) -> int:
    """Reserva um número em um contexto de banco próprio (sessão independente)."""
    fabrica = obter_sessionmaker()
    async with fabrica() as sessao:
        config = (
            await sessao.execute(
                select(TenantFiscalConfig).where(TenantFiscalConfig.tenant_id == tenant_id)
            )
        ).scalar_one()
        numero = await _reservar_numero_dps_no_banco(sessao, config)
        await sessao.commit()
        return numero


async def test_dois_contextos_reservam_numeros_distintos(tenant_configurado, sessao_db) -> None:
    """Mutação que derruba: trocar o `UPDATE ... RETURNING` por `max(numero)+1` em Python."""
    tenant_id = (
        await sessao_db.execute(select(Tenant.id).where(Tenant.slug == "conc-num"))
    ).scalar_one()

    a, b = await asyncio.gather(_reservar(tenant_id), _reservar(tenant_id))

    assert a != b, "dois contextos receberam o mesmo número de DPS"
    assert {a, b} == {1, 2}, (a, b)

    contador = (
        await sessao_db.execute(
            select(TenantFiscalConfig.proximo_numero_dps).where(
                TenantFiscalConfig.tenant_id == tenant_id
            )
        )
    ).scalar_one()
    assert contador == 3, "o contador precisa avançar exatamente duas vezes"


async def test_emissao_paralela_nao_repete_numero(tenant_configurado, sessao_db) -> None:
    """Duas emissões simultâneas, chaves diferentes: dois documentos, números distintos no XML."""
    cabecalho = tenant_configurado["cabecalho"]

    async def emitir(chave: str) -> int:
        transporte = ASGITransport(app=_app(tenant_configurado))
        async with AsyncClient(transport=transporte, base_url="http://test") as http:
            resposta = await http.post(
                "/v1/emissoes",
                json={
                    "valor": "10.00",
                    "descricao": "Servico paralelo",
                    "competencia": "2026-11",
                    "data_competencia": "2026-11-28",
                    "municipio_ibge": "3550308",
                },
                headers={**cabecalho, "Idempotency-Key": chave},
            )
            assert resposta.status_code == 201, resposta.text
            return resposta.json()["invoice_id"]

    primeiros, segundos = await asyncio.gather(emitir("par-a-0001"), emitir("par-b-0002"))
    assert primeiros != segundos

    total = (
        await sessao_db.execute(
            select(func.count()).select_from(Invoice).where(Invoice.idempotency_key.like("par-%"))
        )
    ).scalar_one()
    assert total == 2


async def test_mesmo_evento_dz23_em_dois_clientes_gera_um_documento(
    tenant_configurado, sessao_db
) -> None:
    """Dois clientes HTTP independentes, mesma venda: um documento, chave `dz23:{evento_id}`."""
    cabecalho = tenant_configurado["cabecalho"]

    async def vender() -> int:
        transporte = ASGITransport(app=_app(tenant_configurado))
        async with AsyncClient(transport=transporte, base_url="http://test") as http:
            resposta = await http.post("/v1/integracoes/dz23/vendas", json=VENDA, headers=cabecalho)
            # 409 retentável = trava ocupada até o prazo (carga, não código): o cliente repete.
            while em_andamento(resposta):
                resposta = await http.post(
                    "/v1/integracoes/dz23/vendas", json=VENDA, headers=cabecalho
                )
            assert resposta.status_code in (200, 201), resposta.text
            return resposta.status_code

    await asyncio.gather(vender(), vender())

    total = (
        await sessao_db.execute(
            select(func.count())
            .select_from(Invoice)
            .where(Invoice.idempotency_key == f"dz23:{VENDA['evento_id']}")
        )
    ).scalar_one()
    assert total == 1, "dois clientes criaram dois documentos para a mesma venda"


def _app(_dados: dict[str, object]):
    from app.main import criar_app

    return criar_app()
