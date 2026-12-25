"""Versão curta da carga multi-instância (`scripts/carga_multi_instancia.py`).

Duas instâncias da API e dois workers ARQ, em processos próprios, no PostgreSQL e no Redis de teste, com a NFS-e pelo
autorizador simulado (`NFSE_ADAPTER=mock`). Poucas emissões: o objetivo aqui é provar que o roteiro funciona e que as
garantias valem entre processos (nenhum número repetido, nenhuma lacuna sem explicação, um documento por chave de
idempotência repetida em outra instância, cada aviso entregue uma vez). Os números de latência da versão curta não
são medição de capacidade; a medição oficial é a versão longa, manual, publicada em `docs/CARGA.md`.
"""

from __future__ import annotations

import pytest
from scripts import carga_multi_instancia as carga


def test_percentis_em_milissegundos() -> None:
    assert carga.percentis([]) == {"n": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
    assert carga.percentis([0.5]) == {"n": 1, "p50_ms": 500.0, "p95_ms": 500.0, "p99_ms": 500.0}
    medidos = carga.percentis([i / 1000 for i in range(1, 101)])
    assert medidos["n"] == 100
    assert medidos["p50_ms"] == pytest.approx(50.5, abs=0.1)
    assert medidos["p95_ms"] == pytest.approx(95.05, abs=0.1)
    assert medidos["p99_ms"] == pytest.approx(99.01, abs=0.1)


@pytest.mark.parametrize(
    ("ambiente", "motivo"),
    [
        ({"NFSE_ADAPTER": "sefin"}, "NFSE_ADAPTER=mock"),
        ({"ENVIRONMENT": "production"}, "production"),
        (
            {"TEST_DATABASE_URL": "postgresql+asyncpg://u:s@banco.remoto:5432/x"},
            "TEST_DATABASE_URL",
        ),
        ({"REDIS_URL": "redis://10.0.0.5:6379/0"}, "REDIS_URL"),
    ],
)
def test_recusa_ambiente_que_poderia_sair_da_maquina(ambiente: dict[str, str], motivo: str) -> None:
    base = {
        "NFSE_ADAPTER": "mock",
        "ENVIRONMENT": "test",
        "TEST_DATABASE_URL": "postgresql+asyncpg://u:s@127.0.0.1:5432/x",
        "REDIS_URL": "redis://localhost:6379/0",
    }
    carga.recusar_ambiente_inseguro(base)
    with pytest.raises(SystemExit, match=motivo):
        carga.recusar_ambiente_inseguro({**base, **ambiente})


async def test_carga_curta_com_duas_instancias_e_dois_workers(banco_limpo: str) -> None:
    resultado = await carga.executar(
        carga.Parametros(
            apps=2,
            workers=2,
            emissoes=10,
            concorrencia=4,
            empresas=2,
            repeticao=0.3,
            espera_webhook_s=90,
            emissoes_nfe=10,
            latencia_ms=30,
            queda_a_cada=4,
        )
    )

    assert resultado["erros"] == {}, resultado
    assert (resultado["documentos"], resultado["documentos_respondidos"]) == (10, 10), resultado
    assert resultado["nao_autorizados"] == [], resultado
    assert resultado["duplicados"] == [], resultado
    assert resultado["lacunas_sem_explicacao"] == [], resultado
    assert resultado["chaves_com_mais_de_um_documento"] == 0, resultado
    assert resultado["avisos_sem_chegar"] == [], resultado
    assert resultado["entregas_repetidas"] == 0, resultado
    assert sum(n["autorizadas"] for n in resultado["numeros"].values()) == 10, resultado
    # NF-e na mesma série: 5 números por empresa, e o nº 4 de cada uma cai no autorizador falso.
    assert (resultado["quedas_nfe"], resultado["documentos_nfe"]) == (2, 8), resultado
    for conferido in resultado["nfe"].values():
        assert (conferido["autorizadas"], conferido["ultimo_reservado"]) == (4, 5), resultado
        assert [x["nDPS"] for x in conferido["nao_autorizados"]] == [4], resultado
    assert set(resultado["sql"]) == set(carga.CONSULTAS)
    assert carga.problemas(resultado) == [], resultado
    for operacao in ("emissao", "consulta", "webhook"):
        assert resultado["latencia"][operacao]["n"] >= 10, operacao
    assert resultado["latencia"]["emissao_nfe"]["p50_ms"] >= 30
    relatorio = carga.relatorio_markdown(resultado)
    assert "| emissao | " in relatorio and "Números duplicados: 0" in relatorio
    assert "`nfe_numero_repetido` 0" in relatorio
    assert "Quedas simuladas do autorizador: 2" in relatorio


async def test_as_consultas_sql_acham_cada_problema(sessao_db, tenant_id) -> None:
    """Consulta que nunca devolve linha também daria zero: aqui cada uma encontra o defeito plantado."""
    from app.db.models import FiscalDocument
    from app.db.models.enums import TipoDocumento
    from app.db.models.numeracao import NumeracaoIdentidade
    from app.db.models.tenant import TenantFiscalConfig
    from sqlalchemy import text

    def nfe(numero: str, na_chave: int) -> FiscalDocument:
        return FiscalDocument(
            tenant_id=tenant_id,
            tipo_documento=TipoDocumento.NFE,
            serie="1",
            numero=numero,
            chave=f"5226121122233300018155001{na_chave:09d}1000000010",
        )

    def nfse(numero: int) -> FiscalDocument:
        return FiscalDocument(
            tenant_id=tenant_id,
            tipo_documento=TipoDocumento.NFSE,
            xml_assinado=f"<DPS><nDPS>{numero}</nDPS></DPS>",
        )

    async def achados() -> dict[str, int]:
        return {
            nome: len((await sessao_db.execute(text(consulta))).all())
            for nome, consulta in carga.CONSULTAS.items()
        }

    assert set((await achados()).values()) == {0}
    sessao_db.add_all(
        [
            NumeracaoIdentidade(
                tenant_id=tenant_id,
                cnpj_emitente="11222333000181",
                ambiente="2",
                serie=1,
                modelo=55,
                proximo_numero=4,
            ),
            TenantFiscalConfig(
                tenant_id=tenant_id, municipio_ibge="5200258", uf="GO", proximo_numero_dps=4
            ),
            nfe("1", 1),
            nfe("1", 3),  # número 1 outra vez, com outro número na chave
            nfse(1),
            nfse(1),
        ]
    )
    await sessao_db.flush()
    assert await achados() == {
        "nfe_numero_repetido": 1,
        "nfe_numero_diferente_do_da_chave": 1,
        "nfe_numero_sem_documento": 2,  # 2 e 3
        "nfse_numero_repetido": 1,
        "nfse_numero_sem_documento_nem_evento": 2,
    }


def test_problemas_da_execucao_pelo_nome() -> None:
    serie = {"duplicados": [], "lacunas_sem_explicacao": [], "nao_autorizados": [{"nDPS": 4}]}
    limpo = {
        "documentos": 3,
        "documentos_respondidos": 3,
        "duplicados": [],
        "lacunas_sem_explicacao": [],
        "nao_autorizados": [],
        "chaves_com_mais_de_um_documento": 0,
        "avisos_sem_chegar": [],
        "entregas_repetidas": 0,
        "erros": {},
        "quedas_nfe": 1,
        "nfe": {"t": serie},
        "sql": {"nfe_numero_repetido": []},
    }
    assert carga.problemas(limpo) == []
    assert carga.problemas({**limpo, "quedas_nfe": 0}) == ["nfe sem autorização: 1, quedas: 0"]
    assert carga.problemas({**limpo, "erros": {"x": 1}}) == ["erros"]
    assert carga.problemas({**limpo, "sql": {"nfe_numero_repetido": [["1"]]}}) == [
        "sql nfe_numero_repetido"
    ]
    repetido = {"t": {**serie, "duplicados": [{"nDPS": 2}]}}
    assert carga.problemas({**limpo, "nfe": repetido}) == ["nfe duplicados"]


def test_nfse_nao_autorizada_reprova_mesmo_com_queda_de_nfe() -> None:
    """NFS-e assinada sem autorização não tem queda simulada que a explique: reprova (achado do Codex).

    A NF-e tem a queda dela (nº 4) e confere; a NFS-e pendente é a única coisa errada."""
    serie = {"duplicados": [], "lacunas_sem_explicacao": [], "nao_autorizados": [{"nDPS": 4}]}
    limpo = {
        "documentos": 2,
        "documentos_respondidos": 2,
        "duplicados": [],
        "lacunas_sem_explicacao": [],
        "nao_autorizados": [],
        "chaves_com_mais_de_um_documento": 0,
        "avisos_sem_chegar": [],
        "entregas_repetidas": 0,
        "erros": {},
        "quedas_nfe": 1,
        "nfe": {"t": serie},
        "sql": {},
    }
    assert carga.problemas(limpo) == []
    pendente = [{"empresa": "t", "nDPS": 3, "situacao": "processing", "prova": False}]
    assert carga.problemas({**limpo, "nao_autorizados": pendente}) == ["nao_autorizados"]


def test_sucesso_de_nfse_vem_das_autorizadas_do_banco_e_nao_das_respostas() -> None:
    numeros = {
        "a": {"autorizadas": 3, "ultimo_reservado": 4},
        "b": {"autorizadas": 2, "ultimo_reservado": 2},
    }
    assert carga.contagem_nfse(numeros, respondidas=7) == {
        "documentos": 5,
        "documentos_respondidos": 7,
    }
    assert carga.contagem_nfse({}, respondidas=0) == {"documentos": 0, "documentos_respondidos": 0}


def test_so_a_nfse_autorizada_conta_como_sucesso() -> None:
    """Resposta 200/201 da emissão sem NFS-e autorizada no banco não é sucesso: a diferença reprova."""
    serie = {"duplicados": [], "lacunas_sem_explicacao": [], "nao_autorizados": []}
    base = {
        "documentos": 2,
        "documentos_respondidos": 2,
        "duplicados": [],
        "lacunas_sem_explicacao": [],
        "nao_autorizados": [],
        "chaves_com_mais_de_um_documento": 0,
        "avisos_sem_chegar": [],
        "entregas_repetidas": 0,
        "erros": {},
        "quedas_nfe": 0,
        "nfe": {"t": serie},
        "sql": {},
    }
    assert carga.problemas({**base, "documentos": 1}) == ["nfse respondidas: 2, autorizadas: 1"]
    assert carga.problemas({**base, "documentos_respondidos": 3}) == [
        "nfse respondidas: 3, autorizadas: 2"
    ]


# ---------------------------------------------------------------------------------------------
# A conferência da numeração: só conta como autorizado o que tem estado e prova; cada lacuna precisa de um dono.
# ---------------------------------------------------------------------------------------------
D = carga.DocumentoDaCarga
E = carga.EventoDaCarga


def test_so_conta_como_autorizado_o_documento_com_estado_e_prova() -> None:
    documentos = [
        D(numero=1, situacao="authorized", prova=True),
        D(numero=2, situacao="processing", prova=False),  # assinado, mas ninguém autorizou
        D(numero=3, situacao="authorized", prova=False),  # estado sem prova
        D(numero=4, situacao="error", prova=True),  # prova sem o estado
    ]
    resultado = carga.conferir_numeracao(documentos, [], proximo=5)
    assert resultado["autorizadas"] == 1
    assert resultado["nao_autorizados"] == [
        {"nDPS": 2, "situacao": "processing", "prova": False},
        {"nDPS": 3, "situacao": "authorized", "prova": False},
        {"nDPS": 4, "situacao": "error", "prova": True},
    ]


def test_documento_assinado_nao_autorizado_explica_o_proprio_numero_com_a_situacao_real() -> None:
    resultado = carga.conferir_numeracao(
        [
            D(numero=1, situacao="authorized", prova=True),
            D(numero=2, situacao="processing", prova=False),
        ],
        [],
        proximo=3,
    )
    assert resultado["lacunas_sem_explicacao"] == []
    assert resultado["lacunas_explicadas"] == [{"nDPS": 2, "por": "documento processing"}]


def test_lacuna_so_e_explicada_por_evento_do_mesmo_numero() -> None:
    documentos = [D(numero=1, situacao="authorized", prova=True)]
    eventos = [E(tipo="erro_local", numero=7), E(tipo="rejeitada", numero=None)]
    resultado = carga.conferir_numeracao(documentos, eventos, proximo=4)
    # 2 e 3 estão vazios; o evento é do 7 e o outro nem tem número: nenhum explica
    assert [x["nDPS"] for x in resultado["lacunas_sem_explicacao"]] == [2, 3]
    assert resultado["lacunas_explicadas"] == []


def test_evento_do_numero_explica_so_aquela_lacuna() -> None:
    documentos = [D(numero=1, situacao="authorized", prova=True)]
    eventos = [E(tipo="timeout_ambiguo", numero=2), E(tipo="erro_local", numero=4)]
    resultado = carga.conferir_numeracao(documentos, eventos, proximo=5)
    assert resultado["lacunas_explicadas"] == [
        {"nDPS": 2, "por": "evento timeout_ambiguo"},
        {"nDPS": 4, "por": "evento erro_local"},
    ]
    assert [x["nDPS"] for x in resultado["lacunas_sem_explicacao"]] == [3]


def test_numero_duplicado_entre_documentos_aparece_mesmo_sem_autorizacao() -> None:
    documentos = [
        D(numero=1, situacao="authorized", prova=True),
        D(numero=1, situacao="processing", prova=False),
    ]
    resultado = carga.conferir_numeracao(documentos, [], proximo=2)
    assert resultado["duplicados"] == [{"nDPS": 1}]


def test_serie_completa_nao_tem_lacuna_nem_duplicado() -> None:
    documentos = [D(numero=n, situacao="authorized", prova=True) for n in (1, 2, 3)]
    resultado = carga.conferir_numeracao(documentos, [], proximo=4)
    assert resultado["autorizadas"] == 3 and resultado["ultimo_reservado"] == 3
    assert resultado["duplicados"] == resultado["lacunas_sem_explicacao"] == []
    assert resultado["nao_autorizados"] == [] and resultado["lacunas_explicadas"] == []


def test_numero_do_evento_vem_de_numero_dps_ou_do_rps_da_rota_municipal() -> None:
    assert carga.numero_do_evento({"numero_dps": 5}) == 5
    assert carga.numero_do_evento({"rps": {"numero": "6", "serie": "A"}}) == 6
    assert carga.numero_do_evento({"id_dps": "x"}) is None
    assert carga.numero_do_evento({"numero_dps": "abc"}) is None
    assert carga.numero_do_evento(None) is None


@pytest.mark.parametrize(
    "requisicao",
    [
        {"rps": "123"},  # JSONB legado ou corrompido: `rps` não é objeto
        {"rps": 123},
        {"rps": ["123"]},
        {"rps": None},
        {"rps": {}},
        {"rps": {"numero": None}},
        {"rps": {"numero": [1]}},
        "123",
        ["numero_dps"],
        {},
    ],
)
def test_numero_do_evento_com_requisicao_fora_do_formato_e_none_e_nao_quebra(requisicao) -> None:
    assert carga.numero_do_evento(requisicao) is None


def test_numero_dps_vale_mais_que_o_rps_e_rps_so_com_objeto() -> None:
    assert carga.numero_do_evento({"numero_dps": 5, "rps": "9"}) == 5
    assert carga.numero_do_evento({"numero_dps": None, "rps": {"numero": 9}}) == 9


def test_a_serie_comeca_no_numero_1() -> None:
    """Sem nada no número 1 a lacuna é do 1: contar a partir do 2 esconderia o primeiro número perdido."""
    resultado = carga.conferir_numeracao(
        [D(numero=2, situacao="authorized", prova=True)], [], proximo=3
    )
    assert resultado["lacunas_sem_explicacao"] == [{"nDPS": 1}]


def test_authorized_sem_prova_nao_explica_a_lacuna_do_proprio_numero() -> None:
    """Fatura `authorized` sem prova gravada não é autorização: aparece como não autorizada e sem explicação."""
    resultado = carga.conferir_numeracao(
        [
            D(numero=1, situacao="authorized", prova=True),
            D(numero=2, situacao="authorized", prova=False),
        ],
        [],
        proximo=3,
    )
    assert resultado["autorizadas"] == 1
    assert resultado["nao_autorizados"] == [{"nDPS": 2, "situacao": "authorized", "prova": False}]
    assert resultado["lacunas_explicadas"] == []
    assert resultado["lacunas_sem_explicacao"] == [{"nDPS": 2}]


def test_authorized_sem_prova_cai_no_evento_do_mesmo_numero() -> None:
    resultado = carga.conferir_numeracao(
        [D(numero=1, situacao="authorized", prova=False)],
        [E(tipo="timeout_ambiguo", numero=1)],
        proximo=2,
    )
    assert resultado["lacunas_explicadas"] == [{"nDPS": 1, "por": "evento timeout_ambiguo"}]


def test_documento_nao_autorizado_com_prova_ainda_explica_pela_situacao() -> None:
    resultado = carga.conferir_numeracao([D(numero=1, situacao="error", prova=True)], [], proximo=2)
    assert resultado["lacunas_explicadas"] == [{"nDPS": 1, "por": "documento error"}]


class _Resposta:
    def __init__(self, status: int, retryable: bool = True) -> None:
        self.status_code = status
        self._corpo = {"retryable": retryable}

    def json(self) -> dict[str, bool]:
        return self._corpo


@pytest.fixture
def sem_espera(monkeypatch) -> list[float]:
    esperas: list[float] = []

    async def instantaneo(segundos: float) -> None:
        esperas.append(segundos)

    monkeypatch.setattr(carga.asyncio, "sleep", instantaneo)
    return esperas


async def test_409_que_nunca_cede_para_no_limite_e_devolve_o_409(sem_espera) -> None:
    chamadas = 0

    async def repetir():
        nonlocal chamadas
        chamadas += 1
        return _Resposta(409), 1.5

    resposta, duracao = await carga.repetir_se_ocupada(_Resposta(409), 0.1, repetir)
    assert (resposta.status_code, duracao, chamadas) == (409, 1.5, carga.TENTATIVAS_409)


async def test_409_que_cede_devolve_a_resposta_nova(sem_espera) -> None:
    respostas = iter([(_Resposta(409), 1.0), (_Resposta(201), 2.0)])

    async def repetir():
        return next(respostas)

    resposta, duracao = await carga.repetir_se_ocupada(_Resposta(409), 0.1, repetir)
    assert (resposta.status_code, duracao) == (201, 2.0)
    assert sem_espera == [0.2, 0.2], "espera entre as repetições, sem martelar o servidor"


@pytest.mark.parametrize(
    "pronta", [_Resposta(201), _Resposta(409, retryable=False), _Resposta(504)]
)
async def test_so_o_409_retryable_e_repetido(sem_espera, pronta) -> None:
    async def repetir():
        raise AssertionError("não devia repetir")

    resposta, duracao = await carga.repetir_se_ocupada(pronta, 0.3, repetir)
    assert (resposta, duracao) == (pronta, 0.3)
