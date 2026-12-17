"""Nenhum evento é gravado com a prova de outro: chave, tipo, sequência, ambiente e protocolo têm de ser os do pedido.

Vale para a resposta direta e para a consulta de situação, na NF-e e na NFC-e (110110, 110111 e 110112), nos eventos da
reforma, na manifestação do destinatário e nos eventos da NFS-e nacional. O núcleo da NFCom, NFAg e NFGás, o CT-e e o MDF-e têm
a mesma conferência nos testes deles.
"""

from __future__ import annotations

import pytest
from app.db.models.enums import StatusFatura
from app.nfe.evento import fala_do_evento
from app.nfse.adapter import RespostaEvento
from app.nfse.evento import prova_do_evento
from lxml import etree

from tests.contrato_v2_comum import NS, evento_enviado, prot_nfe, ret_evento, situacao
from tests.nfe_comum import retorno_evento
from tests.nfse_evento_comum import NS_NFSE, evento_registrado
from tests.test_contrato_v2_reconsulta import (
    _consulta_cadastrada,
    _digest,
    _emitido,
    _evento_incerto,
    _responder,
)
from tests.test_emissoes_ramos import emitir
from tests.test_nfe_evento_rede_livre import (
    CHAVE,
    PROTOCOLO,
    _cancelar,
    _carta,
    _circuitos_limpos,
    _estrito,
    _eventos,
    _status,
    sefaz,
)
from tests.test_nfe_eventos_rtc_rota import _svrs_cadastrada, transporte_rtc
from tests.test_nfe_manifestacao_rota import transporte_manifestacao
from tests.test_nfse_cancelamento_rede_livre import _cancelar as _cancelar_nfse
from tests.test_nfse_cancelamento_rede_livre import (
    _documentos,
    _fatura,
    prestador,
    pronto,
    sefin,
    sem_nacional,
    tenant,
    transporte,
)

__all__ = [
    "_circuitos_limpos",
    "_estrito",
    "_svrs_cadastrada",
    "prestador",
    "pronto",
    "sefaz",
    "sefin",
    "sem_nacional",
    "tenant",
    "transporte",
    "transporte_manifestacao",
    "transporte_rtc",
]

OUTRA = "52261211222333000181550010000000021000000021"
#: O que troca no `retEvento` para ele deixar de falar do evento enviado.
DIVERGENCIAS = {
    "sequencia": (b"<nSeqEvento>1<", b"<nSeqEvento>2<"),
    "sem-sequencia": (b"<nSeqEvento>1</nSeqEvento>", b""),
    "ambiente": (b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<"),
    "sem-protocolo": (f"<nProt>{PROTOCOLO}</nProt>".encode(), b""),
}


def _trocar(xml: bytes, de: bytes, para: bytes) -> bytes:
    assert xml.count(de) == 1, "o retorno sintético mudou"
    return xml.replace(de, para)


@pytest.mark.parametrize("divergencia", DIVERGENCIAS)
@pytest.mark.parametrize("consulta", ["acha", "nao_lista"])
async def test_135_de_cancelamento_que_nao_prova_vai_a_consulta(
    consulta, divergencia, cliente, tenant_pronto, sefaz
) -> None:
    sefaz.resposta = _trocar(retorno_evento(chave=CHAVE), *DIVERGENCIAS[divergencia])
    sefaz.processa = consulta == "acha"
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.status_code == 200, resposta.text
    assert sefaz.consultas == 1
    [linha] = await _eventos()
    if consulta == "acha":
        assert resposta.json()["registrado"] is True
        assert (linha.cstat, linha.protocolo_evento) == ("135", PROTOCOLO)
        assert await _status() == "CANCELADA"
        return
    assert resposta.json()["cancelamento_a_confirmar"] is True
    assert (linha.cstat, linha.protocolo_evento) == (None, None)
    assert await _status() == "AUTORIZADA"


@pytest.mark.parametrize("divergencia", DIVERGENCIAS)
async def test_135_de_carta_que_nao_prova_responde_504_e_a_repeticao_resolve(
    divergencia, cliente, tenant_pronto, sefaz
) -> None:
    certo = retorno_evento(chave=CHAVE, tipo="110110")
    sefaz.resposta = _trocar(certo, *DIVERGENCIAS[divergencia])
    sefaz.processa = False
    recusada = await _carta(cliente, tenant_pronto)
    assert recusada.status_code == 504, recusada.text
    assert recusada.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    [linha] = await _eventos()
    assert (linha.cstat, linha.protocolo_evento, linha.reservado_ate) == (None, None, None)
    sefaz.resposta, sefaz.processa = None, True
    repetida = await _carta(cliente, tenant_pronto)
    assert repetida.status_code == 200 and repetida.json()["registrado"] is True
    [linha] = await _eventos()
    assert (linha.cstat, linha.sequencia) == ("135", 1)


async def test_573_com_protocolo_nao_grava_o_protocolo(cliente, tenant_pronto, sefaz) -> None:
    sefaz.cstat = "573"
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.json()["cancelamento_a_confirmar"] is True
    [linha] = await _eventos()
    assert (linha.cstat, linha.protocolo_evento) == ("573", None)
    assert await _status() == "AUTORIZADA"


DE_OUTRO = {
    "chave": ("<chNFe>{chave}</chNFe>", f"<chNFe>{OUTRA}</chNFe>"),
    "tipo": ("<tpEvento>110111<", "<tpEvento>110110<"),
    "sequencia": ("<nSeqEvento>1<", "<nSeqEvento>2<"),
    "ambiente": ("<tpAmb>2<", "<tpAmb>1<"),
}


def _listado(onde: str, campo: str, chave: str, evento: str) -> str:
    """`procEventoNFe` que a consulta lista, com um campo do pedido ou do retorno falando de outro evento."""
    de, para = DE_OUTRO[campo]
    partes = {"pedido": evento, "retorno": ret_evento(chave, nprot=PROTOCOLO)}
    de = de.format(chave=chave)
    assert partes[onde].count(de) == 1, "o evento sintético mudou"
    partes[onde] = partes[onde].replace(de, para)
    return partes["pedido"] + partes["retorno"]


@pytest.mark.parametrize("campo", DE_OUTRO)
@pytest.mark.parametrize("onde", ["pedido", "retorno"])
async def test_v1_evento_consultado_de_outro_nao_prova(
    onde, campo, cliente, tenant_pronto, sefaz, transporte_falso
) -> None:
    """O autorizador acusa 573 e a consulta lista um evento que não é este: nada é cancelado."""
    enviados: list[str] = []

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consSitNFe" in corpo:
            return situacao(CHAVE, eventos=(_listado(onde, campo, CHAVE, enviados[0]),))
        enviados.append(evento_enviado(corpo))
        return retorno_evento(chave=CHAVE, cstat="573")

    transporte_falso["impl"] = responder
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["cancelamento_a_confirmar"] is True
    [linha] = await _eventos()
    assert (linha.cstat, linha.protocolo_evento) == ("573", None)
    assert await _status() == "AUTORIZADA"


@pytest.mark.parametrize("campo", DE_OUTRO)
@pytest.mark.parametrize("onde", ["pedido", "retorno"])
async def test_v2_evento_consultado_de_outro_continua_incerto(
    onde, campo, cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """Nem registrado, nem ausente: `nao_registrado` liberaria um segundo envio."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    evento, assinado = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    chave = doc["prova"]["chave"]
    prot = prot_nfe(chave, await _digest(sessao_db, chave))
    _responder(
        transporte_falso,
        situacao(chave, protocolo=prot, eventos=(_listado(onde, campo, chave, assinado),)),
    )
    rota = f"/v2/nfe/documentos/{corpo['referencia']}"
    resposta = await cliente.post(
        f"{rota}/eventos/{evento['idempotencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == "situacao_incerta"
    documento = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert documento.json()["estado"] == "autorizado"


async def test_v2_evento_que_confere_vale_ao_lado_de_um_que_nao_confere(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    evento, assinado = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    chave = doc["prova"]["chave"]
    outro = _listado("retorno", "ambiente", chave, assinado)
    # `Id` é único no documento: o do evento que não confere muda, e a sequência continua a mesma.
    outro = outro.replace(f"ID110111{chave}01", f"ID110111{chave}02")
    certo = assinado + ret_evento(chave, nprot=PROTOCOLO)
    prot = prot_nfe(chave, await _digest(sessao_db, chave))
    _responder(transporte_falso, situacao(chave, protocolo=prot, eventos=(outro, certo)))
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{evento['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == "registrado"


def test_elemento_ausente_ou_sequencia_ilegivel_nao_fala_do_evento() -> None:
    campos = {"chave": CHAVE, "tipo": "110111", "sequencia": 1, "tp_amb": "2"}
    assert fala_do_evento(None, **campos) is False
    retorno = etree.fromstring(f'<r xmlns="{NS}">{ret_evento(CHAVE, nprot=PROTOCOLO)}</r>'.encode())
    info = retorno.find(f".//{{{NS}}}infEvento")
    assert fala_do_evento(info, **campos) is True
    sequencia = info.find(f"{{{NS}}}nSeqEvento")
    for texto, vale in (("01", True), ("\u00b2", False), ("11", False)):
        sequencia.text = texto
        assert fala_do_evento(info, **campos) is vale, texto


# ------------------------------------------------------------------ NFS-e nacional


def test_prova_do_evento_da_nfse() -> None:
    campos = {"chave": "1" * 50, "tipo": "101101", "ambiente": "2"}
    assert prova_do_evento(evento_registrado("1" * 50), **campos) is True
    for xml in (
        evento_registrado("2" * 50),
        evento_registrado("1" * 50, tipo="105102"),
        evento_registrado("1" * 50, ambiente="1"),
        f'<evento xmlns="{NS_NFSE}"><chNFSe>{"1" * 50}</chNFSe></evento>'.encode(),
        b"<evento",
    ):
        assert prova_do_evento(xml, **campos) is False, xml


@pytest.mark.parametrize("consulta", ["acha", "nao_existe", "de_outra"])
async def test_cancelamento_da_nfse_com_evento_de_outra_nota(
    consulta, cliente, pronto, sefin, monkeypatch
) -> None:
    """A SEFIN devolve o evento de outra nota: a consulta decide, e o de outra também não serve ali."""
    assert (await emitir(cliente, pronto, "prova-nfse")).status_code == 201
    registrar, consultar = sefin.registrar, sefin.consultar

    def de_outra(chave: str, pedido: bytes) -> RespostaEvento:
        registrar(chave, pedido)
        return RespostaEvento(evento_xml=evento_registrado("1" * 50))

    sefin.processa = consulta != "nao_existe"
    monkeypatch.setattr(sefin, "registrar", de_outra)
    if consulta == "de_outra":
        monkeypatch.setattr(
            sefin, "consultar", lambda chave: (consultar(chave), evento_registrado("1" * 50))[1]
        )
    resposta = await _cancelar_nfse(cliente, pronto)
    assert sefin.consultas == 1
    fatura, [documento] = await _fatura(), await _documentos()
    if consulta == "acha":
        assert resposta.status_code == 200, resposta.text
        assert fatura.status is StatusFatura.CANCELADA
        return
    assert resposta.status_code in (502, 504), resposta.text
    assert (fatura.status, documento.cancelado_em) == (StatusFatura.AUTORIZADA, None)
