"""Desenho do DANFE A4 retrato, em folhas soltas: o modelo do MOC 7.0, Anexo II, Anexo III.02 (página 25).

O que o manual fixa e como sai aqui (os itens são do Anexo II):

* **Quadros e campos** (3.1, 3.6.3 e Anexo III.02): todos, na ordem do modelo, com o rótulo mesmo sem valor. Só somem os
  que o item 3.3 deixa suprimir e que não têm dado: ISSQN; retirada e entrega (3.1.4 e 3.1.5) só existem com o grupo no
  XML. O bloco "Total do IBS/CBS/IS" vem logo depois do cálculo do imposto (NT 2026.010 v1.10, item 4.1).
* **Letras** (3.7): Times, com os corpos mínimos de cada campo. O valor que não cabe continua em outra linha do mesmo
  campo; a letra não encolhe.
* **Nada cortado em silêncio** (3.1 e 3.1.8): o que passa do espaço do campo termina em "..." e sai inteiro em
  Informações Complementares, que continuam nas folhas seguintes, como os produtos.
* **Folhas adicionais** (3.5): o mesmo topo da primeira, sem o canhoto, e o resto da folha para os produtos e para a
  continuação das informações complementares.
* **Avisos**: homologação, contingência, falta de protocolo e uso não autorizado têm uma faixa própria acima do quadro
  do emitente, em toda folha. A simulação e a situação do documento são marca d'água (`app.danfe.marca_dagua`).

As medidas são em milímetros, a partir do canto de cima da folha.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from itertools import batched

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth

from app.danfe.a4 import DadosDanfeA4, ItemNfe, Local, Volume
from app.danfe.comum import (
    ALTURA_CODIGO,
    LARGURA_MAXIMA,
    ROTULO_DADOS_DA_NFE,
    ROTULO_PROTOCOLO_EPEC,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    contingencia_atual,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    epec_registrado,
    protocolo_com_data,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import quebrar
from app.danfe.logo import logo_atual
from app.danfe.quadros import Ajuste, Campo, Estilo, Fila, Folha, Quadro, altura_do_quadro

#: Item 3.7: "Todos os caracteres deverão estar impressos na fonte Times New Roman ou na fonte Courier New".
#: `Times-Roman` e `Times-Bold` são as fontes-base do PDF equivalentes (não precisam de arquivo de fonte).
NORMAL = "Times-Roman"
NEGRITO = "Times-Bold"

#: Margens: de 0,2 a 0,8 cm (item 3.6.2).
MARGEM = 5.0
LARGURA = 200.0
FIM = 297 - MARGEM

#: Corpos (item 3.7): título de bloco e rótulo de coluna a partir de 5 pt, os outros rótulos e os produtos a partir de 6,
#: endereço do emitente a partir de 8, demais campos a partir de 10.
CORPO_COLUNA = 5.5
CORPO_ITEM = 7.0
CORPO_ITEM_MINIMO = 6.0
CORPO_COMPLEMENTAR = 7.5

ESTILO = Estilo(
    altura_da_folha=297,
    margem=MARGEM,
    normal=NORMAL,
    negrito=NEGRITO,
    corpo_titulo=7.0,
    corpo_rotulo=6.0,
    corpo_valor=10.0,
)
RECUO = ESTILO.recuo
BASE_ROTULO = ESTILO.base_rotulo
BASE_VALOR = ESTILO.base_valor
PASSO_VALOR = ESTILO.passo_valor
ALTURA_CAMPO = ESTILO.altura_campo
ALTURA_TITULO = ESTILO.altura_titulo
CORPO_ROTULO = ESTILO.corpo_rotulo
CORPO_VALOR = ESTILO.corpo_valor
PASSO_COMPLEMENTAR = 3.1
#: Dados adicionais da primeira folha: a altura do modelo e a menor, quando os quadros crescem.
ALTURA_ADICIONAIS = 33.0
MINIMO_ADICIONAIS = 20.0
LARGURA_COMPLEMENTAR = 130.0
CABECALHO_ITENS = 6.0
PASSO_ITEM = 2.9
FOLGA_ITEM = 1.3
#: Item com até tantas linhas não se divide entre duas folhas.
LINHAS_JUNTAS = 12
#: Menor espaço dos produtos na primeira folha, com o cabeçalho das colunas.
MINIMO_PRODUTOS = 22.0

LARGURA_EMITENTE = 73.0
LARGURA_DANFE = 36.0
LARGURA_CHAVE = LARGURA - LARGURA_EMITENTE - LARGURA_DANFE
ALTURA_TOPO = 38.0
LADO_LOGO = 22.0

TEXTO_AUTENTICIDADE = (
    "Consulta de autenticidade no portal nacional da NF-e www.nfe.fazenda.gov.br/portal "
    "ou no site da Sefaz Autorizadora"
)
#: Campo 1 do DANFE com EPEC (MOC 7.0 Anexo II §3.9.3).
TEXTO_AUTENTICIDADE_EPEC = (
    "Consulta de autenticidade no portal da NF-e www.nfe.fazenda.gov.br/portal"
)


def _numero_da_nota(numero: str) -> str:
    if not re.fullmatch(r"[0-9]{1,9}", numero):
        return numero
    return f"{int(numero):011,}".replace(",", ".")


def _serie(serie: str) -> str:
    return serie.zfill(3) if serie else ""


# --- Topo: canhoto e quadros repetidos em toda folha ----------------------------------------------------------


@dataclass(slots=True)
class _Topo:
    """O que se repete em cada folha (item 3.5), já quebrado em linhas."""

    avisos: list[str]
    ausentes: str
    nome: list[str]
    endereco: list[str]
    chave: list[str]
    campo1: list[str]
    altura: float
    filas: list[Fila]
    numero: list[str]


def _montar_topo(dados: DadosDanfeA4, ajuste: Ajuste, *, tem_logo: bool) -> _Topo:
    util = LARGURA_EMITENTE - 2 * RECUO - (LADO_LOGO + 2 if tem_logo else 0)
    nome = ajuste.linhas(
        "EMITENTE, NOME", dados.emitente_nome, util, fonte=NEGRITO, corpo=12, limite=5
    )
    cep = f"CEP {dados.emitente_cep}" if dados.emitente_cep else ""
    cidade = "  ".join(filter(None, (dados.emitente_municipio_uf, cep)))
    linhas_da_cidade = [(cidade, 2)]
    if len(quebrar(cidade, NEGRITO, 8, util * mm)) > 2:
        # Município longo demais: a UF e o CEP têm linha própria e não saem do quadro.
        municipio, _, uf = dados.emitente_municipio_uf.rpartition("/")
        linhas_da_cidade = [(municipio, 1), ("  ".join(filter(None, (uf, cep))), 1)]
    endereco: list[str] = []
    for parte, limite in (
        (dados.emitente_endereco, 6),
        *linhas_da_cidade,
        (f"Fone/Fax {dados.emitente_telefone}" if dados.emitente_telefone else "", 1),
    ):
        endereco += ajuste.linhas(
            "EMITENTE, ENDEREÇO", parte, util, fonte=NEGRITO, corpo=8, limite=limite
        )
    chave = ajuste.linhas(
        "CHAVE DE ACESSO",
        chave_em_blocos(dados.chave),
        LARGURA_CHAVE - 2 * RECUO,
        fonte=NEGRITO,
        limite=2,
    )
    com_epec = epec_registrado("nfe", dados.tipo_emissao, dados.protocolo)
    if com_epec:
        info = contingencia_atual()
        rotulo = ROTULO_PROTOCOLO_EPEC
        protocolo = protocolo_com_data(info.epec_protocolo, info.epec_data)
    elif dados.dados_da_nfe:
        rotulo, protocolo = ROTULO_DADOS_DA_NFE, chave_em_blocos(dados.dados_da_nfe)
    else:
        rotulo = "PROTOCOLO DE AUTORIZAÇÃO DE USO"
        protocolo = protocolo_com_data(dados.protocolo, dados.data_autorizacao)
    campo1 = quebrar(
        TEXTO_AUTENTICIDADE_EPEC if com_epec else TEXTO_AUTENTICIDADE,
        NORMAL,
        CORPO_VALOR,
        (LARGURA_CHAVE - 2 * RECUO) * mm,
    )
    filas = [
        ajuste.fila(
            "NOTA",
            [
                Campo("NATUREZA DA OPERAÇÃO", dados.natureza, LARGURA - LARGURA_CHAVE),
                Campo(rotulo, protocolo, LARGURA_CHAVE, "c"),
            ],
        ),
        ajuste.fila(
            "EMITENTE",
            [
                Campo("INSCRIÇÃO ESTADUAL", dados.emitente_ie, 67, "c"),
                Campo("INSCRIÇÃO ESTADUAL DO SUBSTITUTO TRIBUTÁRIO", dados.emitente_ie_st, 67, "c"),
                Campo("CNPJ / CPF", dados.emitente_documento, 66, "c"),
            ],
        ),
    ]
    numero = [
        ajuste.linhas("NOTA, NÚMERO", texto, LARGURA_DANFE - 2, fonte=NEGRITO, limite=1)[0]
        for texto in (f"Nº {_numero_da_nota(dados.numero)}", f"SÉRIE {_serie(dados.serie)}")
    ]
    return _Topo(
        avisos=avisos_sem_valor_fiscal(
            "nfe",
            dados.ambiente,
            dados.protocolo,
            tipo_emissao=dados.tipo_emissao,
            status=dados.status,
        ),
        ausentes=(
            f"Campos não encontrados no XML: {', '.join(dados.ausentes)}" if dados.ausentes else ""
        ),
        nome=nome,
        endereco=endereco,
        chave=chave,
        campo1=campo1,
        altura=max(
            ALTURA_TOPO + max(0, len(chave) - 1) * PASSO_VALOR,
            5 + len(nome) * 4.6 + len(endereco) * 3.2 + 1.5,
        ),
        filas=filas,
        numero=numero,
    )


def _altura_do_topo(topo: _Topo) -> float:
    avisos = len(topo.avisos) * 4.4 + (3.0 if topo.ausentes else 0)
    return avisos + topo.altura + sum(altura for _, altura in topo.filas)


def _desenhar_topo(
    f: Folha, topo: _Topo, dados: DadosDanfeA4, y: float, folha: int, folhas: int
) -> float:
    pdf = f.pdf
    if topo.avisos:
        desenhar_avisos(
            pdf,
            topo.avisos,
            x_inicio=MARGEM * mm,
            x_fim=(MARGEM + LARGURA) * mm,
            y=f.y(y + 3.3),
            tamanho_maximo=11,
            entrelinha=4.4 * mm,
            fonte=NEGRITO,
        )
        y += len(topo.avisos) * 4.4
    if topo.ausentes:
        f.texto(MARGEM, y + 2.1, topo.ausentes, corpo=CORPO_ROTULO)
        y += 3.0

    # Emitente (item 3.1.3): nome a partir de 12 pt, o resto a partir de 8, tudo em negrito (item 3.7.6).
    x = MARGEM
    f.caixa(x, y, LARGURA_EMITENTE, topo.altura)
    f.texto(x + RECUO, y + BASE_ROTULO, "IDENTIFICAÇÃO DO EMITENTE", corpo=CORPO_ROTULO)
    logo = logo_atual()
    inicio = x + RECUO
    if logo is not None:
        pdf.drawImage(
            logo,
            inicio * mm,
            f.y(y + (topo.altura + 2 + LADO_LOGO) / 2),
            width=LADO_LOGO * mm,
            height=LADO_LOGO * mm,
            preserveAspectRatio=True,
            anchor="c",
        )
        inicio += LADO_LOGO + 2
    centro = (inicio + x + LARGURA_EMITENTE - RECUO) / 2
    ocupado = len(topo.nome) * 4.6 + len(topo.endereco) * 3.2
    linha = y + 3 + (topo.altura - 3 - ocupado) / 2
    for parte in topo.nome:
        f.texto(centro, linha + 3.6, parte, fonte=NEGRITO, corpo=12, alinhar="c")
        linha += 4.6
    for parte in topo.endereco:
        f.texto(centro, linha + 2.6, parte, fonte=NEGRITO, corpo=8, alinhar="c")
        linha += 3.2

    x += LARGURA_EMITENTE
    centro = x + LARGURA_DANFE / 2
    f.caixa(x, y, LARGURA_DANFE, topo.altura)
    f.texto(centro, y + 5, "DANFE", fonte=NEGRITO, corpo=14, alinhar="c")
    for indice, parte in enumerate(("DOCUMENTO AUXILIAR", "DA NOTA FISCAL", "ELETRÔNICA")):
        f.texto(centro, y + 8.6 + indice * 3.1, parte, corpo=8, alinhar="c")
    f.texto(x + 3, y + 19.2, "0 - ENTRADA", corpo=8)
    f.texto(x + 3, y + 22.7, "1 - SAÍDA", corpo=8)
    f.caixa(x + 26, y + 16.6, 7, 7)
    f.texto(x + 29.5, y + 21.4, dados.operacao[:1], fonte=NEGRITO, corpo=11, alinhar="c")
    for indice, parte in enumerate((*topo.numero, f"FOLHA {folha}/{folhas}")):
        f.texto(centro, y + 28 + indice * 4.2, parte, fonte=NEGRITO, alinhar="c")

    x += LARGURA_DANFE
    f.caixa(x, y, LARGURA_CHAVE, topo.altura)
    if dados.chave:
        desenhar_codigo_da_chave(
            pdf,
            dados.chave,
            (x + LARGURA_CHAVE / 2) * mm - LARGURA_MAXIMA / 2,
            f.y(y + 1.5),
            ALTURA_CODIGO,
            centralizar=True,
        )
    alto = y + 13
    altura_da_chave = ALTURA_CAMPO + max(0, len(topo.chave) - 1) * PASSO_VALOR
    f.caixa(x, alto, LARGURA_CHAVE, altura_da_chave)
    f.texto(x + RECUO, alto + BASE_ROTULO, "CHAVE DE ACESSO", corpo=CORPO_ROTULO)
    for indice, parte in enumerate(topo.chave):
        f.texto(
            x + LARGURA_CHAVE / 2,
            alto + BASE_VALOR + indice * PASSO_VALOR,
            parte,
            fonte=NEGRITO,
            alinhar="c",
        )
    alto += altura_da_chave
    if dados.dados_da_nfe:
        # Campos 1 e 2 em FS-DA: o segundo código de barras e os mesmos 36 dígitos em blocos (item 3.9.2).
        desenhar_codigo_da_chave(
            pdf,
            dados.dados_da_nfe,
            (x + LARGURA_CHAVE / 2) * mm - LARGURA_MAXIMA / 2,
            f.y(alto + (y + topo.altura - alto - ALTURA_CODIGO / mm) / 2),
            ALTURA_CODIGO,
            centralizar=True,
        )
    else:
        linha = alto + (y + topo.altura - alto - len(topo.campo1) * PASSO_VALOR) / 2
        for indice, parte in enumerate(topo.campo1):
            f.texto(x + LARGURA_CHAVE / 2, linha + 2.9 + indice * PASSO_VALOR, parte, alinhar="c")
    y += topo.altura
    for fila in topo.filas:
        y = f.fila(y, fila)
    return y


ALTURA_CANHOTO = 17.0
PICOTE = 4.0


def _desenhar_canhoto(f: Folha, dados: DadosDanfeA4, topo: _Topo) -> float:
    y, direita = MARGEM, 40.0
    esquerda = LARGURA - direita
    recebemos = (
        f"RECEBEMOS DE {dados.emitente_nome[:60]} OS PRODUTOS E/OU SERVIÇOS CONSTANTES DA NOTA FISCAL ELETRÔNICA "
        f"INDICADA AO LADO. EMISSÃO: {dados.emissao[:10]}. VALOR TOTAL: {dados.valor_total}. "
        f"DESTINATÁRIO: {dados.destinatario_nome[:60]}"
    )
    f.caixa(MARGEM, y, esquerda, 9)
    linhas = quebrar(recebemos, NORMAL, CORPO_ROTULO, (esquerda - 2 * RECUO) * mm)
    for indice, parte in enumerate(linhas[:3]):
        f.texto(MARGEM + RECUO, y + 2.6 + indice * 2.6, parte, corpo=CORPO_ROTULO)
    f.fila(
        y + 9,
        (
            [
                Campo("DATA DE RECEBIMENTO", "", 42),
                Campo("IDENTIFICAÇÃO E ASSINATURA DO RECEBEDOR", "", esquerda - 42),
            ],
            ALTURA_CANHOTO - 9,
        ),
    )
    x = MARGEM + esquerda
    f.caixa(x, y, direita, ALTURA_CANHOTO)
    f.texto(x + direita / 2, y + 5, "NF-e", fonte=NEGRITO, corpo=12, alinhar="c")
    for indice, parte in enumerate(topo.numero):
        f.texto(x + direita / 2, y + 10 + indice * 4.6, parte, fonte=NEGRITO, corpo=10, alinhar="c")
    y += ALTURA_CANHOTO + PICOTE / 2
    f.pdf.setDash(1.5, 1.5)
    f.pdf.line(MARGEM * mm, f.y(y), (MARGEM + LARGURA) * mm, f.y(y))
    f.pdf.setDash()
    return y + PICOTE / 2


# --- Quadros da primeira folha --------------------------------------------------------------------------------


def _quadro_local(titulo: str, local: Local, ajuste: Ajuste) -> Quadro:
    return titulo, [
        ajuste.fila(
            titulo,
            [
                Campo("NOME / RAZÃO SOCIAL", local.nome, 118),
                Campo("CNPJ / CPF", local.documento, 45, "c"),
                Campo("INSCRIÇÃO ESTADUAL", local.ie, 37, "c"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("ENDEREÇO", local.endereco, 115),
                Campo("BAIRRO / DISTRITO", local.bairro, 62),
                Campo("CEP", local.cep, 23, "c"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("MUNICÍPIO", local.municipio, 145),
                Campo("UF", local.uf, 10, "c"),
                Campo("FONE / FAX", local.telefone, 45, "c"),
            ],
        ),
    ]


def _quadro_destinatario(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro:
    titulo = "DESTINATÁRIO / REMETENTE"
    return titulo, [
        ajuste.fila(
            titulo,
            [
                Campo("NOME / RAZÃO SOCIAL", dados.destinatario_nome, 122),
                Campo("CNPJ / CPF", dados.destinatario_documento, 45, "c"),
                Campo("DATA DA EMISSÃO", dados.emissao[:10], 33, "c"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("ENDEREÇO", dados.destinatario_endereco, 96),
                Campo("BAIRRO / DISTRITO", dados.destinatario_bairro, 48),
                Campo("CEP", dados.destinatario_cep, 23, "c"),
                Campo("DATA DA ENTRADA / SAÍDA", dados.saida[:10], 33, "c"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("MUNICÍPIO", dados.destinatario_municipio, 82),
                Campo("FONE / FAX", dados.destinatario_telefone, 38, "c"),
                Campo("UF", dados.destinatario_uf, 10, "c"),
                Campo("INSCRIÇÃO ESTADUAL", dados.destinatario_ie, 37, "c"),
                Campo("HORA DA SAÍDA", dados.saida[11:], 33, "c"),
            ],
        ),
    ]


def _quadro_fatura(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro:
    """Fatura e duplicatas; sem cobrança no XML, as formas de pagamento (item 3.1.6)."""
    titulo = "FATURA / DUPLICATA"
    partes = [f"Fatura {dados.fatura}"] if dados.fatura else []
    if dados.duplicatas:
        partes.append(f"Duplicatas: {'; '.join(dados.duplicatas)}")
    if dados.pagamentos:
        partes.append(f"Pagamento: {'; '.join(dados.pagamentos)}")
    return titulo, [ajuste.fila_sem_rotulo(titulo, ". ".join(partes), LARGURA)]


def _quadro_imposto(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro:
    titulo = "CÁLCULO DO IMPOSTO"
    return titulo, [
        ajuste.fila(
            titulo,
            [
                Campo("BASE DE CÁLCULO DO ICMS", dados.base_icms, 40, "d"),
                Campo("VALOR DO ICMS", dados.valor_icms, 40, "d"),
                Campo("BASE DE CÁLCULO DO ICMS ST", dados.base_icms_st, 40, "d"),
                Campo("VALOR DO ICMS SUBSTITUIÇÃO", dados.valor_icms_st, 40, "d"),
                Campo("VALOR TOTAL DOS PRODUTOS", dados.valor_produtos, 40, "d"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("VALOR DO FRETE", dados.valor_frete, 33, "d"),
                Campo("VALOR DO SEGURO", dados.valor_seguro, 33, "d"),
                Campo("DESCONTO", dados.valor_desconto, 33, "d"),
                Campo("OUTRAS DESPESAS ACESSÓRIAS", dados.valor_outras, 35, "d"),
                Campo("VALOR TOTAL DO IPI", dados.valor_ipi, 33, "d"),
                Campo("VALOR TOTAL DA NOTA", dados.valor_total, 33, "d"),
            ],
        ),
    ]


def _quadro_rtc(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro:
    """NT 2026.010 v1.10, item 4.1: os totais que o XML traz, quatro por linha."""
    titulo = "TOTAL DO IBS/CBS/IS"
    filas = []
    for grupo in batched(dados.totais_rtc, 4):
        largura = LARGURA / len(grupo)
        filas.append(
            ajuste.fila(titulo, [Campo(rotulo, valor, largura, "d") for rotulo, valor in grupo])
        )
    return titulo, filas


def _quadro_transporte(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro:
    titulo = "TRANSPORTADOR / VOLUMES TRANSPORTADOS"
    filas = [
        ajuste.fila(
            titulo,
            [
                Campo("NOME / RAZÃO SOCIAL", dados.transportador_nome, 68),
                Campo("FRETE POR CONTA", dados.modalidade_frete, 32),
                Campo("CÓDIGO ANTT", dados.veiculo_antt, 29, "c"),
                Campo("PLACA DO VEÍCULO", dados.veiculo_placa, 24, "c"),
                Campo("UF", dados.veiculo_uf, 10, "c"),
                Campo("CNPJ / CPF", dados.transportador_documento, 37, "c"),
            ],
        ),
        ajuste.fila(
            titulo,
            [
                Campo("ENDEREÇO", dados.transportador_endereco, 90),
                Campo("MUNICÍPIO", dados.transportador_municipio, 63),
                Campo("UF", dados.transportador_uf, 10, "c"),
                Campo("INSCRIÇÃO ESTADUAL", dados.transportador_ie, 37, "c"),
            ],
        ),
    ]
    volumes = dados.volumes or [Volume()]
    impressos = volumes[: ajuste.limite]
    filas += [
        ajuste.fila(
            titulo,
            [
                Campo("QUANTIDADE", volume.quantidade, 28, "c"),
                Campo("ESPÉCIE", volume.especie, 34),
                Campo("MARCA", volume.marca, 34),
                Campo("NUMERAÇÃO", volume.numeracao, 34),
                Campo("PESO BRUTO", volume.peso_bruto, 35, "d"),
                Campo("PESO LÍQUIDO", volume.peso_liquido, 35, "d"),
            ],
        )
        for volume in impressos
    ]
    if resto := volumes[len(impressos) :]:
        ajuste.sobras.append(f"DEMAIS VOLUMES: {'; '.join(map(_volume_em_texto, resto))}")
    return titulo, filas


def _volume_em_texto(volume: Volume) -> str:
    partes = (
        ("", f"{volume.quantidade} {volume.especie}".strip()),
        ("marca ", volume.marca),
        ("numeração ", volume.numeracao),
        ("peso bruto ", volume.peso_bruto),
        ("peso líquido ", volume.peso_liquido),
    )
    return ", ".join(f"{nome}{valor}" for nome, valor in partes if valor)


def _quadro_issqn(dados: DadosDanfeA4, ajuste: Ajuste) -> Quadro | None:
    """Suprimido quando a nota não tem nada dele (item 3.3.3)."""
    valores = (
        dados.issqn_inscricao_municipal,
        dados.issqn_valor_servicos,
        dados.issqn_base,
        dados.issqn_valor,
    )
    if not any(valores):
        return None
    titulo = "CÁLCULO DO ISSQN"
    rotulos = (
        "INSCRIÇÃO MUNICIPAL",
        "VALOR TOTAL DOS SERVIÇOS",
        "BASE DE CÁLCULO DO ISSQN",
        "VALOR DO ISSQN",
    )
    campos = [
        Campo(rotulo, valor, LARGURA / 4, "d" if indice else "c")
        for indice, (rotulo, valor) in enumerate(zip(rotulos, valores, strict=True))
    ]
    return titulo, [ajuste.fila(titulo, campos)]


@dataclass(slots=True)
class _Montagem:
    """A primeira folha resolvida: o que se repete, os quadros fixos e o texto dos dados adicionais."""

    topo: _Topo
    quadros: list[Quadro]
    issqn: Quadro | None
    complementares: list[str]
    alto_dos_produtos: float
    #: Do fim dos produtos ao fim da folha, sem o ISSQN.
    fundo: float


def _montar(dados: DadosDanfeA4, *, tem_logo: bool) -> _Montagem:
    """Cada campo usa até três linhas. Se a primeira folha não comportar, os quadros de retirada e entrega, que o manual
    deixa facultativos, vão para o texto, e os campos usam menos linhas. Com uma linha por campo a folha sempre comporta."""
    minimo = MINIMO_PRODUTOS + ALTURA_TITULO + MINIMO_ADICIONAIS
    for limite, com_locais in ((3, True), (2, True), (3, False), (2, False)):
        montagem = _tentar(dados, limite, com_locais=com_locais, tem_logo=tem_logo)
        if montagem.fundo - montagem.alto_dos_produtos >= minimo:
            return montagem
    return _tentar(dados, 1, com_locais=False, tem_logo=tem_logo)


def _tentar(dados: DadosDanfeA4, limite: int, *, com_locais: bool, tem_logo: bool) -> _Montagem:
    ajuste = Ajuste(ESTILO, limite)
    topo = _montar_topo(dados, ajuste, tem_logo=tem_logo)
    quadros = [_quadro_destinatario(dados, ajuste)]
    for titulo, local in (
        ("INFORMAÇÕES DO LOCAL DE RETIRADA", dados.retirada),
        ("INFORMAÇÕES DO LOCAL DE ENTREGA", dados.entrega),
    ):
        if local and com_locais:
            quadros.append(_quadro_local(titulo, local, ajuste))
        elif local:
            ajuste.sobras.append(f"{titulo}: {_local_em_texto(local)}")
    quadros += [_quadro_fatura(dados, ajuste), _quadro_imposto(dados, ajuste)]
    if dados.totais_rtc:
        quadros.append(_quadro_rtc(dados, ajuste))
    quadros.append(_quadro_transporte(dados, ajuste))
    issqn = _quadro_issqn(dados, ajuste)
    texto = "\n".join([dados.informacoes_adicionais, *ajuste.sobras])
    return _Montagem(
        topo=topo,
        quadros=quadros,
        issqn=issqn,
        complementares=quebrar(
            texto, NORMAL, CORPO_COMPLEMENTAR, (LARGURA_COMPLEMENTAR - 2 * RECUO) * mm
        ),
        alto_dos_produtos=(
            MARGEM
            + ALTURA_CANHOTO
            + PICOTE
            + _altura_do_topo(topo)
            + sum(altura_do_quadro(ESTILO, quadro) for quadro in quadros)
            + ALTURA_TITULO
        ),
        fundo=FIM - (altura_do_quadro(ESTILO, issqn) if issqn else 0),
    )


def _local_em_texto(local: Local) -> str:
    partes = (
        ("", local.nome),
        ("CNPJ/CPF ", local.documento),
        ("IE ", local.ie),
        ("", local.endereco),
        ("", local.bairro),
        ("CEP ", local.cep),
        ("", "/".join(filter(None, (local.municipio, local.uf)))),
        ("fone ", local.telefone),
    )
    return ", ".join(f"{nome}{valor}" for nome, valor in partes if valor)


# --- Produtos -------------------------------------------------------------------------------------------------

#: Colunas do Anexo III.02, na ordem dele: rótulo (uma ou duas linhas), campo, alinhamento e largura máxima.
COLUNAS: tuple[tuple[tuple[str, ...], str, str, float], ...] = (
    (("CÓDIGO", "PRODUTO"), "codigo", "e", 22),
    (("DESCRIÇÃO DO PRODUTO / SERVIÇO",), "descricao", "e", LARGURA),
    (("NCM/SH",), "ncm", "c", 16),
    (("CST",), "cst", "c", 12),
    (("CFOP",), "cfop", "c", 12),
    (("UNID.",), "unidade", "c", 12),
    (("QUANT.",), "quantidade", "d", 34),
    (("VALOR", "UNITÁRIO"), "valor_unitario", "d", 34),
    (("VALOR", "TOTAL"), "valor_total", "d", 34),
    (("B. CÁLC.", "ICMS"), "base_icms", "d", 34),
    (("VALOR", "ICMS"), "valor_icms", "d", 34),
    (("VALOR", "IPI"), "valor_ipi", "d", 34),
    (("ALÍQ.", "ICMS"), "aliquota_icms", "d", 14),
    (("ALÍQ.", "IPI"), "aliquota_ipi", "d", 14),
)
MINIMO_DESCRICAO = 48.0
RECUO_ITEM = 0.8


@dataclass(slots=True)
class _Colunas:
    corpo: float
    larguras: list[float]
    rotulos: list[tuple[str, ...]]


def _colunas(itens: list[ItemNfe]) -> _Colunas:
    """Larguras iguais em toda a nota: cada coluna com o que o maior valor dela pede, e o resto para a descrição.

    Com valores longos demais, a letra vai ao mínimo do item 3.7.7; se ainda não couber, as colunas mais largas cedem e o
    valor continua na linha de baixo.
    """
    rotulos = [
        ("CSOSN",) if campo == "cst" and any(len(i.cst) > 3 for i in itens) else rotulo
        for rotulo, campo, _, _ in COLUNAS
    ]
    for corpo in (CORPO_ITEM, CORPO_ITEM_MINIMO):
        larguras = []
        for rotulo, (_, campo, _, teto) in zip(rotulos, COLUNAS, strict=True):
            cabecalho = max(stringWidth(parte, NEGRITO, CORPO_COLUNA) for parte in rotulo)
            maior = max(
                (stringWidth(valor, NORMAL, corpo) for valor in {getattr(i, campo) for i in itens}),
                default=0,
            )
            pedida = max(cabecalho, min(maior, teto * mm)) / mm + 2 * RECUO_ITEM + 0.1
            larguras.append(0.0 if campo == "descricao" else pedida)
        livre = LARGURA - sum(larguras)
        if livre >= MINIMO_DESCRICAO:
            break
    while livre < MINIMO_DESCRICAO:
        larguras[larguras.index(max(larguras))] -= 0.5
        livre = LARGURA - sum(larguras)
    larguras[1] = livre
    return _Colunas(corpo, larguras, rotulos)


def _linhas_do_item(item: ItemNfe, colunas: _Colunas) -> list[list[str]]:
    """O item em linhas da tabela: uma lista com o texto de cada coluna. `infAdProd` vem abaixo da descrição (3.1.7)."""
    celulas = []
    for largura, (_, campo, _, _) in zip(colunas.larguras, COLUNAS, strict=True):
        textos = [getattr(item, campo)]
        if campo == "descricao":
            textos += [item.tributavel, item.informacoes_adicionais]
        celulas.append(
            [
                linha
                for texto in textos
                for linha in quebrar(texto, NORMAL, colunas.corpo, (largura - 2 * RECUO_ITEM) * mm)
            ]
        )
    total = max(1, *map(len, celulas))
    return [
        [celula[indice] if indice < len(celula) else "" for celula in celulas]
        for indice in range(total)
    ]


@dataclass(slots=True)
class _Pagina:
    """Uma folha: os pedaços de item que ela leva, o fim dos produtos e as linhas de dados adicionais."""

    alto: float
    fim_dos_produtos: float = 0.0
    pedacos: list[list[list[str]]] = field(default_factory=list)
    complementares: list[str] = field(default_factory=list)
    adicionais: float = 0.0


def _altura_do_pedaco(linhas: int) -> float:
    return linhas * PASSO_ITEM + FOLGA_ITEM


def _altura_do_texto(linhas: int) -> float:
    return 4.6 + linhas * PASSO_COMPLEMENTAR


def _cabem(altura: float) -> int:
    return int((altura - 4.6 + 1e-6) / PASSO_COMPLEMENTAR)


def _repartir(
    montagem: _Montagem, itens: list[list[list[str]]], alto_seguinte: float
) -> list[_Pagina]:
    """Distribui itens e informações complementares pelas folhas."""
    texto = list(montagem.complementares)
    livre = montagem.fundo - montagem.alto_dos_produtos - ALTURA_TITULO
    pedida = sum(_altura_do_pedaco(len(item)) for item in itens) + CABECALHO_ITENS
    minimo = min(ALTURA_ADICIONAIS, livre - MINIMO_PRODUTOS)
    adicionais = max(minimo, min(_altura_do_texto(len(texto)), livre - pedida))
    pagina = _Pagina(montagem.alto_dos_produtos, montagem.fundo - ALTURA_TITULO - adicionais)
    pagina.adicionais = adicionais
    cabem = _cabem(adicionais)
    pagina.complementares, texto = texto[:cabem], texto[cabem:]
    paginas = [pagina]

    y = pagina.alto + CABECALHO_ITENS
    for item in itens:
        resto = item
        while resto:
            livre = pagina.fim_dos_produtos - y
            cabem = min(len(resto), int((livre - FOLGA_ITEM + 1e-6) / PASSO_ITEM))
            inteiro = cabem == len(resto)
            if cabem < 1 or (not inteiro and len(resto) <= LINHAS_JUNTAS and pagina.pedacos):
                pagina = _Pagina(alto_seguinte, FIM)
                paginas.append(pagina)
                y = pagina.alto + CABECALHO_ITENS
                continue
            pagina.pedacos.append(resto[:cabem])
            resto = resto[cabem:]
            y += _altura_do_pedaco(cabem)

    while texto:
        # O texto que sobrou entra abaixo dos últimos produtos; sem lugar para ele, em folha própria.
        livre = FIM - ALTURA_TITULO - y
        if len(paginas) == 1 or livre < _altura_do_texto(min(len(texto), 5)):
            pagina = _Pagina(alto_seguinte)
            paginas.append(pagina)
            livre = FIM - alto_seguinte
        cabem = min(len(texto), _cabem(livre))
        pagina.complementares, texto = texto[:cabem], texto[cabem:]
        pagina.adicionais = _altura_do_texto(cabem) if pagina.pedacos else FIM - alto_seguinte
        if pagina.pedacos:
            pagina.fim_dos_produtos = FIM - ALTURA_TITULO - pagina.adicionais
        y = FIM
    return paginas


def _desenhar_produtos(f: Folha, pagina: _Pagina, colunas: _Colunas) -> None:
    alto, fim = pagina.alto, pagina.fim_dos_produtos
    pdf = f.pdf
    f.titulo(alto - ALTURA_TITULO, "DADOS DOS PRODUTOS / SERVIÇOS")
    f.caixa(MARGEM, alto, LARGURA, fim - alto)
    pdf.line(
        MARGEM * mm,
        f.y(alto + CABECALHO_ITENS),
        (MARGEM + LARGURA) * mm,
        f.y(alto + CABECALHO_ITENS),
    )
    x = MARGEM
    ancoras = []
    for largura, rotulo, (_, _, alinhar, _) in zip(
        colunas.larguras, colunas.rotulos, COLUNAS, strict=True
    ):
        base = alto + (3.6 if len(rotulo) == 1 else 2.5)
        for indice, parte in enumerate(rotulo):
            f.texto(
                x + largura / 2,
                base + indice * 2.3,
                parte,
                fonte=NEGRITO,
                corpo=CORPO_COLUNA,
                alinhar="c",
            )
        ancoras.append(
            {"e": x + RECUO_ITEM, "c": x + largura / 2, "d": x + largura - RECUO_ITEM}[alinhar]
        )
        x += largura
        if x < MARGEM + LARGURA - 0.01:
            pdf.line(x * mm, f.y(alto), x * mm, f.y(fim))
    y = alto + CABECALHO_ITENS
    for indice, pedaco in enumerate(pagina.pedacos):
        if indice:
            # Destaque divisório entre os itens (item 3.1.7).
            pdf.setDash(0.6, 1.2)
            pdf.line(MARGEM * mm, f.y(y), (MARGEM + LARGURA) * mm, f.y(y))
            pdf.setDash()
        for linha, celulas in enumerate(pedaco):
            base = y + 2.6 + linha * PASSO_ITEM
            for ancora, celula, (_, _, alinhar, _) in zip(ancoras, celulas, COLUNAS, strict=True):
                if celula:
                    f.texto(ancora, base, celula, corpo=colunas.corpo, alinhar=alinhar)
        y += _altura_do_pedaco(len(pedaco))


def _desenhar_adicionais(f: Folha, pagina: _Pagina, *, primeira: bool) -> None:
    alto = FIM - pagina.adicionais
    f.titulo(
        alto - ALTURA_TITULO, "DADOS ADICIONAIS" if primeira else "DADOS ADICIONAIS (continuação)"
    )
    f.caixa(MARGEM, alto, LARGURA_COMPLEMENTAR, pagina.adicionais)
    f.texto(MARGEM + RECUO, alto + BASE_ROTULO, "INFORMAÇÕES COMPLEMENTARES", corpo=CORPO_ROTULO)
    for indice, linha in enumerate(pagina.complementares):
        f.texto(
            MARGEM + RECUO,
            alto + 5.8 + indice * PASSO_COMPLEMENTAR,
            linha,
            corpo=CORPO_COMPLEMENTAR,
        )
    x = MARGEM + LARGURA_COMPLEMENTAR
    # Em branco: é do Fisco (item 3.1.9).
    f.caixa(x, alto, LARGURA - LARGURA_COMPLEMENTAR, pagina.adicionais)
    f.texto(x + RECUO, alto + BASE_ROTULO, "RESERVADO AO FISCO", corpo=CORPO_ROTULO)


def gerar_danfe_a4(dados: DadosDanfeA4) -> bytes:
    """O DANFE A4 retrato em PDF, com quantas folhas forem necessárias."""
    montagem = _montar(dados, tem_logo=logo_atual() is not None)
    topo = montagem.topo
    colunas = _colunas(dados.itens)
    paginas = _repartir(
        montagem,
        [_linhas_do_item(item, colunas) for item in dados.itens],
        MARGEM + _altura_do_topo(topo) + ALTURA_TITULO,
    )
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=A4)
    pdf.setTitle(f"DANFE {dados.chave}")
    f = Folha(pdf, ESTILO)
    for numero, pagina in enumerate(paginas, start=1):
        primeira = numero == 1
        pdf.setLineWidth(0.6)
        pdf.setStrokeColor(colors.black)
        pdf.setFillColor(colors.black)
        y = _desenhar_canhoto(f, dados, topo) if primeira else MARGEM
        y = _desenhar_topo(f, topo, dados, y, numero, len(paginas))
        if primeira:
            for quadro in montagem.quadros:
                y = f.quadro(y, quadro)
        if primeira or pagina.pedacos:
            _desenhar_produtos(f, pagina, colunas)
        if primeira and montagem.issqn:
            f.quadro(pagina.fim_dos_produtos, montagem.issqn)
        if primeira or pagina.complementares:
            _desenhar_adicionais(f, pagina, primeira=primeira)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


__all__ = ["COLUNAS", "TEXTO_AUTENTICIDADE", "TEXTO_AUTENTICIDADE_EPEC", "gerar_danfe_a4"]
