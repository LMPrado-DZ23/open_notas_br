"""Desenho do DANFE-COM na disposição da figura "Modelo I" do MOC NFCom, Anexo II v1.00 (folha 13).

De cima para baixo: emitente (Divisão I); destinatário, QR Code e identificação da nota (II e III); referência,
vencimento e total; itens com a linha "TOTAL" (IV); totais, tributos (V) e "RESERVADO AO FISCO" (VI); informações
complementares (VII); e os dados de cobrança do `gFat` na área do contribuinte (VIII).
"""

from __future__ import annotations

from reportlab.lib.units import mm

from app.danfe.comum import (
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    desenhar_qr,
    qr_para_imagem,
)
from app.danfe.fatura_desenho import (
    ESTILO,
    UTIL,
    Coluna,
    Fatura,
    Texto,
    desenhar,
    pagamento,
    protocolo_da_fatura,
)
from app.danfe.formatos import para_repetir
from app.danfe.nfcom import TITULO, DadosDanfeCom

LADO_DO_QR = 27.0
COLUNAS_DOS_ITENS = (
    Coluna("ITENS DA FATURA", 58, "e"),
    Coluna("UN", 9, "c"),
    Coluna("QUANT", 15),
    Coluna("PREÇO UNIT", 19),
    Coluna("VALOR TOTAL", 21),
    Coluna("PIS/COFINS", 19),
    Coluna("BC ICMS", 21),
    Coluna("ALÍQ", 12),
    Coluna("VALOR ICMS", 20),
)


def _referencia(valor: str) -> str:
    """`CompetFat` (AAAAMM) como o "ano/mês" da figura."""
    return (
        f"{valor[:4]}/{valor[4:]}"
        if len(valor) == 6 and valor.isascii() and valor.isdigit()
        else valor
    )


def _emitente(f: Fatura, d: DadosDanfeCom) -> None:
    textos = [
        Texto(TITULO.upper(), negrito=True, corpo=8.5),
        Texto(d.emitente_nome, negrito=True, corpo=9),
        Texto(d.emitente_endereco),
        Texto(f"CNPJ: {d.emitente_cnpj}"),
        Texto(f"INSCRIÇÃO ESTADUAL: {d.emitente_ie}"),
    ]
    largura = UTIL - 22
    altura = f.altura_da_pilha(largura, textos) + 3
    f.folha.caixa(ESTILO.margem, f.y, UTIL, altura)
    f.pilha(ESTILO.margem, f.y, largura, textos)
    f.linha(
        ESTILO.margem + largura,
        f.y + 4,
        22,
        f"FOLHA {f.paginas}/{f.total}",
        Texto("", corpo=7, alinhar="d"),
    )
    f.y += altura + 1.6


def _identificacao(d: DadosDanfeCom) -> list[Texto]:
    textos = [
        Texto(f"NOTA FISCAL FATURA No. {d.numero.zfill(9)}", negrito=True),
        Texto(f"SÉRIE: {d.serie}"),
        Texto(f"DATA DE EMISSÃO: {d.emissao}"),
        Texto("CONSULTE PELA CHAVE DE ACESSO EM:"),
        Texto(d.qr_code.split("?", 1)[0], corpo=7),
        Texto("CHAVE DE ACESSO:"),
        Texto(chave_em_blocos(d.chave), corpo=6.6),
    ]
    return textos + protocolo_da_fatura(
        "nfcom", d.tipo_emissao, d.protocolo, d.data_autorizacao, "Protocolo de Autorização:"
    )


def _cabecalho(f: Fatura, d: DadosDanfeCom, qr_code: str) -> None:
    _emitente(f, d)
    destinatario = [
        Texto(d.destinatario_nome, negrito=True),
        Texto(d.destinatario_endereco),
        Texto(f"CNPJ/CPF: {d.destinatario_documento}"),
        Texto(f"INSCRIÇÃO ESTADUAL: {d.destinatario_ie}"),
        Texto(f"CÓDIGO DO CLIENTE: {d.codigo_assinante}"),
        Texto(f"N° TELEFONE: {d.telefone_principal}"),
        Texto(f"PERÍODO: {d.periodo}"),
    ]
    identificacao = _identificacao(d)
    esquerda, meio = 76.0, LADO_DO_QR + 8
    direita = UTIL - esquerda - meio
    altura = max(
        f.altura_da_pilha(esquerda, destinatario),
        f.altura_da_pilha(direita, identificacao),
        LADO_DO_QR + 6,
    )
    f.garantir(altura + 3)
    x = ESTILO.margem
    f.pilha(x, f.y, esquerda, destinatario)
    imagem = qr_para_imagem(qr_code)
    if imagem is not None:
        desenhar_qr(
            f.pdf,
            imagem,
            (x + esquerda + 4) * mm,
            f.folha.y(f.y + 3 + LADO_DO_QR),
            LADO_DO_QR * mm,
        )
    f.pilha(x + esquerda + meio, f.y, direita, identificacao)
    f.y += altura + 3


def _cobranca(f: Fatura, d: DadosDanfeCom) -> None:
    """Os três destaques à esquerda da figura; a área livre do emitente ao lado não sai do XML."""
    for rotulo, valor in (
        ("REFERÊNCIA (ANO/MÊS)", _referencia(d.referencia)),
        ("VENCIMENTO", d.vencimento),
        ("TOTAL A PAGAR", f"R$ {d.total}" if d.total else ""),
    ):
        f.folha.caixa(ESTILO.margem, f.y, 80, 6.5)
        f.linha(
            ESTILO.margem, f.y + 4.4, 80, f"{rotulo}: {valor}", Texto("", negrito=True, corpo=9)
        )
        f.y += 7
    f.y += 1


def _totais_tributos_e_fisco(f: Fatura, d: DadosDanfeCom) -> None:
    """Totais, tributos (Divisão V) e "RESERVADO AO FISCO" (VI) lado a lado, como na figura.

    Texto do fisco que não cabe na altura da faixa vai para um quadro da largura da folha, logo abaixo.
    """
    avisos = avisos_sem_valor_fiscal(
        "nfcom", d.ambiente, d.protocolo, tipo_emissao=d.tipo_emissao, status=d.status
    )
    fisco = [
        *[Texto(aviso, aviso=True, alinhar="c") for aviso in avisos],
        Texto(d.mensagem_fiscal),
    ]
    f.garantir(45)
    topo = f.y
    f.tabela((Coluna("", 32, "e"), Coluna("", 20)), d.totais)
    fim = f.y
    f.y = topo
    f.tabela(
        (
            Coluna("TRIBUTO", 22, "e"),
            Coluna("BASE DE CÁLCULO", 24),
            Coluna("ALÍQUOTA (%)", 17),
            Coluna("VALOR", 23),
        ),
        d.impostos,
        titulo="INFORMAÇÕES DOS TRIBUTOS",
        x=ESTILO.margem + 53,
    )
    fim = max(fim, f.y) - 1.6
    x, largura = ESTILO.margem + 140, UTIL - 140
    # O aviso obrigatório não cabe inteiro numa linha da coluna estreita: com ele, o quadro vai embaixo.
    ao_lado = not avisos and f.altura_da_pilha(largura, fisco) + 7 <= fim - topo
    if ao_lado:
        f.folha.caixa(x, topo, largura, 4.5)
        f.linha(
            x,
            topo + 3.2,
            largura,
            "RESERVADO AO FISCO",
            Texto("", negrito=True, corpo=ESTILO.corpo_titulo, alinhar="c"),
        )
        f.folha.caixa(x, topo + 4.5, largura, fim - topo - 4.5)
        f.pilha(x, topo + 4.5, largura, fisco)
    f.y = fim + 1.6
    if not ao_lado:
        f.quadro("RESERVADO AO FISCO", fisco, minimo=12)


def _corpo(f: Fatura, d: DadosDanfeCom) -> None:
    _cobranca(f, d)
    if d.referencias:
        f.quadro(
            "REFERÊNCIA A OUTRO DOCUMENTO",
            [Texto(f"{rotulo}: {valor}") for rotulo, valor in d.referencias],
        )
    f.tabela(
        COLUNAS_DOS_ITENS,
        [
            (
                i.descricao,
                i.unidade,
                i.quantidade,
                i.unitario,
                i.valor,
                i.pis_cofins,
                i.base_icms,
                i.aliquota,
                i.icms,
            )
            for i in d.itens
        ],
    )
    _totais_tributos_e_fisco(f, d)
    f.quadro("INFORMAÇÕES COMPLEMENTARES", [Texto(d.mensagem_contribuinte)], minimo=12)
    cobranca = [
        Texto(f"{rotulo}: {valor}")
        for rotulo, valor in (
            ("N° IDENTIFICADOR DE DÉBITO AUTOMÁTICO", d.debito_automatico),
            ("CÓDIGO DE BARRAS", d.codigo_de_barras),
        )
        if valor
    ]
    pagamento(f, cobranca, d.pix)


def desenhar_danfecom(dados: DadosDanfeCom) -> bytes:
    repetidos = para_repetir(dados)
    return desenhar(
        f"DANFE-COM {dados.chave}",
        lambda f: _cabecalho(f, repetidos, dados.qr_code),
        lambda f: _corpo(f, dados),
    )


__all__ = ["desenhar_danfecom"]
