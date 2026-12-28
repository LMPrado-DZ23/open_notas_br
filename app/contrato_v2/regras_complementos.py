"""Regras dos campos de `app.contrato_v2.complementos`, sobre a árvore pronta, como `app.contrato_v2.regras`.

Fontes: MOC 7.0, Anexo I e Visão Geral (seção 8.5, RECOPI); NT 2021.003 v1.50 (GTIN); NT 2021.004 v1.35 (`tpAto`); NT
2024.003 v1.10 (`agropecuario`); NT 2025.002-RTC v1.62; NT 2026.002 v1.11 (`tpImp` 6).

Fora daqui: o GTIN no cadastro (9I03 e 9I12), que só a SEFAZ consulta, e o dígito da IE por UF (211), sem roteiro versionado. As
facultativas, a critério da UF, viram aviso (`app.contrato_v2.avisos`): prazo do `dhSaiEnt` (504 a 506), regime especial (941) e as
do `agropecuario` que cruzam NCM e guia (309, 310, 312, 835 e 836).
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal

from app.contrato_v2.regras import CENTAVO, MOC, NT_TIPO_2, Arvore, Contexto, Registrar, _regra
from app.nfe.totais import caminho
from app.rtc.nfe import suframa_valida
from app.tax.tabelas_nfe import prefixo_gs1_valido, unidade_do_comercio_exterior
from notasbr.cadastros import cnpj_valido, cpf_valido, mesma_raiz
from notasbr.chave import cnpj_da_chave

NT_GTIN = "NT 2021.003 v1.50"
NT_PROCESSO = "NT 2021.004 v1.35"
NT_AGRO = "NT 2024.003 v1.10"
NT_RTC = "NT 2025.002-RTC v1.62"
SEM_GTIN = "SEM GTIN"
#: E18-30 (251) e I05k-20 (1166): no AP, só estes dois municípios.
UF_SUFRAMA = frozenset({"AC", "AM", "RO", "RR"})
SUFRAMA_NO_AP = frozenset({"1600303", "1600600"})
#: B07: séries da nota avulsa emitida no site do Fisco, com o CNPJ da SEFAZ na chave (exceção da C27-20).
SERIES_DA_AVULSA = range(890, 900)
#: LC03: tipos de identificação que dispensam o código.
SEM_CODIGO_DO_PRODUTO = frozenset({"91", "99"})
#: LC02: telefone celular inteligente, sempre identificado pelo IMEI.
NCM_SMARTPHONE = "85171300"
#: I14-10 (817): além da exportação, as operações vinculadas a ela.
CFOP_VINCULADO_A_EXPORTACAO = frozenset(
    {"1501", "2501", "5501", "5502", "5504", "5505", "6501", "6502", "6504", "6505"}
)
XPROD_HOMOLOGACAO = "NOTA FISCAL EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"


@dataclass(frozen=True, slots=True)
class Complementos:
    """O que estas regras leem além de `regras.Contexto`."""

    #: Data da saída em Brasília; sem `dhSaiEnt`, a da emissão.
    saida: date
    homologacao: bool
    #: Tags do `emit` que o pedido acrescenta às do cadastro da nota.
    emit: Arvore
    ie_emitente: str
    codigo_municipio_emitente: str
    emitente_pessoa_fisica: bool
    inf_adic: Arvore | None = None
    agropecuario: Arvore | None = None


def gtin_valido(codigo: str) -> bool:
    """DV do GTIN de 8, 12, 13 ou 14 dígitos: pesos 3 e 1 alternados, da direita para a esquerda, módulo 10."""
    soma = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(codigo[:-1])))
    return (10 - soma % 10) % 10 == int(codigo[-1])


def _dv_recopi(numero: str) -> str:
    """Módulo 11 com pesos 1, 2, 3... da direita para a esquerda; resto 0 ou 1 dá zero."""
    resto = sum(int(d) * peso for peso, d in enumerate(reversed(numero), start=1)) % 11
    return "0" if resto < 2 else str(11 - resto)


def recopi_valido(numero: str, hoje: date) -> bool:
    """MOC 7.0, Visão Geral, 8.5: `aaaammddHHMMSSffffDD`, de 2013 até o mês atual, com dois dígitos verificadores."""
    try:
        instante = datetime.strptime(numero[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return False
    no_periodo = instante.year >= 2013 and (instante.year, instante.month) <= (
        hoje.year,
        hoje.month,
    )
    return no_periodo and all(_dv_recopi(numero[:n]) == numero[n] for n in (18, 19))


def _area_suframa(uf: object, municipio: object) -> bool:
    return uf in UF_SUFRAMA or (uf == "AP" and municipio in SUFRAMA_NO_AP)


# ----------------------------------------------------------------------------------- identificação da nota


def _impressao(ctx: Contexto, registrar: Registrar) -> None:
    tipo = ctx.ide.get("tpImp")
    if tipo is None or (tipo in {"4", "5"}) == (ctx.modelo == "65"):
        return
    texto = (
        "B21-10 (709): NFC-e com formato de DANFE inválido"
        if ctx.modelo == "65"
        else "B21-20 (710): NF-e com formato de DANFE inválido"
    )
    _regra(
        registrar,
        f"{MOC}, {texto}",
        tag="tpImp",
        recebido=tipo,
        esperado=["4", "5"] if ctx.modelo == "65" else ["0", "1", "2", "3", "6"],
    )


def _descricao_em_homologacao(ctx: Contexto, extra: Complementos, registrar: Registrar) -> None:
    descricao = caminho(ctx.det[0], "prod", "xProd")
    if ctx.tipo_2 and extra.homologacao and descricao != XPROD_HOMOLOGACAO:
        _regra(
            registrar,
            f"{NT_TIPO_2}, I04-10 (373): descrição do primeiro item da NF-e com tpImp 6 em homologação",
            item=1,
            tag="xProd",
            recebido=descricao,
            esperado=XPROD_HOMOLOGACAO,
        )


def _municipio_do_consumo(ctx: Contexto, registrar: Registrar) -> None:
    informado = ctx.ide.get("cMunFGIBS")
    fora = ctx.ide["indPres"] == "5"
    if ctx.modelo == "65":
        if informado is not None and not fora:
            _regra(
                registrar,
                f"{NT_RTC}, B25b-60 (1000): município do fato gerador do IBS só com indPres 5",
                tag="cMunFGIBS",
                recebido=informado,
            )
        if informado is None and fora:
            _regra(
                registrar,
                f"{NT_RTC}, B25b-70 (1005): operação presencial fora do estabelecimento sem o município do fato gerador "
                "do IBS",
                tag="cMunFGIBS",
                recebido=None,
                esperado="informado",
            )
    elif informado is not None and (not fora or caminho(ctx.destinatario, "enderDest") is not None):
        _regra(
            registrar,
            f"{NT_RTC}, B12a: cMunFGIBS só com indPres 5 e sem o endereço do destinatário",
            tag="cMunFGIBS",
            recebido=informado,
        )


def _tres_meses_depois(dia: date) -> str:
    """`AAAA-MM-DD`; dia que o mês não tem vira o último dele."""
    ano, mes = divmod(dia.year * 12 + dia.month - 1 + 3, 12)
    return f"{ano:04d}-{mes + 1:02d}-{min(dia.day, calendar.monthrange(ano, mes + 1)[1]):02d}"


def _datas(ctx: Contexto, extra: Complementos, registrar: Registrar) -> None:
    if "dhSaiEnt" in ctx.ide and (ctx.modelo == "65" or ctx.tipo_2):
        _regra(
            registrar,
            f"{MOC}, B10-10 (705; {NT_TIPO_2}): NFC-e ou NF-e com tpImp 6 com data de entrada/saída",
            tag="dhSaiEnt",
            recebido="informado",
        )
    entrega = ctx.ide.get("dPrevEntrega")
    if entrega is None:
        return
    if ctx.modelo == "65":
        _regra(
            registrar,
            f"{NT_RTC}, B10a-10 (1153): NFC-e com data de previsão de entrega",
            tag="dPrevEntrega",
            recebido=entrega,
        )
        return
    # `AAAA-MM-DD` ordena como texto.
    saida, limite = extra.saida.isoformat(), _tres_meses_depois(extra.saida)
    if not saida <= entrega <= limite:
        texto = (
            "B10a-30 (1155): previsão de entrega anterior à saída (ou à emissão)"
            if entrega < saida
            else "B10a-20 (1154): previsão de entrega a mais de 3 meses da saída (ou da emissão)"
        )
        _regra(
            registrar,
            f"{NT_RTC}, {texto}",
            tag="dPrevEntrega",
            recebido=entrega,
            esperado=f"de {saida} a {limite}",
        )
    if ctx.ide["finNFe"] not in {"1", "4"}:
        _regra(
            registrar,
            f"{NT_RTC}, B10a-40 (1156): previsão de entrega só na NF-e normal ou de devolução",
            tag="dPrevEntrega",
            recebido=ctx.ide["finNFe"],
            esperado="finNFe 1 ou 4",
        )
    if ctx.transp.get("modFrete") in {"1", "4", "9"}:
        _regra(
            registrar,
            f"{NT_RTC}, B10a-50 (1157): previsão de entrega não permitida para a modalidade de frete",
            tag="dPrevEntrega",
            recebido=ctx.transp["modFrete"],
            esperado="modFrete 0, 2 ou 3",
        )


# ----------------------------------------------------------------------------------- emitente e destinatário


def _mesma_ie(uma: str, outra: object) -> bool:
    """MOC 7.0, Anexo I, nota *2: os zeros não significativos da IE são desprezados."""
    return isinstance(outra, str) and uma.lstrip("0") == outra.lstrip("0")


def _ie_do_substituto(ctx: Contexto, extra: Complementos, registrar: Registrar) -> None:
    iest = extra.emit.get("IEST")
    if not isinstance(iest, str):
        return
    if ctx.modelo == "65" or ctx.tipo_2:
        _regra(
            registrar,
            f"{MOC}, C18-10 (718; {NT_TIPO_2}): NFC-e ou NF-e com tpImp 6 com IE de substituto tributário",
            tag="emit/IEST",
            recebido="informado",
        )
    if ctx.ide["idDest"] == "3":
        _regra(
            registrar,
            f"{MOC}, C18-14 (347): IE do substituto tributário em operação que não é interestadual",
            tag="emit/IEST",
            recebido="informado",
        )
    if _mesma_ie(iest, extra.ie_emitente) or _mesma_ie(iest, caminho(ctx.destinatario, "IE")):
        _regra(
            registrar,
            f"{MOC}, C18-40 (363): IE do substituto tributário idêntica à do emitente ou à do destinatário",
            tag="emit/IEST",
            recebido="igual",
            esperado="inscrição de substituto na UF do destinatário",
        )


#: Documento adicional do mesmo tipo do principal e documento inválido, por parte e por tag.
REGRAS_DO_ADICIONAL = {
    ("emit", "CPFAdicional"): ("C24-10 (1291)", "C24-20 (1292)"),
    ("emit", "CNPJAdicional"): ("C25-10 (1293)", "C25-20 (1294)"),
    ("dest", "CPFAdicional"): ("E22-10 (1299)", "E22-20 (1300)"),
    ("dest", "CNPJAdicional"): ("E23-10 (1301)", "E23-20 (1302)"),
}


def _identificacao_adicional(
    parte: str, grupo: object, principal: str | None, registrar: Registrar
) -> None:
    """`principal`: tag do documento que já identifica a pessoa (`None` no estrangeiro)."""
    for tag, valido in (("CPFAdicional", cpf_valido), ("CNPJAdicional", cnpj_valido)):
        documento = caminho(grupo, tag)
        if not isinstance(documento, str):
            continue
        indevido, invalido = REGRAS_DO_ADICIONAL[parte, tag]
        if tag == f"{principal}Adicional":
            _regra(
                registrar,
                f"{NT_RTC}, {indevido}: {tag} informado indevidamente, o documento principal já é desse tipo",
                tag=f"{parte}/gIdentificacaoAdicional/{tag}",
                recebido="informado",
            )
        elif not valido(documento):
            _regra(
                registrar,
                f"{NT_RTC}, {invalido}: {tag} inválido",
                tag=f"{parte}/gIdentificacaoAdicional/{tag}",
                recebido="dígito verificador inválido",
                esperado="documento válido",
            )


def _contranota(ctx: Contexto, extra: Complementos, registrar: Registrar) -> None:
    indicador = caminho(extra.emit, "gContranotaPR", "cIndOpCN")
    if indicador is None:
        return
    if ctx.modelo == "65":
        _regra(
            registrar,
            f"{NT_RTC}, C26-10 (1295): contranota de produtor rural na NFC-e",
            tag="emit/gContranotaPR",
            recebido="informado",
        )
        return
    if ctx.ide["tpNF"] != "0" or ctx.ide["finNFe"] != "1":
        _regra(
            registrar,
            f"{NT_RTC}, C26-20 (1296): contranota de produtor rural só em NF-e de entrada normal",
            tag="emit/gContranotaPR",
            recebido=f"tpNF {ctx.ide['tpNF']}, finNFe {ctx.ide['finNFe']}",
            esperado="tpNF 0, finNFe 1",
        )
    if indicador not in {"1", "2", "3"}:
        return
    chaves = [chave for ref in ctx.nfref if isinstance(chave := ref.get("refNFe"), str)]
    if not chaves:
        _regra(
            registrar,
            f"{NT_RTC}, C27-10 (1297): cIndOpCN 1, 2 ou 3 exige a NF-e de saída do produtor em NFref",
            tag="NFref/refNFe",
            recebido=None,
            esperado="informado",
        )
    cnpj, cpf = caminho(ctx.destinatario, "CNPJ"), caminho(ctx.destinatario, "CPF")
    for chave in chaves:
        if int(chave[22:25]) in SERIES_DA_AVULSA:
            continue
        emissor = cnpj_da_chave(chave)
        mesmo = (
            mesma_raiz(emissor, cnpj) if isinstance(cnpj, str) else emissor == str(cpf).zfill(14)
        )
        if not mesmo:
            _regra(
                registrar,
                f"{NT_RTC}, C27-20 (1298): o emitente da NF-e referenciada difere do destinatário da contranota",
                tag="NFref/refNFe",
                recebido="outro emitente",
                esperado="mesmo CNPJ base ou CPF do destinatário",
            )


def _suframa_do_destinatario(ctx: Contexto, registrar: Registrar) -> None:
    isuf = caminho(ctx.destinatario, "ISUF")
    if not isinstance(isuf, str):
        return
    if ctx.modelo == "65":
        _regra(
            registrar,
            f"{MOC}, E18-10 (730): NFC-e com Inscrição SUFRAMA",
            tag="dest/ISUF",
            recebido="informado",
        )
        return
    if not suframa_valida(isuf):
        _regra(
            registrar,
            f"{MOC}, E18-20 (235): Inscrição SUFRAMA inválida",
            tag="dest/ISUF",
            recebido="dígito verificador inválido",
            esperado="inscrição com dígito verificador válido (MOC 7.0, Anexo XI.01)",
        )
    endereco = caminho(ctx.destinatario, "enderDest")
    if not _area_suframa(caminho(endereco, "UF"), caminho(endereco, "cMun")):
        _regra(
            registrar,
            f"{NT_RTC}, E18-30 (251): UF ou município do destinatário não pertence à SUFRAMA",
            tag="dest/ISUF",
            recebido=caminho(endereco, "UF"),
            esperado="AC, AM, RO, RR, ou Macapá e Santana no AP",
        )


# ----------------------------------------------------------------------------------- produto


def _gtin(n: int, det: Arvore, registrar: Registrar) -> None:
    comercial, tributavel = (str(caminho(det, "prod", tag)) for tag in ("cEAN", "cEANTrib"))
    for tag, codigo, regra, do_prefixo in (
        ("cEAN", comercial, "I03-10 (611)", "I03-20 (882)"),
        ("cEANTrib", tributavel, "I12-10 (612)", "I12-20 (884)"),
    ):
        if codigo == SEM_GTIN:
            continue
        if not gtin_valido(codigo):
            _regra(
                registrar,
                f"{NT_GTIN}, {regra}: {tag} com dígito de controle inválido",
                item=n,
                tag=tag,
                recebido=codigo,
                esperado="GTIN de 8, 12, 13 ou 14 dígitos com dígito válido, ou SEM GTIN",
            )
        elif not prefixo_gs1_valido(codigo):
            _regra(
                registrar,
                f"{NT_GTIN}, {do_prefixo}: {tag} com prefixo inválido",
                item=n,
                tag=tag,
                recebido=codigo,
                esperado="prefixo da Tabela Prefixo GS1 do Portal da NF-e; o GTIN de 14 dígitos não começa com zero",
            )
    if (comercial == SEM_GTIN) != (tributavel == SEM_GTIN):
        falta, regra = (
            ("cEAN", "I12-40 (886)") if comercial == SEM_GTIN else ("cEANTrib", "I12-30 (885)")
        )
        _regra(
            registrar,
            f"{NT_GTIN}, {regra}: cEAN e cEANTrib vão juntos",
            item=n,
            tag=falta,
            recebido=SEM_GTIN,
            esperado="GTIN informado, como no outro campo",
        )
    if caminho(det, "imposto", "ISSQN") is not None and (comercial, tributavel) != (
        SEM_GTIN,
        SEM_GTIN,
    ):
        _regra(
            registrar,
            f"{NT_GTIN}, U01-30 (887): item com ISSQN não tem GTIN",
            item=n,
            tag="cEAN",
            recebido="informado",
            esperado=SEM_GTIN,
        )


def _unidade_tributavel(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    """I11-20 (630), só na NF-e normal; o produto é arredondado e a tolerância é de 0,01 (nota *4 do Anexo I)."""
    total, quantidade, unitario, na_comercial = (
        caminho(det, "prod", tag) for tag in ("vProd", "qTrib", "vUnTrib", "qCom")
    )
    if ctx.ide["finNFe"] != "1" or (quantidade, unitario) == (
        na_comercial,
        caminho(det, "prod", "vUnCom"),
    ):
        return
    assert isinstance(total, Decimal)
    assert isinstance(quantidade, Decimal)
    assert isinstance(unitario, Decimal)
    calculado = (quantidade * unitario).quantize(CENTAVO, rounding=ROUND_HALF_EVEN)
    if abs(total - calculado) > CENTAVO:
        _regra(
            registrar,
            f"{MOC}, I11-20 (630): vProd = vUnTrib x qTrib, com tolerância de 0,01",
            item=n,
            tag="vUnTrib",
            recebido=str(calculado),
            esperado=str(total),
        )


def _unidade_do_comercio_exterior(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    """NCM fora da tabela, ou ainda sem vigência na emissão, não tem unidade a comparar."""
    exportacao = ctx.ide["tpNF"] == "1" and ctx.ide["idDest"] == "3"
    vinculada = caminho(det, "prod", "CFOP") in CFOP_VINCULADO_A_EXPORTACAO
    if ctx.modelo != "55" or not (exportacao or vinculada):
        return
    informada = str(caminho(det, "prod", "uTrib"))
    esperada = unidade_do_comercio_exterior(str(caminho(det, "prod", "NCM")), ctx.data_emissao)
    if esperada is not None and informada.upper() != esperada.upper():
        _regra(
            registrar,
            f"{MOC}, I14-10 (817): unidade tributável incompatível com o NCM em operação com o comércio exterior",
            item=n,
            tag="uTrib",
            recebido=informada,
            esperado=esperada,
        )


def _recopi(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    numero = caminho(det, "prod", "nRECOPI")
    if not isinstance(numero, str):
        return
    if ctx.modelo == "65" or ctx.tipo_2:
        _regra(
            registrar,
            f"{MOC}, LB01-10 (348; {NT_TIPO_2}): NFC-e ou NF-e com tpImp 6 com grupo RECOPI",
            item=n,
            tag="nRECOPI",
            recebido="informado",
        )
    elif not recopi_valido(numero, ctx.hoje):
        _regra(
            registrar,
            f"{MOC}, LB01-30 (350): número do RECOPI inválido (Visão Geral, 8.5)",
            item=n,
            tag="nRECOPI",
            recebido=numero,
            esperado="aaaammddHHMMSSffff e dois dígitos verificadores, de 2013 até o mês atual",
        )


def _identificacao_do_produto(n: int, det: Arvore, registrar: Registrar) -> None:
    grupo = caminho(det, "prod", "identProd")
    tipo = caminho(grupo, "tpIdentProd")
    if tipo is None:
        return
    if tipo not in SEM_CODIGO_DO_PRODUTO and caminho(grupo, "cIdentProd") is None:
        _regra(
            registrar,
            f"{NT_RTC}, LC03: tpIdentProd diferente de 91 e 99 pede ao menos um cIdentProd",
            item=n,
            tag="identProd/cIdentProd",
            recebido=None,
            esperado="informado",
        )
    if caminho(det, "prod", "NCM") == NCM_SMARTPHONE and tipo != "04":
        _regra(
            registrar,
            f"{NT_RTC}, LC02: NCM {NCM_SMARTPHONE} é identificado pelo IMEI",
            item=n,
            tag="identProd/tpIdentProd",
            recebido=tipo,
            esperado="04",
        )


def _subapuracao_na_zfm(
    ctx: Contexto, extra: Complementos, n: int, det: Arvore, registrar: Registrar
) -> None:
    informado = caminho(det, "prod", "tpCredPresIBSZFM")
    if informado is None:
        return
    if ctx.modelo == "65":
        _regra(
            registrar,
            f"{NT_RTC}, I05k-10 (1165): classificação para subapuração do IBS na ZFM na NFC-e",
            item=n,
            tag="tpCredPresIBSZFM",
            recebido=informado,
        )
    elif not _area_suframa(ctx.uf_emitente, extra.codigo_municipio_emitente):
        _regra(
            registrar,
            f"{NT_RTC}, I05k-20 (1166): classificação para subapuração do IBS na ZFM informada indevidamente",
            item=n,
            tag="tpCredPresIBSZFM",
            recebido=ctx.uf_emitente,
            esperado="emitente em AC, AM, RO, RR, ou Macapá e Santana no AP",
        )


# ----------------------------------------------------------------------------------- informações adicionais


def _lista(valor: object) -> Sequence[Arvore]:
    return valor if isinstance(valor, list) else ()


def _processos(inf_adic: Arvore | None, registrar: Registrar) -> None:
    for indice, processo in enumerate(_lista(caminho(inf_adic, "procRef")), start=1):
        if "tpAto" in processo and processo.get("indProc") != "0":
            _regra(
                registrar,
                f"{NT_PROCESSO}, Z13: tpAto é do ato concessório da SEFAZ (indProc 0)",
                tag=f"infAdic/procRef[{indice}]/tpAto",
                recebido=processo["tpAto"],
            )


def _receituarios(agropecuario: Arvore | None, registrar: Registrar) -> None:
    for indice, defensivo in enumerate(_lista(caminho(agropecuario, "defensivo")), start=1):
        if not cpf_valido(str(defensivo["CPFRespTec"])):
            _regra(
                registrar,
                f"{NT_AGRO}, ZF03a-10 (308): CPF inválido para o responsável técnico do receituário",
                tag=f"agropecuario/defensivo[{indice}]/CPFRespTec",
                recebido="dígito verificador inválido",
                esperado="CPF válido",
            )


def conferir(ctx: Contexto, extra: Complementos, registrar: Registrar) -> None:
    """Aplica todas as regras; cada divergência vai para `registrar(codigo, **detalhe)`."""
    _impressao(ctx, registrar)
    _descricao_em_homologacao(ctx, extra, registrar)
    _municipio_do_consumo(ctx, registrar)
    _datas(ctx, extra, registrar)
    _ie_do_substituto(ctx, extra, registrar)
    _identificacao_adicional(
        "emit",
        extra.emit.get("gIdentificacaoAdicional"),
        "CPF" if extra.emitente_pessoa_fisica else "CNPJ",
        registrar,
    )
    dest = ctx.destinatario or {}
    _identificacao_adicional(
        "dest",
        dest.get("gIdentificacaoAdicional"),
        next((tag for tag in ("CPF", "CNPJ") if tag in dest), None),
        registrar,
    )
    _contranota(ctx, extra, registrar)
    _suframa_do_destinatario(ctx, registrar)
    for n, det in enumerate(ctx.det, start=1):
        _gtin(n, det, registrar)
        _unidade_tributavel(ctx, n, det, registrar)
        _unidade_do_comercio_exterior(ctx, n, det, registrar)
        _recopi(ctx, n, det, registrar)
        _identificacao_do_produto(n, det, registrar)
        _subapuracao_na_zfm(ctx, extra, n, det, registrar)
    _processos(extra.inf_adic, registrar)
    _receituarios(extra.agropecuario, registrar)


__all__ = ["Complementos", "conferir", "gtin_valido", "recopi_valido"]
