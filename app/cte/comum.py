"""Peças comuns do CT-e (modelo 57), do CT-e Simplificado (57, `CTeSimp`) e do CT-e OS (modelo 67): formatação,
endereço, componentes, ICMS e as conferências de chave, município, CFOP e autorizados ao XML que o Anexo I do MOC e
a NT CT-e 2024.002 repetem com o mesmo texto.

Os dois documentos usam os mesmos tipos do `cteTiposBasico_v4.00.xsd` para endereço (`TEndereco`/`TEndeEmi`),
componente do valor (`Comp`) e os grupos do ICMS (`TImp` no 57, `TImpOS` no 67; a única diferença é o `ICMS60`,
que só o 57 tem). Um lugar só evita que uma regra (a 675 do Anexo I, por exemplo) seja corrigida num documento e
esquecida no outro.

Nenhum valor fiscal é decidido aqui: CST, base, alíquota e valor vêm do pedido. O que se faz é formatar sem
arredondar (valor com mais casas do que o leiaute aceita é erro do pedido) e conferir as contas que o MOC manda
conferir.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from lxml import etree

from app.core.fiscal import FUSO_BRASILIA, em_brasilia
from app.cte import EMISSAO_OFFLINE
from app.danfse.localidades import municipio
from app.tax import cfop as tabela_cfop
from notasbr.cadastros import cnpj_valido, cpf_valido, exigir_cnpj_alfa_vigente
from notasbr.chave import (
    MENSAGEM_CHAVE_INVALIDA,
    UFS,
    ChaveAcesso,
    chave_valida,
    codigo_uf,
    forma_chave,
)
from notasbr.erros import ChaveInvalida

NS = "http://www.portalfiscal.inf.br/cte"

#: Tolerância da regra 675 (ICMS = base x alíquota): "R$ 0,01 para mais ou para menos" (Anexo I, 2.1 e 2.2).
TOLERANCIA = Decimal("0.01")
#: Teto de `vTPrest` da regra 650 do Anexo I ("R$ 9.999.999,99").
LIMITE_VALOR_PRESTACAO = Decimal("9999999.99")
#: Faixa de série reservada (regra 670 do Anexo I).
SERIES_RESERVADAS = range(890, 900)
#: `TUf` aceita `EX` (exterior); as regras de operação interna/interestadual excluem esse caso.
UF_EXTERIOR = "EX"
#: `tpEmis` emitidos no CT-e e no CT-e Simplificado: normal, off-line (NT CT-e 2026.004 v1.02 §6) e SVC-RS/SVC-SP
#: (MOC CT-e 4.00 §11.3.3). EPEC (4) e FS-DA (5) saíram com a NT 2026.004 §6; NFF (3) é do fisco.
FORMAS_DE_EMISSAO = ("1", EMISSAO_OFFLINE, "7", "8")
#: MOC CT-e 4.00, Visão Geral, item 12 ("Relação de CFOP válidos para autorização de CT-e"): regra 676 (G044 no
#: CT-e Simplificado, NT 2024.002 §2.3).
CFOP_DE_TRANSPORTE = frozenset(
    {
        "5351", "5352", "5353", "5354", "5355", "5356", "5357", "5359", "5360",
        "5601", "5602", "5603", "5605", "5606", "5932", "5949",
        "6351", "6352", "6353", "6354", "6355", "6356", "6357", "6359", "6360",
        "6603", "6932", "6949",
        "7358", "7949",
    }
)  # fmt: skip
#: Regras 524 e 908 (954 no CT-e Simplificado): prestação iniciada em UF diversa da do prestador.
CFOP_UF_DIVERSA = frozenset({"5932", "6932"})
#: UFs que não aceitam tomador isento de inscrição (indIEToma=2): NT CT-e 2025.001 v1.14b §15, p. 20, regra 617 (G024 do
#: CT-e e H093 do CT-e OS). A lista do CT-e Simplificado é a da NT 2024.002 (`app.ctesimp.gerador`).
UFS_SEM_TOMADOR_ISENTO = frozenset(
    {"AM", "BA", "CE", "GO", "MG", "MS", "MT", "PE", "RN", "SE", "SP", "PI", "PA", "RJ"}
)
#: `IE` do tomador isento (regra 482).
ISENTO = "ISENTO"


def sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        el.text = str(texto)
    return el


def opcional(pai: etree._Element, tag: str, texto: object | None) -> None:
    """Campo opcional: ausente fica ausente, nunca vira zero nem texto vazio."""
    if texto is not None:
        sub(pai, tag, texto)


def decimal_formatado(valor: Decimal, casas: int, *, campo: str) -> str:
    """Formata sem arredondar: valor com mais casas do que o leiaute aceita é erro do pedido."""
    if not valor.is_finite():
        raise ValueError(f"{campo}: valor numérico inválido")
    if int(valor.as_tuple().exponent) < -casas:
        raise ValueError(f"{campo}: no máximo {casas} casas decimais (recebido {valor})")
    if valor < 0:
        raise ValueError(f"{campo}: valor negativo não é aceito pelo leiaute")
    return f"{valor:.{casas}f}"


def dinheiro(valor: Decimal, campo: str) -> str:
    return decimal_formatado(valor, 2, campo=campo)


def dinheiro_opcional(valor: Decimal | None, campo: str) -> str | None:
    return None if valor is None else dinheiro(valor, campo)


def conferir_produto(
    *, valor: Decimal, base: Decimal, aliquota: Decimal, regra: str, rotulo: str
) -> None:
    """`valor` = `base` x `aliquota`/100 com a tolerância de R$ 0,01 do MOC; levanta `ValueError` com a regra."""
    esperado = base * aliquota / Decimal(100)
    if abs(esperado - valor) > TOLERANCIA:
        raise ValueError(
            f"{regra}: {rotulo} ({valor}) não corresponde à base x alíquota ({esperado})"
        )


# ---------------------------------------------------------------------------
# Conferências comuns (Anexo I do MOC CT-e 4.00; NT CT-e 2024.002 §2.3)
# ---------------------------------------------------------------------------


def codigo_da_uf(uf: str) -> str | None:
    """Código IBGE da UF; `None` para o que não é UF (o `EX` do exterior)."""
    try:
        return codigo_uf(uf)
    except ValueError:
        return None


def conferir_municipio(municipio_ibge: str, uf: str, *, regra: str, papel: str) -> None:
    """Município deve pertencer à UF: os 2 dígitos da esquerda do código IBGE são o código da UF."""
    if uf == UF_EXTERIOR:
        return
    if municipio_ibge[:2] != codigo_da_uf(uf):
        raise ValueError(f"rejeição {regra}: código de município diverge da UF ({papel})")


def conferir_municipio_existe(municipio_ibge: str, uf: str, *, regra: str, papel: str) -> None:
    """Município na Tabela de Municípios do IBGE (`data/ibge_municipios.json`): 713, 536, 537, 541, 542."""
    if uf != UF_EXTERIOR and municipio(municipio_ibge) is None:
        raise ValueError(
            f"rejeição {regra}: município {municipio_ibge} inexistente na tabela do IBGE ({papel})"
        )


def conferir_documento_do_tomador(cnpj: str | None, cpf: str | None, *, nota: str = "") -> None:
    """Regras 444 e 445: dígito de controle e zeros do CNPJ ou do CPF do tomador."""
    if cnpj is not None and not cnpj_valido(cnpj):
        raise ValueError(f"{nota}rejeição 444: CNPJ do tomador inválido")
    if cpf is not None and not cpf_valido(cpf):
        raise ValueError(f"{nota}rejeição 445: CPF do tomador inválido")


def conferir_ie_do_tomador(
    ie: str | None, *, uf: str, indicador: str, ufs_sem_isento: frozenset[str], nota: str = ""
) -> None:
    """Regras 481, 482 e 617: a IE do tomador pelo `indIEToma` (1 contribuinte, 2 isento de inscrição)."""
    if indicador == "1" and (not ie or ie == ISENTO):
        raise ValueError(
            f"{nota}rejeição 481: IE deve ser informada para tomador contribuinte (indIEToma 1)"
        )
    if indicador == "2":
        if ie != ISENTO:
            raise ValueError(
                f"{nota}rejeição 482: IE do tomador isento de inscrição (indIEToma 2) deve ser ISENTO"
            )
        if uf in ufs_sem_isento:
            raise ValueError(
                f"{nota}rejeição 617: UF do tomador ({uf}) não aceita contribuinte isento de inscrição"
            )


def chave_possivel(chave: str, modelo: str | None) -> bool:
    """O que as regras de chave referenciada do MOC conferem sem a base: DV, `modelo` (quando dado), UF, CNPJ/CPF e número
    zerados, `tpEmis` 0, mês de 1 a 12 e "Ano [...] maior que atual".

    A chave do CF-e SAT (59) é outra: série do equipamento (9), número do cupom (6, "iniciados em 000001"; o 000000 é o
    do teste fim a fim) e código (6), sem `tpEmis` (ER SAT 2.29.04, 4.7, p. 122, e p. 24, 68 e 110)."""
    sat = chave[20:22] == "59"
    numero = chave[31:37] if sat else chave[25:34]
    return (
        chave_valida(chave)
        and modelo in (None, chave[20:22])
        and chave[:2] in UFS
        and bool(chave[6:20].strip("0"))
        and bool(numero.strip("0"))
        and (sat or chave[34] != "0")
        and 2000 + int(chave[2:4]) <= datetime.now(FUSO_BRASILIA).year
        and 1 <= int(chave[4:6]) <= 12
    )


def conferir_chaves(
    chaves: tuple[str, ...], *, modelo: str | None, duplicada: str, invalida: str
) -> None:
    """Cada chave é `chave_possivel`; sem repetição."""
    vistas: set[str] = set()
    for chave in chaves:
        if not chave_possivel(chave, modelo):
            raise ValueError(
                f"rejeição {invalida}: chave de acesso inválida (dígito verificador, UF, ano, mês, CNPJ, número ou forma "
                f"de emissão impossível, ou modelo diferente de {modelo}) [chave: {chave}]"
            )
        if chave in vistas:
            raise ValueError(f"rejeição {duplicada}: chave de acesso duplicada [chave: {chave}]")
        vistas.add(chave)


#: Chave "anterior a 6 meses da Data de Autorização": NT CT-e 2024.001 p. 6 (G040a, G065a, G071a, H029a, H038a, H046a) e
#: 2024.002 (G021, G028, G037); NT MDF-e 2024.001 (F30a, F37a) e 2024.002 (F36b).
MESES_DA_CHAVE = 6
#: Complementado: 12 meses, com exceção de 24 por modal (NT CT-e 2024.001 p. 6 e 2025.001 §12, p. 20, G161a e H102a). O
#: CT-e OS fica nos 12 porque este motor só o emite no modal rodoviário.
MESES_DO_COMPLEMENTADO = 12
MESES_DO_COMPLEMENTADO_ESTENDIDO = 24
#: `CRT` 3 e `tpRegimeIBSCBS` 2 (optante pendente do Simples): NT CT-e 2026.005 v1.01, §2.1 e §10.
REGIME_NORMAL = "3"
OPTANTE_PENDENTE = "2"


def chave_antiga(chave: str, emissao: datetime, *, meses: int) -> bool:
    """O mês da chave (`AAMM`) é de mais de `meses` antes do da emissão, na hora de Brasília.

    A emissão vem antes da autorização, então o que é antigo para ela é antigo para o autorizador: a conferência local
    não recusa nada que ele aceitaria."""
    emissao = em_brasilia(emissao)
    da_chave = (2000 + int(chave[2:4])) * 12 + int(chave[4:6])
    return da_chave < emissao.year * 12 + emissao.month - meses


def conferir_recentes(
    chaves: tuple[str, ...], emissao: datetime, *, meses: int, regra: str, qual: str
) -> None:
    """Nenhuma das `chaves` é `chave_antiga`; `qual` completa "chave de acesso ... muito antiga"."""
    for chave in chaves:
        if chave_antiga(chave, emissao, meses=meses):
            raise ValueError(
                f"rejeição {regra}: chave de acesso {qual} muito antiga, de mais de {meses} meses antes da "
                f"emissão [chave: {chave}]"
            )


def conferir_periodo_dos_complementados(
    chaves: tuple[str, ...], *, crt: str, regime_ibscbs: str | None
) -> None:
    """909: o complementar de emitente do Simples (CRT 1, 2 e 4, ou 3 com opção pendente) é de um mês só."""
    simples = crt != REGIME_NORMAL or regime_ibscbs == OPTANTE_PENDENTE
    if simples and len({chave[2:6] for chave in chaves}) > 1:
        raise ValueError(
            "rejeição 909: as chaves de acesso de todos os CT-e complementados devem corresponder ao mesmo período "
            "(ano e mês) quando o emitente é do Simples Nacional (NT CT-e 2026.005 §10)"
        )


def conferir_cnpj_vigente(
    cnpj: str | None, *, ambiente: str, emissao: datetime, documento: str = "CT-e"
) -> None:
    """CNPJ com letra só onde o ambiente já o aceita (NT 2025.001, cronograma).

    `CnpjAlfanumericoNaoAceito` é `ValueError`: a rota a converte em 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`. CT-e e CT-e
    Simplificado usam esta mesma regra.
    """
    exigir_cnpj_alfa_vigente(cnpj, ambiente=ambiente, quando=emissao.date(), documento=documento)


def conferir_chave(
    chave: str,
    *,
    tipo_emissao: str,
    serie: int,
    numero: int,
    cnpj: str,
    uf: str,
    ambiente: str,
    emissao: datetime,
) -> ChaveAcesso:
    """A chave do próprio CT-e: forma (44 posições, letras só no CNPJ), DV, modelo 57 (732), `tpEmis`, série, número,
    CNPJ (e a vigência do CNPJ com letra) e UF (247) do documento."""
    if not forma_chave(chave):
        raise ValueError(MENSAGEM_CHAVE_INVALIDA)
    conferir_cnpj_vigente(cnpj, ambiente=ambiente, emissao=emissao)
    try:
        lida = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ValueError("chave de CT-e inválida: dígito verificador ou formato") from exc
    if lida.modelo != "57":
        raise ValueError("chave de CT-e deve usar modelo 57")
    if tipo_emissao not in FORMAS_DE_EMISSAO:
        raise ValueError(
            f"tpEmis {tipo_emissao!r} não é emitido: só 1 (normal), 2 (off-line), 7 (SVC-RS) e 8 (SVC-SP)"
        )
    if lida.tp_emis != tipo_emissao:
        raise ValueError(
            f"tpEmis da chave ({lida.tp_emis}) diverge da forma de emissão ({tipo_emissao}): o tpEmis faz "
            "parte da chave de acesso"
        )
    if lida.serie_int != serie or lida.numero_int != numero:
        raise ValueError("série/número do CT-e divergem da chave de acesso")
    if lida.cnpj != cnpj:
        raise ValueError("CNPJ do emitente diverge da chave de acesso")
    if lida.c_uf != codigo_da_uf(uf):
        raise ValueError("rejeição 247: UF do emitente diverge da UF da chave de acesso")
    return lida


def conferir_cfop_de_transporte(cfop: str, emissao: datetime) -> None:
    """Regra 676: CFOP na relação do MOC CT-e 4.00, Visão Geral, item 12, e vigente na emissão em Brasília."""
    motivo = tabela_cfop.recusa(cfop, em_brasilia(emissao).date(), relacao=CFOP_DE_TRANSPORTE)
    if motivo is not None:
        raise ValueError(
            f"rejeição 676: CFOP {cfop} inválido para CT-e (MOC CT-e 4.00, Visão Geral, item 12): {motivo}"
        )


def conferir_cfop(
    cfop: str,
    *,
    emissao: datetime,
    uf_inicio: str,
    uf_fim: str,
    uf_emitente: str,
    regra_uf_diversa_indevida: str,
) -> None:
    """Regras 676, 519 e 524, e a do 5932/6932 indevido (908 no CT-e; 954 no CT-e Simplificado, NT 2024.002)."""
    conferir_cfop_de_transporte(cfop, emissao)
    if uf_fim == UF_EXTERIOR:
        esperado = "7"
    elif uf_inicio == uf_fim:
        esperado = "5"
    else:
        esperado = "6"
    if not cfop.startswith(esperado):
        raise ValueError(
            f"rejeição 519: CFOP inválido para a operação (início {uf_inicio}, fim {uf_fim}): deve iniciar por "
            f"{esperado}"
        )
    if UF_EXTERIOR in (uf_inicio, uf_fim):
        return
    if uf_emitente != uf_inicio and cfop not in CFOP_UF_DIVERSA:
        raise ValueError(
            "rejeição 524: prestação iniciada em UF diversa da do emitente: CFOP deve ser 5932 ou 6932"
        )
    if uf_emitente == uf_inicio and cfop in CFOP_UF_DIVERSA:
        raise ValueError(
            f"rejeição {regra_uf_diversa_indevida}: CFOP 5932 ou 6932 só para prestação iniciada em UF diversa "
            "da do emitente"
        )


#: `autXML` tem no máximo 10 ocorrências no XSD.
LIMITE_AUTORIZADOS = 10


def conferir_autorizados(
    autorizados: tuple[str, ...], *, atores: set[str], ambiente: str, emissao: datetime
) -> None:
    """Autorizados ao XML: 699 (CNPJ, e a vigência do CNPJ com letra), 700 (CPF), 715 (duplicado) e 828 (já é ator).

    O autorizado pode ser pessoa física: a mensagem diz a posição na lista, nunca o documento.
    """
    if len(autorizados) > LIMITE_AUTORIZADOS:
        raise ValueError("autorizados ao XML (autXML): no máximo 10")
    vistos: set[str] = set()
    for posicao, documento in enumerate(autorizados, start=1):
        if len(documento) not in (14, 11):
            raise ValueError(
                f"autorizado ao XML é CNPJ (14 dígitos) ou CPF (11 dígitos): o {posicao}º da lista tem "
                f"{len(documento)} posições"
            )
        if len(documento) == 14 and not cnpj_valido(documento):
            raise ValueError(f"rejeição 699: CNPJ autorizado ao XML inválido ({posicao}º da lista)")
        if len(documento) == 14:
            conferir_cnpj_vigente(documento, ambiente=ambiente, emissao=emissao)
        if len(documento) == 11 and not cpf_valido(documento):
            raise ValueError(f"rejeição 700: CPF autorizado ao XML inválido ({posicao}º da lista)")
        if documento in vistos:
            raise ValueError(f"rejeição 715: autorizado ao XML duplicado ({posicao}º da lista)")
        if documento in atores:
            raise ValueError(
                f"rejeição 828: CNPJ/CPF autorizado ao XML já declarado como ator do CT-e "
                f"({posicao}º da lista)"
            )
        vistos.add(documento)


# ---------------------------------------------------------------------------
# Endereço, local e componente
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Endereco:
    """`TEndereco` (pessoas) e `TEndeEmi` (emitente; este sem país)."""

    logradouro: str
    numero: str
    bairro: str
    municipio_ibge: str
    municipio: str
    uf: str
    complemento: str | None = None
    cep: str | None = None
    #: `cPais`/`xPais`: só no `TEndereco` (pessoa no exterior).
    codigo_pais: str | None = None
    pais: str | None = None


def endereco_xml(pai: etree._Element, tag: str, endereco: Endereco) -> etree._Element:
    el = sub(pai, tag)
    sub(el, "xLgr", endereco.logradouro)
    sub(el, "nro", endereco.numero)
    opcional(el, "xCpl", endereco.complemento)
    sub(el, "xBairro", endereco.bairro)
    sub(el, "cMun", endereco.municipio_ibge)
    sub(el, "xMun", endereco.municipio)
    opcional(el, "CEP", endereco.cep)
    sub(el, "UF", endereco.uf)
    opcional(el, "cPais", endereco.codigo_pais)
    opcional(el, "xPais", endereco.pais)
    return el


@dataclass(frozen=True, slots=True)
class Local:
    """Município de início ou fim da prestação (`cMunIni/xMunIni/UFIni`, `cMunFim/xMunFim/UFFim`)."""

    municipio_ibge: str
    municipio: str
    uf: str


@dataclass(frozen=True, slots=True)
class Componente:
    nome: str
    valor: Decimal


# ---------------------------------------------------------------------------
# ICMS (choice de `imp/ICMS`)
# ---------------------------------------------------------------------------

Campos = tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class Desoneracao:
    """`vICMSDeson` e `cBenef`: os dois juntos ou nenhum (sequência opcional do XSD nos grupos 20, 45, 60, 90 e
    `ICMSOutraUF`)."""

    valor: Decimal
    codigo_beneficio: str

    def campos(self, grupo: str) -> Campos:
        return (
            ("vICMSDeson", dinheiro(self.valor, f"{grupo}/vICMSDeson")),
            ("cBenef", self.codigo_beneficio),
        )


def _desoneracao(desoneracao: Desoneracao | None, grupo: str) -> Campos:
    return () if desoneracao is None else desoneracao.campos(grupo)


@dataclass(frozen=True, slots=True)
class Icms00:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    grupo: Literal["ICMS00"] = "ICMS00"

    def campos(self) -> Campos:
        return (
            ("CST", "00"),
            ("vBC", dinheiro(self.base, "ICMS00/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS00/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS00/vICMS")),
        )


@dataclass(frozen=True, slots=True)
class Icms20:
    reducao_base: Decimal
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS20"] = "ICMS20"

    def campos(self) -> Campos:
        return (
            ("CST", "20"),
            ("pRedBC", dinheiro(self.reducao_base, "ICMS20/pRedBC")),
            ("vBC", dinheiro(self.base, "ICMS20/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS20/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS20/vICMS")),
            *_desoneracao(self.desoneracao, "ICMS20"),
        )


@dataclass(frozen=True, slots=True)
class Icms45:
    """CST 40 (isenção), 41 (não tributado) ou 51 (diferido): o grupo não leva base nem valor."""

    cst: Literal["40", "41", "51"]
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS45"] = "ICMS45"

    def campos(self) -> Campos:
        return (("CST", self.cst), *_desoneracao(self.desoneracao, "ICMS45"))


@dataclass(frozen=True, slots=True)
class Icms60:
    """CST 60: ICMS cobrado por substituição tributária (só no CT-e 57; `TImpOS` não tem o grupo)."""

    base_st_retido: Decimal
    valor_st_retido: Decimal
    aliquota_st_retido: Decimal
    credito: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS60"] = "ICMS60"

    def campos(self) -> Campos:
        return (
            ("CST", "60"),
            ("vBCSTRet", dinheiro(self.base_st_retido, "ICMS60/vBCSTRet")),
            ("vICMSSTRet", dinheiro(self.valor_st_retido, "ICMS60/vICMSSTRet")),
            ("pICMSSTRet", dinheiro(self.aliquota_st_retido, "ICMS60/pICMSSTRet")),
            ("vCred", dinheiro_opcional(self.credito, "ICMS60/vCred")),
            *_desoneracao(self.desoneracao, "ICMS60"),
        )


@dataclass(frozen=True, slots=True)
class Icms90:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    credito: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS90"] = "ICMS90"

    def campos(self) -> Campos:
        return (
            ("CST", "90"),
            ("pRedBC", dinheiro_opcional(self.reducao_base, "ICMS90/pRedBC")),
            ("vBC", dinheiro(self.base, "ICMS90/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS90/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS90/vICMS")),
            ("vCred", dinheiro_opcional(self.credito, "ICMS90/vCred")),
            *_desoneracao(self.desoneracao, "ICMS90"),
        )


@dataclass(frozen=True, slots=True)
class IcmsOutraUF:
    """ICMS devido à UF de origem da prestação, quando diferente da UF do emitente."""

    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMSOutraUF"] = "ICMSOutraUF"

    def campos(self) -> Campos:
        return (
            ("CST", "90"),
            ("pRedBCOutraUF", dinheiro_opcional(self.reducao_base, "ICMSOutraUF/pRedBCOutraUF")),
            ("vBCOutraUF", dinheiro(self.base, "ICMSOutraUF/vBCOutraUF")),
            ("pICMSOutraUF", dinheiro(self.aliquota, "ICMSOutraUF/pICMSOutraUF")),
            ("vICMSOutraUF", dinheiro(self.valor, "ICMSOutraUF/vICMSOutraUF")),
            *_desoneracao(self.desoneracao, "ICMSOutraUF"),
        )


@dataclass(frozen=True, slots=True)
class IcmsSN:
    """Simples Nacional: `CST 90` com `indSN=1`, sem valores (o XSD fixa os dois)."""

    grupo: Literal["ICMSSN"] = "ICMSSN"

    def campos(self) -> Campos:
        return (("CST", "90"), ("indSN", "1"))


#: Grupos do CT-e OS (`TImpOS`).
IcmsOS = Icms00 | Icms20 | Icms45 | Icms90 | IcmsOutraUF | IcmsSN
#: Grupos do CT-e 57 (`TImp`): os do CT-e OS e o `ICMS60`.
Icms = IcmsOS | Icms60


def validar_icms(icms: Icms) -> None:
    """Regra 675 do Anexo I: valor do ICMS = base x alíquota, com tolerância de R$ 0,01 para mais ou para menos.

    "Aplicar a regra de acordo com o grupo de informações de imposto informado": no `ICMS60` são os campos do ST
    retido e no `ICMSOutraUF` os da outra UF. `ICMS45` e `ICMSSN` não têm base.
    """
    if isinstance(icms, Icms45 | IcmsSN):
        return
    if isinstance(icms, Icms60):
        base, aliquota, valor = icms.base_st_retido, icms.aliquota_st_retido, icms.valor_st_retido
    else:
        base, aliquota, valor = icms.base, icms.aliquota, icms.valor
    conferir_produto(
        valor=valor, base=base, aliquota=aliquota, regra="rejeição 675", rotulo="valor do ICMS"
    )


def icms_xml(imp: etree._Element, icms: Icms) -> None:
    grupo = sub(sub(imp, "ICMS"), icms.grupo)
    for tag, valor in icms.campos():
        opcional(grupo, tag, valor)


@dataclass(frozen=True, slots=True)
class IcmsUFFim:
    """`imp/ICMSUFFim`: partilha do ICMS com a UF de término (Anexo I, item 236: prestação interestadual a
    consumidor final não contribuinte). Valores informados pelo chamador; nenhum é calculado aqui."""

    base: Decimal
    percentual_fcp: Decimal
    aliquota_interna: Decimal
    aliquota_interestadual: Decimal
    valor_fcp: Decimal
    valor_uf_fim: Decimal
    valor_uf_inicio: Decimal

    def xml(self, imp: etree._Element) -> None:
        grupo = sub(imp, "ICMSUFFim")
        sub(grupo, "vBCUFFim", dinheiro(self.base, "ICMSUFFim/vBCUFFim"))
        sub(grupo, "pFCPUFFim", dinheiro(self.percentual_fcp, "ICMSUFFim/pFCPUFFim"))
        sub(grupo, "pICMSUFFim", dinheiro(self.aliquota_interna, "ICMSUFFim/pICMSUFFim"))
        sub(grupo, "pICMSInter", dinheiro(self.aliquota_interestadual, "ICMSUFFim/pICMSInter"))
        sub(grupo, "vFCPUFFim", dinheiro(self.valor_fcp, "ICMSUFFim/vFCPUFFim"))
        sub(grupo, "vICMSUFFim", dinheiro(self.valor_uf_fim, "ICMSUFFim/vICMSUFFim"))
        sub(grupo, "vICMSUFIni", dinheiro(self.valor_uf_inicio, "ICMSUFFim/vICMSUFIni"))


__all__ = [
    "CFOP_DE_TRANSPORTE",
    "CFOP_UF_DIVERSA",
    "FORMAS_DE_EMISSAO",
    "LIMITE_AUTORIZADOS",
    "LIMITE_VALOR_PRESTACAO",
    "NS",
    "SERIES_RESERVADAS",
    "TOLERANCIA",
    "UF_EXTERIOR",
    "Componente",
    "Desoneracao",
    "Endereco",
    "Icms",
    "Icms00",
    "Icms20",
    "Icms45",
    "Icms60",
    "Icms90",
    "IcmsOS",
    "IcmsOutraUF",
    "IcmsSN",
    "IcmsUFFim",
    "Local",
    "chave_antiga",
    "chave_possivel",
    "codigo_da_uf",
    "conferir_autorizados",
    "conferir_cfop",
    "conferir_chave",
    "conferir_chaves",
    "conferir_municipio",
    "conferir_produto",
    "decimal_formatado",
    "dinheiro",
    "dinheiro_opcional",
    "endereco_xml",
    "icms_xml",
    "opcional",
    "sub",
    "validar_icms",
]
