"""Tributos da devolução: os valores da nota original, na proporção do que volta.

Nada é recalculado pela alíquota de hoje. Cada valor é partido por `app.contrato_v2.partes`, e a última devolução fecha a nota
original no centavo. O código (CSOSN ou CST) e o CFOP são da loja, conferidos pelas regras da `/v2`.

O motor não sabe o que já voltou: `ja_devolvida` é de quem chama.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any, Final

from app.contrato_v2 import regras, regras_cfop, regras_combustivel
from app.contrato_v2.partes import PartesDoItem, proporcional
from app.contrato_v2.pedido import (
    CalculoIn,
    ItemV2In,
    _Coletor,
    _conferir_produto,
    _det,
    _divergencias,
    _imposto,
    _modelo,
    _prod,
    hash_canonico,
)
from app.contrato_v2.regras_referencias import modelo_da_chave
from app.contrato_v2.tipos import arredonda_par, produto_confere
from app.contrato_v2.tributos_devolucao_schemas import (
    ForaDosCamposOut,
    ItemDaDevolucaoIn,
    ProntoParaDevolverOut,
    TributosDaDevolucaoIn,
)
from app.contrato_v2.tributos_venda import (
    ARREDONDAMENTO,
    CST_MONOFASICO,
    PIS_SEM_VALOR,
    recusas_do_item,
    situacao_de,
    somar,
)
from app.contrato_v2.tributos_venda_campos import CADASTRO, CONTADOR
from app.contrato_v2.tributos_venda_schemas import (
    AcrescimosOut,
    AvisoDaVendaOut,
    PendenciaDaVendaOut,
    RecusaDaVendaOut,
    Situacao,
)
from app.core.ufs import codigo_existe
from app.nfe import leiaute
from app.rtc import nfe as rtc_nfe
from app.tributario import incidencia, regimes
from app.tributario.regimes import ErroDeEntrada
from notasbr.chave import chave_valida

MOTOR: Final = f"open-notas-br/{regimes.VERSAO_REGRA}/devolucao-v1"
VALORES_DO_ITEM: Final = ("vFrete_cents", "vSeg_cents", "vOutro_cents", "vTotTrib_cents")
#: Grupos de tributo do item. Os dois últimos vão inteiros; os outros dependem do código e do regime desta nota.
TRIBUTOS: Final = (
    "ICMS",
    "PIS",
    "COFINS",
    "PISST",
    "COFINSST",
    "IPI",
    "IBSCBS",
    "ICMSUFDest",
    "IS",
)
#: Do item original, o que não vai à devolução: é da operação de origem, ou é refeito aqui.
SO_DA_ORIGEM: Final = frozenset(
    {
        "CFOP", "DFeReferenciado", "DI", "nDPI", "xPed", "nItemPed", "infAdProd", "obsItem", "vItem_cents", "vUnComLiq_dec",
        "vProdLiq_cents",
    }
)  # fmt: skip
NAO_TRATADOS: Final = {
    "ISSQN": "serviço não se devolve por nota de mercadoria: cancele ou substitua a nota do serviço",
    "II": "devolução de importação não é calculada aqui",
    "impostoDevol": "a nota original já é uma devolução, e devolução de devolução não é calculada aqui",
    "ICMSPrevistoPagtoAntecip": "pagamento antecipado não é devolvido por esta rota",
}
IBS_CBS_TRATADOS: Final = frozenset(
    {"CST", "cClassTrib", "indDoacao", "gIBSCBS", "gIBSCBSMono", "gTribSN"}
)
CGSN_59: Final = "Resolução CGSN 140/2018, art. 59, § 7º"
NT_RTC: Final = "NT 2025.002-RTC v1.62"
#: Documento que a devolução referencia em `refNFe` (MOC 7.0, Anexo I, BA02-34, 679), e onde a chave dele traz série e número.
DOCUMENTOS: Final = {
    "55": ("à NF-e", slice(22, 25), slice(25, 34)),
    "65": ("à NFC-e", slice(22, 25), slice(25, 34)),
    "59": ("ao CF-e", slice(22, 31), slice(31, 37)),
}


@dataclass(frozen=True, slots=True)
class ItemDevolvido:
    item: int
    situacao: Situacao
    v2: dict[str, Any] | None
    pendencias: tuple[PendenciaDaVendaOut, ...]
    recusas: tuple[RecusaDaVendaOut, ...]


@dataclass(frozen=True, slots=True)
class DevolucaoCalculada:
    situacao: Situacao
    crt: str
    v2: ProntoParaDevolverOut | None
    valor_da_nota_cents: int | None
    valor_a_devolver_cents: int | None
    acrescimos: AcrescimosOut | None
    fora_dos_campos: ForaDosCamposOut
    itens: tuple[ItemDevolvido, ...]
    avisos: tuple[AvisoDaVendaOut, ...]


@dataclass(slots=True)
class _Item:
    nota: TributosDaDevolucaoIn
    n: int
    pedido: ItemDaDevolucaoIn
    avisos: dict[str, AvisoDaVendaOut]
    fora: dict[str, int] = field(default_factory=dict)
    saida: dict[str, Any] = field(default_factory=dict)
    det: dict[str, object] | None = None
    #: A mesma parte com todos os grupos da nota original: é o que foi cobrado.
    cobrado: tuple[dict[str, Any], dict[str, object]] | None = None
    pendencias: list[PendenciaDaVendaOut] = field(default_factory=list)
    recusas: list[RecusaDaVendaOut] = field(default_factory=list)

    @property
    def crt(self) -> str:
        return self.nota.regime.crt

    @property
    def compra(self) -> bool:
        return self.nota.tipo == "compra"

    def falta(self, campo: str, detalhe: str) -> None:
        self.pendencias.append(
            PendenciaDaVendaOut(
                campo=f"itens[{self.n}].{campo}", motivo="CAMPO_NAO_INFORMADO", detalhe=detalhe
            )
        )

    def recusa(self, campo: str, regra: str, *, esperado: object, recebido: object) -> None:
        self.recusas.append(
            RecusaDaVendaOut(
                campo=f"itens[{self.n}].{campo}", regra=regra, esperado=esperado, recebido=recebido
            )
        )

    def recusa_na_original(self, erros: _Coletor) -> None:
        self.recusas += [
            recusa.model_copy(update={"campo": recusa.campo.replace("].", "].original.", 1)})
            for recusa in recusas_do_item(erros, self.n)
        ]

    def avisa(self, codigo: str, mensagem: str, fonte: str) -> None:
        self.avisos.setdefault(
            codigo, AvisoDaVendaOut(codigo=codigo, mensagem=mensagem, fonte=fonte)
        )

    def deixa_fora(self, valores: Mapping[str, Any]) -> None:
        for campo in ForaDosCamposOut.model_fields:
            if valor := valores.get(campo):
                self.fora[campo] = self.fora.get(campo, 0) + valor


def _legivel(quantidade: Fraction) -> str:
    """Em decimal quando 4 casas bastam; senão, como fração."""
    escala = quantidade * 10_000
    return (
        f"{Decimal(int(escala)).scaleb(-4).normalize():f}"
        if escala.denominator == 1
        else str(quantidade)
    )


def _quantidades(c: _Item) -> PartesDoItem | None:
    campo = "devolvida_dec" if c.pedido.devolvida_fracao is None else "devolvida_fracao"
    total = Fraction(c.pedido.original.qCom_dec)
    antes, agora = c.pedido.quantidade("ja_devolvida"), c.pedido.quantidade("devolvida")
    if agora == 0 or antes + agora > total:
        c.recusa(
            campo,
            "a soma das devoluções não passa da quantidade da nota original",
            esperado=f"maior que 0 e até {_legivel(max(total - antes, Fraction(0)))}",
            recebido=_legivel(agora),
        )
        return None
    partes = PartesDoItem(antes, antes + agora, total)
    if Decimal(partes.grupo({"qCom_dec": c.pedido.original.qCom_dec})["qCom_dec"]) == 0:
        c.recusa(
            campo,
            "a quantidade da nota tem 4 casas (MOC 7.0, Anexo I, I10), e esta parte não chega a 0,0001: junte com outra",
            esperado="0,0001 ou mais",
            recebido=_legivel(agora),
        )
        return None
    return partes


def _produto(c: _Item, partes: PartesDoItem, original: Mapping[str, Any]) -> dict[str, Any]:
    """Identificação, quantidade e valores. O desconto sai do valor do item, e por isso nunca passa dele."""
    saida = {k: v for k, v in original.items() if k not in {*SO_DA_ORIGEM, *TRIBUTOS, "comb"}}
    saida |= {
        "CFOP": c.pedido.CFOP,
        "qCom_dec": partes.grupo({"qCom_dec": original["qCom_dec"]})["qCom_dec"],
    }
    valor = partes.acumulado(original, "vProd_cents")
    saida["vProd_cents"] = valor.parte
    if desconto := original.get("vDesc_cents"):
        saida["vDesc_cents"] = proporcional(valor, desconto).parte
    saida |= {
        campo: partes.acumulado(original, campo).parte
        for campo in VALORES_DO_ITEM
        if campo in original
    }
    if "qTrib_dec" in original:
        saida |= partes.grupo({"qTrib_dec": original["qTrib_dec"]})
    quantidade = Decimal(saida["qCom_dec"])
    unitario = (
        Decimal(original["vUnCom_cents"])
        if "vUnCom_cents" in original
        else Decimal(original["vUnCom_dec"]) * 100
    )
    if not produto_confere(valor.parte, quantidade * unitario):
        # A quantidade sai com 4 casas, e o valor, da fração exata: o unitário é o valor dividido pela quantidade (MOC 7.0, Anexo
        # I, campo I10a).
        saida.pop("vUnCom_cents", None)
        saida["vUnCom_dec"] = f"{Decimal(valor.parte).scaleb(-2) / quantidade:.10f}"
    comb = original.get("comb")
    if comb is not None:
        # O encerrante é da bomba, na venda (379).
        saida["comb"] = partes.grupo({k: v for k, v in comb.items() if k != "encerrante"})
    return saida


def _codigo_do_icms(c: _Item, icms: Mapping[str, Any]) -> tuple[str, str] | None:
    """Campo e código do ICMS desta nota: o da loja ou, se couber no regime dela, o da nota original."""
    do_simples = c.crt in {"1", "4"}
    campo = "CSOSN" if do_simples else "CST"
    informados = {k: v for k in ("CSOSN", "CST") if (v := getattr(c.pedido.codigos, k))}
    if len(informados) > 1:
        c.recusa("codigos", "um código de ICMS por item", esperado=campo, recebido=informados)
        return None
    if informados:
        return next(iter(informados.items()))
    if icms.get(campo):
        return campo, icms[campo]
    if icms.get("CST") in CST_MONOFASICO:
        return "CST", icms["CST"]
    c.falta(
        f"codigos.{campo}",
        f"A nota original é de empresa de outro regime: falta o código do ICMS ({campo}) desta devolução. {CADASTRO}",
    )
    return None


def _icms(c: _Item, icms: Mapping[str, Any]) -> None:
    achado = _codigo_do_icms(c, icms)
    if achado is None:
        return
    campo, codigo = achado
    valores = {k: v for k, v in icms.items() if k not in {"CST", "CSOSN"}}
    if icms.get(campo) == codigo and not (c.compra and campo == "CSOSN"):
        c.saida["ICMS"] = {campo: codigo, **valores}
        return
    c.saida.pop("cBenef", None)
    if c.nota.destacar_icms and codigo != "900":
        c.recusa("codigos.CSOSN", "destacar_icms é do CSOSN 900", esperado="900", recebido=codigo)
        return
    grupo, _ = leiaute.escolher_grupo("det/imposto/ICMS", campo, codigo, ())
    if grupo is None:
        c.recusa(f"codigos.{campo}", "código fora da tabela", esperado=campo, recebido=codigo)
        return
    so_no_texto = c.compra and campo == "CSOSN" and not c.nota.destacar_icms
    aceitos = (
        {"orig"}
        if so_no_texto
        else {
            f.nome for f in leiaute.filhos(leiaute.elemento(f"det/imposto/ICMS/{grupo}").conteudo)
        }
    )
    levados = {k: v for k, v in valores.items() if k.rsplit("_", 1)[0] in aceitos}
    fora = {k: v for k, v in valores.items() if k not in levados}
    if fora.get("indDeduzDeson") == "1":
        c.recusa(
            f"codigos.{campo}",
            "o ICMS desonerado saiu do preço na nota original, e este código não o leva",
            esperado=icms.get("CST"),
            recebido=codigo,
        )
        return
    c.deixa_fora(fora)
    c.saida["ICMS"] = {campo: codigo, **levados}


def _contribuicoes(c: _Item, grupos: Mapping[str, Any]) -> None:
    leva = not c.compra or c.nota.destacar_pis_cofins
    for tributo in ("PIS", "COFINS"):
        st = grupos.get(f"{tributo}ST")
        if st is not None and leva:
            c.saida[f"{tributo}ST"] = st
        elif st is not None:
            c.deixa_fora({f"v{tributo}ST_cents": st.get(f"v{tributo}_cents")})
        grupo = grupos.get(tributo)
        if grupo is None:
            continue
        codigo = getattr(c.pedido.codigos, tributo) or (None if c.compra else grupo["CST"])
        valores = {k: v for k, v in grupo.items() if k != "CST"}
        if codigo is None:
            c.falta(
                f"codigos.{tributo}",
                f"Falta o código da situação tributária (CST) de {tributo} desta devolução: o da nota de compra é do "
                f"fornecedor. {CONTADOR}",
            )
            continue
        if not leva or codigo in PIS_SEM_VALOR:
            c.deixa_fora({f"v{tributo}_cents": valores.get(f"v{tributo}_cents")})
            valores = {}
        if not valores and codigo not in PIS_SEM_VALOR:
            valores = {"vBC_cents": 0, f"p{tributo}_ppm": 0, f"v{tributo}_cents": 0}
        c.saida[tributo] = {"CST": codigo, **valores}


def _ipi(c: _Item, partes: PartesDoItem, valores: Mapping[str, Any] | None) -> None:
    codigo = c.pedido.codigos.IPI
    if valores is None:
        if codigo is not None:
            c.recusa("codigos.IPI", "a nota original não tem IPI", esperado=None, recebido=codigo)
        return
    if codigo is not None:
        c.saida["IPI"] = {**valores, "CST": codigo}
    elif valores.get("vIPI_cents"):
        volta = (partes.quantidade.depois - partes.quantidade.antes) / partes.quantidade.total
        # `pDevol` tem duas casas: 1 centésimo por cento são 100 ppm.
        percentual = arredonda_par(Decimal(volta.numerator * 10_000) / volta.denominator) * 100
        c.saida["impostoDevol"] = {
            "pDevol_ppm": percentual,
            "IPI": {"vIPIDevol_cents": valores["vIPI_cents"]},
        }


def _ibs_cbs_da_origem_confere(c: _Item) -> None:
    """Antes de partir: a divisão lê dentro do grupo, e o `gIBSCBSMono` e o `gCredPresIBSZFM` são árvores livres no pedido."""
    ibscbs = c.pedido.original.IBSCBS
    if ibscbs is None:
        return
    erros = _Coletor()
    arvore = _modelo(ibscbs, f"itens[{c.n}].IBSCBS", erros) or {}
    alvo = leiaute.elemento("det/imposto/IBSCBS")
    _divergencias(leiaute.conferir(alvo, arvore, onde="IBSCBS"), erros)
    c.recusa_na_original(erros)
    estranhos = sorted(set(ibscbs.model_dump(exclude_none=True)) - IBS_CBS_TRATADOS)
    if ibscbs.gIBSCBS is not None and ibscbs.gIBSCBS.gTribCompraGov is not None:
        estranhos.append("gTribCompraGov")
    if estranhos:
        c.recusa(
            "original.IBSCBS",
            "grupo do IBS e da CBS que esta rota não devolve",
            esperado=sorted(IBS_CBS_TRATADOS),
            recebido=estranhos,
        )


def _mes_da_original(nota: TributosDaDevolucaoIn) -> date:
    """O `AAMM` da chave, já conferido por `_conferir_chave`."""
    return date(2000 + int(nota.chave_original[2:4]), int(nota.chave_original[4:6]), 1)


def _ibs_cbs(c: _Item, ibscbs: Mapping[str, Any] | None) -> None:
    if ibscbs is None:
        return
    origem = _mes_da_original(c.nota)
    devido = incidencia.ha_incidencia(c.nota.data_emissao)
    if devido and origem.year < 2027:
        c.avisa(
            "IBS_CBS_DE_TESTE_FORA",
            "a nota original é de antes de 2027, quando o IBS e a CBS eram só informados: a devolução sai sem o grupo",
            f"{NT_RTC}, UB12-10, exceção 1",
        )
        return
    classificacao = {k: v for k, v in ibscbs.items() if k in {"CST", "cClassTrib", "indDoacao"}}
    levados = {k: v for k, v in ibscbs.items() if k not in classificacao}
    if devido and not incidencia.ha_incidencia(origem):
        c.saida["IBSCBS"] = classificacao
        c.avisa(
            "IBS_CBS_SEM_INCIDENCIA_NA_ORIGEM",
            "na data da nota original o IBS e a CBS ainda não eram devidos: a devolução leva só a classificação",
            f"{incidencia.DOCUMENTO}; {NT_RTC}, UB13-30, exceção 1",
        )
        return
    if c.compra and c.crt != "3" and not c.nota.simples_regime_regular:
        if devido and levados:
            _ibs_cbs_fora(c, levados)
        levados = {}
    c.saida["IBSCBS"] = {**classificacao, **levados}


def _ibs_cbs_fora(c: _Item, levados: Mapping[str, Any]) -> None:
    g, mono = levados.get("gIBSCBS", {}), levados.get("gIBSCBSMono", {})
    do_g = {
        "vIBS_cents": g.get("vIBS_cents", 0),
        "vCBS_cents": g.get("gCBS", {}).get("vCBS_cents", 0),
    }
    c.deixa_fora(
        {
            f"v{tributo}_cents": do_g[f"v{tributo}_cents"]
            + mono.get(f"vTot{tributo}MonoItem_cents", 0)
            for tributo in ("IBS", "CBS")
        }
    )
    c.avisa(
        "IBS_CBS_DO_FORNECEDOR_FORA",
        "sem a opção pelo regime regular, a nota do Simples não leva o IBS e a CBS do fornecedor: saem no texto, e não no "
        "total. Nenhuma norma publicada diz como o Simples os devolve: confirme com o contador",
        f"sem fonte oficial; {NT_RTC}, UB13-30, exceções 1 e 2",
    )


def _conferir(c: _Item) -> None:
    """As regras da `/v2` sobre o item pronto."""
    erros = _Coletor()
    item = ItemV2In(**c.saida)
    det = _det(item, c.n, _conferir_produto(item, c.n, erros), erros)
    nota = c.nota
    ctx = regras.Contexto(
        modelo="55",
        crt=c.crt,
        uf_emitente=nota.uf_emitente,
        cnpj_emitente="",
        ide={
            "tpNF": "1" if c.compra else "0",
            "idDest": "1" if nota.uf_destino == nota.uf_emitente else "2",
            "finNFe": "4",
            "indFinal": nota.indFinal,
        },
        destinatario={"indIEDest": nota.indIEDest, "enderDest": {"UF": nota.uf_destino}},
        det=[det],
        nfref=({"refNFe": nota.chave_original},),
        transp={},
        pag={},
        inf_intermed=False,
        total_a_pagar=None,
        data_emissao=nota.data_emissao,
        hoje=nota.data_emissao,
    )
    regras.conferir_itens(ctx, erros.add)
    regras_cfop.conferir(ctx, nota.data_emissao, erros.add)
    regras_combustivel.conferir_codigos(ctx, erros.add)
    if item.IBSCBS is not None:
        rtc = rtc_nfe.ContextoNfe(
            modelo="55",
            crt=c.crt,
            fin_nfe="4",
            emissao=nota.data_emissao,
            homologacao=False,
            cmun_emit="",
            cmun_dest=None,
            chaves_referenciadas=(nota.chave_original,),
            tp_regime=_tp_regime(nota),
        )
        rtc_nfe.conferir_item(erros.add, c.n, item.IBSCBS, rtc, ncm=item.NCM)
    c.recusas += recusas_do_item(erros, c.n)
    c.det = det


def _guardar_o_cobrado(c: _Item, item_v2: dict[str, Any]) -> None:
    if item_v2 == c.saida:  # nada mudou de lugar: é o mesmo item, já conferido
        c.cobrado = item_v2, c.det or {}
        return
    erros = _Coletor()
    item = ItemV2In(**item_v2)
    det: dict[str, object] = {
        "prod": _prod(item, _conferir_produto(item, c.n, erros), erros, c.n),
        "imposto": _imposto(item, c.n, erros),
    }
    c.recusa_na_original(erros)
    c.cobrado = item_v2, det


def _tp_regime(nota: TributosDaDevolucaoIn) -> str | None:
    return "1" if nota.regime.crt in {"1", "2"} and nota.simples_regime_regular else None


def _calcular_item(
    nota: TributosDaDevolucaoIn,
    n: int,
    pedido: ItemDaDevolucaoIn,
    avisos: dict[str, AvisoDaVendaOut],
) -> _Item:
    c = _Item(nota, n, pedido, avisos)
    original = pedido.original.model_dump(exclude_none=True)
    for grupo, razao in NAO_TRATADOS.items():
        if grupo in original:
            c.recusa(f"original.{grupo}", razao, esperado=None, recebido="informado")
    if (pedido.original.vUnCom_cents is None) == (pedido.original.vUnCom_dec is None):
        c.recusa(
            "original.vUnCom",
            "informe um de vUnCom_cents ou vUnCom_dec",
            esperado="um",
            recebido=None,
        )
    if "ICMS" not in original:
        c.falta("original.ICMS", "Falta o ICMS do item na nota original. Está no XML dela.")
    _ibs_cbs_da_origem_confere(c)
    partes = _quantidades(c)
    if partes is None or c.recusas or c.pendencias:
        return c
    produto = _produto(c, partes, original)
    grupos = partes.grupo({tag: original[tag] for tag in TRIBUTOS if tag in original})
    c.saida = {**produto, **{tag: grupos[tag] for tag in ("ICMSUFDest", "IS") if tag in grupos}}
    _icms(c, grupos["ICMS"])
    _contribuicoes(c, grupos)
    _ipi(c, partes, grupos.get("IPI"))
    _ibs_cbs(c, grupos.get("IBSCBS"))
    if not c.pendencias and not c.recusas:
        _conferir(c)
        _guardar_o_cobrado(c, {**produto, **grupos})
    return c


def _reais(cents: int) -> str:
    inteiro, centavos = divmod(cents, 100)
    return f"R$ {inteiro:,}".replace(",", ".") + f",{centavos:02d}"


NO_TEXTO: Final = (
    ("vBC_cents", "base de cálculo do ICMS"),
    ("vICMS_cents", "ICMS"),
    ("vFCP_cents", "FCP"),
    ("vBCST_cents", "base do ICMS-ST"),
    ("vICMSST_cents", "ICMS-ST"),
    ("vFCPST_cents", "FCP-ST"),
    ("vICMSMonoReten_cents", "ICMS monofásico retido"),
    ("vPISST_cents", "PIS-ST"),
    ("vCOFINSST_cents", "COFINS-ST"),
    ("vIBS_cents", "IBS"),
    ("vCBS_cents", "CBS"),
)


def _texto(nota: TributosDaDevolucaoIn, fora: Mapping[str, int]) -> str | None:
    """Base, imposto e número da nota de compra, como manda o art. 59, § 7º, da Resolução CGSN 140/2018."""
    partes = [f"{rotulo} {_reais(fora[campo])}" for campo, rotulo in NO_TEXTO if fora.get(campo)]
    if not partes:
        return None
    chave = nota.chave_original
    documento, serie, numero = DOCUMENTOS[modelo_da_chave(chave)]
    return (
        f"Devolução referente {documento} {int(chave[numero])}, série {int(chave[serie])}, chave {chave}: "
        f"{'; '.join(partes)}."
    )


def _avisos_da_nota(
    nota: TributosDaDevolucaoIn,
    fora: Mapping[str, int],
    fora_do_total: int,
    avisos: dict[str, AvisoDaVendaOut],
) -> None:
    def avisa(codigo: str, mensagem: str, fonte: str) -> None:
        avisos[codigo] = AvisoDaVendaOut(codigo=codigo, mensagem=mensagem, fonte=fonte)

    if nota.tipo == "venda" and any(
        not (i.codigos.PIS and i.codigos.COFINS) for i in nota.itens if i.original.PIS is not None
    ):
        avisa(
            "CODIGOS_DA_NOTA_ORIGINAL",
            "sem código informado, o PIS e a COFINS levam o CST da venda, e esta nota é de entrada: confirme com o contador",
            "MOC 7.0, Anexo I, grupos Q e S: nenhuma regra confere o CST com a operação",
        )
    if any(
        fora.get(campo) for campo in ("vICMS_cents", "vICMSST_cents", "vFCP_cents", "vFCPST_cents")
    ):
        avisa(
            "ICMS_SO_NO_TEXTO",
            "o ICMS da nota original sai em infCpl, e não nos campos do item. Há Estado que pede nos campos: nesse caso, use o "
            "CSOSN 900 com destacar_icms. Quem confirma é o contador",
            CGSN_59,
        )
    if fora_do_total:
        avisa(
            "TOTAL_MENOR_QUE_O_DA_ORIGINAL",
            f"{_reais(fora_do_total)} cobrados por fora na nota original não estão no total desta: combine o acerto com o "
            "fornecedor",
            "MOC 7.0, Anexo I, W16-10",
        )


def _conferir_chave(nota: TributosDaDevolucaoIn) -> None:
    """O que a SEFAZ confere na chave referenciada (MOC 7.0, Anexo I, BA02-10 a BA02-34), e que a venda não é depois da
    devolução."""
    chave = nota.chave_original
    aamm = chave[2:6]
    regras_da_chave = (
        (chave_valida(chave), "o dígito não confere (547)"),
        (codigo_existe(chave[:2]), "o código do Estado não existe (522)"),
        (
            "01" <= aamm[2:] <= "12" and "0601" <= aamm <= f"{nota.data_emissao:%y%m}",
            "o ano e o mês não existem ou são depois da devolução (524)",
        ),
        (modelo_da_chave(chave) in DOCUMENTOS, "não é de NF-e, NFC-e nem CF-e (679)"),
    )
    if erro := next((texto for confere, texto in regras_da_chave if not confere), None):
        raise ErroDeEntrada("CHAVE_INVALIDA", f"chave_original: {erro}")


def calcular(nota: TributosDaDevolucaoIn) -> DevolucaoCalculada:
    _conferir_chave(nota)
    avisos: dict[str, AvisoDaVendaOut] = {}
    itens = [_calcular_item(nota, n, item, avisos) for n, item in enumerate(nota.itens, start=1)]
    abertos = [c for c in itens if c.pendencias or c.recusas]
    fora: dict[str, int] = {}
    for c in itens:
        for campo, valor in c.fora.items():
            fora[campo] = fora.get(campo, 0) + valor
    pronta = None if abertos else _fechar(nota, itens, fora)
    cobrado = _cobrado(nota, itens) if pronta else None
    fora_do_total = cobrado - pronta[2] if pronta and cobrado is not None else 0
    _avisos_da_nota(nota, fora, fora_do_total, avisos)
    return DevolucaoCalculada(
        situacao=situacao_de(bool(abertos), any(c.recusas for c in abertos)),
        crt=nota.regime.crt,
        v2=pronta[0] if pronta else None,
        valor_da_nota_cents=pronta[2] if pronta else None,
        valor_a_devolver_cents=cobrado,
        acrescimos=pronta[1] if pronta else None,
        fora_dos_campos=ForaDosCamposOut(**fora),
        itens=tuple(
            ItemDevolvido(
                item=c.n,
                situacao=situacao_de(bool(c.pendencias or c.recusas), bool(c.recusas)),
                v2=None if c.pendencias or c.recusas else c.saida,
                pendencias=tuple(c.pendencias),
                recusas=tuple(c.recusas),
            )
            for c in itens
        ),
        avisos=tuple(avisos.values()),
    )


def _cobrado(nota: TributosDaDevolucaoIn, itens: Sequence[_Item]) -> int:
    """O dinheiro desta parte: o total que ela teve na nota original, pela soma da emissão na data da original."""
    _, _, valor = somar([c.cobrado for c in itens if c.cobrado is not None], _mes_da_original(nota))
    return valor


def _fechar(
    nota: TributosDaDevolucaoIn, itens: Sequence[_Item], fora: Mapping[str, int]
) -> tuple[ProntoParaDevolverOut, AcrescimosOut, int]:
    total, acrescimos, valor = somar(
        [(c.saida, c.det) for c in itens if c.det is not None], nota.data_emissao
    )
    emitente = {"crt": nota.regime.crt}
    if (tp_regime := _tp_regime(nota)) is not None:
        emitente["tpRegimeIBSCBS"] = tp_regime
    return (
        ProntoParaDevolverOut(
            finNFe="4",
            tpNF="1" if nota.tipo == "compra" else "0",
            NFref=[{"refNFe": nota.chave_original}],
            emitente=emitente,
            itens=[c.saida for c in itens],
            total=total,
            pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
            infCpl=_texto(nota, fora),
            calculo=CalculoIn(
                id=hash_canonico(
                    {"motor": MOTOR, "pedido": nota.model_dump(mode="json", exclude_none=True)}
                ),
                motor=MOTOR,
                arredondamento=ARREDONDAMENTO,
            ),
        ),
        acrescimos,
        valor,
    )


__all__ = ["MOTOR", "DevolucaoCalculada", "calcular"]
