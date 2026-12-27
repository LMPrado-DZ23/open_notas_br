"""`gTribSN` e `tpRegimeIBSCBS` do Simples Nacional nos DF-e de serviço (NT 2026.005 v1.02 da NFCom, do BP-e e do CT-e).

A tabela do §2.2 e as regras dos §§4, 6 e 7 estão escritas à mão aqui: o que cada par CRT x `tpRegimeIBSCBS` informa e a
rejeição de cada desvio. Regras puras primeiro; depois o XML no XSD oficial e as rotas, com PostgreSQL real e autorizador
falso, dos dois lados de 14/12/2026 (implantação) e de 01/03/2027 (as regras que a v1.02 adiou em produção).
"""

from __future__ import annotations

import copy
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from app.bpe import gerador as gerador_bpe
from app.bpe import gerador_ta, gerador_tm, pedido_ta, pedido_tm
from app.bpe import pedido as pedido_bpe
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import ErroDeCliente
from app.core.fiscal import em_brasilia
from app.cte import ibscbs as ibscbs_cte
from app.db.models.invoice import FiscalDocument
from app.dfe_servicos import simples
from app.nfcom import gerador as gerador_nfcom
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from app.tributario import aviso_total_dfe
from lxml import etree
from sqlalchemy import select

from tests import bpe_comum, bpe_variantes, nfcom_comum
from tests.test_aviso_total_dfe import CALCULO, _preparar, em_producao
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos
from tests.test_bpe_variantes_rotas_v1 import _ret as _ret_da_variante
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import erros_xsd

VESPERA_DA_NT = "2026-12-13T10:00:00-03:00"
DIA_DA_NT = "2026-12-14T00:00:00-03:00"
EM_2027 = "2027-03-10T10:00:00-03:00"
DEZEMBRO, JANEIRO = "2026-12-31T23:59:00-03:00", "2027-01-01T00:00:00-03:00"
REGRA = "REGRA_LEIAUTE"
FEVEREIRO, MARCO = "2027-02-28T23:59:00-03:00", "2027-03-01T00:00:00-03:00"
#: v1.02, pp. 6 a 8: "Regra de validação aplicável no ambiente de produção a partir de 01/03/2027".
MARCADAS = {"1101", "1103", "1104", "1105", "1106"}
#: 0,1230% e 0,4560% sobre R$ 100,00: valores do cliente, que o motor não calcula.
IBS_SN = {"pIBSSN_ppm": 1230, "vIBSSN_cents": 12}
CBS_SN = {"pCBSSN_ppm": 4560, "vCBSSN_cents": 46}
#: NT 2026.005 §2.2: (CRT, tpRegimeIBSCBS) -> (gIBSCBS, gIBSSN, gCBSSN).
TABELA = {
    ("1", "1"): (True, False, False),
    ("2", "1"): (True, False, False),
    ("1", None): (False, True, True),
    ("2", None): (True, False, True),
    ("3", "2"): (True, True, True),
    ("3", "3"): (True, False, True),
    ("3", "4"): (True, False, False),
}
#: §6: o que cada caso recusa, além do que a tabela manda. (CRT, regime, gIBSCBS, gIBSSN, gCBSSN) -> rejeições.
DESVIOS = [
    (("1", None, True, True, True), {"1100"}),
    (("1", None, False, False, True), {"1101"}),
    (("1", None, False, True, False), {"1101"}),
    (("1", None, False, False, False), {"1101"}),
    (("1", None, True, False, False), {"1100", "1101"}),
    (("1", "1", True, True, True), {"1102"}),
    (("2", "1", True, False, True), {"1102"}),
    (("3", "4", True, True, False), {"1102"}),
    (("2", None, True, False, False), {"1103"}),
    (("2", None, True, True, True), {"1104"}),
    (("2", None, True, True, False), {"1103", "1104"}),
    (("3", "2", True, False, True), {"1105"}),
    (("3", "2", True, True, False), {"1105"}),
    (("3", "3", True, True, True), {"1106"}),
    (("3", "3", True, False, False), {"1106"}),
    # Regra 01 (315): só o CRT 1 sem regime está fora dela; a exceção dos CRT 1, 2 e 4 está riscada no PDF (p. 6).
    (("1", "1", False, False, False), {"315"}),
    (("2", "1", False, False, False), {"315"}),
    (("2", None, False, False, True), {"315"}),
]
#: (data, ambiente) -> valem as regras marcadas?
VIGENCIAS = {
    (DIA_DA_NT, "homologacao"): True,
    (FEVEREIRO, "simulacao"): True,
    (DIA_DA_NT, "producao"): False,
    ("2027-01-01T00:00:00-03:00", "producao"): False,
    (FEVEREIRO, "producao"): False,
    ("2027-03-01T02:59:00+00:00", "producao"): False,
    (MARCO, "producao"): True,
}


def _regime(emitente: dict[str, Any], crt: str, regime: str | None) -> dict[str, Any]:
    emitente["CRT"] = crt
    if regime is not None:
        emitente["tpRegimeIBSCBS"] = regime
    return emitente


def _aliquotas(crt: str, regime: str | None, quando: str) -> tuple[int, int, int]:
    """IBS da UF, do município e CBS do ano; a CBS do excesso de sublimite sem regime regular é zero (§6, 05 e 06)."""
    uf, mun, cbs = (1000, 0, 9000) if quando < "2027" else (500, 500, 104000)
    return uf, mun, 0 if (crt, regime) == ("2", None) else cbs


def _grupo(
    base: int, aliquotas: tuple[int, int, int], ibscbs: bool, ibs_sn: bool, cbs_sn: bool
) -> dict[str, Any]:
    """`IBSCBS` do item; as bases dos testes (R$ 100,00 e R$ 85,00) dão centavo sem empate."""
    grupo: dict[str, Any] = {"CST": "000", "cClassTrib": "000001"}
    if ibscbs:
        uf, mun, cbs = (round(base * ppm / 1_000_000) for ppm in aliquotas)
        grupo["gIBSCBS"] = {
            "vBC_cents": base,
            "gIBSUF": {"pIBSUF_ppm": aliquotas[0], "vIBSUF_cents": uf},
            "gIBSMun": {"pIBSMun_ppm": aliquotas[1], "vIBSMun_cents": mun},
            "vIBS_cents": uf + mun,
            "gCBS": {"pCBS_ppm": aliquotas[2], "vCBS_cents": cbs},
        }
    simples = {**({"gIBSSN": IBS_SN} if ibs_sn else {}), **({"gCBSSN": CBS_SN} if cbs_sn else {})}
    if simples:
        grupo["gTribSN"] = simples
    return copy.deepcopy(grupo)


def _nfcom(
    crt: str, regime: str | None, quando: str = DIA_DA_NT, grupos: tuple[bool, ...] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Emitente e documento da NFCom de um item de R$ 100,00, com o total que os grupos do item pedem."""
    ibscbs, ibs_sn, cbs_sn = grupos if grupos is not None else TABELA[crt, regime]
    documento = nfcom_comum.documento()
    grupo = _grupo(10000, _aliquotas(crt, regime, quando), ibscbs, ibs_sn, cbs_sn)
    documento["det"][0]["imposto"]["IBSCBS"] = grupo
    g = grupo.get("gIBSCBS")
    total: dict[str, Any] = {
        "vBCIBSCBS_cents": g["vBC_cents"] if g else 0,
        "gIBS": {
            "gIBSUF": {"vIBSUF_cents": g["gIBSUF"]["vIBSUF_cents"] if g else 0},
            "gIBSMun": {"vIBSMun_cents": g["gIBSMun"]["vIBSMun_cents"] if g else 0},
            "vIBS_cents": g["vIBS_cents"] if g else 0,
        },
        "gCBS": {"vCBS_cents": g["gCBS"]["vCBS_cents"] if g else 0},
    }
    if ibs_sn or cbs_sn:
        total["gTribSN"] = {"vIBSSN_cents": 12 * ibs_sn, "vCBSSN_cents": 46 * cbs_sn}
    documento["total"]["IBSCBSTot"] = total
    return _regime(nfcom_comum.emitente(), crt, regime), documento


def _conferir_nfcom(
    emitente: dict[str, Any], documento: dict[str, Any], quando: str, ambiente: str
):
    return conferir(
        EmitenteNFComIn.model_validate(emitente),
        DocumentoNFComIn.model_validate(documento),
        dh_emissao=em_brasilia(datetime.fromisoformat(quando)),
        ambiente=ambiente,
    )


def _rejeicoes(chamada) -> set[str]:
    """As rejeições da NT 2026.005 citadas na recusa (todas `REGRA_LEIAUTE`, com a tag)."""
    with pytest.raises(ErroDeCliente) as erro:
        chamada()
    assert erro.value.codigo == "REGRA_LEIAUTE"
    detalhes = erro.value.extras["detalhes"]
    assert all("2026.005 v1.02 §" in d["regra"] for d in detalhes), detalhes
    return {re.search("rejeição ([0-9]+)", d["regra"])[1] for d in detalhes}


def _confere_rejeicoes(chamada, rejeicoes: set[str]) -> None:
    """A recusa tem exatamente estas rejeições; sem nenhuma, o pedido passa."""
    if rejeicoes:
        assert _rejeicoes(chamada) == rejeicoes
    else:
        chamada()


class TestNFCom:
    @pytest.mark.parametrize("quando", [DIA_DA_NT, EM_2027])
    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao", "producao"])
    @pytest.mark.parametrize("caso", TABELA, ids=str)
    def test_a_tabela_da_nt_passa(self, caso, ambiente: str, quando: str) -> None:
        _conferir_nfcom(*_nfcom(*caso, quando), quando, ambiente)

    @pytest.mark.parametrize("quando", VIGENCIAS, ids=str)
    @pytest.mark.parametrize(("caso", "rejeicoes"), DESVIOS, ids=str)
    def test_cada_desvio_tem_a_sua_rejeicao(self, caso, rejeicoes, quando) -> None:
        crt, regime, *grupos = caso
        dia, ambiente = quando
        emitente, documento = _nfcom(crt, regime, dia, tuple(grupos))
        _confere_rejeicoes(
            lambda: _conferir_nfcom(emitente, documento, dia, ambiente),
            rejeicoes if VIGENCIAS[quando] else rejeicoes - MARCADAS,
        )

    @pytest.mark.parametrize(
        ("crt", "regime", "rejeicao"),
        [("1", "2", "1090"), ("2", "4", "1090"), ("3", "1", "1091")],
    )
    def test_regime_que_nao_cabe_no_crt(self, crt: str, regime: str, rejeicao: str) -> None:
        emitente = _regime(nfcom_comum.emitente(), crt, regime)
        assert _rejeicoes(
            lambda: _conferir_nfcom(emitente, nfcom_comum.documento(), DIA_DA_NT, "producao")
        ) == {rejeicao}

    def test_em_producao_as_regras_sem_marca_comecam_em_14_12_2026(self) -> None:
        """Na véspera o pedido como era passa em produção, e em homologação (já implantada) é recusado."""
        antigo = _nfcom("1", None, VESPERA_DA_NT, (True, False, False))
        _conferir_nfcom(*antigo, VESPERA_DA_NT, "producao")
        assert _rejeicoes(lambda: _conferir_nfcom(*antigo, VESPERA_DA_NT, "homologacao")) == {
            "1100",
            "1101",
        }
        assert _rejeicoes(lambda: _conferir_nfcom(*antigo, DIA_DA_NT, "producao")) == {"1100"}
        sem = _nfcom("2", "1", VESPERA_DA_NT, (False, False, False))
        _conferir_nfcom(*sem, VESPERA_DA_NT, "producao")

    def test_na_vespera_quem_ja_usa_as_tags_segue_as_regras_sem_marca(self) -> None:
        """Quem informa o grupo ou o regime antes da data tem a mesma conferência: tag incoerente não vai ao XML."""
        _conferir_nfcom(*_nfcom("1", None, VESPERA_DA_NT), VESPERA_DA_NT, "producao")
        incoerente = _nfcom("1", None, VESPERA_DA_NT, (True, True, True))
        assert _rejeicoes(lambda: _conferir_nfcom(*incoerente, VESPERA_DA_NT, "producao")) == {
            "1100"
        }
        so_regime = _nfcom("1", "1", VESPERA_DA_NT, (True, False, True))
        assert _rejeicoes(lambda: _conferir_nfcom(*so_regime, VESPERA_DA_NT, "producao")) == {
            "1102"
        }

    @pytest.mark.parametrize(
        ("quando", "ppm", "passa"),
        [
            (DIA_DA_NT, 9000, True),
            (EM_2027, 104000, True),
            (DIA_DA_NT, 0, False),
            (EM_2027, 0, False),
        ],
    )
    def test_excesso_de_sublimite_com_regime_regular_paga_a_cbs_do_ano(
        self, quando: str, ppm: int, passa: bool
    ) -> None:
        """§6, 05 e 06: a CBS zero é só do CRT 2 **sem** o `tpRegimeIBSCBS`."""
        emitente, documento = _nfcom("2", "1", quando)
        cbs = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gCBS"]
        cbs |= {"pCBS_ppm": ppm, "vCBS_cents": ppm // 100}
        documento["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = ppm // 100
        if passa:
            _conferir_nfcom(emitente, documento, quando, "producao")
            return
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_nfcom(emitente, documento, quando, "producao")
        (detalhe,) = erro.value.extras["detalhes"]
        assert "rejeição 326" in detalhe["regra"] and detalhe["recebido"] == 0

    def test_item_sem_o_grupo_ibscbs_nao_e_recusado(self) -> None:
        """NT 2025.001 RTC v1.14a, §5, regra 001: o grupo não é exigido do Simples; as regras são de quem o informa."""
        emitente = _regime(nfcom_comum.emitente(), "1", None)
        totais = _conferir_nfcom(emitente, nfcom_comum.documento(), DIA_DA_NT, "producao")
        assert totais.ibscbs is None

    @pytest.mark.parametrize(
        ("total", "tag"),
        [
            (None, "vIBSSN_cents"),
            ({"vIBSSN_cents": 13, "vCBSSN_cents": 46}, "vIBSSN_cents"),
            ({"vIBSSN_cents": 12, "vCBSSN_cents": 45}, "vCBSSN_cents"),
        ],
    )
    def test_total_do_simples_e_a_soma_dos_itens(self, total, tag: str) -> None:
        """§7, 01 a 03 (rejeições 1110 a 1112)."""
        emitente, documento = _nfcom("1", None)
        documento["total"]["IBSCBSTot"].pop("gTribSN")
        if total is not None:
            documento["total"]["IBSCBSTot"]["gTribSN"] = total
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_nfcom(emitente, documento, DIA_DA_NT, "producao")
        assert erro.value.codigo == "TOTAL_DIVERGENTE"
        assert f"total.IBSCBSTot.gTribSN.{tag}" in [d["tag"] for d in erro.value.extras["detalhes"]]

    def test_total_soma_os_itens_com_o_sinal_e_ignora_quem_nao_tem_o_grupo(self) -> None:
        emitente, documento = _nfcom("1", None)
        segundo = copy.deepcopy(documento["det"][0])
        segundo["imposto"]["IBSCBS"].pop("gTribSN")
        segundo["imposto"].pop("IBSCBS")
        documento["det"] += [copy.deepcopy(documento["det"][0]), segundo]
        total = documento["total"]
        for tag in ("vProd_cents", "vNF_cents", "vPIS_cents", "vCOFINS_cents"):
            total[tag] *= 3
        total["ICMSTot"] = {"vBC_cents": 30000, "vICMS_cents": 5400}
        total["IBSCBSTot"]["gTribSN"] = {"vIBSSN_cents": 24, "vCBSSN_cents": 92}
        totais = _conferir_nfcom(emitente, documento, DIA_DA_NT, "producao")
        assert totais.ibscbs is not None and totais.ibscbs.sn == (24, 92)

    @pytest.mark.parametrize("caso", TABELA, ids=str)
    def test_xml_valida_no_xsd_oficial(self, caso) -> None:
        emitente, documento = _nfcom(*caso)
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        _chave, xml = gerador_nfcom.gerar_assinado(
            EmitenteNFComIn.model_validate(emitente),
            DocumentoNFComIn.model_validate(documento),
            gerador_nfcom.Identificacao(
                serie=1,
                numero=7,
                cnf="1234567",
                ambiente="2",
                dh_emissao=datetime.fromisoformat(DIA_DA_NT),
            ),
            _conferir_nfcom(emitente, documento, DIA_DA_NT, "homologacao"),
            certificado,
            cuf="43",
        )
        assert erros_xsd(xml, "nfcom-1.00/nfcom_v1.00.xsd") == []
        _confere_xml(xml, *caso)


def _confere_xml(xml: bytes, crt: str, regime: str | None, total: bool = True) -> None:
    """As tags do emitente, do item e do total que a tabela da NT manda, com os valores do pedido."""
    raiz = etree.fromstring(xml)
    ibscbs, ibs_sn, cbs_sn = TABELA[crt, regime]
    assert raiz.findtext(".//{*}emit/{*}CRT") == crt
    assert raiz.findtext(".//{*}emit/{*}tpRegimeIBSCBS") == regime
    item = next(e for e in raiz.iter("{*}IBSCBS"))
    assert (item.find("{*}gIBSCBS") is not None) is ibscbs
    lidos = {e.tag.split("}")[1]: e.text for e in item.findall("{*}gTribSN/*/*")}
    esperado = {
        **({"pIBSSN": "0.1230", "vIBSSN": "0.12"} if ibs_sn else {}),
        **({"pCBSSN": "0.4560", "vCBSSN": "0.46"} if cbs_sn else {}),
    }
    assert lidos == esperado
    if total:
        somas = [e.text for e in raiz.findall(".//{*}IBSCBSTot/{*}gTribSN/*")]
        assert somas == (["0.12" if ibs_sn else "0.00", "0.46"] if cbs_sn else [])


# ----------------------------------------------------------------------------------- BP-e, BP-e TA e BP-e TM


def _bpe(
    crt: str, regime: str | None, quando: str = DIA_DA_NT, grupos: tuple[bool, ...] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    grupos = grupos if grupos is not None else TABELA[crt, regime]
    documento = bpe_comum.documento()
    embarque = (datetime.fromisoformat(quando) + timedelta(days=2)).isoformat()
    documento["infPassagem"]["dhEmb"] = embarque
    documento["infViagem"][0]["dhViagem"] = embarque
    documento["imp"]["IBSCBS"] = _grupo(8500, _aliquotas(crt, regime, quando), *grupos)
    return _regime(bpe_comum.emitente(), crt, regime), documento


def _bpe_ta(
    crt: str, regime: str | None, quando: str = DIA_DA_NT, grupos: tuple[bool, ...] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    grupos = grupos if grupos is not None else TABELA[crt, regime]
    documento = bpe_variantes.documento_ta()
    embarque = datetime.fromisoformat(quando) + timedelta(days=2)
    documento["infPassagem"] |= {
        "dhEmb": embarque.isoformat(),
        "dhValidade": (embarque + timedelta(days=365)).isoformat(),
    }
    documento["infViagem"][0]["dhViagem"] = embarque.isoformat()
    documento["imp"]["IBSCBS"] = _grupo(50000, _aliquotas(crt, regime, quando), *grupos)
    return _regime(bpe_variantes.emitente_ta(), crt, regime), documento


def _bpe_tm(
    crt: str, regime: str | None, quando: str = DIA_DA_NT, grupos: tuple[bool, ...] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Um trecho de R$ 150,00 e o `IBSCBSTot` com os valores dele."""
    ibscbs, ibs_sn, cbs_sn = grupos if grupos is not None else TABELA[crt, regime]
    documento = bpe_variantes.documento_tm()
    grupo = _grupo(15000, _aliquotas(crt, regime, quando), ibscbs, ibs_sn, cbs_sn)
    documento["detBPeTM"][0]["det"][0]["imp"]["IBSCBS"] = grupo
    g = grupo.get("gIBSCBS")
    total: dict[str, Any] = {
        "vBCIBSCBS_cents": 15000 if g else 0,
        "vIBSUF_cents": g["gIBSUF"]["vIBSUF_cents"] if g else 0,
        "vIBSMun_cents": g["gIBSMun"]["vIBSMun_cents"] if g else 0,
        "vIBS_cents": g["vIBS_cents"] if g else 0,
        "vCBS_cents": g["gCBS"]["vCBS_cents"] if g else 0,
    }
    if ibs_sn or cbs_sn:
        total["gTribSN"] = {"vIBSSN_cents": 12 * ibs_sn, "vCBSSN_cents": 46 * cbs_sn}
    documento["total"]["IBSCBSTot"] = total
    return _regime(bpe_variantes.emitente_tm(), crt, regime), documento


#: modelo -> (pedido de teste, módulo do pedido, emitente, documento, gerador, XSD)
BPE = {
    "bpe": (
        _bpe,
        pedido_bpe,
        pedido_bpe.EmitenteBPeIn,
        pedido_bpe.DocumentoBPeIn,
        gerador_bpe,
        "bpe_v1.00.xsd",
    ),
    "bpe-ta": (
        _bpe_ta,
        pedido_ta,
        pedido_ta.EmitenteTAIn,
        pedido_ta.DocumentoTAIn,
        gerador_ta,
        "bpeTA_v1.00.xsd",
    ),
    "bpe-tm": (
        _bpe_tm,
        pedido_tm,
        pedido_bpe.EmitenteBPeIn,
        pedido_tm.DocumentoTMIn,
        gerador_tm,
        "bpeTM_v1.00.xsd",
    ),
}


def _conferir_bpe(
    modelo: str,
    emitente: dict[str, Any],
    documento: dict[str, Any],
    quando: str = DIA_DA_NT,
    ambiente: str = "producao",
):
    _pedido, modulo, classe_emitente, classe_documento, _gerador, _xsd = BPE[modelo]
    return modulo.conferir(
        classe_emitente.model_validate(emitente),
        classe_documento.model_validate(documento),
        dh_emissao=datetime.fromisoformat(quando),
        ambiente=ambiente,
    )


def _tem_recusa(modelo: str, emitente, documento, quando: str, codigo: str) -> dict[str, Any]:
    with pytest.raises(ErroDeCliente) as erro:
        _conferir_bpe(modelo, emitente, documento, quando)
    assert erro.value.codigo == codigo, erro.value.extras
    (detalhe,) = erro.value.extras["detalhes"]
    return detalhe


@pytest.mark.parametrize("modelo", BPE)
class TestBPe:
    @pytest.mark.parametrize("quando", [DIA_DA_NT, EM_2027])
    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao", "producao"])
    @pytest.mark.parametrize("caso", TABELA, ids=str)
    def test_a_tabela_da_nt_passa(self, modelo: str, caso, ambiente: str, quando: str) -> None:
        _conferir_bpe(modelo, *BPE[modelo][0](*caso, quando), quando, ambiente)

    @pytest.mark.parametrize("quando", VIGENCIAS, ids=str)
    @pytest.mark.parametrize(("caso", "rejeicoes"), DESVIOS, ids=str)
    def test_cada_desvio_tem_a_sua_rejeicao(self, modelo: str, caso, rejeicoes, quando) -> None:
        crt, regime, *grupos = caso
        dia, ambiente = quando
        pedido = BPE[modelo][0](crt, regime, dia, tuple(grupos))
        _confere_rejeicoes(
            lambda: _conferir_bpe(modelo, *pedido, dia, ambiente),
            rejeicoes if VIGENCIAS[quando] else rejeicoes - MARCADAS,
        )

    @pytest.mark.parametrize(
        ("crt", "regime", "rejeicao"), [("1", "3", "1090"), ("2", "2", "1090"), ("3", "1", "1091")]
    )
    def test_regime_que_nao_cabe_no_crt(
        self, modelo: str, crt: str, regime: str, rejeicao: str
    ) -> None:
        pedido = BPE[modelo][0](crt, regime, grupos=(True, False, False))
        assert _rejeicoes(lambda: _conferir_bpe(modelo, *pedido)) == {rejeicao}

    def test_em_producao_as_regras_sem_marca_comecam_em_14_12_2026(self, modelo: str) -> None:
        antigo = BPE[modelo][0]("1", None, VESPERA_DA_NT, (True, False, False))
        _conferir_bpe(modelo, *antigo, VESPERA_DA_NT, "producao")
        assert _rejeicoes(lambda: _conferir_bpe(modelo, *antigo, VESPERA_DA_NT, "homologacao")) == {
            "1100",
            "1101",
        }
        assert _rejeicoes(lambda: _conferir_bpe(modelo, *antigo)) == {"1100"}

    @pytest.mark.parametrize("regime", [None, "2", "3", "4"])
    def test_gibscbs_exigido_pelo_cst_no_regime_normal(self, modelo: str, regime) -> None:
        """§6, 01 (rejeição 315): o CST 000 exige o gIBSCBS; o CST 410 (imunidade e não incidência), não."""
        ibs_sn, cbs_sn = TABELA.get(("3", regime), (True, False, False))[1:]
        emitente, documento = BPE[modelo][0]("3", regime, grupos=(False, ibs_sn, cbs_sn))
        detalhe = _tem_recusa(modelo, emitente, documento, DIA_DA_NT, "REGRA_LEIAUTE")
        assert "§6 (rejeição 315)" in detalhe["regra"]
        _ibscbs(documento).update(CST="410", cClassTrib="410999")
        _conferir_bpe(modelo, emitente, documento)

    def test_em_producao_a_315_tambem_comeca_em_14_12_2026(self, modelo: str) -> None:
        pedido = BPE[modelo][0]("3", None, VESPERA_DA_NT, (False, False, False))
        _conferir_bpe(modelo, *pedido, VESPERA_DA_NT, "producao")
        assert _rejeicoes(lambda: _conferir_bpe(modelo, *pedido)) == {"315"}

    @pytest.mark.parametrize("diferenca", [-1, 1])
    def test_vibs_e_a_soma_da_uf_e_do_municipio(self, modelo: str, diferenca: int) -> None:
        emitente, documento = BPE[modelo][0]("3", "4")
        soma = _ibscbs(documento)["gIBSCBS"]["vIBS_cents"]
        _ibscbs(documento)["gIBSCBS"]["vIBS_cents"] = soma + diferenca
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_bpe(modelo, emitente, documento)
        [detalhe] = [d for d in erro.value.extras["detalhes"] if "vIBSUF + vIBSMun" in d["regra"]]
        assert (detalhe["esperado"], detalhe["recebido"]) == (soma, soma + diferenca)

    @pytest.mark.parametrize(
        ("quando", "ppm", "passa"),
        [
            (DIA_DA_NT, 9000, True),
            (DIA_DA_NT, 0, True),
            (FEVEREIRO, 0, True),
            (FEVEREIRO, 9000, True),
            (FEVEREIRO, 104000, True),
            (MARCO, 0, True),
            (MARCO, 104000, False),
        ],
    )
    def test_cbs_do_excesso_de_sublimite(
        self, modelo: str, quando: str, ppm: int, passa: bool
    ) -> None:
        """§6, 05 e 06 (rejeição 326): pode ser zero em 2026 e deve ser zero desde 2027; até 28/02/2027 a NT
        2027.001 (p. 3) aceita também a alíquota de teste."""
        emitente, documento = BPE[modelo][0]("2", None, quando)
        g = _ibscbs(documento)["gIBSCBS"]
        cbs = round(g["vBC_cents"] * ppm / 1_000_000)
        g["gCBS"] = {"pCBS_ppm": ppm, "vCBS_cents": cbs}
        if modelo == "bpe-tm":
            documento["total"]["IBSCBSTot"]["vCBS_cents"] = cbs
        if passa:
            _conferir_bpe(modelo, emitente, documento, quando)
            return
        detalhe = _tem_recusa(modelo, emitente, documento, quando, "REGRA_LEIAUTE")
        assert "rejeição 326" in detalhe["regra"]
        assert (detalhe["esperado"], detalhe["recebido"]) == (0, 104000)

    @pytest.mark.parametrize("caso", TABELA, ids=str)
    def test_xml_valida_no_xsd_oficial(self, modelo: str, caso) -> None:
        pedido, _modulo, classe_emitente, classe_documento, gerador, xsd = BPE[modelo]
        emitente, documento = pedido(*caso)
        _chave, xml = gerador.gerar_assinado(
            classe_emitente.model_validate(emitente),
            classe_documento.model_validate(documento),
            gerador_bpe.Identificacao(
                serie=1,
                numero=7,
                cbp="12345678",
                ambiente="2",
                dh_emissao=datetime.fromisoformat(DIA_DA_NT),
            ),
            _conferir_bpe(modelo, emitente, documento),
            CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()),
            cuf="43",
        )
        assert erros_xsd(xml, f"bpe-1.00/{xsd}") == []
        _confere_xml(xml, *caso, total=modelo in COM_TOTAL)


def _ibscbs(documento: dict[str, Any]) -> dict[str, Any]:
    """O grupo do único item do BP-e, do TA ou do TM."""
    if "detBPeTM" in documento:
        return documento["detBPeTM"][0]["det"][0]["imp"]["IBSCBS"]
    return documento["imp"]["IBSCBS"]


class TestTotalDoTM:
    """`IBSCBSTot` do BP-e TM: soma dos trechos (NT 2025.001 RTC v1.14a, rejeições 348 e 349; NT 2026.005 §7)."""

    def test_o_total_soma_os_trechos_e_entra_no_vtotdfe(self) -> None:
        """Dois trechos iguais de R$ 150,00 em 2027: IBS R$ 0,16 e CBS R$ 15,60 cada; 300,00 + 0,32 + 31,20."""
        emitente, documento = _bpe_tm("3", "2", EM_2027)
        trechos = documento["detBPeTM"][0]["det"]
        trechos.append({**copy.deepcopy(trechos[0]), "nViagem": "2"})
        documento["total"] = {
            "qPass": "100",
            "vBP_cents": 30000,
            "vBC_cents": 30000,
            "vICMS_cents": 3600,
            "vTotDFe_cents": 33152,
            "IBSCBSTot": {
                "vBCIBSCBS_cents": 30000,
                "vIBSUF_cents": 16,
                "vIBSMun_cents": 16,
                "vIBS_cents": 32,
                "vCBS_cents": 3120,
                "gTribSN": {"vIBSSN_cents": 24, "vCBSSN_cents": 92},
            },
        }
        totais = _conferir_bpe("bpe-tm", emitente, documento, EM_2027)
        assert totais.vTotDFe == 33152
        assert totais.ibscbs is not None and totais.ibscbs.sn == (24, 92)
        documento["total"]["vTotDFe_cents"] = 30000
        detalhe = _tem_recusa("bpe-tm", emitente, documento, EM_2027, "TOTAL_DIVERGENTE")
        assert (detalhe["tag"], detalhe["esperado"]) == ("total.vTotDFe_cents", 33152)

    @pytest.mark.parametrize("quando", [DIA_DA_NT, FEVEREIRO])
    def test_ate_fevereiro_de_2027_o_vtotdfe_e_o_vbp(self, quando: str) -> None:
        emitente, documento = _bpe_tm("3", "2", quando)
        documento["total"]["vTotDFe_cents"] = 15000
        assert _conferir_bpe("bpe-tm", emitente, documento, quando).vTotDFe == 15000

    def test_total_sem_trecho_com_o_grupo_e_trecho_sem_total(self) -> None:
        emitente, documento = _bpe_tm("3", None, grupos=(True, False, False))
        tot = documento["total"].pop("IBSCBSTot")
        detalhe = _tem_recusa("bpe-tm", emitente, documento, DIA_DA_NT, "REGRA_LEIAUTE")
        assert detalhe["campo"] == "total.IBSCBSTot" and "rejeição 349" in detalhe["regra"]
        documento["total"]["IBSCBSTot"] = tot
        documento["detBPeTM"][0]["det"][0]["imp"].pop("IBSCBS")
        detalhe = _tem_recusa("bpe-tm", emitente, documento, DIA_DA_NT, "REGRA_LEIAUTE")
        assert detalhe["campo"] == "total.IBSCBSTot" and "rejeição 348" in detalhe["regra"]

    @pytest.mark.parametrize(
        ("mudanca", "tag"),
        [
            ({"vIBSUF_cents": 14}, "vIBSUF_cents"),
            ({"gTribSN": {"vIBSSN_cents": 12, "vCBSSN_cents": 45}}, "gTribSN.vCBSSN_cents"),
            ({"gTribSN": None}, "gTribSN.vIBSSN_cents"),
        ],
    )
    def test_total_divergente(self, mudanca: dict, tag: str) -> None:
        emitente, documento = _bpe_tm("3", "2")
        documento["total"]["IBSCBSTot"] |= mudanca
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_bpe("bpe-tm", emitente, documento)
        assert erro.value.codigo == "TOTAL_DIVERGENTE"
        assert erro.value.extras["detalhes"][0]["tag"] == f"total.IBSCBSTot.{tag}"

    def test_conta_errada_no_trecho_diz_o_trecho(self) -> None:
        emitente, documento = _bpe_tm("3", None, grupos=(True, False, False))
        _ibscbs(documento)["gIBSCBS"]["gIBSUF"]["vIBSUF_cents"] = 14
        _ibscbs(documento)["gIBSCBS"]["vIBS_cents"] = 14
        documento["total"]["IBSCBSTot"] |= {"vIBSUF_cents": 14, "vIBS_cents": 14}
        detalhe = _tem_recusa("bpe-tm", emitente, documento, DIA_DA_NT, "TRIBUTO_INCONSISTENTE")
        assert detalhe["grupo"] == "detBPeTM[1].det[1].imp.IBSCBS.gIBSUF"
        assert (detalhe["esperado"], detalhe["recebido"]) == (15, 14)


# --------------------------------------------------------------------------------------------------- rotas


def _corpo(modelo: str, crt: str, regime: str | None, quando: str, **extra: Any) -> dict[str, Any]:
    emitente, documento = PEDIDOS[modelo](crt, regime, quando, **extra)
    return {"serie": 1, "dhEmi": quando, "emitente": emitente, "documento": documento}


PEDIDOS = {"nfcom": _nfcom, "bpe": _bpe, "bpe-ta": _bpe_ta, "bpe-tm": _bpe_tm}


async def _preparar_variante(cliente, sessao_db, transporte_falso) -> dict[str, str]:
    tenant = await bpe_comum.tenant_bpe(cliente, sessao_db)
    await bpe_variantes.cadastrar_endpoints_variantes(sessao_db)

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return _ret_da_variante(corpo)

    transporte_falso["impl"] = responder
    return tenant["cabecalho"]


@pytest.mark.parametrize("quando", [VESPERA_DA_NT, DIA_DA_NT, EM_2027])
@pytest.mark.parametrize("caso", [("1", None), ("2", None), ("3", "2")], ids=str)
@pytest.mark.parametrize("modelo", PEDIDOS)
async def test_pelas_rotas_v1_e_v2(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, caso, quando: str
) -> None:
    """Homologação: a emissão, o que só gera e o v2 em simulação levam o grupo ao XML; sem ele, 422 com a rejeição."""
    if modelo.startswith("bpe-"):
        cabecalho = await _preparar_variante(cliente, sessao_db, transporte_falso)
    else:
        cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    corpo = _corpo(modelo, *caso, quando)
    gerada = await cliente.post(f"/v1/{modelo}", json=corpo, headers=cabecalho)
    assert gerada.status_code == 200, gerada.text
    _confere_xml(gerada.content, *caso, total=modelo in COM_TOTAL)
    emitida = await cliente.post(
        f"/v1/{modelo}/emitir",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert emitida.status_code == 200 and emitida.json()["autorizado"], emitida.text
    referencia = uuid.uuid4().hex
    v2 = {**corpo, "referencia": referencia, "ambiente": "simulacao", "calculo": CALCULO}
    com_chave = {**cabecalho, "Idempotency-Key": referencia}
    aceita = await cliente.post(f"/v2/{modelo}/documentos", json=v2, headers=com_chave)
    assert aceita.status_code == 201 and aceita.json()["estado"] == "autorizado", aceita.text
    # O pacote oficial não traz XSD do processado do TA: a rota serve o assinado.
    qual = "xml-assinado" if modelo == "bpe-ta" else "xml"
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/{qual}", headers=cabecalho)
    _confere_xml(xml.content, *caso, total=modelo in COM_TOTAL)
    if modelo != "bpe-tm":  # o TM não tem documento auxiliar (NT BP-e 2020.002)
        impresso = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/pdf", headers=cabecalho)
        assert impresso.status_code == 200 and impresso.content.startswith(b"%PDF"), impresso.text

    sem = _corpo(modelo, *caso, quando, grupos=(TABELA[caso][0], False, False))
    recusada = await cliente.post(f"/v1/{modelo}", json=sem, headers=cabecalho)
    esperada = {"1": "1101", "2": "1103", "3": "1105"}[caso[0]]
    assert recusada.status_code == 422, recusada.text
    assert [d["regra"].split("rejeição ")[1][:4] for d in recusada.json()["detalhes"]] == [esperada]


COM_TOTAL = {"nfcom", "bpe-tm"}


async def _em_producao(cliente, sessao_db, transporte_falso, modelo: str) -> dict[str, str]:
    """Tenant do modelo com a produção habilitada e o autorizador falso respondendo por ela."""
    if modelo.startswith("bpe-"):
        cabecalho = await _preparar_variante(cliente, sessao_db, transporte_falso)
    else:
        cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, None)
    await em_producao(sessao_db, transporte_falso, modelo)
    return cabecalho


async def _emitir_em_producao(cliente, cabecalho, modelo: str, corpo: dict[str, Any]):
    return await cliente.post(
        f"/v1/{modelo}/emitir",
        json={**corpo, "ambiente": "producao"},
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )


@pytest.mark.parametrize(
    "quando",
    [DIA_DA_NT, "2026-12-31T23:59:00-03:00", "2027-01-01T00:00:00-03:00", FEVEREIRO, MARCO],
)
@pytest.mark.parametrize("modelo", PEDIDOS)
async def test_em_producao_a_regra_adiada_avisa_ate_a_vespera(
    cliente, sessao_db, transporte_falso, modelo: str, quando: str
) -> None:
    """v1.02, p. 3 e p. 7: o CRT 1 com meio `gTribSN` (1101) sai montado e com aviso até 28/02/2027; em 01/03, 422."""
    cabecalho = await _em_producao(cliente, sessao_db, transporte_falso, modelo)
    corpo = _corpo(modelo, "1", None, quando, grupos=(False, False, True))
    resposta = await _emitir_em_producao(cliente, cabecalho, modelo, corpo)
    if quando == MARCO:
        assert resposta.status_code == 422, resposta.text
        assert ["1101" in d["regra"] for d in resposta.json()["detalhes"]] == [True]
        return
    assert resposta.status_code == 200 and resposta.json()["autorizado"], resposta.text
    (aviso,) = resposta.json()["avisos"]
    assert aviso["codigo"] == "SIMPLES_REGRA_ADIADA"
    assert "rejeição 1101" in aviso["mensagem"] and "01/03/2027" in aviso["mensagem"]
    assert "v1.02" in aviso["fonte"]
    # Do TA o banco guarda o protocolo à parte: o pacote oficial não traz o processado dele.
    gravado = await sessao_db.scalar(select(FiscalDocument.xml_assinado))
    raiz = etree.fromstring(gravado.encode())
    item = next(raiz.iter("{*}IBSCBS"))
    assert [e.text for e in item.findall("{*}gTribSN/*/*")] == ["0.4560", "0.46"]
    documento = next(e for e in raiz.iter("{*}NFCom", "{*}BPe", "{*}BPeTA", "{*}BPeTM"))
    xsd = "nfcom-1.00/nfcom_v1.00.xsd" if modelo == "nfcom" else f"bpe-1.00/{BPE[modelo][5]}"
    assert erros_xsd(etree.tostring(documento), xsd) == []


@pytest.mark.parametrize("quando", [DIA_DA_NT, FEVEREIRO, MARCO])
async def test_em_producao_o_grupo_certo_ou_ausente_nao_avisa(
    cliente, sessao_db, transporte_falso, quando: str
) -> None:
    """Quem já segue a nota não tem o que corrigir; sem o grupo `IBSCBS`, a 1101 não se aplica até valer."""
    cabecalho = await _em_producao(cliente, sessao_db, transporte_falso, "nfcom")
    certo = await _emitir_em_producao(
        cliente, cabecalho, "nfcom", _corpo("nfcom", "1", None, quando)
    )
    assert certo.status_code == 200 and certo.json()["avisos"] == [], certo.text
    sem = _corpo("nfcom", "1", None, quando)
    sem["documento"] = nfcom_comum.documento()
    ausente = await _emitir_em_producao(cliente, cabecalho, "nfcom", sem)
    assert ausente.status_code == 200, ausente.text
    esperado = ["SIMPLES_SEM_GTRIBSN"] if quando == MARCO else []
    assert [a["codigo"] for a in ausente.json()["avisos"]] == esperado


def _xml_do_simples(quando: str = FEVEREIRO, tp_amb: str = "1", mod: str = "57") -> str:
    """CT-e do CRT 3 com opção pendente pelo CRT 2 (regime 3) e gIBSSN a mais: a 1106."""
    return (
        f"<CTe><ide><mod>{mod}</mod><dhEmi>{quando}</dhEmi><tpAmb>{tp_amb}</tpAmb></ide><emit><CRT>3</CRT>"
        "<tpRegimeIBSCBS>3</tpRegimeIBSCBS></emit><imp><IBSCBS><gIBSCBS/><gTribSN><gIBSSN/><gCBSSN/></gTribSN></IBSCBS>"
        "</imp></CTe>"
    )


@pytest.mark.parametrize(
    ("xml", "avisa"),
    [
        *((_xml_do_simples(mod=mod), True) for mod in ("57", "62", "63", "67")),
        (_xml_do_simples(mod="55"), False),  # NF-e: outra nota técnica
        (_xml_do_simples(MARCO), False),
        (_xml_do_simples("2027-03-01T02:59:59+00:00"), True),
        (_xml_do_simples("2027-02-28T22:00:00-05:00"), False),
        (_xml_do_simples(tp_amb="2"), False),  # em homologação a regra já recusa
        (_xml_do_simples().replace("<gIBSSN/>", ""), False),
        # 1100 não foi adiada: não é assunto deste aviso
        (
            _xml_do_simples().replace(
                "<CRT>3</CRT><tpRegimeIBSCBS>3</tpRegimeIBSCBS>", "<CRT>1</CRT>"
            ),
            False,
        ),
        (_xml_do_simples().replace("<CRT>3</CRT>", ""), False),
    ],
)
def test_quando_a_regra_adiada_avisa(xml: str, avisa: bool) -> None:
    avisos = aviso_total_dfe.avisos_do_xml(xml)
    assert [a.codigo for a in avisos] == ["SIMPLES_REGRA_ADIADA"] * avisa
    assert all("rejeição 1106" in a.mensagem for a in avisos)


# --------------------------------------------------------------------------- a tabela de vigência e a 315 do CT-e


def test_a_vigencia_em_producao_e_por_rejeicao() -> None:
    """NT 2026.005 v1.02 da NFCom, do BP-e e do CT-e, §§ 4, 6 e 7 (pp. 5 a 9), na página renderizada: só sete têm a marca."""
    desde_marco = {"1101", "1103", "1104", "1105", "1106", "1108", "1109"}
    desde_dezembro = {
        "315",
        "326",
        "1090",
        "1091",
        "1092",
        "1100",
        "1102",
        "1107",
        "1110",
        "1111",
        "1112",
    }
    assert set(simples.EM_PRODUCAO) == desde_marco | desde_dezembro
    assert desde_marco == simples.ADIADAS
    for rejeicao in desde_marco:
        assert not simples.vigente(rejeicao, date(2027, 2, 28), homologacao=False)
        assert simples.vigente(rejeicao, date(2027, 3, 1), homologacao=False)
        assert simples.vigente(rejeicao, date(2026, 12, 1), homologacao=True)
    for rejeicao in desde_dezembro:
        assert not simples.vigente(rejeicao, date(2026, 12, 13), homologacao=False)
        assert simples.vigente(rejeicao, date(2026, 12, 14), homologacao=False)


@pytest.mark.parametrize("modelo", ["cte", "cteos"])
@pytest.mark.parametrize(
    ("crt", "regime", "exige"),
    [
        ("1", "1", True),
        ("2", "1", True),
        ("2", None, True),
        ("3", None, True),
        ("1", None, False),
        # O MEI não pode levar o grupo (1107, regra 11 do §6): a 315 e a 1107 se excluem, e ele não é recusado pela 315.
        ("4", None, False),
    ],
)
def test_a_315_do_cte(modelo: str, crt: str, regime: str | None, exige: bool) -> None:
    """§6, 01 (p. 6): a exceção "CRT 1, 2 ou 4" está riscada. O CST 410 não exige o grupo de ninguém."""

    def validar(cst: str, classe: str, dia: date) -> None:
        ibscbs_cte.conferir_tabelas(
            ibscbs_cte.IbsCbs(cst, classe),
            emissao=dia,
            homologacao=False,
            crt=crt,
            regime=regime,
            uf_emitente="GO",
            modelo=modelo,
        )

    validar("410", "410001", date(2026, 12, 14))
    if exige:
        with pytest.raises(ibscbs_cte.RecusaPelasTabelas, match="315"):
            validar("000", "000001", date(2026, 12, 14))
    else:
        validar("000", "000001", date(2026, 12, 14))
    if crt != "3":
        validar("000", "000001", date(2026, 12, 13))


# ------------------------------------------------------------------------------ alíquotas do ano no BP-e (316, 321, 326)

DE_2026, DE_2027 = (1000, 0, 9000), (500, 500, 104000)


def _bpe_com(modelo: str, aliquotas: tuple[int, int, int], quando: str, *, cmun: str | None = None):
    """Pedido do regime normal com estas alíquotas, contas e totais certos."""
    emitente, documento = BPE[modelo][0]("3", None, quando, (True, False, False))
    if cmun is not None:
        emitente["enderEmit"] |= {"cMun": cmun, "UF": "AM", "CEP": "69000000"}
        if modelo == "bpe":
            documento["ide"] |= {"UFIni": "AM", "cMunIni": cmun, "UFFim": "AM", "cMunFim": cmun}
    if modelo != "bpe-tm":
        base = documento["imp"]["IBSCBS"]["gIBSCBS"]["vBC_cents"]
        documento["imp"]["IBSCBS"] = _grupo(base, aliquotas, True, False, False)
        return emitente, documento
    grupo = _grupo(15000, aliquotas, True, False, False)
    documento["detBPeTM"][0]["det"][0]["imp"]["IBSCBS"] = grupo
    g = grupo["gIBSCBS"]
    documento["total"]["IBSCBSTot"] |= {
        "vIBSUF_cents": g["gIBSUF"]["vIBSUF_cents"],
        "vIBSMun_cents": g["gIBSMun"]["vIBSMun_cents"],
        "vIBS_cents": g["vIBS_cents"],
        "vCBS_cents": g["gCBS"]["vCBS_cents"],
    }
    return emitente, documento


@pytest.mark.parametrize("modelo", BPE)
class TestAliquotasDoBPe:
    """NT BP-e 2026.004 v1.02 §3 (pp. 6 a 8) e NT BP-e 2027.001 v1.00, p. 3."""

    @pytest.mark.parametrize(
        ("quando", "ambiente", "aliquotas", "rejeicoes"),
        [
            (DEZEMBRO, "producao", DE_2026, set()),
            (DEZEMBRO, "producao", DE_2027, {"316", "321", "326"}),
            (DEZEMBRO, "homologacao", DE_2027, set()),
            (JANEIRO, "producao", DE_2026, set()),
            (JANEIRO, "producao", DE_2027, set()),
            (FEVEREIRO, "producao", DE_2026, set()),
            (FEVEREIRO, "homologacao", (1000, 500, 104000), set()),
            (FEVEREIRO, "producao", (700, 200, 50000), {"316", "321", "326"}),
            ("2027-03-01T02:59:00+00:00", "producao", DE_2026, set()),
            (MARCO, "producao", DE_2027, set()),
            (MARCO, "producao", DE_2026, {"316", "321", "326"}),
            (MARCO, "homologacao", DE_2026, {"316", "321", "326"}),
        ],
    )
    def test_as_bordas(self, modelo: str, quando, ambiente, aliquotas, rejeicoes) -> None:
        emitente, documento = _bpe_com(modelo, aliquotas, quando)
        if not rejeicoes:
            _conferir_bpe(modelo, emitente, documento, quando, ambiente)
            return
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_bpe(modelo, emitente, documento, quando, ambiente)
        detalhes = erro.value.extras["detalhes"]
        assert {re.search("rejeição ([0-9]+)", d["regra"])[1] for d in detalhes} == rejeicoes
        raiz = "detBPeTM[1].det[1].imp" if modelo == "bpe-tm" else "imp"
        assert [d["campo"] for d in detalhes] == [
            f"{raiz}.IBSCBS.gIBSCBS.gIBSUF.pIBSUF_ppm",
            f"{raiz}.IBSCBS.gIBSCBS.gIBSMun.pIBSMun_ppm",
            f"{raiz}.IBSCBS.gIBSCBS.gCBS.pCBS_ppm",
        ]

    def test_cbs_zero_da_area_incentivada_ate_a_vespera(self, modelo: str) -> None:
        """Exceção 2 da regra de 2026; desde 01/03/2027 o zero pede o `gALCZFMCBS`, que o pedido não tem."""
        manaus = _bpe_com(modelo, (500, 500, 0), FEVEREIRO, cmun="1302603")
        _conferir_bpe(modelo, *manaus, FEVEREIRO)
        fora = _tem_recusa(modelo, *_bpe_com(modelo, (500, 500, 0), FEVEREIRO), FEVEREIRO, REGRA)
        assert fora["esperado"] == [9000, 104000]
        depois = _bpe_com(modelo, (500, 500, 0), MARCO, cmun="1302603")
        assert _tem_recusa(modelo, *depois, MARCO, REGRA)["esperado"] == [104000]

    def test_no_excesso_de_sublimite_so_o_ibs_segue_a_tabela(self, modelo: str) -> None:
        """CRT 2 sem regime: a CBS é zero desde 01/03/2027 e zero ou a do ano antes; o IBS segue o ano."""
        for quando in (DEZEMBRO, FEVEREIRO, MARCO):
            _conferir_bpe(modelo, *BPE[modelo][0]("2", None, quando), quando)
        emitente, documento = _bpe_com(modelo, (500, 500, 50000), FEVEREIRO)
        emitente["CRT"] = "2"
        recusa = _tem_recusa(modelo, emitente, documento, FEVEREIRO, REGRA)
        assert recusa["recebido"] == 50000
        emitente, documento = _bpe_com(modelo, (1000, 0, 0), MARCO)
        emitente["CRT"] = "2"
        with pytest.raises(ErroDeCliente) as erro:
            _conferir_bpe(modelo, emitente, documento, MARCO, "homologacao")
        regras = {
            re.search("rejeição ([0-9]+)", d["regra"])[1] for d in erro.value.extras["detalhes"]
        }
        assert regras == {"316", "321", "1103"}

    def test_classificacao_fora_da_tabela_nao_confere(self, modelo: str) -> None:
        """Sem a classificação não se sabe se a tributação é a regular: quem confere é o autorizador."""
        emitente, documento = _bpe_com(modelo, (700, 200, 50000), MARCO)
        no_tm = modelo == "bpe-tm"
        imp = documento["detBPeTM"][0]["det"][0]["imp"] if no_tm else documento["imp"]
        imp["IBSCBS"]["cClassTrib"] = "999999"
        _conferir_bpe(modelo, emitente, documento, MARCO)
