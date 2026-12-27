"""IBS/CBS no CT-e OS (modelo 67) e a rejeição 1055 no CT-e, no CT-e Simplificado e no CT-e OS.

Fontes: `TCTeOS` do `cteTiposBasico_v4.00.xsd` (`imp/IBSCBS`, `imp/vTotDFe`, `emit/tpRegimeIBSCBS`, `vPrest/vTPrestLiq`);
NT CT-e 2025.001 v1.14b §5 e §7, NT CT-e 2026.004 v1.02 §2 a §5 e NT CT-e 2026.005 SN v1.02 §4 e §6, que valem para os
modelos 57 e 67.

Valores à mão, sobre R$ 1.000,00 em 2026: IBS da UF 0,10 % = 1,00; IBS do município 0; CBS 0,90 % = 9,00.
"""

from __future__ import annotations

import base64
import gzip
from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import ibscbs as reforma
from app.cteos import validar
from app.cteos.autorizacao import validar_proc
from app.cteos.gerador import gerar, gerar_assinado, validar_regras
from app.cteos.schemas import CTeOSIn
from app.danfe.cteos import extrair_dacte_os, gerar_dacte_os
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from lxml import etree
from sqlalchemy import func, select

from tests import cte_comum, ctesimp_comum
from tests import cteos_comum as os_
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import tenant_com_escopo
from tests.test_cte_conteudo import _cnpj_com_dv
from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = os_.CNPJ[:8]
FILIAL = _cnpj_com_dv(RAIZ + "0002")
ROTA = "/v1/transportes/cte-os"
IMP = "infCte/imp"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def ibscbs(**extra: Any) -> dict[str, Any]:
    return {
        "cst": "000",
        "c_class_trib": "000001",
        "valores": {
            "base": "1000.00",
            "ibs_uf": {"aliquota": "0.10", "valor": "1.00"},
            "ibs_mun": {"aliquota": "0.00", "valor": "0.00"},
            "valor_ibs": "1.00",
            "cbs": {"aliquota": "0.90", "valor": "9.00"},
        },
        **extra,
    }


def pedido(grupo: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return os_.pedido(
        **{"ibscbs": ibscbs() if grupo is None else grupo, "valor_total_dfe": "1000.00", **extra}
    )


def _emitente(**extra: Any) -> dict[str, Any]:
    return {**os_.pedido()["emitente"], **extra}


def _dados(corpo: dict[str, Any], *, ambiente: str = "2"):
    return CTeOSIn(**corpo).para_dominio(ambiente=ambiente)


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext("/".join(f"{{{os_.NS}}}{parte}" for parte in caminho.split("/")))


# ------------------------------------------------------------------ XML


def test_grupo_completo_sai_no_xml_e_valida_no_xsd(certificado) -> None:
    raiz = etree.fromstring(
        gerar_assinado(_dados(pedido(valor_liquido="871.00", valor_total="1000.00")), certificado)
    )
    assert _texto(raiz, f"{IMP}/IBSCBS/cClassTrib") == "000001"
    assert _texto(raiz, f"{IMP}/IBSCBS/gIBSCBS/vIBS") == "1.00"
    assert _texto(raiz, f"{IMP}/IBSCBS/gIBSCBS/gCBS/vCBS") == "9.00"
    assert _texto(raiz, f"{IMP}/vTotDFe") == "1000.00"
    assert _texto(raiz, "infCte/vPrest/vTPrestLiq") == "871.00"
    assert _texto(raiz, "infCte/emit/tpRegimeIBSCBS") is None


def test_simples_sem_regime_regular_com_gtribsn(certificado) -> None:
    grupo = ibscbs(
        valores=None,
        simples_nacional={
            "aliquota_ibs": "0.10",
            "valor_ibs": "1.00",
            "aliquota_cbs": "0.50",
            "valor_cbs": "5.00",
        },
    )
    raiz = etree.fromstring(
        gerar_assinado(_dados(pedido(grupo, emitente=_emitente(crt="1"))), certificado)
    )
    assert _texto(raiz, f"{IMP}/IBSCBS/gTribSN/gIBSSN/vIBSSN") == "1.00"
    assert _texto(raiz, f"{IMP}/IBSCBS/gTribSN/gCBSSN/vCBSSN") == "5.00"
    assert raiz.find(f".//{{{os_.NS}}}gIBSCBS") is None


def test_regime_do_emitente_e_estorno_com_doacao(certificado) -> None:
    tomador = {**os_.pedido()["tomador"], "cnpj": cte_comum.CNPJ_DESTINATARIO}
    doacao = ibscbs(
        cst="410",
        c_class_trib="410026",
        doacao=True,
        valores=None,
        estorno_credito={"valor_ibs": "0.10", "valor_cbs": "0.90"},
    )
    raiz = etree.fromstring(
        gerar_assinado(
            _dados(pedido(doacao, tomador=tomador, emitente=_emitente(regime_ibscbs="4"))),
            certificado,
        )
    )
    assert _texto(raiz, "infCte/emit/tpRegimeIBSCBS") == "4"
    assert _texto(raiz, f"{IMP}/IBSCBS/indDoacao") == "1"
    assert _texto(raiz, f"{IMP}/IBSCBS/gEstornoCred/vCBSEstCred") == "0.90"


def test_sem_ibscbs_o_xml_nao_muda() -> None:
    """O grupo é opcional (a regra 001/310 é futura): o pedido de antes sai como antes."""
    raiz = gerar(os_.dados())
    for tag in ("IBSCBS", "vTotDFe", "vTPrestLiq", "tpRegimeIBSCBS"):
        assert raiz.find(f".//{{{os_.NS}}}{tag}") is None, tag


# ------------------------------------------------------------------ regras


UF_2027 = {
    "base": "1000.00",
    "ibs_uf": {"aliquota": "0.05", "valor": "0.50"},
    "ibs_mun": {"aliquota": "0.05", "valor": "0.50"},
    "valor_ibs": "1.00",
    "cbs": {"aliquota": "10.40", "valor": "104.00"},
}


@pytest.mark.parametrize(
    ("corpo", "rejeicao"),
    [
        pytest.param(lambda: pedido(ibscbs(c_class_trib="000999")), "312", id="inexistente"),
        # 410015 cabe no CT-e 57 e não no 67; 400002 é o contrário (colunas indCTe e indCTeOS)
        pytest.param(
            lambda: pedido({"cst": "410", "c_class_trib": "410015"}), "388", id="so-do-cte-57"
        ),
        pytest.param(
            lambda: pedido(
                ibscbs(
                    valores={
                        **ibscbs()["valores"],
                        "cbs": {"aliquota": "0.90", "valor": "8.00"},
                    }
                )
            ),
            "327",
            id="conta-da-cbs",
        ),
        pytest.param(lambda: pedido(valor_total_dfe=None), "360", id="sem-vtotdfe"),
        pytest.param(lambda: pedido(valor_total_dfe="1010.00"), "365", id="vtotdfe-de-2026"),
        pytest.param(
            lambda: pedido(valor_receber="1000.01", componentes=[]), "531", id="valor-a-receber"
        ),
        pytest.param(
            lambda: os_.pedido(valor_receber="1000.01", componentes=[]), "531", id="531-sem-ibscbs"
        ),
        pytest.param(
            lambda: pedido(emitente=_emitente(regime_ibscbs="1")), "1091", id="regime-do-crt-3"
        ),
        pytest.param(
            lambda: os_.pedido(emitente=_emitente(crt="4", regime_ibscbs="1")),
            "1092",
            id="regime-do-mei-sem-grupo",
        ),
        pytest.param(lambda: pedido(emitente=_emitente(crt="1")), "1100", id="simples"),
        # o dhEmi é de 01/03/2027 em Brasília: a alíquota de 2026 não vale
        pytest.param(
            lambda: pedido(
                data_emissao="2027-03-01T03:00:00+00:00",
                modal=None,
                tipo_servico="7",
                gtves=os_.gtves(),
            ),
            "316",
            id="aliquota-do-ano",
        ),
    ],
)
def test_regras_com_a_rejeicao(corpo, rejeicao) -> None:
    with pytest.raises(ValueError, match=f"rejeição {rejeicao}"):
        validar_regras(_dados(corpo()))


def test_cclasstrib_so_do_ct_e_os_passa_no_67_e_nao_no_57() -> None:
    validar_regras(_dados(pedido({"cst": "400", "c_class_trib": "400002"})))
    corpo = cte_comum.pedido(
        ibscbs={"cst": "400", "c_class_trib": "400002"}, valor_total_dfe="100.00"
    )
    from app.cte.gerador import validar_regras as validar_57
    from app.cte.schemas import CTeIn

    with pytest.raises(reforma.RecusaPelasTabelas, match="rejeição 388"):
        validar_57(CTeIn(**corpo).para_dominio(ambiente="2"))


def test_vtotdfe_desde_a_incidencia_soma_ibs_e_cbs_e_limita_o_valor_a_receber() -> None:
    de_2027 = replace(
        _dados(pedido(ibscbs(valores=UF_2027), valor_total_dfe="1105.00")),
        data_emissao=datetime(2027, 3, 1, 0, 0, tzinfo=os_.FUSO),
        valor_receber=D("1105.00"),
        componentes=(),
    )
    modal = de_2027.modal
    assert modal is not None and modal.fretamento is not None
    viagem = replace(modal.fretamento, dh_viagem=datetime(2027, 3, 2, 8, 0, tzinfo=os_.FUSO))
    de_2027 = replace(de_2027, modal=replace(modal, fretamento=viagem))
    validar_regras(de_2027)
    with pytest.raises(ValueError, match="rejeição 365"):
        validar_regras(replace(de_2027, valor_total_dfe=D("1000.00")))
    with pytest.raises(ValueError, match="rejeição 531"):
        validar_regras(replace(de_2027, valor_receber=D("1105.01")))
    # Na véspera o total é só a prestação.
    vespera = replace(de_2027, data_emissao=datetime(2027, 2, 28, 23, 59, tzinfo=os_.FUSO))
    validar_regras(replace(vespera, valor_total_dfe=D("1000.00"), valor_receber=D("1000.00")))
    with pytest.raises(ValueError, match="rejeição 365"):
        validar_regras(vespera)


def test_a_data_e_a_do_dhemi_em_brasilia() -> None:
    """02h UTC de 01/03/2027 ainda é 28/02/2027 em Brasília: valem também as alíquotas de 2026."""
    corpo = pedido(
        data_emissao="2027-03-01T02:00:00+00:00", modal=None, tipo_servico="7", gtves=os_.gtves()
    )
    validar_regras(_dados(corpo))


def test_ambiente_do_documento_decide_a_aliquota_de_teste() -> None:
    corpo = pedido(ibscbs(valores=UF_2027))
    validar_regras(_dados(corpo, ambiente="2"))
    with pytest.raises(ValueError, match="rejeição 316"):
        validar_regras(_dados(corpo, ambiente="1"))


# ------------------------------------------------------------------ 1055, nos três documentos


DOACAO = reforma.IbsCbs("000", "000001", doacao=True)
CPF_DA_RAIZ = RAIZ + "000"


@pytest.mark.parametrize(
    ("emitente", "tomador", "recusa"),
    [
        (os_.CNPJ, os_.CNPJ, True),
        (os_.CNPJ, FILIAL, True),
        (FILIAL, os_.CNPJ, True),
        (os_.CNPJ, cte_comum.CNPJ_DESTINATARIO, False),
        (os_.CNPJ, CPF_DA_RAIZ, False),
        (os_.CNPJ, None, False),
    ],
    ids=["mesmo", "matriz-filial", "filial-matriz", "outro", "cpf-com-a-raiz", "sem-tomador"],
)
def test_1055_compara_o_cnpj_base(emitente, tomador, recusa) -> None:
    """NT CT-e 2026.004 v1.02 §3, p. 9: "o CNPJ-Base/CPF do emitente deve ser diferente"."""
    assert FILIAL != os_.CNPJ and FILIAL[:8] == os_.CNPJ[:8]
    if recusa:
        with pytest.raises(ValueError, match="rejeição 1055"):
            reforma.conferir_doacao(DOACAO, emitente=emitente, tomador=tomador)
    else:
        reforma.conferir_doacao(DOACAO, emitente=emitente, tomador=tomador)
    reforma.conferir_doacao(replace(DOACAO, doacao=False), emitente=emitente, tomador=tomador)


@pytest.mark.parametrize("cnpj_tomador", [FILIAL, cte_comum.CNPJ_DESTINATARIO])
def test_1055_no_simplificado_e_no_ct_e_os(cnpj_tomador) -> None:
    from app.ctesimp.gerador import validar_regras as validar_simp
    from app.ctesimp.schemas import CTeSimplificadoIn

    simp = ctesimp_comum.pedido(
        entregas=[
            ctesimp_comum.entrega(n, ibscbs=ctesimp_comum.ibscbs_item(doacao=n == 2))
            for n in (1, 2)
        ],
        tomador=ctesimp_comum.tomador(cnpj=cnpj_tomador),
    )
    tomador = {**os_.pedido()["tomador"], "cnpj": cnpj_tomador}
    casos = (
        (lambda: validar_simp(CTeSimplificadoIn(**simp).para_dominio(ambiente="2")), "nItem: 2"),
        (lambda: validar_regras(_dados(pedido(ibscbs(doacao=True), tomador=tomador))), ""),
    )
    for validar_, trecho in casos:
        if cnpj_tomador == FILIAL:
            with pytest.raises(ValueError, match=rf"rejeição 1055.*{trecho}"):
                validar_()
        else:
            validar_()


# ------------------------------------------------------------------ DACTE OS


def test_dacte_os_imprime_o_quadro_do_ibs_e_da_cbs(certificado) -> None:
    grupo = ibscbs(
        simples_nacional={
            "aliquota_ibs": "0.11",
            "valor_ibs": "1.10",
            "aliquota_cbs": "0.52",
            "valor_cbs": "5.20",
        }
    )
    xml = gerar_assinado(_dados(pedido(grupo, emitente=_emitente(regime_ibscbs="2"))), certificado)
    dados = extrair_dacte_os(xml)
    quadro = dict(dados.ibs_cbs)
    assert quadro["CST IBS/CBS"] == "000" and quadro["CLASSIFICAÇÃO TRIBUTÁRIA"] == "000001"
    assert quadro["VALOR DO IBS"] == "1,00" and quadro["VALOR DA CBS"] == "9,00"
    assert quadro["VALOR IBS SIMPLES NACIONAL"] == "1,10"
    assert quadro["VALOR CBS SIMPLES NACIONAL"] == "5,20"
    assert dados.valor_total_dfe == "1.000,00"
    texto = colapsar(texto_normalizado(gerar_dacte_os(dados)))
    for trecho in ("IBS E CBS", "VALOR DA CBS", "9,00", "VALOR TOTAL DO DOCUMENTO", "1.000,00"):
        assert trecho in texto, trecho


def test_dacte_os_sem_o_grupo_nao_tem_o_quadro(certificado) -> None:
    dados = extrair_dacte_os(gerar_assinado(os_.dados(), certificado))
    assert dados.ibs_cbs == [] and dados.valor_total_dfe == ""
    assert "IBS E CBS" not in colapsar(texto_normalizado(gerar_dacte_os(dados)))
    sem_imp = f'<CTeOS xmlns="{os_.NS}"><infCte Id="CTe{os_.CHAVE}"/></CTeOS>'
    assert extrair_dacte_os(sem_imp).ibs_cbs == []


# ------------------------------------------------------------------ rotas


@pytest.mark.parametrize("sufixo", ["", "/emitir"])
async def test_rota_recusa_antes_do_certificado_do_numero_e_da_rede(
    cliente, sessao_db, transporte_falso, sufixo
) -> None:
    async def rede(**_chamada: object) -> bytes:
        raise AssertionError("o pedido recusado chegou ao transporte")

    transporte_falso["impl"] = rede
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    errado = pedido({"cst": "410", "c_class_trib": "410015"})
    resposta = await cliente.post(f"{ROTA}{sufixo}", json=errado, headers=cab)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert resposta.json()["detalhes"] == [
        {
            "campo": "IBSCBS/cClassTrib",
            "regra": "NT CT-e 2025.001 v1.14b, regra 004-a, rejeição 388",
            "recebido": "410015",
        }
    ]
    for tabela in (FiscalDocument, NumeracaoIdentidade):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0
    for valido in (pedido(), os_.pedido()):
        resposta = await cliente.post(f"{ROTA}{sufixo}", json=valido, headers=cab)
        assert "certificado" in resposta.text.lower() and "rejeição" not in resposta.text


async def test_rota_emite_com_o_grupo_e_grava_o_proc_valido(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    sessao_db.add_all(os_.endpoints_cteos())
    await sessao_db.commit()
    enviados: list[bytes] = []

    async def autoriza(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        assert url == os_.URL_RECEPCAO
        mensagem = etree.fromstring(corpo).find(".//{*}cteDadosMsg")
        enviados.append(gzip.decompress(base64.b64decode(mensagem.text)))
        return os_.ret_cteos()

    transporte_falso["impl"] = autoriza
    cab = tenant_pronto["cabecalho"]
    resposta = await cliente.post(f"{ROTA}/emitir", json=pedido(), headers=cab)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    validar(enviados[0])
    assert _texto(etree.fromstring(enviados[0]), f"{IMP}/IBSCBS/gIBSCBS/vIBS") == "1.00"
    guardado = await cliente.get(f"{ROTA}/{os_.CHAVE}/xml", headers=cab)
    assert guardado.status_code == 200, guardado.text
    validar_proc(guardado.content)
    assert extrair_dacte_os(guardado.content).valor_total_dfe == "1.000,00"
