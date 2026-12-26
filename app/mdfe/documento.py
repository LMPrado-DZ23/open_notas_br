"""Grupos do MDF-e 3.00 fora do modal: tipo de emitente e transportador, documentos vinculados, seguro e produto.

O modal rodoviário (`infModal/rodo`) mora em `app.mdfe.rodoviario`; aqui fica o que é do documento (`infMDFe`) e
que o gerador não montava: `ide/tpEmit` informado pelo cliente (antes fixo em 1), `ide/tpTransp`, `ide/infPercurso`,
`infDoc/infMunDescarga/infCTe`, `seg` e `prodPred`. Nada tem valor padrão fiscal.

Fontes, e só elas:

- `src/notasbr/schemas/mdfe-3.00/mdfeTiposBasico_v3.00.xsd` (`TMDFe/infMDFe`) — ordem, cardinalidade e escolhas;
  `montar_*` seguem a `xs:sequence` à risca (`seg` e `prodPred` entre `infDoc` e `tot`).
- MOC MDF-e 3.00b, Anexo I (`sources/oficiais/insumos-2026-12-03/mdfe/manuais/`
  `MOC-MDFe-Anexo-I-Leiaute-e-Regras-Validao-v3.00b.pdf`), item 2.2, regras conferíveis sem a base do autorizador:
  F14 a F17 (tipo de emitente e documentos), F21 a F24 e F27 (carregamento posterior), F18 a F20 (tipo de transportador e proprietário do veículo de tração),
  F26 (documento por município de descarga), F54 e F55 (produto predominante e carga lotação), F91 a F93 (seguro da
  carga) e F94 (contratante).
- NT MDF-e 2024.001 v1.02 (`.../mdfe/notas-tecnicas/MDFe-Nota-Tecnica-2024-001-v1.02.pdf`), item 1: F30a e F37a (518 e
  519), CT-e e NF-e relacionados de até 6 meses.
- NT MDF-e 2024.002 v1.01 (`.../mdfe/notas-tecnicas/MDFe-Nota-Tecnica-2024-002-CTeSimplificado-v1.01.pdf`), item 1:
  prestação parcial de CT-e Simplificado, F36b a F36d (rejeições 525 a 527). Que o CT-e é do tipo Simplificado (F36a,
  524) e que a NF-e existe (F36e a F36g) só o autorizador sabe.
- NT MDF-e 2025.001 v1.03 (`.../mdfe/notas-tecnicas/MDFe-Nota-Tecnica-2025-001-1.03.pdf`), item 2: F55a (NCM do
  produto predominante na carga lotação, rejeição 301) e F55b (pagamento na carga lotação, 302).
- NT MDF-e 2026.001 v1.00 (`.../mdfe/notas-tecnicas/MDFe-Nota-Tecnica-2026-001.pdf`), item 1: CIOT obrigatório
  (rejeição 684) para prestador, globalizado e carga própria com tipo de transportador; produção desde 23/11/2026.

**"Regras de prestador".** Quase todas as regras do modal e do produto se aplicam quando "Tipo Emitente for igual a
Prestador de Serviço de Transporte (tpEmit=1) ou transportador que emitirá CTe globalizado (tpEmit=3) ou
Transportador Próprio que informou o Tipo de Transportador (tpEmi=2 com tag tpTransp informada)" (F52 a F63, F54,
F55, F55a, F55b, F94, NT 2026.001). Já o seguro (F91 a F93) e o RNTRC da operação interestadual (F108) valem só para
`tpEmit` 1 e 3. `exige_regras_de_prestador` é essa condição, num lugar só.

**Facultativas.** F54 e F55 são "Facult." no MOC: a UF autorizadora pode aplicá-las. O motor as aplica sempre — quem
emite não escolhe a autorizadora (o MDF-e é autorizado pela SVRS), e o documento que passa aqui não cai nelas lá.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.cte.comum import MESES_DA_CHAVE, chave_antiga, chave_possivel
from app.mdfe import ErroMDFe

#: `tpEmit`: 1 prestador de serviço de transporte, 2 transportador de carga própria, 3 prestador que emitirá CT-e
#: globalizado (`TEmit`).
PRESTADOR = "1"
CARGA_PROPRIA = "2"
GLOBALIZADO = "3"
#: `tpTransp`: 1 ETC, 2 TAC, 3 CTC (`TTransp`).
TAC = "2"
TRANSPORTADOR_COM_CNPJ = ("1", "3")
#: `respSeg`: 1 emitente do MDF-e, 2 responsável pela contratação do serviço de transporte (contratante).
SEGURO_DO_CONTRATANTE = "2"
UF_EXTERIOR = "EX"
#: Modelo relacionado -> rótulo e (regra, rejeição) da chave inválida, da antiga e da repetida.
VINCULADOS = {
    "57": ("do CT-e", ("F30", "601"), ("F30a", "518"), ("F28", "668")),
    "55": ("da NF-e", ("F37", "604"), ("F37a", "519"), ("F29", "669")),
}


@dataclass(frozen=True, slots=True)
class Conhecimento:
    """`infCTe`: o CT-e e, na prestação parcial de CT-e Simplificado, as NF-e entregues nela (`infNFePrestParcial`)."""

    chave: str
    nfes_parciais: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Seguro:
    """`seg`: responsável (`infResp`), seguradora (`infSeg`), apólice e averbações. Só `respSeg` é obrigatório no XSD."""

    #: `respSeg`: 1 emitente, 2 contratante.
    responsavel: str
    #: Documento do responsável: o XSD deixa a escolha CNPJ | CPF opcional; F93 a exige quando `respSeg` = 2.
    cnpj_responsavel: str | None = None
    cpf_responsavel: str | None = None
    #: `infSeg`: nome (`xSeg`) e CNPJ (`TCnpjOpc`, que aceita vazio). Sem nome, o grupo não sai.
    seguradora: str | None = None
    cnpj_seguradora: str | None = None
    apolice: str | None = None
    averbacoes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Local:
    """`infLocalCarrega`/`infLocalDescarrega`: CEP **ou** latitude e longitude (escolha do XSD)."""

    cep: str | None = None
    latitude: str | None = None
    longitude: str | None = None


@dataclass(frozen=True, slots=True)
class Lotacao:
    """`infLotacao`: onde a carga lotação foi carregada e onde será descarregada."""

    carregamento: Local
    descarregamento: Local


@dataclass(frozen=True, slots=True)
class ProdutoPredominante:
    """`prodPred`: o item de maior valor da carga (Resolução ANTT 5.867/2020, citada no XSD)."""

    #: `tpCarga`: 01 a 12 (NT 2025.001 acrescentou 12, granel pressurizada).
    tipo_carga: str
    descricao: str
    gtin: str | None = None
    ncm: str | None = None
    lotacao: Lotacao | None = None


def exige_regras_de_prestador(tipo_emitente: str, tipo_transportador: str | None) -> bool:
    """`tpEmit` 1 ou 3, ou `tpEmit` 2 com `tpTransp` informado — a condição das regras de prestador do MOC."""
    return tipo_emitente in (PRESTADOR, GLOBALIZADO) or tipo_transportador is not None


def _recusa(
    regra: str, rejeicao: str, mensagem: str, *, fonte: str = "MOC MDF-e 3.00b, Anexo I"
) -> ErroMDFe:
    return ErroMDFe(
        f"rejeição {rejeicao}: {mensagem}", regra=f"{fonte}, regra {regra} (rejeição {rejeicao})"
    )


def conferir_tipo_emitente(
    tipo_emitente: str,
    *,
    uf_inicio: str,
    uf_fim: str,
    chaves_cte: int,
    chaves_nfe: int,
) -> None:
    """F14 a F17: o tipo de emitente decide quais documentos o MDF-e relaciona e em que operação."""
    if tipo_emitente == PRESTADOR and chaves_nfe:
        raise _recusa(
            "F14",
            "638",
            "não deve ser informada NF-e para tipo de emitente prestador de serviço de transporte",
        )
    if tipo_emitente == CARGA_PROPRIA and chaves_cte:
        raise _recusa(
            "F15",
            "639",
            "não deve ser informado CT-e para tipo de emitente transportador de carga própria",
        )
    if tipo_emitente == GLOBALIZADO:
        if chaves_cte:
            raise _recusa(
                "F16",
                "540",
                "não deve ser informado CT-e para tipo de emitente prestador que emitirá CT-e globalizado",
            )
        if uf_inicio != uf_fim or UF_EXTERIOR in (uf_inicio, uf_fim):
            raise _recusa(
                "F17",
                "541",
                "tipo de emitente que emitirá CT-e globalizado é inválido para operação interestadual ou com o exterior",
            )


def conferir_carregamento_posterior(
    tipo_emitente: str,
    *,
    uf_inicio: str,
    uf_fim: str,
    carregamento: list[str],
    descarregamento: list[str],
    documentos: int,
) -> None:
    """F21, F22, F24 e F27, com `indCarregaPosterior`. O modal (F23) é sempre o rodoviário; o MDF-e anterior sem
    inclusão há mais de 168 h (F25) é com o autorizador."""
    if len(carregamento) != 1 or carregamento != descarregamento:
        raise _recusa(
            "F21",
            "703",
            "carregamento posterior exige um só município de carregamento e um só de descarregamento, iguais",
        )
    if uf_inicio != uf_fim or uf_inicio == UF_EXTERIOR:
        raise _recusa(
            "F22",
            "704",
            "carregamento posterior não é permitido em operação interestadual ou com o exterior",
        )
    if tipo_emitente != CARGA_PROPRIA:
        raise _recusa(
            "F24", "707", "carregamento posterior só para tipo de emitente transporte próprio (2)"
        )
    if documentos:
        raise _recusa(
            "F27",
            "706",
            "não informe documentos transportados no carregamento posterior: eles entram pelo evento de inclusão de "
            "DF-e (110115)",
        )


def conferir_vinculados(
    chaves: list[str], *, modelo: str, emissao: datetime, repeticao_no_mdfe: list[str]
) -> None:
    """CT-e (F28, F30, F30a) ou NF-e (F29, F37, F37a) relacionados: chave válida, recente e sem repetição.

    `repeticao_no_mdfe` são as chaves já vistas onde a repetição conta: o MDF-e inteiro na operação interestadual, só o
    município de descarga na interna."""
    rotulo, invalida, antiga, repetida = VINCULADOS[modelo]
    for chave in chaves:
        if not chave_possivel(chave, modelo):
            raise _recusa(
                *invalida, f"chave de acesso {rotulo} informada inválida [chave: {chave}]"
            )
        if chave_antiga(chave, emissao, meses=MESES_DA_CHAVE):
            raise _recusa(
                *antiga,
                f"chave de acesso {rotulo} informada muito antiga [chave: {chave}]",
                fonte="NT MDF-e 2024.001 v1.02, item 1",
            )
        if chave in repeticao_no_mdfe:
            raise _recusa(*repetida, f"chave de acesso {rotulo} duplicada [chave: {chave}]")
        repeticao_no_mdfe.append(chave)


def conferir_prestacao_parcial(conhecimento: Conhecimento, *, emissao: datetime) -> None:
    """F36b a F36d: cada NF-e entregue na prestação parcial é válida, recente e aparece uma vez."""
    fonte = "NT MDF-e 2024.002 v1.01, item 1"
    vistas: set[str] = set()
    for chave in conhecimento.nfes_parciais:
        if not chave_possivel(chave, "55"):
            raise _recusa(
                "F36d",
                "527",
                f"chave de NF-e da prestação parcial inválida [chNFe: {chave}]",
                fonte=fonte,
            )
        if chave_antiga(chave, emissao, meses=MESES_DA_CHAVE):
            raise _recusa(
                "F36b",
                "525",
                f"NF-e da prestação parcial muito antiga [chNFe: {chave}]",
                fonte=fonte,
            )
        if chave in vistas:
            raise _recusa(
                "F36c", "526", f"NF-e da prestação parcial duplicada [chNFe: {chave}]", fonte=fonte
            )
        vistas.add(chave)


def conferir_tipo_transportador(
    tipo_transportador: str | None, *, cpf_proprietario: str | None, cnpj_proprietario: str | None
) -> None:
    """F18 a F20: `tpTransp` acompanha o proprietário do veículo de tração, e só ele."""
    if cpf_proprietario is not None and tipo_transportador != TAC:
        raise _recusa(
            "F18",
            "743",
            "o tipo de transportador deve ser TAC (2) quando informado CPF do proprietário do veículo de tração",
        )
    if cnpj_proprietario is not None and tipo_transportador not in TRANSPORTADOR_COM_CNPJ:
        raise _recusa(
            "F19",
            "744",
            "o tipo de transportador deve ser ETC (1) ou CTC (3) quando informado CNPJ do proprietário do veículo "
            "de tração",
        )
    if cpf_proprietario is None and cnpj_proprietario is None and tipo_transportador is not None:
        raise _recusa(
            "F20",
            "745",
            "o tipo de transportador não deve ser informado sem proprietário do veículo de tração",
        )


def conferir_seguros(tipo_emitente: str, seguros: tuple[Seguro, ...]) -> None:
    """F91 a F93: seguro da carga obrigatório e completo para `tpEmit` 1 e 3 (Lei 11.442/2007, citada no XSD)."""
    if tipo_emitente not in (PRESTADOR, GLOBALIZADO):
        return
    if not seguros:
        raise _recusa(
            "F91",
            "698",
            "seguro da carga é obrigatório para prestador de serviço de transporte no modal rodoviário (seg)",
        )
    for posicao, seguro in enumerate(seguros, start=1):
        faltando = [
            nome
            for nome, valor in (
                ("infSeg/xSeg", seguro.seguradora),
                ("infSeg/CNPJ", seguro.cnpj_seguradora),
                ("nApol", seguro.apolice),
                ("nAver", seguro.averbacoes or None),
            )
            if valor is None
        ]
        if faltando:
            raise _recusa(
                "F92",
                "699",
                f"dados do seguro da carga incompletos para o modal rodoviário [seg {posicao}: "
                f"{', '.join(faltando)}]",
            )
        if (
            seguro.responsavel == SEGURO_DO_CONTRATANTE
            and seguro.cnpj_responsavel is None
            and seguro.cpf_responsavel is None
        ):
            raise _recusa(
                "F93",
                "542",
                f"CNPJ/CPF do responsável pelo seguro deve ser informado para o responsável contratante [seg {posicao}]",
            )


def conferir_produto(
    produto: ProdutoPredominante | None,
    *,
    regras_de_prestador: bool,
    documentos: int,
    tem_pagamento: bool,
) -> None:
    """F54, F55, F55a e F55b: produto predominante, e na carga lotação (um DF-e só) lotação, NCM e pagamento."""
    if not regras_de_prestador:
        return
    if produto is None:
        raise _recusa(
            "F54",
            "725",
            "grupo produto predominante deve ser informado para modal rodoviário (prodPred)",
        )
    if documentos != 1:
        return
    if produto.lotacao is None:
        raise _recusa(
            "F55",
            "726",
            "o grupo de informações da carga lotação deve ser informado: o MDF-e tem um único DF-e (infLotacao)",
        )
    if produto.ncm is None:
        raise _recusa(
            "F55a",
            "301",
            "o NCM do produto predominante da carga lotação deve ser informado",
            fonte="NT MDF-e 2025.001 v1.03, item 2",
        )
    if not tem_pagamento:
        raise _recusa(
            "F55b",
            "302",
            "as informações de pagamento devem ser informadas para carga lotação (infANTT/infPag)",
            fonte="NT MDF-e 2025.001 v1.03, item 2",
        )


def conferir_contratante_e_ciot(
    *,
    regras_de_prestador: bool,
    responsaveis_ciot: int,
    pagadores_vale_pedagio: int,
    contratantes: int,
) -> None:
    """F94 (tomador obrigatório sem responsável pelo CIOT nem pelo vale-pedágio) e NT 2026.001 (CIOT obrigatório)."""
    if not regras_de_prestador:
        return
    if not responsaveis_ciot and not pagadores_vale_pedagio and not contratantes:
        raise _recusa(
            "F94",
            "578",
            "informações dos tomadores são obrigatórias para esta operação: sem responsável pelo CIOT nem pelo "
            "pagamento do vale-pedágio, informe ao menos um contratante (infContratante)",
        )
    if not responsaveis_ciot:
        raise _recusa(
            "684",
            "684",
            "CIOT deverá ser informado (infANTT/infCIOT) para prestação de serviço de transporte rodoviário de "
            "cargas por conta de terceiros (Ajuste SINIEF 03/2026)",
            fonte="NT MDF-e 2026.001 v1.00, item 1",
        )


# --------------------------------------------------------------------------------------------- XML


def _sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, tag)
    if texto is not None:
        el.text = str(texto)
    return el


def _local(pai: etree._Element, tag: str, local: Local) -> None:
    grupo = _sub(pai, tag)
    if local.cep is not None:
        _sub(grupo, "CEP", local.cep)
    else:
        _sub(grupo, "latitude", local.latitude)
        _sub(grupo, "longitude", local.longitude)


def montar_seguros(inf: etree._Element, seguros: tuple[Seguro, ...]) -> None:
    """`seg` (0-n), na ordem do XSD: `infResp`, `infSeg`, `nApol`, `nAver`."""
    for seguro in seguros:
        seg = _sub(inf, "seg")
        resp = _sub(seg, "infResp")
        _sub(resp, "respSeg", seguro.responsavel)
        if seguro.cnpj_responsavel is not None:
            _sub(resp, "CNPJ", seguro.cnpj_responsavel)
        elif seguro.cpf_responsavel is not None:
            _sub(resp, "CPF", seguro.cpf_responsavel)
        if seguro.seguradora is not None:
            info = _sub(seg, "infSeg")
            _sub(info, "xSeg", seguro.seguradora)
            # `TCnpjOpc` aceita vazio: sem CNPJ, o elemento sai vazio (só o carga própria chega aqui sem ele).
            _sub(info, "CNPJ", seguro.cnpj_seguradora or "")
        if seguro.apolice is not None:
            _sub(seg, "nApol", seguro.apolice)
        for averbacao in seguro.averbacoes:
            _sub(seg, "nAver", averbacao)


def montar_produto(inf: etree._Element, produto: ProdutoPredominante | None) -> None:
    """`prodPred` (0-1): `tpCarga`, `xProd`, `cEAN`, `NCM`, `infLotacao`."""
    if produto is None:
        return
    prod = _sub(inf, "prodPred")
    _sub(prod, "tpCarga", produto.tipo_carga)
    _sub(prod, "xProd", produto.descricao)
    if produto.gtin is not None:
        _sub(prod, "cEAN", produto.gtin)
    if produto.ncm is not None:
        _sub(prod, "NCM", produto.ncm)
    if produto.lotacao is not None:
        lotacao = _sub(prod, "infLotacao")
        _local(lotacao, "infLocalCarrega", produto.lotacao.carregamento)
        _local(lotacao, "infLocalDescarrega", produto.lotacao.descarregamento)


__all__ = [
    "CARGA_PROPRIA",
    "GLOBALIZADO",
    "PRESTADOR",
    "Conhecimento",
    "Local",
    "Lotacao",
    "ProdutoPredominante",
    "Seguro",
    "conferir_carregamento_posterior",
    "conferir_contratante_e_ciot",
    "conferir_prestacao_parcial",
    "conferir_produto",
    "conferir_seguros",
    "conferir_tipo_emitente",
    "conferir_tipo_transportador",
    "conferir_vinculados",
    "exige_regras_de_prestador",
    "montar_produto",
    "montar_seguros",
]
