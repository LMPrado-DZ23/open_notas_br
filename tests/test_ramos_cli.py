"""Ramos de impressão da CLI: relatório magro, emitente sem documento e stdout exótico.

O relatório humano é o contrato que o usuário vê: uma linha por informação que existe.
Seções sem dado **não são impressas** (nada de "ambiente: None"), e a CLI não pode
depender de `sys.stdout` ter `reconfigure` — saída redirecionada para arquivo, pipe ou
buffer de teste continua funcionando.
"""

from __future__ import annotations

import io
from xml.etree import ElementTree as ET

from notasbr.cli import main
from tests.construir import NS_NFE, nfe, sem_campo


def _nota_minima() -> bytes:
    """NF-e com `infNFe` sem chave, sem ambiente, sem emitente e sem total."""
    raiz = ET.Element("nfeProc", {"versao": "4.00", "xmlns": NS_NFE})
    nota = ET.SubElement(raiz, "NFe")
    corpo = ET.SubElement(nota, "infNFe", versao="4.00")
    ide = ET.SubElement(corpo, "ide")
    ET.SubElement(ide, "mod").text = "55"
    return ET.tostring(raiz, encoding="utf-8", xml_declaration=True)


def _escrever(tmp_path, conteudo: bytes):
    caminho = tmp_path / "nota.xml"
    caminho.write_bytes(conteudo)
    return caminho


class TestRelatorioMagro:
    def test_secoes_sem_dado_nao_sao_impressas(self, tmp_path, capsys) -> None:
        """Sem chave o cabeçalho fica em `NFE | layout 4.00`; sem ambiente, emitente e total,
        nenhuma dessas seções sai — o operador não vê rótulo seguido de nada."""
        caminho = _escrever(tmp_path, _nota_minima())

        main(["auditar", str(caminho)])

        saida = capsys.readouterr().out
        assert "NFE | layout 4.00" in saida
        assert "ambiente:" not in saida
        assert "emitente:" not in saida
        assert "valor total:" not in saida
        assert "situação:" in saida


class TestEmitenteNaCli:
    def test_emitente_sem_documento_mostra_so_o_nome(self, tmp_path, capsys) -> None:
        """Emitente só com `xNome` (sem CNPJ/CPF, sem UF) imprime o nome e nada mais: os
        separadores `|` não aparecem pendurados."""
        xml = sem_campo(
            sem_campo(sem_campo(nfe(), "NFe/infNFe/emit/CNPJ"), "NFe/infNFe/emit/enderEmit/UF"),
            "NFe/infNFe/emit/IE",
        )
        caminho = _escrever(tmp_path, xml)

        main(["auditar", str(caminho)])

        saida = capsys.readouterr().out
        linha = next(linha for linha in saida.splitlines() if "emitente:" in linha)
        assert linha.strip() == "emitente: Empresa Exemplo LTDA"

    def test_emitente_com_cnpj_e_sem_uf_nao_deixa_separador_pendurado(
        self, tmp_path, capsys
    ) -> None:
        xml = sem_campo(nfe(), "NFe/infNFe/emit/enderEmit/UF")
        caminho = _escrever(tmp_path, xml)

        main(["auditar", str(caminho)])

        saida = capsys.readouterr().out
        linha = next(linha for linha in saida.splitlines() if "emitente:" in linha)
        assert linha.strip() == "emitente: Empresa Exemplo LTDA | 11.222.333/0001-81"


class TestSaidaReconfiguravel:
    def test_stream_sem_reconfigure_nao_quebra_a_cli(self, monkeypatch) -> None:
        """`sys.stdout` pode ser um stream sem `reconfigure` (arquivo, pipe, StringIO). A
        CLI o deixa como está e continua imprimindo."""
        stdout = io.StringIO()
        stderr = io.StringIO()
        monkeypatch.setattr("sys.stdout", stdout)
        monkeypatch.setattr("sys.stderr", stderr)

        assert main(["cnpj", "11222333000181"]) == 0

        assert stdout.getvalue().startswith("válido")
        assert stderr.getvalue() == ""
