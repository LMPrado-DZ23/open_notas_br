"""Regras do grupo H do CT-e OS que se conferem só com o pedido e as tabelas versionadas.

Fonte: MOC CT-e 4.00, Anexo I, item 2.2 (`sources/oficiais/insumos-2026-12-03/cte/manuais/CTe-Anexo-I-Leiaute-RV.pdf`); a
lista de UF da H093 e a H020a são da NT CT-e 2025.001 v1.14b (§15 e §14, p. 20).

| Regra (rejeição) | Conferência | Fonte da tabela |
|---|---|---|
| H020a (380) | fim da prestação no transporte de valores | - |
| H029 (891) | chave do BP-e referenciado: UF, ano, mês, CNPJ, modelo 63, número, forma de emissão e DV | `tpEmis` do MOC BP-e |
| H029a (934) | BP-e referenciado de até 6 meses | NT CT-e 2024.001 v1.04, p. 6 |
| H058 (676) | CFOP de transporte | MOC CT-e 4.00, Visão Geral, item 12 |
| H085, H086 (712, 713) | município do emitente na UF e na tabela do IBGE | `data/ibge_municipios.json` |
| H087, H088 (444, 445) | CNPJ e CPF do tomador | - |
| H089, H090 (447, 536) | município do tomador | IBGE |
| H091, H092, H093 (481, 482, 617) | IE do tomador pelo `indIEToma` | NT CT-e 2025.001 §15 |
| H117, H118 (456, 541) e H119, H120 (414, 542) | municípios de início e de fim | IBGE |

As conferências são as de `app.cte.comum`, as mesmas do CT-e 57 e do Simplificado. Sem tomador (só o excesso de bagagem o
dispensa, H022), as regras do tomador não são aplicadas.

Fora daqui: **H021 (753, percurso)**. A regra "será aplicada considerando as divisas possíveis", e o repositório não tem
tabela oficial de divisas entre UF: fica com o autorizador. Também ficam o dígito da IE (H080 e H094: 209 e 448), por UF,
e as que dependem da base da SEFAZ.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial

from app.core.fiscal import FUSO_BRASILIA, em_brasilia
from app.cte.comum import (
    MESES_DA_CHAVE,
    UFS_SEM_TOMADOR_ISENTO,
    Endereco,
    Local,
    chave_antiga,
    conferir_cfop_de_transporte,
    conferir_documento_do_tomador,
    conferir_ie_do_tomador,
    conferir_municipio,
    conferir_municipio_existe,
)
from app.cteos import TipoServicoOS
from notasbr.cadastros import cnpj_valido
from notasbr.chave import UFS, ChaveAcesso, chave_valida

MOC = "MOC CT-e 4.00, Anexo I"
NT = "NT CT-e 2025.001 v1.14b"
#: H020a (rejeição 380), §14, p. 20.
REGRA_FIM_DA_PRESTACAO = f"{NT}, H020a, rejeição 380"
#: "Esta regra será aplicada em produção somente a partir de 05/01/2026" (observação da própria regra).
H020A_EM_PRODUCAO = date(2026, 1, 5)
#: H029: modelo do BP-e, primeiro ano aceito e formas de emissão (1 normal, 2 off-line: MOC BP-e, Anexo I, `tpEmis`).
MODELO_BPE = "63"
PRIMEIRO_ANO_BPE = 2017
FORMAS_DE_EMISSAO_BPE = frozenset({"1", "2"})


@dataclass(frozen=True, slots=True)
class TomadorH:
    endereco: Endereco
    cnpj: str | None
    cpf: str | None
    ie: str | None


@dataclass(frozen=True, slots=True)
class PedidoH:
    """O que as regras usam do CT-e OS: o pedido da API ainda não tem número nem chave."""

    tipo_servico: TipoServicoOS
    emissao: datetime
    homologacao: bool
    cfop: str
    ind_ie_tomador: str
    emitente: Endereco
    tomador: TomadorH | None
    inicio: Local | None
    fim: Local | None
    chaves_bpe: Sequence[str]


def falta_fim_da_prestacao(pedido: PedidoH) -> bool:
    """H020a: UF e município de fim da prestação no transporte de valores, pela data de emissão em Brasília.

    A NT só dá data para a produção. Em homologação a regra vale sem data: o cronograma (p. 3 e 4) a traz na versão 1.00,
    já implantada.
    """
    if pedido.tipo_servico is not TipoServicoOS.VALORES or pedido.fim is not None:
        return False
    return pedido.homologacao or em_brasilia(pedido.emissao).date() >= H020A_EM_PRODUCAO


def conferir_chave_do_bpe(chave: str, *, ate_o_ano: int, emissao: datetime) -> None:
    """H029 (891): a chave do BP-e referenciado, com o motivo, como a regra pede. H029a (934): até 6 meses."""
    if not chave_valida(chave) or chave[20:22] != MODELO_BPE:
        raise ValueError(
            f"rejeição 891: chave de acesso do BP-e inválida (dígito verificador ou modelo diferente de "
            f"{MODELO_BPE}) [chave: {chave}]"
        )
    lida = ChaveAcesso.parse(chave)
    ano, mes = 2000 + int(chave[2:4]), int(chave[4:6])
    motivo = next(
        (
            texto
            for recusa, texto in (
                (lida.c_uf not in UFS, "UF inválida"),
                (
                    not PRIMEIRO_ANO_BPE <= ano <= ate_o_ano,
                    "ano antes de 2017 ou maior que o atual",
                ),
                (not 1 <= mes <= 12, "mês inválido"),
                (not cnpj_valido(lida.cnpj), "CNPJ zerado ou inválido"),
                (lida.numero_int == 0, "número zerado"),
                (lida.tp_emis not in FORMAS_DE_EMISSAO_BPE, "tipo de emissão inválido"),
            )
            if recusa
        ),
        None,
    )
    if motivo is not None:
        raise ValueError(
            f"rejeição 891: chave de acesso do BP-e inválida ({motivo}) [chave: {chave}]"
        )
    if chave_antiga(chave, emissao, meses=MESES_DA_CHAVE):
        raise ValueError(
            f"rejeição 934: chave de acesso do BP-e referenciado muito antiga, de mais de {MESES_DA_CHAVE} meses "
            f"antes da emissão [chave: {chave}]"
        )


def recusas(pedido: PedidoH) -> list[dict[str, object]]:
    """Todas as regras recusadas, cada uma com o campo do pedido e a norma."""
    achadas: list[dict[str, object]] = []

    def conferir(campo: str, fonte: Mapping[str, str], conferencia: Callable[[], None]) -> None:
        """`fonte`: norma e número da regra por rejeição, que abre a mensagem da conferência comum."""
        try:
            conferencia()
        except ValueError as exc:
            rejeicao = str(exc).split(":", 1)[0].removeprefix("rejeição ")
            achadas.append({"campo": campo, "regra": f"{fonte[rejeicao]}, {exc}"})

    def municipio(campo: str, codigo: str, uf: str, papel: str, regras: tuple[str, ...]) -> None:
        regra_uf, rejeicao_uf, regra_existe, rejeicao_existe = regras
        for regra, rejeicao, funcao in (
            (regra_uf, rejeicao_uf, conferir_municipio),
            (regra_existe, rejeicao_existe, conferir_municipio_existe),
        ):
            conferir(
                campo,
                {rejeicao: f"{MOC}, {regra}"},
                partial(funcao, codigo, uf, regra=rejeicao, papel=papel),
            )

    if falta_fim_da_prestacao(pedido):
        achadas.append({"campo": "fim", "regra": REGRA_FIM_DA_PRESTACAO, "esperado": "informado"})
    conferir(
        "cfop",
        {"676": f"{MOC}, H058"},
        partial(conferir_cfop_de_transporte, pedido.cfop, pedido.emissao),
    )
    municipio(
        "emitente.endereco.municipio_ibge",
        pedido.emitente.municipio_ibge,
        pedido.emitente.uf,
        "emitente",
        ("H085", "712", "H086", "713"),
    )
    tomador = pedido.tomador
    if tomador is not None:
        conferir(
            "tomador.cnpj" if tomador.cnpj is not None else "tomador.cpf",
            {"444": f"{MOC}, H087", "445": f"{MOC}, H088"},
            partial(conferir_documento_do_tomador, tomador.cnpj, tomador.cpf),
        )
        municipio(
            "tomador.endereco.municipio_ibge",
            tomador.endereco.municipio_ibge,
            tomador.endereco.uf,
            "tomador",
            ("H089", "447", "H090", "536"),
        )
        conferir(
            "tomador.ie",
            {"481": f"{MOC}, H091", "482": f"{MOC}, H092", "617": f"{NT}, §15, H093"},
            partial(
                conferir_ie_do_tomador,
                tomador.ie,
                uf=tomador.endereco.uf,
                indicador=pedido.ind_ie_tomador,
                ufs_sem_isento=UFS_SEM_TOMADOR_ISENTO,
            ),
        )
    for campo, local, papel, regras in (
        ("inicio", pedido.inicio, "início da prestação", ("H117", "456", "H118", "541")),
        ("fim", pedido.fim, "término da prestação", ("H119", "414", "H120", "542")),
    ):
        if local is not None:
            municipio(f"{campo}.municipio_ibge", local.municipio_ibge, local.uf, papel, regras)
    # "Ano maior que atual": o da autorização, que nunca é anterior ao da emissão.
    ate_o_ano = max(datetime.now(FUSO_BRASILIA).year, em_brasilia(pedido.emissao).year)
    for n, chave in enumerate(pedido.chaves_bpe, start=1):
        conferir(
            f"documentos_referenciados[{n}].chave_bpe",
            {"891": f"{MOC}, H029", "934": "NT CT-e 2024.001 v1.04, H029a"},
            partial(conferir_chave_do_bpe, chave, ate_o_ano=ate_o_ano, emissao=pedido.emissao),
        )
    return achadas


__all__ = [
    "H020A_EM_PRODUCAO",
    "REGRA_FIM_DA_PRESTACAO",
    "PedidoH",
    "TomadorH",
    "conferir_chave_do_bpe",
    "falta_fim_da_prestacao",
    "recusas",
]
