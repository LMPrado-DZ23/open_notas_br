"""Página oficial "Serviços" do Portal SVRS do CT-e: hash da fonte, extração estrita e anomalias.

A fonte é DADO: o teste prova que o arquivo versionado é o baixado (sha256 do manifesto), que o JSON gerado é
o que o extrator produz hoje (`--check`), e que o extrator aborta em vez de "consertar" linha fora do formato.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml
from scripts import extrair_servicos_cte_svrs as extrator

RAIZ = Path(__file__).resolve().parent.parent


def _dado() -> dict:
    return json.loads(extrator.DESTINO_SERVICOS.read_text(encoding="utf-8"))


class TestFonte:
    def test_bytes_conferem_com_o_manifesto(self) -> None:
        manifesto = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        entrada = next(f for f in manifesto["fontes"] if f["id"] == "F-SVRS-CTE-SERVICOS")
        dados = (RAIZ / entrada["arquivo"]).read_bytes()
        assert len(dados) == entrada["bytes"] == 70369
        assert hashlib.sha256(dados).hexdigest() == entrada["sha256"] == extrator.SHA256_ORIGEM
        assert entrada["url_pagina"] == extrator.URL_PAGINA

    def test_arquivo_nao_sofre_conversao_de_fim_de_linha(self) -> None:
        atributos = (RAIZ / ".gitattributes").read_text(encoding="utf-8")
        assert "sources/oficiais/svrs-cte-2026-12-10/*.html -text" in atributos
        assert b"\r\n" in extrator.ORIGEM.read_bytes(), "a página foi baixada com CRLF"

    def test_hash_divergente_aborta(self, tmp_path, monkeypatch) -> None:
        falsa = tmp_path / "pagina.html"
        falsa.write_bytes(b"<html/>")
        monkeypatch.setattr(extrator, "ORIGEM", falsa)
        with pytest.raises(extrator.ErroExtracao, match="sha256"):
            extrator.ler_origem()


class TestGerado:
    def test_json_em_disco_e_o_extraido(self) -> None:
        assert extrator.main(["--check"]) == 0

    def test_seis_autorizadores_nos_dois_ambientes(self) -> None:
        dado = _dado()
        assert set(dado["autorizadores"]) == {"MG", "MS", "MT", "PR", "SVSP", "SVRS"}
        for sigla, registro in dado["autorizadores"].items():
            assert set(registro["ambientes"]) == {"1", "2"}, sigla
            for ambiente, corpo in registro["ambientes"].items():
                assert corpo["qrcode"].startswith("http"), (sigla, ambiente)
                assert set(corpo["servicos"]) == set(extrator.SERVICOS), (sigla, ambiente)

    def test_uf_autorizador_so_o_que_a_pagina_afirma(self) -> None:
        assert _dado()["uf_autorizador"] == {
            "MG": "MG",
            "MS": "MS",
            "MT": "MT",
            "PR": "PR",
            "RS": "SVRS",
            "SP": "SVSP",
        }

    def test_anomalia_de_rotulo_no_bloco_mg_producao(self) -> None:
        """Linha rotulada CTeStatusServicoV4 com URL de CTeConsultaV4: registrada, e vale a URL."""
        dado = _dado()
        assert dado["anomalias"] == [
            {
                "autorizador": "MG",
                "ambiente": "1",
                "rotulo": "CTeStatusServicoV4",
                "url": "https://cte.fazenda.mg.gov.br/cte/services/CTeConsultaV4",
                "servico_pela_url": "CTeConsultaV4",
            }
        ]
        mg = dado["autorizadores"]["MG"]["ambientes"]["1"]["servicos"]
        assert mg["CTeConsultaV4"].endswith("/CTeConsultaV4")
        assert mg["CTeStatusServicoV4"].endswith("/CTeStatusServicoV4")

    def test_cada_url_bate_com_o_servico_do_caminho(self) -> None:
        for registro in _dado()["autorizadores"].values():
            for corpo in registro["ambientes"].values():
                for servico, url in corpo["servicos"].items():
                    assert extrator.servico_da_url(url) == servico

    def test_linhas_de_catalogo_sao_da_fonte_oficial(self) -> None:
        linhas = json.loads(extrator.DESTINO_ENDPOINTS.read_text(encoding="utf-8"))
        assert {linha["fonte_url"] for linha in linhas} == {extrator.URL_PAGINA}
        assert {linha["modelo"] for linha in linhas} == {"57", "67"}
        # 6 UFs x 2 ambientes x (recepção 57 + recepção do simplificado 57 + recepção 67 + 3 compartilhados x 2
        # modelos) = 108
        assert len(linhas) == 6 * 2 * (1 + 1 + 1 + 3 * 2)
        servicos = {(linha["modelo"], linha["servico"]) for linha in linhas}
        assert ("57", "CTeConsultaV4") in servicos and ("67", "CTeConsultaV4") in servicos


def _pagina(*linhas: str, caption: str = "SEFAZ Teste (MG) - Produção") -> bytes:
    corpo = "".join(linhas)
    return (
        '<html><body><div class="artigo__texto">'
        f"<table><caption><strong>{caption}</strong></caption><tbody>"
        "<tr><th></th><th>Serviço</th><th>Versão</th><th>URL</th></tr>"
        f"{corpo}</tbody></table></div></body></html>"
    ).encode()


def _linha(rotulo: str, versao: str, url: str, primeira: str = "") -> str:
    return f"<tr><td>{primeira}</td><td>{rotulo} </td><td>{versao} </td><td>{url}</td></tr>"


QR = _linha("QR Code", "", "https://qr.exemplo/cte")
STATUS = _linha("CTeStatusServicoV4", "4.00", "https://ws.exemplo/CTeStatusServicoV4")


class TestFormatoEstrito:
    @pytest.mark.parametrize(
        ("pagina", "mensagem"),
        [
            (b"<html><body><p>nada</p></body></html>", "nenhuma tabela"),
            (_pagina(QR, caption="Sem formato"), "caption fora do formato"),
            (_pagina(QR, caption="SEFAZ Teste (MG) - Ensaio"), "caption fora do formato"),
            (_pagina(QR, "<tr><td></td><td>X</td><td>4.00</td></tr>"), "3 célula"),
            (
                _pagina(QR, _linha("CTeStatusServicoV4", "4.00", "https://a/x", primeira="1")),
                "vazia",
            ),
            (_pagina(QR, _linha("CTeStatusServicoV4", "4.00", "sem url")), "URL inválida"),
            (_pagina(QR, QR), "QR Code repetida"),
            (_pagina(_linha("QR Code", "4.00", "https://qr/x")), "QR Code repetida ou com versão"),
            (_pagina(QR, _linha("CTeOutroV4", "4.00", "https://a/CTeOutroV4")), "desconhecido"),
            (
                _pagina(QR, _linha("CTeStatusServicoV4", "3.00", "https://a/CTeStatusServicoV4")),
                "versão",
            ),
            (
                _pagina(QR, _linha("CTeStatusServicoV4", "4.00", "http://a/CTeStatusServicoV4")),
                "https",
            ),
            (_pagina(QR, _linha("CTeStatusServicoV4", "4.00", "https://a/outro")), "sem serviço"),
            (
                _pagina(
                    QR,
                    STATUS,
                    _linha("CTeConsultaV4", "4.00", "https://outro/CTeStatusServicoV4.asmx"),
                ),
                "duas URLs diferentes",
            ),
            (_pagina(STATUS), "sem URL de QR Code"),
            (_pagina(QR, STATUS), "sem os dois ambientes"),
        ],
    )
    def test_linha_fora_do_formato_aborta(self, pagina, mensagem) -> None:
        with pytest.raises(extrator.ErroExtracao, match=mensagem):
            extrator.extrair_de_bytes(pagina)

    def test_tabela_sem_caption_unica_aborta(self) -> None:
        pagina = _pagina(QR, STATUS).replace(b"<table>", b"<table><caption>a</caption>", 1)
        with pytest.raises(extrator.ErroExtracao, match="caption única"):
            extrator.extrair_de_bytes(pagina)

    def test_ambiente_repetido_aborta(self) -> None:
        tabela = _pagina(QR, STATUS).split(b"<body>")[1].split(b"</body>")[0]
        with pytest.raises(extrator.ErroExtracao, match="repetido"):
            extrator.extrair_de_bytes(b"<html><body>" + tabela + tabela + b"</body></html>")

    def test_nomes_divergentes_do_mesmo_autorizador_abortam(self) -> None:
        producao = _pagina(QR, STATUS).split(b"<body>")[1].split(b"</body>")[0]
        homologacao = _pagina(QR, STATUS, caption="SEFAZ Outra (MG) - Homologação")
        homologacao = homologacao.split(b"<body>")[1].split(b"</body>")[0]
        with pytest.raises(extrator.ErroExtracao, match="nomes diferentes"):
            extrator.extrair_de_bytes(b"<html><body>" + producao + homologacao + b"</body></html>")

    def test_uf_em_dois_autorizadores_aborta(self) -> None:
        partes = []
        for caption in (
            "SEFAZ A (MG) - Produção",
            "SEFAZ A (MG) - Homologação",
            "SEFAZ B (MG/SVMG) - Produção",
            "SEFAZ B (MG/SVMG) - Homologação",
        ):
            pagina = _pagina(QR, STATUS, caption=caption)
            partes.append(pagina.split(b"<body>")[1].split(b"</body>")[0])
        with pytest.raises(extrator.ErroExtracao, match="dois autorizadores"):
            extrator.extrair_de_bytes(b"<html><body>" + b"".join(partes) + b"</body></html>")

    def test_rotulo_divergente_vira_anomalia_e_vale_a_url(self) -> None:
        trocado = _linha("CTeStatusServicoV4", "4.00", "https://a/CTeConsultaV4")
        partes = []
        for caption in ("SEFAZ A (MG) - Produção", "SEFAZ A (MG) - Homologação"):
            partes.append(
                _pagina(QR, trocado, caption=caption).split(b"<body>")[1].split(b"</body>")[0]
            )
        dado = extrator.extrair_de_bytes(b"<html><body>" + b"".join(partes) + b"</body></html>")
        assert len(dado["anomalias"]) == 2
        assert dado["autorizadores"]["MG"]["ambientes"]["1"]["servicos"] == {
            "CTeConsultaV4": "https://a/CTeConsultaV4"
        }


class TestCheck:
    def test_check_reprova_arquivo_divergente(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.setattr(extrator, "DESTINO_SERVICOS", tmp_path / "s.json")
        monkeypatch.setattr(extrator, "DESTINO_ENDPOINTS", tmp_path / "e.json")
        monkeypatch.setattr(extrator, "RAIZ", tmp_path)
        assert extrator.main(["--check"]) == 1
        assert "FALHOU" in capsys.readouterr().out
        assert extrator.main(["--apply"]) == 0
        assert extrator.main(["--check"]) == 0
