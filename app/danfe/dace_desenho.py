"""Desenho da DACE nos dois modelos do Manual DC-e, Anexo II §2.5: a completa em quadros e a resumida em linhas
centralizadas, ambas em A4 retrato (o anexo admite retrato ou paisagem, §2.4.1).

Nada é cortado: o valor quebra na largura da célula, a célula cresce e o que passa do fim da folha continua na
seguinte, que repete o cabeçalho (§2.3) e o título do quadro. Nenhum fundo é preenchido, para não encobrir a marca
d'água.
"""

from __future__ import annotations

from collections.abc import Sequence
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.comum import (
    ALTURA_CODIGO_TRANSPORTE,
    VERMELHO,
    chave_em_blocos,
    desenhar_codigo_da_chave,
    desenhar_qr,
    qr_para_imagem,
)
from app.danfe.dce import DadosDace, avisos_da_dace, numero_com_mascara, texto_do_protocolo
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import para_repetir, quebrar
from app.danfe.quadros import Estilo, Folha

ESTILO = Estilo(
    altura_da_folha=297,
    margem=8,
    normal="Helvetica",
    negrito="Helvetica-Bold",
    corpo_titulo=9,
    corpo_rotulo=6,
    corpo_valor=8.5,
)
UTIL = 194.0
#: Onde termina a área de desenho de uma folha.
FIM = 289.0
PASSO = 3.6
#: Altura de uma célula sem contar as linhas do valor.
BASE = 4.6
ALTURA_DA_BARRA = 5.5
TITULO = "DECLARAÇÃO AUXILIAR DE CONTEÚDO ELETRÔNICA"
COLUNAS_DOS_BENS = (("ITEM", 21.0), ("DESCRIÇÃO", 103.0), ("QUANTIDADE", 34.0), ("VALOR", 36.0))
LADO_DO_QR = 32.0

#: Uma linha de texto e se ela é aviso (sai em negrito e vermelho, como nos outros impressos).
Linha = tuple[str, bool]


def _quebrado(
    valor: str, largura: float, *, negrito: bool = False, corpo: float = 0
) -> list[Linha]:
    fonte = ESTILO.negrito if negrito else ESTILO.normal
    largura_util = (largura - 2 * ESTILO.recuo) * mm
    partes = quebrar(valor, fonte, corpo or ESTILO.corpo_valor, largura_util)
    return [(parte, negrito) for parte in partes if parte]


class _Dace:
    def __init__(self, pdf: canvas.Canvas, dados: DadosDace, repetidos: DadosDace, total: int):
        self.pdf = pdf
        self.folha = Folha(pdf, ESTILO)
        self.dados = dados
        self.repetidos = repetidos
        self.total = total
        self.paginas = 1
        self.titulo_em_curso = ""
        self.colunas_em_curso = False
        self.y = self._cabecalho()

    # ------------------------------------------------------------------ peças
    def _linhas(
        self, x: float, y: float, largura: float, linhas: Sequence[Linha], *, corpo: float = 0
    ) -> None:
        """Linhas centralizadas na célula, a primeira com a base em `y`."""
        for indice, (texto, negrito) in enumerate(linhas):
            self.pdf.setFillColor(VERMELHO if negrito else colors.black)
            self.folha.texto(
                x + largura / 2,
                y + indice * PASSO,
                texto,
                fonte=ESTILO.negrito if negrito else ESTILO.normal,
                corpo=corpo,
                alinhar="c",
            )
        self.pdf.setFillColor(colors.black)

    def _celula(
        self,
        x: float,
        y: float,
        largura: float,
        altura: float,
        rotulo: str,
        linhas: Sequence[Linha],
    ) -> None:
        self.folha.caixa(x, y, largura, altura)
        if rotulo:
            self.folha.texto(x + ESTILO.recuo, y + 2.6, rotulo, corpo=ESTILO.corpo_rotulo)
            self._linhas(x, y + 6.4, largura, linhas)
        else:
            self._linhas(x, y + 3.9, largura, linhas)

    def _fila(self, celulas: Sequence[tuple[str, float, list[Linha]]]) -> None:
        """Células lado a lado; o que não cabe na folha continua na seguinte."""
        total = max(1, *(len(linhas) for _, _, linhas in celulas))
        base = BASE if any(rotulo for rotulo, _, _ in celulas) else 1.6
        posicao = 0
        while True:
            cabem = int((FIM - self.y - base) / PASSO)
            # Muda de folha antes de dividir o que caberia inteiro numa folha nova.
            if cabem < 1 or (posicao == 0 and cabem < total <= 40):
                self._nova_pagina()
                continue
            quantas = min(cabem, total - posicao)
            altura = base + quantas * PASSO + 0.6
            x = ESTILO.margem
            for rotulo, largura, linhas in celulas:
                trecho = linhas[posicao : posicao + quantas]
                self._celula(x, self.y, largura, altura, rotulo, trecho)
                x += largura
            self.y += altura
            posicao += quantas
            if posicao >= total:
                return
            self._nova_pagina()

    def _barra(self, partes: Sequence[tuple[str, float]]) -> None:
        x = ESTILO.margem
        for titulo, largura in partes:
            self.folha.caixa(x, self.y, largura, ALTURA_DA_BARRA)
            self.folha.texto(
                x + largura / 2, self.y + 3.9, titulo, corpo=ESTILO.corpo_titulo, alinhar="c"
            )
            x += largura
        self.y += ALTURA_DA_BARRA

    def _quadro(self, titulo: str, altura_minima: float) -> None:
        """Título do quadro, na mesma folha que a primeira linha dele."""
        self.titulo_em_curso = ""
        if self.y + ALTURA_DA_BARRA + altura_minima > FIM:
            self._nova_pagina()
        self.titulo_em_curso = titulo
        self._barra([(titulo, UTIL)])

    def _nova_pagina(self) -> None:
        self.pdf.showPage()
        self.paginas += 1
        self.pdf.setLineWidth(0.5)
        self.y = self._cabecalho()
        # A folha adicional leva a identificação do emitente com a mesma disposição da primeira (§2.3).
        interrompido, self.titulo_em_curso = self.titulo_em_curso, ""
        colunas, self.colunas_em_curso = self.colunas_em_curso, False
        self.remetente(self.repetidos)
        self.titulo_em_curso, self.colunas_em_curso = interrompido, colunas
        if self.titulo_em_curso:
            self._barra([(self.titulo_em_curso, UTIL)])
        if self.colunas_em_curso:
            self._titulos_das_colunas()

    # ------------------------------------------------------------- cabeçalho
    def _cabecalho(self) -> float:
        d, f, x, y = self.repetidos, self.folha, ESTILO.margem, ESTILO.margem
        esquerda, direita = 52.0, UTIL - 52.0
        altura = 41.0
        f.caixa(x, y, esquerda, altura)
        centro = x + esquerda / 2
        f.texto(centro, y + 6, "DACE", fonte=ESTILO.negrito, corpo=15, alinhar="c")
        f.texto(centro, y + 10.5, "DECLARAÇÃO AUXILIAR DE", alinhar="c")
        f.texto(centro, y + 14, "CONTEÚDO ELETRÔNICA", alinhar="c")
        f.texto(centro, y + 22, f"Nº {numero_com_mascara(d.numero)}", corpo=10, alinhar="c")
        f.texto(centro, y + 26.5, f"SÉRIE {d.serie}", corpo=10, alinhar="c")
        f.texto(centro, y + 36, f"FOLHA {self.paginas:02d}/{self.total:02d}", alinhar="c")

        x2 = x + esquerda
        f.caixa(x2, y, direita, 21)
        if d.chave:
            desenhar_codigo_da_chave(
                self.pdf,
                d.chave,
                (x2 + 2) * mm,
                f.y(y + 1.5),
                ALTURA_CODIGO_TRANSPORTE,
                largura_maxima=(direita - 4) * mm,
                centralizar=True,
            )
        f.texto(x2 + direita / 2, y + 19.7, chave_em_blocos(d.chave), alinhar="c")
        self._celula(x2, y + 21, 70, 10, "DATA DE EMISSÃO", _quebrado(d.emissao, 70))
        self._celula(
            x2 + 70,
            y + 21,
            direita - 70,
            10,
            "MODALIDADE DO TRANSPORTE",
            _quebrado(d.modalidade, direita - 70)[:1],
        )
        protocolo = texto_do_protocolo(d)
        self._celula(
            x2,
            y + 31,
            direita,
            10,
            "PROTOCOLO DE AUTORIZAÇÃO",
            _quebrado(protocolo, direita)[:1],
        )
        return y + altura

    # ----------------------------------------------------------------- corpo
    def pessoa(self, titulo: str, papel: str, campos: tuple[str, str, str, str]) -> None:
        documento, nome, cidade, endereco = campos
        self._quadro(titulo, 20)
        self._fila(
            [
                (f"CNPJ/CPF {papel}", 52, _quebrado(documento, 52)),
                (f"NOME {papel}", UTIL - 52, _quebrado(nome, UTIL - 52)),
            ]
        )
        self._fila(
            [
                (f"CIDADE-UF {papel}", 52, _quebrado(cidade, 52)),
                (f"ENDEREÇO {papel}", UTIL - 52, _quebrado(endereco, UTIL - 52)),
            ]
        )

    def remetente(self, d: DadosDace) -> None:
        self.pessoa(
            "IDENTIFICAÇÃO DO REMETENTE (USUÁRIO EMITENTE)",
            "REMETENTE",
            (d.remetente_documento, d.remetente_nome, d.remetente_cidade, d.remetente_endereco),
        )

    def emissor(self) -> None:
        d = self.dados
        self._quadro("IDENTIFICAÇÃO DO FISCO, MARKETPLACE ou TRANSPORTADORA", 10)
        self._fila(
            [
                ("CNPJ FISCO/ MARKET/ TRANSP", 52, _quebrado(d.emissor_cnpj, 52)),
                (
                    "NOME FISCO/ MARKETPLACE/ TRANSPORTADORA",
                    UTIL - 52,
                    _quebrado(d.emissor_nome, UTIL - 52),
                ),
            ]
        )

    def _titulos_das_colunas(self) -> None:
        self._barra(COLUNAS_DOS_BENS)

    def bens(self) -> None:
        d = self.dados
        self._quadro("IDENTIFICAÇÃO DOS BENS OU MERCADORIAS", 20)
        self._titulos_das_colunas()
        self.colunas_em_curso = True
        for item in d.itens:
            valores = (item.numero, item.descricao, item.quantidade, item.valor)
            self._fila(
                [
                    ("", largura, _quebrado(valor, largura))
                    for valor, (_, largura) in zip(valores, COLUNAS_DOS_BENS, strict=True)
                ]
            )
        self.colunas_em_curso = False
        self._fila(
            [
                ("", UTIL / 2, [("VALOR TOTAL", False)]),
                ("", UTIL / 2, _quebrado(d.total, UTIL / 2)),
            ]
        )

    def adicionais(self) -> None:
        d, metade = self.dados, UTIL / 2
        self._quadro("DADOS ADICIONAIS", 20)
        # A frase de homologação é do quadro "Informações Complementares" (Anexo II §2), antes do texto da DC-e. O
        # aviso que não cabe inteiro em meia folha toma uma linha própria, da largura do quadro.
        complementares: list[Linha] = []
        longos: list[Linha] = []
        for aviso in avisos_da_dace(d):
            linhas = _quebrado(aviso, metade, negrito=True)
            if len(linhas) == 1:
                complementares += linhas
            else:
                longos += _quebrado(aviso, UTIL, negrito=True)
        if longos:
            self._fila([("", UTIL, longos)])
        self._fila(
            [
                (
                    "INFORMAÇÕES COMPLEMENTARES",
                    metade,
                    complementares + _quebrado(d.informacoes_complementares, metade),
                ),
                (
                    "INFORMAÇÕES ADICIONAIS DO FISCO",
                    metade,
                    _quebrado(d.informacoes_fisco, metade),
                ),
            ]
        )

    def qr_e_observacoes(self) -> None:
        d = self.dados
        self.titulo_em_curso = ""
        imagem = qr_para_imagem(d.qr_code)
        coluna = 52.0 if imagem is not None else 0.0
        largura = UTIL - coluna
        linhas = _paragrafos(d.observacoes, largura, 7.5)
        altura = max(len(linhas) * 3.1 + 4, LADO_DO_QR + 8)
        if self.y + ALTURA_DA_BARRA + altura > FIM:
            self._nova_pagina()
        barra = [("QR-CODE", coluna)] if imagem is not None else []
        self._barra([*barra, ("OBSERVAÇÕES", largura)])
        x = ESTILO.margem + coluna
        self.folha.caixa(x, self.y, largura, altura)
        for indice, texto in enumerate(linhas):
            self.folha.texto(x + ESTILO.recuo, self.y + 4 + indice * 3.1, texto, corpo=7.5)
        if imagem is not None:
            self.folha.caixa(ESTILO.margem, self.y, coluna, altura)
            desenhar_qr(
                self.pdf,
                imagem,
                (ESTILO.margem + (coluna - LADO_DO_QR) / 2) * mm,
                self.folha.y(self.y + (altura + LADO_DO_QR) / 2),
                LADO_DO_QR * mm,
            )
        self.y += altura

    def completa(self) -> None:
        d = self.dados
        self.remetente(d)
        self.pessoa(
            "IDENTIFICAÇÃO DO DESTINATÁRIO",
            "DESTINATÁRIO",
            (
                d.destinatario_documento,
                d.destinatario_nome,
                d.destinatario_cidade,
                d.destinatario_endereco,
            ),
        )
        self.emissor()
        self.bens()
        self.adicionais()
        self.qr_e_observacoes()


def _paragrafos(textos: Sequence[str], largura: float, corpo: float) -> list[str]:
    """As linhas dos textos, um parágrafo por texto, com uma linha em branco entre eles."""
    linhas: list[str] = []
    for texto in filter(None, textos):
        if linhas:
            linhas.append("")
        linhas += [parte for parte, _ in _quebrado(texto, largura, corpo=corpo)]
    return linhas


def _resumida(pdf: canvas.Canvas, d: DadosDace) -> None:
    """A DACE sem os itens, na ordem e no desenho do §2.5.2: uma caixa com as linhas centralizadas."""
    folha = Folha(pdf, ESTILO)
    largura, x = UTIL, ESTILO.margem
    centro = x + largura / 2
    y = ESTILO.margem

    def linha(texto: str, *, negrito: bool = False) -> None:
        nonlocal y
        for parte, forte in _quebrado(texto, largura, negrito=negrito) or [("", False)]:
            y += 4.0
            pdf.setFillColor(VERMELHO if forte else colors.black)
            folha.texto(
                centro,
                y,
                parte,
                fonte=ESTILO.negrito if forte else ESTILO.normal,
                alinhar="c",
            )
        pdf.setFillColor(colors.black)

    folha.caixa(x, y, largura, 6)
    folha.texto(centro, y + 4.2, f"DACE RESUMIDA - {TITULO}", corpo=9, alinhar="c")
    y += 6
    linha(f"Nº {numero_com_mascara(d.numero)}    SÉRIE {d.serie}")
    linha(f"DATA DE EMISSÃO: {d.emissao}")
    linha(f"PROTOCOLO DE AUTORIZAÇÃO: {texto_do_protocolo(d)}")
    linha(f"MODALIDADE DO TRANSPORTE: {d.modalidade}")
    for aviso in avisos_da_dace(d):
        linha(aviso, negrito=True)
    y += 4
    linha(f"CNPJ/CPF REMETENTE (USUÁRIO EMITENTE): {d.remetente_documento}")
    linha(f"NOME REMETENTE: {d.remetente_nome}")
    linha(f"CIDADE-UF REMETENTE: {d.remetente_cidade}")
    linha(f"ENDEREÇO REMETENTE: {d.remetente_endereco}")
    y += 4
    linha(f"CNPJ/CPF DESTINATÁRIO: {d.destinatario_documento}")
    linha(f"NOME DESTINATÁRIO: {d.destinatario_nome}")
    linha(f"CIDADE-UF DESTINATÁRIO: {d.destinatario_cidade}")
    linha(f"ENDEREÇO DESTINATÁRIO: {d.destinatario_endereco}")
    y += 4
    linha(f"CNPJ FISCO/ MARKETPLACE/ TRANSPORTADOR: {d.emissor_cnpj}")
    linha(f"NOME FISCO/ MARKETPLACE/ TRANSPORTADOR: {d.emissor_nome}")
    y += 8

    imagem = qr_para_imagem(d.qr_code)
    coluna = 45.0 if imagem is not None else 0.0
    obs = _paragrafos(d.observacoes, largura - coluna, 7)
    altura = max(len(obs) * 3.0, LADO_DO_QR)
    for indice, texto in enumerate(obs):
        folha.texto(x + coluna + ESTILO.recuo, y + 2.5 + indice * 3.0, texto, corpo=7)
    if imagem is not None:
        desenhar_qr(
            pdf,
            imagem,
            (x + (coluna - LADO_DO_QR) / 2) * mm,
            folha.y(y + LADO_DO_QR),
            LADO_DO_QR * mm,
        )
    y += altura + 3
    linha("Chave de Acesso DC-e")
    linha(chave_em_blocos(d.chave))
    folha.caixa(x, ESTILO.margem, largura, y + 2.5 - ESTILO.margem)


def desenhar(dados: DadosDace, *, resumida: bool) -> bytes:
    """A DACE em PDF. A completa é desenhada duas vezes, para o "FOLHA n/N" sair certo."""
    repetidos = para_repetir(dados)

    def passada(total: int) -> tuple[bytes, int]:
        buffer = BytesIO()
        pdf = novo_canvas(buffer, pagesize=A4)
        pdf.setTitle(f"DACE {dados.chave}")
        pdf.setLineWidth(0.5)
        if resumida:
            _resumida(pdf, dados)
            paginas = 1
        else:
            dace = _Dace(pdf, dados, repetidos, total)
            dace.completa()
            paginas = dace.paginas
        pdf.showPage()
        pdf.save()
        return buffer.getvalue(), paginas

    return passada(passada(1)[1])[0]


__all__ = ["desenhar"]
