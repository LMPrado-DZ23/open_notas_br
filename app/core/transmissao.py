"""Regras de acesso comuns a toda rota que fala com o autorizador.

Três travas, nomes públicos, um só lugar — antes `_exigir_escopo_de_transmissao` era privada de
`app.api.v1.nfe_emissao` e importada por NFC-e, CT-e OS, MDF-e e /v2 (nome privado atravessando módulo,
o que `tests/test_transmissao_regras.py` agora proíbe):

- :func:`exigir_escopo_de_transmissao`: chave legada (sem lista de escopos) não transmite por omissão;
- :func:`exigir_producao_habilitada`: produção é flag **desligada por padrão**, por tenant, documento e
  ambiente (MASTER_MISSION E9, §11 e §14). Exige a habilitação do modelo pelo operador
  (`tenant.producao_modelos`, `PUT /v1/admin/tenants/{id}/producao`) **e** o escopo `producao` na chave.
  Homologação não passa por aqui.
  Vale também para a consulta que não parte de um documento do tenant (status do serviço, distribuição DF-e,
  MDF-e não encerrados), como no `/v2`;
- :func:`exigir_escopo_de_consulta`: consultar um documento na produção usa o A1 do tenant contra o autorizador de produção,
  então exige o escopo de transmissão mesmo numa leitura (`GET`). Homologação não passa por aqui.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.modelos_producao import (
    MODELO_BPE,
    MODELO_CTE,
    MODELO_CTEOS,
    MODELO_DCE,
    MODELO_MDFE,
    MODELO_NF3E,
    MODELO_NFAG,
    MODELO_NFCE,
    MODELO_NFCOM,
    MODELO_NFE,
    MODELO_NFGAS,
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    MODELOS_HABILITAVEIS,
)
from app.db.models.enums import AmbienteFiscal

if TYPE_CHECKING:
    from app.db.models.tenant import Tenant


#: O 403 de `exigir_producao_habilitada` nas rotas de consulta, para o contrato publicado.
RESPOSTA_SEM_PRODUCAO: dict[int | str, dict[str, Any]] = {
    403: {
        "description": (
            "Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou "
            "ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio"
        )
    }
}


#: Código do modelo (`mod` do leiaute, coluna `modelo` de `webservices_sefaz`) → slug.
_MODELO_DO_CODIGO = {
    "55": MODELO_NFE,
    "65": MODELO_NFCE,
    "57": MODELO_CTE,
    "67": MODELO_CTEOS,
    "58": MODELO_MDFE,
    # O BP-e TM e o TA são variantes do 63 com credenciamento próprio: o slug delas vem da raiz do XML
    # (`app.bpe.variante.da_raiz`), e este é o do BP-e normal.
    "63": MODELO_BPE,
    "62": MODELO_NFCOM,
    "75": MODELO_NFAG,
    "76": MODELO_NFGAS,
    "66": MODELO_NF3E,
    "99": MODELO_DCE,
}


def modelo_do_codigo(codigo: str) -> str:
    """`mod` ("55", "65", "57", "67", "58", "63", "66", "99") → slug de `producao_modelos`.

    Código fora da tabela volta como está: nenhum slug habilitável coincide com ele, então a produção é recusada
    (falha fechada) e a homologação segue.
    """
    return _MODELO_DO_CODIGO.get(codigo, codigo)


def exigir_escopo_de_transmissao(tenant: Tenant) -> None:
    """Transmissão exige escopo **declarado**: chave legada (sem lista) não emite por omissão.

    Só o caso `None` é tratado aqui: chave com lista e sem `emissao` já é barrada por `deps._exigir_escopo`
    em qualquer método que não seja leitura, antes de chegar ao handler. Duplicar a checagem criaria um
    ramo que nenhum request alcança — cobertura morta disfarçada de defesa.
    """
    if tenant.api_key_escopos is None:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "transmissão exige chave com escopo explícito; esta chave é anterior ao conceito de escopo "
                "e não tem restrição declarada"
            ),
            proxima_acao="emita uma chave nova com escopo 'emissao' e use-a para transmitir",
        )


def exigir_escopo_de_emissao(
    tenant: Tenant, *, detalhe: str = "transmissão exige o escopo `emissao` na chave de API"
) -> None:
    """Escopo declarado **e** com `emissao`. Para quem não passou por `deps._exigir_escopo`: worker e leitura.

    O worker transmite depois do pedido, e a chave pode ter sido trocada por uma só de leitura nesse meio-tempo.
    """
    exigir_escopo_de_transmissao(tenant)
    escopos = tenant.api_key_escopos or []
    if "emissao" not in escopos:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=detalhe,
            escopo_exigido="emissao",
            escopos=sorted(escopos),
        )


def exigir_producao_habilitada(
    tenant: Tenant, *, modelo: str, ambiente: AmbienteFiscal | str
) -> None:
    """Em produção, o modelo precisa estar habilitado para o tenant e a chave precisa do escopo `producao`.

    Recusa antes de qualquer envio: certificado, número e transmissão vêm depois. **Falha fechada**: só a
    homologação sai cedo, comparada por valor (`AmbienteFiscal` é `StrEnum`; a string crua "homologacao"
    vale o mesmo). `"producao"` cru, valor desconhecido ou vazio passam pelas conferências.
    """
    if ambiente == AmbienteFiscal.HOMOLOGACAO:
        return
    if modelo not in (tenant.producao_modelos or []):
        raise ErroDeCliente(
            CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO,
            detalhe=f"produção do modelo {modelo} não está habilitada para este tenant",
            modelo=modelo,
        )
    if "producao" not in (tenant.api_key_escopos or []):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="ambiente=producao exige o escopo `producao` na chave de API",
            escopo_exigido="producao",
        )


def exigir_escopo_de_consulta(tenant: Tenant, *, ambiente: AmbienteFiscal | str) -> None:
    """Em produção, a consulta exige escopo declarado (`exigir_escopo_de_transmissao`) e `emissao` na lista.

    Falha fechada como :func:`exigir_producao_habilitada`: só a homologação sai cedo.
    """
    if ambiente == AmbienteFiscal.HOMOLOGACAO:
        return
    exigir_escopo_de_emissao(
        tenant, detalhe="consulta em produção exige o escopo `emissao`, o mesmo da transmissão"
    )


#: Re-exportados: quem trava importa os slugs daqui; a lista mora em `app.core.modelos_producao`.
__all__ = [
    "MODELOS_HABILITAVEIS",
    "MODELO_BPE",
    "MODELO_CTE",
    "MODELO_CTEOS",
    "MODELO_DCE",
    "MODELO_MDFE",
    "MODELO_NF3E",
    "MODELO_NFCE",
    "MODELO_NFE",
    "MODELO_NFSE_MUNICIPAL",
    "MODELO_NFSE_NACIONAL",
    "RESPOSTA_SEM_PRODUCAO",
    "exigir_escopo_de_consulta",
    "exigir_escopo_de_transmissao",
    "exigir_producao_habilitada",
    "modelo_do_codigo",
]
