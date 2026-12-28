"""Cupom / DANFE NFC-e a partir do XML autorizado.

Formato: bobina de 80 mm, uma coluna, para impressora térmica — é como o cupom
sai no balcão. O DANFE NFC-e em A4 existe, mas o caso real de uso é a bobina.

O QR Code é gerado localmente com `segno` (Python puro) a partir do conteúdo de
`infNFeSupl/qrCode`, que é o que a SEFAZ devolve no XML autorizado. Se o XML não
trouxer `qrCode`, o cupom imprime o aviso em vez de inventar URL — URL de QR
errada leva o consumidor a consulta inválida.

[A VALIDAR] A composição do QR (versão, chave + CSC + hash) é feita pela SEFAZ;
este código só reproduz o que veio no XML. Quem gera o QR é o emissor.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.comum import (
    TEXTO_VIA_ESTABELECIMENTO,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    contingencia_atual,
    data_hora_completa,
    desenhar_avisos,
    desenhar_qr,
    em_contingencia_offline,
    epec_registrado,
    observacao_do_monofasico,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import decimal_do_xml, moeda, quebrar
from app.nfe.veredito import NS, ler_alertas
from notasbr.cadastros import formatar_documento
from notasbr.xml_util import local, parse_seguro, texto

LARGURA_BOBINA = 80 * mm
MARGEM = 4 * mm
ESCURO = colors.HexColor("#111111")
CINZA = colors.HexColor("#888888")


@dataclass(slots=True)
class ItemCupom:
    descricao: str = ""
    quantidade: str = ""
    unidade: str = ""
    valor_unitario: str = ""
    valor_total: str = ""


@dataclass(slots=True)
class DadosCupom:
    numero: str = ""
    serie: str = ""
    chave: str = ""
    emissao: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    #: `dhCont` e `xJust`: o DANFE do EPEC imprime o motivo e a hora da entrada em contingência (NT 2014.003
    #: §03.1a D); no off-line eles não são impressos (MOC 7.0 Anexo IV §3).
    contingencia_inicio: str = ""
    contingencia_motivo: str = ""
    emitente_nome: str = ""
    emitente_documento: str = ""
    #: "CNPJ" ou "CPF": o emitente pessoa física da NFC-e (NT 2023.002 v1.00 da NFC-e) não é CNPJ.
    emitente_rotulo: str = "CNPJ"
    emitente_endereco: str = ""
    consumidor_documento: str = ""
    consumidor_identificacao: str = ""
    consumidor_nome: str = ""
    consumidor_endereco: str = ""
    itens: list[ItemCupom] = field(default_factory=list)
    valor_produtos: str = ""
    valor_acrescimos: str = ""
    valor_desconto: str = ""
    valor_total: str = ""
    forma_pagamento: str = ""
    valor_pago: str = ""
    pagamentos: list[tuple[str, str]] = field(default_factory=list)
    troco: str = ""
    qr_code: str = ""
    url_consulta: str = ""
    informacoes_fisco: str = ""
    #: O `xMsg` da autorização com alerta (120), que a divisão VIII também recebe.
    alertas: list[str] = field(default_factory=list)
    informacoes_adicionais: str = ""
    ausentes: list[str] = field(default_factory=list)


FORMAS_PAGAMENTO = {
    "01": "Dinheiro",
    "02": "Cheque",
    "03": "Cartão de Crédito",
    "04": "Cartão de Débito",
    "05": "Crédito Loja",
    "10": "Vale Alimentação",
    "11": "Vale Refeição",
    "12": "Vale Presente",
    "13": "Vale Combustível",
    "15": "Boleto Bancário",
    "17": "PIX",
    "90": "Sem Pagamento",
    "99": "Outros",
}


def _procurar(raiz, *caminhos: str) -> str:
    for caminho in caminhos:
        atual = raiz
        achou = True
        for parte in caminho.split("/"):
            proximo = None
            for filho in atual:
                if local(filho.tag) == parte:
                    proximo = filho
                    break
            if proximo is None:
                achou = False
                break
            atual = proximo
        if achou:
            valor = texto(atual)
            if valor:
                return valor
    return ""


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})", valor)
    if not achado:
        return valor
    ano, mes, dia, hora, minuto = achado.groups()
    return f"{dia}/{mes}/{ano} {hora}:{minuto}"


def _documento(valor: str) -> str:
    return formatar_documento(valor)


def _procurar_qr_code(raiz) -> str:
    """QR Code do suplemento da NFC-e.

    `infNFeSupl` é irmão de `infNFe` dentro de `NFe`, mas há emissores que
    serializam de forma diferente. Em vez de fixar um caminho e falhar em
    silêncio, procura em ordem de preferência e, por último, qualquer `qrCode`.
    """
    direto = _procurar(raiz, "NFe/infNFeSupl/qrCode", "infNFeSupl/qrCode")
    if direto:
        return direto
    for elemento in raiz.iter():
        if local(elemento.tag) == "qrCode":
            valor = texto(elemento)
            if valor:
                return valor
    return ""


def _identificacao_do_consumidor(raiz) -> str:
    """Texto da divisão VI do DANFE NFC-e (manual 6.0, item 3.1.6), em caixa alta."""
    cnpj = _procurar(raiz, "NFe/infNFe/dest/CNPJ")
    cpf = _procurar(raiz, "NFe/infNFe/dest/CPF")
    estrangeiro = _procurar(raiz, "NFe/infNFe/dest/idEstrangeiro")
    if cnpj:
        return f"CONSUMIDOR CNPJ: {_documento(cnpj)}"
    if cpf:
        return f"CONSUMIDOR CPF: {_documento(cpf)}"
    if estrangeiro:
        return f"CONSUMIDOR Id. Estrangeiro: {estrangeiro}"
    return "CONSUMIDOR NÃO IDENTIFICADO"


def _acrescimos(raiz) -> str:
    """Frete, seguro e outras despesas somados (manual 6.0, item 3.1.3); vazio quando não há ou quando uma parcela não é
    número: soma parcial não sai."""
    parcelas = [
        decimal_do_xml(_procurar(raiz, f"NFe/infNFe/total/ICMSTot/{campo}") or "0")
        for campo in ("vFrete", "vSeg", "vOutro")
    ]
    total = sum((p for p in parcelas if p is not None), Decimal(0))
    return moeda(total) if None not in parcelas and total > 0 else ""


def _pagamentos(raiz) -> list[tuple[str, str]]:
    """Todas as formas de pagamento (`detPag`), cada uma com o seu valor pago."""
    formas = []
    for elemento in raiz.iter():
        if local(elemento.tag) != "detPag":
            continue
        tpag = _procurar(elemento, "tPag")
        formas.append((FORMAS_PAGAMENTO.get(tpag, tpag), moeda(_procurar(elemento, "vPag"))))
    return formas


def _endereco_do_consumidor(raiz) -> str:
    partes = [
        _procurar(raiz, f"NFe/infNFe/dest/enderDest/{campo}")
        for campo in ("xLgr", "nro", "xBairro", "xMun", "UF")
    ]
    return ", ".join(filter(None, partes))


def extrair_cupom(xml: bytes | str) -> DadosCupom:
    """Extrai os campos do cupom a partir do XML autorizado da NFC-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[3:] if identificador.startswith("NFe") else identificador
            break

    tpag = _procurar(raiz, "NFe/infNFe/pag/detPag/tPag")
    cupom = DadosCupom(
        numero=_procurar(raiz, "NFe/infNFe/ide/nNF"),
        serie=_procurar(raiz, "NFe/infNFe/ide/serie"),
        chave=chave,
        emissao=_data(_procurar(raiz, "NFe/infNFe/ide/dhEmi")),
        protocolo=_procurar(raiz, "protNFe/infProt/nProt"),
        status=_procurar(raiz, "protNFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protNFe/infProt/dhRecbto")),
        ambiente=_procurar(raiz, "NFe/infNFe/ide/tpAmb"),
        tipo_emissao=_procurar(raiz, "NFe/infNFe/ide/tpEmis"),
        contingencia_inicio=data_hora_completa(_procurar(raiz, "NFe/infNFe/ide/dhCont")),
        contingencia_motivo=_procurar(raiz, "NFe/infNFe/ide/xJust"),
        emitente_nome=_procurar(raiz, "NFe/infNFe/emit/xNome"),
        emitente_documento=_documento(
            _procurar(raiz, "NFe/infNFe/emit/CNPJ") or _procurar(raiz, "NFe/infNFe/emit/CPF")
        ),
        emitente_rotulo="CPF" if _procurar(raiz, "NFe/infNFe/emit/CPF") else "CNPJ",
        emitente_endereco=_procurar(raiz, "NFe/infNFe/emit/enderEmit/xLgr"),
        consumidor_documento=_documento(
            _procurar(raiz, "NFe/infNFe/dest/CNPJ") or _procurar(raiz, "NFe/infNFe/dest/CPF")
        ),
        consumidor_identificacao=_identificacao_do_consumidor(raiz),
        consumidor_nome=_procurar(raiz, "NFe/infNFe/dest/xNome"),
        consumidor_endereco=_endereco_do_consumidor(raiz),
        valor_produtos=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vProd")),
        valor_acrescimos=_acrescimos(raiz),
        valor_desconto=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vDesc")),
        valor_total=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vNF")),
        forma_pagamento=FORMAS_PAGAMENTO.get(tpag, tpag),
        valor_pago=moeda(_procurar(raiz, "NFe/infNFe/pag/detPag/vPag")),
        pagamentos=_pagamentos(raiz),
        troco=moeda(_procurar(raiz, "NFe/infNFe/pag/vTroco")),
        qr_code=_procurar_qr_code(raiz),
        url_consulta=_procurar(raiz, "NFe/infNFeSupl/urlChave", "infNFeSupl/urlChave"),
        informacoes_fisco=_procurar(raiz, "NFe/infNFe/infAdic/infAdFisco"),
        alertas=[
            alerta.mensagem for alerta in ler_alertas(raiz.find(f"{{{NS}}}protNFe/{{{NS}}}infProt"))
        ],
        informacoes_adicionais=" ".join(
            filter(
                None,
                (_procurar(raiz, "NFe/infNFe/infAdic/infCpl"), observacao_do_monofasico(raiz)),
            )
        ),
    )

    for det in raiz.iter():
        if local(det.tag) != "det":
            continue
        cupom.itens.append(
            ItemCupom(
                descricao=_procurar(det, "prod/xProd"),
                quantidade=_procurar(det, "prod/qCom"),
                unidade=_procurar(det, "prod/uCom"),
                valor_unitario=moeda(_procurar(det, "prod/vUnCom")),
                valor_total=moeda(_procurar(det, "prod/vProd")),
            )
        )

    obrigatorios = {
        "chave": cupom.chave,
        "numero": cupom.numero,
        "emitente_nome": cupom.emitente_nome,
        "valor_total": cupom.valor_total,
    }
    cupom.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return cupom


def _desenhar_cupom(pdf: canvas.Canvas, dados: DadosCupom, altura: float) -> float:
    """Desenha o cupom de cima para baixo e devolve o `y` final (para medir a altura exata)."""
    largura = LARGURA_BOBINA
    avisos = avisos_sem_valor_fiscal(
        "nfce",
        dados.ambiente,
        dados.protocolo,
        tipo_emissao=dados.tipo_emissao,
        status=dados.status,
    )
    pdf.setTitle(f"NFC-e {dados.numero}")
    y = altura - MARGEM

    def centralizado(texto_: str, tamanho: float = 7, negrito: bool = False) -> None:
        nonlocal y
        pdf.setFont("Helvetica-Bold" if negrito else "Helvetica", tamanho)
        pdf.setFillColor(ESCURO)
        pdf.drawCentredString(largura / 2, y, texto_[:70])
        y -= tamanho * 0.55 * mm

    def linha(texto_: str, tamanho: float = 6.6) -> None:
        """Linha à esquerda; o texto que não cabe na bobina quebra, nunca é cortado."""
        nonlocal y
        pdf.setFont("Helvetica", tamanho)
        pdf.setFillColor(ESCURO)
        for parte in quebrar(texto_, "Helvetica", tamanho, largura - 2 * MARGEM) or [""]:
            pdf.drawString(MARGEM, y, parte)
            y -= tamanho * 0.55 * mm

    def par(esquerda: str, direita: str, tamanho: float = 6.6, limite: int = 18) -> None:
        nonlocal y
        pdf.setFont("Helvetica", tamanho)
        pdf.setFillColor(ESCURO)
        pdf.drawString(MARGEM, y, esquerda[:52])
        pdf.drawRightString(largura - MARGEM, y, direita[:limite])
        y -= tamanho * 0.55 * mm

    def separador() -> None:
        nonlocal y
        pdf.setStrokeColor(CINZA)
        pdf.setDash(1, 1)
        pdf.line(MARGEM, y + 1 * mm, largura - MARGEM, y + 1 * mm)
        pdf.setDash()
        y -= 3 * mm

    def avisar(linhas: list[str]) -> None:
        nonlocal y
        y = desenhar_avisos(
            pdf,
            linhas,
            x_inicio=MARGEM,
            x_fim=largura - MARGEM,
            y=y - 1 * mm,
            tamanho_maximo=8,
            entrelinha=3.5 * mm,
        )

    centralizado("DANFE NFC-e", 9, negrito=True)
    centralizado("Documento Auxiliar da Nota Fiscal de Consumidor Eletrônica", 5.6)
    y -= 2 * mm

    centralizado(dados.emitente_nome or "—", 8, negrito=True)
    centralizado(f"{dados.emitente_rotulo} {dados.emitente_documento}", 6)
    if dados.emitente_endereco:
        centralizado(dados.emitente_endereco, 5.6)
    # Homologação, documento sem protocolo, contingência ou uso não autorizado: logo abaixo do
    # cabeçalho (divisão I).
    avisar(avisos)
    separador()

    for item in dados.itens:
        linha(item.descricao, 6.8)
        par(
            f"  {item.quantidade} {item.unidade} x {item.valor_unitario}",
            item.valor_total,
            6.4,
        )
    separador()

    par("Qtde. total de itens", str(len(dados.itens)))
    par("VALOR PRODUTOS", dados.valor_produtos or "—")
    if dados.valor_acrescimos:
        par("ACRÉSCIMOS (frete, seguro, outras desp.)", dados.valor_acrescimos)
    if dados.valor_desconto and dados.valor_desconto not in ("0,00", ""):
        par("DESCONTO", dados.valor_desconto)
    if dados.valor_acrescimos or dados.valor_desconto not in ("0,00", ""):
        par("VALOR A PAGAR R$", dados.valor_total)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.setFillColor(ESCURO)
    pdf.drawString(MARGEM, y, "TOTAL")
    pdf.drawRightString(largura - MARGEM, y, f"R$ {dados.valor_total}")
    y -= 6 * mm

    for forma, valor in dados.pagamentos or [(dados.forma_pagamento, dados.valor_pago)]:
        if forma:
            par(f"PAGAMENTO ({forma})", valor or dados.valor_total)
    if dados.troco:
        par("TROCO", dados.troco)
    separador()

    # Divisão IV: consulta pela chave de acesso; a URL é a do XML (`infNFeSupl/urlChave`).
    centralizado("Consulte pela Chave de Acesso em", 5.6)
    linha(dados.url_consulta or "endereço de consulta não informado no XML autorizado", 5.6)
    centralizado("CHAVE DE ACESSO", 5.6)
    # Onze blocos de quatro dígitos, uma linha só (manual 6.0, 3.1.4).
    centralizado(chave_em_blocos(dados.chave), 5.6)
    separador()

    # Divisão V: QR Code, gerado do conteúdo exato de `infNFeSupl/qrCode`.
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        tamanho_qr = 26 * mm
        desenhar_qr(pdf, qr, (largura - tamanho_qr) / 2, y - tamanho_qr, tamanho_qr)
        y -= tamanho_qr + 3 * mm
    else:
        centralizado("QR Code não presente no XML autorizado", 6, negrito=True)
        centralizado("consulte pelo endereço da SEFAZ e pela chave acima", 5.6)
        y -= 1 * mm

    # Divisão VI: consumidor (item 3.1.6); nome e endereço entram quando o XML os traz.
    linha(dados.consumidor_identificacao, 6.6)
    if dados.consumidor_nome:
        linha(dados.consumidor_nome, 6.2)
    if dados.consumidor_endereco:
        linha(dados.consumidor_endereco, 6.2)
    y -= 1 * mm

    # Divisão VII: identificação e protocolo de autorização (item 3.1.7).
    par("NFC-e número", dados.numero or "—")
    par("Série", dados.serie or "—")
    contingencia = em_contingencia_offline("nfce", dados.tipo_emissao, dados.protocolo)
    if contingencia and contingencia_atual().via_estabelecimento:
        # 2ª via da contingência: "ao lado da data e hora da emissão" (DANFE NFC-e 6.0, item 3.1.8).
        par(f"Emissão {dados.emissao or '—'}", TEXTO_VIA_ESTABELECIMENTO, limite=24)
    else:
        par("Emissão", dados.emissao or "—")
    if contingencia:
        # Em contingência a mensagem se repete abaixo da identificação e o protocolo some.
        avisar(avisos[-2:])
    if epec_registrado("nfce", dados.tipo_emissao, dados.protocolo):
        # NT 2014.003 §03.1a D: protocolo do EPEC, motivo e hora da entrada em contingência.
        epec = contingencia_atual()
        linha(f"Protocolo do EPEC: {protocolo_com_data(epec.epec_protocolo, epec.epec_data)}")
        linha(f"Entrada em contingência: {dados.contingencia_inicio or '—'}")
        linha(f"Motivo: {dados.contingencia_motivo or '—'}")
    if dados.protocolo:
        linha(
            "Protocolo de autorização: "
            + protocolo_com_data(dados.protocolo, dados.data_autorizacao)
        )
    y -= 1 * mm

    # Divisão VIII: área de mensagem fiscal (`infAdFisco` e o `xMsg` do retorno; manual do DANFE NFC-e v6.0, item 3.1.8).
    mensagens = [*filter(None, [dados.informacoes_fisco]), *dados.alertas]
    if mensagens:
        separador()
    for mensagem in mensagens:
        linha(mensagem, 5.6)

    if dados.informacoes_adicionais:
        separador()
        linha(dados.informacoes_adicionais, 5.6)

    y -= 2 * mm
    centralizado("Tributos aproximados conforme Lei 12.741/2012: vide XML autorizado", 5)
    centralizado("open_notas_br — o XML autorizado prevalece sobre este cupom", 5)
    if dados.ausentes:
        centralizado(f"Campos ausentes no XML: {', '.join(dados.ausentes)}", 4.6)
    return y


def gerar_cupom(dados: DadosCupom) -> bytes:
    """Gera o cupom em PDF, largura de bobina de 80 mm e altura exata do conteúdo.

    A altura só se conhece depois de desenhar: a primeira passada, numa folha altíssima, mede; a
    segunda desenha na altura medida.
    """
    folha_de_medida = 5000 * mm
    y_final = _desenhar_cupom(
        novo_canvas(BytesIO(), pagesize=(LARGURA_BOBINA, folha_de_medida)), dados, folha_de_medida
    )
    altura = max(120 * mm, folha_de_medida - y_final + MARGEM)
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=(LARGURA_BOBINA, altura))
    _desenhar_cupom(pdf, dados, altura)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
