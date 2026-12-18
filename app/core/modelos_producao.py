"""A lista única dos modelos cuja produção o operador habilita (`tenant.producao_modelos`).

Daqui saem as constantes que as travas usam (`app.core.transmissao`), o tipo aceito em
`PUT /v1/admin/tenants/{id}/producao` (enum e tamanho máximo no OpenAPI) e a orientação do
`AMBIENTE_PRODUCAO_NAO_HABILITADO` no catálogo de erros. Documento novo (NFCom, BP-e, NFAg, NFGás)
entra só aqui, com o slug de `ModeloV2`; `tests/test_producao_trava.py` falha se um modelo com motor em `ModeloV2`
não puder ser habilitado.

Módulo folha de propósito: o catálogo de erros o importa, e a trava importa o catálogo.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

MODELO_NFE = "nfe"
MODELO_NFCE = "nfce"
MODELO_CTE = "cte"
MODELO_CTEOS = "cteos"
MODELO_MDFE = "mdfe"
MODELO_BPE = "bpe"
MODELO_BPE_TM = "bpe-tm"
MODELO_BPE_TA = "bpe-ta"
MODELO_NF3E = "nf3e"
MODELO_DCE = "dce"
MODELO_NFSE_NACIONAL = "nfse-nacional"
MODELO_NFSE_MUNICIPAL = "nfse-municipal"
MODELO_INTEGRA_CONTADOR = "integra-contador"
MODELO_NFCOM = "nfcom"
MODELO_NFAG = "nfag"
MODELO_NFGAS = "nfgas"

#: Documentos fiscais habilitáveis, na ordem em que aparecem no contrato (todos são modelos do `/v2`).
MODELOS_DOCUMENTO: tuple[str, ...] = (
    MODELO_NFE,
    MODELO_NFCE,
    MODELO_CTE,
    MODELO_CTEOS,
    MODELO_MDFE,
    MODELO_BPE,
    MODELO_BPE_TM,
    MODELO_BPE_TA,
    MODELO_NFSE_NACIONAL,
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFCOM,
    MODELO_NFAG,
    MODELO_NFGAS,
    MODELO_NF3E,
    MODELO_DCE,
)

#: Todos os slugs habilitáveis: os documentos e o Integra Contador (que não é documento: habilita as chamadas ao Serpro).
MODELOS_HABILITAVEIS: tuple[str, ...] = (*MODELOS_DOCUMENTO, MODELO_INTEGRA_CONTADOR)

if TYPE_CHECKING:
    ModeloHabilitavel = str
else:
    #: `Literal` montado da lista: o OpenAPI publica o `enum` sem segunda cópia dos slugs.
    ModeloHabilitavel = Literal[MODELOS_HABILITAVEIS]

__all__ = [
    "MODELOS_DOCUMENTO",
    "MODELOS_HABILITAVEIS",
    "MODELO_BPE",
    "MODELO_BPE_TA",
    "MODELO_BPE_TM",
    "MODELO_CTE",
    "MODELO_CTEOS",
    "MODELO_DCE",
    "MODELO_INTEGRA_CONTADOR",
    "MODELO_MDFE",
    "MODELO_NF3E",
    "MODELO_NFAG",
    "MODELO_NFCE",
    "MODELO_NFCOM",
    "MODELO_NFE",
    "MODELO_NFGAS",
    "MODELO_NFSE_MUNICIPAL",
    "MODELO_NFSE_NACIONAL",
    "ModeloHabilitavel",
]
