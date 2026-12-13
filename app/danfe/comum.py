"""Regras comuns às representações impressas: marca de "sem valor fiscal" e máscaras.

Um documento emitido em homologação, ou sem protocolo de autorização de uso, **não tem valor
fiscal**. O impresso que o represente nunca pode parecer um documento válido: por isso a decisão da
marca fica num lugar só, usada por todos os geradores, em vez de cada um repetir (e esquecer).

Fontes dos textos (manuais em `projects/open_notas_br/`):

* NF-e (DANFE): MOC 7.0 Anexo II, item 3 — o DANFE de NF-e autorizada em homologação "sempre deverá
  conter a frase SEM VALOR FISCAL".
* NFC-e: Manual de Padrões do DANFE NFC-e 6.0, item 3.1.8 — texto "EMITIDA EM AMBIENTE DE
  HOMOLOGAÇÃO", travessão, "SEM VALOR FISCAL", centralizado e em caixa alta.
* CT-e: MOC CT-e 4.00 Anexo II, item 2.20 — o mesmo texto no masculino ("EMITIDO EM AMBIENTE...").
* MDF-e: MOC MDF-e 3.00b Anexo II, item 2.5 — o mesmo texto do CT-e.
* NFCom: MOC NFCom Anexo II v1.00, item 2.1.6 — o mesmo texto do CT-e.

Os manuais não definem texto para documento sem protocolo. A regra do produto é a mesma frase
"SEM VALOR FISCAL" com o motivo, porque documento sem protocolo de autorização de uso não foi
autorizado. Ambiente (`tpAmb`) ausente ou diferente de 1 e 2 também recebe a marca: na dúvida, o
impresso não se passa por produção.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO

import segno
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from app.core.ambiente import tp_amb
from app.db.models.enums import AmbienteFiscal

#: `tpAmb` lido do XML, comparado com os códigos da fonte única.
PRODUCAO = tp_amb(AmbienteFiscal.PRODUCAO)
HOMOLOGACAO = tp_amb(AmbienteFiscal.HOMOLOGACAO)

#: Travessão (U+2013) dos textos dos manuais, escrito como escape para não confundir com hífen.
TRAVESSAO = "\u2013"

TEXTO_HOMOLOGACAO = {
    "nfe": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfce": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "cte": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "mdfe": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfcom": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
}
TEXTO_AMBIENTE_DESCONHECIDO = (
    f"SEM VALOR FISCAL {TRAVESSAO} AMBIENTE (tpAmb) NÃO IDENTIFICADO NO XML"
)
TEXTO_SEM_PROTOCOLO = "DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO"
#: Documento do ambiente `simulacao` do contrato v2: nunca foi à SEFAZ. Marca própria, distinta da de
#: homologação (que diz que o documento passou por um autorizador de homologação de verdade).
TEXTO_SIMULACAO = f"SIMULAÇÃO {TRAVESSAO} NÃO ENVIADO AO AUTORIZADOR {TRAVESSAO} SEM VALOR FISCAL"

_SIMULACAO: ContextVar[bool] = ContextVar("representacao_de_simulacao", default=False)


@contextmanager
def marca_de_simulacao(ativa: bool) -> Iterator[None]:
    """Durante a geração, `ativa=True` troca a marca de homologação pela de simulação."""
    marca = _SIMULACAO.set(ativa)
    try:
        yield
    finally:
        _SIMULACAO.reset(marca)


TEXTO_INVALIDO = f"DOCUMENTO INVÁLIDO {TRAVESSAO} SEM VALOR FISCAL"

VERMELHO = colors.HexColor("#b00020")

#: Faixa livre do cabeçalho dos documentos em A4 paisagem (DANFE, DACTE, DAMDFE): começa depois do
#: subtítulo mais longo (132 mm) e termina antes do bloco numérico da direita (a partir de 236 mm).
ZONA_AVISO_PAISAGEM = (138 * mm, 232 * mm)


#: `cStat` de uso autorizado: 100 (autorizado) e 150 (autorizado fora de prazo).
STATUS_AUTORIZADO = frozenset({"100", "150"})

#: Contingência off-line da NFC-e (`tpEmis` 9): texto em duas linhas, DANFE NFC-e 6.0, item 3.1.8.
TIPO_EMISSAO_CONTINGENCIA_OFFLINE = "9"
TEXTO_CONTINGENCIA = ("EMITIDA EM CONTINGÊNCIA", "Pendente de autorização")


def em_contingencia_offline(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """NFC-e emitida em contingência off-line e ainda sem protocolo de autorização."""
    return (
        documento == "nfce" and tipo_emissao == TIPO_EMISSAO_CONTINGENCIA_OFFLINE and not protocolo
    )


def avisos_sem_valor_fiscal(
    documento: str,
    ambiente: str,
    protocolo: str,
    *,
    tipo_emissao: str = "",
    status: str = "",
) -> list[str]:
    """Linhas de aviso que o impresso precisa trazer; lista vazia só para produção autorizada.

    `documento` é `nfe`, `nfce`, `cte` ou `mdfe`; `ambiente` é o `tpAmb` do XML; `protocolo` é o
    `nProt` do protocolo de autorização (vazio quando o XML não o traz); `status` é o `cStat` desse
    protocolo; `tipo_emissao` é o `tpEmis`.

    * NFC-e em contingência off-line, sem protocolo: texto da contingência no lugar da marca
      genérica de "sem protocolo" (a nota ainda vai ser transmitida).
    * Protocolo com `cStat` diferente de autorizado (denegado, por exemplo): "DOCUMENTO INVÁLIDO,
      travessão, SEM VALOR FISCAL", expressão que o manual da NFC-e usa para nota cancelada ou
      denegada (mensagens 240 e 241 da consulta pública).
    """
    avisos: list[str] = []
    if _SIMULACAO.get():
        avisos.append(TEXTO_SIMULACAO)
    elif ambiente == HOMOLOGACAO:
        avisos.append(TEXTO_HOMOLOGACAO[documento])
    elif ambiente != PRODUCAO:
        avisos.append(TEXTO_AMBIENTE_DESCONHECIDO)
    if em_contingencia_offline(documento, tipo_emissao, protocolo):
        avisos.extend(TEXTO_CONTINGENCIA)
    elif not protocolo:
        prefixo = "" if avisos else f"SEM VALOR FISCAL {TRAVESSAO} "
        avisos.append(prefixo + TEXTO_SEM_PROTOCOLO)
    elif status not in STATUS_AUTORIZADO:
        avisos.append(f"{TEXTO_INVALIDO} (cStat {status or 'ausente'})")
    return avisos


def desenhar_avisos(
    pdf: Canvas,
    avisos: list[str],
    *,
    x_inicio: float,
    x_fim: float,
    y: float,
    tamanho_maximo: float = 9,
    entrelinha: float = 4 * mm,
    fonte: str = "Helvetica-Bold",
) -> float:
    """Desenha os avisos centralizados, em negrito e vermelho; devolve o novo `y`.

    A fonte encolhe até a linha caber entre `x_inicio` e `x_fim`: o texto é do manual e não pode ser
    cortado nem quebrado no meio.
    """
    pdf.setFillColor(VERMELHO)
    for aviso in avisos:
        largura_a_um_ponto = stringWidth(aviso, fonte, 1)
        tamanho = min(tamanho_maximo, (x_fim - x_inicio) / largura_a_um_ponto)
        pdf.setFont(fonte, tamanho)
        pdf.drawCentredString((x_inicio + x_fim) / 2, y, aviso)
        y -= entrelinha
    pdf.setFillColor(colors.black)
    return y


def qr_para_imagem(conteudo: str) -> ImageReader | None:
    """QR Code em PNG na memória, a partir do **conteúdo exato** do campo do XML autorizado.

    Nenhuma URL é montada aqui: o QR Code é o que o emissor gravou em `qrCode`, `qrCodCTe` ou
    `qrCodMDFe`. Sem conteúdo, devolve `None`.
    """
    if not conteudo:
        return None
    buffer = BytesIO()
    segno.make(conteudo, error="m").save(buffer, kind="png", scale=3, border=1)
    buffer.seek(0)
    return ImageReader(buffer)


def chave_em_blocos(chave: str) -> str:
    """Chave de acesso em blocos de quatro dígitos separados por espaço (onze blocos de 44)."""
    return " ".join(chave[i : i + 4] for i in range(0, len(chave), 4))


_DATA_HORA = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})")


def data_hora_completa(valor: str) -> str:
    """`2025-01-15T10:31:00-03:00` vira `15/01/2025 10:31:00`; valor fora do padrão volta como veio.

    Não converte fuso: imprime a hora local que o próprio XML declara, sem depender do relógio nem
    do fuso da máquina.
    """
    achado = _DATA_HORA.match(valor)
    if not achado:
        return valor
    ano, mes, dia, hora, minuto, segundo = achado.groups()
    return f"{dia}/{mes}/{ano} {hora}:{minuto}:{segundo}"


def protocolo_com_data(protocolo: str, data_autorizacao: str) -> str:
    """`nProt` seguido da data e hora de autorização (`dhRecbto`), como os manuais pedem."""
    return f"{protocolo} {data_autorizacao}".strip()
