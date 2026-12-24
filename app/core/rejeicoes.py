"""Catálogo de rejeições do autorizador: código, causa, ação e se repetir adianta (V7 §10.5).

`app/core/catalogo_erros.py` cobre o que o **motor** devolve; este módulo cobre o que o **autorizador** devolve
(`cStat` e `xMotivo`). Os códigos e as mensagens vêm de `data/rejeicoes.json`, extraído dos Anexos I oficiais e, no
CT-e e no MDF-e, das notas técnicas e da Visão Geral do MOC por `scripts/extrair_rejeicoes.py`, com o SHA-256 de cada PDF. Código que a fonte
não traz não existe aqui.

O que é oficial e o que é do motor:

- `mensagem` e `causa` são do autorizador. `causa` é a condição da regra de validação (CT-e e MDF-e) ou, onde o
  Anexo só traz a tabela de códigos (NF-e e NFC-e), a própria mensagem;
- `acao`, `retentavel` e `classe` são **orientação do motor**, escolhida por regra fixa (`classe_de`) a partir do
  código e do tipo, nunca por código digitado um a um. `retentavel` responde: repetir o mesmo pedido, sem mudar
  nada, pode dar outro resultado?
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from app.contrato_v2.prova import CSTAT_DENEGADA, CSTAT_INCERTA, CSTAT_PROCESSANDO

ARQUIVO: Final = Path(__file__).resolve().parent.parent.parent / "data" / "rejeicoes.json"

#: NF-e: serviço paralisado (108, 109) e consumo indevido (656). O mesmo número significa outra coisa no CT-e e
#: no MDF-e (`656` do MDF-e é divergência de chave), por isso a lista é por fonte.
ESPERA_NFE: Final = frozenset({"108", "109", "656"})
CSTAT_NAO_CATALOGADO: Final = "999"
#: DC-e: serviço paralisado (Visão Geral, K03/K04, 108 e 109) e o número já na base (Anexo I, B06-10 "451 Duplicidade
#: de DCe com diferença na Chave de Acesso", B06-20 "452 Duplicidade de DCe [nProt]" e B06-30 "453 DCe já está
#: cancelada"): consultar a chave (ADR 0030).
ESPERA_DCE: Final = frozenset({"108", "109"})
INCERTA_DCE: Final = frozenset({"451", "452", "453"})
#: Transporte: serviço paralisado (108 e 109), SVC desabilitada pela SEFAZ de origem (114, só no CT-e) e consumo indevido
#: (678): NT CT-e 2024.002 v1.05, B03, B04 e C09; MOC CT-e 4.00, Visão Geral, §8; MOC MDF-e 3.00b, Visão Geral, B03, B04 e §8.
ESPERA_TRANSPORTE: Final = {
    "cte": frozenset({"108", "109", "114", "678"}),
    "mdfe": frozenset({"108", "109", "678"}),
}
#: "Não consta na base de dados": resposta da consulta (NF-e 217), nunca veredito sobre o documento.
CSTAT_NAO_CONSTA: Final = "217"


@dataclass(frozen=True, slots=True)
class Classe:
    nome: str
    acao: str
    retentavel: bool


ESPERAR: Final = Classe(
    "ESPERAR",
    "O autorizador está paralisado ou limitou o consumo. Aguarde e tente de novo, sem laço. Na emissão do "
    "`/v2`, repetir a mesma referência só devolve o resultado gravado, sem falar com o autorizador: envie o "
    "pedido outra vez com referência nova e `substitui_referencia` apontando a anterior. Nas consultas, repita "
    "a chamada.",
    True,
)
#: No transporte a resposta deixa o documento em `situacao_incerta`, e a nova tentativa só sai depois do desfecho.
ESPERAR_TRANSPORTE: Final = Classe(
    "ESPERAR",
    "O autorizador está paralisado ou limitou o consumo. Aguarde, sem laço, e reconsulte o documento antes de "
    "reenviar: `POST /v2/{modelo}/documentos/{referencia}/reconsultar`. Se a consulta autorizar, acabou. Se o "
    "estado passar a `erro_envio` ou `rejeitado`, envie o pedido com referência nova e `substitui_referencia` "
    "apontando a anterior. Em `situacao_incerta`, espere e reconsulte de novo. Nas consultas e nos eventos, "
    "repita a chamada.",
    True,
)
PROCESSANDO: Final = Classe(
    "PROCESSANDO",
    "O lote ainda está em processamento. Consulte o recibo ou a chave depois de alguns segundos; não reenvie.",
    True,
)
CONSULTAR: Final = Classe(
    "CONSULTAR_SITUACAO",
    "O documento já consta na base do autorizador. Consulte a situação pela chave em vez de reenviar; "
    "reenviar devolve a mesma recusa.",
    False,
)
DENEGADO: Final = Classe(
    "DENEGADO",
    "O uso foi denegado e o número está consumido. Regularize a pendência que a mensagem aponta e emita "
    "outro documento; repetir este não muda o resultado.",
    False,
)
NAO_CATALOGADO: Final = Classe(
    "NAO_CATALOGADO",
    "O autorizador devolveu um erro que ele mesmo não catalogou. Consulte a situação do documento pela "
    "chave antes de reenviar e leve o `xMotivo` ao suporte do autorizador se persistir.",
    False,
)
RESULTADO: Final = Classe(
    "RESULTADO",
    "Não é rejeição: é o resultado do processamento que a mensagem descreve. Nada a corrigir.",
    False,
)
CORRIGIR: Final = Classe(
    "CORRIGIR_PEDIDO",
    "Corrija o dado que `causa` aponta e envie de novo com nova referência. Repetir o mesmo pedido, sem "
    "alterar nada, devolve a mesma rejeição.",
    False,
)


def classe_de(fonte: str, codigo: str, tipo: str) -> Classe:
    """Classe de orientação do código. Ordem importa: o mais específico primeiro."""
    nfe = fonte == "nfe"
    if nfe and codigo in ESPERA_NFE:
        return ESPERAR
    # 999 "Erro não catalogado" na NF-e (Anexo I 4.4.2) e no BP-e (MOC 1.00b §8.2).
    if fonte in ("nfe", "bpe") and codigo == CSTAT_NAO_CATALOGADO:
        return NAO_CATALOGADO
    if nfe and codigo in CSTAT_PROCESSANDO:
        return PROCESSANDO
    if fonte == "dce" and codigo in ESPERA_DCE:
        return ESPERAR
    if codigo in ESPERA_TRANSPORTE.get(fonte, ()):
        return ESPERAR_TRANSPORTE
    if codigo in CSTAT_INCERTA or (fonte == "dce" and codigo in INCERTA_DCE):
        return CONSULTAR
    if nfe and codigo in CSTAT_DENEGADA:
        return DENEGADO
    if tipo == "resultado":
        return RESULTADO
    return CORRIGIR


def decide_o_documento(modelo: str, cstat: str, *, consulta: bool = False) -> bool:
    """O código é veredito do autorizador sobre o próprio documento, pelo catálogo oficial do modelo.

    Decide a denegação e, na resposta à autorização, a rejeição do conteúdo (`CORRIGIR_PEDIDO`). Não decidem, porque o
    documento pode existir no autorizador e só a consulta diz: processamento, duplicidade, serviço paralisado,
    consumo indevido, erro não catalogado, código fora da fonte oficial e 217 "não consta", que a autorização ainda
    em andamento pode desmentir. Na consulta (`consulta=True`) a rejeição é do pedido de consulta (ambiente,
    certificado), não do documento: só a denegação decide.
    """
    achada = buscar(modelo, cstat)
    if achada is None or cstat == CSTAT_NAO_CONSTA:
        return False
    if consulta:
        return achada.classe is DENEGADO
    return achada.classe in (CORRIGIR, DENEGADO)


@dataclass(frozen=True, slots=True)
class Rejeicao:
    modelos: tuple[str, ...]
    fonte: str
    codigo: str
    tipo: str
    mensagem: str
    causa: str
    regra: str | None
    regras: tuple[tuple[str, str], ...]
    variantes: tuple[str, ...]
    #: Nota técnica ou Visão Geral que traz o código, com a página do PDF.
    notas: tuple[str, ...]
    classe: Classe

    @property
    def acao(self) -> str:
        return self.classe.acao

    @property
    def retentavel(self) -> bool:
        return self.classe.retentavel


@lru_cache(maxsize=1)
def _dados() -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return dados


@lru_cache(maxsize=1)
def _catalogo() -> dict[tuple[str, str], Rejeicao]:
    modelos = {f["id"]: tuple(f["modelos"]) for f in _dados()["fontes"]}
    return {
        (item["fonte"], item["codigo"]): Rejeicao(
            modelos=modelos[item["fonte"]],
            fonte=item["fonte"],
            codigo=item["codigo"],
            tipo=item["tipo"],
            mensagem=item["mensagem"],
            causa=item["condicao"] or item["mensagem"],
            regra=item["regra"],
            regras=tuple((r["regra"], r["condicao"]) for r in item["regras"]),
            variantes=tuple(item["variantes"]),
            notas=tuple(item.get("notas", ())),
            classe=classe_de(item["fonte"], item["codigo"], item["tipo"]),
        )
        for item in _dados()["rejeicoes"]
    }


def fontes() -> list[dict[str, Any]]:
    """Arquivo, título e SHA-256 do que sustenta cada tabela."""
    return [dict(fonte) for fonte in _dados()["fontes"]]


def fonte_do_modelo(modelo: str) -> str | None:
    return next((f["id"] for f in _dados()["fontes"] if modelo in f["modelos"]), None)


def listar(*, modelo: str | None = None) -> list[Rejeicao]:
    fonte = fonte_do_modelo(modelo) if modelo is not None else None
    if modelo is not None and fonte is None:
        return []
    return [r for (origem, _), r in _catalogo().items() if fonte in (None, origem)]


def buscar(modelo: str, codigo: str) -> Rejeicao | None:
    fonte = fonte_do_modelo(modelo)
    return None if fonte is None else _catalogo().get((fonte, codigo))


def orientacao_de(modelo: str | None, cstat: str | None) -> dict[str, Any] | None:
    """Causa, ação e retentabilidade do código, ou `None` quando a fonte oficial não o traz.

    Código fora do catálogo não ganha orientação: o motor não inventa causa nem ação para ele.
    """
    achada = buscar(modelo or "", cstat or "")
    if achada is None:
        return None
    return {
        "causa": achada.causa,
        "acao": achada.acao,
        "retentavel": achada.retentavel,
        "classe": achada.classe.nome,
        "fonte": achada.fonte,
    }


def com_orientacao(modelo: str | None, rejeicao: dict[str, Any] | None) -> dict[str, Any] | None:
    """`{cStat, xMotivo}` da autoridade acrescido de `orientacao`, quando o código consta da fonte oficial."""
    if rejeicao is None:
        return None
    orientacao = orientacao_de(modelo, str(rejeicao.get("cStat", "")))
    return rejeicao if orientacao is None else {**rejeicao, "orientacao": orientacao}
