"""As colunas do arquivo da importação e a conversão de cada célula para o campo do contrato v2.

Cada coluna aponta para **um** campo do pedido unitário (`PedidoNfseV2In`, `PedidoNfseMunicipalV2In`). Aqui só se
converte o texto para o tipo do campo; quem diz se o valor vale é o esquema do contrato e as conferências da emissão.

Nenhuma mensagem repete o conteúdo da célula: ele pode ser documento ou nome do tomador.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Final, Literal, TypedDict

from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.nfse import EmitenteNfseIn
from app.core.catalogo_erros import CodigoErro

Tipo = Literal["texto", "data", "centavos", "percentual"]


class ErroDaLinha(TypedDict):
    codigo: str
    #: Nome da coluna, ou o campo do contrato quando ele não tem coluna. `None`: a linha inteira.
    campo: str | None
    motivo: str


@dataclass(frozen=True, slots=True)
class Coluna:
    nome: str
    caminho: str
    tipo: Tipo = "texto"
    #: Tem de estar no cabeçalho. O que cada linha é obrigada a preencher quem diz é o contrato.
    obrigatoria: bool = False
    so_municipal: bool = False


_SERV = "documento.serv"
_VALORES = "documento.valores"
_MUN = f"{_VALORES}.trib.tribMun"
_FED = f"{_VALORES}.trib.tribFed"
_TOT = f"{_VALORES}.trib.totTrib"
_TOMA = "documento.toma"

COLUNAS: Final = (
    Coluna("referencia", "referencia", obrigatoria=True),
    Coluna("substitui_referencia", "substitui_referencia"),
    Coluna("data_competencia", "documento.dCompet", "data", obrigatoria=True),
    Coluna("codigo_tributacao_nacional", f"{_SERV}.cServ.cTribNac", obrigatoria=True),
    Coluna("codigo_tributacao_municipal", f"{_SERV}.cServ.cTribMun"),
    Coluna("codigo_nbs", f"{_SERV}.cServ.cNBS"),
    Coluna("codigo_interno", f"{_SERV}.cServ.cIntContrib"),
    Coluna("descricao", f"{_SERV}.cServ.xDescServ", obrigatoria=True),
    Coluna("municipio_prestacao", f"{_SERV}.locPrest.cLocPrestacao", obrigatoria=True),
    Coluna("valor_servico", f"{_VALORES}.vServPrest.vServ_cents", "centavos", obrigatoria=True),
    Coluna("desconto_incondicionado", f"{_VALORES}.vDescCondIncond.vDescIncond_cents", "centavos"),
    Coluna("desconto_condicionado", f"{_VALORES}.vDescCondIncond.vDescCond_cents", "centavos"),
    Coluna("tributacao_issqn", f"{_MUN}.tribISSQN", obrigatoria=True),
    Coluna("retencao_issqn", f"{_MUN}.tpRetISSQN", obrigatoria=True),
    Coluna("aliquota_issqn", f"{_MUN}.pAliq_ppm", "percentual"),
    Coluna("municipio_incidencia", f"{_MUN}.cLocIncid", so_municipal=True),
    Coluna("imunidade_tipo", f"{_MUN}.tpImunidade"),
    Coluna("suspensao_tipo", f"{_MUN}.exigSusp.tpSusp"),
    Coluna("suspensao_processo", f"{_MUN}.exigSusp.nProcesso"),
    Coluna("tomador_cnpj", f"{_TOMA}.CNPJ"),
    Coluna("tomador_cpf", f"{_TOMA}.CPF"),
    Coluna("tomador_nif", f"{_TOMA}.NIF"),
    Coluna("tomador_motivo_sem_nif", f"{_TOMA}.cNaoNIF"),
    Coluna("tomador_inscricao_municipal", f"{_TOMA}.IM"),
    Coluna("tomador_nome", f"{_TOMA}.xNome"),
    Coluna("tomador_telefone", f"{_TOMA}.fone"),
    Coluna("tomador_email", f"{_TOMA}.email"),
    Coluna("tomador_municipio", f"{_TOMA}.end.endNac.cMun"),
    Coluna("tomador_cep", f"{_TOMA}.end.endNac.CEP"),
    Coluna("tomador_logradouro", f"{_TOMA}.end.xLgr"),
    Coluna("tomador_numero", f"{_TOMA}.end.nro"),
    Coluna("tomador_complemento", f"{_TOMA}.end.xCpl"),
    Coluna("tomador_bairro", f"{_TOMA}.end.xBairro"),
    Coluna("retencao_inss", f"{_FED}.vRetCP_cents", "centavos"),
    Coluna("retencao_irrf", f"{_FED}.vRetIRRF_cents", "centavos"),
    Coluna("retencao_contribuicoes", f"{_FED}.vRetCSLL_cents", "centavos"),
    Coluna("pis_cofins_cst", f"{_FED}.piscofins.CST"),
    Coluna("pis_cofins_base", f"{_FED}.piscofins.vBCPisCofins_cents", "centavos"),
    Coluna("pis_aliquota", f"{_FED}.piscofins.pAliqPis_ppm", "percentual"),
    Coluna("cofins_aliquota", f"{_FED}.piscofins.pAliqCofins_ppm", "percentual"),
    Coluna("pis_valor", f"{_FED}.piscofins.vPis_cents", "centavos"),
    Coluna("cofins_valor", f"{_FED}.piscofins.vCofins_cents", "centavos"),
    Coluna("pis_cofins_retencao", f"{_FED}.piscofins.tpRetPisCofins"),
    Coluna("total_tributos_federal", f"{_TOT}.vTotTrib.vTotTribFed_cents", "centavos"),
    Coluna("total_tributos_estadual", f"{_TOT}.vTotTrib.vTotTribEst_cents", "centavos"),
    Coluna("total_tributos_municipal", f"{_TOT}.vTotTrib.vTotTribMun_cents", "centavos"),
    Coluna("percentual_tributos_federal", f"{_TOT}.pTotTrib.pTotTribFed_ppm", "percentual"),
    Coluna("percentual_tributos_estadual", f"{_TOT}.pTotTrib.pTotTribEst_ppm", "percentual"),
    Coluna("percentual_tributos_municipal", f"{_TOT}.pTotTrib.pTotTribMun_ppm", "percentual"),
    Coluna("percentual_tributos_simples", f"{_TOT}.pTotTribSN_ppm", "percentual"),
    Coluna("tributos_nao_informados", f"{_TOT}.indTotTrib"),
    Coluna("ibscbs_consumidor_final", "documento.IBSCBS.indFinal"),
    Coluna("ibscbs_indicador_operacao", "documento.IBSCBS.cIndOp"),
    Coluna("ibscbs_cst", "documento.IBSCBS.valores.trib.CST"),
    Coluna("ibscbs_classificacao", "documento.IBSCBS.valores.trib.cClassTrib"),
    Coluna("pedido_numero", f"{_SERV}.infoCompl.xPed"),
    Coluna("documento_referencia", f"{_SERV}.infoCompl.docRef"),
    Coluna("informacoes_complementares", f"{_SERV}.infoCompl.xInfComp"),
)
#: Colunas que o CSV das recusadas acrescenta. No reenvio são aceitas, ignoradas e avisadas na prévia.
COLUNAS_DA_RECUSA: Final = ("recusa_linha", "recusa_codigo", "recusa_campo", "recusa_motivo")
#: Tags que o emitente também tem: sozinhas, não dizem se o problema é da coluna do tomador.
_DO_EMITENTE: Final = frozenset(EmitenteNfseIn.model_fields)
_POR_CAMINHO: Final = {coluna.caminho: coluna.nome for coluna in COLUNAS}

_DATA: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: Inteiro, ou uma ou duas casas depois de um separador só.
_SIMPLES: Final = re.compile(r"([0-9]{1,15})(?:[.,]([0-9]{1,2}))?")
#: Milhar **e** decimal, com separadores diferentes: `1.234,56` e `1,234.56`.
_MILHAR: Final = re.compile(
    r"([0-9]{1,3}(?:\.[0-9]{3}){1,4}),([0-9]{1,2})|([0-9]{1,3}(?:,[0-9]{3}){1,4})\.([0-9]{1,2})"
)
_NUMERICO: Final = re.compile(r"[0-9][0-9.,]*")

#: O que a planilha interpreta como fórmula no começo da célula, inclusive em largura inteira.
_GATILHOS: Final = r"[=+\-@\t\r\uff1d\uff0b\uff0d\uff20]"
_FORMULA: Final = re.compile(f"'*{_GATILHOS}")
_PROTEGIDA: Final = re.compile(f"'+{_GATILHOS}")


def do_modelo(modelo: str) -> dict[str, Coluna]:
    municipal = modelo == ModeloV2.NFSE_MUNICIPAL
    return {c.nome: c for c in COLUNAS if municipal or not c.so_municipal}


def campo_do_caminho(caminho: str) -> str:
    """O nome da coluna do campo do contrato, dito pelo caminho, pelo grupo de uma coluna só ou pelo fim (`toma.CPF`, `cNBS`).

    Sem uma coluna certa (grupo com várias, dado do emitente), volta o próprio campo.
    """
    if caminho in _POR_CAMINHO:
        return _POR_CAMINHO[caminho]
    candidatas = [
        coluna.nome
        for coluna in COLUNAS
        if coluna.caminho.startswith(f"{caminho}.")
        or (
            caminho not in _DO_EMITENTE
            and f".{re.sub('_(cents|ppm)$', '', coluna.caminho)}".endswith(f".{caminho}")
        )
    ]
    return candidatas[0] if len(candidatas) == 1 else caminho


def erro(codigo: str, campo: str | None, motivo: str) -> ErroDaLinha:
    return {"codigo": str(codigo), "campo": campo, "motivo": motivo}


def _centesimos(texto: str) -> int:
    """`150`, `150,5`, `150.50`, `1.234,56` e `1,234.56` em centésimos. `1.234` pode ser mil ou um: recusado."""
    if simples := _SIMPLES.fullmatch(texto):
        inteiro, casas = simples[1], simples[2] or ""
    elif milhar := _MILHAR.fullmatch(texto):
        inteiro = re.sub("[.,]", "", milhar[1] or milhar[3])
        casas = milhar[2] or milhar[4]
    elif _NUMERICO.fullmatch(texto):
        raise ValueError(
            "número ambíguo ou com mais de duas casas: use separador decimal com uma ou duas casas (150,50 ou 150.50); "
            "o de milhar só com o decimal junto (1.234,56)"
        )
    else:
        raise ValueError(
            "número inválido: só algarismos e o separador decimal, sem sinal nem moeda"
        )
    return int(inteiro) * 100 + int(casas.ljust(2, "0"))


def converter(tipo: Tipo, texto: str) -> str | int:
    """O valor do campo no contrato. `ValueError` com o motivo, sem o valor."""
    if tipo == "centavos":
        return _centesimos(texto)
    if tipo == "percentual":
        return _centesimos(texto) * 100
    if tipo == "data":
        try:
            valida = _DATA.fullmatch(texto) is not None and bool(date.fromisoformat(texto))
        except ValueError:
            valida = False
        if not valida:
            raise ValueError("data inválida: use AAAA-MM-DD")
    return texto


def montar(modelo: str, celulas: dict[str, str]) -> tuple[dict[str, Any], list[ErroDaLinha]]:
    """O pedido aninhado, só com as células preenchidas, e as que não puderam ser convertidas.

    O grupo da coluna obrigatória existe mesmo vazio: a falta é dita no campo, e não no grupo inteiro.
    """
    dados: dict[str, Any] = {}
    erros: list[ErroDaLinha] = []
    for nome, coluna in do_modelo(modelo).items():
        texto = celulas.get(nome, "")
        if not texto and not coluna.obrigatoria:
            continue
        *grupos, campo = coluna.caminho.split(".")
        alvo = dados
        for grupo in grupos:
            alvo = alvo.setdefault(grupo, {})
        if not texto:
            continue
        try:
            alvo[campo] = converter(coluna.tipo, texto)
        except ValueError as exc:
            erros.append(erro(CodigoErro.PEDIDO_INVALIDO, nome, str(exc)))
    return dados, erros


def dobrar_formula(texto: str) -> str:
    """Põe um apóstrofo na frente do que a planilha leria como fórmula."""
    return f"'{texto}" if _FORMULA.match(texto) else texto


def sem_formula(texto: str) -> str:
    """Desfaz `dobrar_formula`: tira um apóstrofo, e só o que protege uma fórmula."""
    return texto[1:] if _PROTEGIDA.match(texto) else texto


__all__ = [
    "COLUNAS",
    "COLUNAS_DA_RECUSA",
    "Coluna",
    "ErroDaLinha",
    "campo_do_caminho",
    "converter",
    "do_modelo",
    "dobrar_formula",
    "erro",
    "montar",
    "sem_formula",
]
