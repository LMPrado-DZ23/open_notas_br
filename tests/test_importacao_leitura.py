"""Leitura do arquivo da importação em lote (`app.importacao`): codificação, separador, colunas, tipos e fórmula.

Sem banco e sem rede: tudo aqui é função pura.
"""

from __future__ import annotations

import csv
import io

import pytest
from app.contrato_v2.nfse import PedidoNfseV2In
from app.contrato_v2.nfse_municipal import PedidoNfseMunicipalV2In
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.importacao import colunas, leitura
from app.importacao.colunas import COLUNAS, campo_do_caminho, do_modelo, dobrar_formula, sem_formula

OBRIGATORIAS = [c.nome for c in COLUNAS if c.obrigatoria]
CABECALHO = ";".join(OBRIGATORIAS)
LINHA = ";".join(["x"] * len(OBRIGATORIAS))


def ler(
    texto: str | bytes, nome: str = "notas.csv", modelo: str = "nfse-nacional", limite: int = 10
):
    conteudo = texto.encode() if isinstance(texto, str) else texto
    return leitura.ler(nome, conteudo, modelo=modelo, max_linhas=limite)


def recusa(texto: str | bytes, **opcoes: object) -> str:
    with pytest.raises(ErroDeCliente) as erro:
        ler(texto, **opcoes)  # type: ignore[arg-type]
    assert erro.value.codigo is CodigoErro.IMPORTACAO_ARQUIVO_INVALIDO
    return str(erro.value.detalhe)


# ------------------------------------------------------------------------------------------- colunas


@pytest.mark.parametrize(
    ("modelo", "contrato"),
    [("nfse-nacional", PedidoNfseV2In), ("nfse-municipal", PedidoNfseMunicipalV2In)],
)
def test_toda_coluna_aponta_para_um_campo_do_contrato(modelo: str, contrato) -> None:
    """Coluna com caminho que o contrato não tem seria recusada em toda linha."""
    esquema = contrato.model_json_schema()

    def campo(no: dict, partes: list[str]) -> bool:
        if "$ref" in no:
            return campo(esquema["$defs"][no["$ref"].rsplit("/", 1)[1]], partes)
        if "anyOf" in no:
            return any(campo(opcao, partes) for opcao in no["anyOf"])
        if not partes:
            return True
        return partes[0] in no.get("properties", {}) and campo(
            no["properties"][partes[0]], partes[1:]
        )

    for coluna in do_modelo(modelo).values():
        assert campo(esquema, coluna.caminho.split(".")), coluna.nome


def test_nomes_e_caminhos_sao_unicos_e_a_incidencia_e_so_da_municipal() -> None:
    assert len({c.nome for c in COLUNAS}) == len(COLUNAS) == len({c.caminho for c in COLUNAS})
    assert set(do_modelo("nfse-municipal")) - set(do_modelo("nfse-nacional")) == {
        "municipio_incidencia"
    }


def test_caminho_do_contrato_vira_nome_da_coluna() -> None:
    assert campo_do_caminho("documento.dCompet") == "data_competencia"
    # Grupo de uma coluna só e tag que só uma coluna tem.
    assert campo_do_caminho("documento.serv.locPrest") == "municipio_prestacao"
    assert campo_do_caminho("cNBS") == "codigo_nbs"
    assert campo_do_caminho("pAliq") == "aliquota_issqn"
    assert campo_do_caminho("toma.CPF") == "tomador_cpf"
    # Sem coluna certa, o próprio campo: o CNPJ sozinho pode ser o do emitente, e o CST é de dois grupos.
    for campo in ("documento.toma", "CNPJ", "CST", "emitente.CNPJ"):
        assert campo_do_caminho(campo) == campo


@pytest.mark.parametrize(
    ("texto", "centavos"),
    [
        ("150", 15000),
        ("0", 0),
        ("150,5", 15050),
        ("150.50", 15050),
        ("1.234,56", 123456),
        ("1,234.56", 123456),
        ("12.345.678,90", 1234567890),
        ("1234567,8", 123456780),
    ],
)
def test_decimal_sem_ambiguidade(texto: str, centavos: int) -> None:
    assert colunas.converter("centavos", texto) == centavos


@pytest.mark.parametrize("texto", ["1.234", "1,234", "12.345.678", "1.23.456,78", "0,001"])
def test_decimal_ambiguo_ou_com_casas_a_mais_e_recusado(texto: str) -> None:
    with pytest.raises(ValueError, match="separador"):
        colunas.converter("centavos", texto)


@pytest.mark.parametrize(
    "texto", ["-1", "+1", "R$ 10", "1e3", "1 000,00", "١٢", "1" * 16, "abc", ",5"]
)
def test_decimal_que_nao_e_numero_e_recusado(texto: str) -> None:
    with pytest.raises(ValueError):
        colunas.converter("centavos", texto)


def test_percentual_vira_partes_por_milhao() -> None:
    assert colunas.converter("percentual", "5") == 50000
    assert colunas.converter("percentual", "2,01") == 20100


def test_data_so_no_formato_iso() -> None:
    assert colunas.converter("data", "2026-12-01") == "2026-12-01"
    for texto in ("01/12/2026", "20261201", "2026-02-30", "2026-W01-1"):
        with pytest.raises(ValueError, match="AAAA-MM-DD"):
            colunas.converter("data", texto)


def test_texto_fica_como_veio() -> None:
    assert colunas.converter("texto", "010701") == "010701"


def test_montar_aninha_e_junta_os_erros_sem_repetir_o_valor() -> None:
    dados, erros = colunas.montar(
        "nfse-nacional",
        {
            "referencia": "r",
            "valor_servico": "7.891",
            "data_competencia": "ontem",
            "tomador_cep": "01001000",
            "tomador_nome": "",
        },
    )
    assert dados["referencia"] == "r"
    assert dados["documento"]["toma"] == {"end": {"endNac": {"CEP": "01001000"}}}
    # O grupo da coluna obrigatória existe vazio: a falta é dita no campo.
    assert dados["documento"]["serv"] == {"cServ": {}, "locPrest": {}}
    assert [(e["codigo"], e["campo"]) for e in erros] == [
        ("PEDIDO_INVALIDO", "data_competencia"),
        ("PEDIDO_INVALIDO", "valor_servico"),
    ]
    assert "7.891" not in str(erros) and "ontem" not in str(erros)


# ------------------------------------------------------------------------------------------- fórmula


@pytest.mark.parametrize(
    "texto",
    [
        "=1+1",
        "+55",
        "-5",
        "@soma",
        "\tx",
        "\rx",
        "\uff1d1+1",
        "\uff0b55",
        "\uff0d5",
        "\uff20soma",
        "'\uff1d1",
        "'=1",
        "''@x",
        "normal",
        "",
        "'aspas",
        "a=b",
        "'",
    ],
)
def test_formula_protegida_volta_igual(texto: str) -> None:
    protegido = dobrar_formula(texto)
    assert not protegido.startswith(tuple("=+-@\t\r\uff1d\uff0b\uff0d\uff20"))
    assert sem_formula(protegido) == texto


# ------------------------------------------------------------------------------------------- arquivo


@pytest.mark.parametrize(
    ("codificacao", "nome"),
    [("utf-8", "utf-8"), ("utf-8-sig", "utf-8-sig"), ("cp1252", "cp1252")],
)
def test_codificacoes_aceitas(codificacao: str, nome: str) -> None:
    texto = f"{CABECALHO};tomador_nome\n{LINHA};João Ação\n"
    arquivo = ler(texto.encode(codificacao))
    assert arquivo.codificacao == nome
    assert arquivo.linhas[0].celulas["tomador_nome"] == "João Ação"


@pytest.mark.parametrize("ordem", ["le", "be"])
def test_texto_unicode_do_excel_e_aceito(ordem: str) -> None:
    """O "Texto Unicode" do Excel é UTF-16 com BOM, separado por tabulação, em `.txt`."""
    texto = f"\ufeff{CABECALHO};tomador_nome\r\n{LINHA};João Ação\r\n".replace(";", "\t")
    arquivo = ler(texto.encode(f"utf-16-{ordem}"), nome="notas.txt")
    assert (arquivo.codificacao, arquivo.separador) == ("utf-16", "\t")
    assert arquivo.linhas[0].celulas["tomador_nome"] == "João Ação"
    assert arquivo.colunas[0] == OBRIGATORIAS[0]


@pytest.mark.parametrize("bom", [b"\xff\xfe", b"\xef\xbb\xbf"])
def test_bom_que_o_conteudo_desmente_diz_como_gravar(bom: bytes) -> None:
    motivo = recusa(bom + b"a\xffb")
    assert "codificação" in motivo and "UTF-8" in motivo and "ilegível" not in motivo


def test_byte_fora_do_cp1252_e_recusado() -> None:
    assert "codificação" in recusa(CABECALHO.encode() + b"\n\x81\xff")


@pytest.mark.parametrize(
    ("nome", "separador"),
    [("a.csv", ","), ("a.CSV", ";"), ("a.txt", ";"), ("a.txt", "\t"), ("a.TXT", "|")],
)
def test_separadores_por_formato(nome: str, separador: str) -> None:
    texto = f"{CABECALHO}\r\n{LINHA}\r\n".replace(";", separador)
    arquivo = ler(texto, nome=nome)
    assert (arquivo.separador, arquivo.formato) == (separador, nome[-3:].lower())
    assert arquivo.colunas == OBRIGATORIAS and arquivo.linhas[0].numero == 2


def test_separador_ambiguo_ausente_e_formato_desconhecido() -> None:
    assert "mais de um separador" in recusa(CABECALHO.replace(";", ",", 1) + "\n" + LINHA)
    assert "separador" in recusa(CABECALHO.replace(";", "|") + "\n")
    assert ".csv ou .txt" in recusa(CABECALHO, nome="notas.xlsx")


def test_cabecalho_com_coluna_desconhecida_repetida_sem_nome_ou_faltando() -> None:
    assert "desconhecidas: cor" in recusa(f"{CABECALHO};cor\n{LINHA};x")
    assert "repetidas: referencia" in recusa(f"{CABECALHO};Referencia\n{LINHA};x")
    assert "sem nome" in recusa(f"{CABECALHO};\n{LINHA};x")
    assert "faltam as colunas: valor_servico" in recusa(
        CABECALHO.replace("valor_servico", "tomador_nome") + "\n" + LINHA
    )
    assert "desconhecidas: municipio_incidencia" in recusa(
        f"{CABECALHO};municipio_incidencia\n{LINHA};x"
    )
    assert ler(f"{CABECALHO};municipio_incidencia\n{LINHA};x", modelo="nfse-municipal").linhas


def test_cabecalho_com_colunas_demais_para_antes_de_comparar_os_nomes() -> None:
    """Comparar 40 mil nomes entre si levava 25 s e devolvia todos eles na mensagem."""
    motivo = recusa("a;" * 40_000 + "a\n1\n")
    assert "40001 colunas" in motivo and str(leitura.MAIS_COLUNAS) in motivo and len(motivo) < 200
    # O arquivo de 5 MiB numa linha só nem chega a ser separado em células.
    for texto in ("a;" * (5 * 512 * 1024), f"{CABECALHO}\n" + ";" * (5 * 1024 * 1024)):
        assert f"mais de {leitura.MAIOR_LINHA} caracteres" in recusa(texto)


def test_mensagem_do_cabecalho_cita_poucos_nomes() -> None:
    estranhas = ";".join(f"cor{i}" for i in range(25))
    motivo = recusa(f"{CABECALHO};{estranhas}\n{LINHA}")
    assert "cor9" in motivo and "cor10" not in motivo and "e mais 15" in motivo


def test_linhas_em_branco_tem_teto() -> None:
    """Só as em branco passavam do teto de linhas: 5 MiB delas ocupavam 3 s e o arquivo era aceito."""
    teto = 3 * leitura.BRANCOS_POR_LINHA
    no_teto = [CABECALHO, LINHA, *[""] * teto, LINHA]
    assert ler("\n".join(no_teto), limite=3).linhas_em_branco == teto
    for texto in (
        "\n".join([CABECALHO, LINHA, *[""] * (teto + 1), LINHA]),
        "\n".join([CABECALHO, *[" ; "] * (teto + 1), LINHA]),
        "\n" * (teto + 1) + CABECALHO + "\n" + LINHA,
    ):
        assert f"mais de {teto} linhas em branco" in recusa(texto, limite=3)


def test_linha_longa_so_e_recusada_acima_do_teto() -> None:
    grande = "x" * (leitura.MAIOR_LINHA - len(LINHA) + 1)
    assert ler(f"{CABECALHO}\n{LINHA[:-1]}{grande}").linhas[0].celulas[OBRIGATORIAS[-1]] == grande
    assert "linha 2" in recusa(f"{CABECALHO}\n{LINHA[:-1]}{grande}x")


def test_colunas_da_recusa_sao_aceitas_e_avisadas() -> None:
    arquivo = ler(f"{CABECALHO};recusa_motivo;recusa_linha\n{LINHA};porque;9")
    assert arquivo.colunas_ignoradas == ["recusa_motivo", "recusa_linha"]
    assert arquivo.colunas == OBRIGATORIAS and "recusa_motivo" not in arquivo.linhas[0].celulas


def test_arquivo_vazio_sem_linha_ou_acima_do_limite() -> None:
    for vazio in ("", "\n\n", "\ufeff"):
        assert "vazio" in recusa(vazio)
    assert "nenhuma linha" in recusa(CABECALHO + "\n" + ";" * (len(OBRIGATORIAS) - 1))
    assert len(ler("\n".join([CABECALHO, LINHA, LINHA]), limite=2).linhas) == 2
    assert "mais de 2 linhas" in recusa("\n".join([CABECALHO, LINHA, LINHA, LINHA]), limite=2)


def test_numero_da_linha_e_o_fisico_com_branco_e_quebra_dentro_das_aspas() -> None:
    corpo = [CABECALHO, "", '"a\nb"' + LINHA[1:], ";" * (len(OBRIGATORIAS) - 1), LINHA]
    arquivo = ler("\n".join(corpo))
    assert [linha.numero for linha in arquivo.linhas] == [3, 6]
    assert arquivo.linhas[0].celulas[OBRIGATORIAS[0]] == "a\nb"
    assert arquivo.linhas_em_branco == 2


def test_aspas_abertas_nao_engolem_o_arquivo() -> None:
    assert "linha 3" in recusa("\n".join([CABECALHO, LINHA, '"' + LINHA, LINHA]))


def test_linha_com_campos_a_mais_ou_a_menos_e_recusada_sozinha() -> None:
    arquivo = ler("\n".join([CABECALHO, LINHA + ";sobra", "x", LINHA]))
    assert [bool(linha.erros) for linha in arquivo.linhas] == [True, True, False]
    assert "9 campos" in arquivo.linhas[0].erros[0]["motivo"]


def test_caractere_que_o_xml_nao_aceita_recusa_a_linha_e_nao_vai_ao_banco() -> None:
    arquivo = ler(f"{CABECALHO}\n{LINHA[:-1]}\x00")
    ultima = OBRIGATORIAS[-1]
    assert arquivo.linhas[0].celulas[ultima] == ""
    assert arquivo.linhas[0].erros[0]["campo"] == ultima


def test_espaco_nas_pontas_sai_e_a_protecao_de_formula_e_desfeita() -> None:
    arquivo = ler(f"{CABECALHO}\n '=x ;'=y;" + ";".join(["x"] * (len(OBRIGATORIAS) - 2)))
    celulas = arquivo.linhas[0].celulas
    assert (celulas[OBRIGATORIAS[0]], celulas[OBRIGATORIAS[1]]) == ("=x", "=y")


def test_escrever_e_ler_devolve_o_mesmo_arquivo() -> None:
    linhas = [
        {
            n: v
            for n, v in zip(
                OBRIGATORIAS, ["=1", "a;b", 'c"d', "e\nf", "-5", "@g", "'h", "ç"], strict=True
            )
        }
    ]
    texto = leitura.escrever(OBRIGATORIAS, linhas)
    assert texto.startswith(b"\xef\xbb\xbf")
    for celula in next(
        iter(list(csv.reader(io.StringIO(texto.decode("utf-8-sig")), delimiter=";"))[1:])
    ):
        assert not celula.startswith(("=", "+", "-", "@"))
    assert ler(texto).linhas[0].celulas == linhas[0]
