"""Testes golden das representações impressas: DANFE A4, DANFE NFC-e, DACTE e DAMDFE.

O DANFSe tem oráculos próprios (`tests/danfse_oracle/` e o gerador oficial da Receita em
`tests/test_danfse_oraculo_oficial.py`) e não entra aqui.

O que cada teste prova
----------------------
* **golden**: o texto extraído do PDF (não os bytes) é igual ao arquivo versionado em
  `tests/fixtures/golden/<documento>.txt`.
* **campos exigidos**: trechos conferidos um a um contra o manual oficial, escritos no próprio teste.
  Existem porque um golden regravado às cegas aceitaria qualquer coisa; estes não.
* **paginação**: DANFE, DACTE e DAMDFE continuam em nova folha, com cabeçalho repetido e
  "FOLHA n/N"; nenhum item nem chave some, e nada é desenhado fora da área útil (a posição de cada
  texto é lida do PDF).
* **QR Code**: o desenhado no PDF é pixel a pixel o do campo do XML autorizado; nenhuma URL é montada.
* **marca de sem valor fiscal**: ambiente de homologação, documento sem protocolo ou com uso não
  autorizado nunca sai sem ela, nem pelo gerador nem pela rota HTTP.

De onde vem a lista de campos (manuais em `projects/open_notas_br/`)
--------------------------------------------------------------------
* DANFE A4: `nfe/manuais/Anexo-II-Manual-Especificaes-Tcnicas-Danfe-Cdigo-Barras.pdf` (MOC 7.0
  Anexo II): 3 (frase "SEM VALOR FISCAL" em homologação), 3.1.1 (chave em onze blocos de quatro),
  3.1.3 (emitente: nome, endereço completo, telefone), 3.1.7 (colunas do quadro de produtos que não
  podem ser suprimidas e infAdProd sob o item), 3.1.8 (informações complementares), 3.5 e 3.10.2
  (folhas adicionais e "FOLHA n/N"), 3.8.2 (todos os campos do leiaute paisagem), 3.9.1 (protocolo com
  data e hora e mensagem de consulta de autenticidade), 3.10.5 (ICMS desonerado em infCpl).
* DANFE NFC-e: `nfe/manuais/Especif-DANFE-NFC-e-e-Qr-Code-Verso-6.0.pdf` (v6.0): 3.1.1 a 3.1.8
  (cabeçalho, itens, totais, consulta pela chave em onze blocos com a URL do XML, QR Code, consumidor,
  protocolo com data e hora, texto de homologação e de contingência) e
  `Especif-da-Contingncia-Offline-para-NFC-e-verso-2.0.pdf` (item 2: contingência off-line, `tpEmis`
  9, informação impressa no DANFE NFC-e).
* DACTE: `cte/manuais/CTe-Anexo-II-Especif-DACTE.pdf` (MOC CT-e 4.00 Anexo II): 2.4 (chave em onze
  blocos), 2.6 (emitente com telefone), 2.12 (folhas adicionais), 2.19.1 (URL, protocolo com data e
  hora, QR Code), 2.20 (texto de homologação) e o capítulo 3 (correlação campo do XML x campo do
  DACTE: tomador `toma3` "pegar estes campos da pessoa referenciada", CST/base/alíquota/valor/%
  redução do ICMS por variante, tipo do CT-e e do serviço).
* DAMDFE: `mdfe/manuais/MDFe-Anexo-II-Especif-DAMDFE.pdf` e `MOC-MDFe-Anexo-II-DAMDFE-v3.00b.docx`
  (MOC MDF-e 3.00b Anexo II): 2.1 (protocolo de autorização), 2.3 (QR Code `qrCodMDFe`), 2.5 (texto
  de homologação) e a figura 2.7.1 (modelo rodoviário: emitente com RNTRC, modelo/série/número/
  emissão, FL n/N, UF carregamento e descarregamento, quantidade de CT-e e NF-e, peso total,
  protocolo com data, chave, veículo com placa e RNTRC — tração e reboques —, condutor com CPF e nome,
  vale-pedágio com responsável, fornecedor e número do comprovante, observações). Os quadros do DAMDFE
  só existem como imagem no anexo (conferida em `word/media/image9.png` do .docx); o que o texto do
  anexo não enumera foi conferido contra o XSD 3.00b (`src/notasbr/schemas/mdfe-3.00`). Seguro e
  produto predominante não estão na figura 2.7.1 e não são impressos.
* Marca para `cStat` fora de autorizado: o manual do DANFE NFC-e 6.0 (tabela de mensagens da consulta
  pública, códigos 240 e 241) chama a nota cancelada ou denegada de "Documento Inválido - Sem Valor
  Fiscal". Os anexos de DANFE, DACTE e DAMDFE não definem texto impresso para esse caso.

Regeneração do golden
---------------------
Desligada por padrão. Para regravar depois de uma mudança **intencional** de leiaute::

    NOTASBR_REGENERAR_GOLDEN=1 pytest tests/test_golden_representacoes.py -k golden --no-cov

Os testes regravados são pulados (nunca passam em silêncio). Revise o diff do `.txt` antes de
commitar. Com `CI` definida a variável é recusada.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from typing import Any

import pytest
import segno
from app.danfe import gerar
from app.danfe.comum import chave_em_blocos
from PIL import Image
from pypdf import PdfReader
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests.construir import com_campo, sem_campo
from tests.golden_documentos import (
    QR_MDFE,
    URL_CONSULTA_NFCE,
    cte_dacte,
    cteos_dacte_os,
    mdfe_damdfe,
    nfce_cupom,
    nfe_danfe,
)
from tests.golden_pdf import colapsar, conferir_golden, texto_normalizado
from tests.impressos_comum import defeitos_de_desenho, ler_paginas


@dataclass(frozen=True)
class Caso:
    """Um documento sob teste: como gerar, onde estão `tpAmb` e `cStat` e o texto de homologação."""

    nome: str
    documento: str
    formato: str
    construir: Callable[..., bytes]
    caminho_ambiente: str
    caminho_status: str
    texto_homologacao: str


# Os textos vêm dos manuais e ficam escritos aqui, à parte do código do gerador: se o gerador
# mudasse a frase, este teste reprovaria em vez de acompanhar.
CASOS = [
    Caso(
        "danfe_a4",
        "nfe",
        "danfe",
        nfe_danfe,
        "NFe/infNFe/ide/tpAmb",
        "protNFe/infProt/cStat",
        "EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # MOC 7.0 Anexo II, item 3
    ),
    Caso(
        "danfce",
        "nfce",
        "cupom",
        nfce_cupom,
        "NFe/infNFe/ide/tpAmb",
        "protNFe/infProt/cStat",
        "EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # DANFE NFC-e 6.0, 3.1.8
    ),
    Caso(
        "dacte",
        "cte",
        "dacte",
        cte_dacte,
        "CTe/infCte/ide/tpAmb",
        "protCTe/infProt/cStat",
        "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # MOC CT-e 4.00 Anexo II, 2.20
    ),
    Caso(
        "damdfe",
        "mdfe",
        "damdfe",
        mdfe_damdfe,
        "MDFe/infMDFe/ide/tpAmb",
        "protMDFe/infProt/cStat",
        "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # MOC MDF-e 3.00b Anexo II, 2.5
    ),
    Caso(
        "dacte_os",
        "cteos",
        "dacte_os",
        cteos_dacte_os,
        "CTeOS/infCte/ide/tpAmb",
        "protCTe/infProt/cStat",
        # MOC CT-e 4.00 Anexo II, 2.20: o anexo é do DACTE e do DACTE OS (o item 2.2 trata os dois).
        f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {chr(0x2013)} SEM VALOR FISCAL",
    ),
]
POR_NOME = {caso.nome: caso for caso in CASOS}
ID_CASOS = [caso.nome for caso in CASOS]
PAISAGEM = [POR_NOME[nome] for nome in ("dacte", "dacte_os")]
ID_PAISAGEM = [caso.nome for caso in PAISAGEM]

PROTOCOLO = {
    "danfe_a4": "135250000000001 15/01/2025 10:31:00",
    "danfce": "135250000000001 Data de autorização 15/01/2025 10:31:00",
    "dacte": "135250000000002 20/01/2025 09:05:00",
    "damdfe": "135250000000003 21/01/2025 08:05:00",
    "dacte_os": "152260000000001 26/11/2026 12:00:05",
}
TRAVESSAO = "\u2013"


def texto_do(caso: Caso, xml: bytes) -> str:
    return colapsar(texto_normalizado(gerar(caso.documento, xml, formato=caso.formato)))


def paginas_do(caso: Caso, xml: bytes) -> list[str]:
    pdf = gerar(caso.documento, xml, formato=caso.formato)
    return [colapsar(p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages]


def chave_formatada(xml: bytes) -> str:
    """Chave de acesso em blocos de quatro dígitos, lida do `Id`, sem usar código do gerador."""
    achado = re.search(rb'Id="(?:NFe|CTe|MDFe)(\d{44})"', xml)
    assert achado is not None
    chave = achado.group(1).decode()
    return " ".join(chave[i : i + 4] for i in range(0, 44, 4))


def imagens_do_pdf(pdf: bytes) -> list[Image.Image]:
    """Imagens embutidas no PDF, na ordem das páginas."""
    imagens: list[Image.Image] = []
    for pagina in PdfReader(BytesIO(pdf)).pages:
        imagens.extend(imagem.image for imagem in pagina.images)
    return imagens


def qr_esperado(conteudo: str) -> Image.Image:
    """O QR Code que o gerador deve produzir para `conteudo`, refeito de forma independente."""
    buffer = BytesIO()
    segno.make(conteudo, error="m").save(buffer, kind="png", scale=3, border=1)
    buffer.seek(0)
    return Image.open(buffer)


def mesma_imagem(a: Image.Image, b: Image.Image) -> bool:
    a, b = a.convert("L"), b.convert("L")
    return a.size == b.size and a.tobytes() == b.tobytes()


@dataclass(frozen=True)
class Trecho:
    """Um texto desenhado no PDF, com posição, fonte e corpo lidos do próprio PDF."""

    pagina: int
    texto: str
    x: float
    y: float
    fonte: str
    corpo: float

    @property
    def largura(self) -> float:
        return stringWidth(self.texto, self.fonte, self.corpo)


def trechos_do(pdf: bytes) -> list[Trecho]:
    achados: list[Trecho] = []
    for numero, pagina in enumerate(PdfReader(BytesIO(pdf)).pages, start=1):

        def visitar(texto, cm, tm, fonte, corpo, numero=numero):
            inclinado = abs(tm[0] * cm[1] + tm[1] * cm[3]) > 0.001  # marca d'água
            if texto.strip() and not inclinado:
                achados.append(
                    Trecho(
                        pagina=numero,
                        texto=texto.strip(),
                        x=tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
                        y=tm[4] * cm[1] + tm[5] * cm[3] + cm[5],
                        fonte=str(fonte["/BaseFont"]).lstrip("/"),
                        corpo=float(corpo),
                    )
                )

        pagina.extract_text(visitor_text=visitar)
    return achados


def texto_fora_da_area(pdf: bytes, *, area_util: bool = True) -> list[str]:
    """Trechos desenhados fora da área visível da página (ou da área útil, no A4 paisagem).

    Área útil: o trecho inteiro, medido com a métrica da fonte, cabe até 8 mm da borda direita e
    fica acima de 12 mm do pé da folha; abaixo disso só as linhas do rodapé ("Gerado
    localmente..." ou "Impresso gerado..." e "Campos não encontrados...").
    """
    fora: list[str] = []
    paginas = PdfReader(BytesIO(pdf)).pages
    for trecho in trechos_do(pdf):
        largura = float(paginas[trecho.pagina - 1].mediabox.width)
        altura = float(paginas[trecho.pagina - 1].mediabox.height)
        limite_x = largura - (8 * mm if area_util else 0)
        rodape = trecho.texto.startswith(
            ("Gerado localmente", "Impresso gerado", "Campos não encontrados")
        )
        piso = 0 if (rodape or not area_util) else 12 * mm
        dentro_x = trecho.x >= 0 and trecho.x + trecho.largura <= limite_x + 0.5
        if not (dentro_x and piso <= trecho.y <= altura):
            fora.append(trecho.texto)
    return fora


def sobreposicoes(pdf: bytes) -> list[tuple[str, str]]:
    """Pares de trechos cujas caixas (largura pela métrica da fonte, altura pelo corpo) se cruzam."""
    achados: list[tuple[str, str]] = []
    por_pagina: dict[int, list[Trecho]] = {}
    for trecho in trechos_do(pdf):
        por_pagina.setdefault(trecho.pagina, []).append(trecho)
    for trechos in por_pagina.values():
        for i, a in enumerate(trechos):
            for b in trechos[i + 1 :]:
                dx = min(a.x + a.largura, b.x + b.largura) - max(a.x, b.x)
                y0a, y1a = a.y - 0.22 * a.corpo, a.y + 0.78 * a.corpo
                y0b, y1b = b.y - 0.22 * b.corpo, b.y + 0.78 * b.corpo
                dy = min(y1a, y1b) - max(y0a, y0b)
                if dx > 0.5 and dy > 0.3 * min(a.corpo, b.corpo):
                    achados.append((a.texto, b.texto))
    return achados


# ----------------------------------------------------------------------
# golden
# ----------------------------------------------------------------------
@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_golden_do_texto_do_pdf(caso: Caso) -> None:
    pdf = gerar(caso.documento, caso.construir(), formato=caso.formato)
    assert pdf.startswith(b"%PDF")
    conferir_golden(caso.nome, pdf)


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_geracao_e_deterministica(caso: Caso) -> None:
    xml = caso.construir()
    primeiro = texto_normalizado(gerar(caso.documento, xml, formato=caso.formato))
    segundo = texto_normalizado(gerar(caso.documento, xml, formato=caso.formato))
    assert primeiro == segundo


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_nenhum_texto_fora_da_pagina(caso: Caso) -> None:
    pdf = gerar(caso.documento, caso.construir(), formato=caso.formato)
    assert texto_fora_da_area(pdf, area_util=caso in PAISAGEM) == []


# ----------------------------------------------------------------------
# campos exigidos pelo leiaute oficial
# ----------------------------------------------------------------------
def _campos() -> list[Any]:
    """(caso, trecho esperado, fonte): cada trecho é conferido contra o manual citado."""
    xml_danfe, xml_nfce = nfe_danfe(), nfce_cupom()
    xml_cte, xml_mdfe, xml_cteos = cte_dacte(), mdfe_damdfe(), cteos_dacte_os()
    lista: list[tuple[str, str, str]] = [
        # DANFE A4
        ("danfe_a4", chave_formatada(xml_danfe), "MOC 7.0 Anexo II 3.1.1: chave em 11 blocos"),
        ("danfe_a4", PROTOCOLO["danfe_a4"], "MOC 7.0 Anexo II 3.9.1: protocolo, data e hora"),
        (
            "danfe_a4",
            "Consulta de autenticidade no portal nacional da NF-e www.nfe.fazenda.gov.br/portal "
            "ou no site da Sefaz Autorizadora",
            "3.9.1: campo 1 de conteúdo variável (emissão normal)",
        ),
        (
            "danfe_a4",
            "FOLHA 1/1",
            "3.10.2: número de ordem e total de folhas, inclusive na primeira",
        ),
        ("danfe_a4", "Empresa Exemplo LTDA", "3.1.3 emitente: nome"),
        ("danfe_a4", "Rua Exemplo, 100, Centro", "3.1.3 emitente: endereço"),
        ("danfe_a4", "Sao Paulo/SP CEP 01001-000", "3.1.3 emitente: município, UF, CEP"),
        ("danfe_a4", "Fone/Fax (11) 3333-4444", "3.1.3 emitente: telefone"),
        ("danfe_a4", "11.222.333/0001-81", "3.1.3 emitente: CNPJ"),
        (
            "danfe_a4",
            "INSCRIÇÃO ESTADUAL DO SUBSTITUTO TRIBUTÁRIO 444444444444",
            "3.8.2 C18: IE do substituto tributário",
        ),
        ("danfe_a4", "Cliente Exemplo SA", "destinatário: nome"),
        ("danfe_a4", "FONE / FAX (21) 4444-5555", "3.8.2 E16: fone do destinatário"),
        ("danfe_a4", "0 - ENTRADA 1 - SAÍDA 1", "campo entrada/saída"),
        (
            "danfe_a4",
            "CÓDIGO PRODUTO DESCRIÇÃO DO PRODUTO / SERVIÇO NCM/SH CST CFOP UNID. QUANT. VALOR UNITÁRIO "
            "VALOR TOTAL B. CÁLC. ICMS VALOR ICMS VALOR IPI ALÍQ. ICMS ALÍQ. IPI",
            "3.1.7: colunas que não podem ser suprimidas (código, descrição, NCM, CST, CFOP, "
            "unidade, quantidade, valor unitário e total, base, valor e alíquota do ICMS)",
        ),
        (
            "danfe_a4",
            "2 Produto 2 94036000 000 5102 UN 10 100,00 1.000,00 1.000,00 180,00 18,00",
            "3.1.7 e 3.8.2 N11 a N17: linha do item com CST, base, valor e alíquota do ICMS",
        ),
        (
            "danfe_a4",
            "1.000,00 180,00 18,00 Garantia de 12 meses, lote 77 2 Produto 2",
            "3.1.7: infAdProd impresso logo abaixo do item",
        ),
        ("danfe_a4", "VALOR TOTAL DA NOTA 2.000,00", "totais: valor total da nota"),
        ("danfe_a4", "VALOR DO ICMS 360,00", "totais: valor do ICMS"),
        ("danfe_a4", "Transportes Exemplo LTDA", "transportador: nome"),
        (
            "danfe_a4",
            "ENDEREÇO Rodovia Exemplo km 10",
            "transportador: endereço (transporta/xEnder)",
        ),
        (
            "danfe_a4",
            "MUNICÍPIO Campinas UF SP",
            "transportador: município e UF (transporta/xMun, UF)",
        ),
        ("danfe_a4", "CÓDIGO ANTT 12345678", "3.8.2 X21: código ANTT"),
        ("danfe_a4", "PLACA DO VEÍCULO ABC1D23 UF SP", "3.8.2 X19 e X20: placa e UF do veículo"),
        (
            "danfe_a4",
            "QUANTIDADE 2 ESPÉCIE Caixa MARCA EXEMPLO NUMERAÇÃO A-1",
            "3.8.2 X27 a X30: volumes",
        ),
        (
            "danfe_a4",
            "Fatura Nº 001; valor original 2.000,00; desconto 0,00; valor líquido 2.000,00",
            "3.8.2 Y02: fatura",
        ),
        ("danfe_a4", "001 15/02/2025 1.000,00; 002 15/03/2025 1.000,00", "Obs 1: duplicatas"),
        ("danfe_a4", "INSCRIÇÃO MUNICIPAL 55555", "3.8.2 C19: ISSQN"),
        ("danfe_a4", "VALOR DO ISSQN 15,00", "3.8.2 W20: valor do ISSQN"),
        (
            "danfe_a4",
            "Mercadoria sujeita a regime especial Pedido 4567 - entregar no periodo da manha",
            "3.1.8: infAdFisco e infCpl em informações complementares",
        ),
        # DANFE NFC-e
        ("danfce", "Empresa Exemplo LTDA", "3.1.1 cabeçalho: razão social"),
        ("danfce", "CNPJ 11.222.333/0001-81", "3.1.1 cabeçalho: CNPJ"),
        ("danfce", "Documento Auxiliar da Nota Fiscal de Consumidor Eletrônica", "3.1.1 texto"),
        (
            "danfce",
            "Produto 2 10 UN 3,89 38,90",
            "3.1.2 itens: descrição, qtde, un, unit, total",
        ),
        ("danfce", "Qtde. total de itens 2", "3.1.3: quantidade total de itens"),
        ("danfce", "Valor total R$ 77,80", "3.1.3 valor total"),
        ("danfce", "Dinheiro 77,80", "3.1.3 forma de pagamento e valor pago"),
        (
            "danfce",
            f"Consulte pela Chave de Acesso em {URL_CONSULTA_NFCE}",
            "3.1.4: texto e URL de consulta (infNFeSupl/urlChave)",
        ),
        ("danfce", chave_formatada(xml_nfce), "3.1.4 chave em 11 blocos"),
        ("danfce", "CONSUMIDOR CPF: 111.444.777-35", "3.1.6: rótulo do consumidor"),
        ("danfce", "NFC-e nº 000.000.123", "3.1.7 número"),
        ("danfce", "Série 001", "3.1.7 série"),
        ("danfce", "Série 001 15/01/2025 10:30", "3.1.7 data e hora de emissão"),
        (
            "danfce",
            "Protocolo de autorização: " + PROTOCOLO["danfce"],
            "3.1.7 protocolo e data/hora",
        ),
        # DACTE
        ("dacte", chave_formatada(xml_cte), "MOC CT-e 4.00 Anexo II 2.4: chave em 11 blocos"),
        ("dacte", PROTOCOLO["dacte"], "2.19.1 campo 2 / cap. 3: nProt + dhRecbto"),
        ("dacte", "FL 1/1", "2.12: número de ordem e total de folhas"),
        ("dacte", "Transportadora Exemplo LTDA", "2.6 emitente: nome"),
        ("dacte", "TELEFONE 1155556666", "2.6 emitente: telefone"),
        ("dacte", "MODAL RODOVIÁRIO", "fig. 5.1: modal"),
        ("dacte", "MODELO 57 SÉRIE 1 NÚMERO 456", "fig. 5.1: modelo, série, número"),
        ("dacte", "TIPO DO CT-e 0-Normal", "fig. 5.1: tipo do CT-e (tpCTe)"),
        ("dacte", "TIPO DO SERVIÇO 0-Normal", "fig. 5.1: tipo do serviço (tpServ)"),
        ("dacte", "REMETENTE Remetente Exemplo", "fig. 5.1: remetente"),
        ("dacte", "EXPEDIDOR Expedidor Exemplo", "fig. 5.1: expedidor"),
        ("dacte", "RECEBEDOR Recebedor Exemplo", "fig. 5.1: recebedor"),
        ("dacte", "DESTINATÁRIO Destinatario Exemplo", "fig. 5.1: destinatário"),
        (
            "dacte",
            "TOMADOR DO SERVIÇO Destinatario Exemplo",
            "cap. 3: toma3, da pessoa referenciada",
        ),
        ("dacte", "PRODUTO PREDOMINANTE Mercadoria", "fig. 5.1: produto predominante"),
        ("dacte", "VALOR TOTAL DA CARGA 10.000,00", "fig. 5.1: valor total da carga"),
        ("dacte", "NOME Frete peso VALOR 1.500,00", "fig. 5.1: componentes do valor"),
        ("dacte", "VALOR TOTAL DA PRESTAÇÃO DO SERVIÇO 1.500,00", "fig. 5.1: vTPrest"),
        ("dacte", "VALOR A RECEBER 1.500,00", "fig. 5.1: vRec"),
        (
            "dacte",
            "CLASSIFICAÇÃO TRIBUTÁRIA DO SERVIÇO (CST) 00",
            "fig. 5.1: classificação tributária",
        ),
        ("dacte", "BASE DE CÁLCULO 1.500,00", "fig. 5.1: base de cálculo do ICMS"),
        ("dacte", "VALOR DO ICMS 180,00", "fig. 5.1: valor do ICMS"),
        (
            "dacte",
            chave_em_blocos(re.findall(rb"<chave>(\d{44})<", xml_cte)[0].decode()),
            "cap. 3: documentos originários",
        ),
        # DAMDFE
        ("damdfe", chave_formatada(xml_mdfe), "MOC MDF-e Anexo II fig. 2.7.1: chave em 11 blocos"),
        ("damdfe", PROTOCOLO["damdfe"], "2.1 / fig. 2.7.1: protocolo, data e hora"),
        ("damdfe", "FL 1/1", "fig. 2.7.1: FL n/N"),
        ("damdfe", "Transportadora Exemplo LTDA", "fig. 2.7.1 emitente: razão social"),
        ("damdfe", "RNTRC 12345678", "fig. 2.7.1 emitente: RNTRC (rodo/infANTT/RNTRC)"),
        ("damdfe", "Modelo 58 Série 1 Número 77", "fig. 2.7.1: modelo, série, número"),
        ("damdfe", "21/01/2025 08:00", "fig. 2.7.1: data e hora de emissão"),
        ("damdfe", "UF Carreg. SP", "fig. 2.7.1: UF de carregamento"),
        ("damdfe", "UF Descarreg. RJ", "fig. 2.7.1: UF de descarregamento"),
        ("damdfe", "Qtd. CT-e 1", "fig. 2.7.1: Qtd. CTe"),
        ("damdfe", "Qtd. NF-e 1", "fig. 2.7.1: Qtd. NFe"),
        (
            "damdfe",
            "Placa RNTRC ABC1D23 12345678",
            "fig. 2.7.1 veículo: placa e RNTRC (veicTracao/placa; sem prop, o RNTRC do emitente)",
        ),
        (
            "damdfe",
            "DEF4G56 87654321",
            "fig. 2.7.1 veículo: reboque com placa e RNTRC (veicReboque/placa e prop/RNTRC)",
        ),
        (
            "damdfe",
            "Sao Paulo / SP CEP 01001000",
            "fig. 2.7.1 emitente: município, UF e CEP",
        ),
        ("damdfe", "1-Rodoviário", "XSD 3.00: ide/modal (o leitor antigo lia ide/modTransp)"),
        (
            "damdfe",
            "Carregamento Descarga UFs Sao Paulo Rio de Janeiro MG",
            "XSD 3.00: ide/infPercurso/UFPer",
        ),
        ("damdfe", "1-ETC 8500 25000", "XSD 3.00b: veicTracao/tara e capKG"),
        ("damdfe", "Tipo do transportador", "XSD 3.00: ide/tpTransp (1 ETC, 2 TAC, 3 CTC)"),
        (
            "damdfe",
            "Condutor CPF Nome 111.444.777-35 Condutor Exemplo",
            "fig. 2.7.1 condutor: CPF e nome, nessa ordem (veicTracao/condutor)",
        ),
        (
            "damdfe",
            "11.444.777/0001-61 22.333.444/0001-81 998877",
            "fig. 2.7.1 vale pedágio: responsável CNPJ, fornecedor CNPJ, nº comprovante (disp/CNPJPg, CNPJForn, "
            "nCompra)",
        ),
        (
            "damdfe",
            "CT-e - 3525 0111 2223 3300 0181 5700 1000 0004 5611 2345 6787",
            "documentos vinculados",
        ),
        # DACTE OS: MOC CT-e 4.00 Anexo II, item 4 (correlação XML do CT-e OS x DACTE OS)
        ("dacte_os", chave_formatada(xml_cteos), "2.4 e item 4: chave (Id de infCte) em 11 blocos"),
        ("dacte_os", PROTOCOLO["dacte_os"], "item 4: nProt + dhRecbto de infProt"),
        ("dacte_os", "FOLHA 01/", "2.12: número de ordem e total de folhas"),
        ("dacte_os", "NOME/RAZÃO SOCIAL TRANSPORTADORA TESTE", "item 4 emitente: xNome"),
        ("dacte_os", "CNPJ 11.222.333/0001-81", "item 4 emitente: CNPJ"),
        ("dacte_os", "INSCRIÇÃO ESTADUAL 123456789", "item 4 emitente: IE"),
        ("dacte_os", "ENDEREÇO RUA A, 100", "item 4 emitente: xLgr - nro - xCpl"),
        ("dacte_os", "BAIRRO CENTRO", "item 4 emitente: xBairro"),
        ("dacte_os", "MUNICÍPIO/UF GOIANIA/GO", "item 4 emitente: xMun e UF"),
        ("dacte_os", "CEP 74000000", "item 4 emitente: CEP"),
        ("dacte_os", "TELEFONE 6233334444", "item 4 emitente: fone"),
        ("dacte_os", "Modal 01-Rodoviário", "item 4: modal"),
        ("dacte_os", "CT-e OS 1 Série 1 Modelo 67", "item 4: nCT, serie, mod"),
        ("dacte_os", "26/11/2026 12:00", "item 4: dhEmi"),
        ("dacte_os", "TIPO DO CT-e 0-Normal", "item 4: tpCTe"),
        ("dacte_os", "TIPO DO SERVIÇO 6-Transporte de Pessoas", "item 4: tpServ"),
        (
            "dacte_os",
            "CFOP - NATUREZA DA OPERAÇÃO 6357 - PRESTACAO DE SERVICO DE TRANSPORTE DE PESSOAS",
            "item 4: CFOP - natOp",
        ),
        ("dacte_os", "INÍCIO DA PRESTAÇÃO GO - GOIANIA", "item 4: UFIni - xMunIni"),
        ("dacte_os", "PERCURSO DO VEÍCULO GO", "item 4: UFPer de infPercurso"),
        (
            "dacte_os",
            "TÉRMINO DA PRESTAÇÃO DF - 5300108 - BRASILIA",
            "item 4: UFFim - cMunFim - xMunFim",
        ),
        ("dacte_os", "TOMADOR TOMADOR TESTE", "item 4 tomador: xNome"),
        ("dacte_os", "ENDEREÇO RUA A, 100, CENTRO", "item 4 tomador: xLgr - nro - xCpl - xBairro"),
        ("dacte_os", "FONE 6155556666", "item 4 tomador: fone"),
        ("dacte_os", "DESCRIÇÃO DO SERVIÇO PRESTADO FRETAMENTO EVENTUAL", "item 4: xDescServ"),
        ("dacte_os", "QUANTIDADE 40.0000", "item 4: qCarga"),
        ("dacte_os", "FRETAMENTO 1.000,00", "item 4: xNome e vComp de Comp"),
        ("dacte_os", "VALOR TOTAL DO SERVIÇO 1.000,00", "item 4: vTPrest"),
        ("dacte_os", "VALOR A RECEBER 1.000,00", "item 4: vRec"),
        ("dacte_os", "CLASSIFICAÇÃO TRIBUTÁRIA (CST) 00", "item 4: CST em ICMS"),
        ("dacte_os", "BASE DE CÁLCULO 1.000,00", "item 4: vBC em ICMS"),
        ("dacte_os", "ALÍQUOTA DO ICMS 12.00", "item 4: pICMS em ICMS"),
        ("dacte_os", "VALOR DO ICMS 120,00", "item 4: vICMS em ICMS"),
        (
            "dacte_os",
            "OBSERVAÇÕES Fretamento eventual com parada em Anapolis",
            "item 4: xObs de compl",
        ),
        ("dacte_os", "RESPONSÁVEL 4-Emitente do CT-e", "item 4: respSeg de seg"),
        ("dacte_os", "NOME DA SEGURADORA Seguradora Exemplo", "item 4: xSeg de seg"),
        ("dacte_os", "NÚMERO DA APÓLICE 998877", "item 4: nApol de seg"),
        ("dacte_os", "TAF 123456789012", "item 4: TAF de rodoOS"),
        ("dacte_os", "PLACA DO VEÍCULO ABC1D23", "item 4: placa em veic"),
        ("dacte_os", "RENAVAM DO VEÍCULO 12345678901", "item 4: RENAVAM em veic"),
        ("dacte_os", "CPF/CNPJ DO PROPRIETÁRIO 11.444.777/0001-61", "item 4: CNPJ de prop"),
        ("dacte_os", "TAF DO PROPRIETÁRIO 210987654321", "item 4: TAF de prop"),
        ("dacte_os", "USO EXCLUSIVO DO EMISSOR ObsCont exemplo", "item 4: xTexto em ObsCont"),
        ("dacte_os", "RESERVADO AO FISCO ObsFisco exemplo", "item 4: xTexto em ObsFisco"),
    ]
    return [
        pytest.param(nome, trecho, fonte, id=f"{nome}-{indice}")
        for indice, (nome, trecho, fonte) in enumerate(lista)
    ]


@pytest.mark.parametrize(("nome", "trecho", "fonte"), _campos())
def test_campo_exigido_pelo_leiaute(nome: str, trecho: str, fonte: str) -> None:
    caso = POR_NOME[nome]
    corpo = texto_do(caso, caso.construir())
    assert colapsar(trecho) in corpo, f"{fonte}: '{trecho}' não está no PDF"


# ----------------------------------------------------------------------
# fontes e corpos mínimos
# ----------------------------------------------------------------------
# MOC 7.0 Anexo II, item 3.7: "Todos os caracteres deverão estar impressos na fonte Times New Roman
# ou na fonte Courier New". Os nomes abaixo são as fontes-base do PDF equivalentes (não exigem
# arquivo de fonte embutido). Os anexos do DANFE NFC-e 6.0 (itens 3.1.1 a 3.1.8), do DACTE (itens
# 2.13 a 2.16) e do DAMDFE (item 2.6) não fixam fonte nem corpo: esses documentos ficam como
# estavam (Helvetica) e só a ausência de fonte embutida é conferida.
FONTES_DO_DANFE = {
    "Times-Roman",
    "Times-Bold",
    "Times-Italic",
    "Times-BoldItalic",
    "Courier",
    "Courier-Bold",
    "Courier-Oblique",
    "Courier-BoldOblique",
}


def _danfe_a4() -> bytes:
    return gerar("nfe", nfe_danfe(), formato="danfe")


def _danfe_simplificado() -> bytes:
    from tests.construir import nfe

    return gerar("nfe", nfe(), formato="danfe_simplificado")


@pytest.mark.parametrize("gerador", [_danfe_a4, _danfe_simplificado])
def test_danfe_so_usa_as_fontes_do_manual(gerador: Callable[[], bytes]) -> None:
    usadas = {t.fonte for t in trechos_do(gerador())}
    assert usadas, "o teste precisa enxergar as fontes"
    assert usadas <= FONTES_DO_DANFE, f"fontes fora do item 3.7: {usadas - FONTES_DO_DANFE}"


def test_danfe_a4_respeita_os_corpos_minimos_do_item_3_7() -> None:
    trechos = trechos_do(_danfe_a4())
    assert min(t.corpo for t in trechos) >= 5, "3.7.1 a 3.7.3: título e rótulo de coluna, 5 pt"

    def corpo_de(prefixo: str, *, negrito: bool) -> float:
        achados = [t for t in trechos if t.texto.startswith(prefixo)]
        assert achados, prefixo
        assert all(t.fonte.endswith("Bold") == negrito for t in achados), prefixo
        return min(t.corpo for t in achados)

    assert (
        min(t.corpo for t in trechos if t.texto == "DANFE" and t.fonte.endswith("Bold")) >= 12
    )  # 3.7.4: descrição "DANFE", 12 pt em negrito
    for prefixo in ("Nº 000.000.123", "SÉRIE", "FOLHA"):  # 3.7.4: série, número, operação e folha
        assert corpo_de(prefixo, negrito=True) >= 10
    assert corpo_de("DOCUMENTO AUXILIAR", negrito=False) >= 8  # 3.7.4
    assert corpo_de("3525 0111", negrito=True) >= 10  # 3.7.5: chave de acesso em negrito
    emitente = [t for t in trechos if t.texto == "Empresa Exemplo LTDA"]
    assert emitente and all(t.fonte.endswith("Bold") and t.corpo >= 12 for t in emitente)  # 3.7.6
    cliente = [t for t in trechos if t.texto == "Cliente Exemplo SA"]
    assert cliente and all(t.corpo >= 10 for t in cliente)  # 3.7.9: demais campos, 10 pt
    produto = [t for t in trechos if t.texto == "Produto 1"]
    assert produto and all(t.corpo >= 6 for t in produto)  # 3.7.7: quadro de produtos


def test_danfe_simplificado_respeita_o_minimo_de_6_pt() -> None:
    assert min(t.corpo for t in trechos_do(_danfe_simplificado())) >= 6  # 3.11.3


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_nenhum_documento_embute_arquivo_de_fonte(caso: Caso) -> None:
    pdf = gerar(caso.documento, caso.construir(), formato=caso.formato)
    assert b"/FontFile" not in pdf
    assert {t.fonte for t in trechos_do(pdf)} <= {
        "Helvetica",
        "Helvetica-Bold",
        "Helvetica-Oblique",
        *FONTES_DO_DANFE,
    }


# ----------------------------------------------------------------------
# sobreposição de texto (com a métrica da fonte de cada documento)
# ----------------------------------------------------------------------
@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
@pytest.mark.parametrize("variante", ["producao", "homologacao_sem_protocolo", "nao_autorizado"])
def test_nenhum_texto_se_sobrepoe(caso: Caso, variante: str) -> None:
    if variante == "producao":
        xml = caso.construir()
    elif variante == "homologacao_sem_protocolo":
        xml = caso.construir(tp_amb="2", com_protocolo=False)
    else:
        xml = com_campo(caso.construir(), caso.caminho_status, "110")
    assert sobreposicoes(gerar(caso.documento, xml, formato=caso.formato)) == []


def test_detector_de_sobreposicao_enxerga_texto_sobreposto() -> None:
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(200, 100))
    pdf.setFont("Times-Roman", 10)
    pdf.drawString(10, 50, "primeiro texto")
    pdf.drawString(30, 51, "segundo texto")
    pdf.drawString(10, 20, "linha separada")
    pdf.showPage()
    pdf.save()
    assert sobreposicoes(buffer.getvalue()) == [("primeiro texto", "segundo texto")]


@pytest.mark.parametrize("itens", [1, 7, 30, 120])
def test_danfe_paginado_nao_tem_texto_sobreposto(itens: int) -> None:
    assert sobreposicoes(gerar("nfe", nfe_danfe(itens=itens), formato="danfe")) == []


@pytest.mark.parametrize("quantidade", [1, 4, 20, 200])
def test_listas_de_chaves_nao_tem_texto_sobreposto(quantidade: int) -> None:
    assert sobreposicoes(gerar("cte", cte_dacte(chaves_nfe=quantidade), formato="dacte")) == []
    xml = mdfe_damdfe(chaves_cte=quantidade, chaves_nfe=quantidade)
    assert sobreposicoes(gerar("mdfe", xml, formato="damdfe")) == []


# ----------------------------------------------------------------------
# QR Code: sempre o do campo do XML autorizado
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("danfce", None),
        ("dacte", None),
        ("damdfe", QR_MDFE),
        ("dacte_os", None),
    ],
)
def test_qr_code_e_o_do_campo_do_xml(nome: str, esperado: str | None) -> None:
    from lxml import etree

    caso = POR_NOME[nome]
    xml = caso.construir()
    pdf = gerar(caso.documento, xml, formato=caso.formato)
    if esperado is None:  # NFC-e, CT-e e CT-e OS: o conteúdo traz a chave e o ambiente, lido do XML
        esperado = next(
            e.text
            for e in etree.fromstring(xml).iter()
            if etree.QName(e).localname in ("qrCode", "qrCodCTe")
        )
    imagens = imagens_do_pdf(pdf)
    assert len(imagens) == 1
    assert mesma_imagem(imagens[0], qr_esperado(esperado))
    assert not mesma_imagem(imagens[0], qr_esperado(esperado + "x")), "o teste distingue conteúdos"


@pytest.mark.parametrize(
    ("nome", "suplemento"),
    [("dacte_os", "CTeOS/infCTeSupl")],
)
def test_sem_qr_no_xml_o_pdf_sai_sem_qr_e_diz_por_que(nome: str, suplemento: str) -> None:
    caso = POR_NOME[nome]
    xml = sem_campo(caso.construir(), suplemento)
    assert b"qrCod" not in xml
    pdf = gerar(caso.documento, xml, formato=caso.formato)
    assert imagens_do_pdf(pdf) == []
    assert "QR CODE não presente no XML autorizado" in colapsar(texto_normalizado(pdf))


def test_nfce_sem_qr_no_xml_avisa_que_falta() -> None:
    caso = POR_NOME["danfce"]
    xml = nfce_cupom(com_qr=False)
    assert imagens_do_pdf(gerar("nfce", xml, formato="cupom")) == []
    assert "QR Code não presente no XML autorizado" in texto_do(caso, xml)
    assert "QR Code não presente" not in texto_do(caso, nfce_cupom())


# ----------------------------------------------------------------------
# DANFE A4: paginação (itens 3.5 e 3.10.2 do Anexo II)
# ----------------------------------------------------------------------
@pytest.mark.parametrize("itens", [1, 7, 30, 120])
def test_danfe_pagina_sem_perder_item_nem_sair_da_area(itens: int) -> None:
    xml = nfe_danfe(itens=itens)
    pdf = gerar("nfe", xml, formato="danfe")
    assert not any(defeitos_de_desenho(folha, margem=5) for folha in ler_paginas(pdf))

    paginas = [colapsar(p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages]
    total = len(paginas)
    for numero in range(1, itens + 1):
        achados = sum(len(re.findall(rf"\bProduto {numero}\b", pagina)) for pagina in paginas)
        assert achados == 1, f"item {numero} deveria aparecer uma vez, apareceu {achados}"
    for ordem, pagina in enumerate(paginas, start=1):
        assert f"FOLHA {ordem}/{total}" in pagina
        assert chave_formatada(xml) in pagina, "chave repetida em cada folha"
        assert "Consulta de autenticidade" in pagina
        com_itens = re.search(r"\bProduto \d+\b", pagina) is not None
        assert ("NCM/SH" in pagina) is com_itens, "cabeçalho do quadro em cada folha com itens"
    assert total >= 1


def test_danfe_com_120_itens_usa_varias_folhas_e_cada_uma_repete_o_emitente() -> None:
    xml = nfe_danfe(itens=120)
    paginas = [
        colapsar(p.extract_text() or "")
        for p in PdfReader(BytesIO(gerar("nfe", xml, formato="danfe"))).pages
    ]
    assert len(paginas) >= 3
    for pagina in paginas[1:]:
        for trecho in (
            "IDENTIFICAÇÃO DO EMITENTE Empresa Exemplo LTDA",
            "NATUREZA DA OPERAÇÃO Venda de mercadoria",
            "SUBSTITUTO TRIBUTÁRIO 444444444444 CNPJ / CPF 11.222.333/0001-81",
        ):
            assert trecho in pagina


def test_descricao_longa_quebra_linha_em_vez_de_cortar() -> None:
    descricao = "Parafuso sextavado zincado de alta resistencia " * 8 + "FIM-DA-DESCRICAO"
    xml = com_campo(nfe_danfe(), "NFe/infNFe/det/prod/xProd", descricao.strip())
    corpo = colapsar(texto_normalizado(gerar("nfe", xml, formato="danfe")))
    assert "FIM-DA-DESCRICAO" in corpo
    (pagina,) = ler_paginas(gerar("nfe", xml, formato="danfe"))
    assert defeitos_de_desenho(pagina, margem=5) == []


def test_danfe_icms_csosn_e_item_sem_grupo_de_icms() -> None:
    xml = nfe_danfe()
    csosn = re.sub(rb"<(\w+:)?CST>00</(\w+:)?CST>", rb"<\1CSOSN>102</\2CSOSN>", xml, count=1)
    corpo = colapsar(texto_normalizado(gerar("nfe", csosn, formato="danfe")))
    assert "CSOSN CFOP" in corpo and "Produto 1 94036000 0102 5102" in corpo

    sem_icms = re.sub(rb"<(\w+:)?ICMS>.*?</(\w+:)?ICMS>", b"", xml, count=1, flags=re.S)
    corpo = colapsar(texto_normalizado(gerar("nfe", sem_icms, formato="danfe")))
    assert "Produto 1 94036000 5102" in corpo, "item sem grupo ICMS sai com as colunas em branco"


def test_danfe_suprime_so_o_quadro_do_issqn() -> None:
    from tests.construir import nfe

    corpo = colapsar(texto_normalizado(gerar("nfe", nfe(), formato="danfe")))
    assert "FATURA / DUPLICATA" in corpo  # fica: leva as formas de pagamento (3.1.6)
    assert "CÁLCULO DO ISSQN" not in corpo  # 3.3.3: pode ser suprimido
    assert "CÓDIGO ANTT PLACA DO VEÍCULO UF" in corpo  # o rótulo do modelo não some


def test_danfe_copia_icms_desonerado_para_as_informacoes_complementares() -> None:
    # MOC 7.0 Anexo II, 3.10.5
    xml = com_campo(nfe_danfe(), "NFe/infNFe/total/ICMSTot/vICMSDeson", "12.50")
    corpo = colapsar(texto_normalizado(gerar("nfe", xml, formato="danfe")))
    assert "Valor do ICMS desonerado: 12,50" in corpo
    ilegivel = com_campo(nfe_danfe(), "NFe/infNFe/total/ICMSTot/vICMSDeson", "abc")
    assert "desonerado" not in texto_normalizado(gerar("nfe", ilegivel, formato="danfe"))


def test_danfe_duplicata_com_data_fora_do_padrao_sai_como_veio() -> None:
    xml = com_campo(nfe_danfe(), "NFe/infNFe/cobr/dup/dVenc", "a vista")
    corpo = colapsar(texto_normalizado(gerar("nfe", xml, formato="danfe")))
    assert "001 a vista 1.000,00" in corpo


# ----------------------------------------------------------------------
# DANFE NFC-e: consumidor, totais, pagamentos
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("consumidor", "esperado"),
    [
        ("cpf", "CONSUMIDOR CPF: 111.444.777-35"),
        ("cnpj", "CONSUMIDOR CNPJ: 11.222.333/0001-81"),
        ("estrangeiro", "CONSUMIDOR Id. Estrangeiro: PASSAPORTE-123"),
        (None, "CONSUMIDOR NÃO IDENTIFICADO"),
    ],
)
def test_nfce_rotulo_do_consumidor(consumidor: str | None, esperado: str) -> None:
    caso = POR_NOME["danfce"]
    assert esperado in texto_do(caso, nfce_cupom(consumidor=consumidor))


def test_nfce_totais_pagamentos_troco_mensagem_fiscal_e_entrega() -> None:
    caso = POR_NOME["danfce"]
    corpo = texto_do(caso, nfce_cupom(extras=True))
    assert "Acréscimos R$ 2,00" in corpo
    assert "Desconto R$ 1,00" in corpo
    assert "Valor a Pagar R$ 77,80" in corpo
    assert "Dinheiro 77,80" in corpo
    assert "PIX 50,00" in corpo, "mais de uma forma de pagamento"
    assert "Troco R$ 0,20" in corpo
    assert "Mensagem fiscal da UF" in corpo
    assert "Consumidor Exemplo" in corpo
    assert "Rua Entrega, 9, Centro, Sao Paulo, SP" in corpo, "entrega em domicílio: nome e endereço"
    padrao = texto_do(caso, nfce_cupom())
    assert "Valor a Pagar" not in padrao and "Acréscimos" not in padrao and "Troco" not in padrao


def test_nfce_valor_de_acrescimo_ilegivel_nao_quebra_a_geracao() -> None:
    xml = com_campo(nfce_cupom(extras=True), "NFe/infNFe/total/ICMSTot/vFrete", "abc")
    assert "Acréscimos" not in texto_do(POR_NOME["danfce"], xml)


def test_nfce_sem_url_de_consulta_no_xml_diz_que_nao_ha() -> None:
    corpo = texto_do(POR_NOME["danfce"], nfce_cupom(com_url=False))
    assert "Consulte pela Chave de Acesso em endereço de consulta não informado no XML" in corpo


def test_nfce_descricao_longa_quebra_linha_em_vez_de_cortar() -> None:
    descricao = "Cafe torrado e moido embalado a vacuo " * 6 + "FIM-DA-DESCRICAO"
    xml = com_campo(nfce_cupom(), "NFe/infNFe/det/prod/xProd", descricao)
    assert "FIM-DA-DESCRICAO" in texto_do(POR_NOME["danfce"], xml)
    pdf = gerar("nfce", xml, formato="cupom")
    assert texto_fora_da_area(pdf, area_util=False) == []


# ----------------------------------------------------------------------
# DACTE: tomador e ICMS
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("toma", "nome_esperado"),
    [
        ("0", "Remetente Exemplo"),
        ("1", "Expedidor Exemplo"),
        ("2", "Recebedor Exemplo"),
        ("3", "Destinatario Exemplo"),
    ],
)
def test_dacte_tomador_toma3_vem_da_pessoa_referenciada(toma: str, nome_esperado: str) -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma3=toma), formato="dacte")))
    assert f"TOMADOR DO SERVIÇO {nome_esperado}" in corpo


def test_dacte_tomador_toma4_usa_os_dados_do_proprio_grupo() -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma4=True), formato="dacte")))
    assert "TOMADOR DO SERVIÇO Tomador Quatro Exemplo" in corpo


@pytest.mark.parametrize("toma3", [None, "9"])
def test_dacte_sem_tomador_definido_diz_que_nao_foi_informado(toma3: str | None) -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma3=toma3), formato="dacte")))
    assert "TOMADOR DO SERVIÇO não informado no CT-e" in corpo


@pytest.mark.parametrize(
    ("icms", "esperados", "ausentes"),
    [
        (
            "ICMS20",
            [
                "CST) 20",
                "BASE DE CÁLCULO 1.350,00",
                "ALÍQUOTA DO ICMS 12,00",
                "VALOR DO ICMS 162,00",
            ],
            [],
        ),
        ("ICMS20", ["% RED. BC. CALC. 10,00"], []),
        ("ICMS45", ["CST) 40 BASE DE CÁLCULO ALÍQUOTA DO ICMS VALOR DO ICMS % RED"], []),
        (
            "ICMS60",
            [
                "CST) 60",
                "BASE DE CÁLCULO 1.500,00",
                "ALÍQUOTA DO ICMS 12,00",
                "VALOR DO ICMS 180,00",
            ],
            [],
        ),
        (
            "ICMSOutraUF",
            ["CST) 90", "BASE DE CÁLCULO 1.425,00", "ALÍQUOTA DO ICMS 7,00", "VALOR DO ICMS 99,75"],
            [],
        ),
        ("ICMSOutraUF", ["% RED. BC. CALC. 5,00"], []),
        # O XSD fixa CST 90 e indSN 1 no ICMSSN; o grupo não tem base.
        ("ICMSSN", ["CST) 90 BASE DE CÁLCULO ALÍQUOTA DO ICMS"], []),
        (None, ["(CST) BASE DE CÁLCULO ALÍQUOTA DO ICMS VALOR DO ICMS % RED"], []),
    ],
)
def test_dacte_icms_de_cada_variante(
    icms: str | None, esperados: list[str], ausentes: list[str]
) -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(icms=icms), formato="dacte")))
    for trecho in esperados:
        assert trecho in corpo
    for trecho in ausentes:
        assert trecho not in corpo


def test_dacte_sem_expedidor_nem_recebedor_dispensa_os_quadros() -> None:
    corpo = colapsar(
        texto_normalizado(gerar("cte", cte_dacte(com_exped_receb=False), formato="dacte"))
    )
    assert "EXPEDIDOR Expedidor" not in corpo and "RECEBEDOR Recebedor" not in corpo


def test_dacte_tipo_desconhecido_sai_como_veio() -> None:
    xml = com_campo(cte_dacte(), "CTe/infCte/ide/tpCTe", "7")
    assert "TIPO DO CT-e 7" in colapsar(texto_normalizado(gerar("cte", xml, formato="dacte")))


# ----------------------------------------------------------------------
# listas de chaves completas, com quebra de linha e de folha
# ----------------------------------------------------------------------
def _chaves(xml: bytes, tag: str) -> list[str]:
    return [m.decode() for m in re.findall(rb"<(?:\w+:)?" + tag.encode() + rb">(\d{44})<", xml)]


@pytest.mark.parametrize("quantidade", [1, 4, 20, 200])
def test_dacte_imprime_todas_as_chaves_de_nfe(quantidade: int) -> None:
    xml = cte_dacte(chaves_nfe=quantidade)
    chaves = _chaves(xml, "chave")
    assert len(chaves) == quantidade
    pdf = gerar("cte", xml, formato="dacte")
    corpo = colapsar(texto_normalizado(pdf))
    for chave in chaves:
        assert corpo.count(chave_em_blocos(chave)) == 1
    assert all(defeitos_de_desenho(folha, margem=4.9) == [] for folha in ler_paginas(pdf))
    if quantidade == 200:
        assert len(PdfReader(BytesIO(pdf)).pages) >= 3


@pytest.mark.parametrize("quantidade", [1, 4, 20, 200])
def test_damdfe_imprime_todas_as_chaves_de_cte_e_de_nfe(quantidade: int) -> None:
    xml = mdfe_damdfe(chaves_cte=quantidade, chaves_nfe=quantidade)
    chaves_cte, chaves_nfe = _chaves(xml, "chCTe"), _chaves(xml, "chNFe")
    assert len(chaves_cte) == len(chaves_nfe) == quantidade
    pdf = gerar("mdfe", xml, formato="damdfe")
    corpo = colapsar(texto_normalizado(pdf))
    for chave in [*chaves_cte, *chaves_nfe]:
        assert corpo.count(chave_em_blocos(chave)) == 1
    assert texto_fora_da_area(pdf) == []


def test_damdfe_com_varios_condutores_lista_todos() -> None:
    corpo = colapsar(texto_normalizado(gerar("mdfe", mdfe_damdfe(condutores=3), formato="damdfe")))
    assert "111.444.777-35 Condutor Exemplo" in corpo
    assert "111.444.777-35 Condutor 2" in corpo
    assert "111.444.777-35 Condutor 3" in corpo


def test_damdfe_ignora_chave_de_nfe_e_condutor_vazios() -> None:
    xml = com_campo(
        mdfe_damdfe(chaves_nfe=1), "MDFe/infMDFe/infDoc/infMunDescarga/infNFe/chNFe", ""
    )
    xml = com_campo(xml, "MDFe/infMDFe/infModal/rodo/veicTracao/condutor/xNome", "")
    corpo = colapsar(texto_normalizado(gerar("mdfe", xml, formato="damdfe")))
    assert "NF-e - " not in corpo
    assert "111.444.777-35" not in corpo


@pytest.mark.parametrize("caso", [POR_NOME["dacte"], POR_NOME["damdfe"]], ids=["dacte", "damdfe"])
def test_documento_longo_repete_cabecalho_e_numera_as_folhas(caso: Caso) -> None:
    quantidade = 300
    xml = (
        cte_dacte(chaves_nfe=quantidade)
        if caso.nome == "dacte"
        else mdfe_damdfe(chaves_cte=quantidade)
    )
    paginas = paginas_do(caso, xml)
    total = len(paginas)
    assert total >= 3
    for ordem, pagina in enumerate(paginas, start=1):
        assert f"FL {ordem}/{total}" in pagina
        assert chave_formatada(xml) in pagina
    for pagina in paginas[1:]:
        rotulo_do_emitente = "IDENTIFICAÇÃO DO EMITENTE " if caso.nome == "dacte" else ""
        assert rotulo_do_emitente + "Transportadora Exemplo LTDA" in pagina


# ----------------------------------------------------------------------
# marca de "sem valor fiscal"
# ----------------------------------------------------------------------
FRASE_BASE = "SEM VALOR FISCAL"
FRASE_SEM_PROTOCOLO = "DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO"
FRASE_INVALIDO = f"DOCUMENTO INVÁLIDO {TRAVESSAO} SEM VALOR FISCAL"


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_producao_autorizada_nao_leva_a_marca(caso: Caso) -> None:
    assert FRASE_BASE not in texto_do(caso, caso.construir())


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_homologacao_sempre_leva_o_texto_do_manual(caso: Caso) -> None:
    corpo = texto_do(caso, caso.construir(tp_amb="2"))
    assert colapsar(caso.texto_homologacao) in corpo
    assert FRASE_SEM_PROTOCOLO not in corpo


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_sem_protocolo_nunca_sai_sem_a_marca(caso: Caso) -> None:
    corpo = texto_do(caso, caso.construir(com_protocolo=False))
    assert FRASE_BASE in corpo
    assert FRASE_SEM_PROTOCOLO in corpo


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_homologacao_sem_protocolo_leva_as_duas_marcas(caso: Caso) -> None:
    corpo = texto_do(caso, caso.construir(tp_amb="2", com_protocolo=False))
    assert colapsar(caso.texto_homologacao) in corpo
    assert FRASE_SEM_PROTOCOLO in corpo


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_ambiente_ausente_no_xml_nao_e_tratado_como_producao(caso: Caso) -> None:
    xml = sem_campo(caso.construir(), caso.caminho_ambiente)
    corpo = texto_do(caso, xml)
    assert FRASE_BASE in corpo
    assert "AMBIENTE (tpAmb) NÃO IDENTIFICADO NO XML" in corpo


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_ambiente_desconhecido_no_xml_nao_e_tratado_como_producao(caso: Caso) -> None:
    xml = com_campo(caso.construir(), caso.caminho_ambiente, "9")
    assert FRASE_BASE in texto_do(caso, xml)


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_marca_nao_empurra_texto_para_fora_da_pagina(caso: Caso) -> None:
    xml = caso.construir(tp_amb="2", com_protocolo=False)
    pdf = gerar(caso.documento, xml, formato=caso.formato)
    assert texto_fora_da_area(pdf, area_util=caso in PAISAGEM) == []


@pytest.mark.parametrize("status", ["110", "301", "302", "303", "101", "135", "204"])
@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_uso_nao_autorizado_leva_a_marca_de_documento_invalido(caso: Caso, status: str) -> None:
    xml = com_campo(caso.construir(), caso.caminho_status, status)
    corpo = texto_do(caso, xml)
    assert colapsar(f"{FRASE_INVALIDO} (cStat {status})") in corpo
    assert FRASE_SEM_PROTOCOLO not in corpo


@pytest.mark.parametrize("status", ["100", "150"])
@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_uso_autorizado_nao_leva_a_marca(caso: Caso, status: str) -> None:
    xml = com_campo(caso.construir(), caso.caminho_status, status)
    assert FRASE_BASE not in texto_do(caso, xml)


@pytest.mark.parametrize("caso", CASOS, ids=ID_CASOS)
def test_protocolo_sem_cstat_nao_e_tratado_como_autorizado(caso: Caso) -> None:
    xml = sem_campo(caso.construir(), caso.caminho_status)
    assert f"{FRASE_INVALIDO} (cStat ausente)" in texto_do(caso, xml)


# NFC-e em contingência off-line (tpEmis 9): DANFE NFC-e 6.0 item 3.1.8 e manual da contingência
# off-line 2.0, item 2.
def test_nfce_em_contingencia_offline_sem_protocolo_traz_o_texto_do_manual() -> None:
    caso = POR_NOME["danfce"]
    corpo = texto_do(caso, nfce_cupom(tp_emis="9", com_protocolo=False))
    assert corpo.count("EMITIDA EM CONTINGÊNCIA") == 2, "abaixo do cabeçalho e da identificação"
    assert corpo.count("Pendente de autorização") == 2
    assert FRASE_SEM_PROTOCOLO not in corpo
    assert "Protocolo de autorização" not in corpo


def test_nfce_em_contingencia_e_homologacao_leva_os_dois_textos() -> None:
    caso = POR_NOME["danfce"]
    corpo = texto_do(caso, nfce_cupom(tp_emis="9", tp_amb="2", com_protocolo=False))
    assert colapsar(caso.texto_homologacao) in corpo
    assert corpo.count("EMITIDA EM CONTINGÊNCIA") == 2


def test_nfce_contingencia_ja_autorizada_volta_ao_normal() -> None:
    corpo = texto_do(POR_NOME["danfce"], nfce_cupom(tp_emis="9"))
    assert "EMITIDA EM CONTINGÊNCIA" not in corpo
    assert PROTOCOLO["danfce"] in corpo


def test_contingencia_so_vale_para_nfce() -> None:
    caso = POR_NOME["danfe_a4"]
    xml = com_campo(nfe_danfe(com_protocolo=False), "NFe/infNFe/ide/tpEmis", "9")
    corpo = texto_do(caso, xml)
    assert "EMITIDA EM CONTINGÊNCIA" not in corpo
    assert FRASE_SEM_PROTOCOLO in corpo


# ----------------------------------------------------------------------
# DANFE simplificado e etiquetas de volume
# ----------------------------------------------------------------------
@pytest.mark.parametrize("formato", ["danfe_simplificado", "etiquetas"])
def test_danfe_simplificado_e_etiquetas_tambem_levam_a_marca(formato: str) -> None:
    from tests.construir import nfe

    def corpo(xml: bytes) -> str:
        return colapsar(texto_normalizado(gerar("nfe", xml, formato=formato)))

    assert FRASE_BASE in corpo(nfe(tp_amb="2"))
    assert FRASE_SEM_PROTOCOLO in corpo(nfe(com_protocolo=False))
    assert FRASE_INVALIDO + " (cStat 110)" in corpo(
        com_campo(nfe(), "protNFe/infProt/cStat", "110")
    )
    assert FRASE_BASE not in corpo(nfe())


def test_etiquetas_levam_a_marca_em_cada_volume() -> None:
    from tests.construir import nfe

    xml = nfe(tp_amb="2", volumes=[{"qVol": "3", "esp": "Caixa"}])
    corpo = colapsar(texto_normalizado(gerar("nfe", xml, formato="etiquetas")))
    assert corpo.count("EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL") == 3
    pdf = gerar("nfe", xml, formato="etiquetas")
    assert texto_fora_da_area(pdf, area_util=False) == []


# ----------------------------------------------------------------------
# pela rota HTTP: a marca não pode se perder no caminho
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("formato", "construir", "esperado"),
    [
        ("danfe", nfe_danfe, POR_NOME["danfe_a4"].texto_homologacao),
        ("cupom", nfce_cupom, POR_NOME["danfce"].texto_homologacao),
        ("dacte", cte_dacte, POR_NOME["dacte"].texto_homologacao),
        ("damdfe", mdfe_damdfe, POR_NOME["damdfe"].texto_homologacao),
        ("dacte_os", cteos_dacte_os, POR_NOME["dacte_os"].texto_homologacao),
    ],
)
async def test_rota_de_representacao_em_homologacao_leva_a_marca(
    cliente, formato: str, construir: Callable[..., bytes], esperado: str
) -> None:
    criado = await cliente.post(
        "/v1/tenants",
        json={"slug": f"golden-{formato.replace('_', '-')}", "nome": "Golden LTDA"},
    )
    assert criado.status_code == 201, criado.text
    resposta = await cliente.post(
        f"/v1/representacoes?formato={formato}",
        files={"arquivo": (f"{formato}.xml", construir(tp_amb="2"), "application/xml")},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    corpo = colapsar(texto_normalizado(resposta.content))
    assert colapsar(esperado) in corpo


# ----------------------------------------------------------------------
# DACTE OS: o que os casos comuns não cobrem (MOC CT-e 4.00 Anexo II, itens 2.12 e 4)
# ----------------------------------------------------------------------
def test_dacte_os_repete_cabecalho_e_numera_as_folhas() -> None:
    caso = POR_NOME["dacte_os"]
    xml = cteos_dacte_os()
    paginas = paginas_do(caso, xml)
    total = len(paginas)
    assert total >= 2
    for ordem, pagina in enumerate(paginas, start=1):
        assert f"FOLHA {ordem:02d}/{total:02d}" in pagina
        assert chave_formatada(xml) in pagina
    for pagina in paginas[1:]:
        assert "EMITENTE TRANSPORTADORA TESTE" in pagina


def test_dacte_os_sem_compl_sai_sem_os_campos_de_uso_livre() -> None:
    corpo = texto_do(POR_NOME["dacte_os"], sem_campo(cteos_dacte_os(), "CTeOS/infCte/compl"))
    assert "ObsCont exemplo" not in corpo
    assert "ObsFisco exemplo" not in corpo
    assert "Fretamento eventual com parada" not in corpo


def test_dacte_os_codigo_desconhecido_sai_como_veio() -> None:
    xml = com_campo(cteos_dacte_os(), "CTeOS/infCte/ide/tpServ", "9")
    assert "TIPO DO SERVIÇO 9" in texto_do(POR_NOME["dacte_os"], xml)


@pytest.mark.parametrize(
    "xml",
    [
        b'<cteOSProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>',
        b'<CTeOS xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>',
        cte_dacte(),
    ],
    ids=["proc-sem-cteos", "cteos-sem-infcte", "cte-57"],
)
def test_dacte_os_recusa_xml_que_nao_e_cte_os(xml: bytes) -> None:
    from app.danfe import ErroRepresentacao

    with pytest.raises(ErroRepresentacao, match="não é de CT-e OS"):
        gerar("cteos", xml, formato="dacte_os")


def test_dacte_os_sem_id_lista_a_chave_como_ausente_e_sai_sem_codigo_de_barras() -> None:
    from tests.construir import transformar

    def sem_id(raiz) -> None:
        for elemento in raiz.iter():
            elemento.attrib.pop("Id", None)

    corpo = texto_do(POR_NOME["dacte_os"], transformar(cteos_dacte_os(), sem_id))
    assert "CHAVE DE ACESSO —" in corpo
    assert "Campos não encontrados no XML: chave" in corpo
