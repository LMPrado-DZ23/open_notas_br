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
anexo (2.3, 2.4: "Não estão reguladas as posições"); este módulo lê o XML e `app.danfe.danf3e_desenho` desenha na
disposição da figura "Modelo Retrato Alta Tensão" do anexo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from lxml import etree

from app.danfe import base
from app.danfe.comum import data_hora_completa, sem_residuo
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import (
    como_veio,
    competencia,
    exigir_decimal,
    moeda,
    quantia,
    separadores_br,
    sinal_do_item,
)
from app.danfe.marca_dagua import SituacaoImpressa
from app.nf3e import ErroNF3e, ler_xml
from notasbr.cadastros import formatar_cnpj, formatar_cpf

NS = "http://www.portalfiscal.inf.br/nf3e"
TITULO = "Documento Auxiliar da Nota Fiscal de Energia Elétrica Eletrônica"
FASES = {"1": "Monofásico", "2": "Bifásico", "3": "Trifásico"}
# Os códigos e os nomes são os da documentação do `nf3eTiposBasico_v1.00.xsd`.
CLASSES = {
    "01": "Comercial",
    "02": "Consumo Próprio",
    "03": "Iluminação Pública",
    "04": "Industrial",
    "05": "Poder Público",
    "06": "Residencial",
    "07": "Rural",
    "08": "Serviço Público",
}
UNIDADES = {"1": "kW", "2": "kWh", "3": "kVAr", "4": "kVArh", "5": "UN"}
POSTOS = {
    "0": "Único",
    "1": "Ponta",
    "2": "Fora ponta",
    "3": "Intermediário",
    "4": "Ponta reservado",
    "5": "Fora ponta reservado",
    "6": "Intermediário reservado",
    "7": "Reservado",
}
GRANDEZAS_MEDIDAS = {
    "01": "Demanda",
    "02": "Demanda reativa",
    "03": "Energia ativa",
    "04": "Energia ativa injetada",
    "05": "Energia reativa",
}
GRANDEZAS_CONTRATADAS = {
    "1": "Demanda",
    "2": "Montante de uso do sistema de distribuição",
    "3": "Reserva de capacidade",
    "4": "Energia contratada",
}
#: Grupos de ICMS do `TImp` (`ICMS00` ... `ICMS90`); a outra escolha do leiaute é `indSemCST` (sem ICMS).
_GRUPO_ICMS = re.compile(r"ICMS[0-9]{2}")


def _dia(valor: str, campo: str) -> date:
    try:
        return date.fromisoformat(valor)
    except ValueError as exc:
        raise base.ErroRepresentacao(
            f"{campo} ausente ou inválido no XML: {como_veio(valor)!r}"
        ) from exc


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
    return ", ".join(
        [*(p for p in partes if p), cidade, f"CEP {formatar_cep(x.t(f'n:infNF3e/{grupo}/n:CEP'))}"]
    )


@dataclass(frozen=True, slots=True)
class ItemDanf3e:
    descricao: str
    unidade: str
    quantidade: str
    preco: str
    aliquota: str
    tarifa: str
    #: Os valores do item, com o sinal dele, pela coluna do quadro e pela tag que o total do XML soma.
    parcelas: dict[str, dict[str, Decimal]]

    def coluna(self, nome: str) -> Decimal:
        return sum(self.parcelas[nome].values(), Decimal(0))


def total_da_coluna(itens: list[ItemDanf3e], nome: str) -> Decimal:
    """A linha TOTAL: cada tag fecha sozinha, como no grupo de totais do XML, e só então a coluna soma."""
    tags = dict.fromkeys(tag for item in itens for tag in item.parcelas[nome])
    return sum(
        (
            sem_residuo(sum((i.parcelas[nome].get(tag, Decimal(0)) for i in itens), Decimal(0)))
            for tag in tags
        ),
        Decimal(0),
    )


def _sinal(x: _Leitor, prod: etree._Element | None) -> int:
    """Dedução e devolução entram com sinal negativo no item, no total e nos tributos, como nos totais do XML."""
    return sinal_do_item(x.t("n:cClass", prod), x.t("n:indDevolucao", prod))


def _item(x: _Leitor, det: etree._Element) -> ItemDanf3e:
    """Linha do item (Divisão IV)."""
    prod = det.find(f"{{{NS}}}detItem/{{{NS}}}prod")
    imposto = det.find(f"{{{NS}}}detItem/{{{NS}}}imposto")
    if prod is None or imposto is None:
        raise base.ErroRepresentacao("item da NF3e sem detItem/prod ou detItem/imposto")
    # Pelo nome: `indSemCST` (sem ICMS) deixa base, alíquota e valor zerados.
    icms = next(
        (
            g
            for g in imposto.iterchildren(f"{{{NS}}}*")
            if _GRUPO_ICMS.fullmatch(etree.QName(g).localname)
        ),
        etree.Element(f"{{{NS}}}indSemCST"),
    )
    descricao = x.t("n:xProd", prod) + (" (Devolução)" if x.t("n:indDevolucao", prod) else "")
    efetivos = [x.t("n:PISEfet/n:vPISEfet", imposto), x.t("n:COFINSEfet/n:vCOFINSEfet", imposto)]
    if not any(efetivos):
        # 2.5: "É facultado à Distribuidora a apresentação dos valores dessas contribuições de forma
        # separada"; sem os efetivos no XML, o quadro mostra PIS e COFINS do item.
        efetivos = [x.t("n:PIS/n:vPIS", imposto), x.t("n:COFINS/n:vCOFINS", imposto)]

    sinal = _sinal(x, prod)

    # Opcionais no grupo (ICMS40 não tem base; FCP é opcional): ausente é zero, não erro.
    def do_icms(*campos: str) -> dict[str, Decimal]:
        return {t: sinal * exigir_decimal(x.t(f"n:{t}", icms) or "0", t) for t in campos}

    aliquotas = (
        exigir_decimal(x.t(f"n:{t}", icms) or "0", t)
        for t in ("pICMS", "pFCP", "pICMSST", "pFCPST")
    )
    unidade = x.t("n:uMed", prod)
    tarifas = dict.fromkeys(x.t("n:vTarifAplic", g) for g in x.todos("n:detItem/n:gTarif", det))
    return ItemDanf3e(
        descricao=descricao,
        unidade=UNIDADES.get(unidade, unidade),
        quantidade=quantia(x.t("n:qFaturada", prod)),
        preco=separadores_br(exigir_decimal(x.t("n:vItem", prod), "vItem")),
        aliquota=separadores_br(sum(aliquotas, Decimal("0.00"))),
        tarifa=" / ".join(quantia(t) for t in tarifas if t),
        parcelas={
            "valor": {"vProd": sinal * exigir_decimal(x.t("n:vProd", prod), "vProd")},
            "pis_cofins": {
                tag: sinal * exigir_decimal(v or "0", "PIS/COFINS")
                for tag, v in zip(("PIS", "COFINS"), efetivos, strict=True)
            },
            # §2.5: a base é `vBC` ou `vBCST`, a alíquota e o ICMS os normais ou os da substituição, com o FCP deles.
            "base": do_icms("vBC", "vBCST"),
            "icms": do_icms("vICMS", "vFCP", "vICMSST", "vFCPST"),
        },
    )


def _tributos(x: _Leitor) -> list[tuple[str, str, str, str]]:
    """Divisão V: base, alíquota e valor de cada tributo, somados dos itens."""
    imposto = "n:infNF3e/n:NFdet/n:det/n:detItem/n:imposto"

    def aliquotas(caminho: str) -> str:
        achadas = sorted({x.t(".", g) for g in x.todos(f"{imposto}/{caminho}")})
        return " / ".join(quantia(a) for a in achadas)

    linhas: list[tuple[str, str, str, str]] = []
    for nome in ("PIS", "COFINS"):
        grupos = [
            (_sinal(x, det.find(f"{{{NS}}}prod")), g)
            for det in x.todos("n:infNF3e/n:NFdet/n:det/n:detItem")
            for g in x.todos(f"n:imposto/n:{nome}", det)
        ]
        if grupos:
            base_calc = sum(
                (s * exigir_decimal(x.t("n:vBC", g), f"{nome}/vBC") for s, g in grupos), Decimal(0)
            )
            valor = sum(
                (s * exigir_decimal(x.t(f"n:v{nome}", g), f"{nome}/v{nome}") for s, g in grupos),
                Decimal(0),
            )
            linhas.append(
                (
                    nome,
                    moeda(base_calc),
                    aliquotas(f"n:{nome}/n:p{nome}"),
                    moeda(sem_residuo(valor)),
                )
            )
    total = "n:infNF3e/n:total/n:IBSCBSTot"
    for nome, caminho, aliquota in (
        ("IBS UF", "n:gIBS/n:gIBSUF/n:vIBSUF", "pIBSUF"),
        ("IBS Mun", "n:gIBS/n:gIBSMun/n:vIBSMun", "pIBSMun"),
        ("CBS", "n:gCBS/n:vCBS", "pCBS"),
    ):
        valor_trib = x.t(f"{total}/{caminho}")
        if valor_trib:
            base_ibs = exigir_decimal(x.t(f"{total}/n:vBCIBSCBS"), "vBCIBSCBS")
            achadas = sorted({(e.text or "").strip() for e in x.raiz.iter(f"{{{NS}}}{aliquota}")})
            linhas.append(
                (
                    nome,
                    moeda(base_ibs),
                    " / ".join(quantia(a) for a in achadas),
                    moeda(exigir_decimal(valor_trib, nome)),
                )
            )
    return linhas


def _total_com_ibs_cbs(x: _Leitor, total_nf: Decimal) -> str:
    """`vTotDFe` quando difere do `vNF`: desde 01/03/2027 ele soma o IBS e a CBS, cobrados por fora (NT 2027.001 §5).

    O Anexo II manda `vNF` no "Total a Pagar" e nenhuma nota trata do DANF3E: aquele campo não muda, e este sai ao lado.
    """
    informado = x.t("n:infNF3e/n:total/n:vTotDFe")
    if not informado or (total := exigir_decimal(informado, "vTotDFe")) == total_nf:
        return ""
    ibs, cbs = (
        moeda(exigir_decimal(x.t(f"n:infNF3e/n:total/n:IBSCBSTot/{caminho}") or "0", caminho))
        for caminho in ("n:gIBS/n:vIBS", "n:gCBS/n:vCBS")
    )
    return f"Total do documento com IBS e CBS R$ {moeda(total)} (IBS R$ {ibs} | CBS R$ {cbs})"


def _medicoes(x: _Leitor) -> list[tuple[str, ...]]:
    """Medidor, grandeza, posto, leituras, constante e consumo: uma linha por `gMedida` dos itens.

    Medidor sem medida nos itens sai só com a identificação: as leituras não vêm no XML.
    """
    medidores = {m.get("nMed", ""): x.t("n:idMedidor", m) for m in x.todos("n:infNF3e/n:gMed")}
    linhas: list[tuple[str, ...]] = []
    medidos = set()
    for medicao in x.todos("n:infNF3e/n:NFdet/n:det/n:detItem/n:prod/n:gMedicao"):
        numero = x.t("n:nMed", medicao)
        for medida in x.todos("n:gMedida", medicao):
            unidade = x.t("n:uMed", medida)
            grandeza = x.t("n:tpGrMed", medida)
            posto = x.t("n:cPosTarif", medida)
            linhas.append(
                (
                    medidores.get(numero, ""),
                    f"{GRANDEZAS_MEDIDAS.get(grandeza, grandeza)} - "
                    f"{UNIDADES.get(unidade, unidade)}",
                    POSTOS.get(posto, posto),
                    *(
                        quantia(x.t(f"n:{campo}", medida))
                        for campo in ("vMedAnt", "vMedAtu", "vConst", "vMed")
                    ),
                )
            )
            medidos.add(numero)
    return linhas + [
        (ident, "", "", "", "", "", "") for n, ident in medidores.items() if n not in medidos
    ]


def _contratadas(x: _Leitor) -> list[tuple[str, str]]:
    linhas = []
    for grupo in x.todos("n:infNF3e/n:gGrContrat"):
        tipo = x.t("n:tpGrContrat", grupo)
        posto = x.t("n:tpPosTar", grupo)
        nome = GRANDEZAS_CONTRATADAS.get(tipo, tipo)
        if posto in ("1", "2"):
            nome = f"{nome} {POSTOS[posto].lower()}"
        linhas.append((nome, quantia(x.t("n:qUnidContrat", grupo))))
    return linhas


def _historico(x: _Leitor) -> list[tuple[str, list[tuple[str, str, str]]]]:
    return [
        (
            x.t("n:xGrandFat", hist),
            [
                (
                    competencia(x.t("n:CompetFat", g)),
                    quantia(x.t("n:vFat", g)),
                    x.t("n:qtdDias", g),
                )
                for g in x.todos("n:gGrandFat", hist)
            ],
        )
        for hist in x.todos("n:infNF3e/n:gANEEL/n:gHistFat")
    ]


@dataclass(slots=True)
class DadosDanf3e:
    chave: str
    numero: str
    serie: str
    emissao: str
    numero_fatura: str
    ambiente: str
    tipo_emissao: str
    protocolo: str
    status: str
    data_autorizacao: str
    qr_code: str
    emitente_nome: str
    emitente_cnpj: str
    emitente_ie: str
    emitente_endereco: str
    destinatario_nome: str
    destinatario_nome_2: str
    destinatario_documento: str
    destinatario_ie: str
    destinatario_endereco: str
    instalacao_nome: str
    codigo_instalacao: str
    codigo_cliente: str
    classe: str
    fase: str
    leitura_anterior: str
    leitura_atual: str
    dias: str
    proxima_leitura: str
    referencia: str
    vencimento: str
    total: str
    total_dfe: str
    itens: list[ItemDanf3e] = field(default_factory=list)
    tributos: list[tuple[str, str, str, str]] = field(default_factory=list)
    medicoes: list[tuple[str, ...]] = field(default_factory=list)
    contratadas: list[tuple[str, str]] = field(default_factory=list)
    historico: list[tuple[str, list[tuple[str, str, str]]]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    mensagens: list[str] = field(default_factory=list)
    #: (rótulo, valor) dos dados de cobrança do `gFat`, para a área do contribuinte.
    cobranca: list[tuple[str, str]] = field(default_factory=list)


def extrair_danf3e(xml: bytes) -> DadosDanf3e:
    """Dados do DANF3E a partir do `nf3eProc` (com protocolo) ou da `NF3e` assinada."""
    try:
        raiz = ler_xml(xml)
    except ErroNF3e as exc:
        raise base.ErroRepresentacao(f"XML da NF3e ilegível: {exc}") from exc
    nf3e = _documento(raiz)
    x = _Leitor(nf3e)
    prot = raiz.find(f".//{{{NS}}}protNF3e/{{{NS}}}infProt")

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
    qrcode = x.t("n:infNF3eSupl/n:qrCodNF3e")
    if not qrcode:
        raise base.ErroRepresentacao("NF3e sem qrCodNF3e: o QR Code é obrigatório no DANF3E (2.4)")
    medidores = x.todos("n:infNF3e/n:gMed")
    anterior = atual = dias = ""
    if medidores:
        datas = [_dia(x.t(f"n:{c}", medidores[0]), f"gMed/{c}") for c in ("dMedAnt", "dMedAtu")]
        anterior, atual = (d.strftime("%d/%m/%Y") for d in datas)
        dias = str((datas[1] - datas[0]).days)
    total_nf = exigir_decimal(x.t("n:infNF3e/n:total/n:vNF"), "vNF")
    fase = x.t("n:infNF3e/n:acessante/n:tpFase")
    classe = x.t("n:infNF3e/n:acessante/n:tpClasse")

    return DadosDanf3e(
        chave=(nf3e.find(f"{{{NS}}}infNF3e").get("Id") or "").removeprefix("NF3e"),
        numero=x.t("n:infNF3e/n:ide/n:nNF"),
        serie=x.t("n:infNF3e/n:ide/n:serie"),
        emissao=_data(x.t("n:infNF3e/n:ide/n:dhEmi")),
        numero_fatura=x.t("n:infNF3e/n:gFat/n:nFat"),
        ambiente=x.t("n:infNF3e/n:ide/n:tpAmb"),
        tipo_emissao=x.t("n:infNF3e/n:ide/n:tpEmis"),
        protocolo=x.t("n:nProt", prot) if prot is not None else "",
        status=x.t("n:cStat", prot) if prot is not None else "",
        data_autorizacao=data_hora_completa(x.t("n:dhRecbto", prot)) if prot is not None else "",
        qr_code=qrcode,
        emitente_nome=x.t("n:infNF3e/n:emit/n:xNome"),
        emitente_cnpj=formatar_cnpj(x.t("n:infNF3e/n:emit/n:CNPJ")),
        emitente_ie=x.t("n:infNF3e/n:emit/n:IE"),
        emitente_endereco=_endereco(x, "n:emit/n:enderEmit"),
        destinatario_nome=x.t("n:infNF3e/n:dest/n:xNome"),
        destinatario_nome_2=x.t("n:infNF3e/n:dest/n:xNomeAdicional"),
        destinatario_documento=_MASCARAS.get(campo_dest, str)(valor_dest),
        destinatario_ie=x.t("n:infNF3e/n:dest/n:IE"),
        destinatario_endereco=_endereco(x, "n:dest/n:enderDest"),
        instalacao_nome=x.t("n:infNF3e/n:acessante/n:xNomeUC"),
        codigo_instalacao=x.t("n:infNF3e/n:acessante/n:idAcesso"),
        codigo_cliente=x.t("n:infNF3e/n:acessante/n:idCodCliente"),
        classe=CLASSES.get(classe, classe),
        fase=FASES.get(fase, ""),
        leitura_anterior=anterior,
        leitura_atual=atual,
        dias=dias,
        proxima_leitura=_data(x.t("n:infNF3e/n:gFat/n:dProxLeitura")),
        referencia=competencia(x.t("n:infNF3e/n:gFat/n:CompetFat")),
        vencimento=_data(x.t("n:infNF3e/n:gFat/n:dVencFat")),
        total=moeda(total_nf),
        total_dfe=_total_com_ibs_cbs(x, total_nf),
        itens=[_item(x, det) for det in x.todos("n:infNF3e/n:NFdet/n:det")],
        tributos=_tributos(x),
        medicoes=_medicoes(x),
        contratadas=_contratadas(x),
        historico=_historico(x),
        mensagem_fiscal=x.t("n:infNF3e/n:infAdic/n:infAdFisco"),
        mensagens=[
            texto
            for c in x.todos("n:infNF3e/n:infAdic/n:infCpl")
            if (texto := (c.text or "").strip())
        ],
        cobranca=[
            (rotulo, valor)
            for rotulo, tag in (
                ("CÓDIGO DE BARRAS", "codBarras"),
                ("DÉBITO AUTOMÁTICO", "codDebAuto"),
                ("BANCO", "codBanco"),
                ("AGÊNCIA", "codAgencia"),
                ("PIX", "gPIX/n:urlQRCodePIX"),
            )
            if (valor := x.t(f"n:infNF3e/n:gFat/n:{tag}"))
        ],
    )


def _desenhar_danf3e(xml: bytes) -> bytes:
    from app.danfe.danf3e_desenho import desenhar_danf3e

    return desenhar_danf3e(extrair_danf3e(xml))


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
    logo: bytes | None = None,
) -> bytes:
    """DANF3E pelo catálogo de representações: data do PDF tirada do XML (bytes estáveis) e, no ambiente
    `simulacao` do contrato v2, a faixa da simulação no lugar do texto de homologação."""
    return base.gerar(
        "nf3e", xml, formato="danf3e", simulacao=simulacao, situacao=situacao, logo=logo
    )


__all__ = ["TITULO", "DadosDanf3e", "Danf3e", "ItemDanf3e", "extrair_danf3e", "gerar_danf3e"]
