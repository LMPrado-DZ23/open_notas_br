"""O ensaio local do dono roda com o certificado sintético da suíte — e nunca abre rede."""

from __future__ import annotations

import json

import pytest
from scripts import ensaio_certificado_real as ensaio

from tests.test_fase2_certificado import SENHA, gerar_pfx


@pytest.fixture(autouse=True)
def _sem_rede(monkeypatch):
    import socket

    def proibido(*args, **kwargs):
        raise AssertionError("o ensaio não pode abrir conexão de rede")

    monkeypatch.setattr(socket.socket, "connect", proibido)


def test_ensaio_passa_e_relatorio_nao_tem_segredo(tmp_path, monkeypatch):
    pfx = tmp_path / "c.pfx"
    pfx.write_bytes(gerar_pfx())
    monkeypatch.setattr(ensaio.getpass, "getpass", lambda _: SENHA.decode())
    saida = tmp_path / "r.json"
    xml = tmp_path / "nfe.xml"
    codigo = ensaio.main(["--pfx", str(pfx), "--relatorio", str(saida), "--salvar-xml", str(xml)])
    assert codigo == 0
    relatorio = json.loads(saida.read_text(encoding="utf-8"))
    assert relatorio["resultado"] == "PASS" and relatorio["xsd"] == "PASS"
    assert relatorio["transmitido"] is False and relatorio["chave_valida"] is True
    texto = saida.read_text(encoding="utf-8")
    assert SENHA.decode() not in texto and "PRIVATE KEY" not in texto
    assert xml.read_bytes().startswith(b"<?xml")


def test_senha_errada_falha_sem_vazar(tmp_path, monkeypatch):
    pfx = tmp_path / "c.pfx"
    pfx.write_bytes(gerar_pfx())
    monkeypatch.setattr(ensaio.getpass, "getpass", lambda _: "errada")
    saida = tmp_path / "r.json"
    assert ensaio.main(["--pfx", str(pfx), "--relatorio", str(saida)]) == 1
    relatorio = json.loads(saida.read_text(encoding="utf-8"))
    assert relatorio["etapa"] == "abrir_pfx" and "errada" not in saida.read_text(encoding="utf-8")


def test_certificado_sem_cnpj_e_recusado(monkeypatch):
    relatorio, xml = ensaio.ensaiar(gerar_pfx(cnpj=None), SENHA.decode())
    assert relatorio["etapa"] == "cnpj" and xml is None


def test_falha_de_xsd_e_relatada(monkeypatch):
    def recusa(_):
        raise ensaio.ErroValidacaoNFe("recusado")

    monkeypatch.setattr(ensaio, "validar_xsd", recusa)
    relatorio, xml = ensaio.ensaiar(gerar_pfx(), SENHA.decode())
    assert relatorio["etapa"] == "xsd" and xml is not None
