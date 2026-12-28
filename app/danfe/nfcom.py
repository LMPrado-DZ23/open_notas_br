"""DANFE-COM — documento auxiliar da NFCom, gerado do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: MOC NFCom, Anexo II, v1.00 (`sources/oficiais/nfcom-2026-12-13/MOC_NFCOM_Anexo-II_DANFE-COM_v1.00.pdf`).
O anexo **não regula posições** (§2.1.2, §2.1.3, §2.1.5); regula o conteúdo de cada divisão, e é isso que sai aqui,
de cima para baixo:

- Divisão I (§2.1.1): razão social, CNPJ com máscara, IE, endereço sem país e o texto do documento auxiliar;
- Divisão II (§2.1.2): nome e CNPJ/CPF/idOutros do destinatário, endereço, número do cliente (`iCodAssinante`),
  vencimento (`gFat/dVencFat`), total em reais (`vNF`), referência (`gFat/CompetFat`) e telefone principal;
- Divisão III (§2.1.3): número, série, data de emissão (dd/mm/aaaa), "Protocolo de autorização:" com data e hora,
  "Consulte pela Chave de Acesso em" e a chave em 11 blocos de 4, e o QR Code de `infNFComSupl/qrCodNFCom`; na
  contingência off-line (`tpEmis` 2) ainda sem protocolo, "EMITIDO EM CONTINGÊNCIA" e "Pendente de autorização"
  em duas linhas no lugar do protocolo (`dhCont` e `xJust` não são impressos, Visão Geral §11.1);
- Divisão IV (§2.1.4): itens (descrição, unidade, quantidade, preço unitário, valor, PIS/COFINS, base do ICMS,
  alíquota pICMS + pFCP e ICMS + FCP), com o sinal do item (`cClass` de dedução e `indDevolucao` multiplicam por
  -1, Anexo I, observação geral do grupo de totais) e "(Devolução)" quando houver `indDevolucao`, e a linha "TOTAL";
- Divisão V (§2.1.5): PIS, COFINS, FUST e FUNTTEL com base, alíquota e valor;
- Divisão VI (§2.1.6): `infAdFisco` e, em homologação, "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO, travessão, SEM VALOR FISCAL";
- Divisão VII (§2.1.7): `infCpl`.

Referências a outros documentos (`gSub` da NFCom de substituição e `chNFComAnt`/`nItemAnt` do item de ajuste): o
Anexo II não prevê campo para elas. Saem em um quadro próprio, "REFERÊNCIA A OUTRO DOCUMENTO", logo depois da
identificação, só quando o XML as traz: acréscimo do motor, sem posição regulada pela fonte (ADR 0019).

A Divisão VIII é livre do emitente (boleto, detalhamento de chamadas) e não sai do XML: não é impressa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    TEXTO_CONTINGENCIA_FATURA,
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
from app.danfe.pagina import ESCURO, Folhas, duas_passadas
from app.nfcom import MOTIVOS_DE_SUBSTITUICAO
from notasbr.xml_util import filhos, local, parse_seguro, primeiro, texto, texto_em

#: `uMed` (Anexo I, campo 97): 1 minuto, 2 MB, 3 GB, 4 unidade.
UNIDADES = {"1": "MIN", "2": "MB", "3": "GB", "4": "UN"}
TITULO = "Documento Auxiliar da Nota Fiscal Fatura de Serviços de Comunicação Eletrônica"


@dataclass(slots=True)
class ItemDanfeCom:
    descricao: str
    unidade: str
    quantidade: str
    unitario: str
    valor: str
    pis_cofins: str
    base_icms: str
    aliquota: str
    icms: str


@dataclass(slots=True)
class DadosDanfeCom:
    chave: str = ""
    numero: str = ""
    serie: str = ""
    emissao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    emitente_nome: str = ""
    emitente_cnpj: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    destinatario_nome: str = ""
    destinatario_documento: str = ""
    destinatario_endereco: str = ""
    codigo_assinante: str = ""
    telefone_principal: str = ""
    vencimento: str = ""
    referencia: str = ""
    total: str = ""
    #: `total_do_dfe`: só quando o total do DF-e difere do total do manual.
    total_dfe: list[tuple[str, str]] = field(default_factory=list)
    itens: list[ItemDanfeCom] = field(default_factory=list)
    impostos: list[tuple[str, str]] = field(default_factory=list)
    #: (rótulo, texto) das referências do `gSub` e dos itens com `chNFComAnt`.
    referencias: list[tuple[str, str]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    mensagem_contribuinte: str = ""
    qr_code: str = ""


def _valor(no, caminho: str) -> str:
    """Texto do caminho a partir de `no`; nó ou caminho ausente dá vazio, nunca um valor suposto."""
    return texto_em(no, caminho) or ""


def moeda(valor: str | Decimal, *, sinal: int = 1) -> str:
    """Vírgula nas casas decimais e ponto no milhar (Anexo II, §2.1.4 e §2.1.5)."""
    if valor == "":
        return ""
    # Zero de item de dedução sai sem sinal (-0,00 não é valor).
    numero = Decimal(valor) * sinal or Decimal(0)
    return f"{numero:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _cnpj_cpf(valor: str) -> str:
    if len(valor) == 14:
        return f"{valor[:2]}.{valor[2:5]}.{valor[5:8]}/{valor[8:12]}-{valor[12:]}"
    if len(valor) == 11:
        return f"{valor[:3]}.{valor[3:6]}.{valor[6:9]}-{valor[9:]}"
    return valor


def total_do_dfe(total) -> list[tuple[str, str]]:
    """IBS, CBS e total do DF-e, quando o `vTotDFe` difere do `vNF` que o Anexo II manda imprimir.

    Desde 01/03/2027 o `vTotDFe` soma o IBS e a CBS (NT 2027.001 v1.00 §8). Os Anexos II da NFCom (v1.00) e da NFAg
    (v1.02) mandam o `vNF` como total e nenhuma NT versionada trata do papel: o total do manual continua, e estes saem
    com rótulo próprio (docs/DECISOES.md).
    """
    v_tot = _valor(total, "vTotDFe")
    if v_tot == "" or Decimal(v_tot) == Decimal(_valor(total, "vNF") or 0):
        return []
    return [
        ("IBS (TOTAL)", moeda(_valor(total, "IBSCBSTot/gIBS/vIBS"))),
        ("CBS (TOTAL)", moeda(_valor(total, "IBSCBSTot/gCBS/vCBS"))),
        ("TOTAL DO DF-E (COM IBS E CBS)", moeda(v_tot)),
    ]


def _endereco(no) -> str:
    partes = [_valor(no, tag) for tag in ("xLgr", "nro", "xCpl", "xBairro")]
    cidade = " / ".join(filter(None, (_valor(no, "xMun"), _valor(no, "UF"))))
    return ", ".join(filter(None, [*partes, cidade, _valor(no, "CEP")]))


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", valor)
    return f"{achado[3]}/{achado[2]}/{achado[1]}" if achado else valor


def _sinal(prod) -> int:
    """Anexo I, observação geral do grupo de totais: o `cClass` de dedução e a devolução multiplicam o item por -1."""
    deducao = -1 if _valor(prod, "cClass").startswith("5") else 1
    return -deducao if _valor(prod, "indDevolucao") == "1" else deducao


def _item(det) -> tuple[ItemDanfeCom, dict[str, Decimal]]:
    prod = primeiro(det, "prod")
    imposto = primeiro(det, "imposto")
    # Sem grupo de ICMS (`indSemCST`), os campos do ICMS saem vazios/zero.
    icms = next(
        (
            g
            for g in (list(imposto) if imposto is not None else [])
            if local(g.tag).startswith("ICMS")
        ),
        imposto,
    )
    devolucao = _valor(prod, "indDevolucao") == "1"
    sinal = _sinal(prod)
    descricao = _valor(prod, "xProd") + (" (Devolução)" if devolucao else "")

    def ler(no, tag: str) -> Decimal:
        return Decimal(_valor(no, tag) or 0)

    parcelas = {
        "vProd": Decimal(_valor(prod, "vProd")) * sinal,
        "vPIS": ler(imposto, "PIS/vPIS") * sinal,
        "vCOFINS": ler(imposto, "COFINS/vCOFINS") * sinal,
        "vICMS": ler(icms, "vICMS") * sinal,
        "vFCP": ler(icms, "vFCP") * sinal,
    }
    aliquota = ler(icms, "pICMS") + ler(icms, "pFCP")
    base = _valor(icms, "vBC")
    item = ItemDanfeCom(
        descricao=descricao,
        unidade=UNIDADES.get(_valor(prod, "uMed"), _valor(prod, "uMed")),
        quantidade=_valor(prod, "qFaturada"),
        unitario=moeda(_valor(prod, "vItem")),
        valor=moeda(parcelas["vProd"]),
        pis_cofins=moeda(parcelas["vPIS"] + parcelas["vCOFINS"]),
        base_icms=moeda(base, sinal=sinal) if base else "",
        aliquota=f"{aliquota:.2f}".replace(".", ","),
        icms=moeda(parcelas["vICMS"] + parcelas["vFCP"]),
    )
    return item, parcelas


def _referencias(inf) -> list[tuple[str, str]]:
    """Substituição (`gSub`) e itens que referenciam NFCom anterior; vazio quando o XML não traz nenhum."""
    achadas: list[tuple[str, str]] = []
    grupo = primeiro(inf, "gSub")
    if grupo is not None:
        chave = _valor(grupo, "chNFCom")
        if chave:
            achadas.append(("NFCOM SUBSTITUÍDA", chave_em_blocos(chave)))
        else:
            papel = primeiro(grupo, "gNF")
            achadas.append(
                (
                    "NF EM PAPEL SUBSTITUÍDA",
                    f"modelo {_valor(papel, 'mod')} série {_valor(papel, 'serie')} "
                    f"nº {_valor(papel, 'nNF')} competência {_valor(papel, 'CompetEmis')} "
                    f"CNPJ {_cnpj_cpf(_valor(papel, 'CNPJ'))}",
                )
            )
        codigo = _valor(grupo, "motSub")
        achadas.append(
            ("MOTIVO DA SUBSTITUIÇÃO", f"{codigo} - {MOTIVOS_DE_SUBSTITUICAO.get(codigo, codigo)}")
        )
    for det in filhos(inf, "det"):
        anterior = det.get("chNFComAnt")
        if anterior:
            achadas.append(
                (
                    f"ITEM {det.get('nItem')} - NFCOM ANTERIOR",
                    f"{chave_em_blocos(anterior)} item {det.get('nItemAnt') or '-'}",
                )
            )
    return achadas


def extrair_danfecom(xml: bytes) -> DadosDanfeCom:
    """Campos do DANFE-COM a partir do `nfcomProc` ou da `NFCom` assinada."""
    raiz = parse_seguro(xml)
    nfcom = raiz if local(raiz.tag) == "NFCom" else primeiro(raiz, "NFCom")
    inf = primeiro(nfcom, "infNFCom")
    if inf is None:
        raise ErroRepresentacao("o XML não é uma NFCom (sem NFCom/infNFCom)")
    protocolo = next((no for no in raiz.iter() if local(no.tag) == "infProt"), None)
    emit, dest = primeiro(inf, "emit"), primeiro(inf, "dest")
    dados = DadosDanfeCom(
        chave=(inf.get("Id") or "").removeprefix("NFCom"),
        numero=_valor(inf, "ide/nNF"),
        serie=_valor(inf, "ide/serie"),
        emissao=_data(_valor(inf, "ide/dhEmi")),
        ambiente=_valor(inf, "ide/tpAmb"),
        tipo_emissao=_valor(inf, "ide/tpEmis"),
        protocolo=_valor(protocolo, "nProt"),
        status=_valor(protocolo, "cStat"),
        data_autorizacao=data_hora_completa(_valor(protocolo, "dhRecbto")),
        emitente_nome=_valor(emit, "xNome"),
        emitente_cnpj=_cnpj_cpf(_valor(emit, "CNPJ")),
        emitente_ie=_valor(emit, "IE"),
        emitente_endereco=_endereco(primeiro(emit, "enderEmit")),
        destinatario_nome=_valor(dest, "xNome"),
        # Máscara só para CNPJ e CPF: o `idOutros` (estrangeiro) sai como veio, qualquer que seja o tamanho.
        destinatario_documento=(
            _cnpj_cpf(_valor(dest, "CNPJ") or _valor(dest, "CPF")) or _valor(dest, "idOutros")
        ),
        destinatario_endereco=_endereco(primeiro(dest, "enderDest")),
        codigo_assinante=_valor(inf, "assinante/iCodAssinante"),
        telefone_principal=_valor(inf, "assinante/NroTermPrinc"),
        vencimento=_data(_valor(inf, "gFat/dVencFat")),
        referencia=_valor(inf, "gFat/CompetFat"),
        total=moeda(_valor(inf, "total/vNF")),
        total_dfe=total_do_dfe(primeiro(inf, "total")),
        referencias=_referencias(inf),
        mensagem_fiscal=_valor(inf, "infAdic/infAdFisco"),
        mensagem_contribuinte=" ".join(
            texto(no) or "" for no in filhos(primeiro(inf, "infAdic"), "infCpl")
        ),
        qr_code=_valor(nfcom, "infNFComSupl/qrCodNFCom"),
    )
    itens = [_item(det) for det in filhos(inf, "det")]
    dados.itens = [item for item, _ in itens]
    somas = {
        tag: sem_residuo(sum((parcelas[tag] for _, parcelas in itens), Decimal(0)))
        for tag in ("vProd", "vPIS", "vCOFINS", "vICMS", "vFCP")
    }
    #: tributo -> (base, valor, alíquotas), na ordem da Divisão V.
    tributos: dict[str, tuple[Decimal, Decimal, set[str]]] = {}
    for det in filhos(inf, "det"):
        sinal = _sinal(primeiro(det, "prod"))
        for nome in ("PIS", "COFINS", "FUST", "FUNTTEL"):
            for grupo in filhos(primeiro(det, "imposto"), nome):
                base, valor, aliquotas = tributos.get(nome, (Decimal(0), Decimal(0), set()))
                tributos[nome] = (
                    base + sinal * Decimal(_valor(grupo, "vBC")),
                    valor + sinal * Decimal(_valor(grupo, f"v{nome}")),
                    aliquotas | {_valor(grupo, f"p{nome}").replace(".", ",")},
                )
    dados.itens.append(
        ItemDanfeCom(
            "TOTAL",
            "",
            "",
            "",
            moeda(somas["vProd"]),
            moeda(somas["vPIS"] + somas["vCOFINS"]),
            "",
            "",
            moeda(somas["vICMS"] + somas["vFCP"]),
        )
    )
    dados.impostos = [
        (
            nome,
            f"base {moeda(base)}   alíquota {' / '.join(sorted(aliquotas))} %   valor {moeda(sem_residuo(valor))}",
        )
        for nome, (base, valor, aliquotas) in tributos.items()
    ]
    return dados


def _cabecalho(f: Folhas, dados: DadosDanfeCom) -> float:
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DANFE-COM")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(margem, y - 4 * mm, TITULO)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(f.largura - margem, y, f"NFCom {dados.numero}  Série {dados.serie}")
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(
        f.largura - margem, y - 4 * mm, f"Emissão {dados.emissao}   FL {f.folha}/{f.total}"
    )
    desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal(
            "nfcom",
            dados.ambiente,
            dados.protocolo,
            tipo_emissao=dados.tipo_emissao,
            status=dados.status,
        ),
        x_inicio=ZONA_AVISO_PAISAGEM[0],
        x_fim=ZONA_AVISO_PAISAGEM[1],
        y=y,
        tamanho_maximo=8,
    )
    return y - 10 * mm


def _rodape(f: Folhas, _dados: DadosDanfeCom) -> None:
    f.pdf.setFont("Helvetica", 5.8)
    f.pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado por open_notas_br a partir do XML (MOC NFCom, Anexo II v1.00); o XML autorizado prevalece.",
    )


def _quadros(f: Folhas, dados: DadosDanfeCom) -> None:
    f.bloco(
        "EMITENTE",
        [
            ("RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ", dados.emitente_cnpj),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("ENDEREÇO", dados.emitente_endereco),
        ],
    )
    f.bloco(
        "ASSINANTE / DESTINATÁRIO",
        [
            ("NOME", dados.destinatario_nome),
            ("CNPJ / CPF / OUTROS", dados.destinatario_documento),
            ("ENDEREÇO", dados.destinatario_endereco),
            ("NRO. DO CLIENTE", dados.codigo_assinante),
            ("TELEFONE PRINCIPAL", dados.telefone_principal),
            ("VENCIMENTO", dados.vencimento),
            ("REFERÊNCIA", dados.referencia),
            ("TOTAL EM REAIS", dados.total),
            *dados.total_dfe,
        ],
    )
    f.bloco(
        "IDENTIFICAÇÃO DA NFCOM",
        [
            ("NÚMERO / SÉRIE", f"{dados.numero} / {dados.serie}"),
            ("DATA DE EMISSÃO", dados.emissao),
            *(
                # Duas linhas no lugar do protocolo (Anexo II §2.1.3).
                [
                    ("PROTOCOLO DE AUTORIZAÇÃO:", TEXTO_CONTINGENCIA_FATURA[0]),
                    ("", TEXTO_CONTINGENCIA_FATURA[1]),
                ]
                if fatura_em_contingencia("nfcom", dados.tipo_emissao, dados.protocolo)
                else [
                    (
                        "PROTOCOLO DE AUTORIZAÇÃO:",
                        protocolo_com_data(dados.protocolo, dados.data_autorizacao)
                        or "sem protocolo no XML",
                    )
                ]
            ),
            ("CONSULTE PELA CHAVE DE ACESSO EM", dados.qr_code.split("?", 1)[0]),
            ("CHAVE DE ACESSO", chave_em_blocos(dados.chave)),
        ],
    )
    if dados.referencias:
        f.bloco("REFERÊNCIA A OUTRO DOCUMENTO", dados.referencias)
    f.bloco(
        "ITENS DA FATURA (UNID. / QUANT. / PREÇO UNIT. R$ / VALOR R$ / PIS/COFINS R$ / BASE CALC. ICMS / "
        "ALÍQUOTA / ICMS)",
        [
            (
                item.descricao,
                " / ".join(
                    (
                        item.unidade,
                        item.quantidade,
                        item.unitario,
                        item.valor,
                        item.pis_cofins,
                        item.base_icms,
                        item.aliquota,
                        item.icms,
                    )
                ),
            )
            for item in dados.itens
        ],
    )
    f.bloco(
        "TRIBUTOS", dados.impostos or [("TRIBUTOS", "nenhum grupo de PIS, COFINS, FUST ou FUNTTEL")]
    )
    f.bloco(
        "ÁREA DE MENSAGEM FISCAL",
        [
            ("INFORMAÇÕES FISCAIS", dados.mensagem_fiscal),
            *[
                ("AVISO", aviso)
                for aviso in avisos_sem_valor_fiscal(
                    "nfcom",
                    dados.ambiente,
                    dados.protocolo,
                    tipo_emissao=dados.tipo_emissao,
                    status=dados.status,
                )
            ],
        ],
    )
    if dados.mensagem_contribuinte:
        f.bloco(
            "MENSAGEM DE INTERESSE DO CONTRIBUINTE", [("INFORMAÇÕES", dados.mensagem_contribuinte)]
        )
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE", qr)


def gerar_danfecom(dados: DadosDanfeCom) -> bytes:
    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DANFE-COM {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, dados),
            rodape=lambda f: _rodape(f, dados),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = ["DadosDanfeCom", "extrair_danfecom", "gerar_danfecom", "moeda"]
