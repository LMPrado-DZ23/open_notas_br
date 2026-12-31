"""Regras do conteúdo fiscal da DPS (`app/nfse/regras_conteudo.py`): o caso que cada uma recusa e o vizinho que passa.

Cada par difere só no que a regra olha. As linhas citadas no código são conferidas com a planilha oficial do Anexo I.
"""

from __future__ import annotations

import inspect
import re
import zipfile
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from app.db.models.enums import AmbienteFiscal
from app.nfse import regras_conteudo
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    SUBITENS_DE_CONSTRUCAO,
    AjusteBC,
    AtividadeEvento,
    BeneficioMunicipal,
    ComercioExterior,
    DocOutro,
    DocumentoAjusteBC,
    DpsInput,
    Endereco,
    EnderecoExterior,
    EnderecoExteriorSimples,
    EnderecoSimples,
    ErroDps,
    ErroRegraDps,
    ExigibilidadeSuspensa,
    Ibscbs,
    Imovel,
    InfoComplementares,
    LocacaoImovel,
    Obra,
    PisCofins,
    Prestador,
    Tomador,
    Tributacao,
    TributosFederais,
    UnidadeImobiliaria,
    construir_dps,
    dps_para_bytes,
)
from lxml import etree

from tests.nfse_importacao_de_servico_comum import ENDERECO_NO_EXTERIOR, de_quem_importa
from tests.test_nfse_leiaute_102 import _erros, _schema

NO_BRASIL = Endereco("Rua A", "1", "Centro", "5208707", "GO", "74000000")
FORA = EnderecoExterior("Main", "1", "Down", "US", "10001", "NY", "NY")
CPF = Tomador(nome="Ana", documento="11144477735", endereco=NO_BRASIL)
COM_NIF = Tomador(nome="John", nif="N1", endereco=FORA)
NAO_OPTANTE = Prestador(documento="11222333000181")
MEI = replace(NAO_OPTANTE, op_simp_nac="2")
ME_EPP = replace(NAO_OPTANTE, op_simp_nac="3", reg_ap_trib_sn="1")
COMEX = ComercioExterior("1", "0", "220", "01", "01", "1", "0")
IBS = Ibscbs(c_ind_op="100301", c_class_trib="000001", c_nbs="101011100")
NAO_INCIDE = Tributacao(trib_issqn="4")
EXPORTA = Tributacao(trib_issqn="3", c_pais_result="US")
EVENTO = AtividadeEvento("Show", date(2026, 12, 1), date(2026, 12, 2), id_atv_evt="E1")
UNIDADE = [UnidadeImobiliaria(c_cib="12345678")]
LOCACAO = Imovel("3550308", LocacaoImovel(D(100), D(100)), UNIDADE)
COM_UNIDADE = Imovel("3550308", unidades=UNIDADE)
NO_EXTERIOR: dict[str, Any] = {
    "c_pais_prestacao": "US",
    "c_loc_prestacao": None,
    "comercio_exterior": COMEX,
    "c_nbs": "101011100",
}


def entrada(**trocas: Any) -> DpsInput:
    base: dict[str, Any] = {
        "ambiente": AmbienteFiscal.HOMOLOGACAO,
        "c_mun_emissor": "3550308",
        "serie": 1,
        "n_dps": 1,
        "dh_emi": datetime(2026, 12, 10, 9, 0, tzinfo=FUSO_BR),
        "prestador": NAO_OPTANTE,
        "c_trib_nac": "010701",
        "x_desc_serv": "Servico",
        "valor": D(100),
        "tomador": CPF,
        "c_loc_prestacao": "3550308",
    }
    return DpsInput(**{**base, **trocas})


def trib(**campos: Any) -> dict[str, Any]:
    return {"tributacao": Tributacao(**campos)}


def fed(**campos: Any) -> dict[str, Any]:
    return trib(federais=TributosFederais(**campos))


def ibs(**campos: Any) -> dict[str, Any]:
    return {"ibscbs": replace(IBS, **campos)}


def comex(**campos: Any) -> dict[str, Any]:
    return {
        "comercio_exterior": replace(COMEX, **campos),
        "tributacao": EXPORTA,
        "c_nbs": "101011100",
    }


def evento(**campos: Any) -> dict[str, Any]:
    return {"c_trib_nac": "121301", "atv_evento": replace(EVENTO, **campos)}


def ajuste(tipo: str) -> AjusteBC:
    descricao = "Outro" if tipo in ("99", "199") else None
    return AjusteBC(
        documentos=[
            DocumentoAjusteBC(tipo, D(5), D(5), doc_outro=DocOutro("1", "x"), x_tp_ajuste=descricao)
        ]
    )


CEP = EnderecoSimples("R", "1", "B", cep="01001000")
EVENTO_FORA = EnderecoSimples("R", "1", "B", exterior=EnderecoExteriorSimples("1", "NY", "NY"))
SUSPENSA = ExigibilidadeSuspensa("1", "1" * 30)
BM = BeneficioMunicipal("1" * 14)
ME_FORA_DO_SN = replace(ME_EPP, reg_ap_trib_sn="2")
NA_OBRA = {"c_trib_nac": "070201", "obra": Obra(c_obra="1")}
OBRA_FORA = Obra(endereco=EVENTO_FORA)
OBRA_EXPORTADA = {**NO_EXTERIOR, **NA_OBRA, "tributacao": Tributacao(trib_issqn="3")}
NO_99_03 = {"c_trib_nac": "990301", "tributacao": NAO_INCIDE}
NO_99_01_01 = {"c_trib_nac": "990101", "tributacao": NAO_INCIDE}
NO_99_05 = {"c_trib_nac": "990501", "tributacao": NAO_INCIDE}

#: regra -> (caso recusado, vizinho aceito).
CASOS: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("E0162", {"prestador": replace(MEI, reg_ap_trib_sn="1")}, {"prestador": ME_EPP}),
    (
        "E0172",
        {"prestador": replace(NAO_OPTANTE, reg_esp_trib="1"), "tributacao": NAO_INCIDE},
        {"prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
    ),
    ("E0174", {"prestador": replace(MEI, reg_esp_trib="5")}, {"prestador": MEI}),
    (
        "E0175",
        {"prestador": replace(ME_EPP, reg_esp_trib="1")},
        {"prestador": replace(ME_FORA_DO_SN, reg_esp_trib="1")},
    ),
    ("E0313", {"prestador": MEI, "c_trib_mun": "123"}, {"c_trib_mun": "123"}),
    ("E0315", {"c_trib_mun": "000"}, {"c_trib_mun": "001"}),
    (
        "E0204",
        {**trib(tp_ret_issqn="2"), "tomador": Tomador(nome="X", endereco=NO_BRASIL)},
        trib(tp_ret_issqn="2"),
    ),
    (
        "E0226",
        {"tomador": Tomador(nome="", c_nao_nif="0", endereco=FORA), **comex()},
        {"tomador": Tomador(nome="", c_nao_nif="1", endereco=FORA), **comex()},
    ),
    (
        "E0241",
        {"c_trib_nac": "170501", "tomador": Tomador(nome="Ana", documento="11144477735")},
        {"c_trib_nac": "170501"},
    ),
    ("E0241", {"c_trib_nac": "170501", "tomador": None}, {"tomador": None}),
    (
        "E0241",
        {"c_trib_nac": "170501", "tomador": Tomador(nome="Ana", endereco=NO_BRASIL)},
        {"c_trib_nac": "170501", "tomador": COM_NIF, **comex()},
    ),
    (
        "E0242",
        {"tomador": Tomador(nome="J", nif="N1")},
        {"tomador": COM_NIF, **comex()},
    ),
    (
        "E0242",
        {"tomador": Tomador(nome="J", c_nao_nif="1", endereco=NO_BRASIL)},
        {"tomador": COM_NIF, **comex()},
    ),
    (
        "E0908",
        ibs(ind_dest="0", destinatario=CPF),
        ibs(ind_dest="1", destinatario=CPF),
    ),
    ("E0910", ibs(ind_dest="1"), ibs(ind_dest="0")),
    (
        "E0923",
        ibs(destinatario=Tomador(nome="J", nif="N1")),
        ibs(destinatario=COM_NIF),
    ),
    (
        "E0930",
        ibs(destinatario=replace(CPF, email="sem-arroba")),
        ibs(destinatario=replace(CPF, email="a@b.com")),
    ),
    (
        "E0262",
        {"intermediario": Tomador(nome="I", documento="11222333000262")},
        {"intermediario": Tomador(nome="I", documento="11222334000191")},
    ),
    (
        "E0264",
        {**trib(tp_ret_issqn="3"), "intermediario": Tomador(nome="I", endereco=NO_BRASIL)},
        {**trib(tp_ret_issqn="3"), "intermediario": CPF},
    ),
    ("E0264", trib(tp_ret_issqn="3"), {**trib(tp_ret_issqn="3"), "intermediario": CPF}),
    (
        "E0286",
        {"intermediario": Tomador(nome="", c_nao_nif="0")},
        {"intermediario": Tomador(nome="", c_nao_nif="2")},
    ),
    (
        "E0293",
        {**trib(tp_ret_issqn="3"), "intermediario": replace(CPF, endereco=None)},
        {"intermediario": replace(CPF, endereco=None)},
    ),
    (
        "E0298",
        {"intermediario": Tomador(nome="I", nif="N1")},
        {"intermediario": COM_NIF, **comex()},
    ),
    (
        "E0300",
        {"intermediario": replace(CPF, email="x@y")},
        {"intermediario": replace(CPF, email="x@y.br")},
    ),
    ("E0333", comex(md_prestacao="0"), comex()),
    ("E0341", comex(mec_af_comex_prestador="00"), comex(mec_af_comex_prestador="02")),
    ("E0343", comex(mec_af_comex_tomador="00"), comex(mec_af_comex_tomador="02")),
    ("E0345", comex(mov_temp_bens="0"), comex()),
    ("E0352", comex(mov_temp_bens="2"), comex(mov_temp_bens="2", n_duimp="1" * 15)),
    ("E0354", comex(n_duimp="1" * 15), comex()),
    ("E0354", comex(n_due="1" * 14), comex(mov_temp_bens="3", n_due="1" * 14)),
    ("E0356", comex(mov_temp_bens="3"), comex(mov_temp_bens="3", n_due="1" * 14)),
    ("E0392", {"atv_evento": EVENTO}, {**evento(), "c_trib_nac": "171001"}),
    (
        "E0392",
        {"atv_evento": EVENTO, "c_trib_nac": "990301", "tributacao": NAO_INCIDE},
        {"atv_evento": EVENTO, "c_trib_nac": "990101", "tributacao": NAO_INCIDE},
    ),
    ("E0394", evento(c_mun="3550308"), evento(c_mun="5208707")),
    (
        "E0394",
        {**evento(c_mun="3550308"), "c_loc_prestacao": None},
        {**evento(c_mun="3550308"), "c_loc_prestacao": "5208707"},
    ),
    (
        "E0402",
        {**NO_EXTERIOR, **evento(id_atv_evt=None, endereco=CEP), "tributacao": Tributacao("3")},
        {
            **NO_EXTERIOR,
            **evento(id_atv_evt=None, endereco=EVENTO_FORA, c_mun="3550308"),
            "tributacao": Tributacao("3"),
        },
    ),
    (
        "E0404",
        evento(id_atv_evt=None, endereco=EVENTO_FORA),
        evento(id_atv_evt=None, endereco=CEP),
    ),
    (
        "E0427",
        {
            "v_desc_incond": D(40),
            "ajuste_bc": AjusteBC(v_ajuste_issqn=D(40)),
            **trib(bm=replace(BM, v_red_bc=D("20.01"))),
        },
        {
            "v_desc_incond": D(40),
            "ajuste_bc": AjusteBC(v_ajuste_issqn=D(40)),
            **trib(bm=replace(BM, v_red_bc=D(20))),
        },
    ),
    (
        "E0428",
        {
            "v_desc_incond": D(20),
            "v_desc_cond": D(20),
            **fed(v_ret_cp=D(20), v_ret_irrf=D(20), v_ret_csll=D("20.01")),
        },
        {
            "v_desc_incond": D(20),
            "v_desc_cond": D(20),
            **fed(v_ret_cp=D(20), v_ret_irrf=D(20), v_ret_csll=D(20)),
        },
    ),
    (
        "E0223",
        {**comex(), "tomador": Tomador(nome="Ana", documento="11144477735", endereco=FORA)},
        {**comex(), "tomador": Tomador(nome="Ana", nif="US1", endereco=FORA)},
    ),
    (
        "E0453",
        {"ajuste_bc": AjusteBC(p_ajuste_issqn=D(0))},
        {"ajuste_bc": AjusteBC(p_ajuste_issqn=D("0.01"))},
    ),
    *[
        (
            "E0462",
            {"ajuste_bc": replace(ajuste(tipo), **{campo: D(1)})},
            {"ajuste_bc": ajuste(tipo)},
        )
        for tipo in ("2", "5", "6", "7", "8", "9", "99")
        for campo in ("p_ajuste_issqn", "v_ajuste_issqn")
    ],
    (
        "E0462",
        {"ajuste_bc": replace(ajuste("2"), v_ajuste_issqn=D(1))},
        {"ajuste_bc": replace(ajuste("101"), v_ajuste_issqn=D(1))},
    ),
    *[
        (
            "E0465",
            {
                "ajuste_bc": AjusteBC(
                    documentos=[replace(ajuste(tipo).documentos[0], x_tp_ajuste=None)]
                )
            },
            {"ajuste_bc": ajuste(tipo)},
        )
        for tipo in ("99", "199")
    ],
    (
        "E0467",
        {
            "ajuste_bc": AjusteBC(
                documentos=[
                    replace(
                        ajuste("2").documentos[0], v_tot_doc=D("100.01"), v_ajuste_aplic=D("100.01")
                    )
                ]
            )
        },
        {
            "ajuste_bc": AjusteBC(
                documentos=[
                    replace(ajuste("2").documentos[0], v_tot_doc=D(100), v_ajuste_aplic=D(100))
                ]
            )
        },
    ),
    ("E0431", {"v_desc_incond": D(0)}, {"v_desc_incond": D("0.01")}),
    ("E0431", {"v_desc_incond": D(100)}, {"v_desc_incond": D("99.99")}),
    ("E0432", {"v_desc_cond": D(0)}, {"v_desc_cond": D("0.01")}),
    ("E0432", {"v_desc_cond": D(100)}, {"v_desc_cond": D("99.99")}),
    (
        "E0435",
        {"ajuste_bc": AjusteBC(v_ajuste_issqn=D(1)), "tributacao": NAO_INCIDE},
        {"ajuste_bc": AjusteBC(v_ajuste_issqn=D(1))},
    ),
    (
        "E0435",
        {"ajuste_bc": AjusteBC(p_ajuste_issqn=D(1)), "tributacao": NAO_INCIDE},
        {"ajuste_bc": AjusteBC(p_ajuste_issqn=D(1))},
    ),
    (
        "E0435",
        {"ajuste_bc": ajuste("99"), "tributacao": NAO_INCIDE},
        {"ajuste_bc": ajuste("199"), "tributacao": NAO_INCIDE},
    ),
    ("E0436", {"ajuste_bc": ajuste("101"), "prestador": MEI}, {"ajuste_bc": ajuste("101")}),
    (
        "E0445",
        {"ajuste_bc": ajuste("2"), "prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
        {"ajuste_bc": ajuste("105"), "prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
    ),
    (
        "E0500",
        {"ajuste_bc": AjusteBC(v_ajuste_ibscbs_comext=D(1))},
        {"ajuste_bc": AjusteBC(v_ajuste_ibscbs_comext=D(1)), **comex()},
    ),
    (
        "E0501",
        {"ajuste_bc": AjusteBC(v_ajuste_ibscbs_comext=D("-100.01")), **comex()},
        {"ajuste_bc": AjusteBC(v_ajuste_ibscbs_comext=D(-100)), **comex()},
    ),
    ("E0530", {**NO_EXTERIOR, "c_trib_nac": "110201"}, NO_EXTERIOR),
    (
        "E0530",
        {**NO_EXTERIOR, "c_trib_nac": "170501", "tomador": replace(COM_NIF, documento=None)},
        {**NO_EXTERIOR, "c_trib_nac": "170501"},
    ),
    ("E0591", trib(c_pais_result="US"), comex()),
    ("E0592", trib(trib_issqn="2"), trib(trib_issqn="2", tp_imunidade="1")),
    ("E0592", trib(tp_imunidade="1"), {}),
    ("E0593", trib(trib_issqn="2", tp_imunidade="0"), trib(trib_issqn="2", tp_imunidade="5")),
    ("E0585", trib(trib_issqn="4", exig_susp=SUSPENSA), trib(exig_susp=SUSPENSA)),
    ("E0533", trib(trib_issqn="4", bm=BM), trib(bm=BM)),
    ("E0534", {**trib(bm=BM), "prestador": MEI}, {**trib(bm=BM), "prestador": ME_EPP}),
    (
        "E0535",
        {**trib(bm=BM), "prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
        trib(bm=BM),
    ),
    ("E0586", trib(bm=replace(BM, p_red_bc=D(0))), trib(bm=replace(BM, p_red_bc=D("0.01")))),
    ("E0580", trib(trib_issqn="4", tp_ret_issqn="2"), trib(tp_ret_issqn="2")),
    ("E0583", {**trib(tp_ret_issqn="2"), "prestador": MEI}, trib(tp_ret_issqn="2")),
    (
        "E0588",
        {**trib(tp_ret_issqn="2"), "prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
        {"prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
    ),
    ("E0595", trib(p_aliq=D("5.01")), trib(p_aliq=D(5))),
    ("E0600", {**trib(p_aliq=D(2)), "prestador": MEI}, {"prestador": MEI}),
    ("E0602", trib(trib_issqn="4", p_aliq=D(2)), trib(p_aliq=D(2))),
    (
        "E0604",
        {**trib(p_aliq=D(2)), "prestador": replace(NAO_OPTANTE, reg_esp_trib="1")},
        {**trib(p_aliq=D(2)), "prestador": ME_FORA_DO_SN},
    ),
    (
        "E0621/E0628",
        {**trib(tp_ret_issqn="2"), "prestador": ME_EPP},
        {**trib(tp_ret_issqn="2", p_aliq=D("1.80")), "prestador": ME_EPP},
    ),
    (
        "E0621/E0628",
        {**trib(tp_ret_issqn="2", p_aliq=D("1.79")), "prestador": ME_EPP},
        {**trib(tp_ret_issqn="2", bm=BM), "prestador": ME_EPP},
    ),
    (
        "E0625/E0631",
        {**trib(p_aliq=D(2)), "prestador": ME_EPP},
        {**trib(p_aliq=D(2), bm=BM), "prestador": ME_EPP},
    ),
    ("E0676", {**fed(v_ret_cp=D(1)), "prestador": MEI}, fed(v_ret_cp=D(1))),
    (
        "E0677",
        fed(piscofins=PisCofins("01", v_bc=D("100.01"))),
        fed(piscofins=PisCofins("01", v_bc=D(100))),
    ),
    (
        "E0720",
        fed(piscofins=PisCofins("01", tp_ret="0"), v_ret_csll=D(1)),
        fed(piscofins=PisCofins("01", tp_ret="4"), v_ret_csll=D(1)),
    ),
    *[
        (
            "E0724",
            fed(piscofins=PisCofins("01", tp_ret=codigo)),
            fed(piscofins=PisCofins("01", tp_ret=codigo), v_ret_csll=D(1)),
        )
        for codigo in ("1", "3", "4", "5", "6", "7", "8", "9")
    ],
    *[
        (
            "E0724",
            fed(piscofins=PisCofins("01", tp_ret="1")),
            fed(piscofins=PisCofins("01", tp_ret=c)),
        )
        for c in ("0", "2")
    ],
    ("E0724", fed(piscofins=PisCofins("01", tp_ret="4")), fed(piscofins=PisCofins("01"))),
    (
        "E0712",
        {**trib(ind_tot_trib="0"), "prestador": ME_EPP},
        {**trib(ind_tot_trib="0"), "prestador": MEI},
    ),
    ("E0713", trib(ind_tot_trib="0"), trib(p_tot_trib_fed=D(1))),
    ("E0713", trib(p_tot_trib_sn=D(6)), {**trib(p_tot_trib_sn=D(6)), "prestador": ME_EPP}),
    (
        "E0710",
        {**trib(p_tot_trib_sn=D(6)), "prestador": MEI},
        {**trib(p_tot_trib_fed=D(6)), "prestador": MEI},
    ),
    *[
        caso
        for regra, campo in (
            ("E0699", "v_ret_cp"),
            ("E0700", "v_ret_irrf"),
            ("E0701", "v_ret_csll"),
        )
        for caso in (
            (regra, fed(**{campo: D(0)}), fed(**{campo: D("0.01")})),
            (regra, fed(**{campo: D(100)}), fed(**{campo: D("99.99")})),
        )
    ],
    ("E0702", trib(v_tot_trib=(D("100.01"), D(0), D(0))), trib(v_tot_trib=(D(100), D(0), D(0)))),
    ("E0703", trib(v_tot_trib=(D(0), D("100.01"), D(0))), trib(v_tot_trib=(D(0), D(100), D(0)))),
    ("E0704", trib(v_tot_trib=(D(0), D(0), D("100.01"))), trib(v_tot_trib=(D(0), D(0), D(100)))),
    (
        "E0902",
        {**NO_99_03, **ibs()},
        {**NO_99_03, **ibs(c_ind_op="020202", imovel=LOCACAO)},
    ),
    ("E0902", {**NO_99_03, **ibs(c_ind_op=None)}, ibs(c_ind_op=None)),
    (
        "E0915",
        {**ibs(c_ind_op="010101"), "c_loc_prestacao": "0000000"},
        {**ibs(), "c_loc_prestacao": "0000000"},
    ),
    ("E0903", ibs(tp_ente_gov="1"), ibs(tp_ente_gov="1", tp_oper="1")),
    ("E0904", ibs(tp_oper="1"), {**ibs(tp_oper="1"), "c_trib_nac": "171201"}),
    ("E0904", ibs(tp_oper="1"), {**ibs(tp_oper="1"), "c_trib_nac": "100501"}),
    *[
        (
            "E0905",
            ibs(tp_ente_gov="1", tp_oper=tipo),
            ibs(tp_ente_gov="1", tp_oper=tipo, ref_nfse=["1" * 50]),
        )
        for tipo in ("2", "3")
    ],
    ("E0906", ibs(ref_nfse=["1" * 50]), ibs()),
    (
        "E0906",
        ibs(tp_ente_gov="1", tp_oper="4", ref_nfse=["1" * 50]),
        ibs(tp_ente_gov="1", tp_oper="4"),
    ),
    ("E0932", ibs(c_ind_op="020101"), ibs(c_ind_op="020101", imovel=COM_UNIDADE)),
    ("E0302", {"c_loc_prestacao": "3550309"}, {"c_loc_prestacao": "3550308"}),
    ("E0302", {"c_loc_prestacao": "9999999"}, {"c_loc_prestacao": "0000000"}),
    # Linha 220 do leiaute: no 22.01, o local pode ser um trecho de rodovia do cadastro do Sistema Nacional.
    (
        "E0302",
        {"c_loc_prestacao": "9900001", "c_trib_nac": "220201"},
        {"c_loc_prestacao": "9900001", "c_trib_nac": "220101"},
    ),
    ("E0372", {"obra": Obra(c_obra="1")}, NA_OBRA),
    ("E0372", {"obra": Obra(c_obra="1")}, {**NO_99_01_01, "obra": Obra(c_obra="1")}),
    (
        "E0382",
        {**OBRA_EXPORTADA, "obra": Obra(endereco=CEP)},
        {**OBRA_EXPORTADA, "obra": OBRA_FORA},
    ),
    ("E0384", OBRA_EXPORTADA, {**OBRA_EXPORTADA, "obra": OBRA_FORA}),
    ("E0386", {**NA_OBRA, "obra": OBRA_FORA}, {**NA_OBRA, "obra": Obra(endereco=CEP)}),
    *[
        (
            "E0931",
            {
                **NA_OBRA,
                "c_trib_nac": codigo,
                **ibs(c_ind_op="020101", imovel=COM_UNIDADE),
            },
            {**NA_OBRA, "c_trib_nac": codigo, **ibs(c_ind_op="020101")},
        )
        for codigo in sorted(SUBITENS_DE_CONSTRUCAO)
    ],
    (
        "E0932",
        {**NA_OBRA, "c_trib_nac": "141403", **ibs(c_ind_op="020101")},
        {**NA_OBRA, "c_trib_nac": "141404", **ibs(c_ind_op="020101", imovel=COM_UNIDADE)},
    ),
    (
        "E0938",
        ibs(c_ind_op="020201", imovel=Imovel("3550308")),
        ibs(c_ind_op="020202", imovel=Imovel("3550308")),
    ),
    (
        "E0938",
        ibs(c_ind_op="020301", imovel=Imovel("3550308")),
        ibs(c_ind_op="020301", imovel=COM_UNIDADE),
    ),
    ("E0928", ibs(imovel=Imovel("3550308")), ibs(c_ind_op="020401", imovel=Imovel("3550308"))),
    (
        "E0936",
        ibs(c_ind_op="020101", imovel=LOCACAO),
        {**NO_99_03, **ibs(c_ind_op="020101", imovel=LOCACAO)},
    ),
    (
        "E0937",
        {**NO_99_03, **ibs(c_ind_op="020101", imovel=COM_UNIDADE)},
        {**NO_99_03, **ibs(c_ind_op="020101", imovel=LOCACAO)},
    ),
]


@pytest.mark.parametrize(
    ("regra", "recusado", "aceito"), CASOS, ids=[f"{i}-{c[0]}" for i, c in enumerate(CASOS)]
)
def test_onb_013_regra_do_conteudo_recusa_e_o_vizinho_passa(
    regra: str, recusado: dict[str, Any], aceito: dict[str, Any]
) -> None:
    with pytest.raises(ErroRegraDps) as recusa:
        construir_dps(entrada(**recusado))
    assert recusa.value.regra == regra, str(recusa.value)
    construir_dps(entrada(**aceito))


@pytest.mark.parametrize("versao", list(VersaoLeiaute), ids=lambda v: v.value)
@pytest.mark.parametrize(
    ("trocas", "grupo", "filhos"),
    [
        ({"info_compl": InfoComplementares(doc_ref="Contrato 9")}, "infoCompl", ["docRef"]),
        (
            {"info_compl": InfoComplementares("ART1", "C", "P", ["1", "2"], "Obs")},
            "infoCompl",
            ["idDocTec", "docRef", "xPed", "gItemPed", "xInfComp"],
        ),
        (ibs(c_cred_pres="01"), "gIBSCBS", ["cCredPres"]),
        (ibs(trib_regular=("000", "000001")), "gIBSCBS", ["gTribRegular"]),
        (ibs(diferimento=(D(1), D(2), D(3))), "gIBSCBS", ["gDif"]),
        (fed(v_ret_irrf=D(1)), "tribFed", ["vRetIRRF"]),
        (trib(bm=replace(BM, v_red_bc=D(5))), "BM", ["nBM", "vRedBCBM"]),
        (
            trib(v_tot_trib=(D(1), D(0), D(2))),
            "vTotTrib",
            ["vTotTribFed", "vTotTribEst", "vTotTribMun"],
        ),
    ],
)
def test_onb_120_grupo_do_leiaute_vai_so_com_o_que_foi_informado(
    trocas: dict[str, Any], grupo: str, filhos: list[str], versao: VersaoLeiaute
) -> None:
    xml = dps_para_bytes(entrada(versao_leiaute=versao, **trocas))
    assert _erros(_schema(versao, "DPS"), xml) == []
    (achado,) = etree.fromstring(xml).iterfind(f".//{{*}}{grupo}")
    assert [etree.QName(filho).localname for filho in achado] == filhos


@pytest.mark.parametrize("versao", list(VersaoLeiaute), ids=lambda v: v.value)
@pytest.mark.parametrize(
    "trocas",
    [
        {**NA_OBRA, "obra": Obra(c_obra="1", insc_imob_fisc="77")},
        {**NA_OBRA, "obra": Obra(c_cib="ABC1234X")},
        {**NA_OBRA, "obra": Obra(endereco=CEP)},
        {**OBRA_EXPORTADA, "obra": OBRA_FORA},
        de_quem_importa("2"),
        de_quem_importa("3"),
    ],
    ids=["cObra", "cCIB", "CEP", "endExt", "tpEmit2", "tpEmit3"],
)
def test_obra_e_importacao_passam_no_xsd_das_duas_versoes(
    trocas: dict[str, Any], versao: VersaoLeiaute
) -> None:
    xml = dps_para_bytes(entrada(versao_leiaute=versao, **trocas))
    assert _erros(_schema(versao, "DPS"), xml) == []


def test_codigo_da_obra_acima_do_tamanho_e_recusado_na_montagem() -> None:
    construir_dps(entrada(**{**NA_OBRA, "obra": Obra(c_obra="1" * 30)}))
    with pytest.raises(ErroDps, match="obra/cObra tem de 1 a 30"):
        construir_dps(entrada(**{**NA_OBRA, "obra": Obra(c_obra="1" * 31)}))


@pytest.mark.parametrize(
    "endereco", [replace(EVENTO_FORA, cep="01001000"), EnderecoSimples("R", "1", "B")]
)
def test_endereco_da_obra_tem_cep_ou_exterior_e_so_um(endereco: EnderecoSimples) -> None:
    with pytest.raises(ErroDps, match="da obra exige CEP ou endereço no exterior"):
        construir_dps(entrada(**{**NA_OBRA, "obra": Obra(endereco=endereco)}))
    with pytest.raises(ErroDps, match="CEP da obra inválido"):
        construir_dps(entrada(**{**NA_OBRA, "obra": Obra(endereco=replace(CEP, cep="0100100"))}))


def test_e0574_nao_se_confunde_com_a_e0427() -> None:
    """A redução acima de vServ viola as duas; a E0574 é a do campo do benefício."""
    violadas = {
        codigo
        for violada, codigo, _, _ in regras_conteudo.regras(
            entrada(**trib(bm=replace(BM, v_red_bc=D("100.01"))))
        )
        if violada
    }
    assert violadas == {"E0427", "E0574"}
    no_limite = regras_conteudo.regras(entrada(**trib(bm=replace(BM, v_red_bc=D(100)))))
    assert not [codigo for violada, codigo, _, _ in no_limite if violada]


def test_condominio_aceita_imovel_com_qualquer_cindop() -> None:
    """E0927 (linha 624): no 99.05 o grupo `imovel` é obrigatório, então a E0928 não se aplica."""
    no_99_05 = entrada(**NO_99_05, **ibs(imovel=Imovel("3550308")))
    assert not [c for violada, c, _, _ in regras_conteudo.regras(no_99_05) if violada]


@pytest.mark.parametrize("tp_emit", ["2", "3"])
def test_quem_importa_nao_responde_pelas_regras_do_prestador(tp_emit: str) -> None:
    """E0530, E0241 e E0293 (linhas 526, 284 e 353) excetuam quem importa; a E0595 (linha 565) vale para todos."""
    fora = {"c_pais_prestacao": "US", "c_loc_prestacao": None}
    construir_dps(entrada(**de_quem_importa(tp_emit, c_trib_nac="030401", **fora)))
    construir_dps(entrada(**de_quem_importa(tp_emit, c_trib_nac="170501")))
    acima = Tributacao(trib_issqn="1", tp_ret_issqn=tp_emit, p_aliq=D(6))
    with pytest.raises(ErroRegraDps) as recusa:
        construir_dps(entrada(**de_quem_importa(tp_emit, tributacao=acima)))
    assert recusa.value.regra == "E0595"


@pytest.mark.parametrize(
    ("trocas", "regra"),
    [
        ({"prestador": Prestador(documento="11222333000181")}, "E0086"),
        (
            {
                "prestador": Prestador(
                    documento="", nif="1", nome=" ", endereco=ENDERECO_NO_EXTERIOR
                )
            },
            "E0122",
        ),
        ({"tomador": Tomador(nome="Com nome", documento="11444777000161")}, "E0225"),
        ({"tomador": Tomador(nome="", nif="1")}, "E0225"),
    ],
)
def test_regra_da_importacao_que_a_rota_nao_alcanca(trocas: dict[str, Any], regra: str) -> None:
    """O contrato já impede estes casos; quem chama a biblioteca direto recebe a mesma regra."""
    with pytest.raises(ErroRegraDps) as recusa:
        construir_dps(entrada(**de_quem_importa(**trocas)))
    assert recusa.value.regra == regra


def test_endereco_do_prestador_do_exterior_incompleto() -> None:
    sem_cidade = replace(ENDERECO_NO_EXTERIOR, cidade="")
    prestador = Prestador(documento="", nif="1", nome="Acme", endereco=sem_cidade)
    with pytest.raises(ErroDps, match="do prestador exige"):
        construir_dps(entrada(**de_quem_importa(prestador=prestador)))


@pytest.mark.parametrize("tp_emit", ["2", "3"])
def test_importacao_sem_o_documento_de_quem_emite(tp_emit: str) -> None:
    quem = "tomador" if tp_emit == "2" else "intermediario"
    for ausente in (None, Tomador(nome="", documento=None)):
        with pytest.raises(ErroDps):
            construir_dps(entrada(**de_quem_importa(tp_emit, **{quem: ausente})))


def test_subitens_que_vedam_o_imovel_sao_os_da_regra() -> None:
    """E0931, linha 621: os onze do item 7; 14.14.03 e 14.14.04 exigem a obra e aceitam o imóvel."""
    assert len(SUBITENS_DE_CONSTRUCAO) == 11
    assert all(codigo.startswith("07") for codigo in SUBITENS_DE_CONSTRUCAO)


def test_toda_regra_tem_caso() -> None:
    codigos = {codigo for _, codigo, _, _ in regras_conteudo.regras(entrada(**_COM_TUDO))}
    provadas = {regra for regra, _, _ in CASOS} | {"E0574"}
    assert codigos <= provadas


_COM_TUDO: dict[str, Any] = {
    **comex(),
    **ibs(),
    "c_trib_nac": "121301",
    "atv_evento": EVENTO,
    "obra": Obra(c_obra="1"),
    "tributacao": Tributacao(v_tot_trib=(D(0), D(0), D(0))),
}


def _codigos_por_linha() -> dict[int, str]:
    """Linha da aba "RN DPS_NFS-e 1.02" -> código do erro (coluna H)."""
    origem = (
        Path(__file__).resolve().parents[1]
        / "sources/oficiais/nfse-nacional-v102-2026-12-14"
        / "anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx"
    )
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(origem) as pacote:
        textos = [
            "".join(t.text or "" for t in item.iter(ns + "t"))
            for item in etree.fromstring(pacote.read("xl/sharedStrings.xml"))
        ]
        alvo = next(
            aba.get(rel)
            for aba in etree.fromstring(pacote.read("xl/workbook.xml")).iter(ns + "sheet")
            if aba.get("name") == "RN DPS_NFS-e 1.02"
        )
        caminho = next(
            r.get("Target")
            for r in etree.fromstring(pacote.read("xl/_rels/workbook.xml.rels"))
            if r.get("Id") == alvo
        )
        planilha = etree.fromstring(pacote.read(f"xl/{caminho}"))
    codigos: dict[int, str] = {}
    for celula in planilha.iter(ns + "c"):
        valor = celula.findtext(ns + "v")
        if re.fullmatch(r"H[0-9]+", celula.get("r")) and celula.get("t") == "s" and valor:
            codigos[int(celula.get("r")[1:])] = textos[int(valor)].strip()
    return codigos


def test_as_linhas_citadas_sao_as_da_planilha() -> None:
    planilha = _codigos_por_linha()
    citacoes = re.findall(
        r'"(E[0-9]{4})(?:/(E[0-9]{4}))?",? .*?# linhas? ([0-9]+)(?: e ([0-9]+))?',
        inspect.getsource(regras_conteudo).replace(",  #", ", #"),
    )
    assert len(citacoes) > 50
    for primeiro, segundo, linha, outra in citacoes:
        assert planilha[int(linha)] == primeiro, linha
        if segundo:
            assert planilha[int(outra)] == segundo, outra


def test_b1_fornecedor_no_exterior_por_nif() -> None:
    """E0498 (linha 510) e `TCInfoPessoa`: o fornecedor do ajuste de base pode ser identificado por NIF."""
    no_exterior = EnderecoExterior(
        "Fifth Avenue", "1", "Manhattan", "US", "10001", "New York", "NY"
    )
    documento = DocumentoAjusteBC(
        "2",
        D(5),
        D(5),
        doc_outro=DocOutro("1", "Recibo"),
        fornecedor=Tomador(nome="Supplier Inc", nif="US123", endereco=no_exterior),
    )
    xml = dps_para_bytes(
        entrada(versao_leiaute=VersaoLeiaute.V1_02, ajuste_bc=AjusteBC(documentos=[documento]))
    )
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), xml) == []
    assert b"<fornec><NIF>US123</NIF>" in xml
    sem_identificacao = replace(documento, fornecedor=Tomador(nome="Supplier Inc"))
    with pytest.raises(ErroDps, match="CNPJ, CPF ou NIF"):
        construir_dps(entrada(ajuste_bc=AjusteBC(documentos=[sem_identificacao])))
