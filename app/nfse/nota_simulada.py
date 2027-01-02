"""A NFS-e que o dublê da SEFIN devolve: a DPS recebida, inteira, e os valores que o Anexo I v1.02 manda calcular.

Fonte: `sources/oficiais/nfse-nacional-v102-2026-12-14/anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx`, abas
"LEIAUTE DPS_NFS-e 1.02" (linhas 5 e 43 a 90) e "RN DPS_NFS-e 1.02" (E1263, E1302 a E1311, E1535 e E1555). As contas
seguem a competência (`dCompet`): até 2026 o PIS e a COFINS saem da base do IBS e da CBS e `vTotNF` é o `vLiq`; de 2027
em diante eles ficam, e o IBS e a CBS somam no total.

O que a simulação não sabe fica de fora da nota, nunca estimado:

- alíquota do ISSQN que a DPS não traz (a SEFIN a lê da parametrização do município);
- IBS e CBS de ano sem alíquota fixada, ou de cClassTrib fora da tabela;
- IBS e CBS da compra governamental (o redutor não está na DPS) e da classificação com tributação regular;
- crédito presumido, que não entra no total.

**Arredondamento** para o centavo, com empate para o par: o Anexo I só fala de arredondamento nos valores de locação e
condomínio ("half even"), e o da SEFIN no IBS e na CBS não está publicado.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

from lxml import etree

from app.contrato_v2.tipos import MILHAO, arredonda_par
from app.core.xml_seguro import XmlComDtd, ler_xml_externo
from app.danfse.localidades import municipio
from app.nfse.constants import GRUPO_DO_EMITENTE, NS_NFSE, VersaoLeiaute
from app.nfse.leiaute import perfil
from app.rtc import tabelas
from app.rtc.regras import aliquota_efetiva, valor_da_conta
from app.tributario.reforma import (
    AliquotaNaoFixadaEmLei,
    aliquota_cbs,
    cbs_fixada_por_ato,
    ibs_por_ente,
)

DH_PADRAO = "2026-11-25T13:12:43-03:00"
#: Primeiro ano em que o IBS e a CBS somam no total da nota (Anexo I v1.02, linha 73).
ANO_DO_TOTAL_COM_TRIBUTOS = 2027
#: `tpAjusteBC` que tira da base do ISSQN e o que tira da base do IBS e da CBS (aba "AJUSTE_BC_REPERCUSSÃO").
SO_DO_IBS_CBS = "105"
DO_IBS_CBS = frozenset({"101", "102", "103", "104", SO_DO_IBS_CBS, "199"})


@dataclass(frozen=True, slots=True)
class EmitenteImpresso:
    """Quem emite, como o papel de treino o imprime: o que a DPS não leva e o pedido ou o cadastro disseram."""

    nome: str
    logradouro: str
    numero: str
    complemento: str | None
    bairro: str
    codigo_municipio: str
    uf: str
    cep: str
    fone: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class _Dps:
    """Leitura da DPS pelo caminho das tags, sem depender do prefixo do namespace."""

    inf: etree._Element | None

    def texto(self, caminho: str) -> str:
        if self.inf is None:
            return ""
        return (self.inf.findtext(_local(caminho)) or "").strip()

    def tem(self, caminho: str) -> bool:
        return self.inf is not None and self.inf.find(_local(caminho)) is not None

    def grupos(self, caminho: str) -> Iterable[etree._Element]:
        return () if self.inf is None else self.inf.iterfind(_local(caminho))

    def cents(self, caminho: str) -> int:
        return _inteiro(self.texto(caminho), 2)

    def ppm(self, caminho: str) -> int:
        return _inteiro(self.texto(caminho), 4)

    @property
    def competencia(self) -> date | None:
        try:
            return date.fromisoformat(self.texto("dCompet"))
        except ValueError:
            return None


def _local(caminho: str) -> str:
    return "/".join(f"{{*}}{parte}" for parte in caminho.split("/"))


def _inteiro(texto: str, casas: int) -> int:
    try:
        return int(Decimal(texto).scaleb(casas))
    except (InvalidOperation, ValueError, OverflowError):
        return 0


def _v(cents: int) -> str:
    return f"{Decimal(cents).scaleb(-2):.2f}"


def _p(ppm: int | Decimal) -> str:
    return _v(arredonda_par(Decimal(ppm) / 100))


def _tags(**campos: int | str | None) -> str:
    """`<nome>valor</nome>` dos campos informados, na ordem dada; inteiro é centavo."""
    return "".join(
        f"<{nome}>{_v(valor) if isinstance(valor, int) else escape(valor)}</{nome}>"
        for nome, valor in campos.items()
        if valor is not None
    )


@dataclass(frozen=True, slots=True)
class _Issqn:
    """`infNFSe/valores`, e o que dele entra na base do IBS e da CBS."""

    xml: str
    v_issqn: int
    v_liq: int


def _ajuste_por_documentos(dps: _Dps, *, do_ibs_cbs: bool) -> int:
    documentos = dps.grupos("valores/vAjusteBC/documentos/docAjusteBC")
    return sum(
        _inteiro(doc.findtext("{*}vAjusteAplic") or "", 2)
        for doc in documentos
        if (tipo := doc.findtext("{*}tpAjusteBC"))
        and (tipo in DO_IBS_CBS if do_ibs_cbs else tipo != SO_DO_IBS_CBS)
    )


def _issqn(dps: _Dps) -> _Issqn:
    """Linhas 43 a 50. Só com `vLiq`: MEI (E1302), ISSQN não tributável (E1303), regime especial (E1307) e exigibilidade
    suspensa (E1311)."""
    servico = dps.cents("valores/vServPrest/vServ")
    descontado = servico - dps.cents("valores/vDescCondIncond/vDescIncond")
    retido = sum(
        dps.cents(f"valores/trib/tribFed/{tag}") for tag in ("vRetCP", "vRetIRRF", "vRetCSLL")
    )
    campos: dict[str, int | str | None] = {}
    v_issqn = 0
    so_o_liquido = (
        dps.texto("prest/regTrib/opSimpNac") == "2"
        or dps.texto("prest/regTrib/regEspTrib") not in ("", "0")
        or dps.texto("valores/trib/tribMun/tribISSQN") != "1"
        or dps.tem("valores/trib/tribMun/exigSusp")
    )
    if not so_o_liquido:
        informado = dps.cents("valores/vAjusteBC/vAjusteBCISSQN")
        calculado = valor_da_conta(
            descontado, dps.ppm("valores/vAjusteBC/pAjusteBCISSQN")
        ) + _ajuste_por_documentos(dps, do_ibs_cbs=False)
        ajustado = descontado - informado - calculado
        beneficio = valor_da_conta(ajustado, dps.ppm("valores/trib/tribMun/BM/pRedBCBM"))
        base = ajustado - beneficio - dps.cents("valores/trib/tribMun/BM/vRedBCBM")
        aliquota = dps.ppm("valores/trib/tribMun/pAliq")
        tem_aliquota = dps.tem("valores/trib/tribMun/pAliq")
        v_issqn = valor_da_conta(base, aliquota)
        if dps.texto("valores/trib/tribMun/tpRetISSQN") in ("2", "3"):
            retido += v_issqn
        campos = {
            "vCalcAjusteBCISSQN": calculado or None,
            "vCalcBM": beneficio or None,
            "vBC": base,
            "pAliqAplic": _p(aliquota) if tem_aliquota else None,
            "vISSQN": v_issqn if tem_aliquota else None,
            "vTotalRet": retido,
        }
    v_liq = descontado - dps.cents("valores/vDescCondIncond/vDescCond") - retido
    return _Issqn(f"<valores>{_tags(**campos, vLiq=v_liq)}</valores>", v_issqn, v_liq)


def _aliquotas(competencia: date) -> tuple[int, int, int] | None:
    """IBS da UF, IBS do município e CBS da competência, em ppm; `None` sem alíquota fixada."""
    try:
        ibs = ibs_por_ente(competencia)
        cbs = cbs_fixada_por_ato(competencia) or aliquota_cbs(competencia)
    except AliquotaNaoFixadaEmLei:
        return None
    percentuais = (ibs["estadual"], ibs["municipal"], cbs.valor)
    uf, mun, fed = (int(p * MILHAO / 100) for p in percentuais)
    return uf, mun, fed


@dataclass(frozen=True, slots=True)
class _Parcela:
    """Uma das três parcelas (IBS da UF, IBS do município, CBS): linhas 59 a 71 e 79 a 90."""

    aliquota: int
    reducao: int
    base: int
    diferimento: int

    @property
    def efetiva(self) -> Decimal:
        return aliquota_efetiva(self.aliquota, reducao=self.reducao, redutor=0)

    @property
    def valor(self) -> int:
        return valor_da_conta(self.base, self.efetiva)

    @property
    def diferido(self) -> int | None:
        return valor_da_conta(self.valor, self.diferimento) if self.diferimento else None

    def percentuais(self, tag: str, sufixo: str) -> str:
        reducao = _p(self.reducao) if self.reducao else None
        return _tags(
            **{
                tag: _p(self.aliquota),
                f"pRedAliq{sufixo}": reducao,
                f"pAliqEfet{sufixo}": _p(self.efetiva),
            }
        )


def _ibscbs(dps: _Dps, issqn: _Issqn) -> str:
    """`infNFSe/IBSCBS`: vazio sem o grupo na DPS (E1515), sem tributação no CST (E1517) ou sem alíquota conhecida."""
    trib = "IBSCBS/valores/trib"
    codigo = dps.texto(f"{trib}/cClassTrib") or dps.texto(f"{trib}/gIBSCBS/cClassTrib")
    competencia = dps.competencia
    if not codigo or competencia is None:
        return ""
    aliquotas = _aliquotas(competencia)
    classe = tabelas.classificacao(codigo, competencia)
    situacao = tabelas.cst(codigo[:3], competencia)
    if aliquotas is None or classe is None or situacao is None or not situacao.exige_gibscbs:
        return ""
    if classe.trib_regular or dps.tem("IBSCBS/tpEnteGov"):
        return ""

    ajuste = _ajuste_por_documentos(dps, do_ibs_cbs=True)
    copropriedade = dps.ppm("IBSCBS/imovel/gLocacao/pCopropriedade")
    dos_imoveis = sum(
        _inteiro(no.text or "", 2)
        for no in dps.grupos("IBSCBS/imovel/gUnidImob/gAjusteBCLocImoveis/vAjusteBCLocImoveis")
    )
    locacao = valor_da_conta(dos_imoveis, copropriedade)
    base = (
        dps.cents("valores/vServPrest/vServ")
        - dps.cents("valores/vDescCondIncond/vDescIncond")
        - ajuste
        - locacao
        - issqn.v_issqn
        + dps.cents("valores/vAjusteBC/vAjusteBCIBSCBSComExt")
    )
    com_tributos = competencia.year >= ANO_DO_TOTAL_COM_TRIBUTOS
    if not com_tributos:
        piscofins = "valores/trib/tribFed/piscofins"
        base -= dps.cents(f"{piscofins}/vPis") + dps.cents(f"{piscofins}/vCofins")

    uf, mun, cbs = (
        _Parcela(aliquota, reducao, base, dps.ppm(f"{trib}/gIBSCBS/gDif/{diferimento}"))
        for aliquota, reducao, diferimento in zip(
            aliquotas,
            (classe.pred_ibs_ppm, classe.pred_ibs_ppm, classe.pred_cbs_ppm),
            ("pDifUF", "pDifMun", "pDifCBS"),
            strict=True,
        )
    )
    v_ibs = uf.valor + mun.valor
    total = issqn.v_liq + (cbs.valor + v_ibs if com_tributos else 0)
    return (
        "<IBSCBS><valores>"
        + _tags(
            vBC=base, vCalcAjusteBCLocImoveis=locacao or None, vCalcAjusteBCIBSCBS=ajuste or None
        )
        + f"<uf>{uf.percentuais('pIBSUF', 'UF')}</uf><mun>{mun.percentuais('pIBSMun', 'Mun')}</mun>"
        f"<fed>{cbs.percentuais('pCBS', 'CBS')}</fed></valores>"
        f"<totCIBS>{_tags(vTotNF=total)}<gIBS>{_tags(vIBSTot=v_ibs)}"
        f"<gIBSUFTot>{_tags(vDifUF=uf.diferido, vIBSUF=uf.valor)}</gIBSUFTot>"
        f"<gIBSMunTot>{_tags(vDifMun=mun.diferido, vIBSMun=mun.valor)}</gIBSMunTot></gIBS>"
        f"<gCBS>{_tags(vDifCBS=cbs.diferido, vCBS=cbs.valor)}</gCBS></totCIBS></IBSCBS>"
    )


def _emit(
    dps: _Dps, quem: str, tag: str, codigo: str, uf: str, papel: EmitenteImpresso | None
) -> str:
    documento = _tags(**{tag: dps.texto(f"{quem}/{tag}")})
    if papel is None:
        return (
            f"<emit>{documento}"
            f"<xNome>{escape(dps.texto(f'{quem}/xNome') or 'Emitente simulado')}</xNome>"
            "<enderNac><xLgr>Endereço simulado</xLgr><nro>S/N</nro><xBairro>Simulado</xBairro>"
            f"{_tags(cMun=codigo, UF=uf)}<CEP>00000000</CEP></enderNac></emit>"
        )
    endereco = _tags(
        xLgr=papel.logradouro,
        nro=papel.numero,
        xCpl=papel.complemento,
        xBairro=papel.bairro,
        cMun=papel.codigo_municipio,
        UF=papel.uf,
        CEP=papel.cep,
    )
    return (
        f"<emit>{documento}{_tags(xNome=papel.nome)}<enderNac>{endereco}</enderNac>"
        f"{_tags(fone=papel.fone, email=papel.email)}</emit>"
    )


def nfse_da_dps(
    dps_assinada: bytes,
    chave: str,
    versao: VersaoLeiaute,
    representacao: tuple[str, str] | None = None,
    emitente_do_papel: EmitenteImpresso | None = None,
) -> bytes:
    """O `NFSe` do XSD da versão em volta da DPS, com a assinatura dela no lugar da do Sistema Nacional.

    A DPS não leva o nome nem o endereço de quem emite (E0121 e E0128): o cadastro da SEFIN os tem, e aqui saem marcados
    como simulados. Com `emitente_do_papel` (o papel de treino) nada é marcado nem inventado: o emitente é o informado, e o
    que não se sabe (a descrição nacional do código de tributação, que só a SEFIN tem) fica de fora. DPS ilegível vira a
    nota sem valores: o dublê não recusa.
    """
    try:
        raiz = ler_xml_externo(dps_assinada)
    except (etree.XMLSyntaxError, XmlComDtd):
        raiz = None
    dps = _Dps(None if raiz is None else raiz.find("{*}infDPS"))
    issqn = _issqn(dps)
    codigo = dps.texto("cLocEmi")
    nome, uf = municipio(codigo) or ("" if emitente_do_papel else "Município simulado", "")
    prestacao = municipio(dps.texto("serv/locPrest/cLocPrestacao")) or (nome, uf)
    quem = GRUPO_DO_EMITENTE.get(dps.texto("tpEmit"), "prest")
    tag = "CPF" if dps.texto(f"{quem}/CPF") else "CNPJ"
    numero = dps.texto("nDPS") or "1"
    emitente = _emit(dps, quem, tag, codigo, uf, emitente_do_papel)
    representante = ""
    if representacao is not None:
        indicador, documento = representacao
        do_representante = "CNPJ" if len(documento) == 14 else "CPF"
        representante = (
            f"<emitRepres>{_tags(**{'indRepresentacao': indicador, do_representante: documento})}"
            "</emitRepres>"
        )
    corpo = "" if raiz is None else etree.tostring(raiz, encoding="unicode")
    assinatura = (
        "" if raiz is None else "".join(_sem_cauda(no) for no in raiz.iterfind("{*}Signature"))
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><NFSe xmlns="{NS_NFSE}" versao="{versao.value}">'
        f'<infNFSe Id="NFS{chave}">'
        + _tags(
            xLocEmi=nome,
            xLocPrestacao=prestacao[0],
            nNFSe=numero,
            xTribNac=None
            if emitente_do_papel
            else f"Código de tributação nacional {dps.texto('serv/cServ/cTribNac')}",
            verAplic="duble",
            ambGer="2",
            tpEmis="1",
            procEmi="1",
            cStat="100",
            dhProc=dps.texto("dhEmi") or DH_PADRAO,
            nDFSe="1",
        )
        + f"{emitente}{representante}{issqn.xml}{_ibscbs(dps, issqn)}{corpo}</infNFSe>{assinatura}</NFSe>"
    ).encode()


def _sem_cauda(no: etree._Element) -> str:
    return etree.tostring(no, encoding="unicode", with_tail=False)


def ano_mes_da_dps(dps_assinada: bytes) -> str:
    """AAMM da emissão, a parte da chave que vem da data."""
    achado = re.search(rb"<(?:\w+:)?dhEmi>\d{2}(\d{2})-(\d{2})-", dps_assinada)
    return (achado[1] + achado[2]).decode() if achado else "2612"


def chave_simulada(id_dps: str | None, versao: VersaoLeiaute, ano_mes: str = "2612") -> str:
    """Chave na composição da linha 5 (E1263), com as partes do `Id` da DPS e o código tirado do hash dele.

    `Id` = `DPS` + cMun (7) + tpInsc (1) + inscrição (14) + série (5) + nDPS (15). O 1.02 leva a série e 4 posições
    alfanuméricas; no 1.01 as duas somam 9 dígitos de código. O dígito verificador também sai do hash: o Anexo I diz
    "módulo 11" sem publicar os pesos. Sem `Id` legível, ou quando o `TSChaveNFSe` do 1.01 não admite as letras do CNPJ
    alfanumérico na posição em que caem, sobram só os dígitos do hash.
    """
    digest = hashlib.sha256((id_dps or "sem-id").encode()).hexdigest()
    digitos = "".join(c for c in digest if c.isascii() and c.isdigit()).ljust(50, "0")
    if not id_dps or len(id_dps) != 45:
        return f"{digitos[:8]}2{digitos[9:50]}"
    inicio = f"{id_dps[3:10]}2{id_dps[10]}"
    serie, numero = id_dps[25:30], id_dps[30:45]
    codigo = f"{serie}{digest[:4].upper()}" if versao is VersaoLeiaute.V1_02 else digitos[:9]
    chave = f"{inicio}{id_dps[11:25]}{numero[-13:]}{ano_mes}{codigo}{digitos[9]}"
    return chave if perfil(versao).chave_valida(chave) else f"{inicio}{digitos[9:50]}"


__all__ = ["EmitenteImpresso", "ano_mes_da_dps", "chave_simulada", "nfse_da_dps"]
