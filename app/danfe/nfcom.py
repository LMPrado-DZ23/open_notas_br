"""DANFE-COM — documento auxiliar da NFCom, gerado do XML (autorizado ou, sem prova, do assinado).

Este módulo lê o XML; `app.danfe.danfecom_desenho` desenha na disposição da figura do anexo.

Fonte do leiaute: MOC NFCom, Anexo II, v1.00 (`sources/oficiais/nfcom-2026-12-13/MOC_NFCOM_Anexo-II_DANFE-COM_v1.00.pdf`).
O anexo **não regula posições** (§2.1.2, §2.1.3, §2.1.5); regula o conteúdo de cada divisão:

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

Da Divisão VIII, livre do emitente, saem só os dados de cobrança que o XML traz (`gFat`: débito automático, código
de barras e Pix).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import chave_em_blocos, data_hora_completa, sem_residuo
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import (
    decimal_do_xml,
    exigir_decimal,
    mesmo_valor,
    moeda,
    quantia,
    sinal_do_item,
)
from app.nfcom import MOTIVOS_DE_SUBSTITUICAO
from notasbr.xml_util import filhos, local, parse_seguro, primeiro, texto, texto_em

#: `uMed` (Anexo I, campo 97): 1 minuto, 2 MB, 3 GB, 4 unidade.
UNIDADES = {"1": "MIN", "2": "MB", "3": "GB", "4": "UN"}
#: A letra é a da Divisão I (§2.1.1); a figura do Modelo I abrevia para "Nota Fiscal Fatura".
TITULO = "Documento Auxiliar da Nota Fiscal de Fatura de Serviços de Comunicação Eletrônica"
#: Divisão V, na ordem da figura.
TRIBUTOS = ("PIS", "COFINS", "FUST", "FUNTTEL")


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
    destinatario_ie: str = ""
    codigo_assinante: str = ""
    periodo: str = ""
    debito_automatico: str = ""
    codigo_de_barras: str = ""
    pix: str = ""
    #: (rótulo, valor) da tabela de totais da figura.
    totais: list[tuple[str, str]] = field(default_factory=list)
    telefone_principal: str = ""
    vencimento: str = ""
    referencia: str = ""
    total: str = ""
    itens: list[ItemDanfeCom] = field(default_factory=list)
    #: (tributo, base, alíquotas, valor), sempre os quatro da figura; sem o grupo no XML, em branco.
    impostos: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: (rótulo, texto) das referências do `gSub` e dos itens com `chNFComAnt`.
    referencias: list[tuple[str, str]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    mensagem_contribuinte: str = ""
    qr_code: str = ""


def _valor(no, caminho: str) -> str:
    """Texto do caminho a partir de `no`; nó ou caminho ausente dá vazio, nunca um valor suposto."""
    return texto_em(no, caminho) or ""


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
    if v_tot == "" or mesmo_valor(v_tot, _valor(total, "vNF") or "0"):
        return []
    return [
        ("IBS (TOTAL)", moeda(_valor(total, "IBSCBSTot/gIBS/vIBS"))),
        ("CBS (TOTAL)", moeda(_valor(total, "IBSCBSTot/gCBS/vCBS"))),
        ("TOTAL DO DF-E (COM IBS E CBS)", moeda(v_tot)),
    ]


def _fcp(total) -> list[tuple[str, str]]:
    """O FCP à parte quando houver: a coluna "VALOR ICMS" o soma ao ICMS (§2.6, faculdade de separar)."""
    valor = _valor(total, "ICMSTot/vFCP")
    if not decimal_do_xml(valor):
        return []
    return [("VALOR FCP", moeda(valor))]


def _totais(total) -> list[tuple[str, str]]:
    """A tabela de totais da figura. "VALOR ISENTO" não tem campo no XML e sai em branco."""

    def valor(tag: str) -> str:
        achado = _valor(total, tag)
        return moeda(achado) if achado else ""

    return [
        ("VALOR TOTAL NFF", valor("vNF")),
        ("TOTAL BASE DE CÁLCULO", valor("ICMSTot/vBC")),
        ("VALOR ICMS", valor("ICMSTot/vICMS")),
        *_fcp(total),
        ("VALOR ISENTO", ""),
        ("VALOR OUTROS", valor("vOutro")),
        *total_do_dfe(total),
    ]


def _endereco(no) -> str:
    partes = [_valor(no, tag) for tag in ("xLgr", "nro", "xCpl", "xBairro")]
    cidade = " / ".join(filter(None, (_valor(no, "xMun"), _valor(no, "UF"))))
    return ", ".join(filter(None, [*partes, cidade, formatar_cep(_valor(no, "CEP"))]))


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", valor)
    return f"{achado[3]}/{achado[2]}/{achado[1]}" if achado else valor


def _sinal(prod) -> int:
    """Anexo I, observação geral do grupo de totais: dedução e devolução entram com sinal negativo."""
    return sinal_do_item(_valor(prod, "cClass"), _valor(prod, "indDevolucao"))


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
        return exigir_decimal(_valor(no, tag) or "0", tag)

    parcelas = {
        "vProd": exigir_decimal(_valor(prod, "vProd"), "vProd") * sinal,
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
        quantidade=quantia(_valor(prod, "qFaturada")),
        unitario=quantia(_valor(prod, "vItem")),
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
        destinatario_ie=_valor(dest, "IE"),
        codigo_assinante=_valor(inf, "assinante/iCodAssinante"),
        periodo=" a ".join(
            filter(
                None, (_data(_valor(inf, f"gFat/{tag}")) for tag in ("dPerUsoIni", "dPerUsoFim"))
            )
        ),
        debito_automatico=_valor(inf, "gFat/codDebAuto"),
        codigo_de_barras=_valor(inf, "gFat/codBarras"),
        pix=_valor(inf, "gFat/gPIX/urlQRCodePIX"),
        totais=_totais(primeiro(inf, "total")),
        telefone_principal=_valor(inf, "assinante/NroTermPrinc"),
        vencimento=_data(_valor(inf, "gFat/dVencFat")),
        referencia=_valor(inf, "gFat/CompetFat"),
        total=moeda(_valor(inf, "total/vNF")),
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
        for nome in TRIBUTOS:
            for grupo in filhos(primeiro(det, "imposto"), nome):
                base, valor, aliquotas = tributos.get(nome, (Decimal(0), Decimal(0), set()))
                tributos[nome] = (
                    base + exigir_decimal(_valor(grupo, "vBC"), f"{nome}/vBC") * sinal,
                    valor + exigir_decimal(_valor(grupo, f"v{nome}"), f"{nome}/v{nome}") * sinal,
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
    for nome in TRIBUTOS:
        if nome in tributos:
            base, valor, aliquotas = tributos[nome]
            linha = (nome, moeda(base), " / ".join(sorted(aliquotas)), moeda(sem_residuo(valor)))
        else:
            linha = (nome, "", "", "")
        dados.impostos.append(linha)
    return dados


def gerar_danfecom(dados: DadosDanfeCom) -> bytes:
    from app.danfe.danfecom_desenho import desenhar_danfecom

    return desenhar_danfecom(dados)


__all__ = ["DadosDanfeCom", "extrair_danfecom", "gerar_danfecom", "moeda"]
