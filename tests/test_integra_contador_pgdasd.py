"""PGDAS-D: domínio oficial, conferência pela prévia do Simples e leitura das respostas (sem banco, sem rede).

Contraprova com fonte: a página de mensagens do PGDAS-D traz, no exemplo da `MSG_ISN_035`, os valores calculados
pela Receita para uma declaração de Anexo I (IRPJ 2,20; CSLL 1,40; COFINS 5,10; PIS 1,10; CPP 16,60; ICMS 13,60
— R$ 40,00, 4% de R$ 1.000,00, a 1ª faixa). A prévia do motor, com a partilha da LC 123, chega aos mesmos
centavos. A entrada do exemplo não é publicada: a receita de R$ 1.000,00 na 1ª faixa é a que fecha o total.
"""

from __future__ import annotations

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


def test_atividades_com_substituicao_e_exterior_sao_as_do_dominio() -> None:
    estrutura = _estrutura(_paginas()[PAGINA.format("dados_de_dominio")].decode("utf-8"))
    tabela = next(t for _, t in estrutura.tabelas if any(linha[:1] == ["43"] for linha in t))
    atividades = {int(linha[0]): linha[1] for linha in tabela if linha[0].isdigit()}
    exterior = {
        i for i, texto in atividades.items() if "exterior" in texto and "exceto" not in texto
    }
    com_st = {
        i
        for i, texto in atividades.items()
        if texto.startswith("Com ") or re.search(r"\bcom (retenção|substituição tributária)", texto)
    }
    assert com_st == pgdasd.ATIVIDADES_COM_SUBSTITUICAO
    assert len(atividades) == 43
    # Exterior: descrição da linha ou do grupo ("... para o exterior"); a conferência é por id.
    assert exterior <= pgdasd.ATIVIDADES_EXTERIOR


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
        rbt12=Decimal("100000.00"),
        anexos={1: "I"},
    )
    assert {v.codigoTributo: v.valor for v in calculados} == oficiais


def test_previa_soma_por_anexo_e_omite_tributo_zerado() -> None:
    valores = conferencia_simples.valores_devidos(
        pa=202610,
        declaracao=_declaracao(_atividade(1, "600.00"), _atividade(4, "400.00")),
        rbt12=Decimal("100000.00"),
        anexos={1: "I", 4: "II"},
    )
    assert {v.codigoTributo for v in valores} == {1001, 1002, 1004, 1005, 1006, 1007, 1008}
    zerado = conferencia_simples.valores_devidos(
        pa=202610,
        declaracao=_declaracao(_atividade(1, "0.01")),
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
            pa=202610, declaracao=_declaracao(atividade), rbt12=Decimal("1000"), anexos=anexos
        )
    assert erro.value.motivo == motivo


def test_atividade_com_substituicao_vai_ao_motor_que_recusa() -> None:
    with pytest.raises(NaoSuportado):
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao(_atividade(2, "10.00")),
            rbt12=Decimal("1000"),
            anexos={2: "I"},
        )


def test_substituicao_em_uma_atividade_recusa_o_anexo_inteiro_sem_valor_parcial() -> None:
    """Contraprova: ST numa atividade não exclui ICMS de parte da receita — a conferência inteira é recusada.

    A conferência segrega por atividade e recusa a atividade com substituição antes de qualquer conta, porque não
    recebe a qualificação por tributo (`conferencia_simples._recusar_atividade`: SIMPLES_ST_NAO_SUPORTADA). Nenhum
    valor sai, e o ICMS da atividade 1 nunca é tirado junto.
    """
    with pytest.raises(NaoSuportado) as erro:
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao(_atividade(1, "600.00"), _atividade(2, "400.00")),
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
                        {"indiceDeclaracao": {"numeroDeclaracao": "1"}, "indiceDas": None},
                        {"indiceDeclaracao": None, "indiceDas": {"numeroDas": "9"}},
                        {"indiceDeclaracao": {"numeroDeclaracao": ""}, "indiceDas": {}},
                    ]
                }
            },
            ({"1"}, {"9"}),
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
    ],
)
def test_numero_do_das(dados: object, esperado: str | None) -> None:
    assert pgdasd.numero_do_das(dados) == esperado
