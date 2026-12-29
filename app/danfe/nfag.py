"""DANFAG — documento auxiliar da NFAg, gerado do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: MOC NFAg, Anexo II, v1.02 (`sources/oficiais/insumos-2026-12-03/nfag/manuais/Anexo-II-Leiaute-
DANFAG-NFAg-v.1.02.pdf`). O anexo não fixa posições; dá o conteúdo de cada seção e figuras. A disposição é a da
figura "DANFAG A4 - Opção 1" (desenho em `app.danfe.danfag_desenho`), e só sai o que está no XML (§2.1), mais o
protocolo de autorização. Aqui fica a leitura:

- Divisões I e II (§2.2, §2.3): emitente, destinatário, cliente (`ligacao/idCodCliente`), matrícula
  (`ligacao/idLigacao`), número da fatura, vencimento, total a pagar (`vNF`), mês de referência e tipo de ligação;
- Divisão III (§2.4): número, série, emissão, chave, protocolo com data e hora (suprimido na contingência) e o
  QR Code de `infNFAgSupl/qrCodNFAg`;
- Divisão IV (§2.5): itens, com sinal negativo para `cClass` de dedução e para devolução, e a linha "TOTAL"; na NFAg
  agregadora (`tpFat` 5), cada item é a NFAg agregada com o `vTotDFe` dela;
- §2.6 retenções federais (`vRetTribTot`) e taxas; §2.7 leituras; §2.8 unidades atendidas; §2.9 histórico; §2.10
  qualidade da água; §2.12 informações complementares (`infCpl`); §2.13 pagamento.

Na NFAg substituta sai ainda a substituída (número, chave e motivo do `gSub`).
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
    moeda,
    numero_da_chave,
    quantia,
)
from app.danfe.nfcom import _cnpj_cpf, _data, _endereco, _valor, total_do_dfe
from notasbr.xml_util import filhos, local, navegar, parse_seguro, primeiro, texto

DOCUMENTO = "nfag"
TITULO = "Documento Auxiliar da Nota Fiscal da Água e Saneamento Eletrônica"
# Os códigos e os nomes são os da documentação do `nfagTiposBasico_v1.00.xsd`.
UNIDADES = {"1": "m³", "2": "L", "5": "UN", "6": "t"}
LIGACOES = {"1": "Água", "2": "Esgoto", "3": "Água e esgoto"}
ORIGENS = {
    "1": "Média",
    "2": "Medido",
    "3": "Contratada",
    "4": "Calculada ou estimado",
    "5": "Residual calculado",
    "6": "Sem quantidade",
    "7": "Por faixa",
    "8": "Mínimo",
}
CATEGORIAS = {
    "01": "Comercial",
    "02": "Consumo Próprio",
    "04": "Industrial",
    "06": "Residencial",
    "07": "Rural",
    "08": "Serviço Público",
    "09": "Social",
    "10": "Mista",
    "11": "Residencial e comercial",
    "12": "Residencial e industrial",
    "99": "Outras",
}
TRIBUTOS = (
    ("gIBSUF", "pIBSUF", "vIBSUF"),
    ("gIBSMun", "pIBSMun", "vIBSMun"),
    ("gCBS", "pCBS", "vCBS"),
)
#: Campos de cada análise da água, na ordem das linhas do quadro (§2.10).
ANALISE = (
    "nAmostraMinima",
    "nAmostraAnalisada",
    "nAmostraFPadrao",
    "nAmostraDPadrao",
    "nMediaMensal",
    "xValorReferencia",
)


@dataclass(frozen=True, slots=True)
class ItemDanfag:
    descricao: str
    unidade: str
    quantidade: str
    preco: str
    valor: Decimal
    #: (alíquota, valor) de IBS estadual, IBS municipal e CBS; vazio no item sem `gIBSCBS`.
    tributos: tuple[tuple[str, Decimal], ...] = ()


@dataclass(slots=True)
class DadosDanfag:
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
    referencias: list[tuple[str, str]] = field(default_factory=list)
    itens: list[ItemDanfag] = field(default_factory=list)
    retencoes_e_taxas: list[tuple[str, str]] = field(default_factory=list)
    #: (medidor, leitura anterior, leitura atual, dias, consumo medido, consumo faturado)
    leituras: list[tuple[str, ...]] = field(default_factory=list)
    origem_do_consumo: str = ""
    proxima_leitura: str = ""
    unidades_atendidas: list[str] = field(default_factory=list)
    #: (tipo de medição, {competência AAAAMM: volume}, média mensal)
    historico: list[tuple[str, dict[str, str], str]] = field(default_factory=list)
    sistema_de_abastecimento: str = ""
    competencia_da_analise: str = ""
    #: (item analisado, valores na ordem de `ANALISE`)
    analises: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    conclusao: str = ""
    pagamento: list[tuple[str, str]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    mensagens: list[str] = field(default_factory=list)
    qr_code: str = ""


def _item(det) -> ItemDanfag:
    agregadora = primeiro(det, "gAgregadora")
    if agregadora is not None:
        return ItemDanfag(
            descricao=f"NFAg agregada {det.get('chNFAgAnt') or ''} - "
            f"cClass {_valor(agregadora, 'cClass')}",
            unidade="",
            quantidade="",
            preco="",
            valor=exigir_decimal(_valor(agregadora, "vTotDFe"), "vTotDFe"),
        )
    prod = primeiro(det, "prod")
    ibscbs = navegar(det, "imposto/IBSCBS/gIBSCBS")
    sinal = -1 if _valor(prod, "cClass").startswith("5") else 1
    # Item de devolução sai negativo (os totais o multiplicam por -1), com "Devolução" entre parênteses (§2.5).
    devolucao = _valor(prod, "indDevolucao") == "1"
    if devolucao:
        sinal = -sinal
    tributos = []
    if ibscbs is not None:
        for grupo, aliquota, valor in TRIBUTOS:
            no = primeiro(ibscbs, grupo)
            percentual = quantia(_valor(no, aliquota))
            tributos.append(
                (
                    f"{percentual}%" if percentual else "",
                    exigir_decimal(_valor(no, valor), valor) * sinal,
                )
            )
    unidade = _valor(prod, "uMed")
    return ItemDanfag(
        descricao=_valor(prod, "xProd") + (" (Devolução)" if devolucao else ""),
        unidade=UNIDADES.get(unidade, unidade),
        quantidade=quantia(_valor(prod, "qFaturada")),
        preco=quantia(_valor(prod, "vItem")),
        valor=exigir_decimal(_valor(prod, "vProd"), "vProd") * sinal,
        tributos=tuple(tributos),
    )


def _dias(anterior: str, atual: str) -> str:
    try:
        return str((date.fromisoformat(atual) - date.fromisoformat(anterior)).days)
    except ValueError:
        return ""


def _leituras(inf) -> list[tuple[str, ...]]:
    """Uma linha por medição; medidor sem medição sai só com a identificação e as datas.

    Água e esgoto costumam citar a mesma medição: a linha igual sai uma vez.
    """
    medidores = {}
    for medidor in filhos(inf, "gMed"):
        anterior, atual = _valor(medidor, "dMedAnt"), _valor(medidor, "dMedAtu")
        medidores[medidor.get("nMed") or ""] = (
            _valor(medidor, "idMedidor"),
            _data(anterior),
            _data(atual),
            _dias(anterior, atual),
        )
    linhas: list[tuple[str, ...]] = []
    medidos = set()
    for det in filhos(inf, "det"):
        medicao = navegar(det, "prod/gMedicao")
        numero = _valor(medicao, "nMed")
        if medicao is None or numero not in medidores:
            continue
        ident, anterior, atual, dias = medidores[numero]
        medida = primeiro(medicao, "gMedida")
        unidade = _valor(medida, "uMed")
        medido = quantia(_valor(medida, "vMed"))
        faturada = quantia(_valor(det, "prod/qFaturada"))
        da_fatura = _valor(det, "prod/uMed")
        linhas.append(
            (
                ident,
                f"{anterior}  {quantia(_valor(medida, 'vMedAnt'))}".strip(),
                f"{atual}  {quantia(_valor(medida, 'vMedAtu'))}".strip(),
                dias,
                f"{medido} {UNIDADES.get(unidade, unidade)}".strip(),
                f"{faturada} {UNIDADES.get(da_fatura, da_fatura)}".strip(),
            )
        )
        medidos.add(numero)
    return list(dict.fromkeys(linhas)) + [
        (ident, anterior, atual, dias, "", "")
        for numero, (ident, anterior, atual, dias) in medidores.items()
        if numero not in medidos
    ]


def _unidades_atendidas(inf) -> list[str]:
    """§2.8: categoria e quantidade de economias de cada item, sem repetir."""
    linhas = []
    for det in filhos(inf, "det"):
        prod = primeiro(det, "prod")
        codigo = _valor(prod, "tpCategoria")
        nome = _valor(prod, "xCategoria") or CATEGORIAS.get(codigo, codigo)
        quantidade = _valor(prod, "qEconomias")
        linhas.append(": ".join(filter(None, (nome, quantidade))))
    return list(dict.fromkeys(filter(None, linhas)))


def extrair_danfag(xml: bytes) -> DadosDanfag:
    """Campos do DANFAG a partir do `nfagProc` ou da `NFAg` assinada."""
    raiz = parse_seguro(xml)
    nfag = raiz if local(raiz.tag) == "NFAg" else primeiro(raiz, "NFAg")
    inf = primeiro(nfag, "infNFAg")
    if inf is None:
        raise ErroRepresentacao("o XML não é uma NFAg (sem NFAg/infNFAg)")
    protocolo = next((no for no in raiz.iter() if local(no.tag) == "infProt"), None)
    emit, dest = primeiro(inf, "emit"), primeiro(inf, "dest")
    ligacao, fatura, total = primeiro(inf, "ligacao"), primeiro(inf, "gFat"), primeiro(inf, "total")
    tipo = _valor(ligacao, "tpLigacao")
    dados = DadosDanfag(
        chave=(inf.get("Id") or "")[4:],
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
            ("INSC. EST.", _valor(emit, "IE")),
            ("ENDEREÇO", _endereco(primeiro(emit, "enderEmit"))),
        ],
        destinatario=[
            ("NOME", _valor(dest, "xNome")),
            ("NOME 2", _valor(dest, "xNomeAdicional")),
            (
                "CNPJ / CPF / OUTROS",
                _cnpj_cpf(_valor(dest, "CNPJ") or _valor(dest, "CPF")) or _valor(dest, "idOutros"),
            ),
            ("ENDEREÇO", _endereco(primeiro(dest, "enderDest"))),
            ("NRO. DO CLIENTE", _valor(ligacao, "idCodCliente")),
            ("MATRÍCULA / FORNECIMENTO", _valor(ligacao, "idLigacao")),
            ("NRO. DA FATURA", _valor(fatura, "nFat")),
            ("VENCIMENTO", _data(_valor(fatura, "dVencFat"))),
            ("TOTAL A PAGAR", moeda(_valor(total, "vNF"))),
            *total_do_dfe(total),
            ("MÊS DE REFERÊNCIA", competencia(_valor(fatura, "CompetFat"))),
            ("TIPO DE LIGAÇÃO", LIGACOES.get(tipo, tipo)),
        ],
        itens=[_item(det) for det in filhos(inf, "det")],
        leituras=_leituras(inf),
        origem_do_consumo=", ".join(
            dict.fromkeys(
                ORIGENS.get(codigo, codigo)
                for det in filhos(inf, "det")
                if (codigo := _valor(det, "prod/indOrigemQtd"))
            )
        ),
        proxima_leitura=_data(_valor(fatura, "dProxLeitura")),
        unidades_atendidas=_unidades_atendidas(inf),
        mensagem_fiscal=_valor(inf, "infAdic/infAdFisco"),
        mensagens=[texto(no) or "" for no in filhos(primeiro(inf, "infAdic"), "infCpl")],
        qr_code=_valor(nfag, "infNFAgSupl/qrCodNFAg"),
    )
    g_sub = primeiro(inf, "gSub")
    if g_sub is not None:
        chave = _valor(g_sub, "chNFAg")
        dados.referencias.append(
            (
                "SUBSTITUI A",
                f"NFAg {numero_da_chave(chave)} chave {chave} motivo {_valor(g_sub, 'motSub')}",
            )
        )
    dados.retencoes_e_taxas = [
        (rotulo, moeda(_valor(total, caminho)))
        for rotulo, caminho in (
            ("PIS", "vRetTribTot/vRetPIS"),
            ("COFINS", "vRetTribTot/vRetCofins"),
            ("IRPJ", "vRetTribTot/vIRRF"),
            ("CSLL", "vRetTribTot/vRetCSLL"),
            ("TFS", "vTFS"),
            ("TFU", "vTFU"),
        )
    ]
    for historico in filhos(primeiro(inf, "gAgencia"), "gHistCons"):
        volumes = {}
        for cons in filhos(historico, "gCons"):
            unidade = _valor(cons, "uMed")
            volumes[_valor(cons, "CompetFat")] = (
                f"{quantia(_valor(cons, 'volFat'))} {UNIDADES.get(unidade, unidade)}".strip()
            )
        dados.historico.append(
            (_valor(historico, "xHistorico"), volumes, quantia(_valor(historico, "medMensal")))
        )
    qualidade = primeiro(inf, "gQualiAgua")
    if qualidade is not None:
        dados.sistema_de_abastecimento = _valor(qualidade, "SistemaAbast")
        dados.competencia_da_analise = competencia(_valor(qualidade, "CompetAnalise"))
        dados.analises = [
            (_valor(a, "xItemAnalisado"), tuple(_valor(a, tag) for tag in ANALISE))
            for a in filhos(qualidade, "gAnalise")
        ]
        dados.conclusao = _valor(qualidade, "Conclusao")
    if fatura is not None:
        dados.pagamento = [
            ("MÊS DE REFERÊNCIA", competencia(_valor(fatura, "CompetFat"))),
            ("VENCIMENTO", _data(_valor(fatura, "dVencFat"))),
            ("VALOR TOTAL DA FATURA", moeda(_valor(total, "vTotDFe"))),
            (
                "DÉBITO AUTOMÁTICO",
                _valor(fatura, "codDebAuto")
                or " / ".join(
                    filter(None, (_valor(fatura, "codBanco"), _valor(fatura, "codAgencia")))
                ),
            ),
            ("Nº FAT. / MAT.", _valor(fatura, "nFat") or _valor(ligacao, "idLigacao")),
            ("CÓDIGO DE BARRAS", _valor(fatura, "codBarras")),
            ("PIX", _valor(fatura, "gPIX/urlQRCodePIX")),
        ]
    return dados


def gerar_danfag(dados: DadosDanfag) -> bytes:
    from app.danfe.danfag_desenho import desenhar_danfag

    return desenhar_danfag(dados)


__all__ = ["DadosDanfag", "ItemDanfag", "extrair_danfag", "gerar_danfag"]
