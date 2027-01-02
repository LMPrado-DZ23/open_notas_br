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
O desenho (`dabpe_desenho`) segue os modelos do item 2.4.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import data_hora_completa
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import (
    decimal_do_xml,
    exigir_decimal,
    mesmo_valor,
    moeda,
)
from app.danfse.localidades import municipio
from notasbr.xml_util import filhos, local, parse_seguro, primeiro, texto_em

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
    emitente_ie: str = ""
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
    #: IBS, CBS e o total do DF-e (`vTotDFe`), só quando este difere do valor total (IBS e CBS por fora, desde
    #: 01/03/2027): o MOC (Anexo II §2.2.4) não traz esses campos, e o rótulo deles é próprio (docs/DECISOES.md).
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
    #: `imp/vTotTrib`: a carga tributária da Lei 12.741 (§2.2.11).
    valor_tributos: str = ""
    mensagem_fiscal: str = ""
    mensagem_contribuinte: str = ""
    qr_code: str = ""


def _valor(no, caminho: str) -> str:
    """Texto do caminho a partir de `no`; nó ou caminho ausente dá vazio, nunca um valor suposto."""
    return texto_em(no, caminho) or ""


def _ibs_cbs_por_fora(inf, *, valor_total: str) -> tuple[str, str, str]:
    """`(vIBS, vCBS, vTotDFe)` quando o total do DF-e difere do valor total do bilhete (IBS e CBS por fora, desde
    01/03/2027, NT 2027.001 v1.00 §6); `("", "", "")` quando é igual, ausente ou sem IBS e CBS no documento."""
    total_dfe = _valor(inf, "imp/vTotDFe")
    ibs = _valor(inf, "imp/IBSCBS/gIBSCBS/vIBS")
    cbs = _valor(inf, "imp/IBSCBS/gIBSCBS/gCBS/vCBS")
    if not (total_dfe and valor_total and ibs and cbs) or mesmo_valor(total_dfe, valor_total):
        return "", "", ""
    return ibs, cbs, total_dfe


def _cnpj(valor: str) -> str:
    if len(valor) == 14:
        return f"{valor[:2]}.{valor[2:5]}.{valor[5:8]}/{valor[8:12]}-{valor[12:]}"
    return valor


def _endereco(no) -> str:
    """Endereço completo sem a indicação do país (§2.2.1 e §2.2.2)."""
    partes = [_valor(no, tag) for tag in ("xLgr", "nro", "xCpl", "xBairro")]
    cidade = " / ".join(filter(None, (_valor(no, "xMun"), _valor(no, "UF"))))
    return ", ".join(filter(None, [*partes, cidade, formatar_cep(_valor(no, "CEP"))]))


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
    com_desconto = bool(desconto) and decimal_do_xml(desconto) != 0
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
        emitente_ie=_valor(emit, "IE"),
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
            sum(
                (exigir_decimal(_valor(p, "vPag") or "0", "vPag") for p in filhos(inf, "pag")),
                Decimal(0),
            )
        ),
        troco=moeda(_valor(valores, "vTroco")),
        passageiro=_passageiro(passagem),
        tipo_desconto=(
            _valor(valores, "xDesconto") or _valor(valores, "tpDesconto")
            if _valor(valores, "tpDesconto")
            else ""
        ),
        valor_tributos=moeda(_valor(inf, "imp/vTotTrib")),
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


def gerar_dabpe(dados: DadosDabpe) -> bytes:
    from app.danfe.dabpe_desenho import desenhar_dabpe

    return desenhar_dabpe(dados)


__all__ = ["DadosDabpe", "TrechoDabpe", "extrair_dabpe", "gerar_dabpe", "moeda"]
