"""Desenho do DANFGas na disposição da figura "Modelo A4 - Opção 1" do MOC NFGas, Anexo II v1.00a.

De cima para baixo: emitente e título ao lado do destinatário; dados da nota com o QR Code (os três repetem em cada
folha); faturamento, instalação e datas com vencimento e valor total; itens com a linha "TOTAL"; tributos, taxas e
retenções; histórico; avisos; detalhamento do consumo; reservado ao fisco; e o pagamento. Logotipo, gráfico do
histórico, fórmula do consumo corrigido e os textos de banco e multa da figura não saem do XML.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from reportlab.lib.units import mm

from app.danfe.comum import (
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    desenhar_qr,
    qr_para_imagem,
    sem_residuo,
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
from app.danfe.fatura_desenho import LADO_DO_QR_FISCAL as LADO_DO_QR
from app.danfe.formatos import LIMITE_REPETIDO, moeda, para_repetir
from app.danfe.nfgas import DOCUMENTO, TITULO, DadosDanfgas

#: Conteúdo do QR Code; o anexo pede 25 mm no mínimo, contando a margem de 3 mm.
METADE = 96.0
#: Rótulo da figura para a finalidade; os da substituição já vêm com o nome dela.
ROTULOS = {"FINALIDADE": "Finalidade da emissão"}
#: Saem nos quadros próprios, não sob o título.
FORA_DO_TITULO = ("MODELO", "TIPO DE FATURAMENTO")


def _cabecalho_das_partes(f: Fatura, d: DadosDanfgas) -> None:
    """Emitente e título à esquerda, destinatário à direita."""
    emitente, cliente = dict(d.emitente), dict(d.destinatario)
    esquerda = [
        Texto(emitente["RAZÃO SOCIAL"], negrito=True, corpo=9),
        Texto(f"Endereço: {emitente['ENDEREÇO']}", corpo=7),
        Texto(f"CNPJ: {emitente['CNPJ']}", corpo=7),
        Texto(f"Insc. Estadual: {emitente['INSCRIÇÃO ESTADUAL']}", corpo=7),
        Texto(TITULO.upper(), negrito=True, corpo=8),
        *(
            Texto(f"{ROTULOS.get(rotulo, rotulo)}: {valor}", corpo=7)
            for rotulo, valor in d.identificacao
            if rotulo not in FORA_DO_TITULO
        ),
    ]
    direita = [
        Texto(cliente["NOME"], negrito=True),
        Texto(cliente["ENDEREÇO"], corpo=7),
        Texto(f"CPF/CNPJ: {cliente['CNPJ / CPF / OUTROS']}", corpo=7),
        Texto(f"IE: {cliente['INSCRIÇÃO ESTADUAL']}", corpo=7),
        Texto(f"CÓDIGO USUÁRIO: {cliente['CÓDIGO USUÁRIO']}", negrito=True),
        Texto(f"INSTALAÇÃO: {cliente['INSTALAÇÃO']}", negrito=True),
    ]
    largura = UTIL - METADE
    altura = max(f.altura_da_pilha(largura, esquerda), f.altura_da_pilha(METADE, direita)) + 3
    for x, largo, textos in (
        (ESTILO.margem, largura, esquerda),
        (ESTILO.margem + largura, METADE, direita),
    ):
        f.folha.caixa(x, f.y, largo, altura)
        f.pilha(x, f.y + 0.3, largo, textos)
    f.y += altura + 1.6


def _dados_da_nota(f: Fatura, d: DadosDanfgas, qr_code: str) -> None:
    modelo = dict(d.identificacao)["MODELO"]
    textos = [
        Texto(f"MODELO DANFGAS {modelo}", negrito=True, corpo=8),
        Texto(
            f"NÚMERO DE SÉRIE: {d.serie.zfill(3)}   NÚMERO DA NOTA FISCAL: {d.numero.zfill(9)}",
            negrito=True,
            corpo=7,
        ),
        Texto("CHAVE DE ACESSO:", corpo=7),
        Texto(chave_em_blocos(d.chave), corpo=7),
        Texto(f"Data e hora da emissão: {d.emissao}", corpo=7),
        *protocolo_da_fatura(
            DOCUMENTO,
            d.tipo_emissao,
            d.protocolo,
            d.data_autorizacao,
            "Protocolo de autorização:",
        ),
        Texto("Consulte pela Chave de Acesso em:", corpo=7),
        Texto(d.qr_code.split("?", 1)[0], corpo=6.5),
    ]
    imagem = qr_para_imagem(qr_code)
    recuo = LADO_DO_QR + 8 if imagem is not None else 0.0
    largura = UTIL - recuo
    altura = max(f.altura_da_pilha(largura, textos) + 3, recuo)
    f.folha.caixa(ESTILO.margem, f.y, UTIL, altura)
    f.linha(
        ESTILO.margem + UTIL - 22,
        f.y + 3.5,
        22,
        f"FOLHA {f.paginas}/{f.total}",
        Texto("", corpo=7, alinhar="d"),
    )
    if imagem is not None:
        desenhar_qr(
            f.pdf,
            imagem,
            (ESTILO.margem + 4) * mm,
            f.folha.y(f.y + 4 + LADO_DO_QR),
            LADO_DO_QR * mm,
        )
    f.pilha(ESTILO.margem + recuo, f.y + 0.5, largura, textos)
    f.y += altura + 1.6


def _faturamento(f: Fatura, d: DadosDanfgas) -> None:
    cliente, pagamento = dict(d.destinatario), dict(d.pagamento)
    primeira = d.leituras[0] if d.leituras else ("",) * 8
    anterior, atual, dias = primeira[3], primeira[4], primeira[6]
    esquerda = [
        ("Tipo de faturamento", dict(d.identificacao)["TIPO DE FATURAMENTO"]),
        ("Tipo da instalação", cliente["TIPO DE INSTALAÇÃO"]),
        ("Segmento", cliente["CLASSE DE CONSUMO"]),
        ("Det. segmentos", cliente["DETALHE DO SEGMENTO"]),
    ]
    meio = [
        ("Data da apresentação", pagamento.get("APRESENTAÇÃO", "")),
        ("Data da leitura anterior", anterior.split("  ")[0]),
        ("Data da leitura atual", atual.split("  ")[0]),
        ("Dias de consumo", dias),
        ("Data da leitura prevista", d.proxima_leitura),
    ]
    colunas = [
        [Texto(f"{rotulo}: {valor}", corpo=7) for rotulo, valor in pares]
        for pares in (esquerda, meio)
    ]
    altura = max(12.0, *(f.altura_da_pilha(66, textos) + 2 for textos in colunas))
    f.garantir(altura)
    for indice, textos in enumerate(colunas):
        x = ESTILO.margem + indice * 66
        f.folha.caixa(x, f.y, 66, altura)
        f.pilha(x, f.y + 0.3, 66, textos)
    x, fim = ESTILO.margem + 132, f.y
    for rotulo, chave, largura in (
        ("VENCIMENTO", "VENCIMENTO", 21),
        ("MÊS REF.", "MÊS DE REFERÊNCIA", 19),
        ("VALOR TOTAL (R$)", "VALOR TOTAL DA FATURA", 22),
    ):
        fim = max(fim, f.campo(x, f.y, largura, rotulo, pagamento.get(chave, "")))
        x += largura
    f.y = max(f.y + altura, fim) + 1.6


def _itens(f: Fatura, d: DadosDanfgas) -> None:
    """A alíquota igual em todos os itens sai no nome da coluna."""
    aliquotas = []
    for indice in range(4):
        achadas = {item.tributos[indice][0] for item in d.itens if item.tributos[indice][0]}
        aliquotas.append(achadas.pop() if len(achadas) == 1 else "")
    colunas = (
        Coluna("DESCRIÇÃO", 42, "e"),
        Coluna("CONSUMO FATURADO", 16),
        Coluna("TARIFA (R$)", 14),
        Coluna("VALOR (R$)", 16),
        Coluna("CFOP", 9, "c"),
        *(
            Coluna(f"{nome} {aliquota}".strip(), 14)
            for nome, aliquota in zip(("IBS UF", "IBS MUN.", "CBS", "ICMS"), aliquotas, strict=True)
        ),
        Coluna("BC ICMS", 14),
        Coluna("BC ICMS-ST", 13),
        Coluna("ICMS-ST", 14),
    )
    linhas = []
    totais: list[Decimal | None] = [None] * 4
    for item in d.itens:
        celulas = []
        for indice, (aliquota, valor) in enumerate(item.tributos):
            if valor is None:
                celulas.append("")
                continue
            totais[indice] = (totais[indice] or Decimal(0)) + valor
            propria = "" if aliquotas[indice] else aliquota
            celulas.append(f"{propria} {moeda(valor)}".strip())
        linhas.append(
            (
                item.descricao,
                item.consumo,
                item.tarifa,
                moeda(item.valor),
                item.cfop,
                *celulas,
                item.base_icms,
                item.base_st,
                item.icms_st,
            )
        )
    linhas.append(
        (
            "TOTAL",
            "",
            "",
            moeda(sem_residuo(sum((item.valor for item in d.itens), Decimal(0)))),
            "",
            *("" if total is None else moeda(sem_residuo(total)) for total in totais),
            "",
            "",
            "",
        )
    )
    f.tabela(colunas, linhas, titulo="ITENS DA FATURA", corpo=6)


def _pares(f: Fatura, titulo: str, pares: list[tuple[str, str]]) -> None:
    f.tabela(
        tuple(Coluna(rotulo, UTIL / len(pares), "c") for rotulo, _ in pares),
        [tuple(valor for _, valor in pares)],
        titulo=titulo,
    )


def _historico(f: Fatura, d: DadosDanfgas) -> None:
    if d.historico:
        f.tabela(
            (
                Coluna("HISTÓRICO", 58, "e"),
                Coluna("MÊS/ANO", 24, "c"),
                Coluna("CONSUMO MEDIDO", 30),
                Coluna("DIAS DE CONSUMO", 22),
                Coluna("VALOR (R$)", 30),
                Coluna("MÉDIA MENSAL", 30),
            ),
            d.historico,
            titulo="SEU HISTÓRICO",
        )


def _avisos(f: Fatura, d: DadosDanfgas) -> None:
    textos = [
        Texto(aviso, aviso=True)
        for aviso in avisos_sem_valor_fiscal(
            DOCUMENTO,
            d.ambiente,
            d.protocolo,
            tipo_emissao=d.tipo_emissao,
            status=d.status,
        )
    ]
    textos += [Texto(valor, corpo=7) for _, valor in d.mensagens]
    f.quadro("AVISOS IMPORTANTES PARA VOCÊ", textos, minimo=14)


def _consumo(f: Fatura, d: DadosDanfgas) -> None:
    if d.leituras:
        f.tabela(
            (
                Coluna("Nº EQUIPAMENTO", 27, "e"),
                Coluna("TIPO DE EQUIPAMENTO", 22, "c"),
                Coluna("TIPO DE MEDIDOR", 22, "c"),
                Coluna("LEITURA ANTERIOR", 30),
                Coluna("LEITURA ATUAL", 30),
                Coluna("CONSUMO MEDIDO", 24),
                Coluna("DIAS FATURADOS", 17),
                Coluna("CONSUMO FATURADO", 22, "c"),
            ),
            d.leituras,
            titulo="DETALHAMENTO DO CONSUMO",
        )
    com_fator = [item for item in d.itens if any(item.fatores)]
    if com_fator:
        f.tabela(
            (
                Coluna("DESCRIÇÃO", 94, "e"),
                Coluna("FATOR PODER CALORÍFICO", 25),
                Coluna("FATOR DE CORREÇÃO", 25),
                Coluna("FATOR PRESSÃO", 25),
                Coluna("FATOR °C", 25),
            ),
            list(dict.fromkeys((item.descricao, *item.fatores) for item in com_fator)),
            titulo="FATORES DE CORREÇÃO DO CONSUMO",
        )


def _pagamento(f: Fatura, d: DadosDanfgas) -> None:
    if not d.pagamento:
        return
    campos = dict(d.pagamento)
    _pares(
        f,
        "INFORMAÇÕES DE PAGAMENTO",
        [
            (rotulo, campos[rotulo])
            for rotulo in (
                "MÊS DE REFERÊNCIA",
                "VENCIMENTO",
                "VALOR TOTAL DA FATURA",
                "NRO. DA FATURA",
                "DÉBITO AUTOMÁTICO",
            )
        ],
    )
    textos = [
        Texto(f"{rotulo}: {campos[rotulo]}")
        for rotulo in ("ENTREGA DA FATURA", "CÓDIGO DE BARRAS")
        if campos[rotulo]
    ]
    pagamento(f, textos, campos["PIX"])


def _limitados(pares: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(rotulo, valor[:LIMITE_REPETIDO]) for rotulo, valor in pares]


def desenhar_danfgas(dados: DadosDanfgas) -> bytes:
    # O cabeçalho repete em cada folha: os pares dele também são limitados.
    repetidos = replace(
        para_repetir(dados),
        emitente=_limitados(dados.emitente),
        destinatario=_limitados(dados.destinatario),
        identificacao=_limitados(dados.identificacao),
    )

    def cabecalho(f: Fatura) -> None:
        _cabecalho_das_partes(f, repetidos)
        _dados_da_nota(f, repetidos, dados.qr_code)

    def corpo(f: Fatura) -> None:
        _faturamento(f, dados)
        _itens(f, dados)
        _pares(f, "TRIBUTOS E TAXAS", dados.tributos_e_taxas)
        _pares(f, "RETENÇÕES FEDERAIS", dados.retencoes)
        _historico(f, dados)
        _avisos(f, dados)
        _consumo(f, dados)
        if dados.mensagem_fiscal:
            f.quadro("RESERVADO AO FISCO", [Texto(dados.mensagem_fiscal, corpo=7)])
        _pagamento(f, dados)

    return desenhar(f"DANFGas {dados.chave}", cabecalho, corpo)


__all__ = ["desenhar_danfgas"]
