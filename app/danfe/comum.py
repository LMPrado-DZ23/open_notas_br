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
* BP-e: MOC BP-e 1.00b Anexo II, item 2.2.10 — o mesmo texto do CT-e.
* NFCom: MOC NFCom Anexo II v1.00, item 2.1.6 — o mesmo texto do CT-e.
* NFAg e NFGás: os Anexos II (DANFAG v1.02, DANFGas v1.00a) não trazem texto de homologação. A regra do produto é
  a frase da NFC-e no feminino (a NFAg e a NFGás são "notas"), para o impresso de homologação nunca parecer válido.
* NF3e: MOC NF3e 1.00a Anexo II, item 2.7 — o mesmo texto do CT-e.
* DC-e (DACE): Manual DC-e, Anexo II, item 2 — "sempre deverá conter a frase 'EMITIDA EM HOMOLOGAÇÃO'".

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
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from typing import Any

import segno
from reportlab.graphics.barcode import code128
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from app.core.ambiente import tp_amb
from app.danfe.marca_dagua import CanvasComMarca, em_previa, em_simulacao
from app.db.models.enums import AmbienteFiscal
from app.nfe.veredito import CSTAT_AUTORIZADA
from notasbr.xml_util import local

#: `tpAmb` lido do XML, comparado com os códigos da fonte única.
PRODUCAO = tp_amb(AmbienteFiscal.PRODUCAO)
HOMOLOGACAO = tp_amb(AmbienteFiscal.HOMOLOGACAO)

#: Travessão (U+2013) dos textos dos manuais, escrito como escape para não confundir com hífen.
TRAVESSAO = "\u2013"

#: Soma que o XML leva como 0,00 (NT 2027.001: NF3e e NFAg §5.4, p. 10; NFCom §8.4, p. 13; NFGás §7.4, p. 10).
_RESIDUO = Decimal("-0.01")


def frase_dos_tributos(valor: str) -> str:
    """Total aproximado dos tributos (Lei 12.741/2012) como o cupom e o DANFE o escrevem; `valor` já formatado."""
    return f"Tributos Totais Incidentes (Lei Federal 12.741/2012): R$ {valor}"


def sem_residuo(soma: Decimal) -> Decimal:
    """A soma impressa de uma coluna igual ao total do XML, que não leva o resíduo de arredondamento."""
    return Decimal(0) if soma == _RESIDUO else soma


TEXTO_HOMOLOGACAO = {
    "nfe": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfce": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "cte": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "mdfe": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "bpe": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfcom": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfag": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nfgas": f"EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "nf3e": f"EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO {TRAVESSAO} SEM VALOR FISCAL",
    "dce": "EMITIDA EM HOMOLOGAÇÃO",
}
TEXTO_AMBIENTE_DESCONHECIDO = (
    f"SEM VALOR FISCAL {TRAVESSAO} AMBIENTE (tpAmb) NÃO IDENTIFICADO NO XML"
)
TEXTO_SEM_PROTOCOLO = "DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO"
TEXTO_INVALIDO = f"DOCUMENTO INVÁLIDO {TRAVESSAO} SEM VALOR FISCAL"

VERMELHO = colors.HexColor("#b00020")


#: `cStat` de uso autorizado: 100 (autorizado) e 150 (autorizado fora de prazo). A NF-e e a NFC-e têm também o 120.
STATUS_AUTORIZADO = frozenset({"100", "150"})
_STATUS_DO_DOCUMENTO = {"nfe": CSTAT_AUTORIZADA, "nfce": CSTAT_AUTORIZADA}

#: Contingência off-line da NFC-e (`tpEmis` 9): texto em duas linhas, DANFE NFC-e 6.0, item 3.1.8.
TIPO_EMISSAO_CONTINGENCIA_OFFLINE = "9"
TEXTO_CONTINGENCIA = ("EMITIDA EM CONTINGÊNCIA", "Pendente de autorização")
#: Segunda via da NFC-e em contingência: "ao lado da data e hora da emissão" (DANFE NFC-e 6.0, item 3.1.8;
#: MOC 7.0 Anexo IV §4, "identificada como 'Via do Estabelecimento'").
TEXTO_VIA_ESTABELECIMENTO = "Via do Estabelecimento"
#: EPEC da NF-e (`tpEmis` 4): expressão do corpo do DANFE (MOC 7.0 Visão Geral §3.3.1 e Anexo III §2.1.4).
TIPO_EMISSAO_EPEC = "4"
TEXTO_EPEC = f"DANFE impresso em contingência {TRAVESSAO} EPEC regularmente recebida pela Receita Federal do Brasil"
#: EPEC da NFC-e (SP): expressão do corpo do DANFE, literal da NT 2014.003 v1.01 da SEFAZ-SP, §03.1 ("DPEC" na fonte).
TEXTO_EPEC_NFCE = (
    f"DANFE impresso em contingência {TRAVESSAO} DPEC regularmente recebida pela SEFAZ autorizadora"
)
#: Rótulo do campo 2 do DANFE com EPEC (MOC 7.0 Anexo II §3.9.3).
ROTULO_PROTOCOLO_EPEC = "PROTOCOLO DE AUTORIZAÇÃO DO EPEC"
#: FS-DA da NF-e (`tpEmis` 5): expressão do corpo do DANFE (MOC 7.0 Anexo III §2.1.2).
TIPO_EMISSAO_FSDA = "5"
TEXTO_FSDA = "DANFE em Contingência - impresso em decorrência de problemas técnicos"
#: Rótulo do campo 2 do DANFE em FS-DA (MOC 7.0 Anexo II §3.9.2).
ROTULO_DADOS_DA_NFE = "DADOS DA NF-E"
#: MDF-e off-line (`tpEmis` 2): "no local destinado a impressão do Protocolo de Autorização" (MOC MDF-e 3.00b
#: Anexo II §2.4; Visão Geral §11.2).
TIPO_EMISSAO_MDFE_OFFLINE = "2"
TEXTO_MDFE_CONTINGENCIA = "EMISSÃO EM CONTINGÊNCIA"


#: CT-e e CT-e OS off-line (`tpEmis` 2), ainda sem protocolo: o DACTE acompanha a prestação antes da autorização,
#: como na FS-DA, e não leva "SEM VALOR FISCAL". A expressão é a da FS-DA no MOC CT-e 4.00 §11.3.2 ("DACTE em
#: Contingência - impresso em decorrência de problemas técnicos"); a NT CT-e 2026.004 v1.02 §6, nas regras
#: G008/G009 e H004/H005, troca "5 (FS-DA)" por "2 (Contingência OffLine)" no mesmo lugar: o off-line é o sucessor
#: normativo da FS-DA. Falta só a confirmação por um Anexo II (DACTE) atualizado.
TIPO_EMISSAO_CTE_OFFLINE = "2"
TEXTO_CTE_CONTINGENCIA = "DACTE em Contingência - impresso em decorrência de problemas técnicos"
#: DC-e off-line (`tpEmis` 2), ainda sem protocolo: "EMITIDA EM CONTINGÊNCIA" no campo do protocolo de autorização
#: (Manual DC-e, Anexo II §2 e nota do §2.5.1; Visão Geral §7.1).
TIPO_EMISSAO_DCE_OFFLINE = "2"
TEXTO_DCE_CONTINGENCIA = "EMITIDA EM CONTINGÊNCIA"


#: BP-e off-line (`tpEmis` 2), ainda sem protocolo: "EMITIDO EM CONTINGÊNCIA Pendente de autorização", em duas
#: linhas (MOC BP-e 1.00b Anexo II §2.2.10; Visão Geral §12.1 e §12.2).
TIPO_EMISSAO_BPE_OFFLINE = "2"
TEXTO_BPE_CONTINGENCIA = ("EMITIDO EM CONTINGÊNCIA", "Pendente de autorização")


#: Off-line (`tpEmis` 2) da NFCom, NF3e, NFAg e NFGás, ainda sem protocolo, no lugar do protocolo de autorização:
#: NFCom "imprimir em destaque o texto em duas linhas: 'EMITIDO EM CONTINGÊNCIA Pendente de autorização'", "na
#: Divisão III" (MOC NFCom Anexo II v1.00 §2.1.3), o mesmo da NF3e (MOC NF3e 1.00a Anexo II §2.7); NFAg e NFGás "a informação impressa 'EMITIDA EM CONTINGÊNCIA'"
#: (MOC NFAg 1.00l e MOC NFGas 1.00g, Visão Geral §11.1), e o protocolo "será suprimido" (Anexos II, §2.4).
TIPO_EMISSAO_FATURA_OFFLINE = "2"
TEXTOS_CONTINGENCIA_FATURA: dict[str, tuple[str, ...]] = {
    "nfcom": ("EMITIDO EM CONTINGÊNCIA", "Pendente de autorização"),
    "nf3e": ("EMITIDO EM CONTINGÊNCIA", "Pendente de autorização"),
    "nfag": ("EMITIDA EM CONTINGÊNCIA",),
    "nfgas": ("EMITIDA EM CONTINGÊNCIA",),
}


def fatura_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """NFCom, NF3e, NFAg ou NFGás emitida off-line e ainda sem protocolo de autorização."""
    return (
        documento in TEXTOS_CONTINGENCIA_FATURA
        and tipo_emissao == TIPO_EMISSAO_FATURA_OFFLINE
        and not protocolo
    )


def titulo_contingencia_cte(tipo_emissao: str) -> str:
    """Título do quadro com o `dhCont`/`xJust` do XML no DACTE e no DACTE OS, pelo `tpEmis` lido do mesmo XML.

    Só o off-line tem `dhCont`/`xJust` (G008/G009 e H004/H005); um XML de outra forma de emissão que os traga sai
    com o `tpEmis` dele, sem dizer que é off-line. Nem a NT nem o Anexo II fixam o título: o quadro só imprime o
    que o XML traz (Anexo II §2.3: "Não poderão ser impressas informações que não constem do arquivo").
    """
    if tipo_emissao == TIPO_EMISSAO_CTE_OFFLINE:
        return "EMISSÃO EM CONTINGÊNCIA (tpEmis 2 - Contingência Offline)"
    return f"DADOS DE CONTINGÊNCIA DO XML (tpEmis {tipo_emissao or 'ausente'})"


def linhas_contingencia(dh_cont: str, justificativa: str) -> list[tuple[str, str]]:
    """Linhas do quadro de contingência do DACTE/DACTE OS: só os campos que o XML traz (Anexo II §2.3)."""
    linhas = [
        ("ENTRADA EM CONTINGÊNCIA", data_hora_completa(dh_cont)),
        ("JUSTIFICATIVA", justificativa),
    ]
    return [(rotulo, valor) for rotulo, valor in linhas if valor]


@dataclass(frozen=True, slots=True)
class InfoContingencia:
    """O que a representação em contingência precisa e o XML do documento não traz.

    `epec_protocolo`/`epec_data`: número e data/hora do protocolo do EPEC (vêm do retorno do evento, não da
    NF-e). `via_estabelecimento`: imprime a 2ª via da NFC-e off-line.
    """

    via_estabelecimento: bool = False
    epec_protocolo: str = ""
    epec_data: str = ""


_CONTINGENCIA: ContextVar[InfoContingencia | None] = ContextVar(
    "representacao_em_contingencia", default=None
)


@contextmanager
def dados_de_contingencia(info: InfoContingencia | None) -> Iterator[None]:
    marca = _CONTINGENCIA.set(info)
    try:
        yield
    finally:
        _CONTINGENCIA.reset(marca)


def contingencia_atual() -> InfoContingencia:
    """Dados da contingência da geração em curso (vazios fora dela)."""
    return _CONTINGENCIA.get() or InfoContingencia()


def epec_registrado(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """NF-e ou NFC-e com EPEC registrado (protocolo e data/hora: Anexo II §3.9.3; NT 2014.003 §03.1a D) e ainda sem a
    autorização de uso."""
    return (
        documento in {"nfe", "nfce"}
        and tipo_emissao == TIPO_EMISSAO_EPEC
        and not protocolo
        and bool(contingencia_atual().epec_protocolo)
        and bool(contingencia_atual().epec_data)
    )


def fsda_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """NF-e emitida em FS-DA e ainda sem protocolo de autorização."""
    return documento == "nfe" and tipo_emissao == TIPO_EMISSAO_FSDA and not protocolo


def cte_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """CT-e ou CT-e OS emitido off-line e ainda sem protocolo de autorização."""
    return documento == "cte" and tipo_emissao == TIPO_EMISSAO_CTE_OFFLINE and not protocolo


def dce_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """DC-e emitida off-line e ainda sem protocolo de autorização."""
    return documento == "dce" and tipo_emissao == TIPO_EMISSAO_DCE_OFFLINE and not protocolo


def mdfe_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """MDF-e emitido off-line e ainda sem protocolo de autorização."""
    return documento == "mdfe" and tipo_emissao == TIPO_EMISSAO_MDFE_OFFLINE and not protocolo


def bpe_em_contingencia(documento: str, tipo_emissao: str, protocolo: str) -> bool:
    """BP-e emitido off-line e ainda sem protocolo de autorização."""
    return documento == "bpe" and tipo_emissao == TIPO_EMISSAO_BPE_OFFLINE and not protocolo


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
    """Linhas de aviso que o impresso precisa trazer; vazia só na produção autorizada e na simulação.

    `documento` é `nfe`, `nfce`, `cte` ou `mdfe`; `ambiente` é o `tpAmb` do XML; `protocolo` é o
    `nProt` do protocolo de autorização (vazio quando o XML não o traz); `status` é o `cStat` desse
    protocolo; `tipo_emissao` é o `tpEmis`.

    * Simulação: o aviso é a faixa "SEM VALOR FISCAL" no fundo de cada folha (`app.danfe.marca_dagua`), e não o texto
      de homologação, porque nenhum autorizador recebeu o documento. Contingência, falta de protocolo e uso não
      autorizado continuam com o texto deles.
    * NFC-e em contingência off-line, sem protocolo: texto da contingência no lugar da marca
      genérica de "sem protocolo" (a nota ainda vai ser transmitida).
    * Protocolo com `cStat` diferente de autorizado (denegado, por exemplo): "DOCUMENTO INVÁLIDO,
      travessão, SEM VALOR FISCAL", expressão que o manual da NFC-e usa para nota cancelada ou
      denegada (mensagens 240 e 241 da consulta pública).
    """
    avisos: list[str] = []
    if not em_simulacao() and ambiente != PRODUCAO:
        avisos.append(
            TEXTO_HOMOLOGACAO[documento] if ambiente == HOMOLOGACAO else TEXTO_AMBIENTE_DESCONHECIDO
        )
    if em_contingencia_offline(documento, tipo_emissao, protocolo):
        avisos.extend(TEXTO_CONTINGENCIA)
    elif epec_registrado(documento, tipo_emissao, protocolo):
        avisos.append(TEXTO_EPEC_NFCE if documento == "nfce" else TEXTO_EPEC)
    elif fsda_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.append(TEXTO_FSDA)
    elif mdfe_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.append(TEXTO_MDFE_CONTINGENCIA)
    elif cte_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.append(TEXTO_CTE_CONTINGENCIA)
    elif bpe_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.extend(TEXTO_BPE_CONTINGENCIA)
    elif dce_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.append(TEXTO_DCE_CONTINGENCIA)
    elif fatura_em_contingencia(documento, tipo_emissao, protocolo):
        avisos.extend(TEXTOS_CONTINGENCIA_FATURA[documento])
    elif not protocolo:
        # Na prévia o protocolo é vazio de propósito, e a faixa da folha já diz que não vale.
        if not em_previa():
            prefixo = "" if avisos else f"SEM VALOR FISCAL {TRAVESSAO} "
            avisos.append(prefixo + TEXTO_SEM_PROTOCOLO)
    elif status not in _STATUS_DO_DOCUMENTO.get(documento, STATUS_AUTORIZADO):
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
    try:
        codigo = segno.make(conteudo, error="m")
    except segno.DataOverflowError as exc:
        from app.danfe.base import ErroRepresentacao

        raise ErroRepresentacao("o conteúdo do QR Code no XML não cabe num QR Code") from exc
    codigo.save(buffer, kind="png", scale=3, border=1)
    buffer.seek(0)
    return ImageReader(buffer)


def chave_em_blocos(chave: str) -> str:
    """Chave de acesso em blocos de quatro dígitos separados por espaço (onze blocos de 44)."""
    return " ".join(chave[i : i + 4] for i in range(0, len(chave), 4))


_DATA_HORA = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})")


TEXTO_DO_CST_61 = (
    "ICMS monofásico sobre combustíveis cobrado anteriormente conforme Convênio ICMS 199/2022"
)


def observacao_do_monofasico(raiz: Any) -> str:
    """Texto que a NT 2023.001 v1.60 (item 6, p. 44) manda imprimir nas informações complementares com CST 61, se o `infCpl` já
    não o traz."""
    if not any(local(elemento.tag) == "ICMS61" for elemento in raiz.iter()):
        return ""
    escrito = next((e.text or "" for e in raiz.iter() if local(e.tag) == "infCpl"), "")
    if TEXTO_DO_CST_61.casefold() in " ".join(escrito.split()).casefold():
        return ""
    return f"{TEXTO_DO_CST_61};"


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


def protocolo_com_data(protocolo: str, data_autorizacao: str, *, ausente: str = "") -> str:
    """`nProt` seguido da data e hora de autorização (`dhRecbto`), como os manuais pedem; sem nenhum dos dois, `ausente`.

    Vazio na simulação: o número que o simulador devolve não é protocolo do Fisco.
    """
    if em_simulacao():
        return ""
    return f"{protocolo} {data_autorizacao}".strip() or ausente


# --- Código de barras da chave (NT Conjunta DF-e 2025.001, §6) ------------------------------------------------
#: Valores dos símbolos do CODE-128 usados pela NT (§6, exemplo da página 11): início C, troca para A e para C.
_START_C = 105
#: O que o código de barras da chave codifica: só ASCII (`isdigit()` e `isupper()` aceitam outros alfabetos).
_DIGITOS_E_MAIUSCULAS = re.compile("[0-9A-Z]+")
_CODE_A = 101  # no conjunto C, muda para o A
_CODE_C = 99  # no conjunto A, muda para o C
_STOP = 106


def _valor_no_conjunto_a(caractere: str) -> int:
    # Conjunto A: ASCII 32 a 95 valem ASCII - 32 (a NT usa "A" = 33 e "B" = 34 no exemplo).
    return ord(caractere) - 32


#: Posições da chave de acesso, o maior conteúdo que vai no código de barras.
TAMANHO_DA_CHAVE = 44


def simbolos_code128_chave(chave: str) -> list[int]:
    """Símbolos (sem DV nem STOP) do CODE-128 híbrido C/A da chave, pelas orientações do §6 da NT 2025.001.

    1. começa no conjunto C (a chave abre com seis dígitos);
    2. no C, número ímpar de dígitos antes de uma letra: troca para A antes do último dígito;
    3. no A, quatro ou mais dígitos seguidos voltam ao C (par: antes do primeiro; ímpar: depois do primeiro);
       a corrida par de dígitos que fecha os dados também volta ao C, como no exemplo `5225AB83` da página 11;
    4. no C, caractere não numérico troca para A antes dele.

    Chave só com dígitos fica como sempre foi: START C e 22 pares.
    """
    if len(chave) > TAMANHO_DA_CHAVE or not _DIGITOS_E_MAIUSCULAS.fullmatch(chave):
        from app.danfe.base import ChaveForaDoPadrao

        raise ChaveForaDoPadrao(
            f"o código de barras da chave só codifica dígitos e letras maiúsculas, até {TAMANHO_DA_CHAVE}"
            " posições: confira o atributo `Id` do XML"
        )
    simbolos = [_START_C]
    conjunto = "C"
    i = 0
    while i < len(chave):
        fim = i
        while fim < len(chave) and chave[fim].isascii() and chave[fim].isdigit():
            fim += 1
        corrida = fim - i
        if corrida == 0:  # letra
            if conjunto == "C":
                simbolos.append(_CODE_A)
                conjunto = "A"
            simbolos.append(_valor_no_conjunto_a(chave[i]))
            i += 1
            continue
        if conjunto == "A":
            fecha = fim == len(chave)
            if corrida >= 4 or (fecha and corrida % 2 == 0):
                if corrida % 2:
                    simbolos.append(_valor_no_conjunto_a(chave[i]))
                    i += 1
                simbolos.append(_CODE_C)
                conjunto = "C"
            else:
                simbolos.extend(_valor_no_conjunto_a(c) for c in chave[i:fim])
                i = fim
                continue
        # Conjunto C: pares; sobra um dígito antes de letra (ou no fim) e ele vai no A.
        while fim - i >= 2:
            simbolos.append(int(chave[i : i + 2]))
            i += 2
        if i < fim:
            simbolos.extend((_CODE_A, _valor_no_conjunto_a(chave[i])))
            conjunto = "A"
            i += 1
    return simbolos


def dv_code128(simbolos: list[int]) -> int:
    """DV do CODE-128: soma do START com cada símbolo vezes a posição, módulo 103 (NT 2025.001 §6)."""
    return (
        simbolos[0] + sum(posicao * valor for posicao, valor in enumerate(simbolos[1:], start=1))
    ) % 103


class CodigoDeBarrasChave(code128.Code128):
    """`Code128` do ReportLab com a codificação da NT 2025.001 §6 (híbrido C/A), em vez da automática (B/C).

    O desenho das barras (tabela de padrões e larguras) continua o do ReportLab; só a escolha dos símbolos muda.
    """

    def encode(self) -> list[int]:
        simbolos = simbolos_code128_chave(self.validated)
        self.encoded = [*simbolos, dv_code128(simbolos), _STOP]
        return self.encoded


#: Módulo (a barra mais fina) de 0,26 mm, entre o mínimo de 0,02 cm (MOC 7.0 e DC-e, Anexo II) e o máximo de 0,03 cm
#: (MOC CT-e 4.00, Anexo II, 2.17; MOC MDF-e 3.00b, Anexo II, 2.2). A chave numérica sai com 7,3 cm, acima dos 6 cm
#: que o MOC 7.0 (Anexo II, item 2) exige do DANFE.
MODULO = 0.75
#: Área do código com as margens: 9 cm na horizontal (CT-e e MDF-e, os mesmos itens). A chave com CNPJ alfanumérico
#: ocupa mais módulos, e o módulo dela diminui para caber.
LARGURA_MAXIMA = 90 * mm
#: Margem de silêncio de cada lado, em módulos: 10 nos três manuais.
SILENCIO = 10
#: DANFE: mínimo de 0,8 cm (MOC 7.0, Anexo II, item 2). DACE e DANFSe não fixam altura.
ALTURA_CODIGO = 10 * mm
#: DACTE e DAMDFE: de 1,5 a 2,5 cm.
ALTURA_CODIGO_TRANSPORTE = 15 * mm


def fundo_branco(pdf: Canvas, x: float, y: float, largura: float, altura: float) -> None:
    """Tira a marca d'água de trás de um código que o leitor precisa ver sobre branco."""
    pdf.saveState()
    pdf.setFillColor(colors.white)
    pdf.rect(x, y, largura, altura, fill=1, stroke=0)
    pdf.restoreState()
    if isinstance(pdf, CanvasComMarca):
        # O fundo é pintado por cima da marca d'água: ela se ajeita para não passar por ele.
        pdf.zonas_opacas.append((x, y, largura, altura))


def desenhar_codigo_de_barras(
    pdf: Canvas,
    codigo: code128.Code128,
    x: float,
    topo: float,
    *,
    largura_maxima: float = LARGURA_MAXIMA,
    centralizar: bool = False,
) -> None:
    """Desenha `codigo` a partir de `x`, com a margem de silêncio e o fundo branco dentro da área."""
    modulos = codigo.width / codigo.barWidth
    codigo.barWidth = min(codigo.barWidth, largura_maxima / (modulos + 2 * SILENCIO))
    codigo.lquiet = codigo.rquiet = SILENCIO * codigo.barWidth
    codigo.quiet = 1
    if centralizar:
        x += (largura_maxima - codigo.width) / 2
    base = topo - codigo.barHeight
    fundo_branco(pdf, x, base, codigo.width, codigo.barHeight)
    pdf.saveState()
    pdf.setFillColor(colors.black)
    codigo.drawOn(pdf, x, base)
    pdf.restoreState()


def desenhar_codigo_da_chave(
    pdf: Canvas,
    chave: str,
    x: float,
    topo: float,
    altura: float,
    *,
    largura_maxima: float = LARGURA_MAXIMA,
    centralizar: bool = False,
) -> None:
    """Código de barras da chave (ou dos "Dados da NF-e" do FS-DA)."""
    desenhar_codigo_de_barras(
        pdf,
        CodigoDeBarrasChave(chave, barHeight=altura, barWidth=MODULO, quiet=0),
        x,
        topo,
        largura_maxima=largura_maxima,
        centralizar=centralizar,
    )


#: Quatro módulos de margem do QR Code (ISO/IEC 18004) na menor versão que as URLs dos documentos ocupam.
MARGEM_QR = 3 * mm


def desenhar_qr(pdf: Canvas, imagem: ImageReader, x: float, y: float, lado: float) -> None:
    """QR Code de `lado` com o canto inferior esquerdo em `x`, `y` e a margem clara em volta."""
    fundo_branco(pdf, x - MARGEM_QR, y - MARGEM_QR, lado + 2 * MARGEM_QR, lado + 2 * MARGEM_QR)
    pdf.drawImage(imagem, x, y, width=lado, height=lado, mask="auto")
