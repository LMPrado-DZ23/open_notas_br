"""Extrator do endereço do QR Code e da consulta da NFC-e por UF (`scripts.extrair_qrcode_nfce`).

Cada regra da gramática da página com o texto real dela; o que não é URL fica não utilizável, nunca consertado.
"""

from __future__ import annotations

import json

import pytest
from scripts import extrair_qrcode_nfce as extrator
from scripts.extrair_servicos_svrs import ErroExtracao


def _ler(texto: str) -> tuple[dict, list[str]]:
    anomalias: list[str] = []
    return extrator.interpretar_qrcode(texto, "XX/1", anomalias), anomalias


def test_o_json_versionado_confere_com_as_paginas() -> None:
    assert extrator.main(["--check"]) == 0


def test_o_json_tem_as_27_ufs_e_a_conferencia_de_sp() -> None:
    dado = json.loads(extrator.DESTINO.read_text(encoding="utf-8"))
    assert len(dado["ufs"]) == 27
    assert dado["conferencia_sp"]["1"]["qrcode_concorda"] is True
    assert dado["conferencia_sp"]["2"]["qrcode_concorda"] is True
    # Em produção o Portal Nacional publica /consulta, e a SEFAZ-SP, /NFCeConsultaPublica: vale a da SEFAZ-SP.
    assert dado["conferencia_sp"]["1"]["consulta_concorda"] is False
    assert len(dado["nao_utilizaveis"]) == 4


def test_ate_e_a_partir_de_como_go() -> None:
    linha, _ = _ler(
        "http://nfe.sefaz.go.gov.br/a até 30/08/2025 \u2013 https://nfeweb.sefaz.go.gov.br/a a partir de 16/06/2025"
    )
    assert linha["urls"] == [
        {"url": "http://nfe.sefaz.go.gov.br/a", "desde": None, "ate": "2025-08-30"},
        {"url": "https://nfeweb.sefaz.go.gov.br/a", "desde": "2025-06-16", "ate": None},
    ]


def test_a_partir_de_antes_do_endereco_vale_para_o_seguinte_como_rj() -> None:
    linha, anomalias = _ler(
        "http://www4.rj.gov.br/QRCode? até 02/09/2024 e a partir de 19/12/2023 \u2013 https://dfe.rj.gov.br/QRCode"
    )
    assert linha["urls"][0] == {
        "url": "http://www4.rj.gov.br/QRCode",
        "desde": None,
        "ate": "2024-09-02",
    }
    assert linha["urls"][1]["desde"] == "2023-12-19"
    assert any("'?' final removido" in a for a in anomalias)


def test_esta_ultima_e_alterado_em_como_pb() -> None:
    linha, _ = _ler(
        "http://a.pb.gov.br/nfce ou http://b.pb.gov.br/nfce (esta última até 01/04/2024)"
    )
    assert [u["ate"] for u in linha["urls"]] == [None, "2024-04-01"]
    linha, _ = _ler("http://www.sefaz.pb.gov.br/nfcehom (alterado em 01/06/2020)")
    assert linha["notas"] == ["(alterado em 01/06/2020)"] and linha["urls"][0]["ate"] is None


def test_dois_enderecos_colados_e_rotulo_e_ip() -> None:
    linha, _ = _ler("https://sp.gov.br/a.aspxhttps://sp.gov.br/qrcode")
    assert [u["url"] for u in linha["urls"]] == [
        "https://sp.gov.br/a.aspx",
        "https://sp.gov.br/qrcode",
    ]
    linha, anomalias = _ler("URL QRCODE NFCe 4.00 \u2013 http://www.fazenda.pr.gov.br/nfce/qrcode?")
    assert linha["urls"][0]["url"] == "http://www.fazenda.pr.gov.br/nfce/qrcode"
    assert any("rótulo" in a for a in anomalias)
    _linha, anomalias = _ler("http://200.174.88.103:8080/nfce/servlet/qrcode")
    assert any("por IP" in a for a in anomalias)


@pytest.mark.parametrize(
    ("texto", "motivo"),
    [
        (
            "sistemas.sefaz.am.gov.br/nfceweb/consultarNFCe.jsp?chNFe=1315….",
            "parâmetro de exemplo, truncado",
        ),
        ("homolog acao.sefaz.ma.gov.br/portal/consultarNFCe.jsp", "espaço"),
        ("nfce.sefaz.ma.gov.br/portal/consultarNFCe.jsp", "sem esquema"),
        ("Veja http://a.gov.br/x", "texto antes do endereço"),
        ("http://a.gov.br/x…", "truncado"),
        ("http://a.gov.br/x?chNFe=1", "parâmetro de exemplo"),
        ("http://a.gov.br/x desde 01/01/2020", "fora da gramática"),
    ],
)
def test_o_que_nao_e_url_fica_nao_utilizavel(texto, motivo) -> None:
    linha, _ = _ler(texto)
    assert linha["utilizavel"] is False and motivo in linha["motivo"] and linha["texto"] == texto


def _pagina_qr(*tabelas: tuple[str, list[tuple[str, ...]]]) -> bytes:
    partes = []
    for titulo, linhas in tabelas:
        corpo = "".join(
            "<tr>" + "".join(f"<td>{c}</td>" for c in linha) + "</tr>" for linha in linhas
        )
        partes.append(
            f"<h3>{titulo}</h3><table><tr><th>UF</th><th>Endereço</th></tr>{corpo}</table>"
        )
    return (
        f'<html><head><meta charset="utf-8"></head><body>{"".join(partes)}</body></html>'.encode()
    )


PRODUCAO = "URL por UF utilizada QR code: Ambiente de Produção"


@pytest.mark.parametrize(
    ("pagina", "erro"),
    [
        (b"<html><body><table><tr><td>a</td></tr></table></body></html>", "sem o título"),
        (_pagina_qr(("URL por UF utilizada QR code: Ambiente X", [])), "inesperado"),
        (_pagina_qr((PRODUCAO, []), (PRODUCAO, [])), "repetido"),
        (_pagina_qr((PRODUCAO, [("Acre",)])), "células"),
        (_pagina_qr((PRODUCAO, [("Acre", "http://a"), ("Acre", "http://b")])), "repetida"),
        (_pagina_qr((PRODUCAO, [("Acre", "http://a")])), "27 UF"),
        (_pagina_qr((PRODUCAO, [("Atlântida", "http://a")])), "UF desconhecida"),
    ],
)
def test_pagina_do_qrcode_fora_do_formato_aborta(pagina, erro) -> None:
    with pytest.raises(ErroExtracao, match=erro):
        extrator.extrair_qrcode(pagina, [])


def _pagina_consulta(*tabelas: tuple[str, list[tuple[str, ...]]]) -> bytes:
    partes = []
    for titulo, linhas in tabelas:
        corpo = "".join(
            "<tr>" + "".join(f"<td>{c}</td>" for c in linha) + "</tr>" for linha in linhas
        )
        partes.append(f"<table><tr><td>Unidade Federada</td><td>{titulo}</td></tr>{corpo}</table>")
    return (
        f'<html><head><meta charset="utf-8"></head><body>{"".join(partes)}</body></html>'.encode()
    )


AMBOS = "Endereço da Consulta \u2013 HOMOLOGAÇÃO e PRODUÇÃO"


@pytest.mark.parametrize(
    ("pagina", "erro"),
    [
        (_pagina_consulta(("Outro", [])), "cabeçalho inesperado"),
        (_pagina_consulta((AMBOS, [("Acre", "www a")])), "fora do formato"),
        (_pagina_consulta((AMBOS, [("Acre", "a"), ("Acre", "b")])), "repetida"),
        (_pagina_consulta((AMBOS, [("Acre", "a")])), "27 UF"),
    ],
)
def test_pagina_da_consulta_fora_do_formato_aborta(pagina, erro) -> None:
    with pytest.raises(ErroExtracao, match=erro):
        extrator.extrair_consulta(pagina, [])
