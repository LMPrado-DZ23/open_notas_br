"""Endpoints do MDF-e (58) pela página oficial da SVRS, no lugar das linhas de terceiro (ACBr).

- as 27 UFs saem de `data/endpoints_mdfe_oficial.json` (a página dá as URLs; o MOC MDF-e 3.00b §3.9 dá a SVRS como
  autorizador de todos os Estados) e o catálogo do ACBr não traz mais nenhuma linha de modelo 58;
- entram os serviços que o ACBr não tinha: consulta por chave, consulta de não encerrados e distribuição DF-e;
- a comparação ACBr x oficial fica travada aqui: cada divergência é listada e vale a oficial.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.catalogo import UFS, validar_lote
from app.db.models.webservice_sefaz import ServicoSefaz
from scripts import converter_acbr_nfe as acbr
from scripts import extrair_servicos_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent


def _ler(caminho: Path) -> list[dict]:
    return json.loads(caminho.read_text(encoding="utf-8"))


def _chave(linha: dict) -> tuple[str, str, str, str]:
    return (linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"])


def test_mdfe_so_pela_pagina_oficial() -> None:
    terceiro = _ler(RAIZ / "data" / "endpoints_nfe_acbr.json")
    assert not [linha for linha in terceiro if linha["modelo"] == "58"]
    assert acbr.ufs_com_mdfe_oficial() == frozenset(UFS)


def test_seis_servicos_nas_27_ufs_e_tudo_valido() -> None:
    oficial = _ler(svrs.MDFE.destino_endpoints)
    terceiro = _ler(RAIZ / "data" / "endpoints_nfe_acbr.json")
    _, erros = validar_lote(terceiro + oficial + _ler(RAIZ / "data" / "endpoints_cte_oficial.json"))
    assert erros == []
    chaves = {_chave(linha) for linha in oficial}
    servicos = {
        ServicoSefaz.MDFE_RECEPCAO_SINC,
        ServicoSefaz.MDFE_RECEPCAO_EVENTO,
        ServicoSefaz.MDFE_CONSULTA_PROTOCOLO,
        ServicoSefaz.MDFE_STATUS,
        ServicoSefaz.MDFE_CONS_NAO_ENC,
        ServicoSefaz.MDFE_DISTRIBUICAO,
    }
    faltando = [
        (uf, "58", ambiente, servico.value)
        for uf in UFS
        for ambiente in ("1", "2")
        for servico in servicos
        if (uf, "58", ambiente, servico.value) not in chaves
    ]
    assert faltando == []


def test_remocao_das_linhas_cobertas_e_por_modelo_e_uf() -> None:
    linhas = [
        {"uf": "GO", "modelo": "58", "ambiente": "1", "servico": "MDFeStatusServico"},
        {"uf": "GO", "modelo": "55", "ambiente": "1", "servico": "NFeStatusServico"},
        {"uf": "GO", "modelo": "55", "ambiente": "1", "servico": "NFeDistribuicaoDFe"},
        {"uf": "GO", "modelo": "65", "ambiente": "1", "servico": "NFeStatusServico"},
        {"uf": "MG", "modelo": "65", "ambiente": "1", "servico": "NFeStatusServico"},
        {"uf": "GO", "modelo": "57", "ambiente": "1", "servico": "CTeStatusServico"},
        {"uf": "MG", "modelo": "57", "ambiente": "1", "servico": "CTeStatusServico"},
    ]
    restantes = acbr.sem_linhas_oficiais(linhas)
    # NF-e e NFC-e saem por chave: a oficial cobre GO/55 e GO/65 (NFeStatusServico), não a distribuição nem MG/65.
    assert [(linha["uf"], linha["modelo"], linha["servico"]) for linha in restantes] == [
        ("GO", "55", "NFeDistribuicaoDFe"),
        ("MG", "65", "NFeStatusServico"),
        ("GO", "57", "CTeStatusServico"),
    ]


def test_ufs_de_arquivo_ausente_e_vazio(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(acbr, "OFICIAL_MDFE", tmp_path / "nao-existe.json")
    assert acbr.ufs_com_mdfe_oficial() == frozenset()


def _divergencias() -> dict[tuple[str, str, str, str], tuple[str | None, str]]:
    gerado, _ = acbr.linhas_acbr()
    do_acbr = {_chave(e): e["url"] for e in gerado if e["modelo"] == "58"}
    return {
        _chave(linha): (do_acbr.get(_chave(linha)), linha["url"])
        for linha in _ler(svrs.MDFE.destino_endpoints)
        if do_acbr.get(_chave(linha)) != linha["url"]
    }


def test_divergencias_acbr_x_oficial_listadas() -> None:
    """Vale a oficial. Divergem 270 linhas, de dois tipos e nenhum outro:

    - serviço que o ACBr não traz (consulta, não encerrados, distribuição): 27 UFs x 2 ambientes x 3 = 162;
    - evento e status: o ACBr grafa o diretório em minúsculas (`/ws/mdferecepcaoevento/...`), a página em
      CamelCase (`/ws/MDFeRecepcaoEvento/...`): 27 x 2 x 2 = 108. Mesmo host, mesmo arquivo `.asmx`.

    A recepção síncrona é idêntica nas duas fontes.
    """
    divergencias = _divergencias()
    ausentes = {chave for chave, (terceiro, _) in divergencias.items() if terceiro is None}
    so_caixa = {
        chave
        for chave, (terceiro, oficial) in divergencias.items()
        if terceiro is not None and terceiro.lower() == oficial.lower()
    }
    assert ausentes | so_caixa == set(divergencias)
    assert {chave[3] for chave in ausentes} == {
        "MDFeConsulta",
        "MDFeConsNaoEnc",
        "MDFeDistribuicaoDFe",
    }
    assert {chave[3] for chave in so_caixa} == {"MDFeRecepcaoEvento", "MDFeStatusServico"}
    assert len(ausentes) == 27 * 2 * 3
    assert len(so_caixa) == 27 * 2 * 2
    assert len(divergencias) == 270
