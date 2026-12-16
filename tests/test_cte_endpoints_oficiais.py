"""Endpoints de CT-e (57) e CT-e OS (67): fonte oficial da SVRS onde existe, ACBr no resto.

- UF que a página oficial identifica (MG, MS, MT, PR, SP, RS): só linhas de `data/endpoints_cte_oficial.json`;
- demais UFs: catálogo de terceiro (ACBr), com a procedência declarada;
- a consulta por chave (`CTeConsultaV4`) passa a existir para 57 e 67 em todas as UFs;
- NF-e e NFC-e não mudam (o MDF-e passou para a página oficial dele: `tests/test_mdfe_endpoints_oficiais.py`);
- a comparação ACBr x oficial fica travada aqui: cada divergência é listada e vale a oficial.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.catalogo import UFS, validar_lote
from scripts import converter_acbr_nfe as acbr
from scripts import extrair_servicos_cte_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent
UFS_OFICIAIS = {"MG", "MS", "MT", "PR", "RS", "SP"}


def _ler(caminho: Path) -> list[dict]:
    return json.loads(caminho.read_text(encoding="utf-8"))


def _chave(linha: dict) -> tuple[str, str, str, str]:
    return (linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"])


def _catalogo() -> tuple[list[dict], list[dict]]:
    return _ler(RAIZ / "data" / "endpoints_nfe_acbr.json"), _ler(svrs.DESTINO_ENDPOINTS)


class TestCatalogoCombinado:
    def test_cte_das_ufs_oficiais_so_pela_pagina_oficial(self) -> None:
        terceiro, oficial = _catalogo()
        assert not [
            linha
            for linha in terceiro
            if linha["modelo"] in {"57", "67"} and linha["uf"] in UFS_OFICIAIS
        ]
        assert {linha["uf"] for linha in oficial} == UFS_OFICIAIS
        assert {linha["fonte_url"] for linha in oficial} == {svrs.URL_PAGINA}

    def test_sem_chave_repetida_e_tudo_valido(self) -> None:
        terceiro, oficial = _catalogo()
        todas = terceiro + oficial
        assert len({_chave(linha) for linha in todas}) == len(todas)
        _, erros = validar_lote(todas)
        assert erros == []

    def test_consulta_e_demais_servicos_de_cte_nas_27_ufs(self) -> None:
        terceiro, oficial = _catalogo()
        chaves = {_chave(linha) for linha in terceiro + oficial}
        esperados = {
            "57": {"CTeRecepcaoSinc", "CTeConsultaV4", "CTeStatusServico", "CTeRecepcaoEvento"},
            "67": {"CTeRecepcaoOS", "CTeConsultaV4", "CTeStatusServico", "CTeRecepcaoEvento"},
        }
        faltando = [
            (uf, modelo, ambiente, servico)
            for uf in UFS
            for modelo, servicos in esperados.items()
            for ambiente in ("1", "2")
            for servico in servicos
            if (uf, modelo, ambiente, servico) not in chaves
        ]
        assert faltando == []

    def test_nfce_so_fica_no_acbr_onde_a_oficial_nao_cobre_e_nfe_saiu(self) -> None:
        terceiro, _ = _catalogo()
        gerado, _ = acbr.linhas_acbr()
        oficiais = acbr.chaves_com_nfe_oficial()
        assert sorted((e for e in terceiro if e["modelo"] == "65"), key=_chave) == sorted(
            (e for e in gerado if e["modelo"] == "65" and _chave(e) not in oficiais), key=_chave
        )
        # NF-e (55): as seis linhas por UF e ambiente vêm da página oficial (`tests/test_nfe_endpoints_oficiais.py`).
        assert not [e for e in terceiro if e["modelo"] == "55"]

    def test_arquivo_do_acbr_esta_em_dia(self) -> None:
        terceiro, _ = _catalogo()
        gerado, _ = acbr.linhas_acbr()
        ufs = acbr.ufs_com_cte_oficial()
        esperado = [e for e in gerado if not (e["modelo"] in {"57", "67"} and e["uf"] in ufs)]
        # MDF-e (58) sai inteiro: a página oficial dele cobre as 27 UFs.
        esperado = [e for e in esperado if e["modelo"] != "58"]
        # NF-e (55) sai inteira: a oficial cobre os cinco serviços do ACBr nas 27 UFs e nos dois ambientes.
        esperado = [e for e in esperado if e["modelo"] != "55"]
        # NFC-e (65): sai só o que a página da NFC-e cobre (7 UF); o resto continua do ACBr.
        esperado = [e for e in esperado if _chave(e) not in acbr.chaves_com_nfe_oficial()]
        assert sorted(terceiro, key=_chave) == sorted(esperado, key=_chave)
        assert acbr.sem_linhas_oficiais(gerado) == esperado


#: ACBr x página oficial, nas UFs que a página identifica: chave -> (ACBr, oficial). Vale a oficial.
DIVERGENCIAS_ESPERADAS: dict[tuple[str, str, str, str], tuple[str | None, str]] = {}


def test_divergencias_acbr_x_oficial_listadas() -> None:
    gerado, _ = acbr.linhas_acbr()
    do_acbr = {_chave(e): e["url"] for e in gerado if e["modelo"] in {"57", "67"}}
    divergencias = {
        _chave(linha): (do_acbr.get(_chave(linha)), linha["url"])
        for linha in _ler(svrs.DESTINO_ENDPOINTS)
        if do_acbr.get(_chave(linha)) != linha["url"]
    }
    assert divergencias == DIVERGENCIAS_ESPERADAS
