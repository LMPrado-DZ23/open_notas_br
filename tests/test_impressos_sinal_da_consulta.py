"""O fim do "SITUAÇÃO A CONFIRMAR" que uma consulta deixou.

Duas saídas: a consulta que lista o evento registrado grava a prova dele, e a confirmação pedida pelo emitente retira o
sinal quando uma consulta nova diz o documento autorizado, pelo protocolo gravado, e não lista cancelamento.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

import pytest
from app.core import idempotencia, resiliencia
from app.core.metrics import registro as metricas
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.session import obter_sessionmaker
from app.nfe import evento_servico
from lxml import etree
from sqlalchemy import select, update

from tests import recebidos_comum, recebidos_cte_comum, recebidos_mdfe_comum
from tests.apoio_origem import ORIGEM
from tests.contrato_v2_comum import cabecalho, pedido, prot_nfe, situacao
from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA,
    autorizado,
    emitir,
    gravar,
    ler,
    pedir,
)
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.test_impressos_consulta import (
    A_CONFIRMAR,
    TRANSPORTES,
    _consultar,
    _consultar_nota,
    _encerra,
    _gravado,
    _nota,
    _pdf,
    sefaz,
)
from tests.test_impressos_situacao import PDF_V2, _documento

__all__ = ["sefaz"]

#: O protocolo que `_documento` grava.
PROTOCOLO = "135260000000001"
OUTRO_PROTOCOLO = "135260000000999"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


async def _eventos() -> list[NfeEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(await sessao.scalars(select(NfeEvento).order_by(NfeEvento.tipo_evento)))


async def _ultima_auditoria(acao: str) -> AuditoriaEvento:
    async with obter_sessionmaker()() as sessao:
        return (
            await sessao.scalars(
                select(AuditoriaEvento)
                .where(AuditoriaEvento.acao == acao)
                .order_by(AuditoriaEvento.seq.desc())
                .limit(1)
            )
        ).one()


# --------------------------------------------------------------------------- NF-e e NFC-e


def _evento_nfe(
    chave: str, tipo: str = "110111", cstat: str = "135", autorizacao: str = PROTOCOLO
) -> str:
    """O `evento` e o `retEvento`, sem o `procEventoNFe` que `situacao` põe em volta. O cancelamento cita a `autorizacao`."""
    citada = autorizacao if tipo in ("110111", "110112") else ""
    proc = etree.fromstring(
        recebidos_comum.proc_evento(chave, tipo=tipo, cstat=cstat, autorizacao=citada)
    )
    return "".join(etree.tostring(filho, encoding="unicode") for filho in proc)


def _consulta(
    chave: str, cstat: str, *eventos: str, protocolo: str | None = PROTOCOLO, **_: Any
) -> bytes:
    prova = prot_nfe(chave, "YWJjZGVmZ2hpamtsbW5vcHFyc3Q=", nprot=protocolo) if protocolo else ""
    return situacao(chave, cstat=cstat, protocolo=prova, eventos=eventos)


def _sefaz_responde(transporte_falso, resposta: bytes) -> None:
    async def responder(**_: Any) -> bytes:
        return resposta

    transporte_falso["impl"] = responder


async def _reconciliar(cliente, tenant, modelo: str, chave: str) -> Any:
    return await cliente.post(
        f"/v1/{modelo}/{chave}/reconciliar", params={"uf": "GO"}, headers=tenant["cabecalho"]
    )


async def _marcada(cliente, sessao_db, tenant, transporte_falso, modelo: str) -> tuple[str, str]:
    chave, rota = await _nota(sessao_db, tenant, modelo)
    _sefaz_responde(transporte_falso, _consulta(chave, "101"))
    await _consultar_nota(cliente, tenant, modelo, chave)
    assert (await _pdf(cliente, tenant, rota))[0] == A_CONFIRMAR
    return chave, rota


@pytest.mark.parametrize("da_consulta", ["101", "100"])
@pytest.mark.parametrize(
    ("modelo", "tipo", "cstat"),
    [
        ("nfe", "110111", "135"),
        ("nfe", "110111", "155"),
        ("nfce", "110111", "135"),
        ("nfce", "110112", "135"),
    ],
)
async def test_consulta_que_lista_o_cancelamento_grava_a_prova_e_cancela(
    cliente, sessao_db, tenant_pronto, transporte_falso, modelo, tipo, cstat, da_consulta
) -> None:
    chave, rota = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, modelo)
    _sefaz_responde(
        transporte_falso,
        _consulta(
            chave, da_consulta, _evento_nfe(chave, "110110"), _evento_nfe(chave, tipo, cstat)
        ),
    )
    for _ in range(2):
        await _consultar_nota(cliente, tenant_pronto, modelo, chave)
        assert (await _pdf(cliente, tenant_pronto, rota))[0] == "CANCELADA"
    (evento,) = await _eventos()
    assert (evento.tipo_evento, evento.sequencia, evento.cstat) == (tipo, 1, cstat)
    assert evento.protocolo_evento == "152260000000003"
    assert "retEvento" in (evento.proc_evento or "") and "Signature" in (evento.xml_evento or "")
    documento = await _gravado(chave)
    assert (documento.codigo_status, documento.protocolo) == ("CANCELADA", PROTOCOLO)
    async with obter_sessionmaker()() as sessao:
        registro = (await sessao.scalars(select(DocumentoV2))).one()
    # Um aviso só ao cliente do /v2, com o estado que a nota tem agora.
    assert (registro.estado, registro.sequencia_aviso) == ("cancelado", 1)


async def test_cancelamento_achado_na_consulta_fecha_a_fatura(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from app.db.models.webservice_sefaz import ServicoSefaz

    from tests.test_impressos_consulta import _endpoints

    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo="55")
    tipo, xml, _ = PDF_V2["nfe"]
    documento = await _documento(sessao_db, tenant_pronto, tipo, xml())
    fatura = Invoice(
        tenant_id=documento.tenant_id,
        status=StatusFatura.AUTORIZADA,
        idempotency_key="fatura-da-consulta",
        valor_servico="10.00",
        descricao_servico="Mercadoria",
        competencia="2026-12",
    )
    sessao_db.add(fatura)
    await sessao_db.flush()
    documento.invoice_id = fatura.id
    await sessao_db.commit()
    chave = documento.chave or ""
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _evento_nfe(chave)))
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    await sessao_db.refresh(fatura)
    assert fatura.status == StatusFatura.CANCELADA


NAO_CONFEREM = {
    "chave do pedido": ("<chNFe>{chave}</chNFe><dhEvento>", "<chNFe>{outra}</chNFe><dhEvento>"),
    "chave do retorno": ("<chNFe>{chave}</chNFe><tpEvento>", "<chNFe>{outra}</chNFe><tpEvento>"),
    "ambiente do pedido": (
        "<cOrgao>52</cOrgao><tpAmb>2</tpAmb>",
        "<cOrgao>52</cOrgao><tpAmb>1</tpAmb>",
    ),
    "tipo do retorno": (
        "<tpEvento>110111</tpEvento><nSeqEvento>1</nSeqEvento><dhReg",
        "<tpEvento>110110</tpEvento><nSeqEvento>1</nSeqEvento><dhReg",
    ),
    "sequência do retorno": (
        "<nSeqEvento>1</nSeqEvento><dhReg",
        "<nSeqEvento>2</nSeqEvento><dhReg",
    ),
    "não vinculado": ("<cStat>135</cStat>", "<cStat>136</cStat>"),
    "sem protocolo": ("<nProt>152260000000003</nProt>", ""),
}


def _que_nao_confere(chave: str, caso: str) -> str:
    de, para = NAO_CONFEREM[caso]
    outra = chave[:-1] + ("1" if chave[-1] != "1" else "2")
    bom = _evento_nfe(chave)
    ruim = bom.replace(de.format(chave=chave), para.format(outra=outra))
    assert ruim != bom
    return ruim


@pytest.mark.parametrize("caso", NAO_CONFEREM)
async def test_cancelamento_listado_que_nao_confere_nao_cancela(
    cliente, sessao_db, tenant_pronto, transporte_falso, caso
) -> None:
    chave, rota = await _nota(sessao_db, tenant_pronto, "nfe")
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _que_nao_confere(chave, caso)))
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert await _eventos() == []
    assert (await _gravado(chave)).codigo_status == "100"
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


async def test_evento_em_resposta_fora_do_leiaute_nao_prova(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """A consulta da v1 lê a situação mesmo fora do XSD; a prova do evento, não."""
    chave, rota = await _nota(sessao_db, tenant_pronto, "nfe")
    resposta = _consulta(chave, "101", _evento_nfe(chave))
    _sefaz_responde(transporte_falso, resposta.replace(b"<cUF>52</cUF>", b"<cUF>99</cUF>", 1))
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert await _eventos() == []
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


@pytest.mark.parametrize("com_evento", [False, True], ids=["só o 101", "com o evento"])
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_101_com_protocolo_de_outra_autorizacao_nao_marca_e_fica_no_log(
    cliente, sessao_db, tenant_pronto, transporte_falso, caplog, modelo, com_evento
) -> None:
    chave, rota = await _nota(sessao_db, tenant_pronto, modelo)
    eventos = (_evento_nfe(chave),) if com_evento else ()
    _sefaz_responde(transporte_falso, _consulta(chave, "101", *eventos, protocolo=OUTRO_PROTOCOLO))
    with caplog.at_level(logging.WARNING):
        await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    documento = await _gravado(chave)
    assert documento.resposta_bruta is None and await _eventos() == []
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == ""
    (registro,) = [r for r in caplog.records if "protocolo de outra autorização" in r.message]
    assert registro.documento_id == str(documento.id)  # type: ignore[attr-defined]
    assert chave not in str(registro.__dict__) and OUTRO_PROTOCOLO not in str(registro.__dict__)


async def test_101_sem_protocolo_marca(cliente, sessao_db, tenant_pronto, transporte_falso) -> None:
    chave, rota = await _nota(sessao_db, tenant_pronto, "nfe")
    _sefaz_responde(transporte_falso, _consulta(chave, "101", protocolo=None))
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


@pytest.mark.parametrize("autoriza", ["100", "150"])
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_reconciliar_tira_a_marca_da_nota_que_a_consulta_nova_diz_autorizada(
    cliente, sessao_db, tenant_pronto, transporte_falso, monkeypatch, modelo, autoriza
) -> None:
    emissoes: list[dict[str, Any]] = []
    monkeypatch.setattr(metricas, "registrar_emissao", lambda **dados: emissoes.append(dados))
    chave, rota = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, modelo)
    # A carta de correção listada não encerra a nota.
    _sefaz_responde(transporte_falso, _consulta(chave, autoriza, _evento_nfe(chave, "110110")))
    resposta = await _reconciliar(cliente, tenant_pronto, modelo, chave)
    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["autorizada"], resposta.json()["protocolo"]) == (True, PROTOCOLO)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == ""
    documento = await _gravado(chave)
    assert (documento.resposta_bruta, documento.codigo_status) == (None, "100")
    trilha = await _ultima_auditoria(f"{modelo}.reconciliar")
    assert (trilha.resultado, trilha.recurso_id) == ("marca_retirada", chave)
    # Confirmar não é emitir: a nota não conta outra vez.
    assert emissoes == []

    # Sem marca não há o que confirmar, e um 101 novo marca outra vez.
    repetida = await _reconciliar(cliente, tenant_pronto, modelo, chave)
    assert repetida.status_code == 422, repetida.text
    _sefaz_responde(transporte_falso, _consulta(chave, "101"))
    await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


@pytest.mark.parametrize(
    "resposta",
    [
        lambda chave: _consulta(chave, "101"),
        lambda chave: _consulta(chave, "656"),
        lambda chave: _consulta(chave, "100", protocolo=OUTRO_PROTOCOLO),
        lambda chave: _consulta(chave, "100", protocolo=None),
        lambda chave: _consulta(chave, "100", _que_nao_confere(chave, "sem protocolo")),
    ],
    ids=["101", "656", "outro protocolo", "sem protocolo", "cancelamento sem prova"],
)
async def test_reconciliar_mantem_a_marca_sem_a_prova_de_que_a_nota_vale(
    cliente, sessao_db, tenant_pronto, transporte_falso, resposta
) -> None:
    chave, rota = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, "nfe")
    _sefaz_responde(transporte_falso, resposta(chave))
    devolvida = await _reconciliar(cliente, tenant_pronto, "nfe", chave)
    assert devolvida.status_code == 200, devolvida.text
    corpo = devolvida.json()
    assert (corpo["cstat"], corpo["autorizada"], corpo["documento_autorizado"]) == (
        "101",
        False,
        False,
    )
    assert "a confirmar" in corpo["motivo"]
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR
    assert (await _ultima_auditoria("nfe.reconciliar")).resultado == "marca_mantida"


async def test_reconciliar_que_acha_o_cancelamento_grava_a_prova(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    chave, rota = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, "nfe")
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _evento_nfe(chave)))
    corpo = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("", False)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == "CANCELADA"
    assert (await _ultima_auditoria("nfe.reconciliar")).resultado == "cancelada"
    # Cancelada com prova: nada a confirmar.
    assert (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).status_code == 422


async def test_101_que_chega_durante_a_confirmacao_mantem_a_marca(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """O 100 desta consulta pode ser mais velho do que o 101 que outra gravou enquanto ela esperava a rede."""
    chave, rota = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, "nfe")

    async def responder(**_: Any) -> bytes:
        _sefaz_responde(transporte_falso, _consulta(chave, "101"))
        await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
        return _consulta(chave, "100")

    transporte_falso["impl"] = responder
    corpo = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("101", False)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


async def test_reconciliacao_do_worker_nao_confirma_a_nota_marcada(
    sessao_db, tenant_pronto
) -> None:
    """Só o pedido do emitente tira a marca: a fila da contingência usa o mesmo serviço, sem confirmar."""
    from app.nfe import reconciliacao

    tipo, xml, _ = PDF_V2["nfe"]
    documento = await _documento(
        sessao_db,
        tenant_pronto,
        tipo,
        xml(),
        resposta_bruta={"consulta_encerrada": "101", "consulta_encerrada_em": "x"},
    )
    with pytest.raises(ValueError, match="evidência persistida"):
        await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=documento.chave or "",
            transporte=None,  # type: ignore[arg-type]
            url="",
            ambiente="2",
            origem=ORIGEM,
        )


async def test_duas_consultas_com_o_mesmo_evento_gravam_um_so(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _evento_nfe(chave)))
    await asyncio.gather(*(_consultar_nota(cliente, tenant_pronto, "nfe", chave) for _ in range(3)))
    assert len(await _eventos()) == 1


@contextlib.asynccontextmanager
async def _cancelamento_em_curso(tenant, monkeypatch, trava: str):
    """Outra requisição está transmitindo o cancelamento deste documento e tem a trava dele."""
    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.1)
    async with obter_sessionmaker()() as outra:
        await idempotencia.travar(outra, tenant["tenant"]["id"], trava)
        yield
        await outra.rollback()


@pytest.mark.parametrize("rota", ["situacao", "reconciliar"])
async def test_consulta_so_espera_o_cancelamento_em_curso_se_lista_um(
    cliente, sessao_db, tenant_pronto, transporte_falso, monkeypatch, rota
) -> None:
    chave, _ = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, "nfe")

    async def pela_rota(resposta: bytes) -> tuple[int, str | None]:
        _sefaz_responde(transporte_falso, resposta)
        devolvida = await cliente.request(
            "GET" if rota == "situacao" else "POST",
            f"/v1/nfe/{chave}/{rota}",
            params={"uf": "GO"},
            headers=tenant_pronto["cabecalho"],
        )
        return devolvida.status_code, devolvida.json().get("codigo")

    async with _cancelamento_em_curso(tenant_pronto, monkeypatch, f"evento:{chave}:cancelamento"):
        assert await pela_rota(_consulta(chave, "101")) == (200, None)
        com_evento = await pela_rota(_consulta(chave, "101", _evento_nfe(chave)))
        assert com_evento == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
        assert await _eventos() == []


async def test_reconsulta_de_outro_evento_no_v2_grava_o_cancelamento_listado(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """A carta de correção ficou sem resposta; a consulta dela lista o cancelamento feito em outro sistema."""
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    base = f"/v2/nfe/documentos/{corpo['referencia']}"

    async def cai(**_: Any) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    pedido = {
        "tipo": "carta_correcao",
        "idempotencia": "evento-cce-1",
        "dados": {"correcao": "Corrige o endereço de entrega da mercadoria"},
    }
    pedida = await cliente.post(f"{base}/eventos", json=pedido, headers=tenant_pronto["cabecalho"])
    assert pedida.status_code == 504, pedida.text
    chave = doc["chave"]
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave), nprot=doc["prova"]["nProt"])
    _sefaz_responde(
        transporte_falso,
        situacao(
            chave,
            cstat="101",
            protocolo=protocolo,
            eventos=(_evento_nfe(chave, autorizacao=doc["prova"]["nProt"]),),
        ),
    )
    resposta = await cliente.post(
        f"{base}/eventos/evento-cce-1/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == "situacao_incerta"
    assert (await cliente.get(base, headers=tenant_pronto["cabecalho"])).json()[
        "estado"
    ] == "cancelado"
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"


async def test_reconsulta_que_completa_a_prova_tambem_grava_o_cancelamento_listado(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    chave = doc["chave"]
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave), nprot=doc["prova"]["nProt"])
    _sefaz_responde(
        transporte_falso,
        situacao(
            chave,
            cstat="101",
            protocolo=protocolo,
            eventos=(_evento_nfe(chave, autorizacao=doc["prova"]["nProt"]),),
        ),
    )
    base = f"/v2/nfe/documentos/{corpo['referencia']}"
    resposta = await cliente.post(f"{base}/reconsultar", headers=tenant_pronto["cabecalho"])
    assert resposta.json()["estado"] == "cancelado", resposta.text
    assert [e.tipo_evento for e in await _eventos()] == ["110111"]


@pytest.mark.parametrize("pela", ["v1", "v2"])
async def test_consulta_que_traz_a_autorizacao_e_o_cancelamento_deixa_a_nota_cancelada(
    cliente, tenant_pronto, transporte_falso, sessao_db, pela
) -> None:
    """A emissão ficou sem resposta, e a nota foi autorizada e cancelada em outro sistema antes da reconsulta."""
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)

    async def cai(**_: Any) -> bytes:
        raise TimeoutError("sem resposta")

    corpo = pedido(ambiente="homologacao")
    transporte_falso["impl"] = cai
    emissao = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emissao.status_code in (201, 504), emissao.text
    chave = await sessao_db.scalar(select(FiscalDocument.chave))
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave))
    _sefaz_responde(
        transporte_falso,
        situacao(
            chave, protocolo=protocolo, eventos=(_evento_nfe(chave, autorizacao="152260000000001"),)
        ),
    )
    base = f"/v2/nfe/documentos/{corpo['referencia']}"
    if pela == "v1":
        corpo_v1 = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
        assert (corpo_v1["autorizada"], corpo_v1["documento_autorizado"]) == (False, False)
        assert (await _ultima_auditoria("nfe.reconciliar")).resultado == "cancelada"
    else:
        await cliente.post(f"{base}/reconsultar", headers=tenant_pronto["cabecalho"])
    lido = await cliente.get(base, headers=tenant_pronto["cabecalho"])
    assert lido.json()["estado"] == "cancelado", lido.text
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"


async def test_cancelamento_de_outro_sistema_na_sequencia_do_pedido_daqui(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests import test_contrato_v2_reconsulta as r

    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    chave, base = doc["chave"], f"/v2/nfe/documentos/{corpo['referencia']}"
    evento, _ = await r._evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave), nprot=doc["prova"]["nProt"])
    _sefaz_responde(
        transporte_falso,
        situacao(
            chave,
            cstat="101",
            protocolo=protocolo,
            eventos=(_evento_nfe(chave, autorizacao=doc["prova"]["nProt"]),),
        ),
    )
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"
    (gravado,) = await _eventos()
    assert gravado.protocolo_evento == "152260000000003"
    await r._envelhecer(sessao_db, evento["idempotencia"])
    resposta = await cliente.post(
        f"{base}/eventos/{evento['idempotencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    # Na NF-e o evento registrado na sequência do pedido daqui é a prova dele (regra da reconsulta do evento).
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert resposta.json()["prova_evento"]["nProt"] == "152260000000003"
    assert (await cliente.get(base, headers=tenant_pronto["cabecalho"])).json()[
        "estado"
    ] == "cancelado"


# --------------------------------------------------------------------------- CT-e, CT-e OS e MDF-e


def _proc_transporte(modelo: str, chave: str, tipo: str = "110111") -> bytes:
    comum = recebidos_mdfe_comum if modelo == "mdfe" else recebidos_cte_comum
    return comum.proc_evento(chave, tipo=tipo)


_OUTRO_EVENTO: dict[str, tuple[str, dict[str, Any]]] = {
    "cte": (
        "carta_correcao",
        {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]},
    ),
    "mdfe": (
        "encerramento",
        {"municipio_ibge": "5208707"},
    ),
}


def _lista(cstat: str, *procs: bytes):
    def troca(raiz: etree._Element) -> None:
        _encerra(cstat, com_protocolo=True)(raiz)
        autorizacao = next(raiz.iter("{*}infProt")).findtext("{*}nProt")
        for proc in procs:
            raiz.append(etree.fromstring(proc))
            # O cancelamento cita a autorização deste documento.
            for citado in raiz[-1].iterfind(".//{*}evCancCTe/{*}nProt"):
                citado.text = autorizacao
            for citado in raiz[-1].iterfind(".//{*}evCancMDFe/{*}nProt"):
                citado.text = autorizacao

    return troca


async def _confirmar(cliente, tenant, tipo: TipoDocumento, chave: str, **cabecalho: str) -> Any:
    return await cliente.get(
        "/v1/transportes/consulta",
        params={
            "documento": tipo.value,
            "chave": chave,
            "uf": "GO",
            "ambiente": "2",
            "confirmar": "true",
        },
        headers=cabecalho or tenant["cabecalho"],
    )


async def _transporte_marcado(cliente, tenant, sefaz, modelo: str) -> tuple[str, str]:
    doc = await autorizado(cliente, tenant, modelo)
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}/pdf"
    sefaz.troca_na_consulta = _encerra("101", com_protocolo=True)
    await _consultar(cliente, tenant, TRANSPORTES[modelo], doc["chave"])
    assert (await _pdf(cliente, tenant, rota))[0] == A_CONFIRMAR
    return doc["chave"], rota


@pytest.mark.parametrize("da_consulta", ["101", "100"])
@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_consulta_de_transporte_que_lista_o_cancelamento_grava_a_prova(
    cliente, tenant_pronto, sefaz, modelo, da_consulta
) -> None:
    tipo = TRANSPORTES[modelo]
    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, modelo)
    sefaz.troca_na_consulta = _lista(da_consulta, _proc_transporte(modelo, chave))
    for _ in range(2):
        corpo = (await _consultar(cliente, tenant_pronto, tipo, chave)).json()
        assert (corpo["cstat"], corpo["autorizada"]) == (da_consulta, False)
        assert (await _pdf(cliente, tenant_pronto, rota))[0] == "CANCELADA"
    (evento,) = await _eventos()
    assert (evento.tipo_evento, evento.sequencia, evento.cstat) == ("110111", 1, "135")
    documento = await _gravado(chave)
    assert documento.cancelado_em is not None and documento.xml_autorizado
    base = rota.removesuffix("/pdf")
    assert (await ler(cliente, tenant_pronto, base)).json()["estado"] == "cancelado"


async def test_encerramento_do_mdfe_listado_nao_cancela(cliente, tenant_pronto, sefaz) -> None:
    """No MDF-e o 110112 é o encerramento."""
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    sefaz.troca_na_consulta = _lista("100", _proc_transporte("mdfe", doc["chave"], "110112"))
    await _consultar(cliente, tenant_pronto, TipoDocumento.MDFE, doc["chave"])
    assert await _eventos() == [] and (await _gravado(doc["chave"])).cancelado_em is None


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_cancelamento_de_transporte_que_nao_confere_fica_a_confirmar(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    chave, rota = doc["chave"], f"/v2/{modelo}/documentos/{doc['referencia']}/pdf"
    bom = _proc_transporte(modelo, chave)
    ruim = bom.replace(b"<cStat>135</cStat>", b"<cStat>136</cStat>")
    ilegivel = bom.replace(b"<infEvento", b"<outro").replace(b"</infEvento>", b"</outro>")
    assert ruim != bom != ilegivel
    sefaz.troca_na_consulta = _lista("101", ruim, ilegivel)
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    assert await _eventos() == [] and (await _gravado(chave)).cancelado_em is None
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_cancelamento_pedido_aqui_e_listado_na_consulta_da_v1_e_o_mesmo_evento(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """A resposta do cancelamento caiu. A consulta da v1 traz a prova dele, e o pedido do /v2 a acha."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    base = f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.cai_no_evento = True
    await pedir(
        cliente,
        tenant_pronto,
        modelo,
        doc["referencia"],
        "cancelamento",
        {"justificativa": JUSTIFICATIVA},
    )
    # O envio ainda tem a reserva da sequência quando a consulta prova o evento.
    await gravar("UPDATE nfe_eventos SET reservado_ate = now() + interval '5 minutes'")
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], doc["chave"])
    (evento,) = await _eventos()
    assert evento.cstat == "135" and evento.proc_evento and evento.reservado_ate is None
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"
    reconsulta = await ler(
        cliente, tenant_pronto, f"{base}/eventos/evento-0001/reconsultar", "post"
    )
    assert reconsulta.json()["estado"] == "registrado", reconsulta.text


@pytest.mark.parametrize("pela", ["v1", "v2"])
@pytest.mark.parametrize("sem_xml", [False, True], ids=["pendente", "631 de outra origem"])
@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_cancelamento_de_outro_sistema_na_mesma_sequencia_nao_registra_o_pedido_daqui(
    cliente, tenant_pronto, sefaz, modelo, sem_xml, pela
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    chave, base = doc["chave"], f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.processa, sefaz.cai_no_evento = False, True
    await pedir(
        cliente,
        tenant_pronto,
        modelo,
        doc["referencia"],
        "cancelamento",
        {"justificativa": JUSTIFICATIVA},
    )
    if sem_xml:
        await gravar("UPDATE nfe_eventos SET cstat = '631', xml_evento = NULL")
    sefaz.troca_na_consulta = _lista("101", _proc_transporte(modelo, chave))
    if pela == "v1":
        await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    else:
        await ler(cliente, tenant_pronto, f"{base}/eventos/evento-0001/reconsultar", "post")
    (evento,) = await _eventos()
    assert evento.cstat == "135" and evento.proc_evento and JUSTIFICATIVA not in evento.proc_evento
    async with obter_sessionmaker()() as sessao:
        pedido = (await sessao.scalars(select(EventoV2))).one()
    assert (pedido.estado, pedido.nfe_evento_id) == ("nao_registrado", None)
    assert (await ler(cliente, tenant_pronto, base)).json()["estado"] == "cancelado"
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_reconsulta_da_carta_ou_do_encerramento_grava_o_cancelamento_listado(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    base = f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.processa, sefaz.cai_no_evento = False, True
    tipo, dados = _OUTRO_EVENTO[modelo]
    pedida = await pedir(cliente, tenant_pronto, modelo, doc["referencia"], tipo, dados)
    assert pedida.status_code == 504, pedida.text
    sefaz.troca_na_consulta = _lista("101", _proc_transporte(modelo, doc["chave"]))
    await ler(cliente, tenant_pronto, f"{base}/eventos/evento-0001/reconsultar", "post")
    assert (await ler(cliente, tenant_pronto, base)).json()["estado"] == "cancelado"
    async with obter_sessionmaker()() as sessao:
        assert (await sessao.scalars(select(DocumentoV2.estado))).one() == "cancelado"


@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_reconsulta_do_evento_com_protocolo_de_outra_autorizacao_nao_grava_nada(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    base = f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.processa, sefaz.cai_no_evento = False, True
    dados = {"justificativa": JUSTIFICATIVA}
    await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", dados)
    listar = _lista("101", _proc_transporte(modelo, doc["chave"]))

    def de_outra(raiz: etree._Element) -> None:
        listar(raiz)
        next(raiz.iter("{*}infProt")).find("{*}nProt").text = "9" * 15

    sefaz.troca_na_consulta = de_outra
    await ler(cliente, tenant_pronto, f"{base}/eventos/evento-0001/reconsultar", "post")
    (evento,) = await _eventos()
    documento = await _gravado(doc["chave"])
    assert (evento.proc_evento, documento.cancelado_em) == (None, None)
    assert "consulta_encerrada" not in (documento.resposta_bruta or {})


@pytest.mark.parametrize("pela", ["v1", "v2"])
@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_consulta_de_transporte_so_espera_o_cancelamento_em_curso_se_lista_um(
    cliente, tenant_pronto, sefaz, monkeypatch, modelo, pela
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    chave, base = doc["chave"], f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.processa, sefaz.cai_no_evento = False, True
    await pedir(cliente, tenant_pronto, modelo, doc["referencia"], *_OUTRO_EVENTO[modelo])

    async def consultar() -> int:
        if pela == "v1":
            return (
                await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
            ).status_code
        rota = f"{base}/eventos/evento-0001/reconsultar"
        return (await ler(cliente, tenant_pronto, rota, "post")).status_code

    async with _cancelamento_em_curso(
        tenant_pronto, monkeypatch, f"evento:{modelo}:{chave}:110111"
    ):
        sefaz.troca_na_consulta = _lista("101", _proc_transporte(modelo, chave))
        assert await consultar() == 409
        sefaz.troca_na_consulta = _lista("101")
        assert await consultar() == 200
    assert (await _gravado(chave)).cancelado_em is None


@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_confirmacao_tira_a_marca_do_transporte_autorizado(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, modelo)
    tipo = TRANSPORTES[modelo]
    sefaz.troca_na_consulta = None
    resposta = await _confirmar(cliente, tenant_pronto, tipo, chave)
    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cstat"], resposta.json()["autorizada"]) == ("100", True)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == ""
    trilha = await _ultima_auditoria("transportes.confirmar")
    assert (trilha.resultado, trilha.recurso_id) == ("marca_retirada", chave)
    repetida = await _confirmar(cliente, tenant_pronto, tipo, chave)
    assert repetida.status_code == 422, repetida.text


async def test_confirmacao_que_acha_a_substituicao(cliente, tenant_pronto, sefaz) -> None:
    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, "cte")
    sefaz.troca_na_consulta = _lista("100", _proc_transporte("cte", chave, "240140"))
    corpo = (await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE, chave)).json()
    assert (corpo["autorizada"], "a confirmar" in corpo["motivo"]) == (False, False)
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == "SUBSTITUÍDA"
    assert (await _ultima_auditoria("transportes.confirmar")).resultado == "substituida"


@pytest.mark.parametrize(
    ("modelo", "caso"),
    [
        ("cte", "101"),
        ("cte", "sem prova"),
        ("cte", "substituição sem prova"),
        ("cte", "ilegível"),
        ("mdfe", "ilegível"),
    ],
)
async def test_confirmacao_mantem_a_marca_do_transporte(
    cliente, tenant_pronto, sefaz, modelo, caso
) -> None:
    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, modelo)
    bom = _proc_transporte(modelo, chave, "240140" if "substituição" in caso else "110111")
    ruim = bom.replace(b"<cStat>135</cStat>", b"<cStat>136</cStat>")
    if caso == "ilegível":
        ruim = bom.replace(b"<tpEvento>110111</tpEvento>", b"")
    assert ruim != bom
    sefaz.troca_na_consulta = _lista("101") if caso == "101" else _lista("100", ruim)
    corpo = (await _confirmar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)).json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("101", False)
    assert "a confirmar" in corpo["motivo"]
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR
    assert (await _ultima_auditoria("transportes.confirmar")).resultado == "marca_mantida"


async def test_confirmacao_que_acha_o_cancelamento_do_transporte(
    cliente, tenant_pronto, sefaz
) -> None:
    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, "cte")
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("cte", chave))
    corpo = (await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE, chave)).json()
    assert corpo["autorizada"] is False and "a confirmar" not in corpo["motivo"]
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == "CANCELADA"
    assert (await _ultima_auditoria("transportes.confirmar")).resultado == "cancelada"
    # Cancelado com prova: nada a confirmar.
    repetida = await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE, chave)
    assert repetida.status_code == 422, repetida.text


async def test_transporte_autorizado_e_cancelado_na_mesma_consulta(
    cliente, tenant_pronto, sefaz
) -> None:
    """A emissão ficou sem resposta, e a consulta traz a autorização (100) e o cancelamento."""
    sefaz.cai = True
    corpo = pedido_transporte("cte")
    await emitir(cliente, tenant_pronto, "cte", corpo)
    (chave,) = sefaz.documentos
    sefaz.troca_na_consulta = _lista("100", _proc_transporte("cte", chave))
    resposta = (await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, chave)).json()
    assert (resposta["cstat"], resposta["autorizada"]) == ("100", False)
    rota = f"/v2/cte/documentos/{corpo['referencia']}/pdf"
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == "CANCELADA"


@pytest.mark.parametrize("troca", ["chave", "ambiente"])
async def test_cancelamento_de_outro_documento_ou_ambiente_nao_cancela_o_transporte(
    cliente, tenant_pronto, sefaz, troca
) -> None:
    """Pedido e retorno concordam entre si, mas falam de outra chave ou de produção."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    bom = _proc_transporte("cte", doc["chave"])
    if troca == "chave":
        outra = doc["chave"][:-1] + ("1" if doc["chave"][-1] != "1" else "2")
        ruim = bom.replace(doc["chave"].encode(), outra.encode())
    else:
        ruim = bom.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")
    assert ruim != bom
    sefaz.troca_na_consulta = _lista("101", ruim)
    await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, doc["chave"])
    assert await _eventos() == [] and (await _gravado(doc["chave"])).cancelado_em is None


async def test_prova_do_cancelamento_ja_gravada_nao_e_trocada(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")
    dados = {"justificativa": JUSTIFICATIVA}
    await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", dados)
    (antes,) = await _eventos()
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("cte", doc["chave"]))
    await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, doc["chave"])
    (depois,) = await _eventos()
    assert antes.proc_evento and depois.proc_evento == antes.proc_evento
    async with obter_sessionmaker()() as sessao:
        pedido_v2 = (await sessao.scalars(select(EventoV2))).one()
    assert (pedido_v2.estado, pedido_v2.nfe_evento_id) == ("registrado", antes.id)


async def test_confirmacao_so_pergunta_pelo_transporte_marcado_do_tenant(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")
    antes = sefaz.envios["consulta"]
    sem_marca = await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE, doc["chave"])
    assert (sem_marca.status_code, sem_marca.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    alheia = await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE_OS, doc["chave"])
    assert (alheia.status_code, alheia.json()["codigo"]) == (404, "DOCUMENTO_NAO_ENCONTRADO")
    assert sefaz.envios["consulta"] == antes


async def test_chave_so_de_leitura_consulta_mas_nao_confirma(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    from app.db.models.tenant import Tenant

    chave, rota = await _transporte_marcado(cliente, tenant_pronto, sefaz, "cte")
    await sessao_db.execute(update(Tenant).values(api_key_escopos=["leitura"]))
    await sessao_db.commit()
    sefaz.troca_na_consulta = None
    assert (await _consultar(cliente, tenant_pronto, TipoDocumento.CTE, chave)).status_code == 200
    recusada = await _confirmar(cliente, tenant_pronto, TipoDocumento.CTE, chave)
    assert (recusada.status_code, recusada.json()["codigo"]) == (403, "ESCOPO_INSUFICIENTE")
    assert (await _pdf(cliente, tenant_pronto, rota))[0] == A_CONFIRMAR


async def test_consulta_de_homologacao_nao_grava_o_evento_na_nota_de_producao(
    sessao_db, tenant_pronto
) -> None:
    tipo, xml, _ = PDF_V2["nfe"]
    documento = await _documento(
        sessao_db, tenant_pronto, tipo, xml(), ambiente=AmbienteFiscal.PRODUCAO
    )
    chave = documento.chave or ""
    resposta = _fiscal(_consulta(chave, "101", _evento_nfe(chave)))
    await evento_servico.registrar_consulta(
        sessao_db,
        tenant_id=documento.tenant_id,
        chave=chave,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        resposta=resposta,
        origem=ORIGEM,
    )
    gravado = await _gravado(chave)
    assert gravado.resposta_bruta is None and await _eventos() == []


def _fiscal(envelope: bytes) -> bytes:
    """O `retConsSitNFe` de dentro do envelope SOAP."""
    raiz = etree.fromstring(envelope)
    return etree.tostring(next(no for no in raiz.iter() if "retConsSitNFe" in str(no.tag)))
