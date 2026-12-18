"""Nomes no contrato e chave de acesso do núcleo dos DF-e de serviços.

Classe de mesmo nome em dois módulos faz o FastAPI trocar o nome das duas no OpenAPI, e o cliente gerado do contrato
já publicado quebra: as da NFCom, da NFAg, da NFGás, da DC-e e do núcleo têm nome próprio.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.dfe_servicos import ErroLeiaute
from app.dfe_servicos.leiaute import Identificacao, montar_chave

from notasbr.chave import chave_valida
from tests.dfe_servicos_comum import DOCUMENTOS, IDS

#: Esquemas publicados antes da NFCom, com nome que os pacotes dos três documentos também usariam.
PUBLICADOS = {
    "CbsIn",
    "CofinsIn",
    "EnderecoIn",
    "IbsMunIn",
    "IbsUfIn",
    "Icms00In",
    "Icms20In",
    "Icms60In",
    "Icms90In",
    "PagamentoIn",
    "PisIn",
}


def test_esquemas_publicados_mantem_o_nome(app_teste) -> None:
    nomes = set(app_teste.openapi()["components"]["schemas"])
    pacotes = ("nfcom__", "nfag__", "nfgas__", "dfe_servicos__", "dce__")
    assert [n for n in nomes if any(p in n for p in pacotes)] == []
    assert nomes >= PUBLICADOS


@pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)
def test_chave_recusa_campo_fora_da_largura(doc) -> None:
    """MOC, Visão Geral, §2.1.3: número com mais de nove posições não vira chave de outro tamanho."""

    def montar(numero: int) -> str:
        emissao = datetime.fromisoformat("2026-12-15T10:00:00-03:00")
        return montar_chave(
            doc.perfil,
            cuf="43",
            dh_emissao=emissao,
            cnpj="12ABC34501DE35",
            identificacao=Identificacao(
                serie=1, numero=numero, cnf="1234567", ambiente="2", dh_emissao=emissao
            ),
        )

    assert chave_valida(montar(999_999_999))
    with pytest.raises(ErroLeiaute, match="fora da largura"):
        montar(1_000_000_000)
