"""`cStat` 120, "Autorizado o uso da NF-e, com alerta" (NT 2026.002 v1.11, §2, pp. 4 a 6), nas rotas da `/v1`: emissão,
recibo, situação, reconciliação, contingência, cancelamento por substituição, documentos recebidos e exportação.
"""

from __future__ import annotations

import re
import uuid

import pytest
from app.contrato_v2.serie import STATUS_EM_ABERTO
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.exportacao import processamento
from app.nfe import cancelamento_substituicao as substituicao
from app.recebidos import leitura_nfe
from sqlalchemy import select, update

from tests.contingencia_v2_comum import chave_de, recusa
from tests.contrato_v2_comum import situacao
from tests.recebidos_comum import nota_completa
from tests.test_contingencia_nfce import _offline, _pedido
from tests.test_contingencia_nfe import CONTINGENCIA
from tests.test_nfce_consulta_recibo import RECIBO as RECIBO_NFCE
from tests.test_nfce_substituicao_regras import AGORA, SUBSTITUTA, _doc, _par, _proc
from tests.test_nfe_autorizada_com_alerta import (
    ALERTA_172,
    CINCO,
    DIVERGENTES,
    NS,
    _digest,
    _envelope,
    _grupos,
    autoriza,
    consulta_120,
    divergente,
    protocolo_120,
    sefaz,
)
from tests.test_nfe_emissao_servico import PEDIDO

__all__ = ["sefaz"]

UM = (("172", ALERTA_172),)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _emitir(cliente, tenant, modelo: str, chave: str | None = None, **extra):
    corpo = _pedido(**extra) if modelo == "nfce" else {**PEDIDO, **extra}
    return await cliente.post(
        f"/v1/{modelo}/emitir",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": chave or uuid.uuid4().hex},
    )


async def _fatura(sessao_db) -> StatusFatura:
    return await sessao_db.scalar(select(Invoice.status))


async def _reconciliar(cliente, tenant, modelo: str, chave: str):
    return await cliente.post(
        f"/v1/{modelo}/{chave}/reconciliar", params={"uf": "GO"}, headers=tenant["cabecalho"]
    )


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_autoriza_guarda_os_alertas_no_xml_e_repete(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    sefaz.envio = autoriza(CINCO)
    resposta = await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0001")
    dados = resposta.json()
    assert (resposta.status_code, dados["autorizada"], dados["cstat"]) == (201, True, "120")
    assert _grupos(CINCO) in dados["xml_autorizado"]
    assert await _fatura(sessao_db) is StatusFatura.AUTORIZADA
    repetida = (await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0001")).json()
    assert (repetida["ja_existia"], repetida["autorizada"], repetida["cstat"]) == (
        True,
        True,
        "120",
    )
    assert repetida["xml_autorizado"] == dados["xml_autorizado"]
    assert sefaz.quantas("envio") == 1


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_sem_a_prova_nao_rejeita_nem_repete_o_envio(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return autoriza(nprot="")(corpo)

    sefaz.envio = recebe
    dados = (await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0002")).json()
    assert (dados["autorizada"], dados["protocolo"]) == (False, None)
    assert await _fatura(sessao_db) is StatusFatura.PROCESSANDO
    repetida = await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0002")
    assert repetida.json()["codigo"] == "AUTORIZADOR_INACESSIVEL", repetida.text
    assert sefaz.quantas("envio") == 1

    consulta_120(sefaz, UM)
    lida = await cliente.get(
        f"/v1/{modelo}/{dados['chave']}/situacao",
        params={"uf": "GO"},
        headers=tenant_pronto["cabecalho"],
    )
    assert (lida.status_code, lida.json()["cstat"]) == (200, "120"), lida.text
    certa = (await _reconciliar(cliente, tenant_pronto, modelo, dados["chave"])).json()
    assert (certa["autorizada"], certa["cstat"]) == (True, "120")
    sessao_db.expire_all()
    assert await _fatura(sessao_db) is StatusFatura.AUTORIZADA


@pytest.mark.parametrize(("caso", "cstat"), DIVERGENTES)
@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_protocolo_que_nao_e_o_da_nota_enviada_fica_incerto(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, caso, cstat
) -> None:
    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return divergente(caso, cstat)(corpo)

    sefaz.envio = recebe
    dados = (await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0005")).json()
    assert (dados["autorizada"], dados["protocolo"], dados["xml_autorizado"]) == (False, None, None)
    assert await _fatura(sessao_db) is StatusFatura.PROCESSANDO
    repetida = await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0005")
    assert repetida.json()["pode_ter_sido_processada"] is True, repetida.text
    assert sefaz.quantas("envio") == 1
    consulta_120(sefaz)
    certa = (await _reconciliar(cliente, tenant_pronto, modelo, dados["chave"])).json()
    assert (certa["autorizada"], certa["cstat"]) == (True, "120")


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_protocolo_sem_digval_continua_autorizando(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """`digVal` é opcional no `infProt` (`leiauteNFe_v4.00.xsd`): a falta dele não é divergência."""
    sefaz.envio = lambda corpo: re.sub(rb"<digVal>[^<]+</digVal>", b"", autoriza()(corpo))
    dados = (await _emitir(cliente, tenant_pronto, modelo)).json()
    assert (dados["autorizada"], dados["cstat"]) == (True, "120")


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_chave_autorizada_para_outro_xml_nao_tem_a_quem_voltar(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    """Nota só da `/v1` não tem cadeia de `substitui_referencia`: nada é autorizado, e a nota continua sem desfecho."""
    sefaz.envio = autoriza(nprot="")
    chave = (await _emitir(cliente, tenant_pronto, modelo)).json()["chave"]
    sefaz.consulta = lambda corpo: situacao(chave, protocolo=protocolo_120(chave, "A" * 27 + "="))
    resposta = await _reconciliar(cliente, tenant_pronto, modelo, chave)
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO"), (
        resposta.text
    )
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert (documento.protocolo, documento.xml_autorizado) == (None, None)
    assert await _fatura(sessao_db) is StatusFatura.PROCESSANDO


async def test_v1_na_svc_sem_a_prova_a_linha_espera_a_consulta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = autoriza(nprot="")
    dados = await _emitir(
        cliente, tenant_pronto, "nfe", tipo_emissao="7", contingencia=CONTINGENCIA
    )
    assert (dados.status_code, dados.json()["autorizada"]) == (201, False), dados.text
    assert await sessao_db.scalar(select(DocumentoContingencia.status)) == "sem_confirmacao"


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_rejeitada_com_120_pela_versao_anterior_se_conserta_na_reconciliacao(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return recusa("999")(corpo)

    sefaz.envio = recebe
    chave = (await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0003")).json()["chave"]
    # O que a versão anterior gravava com o 120: documento sem prova e fatura rejeitada.
    await sessao_db.execute(update(FiscalDocument).values(codigo_status="120"))
    await sessao_db.execute(update(Invoice).values(status=StatusFatura.REJEITADA))
    await sessao_db.commit()
    envios = sefaz.quantas("envio")
    repetida = await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0003")
    assert repetida.json()["pode_ter_sido_processada"] is True, repetida.text
    # A reconciliação sem veredito não decide; com a prova, conserta documento e fatura.
    sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="656")
    assert (await _reconciliar(cliente, tenant_pronto, modelo, chave)).json()["autorizada"] is False
    consulta_120(sefaz, UM)
    certa = (await _reconciliar(cliente, tenant_pronto, modelo, chave)).json()
    assert (certa["autorizada"], certa["cstat"]) == (True, "120")
    depois = (await _emitir(cliente, tenant_pronto, modelo, "alerta-v1-0003")).json()
    assert (depois["ja_existia"], depois["autorizada"], depois["chave"]) == (True, True, chave)
    sessao_db.expire_all()
    assert await _fatura(sessao_db) is StatusFatura.AUTORIZADA
    assert sefaz.quantas("envio") == envios


@pytest.mark.parametrize("rota", ["transmitir", "regularizar"])
async def test_v1_offline_rejeitada_com_120_volta_a_consulta_antes_de_qualquer_envio(
    cliente, tenant_pronto, sefaz, sessao_db, rota
) -> None:
    emitida = await cliente.post(
        "/v1/nfce/emitir",
        json=_offline(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "alerta-v1-0004"},
    )
    chave = emitida.json()["chave"]

    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return recusa("999")(corpo)

    sefaz.envio = recebe
    await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"])
    await sessao_db.execute(update(DocumentoContingencia).values(ultimo_cstat="120"))
    await sessao_db.execute(update(FiscalDocument).values(codigo_status="120"))
    await sessao_db.commit()
    lida = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert lida.json()["status"] == "sem_confirmacao"

    consulta_120(sefaz, UM)
    envios = sefaz.quantas("envio")
    if rota == "transmitir":
        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.json()["autorizado"] is True, resposta.text
    else:
        antes = await cliente.get(
            f"/v1/nfce/{chave}/regularizacao", headers=tenant_pronto["cabecalho"]
        )
        assert antes.json()["status"] == "processing"
        resposta = await cliente.post(
            f"/v1/nfce/{chave}/regularizacao",
            params={"uf": "GO"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.json()["autorizada"] is True, resposta.text
    assert sefaz.quantas("envio") == envios


async def test_v1_recibo_da_nfce_com_120_e_autorizacao(cliente, tenant_pronto, sefaz) -> None:
    def assincrono(_corpo: bytes) -> bytes:
        return _envelope(
            f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cStat>105</cStat>'
            f"<xMotivo>Lote em processamento</xMotivo><nRec>{RECIBO_NFCE}</nRec></retEnviNFe>"
        )

    sefaz.envio = assincrono
    chave = (await _emitir(cliente, tenant_pronto, "nfce", sincrono=False)).json()["chave"]
    await cliente.post(
        f"/v1/nfce/{chave}/recibo", json={"recibo": RECIBO_NFCE}, headers=tenant_pronto["cabecalho"]
    )
    simulada = await cliente.post(
        f"/v1/nfce/{chave}/recibo/simular",
        json={"cstat": "120", "motivo": "Autorizado, com alerta"},
        headers=tenant_pronto["cabecalho"],
    )
    assert simulada.json()["status"] == "simulated_authorized", simulada.text


async def test_v1_recibo_do_lote_da_nfe_com_120_autoriza_com_os_alertas(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    enviados: dict[str, bytes] = {}

    async def lote(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consReciNFe" not in corpo:
            enviados[chave_de(corpo)] = corpo
            return _envelope(
                f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cStat>105</cStat>'
                "<xMotivo>Lote em processamento</xMotivo><nRec>123456789012345</nRec></retEnviNFe>"
            )
        ((chave, enviado),) = enviados.items()
        return _envelope(
            f'<retConsReciNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            "<nRec>123456789012345</nRec><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
            "<cUF>52</cUF><dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>"
            f"{protocolo_120(chave, _digest(enviado), CINCO)}</retConsReciNFe>"
        )

    await _endpoint_do_recibo(sessao_db)
    transporte_falso["impl"] = lote
    emitida = await _emitir(cliente, tenant_pronto, "nfe")
    assert emitida.status_code == 201, emitida.text
    chave = emitida.json()["chave"]
    recibo = await cliente.post(
        "/v1/nfe/recibos/123456789012345?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert recibo.status_code == 200, recibo.text
    assert (recibo.json()["autorizadas"], recibo.json()["documentos_atualizados"]) == (1, 1)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento.protocolo and _grupos(CINCO) in documento.xml_autorizado


async def _endpoint_do_recibo(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="55",
            ambiente="2",
            servico=ServicoSefaz.NFE_RET_AUTORIZACAO,
            url="https://homologacao.sefaz.invalida/nfe/recibo",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


# --------------------------------------------------------------------------------- substituição, recebidos, exportação


def test_substituta_autorizada_com_alerta_vale_como_autorizacao() -> None:
    substituta = _doc(SUBSTITUTA, proc=_proc(SUBSTITUTA, cstat="120"))
    substituicao.conferir(_par(substituta=substituta), agora=AGORA)


def test_nota_recebida_com_120_e_alertas_entra_autorizada() -> None:
    chave, xml = nota_completa()
    com_alerta = xml.replace(b"<cStat>100</cStat>", b"<cStat>120</cStat>").replace(
        b"</infProt>", _grupos((*CINCO[:4], (None, "sem codigo"))).encode() + b"</infProt>"
    )
    assert com_alerta != xml
    nota = leitura_nfe.ler(com_alerta)
    assert (nota.chave, nota.situacao) == (chave, "autorizada")


@pytest.mark.parametrize(
    ("tipo", "situacao_esperada"),
    [
        (TipoDocumento.NFE, "pendente"),
        (TipoDocumento.NFCE, "pendente"),
        (TipoDocumento.CTE, "rejeitado"),
        (TipoDocumento.NFCOM, "rejeitado"),
    ],
)
def test_exportacao_de_120_sem_prova_e_pendente_so_na_nfe_e_na_nfce(
    tipo, situacao_esperada
) -> None:
    documento = FiscalDocument(tipo_documento=tipo, xml_assinado="<NFe/>", codigo_status="120")
    assert processamento._arquivo_emitido(documento, False).situacao == situacao_esperada


def test_numero_de_120_sem_prova_nao_e_lacuna_a_inutilizar() -> None:
    assert {"100", "104", "120", "150"} <= STATUS_EM_ABERTO
