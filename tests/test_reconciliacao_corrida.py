"""Resposta atrasada da SEFAZ não degrada o que outra transação gravou enquanto a rede respondia.

Cada teste usa duas sessões reais no PostgreSQL e transporte simulado: durante a chamada, a outra sessão grava a
autorização (ou o cancelamento, ou apaga o documento) e só então a resposta chega a quem esperava.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.contingencia import servico as contingencia
from app.contrato_v2.prova import PARSER_SEGURO
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.metrics import registro as metricas
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.ops import WebhookDelivery
from app.db.session import obter_engine, obter_sessionmaker
from app.nfe import reconciliacao
from app.nfe.recibo import ResultadoPorChave, ResultadoRecibo
from app.nfe.transporte import ErroTransporte
from app.transportes import reconciliacao as transportes
from lxml import etree
from sqlalchemy import event, func, select, update

from tests.apoio_origem import ORIGEM
from tests.contrato_v2_comum import (
    NS,
    NS_DSIG,
    cabecalho,
    pedido,
    prot_nfe,
    resposta_homologacao,
    ret_evento,
    situacao,
)
from tests.disputa import GravacaoConcorrente, gravar, remover, situacao_gravada
from tests.nfe_comum import retorno_nfe
from tests.test_contingencia_nfce import _emitir_offline, endpoints_nfce
from tests.test_contingencia_nfce import _pedido as _pedido_nfce
from tests.test_contingencia_nfe import _pedido as _pedido_nfe
from tests.test_contingencia_nfe import _status, endpoints
from tests.test_contrato_v2_reconsulta import (
    _consulta_cadastrada,
    _emitido,
    _evento_incerto,
    _incerto_com_protocolo,
)
from tests.test_nfe_consulta import CHAVE as CHAVE_CONSULTA
from tests.test_nfe_consulta import _documento, resposta_situacao
from tests.test_nfe_emissao_servico import _autorizada, _emitir, _retorno, certificado

__all__ = ["certificado", "endpoints", "endpoints_nfce"]

CHAVE_RECIBO = "52261211222333000181550010000000011000000011"
PROTOCOLO = "135260000000077"
#: Prova mínima: o que interessa aqui é que ela sobreviva, não o leiaute dela.
PROVA = (
    f'<nfeProc xmlns="{NS}"><protNFe><infProt><nProt>{PROTOCOLO}</nProt><cStat>150</cStat></infProt></protNFe>'
    "</nfeProc>"
)
AUTORIZADA = {"codigo_status": "AUTORIZADA", "protocolo": PROTOCOLO, "xml_autorizado": PROVA}
CANCELADA = {**AUTORIZADA, "codigo_status": "CANCELADA"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


class Transporte:
    """Roda `durante` no meio da chamada e devolve a resposta (ou levanta a falha) depois."""

    def __init__(self, durante, resposta) -> None:
        self._durante = durante
        self._resposta = resposta

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        await self._durante()
        if isinstance(self._resposta, Exception):
            raise self._resposta
        return self._resposta


def _envelopar(xml: bytes) -> bytes:
    return (
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + xml[xml.index(b"?>") + 2 :]
        + b"</soap:Body></soap:Envelope>"
    )


def _consulta(cstat: str) -> bytes:
    return _envelopar(
        resposta_situacao(cstat=cstat, protocolo="135260000000099" if cstat == "100" else None)
    )


async def _reconciliar(sessao, tenant_id, transporte):
    return await reconciliacao.reconciliar(
        sessao,
        tenant_id=tenant_id,
        chave=CHAVE_CONSULTA,
        transporte=transporte,
        url="https://homologacao.sefaz.invalida/nfe/ws",
        ambiente="2",
        origem=ORIGEM,
    )


# ------------------------------------------------------------------ reconciliar (consulta de situação)


@pytest.mark.parametrize("cstat", ["217", "100"])
async def test_autorizacao_gravada_durante_a_consulta_prevalece(
    sessao_db, tenant_id, cstat: str
) -> None:
    documento = await _documento(sessao_db, tenant_id)

    resultado = await _reconciliar(
        sessao_db,
        tenant_id,
        Transporte(lambda: gravar(documento.id, **AUTORIZADA), _consulta(cstat)),
    )

    assert await situacao_gravada(documento.id) == ("AUTORIZADA", PROTOCOLO, PROVA)
    # O resultado descreve a prova gravada, não a resposta atrasada.
    assert resultado.autorizada is True
    assert resultado.cstat == "150"
    assert resultado.protocolo == PROTOCOLO
    assert resultado.xml_autorizado == PROVA.encode()
    assert resultado.documento_id == documento.id


@pytest.mark.parametrize("gravado", [AUTORIZADA, CANCELADA], ids=["autorizada", "cancelada"])
async def test_consulta_espera_a_gravacao_em_andamento_e_nao_a_sobrescreve(
    sessao_db, tenant_id, gravado: dict
) -> None:
    documento = await _documento(sessao_db, tenant_id)
    async with GravacaoConcorrente() as outra:
        resultado = await _reconciliar(
            sessao_db,
            tenant_id,
            Transporte(lambda: outra.segurar(documento.id, **gravado), _consulta("217")),
        )

    assert await situacao_gravada(documento.id) == (gravado["codigo_status"], PROTOCOLO, PROVA)
    # A prova acompanha os dois casos; cancelada não é autorizada, e o código do cancelamento não é inventado.
    cancelada = gravado is CANCELADA
    assert (resultado.autorizada, resultado.cancelada) == (not cancelada, cancelada)
    assert resultado.cstat == ("" if cancelada else "150")
    assert (resultado.protocolo, resultado.xml_autorizado) == (PROTOCOLO, PROVA.encode())


async def test_documento_removido_durante_a_consulta_e_nao_encontrado(sessao_db, tenant_id) -> None:
    documento = await _documento(sessao_db, tenant_id)

    with pytest.raises(reconciliacao.DocumentoNaoEncontrado):
        await _reconciliar(
            sessao_db, tenant_id, Transporte(lambda: remover(documento.id), _consulta("217"))
        )

    await sessao_db.rollback()
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


async def test_chave_que_passou_a_outro_documento_nao_recebe_a_resposta(
    sessao_db, tenant_id
) -> None:
    """Reemissão no mesmo número: a chave vai para o documento novo e a consulta antiga não é sobre ele."""
    antigo_id = (await _documento(sessao_db, tenant_id)).id
    novos: list[uuid.UUID] = []

    async def substituir() -> None:
        await gravar(antigo_id, chave=None)
        async with obter_sessionmaker()() as outra:
            novos.append((await _documento(outra, tenant_id)).id)

    with pytest.raises(reconciliacao.DocumentoNaoEncontrado):
        await _reconciliar(sessao_db, tenant_id, Transporte(substituir, _consulta("217")))

    await sessao_db.rollback()
    assert (await situacao_gravada(novos[0]))[0] == "SEM_CONF"
    assert (await situacao_gravada(antigo_id))[0] == "SEM_CONF"


@pytest.mark.parametrize(
    ("xml", "codigo_status", "esperado"),
    [
        (PROVA, "AUTORIZADA", "150"),
        (PROVA.replace(NS, "http://www.portalfiscal.inf.br/mdfe"), "CANCELADA", "150"),
        ("<nfeProc/>", "AUTORIZADA", ""),
        (None, "CANCELADA", ""),
        (None, "100", "100"),
        (None, None, ""),
    ],
)
def test_cstat_da_prova_vem_do_protocolo_e_nunca_e_rotulo_interno(
    xml, codigo_status, esperado
) -> None:
    documento = FiscalDocument(xml_autorizado=xml, codigo_status=codigo_status)
    assert reconciliacao.cstat_da_prova(documento) == esperado


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_rotas_devolvem_a_autorizacao_que_venceu_e_404_para_o_removido(
    cliente, tenant_pronto, transporte_falso, endpoints_nfce, sessao_db, modelo: str
) -> None:
    await _consulta_cadastrada(sessao_db)
    chave = CHAVE_RECIBO if modelo == "nfe" else CHAVE_RECIBO[:20] + "65" + CHAVE_RECIBO[22:]
    documento = FiscalDocument(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        tipo_documento=modelo,
        ambiente="homologacao",
        chave=chave,
        codigo_status="SEM_CONF",
        xml_assinado="<NFe/>",
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    rota = f"/v1/{modelo}/{chave}/reconciliar?uf=GO"

    async def autoriza_no_meio(*, url, corpo, timeout_s):
        await gravar(documento.id, **AUTORIZADA)
        return situacao(chave, cstat="217")

    transporte_falso["impl"] = autoriza_no_meio
    venceu = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert venceu.status_code == 200, venceu.text
    assert venceu.json()["documento_autorizado"] is True
    assert venceu.json()["protocolo"] == PROTOCOLO and venceu.json()["cstat"] == "150"

    await gravar(documento.id, codigo_status="SEM_CONF", protocolo=None, xml_autorizado=None)
    contadas = dict(metricas.emissoes())

    async def cancela_no_meio(*, url, corpo, timeout_s):
        await gravar(documento.id, **CANCELADA, mensagem_status="Evento registrado")
        return situacao(chave, cstat="217")

    transporte_falso["impl"] = cancela_no_meio
    cancelada = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert cancelada.status_code == 200, cancelada.text
    assert cancelada.json() == {
        "chave": chave,
        "cstat": "",
        "motivo": "Evento registrado",
        "autorizada": False,
        "protocolo": PROTOCOLO,
        "xml_autorizado": PROVA,
        "documento_autorizado": False,
    }
    assert metricas.emissoes() == contadas, "cancelada não conta como rejeição nem autorização"
    auditadas = await sessao_db.scalars(
        select(AuditoriaEvento.resultado).where(AuditoriaEvento.acao == f"{modelo}.reconciliar")
    )
    assert sorted(auditadas) == ["autorizada", "cancelada"]

    await gravar(documento.id, codigo_status="SEM_CONF", protocolo=None, xml_autorizado=None)

    async def remove_no_meio(*, url, corpo, timeout_s):
        await remover(documento.id)
        return situacao(chave, cstat="217")

    transporte_falso["impl"] = remove_no_meio
    removido = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert removido.status_code == 404, removido.text
    assert removido.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


# ------------------------------------------------------------------ recibo do lote


def _lote(*itens: ResultadoPorChave) -> ResultadoRecibo:
    return ResultadoRecibo(
        recibo="521000000000001", cstat="104", motivo="Lote processado", resultados=itens
    )


def _item(chave: str, cstat: str, protocolo_xml: bytes | None = None) -> ResultadoPorChave:
    return ResultadoPorChave(
        chave=chave,
        cstat=cstat,
        motivo="Motivo",
        protocolo=PROTOCOLO if protocolo_xml else None,
        protocolo_xml=protocolo_xml,
    )


async def test_recibo_espera_a_autorizacao_em_andamento_e_nao_a_sobrescreve(
    sessao_db, tenant_id
) -> None:
    documento = await _documento(sessao_db, tenant_id, chave=CHAVE_RECIBO)
    async with GravacaoConcorrente() as outra:
        await outra.segurar(documento.id, **AUTORIZADA)
        atualizados = await reconciliacao.aplicar_recibo(
            sessao_db, tenant_id=tenant_id, resultado=_lote(_item(CHAVE_RECIBO, "204"))
        )

    assert atualizados == []
    assert await situacao_gravada(documento.id) == ("AUTORIZADA", PROTOCOLO, PROVA)


async def test_recibo_com_a_chave_repetida_mantem_a_autorizacao_do_primeiro_item(
    sessao_db, tenant_id, monkeypatch
) -> None:
    """A releitura do segundo item não pode descartar a autorização ainda não gravada do primeiro."""
    documento = await _documento(sessao_db, tenant_id, chave=CHAVE_RECIBO)
    monkeypatch.setattr(
        reconciliacao,
        "verificar_nfeproc",
        lambda candidato, **_kwargs: SimpleNamespace(xml_original=candidato),
    )
    autorizada = _item(CHAVE_RECIBO, "100", f'<protNFe xmlns="{NS}"/>'.encode())

    atualizados = await reconciliacao.aplicar_recibo(
        sessao_db, tenant_id=tenant_id, resultado=_lote(autorizada, _item(CHAVE_RECIBO, "204"))
    )

    assert atualizados == [documento.id]
    status, protocolo, xml = await situacao_gravada(documento.id)
    assert (status, protocolo) == ("AUTORIZADA", PROTOCOLO) and xml is not None


async def test_recibo_trava_os_documentos_sempre_na_ordem_da_chave(
    sessao_db, tenant_id, monkeypatch
) -> None:
    """Dois recibos com as mesmas notas em ordem trocada travariam um ao outro (deadlock)."""
    segunda = CHAVE_RECIBO[:-1] + "2"
    for chave in (CHAVE_RECIBO, segunda):
        await _documento(sessao_db, tenant_id, chave=chave)
    ordem: list[str] = []
    original = reconciliacao.modelo_da_chave
    monkeypatch.setattr(
        reconciliacao, "modelo_da_chave", lambda chave: ordem.append(chave) or original(chave)
    )

    await reconciliacao.aplicar_recibo(
        sessao_db,
        tenant_id=tenant_id,
        resultado=_lote(_item(segunda, "204"), _item(CHAVE_RECIBO, "204")),
    )

    assert ordem == [CHAVE_RECIBO, segunda]


# ------------------------------------------------------------------ CT-e, CT-e OS e MDF-e


@pytest.mark.parametrize("tipo", ["cte", "cteos", "mdfe"])
async def test_consulta_de_transporte_nao_degrada_autorizacao_em_andamento(
    sessao_db, tenant_id, tipo: str
) -> None:
    documento = FiscalDocument(
        tenant_id=tenant_id, tipo_documento=tipo, chave="5" * 44, xml_assinado="<signed />"
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    documento_id = documento.id

    async with GravacaoConcorrente() as outra:
        await outra.segurar(documento_id, **AUTORIZADA)
        with pytest.raises(transportes.RetornoInconsistente, match="não pode ser degradado"):
            await transportes.aplicar_retorno(
                sessao_db,
                tenant_id=tenant_id,
                tipo_documento=tipo,
                chave="5" * 44,
                ambiente="2",
                retorno=SimpleNamespace(chave="5" * 44, cstat="217", autorizada=False),
                montar_proc=lambda *_: pytest.fail("rejeição não monta prova"),
                validar_proc=lambda _: pytest.fail("rejeição não valida prova"),
                origem=ORIGEM,
            )
        await sessao_db.rollback()

    assert await situacao_gravada(documento_id) == ("AUTORIZADA", PROTOCOLO, PROVA)


# ------------------------------------------------------------------ emissão da NF-e


async def _unico_documento() -> uuid.UUID:
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(FiscalDocument.id))).one()


@pytest.mark.parametrize("recibo", [None, "521000000000009"], ids=["sem_recibo", "com_recibo"])
@pytest.mark.parametrize("gravado", [AUTORIZADA, CANCELADA], ids=["autorizada", "cancelada"])
async def test_resposta_atrasada_da_emissao_nao_degrada_o_documento(
    sessao_db, tenant_id, certificado, gravado: dict, recibo: str | None
) -> None:
    async with GravacaoConcorrente() as outra:

        async def durante() -> None:
            await outra.segurar(
                await _unico_documento(), **gravado, recibo=recibo, mensagem_status="Motivo gravado"
            )

        resultado = await _emitir(
            sessao_db,
            tenant_id,
            certificado,
            Transporte(
                durante,
                _retorno(
                    "<cStat>105</cStat><xMotivo>Lote em processamento</xMotivo>"
                    "<infRec><nRec>521000000000001</nRec></infRec>"
                ),
            ),
        )
        await sessao_db.commit()

    assert await situacao_gravada(resultado.documento_id) == (
        gravado["codigo_status"],
        PROTOCOLO,
        PROVA,
    )
    cancelada = gravado is CANCELADA
    assert (resultado.autorizada, resultado.cancelada) == (not cancelada, cancelada)
    assert (resultado.cstat, resultado.protocolo) == ("" if cancelada else "150", PROTOCOLO)
    assert resultado.xml_autorizado == PROVA.encode()
    # Recibo e motivo também são os gravados, nunca os do envio atrasado.
    assert (resultado.recibo, resultado.motivo) == (recibo, "Motivo gravado")


async def test_queda_da_emissao_nao_troca_autorizacao_por_sem_conf(
    sessao_db, tenant_id, certificado
) -> None:
    async with GravacaoConcorrente() as outra:

        async def durante() -> None:
            await outra.segurar(await _unico_documento(), **AUTORIZADA)

        # A falha continua subindo: quem emitiu não recebeu resposta e tem de consultar.
        with pytest.raises(ErroTransporte):
            await _emitir(
                sessao_db, tenant_id, certificado, Transporte(durante, TimeoutError("sem resposta"))
            )

    assert await situacao_gravada(await _unico_documento()) == ("AUTORIZADA", PROTOCOLO, PROVA)


async def test_documento_removido_durante_a_emissao_nao_e_recriado(
    sessao_db, tenant_id, certificado
) -> None:
    async def durante() -> None:
        await remover(await _unico_documento())

    with pytest.raises(ErroDeCliente) as recusa:
        await _emitir(sessao_db, tenant_id, certificado, Transporte(durante, _autorizada("5" * 44)))
    assert recusa.value.codigo is CodigoErro.DOCUMENTO_NAO_ENCONTRADO
    await sessao_db.rollback()

    with pytest.raises(ErroTransporte):
        await _emitir(
            sessao_db, tenant_id, certificado, Transporte(durante, TimeoutError("sem resposta"))
        )
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


# ------------------------------------------------------------------ transmissão da contingência


@pytest.mark.parametrize("queda", [False, True], ids=["rejeicao", "queda"])
async def test_transmissao_da_contingencia_nao_degrada_a_autorizacao_concorrente(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db, queda: bool
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    documento_id = await _unico_documento()

    async with GravacaoConcorrente() as outra:

        async def sefaz(*, url, corpo, timeout_s):
            await outra.segurar(documento_id, **AUTORIZADA)
            if queda:
                raise TimeoutError("sem resposta")
            return retorno_nfe("<cStat>539</cStat><xMotivo>Duplicidade de NF-e</xMotivo>")

        transporte_falso["impl"] = sefaz
        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
        )

    assert await situacao_gravada(documento_id) == ("AUTORIZADA", PROTOCOLO, PROVA)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["autorizado"] is True and corpo["ja_autorizado"] is True
    assert corpo["protocolo"] == PROTOCOLO
    assert corpo["contingencia"]["status"] == "autorizada"


# ------------------------------------------------------------------ contrato v2


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
@pytest.mark.parametrize("queda", [False, True], ids=["resposta", "queda"])
async def test_v2_emissao_atrasada_nao_muda_o_estado_que_a_reconsulta_fechou(
    cliente, tenant_pronto, transporte_falso, sessao_db, queda: bool, final: str
) -> None:
    """A reconsulta autoriza (e a nota pode até ser cancelada) enquanto a emissão original espera a SEFAZ."""
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    corpo = pedido(ambiente="homologacao")
    rota = f"/v2/nfe/documentos/{corpo['referencia']}"
    avisos: list[int] = []

    async def contar_avisos() -> int:
        async with obter_sessionmaker()() as outra:
            return await outra.scalar(
                select(func.count())
                .select_from(WebhookDelivery)
                .where(WebhookDelivery.tipo_evento == "documento.estado_alterado")
            )

    async def sefaz(*, url, corpo: bytes, timeout_s):
        enviada = etree.fromstring(corpo, PARSER_SEGURO)
        if b"consSitNFe" in corpo:
            chave = enviada.findtext(f".//{{{NS}}}chNFe")
            async with obter_sessionmaker()() as outra:
                xml = await outra.scalar(select(FiscalDocument.xml_assinado))
            digest = etree.fromstring(xml.encode()).findtext(f".//{{{NS_DSIG}}}DigestValue")
            return situacao(chave, protocolo=prot_nfe(chave, digest))
        reconsulta = await cliente.post(f"{rota}/reconsultar", headers=cab)
        assert reconsulta.json()["estado"] == "autorizado", reconsulta.text
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(DocumentoV2).values(estado=final))
            await outra.commit()
        avisos.append(await contar_avisos())
        if queda:
            raise TimeoutError("sem resposta")
        return resposta_homologacao(corpo)

    transporte_falso["impl"] = sefaz
    resposta = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))

    assert resposta.status_code == (504 if queda else 201), resposta.text
    atual = (await cliente.get(rota, headers=cab)).json()
    assert atual["estado"] == final
    assert atual["prova"]["nProt"] == "152260000000001"
    assert avisos == [await contar_avisos()], "estado que não mudou não gera aviso"


async def test_v2_emissao_espera_a_reconsulta_que_esta_gravando_o_estado(
    cliente, tenant_pronto, transporte_falso
) -> None:
    cab = tenant_pronto["cabecalho"]
    corpo = pedido(ambiente="homologacao")
    async with GravacaoConcorrente() as outra:

        async def cai(*, url, corpo, timeout_s):
            await gravar(await _unico_documento(), **AUTORIZADA)
            async with obter_sessionmaker()() as leitura:
                registro_id = (await leitura.scalars(select(DocumentoV2.id))).one()
            await outra.segurar(registro_id, DocumentoV2, estado="autorizado")
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo)
        )

    assert resposta.status_code == 504, resposta.text
    atual = await cliente.get(f"/v2/nfe/documentos/{corpo['referencia']}", headers=cab)
    assert atual.json()["estado"] == "autorizado"


async def test_v2_reconsulta_de_documento_removido_no_meio_e_404(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    corpo = pedido(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    emissao = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    assert emissao.status_code == 504

    async def remove(*, url, corpo, timeout_s):
        chave = etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe")
        await remover(await _unico_documento())
        return situacao(chave, cstat="217")

    transporte_falso["impl"] = remove
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=cab
    )
    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


@pytest.mark.parametrize("rotulo", ["AUTORIZADA", "CANCELADA"])
@pytest.mark.parametrize(
    ("tipo", "modelo", "tp_emis", "ns"),
    [
        ("nfe", "55", "4", NS),
        ("nfce", "65", "9", NS),
        ("mdfe", "58", "2", "http://www.portalfiscal.inf.br/mdfe"),
    ],
)
async def test_contingencia_ja_autorizada_devolve_o_cstat_do_protocolo(
    cliente, tenant_pronto, sessao_db, tipo: str, modelo: str, tp_emis: str, ns: str, rotulo: str
) -> None:
    chave = CHAVE_RECIBO[:20] + modelo + CHAVE_RECIBO[22:]
    documento = FiscalDocument(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        tipo_documento=tipo,
        ambiente="homologacao",
        chave=chave,
        xml_assinado="<doc/>",
        protocolo=PROTOCOLO,
        codigo_status=rotulo,
        xml_autorizado=PROVA.replace(NS, ns),
    )
    sessao_db.add(documento)
    await sessao_db.flush()
    contingencia.registrar(
        sessao_db,
        documento=documento,
        modelo=modelo,
        tp_emis=tp_emis,
        uf="GO",
        ambiente="2",
        emitido_em=datetime(2026, 12, 1, 12, tzinfo=UTC),
    )
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["ja_autorizado"] is True
    # Cancelada sai com cStat vazio, como na emissão: o 150 do protocolo faria parecer válida.
    assert resposta.json()["cstat"] == ("" if rotulo == "CANCELADA" else "150")


# ------------------------------------------------------------------ contrato v2: reconsulta atrasada


async def _registro_v2() -> tuple[uuid.UUID, str, int, dict | None]:
    async with obter_sessionmaker()() as outra:
        linha = (await outra.scalars(select(DocumentoV2))).one()
        return linha.id, linha.estado, linha.sequencia_aviso, linha.rejeicao


async def _v2_incerto(cliente, tenant_pronto, transporte_falso) -> str:
    """Emissão sem resposta: registro em `situacao_incerta`. Devolve a rota do documento."""
    corpo = pedido(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 504, resposta.text
    return f"/v2/nfe/documentos/{corpo['referencia']}"


async def _prova_completa(nprot: str) -> str:
    """`nfeProc` com prova completa do único documento gravado."""
    async with obter_sessionmaker()() as outra:
        documento = (await outra.scalars(select(FiscalDocument))).one()
    digest = etree.fromstring(documento.xml_assinado.encode()).findtext(
        f".//{{{NS_DSIG}}}DigestValue"
    )
    protocolo = prot_nfe(documento.chave, digest, nprot=nprot).replace(
        "<protNFe ", f'<protNFe xmlns="{NS}" ', 1
    )
    return reconciliacao.montar_procnfe(
        documento.xml_assinado.encode(), protocolo.encode()
    ).decode()


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
async def test_v2_reconsulta_atrasada_nao_muda_o_registro_fechado(
    cliente, tenant_pronto, transporte_falso, sessao_db, final: str
) -> None:
    """Emissão fecha o registro, o cliente cancela e só então a resposta da reconsulta é gravada."""
    await _consulta_cadastrada(sessao_db)
    rota = await _v2_incerto(cliente, tenant_pronto, transporte_falso)
    registro_id, _, avisos, _ = await _registro_v2()
    prova = await _prova_completa("152260000000009")
    documento_id = await _unico_documento()

    async with GravacaoConcorrente() as outra:

        async def consulta(*, url, corpo, timeout_s):
            chave = etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe")
            await gravar(
                documento_id,
                codigo_status="100",
                protocolo="152260000000009",
                xml_autorizado=prova,
            )
            await outra.segurar(registro_id, DocumentoV2, estado=final, rejeicao={"cStat": "x"})
            return situacao(chave, cstat="217")

        transporte_falso["impl"] = consulta
        resposta = await cliente.post(f"{rota}/reconsultar", headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == final
    # Nem estado, nem rejeição, nem aviso.
    assert await _registro_v2() == (registro_id, final, avisos, {"cStat": "x"})


@pytest.mark.parametrize(
    ("no_envio", "na_resposta"),
    [("processando", "situacao_incerta"), ("situacao_incerta", "rejeitado")],
)
async def test_v2_217_nao_libera_a_referencia_se_a_emissao_terminou_no_meio(
    cliente, tenant_pronto, transporte_falso, sessao_db, no_envio: str, na_resposta: str
) -> None:
    """O 217 vale pelo estado de quando a pergunta saiu: com a emissão em curso ele não prova nada."""
    await _consulta_cadastrada(sessao_db)
    rota = await _v2_incerto(cliente, tenant_pronto, transporte_falso)
    registro_id, *_ = await _registro_v2()
    await gravar(registro_id, DocumentoV2, estado=no_envio)

    async def consulta(*, url, corpo, timeout_s):
        await gravar(registro_id, DocumentoV2, estado=na_resposta)
        return situacao(etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe"), cstat="217")

    transporte_falso["impl"] = consulta
    resposta = await cliente.post(f"{rota}/reconsultar", headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert (await _registro_v2())[1] == na_resposta


async def _prova_da_consulta(corpo: bytes, nprot: str) -> bytes:
    chave = etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe")
    async with obter_sessionmaker()() as outra:
        xml = (await outra.scalars(select(FiscalDocument.xml_assinado))).one()
    digest = etree.fromstring(xml.encode()).findtext(f".//{{{NS_DSIG}}}DigestValue")
    return situacao(chave, protocolo=prot_nfe(chave, digest, nprot=nprot))


async def test_v2_completar_prova_nao_reabre_registro_cancelado(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    corpo, _ = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    registro_id, _, avisos, _ = await _registro_v2()

    async with GravacaoConcorrente() as outra:

        async def consulta(*, url, corpo, timeout_s):
            await outra.segurar(registro_id, DocumentoV2, estado="cancelado")
            return await _prova_da_consulta(corpo, "152260000000003")

        transporte_falso["impl"] = consulta
        resposta = await cliente.post(
            f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar",
            headers=tenant_pronto["cabecalho"],
        )

    assert resposta.status_code == 200, resposta.text
    assert (await _registro_v2())[1:3] == ("cancelado", avisos)


async def test_v2_completar_prova_nao_troca_prova_completa_gravada_no_meio(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    corpo, _ = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    prova = await _prova_completa("152260000000009")
    documento_id = await _unico_documento()

    async with GravacaoConcorrente() as outra:

        async def consulta(*, url, corpo, timeout_s):
            await outra.segurar(documento_id, protocolo="152260000000009", xml_autorizado=prova)
            return await _prova_da_consulta(corpo, "152260000000003")

        transporte_falso["impl"] = consulta
        resposta = await cliente.post(
            f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar",
            headers=tenant_pronto["cabecalho"],
        )

    assert (await situacao_gravada(documento_id))[1:] == ("152260000000009", prova)
    assert resposta.json()["estado"] == "autorizado"
    assert resposta.json()["prova"]["nProt"] == "152260000000009"


async def test_v2_completar_prova_de_documento_removido_e_404(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    corpo, _ = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)

    async def consulta(*, url, corpo, timeout_s):
        resposta = await _prova_da_consulta(corpo, "152260000000003")
        await remover(await _unico_documento())
        return resposta

    transporte_falso["impl"] = consulta
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
async def test_v2_rejeicao_atrasada_nao_entra_em_registro_fechado(
    cliente, tenant_pronto, transporte_falso, final: str
) -> None:
    corpo = pedido(ambiente="homologacao")

    async def rejeita(*, url, corpo, timeout_s):
        registro_id, *_ = await _registro_v2()
        await gravar(registro_id, DocumentoV2, estado=final)
        return retorno_nfe("<cStat>225</cStat><xMotivo>Falha no Schema XML</xMotivo>")

    transporte_falso["impl"] = rejeita
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        json=corpo,
        headers=cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == final and resposta.json()["rejeicao"] is None
    assert (await _registro_v2())[3] is None


async def test_v2_cancelamento_reconsultado_trava_documento_antes_do_registro(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """Mesma ordem da emissão e da reconsulta (documento, depois registro): a inversa permite deadlock."""
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    evento, enviado = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)

    async def consulta(*, url, corpo, timeout_s):
        prova = enviado + ret_evento(chave, nprot="135260000000011")
        return situacao(chave, eventos=(prova,))

    transporte_falso["impl"] = consulta
    ordem: list[str] = []

    def observar(_conexao, _cursor, comando: str, *_resto) -> None:
        if comando.startswith(("UPDATE fiscal_documents", "UPDATE documentos_v2")):
            ordem.append(comando.split()[1])

    motor = obter_engine().sync_engine
    event.listen(motor, "before_cursor_execute", observar)
    try:
        resposta = await cliente.post(
            f"/v2/nfe/documentos/{ref}/eventos/{evento['idempotencia']}/reconsultar", headers=cab
        )
    finally:
        event.remove(motor, "before_cursor_execute", observar)

    assert resposta.json()["estado"] == "registrado", resposta.text
    assert ordem[0] == "fiscal_documents" and "documentos_v2" in ordem


# ------------------------------------------------------------------ transporte rejeitado com protocolo


@pytest.mark.parametrize("tipo", ["cte", "cteos", "mdfe"])
@pytest.mark.parametrize(
    ("cstat", "protocolo", "esperado"),
    [
        ("217", None, ("217", "135260000000011", None)),
        ("100", PROTOCOLO, ("AUTORIZADA", PROTOCOLO, "<signed /><prot />")),
    ],
    ids=["outra_rejeicao", "autorizacao"],
)
async def test_transporte_rejeitado_com_protocolo_e_atualizado_pela_consulta(
    sessao_db, tenant_id, tipo: str, cstat: str, protocolo: str | None, esperado: tuple
) -> None:
    """A rejeição pode trazer `nProt`: protocolo sem XML não é autorização e não trava o documento."""
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        xml_assinado="<signed />",
        codigo_status="539",
        protocolo="135260000000011",
    )
    sessao_db.add(documento)
    await sessao_db.commit()

    resultado = await transportes.aplicar_retorno(
        sessao_db,
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        ambiente="2",
        retorno=SimpleNamespace(
            chave="5" * 44,
            cstat=cstat,
            autorizada=protocolo is not None,
            protocolo=protocolo,
            protocolo_xml=b"<prot />",
        ),
        montar_proc=lambda assinado, prova: assinado + prova,
        validar_proc=lambda _: None,
        origem=ORIGEM,
    )

    assert (resultado.autorizada, resultado.protocolo) == (protocolo is not None, protocolo)
    assert await situacao_gravada(documento.id) == esperado


# ------------------------------------------------------------------ cancelada durante a emissão


@pytest.mark.parametrize("via", ["nfe", "svc", "nfce"])
async def test_emissao_de_nota_cancelada_no_meio_nao_sai_como_autorizada_nem_rejeitada(
    cliente, tenant_pronto, endpoints, endpoints_nfce, transporte_falso, sessao_db, via: str
) -> None:
    corpo = {"nfe": _pedido_nfe(), "svc": _pedido_nfe("7"), "nfce": _pedido_nfce()}[via]
    contadas = dict(metricas.emissoes())

    async def sefaz(*, url, corpo, timeout_s):
        if b"consStatServ" in corpo:
            return _status()
        await gravar(await _unico_documento(), **CANCELADA, mensagem_status="Evento registrado")
        return retorno_nfe("<cStat>204</cStat><xMotivo>Duplicidade</xMotivo>")

    transporte_falso["impl"] = sefaz
    resposta = await cliente.post(
        f"/v1/{'nfce' if via == 'nfce' else 'nfe'}/emitir",
        json=corpo,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": f"cancelada-{via}"},
    )

    assert resposta.status_code == 201, resposta.text
    dados = resposta.json()
    assert (dados["autorizada"], dados["cstat"]) == (False, "")
    assert (dados["protocolo"], dados["motivo"]) == (PROTOCOLO, "Evento registrado")
    # O contrato da emissão só entrega o procNFe de nota autorizada.
    assert dados["xml_autorizado"] is None
    assert metricas.emissoes() == contadas
    assert await situacao_gravada(await _unico_documento()) == ("CANCELADA", PROTOCOLO, PROVA)
    assert await sessao_db.scalar(select(Invoice.status)) is StatusFatura.CANCELADA
    assert (
        await sessao_db.scalar(
            select(AuditoriaEvento.resultado).where(AuditoriaEvento.acao.like("%.emitir"))
        )
        == "cancelada"
    )
    if via == "svc":
        # A contingência terminou: a SVC autorizou, e a nota cancelada não é rejeitada.
        linha = (await sessao_db.scalars(select(DocumentoContingencia))).one()
        assert (linha.status, linha.ultimo_cstat) == ("autorizada", None)


@pytest.mark.parametrize("completa", [True, False], ids=["prova_completa", "prova_incompleta"])
@pytest.mark.parametrize("via", ["emissao", "reconsulta", "completar_prova"])
async def test_v2_nota_cancelada_no_meio_fica_cancelada_e_nao_rejeitada(
    cliente, tenant_pronto, transporte_falso, sessao_db, via: str, completa: bool
) -> None:
    """Cancelada por fora do v2 (rota v1) com o registro ainda aberto: rejeitada liberaria a referência."""
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]

    async def cancelar() -> None:
        prova = await _prova_completa(PROTOCOLO) if completa else PROVA
        await gravar(
            await _unico_documento(),
            codigo_status="CANCELADA",
            protocolo=PROTOCOLO,
            xml_autorizado=prova,
        )

    async def sefaz(*, url, corpo, timeout_s):
        await cancelar()
        if b"consSitNFe" in corpo:
            return situacao(etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe"), cstat="217")
        return retorno_nfe("<cStat>225</cStat><xMotivo>Falha no Schema XML</xMotivo>")

    if via == "emissao":
        corpo = pedido(ambiente="homologacao")
        transporte_falso["impl"] = sefaz
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo)
        )
    else:
        rota = await _v2_incerto(cliente, tenant_pronto, transporte_falso)
        if via == "completar_prova":
            await gravar(await _unico_documento(), protocolo=PROTOCOLO, xml_autorizado=PROVA)
        transporte_falso["impl"] = sefaz
        resposta = await cliente.post(f"{rota}/reconsultar", headers=cab)

    assert resposta.status_code in (200, 201), resposta.text
    assert resposta.json()["estado"] == ("cancelado" if completa else "situacao_incerta")
    assert resposta.json()["rejeicao"] is None
