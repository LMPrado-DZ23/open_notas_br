"""`idAtividade` do PGDAS-D -> atividade do motor do Simples, e o tributo que a própria atividade diz que sai.

A tabela só **traduz** o catálogo oficial (`dados_de_dominio`, 43 atividades). Anexo, tributos e valor saem do motor da
apuração (`app.tributario.simples_apuracao`), sem segunda regra aqui. Fonte do enquadramento: manual do PGDAS-D
(versão 20261113), item 8, p. 64 a 67, e Resolução CGSN 140/2018, art. 25 (de 2027 em diante, com a 190/2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.tributario.simples_receita import AtividadeSimples as A


@dataclass(frozen=True, slots=True)
class AtividadePgdasd:
    atividade: A
    fonte: str
    #: Tributo fora do DAS pela descrição da atividade: ISS retido ou ICMS do substituído.
    sai: str | None = None
    #: A descrição junta ST, monofásica e antecipação: o que sai (ICMS, PIS, Cofins) depende da qualificação de cada um.
    depende_da_qualificacao: bool = False
    exterior: bool = False


_R = "Res. CGSN 140/2018, art. 25"
_REVENDA = f"manual do PGDAS-D, p. 64 (Anexo I); {_R}, §1º, I"
_INDUSTRIA = f"manual do PGDAS-D, p. 64 (Anexo II); {_R}, §1º, II"
_LOCACAO = f"manual do PGDAS-D, p. 65, e (Anexo III sem o ISS); {_R}, §1º, VI, e §5º"
_CONTABIL = f"manual do PGDAS-D, p. 65, d (Anexo III sem o ISS); {_R}, §1º, VIII"
_FATOR_R = f"manual do PGDAS-D, p. 64, a (Anexo III ou V); {_R}, §1º, V"
_ANEXO_III = f"manual do PGDAS-D, p. 64, b (Anexo III); {_R}, §1º, III"
_ANEXO_IV = f"manual do PGDAS-D, p. 65, c (Anexo IV); {_R}, §1º, IV"
_OBRAS = f"manual do PGDAS-D, p. 65, f (subitens 7.02 e 7.05: Anexo III ou IV); {_R}, §1º, III e IV"
_COLETIVO = f"manual do PGDAS-D, p. 65, f (subitem 16.01: Anexo III); {_R}, §1º, III, d"
_TRANSPORTE = (
    f"manual do PGDAS-D, p. 66, g (Anexo III sem o ISS, com o ICMS do Anexo I); {_R}, §1º, IX"
)
_IPI_ISS = (
    f"manual do PGDAS-D, p. 67, h (Anexo II sem o ICMS, com o ISS do Anexo III); {_R}, §1º, VII"
)
_RETIDO = "; ISS retido: §9º, II"
_ST_ICMS = "; ICMS do substituído: §8º, I"
_QUALIFICADA = "; ST, monofásica e antecipação: manual, p. 26 a 29, e §§6º a 8º"
_EXPORTACAO = "; exportação: §3º"


def _interna(atividade: A, fonte: str) -> AtividadePgdasd:
    return AtividadePgdasd(atividade, fonte)


def _retido(atividade: A, fonte: str) -> AtividadePgdasd:
    return AtividadePgdasd(atividade, fonte + _RETIDO, sai="ISS")


def _substituido(atividade: A) -> AtividadePgdasd:
    return AtividadePgdasd(atividade, _TRANSPORTE + _ST_ICMS, sai="ICMS")


def _externa(atividade: A, fonte: str) -> AtividadePgdasd:
    return AtividadePgdasd(atividade, fonte + _EXPORTACAO, exterior=True)


ATIVIDADES: Final[dict[int, AtividadePgdasd]] = {
    1: _interna(A.REVENDA, _REVENDA),
    2: AtividadePgdasd(A.REVENDA, _REVENDA + _QUALIFICADA, depende_da_qualificacao=True),
    3: _externa(A.REVENDA, _REVENDA),
    4: _interna(A.INDUSTRIA, _INDUSTRIA),
    5: AtividadePgdasd(A.INDUSTRIA, _INDUSTRIA + _QUALIFICADA, depende_da_qualificacao=True),
    6: _externa(A.INDUSTRIA, _INDUSTRIA),
    7: _interna(A.LOCACAO_BENS_MOVEIS, _LOCACAO),
    8: _externa(A.LOCACAO_BENS_MOVEIS, _LOCACAO),
    9: _interna(A.ESCRITORIO_CONTABIL_ISS_FIXO, _CONTABIL),
    10: _interna(A.SERVICO_FATOR_R, _FATOR_R),
    11: _interna(A.SERVICO_FATOR_R, _FATOR_R),
    12: _retido(A.SERVICO_FATOR_R, _FATOR_R),
    13: _interna(A.SERVICO_ANEXO_III, _ANEXO_III),
    14: _interna(A.SERVICO_ANEXO_III, _ANEXO_III),
    15: _retido(A.SERVICO_ANEXO_III, _ANEXO_III),
    16: _interna(A.SERVICO_ANEXO_IV, _ANEXO_IV),
    17: _interna(A.SERVICO_ANEXO_IV, _ANEXO_IV),
    18: _retido(A.SERVICO_ANEXO_IV, _ANEXO_IV),
    19: _interna(A.SERVICO_ANEXO_III, _OBRAS),
    20: _interna(A.SERVICO_ANEXO_III, _OBRAS),
    21: _retido(A.SERVICO_ANEXO_III, _OBRAS),
    22: _interna(A.SERVICO_ANEXO_IV, _OBRAS),
    23: _interna(A.SERVICO_ANEXO_IV, _OBRAS),
    24: _retido(A.SERVICO_ANEXO_IV, _OBRAS),
    25: _interna(A.SERVICO_ANEXO_III, _COLETIVO),
    26: _interna(A.SERVICO_ANEXO_III, _COLETIVO),
    27: _retido(A.SERVICO_ANEXO_III, _COLETIVO),
    28: _externa(A.ESCRITORIO_CONTABIL_ISS_FIXO, _CONTABIL),
    29: _externa(A.SERVICO_FATOR_R, _FATOR_R),
    30: _externa(A.SERVICO_ANEXO_III, _ANEXO_III),
    31: _externa(A.SERVICO_ANEXO_IV, _ANEXO_IV),
    32: _externa(A.SERVICO_ANEXO_III, _OBRAS),
    33: _externa(A.SERVICO_ANEXO_IV, _OBRAS),
    34: _interna(A.TRANSPORTE_INTERMUNICIPAL, _TRANSPORTE),
    35: _substituido(A.TRANSPORTE_INTERMUNICIPAL),
    36: _interna(A.COMUNICACAO, _TRANSPORTE),
    37: _substituido(A.COMUNICACAO),
    38: _externa(A.TRANSPORTE_INTERMUNICIPAL, _TRANSPORTE),
    39: _externa(A.COMUNICACAO, _TRANSPORTE),
    40: _interna(A.IPI_E_ISS, _IPI_ISS),
    41: _interna(A.IPI_E_ISS, _IPI_ISS),
    42: _retido(A.IPI_E_ISS, _IPI_ISS),
    43: _externa(A.IPI_E_ISS, _IPI_ISS),
}

__all__ = ["ATIVIDADES", "AtividadePgdasd"]
