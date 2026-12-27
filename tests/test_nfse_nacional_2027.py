"""NFS-e nacional de 2027 (ONB-R27-09 e 19): a nota simulada sai da DPS enviada, e o contrato devolve os valores dela.

Contas do Anexo I v1.02 de 10/12/2026 (leiaute, linhas 5 e 43 a 90). Os casos 09-a a 09-d usam ISS de 5%, CBS de 10,4%
(Resolução do Senado 61/2026 menos 0,1 ponto, LC 214/2025, art. 347) e IBS de 0,05% + 0,05% (art. 344).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.api.v2 import nfse as rota_nfse
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.prova import apurado_pela_autoridade_nfse, totais_do_ibs_cbs_nfse
from app.db.models.enums import AmbienteFiscal
from app.nfse import nota_simulada
from app.nfse.adapter import SefinMockAdapter
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    AjusteBC,
    AjusteLocacaoImovel,
    BeneficioMunicipal,
    DocOutro,
    DocumentoAjusteBC,
    Endereco,
    ExigibilidadeSuspensa,
    Ibscbs,
    Imovel,
    LocacaoImovel,
    PisCofins,
    Prestador,
    Tomador,
    Tributacao,
    TributosFederais,
    UnidadeImobiliaria,
    dps_para_bytes,
)
from app.nfse.leiaute import perfil
from app.nfse.leitura import decompor_chave
from app.nfse.signer import assinar_dps
from app.tributario.reforma import Aliquota
from lxml import etree

from tests.apoio_relogio import acertar_relogio
from tests.contrato_v2_nfse_comum import corpo
from tests.test_contrato_v2_nfse_conteudo import (
    dps_enviadas,
    emitir,
    ler,
    normal,
    sefin,
    tenant,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_integracoes import cabecalho, pronto
from tests.test_nfse_leiaute_102 import _entrada, _erros, _schema
from tests.test_nfse_regras_conteudo import NO_EXTERIOR

__all__ = ["normal", "pronto", "sefin", "tenant"]

CNPJ = "11222333000181"
AMBIENTE = {
    VersaoLeiaute.V1_01: AmbienteFiscal.HOMOLOGACAO,
    VersaoLeiaute.V1_02: AmbienteFiscal.PRODUCAO,
}
DOIS_LEIAUTES = pytest.mark.parametrize("versao", list(VersaoLeiaute))
#: serviço, competência, base do IBS/CBS, CBS, IBS da UF, IBS do município e total, em centavos.
CASOS = {
    "09-a": (100000, date(2027, 1, 1), 95000, 9880, 48, 48, 109976),
    "09-b": (90930, date(2027, 1, 1), 86384, 8984, 43, 43, 100000),
    "09-c": (8183, date(2027, 1, 1), 7774, 808, 4, 4, 8999),
    "09-d": (100000, date(2026, 12, 31), 95000, 855, 95, 0, 100000),
}


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _dps(certificado, versao: VersaoLeiaute = VersaoLeiaute.V1_02, **extra: Any) -> bytes:
    campos: dict[str, Any] = {
        "ambiente": AMBIENTE[versao],
        "versao_leiaute": versao,
        "dh_emi": datetime(2028, 3, 2, 10, 0, tzinfo=FUSO_BR),
        "d_compet": date(2027, 1, 1),
        "valor": Decimal("1000.00"),
        "tributacao": Tributacao(p_aliq=Decimal("5")),
    }
    return assinar_dps(dps_para_bytes(_entrada(**{**campos, **extra})), certificado)


def _nota(certificado, versao: VersaoLeiaute = VersaoLeiaute.V1_02, **extra: Any) -> dict[str, Any]:
    """O que se lê da nota simulada, já conferida no XSD oficial da versão."""
    dps = _dps(certificado, versao, **extra)
    xml = SefinMockAdapter(AMBIENTE[versao]).emitir(dps).nfse_xml
    assert _erros(_schema(versao, "NFSe"), xml) == []
    apurado = apurado_pela_autoridade_nfse(xml.decode())
    assert apurado is not None
    return apurado


def _ibs(classe: str = "000001", **extra: Any) -> Ibscbs:
    return Ibscbs(c_ind_op="100301", c_class_trib=classe, c_nbs="101011100", **extra)


# ---------------------------------------------------------------------------- 19: a nota sai da DPS


@DOIS_LEIAUTES
@pytest.mark.parametrize("caso", sorted(CASOS))
def test_onb_r27_19_nota_simulada_passa_no_xsd_e_calcula_pela_data(
    certificado, versao, caso
) -> None:
    servico, competencia, base, cbs, uf, mun, total = CASOS[caso]
    apurado = _nota(certificado, versao, valor=Decimal(servico) / 100, d_compet=competencia)
    assert apurado["vLiq_cents"] == apurado["vBC_cents"] == servico
    assert apurado["pAliqAplic_ppm"] == 50000
    assert apurado["vISSQN_cents"] == servico - base
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == base
    assert apurado["IBSCBS"]["totCIBS"] == {
        "vTotNF_cents": total,
        "gIBS": {
            "vIBSTot_cents": uf + mun,
            "gIBSUFTot": {"vIBSUF_cents": uf},
            "gIBSMunTot": {"vIBSMun_cents": mun},
        },
        "gCBS": {"vCBS_cents": cbs},
    }


@DOIS_LEIAUTES
def test_onb_r27_19_a_dps_vai_inteira_e_sem_mudanca(certificado, versao) -> None:
    dps = _dps(certificado, versao, serie=7, n_dps=42)
    xml = SefinMockAdapter(AMBIENTE[versao]).emitir(dps).nfse_xml
    na_nota = etree.fromstring(xml).find("{*}infNFSe/{*}DPS")
    assert na_nota is not None
    # A canonicalização da assinatura: igual aqui, a assinatura da DPS continua conferindo dentro da nota.
    enviada, embutida = (
        etree.tostring(no, method="c14n", exclusive=True) for no in (etree.fromstring(dps), na_nota)
    )
    assert embutida == enviada
    inf = na_nota.find("{*}infDPS")
    assert inf.findtext("{*}toma/{*}CPF") == "11144477735"
    assert inf.findtext("{*}valores/{*}trib/{*}tribMun/{*}pAliq") == "5.00"
    assert etree.fromstring(xml).findtext("{*}infNFSe/{*}nNFSe") == "42"


@DOIS_LEIAUTES
@pytest.mark.parametrize(("documento", "tipo"), [(CNPJ, "2"), ("11144477735", "1")])
def test_onb_r27_19_chave_no_formato_real(certificado, versao, documento, tipo) -> None:
    """Linha 5 (E1263): município, ambiente, tipo e inscrição, número, AAMM; no 1.02, também a série."""
    dps = _dps(certificado, versao, serie=7, n_dps=42, prestador=Prestador(documento=documento))
    adapter = SefinMockAdapter(AMBIENTE[versao])
    resposta = adapter.emitir(dps)
    chave = resposta.chave_acesso
    assert perfil(versao).chave_valida(chave)
    assert chave[:9] == f"35503082{tipo}"
    assert chave[9:23] == documento.zfill(14)
    assert chave[23:36] == f"{42:013d}"
    assert chave[36:40] == "2803"
    emitente = etree.fromstring(resposta.nfse_xml).find("{*}infNFSe/{*}emit")
    assert emitente.findtext("{*}CNPJ" if tipo == "2" else "{*}CPF") == documento
    if versao is VersaoLeiaute.V1_02:
        assert decompor_chave(chave, versao).serie_dps == "00007"
    # A mesma DPS dá a mesma chave; outra série ou outro número, outra.
    assert SefinMockAdapter(AMBIENTE[versao]).emitir(dps).chave_acesso == chave
    outra = _dps(certificado, versao, serie=8, n_dps=42, prestador=Prestador(documento=documento))
    assert adapter.emitir(outra).chave_acesso != chave


def test_onb_r27_19_cnpj_alfanumerico_so_cabe_na_chave_do_1_02() -> None:
    identificador = f"DPS3550308212ABC34501DE35{7:05d}{42:015d}"
    nova = nota_simulada.chave_simulada(identificador, VersaoLeiaute.V1_02, "2701")
    assert nova[9:23] == "12ABC34501DE35" and nova[36:40] == "2701"
    assert perfil(VersaoLeiaute.V1_02).chave_valida(nova)
    antiga = nota_simulada.chave_simulada(identificador, VersaoLeiaute.V1_01, "2701")
    assert antiga.isdigit() and antiga[:9] == "355030822"
    assert perfil(VersaoLeiaute.V1_01).chave_valida(antiga)


# ---------------------------------------------------------------------------- o ISSQN e o líquido


def test_sem_aliquota_na_dps_a_nota_nao_inventa_o_issqn(certificado) -> None:
    """A SEFIN lê a alíquota da parametrização do município, que o dublê não tem."""
    apurado = _nota(certificado, tributacao=Tributacao())
    assert apurado["vBC_cents"] == apurado["vLiq_cents"] == 100000
    assert not {"vISSQN_cents", "pAliqAplic_ppm"} & set(apurado)
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 100000


@pytest.mark.parametrize("retido", ["2", "3"])
def test_onb_r27_09_iss_retido_vem_separado_e_sai_do_liquido(certificado, retido) -> None:
    com_endereco = Tomador(
        nome="Quem retém",
        documento="33000167000101",
        endereco=Endereco("Rua A", "1", "Centro", "3550308", "SP", "01001000"),
    )
    extra: dict[str, Any] = {"tomador" if retido == "2" else "intermediario": com_endereco}
    apurado = _nota(
        certificado, tributacao=Tributacao(p_aliq=Decimal("5"), tp_ret_issqn=retido), **extra
    )
    assert (apurado["vISSQN_cents"], apurado["vTotalRet_cents"], apurado["vLiq_cents"]) == (
        5000,
        5000,
        95000,
    )
    # O ISS não sai duas vezes: a base do IBS e da CBS é a mesma da nota sem retenção.
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 95000
    assert apurado["IBSCBS"]["totCIBS"]["vTotNF_cents"] == 95000 + 9880 + 96


@pytest.mark.parametrize(
    ("competencia", "base_ibs_cbs"), [(date(2026, 12, 31), 91350), (date(2027, 1, 1), 95000)]
)
def test_pis_e_cofins_saem_da_base_so_ate_2026(certificado, competencia, base_ibs_cbs) -> None:
    federais = TributosFederais(
        piscofins=PisCofins(
            cst="01",
            v_bc=Decimal("1000"),
            p_aliq_pis=Decimal("0.65"),
            p_aliq_cofins=Decimal("3"),
            v_pis=Decimal("6.50"),
            v_cofins=Decimal("30.00"),
            tp_ret="3",
        ),
        v_ret_cp=Decimal("110.00"),
        v_ret_irrf=Decimal("15.00"),
        v_ret_csll=Decimal("46.50"),
    )
    apurado = _nota(
        certificado,
        d_compet=competencia,
        tributacao=Tributacao(p_aliq=Decimal("5"), federais=federais),
    )
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == base_ibs_cbs
    assert (apurado["vTotalRet_cents"], apurado["vLiq_cents"]) == (17150, 82850)


SEM_ISSQN: dict[str, dict[str, Any]] = {
    "MEI (E1302)": {
        "prestador": Prestador(documento=CNPJ, op_simp_nac="2"),
        "tributacao": Tributacao(),
    },
    "imunidade (E1303)": {"tributacao": Tributacao(trib_issqn="2", tp_imunidade="1")},
    "regime especial (E1307)": {
        "prestador": Prestador(documento=CNPJ, reg_esp_trib="4"),
        "tributacao": Tributacao(),
    },
    "exigibilidade suspensa (E1311)": {
        "tributacao": Tributacao(exig_susp=ExigibilidadeSuspensa("1", "0" * 30))
    },
}


@pytest.mark.parametrize("caso", list(SEM_ISSQN))
def test_nota_sem_issqn_so_traz_o_liquido(certificado, caso) -> None:
    apurado = _nota(certificado, **SEM_ISSQN[caso])
    apurado.pop("IBSCBS")
    assert apurado == {"vLiq_cents": 100000}


def test_descontos_ajuste_percentual_e_beneficio(certificado) -> None:
    """Linhas 42 a 50: o percentual incide depois do desconto incondicionado; o condicionado só sai do líquido."""
    apurado = _nota(
        certificado,
        v_desc_incond=Decimal("100.00"),
        v_desc_cond=Decimal("50.00"),
        ajuste_bc=AjusteBC(p_ajuste_issqn=Decimal("10")),
        tributacao=Tributacao(
            p_aliq=Decimal("5"),
            bm=BeneficioMunicipal("35503080200001", p_red_bc=Decimal("20")),
        ),
    )
    assert apurado["vCalcAjusteBCISSQN_cents"] == 9000
    assert apurado["vCalcBM_cents"] == 16200
    assert apurado["vBC_cents"] == 64800
    assert apurado["vISSQN_cents"] == 3240
    assert apurado["vLiq_cents"] == 85000
    # A redução do ISSQN não reduz a base do IBS e da CBS.
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 100000 - 10000 - 3240


def test_ajuste_e_beneficio_em_valor(certificado) -> None:
    apurado = _nota(
        certificado,
        ajuste_bc=AjusteBC(v_ajuste_issqn=Decimal("100.00")),
        tributacao=Tributacao(
            p_aliq=Decimal("5"), bm=BeneficioMunicipal("35503080200001", v_red_bc=Decimal("50"))
        ),
    )
    assert apurado["vBC_cents"] == 85000
    assert not {"vCalcAjusteBCISSQN_cents", "vCalcBM_cents"} & set(apurado)
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 100000 - 4250


@pytest.mark.parametrize("ajuste", [Decimal("30.00"), Decimal("-30.00")])
def test_ajuste_do_comercio_exterior_soma_na_base_do_ibs_e_da_cbs(certificado, ajuste) -> None:
    apurado = _nota(
        certificado,
        **NO_EXTERIOR,
        tributacao=Tributacao(trib_issqn="3"),
        ajuste_bc=AjusteBC(v_ajuste_ibscbs_comext=ajuste),
    )
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 100000 + int(ajuste * 100)
    assert apurado["vLiq_cents"] == 100000


def test_documento_de_ajuste_repercute_pelo_tipo(certificado) -> None:
    """Aba "AJUSTE_BC_REPERCUSSÃO": o 2 só reduz o ISSQN, o 101 os dois, o 105 só o IBS e a CBS."""
    documentos = [
        DocumentoAjusteBC(
            tipo,
            Decimal(valor),
            Decimal(valor),
            doc_outro=DocOutro("1", "Recibo"),
            dt_emi_doc=date(2027, 1, 1),
            dt_comp_doc=date(2027, 1, 1),
        )
        for tipo, valor in (("2", "10"), ("101", "20"), ("105", "40"))
    ]
    apurado = _nota(certificado, ajuste_bc=AjusteBC(documentos=documentos))
    assert apurado["vCalcAjusteBCISSQN_cents"] == 3000
    assert apurado["vISSQN_cents"] == 4850
    assert apurado["IBSCBS"]["valores"]["vCalcAjusteBCIBSCBS_cents"] == 6000
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 100000 - 6000 - 4850


def test_locacao_leva_a_copropriedade(certificado) -> None:
    imovel = Imovel(
        c_mun="3550308",
        locacao=LocacaoImovel(p_copropriedade=Decimal("50"), v_tot_oper=Decimal("2000.00")),
        unidades=[
            UnidadeImobiliaria(
                c_cib="ABC1234X",
                ajustes=[
                    AjusteLocacaoImovel("01", Decimal("60")),
                    AjusteLocacaoImovel("99", Decimal("40"), "Outra"),
                ],
            )
        ],
    )
    apurado = _nota(
        certificado,
        c_trib_nac="990301",
        tributacao=Tributacao(trib_issqn="4"),
        ibscbs=Ibscbs(c_ind_op="020202", c_class_trib="000001", c_nbs="101011100", imovel=imovel),
    )
    assert apurado["IBSCBS"]["valores"]["vCalcAjusteBCLocImoveis_cents"] == 5000
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == 95000


# ---------------------------------------------------------------------------- o IBS e a CBS


def test_reducao_da_classificacao_e_diferimento(certificado) -> None:
    reduzida = _nota(certificado, ibscbs=_ibs("200029"))["IBSCBS"]
    assert reduzida["valores"]["fed"] == {
        "pCBS_ppm": 104000,
        "pRedAliqCBS_ppm": 600000,
        "pAliqEfetCBS_ppm": 41600,
    }
    assert reduzida["totCIBS"]["gCBS"] == {"vCBS_cents": 3952}
    diferida = _nota(
        certificado,
        ibscbs=_ibs("510001", diferimento=(Decimal("100"), Decimal("100"), Decimal("50"))),
    )["IBSCBS"]["totCIBS"]
    assert diferida["gCBS"] == {"vDifCBS_cents": 4940, "vCBS_cents": 9880}
    assert diferida["gIBS"]["gIBSUFTot"] == {"vDifUF_cents": 48, "vIBSUF_cents": 48}
    assert diferida["gIBS"]["gIBSMunTot"] == {"vDifMun_cents": 48, "vIBSMun_cents": 48}


SEM_IBSCBS: dict[str, dict[str, Any]] = {
    "DPS sem o grupo (E1515)": {"ibscbs": None, "c_nbs": "101011100"},
    "CST sem tributação (E1517)": {"ibscbs": _ibs("410001")},
    "ano sem alíquota fixada": {"d_compet": date(2028, 3, 1)},
    "tributação regular": {"ibscbs": _ibs("550001", trib_regular=("000", "000001"))},
    "compra governamental": {"ibscbs": _ibs(tp_ente_gov="1", tp_oper="1")},
}


@pytest.mark.parametrize("caso", list(SEM_IBSCBS))
def test_o_que_a_simulacao_nao_sabe_fica_fora(certificado, caso) -> None:
    apurado = _nota(certificado, **SEM_IBSCBS[caso])
    assert "IBSCBS" not in apurado
    assert apurado["vLiq_cents"] == 100000


@pytest.mark.parametrize(
    "trocar",
    [
        (b"<cClassTrib>000001", b"<cClassTrib>000999"),
        (b"<dCompet>2027-01-01", b"<dCompet>2027-13-01"),
        (b"<dCompet>2027-01-01", b"<dCompet>2025-12-31"),
    ],
)
def test_classificacao_ou_data_que_nao_se_le(certificado, trocar) -> None:
    dps = _dps(certificado)
    assert dps.count(trocar[0]) == 1
    apurado = apurado_pela_autoridade_nfse(
        SefinMockAdapter().emitir(dps.replace(*trocar)).nfse_xml.decode()
    )
    assert apurado is not None and "IBSCBS" not in apurado


def test_a_aliquota_e_a_da_tabela_e_nao_um_numero_fixo(certificado, monkeypatch) -> None:
    monkeypatch.setattr(
        nota_simulada,
        "cbs_fixada_por_ato",
        lambda _ano: Aliquota("CBS", 2027, Decimal("9.9"), "outra"),
    )
    apurado = _nota(certificado)["IBSCBS"]
    assert apurado["valores"]["fed"]["pCBS_ppm"] == 99000
    assert apurado["totCIBS"]["gCBS"] == {"vCBS_cents": 9405}


@pytest.mark.parametrize("documento", [CNPJ, "11144477735"])
def test_nota_com_representante_passa_no_xsd(certificado, documento) -> None:
    adapter = SefinMockAdapter(AmbienteFiscal.PRODUCAO, representacao=("1", documento))
    xml = adapter.emitir(_dps(certificado)).nfse_xml
    assert _erros(_schema(VersaoLeiaute.V1_02, "NFSe"), xml) == []
    assert (
        f">{documento}<".encode()
        in xml.partition(b"<emitRepres>")[2].partition(b"</emitRepres>")[0]
    )


def test_dps_ilegivel_vira_nota_sem_valores() -> None:
    xml = SefinMockAdapter().emitir(b"<!DOCTYPE a []><a/>").nfse_xml
    assert apurado_pela_autoridade_nfse(xml.decode()) == {"vLiq_cents": 0}


# ---------------------------------------------------------------------------- 09: o contrato devolve os valores


VALORES = ("vLiq", "vBC", "vIBSUF", "vIBSMun", "vIBSTot", "vCBS", "vTotNF")


@pytest.mark.parametrize("caso", sorted(CASOS))
async def test_onb_r27_09_valores_na_emissao_e_na_consulta(
    cliente, normal, sefin, monkeypatch, caso
) -> None:
    servico, competencia, base, cbs, uf, mun, total = CASOS[caso]
    virada = datetime(2027, 1, 1, 9, 0, tzinfo=FUSO_BR)
    acertar_relogio(monkeypatch, virada)
    _rota_no_dia(monkeypatch, virada)
    pedido = corpo(
        dhEmi=virada.isoformat(),
        documento__dCompet=competencia.isoformat(),
        documento__valores__vServPrest__vServ_cents=servico,
        documento__valores__trib__tribMun__pAliq_ppm=50000,
        documento__IBSCBS={
            "indFinal": "0",
            "cIndOp": "100301",
            "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
        },
    )
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    emitida = resposta.json()
    assert emitida["estado"] == "autorizado"
    lida = (await ler(cliente, normal, pedido["referencia"])).json()
    assert lida["apurado_pela_autoridade"] == emitida["apurado_pela_autoridade"]
    apurado = lida["apurado_pela_autoridade"]
    assert {nome: apurado[f"{nome}_cents"] for nome in VALORES} == {
        "vLiq": servico,
        "vBC": servico,
        "vIBSUF": uf,
        "vIBSMun": mun,
        "vIBSTot": uf + mun,
        "vCBS": cbs,
        "vTotNF": total,
    }
    assert apurado["IBSCBS"]["valores"]["vBC_cents"] == base
    xml = (await ler(cliente, normal, f"{pedido['referencia']}/xml")).text
    assert f"<vTotNF>{Decimal(total) / 100:.2f}</vTotNF>" in xml


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
@pytest.mark.parametrize(
    ("competencia", "avisa"),
    [("2026-12-31", False), ("2027-01-01", True), ("2027-02-28", True), ("2027-03-01", False)],
)
async def test_total_com_tributo_de_teste_avisa_pela_competencia(
    cliente, normal, sefin, monkeypatch, ambiente, competencia, avisa
) -> None:
    """A nota sai em 01/03/2027 nos quatro casos: o que decide é a competência, que é a do fato gerador."""
    marco = datetime(2027, 3, 1, 9, 0, tzinfo=FUSO_BR)
    acertar_relogio(monkeypatch, marco)
    _rota_no_dia(monkeypatch, marco)
    pedido = corpo(
        ambiente=ambiente,
        dhEmi=marco.isoformat(),
        documento__dCompet=competencia,
        documento__valores__vServPrest__vServ_cents=100000,
        documento__valores__trib__tribMun__pAliq_ppm=50000,
        documento__IBSCBS={
            "indFinal": "0",
            "cIndOp": "100301",
            "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
        },
    )
    emitida = await emitir(cliente, normal, pedido)
    assert emitida.status_code == 201, emitida.text
    lida = (await ler(cliente, normal, pedido["referencia"])).json()
    repetida = await emitir(cliente, normal, pedido)
    assert lida["avisos"] == emitida.json()["avisos"] == repetida.json()["avisos"]
    assert [a["codigo"] for a in lida["avisos"]] == ["TOTAL_COM_CBS_IBS_DE_TESTE"] * avisa
    for aviso in lida["avisos"]:
        assert "não há cobrança de CBS e IBS até 28/02/2027" in aviso["mensagem"]
        assert "vLiq, R$ 1000,00" in aviso["mensagem"]
        assert "23/12/2026" in aviso["fonte"] and "itens 1 e 3.2" in aviso["fonte"]
    apurado = lida["apurado_pela_autoridade"]
    assert apurado["vLiq_cents"] == 100000
    assert apurado["vTotNF_cents"] == (109976 if competencia >= "2027" else 100000)


def test_o_openapi_diz_de_que_e_a_base_e_que_o_total_nao_e_o_valor_a_cobrar(app_teste) -> None:
    campos = app_teste.openapi()["components"]["schemas"]["ApuradoNfseOut"]["properties"]
    base = campos["vBC_cents"]["description"]
    assert "base do ISSQN" in base and "IBSCBS.valores.vBC_cents" in base
    total = campos["vTotNF_cents"]["description"]
    assert "28/02/2027" in total and "`vLiq_cents`" in total


async def test_onb_r27_09_valor_fora_do_xml_e_nulo_e_nunca_zero(cliente, normal, sefin) -> None:
    pedido = corpo()
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    assert b"<IBSCBS>" not in dps_enviadas(sefin)[0]
    for doc in (resposta.json(), (await ler(cliente, normal, pedido["referencia"])).json()):
        apurado = doc["apurado_pela_autoridade"]
        assert apurado["vLiq_cents"] == 15050
        for nome in ("vIBSUF", "vIBSMun", "vIBSTot", "vCBS", "vTotNF", "vISSQN"):
            assert apurado[f"{nome}_cents"] is None
        assert apurado["IBSCBS"] is None


@pytest.mark.parametrize(
    "dentro", ["", "<totCIBS/>", "<totCIBS>texto</totCIBS>", "<totCIBS><gIBS/><gCBS/></totCIBS>"]
)
def test_onb_r27_09_grupo_vazio_na_nota_da_valores_nulos(dentro) -> None:
    xml = f"<NFSe><infNFSe><cLocIncid>3550308</cLocIncid><IBSCBS>{dentro}</IBSCBS></infNFSe></NFSe>"
    lido = apurado_pela_autoridade_nfse(xml)
    assert lido is not None
    nulos = dict.fromkeys(
        ("vIBSUF_cents", "vIBSMun_cents", "vIBSTot_cents", "vCBS_cents", "vTotNF_cents")
    )
    assert totais_do_ibs_cbs_nfse(lido) == nulos
    devolvido = rota_nfse._apurado(xml)
    assert devolvido is not None
    assert devolvido.model_dump(include=set(nulos)) == nulos


async def test_onb_r27_09_outra_conta_nao_le_os_valores(cliente, normal, sefin) -> None:
    from tests.nfe_comum import tenant_com_escopo

    pedido = corpo()
    assert (await emitir(cliente, normal, pedido)).status_code == 201
    outra = await tenant_com_escopo(cliente)
    resposta = await cliente.get(
        f"/v2/nfse-nacional/documentos/{pedido['referencia']}", headers=outra["cabecalho"]
    )
    assert resposta.status_code == 404
    assert "apurado_pela_autoridade" not in resposta.json()


def _rota_no_dia(monkeypatch, instante: datetime) -> None:
    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return instante.astimezone(tz)

    monkeypatch.setattr(rota_nfse, "datetime", Relogio)


# ---------------------------------------------------------------------------- capacidades


async def _capacidades(cliente, quem, **filtros: str) -> dict[str, Any]:
    resposta = await cliente.get("/v2/capacidades", params=filtros, headers=cabecalho(quem))
    assert resposta.status_code == 200, resposta.text
    (nacional,) = [m for m in resposta.json()["modelos"] if m["modelo"] == "nfse-nacional"]
    return nacional["conteudo_fiscal"]


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
@pytest.mark.parametrize(("dia", "total"), [("2026-12-31", False), ("2027-01-01", True)])
async def test_capacidades_da_nfse_nacional_por_data(cliente, normal, ambiente, dia, total) -> None:
    conteudo = await _capacidades(cliente, normal, ambiente=ambiente, data=dia)
    assert conteudo["nfse_total_com_tributos"]["disponivel"] is total
    assert conteudo["nfse_total_com_tributos"]["desde"] == "2027-01-01"
    assert conteudo["conteudo_fiscal_no_pedido"]["disponivel"] is True
    for nome in ("obra", "gTribSN", "opSimpNac_4"):
        assert conteudo[nome]["disponivel"] is False and conteudo[nome]["desde"] is None
        assert re.search(r"1\.02", conteudo[nome]["fonte"])


@pytest.mark.parametrize(
    ("trocas", "status"),
    [
        ({"documento__serv__obra": {"cObra": "1"}}, 409),
        ({"emitente__regTrib__opSimpNac": "4"}, 422),
        ({"documento__valores__trib__gTribSN": {}}, 422),
    ],
)
async def test_o_que_a_capacidade_nega_a_rota_recusa(
    cliente, normal, sefin, trocas, status
) -> None:
    resposta = await emitir(cliente, normal, corpo(**trocas))
    assert resposta.status_code == status, resposta.text
    assert dps_enviadas(sefin) == []


def test_o_xsd_oficial_nao_aceita_o_que_a_capacidade_nega() -> None:
    """Quando um XSD novo aceitar um deles, este teste cai e a capacidade tem de ser revista."""
    from app.core.schemas import raiz_schemas

    for versao in VersaoLeiaute:
        pasta = raiz_schemas() / perfil(versao).pasta_schemas
        simples = next(pasta.glob("tiposSimples_*.xsd"))
        arvore = etree.parse(str(simples))
        opcoes = arvore.xpath(
            "//*[local-name()='simpleType'][@name='TSOpSimpNac']//*[local-name()='enumeration']/@value"
        )
        assert opcoes == ["1", "2", "3"]
        assert all(b"gTribSN" not in xsd.read_bytes() for xsd in pasta.glob("*.xsd"))
