"""Resposta atrasada da SEFAZ não degrada o que outra transação gravou enquanto a rede respondia.

Cada teste usa duas sessões reais no PostgreSQL e transporte simulado: durante a chamada, a outra sessão grava a
autorização (ou o cancelamento, ou apaga o documento) e só então a resposta chega a quem esperava.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.contrato_v2.prova import PARSER_SEGURO
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.ops import WebhookDelivery
from app.db.session import obter_sessionmaker
from app.nfe import reconciliacao
from app.nfe.recibo import ResultadoPorChave, ResultadoRecibo
from app.nfe.transporte import ErroTransporte
from app.transportes import reconciliacao as transportes
from lxml import etree
from sqlalchemy import func, select, update

from tests.contrato_v2_comum import (
    NS,
    NS_DSIG,
    cabecalho,
    pedido,
    prot_nfe,
    resposta_homologacao,
    situacao,
)
from tests.disputa import GravacaoConcorrente, gravar, remover, situacao_gravada
from tests.nfe_comum import retorno_nfe
from tests.test_contingencia_nfce import _emitir_offline, endpoints_nfce
from tests.test_contrato_v2_reconsulta import _consulta_cadastrada
from tests.test_nfe_consulta import CHAVE as CHAVE_CONSULTA
from tests.test_nfe_consulta import _documento, resposta_situacao
from tests.test_nfe_emissao_servico import _autorizada, _emitir, _retorno, certificado

__all__ = ["certificado", "endpoints_nfce"]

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
    assert resultado.autorizada is True and resultado.protocolo == PROTOCOLO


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
        ("<nfeProc/>", "AUTORIZADA", "AUTORIZADA"),
        (None, "100", "100"),
        (None, None, ""),
    ],
)
def test_cstat_da_prova_vem_do_protocolo_e_so_na_falta_dele_do_rotulo(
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
                retorno=SimpleNamespace(chave="5" * 44, cstat="217", autorizada=False),
                montar_proc=lambda *_: pytest.fail("rejeição não monta prova"),
                validar_proc=lambda _: pytest.fail("rejeição não valida prova"),
            )
        await sessao_db.rollback()

    assert await situacao_gravada(documento_id) == ("AUTORIZADA", PROTOCOLO, PROVA)


# ------------------------------------------------------------------ emissão da NF-e


async def _unico_documento() -> uuid.UUID:
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(FiscalDocument.id))).one()


@pytest.mark.parametrize("gravado", [AUTORIZADA, CANCELADA], ids=["autorizada", "cancelada"])
async def test_rejeicao_atrasada_da_emissao_nao_degrada_o_documento(
    sessao_db, tenant_id, certificado, gravado: dict
) -> None:
    async with GravacaoConcorrente() as outra:

        async def durante() -> None:
            await outra.segurar(await _unico_documento(), **gravado)

        resultado = await _emitir(
            sessao_db,
            tenant_id,
            certificado,
            Transporte(durante, _retorno("<cStat>204</cStat><xMotivo>Duplicidade</xMotivo>")),
        )
        await sessao_db.commit()

    assert await situacao_gravada(resultado.documento_id) == (
        gravado["codigo_status"],
        PROTOCOLO,
        PROVA,
    )
    assert resultado.autorizada is True
    assert (resultado.cstat, resultado.protocolo) == ("150", PROTOCOLO)
    assert resultado.xml_autorizado == PROVA.encode()
    assert resultado.motivo is None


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
