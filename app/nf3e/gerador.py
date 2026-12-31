"""Monta, confere, assina e valida a NF3e 1.00 a partir do pedido (`app.nf3e.pedido.NF3eIn`).

Ordem, e por que ela importa:

1. **confere** o pedido contra as regras do MOC que não dependem da autoridade, juntando todas as divergências
   antes de recusar (o cliente corrige tudo de uma vez), cada uma com o código da ONB-013:
   - `REGRA_LEIAUTE`: finalidade 3 descontinuada (NT 2026.004 §7, 370), `gSub` com a finalidade (G49 411,
     G51 412), `vProd` = `vItem` x `qFaturada` com tolerância de R$ 0,10 (Anexo I, G110, 435), alíquota que o
     leiaute não representa com as casas do tipo, soma negativa (G123 a G147) e item de ajuste (NT 2027.001, 1093);
   - `TRIBUTO_INCONSISTENTE`: valor = arredonda_par(base x alíquota) (ONB-013 item 3; Anexo I G118 a G120);
   - `TOTAL_DIVERGENTE`: `vNF` = soma de `vProd` dos itens (G157: sem retenções, `vNF = vProd`);
2. **monta** na ordem do XSD; os totais são somas dos itens com sinal (G124 a G156; dedução e devolução subtraem), não
   cálculo de tributo;
3. **assina** `infNF3e` (Visão Geral §3.2: RSA-SHA1, C14N, `Reference` = `#NF3e<chave>`), pelo assinador da NF-e;
4. **valida** no XSD oficial — fora do leiaute é `ErroNF3e`, e nada é gravado nem transmitido.

**Contingência off-line** (`tpEmis` 2, Visão Geral §11 e §11.1): `tpEmis` 2 na chave e no `ide`, `dhCont`/`xJust`
obrigatórios (Anexo I, G05, 416), `dhCont` não posterior ao `dhEmi` (G06, 417), só NF3e normal (G08, 419) e o QR
Code com `sign`, a assinatura RSA-SHA1 da chave pelo certificado que assina a NF3e (§9.2; G167, 469). O resto é
igual à emissão normal; a transmissão vem depois, por `/v1/contingencia` (`app.contingencia`).

A chave segue a Visão Geral §7.3 com a regra do CNPJ alfanumérico (NT Conjunta 2025.001 §5: cada caractere
vale o código ASCII menos 48 no módulo 11). O QR Code (§9.2) usa o endereço publicado na página Serviços do
Portal NF3e para a UF do emitente; UF sem endereço publicado recusa (ver `QRCODE`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.contingencia.assinatura import assinar_chave
from app.contrato_v2.pedido import _Coletor
from app.contrato_v2.tipos import arredonda_par
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import em_brasilia
from app.db.models.enums import AmbienteFiscal
from app.dfe_servicos import totais as nucleo
from app.dfe_servicos.ibscbs import TotaisIbsCbs
from app.nf3e import MODELO, NS, VERSAO, ErroNF3e, validar
from app.nf3e.pedido import IcmsNF3eIn, ItemNF3eIn, NF3eIn
from app.nfe.assinatura import assinar_nfe
from app.tax import cfop as tabela_cfop
from app.versao import APP_VERSION
from notasbr.cadastros import CnpjAlfanumericoNaoAceito, exigir_cnpj_alfa_vigente
from notasbr.chave import calcular_dv, codigo_uf

#: Fonte de cada endereço de QR Code: página Serviços do Portal NF3e (`sources/oficiais/nf3e-2026-12-13/
#: nf3e-servicos.html`). Por UF e `tpAmb`. MS publica a URL do WSDL no lugar do QR Code e PR não publica:
#: as duas ficam de fora, como as UFs que a página não liga a nenhum autorizador.
QRCODE: dict[tuple[str, str], str] = {
    ("MG", "1"): "https://portalsped.fazenda.mg.gov.br/portalnf3e/sistema/qrcode.xhtml",
    ("MG", "2"): "https://portalsped.fazenda.mg.gov.br/portalnf3e/sistema/qrcode.xhtml",
    ("MT", "1"): "https://www.sefaz.mt.gov.br/nf3e/QRCode",
    ("MT", "2"): "https://homologacao.sefaz.mt.gov.br/nf3e/QRCode",
    ("RS", "1"): "https://dfe-portal.svrs.rs.gov.br/nf3e/qrCode",
    ("RS", "2"): "https://dfe-portal.svrs.rs.gov.br/nf3e/qrCode",
    ("SC", "1"): "https://sat.sef.sc.gov.br/nf3e/consulta",
    ("SC", "2"): "https://sathomologa.sef.sc.gov.br/nf3e/consulta",
}

#: Tolerância de G110 (Anexo I, 435): "Considerar uma tolerância de R$ 0,10 para mais ou para menos".
TOLERANCIA_VPROD = Decimal("0.10")
_MOC = "MOC NF3e 1.00a, Anexo I"
#: CFOP aceitos na NF3e: MOC NF3e 1.00a, Visão Geral, item 7.8 (rejeição 433). O 5250 é de grupo na tabela de CFOP.
CFOP_NF3E = frozenset({"5250", "5251", "5252", "5253", "5254", "5255", "5256", "5257", "5258"})


@dataclass(frozen=True, slots=True)
class Identidade:
    """Quem numera é o serviço: número reservado, série, ambiente e o código numérico da chave."""

    numero: int
    tp_amb: str
    c_nf: str
    #: Visão Geral §7.4/§7.6: "0 = Padrão" para autorizador de um site só.
    n_site_autoriz: str = "0"
    #: `tpEmis`: 1 normal, 2 contingência off-line (Visão Geral §11.1); entra na chave.
    tp_emis: str = "1"
    #: `dhCont`/`xJust` da contingência (Anexo I, G04 e G05): só com `tp_emis` 2.
    dh_cont: datetime | None = None
    x_just: str | None = None


@dataclass(frozen=True, slots=True)
class NF3eGerada:
    chave: str
    xml: bytes


def chave_de(pedido: NF3eIn, identidade: Identidade) -> str:
    """cUF + AAMM + CNPJ + modelo + série + número + tpEmis + nSiteAutoriz + cNF + DV (44 posições)."""
    base = (
        codigo_uf(pedido.emit.enderEmit.UF)
        + pedido.dhEmi.strftime("%y%m")
        + pedido.emit.CNPJ
        + str(MODELO)
        + f"{pedido.serie:03d}"
        + f"{identidade.numero:09d}"
        + identidade.tp_emis
        + identidade.n_site_autoriz
        + identidade.c_nf
    )
    return base + calcular_dv(base)


# ----------------------------------------------------------------------------------- unidades


def _reais(centavos: int) -> str:
    return f"{Decimal(centavos) / 100:.2f}"


def _percentual(ppm: int, *, minimo: int, maximo: int) -> str | None:
    """ppm → percentual com `minimo` a `maximo` casas; `None` se o tipo do leiaute não representa o valor."""
    valor = Decimal(ppm) / 10_000
    texto = f"{valor:.{maximo}f}"
    if Decimal(texto) != valor:
        return None
    inteiro, fracao = texto.split(".")
    return f"{inteiro}.{fracao.rstrip('0').ljust(minimo, '0')}"


def _decimal(texto: str, *, minimo: int) -> str:
    """Texto decimal do pedido com pelo menos `minimo` casas (os tipos `TDec_13xx_13yy` exigem as casas)."""
    inteiro, _, fracao = texto.partition(".")
    return f"{int(inteiro)}.{fracao.ljust(minimo, '0')}"


# ----------------------------------------------------------------------------------- totais

#: Regra do Anexo I (pp. 21 a 23) que recusa a soma negativa de cada total.
NEGATIVOS = {
    "ICMSTot.vBC": f"{_MOC}, G123 (489)",
    "ICMSTot.vICMS": f"{_MOC}, G125 (504)",
    "ICMSTot.vICMSDeson": f"{_MOC}, G129 (490)",
    "ICMSTot.vFCP": f"{_MOC}, G135 (493)",
    "vPIS": f"{_MOC}, G139 (495)",
    "vCOFINS": f"{_MOC}, G141 (496)",
    "vProd": f"{_MOC}, G143 (497)",
    "vCOFINSEfet": f"{_MOC}, G145 (498)",
    "vPISEfet": f"{_MOC}, G147 (499)",
}


@dataclass(frozen=True, slots=True)
class Totais:
    """Grupo `total` em centavos: cada campo é a soma dos itens com sinal (Anexo I, observação geral do grupo, p. 24)."""

    vProd: int
    vBC: int
    vICMS: int
    vICMSDeson: int
    vFCP: int
    vCOFINS: int
    vCOFINSEfet: int
    vPIS: int
    vPISEfet: int
    ibscbs: TotaisIbsCbs | None

    def pares(self) -> list[tuple[str, int | None, int]]:
        """(tag, informado, calculado); o pedido da NF3e só informa o `vNF`."""
        pares = [
            ("vProd", self.vProd),
            ("ICMSTot.vBC", self.vBC),
            ("ICMSTot.vICMS", self.vICMS),
            ("ICMSTot.vICMSDeson", self.vICMSDeson),
            ("ICMSTot.vFCP", self.vFCP),
            ("vCOFINS", self.vCOFINS),
            ("vCOFINSEfet", self.vCOFINSEfet),
            ("vPIS", self.vPIS),
            ("vPISEfet", self.vPISEfet),
        ]
        if self.ibscbs is not None:
            pares += [
                ("IBSCBSTot.vBCIBSCBS", self.ibscbs.vBC),
                ("IBSCBSTot.gIBS.gIBSUF.vIBSUF", self.ibscbs.vIBSUF),
                ("IBSCBSTot.gIBS.gIBSMun.vIBSMun", self.ibscbs.vIBSMun),
                ("IBSCBSTot.gCBS.vCBS", self.ibscbs.vCBS),
            ]
        return [(tag, None, valor) for tag, valor in pares]


def _por_tag(erros: _Coletor) -> Callable[..., None]:
    """`add` para o núcleo comum, que dá o lugar em `campo` com pontos; o detalhe da NF3e é a `tag` com barras."""

    def add(codigo: CodigoErro, *, campo: str, **detalhe: object) -> None:
        erros.add(codigo, tag=campo.replace(".", "/"), **detalhe)

    return add


def _regime(pedido: NF3eIn, identidade: Identidade) -> nucleo.Regime:
    return nucleo.Regime(
        em_brasilia(pedido.dhEmi).date(),
        homologacao=ambiente_fiscal(identidade.tp_amb) is AmbienteFiscal.HOMOLOGACAO,
    )


def calcular_totais(pedido: NF3eIn, regime: nucleo.Regime) -> Totais:
    def somar(valor: Callable[[ItemNF3eIn], int | None]) -> int:
        return regime.fechar(sum(nucleo.sinal(i) * (valor(i) or 0) for i in pedido.itens))

    grupos = [
        (nucleo.sinal(i), i.IBSCBS.gIBSCBS) for i in pedido.itens if i.IBSCBS and i.IBSCBS.gIBSCBS
    ]
    ibscbs = TotaisIbsCbs(
        vBC=sum(s * g.vBC_cents for s, g in grupos),
        vIBSUF=sum(s * g.vIBSUF_cents for s, g in grupos),
        vIBSMun=sum(s * g.vIBSMun_cents for s, g in grupos),
        vCBS=sum(s * g.vCBS_cents for s, g in grupos),
    )
    return Totais(
        vProd=somar(lambda i: i.vProd_cents),
        vBC=somar(lambda i: i.ICMS.vBC_cents if i.ICMS else None),
        vICMS=somar(lambda i: i.ICMS.vICMS_cents if i.ICMS else None),
        vICMSDeson=somar(lambda i: i.ICMS.vICMSDeson_cents if i.ICMS else None),
        vFCP=somar(lambda i: i.ICMS.vFCP_cents if i.ICMS else None),
        vCOFINS=somar(lambda i: i.COFINS.vCOFINS_cents if i.COFINS else None),
        vCOFINSEfet=somar(lambda i: i.COFINSEfet.vCOFINSEfet_cents if i.COFINSEfet else None),
        vPIS=somar(lambda i: i.PIS.vPIS_cents if i.PIS else None),
        vPISEfet=somar(lambda i: i.PISEfet.vPISEfet_cents if i.PISEfet else None),
        ibscbs=regime.fechar_ibscbs(ibscbs) if grupos else None,
    )


# ----------------------------------------------------------------------------------- conferência


def _conta(
    erros: _Coletor,
    n: int,
    tag: str,
    base: int | None,
    ppm: int | None,
    valor: int | None,
    regra: str,
) -> None:
    """`valor == arredonda_par(base x ppm / 1 000 000)` quando o grupo traz os três."""
    if base is None or ppm is None or valor is None:
        return
    esperado = arredonda_par(Decimal(base) * ppm / 1_000_000)
    if esperado != valor:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=n,
            tag=tag,
            esperado=esperado,
            recebido=valor,
            regra=f"nbr5891-half-even-v1 ({regra})",
        )


def _conferir_cfop(n: int, item: ItemNF3eIn, dia: date, erros: _Coletor) -> None:
    if item.CFOP is None:
        return
    motivo = tabela_cfop.recusa(item.CFOP, dia, relacao=CFOP_NF3E)
    if motivo is not None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="prod/CFOP",
            regra=f"{_MOC} (433), e Visão Geral, item 7.8: CFOP {motivo}",
            esperado=sorted(CFOP_NF3E),
            recebido=item.CFOP,
        )


def _conferir_item(n: int, item: ItemNF3eIn, erros: _Coletor) -> None:
    if item.indSemCST and item.CFOP is not None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="prod/CFOP",
            regra="XSD oficial da NF3e 1.00 (indSemCST): o item sem CST não pode ter CFOP",
            recebido=item.CFOP,
        )
    esperado = Decimal(item.qFaturada_dec) * Decimal(item.vItem_dec)
    informado = Decimal(item.vProd_cents) / 100
    if abs(esperado - informado) > TOLERANCIA_VPROD:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="prod/vProd",
            regra=f"{_MOC}, G110 (435): vProd = vItem x qFaturada, tolerância de R$ 0,10",
            esperado=str(esperado),
            recebido=str(informado),
        )
    if item.ICMS:
        icms = item.ICMS
        _conta(
            erros,
            n,
            "ICMS/vICMS",
            icms.vBC_cents,
            icms.pICMS_ppm,
            icms.vICMS_cents,
            f"{_MOC}, G118 (444)",
        )
        _conta(erros, n, "ICMS/vFCP", icms.vBC_cents, icms.pFCP_ppm, icms.vFCP_cents, "ONB-013")
    if item.PIS:
        _conta(
            erros,
            n,
            "PIS/vPIS",
            item.PIS.vBC_cents,
            item.PIS.pPIS_ppm,
            item.PIS.vPIS_cents,
            "ONB-013",
        )
    if item.COFINS:
        cofins = item.COFINS
        _conta(
            erros,
            n,
            "COFINS/vCOFINS",
            cofins.vBC_cents,
            cofins.pCOFINS_ppm,
            cofins.vCOFINS_cents,
            "ONB-013",
        )
    if item.PISEfet:
        efet = item.PISEfet
        _conta(
            erros,
            n,
            "PISEfet/vPISEfet",
            efet.vBCPISEfet_cents,
            efet.pPISEfet_ppm,
            efet.vPISEfet_cents,
            f"{_MOC}, G119 (676)",
        )
    if item.COFINSEfet:
        efet_c = item.COFINSEfet
        _conta(
            erros,
            n,
            "COFINSEfet/vCOFINSEfet",
            efet_c.vBCCOFINSEfet_cents,
            efet_c.pCOFINSEfet_ppm,
            efet_c.vCOFINSEfet_cents,
            f"{_MOC}, G120 (679)",
        )
    if item.IBSCBS and item.IBSCBS.gIBSCBS:
        g = item.IBSCBS.gIBSCBS
        for tag, ppm, valor in (
            ("gIBSUF/vIBSUF", g.pIBSUF_ppm, g.vIBSUF_cents),
            ("gIBSMun/vIBSMun", g.pIBSMun_ppm, g.vIBSMun_cents),
            ("gCBS/vCBS", g.pCBS_ppm, g.vCBS_cents),
        ):
            _conta(erros, n, f"IBSCBS/{tag}", g.vBC_cents, ppm, valor, "ONB-013")


def _conferir_vigencia_do_cnpj(pedido: NF3eIn, identidade: Identidade) -> None:
    """CNPJ com letra só a partir da implantação no ambiente (NT Conjunta 2025.001, cronograma; a nota cita a NF3e)."""
    for cnpj in (pedido.emit.CNPJ, pedido.dest.CNPJ):
        try:
            exigir_cnpj_alfa_vigente(
                cnpj, ambiente=identidade.tp_amb, quando=pedido.dhEmi.date(), documento="NF3e"
            )
        except CnpjAlfanumericoNaoAceito as exc:
            raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc


def conferir(pedido: NF3eIn, identidade: Identidade) -> None:
    """Todas as regras conferíveis sem a autoridade; recusa com todas as divergências de um código."""
    _conferir_vigencia_do_cnpj(pedido, identidade)
    erros = _Coletor()
    _conferir_contingencia(pedido, identidade, erros)
    if pedido.finNF3e == "3":
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="ide/finNF3e",
            regra="NT 2026.004 v1.02 §7 (370): NF3e Normal com Ajustes descontinuada",
            recebido="3",
        )
    if pedido.finNF3e == "2" and pedido.gSub is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="gSub",
            regra=f"{_MOC}, G49 (411): gSub deve ser informado na NF3e de substituição",
        )
    if pedido.finNF3e != "2" and pedido.gSub is not None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="gSub",
            regra=f"{_MOC}, G51 (412): gSub não deve ser informado na NF3e normal",
        )
    for n, item in enumerate(pedido.itens, start=1):
        _conferir_cfop(n, item, em_brasilia(pedido.dhEmi).date(), erros)
        _conferir_item(n, item, erros)
    regime = _regime(pedido, identidade)
    totais = calcular_totais(pedido, regime)
    nucleo.conferir_negativos(_por_tag(erros), totais.pares(), NEGATIVOS)
    nucleo.conferir_ajuste(
        _por_tag(erros),
        [nucleo.ItemDaFatura(n, item, item) for n, item in enumerate(pedido.itens, start=1)],
        por_fora=regime.por_fora(totais.ibscbs),
        regra="NT NF3e 2027.001 v1.00 §5.3.1, p. 9 (rejeição 1093)",
    )
    soma = totais.vProd
    if soma != pedido.vNF_cents:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE,
            tag="total/vNF",
            regra=f"{_MOC}, G157 (460): vNF = vProd - retenções (sem retenções no pedido)",
            esperado=soma,
            recebido=pedido.vNF_cents,
            diferenca=pedido.vNF_cents - soma,
        )
    erros.levantar()


def _conferir_contingencia(pedido: NF3eIn, identidade: Identidade, erros: _Coletor) -> None:
    """Anexo I, G04 a G08: `dhCont`/`xJust` só e sempre no off-line, antes da emissão, só para NF3e normal."""
    contingencia = identidade.tp_emis == "2"
    informada = identidade.dh_cont is not None or identidade.x_just is not None
    if contingencia and (identidade.dh_cont is None or not identidade.x_just):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="ide/dhCont",
            regra=f"{_MOC}, G05 (416): dhCont e xJust devem ser informados na contingência off-line",
        )
    if not contingencia and informada:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="ide/dhCont",
            regra=f"{_MOC}, G04 (415): dhCont e xJust não são informados na emissão normal",
        )
    if identidade.dh_cont is not None and identidade.dh_cont > pedido.dhEmi:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="ide/dhCont",
            regra=f"{_MOC}, G06 (417): a entrada em contingência não pode ser posterior à emissão",
            recebido=identidade.dh_cont.isoformat(timespec="seconds"),
        )
    if contingencia and pedido.finNF3e != "1":
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="ide/finNF3e",
            regra=f"{_MOC}, G08 (419): emissão off-line só para NF3e normal (finNF3e 1)",
            recebido=pedido.finNF3e,
        )


# ----------------------------------------------------------------------------------- montagem


def _el(pai: etree._Element, tag: str, texto: str | None = None) -> etree._Element:
    filho = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        filho.text = texto
    return filho


def _campos(pai: etree._Element, *pares: tuple[str, str | None]) -> None:
    """Acrescenta as tags na ordem dada, pulando as ausentes (campo vazio é omitido, MOC §3.2)."""
    for tag, valor in pares:
        if valor is not None:
            _el(pai, tag, valor)


def _pct(ppm: int | None, tag: str, *, minimo: int = 2, maximo: int = 4) -> str | None:
    if ppm is None:
        return None
    texto = _percentual(ppm, minimo=minimo, maximo=maximo)
    if texto is None:
        raise ErroNF3e(
            f"{tag}: {ppm} ppm não cabe nas {maximo} casas decimais do tipo do leiaute",
            regra=f"XSD oficial da NF3e 1.00 ({tag})",
        )
    return texto


def _cents(valor: int | None) -> str | None:
    return None if valor is None else _reais(valor)


def _endereco(pai: etree._Element, tag: str, dados: Any) -> None:
    ender = _el(pai, tag)
    _campos(
        ender,
        ("xLgr", dados.xLgr),
        ("nro", dados.nro),
        ("xBairro", dados.xBairro),
        ("cMun", dados.cMun),
        ("xMun", dados.xMun),
        ("CEP", dados.CEP),
        ("UF", dados.UF),
    )


def _icms(imposto: etree._Element, icms: IcmsNF3eIn) -> None:
    grupo = {"00": "ICMS00", "40": "ICMS40", "41": "ICMS40", "90": "ICMS90"}[icms.CST]
    g = _el(imposto, grupo)
    _el(g, "CST", icms.CST)
    if grupo != "ICMS40":
        _campos(
            g,
            ("vBC", _cents(icms.vBC_cents)),
            ("pICMS", _pct(icms.pICMS_ppm, "pICMS", maximo=2)),
            ("vICMS", _cents(icms.vICMS_cents)),
        )
    if grupo != "ICMS00":
        _campos(g, ("vICMSDeson", _cents(icms.vICMSDeson_cents)), ("cBenef", icms.cBenef))
    if grupo != "ICMS40":
        _campos(g, ("pFCP", _pct(icms.pFCP_ppm, "pFCP")), ("vFCP", _cents(icms.vFCP_cents)))


def _imposto(det_item: etree._Element, item: ItemNF3eIn) -> None:
    imposto = _el(det_item, "imposto")
    if item.ICMS:
        _icms(imposto, item.ICMS)
    else:
        _el(imposto, "indSemCST", item.indSemCST)
    if item.PIS:
        pis = _el(imposto, "PIS")
        _campos(
            pis,
            ("CST", item.PIS.CST),
            ("vBC", _reais(item.PIS.vBC_cents)),
            ("pPIS", _pct(item.PIS.pPIS_ppm, "pPIS")),
            ("vPIS", _reais(item.PIS.vPIS_cents)),
        )
    if item.PISEfet:
        efet = _el(imposto, "PISEfet")
        _campos(
            efet,
            ("vBCPISEfet", _reais(item.PISEfet.vBCPISEfet_cents)),
            ("pPISEfet", _pct(item.PISEfet.pPISEfet_ppm, "pPISEfet")),
            ("vPISEfet", _reais(item.PISEfet.vPISEfet_cents)),
        )
    if item.COFINS:
        cofins = _el(imposto, "COFINS")
        _campos(
            cofins,
            ("CST", item.COFINS.CST),
            ("vBC", _reais(item.COFINS.vBC_cents)),
            ("pCOFINS", _pct(item.COFINS.pCOFINS_ppm, "pCOFINS")),
            ("vCOFINS", _reais(item.COFINS.vCOFINS_cents)),
        )
    if item.COFINSEfet:
        efet_c = _el(imposto, "COFINSEfet")
        _campos(
            efet_c,
            ("vBCCOFINSEfet", _reais(item.COFINSEfet.vBCCOFINSEfet_cents)),
            ("pCOFINSEfet", _pct(item.COFINSEfet.pCOFINSEfet_ppm, "pCOFINSEfet")),
            ("vCOFINSEfet", _reais(item.COFINSEfet.vCOFINSEfet_cents)),
        )
    if item.IBSCBS:
        ibscbs = _el(imposto, "IBSCBS")
        _campos(ibscbs, ("CST", item.IBSCBS.CST), ("cClassTrib", item.IBSCBS.cClassTrib))
        valores = item.IBSCBS.gIBSCBS
        if valores:
            g = _el(ibscbs, "gIBSCBS")
            _el(g, "vBC", _reais(valores.vBC_cents))
            uf = _el(g, "gIBSUF")
            _campos(
                uf,
                ("pIBSUF", _pct(valores.pIBSUF_ppm, "pIBSUF")),
                ("vIBSUF", _reais(valores.vIBSUF_cents)),
            )
            mun = _el(g, "gIBSMun")
            _campos(
                mun,
                ("pIBSMun", _pct(valores.pIBSMun_ppm, "pIBSMun")),
                ("vIBSMun", _reais(valores.vIBSMun_cents)),
            )
            _el(g, "vIBS", _reais(valores.vIBSUF_cents + valores.vIBSMun_cents))
            cbs = _el(g, "gCBS")
            _campos(
                cbs, ("pCBS", _pct(valores.pCBS_ppm, "pCBS")), ("vCBS", _reais(valores.vCBS_cents))
            )


def _total(inf: etree._Element, pedido: NF3eIn, regime: nucleo.Regime) -> None:
    t = calcular_totais(pedido, regime)
    total = _el(inf, "total")
    _el(total, "vProd", _reais(t.vProd))
    icms_tot = _el(total, "ICMSTot")
    _campos(
        icms_tot,
        ("vBC", _reais(t.vBC)),
        ("vICMS", _reais(t.vICMS)),
        ("vICMSDeson", _reais(t.vICMSDeson)),
        ("vFCP", _reais(t.vFCP)),
        ("vBCST", "0.00"),
        ("vST", "0.00"),
        ("vFCPST", "0.00"),
    )
    ret = _el(total, "vRetTribTot")
    _campos(
        ret, ("vRetPIS", "0.00"), ("vRetCofins", "0.00"), ("vRetCSLL", "0.00"), ("vIRRF", "0.00")
    )
    _campos(
        total,
        ("vCOFINS", _reais(t.vCOFINS)),
        ("vCOFINSEfet", _reais(t.vCOFINSEfet)),
        ("vPIS", _reais(t.vPIS)),
        ("vPISEfet", _reais(t.vPISEfet)),
        ("vNF", _reais(pedido.vNF_cents)),
    )
    if t.ibscbs is not None:
        tot = _el(total, "IBSCBSTot")
        _el(tot, "vBCIBSCBS", _reais(t.ibscbs.vBC))
        g_ibs = _el(tot, "gIBS")
        for tag, campo, valor in (
            ("gIBSUF", "vIBSUF", t.ibscbs.vIBSUF),
            ("gIBSMun", "vIBSMun", t.ibscbs.vIBSMun),
        ):
            esfera = _el(g_ibs, tag)
            _campos(esfera, ("vDif", "0.00"), ("vDevTrib", "0.00"), (campo, _reais(valor)))
        _el(g_ibs, "vIBS", _reais(t.ibscbs.vIBS))
        g_cbs = _el(tot, "gCBS")
        _campos(g_cbs, ("vDif", "0.00"), ("vDevTrib", "0.00"), ("vCBS", _reais(t.ibscbs.vCBS)))
    _el(total, "vTotDFe", _reais(regime.v_tot_dfe(pedido.vNF_cents, t.ibscbs, pedido.itens)))


def montar(pedido: NF3eIn, identidade: Identidade, chave: str, *, sign: str | None = None) -> bytes:
    """`NF3e` sem assinatura, na ordem do `TNF3e`. Recusa UF sem endereço de QR Code publicado.

    `sign` (contingência off-line) vai como último parâmetro do QR Code (Visão Geral §9.2, "3ª parte").
    """
    uf = pedido.emit.enderEmit.UF
    url_qrcode = QRCODE.get((uf, identidade.tp_amb))
    if url_qrcode is None:
        raise ErroNF3e(
            f"UF {uf} sem endereço de QR Code publicado no Portal NF3e (página Serviços)",
            regra="MOC NF3e 1.00a, Visão Geral §9.2 e página Serviços do Portal NF3e",
        )
    raiz = etree.Element(f"{{{NS}}}NF3e", nsmap={None: NS})
    inf = _el(raiz, "infNF3e")
    inf.set("versao", VERSAO)
    inf.set("Id", f"NF3e{chave}")

    ide = _el(inf, "ide")
    _campos(
        ide,
        ("cUF", chave[:2]),
        ("tpAmb", identidade.tp_amb),
        ("mod", str(MODELO)),
        ("serie", str(pedido.serie)),
        ("nNF", str(identidade.numero)),
        ("cNF", identidade.c_nf),
        ("cDV", chave[-1]),
        ("dhEmi", pedido.dhEmi.isoformat(timespec="seconds")),
        ("tpEmis", identidade.tp_emis),
        ("nSiteAutoriz", identidade.n_site_autoriz),
        ("cMunFG", pedido.cMunFG),
        ("finNF3e", pedido.finNF3e),
        ("verProc", f"notasbr {APP_VERSION}"[:20]),
        (
            "dhCont",
            identidade.dh_cont.isoformat(timespec="seconds") if identidade.dh_cont else None,
        ),
        ("xJust", identidade.x_just),
    )

    emit = _el(inf, "emit")
    _campos(emit, ("CNPJ", pedido.emit.CNPJ), ("IE", pedido.emit.IE), ("xNome", pedido.emit.xNome))
    _campos(emit, ("xFant", pedido.emit.xFant))
    _endereco(emit, "enderEmit", pedido.emit.enderEmit)

    dest = _el(inf, "dest")
    _campos(
        dest,
        ("xNome", pedido.dest.xNome),
        ("CNPJ", pedido.dest.CNPJ),
        ("CPF", pedido.dest.CPF),
        ("idOutros", pedido.dest.idOutros),
        ("indIEDest", pedido.dest.indIEDest),
        ("IE", pedido.dest.IE),
    )
    _endereco(dest, "enderDest", pedido.dest.enderDest)

    acessante = _el(inf, "acessante")
    a = pedido.acessante
    _campos(
        acessante,
        ("idAcesso", a.idAcesso),
        ("tpAcesso", a.tpAcesso),
        ("tpClasse", a.tpClasse),
        ("tpFase", a.tpFase),
        ("tpGrpTensao", a.tpGrpTensao),
        ("tpModTar", a.tpModTar),
        ("latGPS", a.latGPS),
        ("longGPS", a.longGPS),
    )
    if pedido.gSub:
        sub = _el(inf, "gSub")
        _campos(sub, ("chNF3e", pedido.gSub.chNF3e), ("motSub", pedido.gSub.motSub))
    for medidor in pedido.gMed:
        med = _el(inf, "gMed")
        med.set("nMed", medidor.nMed)
        _campos(
            med,
            ("idMedidor", medidor.idMedidor),
            ("dMedAnt", medidor.dMedAnt.isoformat()),
            ("dMedAtu", medidor.dMedAtu.isoformat()),
        )

    nfdet = _el(inf, "NFdet")
    for n, item in enumerate(pedido.itens, start=1):
        det = _el(nfdet, "det")
        det.set("nItem", str(n))
        det_item = _el(det, "detItem")
        prod = _el(det_item, "prod")
        _campos(
            prod,
            ("indOrigemQtd", item.indOrigemQtd),
            ("cProd", item.cProd),
            ("xProd", item.xProd),
            ("cClass", item.cClass),
            ("CFOP", item.CFOP),
            ("uMed", item.uMed),
            ("qFaturada", _decimal(item.qFaturada_dec, minimo=2)),
            ("vItem", _decimal(item.vItem_dec, minimo=2)),
            ("vProd", _reais(item.vProd_cents)),
            ("indDevolucao", item.indDevolucao),
        )
        _imposto(det_item, item)

    _total(inf, pedido, _regime(pedido, identidade))

    fat = _el(inf, "gFat")
    f = pedido.gFat
    _campos(
        fat,
        ("CompetFat", f.CompetFat),
        ("dVencFat", f.dVencFat.isoformat()),
        ("dProxLeitura", f.dProxLeitura.isoformat()),
        ("nFat", f.nFat),
        ("codBarras", f.codBarras),
        ("codDebAuto", f.codDebAuto),
        ("codBanco", f.codBanco),
        ("codAgencia", f.codAgencia),
    )
    aneel = _el(inf, "gANEEL")
    for historico in pedido.gHistFat:
        hist = _el(aneel, "gHistFat")
        _el(hist, "xGrandFat", historico.xGrandFat)
        for mes in historico.gGrandFat:
            grand = _el(hist, "gGrandFat")
            _campos(
                grand,
                ("CompetFat", mes.CompetFat),
                ("vFat", _decimal(mes.vFat_dec, minimo=2)),
                ("uMed", mes.uMed),
                ("qtdDias", mes.qtdDias),
            )
    if pedido.infAdic:
        adic = _el(inf, "infAdic")
        _campos(adic, ("infAdFisco", pedido.infAdic.infAdFisco))
        for texto in pedido.infAdic.infCpl:
            _el(adic, "infCpl", texto)

    supl = _el(raiz, "infNF3eSupl")
    qrcode = f"{url_qrcode}?chNF3e={chave}&tpAmb={identidade.tp_amb}"
    _el(supl, "qrCodNF3e", qrcode + (f"&sign={sign}" if sign else ""))
    return etree.tostring(raiz, encoding="utf-8")


def gerar_assinado(
    pedido: NF3eIn, identidade: Identidade, certificado: CertificadoA1
) -> NF3eGerada:
    """Confere, monta, assina e valida no XSD. Nada sai daqui fora do leiaute."""
    conferir(pedido, identidade)
    chave = chave_de(pedido, identidade)
    # O `sign` é do mesmo certificado que assina a NF3e (Visão Geral §9.2; Anexo I, G169).
    sign = assinar_chave(chave, certificado) if identidade.tp_emis == "2" else None
    assinado = assinar_nfe(montar(pedido, identidade, chave, sign=sign), certificado)
    validar(assinado)
    return NF3eGerada(chave=chave, xml=assinado)


__all__ = [
    "QRCODE",
    "Identidade",
    "NF3eGerada",
    "chave_de",
    "conferir",
    "gerar_assinado",
    "montar",
]
