"""O que a consulta pública de municípios diz de uma cidade: por onde ela emite e o que já foi provado nela.

A regra é a de `app/nfse/atendimento.py` (planilha de adesão, vigência e registro do município), sem a configuração de
nenhuma empresa; aqui só se traduz o resultado para quem ainda não tem conta. A prova vem de
`data/nfse-comprovacao-municipal.json`: cadastro e `homologado` do registro não provam nada.
"""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal

from app.core.catalogo_erros import CodigoErro
from app.db.models.enums import AmbienteFiscal
from app.db.models.municipio import MunicipioNFSe
from app.nfse import emissao_municipal
from app.nfse.abrasf204.roteamento import ErroRotaMunicipal, conferir_mecanismo_de_credencial
from app.nfse.atendimento import (
    DATA_ADESAO,
    FONTE_ADESAO,
    Atendimento,
    conferir_registro,
    pela_adesao,
)

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "data" / "nfse-comprovacao-municipal.json"

Emissao = Literal["nacional", "municipal", "nao_atendida", "indefinida"]
_EMISSAO: Final[dict[str, Emissao]] = {
    "nacional": "nacional",
    "municipal_com_driver": "municipal",
    "municipal_sem_driver": "nao_atendida",
    "indefinida": "indefinida",
}
REGRA_POR_EMPRESA: Final = (
    "Resposta pela cidade, sem olhar a empresa: o regime dela (MEI, ou ME/EPP do Simples Nacional) pode levar a nota "
    "ao Emissor Nacional mesmo em cidade com sistema próprio. A palavra final por empresa é GET /v2/capacidades e "
    "GET /v2/preflight."
)
#: Cidade com sistema próprio em que falta um dos ambientes: o que o `motivo` acrescenta.
_FALTA_AMBIENTE: Final = (
    (AmbienteFiscal.PRODUCAO, "Em produção ainda não: só em homologação."),
    (
        AmbienteFiscal.HOMOLOGACAO,
        "Só há endereço de produção: não há como testar em homologação.",
    ),
)
_SEM_PROVA: Final = {
    "simulador": "Provado só em simulação, sem prefeitura nem autorizador de verdade.",
    None: "Nada foi provado nesta cidade.",
}


@lru_cache(maxsize=1)
def comprovacoes() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def comprovacao(codigo_ibge: str, emissao: str, padrao: str) -> dict[str, str | None]:
    """A prova da rota `emissao` (`nacional` ou `municipal`) na cidade; `padrao` é o que o simulador precisa cobrir."""
    dados = comprovacoes()
    for prova in dados["cidades"]:
        if prova["codigo_ibge"] == codigo_ibge and prova["rota"] == emissao:
            return {chave: prova[chave] for chave in ("nivel", "detalhe", "fonte", "data")}
    teste = dados["simulador"].get(padrao)
    nivel = "simulador" if teste else None
    return {"nivel": nivel, "detalhe": _SEM_PROVA[nivel], "fonte": teste, "data": None}


def _falta_credencial(registro: MunicipioNFSe) -> bool:
    """A cidade exige credencial que o motor não envia, qualquer que seja o ambiente já cadastrado."""
    try:
        conferir_mecanismo_de_credencial(
            registro, credencial_suportada=emissao_municipal.CREDENCIAL_SUPORTADA
        )
    except ErroRotaMunicipal:
        return True
    return False


def _motivo(caso: Atendimento, emissao: Emissao, registro: MunicipioNFSe | None) -> str:
    if emissao == "nacional":
        return (
            "A cidade aderiu ao Emissor Nacional: a NFS-e sai pelo sistema nacional. Em produção, o operador ainda "
            "precisa conferir esse parâmetro em fonte oficial na configuração da empresa."
        )
    if emissao == "indefinida":
        return f"{caso.base[0].upper()}{caso.base[1:]}."
    if emissao == "municipal":
        motivo = "A cidade usa o sistema da própria prefeitura, e o motor tem por onde emitir nele."
        for ambiente, aviso in _FALTA_AMBIENTE:
            try:
                conferir_registro(caso.codigo_ibge, registro, ambiente)
            except ErroRotaMunicipal:
                return f"{motivo} {aviso}"
        return motivo
    if caso.codigo is CodigoErro.MUNICIPIO_SEM_DRIVER:
        causa = "o motor não tem driver do sistema dela"
    elif registro is not None and _falta_credencial(registro):
        causa = "ela exige usuário e senha no webservice, e o motor não tem como enviá-los"
    else:
        causa = "o cadastro do sistema dela no motor está incompleto"
    return f"A cidade usa o sistema da própria prefeitura e {causa}."


def situacao(codigo_ibge: str, registro: MunicipioNFSe | None, hoje: date) -> dict[str, Any]:
    """Os campos `emissao`, `motivo`, `fonte`, `comprovacao` e `regra_por_empresa` da cidade em `hoje`."""
    caso = pela_adesao(codigo_ibge, registro, ambiente=AmbienteFiscal.HOMOLOGACAO, quando=hoje)
    if caso is not None and caso.emissao == "municipal_sem_driver":
        # Registro só com endereço de produção: `/v2/capacidades` em produção o atende, e a consulta não pode negar.
        producao = pela_adesao(codigo_ibge, registro, ambiente=AmbienteFiscal.PRODUCAO, quando=hoje)
        if producao is not None and producao.emissao == "municipal_com_driver":
            caso = producao
    emissao: Emissao = "indefinida" if caso is None else _EMISSAO[caso.emissao]
    motivo = (
        "O código do registro não está na tabela do IBGE."
        if caso is None
        else _motivo(caso, emissao, registro)
    )
    # Só a rota municipal depende do driver do registro; na nacional o emissor é um só.
    padrao = str(registro.provedor) if emissao == "municipal" and registro else emissao
    return {
        "emissao": emissao,
        "motivo": motivo,
        "fonte": {"nome": FONTE_ADESAO, "data": DATA_ADESAO.isoformat()},
        "comprovacao": comprovacao(codigo_ibge, emissao, padrao),
        "regra_por_empresa": REGRA_POR_EMPRESA,
    }


__all__ = ["REGRA_POR_EMPRESA", "Emissao", "comprovacao", "comprovacoes", "situacao"]
