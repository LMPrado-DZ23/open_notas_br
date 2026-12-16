"""Modais do CT-e 4.00 além do rodoviário: aéreo (02), aquaviário (03), ferroviário (04), dutoviário (05) e multimodal (06).

Cada modal é um grupo dentro de `infCTeNorm/infModal` (que o `cte_v4.00.xsd` deixa como `xs:any`), validado à
parte no XSD do modal (rejeição 580, "Falha no Schema XML específico para o modal"). A estrutura e a ordem dos
campos são as dos XSD do pacote (`cteModalAereo`, `cteModalAquaviario`, `cteModalFerroviario`, `cteModalDutoviario`
e `cteMultiModal`, v4.00); o significado de cada campo, o do MOC CT-e 4.00, Anexo I, itens 3.2 a 3.6.

Nenhum valor é presumido: tudo vem do pedido. As recusas locais, com a regra do Anexo I e o código da rejeição
(lidos em `data/rejeicoes.json`, extraído do próprio anexo):

| Modal | Regra | Rejeição |
|---|---|---|
| todos menos o dutoviário | G027: valor da carga (`vCarga`) informado | 581 (em `app.cte.gerador`) |
| aquaviário | G028: com tpServ 3 ou 4, grupo de containers (`detCont`); só neles | 526 |
| aquaviário | containers: lacres até 3, `infDoc` com NF ou NF-e e sem repetir a NF-e | XSD do modal (580) |
| ferroviário | G029: tpTraf 1 (tráfego mútuo) exige `trafMut` | 582 |
| ferroviário | G030: respFat 1 (ferrovia de origem) exige ferrEmi 1 | 583 |
| ferroviário | G031: respFat 2 (ferrovia de destino) exige `chCTeFerroOrigem` | 584 |
| ferroviário | G032: chave do CT-e da ferrovia de origem válida, modelo 57 | 842 |

Não conferido aqui, por depender da base do autorizador: existência, divergência de chave e cancelamento do CT-e
da ferrovia de origem (709, 710, 711, facultativas) e NF-e inexistente na base.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from lxml import etree

from app.cte.comum import decimal_formatado, opcional, sub
from notasbr.chave import ChaveAcesso, ChaveInvalida

MODAL_RODOVIARIO = "01"
MODAL_AEREO = "02"
MODAL_AQUAVIARIO = "03"
MODAL_FERROVIARIO = "04"
MODAL_DUTOVIARIO = "05"
MODAL_MULTIMODAL = "06"
#: `ide/modal` -> nome do grupo dentro de `infModal`.
TAGS = {
    MODAL_AEREO: "aereo",
    MODAL_AQUAVIARIO: "aquav",
    MODAL_FERROVIARIO: "ferrov",
    MODAL_DUTOVIARIO: "duto",
    MODAL_MULTIMODAL: "multimodal",
}
#: `tpServ` que exigem (e só eles admitem) o detalhamento dos containers do aquaviário (G028, rejeição 526).
SERVICOS_COM_CONTAINER = ("3", "4")
TRAFEGO_MUTUO = "1"
FERROVIA_DE_ORIGEM = "1"
FERROVIA_DE_DESTINO = "2"


# ---------------------------------------------------------------------------
# Aéreo
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ArtigoPerigoso:
    """`peri`: um artigo perigoso (número ONU ou `ND`, volumes, quantidade total e a unidade)."""

    numero_onu: str
    volumes: str
    quantidade: Decimal
    #: 1 KG, 2 KG G, 3 litros, 4 TI, 5 unidades (D45).
    unidade: str


@dataclass(frozen=True, slots=True)
class Aereo:
    data_prevista: date
    #: `natCarga/xDime`, formato `1234X1234X1234` (cm); opcional.
    dimensao: str | None
    #: `natCarga/cInfManu`: códigos de manuseio (D44), 0 a n.
    manuseio: tuple[str, ...]
    #: `tarifa/CL`: M tarifa mínima, G geral, E específica.
    classe_tarifa: str
    valor_tarifa: Decimal
    codigo_tarifa: str | None = None
    minuta: str | None = None
    #: Número operacional do conhecimento aéreo (11 dígitos).
    oca: str | None = None
    perigosos: tuple[ArtigoPerigoso, ...] = ()


# ---------------------------------------------------------------------------
# Aquaviário
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NotaDoContainer:
    """`infDoc/infNF`: NF em papel do container (série, número e a unidade rateada, opcional)."""

    serie: str
    numero: str
    unidade_rateada: Decimal | None = None


@dataclass(frozen=True, slots=True)
class NFeDoContainer:
    chave: str
    unidade_rateada: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Container:
    numero: str
    lacres: tuple[str, ...] = ()
    notas: tuple[NotaDoContainer, ...] = ()
    nfes: tuple[NFeDoContainer, ...] = ()


@dataclass(frozen=True, slots=True)
class Aquaviario:
    valor_prestacao: Decimal
    afrmm: Decimal
    navio: str
    #: N, S, L ou O.
    direcao: str
    irin: str
    balsas: tuple[str, ...] = ()
    viagem: str | None = None
    containers: tuple[Container, ...] = ()
    #: 0 interior, 1 cabotagem.
    tipo_navegacao: str | None = None


# ---------------------------------------------------------------------------
# Ferroviário
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EnderecoFerrovia:
    logradouro: str
    municipio_ibge: str
    municipio: str
    cep: str
    uf: str
    numero: str | None = None
    complemento: str | None = None
    bairro: str | None = None


@dataclass(frozen=True, slots=True)
class FerroviaEnvolvida:
    cnpj: str
    nome: str
    endereco: EnderecoFerrovia
    codigo_interno: str | None = None
    ie: str | None = None


@dataclass(frozen=True, slots=True)
class TrafegoMutuo:
    #: Responsável pelo faturamento: 1 ferrovia de origem, 2 ferrovia de destino.
    responsavel_faturamento: str
    #: Ferrovia emitente do CT-e: 1 origem, 2 destino.
    ferrovia_emitente: str
    valor_frete: Decimal
    chave_cte_origem: str | None = None
    ferrovias: tuple[FerroviaEnvolvida, ...] = ()


@dataclass(frozen=True, slots=True)
class Ferroviario:
    #: 0 próprio, 1 mútuo, 2 rodoferroviário, 3 rodoviário.
    tipo_trafego: str
    fluxo: str
    trafego_mutuo: TrafegoMutuo | None = None


# ---------------------------------------------------------------------------
# Dutoviário e multimodal
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Dutoviario:
    data_inicio: date
    data_fim: date
    valor_tarifa: Decimal | None = None
    data_referencia_pagamento: date | None = None
    #: 1 a 3 (classificação do duto).
    classificacao: str | None = None
    #: 0 a 2 (tipo de contratação).
    tipo_contratacao: str | None = None
    ponto_entrada: str | None = None
    ponto_saida: str | None = None
    contrato: str | None = None


@dataclass(frozen=True, slots=True)
class Seguro:
    seguradora: str
    cnpj_seguradora: str | None
    apolice: str
    averbacao: str


@dataclass(frozen=True, slots=True)
class Multimodal:
    #: `COTM`: número do Certificado do Operador de Transporte Multimodal.
    cotm: str
    negociavel: bool
    seguro: Seguro | None = None


Modal = Aereo | Aquaviario | Ferroviario | Dutoviario | Multimodal
#: `ide/modal` de cada tipo de dado.
MODAL_DO_DADO: dict[type, str] = {
    Aereo: MODAL_AEREO,
    Aquaviario: MODAL_AQUAVIARIO,
    Ferroviario: MODAL_FERROVIARIO,
    Dutoviario: MODAL_DUTOVIARIO,
    Multimodal: MODAL_MULTIMODAL,
}


# ---------------------------------------------------------------------------
# Regras locais
# ---------------------------------------------------------------------------


def _chave_de_cte(chave: str, *, rejeicao: str) -> None:
    try:
        interpretada = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ValueError(
            f"rejeição {rejeicao}: chave de acesso do CT-e da ferrovia de origem inválida"
        ) from exc
    if interpretada.modelo != "57":
        raise ValueError(
            f"rejeição {rejeicao}: chave de acesso do CT-e da ferrovia de origem inválida (modelo diferente de 57)"
        )


def validar(modal: Modal, *, tipo_servico: str) -> None:
    """Recusas do Anexo I (G028 a G032) que dão para conferir sem a base do autorizador."""
    if isinstance(modal, Aquaviario):
        com_container = bool(modal.containers)
        if tipo_servico in SERVICOS_COM_CONTAINER and not com_container:
            raise ValueError(
                "rejeição 526: serviço de redespacho intermediário ou vinculado a multimodal exige o "
                "detalhamento dos containers (detCont) no modal aquaviário (Anexo I, G028)"
            )
        if tipo_servico not in SERVICOS_COM_CONTAINER and com_container:
            raise ValueError(
                "rejeição 526: preencher informações dos containers somente para redespacho intermediário "
                "e serviço vinculado a multimodal"
            )
        for container in modal.containers:
            if bool(container.notas) == bool(container.nfes) and (
                container.notas or container.nfes
            ):
                raise ValueError(
                    "container com infDoc: informe NF em papel ou NF-e, não os dois (XSD do modal aquaviário)"
                )
            vistas: set[str] = set()
            for nfe in container.nfes:
                if nfe.chave in vistas:
                    raise ValueError(f"NF-e repetida no container {container.numero}: {nfe.chave}")
                vistas.add(nfe.chave)
    if isinstance(modal, Ferroviario):
        mutuo = modal.trafego_mutuo
        if modal.tipo_trafego == TRAFEGO_MUTUO and mutuo is None:
            raise ValueError(
                "rejeição 582: grupo tráfego mútuo (trafMut) deve ser informado com tpTraf 1"
            )
        if mutuo is not None:
            if (
                mutuo.responsavel_faturamento == FERROVIA_DE_ORIGEM
                and mutuo.ferrovia_emitente != FERROVIA_DE_ORIGEM
            ):
                raise ValueError(
                    "rejeição 583: ferrovia emitente deve ser a de origem quando respFat=1"
                )
            if mutuo.responsavel_faturamento == FERROVIA_DE_DESTINO:
                if not mutuo.chave_cte_origem:
                    raise ValueError(
                        "rejeição 584: referenciar o CT-e emitido pela ferrovia de origem "
                        "(chCTeFerroOrigem) quando respFat=2"
                    )
                _chave_de_cte(mutuo.chave_cte_origem, rejeicao="842")
            elif mutuo.chave_cte_origem:
                _chave_de_cte(mutuo.chave_cte_origem, rejeicao="842")


# ---------------------------------------------------------------------------
# XML
# ---------------------------------------------------------------------------


def _aereo(grupo: etree._Element, modal: Aereo) -> None:
    opcional(grupo, "nMinu", modal.minuta)
    opcional(grupo, "nOCA", modal.oca)
    sub(grupo, "dPrevAereo", modal.data_prevista.isoformat())
    natureza = sub(grupo, "natCarga")
    opcional(natureza, "xDime", modal.dimensao)
    for codigo in modal.manuseio:
        sub(natureza, "cInfManu", codigo)
    tarifa = sub(grupo, "tarifa")
    sub(tarifa, "CL", modal.classe_tarifa)
    opcional(tarifa, "cTar", modal.codigo_tarifa)
    sub(tarifa, "vTar", decimal_formatado(modal.valor_tarifa, 2, campo="tarifa/vTar"))
    for artigo in modal.perigosos:
        peri = sub(grupo, "peri")
        sub(peri, "nONU", artigo.numero_onu)
        sub(peri, "qTotEmb", artigo.volumes)
        total = sub(peri, "infTotAP")
        sub(total, "qTotProd", decimal_formatado(artigo.quantidade, 4, campo="infTotAP/qTotProd"))
        sub(total, "uniAP", artigo.unidade)


def _unidade_rateada(pai: etree._Element, valor: Decimal | None) -> None:
    if valor is not None:
        # TDec_0302_0303: 2 ou 3 casas.
        casas = 3 if int(valor.as_tuple().exponent) == -3 else 2
        sub(pai, "unidRat", decimal_formatado(valor, casas, campo="unidRat"))


def _aquaviario(grupo: etree._Element, modal: Aquaviario) -> None:
    sub(grupo, "vPrest", decimal_formatado(modal.valor_prestacao, 2, campo="aquav/vPrest"))
    sub(grupo, "vAFRMM", decimal_formatado(modal.afrmm, 2, campo="aquav/vAFRMM"))
    sub(grupo, "xNavio", modal.navio)
    for balsa in modal.balsas:
        sub(sub(grupo, "balsa"), "xBalsa", balsa)
    opcional(grupo, "nViag", modal.viagem)
    sub(grupo, "direc", modal.direcao)
    sub(grupo, "irin", modal.irin)
    for container in modal.containers:
        det = sub(grupo, "detCont")
        sub(det, "nCont", container.numero)
        for lacre in container.lacres:
            sub(sub(det, "lacre"), "nLacre", lacre)
        if container.notas or container.nfes:
            inf = sub(det, "infDoc")
            for nota in container.notas:
                no = sub(inf, "infNF")
                sub(no, "serie", nota.serie)
                sub(no, "nDoc", nota.numero)
                _unidade_rateada(no, nota.unidade_rateada)
            for nfe in container.nfes:
                no = sub(inf, "infNFe")
                sub(no, "chave", nfe.chave)
                _unidade_rateada(no, nfe.unidade_rateada)
    opcional(grupo, "tpNav", modal.tipo_navegacao)


def _ferroviario(grupo: etree._Element, modal: Ferroviario) -> None:
    sub(grupo, "tpTraf", modal.tipo_trafego)
    mutuo = modal.trafego_mutuo
    if mutuo is not None:
        no = sub(grupo, "trafMut")
        sub(no, "respFat", mutuo.responsavel_faturamento)
        sub(no, "ferrEmi", mutuo.ferrovia_emitente)
        sub(no, "vFrete", decimal_formatado(mutuo.valor_frete, 2, campo="trafMut/vFrete"))
        opcional(no, "chCTeFerroOrigem", mutuo.chave_cte_origem)
        for ferrovia in mutuo.ferrovias:
            env = sub(no, "ferroEnv")
            sub(env, "CNPJ", ferrovia.cnpj)
            opcional(env, "cInt", ferrovia.codigo_interno)
            opcional(env, "IE", ferrovia.ie)
            sub(env, "xNome", ferrovia.nome)
            ender = sub(env, "enderFerro")
            e = ferrovia.endereco
            sub(ender, "xLgr", e.logradouro)
            opcional(ender, "nro", e.numero)
            opcional(ender, "xCpl", e.complemento)
            opcional(ender, "xBairro", e.bairro)
            sub(ender, "cMun", e.municipio_ibge)
            sub(ender, "xMun", e.municipio)
            sub(ender, "CEP", e.cep)
            sub(ender, "UF", e.uf)
    sub(grupo, "fluxo", modal.fluxo)


def _dutoviario(grupo: etree._Element, modal: Dutoviario) -> None:
    if modal.valor_tarifa is not None:
        sub(grupo, "vTar", decimal_formatado(modal.valor_tarifa, 6, campo="duto/vTar"))
    sub(grupo, "dIni", modal.data_inicio.isoformat())
    sub(grupo, "dFim", modal.data_fim.isoformat())
    if modal.data_referencia_pagamento is not None:
        sub(grupo, "dRefPgto", modal.data_referencia_pagamento.isoformat())
    opcional(grupo, "classDuto", modal.classificacao)
    opcional(grupo, "tpContratacao", modal.tipo_contratacao)
    opcional(grupo, "codPontoEntrada", modal.ponto_entrada)
    opcional(grupo, "codPontoSaida", modal.ponto_saida)
    opcional(grupo, "nContrato", modal.contrato)


def _multimodal(grupo: etree._Element, modal: Multimodal) -> None:
    sub(grupo, "COTM", modal.cotm)
    sub(grupo, "indNegociavel", "1" if modal.negociavel else "0")
    seguro = modal.seguro
    if seguro is not None:
        sub_seg = sub(grupo, "seg")
        inf = sub(sub_seg, "infSeg")
        sub(inf, "xSeg", seguro.seguradora)
        # O XSD exige o elemento e aceita-o vazio (TCnpjOpc): só é obrigatório com o seguro contratado pelo
        # responsável pela contratação do transporte (Anexo I, item 3.6, campo CNPJ).
        sub(inf, "CNPJ", seguro.cnpj_seguradora or "")
        sub(sub_seg, "nApol", seguro.apolice)
        sub(sub_seg, "nAver", seguro.averbacao)


def montar(inf_modal: etree._Element, modal: Modal) -> None:
    """Acrescenta o grupo do modal ao `infModal` (o `versaoModal` é de quem chama)."""
    grupo = sub(inf_modal, TAGS[MODAL_DO_DADO[type(modal)]])
    if isinstance(modal, Aereo):
        _aereo(grupo, modal)
    elif isinstance(modal, Aquaviario):
        _aquaviario(grupo, modal)
    elif isinstance(modal, Ferroviario):
        _ferroviario(grupo, modal)
    elif isinstance(modal, Dutoviario):
        _dutoviario(grupo, modal)
    else:
        _multimodal(grupo, modal)


__all__ = [
    "MODAL_AEREO",
    "MODAL_AQUAVIARIO",
    "MODAL_DO_DADO",
    "MODAL_DUTOVIARIO",
    "MODAL_FERROVIARIO",
    "MODAL_MULTIMODAL",
    "MODAL_RODOVIARIO",
    "TAGS",
    "Aereo",
    "Aquaviario",
    "ArtigoPerigoso",
    "Container",
    "Dutoviario",
    "EnderecoFerrovia",
    "FerroviaEnvolvida",
    "Ferroviario",
    "Modal",
    "Multimodal",
    "NFeDoContainer",
    "NotaDoContainer",
    "Seguro",
    "TrafegoMutuo",
    "montar",
    "validar",
]
