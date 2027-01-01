"""Desenho do DANFAG na disposição da figura "DANFAG A4 - Opção 1" do MOC NFAg 1.02, Anexo II.

De cima para baixo: emitente (Divisão I); destinatário ao lado de matrícula, referência, emissão, total e vencimento
(II); dados da nota com o QR Code (III), que repetem em cada folha; aviso e informações complementares; serviços e
lançamentos com a linha "TOTAL" (IV); retenções e taxas; leituras; histórico; qualidade da água; e o pagamento. Os
logotipos e a área PIX gráfica da figura não saem do XML.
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
    FIM,
    UTIL,
    Coluna,
    Fatura,
    Texto,
    desenhar,
    pagamento,
    protocolo_da_fatura,
)
from app.danfe.fatura_desenho import LADO_DO_QR_FISCAL as LADO_DO_QR
from app.danfe.formatos import LIMITE_REPETIDO, competencia, moeda, para_repetir
from app.danfe.nfag import DOCUMENTO, TITULO, DadosDanfag

#: Conteúdo do QR Code; com a margem branca de 3 mm de cada lado, 29 mm (o mínimo do anexo é 25 mm).
METADE = 96.0
LINHAS_DA_ANALISE = (
    "Nº MÍNIMO DE ANÁLISES EXIGIDAS",
    "Nº DE ANÁLISES REALIZADAS",
    "Nº DE ANÁLISES FORA DO PADRÃO",
    "Nº DE ANÁLISES QUE ATENDERAM À LEGISLAÇÃO",
    "MÉDIA MENSAL",
    "VALOR DE REFERÊNCIA",
)
MESES_POR_QUADRO = 6
#: Como na figura: mais colunas que isso partem o nome do item no meio da palavra.
ANALISES_POR_QUADRO = 7


def _emitente(f: Fatura, d: DadosDanfag) -> None:
    emitente = dict(d.emitente)
    textos = [
        Texto(TITULO.upper(), negrito=True, corpo=8.5),
        Texto(emitente["RAZÃO SOCIAL"], negrito=True, corpo=9),
        Texto(f"CNPJ: {emitente['CNPJ']}. Insc. Est.: {emitente['INSC. EST.']}"),
        Texto(f"Endereço: {emitente['ENDEREÇO']}"),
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


def _destinatario(f: Fatura, d: DadosDanfag) -> None:
    campos = dict(d.destinatario)
    topo, x, direita = f.y, ESTILO.margem, ESTILO.margem + 90
    cliente = [
        Texto(campos["NOME"], negrito=True),
        Texto(campos["NOME 2"], negrito=True),
        Texto(f"CPF/CNPJ: {campos['CNPJ / CPF / OUTROS']}"),
        Texto(campos["ENDEREÇO"]),
        *(Texto(f"{rotulo} {valor}", negrito=True, corpo=7) for rotulo, valor in d.referencias),
    ]
    fim_cliente = f.pilha(x, topo, 88, cliente)

    def fileira(y: float, quadros: tuple[tuple[str, str, float], ...]) -> float:
        esquerda, fim = direita, y
        for rotulo, valor, largura in quadros:
            fim = max(fim, f.campo(esquerda, y, largura, rotulo, valor))
            esquerda += largura
        return fim

    y = fileira(
        topo,
        (
            ("Nº DE MATRÍCULA", campos["MATRÍCULA / FORNECIMENTO"], 29),
            ("MÊS DE REFERÊNCIA", campos["MÊS DE REFERÊNCIA"], 27),
            ("DATA DE EMISSÃO", d.emissao, 22),
            ("TOTAL A PAGAR", f"R$ {campos['TOTAL A PAGAR']}", 26),
        ),
    )
    y = fileira(
        y + 1,
        (
            ("Nº DE FATURA", campos["NRO. DA FATURA"], 29),
            ("NRO. DO CLIENTE", campos["NRO. DO CLIENTE"], 27),
            ("TIPO DE LIGAÇÃO", campos["TIPO DE LIGAÇÃO"], 22),
            ("VENCIMENTO", campos["VENCIMENTO"], 26),
        ),
    )
    # De 2027 em diante: IBS, CBS e o total do DF-e, quando diferem do total a pagar.
    do_dfe = [
        Texto(f"{rotulo}: {valor}", corpo=7, alinhar="d")
        for rotulo, valor in d.destinatario
        if rotulo.endswith("(TOTAL)") or rotulo.startswith("TOTAL DO DF-E")
    ]
    y = f.pilha(direita, y, UTIL - 90, do_dfe)
    f.y = max(fim_cliente, y) + 1.6


def _dados_da_nota(f: Fatura, d: DadosDanfag, qr_code: str) -> None:
    textos = [
        Texto("DADOS DA NOTA FISCAL", negrito=True, corpo=8),
        Texto(
            f"NOTA FISCAL Nº {d.numero.zfill(9)} - SÉRIE {d.serie.zfill(3)} - "
            f"DATA DE EMISSÃO: {d.emissao}",
            negrito=True,
            corpo=7,
        ),
        Texto("Consulte pela Chave de Acesso em:", corpo=7),
        Texto(d.qr_code.split("?", 1)[0], corpo=6.5),
        Texto("CHAVE DE ACESSO:", corpo=7),
        Texto(chave_em_blocos(d.chave), corpo=7),
        *protocolo_da_fatura(
            DOCUMENTO,
            d.tipo_emissao,
            d.protocolo,
            d.data_autorizacao,
            "PROTOCOLO DE AUTORIZAÇÃO:",
        ),
    ]
    imagem = qr_para_imagem(qr_code)
    recuo = LADO_DO_QR + 8 if imagem is not None else 0.0
    largura = UTIL - recuo
    altura = max(f.altura_da_pilha(largura, textos) + 3, recuo)
    f.folha.caixa(ESTILO.margem, f.y, UTIL, altura)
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


def _avisos_e_complementares(f: Fatura, d: DadosDanfag) -> None:
    avisos = [
        Texto(aviso, aviso=True, alinhar="c")
        for aviso in avisos_sem_valor_fiscal(
            DOCUMENTO,
            d.ambiente,
            d.protocolo,
            tipo_emissao=d.tipo_emissao,
            status=d.status,
        )
    ]
    mensagens = [Texto(m, corpo=7) for m in d.mensagens]
    altura = 4.5 + max(f.altura_da_pilha(METADE, avisos), f.altura_da_pilha(METADE, mensagens), 8)
    if f.y + altura + 1.5 > FIM:
        f.quadro("AVISO", avisos)
        f.quadro("INFORMAÇÕES COMPLEMENTARES", mensagens)
        return
    for x, titulo, textos in (
        (ESTILO.margem, "AVISO", avisos),
        (ESTILO.margem + UTIL - METADE, "INFORMAÇÕES COMPLEMENTARES", mensagens),
    ):
        f.folha.caixa(x, f.y, METADE, altura + 1.5)
        f.pilha(x, f.y + 0.3, METADE, [Texto(titulo, negrito=True, corpo=7), *textos])
    f.y += altura + 3.1


def _itens(f: Fatura, d: DadosDanfag) -> None:
    """Serviços e lançamentos; a alíquota igual em todos os itens sai no nome da coluna, como na figura."""
    aliquotas = []
    for indice in range(3):
        achadas = {item.tributos[indice][0] for item in d.itens if item.tributos}
        aliquotas.append(achadas.pop() if len(achadas) == 1 else "")
    colunas = (
        Coluna("DESCRIÇÃO", 67, "e"),
        Coluna("UNID.", 10, "c"),
        Coluna("QUANT.", 16),
        Coluna("PREÇO UNIT. R$", 18),
        Coluna("VALOR R$", 20),
        *(
            Coluna(f"{nome} {aliquota}".strip(), 21)
            for nome, aliquota in zip(
                ("IBS ESTADUAL", "IBS MUNICIPAL", "CBS"), aliquotas, strict=True
            )
        ),
    )
    linhas = []
    totais: list[Decimal | None] = [None, None, None]
    for item in d.itens:
        celulas = ["", "", ""]
        for indice, (aliquota, valor) in enumerate(item.tributos):
            totais[indice] = (totais[indice] or Decimal(0)) + valor
            propria = "" if aliquotas[indice] else aliquota
            celulas[indice] = f"{propria} {moeda(valor)}".strip()
        linhas.append(
            (item.descricao, item.unidade, item.quantidade, item.preco, moeda(item.valor), *celulas)
        )
    linhas.append(
        (
            "TOTAL",
            "",
            "",
            "",
            moeda(sem_residuo(sum((item.valor for item in d.itens), Decimal(0)))),
            *("" if total is None else moeda(sem_residuo(total)) for total in totais),
        )
    )
    f.tabela(colunas, linhas, titulo="DESCRIÇÃO DOS SERVIÇOS / LANÇAMENTOS")


def _leituras(f: Fatura, d: DadosDanfag) -> None:
    if d.leituras:
        f.tabela(
            (
                Coluna("MEDIDOR", 32, "e"),
                Coluna("LEITURA ANTERIOR", 40),
                Coluna("LEITURA ATUAL", 40),
                Coluna("NÚMERO DE DIAS", 22),
                Coluna("CONSUMO MEDIDO", 30),
                Coluna("CONSUMO FATURADO", 30),
            ),
            d.leituras,
            titulo="LEITURAS",
        )
    textos = [
        Texto(f"{rotulo}: {valor}", corpo=7)
        for rotulo, valor in (
            ("Tipo de consumo faturado", d.origem_do_consumo),
            ("Próxima leitura", d.proxima_leitura),
            ("Unidades atendidas", "; ".join(d.unidades_atendidas)),
        )
        if valor
    ]
    if textos:
        f.quadro("", textos)


def _historico(f: Fatura, d: DadosDanfag) -> None:
    meses = sorted({mes for _, volumes, _ in d.historico for mes in volumes}, reverse=True)
    for inicio in range(0, len(meses), MESES_POR_QUADRO):
        quadro = meses[inicio : inicio + MESES_POR_QUADRO]
        largura = 120 / len(quadro)
        f.tabela(
            (
                Coluna("TIPO MEDIÇÃO", 50, "e"),
                *(Coluna(competencia(mes), largura) for mes in quadro),
                Coluna("MÉDIA MENSAL", 24),
            ),
            [
                (tipo, *(volumes.get(mes, "") for mes in quadro), media)
                for tipo, volumes, media in d.historico
            ],
            titulo="HISTÓRICO DE CONSUMO",
        )


def _qualidade(f: Fatura, d: DadosDanfag) -> None:
    textos = [
        Texto(f"{rotulo}: {valor}", corpo=7)
        for rotulo, valor in (
            ("SISTEMA DE ABASTECIMENTO DE ÁGUA", d.sistema_de_abastecimento),
            ("COMPETÊNCIA DA ANÁLISE", d.competencia_da_analise),
            ("CONCLUSÃO", d.conclusao),
        )
        if valor
    ]
    titulo = "INFORMAÇÕES SOBRE A QUALIDADE DA ÁGUA"
    for inicio in range(0, len(d.analises), ANALISES_POR_QUADRO):
        analises = d.analises[inicio : inicio + ANALISES_POR_QUADRO]
        largura = 134 / len(analises)
        f.tabela(
            (Coluna("DESCRIÇÃO", 60, "e"), *(Coluna(item, largura) for item, _ in analises)),
            [
                (rotulo, *(valores[indice] for _, valores in analises))
                for indice, rotulo in enumerate(LINHAS_DA_ANALISE)
                if any(valores[indice] for _, valores in analises)
            ],
            titulo=titulo,
            corpo=6,
        )
    if textos:
        f.quadro("" if d.analises else titulo, textos)


def _pagamento(f: Fatura, d: DadosDanfag) -> None:
    if not d.pagamento:
        return
    campos = dict(d.pagamento)
    f.tabela(
        (
            Coluna("MÊS REFERÊNCIA", 30, "c"),
            Coluna("VENCIMENTO", 30, "c"),
            Coluna("TOTAL (R$)", 40, "c"),
            Coluna("COD. DÉB. AUTOMÁTICO", 47, "c"),
            Coluna("Nº FAT. / MAT.", 47, "c"),
        ),
        [
            tuple(
                campos[rotulo]
                for rotulo in (
                    "MÊS DE REFERÊNCIA",
                    "VENCIMENTO",
                    "VALOR TOTAL DA FATURA",
                    "DÉBITO AUTOMÁTICO",
                    "Nº FAT. / MAT.",
                )
            )
        ],
        titulo="INFORMAÇÕES DE PAGAMENTO",
        corpo=9,
    )
    textos = [
        Texto(f"{rotulo}: {campos[rotulo]}") for rotulo in ("CÓDIGO DE BARRAS",) if campos[rotulo]
    ]
    pagamento(f, textos, campos["PIX"])


def _limitados(pares: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(rotulo, valor[:LIMITE_REPETIDO]) for rotulo, valor in pares]


def desenhar_danfag(dados: DadosDanfag) -> bytes:
    # O cabeçalho repete em cada folha: os pares dele também são limitados.
    repetidos = replace(
        para_repetir(dados),
        emitente=_limitados(dados.emitente),
        destinatario=_limitados(dados.destinatario),
        referencias=_limitados(dados.referencias),
    )

    def cabecalho(f: Fatura) -> None:
        _emitente(f, repetidos)
        _destinatario(f, repetidos)
        _dados_da_nota(f, repetidos, dados.qr_code)

    def corpo(f: Fatura) -> None:
        _avisos_e_complementares(f, dados)
        _itens(f, dados)
        f.tabela(
            tuple(Coluna(rotulo, UTIL / 6, "c") for rotulo, _ in dados.retencoes_e_taxas),
            [tuple(valor for _, valor in dados.retencoes_e_taxas)],
            titulo="RETENÇÕES FEDERAIS / TAXAS",
        )
        _leituras(f, dados)
        _historico(f, dados)
        _qualidade(f, dados)
        if dados.mensagem_fiscal:
            f.quadro("RESERVADO AO FISCO", [Texto(dados.mensagem_fiscal, corpo=7)])
        _pagamento(f, dados)

    return desenhar(f"DANFAG {dados.chave}", cabecalho, corpo)


__all__ = ["desenhar_danfag"]
