"""Apuração por competência e emissão de guia — com dublês, sem banco.

Duas regras fiscais que só o teste protege:

1. **só documento autorizado entra na apuração** — o filtro tem que estar na consulta, não presumido;
2. **falha ao gerar guia marca a apuração como FALHOU** — sem isso, a apuração fica "ABERTA" sem guia,
   e o cliente acha que tem boleto.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.assessment import service
from app.assessment.providers import ErroDeGuia, Guia
from app.db.models.enums import AmbienteFiscal, ProvedorGuia, StatusApuracao
from app.db.models.ops import TaxAssessment


class ResultadoTrava:
    """Resultado da trava: `scalar_one_or_none()` devolve True (trava adquirida)."""

    def scalar_one_or_none(self) -> bool:
        return True


class ResultadoFalso:
    def __init__(self, itens: list) -> None:
        self._itens = itens

    def scalars(self) -> ResultadoFalso:
        return self

    def first(self):
        return self._itens[0] if self._itens else None

    def all(self) -> list:
        return self._itens


class SessaoFila:
    """Devolve resultados na ordem em que as consultas são feitas."""

    def __init__(self, *lotes: list) -> None:
        self._fila = list(lotes)
        self.adicionados: list = []
        self.flushes = 0

    def add(self, objeto: object) -> None:
        self.adicionados.append(objeto)

    async def flush(self) -> None:
        self.flushes += 1

    async def execute(self, consulta: object, *args, **kwargs) -> ResultadoFalso:
        # A consolidação pega a trava `pg_try_advisory_xact_lock` antes da primeira consulta;
        # ela vem com parâmetros e não consome a fila de resultados.
        if args or kwargs:
            return ResultadoTrava()
        return ResultadoFalso(self._fila.pop(0) if self._fila else [])


class TestValidarCompetencia:
    @pytest.mark.parametrize("valor", ["2026-11", "2026-01", "2100-12"])
    def test_aceita_aaaa_mm(self, valor: str) -> None:
        assert service.validar_competencia(valor) == valor

    @pytest.mark.parametrize("valor", ["2026/11", "2026-1", "26-11", "", "2026-13", "1999-01"])
    def test_recusa_formato_ou_faixa(self, valor: str) -> None:
        with pytest.raises(service.CompetenciaInvalida):
            service.validar_competencia(valor)

    def test_recusa_texto_que_nao_e_numero(self) -> None:
        with pytest.raises(service.CompetenciaInvalida):
            service.validar_competencia("20xx-11")


class TestCompetenciaDe:
    def test_usa_data_informada(self) -> None:
        assert service.competencia_de(date(2026, 3, 15)) == "2026-03"

    def test_padrao_e_hoje(self) -> None:
        assert len(service.competencia_de()) == 7


class TestAliquotaIss:
    async def test_sem_configuracao_devolve_none(self) -> None:
        assert await service._aliquota_iss(SessaoFila([]), uuid.uuid4(), "homologacao") is None

    async def test_configuracao_sem_aliquota_devolve_none(self) -> None:
        config = SimpleNamespace(aliquota_iss=None)

        assert (
            await service._aliquota_iss(SessaoFila([config]), uuid.uuid4(), "homologacao") is None
        )

    async def test_aliquota_vira_decimal(self) -> None:
        config = SimpleNamespace(aliquota_iss="0.05")

        aliquota = await service._aliquota_iss(SessaoFila([config]), uuid.uuid4(), "homologacao")

        assert aliquota == Decimal("0.05")


def _fatura(valor: str = "100.00", desconto: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), valor_servico=valor, valor_desconto=desconto, payload=None
    )


def _calculo(valor_total: Decimal, erros: list[str] | None = None) -> SimpleNamespace:
    """Dublê do `ResultadoIbsCbs`: o que a apuração lê dele (total, validade e motivo)."""
    erros = erros or []
    return SimpleNamespace(valor_total=valor_total, valido=not erros, erros=erros)


def _aliquota_informada() -> SimpleNamespace:
    """Dublê de `TenantAliquotaIbsCbs` como o banco devolve (Numeric(7, 6))."""
    return SimpleNamespace(
        ano=2028,
        aliquota_cbs=Decimal("0.088000"),
        aliquota_ibs=Decimal("0.001000"),
        fonte_ato="LC 214/2025, art. 294, III, a",
        informado_por="pref1234",
        updated_at=datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
    )


def _apuracao() -> TaxAssessment:
    return TaxAssessment(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        competencia="2026-11",
        provedor=ProvedorGuia.MAN,
        total_servicos="0",
        total_iss="0",
        total_tributos="0",
        quantidade_documentos=0,
        status=StatusApuracao.ABERTA,
        payload={},
    )


class TestConsolidar:
    async def test_soma_servicos_e_calcula_iss(self, monkeypatch) -> None:
        faturas = [_fatura("100.00"), _fatura("50.00", "10.00")]
        config = SimpleNamespace(aliquota_iss="0.05")
        sessao = SessaoFila(faturas, [config], [])

        monkeypatch.setattr(
            service,
            "calcular_ibscbs",
            lambda base, ano_fato_gerador: _calculo(Decimal("1.00")),
        )

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2026-11",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        assert apuracao.total_servicos == Decimal("150.00")
        assert apuracao.total_iss == Decimal("7.00")  # 5,00 + 2,00 (base 40,00)
        assert apuracao.quantidade_documentos == 2
        assert apuracao.status == StatusApuracao.FECHADA
        assert sessao.adicionados == [apuracao]

    @pytest.mark.parametrize("config", [[], [SimpleNamespace(aliquota_iss=None)]])
    async def test_sem_aliquota_de_iss_deixa_pendente_sem_zero_falso(
        self, monkeypatch, config: list
    ) -> None:
        # Sem configuração fiscal, ou com ela e sem `aliquota_iss`: o ISS é indeterminado, não zero. O IBS/CBS
        # tem o ISS na base, então também não é calculado — o motor não pode ser chamado com ISS inventado.
        def nao_pode_chamar(base, ano_fato_gerador):
            raise AssertionError("motor chamado com ISS que não foi apurado")

        monkeypatch.setattr(service, "calcular_ibscbs", nao_pode_chamar)
        primeira, segunda = _fatura("100.00"), _fatura("50.00", "10.00")
        sessao = SessaoFila([primeira, segunda], config, [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_iss is None, "0,00 seria lido como ISS apurado"
        assert apuracao.total_tributos is None
        assert apuracao.total_servicos == Decimal("150.00")
        assert apuracao.quantidade_documentos == 2
        detalhe = (
            "alíquota de ISS não configurada para o município do tenant no ambiente homologacao: o ISS da "
            "fatura é indeterminado, e o IBS/CBS (que tem o ISS na base) não foi calculado; informe "
            "`aliquota_iss` em PUT /v1/me/config-fiscal e consolide de novo"
        )
        assert apuracao.payload["pendencias"] == [
            {"fatura_id": str(f.id), "codigo": "ALIQUOTA_ISS_AUSENTE", "detalhe": detalhe}
            for f in (primeira, segunda)
        ]
        assert apuracao.payload["avisos"] == [
            f"fatura {f.id}: {detalhe}" for f in (primeira, segunda)
        ]
        assert apuracao.payload["aliquota_iss"] is None

    async def test_aliquota_de_iss_zero_configurada_calcula_e_fecha(self) -> None:
        # Zero configurado é valor legítimo (isenção), não ausência: o motor real calcula e a apuração fecha.
        # Numeric(6, 4) volta do banco como 0.0000, que é falso em Python.
        sessao = SessaoFila([_fatura("1000.00")], [SimpleNamespace(aliquota_iss="0.0000")], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.status == StatusApuracao.FECHADA
        assert apuracao.total_iss == Decimal("0.00")
        # Base 1000,00 (sem ISS a deduzir): CBS 0,90% = 9,00 e IBS 0,10% = 1,00.
        assert apuracao.total_tributos == Decimal("10.00")
        assert apuracao.payload["pendencias"] == []
        assert apuracao.payload["avisos"] == []
        assert apuracao.payload["aliquota_iss"] == "0.0000"

    async def test_sem_aliquota_de_iss_base_negativa_aponta_o_dado(self) -> None:
        # O dado inválido vem antes da configuração: a fatura de desconto acima do valor diz BASE-NEGATIVA
        # (é erro com qualquer alíquota), a outra diz que falta a alíquota de ISS.
        boa, negativa = _fatura("100.00"), _fatura("100.00", "120.00")
        sessao = SessaoFila([boa, negativa], [], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert [(p["fatura_id"], p["codigo"]) for p in apuracao.payload["pendencias"]] == [
            (str(boa.id), "ALIQUOTA_ISS_AUSENTE"),
            (str(negativa.id), "CALCULO_TRIBUTARIO_INVALIDO"),
        ]
        assert (apuracao.total_iss, apuracao.total_tributos) == (None, None)

    async def test_sem_aliquota_de_iss_e_sem_fatura_fecha_zerada(self) -> None:
        # Competência vazia continua como antes: nada a apurar, nada indeterminado.
        sessao = SessaoFila([], [], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-05", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.status == StatusApuracao.FECHADA
        assert (apuracao.total_iss, apuracao.total_tributos) == (Decimal("0.00"), Decimal("0.00"))
        assert apuracao.payload["avisos"] == []
        assert apuracao.payload["pendencias"] == []

    async def test_erro_de_calculo_generico_deixa_pendente_e_nao_derruba(self, monkeypatch) -> None:
        from app.tax.rtc import ErroCalculoTributario

        def calcular(base, ano_fato_gerador):
            raise ErroCalculoTributario("alíquota de CBS fora da faixa 0..1: 2")

        fatura = _fatura()
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [])
        monkeypatch.setattr(service, "calcular_ibscbs", calcular)

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2026-11",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        # Fatura fora da soma é total subdeclarado: pendência, como a falta de referência.
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None
        assert apuracao.payload["pendencias"] == [
            {
                "fatura_id": str(fatura.id),
                "codigo": "CALCULO_TRIBUTARIO_INVALIDO",
                "detalhe": "alíquota de CBS fora da faixa 0..1: 2",
            }
        ]
        # O aviso da fatura continua.
        assert apuracao.payload["avisos"] == [
            f"fatura {fatura.id}: alíquota de CBS fora da faixa 0..1: 2"
        ]

    async def test_valor_de_servico_zero_com_motor_real_deixa_pendente(self) -> None:
        # Sem monkeypatch: o motor real recusa valor de serviço zero (ErroCalculoTributario).
        boa, zerada = _fatura("100.00"), _fatura("0.00")
        sessao = SessaoFila([boa, zerada], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2026-11",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        # A fatura boa (0,96 de IBS/CBS em 2026) não vira total: a soma estaria incompleta.
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None
        [pendencia] = apuracao.payload["pendencias"]
        assert pendencia["fatura_id"] == str(zerada.id)
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        assert "maior que zero" in pendencia["detalhe"]

    async def test_competencia_2028_registra_pendencia_sem_inventar_tributo(self) -> None:
        # Sem monkeypatch: o motor real, com a tabela que tem número oficial hoje (2026 e 2027).
        fatura = _fatura("1000.00")
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2028-01",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        # Sem alíquota de referência a apuração NÃO fecha: zero de tributo leria como valor apurado.
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None
        assert apuracao.total_iss == Decimal("50.00")
        assert apuracao.payload["ano_fato_gerador"] == 2028
        # A pendência aponta o caminho da apuração (a alíquota informada), não o parâmetro do simulador.
        detalhe = (
            "não há alíquota de referência oficial nem alíquota informada pelo contribuinte para 2028; "
            "grave-as com o ato que as sustenta em PUT /v1/me/aliquotas-ibscbs/2028 e consolide de novo"
        )
        assert apuracao.payload["pendencias"] == [
            {
                "fatura_id": str(fatura.id),
                "codigo": "ALIQUOTA_REFERENCIA_AUSENTE",
                "detalhe": detalhe,
            }
        ]
        assert apuracao.payload["avisos"] == [f"fatura {fatura.id}: {detalhe}"]
        assert apuracao.payload["fonte_aliquota_ibscbs"] is None

    async def test_uma_fatura_pendente_basta_e_soma_parcial_nao_aparece(self, monkeypatch) -> None:
        from app.tax.rtc import ErroCalculoTributario, SemAliquotaDeReferencia

        calculada, sem_referencia, invalida = _fatura("100.00"), _fatura("200.00"), _fatura("1")

        def calcular(base, ano_fato_gerador):
            if base.valor_servico == Decimal("200.00"):
                raise SemAliquotaDeReferencia("não há alíquota de referência para 2028")
            if base.valor_servico == Decimal("1"):
                raise ErroCalculoTributario("informe as duas alíquotas (CBS e IBS) ou nenhuma")
            return _calculo(Decimal("9.99"))

        monkeypatch.setattr(service, "calcular_ibscbs", calcular)
        sessao = SessaoFila(
            [calculada, sem_referencia, invalida], [SimpleNamespace(aliquota_iss="0.05")], [], []
        )

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2028-01",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None, "9,99 de uma fatura só seria total incompleto"
        # Cada causa com o seu código: falta de referência não se confunde com entrada inválida.
        assert [(p["fatura_id"], p["codigo"]) for p in apuracao.payload["pendencias"]] == [
            (str(sem_referencia.id), "ALIQUOTA_REFERENCIA_AUSENTE"),
            (str(invalida.id), "CALCULO_TRIBUTARIO_INVALIDO"),
        ]

    async def test_base_negativa_com_motor_real_deixa_pendente(self) -> None:
        # Desconto acima do valor: o motor devolve `valido=False` com valor zero, sem exceção.
        fatura = _fatura("100.00", "120.00")
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None, "o zero do resultado inválido não é tributo"
        [pendencia] = apuracao.payload["pendencias"]
        assert pendencia["fatura_id"] == str(fatura.id)
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        # Motivo do motor e os valores que tornaram a base negativa.
        assert pendencia["detalhe"].startswith("BASE-NEGATIVA:")
        assert "valor do serviço 100.00" in pendencia["detalhe"]
        assert "desconto 120.00" in pendencia["detalhe"]
        assert f"fatura {fatura.id}: {pendencia['detalhe']}" in apuracao.payload["avisos"]

    async def test_base_negativa_misturada_com_fatura_boa_deixa_pendente(self) -> None:
        boa, negativa = _fatura("100.00"), _fatura("100.00", "150.00")
        sessao = SessaoFila([boa, negativa], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        # A boa daria 0,96 em 2026; fechar com 0,96 seria total subdeclarado.
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_tributos is None
        assert [p["fatura_id"] for p in apuracao.payload["pendencias"]] == [str(negativa.id)]

    async def test_base_de_iss_negativa_nao_reduz_e_anula_total_iss(self) -> None:
        # Desconto acima do valor: o ISS da fatura seria -1,00 e levaria o total de 5,00 para 4,00.
        boa, negativa = _fatura("100.00"), _fatura("100.00", "120.00")
        sessao = SessaoFila([boa, negativa], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        # Nem 4,00 (o negativo reduzindo a fatura boa) nem 5,00 (total sem a fatura indeterminada).
        assert apuracao.total_iss is None
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.total_servicos == Decimal("200.00")
        [pendencia] = apuracao.payload["pendencias"]
        assert pendencia["fatura_id"] == str(negativa.id)
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        assert "ISS" in pendencia["detalhe"]
        assert "ISS -" not in pendencia["detalhe"], "nenhum ISS negativo exibido no detalhe"
        assert "indeterminado" in pendencia["detalhe"]

    async def test_base_de_iss_negativa_nao_chama_o_motor(self, monkeypatch) -> None:
        # O dado da fatura é inválido qualquer que seja a alíquota: o motor não é consultado.
        def nao_pode_chamar(base, ano_fato_gerador):
            raise AssertionError("motor chamado para fatura com base de ISS negativa")

        monkeypatch.setattr(service, "calcular_ibscbs", nao_pode_chamar)
        sessao = SessaoFila(
            [_fatura("100.00", "100.01")], [SimpleNamespace(aliquota_iss="0.05")], []
        )

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.total_iss is None
        assert apuracao.payload["pendencias"][0]["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"

    async def test_base_de_iss_negativa_em_ano_sem_aliquota_aponta_o_dado(self) -> None:
        # Sem a checagem do ISS, o motor real de 2028 diria ALIQUOTA_REFERENCIA_AUSENTE e esconderia o erro
        # do dado: informar a alíquota e reconsolidar só então revelaria a base negativa.
        fatura = _fatura("100.00", "150.00")
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2028-01", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        [pendencia] = apuracao.payload["pendencias"]
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        assert apuracao.total_iss is None

    async def test_base_de_iss_zero_nao_e_indeterminada(self, monkeypatch) -> None:
        # Desconto igual ao valor: ISS zero de verdade, não indeterminado.
        monkeypatch.setattr(
            service, "calcular_ibscbs", lambda base, ano_fato_gerador: _calculo(Decimal("0.00"))
        )
        sessao = SessaoFila(
            [_fatura("100.00", "100.00")], [SimpleNamespace(aliquota_iss="0.05")], []
        )

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.total_iss == Decimal("0.00")
        assert apuracao.status == StatusApuracao.FECHADA

    async def test_resultado_invalido_sem_motivo_ainda_explica(self, monkeypatch) -> None:
        # Dublê de resultado inválido sem texto de erro legível: o detalhe usa os valores da fatura.
        monkeypatch.setattr(
            service,
            "calcular_ibscbs",
            lambda base, ano_fato_gerador: SimpleNamespace(
                valor_total=Decimal("0"), valido=False, erros=[" "]
            ),
        )
        sessao = SessaoFila(
            [_fatura("100.00", "10.00")], [SimpleNamespace(aliquota_iss="0.05")], []
        )

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        [pendencia] = apuracao.payload["pendencias"]
        assert pendencia["detalhe"] == (
            "cálculo de IBS/CBS inválido (valor do serviço 100.00, desconto 10.00, ISS 4.50)"
        )

    async def test_competencia_2026_com_motor_real_fecha_como_antes(self) -> None:
        # Sem monkeypatch: a tabela de 2026 existe, então nada de pendência.
        fatura = _fatura("1000.00")
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao,
            uuid.uuid4(),
            "2026-11",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        assert apuracao.status == StatusApuracao.FECHADA
        # Base 950,00 (1000 - ISS 50): CBS 0,90% = 8,55 e IBS 0,10% = 0,95.
        assert apuracao.total_tributos == Decimal("9.50")
        assert apuracao.total_iss == Decimal("50.00")
        assert apuracao.payload["avisos"] == []
        assert apuracao.payload["pendencias"] == []
        assert service.pendencias_de(apuracao) == []

    async def test_competencia_2026_declara_fonte_oficial(self) -> None:
        sessao = SessaoFila([_fatura("1000.00")], [SimpleNamespace(aliquota_iss="0.05")], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.total_tributos == Decimal("9.50"), "2026 continua idêntico"
        fonte = apuracao.payload["fonte_aliquota_ibscbs"]
        assert (fonte["origem"], fonte["ano"]) == ("oficial", 2026)
        assert (fonte["aliquota_cbs"], fonte["aliquota_ibs"]) == ("0.0090", "0.0010")
        assert fonte["fonte_ato"] is None

    async def test_competencia_2028_com_aliquota_informada_fecha_com_a_fonte(self) -> None:
        # Motor real. Base 950,00 (1000 - ISS 50): CBS 8,8% = 83,60 e IBS 0,1% = 0,95.
        fatura = _fatura("1000.00")
        informada = _aliquota_informada()
        sessao = SessaoFila([fatura], [SimpleNamespace(aliquota_iss="0.05")], [informada], [])

        apuracao = await service.consolidar(
            sessao, uuid.uuid4(), "2028-01", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao.status == StatusApuracao.FECHADA
        assert apuracao.total_tributos == Decimal("84.55")
        assert apuracao.payload["pendencias"] == []
        assert apuracao.payload["fonte_aliquota_ibscbs"] == {
            "origem": "informada_pelo_contribuinte",
            "ano": 2028,
            "aliquota_cbs": "0.088",
            "aliquota_ibs": "0.001",
            "fonte": "LC 214/2025, art. 294, III, a",
            "fonte_ato": "LC 214/2025, art. 294, III, a",
            "informado_por": "pref1234",
            "informada_em": "2026-12-12T10:00:00+00:00",
        }

    async def test_aliquota_informada_e_repassada_ao_motor(self, monkeypatch) -> None:
        chamadas: list[dict] = []

        def calcular(base, **kwargs):
            chamadas.append(kwargs)
            return _calculo(Decimal("1.00"))

        monkeypatch.setattr(service, "calcular_ibscbs", calcular)
        sessao = SessaoFila(
            [_fatura()], [SimpleNamespace(aliquota_iss="0.05")], [_aliquota_informada()], []
        )

        await service.consolidar(
            sessao, uuid.uuid4(), "2028-03", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert chamadas == [
            {
                "ano_fato_gerador": 2028,
                "aliquota_cbs": Decimal("0.088"),
                "aliquota_ibs": Decimal("0.001"),
            }
        ]

    async def test_reconsolidar_pendente_que_ganhou_calculo_fecha(self, monkeypatch) -> None:
        existente = _apuracao()
        existente.status = StatusApuracao.PENDENTE
        existente.total_tributos = None
        existente.payload = {"pendencias": [{"fatura_id": "x", "codigo": "Y", "detalhe": "z"}]}
        sessao = SessaoFila([_fatura()], [SimpleNamespace(aliquota_iss="0.05")], [existente])
        monkeypatch.setattr(
            service,
            "calcular_ibscbs",
            lambda base, ano_fato_gerador: _calculo(Decimal("1.00")),
        )

        apuracao = await service.consolidar(
            sessao, existente.tenant_id, "2026-11", ambiente=AmbienteFiscal.HOMOLOGACAO
        )

        assert apuracao is existente
        assert apuracao.status == StatusApuracao.FECHADA
        assert apuracao.total_tributos == Decimal("1.00")
        assert apuracao.payload["pendencias"] == []

    async def test_apuracao_existente_e_atualizada_e_nao_duplicada(self, monkeypatch) -> None:
        existente = _apuracao()
        sessao = SessaoFila([], [], [existente])

        monkeypatch.setattr(
            service,
            "calcular_ibscbs",
            lambda base, ano_fato_gerador: _calculo(Decimal("0")),
        )

        apuracao = await service.consolidar(
            sessao,
            existente.tenant_id,
            "2026-11",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        assert apuracao is existente
        assert not sessao.adicionados, "não pode criar segunda apuração para a mesma competência"

    async def test_competencia_invalida_nao_consulta(self) -> None:
        sessao = SessaoFila()

        with pytest.raises(service.CompetenciaInvalida):
            await service.consolidar(
                sessao,
                uuid.uuid4(),
                "11-2026",
                ambiente=AmbienteFiscal.HOMOLOGACAO,
            )

        assert sessao.adicionados == []


class TestGerarGuia:
    async def test_sucesso_preenche_guia(self, monkeypatch) -> None:
        apuracao = _apuracao()
        guia = Guia(
            provedor=ProvedorGuia.MAN,
            numero="123",
            vencimento=date(2026, 12, 10),
            linha_digitavel="00190",
            valor=Decimal("10.00"),
        )
        monkeypatch.setattr(
            service, "obter_provedor", lambda p: SimpleNamespace(gerar=lambda dados: guia)
        )
        sessao = SessaoFila()

        devolvida = await service.gerar_guia(sessao, apuracao)

        assert devolvida is guia
        assert apuracao.guia_numero == "123"
        assert apuracao.status == StatusApuracao.ABERTA
        assert apuracao.payload["guia"]["numero"] == "123"

    async def test_erro_do_provedor_marca_falhou(self, monkeypatch) -> None:
        apuracao = _apuracao()

        def gerar(dados):
            raise ErroDeGuia("município sem convênio")

        monkeypatch.setattr(service, "obter_provedor", lambda p: SimpleNamespace(gerar=gerar))
        sessao = SessaoFila()

        with pytest.raises(ErroDeGuia):
            await service.gerar_guia(sessao, apuracao)

        assert apuracao.status == StatusApuracao.FALHOU
        assert apuracao.erro == "município sem convênio"
        assert sessao.flushes == 1

    @pytest.mark.parametrize("provedor", list(ProvedorGuia))
    async def test_apuracao_pendente_nao_gera_guia(self, monkeypatch, provedor) -> None:
        apuracao = _apuracao()
        apuracao.provedor = provedor
        apuracao.competencia = "2028-01"
        apuracao.status = StatusApuracao.PENDENTE
        apuracao.total_tributos = None
        pendencia = {
            "fatura_id": str(uuid.uuid4()),
            "codigo": "ALIQUOTA_REFERENCIA_AUSENTE",
            "detalhe": "não há alíquota de referência para 2028",
        }
        apuracao.payload = {"pendencias": [pendencia]}

        def nao_pode_chamar(_provedor):
            raise AssertionError("provedor de guia chamado para apuração pendente")

        monkeypatch.setattr(service, "obter_provedor", nao_pode_chamar)
        sessao = SessaoFila()

        with pytest.raises(service.ApuracaoPendente) as erro:
            await service.gerar_guia(sessao, apuracao)

        assert "1 fatura" in str(erro.value)
        assert erro.value.pendencias == [pendencia]
        # Recusa não é falha do provedor: a apuração segue pendente, sem guia e sem escrita.
        assert apuracao.status == StatusApuracao.PENDENTE
        assert apuracao.guia_numero is None
        assert apuracao.erro is None
        assert sessao.flushes == 0


class TestPendenciasDe:
    def test_payload_ausente_nao_tem_pendencia(self) -> None:
        apuracao = _apuracao()
        apuracao.payload = None

        assert service.pendencias_de(apuracao) == []

    def test_payload_anterior_sem_chave_nao_tem_pendencia(self) -> None:
        # Apuração gravada antes do estado pendente existir: payload sem `pendencias`.
        assert service.pendencias_de(_apuracao()) == []


class TestConsultas:
    async def test_listar_devolve_lista(self) -> None:
        assert await service.listar(SessaoFila(), uuid.uuid4()) == []

    async def test_por_id_ausente_levanta(self) -> None:
        with pytest.raises(service.ErroDeApuracao):
            await service.por_id(SessaoFila(), uuid.uuid4(), uuid.uuid4())

    async def test_por_id_existente_devolve(self) -> None:
        apuracao = _apuracao()
        sessao = SessaoFila([apuracao])

        assert await service.por_id(sessao, apuracao.tenant_id, apuracao.id) is apuracao


def _nfse(valores: str, trib_issqn: str | None = "1") -> str:
    tribmun = (
        "" if trib_issqn is None else f"<tribMun><tribISSQN>{trib_issqn}</tribISSQN></tribMun>"
    )
    return (
        '<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe>'
        f"<DPS><infDPS><valores><trib>{tribmun}</trib></valores></infDPS></DPS>"
        f"<valores>{valores}<vLiq>10.00</vLiq></valores></infNFSe></NFSe>"
    )


@pytest.mark.parametrize(
    ("xml", "esperado"),
    [
        (_nfse("<vISSQN>0.29</vISSQN>"), Decimal("0.29")),
        (_nfse("<vISSQN>0.00</vISSQN>", trib_issqn="2"), Decimal("0.00")),
        (_nfse(""), None),
        (_nfse("", trib_issqn="2"), Decimal("0.00")),
        (_nfse("", trib_issqn="3"), Decimal("0.00")),
        (_nfse("", trib_issqn="4"), Decimal("0.00")),
        (_nfse("", trib_issqn=None), None),
        (None, None),
    ],
)
def test_iss_da_nota_do_pedido_e_o_que_a_sefin_apurou(
    xml: str | None, esperado: Decimal | None
) -> None:
    """`vISSQN` da NFS-e; sem ele, a própria nota autorizada diz se não é tributável (ISS zero) ou se falta o valor."""
    assert service.iss_apurado(xml) == esperado


def _comp_nfse(valores: str, exigibilidade: str | None = "1") -> str:
    """`CompNfse` ABRASF 2.04 só com o que a apuração lê: `ValoresNfse` e a `ExigibilidadeISS` da declaração."""
    exig = "" if exigibilidade is None else f"<ExigibilidadeISS>{exigibilidade}</ExigibilidadeISS>"
    return (
        '<CompNfse xmlns="http://www.abrasf.org.br/nfse.xsd"><Nfse versao="2.04"><InfNfse>'
        f"<ValoresNfse><BaseCalculo>10.00</BaseCalculo>{valores}<ValorLiquidoNfse>10.00</ValorLiquidoNfse>"
        "</ValoresNfse><DeclaracaoPrestacaoServico><InfDeclaracaoPrestacaoServico>"
        f"<Servico>{exig}</Servico></InfDeclaracaoPrestacaoServico></DeclaracaoPrestacaoServico>"
        "</InfNfse></Nfse></CompNfse>"
    )


@pytest.mark.parametrize(
    ("xml", "esperado"),
    [
        (_comp_nfse("<ValorIss>0.50</ValorIss>"), Decimal("0.50")),
        (_comp_nfse("<ValorIss>0.00</ValorIss>", exigibilidade="3"), Decimal("0.00")),
        # Sem `ValorIss`: o manual ABRASF 2.04 (p. 9) só dá ISS zero à imunidade, isenção, exportação e não incidência.
        (_comp_nfse(""), None),
        (_comp_nfse("", exigibilidade="2"), Decimal("0.00")),
        (_comp_nfse("", exigibilidade="3"), Decimal("0.00")),
        (_comp_nfse("", exigibilidade="4"), Decimal("0.00")),
        (_comp_nfse("", exigibilidade="5"), Decimal("0.00")),
        (_comp_nfse("", exigibilidade="6"), None),
        (_comp_nfse("", exigibilidade="7"), None),
        (_comp_nfse("", exigibilidade=None), None),
        # Valor fora do `tsValor` não é lido: indeterminado, nunca a alíquota do cadastro.
        (_comp_nfse("<ValorIss>0,50</ValorIss>"), None),
        (_comp_nfse("<ValorIss>-1.00</ValorIss>"), None),
        ("<CompNfse", None),
        (None, None),
    ],
)
def test_iss_da_nota_municipal_e_o_que_o_municipio_apurou(
    xml: str | None, esperado: Decimal | None
) -> None:
    """`ValorIss` da NFS-e ABRASF; sem ele, a exigibilidade da nota diz se o ISS é zero ou se falta o valor."""
    assert service.iss_apurado_municipal(xml) == esperado
