"""Fontes da NFGás (modelo 76): XSD do PL 1.02 versionados byte a byte e serviços da SVRS extraídos.

O manifesto das pastas de 2026-12-15 já é conferido em `tests/test_nfag_fontes.py` (as duas pastas são comuns).
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from app.core import servicos_soap
from scripts import extrair_servicos_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent
NTS = RAIZ / "sources" / "oficiais" / "nfag-nfgas-nts-2026-12-15"
SCHEMAS = RAIZ / "src" / "notasbr" / "schemas" / "nfgas-1.00"


def _xsd_do_pacote(nome: str) -> dict[str, bytes]:
    with zipfile.ZipFile(NTS / nome) as pacote:
        return {Path(n).name: pacote.read(n) for n in pacote.namelist() if n.endswith(".xsd")}


def test_xsd_versionados_sao_os_bytes_do_pacote_1_02() -> None:
    versionados = {p.name: p.read_bytes() for p in SCHEMAS.glob("*.xsd")}

    assert (
        versionados == _xsd_do_pacote("PL_NFGas_NT2026.004-RTC_1.02.zip") and len(versionados) == 20
    )


def test_eventos_de_vinculacao_sao_os_mesmos_bytes_no_pacote_da_nt_2026_001() -> None:
    vinc = _xsd_do_pacote("PL_NFGas_1.00d_NT2026.001-RTC_VincPgto_v1.01a_Corr.zip")

    for nome in ("evVincPgto_v1.00.xsd", "evCancVincPgto_v1.00.xsd"):
        assert (SCHEMAS / nome).read_bytes() == vinc[nome]


def test_servicos_extraidos_e_svrs_para_as_27_ufs() -> None:
    from app.catalogo import validar_lote

    assert svrs.main(["--documento", "nfgas", "--check"]) == 0
    dado = json.loads(svrs.NFGAS.destino_servicos.read_text(encoding="utf-8"))
    assert sorted(dado["autorizadores"]) == ["SVRS"] and dado["uf_autorizador"] == {}
    assert len(dado["uf_autorizador_fora_da_pagina"]["ufs"]) == 27
    linhas = json.loads(svrs.NFGAS.destino_endpoints.read_text(encoding="utf-8"))
    assert len(linhas) == 27 * 2 * 4 and {linha["modelo"] for linha in linhas} == {"76"}
    validas, erros = validar_lote(linhas)
    assert erros == [] and len(validas) == 216


def test_registro_soap_da_nfgas_segue_o_moc() -> None:
    # MOC NFGas 1.00g: "Nome Serviço"/"Método" de cada serviço e o exemplo
    # <nfgasDadosMsg xmlns="http://www.portalfiscal.inf.br/NFGas/wsdl/NFGasRecepcao">.
    esperado = {
        servicos_soap.NFGAS_RECEPCAO: ("NFGasRecepcao", "NFGasRecepcao", True, "retNFGas"),
        servicos_soap.NFGAS_CONSULTA: (
            "NFGasConsulta",
            "NFGasConsultaNF",
            False,
            "retConsSitNFGas",
        ),
        servicos_soap.NFGAS_STATUS: (
            "NFGasStatusServico",
            "NFGasStatusServicoNF",
            False,
            "retConsStatServNFGas",
        ),
        servicos_soap.NFGAS_RECEPCAO_EVENTO: (
            "NFGasRecepcaoEvento",
            "NFGasRecepcaoEvento",
            False,
            "retEventoNFGas",
        ),
    }
    for servico, (nome, metodo, compactado, retorno) in esperado.items():
        assert servico.servico_ws == nome and servico.metodo == metodo
        assert servico.ns_servico == f"http://www.portalfiscal.inf.br/NFGas/wsdl/{nome}"
        assert servico.elemento_dados == "nfgasDadosMsg" and servico.compactado is compactado
        assert servico.retorno_fiscal == f"{{http://www.portalfiscal.inf.br/nfgas}}{retorno}"
        assert (RAIZ / f"src/notasbr/schemas/nfgas-1.00/{retorno}_v1.00.xsd").is_file()
        assert servico in servicos_soap.SERVICOS


def test_perfil_da_nfgas_segue_o_xsd_e_o_registro() -> None:
    from app.nfgas.perfil import PERFIL

    tipos = (SCHEMAS / "nfgasTiposBasico_v1.00.xsd").read_text(encoding="utf-8")
    # O `Id` do `infNFGas` é "NFGas" + chave (o XSD, não o "NFAG" em caixa alta da NFAg).
    assert f'pattern value="{PERFIL.prefixo_id}[0-9]{{6}}[A-Z0-9]{{12}}[0-9]{{26}}"' in tipos
    assert PERFIL.modelo == "76" and PERFIL.ns == "http://www.portalfiscal.inf.br/nfgas"
    assert (SCHEMAS / f"{PERFIL.radical.lower()}_v1.00.xsd").is_file()
    assert (
        PERFIL.recepcao is servicos_soap.NFGAS_RECEPCAO
        and PERFIL.status is servicos_soap.NFGAS_STATUS
    )
    assert PERFIL.arquivo_servicos == svrs.NFGAS.destino_servicos
