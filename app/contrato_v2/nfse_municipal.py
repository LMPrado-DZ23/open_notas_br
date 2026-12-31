"""O pedido da NFS-e do contrato v2 traduzido para o RPS ABRASF 2.04 (ONB-132).

O corpo é o da nacional (`app.contrato_v2.nfse`), com uma diferença de domínio: `cTribMun` aceita até 20 caracteres
(`tsCodigoTributacao`), e não os 3 dígitos da DPS. Tudo o que é fiscal vem do pedido; da configuração do tenant saem a
série e o número do RPS, a adesão do município e o `IncentivoFiscal`, que o RPS exige e o corpo não tem.

**O que o RPS não comporta é recusado**, nunca descartado: `COMPORTA` lista os campos que a tradução leva, e qualquer
outro preenchido volta em `detalhes`. A leitura dos dois leiautes está em `docs/DECISOES.md`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from pydantic import Field, ValidationError

from app.contrato_v2.nfse import (
    ConteudoNfseV2In,
    CServIn,
    InfDpsIn,
    PedidoNfseV2In,
    ServIn,
    TribMunIn,
    TribNfseIn,
    ValoresNfseIn,
)
from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import em_brasilia, hoje_em_brasilia
from app.danfse import localidades
from app.nfse.abrasf204.modelo import (
    Contato,
    CpfCnpj,
    Endereco,
    ExigibilidadeIss,
    IdentificacaoPessoa,
    IdentificacaoRps,
    RegimeEspecialTributacao,
    ResponsavelRetencao,
    Rps,
    Servico,
    Tomador,
    Valores,
)
from app.nfse.regime import Regime
from app.nfse.schemas import EmissaoIn, ItemRpsIn, SubstituicaoIn

#: Onde o conteúdo do pedido v2 fica no `payload` da fatura.
CHAVE: Final = "conteudo_v2"


class CServMunicipalIn(CServIn):
    cTribMun: str | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="`CodigoTributacaoMunicipio`: o código do serviço no município (`tsCodigoTributacao`)",
    )


class ServMunicipalIn(ServIn):
    cServ: CServMunicipalIn


class TribMunMunicipalIn(TribMunIn):
    cLocIncid: str | None = Field(
        default=None,
        pattern=r"^[0-9]{7}$",
        description=(
            "`MunicipioIncidencia`: município de incidência do ISSQN (IBGE), a tag do mesmo nome na NFS-e nacional. "
            "Obrigatório com o ISSQN exigível ou suspenso (tabela de erros ABRASF 2.04, E311); depende do serviço "
            "(LC 116/2003, art. 3º) e não é presumido pelo local da prestação"
        ),
    )


class TribMunicipalIn(TribNfseIn):
    tribMun: TribMunMunicipalIn


class ValoresMunicipalIn(ValoresNfseIn):
    trib: TribMunicipalIn


class InfRpsIn(InfDpsIn):
    """O `infDPS` da nacional; o que o RPS ABRASF 2.04 não comporta é recusado."""

    serv: ServMunicipalIn
    valores: ValoresMunicipalIn


class ConteudoNfseMunicipalV2In(ConteudoNfseV2In):
    documento: InfRpsIn


class PedidoNfseMunicipalV2In(PedidoNfseV2In):
    """Pedido de emissão da NFS-e municipal (ABRASF 2.04), no mesmo corpo da nacional."""

    documento: InfRpsIn


def _desconto_incondicionado(conteudo: dict[str, Any]) -> Decimal:
    """O desconto incondicionado do pedido, que sai da base na apuração (o condicionado não sai, manual ABRASF 2.04, p. 9).

    Só ele: o RPS municipal do contrato não tem deduções."""
    descontos = (conteudo.get("documento") or {}).get("valores", {}).get("vDescCondIncond") or {}
    return Decimal(descontos.get("vDescIncond_cents") or 0).scaleb(-2)


class EmissaoMunicipalIn(EmissaoIn):
    """O pedido da emissão da v1 com o conteúdo do cliente, que vai no `payload` da fatura."""

    conteudo_v2: dict[str, Any]

    def desconto(self) -> Decimal:
        return _desconto_incondicionado(self.conteudo_v2)


class ItemRpsMunicipalIn(ItemRpsIn):
    conteudo_v2: dict[str, Any]

    def desconto(self) -> Decimal:
        return _desconto_incondicionado(self.conteudo_v2)


class SubstituicaoMunicipalIn(SubstituicaoIn):
    conteudo_v2: dict[str, Any]

    def desconto(self) -> Decimal:
        return _desconto_incondicionado(self.conteudo_v2)


_TOMA = "documento.toma"
_TRIB = "documento.valores.trib"
#: Campos do corpo que a tradução leva ao RPS.
COMPORTA: Final = frozenset(
    {
        "emitente.CNPJ",
        "emitente.IM",
        "emitente.regTrib.opSimpNac",
        "emitente.regTrib.regEspTrib",
        "documento.cLocEmi",
        "documento.dCompet",
        "documento.tpEmit",
        "documento.indDest",
        *(f"{_TOMA}.{campo}" for campo in ("CNPJ", "CPF", "IM", "xNome", "fone", "email")),
        *(
            f"{_TOMA}.end.{campo}"
            for campo in ("endNac.cMun", "endNac.CEP", "xLgr", "nro", "xCpl", "xBairro")
        ),
        "documento.serv.locPrest.cLocPrestacao",
        *(
            f"documento.serv.cServ.{campo}"
            for campo in ("cTribNac", "cTribMun", "cNBS", "xDescServ")
        ),
        "documento.serv.infoCompl.xInfComp",
        "documento.valores.vServPrest.vServ_cents",
        "documento.valores.vDescCondIncond.vDescIncond_cents",
        "documento.valores.vDescCondIncond.vDescCond_cents",
        *(
            f"{_TRIB}.tribMun.{campo}"
            for campo in (
                "tribISSQN",
                "exigSusp.tpSusp",
                "exigSusp.nProcesso",
                "tpRetISSQN",
                "pAliq_ppm",
                "cLocIncid",
            )
        ),
        *(
            f"{_TRIB}.tribFed.{campo}"
            for campo in ("vRetCP_cents", "vRetIRRF_cents", "vRetCSLL_cents")
        ),
        *(
            f"{_TRIB}.totTrib.vTotTrib.{campo}"
            for campo in ("vTotTribFed_cents", "vTotTribEst_cents", "vTotTribMun_cents")
        ),
        # `indTotTrib` 0 diz que o total aproximado não é informado: no RPS, é a falta do `ValTotTributos`.
        f"{_TRIB}.totTrib.indTotTrib",
    }
)
#: `TSRegEspTrib` da DPS → `tsRegimeEspecialTributacao`. Notário (4) e profissional autônomo (5) não têm par. O optante
#: do Simples não usa nenhum deles: declara 5 (MEI) ou 6 (ME/EPP), conforme `_REGIME_DO_SIMPLES`.
_REGIME: Final = {
    "1": RegimeEspecialTributacao(4),
    "2": RegimeEspecialTributacao(2),
    "3": RegimeEspecialTributacao(1),
    "6": RegimeEspecialTributacao(3),
}
#: `TSTribISSQN` → `tsExigibilidadeISS`. A isenção (3) não existe na DPS: lá é benefício municipal (`BM`), recusado.
_EXIGIBILIDADE: Final = {
    "1": ExigibilidadeIss.EXIGIVEL,
    "2": ExigibilidadeIss.IMUNIDADE,
    "3": ExigibilidadeIss.EXPORTACAO,
    "4": ExigibilidadeIss.NAO_INCIDENCIA,
}
#: `opSimpNac` → regime do optante: "informe 05 MEI ou 06 ME/EPP" (tabela de erros ABRASF 2.04, E166).
_REGIME_DO_SIMPLES: Final = {
    "2": RegimeEspecialTributacao.MEI,
    "3": RegimeEspecialTributacao.ME_EPP,
}
#: Fonte das conferências de `recusas` que não são de leiaute: a tabela oficial de erros da ABRASF 2.04.
_ERROS = "tabela de erros ABRASF 2.04"
_SUSPENSA: Final = {
    "1": ExigibilidadeIss.SUSPENSA_DECISAO_JUDICIAL,
    "2": ExigibilidadeIss.SUSPENSA_PROCESSO_ADMINISTRATIVO,
}


def _folhas(valor: Any, caminho: str = "") -> Iterator[str]:
    if isinstance(valor, dict):
        for nome, filho in valor.items():
            yield from _folhas(filho, f"{caminho}.{nome}" if caminho else nome)
    else:
        yield caminho


def recusas(pedido: ConteudoNfseV2In) -> list[tuple[str, str]]:
    """`(campo, motivo)` de tudo o que o RPS ABRASF 2.04 não leva."""
    dados = pedido.model_dump(include={"emitente", "documento"}, exclude_none=True)
    documento = pedido.documento
    achadas = [
        (campo, "o RPS ABRASF 2.04 não tem este campo, ou a tradução dele não tem fonte")
        for campo in _folhas(dados)
        if campo not in COMPORTA
    ]
    municipal = documento.valores.trib.tribMun
    toma = documento.toma
    if documento.tpEmit != "1":
        achadas.append(("documento.tpEmit", "o RPS é do prestador do serviço"))
    if documento.indDest == "1":
        achadas.append(("documento.indDest", "o RPS não tem destinatário diferente do tomador"))
    regime = pedido.emitente.regTrib
    if regime.opSimpNac in _REGIME_DO_SIMPLES and regime.regEspTrib != "0":
        achadas.append(
            (
                "emitente.regTrib.regEspTrib",
                f"o optante do Simples declara só o regime do Simples, 5 MEI ou 6 ME/EPP ({_ERROS}, E166 e E250)",
            )
        )
    elif regime.regEspTrib not in {"0", *_REGIME}:
        achadas.append(
            ("emitente.regTrib.regEspTrib", "sem par no `tsRegimeEspecialTributacao` (1 a 6)")
        )
    if documento.serv.locPrest.cLocPrestacao == "0000000":
        achadas.append(
            ("documento.serv.locPrest.cLocPrestacao", "águas marítimas não têm código do IBGE")
        )
    if municipal.tpRetISSQN == "3":
        achadas.append(
            (f"{_TRIB}.tribMun.tpRetISSQN", "o driver não monta o grupo `Intermediario`")
        )
    if municipal.tpRetISSQN == "2" and (toma is None or not (toma.CNPJ or toma.CPF)):
        achadas.append((_TOMA, "ISS retido pelo tomador exige o CNPJ ou o CPF dele"))
    if municipal.exigSusp is not None and municipal.tribISSQN != "1":
        achadas.append((f"{_TRIB}.tribMun.exigSusp", "só a operação tributável é suspensa"))
    achadas.extend(_conferencias_da_tabela(pedido))
    if toma is not None and not toma.xNome:
        achadas.append((f"{_TOMA}.xNome", "`RazaoSocial` é obrigatória no RPS"))
    if toma is not None and toma.xNome and len(toma.xNome) > 150:
        achadas.append((f"{_TOMA}.xNome", "`tsRazaoSocial` vai até 150 caracteres"))
    nacional = toma.end.endNac if toma is not None and toma.end is not None else None
    if nacional is not None and localidades.municipio(nacional.cMun) is None:
        achadas.append((f"{_TOMA}.end.endNac.cMun", "município fora da tabela do IBGE"))
    return achadas


def _conferencias_da_tabela(pedido: ConteudoNfseV2In) -> list[tuple[str, str]]:
    """Recusas certas da tabela oficial de erros, feitas aqui para não gastar o número do RPS na prefeitura."""
    documento = pedido.documento
    valores = documento.valores
    municipal, federal = valores.trib.tribMun, valores.trib.tribFed
    toma = documento.toma
    achadas: list[tuple[str, str]] = []
    if municipal.tribISSQN == "1" and getattr(municipal, "cLocIncid", None) is None:
        achadas.append(
            (
                f"{_TRIB}.tribMun.cLocIncid",
                f"obrigatório com o ISSQN exigível ou suspenso, exigibilidade 1, 6 ou 7 ({_ERROS}, E311)",
            )
        )
    incidencia = getattr(municipal, "cLocIncid", None)
    if incidencia is not None and localidades.municipio(incidencia) is None:
        achadas.append((f"{_TRIB}.tribMun.cLocIncid", "município fora da tabela do IBGE"))
    if pedido.dhEmi is not None and pedido.dhEmi > datetime.now(pedido.dhEmi.tzinfo):
        achadas.append(("dhEmi", f"a emissão do RPS não pode ser posterior a hoje ({_ERROS}, E16)"))
    if documento.dCompet > data_de_emissao(pedido):
        achadas.append(
            (
                "documento.dCompet",
                f"a competência não pode ser posterior à emissão do RPS ({_ERROS}, E2)",
            )
        )
    desconto = valores.vDescCondIncond
    if (
        desconto is not None
        and (desconto.vDescIncond_cents or 0) + (desconto.vDescCond_cents or 0)
        > valores.vServPrest.vServ_cents
    ):
        achadas.append(
            (
                "documento.valores.vDescCondIncond",
                f"os descontos não podem passar do valor dos serviços ({_ERROS}, E176)",
            )
        )
    if municipal.tpRetISSQN == "2" and (
        municipal.tribISSQN != "1" or municipal.exigSusp is not None
    ):
        achadas.append(
            (
                f"{_TRIB}.tribMun.tpRetISSQN",
                f"a retenção do ISSQN só vale com a exigibilidade 1, exigível ({_ERROS}, E329)",
            )
        )
    if toma is not None and toma.CPF and not toma.CNPJ:
        if municipal.tpRetISSQN == "2":
            achadas.append(
                (
                    f"{_TRIB}.tribMun.tpRetISSQN",
                    f"o tomador pessoa física não retém o ISSQN ({_ERROS}, E177)",
                )
            )
        if federal is not None and any(
            federal.model_dump(
                include={"vRetCP_cents", "vRetIRRF_cents", "vRetCSLL_cents"}
            ).values()
        ):
            achadas.append(
                (
                    f"{_TRIB}.tribFed",
                    f"só pessoa jurídica retém tributos; o tomador pessoa física não ({_ERROS})",
                )
            )
    compl = documento.serv.infoCompl
    if compl is not None and compl.xInfComp is not None and not _json(compl.xInfComp):
        achadas.append(
            (
                "documento.serv.infoCompl.xInfComp",
                "`InformacoesComplementares` é preenchido no padrão JSON (manual ABRASF 2.04, B-72)",
            )
        )
    return achadas


def _json(texto: str) -> bool:
    try:
        json.loads(texto)
    except ValueError:
        return False
    return True


def conferir(pedido: ConteudoNfseV2In) -> None:
    """Recusa, de uma vez, o que o RPS não leva. Antes da configuração, do número e do certificado."""
    achadas = recusas(pedido)
    if achadas:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a NFS-e municipal (ABRASF 2.04) não comporta: "
            + ", ".join(c for c, _ in achadas),
            detalhes=[{"campo": campo, "motivo": motivo} for campo, motivo in achadas],
        )


def _reais(centavos: int | None) -> Decimal | None:
    return None if centavos is None else Decimal(centavos).scaleb(-2)


def _da_v1(pedido: ConteudoNfseV2In) -> dict[str, Any]:
    """Os campos de negócio do pedido da v1. A competência é a data pedida (`dCompet`)."""
    toma = pedido.documento.toma
    return {
        "valor": _reais(pedido.documento.valores.vServPrest.vServ_cents),
        "descricao": pedido.documento.serv.cServ.xDescServ,
        "data_competencia": pedido.documento.dCompet,
        "tomador_documento": (toma.CNPJ or toma.CPF) if toma is not None else None,
        "tomador_nome": toma.xNome if toma is not None else None,
        "tomador_email": toma.email if toma is not None else None,
        CHAVE: pedido.model_dump(
            mode="json",
            include={"calculo", "dhEmi", "emitente", "documento"},
            exclude_none=True,
        ),
    }


def _montar[T: (EmissaoMunicipalIn, ItemRpsMunicipalIn, SubstituicaoMunicipalIn)](
    modelo: type[T], dados: dict[str, Any]
) -> T:
    try:
        return modelo.model_validate(dados)
    except ValidationError as exc:
        # O valor recusado (documento ou e-mail do tomador) não vai na mensagem.
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="dados do tomador ou da competência recusados",
            detalhes=[{"campo": str(e["loc"][0]), "motivo": e["msg"]} for e in exc.errors()],
        ) from None


def emissao(pedido: PedidoNfseV2In) -> EmissaoMunicipalIn:
    return _montar(
        EmissaoMunicipalIn,
        {
            **_da_v1(pedido),
            "ambiente": ambiente_do_contrato_v2(pedido.ambiente),
            "municipio_ibge": pedido.documento.cLocEmi,
            # A configuração da filial do pedido (ONB-071), como no nacional.
            "prestador_cnpj": pedido.emitente.CNPJ,
        },
    )


def item_do_lote(pedido: ConteudoNfseV2In) -> ItemRpsMunicipalIn:
    return _montar(ItemRpsMunicipalIn, _da_v1(pedido))


def substituicao(pedido: ConteudoNfseV2In, codigo_cancelamento: str) -> SubstituicaoMunicipalIn:
    return _montar(
        SubstituicaoMunicipalIn, {**_da_v1(pedido), "codigo_cancelamento": codigo_cancelamento}
    )


def conteudo_da_fatura(payload: dict[str, Any] | None) -> ConteudoNfseMunicipalV2In | None:
    """O conteúdo que o cliente mandou; `None` na fatura da v1, que sai da configuração fiscal."""
    gravado = (payload or {}).get(CHAVE)
    if gravado is None:
        return None
    return ConteudoNfseMunicipalV2In.model_validate(gravado)


def _tomador(documento: InfDpsIn) -> Tomador | None:
    toma = documento.toma
    if toma is None:
        return None
    endereco = None
    if toma.end is not None and toma.end.endNac is not None:
        localidade = localidades.municipio(toma.end.endNac.cMun)
        assert localidade is not None  # conferido no pedido
        endereco = Endereco(
            endereco=toma.end.xLgr,
            numero=toma.end.nro,
            bairro=toma.end.xBairro,
            codigo_municipio=toma.end.endNac.cMun,
            uf=localidade[1],
            cep=toma.end.endNac.CEP,
            complemento=toma.end.xCpl,
        )
    return Tomador(
        razao_social=toma.xNome or "",
        identificacao=IdentificacaoPessoa(
            CpfCnpj(cnpj=toma.CNPJ, cpf=toma.CPF), inscricao_municipal=toma.IM
        ),
        endereco=endereco,
        contato=Contato(telefone=toma.fone, email=toma.email) if toma.fone or toma.email else None,
    )


def _servico(documento: InfDpsIn) -> Servico:
    valores, servico = documento.valores, documento.serv.cServ
    municipal, federal = valores.trib.tribMun, valores.trib.tribFed
    total = valores.trib.totTrib.vTotTrib if valores.trib.totTrib is not None else None
    desconto = valores.vDescCondIncond
    local = documento.serv.locPrest.cLocPrestacao
    assert local is not None  # `cPaisPrestacao` foi recusado no pedido
    return Servico(
        valores=Valores(
            valor_servicos=Decimal(valores.vServPrest.vServ_cents).scaleb(-2),
            valor_inss=_reais(federal.vRetCP_cents) if federal else None,
            valor_ir=_reais(federal.vRetIRRF_cents) if federal else None,
            valor_csll=_reais(federal.vRetCSLL_cents) if federal else None,
            val_tot_tributos=_reais(
                total.vTotTribFed_cents + total.vTotTribEst_cents + total.vTotTribMun_cents
            )
            if total
            else None,
            aliquota=None
            if municipal.pAliq_ppm is None
            else Decimal(municipal.pAliq_ppm).scaleb(-4).quantize(Decimal("0.01")),
            desconto_incondicionado=_reais(desconto.vDescIncond_cents) if desconto else None,
            desconto_condicionado=_reais(desconto.vDescCond_cents) if desconto else None,
        ),
        iss_retido=municipal.tpRetISSQN == "2",
        responsavel_retencao=ResponsavelRetencao.TOMADOR if municipal.tpRetISSQN == "2" else None,
        # `TSCodTribNac`: 2 dígitos do item, 2 do subitem (LC 116/2003) e 2 do desdobro nacional, que o RPS não tem.
        item_lista_servico=f"{servico.cTribNac[:2]}.{servico.cTribNac[2:4]}",
        codigo_tributacao_municipio=servico.cTribMun,
        codigo_nbs=servico.cNBS,
        discriminacao=servico.xDescServ,
        codigo_municipio=local,
        municipio_incidencia=getattr(municipal, "cLocIncid", None),
        exigibilidade_iss=_SUSPENSA[municipal.exigSusp.tpSusp]
        if municipal.exigSusp
        else _EXIGIBILIDADE[municipal.tribISSQN],
        numero_processo=municipal.exigSusp.nProcesso if municipal.exigSusp else None,
    )


def data_de_emissao(pedido: ConteudoNfseV2In) -> date:
    """`DataEmissao` do RPS: o dia de `dhEmi` em Brasília ou, sem ele, hoje."""
    return em_brasilia(pedido.dhEmi).date() if pedido.dhEmi is not None else hoje_em_brasilia()


def rps(
    conteudo: ConteudoNfseV2In,
    *,
    serie: str,
    emissao: date,
    competencia: date,
    incentivo_fiscal: bool,
    regime: Regime,
) -> Rps:
    """O RPS do pedido **ainda sem número**. O leiaute é conferido no XSD por quem chama.

    `regime` é o da decisão de rota (`servico.decidir_rota_da_emissao`): o declarado no pedido, já conferido com o do
    cadastro. É ele que vai em `OptanteSimplesNacional` e no regime especial do optante.
    """
    emitente, documento = conteudo.emitente, conteudo.documento
    compl = documento.serv.infoCompl
    return Rps(
        id_declaracao="rps0",
        identificacao=IdentificacaoRps(numero=0, serie=serie),
        data_emissao=emissao,
        competencia=competencia,
        servico=_servico(documento),
        prestador=IdentificacaoPessoa(CpfCnpj(cnpj=emitente.CNPJ), inscricao_municipal=emitente.IM),
        tomador=_tomador(documento),
        regime_especial_tributacao=_REGIME_DO_SIMPLES.get(regime.op_simp_nac)
        or _REGIME.get(emitente.regTrib.regEspTrib),
        optante_simples_nacional=regime.simples_nacional,
        incentivo_fiscal=incentivo_fiscal,
        informacoes_complementares=compl.xInfComp if compl is not None else None,
    )


__all__ = [
    "CHAVE",
    "COMPORTA",
    "ConteudoNfseMunicipalV2In",
    "EmissaoMunicipalIn",
    "ItemRpsMunicipalIn",
    "PedidoNfseMunicipalV2In",
    "SubstituicaoMunicipalIn",
    "conferir",
    "conteudo_da_fatura",
    "data_de_emissao",
    "emissao",
    "item_do_lote",
    "recusas",
    "rps",
    "substituicao",
]
