"""O `Id` fora do padrão num XML enviado é 422 em toda representação, nunca erro interno."""

from __future__ import annotations

import contextlib

import pytest
from app.danfe.base import ErroRepresentacao, obter
from app.danfe.comum import TAMANHO_DA_CHAVE, simbolos_code128_chave
from lxml import etree

from tests.impressos_comum import VARIANTES, XML_POR_REPRESENTACAO

CASOS = [*XML_POR_REPRESENTACAO.items(), *VARIANTES.items()]
SUFIXOS = ["a\nb", "x" * 5000, "A" * 5000, "1" * (TAMANHO_DA_CHAVE + 1)]
#: As representações que imprimem o código de barras da chave: nelas o `Id` ruim é sempre recusado.
COM_CODIGO_DE_BARRAS = {"danfe", "danfe_simplificado", "dacte", "dacte_os", "damdfe", "dace"}


def _com_id(xml: bytes, sufixo: str) -> bytes:
    raiz = etree.fromstring(xml)
    for elemento in raiz.iter("*"):
        identificador = elemento.get("Id") or ""
        # O `Id` dos documentos é a sigla e a chave de 44 posições (a NFS-e tem 50 e não usa este código de barras).
        if len(identificador) > TAMANHO_DA_CHAVE:
            elemento.set("Id", identificador[:-TAMANHO_DA_CHAVE] + sufixo)
    return etree.tostring(raiz)


@pytest.mark.parametrize("sufixo", SUFIXOS, ids=["quebra", "minusculas", "longa", "uma-a-mais"])
@pytest.mark.parametrize(("tipo", "fabrica"), CASOS, ids=[f"{t[0]}-{t[1]}" for t, _ in CASOS])
def test_id_fora_do_padrao_nunca_e_erro_interno(tipo, fabrica, sufixo) -> None:
    representacao = obter(*tipo)
    xml = _com_id(fabrica(), sufixo)
    if tipo[1] in COM_CODIGO_DE_BARRAS:
        with pytest.raises(ErroRepresentacao):
            representacao.gerar(xml)
        return
    with contextlib.suppress(ErroRepresentacao):
        assert representacao.gerar(xml).startswith(b"%PDF")


@pytest.mark.parametrize("chave", ["", "a" * 44, "1" * (TAMANHO_DA_CHAVE + 1)])
def test_codigo_de_barras_recusa_com_erro_de_representacao(chave) -> None:
    with pytest.raises(ErroRepresentacao, match="Id"):
        simbolos_code128_chave(chave)


@pytest.fixture
async def chave_api(cliente) -> dict[str, str]:
    resposta = await cliente.post("/v1/tenants", json={"slug": "chave-ruim", "nome": "Chave LTDA"})
    return {"X-API-Key": resposta.json()["api_key"]}


@pytest.mark.parametrize("formato", ["danfe", "danfe_simplificado", "dacte", "damdfe", "dace"])
async def test_rota_de_representacao_responde_422(cliente, chave_api, formato) -> None:
    fabrica = next(f for (_, nome), f in CASOS if nome == formato)
    resposta = await cliente.post(
        f"/v1/representacoes?formato={formato}",
        files={"arquivo": ("nota.xml", _com_id(fabrica(), "a\nb"), "application/xml")},
        headers=chave_api,
    )
    assert resposta.status_code == 422, resposta.text[:300]
    assert "Id" in resposta.text
