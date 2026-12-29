"""DANFGas — documento auxiliar da NFGás, gerado do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: MOC NFGas, Anexo II, v1.00a (`sources/oficiais/insumos-2026-12-03/nfgas/manuais/Anexo-II-Leiaute-
DANFGas-NFGas-v.1.00a.pdf`). O anexo **não regula posições** (§2.3 a §2.10); regula o conteúdo de cada seção, e é
isso que sai aqui, de cima para baixo, só com o que está no XML (§2.1: "vedada a inclusão de informações que não
estejam presentes no respectivo arquivo XML [...] exceto o protocolo de autorização"):

- §2.2: razão social, CNPJ com máscara, endereço sem país, inscrição estadual e o texto fixo do documento;
- §2.3: nome, CNPJ/CPF/idOutros, inscrição estadual, endereço, instalação (`idInstalacao`, em seu lugar
  `idCodCliente` se não houver), tipo de instalação e classe de consumo (`tpClasse`);
- §2.4: número, série, modelo, data de emissão (dd/mm/aaaa), finalidade, tipo de faturamento, "Consulte pela Chave de
  Acesso em" com o endereço do QR Code e a chave em 11 blocos de 4, "Protocolo de autorização:" com data e hora —
  suprimido na contingência, que imprime "EMITIDA EM CONTINGÊNCIA" (Visão Geral §11.1) — e o QR Code de
  `infNFGasSupl/qrCodNFGas`;
- §2.5: leituras por equipamento (tipo, datas, leitura anterior e atual, consumo medido, dias faturados, origem do
  consumo faturado ou o motivo da não leitura) e a próxima leitura;
- §2.6: itens (descrição, consumo faturado, tarifa, valor, CFOP, IBS estadual, IBS municipal, CBS e ICMS com as
  alíquotas, base do ICMS, base e valor do ICMS ST), com sinal negativo para `cClass` de dedução, e a linha "TOTAL";
- §2.7: totais de tributos municipais, estaduais e federais, ICMS, PIS, COFINS, taxa regulatória e as retenções
  (`vRetTribTot`; o XML não traz alíquota nem base delas);
- §2.8: histórico de consumo; §2.9: `infAdFat`, `infAdReg`, `infAdFisco` e `infCpl`;
- §2.10: pagamento (referência, apresentação, vencimento, `vTotDFe`, fatura, endereço de entrega, débito automático,
  código de barras e PIX).

Na NFGás substituta (§2.4) sai o número, a chave e o motivo da substituição (`gSub`; da NF em papel, `gNF`, número,
série e CNPJ); na agregadora (`tpFat` 3), cada item é a NFGás agregada (`chNFGasAnt`) com o `vTotDFe` dela. Não sai o
mascaramento do CPF (§2.3: "a critério do emissor"). O desenho (`danfgas_desenho`) segue a figura "A4 - Opção 1".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import data_hora_completa
from app.danfe.formatos import (
    competencia,
    exigir_decimal,
    numero_da_chave,
    quantia,
    sinal_do_item,
)
from app.danfe.nfcom import _cnpj_cpf, _data, _endereco, _valor, moeda
from notasbr.xml_util import filhos, local, navegar, parse_seguro, primeiro, texto

DOCUMENTO = "nfgas"
TITULO = "Documento Auxiliar da Nota Fiscal Eletrônica do Gás"
#: Códigos do Anexo I; um código fora da lista sai como veio.
UNIDADES = {"1": "m³", "2": "un"}
TIPOS_DE_INSTALACAO = {"1": "Cativo", "2": "Livre", "3": "Parcialmente livre"}
CLASSES = {
    "01": "Comercial",
    "02": "Industrial",
    "03": "Residencial",
    "04": "Térmico",
    "05": "Veicular Posto",
    "06": "Veicular Frota",
    "07": "GNC",
    "08": "GNL",
    "09": "Cogeração",
    "10": "Refinaria",
    "99": "Outros",
}
FINALIDADES = {"0": "Normal", "3": "Substituição"}
FATURAMENTOS = {"1": "Normal", "2": "Agregado", "3": "Agregador"}
EQUIPAMENTOS = {"1": "Medidor", "2": "Conversor"}
MEDIDORES = {"1": "Turbina", "2": "Rotativo", "3": "Diafragma", "4": "Ultrassônico"}
ORIGENS = {
    "1": "Média",
    "2": "Medido",
    "3": "Contratada",
    "4": "Residual estimado",
    "5": "Residual medido",
    "6": "Sem quantidade",
    "7": "Por faixa",
}
MOTIVOS = {"1": "Consumidor", "2": "Distribuidora", "3": "Independente"}
FATORES = ("fatorPCS", "fatorPTZ", "fatorP", "fatorT")


@dataclass(frozen=True, slots=True)
class ItemDanfgas:
    descricao: str
    consumo: str = ""
    tarifa: str = ""
    valor: Decimal = Decimal(0)
    cfop: str = ""
    #: IBS estadual, IBS municipal, CBS e ICMS, cada um como (alíquota, valor); vazio quando o item não traz o grupo.
    tributos: tuple[tuple[str, Decimal | None], ...] = (("", None),) * 4
    base_icms: str = ""
    base_st: str = ""
    icms_st: str = ""
    fatores: tuple[str, ...] = ("",) * len(FATORES)


@dataclass(slots=True)
class DadosDanfgas:
    chave: str = ""
    numero: str = ""
    serie: str = ""
    emissao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    emitente: list[tuple[str, str]] = field(default_factory=list)
    destinatario: list[tuple[str, str]] = field(default_factory=list)
    identificacao: list[tuple[str, str]] = field(default_factory=list)
    itens: list[ItemDanfgas] = field(default_factory=list)
    tributos_e_taxas: list[tuple[str, str]] = field(default_factory=list)
    retencoes: list[tuple[str, str]] = field(default_factory=list)
    leituras: list[tuple[str, ...]] = field(default_factory=list)
    proxima_leitura: str = ""
    #: (histórico, mês, consumo, dias, valor, média mensal).
    historico: list[tuple[str, ...]] = field(default_factory=list)
    pagamento: list[tuple[str, str]] = field(default_factory=list)
    mensagens: list[tuple[str, str]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    qr_code: str = ""


def _percentual(no, tag: str) -> str:
    valor = quantia(_valor(no, tag))
    return f"{valor}%" if valor else ""


def _substituida(g_sub) -> list[tuple[str, str]]:
    """Anexo II §2.4: "Para NFGas substituta, incluir número da nota fiscal substituída (nNF), chave de acesso (chNFGas)
    e motivo da substituição (motSub)"; os rótulos são os da figura."""
    chave, papel = _valor(g_sub, "chNFGas"), primeiro(g_sub, "gNF")
    if papel is not None:
        chave = ""
        numero = (
            f"NF em papel {_valor(papel, 'nNF')} série {_valor(papel, 'serie')} "
            f"CNPJ {_cnpj_cpf(_valor(papel, 'CNPJ'))}"
        )
    else:
        numero = str(numero_da_chave(chave))
    pares = [
        ("Chave da NF substituída", chave),
        ("Nº nota fiscal substituída", numero),
        ("Motivo da substituição", _valor(g_sub, "motSub")),
    ]
    return [(rotulo, valor) for rotulo, valor in pares if valor]


def _tributo(no, aliquota: str, valor: str, sinal: int) -> tuple[str, Decimal | None]:
    bruto = _valor(no, valor)
    if not bruto:
        return "", None
    # IBS e CBS com redução: o anexo pede a alíquota efetiva.
    efetiva = _percentual(navegar(no, "gRed"), "pAliqEfet")
    return efetiva or _percentual(no, aliquota), exigir_decimal(bruto, valor) * sinal


def _primeiro_valor(no, *tags: str) -> str:
    return next((v for tag in tags if (v := _valor(no, tag))), "")


def _item(det) -> ItemDanfgas:
    agregadora = primeiro(det, "gAgregadora")
    if agregadora is not None:
        # Faturamento agregador: o item é a NFGás agregada, com o valor total dela.
        return ItemDanfgas(
            f"NFGás agregada {det.get('chNFGasAnt') or ''} (cClass {_valor(agregadora, 'cClass')})",
            valor=exigir_decimal(_valor(agregadora, "vTotDFe"), "vTotDFe"),
        )
    normal = primeiro(det, "gNormal")
    prod = primeiro(normal, "prod")
    imposto = primeiro(normal, "imposto")
    ibscbs = navegar(imposto, "IBSCBS/gIBSCBS")
    # Anexo II §2.6: item de devolução sai negativo, com "devolução" entre parênteses na descrição.
    devolucao = _valor(prod, "indDevolucao") == "1"
    sinal = sinal_do_item(_valor(prod, "cClass"), _valor(prod, "indDevolucao"))
    icms = next(
        (g for g in (imposto if imposto is not None else ()) if local(g.tag).startswith("ICMS")),
        None,
    )
    unidade = _valor(prod, "uMed")
    consumo = quantia(_valor(prod, "qFaturada"))
    base_st = _primeiro_valor(icms, "vBCSTRet", "vBCST")
    # O anexo nomeia `vICMSSubstituto`; sem ele, o valor do ICMS ST do próprio grupo.
    valor_st = _primeiro_valor(icms, "vICMSSubstituto", "vICMSSTRet", "vICMSST")
    aliquota_st = _percentual(icms, "pICMSSTRet") or _percentual(icms, "pICMSST")
    base = _valor(icms, "vBC")
    return ItemDanfgas(
        descricao=_valor(prod, "xProd") + (" (devolução)" if devolucao else ""),
        consumo=f"{consumo} {UNIDADES.get(unidade, unidade)}".strip() if consumo else "",
        tarifa=" e ".join(quantia(_valor(t, "vTarifAplic")) for t in filhos(normal, "gTarif")),
        valor=exigir_decimal(_valor(prod, "vProd"), "vProd") * sinal,
        cfop=_valor(prod, "CFOP"),
        tributos=(
            _tributo(navegar(ibscbs, "gIBSUF"), "pIBSUF", "vIBSUF", sinal),
            _tributo(navegar(ibscbs, "gIBSMun"), "pIBSMun", "vIBSMun", sinal),
            _tributo(navegar(ibscbs, "gCBS"), "pCBS", "vCBS", sinal),
            _tributo(icms, "pICMS", "vICMS", sinal),
        ),
        base_icms=moeda(base, sinal=sinal) if base else "",
        base_st=moeda(base_st, sinal=sinal) if base_st else "",
        icms_st=f"{aliquota_st} {moeda(valor_st, sinal=sinal)}".strip() if valor_st else "",
        fatores=tuple(quantia(_valor(prod, tag)) for tag in FATORES),
    )


def _dias(anterior: str, atual: str) -> str:
    try:
        return str((date.fromisoformat(atual) - date.fromisoformat(anterior)).days)
    except ValueError:
        return ""


def _leituras(inf) -> list[tuple[str, ...]]:
    """Uma linha por equipamento (§2.5); os dias são os do histórico da competência faturada, se houver."""
    medidas: dict[str, object] = {}
    origens: dict[str, str] = {}
    motivos: dict[str, str] = {}
    for det in filhos(inf, "det"):
        medicao = navegar(det, "gNormal/prod/gMedicao")
        nmed = _valor(medicao, "nMed")
        medidas[nmed] = primeiro(medicao, "gMedida")
        origens[nmed] = _valor(det, "gNormal/prod/indOrigemQtd")
        motivos[nmed] = _valor(medicao, "tpMotNaoLeitura")
    referencia = _valor(inf, "gFat/CompetFat")
    faturados = next(
        (
            _valor(cons, "qtdDias")
            for historico in filhos(primeiro(inf, "gAgencia"), "gHistCons")
            for cons in filhos(historico, "gCons")
            if referencia and _valor(cons, "CompetFat") == referencia
        ),
        "",
    )
    linhas: list[tuple[str, ...]] = []
    for medidor in filhos(inf, "gMed"):
        nmed = medidor.get("nMed") or ""
        medida = medidas.get(nmed)
        if medida is None:
            motivo = motivos.get(nmed, "")
            consumo = f"sem leitura: {MOTIVOS.get(motivo, motivo)}".rstrip(": ")
        else:
            unidade = _valor(medida, "uMed")
            consumo = f"{quantia(_valor(medida, 'vMed'))} {UNIDADES.get(unidade, unidade)}".strip()
        equipamento, tipo = _valor(medidor, "tpEqp"), _valor(medidor, "tpMedidor")
        origem = origens.get(nmed, "")
        linhas.append(
            (
                _valor(medidor, "idEqp"),
                EQUIPAMENTOS.get(equipamento, equipamento),
                MEDIDORES.get(tipo, tipo),
                f"{_data(_valor(medidor, 'dMedAnt'))}  {quantia(_valor(medidor, 'vMedAnt'))}".strip(),
                f"{_data(_valor(medidor, 'dMedAtu'))}  {quantia(_valor(medidor, 'vMedAtu'))}".strip(),
                consumo,
                faturados or _dias(_valor(medidor, "dMedAnt"), _valor(medidor, "dMedAtu")),
                ORIGENS.get(origem, origem),
            )
        )
    return linhas


def _soma(total, *caminhos: str) -> str:
    valores = [(c, v) for c in caminhos if (v := _valor(total, c))]
    if not valores:
        return ""
    return moeda(sum((exigir_decimal(v, c) for c, v in valores), Decimal(0)))


def extrair_danfgas(xml: bytes) -> DadosDanfgas:
    """Campos do DANFGas a partir do `nfgasProc` ou da `NFGas` assinada."""
    raiz = parse_seguro(xml)
    nfgas = raiz if local(raiz.tag) == "NFGas" else primeiro(raiz, "NFGas")
    inf = primeiro(nfgas, "infNFGas")
    if inf is None:
        raise ErroRepresentacao("o XML não é uma NFGás (sem NFGas/infNFGas)")
    protocolo = next((no for no in raiz.iter() if local(no.tag) == "infProt"), None)
    emit, dest = primeiro(inf, "emit"), primeiro(inf, "dest")
    instalacao, fatura = primeiro(inf, "instalacao"), primeiro(inf, "gFat")
    total = primeiro(inf, "total")
    tipo, classe = _valor(instalacao, "tpInstalacao"), _valor(instalacao, "tpClasse")
    finalidade, faturamento = _valor(inf, "ide/finNFGas"), _valor(inf, "ide/tpFat")
    dados = DadosDanfgas(
        # `Id` = "NFGas" + chave de 44 posições.
        chave=(inf.get("Id") or "")[5:],
        numero=_valor(inf, "ide/nNF"),
        serie=_valor(inf, "ide/serie"),
        emissao=_data(_valor(inf, "ide/dhEmi")),
        ambiente=_valor(inf, "ide/tpAmb"),
        tipo_emissao=_valor(inf, "ide/tpEmis"),
        protocolo=_valor(protocolo, "nProt"),
        status=_valor(protocolo, "cStat"),
        data_autorizacao=data_hora_completa(_valor(protocolo, "dhRecbto")),
        emitente=[
            ("RAZÃO SOCIAL", _valor(emit, "xNome")),
            ("CNPJ", _cnpj_cpf(_valor(emit, "CNPJ"))),
            ("INSCRIÇÃO ESTADUAL", _valor(emit, "IE")),
            ("ENDEREÇO", _endereco(primeiro(emit, "enderEmit"))),
        ],
        destinatario=[
            ("NOME", _valor(dest, "xNome")),
            (
                "CNPJ / CPF / OUTROS",
                _cnpj_cpf(_valor(dest, "CNPJ") or _valor(dest, "CPF")) or _valor(dest, "idOutros"),
            ),
            ("INSCRIÇÃO ESTADUAL", _valor(dest, "IE")),
            ("ENDEREÇO", _endereco(primeiro(dest, "enderDest"))),
            (
                "INSTALAÇÃO",
                _valor(instalacao, "idInstalacao") or _valor(instalacao, "idCodCliente"),
            ),
            ("CÓDIGO USUÁRIO", _valor(instalacao, "idCodCliente")),
            ("TIPO DE INSTALAÇÃO", TIPOS_DE_INSTALACAO.get(tipo, tipo)),
            ("CLASSE DE CONSUMO", CLASSES.get(classe, classe)),
            ("DETALHE DO SEGMENTO", _valor(instalacao, "xClasse")),
        ],
        identificacao=[
            ("MODELO", _valor(inf, "ide/mod")),
            ("FINALIDADE", FINALIDADES.get(finalidade, finalidade)),
            ("TIPO DE FATURAMENTO", FATURAMENTOS.get(faturamento, faturamento)),
        ],
        qr_code=_valor(nfgas, "infNFGasSupl/qrCodNFGas"),
    )
    g_sub = primeiro(inf, "gSub")
    if g_sub is not None:
        dados.identificacao.extend(_substituida(g_sub))
    dados.itens = [_item(det) for det in filhos(inf, "det")]
    dados.tributos_e_taxas = [
        # §2.7: os totais por esfera são somas dos totais do XML.
        ("TRIBUTOS MUNICIPAIS", _soma(total, "IBSCBSTot/gIBS/gIBSMun/vIBSMun")),
        (
            "TRIBUTOS ESTADUAIS",
            _soma(
                total,
                "ICMSTot/vICMS",
                "ICMSTot/vFCP",
                "ICMSTot/vST",
                "ICMSTot/vFCPST",
                "IBSCBSTot/gIBS/gIBSUF/vIBSUF",
            ),
        ),
        ("TRIBUTOS FEDERAIS", _soma(total, "vPIS", "vCOFINS", "IBSCBSTot/gCBS/vCBS")),
        ("ICMS", moeda(_valor(total, "ICMSTot/vICMS"))),
        ("PIS", moeda(_valor(total, "vPIS"))),
        ("COFINS", moeda(_valor(total, "vCOFINS"))),
        ("TAXA REGULATÓRIA", moeda(_valor(total, "vTxReg"))),
    ]
    dados.retencoes = [
        (rotulo, moeda(_valor(total, caminho)))
        for rotulo, caminho in (
            ("IRPJ RETIDO", "vRetTribTot/vIRRF"),
            ("CSLL RETIDA", "vRetTribTot/vRetCSLL"),
            ("PIS RETIDO", "vRetTribTot/vRetPIS"),
            ("COFINS RETIDA", "vRetTribTot/vRetCofins"),
        )
    ]
    dados.leituras = _leituras(inf)
    dados.proxima_leitura = _data(_valor(fatura, "dProxLeitura"))
    for historico in filhos(primeiro(inf, "gAgencia"), "gHistCons"):
        for cons in filhos(historico, "gCons"):
            unidade = _valor(cons, "uMed")
            consumo = quantia(_valor(cons, "consumo"))
            dados.historico.append(
                (
                    _valor(historico, "xHistorico"),
                    competencia(_valor(cons, "CompetFat")),
                    f"{consumo} {UNIDADES.get(unidade, unidade)}".strip() if consumo else "",
                    _valor(cons, "qtdDias"),
                    moeda(_valor(cons, "vFat")),
                    quantia(_valor(historico, "medMensal")),
                )
            )
    dados.mensagens = [
        (rotulo, valor)
        for rotulo, valor in (
            ("INFORMAÇÕES DA FATURA", _valor(fatura, "infAdFat")),
            ("INFORMAÇÕES DA REGULAÇÃO", _valor(inf, "gAgencia/infAdReg")),
            (
                "INFORMAÇÕES COMPLEMENTARES",
                " ".join(texto(no) or "" for no in filhos(primeiro(inf, "infAdic"), "infCpl")),
            ),
        )
        if valor
    ]
    dados.mensagem_fiscal = _valor(inf, "infAdic/infAdFisco")
    if fatura is not None:
        dados.pagamento = [
            ("MÊS DE REFERÊNCIA", competencia(_valor(fatura, "CompetFat"))),
            ("APRESENTAÇÃO", _data(_valor(fatura, "dApresFat"))),
            ("VENCIMENTO", _data(_valor(fatura, "dVencFat"))),
            ("VALOR TOTAL DA FATURA", moeda(_valor(total, "vTotDFe"))),
            ("NRO. DA FATURA", _valor(fatura, "nFat")),
            ("ENTREGA DA FATURA", _endereco(primeiro(fatura, "enderCorresp"))),
            (
                "DÉBITO AUTOMÁTICO",
                _valor(fatura, "codDebAuto")
                or " / ".join(
                    filter(None, (_valor(fatura, "codBanco"), _valor(fatura, "codAgencia")))
                ),
            ),
            ("CÓDIGO DE BARRAS", _valor(fatura, "codBarras")),
            ("PIX", _valor(fatura, "gPIX/urlQRCodePIX")),
        ]
    return dados


def gerar_danfgas(dados: DadosDanfgas) -> bytes:
    from app.danfe.danfgas_desenho import desenhar_danfgas

    return desenhar_danfgas(dados)


__all__ = ["DadosDanfgas", "ItemDanfgas", "extrair_danfgas", "gerar_danfgas"]
