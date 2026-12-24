"""PGDAS-D: domínio oficial, conferência pela prévia do Simples e leitura das respostas (sem banco, sem rede).

Contraprova com fonte: a página de mensagens do PGDAS-D traz, no exemplo da `MSG_ISN_035`, os valores calculados
pela Receita para uma declaração de Anexo I (IRPJ 2,20; CSLL 1,40; COFINS 5,10; PIS 1,10; CPP 16,60; ICMS 13,60
— R$ 40,00, 4% de R$ 1.000,00, a 1ª faixa). A prévia do motor, com a partilha da LC 123, chega aos mesmos
centavos. A entrada do exemplo não é publicada: a receita de R$ 1.000,00 na 1ª faixa é a que fecha o total.
"""

from __future__ import annotations

import html
import re
from decimal import Decimal

import pytest
from app.integra_contador import conferencia_simples, pgdasd
from app.integra_contador.pgdasd import Declaracao
from app.tributario.simples import NaoSuportado

from tests.test_matriz_integra_contador import _estrutura, _paginas

PAGINA = "pt__solucoes__integra-sn__pgdasd__{}.html"


def _declaracao(*atividades: dict, **campos: object) -> Declaracao:
    total = sum(Decimal(a["valorAtividade"]) for a in atividades)
    return Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": str(total),
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {"cnpjCompleto": "11444777000161", "atividades": list(atividades)}
            ],
            **campos,
        }
    )


def _atividade(id_atividade: int, valor: str, **receita: object) -> dict:
    return {
        "idAtividade": id_atividade,
        "valorAtividade": valor,
        "receitasAtividade": [{"valor": valor, **receita}],
    }


def test_codigos_de_tributo_sao_os_do_dominio_oficial() -> None:
    estrutura = _estrutura(_paginas()[PAGINA.format("dados_de_dominio")].decode("utf-8"))
    linhas = {
        int(linha[0]): linha[1]
        for _, tabela in estrutura.tabelas
        for linha in tabela
        if len(linha) == 2 and linha[0].isdigit() and len(linha[0]) == 4
    }
    assert linhas == {
        1001: "IRPJ",
        1002: "CSLL",
        1004: "COFINS",
        1005: "PIS",
        1006: "INSS/CPP",
        1007: "ICMS",
        1008: "IPI",
        1010: "ISS",
    }
    assert set(pgdasd.CODIGO_DO_TRIBUTO.values()) == set(linhas)


def test_previa_reproduz_os_valores_calculados_do_exemplo_oficial() -> None:
    texto = " ".join(_estrutura(_paginas()[PAGINA.format("mensagens")].decode("utf-8")).textos)
    exemplo = re.search(r"Valores Calculados \(Tributo:Valor\): ((?:\d{4}:\d+,\d{2} ?)+)", texto)
    assert exemplo is not None
    oficiais = {
        int(codigo): Decimal(valor.replace(",", "."))
        for codigo, valor in re.findall(r"(\d{4}):(\d+,\d{2})", exemplo.group(1))
    }
    calculados = conferencia_simples.valores_devidos(
        pa=202101,
        declaracao=_declaracao(_atividade(1, "1000.00")),
        sublimite_excedido=False,
        rbt12=Decimal("100000.00"),
        anexos={1: "I"},
    )
    assert {v.codigoTributo: v.valor for v in calculados} == oficiais


def test_previa_soma_as_atividades_e_omite_tributo_zerado() -> None:
    valores = conferencia_simples.valores_devidos(
        pa=202610,
        declaracao=_declaracao(_atividade(1, "600.00"), _atividade(4, "400.00")),
        sublimite_excedido=False,
        rbt12=Decimal("100000.00"),
        anexos={1: "I", 4: "II"},
    )
    assert {v.codigoTributo for v in valores} == {1001, 1002, 1004, 1005, 1006, 1007, 1008}
    zerado = conferencia_simples.valores_devidos(
        pa=202610,
        declaracao=_declaracao(_atividade(1, "0.01")),
        sublimite_excedido=False,
        rbt12=Decimal("100000.00"),
        anexos={1: "I"},
    )
    assert all(v.valor > 0 for v in zerado)


@pytest.mark.parametrize(
    ("atividade", "anexos", "motivo"),
    [
        (_atividade(1, "10.00"), {}, "ANEXO_NAO_INFORMADO"),
        (_atividade(3, "10.00"), {3: "I"}, "RECEITA_EXTERNA"),
        (
            _atividade(1, "10.00", qualificacoesTributarias=[{"codigoTributo": 1007, "id": 1}]),
            {1: "I"},
            "QUALIFICACAO_TRIBUTARIA",
        ),
    ],
)
def test_previa_recusa_com_motivo(atividade: dict, anexos: dict, motivo: str) -> None:
    with pytest.raises(pgdasd.ConferenciaNaoSuportada) as erro:
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao(atividade),
            sublimite_excedido=False,
            rbt12=Decimal("1000"),
            anexos=anexos,
        )
    assert erro.value.motivo == motivo


def test_atividade_com_substituicao_e_recusada() -> None:
    with pytest.raises(NaoSuportado):
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao(_atividade(2, "10.00")),
            sublimite_excedido=False,
            rbt12=Decimal("1000"),
            anexos={2: "I"},
        )


def test_substituicao_em_uma_atividade_recusa_o_anexo_inteiro_sem_valor_parcial() -> None:
    """Contraprova: ST numa atividade não exclui ICMS de parte da receita — a conferência inteira é recusada.

    A receita da atividade 2 não traz a qualificação por tributo (`conferencia_simples._da_mercadoria`:
    SIMPLES_ST_NAO_SUPORTADA). Nenhum valor sai, e o ICMS da atividade 1 nunca é tirado junto.
    """
    with pytest.raises(NaoSuportado) as erro:
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao(_atividade(1, "600.00"), _atividade(2, "400.00")),
            sublimite_excedido=False,
            rbt12=Decimal("100000.00"),
            anexos={1: "I", 2: "I"},
        )
    assert erro.value.codigo == "SIMPLES_ST_NAO_SUPORTADA"


def test_dados_da_entrega_seguem_o_leiaute() -> None:
    dados = pgdasd.dados_da_entrega(
        contribuinte="11444777000161",
        pa=202610,
        tipo="retificadora",
        declaracao=_declaracao(_atividade(1, "10.00")),
        valores=[pgdasd.ValorDevido(codigoTributo=1001, valor=Decimal("0.40"))],
        transmitir=False,
    )
    assert dados["indicadorTransmissao"] is False
    assert dados["indicadorComparacao"] is True
    assert dados["declaracao"]["tipoDeclaracao"] == 2
    assert "receitaPaCaixaInterno" not in dados["declaracao"]  # nulo não vai
    assert dados["valoresParaComparacao"] == [{"codigoTributo": 1001, "valor": Decimal("0.40")}]


@pytest.mark.parametrize(
    ("dados", "esperado"),
    [
        (None, (set(), set())),
        ({"anoCalendario": 2026}, (set(), set())),
        (
            {
                "periodo": {
                    "operacoes": [
                        {"indiceDeclaracao": {"numeroDeclaracao": "1" * 17}, "indiceDas": None},
                        {"indiceDeclaracao": None, "indiceDas": {"numeroDas": "9" * 17}},
                        {"tipoOperacao": "DAS Avulso", "indiceDas": None},
                        {"tipoOperacao": "Tipo que a fonte não mostra"},
                    ]
                }
            },
            ({"1" * 17}, {"9" * 17}),
        ),
        ({"periodos": [{"operacoes": None}]}, (set(), set())),
    ],
)
def test_numeros_do_indice(dados: object, esperado: tuple[set[str], set[str]]) -> None:
    assert pgdasd.numeros_do_indice(dados) == esperado


@pytest.mark.parametrize(
    ("dados", "esperado"),
    [
        (None, None),
        ([], None),
        (["texto"], None),
        ([{"detalhamento": {"numeroDocumento": "07000000000000001"}}], "07000000000000001"),
        # O exemplo oficial do GERARDAS12 chama o objeto de `detalhamentoDas`; a tabela, de `detalhamento`.
        ([{"detalhamentoDas": {"numeroDocumento": "07000000000000002"}}], "07000000000000002"),
        ([{"detalhamento": {"numeroDocumento": None}}], None),
        ([{"detalhamento": {"numeroDocumento": "0700000000000001"}}], None),
        ([{"detalhamento": {"numeroDocumento": "070000000000000001"}}], None),
        ([{"detalhamento": {"numeroDocumento": 12345678901234567}}], None),
    ],
)
def test_numero_do_das(dados: object, esperado: str | None) -> None:
    assert pgdasd.numero_do_das(dados) == esperado


@pytest.mark.parametrize(
    "numero", ["123", "1" * 18, "1" * 16 + "٣", "1" * 17 + "\n", int("1" * 17)]
)
@pytest.mark.parametrize(
    ("grupo", "campo"), [("indiceDeclaracao", "numeroDeclaracao"), ("indiceDas", "numeroDas")]
)
def test_indice_com_numero_fora_das_17_posicoes_e_erro(
    grupo: str, campo: str, numero: object
) -> None:
    with pytest.raises(pgdasd.NumeroForaDoFormato) as erro:
        pgdasd.numeros_do_indice({"periodo": {"operacoes": [{grupo: {campo: numero}}]}})
    assert str(numero) not in str(erro.value)


@pytest.mark.parametrize(
    ("grupo", "campo"), [("indiceDeclaracao", "numeroDeclaracao"), ("indiceDas", "numeroDas")]
)
@pytest.mark.parametrize("caso", ["vazio", "nulo", "sem a chave", "objeto vazio", "lista", "texto"])
def test_objeto_do_indice_presente_sem_numero_e_erro(grupo: str, campo: str, caso: str) -> None:
    """Pular o item faria o período parecer sem declaração, e a original sairia por cima da que existe."""
    objeto = {
        "vazio": {campo: "", "dataHoraTransmissao": "20220331032512"},
        "nulo": {campo: None},
        "sem a chave": {"dataHoraTransmissao": "20220331032512"},
        "objeto vazio": {},
        "lista": [],
        "texto": "",
    }[caso]
    outro = {"indiceDas": "indiceDeclaracao", "indiceDeclaracao": "indiceDas"}[grupo]
    boa = {"indiceDeclaracao": {"numeroDeclaracao": "1" * 17}, "indiceDas": None}
    operacoes = [boa, {grupo: objeto, outro: None}]
    with pytest.raises(pgdasd.NumeroForaDoFormato):
        pgdasd.numeros_do_indice({"periodo": {"operacoes": operacoes}})


def _tipos_do_exemplo_oficial() -> dict[str, set[tuple[bool, bool]]]:
    """tipoOperacao -> {(tem indiceDeclaracao, tem indiceDas)} no JSON formatado da página."""
    pagina = _paginas()[PAGINA.format("exemplos__retorno_consultar_declaracao_por_ac_pa")]
    texto = html.unescape(re.sub(r"<[^>]+>", "", pagina.decode("utf-8")))
    formatado = texto[texto.index('Json do campo "dados" Nesse') :]
    tipos: dict[str, set[tuple[bool, bool]]] = {}
    for operacao in formatado.split('"tipoOperacao": "')[1:]:
        tipo = operacao[: operacao.index('"')]
        tem = [
            re.search(rf'"{grupo}": (null|\{{)', operacao)[1] == "{"  # type: ignore[index]
            for grupo in ("indiceDeclaracao", "indiceDas")
        ]
        tipos.setdefault(tipo, set()).add((tem[0], tem[1]))
    return tipos


def test_no_exemplo_oficial_cada_tipo_traz_sempre_o_seu_objeto() -> None:
    assert _tipos_do_exemplo_oficial() == {
        "Original": {(True, False)},
        "Retificadora": {(True, False)},
        "Geração de DAS": {(False, True)},
    }
    pagina = _paginas()[PAGINA.format("servicos__consultar_declaracao_por_ano_pa")].decode("utf-8")
    descricao = next(
        linha[1]
        for _, tabela in _estrutura(pagina).tabelas
        for linha in tabela
        if linha[0] == "tipoOperacao"
    )
    assert "(Declaração Original; Declaração Retificadora; Geração de DAS;" in descricao


@pytest.mark.parametrize("ausencia", [{}, {"indiceDeclaracao": None, "indiceDas": None}])
def test_operacao_sem_o_objeto_do_seu_tipo_e_indice_contraditorio(
    ausencia: dict[str, None],
) -> None:
    for tipo in (*_tipos_do_exemplo_oficial(), "Declaração Original", "Declaração Retificadora"):
        with pytest.raises(pgdasd.NumeroForaDoFormato):
            pgdasd.numeros_do_indice(
                {"periodo": {"operacoes": [{"tipoOperacao": tipo, **ausencia}]}}
            )


@pytest.mark.parametrize(
    "operacao",
    [
        {"tipoOperacao": "Original", "indiceDas": {"numeroDas": "9" * 17}},
        {"tipoOperacao": "Geração de DAS", "indiceDeclaracao": {"numeroDeclaracao": "1" * 17}},
    ],
)
def test_o_objeto_do_outro_tipo_nao_serve(operacao: dict[str, object]) -> None:
    with pytest.raises(pgdasd.NumeroForaDoFormato):
        pgdasd.numeros_do_indice({"periodo": {"operacoes": [operacao]}})


def test_exemplo_oficial_diz_que_nao_ha_com_null_e_nunca_com_objeto_vazio() -> None:
    pagina = _paginas()[PAGINA.format("exemplos__retorno_consultar_declaracao_por_ac_pa")]
    texto = html.unescape(re.sub(r"<[^>]+>", "", pagina.decode("utf-8")))
    formatado = texto[texto.index('Json do campo "dados"') :]
    for grupo, campo in (("indiceDeclaracao", "numeroDeclaracao"), ("indiceDas", "numeroDas")):
        formas = re.findall(rf'"{grupo}": (null|\{{\s*"{campo}": "[0-9]{{17}}")', formatado)
        assert "null" in formas
        assert len(set(formas)) > 1
        assert len(formas) == formatado.count(f'"{grupo}"')


def test_exemplo_oficial_do_indice_passa_na_forma_exigida() -> None:
    texto = " ".join(
        _estrutura(
            _paginas()[PAGINA.format("exemplos__retorno_consultar_declaracao_por_ac_pa")].decode(
                "utf-8"
            )
        ).textos
    )
    declaracoes = set(re.findall(r'numeroDeclaracao\\": ?\\"([^"\\]+)', texto))
    das = set(re.findall(r'numeroDas\\": ?\\"([^"\\]+)', texto))
    assert declaracoes and das
    operacoes = [{"indiceDeclaracao": {"numeroDeclaracao": n}} for n in sorted(declaracoes)] + [
        {"indiceDas": {"numeroDas": n}} for n in sorted(das)
    ]
    assert pgdasd.numeros_do_indice({"periodo": {"operacoes": operacoes}}) == (declaracoes, das)


def test_exemplo_oficial_de_entrada_prova_o_arredondamento_por_atividade() -> None:
    """Página da entrega: atividade 1 (4.000,00, Anexo I, 4%) e 10 (6.000,00, Anexo III, 6%), 1ª faixa.

    Cofins 4.000 x 4% x 12,74% = 20,384 e 6.000 x 6% x 12,82% = 46,152: 20,38 + 46,15 = **66,53** (somando antes,
    66,54). PIS 160 x 2,76% = 4,416 e 360 x 2,78% = 10,008: 4,42 + 10,01 = **14,43** (somando antes, 14,42). O ICMS do
    exemplo é valor fixo e fica fora. Prova por atividade; por receita da mesma atividade é inferência (ADR 0044).
    """
    pagina = _paginas()[PAGINA.format("servicos__entregar_declaracao_mensal_entrada")].decode(
        "utf-8"
    )
    texto = " ".join(" ".join(_estrutura(pagina).textos).split())
    comparacao = texto[texto.rindex('"valoresParaComparacao"') :]
    pares = re.findall(r'"codigoTributo" ?: ?(\d{4}) ?, ?"valor" ?: ?([\d.]+)', comparacao)
    oficiais = {int(codigo): Decimal(valor) for codigo, valor in pares}
    assert (oficiais[1004], oficiais[1005]) == (Decimal("66.53"), Decimal("14.43"))
    assert oficiais.pop(1007) == Decimal("100.00")  # valorFixoIcms do exemplo
    calculados = conferencia_simples.valores_devidos(
        pa=202101,
        declaracao=_declaracao(_atividade(1, "4000.00"), _atividade(10, "6000.00")),
        rbt12=Decimal("400.00"),
        anexos={1: "I", 10: "III"},
        sublimite_excedido=False,
    )
    assert {v.codigoTributo: v.valor for v in calculados if v.codigoTributo != 1007} == oficiais
