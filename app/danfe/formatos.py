"""Números, textos e tipo de documento dos impressos, comuns a todos os modelos.

O XML de `POST /v1/representacoes` vem de fora e não passou pelo XSD. Um número com expoente (`1E-4000`) é válido para
`Decimal` e pede milhares de casas ao formatar: só entra na conta o que cabe no leiaute.
"""

from __future__ import annotations

import re
from dataclasses import fields, replace
from decimal import Decimal
from functools import lru_cache
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from reportlab.pdfbase.pdfmetrics import stringWidth

from app.danfe.base import ErroRepresentacao
from notasbr.chave import forma_chave
from notasbr.xml_util import local, primeiro, texto_em

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

#: O maior decimal dos XSD em `sources/`: 15 inteiros (`TSDec15V2`, NFS-e) e 10 casas (`TDec_1110v`, NF-e), sem expoente
#: nem sinal de mais. O sinal de menos existe em `TSDec15V2Neg` e `TDec_1104Neg`.
_DECIMAL = re.compile(r"-?[0-9]{1,15}(?:\.[0-9]{1,10})?")
#: O que não é número do leiaute sai como veio até este tamanho.
LIMITE_COMO_VEIO = 30
#: O que se repete em cada folha ou etiqueta: mais que o maior texto do XSD que cabe ali (o endereço, até 5 campos de 60).
LIMITE_REPETIDO = 400
_SEPARADORES = str.maketrans(",.", ".,")
_MESES = ("JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ")


def frase_das_esferas(federal: str, estadual: str, municipal: str) -> str:
    """O texto das três esferas que o pedido `/v2` grava no `infCpl` (Decreto 8.264/2014, art. 2º, parágrafo único)."""
    return (
        f"Valor aproximado dos tributos (Lei 12.741/2012): federal R$ {federal}, estadual R$ {estadual}, "
        f"municipal R$ {municipal}."
    )


_VALOR = r"([0-9.]+,[0-9]{2})"
_FRASE_DAS_ESFERAS = re.compile(
    re.escape(frase_das_esferas("#", "#", "#")).replace(re.escape("#"), _VALOR)
)


def esferas_do_inf_cpl(inf_cpl: str) -> tuple[str, ...]:
    """Federal, estadual e municipal como `frase_das_esferas` os escreveu; vazio sem a frase. Vale a última: o motor a
    põe depois do texto do pedido."""
    achadas: list[tuple[str, ...]] = _FRASE_DAS_ESFERAS.findall(inf_cpl)
    return achadas[-1] if achadas else ()


def como_veio(valor: str) -> str:
    return valor if len(valor) <= LIMITE_COMO_VEIO else f"{valor[:LIMITE_COMO_VEIO]}..."


def separadores_br(valor: Decimal) -> str:
    """Separadores brasileiros, com as casas do XML (preço unitário e quantidade)."""
    return format(valor, ",f").translate(_SEPARADORES)


def quantia(valor: str) -> str:
    """Número com as casas do XML; o que não é decimal (ou é ausente) sai como veio."""
    numero = decimal_do_xml(valor)
    return como_veio(valor) if numero is None else separadores_br(numero)


def cep(valor: str) -> str:
    """CEP com hífen; o que não são os 8 dígitos do leiaute sai como veio."""
    return f"{valor[:5]}-{valor[5:]}" if re.fullmatch(r"[0-9]{8}", valor) else valor


def competencia(valor: str) -> str:
    """`CompetFat` (AAAAMM) como o "mês/ano" das figuras de fatura."""
    mes = int(valor[4:]) if len(valor) == 6 and valor.isascii() and valor.isdigit() else 0
    return f"{_MESES[mes - 1]}/{valor[:4]}" if 1 <= mes <= 12 else como_veio(valor)


def para_repetir[D: DataclassInstance](dados: D) -> D:
    """Os mesmos dados com cada texto limitado, para o cabeçalho das folhas e para as etiquetas.

    Texto sem limite repetido em cada folha custa folhas vezes tamanho. O valor inteiro sai uma vez, no quadro dele.
    """
    longos = {
        campo.name: valor[:LIMITE_REPETIDO]
        for campo in fields(dados)
        if isinstance(valor := getattr(dados, campo.name), str) and len(valor) > LIMITE_REPETIDO
    }
    return replace(dados, **longos)


def decimal_do_xml(valor: str) -> Decimal | None:
    return Decimal(valor) if _DECIMAL.fullmatch(valor) else None


def exigir_decimal(valor: str, campo: str) -> Decimal:
    """Parcela de uma soma do impresso: sem ela não há total a imprimir."""
    numero = decimal_do_xml(valor)
    if numero is None:
        raise ErroRepresentacao(f"{campo} ausente ou inválido no XML: {como_veio(valor)!r}")
    return numero


def mesmo_valor(um: str, outro: str) -> bool:
    a, b = decimal_do_xml(um), decimal_do_xml(outro)
    return um == outro if a is None or b is None else a == b


def moeda(valor: str | Decimal, *, sinal: int = 1) -> str:
    """Ponto no milhar, vírgula e duas casas. Zero sai sem sinal."""
    numero = valor if isinstance(valor, Decimal) else decimal_do_xml(valor)
    if numero is None:
        return como_veio(str(valor))
    return f"{numero * sinal or Decimal(0):,.2f}".translate(_SEPARADORES)


def sinal_do_item(cclass: str, ind_devolucao: str) -> int:
    """Fator do item nas quatro faturas: o `cClass` de dedução (iniciado por 5) e o `indDevolucao` multiplicam por -1."""
    return (-1 if cclass.startswith("5") else 1) * (-1 if ind_devolucao == "1" else 1)


def numero_da_chave(chave: str) -> str:
    """Número do documento (posições 26 a 34 da chave), sem zeros à esquerda."""
    numero = chave[25:34]
    return str(int(numero)) if forma_chave(chave) else como_veio(numero)


@lru_cache(maxsize=4096)
def _largura_do_caractere(caractere: str, fonte: str) -> float:
    return stringWidth(caractere, fonte, 1)


def quebrar(texto: str, fonte: str, tamanho: float, largura: float) -> list[str]:
    """Linhas que cabem na largura, sem perder nada, num passo só sobre o texto.

    Quebra entre palavras; a palavra que sozinha não cabe (e-mail, URL, código) quebra por caractere.
    """
    largura += 1e-6  # a soma por caractere e a medida da linha inteira diferem no último dígito
    espaco = _largura_do_caractere(" ", fonte) * tamanho
    linhas: list[str] = []
    for paragrafo in texto.split("\n"):
        atual: list[str] = []
        ocupada = 0.0
        for palavra in paragrafo.split():
            larguras = [_largura_do_caractere(c, fonte) * tamanho for c in palavra]
            medida = sum(larguras)
            if atual and ocupada + espaco + medida <= largura:
                atual.append(palavra)
                ocupada += espaco + medida
                continue
            if atual:
                linhas.append(" ".join(atual))
            inicio, ocupada = 0, 0.0
            for i, uma in enumerate(larguras):
                if i > inicio and ocupada + uma > largura:
                    linhas.append(palavra[inicio:i])
                    inicio, ocupada = i, 0.0
                ocupada += uma
            atual = [palavra[inicio:]]
        if atual:
            linhas.append(" ".join(atual))
    return linhas


def exigir_documento(raiz: ET.Element, caminho: str, nome: str, *, modelo: str = "") -> None:
    """Recusa o XML de outro documento: o impresso sairia vazio e com cara de válido.

    `caminho` é `pai/grupo`, procurado em qualquer ponto (com ou sem o envelope do protocolo). `modelo` separa a NF-e da
    NFC-e, que dividem o leiaute.
    """
    pai, grupo = caminho.split("/")
    for no in raiz.iter():
        achado = primeiro(no, grupo) if local(no.tag) == pai else None
        if achado is None:
            continue
        lido = texto_em(achado, "ide/mod") or modelo
        if modelo and lido != modelo:
            raise ErroRepresentacao(f"o XML não é {nome} (modelo {como_veio(lido)})")
        return
    raise ErroRepresentacao(f"o XML não é {nome} (sem {caminho})")
