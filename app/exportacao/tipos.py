"""Vocabulário fechado da exportação (ADR 0025): documentos, direções e situações.

Sem dependência de banco nem de rota: o esquema do vínculo (`app/consumidores/schemas.py`) e o da exportação usam
as mesmas listas, e o manifesto escreve exatamente estes valores.
"""

from __future__ import annotations

from typing import Literal

Documento = Literal["nfe", "nfce", "nfse", "cte", "cteos", "mdfe"]
DOCUMENTOS: tuple[Documento, ...] = ("nfe", "nfce", "nfse", "cte", "cteos", "mdfe")

#: `emitidos` = documentos do próprio tenant (`fiscal_documents`); `recebidos` = recebidos e tomados
#: (`documentos_recebidos`, que guarda NF-e, CT-e, MDF-e e NFS-e tomada).
Direcao = Literal["emitidos", "recebidos"]
DIRECOES: tuple[Direcao, ...] = ("emitidos", "recebidos")

#: Situação do documento no instante em que ele entrou no ZIP. `pendente` = sem desfecho do autorizador (sem prova
#: de autorização e sem código de rejeição): o XML que sai é o assinado, e o manifesto diz isso.
Situacao = Literal["autorizado", "cancelado", "denegado", "rejeitado", "pendente"]
SITUACOES: tuple[Situacao, ...] = ("autorizado", "cancelado", "denegado", "rejeitado", "pendente")

__all__ = ["DIRECOES", "DOCUMENTOS", "SITUACOES", "Direcao", "Documento", "Situacao"]
