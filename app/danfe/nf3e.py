"""DANF3E — representação impressa da NF3e (modelo 66) a partir do XML guardado.

Campos: MOC NF3e 1.00a, Anexo II (Manual de Especificações Técnicas do DANF3E), divisões obrigatórias:

- I (2.2) emitente: razão social, CNPJ com máscara, endereço sem país e o texto "Documento Auxiliar da Nota
  Fiscal de Energia Elétrica Eletrônica";
- II (2.3) destinatário e acessante: nome, documento, endereço, número do cliente (`idAcesso`), vencimento,
  total a pagar (`vNF`; ao lado, o `vTotDFe` com o IBS e a CBS por fora, quando difere), referência (`CompetFat`), classe, fase, leituras anterior e atual, próxima leitura e
  dias faturados (das datas da medição);
- III (2.4) número, série, emissão em dd/mm/aaaa, número da fatura, "Consulte pela Chave de Acesso em" com o
  endereço do QR Code, a chave em 11 blocos de 4, "Protocolo de autorização:" com data e hora e o QR Code do
  `qrCodNF3e` (25 mm);
- IV (2.5) itens com unidade, quantidade, preço unitário, valor, PIS/COFINS, base, alíquota e ICMS (ICMS + FCP),
  e a linha TOTAL; "(Devolução)" na descrição do item com `indDevolucao`; o item de dedução e o de devolução saem com o sinal
  que levam no total (Anexo I, observação geral do grupo totais);
- V (2.6) tributos com base, alíquota e valor (PIS, COFINS, IBS e CBS);
- VIII (2.7) `infAdFisco` e, em homologação, o texto "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO", travessão, "SEM VALOR FISCAL";
  em contingência off-line sem protocolo, "EMITIDO EM CONTINGÊNCIA" e "Pendente de autorização", em destaque e na
  Divisão III no lugar do protocolo;
- IX (2.8) `infCpl`; X/XI (2.9 e 2.10) o histórico de faturamento do `gANEEL`.

**Todo campo sai do XML**: o que não estiver nele imprime vazio. Posições e medidas não são reguladas pelo
anexo (2.3, 2.4: "Não estão reguladas as posições"); os leiautes de exemplo do anexo são só figuras.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from lxml import etree
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe import base
from app.danfe.comum import (
    TEXTOS_CONTINGENCIA_FATURA,
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    data_hora_completa,
    desenhar_avisos,
    fatura_em_contingencia,
    protocolo_com_data,
    qr_para_imagem,
    sem_residuo,
)
from app.danfe.formatos import LIMITE_REPETIDO, como_veio, exigir_decimal, moeda
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.pagina import ESCURO, Folhas, duas_passadas
from app.nf3e import ErroNF3e, ler_xml
from notasbr.cadastros import formatar_cnpj, formatar_cpf

NS = "http://www.portalfiscal.inf.br/nf3e"
TITULO = "Documento Auxiliar da Nota Fiscal de Energia Elétrica Eletrônica"
FASES = {"1": "Monofásico", "2": "Bifásico", "3": "Trifásico"}
#: Grupos de ICMS do `TImp` (`ICMS00` ... `ICMS90`); a outra escolha do leiaute é `indSemCST` (sem ICMS).
_GRUPO_ICMS = re.compile(r"ICMS[0-9]{2}")


def _dia(valor: str, campo: str) -> date:
    try:
        return date.fromisoformat(valor)
    except ValueError as exc:
        raise base.ErroRepresentacao(
            f"{campo} ausente ou inválido no XML: {como_veio(valor)!r}"
        ) from exc


def _br(valor: Decimal) -> str:
    """Separadores brasileiros, com as casas do XML (preço unitário e quantidade)."""
    return format(valor, ",f").replace(",", "X").replace(".", ",").replace("X", ".")


#: Máscara por campo do `dest`; `idOutros` (estrangeiro) sai como veio.
_MASCARAS = {"CNPJ": formatar_cnpj, "CPF": formatar_cpf}


def _data(valor: str) -> str:
    return f"{valor[8:10]}/{valor[5:7]}/{valor[:4]}" if len(valor) >= 10 else valor


class _Leitor:
    """Atalhos de leitura com o namespace da NF3e."""

    def __init__(self, raiz: etree._Element) -> None:
        self.raiz = raiz

    def t(self, caminho: str, de: etree._Element | None = None) -> str:
        alvo = self.raiz if de is None else de
        return (alvo.findtext(caminho, namespaces={"n": NS}) or "").strip()

    def todos(self, caminho: str, de: etree._Element | None = None) -> list[etree._Element]:
        alvo = self.raiz if de is None else de
        return alvo.findall(caminho, namespaces={"n": NS})


def _documento(raiz: etree._Element) -> etree._Element:
    nf3e = raiz if etree.QName(raiz).localname == "NF3e" else raiz.find(f"{{{NS}}}NF3e")
    if nf3e is None or nf3e.find(f"{{{NS}}}infNF3e") is None:
        raise base.ErroRepresentacao("o XML não é de NF3e: esperado nf3eProc ou NF3e com infNF3e")
    return nf3e


def _endereco(x: _Leitor, grupo: str) -> str:
    partes = [x.t(f"n:infNF3e/{grupo}/n:{campo}") for campo in ("xLgr", "nro", "xBairro")]
    cidade = f"{x.t(f'n:infNF3e/{grupo}/n:xMun')}/{x.t(f'n:infNF3e/{grupo}/n:UF')}"
    return ", ".join([*(p for p in partes if p), cidade, f"CEP {x.t(f'n:infNF3e/{grupo}/n:CEP')}"])


def _sinal(x: _Leitor, prod: etree._Element) -> int:
    """Anexo I, observação geral do grupo totais: `cClass` de dedução e `indDevolucao` multiplicam por -1."""
    deducao = -1 if x.t("n:cClass", prod).startswith("5") else 1
    return -deducao if x.t("n:indDevolucao", prod) else deducao


def _prod_e_imposto(det: etree._Element) -> tuple[etree._Element, etree._Element]:
    prod = det.find(f"{{{NS}}}detItem/{{{NS}}}prod")
    imposto = det.find(f"{{{NS}}}detItem/{{{NS}}}imposto")
    if prod is None or imposto is None:
        raise base.ErroRepresentacao("item da NF3e sem detItem/prod ou detItem/imposto")
    return prod, imposto


def _item(x: _Leitor, det: etree._Element) -> tuple[str, str, dict[str, Decimal]]:
    """Linha do item (Divisão IV) e as parcelas, com o sinal do item, que entram na linha TOTAL."""
    prod, imposto = _prod_e_imposto(det)
    # Pelo nome: `indSemCST` (sem ICMS) deixa base, alíquota e valor zerados.
    icms = next(
        (
            g
            for g in imposto.iterchildren(f"{{{NS}}}*")
            if _GRUPO_ICMS.fullmatch(etree.QName(g).localname)
        ),
        etree.Element(f"{{{NS}}}indSemCST"),
    )
    sinal = _sinal(x, prod)
    descricao = x.t("n:xProd", prod) + (" (Devolução)" if x.t("n:indDevolucao", prod) else "")
    efetivos = [x.t("n:PISEfet/n:vPISEfet", imposto), x.t("n:COFINSEfet/n:vCOFINSEfet", imposto)]
    if not any(efetivos):
        # 2.5: "É facultado à Distribuidora a apresentação dos valores dessas contribuições de forma
        # separada"; sem os efetivos no XML, o quadro mostra PIS e COFINS do item.
        efetivos = [x.t("n:PIS/n:vPIS", imposto), x.t("n:COFINS/n:vCOFINS", imposto)]
    pis, cofins = (sinal * exigir_decimal(v or "0", "PIS/COFINS") for v in efetivos)
    # Opcionais no grupo (ICMS40 não tem base; FCP é opcional): ausente é zero, não erro.
    v_icms, v_fcp = (
        sinal * exigir_decimal(x.t(f"n:{t}", icms) or "0", t) for t in ("vICMS", "vFCP")
    )
    aliquota = sum(
        (exigir_decimal(x.t(f"n:{t}", icms) or "0", t) for t in ("pICMS", "pFCP")), Decimal(0)
    )
    valor = sinal * exigir_decimal(x.t("n:vProd", prod), "vProd")
    base_icms = sinal * exigir_decimal(x.t("n:vBC", icms) or "0", "vBC")
    linha = " | ".join(
        (
            f"un. {x.t('n:uMed', prod)}",
            f"qtd. {_br(exigir_decimal(x.t('n:qFaturada', prod), 'qFaturada'))}",
            f"preço unit. R$ {_br(exigir_decimal(x.t('n:vItem', prod), 'vItem'))}",
            f"valor R$ {moeda(valor)}",
            f"PIS/COFINS R$ {moeda(pis + cofins)}",
            f"BC ICMS R$ {moeda(base_icms)}",
            f"alíq. {aliquota}%",
            f"ICMS R$ {moeda(v_icms + v_fcp)}",
        )
    )
    parcelas = {"vProd": valor, "PIS": pis, "COFINS": cofins, "vICMS": v_icms, "vFCP": v_fcp}
    return descricao, linha, parcelas


def _tributos(x: _Leitor) -> list[tuple[str, str]]:
    """Divisão V: base, alíquota e valor de cada tributo, somados dos itens com o sinal de cada um."""
    linhas: list[tuple[str, str]] = []
    itens = [
        (_sinal(x, prod), imposto)
        for prod, imposto in map(_prod_e_imposto, x.todos("n:infNF3e/n:NFdet/n:det"))
    ]
    for nome, grupo, aliquota in (
        ("PIS", "PIS", "pPIS"),
        ("COFINS", "COFINS", "pCOFINS"),
    ):
        grupos = [(s, g) for s, imposto in itens for g in x.todos(f"n:{grupo}", imposto)]
        if grupos:
            base_calc = sum(
                (s * exigir_decimal(x.t("n:vBC", g), f"{grupo}/vBC") for s, g in grupos), Decimal(0)
            )
            valor = sum(
                (s * exigir_decimal(x.t(f"n:v{grupo}", g), f"{grupo}/v{grupo}") for s, g in grupos),
                Decimal(0),
            )
            aliquotas = sorted({x.t(f"n:{aliquota}", g) for _, g in grupos})
            linhas.append(
                (
                    nome,
                    f"base R$ {moeda(base_calc)} | alíq. {', '.join(aliquotas)}% | "
                    f"valor R$ {moeda(sem_residuo(valor))}",
                )
            )
    for nome, caminho in (
        ("IBS UF", "n:infNF3e/n:total/n:IBSCBSTot/n:gIBS/n:gIBSUF/n:vIBSUF"),
        ("IBS Mun", "n:infNF3e/n:total/n:IBSCBSTot/n:gIBS/n:gIBSMun/n:vIBSMun"),
        ("CBS", "n:infNF3e/n:total/n:IBSCBSTot/n:gCBS/n:vCBS"),
    ):
        valor_trib = x.t(caminho)
        if valor_trib:
            base_ibs = exigir_decimal(x.t("n:infNF3e/n:total/n:IBSCBSTot/n:vBCIBSCBS"), "vBCIBSCBS")
            linhas.append(
                (
                    nome,
                    f"base R$ {moeda(base_ibs)} | valor R$ {moeda(exigir_decimal(valor_trib, nome))}",
                )
            )
    return linhas


def _total_com_ibs_cbs(x: _Leitor, total_nf: Decimal) -> list[tuple[str, str]]:
    """`vTotDFe` quando difere do `vNF`: desde 01/03/2027 ele soma o IBS e a CBS, cobrados por fora (NT 2027.001 §5).

    O Anexo II manda `vNF` no "Total a Pagar" e nenhuma nota trata do DANF3E: aquele campo não muda, e este sai ao lado.
    """
    informado = x.t("n:infNF3e/n:total/n:vTotDFe")
    if not informado or (total := exigir_decimal(informado, "vTotDFe")) == total_nf:
        return []
    ibs, cbs = (
        moeda(exigir_decimal(x.t(f"n:infNF3e/n:total/n:IBSCBSTot/{caminho}") or "0", caminho))
        for caminho in ("n:gIBS/n:vIBS", "n:gCBS/n:vCBS")
    )
    return [
        ("Total do documento com IBS e CBS", f"R$ {moeda(total)} (IBS R$ {ibs} | CBS R$ {cbs})")
    ]


def _historico(x: _Leitor) -> list[tuple[str, str]]:
    linhas = []
    for hist in x.todos("n:infNF3e/n:gANEEL/n:gHistFat"):
        meses = "; ".join(
            f"{x.t('n:CompetFat', g)[4:]}/{x.t('n:CompetFat', g)[:4]} {x.t('n:vFat', g)} "
            f"({x.t('n:qtdDias', g)} dias)"
            for g in x.todos("n:gGrandFat", hist)
        )
        linhas.append((x.t("n:xGrandFat", hist), meses))
    return linhas


def _desenhar_danf3e(xml: bytes) -> bytes:
    """PDF do DANF3E a partir do `nf3eProc` (com protocolo) ou da `NF3e` assinada (sai com a marca)."""
    try:
        raiz = ler_xml(xml)
    except ErroNF3e as exc:
        raise base.ErroRepresentacao(f"XML da NF3e ilegível: {exc}") from exc
    nf3e = _documento(raiz)
    x = _Leitor(nf3e)
    prot = raiz.find(f".//{{{NS}}}protNF3e/{{{NS}}}infProt")
    protocolo = x.t("n:nProt", prot) if prot is not None else ""
    status = x.t("n:cStat", prot) if prot is not None else ""
    data_aut = data_hora_completa(x.t("n:dhRecbto", prot)) if prot is not None else ""
    chave = (nf3e.find(f"{{{NS}}}infNF3e").get("Id") or "").removeprefix("NF3e")
    qrcode = x.t("n:infNF3eSupl/n:qrCodNF3e")
    tipo_emissao = x.t("n:infNF3e/n:ide/n:tpEmis")
    avisos = avisos_sem_valor_fiscal(
        "nf3e", x.t("n:infNF3e/n:ide/n:tpAmb"), protocolo, tipo_emissao=tipo_emissao, status=status
    )
    linha_protocolo = ("Protocolo de autorização:", protocolo_com_data(protocolo, data_aut))
    if fatura_em_contingencia("nf3e", tipo_emissao, protocolo):
        destaque, pendente = TEXTOS_CONTINGENCIA_FATURA["nf3e"]
        linha_protocolo = (destaque, pendente)

    itens = [_item(x, det) for det in x.todos("n:infNF3e/n:NFdet/n:det")]
    medicoes = x.todos("n:infNF3e/n:gMed")
    leituras = "; ".join(
        f"medidor {x.t('n:idMedidor', m)}: anterior {_data(x.t('n:dMedAnt', m))}, "
        f"atual {_data(x.t('n:dMedAtu', m))}"
        for m in medicoes
    )
    dias = ""
    if medicoes:
        anterior = _dia(x.t("n:dMedAnt", medicoes[0]), "gMed/dMedAnt")
        atual = _dia(x.t("n:dMedAtu", medicoes[0]), "gMed/dMedAtu")
        dias = str((atual - anterior).days)
    competencia = x.t("n:infNF3e/n:gFat/n:CompetFat")
    identificado = next(
        (
            (campo, valor)
            for campo in ("CNPJ", "CPF", "idOutros")
            if (valor := x.t(f"n:infNF3e/n:dest/n:{campo}"))
        ),
        None,
    )
    if identificado is None:
        raise base.ErroRepresentacao("destinatário sem CNPJ, CPF ou idOutros no XML")
    campo_dest, valor_dest = identificado
    documento_dest = _MASCARAS.get(campo_dest, str)(valor_dest)
    total_nf = exigir_decimal(x.t("n:infNF3e/n:total/n:vNF"), "vNF")
    total_dfe = _total_com_ibs_cbs(x, total_nf)
    imagem = qr_para_imagem(qrcode)
    if imagem is None:
        raise base.ErroRepresentacao("NF3e sem qrCodNF3e: o QR Code é obrigatório no DANF3E (2.4)")

    # O que se repete em cada folha sai limitado (`app.danfe.formatos.para_repetir`).
    emitente = x.t("n:infNF3e/n:emit/n:xNome")[:LIMITE_REPETIDO]
    cnpj_emitente = formatar_cnpj(x.t("n:infNF3e/n:emit/n:CNPJ")[:LIMITE_REPETIDO])
    endereco_emitente = _endereco(x, "n:emit/n:enderEmit")[:LIMITE_REPETIDO]
    chave_no_rodape = chave_em_blocos(chave[:LIMITE_REPETIDO])

    def cabecalho(folhas: Folhas) -> float:
        pdf = folhas.pdf
        topo = folhas.altura - folhas.margem
        pdf.setFillColor(ESCURO)
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(folhas.margem, topo - 5 * mm, emitente)
        pdf.setFont("Helvetica", 7.5)
        pdf.drawString(folhas.margem, topo - 9 * mm, f"CNPJ {cnpj_emitente}")
        pdf.drawString(folhas.margem, topo - 12.5 * mm, endereco_emitente)
        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(folhas.margem, topo - 16.5 * mm, TITULO)
        pdf.setFont("Helvetica", 7.5)
        pdf.drawRightString(
            folhas.largura - folhas.margem, topo - 5 * mm, f"FOLHA {folhas.folha}/{folhas.total}"
        )
        y = desenhar_avisos(
            pdf,
            avisos,
            x_inicio=ZONA_AVISO_PAISAGEM[0],
            x_fim=ZONA_AVISO_PAISAGEM[1],
            y=topo - 5 * mm,
        )
        return min(topo - 21 * mm, y - 2 * mm)

    def rodape(folhas: Folhas) -> None:
        folhas.pdf.setFont("Helvetica", 6)
        folhas.pdf.drawString(folhas.margem, 6 * mm, f"Chave de acesso {chave_no_rodape}")

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        folhas = Folhas(pdf, total=total, cabecalho=cabecalho, rodape=rodape)
        folhas.bloco(
            "DESTINATÁRIO E ACESSANTE",
            [
                ("Nome", x.t("n:infNF3e/n:dest/n:xNome")),
                ("Nome 2", x.t("n:infNF3e/n:dest/n:xNomeAdicional")),
                ("CNPJ/CPF/idOutros", documento_dest),
                ("Endereço", _endereco(x, "n:dest/n:enderDest")),
                ("Nro. do cliente", x.t("n:infNF3e/n:acessante/n:idAcesso")),
                ("Vencimento", _data(x.t("n:infNF3e/n:gFat/n:dVencFat"))),
                ("Total a pagar", f"R$ {moeda(total_nf)}"),
                *total_dfe,
                ("Referência", f"{competencia[4:]}/{competencia[:4]}"),
                ("Classificação", x.t("n:infNF3e/n:acessante/n:tpClasse")),
                (
                    "Fase/Tipo fornecimento",
                    FASES.get(x.t("n:infNF3e/n:acessante/n:tpFase"), ""),
                ),
                ("Leituras", leituras),
                ("Próxima leitura prevista", _data(x.t("n:infNF3e/n:gFat/n:dProxLeitura"))),
                ("Dias faturados", dias),
            ],
        )
        consulta = qrcode.split("?", 1)[0]
        folhas.bloco(
            "IDENTIFICAÇÃO DA NF3e",
            [
                (
                    "Número / Série",
                    f"{x.t('n:infNF3e/n:ide/n:nNF')} / {x.t('n:infNF3e/n:ide/n:serie')}",
                ),
                ("Data de emissão", _data(x.t("n:infNF3e/n:ide/n:dhEmi"))),
                ("Número da fatura", x.t("n:infNF3e/n:gFat/n:nFat")),
                ("Consulte pela Chave de Acesso em", consulta),
                ("Chave de acesso", chave_em_blocos(chave)),
                linha_protocolo,
            ],
        )
        folhas.imagem("QR CODE", imagem, lado=26 * mm)
        somas = {
            tag: sem_residuo(sum((parcelas[tag] for *_, parcelas in itens), Decimal(0)))
            for tag in ("vProd", "PIS", "COFINS", "vICMS", "vFCP")
        }
        folhas.bloco(
            "ITENS DA FATURA",
            [
                *((descricao, linha) for descricao, linha, *_ in itens),
                (
                    "TOTAL",
                    f"valor R$ {moeda(somas['vProd'])} | "
                    f"PIS/COFINS R$ {moeda(somas['PIS'] + somas['COFINS'])} | "
                    f"ICMS R$ {moeda(somas['vICMS'] + somas['vFCP'])}",
                ),
            ],
        )
        folhas.bloco("TRIBUTOS", _tributos(x))
        folhas.bloco(
            "ÁREA DE MENSAGEM FISCAL",
            [("Informações fiscais", x.t("n:infNF3e/n:infAdic/n:infAdFisco"))],
        )
        folhas.bloco(
            "MENSAGENS DE INTERESSE DO CONTRIBUINTE",
            [
                ("Informação", texto)
                for texto in (
                    (c.text or "").strip() for c in x.todos("n:infNF3e/n:infAdic/n:infCpl")
                )
            ],
        )
        folhas.bloco("HISTÓRICO DE FATURAMENTO (ANEEL)", _historico(x))
        return folhas.fechar()

    return duas_passadas(desenhar)


class Danf3e:
    tipo = base.TipoRepresentacao(documento="nf3e", formato="danf3e")

    def gerar(self, xml: bytes) -> bytes:
        return _desenhar_danf3e(xml)


base.registrar(Danf3e())


def gerar_danf3e(
    xml: bytes,
    *,
    simulacao: bool | None = None,
    situacao: SituacaoImpressa = SituacaoImpressa.VIGENTE,
) -> bytes:
    """DANF3E pelo catálogo de representações: data do PDF tirada do XML (bytes estáveis) e, no ambiente
    `simulacao` do contrato v2, a faixa da simulação no lugar do texto de homologação."""
    return base.gerar("nf3e", xml, formato="danf3e", simulacao=simulacao, situacao=situacao)


__all__ = ["TITULO", "Danf3e", "gerar_danf3e"]
