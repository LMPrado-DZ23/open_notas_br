"""Registro de eventos do BP-e: a tabela dos tipos, o pedido assinado, o retorno e o `procEventoBPe`.

MOC BP-e 1.00b, Visão Geral, §6 (parte geral): `eventoBPe` com `infEvento` (`Id` = "ID" + tpEvento + chave +
nSeqEvento, 54 posições: sequência com dois dígitos), cOrgao (UF da chave), tpAmb, CNPJ do autor, chBPe, dhEvento,
tpEvento, nSeqEvento e `detEvento` (`versaoEvento`), assinado; retorno 135 (registrado e vinculado), 136 (registrado
sem vínculo) ou 134 (vinculado a BP-e em outra situação); 631 é duplicidade (I16). O `detEvento` é validado no XSD do
tipo e o pedido inteiro no `eventoBPe_v1.00.xsd` (que aceita o `detEvento` com `processContents="skip"`).

**Os tipos são dado** (`TIPOS`): código, raiz do `detEvento`, XSD, sequência máxima, campos, fonte e vigência. Um tipo
sem XSD ou sem código fica declarado e é recusado com o motivo — é assim que a NT 2026.006 (confirmação do embarque,
110130/110131) entra quando o pacote de esquema sair: acrescenta-se o XSD e o montador do `detEvento`, nada mais.

Os campos do `detEvento` são texto (`tag`, `valor`) ou um grupo (`Grupo`: atributos e filhos), como o `pgto` da
vinculação do pagamento; a mesma forma serve para montar o evento e para comparar um pedido com o gravado.

- **Excesso de bagagem** (110117, NT BP-e 2020.001 v1.01 §1): `qBagagem` e `vTotBag`, sequência até 99 (J02); o
  autorizador recusa com não embarque registrado (J07, 705), e isso o motor confere antes de enviar. O grupo `IBSCBS`
  e o `vTotDFe` do evento (opcionais no XSD vigente, NT 2025.001 RTC) saem quando o pedido os traz.
- **Vinculação do pagamento** (110300) e o **cancelamento dela** (110301), NT BP-e 2026.001 v1.01 §3 e §4: sequência
  de 1 a 999 (L02/Q02); vigentes a partir de 06/04/2026 em homologação e 04/05/2026 em produção (cronograma, p. 3),
  conferido pela data do `dhEvento` em Brasília. A NT diz que não há exigência de uso em 2026; o motor transmite
  quando pedido.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from lxml import etree

from app.bpe import NS, VERSAO, ErroBPe, ibscbs, xsd
from app.bpe.conferencia import MILHAO
from app.bpe.gerador import moeda, percentual
from app.bpe.pedido import IbsCbsBpeIn
from app.contrato_v2.tipos import arredonda_par
from app.core import servicos_soap
from app.core.fiscal import FUSO_BRASILIA, dh_emi, em_brasilia
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.tributario import incidencia
from notasbr.cadastros import PADRAO_CNPJ

SERVICO = servicos_soap.BPE_RECEPCAO_EVENTO
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_VINCULADO = "135"
CSTAT_DUPLICADO = "631"
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255
PROTOCOLO = re.compile(r"[0-9]{15}")
_NS = {"n": NS}
_MOC = "MOC BP-e 1.00b, Visão Geral"
_NT_2026_004 = "NT BP-e 2026.004 v1.02 §6 (produção 14/12/2026)"
_NT_2026_006 = "NT BP-e 2026.006 v1.00 (homologação 02/2027, produção 03/2027)"
PENDENCIA_NT_2026_006 = "XSD da NT 2026.006"
_NT_TA = "NT BP-e TA 2025.002 v2.00"
PENDENCIA_AJUSTE_TA = (
    "especificação do evento 112130 (a NT BP-e TA §6.4 o marca 'PENDENTE DE ESPECIFICAÇÃO' e não há XSD "
    "evAjusteBPeTA)"
)
_NT_2020_001 = "NT BP-e 2020.001 v1.01 §1"
_NT_2025_001 = "NT BP-e 2025.001 RTC v1.14a"
_NT_2026_001 = "NT BP-e 2026.001 v1.01"
#: NT BP-e 2026.001 v1.01, Histórico de Alterações / Cronograma (p. 3): homologação (tpAmb 2) e produção (tpAmb 1).
VIGENCIA_VINCULACAO = {"2": date(2026, 4, 6), "1": date(2026, 5, 4)}
NAO_EMBARQUE = "110115"
FORNECIMENTO_NAO_REALIZADO = "112140"


@dataclass(frozen=True, slots=True)
class Grupo:
    """Campo do `detEvento` com atributos e filhos, de qualquer profundidade (o `pgto` do `TPagamentoRTC` e o
    `IBSCBS` do excesso de bagagem)."""

    atributos: tuple[tuple[str, str], ...]
    filhos: tuple[tuple[str, str | Grupo], ...]


type Campo = tuple[str, str | Grupo]


def _conferir_nomes(dados: dict[str, Any], *aceitos: str) -> None:
    """Campo que o tipo não tem é recusado pelo nome: ignorado, o evento sairia sem o que foi pedido."""
    sobra = sorted(set(dados) - set(aceitos))
    if sobra:
        raise ErroBPe(
            f"`dados` não aceita {sobra}; aceita {sorted(aceitos)}",
            regra="pedido do evento (`dados`)",
        )


def _justificativa(dados: dict[str, Any]) -> list[Campo]:
    _conferir_nomes(dados, "justificativa")
    texto = str(dados.get("justificativa") or "").strip()
    if not MIN_JUSTIFICATIVA <= len(texto) <= MAX_JUSTIFICATIVA:
        raise ErroBPe(
            f"`justificativa` precisa ter {MIN_JUSTIFICATIVA} a {MAX_JUSTIFICATIVA} caracteres (xJust, TJust)",
            regra="XSD tiposGeralBPe_v1.00.xsd (TJust)",
        )
    return [("xJust", texto)]


def _poltrona(dados: dict[str, Any]) -> list[Campo]:
    _conferir_nomes(dados, "poltrona")
    valor = dados.get("poltrona")
    poltrona = "" if valor is None else str(valor)
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}", poltrona):
        raise ErroBPe(
            "`poltrona` é o número da nova poltrona, de 0 a 999 sem zero à esquerda",
            regra="XSD evAlteracaoPoltrona_v1.00.xsd",
        )
    return [("poltrona", poltrona)]


def _centavos(dados: dict[str, Any], chave: str, regra: str) -> str:
    valor = dados.get(chave)
    if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
        raise ErroBPe(f"`{chave}` é o valor em centavos (inteiro, 0 ou mais)", regra=regra)
    return moeda(valor)


def _bagagem(dados: dict[str, Any]) -> list[Campo]:
    """EP04 `qBagagem` (N, quantidade de volumes) e EP05 `vTotBag` (13,2), NT BP-e 2020.001 v1.01 §1."""
    _conferir_nomes(dados, "qBagagem", "vTotBag_cents", "IBSCBS", "vTotDFe_cents")
    quantidade = str(dados.get("qBagagem") or "")
    if not re.fullmatch(r"[0-9]{1,20}", quantidade):
        raise ErroBPe(
            "`qBagagem` é a quantidade de volumes carregados, de 1 a 20 dígitos",
            regra=f"{_NT_2020_001} (EP04) e XSD evExcessoBagagem_v1.00.xsd",
        )
    campos: list[Campo] = [
        ("qBagagem", quantidade),
        ("vTotBag", _centavos(dados, "vTotBag_cents", f"{_NT_2020_001} (EP05, TDec_1302)")),
    ]
    if dados.get("IBSCBS") is not None:
        campos.append(("IBSCBS", _ibscbs_do_evento(dados["IBSCBS"])))
    if dados.get("vTotDFe_cents") is not None:
        campos.append(
            ("vTotDFe", _centavos(dados, "vTotDFe_cents", f"{_NT_2025_001} (vTotDFe do evento)"))
        )
    return campos


def _ibscbs_do_evento(bruto: Any) -> Grupo:
    """`IBSCBS` do evento (`TTribBPe`, o mesmo do bilhete): CST, cClassTrib, indDoacao, `gIBSCBS` simples e
    `gTribSN` do Simples (só escrito: a NT 2026.005 não traz regra para o evento), com a aritmética NBR 5891 conferida
    (NT BP-e 2025.001 RTC v1.14a: "No evento de excesso de bagagem essa tag aparece depois do grupo IBSCBS")."""
    from pydantic import ValidationError

    from app.bpe.pedido import IbsCbsBpeIn

    regra = f"{_NT_2025_001} (IBSCBS do evento) e XSD evExcessoBagagem_v1.00.xsd (TTribBPe)"
    try:
        grupo = IbsCbsBpeIn.model_validate(bruto)
    except ValidationError as exc:
        erro = exc.errors()[0]
        campo = ".".join(map(str, ("IBSCBS", *erro["loc"])))
        raise ErroBPe(f"`{campo}` do evento fora do formato: {erro['msg']}", regra=regra) from exc
    filhos: list[tuple[str, str | Grupo]] = [("CST", grupo.CST), ("cClassTrib", grupo.cClassTrib)]
    if grupo.indDoacao is not None:
        filhos.append(("indDoacao", grupo.indDoacao))
    valores = grupo.gIBSCBS
    if valores is not None:
        for tag, ppm, valor in (
            ("gIBSUF", valores.gIBSUF.pIBSUF_ppm, valores.gIBSUF.vIBSUF_cents),
            ("gIBSMun", valores.gIBSMun.pIBSMun_ppm, valores.gIBSMun.vIBSMun_cents),
            ("gCBS", valores.gCBS.pCBS_ppm, valores.gCBS.vCBS_cents),
        ):
            if valor != arredonda_par(Decimal(valores.vBC_cents) * ppm / MILHAO):
                raise ErroBPe(
                    f"`IBSCBS` do evento: {tag} não é base x alíquota (NBR 5891)", regra=regra
                )
        if valores.vIBS_cents != valores.gIBSUF.vIBSUF_cents + valores.gIBSMun.vIBSMun_cents:
            raise ErroBPe("`IBSCBS` do evento: vIBS não é vIBSUF + vIBSMun", regra=regra)
        filhos.append(
            (
                "gIBSCBS",
                Grupo(
                    (),
                    (
                        ("vBC", moeda(valores.vBC_cents)),
                        (
                            "gIBSUF",
                            Grupo(
                                (),
                                (
                                    ("pIBSUF", percentual(valores.gIBSUF.pIBSUF_ppm)),
                                    ("vIBSUF", moeda(valores.gIBSUF.vIBSUF_cents)),
                                ),
                            ),
                        ),
                        (
                            "gIBSMun",
                            Grupo(
                                (),
                                (
                                    ("pIBSMun", percentual(valores.gIBSMun.pIBSMun_ppm)),
                                    ("vIBSMun", moeda(valores.gIBSMun.vIBSMun_cents)),
                                ),
                            ),
                        ),
                        ("vIBS", moeda(valores.vIBS_cents)),
                        (
                            "gCBS",
                            Grupo(
                                (),
                                (
                                    ("pCBS", percentual(valores.gCBS.pCBS_ppm)),
                                    ("vCBS", moeda(valores.gCBS.vCBS_cents)),
                                ),
                            ),
                        ),
                    ),
                ),
            )
        )
    simples = grupo.gTribSN
    if simples is not None:
        pares: list[tuple[str, str | Grupo]] = []
        for tag, sufixo, par in (
            ("gIBSSN", "IBSSN", simples.gIBSSN),
            ("gCBSSN", "CBSSN", simples.gCBSSN),
        ):
            if par is not None:
                aliquota, valor_sn = (
                    getattr(par, f"p{sufixo}_ppm"),
                    getattr(par, f"v{sufixo}_cents"),
                )
                pares.append(
                    (
                        tag,
                        Grupo(
                            (),
                            ((f"p{sufixo}", percentual(aliquota)), (f"v{sufixo}", moeda(valor_sn))),
                        ),
                    )
                )
        filhos.append(("gTribSN", Grupo((), tuple(pares))))
    return Grupo((), tuple(filhos))


def conferir_bagagem(dados: dict[str, Any], momento: datetime) -> None:
    """`vTotDFe` do evento (NT BP-e 2027.001 v1.00 §6, 365): até 28/02/2027 é `vTotBag`; de 01/03/2027 em diante, `vTotBag`
    mais o IBS e a CBS do `IBSCBS`. Informado só com o `IBSCBS` (sem ele não há IBS nem CBS a somar) e sempre conferido."""
    regra = f"{ibscbs.REGRA_TOTAL}, vTotDFe do evento de excesso de bagagem"
    informado = dados.get("vTotDFe_cents")
    if informado is None:
        return
    total = dados["vTotBag_cents"]
    if incidencia.ha_incidencia(em_brasilia(momento).date()) and dados.get("IBSCBS") is not None:
        valores = IbsCbsBpeIn.model_validate(dados["IBSCBS"]).gIBSCBS
        if valores is not None:
            total += valores.vIBS_cents + valores.gCBS.vCBS_cents
    if informado != total:
        raise ErroBPe(f"`vTotDFe_cents` deveria ser {total}", regra=regra)


def _vinculacao(dados: dict[str, Any]) -> list[Campo]:
    """`pgto` (`TPagamentoRTC`): nPag e idTransacao (atributos), tpMeioPgto, CNPJReceb e CNPJBasePSP."""
    regra = f"{_NT_2026_001} §3 e XSD evVincPgto_v1.00.xsd (TPagamentoRTC)"
    nomes = ("nPag", "idTransacao", "tpMeioPgto", "CNPJReceb", "CNPJBasePSP")
    _conferir_nomes(dados, *nomes)
    texto = {chave: str(dados.get(chave) or "") for chave in nomes}
    formatos = {
        "nPag": r"[1-9][0-9]{0,1}|[1-8][0-9]{2}|9[0-8][0-9]|990",
        "idTransacao": r".{2,35}",
        "tpMeioPgto": r"[0-9]{2}",
        "CNPJReceb": PADRAO_CNPJ,
        "CNPJBasePSP": r"[A-Z0-9]{8}",
    }
    for chave, formato in formatos.items():
        if not re.fullmatch(formato, texto[chave]) or texto[chave] != texto[chave].strip():
            raise ErroBPe(f"`{chave}` fora do formato do TPagamentoRTC ({formato})", regra=regra)
    return [
        (
            "pgto",
            Grupo(
                atributos=(("nPag", texto["nPag"]), ("idTransacao", texto["idTransacao"])),
                filhos=tuple(
                    (tag, texto[tag]) for tag in ("tpMeioPgto", "CNPJReceb", "CNPJBasePSP")
                ),
            ),
        )
    ]


def _cancela_vinculacao(dados: dict[str, Any]) -> list[Campo]:
    _conferir_nomes(dados, "nProtVincPgto")
    protocolo = str(dados.get("nProtVincPgto") or "")
    if not PROTOCOLO.fullmatch(protocolo):
        raise ErroBPe(
            "`nProtVincPgto` é o protocolo (15 dígitos) da vinculação de pagamento a cancelar",
            regra=f"{_NT_2026_001} §4 (IP04)",
        )
    return [("nProtVincPgto", protocolo)]


def _tributos(dados: dict[str, Any]) -> list[Campo]:
    _conferir_nomes(dados, "vIBS_cents", "vCBS_cents")
    campos: list[Campo] = []
    for chave, tag in (("vIBS_cents", "vIBS"), ("vCBS_cents", "vCBS")):
        valor = dados.get(chave)
        if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
            raise ErroBPe(
                f"`{chave}` é o valor em centavos (inteiro, 0 ou mais) do tributo do serviço não fornecido",
                regra="XSD evFornecNaoRealizBPe_v1.00.xsd (TDec1302RTC)",
            )
        campos.append((tag, moeda(valor)))
    return campos


@dataclass(frozen=True, slots=True)
class TipoEvento:
    """Um tipo de evento do emitente. Sem `codigo` ou sem `xsd`, é declarado e recusado (`pendencia`)."""

    tipo: str
    codigo: str | None
    descricao: str
    raiz: str | None
    xsd: str | None
    sequencia_maxima: int
    fonte: str
    campos: Callable[[dict[str, Any]], list[Campo]] | None
    #: O evento muda a situação do BP-e para cancelado (101) quando vinculado.
    cancela: bool = False
    pendencia: str | None = None
    #: Primeiro dia (Brasília) em que o autorizador aceita o evento, por `tpAmb`; `None` = desde o MOC.
    vigencia: dict[str, date] | None = None
    #: Conferência que depende do momento do evento (a data da regra do `vTotDFe`); levanta `ErroBPe`.
    conferir: Callable[[dict[str, Any], datetime], None] | None = None
    #: Eventos que, registrados, fazem o autorizador recusar este (o motor confere antes de enviar): código do
    #: evento e a regra da fonte (com a rejeição).
    impedido_por: tuple[tuple[str, str], ...] = ()

    @property
    def disponivel(self) -> bool:
        return self.pendencia is None


TIPOS: tuple[TipoEvento, ...] = (
    TipoEvento(
        "cancelamento",
        "110111",
        "Cancelamento",
        "evCancBPe",
        "evCancBPe_v1.00.xsd",
        1,
        f"{_MOC} §7.1 (regra J02: nSeqEvento = 1)",
        _justificativa,
        cancela=True,
        impedido_por=(
            (NAO_EMBARQUE, f"{_MOC} §7.1, regra J09, rejeição 504"),
            (FORNECIMENTO_NAO_REALIZADO, f"{_NT_2026_004}, rejeição 1086"),
        ),
    ),
    TipoEvento(
        "nao_embarque",
        "110115",
        "Nao Embarque",
        "evNaoEmbBPe",
        "evNaoEmbBPe_v1.00.xsd",
        1,
        f"{_MOC} §7.2 (regra J02: nSeqEvento = 1)",
        _justificativa,
    ),
    TipoEvento(
        "alteracao_poltrona",
        "110116",
        "Alteracao Poltrona",
        "evAlteracaoPoltrona",
        "evAlteracaoPoltrona_v1.00.xsd",
        99,
        f"{_MOC} §7.3 (regra J02: nSeqEvento até 99)",
        _poltrona,
    ),
    TipoEvento(
        "fornecimento_nao_realizado",
        "112140",
        "Fornecimento Nao Realizado",
        "evFornNaoRealizBPe",
        "evFornecNaoRealizBPe_v1.00.xsd",
        1,
        f"{_NT_2026_004} (regra J01: nSeqEvento = 1)",
        _tributos,
        impedido_por=((NAO_EMBARQUE, f"{_NT_2026_004}, regra J07, rejeição 1084"),),
    ),
    TipoEvento(
        "excesso_bagagem",
        "110117",
        "Excesso Bagagem",
        "evExcessoBagagem",
        "evExcessoBagagem_v1.00.xsd",
        99,
        f"{_NT_2020_001} (regra J02: nSeqEvento até 99)",
        _bagagem,
        conferir=conferir_bagagem,
        impedido_por=((NAO_EMBARQUE, f"{_NT_2020_001}, regra J07, rejeição 705"),),
    ),
    TipoEvento(
        "vinculacao_pagamento",
        "110300",
        "Vinculação do Pagamento",
        "evVincPgto",
        "evVincPgto_v1.00.xsd",
        999,
        f"{_NT_2026_001} §3 (regra L02: nSeqEvento de 1 a 999)",
        _vinculacao,
        vigencia=VIGENCIA_VINCULACAO,
    ),
    TipoEvento(
        "cancelamento_vinculacao",
        "110301",
        "Cancelamento da vinculação do pagamento",
        "evCancVincPgto",
        "evCancVincPgto_v1.00.xsd",
        999,
        f"{_NT_2026_001} §4 (regra Q02: nSeqEvento de 1 a 999)",
        _cancela_vinculacao,
        vigencia=VIGENCIA_VINCULACAO,
    ),
    TipoEvento(
        "ajuste_bpe_ta",
        "112130",
        "Ajuste de BPe TA",
        "evAjusteBPeTA",
        None,
        1,
        f"{_NT_TA} §6.4 (regra J01: nSeqEvento = 1)",
        None,
        pendencia=PENDENCIA_AJUSTE_TA,
    ),
    TipoEvento(
        "confirmacao_embarque",
        "110130",
        "Confirmacao do Embarque",
        "evConfirmacaoEmb",
        None,
        999,
        f"{_NT_2026_006} §2",
        None,
        pendencia=PENDENCIA_NT_2026_006,
    ),
    TipoEvento(
        "cancelamento_confirmacao_embarque",
        "110131",
        "Cancelamento da Confirmacao do Embarque",
        "evCancConfirmacaoEmb",
        None,
        1,
        f"{_NT_2026_006} §3",
        None,
        pendencia=PENDENCIA_NT_2026_006,
    ),
)
POR_TIPO = {tipo.tipo: tipo for tipo in TIPOS}
POR_CODIGO = {tipo.codigo: tipo for tipo in TIPOS if tipo.codigo is not None}


@dataclass(frozen=True, slots=True)
class ResultadoEvento:
    cstat: str
    motivo: str | None
    ambiente: str | None
    chave: str | None
    tipo: str | None
    sequencia: str | None
    protocolo: str | None
    registro: str | None

    @property
    def registrado(self) -> bool:
        """Registro com prova: cStat de registro **e** protocolo de 15 dígitos (MOC §8.5)."""
        return self.cstat in CSTAT_REGISTRADO and bool(
            self.protocolo and PROTOCOLO.fullmatch(self.protocolo)
        )


def exigir_vigencia(definicao: TipoEvento, *, tp_amb: str, momento: datetime) -> None:
    """Recusa o evento com `dhEvento` (dia de Brasília) antes da implantação no ambiente."""
    if definicao.vigencia is None:
        return
    inicio = definicao.vigencia[tp_amb]
    dia = momento.astimezone(FUSO_BRASILIA).date()
    if dia < inicio:
        raise ErroBPe(
            f"{definicao.tipo} em {dia:%d/%m/%Y}: implantado em {inicio:%d/%m/%Y} no tpAmb {tp_amb}",
            regra=f"{definicao.fonte}; cronograma de implantação",
        )


def _acrescentar(pai: etree._Element, campos: list[Campo]) -> None:
    for tag, valor in campos:
        filho = etree.SubElement(pai, f"{{{NS}}}{tag}")
        if isinstance(valor, Grupo):
            for nome, atributo in valor.atributos:
                filho.set(nome, atributo)
            _acrescentar(filho, list(valor.filhos))
        else:
            filho.text = valor


def _como_campo(no: etree._Element) -> Campo:
    tag = etree.QName(no).localname
    if not len(no):
        return (tag, no.text or "")
    return (
        tag,
        Grupo(
            atributos=tuple((str(k), str(v)) for k, v in no.attrib.items()),
            filhos=tuple(_como_campo(filho) for filho in no),
        ),
    )


def campos_gravados(especifico: etree._Element) -> list[Campo]:
    """Os campos do `detEvento` gravado, na forma de `TipoEvento.campos`, sem `descEvento` e `nProt`."""
    return [
        _como_campo(no)
        for no in especifico
        if etree.QName(no).localname not in ("descEvento", "nProt")
    ]


def montar(
    definicao: TipoEvento,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    dados: dict[str, Any],
    tp_amb: str,
    momento: datetime,
    sequencia: int,
) -> bytes:
    """Pedido sem assinatura; o `detEvento` já conferido no XSD do tipo."""
    assert definicao.disponivel and definicao.campos and definicao.xsd and definicao.codigo
    campos = definicao.campos(dados)
    raiz = etree.Element(f"{{{NS}}}eventoBPe", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{definicao.codigo}{chave}{sequencia:02d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        ("chBPe", chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", definicao.codigo),
        ("nSeqEvento", str(sequencia)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento", versaoEvento=VERSAO)
    especifico = etree.SubElement(det, f"{{{NS}}}{definicao.raiz}")
    etree.SubElement(especifico, f"{{{NS}}}descEvento").text = definicao.descricao
    etree.SubElement(especifico, f"{{{NS}}}nProt").text = protocolo
    _acrescentar(especifico, campos)
    xsd.validar(etree.fromstring(etree.tostring(especifico), xsd.parser()), definicao.xsd)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar(xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (MOC §3.2) sobre `infEvento`, validada no `eventoBPe_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(assinado, "eventoBPe_v1.00.xsd")
    return assinado


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:infEvento/n:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo("chBPe"),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEventoBPe` = evento assinado + `retEventoBPe`, validado no XSD."""
    raiz = etree.Element(f"{{{NS}}}procEventoBPe", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(evento_assinado, xsd.parser()))
    raiz.append(etree.fromstring(etree.tostring(retorno), xsd.parser()))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procEventoBPe_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Evento em XML puro (§3.4), sem compactação."""
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "PENDENCIA_AJUSTE_TA",
    "PENDENCIA_NT_2026_006",
    "POR_CODIGO",
    "POR_TIPO",
    "SERVICO",
    "TIPOS",
    "VIGENCIA_VINCULACAO",
    "Campo",
    "Grupo",
    "ResultadoEvento",
    "TipoEvento",
    "assinar",
    "campos_gravados",
    "conferir_bagagem",
    "enviar",
    "exigir_vigencia",
    "interpretar_retorno",
    "montar",
    "montar_proc",
]
