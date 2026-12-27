"""O `vTotDFe` até 28/02/2027 e desde 01/03/2027, pelas rotas v1 e v2 dos oito modelos, com o XML no XSD oficial.

NT 2027.001 v1.00 de BP-e, CT-e, NF3e, NFCom, NFAg e NFGás, p. 3: "O campo vTotDFe, durante este período não deverá somar
IBS e CBS [...] até 28 de fevereiro de 2027 23:59". Regra 365 de cada uma: "A partir de 01/03/2027" soma. A data é a de
Brasília. PostgreSQL real e autorizador falso, dos dois lados da fronteira.
"""

from __future__ import annotations

import copy
import uuid
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

import pytest
from app.api.v1.bpe import evento_saida
from app.bpe import ErroBPe, evento
from app.contrato_v2.tipos import arredonda_par
from app.core.resiliencia import registro_padrao
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import WebserviceSefaz
from app.main import criar_app
from app.tributario import aviso_total_dfe, incidencia
from lxml import etree
from sqlalchemy import select, update

from notasbr.chave import montar_chave
from tests import (
    bpe_comum,
    bpe_variantes,
    cte_comum,
    ctesimp_comum,
    nf3e_comum,
    nfag_comum,
    nfcom_comum,
    nfgas_comum,
)
from tests import contrato_v2_transportes_comum as transportes
from tests.test_bpe_evento_ibscbs import _dados, _montar
from tests.test_bpe_variantes_rotas_v1 import _ret as _ret_da_variante
from tests.test_cteos_ibscbs import ibscbs as ibscbs_os
from tests.test_transportes_repeticao import ROTAS
from tests.verificacao_xmldsig import erros_xsd

ANTES, PRIMEIRO, VESPERA, INCIDENCIA = (
    "2026-12-31T23:59:00-03:00",
    "2027-01-01T00:00:00-03:00",
    "2027-02-28T23:59:00-03:00",
    "2027-03-01T00:00:00-03:00",
)
#: 28/02 às 23h59 e 01/03 à 0h de Brasília, escritos em outro fuso: o dia do texto é o errado nos dois.
VESPERA_EM_UTC, INCIDENCIA_NO_ACRE = "2027-03-01T02:59:00+00:00", "2027-02-28T22:00:00-05:00"
BORDAS = [ANTES, PRIMEIRO, VESPERA, VESPERA_EM_UTC, INCIDENCIA_NO_ACRE, INCIDENCIA]
COM_IBS_E_CBS = {INCIDENCIA, INCIDENCIA_NO_ACRE}
EM_TAGS = ("bpe", "nf3e", "nfcom", "nfag", "nfgas")
TRANSPORTES = {"cte": "cte", "cteos": "cte-os", "cte-simplificado": "cte-simplificado"}
MODELOS = (*EM_TAGS, *TRANSPORTES)
CALCULO = {
    "id": "c5d8a3f0-0000-4000-8000-000000000001",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


# ------------------------------------------------------------------------------- pedidos com as alíquotas do ano


def _recalcular(grupo: dict[str, Any], quando: str) -> tuple[int, int, int]:
    """Alíquotas do ano no `gIBSCBS`: 0,1% e 0,9% em 2026; 0,05% + 0,05% e 10,4% em 2027."""
    uf, mun, cbs = (1000, 0, 9000) if quando < "2027" else (500, 500, 104000)
    base = grupo["vBC_cents"]
    v_uf, v_mun, v_cbs = (arredonda_par(Decimal(base * ppm) / 1_000_000) for ppm in (uf, mun, cbs))
    if "gIBSUF" in grupo:
        grupo["gIBSUF"] = {"pIBSUF_ppm": uf, "vIBSUF_cents": v_uf}
        grupo["gIBSMun"] = {"pIBSMun_ppm": mun, "vIBSMun_cents": v_mun}
        grupo["vIBS_cents"] = v_uf + v_mun
        grupo["gCBS"] = {"pCBS_ppm": cbs, "vCBS_cents": v_cbs}
    else:
        grupo.update(
            pIBSUF_ppm=uf,
            vIBSUF_cents=v_uf,
            pIBSMun_ppm=mun,
            vIBSMun_cents=v_mun,
            pCBS_ppm=cbs,
            vCBS_cents=v_cbs,
        )
    return v_uf, v_mun, v_cbs


def _pedido_em_tags(modelo: str, quando: str) -> dict[str, Any]:
    if modelo == "nf3e":
        corpo = nf3e_comum.pedido(dhEmi=quando)
        _recalcular(corpo["itens"][0]["IBSCBS"]["gIBSCBS"], quando)
        return corpo
    comum = {"bpe": bpe_comum, "nfcom": nfcom_comum, "nfag": nfag_comum, "nfgas": nfgas_comum}[
        modelo
    ]
    documento = comum.documento()
    if modelo == "bpe":
        embarque = (datetime.fromisoformat(quando) + timedelta(hours=8)).isoformat()
        documento["infPassagem"]["dhEmb"] = embarque
        documento["infViagem"][0]["dhViagem"] = embarque
        documento["imp"]["IBSCBS"] = bpe_comum.ibscbs()
        _recalcular(documento["imp"]["IBSCBS"]["gIBSCBS"], quando)
    else:
        imposto = documento["det"][0]["imposto"]
        if modelo == "nfcom":
            imposto["IBSCBS"] = {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {"vBC_cents": 10000, "gIBSUF": {}},
            }
        v_uf, v_mun, v_cbs = _recalcular(imposto["IBSCBS"]["gIBSCBS"], quando)
        if modelo == "nfcom":
            documento["total"]["IBSCBSTot"] = {
                "vBCIBSCBS_cents": 10000,
                "gIBS": {
                    "gIBSUF": {"vIBSUF_cents": v_uf},
                    "gIBSMun": {"vIBSMun_cents": v_mun},
                    "vIBS_cents": v_uf + v_mun,
                },
                "gCBS": {"vCBS_cents": v_cbs},
            }
        else:
            documento["total"]["IBSCBSTot"].update(
                vIBSUF_cents=v_uf, vIBSMun_cents=v_mun, vIBS_cents=v_uf + v_mun, vCBS_cents=v_cbs
            )
    return {"dhEmi": quando, "emitente": comum.emitente(), "documento": documento}


def _valores(grupo: dict[str, Any], base: int, quando: str) -> dict[str, Any]:
    if quando < "2027":
        return grupo
    grupo = copy.deepcopy(grupo)
    ibs = (base * Decimal("0.0005")).quantize(Decimal("0.01"), ROUND_HALF_EVEN)
    grupo["valores"] = {
        "base": f"{base}.00",
        "ibs_uf": {"aliquota": "0.05", "valor": str(ibs)},
        "ibs_mun": {"aliquota": "0.05", "valor": str(ibs)},
        "valor_ibs": str(2 * ibs),
        "cbs": {"aliquota": "10.40", "valor": f"{base * Decimal('0.104'):.2f}"},
    }
    return grupo


def _pedido_de_transporte(modelo: str, quando: str) -> dict[str, Any]:
    corpo = transportes.pedido(modelo, data_emissao=quando)
    por_fora = datetime.fromisoformat(quando) >= datetime.fromisoformat(INCIDENCIA)
    if modelo == "cte":
        corpo["ibscbs"] = _valores(cte_comum.ibscbs_2026(), 100, quando)
        corpo["valor_total_dfe"] = "110.50" if por_fora else "100.00"
    elif modelo == "cteos":
        corpo["ibscbs"] = _valores(ibscbs_os(), 1000, quando)
        corpo["valor_total_dfe"] = "1105.00" if por_fora else "1000.00"
        corpo["modal"]["fretamento"]["dh_viagem"] = "2027-03-02T08:00:00-03:00"
    else:
        for entrega in corpo["entregas"]:
            entrega["ibscbs"] = _valores(ctesimp_comum.ibscbs_item(), 50, quando)
        corpo["valor_total_dfe"] = "110.48" if por_fora else "100.00"
    return corpo


def _pedido(modelo: str, quando: str) -> dict[str, Any]:
    if modelo in TRANSPORTES:
        return _pedido_de_transporte(modelo, quando)
    return _pedido_em_tags(modelo, quando)


# --------------------------------------------------------------------------------------------------- rotas


async def _preparar(
    modelo: str, cliente, sessao_db, transporte_falso, tenant_pronto
) -> dict[str, str]:
    """Autorizador falso do modelo; devolve o cabeçalho do tenant emitente."""
    if modelo in TRANSPORTES:
        await transportes.preparar(sessao_db, transporte_falso)
        return tenant_pronto["cabecalho"]
    if modelo == "nf3e":
        sessao_db.add_all(nf3e_comum.endpoints())
        await sessao_db.commit()

        async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return nf3e_comum.ret_nf3e(nf3e_comum.chave_enviada(corpo))

        transporte_falso["impl"] = responder
        return tenant_pronto["cabecalho"]
    comum, criar, retorno = {
        "bpe": (bpe_comum, bpe_comum.tenant_bpe, bpe_comum.ret_bpe),
        "nfcom": (nfcom_comum, nfcom_comum.tenant_nfcom, nfcom_comum.ret_nfcom),
        "nfag": (nfag_comum, nfag_comum.tenant_nfag, nfag_comum.ret_nfag),
        "nfgas": (nfgas_comum, nfgas_comum.tenant_nfgas, nfgas_comum.ret_nfgas),
    }[modelo]
    tenant = await criar(cliente, sessao_db)
    await comum.cadastrar_endpoints(sessao_db)

    async def responder_em_tags(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return retorno(comum.chave_do_envio(corpo))

    transporte_falso["impl"] = responder_em_tags
    return tenant["cabecalho"]


#: O Simplificado é modelo 57, habilitado com o CT-e.
MODELO_DA_PRODUCAO = {"cte-simplificado": "cte"}


async def em_producao(sessao_db, transporte_falso, modelo: str) -> None:
    """Habilita a produção do modelo em todos os tenants do teste e troca o ambiente dos endereços e do autorizador falso."""
    for tenant in (await sessao_db.scalars(select(Tenant))).all():
        tenant.producao_modelos = [MODELO_DA_PRODUCAO.get(modelo, modelo)]
        tenant.api_key_escopos = ["leitura", "emissao", "producao"]
    await sessao_db.execute(update(WebserviceSefaz).values(ambiente="1"))
    await sessao_db.commit()
    homologacao = transporte_falso["impl"]

    async def responder(**chamada: Any) -> bytes:
        resposta = await homologacao(**chamada)
        return resposta.replace(b"<tpAmb>2<", b"<tpAmb>1<")

    transporte_falso["impl"] = responder


def _pedido_v1(modelo: str, quando: str) -> tuple[str, dict[str, Any]]:
    """Rota e corpo da v1."""
    corpo = _pedido(modelo, quando)
    if modelo in TRANSPORTES:
        for campo in ("referencia", "ambiente", "calculo"):
            corpo.pop(campo)
        chave = ROTAS[TRANSPORTES[modelo]].chave
        return f"/v1/transportes/{TRANSPORTES[modelo]}", corpo | {"numero": 1, "chave": chave}
    return f"/v1/{modelo}", corpo if modelo == "nf3e" else corpo | {"serie": 1}


def _total_por_fora(xml: bytes) -> bool:
    raiz = etree.fromstring(xml)
    total = Decimal(raiz.findtext(".//{*}vTotDFe"))
    documento = next(
        Decimal(valor)
        for tag in ("vNF", "vTPrest", "vBP")
        if (valor := raiz.findtext(f".//{{*}}{tag}")) is not None
    )
    return total > documento


#: Raiz do documento -> XSD do pacote oficial versionado.
XSD = {
    "CTe": "cte-4.00/cte_v4.00.xsd",
    "CTeOS": "cte-4.00/cteOS_v4.00.xsd",
    "CTeSimp": "cte-4.00/cteSimp_v4.00.xsd",
    "BPe": "bpe-1.00/bpe_v1.00.xsd",
    "BPeTA": "bpe-1.00/bpeTA_v1.00.xsd",
    "BPeTM": "bpe-1.00/bpeTM_v1.00.xsd",
    "NF3e": "nf3e-1.00/nf3e_v1.00.xsd",
    "NFCom": "nfcom-1.00/nfcom_v1.00.xsd",
    "NFAg": "nfag-1.00/nfag_v1.00.xsd",
    "NFGas": "nfgas-1.00/nfgas_v1.00.xsd",
}


def _no_xsd(xml: bytes) -> None:
    """O documento assinado (solto ou dentro do `proc`) valida no XSD do modelo."""
    raiz = etree.fromstring(xml)
    documento = next(e for e in raiz.iter("{*}*") if etree.QName(e).localname in XSD)
    assert erros_xsd(etree.tostring(documento), XSD[etree.QName(documento).localname]) == []


@pytest.mark.parametrize("quando", BORDAS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_v2_soma_so_desde_a_incidencia(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    referencia = uuid.uuid4().hex
    corpo = {
        **_pedido(modelo, quando),
        "referencia": referencia,
        "ambiente": "simulacao",
        "calculo": CALCULO,
    }
    emitida = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": referencia},
    )
    assert emitida.status_code == 201, emitida.text
    lida = await cliente.get(f"/v2/{modelo}/documentos/{referencia}", headers=cabecalho)
    assert emitida.json()["avisos"] == lida.json()["avisos"] == []
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/xml", headers=cabecalho)
    assert _total_por_fora(xml.content) is (quando in COM_IBS_E_CBS)
    _no_xsd(xml.content)


@pytest.mark.parametrize("quando", BORDAS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_v1_soma_so_desde_a_incidencia(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    base, corpo = _pedido_v1(modelo, quando)
    com_chave = {**cabecalho, "Idempotency-Key": uuid.uuid4().hex}
    emitida = await cliente.post(f"{base}/emitir", json=corpo, headers=com_chave)
    assert emitida.status_code == (201 if modelo == "nf3e" else 200), emitida.text
    repetida = await cliente.post(f"{base}/emitir", json=corpo, headers=com_chave)
    assert emitida.json()["avisos"] == repetida.json()["avisos"] == []
    if modelo not in ("cte", "cte-simplificado"):  # os dois não têm rota de situação na v1
        lida = await cliente.get(f"{base}/{emitida.json()['chave']}", headers=cabecalho)
        assert lida.status_code == 200, lida.text
        assert lida.json()["avisos"] == []
    if modelo == "nf3e":  # não tem rota que só gera: confere o XML gravado
        gravado = (await sessao_db.scalar(select(FiscalDocument.xml_autorizado))).encode()
        assert _total_por_fora(gravado) is (quando in COM_IBS_E_CBS)
        _no_xsd(gravado)
    else:
        corpo.pop("chave", None)
        corpo.pop("numero", None)
        outra_chave = {**cabecalho, "Idempotency-Key": uuid.uuid4().hex}
        gerada = await cliente.post(base, json=corpo, headers=outra_chave)
        assert gerada.status_code == 200, gerada.text
        assert "X-Aviso" not in gerada.headers
        assert _total_por_fora(gerada.content) is (quando in COM_IBS_E_CBS)
        _no_xsd(gerada.content)
        if modelo in TRANSPORTES:  # a repetição devolve o XML gravado
            repetida = await cliente.post(base, json=corpo, headers=outra_chave)
            assert repetida.content == gerada.content


@pytest.mark.parametrize("variante", ["bpe-ta", "bpe-tm"])
@pytest.mark.parametrize("quando", BORDAS)
async def test_variantes_do_bpe(
    cliente, sessao_db, transporte_falso, variante: str, quando: str
) -> None:
    """O TA monta o `vTotDFe` sempre; o TM, só quando o pedido o traz (365: `total/vBP`, mais o `IBSCBSTot` desde 01/03)."""
    tenant = await bpe_comum.tenant_bpe(cliente, sessao_db)
    await bpe_variantes.cadastrar_endpoints_variantes(sessao_db)
    corpo = {**bpe_variantes.pedido(variante[-2:]), "dhEmi": quando}
    documento = corpo["documento"]
    por_fora = quando in COM_IBS_E_CBS
    if variante == "bpe-ta":
        embarque = datetime.fromisoformat(quando) + timedelta(hours=8)
        documento["infPassagem"] |= {
            "dhEmb": embarque.isoformat(),
            "dhValidade": (embarque + timedelta(days=365)).isoformat(),
        }
        documento["infViagem"][0]["dhViagem"] = embarque.isoformat()
        _recalcular(documento["imp"]["IBSCBS"]["gIBSCBS"], quando)
    else:
        grupo = {"vBC_cents": 15000, "gIBSUF": {}}
        v_uf, v_mun, v_cbs = _recalcular(grupo, quando)
        documento["detBPeTM"][0]["det"][0]["imp"]["IBSCBS"] = {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": grupo,
        }
        documento["total"]["IBSCBSTot"] = {
            "vBCIBSCBS_cents": 15000,
            "vIBSUF_cents": v_uf,
            "vIBSMun_cents": v_mun,
            "vIBS_cents": v_uf + v_mun,
            "vCBS_cents": v_cbs,
        }
        # R$ 150,00 mais R$ 0,16 de IBS (0,08 + 0,08) e R$ 15,60 de CBS.
        documento["total"]["vTotDFe_cents"] = 16576 if por_fora else 15000
    gerada = await cliente.post(f"/v1/{variante}", json=corpo, headers=tenant["cabecalho"])
    assert gerada.status_code == 200, gerada.text
    assert "X-Aviso" not in gerada.headers
    assert _total_por_fora(gerada.content) is por_fora
    _no_xsd(gerada.content)

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return _ret_da_variante(corpo)

    transporte_falso["impl"] = responder
    emitida = await cliente.post(
        f"/v1/{variante}/emitir",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": uuid.uuid4().hex},
    )
    assert emitida.status_code == 200, emitida.text
    assert emitida.json()["avisos"] == []


# ------------------------------------------------------------------------------------------------------ produção


@pytest.mark.parametrize("quando", BORDAS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_em_producao_a_data_e_a_mesma(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    """A p. 3 da NT 2027.001 iguala a produção à homologação: o total muda na mesma hora nos dois ambientes. Pela v1, porque
    o `/v2` ainda não transmite em produção (ONB-106)."""
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    await em_producao(sessao_db, transporte_falso, modelo)
    base, corpo = _pedido_v1(modelo, quando)
    emitida = await cliente.post(
        f"{base}/emitir",
        json={**corpo, "ambiente": "producao"},
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert emitida.status_code == (201 if modelo == "nf3e" else 200), emitida.text
    assert emitida.json()["avisos"] == []
    gravado = await sessao_db.scalar(select(FiscalDocument.xml_autorizado))
    assert etree.fromstring(gravado.encode()).findtext(".//{*}ide/{*}tpAmb") == "1"
    assert _total_por_fora(gravado.encode()) is (quando in COM_IBS_E_CBS)
    _no_xsd(gravado.encode())


# ------------------------------------------------------------------------------- NF-e, NFC-e e NFS-e nacional


def _nfe(vnf: str, vnftot: str, tributos: str, dh: str = VESPERA) -> str:
    return (
        f"<NFe><infNFe><ide><dhEmi>{dh}</dhEmi></ide><total><ICMSTot><vNF>{vnf}</vNF></ICMSTot>"
        f"<IBSCBSTot>{tributos}</IBSCBSTot><vNFTot>{vnftot}</vNFTot></total></infNFe></NFe>"
    )


@pytest.mark.parametrize(
    ("tributos", "avisa"),
    [
        ("<gIBS><vIBS>0.00</vIBS></gIBS><gCBS><vCBS>0.01</vCBS></gCBS>", True),
        ("<gIBS><vIBS>0.01</vIBS></gIBS><gCBS><vCBS>0.00</vCBS></gCBS>", True),
        ("<gMono><vIBSMono>0.00</vIBSMono><vCBSMono>3.00</vCBSMono></gMono>", True),
        ("<gMono><vIBSMonoReten>3.00</vIBSMonoReten></gMono>", True),
        # O retido antes já estava no preço: não entra no `vItem`.
        ("<gMono><vIBSMonoRet>3.00</vIBSMonoRet><vCBSMonoRet>3.00</vCBSMonoRet></gMono>", False),
        ("<gTribSN><vIBSSN>1.00</vIBSSN><vCBSSN>9.00</vCBSSN></gTribSN>", False),
        ("<gIBS><vIBS>0.00</vIBS></gIBS><gCBS><vCBS>0.00</vCBS></gCBS>", False),
        ("", False),
    ],
)
def test_nfe_avisa_quando_o_vnftot_soma_ibs_ou_cbs(tributos: str, avisa: bool) -> None:
    avisos = aviso_total_dfe.avisos_do_xml(_nfe("90.00", "105.50", tributos))
    assert [a.codigo for a in avisos] == [aviso_total_dfe.CODIGO_TOTAL] * avisa
    assert all("vNFTot soma" in a.mensagem and "vNF, R$ 90,00" in a.mensagem for a in avisos)


def test_nfe_sem_vnftot_nao_avisa() -> None:
    xml = _nfe("90.00", "105.50", "<vCBS>1.00</vCBS>").replace("<vNFTot>105.50</vNFTot>", "")
    assert aviso_total_dfe.avisos_do_xml(xml) == []


def test_nfse_avisa_pela_competencia_e_nao_pela_emissao() -> None:
    nota = (
        "<NFSe><infNFSe><valores><vLiq>100.00</vLiq></valores><IBSCBS><totCIBS><vTotNF>110.50</vTotNF>"
        "<gIBS><vIBSTot>{ibs}</vIBSTot></gIBS><gCBS><vCBS>{cbs}</vCBS></gCBS></totCIBS></IBSCBS>"
        "<DPS><infDPS><dhEmi>2027-04-01T10:00:00-03:00</dhEmi><dCompet>{dia}</dCompet></infDPS></DPS></infNFSe></NFSe>"
    )
    for ibs, cbs, dia, avisa in (
        ("0.10", "0.00", "2027-01-01", True),
        ("0.00", "10.40", "2027-02-28", True),
        ("0.00", "0.00", "2027-02-28", False),
        ("0.10", "10.40", "2027-03-01", False),
        ("0.10", "10.40", "2026-12-31", False),
    ):
        avisos = aviso_total_dfe.avisos_do_xml(nota.format(ibs=ibs, cbs=cbs, dia=dia))
        assert [a.codigo for a in avisos] == [aviso_total_dfe.CODIGO_TOTAL] * avisa, dia
    sem_data = nota.format(ibs="0.10", cbs="10.40", dia="2027-01-01").replace("dCompet", "outra")
    assert aviso_total_dfe.avisos_do_xml(sem_data) == []


@pytest.mark.parametrize(("total", "liquido"), [("<vNFTot>", "vNF"), ("<vTotNF>", "vLiq")])
def test_sem_o_valor_a_cobrar_no_xml_o_aviso_so_cita_o_campo(total: str, liquido: str) -> None:
    xml = f"<a>{total}9</a><dhEmi>{VESPERA}</dhEmi><dCompet>2027-02-28</dCompet><vCBS>1.00</vCBS>"
    [aviso] = aviso_total_dfe.avisos_do_xml(xml)
    assert liquido in aviso.mensagem and "R$" not in aviso.mensagem


# ------------------------------------------------------------------------------------------------- contingência

#: Modelos com emissão off-line pelo v2; o BP-e e a NF3e só a têm na v1.
OFFLINE_NO_V2 = ("nfcom", "nfag", "nfgas", *TRANSPORTES)


def _offline(modelo: str, quando: str) -> dict[str, Any]:
    """O pedido do modelo com `tpEmis` 2, entrada em contingência uma hora antes da emissão."""
    entrada = (datetime.fromisoformat(quando) - timedelta(hours=1)).isoformat()
    justificativa = "Sem conexao com o autorizador"
    corpo = _pedido(modelo, quando)
    if modelo in TRANSPORTES:
        return corpo | {
            "tipo_emissao": "2",
            "contingencia": {"dh_cont": entrada, "justificativa": justificativa},
        }
    return corpo | {"tpEmis": "2", "dhCont": entrada, "xJust": justificativa}


@pytest.mark.parametrize("quando", [VESPERA, INCIDENCIA])
@pytest.mark.parametrize("modelo", OFFLINE_NO_V2)
async def test_v2_em_contingencia_o_total_segue_a_data_da_emissao(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    """Off-line, consulta, reconsulta e regularização: o documento é o mesmo XML, com o total do dia da emissão."""
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    referencia = uuid.uuid4().hex
    corpo = {
        **_offline(modelo, quando),
        "referencia": referencia,
        "ambiente": "homologacao",
        "calculo": CALCULO,
    }
    rota = f"/v2/{modelo}/documentos"
    emitida = await cliente.post(
        rota, json=corpo, headers={**cabecalho, "Idempotency-Key": referencia}
    )
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["estado"] == "em_contingencia"
    for metodo, caminho, estado in (
        ("GET", "", "em_contingencia"),
        ("POST", "/reconsultar", "em_contingencia"),
        ("POST", "/regularizar", "autorizado"),
        ("GET", "", "autorizado"),
    ):
        lida = await cliente.request(metodo, f"{rota}/{referencia}{caminho}", headers=cabecalho)
        assert lida.status_code == 200, lida.text
        assert lida.json()["estado"] == estado
        assert lida.json()["avisos"] == []
    xml = await cliente.get(f"{rota}/{referencia}/xml", headers=cabecalho)
    assert _total_por_fora(xml.content) is (quando == INCIDENCIA)


@pytest.mark.parametrize("quando", [VESPERA, INCIDENCIA])
@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_v1_em_contingencia_do_transporte_confere_o_total_da_data(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    corpo = _offline(modelo, quando)
    for campo in ("referencia", "ambiente", "calculo"):
        corpo.pop(campo)
    corpo |= {
        "numero": 1,
        "chave": montar_chave(
            c_uf="52",
            aamm=f"{datetime.fromisoformat(quando):%y%m}",
            cnpj=cte_comum.CNPJ,
            modelo=transportes.CODIGO[modelo],
            serie="1",
            numero="1",
            tp_emis="2",
            c_nf="12345678",
        ),
    }
    # O total da outra data é a rejeição 365, já na entrada em contingência.
    outra = {VESPERA: INCIDENCIA, INCIDENCIA: VESPERA}[quando]
    trocado = {**corpo, "valor_total_dfe": _pedido(modelo, outra)["valor_total_dfe"]}
    recusada = await cliente.post(
        f"/v1/transportes/{TRANSPORTES[modelo]}/emitir",
        json=trocado,
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert recusada.status_code == 422 and "rejeição 365" in recusada.text, recusada.text
    emitida = await cliente.post(
        f"/v1/transportes/{TRANSPORTES[modelo]}/emitir",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert emitida.status_code == 200, emitida.text
    assert emitida.json()["contingencia"] is not None and emitida.json()["autorizado"] is False
    assert emitida.json()["avisos"] == []


# ----------------------------------------------------------------------------------------------- sem tributo


def _sem_tributo(modelo: str) -> dict[str, Any]:
    """O pedido de 01/03/2027 com CST 410 (imunidade e não incidência): há grupo IBSCBS, mas nada a somar."""
    corpo = _pedido(modelo, INCIDENCIA)
    if modelo in TRANSPORTES:
        grupo = {"cst": "410", "c_class_trib": "410001"}
        if modelo == "cte-simplificado":
            for entrega in corpo["entregas"]:
                entrega["ibscbs"] = grupo
        else:
            corpo["ibscbs"] = grupo
        corpo["valor_total_dfe"] = corpo["valor_total"]
        return corpo
    grupo = {"CST": "410", "cClassTrib": "410999"}
    if modelo == "nf3e":
        corpo["itens"][0]["IBSCBS"] = grupo
        return corpo
    documento = corpo["documento"]
    if modelo == "bpe":
        documento["imp"] |= {"IBSCBS": grupo, "vTotDFe_cents": 8500}  # sem valor ele é opcional
        return corpo
    documento["det"][0]["imposto"]["IBSCBS"] = grupo
    totais = documento["total"].pop("IBSCBSTot")
    if modelo != "nfcom":
        documento["total"]["IBSCBSTot"] = dict.fromkeys(totais, 0)
    return corpo


@pytest.mark.parametrize("modelo", MODELOS)
async def test_cst_sem_tributo_nao_soma_nada(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str
) -> None:
    """Desde a incidência, com o grupo e sem valor de IBS e CBS, o total é o do documento."""
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    referencia = uuid.uuid4().hex
    corpo = {
        **_sem_tributo(modelo),
        "referencia": referencia,
        "ambiente": "simulacao",
        "calculo": CALCULO,
    }
    emitida = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": referencia},
    )
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["avisos"] == []
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/xml", headers=cabecalho)
    assert b"<IBSCBS>" in xml.content and not _total_por_fora(xml.content)


async def test_o_excesso_de_bagagem_do_v2_nao_leva_ibs_nem_cbs(
    cliente, sessao_db, transporte_falso, tenant_pronto
) -> None:
    """Por que o evento do v2 não tem `avisos`: `dados` só leva texto, e o grupo `IBSCBS` não cabe nele."""
    cabecalho = await _preparar("bpe", cliente, sessao_db, transporte_falso, tenant_pronto)
    recusado = await cliente.post(
        f"/v2/bpe/documentos/{uuid.uuid4().hex}/eventos",
        json={"tipo": "excesso_bagagem", "idempotencia": "bagagem-0001", "dados": _dados()},
        headers=cabecalho,
    )
    assert recusado.status_code == 422, recusado.text
    assert "IBSCBS" in recusado.text


@pytest.mark.parametrize("xml", [None, "", "<x><vTotDFe>1.00</vTotDFe></x>"])
def test_sem_documento_ou_sem_data_nao_ha_aviso(xml: str | None) -> None:
    assert aviso_total_dfe.avisos_do_xml(xml) == []
    assert aviso_total_dfe.cabecalho_do_xml(xml) == {}


def test_o_cabecalho_esta_no_openapi_das_rotas_que_o_emitem() -> None:
    caminhos = criar_app().openapi()["paths"]
    com_cabecalho = {
        rota
        for rota, metodos in caminhos.items()
        for operacao in metodos.values()
        if "X-Aviso" in operacao["responses"].get("200", {}).get("headers", {})
    }
    assert com_cabecalho == {
        *(f"/v1/{m}" for m in ("bpe", "bpe-ta", "bpe-tm", "nfcom", "nfag", "nfgas")),
        *(f"/v1/transportes/{rota}" for rota in TRANSPORTES.values()),
    }


def test_o_cliente_typescript_tem_o_campo_em_toda_resposta_que_o_ganhou() -> None:
    fonte = Path("clients/typescript/src/index.ts").read_text(encoding="utf-8")
    for tipo, campo in {
        "DocumentoV2": "avisos: AvisoDeDocumento[];",
        "BPeOut": "avisos?: AvisoDeDocumento[];",
        "EventoBPeOut": "avisos?: AvisoDeDocumento[];",
        "NFComOut": "avisos?: AvisoDeDocumento[];",
        "DocumentoTransporte": "avisos?: AvisoDeDocumento[];",
        "CteOsGravado": "avisos?: AvisoDeDocumento[];",
        "Nf3e": "avisos?: AvisoDeDocumento[];",
        "CalculoPorRegime": "avisos: string[];",
    }.items():
        corpo = fonte.split(f"export interface {tipo} {{\n", 1)[1].split("\n}\n", 1)[0]
        assert f"  {campo}" in corpo.splitlines(), tipo


@pytest.mark.parametrize(
    ("quando", "por_fora"),
    [(quando, quando in COM_IBS_E_CBS) for quando in BORDAS],
)
def test_excesso_de_bagagem_do_bpe_soma_pela_data_do_evento(quando: str, por_fora: bool) -> None:
    """NT BP-e 2027.001 §6, p. 7: "Para excesso de bagagem: vTotDFe = vTotBag" até 01/03/2027. O evento 110117 é da v1 e vale
    o `dhEvento`; R$ 50,00 de bagagem com R$ 0,50 de IBS e CBS."""
    momento = datetime.fromisoformat(quando)
    certo, errado = (5050, 5000) if por_fora else (5000, 5050)
    evento.conferir_bagagem(_dados(vTotDFe_cents=certo), momento)
    xml = _montar(_dados(vTotDFe_cents=certo), momento=momento)
    assert f"<vTotDFe>{certo / 100:.2f}</vTotDFe>".encode() in xml
    gravado = NfeEvento(tipo_evento="110117", sequencia=1, xml_evento=xml.decode())
    assert evento_saida("4" * 44, gravado, aceito=True, duplicado=False).avisos == []
    with pytest.raises(ErroBPe, match=f"deveria ser {certo}") as recusa:
        evento.conferir_bagagem(_dados(vTotDFe_cents=errado), momento)
    assert "NT BP-e 2027.001 v1.00 §6, p. 7 (rejeição 365)" in recusa.value.regra


def test_o_total_acompanha_a_data_da_incidencia(monkeypatch) -> None:
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 6, 1))
    vespera, dia = (
        datetime.fromisoformat(q)
        for q in ("2027-05-31T23:59:00-03:00", "2027-06-01T00:00:00-03:00")
    )
    evento.conferir_bagagem(_dados(vTotDFe_cents=5000), vespera)
    evento.conferir_bagagem(_dados(vTotDFe_cents=5050), dia)
