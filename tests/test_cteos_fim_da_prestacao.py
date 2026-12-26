"""H020a (rejeição 380): UF e município de fim da prestação no CT-e OS de transporte de valores.

Fonte: NT CT-e 2025.001 v1.14b, §14, p. 20: "UF de fim e Município de Fim da prestação devem estar preenchidos";
"Esta regra será aplicada em produção somente a partir de 05/01/2026". Em homologação a NT não dá data.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.cteos.gerador import validar_regras
from app.cteos.schemas import CTeOSIn
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from sqlalchemy import func, select

from notasbr.chave import montar_chave
from tests.cteos_comum import CHAVE_BPE, CNPJ, gtves, pedido
from tests.nfe_comum import habilitar_producao, tenant_com_escopo

ROTA = "/v1/transportes/cte-os"
FIM = {"municipio_ibge": "5300108", "municipio": "BRASILIA", "uf": "DF"}
VESPERA = "2026-01-04T23:59:59-03:00"
VIGENCIA = "2026-01-05T00:00:00-03:00"


def _valores(emissao: str, **extra: Any) -> dict[str, Any]:
    chave = montar_chave(
        c_uf="52", aamm="2601", cnpj=CNPJ, modelo="67", serie="1", numero="1", tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip
    return pedido(
        chave=chave,
        tipo_servico="7",
        modal=None,
        fim=None,
        tributos_federais=None,
        cfop="6357",
        natureza_operacao="TRANSPORTE DE VALORES",
        gtves=gtves(aamm="2512"),
        data_emissao=emissao,
        **extra,
    )


CASOS = [
    pytest.param("producao", VESPERA, False, id="producao-vespera"),
    pytest.param("producao", VIGENCIA, True, id="producao-vigencia"),
    # 02h59 UTC do dia 5 ainda é dia 4 em Brasília; 03h já é dia 5
    pytest.param("producao", "2026-01-05T02:59:59+00:00", False, id="producao-vespera-utc"),
    pytest.param("producao", "2026-01-05T03:00:00+00:00", True, id="producao-vigencia-utc"),
    pytest.param("homologacao", VESPERA, True, id="homologacao-sem-data"),
    pytest.param("homologacao", VIGENCIA, True, id="homologacao"),
]


@pytest.mark.parametrize(("ambiente", "emissao", "recusa"), CASOS)
async def test_rota_de_emissao_nos_dois_lados_da_vigencia(
    cliente, sessao_db, transporte_falso, ambiente, emissao, recusa
) -> None:
    """Tenant sem certificado: a recusa vem antes dele, e o pedido aceito para nele, sem número e sem rede."""

    async def rede(**_chamada: object) -> bytes:
        raise AssertionError("o pedido chegou ao transporte")

    transporte_falso["impl"] = rede
    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    if ambiente == "producao":
        await habilitar_producao(sessao_db, dados["tenant"]["id"], "cteos")

    corpo = {**_valores(emissao), "ambiente": ambiente}
    resposta = await cliente.post(f"{ROTA}/emitir", json=corpo, headers=cab)
    assert resposta.status_code == 422, resposta.text
    if recusa:
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert resposta.json()["detalhes"] == [
            {
                "campo": "fim",
                "regra": "NT CT-e 2025.001 v1.14b, H020a, rejeição 380",
                "esperado": "informado",
            }
        ]
    else:
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    com_fim = await cliente.post(f"{ROTA}/emitir", json={**corpo, "fim": FIM}, headers=cab)
    assert com_fim.json()["codigo"] == "CERTIFICADO_AUSENTE", com_fim.text
    for tabela in (FiscalDocument, NumeracaoIdentidade):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0


async def test_rota_de_geracao_e_homologacao_e_recusa_antes_do_certificado(
    cliente, sessao_db
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    resposta = await cliente.post(ROTA, json=_valores(VESPERA), headers=cab)
    assert resposta.status_code == 422 and "rejeição 380" in resposta.text
    com_fim = await cliente.post(ROTA, json=_valores(VESPERA) | {"fim": FIM}, headers=cab)
    assert "certificado" in com_fim.text.lower() and "380" not in com_fim.text
    assert await sessao_db.scalar(select(func.count()).select_from(NumeracaoIdentidade)) == 0


@pytest.mark.parametrize(("ambiente", "emissao", "recusa"), CASOS)
def test_gerador_repete_a_regra(ambiente, emissao, recusa) -> None:
    tp_amb = "1" if ambiente == "producao" else "2"
    dados = CTeOSIn(**_valores(emissao)).para_dominio(ambiente=tp_amb)
    if recusa:
        with pytest.raises(ValueError, match="rejeição 380"):
            validar_regras(dados)
    else:
        validar_regras(dados)
    validar_regras(CTeOSIn(**(_valores(emissao) | {"fim": FIM})).para_dominio(ambiente=tp_amb))


def test_excesso_de_bagagem_nao_exige_o_fim_da_prestacao() -> None:
    corpo = pedido(
        tipo_servico="8",
        inicio=None,
        fim=None,
        tributos_federais=None,
        modal={"nro_reg_estadual": "1" * 25},
        documentos_referenciados=[{"chave_bpe": CHAVE_BPE}],
    )
    validar_regras(CTeOSIn(**corpo).para_dominio(ambiente="1"))
