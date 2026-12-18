"""DABPE — documento auxiliar do BP-e, gerado do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: MOC BP-e 1.00b, Anexo II (`sources/oficiais/insumos-2026-12-03/bpe/manuais/MOC-BPe-Anexo-II-DABPE-v1.00b.pdf`).
O anexo **não regula posições** (§2.2.3: "Não estão reguladas as posições") e admite papel A4 (§2.3.1: "não existe
restrição que se imprima o DABPE em outros tamanhos de papel, como, por exemplo A4"); regula o conteúdo de cada
divisão, e é isso que sai aqui, de cima para baixo:

- Divisão I (§2.2.1, opcional): CNPJ com máscara, razão social e endereço da agência, quando o XML a traz;
- Divisão II (§2.2.2): CNPJ com máscara, razão social e endereço do emitente e o texto "Documento Auxiliar do Bilhete
  de Passagem Eletrônico";
- Divisão III (§2.2.3): origem e destino (município e UF; "EX" no exterior), data e hora do embarque, poltrona,
  plataforma, prefixo, linha (percurso) e tipo de serviço — uma vez por trecho, com "CONEXÃO" entre travessões a partir
  do segundo. O XML só tem os municípios de início e fim **da viagem** (`ide`, Anexo I campos 19 e 21); o `infViagem`
  não tem município por trecho (campos 99 a 111). Com um trecho, ele é a viagem; com conexão, a origem e o destino da
  viagem saem uma vez, antes dos trechos, e cada trecho sai com a linha (percurso), sem dizer que vai da origem ao
  destino finais. A data e a hora do primeiro trecho são as do embarque (`dhEmb`, campo 88); as da conexão, `dhConexao`
  (campo 107);
- Divisão IV (§2.2.4): componentes, valor total, desconto, valor a pagar (só com desconto), formas de pagamento,
  valor pago e troco, com vírgula decimal e ponto de milhar;
- Divisão V (§2.2.5): "Consulte pela Chave de Acesso em" e a chave em 11 blocos de quatro dígitos;
- Divisão VI (§2.2.6): "PASSAGEIRO: DOC:", documento e nome, ou "PASSAGEIRO NÃO IDENTIFICADO"; com desconto,
  "TIPO DE DESCONTO:";
- Divisão VII (§2.2.7): número, série, data e hora de emissão e "Protocolo de autorização:" com data e hora (suprimido
  na contingência); a 2ª via da contingência leva "Via do Estabelecimento" ao lado da emissão;
- Divisão X (§2.2.9): o QR Code de `infBPeSupl/qrCodBPe`;
- Divisão XI (§2.2.10): `infAdFisco`, "EMITIDO EM CONTINGÊNCIA / Pendente de autorização" (abaixo do cabeçalho e
  abaixo da identificação) e, em homologação, "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO", travessão, "SEM VALOR FISCAL";
- Divisão XII (§2.2.11): `infCpl`.

A Divisão IX (Boarding Pass PDF417, §2.2.8) é opcional e este motor não preenche `boardPassBPe`: não é impressa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    TEXTO_BPE_CONTINGENCIA,
    TEXTO_VIA_ESTABELECIMENTO,
    TRAVESSAO,
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    bpe_em_contingencia,
    chave_em_blocos,
    contingencia_atual,
    data_hora_completa,
    desenhar_avisos,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.pagina import ESCURO, Folhas, duas_passadas
from app.danfse.localidades import municipio
from notasbr.xml_util import filhos, local, parse_seguro, primeiro, texto_em

TITULO = "Documento Auxiliar do Bilhete de Passagem Eletrônico"
#: Raízes com DABPE: o BP-e normal e o BP-e TA (o TM não tem documento auxiliar).
RAIZES = ("BPe", "BPeTA")
#: MOC BP-e 1.00b Anexo I, campo 103 (`tpServ`): tipo do serviço da viagem (Divisão III, "Tipo (ou Classe)"); 10 e 11
#: pela NT BP-e 2021.001 §3 ("10-Cama, 11-Micro-ônibus"). Código fora da tabela sai como o código.
SERVICOS = {
    "1": "CONVENCIONAL COM SANITÁRIO",
    "2": "CONVENCIONAL SEM SANITÁRIO",
    "3": "SEMILEITO",
    "4": "LEITO COM AR CONDICIONADO",
    "5": "LEITO SEM AR CONDICIONADO",
    "6": "EXECUTIVO",
    "7": "SEMIURBANO",
    "8": "LONGITUDINAL",
    "9": "TRAVESSIA",
    "10": "CAMA",
    "11": "MICRO-ÔNIBUS",
}
#: Anexo I, campo 123 (`tpComp`): componentes do valor (Divisão IV).
COMPONENTES = {
    "01": "TARIFA",
    "02": "PEDÁGIO",
    "03": "TAXA EMBARQUE",
    "04": "SEGURO",
    "05": "TAXA DE MANUTENÇÃO RODOVIA (TMR)",
    "06": "SERVIÇOS DE VENDA INTEGRADA (SVI)",
    "99": "OUTROS",
}
#: BP-e TA: `tpServ` 12 e 13 e `tpComp` do layout da NT BP-e TA 2025.002 v2.00 (campos 101 e 115).
SERVICOS_TA = {"12": "COMERCIAL", "13": "EXECUTIVO"}
COMPONENTES_TA = {
    "01": "TARIFA",
    "03": "TAXA EMBARQUE",
    "06": "BAGAGEM",
    "07": "RESERVA DE ASSENTOS",
    "08": "TRANSPORTE DE ANIMAIS",
    "99": "OUTROS",
}
#: Anexo I, campo 161 (`tPag`); o 06 (PIX) é da documentação do `tPag` no XSD vigente.
PAGAMENTOS = {
    "01": "DINHEIRO",
    "02": "CHEQUE",
    "03": "CARTÃO DE CRÉDITO",
    "04": "CARTÃO DE DÉBITO",
    "05": "VALE TRANSPORTE",
    "06": "PIX",
    "99": "OUTROS",
}
#: Anexo I, campo 93 (`tpDoc`) do passageiro.
DOCUMENTOS = {"1": "RG", "2": "TÍTULO DE ELEITOR", "3": "PASSAPORTE", "4": "CNH", "5": "OUTROS"}


@dataclass(slots=True)
class TrechoDabpe:
    origem: str
    destino: str
    data: str
    horario: str
    poltrona: str
    plataforma: str
    prefixo: str
    linha: str
    tipo: str
    conexao: bool


@dataclass(slots=True)
class DadosDabpe:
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
    emitente_endereco: str = ""
    agencia_nome: str = ""
    agencia_cnpj: str = ""
    agencia_endereco: str = ""
    #: Município e UF de início e fim da viagem (`ide`).
    origem: str = ""
    destino: str = ""
    trechos: list[TrechoDabpe] = field(default_factory=list)
    componentes: list[tuple[str, str]] = field(default_factory=list)
    valor_total: str = ""
    #: IBS, CBS e o total do DF-e (`vTotDFe`), só quando este difere do valor total (IBS e CBS por fora, de 2027 em
    #: diante): o MOC (Anexo II §2.2.4) não traz esses campos, e o rótulo deles é próprio (docs/DECISOES.md).
    ibs: str = ""
    cbs: str = ""
    total_dfe: str = ""
    desconto: str = ""
    a_pagar: str = ""
    pagamentos: list[tuple[str, str]] = field(default_factory=list)
    valor_pago: str = ""
    troco: str = ""
    passageiro: str = ""
    tipo_desconto: str = ""
    mensagem_fiscal: str = ""
    mensagem_contribuinte: str = ""
    qr_code: str = ""


def _valor(no, caminho: str) -> str:
    """Texto do caminho a partir de `no`; nó ou caminho ausente dá vazio, nunca um valor suposto."""
    return texto_em(no, caminho) or ""


def _ibs_cbs_por_fora(inf, *, valor_total: str) -> tuple[str, str, str]:
    """`(vIBS, vCBS, vTotDFe)` quando o total do DF-e difere do valor total do bilhete (IBS e CBS por fora, de 2027 em
    diante, NT 2026.004 v1.02 §4); `("", "", "")` quando é igual, ausente ou sem IBS e CBS no documento."""
    total_dfe = _valor(inf, "imp/vTotDFe")
    ibs = _valor(inf, "imp/IBSCBS/gIBSCBS/vIBS")
    cbs = _valor(inf, "imp/IBSCBS/gIBSCBS/gCBS/vCBS")
    if not (total_dfe and valor_total and ibs and cbs) or Decimal(total_dfe) == Decimal(
        valor_total
    ):
        return "", "", ""
    return ibs, cbs, total_dfe


def moeda(valor: str) -> str:
    """Vírgula nas casas decimais e ponto no milhar (Anexo II, §2.2.4)."""
    if valor == "":
        return ""
    return f"{Decimal(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _cnpj(valor: str) -> str:
    if len(valor) == 14:
        return f"{valor[:2]}.{valor[2:5]}.{valor[5:8]}/{valor[8:12]}-{valor[12:]}"
    return valor


def _endereco(no) -> str:
    """Endereço completo sem a indicação do país (§2.2.1 e §2.2.2)."""
    partes = [_valor(no, tag) for tag in ("xLgr", "nro", "xCpl", "xBairro")]
    cidade = " / ".join(filter(None, (_valor(no, "xMun"), _valor(no, "UF"))))
    return ", ".join(filter(None, [*partes, cidade, _valor(no, "CEP")]))


def _local(codigo: str, uf: str) -> str:
    """Município (pelo IBGE) e sigla da UF; exterior é "EX" (§2.2.3)."""
    if uf == "EX":
        return "EXTERIOR / EX"
    nome = (municipio(codigo) or (codigo,))[0]
    return f"{nome} / {uf}"


_DATA_HORA = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}:[0-9]{2})")


def _data_e_hora(valor: str) -> tuple[str, str]:
    achado = _DATA_HORA.match(valor)
    if not achado:
        return valor, ""
    return f"{achado[3]}/{achado[2]}/{achado[1]}", achado[4]


def _passageiro(passagem) -> str:
    """§2.2.6: "PASSAGEIRO: DOC:" com o documento e o nome, ou "PASSAGEIRO NÃO IDENTIFICADO"."""
    passageiro = primeiro(passagem, "infPassageiro")
    if passageiro is None:
        return "PASSAGEIRO NÃO IDENTIFICADO"
    tipo = _valor(passageiro, "tpDoc")
    nome_doc = _valor(passageiro, "xDoc") if tipo == "5" else DOCUMENTOS.get(tipo, tipo)
    return f"PASSAGEIRO: DOC: {nome_doc} {_valor(passageiro, 'nDoc')} {_valor(passageiro, 'xNome')}".upper()


def extrair_dabpe(xml: bytes) -> DadosDabpe:
    """Campos do DABPE a partir do `bpeProc` ou do `BPe` assinado."""
    raiz = parse_seguro(xml)
    if local(raiz.tag) == "BPeTM" or primeiro(raiz, "BPeTM") is not None:
        raise ErroRepresentacao(
            "o BP-e TM não tem documento auxiliar: o leiaute da NT BP-e 2020.002 v1.01 não tem o QR Code que a "
            "Divisão X do Anexo II exige"
        )
    bpe = (
        raiz
        if local(raiz.tag) in RAIZES
        else next((no for no in raiz if local(no.tag) in RAIZES), None)
    )
    inf = primeiro(bpe, "infBPe") if bpe is not None else None
    if bpe is None or inf is None:
        raise ErroRepresentacao("o XML não é um BP-e (sem BPe/infBPe)")
    aereo = local(bpe.tag) == "BPeTA"
    componentes = COMPONENTES_TA if aereo else COMPONENTES
    servicos = SERVICOS_TA if aereo else SERVICOS
    protocolo = next((no for no in raiz.iter() if local(no.tag) == "infProt"), None)
    ide, emit = primeiro(inf, "ide"), primeiro(inf, "emit")
    agencia, passagem, valores = (
        primeiro(inf, "agencia"),
        primeiro(inf, "infPassagem"),
        primeiro(inf, "infValorBPe"),
    )
    desconto = _valor(valores, "vDesconto")
    com_desconto = bool(desconto) and Decimal(desconto) > 0
    ibs, cbs, total_dfe = _ibs_cbs_por_fora(inf, valor_total=_valor(valores, "vBP"))
    dados = DadosDabpe(
        chave=(inf.get("Id") or "").removeprefix("BPe"),
        numero=_valor(ide, "nBP"),
        serie=_valor(ide, "serie"),
        emissao=data_hora_completa(_valor(ide, "dhEmi")),
        ambiente=_valor(ide, "tpAmb"),
        tipo_emissao=_valor(ide, "tpEmis"),
        protocolo=_valor(protocolo, "nProt"),
        status=_valor(protocolo, "cStat"),
        data_autorizacao=data_hora_completa(_valor(protocolo, "dhRecbto")),
        emitente_nome=_valor(emit, "xNome"),
        emitente_cnpj=_cnpj(_valor(emit, "CNPJ")),
        emitente_endereco=_endereco(primeiro(emit, "enderEmit")),
        agencia_nome=_valor(agencia, "xNome"),
        agencia_cnpj=_cnpj(_valor(agencia, "CNPJ")),
        agencia_endereco=_endereco(primeiro(agencia, "enderAgencia"))
        if agencia is not None
        else "",
        componentes=[
            (componentes.get(_valor(c, "tpComp"), _valor(c, "tpComp")), moeda(_valor(c, "vComp")))
            for c in filhos(valores, "Comp")
        ],
        valor_total=moeda(_valor(valores, "vBP")),
        ibs=moeda(ibs),
        cbs=moeda(cbs),
        total_dfe=moeda(total_dfe),
        desconto=moeda(desconto),
        a_pagar=moeda(_valor(valores, "vPgto")) if com_desconto else "",
        pagamentos=[
            (
                _valor(p, "xPag")
                if _valor(p, "tPag") == "99"
                else PAGAMENTOS.get(_valor(p, "tPag"), ""),
                moeda(_valor(p, "vPag")),
            )
            for p in filhos(inf, "pag")
        ],
        valor_pago=moeda(
            str(sum((Decimal(_valor(p, "vPag") or 0) for p in filhos(inf, "pag")), Decimal(0)))
        ),
        troco=moeda(_valor(valores, "vTroco")),
        passageiro=_passageiro(passagem),
        tipo_desconto=(
            _valor(valores, "xDesconto") or _valor(valores, "tpDesconto")
            if _valor(valores, "tpDesconto")
            else ""
        ),
        mensagem_fiscal=_valor(inf, "infAdic/infAdFisco") or _valor(inf, "imp/infAdFisco"),
        mensagem_contribuinte=_valor(inf, "infAdic/infCpl"),
        qr_code=_valor(bpe, "infBPeSupl/qrCodBPe"),
    )
    dados.origem = _local(_valor(ide, "cMunIni"), _valor(ide, "UFIni"))
    dados.destino = _local(_valor(ide, "cMunFim"), _valor(ide, "UFFim"))
    viagens = filhos(inf, "infViagem")
    um_trecho = len(viagens) == 1
    for n, viagem in enumerate(viagens):
        data, horario = _data_e_hora(
            _valor(passagem, "dhEmb") if n == 0 else _valor(viagem, "dhConexao")
        )
        dados.trechos.append(
            TrechoDabpe(
                origem=dados.origem if um_trecho else "",
                destino=dados.destino if um_trecho else "",
                data=data,
                horario=horario,
                poltrona=_valor(viagem, "poltrona"),
                plataforma=_valor(viagem, "plataforma"),
                prefixo=_valor(viagem, "prefixo"),
                linha=_valor(viagem, "xPercurso"),
                tipo=servicos.get(_valor(viagem, "tpServ"), _valor(viagem, "tpServ")),
                conexao=n > 0,
            )
        )
    return dados


def _em_contingencia(dados: DadosDabpe) -> bool:
    return bpe_em_contingencia("bpe", dados.tipo_emissao, dados.protocolo)


def _cabecalho(f: Folhas, dados: DadosDabpe) -> float:
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DABPE")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(margem, y - 4 * mm, TITULO)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(f.largura - margem, y, f"BP-e {dados.numero}  Série {dados.serie}")
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(
        f.largura - margem, y - 4 * mm, f"Emissão {dados.emissao}   FL {f.folha}/{f.total}"
    )
    desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal(
            "bpe",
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


def _rodape(f: Folhas, _dados: DadosDabpe) -> None:
    f.pdf.setFont("Helvetica", 5.8)
    f.pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado por open_notas_br a partir do XML (MOC BP-e 1.00b, Anexo II); o XML autorizado prevalece.",
    )


def _identificacao(dados: DadosDabpe) -> list[tuple[str, str]]:
    emissao = dados.emissao
    # A 2ª via é da contingência ainda sem autorização (§2.2.7: "até que tenha sido transmitido e autorizado").
    if _em_contingencia(dados) and contingencia_atual().via_estabelecimento:
        emissao = f"{emissao}  {TEXTO_VIA_ESTABELECIMENTO}"
    linhas = [
        ("NÚMERO / SÉRIE", f"{dados.numero} / {dados.serie}"),
        ("DATA E HORA DE EMISSÃO", emissao),
    ]
    if _em_contingencia(dados):
        # §2.2.7: "No caso de emissão em contingência a informação sobre o protocolo de autorização será suprimida";
        # §2.2.10: o texto da contingência também abaixo da identificação.
        linhas += [("CONTINGÊNCIA", " ".join(TEXTO_BPE_CONTINGENCIA))]
    else:
        linhas.append(
            (
                "PROTOCOLO DE AUTORIZAÇÃO:",
                protocolo_com_data(dados.protocolo, dados.data_autorizacao)
                or "sem protocolo no XML",
            )
        )
    return linhas


def _quadros(f: Folhas, dados: DadosDabpe) -> None:
    if dados.agencia_nome:
        f.bloco(
            "AGÊNCIA",
            [
                ("CNPJ", dados.agencia_cnpj),
                ("RAZÃO SOCIAL", dados.agencia_nome),
                ("ENDEREÇO", dados.agencia_endereco),
            ],
        )
    f.bloco(
        "EMITENTE",
        [
            ("CNPJ", dados.emitente_cnpj),
            ("RAZÃO SOCIAL", dados.emitente_nome),
            ("ENDEREÇO", dados.emitente_endereco),
            ("DOCUMENTO", TITULO),
        ],
    )
    if len(dados.trechos) > 1:
        f.bloco("VIAGEM", [("ORIGEM", dados.origem), ("DESTINO", dados.destino)])
    for trecho in dados.trechos:
        linhas = [
            ("ORIGEM", trecho.origem),
            ("DESTINO", trecho.destino),
            ("DATA", trecho.data),
            ("HORÁRIO", trecho.horario),
            ("POLTRONA", trecho.poltrona),
            ("PLATAFORMA", trecho.plataforma),
            ("PREFIXO", trecho.prefixo),
            ("LINHA", trecho.linha),
            ("TIPO", trecho.tipo),
        ]
        f.bloco(
            f"{TRAVESSAO} CONEXÃO {TRAVESSAO}"
            if trecho.conexao
            else ("VIAGEM" if len(dados.trechos) == 1 else "TRECHO"),
            [(rotulo, valor) for rotulo, valor in linhas if valor],
        )
    valores = [
        *dados.componentes,
        ("VALOR TOTAL R$", dados.valor_total),
        ("DESCONTO R$", dados.desconto),
    ]
    if dados.total_dfe:
        valores += [
            ("IBS R$", dados.ibs),
            ("CBS R$", dados.cbs),
            ("TOTAL DO DF-E (COM IBS E CBS) R$", dados.total_dfe),
        ]
    if dados.a_pagar:
        valores.append(("VALOR A PAGAR R$", dados.a_pagar))
    valores += [
        *(("FORMA PAGAMENTO " + forma, valor) for forma, valor in dados.pagamentos),
        ("VALOR PAGO R$", dados.valor_pago),
        ("TROCO R$", dados.troco),
    ]
    f.bloco("VALORES", valores)
    consulta = dados.qr_code.split("?", 1)[0]
    f.bloco(
        "CONSULTA",
        [
            ("CONSULTE PELA CHAVE DE ACESSO EM", consulta),
            ("CHAVE DE ACESSO", chave_em_blocos(dados.chave)),
        ],
    )
    passageiro = [("PASSAGEIRO", dados.passageiro)]
    if dados.tipo_desconto:
        passageiro.append(("TIPO DE DESCONTO:", dados.tipo_desconto.upper()))
    f.bloco("PASSAGEIRO", passageiro)
    f.bloco("IDENTIFICAÇÃO DO BP-E", _identificacao(dados))
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE", qr)
    f.bloco(
        "ÁREA DE MENSAGEM FISCAL",
        [
            ("INFORMAÇÕES FISCAIS", dados.mensagem_fiscal),
            *[
                ("AVISO", aviso)
                for aviso in avisos_sem_valor_fiscal(
                    "bpe",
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


def gerar_dabpe(dados: DadosDabpe) -> bytes:
    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DABPE {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, dados),
            rodape=lambda f: _rodape(f, dados),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = ["DadosDabpe", "TrechoDabpe", "extrair_dabpe", "gerar_dabpe", "moeda"]
