"""Regras de validação do MOC conferíveis sem a autoridade (ONB-013, itens 3 e 4), sobre a árvore pronta.

Cada recusa cita a regra: `MOC 7.0, Anexo I, <campo-seq> (<código>)` — ou a NT que a criou/alterou. Só entram
regras que dependem apenas do próprio documento. Ficam de fora (e estão relatadas na entrega) as que pedem
tabela externa que o repositório não versiona (tabela de benefício fiscal por UF, alíquotas de FCP por UF, tabela
de indicadores de CST do IBS/CBS) e as que dependem do banco da SEFAZ (NF-e referenciada existente, duplicidade).
As que usam a Tabela CFOP (existência, vigência, `indRetor`/`indRemes`/`indDevol`) estão em `regras_cfop.py`.

Aritmética (`TRIBUTO_INCONSISTENTE`): onde o leiaute define valor = base x alíquota, `v ==
arredonda_par(base x alíquota)` em centavos (ABNT NBR 5891, `nbr5891-half-even-v1`, ONB-013 item 3). Grupos sem
essa fórmula (ICMS-ST com MVA, desonerado, crédito do Simples, IBS/CBS com redução e diferimento) não são
conferidos aritmeticamente, só pelo XSD. Na devolução (`finNFe` 4), a conta do item tem folga
(`TOLERANCIA_DEVOLUCAO` e `TOLERANCIA_IPI_DEVOLUCAO`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal

from app.core.catalogo_erros import CodigoErro
from app.nfe.totais import caminho, grupo_unico
from app.nfe.vigencias import PIS_COFINS_DISPENSADOS
from app.rtc.pagamento import MEIOS_DE_PAGAMENTO
from notasbr.cadastros import cnpj_valido, cpf_valido
from notasbr.chave import chave_valida, cnpj_da_chave

Arvore = Mapping[str, object]
MOC = "MOC 7.0, Anexo I"
#: DANFE Simplificado Tipo 2 (`tpImp` 6): a NF-e passa pelas mesmas condições da NFC-e.
NT_TIPO_2 = "NT 2026.002 v1.11"
#: N12-40, N12-44, N12a-40 e N12a-44 (NT 2026.002 v1.11, que acrescentou o 5910): CFOP por situação tributária.
CFOP_NFCE_TRIBUTADA = frozenset({"5101", "5102", "5103", "5104", "5115", "5910"})
CFOP_NFCE_ST = frozenset({"5405", "5656", "5667", "5910"})
#: I08-150 (725): a lista inteira da NFC-e. Vale sozinha para o CST 61, que a N12-40 e a N12-44 não citam.
CFOP_NFCE = CFOP_NFCE_TRIBUTADA | CFOP_NFCE_ST | {"5933"}
#: Observações da I08-150, da N12-40 e da N12a-40: CFOP que "poderá ser permitido" na UF, por CST ou CSOSN.
CFOP_NFCE_DA_UF = {
    ("RS", "90"): "5949",
    ("RS", "900"): "5949",
    ("CE", "90"): "5405",
    ("CE", "900"): "5405",
    ("SP", "40"): "5949",
    ("SP", "900"): "5949",
}
#: B25b-40 (321): CFOP dispensados de documento referenciado na devolução.
CFOP_DEVOLUCAO_SEM_REFERENCIA = frozenset({"1201", "1202", "1410", "1411", "5921", "6921"})
#: I08-110 a I08-140: CFOP de importação dispensados de DI (525) e de IPI/II (597, 599).
CFOP_IMPORTACAO_SEM_DI = frozenset({"3201", "3202", "3503", "3553"})
CFOP_IMPORTACAO_SEM_IPI_II = frozenset({"3201", "3202", "3211", "3503", "3553"})
#: NT 2023.004 v1.20 (963): meios de pagamento que aceitam o grupo `card`.
TPAG_COM_CARTAO = frozenset({"03", "04", "10", "11", "12", "13", "15", "17", "18"})
#: NT 2023.004 v1.20 (391): meios que exigem `card` na NFC-e.
TPAG_EXIGE_CARTAO = frozenset({"03", "04", "17"})
#: O09-10 (388): faixa de `cEnq` por CST do IPI não tributado.
FAIXA_CENQ = {
    "02": (301, 399),
    "52": (301, 399),
    "04": (1, 99),
    "54": (1, 99),
    "05": (101, 199),
    "55": (101, 199),
}


@dataclass(frozen=True, slots=True)
class Contexto:
    modelo: str
    crt: str
    uf_emitente: str
    #: Emitente como na chave de acesso: CNPJ, ou CPF com zeros à esquerda até 14 posições (NT 2018.001, 2.1).
    cnpj_emitente: str
    ide: Mapping[str, str]
    #: `None` = sem destinatário (NFC-e de consumidor não identificado).
    destinatario: Arvore | None
    det: Sequence[Arvore]
    nfref: Sequence[Arvore]
    transp: Arvore
    pag: Arvore
    inf_intermed: bool
    #: Total que os pagamentos têm de fechar: `vNFTot` quando ele vai no XML, senão `vNF` (YA03 e YA09, NT 2025.002-RTC
    #: v1.61, em produção desde 14/12/2026). Os dois já somados pelo motor (`app.nfe.totais`). `None`: o total da nota já
    #: foi recusado (`vItem` ou `vNFTot` errado), e comparar o pagamento com ele só esconderia a causa.
    total_a_pagar: Decimal | None
    #: Data da emissão em Brasília (`app.nfe.vigencias`).
    data_emissao: date
    #: Hoje em Brasília: a Y09-50 conta da "data atual", não da emissão.
    hoje: date
    #: `gCompraGov/tpOperGov`; `None`: nota sem compra governamental.
    tp_oper_gov: str | None = None
    cobr: Arvore | None = None
    gpgtovinc: Arvore | None = None
    entrega: Arvore | None = None
    aut_xml: Sequence[Arvore] = ()
    compra: Arvore | None = None

    @property
    def uf_entrega(self) -> str | None:
        """`entrega/UF`; `None` sem local de entrega."""
        return None if self.entrega is None else _texto(self.entrega.get("UF"))

    @property
    def tipo_2(self) -> bool:
        """NF-e com DANFE Simplificado Tipo 2 (Ajuste SINIEF 13/2026)."""
        return self.modelo == "55" and self.ide.get("tpImp") == "6"


Registrar = Callable[..., None]


def _regra(
    registrar: Registrar,
    regra: str,
    *,
    tag: str,
    recebido: object,
    item: int | None = None,
    esperado: object = "ausente",
) -> None:
    detalhe: dict[str, object] = {
        "tag": tag,
        "regra": regra,
        "esperado": esperado,
        "recebido": recebido,
    }
    if item is not None:
        detalhe = {"item": item, **detalhe}
    registrar(CodigoErro.REGRA_LEIAUTE, **detalhe)


def _dec(valor: object) -> Decimal:
    """Valor numérico da árvore (ausente ou texto conta como zero nas comparações)."""
    return valor if isinstance(valor, Decimal) else Decimal(0)


def _texto(valor: object) -> str:
    return "" if valor is None else str(valor)


def referencias_do_item(det: object) -> list[Arvore]:
    """`det/DFeReferenciado`: os documentos referenciados pelo item."""
    return _lista(caminho(det, "DFeReferenciado"))


def _icms(det: Arvore) -> tuple[str | None, Arvore | None]:
    grupo = caminho(det, "imposto", "ICMS")
    if not isinstance(grupo, Mapping) or not grupo:
        return None, None
    nome = next(iter(grupo))
    return nome, grupo_unico(caminho(det, "imposto"), "ICMS")


def _cfop(det: Arvore) -> str:
    return _texto(caminho(det, "prod", "CFOP"))


def _documento_valido(documento: str) -> bool:
    return cpf_valido(documento) if len(documento) == 11 else cnpj_valido(documento)


# ----------------------------------------------------------------------------------- NFC-e (modelo 65)

#: Grupos do item proibidos na NFC-e (tag no `imposto`, regra).
PROIBIDOS_NFCE = (
    ("ICMSUFDest", "NA01-20 (807): NFC-e com grupo de ICMS para a UF de destino"),
    ("IPI", "O01-10 (742): NFC-e com grupo do IPI"),
    ("II", "P01 (743): NFC-e com grupo do II"),
    ("PISST", "R01 (746): NFC-e com grupo do PIS-ST"),
    ("COFINSST", "T01 (749): NFC-e com grupo da COFINS-ST"),
)
TRANSP_PROIBIDO_NFCE = (
    ("retTransp", "755: NFC-e com dados de Retenção do ICMS no Transporte"),
    ("veicTransp", "756: NFC-e com dados do veículo de Transporte"),
    ("reboque", "757: NFC-e com dados de Reboque do veículo de Transporte"),
    ("vagao", "758: NFC-e com dados do Vagão de Transporte"),
    ("balsa", "759: NFC-e com dados da Balsa de Transporte"),
)
IDE_NFCE = (
    ("tpNF", lambda v: v != "0", "B11 (706): NFC-e para operação de entrada (tpNF=0)"),
    (
        "idDest",
        lambda v: v == "1",
        "B11a (707): NFC-e para operação interestadual ou com o exterior",
    ),
    ("finNFe", lambda v: v == "1", "B25 (715): NFC-e com finalidade diferente de normal"),
    (
        "indFinal",
        lambda v: v != "0",
        "B25a (716): NFC-e em operação não destinada a consumidor final",
    ),
    ("indPres", lambda v: v in {"1", "4", "5"}, "B25b-20 (717): NFC-e em operação não presencial"),
)


def _nfce_item(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    for tag, texto in PROIBIDOS_NFCE:
        if caminho(det, "imposto", tag) is not None:
            _regra(registrar, f"{MOC}, {texto}", item=n, tag=tag, recebido="informado")
    if caminho(det, "impostoDevol") is not None:
        _regra(
            registrar,
            f"{MOC}, UA01-20 (390): NFC-e com grupo de devolução de tributos",
            item=n,
            tag="impostoDevol",
            recebido="informado",
        )
    if caminho(det, "prod", "indTot") == "0":
        _regra(
            registrar,
            f"{MOC}, I17b-10 (774): NFC-e com indicador de item não participante do total",
            item=n,
            tag="indTot",
            recebido="0",
            esperado="1",
        )
    nome, icms = _icms(det)
    if nome is None:
        return
    if nome in {"ICMSPart", "ICMSST"}:
        texto = (
            "741: NFC-e com Partilha de ICMS"
            if nome == "ICMSPart"
            else "740: NFC-e com Repasse de ICMS-ST"
        )
        _regra(registrar, f"{MOC}, {texto}", item=n, tag=f"ICMS/{nome}", recebido="informado")
        return
    cst = _texto(caminho(icms, "CST"))
    csosn = _texto(caminho(icms, "CSOSN"))
    tem_st = caminho(icms, "modBCST") is not None
    cfop = _cfop(det)
    if cst:
        if cst not in {"00", "20", "40", "41", "60", "61", "90"}:
            _regra(
                registrar,
                f"{MOC}, N12-30 (766): NFC-e com CST diferente de 00, 20, 40, 41, 60, 61 (90 a critério da UF)",
                item=n,
                tag="ICMS/CST",
                recebido=cst,
                esperado=["00", "20", "40", "41", "60", "61", "90"],
            )
            return
        if cst == "90" and tem_st:
            _regra(
                registrar,
                f"{MOC}, N12-34 (381): NFC-e com CST=90 informando ICMS-ST",
                item=n,
                tag="ICMS/modBCST",
                recebido="informado",
            )
        permitido = {"60": CFOP_NFCE_ST, "61": CFOP_NFCE}.get(cst, CFOP_NFCE_TRIBUTADA)
    else:
        if csosn not in {"102", "103", "300", "400", "500", "900"}:
            _regra(
                registrar,
                f"{MOC}, N12a-20: NFC-e com CSOSN diferente de 102, 103, 300, 400, 500 (900 a critério da UF)",
                item=n,
                tag="ICMS/CSOSN",
                recebido=csosn,
                esperado=["102", "103", "300", "400", "500", "900"],
            )
            return
        if csosn == "900" and tem_st:
            _regra(
                registrar,
                f"{MOC}, N12a-50 (386): NFC-e com CSOSN=900 informando ICMS-ST",
                item=n,
                tag="ICMS/modBCST",
                recebido="informado",
            )
        permitido = CFOP_NFCE_ST if csosn == "500" else CFOP_NFCE_TRIBUTADA
    da_uf = CFOP_NFCE_DA_UF.get((ctx.uf_emitente, cst or csosn))
    if cfop not in permitido and cfop != da_uf:
        _regra(
            registrar,
            f"{MOC}, I08-150 (725): CFOP inválido na NFC-e"
            if cst == "61"
            else f"{MOC}, N12-40/N12-50 (382): CFOP não permitido para o CST/CSOSN na NFC-e",
            item=n,
            tag="CFOP",
            recebido=cfop,
            esperado=sorted(permitido),
        )


def _venda_a_consumidor(ctx: Contexto, registrar: Registrar) -> None:
    """O que vale na NFC-e e, pela NT 2026.002 v1.11, também na NF-e com DANFE Simplificado Tipo 2 (`tpImp` 6)."""
    for tag, aceito, texto in IDE_NFCE:
        valor = ctx.ide[tag]
        if not aceito(valor):
            _regra(registrar, f"{MOC}, {texto}", tag=tag, recebido=valor)
    if ctx.nfref:
        _regra(
            registrar,
            f"{MOC}, BA01-10 (708): NFC-e não pode referenciar documento fiscal",
            tag="NFref",
            recebido=len(ctx.nfref),
        )
    if ctx.transp.get("modFrete") != "9" and ctx.ide["indPres"] != "4":
        _regra(
            registrar,
            f"{MOC}, X02-10 (753): NFC-e com frete e não é entrega a domicílio",
            tag="transp/modFrete",
            recebido=ctx.transp.get("modFrete"),
            esperado="9",
        )
    for tag, texto in TRANSP_PROIBIDO_NFCE:
        if tag in ctx.transp:
            _regra(registrar, f"{MOC}, X ({texto})", tag=f"transp/{tag}", recebido="informado")
    for n, det in enumerate(ctx.det, start=1):
        _nfce_item(ctx, n, det, registrar)


def _nfce(ctx: Contexto, registrar: Registrar) -> None:
    _venda_a_consumidor(ctx, registrar)
    entrega = ctx.ide["indPres"] == "4"
    if entrega and ctx.destinatario is None:
        _regra(
            registrar,
            f"{MOC}, E02-20 (787): NFC-e de entrega a domicílio sem destinatário",
            tag="dest",
            recebido=None,
            esperado="informado",
        )
    elif entrega and caminho(ctx.destinatario, "enderDest") is None:
        _regra(
            registrar,
            f"{MOC}, E05 (788): NFC-e de entrega a domicílio sem endereço do destinatário",
            tag="dest/enderDest",
            recebido=None,
            esperado="informado",
        )
    if caminho(ctx.destinatario, "IE") is not None:
        _regra(
            registrar,
            f"{MOC}, E17 (729): NFC-e com informação da IE do destinatário",
            tag="dest/IE",
            recebido="informado",
            esperado="ausente",
        )
    if ctx.destinatario is not None and caminho(ctx.destinatario, "indIEDest") != "9":
        _regra(
            registrar,
            f"{MOC}, E16a-10 (789): NFC-e para destinatário contribuinte de ICMS",
            tag="dest/indIEDest",
            recebido=caminho(ctx.destinatario, "indIEDest"),
            esperado="9",
        )
    for indice, det_pag in enumerate(_det_pag(ctx), start=1):
        t_pag = _texto(det_pag.get("tPag"))
        proibido = {
            "14": "857: Duplicata Mercantil",
            "90": "899: Sem Pagamento",
            "99": "436: 99-Outros",
        }
        if t_pag in proibido:
            _regra(
                registrar,
                f"{MOC}, YA02 ({proibido[t_pag]} como meio de pagamento na NFC-e)",
                tag=f"pag/detPag[{indice}]/tPag",
                recebido=t_pag,
            )
        if t_pag in TPAG_EXIGE_CARTAO and "card" not in det_pag:
            _regra(
                registrar,
                "NT 2023.004 v1.20, YA (391): pagamento por cartão ou PIX sem o grupo card",
                tag=f"pag/detPag[{indice}]/card",
                recebido=None,
                esperado="informado",
            )


# ----------------------------------------------------------------------------------- NF-e (modelo 55)


def _nfe_documento(ctx: Contexto, registrar: Registrar) -> None:
    ide = ctx.ide
    dest = ctx.destinatario
    if dest is None:
        _regra(
            registrar,
            f"{MOC}, E01-20 (719): NF-e sem a identificação do destinatário",
            tag="dest",
            recebido=None,
            esperado="informado",
        )
    else:
        if caminho(dest, "xNome") is None:
            _regra(
                registrar,
                f"{MOC}, E04 (724): NF-e sem o nome do destinatário",
                tag="dest/xNome",
                recebido=None,
                esperado="informado",
            )
        if caminho(dest, "enderDest") is None:
            _regra(
                registrar,
                f"{MOC}, E05 (726): NF-e sem endereço do destinatário",
                tag="dest/enderDest",
                recebido=None,
                esperado="informado",
            )
        _uf_x_id_dest(ctx, dest, registrar)
        _ie_do_destinatario(ctx, dest, registrar)
        estrangeiro = "idEstrangeiro" in dest
        if ide["idDest"] == "3" and not estrangeiro and not _sem_id_estrangeiro(ctx, dest):
            _regra(
                registrar,
                f"{MOC}, E03a (720): operação com exterior deve informar idEstrangeiro",
                tag="dest/idEstrangeiro",
                recebido=None,
                esperado="informado",
            )
        if ide["idDest"] != "3" and estrangeiro and ide["indFinal"] != "1":
            _regra(
                registrar,
                f"{MOC}, E03a (721): idEstrangeiro fora de operação com exterior ou consumidor final",
                tag="dest/idEstrangeiro",
                recebido="informado",
            )
    if ide["indPres"] == "4" and not ctx.tipo_2:
        _regra(
            registrar,
            f"{MOC}, B25b (794): NF-e com indicativo de NFC-e com entrega a domicílio",
            tag="indPres",
            recebido="4",
        )
    sem_nota = not any("refNFe" in r or "refNF" in r for r in ctx.nfref)
    if ide["indPres"] == "5" and sem_nota and not ctx.tipo_2:
        _regra(
            registrar,
            f"{MOC}, B25b (864): operação presencial fora do estabelecimento sem NF referenciada",
            tag="NFref",
            recebido=None,
            esperado="refNFe",
        )
    if ide["idDest"] == "2" and ("veicTransp" in ctx.transp or "reboque" in ctx.transp):
        _regra(
            registrar,
            f"{MOC}, X03-20 (868): operação interestadual com grupos veículo/reboque",
            tag="transp/veicTransp",
            recebido="informado",
        )
    _finalidade(ctx, registrar)


#: Produtos da ANP que não são derivados de petróleo (508, 694 e 695): biocombustíveis e gás natural.
ANP_FORA_DO_PETROLEO = frozenset(
    {
        "820101001", "820101010", "810102001", "810102004", "810102002", "810102003", "810101002", "810101001",
        "810101003", "220101003", "220101004", "220101002", "220101001", "220101005", "220101006", "560101001",
    }
)  # fmt: skip


def derivado_de_petroleo(det: Arvore) -> bool:
    produto = caminho(det, "prod", "comb", "cProdANP")
    return produto is not None and produto not in ANP_FORA_DO_PETROLEO


def _uf_de_consumo(det: Arvore) -> object | None:
    return caminho(det, "prod", "comb", "UFCons")


def _combustivel_ao_exterior(ctx: Contexto) -> bool:
    """Exceção 1 da E03a-10 e da E16a-20 (NT 2022.002 v1.30a, p. 12): abastecimento equiparado à exportação."""
    return any(_cfop(det) == "7667" and _uf_de_consumo(det) == "EX" for det in ctx.det)


def _exportacao_sem_destino_no_exterior(ctx: Contexto) -> bool:
    """Exceção 2 da E03a-10 e da E16a-20 (NT 2022.002 v1.30a, p. 12)."""
    return any(_cfop(det) in {"7501", "7552"} for det in ctx.det)


def _sem_id_estrangeiro(ctx: Contexto, dest: Arvore) -> bool:
    if _exportacao_sem_destino_no_exterior(ctx):
        return True
    brasileiro = "CNPJ" in dest and caminho(dest, "enderDest", "cPais") == "1058"
    return brasileiro and _combustivel_ao_exterior(ctx)


def _ie_do_destinatario(ctx: Contexto, dest: Arvore, registrar: Registrar) -> None:
    """E16a/E17 (696, 728, 790, 791): o que o `indIEDest` pede da NF-e."""
    indicador = caminho(dest, "indIEDest")
    tem_ie = caminho(dest, "IE") is not None
    if indicador == "1" and not tem_ie:
        _regra(
            registrar,
            f"{MOC}, E17 (728): NF-e sem informação da IE do destinatário",
            tag="dest/IE",
            recebido=None,
            esperado="informado",
        )
    if indicador == "2" and tem_ie:
        _regra(
            registrar,
            f"{MOC}, E17 (791): destinatário isento de IE com a informação da IE",
            tag="dest/IE",
            recebido="informado",
            esperado="ausente",
        )
    dispensado = _combustivel_ao_exterior(ctx) or _exportacao_sem_destino_no_exterior(ctx)
    if ctx.ide["idDest"] == "3" and indicador != "9" and not dispensado:
        _regra(
            registrar,
            f"{MOC}, E16a (790): operação com exterior para destinatário contribuinte de ICMS",
            tag="dest/indIEDest",
            recebido=indicador,
            esperado="9",
        )
    saida_no_pais = ctx.ide["tpNF"] == "1" and ctx.ide["idDest"] != "3"
    if saida_no_pais and indicador == "9" and ctx.ide["indFinal"] != "1":
        _regra(
            registrar,
            f"{MOC}, E16a-40 (696)",
            tag="indFinal",
            recebido=ctx.ide["indFinal"],
            esperado="1",
        )


def _uf_x_id_dest(ctx: Contexto, dest: Arvore, registrar: Registrar) -> None:
    """E12/E14 (772, 773) para NF-e de saída, sem o grupo de retirada (não montado).

    A UF de consumo do combustível (`UFCons`) de um item basta para a exceção da nota (MOC 7.0, Anexo I, p. 84), assim
    como a UF do local de entrega: diferente da do emitente na 772, igual a ela na 773.
    """
    uf_dest = caminho(dest, "enderDest", "UF")
    if ctx.ide["tpNF"] != "1" or uf_dest is None:
        return
    mesma_uf = uf_dest == ctx.uf_emitente
    documento = caminho(dest, "CNPJ") or caminho(dest, "CPF")
    de_consumo = {uf for det in ctx.det if (uf := _uf_de_consumo(det)) is not None}
    if (
        ctx.ide["idDest"] == "2"
        and mesma_uf
        and _texto(documento).zfill(14) != ctx.cnpj_emitente
        and de_consumo <= {ctx.uf_emitente}
        and ctx.uf_entrega in (None, ctx.uf_emitente)
    ):
        _regra(
            registrar,
            f"{MOC}, E12 (772): operação interestadual e UF de destino igual à UF do emitente",
            tag="idDest",
            recebido="2",
        )
    if (
        ctx.ide["idDest"] == "1"
        and not mesma_uf
        and ctx.ide["indFinal"] == "0"
        and ctx.uf_emitente not in de_consumo
        and ctx.uf_entrega != ctx.uf_emitente
    ):
        _regra(
            registrar,
            f"{MOC}, E12 (773): operação interna e UF de destino difere da UF do emitente",
            tag="idDest",
            recebido="1",
        )


def _devolucao_sem_referencia(ctx: Contexto, registrar: Registrar) -> None:
    """321: sem `NFref`, a devolução referencia o documento em cada item (NT 2025.002-RTC v1.62, VC01-50)."""
    sem_exigencia = [_cfop(d) in CFOP_DEVOLUCAO_SEM_REFERENCIA for d in ctx.det]
    referenciados = [bool(referencias_do_item(d)) for d in ctx.det]
    if not any(referenciados):
        if not any(sem_exigencia):
            _regra(
                registrar,
                f"{MOC}, B25 (321): NF-e de devolução de mercadoria não possui documento referenciado",
                tag="NFref",
                recebido=None,
                esperado="informado",
            )
        return
    for n, (tem, dispensa) in enumerate(zip(referenciados, sem_exigencia, strict=True), start=1):
        if not tem and not dispensa:
            _regra(
                registrar,
                "NT 2025.002-RTC v1.62, VC01-50 (321): item da devolução sem documento referenciado",
                item=n,
                tag="DFeReferenciado",
                recebido=None,
                esperado="informado",
            )


def _finalidade(ctx: Contexto, registrar: Registrar) -> None:
    fin = ctx.ide["finNFe"]
    refs = ctx.nfref
    if fin == "2":
        if len(refs) != 1:
            texto = (
                "254: NF-e complementar não possui NF referenciada"
                if not refs
                else ("255: NF-e complementar possui mais de uma NF referenciada")
            )
            _regra(registrar, f"{MOC}, B25 ({texto})", tag="NFref", recebido=len(refs), esperado=1)
        for ref in refs:
            chave = _texto(ref.get("refNFe"))
            if chave and cnpj_da_chave(chave) != ctx.cnpj_emitente:
                _regra(
                    registrar,
                    f"{MOC}, B25 (269): emitente da NF complementar difere do emitente da NF referenciada",
                    tag="NFref/refNFe",
                    recebido=cnpj_da_chave(chave),
                    esperado=ctx.cnpj_emitente,
                )
    if fin == "4" and not refs:
        _devolucao_sem_referencia(ctx, registrar)
    if fin == "4" and len(refs) > 1:
        _regra(
            registrar,
            "NT 2025.002-RTC v1.62, B25-40 (255): NF-e de devolução possui mais de uma NF referenciada",
            tag="NFref",
            recebido=len(refs),
            esperado=1,
        )
    for indice, det_pag in enumerate(_det_pag(ctx), start=1):
        if fin in {"3", "4"} and det_pag.get("tPag") != "90":
            _regra(
                registrar,
                f"{MOC}, YA02 (871): NF-e de ajuste ou devolução deve usar tPag=90 (Sem Pagamento)",
                tag=f"pag/detPag[{indice}]/tPag",
                recebido=det_pag.get("tPag"),
                esperado="90",
            )


#: NT 2024.003 v1.10, p. 9 e 10, que traz o texto vigente da N12a-70 (600).
NT_NAO_CONTRIBUINTE = "NT 2024.003 v1.10"
CSOSN_NAO_CONTRIBUINTE = frozenset({"102", "103", "300", "400", "500"})
#: Exceção 2: conserto ou reparo e remessa para demonstração dentro do Estado.
CFOP_LIVRE_DE_CSOSN = frozenset({"5912", "5913", "5915", "5916", "6915", "6916"})
#: Exceções do MEI com CSOSN 900: a 4 (remessa, a critério da UF: vira aviso) e a 5.
CFOP_MEI_REMESSA_DA_UF = frozenset({"5904", "6904"})
CFOP_MEI_IMOBILIZADO = frozenset({"5551", "6551"})


def _csosn_do_nao_contribuinte(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    """N12a-70 (600). A exceção 3 (emissão anterior a 01/07/2016) não se alcança no leiaute 4.00."""
    _, icms = _icms(det)
    csosn = _texto(caminho(icms, "CSOSN"))
    if (
        not csosn
        or csosn in CSOSN_NAO_CONTRIBUINTE
        or ctx.ide["tpNF"] != "1"
        or caminho(ctx.destinatario, "indIEDest") != "9"
        or _cfop(det) in CFOP_LIVRE_DE_CSOSN
        or (
            ctx.crt == "4"
            and csosn == "900"
            and _cfop(det) in CFOP_MEI_REMESSA_DA_UF | CFOP_MEI_IMOBILIZADO
        )
    ):
        return
    _regra(
        registrar,
        f"{MOC}, N12a-70 (600; {NT_NAO_CONTRIBUINTE})",
        item=n,
        tag="CSOSN",
        recebido=csosn,
        esperado=sorted(CSOSN_NAO_CONTRIBUINTE),
    )


def _nfe_item(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    imposto = caminho(det, "imposto")
    for tag, regra in (
        ("PIS", "Q01 (745): NF-e sem grupo do PIS"),
        ("COFINS", "S01 (748): NF-e sem grupo da COFINS"),
    ):
        # Exceção 1 das duas regras (NT 2025.002-RTC v1.62): o recebimento do pagamento leva só IBS e CBS.
        dispensado = PIS_COFINS_DISPENSADOS.vale_em(ctx.data_emissao) or ctx.tp_oper_gov == "2"
        if caminho(imposto, tag) is None and not dispensado:
            _regra(
                registrar, f"{MOC}, {regra}", item=n, tag=tag, recebido=None, esperado="informado"
            )
    if caminho(det, "impostoDevol") is not None and ctx.ide["finNFe"] != "4":
        _regra(
            registrar,
            f"{MOC}, UA01-10 (354): grupo de devolução de tributos em NF-e que não é de devolução",
            item=n,
            tag="impostoDevol",
            recebido=ctx.ide["finNFe"],
            esperado="finNFe=4",
        )
    _cfop_x_operacao(ctx, n, det, registrar)
    _csosn_do_nao_contribuinte(ctx, n, det, registrar)
    _difal(ctx, n, det, registrar)
    ipi_nt = caminho(imposto, "IPI", "IPINT", "CST")
    if ipi_nt in FAIXA_CENQ:
        inicio, fim = FAIXA_CENQ[_texto(ipi_nt)]
        c_enq = _texto(caminho(imposto, "IPI", "cEnq"))
        if not ((c_enq.isascii() and c_enq.isdigit()) and inicio <= int(c_enq) <= fim):
            _regra(
                registrar,
                f"{MOC}, O09-10 (388): CST do IPI incompatível com o código de enquadramento",
                item=n,
                tag="IPI/cEnq",
                recebido=c_enq,
                esperado=f"{inicio:03d} a {fim:03d}",
            )


def _cfop_x_operacao(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    cfop = _cfop(det)
    ide = ctx.ide
    checagens = (
        (
            ide["tpNF"] == "1" and cfop[0] in "123",
            "I08-20 (518): CFOP de entrada para NF-e de saída",
        ),
        (
            ide["tpNF"] == "0" and cfop[0] in "567",
            "I08-30 (519): CFOP de saída para NF-e de entrada",
        ),
        (
            cfop[0] in "37"
            and ide["idDest"] != "3"
            and not (cfop[0] == "7" and _uf_de_consumo(det) == "EX"),
            "I08-30 (731): CFOP de operação com exterior e idDest diferente de 3",
        ),
        (
            cfop[0] in "26" and ide["idDest"] != "2",
            "I08-40 (732): CFOP de operação interestadual e idDest diferente de 2",
        ),
        (
            cfop[0] in "15" and ide["idDest"] != "1",
            "I08-60 (733): CFOP de operação interna e idDest diferente de 1",
        ),
    )
    for falhou, texto in checagens:
        if falhou:
            _regra(registrar, f"{MOC}, {texto}", item=n, tag="CFOP", recebido=cfop)
    if cfop.startswith("3"):
        imposto = caminho(det, "imposto")
        exigidos = (
            (
                caminho(det, "prod", "DI") is None and cfop not in CFOP_IMPORTACAO_SEM_DI,
                "DI",
                "I08-110 (525): CFOP de importação sem DI",
            ),
            (
                caminho(imposto, "IPI") is None and cfop not in CFOP_IMPORTACAO_SEM_IPI_II,
                "IPI",
                "I08-120 (597): CFOP de importação sem IPI",
            ),
            (
                caminho(imposto, "II") is None and cfop not in CFOP_IMPORTACAO_SEM_IPI_II,
                "II",
                "I08-130 (599): CFOP de importação sem II",
            ),
        )
        for falta, tag, texto in exigidos:
            if falta:
                _regra(
                    registrar,
                    f"{MOC}, {texto}",
                    item=n,
                    tag=tag,
                    recebido=None,
                    esperado="informado",
                )


def _difal(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    uf_dest = caminho(det, "imposto", "ICMSUFDest")
    operacao_difal = (
        ctx.ide["idDest"] == "2"
        and ctx.ide["indFinal"] == "1"
        and caminho(ctx.destinatario, "indIEDest") == "9"
    )
    _, icms = _icms(det)
    if operacao_difal and caminho(icms, "vFCP") is not None:
        _regra(
            registrar,
            f"{MOC}, N17c (876): FCP de operação interestadual a não contribuinte fora do vFCPUFDest",
            item=n,
            tag="ICMS/vFCP",
            recebido="informado",
        )
    if uf_dest is None:
        return
    indevido = caminho(det, "imposto", "ISSQN") is not None or derivado_de_petroleo(det)
    # NA01-30, exceção 2: entrega em UF diferente da do emitente.
    fora = ctx.uf_entrega not in (None, ctx.uf_emitente)
    if (not operacao_difal or indevido) and not fora:
        _regra(
            registrar,
            f"{MOC}, NA01 (695): grupo ICMSUFDest informado fora de operação interestadual a "
            "consumidor final não contribuinte, ou com derivado de petróleo",
            item=n,
            tag="ICMSUFDest",
            recebido="informado",
        )
    origem = _texto(caminho(icms, "orig"))
    importado = origem in {"1", "2", "3", "8"}
    inter = caminho(uf_dest, "pICMSInter")
    if (inter == Decimal("4") and not importado) or (inter != Decimal("4") and importado):
        _regra(
            registrar,
            f"{MOC}, NA (697): alíquota interestadual incompatível com a origem da mercadoria",
            item=n,
            tag="ICMSUFDest/pICMSInter",
            recebido=_texto(inter),
            esperado="4% só para orig 1, 2, 3 ou 8",
        )


def da_nfce(registrar: Registrar) -> Registrar:
    """As regras da NFC-e aplicadas à NF-e com `tpImp` 6 citam também a nota técnica que as estendeu."""

    def registrar_tipo_2(codigo: CodigoErro, **detalhe: object) -> None:
        detalhe["regra"] = f"{detalhe['regra']}; vale na NF-e com tpImp 6 ({NT_TIPO_2})"
        registrar(codigo, **detalhe)

    return registrar_tipo_2


def _nfe(ctx: Contexto, registrar: Registrar) -> None:
    _nfe_documento(ctx, registrar)
    if ctx.tipo_2:
        _venda_a_consumidor(ctx, da_nfce(registrar))
    for n, det in enumerate(ctx.det, start=1):
        _nfe_item(ctx, n, det, registrar)


# ----------------------------------------------------------------------------------- comuns


def _comuns(ctx: Contexto, registrar: Registrar) -> None:
    # A exceção 2 (NT 2026.007) é da nota sem a IE do emitente, que o pedido não monta; `finNFe` 5 e 6 também não.
    if ctx.tp_oper_gov != "2" and not any(
        caminho(det, "imposto", tag) is not None for det in ctx.det for tag in ("ICMS", "ISSQN")
    ):
        _regra(
            registrar,
            "NT 2025.002-RTC v1.62, B25-90 (1002): NF-e sem informação de ICMS / ISSQN",
            tag="det/imposto",
            recebido=None,
            esperado="ICMS ou ISSQN",
        )
    ide = ctx.ide
    if (
        caminho(ctx.destinatario, "idEstrangeiro") is not None
        and caminho(ctx.destinatario, "IE") is not None
    ):
        _regra(
            registrar,
            f"{MOC}, E03a (925): destinatário estrangeiro com IE",
            tag="dest/IE",
            recebido="informado",
        )
    intermediada = ide["indPres"] in {"2", "3", "4", "9"}
    if intermediada and "indIntermed" not in ide:
        _regra(
            registrar,
            f"{MOC}, B25c (434): sem indicativo do intermediador (indIntermed)",
            tag="indIntermed",
            recebido=None,
            esperado="informado",
        )
    if not intermediada and "indIntermed" in ide:
        _regra(
            registrar,
            f"{MOC}, B25c (435): indIntermed proibido para este indPres",
            tag="indIntermed",
            recebido=ide["indIntermed"],
        )
    if ide.get("indIntermed") == "1" and not ctx.inf_intermed:
        _regra(
            registrar,
            f"{MOC}, YB01-10 (438): operação em site de terceiros sem infIntermed",
            tag="infIntermed",
            recebido=None,
            esperado="informado",
        )
    vistos: set[str] = set()
    for indice, ref in enumerate(ctx.nfref, start=1):
        for tag in ("refNFe", "refNFeSig", "refCTe"):
            chave = _texto(ref.get(tag))
            if chave and not chave_valida(chave):
                _regra(
                    registrar,
                    f"{MOC}, BA02-10 (547): chave de acesso referenciada com DV inválido",
                    tag=f"NFref[{indice}]/{tag}",
                    recebido=chave,
                )
            if chave and chave in vistos:
                _regra(
                    registrar,
                    f"{MOC}, BA (680): chave de acesso referenciada em duplicidade",
                    tag=f"NFref[{indice}]/{tag}",
                    recebido=chave,
                )
            vistos.add(chave)
    transporta = caminho(ctx.transp, "transporta")
    documento = _texto(caminho(transporta, "CNPJ") or caminho(transporta, "CPF"))
    if documento and not _documento_valido(documento):
        _regra(
            registrar,
            f"{MOC}, X04/X05 (542/543): CNPJ/CPF do transportador inválido",
            tag="transp/transporta",
            recebido=documento,
        )
    if caminho(transporta, "IE") is not None and caminho(transporta, "UF") is None:
        _regra(
            registrar,
            f"{MOC}, X07 (559): IE do transportador sem a UF",
            tag="transp/transporta/UF",
            recebido=None,
            esperado="informado",
        )
    for n, det in enumerate(ctx.det, start=1):
        _icms_regras(ctx, n, det, registrar)
        for indice, di in enumerate(_lista(caminho(det, "prod", "DI")), start=1):
            if caminho(di, "tpIntermedio") in {"2", "3"} and not (
                caminho(di, "CNPJ") or caminho(di, "CPF")
            ):
                _regra(
                    registrar,
                    "NT 2023.004 v1.20, I23d-10 (331): importação por conta e ordem ou "
                    "encomenda sem CNPJ/CPF do adquirente",
                    item=n,
                    tag=f"DI[{indice}]/CNPJ",
                    recebido=None,
                    esperado="informado",
                )
    _pagamento(ctx, registrar)


def _lista(valor: object) -> list[Arvore]:
    return [v for v in valor if isinstance(v, Mapping)] if isinstance(valor, list) else []


def _icms_regras(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    _, icms = _icms(det)
    if icms is None:
        return
    if "motDesICMS" in icms and not _dec(caminho(icms, "vICMSDeson")) > 0:
        _regra(
            registrar,
            f"{MOC}, N28 (627): com motDesICMS o vICMSDeson deve ser maior que zero",
            item=n,
            tag="ICMS/vICMSDeson",
            recebido=_texto(caminho(icms, "vICMSDeson")),
            esperado="> 0",
        )
    if caminho(icms, "pFCP") == 0:
        _regra(
            registrar,
            f"{MOC}, N18-10 (880): percentual de FCP igual a zero",
            item=n,
            tag="ICMS/pFCP",
            recebido="0",
        )
    if ctx.modelo == "55" and caminho(icms, "pFCPST") == 0:
        _regra(
            registrar,
            f"{MOC}, N23b (881): percentual de FCP ST igual a zero",
            item=n,
            tag="ICMS/pFCPST",
            recebido="0",
        )
    if ctx.modelo == "55" and "modBCST" in icms:
        mva = caminho(icms, "pMVAST") is not None
        if (icms["modBCST"] == "4") != mva:
            texto = (
                "932: modBCST=4 (MVA) exige pMVAST"
                if not mva
                else "933: pMVAST só com modBCST=4 (MVA)"
            )
            _regra(
                registrar,
                f"{MOC}, N18 ({texto})",
                item=n,
                tag="ICMS/pMVAST",
                recebido="informado" if mva else None,
                esperado="informado" if not mva else "ausente",
            )


# ----------------------------------------------------------------------------------- pagamento


def _det_pag(ctx: Contexto) -> list[Arvore]:
    return _lista(caminho(ctx.pag, "detPag"))


def _pagamento(ctx: Contexto, registrar: Registrar) -> None:
    pagamentos = _det_pag(ctx)
    total = sum((_dec(p.get("vPag")) for p in pagamentos), Decimal(0))
    sem_pagamento = all(p.get("tPag") == "90" for p in pagamentos)
    troco = caminho(ctx.pag, "vTroco")
    for indice, pag in enumerate(pagamentos, start=1):
        onde = f"pag/detPag[{indice}]"
        if pag.get("tPag") == "90" and pag.get("vPag") != 0:
            _regra(
                registrar,
                f"{MOC}, YA03 (904): tPag=90 (sem pagamento) com vPag diferente de zero",
                tag=f"{onde}/vPag",
                recebido=_texto(pag.get("vPag")),
                esperado="0",
            )
        cartao = caminho(pag, "card")
        if cartao is not None and pag.get("tPag") not in TPAG_COM_CARTAO:
            _regra(
                registrar,
                "NT 2023.004 v1.20, YA (963): tipo de pagamento não aceita o grupo de cartões",
                tag=f"{onde}/card",
                recebido=pag.get("tPag"),
                esperado=sorted(TPAG_COM_CARTAO),
            )
        if caminho(cartao, "tpIntegra") == "1" and not (
            caminho(cartao, "CNPJ") and caminho(cartao, "cAut")
        ):
            _regra(
                registrar,
                f"{MOC}, YA04a (392): cartão integrado exige CNPJ da credenciadora e cAut",
                tag=f"{onde}/card",
                recebido=None,
                esperado="CNPJ e cAut",
            )
        for campo, regra in (("CNPJ", "437"), ("CNPJReceb", "796")):
            documento = _texto(caminho(cartao, campo))
            if documento and not cnpj_valido(documento):
                _regra(
                    registrar,
                    f"{MOC}, YA ({regra}): CNPJ do grupo de cartões inválido",
                    tag=f"{onde}/card/{campo}",
                    recebido=documento,
                )
        cnpj_pag = _texto(pag.get("CNPJPag"))
        if cnpj_pag and not cnpj_valido(cnpj_pag):
            _regra(
                registrar,
                "NT 2023.004 v1.20, YA (961): CNPJ transacional do pagamento inválido",
                tag=f"{onde}/CNPJPag",
                recebido=cnpj_pag,
            )
    if ctx.total_a_pagar is None:
        return
    # YA03-10, exceção 2: sem pagamento (90) ou pagamento posterior (91).
    posterior = any(p.get("tPag") == "91" for p in pagamentos)
    dispensado = ctx.ide["finNFe"] in {"3", "4"} or sem_pagamento or posterior
    # YA03-10: "implementação futura para modelo 55" (NT 2025.002-RTC v1.62, p. 90), sem data.
    if ctx.modelo == "65" and not dispensado and total < ctx.total_a_pagar:
        _regra(
            registrar,
            f"{MOC}, YA03-10 (865): total dos pagamentos menor que o total da nota",
            tag="pag/detPag/vPag",
            recebido=_texto(total),
            esperado=f">= {ctx.total_a_pagar}",
        )
    if total > ctx.total_a_pagar and troco is None:
        _regra(
            registrar,
            f"{MOC}, YA03-20 (866): pagamentos maiores que o total da nota sem vTroco",
            tag="pag/vTroco",
            recebido=None,
            esperado=_texto(total - ctx.total_a_pagar),
        )
    if isinstance(troco, Decimal) and troco != total - ctx.total_a_pagar:
        _regra(
            registrar,
            f"{MOC}, YA09-10 (869): valor do troco difere de vPag - total da nota",
            tag="pag/vTroco",
            recebido=_texto(troco),
            esperado=_texto(total - ctx.total_a_pagar),
        )


# ----------------------------------------------------------------------------------- aritmética


def _centavos(valor: object) -> int:
    assert isinstance(valor, Decimal)
    return int(valor * 100)


def _par(valor: Decimal) -> int:
    return int(valor.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _conta(
    registrar: Registrar,
    n: int,
    tag: str,
    grupo: object,
    valor: str,
    fatores: Iterable[str],
    escala: int | Decimal,
    *,
    tolerancia: int = 0,
    regra: str = "nbr5891-half-even-v1",
) -> None:
    """Confere `grupo[valor] == arredonda_par(produto dos fatores x escala)` em centavos, se tudo existe.

    `tolerancia`: centavos de diferença aceitos, para mais ou para menos.
    """
    v = caminho(grupo, valor)
    termos = [caminho(grupo, f) for f in fatores]
    if not isinstance(v, Decimal) or not all(isinstance(t, Decimal) for t in termos):
        return
    produto = Decimal(escala)
    for termo in termos:
        assert isinstance(termo, Decimal)
        produto *= termo
    esperado = _par(produto)
    if abs(esperado - _centavos(v)) > tolerancia:
        registrar(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=n,
            tag=f"{tag}/{valor}",
            esperado=esperado,
            recebido=_centavos(v),
            regra=regra,
        )


PERCENTUAL = 1  # base (R$) x percentual (%) = centavos
QUANTIDADE = 100  # quantidade x valor unitário (R$) x 100 = centavos
#: Centavos de diferença aceitos no IPI de cada item da devolução: a última parte leva o resto da nota de venda, e não a
#: conta refeita. O MOC 7.0 (Anexo I, grupo O) não tem regra de vIPI = vBC x pIPI em nenhuma finalidade. A autoridade
#: confere a soma (W12-10, 538) e o total (W16-10, 610), que seguem exatos aqui. O limite é do emissor (ADR-028).
TOLERANCIA_IPI_DEVOLUCAO = 5
#: O mesmo, no PIS, na COFINS, no ICMS diferido (CST 51) e no FCP do DIFAL (ADR-029). O MOC 7.0 (Anexo I) dá 1 centavo nas
#: regras 351, 352 (p. 110) e 793 (p. 117), pela nota (*4), e não tem regra da conta do PIS nem da COFINS (p. 118 e 119).
TOLERANCIA_DEVOLUCAO = 1


def _aritmetica_item(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    imposto = caminho(det, "imposto")
    nome, icms = _icms(det)
    normal = ctx.ide["finNFe"] == "1"
    devolucao = ctx.ide["finNFe"] == "4"
    folga = TOLERANCIA_DEVOLUCAO if devolucao else 0
    cst = _texto(caminho(icms, "CST"))
    if icms is not None and normal and cst in {"00", "10", "20", "70"} and nome != "ICMSPart":
        _conta(registrar, n, "ICMS", icms, "vICMS", ("vBC", "pICMS"), PERCENTUAL)  # N17c-10 (528)
    if icms is not None and normal:
        base_fcp = "vBC" if cst == "00" else "vBCFCP"  # N17c (860)
        _conta(registrar, n, "ICMS", icms, "vFCP", (base_fcp, "pFCP"), PERCENTUAL)
    if cst == "51":  # N16a (351), N16c (352)
        _conta(
            registrar, n, "ICMS", icms, "vICMSOp", ("vBC", "pICMS"), PERCENTUAL, tolerancia=folga
        )
        _conta(
            registrar,
            n,
            "ICMS",
            icms,
            "vICMSDif",
            ("vICMSOp", "pDif"),
            PERCENTUAL,
            tolerancia=folga,
        )
        partes = [caminho(icms, t) for t in ("vICMSOp", "vICMSDif", "vICMS")]
        op, dif, v = (_dec(x) for x in partes)
        if all(isinstance(x, Decimal) for x in partes) and v != op - dif:
            registrar(
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item=n,
                tag="ICMS/vICMS",
                esperado=_centavos(op - dif),
                recebido=_centavos(v),
                regra=f"{MOC}, N17 (353): vICMS = vICMSOp - vICMSDif",
            )
    _conta(
        registrar,
        n,
        "ICMSUFDest",
        caminho(imposto, "ICMSUFDest"),
        "vFCPUFDest",
        ("vBCFCPUFDest", "pFCPUFDest"),
        PERCENTUAL,
        tolerancia=folga,
    )  # NA13 (793)
    for tributo in ("PIS", "COFINS"):
        grupos = (grupo_unico(imposto, tributo), caminho(imposto, f"{tributo}ST"))
        for grupo in grupos:
            _conta(
                registrar,
                n,
                tributo,
                grupo,
                f"v{tributo}",
                ("vBC", f"p{tributo}"),
                PERCENTUAL,
                tolerancia=folga,
            )
            _conta(
                registrar,
                n,
                tributo,
                grupo,
                f"v{tributo}",
                ("qBCProd", "vAliqProd"),
                QUANTIDADE,
                tolerancia=folga,
            )
    ipi = caminho(imposto, "IPI", "IPITrib")
    folga_ipi = TOLERANCIA_IPI_DEVOLUCAO if devolucao else 0
    _conta(registrar, n, "IPI", ipi, "vIPI", ("vBC", "pIPI"), PERCENTUAL, tolerancia=folga_ipi)
    _conta(registrar, n, "IPI", ipi, "vIPI", ("qUnid", "vUnid"), QUANTIDADE, tolerancia=folga_ipi)
    _conta(registrar, n, "ISSQN", caminho(imposto, "ISSQN"), "vISSQN", ("vBC", "vAliq"), PERCENTUAL)


#: NT 2024.001 v1.20 ("CRT=4 (MEI) e Denegação"), que alterou o Anexo I nas regras de CRT abaixo.
NT_MEI = "NT 2024.001 v1.20"
#: N12-20: CST de tributação monofásica sobre combustíveis, aceito mesmo com CRT 1 ou 4.
CST_MONOFASICO = frozenset({"02", "15", "53", "61"})
#: N12a-80/N12a-81 (782): CSOSN aceitos para o MEI fora de operação com o exterior.
CSOSN_MEI = {"55": frozenset({"102", "300", "400", "900"}), "65": frozenset({"102", "300"})}
#: N12a-90/N12a-91 (337): CFOP aceitos para o MEI por CSOSN (NF-e) e na NFC-e.
CFOP_MEI_102 = frozenset({"5102", "6102"})
CFOP_MEI_900 = frozenset(
    {
        "1202", "1904", "2202", "2904", "5202", "5904", "6202", "6904", "1501", "1503", "1504",
        "1505", "1506", "1553", "2501", "2503", "2504", "2505", "2506", "2553", "5501", "5502",
        "5504", "5505", "5551", "5933", "6501", "6502", "6504", "6505", "6551", "6933",
    }
)  # fmt: skip
CFOP_MEI_NFCE = frozenset({"5102"})


def _cfop_mei(modelo: str, csosn: str) -> frozenset[str] | None:
    if modelo == "65":
        return CFOP_MEI_NFCE
    return {"102": CFOP_MEI_102, "900": CFOP_MEI_900}.get(csosn)


def _crt(ctx: Contexto, registrar: Registrar) -> None:
    """CRT x CST/CSOSN/CFOP (MOC 7.0 Anexo I com a NT 2024.001 v1.20).

    - N12a-80/81 (782) e N12a-90/91 (337): MEI (CRT 4) com `idDest` diferente de 3 só usa os CSOSN e os
      CFOP da regra. O CST conta como CSOSN fora da lista, menos o monofásico de combustíveis (02, 15, 53, 61).

    Fora daqui, porque a fonte não sustenta recusa local: o CST com CRT 1 (N12-20, 590) e o CSOSN fora do Simples (N12a-10,
    591), facultativas da UF, que viram aviso; o sublimite do CRT 2 (812, a critério da UF, NT 2015.002) e o CRT divergente
    do cadastro da SEFAZ (7I03-10, 481).
    """
    mei_nacional = ctx.crt == "4" and ctx.ide.get("idDest") != "3"
    perfil = "65" if ctx.tipo_2 else ctx.modelo
    for n, det in enumerate(ctx.det, start=1):
        _, icms = _icms(det)
        if icms is None:
            continue
        cst = _texto(icms.get("CST")) or None
        csosn = _texto(icms.get("CSOSN")) or None
        codigo = csosn or cst
        if not mei_nacional or codigo is None or codigo in CST_MONOFASICO:
            continue
        if codigo not in CSOSN_MEI[perfil]:
            _regra(
                registrar,
                f"{MOC}, N12a-80/81 (782; {NT_MEI}): CSOSN inválido para emitente MEI",
                item=n,
                tag="CSOSN",
                recebido=codigo,
                esperado=sorted(CSOSN_MEI[perfil]),
            )
            continue
        permitidos = _cfop_mei(perfil, codigo)
        if permitidos is not None and _cfop(det) not in permitidos:
            _regra(
                registrar,
                f"{MOC}, N12a-90/91 (337; {NT_MEI}): CFOP inválido para emitente MEI",
                item=n,
                tag="CFOP",
                recebido=_cfop(det),
                esperado=sorted(permitidos),
            )


# ----------------------------------------------------------------------------------- cobrança e vinculação

NT_COBRANCA = "NT 2025.001 v1.03"
NT_VINCULACAO = "NT 2026.006 v1.02"
NT_LIQUIDO = "NT 2026.008 v1.02"
CENTAVO = Decimal("0.01")
#: Obrigatórios no `fat` quando há `cobr`. O `vDesc` saiu da regra na NT 2016.002 v1.61.
FATURA_OBRIGATORIA = ("nFat", "vOrig", "vLiq")


def _cobranca(ctx: Contexto, registrar: Registrar) -> None:
    """Grupo Y do MOC 7.0, Anexo I (p. 124 e 125), com a Y09-40 e a Y09-50 da NT 2025.001 v1.03 (p. 10)."""
    cobr = ctx.cobr
    if cobr is None:
        return
    if ctx.modelo == "65" or ctx.tipo_2:
        _regra(
            da_nfce(registrar) if ctx.tipo_2 else registrar,
            f"{MOC}, Y01-10 (760): NFC-e com dados de cobrança",
            tag="cobr",
            recebido="informado",
        )
        return
    fat = cobr.get("fat")
    completa = True
    for campo in FATURA_OBRIGATORIA:
        if caminho(fat, campo) is None:
            completa = False
            _regra(
                registrar,
                f"{MOC}, Y01-20 (905): com cobr, a fatura informa nFat, vOrig e vLiq",
                tag="cobr/fat" if fat is None else f"cobr/fat/{campo}",
                recebido=None,
                esperado="informado",
            )
            if fat is None:
                break
    dups = cobr.get("dup") or []
    assert isinstance(dups, Sequence)
    if completa:
        _fatura(fat, dups, registrar)
    _parcelas(ctx, dups, registrar)


def _fatura(fat: object, dups: Sequence[Arvore], registrar: Registrar) -> None:
    original, desconto, liquido = (_dec(caminho(fat, t)) for t in ("vOrig", "vDesc", "vLiq"))
    if desconto > original:
        _regra(
            registrar,
            f"{MOC}, Y05-10 (901): desconto maior que o valor original da fatura",
            tag="cobr/fat/vDesc",
            recebido=str(desconto),
            esperado=f"<= {original}",
        )
    elif liquido != original - desconto:
        _regra(
            registrar,
            f"{MOC}, Y06-10 (902): vLiq = vOrig - vDesc",
            tag="cobr/fat/vLiq",
            recebido=str(liquido),
            esperado=str(original - desconto),
        )
    parcelas = sum((_dec(d.get("vDup")) for d in dups), Decimal(0))
    if dups and parcelas != liquido:
        _regra(
            registrar,
            f"{MOC}, Y10-10 (851): a soma das parcelas é o valor líquido da fatura",
            tag="cobr/dup/vDup",
            recebido=str(parcelas),
            esperado=str(liquido),
        )


def _parcelas(ctx: Contexto, dups: Sequence[Arvore], registrar: Registrar) -> None:
    # `AAAA-MM-DD` ordena como texto; a data já passou pelo tipo `TData` do XSD.
    emissao = ctx.data_emissao.isoformat()
    limite = f"{ctx.hoje.year + 10:04d}{ctx.hoje.isoformat()[4:]}"
    anterior = ""
    for n, dup in enumerate(dups, start=1):
        numero, vencimento = _texto(dup.get("nDup")), _texto(dup.get("dVenc"))
        if numero != f"{n:03d}":
            _regra(
                registrar,
                f"{MOC}, Y08-10 (852): parcela com três algarismos, em sequência desde 001",
                tag=f"cobr/dup[{n}]/nDup",
                recebido=numero or None,
                esperado=f"{n:03d}",
            )
        if vencimento < emissao:
            _regra(
                registrar,
                f"{MOC}, Y09-20 (900): vencimento informado e não anterior à emissão",
                tag=f"cobr/dup[{n}]/dVenc",
                recebido=vencimento or None,
                esperado=f">= {emissao}",
            )
        elif vencimento < anterior:
            _regra(
                registrar,
                f"{MOC}, Y09-30 (850): vencimento não anterior ao da parcela anterior",
                tag=f"cobr/dup[{n}]/dVenc",
                recebido=vencimento,
                esperado=f">= {anterior}",
            )
        elif vencimento > limite:
            _regra(
                registrar,
                f"{NT_COBRANCA}, Y09-50 (797): vencimento a mais de 10 anos da data atual",
                tag=f"cobr/dup[{n}]/dVenc",
                recebido=vencimento,
                esperado=f"<= {limite}",
            )
        anterior = max(anterior, vencimento)
    if len(dups) == 1 and dups[0].get("dVenc") == emissao:
        _regra(
            registrar,
            f"{NT_COBRANCA}, Y09-40 (853): uma parcela que vence na emissão é pagamento à vista, sem cobr",
            tag="cobr/dup/dVenc",
            recebido=emissao,
            esperado=f"> {emissao}",
        )


def conferir_transacao(
    registrar: Registrar,
    pagamento: Arvore,
    *,
    meio: str,
    recebedor: str,
    onde: str,
    sufixo: str = "",
) -> None:
    """Meio de pagamento (1273) e CNPJ do recebedor (1274) da transação vinculada, na nota e no evento 110300."""
    if pagamento["tpMeioPgto"] not in MEIOS_DE_PAGAMENTO:
        _regra(
            registrar,
            f"{NT_VINCULACAO}, {meio} (1273){sufixo}: meio de pagamento fora da tabela da IT 2026.001 v1.01",
            tag=f"{onde}/tpMeioPgto",
            recebido=pagamento["tpMeioPgto"],
            esperado=sorted(MEIOS_DE_PAGAMENTO),
        )
    if not cnpj_valido(_texto(pagamento["CNPJReceb"])):
        _regra(
            registrar,
            f"{NT_VINCULACAO}, {recebedor} (1274){sufixo}: CNPJ do recebedor inválido",
            tag=f"{onde}/CNPJReceb",
            recebido=pagamento["CNPJReceb"],
            esperado="CNPJ com dígito verificador válido",
        )


def _vinculacao(ctx: Contexto, registrar: Registrar) -> None:
    """Grupo YC (NT 2026.006 v1.02, p. 7 e 8), nos modelos 55 e 65."""
    pagamentos = caminho(ctx.gpgtovinc, "gPgto") or []
    assert isinstance(pagamentos, Sequence)
    vistos: set[tuple[str, object]] = set()
    for n, pagamento in enumerate(pagamentos, start=1):
        onde = f"gPgtoVinc/gPgto[{n}]"
        for atributo, regra in (("@nPag", "YC03-10"), ("@idTransacao", "YC04-20")):
            par = (atributo, pagamento[atributo])
            if par in vistos:
                _regra(
                    registrar,
                    f"{NT_VINCULACAO}, {regra} (215): {atributo[1:]} repetido",
                    tag=f"{onde}/{atributo}",
                    recebido=pagamento[atributo],
                    esperado="único na nota",
                )
            vistos.add(par)
        conferir_transacao(
            registrar,
            pagamento,
            meio="YC05-10",
            recebedor="YC06-10",
            onde=onde,
            sufixo=f" [nPag: {pagamento['@nPag']}]",
        )


def _valor_liquido(ctx: Contexto, registrar: Registrar) -> None:
    """I11c-20 (1279), só na NF-e normal. A I11c-10 (1278, valor líquido obrigatório) é "Implementação futura"."""
    if ctx.ide.get("finNFe") != "1":
        return
    for n, det in enumerate(ctx.det, start=1):
        informado, unitario = (caminho(det, "prod", t) for t in ("vProdLiq", "vUnComLiq"))
        if informado is None or unitario is None:
            continue
        calculado = _dec(unitario) * _dec(caminho(det, "prod", "qCom"))
        if abs(_dec(informado) - calculado) > CENTAVO:
            _regra(
                registrar,
                f"{NT_LIQUIDO}, I11c-20 (1279): vProdLiq = vUnComLiq x qCom, com tolerância de 0,01",
                item=n,
                tag="vProdLiq",
                recebido=str(informado),
                esperado=str(calculado.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)),
            )


def conferir(ctx: Contexto, registrar: Registrar) -> None:
    """Aplica todas as regras; cada divergência vai para `registrar(codigo, **detalhe)`."""
    _crt(ctx, registrar)
    (_nfce if ctx.modelo == "65" else _nfe)(ctx, registrar)
    _comuns(ctx, registrar)
    _cobranca(ctx, registrar)
    _vinculacao(ctx, registrar)
    _valor_liquido(ctx, registrar)
    for n, det in enumerate(ctx.det, start=1):
        _aritmetica_item(ctx, n, det, registrar)


def conferir_itens(ctx: Contexto, registrar: Registrar) -> None:
    """Só as regras que dependem do item e do cabeçalho: servem a quem ainda não tem pagamento nem transporte
    (`app.contrato_v2.tributos_venda`)."""
    _crt(ctx, registrar)
    for n, det in enumerate(ctx.det, start=1):
        (_nfce_item if ctx.modelo == "65" else _nfe_item)(ctx, n, det, registrar)
        _icms_regras(ctx, n, det, registrar)
        _aritmetica_item(ctx, n, det, registrar)


__all__ = ["Contexto", "conferir", "conferir_itens", "conferir_transacao", "da_nfce"]
