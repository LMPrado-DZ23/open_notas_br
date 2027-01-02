"""Concorrência na idempotência: repetição sequencial e simultaneidade.

A garantia contra duas notas para o mesmo `Idempotency-Key` tem duas camadas:

1. **advisory lock** por (tenant, chave), adquirido antes de consultar — evita a corrida;
2. **constraint** `uq_invoices_tenant_idempotency_key` — rede de segurança se a camada 1 falhar.

Histórico: até 2026-11-27 o caso simultâneo **não estava provado** — o teste levantava
`MissingGreenlet` dentro de `do_ping`/`_handle_exception` do driver, e o docstring dizia que
investigar exigiria um harness próprio. A investigação mostrou que **não era artefato de teste**:
sem a trava, as duas requisições passavam pela checagem, as duas inseriam, e a recuperação do
`IntegrityError` estourava com `MissingGreenlet` — o cliente recebia **500** num caminho que
deveria ser 200 (auditoria §55). O caso agora está coberto e passa.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.api.v1 import emissoes
from app.core import idempotencia
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.models.invoice import Invoice
from sqlalchemy import func, select

from tests.test_fase2_certificado import SENHA, gerar_pfx

CORPO = {
    "valor": "10.00",
    "descricao": "Servico de teste de idempotencia",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "municipio_ibge": "5200258",
}
CHAVE = "concorrente-0001-abcd"


@pytest.fixture
async def pronto(cliente, app_teste):
    criado = await cliente.post("/v1/tenants", json={"slug": "conc-1", "nome": "Concorrencia LTDA"})
    tenant = criado.json()
    cabecalho = {"X-API-Key": tenant["api_key"]}

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "5200258",
            "regime_inicio": "2020-01-01",
            "uf": "GO",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010501",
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
    yield {"cabecalho": cabecalho, "tenant": tenant}
    app_teste.dependency_overrides.clear()


class TestRepeticaoSequencial:
    """O caminho que o cliente faz quando repete: 201 e depois 200, uma fatura só."""

    async def test_envio_repetido_nao_cria_segunda_fatura(self, cliente, pronto, sessao_db) -> None:
        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": CHAVE}

        primeira = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        segunda = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)

        assert primeira.status_code == 201, primeira.text
        assert segunda.status_code == 200, segunda.text
        assert primeira.json()["invoice_id"] == segunda.json()["invoice_id"], (
            "cliente recebeu dois documentos"
        )
        assert segunda.json().get("ja_existia") is True

        total = (
            await sessao_db.execute(
                select(func.count()).select_from(Invoice).where(Invoice.idempotency_key == CHAVE)
            )
        ).scalar_one()
        assert total == 1

    async def test_chaves_diferentes_criam_faturas_diferentes(
        self, cliente, pronto, sessao_db
    ) -> None:
        a = await cliente.post(
            "/v1/emissoes",
            json=CORPO,
            headers={**pronto["cabecalho"], "Idempotency-Key": "chave-a-0001"},
        )
        b = await cliente.post(
            "/v1/emissoes",
            json=CORPO,
            headers={**pronto["cabecalho"], "Idempotency-Key": "chave-b-0002"},
        )
        assert a.status_code == 201, a.text
        assert b.status_code == 201, b.text
        assert a.json()["invoice_id"] != b.json()["invoice_id"]

        # A constraint é por (tenant, chave): chaves distintas não colidem.
        total = (
            await sessao_db.execute(
                select(func.count())
                .select_from(Invoice)
                .where(Invoice.idempotency_key.in_(["chave-a-0001", "chave-b-0002"]))
            )
        ).scalar_one()
        assert total == 2


class TestConstraint:
    """A segunda camada, com a sessão real: o rollback expira o tenant, e a recuperação ainda o usa."""

    @pytest.mark.parametrize(("apagada", "status"), [(False, 200), (True, 409)])
    async def test_a_fatura_de_outra_transacao_e_recuperada(
        self, cliente, pronto, monkeypatch, apagada, status
    ) -> None:
        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": CHAVE}
        primeira = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        assert primeira.status_code == 201, primeira.text
        original = emissoes._buscar_por_idempotencia
        buscas: list[str] = []

        async def busca(*args):
            buscas.append(args[2])
            return None if apagada or len(buscas) == 1 else await original(*args)

        monkeypatch.setattr(emissoes, "_buscar_por_idempotencia", busca)
        segunda = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        assert (segunda.status_code, len(buscas)) == (status, 2), segunda.text
        if not apagada:
            assert segunda.json()["invoice_id"] == primeira.json()["invoice_id"]


class TestSimultaneidade:
    """Duas requisições **ao mesmo tempo** com a mesma `Idempotency-Key`.

    O docstring deste arquivo dizia que este caso não estava provado por causa de um
    `MissingGreenlet` em `do_ping` do pool. Um erro de pool em requisições concorrentes pode ser
    do harness de teste **ou** do produto — e a diferença importa: em produção o cliente repete
    em rede instável, e duas notas para o mesmo pedido é o pior defeito possível aqui.
    """

    async def test_duas_requisicoes_simultaneas_criam_uma_fatura(
        self, cliente, pronto, sessao_db
    ) -> None:
        import asyncio

        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": "simultanea-0001"}

        respostas = await asyncio.gather(
            cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho),
            cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho),
            return_exceptions=True,
        )

        codigos = [r.status_code if hasattr(r, "status_code") else repr(r) for r in respostas]
        assert all(not isinstance(r, BaseException) for r in respostas), (
            f"requisicao concorrente estourou: {codigos}"
        )

        # Uma cria (201). A outra reaproveita (200) se pegou a trava depois do commit, ou recebe o 409
        # retentável se a trava ficou ocupada até o prazo — qual dos dois depende da carga, não do código.
        # Nenhuma pode ser 5xx, e repetir o 409 (enquanto a trava estiver ocupada) devolve a mesma fatura.
        from tests.trava_controlada import em_andamento

        criadas = [r for r in respostas if r.status_code == 201]
        assert len(criadas) == 1, codigos
        outra = next(r for r in respostas if r is not criadas[0])
        while em_andamento(outra):
            outra = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        assert outra.status_code == 200, outra.text
        assert outra.json()["invoice_id"] == criadas[0].json()["invoice_id"]

        total = (
            await sessao_db.execute(
                select(func.count())
                .select_from(Invoice)
                .where(Invoice.idempotency_key == "simultanea-0001")
            )
        ).scalar_one()
        assert total == 1, "duas faturas para o mesmo Idempotency-Key"


class TestPayloadDivergente:
    """Mesma `Idempotency-Key`, corpo diferente: 409, não 200 silencioso (§57).

    Sem isto, o cliente que pede R$ 100 com a chave de um pedido de R$ 50 recebia de volta a nota
    de R$ 50 com `ja_existia: true` — e acharia que emitiu o que pediu. Em documento fiscal, isso é
    divergência de escrituração.
    """

    async def test_corpo_diferente_vira_409(self, cliente, pronto, sessao_db) -> None:
        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": "divergente-0001"}

        primeira = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        assert primeira.status_code == 201, primeira.text

        outro = {**CORPO, "valor": "99.00", "descricao": "Outro servico, mesmo pedido"}
        segunda = await cliente.post("/v1/emissoes", json=outro, headers=cabecalho)

        assert segunda.status_code == 409, segunda.text
        assert "corpo diferente" in segunda.json()["detail"]
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

        # E a fatura original continua sendo a única, com o valor original.
        total = (
            await sessao_db.execute(
                select(func.count())
                .select_from(Invoice)
                .where(Invoice.idempotency_key == "divergente-0001")
            )
        ).scalar_one()
        assert total == 1

    async def test_corpo_identico_continua_200(self, cliente, pronto) -> None:
        cabecalho = {**pronto["cabecalho"], "Idempotency-Key": "identico-0001"}

        primeira = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)
        segunda = await cliente.post("/v1/emissoes", json=CORPO, headers=cabecalho)

        assert primeira.status_code == 201
        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert primeira.json()["invoice_id"] == segunda.json()["invoice_id"]


class TestPrazoDaTrava:
    """O prazo com relógio próprio: nem 409 na primeira tentativa ocupada, nem espera além de `ESPERA_MAXIMA_S`."""

    @staticmethod
    def _ocupada_ate(monkeypatch: pytest.MonkeyPatch, libera_em: float):
        relogio = SimpleNamespace(agora=100.0, esperas=[])

        async def dormir(segundos: float) -> None:
            relogio.esperas.append(segundos)
            relogio.agora += segundos

        async def execute(*_: object) -> SimpleNamespace:
            livre = relogio.agora >= 100.0 + libera_em
            return SimpleNamespace(scalar_one_or_none=lambda: livre)

        laco = SimpleNamespace(time=lambda: relogio.agora)
        monkeypatch.setattr(
            idempotencia,
            "asyncio",
            SimpleNamespace(get_running_loop=lambda: laco, sleep=dormir),
        )
        return SimpleNamespace(execute=execute), relogio

    async def test_espera_a_outra_terminar_dentro_do_prazo(self, monkeypatch) -> None:
        sessao, relogio = self._ocupada_ate(monkeypatch, libera_em=4.0)
        await idempotencia.travar(sessao, "t", "chave")
        assert relogio.agora == pytest.approx(104.0, abs=0.11)
        assert max(relogio.esperas) == idempotencia.INTERVALO_S

    async def test_desiste_no_prazo_com_erro_repetivel(self, monkeypatch) -> None:
        sessao, relogio = self._ocupada_ate(monkeypatch, libera_em=60.0)
        with pytest.raises(ErroDeCliente) as erro:
            await idempotencia.travar(sessao, "t", "chave")
        assert erro.value.codigo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO
        assert relogio.agora == pytest.approx(100.0 + idempotencia.ESPERA_MAXIMA_S)
