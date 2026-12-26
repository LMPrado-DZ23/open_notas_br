"""`gTribSN` e `tpRegimeIBSCBS` do Simples Nacional nos DF-e de serviço (NT 2026.005 v1.01 da NFCom e do BP-e).

A tabela do §2.2 e as regras dos §§4, 6 e 7 estão escritas à mão aqui: o que cada par CRT x `tpRegimeIBSCBS` informa e a
rejeição de cada desvio. Regras puras primeiro; depois o XML no XSD oficial e as rotas, com PostgreSQL real e autorizador
falso, dos dois lados de 14/12/2026 e da virada do ano.
"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import ErroDeCliente
from app.nfcom import gerador as gerador_nfcom
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from lxml import etree

from tests import nfcom_comum
from tests.test_aviso_total_dfe import CALCULO, _preparar
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import erros_xsd

VESPERA_DA_NT = "2026-12-13T10:00:00-03:00"
DIA_DA_NT = "2026-12-14T00:00:00-03:00"
EM_2027 = "2027-03-10T10:00:00-03:00"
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
]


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
        dh_emissao=datetime.fromisoformat(quando),
        ambiente=ambiente,
    )


def _rejeicoes(chamada) -> set[str]:
    """As rejeições da NT 2026.005 citadas na recusa (todas `REGRA_LEIAUTE`, com a tag)."""
    with pytest.raises(ErroDeCliente) as erro:
        chamada()
    assert erro.value.codigo == "REGRA_LEIAUTE"
    detalhes = erro.value.extras["detalhes"]
    assert all("2026.005 v1.01 §" in d["regra"] for d in detalhes), detalhes
    return {d["regra"].split("rejeição ")[1][:4] for d in detalhes}


class TestNFCom:
    @pytest.mark.parametrize("quando", [DIA_DA_NT, EM_2027])
    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao", "producao"])
    @pytest.mark.parametrize("caso", TABELA, ids=str)
    def test_a_tabela_da_nt_passa(self, caso, ambiente: str, quando: str) -> None:
        _conferir_nfcom(*_nfcom(*caso, quando), quando, ambiente)

    @pytest.mark.parametrize("ambiente", ["homologacao", "simulacao", "producao"])
    @pytest.mark.parametrize(("caso", "rejeicoes"), DESVIOS, ids=str)
    def test_cada_desvio_tem_a_sua_rejeicao(self, caso, rejeicoes, ambiente: str) -> None:
        crt, regime, *grupos = caso
        emitente, documento = _nfcom(crt, regime, grupos=tuple(grupos))
        assert (
            _rejeicoes(lambda: _conferir_nfcom(emitente, documento, DIA_DA_NT, ambiente))
            == rejeicoes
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

    def test_em_producao_a_exigencia_comeca_em_14_12_2026(self) -> None:
        """Na véspera o pedido como era passa em produção, e em homologação (já implantada) é recusado."""
        antigo = _nfcom("1", None, VESPERA_DA_NT, (True, False, False))
        _conferir_nfcom(*antigo, VESPERA_DA_NT, "producao")
        for quando, ambiente in ((VESPERA_DA_NT, "homologacao"), (DIA_DA_NT, "producao")):
            assert _rejeicoes(
                lambda q=quando, a=ambiente: _conferir_nfcom(*antigo, q, a)
            ) == {"1100", "1101"}

    def test_na_vespera_quem_ja_usa_as_tags_segue_as_regras(self) -> None:
        """Quem informa o grupo ou o regime antes da data tem a mesma conferência: tag incoerente não vai ao XML."""
        _conferir_nfcom(*_nfcom("1", None, VESPERA_DA_NT), VESPERA_DA_NT, "producao")
        incoerente = _nfcom("1", None, VESPERA_DA_NT, (False, True, False))
        assert _rejeicoes(lambda: _conferir_nfcom(*incoerente, VESPERA_DA_NT, "producao")) == {
            "1101"
        }
        so_regime = _nfcom("3", "2", VESPERA_DA_NT, (True, False, False))
        assert _rejeicoes(lambda: _conferir_nfcom(*so_regime, VESPERA_DA_NT, "producao")) == {
            "1105"
        }

    @pytest.mark.parametrize(
        ("quando", "ppm", "passa"),
        [(DIA_DA_NT, 9000, True), (EM_2027, 104000, True), (DIA_DA_NT, 0, False), (EM_2027, 0, False)],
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
        assert f"total.IBSCBSTot.gTribSN.{tag}" in [
            d["tag"] for d in erro.value.extras["detalhes"]
        ]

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


# --------------------------------------------------------------------------------------------------- rotas


def _corpo(modelo: str, crt: str, regime: str | None, quando: str, **extra: Any) -> dict[str, Any]:
    emitente, documento = PEDIDOS[modelo](crt, regime, quando, **extra)
    return {"serie": 1, "dhEmi": quando, "emitente": emitente, "documento": documento}


PEDIDOS = {"nfcom": _nfcom}


@pytest.mark.parametrize("quando", [VESPERA_DA_NT, DIA_DA_NT, EM_2027])
@pytest.mark.parametrize("caso", [("1", None), ("2", None), ("3", "2")], ids=str)
@pytest.mark.parametrize("modelo", PEDIDOS)
async def test_pelas_rotas_v1_e_v2(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, caso, quando: str
) -> None:
    """Homologação: a emissão, o que só gera e o v2 em simulação levam o grupo ao XML; sem ele, 422 com a rejeição."""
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
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/xml", headers=cabecalho)
    _confere_xml(xml.content, *caso, total=modelo in COM_TOTAL)
    impresso = await cliente.get(
        f"/v2/{modelo}/documentos/{referencia}/pdf", headers=cabecalho
    )
    assert impresso.status_code == 200 and impresso.content.startswith(b"%PDF"), impresso.text

    sem = _corpo(modelo, *caso, quando, grupos=(TABELA[caso][0], False, False))
    recusada = await cliente.post(f"/v1/{modelo}", json=sem, headers=cabecalho)
    esperada = {"1": "1101", "2": "1103", "3": "1105"}[caso[0]]
    assert recusada.status_code == 422, recusada.text
    assert [d["regra"].split("rejeição ")[1][:4] for d in recusada.json()["detalhes"]] == [esperada]


COM_TOTAL = {"nfcom"}
