"""O pacote de leiaute declarado no contrato v2 é o mesmo cujos schemas validam a NF-e.

`/v2/version` e `/v2/capacidades` declaram o pacote; a validação usa os XSD de `src/notasbr/schemas/nfe-4.00/`. O valor
sai de uma constante só (`app.nfe.validacao.PACOTE_LEIAUTE`) e este teste a confere contra os bytes: o ZIP oficial
registrado em `sources/manifest.yaml` com a pasta raiz daquele pacote tem de trazer o `leiauteNFe_v4.00.xsd` idêntico ao
instalado. Trocar o XSD sem trocar a constante (ou o contrário) quebra aqui.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import yaml
from app.api.v2.documentos import LEIAUTE_NFE
from app.core.schemas import raiz_schemas
from app.nfe import validacao

RAIZ = Path(__file__).resolve().parents[1]


def _zip_do_pacote(pacote: str) -> Path:
    fontes = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))[
        "fontes"
    ]
    candidatos = [
        RAIZ / fonte["arquivo"]
        for fonte in fontes
        if str(fonte.get("versao_declarada", "")).startswith(f"{pacote}_v")
    ]
    assert len(candidatos) == 1, f"esperado um ZIP registrado do {pacote}, achei {candidatos}"
    return candidatos[0]


def test_xsd_instalado_e_o_do_pacote_declarado() -> None:
    caminho = _zip_do_pacote(validacao.PACOTE_LEIAUTE)
    with zipfile.ZipFile(caminho) as pacote:
        nomes = [n for n in pacote.namelist() if n.endswith("/NFe/leiauteNFe_v4.00.xsd")]
        assert len(nomes) == 1
        assert nomes[0].startswith(f"{validacao.PACOTE_LEIAUTE}_v")
        oficial = hashlib.sha256(pacote.read(nomes[0])).hexdigest()
    instalado = raiz_schemas() / f"nfe-{validacao.VERSAO_LEIAUTE}" / "leiauteNFe_v4.00.xsd"
    assert hashlib.sha256(instalado.read_bytes()).hexdigest() == oficial


def test_contrato_usa_a_constante_da_validacao() -> None:
    assert LEIAUTE_NFE == {"versao": validacao.VERSAO_LEIAUTE, "pacote": validacao.PACOTE_LEIAUTE}


async def test_version_declara_o_pacote_que_valida(cliente) -> None:
    corpo = (await cliente.get("/v2/version")).json()
    esperado = {"versao": validacao.VERSAO_LEIAUTE, "pacote": validacao.PACOTE_LEIAUTE}
    assert {"modelo": "nfe", **esperado} in corpo["leiautes"]
    assert {"modelo": "nfce", **esperado} in corpo["leiautes"]
