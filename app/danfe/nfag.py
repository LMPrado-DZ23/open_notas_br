"""DANFAG — documento auxiliar da NFAg, gerado do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: MOC NFAg, Anexo II, v1.02 (`sources/oficiais/insumos-2026-12-03/nfag/manuais/Anexo-II-Leiaute-
DANFAG-NFAg-v.1.02.pdf`). O anexo **não regula posições** (§2.3 a §2.13: "Não estão reguladas as posições e
localização"); regula o conteúdo de cada seção, e é isso que sai aqui, de cima para baixo, só com o que está no XML
(§2.1: "vedada a inclusão de informações que não estejam presentes no respectivo arquivo XML [...] exceto o
protocolo de autorização"):

- Divisão I (§2.2): razão social, CNPJ com máscara, endereço sem país e o texto do documento auxiliar;
- Divisão II (§2.3): nome (e o nome adicional), CNPJ/CPF/idOutros, endereço, cliente (`ligacao/idCodCliente`),
  matrícula (`ligacao/idLigacao`), número da fatura, vencimento, total a pagar (`vNF`), mês de referência e tipo
  de ligação;
- Divisão III (§2.4): número, série, data de emissão (dd/mm/aaaa), "Consulte pela Chave de Acesso em" com o
  endereço do QR Code e a chave em 11 blocos de 4, "Protocolo de autorização:" com data e hora — suprimido na
  contingência, que imprime "EMITIDA EM CONTINGÊNCIA" (Visão Geral §11.1) — e o QR Code de `infNFAgSupl/qrCodNFAg`;
- Divisão IV (§2.5): itens (descrição, unidade, quantidade, preço unitário, valor, IBS estadual, IBS municipal e CBS
  com as alíquotas), com sinal negativo para `cClass` de dedução, e a linha "TOTAL";
- §2.6: PIS, COFINS, TFS e TFU; §2.7: leituras por medidor (datas, leitura anterior e atual, consumo, origem);
  §2.9: histórico de consumo; §2.10: qualidade da água; §2.12: informações complementares (`infCpl`); §2.13:
  pagamento (referência, vencimento, `vTotDFe`, débito automático, código de barras e PIX).

Acréscimo do motor, que o Anexo II não prevê (como o DANFE-COM): na NFAg substituta, a NFAg substituída (número, chave
e motivo do `gSub`); na NFAg agregadora (`tpFat` 5), cada item é a NFAg agregada (`chNFAgAnt`) com o `vTotDFe` dela.
Os dois saem do próprio XML (§2.1).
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
from app.danfe.nfcom import _cnpj_cpf, _data, _endereco, _valor, moeda, total_do_dfe
from app.danfe.pagina import ESCURO, Folhas, duas_passadas
from notasbr.xml_util import filhos, local, navegar, parse_seguro, primeiro, texto

DOCUMENTO = "nfag"
TITULO = "Documento Auxiliar da Nota Fiscal da Água e Saneamento Eletrônica"
#: `uMed` (Anexo I, campos 99 e 112): 1 m3, 2 litros, 5 unidade, 6 tonelada.
UNIDADES = {"1": "m³", "2": "L", "5": "UN", "6": "t"}
#: `tpLigacao` e `indOrigemQtd` saem com o código do XML: o Anexo II pede o campo, não um texto.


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
    itens: list[tuple[str, str]] = field(default_factory=list)
    tributos_e_taxas: list[tuple[str, str]] = field(default_factory=list)
    leituras: list[tuple[str, str]] = field(default_factory=list)
    historico: list[tuple[str, str]] = field(default_factory=list)
    qualidade: list[tuple[str, str]] = field(default_factory=list)
    pagamento: list[tuple[str, str]] = field(default_factory=list)
    mensagem_fiscal: str = ""
    mensagem_contribuinte: str = ""
    qr_code: str = ""


def _aliquota(no, tag: str) -> str:
    valor = _valor(no, tag)
    return f"{valor.replace('.', ',')}%" if valor else ""


def _item(det) -> tuple[tuple[str, str], Decimal]:
    agregadora = primeiro(det, "gAgregadora")
    if agregadora is not None:
        valor = _valor(agregadora, "vTotDFe")
        return (
            f"NFAg agregada {det.get('chNFAgAnt') or ''}",
            f"cClass {_valor(agregadora, 'cClass')} / {moeda(valor)}",
        ), exigir_decimal(valor, "vTotDFe")
    prod = primeiro(det, "prod")
    ibscbs = navegar(det, "imposto/IBSCBS/gIBSCBS")
    sinal = -1 if _valor(prod, "cClass").startswith("5") else 1
    # Item de devolução sai negativo (os totais o multiplicam por -1), com "Devolução" entre parênteses na descrição (Anexo II v1.02, seção dos itens).
    devolucao = _valor(prod, "indDevolucao") == "1"
    if devolucao:
        sinal = -sinal
    colunas = [
        UNIDADES.get(_valor(prod, "uMed"), _valor(prod, "uMed")),
        _valor(prod, "qFaturada"),
        moeda(_valor(prod, "vItem")),
        moeda(_valor(prod, "vProd"), sinal=sinal),
    ]
    if ibscbs is not None:
        for grupo, aliquota, valor in (
            ("gIBSUF", "pIBSUF", "vIBSUF"),
            ("gIBSMun", "pIBSMun", "vIBSMun"),
            ("gCBS", "pCBS", "vCBS"),
        ):
            no = primeiro(ibscbs, grupo)
            colunas.append(f"{_aliquota(no, aliquota)} {moeda(_valor(no, valor), sinal=sinal)}")
    descricao = _valor(prod, "xProd") + (" (Devolução)" if devolucao else "")
    return (descricao, " / ".join(colunas)), exigir_decimal(_valor(prod, "vProd"), "vProd") * sinal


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
            ("MÊS DE REFERÊNCIA", _valor(fatura, "CompetFat")),
            ("TIPO DE LIGAÇÃO", _valor(ligacao, "tpLigacao")),
        ],
        mensagem_fiscal=_valor(inf, "infAdic/infAdFisco"),
        mensagem_contribuinte=" ".join(
            texto(no) or "" for no in filhos(primeiro(inf, "infAdic"), "infCpl")
        ),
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
    soma = Decimal(0)
    for det in filhos(inf, "det"):
        linha, valor = _item(det)
        dados.itens.append(linha)
        soma += valor
    dados.itens.append(("TOTAL", moeda(sem_residuo(soma))))
    dados.tributos_e_taxas = [
        (rotulo, moeda(_valor(total, tag)))
        for rotulo, tag in (
            ("PIS", "vPIS"),
            ("COFINS", "vCOFINS"),
            ("TFS", "vTFS"),
            ("TFU", "vTFU"),
        )
    ]
    medidas = {
        _valor(navegar(det, "prod/gMedicao"), "nMed"): navegar(det, "prod/gMedicao/gMedida")
        for det in filhos(inf, "det")
    }
    origens = {
        _valor(navegar(det, "prod/gMedicao"), "nMed"): _valor(det, "prod/indOrigemQtd")
        for det in filhos(inf, "det")
    }
    for medidor in filhos(inf, "gMed"):
        medida = medidas.get(medidor.get("nMed") or "")
        dados.leituras.append(
            (
                f"MEDIDOR {_valor(medidor, 'idMedidor')}",
                f"leitura anterior {_data(_valor(medidor, 'dMedAnt'))} {_valor(medida, 'vMedAnt')}   "
                f"leitura atual {_data(_valor(medidor, 'dMedAtu'))} {_valor(medida, 'vMedAtu')}   "
                f"consumo medido {_valor(medida, 'vMed')} "
                f"{UNIDADES.get(_valor(medida, 'uMed'), _valor(medida, 'uMed'))}   "
                f"origem {origens.get(medidor.get('nMed') or '', '')}",
            )
        )
    if fatura is not None:
        dados.leituras.append(("PRÓXIMA LEITURA", _data(_valor(fatura, "dProxLeitura"))))
    for historico in filhos(primeiro(inf, "gAgencia"), "gHistCons"):
        meses = "; ".join(
            f"{_valor(cons, 'CompetFat')}: {_valor(cons, 'volFat')}"
            for cons in filhos(historico, "gCons")
        )
        dados.historico.append(
            (_valor(historico, "xHistorico"), f"{meses} (média {_valor(historico, 'medMensal')})")
        )
    qualidade = primeiro(inf, "gQualiAgua")
    if qualidade is not None:
        dados.qualidade.append(("SISTEMA DE ABASTECIMENTO", _valor(qualidade, "SistemaAbast")))
        for analise in filhos(qualidade, "gAnalise"):
            dados.qualidade.append(
                (
                    _valor(analise, "xItemAnalisado"),
                    f"mínimo {_valor(analise, 'nAmostraMinima')}   realizadas "
                    f"{_valor(analise, 'nAmostraAnalisada')}   fora do padrão {_valor(analise, 'nAmostraFPadrao')}",
                )
            )
        dados.qualidade.append(("CONCLUSÃO", _valor(qualidade, "Conclusao")))
    if fatura is not None:
        dados.pagamento = [
            ("MÊS DE REFERÊNCIA", _valor(fatura, "CompetFat")),
            ("VENCIMENTO", _data(_valor(fatura, "dVencFat"))),
            ("VALOR TOTAL DA FATURA", moeda(_valor(total, "vTotDFe"))),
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


def _avisos(dados: DadosDanfag) -> list[str]:
    return avisos_sem_valor_fiscal(
        DOCUMENTO,
        dados.ambiente,
        dados.protocolo,
        tipo_emissao=dados.tipo_emissao,
        status=dados.status,
    )


def _cabecalho(f: Folhas, dados: DadosDanfag) -> float:
    from reportlab.lib.units import mm

    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DANFAG")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(margem, y - 4 * mm, TITULO)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(f.largura - margem, y, f"NFAg {dados.numero}  Série {dados.serie}")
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


def _rodape(f: Folhas, _dados: DadosDanfag) -> None:
    from reportlab.lib.units import mm

    f.pdf.setFont("Helvetica", 5.8)
    f.pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado por open_notas_br a partir do XML (MOC NFAg, Anexo II v1.02); o XML autorizado prevalece.",
    )


def _protocolo(dados: DadosDanfag) -> list[tuple[str, str]]:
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


def _quadros(f: Folhas, dados: DadosDanfag) -> None:
    f.bloco("EMITENTE", [*dados.emitente, ("", TITULO)])
    f.bloco("DESTINATÁRIO / LIGAÇÃO", dados.destinatario)
    f.bloco(
        "IDENTIFICAÇÃO DA NFAG",
        [
            ("NÚMERO / SÉRIE", f"{dados.numero} / {dados.serie}"),
            ("DATA DE EMISSÃO", dados.emissao),
            ("CONSULTE PELA CHAVE DE ACESSO EM", dados.qr_code.split("?", 1)[0]),
            ("CHAVE DE ACESSO", chave_em_blocos(dados.chave)),
            *_protocolo(dados),
        ],
    )
    if dados.referencias:
        f.bloco("REFERÊNCIA A OUTRO DOCUMENTO", dados.referencias)
    f.bloco(
        "ITENS DA FATURA (UNID. / QUANT. / PREÇO UNIT. R$ / VALOR R$ / IBS ESTADUAL / IBS MUNICIPAL / CBS)",
        dados.itens,
    )
    f.bloco("TRIBUTOS E TAXAS", dados.tributos_e_taxas)
    if dados.leituras:
        f.bloco("INFORMAÇÕES DAS LEITURAS", dados.leituras)
    if dados.historico:
        f.bloco("HISTÓRICO DE CONSUMO", dados.historico)
    if dados.qualidade:
        f.bloco("QUALIDADE DA ÁGUA", dados.qualidade)
    f.bloco(
        "ÁREA DE MENSAGEM FISCAL",
        [("INFORMAÇÕES FISCAIS", dados.mensagem_fiscal), *[("AVISO", a) for a in _avisos(dados)]],
    )
    if dados.mensagem_contribuinte:
        f.bloco("INFORMAÇÕES COMPLEMENTARES", [("INFORMAÇÕES", dados.mensagem_contribuinte)])
    if dados.pagamento:
        f.bloco("INFORMAÇÕES DE PAGAMENTO", dados.pagamento)
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE", qr)


def gerar_danfag(dados: DadosDanfag) -> bytes:
    repetidos = para_repetir(dados)

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DANFAG {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, repetidos),
            rodape=lambda f: _rodape(f, repetidos),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = ["DadosDanfag", "extrair_danfag", "gerar_danfag"]
