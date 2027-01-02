"""Ramos de rota e serviço com estado já existente: nada é duplicado e nada é inventado.

Os testes aqui cobrem o caminho em que **a fatura já existe** (retry do parceiro, lote
reprocessado, segunda chamada) e o caminho em que um campo opcional do erro não veio.
Regra comum: reaproveitar o registro existente em vez de criar outro, e não acrescentar
texto que o erro não trouxe.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.api.v1 import certificados as rota_certificados
from app.api.v1 import emissoes, integracoes
from app.batches import service as batches
from app.batches.csv import LinhaLote
from app.certificates.service import _sobrescrever_envelope
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import Invoice

from tests.test_emissoes_ramos import SessaoFalsa, entrada, settings_mock, tenant_falso


# ----------------------------------------------------------------------
# Certificado — saúde sem validade conhecida
# ----------------------------------------------------------------------
class TestSaudeSemValidade:
    async def test_sem_validade_nao_avisa_nada(self, monkeypatch) -> None:
        """Registro sem `valido_ate` (importado de outro sistema, por exemplo) não calcula
        dias nem inventa aviso: `dias_restantes` nulo e `aviso` nulo, mas `existe=True`."""

        async def ativo(db, tenant_id):
            return SimpleNamespace(
                id=uuid.uuid4(),
                apelido="importado",
                cnpj="11222333000181",
                subject_cn="EMPRESA IMPORTADA LTDA",
                emissor="ICP-Brasil",
                numero_serie="1A2B",
                valido_de=None,
                valido_ate=None,
                fingerprint_sha256="f" * 64,
                ativo=True,
                created_at=datetime.now(UTC),
            )

        monkeypatch.setattr(rota_certificados.service, "ativo", ativo)

        saida = await rota_certificados.saude_certificado(tenant_falso(), SessaoFalsa())

        assert saida.existe is True
        assert saida.dias_restantes is None
        assert saida.aviso is None
        assert saida.expirado is False


# ----------------------------------------------------------------------
# Emissão — rota bloqueada sem pendência
# ----------------------------------------------------------------------
class TestRotaBloqueada:
    async def test_sem_pendencia_nao_acrescenta_sufixo(self, monkeypatch) -> None:
        """`RotaNaoPermitida` sem `pendencia` chega ao cliente sem o sufixo "Pendência:" —
        nada de frase pendurada com dois-pontos e nada depois."""

        async def levantar(*_a, **_k):
            raise emissoes.emissao_service.RotaNaoPermitida("município não aderente")

        monkeypatch.setattr(emissoes.emissao_service, "emitir", levantar)

        with pytest.raises(emissoes.HTTPException) as erro:
            await emissoes.emitir(
                entrada(idempotency_key="idem-ramo-01"),
                idempotency_key="idem-ramo-01",
                tenant=tenant_falso(),
                db=SessaoFalsa(),
                settings=settings_mock(),
            )

        assert erro.value.status_code == 422
        assert erro.value.detail == "município não aderente"


# ----------------------------------------------------------------------
# Integração de parceiro — fatura pendente reaproveitada
# ----------------------------------------------------------------------
class _SessaoComAnterior:
    """Sessão que devolve sempre a mesma fatura na consulta de idempotência."""

    def __init__(self, anterior: Invoice) -> None:
        self._anterior = anterior
        self.ordem: list[str] = []
        self.adicionados: list[object] = []
        self.flushes = 0
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, consulta: object = None, *_a: object, **_k: object):
        # A rota pega a trava antes de consultar a existência. O dublê separa as duas chamadas para o
        # teste poder provar a ordem, e devolve `True` só para a trava.
        if "pg_try_advisory_xact_lock" in str(consulta):
            self.ordem.append("trava")
            return _Resultado(True)
        self.ordem.append("consulta")
        return _Resultado(self._anterior)

    def add(self, objeto: object) -> None:
        self.adicionados.append(objeto)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class _Resultado:
    def __init__(self, item: object) -> None:
        self._item = item

    def scalars(self):
        return self

    def first(self):
        return self._item

    def scalar_one_or_none(self) -> object:
        return self._item


def _fatura_pendente(tenant_id: uuid.UUID, *, competencia: str = "2026-11") -> Invoice:
    return Invoice(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        idempotency_key="dz23:venda-ramo",
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=AmbienteFiscal.HOMOLOGACAO,  # o padrão da coluna, que sem banco não se aplica
        valor_servico="150.50",
        descricao_servico="Corte + barba",
        competencia=competencia,
        tomador_nome="Ana Silva",
        tomador_documento="11144477735",
    )


class TestIntegracaoReaproveita:
    async def test_fatura_pendente_e_reusada_sem_criar_outra(self, monkeypatch) -> None:
        """Retry do parceiro com a fatura ainda pendente reaproveita a mesma linha: nada de
        `add`/`flush`, e a nota é emitida sobre a fatura original (mesmo `invoice_id`)."""
        tenant = tenant_falso()
        anterior = _fatura_pendente(tenant.id)
        db = _SessaoComAnterior(anterior)

        async def emitir(sessao, tenant_, invoice, *, adapter):
            assert invoice is anterior, "a fatura existente precisa ser a usada"
            return SimpleNamespace(chave="3" * 44)

        monkeypatch.setattr(integracoes.emissao_service, "emitir", emitir)

        saida, codigo = await integracoes._processar(
            "dz23",
            {
                "evento_id": "venda-ramo",
                "valor": 150.5,
                "descricao": "Corte + barba",
                "competencia": "2026-11",
                "data_competencia": "2026-11-28",
                "cliente": {"nome": "Ana Silva", "documento": "11144477735"},
            },
            tenant,
            db,  # type: ignore[arg-type]
            settings_mock(),
            {},
        )

        assert db.adicionados == [] and db.flushes == 0
        assert codigo == integracoes.HTTP_201
        assert saida.invoice_id == str(anterior.id)
        assert saida.ja_existia is False
        assert saida.status == StatusFatura.PENDENTE.value


# ----------------------------------------------------------------------
# Lote — linha com fatura pendente reaproveitada
# ----------------------------------------------------------------------
class TestLoteReaproveita:
    async def test_linha_com_fatura_pendente_nao_cria_outra(self) -> None:
        """Reprocessar lote com fatura pendente usa a existente: `add`/`flush` da fatura não
        acontecem (o flush duplicaria a linha e quebraria a chave de idempotência)."""
        tenant = tenant_falso()
        anterior = _fatura_pendente(tenant.id)
        sessao = _SessaoComAnterior(anterior)

        class EmissaoFalsa:
            async def emitir(self, sessao_, tenant_, invoice, *, adapter=None):
                assert invoice is anterior
                return SimpleNamespace(chave="4" * 44)

        desfecho = await batches._processar_linha(
            sessao,  # type: ignore[arg-type]
            tenant,
            LinhaLote(
                numero_linha=1,
                idempotency_key="dz23:venda-ramo",
                valor=Decimal("150.50"),
                descricao="Corte + barba",
                competencia="2026-11",
                data_competencia="2026-11-28",
                tomador_nome="Ana Silva",
                tomador_documento="11144477735",
            ),
            emissao_service=EmissaoFalsa(),
            adapter=None,
            interrompido=False,
        )

        assert sessao.adicionados == [] and sessao.flushes == 0
        assert desfecho["status"] == "autorizado"
        assert desfecho["invoice_id"] == str(anterior.id)
        assert desfecho["chave"] == "4" * 44


# ----------------------------------------------------------------------
# Remoção de certificado — envelope incompleto
# ----------------------------------------------------------------------
class TestSobrescreverEnvelope:
    def test_registro_sem_pfx_nao_ganha_envelope(self) -> None:
        """Registro legado sem `pfx_selado` não recebe envelope inventado; a senha selada
        continua sendo sobrescrita com bytes aleatórios do mesmo tamanho."""
        senha = b"senha-selada-antiga"
        registro = SimpleNamespace(pfx_selado=None, senha_selada=senha)

        _sobrescrever_envelope(registro)  # type: ignore[arg-type]

        assert registro.pfx_selado is None
        assert registro.senha_selada is not None
        assert len(registro.senha_selada) == len(senha)
        assert registro.senha_selada != senha
