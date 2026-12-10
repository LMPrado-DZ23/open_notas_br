"""Endpoints do CT-e OS (modelo 67) no catálogo `webservices_sefaz`.

Mesmo mecanismo e mesma procedência dos endpoints de CT-e 57: `scripts/converter_acbr_nfe.py` lê o
`data/fontes/ACBrCTeServicos.ini` (fonte de terceiro, declarada em `fonte_url`) e grava
`data/endpoints_nfe_acbr.json`; `app.catalogo` valida e importa. Nenhuma URL é escrita à mão.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.catalogo import (
    aplicar_endpoints_sefaz,
    planejar_endpoints_sefaz,
    validar_linha,
    validar_lote,
)
from scripts.converter_acbr_nfe import FONTE_CTE

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO = RAIZ / "data" / "endpoints_nfe_acbr.json"
#: UFs que a página oficial da SVRS identifica vêm deste arquivo; as demais, do catálogo de terceiro.
ARQUIVO_OFICIAL = RAIZ / "data" / "endpoints_cte_oficial.json"
FONTE_OFICIAL = "https://dfe-portal.svrs.rs.gov.br/cte/Servicos"


def _todas() -> list[dict]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8")) + json.loads(
        ARQUIVO_OFICIAL.read_text(encoding="utf-8")
    )


def linhas_67() -> list[dict]:
    return [linha for linha in _todas() if linha["modelo"] == "67"]


class TestCatalogo:
    def test_catalogo_aceita_modelo_67(self) -> None:
        linha = validar_linha(
            {
                "uf": "GO",
                "modelo": "67",
                "ambiente": "2",
                "servico": "CTeRecepcaoOS",
                "url": "https://exemplo.invalido/CTeRecepcaoOSV4",
                "versao_soap": "1.2",
                "fonte_url": FONTE_CTE,
            },
            linha=1,
        )
        assert linha.modelo == "67"

    def test_arquivo_tem_recepcao_os_para_as_27_ufs_nos_dois_ambientes(self) -> None:
        recepcao = [linha for linha in linhas_67() if linha["servico"] == "CTeRecepcaoOS"]
        assert {(linha["uf"], linha["ambiente"]) for linha in recepcao} == {
            (uf, ambiente) for uf in {linha["uf"] for linha in recepcao} for ambiente in ("1", "2")
        }
        assert len({linha["uf"] for linha in recepcao}) == 27

    def test_toda_linha_67_declara_a_procedencia_e_e_da_versao_4(self) -> None:
        linhas = linhas_67()
        assert linhas, "nenhuma linha de modelo 67 no catálogo"
        for linha in linhas:
            assert linha["fonte_url"] in {FONTE_CTE, FONTE_OFICIAL}
            assert linha["url"].startswith("https://")
            assert "?" not in linha["url"], "URL de WSDL não é endpoint"
        for linha in linhas:
            if linha["servico"] == "CTeRecepcaoOS":
                assert "recepcaoosv4" in linha["url"].lower(), linha
        _, erros = validar_lote(linhas)
        assert erros == []

    def test_status_e_evento_do_67_sao_os_mesmos_hosts_do_57(self) -> None:
        todas = _todas()
        por_chave = {(e["uf"], e["modelo"], e["ambiente"], e["servico"]): e["url"] for e in todas}
        compartilhados = [e for e in linhas_67() if e["servico"] != "CTeRecepcaoOS"]
        assert {e["servico"] for e in compartilhados} == {
            "CTeStatusServico",
            "CTeRecepcaoEvento",
            "CTeConsultaV4",
        }
        for linha in compartilhados:
            chave_57 = (linha["uf"], "57", linha["ambiente"], linha["servico"])
            assert por_chave[chave_57] == linha["url"]


class TestBanco:
    async def test_linhas_67_entram_na_tabela(self, sessao_db) -> None:
        """Exige o CHECK `ck_webservices_sefaz_modelo` ampliado (migration 0035)."""
        validas, erros = validar_lote(linhas_67())
        assert erros == []
        assert validas, "o catálogo precisa trazer linhas de modelo 67"
        plano = await planejar_endpoints_sefaz(sessao_db, validas)
        await aplicar_endpoints_sefaz(sessao_db, plano, dry_run=False)
        await sessao_db.commit()

        de_novo = await planejar_endpoints_sefaz(sessao_db, validas)
        assert len(de_novo.inserir) == 0
        assert len(de_novo.inalterado) == len(validas)


@pytest.fixture
async def catalogo_67_go(sessao_db) -> dict:
    """Importa do catálogo versionado só a recepção do CT-e OS de GO em homologação."""
    alvo = [
        linha
        for linha in linhas_67()
        if linha["uf"] == "GO" and linha["ambiente"] == "2" and linha["servico"] == "CTeRecepcaoOS"
    ]
    validas, _ = validar_lote(alvo)
    await aplicar_endpoints_sefaz(
        sessao_db, await planejar_endpoints_sefaz(sessao_db, validas), dry_run=False
    )
    await sessao_db.commit()
    return alvo[0]


class TestEmissaoPelaTabela:
    """`/cte-os/emitir` resolve a URL na tabela oficial, sem substituir a consulta."""

    async def test_uf_com_endpoint_transmite_para_a_url_do_catalogo(
        self, cliente, tenant_pronto, transporte_falso, catalogo_67_go
    ) -> None:
        from tests.cteos_comum import pedido, ret_cteos

        urls: list[str] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            urls.append(url)
            return ret_cteos()

        transporte_falso["impl"] = impl
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        assert urls == [catalogo_67_go["url"]]

    async def test_uf_sem_endpoint_responde_501_estavel(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        from tests.cteos_comum import pedido, ret_cteos

        # Só SP no catálogo: o pedido é de GO e não pode cair em endpoint de outra UF.
        alvo = [
            linha
            for linha in linhas_67()
            if linha["uf"] == "SP" and linha["servico"] == "CTeRecepcaoOS"
        ]
        validas, _ = validar_lote(alvo)
        await aplicar_endpoints_sefaz(
            sessao_db, await planejar_endpoints_sefaz(sessao_db, validas), dry_run=False
        )
        await sessao_db.commit()

        chamadas: list[str] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append(url)
            return ret_cteos()

        transporte_falso["impl"] = impl
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "GO" in resposta.json()["detail"]
        assert chamadas == []
