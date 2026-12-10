"""Pedido do contrato v2 com tributos **já calculados pelo cliente** (ONB-010 a ONB-015).

Regra central: o serviço **valida e monta o XML; nunca recalcula nem corrige**. Um número que veio no
pedido vai para o XML como veio, ou o pedido é recusado com o motivo.

Unidades (ONB-011): dinheiro em centavos (`_cents`), alíquota em partes por milhão (`_ppm`, 1 % = 10 000),
quantidade em texto decimal (`_dec`). Nomes de campo = tag do leiaute + sufixo (ONB-012).

Conferências (ONB-013), cada uma com código próprio:

1. esquema (Pydantic, `extra="forbid"`: campo desconhecido é recusado, nunca ignorado);
2. `TOTAL_DIVERGENTE` — cada total é a soma exata dos itens;
3. `TRIBUTO_INCONSISTENTE` — `v == arredonda_par(vBC_cents x p_ppm / 1 000 000)` (ABNT NBR 5891, empate
   para o par, identificador `nbr5891-half-even-v1`);
4. `REGRA_LEIAUTE` — regra do leiaute conferível sem a autoridade;
5. XSD oficial, depois de montar (em `app.nfe.servico`).

Escopo desta entrega (P0): ICMS CST 00, 20, 40, 41, 50 e CSOSN 102, 103, 300, 400; PIS e COFINS nos
grupos `Aliq`, `NT` e `Outr`. Grupo da fonte que ainda não é montado (ST, FCP, DIFAL, IPI, IBS/CBS, frete
rateado, pagamento detalhado — ONB-100 a ONB-103, prioridade P1) é recusado com
`CAPACIDADE_INDISPONIVEL`, nunca emitido pela metade.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.base import TributosProntos
from app.nfe.gerador import (
    CSOSN_SUPORTADOS,
    CST_ICMS_SUPORTADOS,
    CST_PIS_ALIQ,
    CST_PIS_NT,
    CST_PIS_OUTR,
)
from app.nfe.pedido import DestinatarioIn, EmitenteIn, ItemIn, PedidoNfceIn, PedidoNfeIn

REFERENCIA = r"^[A-Za-z0-9]{32}$"
MILHAO = 1_000_000

Centavos = Annotated[int, Field(ge=0, le=10**15)]
Ppm = Annotated[int, Field(ge=0, le=MILHAO)]


class _Estrito(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CalculoIn(_Estrito):
    """Rastreio do cálculo feito pelo cliente (ONB-015): guardado e devolvido, nunca interpretado."""

    id: str = Field(min_length=1, max_length=64)
    motor: str = Field(min_length=1, max_length=64)
    arredondamento: str = Field(min_length=1, max_length=64)


class IcmsIn(_Estrito):
    orig: str = Field(pattern=r"^[0-8]$")
    CST: str | None = Field(default=None, pattern=r"^\d{2}$")
    CSOSN: str | None = Field(default=None, pattern=r"^\d{3}$")
    modBC: str | None = Field(default=None, pattern=r"^[0-3]$")
    vBC_cents: Centavos | None = None
    pRedBC_ppm: Ppm | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None


class PisIn(_Estrito):
    CST: str = Field(pattern=r"^\d{2}$")
    vBC_cents: Centavos | None = None
    pPIS_ppm: Ppm | None = None
    vPIS_cents: Centavos | None = None


class CofinsIn(_Estrito):
    CST: str = Field(pattern=r"^\d{2}$")
    vBC_cents: Centavos | None = None
    pCOFINS_ppm: Ppm | None = None
    vCOFINS_cents: Centavos | None = None


class ItemV2In(_Estrito):
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    NCM: str = Field(pattern=r"^\d{8}$")
    CFOP: str = Field(pattern=r"^\d{4}$")
    uCom: str = Field(min_length=1, max_length=6)
    qCom_dec: str = Field(pattern=r"^\d{1,11}(\.\d{1,4})?$")
    vUnCom_cents: Centavos | None = None
    vUnCom_dec: str | None = Field(default=None, pattern=r"^\d{1,11}(\.\d{1,10})?$")
    vProd_cents: Centavos
    vDesc_cents: Centavos = 0
    ICMS: IcmsIn
    PIS: PisIn
    COFINS: CofinsIn


class TotalV2In(_Estrito):
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vProd_cents: Centavos
    vDesc_cents: Centavos
    vPIS_cents: Centavos
    vCOFINS_cents: Centavos
    vNF_cents: Centavos


class NfceV2In(_Estrito):
    """Dados próprios da NFC-e: URLs públicas da UF para o QR Code v3 e a consulta pela chave."""

    url_qrcode: str = Field(min_length=1, max_length=1000)
    url_consulta: str = Field(min_length=21, max_length=85)


class PedidoV2In(_Estrito):
    """Pedido de emissão de NF-e ou NFC-e no contrato v2."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description=(
            "referência da tentativa anterior que terminou SEM nota (rejeitada ou erro de envio); liga as "
            "duas tentativas no histórico. Não é substituição fiscal de documento (não gera NFref)"
        ),
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    natOp: str = Field(default="VENDA DE MERCADORIA", min_length=1, max_length=60)
    serie: int = Field(default=1, ge=1, le=999)
    emitente: EmitenteIn
    destinatario: DestinatarioIn
    itens: list[ItemV2In] = Field(min_length=1, max_length=990)
    total: TotalV2In
    infCpl: str | None = Field(default=None, max_length=5000)
    nfce: NfceV2In | None = None
    #: Só em `simulacao`: escolhe o desfecho da SEFAZ simulada (para o cliente testar cada caminho).
    cenario_simulacao: Literal["autorizar", "rejeitar", "denegar", "sem_resposta"] | None = None


@dataclass(frozen=True, slots=True)
class PedidoConvertido:
    """O pedido já conferido, no formato do gerador existente."""

    pedido: PedidoNfeIn
    tributos: tuple[TributosProntos, ...]
    dh_emissao: datetime | None


def hash_canonico(dados: dict[str, object]) -> str:
    """sha256 do JSON canônico (chaves ordenadas, sem espaço). Mesmo pedido, mesmo hash."""
    texto = json.dumps(dados, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def arredonda_par(valor: Decimal) -> int:
    """ABNT NBR 5891: arredondamento para o inteiro mais próximo, empate para o par."""
    return int(valor.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _reais(centavos: int | None) -> Decimal | None:
    return None if centavos is None else (Decimal(centavos) / 100).quantize(Decimal("0.01"))


def _percentual(ppm: int | None) -> Decimal | None:
    return None if ppm is None else (Decimal(ppm) / 10_000).quantize(Decimal("0.0001"))


class _Coletor:
    """Junta todas as divergências de um código antes de recusar: o cliente corrige tudo de uma vez."""

    def __init__(self) -> None:
        self.itens: dict[CodigoErro, list[dict[str, object]]] = {}

    def add(self, codigo: CodigoErro, **detalhe: object) -> None:
        self.itens.setdefault(codigo, []).append(detalhe)

    def levantar(self) -> None:
        for codigo in (
            CodigoErro.PEDIDO_INVALIDO,
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            CodigoErro.REGRA_LEIAUTE,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            CodigoErro.TOTAL_DIVERGENTE,
        ):
            if codigo in self.itens:
                detalhes = self.itens[codigo]
                raise ErroDeCliente(
                    codigo,
                    detalhe=f"{len(detalhes)} divergência(s); veja `detalhes`",
                    detalhes=detalhes,
                )


def _conferir_produto(item: ItemV2In, n: int, erros: _Coletor) -> Decimal:
    """Confere `vProd = qCom x vUnCom` e devolve o valor unitário em reais."""
    if (item.vUnCom_cents is None) == (item.vUnCom_dec is None):
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            item=n,
            campo="vUnCom",
            esperado="exatamente um de vUnCom_cents ou vUnCom_dec",
        )
        return Decimal("0")
    unitario = (
        Decimal(item.vUnCom_cents) / 100
        if item.vUnCom_cents is not None
        else Decimal(str(item.vUnCom_dec))
    )
    quantidade = Decimal(item.qCom_dec)
    if quantidade <= 0:
        erros.add(CodigoErro.PEDIDO_INVALIDO, item=n, campo="qCom_dec", esperado="> 0")
    esperado = arredonda_par(quantidade * unitario * 100)
    if esperado != item.vProd_cents:
        # MOC 7.0, Anexo I: vProd = qCom x vUnCom. [A CONFIRMAR] o número da regra na versão vigente.
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="vProd",
            regra="vProd = qCom x vUnCom (MOC 7.0, Anexo I)",
            esperado=esperado,
            recebido=item.vProd_cents,
        )
    if item.vDesc_cents > item.vProd_cents:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="vDesc",
            regra="desconto do item não pode exceder vProd",
            esperado=f"<= {item.vProd_cents}",
            recebido=item.vDesc_cents,
        )
    return unitario


def _conferir_aritmetica(
    erros: _Coletor, *, n: int, tag: str, base: int | None, ppm: int | None, valor: int | None
) -> None:
    if base is None or ppm is None or valor is None:
        return
    esperado = arredonda_par(Decimal(base) * Decimal(ppm) / MILHAO)
    if esperado != valor:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=n,
            tag=tag,
            esperado=esperado,
            recebido=valor,
            regra="nbr5891-half-even-v1",
        )


def _exigir(erros: _Coletor, *, n: int, grupo: str, campos: Mapping[str, object]) -> None:
    faltando = [nome for nome, valor in campos.items() if valor is None]
    if faltando:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag=grupo,
            regra=f"o grupo {grupo} exige {', '.join(faltando)}",
            esperado="presente",
            recebido=None,
        )


def _proibir(erros: _Coletor, *, n: int, grupo: str, campos: Mapping[str, object]) -> None:
    sobrando = [nome for nome, valor in campos.items() if valor is not None]
    if sobrando:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag=grupo,
            regra=f"o grupo {grupo} não tem {', '.join(sobrando)}",
            esperado="ausente",
            recebido=sobrando,
        )


def _conferir_icms(icms: IcmsIn, n: int, crt: str, erros: _Coletor) -> None:
    if (icms.CST is None) == (icms.CSOSN is None):
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            item=n,
            campo="ICMS",
            esperado="exatamente um de CST ou CSOSN",
        )
        return
    valores = {
        "modBC": icms.modBC,
        "vBC_cents": icms.vBC_cents,
        "pICMS_ppm": icms.pICMS_ppm,
        "vICMS_cents": icms.vICMS_cents,
    }
    # MOC 7.0, Anexo I: CRT 1 (Simples Nacional) informa CSOSN; CRT 3 (regime normal) informa CST.
    if (crt == "1" and icms.CST is not None) or (crt == "3" and icms.CSOSN is not None):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="ICMS",
            regra="CRT 1 informa CSOSN; CRT 3 informa CST (MOC 7.0, Anexo I)",
            esperado="CSOSN" if crt == "1" else "CST",
            recebido="CST" if icms.CST is not None else "CSOSN",
        )
    if icms.CSOSN is not None:
        if icms.CSOSN not in CSOSN_SUPORTADOS:
            erros.add(
                CodigoErro.CAPACIDADE_INDISPONIVEL,
                item=n,
                tag="CSOSN",
                recebido=icms.CSOSN,
                esperado=sorted(CSOSN_SUPORTADOS),
            )
            return
        _proibir(erros, n=n, grupo="ICMSSN102", campos={**valores, "pRedBC_ppm": icms.pRedBC_ppm})
        return
    if icms.CST not in CST_ICMS_SUPORTADOS:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            item=n,
            tag="CST",
            recebido=icms.CST,
            esperado=sorted(CST_ICMS_SUPORTADOS),
        )
        return
    if icms.CST in {"40", "41", "50"}:
        _proibir(erros, n=n, grupo="ICMS40", campos={**valores, "pRedBC_ppm": icms.pRedBC_ppm})
        return
    grupo = f"ICMS{icms.CST}"
    exigidos = dict(valores)
    if icms.CST == "20":
        exigidos["pRedBC_ppm"] = icms.pRedBC_ppm
    else:
        _proibir(erros, n=n, grupo=grupo, campos={"pRedBC_ppm": icms.pRedBC_ppm})
    _exigir(erros, n=n, grupo=grupo, campos=exigidos)
    _conferir_aritmetica(
        erros, n=n, tag="vICMS", base=icms.vBC_cents, ppm=icms.pICMS_ppm, valor=icms.vICMS_cents
    )


def _conferir_contribuicao(
    nome: str,
    cst: str,
    base: int | None,
    ppm: int | None,
    valor: int | None,
    n: int,
    erros: _Coletor,
) -> None:
    campos = {"vBC_cents": base, f"p{nome}_ppm": ppm, f"v{nome}_cents": valor}
    if cst in CST_PIS_NT:
        _proibir(erros, n=n, grupo=f"{nome}NT", campos=campos)
        return
    if cst not in CST_PIS_ALIQ | CST_PIS_OUTR:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            item=n,
            tag=f"{nome}/CST",
            recebido=cst,
            esperado="grupos Aliq, NT ou Outr por alíquota",
        )
        return
    _exigir(erros, n=n, grupo=nome, campos=campos)
    _conferir_aritmetica(erros, n=n, tag=f"v{nome}", base=base, ppm=ppm, valor=valor)


def _soma(itens: list[ItemV2In], valor) -> int:
    return sum((valor(item) or 0) for item in itens)


def _conferir_totais(pedido: PedidoV2In, erros: _Coletor) -> None:
    itens = pedido.itens
    esperados = {
        "vBC": _soma(itens, lambda i: i.ICMS.vBC_cents),
        "vICMS": _soma(itens, lambda i: i.ICMS.vICMS_cents),
        "vProd": _soma(itens, lambda i: i.vProd_cents),
        "vDesc": _soma(itens, lambda i: i.vDesc_cents),
        "vPIS": _soma(itens, lambda i: i.PIS.vPIS_cents),
        "vCOFINS": _soma(itens, lambda i: i.COFINS.vCOFINS_cents),
    }
    # Leiaute 4.00 sem frete/seguro/outras (fora desta entrega): vNF = vProd - vDesc.
    esperados["vNF"] = esperados["vProd"] - esperados["vDesc"]
    for tag, esperado in esperados.items():
        recebido = getattr(pedido.total, f"{tag}_cents")
        if recebido != esperado:
            erros.add(
                CodigoErro.TOTAL_DIVERGENTE,
                tag=tag,
                esperado=esperado,
                recebido=recebido,
                diferenca_cents=recebido - esperado,
            )


def _tributos(item: ItemV2In) -> TributosProntos:
    return TributosProntos(
        icms_orig=item.ICMS.orig,
        icms_cst=item.ICMS.CST,
        icms_csosn=item.ICMS.CSOSN,
        icms_mod_bc=item.ICMS.modBC,
        icms_v_bc=_reais(item.ICMS.vBC_cents),
        icms_p_red_bc=_percentual(item.ICMS.pRedBC_ppm),
        icms_p=_percentual(item.ICMS.pICMS_ppm),
        icms_v=_reais(item.ICMS.vICMS_cents),
        pis_cst=item.PIS.CST,
        pis_v_bc=_reais(item.PIS.vBC_cents),
        pis_p=_percentual(item.PIS.pPIS_ppm),
        pis_v=_reais(item.PIS.vPIS_cents),
        cofins_cst=item.COFINS.CST,
        cofins_v_bc=_reais(item.COFINS.vBC_cents),
        cofins_p=_percentual(item.COFINS.pCOFINS_ppm),
        cofins_v=_reais(item.COFINS.vCOFINS_cents),
    )


def converter(pedido: PedidoV2In, *, modelo_codigo: str) -> PedidoConvertido:
    """Confere o pedido inteiro e o converte para o gerador. Qualquer divergência recusa tudo."""
    erros = _Coletor()
    eh_nfce = modelo_codigo == "65"
    if eh_nfce and pedido.nfce is None:
        erros.add(CodigoErro.PEDIDO_INVALIDO, campo="nfce", esperado="obrigatório no modelo 65")
    if not eh_nfce and pedido.nfce is not None:
        erros.add(CodigoErro.PEDIDO_INVALIDO, campo="nfce", esperado="ausente no modelo 55")
    if pedido.cenario_simulacao is not None and pedido.ambiente != "simulacao":
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            campo="cenario_simulacao",
            esperado="somente com ambiente=simulacao",
        )
    unitarios = []
    for n, item in enumerate(pedido.itens, start=1):
        unitarios.append(_conferir_produto(item, n, erros))
        _conferir_icms(item.ICMS, n, pedido.emitente.crt, erros)
        _conferir_contribuicao(
            "PIS",
            item.PIS.CST,
            item.PIS.vBC_cents,
            item.PIS.pPIS_ppm,
            item.PIS.vPIS_cents,
            n,
            erros,
        )
        _conferir_contribuicao(
            "COFINS",
            item.COFINS.CST,
            item.COFINS.vBC_cents,
            item.COFINS.pCOFINS_ppm,
            item.COFINS.vCOFINS_cents,
            n,
            erros,
        )
    _conferir_totais(pedido, erros)
    erros.levantar()

    itens = [
        ItemIn(
            codigo=item.cProd,
            descricao=item.xProd,
            ncm=item.NCM,
            cfop=item.CFOP,
            unidade=item.uCom,
            quantidade=Decimal(item.qCom_dec),
            valor_unitario=unitario,
            desconto=_reais(item.vDesc_cents) or Decimal("0"),
        )
        for item, unitario in zip(pedido.itens, unitarios, strict=True)
    ]
    comum = {
        "emitente": pedido.emitente,
        "destinatario": pedido.destinatario,
        "itens": itens,
        "natureza_operacao": pedido.natOp,
        "serie": pedido.serie,
        "informacoes_adicionais": pedido.infCpl,
    }
    convertido: PedidoNfeIn
    if pedido.nfce is not None:
        convertido = PedidoNfceIn(
            **comum, url_qrcode=pedido.nfce.url_qrcode, url_consulta=pedido.nfce.url_consulta
        )
    else:
        convertido = PedidoNfeIn(**comum)
    return PedidoConvertido(
        pedido=convertido,
        tributos=tuple(_tributos(item) for item in pedido.itens),
        dh_emissao=pedido.dhEmi,
    )


__all__ = [
    "CalculoIn",
    "PedidoConvertido",
    "PedidoV2In",
    "arredonda_par",
    "converter",
    "hash_canonico",
]
