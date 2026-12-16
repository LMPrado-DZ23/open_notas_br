from dataclasses import replace

import pytest
from scripts import gerar_estado, gerar_matriz, gerar_painel, matriz


def _inicial_cte_os() -> matriz.Celula:
    """Uma célula do CT-e OS no estado inicial (sem evidência), como nasce uma célula nova.

    Todas as células agregadas do CT-e OS já saíram do estado inicial; a primeira volta a ele aqui.
    """
    return replace(
        matriz._CELULAS_CTE_OS[0],
        implementacao=matriz.Implementacao.NOT_STARTED,
        validacao=matriz.Validacao.NONE,
        dependencia=matriz.Dependencia.NONE,
        evidencia="",
        nota="",
        fonte="",
    )


def _demais_cte_os() -> tuple[matriz.Celula, ...]:
    return matriz._CELULAS_CTE_OS[1:]


def test_matriz_v7_inclui_documentos_e_dominios_universais_sem_inferir_estado() -> None:
    assert matriz.validar() == []
    assert "CT-e OS (67)" in matriz.DOCUMENTOS
    agregadas = [
        c for c in matriz.CELULAS if c.documento == "CT-e OS (67)" and c.escopo == matriz.Escopo()
    ]
    assert len(agregadas) == len(matriz.CAPACIDADES)
    # Célula nova só sai do estado inicial com evidência que existe; sem evidência, fica como nasceu.
    for c in (*matriz._CELULAS_CTE_OS, *matriz.CELULAS_UNIVERSAIS):
        inicial = (c.implementacao, c.validacao, c.dependencia) == (
            matriz.Implementacao.NOT_STARTED,
            matriz.Validacao.NONE,
            matriz.Dependencia.NONE,
        )
        pesquisada = (
            c.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
            and c.validacao is matriz.Validacao.NONE
            and bool(c.nota)
        )
        assert inicial or pesquisada or matriz._evidencia_existe(c), (
            f"{c.documento} x {c.capacidade}"
        )


def test_matriz_v7_tem_taxa_por_regime_e_tributo_com_chave_estruturada() -> None:
    tributarias = [
        c for c in matriz.CELULAS_UNIVERSAIS if c.documento == "Motor tributário universal"
    ]
    pares = {(c.escopo.regime, c.escopo.tributo) for c in tributarias}
    assert len(tributarias) == len(matriz._REGIMES_TRIBUTARIOS) * len(matriz._TRIBUTOS_UNIVERSAIS)
    assert pares == {
        (regime, tributo)
        for regime in matriz._REGIMES_TRIBUTARIOS
        for tributo in matriz._TRIBUTOS_UNIVERSAIS
    }
    assert all(c.mapeamento_escopo is matriz.MapeamentoEscopo.PENDENTE for c in tributarias)


def test_celulas_universais_tem_chave_e_nao_declaram_mapeamento_completo() -> None:
    assert matriz.CELULAS_UNIVERSAIS
    assert all(c.escopo != matriz.Escopo() for c in matriz.CELULAS_UNIVERSAIS)
    assert all(
        c.mapeamento_escopo is matriz.MapeamentoEscopo.PENDENTE for c in matriz.CELULAS_UNIVERSAIS
    )
    # O recorte pendente é informação; não apaga o percentual (aceite do E1: numerador/denominador).
    assert matriz.progresso_escopo() == matriz.progresso_inventario()
    assert matriz.escopos_pendentes() == len(matriz.CELULAS)


def test_mapeamento_tributario_completo_exige_uf_operacao_vigencia_e_fonte() -> None:
    incompleta = matriz._c(
        "Motor tributário universal",
        matriz.CAPACIDADES_UNIVERSAIS[10],
        matriz.Implementacao.NOT_STARTED,
        nota="combinação candidata",
        escopo=matriz.Escopo(regime="Lucro Real", tributo="ICMS"),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    erros = matriz._validar_mapeamento_escopo(incompleta)

    assert any("fonte rastreável" in erro for erro in erros)
    assert any("identidade, uf, operacao, vigencia" in erro for erro in erros)


def test_mapeamento_municipal_completo_rejeita_perfil_agregado() -> None:
    incompleta = matriz._c(
        "NFS-e municipal por padrão",
        matriz.CAPACIDADES_UNIVERSAIS[0],
        matriz.Implementacao.NOT_STARTED,
        fonte="fonte oficial registrada",
        escopo=matriz.Escopo(
            identidade="emitente cadastrado",
            uf="GO",
            municipio="5200258",
            ambiente="todos",
            padrao="ABRASF",
            versao="2.04",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    erros = matriz._validar_mapeamento_escopo(incompleta)

    assert any("eixos ainda agregados: ambiente" in erro for erro in erros)


def test_mapeamento_completo_valida_uf_e_codigo_ibge_municipal() -> None:
    invalida = matriz._c(
        "NFS-e municipal por padrão",
        matriz.CAPACIDADES_UNIVERSAIS[0],
        matriz.Implementacao.NOT_STARTED,
        fonte="fonte oficial registrada",
        escopo=matriz.Escopo(
            identidade="emitente cadastrado",
            uf="ZZ",
            municipio="520025",
            ambiente="producao restrita",
            padrao="ABRASF",
            versao="2.04",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    erros = matriz._validar_mapeamento_escopo(invalida)

    assert any("UF não consta em data/ibge_ufs.json" in erro for erro in erros)
    assert any("código IBGE de 7 dígitos" in erro for erro in erros)


def test_mapeamento_completo_rejeita_codigo_municipal_inexistente() -> None:
    inexistente = matriz._c(
        "NFS-e municipal por padrão",
        matriz.CAPACIDADES_UNIVERSAIS[0],
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(
            identidade="emitente cadastrado",
            uf="GO",
            municipio="9999999",
            ambiente="produção restrita",
            padrao="ABRASF",
            versao="2.04",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any(
        "município não consta em data/ibge_municipios.json" in erro
        for erro in matriz._validar_mapeamento_escopo(inexistente)
    )


def test_mapeamento_documental_completo_exige_identidade() -> None:
    sem_identidade = matriz._c(
        "NF-e (55)",
        "geração",
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(
            uf="GO",
            ambiente="produção restrita",
            versao="4.00",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any(
        "mapeamento completo sem eixos identidade" in erro
        for erro in matriz._validar_mapeamento_escopo(sem_identidade)
    )


@pytest.mark.parametrize("ambiente", ["todos os ambientes", "qualquer ambiente"])
def test_mapeamento_completo_rejeita_agregados_em_texto_livre(ambiente: str) -> None:
    agregado = matriz._c(
        "NF-e (55)",
        "geração",
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(
            identidade="CNPJ emitente configurado",
            uf="GO",
            ambiente=ambiente,
            versao="4.00",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any(
        "eixos ainda agregados: ambiente" in erro
        for erro in matriz._validar_mapeamento_escopo(agregado)
    )


def test_mapeamento_backend_recusa_requisito_desconhecido() -> None:
    desconhecido = matriz._c(
        "Capacidades de backend (V7 §10)",
        "requisito inventado",
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(requisito="V7 §10.99"),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any(
        "requisito de backend desconhecido" in erro
        for erro in matriz._validar_mapeamento_escopo(desconhecido)
    )


def test_mapeamento_1010_exige_documento_fiscal_discriminado() -> None:
    agregado = matriz._c(
        "Capacidades de backend (V7 §10)",
        "infRespTec e CSRT por UF em cofre (V7 §10.10)",
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(uf="GO", identidade="emitente configurado", requisito="V7 §10.10"),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any("documento_fiscal" in erro for erro in matriz._validar_mapeamento_escopo(agregado))


def test_mapeamento_1010_recusa_documento_fiscal_desconhecido() -> None:
    invalido = matriz._c(
        "Capacidades de backend (V7 §10)",
        "infRespTec e CSRT por UF em cofre (V7 §10.10)",
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(
            uf="GO",
            identidade="emitente configurado",
            documento_fiscal="NF-e imaginária",
            requisito="V7 §10.10",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    assert any(
        "documento fiscal desconhecido" in erro
        for erro in matriz._validar_mapeamento_escopo(invalido)
    )


def test_mapeamento_completo_exige_fonte_existente_ou_https() -> None:
    tributaria = matriz._c(
        "Motor tributário universal",
        matriz.CAPACIDADES_UNIVERSAIS[10],
        matriz.Implementacao.NOT_STARTED,
        fonte="fonte anotada sem caminho",
        escopo=matriz.Escopo(
            uf="GO",
            regime="Lucro Real",
            tributo="ICMS",
            operacao="saída interestadual",
            vigencia="2026-01-01/2026-12-31",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )

    erros = matriz._validar_mapeamento_escopo(tributaria)

    assert any(
        "fonte de mapeamento não é URL HTTPS nem arquivo existente" in erro for erro in erros
    )
    assert len(matriz._UFS_IBGE) == 27


def test_matriz_v7_distingue_padrao_municipal_e_operacao() -> None:
    municipais = [
        c
        for c in matriz.CELULAS_UNIVERSAIS
        if c.documento in ("NFS-e municipal (ABRASF)", "NFS-e municipal por padrão")
    ]
    basicas = ("emissão", "consulta", "cancelamento")
    # Só o ABRASF 2.04 tem as demais operações do WSDL oficial; driver específico nasce com as três básicas.
    outras = (
        "substituição",
        "lote síncrono",
        "serviços prestados",
        "serviços tomados",
        "faixa de NFS-e",
    )
    assert len(municipais) == 3 + len(basicas) + len(outras)
    assert {(c.escopo.padrao, c.escopo.versao, c.escopo.operacao) for c in municipais} == {
        ("ABRASF", "2.04", operacao) for operacao in (*basicas, *outras)
    } | {("driver municipal específico", "por documentar", operacao) for operacao in basicas}


def test_matriz_detecta_celula_universal_removida(monkeypatch: pytest.MonkeyPatch) -> None:
    removida = matriz.CELULAS_UNIVERSAIS[0]
    monkeypatch.setattr(matriz, "CELULAS", tuple(c for c in matriz.CELULAS if c != removida))
    assert any("célula universal E1 ausente" in erro for erro in matriz.validar())


def test_matriz_detecta_chave_duplicada_no_mesmo_escopo(monkeypatch: pytest.MonkeyPatch) -> None:
    celula = matriz.CELULAS_UNIVERSAIS[0]
    monkeypatch.setattr(matriz, "CELULAS", (*matriz.CELULAS, celula))
    assert any("célula duplicada" in erro for erro in matriz.validar())


def test_matriz_rejeita_categoria_e_capacidade_desconhecidas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desconhecida = replace(matriz.CELULAS_UNIVERSAIS[0], documento="inventado")
    capacidade = replace(matriz.CELULAS_UNIVERSAIS[1], capacidade="inventada")
    monkeypatch.setattr(matriz, "CELULAS", (*matriz.CELULAS, desconhecida, capacidade))
    erros = matriz.validar()
    assert any("documento desconhecido" in erro for erro in erros)
    assert any("capacidade desconhecida" in erro for erro in erros)


def test_matriz_rejeita_estado_sem_evidencia_nas_novas_celulas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alterada = replace(_inicial_cte_os(), implementacao=matriz.Implementacao.IMPLEMENTED)
    monkeypatch.setattr(matriz, "_CELULAS_CTE_OS", (alterada, *_demais_cte_os()))
    assert any("NOT_STARTED/NONE/NONE" in erro for erro in matriz.validar())


def test_progresso_publica_numerador_e_denominador_mesmo_com_recorte_pendente(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matriz,
        "CELULAS",
        (
            matriz._c(
                "x",
                "integrada",
                matriz.Implementacao.IMPLEMENTED,
                matriz.Validacao.TESTED_INTEGRATION,
            ),
            matriz._c(
                "x",
                "local",
                matriz.Implementacao.IMPLEMENTED,
                matriz.Validacao.TESTED_LOCAL,
            ),
            matriz._c("x", "aberta", matriz.Implementacao.NOT_STARTED),
            matriz._c(
                "x",
                "na",
                matriz.Implementacao.NOT_APPLICABLE,
                fonte="docs/ESCOPO.md",
            ),
        ),
    )
    assert matriz.progresso_inventario() == (1, 3, 1)
    assert matriz.progresso_escopo() == (1, 3, 1)
    assert matriz.escopos_pendentes() == 4


def test_progresso_tira_na_com_fonte_do_denominador(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        matriz,
        "CELULAS",
        (
            matriz._c(
                "x",
                "integrada",
                matriz.Implementacao.IMPLEMENTED,
                matriz.Validacao.TESTED_INTEGRATION,
                evidencia="tests/test_matriz_universal.py",
                fonte="docs/ESCOPO.md",
                mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
            ),
            matriz._c(
                "x",
                "na",
                matriz.Implementacao.NOT_APPLICABLE,
                fonte="docs/ESCOPO.md",
                mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
            ),
        ),
    )
    assert matriz.progresso_escopo() == (1, 1, 1)


def test_progresso_nao_conta_mapeamento_completo_sem_validacao_semantica(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalida = matriz._c(
        "NFS-e municipal por padrão",
        matriz.CAPACIDADES_UNIVERSAIS[0],
        matriz.Implementacao.NOT_STARTED,
        fonte="docs/ESCOPO.md",
        escopo=matriz.Escopo(
            identidade="emitente cadastrado",
            uf="GO",
            municipio="9999999",
            ambiente="produção restrita",
            padrao="ABRASF",
            versao="2.04",
            operacao="emissão",
        ),
        mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
    )
    monkeypatch.setattr(matriz, "CELULAS", (invalida,))

    assert matriz.escopos_pendentes() == 1
    assert matriz.progresso_escopo() == (0, 1, 0)


def test_progresso_v7_recusa_denominador_vazio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        matriz,
        "CELULAS",
        (
            matriz._c(
                "x",
                "na",
                matriz.Implementacao.NOT_APPLICABLE,
                fonte="docs/ESCOPO.md",
                mapeamento_escopo=matriz.MapeamentoEscopo.COMPLETO,
            ),
        ),
    )
    with pytest.raises(ValueError, match="sem células aplicáveis"):
        matriz.progresso_escopo()


def test_geradores_publicam_mesmo_percentual_v7_e_conferem_drift() -> None:
    concluidas, aplicaveis, na = matriz.progresso_inventario()
    conteudo_matriz = gerar_matriz.render()
    percentual = f"{concluidas / aplicaveis:.2%}"
    assert (
        f"Cobertura funcional V7: {concluidas}/{aplicaveis} células concluídas** ({percentual})"
        in conteudo_matriz
    )
    assert "NÃO CALCULÁVEL" not in conteudo_matriz
    assert f"{matriz.escopos_pendentes()}/{len(matriz.CELULAS)} células" in conteudo_matriz
    assert "não significam cobertura de todas as UFs" in conteudo_matriz
    assert (
        "MapeamentoEscopo.COMPLETO` exige fonte rastreável e eixos específicos" in conteudo_matriz
    )

    estrutura: dict[str, int | str] = {
        "rotas": 1,
        "tabelas": 1,
        "migrations": 1,
        "head": "0033",
        "municipios": 5571,
        "ufs": 27,
        "escopo_v7_concluidas": concluidas,
        "escopo_v7_aplicaveis": aplicaveis,
        "escopo_v7_na": na,
        "escopo_v7_percentual": percentual,
        "escopo_v7_mapeamento_pendente": matriz.escopos_pendentes(),
    }
    painel = gerar_painel.montar(estrutura, testes=None)
    assert gerar_painel.conferir(painel, estrutura) is None
    assert gerar_painel.conferir(painel.replace(percentual, "99.99%"), estrutura) is not None

    medicoes: dict[str, str | int] = {
        "sha": "a8d5f96",
        "sha_completo": "a8d5f96e3afc407b668d29220465f81174488c8e",
        "data": "2026-12-09",
        "rotas": 1,
        "tabelas": 1,
        "migrations": 1,
        "head": "0033",
        "escopo_v7_concluidas": concluidas,
        "escopo_v7_aplicaveis": aplicaveis,
        "escopo_v7_na": na,
        "escopo_v7_percentual": percentual,
        "escopo_v7_mapeamento_pendente": matriz.escopos_pendentes(),
    }
    estado = gerar_estado.montar(medicoes, testes=1)
    assert f"| Escopo fiscal universal V7 | {percentual};" in estado
    assert f"concluídas/aplicáveis {concluidas}/{aplicaveis}" in estado


def test_gerar_painel_sem_reexecutar_suite_escreve_valores_da_matriz(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    concluidas, aplicaveis, na = matriz.progresso_inventario()
    percentual = f"{concluidas / aplicaveis:.2%}"
    estrutura: dict[str, int | str] = {
        "rotas": 1,
        "tabelas": 1,
        "migrations": 1,
        "head": "0033",
        "municipios": 5571,
        "ufs": 27,
        "escopo_v7_concluidas": concluidas,
        "escopo_v7_aplicaveis": aplicaveis,
        "escopo_v7_na": na,
        "escopo_v7_percentual": percentual,
        "escopo_v7_mapeamento_pendente": matriz.escopos_pendentes(),
    }
    destino = tmp_path / "painel.md"
    monkeypatch.setattr(gerar_painel, "medir_estrutura", lambda: estrutura)
    monkeypatch.setattr(gerar_painel, "medir_testes", lambda: pytest.fail("suíte não deve rodar"))
    monkeypatch.setattr(gerar_painel, "PAINEL", destino)

    assert gerar_painel.main(["--no-tests"]) == 0
    assert f"| Cobertura fiscal universal V7 | {percentual};" in destino.read_text(encoding="utf-8")


def test_celula_nova_avanca_com_evidencia_existente(monkeypatch: pytest.MonkeyPatch) -> None:
    avancada = replace(
        _inicial_cte_os(),
        implementacao=matriz.Implementacao.IMPLEMENTED,
        validacao=matriz.Validacao.TESTED_INTEGRATION,
        dependencia=matriz.Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_matriz_universal.py",
    )
    monkeypatch.setattr(matriz, "_CELULAS_CTE_OS", (avancada, *_demais_cte_os()))
    assert not any("NOT_STARTED/NONE/NONE" in erro for erro in matriz.validar())


def test_celula_nova_vira_na_so_com_fonte(monkeypatch: pytest.MonkeyPatch) -> None:
    com_fonte = replace(
        _inicial_cte_os(),
        implementacao=matriz.Implementacao.NOT_APPLICABLE,
        fonte="docs/ESCOPO.md",
    )
    monkeypatch.setattr(matriz, "_CELULAS_CTE_OS", (com_fonte, *_demais_cte_os()))
    assert not any("NOT_STARTED/NONE/NONE" in erro for erro in matriz.validar())


def test_celula_nova_com_evidencia_inexistente_continua_recusada(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fantasma = replace(
        _inicial_cte_os(),
        implementacao=matriz.Implementacao.IMPLEMENTED,
        evidencia="docs/arquivo-que-nao-existe.md",
    )
    monkeypatch.setattr(matriz, "_CELULAS_CTE_OS", (fantasma, *_demais_cte_os()))
    assert any("NOT_STARTED/NONE/NONE" in erro for erro in matriz.validar())
