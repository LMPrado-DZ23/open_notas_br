"""Grupo `infRespTec` (ZD) da NF-e/NFC-e e o `hashCSRT` (NT 2018.005 v1.52, §2.3 e §2.4).

Fonte: `sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2018.005-v.1.52.pdf` (portal NF-e, sha256 em
`sources/manifest.yaml`, id `F-INS-nfe-nt-2018-005-v-1-52`). O `hashCSRT` é o SHA-1 do CSRT concatenado com a
chave de acesso, em base64 (28 caracteres); o exemplo do §2.4 da NT é o teste deste módulo.

O CSRT só existe aqui em memória, fora do `repr`: o XML leva o hash, nunca o código.

CT-e 4.00, CT-e OS e MDF-e 3.00 têm o mesmo grupo (`TRespTec`), mas o XSD deles diz do `hashCSRT` "(Implementação
em futura NT)" (`src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd` e
`src/notasbr/schemas/mdfe-3.00/mdfeTiposBasico_v3.00.xsd`, anotação do elemento): sem fonte do cálculo nesses
documentos, eles levam só `campos_sem_csrt()`.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field


def hash_csrt(csrt: str, chave: str) -> str:
    """NT 2018.005 §2.3: passo 1 concatena CSRT + chave, passo 2 aplica SHA-1, passo 3 converte para base64.

    O SHA-1 é o algoritmo que a NT fixa para o campo; não é escolha de segurança deste serviço.
    """
    resumo = hashlib.sha1((csrt + chave).encode("ascii"), usedforsecurity=False).digest()
    return base64.b64encode(resumo).decode("ascii")


@dataclass(frozen=True, slots=True)
class ResponsavelTecnico:
    """Quem responde pelo sistema emissor (NT 2018.005 §1.1) e, se a UF exigir, o CSRT em uso."""

    cnpj: str
    contato: str
    email: str
    fone: str
    id_csrt: str | None = None
    csrt: str | None = field(default=None, repr=False)

    def campos_sem_csrt(self) -> dict[str, str]:
        """CNPJ, contato, e-mail e telefone, na ordem do XSD: o grupo dos documentos sem cálculo de `hashCSRT`."""
        return {"CNPJ": self.cnpj, "xContato": self.contato, "email": self.email, "fone": self.fone}

    def grupo(self, chave: str) -> dict[str, object]:
        """Árvore do `infRespTec` da NF-e/NFC-e para a chave dada (o hash depende dela)."""
        dados: dict[str, object] = dict(self.campos_sem_csrt())
        if self.id_csrt is not None and self.csrt is not None:
            dados["idCSRT"] = self.id_csrt
            dados["hashCSRT"] = hash_csrt(self.csrt, chave)
        return dados


__all__ = ["ResponsavelTecnico", "hash_csrt"]
