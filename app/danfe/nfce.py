"""Cupom / DANFE NFC-e: os dados, lidos do XML autorizado. O desenho é de `app.danfe.nfce_desenho`.

O QR Code é gerado localmente com `segno` (Python puro) a partir do conteúdo de
`infNFeSupl/qrCode`, que é o que a SEFAZ devolve no XML autorizado. Se o XML não
trouxer `qrCode`, o cupom imprime o aviso em vez de inventar URL — URL de QR
errada leva o consumidor a consulta inválida.

[A VALIDAR] A composição do QR (versão, chave + CSC + hash) é feita pela SEFAZ;
este código só reproduz o que veio no XML. Quem gera o QR é o emissor.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.danfe.comum import data_hora_completa, observacao_do_monofasico
from app.danfe.formatos import como_veio, decimal_do_xml, moeda
from app.nfe.veredito import NS, ler_alertas
from notasbr.cadastros import formatar_documento
from notasbr.xml_util import local, parse_seguro, texto


@dataclass(slots=True)
class ItemCupom:
    codigo: str = ""
    descricao: str = ""
    quantidade: str = ""
    unidade: str = ""
    valor_unitario: str = ""
    valor_total: str = ""
    #: Falso no item com `indTot` 0, cujo valor não entra na soma dos produtos.
    soma_no_total: bool = True


@dataclass(slots=True)
class DadosCupom:
    numero: str = ""
    serie: str = ""
    chave: str = ""
    emissao: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    #: `dhCont` e `xJust`: o DANFE do EPEC imprime o motivo e a hora da entrada em contingência (NT 2014.003
    #: §03.1a D); no off-line eles não são impressos (MOC 7.0 Anexo IV §3).
    contingencia_inicio: str = ""
    contingencia_motivo: str = ""
    emitente_nome: str = ""
    emitente_documento: str = ""
    #: "CNPJ" ou "CPF": o emitente pessoa física da NFC-e (NT 2023.002 v1.00 da NFC-e) não é CNPJ.
    emitente_rotulo: str = "CNPJ"
    emitente_ie: str = ""
    emitente_endereco: str = ""
    consumidor_documento: str = ""
    consumidor_identificacao: str = ""
    consumidor_nome: str = ""
    consumidor_endereco: str = ""
    itens: list[ItemCupom] = field(default_factory=list)
    valor_produtos: str = ""
    valor_acrescimos: str = ""
    #: (rótulo, valor) do que mais separa a soma dos itens do valor a pagar.
    componentes: list[tuple[str, str]] = field(default_factory=list)
    valor_desconto: str = ""
    valor_total: str = ""
    pagamentos: list[tuple[str, str]] = field(default_factory=list)
    troco: str = ""
    qr_code: str = ""
    url_consulta: str = ""
    informacoes_fisco: str = ""
    #: O `xMsg` da autorização com alerta (120), que a divisão VIII também recebe.
    alertas: list[str] = field(default_factory=list)
    informacoes_adicionais: str = ""
    #: `ICMSTot/vTotTrib`, o total aproximado dos tributos (Lei 12.741/2012), quando o XML o traz.
    valor_tributos: str = ""
    #: Grupo `entrega`: no cupom com entrega em domicílio o endereço é obrigatório (manual 6.0, item 3.1.6).
    entrega_endereco: str = ""
    ausentes: list[str] = field(default_factory=list)


FORMAS_PAGAMENTO = {
    "01": "Dinheiro",
    "02": "Cheque",
    "03": "Cartão de Crédito",
    "04": "Cartão de Débito",
    "05": "Crédito Loja",
    "10": "Vale Alimentação",
    "11": "Vale Refeição",
    "12": "Vale Presente",
    "13": "Vale Combustível",
    "14": "Duplicata Mercantil",
    "15": "Boleto Bancário",
    "16": "Depósito Bancário",
    "17": "PIX",
    "18": "Transferência Bancária",
    "19": "Fidelidade, Cashback",
    "20": "PIX Estático",
    "21": "Crédito em Loja",
    "22": "Pagamento Eletrônico não Informado",
    "23": "PIX Automático",
    "24": "TEF Book Transfer",
    "90": "Sem Pagamento",
    "91": "Pagamento Posterior",
    "99": "Outros",
}


def _procurar(raiz, *caminhos: str) -> str:
    for caminho in caminhos:
        atual = raiz
        achou = True
        for parte in caminho.split("/"):
            proximo = None
            for filho in atual:
                if local(filho.tag) == parte:
                    proximo = filho
                    break
            if proximo is None:
                achou = False
                break
            atual = proximo
        if achou:
            valor = texto(atual)
            if valor:
                return valor
    return ""


def _documento(valor: str) -> str:
    return formatar_documento(valor)


def _procurar_qr_code(raiz) -> str:
    """QR Code do suplemento da NFC-e.

    `infNFeSupl` é irmão de `infNFe` dentro de `NFe`, mas há emissores que
    serializam de forma diferente. Em vez de fixar um caminho e falhar em
    silêncio, procura em ordem de preferência e, por último, qualquer `qrCode`.
    """
    direto = _procurar(raiz, "NFe/infNFeSupl/qrCode", "infNFeSupl/qrCode")
    if direto:
        return direto
    for elemento in raiz.iter():
        if local(elemento.tag) == "qrCode":
            valor = texto(elemento)
            if valor:
                return valor
    return ""


def _identificacao_do_consumidor(raiz) -> str:
    """Texto da divisão VI do DANFE NFC-e (manual 6.0, item 3.1.6), em caixa alta."""
    cnpj = _procurar(raiz, "NFe/infNFe/dest/CNPJ")
    cpf = _procurar(raiz, "NFe/infNFe/dest/CPF")
    estrangeiro = _procurar(raiz, "NFe/infNFe/dest/idEstrangeiro")
    if cnpj:
        return f"CONSUMIDOR CNPJ: {_documento(cnpj)}"
    if cpf:
        return f"CONSUMIDOR CPF: {_documento(cpf)}"
    if estrangeiro:
        return f"CONSUMIDOR Id. Estrangeiro: {estrangeiro}"
    return "CONSUMIDOR NÃO IDENTIFICADO"


def _acrescimos(raiz) -> str:
    """Frete, seguro e outras despesas somados (manual 6.0, item 3.1.3); vazio quando não há ou quando uma parcela não é
    número: soma parcial não sai."""
    parcelas = [
        decimal_do_xml(_procurar(raiz, f"NFe/infNFe/total/ICMSTot/{campo}") or "0")
        for campo in ("vFrete", "vSeg", "vOutro")
    ]
    total = sum((p for p in parcelas if p is not None), Decimal(0))
    return moeda(total) if None not in parcelas and total > 0 else ""


#: Componentes do `vNF` além de frete, seguro, outras e desconto (W16-10, `app.nfe.totais`), como o XML os totaliza.
COMPONENTES_DO_TOTAL = (
    ("ICMS-ST R$", "ICMSTot/vST"),
    ("FCP-ST R$", "ICMSTot/vFCPST"),
    ("ICMS monofásico retido R$", "ICMSTot/vICMSMonoReten"),
    ("IPI R$", "ICMSTot/vIPI"),
    ("IPI devolvido R$", "ICMSTot/vIPIDevol"),
    ("II R$", "ICMSTot/vII"),
    ("Serviços R$", "ISSQNtot/vServ"),
)


def _componentes(raiz) -> list[tuple[str, str]]:
    """O que separa a soma dos itens do valor a pagar, uma linha por parcela diferente de zero."""
    parcelas = [
        (rotulo, _procurar(raiz, f"NFe/infNFe/total/{caminho}"))
        for rotulo, caminho in COMPONENTES_DO_TOTAL
    ]
    # PIS-ST, COFINS-ST e o desonerado deduzido só entram no total pelos itens que o declaram.
    somados: list[Decimal] = []
    deduzidos: list[Decimal] = []
    for det in raiz.iter():
        if local(det.tag) != "det":
            continue
        for grupo, campo, soma in (
            ("PISST", "vPIS", "indSomaPISST"),
            ("COFINSST", "vCOFINS", "indSomaCOFINSST"),
        ):
            if _procurar(det, f"imposto/{grupo}/{soma}") == "1":
                somados.append(
                    decimal_do_xml(_procurar(det, f"imposto/{grupo}/{campo}")) or Decimal(0)
                )
        for icms in det.iter():
            if _procurar(icms, "indDeduzDeson") == "1":
                deduzidos.append(decimal_do_xml(_procurar(icms, "vICMSDeson")) or Decimal(0))
    vnf = decimal_do_xml(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vNF"))
    vnftot = decimal_do_xml(_procurar(raiz, "NFe/infNFe/total/vNFTot"))
    parcelas += [
        ("PIS-ST e COFINS-ST R$", str(sum(somados, Decimal(0)))),
        ("ICMS desonerado deduzido R$", str(-sum(deduzidos, Decimal(0)))),
        ("IBS/CBS/IS R$", str(vnftot - vnf) if vnf is not None and vnftot is not None else ""),
    ]
    return [(rotulo, moeda(v)) for rotulo, v in parcelas if v and decimal_do_xml(v) != 0]


def _pagamentos(raiz) -> list[tuple[str, str]]:
    """Todas as formas de pagamento (`detPag`), cada uma com o seu valor pago."""
    formas = []
    for elemento in raiz.iter():
        if local(elemento.tag) != "detPag":
            continue
        tpag = _procurar(elemento, "tPag")
        nome = FORMAS_PAGAMENTO.get(tpag, tpag)
        if tpag == "99":
            nome = _procurar(elemento, "xPag") or nome
        formas.append((nome, moeda(_procurar(elemento, "vPag"))))
    return formas


def _endereco(raiz, grupo: str) -> str:
    """Endereço completo, sem o país (manual 6.0, item 3.1.1)."""
    valores = {
        campo: _procurar(raiz, f"{grupo}/{campo}")
        for campo in ("xLgr", "nro", "xCpl", "xBairro", "xMun", "UF", "CEP")
    }
    cep = valores.pop("CEP")
    if re.fullmatch(r"[0-9]{8}", cep):
        cep = f"{cep[:5]}-{cep[5:]}"
    return ", ".join(filter(None, [*valores.values(), f"CEP {cep}" if cep else ""]))


def _numero(valor: str, casas_minimas: int) -> str:
    """O número do XML com vírgula e ponto de milhar, sem arredondar: só saem os zeros além de `casas_minimas`."""
    numero = decimal_do_xml(valor)
    if numero is None:
        return como_veio(valor)
    inteiro, _, fracao = f"{numero:f}".partition(".")
    fracao = fracao.rstrip("0").ljust(casas_minimas, "0")
    sinal = "-" if inteiro.startswith("-") else ""
    milhar = f"{int(inteiro.removeprefix('-')):,}".replace(",", ".")
    return f"{sinal}{milhar},{fracao}" if fracao else f"{sinal}{milhar}"


def extrair_cupom(xml: bytes | str) -> DadosCupom:
    """Extrai os campos do cupom a partir do XML autorizado da NFC-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[3:] if identificador.startswith("NFe") else identificador
            break

    cupom = DadosCupom(
        numero=_procurar(raiz, "NFe/infNFe/ide/nNF"),
        serie=_procurar(raiz, "NFe/infNFe/ide/serie"),
        chave=chave,
        emissao=data_hora_completa(_procurar(raiz, "NFe/infNFe/ide/dhEmi")),
        protocolo=_procurar(raiz, "protNFe/infProt/nProt"),
        status=_procurar(raiz, "protNFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protNFe/infProt/dhRecbto")),
        ambiente=_procurar(raiz, "NFe/infNFe/ide/tpAmb"),
        tipo_emissao=_procurar(raiz, "NFe/infNFe/ide/tpEmis"),
        contingencia_inicio=data_hora_completa(_procurar(raiz, "NFe/infNFe/ide/dhCont")),
        contingencia_motivo=_procurar(raiz, "NFe/infNFe/ide/xJust"),
        emitente_nome=_procurar(raiz, "NFe/infNFe/emit/xNome"),
        emitente_documento=_documento(
            _procurar(raiz, "NFe/infNFe/emit/CNPJ") or _procurar(raiz, "NFe/infNFe/emit/CPF")
        ),
        emitente_rotulo="CPF" if _procurar(raiz, "NFe/infNFe/emit/CPF") else "CNPJ",
        emitente_ie=_procurar(raiz, "NFe/infNFe/emit/IE"),
        emitente_endereco=_endereco(raiz, "NFe/infNFe/emit/enderEmit"),
        consumidor_documento=_documento(
            _procurar(raiz, "NFe/infNFe/dest/CNPJ") or _procurar(raiz, "NFe/infNFe/dest/CPF")
        ),
        consumidor_identificacao=_identificacao_do_consumidor(raiz),
        consumidor_nome=_procurar(raiz, "NFe/infNFe/dest/xNome"),
        consumidor_endereco=_endereco(raiz, "NFe/infNFe/dest/enderDest"),
        entrega_endereco=_endereco(raiz, "NFe/infNFe/entrega"),
        valor_produtos=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vProd")),
        valor_acrescimos=_acrescimos(raiz),
        valor_desconto=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vDesc")),
        componentes=_componentes(raiz),
        # O valor a pagar é o que a SEFAZ confere com os pagamentos (NT 2025.002, W60): `vNFTot` e, sem ele, `vNF`.
        valor_total=moeda(
            _procurar(raiz, "NFe/infNFe/total/vNFTot", "NFe/infNFe/total/ICMSTot/vNF")
        ),
        pagamentos=_pagamentos(raiz),
        troco=moeda(_procurar(raiz, "NFe/infNFe/pag/vTroco")),
        qr_code=_procurar_qr_code(raiz),
        url_consulta=_procurar(raiz, "NFe/infNFeSupl/urlChave", "infNFeSupl/urlChave"),
        informacoes_fisco=_procurar(raiz, "NFe/infNFe/infAdic/infAdFisco"),
        alertas=[
            alerta.mensagem for alerta in ler_alertas(raiz.find(f"{{{NS}}}protNFe/{{{NS}}}infProt"))
        ],
        informacoes_adicionais=" ".join(
            filter(
                None,
                (_procurar(raiz, "NFe/infNFe/infAdic/infCpl"), observacao_do_monofasico(raiz)),
            )
        ),
        valor_tributos=_procurar(raiz, "NFe/infNFe/total/ICMSTot/vTotTrib"),
    )
    if cupom.valor_tributos:
        cupom.valor_tributos = moeda(cupom.valor_tributos)

    for det in raiz.iter():
        if local(det.tag) != "det":
            continue
        cupom.itens.append(
            ItemCupom(
                codigo=_procurar(det, "prod/cProd"),
                descricao=_procurar(det, "prod/xProd"),
                quantidade=_numero(_procurar(det, "prod/qCom"), 0),
                unidade=_procurar(det, "prod/uCom"),
                valor_unitario=_numero(_procurar(det, "prod/vUnCom"), 2),
                valor_total=moeda(_procurar(det, "prod/vProd")),
                soma_no_total=_procurar(det, "prod/indTot") != "0",
            )
        )

    obrigatorios = {
        "chave": cupom.chave,
        "numero": cupom.numero,
        "emitente_nome": cupom.emitente_nome,
        "valor_total": cupom.valor_total,
    }
    cupom.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return cupom
