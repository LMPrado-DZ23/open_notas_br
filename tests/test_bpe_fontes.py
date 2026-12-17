"""Fontes oficiais do BP-e: bytes com o sha256 do manifesto, XSD sem alteração de bytes, as frases do MOC e das NTs
que sustentam o código e a matriz, e a extração da página oficial de serviços (com as anomalias que ela tem).

Lê os bytes versionados em `sources/oficiais/` (a citação no código não basta): se o arquivo mudar ou a frase não
estiver lá, o teste reprova.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import date
from functools import cache
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from app.bpe import evento, variante
from app.contrato_v2.modelos import MODELOS, ModeloV2
from pypdf import PdfReader
from scripts import extrair_servicos_bpe as bpe_svrs
from scripts.extrair_servicos_svrs import ErroExtracao

RAIZ = Path(__file__).resolve().parent.parent
INSUMOS = RAIZ / "sources" / "oficiais" / "insumos-2026-12-03" / "bpe"
BAIXADOS = RAIZ / "sources" / "oficiais" / "bpe-servicos-2026-12-15"
NTS = RAIZ / "sources" / "oficiais" / "bpe-nts-2026-12-15"
SCHEMAS = RAIZ / "src" / "notasbr" / "schemas" / "bpe-1.00"


@cache
def _manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))


@cache
def _texto_pdf(caminho: Path) -> str:
    leitor = PdfReader(BytesIO(caminho.read_bytes()))
    return " ".join(" ".join((pagina.extract_text() or "").split()) for pagina in leitor.pages)


@pytest.mark.parametrize("pasta", [INSUMOS, BAIXADOS, NTS])
def test_cada_arquivo_tem_entrada_com_o_sha256_dos_bytes(pasta: Path) -> None:
    relativo = pasta.relative_to(RAIZ).as_posix()
    entradas = {f["arquivo"]: f for f in _manifesto()["fontes"] if relativo in f.get("arquivo", "")}
    arquivos = sorted(p.relative_to(RAIZ).as_posix() for p in pasta.rglob("*") if p.is_file())

    assert sorted(entradas) == arquivos
    for caminho, entrada in entradas.items():
        dados = (RAIZ / caminho).read_bytes()
        assert len(dados) == entrada["bytes"], caminho
        assert hashlib.sha256(dados).hexdigest() == entrada["sha256"], caminho
        assert entrada["status_coleta"] == "coletado"


def test_nt_2026_006_registrada_com_o_hash_do_coordenador() -> None:
    entrada = next(f for f in _manifesto()["fontes"] if f["id"] == "F-SVRS-BPE-NT2026006-100")
    assert entrada["sha256"] == "097082b33fcbc5db50cbb108ba3b53fd18b93d2f5d31950ca27f582721475a18"
    assert "XSD da NT 2026.006" in entrada["limitacao"]


def test_xsd_versionados_sao_os_bytes_do_pacote_vigente() -> None:
    with zipfile.ZipFile(INSUMOS / "esquemas" / "PL-BPe-100b-NT2026.005-RTC-SN-1.01.zip") as pacote:
        do_pacote = {
            Path(nome).name: pacote.read(nome)
            for nome in pacote.namelist()
            if nome.endswith(".xsd")
        }

    versionados = {p.name: p.read_bytes() for p in SCHEMAS.glob("*.xsd")}
    assert versionados == do_pacote
    assert len(versionados) == 29


def test_pacote_sn_contem_o_da_nt_2026_004_e_so_acrescenta_o_simples() -> None:
    """ADR 0043: o PL NT 2026.005 SN 1.01 é cumulativo sobre o PL NT 2026.004 RTC 1.02."""

    def xsds(nome: str) -> dict[str, bytes]:
        with zipfile.ZipFile(INSUMOS / "esquemas" / nome) as pacote:
            return {Path(n).name: pacote.read(n) for n in pacote.namelist() if n.endswith(".xsd")}

    antigo, vigente = (
        xsds("PL-BPe-100b-NT2026.004-RTC-1.02.zip"),
        xsds("PL-BPe-100b-NT2026.005-RTC-SN-1.01.zip"),
    )
    assert set(vigente) - set(antigo) == {
        "evTributacaoSN_v1.00.xsd",
        "evCancTributacaoSN_v1.00.xsd",
    }
    diferentes = {nome for nome in antigo if antigo[nome] != vigente[nome]}
    assert diferentes == {"bpeTiposBasico_v1.00.xsd"}
    assert b"tpRegimeIBSCBS" in vigente["bpeTiposBasico_v1.00.xsd"]
    assert b"tpRegimeIBSCBS" not in antigo["bpeTiposBasico_v1.00.xsd"]


def test_pesquisa_registrada_do_que_nao_ha_fonte_oficial() -> None:
    procurados = " ".join(item["procurado"] for item in _manifesto()["nao_encontrado"])

    assert "UF -> autorizador do BP-e" in procurados
    # O código do excesso de bagagem (110117) veio com a NT 2020.001 v1.01 (pasta bpe-nts-2026-12-15).
    assert "excesso de bagagem" not in procurados
    assert "WSDL dos serviços do BP-e" in procurados


MOC = INSUMOS / "manuais" / "MOC-BPe-VisaoGeral-v1.00b.pdf"


@pytest.mark.parametrize(
    "frase",
    [
        # §4.1: recepção síncrona sem lote (não há recibo a consultar).
        "A forma de processamento do serviço de recepção de BP-e é síncrona sem a formação de lotes.",
        # §3.6: os eventos do emitente que o MOC lista.
        "110111 Cancelamento",
        "110116 Alteração de Poltrona",
        # §8.5: protocolo de 15 dígitos.
        "10 posições numéricas sequenciais no ano.",
        # §12: prazo da contingência off-line.
        "o final do primeiro dia útil subsequente contado a partir de sua emissão",
        # §12.2: contingência com tpEmis 2 e o sign no QR Code.
        "Alterar XML do BP-e com tpEmis = 2 (Contingência Off-line)",
    ],
)
def test_frases_do_moc_que_o_codigo_cita(frase: str) -> None:
    assert frase in _texto_pdf(MOC)


def test_frases_do_anexo_ii_e_das_nts() -> None:
    anexo = _texto_pdf(INSUMOS / "manuais" / "MOC-BPe-Anexo-II-DABPE-v1.00b.pdf")
    assert "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL" in anexo
    assert "PASSAGEIRO NÃO IDENTIFICADO" in anexo
    nt_004 = _texto_pdf(INSUMOS / "notas-tecnicas" / "BPe-Nota-Tecnica-2026-004-v1.02.pdf")
    assert "Para BPe: vTotDFe = infValorBPe/vBP" in nt_004
    assert "Código do Tipo de Evento: 112140" in nt_004
    nt_006 = _texto_pdf(BAIXADOS / "BPe-Nota-Tecnica-2026-006-v1.00.pdf")
    assert "(tpEvento = 110130)" in nt_006 and "110131" in nt_006


@pytest.mark.parametrize(
    ("modelo", "var"),
    [
        (ModeloV2.BPE, variante.COMUM),
        (ModeloV2.BPE_TM, variante.TM),
        (ModeloV2.BPE_TA, variante.TA),
    ],
)
def test_registro_de_eventos_do_motor_e_do_contrato_v2_sao_o_mesmo(modelo, var) -> None:
    """O catálogo do v2 de cada variante é o registro do motor filtrado pelos eventos que a fonte permite a ela."""
    do_contrato = {(e.tipo, e.codigo, e.implementado) for e in MODELOS[modelo].eventos}
    do_motor = {(t.tipo, t.codigo, t.disponivel) for t in evento.TIPOS if t.tipo in var.eventos}
    assert do_contrato == do_motor
    # O que a variante veda ou deixa pendente nunca está no catálogo do contrato dela.
    assert not {e.tipo for e in MODELOS[modelo].eventos} & (set(var.vedados) | set(var.pendentes))


def test_eventos_da_nt_2026_006_declarados_sem_xsd() -> None:
    for tipo in ("confirmacao_embarque", "cancelamento_confirmacao_embarque"):
        definicao = evento.POR_TIPO[tipo]
        assert definicao.xsd is None and definicao.pendencia == "XSD da NT 2026.006"
        assert not definicao.disponivel
    assert evento.POR_TIPO["excesso_bagagem"].codigo == "110117"


def test_codigos_dos_eventos_novos_estao_nas_nts() -> None:
    bagagem = _texto_pdf(NTS / "BPe_NT-2020.001-Evento-Excesso-Bagagem_v1.01.pdf")
    assert "Código do Tipo de Evento: 110117" in bagagem
    assert "Verificar se o nSeqEvento é maior que o valor permitido (=99)" in bagagem
    assert "BP-e possui evento de não embarque" in bagagem
    vinculo = _texto_pdf(INSUMOS / "notas-tecnicas" / "BP-e-NT-BP-e-NT-2026-001-RTC-v1.01.pdf")
    assert "Código do Tipo de Evento: 110300" in vinculo and "110301" in vinculo
    assert "06 abril 2026" in vinculo and "04 maio 2026" in vinculo
    servicos = _texto_pdf(NTS / "BPe_Nota_Tecnica_2021_001.pdf")
    assert "10-Cama" in servicos and "11-Micro-ônibus" in servicos
    assert {"2": date(2026, 4, 6), "1": date(2026, 5, 4)} == evento.VIGENCIA_VINCULACAO


URL_A = "https://a/BPeRecepcao"
QR = "<tr><td></td><td>QRCode</td><td></td><td>https://a/bpe/qrcode</td></tr>"


def _linha(rotulo: str, versao: str, url: str, vazia: str = "\n") -> str:
    return f"<tr><td>{vazia}</td><td>{rotulo} </td><td>{versao} </td><td>{url}</td></tr>"


def _pagina(*tabelas: tuple[str, list[str]]) -> bytes:
    corpo = "".join(
        f"<table><caption><strong>{caption}</strong></caption><tbody>"
        f"<tr><th></th><th>Serviço</th><th>Versão</th><th>URL</th></tr>{''.join(linhas)}</tbody></table>"
        for caption, linhas in tabelas
    )
    return f'<html><body><div class="artigo__texto">{corpo}</div></body></html>'.encode()


class TestServicosOficiais:
    def test_fonte_e_dado_extraido(self) -> None:
        entrada = next(f for f in _manifesto()["fontes"] if f["id"] == "F-SVRS-BPE-SERVICOS")
        assert entrada["sha256"] == bpe_svrs.SHA256 and entrada["arquivo"] == bpe_svrs.ARQUIVO
        assert b"\r\n" in (RAIZ / bpe_svrs.ARQUIVO).read_bytes(), "a página foi baixada com CRLF"
        assert bpe_svrs.main(["--check"]) == 0

    def test_autorizadores_ufs_e_anomalias_da_pagina(self) -> None:
        dado = json.loads(bpe_svrs.DESTINO_SERVICOS.read_text(encoding="utf-8"))

        assert dado["uf_autorizador"] == {
            "MG": "MG",
            "MS": "MS",
            "MT": "MT",
            "PR": "PR",
            "RS": "SVRS",
            "SP": "SP",
        }
        assert sorted(dado["somente_qrcode"]) == ["SEFAZ Paraíba"]
        motivos = {(a["autorizador"], a["ambiente"], a["rotulo"]) for a in dado["anomalias"]}
        assert motivos == {
            ("MG", "2", "BPeStatusServico"),
            ("MG", "2", "BPeConsulta"),
            ("MS", "2", "BPeConsulta"),
            ("MT", "1", "BPeRecepcao"),
        }
        # Nenhum endereço anômalo virou endpoint.
        linhas = json.loads(bpe_svrs.DESTINO_ENDPOINTS.read_text(encoding="utf-8"))
        catalogadas = {(linha["autorizador"], linha["ambiente"], linha["url"]) for linha in linhas}
        assert not catalogadas & {
            (a["autorizador"], a["ambiente"], a["url"]) for a in dado["anomalias"]
        }
        assert len(linhas) == 50 and {linha["modelo"] for linha in linhas} == {"63"}
        assert {
            "uf": "RS",
            "modelo": "63",
            "ambiente": "2",
            "servico": "BPeRecepcao",
            "url": "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeRecepcao/bpeRecepcao.asmx",
            "versao_soap": "1.2",
            "fonte_url": "https://dfe-portal.svrs.rs.gov.br/Bpe/Servicos",
            "autorizador": "SVRS",
        } in linhas

    @pytest.mark.parametrize(
        ("pagina", "mensagem"),
        [
            (b"<html><body></body></html>", "nenhuma tabela"),
            (
                b'<html><body><div class="artigo__texto"><table><tbody></tbody></table></div></body></html>',
                "caption única",
            ),
        ],
    )
    def test_pagina_sem_tabelas_ou_sem_caption(self, pagina: bytes, mensagem: str) -> None:
        with pytest.raises(ErroExtracao, match=mensagem):
            bpe_svrs.extrair_de_bytes(pagina)

    @pytest.mark.parametrize(
        ("caption", "linhas", "mensagem"),
        [
            ("Outra coisa - Produção", [QR], "caption fora do formato"),
            ("SEFAZ Teste (MG) - Produção", [], "sem URL de QR Code"),
            ("SEFAZ Teste (MG) - Produção", ["<tr><td></td><td>BPeRecepcao</td></tr>"], "2 célula"),
            (
                "SEFAZ Teste (MG) - Produção",
                [_linha("BPeRecepcao", "1.00", URL_A, "x")],
                "deveria ser vazia",
            ),
            (
                "SEFAZ Teste (MG) - Produção",
                [QR, _linha("BPeOutro", "1.00", URL_A)],
                "fora da lista",
            ),
            (
                "SEFAZ Teste (MG) - Produção",
                [QR, _linha("BPeRecepcao", "2.00", URL_A)],
                "fora da lista",
            ),
            ("SEFAZ Teste (MG) - Produção", [QR, QR], "QR Code repetida"),
            (
                "SEFAZ Teste (MG) - Produção",
                [QR, _linha("BPeRecepcao", "1.00", URL_A), _linha("BPeRecepcao", "1.00", URL_A)],
                "repetido",
            ),
            (
                "SEFAZ Teste (MG) - Produção",
                [
                    QR,
                    _linha("BPeRecepcao", "1.00", URL_A),
                    _linha("BPeConsulta", "1.00", "https://b/BPeConsulta"),
                ],
                "maioria estrita",
            ),
            (
                "SEFAZ Paraíba (QR Code) - Produção",
                [QR, _linha("BPeRecepcao", "1.00", URL_A)],
                "só de QR Code",
            ),
            ("SEFAZ Teste (MG) - Produção", [QR], "sem os dois ambientes"),
        ],
    )
    def test_formato_estrito(self, caption: str, linhas: list[str], mensagem: str) -> None:
        with pytest.raises(ErroExtracao, match=mensagem):
            bpe_svrs.extrair_de_bytes(_pagina((caption, linhas)))

    def test_autorizador_repetido_e_uf_em_dois_autorizadores(self) -> None:
        producao = ("SEFAZ Teste (MG) - Produção", [QR])
        with pytest.raises(ErroExtracao, match="repetido"):
            bpe_svrs.extrair_de_bytes(_pagina(producao, producao))
        a = [(f"SEFAZ A (MG/AAA) - {amb}", [QR]) for amb in ("Produção", "Homologação")]
        b = [(f"SEFAZ B (MG/BBB) - {amb}", [QR]) for amb in ("Produção", "Homologação")]
        assert bpe_svrs.extrair_de_bytes(_pagina(*a))["uf_autorizador"] == {"MG": "AAA"}
        with pytest.raises(ErroExtracao, match="dois autorizadores"):
            bpe_svrs.extrair_de_bytes(_pagina(*a, *b))

    def test_url_fora_de_https_e_caminho_sem_servico_viram_anomalia(self) -> None:
        linhas = [
            QR,
            _linha("BPeRecepcao", "1.00", "http://a/BPeRecepcao"),
            _linha("BPeConsulta", "1.00", "https://a/ws/nada.asmx"),
            _linha("BPeStatusServico", "1.00", "https://a/ws/BPeStatusServico.asmx"),
        ]
        dado = bpe_svrs.extrair_de_bytes(
            _pagina(("SEFAZ T (MG) - Produção", linhas), ("SEFAZ T (MG) - Homologação", [QR]))
        )
        assert [a["motivo"] for a in dado["anomalias"]] == [
            "URL malformada ou fora de https",
            "o caminho da URL é de nenhum serviço",
        ]
        assert dado["autorizadores"]["MG"]["ambientes"]["1"]["servicos"] == {
            "BPeStatusServico": "https://a/ws/BPeStatusServico.asmx"
        }


def test_linhas_extraidas_passam_no_importador_do_catalogo() -> None:
    from app.catalogo import validar_lote

    validas, erros = validar_lote(
        json.loads(bpe_svrs.DESTINO_ENDPOINTS.read_text(encoding="utf-8"))
    )

    assert erros == [] and len(validas) == 50


def test_tipos_transmitidos_cabem_no_pedido_de_evento_do_v2() -> None:
    """`EventoV2In.tipo` e `eventos_v2.tipo` têm 30 caracteres: tipo maior nunca chegaria pela /v2."""
    assert all(len(t.tipo) <= 30 for t in evento.TIPOS if t.disponivel)


def test_catalogo_tem_a_recepcao_do_tm_so_em_mg_e_svrs_e_a_do_ta_so_na_svrs() -> None:
    """A página oficial de serviços: `BPeRecepcaoTM` em MG e SVRS, `BPeRecepcaoTA` só na SVRS (ADR 0043 §4)."""
    linhas = json.loads(bpe_svrs.DESTINO_ENDPOINTS.read_text(encoding="utf-8"))
    por_servico: dict[str, set[tuple[str, str]]] = {}
    for linha in linhas:
        por_servico.setdefault(linha["servico"], set()).add((linha["uf"], linha["ambiente"]))
    assert por_servico["BPeRecepcaoTM"] == {("MG", "1"), ("MG", "2"), ("RS", "1"), ("RS", "2")}
    assert por_servico["BPeRecepcaoTA"] == {("RS", "1"), ("RS", "2")}
    tm_rs = next(
        linha for linha in linhas if (linha["uf"], linha["servico"]) == ("RS", "BPeRecepcaoTM")
    )
    assert tm_rs["url"].endswith("bpeRecepcaoTM.asmx")
