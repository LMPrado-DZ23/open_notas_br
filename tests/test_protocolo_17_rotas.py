"""Uma nota com protocolo de 17 posições por todas as operações da NF-e e da NFC-e, pelas rotas da `/v1` e do `/v2`.

NT 2025.002-RTC v1.62, §5.1 (p. 12): "o número do protocolo poderá conter 15 ou 17 posições, conforme o modelo de DF-e e a
UF". PostgreSQL real e autorizador falso. O limite por escrito no código está em `test_protocolo_17_inventario.py`.
"""

from __future__ import annotations

import io
import json
import re
from datetime import timedelta

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import FiscalDocument, NfeEvento, NfeEventoRTC, NfeInutilizacao
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.evento import SEM_110112_COM_17, cancelamento, cancelamento_substituicao
from app.nfe.validacao import ErroValidacaoNFe
from app.recebidos import leitura_nfe
from pypdf import PdfReader
from sqlalchemy import select, update

import tests.test_contrato_v2_cancelamento_substituicao as subst
import tests.test_nfe_eventos_rtc_rota as rtc
import tests.test_onb_102_vinculacao_evento as onb
import tests.test_recebidos_rotas as recebidos
from tests import contingencia_v2_comum as contingencia
from tests import exportacao_comum, recebidos_comum
from tests.contrato_v2_comum import envelhecer_envios
from tests.eventos_rtc_comum import endpoints_svrs
from tests.nfe_comum import retorno_evento
from tests.test_contrato_v2_operacoes import _inutilizar, _pedido_inut
from tests.test_nfce_cancelamento_v1 import _cancelar as _cancelar_nfce_v1
from tests.test_nfe_autorizada_com_alerta import _corpo as _nota
from tests.test_nfe_autorizada_com_alerta import autoriza, consulta_120, sefaz
from tests.test_nfe_autorizada_com_alerta_v1 import _emitir, _endpoint_do_recibo
from tests.test_nfe_eventos_rtc_rota import CHAVE
from tests.test_nfe_inutilizacao_rota import _corpo, _retorno
from tests.test_nfe_protocolo_com_espaco import recibo_do_lote
from tests.test_onb_102_vinculacao_evento import _circuitos_limpos
from tests.test_recebidos_rotas import _sincronizar

__all__ = ["_circuitos_limpos", "sefaz"]
# Fixtures de outros arquivos, com o nome delas.
svrs, transporte_rtc = onb.svrs, rtc.transporte_rtc
an, endpoints_an = recebidos.an, recebidos.endpoints_an

DA_NOTA = "35260000000000017"
DO_EVENTO = "35260000000000099"
JUST = {"justificativa": "cancelamento de teste da nota"}


def _com_17(xml: bytes, protocolo: str = DA_NOTA) -> bytes:
    novo = re.sub(rb"<nProt>[0-9]{15}</nProt>", f"<nProt>{protocolo}</nProt>".encode(), xml)
    assert novo != xml
    return novo


@pytest.fixture
async def nota_de_17(svrs, sessao_db, monkeypatch):
    """O autorizador falso dá 17 posições à nota, na autorização e na consulta, e a cada evento."""
    autoriza, prova = onb.resposta_homologacao, onb.prot_nfe
    monkeypatch.setattr(onb, "resposta_homologacao", lambda corpo: _com_17(autoriza(corpo)))
    monkeypatch.setattr(onb, "prot_nfe", lambda *a: _com_17(prova(*a).encode()).decode())
    monkeypatch.setattr(onb, "_protocolo", lambda tipo, sequencia: DO_EVENTO)
    sessao_db.add(
        WebserviceSefaz(
            modelo="65",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url="https://homologacao.sefaz.invalida/nfce/evento",
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()
    return svrs


async def _periodo_de(sessao_db, emissao) -> dict[str, str]:
    """O pedido de exportação em torno da emissão do único documento do teste, que é a do relógio."""
    momento = await sessao_db.scalar(select(emissao))
    return {
        "inicio": (momento - timedelta(days=1)).isoformat(),
        "fim": (momento + timedelta(days=1)).isoformat(),
    }


async def _cancelar_v1(cliente, cab: dict, modelo: str, chave: str):
    if modelo == "nfce":
        return await _cancelar_nfce_v1(cliente, cab, chave, JUST["justificativa"])
    return await cliente.post(f"/v1/nfe/{chave}/cancelar", json=JUST, headers=cab)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize("rota", ["v1", "v2"])
async def test_nota_de_17_e_consultada_impressa_corrigida_cancelada_e_exportada(
    cliente, tenant_pronto, nota_de_17, sessao_db, modelo, rota
) -> None:
    cab = tenant_pronto["cabecalho"]
    ref = await onb._emitir(cliente, tenant_pronto, nota_de_17, modelo)
    base = f"/v2/{modelo}/documentos/{ref}"
    chave = nota_de_17.chave
    nota = (await cliente.get(base, headers=cab)).json()
    assert (nota["estado"], nota["prova"]["nProt"]) == ("autorizado", DA_NOTA)
    situacao = await cliente.get(f"/v1/{modelo}/{chave}/situacao", params={"uf": "GO"}, headers=cab)
    assert situacao.json()["protocolo"] == DA_NOTA, situacao.text
    pdf = await cliente.get(f"{base}/pdf", headers=cab)
    texto = "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert DA_NOTA in re.sub(r"\s", "", texto)
    if modelo == "nfe":
        _, carta = await onb._pedir(
            cliente, tenant_pronto, ref, {"correcao": "correcao do texto"}, tipo="carta_correcao"
        )
        assert carta.json()["prova_evento"]["nProt"] == DO_EVENTO, carta.text

    if rota == "v1":
        resposta = await _cancelar_v1(cliente, cab, modelo, chave)
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["registrado"], resposta.json()["protocolo"]) == (True, DO_EVENTO)
    else:
        _, resposta = await onb._pedir(
            cliente, tenant_pronto, ref, JUST, modelo=modelo, tipo="cancelamento"
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "registrado"
        assert resposta.json()["prova_evento"]["nProt"] == DO_EVENTO
    assert onb._t(nota_de_17.envios[-1][1], "nProt") == DA_NOTA
    status = await sessao_db.scalar(select(FiscalDocument.codigo_status))
    assert status == "CANCELADA"

    periodo = await _periodo_de(sessao_db, FiscalDocument.emitido_em)
    pedida = await exportacao_comum.pedir(cliente, cab, documentos=[modelo], **periodo)
    assert pedida.status_code == 201, pedida.text
    await exportacao_comum.processar()
    arquivo, _, _ = await exportacao_comum.baixar(cliente, cab, pedida.json()["id"])
    exportado = b"".join(arquivo.read(nome) for nome in arquivo.namelist() if nome[-4:] == ".xml")
    assert f"<nProt>{DA_NOTA}</nProt>".encode() in exportado
    assert f"<nProt>{DO_EVENTO}</nProt>".encode() in exportado


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nota_de_17_sem_resposta_e_provada_pela_reconsulta(
    cliente, tenant_pronto, nota_de_17, sessao_db, monkeypatch, modelo
) -> None:
    ref = await onb._emitir(cliente, tenant_pronto, nota_de_17, modelo)
    xml = await sessao_db.scalar(select(FiscalDocument.xml_assinado))
    digest = re.search("<DigestValue>(.+?)</DigestValue>", xml).group(1)
    prova = onb.prot_nfe
    monkeypatch.setattr(onb, "prot_nfe", lambda chave, _: prova(chave, digest))
    await sessao_db.execute(
        update(FiscalDocument).values(protocolo=None, xml_autorizado=None, codigo_status=None)
    )
    await sessao_db.execute(update(DocumentoV2).values(estado="situacao_incerta"))
    await sessao_db.commit()
    await envelhecer_envios(sessao_db)
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["prova"]["nProt"] == DA_NOTA, resposta.text
    assert resposta.json()["estado"] == "autorizado"


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize("caminho", ["envio", "consulta"])
async def test_nota_com_alerta_e_protocolo_de_17_e_provada_no_v2(
    cliente, tenant_pronto, sefaz, modelo, caminho
) -> None:
    corpo = _nota(modelo)
    if caminho == "envio":
        sefaz.envio = autoriza(nprot=DA_NOTA)
    else:
        sefaz.envio = sefaz.recebe_e_cai
    emitida = await contingencia.emitir(cliente, tenant_pronto, modelo, corpo)
    if caminho == "consulta":
        assert emitida.status_code == 504, emitida.text
        consulta_120(sefaz, nprot=DA_NOTA)
        await contingencia.rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/reconsultar")
    lida = (await contingencia.rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    assert (lida["estado"], lida["prova"]["nProt"]) == ("autorizado", DA_NOTA)
    assert lida["prova"]["cStat"] == "120"


async def test_recibo_do_lote_com_protocolo_de_17_prova_a_nota(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    await _endpoint_do_recibo(sessao_db)
    transporte_falso["impl"] = recibo_do_lote(sefaz, lambda prot: _com_17(prot.encode()).decode())
    await _emitir(cliente, tenant_pronto, "nfe")
    recibo = await cliente.post(
        "/v1/nfe/recibos/123456789012345?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert recibo.json()["documentos_atualizados"] == 1, recibo.text
    assert await sessao_db.scalar(select(FiscalDocument.protocolo)) == DA_NOTA


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_protocolo_fora_do_leiaute_e_422_nas_duas_rotas_sem_envio(
    cliente, tenant_pronto, nota_de_17, sessao_db, modelo
) -> None:
    """Protocolo antigo ou corrompido no banco: recusa clara, nunca exceção crua."""
    ref = await onb._emitir(cliente, tenant_pronto, nota_de_17, modelo)
    await sessao_db.execute(update(FiscalDocument).values(protocolo="1" * 16))
    await sessao_db.commit()
    v1 = await _cancelar_v1(cliente, tenant_pronto["cabecalho"], modelo, nota_de_17.chave)
    _, v2 = await onb._pedir(cliente, tenant_pronto, ref, JUST, modelo=modelo, tipo="cancelamento")
    for resposta in (v1, v2):
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "15 ou 17 posições" in resposta.json()["detail"]
        assert resposta.json()["detalhes"][0]["regra"] == "leiaute do evento"
    assert nota_de_17.envios == []
    assert (await sessao_db.scalars(select(NfeEvento))).all() == []


def _evento(posicoes: int, montar=cancelamento, **extra: str):
    return montar(
        chave=CHAVE,
        cnpj="11222333000181",
        protocolo="1" * posicoes,
        justificativa=JUST["justificativa"],
        tp_amb="2",
        **extra,
    )


@pytest.mark.parametrize("posicoes", [0, 1, 14, 15, 16, 17, 18])
def test_posicoes_do_protocolo_no_cancelamento(posicoes) -> None:
    if posicoes in {15, 17}:
        assert _evento(posicoes).detalhe["nProt"] == "1" * posicoes
    else:
        with pytest.raises(ErroValidacaoNFe, match="15 ou 17"):
            _evento(posicoes)


def test_cancelamento_por_substituicao_so_leva_15() -> None:
    extra = {"montar": cancelamento_substituicao, "chave_substituta": CHAVE}
    assert _evento(15, **extra).detalhe["nProt"] == "1" * 15
    with pytest.raises(ErroValidacaoNFe) as recusa:
        _evento(17, **extra)
    assert str(recusa.value) == SEM_110112_COM_17


# ------------------------------------------------------------------ cancelamento por substituição


@pytest.fixture
async def par(cliente, tenant_pronto, sessao_db, svrs, transporte_falso):
    """A NFC-e autorizada e a substituta. Devolve o duble e o que as rotas pedem."""
    await sessao_db.execute(
        update(WebserviceSefaz)
        .where(WebserviceSefaz.uf == "RS", WebserviceSefaz.modelo == "65")
        .values(uf="GO", url=subst.URL_EVENTO_65, autorizador=None)
    )
    await sessao_db.commit()
    sefaz = subst.Sefaz()
    transporte_falso["impl"] = sefaz
    ref, chave = await subst._emitida(cliente, tenant_pronto)
    return sefaz, ref, chave, await subst._gravar_substituta(sessao_db, chave)


async def _substituir(cliente, tenant, rota: str, ref: str, chave: str, substituta: str):
    if rota == "v2":
        return await subst._pedir(cliente, tenant, ref, subst._pedido(substituta))
    return await cliente.post(
        f"/v1/nfce/{chave}/cancelamento-substituicao",
        json={**JUST, "chave_substituta": substituta},
        headers=tenant["cabecalho"],
    )


@pytest.mark.parametrize("rota", ["v1", "v2"])
async def test_nfce_de_17_nao_cancela_por_substituicao_e_a_recusa_diz_o_caminho(
    cliente, tenant_pronto, sessao_db, par, rota
) -> None:
    """O `TProt` do pacote do 110112 tem 15 posições (NT 2018.004, P23): 422 com a fonte e a saída, e nada é enviado."""
    sefaz, ref, chave, substituta = par
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.chave == chave).values(protocolo=DA_NOTA)
    )
    await sessao_db.commit()
    resposta = await _substituir(cliente, tenant_pronto, rota, ref, chave, substituta)
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert (corpo["codigo"], corpo["detail"]) == ("REGRA_LEIAUTE", SEM_110112_COM_17)
    assert corpo["detalhes"][0]["regra"] == "NT 2018.004 P23 (nProt)"
    assert "110111" in SEM_110112_COM_17 and "NT 2018.004, P23" in SEM_110112_COM_17
    assert sefaz.eventos == [] and (await sessao_db.scalars(select(NfeEvento))).all() == []


@pytest.mark.parametrize("rota", ["v1", "v2"])
async def test_110112_registrado_com_protocolo_de_17_cancela_a_nota(
    cliente, tenant_pronto, sessao_db, par, transporte_falso, rota
) -> None:
    """A nota tem 15 e o evento volta com 17 (NT 2025.002 v1.62, §5.5, R51): a prova vale e a nota fica cancelada."""
    _, ref, chave, substituta = par

    async def registra(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return retorno_evento(chave=chave, tipo="110112", protocolo=DO_EVENTO)

    transporte_falso["impl"] = registra
    resposta = await _substituir(cliente, tenant_pronto, rota, ref, chave, substituta)
    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert corpo["protocolo" if rota == "v1" else "prova_evento"] == (
        DO_EVENTO if rota == "v1" else {**corpo["prova_evento"], "nProt": DO_EVENTO}
    )
    status = await sessao_db.scalar(
        select(FiscalDocument.codigo_status).where(FiscalDocument.chave == chave)
    )
    assert status == "CANCELADA"


# ------------------------------------------------------------------ inutilização


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize(
    ("protocolo", "estado"),
    [
        ("1" * 14, "situacao_incerta"),
        ("152260000000123", "homologada"),
        ("1" * 16, "situacao_incerta"),
        (DA_NOTA, "homologada"),
    ],
)
async def test_inutilizacao_homologada_com_15_ou_17(
    cliente, tenant_pronto, svrs, sessao_db, transporte_falso, modelo, protocolo, estado
) -> None:
    await sessao_db.execute(
        update(WebserviceSefaz)
        .where(
            WebserviceSefaz.modelo == "65", WebserviceSefaz.servico == ServicoSefaz.NFE_AUTORIZACAO
        )
        .values(servico=ServicoSefaz.NFE_INUTILIZACAO)
    )
    await sessao_db.commit()
    enviados = []

    async def homologa(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return _retorno(protocolo=protocolo, modelo="55" if modelo == "nfe" else "65")

    transporte_falso["impl"] = homologa
    corpo = _pedido_inut(ambiente="homologacao", serie=1)
    primeira = await _inutilizar(cliente, tenant_pronto, corpo, modelo)
    assert primeira.status_code == 201, primeira.text
    repetida = await _inutilizar(cliente, tenant_pronto, corpo, modelo)
    for resposta in (primeira, repetida):
        assert (resposta.json()["estado"], resposta.json()["prova"]["nProt"]) == (estado, protocolo)
    assert await sessao_db.scalar(select(NfeInutilizacao.protocolo)) == protocolo
    if estado == "homologada":
        assert len(enviados) == 1


async def test_inutilizacao_da_v1_com_17(cliente, tenant_pronto, transporte_falso) -> None:
    transporte_falso["resposta"] = _retorno(protocolo=DA_NOTA)
    resposta = await cliente.post(
        "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
    )
    assert (resposta.json()["homologada"], resposta.json()["protocolo"]) == (True, DA_NOTA)


# ------------------------------------------------------------------ eventos da reforma e recebidos


async def test_evento_da_reforma_com_17(cliente, tenant_pronto, transporte_rtc, sessao_db) -> None:
    await endpoints_svrs(sessao_db, ("2",))
    transporte_rtc["resposta"] = _com_17(rtc.retorno_evento())
    resposta = await cliente.post(
        f"/v1/nfe/{CHAVE}/eventos-rtc",
        json={"tipo": "112110", "ind_quitacao": "1"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.json()["protocolo"] == DA_NOTA, resposta.text
    assert await sessao_db.scalar(select(NfeEventoRTC.protocolo)) == DA_NOTA


async def test_recebido_com_17_na_nota_e_no_evento(
    cliente, tenant_pronto, sessao_db, endpoints_an, an
) -> None:
    """`nfeProc` e `procEventoNFe` seguem o leiaute 4.00, com 17. A nota recebida é lida, listada e exportada."""
    cab = tenant_pronto["cabecalho"]
    chave, proc = recebidos_comum.nota_completa()
    nota = _com_17(proc)
    evento = _com_17(recebidos_comum.proc_evento(chave), DO_EVENTO)
    recebidos_comum.conferir(nota, "nfe-4.00", "procNFe_v4.00.xsd")
    recebidos_comum.conferir(evento, "nfe-evento-1.00", "procEventoNFe_v1.00.xsd")
    an.distribuicao.append(
        recebidos_comum.ret_dist("138", ult=2, maximo=2, docs=((1, nota), (2, evento)))
    )
    corpo = (await _sincronizar(cliente, cab)).json()
    assert (corpo["nsus_gravados"], corpo["lacunas"]) == (2, [])
    detalhe = (await cliente.get(f"/v2/recebidos/{chave}", headers=cab)).json()
    assert detalhe["protocolo"] == DA_NOTA
    assert DO_EVENTO in json.dumps(detalhe["eventos"])
    pdf = await cliente.get(f"/v2/recebidos/{chave}/pdf", headers=cab)
    assert pdf.status_code == 200, pdf.text

    periodo = await _periodo_de(sessao_db, DocumentoRecebido.emissao)
    pedida = await exportacao_comum.pedir(
        cliente, cab, documentos=["nfe"], direcoes=["recebidos"], **periodo
    )
    await exportacao_comum.processar()
    arquivo, _, _ = await exportacao_comum.baixar(cliente, cab, pedida.json()["id"])
    xmls = b"".join(arquivo.read(nome) for nome in arquivo.namelist() if nome[-4:] == ".xml")
    assert f"<nProt>{DA_NOTA}</nProt>".encode() in xmls


@pytest.mark.parametrize("resumo", [recebidos_comum.res_nfe, recebidos_comum.res_evento])
def test_resumo_da_distribuicao_so_leva_15(resumo) -> None:
    """`TProt` de `tiposDistDFe_v1.01.xsd`: 15. Fora dele o resumo é recusado, e o NSU vira lacuna, nunca nota errada."""
    xml = resumo(recebidos_comum.chave(1))
    assert len(leitura_nfe.ler(xml).protocolo) == 15
    with pytest.raises(leitura_nfe.DocumentoRecebidoInvalido, match="nProt"):
        leitura_nfe.ler(_com_17(xml))
