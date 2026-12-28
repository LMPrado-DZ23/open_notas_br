"""Conferência do pedido da NFCom (`app.nfcom.pedido`): cada regra do MOC NFCom 1.00a Anexo I com o caso que passa e
o que recusa, a aritmética NBR 5891 (ONB-013) e os totais com o sinal do `cClass` (MOC Visão Geral §7.7).

Sem banco: as regras são funções puras sobre o pedido.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.dfe_servicos.totais import Regime
from app.nfcom.pedido import (
    DocumentoNFComIn,
    EmitenteNFComIn,
    ImpostoNFComIn,
    ProdNFComIn,
    calcular_totais,
    conferir,
)
from pydantic import ValidationError

from notasbr.chave import calcular_dv
from tests import nfcom_comum as c

EM_2026 = datetime(2026, 12, 13, 13, 0, tzinfo=UTC)
EM_2027 = datetime(2027, 3, 1, 3, 0, tzinfo=UTC)


def _conferir(
    documento: dict[str, Any],
    *,
    emitente: dict | None = None,
    momento=EM_2026,
    ambiente: str = "homologacao",
):
    return conferir(
        EmitenteNFComIn.model_validate(emitente or c.emitente()),
        DocumentoNFComIn.model_validate(documento),
        dh_emissao=momento,
        ambiente=ambiente,
    )


def _recusa(documento: dict[str, Any], **kwargs) -> tuple[str, list[dict]]:
    with pytest.raises(ErroDeCliente) as erro:
        _conferir(documento, **kwargs)
    return erro.value.codigo, erro.value.extras["detalhes"]


def _regras(documento: dict[str, Any], **kwargs) -> list[str]:
    codigo, detalhes = _recusa(documento, **kwargs)
    assert codigo == "REGRA_LEIAUTE", detalhes
    return [d["regra"] for d in detalhes]


def test_pedido_minimo_passa_e_os_totais_sao_os_do_motor() -> None:
    totais = _conferir(c.documento())

    assert (totais.vProd, totais.vBC, totais.vICMS, totais.vPIS, totais.vCOFINS, totais.vNF) == (
        10000,
        10000,
        1800,
        65,
        300,
        10000,
    )
    assert totais.vTotDFe == 10000 and totais.ibscbs is None


class TestEsquema:
    def test_destinatario_com_dois_identificadores(self) -> None:
        documento = c.documento()
        documento["dest"]["CNPJ"] = "11222333000181"
        with pytest.raises(ValidationError, match="exatamente um de CNPJ, CPF e idOutros"):
            DocumentoNFComIn.model_validate(documento)

    def test_terminal_principal_pela_metade(self) -> None:
        documento = c.documento()
        documento["assinante"]["NroTermPrinc"] = "5133334444"
        with pytest.raises(ValidationError, match="NroTermPrinc e cUFPrinc"):
            DocumentoNFComIn.model_validate(documento)

    def test_valor_unitario_em_centavos_ou_decimal_nunca_os_dois(self) -> None:
        prod = c.item()["prod"]
        with pytest.raises(ValidationError, match="vItem_cents e vItem_dec"):
            ProdNFComIn.model_validate({**prod, "vItem_dec": "100.00"})
        decimal = ProdNFComIn.model_validate(
            {**{k: v for k, v in prod.items() if k != "vItem_cents"}, "vItem_dec": "0.12345678"}
        )
        assert str(decimal.valor_unitario) == "0.12345678"

    def test_um_grupo_de_icms_ou_indsemcst(self) -> None:
        with pytest.raises(ValidationError, match="exatamente um de ICMS00"):
            ImpostoNFComIn.model_validate({})
        sem_cst = ImpostoNFComIn.model_validate({"indSemCST": "1"})
        assert sem_cst.icms is None

    def test_periodo_de_uso_pela_metade(self) -> None:
        documento = c.documento()
        documento["gFat"]["dPerUsoIni"] = "2026-11-01"
        with pytest.raises(ValidationError, match="dPerUsoIni e dPerUsoFim"):
            DocumentoNFComIn.model_validate(documento)


class TestCapacidade:
    @pytest.mark.parametrize(("campo", "valor"), [("tpFat", "1"), ("tpFat", "2")])
    def test_fora_desta_entrega_e_409(self, campo: str, valor: str) -> None:
        documento = c.documento()
        documento["ide"][campo] = valor
        codigo, detalhes = _recusa(documento)
        assert codigo == "CAPACIDADE_INDISPONIVEL"
        assert detalhes[0]["capacidade"] == f"{campo}={valor}"


class TestRegrasDoAnexoI:
    def test_g20_g21_g29_g30_municipio_e_uf(self) -> None:
        documento = c.documento()
        documento["dest"]["enderDest"]["cMun"] = "9999999"
        documento["ide"]["cMunFG"] = "9999998"
        emitente = c.emitente()
        emitente["enderEmit"]["cMun"] = "3550308"
        regras = _regras(documento, emitente=emitente)
        assert "G20/G21 (rejeições 407/408): código de município diverge da UF" in regras
        assert "G29/G30 (rejeições 405/406): município inexistente" in regras
        assert "município do fato gerador inexistente" in regras

    def test_uf_fora_da_tabela_do_ibge(self) -> None:
        emitente = c.emitente()
        emitente["enderEmit"]["UF"] = "XX"
        assert "UF fora da tabela do IBGE" in _regras(c.documento(), emitente=emitente)

    @pytest.mark.parametrize(
        ("dest", "regra"),
        [
            ({"CPF": None, "idOutros": "PASSAPORTE1", "IE": "123456"}, "G24 (rejeição 424)"),
            ({"indIEDest": "1"}, "G25 (rejeição 426)"),
            ({"indIEDest": "1", "IE": "ISENTO"}, "G25 (rejeição 426)"),
            ({"indIEDest": "2", "IE": "123456"}, "G26 (rejeição 420)"),
            ({"indIEDest": "9", "IE": "123456"}, "G27 (rejeição 431)"),
        ],
    )
    def test_g24_a_g27_ie_do_destinatario(self, dest: dict, regra: str) -> None:
        documento = c.documento()
        documento["dest"].update(dest)
        assert _regras(documento) == [regra]

    @pytest.mark.parametrize(
        ("dest"), [{"indIEDest": "1", "IE": "123456"}, {"indIEDest": "2", "IE": "ISENTO"}]
    )
    def test_ie_coerente_passa(self, dest: dict) -> None:
        documento = c.documento()
        documento["dest"].update(dest)
        _conferir(documento)

    def test_g34a_g35_g36a_contrato_e_terminal(self) -> None:
        documento = c.documento()
        documento["assinante"].update(
            {
                "nContrato": None,
                "dContratoFim": "2024-12-31",
                "NroTermPrinc": "5133334444",
                "cUFPrinc": "35",
            }
        )
        regras = _regras(documento)
        assert regras.count("G34a (rejeição 537)") == 1
        assert "G36a (rejeição 535)" in regras
        documento["assinante"]["dContratoIni"] = None
        assert _regras(documento).count("G34a (rejeição 537)") == 2

        coerente = c.documento()
        coerente["assinante"].update({"dContratoFim": "2024-12-31"})
        assert _regras(coerente) == ["G35 (rejeição 425)"]

    def test_g78_fatura_obrigatoria_salvo_pre_pago(self) -> None:
        documento = c.documento()
        documento.pop("gFat")
        assert _regras(documento) == ["G78 (rejeição 270)"]
        documento["ide"]["indPrePago"] = "1"
        _conferir(documento)

    def test_g84_g105a_g105b_cfop(self) -> None:
        documento = c.documento()
        sem_cfop = c.item()
        sem_cfop["prod"]["CFOP"] = None
        sem_cst = c.item()
        sem_cst["imposto"] = {"indSemCST": "1"}
        fora = c.item()
        fora["prod"]["CFOP"] = "5102"
        documento["det"] = [sem_cfop, sem_cst, fora]
        documento["total"].update({"vProd_cents": 30000, "vNF_cents": 30000})
        documento["total"]["ICMSTot"].update({"vBC_cents": 20000, "vICMS_cents": 3600})
        documento["total"].update({"vPIS_cents": 130, "vCOFINS_cents": 600})
        assert _regras(documento) == [
            "G105a (rejeição 540)",
            "G105b (rejeição 541)",
            "G84 (rejeição 433)",
        ]

    def test_g86_valor_do_item_com_tolerancia_de_cinco_centavos(self) -> None:
        documento = c.documento()
        documento["det"][0]["prod"].update({"vDesc_cents": 1000, "vOutro_cents": 205})
        documento["det"][0]["prod"]["vProd_cents"] = 9200
        documento["total"].update(
            {"vProd_cents": 9200, "vNF_cents": 9200, "vDesc_cents": 1000, "vOutro_cents": 205}
        )
        # 100,00 - 10,00 + 2,05 = 92,05: 92,00 está dentro dos cinco centavos.
        _conferir(documento)
        documento["det"][0]["prod"]["vProd_cents"] = 9199
        documento["total"].update({"vProd_cents": 9199, "vNF_cents": 9199})
        codigo, detalhes = _recusa(documento)
        assert codigo == "REGRA_LEIAUTE" and detalhes[0]["esperado"] == "9205"


class TestAritmetica:
    def test_icms_fcp_pis_cofins_fust_funttel_pelo_nbr_5891(self) -> None:
        documento = c.documento()
        imposto = documento["det"][0]["imposto"]
        imposto["ICMS00"].update({"vICMS_cents": 1799, "pFCP_ppm": 20000, "vFCP_cents": 201})
        imposto["PIS"]["vPIS_cents"] = 66
        imposto["COFINS"]["vCOFINS_cents"] = 301
        imposto["FUST"] = {"vBC_cents": 10000, "pFUST_ppm": 10000, "vFUST_cents": 101}
        imposto["FUNTTEL"] = {"vBC_cents": 10000, "pFUNTTEL_ppm": 5000, "vFUNTTEL_cents": 51}
        codigo, detalhes = _recusa(documento)
        assert codigo == "TRIBUTO_INCONSISTENTE"
        assert [d["grupo"] for d in detalhes] == [
            "ICMS00",
            "ICMS00.FCP",
            "PIS",
            "COFINS",
            "FUST",
            "FUNTTEL",
        ]
        assert detalhes[0] == {
            "item": 1,
            "grupo": "ICMS00",
            "esperado": 1800,
            "recebido": 1799,
            "regra": "NBR 5891 (nbr5891-half-even-v1); MOC NFCom 1.00a Anexo I, G99 a G104",
        }

    def test_icms90_sem_valores_nao_tem_conta(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["ICMS00"] = None
        documento["det"][0]["imposto"]["ICMS90"] = {"CST": "90"}
        documento["total"]["ICMSTot"].update({"vBC_cents": 0, "vICMS_cents": 0})
        _conferir(documento)

    def test_ibscbs_por_parcela_e_vibs_igual_a_soma(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["IBSCBS"] = _ibscbs(vIBSUF=11, vIBSMun=1, vIBS=13, vCBS=91)
        documento["total"]["IBSCBSTot"] = _ibscbs_tot(vIBSUF=11, vIBSMun=1, vIBS=13, vCBS=91)
        codigo, detalhes = _recusa(documento)
        assert codigo == "TRIBUTO_INCONSISTENTE"
        assert [d["grupo"] for d in detalhes] == ["gIBSUF", "gIBSMun", "gCBS", "gIBSCBS.vIBS"]

    def test_ibscbs_sem_valores_so_classifica(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["IBSCBS"] = {"CST": "410", "cClassTrib": "410001"}
        assert _conferir(documento).ibscbs is None


def _ibscbs(
    *,
    vIBSUF: int = 10,
    vIBSMun: int = 0,
    vIBS: int = 10,
    vCBS: int = 90,
    aliquotas: tuple[int, int, int] = (1000, 0, 9000),
) -> dict:
    """IBS 0,1 % (UF) e 0 % (município) e CBS 0,9 % sobre R$ 100,00 (NT 2026.004 §3, 2026)."""
    uf, municipio, cbs = aliquotas
    return {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": 10000,
            "gIBSUF": {"pIBSUF_ppm": uf, "vIBSUF_cents": vIBSUF},
            "gIBSMun": {"pIBSMun_ppm": municipio, "vIBSMun_cents": vIBSMun},
            "vIBS_cents": vIBS,
            "gCBS": {"pCBS_ppm": cbs, "vCBS_cents": vCBS},
        },
    }


def _ibscbs_tot(
    *, vBC: int = 10000, vIBSUF: int = 10, vIBSMun: int = 0, vIBS: int = 10, vCBS: int = 90
) -> dict:
    return {
        "vBCIBSCBS_cents": vBC,
        "gIBS": {
            "gIBSUF": {"vIBSUF_cents": vIBSUF},
            "gIBSMun": {"vIBSMun_cents": vIBSMun},
            "vIBS_cents": vIBS,
        },
        "gCBS": {"vCBS_cents": vCBS},
    }


class TestTotais:
    def test_cada_total_divergente_e_ausencia_nao_vira_zero(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["FUST"] = {
            "vBC_cents": 10000,
            "pFUST_ppm": 10000,
            "vFUST_cents": 100,
        }
        documento["total"].update({"vProd_cents": 9999, "vPIS_cents": 64, "vTotDFe_cents": 1})
        codigo, detalhes = _recusa(documento)
        assert codigo == "TOTAL_DIVERGENTE"
        assert {d["tag"]: (d["esperado"], d["recebido"]) for d in detalhes} == {
            "total.vProd_cents": (10000, 9999),
            "total.vPIS_cents": (65, 64),
            "total.vFUST_cents": (100, None),
            "total.vTotDFe_cents": (10000, 1),
        }

    def test_ibscbstot_obrigatorio_com_grupo_nos_itens_e_conferido(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["IBSCBS"] = _ibscbs()
        codigo, detalhes = _recusa(documento)
        assert (
            codigo == "TOTAL_DIVERGENTE" and detalhes[0]["tag"] == "total.IBSCBSTot.vBCIBSCBS_cents"
        )
        documento["total"]["IBSCBSTot"] = _ibscbs_tot()
        totais = _conferir(documento)
        assert totais.ibscbs is not None and totais.ibscbs.vIBS == 10 and totais.vTotDFe == 10000

    def test_ibscbstot_informado_sem_grupo_nos_itens_e_recusado(self) -> None:
        """NT 2025.001 §8, regra 001: também zerado, nunca some do XML em silêncio."""
        for total in (_ibscbs_tot(), _ibscbs_tot(vBC=0, vIBSUF=0, vIBS=0, vCBS=0)):
            documento = c.documento()
            documento["total"]["IBSCBSTot"] = total
            (regra,) = _regras(documento)
            assert "regra 001 (rejeição 348" in regra

    def test_vtotdfe_soma_ibs_e_cbs_desde_a_incidencia(self) -> None:
        documento = c.documento()
        # 2027: 0,05 % na UF e 0,05 % no município (NT 2026.004 §3); CBS de 10,4 %.
        documento["det"][0]["imposto"]["IBSCBS"] = _ibscbs(
            vIBSUF=5, vIBSMun=5, vCBS=1040, aliquotas=(500, 500, 104000)
        )
        documento["total"]["IBSCBSTot"] = _ibscbs_tot(vIBSUF=5, vIBSMun=5, vCBS=1040)
        documento["total"]["vTotDFe_cents"] = 11050
        assert _conferir(documento, momento=EM_2027).vTotDFe == 11050

    def test_cclass_de_deducao_entra_negativo_e_soma_negativa_recusa(self) -> None:
        documento = c.documento()
        desconto = c.item()
        desconto["prod"].update({"cClass": "5900501", "vItem_cents": 3000, "vProd_cents": 3000})
        desconto["imposto"] = {"indSemCST": "1"}
        desconto["prod"]["CFOP"] = None
        documento["det"].append(desconto)
        documento["total"].update({"vProd_cents": 7000, "vNF_cents": 7000})
        assert (
            calcular_totais(
                DocumentoNFComIn.model_validate(documento),
                regime=Regime(date(2027, 2, 28), homologacao=True),
            ).vProd
            == 7000
        )
        _conferir(documento)

        # Soma zero não é negativa.
        desconto["prod"].update({"vItem_cents": 10000, "vProd_cents": 10000})
        documento["total"].update({"vProd_cents": 0, "vNF_cents": 0})
        _conferir(documento)

        desconto["prod"].update({"vItem_cents": 30000, "vProd_cents": 30000})
        documento["total"].update({"vProd_cents": 0, "vNF_cents": 0})
        regras = [d["regra"] for d in _recusa(documento)[1]]
        assert regras == [
            "G135 (rejeição 514): soma negativa",
            "XSD do leiaute: o campo não admite valor negativo: soma negativa",
        ]

    def test_capacidade_vem_antes_das_outras_recusas(self) -> None:
        documento = c.documento()
        documento["ide"]["tpFat"] = "2"
        documento["total"]["vNF_cents"] = 1
        assert _recusa(documento)[0] == "CAPACIDADE_INDISPONIVEL"


def test_ponto_9_desconto_e_outras_despesas_levam_o_sinal_do_cclass() -> None:
    """Anexo I, observação geral do grupo de totais: **cada** campo do total é a soma do campo nos itens com o sinal
    do cClass (test_nfcom_fontes confere a frase); vDesc e vOutro não são exceção."""
    documento = c.documento()
    deducao = c.item()
    deducao["prod"].update(
        {"cProd": "DED", "xProd": "DEDUCAO", "cClass": "5900501", "CFOP": None, "vItem_cents": 1300}
    )
    deducao["prod"].update({"vDesc_cents": 300, "vOutro_cents": 100, "vProd_cents": 1100})
    deducao["imposto"] = {"indSemCST": "1"}
    documento["det"].append(deducao)
    doc = DocumentoNFComIn.model_validate(documento)

    totais = calcular_totais(doc, regime=Regime(date(2027, 2, 28), homologacao=True))

    assert (totais.vDesc, totais.vOutro, totais.vProd) == (-300, -100, 10000 - 1100)


def test_ponto_9_infcpl_tem_o_tamanho_do_xsd() -> None:
    """`infCpl` (nfcomTiposBasico_v1.00.xsd): 0 a 5 ocorrências de 1 a 3000 caracteres."""
    documento = c.documento()
    documento["infAdic"] = {"infCpl": ["x" * 3000]}
    DocumentoNFComIn.model_validate(documento)
    for invalido in (["x" * 3001], [""]):
        documento["infAdic"] = {"infCpl": invalido}
        with pytest.raises(ValidationError, match="infCpl"):
            DocumentoNFComIn.model_validate(documento)


def _chave_anterior() -> str:
    """Chave de uma NFCom anterior do mesmo emitente (nov/2026, número 7), referida pelo ajuste."""
    base = f"432611{c.emitente()['CNPJ']}620010000000071" + "01234567"
    return base + calcular_dv(base)


class TestTabelasDaSvrs:
    """`app.rtc` ligado à NFCom: a tabela de cClass da NFCom (Portal SVRS, `nfcom-cclass.html`) com os indicadores
    do MOC NFCom 1.00a, Anexo I (G83, G87, G88, G89 e G100), e CST e cClassTrib pela tabela da SVRS com o indicador
    por documento (`Contexto.modelo` = "nfcom"), NT NFCom 2025.001 RTC v1.14a, regras 002, 003, 004 e 004-a (p. 9).

    Os códigos vêm da tabela extraída (`app/tax/data/tabelas_rtc_svrs.json`): 0500101 é o primeiro pré-pago,
    1200101 o único de faturamento centralizado, 1300101 o único de cofaturamento. O exemplo antigo de dedução
    (5000101) não existe na tabela da NFCom (as deduções são 5900101 a 5900501): os testes de dedução passaram a
    usar 5900501 ("Outras deduções").
    """

    def _com_cclass(self, cclass: str, **ide: str) -> dict[str, Any]:
        documento = c.documento()
        documento["det"][0]["prod"]["cClass"] = cclass
        documento["ide"].update(ide)
        return documento

    def _nao_tributado(self, documento: dict[str, Any], **icms90: int) -> dict[str, Any]:
        imposto = documento["det"][0]["imposto"]
        del imposto["ICMS00"]
        imposto["ICMS90"] = {"CST": "90", **icms90}
        documento["total"]["ICMSTot"] = {
            "vBC_cents": 0,
            "vICMS_cents": icms90.get("vICMS_cents", 0),
        }
        return documento

    def test_cclass_fora_da_tabela_da_nfcom(self) -> None:
        regras = _regras(self._com_cclass("0931001"))
        assert regras == [
            "MOC NFCom 1.00a, Anexo I, G83 (rejeição 276, p. 15): cClass fora da tabela da NFCom"
        ]
        _conferir(self._com_cclass("0100201"))

    def test_pre_pago_exige_o_indicador(self) -> None:
        assert [r.split(": ")[0] for r in _regras(self._com_cclass("0500101"))] == [
            "MOC NFCom 1.00a, Anexo I, G87 (rejeição 522, p. 15)"
        ]
        _conferir(self._com_cclass("0500101", indPrePago="1"))

    def test_faturamento_centralizado_nao_e_tributado(self) -> None:
        assert [r.split(": ")[0] for r in _regras(self._com_cclass("1200101"))] == [
            "MOC NFCom 1.00a, Anexo I, G89 (rejeição 269, p. 15)"
        ]
        destacado = self._nao_tributado(self._com_cclass("1200101"), vICMS_cents=0)
        assert "G89" in _regras(destacado)[0]
        _conferir(self._nao_tributado(self._com_cclass("1200101")))

    def test_faturamento_centralizado_so_na_normal_ou_substituicao(self) -> None:
        ajuste = self._nao_tributado(self._com_cclass("1200101", finNFCom="4"))
        ajuste["det"][0].update({"chNFComAnt": _chave_anterior(), "nItemAnt": "1"})
        del ajuste["gFat"]
        regras = _regras(ajuste)
        assert [r for r in regras if "G88" in r] == [
            "MOC NFCom 1.00a, Anexo I, G88 (rejeição 277, p. 15): cClass de faturamento centralizado só na NFCom"
            " normal ou de substituição"
        ], regras

    def test_cofaturamento_e_capacidade_por_falta_do_cnpjld(self) -> None:
        codigo, detalhes = _recusa(self._nao_tributado(self._com_cclass("1300101")))
        assert codigo == "CAPACIDADE_INDISPONIVEL"
        assert detalhes[0]["capacidade"] == "cClass=1300101" and "G100" in detalhes[0]["motivo"]

    @pytest.mark.parametrize(
        ("cst", "cclasstrib", "regra"),
        [
            ("550", "550020", "regra 004-a (rejeição 388"),
            ("999", "999001", "regra 002 (rejeição 311"),
            ("000", "000999", "regra 003 (rejeição 312"),
            ("000", "410001", "regra 004 (rejeição 313"),
        ],
        ids=["so-na-nfe", "cst-inexistente", "classificacao-inexistente", "cst-incompativel"],
    )
    def test_cst_e_cclasstrib_pela_tabela_da_svrs(
        self, cst: str, cclasstrib: str, regra: str
    ) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["IBSCBS"] = {"CST": cst, "cClassTrib": cclasstrib}
        regras = _regras(documento)
        assert any(regra in r for r in regras), regras

    def test_classificacao_permitida_na_nfcom_passa(self) -> None:
        documento = c.documento()
        documento["det"][0]["imposto"]["IBSCBS"] = {"CST": "820", "cClassTrib": "820008"}
        _conferir(documento)


class TestAliquotasPorAnoEAmbiente:
    """NT NFCom 2026.004 v1.02 §3 (pp. 6-8): 316, 321 e 326. Em 2026 as alíquotas de 2027 só valem em homologação."""

    DE_2027 = (500, 500, 9000)

    def _com(self, aliquotas: tuple[int, int, int], **prod: str) -> dict[str, Any]:
        uf, municipio, cbs = (ppm // 100 for ppm in aliquotas)
        documento = c.documento()
        documento["det"][0]["prod"].update(prod)
        documento["det"][0]["imposto"]["IBSCBS"] = _ibscbs(
            vIBSUF=uf, vIBSMun=municipio, vIBS=uf + municipio, vCBS=cbs, aliquotas=aliquotas
        )
        documento["total"]["IBSCBSTot"] = _ibscbs_tot(
            vIBSUF=uf, vIBSMun=municipio, vIBS=uf + municipio, vCBS=cbs
        )
        return documento

    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao", "producao"])
    def test_as_de_2026_valem_em_todo_ambiente(self, ambiente: str) -> None:
        _conferir(self._com((1000, 0, 9000)), ambiente=ambiente)

    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao"])
    def test_as_de_2027_passam_em_homologacao_em_2026(self, ambiente: str) -> None:
        _conferir(self._com(self.DE_2027), ambiente=ambiente)

    def test_as_de_2027_sao_recusadas_em_producao_em_2026(self) -> None:
        codigo, detalhes = _recusa(self._com(self.DE_2027), ambiente="producao")
        assert codigo == "REGRA_LEIAUTE"
        assert [(d["regra"], d["esperado"], d["recebido"]) for d in detalhes] == [
            ("NT NFCom 2026.004 v1.02 §3 (rejeição 316, pp. 6-7)", [1000], 500),
            ("NT NFCom 2026.004 v1.02 §3 (rejeição 321, p. 7)", [0], 500),
        ]

    def test_cbs_fora_da_lei_e_recusada(self) -> None:
        assert _regras(self._com((1000, 0, 8000))) == [
            "NT NFCom 2026.004 v1.02 §3 (rejeição 326, pp. 7-8)"
        ]

    def test_as_de_2026_nao_valem_em_2027(self) -> None:
        documento = self._com((1000, 0, 9000))
        regras = _regras(documento, momento=EM_2027)
        assert [r in regra for r, regra in zip(("316", "321", "326"), regras, strict=True)] == [
            True
        ] * 3

    @pytest.mark.parametrize(
        ("momento", "aliquotas", "esperado"),
        [
            (EM_2026, (1000, 0, 0), None),
            (EM_2026, (1000, 0, 9000), None),
            (EM_2026, (1000, 0, 8000), [0, 9000, 104000]),
            (EM_2027, (500, 500, 0), None),
            (EM_2027, (500, 500, 104000), [0]),
        ],
        ids=["zero-em-2026", "0,9-em-2026", "0,8-em-2026", "zero-em-2027", "10,4-em-2027"],
    )
    def test_cbs_do_excesso_de_sublimite(self, momento, aliquotas, esperado) -> None:
        """NT NFCom 2026.005 v1.02, §6: com CRT 2 sem tpRegimeIBSCBS, o pCBS pode ser zero em 2026 (regra 05, exceção 2) e
        deve ser zero de 2027 em diante (regra 06, exceção 3)."""
        documento = self._com(aliquotas)
        documento["det"][0]["imposto"]["IBSCBS"]["gTribSN"] = {
            "gCBSSN": {"pCBSSN_ppm": 4560, "vCBSSN_cents": 46}
        }
        documento["total"]["IBSCBSTot"]["gTribSN"] = {"vIBSSN_cents": 0, "vCBSSN_cents": 46}
        emitente = {**c.emitente(), "CRT": "2"}
        if esperado is None:
            _conferir(documento, emitente=emitente, momento=momento)
            return
        _codigo, (detalhe,) = _recusa(documento, emitente=emitente, momento=momento)
        assert (detalhe["esperado"], detalhe["recebido"]) == (esperado, aliquotas[2])
        assert "NT NFCom 2026.005 v1.02 §6, regras 05 e 06 (rejeição 326" in detalhe["regra"]

    @pytest.mark.parametrize("regime", [{"CRT": "1", "tpRegimeIBSCBS": "1"}, {"CRT": "3"}])
    def test_cbs_zero_de_2027_e_recusada_fora_do_excesso_de_sublimite(self, regime: dict) -> None:
        documento = self._com((500, 500, 0))
        _codigo, (detalhe,) = _recusa(
            documento, emitente={**c.emitente(), **regime}, momento=EM_2027
        )
        assert (detalhe["esperado"], detalhe["recebido"]) == ([104000], 0)

    @pytest.mark.parametrize(
        ("cclass", "municipio_emitente", "passa"),
        [
            ("0600101", "1302603", True),
            ("0100101", "1302603", False),
            ("0600101", "1304062", False),
        ],
        ids=["permite", "cclass-nao-permite", "fora-da-area"],
    )
    def test_cbs_zero_so_na_area_incentivada_com_cclass_que_permite(
        self, cclass: str, municipio_emitente: str, passa: bool
    ) -> None:
        documento = self._com((1000, 0, 0), cClass=cclass)
        documento["ide"]["cMunFG"] = "1302603"  # Manaus
        emitente = c.emitente()
        emitente["enderEmit"].update({"cMun": municipio_emitente, "UF": "AM", "CEP": "69005070"})
        if passa:
            _conferir(documento, emitente=emitente)
            return
        assert any("326" in regra for regra in _regras(documento, emitente=emitente))

    def test_nenhum_cclasstrib_da_nfcom_tem_tributacao_regular(self) -> None:
        """A exceção da tributação regular (alíquota zero) não é conferida: hoje nenhum código da NFCom a tem."""
        from app.rtc import tabelas

        codigos = [item["codigo"] for item in tabelas._dados()["classificacoes"]]
        vigentes = [tabelas.classificacao(codigo, EM_2026.date()) for codigo in codigos]
        assert not [v.codigo for v in vigentes if v and "nfcom" in v.documentos and v.trib_regular]
