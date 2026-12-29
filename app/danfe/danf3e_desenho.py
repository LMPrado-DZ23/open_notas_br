"""Desenho do DANF3E na disposição da figura "Modelo Retrato Alta Tensão" do MOC NF3e 1.00a, Anexo II.

De cima para baixo: emitente (Divisão I); acessante e destinatário, datas de leitura, QR Code e identificação (II e
III); referência, vencimento e total; mensagens ao consumidor (IX); itens com a linha "TOTAL" (IV); tributos (V) ao
lado das grandezas contratadas (X) ou do histórico; medidores; "Reservado ao Fisco" (VIII); e a área do
contribuinte (XI). A área de endereçamento, livre de cada distribuidora, não sai do XML.
"""

from __future__ import annotations

from decimal import Decimal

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
    protocolo_da_fatura,
)
from app.danfe.formatos import moeda, para_repetir
from app.danfe.nf3e import TITULO, DadosDanf3e

#: Conteúdo do QR Code; com a margem branca de 3 mm de cada lado, 29 mm (o mínimo do anexo é 25 mm).
LADO_DO_QR = 23.0
METADE = 96.0
DIREITA = ESTILO.margem + UTIL - METADE
COLUNAS_DOS_ITENS = (
    Coluna("Itens de fatura", 48, "e"),
    Coluna("Unid.", 10, "c"),
    Coluna("Quant.", 17),
    Coluna("Preço unit (R$) com tributos", 20),
    Coluna("Valor (R$)", 18),
    Coluna("PIS/COFINS", 16),
    Coluna("Base Calc. ICMS (R$)", 19),
    Coluna("Alíquota ICMS (%)", 14),
    Coluna("ICMS", 16),
    Coluna("Tarifa unit. (R$)", 16),
)


def _emitente(f: Fatura, d: DadosDanf3e) -> None:
    textos = [
        Texto(f"DANF3E - {TITULO.upper()}", negrito=True, corpo=8.5),
        Texto(d.emitente_nome, negrito=True, corpo=9),
        Texto(d.emitente_endereco),
        Texto(f"CNPJ {d.emitente_cnpj} - INSC. ESTADUAL {d.emitente_ie}"),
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


def _campo(f: Fatura, x: float, y: float, largura: float, rotulo: str, valor: str) -> float:
    """Quadro com o rótulo em cima e o valor embaixo; devolve o `y` da base."""
    textos = [Texto(rotulo, negrito=True, corpo=6), Texto(valor)]
    altura = f.altura_da_pilha(largura, textos) + 1.8
    f.folha.caixa(x, y, largura, altura)
    f.pilha(x, y, largura, textos)
    return y + altura


def _cabecalho(f: Fatura, d: DadosDanf3e, qr_code: str) -> None:
    _emitente(f, d)
    f.garantir(62)
    topo, x = f.y, ESTILO.margem
    esquerda = max(
        _campo(f, x, topo, 48, "Classificação:", d.classe),
        _campo(f, x + 48, topo, 48, "Tipo de Fornecimento:", d.fase),
    )
    cliente = [
        Texto(d.destinatario_nome, negrito=True),
        Texto(d.destinatario_nome_2),
        Texto(d.instalacao_nome),
        Texto(d.destinatario_endereco),
        Texto(f"CPF/CNPJ/RANI: {d.destinatario_documento}"),
        Texto(f"INSC. ESTADUAL: {d.destinatario_ie}"),
    ]
    fim_cliente = f.pilha(x, esquerda, 62, cliente)
    codigos = _campo(f, x + 63, esquerda + 1, 33, "CÓDIGO DA INSTALAÇÃO", d.codigo_instalacao)
    codigos = _campo(f, x + 63, codigos + 1, 33, "CÓDIGO DO CLIENTE", d.codigo_cliente)
    esquerda = max(fim_cliente, codigos) + 2
    for indice, (rotulo, valor) in enumerate(
        (
            ("REF: MÊS / ANO", d.referencia),
            ("VENCIMENTO", d.vencimento),
            ("TOTAL A PAGAR", f"R$ {d.total}"),
        )
    ):
        fim = _campo(f, x + 32 * indice, esquerda, 32, rotulo, valor)
    esquerda = fim
    if d.total_dfe:
        esquerda = f.pilha(x, esquerda, METADE, [Texto(d.total_dfe, corpo=7)]) + 1

    for indice, (rotulo, valor) in enumerate(
        (
            ("Leitura anterior", d.leitura_anterior),
            ("Leitura atual", d.leitura_atual),
            ("Nº de dias", d.dias),
            ("Próxima Leitura", d.proxima_leitura),
        )
    ):
        direita = _campo(f, DIREITA + 24 * indice, topo, 24, rotulo, valor)
    identificacao = [
        Texto(
            f"NOTA FISCAL Nº {d.numero.zfill(9)} - SÉRIE {d.serie.zfill(3)}", negrito=True, corpo=7
        ),
        Texto(f"DATA DE EMISSÃO: {d.emissao}", negrito=True, corpo=7),
        Texto(f"NÚMERO DA FATURA: {d.numero_fatura}", corpo=7),
        Texto("Consulte pela Chave de Acesso em:", corpo=7),
        Texto(d.qr_code.split("?", 1)[0], corpo=6.5),
        Texto("chave de acesso:", corpo=7),
        Texto(chave_em_blocos(d.chave), corpo=6.3),
        *protocolo_da_fatura(
            "nf3e",
            d.tipo_emissao,
            d.protocolo,
            d.data_autorizacao,
            "Protocolo de autorização:",
            corpo=5.8,
        ),
    ]
    largura = METADE - LADO_DO_QR - 7
    altura = max(f.altura_da_pilha(largura, identificacao) + 3, LADO_DO_QR + 8)
    f.folha.caixa(DIREITA, direita + 1, METADE, altura)
    imagem = qr_para_imagem(qr_code)
    desenhar_qr(
        f.pdf,
        imagem,
        (DIREITA + 4) * mm,
        f.folha.y(direita + 5 + LADO_DO_QR),
        LADO_DO_QR * mm,
    )
    f.pilha(DIREITA + LADO_DO_QR + 7, direita + 1, largura, identificacao)
    f.y = max(esquerda, direita + 1 + altura) + 1.6


def _itens(f: Fatura, d: DadosDanf3e) -> None:
    linhas = [
        (
            i.descricao,
            i.unidade,
            i.quantidade,
            i.preco,
            moeda(i.valor),
            moeda(i.pis_cofins),
            moeda(i.base),
            i.aliquota,
            moeda(i.icms),
            i.tarifa,
        )
        for i in d.itens
    ]

    def total(campo: str) -> str:
        return moeda(sum((getattr(i, campo) for i in d.itens), Decimal(0)))

    linhas.append(
        (
            "TOTAL",
            "",
            "",
            "",
            total("valor"),
            total("pis_cofins"),
            total("base"),
            "",
            total("icms"),
            "",
        )
    )
    f.tabela(COLUNAS_DOS_ITENS, linhas, corpo=6.5)


def _historico(f: Fatura, nome: str, meses: list[tuple[str, str, str]], x: float) -> None:
    f.tabela(
        (Coluna("Mês/Ano", 32, "e"), Coluna(nome, 44), Coluna("Dias", 20)),
        meses,
        titulo="HISTÓRICO DE CONSUMO",
        x=x,
    )


def _tributos_e_grandezas(
    f: Fatura, d: DadosDanf3e
) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """Tributos à esquerda; à direita as grandezas contratadas ou, sem elas, o primeiro histórico (2.9).

    Devolve os históricos que não couberam nesta faixa.
    """
    restantes = list(d.historico)
    lateral = len(d.contratadas) or (len(restantes[0][1]) if restantes else 0)
    f.garantir(14 + 5 * max(lateral, len(d.tributos)))
    topo = f.y
    f.tabela(
        (
            Coluna("Tributo", 24, "e"),
            Coluna("Base de Cálc. (R$)", 27),
            Coluna("Alíquota (%)", 18),
            Coluna("Valor (R$)", 26),
        ),
        d.tributos,
    )
    fim, f.y = f.y, topo
    if d.contratadas:
        f.tabela(
            (Coluna("", 72, "e"), Coluna("", 24)),
            d.contratadas,
            titulo="GRANDEZAS CONTRATADAS",
            x=DIREITA,
        )
    elif restantes:
        _historico(f, *restantes.pop(0), x=DIREITA)
    f.y = max(fim, f.y)
    return restantes


def _corpo(f: Fatura, d: DadosDanf3e) -> None:
    if d.mensagens:
        f.quadro(
            "MENSAGENS PRIORITÁRIAS E ALERTAS AO CONSUMIDOR",
            [Texto(m, alinhar="c") for m in d.mensagens],
        )
    _itens(f, d)
    historicos = _tributos_e_grandezas(f, d)
    if d.medicoes:
        f.tabela(
            (
                Coluna("Medidor", 34, "e"),
                Coluna("Grandezas", 44, "e"),
                Coluna("Postos horários", 32, "e"),
                Coluna("Leitura Anterior", 22),
                Coluna("Leitura Atual", 22),
                Coluna("Const. Medidor", 18),
                Coluna("Consumo", 22),
            ),
            d.medicoes,
        )
    avisos = avisos_sem_valor_fiscal(
        "nf3e", d.ambiente, d.protocolo, tipo_emissao=d.tipo_emissao, status=d.status
    )
    f.quadro(
        "Reservado ao Fisco",
        [*[Texto(a, aviso=True, alinhar="c") for a in avisos], Texto(d.mensagem_fiscal)],
        minimo=12,
    )
    for nome, meses in historicos:
        f.garantir(14 + 5 * len(meses))
        _historico(f, nome, meses, x=ESTILO.margem)
    if d.cobranca:
        f.quadro(
            "ÁREA DO CONTRIBUINTE E DETERMINAÇÕES DA ANEEL",
            [Texto(f"{rotulo}: {valor}") for rotulo, valor in d.cobranca],
        )


def desenhar_danf3e(dados: DadosDanf3e) -> bytes:
    repetidos = para_repetir(dados)
    return desenhar(
        f"DANF3E {dados.chave}",
        lambda f: _cabecalho(f, repetidos, dados.qr_code),
        lambda f: _corpo(f, dados),
    )


__all__ = ["desenhar_danf3e"]
