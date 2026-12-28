"""O que cada modelo aceita **a partir de quando**, em `GET /v2/capacidades` (ONB-R27-12).

O cliente decide pelo que está declarado aqui, não por tentativa. Cada capacidade diz:

- `disponivel`: o emissor faz. Com a data na consulta, faz **e** já vale naquela data;
- `desde`: primeira data de emissão, em Brasília; `null` quando a norma não dá a data daquele ambiente;
- `fonte`: a norma.

As datas são as mesmas constantes que as conferências usam (`app.nfe.vigencias`): declaração e regra não se separam.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from app.nfe.vigencias import ITEM_SOMA_IBS_CBS_IS, PIS_COFINS_DISPENSADOS, VIRADA, Vigencia


@dataclass(frozen=True, slots=True)
class Capacidade:
    disponivel: bool
    fonte: str
    producao: date | None = None
    #: A NT nem sempre dá a data da homologação; `None` = sem data, não "ainda não".
    homologacao: date | None = None

    @classmethod
    def do_ano(cls, vigencia: Vigencia) -> Capacidade:
        return cls(True, vigencia.fonte, producao=vigencia.desde, homologacao=vigencia.desde)

    def na_data(self, ambiente: str, data: date | None) -> dict[str, Any]:
        desde = self.producao if ambiente == "producao" else self.homologacao
        vale = data is None or desde is None or data >= desde
        return {
            "disponivel": self.disponivel and vale,
            "desde": desde.isoformat() if desde is not None else None,
            "fonte": self.fonte,
        }


NT_SIMPLES = (
    "NT 2026.005 v1.01 (Simples Nacional): produção em 14/12/2026, homologação já implantada"
)
PRODUCAO_DO_SIMPLES = date(2026, 12, 14)
DA_NOTA = {
    "pis_cofins_opcional": Capacidade.do_ano(PIS_COFINS_DISPENSADOS),
    "vitem_com_ibs_cbs": Capacidade.do_ano(ITEM_SOMA_IBS_CBS_IS),
    "tpRegimeIBSCBS": Capacidade(True, f"{NT_SIMPLES}, item 2.1", producao=PRODUCAO_DO_SIMPLES),
    "cAtivSN": Capacidade(True, f"{NT_SIMPLES}, item 2.2", producao=PRODUCAO_DO_SIMPLES),
    "preco_comercial_danfe": Capacidade(False, "NT 2026.010 v1.10, itens 4.8 a 4.13"),
    "nota_debito": Capacidade(False, "finNFe 6 e tpNFDebito, NT 2025.002-RTC v1.62"),
    "nota_credito": Capacidade(False, "finNFe 5 e tpNFCredito, NT 2025.002-RTC v1.62"),
}
LEIAUTE_NFSE = "Anexo I v1.02 da NFS-e nacional (10/12/2026)"
DA_NFSE_NACIONAL = {
    "conteudo_fiscal_no_pedido": Capacidade(
        True,
        f"{LEIAUTE_NFSE}, infDPS: serviço, NBS, cIndOp, CST, cClassTrib, ISSQN, retenções e descontos vêm no pedido",
    ),
    "nfse_total_com_tributos": Capacidade(
        True,
        f"{LEIAUTE_NFSE}, linha 73 (E1555): vTotNF = vLiq + vCBS + vIBSTot, calculado pela SEFIN e devolvido em "
        "apurado_pela_autoridade.vTotNF_cents",
        producao=VIRADA,
        homologacao=VIRADA,
    ),
    "obra": Capacidade(
        True,
        f"{LEIAUTE_NFSE}, linhas 401 a 410 (E0370 a E0386): serv/obra por código da obra, CIB ou endereço",
    ),
    "importacao_de_servico": Capacidade(
        True,
        f"{LEIAUTE_NFSE}, linhas 171 a 173 (E0027 a E0031): DPS do tomador ou do intermediário (tpEmit 2 e 3)",
    ),
    # A NT 009 v1.02 cita os dois; o Anexo I e o XSD publicados com ela não os têm.
    "gTribSN": Capacidade(False, "NT 009 v1.02; o XSD 1.02 publicado não tem o grupo"),
    "opSimpNac_4": Capacidade(
        False,
        "NT 009 v1.02 (optante pendente); o TSOpSimpNac do XSD 1.02 publicado só aceita 1, 2 e 3",
    ),
}
POR_MODELO = {
    "nfe": DA_NOTA,
    # A Q01-20 e a S01-20 são só do modelo 55: a NFC-e sem os grupos nunca foi recusada. A data é a da extinção.
    "nfce": DA_NOTA,
    "nfse-nacional": DA_NFSE_NACIONAL,
}


def capacidades_na_data(modelo: str, *, ambiente: str, data: date | None) -> dict[str, Any]:
    """As capacidades datadas do modelo; vazio para o modelo que não tem nenhuma."""
    return {
        nome: capacidade.na_data(ambiente, data)
        for nome, capacidade in POR_MODELO.get(modelo, {}).items()
    }


__all__ = ["Capacidade", "capacidades_na_data"]
