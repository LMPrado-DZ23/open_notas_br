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
- §2.5: leituras por equipamento (tipo, datas, leitura anterior e atual, consumo medido, origem do consumo faturado
  ou o motivo da não leitura) e a próxima leitura;
- §2.6: itens (descrição, consumo faturado, tarifa, valor, CFOP, ICMS com base, IBS estadual, IBS municipal e CBS
  com as alíquotas), com sinal negativo para `cClass` de dedução, e a linha "TOTAL";
- §2.7: ICMS, PIS, COFINS e taxa regulatória; as retenções federais saem zeradas como no XML (`vRetTribTot`);
- §2.8: histórico de consumo; §2.9: `infAdFat`, `infAdReg`, `infAdFisco` e `infCpl`;
- §2.10: pagamento (referência, apresentação, vencimento, `vTotDFe`, fatura, endereço de entrega, débito automático,
  código de barras e PIX).

Na NFGás substituta (§2.4) sai o número, a chave e o motivo da substituição (`gSub`; da NF em papel, `gNF`, número,
série e CNPJ); na agregadora (`tpFat` 3), cada item é a NFGás agregada (`chNFGasAnt`) com o `vTotDFe` dela. Não sai o
mascaramento do CPF (§2.3: "a critério do emissor").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from reportlab.pdfgen import canvas

from app.danfe.base import ErroRepresentacao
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
from app.danfe.formatos import exigir_decimal, numero_da_chave, para_repetir
from app.danfe.nfcom import _cnpj_cpf, _data, _endereco, _valor, moeda
from app.danfe.pagina import ESCURO, Folhas, duas_passadas
from notasbr.xml_util import filhos, local, navegar, parse_seguro, primeiro, texto

DOCUMENTO = "nfgas"
TITULO = "Documento Auxiliar da Nota Fiscal Eletrônica do Gás"
#: `uMed` (Anexo I): 1 m3, 2 unidade de energia da tarifa (o motor só aceita as duas).
UNIDADES = {"1": "m³", "2": "un"}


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
    itens: list[tuple[str, str]] = field(default_factory=list)
    tributos_e_taxas: list[tuple[str, str]] = field(default_factory=list)
    leituras: list[tuple[str, str]] = field(default_factory=list)
    historico: list[tuple[str, str]] = field(default_factory=list)
    pagamento: list[tuple[str, str]] = field(default_factory=list)
    mensagens: list[tuple[str, str]] = field(default_factory=list)
    qr_code: str = ""


def _aliquota(no, tag: str) -> str:
    valor = _valor(no, tag)
    return f"{valor.replace('.', ',')}%" if valor else ""


def _tarifas(normal) -> str:
    valores = [moeda(_valor(t, "vTarifAplic")) for t in filhos(normal, "gTarif")]
    return " e ".join(valores)


def _substituida(g_sub) -> str:
    """Anexo II §2.4: "Para NFGas substituta, incluir número da nota fiscal substituída (nNF), chave de acesso (chNFGas)
    e motivo da substituição (motSub)"."""
    chave, papel = _valor(g_sub, "chNFGas"), primeiro(g_sub, "gNF")
    if papel is not None:
        origem = (
            f"NF em papel {_valor(papel, 'nNF')} série {_valor(papel, 'serie')} "
            f"CNPJ {_cnpj_cpf(_valor(papel, 'CNPJ'))}"
        )
    else:
        origem = f"NFGás {numero_da_chave(chave)} chave {chave}"
    return f"{origem} motivo {_valor(g_sub, 'motSub')}"


def _item(det) -> tuple[tuple[str, str], Decimal]:
    agregadora = primeiro(det, "gAgregadora")
    if agregadora is not None:
        # Faturamento agregador: o item é a NFGás agregada, com o valor total dela.
        valor = _valor(agregadora, "vTotDFe")
        return (
            f"NFGás agregada {det.get('chNFGasAnt') or ''}",
            f"cClass {_valor(agregadora, 'cClass')} / {moeda(valor)}",
        ), exigir_decimal(valor, "vTotDFe")
    normal = primeiro(det, "gNormal")
    prod = primeiro(normal, "prod")
    imposto = primeiro(normal, "imposto")
    ibscbs = navegar(imposto, "IBSCBS/gIBSCBS")
    sinal = -1 if _valor(prod, "cClass").startswith("5") else 1
    # Anexo II §2.6: item de devolução sai negativo, com "devolução" entre parênteses na descrição.
    devolucao = _valor(prod, "indDevolucao") == "1"
    if devolucao:
        sinal = -sinal
    icms = next(
        (g for g in (imposto if imposto is not None else ()) if local(g.tag).startswith("ICMS")),
        None,
    )
    colunas = [
        f"CFOP {_valor(prod, 'CFOP')}" if _valor(prod, "CFOP") else "",
        UNIDADES.get(_valor(prod, "uMed"), _valor(prod, "uMed")),
        _valor(prod, "qFaturada"),
        f"tarifa {_tarifas(normal)}" if _tarifas(normal) else "",
        moeda(_valor(prod, "vProd"), sinal=sinal),
    ]
    if icms is not None and _valor(icms, "vICMS"):
        colunas.append(
            f"ICMS base {moeda(_valor(icms, 'vBC'), sinal=sinal)} {_aliquota(icms, 'pICMS')} "
            f"{moeda(_valor(icms, 'vICMS'), sinal=sinal)}"
        )
    if ibscbs is not None:
        for grupo, aliquota, valor in (
            ("gIBSUF", "pIBSUF", "vIBSUF"),
            ("gIBSMun", "pIBSMun", "vIBSMun"),
            ("gCBS", "pCBS", "vCBS"),
        ):
            no = primeiro(ibscbs, grupo)
            colunas.append(f"{_aliquota(no, aliquota)} {moeda(_valor(no, valor), sinal=sinal)}")
    linha = " / ".join(coluna for coluna in colunas if coluna)
    descricao = _valor(prod, "xProd") + (" (devolução)" if devolucao else "")
    return (descricao, linha), exigir_decimal(_valor(prod, "vProd"), "vProd") * sinal


def _leituras(inf, dados: DadosDanfgas) -> None:
    medidas: dict[str, object] = {}
    origens: dict[str, str] = {}
    motivos: dict[str, str] = {}
    for det in filhos(inf, "det"):
        medicao = navegar(det, "gNormal/prod/gMedicao")
        nmed = _valor(medicao, "nMed")
        medidas[nmed] = primeiro(medicao, "gMedida")
        origens[nmed] = _valor(det, "gNormal/prod/indOrigemQtd")
        motivos[nmed] = _valor(medicao, "tpMotNaoLeitura")
    for medidor in filhos(inf, "gMed"):
        nmed = medidor.get("nMed") or ""
        medida = medidas.get(nmed)
        tipo = f"tipo {_valor(medidor, 'tpEqp')}"
        if _valor(medidor, "tpMedidor"):
            tipo += f" / {_valor(medidor, 'tpMedidor')}"
        consumo = (
            f"consumo medido {_valor(medida, 'vMed')} "
            f"{UNIDADES.get(_valor(medida, 'uMed'), _valor(medida, 'uMed'))}"
            if medida is not None
            else f"sem leitura, motivo {motivos.get(nmed, '')}"
        )
        dados.leituras.append(
            (
                f"EQUIPAMENTO {_valor(medidor, 'idEqp')}",
                f"{tipo}   leitura anterior {_data(_valor(medidor, 'dMedAnt'))} {_valor(medidor, 'vMedAnt')}   "
                f"leitura atual {_data(_valor(medidor, 'dMedAtu'))} {_valor(medidor, 'vMedAtu')}   {consumo}   "
                f"origem {origens.get(nmed, '')}",
            )
        )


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
            ("TIPO DE INSTALAÇÃO", _valor(instalacao, "tpInstalacao")),
            ("CLASSE DE CONSUMO", _valor(instalacao, "tpClasse")),
        ],
        identificacao=[
            ("MODELO", _valor(inf, "ide/mod")),
            ("FINALIDADE", _valor(inf, "ide/finNFGas")),
            ("TIPO DE FATURAMENTO", _valor(inf, "ide/tpFat")),
        ],
        qr_code=_valor(nfgas, "infNFGasSupl/qrCodNFGas"),
    )
    g_sub = primeiro(inf, "gSub")
    if g_sub is not None:
        dados.identificacao.append(("SUBSTITUI A", _substituida(g_sub)))
    soma = Decimal(0)
    for det in filhos(inf, "det"):
        linha, valor = _item(det)
        dados.itens.append(linha)
        soma += valor
    dados.itens.append(("TOTAL", moeda(sem_residuo(soma))))
    dados.tributos_e_taxas = [
        (rotulo, moeda(_valor(total, caminho)))
        for rotulo, caminho in (
            ("ICMS", "ICMSTot/vICMS"),
            ("PIS", "vPIS"),
            ("COFINS", "vCOFINS"),
            ("TAXA REGULATÓRIA", "vTxReg"),
            ("IRPJ RETIDO", "vRetTribTot/vIRRF"),
            ("CSLL RETIDA", "vRetTribTot/vRetCSLL"),
            ("PIS RETIDO", "vRetTribTot/vRetPIS"),
            ("COFINS RETIDA", "vRetTribTot/vRetCofins"),
        )
    ]
    _leituras(inf, dados)
    if fatura is not None:
        dados.leituras.append(("PRÓXIMA LEITURA", _data(_valor(fatura, "dProxLeitura"))))
    for historico in filhos(primeiro(inf, "gAgencia"), "gHistCons"):
        meses = "; ".join(
            f"{_valor(cons, 'CompetFat')}: consumo {_valor(cons, 'consumo') or '-'} em "
            f"{_valor(cons, 'qtdDias')} dias, valor {moeda(_valor(cons, 'vFat'))}"
            for cons in filhos(historico, "gCons")
        )
        dados.historico.append(
            (
                _valor(historico, "xHistorico"),
                f"{meses} (média mensal {_valor(historico, 'medMensal')})",
            )
        )
    dados.mensagens = [
        (rotulo, valor)
        for rotulo, valor in (
            ("INFORMAÇÕES DA FATURA", _valor(fatura, "infAdFat")),
            ("INFORMAÇÕES DA REGULAÇÃO", _valor(inf, "gAgencia/infAdReg")),
            ("INFORMAÇÕES FISCAIS", _valor(inf, "infAdic/infAdFisco")),
            (
                "INFORMAÇÕES COMPLEMENTARES",
                " ".join(texto(no) or "" for no in filhos(primeiro(inf, "infAdic"), "infCpl")),
            ),
        )
        if valor
    ]
    if fatura is not None:
        dados.pagamento = [
            ("MÊS DE REFERÊNCIA", _valor(fatura, "CompetFat")),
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


def _avisos(dados: DadosDanfgas) -> list[str]:
    return avisos_sem_valor_fiscal(
        DOCUMENTO,
        dados.ambiente,
        dados.protocolo,
        tipo_emissao=dados.tipo_emissao,
        status=dados.status,
    )


def _cabecalho(f: Folhas, dados: DadosDanfgas) -> float:
    from reportlab.lib.units import mm

    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DANFGas")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(margem, y - 4 * mm, TITULO)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(f.largura - margem, y, f"NFGás {dados.numero}  Série {dados.serie}")
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(
        f.largura - margem, y - 4 * mm, f"Emissão {dados.emissao}   FL {f.folha}/{f.total}"
    )
    desenhar_avisos(
        pdf,
        _avisos(dados),
        x_inicio=ZONA_AVISO_PAISAGEM[0],
        x_fim=ZONA_AVISO_PAISAGEM[1],
        y=y,
        tamanho_maximo=8,
    )
    return y - 10 * mm


def _rodape(f: Folhas, _dados: DadosDanfgas) -> None:
    from reportlab.lib.units import mm

    f.pdf.setFont("Helvetica", 5.8)
    f.pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado por open_notas_br a partir do XML (MOC NFGas, Anexo II v1.00a); o XML autorizado prevalece.",
    )


def _protocolo(dados: DadosDanfgas) -> list[tuple[str, str]]:
    if fatura_em_contingencia(DOCUMENTO, dados.tipo_emissao, dados.protocolo):
        # Anexo II §2.4: o protocolo é suprimido; Visão Geral §11.1: "EMITIDA EM CONTINGÊNCIA".
        return [
            ("PROTOCOLO DE AUTORIZAÇÃO:", linha) for linha in TEXTOS_CONTINGENCIA_FATURA[DOCUMENTO]
        ]
    return [
        (
            "PROTOCOLO DE AUTORIZAÇÃO:",
            protocolo_com_data(
                dados.protocolo, dados.data_autorizacao, ausente="sem protocolo no XML"
            ),
        )
    ]


def _quadros(f: Folhas, dados: DadosDanfgas) -> None:
    f.bloco("EMITENTE", [*dados.emitente, ("", TITULO)])
    f.bloco("DESTINATÁRIO / INSTALAÇÃO", dados.destinatario)
    f.bloco(
        "IDENTIFICAÇÃO DA NFGÁS",
        [
            ("NÚMERO / SÉRIE", f"{dados.numero} / {dados.serie}"),
            ("DATA DE EMISSÃO", dados.emissao),
            *dados.identificacao,
            ("CONSULTE PELA CHAVE DE ACESSO EM", dados.qr_code.split("?", 1)[0]),
            ("CHAVE DE ACESSO", chave_em_blocos(dados.chave)),
            *_protocolo(dados),
        ],
    )
    f.bloco(
        "ITENS DA FATURA (CFOP / UNID. / CONSUMO / TARIFA / VALOR R$ / ICMS / IBS ESTADUAL / IBS MUNICIPAL / CBS)",
        dados.itens,
    )
    f.bloco("TRIBUTOS E TAXAS", dados.tributos_e_taxas)
    if dados.leituras:
        f.bloco("INFORMAÇÕES DAS LEITURAS", dados.leituras)
    if dados.historico:
        f.bloco("HISTÓRICO DE CONSUMO", dados.historico)
    f.bloco(
        "AVISOS E INFORMAÇÕES COMPLEMENTARES",
        [*dados.mensagens, *[("AVISO", a) for a in _avisos(dados)]],
    )
    if dados.pagamento:
        f.bloco("INFORMAÇÕES DE PAGAMENTO", dados.pagamento)
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE", qr)


def gerar_danfgas(dados: DadosDanfgas) -> bytes:
    repetidos = para_repetir(dados)

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DANFGas {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, repetidos),
            rodape=lambda f: _rodape(f, repetidos),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = ["DadosDanfgas", "extrair_danfgas", "gerar_danfgas"]
