"""cClass 9000101 ("Ajuste de Valor Negativo"), comum a NF3e, NFCom, NFAg e NFGás: IT DFe 2027.001 v1.00, p. 3.

O item é positivo, sem gIBSCBS, e a regra 365 das NTs 2027.001 o tira do `vTotDFe` desde 01/03/2027. O item de teste é de
R$ 30,00, ao lado do item do pedido de cada modelo.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.db.models.invoice import FiscalDocument
from app.rtc import tabelas
from lxml import etree
from scripts import extrair_tabelas_rtc as extrator
from sqlalchemy import select

from tests.test_aviso_total_dfe import (
    INCIDENCIA,
    VESPERA,
    _no_xsd,
    _pedido_em_tags,
    _preparar,
)
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos

RAIZ = Path(__file__).resolve().parent.parent
CENTAVOS_DO_AJUSTE = 3000
MODELOS = ("nf3e", "nfcom", "nfag", "nfgas")


def _com_ajuste(modelo: str, quando: str) -> dict[str, Any]:
    corpo = _pedido_em_tags(modelo, quando)
    if modelo == "nf3e":
        corpo["itens"].append(
            {
                "indOrigemQtd": "3",
                "cProd": "AJUSTE",
                "xProd": "AJUSTE TECNICO DE TOTALIZACAO",
                "cClass": "9000101",
                "uMed": "1",
                "qFaturada_dec": "1",
                "vItem_dec": "30",
                "vProd_cents": CENTAVOS_DO_AJUSTE,
                # O pedido da NF3e ainda não tem o indSemCST que a nota pede neste item: vai como não tributado.
                "ICMS": {"CST": "41"},
                "IBSCBS": {"CST": "410", "cClassTrib": "410999"},
            }
        )
        corpo["vNF_cents"] += CENTAVOS_DO_AJUSTE
        return corpo
    documento = corpo["documento"]
    prod = {
        "cProd": "AJUSTE",
        "xProd": "AJUSTE TECNICO DE TOTALIZACAO",
        "cClass": "9000101",
        "uMed": "4" if modelo == "nfcom" else "1",
        "vProd_cents": CENTAVOS_DO_AJUSTE,
    }
    imposto: dict[str, Any] = {"IBSCBS": {"CST": "410", "cClassTrib": "410999"}}
    if modelo == "nfcom":
        prod |= {"qFaturada_dec": "1", "vItem_cents": CENTAVOS_DO_AJUSTE}
    else:
        prod |= {"indOrigemQtd": "3", "qFaturada_dec": "1", "vItem_dec": "30"}
    if modelo != "nfag":
        imposto["indSemCST"] = "1"
    documento["det"].append({"prod": prod, "imposto": imposto})
    documento["total"]["vProd_cents"] += CENTAVOS_DO_AJUSTE
    documento["total"]["vNF_cents"] += CENTAVOS_DO_AJUSTE
    return corpo


@pytest.mark.parametrize("quando", [VESPERA, INCIDENCIA])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_o_item_de_ajuste_e_aceito_e_sai_do_total(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    corpo = _com_ajuste(modelo, quando)
    if modelo != "nf3e":
        corpo["serie"] = 1
    emitida = await cliente.post(
        f"/v1/{modelo}/emitir",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert emitida.status_code == (201 if modelo == "nf3e" else 200), emitida.text
    xml = (await sessao_db.scalar(select(FiscalDocument.xml_autorizado))).encode()
    raiz = etree.fromstring(xml)
    assert [e.text for e in raiz.iter("{*}cClass")][-1] == "9000101"

    def total(tag: str) -> Decimal:
        return Decimal(raiz.findtext(f".//{{*}}total/{{*}}{tag}"))

    por_fora = Decimal(0)
    if quando == INCIDENCIA:
        ibs, cbs = (
            Decimal(raiz.findtext(f".//{{*}}IBSCBSTot//{{*}}{t}")) for t in ("vIBS", "vCBS")
        )
        assert ibs > 0 and cbs > 0
        por_fora = ibs + cbs - 30
    assert total("vTotDFe") == total("vNF") + por_fora
    _no_xsd(xml)


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas"])
def test_a_tabela_traz_o_codigo_sem_indicador_nenhum(modelo: str) -> None:
    dados = json.loads(extrator.ARQUIVO_VERSIONADO.read_text(encoding="utf-8"))
    achado = dados["cclass"][modelo]["9000101"]
    assert achado.pop("descricao") == "Ajuste de Valor Negativo"
    assert (achado.pop("grupo"), achado.pop("tipo_servico")) == ("900", "0")
    assert not any(achado.values())
    assert tabelas.CCLASS_AJUSTE == extrator.CCLASS_AJUSTE == "9000101"


def test_o_codigo_sai_do_informe_versionado(monkeypatch) -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f}
    caminho = extrator.CCLASS_AJUSTE_IT
    sha = hashlib.sha256(caminho.read_bytes()).hexdigest()
    assert manifesto[caminho.relative_to(RAIZ).as_posix()] == sha
    assert sha == extrator.SHA256_CCLASS_AJUSTE_IT
    monkeypatch.setattr(extrator, "SHA256_CCLASS_AJUSTE_IT", "0" * 64)
    with pytest.raises(extrator.ErroExtracao, match="sha256 diferente"):
        extrator._cclass_de_ajuste({"0100101": {"descricao": "x"}})
