"""Desenho do DANFE NFC-e em bobina de 80 mm ou de 58 mm: o modelo do Manual de Padrões do DANFE NFC-e e QR Code 6.0.

Divisões do item 3.1, na ordem das figuras 1B e 5 (QR Code centralizado, a única que cabe também em 58 mm):

* I, cabeçalho: nome, CNPJ ou CPF (com a IE do XML), endereço sem o país e o texto do documento (3.1.1); em seguida a
  área de mensagem com homologação, contingência e afins (3.1.8).
* II, itens: código, descrição, quantidade, unidade, valor unitário e total (3.1.2). A posição é livre: código e
  descrição numa linha, os números em colunas na de baixo.
* III, totais (3.1.3); IV, consulta pela chave (3.1.4); VI, consumidor (3.1.6); VII, identificação e protocolo (3.1.7);
  V, QR Code de 25 mm ou mais com 3 mm de margem (3.1.5 e 3.4); VIII, mensagem fiscal; mensagem do contribuinte.

Papel de 56 mm ou mais e margens laterais de 2 mm ou mais (3.3). O manual não fixa a letra: Helvetica. Nada é cortado:
o que não cabe na largura continua na linha de baixo. A altura é a do conteúdo, até o limite de página do PDF.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO
from typing import Literal, cast

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.avisos_do_impresso import registrar_ausentes
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    MARGEM_QR,
    TEXTO_VIA_ESTABELECIMENTO,
    VERMELHO,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    contingencia_atual,
    desenhar_qr,
    em_contingencia_offline,
    epec_registrado,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import quebrar
from app.danfe.marca_dagua import CanvasComMarca, em_previa, em_simulacao
from app.danfe.nfce import DadosCupom, ItemCupom

NORMAL = "Helvetica"
NEGRITO = "Helvetica-Bold"
#: A largura da bobina no pedido do impresso; sem ela, 80 mm.
LarguraDaBobina = Literal["80", "58"]
DESCRICAO_DA_LARGURA = "Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58"
#: Largura da bobina e margem lateral, em mm: 72 mm e 48 mm de área impressa.
MARGENS_MM = {80: 4.0, 58: 5.0}
CORPOS = {80: 7.6, 58: 6.4}
CORPO_MINIMO = 5.0
#: Lado do QR Code, com a margem de um módulo: o conteúdo passa dos 25 mm do item 3.4.
LADO_QR = 28 * mm
#: Altura que a marca d'água pede acima do QR Code para sair legível.
ALTURA_DA_MARCA = 60 * mm
#: Maior página que o PDF admite (14.400 unidades), com folga.
ALTURA_MAXIMA = 5000 * mm
ALTURA_MINIMA = 120 * mm
#: Borda direita das colunas de quantidade, unitário e total, em fração da área impressa.
COLUNAS = (0.50, 0.75, 1.0)

_LARGURA: ContextVar[int] = ContextVar("largura_da_bobina_mm", default=80)


@contextmanager
def com_largura(largura_mm: int) -> Iterator[None]:
    """A bobina dos cupons gerados neste bloco: 80 ou 58 mm; outra largura é recusada."""
    if largura_mm not in MARGENS_MM:
        raise ErroRepresentacao(
            f"bobina de {largura_mm} mm não é suportada no cupom da NFC-e: use 80 ou 58 (o manual 6.0 do DANFE "
            "NFC-e, item 3.3, exige papel de 56 mm ou mais)"
        )
    marca = _LARGURA.set(largura_mm)
    try:
        yield
    finally:
        _LARGURA.reset(marca)


def largura_atual() -> int:
    return _LARGURA.get()


class _Bobina:
    """Escreve de cima para baixo; `y` é o topo do que vem a seguir. No fim da página, continua em outra."""

    def __init__(self, pdf: canvas.Canvas, largura_mm: int, altura: float) -> None:
        self.pdf = pdf
        self.largura = largura_mm * mm
        self.margem = MARGENS_MM[largura_mm] * mm
        self.util = self.largura - 2 * self.margem
        self.corpo = CORPOS[largura_mm]
        self.altura = altura
        self.y = altura - self.margem
        self.paginas = 1

    def reservar(self, altura: float) -> None:
        if self.altura >= ALTURA_MAXIMA and self.y - altura < self.margem:
            self.pdf.showPage()
            self.paginas += 1
            self.y = self.altura - self.margem

    def linha_de_base(self, corpo: float) -> float:
        """Reserva uma linha de texto e devolve a linha de base dela."""
        self.reservar(1.2 * corpo)
        base = self.y - 0.85 * corpo
        self.y -= 1.2 * corpo
        return base

    def texto(
        self,
        texto: str,
        *,
        fonte: str = NORMAL,
        corpo: float = 0.0,
        alinhar: str = "c",
    ) -> None:
        """O texto em quantas linhas precisar, centralizado ("c") ou à esquerda ("e")."""
        corpo = corpo or self.corpo
        for parte in quebrar(texto, fonte, corpo, self.util):
            base = self.linha_de_base(corpo)
            self.pdf.setFont(fonte, corpo)
            if alinhar == "c":
                self.pdf.drawCentredString(self.largura / 2, base, parte)
            else:
                self.pdf.drawString(self.margem, base, parte)

    def par(self, esquerda: str, direita: str, *, fonte: str = NORMAL, corpo: float = 0.0) -> None:
        """Rótulo à esquerda e valor à direita; se não couberem lado a lado, o valor vai para baixo."""
        corpo = corpo or self.corpo
        valor = stringWidth(direita, fonte, corpo)
        juntos = stringWidth(esquerda, fonte, corpo) + valor + corpo
        if juntos <= self.util:
            base = self.linha_de_base(corpo)
            self.pdf.setFont(fonte, corpo)
            self.pdf.drawString(self.margem, base, esquerda)
            self.pdf.drawRightString(self.largura - self.margem, base, direita)
            return
        self.texto(esquerda, fonte=fonte, corpo=corpo, alinhar="e")
        for parte in quebrar(direita, fonte, corpo, self.util):
            base = self.linha_de_base(corpo)
            self.pdf.setFont(fonte, corpo)
            self.pdf.drawRightString(self.largura - self.margem, base, parte)

    def colunas(self, textos: tuple[str, str, str], *, fonte: str = NORMAL) -> bool:
        """Quantidade, unitário e total em colunas; `False`, sem desenhar, se um deles não cabe na sua."""
        direitas = [self.margem + parte * self.util for parte in COLUNAS]
        larguras = (0.45 * self.util, 0.24 * self.util, 0.24 * self.util)
        if any(
            stringWidth(t, fonte, self.corpo) > w for t, w in zip(textos, larguras, strict=True)
        ):
            return False
        base = self.linha_de_base(self.corpo)
        self.pdf.setFont(fonte, self.corpo)
        for texto, direita in zip(textos, direitas, strict=True):
            self.pdf.drawRightString(direita, base, texto)
        return True

    def separador(self) -> None:
        self.reservar(2 * mm)
        self.pdf.setDash(1, 1)
        self.pdf.line(self.margem, self.y - 1 * mm, self.largura - self.margem, self.y - 1 * mm)
        self.pdf.setDash()
        self.y -= 2 * mm

    def avisos(self, linhas: list[str]) -> None:
        """A área de mensagem do item 3.1.8: em destaque, centralizada."""
        if not linhas:
            return
        self.y -= 1 * mm
        self.pdf.setFillColor(VERMELHO)
        for linha in linhas:
            self.texto(linha, fonte=NEGRITO, corpo=self.corpo + 1)
        self.pdf.setFillColor(colors.black)

    def qr(self, conteudo: str) -> None:
        imagem = qr_para_imagem(conteudo)
        if imagem is None:
            self.texto("QR Code não presente no XML autorizado", fonte=NEGRITO)
            self.texto("consulte pelo endereço da SEFAZ e pela chave acima")
            return
        # 4 mm: os 3 mm de margem segura do item 3.4, que `desenhar_qr` pinta de branco, e folga.
        self.reservar(LADO_QR + 8 * mm)
        self.y -= 4 * mm
        desenhar_qr(self.pdf, imagem, (self.largura - LADO_QR) / 2, self.y - LADO_QR, LADO_QR)
        self.marcar_fora_do_qr(self.y - LADO_QR - MARGEM_QR, self.y + MARGEM_QR)
        self.y -= LADO_QR + 4 * mm

    def marcar_fora_do_qr(self, base: float, topo: float) -> None:
        """A marca d'água desta folha fica acima da zona livre do QR (`base` a `topo`); sem altura para ela, abaixo.

        O fundo branco do código é pintado depois da marca: por cima dele ela sairia cortada.
        """
        acima = self.altura - topo
        inicio, altura = (topo, acima) if acima >= min(ALTURA_DA_MARCA, base) else (0.0, base)
        # Como na folha inteira: área alta e estreita leva a marca repetida.
        partes = max(1, int(altura / (self.largura * 2**0.5)))
        cast(CanvasComMarca, self.pdf).areas_da_marca = [
            (0, inicio + indice * altura / partes, self.largura, altura / partes)
            for indice in range(partes)
        ]


def _cabecalho(bobina: _Bobina, dados: DadosCupom) -> None:
    """Divisão I."""
    bobina.texto(dados.emitente_nome or "—", fonte=NEGRITO, corpo=bobina.corpo + 2.4)
    inscricao = f"  IE {dados.emitente_ie}" if dados.emitente_ie else ""
    bobina.texto(f"{dados.emitente_rotulo} {dados.emitente_documento}{inscricao}")
    endereco = dados.emitente_endereco
    if stringWidth(endereco, NORMAL, bobina.corpo) > bobina.util:
        # Endereço em mais de uma linha: o CEP não se separa do número dele.
        logradouro, separador, cep = endereco.rpartition(", CEP ")
        if separador:
            bobina.texto(f"{logradouro},")
            endereco = f"CEP {cep}"
    bobina.texto(endereco)
    bobina.texto(
        "Documento Auxiliar da Nota Fiscal de Consumidor Eletrônica", corpo=bobina.corpo - 0.8
    )


def _itens(bobina: _Bobina, itens: list[ItemCupom]) -> None:
    """Divisão II."""
    bobina.texto("CÓDIGO  DESCRIÇÃO", fonte=NEGRITO, alinhar="e")
    bobina.colunas(("QTD UN", "VL UNIT", "VL TOTAL"), fonte=NEGRITO)
    for item in itens:
        marca = "" if item.soma_no_total else " (não soma no total)"
        bobina.texto(f"{item.codigo} {item.descricao}{marca}", alinhar="e")
        quantidade = f"{item.quantidade} {item.unidade}"
        if not bobina.colunas((quantidade, item.valor_unitario, item.valor_total)):
            bobina.par(f"{quantidade} x {item.valor_unitario}", item.valor_total)


def _totais(bobina: _Bobina, dados: DadosCupom) -> None:
    """Divisão III: desconto, acréscimos, demais componentes e valor a pagar, só quando há."""
    bobina.par("Qtde. total de itens", str(len(dados.itens)))
    desconto = dados.valor_desconto not in ("", "0,00")
    diferente = bool(dados.valor_total) and dados.valor_total != dados.valor_produtos
    ajustado = desconto or diferente or bool(dados.valor_acrescimos or dados.componentes)
    destaque = bobina.corpo + 2
    total = dados.valor_produtos or "—"
    if ajustado:
        bobina.par("Valor total R$", total)
    else:
        bobina.par("Valor total R$", total, fonte=NEGRITO, corpo=destaque)
    if desconto:
        bobina.par("Desconto R$", dados.valor_desconto)
    if dados.valor_acrescimos:
        bobina.par("Acréscimos R$", dados.valor_acrescimos)
    for rotulo, valor in dados.componentes:
        bobina.par(rotulo, valor)
    if ajustado:
        bobina.par("Valor a Pagar R$", dados.valor_total, fonte=NEGRITO, corpo=destaque)
    bobina.par("FORMA PAGAMENTO", "VALOR PAGO R$", fonte=NEGRITO)
    for forma, valor in dados.pagamentos:
        bobina.par(forma, valor or "—")
    if dados.troco:
        bobina.par("Troco R$", dados.troco)


def _consulta(bobina: _Bobina, dados: DadosCupom) -> None:
    """Divisão IV: a URL é a do XML (`infNFeSupl/urlChave`); a chave em onze blocos, numa linha."""
    bobina.y -= 1 * mm
    bobina.texto("Consulte pela Chave de Acesso em", fonte=NEGRITO)
    url = dados.url_consulta or "endereço de consulta não informado no XML autorizado"
    # O endereço encolhe até o mínimo legível antes de se partir em duas linhas.
    largura_da_url = stringWidth(url, NORMAL, 1)
    bobina.texto(url, corpo=max(CORPO_MINIMO, min(bobina.corpo, bobina.util / largura_da_url)))
    chave = chave_em_blocos(dados.chave)
    if chave:
        corpo = min(bobina.corpo, bobina.util / stringWidth(chave, NORMAL, 1))
        bobina.texto(chave, corpo=corpo)


def _consumidor(bobina: _Bobina, dados: DadosCupom) -> None:
    """Divisão VI."""
    bobina.y -= 1 * mm
    bobina.texto(dados.consumidor_identificacao, fonte=NEGRITO)
    bobina.texto(dados.consumidor_nome)
    bobina.texto(dados.consumidor_endereco)
    if dados.entrega_endereco:
        bobina.texto(f"Endereço de entrega: {dados.entrega_endereco}")


def _identificacao(bobina: _Bobina, dados: DadosCupom, avisos: list[str]) -> None:
    """Divisão VII, com a contingência repetida abaixo dela (item 3.1.8)."""
    bobina.y -= 1 * mm
    numero = dados.numero or "—"
    # `nNF` tem até 9 algarismos (XSD); o que passa disso sai como veio, sem virar número.
    if re.fullmatch(r"[0-9]{1,9}", numero):
        numero = f"{int(numero):011,}".replace(",", ".")
    serie = dados.serie.zfill(3) if dados.serie else "—"
    contingencia = em_contingencia_offline("nfce", dados.tipo_emissao, dados.protocolo)
    via = contingencia and contingencia_atual().via_estabelecimento
    bobina.texto(f"NFC-e nº {numero}  Série {serie}  {dados.emissao or '—'}", fonte=NEGRITO)
    if via:
        bobina.texto(TEXTO_VIA_ESTABELECIMENTO, fonte=NEGRITO)
    if contingencia:
        # Em contingência a mensagem se repete abaixo da identificação e o protocolo some.
        bobina.avisos(avisos[-2:])
    if epec_registrado("nfce", dados.tipo_emissao, dados.protocolo):
        # NT 2014.003 §03.1a D: protocolo do EPEC, motivo e hora da entrada em contingência.
        epec = contingencia_atual()
        bobina.texto(
            f"Protocolo do EPEC: {protocolo_com_data(epec.epec_protocolo, epec.epec_data)}"
        )
        bobina.texto(f"Entrada em contingência: {dados.contingencia_inicio or '—'}")
        bobina.texto(f"Motivo: {dados.contingencia_motivo or '—'}")
    # No papel de treino não há protocolo, e o campo sai vazio como nos outros impressos; em contingência (`tpEmis` 4
    # ou 9) ele é suprimido (manual 6.0, item 3.1.7).
    if dados.protocolo or (em_previa() and dados.tipo_emissao not in ("4", "9")):
        # Na simulação os campos saem vazios: o número do simulador não é protocolo do Fisco.
        protocolo, data = ("", "") if em_simulacao() else (dados.protocolo, dados.data_autorizacao)
        bobina.texto(f"Protocolo de autorização: {protocolo}")
        bobina.texto(f"Data de autorização {data}")


def _desenhar(bobina: _Bobina, dados: DadosCupom) -> None:
    avisos = avisos_sem_valor_fiscal(
        "nfce",
        dados.ambiente,
        dados.protocolo,
        tipo_emissao=dados.tipo_emissao,
        status=dados.status,
    )
    bobina.pdf.setTitle(f"NFC-e {dados.numero}")
    _cabecalho(bobina, dados)
    bobina.avisos(avisos)
    bobina.separador()
    _itens(bobina, dados.itens)
    bobina.separador()
    _totais(bobina, dados)
    bobina.separador()
    _consulta(bobina, dados)
    bobina.separador()
    _consumidor(bobina, dados)
    _identificacao(bobina, dados, avisos)
    bobina.qr(dados.qr_code)
    # Divisão VIII: o `infAdFisco` e o `xMsg` do retorno (manual 6.0, item 3.1.8).
    for mensagem in (dados.informacoes_fisco, *dados.alertas):
        bobina.texto(mensagem)
    if dados.valor_tributos:
        bobina.texto(
            f"Tributos Totais Incidentes (Lei Federal 12.741/2012): R$ {dados.valor_tributos}"
        )
    bobina.texto(dados.informacoes_adicionais)


def gerar_cupom(dados: DadosCupom, *, largura_mm: int = 80) -> bytes:
    """O cupom em PDF, na largura da bobina e na altura exata do conteúdo.

    A altura só se conhece depois de desenhar: a primeira passada, numa folha de altura máxima, mede; a segunda desenha
    na altura medida, ou em folhas de altura máxima quando o conteúdo não cabe numa.
    """
    registrar_ausentes(dados.ausentes)
    tamanho = (largura_mm * mm, ALTURA_MAXIMA)
    medida = _Bobina(novo_canvas(BytesIO(), pagesize=tamanho), largura_mm, ALTURA_MAXIMA)
    _desenhar(medida, dados)
    altura = ALTURA_MAXIMA
    if medida.paginas == 1:
        altura = max(ALTURA_MINIMA, ALTURA_MAXIMA - medida.y + medida.margem)
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=(largura_mm * mm, altura))
    _desenhar(_Bobina(pdf, largura_mm, altura), dados)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
