"""Desenho do DABPE em bobina de 80 mm: os modelos 2.4.1 e 2.4.2 do MOC BP-e 1.00b, Anexo II.

De cima para baixo: agência (Divisão I); emitente (II) e, na contingência, as duas linhas em destaque; viagem (III);
valores (IV); consulta pela chave (V); o QR Code (X) ao lado do passageiro (VI) e da identificação com o protocolo
(VII); tributos totais, mensagem fiscal (XI) e mensagem do contribuinte (XII). O papel é o do cupom (§2.3.1: a partir de
56 mm), numa página da altura do conteúdo. A Divisão IX (PDF417) é opcional e não é impressa.
"""

from __future__ import annotations

import re
from io import BytesIO

from reportlab.lib.units import mm

from app.danfe.bpe import DadosDabpe, TrechoDabpe
from app.danfe.comum import (
    MARGEM_QR,
    TEXTO_BPE_CONTINGENCIA,
    TEXTO_VIA_ESTABELECIMENTO,
    TRAVESSAO,
    avisos_sem_valor_fiscal,
    bpe_em_contingencia,
    chave_em_blocos,
    contingencia_atual,
    desenhar_qr,
    qr_para_imagem,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import quebrar
from app.danfe.marca_dagua import em_simulacao
from app.danfe.nfce_desenho import ALTURA_MAXIMA, ALTURA_MINIMA, NEGRITO, NORMAL, _Bobina

LARGURA_MM = 80
#: Lado do QR Code; com um módulo de margem, o conteúdo passa dos 22 mm do item 2.2.9.
LADO_DO_QR = 26 * mm
#: Recuo do texto ao lado do QR Code, depois da margem segura dele.
RECUO = LADO_DO_QR + 2 * MARGEM_QR


def _cidade(local: str) -> str:
    """ "Porto Alegre / RS" como no modelo: "PORTO ALEGRE (RS)"."""
    nome, separador, uf = local.rpartition(" / ")
    return f"{nome.upper()} ({uf})" if separador else local


def _cabecalho(b: _Bobina, d: DadosDabpe) -> None:
    if d.agencia_nome:
        b.texto(f"CNPJ: {d.agencia_cnpj} {d.agencia_nome}", fonte=NEGRITO)
        b.texto(d.agencia_endereco)
        b.separador()
    b.texto(d.emitente_nome, fonte=NEGRITO, corpo=b.corpo + 1.4)
    inscricao = f"  IE: {d.emitente_ie}" if d.emitente_ie else ""
    b.texto(f"CNPJ: {d.emitente_cnpj}{inscricao}")
    b.texto(d.emitente_endereco)
    b.texto("Documento Auxiliar do Bilhete de Passagem Eletrônico")


def _trecho(b: _Bobina, t: TrechoDabpe) -> None:
    if t.conexao:
        b.texto(f"{TRAVESSAO} CONEXÃO {TRAVESSAO}", fonte=NEGRITO)
    if t.origem:
        b.texto(f"Origem: {_cidade(t.origem)}", fonte=NEGRITO, corpo=b.corpo + 2)
        b.texto(f"Destino: {_cidade(t.destino)}", fonte=NEGRITO, corpo=b.corpo + 2)
    b.texto(f"Data: {t.data}  |  Horário: {t.horario}", fonte=NEGRITO)
    lugar = "  ".join(
        f"{rotulo}: {valor}"
        for rotulo, valor in (("Poltrona", t.poltrona), ("Plataforma", t.plataforma))
        if valor
    )
    if lugar:
        b.texto(f"({lugar})", fonte=NEGRITO)
    for rotulo, valor in (("Prefixo", t.prefixo), ("Linha", t.linha), ("Tipo", t.tipo)):
        if valor:
            b.texto(f"{rotulo}: {valor}")


def _viagem(b: _Bobina, d: DadosDabpe) -> None:
    if len(d.trechos) > 1:
        # O XML só traz os municípios da viagem: saem uma vez, antes dos trechos.
        b.texto(f"Origem: {_cidade(d.origem)}", fonte=NEGRITO, corpo=b.corpo + 2)
        b.texto(f"Destino: {_cidade(d.destino)}", fonte=NEGRITO, corpo=b.corpo + 2)
    for trecho in d.trechos:
        _trecho(b, trecho)


def _valores(b: _Bobina, d: DadosDabpe) -> None:
    for rotulo, valor in d.componentes:
        b.par(rotulo, valor)
    b.par("Valor total R$", d.valor_total)
    b.par("Desconto R$", d.desconto)
    if d.total_dfe:
        b.par("IBS R$", d.ibs)
        b.par("CBS R$", d.cbs)
        b.par("TOTAL DO DF-E (COM IBS E CBS) R$", d.total_dfe)
    if d.a_pagar:
        b.par("Valor a Pagar R$", d.a_pagar, fonte=NEGRITO, corpo=b.corpo + 1)
    b.y -= 1 * mm
    b.par("FORMA PAGAMENTO", "VALOR PAGO R$", fonte=NEGRITO)
    for forma, valor in d.pagamentos:
        b.par(forma, valor)
    if len(d.pagamentos) != 1:
        b.par("Valor Pago R$", d.valor_pago)
    if d.troco:
        b.par("Troco R$", d.troco)


def _consulta(b: _Bobina, d: DadosDabpe) -> None:
    b.texto("Consulte pela Chave de Acesso em")
    b.texto(d.qr_code.split("?", 1)[0], fonte=NEGRITO, corpo=b.corpo - 1)
    b.texto(chave_em_blocos(d.chave), corpo=b.corpo - 1.6)


def _ao_lado(d: DadosDabpe) -> list[tuple[str, str, float]]:
    """Os parágrafos ao lado do QR Code, como (texto, fonte, corpo)."""
    numero, serie = d.numero, d.serie
    if re.fullmatch(r"[0-9]{1,9}", numero):
        numero = numero.zfill(9)
    contingencia = bpe_em_contingencia("bpe", d.tipo_emissao, d.protocolo)
    linhas = [(d.passageiro, NEGRITO, 7.0)]
    if d.tipo_desconto:
        linhas.append((f"TIPO DE DESCONTO: {d.tipo_desconto.upper()}", NEGRITO, 7.0))
    linhas.append((f"BP-e nº {numero}  Série {serie.zfill(3)}  {d.emissao}", NEGRITO, 7.0))
    # A 2ª via é da contingência ainda sem autorização (§2.2.10).
    if contingencia and contingencia_atual().via_estabelecimento:
        linhas.append((TEXTO_VIA_ESTABELECIMENTO, NEGRITO, 7.0))
    if contingencia:
        # §2.2.7: o protocolo é suprimido; §2.2.10: o texto também abaixo da identificação.
        linhas += [(texto, NEGRITO, 8.0) for texto in TEXTO_BPE_CONTINGENCIA]
    else:
        # Na simulação os campos saem vazios: o número do simulador não é protocolo do Fisco.
        protocolo, data = ("", "") if em_simulacao() else (d.protocolo, d.data_autorizacao)
        linhas.append((f"Protocolo de autorização: {protocolo}", NORMAL, 7.0))
        linhas.append((f"Data de autorização: {data}", NORMAL, 7.0))
    return linhas


def _qr_e_identificacao(b: _Bobina, d: DadosDabpe) -> None:
    linhas = [
        (parte, fonte, corpo)
        for texto, fonte, corpo in _ao_lado(d)
        for parte in quebrar(texto, fonte, corpo, b.util - RECUO)
    ]
    imagem = qr_para_imagem(d.qr_code)
    if imagem is None:
        for parte, fonte, corpo in linhas:
            b.texto(parte, fonte=fonte, corpo=corpo, alinhar="e")
        return
    bloco = LADO_DO_QR + 2 * MARGEM_QR
    b.reservar(bloco + 2 * mm)
    topo = b.y - 1 * mm
    base_do_qr = topo - MARGEM_QR - LADO_DO_QR
    desenhar_qr(b.pdf, imagem, b.margem + MARGEM_QR, base_do_qr, LADO_DO_QR)
    b.marcar_fora_do_qr(topo - bloco, topo)
    y = topo
    for parte, fonte, corpo in linhas:
        b.pdf.setFont(fonte, corpo)
        b.pdf.drawString(b.margem + RECUO, y - 0.85 * corpo, parte)
        y -= 1.2 * corpo
    b.y = min(topo - bloco, y) - 1 * mm


def _desenhar(b: _Bobina, d: DadosDabpe) -> None:
    b.pdf.setTitle(f"DABPE {d.chave}")
    avisos = avisos_sem_valor_fiscal(
        "bpe",
        d.ambiente,
        d.protocolo,
        tipo_emissao=d.tipo_emissao,
        status=d.status,
    )
    _cabecalho(b, d)
    if bpe_em_contingencia("bpe", d.tipo_emissao, d.protocolo):
        b.avisos(list(TEXTO_BPE_CONTINGENCIA))
    b.separador()
    _viagem(b, d)
    b.separador()
    _valores(b, d)
    b.separador()
    _consulta(b, d)
    b.separador()
    _qr_e_identificacao(b, d)
    if d.valor_tributos:
        b.texto(f"Tributos Totais Incidentes (Lei Federal 12.741/2012) - R$ {d.valor_tributos}")
    b.texto(d.mensagem_fiscal)
    b.avisos([aviso for aviso in avisos if aviso not in TEXTO_BPE_CONTINGENCIA])
    b.texto(d.mensagem_contribuinte)


def desenhar_dabpe(dados: DadosDabpe) -> bytes:
    """Duas passadas: a primeira, numa folha de altura máxima, mede; a segunda desenha na altura medida."""
    tamanho = (LARGURA_MM * mm, ALTURA_MAXIMA)
    medida = _Bobina(novo_canvas(BytesIO(), pagesize=tamanho), LARGURA_MM, ALTURA_MAXIMA)
    _desenhar(medida, dados)
    altura = ALTURA_MAXIMA
    if medida.paginas == 1:
        altura = max(ALTURA_MINIMA, ALTURA_MAXIMA - medida.y + medida.margem)
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=(LARGURA_MM * mm, altura))
    _desenhar(_Bobina(pdf, LARGURA_MM, altura), dados)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


__all__ = ["desenhar_dabpe"]
