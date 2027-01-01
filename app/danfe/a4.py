"""Dados do DANFE A4, lidos do XML autorizado da NF-e. O desenho está em `app.danfe.a4_desenho`.

Regra do produto: **todo campo sai do XML**. O que não estiver no XML imprime vazio, com o rótulo do campo no lugar, e o
que faz falta para conferir a nota entra em `ausentes`, que o impresso lista, para ninguém supor valor.

"VALOR TOTAL DA NOTA" é o `vNFTot` quando informado e o `vNF` quando não (NT 2026.010 v1.10, item 4.11: enquanto o
`vNFTot` for facultativo, o total exibido coincide com ele quando informado). O resto da NT 2026.010 (campos do
emitente, colunas de IBS/CBS/IS por item com as regras de monofásico e Ad Rem dos itens 4.4 e 4.5, quadros
facultativos, QR Code no modelo 55, e os valores comerciais transitórios dos itens 4.8 a 4.10, que não estão no XML)
**não** está implementado: pendência nomeada em `docs/REFERENCIAS.md`.
"""

from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import Decimal

from app.core.ufs import UfDesconhecida, codigo_de
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    HOMOLOGACAO,
    TEXTO_HOMOLOGACAO,
    TIPO_EMISSAO_FSDA,
    data_hora_completa,
    epec_registrado,
    frase_dos_tributos,
    fsda_em_contingencia,
    observacao_do_monofasico,
)
from app.danfe.formatos import como_veio, decimal_do_xml, exigir_decimal, mesmo_valor, moeda
from app.danfe.marca_dagua import em_simulacao
from app.danfe.nfce import FORMAS_PAGAMENTO
from notasbr.cadastros import formatar_documento
from notasbr.chave import dv_modulo11
from notasbr.xml_util import local, parse_seguro, texto


@dataclass(slots=True)
class ItemNfe:
    codigo: str = ""
    descricao: str = ""
    ncm: str = ""
    cfop: str = ""
    unidade: str = ""
    quantidade: str = ""
    valor_unitario: str = ""
    valor_total: str = ""
    cst: str = ""
    base_icms: str = ""
    valor_icms: str = ""
    aliquota_icms: str = ""
    valor_ipi: str = ""
    aliquota_ipi: str = ""
    #: Unidade, quantidade e valor tributáveis, quando o valor unitário deles não é o comercial (Anexo II §3.1.7).
    tributavel: str = ""
    informacoes_adicionais: str = ""


@dataclass(slots=True)
class Local:
    """Local de retirada ou de entrega (`retirada` e `entrega`, Anexo II §3.1.4 e §3.1.5)."""

    nome: str = ""
    documento: str = ""
    ie: str = ""
    endereco: str = ""
    bairro: str = ""
    cep: str = ""
    municipio: str = ""
    uf: str = ""
    telefone: str = ""


@dataclass(slots=True)
class Volume:
    quantidade: str = ""
    especie: str = ""
    marca: str = ""
    numeracao: str = ""
    peso_bruto: str = ""
    peso_liquido: str = ""


@dataclass(slots=True)
class DadosDanfeA4:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    saida: str = ""
    operacao: str = ""
    natureza: str = ""
    tipo_emissao: str = ""
    #: "Dados da NF-e" (36 posições), só na FS-DA ainda sem autorização (Anexo II §3.9.2).
    dados_da_nfe: str = ""
    ambiente: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_ie_st: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    destinatario_nome: str = ""
    destinatario_documento: str = ""
    destinatario_ie: str = ""
    destinatario_endereco: str = ""
    destinatario_bairro: str = ""
    destinatario_municipio: str = ""
    destinatario_uf: str = ""
    destinatario_cep: str = ""
    destinatario_telefone: str = ""
    retirada: Local | None = None
    entrega: Local | None = None

    base_icms: str = ""
    valor_icms: str = ""
    base_icms_st: str = ""
    valor_icms_st: str = ""
    valor_produtos: str = ""
    valor_frete: str = ""
    valor_seguro: str = ""
    valor_desconto: str = ""
    valor_outras: str = ""
    valor_ipi: str = ""
    valor_total: str = ""

    #: NT 2026.010 v1.10, item 4.1 ("Total do IBS/CBS/IS"): rótulo impresso → valor.
    totais_rtc: list[tuple[str, str]] = field(default_factory=list)

    transportador_nome: str = ""
    transportador_documento: str = ""
    transportador_ie: str = ""
    transportador_endereco: str = ""
    transportador_municipio: str = ""
    transportador_uf: str = ""
    modalidade_frete: str = ""
    veiculo_antt: str = ""
    veiculo_placa: str = ""
    veiculo_uf: str = ""
    volumes: list[Volume] = field(default_factory=list)

    fatura: str = ""
    duplicatas: list[str] = field(default_factory=list)
    #: Só sem cobrança no XML: o quadro da fatura traz as formas de pagamento (Anexo II §3.1.6).
    pagamentos: list[str] = field(default_factory=list)

    issqn_inscricao_municipal: str = ""
    issqn_valor_servicos: str = ""
    issqn_base: str = ""
    issqn_valor: str = ""

    informacoes_adicionais: str = ""
    itens: list[ItemNfe] = field(default_factory=list)
    ausentes: list[str] = field(default_factory=list)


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


def _cep(valor: str) -> str:
    return f"{valor[:5]}-{valor[5:]}" if re.fullmatch(r"[0-9]{8}", valor) else valor


def _telefone(valor: str) -> str:
    achado = re.fullmatch(r"([0-9]{2})([0-9]{4,5})([0-9]{4})", valor)
    return "({}) {}-{}".format(*achado.groups()) if achado else valor


def _logradouro(raiz, prefixo: str) -> str:
    return ", ".join(
        filter(None, (_procurar(raiz, f"{prefixo}/{campo}") for campo in ("xLgr", "nro", "xCpl")))
    )


def _cpf_ou_cnpj(raiz, prefixo: str) -> str:
    return _documento(_procurar(raiz, f"{prefixo}/CNPJ", f"{prefixo}/CPF"))


def _local(raiz, grupo: str) -> Local | None:
    prefixo = f"NFe/infNFe/{grupo}"
    local_lido = Local(
        nome=_procurar(raiz, f"{prefixo}/xNome"),
        documento=_cpf_ou_cnpj(raiz, prefixo),
        ie=_procurar(raiz, f"{prefixo}/IE"),
        endereco=_logradouro(raiz, prefixo),
        bairro=_procurar(raiz, f"{prefixo}/xBairro"),
        cep=_cep(_procurar(raiz, f"{prefixo}/CEP")),
        municipio=_procurar(raiz, f"{prefixo}/xMun"),
        uf=_procurar(raiz, f"{prefixo}/UF"),
        telefone=_telefone(_procurar(raiz, f"{prefixo}/fone")),
    )
    return None if local_lido == Local() else local_lido


def _numero(valor: str, *, casas: int = 0) -> str:
    """Decimal do XML no formato brasileiro, sem os zeros que sobram depois de `casas` casas."""
    lido = decimal_do_xml(valor)
    if lido is None:
        return como_veio(valor)
    inteiro, _, fracao = f"{lido:f}".partition(".")
    fracao = fracao.rstrip("0").ljust(casas, "0")
    milhar = f"{Decimal(inteiro):,}".replace(",", ".")
    return f"{milhar},{fracao}" if fracao else milhar


def _preencher_icms(item: ItemNfe, det) -> None:
    """CST/CSOSN, base, valor e alíquota do ICMS do item (N11 a N17), de qualquer `ICMSxx`.

    A origem (`orig`) vem antes do CST na coluna, como no leiaute do DANFE (item 3.1.7 do Anexo II).
    """
    grupo = next(
        (g for e in det.iter() if local(e.tag) == "ICMS" for g in e),
        None,
    )
    if grupo is None:
        return
    situacao = _procurar(grupo, "CST") or _procurar(grupo, "CSOSN")
    item.cst = f"{_procurar(grupo, 'orig')}{situacao}"
    item.base_icms = moeda(_procurar(grupo, "vBC"))
    item.valor_icms = moeda(_procurar(grupo, "vICMS"))
    item.aliquota_icms = _numero(_procurar(grupo, "pICMS"), casas=2)


def _tributavel(det) -> str:
    """O que o item 3.1.7 do Anexo II manda imprimir quando o valor unitário tributável não é o comercial."""
    valor = _procurar(det, "prod/vUnTrib")
    if not valor or mesmo_valor(valor, _procurar(det, "prod/vUnCom")):
        return ""
    return (
        f"Tributável: {_numero(_procurar(det, 'prod/qTrib'))} {_procurar(det, 'prod/uTrib')} "
        f"x {_numero(valor, casas=2)}"
    )


#: NT 2026.010 v1.10, item 4.1: campo impresso e tag do total, na ordem da tabela da NT.
TOTAIS_RTC = (
    ("VALOR DA CBS", "IBSCBSTot/gCBS/vCBS"),
    ("VALOR DO IBS UF", "IBSCBSTot/gIBS/gIBSUF/vIBSUF"),
    ("VALOR DO IBS MUNICÍPIO", "IBSCBSTot/gIBS/gIBSMun/vIBSMun"),
    ("VALOR DO IMPOSTO SELETIVO", "ISTot/vIS"),
    ("VALOR DO IBS MONOFÁSICO", "IBSCBSTot/gMono/vIBSMono"),
    ("VALOR DA CBS MONOFÁSICA", "IBSCBSTot/gMono/vCBSMono"),
    ("VALOR DO IBS MONOFÁSICO POR RETENÇÃO", "IBSCBSTot/gMono/vIBSMonoReten"),
    ("VALOR DA CBS MONOFÁSICA POR RETENÇÃO", "IBSCBSTot/gMono/vCBSMonoReten"),
)


def _totais_rtc(raiz) -> list[tuple[str, str]]:
    """Bloco "Total do IBS/CBS/IS" (NT 2026.010 v1.10, 4.1): só os totais que existem no XML."""
    return [
        (rotulo, moeda(valor))
        for rotulo, tag in TOTAIS_RTC
        if (valor := _procurar(raiz, f"NFe/infNFe/total/{tag}"))
    ]


def _fatura(raiz) -> str:
    """Fatura da cobrança (`cobr/fat`): número, valor original, desconto e valor líquido."""
    partes = []
    for rotulo, campo in (
        ("Nº", "nFat"),
        ("valor original", "vOrig"),
        ("desconto", "vDesc"),
        ("valor líquido", "vLiq"),
    ):
        valor = _procurar(raiz, f"NFe/infNFe/cobr/fat/{campo}")
        if valor:
            partes.append(f"{rotulo} {valor if campo == 'nFat' else moeda(valor)}")
    return "; ".join(partes)


def _duplicatas(raiz) -> list[str]:
    """Duplicatas (`cobr/dup`): número, vencimento e valor, na ordem do XML."""
    duplicatas = []
    for elemento in raiz.iter():
        if local(elemento.tag) != "dup":
            continue
        vencimento = _procurar(elemento, "dVenc")
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", vencimento):
            vencimento = f"{vencimento[8:]}/{vencimento[5:7]}/{vencimento[:4]}"
        duplicatas.append(
            " ".join(
                filter(
                    None,
                    [
                        _procurar(elemento, "nDup"),
                        vencimento,
                        moeda(_procurar(elemento, "vDup")),
                    ],
                )
            )
        )
    return duplicatas


#: `indPag`: 0 à vista, 1 a prazo.
CONDICOES_DE_PAGAMENTO = {"0": "à vista", "1": "a prazo"}


def _pagamentos(raiz) -> list[str]:
    """Formas de pagamento (`pag/detPag`), na ordem do XML."""
    pagamentos = []
    for elemento in raiz.iter():
        if local(elemento.tag) != "detPag":
            continue
        codigo = _procurar(elemento, "tPag")
        forma = _procurar(elemento, "xPag") or FORMAS_PAGAMENTO.get(codigo, codigo)
        condicao = CONDICOES_DE_PAGAMENTO.get(_procurar(elemento, "indPag"), "")
        valor = "" if codigo == "90" else moeda(_procurar(elemento, "vPag"))
        pagamentos.append(" ".join(filter(None, (forma, condicao, valor))))
    return pagamentos


#: Nome da modalidade de contingência por `tpEmis` (MOC 7.0 Anexo III §2.1).
MODALIDADES_CONTINGENCIA = {"4": "EPEC", "5": "FS-DA", "6": "SVC-AN", "7": "SVC-RS"}


def _dados_da_nfe(raiz) -> str:
    """Código de Barras Adicional "Dados da NF-e" do DANFE em FS-DA: 36 posições (MOC 7.0 Anexo II §3.9.2)."""
    inf = "NFe/infNFe"
    uf = _procurar(raiz, f"{inf}/dest/enderDest/UF")
    exterior = uf in ("", "EX")
    documento = _procurar(raiz, f"{inf}/dest/CNPJ") or _procurar(raiz, f"{inf}/dest/CPF")
    total = f"{inf}/total/ICMSTot"

    def valor(tag: str) -> Decimal:
        return exigir_decimal(_procurar(raiz, f"{total}/{tag}") or "0", tag)

    dados = "".join(
        (
            "99" if exterior else codigo_de(uf),
            TIPO_EMISSAO_FSDA,
            ("" if exterior else documento).zfill(14),
            f"{int(valor('vNF') * 100):014d}",
            "1" if valor("vICMS") > 0 else "2",
            "1" if valor("vST") > 0 else "2",
            _procurar(raiz, f"{inf}/ide/dhEmi")[8:10],
        )
    )
    return dados + dv_modulo11(dados)


def _contingencia(raiz) -> str:
    """`dhCont` e `xJust` impressos no DANFE: "também devem ser impressos no DANFE" (Anexo III §2.1.3.5) e, no
    EPEC, "o motivo e a hora da entrada em contingência" (MOC 7.0 §3.3.4)."""
    inicio = _procurar(raiz, "NFe/infNFe/ide/dhCont")
    if not inicio:
        return ""
    tipo = _procurar(raiz, "NFe/infNFe/ide/tpEmis")
    nome = MODALIDADES_CONTINGENCIA.get(tipo, f"tpEmis {tipo}")
    motivo = _procurar(raiz, "NFe/infNFe/ide/xJust")
    return f"Emitida em contingência {nome} desde {data_hora_completa(inicio)}. Motivo: {motivo}."


#: `cPais` do Brasil na tabela do BACEN.
PAIS_BRASIL = "1058"


def _fora_do_leiaute(raiz) -> list[str]:
    """O que o modelo do DANFE não tem campo para mostrar e o item 3.10.5 do Anexo II permite copiar neste quadro:
    as placas dos reboques e o país do destinatário do exterior."""
    partes = []
    transporte = next((e for e in raiz.iter() if local(e.tag) == "transp"), ())
    reboques = [
        "/".join(filter(None, (placa, _procurar(e, "UF"))))
        for e in transporte
        if local(e.tag) == "reboque" and (placa := _procurar(e, "placa"))
    ]
    if reboques:
        partes.append(f"Reboque: {', '.join(reboques)}.")
    pais = "NFe/infNFe/dest/enderDest"
    if _procurar(raiz, f"{pais}/cPais") not in ("", PAIS_BRASIL):
        nome = _procurar(raiz, f"{pais}/xPais") or _procurar(raiz, f"{pais}/cPais")
        partes.append(f"País do destinatário: {nome}.")
    return partes


def _tributos_ao_consumidor(raiz) -> str:
    """A linha da Lei 12.741/2012 na venda a consumidor final (`indFinal` 1), só quando o XML traz o `vTotTrib`."""
    valor = _procurar(raiz, "NFe/infNFe/total/ICMSTot/vTotTrib")
    if not valor or _procurar(raiz, "NFe/infNFe/ide/indFinal") != "1":
        return ""
    return frase_dos_tributos(moeda(valor))


def _informacoes_complementares(raiz) -> str:
    """`infAdFisco` e `infCpl` (item 3.1.8), o ICMS monofásico e o desonerado, que o item 3.10.5 manda copiar, e a frase
    da homologação, que o item 3 manda pôr neste quadro."""
    homologada = _procurar(raiz, "NFe/infNFe/ide/tpAmb") == HOMOLOGACAO and not em_simulacao()
    partes = [
        f"{TEXTO_HOMOLOGACAO['nfe']}." if homologada else "",
        _contingencia(raiz),
        *_fora_do_leiaute(raiz),
        _procurar(raiz, "NFe/infNFe/infAdic/infAdFisco"),
        _procurar(raiz, "NFe/infNFe/infAdic/infCpl"),
        observacao_do_monofasico(raiz),
        _tributos_ao_consumidor(raiz),
    ]
    desonerado = _procurar(raiz, "NFe/infNFe/total/ICMSTot/vICMSDeson")
    if (decimal_do_xml(desonerado) or 0) > 0:
        partes.append(f"Valor do ICMS desonerado: {moeda(desonerado)}")
    return "\n".join(filter(None, partes))


#: Como no exemplo do item 3.1.10 do Anexo II ("0 - Remetente"), com as modalidades da NT 2016.002.
MODALIDADES_FRETE = {
    "0": "0 - Remetente",
    "1": "1 - Destinatário",
    "2": "2 - Terceiros",
    "3": "3 - Próprio, por conta do remetente",
    "4": "4 - Próprio, por conta do destinatário",
    "9": "9 - Sem Ocorrência de Transporte",
}


def extrair_danfe_a4(xml: bytes | str) -> DadosDanfeA4:
    """Extrai os campos do DANFE A4 do XML autorizado."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[3:] if identificador.startswith("NFe") else identificador
            break

    emitente = "NFe/infNFe/emit/enderEmit"
    destinatario = "NFe/infNFe/dest/enderDest"
    # No leiaute 4.00 a transportadora traz `xEnder`, `xMun` e `UF` direto em `transporta`
    # (X03-X10); não existe grupo `enderTransporta`.
    transportador = "NFe/infNFe/transp/transporta"
    modalidade = _procurar(raiz, "NFe/infNFe/transp/modFrete")

    nota = DadosDanfeA4(
        chave=chave,
        protocolo=_procurar(raiz, "protNFe/infProt/nProt"),
        status=_procurar(raiz, "protNFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protNFe/infProt/dhRecbto")),
        numero=_procurar(raiz, "NFe/infNFe/ide/nNF"),
        serie=_procurar(raiz, "NFe/infNFe/ide/serie"),
        modelo=_procurar(raiz, "NFe/infNFe/ide/mod"),
        emissao=data_hora_completa(_procurar(raiz, "NFe/infNFe/ide/dhEmi")),
        saida=data_hora_completa(_procurar(raiz, "NFe/infNFe/ide/dhSaiEnt")),
        operacao="1-SAÍDA"
        if (_procurar(raiz, "NFe/infNFe/ide/tpNF") or "1") == "1"
        else "0-ENTRADA",
        natureza=_procurar(raiz, "NFe/infNFe/ide/natOp"),
        tipo_emissao=_procurar(raiz, "NFe/infNFe/ide/tpEmis"),
        ambiente=_procurar(raiz, "NFe/infNFe/ide/tpAmb"),
        emitente_nome=_procurar(raiz, "NFe/infNFe/emit/xNome"),
        emitente_documento=_cpf_ou_cnpj(raiz, "NFe/infNFe/emit"),
        emitente_ie=_procurar(raiz, "NFe/infNFe/emit/IE"),
        emitente_ie_st=_procurar(raiz, "NFe/infNFe/emit/IEST"),
        emitente_endereco=", ".join(
            filter(None, (_logradouro(raiz, emitente), _procurar(raiz, f"{emitente}/xBairro")))
        ),
        emitente_municipio_uf="/".join(
            filter(None, (_procurar(raiz, f"{emitente}/xMun"), _procurar(raiz, f"{emitente}/UF")))
        ),
        emitente_cep=_cep(_procurar(raiz, f"{emitente}/CEP")),
        emitente_telefone=_telefone(_procurar(raiz, f"{emitente}/fone")),
        destinatario_nome=_procurar(raiz, "NFe/infNFe/dest/xNome"),
        destinatario_documento=_cpf_ou_cnpj(raiz, "NFe/infNFe/dest")
        or _procurar(raiz, "NFe/infNFe/dest/idEstrangeiro"),
        destinatario_ie=_procurar(raiz, "NFe/infNFe/dest/IE"),
        destinatario_endereco=_logradouro(raiz, destinatario),
        destinatario_bairro=_procurar(raiz, f"{destinatario}/xBairro"),
        destinatario_municipio=_procurar(raiz, f"{destinatario}/xMun"),
        destinatario_uf=_procurar(raiz, f"{destinatario}/UF"),
        destinatario_cep=_cep(_procurar(raiz, f"{destinatario}/CEP")),
        destinatario_telefone=_telefone(_procurar(raiz, f"{destinatario}/fone")),
        retirada=_local(raiz, "retirada"),
        entrega=_local(raiz, "entrega"),
        base_icms=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vBC")),
        valor_icms=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vICMS")),
        base_icms_st=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vBCST")),
        valor_icms_st=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vST")),
        valor_produtos=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vProd")),
        valor_frete=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vFrete")),
        valor_seguro=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vSeg")),
        valor_desconto=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vDesc")),
        valor_outras=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vOutro")),
        valor_ipi=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vIPI")),
        valor_total=moeda(
            _procurar(raiz, "NFe/infNFe/total/vNFTot", "NFe/infNFe/total/ICMSTot/vNF")
        ),
        totais_rtc=_totais_rtc(raiz),
        transportador_nome=_procurar(raiz, f"{transportador}/xNome"),
        transportador_documento=_cpf_ou_cnpj(raiz, transportador),
        transportador_ie=_procurar(raiz, f"{transportador}/IE"),
        transportador_endereco=_procurar(raiz, f"{transportador}/xEnder"),
        transportador_municipio=_procurar(raiz, f"{transportador}/xMun"),
        transportador_uf=_procurar(raiz, f"{transportador}/UF"),
        modalidade_frete=MODALIDADES_FRETE.get(modalidade, modalidade),
        veiculo_antt=_procurar(raiz, "NFe/infNFe/transp/veicTransp/RNTC"),
        veiculo_placa=_procurar(raiz, "NFe/infNFe/transp/veicTransp/placa"),
        veiculo_uf=_procurar(raiz, "NFe/infNFe/transp/veicTransp/UF"),
        fatura=_fatura(raiz),
        issqn_inscricao_municipal=_procurar(raiz, "NFe/infNFe/emit/IM"),
        issqn_valor_servicos=moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vServ")),
        issqn_base=moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vBC")),
        issqn_valor=moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vISS")),
        informacoes_adicionais=_informacoes_complementares(raiz),
    )
    nota.duplicatas = _duplicatas(raiz)
    if not (nota.fatura or nota.duplicatas):
        nota.pagamentos = _pagamentos(raiz)

    # Itens
    for det in raiz.iter():
        if local(det.tag) != "det":
            continue
        item = ItemNfe(
            codigo=_procurar(det, "prod/cProd"),
            descricao=_procurar(det, "prod/xProd"),
            ncm=_procurar(det, "prod/NCM"),
            cfop=_procurar(det, "prod/CFOP"),
            unidade=_procurar(det, "prod/uCom"),
            quantidade=_numero(_procurar(det, "prod/qCom")),
            valor_unitario=_numero(_procurar(det, "prod/vUnCom"), casas=2),
            valor_total=moeda(_procurar(det, "prod/vProd")),
            valor_ipi=moeda(_procurar(det, "imposto/IPI/IPITrib/vIPI")),
            aliquota_ipi=_numero(_procurar(det, "imposto/IPI/IPITrib/pIPI"), casas=2),
            tributavel=_tributavel(det),
            informacoes_adicionais=_procurar(det, "infAdProd"),
        )
        _preencher_icms(item, det)
        nota.itens.append(item)

    # Volumes
    for vol in raiz.iter():
        if local(vol.tag) != "vol":
            continue
        nota.volumes.append(
            Volume(
                quantidade=_numero(_procurar(vol, "qVol")),
                especie=_procurar(vol, "esp"),
                marca=_procurar(vol, "marca"),
                numeracao=_procurar(vol, "nVol"),
                peso_bruto=_numero(_procurar(vol, "pesoB"), casas=3),
                peso_liquido=_numero(_procurar(vol, "pesoL"), casas=3),
            )
        )

    if fsda_em_contingencia("nfe", nota.tipo_emissao, nota.protocolo):
        # XML fora do leiaute (UF ou valor ilegível): o campo fica vazio e entra nos ausentes, como os outros.
        with suppress(UfDesconhecida, ErroRepresentacao):
            nota.dados_da_nfe = _dados_da_nfe(raiz)
    obrigatorios = {
        "chave": nota.chave,
        "numero": nota.numero,
        "emitente_nome": nota.emitente_nome,
        "destinatario_nome": nota.destinatario_nome,
        "valor_total": nota.valor_total,
        # Com EPEC registrado, o campo 2 traz o protocolo do EPEC (Anexo II §3.9.3): não falta nada.
        "protocolo": nota.protocolo
        or ("EPEC" if epec_registrado("nfe", nota.tipo_emissao, nota.protocolo) else "")
        or nota.dados_da_nfe,
    }
    nota.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return nota
