"""Ramos do auditor: raiz sem `nfeProc`, resumo do emitente/destinatário incompleto.

O resumo que vai no relatório é o que o operador lê para saber de qual nota se trata.
Ele é montado campo a campo: **campo ausente não aparece no dicionário** (em vez de
aparecer com `None`/vazio), para que a tela não imprima "emitente: None".

Aqui também se fixa que a auditoria aceita o `NFe` como raiz, não só `nfeProc`: há
emissor que guarda o documento autorizado sem o protocolo colado.
"""

from __future__ import annotations

from xml.etree import ElementTree as ET

from notasbr import auditar_bytes
from notasbr.xml_util import local, navegar
from tests.construir import NS_NFE, de_bytes, nfe, para_bytes, transformar


def _trocar_documento(dados: bytes, grupo: str, tag: str, valor: str) -> bytes:
    """Troca o documento do grupo (`CNPJ`/`CPF`/`idEstrangeiro`) por outro."""

    def mutar(raiz: ET.Element) -> None:
        elemento = navegar(raiz, grupo)
        assert elemento is not None
        for filho in list(elemento):
            if local(filho.tag) in {"CNPJ", "CPF", "idEstrangeiro"}:
                elemento.remove(filho)
        novo = ET.SubElement(elemento, tag)
        novo.text = valor

    return transformar(dados, mutar)


def _sem_proc(dados: bytes) -> bytes:
    """Remove o `nfeProc`: a raiz passa a ser `NFe`, como o emissor guarda antes do retorno."""
    raiz = de_bytes(dados)
    for elemento in raiz.iter():
        elemento.tag = local(elemento.tag)
    interno = navegar(raiz, "NFe")
    assert interno is not None
    novo = ET.Element("NFe", {"versao": "4.00", "xmlns": NS_NFE})
    for filho in list(interno):
        interno.remove(filho)
        novo.append(filho)
    return para_bytes(novo)


def _sem_campos(dados: bytes, *caminhos: str) -> bytes:
    """Remove elementos pelo caminho, do mais fundo para o mais raso."""

    def mutar(raiz: ET.Element) -> None:
        for caminho in sorted(caminhos, key=len, reverse=True):
            alvo = navegar(raiz, caminho)
            assert alvo is not None, f"caminho inexistente: {caminho}"
            for pai in raiz.iter():
                if alvo in list(pai):
                    pai.remove(alvo)
                    break

    return transformar(dados, mutar)


class TestRaizSemProtocolo:
    def test_nfe_como_raiz_e_auditada(self) -> None:
        """`NFe` sozinho (sem `nfeProc`) é documento auditável: o corpo é encontrado no
        primeiro nível e o relatório sai com tipo e chave."""
        relatorio = auditar_bytes(_sem_proc(nfe()))

        assert relatorio.raiz == "NFe"
        assert relatorio.tipo == "nfe"
        assert relatorio.chave is not None and len(relatorio.chave) == 44
        assert relatorio.valor_total == "1000.00"


class TestResumoEmitente:
    def test_emitente_sem_nome_uf_ie_omite_as_chaves(self) -> None:
        """Emitente só com CNPJ e CRT: o resumo traz os dois e não inventa `nome`/`uf`/`ie`."""
        xml = _sem_campos(
            nfe(),
            "NFe/infNFe/emit/xNome",
            "NFe/infNFe/emit/enderEmit/UF",
            "NFe/infNFe/emit/IE",
        )

        relatorio = auditar_bytes(xml)

        assert relatorio.emitente == {"cnpj": "11.222.333/0001-81", "crt": "3"}
        assert "MOTOR-001" not in [achado.codigo for achado in relatorio.achados]


class TestResumoDestinatario:
    def test_destinatario_estrangeiro_usa_id_estrangeiro(self) -> None:
        """Sem CNPJ nem CPF, o identificador do destinatário é o `idEstrangeiro`."""
        xml = _trocar_documento(nfe(), "NFe/infNFe/dest", "idEstrangeiro", "EX123456")

        relatorio = auditar_bytes(xml)

        assert relatorio.destinatario["id_estrangeiro"] == "EX123456"
        assert "cnpj" not in relatorio.destinatario
        assert "cpf" not in relatorio.destinatario

    def test_destinatario_sem_nome_uf_omite_as_chaves(self) -> None:
        """Destinatário sem `xNome`/`enderDest/UF`: o resumo traz só o documento."""
        xml = _sem_campos(nfe(), "NFe/infNFe/dest/xNome", "NFe/infNFe/dest/enderDest/UF")

        relatorio = auditar_bytes(xml)

        assert relatorio.destinatario == {"cnpj": "11.222.333/0001-81"}

    def test_destinatario_sem_documento_nenhum_fica_vazio(self) -> None:
        """Sem CNPJ, sem CPF e sem `idEstrangeiro` o resumo fica vazio: identificar o
        destinatário com um campo em branco seria pior que não identificar."""
        xml = _sem_campos(
            nfe(),
            "NFe/infNFe/dest/CNPJ",
            "NFe/infNFe/dest/xNome",
            "NFe/infNFe/dest/enderDest/UF",
        )

        relatorio = auditar_bytes(xml)

        assert relatorio.destinatario == {}
