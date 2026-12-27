"""Geração local do DANFSe em PDF.

Por que **ReportLab** e não WeasyPrint: o serviço precisa gerar PDF no container
Linux *e* na máquina do desenvolvedor (Windows). WeasyPrint depende de pango/cairo
nativos, que no Windows são uma fonte recorrente de "não roda aqui"; ReportLab é
Python puro e produz o mesmo resultado nos dois. O DANFSe é formulário de posições
fixas — o modelo de canvas do ReportLab encaixa melhor que HTML/CSS.

Regras do produto:

- **Toda informação vem do XML.** Nenhum campo é recalculado aqui; se o XML não
  tem o dado, a célula mostra traço (NT 008, nota 12) e o rodapé lista o que faltou.
- **Código sai com a descrição do leiaute, e data, valor e documento no formato brasileiro**
  (NT 008 v1.03, item 2.4.5): `app/danfse/apresentacao.py`.
- **O XML prevalece sobre o PDF.** Se divergirem, vale o autorizado.
- Nota sem IBS/CBS imprime o bloco com "não informado", em vez de omitir a seção —
  a NT 008 v2 prevê a seção, e seção ausente é ambígua para quem confere.

Leiaute: blocos da NT 008 (identificação, prestador, tomador, destinatário,
intermediário, serviço, ISSQN, federal, IBS/CBS, totais, informações complementares),
em linhas de células com o rótulo sobre o valor. Linha sem nenhum valor é suprimida
(NT 008, nota 5). Valor maior que a célula quebra linha dentro dela — dado de
documento fiscal nunca é cortado; reticências só em rótulo. Conteúdo que não cabe na
página continua na seguinte, que abre com "DANFSe — continuação", a chave de acesso e,
em homologação, o aviso de sem validade; com mais de uma página, todas são numeradas.
"""

from __future__ import annotations

from collections.abc import Sequence
from io import BytesIO

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.comum import ALTURA_CODIGO, desenhar_codigo_da_chave, fundo_branco
from app.danfe.deterministico import novo_canvas
from app.danfse import apresentacao as nt
from app.danfse.model import DanfseData, Pessoa

LARGURA, ALTURA = A4
MARGEM = 12 * mm
LARGURA_UTIL = LARGURA - 2 * MARGEM
#: Abaixo disto fica o rodapé: conteúdo que passar daqui vai para a página seguinte.
LIMITE_INFERIOR = MARGEM + 13 * mm
ALTURA_CELULA = 5.0 * mm
ALTURA_LINHA_TEXTO = 3.0 * mm
TAMANHO_QR = 20 * mm
#: O código de barras divide a linha com o texto e o QR Code; os 50 dígitos ficam com módulo de 0,24 mm.
LARGURA_MAXIMA_DO_CODIGO = 80 * mm
CINZA = colors.HexColor("#e8e8e8")
ESCURO = colors.HexColor("#222222")
LINHA = colors.HexColor("#999999")
ROTULO = colors.HexColor("#555555")
VERMELHO = colors.HexColor("#cc0000")

FONTE_ROTULO = ("Helvetica", 5.2)
FONTE_VALOR = ("Helvetica-Bold", 6.8)
TRACO = "-"
RETICENCIAS = "..."

#: Textos fixos da NT 008 (quadro do QR code e notas 2 e 3).
TEXTO_QR = (
    "A autenticidade desta NFS-e pode ser verificada",
    "pela leitura deste código QR ou pela consulta da",
    "chave de acesso no portal nacional da NFS-e",
)
TOMADOR_NAO_IDENTIFICADO = "TOMADOR/ADQUIRENTE DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
DESTINATARIO_NAO_IDENTIFICADO = "DESTINATÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
DESTINATARIO_E_TOMADOR = "O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE DA OPERAÇÃO"
INTERMEDIARIO_NAO_IDENTIFICADO = "INTERMEDIÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e"
SEM_VALIDADE = "NFS-e SEM VALIDADE JURÍDICA"
#: Descrição do cabeçalho: "DANFSe v2.1" desde a NT 008 v1.03 (02/12/2026), item 2.4.3. O gerador oficial fixado no
#: oráculo (tag 1.0.0, 22/10/2026) ainda imprime "DANFSe v2.0", da NT 008 v1.02.
VERSAO_DANFSE = "DANFSe v2.1"
#: `tpAmb` de homologação (produção restrita): o cabeçalho leva o aviso acima (NT 008, 2.4.3).
TIPO_AMBIENTE_HOMOLOGACAO = "2"

#: (rótulo, valor, fração da largura útil)
Celula = tuple[str, str, float]

#: Altura do título de bloco; `titulo` reserva e consome exatamente isto (mais uma linha de células).
ALTURA_TITULO = 4.8 * mm
#: Cada linha a mais de um valor que quebrou dentro da célula.
ALTURA_LINHA_CELULA = 2.7 * mm
#: Faixa do topo das páginas de continuação.
ALTURA_CONTINUACAO = 10 * mm
FONTE_TEXTO_LONGO = ("Helvetica-Bold", 6.8)


def _caber(texto: str, fonte: tuple[str, float], largura: float) -> str:
    """Corta o **rótulo** com reticências para caber na largura. Valor nunca passa por aqui."""
    nome, tamanho = fonte
    if stringWidth(texto, nome, tamanho) <= largura:
        return texto
    while texto and stringWidth(texto + RETICENCIAS, nome, tamanho) > largura:
        texto = texto[:-1]
    return texto.rstrip() + RETICENCIAS


def _linhas(texto: str, fonte: tuple[str, float], largura: float) -> list[str]:
    """Quebra o texto em linhas que cabem na largura, sem perder nada.

    Quebra entre palavras; palavra que sozinha não cabe (e-mail, URL) quebra por caractere.
    """
    nome, tamanho = fonte

    def cabe(trecho: str) -> bool:
        return stringWidth(trecho, nome, tamanho) <= largura

    linhas: list[str] = []
    atual = ""
    for palavra in texto.split():
        candidato = f"{atual} {palavra}" if atual else palavra
        if cabe(candidato):
            atual = candidato
            continue
        if atual:
            linhas.append(atual)
        while not cabe(palavra):
            corte = next((i for i in range(len(palavra) - 1, 1, -1) if cabe(palavra[:i])), 1)
            linhas.append(palavra[:corte])
            palavra = palavra[corte:]
        atual = palavra
    if atual:
        linhas.append(atual)
    return linhas or [""]


def _juntar(*partes: str) -> str:
    """Valores compostos da NT 008 ("Município / UF"); traço na parte ausente, vazio se nenhuma."""
    if not any(partes):
        return ""
    return " / ".join(parte or TRACO for parte in partes)


def _formatar_chave(chave: str) -> str:
    """Agrupa a chave em blocos de 4 para leitura humana."""
    return " ".join(chave[i : i + 4] for i in range(0, len(chave), 4))


class _Desenhista:
    """Acumula o desenho do PDF com controle de posição vertical e de página.

    `total_paginas` só é conhecido depois de uma primeira passada (ver `gerar_danfse`); com ele,
    toda página recebe "Página X de Y" quando o documento tem mais de uma.
    """

    def __init__(
        self, canvas_pdf: canvas.Canvas, dados: DanfseData, total_paginas: int | None = None
    ) -> None:
        self.pdf = canvas_pdf
        self.dados = dados
        self.total_paginas = total_paginas
        self.pagina = 1
        self.y = ALTURA - MARGEM

    def numerar(self) -> None:
        """ "Página X de Y" no rodapé, só quando o documento tem mais de uma página."""
        if self.total_paginas and self.total_paginas > 1:
            self.pdf.setFont("Helvetica", 6)
            self.pdf.setFillColor(ROTULO)
            self.pdf.drawRightString(
                LARGURA - MARGEM,
                MARGEM + 10 * mm,
                f"Página {self.pagina} de {self.total_paginas}",
            )

    def _nova_pagina(self) -> None:
        """Fecha a página e abre a de continuação com o que liga a folha ao documento."""
        self.numerar()
        self.pdf.showPage()
        self.pagina += 1
        topo = ALTURA - MARGEM
        self.pdf.setFont("Helvetica-Bold", 9)
        self.pdf.setFillColor(ESCURO)
        self.pdf.drawString(MARGEM, topo, "DANFSe — continuação")
        self.pdf.setFont("Helvetica", 7)
        self.pdf.drawString(
            MARGEM, topo - 3.6 * mm, f"Chave de acesso: {_formatar_chave(self.dados.chave_acesso)}"
        )
        if self.dados.tipo_ambiente == TIPO_AMBIENTE_HOMOLOGACAO:
            self.pdf.setFont("Helvetica-Bold", 8)
            self.pdf.setFillColor(VERMELHO)
            self.pdf.drawRightString(LARGURA - MARGEM, topo, SEM_VALIDADE)
        self.y = topo - ALTURA_CONTINUACAO

    def _garantir(self, altura: float) -> None:
        if self.y - altura < LIMITE_INFERIOR:
            self._nova_pagina()

    def titulo(self, texto: str) -> None:
        # O título não fica sozinho no pé da página: leva junto espaço para uma linha.
        self._garantir(ALTURA_TITULO + ALTURA_CELULA)
        self.pdf.setFillColor(CINZA)
        self.pdf.rect(MARGEM, self.y - 4.0 * mm, LARGURA_UTIL, 4.2 * mm, fill=1, stroke=0)
        self.pdf.setFont("Helvetica-Bold", 7.6)
        self.pdf.setFillColor(ESCURO)
        self.pdf.drawString(MARGEM + 2 * mm, self.y - 2.9 * mm, texto)
        self.y -= ALTURA_TITULO

    def celulas(self, itens: Sequence[Celula]) -> None:
        """Uma linha de células, rótulo sobre valor. Linha sem nenhum valor não sai (NT 008, nota 5).

        Valor maior que a célula quebra em mais linhas dentro dela (a linha toda cresce): dado de
        documento fiscal não é cortado. Só o rótulo, que é texto fixo nosso, leva reticências.
        """
        if not any(valor for _, valor, _ in itens):
            return
        celulas = [
            (rotulo, _linhas(valor or TRACO, FONTE_VALOR, LARGURA_UTIL * fracao - 1.5 * mm), fracao)
            for rotulo, valor, fracao in itens
        ]
        extras = max(len(linhas) for rotulo, linhas, _ in celulas if rotulo) - 1
        altura = ALTURA_CELULA + extras * ALTURA_LINHA_CELULA
        self._garantir(altura)
        x = MARGEM
        for rotulo, linhas, fracao in celulas:
            if rotulo:  # sem rótulo: célula de preenchimento, só ocupa espaço
                largura = LARGURA_UTIL * fracao - 1.5 * mm
                self.pdf.setFont(*FONTE_ROTULO)
                self.pdf.setFillColor(ROTULO)
                self.pdf.drawString(
                    x + 1 * mm, self.y - 1.9 * mm, _caber(rotulo, FONTE_ROTULO, largura)
                )
                self.pdf.setFont(*FONTE_VALOR)
                self.pdf.setFillColor(ESCURO)
                for i, linha in enumerate(linhas):
                    self.pdf.drawString(
                        x + 1 * mm, self.y - 4.4 * mm - i * ALTURA_LINHA_CELULA, linha
                    )
            x += LARGURA_UTIL * fracao
        self.y -= altura

    def mensagem(self, texto: str) -> None:
        """Bloco com uma frase só (NT 008, notas 2 a 4)."""
        self._garantir(ALTURA_LINHA_TEXTO + 1 * mm)
        self.pdf.setFont("Helvetica-Bold", 7)
        self.pdf.setFillColor(ESCURO)
        self.pdf.drawString(MARGEM + 1 * mm, self.y - 3.0 * mm, texto)
        self.y -= ALTURA_LINHA_TEXTO + 1 * mm

    def texto_longo(self, rotulo: str, valor: str) -> None:
        if not valor:
            return
        if rotulo:
            self._garantir(ALTURA_LINHA_TEXTO * 2)
            self.pdf.setFont(*FONTE_ROTULO)
            self.pdf.setFillColor(ROTULO)
            self.pdf.drawString(MARGEM + 1 * mm, self.y - 2.0 * mm, rotulo)
            self.y -= 2.4 * mm
        for parte in _linhas(valor, FONTE_TEXTO_LONGO, LARGURA_UTIL - 2 * mm):
            self._garantir(ALTURA_LINHA_TEXTO)
            self.pdf.setFont(*FONTE_TEXTO_LONGO)
            self.pdf.setFillColor(ESCURO)
            self.pdf.drawString(MARGEM + 1 * mm, self.y - 2.6 * mm, parte)
            self.y -= ALTURA_LINHA_TEXTO

    def espaco(self, pontos: float = 1.0) -> None:
        self.y -= pontos * mm


def _qr_code(pdf: canvas.Canvas, conteudo: str, x: float, y: float) -> None:
    widget = QrCodeWidget(conteudo)
    esquerda, baixo, direita, cima = widget.getBounds()
    desenho = Drawing(
        TAMANHO_QR,
        TAMANHO_QR,
        transform=[TAMANHO_QR / (direita - esquerda), 0, 0, TAMANHO_QR / (cima - baixo), 0, 0],
    )
    desenho.add(widget)
    fundo_branco(pdf, x, y, TAMANHO_QR, TAMANHO_QR)
    renderPDF.draw(desenho, pdf, x, y)


def _cabecalho(desenho: _Desenhista, dados: DanfseData) -> None:
    pdf = desenho.pdf
    topo = desenho.y
    pdf.setFont("Helvetica-Bold", 11)
    pdf.setFillColor(ESCURO)
    pdf.drawString(MARGEM, topo, VERSAO_DANFSE)
    pdf.setFont("Helvetica", 7)
    pdf.drawString(
        MARGEM,
        topo - 4 * mm,
        "Documento Auxiliar da NFS-e — representação do XML autorizado (NT 008/2026)",
    )
    if dados.tipo_ambiente == TIPO_AMBIENTE_HOMOLOGACAO:
        pdf.setFont("Helvetica-Bold", 9)
        pdf.setFillColor(VERMELHO)
        pdf.drawString(MARGEM, topo - 8 * mm, SEM_VALIDADE)
    pdf.setFont("Helvetica", 6.4)
    pdf.setFillColor(ROTULO)
    pdf.drawRightString(LARGURA - MARGEM, topo, f"Layout {dados.versao_layout or 'n/d'}")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.setFillColor(ESCURO)
    pdf.drawRightString(
        LARGURA - MARGEM,
        topo - 4 * mm,
        f"Município: {_juntar(dados.local_emissao, dados.prestador.uf) or TRACO}",
    )

    # Chave de acesso (Code 128) à esquerda; QR code da consulta pública à direita (NT 008).
    pdf.setFont("Helvetica", 6.6)
    pdf.setFillColor(ROTULO)
    pdf.drawString(MARGEM, topo - 12 * mm, "CHAVE DE ACESSO")
    if dados.chave_acesso:
        desenhar_codigo_da_chave(
            pdf,
            dados.chave_acesso,
            MARGEM,
            topo - 13.5 * mm,
            ALTURA_CODIGO,
            largura_maxima=LARGURA_MAXIMA_DO_CODIGO,
        )
        pdf.setFont("Helvetica", 7)
        pdf.setFillColor(ESCURO)
        pdf.drawString(MARGEM, topo - 27 * mm, _formatar_chave(dados.chave_acesso))
    if dados.qr_code_url:
        x_qr = LARGURA - MARGEM - TAMANHO_QR
        _qr_code(pdf, dados.qr_code_url, x_qr, topo - 7 * mm - TAMANHO_QR)
        pdf.setFont("Helvetica", 5.6)
        pdf.setFillColor(ROTULO)
        for i, linha in enumerate(TEXTO_QR):
            pdf.drawRightString(x_qr - 2 * mm, topo - (14 + 2.6 * i) * mm, linha)
        pdf.setFont("Helvetica", 5.8)
        pdf.drawString(MARGEM, topo - 30.5 * mm, f"Consulta pública: {dados.qr_code_url}")
    desenho.y = topo - 33 * mm


def _bloco_pessoa(desenho: _Desenhista, pessoa: Pessoa, *, prestador: bool = False) -> None:
    desenho.celulas(
        (
            (
                "CNPJ / CPF / NIF",
                pessoa.documento if pessoa.documento_e_nif else nt.documento(pessoa.documento),
                0.24,
            ),
            ("Inscrição municipal", pessoa.inscricao_municipal, 0.18),
            ("Telefone", nt.telefone(pessoa.telefone), 0.18),
            ("E-mail", pessoa.email, 0.40),
        )
    )
    desenho.celulas(
        (
            ("Nome / Nome empresarial", pessoa.nome, 0.50),
            ("Município / UF", _juntar(pessoa.municipio, pessoa.uf), 0.25),
            ("Código IBGE / CEP", _juntar(pessoa.codigo_municipio, nt.cep(pessoa.cep)), 0.25),
        )
    )
    desenho.celulas((("Endereço", pessoa.endereco, 1.0),))
    if prestador:
        desenho.celulas(
            (
                (
                    "Simples Nacional na data de competência",
                    nt.descrever(nt.SIMPLES_NACIONAL, pessoa.opcao_simples),
                    0.36,
                ),
                (
                    "Regime de apuração tributária pelo SN",
                    nt.descrever(nt.REGIME_DO_SIMPLES, pessoa.regime_simples),
                    0.64,
                ),
            )
        )


def gerar_danfse(dados: DanfseData) -> bytes:
    """Gera o PDF do DANFSe e devolve os bytes.

    "Página X de Y" precisa do total, que só se sabe desenhando: a primeira passada conta as
    páginas e, se houver mais de uma, a segunda desenha de novo com a numeração. O número fica no
    rodapé, fora da área de conteúdo, então a segunda passada quebra as páginas nos mesmos pontos.
    """
    pdf, paginas = _desenhar(dados, None)
    if paginas > 1:
        pdf, _ = _desenhar(dados, paginas)
    return pdf


def _desenhar(dados: DanfseData, total_paginas: int | None) -> tuple[bytes, int]:
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=A4)
    pdf.setTitle(f"DANFSe {dados.chave_acesso or dados.numero}")
    pdf.setAuthor(dados.prestador.nome or "open_notas_br")
    pdf.setSubject(VERSAO_DANFSE)

    desenho = _Desenhista(pdf, dados, total_paginas)
    _cabecalho(desenho, dados)

    # --- Identificação -------------------------------------------------
    desenho.titulo("IDENTIFICAÇÃO DA NFS-e")
    desenho.celulas(
        (
            ("Número", dados.numero, 0.12),
            ("Competência", nt.data(dados.competencia), 0.13),
            ("Processamento", nt.data_hora(dados.data_processamento), 0.18),
            ("Série da DPS", dados.serie_dps, 0.12),
            ("Número da DPS", dados.numero_dps, 0.13),
            ("Situação", nt.descrever(nt.SITUACAO, dados.situacao), 0.17),
            ("Finalidade", nt.descrever(nt.FINALIDADE, dados.finalidade), 0.15),
        )
    )
    desenho.celulas(
        (
            ("Emissão da DPS", nt.data_hora(dados.data_emissao_dps), 0.25),
            ("Emitente da NFS-e", nt.descrever(nt.EMITENTE, dados.emitente), 0.18),
            ("Ambiente gerador", nt.descrever(nt.AMBIENTE_GERADOR, dados.ambiente), 0.32),
            ("Tipo de ambiente", nt.descrever(nt.TIPO_AMBIENTE, dados.tipo_ambiente), 0.25),
        )
    )
    desenho.espaco()

    # --- Partes ---------------------------------------------------------
    desenho.titulo("PRESTADOR / FORNECEDOR")
    _bloco_pessoa(desenho, dados.prestador, prestador=True)
    desenho.espaco()

    desenho.titulo("TOMADOR / ADQUIRENTE")
    if dados.tomador is None:
        desenho.mensagem(TOMADOR_NAO_IDENTIFICADO)
    else:
        _bloco_pessoa(desenho, dados.tomador)
    desenho.espaco()

    desenho.titulo("DESTINATÁRIO DA OPERAÇÃO")
    if dados.destinatario is not None:
        _bloco_pessoa(desenho, dados.destinatario)
    elif dados.destinatario_e_tomador:
        desenho.mensagem(DESTINATARIO_E_TOMADOR)
    else:
        desenho.mensagem(DESTINATARIO_NAO_IDENTIFICADO)
    desenho.espaco()

    desenho.titulo("INTERMEDIÁRIO DA OPERAÇÃO")
    if dados.intermediario is None:
        desenho.mensagem(INTERMEDIARIO_NAO_IDENTIFICADO)
    else:
        _bloco_pessoa(desenho, dados.intermediario)
    desenho.espaco()

    # --- Serviço --------------------------------------------------------
    desenho.titulo("SERVIÇO PRESTADO")
    desenho.celulas(
        (
            (
                "Código de tributação nacional",
                nt.tributacao_nacional(dados.codigo_tributacao),
                0.22,
            ),
            ("Código de tributação municipal", dados.codigo_tributacao_municipal, 0.22),
            ("Código NBS", nt.nbs(dados.codigo_nbs), 0.16),
            (
                "Local da prestação / UF / país",
                _juntar(
                    dados.local_prestacao_nome, dados.local_prestacao_uf, dados.local_prestacao_pais
                ),
                0.40,
            ),
        )
    )
    desenho.texto_longo("Descrição do código de tributação", dados.descricao_tributacao)
    desenho.texto_longo("Descrição do serviço", dados.descricao_servico)
    desenho.espaco()

    # --- ISSQN ----------------------------------------------------------
    issqn = dados.issqn
    desenho.titulo("TRIBUTAÇÃO MUNICIPAL (ISSQN)")
    if issqn.nao_sujeito:
        desenho.mensagem("ISSQN NÃO SUJEITO — operação sem incidência de ISSQN")
    else:
        desenho.celulas(
            (
                (
                    "Tributação do ISSQN",
                    nt.descrever(nt.TRIBUTACAO_ISSQN, issqn.trib_issqn),
                    0.18,
                ),
                (
                    "Município / UF / país de incidência",
                    _juntar(issqn.municipio_incidencia, issqn.uf_incidencia, issqn.pais_incidencia),
                    0.38,
                ),
                (
                    "Regime especial",
                    nt.descrever(nt.REGIME_ESPECIAL, issqn.regime_especial),
                    0.22,
                ),
                ("Retenção", nt.descrever(nt.RETENCAO_ISSQN, issqn.retencao), 0.22),
            )
        )
        desenho.celulas(
            (("Imunidade", nt.descrever(nt.IMUNIDADE, issqn.tipo_imunidade), 1.0),),
        )
        desenho.celulas(
            (
                ("Suspensão", nt.descrever(nt.SUSPENSAO, issqn.tipo_suspensao), 0.50),
                ("Processo da suspensão", issqn.processo_suspensao, 0.50),
            )
        )
        desenho.celulas(
            (
                (
                    "Benefício municipal",
                    nt.descrever(nt.BENEFICIO_MUNICIPAL, issqn.beneficio_municipal),
                    0.24,
                ),
                ("Cálculo do BM", issqn.calculo_bm, 0.14),
                ("Deduções / reduções", issqn.total_deducoes, 0.14),
                ("Desconto incondicionado", dados.totais.desconto_incondicionado, 0.14),
                ("Base de cálculo", issqn.base_calculo, 0.12),
                ("Alíquota aplicada", nt.percentual(issqn.aliquota), 0.10),
                ("ISSQN apurado", issqn.valor, 0.12),
            )
        )
    desenho.espaco()

    # --- Federal --------------------------------------------------------
    federal = dados.federal
    if federal.pis_cofins_retidos:
        pis = ("PIS retido", federal.pis_retido, 0.13)
        cofins = ("COFINS retido", federal.cofins_retido, 0.13)
    else:
        pis = ("PIS débito próprio", federal.pis_debito, 0.13)
        cofins = ("COFINS débito próprio", federal.cofins_debito, 0.13)
    desenho.titulo("TRIBUTAÇÃO FEDERAL (EXCETO CBS)")
    desenho.celulas(
        (
            ("IRRF", federal.ret_irrf, 0.13),
            ("Contribuição previdenciária retida", federal.ret_cp, 0.22),
            ("CSLL retida", federal.ret_csll, 0.13),
            pis,
            cofins,
            (
                "Retenção PIS/COFINS/CSLL",
                nt.descrever(nt.RETENCAO_PIS_COFINS, federal.ret_pis_cofins),
                0.26,
            ),
        )
    )
    desenho.espaco()

    # --- IBS/CBS --------------------------------------------------------
    ibscbs = dados.ibscbs
    desenho.titulo("TRIBUTAÇÃO IBS / CBS")
    if dados.tem_ibscbs():
        desenho.celulas(
            (
                ("CST / classificação", ibscbs.cst_class, 0.16),
                ("Indicador de operação", ibscbs.indicador_operacao, 0.16),
                (
                    "Localidade de incidência (IBGE / município / UF)",
                    _juntar(
                        ibscbs.codigo_localidade_incidencia,
                        ibscbs.nome_localidade_incidencia,
                        ibscbs.uf_localidade_incidencia,
                    ),
                    0.38,
                ),
                ("Base de cálculo", ibscbs.base_calculo, 0.15),
                ("Total IBS", ibscbs.total_ibs, 0.15),
            )
        )
        desenho.celulas(
            (
                ("Alíquota IBS UF", nt.percentual(ibscbs.aliquota_ibs_uf), 0.125),
                ("Redução IBS UF", nt.percentual(ibscbs.reducao_aliquota_uf), 0.125),
                ("Alíq. efetiva IBS UF", nt.percentual(ibscbs.aliquota_efetiva_uf), 0.125),
                ("Valor IBS UF", ibscbs.valor_ibs_uf, 0.125),
                ("Alíquota IBS Município", nt.percentual(ibscbs.aliquota_ibs_mun), 0.125),
                ("Redução IBS Município", nt.percentual(ibscbs.reducao_aliquota_mun), 0.125),
                ("Alíq. efetiva IBS Mun.", nt.percentual(ibscbs.aliquota_efetiva_mun), 0.125),
                ("Valor IBS Município", ibscbs.valor_ibs_mun, 0.125),
            )
        )
        desenho.celulas(
            (
                ("Alíquota CBS", nt.percentual(ibscbs.aliquota_cbs), 0.125),
                ("Redução CBS", nt.percentual(ibscbs.reducao_aliquota_cbs), 0.125),
                ("Alíq. efetiva CBS", nt.percentual(ibscbs.aliquota_efetiva_cbs), 0.125),
                ("Valor CBS", ibscbs.valor_cbs, 0.125),
                ("", "", 0.5),
            )
        )
    else:
        desenho.mensagem(
            "IBS/CBS NÃO INFORMADO NA NFS-e — nota sem grupo IBSCBS "
            "(competência anterior ou regime não sujeito)"
        )
    desenho.espaco()

    # --- Totais ---------------------------------------------------------
    totais = dados.totais
    desenho.titulo("VALOR TOTAL DA NFS-e")
    desenho.celulas(
        (
            ("Valor do serviço", totais.valor_servico, 1 / 6),
            ("Desconto incondicionado", totais.desconto_incondicionado, 1 / 6),
            ("Desconto condicionado", totais.desconto_condicionado, 1 / 6),
            ("Retenções", totais.total_retencoes, 1 / 6),
            ("Valor líquido", totais.valor_liquido, 1 / 6),
            ("Líquido + IBS/CBS", totais.valor_liquido_mais_ibs_cbs, 1 / 6),
        )
    )
    desenho.espaco()

    # --- Informações complementares ---------------------------------------
    aproximados = dados.tributos_aproximados
    linha_tributos = (
        "Totais aproximados dos tributos cfe. Lei nº 12.741/2012: "
        f"Federais: {aproximados.federal or TRACO}; "
        f"Estaduais: {aproximados.estadual or TRACO}; "
        f"Municipais: {aproximados.municipal or TRACO};"
    )
    desenho.titulo("INFORMAÇÕES COMPLEMENTARES")
    desenho.texto_longo("", " | ".join([*dados.informacoes_complementares, linha_tributos]))

    # --- Rodapé ---------------------------------------------------------
    pdf.setFont("Helvetica", 5.8)
    pdf.setFillColor(colors.HexColor("#666666"))
    rodape_y = MARGEM + 10 * mm
    pdf.drawString(
        MARGEM,
        rodape_y,
        "O XML autorizado prevalece sobre este documento. Gerado localmente por open_notas_br.",
    )
    pdf.drawString(
        MARGEM,
        rodape_y - 3 * mm,
        # O oráculo (gerador oficial, tag 1.0.0) confere os CAMPOS do DANFSe Padrão; ele é da NT 008 v1.02 e
        # imprime "v2.0". O rótulo v2.1 vem só da NT 008 v1.03, item 2.4.3 — o rodapé diz as duas coisas.
        "DANFSe v2.1 (NT 008 v1.03, item 2.4.3); campos do Padrão conferidos com o gerador oficial 1.0.0 (NT 008 v1.02).",
    )
    if dados.ausentes:
        pdf.drawString(
            MARGEM,
            rodape_y - 6 * mm,
            f"Campos não encontrados no XML: {', '.join(dados.ausentes[:8])}"
            + ("…" if len(dados.ausentes) > 8 else ""),
        )
    desenho.numerar()

    pdf.showPage()
    pdf.save()
    return buffer.getvalue(), desenho.pagina
