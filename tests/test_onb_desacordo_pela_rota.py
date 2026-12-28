"""ONB-142 e ONB-151, a parte do tomador: desacordo (610110) e cancelamento dele (610111) por `/v2/recebidos`.

Rota HTTP e PostgreSQL reais, autorizador de mentira que lê o evento enviado e responde sobre ele. O registro comum
(prazo de 45 dias, 866, certificado, sequência) tem os testes dele em `tests/test_cte_evento_tomador.py`; aqui se prova o
que o contrato v2 acrescenta: `idempotencia`, estado com prova, reconsulta, XML por rota e o CT-e Simplificado.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v2 import recebidos as rota
from app.certificates.cofre import ErroCertificado
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import registro_padrao
from app.cte import evento_tomador as tomador
from app.cte.evento_retorno import SCHEMA_PROC, montar_proc
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido, PedidoEventoRecebido
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import envelhecer_envios
from tests.cteos_comum import NS, envelope, ret_evento
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import CNPJ_INTERESSADO
from tests.recebidos_comum import chave as chave_nfe
from tests.recebidos_cte_comum import cte_proc, ctesimp_proc
from tests.test_cte_evento_tomador import CHAVES, evento_enviado, receber, tenant
from tests.test_cte_evento_tomador import endpoints as endpoints_de_evento
from tests.trava_controlada import controlar_trava

__all__ = ["endpoints_de_evento", "tenant"]

CHAVE = CHAVES["cte"]
OBSERVACAO = "A MERCADORIA NAO FOI ENTREGUE NO PRAZO"
PROTOCOLO = "152260000000077"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault><soap:Code>'
    b"<soap:Value>soap:Receiver</soap:Value></soap:Code></soap:Fault></soap:Body></soap:Envelope>"
)
FAMILIAS = pytest.mark.parametrize("familia", ["cte", "cteos"])


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db, endpoints_de_evento) -> None:
    for modelo in ("57", "67"):
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.CTE_CONSULTA_PROTOCOLO,
                url=f"https://cte-homologacao.svrs.invalido/ws/Consulta{modelo}",
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


class _Sefaz:
    """Autorizador de mentira: guarda o que chegou e responde sobre o evento recebido."""

    def __init__(self) -> None:
        self.eventos: list[bytes] = []
        self.consultas = 0
        #: `cStat` do próximo evento, uma exceção ou um corpo pronto.
        self.cstat: str | Exception | bytes = "135"
        self.consulta: str | Exception | bytes = ""
        #: Roda uma vez, com a primeira consulta na rede.
        self.no_meio: Callable[[], Awaitable[object]] | None = None
        #: O mesmo, com o próximo evento na rede.
        self.no_envio: Callable[[], Awaitable[object]] | None = None

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if "Consulta" in url:
            self.consultas += 1
            if self.no_meio is not None:
                no_meio, self.no_meio = self.no_meio, None
                await no_meio()
            resposta: str | Exception | bytes = self.consulta
            if isinstance(resposta, str):
                return envelope(resposta, resultado="cteConsultaCTResult", servico="CTeConsultaV4")
        else:
            self.eventos.append(corpo)
            if self.no_envio is not None:
                no_envio, self.no_envio = self.no_envio, None
                await no_envio()
            resposta = self.cstat
            if isinstance(resposta, str):
                return retorno(corpo, resposta)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


def retorno(corpo: bytes, cstat: str, *, soap: bool = True) -> bytes:
    evento = evento_enviado(corpo)
    return ret_evento(
        cstat,
        tipo=evento.findtext(f".//{{{NS}}}tpEvento") or "",
        sequencia=int(evento.findtext(f".//{{{NS}}}nSeqEvento") or "0"),
        chave=evento.findtext(f".//{{{NS}}}chCTe") or "",
        protocolo=PROTOCOLO if cstat == "135" else None,
        soap=soap,
    )


def situacao(chave: str, *eventos: bytes) -> str:
    """`retConsSitCTe` do CT-e autorizado, com os `procEventoCTe` dos eventos dados (GR09)."""
    procs = "".join(
        etree.tostring(
            etree.fromstring(
                montar_proc(
                    etree.tostring(evento_enviado(corpo)), retorno(corpo, "135", soap=False)
                )
            )
        ).decode()
        for corpo in eventos
    )
    return (
        f'<retConsSitCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        "<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo><cUF>52</cUF>"
        '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{chave}</chCTe><dhRecbto>2026-12-01T10:00:05-03:00</dhRecbto><nProt>135260000000001</nProt>"
        "<digVal>YWJjZA==</digVal><cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo>"
        f"</infProt></protCTe>{procs}</retConsSitCTe>"
    )


@pytest.fixture
def sefaz(app_teste, endpoints):
    dublê = _Sefaz()
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: dublê
    yield dublê
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)


async def pedir(
    cliente, credencial, chave: str = CHAVE, *, chave_idem: str = "desacordo-1", **corpo
):
    padrao = {"tipo": "desacordo", "dados": {"observacao": OBSERVACAO}}
    return await cliente.post(
        f"/v2/recebidos/{chave}/eventos",
        json={**padrao, "idempotencia": chave_idem, **corpo},
        headers=credencial["cabecalho"],
    )


async def reconsultar(cliente, dados, chave: str = CHAVE, idempotencia: str = "desacordo-1"):
    return await cliente.post(
        f"/v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar", headers=dados["cabecalho"]
    )


async def envelhecer(sessao_db) -> None:
    await sessao_db.execute(
        update(PedidoEventoRecebido).values(
            created_at=PedidoEventoRecebido.created_at - timedelta(hours=1)
        )
    )
    await envelhecer_envios(sessao_db)
    await sessao_db.commit()


@FAMILIAS
async def test_onb_142_onb_151_desacordo_e_cancelamento_com_prova_xml_e_lista(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, familia
) -> None:
    chave = CHAVES[familia]
    await receber(sessao_db, tenant, familia)

    feito = await pedir(cliente, tenant_pronto, chave)
    assert feito.status_code == 201, feito.text
    assert feito.json() == {
        "tipo": "desacordo",
        "idempotencia": "desacordo-1",
        "estado": "registrado",
        "ja_existia": False,
        "sequencia": 1,
        "prova_evento": {
            "cStat": "135",
            "xMotivo": "Evento registrado e vinculado ao CT-e",
            "nProt": PROTOCOLO,
            "tpEvento": "610110",
            "nSeqEvento": "1",
            "dhRegEvento": "2026-11-27T10:00:00-03:00",
            "chave": chave,
            "tpAmb": "2",
        },
        "rejeicao": None,
    }
    enviado = evento_enviado(sefaz.eventos[0])
    assert enviado.findtext(f".//{{{NS}}}tpEvento") == "610110"
    assert enviado.findtext(f".//{{{NS}}}CNPJ") == CNPJ_INTERESSADO
    assert enviado.findtext(f".//{{{NS}}}xObs") == OBSERVACAO

    repetido = await pedir(cliente, tenant_pronto, chave)
    assert repetido.status_code == 200, repetido.text
    assert repetido.json() == {**feito.json(), "ja_existia": True}
    conflito = await pedir(
        cliente, tenant_pronto, chave, dados={"observacao": "OUTRA OBSERVACAO DO TOMADOR"}
    )
    assert (conflito.status_code, conflito.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")
    # O mesmo evento com outra `idempotencia` já está registrado: nada sai de novo.
    outra = await pedir(cliente, tenant_pronto, chave, chave_idem="desacordo-2")
    assert (outra.status_code, outra.json()["estado"]) == (201, "registrado")
    assert len(sefaz.eventos) == 1

    cancelado = await pedir(
        cliente,
        tenant_pronto,
        chave,
        chave_idem="cancela-1",
        tipo="cancelamento_desacordo",
        dados={"protocolo_desacordo": PROTOCOLO},
    )
    assert cancelado.status_code == 201, cancelado.text
    assert cancelado.json()["prova_evento"]["tpEvento"] == "610111"
    assert evento_enviado(sefaz.eventos[1]).findtext(f".//{{{NS}}}nProtEvPrestDes") == PROTOCOLO

    lista = await cliente.get(f"/v2/recebidos/{chave}/eventos", headers=tenant_pronto["cabecalho"])
    assert [(e["tipo"], e["tipo_evento"], e["sequencia"], e["estado"]) for e in lista.json()] == [
        ("desacordo", "610110", 1, "registrado"),
        ("cancelamento_desacordo", "610111", 1, "registrado"),
    ]
    assert lista.json()[0]["prova_evento"] == feito.json()["prova_evento"]
    xml = await cliente.get(
        f"/v2/recebidos/{chave}/eventos/desacordo/1/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 200, xml.text
    assert xml.headers["etag"] == f'"{xml.headers["x-sha256"]}"'
    proc = etree.fromstring(xml.content)
    assert etree.XMLSchema(etree.parse(str(SCHEMA_PROC))).validate(proc)
    assert proc.findtext(f".//{{{NS}}}nProt") == PROTOCOLO


async def test_onb_142_desacordo_do_cte_simplificado_recebido(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """O tomador do simplificado está em `infCte/toma`, e não em `toma3`/`toma4`."""
    chave, xml = ctesimp_proc()
    await receber(sessao_db, tenant, chave=chave, xml=xml.decode())
    feito = await pedir(cliente, tenant_pronto, chave)
    assert feito.status_code == 201, feito.text
    assert feito.json()["estado"] == "registrado"
    assert evento_enviado(sefaz.eventos[0]).findtext(f".//{{{NS}}}CNPJ") == CNPJ_INTERESSADO


@FAMILIAS
async def test_onb_142_onb_151_reconsulta_acha_a_prova_no_cte_e_no_cte_os(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, familia
) -> None:
    chave = CHAVES[familia]
    await receber(sessao_db, tenant, familia)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto, chave)
    # Listado sem protocolo: existe lá, não é prova e não libera novo envio.
    await envelhecer(sessao_db)
    listado = situacao(chave, sefaz.eventos[0])
    sefaz.consulta = listado.replace(f"<nProt>{PROTOCOLO}</nProt>", "")
    assert (await reconsultar(cliente, tenant_pronto, chave)).json()["estado"] == "situacao_incerta"
    sefaz.consulta = listado
    feito = (await reconsultar(cliente, tenant_pronto, chave)).json()
    assert (feito["estado"], feito["prova_evento"]["nProt"]) == ("registrado", PROTOCOLO)


async def test_onb_142_recusa_da_nova_tentativa_nao_apaga_a_duvida_nem_duplica_o_evento(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """Sem resposta, 108 e 631 com `idempotencia` nova a cada vez: um evento só, na sequência 1."""
    await receber(sessao_db, tenant)
    for indice, resposta in enumerate((TimeoutError("sem resposta"), "108", "631", "135"), 1):
        sefaz.cstat = resposta
        ultimo = await pedir(cliente, tenant_pronto, chave_idem=f"desacordo-{indice}")
        if indice == 2:
            assert ultimo.json()["rejeicao"]["cStat"] == "108"
        if indice > 1:
            assert (ultimo.status_code, ultimo.json()["estado"]) == (201, "situacao_incerta")
    assert len(sefaz.eventos) == 3, "depois do 631 da própria tentativa nada mais sai"
    sequencias = {evento_enviado(e).findtext(f".//{{{NS}}}nSeqEvento") for e in sefaz.eventos}
    assert sequencias == {"1"}
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    for indice in range(1, 5):
        feito = await reconsultar(cliente, tenant_pronto, idempotencia=f"desacordo-{indice}")
        assert feito.json()["estado"] == "registrado", feito.text
        assert feito.json()["rejeicao"] is None, (
            "a recusa era da tentativa, e o evento está registrado"
        )


async def test_onb_142_depois_da_recusa_a_consulta_ainda_decide_o_pedido_sem_resposta(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    cab = tenant_pronto["cabecalho"]
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.cstat = "108"
    await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    sefaz.consulta = situacao(CHAVE)
    # A tentativa do segundo pedido, do mesmo evento, é recente.
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    await envelhecer(sessao_db)
    await sessao_db.execute(
        update(EventoRecebido).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=1))
    )
    await sessao_db.commit()
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    await sessao_db.execute(update(EventoRecebido).values(reservado_ate=None))
    await sessao_db.commit()

    async def na_lista() -> str:
        lista = await cliente.get(f"/v2/recebidos/{CHAVE}/eventos", headers=cab)
        return lista.json()[0]["estado"]

    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"
    assert await na_lista() == "situacao_incerta", "o outro pedido do evento segue em dúvida"
    assert (await reconsultar(cliente, tenant_pronto, idempotencia="desacordo-2")).json()[
        "estado"
    ] == "nao_registrado"
    assert await na_lista() == "nao_registrado"
    sefaz.cstat = "135"
    de_novo = await pedir(cliente, tenant_pronto)
    assert (de_novo.json()["estado"], de_novo.json()["sequencia"]) == ("registrado", 1)
    assert await na_lista() == "registrado"


async def test_onb_142_pedido_so_recebe_a_prova_do_proprio_conteudo(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    # O processo caiu entre a recusa gravada no evento e o fechamento do pedido.
    sefaz.cstat = "787"
    await pedir(cliente, tenant_pronto)
    await sessao_db.execute(
        update(PedidoEventoRecebido).values(estado="situacao_incerta", rejeicao=None)
    )
    await sessao_db.commit()
    sefaz.consulta = situacao(CHAVE)
    recusado = (await reconsultar(cliente, tenant_pronto)).json()
    assert (recusado["estado"], recusado["rejeicao"]["cStat"]) == ("rejeitado", "787")

    # O mesmo, mas a sequência recusada já foi usada por outro texto.
    await sessao_db.execute(
        update(PedidoEventoRecebido).values(estado="situacao_incerta", rejeicao=None)
    )
    await sessao_db.commit()
    sefaz.cstat = "135"
    outro = await pedir(
        cliente,
        tenant_pronto,
        chave_idem="desacordo-2",
        dados={"observacao": "OUTRO TEXTO DO TOMADOR DO SERVICO"},
    )
    assert (outro.json()["estado"], outro.json()["sequencia"]) == ("registrado", 1)
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[1])
    alheio = (await reconsultar(cliente, tenant_pronto)).json()
    assert alheio["estado"] == "nao_registrado"
    assert set(alheio["prova_evento"].values()) == {None}


async def test_onb_142_reconsulta_espera_a_trava_de_quem_envia_o_evento(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch
) -> None:
    from app.core.idempotencia import travar
    from app.cte import evento_tomador
    from app.db.session import obter_sessionmaker

    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    trava = controlar_trava(monkeypatch)
    nome = evento_tomador.trava_do_evento(evento_tomador.PERFIL_CTE, CHAVE, "610110")
    async with obter_sessionmaker()() as outra:
        await travar(outra, tenant.id, nome)
        tarefa = asyncio.create_task(reconsultar(cliente, tenant_pronto))
        await trava.ate_ficar_ocupada(tarefa)
        await outra.rollback()
    assert (await tarefa).json()["estado"] == "registrado"


async def test_onb_142_queda_fica_incerta_e_a_reconsulta_acha_a_prova_sem_reenviar(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    caiu = await pedir(cliente, tenant_pronto)
    assert (caiu.status_code, caiu.json()["codigo"]) == (504, "AUTORIZADOR_TIMEOUT"), caiu.text
    assert caiu.json()["pode_ter_sido_processada"] is True
    repetido = await pedir(cliente, tenant_pronto)
    assert (repetido.status_code, repetido.json()["estado"]) == (200, "situacao_incerta")
    assert set(repetido.json()["prova_evento"].values()) == {None}
    assert len(sefaz.eventos) == 1, "o incerto não é reenviado às cegas"
    lista = await cliente.get(f"/v2/recebidos/{CHAVE}/eventos", headers=tenant_pronto["cabecalho"])
    assert lista.json()[0]["estado"] == "situacao_incerta"
    sem_xml = await cliente.get(
        f"/v2/recebidos/{CHAVE}/eventos/desacordo/1/xml", headers=tenant_pronto["cabecalho"]
    )
    assert (sem_xml.status_code, sem_xml.json()["codigo"]) == (409, "DOCUMENTO_SEM_XML_AUTORIZADO")

    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    achado = await reconsultar(cliente, tenant_pronto)
    assert achado.status_code == 200, achado.text
    assert achado.json()["estado"] == "registrado"
    assert achado.json()["prova_evento"]["nProt"] == PROTOCOLO
    assert (len(sefaz.eventos), sefaz.consultas) == (1, 1)
    # Final: reconsultar de novo não pergunta nada.
    assert (await reconsultar(cliente, tenant_pronto)).json()["ja_existia"] is True
    assert sefaz.consultas == 1
    sessao_db.expire_all()
    gravado = (await sessao_db.scalars(select(EventoRecebido))).one()
    assert (gravado.cstat, gravado.protocolo_evento, gravado.reservado_ate) == (
        "135",
        PROTOCOLO,
        None,
    )
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.recebidos.evento.reconsultar")
    )
    assert trilha is not None and trilha.resultado == "registrado"
    # Com a prova gravada, o cancelamento acha o protocolo.
    sefaz.cstat = "135"
    cancelado = await pedir(
        cliente,
        tenant_pronto,
        chave_idem="cancela-1",
        tipo="cancelamento_desacordo",
        dados={"protocolo_desacordo": PROTOCOLO},
    )
    assert cancelado.status_code == 201, cancelado.text


async def test_onb_142_ausente_na_consulta_vira_nao_registrado_e_a_mesma_idempotencia_vai_de_novo(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sefaz.consulta = situacao(CHAVE)
    # A transmissão pode ainda estar em andamento: a ausência não decide nada.
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    await envelhecer(sessao_db)
    # Consulta que não conhece o CT-e também não.
    sefaz.consulta = (
        f'<retConsSitCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>S</verAplic>'
        "<cStat>217</cStat><xMotivo>Rejeicao: CT-e nao consta na base</xMotivo><cUF>52</cUF></retConsSitCTe>"
    )
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    # Nem a que lista o evento sem o protocolo dele: ele existe lá.
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0]).replace(f"<nProt>{PROTOCOLO}</nProt>", "")
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    sefaz.consulta = situacao(CHAVE)
    ausente = await reconsultar(cliente, tenant_pronto)
    assert ausente.json()["estado"] == "nao_registrado", ausente.text

    sefaz.cstat = "135"
    de_novo = await pedir(cliente, tenant_pronto)
    assert (de_novo.status_code, de_novo.json()["estado"]) == (201, "registrado"), de_novo.text
    assert de_novo.json()["sequencia"] == 1 and len(sefaz.eventos) == 2


async def test_onb_142_duplicidade_da_propria_tentativa_nao_e_prova(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """631 da tentativa pendente: o evento existe lá, mas sem protocolo não é `registrado` (ONB-031)."""
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sefaz.cstat = "631"
    outra = await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    assert (outra.status_code, outra.json()["estado"]) == (201, "situacao_incerta"), outra.text
    lista = await cliente.get(f"/v2/recebidos/{CHAVE}/eventos", headers=tenant_pronto["cabecalho"])
    assert lista.json()[0]["estado"] == "situacao_incerta"
    # Outro texto é outro evento: sai, na sequência seguinte.
    sefaz.cstat = "135"
    outro = await pedir(
        cliente,
        tenant_pronto,
        chave_idem="desacordo-3",
        dados={"observacao": "OUTRO TEXTO DO TOMADOR DO SERVICO"},
    )
    assert (outro.json()["estado"], outro.json()["sequencia"]) == ("registrado", 2)
    # O autorizador já disse que o evento existe: a ausência na consulta não o desfaz.
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)
    ainda = await reconsultar(cliente, tenant_pronto, idempotencia="desacordo-2")
    assert ainda.json()["estado"] == "situacao_incerta"
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[1])
    for idempotencia in ("desacordo-1", "desacordo-2"):
        feito = await reconsultar(cliente, tenant_pronto, idempotencia=idempotencia)
        assert feito.json()["estado"] == "registrado", feito.text


async def test_onb_142_recusa_do_autorizador_e_do_pedido(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = "787"
    recusado = await pedir(cliente, tenant_pronto)
    assert (recusado.status_code, recusado.json()["estado"]) == (201, "rejeitado"), recusado.text
    assert recusado.json()["rejeicao"]["cStat"] == "787"
    lista = await cliente.get(f"/v2/recebidos/{CHAVE}/eventos", headers=tenant_pronto["cabecalho"])
    assert lista.json()[0]["estado"] == "rejeitado"

    # A sequência rejeitada volta a ser usada por outro pedido, e o rejeitado não herda a prova dele.
    sefaz.cstat = "135"
    aceito = await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    assert (aceito.json()["estado"], aceito.json()["sequencia"]) == ("registrado", 1)
    antigo = await pedir(cliente, tenant_pronto)
    assert (antigo.status_code, antigo.json()["estado"]) == (200, "rejeitado")
    assert antigo.json()["prova_evento"]["nProt"] is None

    # Sequência ocupada por evento de outra origem: nada registrado, a `idempotencia` fica livre.
    sefaz.cstat = "631"
    dados = {"observacao": "OBSERVACAO DO TOMADOR COM SEQUENCIA OCUPADA"}
    falhou = await pedir(cliente, tenant_pronto, chave_idem="desacordo-3", dados=dados)
    assert falhou.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO", falhou.text
    assert (await reconsultar(cliente, tenant_pronto, idempotencia="desacordo-3")).json()[
        "codigo"
    ] == "EVENTO_NAO_ENCONTRADO"
    # A sequência ocupada é de outro evento: o mesmo pedido sai na seguinte, como a recusa promete.
    sefaz.cstat = "135"
    seguinte = await pedir(cliente, tenant_pronto, chave_idem="desacordo-3", dados=dados)
    ocupada = int(evento_enviado(sefaz.eventos[-2]).findtext(f".//{{{NS}}}nSeqEvento") or "0")
    assert (seguinte.json()["estado"], seguinte.json()["sequencia"]) == ("registrado", ocupada + 1)


async def test_onb_142_onb_151_fault_fica_sem_desfecho_ate_a_reconsulta(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """Regra única do SOAP Fault em evento: a intenção fica, 504, e quem decide é a consulta."""
    await receber(sessao_db, tenant)
    sefaz.cstat = FAULT
    falha = await pedir(cliente, tenant_pronto)
    assert falha.status_code == 504, falha.text
    assert falha.json()["pode_ter_sido_processada"] is True
    enviados = len(sefaz.eventos)
    repetido = await pedir(cliente, tenant_pronto)
    assert (repetido.status_code, repetido.json()["estado"]) == (200, "situacao_incerta")
    assert len(sefaz.eventos) == enviados, "a repetição não reenvia antes da consulta"
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    achado = (await reconsultar(cliente, tenant_pronto)).json()
    assert (achado["estado"], achado["rejeicao"]) == ("registrado", None)


@pytest.mark.parametrize("ja_pedido", [False, True])
async def test_onb_142_circuito_aberto_devolve_o_pedido_ao_que_era(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch, ja_pedido
) -> None:
    """Nada saiu: o pedido novo some, e o que a consulta já tinha dado por `nao_registrado` volta a ele."""
    await receber(sessao_db, tenant)
    if ja_pedido:
        sefaz.cstat = TimeoutError("sem resposta")
        await pedir(cliente, tenant_pronto)
        await envelhecer(sessao_db)
        sefaz.consulta = situacao(CHAVE)
        assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"
    antes = await _pedidos(sessao_db)

    async def aberto(*_: Any, **__: Any) -> None:
        raise CircuitoAberto(30)

    monkeypatch.setattr(tomador, "executar", aberto)
    enviados = len(sefaz.eventos)
    falha = await pedir(cliente, tenant_pronto)
    assert (falha.status_code, falha.json()["pode_ter_sido_processada"]) == (504, False)
    assert len(sefaz.eventos) == enviados
    assert await _pedidos(sessao_db) == antes
    assert [estado for estado, *_ in antes] == (["nao_registrado"] if ja_pedido else [])


@pytest.mark.parametrize("ja_pedido", [False, True])
async def test_onb_142_a1_que_nao_abre_a_conexao_devolve_o_pedido_ao_que_era(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch, ja_pedido
) -> None:
    """O A1 falha na conexão mTLS, depois da intenção gravada: nada saiu, e o pedido não pode ficar incerto."""
    await receber(sessao_db, tenant)
    if ja_pedido:
        sefaz.cstat = "787"
        await pedir(cliente, tenant_pronto)
        await sessao_db.execute(update(PedidoEventoRecebido).values(estado="nao_registrado"))
        await sessao_db.commit()
    antes = await _pedidos(sessao_db)
    enviados = len(sefaz.eventos)
    sefaz.cstat = ErroCertificado("o A1 não abriu")

    falha = await pedir(cliente, tenant_pronto)

    assert falha.status_code == 422, falha.text
    assert len(sefaz.eventos) == enviados + 1, "a falha é na conexão, com a intenção já gravada"
    assert await _pedidos(sessao_db) == antes
    sessao_db.expire_all()
    linhas = (await sessao_db.scalars(select(EventoRecebido))).all()
    assert [linha.cstat for linha in linhas] == (["787"] if ja_pedido else [])
    sefaz.cstat = "135"
    assert (await pedir(cliente, tenant_pronto)).json()["estado"] == "registrado"


async def test_onb_142_a1_que_nao_abre_antes_da_intencao_nao_grava_pedido(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch
) -> None:
    from app.certificates import service as certificados

    async def nao_abre(*_args: Any, **_kwargs: Any) -> None:
        raise ErroCertificado("o A1 não abriu")

    await receber(sessao_db, tenant)
    monkeypatch.setattr(certificados, "abrir_para_uso", nao_abre)
    falha = await pedir(cliente, tenant_pronto)
    assert falha.status_code == 422, falha.text
    assert (sefaz.eventos, await _pedidos(sessao_db)) == ([], [])


async def test_onb_142_a1_que_nao_abre_nao_desfaz_o_pedido_que_outra_requisicao_resolveu(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """Durante o envio, outra requisição fechou o pedido: o desfecho dela fica."""
    await receber(sessao_db, tenant)

    async def outra() -> None:
        await sessao_db.execute(update(PedidoEventoRecebido).values(estado="registrado"))
        await sessao_db.execute(update(EventoRecebido).values(cstat="135"))
        await sessao_db.commit()

    sefaz.no_envio = outra
    sefaz.cstat = ErroCertificado("o A1 não abriu")
    falha = await pedir(cliente, tenant_pronto)
    assert falha.status_code == 422, falha.text
    assert [estado for estado, *_ in await _pedidos(sessao_db)] == ["registrado"]


async def _pedidos(sessao_db) -> list[tuple[Any, ...]]:
    linhas = await sessao_db.execute(
        select(
            PedidoEventoRecebido.estado,
            PedidoEventoRecebido.evento_id,
            PedidoEventoRecebido.rejeicao,
            PedidoEventoRecebido.created_at,
        )
    )
    lidas = [tuple(linha) for linha in linhas]
    await sessao_db.commit()
    return lidas


async def test_onb_142_recusas_locais_nao_enviam_nem_gravam(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant, autorizado_ha=timedelta(days=46))
    vencido = await pedir(cliente, tenant_pronto)
    assert (vencido.status_code, vencido.json()["codigo"]) == (409, "EVENTO_FORA_DO_PRAZO")
    await sessao_db.execute(
        update(DocumentoRecebido).values(autorizado_em=datetime.now(UTC) - timedelta(days=44))
    )
    await sessao_db.commit()
    casos = [
        ({"tipo": "cancelamento"}, "EVENTO_INEXISTENTE_NO_MODELO"),
        ({"dados": {"observacao": "CURTA"}}, "PEDIDO_INVALIDO"),
        ({"dados": {"observacao": OBSERVACAO, "protocolo": "1"}}, "PEDIDO_INVALIDO"),
        # Os 15 caracteres são os do texto que vai ao XML: espaço repetido não conta.
        ({"dados": {"observacao": "A              B"}}, "PEDIDO_INVALIDO"),
        # Travessão está fora do `TString` do leiaute (até U+00FF).
        ({"dados": {"observacao": "CARGA NAO ENTREGUE — PRAZO"}}, "REGRA_LEIAUTE"),
    ]
    # Com barra, a `idempotencia` não caberia no caminho da reconsulta.
    com_barra = await pedir(cliente, tenant_pronto, chave_idem="pedido/2026/1")
    assert com_barra.status_code == 422 and "idempotencia" in com_barra.text
    for corpo, codigo in casos:
        recusado = await pedir(cliente, tenant_pronto, **corpo)
        assert (recusado.status_code, recusado.json()["codigo"]) == (422, codigo), recusado.text
    assert (await pedir(cliente, tenant_pronto, cte_proc(9)[0])).status_code == 404

    sessao_db.add_all(
        DocumentoRecebido(
            tenant_id=tenant.id,
            modelo=modelo,
            direcao="recebido",
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            chave=chave,
            nsu="000000000000009",
            tipo="completo",
            situacao="autorizada",
            xml_completo="<x/>",
        )
        for modelo, chave in (("nfe", chave_nfe(1)), ("mdfe", chave_nfe(2)))
    )
    await sessao_db.commit()
    da_nfe = await pedir(cliente, tenant_pronto, chave_nfe(1), tipo="ciencia", dados={})
    assert (
        da_nfe.json()["codigo"] == "PEDIDO_INVALIDO" and "manifestacao" in da_nfe.json()["detail"]
    )
    do_mdfe = await pedir(
        cliente, tenant_pronto, chave_nfe(2), tipo="confirmacao_servico", dados={}
    )
    assert do_mdfe.json()["codigo"] == "CAPACIDADE_INDISPONIVEL", do_mdfe.text

    await sessao_db.execute(
        update(DocumentoRecebido).where(DocumentoRecebido.chave == CHAVE).values(ambiente="1")
    )
    await sessao_db.commit()
    producao = await pedir(cliente, tenant_pronto)
    assert producao.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    # Com as duas chaves de produção, o `/v2` ainda não transmite (ONB-106).
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == tenant.id)
        .values(producao_modelos=["cte"], api_key_escopos=["leitura", "emissao", "producao"])
    )
    await sessao_db.commit()
    producao = await pedir(cliente, tenant_pronto)
    assert producao.json()["codigo"] == "CAPACIDADE_INDISPONIVEL", producao.text
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(PedidoEventoRecebido))).all() == []


async def test_onb_142_isolamento_e_mais_de_um_interessado(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    await receber(sessao_db, tenant, cnpj="11222333000262")
    ambiguo = await pedir(cliente, tenant_pronto)
    assert (ambiguo.status_code, ambiguo.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    feito = await cliente.post(
        f"/v2/recebidos/{CHAVE}/eventos",
        params={"interessado": CNPJ_INTERESSADO},
        json={
            "tipo": "desacordo",
            "idempotencia": "desacordo-1",
            "dados": {"observacao": OBSERVACAO},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert feito.status_code == 201, feito.text
    outro = await tenant_com_escopo(cliente)
    for metodo, sufixo in (
        ("post", ""),
        ("get", ""),
        ("get", "/desacordo/1/xml"),
        ("post", "/desacordo-1/reconsultar"),
    ):
        corpo = {"json": {"tipo": "desacordo", "idempotencia": "desacordo-1"}} if not sufixo else {}
        alheio = await getattr(cliente, metodo)(
            f"/v2/recebidos/{CHAVE}/eventos{sufixo}",
            headers=outro["cabecalho"],
            **(corpo if metodo == "post" else {}),
        )
        assert alheio.status_code == 404, (metodo, sufixo, alheio.text)


async def test_onb_142_reconsulta_com_resposta_de_outra_chave_nao_decide(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sefaz.consulta = situacao(cte_proc(9)[0])
    invalida = await reconsultar(cliente, tenant_pronto)
    assert (invalida.status_code, invalida.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert (await pedir(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"


@pytest.mark.parametrize("modo", ["queda", "fault", "html"])
async def test_reconsulta_sem_resposta_diz_que_o_evento_pode_ter_sido_registrado(
    modo, cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """Revisão fault4 (R2): a reconsulta do evento recebido que fica sem resposta não prova nada; o pedido pode estar
    registrado. `pode_ter_sido_processada` verdadeiro, retentável, e nada muda no evento gravado."""
    from tests.test_rotas_sem_500_na_falha_do_autorizador import FAULT, HTML

    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sessao_db.expire_all()
    antes = [
        (e.cstat, e.protocolo_evento, e.reservado_ate)
        for e in (await sessao_db.scalars(select(EventoRecebido))).all()
    ]
    sefaz.consulta = {"queda": TimeoutError("sem resposta"), "fault": FAULT, "html": HTML}[modo]
    resposta = await reconsultar(cliente, tenant_pronto)
    corpo = resposta.json()
    esperado = (502, "AUTORIZADOR_RECUSOU") if modo == "fault" else (504, "AUTORIZADOR_INACESSIVEL")
    assert (resposta.status_code, corpo["codigo"]) == esperado, resposta.text
    assert (corpo["pode_ter_sido_processada"], corpo["retryable"]) == (True, True), corpo
    sessao_db.expire_all()
    depois = [
        (e.cstat, e.protocolo_evento, e.reservado_ate)
        for e in (await sessao_db.scalars(select(EventoRecebido))).all()
    ]
    assert depois == antes
    assert (await pedir(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"


async def test_onb_142_duas_reconsultas_ao_mesmo_tempo_gravam_um_desfecho_so(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    sefaz.no_meio = lambda: reconsultar(cliente, tenant_pronto)
    primeira = await reconsultar(cliente, tenant_pronto)
    assert (primeira.json()["estado"], primeira.json()["ja_existia"]) == ("registrado", True)
    trilha = await sessao_db.scalars(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.recebidos.evento.reconsultar")
    )
    assert len(trilha.all()) == 1


async def test_onb_142_prova_achada_durante_o_envio_nao_se_perde_com_a_falha_dele(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"
    # A primeira tentativa aparece na consulta enquanto a segunda, que será recusada, está na rede.
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[0])
    sefaz.no_envio = lambda: reconsultar(cliente, tenant_pronto)
    sefaz.cstat = FAULT
    assert (await pedir(cliente, tenant_pronto)).status_code == 504
    guardado = await pedir(cliente, tenant_pronto)
    assert (guardado.status_code, guardado.json()["estado"]) == (200, "registrado")


async def test_onb_142_capacidades_declaram_os_eventos_de_quem_recebe(
    cliente, tenant_pronto
) -> None:
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    por_modelo = {
        item["modelo"]: {
            e["tipo"]: (e["codigo"], e["implementado"]) for e in item["eventos_recebidos"]
        }
        for item in corpo["modelos"]
    }
    tomador = {"desacordo": ("610110", True), "cancelamento_desacordo": ("610111", True)}
    assert por_modelo["cte"] == por_modelo["cteos"] == por_modelo["cte-simplificado"] == tomador
    assert set(por_modelo["nfe"]) == {
        "ciencia",
        "confirmacao",
        "desconhecimento",
        "nao_realizada",
        "ator_interessado",
    }
    assert por_modelo["mdfe"] == {"confirmacao_servico": ("110117", False)}
    assert por_modelo["nfce"] == {}


async def test_onb_142_provada_a_ausencia_a_rejeicao_seguinte_fecha_o_pedido(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch
) -> None:
    """Queda, `nao_registrado` e o mesmo pedido, agora rejeitado de vez: não sobra dúvida sobre o primeiro envio."""
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"

    # O que não saiu não reabre a dúvida.
    async def aberto(*_: Any, **__: Any) -> None:
        raise CircuitoAberto(30)

    with monkeypatch.context() as remendo:
        remendo.setattr(tomador, "executar", aberto)
        assert (await pedir(cliente, tenant_pronto)).status_code == 504

    sefaz.cstat = "787"
    rejeitado = await pedir(cliente, tenant_pronto)
    assert rejeitado.status_code == 201, rejeitado.text
    assert (rejeitado.json()["estado"], rejeitado.json()["sequencia"]) == ("rejeitado", 1)
    assert rejeitado.json()["rejeicao"]["cStat"] == "787"
    lista = await cliente.get(f"/v2/recebidos/{CHAVE}/eventos", headers=tenant_pronto["cabecalho"])
    assert [(e["estado"], e["cstat"]) for e in lista.json()] == [("rejeitado", "787")]


async def test_onb_142_queda_depois_da_ausencia_provada_e_duvida_de_novo(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"
    assert (await pedir(cliente, tenant_pronto)).status_code == 504
    sefaz.cstat = "787"
    outro = await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    assert outro.json()["estado"] == "situacao_incerta", outro.text


async def test_onb_142_recusa_de_quem_perdeu_a_reserva_nao_encerra_a_duvida_da_outra(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, monkeypatch
) -> None:
    from app.core import retorno_de_evento

    await receber(sessao_db, tenant)
    real = retorno_de_evento.agora

    async def outra_no_meio() -> None:
        passou = retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)
        monkeypatch.setattr(retorno_de_evento, "agora", lambda: real() + passou)
        sefaz.cstat = TimeoutError("sem resposta")
        assert (await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")).status_code == 504
        sefaz.cstat = "108"

    sefaz.no_envio = outra_no_meio
    primeira = await pedir(cliente, tenant_pronto)
    assert primeira.json()["estado"] == "situacao_incerta", primeira.text
    assert primeira.json()["rejeicao"]["cStat"] == "108"
    sefaz.cstat = "631"
    await pedir(cliente, tenant_pronto, chave_idem="desacordo-3")
    sequencias = {evento_enviado(e).findtext(f".//{{{NS}}}nSeqEvento") for e in sefaz.eventos}
    assert (len(sefaz.eventos), sequencias) == (3, {"1"})


async def test_onb_142_631_depois_da_ausencia_provada_e_o_da_propria_tentativa(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """O primeiro envio apareceu depois da consulta: a linha guarda o mesmo conteúdo, e nada sai na sequência 2."""
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)
    assert (await reconsultar(cliente, tenant_pronto)).json()["estado"] == "nao_registrado"
    sefaz.cstat = "631"
    assert (await pedir(cliente, tenant_pronto)).json()["estado"] == "situacao_incerta"
    await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    assert len(sefaz.eventos) == 2


async def test_onb_142_631_de_outra_origem_gravado_antes_com_xml_nao_vira_aceite(
    cliente, tenant_pronto, tenant, sessao_db, sefaz
) -> None:
    """A versão anterior deixava na linha o XML do pedido recusado com 409. A trilha diz que ele não foi aceito."""
    await receber(sessao_db, tenant)
    sefaz.cstat = "631"
    recusado = await pedir(cliente, tenant_pronto)
    assert recusado.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO", recusado.text
    no = evento_enviado(sefaz.eventos[0])
    etree.cleanup_namespaces(no)  # sem o prefixo do envelope, como ele foi gravado
    await sessao_db.execute(
        update(EventoRecebido).values(xml_evento=etree.tostring(no, encoding="unicode"))
    )
    await sessao_db.commit()
    sefaz.cstat = "135"
    feito = await pedir(cliente, tenant_pronto)
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2), feito.text


@pytest.mark.parametrize("quando", ["em_voo", "antes"])
async def test_onb_142_envio_da_v1_que_caiu_nao_deixa_a_consulta_provar_a_ausencia(
    cliente, tenant_pronto, tenant, sessao_db, sefaz, quando
) -> None:
    """A `/v1` manda o mesmo desacordo, que é registrado e perde a resposta; a consulta traz a foto de antes."""
    await receber(sessao_db, tenant)
    sefaz.cstat = TimeoutError("sem resposta")
    await pedir(cliente, tenant_pronto)
    await envelhecer(sessao_db)
    sefaz.consulta = situacao(CHAVE)

    async def v1() -> None:
        caiu = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/desacordo",
            json={"observacao": OBSERVACAO},
            headers=tenant_pronto["cabecalho"],
        )
        assert caiu.status_code == 504, caiu.text

    if quando == "em_voo":
        sefaz.no_meio = v1
    else:
        await v1()
    incerto = await reconsultar(cliente, tenant_pronto)
    assert incerto.json()["estado"] == "situacao_incerta", incerto.text
    # 787: já existe desacordo para o CT-e. A recusa da repetição não nega o que a `/v1` registrou.
    sefaz.cstat = "787"
    await pedir(cliente, tenant_pronto, chave_idem="desacordo-2")
    sessao_db.expire_all()
    gravado = (await sessao_db.scalars(select(EventoRecebido))).one()
    assert (gravado.cstat, gravado.sequencia) == (None, 1)
    sefaz.consulta = situacao(CHAVE, sefaz.eventos[1])
    provado = await reconsultar(cliente, tenant_pronto)
    assert provado.json()["estado"] == "registrado", provado.text
