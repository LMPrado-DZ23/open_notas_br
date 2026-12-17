"""Fontes oficiais da NFCom: bytes com o sha256 do manifesto, XSD sem alteração de bytes, as frases do MOC que
sustentam as células `NOT_APPLICABLE` da matriz e a extração da página oficial de serviços.

Lê os bytes versionados em `sources/oficiais/nfcom-2026-12-13/` (a citação na matriz não basta): se o arquivo mudar
ou a frase não estiver lá, o teste reprova.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import replace
from functools import cache
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from lxml import etree
from pypdf import PdfReader
from scripts import extrair_servicos_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "nfcom-2026-12-13"
SCHEMAS = RAIZ / "src" / "notasbr" / "schemas" / "nfcom-1.00"
NT_CONJUNTA = (
    RAIZ
    / "sources/oficiais/insumos-2026-12-03/tabelas-e-informes/notas-tecnicas-conjuntas"
    / "DFe-NTCJ-2025.001-CNPJ-Alfa-v1.00.pdf"
)
XS = "http://www.w3.org/2001/XMLSchema"
NFCOM = svrs.NFCOM


@cache
def _manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))


@cache
def _texto_pdf(nome: str) -> str:
    leitor = PdfReader(BytesIO((PASTA / nome).read_bytes()))
    return " ".join(" ".join((pagina.extract_text() or "").split()) for pagina in leitor.pages)


@cache
def _texto_pdf_nts(nome: str) -> str:
    leitor = PdfReader(
        BytesIO((RAIZ / "sources" / "oficiais" / "nfcom-nts-2026-12-15" / nome).read_bytes())
    )
    return " ".join(" ".join((pagina.extract_text() or "").split()) for pagina in leitor.pages)


def test_cada_arquivo_da_pasta_tem_entrada_com_o_sha256_dos_bytes() -> None:
    entradas = {
        f["arquivo"]: f
        for f in _manifesto()["fontes"]
        if "nfcom-2026-12-13" in f.get("arquivo", "")
    }
    arquivos = sorted(p.name for p in PASTA.iterdir())

    assert sorted(Path(a).name for a in entradas) == arquivos
    for relativo, entrada in entradas.items():
        dados = (RAIZ / relativo).read_bytes()
        assert len(dados) == entrada["bytes"], relativo
        assert hashlib.sha256(dados).hexdigest() == entrada["sha256"], relativo
        assert entrada["status_coleta"] == "coletado"


NTS = RAIZ / "sources" / "oficiais" / "nfcom-nts-2026-12-15"


def test_nts_de_2026_12_15_tem_entrada_com_o_sha256_dos_bytes() -> None:
    """As NTs trazidas em 2026-12-15: cada arquivo (menos o ORIGEM.md, que é o registro da coleta) no manifesto."""
    entradas = {
        f["arquivo"]: f
        for f in _manifesto()["fontes"]
        if "nfcom-nts-2026-12-15" in f.get("arquivo", "")
    }

    assert sorted(Path(a).name for a in entradas) == sorted(
        p.name for p in NTS.iterdir() if p.name != "ORIGEM.md"
    )
    for relativo, entrada in entradas.items():
        dados = (RAIZ / relativo).read_bytes()
        assert (len(dados), hashlib.sha256(dados).hexdigest()) == (
            entrada["bytes"],
            entrada["sha256"],
        ), relativo


def test_xsd_da_vinculacao_do_pacote_corrigido_sao_os_versionados() -> None:
    with zipfile.ZipFile(NTS / "PL_NFCOM_1.00_NT2026.001-RTC_VincPgto_1.01_corr.zip") as pacote:
        do_pacote = {Path(nome).name: pacote.read(nome) for nome in pacote.namelist()}
    for nome in (
        "evVincPgto_v1.00.xsd",
        "evCancVincPgto_v1.00.xsd",
        "eventoNFComTiposBasico_v1.00.xsd",
    ):
        assert do_pacote[nome] == (SCHEMAS / nome).read_bytes(), nome


@cache
def _texto_nt(nome: str) -> str:
    leitor = PdfReader(BytesIO((NTS / nome).read_bytes()))
    return " ".join(" ".join((pagina.extract_text() or "").split()) for pagina in leitor.pages)


@pytest.mark.parametrize(
    "frase",
    [
        "Código do Tipo de Evento: 110300",
        "Código do Tipo de Evento: 110301",
        "O autor do evento é o emissor do DFe.",
        "06 abril 2026 04 maio 2026",
        "A implantação do split payment está prevista para ocorrer a partir de 2027.",
    ],
)
def test_frases_da_nt_2026_001_que_a_vinculacao_segue(frase: str) -> None:
    assert frase in _texto_nt("NFCom_Nota_Tecnica_2026_001_RTC_VinculacaoPgto_v1.01.pdf")


def test_xsd_versionados_sao_os_bytes_do_pacote_oficial() -> None:
    with zipfile.ZipFile(PASTA / "PL_NFCOM_1.00_NT2026.005-RTC-SN-1.01.zip") as pacote:
        do_pacote = {
            Path(nome).name: pacote.read(nome)
            for nome in pacote.namelist()
            if nome.endswith(".xsd")
        }

    versionados = {p.name: p.read_bytes() for p in SCHEMAS.glob("*.xsd")}
    assert versionados == do_pacote
    assert len(versionados) == 22


def test_pesquisa_registrada_do_que_nao_ha_fonte_oficial() -> None:
    procurados = " ".join(item["procurado"] for item in _manifesto()["nao_encontrado"])

    assert "UF -> autorizador da NFCom" in procurados
    assert "cClass" in procurados
    assert "WSDL dos serviços da NFCom" in procurados


@pytest.mark.parametrize(
    "frase",
    [
        # §3.1: os quatro serviços — sem inutilização, sem lote e sem distribuição DF-e.
        "a) Recepção de NFCom (Modelo 62) \u2013 Modelo síncrono (uma nota); b) Consulta da Situação Atual da NFCom; "
        "c) Consulta do status do serviço. d) Registro de Eventos",
        # §4.2: recepção síncrona sem lote (não há recibo a consultar).
        "A forma de processamento do serviço de recepção de NFCom é síncrona sem a formação de lotes.",
        # §3.6.1: o único evento do emitente é o cancelamento.
        "*** Evento: Empresa Emitente 110111 Cancelamento 1-Empresa Emitente 1=via WS Evento Sim "
        "*** Evento: Fisco Emitente",
        # §3.4.1: recepção em GZip + Base64; os demais serviços em XML puro.
        "Para os serviços de recepção, a mensagem deverá ser compactada no padrão GZip",
        # §7.4: protocolo de 16 dígitos.
        "10 posições numéricas sequenciais no ano.",
        # §11: contingência off-line com tpEmis = 2.
        "Alterar XML da NFCom com tpEmis = 2 (Contingência Off-line)",
    ],
)
def test_frases_do_moc_que_a_matriz_cita(frase: str) -> None:
    assert frase in _texto_pdf("MOC_NFCOM_VisaoGeral_v1.00a.pdf")


def test_frases_do_anexo_ii_e_da_nt_2026_004() -> None:
    assert "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL" in _texto_pdf(
        "MOC_NFCOM_Anexo-II_DANFE-COM_v1.00.pdf"
    )
    nt = _texto_pdf("NT-2026.004-v1.02.pdf")
    assert re.search(
        r"Exceção: Em 2026 não somar IBS e CBS, usar a fórmula: vTotDFe = total/vNF", nt
    )
    # §3: a conferência das alíquotas depende do ambiente também na NFCom (316 e 321).
    assert "As validações serão aplicadas a cada item da NFCom." in nt
    excecao = "Em 2026 será permitido informar as alíquotas de 2026 e 2027 APENAS no AMBIENTE DE HOMOLOGAÇÃO (tpAmb=2)"
    assert nt.count(excecao) == 2


def test_letras_no_cnpj_e_na_chave_so_depois_da_nt_que_as_valida() -> None:
    """NT 2025.001-RTC v1.14a §15: o XSD aceita as letras, que esperam a nota que mude as validações. A NT Conjunta DF-e
    2025.001 (p. 4) abrange a NFCom e a NT NFCom 2026.001 v1.01 (p. 6 e 8) já valida o CNPJ com letras."""
    nt = _texto_pdf("NFCom_Nota_Tecnica_2025_001_RTC_v1.14a.pdf")
    assert (
        "até que seja publicada uma Nota Técnica que modifica as validações desses campos, as letras não "
        "devem ser utilizadas"
    ) in nt
    conjunta = PdfReader(NT_CONJUNTA).pages[3].extract_text() or ""
    assert "NF3e e NFCom" in " ".join(conjunta.split())
    vinculacao = _texto_pdf_nts("NFCom_Nota_Tecnica_2026_001_RTC_VinculacaoPgto_v1.01.pdf")
    assert vinculacao.count("validação CNPJ Alfanumérico") == 2


def test_xsd_da_nfcom_aceitam_letras_no_cnpj_na_chave_no_id_e_no_qr_code() -> None:
    padroes = {
        nome: "".join(
            p.get("value", "") for p in etree.parse(str(SCHEMAS / nome)).iter(f"{{{XS}}}pattern")
        )
        for nome in (
            "tiposGeralNFCom_v1.00.xsd",
            "nfcomTiposBasico_v1.00.xsd",
            "eventoNFComTiposBasico_v1.00.xsd",
        )
    }
    chave, cnpj = "[0-9]{6}[A-Z0-9]{12}[0-9]{26}", "[A-Z0-9]{12}[0-9]{2}"
    tipos = etree.parse(str(SCHEMAS / "tiposGeralNFCom_v1.00.xsd"))
    for tipo, padrao in (("TCnpj", cnpj), ("TChDFe", chave)):
        achado = tipos.find(f".//{{{XS}}}simpleType[@name='{tipo}']//{{{XS}}}pattern")
        assert achado is not None and achado.get("value") == padrao
    assert f"NFCom{chave}" in padroes["nfcomTiposBasico_v1.00.xsd"]
    assert rf"\?chNFCom={chave}&tpAmb=[1-2]" in padroes["nfcomTiposBasico_v1.00.xsd"]
    assert "ID[0-9]{12}[A-Z0-9]{12}[0-9]{28}" in padroes["eventoNFComTiposBasico_v1.00.xsd"]


def test_anexo_i_totais_com_o_sinal_do_cclass_e_da_devolucao() -> None:
    """Anexo I, observação geral do grupo de totais: todo campo do total leva o sinal do item (cClass de dedução
    e indDevolucao), inclusive vDesc e vOutro."""
    anexo = _texto_pdf("MOC_NFCOM_Anexo-I_Leiaute-e-Regras-de-Validacao_v1.00a.pdf")
    assert (
        "Cada campo do grupo total é calculado pelo somatório do respectivo campo nos itens"
        in anexo
    )
    assert (
        "O campo indicador de devolução (indDevolucao) se informado em um item também modifica seu valor "
        "multiplicando por -1."
    ) in anexo


class TestServicosOficiais:
    def test_fonte_e_dado_extraido(self) -> None:
        entrada = next(f for f in _manifesto()["fontes"] if f["id"] == "F-SVRS-NFCOM-SERVICOS")
        assert entrada["sha256"] == NFCOM.sha256 and entrada["arquivo"] == NFCOM.arquivo_origem
        assert b"\r\n" in NFCOM.origem.read_bytes(), "a página foi baixada com CRLF"
        assert svrs.main(["--documento", "nfcom", "--check"]) == 0

    def test_quatro_autorizadores_e_so_as_quatro_ufs_que_a_pagina_nomeia(self) -> None:
        dado = json.loads(NFCOM.destino_servicos.read_text(encoding="utf-8"))

        assert sorted(dado["autorizadores"]) == ["MG", "MS", "MT", "SVRS"]
        assert dado["uf_autorizador"] == {"MG": "MG", "MS": "MS", "MT": "MT", "RS": "SVRS"}
        assert "uf_autorizador_fora_da_pagina" not in dado
        assert dado["autorizadores"]["MG"]["ambientes"]["2"]["qrcode"] is None
        assert dado["autorizadores"]["SVRS"]["ambientes"]["2"]["qrcode"] == (
            "https://dfe-portal.svrs.rs.gov.br/nfcom/qrCode"
        )
        linhas = json.loads(NFCOM.destino_endpoints.read_text(encoding="utf-8"))
        assert len(linhas) == 4 * 2 * 4
        assert {linha["modelo"] for linha in linhas} == {"62"}
        assert {
            "uf": "RS",
            "modelo": "62",
            "ambiente": "2",
            "servico": "NFComRecepcao",
            "url": "https://nfcom-homologacao.svrs.rs.gov.br/WS/NFComRecepcao/NFComRecepcao.asmx",
            "versao_soap": "1.2",
            "fonte_url": "https://dfe-portal.svrs.rs.gov.br/NFCOM/Servicos",
            "autorizador": "SVRS",
        } in linhas

    @staticmethod
    def _pagina(caption: str, *linhas: str) -> bytes:
        return (
            '<html><body><div class="artigo__texto">'
            f"<table><caption><strong>{caption}</strong></caption><tbody>{''.join(linhas)}</tbody></table>"
            "</div></body></html>"
        ).encode()

    @staticmethod
    def _linha(rotulo: str, versao: str, url: str) -> str:
        return f"<tr><td>\n</td><td>{rotulo} </td><td>{versao} </td><td>{url}</td></tr>"

    def test_caption_sem_sigla_so_com_o_nome_do_indice(self) -> None:
        recepcao = self._linha("NFComRecepcao", "1.00", "https://a/nfcom/services/NFComRecepcao")
        desconhecido = self._pagina("SEFAZ Outra UF - Produção", recepcao)
        with pytest.raises(svrs.ErroExtracao, match="caption fora do formato"):
            svrs.extrair_de_bytes(desconhecido, NFCOM)
        malformado = self._pagina("SEFAZ (minúscula) - Produção", recepcao)
        with pytest.raises(svrs.ErroExtracao, match="caption fora do formato"):
            svrs.extrair_de_bytes(malformado, NFCOM)

    def test_qr_code_com_versao_errada_e_obrigatorio_fora_da_nfcom(self) -> None:
        qr = self._linha("QRCode", "2.00", "https://a/nfcom/qrcode")
        with pytest.raises(svrs.ErroExtracao, match="versão inesperada"):
            svrs.extrair_de_bytes(self._pagina("SEFAZ Mato Grosso - Produção", qr), NFCOM)
        recepcao = self._linha("NFComRecepcao", "1.00", "https://a/nfcom/services/NFComRecepcao")
        sem_qr = self._pagina("SEFAZ Mato Grosso - Produção", recepcao)
        with pytest.raises(svrs.ErroExtracao, match="sem URL de QR Code"):
            svrs.extrair_de_bytes(sem_qr, replace(NFCOM, qr_opcional=False))


def test_linhas_extraidas_passam_no_importador_do_catalogo() -> None:
    from app.catalogo import validar_lote

    validas, erros = validar_lote(json.loads(NFCOM.destino_endpoints.read_text(encoding="utf-8")))

    assert erros == [] and len(validas) == 32


def test_evento_de_tributacao_do_simples_nacional_e_da_administracao_tributaria() -> None:
    """NT 2026.005 v1.01 §8 e §9: o 412140 e o 412141 têm a Administração Tributária como autor; o emitente não os
    registra, e a matriz marca `NOT_APPLICABLE` (a frase vem dos bytes versionados da NT)."""
    texto = _texto_pdf("NT-2026.005-v1.01.pdf")

    assert "Evento de Tributação do Simples Nacional" in texto
    assert re.search(
        r"Autor do Evento: Administração Tributária\s+Código do Tipo de Evento: 412140", texto
    )
    assert re.search(
        r"Autor do Evento: Administração Tributária\s+Código do Tipo de Evento: 412141", texto
    )
    assert "gerado automaticamente pela Administração Tributária" in texto
    assert "Autor do Evento: Emitente" not in texto


def test_g65_diz_tpfat_1_mas_o_xsd_chama_o_faturamento_normal_de_0() -> None:
    """A divergência que o ADR 0019 registra: vale o XSD (`TFatNFCom`), e o motor só emite tpFat 0."""
    anexo = _texto_pdf("MOC_NFCOM_Anexo-I_Leiaute-e-Regras-de-Validacao_v1.00a.pdf")
    xsd = (SCHEMAS / "nfcomTiposBasico_v1.00.xsd").read_text(encoding="utf-8")

    assert re.search(r"G65.{0,400}Normal \(tag: tpFat=1\)", anexo)
    assert "0- Faturamento Normal; 1 - Faturamento centralizado; 2 - Cofaturamento" in xsd
    # motSub 06 (Regime Especial) é da NT 2026.002 e está no XSD do pacote.
    assert '<xs:enumeration value="06"/>' in xsd
    assert "06 - Regime Especial" in xsd
    nt = _texto_pdf_nts("NFCom_Nota_Tecnica_2026_002-v1.01a.pdf")
    assert "6 - Regime Especial" in nt
