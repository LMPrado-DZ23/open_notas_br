"""Desenho do DACTE no modelo do MOC CT-e 4.00, Anexo II (figuras 5.1 e 5.2), A4 retrato.

A primeira folha traz o canhoto e o cabeçalho; as seguintes repetem o cabeçalho (figura 5.2). Os quadros saem na ordem
da figura. O que o XML traz e a figura não tem (partilha do ICMS, IBS e CBS, contingência) sai em quadro próprio, e cada
modal tem o seu quadro de informações específicas. Nenhum fundo é preenchido, para não cortar a marca d'água.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, cast

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.comum import (
    ALTURA_CODIGO_TRANSPORTE,
    VERMELHO,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    desenhar_qr,
    linhas_contingencia,
    protocolo_com_data,
    qr_para_imagem,
    titulo_contingencia_cte,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import decimal_do_xml, para_repetir, quebrar
from app.danfe.mdfe_modais import numero_do_xml
from app.danfe.quadros import Ajuste, Campo, Estilo, Fila, Folha

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.danfe.cte import DadosDacte
    from app.danfe.cteos import DadosDacteOS
    from app.danfe.ctesimp import DadosDacteSimp

    #: O DACTE e o DACTE OS dividem o canhoto, o cabeçalho e os quadros de valores e de imposto.
    type Dados = DadosDacte | DadosDacteOS | DadosDacteSimp

LARGURA_DA_FOLHA = A4[0] / mm
ESTILO = Estilo(
    altura_da_folha=A4[1] / mm,
    margem=5.0,
    normal="Helvetica",
    negrito="Helvetica-Bold",
    corpo_titulo=7.0,
    corpo_rotulo=5.5,
    corpo_valor=7.5,
    altura_titulo=3.8,
    altura_campo=6.8,
    altura_sem_rotulo=4.6,
    base_titulo=2.8,
    base_rotulo=2.1,
    base_valor=5.5,
    base_sem_rotulo=3.3,
    passo_valor=3.0,
)
UTIL = LARGURA_DA_FOLHA - 2 * ESTILO.margem
FIM = ESTILO.altura_da_folha - ESTILO.margem
#: O símbolo, sem a margem clara; o Anexo II, item 2.19.1, pede 22 mm de conteúdo e 3 mm de margem.
LADO_QR = 22.0
CONSULTA = "Consulta em http://www.cte.fazenda.gov.br/portal"
DECLARACAO = (
    "DECLARO QUE RECEBI OS VOLUMES DESTE CONHECIMENTO EM PERFEITO ESTADO PELO QUE DOU POR CUMPRIDO "
    "O PRESENTE CONTRATO DE TRANSPORTE"
)
PARTES = (
    ("rem", "REMETENTE", "dest", "DESTINATÁRIO"),
    ("exped", "EXPEDIDOR", "receb", "RECEBEDOR"),
)
#: `cUnid` de peso e o fator para quilograma (Anexo II, cap. 3: 1 para KG, 1000 para TON).
PESO = {"01": 1, "02": 1000}
#: Colunas do quadro "QTD CARGA" da figura: (rótulo, `cUnid` que ela aceita, como o `tpMed` é reconhecido).
COLUNAS_DA_CARGA = (
    ("PESO BRUTO (KG)", PESO, lambda tipo: "BRUTO" in tipo and "AFERID" not in tipo),
    ("PESO BASE CÁLCULO (KG)", PESO, lambda tipo: "BASE" in tipo),
    ("PESO AFERIDO (KG)", PESO, lambda tipo: "AFERID" in tipo),
    ("CUBAGEM (M³)", ("00",), lambda tipo: True),
    ("QUANTIDADE DE VOLUMES (UNID)", ("03",), lambda tipo: True),
)
UNIDADES = {"00": "M3", "01": "KG", "02": "TON", "03": "UNIDADE", "04": "LITROS", "05": "MMBTU"}

#: Título do quadro (vazio sem título) e as linhas de campos dele.
Bloco = tuple[str, list[Fila]]


@dataclass(frozen=True)
class Cabecalho:
    """O que muda no cabeçalho de um modelo para o outro."""

    titulo: str
    subtitulo: tuple[str, str]
    endereco: str
    natureza: str
    suframa: str = ""
    #: "SIM" ou "NÃO" marcado; vazio no modelo que não tem o indicador.
    globalizado: str = ""
    #: Começo do título dos quadros que não se partem entre duas folhas, salvo se maiores que uma.
    quadro_inteiro: str = ""


def _na_coluna(quantidade: str, fator: int) -> str:
    numero = decimal_do_xml(quantidade)
    return quantidade if numero is None else numero_do_xml(f"{numero * fator:f}")


class Montagem:
    """Os quadros do corpo, já com os valores quebrados na largura de cada campo."""

    def __init__(self, dados: Dados) -> None:
        self.dados = dados
        self.ajuste = Ajuste(ESTILO, 3)
        self.blocos: list[Bloco] = []

    def fila(self, quadro: str, *campos: tuple[str, str, float]) -> Fila:
        return self.ajuste.fila(quadro, [Campo(*campo) for campo in campos])

    def modal(self, titulo: str, itens: list[tuple[str, str]]) -> None:
        """Quatro campos por linha, como nas figuras; o rótulo ou valor comprido ocupa dois lugares. A ordem fica."""
        quarto = UTIL / 4
        linhas: list[list[tuple[str, str, float]]] = [[]]
        for rotulo, valor in itens:
            largura = quarto if len(rotulo) <= 38 and len(valor) <= 30 else 2 * quarto
            if sum(campo[2] for campo in linhas[-1]) + largura > UTIL:
                linhas.append([])
            linhas[-1].append((rotulo, valor, largura))
        for linha in linhas:
            sobra = UTIL - sum(campo[2] for campo in linha)
            linha += [("", "", quarto)] * round(sobra / quarto)
        self.blocos.append((titulo, [self.fila(titulo, *linha) for linha in linhas]))

    def grade(self, titulo: str, itens: list[tuple[str, str]], colunas: int) -> None:
        """Pares (rótulo, valor) em `colunas` campos por linha."""
        largura = UTIL / colunas
        filas = []
        for inicio in range(0, len(itens), colunas):
            linha = [(r, v, largura) for r, v in itens[inicio : inicio + colunas]]
            linha += [("", "", largura)] * (colunas - len(linha))
            filas.append(self.fila(titulo, *linha))
        if filas:
            self.blocos.append((titulo, filas))

    def texto_corrido(self, titulo: str, textos: list[str]) -> None:
        linhas = [
            linha
            for texto in textos
            for linha in quebrar(texto, ESTILO.normal, ESTILO.corpo_valor, (UTIL - 2) * mm)
        ]
        filas = []
        for inicio in range(0, max(len(linhas), 1), 6):
            parte = linhas[inicio : inicio + 6] or [""]
            altura = ESTILO.altura_sem_rotulo + (max(len(parte), 3) - 1) * ESTILO.passo_valor
            filas.append(([Campo("", "", UTIL, linhas=parte)], altura))
        self.blocos.append((titulo, filas))

    # ------------------------------------------------------------------ quadros

    def pessoas(self) -> None:
        d = cast("DadosDacte", self.dados)
        meia = UTIL / 2
        lugares = [
            ("INÍCIO DA PRESTAÇÃO", d.origem, meia),
            ("TÉRMINO DA PRESTAÇÃO", d.destino, meia),
        ]
        self.blocos.append(("", [self.fila("PRESTAÇÃO", *lugares)]))
        for esquerda, nome_e, direita, nome_d in PARTES:
            a, b = d.partes.get(esquerda, {}), d.partes.get(direita, {})
            filas = []
            for campos in (
                ((nome_e, "nome", meia), (nome_d, "nome", meia)),
                (("ENDEREÇO", "endereco", meia), ("ENDEREÇO", "endereco", meia)),
                (("MUNICÍPIO", "municipio", 75), ("CEP", "cep", 25)) * 2,
                (("CNPJ/CPF", "documento", 55), ("IE", "ie", 45)) * 2,
                (("UF", "uf", 10), ("PAÍS", "pais", 55), ("FONE", "fone", 35)) * 2,
            ):
                metade = len(campos) // 2
                linha = [
                    (rotulo, (a if indice < metade else b).get(chave, ""), largura)
                    for indice, (rotulo, chave, largura) in enumerate(campos)
                ]
                filas.append(self.fila(f"{nome_e} E {nome_d}", *linha))
            self.blocos.append(("", filas))
        t = d.partes.get("toma", {})
        self.blocos.append(
            (
                "",
                [
                    self.fila(
                        "TOMADOR",
                        ("TOMADOR DO SERVIÇO", t.get("nome", ""), 115),
                        ("MUNICÍPIO", t.get("municipio", ""), 60),
                        ("CEP", t.get("cep", ""), 25),
                    ),
                    self.fila(
                        "TOMADOR",
                        ("ENDEREÇO", t.get("endereco", ""), 150),
                        ("UF", t.get("uf", ""), 10),
                        ("PAÍS", t.get("pais", ""), 40),
                    ),
                    self.fila(
                        "TOMADOR",
                        ("CNPJ/CPF", t.get("documento", ""), 50),
                        ("IE", t.get("ie", ""), 45),
                        ("FONE", t.get("fone", ""), 40),
                        ("INDICADOR DE IE DO TOMADOR", d.indicador_ie_tomador, 65),
                    ),
                ],
            )
        )

    def carga(self) -> None:
        d = cast("DadosDacte", self.dados)
        colunas = [""] * len(COLUNAS_DA_CARGA)
        sobra = []
        for tipo, quantidade, unidade in d.medidas:
            for indice, (_, unidades, serve) in enumerate(COLUNAS_DA_CARGA):
                if not colunas[indice] and unidade in unidades and serve(tipo.upper()):
                    colunas[indice] = _na_coluna(quantidade, PESO.get(unidade, 1))
                    break
            else:
                medida = f"{numero_do_xml(quantidade)} {UNIDADES.get(unidade, unidade)}"
                sobra.append(f"{tipo}: {medida}")
        filas = [
            self.fila(
                "CARGA",
                ("PRODUTO PREDOMINANTE", d.produto_predominante, 80),
                ("OUTRAS CARACTERÍSTICAS DA CARGA", d.outras_caracteristicas, 80),
                ("VALOR TOTAL DA CARGA", d.valor_carga, 40),
            ),
            self.fila(
                "QTD CARGA",
                *(
                    (rotulo, valor, 40)
                    for (rotulo, _, _), valor in zip(COLUNAS_DA_CARGA, colunas, strict=True)
                ),
            ),
        ]
        if sobra or d.valor_carga_averbacao:
            filas.append(
                self.fila(
                    "CARGA",
                    ("OUTRAS QUANTIDADES", "; ".join(sobra), 160),
                    ("VALOR PARA AVERBAÇÃO", d.valor_carga_averbacao, 40),
                )
            )
        self.blocos.append(("", filas))

    def componentes(self) -> None:
        d = cast("DadosDacte | DadosDacteOS", self.dados)
        itens = d.componentes
        totais = [
            ("VALOR TOTAL DA PRESTAÇÃO DO SERVIÇO", d.valor_servico),
            ("VALOR A RECEBER", d.valor_receber),
        ]
        filas = []
        for numero in range(max((len(itens) + 2) // 3, len(totais))):
            linha: list[tuple[str, str, float]] = []
            for item in range(numero * 3, numero * 3 + 3):
                nome, valor = itens[item] if item < len(itens) else ("", "")
                linha.append(("NOME" if numero == 0 else "", nome, 33))
                linha.append(("VALOR" if numero == 0 else "", valor, 18))
            rotulo, total = totais[numero] if numero < len(totais) else ("", "")
            linha.append((rotulo, total, UTIL - 3 * 51))
            filas.append(self.fila("COMPONENTES", *linha))
        self.blocos.append(("COMPONENTES DO VALOR DA PRESTAÇÃO DE SERVIÇO", filas))

    def imposto(self) -> None:
        d = self.dados
        filas = [
            self.fila(
                "IMPOSTO",
                ("CLASSIFICAÇÃO TRIBUTÁRIA DO SERVIÇO (CST)", d.cst_icms, 80),
                ("BASE DE CÁLCULO", d.base_icms, 34),
                ("ALÍQUOTA DO ICMS", numero_do_xml(d.aliquota_icms), 26),
                ("VALOR DO ICMS", d.valor_icms, 34),
                ("% RED. BC. CALC.", numero_do_xml(d.reducao_bc_icms), 26),
            )
        ]
        if d.desoneracao_icms or d.valor_total_tributos:
            filas.append(
                self.fila(
                    "IMPOSTO",
                    ("ICMS DESONERADO", d.desoneracao_icms, 100),
                    ("VALOR TOTAL DOS TRIBUTOS", d.valor_total_tributos, 100),
                )
            )
        self.blocos.append(("INFORMAÇÕES RELATIVAS AO IMPOSTO", filas))
        self.grade("PARTILHA DO ICMS COM A UF DE TÉRMINO", d.partilha_icms, 4)
        if d.ibs_cbs:
            total = ("VALOR TOTAL DO DOCUMENTO", d.valor_total_dfe)
            self.grade("IBS E CBS", [*d.ibs_cbs, total], 4)

    def documentos(self) -> None:
        d = cast("DadosDacte", self.dados)
        remetente = d.partes.get("rem", {}).get("documento", "")
        itens: list[tuple[str, str]] = [("NF-e", chave_em_blocos(c)) for c in d.chaves_nfe]
        itens += [
            ("NF", f"{remetente} série {serie} nº {numero}") for serie, numero in d.notas_em_papel
        ]
        itens += [("OUTROS", descricao) for descricao in d.outros_documentos]
        itens += [("DC-e", chave_em_blocos(c)) for c in d.chaves_dce]
        itens += [("ANTERIOR", descricao) for descricao in d.documentos_anteriores]
        itens += [("MULTIMODAL", chave_em_blocos(c)) for c in d.chaves_multimodal]
        itens = itens or [("", "")]
        filas = []
        for inicio in range(0, len(itens), 2):
            par = [*itens[inicio : inicio + 2], ("", "")][:2]
            linha: list[tuple[str, str, float]] = []
            for tipo, documento in par:
                primeiro = inicio == 0
                linha.append(("TP DOC." if primeiro else "", tipo, 21))
                rotulo = "CNPJ/CPF EMITENTE E SÉRIE/Nº DOCUMENTO, OU CHAVE" if primeiro else ""
                linha.append((rotulo, documento, 79))
            campos, altura = self.fila("DOCUMENTOS ORIGINÁRIOS", *linha)
            if not primeiro:
                altura -= ESTILO.altura_campo - ESTILO.altura_sem_rotulo
            filas.append((campos, altura))
        self.blocos.append(("DOCUMENTOS ORIGINÁRIOS", filas))

    def fim(self) -> None:
        d = cast("DadosDacte", self.dados)
        self.blocos.append(
            (
                "PREVISÃO DO FLUXO DA CARGA - SIGLA OU CÓDIGO INT. DA FILIAL/PORTO/ESTAÇÃO/AEROPORTO",
                [
                    self.fila(
                        "FLUXO",
                        ("DE ORIGEM", d.fluxo_origem, 66),
                        ("DE PASSAGEM", ", ".join(d.fluxo_passagens), 68),
                        ("DE DESTINO", d.fluxo_destino, 66),
                    )
                ],
            )
        )
        uso = self.fila(
            "",
            ("USO EXCLUSIVO DO EMISSOR DO CT-E", "; ".join(d.observacoes_contribuinte), 140),
            ("RESERVADO AO FISCO", "; ".join(d.observacoes_fisco), 60),
        )
        observacoes = [
            d.observacoes,
            f"INFORMAÇÕES AO FISCO {d.informacoes_fisco}" if d.informacoes_fisco else "",
        ]
        if d.inf_globalizado:
            observacoes.append(f"CT-e GLOBALIZADO: {d.inf_globalizado}")
        especificas = [("RNTRC DA EMPRESA", d.rntrc)] if d.rntrc or not d.modal_detalhes else []
        especificas += d.modal_detalhes
        titulo = d.modal_titulo or "INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO"
        self.modal(titulo, especificas)
        modal = self.blocos.pop()
        # As sobras de todos os quadros vão inteiras para as observações: nada é cortado em silêncio.
        observacoes += self.ajuste.sobras
        self.texto_corrido("OBSERVAÇÕES GERAIS", list(filter(None, observacoes)))
        self.blocos.append(modal)
        self.blocos.append(("", [(uso[0], max(uso[1], 16.0))]))


class _Dacte:
    def __init__(
        self, pdf: canvas.Canvas, dados: Dados, cabecalho: Cabecalho, total: int, qr_code: str
    ) -> None:
        self.pdf = pdf
        self.dados = dados
        self.modelo = cabecalho
        #: O conteúdo inteiro do XML: cortado para repetir, ele seria outro QR Code.
        self.qr_code = qr_code
        self.total = total
        self.folha = Folha(pdf, ESTILO)
        self.paginas = 1
        canhoto = self._canhoto()
        self.y = self._cabecalho(canhoto)
        #: O que cabe numa folha de continuação, que não tem canhoto.
        self.corpo_livre = FIM - ESTILO.margem - (self.y - canhoto)

    def _canhoto(self) -> float:
        d, f, x = self.dados, self.folha, ESTILO.margem
        y = x = ESTILO.margem
        f.caixa(x, y, UTIL, 4.5)
        f.texto(x + UTIL / 2, y + 3.1, DECLARACAO, corpo=6, fonte=ESTILO.negrito, alinhar="c")
        for rotulo, dx, dy, largura, altura in (
            ("NOME", 0, 4.5, 60, 7),
            ("RG", 0, 11.5, 60, 7),
            ("ASSINATURA/CARIMBO", 60, 4.5, 55, 14),
            ("TÉRMINO DA PRESTAÇÃO - DATA/HORA", 115, 4.5, 45, 7),
            ("INÍCIO DA PRESTAÇÃO - DATA/HORA", 115, 11.5, 45, 7),
            ("CT-E Nº DOCUMENTO", 160, 4.5, 40, 7),
            ("SÉRIE", 160, 11.5, 40, 7),
        ):
            f.caixa(x + dx, y + dy, largura, altura)
            f.texto(x + dx + 1, y + dy + 2.2, rotulo, corpo=5.5)
        f.texto(x + 161, y + 9.9, d.numero, fonte=ESTILO.negrito)
        f.texto(x + 161, y + 16.9, d.serie, fonte=ESTILO.negrito)
        self.pdf.setDash(3, 2)
        self.pdf.line(x * mm, f.y(y + 20.5), (x + UTIL) * mm, f.y(y + 20.5))
        self.pdf.setDash()
        return y + 22.0

    def _rotulado(self, x, y, largura, altura, rotulo, valor, *, corpo: float = 7.5) -> None:
        f = self.folha
        f.caixa(x, y, largura, altura)
        f.texto(x + 1, y + 2.1, rotulo, corpo=5.5)
        linhas = quebrar(valor, ESTILO.negrito, corpo, (largura - 2) * mm)
        cabem = max(1, int((altura - 2.6) / 3.0))
        for indice, linha in enumerate(linhas[:cabem]):
            f.texto(x + 1, y + 5.3 + indice * 3.0, linha, fonte=ESTILO.negrito, corpo=corpo)

    def _cabecalho(self, topo: float) -> float:
        d, f, x = self.dados, self.folha, ESTILO.margem
        # Emitente.
        f.caixa(x, topo, 70, 30)
        f.texto(x + 1, topo + 2.4, "IDENTIFICAÇÃO DO EMITENTE", corpo=5.5)
        linhas = quebrar(d.emitente_nome, ESTILO.negrito, 8.5, 68 * mm)[:3]
        antes = [f"CNPJ/CPF {d.emitente_documento}  IE {d.emitente_ie}"]
        depois = [
            f"{d.emitente_municipio_uf}  CEP {d.emitente_cep}".strip(),
            f"TELEFONE {d.emitente_telefone}" if d.emitente_telefone else "",
        ]
        y = topo + 6.0
        for linha in linhas:
            f.texto(x + 1, y, linha, fonte=ESTILO.negrito, corpo=8.5)
            y += 3.6
        # O endereço no tamanho máximo do XSD só cabe em corpo menor: nenhuma linha fica de fora.
        for corpo, passo in ((6.8, 2.8), (6.0, 2.4), (5.0, 2.0), (4.4, 1.7)):
            inicio, endereco, fim = (
                [
                    linha
                    for texto in filter(None, grupo)
                    for linha in quebrar(texto, ESTILO.normal, corpo, 68 * mm)
                ]
                for grupo in (antes, [self.modelo.endereco], depois)
            )
            cabem = int((topo + 29 - y) / passo) + 1
            if len(inicio) + len(endereco) + len(fim) <= cabem:
                break
        # Maior que o XSD permite: quem encurta é o endereço, nunca o CNPJ, o município, o CEP ou o telefone.
        fim = fim[: max(cabem - len(inicio), 0)]
        endereco = endereco[: max(cabem - len(inicio) - len(fim), 0)]
        for linha in (*inicio, *endereco, *fim)[:cabem]:
            f.texto(x + 1, y, linha, corpo=corpo)
            y += passo
        # Título, modal, folha e identificação.
        f.caixa(x + 70, topo, 55, 10)
        f.texto(
            x + 97.5, topo + 3.5, self.modelo.titulo, fonte=ESTILO.negrito, corpo=10, alinhar="c"
        )
        for indice, linha in enumerate(self.modelo.subtitulo):
            f.texto(x + 97.5, topo + 6.4 + indice * 2.7, linha, corpo=6.5, alinhar="c")
        self._rotulado(x + 125, topo, 27, 10, "MODAL", d.modal.split("-", 1)[-1].upper(), corpo=9)
        self._rotulado(x + 152, topo, 14, 10, "FL", f"{self.paginas}/{self.total}", corpo=9)
        identificacao = (
            ("MODELO", d.modelo, 10),
            ("SÉRIE", d.serie, 8),
            ("NÚMERO", d.numero, 18),
            ("DATA E HORA DE EMISSÃO", d.emissao, 28),
            ("INSC. SUFRAMA DESTINATÁRIO", self.modelo.suframa, 32),
        )
        dx = x + 70
        for rotulo, valor, largura in identificacao:
            self._rotulado(dx, topo + 10, largura, 8, rotulo, valor)
            dx += largura
        # QR Code à direita, sem moldura (figuras 5.1 e 6.1) e acima da marca d'água: o fundo branco cortaria ambas.
        imagem = qr_para_imagem(self.qr_code)
        if imagem is not None:
            desenhar_qr(self.pdf, imagem, (x + 172) * mm, f.y(topo + 24), LADO_QR * mm)
        # Código de barras, chave, consulta e protocolo.
        f.caixa(x + 70, topo + 18, 96, 17)
        if d.chave:
            desenhar_codigo_da_chave(
                self.pdf,
                d.chave,
                (x + 70) * mm,
                f.y(topo + 19),
                ALTURA_CODIGO_TRANSPORTE,
                largura_maxima=96 * mm,
                centralizar=True,
            )
        self._rotulado(x + 70, topo + 35, 96, 9, "Chave de acesso", chave_em_blocos(d.chave))
        f.caixa(x + 70, topo + 44, 130, 4.5)
        f.texto(x + 135, topo + 47.2, CONSULTA, fonte=ESTILO.negrito, corpo=7, alinhar="c")
        protocolo = protocolo_com_data(d.protocolo, d.data_autorizacao)
        self._rotulado(x + 70, topo + 48.5, 130, 7.5, "Protocolo de Autorização de Uso", protocolo)
        # Tipos, globalizado e CFOP.
        # Sem o indicador (CT-e OS e Simplificado) os tipos vão até o CFOP, como na figura 6.1: nada fica sem quadro.
        tipos = 9 if self.modelo.globalizado else 17
        self._rotulado(x, topo + 30, 35, tipos, "TIPO DO CT-e", d.tipo_cte, corpo=6.5)
        self._rotulado(x + 35, topo + 30, 35, tipos, "TIPO DO SERVIÇO", d.tipo_servico, corpo=6.5)
        if self.modelo.globalizado:
            marca = self.modelo.globalizado
            self._rotulado(x, topo + 39, 70, 8, "INDICADOR DO CT-E GLOBALIZADO", marca)
        rotulo = "CÓD. FISCAL DE OPERAÇÕES E PRESTAÇÕES - NAT. DA OPERAÇÃO"
        self._rotulado(x, topo + 47, 70, 9, rotulo, self.modelo.natureza)
        y = topo + 57.0
        avisos = avisos_sem_valor_fiscal(
            "cte", d.ambiente, d.protocolo, tipo_emissao=d.tipo_emissao, status=d.status
        )
        if avisos:
            baixo = desenhar_avisos(
                self.pdf,
                avisos,
                x_inicio=x * mm,
                x_fim=(x + UTIL) * mm,
                y=f.y(y + 2.8),
                tamanho_maximo=8,
            )
            y = ESTILO.altura_da_folha - baixo / mm + 0.5
        if d.dh_cont or d.justificativa_contingencia:
            y = self._contingencia(y)
        return y

    def _contingencia(self, y: float) -> float:
        d, f, x = self.dados, self.folha, ESTILO.margem
        self.pdf.setFillColor(VERMELHO)
        f.texto(x, y + 2.8, titulo_contingencia_cte(d.tipo_emissao), fonte=ESTILO.negrito, corpo=7)
        self.pdf.setFillColor(colors.black)
        y += 3.8
        for rotulo, valor in linhas_contingencia(d.dh_cont, d.justificativa_contingencia):
            linhas = quebrar(f"{rotulo}: {valor}", ESTILO.normal, 7, UTIL * mm)[:3]
            for linha in linhas:
                f.texto(x, y + 2.5, linha, corpo=7)
                y += 3.0
        return y + 0.6

    def _nova_pagina(self) -> None:
        self.pdf.showPage()
        self.paginas += 1
        self.pdf.setLineWidth(0.5)
        self.y = self._cabecalho(ESTILO.margem)

    def bloco(self, bloco: Bloco) -> None:
        titulo, filas = bloco
        folga = ESTILO.altura_titulo if titulo else 0.0
        minimo = filas[0][1]
        inteiro = self.modelo.quadro_inteiro
        if inteiro and titulo.startswith(inteiro):
            altura = sum(fila[1] for fila in filas)
            if folga + altura <= self.corpo_livre:
                minimo = altura
        if self.y + folga + minimo > FIM:
            self._nova_pagina()
        self._titulo(titulo)
        for fila in filas:
            if self.y + fila[1] > FIM:
                self._nova_pagina()
                self._titulo(titulo)
            self.y = self.folha.fila(self.y, fila)

    def _titulo(self, titulo: str) -> None:
        if titulo:
            self.y = self.folha.titulo(self.y, titulo)


def _blocos(dados: DadosDacte) -> list[Bloco]:
    montagem = Montagem(dados)
    montagem.pessoas()
    montagem.carga()
    montagem.componentes()
    montagem.imposto()
    montagem.documentos()
    montagem.fim()
    return montagem.blocos


def desenhar(
    titulo: str,
    dados: Dados,
    cabecalho_de: Callable[[Dados], Cabecalho],
    blocos: Callable[[], list[Bloco]],
) -> bytes:
    """O PDF em A4 retrato, com quantas folhas forem necessárias: conta as folhas e desenha de novo com o total."""
    repetidos = para_repetir(dados)

    def passada(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(titulo)
        pdf.setLineWidth(0.5)
        impresso = _Dacte(pdf, repetidos, cabecalho_de(repetidos), total, dados.qr_code)
        for bloco in blocos():
            impresso.bloco(bloco)
        pdf.showPage()
        pdf.save()
        return impresso.paginas

    total = passada(novo_canvas(BytesIO(), pagesize=A4), 1)
    buffer = BytesIO()
    passada(novo_canvas(buffer, pagesize=A4), total)
    return buffer.getvalue()


def gerar_dacte(dados: DadosDacte) -> bytes:
    """Gera o DACTE em PDF."""

    def cabecalho(d: Dados) -> Cabecalho:
        d = cast("DadosDacte", d)
        return Cabecalho(
            titulo="DACTE",
            subtitulo=("Documento Auxiliar do Conhecimento", "de Transporte Eletrônico"),
            endereco=d.emitente_endereco,
            natureza=" - ".join(filter(None, (d.cfop, d.natureza))),
            suframa=d.suframa,
            globalizado="SIM [X] NÃO [ ]" if d.globalizado else "SIM [ ] NÃO [X]",
        )

    return desenhar(f"DACTE {dados.chave}", dados, cabecalho, lambda: _blocos(dados))


__all__ = ["Bloco", "Cabecalho", "Montagem", "desenhar", "gerar_dacte"]
