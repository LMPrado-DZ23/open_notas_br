"""O arquivo da importação: codificação, separador, cabeçalho e linhas. E a escrita do CSV das recusadas.

Texto **delimitado com cabeçalho**; não há leiaute posicional de prefeitura. O que não dá para ler com certeza recusa o
arquivo inteiro (`IMPORTACAO_ARQUIVO_INVALIDO`); o problema de uma linha só recusa a linha.

O arquivo é de quem envia: o custo de cada passo é proporcional ao tamanho dele, e os tetos valem **antes** do passo que
encareceriam. Quem chama roda isto fora do laço de eventos (`servico.criar_previa`).
"""

from __future__ import annotations

import codecs
import csv
import io
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.texto_limpo import texto_invalido
from app.importacao.colunas import (
    COLUNAS,
    COLUNAS_DA_RECUSA,
    ErroDaLinha,
    do_modelo,
    dobrar_formula,
    erro,
    sem_formula,
)

#: Separadores aceitos em cada formato, que é a extensão do nome do arquivo.
SEPARADORES: Final = {"csv": ",;", "txt": ";\t|"}
_BOM: Final = b"\xef\xbb\xbf"
#: Do nome de coluna desconhecido, só o começo volta na mensagem: num arquivo sem cabeçalho ele é dado do tomador.
_MAIOR_NOME: Final = 40
_NOMES_NA_MENSAGEM: Final = 10
MAIS_COLUNAS: Final = len(COLUNAS) + len(COLUNAS_DA_RECUSA)
#: Caracteres numa linha física. As colunas todas no maior tamanho do contrato não chegam perto.
MAIOR_LINHA: Final = 100_000
#: Linhas em branco aceitas para cada linha do teto: a planilha deixa muitas no fim do arquivo.
BRANCOS_POR_LINHA: Final = 10
#: O BOM diz a codificação. UTF-16 é o "Texto Unicode" do Excel.
_CODIFICACAO_DO_BOM: Final = {
    _BOM: "utf-8-sig",
    codecs.BOM_UTF16_LE: "utf-16",
    codecs.BOM_UTF16_BE: "utf-16",
}


@dataclass(slots=True)
class LinhaLida:
    #: Linha física em que o registro começa (o cabeçalho é a 1 quando o arquivo começa por ele).
    numero: int
    celulas: dict[str, str]
    erros: list[ErroDaLinha] = field(default_factory=list)


@dataclass(slots=True)
class Arquivo:
    formato: str
    codificacao: str
    separador: str
    colunas: list[str]
    colunas_ignoradas: list[str]
    linhas: list[LinhaLida]
    linhas_em_branco: int


def _invalido(motivo: str) -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.IMPORTACAO_ARQUIVO_INVALIDO, detalhe=motivo)


def _decodificar(conteudo: bytes) -> tuple[str, str]:
    do_bom = [nome for bom, nome in _CODIFICACAO_DO_BOM.items() if conteudo.startswith(bom)]
    for codificacao in do_bom or ("utf-8", "cp1252"):
        try:
            return conteudo.decode(codificacao), codificacao
        except UnicodeDecodeError:
            continue
    raise _invalido(
        "codificação não reconhecida: grave o arquivo em UTF-8 (na planilha, CSV UTF-8), em cp1252 ou em UTF-16 com BOM"
    )


def _fisicas(texto: str) -> Iterator[str]:
    """As linhas físicas, com o teto de tamanho: a linha de milhões de células para aqui, antes de ser separada."""
    for numero, linha in enumerate(io.StringIO(texto, newline=""), start=1):
        if len(linha.rstrip("\r\n")) > MAIOR_LINHA:
            raise _invalido(f"a linha {numero} tem mais de {MAIOR_LINHA} caracteres")
        yield linha


def _primeira(texto: str, max_brancos: int) -> str:
    for brancos, linha in enumerate(_fisicas(texto)):
        if linha.strip():
            return linha
        _exigir_poucos_brancos(brancos + 1, max_brancos)
    raise _invalido("arquivo vazio")


def _exigir_poucos_brancos(brancos: int, maximo: int) -> None:
    if brancos > maximo:
        raise _invalido(f"mais de {maximo} linhas em branco: apague-as e envie de novo")


def _separador(cabecalho: str, formato: str) -> str:
    achados = [separador for separador in SEPARADORES[formato] if separador in cabecalho]
    if len(achados) > 1:
        raise _invalido("o cabeçalho tem mais de um separador: use um só no arquivo inteiro")
    if not achados:
        aceitos = {",": "vírgula", ";": "ponto e vírgula", "\t": "tabulação", "|": "barra (|)"}
        nomes = ", ".join(aceitos[separador] for separador in SEPARADORES[formato])
        raise _invalido(f"o cabeçalho não tem separador do formato {formato}: {nomes}")
    return achados[0]


def _registros(texto: str, separador: str) -> Iterator[tuple[int, list[str]]]:
    """`(linha física em que começa, células)`. Aspas fora do padrão param aqui: o resto não seria confiável."""
    leitor = csv.reader(_fisicas(texto), delimiter=separador, strict=True)
    while True:
        inicio = leitor.line_num + 1
        try:
            registro = next(leitor)
        except StopIteration:
            return
        except csv.Error as exc:
            raise _invalido(
                f"aspas sem fechamento ou célula grande demais no registro que começa na linha {inicio}"
            ) from exc
        yield inicio, registro


def _citar(nomes: Sequence[str]) -> str:
    citados = ", ".join(nomes[:_NOMES_NA_MENSAGEM])
    sobra = len(nomes) - _NOMES_NA_MENSAGEM
    return f"{citados} e mais {sobra}" if sobra > 0 else citados


def _cabecalho(celulas: Sequence[str], modelo: str) -> list[str]:
    if len(celulas) > MAIS_COLUNAS:
        raise _invalido(
            f"o cabeçalho tem {len(celulas)} colunas, e o arquivo aceita no máximo {MAIS_COLUNAS}"
        )
    nomes = [celula.strip().lower() for celula in celulas]
    if "" in nomes:
        raise _invalido("o cabeçalho tem coluna sem nome")
    conhecidas = do_modelo(modelo)
    problemas = {
        "colunas desconhecidas": [
            "(ilegível)" if texto_invalido(nome) else nome[:_MAIOR_NOME]
            for nome in nomes
            if nome not in conhecidas and nome not in COLUNAS_DA_RECUSA
        ],
        "colunas repetidas": sorted(nome for nome, vezes in Counter(nomes).items() if vezes > 1),
        "faltam as colunas": [
            c.nome for c in conhecidas.values() if c.obrigatoria and c.nome not in nomes
        ],
    }
    for problema, achadas in problemas.items():
        if achadas:
            raise _invalido(f"{problema}: {_citar(achadas)}")
    return nomes


def _linha(numero: int, cabecalho: Sequence[str], celulas: Sequence[str]) -> LinhaLida:
    linha = LinhaLida(numero, {})
    for nome, bruta in zip(cabecalho, celulas, strict=False):
        if nome in COLUNAS_DA_RECUSA:
            continue
        if texto_invalido(bruta):
            linha.celulas[nome] = ""
            linha.erros.append(
                erro(CodigoErro.PEDIDO_INVALIDO, nome, "caractere que o XML 1.0 não aceita")
            )
        else:
            linha.celulas[nome] = sem_formula(bruta.strip()).strip()
    if len(celulas) != len(cabecalho):
        linha.erros.append(
            erro(
                CodigoErro.PEDIDO_INVALIDO,
                None,
                f"a linha tem {len(celulas)} campos e o cabeçalho, {len(cabecalho)}: confira o separador e as aspas no "
                "arquivo original",
            )
        )
    return linha


def ler(nome: str, conteudo: bytes, *, modelo: str, max_linhas: int) -> Arquivo:
    formato = nome.rpartition(".")[2].lower()
    if formato not in SEPARADORES:
        raise _invalido("o nome do arquivo tem de terminar em .csv ou .txt")
    texto, codificacao = _decodificar(conteudo)
    max_brancos = max_linhas * BRANCOS_POR_LINHA
    separador = _separador(_primeira(texto, max_brancos), formato)
    cabecalho: list[str] | None = None
    linhas: list[LinhaLida] = []
    em_branco = 0
    for numero, celulas in _registros(texto, separador):
        if not any(celula.strip() for celula in celulas):
            em_branco += 1
            _exigir_poucos_brancos(em_branco, max_brancos)
        elif cabecalho is None:
            cabecalho = _cabecalho(celulas, modelo)
        elif len(linhas) == max_linhas:
            raise _invalido(f"mais de {max_linhas} linhas: divida o arquivo")
        else:
            linhas.append(_linha(numero, cabecalho, celulas))
    if cabecalho is None or not linhas:
        raise _invalido("nenhuma linha preenchida depois do cabeçalho")
    return Arquivo(
        formato=formato,
        codificacao=codificacao,
        separador=separador,
        colunas=[nome for nome in cabecalho if nome not in COLUNAS_DA_RECUSA],
        colunas_ignoradas=[nome for nome in cabecalho if nome in COLUNAS_DA_RECUSA],
        linhas=linhas,
        linhas_em_branco=em_branco,
    )


def escrever(colunas: Sequence[str], linhas: Iterable[Mapping[str, str]]) -> bytes:
    """CSV com `;` e UTF-8 com BOM, que a planilha em português abre direto; célula de fórmula sai protegida."""
    saida = io.StringIO(newline="")
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(colunas)
    for linha in linhas:
        escritor.writerow([dobrar_formula(linha.get(coluna, "")) for coluna in colunas])
    return _BOM + saida.getvalue().encode("utf-8")


__all__ = ["SEPARADORES", "Arquivo", "LinhaLida", "escrever", "ler"]
