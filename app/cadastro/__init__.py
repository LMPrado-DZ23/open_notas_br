"""Cadastro: credenciamento por UF e cobertura municipal da NFS-e.

Ambos os módulos existem para o onboarding (F14) e para a página pública de cobertura (F25) **mostrarem o que
sabemos e o que não sabemos**: roteiro genérico é declarado como genérico, e município sem adesão ao padrão
nacional aparece como dependente de driver próprio.
"""

from .credenciamento import (
    Passo,
    RoteiroUf,
    UfSemRoteiro,
    documentos_da_uf,
    roteiro,
    ufs_conferidas,
)
from .municipios import (
    Municipio,
    MunicipioDesconhecido,
    buscar,
    cobertura,
    por_uf,
    prioridade,
    total,
    ufs,
)

__all__ = [
    "Municipio",
    "MunicipioDesconhecido",
    "Passo",
    "RoteiroUf",
    "UfSemRoteiro",
    "buscar",
    "cobertura",
    "documentos_da_uf",
    "por_uf",
    "prioridade",
    "roteiro",
    "total",
    "ufs",
    "ufs_com_roteiro",
    "ufs_conferidas",
]
