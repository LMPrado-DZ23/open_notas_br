"""Geração local do DANFSe em PDF, no modelo do Anexo I da NT 008 v1.03.01 ("DANFSe Padrão").

Uma página A4 retrato (item 2.2), grade de quatro colunas e posições do item 2.4.5, letras do item 2.4. ReportLab, e não
WeasyPrint: roda igual no contêiner Linux e no Windows, sem dependência nativa.

Regras:

- **Toda informação vem do XML.** Nada é calculado além das somas que a própria NT manda fazer (`app/danfse/parser.py`);
  campo sem informação sai com traço (nota 14).
- **Linhas opcionais** só saem vazias quando a NT não deixa suprimir: as marcadas "**" somem sem dado nenhum (nota 6), o
  bloco do Simples Nacional some para o não optante (item 2.3.3) e a linha de PIS/COFINS segue a competência (nota 7).
- **Texto livre que não cabe termina em reticências**, como o item 2.4.5 manda; a linha dos tributos aproximados é fixa.
- O "Canhoto" é opcional (nota 13) e não sai; o espaço fica para a descrição e as informações complementares.

Fontes: a NT pede Arial nos rótulos e Microsoft Sans Serif nos conteúdos; sai Helvetica, de mesma métrica da Arial.
"""

from __future__ import annotations

from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any, NamedTuple

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import fundo_branco
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import LIMITE_REPETIDO, quebrar
from app.danfe.marca_dagua import CanvasComMarca, SituacaoImpressa
from app.danfse import apresentacao as nt
from app.danfse.model import DanfseData, Pessoa

LARGURA, ALTURA = A4
#: Borda do formulário, de 1 pt, a 0,18 cm de cada lado da folha (itens 2.2.2 e 2.2.3).
ESQUERDA, DIREITA, TOPO, BASE = 0.18, 20.82, 0.18, 29.52
#: Início de cada coluna e fim da última, em centímetros a partir da esquerda (item 2.4.5).
COLUNAS = (0.30, 5.41, 10.51, 15.62, 20.70)
TAMANHO_QR = 1.52 * cm

NORMAL = "Helvetica"
NEGRITO = "Helvetica-Bold"
CORPO_TITULO = 7.0
CORPO_ROTULO = 6.0
#: Logomarca oficial da NFS-e (sources/manifest.yaml) e o quadro dela no cabeçalho, em cm (NT 008, p. 17).
LOGOMARCA = Path(__file__).with_name("logo-nfse-assinatura-horizontal.png")
QUADRO_DA_LOGOMARCA = (0.49, 0.44, 4.00, 0.85)
CORPO = 7.0
#: Menor letra do conteúdo dos campos (itens 2.4.3 e 2.4.4): texto longo termina em reticências.
CORPO_MINIMO = 7.0
#: Sombreamento de 5% (item 2.2.3).
CINZA = colors.HexColor("#f2f2f2")
VERMELHO = colors.HexColor("#cc0000")

#: Altura de uma linha de campos e da linha de campos dos totais; passo de linha do texto corrido.
LINHA = 0.645
LINHA_TOTAIS = 0.69
PASSO = 0.29
#: Bloco reduzido a uma frase (notas 2 a 4: altura mínima de 0,32 cm).
LINHA_MENSAGEM = 0.36
#: Limites de caracteres do item 2.4.5 para o texto corrido.
LIMITE_CODIGO = 167
LIMITE_DESCRICAO = 1297
LIMITE_COMPLEMENTARES = 1997
#: Mais letras do que cabem na largura da folha: o XML pode trazer megabytes num campo, e medir tudo prenderia o gerador.
MAXIMO_NUMA_LINHA = 600
#: Linhas guardadas para as informações complementares quando a descrição do serviço é longa.
RESERVA_DE_COMPLEMENTARES = 6
#: O único campo complementar que a NT deixa abreviar (itens 2.1.13 e 2.4.5).
ROTULO_DO_CONTRIBUINTE = "Inf. Cont.:"
#: A NT exige uma página só e os demais campos inteiros; o que mesmo assim não cabe é anunciado, nunca some calado.
AVISO_DE_CORTE = "Há informações complementares que não cabem nesta folha: consulte a NFS-e pela chave de acesso."
#: Mais texto complementar do que uma folha comporta: o XML pode trazer megabytes, e medir tudo prenderia o gerador.
MAXIMO_DE_COMPLEMENTARES = 40_000

TRACO = "-"
RETICENCIAS = "..."

#: Textos fixos da NT 008 (quadro do QR code e notas 2 a 4).
TEXTO_QR = (
    "A autenticidade desta NFS-e pode ser verificada",
    "pela leitura deste código QR ou pela consulta da",
    "chave de acesso no portal nacional da NFS-e",
)
TOMADOR_NAO_IDENTIFICADO = "TOMADOR/ADQUIRENTE DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
DESTINATARIO_NAO_IDENTIFICADO = "DESTINATÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
DESTINATARIO_E_TOMADOR = "O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE DA OPERAÇÃO"
NAO_SUJEITA_AO_ISSQN = "TRIBUTAÇÃO MUNICIPAL (ISSQN) - OPERAÇÃO NÃO SUJEITA AO ISSQN"
INTERMEDIARIO_NAO_IDENTIFICADO = "INTERMEDIÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
SEM_VALIDADE = "NFS-e SEM VALIDADE JURÍDICA"
#: Descrição do cabeçalho: "DANFSe v2.1" desde a NT 008 v1.03 (02/12/2026), item 2.4.3.
VERSAO_DANFSE = "DANFSe v2.1"
#: `tpAmb` de homologação (produção restrita): o cabeçalho leva o aviso acima (NT 008, 2.4.3).
TIPO_AMBIENTE_HOMOLOGACAO = "2"


class Campo(NamedTuple):
    """Um campo da grade: coluna inicial, colunas ocupadas, rótulo e valor."""

    coluna: int
    vao: int
    rotulo: str
    valor: str
    destaque: bool = False


def _caber(texto: str, fonte: tuple[str, float], largura: float) -> str:
    """`texto` cortado com reticências para caber na largura (item 2.4.5)."""
    nome, tamanho = fonte
    if stringWidth(texto, nome, tamanho) <= largura:
        return texto
    while texto and stringWidth(texto + RETICENCIAS, nome, tamanho) > largura:
        texto = texto[:-1]
    return texto.rstrip() + RETICENCIAS


def _limitar(texto: str, limite: int) -> str:
    return texto if len(texto) <= limite else texto[:limite].rstrip() + RETICENCIAS


def _juntar(*partes: str) -> str:
    """Valores compostos da NT 008 ("Município / UF"); traço na parte ausente, vazio se nenhuma."""
    if not any(partes):
        return ""
    return " / ".join(parte or TRACO for parte in partes)


def _reais(valor: str) -> str:
    return f"R$ {valor}" if valor else ""


class _CanvasDoDanfse(CanvasComMarca):
    """Com marca d'água, o sombreado dos títulos vai para baixo dela: por cima, ele a cortaria."""

    def __init__(self, *args: Any, **opcoes: Any) -> None:
        super().__init__(*args, **opcoes)
        self.sombreados: list[slice] = []

    def _marcar_area(
        self, situacao: SituacaoImpressa, simulacao: bool, area: tuple[float, float, float, float]
    ) -> None:
        # O que se escreve aqui vai para o começo da folha: primeiro o sombreado, depois a marca.
        copias: list[str] = []
        for trecho in self.sombreados:
            copias += self._code[trecho]
            self._code[trecho] = [""] * len(self._code[trecho])
        self.sombreados = []
        self._code += ["q", *copias, "Q"]
        super()._marcar_area(situacao, simulacao, area)


class _Folha:
    """A página: coordenadas em centímetros a partir do topo e o cursor das linhas que correm."""

    def __init__(self, pdf: canvas.Canvas) -> None:
        self.pdf = pdf
        self.y = 4.34

    def texto(
        self,
        x: float,
        y: float,
        largura: float,
        texto: str,
        *,
        fonte: str = NORMAL,
        corpo: float = CORPO,
        centro: bool = False,
    ) -> None:
        """Uma linha com a base em `y`; a letra encolhe até o mínimo e só então o texto termina em reticências."""
        texto = " ".join(texto.split())[:MAXIMO_NUMA_LINHA]
        util = largura * cm
        natural = stringWidth(texto, fonte, corpo)
        if natural > util:
            corpo = max(min(corpo, CORPO_MINIMO), corpo * util / natural)
            texto = _caber(texto, (fonte, corpo), util)
        self.pdf.setFont(fonte, corpo)
        escrever = self.pdf.drawCentredString if centro else self.pdf.drawString
        escrever(x * cm, ALTURA - y * cm, texto)

    def fundo(self, x: float, y: float, largura: float, altura: float) -> None:
        inicio = len(self.pdf._code)
        self.pdf.setFillColor(CINZA)
        self.pdf.rect(
            x * cm, ALTURA - (y + altura) * cm, largura * cm, altura * cm, fill=1, stroke=0
        )
        if isinstance(self.pdf, _CanvasDoDanfse):
            self.pdf.sombreados.append(slice(inicio, len(self.pdf._code)))
        self.pdf.setFillColor(colors.black)

    def divisoria(self, y: float) -> None:
        self.pdf.setLineWidth(0.5)
        self.pdf.line(ESQUERDA * cm, ALTURA - y * cm, DIREITA * cm, ALTURA - y * cm)

    def campo(self, campo: Campo, y: float, *, identificacao: bool = False) -> None:
        """Rótulo sobre o valor (itens 2.4.2 e 2.4.4); na identificação o rótulo é maior e em caixa alta."""
        x = COLUNAS[campo.coluna] + 0.08
        largura = COLUNAS[campo.coluna + campo.vao] - COLUNAS[campo.coluna] - 0.16
        rotulo = campo.rotulo.upper().replace("NFS-E", "NFS-e") if identificacao else campo.rotulo
        self.texto(
            x,
            y + 0.23,
            largura,
            rotulo,
            fonte=NEGRITO,
            corpo=CORPO_TITULO if identificacao or campo.destaque else CORPO_ROTULO,
        )
        self.texto(x, y + 0.52, largura, campo.valor or TRACO)

    def linha(self, campos: Sequence[Campo], altura: float = LINHA) -> None:
        for campo in campos:
            self.campo(campo, self.y)
        self.y += altura

    def bloco(self, titulo: str, campos: Sequence[Campo] = (), altura: float = LINHA) -> None:
        """Divisória, título na primeira coluna e os campos da primeira linha."""
        self.divisoria(self.y)
        self.fundo(ESQUERDA + 0.02, self.y + 0.03, COLUNAS[1] - ESQUERDA - 0.06, altura - 0.08)
        self.texto(
            COLUNAS[0] + 0.08, self.y + 0.34, 4.93, titulo, fonte=NEGRITO, corpo=CORPO_TITULO
        )
        self.linha(campos, altura)

    def mensagem(self, texto: str) -> None:
        """Bloco com uma frase só (NT 008, notas 2 a 4)."""
        self.divisoria(self.y)
        self.texto(COLUNAS[0] + 0.08, self.y + 0.27, 20.2, texto, fonte=NEGRITO)
        self.y += LINHA_MENSAGEM

    def paragrafo(self, linhas: Sequence[str]) -> None:
        for linha in linhas:
            self.texto(COLUNAS[0] + 0.08, self.y + 0.22, 20.24, linha)
            self.y += PASSO


def _quebrar(texto: str, maximo: int) -> list[str]:
    """`texto` em linhas da largura do formulário, no máximo `maximo`: a última termina em reticências."""
    largura = 20.2 * cm
    linhas = quebrar(" ".join(texto.split())[: 2 * LIMITE_COMPLEMENTARES], NORMAL, CORPO, largura)
    if len(linhas) <= maximo:
        return linhas
    ultima = _caber(f"{linhas[maximo - 1]} {linhas[maximo]}", (NORMAL, CORPO), largura)
    return [*linhas[: maximo - 1], ultima]


def _linhas_complementares(itens: Sequence[str]) -> list[str]:
    texto = " | ".join(filter(None, itens))[:MAXIMO_DE_COMPLEMENTARES]
    return quebrar(" ".join(texto.split()), NORMAL, CORPO, 20.2 * cm) if texto else []


def _separar_contribuinte(itens: Sequence[str]) -> tuple[str, list[str]]:
    contribuinte = next((i for i in itens if i.startswith(ROTULO_DO_CONTRIBUINTE)), "")
    return contribuinte, [i for i in itens if i != contribuinte]


def _complementares(itens: Sequence[str], livres: int) -> list[str]:
    """As informações complementares em até `livres` linhas: só o texto do contribuinte encurta."""
    contribuinte, demais = _separar_contribuinte(itens)
    minimo = len(ROTULO_DO_CONTRIBUINTE)
    # O limite de 1997 letras do bloco (item 2.4.5) sai todo do texto do contribuinte.
    maximo = max(minimo, LIMITE_COMPLEMENTARES - len(" | ".join(demais)) - 3)

    def montar(letras: int) -> list[str]:
        return _linhas_complementares([_limitar(contribuinte, letras), *demais])

    linhas = montar(maximo)
    if len(linhas) <= livres:
        return linhas
    if len(montar(minimo)) > livres:
        return [*montar(minimo)[: max(0, livres - 1)], AVISO_DE_CORTE]
    cabe, nao_cabe = minimo, min(maximo, len(contribuinte))
    while nao_cabe - cabe > 1:
        meio = (cabe + nao_cabe) // 2
        cabe, nao_cabe = (meio, nao_cabe) if len(montar(meio)) <= livres else (cabe, meio)
    return montar(cabe)


def _qr_code(pdf: canvas.Canvas, conteudo: str, x: float, y: float) -> None:
    if len(conteudo) > LIMITE_REPETIDO:
        raise ErroRepresentacao("a chave de acesso no XML é longa demais para o QR Code")
    # Sem borda no símbolo, que tem de medir 1,52 cm (item 2.4.3); o branco da folha em volta é a zona livre.
    widget = QrCodeWidget(conteudo, barBorder=0)
    esquerda, baixo, direita, cima = widget.getBounds()
    desenho = Drawing(
        TAMANHO_QR,
        TAMANHO_QR,
        transform=[TAMANHO_QR / (direita - esquerda), 0, 0, TAMANHO_QR / (cima - baixo), 0, 0],
    )
    desenho.add(widget)
    # O branco passa 1 mm do símbolo: a marca d'água não encosta nos módulos da borda.
    folga = 0.1 * cm
    fundo_branco(pdf, x - folga, y - folga, TAMANHO_QR + 2 * folga, TAMANHO_QR + 2 * folga)
    renderPDF.draw(desenho, pdf, x, y)


def _logomarca(folha: _Folha) -> None:
    """A marca oficial, sem deformar, no quadro da NT; a transparência deixa o sombreado aparecer."""
    if not LOGOMARCA.is_file():
        folha.texto(0.55, 0.95, 4.0, "NFS-e", fonte=NEGRITO, corpo=18)
        folha.texto(0.55, 1.29, 4.3, "Nota Fiscal de Serviço eletrônica", corpo=CORPO_ROTULO)
        return
    x, topo, largura, altura = QUADRO_DA_LOGOMARCA
    folha.pdf.drawImage(
        str(LOGOMARCA),
        x * cm,
        A4[1] - (topo + altura) * cm,
        largura * cm,
        altura * cm,
        mask="auto",
        preserveAspectRatio=True,
        anchor="w",
    )


def _cabecalho(folha: _Folha, dados: DanfseData, *, simulacao: bool) -> None:
    pdf = folha.pdf
    folha.fundo(ESQUERDA, TOPO, DIREITA - ESQUERDA, 1.46 - TOPO)
    _logomarca(folha)
    for y, titulo in ((0.68, VERSAO_DANFSE), (1.03, "Documento Auxiliar da NFS-e")):
        folha.texto(10.5, y, 10.0, titulo, fonte=NEGRITO, corpo=9, centro=True)
    # O aviso é o da nota gerada em produção restrita (item 2.4.3); a simulação nunca chega lá e leva só a faixa.
    if dados.tipo_ambiente == TIPO_AMBIENTE_HOMOLOGACAO and not simulacao:
        pdf.setFillColor(VERMELHO)
        folha.texto(10.5, 1.39, 10.0, SEM_VALIDADE, fonte=NEGRITO, corpo=9, centro=True)
        pdf.setFillColor(colors.black)
    # Item de tributação 99: o município do cabeçalho não é exibido (item 2.4.5).
    if not dados.codigo_tributacao.startswith("99"):
        municipio = _juntar(dados.local_emissao, dados.prestador.uf) or TRACO
        folha.texto(15.7, 0.70, 4.9, f"Município: {municipio}", corpo=8)
    for y, rotulo, tabela, codigo in (
        (1.12, "Ambiente Gerador", nt.AMBIENTE_GERADOR, dados.ambiente),
        (1.38, "Tipo de Ambiente", nt.TIPO_AMBIENTE, dados.tipo_ambiente),
    ):
        folha.texto(
            15.7, y, 4.9, f"{rotulo}: {nt.descrever(tabela, codigo) or TRACO}", corpo=CORPO_ROTULO
        )


def _identificacao(folha: _Folha, dados: DanfseData) -> None:
    folha.divisoria(1.46)
    folha.fundo(ESQUERDA + 0.02, 3.68, COLUNAS[1] - ESQUERDA - 0.06, 0.62)
    chave = Campo(0, 3, "Chave de acesso da NFS-e", dados.chave_acesso)
    folha.campo(chave, 1.52, identificacao=True)
    linhas = (
        (
            2.27,
            (
                ("Número da NFS-e", dados.numero),
                ("Competência da NFS-e", nt.data(dados.competencia)),
                ("Data e hora da emissão da NFS-e", nt.data_hora(dados.data_processamento)),
            ),
        ),
        (
            2.96,
            (
                ("Número da DPS", dados.numero_dps),
                ("Série da DPS", dados.serie_dps),
                ("Data e hora da emissão da DPS", nt.data_hora(dados.data_emissao_dps)),
            ),
        ),
        (
            3.65,
            (
                ("Emitente da NFS-e", nt.descrever(nt.EMITENTE, dados.emitente)),
                ("Situação da NFS-e", nt.descrever(nt.SITUACAO, dados.situacao)),
                ("Finalidade", nt.descrever(nt.FINALIDADE, dados.finalidade)),
            ),
        ),
    )
    for y, campos in linhas:
        for coluna, (rotulo, valor) in enumerate(campos):
            folha.campo(Campo(coluna, 1, rotulo, valor), y, identificacao=True)
    if dados.qr_code_url:
        _qr_code(folha.pdf, dados.qr_code_url, 17.48 * cm, ALTURA - 1.67 * cm - TAMANHO_QR)
        for i, linha in enumerate(TEXTO_QR):
            folha.texto(15.75, 3.52 + 0.23 * i, 4.9, linha, corpo=CORPO_ROTULO)


def _pessoa(folha: _Folha, titulo: str, pessoa: Pessoa, *, im: bool = True) -> None:
    documento = pessoa.documento if pessoa.documento_e_nif else nt.documento(pessoa.documento)
    primeira = [Campo(1, 1, "CNPJ / CPF / NIF", documento)]
    if im:
        primeira.append(Campo(2, 1, "Indicador Municipal (Inscrição)", pessoa.inscricao_municipal))
    primeira.append(Campo(3, 1, "Telefone", nt.telefone(pessoa.telefone)))
    folha.bloco(titulo, primeira)
    folha.linha(
        (
            Campo(0, 2, "Nome / Nome Empresarial", pessoa.nome),
            Campo(2, 1, "Município / Sigla UF", _juntar(pessoa.municipio, pessoa.uf)),
            Campo(3, 1, "Código IBGE / CEP", _juntar(pessoa.codigo_municipio, nt.cep(pessoa.cep))),
        )
    )
    if pessoa.endereco or pessoa.email:
        folha.linha((Campo(0, 2, "Endereço", pessoa.endereco), Campo(2, 2, "E-mail", pessoa.email)))


def _partes(folha: _Folha, dados: DanfseData) -> None:
    prestador = dados.prestador
    _pessoa(folha, "PRESTADOR / FORNECEDOR", prestador)
    folha.linha(
        (
            Campo(
                0,
                1,
                "Simples Nacional na Data de Competência",
                nt.descrever(nt.SIMPLES_NACIONAL, prestador.opcao_simples),
            ),
            Campo(
                1,
                2,
                "Regime de Apuração Tributária pelo SN",
                nt.descrever(nt.REGIME_DO_SIMPLES, prestador.regime_simples),
            ),
            Campo(
                3,
                1,
                "Reg. Apur. Tributária pelo SN para IBS/CBS",
                prestador.regime_simples_ibscbs,
            ),
        )
    )
    if dados.tomador is None:
        folha.mensagem(TOMADOR_NAO_IDENTIFICADO)
    else:
        _pessoa(folha, "TOMADOR / ADQUIRENTE", dados.tomador)
    if dados.destinatario is not None:
        _pessoa(folha, "DESTINATÁRIO DA OPERAÇÃO", dados.destinatario, im=False)
    elif dados.destinatario_e_tomador:
        folha.mensagem(DESTINATARIO_E_TOMADOR)
    else:
        folha.mensagem(DESTINATARIO_NAO_IDENTIFICADO)
    if dados.intermediario is None:
        folha.mensagem(INTERMEDIARIO_NAO_IDENTIFICADO)
    else:
        _pessoa(folha, "INTERMEDIÁRIO DA OPERAÇÃO", dados.intermediario)


def _issqn(folha: _Folha, dados: DanfseData) -> None:
    issqn = dados.issqn
    if issqn.nao_sujeito:
        folha.mensagem(NAO_SUJEITA_AO_ISSQN)
        return
    folha.bloco(
        "TRIBUTAÇÃO MUNICIPAL (ISSQN)",
        (
            Campo(
                1,
                1,
                "Tipo de Tributação do ISSQN",
                nt.descrever(nt.TRIBUTACAO_ISSQN, issqn.trib_issqn),
            ),
            Campo(
                2,
                2,
                "Município / Sigla UF / País de Incidência do ISSQN",
                _juntar(issqn.municipio_incidencia, issqn.uf_incidencia, issqn.pais_incidencia),
            ),
        ),
    )
    opcionais = (
        (
            ("Regime Especial de Tributação do ISSQN", issqn.regime_especial, nt.REGIME_ESPECIAL),
            ("Tipo de Imunidade do ISSQN", issqn.tipo_imunidade, nt.IMUNIDADE),
            ("Suspensão da Exigibilidade do ISSQN", issqn.tipo_suspensao, nt.SUSPENSAO),
            ("Número Processo Suspensão", issqn.processo_suspensao, None),
        ),
        (
            ("Benefício Municipal", issqn.beneficio_municipal, nt.BENEFICIO_MUNICIPAL),
            ("Cálculo do BM", _reais(issqn.calculo_bm), None),
            ("Total de Ajustes (Deduções/Reduções)", _reais(issqn.total_deducoes), None),
            ("Desconto Incondicionado", _reais(dados.totais.desconto_incondicionado), None),
        ),
    )
    for campos in opcionais:
        if any(valor for _, valor, _ in campos):
            folha.linha(
                [
                    Campo(i, 1, rotulo, nt.descrever(tabela, valor) if tabela else valor)
                    for i, (rotulo, valor, tabela) in enumerate(campos)
                ]
            )
    folha.linha(
        (
            Campo(0, 1, "BC ISSQN", _reais(issqn.base_calculo)),
            Campo(1, 1, "Alíquota Aplicada", nt.percentual(issqn.aliquota)),
            Campo(2, 1, "Retenção do ISSQN", nt.descrever(nt.RETENCAO_ISSQN, issqn.retencao)),
            Campo(3, 1, "ISSQN Apurado", _reais(issqn.valor)),
        )
    )


def _federal(folha: _Folha, dados: DanfseData) -> None:
    federal = dados.federal
    folha.bloco(
        "TRIBUTAÇÃO FEDERAL (EXCETO CBS)",
        (
            Campo(1, 1, "IRRF", _reais(federal.ret_irrf)),
            Campo(2, 1, "Contribuição Previdenciária - Retida", _reais(federal.ret_cp)),
            Campo(3, 1, "Contribuições Sociais - Retidas", _reais(federal.contribuicoes_retidas)),
        ),
    )
    if federal.imprime_pis_cofins:
        folha.linha(
            (
                Campo(0, 1, "PIS - Débito Apuração Própria", _reais(federal.pis_debito)),
                Campo(1, 1, "COFINS - Débito Apuração Própria", _reais(federal.cofins_debito)),
                Campo(
                    2,
                    2,
                    "Descrição Contrib. Sociais - Retidas",
                    nt.descrever(nt.RETENCAO_PIS_COFINS, federal.ret_pis_cofins),
                ),
            )
        )


def _ibscbs(folha: _Folha, dados: DanfseData) -> None:
    g = dados.ibscbs
    local = _juntar(
        g.indicador_operacao,
        g.codigo_localidade_incidencia,
        g.nome_localidade_incidencia,
        g.uf_localidade_incidencia,
    )
    folha.bloco(
        "TRIBUTAÇÃO IBS / CBS",
        (
            Campo(1, 1, "CST / cClassTrib", g.cst_class),
            Campo(
                2,
                2,
                "Indicador de Operação / Código IBGE Incidência / Município Incidência / Sigla UF",
                local,
            ),
        ),
    )
    reducoes = (g.reducao_aliquota_uf, g.reducao_aliquota_mun, g.reducao_aliquota_cbs)
    folha.linha(
        (
            Campo(0, 1, "Ajustes da Base de Cálculo", _reais(g.ajustes_base)),
            Campo(1, 1, "Base de Cálculo Após Ajustes", _reais(g.base_calculo)),
            Campo(
                2,
                1,
                "Red. Alíquota IBS / Red. Alíquota CBS",
                _juntar(*(nt.percentual(valor) for valor in reducoes)),
            ),
            Campo(
                3,
                1,
                "Alíquota - IBS UF / IBS Mun",
                _juntar(nt.percentual(g.aliquota_ibs_uf), nt.percentual(g.aliquota_ibs_mun)),
            ),
        )
    )
    folha.linha(
        (
            Campo(0, 1, "Alíq. Efetiva Municipal - IBS", nt.percentual(g.aliquota_efetiva_mun)),
            Campo(1, 1, "Valor Apurado Municipal - IBS", _reais(g.valor_ibs_mun)),
            Campo(2, 1, "Alíq. Efetiva Estadual - IBS", nt.percentual(g.aliquota_efetiva_uf)),
            Campo(3, 1, "Valor Apurado Estadual - IBS", _reais(g.valor_ibs_uf)),
        )
    )
    folha.linha(
        (
            Campo(0, 1, "Valor Total Apurado - IBS", _reais(g.total_ibs)),
            Campo(1, 1, "Alíquota - CBS", nt.percentual(g.aliquota_cbs)),
            Campo(2, 1, "Alíquota Efetiva - CBS", nt.percentual(g.aliquota_efetiva_cbs)),
            Campo(3, 1, "Valor Total Apurado - CBS", _reais(g.valor_cbs)),
        )
    )


def _simples(folha: _Folha, dados: DanfseData) -> None:
    s = dados.simples
    valores = (s.receita_bruta, s.aliquota_ibs, s.valor_ibs, s.aliquota_cbs, s.valor_cbs)
    # Item 2.3.3: o não optante não tem o bloco. Valor informado nunca é escondido.
    if not any(valores) and dados.prestador.opcao_simples in ("", "1"):
        return
    folha.bloco(
        "SIMPLES NACIONAL",
        (Campo(1, 3, "Receita Bruta no Simples Nacional", _reais(s.receita_bruta)),),
    )
    if any(valores[1:]):
        folha.linha(
            (
                Campo(
                    0, 1, "Alíq. Total do IBS no Simples Nacional", nt.percentual(s.aliquota_ibs)
                ),
                Campo(1, 1, "Valor Apurado do IBS no Simples Nacional", _reais(s.valor_ibs)),
                Campo(2, 1, "Alíq. da CBS no Simples Nacional", nt.percentual(s.aliquota_cbs)),
                Campo(3, 1, "Valor Apurado da CBS no Simples Nacional", _reais(s.valor_cbs)),
            )
        )


def _totais(folha: _Folha, dados: DanfseData) -> None:
    t = dados.totais
    folha.bloco(
        "VALOR TOTAL DA NFS-e",
        (
            Campo(1, 1, "VALOR DA OPERAÇÃO / SERVIÇO", _reais(t.valor_servico), True),
            Campo(2, 1, "Desconto Incondicionado", _reais(t.desconto_incondicionado)),
            Campo(3, 1, "Desconto Condicionado", _reais(t.desconto_condicionado)),
        ),
        LINHA_TOTAIS,
    )
    folha.fundo(COLUNAS[3], folha.y + 0.03, DIREITA - COLUNAS[3] - 0.02, LINHA_TOTAIS - 0.08)
    folha.linha(
        (
            Campo(0, 1, "Total das Retenções (ISSQN / Federais)", _reais(t.total_retencoes)),
            Campo(1, 1, "VALOR LÍQUIDO DA NFS-e", _reais(t.valor_liquido), True),
            Campo(2, 1, "Total do IBS/CBS", _reais(dados.ibscbs.total_ibs_cbs)),
            # Sem o grupo IBSCBS o campo reflete o `vLiq` da NFS-e (item 2.4.5, p. 22).
            Campo(
                3,
                1,
                "VALOR LÍQUIDO DA NFS-e + IBS/CBS",
                _reais(t.valor_liquido_mais_ibs_cbs or t.valor_liquido),
                True,
            ),
        ),
        LINHA_TOTAIS,
    )


def _linha_dos_tributos(dados: DanfseData) -> str:
    aproximados = dados.tributos_aproximados
    if aproximados.simples_nacional:
        return f"Alíquota no Simples Nacional: {aproximados.simples_nacional}"
    return (
        "Totais Aproximados dos Tributos cfe. Lei nº 12.741/2012: "
        f"Federais: {aproximados.federal or TRACO}; "
        f"Estaduais: {aproximados.estadual or TRACO}; "
        f"Municipais: {aproximados.municipal or TRACO};"
    )


def _servico_e_complementares(folha: _Folha, dados: DanfseData) -> None:
    """Serviço prestado, os blocos de valores e as informações complementares.

    A descrição e as informações complementares crescem no espaço que sobra (itens 2.3 e 2.4.5); a altura dos blocos
    entre as duas é medida antes, numa folha de rascunho.
    """
    folha.bloco(
        "SERVIÇO PRESTADO",
        (
            Campo(
                1,
                1,
                "Código de Tributação Nacional / Municipal",
                _juntar(
                    nt.tributacao_nacional(dados.codigo_tributacao),
                    dados.codigo_tributacao_municipal,
                ),
            ),
            Campo(2, 1, "Código da NBS", nt.nbs(dados.codigo_nbs)),
            Campo(
                3,
                1,
                "Local da Prestação / Sigla UF / País",
                _juntar(
                    dados.local_prestacao_nome, dados.local_prestacao_uf, dados.local_prestacao_pais
                ),
            ),
        ),
    )
    # A descrição do código de tributação não tem rótulo no modelo.
    folha.paragrafo(_quebrar(_limitar(dados.descricao_tributacao, LIMITE_CODIGO), 2))
    if dados.codigo_atividade_sn:
        folha.linha(
            (Campo(0, 4, "Código da Atividade do Simples Nacional", dados.codigo_atividade_sn),)
        )

    blocos = (_issqn, _federal, _ibscbs, _simples, _totais)
    rascunho = _Folha(canvas.Canvas(BytesIO(), pagesize=A4))
    rascunho.y = 0
    for bloco in blocos:
        bloco(rascunho, dados)
    # Rótulo da descrição, rótulo do bloco final e a folga até a borda.
    sobra = BASE - folha.y - rascunho.y - 0.36 - 0.40 - 0.12
    linhas_livres = int(sobra / PASSO)
    tributos = _quebrar(_linha_dos_tributos(dados), 2)
    # A descrição só ocupa o que os campos que saem inteiros deixam.
    contribuinte, demais = _separar_contribuinte(dados.informacoes_complementares)
    minimo = _limitar(contribuinte, len(ROTULO_DO_CONTRIBUINTE))
    reserva = len(_linhas_complementares([minimo, *demais])) + len(tributos)

    descricao = _quebrar(
        _limitar(dados.descricao_servico, LIMITE_DESCRICAO) or TRACO,
        max(1, linhas_livres - max(RESERVA_DE_COMPLEMENTARES, reserva)),
    )
    folha.texto(
        COLUNAS[0] + 0.08, folha.y + 0.23, 10.0, "Descrição do Serviço", fonte=NEGRITO, corpo=6
    )
    folha.y += 0.30
    folha.paragrafo(descricao)
    # As complementares ficam com o que a descrição deixou; a linha dos tributos é fixa (item 2.4.5).
    abaixo = 0.06 + rascunho.y + 0.40
    livres = int((BASE - folha.y - abaixo - 0.08) / PASSO) - len(tributos)
    linhas = _complementares(dados.informacoes_complementares, livres)
    # O que sobra da página aumenta o quadro da descrição (itens 2.3.1 a 2.3.4).
    folha.y += max(0.0, BASE - 0.08 - folha.y - abaixo - PASSO * (len(linhas) + len(tributos)))
    folha.y += 0.06
    for bloco in blocos:
        bloco(folha, dados)

    folha.divisoria(folha.y)
    folha.texto(
        COLUNAS[0] + 0.08,
        folha.y + 0.30,
        10.0,
        "INFORMAÇÕES COMPLEMENTARES",
        fonte=NEGRITO,
        corpo=CORPO_TITULO,
    )
    folha.y += 0.40
    folha.paragrafo(linhas)
    folha.paragrafo(tributos)


def gerar_danfse(dados: DanfseData, *, simulacao: bool = False) -> bytes:
    """Gera o PDF do DANFSe, numa página, e devolve os bytes.

    `simulacao` é o ambiente gravado no registro do documento: tira o aviso de homologação, porque a faixa "SEM VALOR
    FISCAL" (`app.danfe.marca_dagua`) é a marca dele.
    """
    buffer = BytesIO()
    pdf = novo_canvas(buffer, classe=_CanvasDoDanfse, pagesize=A4)
    pdf.setTitle(f"DANFSe {dados.chave_acesso or dados.numero}")
    pdf.setAuthor(dados.prestador.nome or "open_notas_br")
    pdf.setSubject(VERSAO_DANFSE)

    folha = _Folha(pdf)
    _cabecalho(folha, dados, simulacao=simulacao)
    _identificacao(folha, dados)
    _partes(folha, dados)
    _servico_e_complementares(folha, dados)
    pdf.setLineWidth(1)
    pdf.rect(
        ESQUERDA * cm, ALTURA - BASE * cm, (DIREITA - ESQUERDA) * cm, (BASE - TOPO) * cm, fill=0
    )

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
