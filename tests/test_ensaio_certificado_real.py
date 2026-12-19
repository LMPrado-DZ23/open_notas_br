"""O ensaio local do dono roda com o certificado sintético da suíte — e nunca abre rede."""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import subprocess
import sys

import pytest
from scripts import ensaio_certificado_real as ensaio

from tests.test_fase2_certificado import SENHA, gerar_pfx

SENHA_FALSA = "S3NHA-FALSA-xyz-998877"


@pytest.fixture(autouse=True)
def _sem_rede(monkeypatch):
    """Barra socket (conectar, DNS, UDP), TLS e subprocesso: qualquer caminho que leve o ensaio para fora da máquina."""

    def proibido(*args, **kwargs):
        raise AssertionError("o ensaio não pode abrir conexão de rede nem subprocesso")

    for objeto, nome in (
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
        (socket.socket, "sendto"),
        (ssl.SSLSocket, "connect"),
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (socket, "gethostbyname"),
        (socket, "gethostbyname_ex"),
        (socket, "gethostbyaddr"),
        (subprocess.Popen, "__init__"),
        (os, "system"),
    ):
        monkeypatch.setattr(objeto, nome, proibido)


def _pfx_sintetico(tmp_path):
    """O certificado sintético da suíte: nenhum .pfx do disco é aberto."""
    pfx = tmp_path / "c.pfx"
    pfx.write_bytes(gerar_pfx())
    return pfx


def _sem_material_secreto(saida, pfx) -> None:
    relatorio = saida.read_bytes()
    bruto = pfx.read_bytes()
    assert bruto not in relatorio
    assert base64.b64encode(bruto) not in relatorio
    assert SENHA not in relatorio and b"PRIVATE KEY" not in relatorio


def test_ensaio_passa_e_relatorio_nao_tem_segredo(tmp_path, monkeypatch):
    pfx = _pfx_sintetico(tmp_path)
    monkeypatch.setattr(ensaio.getpass, "getpass", lambda _: SENHA.decode())
    saida = tmp_path / "r.json"
    xml = tmp_path / "nfe.xml"
    codigo = ensaio.main(["--pfx", str(pfx), "--relatorio", str(saida), "--salvar-xml", str(xml)])
    assert codigo == 0
    relatorio = json.loads(saida.read_text(encoding="utf-8"))
    assert relatorio["resultado"] == "PASS" and relatorio["xsd"] == "PASS"
    assert relatorio["transmitido"] is False and relatorio["chave_valida"] is True
    _sem_material_secreto(saida, pfx)
    assert xml.read_bytes().startswith(b"<?xml")


def test_senha_errada_falha_sem_vazar(tmp_path, monkeypatch, capsys):
    pfx = _pfx_sintetico(tmp_path)
    monkeypatch.setattr(ensaio.getpass, "getpass", lambda _: SENHA_FALSA)
    saida = tmp_path / "r.json"
    assert ensaio.main(["--pfx", str(pfx), "--relatorio", str(saida)]) == 1
    relatorio = json.loads(saida.read_text(encoding="utf-8"))
    assert relatorio["etapa"] == "abrir_pfx"
    assert SENHA_FALSA.encode() not in saida.read_bytes()
    _sem_material_secreto(saida, pfx)
    visto = capsys.readouterr()
    assert SENHA_FALSA not in visto.out + visto.err


def test_a_barreira_de_rede_cobre_socket_dns_tls_e_subprocesso():
    """Prova a própria barreira: cada caminho para fora da máquina reprova com a mensagem dela."""
    chamadas = (
        lambda: socket.socket().connect(("127.0.0.1", 9)),
        lambda: socket.socket().connect_ex(("127.0.0.1", 9)),
        lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", 9)),
        lambda: socket.create_connection(("127.0.0.1", 9)),
        lambda: socket.getaddrinfo("localhost", 80),
        lambda: socket.gethostbyname("localhost"),
        lambda: socket.gethostbyname_ex("localhost"),
        lambda: socket.gethostbyaddr("127.0.0.1"),
        lambda: ssl.SSLSocket.connect(None, ("127.0.0.1", 9)),
        lambda: subprocess.run([sys.executable, "-c", "pass"], check=False),
        lambda: subprocess.Popen([sys.executable, "-c", "pass"]),
        lambda: os.system("exit 0"),
    )
    for chamada in chamadas:
        with pytest.raises(AssertionError, match="não pode abrir conexão de rede nem subprocesso"):
            chamada()


def test_certificado_sem_cnpj_e_recusado(monkeypatch):
    relatorio, xml = ensaio.ensaiar(gerar_pfx(cnpj=None), SENHA.decode())
    assert relatorio["etapa"] == "cnpj" and xml is None


def test_falha_de_xsd_e_relatada(monkeypatch):
    def recusa(_):
        raise ensaio.ErroValidacaoNFe("recusado")

    monkeypatch.setattr(ensaio, "validar_xsd", recusa)
    relatorio, xml = ensaio.ensaiar(gerar_pfx(), SENHA.decode())
    assert relatorio["etapa"] == "xsd" and xml is not None
