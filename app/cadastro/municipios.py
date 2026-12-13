"""Cobertura municipal da NFS-e nacional: priorização da F9 e página pública da F25.

Fonte: `data/municipios-nfse.json`, gerado do resumo oficial (`scripts/gerar_municipios_nfse.py`, conferido no
gate). Cada município traz UF, CNPJ, status do convênio, adesão ao ambiente/emissor nacional, população e início
de vigência.

Prioridade não é opinião: município **aderente ao emissor nacional** e com **maior população** primeiro, porque
são os que mais gente usa e os que o padrão nacional já atende. Município conveniado sem adesão ao emissor
nacional depende de driver próprio (F9) e não entra na cobertura do padrão nacional.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Final

from app.danfse import localidades

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "data" / "municipios-nfse.json"


class MunicipioDesconhecido(ValueError):
    """UF ou município fora da base oficial."""


@dataclass(frozen=True, slots=True)
class Municipio:
    uf: str
    nome: str
    cnpj: str
    status_convenio: str
    ambiente_nacional: bool
    emissor_nacional: bool
    populacao: int | None
    inicio_vigencia: str

    @property
    def atende_padrao_nacional(self) -> bool:
        """Só quem aderiu ao emissor nacional é atendido pelo padrão nacional, sem driver próprio."""
        return self.emissor_nacional


@lru_cache(maxsize=1)
def _municipios() -> tuple[Municipio, ...]:
    bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return tuple(
        Municipio(
            uf=item["uf"],
            nome=item["municipio"],
            cnpj=item["cnpj"],
            status_convenio=item["status_convenio"],
            ambiente_nacional=bool(item["ambiente_nacional"]),
            emissor_nacional=bool(item["emissor_nacional"]),
            populacao=item["populacao"],
            inicio_vigencia=item["inicio_vigencia"],
        )
        for item in bruto["municipios"]
    )


def _chave(municipio: Municipio) -> tuple[int, int]:
    """Ordena por população decrescente; sem população vai para o fim, nunca para o topo."""
    return (-(municipio.populacao or 0), 0 if municipio.atende_padrao_nacional else 1)


def total() -> int:
    return len(_municipios())


def cobertura() -> dict[str, int]:
    """Contagem por estado de atendimento — é o número que a página pública mostra."""
    municipios = _municipios()
    atendidos = sum(1 for municipio in municipios if municipio.atende_padrao_nacional)
    return {
        "total": len(municipios),
        "atendidos_padrao_nacional": atendidos,
        "dependem_de_driver_municipal": len(municipios) - atendidos,
    }


def ufs() -> tuple[str, ...]:
    return tuple(sorted({municipio.uf for municipio in _municipios()}))


def por_uf(uf: str) -> tuple[Municipio, ...]:
    """Municípios da UF, priorizados por população e adesão ao padrão nacional."""
    procurada = uf.strip().upper()
    achados = [municipio for municipio in _municipios() if municipio.uf == procurada]
    if not achados:
        raise MunicipioDesconhecido(f"nenhum município para a UF {procurada!r}")
    return tuple(sorted(achados, key=_chave))


def buscar(uf: str, nome: str) -> Municipio:
    procurada = uf.strip().upper()
    alvo = nome.strip().upper()
    for municipio in _municipios():
        if municipio.uf == procurada and municipio.nome.upper() == alvo:
            return municipio
    raise MunicipioDesconhecido(f"município não encontrado: {procurada}/{nome}")


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().upper())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


@lru_cache(maxsize=1)
def _por_nome() -> Mapping[tuple[str, str], Municipio]:
    """Índice em cache, só de leitura: quem consulta não altera o que os outros vão ler."""
    return MappingProxyType({(m.uf, _sem_acento(m.nome)): m for m in _municipios()})


def por_ibge(codigo: str) -> Municipio | None:
    """Município da planilha de adesão pelo código IBGE (nome do IBGE sem acento = nome da planilha).

    `None` quando o código não existe no IBGE ou quando a grafia da planilha diverge da do IBGE (16 casos na
    planilha de 24/11/2026): sem par seguro, a adesão fica sem confirmação — não se escolhe um município parecido.
    """
    localidade = localidades.municipio(codigo)
    if localidade is None:
        return None
    nome, uf = localidade
    return _por_nome().get((uf, _sem_acento(nome)))


def prioridade(limite: int = 20) -> tuple[Municipio, ...]:
    """Fila de trabalho da F9: quem atende o padrão nacional primeiro, depois por população.

    Município que depende de driver próprio entra **depois**, porque implementar driver é caro e não deve
    competir com o que o padrão nacional já cobre.
    """
    if limite < 1:
        raise MunicipioDesconhecido(f"limite precisa ser positivo: {limite}")
    return tuple(sorted(_municipios(), key=_chave)[:limite])


__all__ = [
    "Municipio",
    "MunicipioDesconhecido",
    "buscar",
    "cobertura",
    "por_ibge",
    "por_uf",
    "prioridade",
    "total",
    "ufs",
]
