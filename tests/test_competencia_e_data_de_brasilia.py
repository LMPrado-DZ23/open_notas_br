"""Competência fora do calendário é recusada na entrada, e "hoje" é o dia de Brasília, não o do servidor."""

from __future__ import annotations

import ast
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.assessment.schemas import ApuracaoIn
from app.assessment.service import competencia_de
from app.batches.csv import ler_csv
from app.core import fiscal, retencao
from app.core.competencia import AnoMes, Competencia
from app.fiscal import retencao as politicas
from app.integrations.base import ErroDeIntegracao
from app.integrations.brizu.conector import ConectorBrizu
from app.integrations.dz23.conector import ConectorDz23
from app.nf3e.pedido import FaturaNF3eIn, HistoricoMesNF3eIn
from app.nfag.pedido import ConsumoNFAgIn, FaturaNFAgIn, QualidadeAguaIn
from app.nfcom.pedido import FaturaNFComIn
from app.nfe import base as nfe_base
from app.nfgas.pedido import ConsumoNFGasIn, FaturaNFGasIn
from app.nfse import rastro_emissao
from app.nfse.roteamento import _competencia
from app.nfse.schemas import EmissaoIn, ItemRpsIn, SubstituicaoIn
from app.nfse.servico import _data_da_emissao
from app.tax import ncm as tabela_ncm
from pydantic import BaseModel, TypeAdapter, ValidationError

RAIZ = Path(__file__).resolve().parents[1]
FORA_DO_CALENDARIO = ["0000-06", "2026-13", "2026-00", "1999-12", "2026-11\n", "202611", ""]


@pytest.mark.parametrize("valor", FORA_DO_CALENDARIO)
def test_competencia_fora_do_calendario_nao_valida(valor: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(Competencia).validate_python(valor)


@pytest.mark.parametrize("valor", ["2026-01", "2026-12", "2099-10"])
def test_competencia_do_calendario_valida(valor: str) -> None:
    assert TypeAdapter(Competencia).validate_python(valor) == valor


def _pattern(modelo: type[BaseModel], campo: str) -> str:
    esquema = modelo.model_json_schema()["properties"][campo]
    return next(o["pattern"] for o in esquema.get("anyOf", [esquema]) if "pattern" in o)


@pytest.mark.parametrize("modelo", [EmissaoIn, ItemRpsIn, SubstituicaoIn, ApuracaoIn])
def test_toda_entrada_de_competencia_usa_o_tipo_unico(modelo: type[BaseModel]) -> None:
    unico = TypeAdapter(Competencia).json_schema()["pattern"]
    assert _pattern(modelo, "competencia") == unico


@pytest.mark.parametrize(
    ("modelo", "campo"),
    [
        (FaturaNF3eIn, "CompetFat"),
        (HistoricoMesNF3eIn, "CompetFat"),
        (FaturaNFAgIn, "CompetFat"),
        (ConsumoNFAgIn, "CompetFat"),
        (QualidadeAguaIn, "CompetAnalise"),
        (FaturaNFComIn, "CompetFat"),
        (FaturaNFGasIn, "CompetFat"),
        (ConsumoNFGasIn, "CompetFat"),
    ],
)
def test_ano_e_mes_dos_documentos_de_servico_tem_mes_do_calendario(
    modelo: type[BaseModel], campo: str
) -> None:
    """O `TCompet` do XSD é `[0-9]{1,6}`: o mês 13 passaria do leiaute e só o autorizador o veria."""
    assert _pattern(modelo, campo) == TypeAdapter(AnoMes).json_schema()["pattern"]
    for invalido in ("202613", "202600", "20261"):
        with pytest.raises(ValidationError):
            TypeAdapter(AnoMes).validate_python(invalido)
    assert TypeAdapter(AnoMes).validate_python("202612") == "202612"


@pytest.mark.parametrize("valor", ["0000-06", "2026-13", "26-11"])
def test_csv_recusa_competencia_invalida(valor: str) -> None:
    lido = ler_csv(
        f"idempotency_key,valor,descricao,competencia\nchave-0001,10.00,Servico,{valor}\n".encode()
    )
    assert [linha.erro for linha in lido.linhas] == ["competência deve ser AAAA-MM"]


@pytest.mark.parametrize(
    ("conector", "campo"), [(ConectorDz23(), "descricao"), (ConectorBrizu(), "servico")]
)
def test_parceiro_com_competencia_invalida_e_recusado(conector, campo: str) -> None:
    evento = {"evento_id": "e1", "valor": 10, campo: "x"}
    assert conector.interpretar(evento).competencia is None
    assert conector.interpretar({**evento, "competencia": ""}).competencia is None
    assert conector.interpretar({**evento, "competencia": "2026-11"}).competencia == "2026-11"
    for ruim in ("0000-06", "2026-13", 202611, "2026-11-01", "2026-11\n"):
        with pytest.raises(ErroDeIntegracao, match="competencia deve ser AAAA-MM"):
            conector.interpretar({**evento, "competencia": ruim})


def test_competencia_ja_gravada_fora_do_calendario_nao_derruba_o_roteamento() -> None:
    assert _competencia("0000-06") is None
    assert _competencia("2026-13") is None
    assert _competencia("2026/11") is None
    assert _competencia("2026-11") == date(2026, 11, 1)


# -- hoje --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def virada_do_ano(monkeypatch) -> None:
    """31/12/2026 às 22h30 em Brasília: no servidor em UTC já é 01/01/2027."""

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            instante = datetime(2027, 1, 1, 1, 30, tzinfo=UTC)
            return instante.replace(tzinfo=None) if tz is None else instante.astimezone(tz)

    monkeypatch.setattr(fiscal, "datetime", Relogio)
    monkeypatch.setattr(nfe_base, "datetime", Relogio)


def test_hoje_e_o_dia_de_brasilia(virada_do_ano) -> None:
    assert fiscal.hoje_em_brasilia() == date(2026, 12, 31)
    assert competencia_de() == "2026-12"
    assert _data_da_emissao(SimpleNamespace(created_at=None)) == date(2026, 12, 31)


def test_guarda_termina_na_virada_de_brasilia(virada_do_ano) -> None:
    """Emitido em 2021: pode eliminar a partir de 01/01/2027, e em Brasília ainda é 31/12/2026."""
    assert retencao.data_limite_guarda(date(2021, 5, 1)) == date(2027, 1, 1)
    assert retencao.pode_eliminar(date(2021, 5, 1)) is False


def test_politica_de_retencao_usa_o_dia_de_brasilia(virada_do_ano, monkeypatch) -> None:
    vistos: list[date] = []
    politica = politicas.politica_para("NFS-e (padrão nacional)")
    avaliada = politicas.avaliar(politica, emitido_em=date(2021, 5, 1))
    assert avaliada == politicas.avaliar(
        politica, emitido_em=date(2021, 5, 1), hoje=date(2026, 12, 31)
    )

    class Politica:
        documento = "x"
        versao = "1"

        def vigente_em(self, quando: date) -> bool:
            vistos.append(quando)
            return True

    monkeypatch.setattr(politicas, "POLITICAS", (Politica(),))
    politicas.politica_para("x")
    assert vistos == [date(2026, 12, 31)]


def test_vigencia_do_ncm_usa_o_dia_de_brasilia(virada_do_ano, monkeypatch) -> None:
    vistos: list[date] = []
    entrada = SimpleNamespace(vigente_em=lambda quando: vistos.append(quando) or True)
    monkeypatch.setattr(tabela_ncm, "buscar", lambda _codigo: entrada)
    assert tabela_ncm.existe("01012100")
    assert vistos == [date(2026, 12, 31)]


def test_procuracao_vale_pelo_dia_de_brasilia_da_fatura() -> None:
    criado = datetime(2027, 1, 1, 1, 30, tzinfo=UTC)
    assert _data_da_emissao(SimpleNamespace(created_at=criado)) == date(2026, 12, 31)


async def test_laudo_da_emissao_leva_o_dia_de_brasilia(virada_do_ano, monkeypatch) -> None:
    laudos: list[object] = []

    async def registrar(_sessao, *, laudo, **_: object) -> None:
        laudos.append(laudo)

    monkeypatch.setattr(rastro_emissao.auditoria_service, "registrar", registrar)
    fatura = SimpleNamespace(id="f-1", tomador_documento=None, valor_servico=Decimal("10"))
    await rastro_emissao.registrar_laudo(
        None, SimpleNamespace(id="t-1"), fatura, municipio_ibge="5208707"
    )
    assert laudos[0].data_emissao == date(2026, 12, 31)


@pytest.mark.parametrize(
    "dh_emissao",
    [None, datetime(2027, 1, 1, 1, 30, tzinfo=UTC), datetime(2026, 12, 31, 22, 30)],
    ids=["agora", "utc", "sem_fuso"],
)
def test_chave_da_nfe_leva_o_mes_do_dhemi(virada_do_ano, dh_emissao) -> None:
    """O AAMM da chave e o `dhEmi` são do mesmo instante em Brasília, ou a SEFAZ rejeita a chave."""
    nota = SimpleNamespace(
        emitente=SimpleNamespace(uf="GO", identificador_chave="11222333000181"),
        dh_emissao=dh_emissao,
        modelo="55",
        serie=1,
        numero=1,
        tipo_emissao="1",
    )
    assert nfe_base._chave_de_acesso(nota, "00000001")[2:6] == "2612"


def test_nenhum_relogio_local_do_servidor() -> None:
    """`date.today()` e `datetime.now()` sem fuso dão o dia do servidor (UTC na imagem)."""
    achados = []
    for pasta in ("app", "src"):
        for arquivo in sorted((RAIZ / pasta).rglob("*.py")):
            for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if not (isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute)):
                    continue
                if ast.unparse(no.func.value) not in ("date", "datetime", "datetime.datetime"):
                    continue
                sem_fuso = no.func.attr == "now" and not no.args and not no.keywords
                if no.func.attr in ("today", "utcnow") or sem_fuso:
                    achados.append(f"{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno}")
    assert achados == []
