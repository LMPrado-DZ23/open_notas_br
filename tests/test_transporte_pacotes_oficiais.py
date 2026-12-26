"""CT-e e MDF-e: a pasta de XSD é o pacote oficial declarado, byte a byte (ONB-091)."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
import yaml
from app.contrato_v2.modelos import LEIAUTE_CTE, LEIAUTE_MDFE
from app.core.schemas import raiz_schemas

RAIZ = Path(__file__).resolve().parents[1]
CTE = "sources/oficiais/cte-nts-2026-12-15/PL_CTe_400_NT2026.005-RTC-SN_1.01.zip"
MDFE = "sources/oficiais/insumos-2026-12-03/mdfe/esquemas/PL-MDFe-300b-NT012025-1.04.zip"


@pytest.mark.parametrize(
    ("pacote", "pasta", "arquivos"), [(CTE, "cte-4.00", 50), (MDFE, "mdfe-3.00", 41)]
)
def test_onb_091_xsd_de_transporte_sao_o_zip_oficial_byte_a_byte(pacote, pasta, arquivos) -> None:
    fontes = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))["fontes"]
    registrado = next(f["sha256"] for f in fontes if f.get("arquivo") == pacote)
    assert hashlib.sha256((RAIZ / pacote).read_bytes()).hexdigest() == registrado
    with zipfile.ZipFile(RAIZ / pacote) as zip_oficial:
        oficiais = {
            nome.rsplit("/", 1)[-1]: zip_oficial.read(nome)
            for nome in zip_oficial.namelist()
            if nome.endswith(".xsd")
        }
    instalados = {
        arquivo.name: arquivo.read_bytes() for arquivo in (raiz_schemas() / pasta).glob("*.xsd")
    }
    assert len(oficiais) == arquivos
    assert sorted(instalados) == sorted(oficiais)
    assert [nome for nome in oficiais if instalados[nome] != oficiais[nome]] == []


def test_onb_091_leiaute_declarado_e_o_do_pacote_instalado() -> None:
    assert LEIAUTE_CTE == {"versao": "4.00", "pacote": "PL_CTe_400 NT 2026.005 RTC SN 1.01"}
    assert LEIAUTE_MDFE == {"versao": "3.00", "pacote": "PL_MDFe_300b NT 2025.001 1.04"}
