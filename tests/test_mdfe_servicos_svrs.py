"""Página oficial "Serviços" do Portal SVRS do MDF-e: hash da fonte, extração estrita e dado gerado.

O extrator é o mesmo do CT-e (`scripts.extrair_servicos_svrs`); aqui se prova o que a configuração do MDF-e muda:
versão por serviço (a distribuição DF-e é 1.00), autorizador único sem UF na página e as 27 UFs vindas do MOC
MDF-e 3.00b §3.9, gravadas separadas e com a fonte.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from scripts import extrair_servicos_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent
MDFE = svrs.MDFE


def _dado() -> dict:
    return json.loads(MDFE.destino_servicos.read_text(encoding="utf-8"))


class TestFonte:
    def test_bytes_conferem_com_o_manifesto(self) -> None:
        manifesto = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        entrada = next(f for f in manifesto["fontes"] if f["id"] == "F-SVRS-MDFE-SERVICOS")
        dados = (RAIZ / entrada["arquivo"]).read_bytes()
        assert len(dados) == entrada["bytes"] == 33972
        assert hashlib.sha256(dados).hexdigest() == entrada["sha256"] == MDFE.sha256
        assert entrada["url_pagina"] == MDFE.url_pagina
        assert entrada["arquivo"] == MDFE.arquivo_origem

    def test_arquivo_nao_sofre_conversao_de_fim_de_linha(self) -> None:
        atributos = (RAIZ / ".gitattributes").read_text(encoding="utf-8")
        assert "sources/oficiais/svrs-mdfe-2026-12-10/*.html -text" in atributos
        assert "data/mdfe_servicos_svrs.json -text" in atributos
        assert "data/endpoints_mdfe_oficial.json -text" in atributos
        assert b"\r\n" in MDFE.origem.read_bytes(), "a página foi baixada com CRLF"

    def test_hash_divergente_aborta(self, tmp_path) -> None:
        falsa = tmp_path / "pagina.html"
        falsa.write_bytes(b"<html/>")
        with pytest.raises(svrs.ErroExtracao, match="sha256"):
            svrs.ler_origem(falsa, MDFE.sha256)


class TestGerado:
    def test_json_em_disco_e_o_extraido(self) -> None:
        assert svrs.main(["--documento", "mdfe", "--check"]) == 0

    def test_check_sem_documento_confere_cte_e_mdfe(self, capsys) -> None:
        assert svrs.main(["--check"]) == 0
        saida = capsys.readouterr().out
        assert "CT-e conferem" in saida and "MDF-e conferem" in saida

    def test_autorizador_unico_com_os_seis_servicos_nos_dois_ambientes(self) -> None:
        dado = _dado()
        assert list(dado["autorizadores"]) == ["SVRS"]
        svrs_ = dado["autorizadores"]["SVRS"]
        assert svrs_["nome"] == "SEFAZ Virtual Rio Grande do Sul"
        assert svrs_["ufs"] == []
        hosts = {
            "1": "https://mdfe.svrs.rs.gov.br/ws/",
            "2": "https://mdfe-homologacao.svrs.rs.gov.br/ws/",
        }
        for ambiente, corpo in svrs_["ambientes"].items():
            assert corpo["qrcode"] == "https://dfe-portal.svrs.rs.gov.br/mdfe/qrCode"
            assert set(corpo["servicos"]) == set(MDFE.servicos)
            for servico, url in corpo["servicos"].items():
                assert url == f"{hosts[ambiente]}{servico}/{servico}.asmx"

    def test_pagina_nao_nomeia_uf_e_as_27_vem_do_moc(self) -> None:
        dado = _dado()
        assert dado["uf_autorizador"] == {}
        fora = dado["uf_autorizador_fora_da_pagina"]
        assert "§3.9" in fora["fonte"]
        assert set(fora["ufs"]) == svrs.UFS
        assert set(fora["ufs"].values()) == {"SVRS"}

    def test_sem_anomalia_de_rotulo(self) -> None:
        assert _dado()["anomalias"] == []

    def test_linhas_de_catalogo(self) -> None:
        linhas = json.loads(MDFE.destino_endpoints.read_text(encoding="utf-8"))
        assert {linha["fonte_url"] for linha in linhas} == {MDFE.url_pagina}
        assert {linha["modelo"] for linha in linhas} == {"58"}
        assert {linha["autorizador"] for linha in linhas} == {"SVRS"}
        # 27 UFs x 2 ambientes x 6 serviços
        assert len(linhas) == 27 * 2 * 6
        assert {linha["servico"] for linha in linhas} == {
            "MDFeRecepcaoSinc",
            "MDFeRecepcaoEvento",
            "MDFeConsulta",
            "MDFeStatusServico",
            "MDFeConsNaoEnc",
            "MDFeDistribuicaoDFe",
        }


def _pagina(*linhas: str, caption: str = "SEFAZ Virtual Teste (SVRS) - Produção") -> bytes:
    corpo = "".join(linhas)
    return (
        '<html><body><div class="artigo__texto">'
        f"<table><caption><strong>{caption}</strong></caption><tbody>"
        "<tr><th></th><th>Serviço</th><th>Versão</th><th>URL</th><th></th></tr>"
        f"{corpo}</tbody></table></div></body></html>"
    ).encode()


def _linha(rotulo: str, versao: str, url: str) -> str:
    return f"<tr><td>\n</td><td>{rotulo} </td><td>{versao} </td><td>{url}</td></tr>"


QR = _linha("QR Code", "     ", "https://qr.exemplo/mdfe/qrCode")
DIST = _linha(
    "MDFeDistribuicaoDFe", "1.00", "https://a/ws/MDFeDistribuicaoDFe/MDFeDistribuicaoDFe.asmx"
)


def _dois_ambientes(*linhas: str, sigla: str = "SVRS") -> bytes:
    partes = []
    for amb in ("Produção", "Homologação"):
        pagina = _pagina(*linhas, caption=f"SEFAZ Virtual Teste ({sigla}) - {amb}")
        partes.append(pagina.split(b"<body>")[1].split(b"</body>")[0])
    return b"<html><body>" + b"".join(partes) + b"</body></html>"


class TestFalhaFechada:
    def test_servico_desconhecido_na_url_aborta_citando_caption_e_url(self) -> None:
        estranha = _linha("MDFeConsulta", "3.00", "https://a/ws/MDFeOutro/MDFeOutro.asmx")
        with pytest.raises(svrs.ErroExtracao) as erro:
            svrs.extrair_de_bytes(_pagina(QR, estranha), MDFE)
        mensagem = str(erro.value)
        assert "SEFAZ Virtual Teste (SVRS) - Produção" in mensagem
        assert "https://a/ws/MDFeOutro/MDFeOutro.asmx" in mensagem

    def test_argumentos_tem_uma_assinatura_so_e_documento_sempre_existe(self) -> None:
        import inspect

        assert "com_documento" not in inspect.signature(svrs.argumentos).parameters
        assert svrs.argumentos(["--check"]).documento is None
        assert svrs.argumentos(["--check", "--documento", "mdfe"]).documento == "mdfe"
        with pytest.raises(SystemExit):
            svrs.argumentos(["--check", "--documento", "mdfe"], escolhas=("cte",))


class TestConfiguracaoDoMDFe:
    def test_versao_e_conferida_por_servico(self) -> None:
        errada = _linha("MDFeDistribuicaoDFe", "3.00", "https://a/MDFeDistribuicaoDFe.asmx")
        with pytest.raises(svrs.ErroExtracao, match=r"esperado 1\.00"):
            svrs.extrair_de_bytes(_pagina(QR, errada), MDFE)

    def test_servico_do_cte_e_desconhecido_na_pagina_do_mdfe(self) -> None:
        cte = _linha("CTeStatusServicoV4", "4.00", "https://a/CTeStatusServicoV4")
        with pytest.raises(svrs.ErroExtracao, match="desconhecido"):
            svrs.extrair_de_bytes(_pagina(QR, cte), MDFE)

    def test_autorizador_da_fonte_externa_precisa_estar_na_pagina(self) -> None:
        with pytest.raises(svrs.ErroExtracao, match="não está na página"):
            svrs.extrair_de_bytes(_dois_ambientes(QR, DIST, sigla="SVAN"), MDFE)

    def test_uf_invalida_na_fonte_externa_aborta(self) -> None:
        portal = replace(MDFE, ufs_fora_da_pagina={"SVRS": ("XX",)})
        with pytest.raises(svrs.ErroExtracao, match="inválida"):
            svrs.extrair_de_bytes(_dois_ambientes(QR, DIST), portal)

    def test_uf_ligada_a_dois_autorizadores_entre_pagina_e_fonte_externa_aborta(self) -> None:
        pagina = _dois_ambientes(QR, DIST, sigla="RS/SVRS")
        portal = replace(MDFE, ufs_fora_da_pagina={"SVRS": ("RS",)})
        # Mesmo autorizador: a página e a fonte externa concordam, não há conflito.
        assert svrs.extrair_de_bytes(pagina, portal)["uf_autorizador_fora_da_pagina"]["ufs"] == {
            "RS": "SVRS"
        }
        outra = _dois_ambientes(QR, DIST, sigla="RS")
        partes = outra.split(b"<body>")[1].split(b"</body>")[0]
        ambas = _dois_ambientes(QR, DIST).replace(b"</body>", partes + b"</body>")
        conflito = replace(MDFE, ufs_fora_da_pagina={"SVRS": ("RS",)})
        with pytest.raises(svrs.ErroExtracao, match="dois autorizadores"):
            svrs.extrair_de_bytes(ambas, conflito)

    def test_uf_em_dois_autorizadores_da_fonte_externa_aborta(self) -> None:
        outra = _dois_ambientes(QR, DIST, sigla="SVAN")
        partes = outra.split(b"<body>")[1].split(b"</body>")[0]
        ambas = _dois_ambientes(QR, DIST).replace(b"</body>", partes + b"</body>")
        portal = replace(MDFE, ufs_fora_da_pagina={"SVRS": ("GO",), "SVAN": ("GO",)})
        with pytest.raises(svrs.ErroExtracao, match="dois autorizadores"):
            svrs.extrair_de_bytes(ambas, portal)

    def test_catalogo_cobre_as_ufs_da_pagina_e_da_fonte_externa(self) -> None:
        portal = replace(MDFE, ufs_fora_da_pagina={"SVRS": ("GO",)})
        dado = svrs.extrair_de_bytes(_dois_ambientes(QR, DIST, sigla="RS/SVRS"), portal)
        linhas = svrs.linhas_catalogo(dado, portal)
        assert {(linha["uf"], linha["ambiente"]) for linha in linhas} == {
            ("GO", "1"),
            ("GO", "2"),
            ("RS", "1"),
            ("RS", "2"),
        }


class TestCheck:
    def test_check_reprova_arquivo_divergente_e_apply_grava(self, tmp_path, capsys) -> None:
        esperado = {tmp_path / "s.json": b"{}\n", tmp_path / "e.json": b"[]\n"}
        assert svrs.conferir_ou_gravar(esperado, raiz=tmp_path, documento="MDF-e", checar=True) == 1
        assert "FALHOU" in capsys.readouterr().out
        assert (
            svrs.conferir_ou_gravar(esperado, raiz=tmp_path, documento="MDF-e", checar=False) == 0
        )
        assert svrs.conferir_ou_gravar(esperado, raiz=tmp_path, documento="MDF-e", checar=True) == 0

    def test_main_aplica_por_documento(self, tmp_path, monkeypatch) -> None:
        portal = replace(
            MDFE,
            destino_servicos=tmp_path / "data" / "s.json",
            destino_endpoints=tmp_path / "data" / "e.json",
        )
        (tmp_path / "data").mkdir()
        (tmp_path / "sources").mkdir()
        origem = tmp_path / MDFE.arquivo_origem
        origem.parent.mkdir(parents=True)
        origem.write_bytes(MDFE.origem.read_bytes())
        monkeypatch.setitem(svrs.PORTAIS, "mdfe", portal)
        monkeypatch.setattr(svrs, "RAIZ", tmp_path)
        assert svrs.main(["--documento", "mdfe", "--apply"]) == 0
        assert svrs.main(["--documento", "mdfe", "--check"]) == 0
        assert (tmp_path / "data" / "e.json").read_bytes() == MDFE.destino_endpoints.read_bytes()
