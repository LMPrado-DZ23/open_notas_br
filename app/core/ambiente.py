"""Ambiente fiscal ↔ `tpAmb` do leiaute: uma fonte só.

O banco e a API guardam o ambiente por **nome** (`AmbienteFiscal`: "producao"/"homologacao"); o leiaute dos DF-e e
a tabela `webservices_sefaz` usam o **código** `tpAmb` (1 = produção, 2 = homologação — MOC 7.0 NF-e, campo
B24/`tpAmb`; MOC CT-e 4.00 e MDF-e 3.00b, mesmo domínio; NFS-e nacional, `TSTipoAmbiente` em
`tiposSimples_v1.01.xsd`, também 1 = produção e 2 = homologação). Comparar o nome com "1"/"2" foi o defeito que
mandava o evento de NF-e de produção com `tpAmb=2` ao endpoint de produção. Valor fora do domínio é erro, nunca
homologação por omissão — nos dois sentidos.

O contrato v2 tem domínio próprio (`simulacao`/`homologacao`/`producao`); a conversão dele para o ambiente fiscal
mora aqui também, para não nascer outro mapeamento local.
"""

from __future__ import annotations

from app.db.models.enums import AmbienteFiscal

_CODIGO = {AmbienteFiscal.PRODUCAO: "1", AmbienteFiscal.HOMOLOGACAO: "2"}
_AMBIENTE = {codigo: ambiente for ambiente, codigo in _CODIGO.items()}

#: `simulacao` é a SEFAZ simulada em processo: responde como homologação (`tpAmb=2`, prova sintética marcada,
#: ADR 0014) e grava o documento fiscal como homologação.
_AMBIENTE_V2 = {
    "simulacao": AmbienteFiscal.HOMOLOGACAO,
    "homologacao": AmbienteFiscal.HOMOLOGACAO,
    "producao": AmbienteFiscal.PRODUCAO,
}


def tp_amb(ambiente: AmbienteFiscal | str) -> str:
    """`tpAmb` do ambiente fiscal; `ValueError` para nome desconhecido."""
    return _CODIGO[AmbienteFiscal(ambiente)]


def ambiente_fiscal(codigo: str) -> AmbienteFiscal:
    """Inverso de `tp_amb`: código `tpAmb` ("1"/"2") → ambiente fiscal; `ValueError` para outro valor."""
    try:
        return _AMBIENTE[codigo]
    except KeyError:
        raise ValueError(f"tpAmb fora do leiaute (1 ou 2): {codigo!r}") from None


def ambiente_do_contrato_v2(nome: str) -> AmbienteFiscal:
    """Ambiente do contrato v2 → ambiente fiscal; `ValueError` para nome desconhecido."""
    try:
        return _AMBIENTE_V2[nome]
    except KeyError:
        raise ValueError(f"ambiente do contrato v2 desconhecido: {nome!r}") from None


def tp_amb_do_contrato_v2(nome: str) -> str:
    """`tpAmb` do ambiente do contrato v2 (`simulacao` responde como homologação); `ValueError` fora do domínio."""
    return tp_amb(ambiente_do_contrato_v2(nome))


__all__ = ["ambiente_do_contrato_v2", "ambiente_fiscal", "tp_amb", "tp_amb_do_contrato_v2"]
