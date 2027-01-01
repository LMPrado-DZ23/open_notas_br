"""Quadros do DAMDFE aéreo, aquaviário e ferroviário (MOC MDF-e 3.00b, Anexo II, 2.7.3 a 2.7.8).

Cada modal tem título, destaque no cabeçalho e quadros próprios. O que o XSD do modal traz além da figura sai em quadro
próprio, e nada do rodoviário (veículo, condutor, vale-pedágio) aparece nos outros três.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.danfe.formatos import decimal_do_xml
from notasbr.xml_util import local, texto

NOMES = {"1": "Rodoviário", "2": "Aéreo", "3": "Aquaviário", "4": "Ferroviário"}
#: `tpUnidTransp` e `tpUnidCarga` (mdfeTiposBasico_v3.00.xsd).
UNIDADES_DE_TRANSPORTE = {
    "1": "Rodoviário Tração",
    "2": "Rodoviário Reboque",
    "3": "Navio",
    "4": "Balsa",
    "5": "Aeronave",
    "6": "Vagão",
    "7": "Outros",
}
UNIDADES_DE_CARGA = {"1": "Container", "2": "ULD", "3": "Pallet", "4": "Outros"}
NAVEGACAO = {"0": "0-Interior", "1": "1-Cabotagem"}


@dataclass(frozen=True)
class Quadro:
    titulo: str
    #: (título, largura em mm)
    colunas: list[tuple[str, float]]
    linhas: list[list[str]]


@dataclass(frozen=True)
class DadosDoModal:
    #: Título do destaque sob a identificação (vazio sem título) e as caixas dele: (rótulo, valor, largura em mm).
    destaque_titulo: str = ""
    destaque: list[tuple[str, str, float]] = field(default_factory=list)
    #: Cada item é uma faixa da folha: um quadro, ou dois lado a lado.
    faixas: list[list[Quadro]] = field(default_factory=list)


def procurar(raiz, *caminhos: str) -> str:
    """Texto do primeiro caminho de nomes locais que tiver valor."""
    for caminho in caminhos:
        atual = raiz
        for parte in caminho.split("/"):
            atual = next((f for f in atual if local(f.tag) == parte), None)
            if atual is None:
                break
        valor = texto(atual) if atual is not None else None
        if valor:
            return valor
    return ""


def data_e_hora(valor: str) -> str:
    """`AAAA-MM-DD[Thh:mm...]` como `DD/MM/AAAA [hh:mm]`; o que não é data sai como veio."""
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:T([0-9]{2}:[0-9]{2}))?", valor)
    if not achado:
        return valor
    ano, mes, dia, hora = achado.groups()
    return " ".join(filter(None, (f"{dia}/{mes}/{ano}", hora)))


def numero_do_xml(valor: str) -> str:
    """O número do XML com separadores brasileiros e as mesmas casas."""
    numero = decimal_do_xml(valor)
    if numero is None:
        return valor
    return f"{numero:,f}".translate(str.maketrans(",.", ".,"))


def _grupos(raiz, nome: str) -> list:
    return [e for e in raiz if local(e.tag) == nome]


def _linhas(grupo, nome: str, *campos: str) -> list[list[str]]:
    return [[procurar(item, campo) for campo in campos] for item in _grupos(grupo, nome)]


def _aereo(grupo) -> DadosDoModal:
    v = lambda campo: procurar(grupo, campo)  # noqa: E731
    return DadosDoModal(
        faixas=[
            [
                Quadro(
                    "Aeronave",
                    [("Marca de Nacionalidade", 48), ("Marca de Matrícula", 48)],
                    [[v("nac"), v("matr")]],
                ),
                Quadro(
                    "Voo", [("Número", 48), ("Data", 48)], [[v("nVoo"), data_e_hora(v("dVoo"))]]
                ),
            ],
            [
                Quadro(
                    "Aeródromo",
                    [("Embarque", 98), ("Destino", 98)],
                    [[v("cAerEmb"), v("cAerDes")]],
                )
            ],
        ]
    )


def _aquaviario(grupo) -> DadosDoModal:
    v = lambda campo: procurar(grupo, campo)  # noqa: E731
    faixas: list[list[Quadro]] = []
    carrega = _linhas(grupo, "infTermCarreg", "cTermCarreg", "xTermCarreg")
    descarrega = _linhas(grupo, "infTermDescarreg", "cTermDescarreg", "xTermDescarreg")
    if carrega or descarrega:
        faixas.append(
            [
                Quadro("Dados do Terminal", [("CARREGAMENTO", 28), ("", 68)], carrega),
                Quadro(" ", [("DESCARREGAMENTO", 28), ("", 68)], descarrega),
            ]
        )
    faixas.append(
        [
            Quadro(
                "Dados da Embarcação",
                [
                    ("IRIN", 24),
                    ("Tipo", 12),
                    ("Viagem", 22),
                    ("Porto embarque", 24),
                    ("Porto destino", 24),
                    ("Porto transbordo", 46),
                    ("Navegação", 24),
                    ("MMSI", 20),
                ],
                [
                    [
                        v("irin"),
                        v("tpEmb"),
                        v("nViag"),
                        v("cPrtEmb"),
                        v("cPrtDest"),
                        v("prtTrans"),
                        NAVEGACAO.get(v("tpNav"), v("tpNav")),
                        v("MMSI"),
                    ]
                ],
            )
        ]
    )
    comboio = _linhas(grupo, "infEmbComb", "cEmbComb", "xBalsa")
    if comboio:
        faixas.append([Quadro("Embarcações do comboio", [("Código", 40), ("Balsa", 156)], comboio)])
    vazias = [
        Quadro(
            titulo,
            [("Identificação", 48), ("Tipo", 48)],
            [[i, tipos.get(t, t)] for i, t in _linhas(grupo, nome, f"id{campo}", f"tp{campo}")],
        )
        for titulo, nome, campo, tipos in (
            (
                "Unidades de carga vazias",
                "infUnidCargaVazia",
                "UnidCargaVazia",
                UNIDADES_DE_CARGA,
            ),
            (
                "Unidades de transporte vazias",
                "infUnidTranspVazia",
                "UnidTranspVazia",
                # `tpUnidTranspVazia`: 1 rodoviário tração, 2 rodoviário reboque.
                UNIDADES_DE_TRANSPORTE,
            ),
        )
    ]
    if any(q.linhas for q in vazias):
        faixas.append(vazias)
    embarcacao = " - ".join(filter(None, (v("cEmbar"), v("xEmbar"))))
    return DadosDoModal(destaque=[("Embarcação", embarcacao, 196)], faixas=faixas)


def _ferroviario(grupo) -> DadosDoModal:
    trem = next(iter(_grupos(grupo, "trem")), grupo)
    v = lambda campo: procurar(trem, campo)  # noqa: E731
    vagoes = [
        [
            procurar(vagao, "serie"),
            procurar(vagao, "nVag"),
            procurar(vagao, "nSeq"),
            numero_do_xml(procurar(vagao, "TU")),
            numero_do_xml(procurar(vagao, "pesoBC")),
            numero_do_xml(procurar(vagao, "pesoR")),
            procurar(vagao, "tpVag"),
        ]
        for vagao in _grupos(grupo, "vag")
    ]
    return DadosDoModal(
        destaque_titulo="Informações da composição do trem",
        destaque=[
            ("Prefixo do trem", v("xPref"), 46),
            ("Data e hora", data_e_hora(v("dhTrem")), 46),
            ("Origem do trem", v("xOri"), 32),
            ("Destino do trem", v("xDest"), 32),
            ("Qtd. de vagões carregados", v("qVag"), 40),
        ],
        faixas=[
            [
                Quadro(
                    "Informações dos vagões",
                    [
                        ("Série de ident.", 28),
                        ("Núm. ident.", 34),
                        ("Seq", 16),
                        ("Ton. Útil", 30),
                        ("Peso BC (t)", 30),
                        ("Peso real (t)", 30),
                        ("Tipo", 28),
                    ],
                    vagoes,
                )
            ]
        ],
    )


_EXTRATORES = {"aereo": _aereo, "aquav": _aquaviario, "ferrov": _ferroviario}


def dados_do_modal(raiz) -> DadosDoModal | None:
    """Quadros do grupo de `infModal`; `None` no rodoviário (ou sem grupo conhecido)."""
    inf = next((e for e in raiz.iter() if local(e.tag) == "infModal"), None)
    for grupo in inf if inf is not None else ():
        extrator = _EXTRATORES.get(local(grupo.tag))
        if extrator:
            return extrator(grupo)
    return None
