"""Procuração: os estados que permitem e os que barram, com a data de emissão no centro.

A regra que este arquivo prende: **certificado válido não é autorização para emitir em nome de outro CNPJ**. A
procuração é o que autoriza — e ela tem vigência, começo e revogação.

Cada teste aqui corresponde a uma forma de alguém tentar emitir sem poder: sem procuração, com procuração vencida,
com procuração que ainda não começou, com procuração revogada, e com procuração **sem prazo** (que parece uma
procuração eterna e não é prova de nada).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from app.db.models.procuracao import Procuracao
from app.nfse.procuracao import PERMITIDAS, ResultadoProcuracao, SituacaoProcuracao, avaliar

OUTORGANTE = "11222333000181"
PROCURADOR = "44555666000177"
EMISSAO = date(2026, 12, 10)


def procuracao(
    *,
    outorgante: str = OUTORGANTE,
    procurador: str = PROCURADOR,
    valida_de: date | None = None,
    valida_ate: date | None = date(2027, 12, 31),
    revogada_em: datetime | None = None,
    tipo: str = "nfse_nacional",
) -> Procuracao:
    return Procuracao(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        outorgante_cnpj=outorgante,
        procurador_cnpj=procurador,
        tipo=tipo,
        valida_de=valida_de,
        valida_ate=valida_ate,
        revogada_em=revogada_em,
        fonte_id="F-NFSE-GUIA-PROCURACAO-1.4",
    )


class TestTitular:
    def test_certificado_do_proprio_emitente(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=OUTORGANTE, procuracoes=(), data_emissao=EMISSAO
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR
        assert resultado.permite is True
        assert "não há representação" in resultado.motivo

    def test_titular_ignora_procuracao_registrada(self) -> None:
        """Ter procuração não muda o caso normal: quem assina é o próprio emitente."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=OUTORGANTE,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR

    def test_cnpj_formatado_e_normalizado(self) -> None:
        resultado = avaliar(
            outorgante="11.222.333/0001-81",
            procurador="11222333000181",
            procuracoes=(),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR


class TestVigente:
    def test_dentro_da_vigencia_permite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=date(2027, 12, 31)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE
        assert resultado.permite is True
        assert resultado.procuracao_id is not None
        assert "2027-12-31" in resultado.motivo

    def test_ultimo_dia_ainda_permite(self) -> None:
        """`valida_ate` é inclusivo: no dia do vencimento ainda vale."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=EMISSAO),),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    def test_primeiro_dia_permite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=EMISSAO),),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    def test_renovacao_usa_a_mais_recente(self) -> None:
        antiga = procuracao(valida_ate=date(2026, 6, 30))
        nova = procuracao(valida_de=date(2026, 7, 1), valida_ate=date(2027, 12, 31))
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(nova, antiga),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE
        assert "2027-12-31" in resultado.motivo

    def test_exigir_permite_nao_levanta(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        resultado.exigir_permite()

    def test_permitidas_e_o_conjunto_de_sucesso(self) -> None:
        assert {SituacaoProcuracao.TITULAR, SituacaoProcuracao.VIGENTE} == PERMITIDAS


class TestAusente:
    def test_sem_procuracao_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=PROCURADOR, procuracoes=(), data_emissao=EMISSAO
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE
        assert resultado.permite is False
        assert "Portal de Serviços" in resultado.motivo

    def test_procuracao_de_outro_par_nao_serve(self) -> None:
        """Procuração existe, mas é de outro outorgante: não vale como se fosse desta."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(outorgante="99988877000166"),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE

    def test_procuracao_de_outro_procurador_nao_serve(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(procurador="99988877000166"),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE

    def test_exigir_permite_levanta(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=PROCURADOR, procuracoes=(), data_emissao=EMISSAO
        )
        with pytest.raises(ValueError, match="não há procuração"):
            resultado.exigir_permite()


class TestVencida:
    def test_depois_da_data_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=date(2026, 11, 30)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VENCIDA
        assert resultado.permite is False
        assert "venceu em 2026-11-30" in resultado.motivo

    def test_sem_data_de_termino_e_vencida(self) -> None:
        """Procuração sem prazo parece eterna; tratar como vencida é o único jeito de não inventar vigência."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=None),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VENCIDA
        assert resultado.permite is False
        assert "sem prazo" in resultado.motivo

    def test_data_de_emissao_manda_nao_a_de_hoje(self) -> None:
        """Emitir com data retroativa exige conferir a vigência naquela data, não em hoje."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=date(2026, 6, 1), valida_ate=date(2026, 8, 31)),),
            data_emissao=date(2026, 7, 15),
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE


class TestAindaNaoVigente:
    def test_antes_do_inicio_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=date(2027, 1, 1)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AINDA_NAO_VIGENTE
        assert resultado.permite is False
        assert "2027-01-01" in resultado.motivo


class TestRevogada:
    def test_revogada_nao_emite_mesmo_dentro_da_vigencia(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(revogada_em=datetime(2026, 11, 1, tzinfo=UTC)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA
        assert resultado.permite is False
        assert "revogada em 2026-11-01" in resultado.motivo

    def test_revogada_vence_a_renovacao_mais_recente(self) -> None:
        """Revogação da mais recente não pode ser contornada por uma anterior ainda válida."""
        antiga = procuracao(valida_ate=date(2026, 12, 31))
        recente = procuracao(
            valida_de=date(2026, 11, 1),
            valida_ate=date(2027, 12, 31),
            revogada_em=datetime(2026, 11, 20, tzinfo=UTC),
        )
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(antiga, recente),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA


class TestResultado:
    def test_campos_do_resultado(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        assert isinstance(resultado, ResultadoProcuracao)
        assert resultado.outorgante == OUTORGANTE
        assert resultado.procurador == PROCURADOR


class TestPersistencia:
    """O modelo da migration 0024 grava, consulta, revoga e isola por tenant."""

    async def test_grava_e_le(self, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = await sessao_db.scalar(
            select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
        )
        assert tenant is not None
        registro = procuracao()
        registro.tenant_id = tenant.id
        sessao_db.add(registro)
        await sessao_db.commit()

        lido = await sessao_db.scalar(select(Procuracao).where(Procuracao.tenant_id == tenant.id))
        assert lido is not None
        assert lido.outorgante_cnpj == OUTORGANTE
        assert lido.fonte_id == "F-NFSE-GUIA-PROCURACAO-1.4"
        assert lido.tipo == "nfse_nacional"
        assert lido.created_at is not None

        # E a decisão usa o registro que veio do banco.
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(lido,),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    async def test_revogacao_impede(self, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = await sessao_db.scalar(
            select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
        )
        assert tenant is not None
        registro = procuracao()
        registro.tenant_id = tenant.id
        sessao_db.add(registro)
        await sessao_db.commit()

        registro.revogada_em = datetime(2026, 12, 1, tzinfo=UTC)
        await sessao_db.commit()
        await sessao_db.refresh(registro)

        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(registro,),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA
