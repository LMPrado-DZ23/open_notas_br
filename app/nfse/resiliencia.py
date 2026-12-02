"""Reexporta o registro de circuitos de `app.core.resiliencia`.

O módulo nasceu aqui porque a NFS-e foi o primeiro transporte real; a F1 o promoveu para `app/core`,
para que NF-e/CT-e/MDF-e usem o mesmo registro sem depender do domínio da NFS-e. Os imports antigos
continuam válidos — este arquivo só reexporta.
"""

from app.core.resiliencia import (
    TRANSITORIAS,
    RegistroCircuitos,
    chave_municipio,
    chave_sefaz,
    executar,
    registro_padrao,
)

__all__ = [
    "TRANSITORIAS",
    "RegistroCircuitos",
    "chave_municipio",
    "chave_sefaz",
    "executar",
    "registro_padrao",
]
