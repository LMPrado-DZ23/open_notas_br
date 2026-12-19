"""O roteiro de mutação (`scripts/mutacao.py`): pontos mutáveis, a troca aplicada e o importador do mutante.

A medição em si (subprocessos de pytest por mutante) é cara e fica fora da suíte; aqui se prova que o que ela conta
está certo: cada operador vira o oposto, um ponto por vez, nada em docstring, anotação, `__all__`, `if TYPE_CHECKING`
ou `if __name__ == "__main__"`, e o módulo importado durante o teste é o mutado, sem tocar no arquivo.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from scripts import mutacao

FONTE = textwrap.dedent(
    '''
    """Docstring com == e 1 que não conta."""
    from __future__ import annotations

    from typing import TYPE_CHECKING

    if TYPE_CHECKING:
        import os

    __all__ = ["f"]
    LIMITE: int = 3


    def f(a: int, b: int = 2) -> bool:
        """Outra docstring."""
        if a == b and not a < 0:
            return a + b > 10
        return False


    if __name__ == "__main__":
        f(1)
    '''
)


def test_pontos_ignoram_docstring_anotacao_all_e_blocos_que_nao_rodam() -> None:
    trocas = [(p.linha, p.troca) for p in mutacao.pontos(FONTE)]
    assert trocas == [
        (11, "3 -> 4"),
        (16, "corpo do if -> pass"),
        (18, "return x -> return None"),
        (14, "2 -> 3"),
        (16, "And -> Or"),
        (17, "return x -> return None"),
        (18, "False -> True"),
        (16, "Eq -> NotEq"),
        (16, "not x -> x"),
        (17, "Gt -> GtE"),
        (16, "Lt -> LtE"),
        (17, "Add -> Sub"),
        (17, "10 -> 11"),
        (16, "0 -> 1"),
    ]


@pytest.mark.parametrize(
    ("indice", "trecho"),
    [
        (0, "LIMITE: int = 4"),
        (1, "if a == b and (not a < 0):\n        pass"),
        (2, "        return a + b > 10\n    return None"),
        (3, "b: int=3"),
        (4, "if a == b or not a < 0"),
        (5, "        return None\n    return False"),
        (6, "    return True"),
        (7, "if a != b"),
        (8, "if a == b and a < 0"),
        (9, "a + b >= 10"),
        (10, "not a <= 0"),
        (11, "return a - b > 10"),
        (12, "a + b > 11"),
        (13, "not a < 1"),
    ],
)
def test_cada_mutante_troca_so_o_seu_ponto(indice: int, trecho: str) -> None:
    mutado = ast.unparse(mutacao.mutar(FONTE, indice))
    assert trecho in mutado
    original = ast.unparse(ast.parse(FONTE))
    # Uma troca só: o resto do módulo continua igual ao original.
    diferentes = [
        (a, b) for a, b in zip(original.splitlines(), mutado.splitlines(), strict=True) if a != b
    ]
    assert len(diferentes) == 1


def test_mutante_inexistente_falha_alto() -> None:
    with pytest.raises(IndexError):
        mutacao.mutar(FONTE, 999)


def test_comparacoes_de_pertinencia_e_identidade() -> None:
    fonte = "x = a in b\ny = a is None\nz = a not in b\nw = a is not None\nv = a <= b\nu = a >= b\n"
    trocas = {p.troca for p in mutacao.pontos(fonte)}
    assert trocas == {
        "In -> NotIn",
        "Is -> IsNot",
        "NotIn -> In",
        "IsNot -> Is",
        "LtE -> Lt",
        "GtE -> Gt",
    }
    assert "x = a not in b" in ast.unparse(mutacao.mutar(fonte, 0))


def test_multiplicacao_e_divisao_trocam() -> None:
    assert ast.unparse(mutacao.mutar("x = a * b\n", 0)) == "x = a / b"
    assert ast.unparse(mutacao.mutar("x = a / b\n", 0)) == "x = a * b"


def test_importador_carrega_o_mutante_sem_reescrever_o_arquivo(tmp_path: Path, monkeypatch) -> None:
    pacote = tmp_path / "pacote_mutacao_teste"
    pacote.mkdir()
    (pacote / "__init__.py").write_text("", encoding="utf-8")
    alvo = pacote / "regra.py"
    alvo.write_text("def maior(a, b):\n    return a > b\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(mutacao, "RAIZ", tmp_path)
    monkeypatch.setenv(mutacao.VAR_MODULO, "pacote_mutacao_teste.regra")
    monkeypatch.setenv(mutacao.VAR_INDICE, "1")  # 0 = return None, 1 = Gt -> GtE
    antes = list(sys.meta_path)
    try:
        mutacao._instalar_mutante()
        import pacote_mutacao_teste.regra as regra

        assert regra.maior(2, 2) is True, "o importado devia ser o mutante (>=)"
        assert alvo.read_text(encoding="utf-8") == "def maior(a, b):\n    return a > b\n"
    finally:
        sys.meta_path[:] = antes
        sys.modules.pop("pacote_mutacao_teste.regra", None)
        sys.modules.pop("pacote_mutacao_teste", None)


def test_sem_variavel_o_plugin_nao_instala_nada(monkeypatch) -> None:
    monkeypatch.delenv(mutacao.VAR_MODULO, raising=False)
    antes = list(sys.meta_path)
    mutacao._instalar_mutante()
    assert sys.meta_path == antes


def test_modulo_inexistente_e_recusado() -> None:
    with pytest.raises(SystemExit, match="não encontrado"):
        mutacao._arquivo_sem_importar("app.nao_existe")


def test_todo_modulo_mapeado_existe_e_tem_testes_que_existem() -> None:
    raiz = Path(mutacao.__file__).resolve().parents[1]
    for modulo, testes in {**mutacao.CRITICOS, **mutacao.RESTO}.items():
        arquivo, _, funcao = modulo.partition(":")
        fonte = mutacao._arquivo_sem_importar(arquivo).read_text(encoding="utf-8")
        if funcao:
            assert mutacao._da_funcao(fonte, mutacao.pontos(fonte), funcao), modulo
        assert testes, modulo
        for teste in testes:
            assert (raiz / teste).is_file(), (modulo, teste)


def test_taxa_e_meta_por_grupo() -> None:
    critico = mutacao.Resultado("m", True, 10, 8, [], [], 1.0)
    resto = mutacao.Resultado("m", False, 0, 0, [], [], 1.0)
    assert (critico.taxa, critico.meta) == (0.8, 0.8)
    assert (resto.taxa, resto.meta) == (1.0, 0.6)


# ---------------------------------------------------------------------------------------------
# Bancadas, falha da máquina, retomada e amostra dos demais.
# ---------------------------------------------------------------------------------------------
def test_medicao_restrita_a_uma_funcao() -> None:
    fonte = "X = 1\n\n\ndef a():\n    return 2\n\n\nasync def b():\n    return 3\n"
    todos = mutacao.pontos(fonte)
    assert {p.linha for p in mutacao._da_funcao(fonte, todos, "b")} == {9}
    with pytest.raises(SystemExit, match="não encontrada"):
        mutacao._da_funcao(fonte, todos, "c")


def test_cada_bancada_tem_o_seu_banco_e_o_seu_redis(monkeypatch) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    bancadas = mutacao.Bancadas(3)
    vistos = [bancadas._livres.get() for _ in range(3)]
    assert [v["TEST_DATABASE_NAME"] for v in vistos] == [f"notasbr_mut_{k}" for k in (1, 2, 3)]
    assert [v["REDIS_URL"] for v in vistos] == [f"redis://127.0.0.1:6379/{k}" for k in (1, 2, 3)]


def test_bancada_unica_usa_o_banco_de_teste_e_volta_para_a_fila(monkeypatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_NAME", "so_meu")
    usados: list[tuple[str, str]] = []

    def rodar(testes, ambiente, prazo_s):
        usados.append((ambiente["TEST_DATABASE_NAME"], ambiente[mutacao.VAR_INDICE]))
        return 1

    monkeypatch.setattr(mutacao, "_rodar_testes", rodar)
    bancada = mutacao.Bancadas(1)
    for indice in ("0", "1"):
        assert bancada.rodar(["t"], prazo_s=1, **{mutacao.VAR_INDICE: indice}) == 1
    assert usados == [("so_meu", "0"), ("so_meu", "1")]


def _pytest_falso(monkeypatch, *saidas: tuple[int, bytes]) -> list[int]:
    chamadas: list[int] = []

    def run(comando, **_):
        codigo, texto = saidas[len(chamadas)]
        chamadas.append(codigo)
        return subprocess.CompletedProcess(comando, codigo, stdout=texto)

    monkeypatch.setattr(mutacao.subprocess, "run", run)
    return chamadas


def test_falha_da_maquina_nao_mata_mutante(monkeypatch) -> None:
    chamadas = _pytest_falso(monkeypatch, (1, b"OSError: [WinError 121]"), (0, b"1 passed"))
    assert mutacao._rodar_testes(["t"], {}, 1) == 0
    assert chamadas == [1, 0]


def test_teste_que_passa_e_cita_memoryerror_nao_e_falha_da_maquina(monkeypatch) -> None:
    chamadas = _pytest_falso(monkeypatch, (0, b"1 passed: test_memoryerror_e_tratado MemoryError"))
    assert mutacao._rodar_testes(["t"], {}, 1) == 0
    assert chamadas == [0]


def test_falha_de_teste_mata_na_primeira(monkeypatch) -> None:
    chamadas = _pytest_falso(monkeypatch, (1, b"AssertionError"))
    assert mutacao._rodar_testes(["t"], {}, 1) == 1
    assert chamadas == [1]


def test_maquina_que_nao_volta_para_a_medicao(monkeypatch) -> None:
    _pytest_falso(monkeypatch, *[(1, b"ConnectionDoesNotExistError")] * 3)
    with pytest.raises(SystemExit, match="máquina falhou"):
        mutacao._rodar_testes(["t"], {}, 1)


def test_tempo_esgotado_conta_como_morto(monkeypatch) -> None:
    def run(comando, **_):
        raise subprocess.TimeoutExpired(comando, 1)

    monkeypatch.setattr(mutacao.subprocess, "run", run)
    assert mutacao._rodar_testes(["t"], {}, 1) == mutacao.PRAZO_ESGOTADO


def test_retomada_nao_mede_de_novo_o_que_nao_mudou(monkeypatch, tmp_path: Path, capsys) -> None:
    medidos: list[str] = []

    def medir(alvo, testes, *, critico, limite, bancadas):
        medidos.append(alvo)
        sobra = [{"indice": 0, "linha": 7, "troca": "Eq -> NotEq"}]
        return mutacao.Resultado(
            alvo,
            critico,
            10,
            9,
            sobra,
            testes,
            1.0,
            mutacao._sha(alvo),
            10,
            limite,
            mutacao._versao_do_mutador(),
        )

    monkeypatch.setattr(mutacao, "medir", medir)
    monkeypatch.setattr(mutacao, "CRITICOS", {"notasbr.chave": ("tests/test_chave.py",)})
    destino = tmp_path / "r.json"
    assert mutacao.main(["--grupo", "criticos", "--json", str(destino)]) == 0
    assert mutacao.main(["--grupo", "criticos", "--json", str(destino)]) == 0
    assert medidos == ["notasbr.chave"]
    assert "linha 7: Eq -> NotEq" in capsys.readouterr().out
    # Outro conjunto de testes (ou outro código) mede de novo.
    monkeypatch.setattr(mutacao, "CRITICOS", {"notasbr.chave": ("tests/test_regras_chave.py",)})
    mutacao.main(["--grupo", "criticos", "--json", str(destino)])
    assert medidos == ["notasbr.chave"] * 2
    (linha,) = json.loads(destino.read_text(encoding="utf-8"))
    assert linha["taxa"] == 0.9 and linha["testes"] == ["tests/test_regras_chave.py"]


def test_demais_sao_todos_os_modulos_com_decisao_fora_dos_criticos() -> None:
    demais = mutacao.modulos_demais()
    assert {"app.main", "app.nfse.servico", "notasbr.cliente"} <= set(demais)
    assert not set(demais) & set(mutacao.CRITICOS)
    assert not [m for m in demais if m.startswith("app.db.models") or m == "notasbr.rotas"]


def test_todo_modulo_dos_demais_tem_teste_que_o_exercita() -> None:
    sem = [
        m
        for m, arquivo in mutacao.modulos_demais().items()
        if m not in mutacao.RESTO
        and mutacao.pontos(arquivo.read_text(encoding="utf-8"))
        and not mutacao.testes_que_citam(m, arquivo)
    ]
    assert sem == []


def test_rota_em_f_string_com_constante_do_modulo_conta() -> None:
    """`app.api.v1.produtores_rurais` declara `f"{ROTA}/{{serie}}"`: o caminho vem da constante, não fica de fora."""
    import ast

    codigo = (
        'ROTA = "/me/produtores-rurais"\n'
        '@router.put(f"{ROTA}/{{serie}}")\ndef a(): ...\n'
        '@router.get(f"{OUTRA}/x/{valor}")\ndef b(): ...\n'
        '@router.get(f"/v1/{obj.attr}/listar")\ndef c(): ...\n'
        "@router.get(caminho)\ndef d(): ...\n"
    )
    # Constante desconhecida no começo não dá caminho; atributo no meio vira só um corte, como `{param}`.
    assert mutacao._rotas_do_modulo(ast.parse(codigo)) == [
        "/me/produtores-rurais/",
        "/v1/",
        "/listar",
    ]
    assert "tests/test_produtor_rural_rotas.py" in mutacao.testes_que_citam(
        "app.api.v1.produtores_rurais", mutacao.modulos_demais()["app.api.v1.produtores_rurais"]
    )


def test_citacao_direta_por_rota_e_por_quem_usa_o_modulo() -> None:
    demais = mutacao.modulos_demais()

    def de(modulo: str) -> list[str]:
        return mutacao.testes_que_citam(modulo, demais[modulo])

    assert "tests/test_transporte_mtls.py" in de("app.nfe.transporte")
    assert "tests/test_nfe_emitir_rota.py" in de("app.api.v1.nfe_emissao")
    assert de("app.cte.pedido_comum"), "nenhum teste importa; quem o importa é testado"
    assert len(de("app.main")) <= mutacao.TESTES_POR_MODULO


def test_sorteio_e_reproduzivel_e_depende_da_semente() -> None:
    assert mutacao.sortear(30) == mutacao.sortear(30)
    assert mutacao.sortear(30) != mutacao.sortear(30, semente=1)
    assert len(set(mutacao.sortear(30))) == 30


def test_amostra_conta_modulo_sem_teste_contra_a_taxa(monkeypatch) -> None:
    ponto = mutacao.Ponto(0, 1, "Eq -> NotEq")
    sorteados = [("notasbr.cliente", ponto), ("app.main", ponto), ("app.main", ponto)]
    monkeypatch.setattr(mutacao, "sortear", lambda _: sorteados)
    monkeypatch.setattr(mutacao, "testes_que_citam", lambda m, _: ["t"] if m == "app.main" else [])
    # A primeira rodada é a do código original (passa); as dos mutantes falham.
    monkeypatch.setattr(
        mutacao,
        "_rodar_testes",
        lambda testes, ambiente, prazo: int(mutacao.VAR_INDICE in ambiente),
    )
    r = mutacao.medir_amostra(3, mutacao.Bancadas(2))
    assert (r["total"], r["mortos"]) == (3, 2)
    assert [s["modulo"] for s in r["sobreviventes"]] == ["notasbr.cliente"]


def test_intervalo_de_95_por_cento() -> None:
    baixo, alto = mutacao.intervalo_95(80, 100)
    assert (baixo, alto) == (0.711, 0.867)
    assert mutacao.intervalo_95(10, 10)[1] == 1.0


# ---------------------------------------------------------------------------------------------
# Retomada só com a mesma configuração, baseline lento, falha da máquina e argumentos.
# ---------------------------------------------------------------------------------------------
def _medidor(monkeypatch, medidos: list[tuple[str, int | None]], *, pontos: int = 10):
    def medir(alvo, testes, *, critico, limite, bancadas):
        medidos.append((alvo, limite))
        total = min(limite, pontos) if limite else pontos
        return mutacao.Resultado(
            alvo,
            critico,
            total,
            total,
            [],
            testes,
            1.0,
            mutacao._sha(alvo),
            pontos,
            limite,
            mutacao._versao_do_mutador(),
        )

    monkeypatch.setattr(mutacao, "medir", medir)
    monkeypatch.setattr(mutacao, "CRITICOS", {"notasbr.chave": ("tests/test_chave.py",)})


def _rodar(destino: Path, *extra: str) -> int:
    return mutacao.main(["--grupo", "criticos", "--json", str(destino), *extra])


def test_medida_por_amostra_nao_aprova_a_rodada_completa(monkeypatch, tmp_path: Path) -> None:
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    _rodar(destino, "--limite", "3")
    _rodar(destino)
    assert medidos == [("notasbr.chave", 3), ("notasbr.chave", None)]


def test_outro_limite_mede_de_novo_e_o_mesmo_limite_reaproveita(
    monkeypatch, tmp_path: Path
) -> None:
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    for limite in ("3", "3", "5"):
        _rodar(destino, "--limite", limite)
    assert medidos == [("notasbr.chave", 3), ("notasbr.chave", 5)]


def test_resultado_completo_guardado_e_reaproveitado_sem_limite(
    monkeypatch, tmp_path: Path
) -> None:
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    _rodar(destino)
    _rodar(destino)
    assert medidos == [("notasbr.chave", None)]


def test_resultado_sem_limite_mas_amostrado_nao_e_reaproveitado(
    monkeypatch, tmp_path: Path
) -> None:
    """Registro com `limite` nulo e `total` menor que `pontos`: a amostra não vale por inteiro."""
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    _rodar(destino)
    (linha,) = json.loads(destino.read_text(encoding="utf-8"))
    linha["total"] = 4
    destino.write_text(json.dumps([linha]), encoding="utf-8")
    _rodar(destino)
    assert len(medidos) == 2


@pytest.mark.parametrize(
    "campo, valor",
    [("critico", False), ("versao", "outro-mutador"), ("sha256", "outro-codigo")],
)
def test_grupo_mutador_ou_codigo_diferente_nao_reaproveita(
    monkeypatch, tmp_path: Path, campo: str, valor: object
) -> None:
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    _rodar(destino)
    (linha,) = json.loads(destino.read_text(encoding="utf-8"))
    linha[campo] = valor
    destino.write_text(json.dumps([linha]), encoding="utf-8")
    _rodar(destino)
    assert len(medidos) == 2


def test_registro_antigo_sem_limite_nem_versao_mede_de_novo(monkeypatch, tmp_path: Path) -> None:
    medidos: list[tuple[str, int | None]] = []
    _medidor(monkeypatch, medidos)
    destino = tmp_path / "r.json"
    _rodar(destino)
    (linha,) = json.loads(destino.read_text(encoding="utf-8"))
    del linha["limite"], linha["versao"]
    destino.write_text(json.dumps([linha]), encoding="utf-8")
    _rodar(destino)
    assert len(medidos) == 2


def test_medicao_guarda_o_limite_e_a_versao(monkeypatch, tmp_path: Path) -> None:
    fonte = "def f(a, b):\n    if a > b:\n        return a + b\n    return a - b\n"
    arquivo = tmp_path / "alvo.py"
    arquivo.write_text(fonte, encoding="utf-8")
    monkeypatch.setattr(mutacao, "_arquivo_sem_importar", lambda _: arquivo)
    monkeypatch.setattr(mutacao, "_rodar_testes", lambda *_: 1)
    monkeypatch.setattr(mutacao, "_baseline_passa", lambda *_: None)
    existentes = len(mutacao.pontos(fonte))
    assert existentes > 2
    amostrado = mutacao.medir("m", ["t"], critico=True, limite=2)
    completo = mutacao.medir("m", ["t"], critico=True)
    assert (amostrado.limite, amostrado.total, amostrado.pontos) == (2, 2, existentes)
    assert (completo.limite, completo.total, completo.pontos) == (None, existentes, existentes)
    assert amostrado.versao == completo.versao == mutacao._versao_do_mutador() != ""


def test_json_de_amostra_nao_e_lido_como_resultados_por_modulo(tmp_path: Path) -> None:
    destino = tmp_path / "amostra.json"
    destino.write_text('{"modulos_no_sorteio": 1}', encoding="utf-8")
    with pytest.raises(SystemExit, match="amostra"):
        mutacao.main(["--grupo", "criticos", "--json", str(destino)])


def test_amostra_nao_sobrescreve_resultados_por_modulo(monkeypatch, tmp_path: Path) -> None:
    destino = tmp_path / "criticos.json"
    destino.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(mutacao, "medir_amostra", lambda *_: {"taxa": 1.0})
    with pytest.raises(SystemExit, match="não o sobrescreve"):
        mutacao.main(["--amostra", "5", "--json", str(destino)])
    assert destino.read_text(encoding="utf-8") == "[]"


def test_amostra_regrava_a_propria_amostra(monkeypatch, tmp_path: Path) -> None:
    destino = tmp_path / "demais.json"
    monkeypatch.setattr(mutacao, "medir_amostra", lambda *_: {"taxa": 1.0})
    assert mutacao.main(["--amostra", "5", "--json", str(destino)]) == 0
    assert mutacao.main(["--amostra", "5", "--json", str(destino)]) == 0
    assert json.loads(destino.read_text(encoding="utf-8")) == {"taxa": 1.0}


@pytest.mark.parametrize("opcao", ["--paralelo", "--limite"])
@pytest.mark.parametrize("valor", ["0", "-2"])
def test_paralelo_e_limite_precisam_ser_positivos(opcao: str, valor: str) -> None:
    with pytest.raises(SystemExit) as saida:
        mutacao.main(["--grupo", "criticos", opcao, valor])
    assert saida.value.code == 2


def test_amostra_zero_e_recusada() -> None:
    with pytest.raises(SystemExit) as saida:
        mutacao.main(["--amostra", "0"])
    assert saida.value.code == 2


def test_nenhuma_bancada_e_recusada_em_vez_de_travar_a_fila() -> None:
    with pytest.raises(ValueError, match="ao menos uma"):
        mutacao.Bancadas(0)


def test_baseline_que_estoura_o_prazo_nao_e_dito_falho(monkeypatch) -> None:
    monkeypatch.setattr(mutacao, "_rodar_testes", lambda *_: mutacao.PRAZO_ESGOTADO)
    with pytest.raises(SystemExit) as saida:
        mutacao._baseline_passa("m", mutacao.Bancadas(1), ["t"])
    assert "passaram de" in str(saida.value) and "já falham" not in str(saida.value)


def test_baseline_que_falha_diz_que_ja_falha(monkeypatch) -> None:
    monkeypatch.setattr(mutacao, "_rodar_testes", lambda *_: 1)
    with pytest.raises(SystemExit, match="já falham"):
        mutacao._baseline_passa("m", mutacao.Bancadas(1), ["t"])


def test_baseline_que_passa_segue(monkeypatch) -> None:
    monkeypatch.setattr(mutacao, "_rodar_testes", lambda *_: 0)
    mutacao._baseline_passa("m", mutacao.Bancadas(1), ["t"])


def test_baseline_lento_da_amostra_tambem_nao_e_dito_falho(monkeypatch) -> None:
    ponto = mutacao.Ponto(0, 1, "Eq -> NotEq")
    monkeypatch.setattr(mutacao, "sortear", lambda _: [("app.main", ponto)])
    monkeypatch.setattr(mutacao, "testes_que_citam", lambda m, _: ["t"])
    monkeypatch.setattr(mutacao, "_rodar_testes", lambda *_: mutacao.PRAZO_ESGOTADO)
    with pytest.raises(SystemExit, match="passaram de"):
        mutacao.medir_amostra(1, mutacao.Bancadas(1))


def test_mutante_que_provoca_a_falha_da_maquina_morre_se_o_controle_passa(monkeypatch) -> None:
    mutante = {mutacao.VAR_MODULO: "m", mutacao.VAR_INDICE: "0"}
    ambientes: list[dict[str, str]] = []

    def run(comando, env, **_):
        ambientes.append(env)
        if mutacao.VAR_MODULO in env:
            return subprocess.CompletedProcess(comando, 1, stdout=b"MemoryError")
        return subprocess.CompletedProcess(comando, 0, stdout=b"1 passed")

    monkeypatch.setattr(mutacao.subprocess, "run", run)
    assert mutacao._rodar_testes(["t"], mutante, 1) == 1
    assert [mutacao.VAR_MODULO in e for e in ambientes] == [True, True, True, False]
    assert all(mutacao.VAR_INDICE not in e for e in ambientes if mutacao.VAR_MODULO not in e)


def test_falha_da_maquina_com_controle_que_tambem_falha_aborta(monkeypatch) -> None:
    mutante = {mutacao.VAR_MODULO: "m", mutacao.VAR_INDICE: "0"}
    _pytest_falso(monkeypatch, *[(1, b"could not connect to server")] * 4)
    with pytest.raises(SystemExit, match="máquina falhou"):
        mutacao._rodar_testes(["t"], mutante, 1)


def test_controle_que_falha_sem_ser_da_maquina_tambem_aborta(monkeypatch) -> None:
    mutante = {mutacao.VAR_MODULO: "m", mutacao.VAR_INDICE: "0"}
    _pytest_falso(monkeypatch, *[(1, b"MemoryError")] * 3, (1, b"AssertionError"))
    with pytest.raises(SystemExit, match="máquina falhou"):
        mutacao._rodar_testes(["t"], mutante, 1)
