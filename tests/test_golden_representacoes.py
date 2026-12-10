"""Testes golden das representações impressas: DANFE A4, DANFE NFC-e, DACTE e DAMDFE.

O DANFSe tem oráculo próprio em `tests/danfse_oracle/` e não entra aqui.

O que cada teste prova
----------------------
* **golden**: o texto extraído do PDF (não os bytes) é igual ao arquivo versionado em
  `tests/fixtures/golden/<documento>.txt`.
* **campos exigidos**: trechos conferidos um a um contra o manual oficial, escritos no próprio teste.
  Existem porque um golden regravado às cegas aceitaria qualquer coisa; estes não.
* **lacunas**: campo que o manual exige e o gerador ainda **não** imprime. Cada um é `xfail(strict)`:
  quando alguém implementar, o teste passa, a regra estrita reprova e a marca sai. Nada fica
  escondido em "testado local".
* **marca de sem valor fiscal**: ambiente de homologação ou documento sem protocolo nunca sai sem
  ela, nem pelo gerador nem pela rota HTTP.

De onde vem a lista de campos (manuais em `projects/open_notas_br/`)
--------------------------------------------------------------------
* DANFE A4: `nfe/manuais/Anexo-II-Manual-Especificaes-Tcnicas-Danfe-Cdigo-Barras.pdf` (MOC 7.0
  Anexo II): 3 (frase "SEM VALOR FISCAL" em homologação), 3.1.1 (chave em onze blocos de quatro),
  3.1.3 (emitente: nome, endereço completo, telefone), 3.1.7 (colunas do quadro de produtos que não
  podem ser suprimidas), 3.1.8 (informações complementares), 3.9.1 (protocolo com data e hora).
* DANFE NFC-e: `nfe/manuais/Especif-DANFE-NFC-e-e-Qr-Code-Verso-6.0.pdf` (v6.0): 3.1.1 a 3.1.8
  (cabeçalho, itens, totais, consulta pela chave em onze blocos, QR Code, consumidor, protocolo
  com data e hora, texto de homologação).
* DACTE: `cte/manuais/CTe-Anexo-II-Especif-DACTE.pdf` (MOC CT-e 4.00 Anexo II): 2.4 (chave em onze
  blocos), 2.6 (emitente com telefone), 2.19.1 (URL, protocolo com data e hora, QR Code), 2.20
  (texto de homologação) e o capítulo 3 (correlação campo do XML x campo do DACTE, inclusive tomador
  `toma3`: "pegar estes campos da pessoa referenciada").
* DAMDFE: `mdfe/manuais/MDFe-Anexo-II-Especif-DAMDFE.pdf` e `MOC-MDFe-Anexo-II-DAMDFE-v3.00b.docx`
  (MOC MDF-e 3.00b Anexo II): 2.1 (protocolo de autorização), 2.3 (QR Code `qrCodMDFe`), 2.5 (texto
  de homologação) e a figura 2.7.1 (modelo rodoviário: emitente, modelo/série/número/emissão, UF
  carregamento e descarregamento, quantidade de CT-e e NF-e, peso total, protocolo com data, chave,
  veículo com placa e RNTRC, condutor). Os quadros do DAMDFE só existem como imagem no anexo; o
  que o texto do anexo não enumera foi conferido contra o XSD 3.00b (`src/notasbr/schemas/mdfe-3.00`).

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
from xml.etree import ElementTree as ET

import pytest
from app.danfe import gerar
from pypdf import PdfReader

from tests.construir import com_campo, de_bytes, para_bytes, sem_campo
from tests.golden_documentos import cte_dacte, mdfe_damdfe, nfce_cupom, nfe_danfe
from tests.golden_pdf import colapsar, conferir_golden, texto_normalizado


@dataclass(frozen=True)
class Caso:
    """Um documento sob teste: como gerar, onde está `tpAmb` e qual o texto de homologação."""

    nome: str
    documento: str
    formato: str
    construir: Callable[..., bytes]
    caminho_ambiente: str
    texto_homologacao: str


# Os textos vêm dos manuais e ficam escritos aqui, à parte do código do gerador: se o gerador
# mudasse a frase, este teste reprovaria em vez de acompanhar.
CASOS = [
    Caso(
        "danfe_a4", "nfe", "danfe", nfe_danfe, "NFe/infNFe/ide/tpAmb", "SEM VALOR FISCAL"
    ),  # MOC 7.0 Anexo II, item 3
    Caso(
        "danfce",
        "nfce",
        "cupom",
        nfce_cupom,
        "NFe/infNFe/ide/tpAmb",
        "EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # DANFE NFC-e 6.0, 3.1.8
    ),
    Caso(
        "dacte",
        "cte",
        "dacte",
        cte_dacte,
        "CTe/infCte/ide/tpAmb",
        "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # MOC CT-e 4.00 Anexo II, 2.20
    ),
    Caso(
        "damdfe",
        "mdfe",
        "damdfe",
        mdfe_damdfe,
        "MDFe/infMDFe/ide/tpAmb",
        "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL",  # MOC MDF-e 3.00b Anexo II, 2.5
    ),
]
POR_NOME = {caso.nome: caso for caso in CASOS}
ID_CASOS = [caso.nome for caso in CASOS]

PROTOCOLO = {
    "danfe_a4": "135250000000001 15/01/2025 10:31:00",
    "danfce": "135250000000001 15/01/2025 10:31:00",
    "dacte": "135250000000002 20/01/2025 09:05:00",
    "damdfe": "135250000000003 21/01/2025 08:05:00",
}


def texto_do(caso: Caso, xml: bytes) -> str:
    return colapsar(texto_normalizado(gerar(caso.documento, xml, formato=caso.formato)))


def chave_formatada(xml: bytes) -> str:
    """Chave de acesso em blocos de quatro dígitos, lida do `Id`, sem usar código do gerador."""
    achado = re.search(rb'Id="(?:NFe|CTe|MDFe)(\d{44})"', xml)
    assert achado is not None
    chave = achado.group(1).decode()
    return " ".join(chave[i : i + 4] for i in range(0, 44, 4))


def quantidade_de_imagens(pdf: bytes) -> int:
    total = 0
    for pagina in PdfReader(BytesIO(pdf)).pages:
        recursos: Any = pagina.get("/Resources") or {}
        objetos: Any = recursos.get("/XObject") or {}
        total += sum(1 for obj in objetos.values() if obj.get_object().get("/Subtype") == "/Image")
    return total


def texto_fora_da_pagina(pdf: bytes) -> list[str]:
    """Trechos de texto desenhados fora da área visível da página."""
    fora: list[str] = []
    for pagina in PdfReader(BytesIO(pdf)).pages:
        largura, altura = float(pagina.mediabox.width), float(pagina.mediabox.height)

        def visitar(texto, cm, tm, _fonte, _tamanho, fora=fora, largura=largura, altura=altura):
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            if texto.strip() and not (0 <= x <= largura and 0 <= y <= altura):
                fora.append(texto.strip())

        pagina.extract_text(visitor_text=visitar)
    return fora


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
    assert texto_fora_da_pagina(pdf) == []


# ----------------------------------------------------------------------
# campos exigidos pelo leiaute oficial
# ----------------------------------------------------------------------
def _implementados() -> list[Any]:
    """(caso, trecho esperado, fonte) que o gerador já cumpre."""
    xml_danfe, xml_nfce = nfe_danfe(), nfce_cupom()
    xml_cte, xml_mdfe = cte_dacte(), mdfe_damdfe()
    lista: list[tuple[str, str, str]] = [
        # DANFE A4
        ("danfe_a4", chave_formatada(xml_danfe), "MOC 7.0 Anexo II 3.1.1: chave em 11 blocos"),
        ("danfe_a4", PROTOCOLO["danfe_a4"], "MOC 7.0 Anexo II 3.9.1: protocolo, data e hora"),
        ("danfe_a4", "Empresa Exemplo LTDA", "3.1.3 emitente: nome"),
        ("danfe_a4", "Rua Exemplo, 100, Centro", "3.1.3 emitente: endereço"),
        ("danfe_a4", "Sao Paulo/SP CEP 01001-000", "3.1.3 emitente: município, UF, CEP"),
        ("danfe_a4", "TELEFONE 1133334444", "3.1.3 emitente: telefone"),
        ("danfe_a4", "11.222.333/0001-81", "3.1.3 emitente: CNPJ"),
        ("danfe_a4", "Cliente Exemplo SA", "destinatário: nome"),
        ("danfe_a4", "1-SAÍDA", "campo entrada/saída"),
        ("danfe_a4", "Produto 2 94036000 5102 UN", "3.1.7 itens: descrição, NCM, CFOP, unidade"),
        ("danfe_a4", "100,00 1.000,00", "3.1.7 itens: valor unitário e total"),
        ("danfe_a4", "VALOR TOTAL DA NOTA 2.000,00", "totais: valor total da nota"),
        ("danfe_a4", "VALOR ICMS 360,00", "totais: valor do ICMS"),
        ("danfe_a4", "Transportes Exemplo LTDA", "transportador: nome"),
        (
            "danfe_a4",
            "ENDEREÇO Rodovia Exemplo km 10",
            "transportador: endereço (transporta/xEnder)",
        ),
        ("danfe_a4", "Campinas/SP", "transportador: município e UF (transporta/xMun, UF)"),
        ("danfe_a4", "2 Caixa marca EXEMPLO", "volumes transportados"),
        (
            "danfe_a4",
            "Pedido 4567 - entregar no periodo da manha",
            "3.1.8 informações complementares",
        ),
        # DANFE NFC-e
        ("danfce", "Empresa Exemplo LTDA", "3.1.1 cabeçalho: razão social"),
        ("danfce", "CNPJ 11.222.333/0001-81", "3.1.1 cabeçalho: CNPJ"),
        ("danfce", "Documento Auxiliar da Nota Fiscal de Consumidor Eletrônica", "3.1.1 texto"),
        (
            "danfce",
            "Produto 2 10.0000 UN x 3,89 38,90",
            "3.1.2 itens: descrição, qtde, un, unit, total",
        ),
        ("danfce", "TOTAL R$ 77,80", "3.1.3 valor total"),
        ("danfce", "PAGAMENTO (Dinheiro) 77,80", "3.1.3 forma de pagamento e valor pago"),
        ("danfce", chave_formatada(xml_nfce), "3.1.4 chave em 11 blocos"),
        (
            "danfce",
            "Protocolo de autorização: " + PROTOCOLO["danfce"],
            "3.1.7 protocolo e data/hora",
        ),
        ("danfce", "NFC-e número 123", "3.1.7 número"),
        ("danfce", "Série 1", "3.1.7 série"),
        ("danfce", "Emissão 15/01/2025 10:30", "3.1.7 data e hora de emissão"),
        # DACTE
        ("dacte", chave_formatada(xml_cte), "MOC CT-e 4.00 Anexo II 2.4: chave em 11 blocos"),
        ("dacte", PROTOCOLO["dacte"], "2.19.1 campo 2 / cap. 3: nProt + dhRecbto"),
        ("dacte", "Transportadora Exemplo LTDA", "2.6 emitente: nome"),
        ("dacte", "TELEFONE 1155556666", "2.6 emitente: telefone"),
        ("dacte", "Modal 01-Rodoviário", "cap. 3: modal"),
        ("dacte", "CT-e 456 Série 1 Modelo 57", "cap. 3: número, série, modelo"),
        ("dacte", "REMETENTE Remetente Exemplo", "cap. 3: remetente"),
        ("dacte", "DESTINATÁRIO Destinatario Exemplo", "cap. 3: destinatário"),
        (
            "dacte",
            "TOMADOR DO SERVIÇO Destinatario Exemplo",
            "cap. 3: toma3 informado, pegar da pessoa referenciada (toma=3 destinatário)",
        ),
        ("dacte", "PRODUTO PREDOMINANTE Mercadoria", "cap. 3: produto predominante"),
        ("dacte", "VALOR DA CARGA 10.000,00", "cap. 3: valor total da carga"),
        ("dacte", "COMPONENTES DO VALOR Frete peso: 1.500,00", "cap. 3: componentes do valor"),
        ("dacte", "VALOR DO SERVIÇO 1.500,00", "cap. 3: vTPrest"),
        ("dacte", "VALOR A RECEBER 1.500,00", "cap. 3: vRec"),
        ("dacte", "BASE DE CÁLCULO 1.500,00", "cap. 3: base de cálculo do ICMS"),
        ("dacte", "VALOR DO ICMS 180,00", "cap. 3: valor do ICMS"),
        ("dacte", "35250111222333000181550010000009991876543218", "cap. 3: documentos originários"),
        # DAMDFE
        ("damdfe", chave_formatada(xml_mdfe), "MOC MDF-e Anexo II fig. 2.7.1: chave em 11 blocos"),
        ("damdfe", PROTOCOLO["damdfe"], "2.1 / fig. 2.7.1: protocolo, data e hora"),
        ("damdfe", "Transportadora Exemplo LTDA", "fig. 2.7.1 emitente: razão social"),
        ("damdfe", "MDF-e 77 Série 1 Modelo 58", "fig. 2.7.1: modelo, série, número"),
        ("damdfe", "21/01/2025 08:00", "fig. 2.7.1: data e hora de emissão"),
        ("damdfe", "UF DE INÍCIO SP", "fig. 2.7.1: UF de carregamento"),
        ("damdfe", "UF DE FIM RJ", "fig. 2.7.1: UF de descarregamento"),
        ("damdfe", "QUANTIDADE DE CT-e 1", "fig. 2.7.1: Qtd. CTe"),
        ("damdfe", "QUANTIDADE DE NF-e 1", "fig. 2.7.1: Qtd. NFe"),
        ("damdfe", "PLACA DO VEÍCULO ABC1D23", "fig. 2.7.1: veículo, placa (veicTracao/placa)"),
        ("damdfe", "TARA (kg) 8500", "XSD 3.00b: veicTracao/tara"),
        ("damdfe", "CAPACIDADE (kg) 25000", "XSD 3.00b: veicTracao/capKG"),
        ("damdfe", "35250111222333000181570010000004561123456787", "documentos vinculados"),
    ]
    return [
        pytest.param(nome, trecho, fonte, id=f"{nome}-{indice}")
        for indice, (nome, trecho, fonte) in enumerate(lista)
    ]


def _ausentes() -> list[Any]:
    """Campos que o manual exige e o gerador ainda não imprime. Cada um é xfail estrito."""
    lista: list[tuple[str, str, str, str]] = [
        (
            "danfe_a4",
            "CST",
            "MOC 7.0 Anexo II 3.1.7: coluna CST não pode ser suprimida",
            "quadro de produtos sem as colunas CST, base e valor do ICMS e alíquota (3.1.7)",
        ),
        (
            "danfe_a4",
            "180,00",
            "MOC 7.0 Anexo II 3.1.7: valor do ICMS próprio por item",
            "quadro de produtos sem as colunas CST, base e valor do ICMS e alíquota (3.1.7)",
        ),
        (
            "danfe_a4",
            "Consulta de autenticidade no portal nacional da NF-e",
            "MOC 7.0 Anexo II 3.9.1: campo 1 de conteúdo variável",
            "mensagem de consulta de autenticidade não é impressa",
        ),
        (
            "danfce",
            "Qtde. total de itens 2",
            "DANFE NFC-e 6.0, 3.1.3: quantidade total de itens",
            "totais sem a quantidade total de itens",
        ),
        (
            "danfce",
            "Consulte pela Chave de Acesso em https://www.exemplo.fazenda.gov.br/nfce/consulta",
            "DANFE NFC-e 6.0, 3.1.4: texto e URL de consulta (infNFeSupl/urlChave)",
            "divisão de consulta pela chave sem o texto e sem a URL do XML",
        ),
        (
            "danfce",
            "CONSUMIDOR CPF: 111.444.777-35",
            "DANFE NFC-e 6.0, 3.1.6: rótulo 'CONSUMIDOR CPF:'",
            "consumidor impresso como 'Consumidor <cpf>', fora do texto exigido",
        ),
        (
            "dacte",
            "https://www.exemplo.fazenda.gov.br/cte/qrcode?chCTe=SINTETICO",
            "MOC CT-e 4.00 Anexo II 2.19.1 campo 3: QR Code (infCTeSupl/qrCodCTe)",
            "DACTE não desenha o QR Code",
        ),
        (
            "dacte",
            "CST 00",
            "MOC CT-e 4.00 Anexo II cap. 3: Classificação Tributária do Serviço (CST)",
            "quadro do ICMS sem a classificação tributária",
        ),
        (
            "dacte",
            "TIPO DO CT-e",
            "MOC CT-e 4.00 Anexo II cap. 3: tipo do CT-e (ide/tpCTe)",
            "tipo do CT-e não é impresso",
        ),
        (
            "damdfe",
            "https://www.exemplo.fazenda.gov.br/mdfe/qrcode?chMDFe=SINTETICO",
            "MOC MDF-e 3.00b Anexo II 2.3: QR Code (infMDFeSupl/qrCodMDFe)",
            "DAMDFE não desenha o QR Code",
        ),
        (
            "damdfe",
            "RNTRC 12345678",
            "MOC MDF-e 3.00b Anexo II fig. 2.7.1: RNTRC (rodo/infANTT/RNTRC)",
            "RNTRC não é extraído nem impresso",
        ),
        (
            "damdfe",
            "CONDUTOR Condutor Exemplo 111.444.777-35",
            "MOC MDF-e 3.00b Anexo II fig. 2.7.1: condutor (veicTracao/condutor)",
            "condutor não é extraído nem impresso",
        ),
    ]
    return [
        pytest.param(
            nome,
            trecho,
            fonte,
            id=f"{nome}-lacuna-{indice}",
            marks=pytest.mark.xfail(strict=True, reason=motivo),
        )
        for indice, (nome, trecho, fonte, motivo) in enumerate(lista)
    ]


@pytest.mark.parametrize(("nome", "trecho", "fonte"), [*_implementados(), *_ausentes()])
def test_campo_exigido_pelo_leiaute(nome: str, trecho: str, fonte: str) -> None:
    caso = POR_NOME[nome]
    corpo = texto_do(caso, caso.construir())
    assert colapsar(trecho) in corpo, f"{fonte}: '{trecho}' não está no PDF"


@pytest.mark.parametrize(("nome", "trecho"), [("danfce", "QR Code não presente")])
def test_nfce_com_qr_code_no_xml_nao_avisa_que_falta(nome: str, trecho: str) -> None:
    caso = POR_NOME[nome]
    assert trecho not in texto_do(caso, caso.construir())


def test_nfce_desenha_o_qr_code_do_xml() -> None:
    pdf = gerar("nfce", nfce_cupom(), formato="cupom")
    assert quantidade_de_imagens(pdf) == 1


@pytest.mark.xfail(strict=True, reason="DACTE e DAMDFE não desenham o QR Code exigido pelo manual")
@pytest.mark.parametrize("nome", ["dacte", "damdfe"])
def test_qr_code_desenhado(nome: str) -> None:
    caso = POR_NOME[nome]
    assert quantidade_de_imagens(gerar(caso.documento, caso.construir(), formato=caso.formato)) == 1


# ----------------------------------------------------------------------
# tomador do CT-e
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("toma", "nome_esperado"),
    [
        ("0", "Remetente Exemplo"),
        ("3", "Destinatario Exemplo"),
    ],
)
def test_dacte_tomador_toma3_vem_da_pessoa_referenciada(toma: str, nome_esperado: str) -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma3=toma), formato="dacte")))
    assert f"TOMADOR DO SERVIÇO {nome_esperado}" in corpo


def test_dacte_tomador_toma4_usa_os_dados_do_proprio_grupo() -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma4=True), formato="dacte")))
    assert "TOMADOR DO SERVIÇO Tomador Quatro Exemplo" in corpo


def test_dacte_sem_grupo_de_tomador_diz_que_nao_foi_informado() -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma3=None), formato="dacte")))
    assert "TOMADOR DO SERVIÇO não informado no CT-e" in corpo


def test_dacte_toma3_com_codigo_desconhecido_nao_adivinha() -> None:
    corpo = colapsar(texto_normalizado(gerar("cte", cte_dacte(toma3="9"), formato="dacte")))
    assert "TOMADOR DO SERVIÇO não informado no CT-e" in corpo


# ----------------------------------------------------------------------
# DANFE com muitos itens e documentos com muitas chaves (limites do leiaute atual)
# ----------------------------------------------------------------------
def _com_itens(xml: bytes, total: int) -> bytes:
    """Repete o primeiro `det` até ter `total` itens, numerados."""
    raiz = de_bytes(xml)
    inf = next(e for e in raiz.iter() if e.tag.endswith("infNFe") and e.get("Id"))
    dets = [e for e in inf if e.tag.endswith("det")]
    for filho in dets:
        inf.remove(filho)
    modelo = dets[0]
    posicao = list(inf).index(next(e for e in inf if e.tag.endswith("total")))
    for numero in range(1, total + 1):
        novo = ET.fromstring(ET.tostring(modelo))
        novo.set("nItem", str(numero))
        for elemento in novo.iter():
            if elemento.tag.endswith("xProd"):
                elemento.text = f"Produto {numero}"
        inf.insert(posicao + numero - 1, novo)
    return para_bytes(raiz)


@pytest.mark.xfail(
    strict=True,
    reason="o DANFE A4 não pagina: com mais de ~7 itens o quadro de produtos sai da página",
)
def test_danfe_com_muitos_itens_cabe_na_pagina() -> None:
    pdf = gerar("nfe", _com_itens(nfe_danfe(), 12), formato="danfe")
    assert texto_fora_da_pagina(pdf) == []


@pytest.mark.xfail(
    strict=True,
    reason="o DACTE corta a lista de chaves de NF-e em 170 caracteres: 4 chaves em diante somem",
)
def test_dacte_imprime_todas_as_chaves_de_nfe() -> None:
    xml = cte_dacte(chaves_nfe=6)
    corpo = colapsar(texto_normalizado(gerar("cte", xml, formato="dacte")))
    chaves = re.findall(rb"<(?:\w+:)?chave>(\d{44})<", xml)
    assert len(chaves) == 6
    for chave in chaves:
        assert chave.decode() in corpo


@pytest.mark.xfail(
    strict=True,
    reason="o DAMDFE corta a lista de chaves de CT-e em 165 caracteres: 4 chaves em diante somem",
)
def test_damdfe_imprime_todas_as_chaves_de_cte() -> None:
    xml = mdfe_damdfe(chaves_cte=6)
    corpo = colapsar(texto_normalizado(gerar("mdfe", xml, formato="damdfe")))
    chaves = re.findall(rb"<(?:\w+:)?chCTe>(\d{44})<", xml)
    assert len(chaves) == 6
    for chave in chaves:
        assert chave.decode() in corpo


# ----------------------------------------------------------------------
# marca de "sem valor fiscal"
# ----------------------------------------------------------------------
FRASE_BASE = "SEM VALOR FISCAL"
FRASE_SEM_PROTOCOLO = "DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO"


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
    assert texto_fora_da_pagina(gerar(caso.documento, xml, formato=caso.formato)) == []


def test_danfe_simplificado_tambem_leva_a_marca() -> None:
    from tests.construir import nfe

    homologacao = colapsar(
        texto_normalizado(gerar("nfe", nfe(tp_amb="2"), formato="danfe_simplificado"))
    )
    sem_protocolo = colapsar(
        texto_normalizado(gerar("nfe", nfe(com_protocolo=False), formato="danfe_simplificado"))
    )
    producao = colapsar(texto_normalizado(gerar("nfe", nfe(), formato="danfe_simplificado")))
    assert FRASE_BASE in homologacao
    assert FRASE_SEM_PROTOCOLO in sem_protocolo
    assert FRASE_BASE not in producao


# ----------------------------------------------------------------------
# pela rota HTTP: a marca não pode se perder no caminho
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("formato", "construir", "esperado"),
    [
        ("danfe", nfe_danfe, "SEM VALOR FISCAL"),
        ("cupom", nfce_cupom, POR_NOME["danfce"].texto_homologacao),
        ("dacte", cte_dacte, POR_NOME["dacte"].texto_homologacao),
        ("damdfe", mdfe_damdfe, POR_NOME["damdfe"].texto_homologacao),
    ],
)
async def test_rota_de_representacao_em_homologacao_leva_a_marca(
    cliente, formato: str, construir: Callable[..., bytes], esperado: str
) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"golden-{formato}", "nome": "Golden LTDA"}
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
