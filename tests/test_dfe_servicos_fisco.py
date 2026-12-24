"""Núcleo dos DF-e de serviços: eventos de marcação do Fisco, recusas do cancelamento (L06 a L09) e status do serviço
no /v2, para a NFCom, a NFAg e a NFGás pela rota de cada uma.

Fontes (Visão Geral de cada MOC, §3.6.1 "Relação dos Tipos de Evento" e §6.1.1, regras do cancelamento):

- os três têm 240140 (substituição: L06, 224), 240160/240161/240162 (faturamento conjunto — "Cofaturamento" na
  NFCom, "Faturamento Conjunto" na NFAg, "Agregadora" na NFGás: L09, 526) e 240170 (liberação de prazo);
- só a NFCom tem o ajuste (240150/240151, L08, 525);
- L07 (524): o documento de substituição (`fin*` 3) não se cancela.

O que a consulta lista só é gravado com a prova (a mesma régua dos eventos do emitente: pedido e retorno desta chave,
ambiente, tipo e sequência, vinculado 135).
"""

from __future__ import annotations

import pytest
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

JUSTIFICATIVA = "erro de faturamento do periodo"

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _autorizada(cliente, tenant, transporte_falso, doc: Doc) -> str:
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert emitida.json()["autorizado"] is True, emitida.text
    return emitida.json()["chave"]


def _sefaz(estado, doc: Doc, chave: str, eventos: str, enviados: list[str]) -> None:
    doc.autorizador(
        estado,
        enviados=enviados,
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave, eventos=eventos),
        evento=lambda corpo: doc.comum.ret_evento(chave),
    )


async def _consultar(cliente, tenant, doc: Doc, chave: str) -> dict:
    resposta = await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _cancelar(cliente, tenant, doc: Doc, chave: str):
    return await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )


async def test_substituicao_marca_e_recusa_o_cancelamento_sem_ir_a_rede(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    _sefaz(
        transporte_falso,
        doc,
        chave,
        doc.proc_do_fisco(tenant["cert_der"], chave, "240140"),
        enviados,
    )

    corpo = await _consultar(cliente, tenant, doc, chave)

    assert (corpo["substituida"], corpo["autorizado"]) == (True, True)
    assert corpo["eventos_fisco"] == [
        {
            "tipo_evento": "240140",
            "descricao": doc.perfil.descricao_fisco("240140"),
            "sequencia": 1,
            "cstat": "135",
            "protocolo": doc.comum.PROTOCOLO_EVENTO,
        }
    ]
    lida = await cliente.get(f"/v1/{doc.slug}/{chave}", headers=tenant["cabecalho"])
    assert lida.json()["substituida"] is True
    enviados.clear()
    recusado = await _cancelar(cliente, tenant, doc, chave)
    assert recusado.status_code == 409 and "L06" in recusado.json()["detail"], recusado.text
    assert enviados == []


CONJUNTOS = [("240160", "240161", "L09"), ("240160", "240162", "L09"), ("240150", "240151", "L08")]


@pytest.mark.parametrize(("marca", "libera", "regra"), CONJUNTOS, ids=["161", "162", "ajuste"])
async def test_referencia_bloqueia_o_cancelamento_ate_o_evento_que_libera(
    cliente, sessao_db, transporte_falso, doc, marca, libera, regra
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    cert = tenant["cert_der"]
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, doc.proc_do_fisco(cert, chave, marca), enviados)
    corpo = await _consultar(cliente, tenant, doc, chave)

    if marca not in dict(doc.perfil.eventos_fisco):
        # O ajuste só existe na NFCom: na NFAg e na NFGás o evento listado não é do documento e não é gravado.
        assert corpo["eventos_fisco"] == []
        async with obter_sessionmaker()() as outra:
            assert (await outra.scalars(select(NfeEvento))).all() == []
        assert (await _cancelar(cliente, tenant, doc, chave)).status_code == 200
        return
    bloqueado = await _cancelar(cliente, tenant, doc, chave)
    assert bloqueado.status_code == 409 and regra in bloqueado.json()["detail"], bloqueado.text
    if regra == "L09":
        assert doc.perfil.faturamento_conjunto in bloqueado.json()["detail"]

    eventos = doc.proc_do_fisco(cert, chave, marca) + doc.proc_do_fisco(cert, chave, libera)
    _sefaz(transporte_falso, doc, chave, eventos, enviados)
    corpo = await _consultar(cliente, tenant, doc, chave)
    assert [e["tipo_evento"] for e in corpo["eventos_fisco"]] == [marca, libera]

    liberado = await _cancelar(cliente, tenant, doc, chave)
    assert liberado.status_code == 200 and liberado.json()["comprovado"] is True, liberado.text


async def test_so_o_evento_do_fisco_com_prova_deste_documento_e_gravado(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    cert = tenant["cert_der"]
    outra_chave = chave[:-1] + ("0" if chave[-1] != "0" else "1")
    eventos = (
        doc.proc_do_fisco(cert, outra_chave, "240140")
        + doc.proc_do_fisco(cert, chave, "240160", cstat="999", protocolo=None)
        + doc.proc_do_fisco(cert, chave, "240160", tp_amb="1")
        + doc.proc_do_fisco(cert, chave, "240140", cstat="136")
        + doc.proc_do_fisco(cert, chave, "240160", cstat="134")
        + doc.proc_do_fisco(cert, chave, "240170")
    )
    _sefaz(transporte_falso, doc, chave, eventos, [])

    corpo = await _consultar(cliente, tenant, doc, chave)
    await _consultar(cliente, tenant, doc, chave)

    assert [e["tipo_evento"] for e in corpo["eventos_fisco"]] == ["240170"]
    assert corpo["substituida"] is False, "o 136 (sem vínculo) não marca o documento"
    async with obter_sessionmaker()() as outra:
        fiscais = (
            await outra.scalars(
                select(NfeEvento.tipo_evento).where(NfeEvento.tipo_evento != "110111")
            )
        ).all()
    assert fiscais == ["240170"], "a consulta repetida não duplica"
    assert (await _cancelar(cliente, tenant, doc, chave)).status_code == 200, (
        "136 e 134 não bloqueiam"
    )


#: `gSub` de cada documento (o grupo do leiaute, `fin*` 3): tag da chave substituída e um `motSub` do domínio
#: (NFCom e NFGás 01, NFAg 07, os mesmos dos testes de substituição de cada documento).
_G_SUB = {"nfcom": ("chNFCom", "01"), "nfag": ("chNFAg", "07"), "nfgas": ("chNFGas", "01")}


def _substituta(doc: Doc, substituida: str) -> dict:
    documento = doc.comum.documento()
    documento["ide"][doc.perfil.fin] = "3"
    tag, motivo = _G_SUB[doc.slug]
    documento["gSub"] = {tag: substituida, "motSub": motivo}
    return documento


async def test_l07_substituicao_emitida_pela_rota_nao_se_cancela(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """L07 por emissão real: a substituta sai pela rota v1 (`fin*` 3 e `gSub` com a chave da original), e o
    cancelamento dela é recusado antes da rede."""
    tenant = await doc.tenant(cliente, sessao_db)
    original = await _autorizada(cliente, tenant, transporte_falso, doc)
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir",
        json={**doc.corpo_v1(), "documento": _substituta(doc, original)},
        headers=com_chave(tenant["cabecalho"]),
    )
    assert emitida.json()["autorizado"] is True, emitida.text
    chave = emitida.json()["chave"]
    gravada = (
        await sessao_db.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).one()
    fin = doc.perfil.fin
    assert f"<{fin}>3</{fin}>" in gravada.xml_assinado and original in gravada.xml_assinado
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, "", enviados)

    recusado = await _cancelar(cliente, tenant, doc, chave)

    assert recusado.status_code == 409 and "L07" in recusado.json()["detail"], recusado.text
    assert enviados == []


async def test_l07_substituicao_emitida_pelo_v2_nao_se_cancela(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    original = await _autorizada(cliente, tenant, transporte_falso, doc)
    corpo = doc.pedido_v2(ambiente="homologacao", documento=_substituta(doc, original))
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    assert emitido.json()["estado"] == "autorizado", emitido.text
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, emitido.json()["chave"], "", enviados)

    evento = await cliente.post(
        f"{rota}/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "s" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )

    assert evento.status_code == 409 and "L07" in evento.json()["detail"], evento.text
    assert enviados == []
    async with obter_sessionmaker()() as outra:
        assert (await outra.scalars(select(EventoV2))).all() == []


async def test_v2_reconsulta_le_eventos_do_fisco_e_recusa_o_cancelamento_sem_evento_incerto(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    chave = emitido.json()["chave"]
    ref = f"{rota}/{corpo['referencia']}"
    _sefaz(transporte_falso, doc, chave, doc.proc_do_fisco(tenant["cert_der"], chave, "240140"), [])

    reconsulta = await cliente.post(f"{ref}/reconsultar", headers=tenant["cabecalho"])
    lista = await cliente.get(f"{ref}/eventos-fisco", headers=tenant["cabecalho"])

    assert reconsulta.json()["estado"] == "autorizado", reconsulta.text
    assert [e["tipo_evento"] for e in lista.json()] == ["240140"]
    evento = await cliente.post(
        f"{ref}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "z" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )
    assert evento.status_code == 409 and "L06" in evento.json()["detail"], evento.text
    async with obter_sessionmaker()() as outra:
        assert (await outra.scalars(select(EventoV2))).all() == []

    outro = await getattr(doc.comum, f"tenant_{doc.slug}")(cliente, sessao_db)
    alheio = await cliente.get(f"{ref}/eventos-fisco", headers=outro["cabecalho"])
    assert alheio.status_code == 404


async def test_v2_status_do_servico_e_capacidades(cliente, sessao_db, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)

    status = await cliente.get(
        f"/v2/{doc.slug}/status-servico?uf=RS&ambiente=simulacao", headers=tenant["cabecalho"]
    )
    capacidades = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()

    assert status.status_code == 200, status.text
    assert (status.json()["cStat"], status.json()["em_operacao"]) == ("107", True)
    modelo = next(m for m in capacidades["modelos"] if m["modelo"] == doc.slug)
    assert modelo["servicos"]["status_servico"] is True


@pytest.mark.parametrize("tipo", ["240140", "240150", "240151", "240160", "240170"])
async def test_onb_191_onb_201_v2_le_cada_evento_de_marcacao_do_fisco(
    tipo, cliente, sessao_db, transporte_falso, doc
) -> None:
    """A reconsulta do `/v2` grava com prova os eventos que o MOC do documento prevê (§3.6.2), e só eles."""
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    chave, ref = emitido.json()["chave"], f"{rota}/{corpo['referencia']}"
    _sefaz(transporte_falso, doc, chave, doc.proc_do_fisco(tenant["cert_der"], chave, tipo), [])
    await cliente.post(f"{ref}/reconsultar", headers=tenant["cabecalho"])
    lista = (await cliente.get(f"{ref}/eventos-fisco", headers=tenant["cabecalho"])).json()
    previsto = tipo in dict(doc.perfil.eventos_fisco)
    assert [e["tipo_evento"] for e in lista] == ([tipo] if previsto else [])
    if (doc.slug, tipo) in {("nfcom", "240150"), ("nfcom", "240160"), ("nfgas", "240170")}:
        assert previsto
