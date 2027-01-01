"""Desenho do DAMDFE rodoviário no modelo do MOC MDF-e 3.00b, Anexo II (figuras 2.7.1 e 2.7.2), A4 retrato (2.6.1).

A ordem da folha é a do modelo: emitente e QR Code, identificação, totais e código de barras ("Controle do Fisco"),
protocolo e chave, veículo e condutor, vale-pedágio, composição da carga e observações. O que a figura não tem (percurso,
tara, capacidades, valor da carga) sai abaixo dela, como o item 2.1 admite. Nenhum fundo é preenchido, e o QR Code e o
código de barras ficam fora do caminho da marca d'água, que os fundos brancos deles cortariam.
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
    MARGEM_QR,
    TEXTO_MDFE_CONTINGENCIA,
    VERMELHO,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    desenhar_qr,
    mdfe_em_contingencia,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import para_repetir, quebrar
from app.danfe.marca_dagua import CanvasComMarca, em_previa
from app.danfe.mdfe_modais import NOMES, numero_do_xml
from app.danfe.quadros import Estilo, Folha
from app.mdfe.qrcode import url_consulta

if TYPE_CHECKING:
    from app.danfe.mdfe import DadosDamdfe

LARGURA_DA_FOLHA = A4[0] / mm
ESTILO = Estilo(
    altura_da_folha=A4[1] / mm,
    margem=7.0,
    normal="Helvetica",
    negrito="Helvetica-Bold",
    corpo_titulo=9.0,
    corpo_rotulo=6.0,
    corpo_valor=8.0,
)
UTIL = LARGURA_DA_FOLHA - 2 * ESTILO.margem
#: Onde termina o conteúdo: abaixo ficam o rodapé e a margem.
FIM = ESTILO.altura_da_folha - 14.0
PASSO = 3.6
#: Pelo menos 25 mm (item 2.3); maior que isso empurra o código de barras para o caminho da marca d'água.
LADO_QR = 26.0
#: Metade direita do bloco do código de barras e da chave.
COLUNA_DIREITA = ESTILO.margem + 98.0
OBSERVACOES = "Observações"


@dataclass(frozen=True)
class _Coluna:
    titulo: str
    largura: float


class _Damdfe:
    def __init__(self, pdf: canvas.Canvas, dados: DadosDamdfe, total: int) -> None:
        self.pdf = pdf
        self.dados = dados
        self.repetidos = para_repetir(dados)
        self.total = total
        self.folha = Folha(pdf, ESTILO)
        self.paginas = 1
        self.y = self._cabecalho()

    # ------------------------------------------------------------------ páginas
    def _nova_folha(self) -> None:
        self.pdf.showPage()
        self.paginas += 1
        self.y = self._cabecalho()

    def fechar(self) -> int:
        self.pdf.showPage()
        return self.paginas

    def _linhas(self, texto: str, largura: float, corpo: float, fonte: str = "") -> list[str]:
        return quebrar(texto, fonte or ESTILO.normal, corpo, largura * mm)

    def _escrever(
        self, x: float, y: float, linhas: list[str], *, corpo: float = 0.0, fonte: str = ""
    ) -> float:
        for linha in linhas:
            y += PASSO
            self.folha.texto(x, y, linha, corpo=corpo, fonte=fonte)
        return y

    # ------------------------------------------------------------------ cabeçalho
    def _cabecalho(self) -> float:
        f, d, margem = self.folha, self.repetidos, ESTILO.margem
        largura_emitente = UTIL - LADO_QR - 10
        y = margem
        nome = self._linhas(d.emitente_nome, largura_emitente, 11, ESTILO.negrito)[:3]
        y = self._escrever(margem, y, nome, corpo=11, fonte=ESTILO.negrito) + 0.8
        endereco = [
            parte
            for texto in (
                d.emitente_endereco,
                "   ".join(
                    filter(
                        None,
                        [d.emitente_municipio_uf, d.emitente_cep and f"CEP {d.emitente_cep}"],
                    )
                ),
                "   ".join(
                    filter(
                        None,
                        [
                            d.emitente_documento and f"CNPJ/CPF: {d.emitente_documento}",
                            d.emitente_ie and f"IE: {d.emitente_ie}",
                            d.rntrc and f"RNTRC {d.rntrc}",
                        ],
                    )
                ),
            )
            for parte in self._linhas(texto, largura_emitente, 8)[:3]
        ]
        y = self._escrever(margem, y, endereco, corpo=8) + 5
        f.texto(
            margem,
            y,
            "DAMDFE - Documento Auxiliar de Manifesto Eletrônico de Documentos Fiscais",
            corpo=9,
        )
        y += 2
        qr = qr_para_imagem(d.qr_code)
        x_qr = margem + UTIL - LADO_QR - MARGEM_QR / mm
        if qr is not None:
            desenhar_qr(
                self.pdf,
                qr,
                x_qr * mm,
                f.y(margem + MARGEM_QR / mm + LADO_QR),
                LADO_QR * mm,
            )
        y = max(y, margem + LADO_QR + 2 * MARGEM_QR / mm + 1)
        y = self._caixas(
            y,
            (
                ("Modelo", d.modelo, 16),
                ("Série", d.serie, 14),
                ("Número", d.numero, 30),
                ("FL", f"{self.paginas}/{self.total}", 16),
                ("Data e hora de Emissão", d.emissao, 56),
                ("UF Carreg.", d.uf_inicio, 32),
                ("UF Descarreg.", d.uf_fim, 32),
            ),
        )
        y = self._destaque(y)
        avisos = avisos_sem_valor_fiscal(
            "mdfe", d.ambiente, d.protocolo, tipo_emissao=d.tipo_emissao, status=d.status
        )
        if avisos:
            y += 4.5
            desenhar_avisos(
                self.pdf,
                avisos,
                x_inicio=margem * mm,
                x_fim=(margem + UTIL) * mm,
                y=f.y(y),
                entrelinha=4 * mm,
            )
            y += 4 * (len(avisos) - 1) + 1
        y = self._controle(y + 1.5)
        return y + 3

    def _caixas(self, y: float, caixas: tuple[tuple[str, str, float], ...]) -> float:
        f, x = self.folha, ESTILO.margem
        for rotulo, valor, largura in caixas:
            f.caixa(x, y, largura, 8.5)
            f.texto(x + 1, y + 2.6, rotulo, corpo=6)
            f.texto(x + 1, y + 7, valor, corpo=8.5, fonte=ESTILO.negrito)
            x += largura
        return y + 8.5

    def _destaque(self, y: float) -> float:
        """O destaque do modal sob a identificação: a embarcação ou a composição do trem."""
        modal = self.repetidos.dados_modal
        if modal is None or not modal.destaque:
            return y
        if modal.destaque_titulo:
            self.folha.texto(
                ESTILO.margem, y + 4.5, modal.destaque_titulo, corpo=9, fonte=ESTILO.negrito
            )
            y += 5.5
        x = ESTILO.margem
        for rotulo, valor, largura in modal.destaque:
            self.folha.caixa(x, y + 0.8, largura, 8.5)
            self.folha.texto(x + 1, y + 3.4, rotulo, corpo=6)
            linha = self._linhas(valor, largura - 2, 8.5, ESTILO.negrito)[:1]
            self.folha.texto(x + 1, y + 7.8, "".join(linha), corpo=8.5, fonte=ESTILO.negrito)
            x += largura
        return y + 9.3

    def _controle(self, y: float) -> float:
        """Totais e protocolo à esquerda; código de barras, chave e consulta à direita."""
        f, d, margem = self.folha, self.repetidos, ESTILO.margem
        largura_direita = margem + UTIL - COLUNA_DIREITA
        nome = NOMES.get(d.codigo_modal, "")
        titulo = " ".join(filter(None, ("Modelo", nome, "de Carga")))
        f.texto(margem, y + 3.5, titulo, corpo=9, fonte=ESTILO.negrito)
        f.texto(COLUNA_DIREITA, y + 2, "CONTROLE DO FISCO", corpo=6)
        unidade = {"KG": "Kg", "TON": "Ton"}.get(d.unidade_carga, d.unidade_carga)
        x = margem
        totais = [
            ("Qtd. CT-e", d.quantidade_cte or "0", 22),
            ("Qtd. NF-e", d.quantidade_nfe or "0", 22),
            (f"Peso total ({unidade})", numero_do_xml(d.quantidade_carga), 48),
        ]
        if d.quantidade_mdfe:
            totais[2:] = [
                ("Qtd. MDF-e Ref.", d.quantidade_mdfe, 22),
                (totais[2][0], totais[2][1], 25),
            ]
        for rotulo, valor, largura in totais:
            f.caixa(x, y + 6, largura, 9)
            f.texto(x + 1, y + 8.6, rotulo, corpo=6)
            f.texto(x + 1, y + 13.5, valor, corpo=9, fonte=ESTILO.negrito)
            x += largura + 1
        if d.chave:
            desenhar_codigo_da_chave(
                self.pdf,
                d.chave,
                COLUNA_DIREITA * mm,
                f.y(y + 3),
                ALTURA_CODIGO_TRANSPORTE,
                largura_maxima=largura_direita * mm,
            )
        self._marca_abaixo_de(f.y(y + 3) - ALTURA_CODIGO_TRANSPORTE)
        base = y + 6 + ALTURA_CODIGO_TRANSPORTE / mm
        f.texto(margem, base + 3, "Protocolo de autorização", corpo=7, fonte=ESTILO.negrito)
        f.texto(COLUNA_DIREITA, base + 3, "Chave de Acesso", corpo=7, fonte=ESTILO.negrito)
        esquerda = base + 3
        if mdfe_em_contingencia("mdfe", d.tipo_emissao, d.protocolo):
            self.pdf.setFillColor(VERMELHO)
            linhas = [
                f"{TEXTO_MDFE_CONTINGENCIA}.",
                "Obrigatória a autorização em 168 horas",
                f"após esta emissão ({d.emissao})",
            ]
            esquerda = self._escrever(margem, esquerda, linhas, corpo=8, fonte=ESTILO.negrito)
            self.pdf.setFillColor(colors.black)
        else:
            texto = protocolo_com_data(d.protocolo, d.data_autorizacao)
            esquerda = self._escrever(margem, esquerda, self._linhas(texto, 90, 8)[:2], corpo=8)
        direita = self._escrever(
            COLUNA_DIREITA,
            base + 3,
            self._linhas(chave_em_blocos(d.chave), largura_direita, 7.5)[:2],
            corpo=7.5,
        )
        # Na prévia o XML leva o QR que não abre; o endereço impresso continua o oficial, como no documento real.
        endereco = url_consulta(ambiente=d.ambiente) if em_previa() else d.qr_code.partition("?")[0]
        if endereco.startswith("http"):
            direita = self._escrever(
                COLUNA_DIREITA,
                direita,
                self._linhas(f"Consulte em {endereco}", largura_direita, 7)[:3],
                corpo=7,
            )
        return max(esquerda, direita)

    def _marca_abaixo_de(self, teto: float) -> None:
        """A marca d'água no meio da folha, num quadrado que termina antes de `teto` (em pontos).

        Acima dele estão o QR Code e o código de barras, cujos fundos brancos a cortariam.
        """
        lado = min(A4[0], 2 * teto - A4[1])
        cast(CanvasComMarca, self.pdf).areas_da_marca = [
            ((A4[0] - lado) / 2, (A4[1] - lado) / 2, lado, lado)
        ]

    # ------------------------------------------------------------------ corpo
    def _titulo(self, x: float, texto: str) -> None:
        self.folha.texto(x, self.y + 4, texto, corpo=ESTILO.corpo_titulo, fonte=ESTILO.negrito)
        self.y += 5

    def _regua(self, x: float, largura: float, y: float, *, tracejada: bool = False) -> None:
        self.pdf.setDash(1.5, 1.5) if tracejada else self.pdf.setDash()
        self.pdf.setLineWidth(0.4)
        self.pdf.line(x * mm, self.folha.y(y), (x + largura) * mm, self.folha.y(y))
        self.pdf.setDash()

    def _cabecalho_da_tabela(self, x: float, colunas: list[_Coluna], y: float) -> float:
        posicao = x
        for coluna in colunas:
            self.folha.texto(posicao, y + 3, coluna.titulo, corpo=6.5, fonte=ESTILO.negrito)
            posicao += coluna.largura
        self._regua(x, posicao - x, y + 4)
        return y + 4

    def tabela(
        self,
        titulo: str,
        colunas: list[_Coluna],
        linhas: list[list[str]],
        *,
        x: float | None = None,
    ) -> None:
        """Título, cabeçalho e linhas; o que não cabe na folha continua na seguinte, com o título repetido."""
        x = ESTILO.margem if x is None else x
        celulas = [
            [
                self._linhas(valor, coluna.largura - 1.5, 7.5) or [""]
                for valor, coluna in zip(linha, colunas, strict=True)
            ]
            for linha in linhas
        ]
        primeira = max(map(len, celulas[0])) * PASSO if celulas else 0
        if self.y + 10 + primeira > FIM:
            self._nova_folha()
        self._titulo(x, titulo)
        self.y = self._cabecalho_da_tabela(x, colunas, self.y)
        for linha in celulas:
            pendentes = linha
            while any(pendentes):
                cabem = int((FIM - self.y - 1.5) // PASSO)
                if cabem < 1:
                    self._nova_folha()
                    self._titulo(x, f"{titulo} (continuação)")
                    self.y = self._cabecalho_da_tabela(x, colunas, self.y)
                    continue
                posicao = x
                for coluna, parte in zip(colunas, pendentes, strict=True):
                    self._escrever(posicao, self.y, parte[:cabem], corpo=7.5)
                    posicao += coluna.largura
                usadas = min(cabem, max(map(len, pendentes)))
                pendentes = [parte[cabem:] for parte in pendentes]
                self.y += usadas * PASSO + 1.2
                self._regua(x, sum(c.largura for c in colunas), self.y, tracejada=True)
        self.y += 2.5

    def lado_a_lado(
        self,
        esquerdo: tuple[str, list[_Coluna], list[list[str]]],
        direito: tuple[str, list[_Coluna], list[list[str]]],
    ) -> None:
        metade = UTIL / 2 - 2
        topo, pagina = self.y, self.paginas
        self.tabela(*esquerdo)
        fim, pagina_da_esquerda = self.y, self.paginas
        if pagina_da_esquerda == pagina:
            self.y = topo
        direita = ESTILO.margem + metade + 4 if pagina_da_esquerda == pagina else ESTILO.margem
        self.tabela(*direito, x=direita)
        if self.paginas == pagina:
            self.y = max(self.y, fim)

    def veiculo_e_condutor(self) -> None:
        d = self.dados
        veiculos = [[d.placa, d.rntrc_tracao], *[list(r) for r in d.reboques]]
        condutores = [[cpf, nome] for nome, cpf in d.condutores]
        metade = UTIL / 2 - 2
        self.lado_a_lado(
            ("Veículo", [_Coluna("Placa", 40), _Coluna("RNTRC", metade - 40)], veiculos),
            ("Condutor", [_Coluna("CPF", 30), _Coluna("Nome", metade - 30)], condutores),
        )

    def rodoviario(self) -> None:
        d = self.dados
        self.veiculo_e_condutor()
        if d.vale_pedagio:
            self.tabela(
                "Vale Pedágio",
                [
                    _Coluna("Responsável CNPJ", 45),
                    _Coluna("Fornecedor CNPJ", 45),
                    _Coluna("Nº Comprovante", UTIL - 90),
                ],
                [[valor or "-" for valor in dispositivo] for dispositivo in d.vale_pedagio],
            )

    def corpo(self) -> None:
        d = self.dados
        if d.dados_modal is None:
            self.rodoviario()
        else:
            for faixa in d.dados_modal.faixas:
                quadros = [(q.titulo, [_Coluna(*c) for c in q.colunas], q.linhas) for q in faixa]
                if len(quadros) == 2:
                    self.lado_a_lado(*quadros)
                else:
                    self.tabela(*quadros[0])
        documentos = [
            *[("CT-e", chave) for chave in d.chaves_cte],
            *[("NF-e", chave) for chave in d.chaves_nfe],
            *[("MDF-e", chave) for chave in d.chaves_mdfe],
        ]
        if documentos:
            self.tabela(
                "Informações da Composição da Carga",
                [
                    _Coluna("Documentos fiscais vinculados ao manifesto", 96),
                    _Coluna("Unidade de transporte", 49),
                    _Coluna("Unidade de carga", UTIL - 145),
                ],
                [
                    [
                        f"{tipo} - {chave_em_blocos(chave)}",
                        ", ".join(d.unidades_transporte.get(chave, [])),
                        ", ".join(d.unidades_carga.get(chave, [])),
                    ]
                    for tipo, chave in documentos
                ],
            )
        self.tabela(
            OBSERVACOES,
            [_Coluna("", UTIL)],
            [[texto] for texto in (d.informacoes_adicionais, d.informacoes_fisco) if texto],
        )
        self.tabela(
            "PERCURSO",
            [_Coluna("Carregamento", 62), _Coluna("Descarga", 92), _Coluna("UFs", UTIL - 154)],
            [
                [
                    ", ".join(d.municipios_carregamento),
                    ", ".join(d.municipios_descarga),
                    ", ".join(d.ufs_percurso),
                ]
            ],
        )
        if d.dados_modal is not None:
            self.tabela(
                f"MODAL {NOMES.get(d.codigo_modal, '').upper()}",
                [_Coluna("Modal", 40), _Coluna("Valor da carga (R$)", UTIL - 40)],
                [[d.modal, d.valor_carga]],
            )
            return
        self.tabela(
            "MODAL RODOVIÁRIO",
            [
                _Coluna("Modal", 34),
                _Coluna("Tipo do transportador", 34),
                _Coluna("Tara (kg)", 28),
                _Coluna("Capacidade (kg)", 30),
                _Coluna("Capacidade (m³)", 30),
                _Coluna("Valor da carga (R$)", UTIL - 156),
            ],
            [
                [
                    d.modal,
                    d.tipo_transportador,
                    d.tara,
                    d.capacidade_kg,
                    d.capacidade_m3,
                    d.valor_carga,
                ]
            ],
        )


def _desenhar(dados: DadosDamdfe, total: int) -> tuple[bytes, int]:
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=A4)
    pdf.setTitle(f"DAMDFE {dados.chave}")
    folha = _Damdfe(pdf, dados, total)
    folha.corpo()
    paginas = folha.fechar()
    pdf.save()
    return buffer.getvalue(), paginas


def desenhar_damdfe(dados: DadosDamdfe) -> bytes:
    """Desenha uma vez para contar as folhas e, se forem várias, outra com o total conhecido."""
    conteudo, paginas = _desenhar(dados, 1)
    return conteudo if paginas == 1 else _desenhar(dados, paginas)[0]
