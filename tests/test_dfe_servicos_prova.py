"""Núcleo dos DF-e de serviços: as correções da NFCom (claude/nfcom-1) valendo para a NFCom, a NFAg e a NFGás.

Cada teste roda pela rota de cada documento (rota real, PostgreSQL real, transporte falso):

- retorno incompleto do autorizador (`prot*` sem `infProt`, `nSeqEvento` fora do tipo) não derruba nem autoriza;
- a consulta ao autorizador pela v1 exige o escopo de transmissão e grava a trilha `<documento>.consultar`;
- o status do serviço pela v1 passa pelo circuito da UF (aberto: 504, sem rede), SOAP Fault 502, queda 504;
- o número da tentativa rejeitada só volta para o mesmo emitente (a numeração é por CNPJ);
- 101 da consulta sem o `procEvento*` do cancelamento deixa a situação incerta (v1 e v2), e o evento listado que
  prova o cancelamento (pedido e retorno desta chave, ambiente, tipo e sequência, vinculado) a resolve;
- 631 no cancelamento não é aceite: a repetição consulta e nunca reenvia; com a prova, cancela;
- a repetição depois de uma queda reenvia **o mesmo** evento assinado; outra justificativa é recusada;
- o cancelamento feito por outro meio (sem registro aqui) é gravado pela consulta.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import delete, select, update

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

JUSTIFICATIVA = "erro de faturamento do periodo"
OUTRA_CHAVE = "43261211222333000181620010000000021012345672"

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _unico(modelo, *condicoes):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo).where(*condicoes))).one()


async def _autorizada(cliente, tenant, transporte_falso, doc: Doc) -> str:
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert emitida.json()["autorizado"] is True, emitida.text
    return emitida.json()["chave"]


async def _consultar(cliente, tenant, doc: Doc, chave: str):
    return await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])


async def _cancelar(cliente, tenant, doc: Doc, chave: str, justificativa: str = JUSTIFICATIVA):
    return await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": justificativa},
        headers=tenant["cabecalho"],
    )


def _sefaz(estado, doc: Doc, chave: str, enviados: list[str], *, cstat: str, eventos: str = ""):
    """Consulta responde `cstat` com os eventos dados; qualquer evento enviado volta 631."""
    doc.autorizador(
        estado,
        enviados=enviados,
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave, cstat=cstat, eventos=eventos),
        evento=lambda corpo: doc.comum.ret_evento(chave, cstat="631", protocolo=None),
    )


async def _com_631(cliente, tenant, transporte_falso, doc: Doc) -> tuple[str, bytes, list[str]]:
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, enviados, cstat="100")
    resposta = await _cancelar(cliente, tenant, doc, chave)
    assert (resposta.json()["aceito"], resposta.json()["duplicado"]) == (False, True), resposta.text
    registro = await _unico(NfeEvento)
    assert registro.cstat == "631" and registro.proc_evento is None
    assert enviados == ["evento", "consulta"], "o 631 vai à consulta, nunca reenvia"
    situacao = await cliente.get(f"/v1/{doc.slug}/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is False, "o 631 sem prova não cancela"
    return chave, registro.xml_evento.encode(), enviados


# ------------------------------------------------------------------------------- retorno incompleto


async def test_prot_sem_infprot_na_recepcao_fica_sem_confirmacao(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    prot = f'<prot{doc.perfil.radical} versao="1.00"/>'.encode()
    doc.autorizador(
        transporte_falso,
        recepcao=lambda corpo: doc.ret_autorizacao(
            doc.comum.chave_do_envio(corpo), com_protocolo=False
        ).replace(b"</xMotivo>", b"</xMotivo>" + prot),
    )

    resposta = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["autorizado"], resposta.json()["sem_confirmacao"]) == (False, True)


async def test_consulta_com_evento_de_sequencia_nao_numerica_nao_derruba(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    radical = doc.perfil.radical
    estranho = (
        f'<procEvento{radical} versao="1.00"><evento{radical}><infEvento><tpEvento>110111</tpEvento>'
        f"<nSeqEvento>x</nSeqEvento></infEvento></evento{radical}></procEvento{radical}>"
    )
    doc.autorizador(
        transporte_falso,
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave, cstat="101", eventos=estranho),
    )

    resposta = await _consultar(cliente, tenant, doc, chave)

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cancelado"], resposta.json()["situacao_incerta"]) == (False, True)


# ------------------------------------------------------------------------------- consulta pela v1


async def test_consulta_exige_escopo_de_transmissao_e_grava_trilha(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    doc.autorizador(
        transporte_falso,
        enviados=enviados,
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave),
    )

    consultada = await _consultar(cliente, tenant, doc, chave)

    assert consultada.status_code == 200, consultada.text
    trilha = await _unico(AuditoriaEvento, AuditoriaEvento.acao == f"{doc.slug}.consultar")
    assert (trilha.recurso_id, trilha.resultado, trilha.detalhe["chave"]) == (chave, "100", chave)

    # Só `emissao` abre a transmissão: chave sem lista, só de leitura ou só com outros escopos não consulta.
    for escopos in (None, ["leitura"], ["eventos", "recebidos"], []):
        await sessao_db.execute(update(Tenant).values(api_key_escopos=escopos))
        await sessao_db.commit()
        enviados.clear()
        sem_escopo = await _consultar(cliente, tenant, doc, chave)

        assert sem_escopo.status_code == 403, (escopos, sem_escopo.text)
        assert sem_escopo.json()["codigo"] == "ESCOPO_INSUFICIENTE", escopos
        assert enviados == [], escopos

    await sessao_db.execute(update(Tenant).values(api_key_escopos=["emissao"]))
    await sessao_db.commit()
    so_emissao = await _consultar(cliente, tenant, doc, chave)

    assert so_emissao.status_code == 200, so_emissao.text
    assert enviados, "com o escopo `emissao` a consulta chega ao autorizador"


# ------------------------------------------------------------------------------------- status


@pytest.mark.parametrize("falha", ["fault", "queda", "circuito"])
async def test_status_pelo_circuito_da_uf(
    cliente, sessao_db, transporte_falso, monkeypatch, doc, falha
) -> None:
    from app.core.circuit import CircuitoAberto
    from app.dfe_servicos import v1

    tenant = await doc.tenant(cliente, sessao_db)
    enviados: list[str] = []

    def responde(corpo: bytes) -> bytes:
        if falha == "queda":
            raise TimeoutError("sem resposta")
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )

    doc.autorizador(transporte_falso, enviados=enviados, status=responde)
    if falha == "circuito":

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(10)

        monkeypatch.setattr(v1, "executar", aberto)

    resposta = await cliente.get(
        f"{doc.rota_status}?uf=RS&ambiente=homologacao", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == {"fault": 502, "queda": 504, "circuito": 504}[falha]
    assert (enviados == []) is (falha == "circuito")


async def test_status_em_operacao_com_observacao(cliente, sessao_db, transporte_falso, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, status=lambda corpo: doc.ret_status(cstat="107"))

    resposta = await cliente.get(
        f"{doc.rota_status}?uf=RS&ambiente=homologacao", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cstat"], resposta.json()["em_operacao"]) == ("107", True)


# ----------------------------------------------------------------------------------- numeração


async def test_numero_da_rejeitada_so_volta_para_o_mesmo_emitente(cliente, sessao_db, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    rota = f"/v2/{doc.slug}/documentos"

    async def emitir(corpo):
        resposta = await cliente.post(
            rota,
            json=corpo,
            headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
        )
        return resposta.json()

    filial = doc.comum.emitente(CNPJ="11222333000262")
    assert (await emitir(doc.pedido_v2()))["numero"] == 1
    rejeitada = doc.pedido_v2(cenario_simulacao="rejeitar")
    assert (await emitir(rejeitada))["numero"] == 2

    substituta = await emitir(
        doc.pedido_v2(emitente=filial, substitui_referencia=rejeitada["referencia"])
    )
    seguinte = await emitir(doc.pedido_v2(emitente=filial))

    assert substituta["estado"] == "autorizado", substituta
    assert (substituta["numero"], seguinte["numero"]) == (1, 2)


# ---------------------------------------------------------------- cancelamento: 101, 631, prova


async def test_101_sem_o_evento_deixa_incerta_e_o_evento_resolve(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave, assinado, enviados = await _com_631(cliente, tenant, transporte_falso, doc)

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101")
    incerta = (await _consultar(cliente, tenant, doc, chave)).json()

    assert (incerta["cancelado"], incerta["situacao_incerta"], incerta["autorizado"]) == (
        False,
        True,
        False,
    )
    assert incerta["cstat"] == "100", "o 101 da consulta não troca a prova gravada"
    antes = len(enviados)
    assert (await _cancelar(cliente, tenant, doc, chave)).json()["aceito"] is False
    assert enviados[antes:] == ["consulta"], "a repetição consulta, nunca reenvia"

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101", eventos=doc.proc(assinado, chave))
    resolvida = (await _consultar(cliente, tenant, doc, chave)).json()

    assert (resolvida["cancelado"], resolvida["situacao_incerta"]) == (True, False)


async def test_cancelamento_novo_de_nota_incerta_e_recusado_sem_ir_a_rede(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, enviados, cstat="101")
    assert (await _consultar(cliente, tenant, doc, chave)).json()["situacao_incerta"] is True
    enviados.clear()

    recusado = await _cancelar(cliente, tenant, doc, chave)

    assert recusado.status_code == 409, recusado.text
    assert "reconsulte" in recusado.json()["detail"]
    assert enviados == []


VARIACOES = {
    "pedido-de-outra-chave": {"pedido": ("{ch}>{chave}<", "{ch}>" + OUTRA_CHAVE + "<")},
    "pedido-de-producao": {"pedido": ("<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>")},
    "retorno-de-outra-chave": {"retorno": {"chave": OUTRA_CHAVE}},
    "retorno-de-producao": {"retorno": {"tp_amb": "1"}},
    "retorno-com-sequencia-2": {"retorno": {"nSeqEvento": "2"}},
    "retorno-136-nao-vinculado": {"retorno": {"cstat": "136"}},
    "retorno-sem-protocolo": {"retorno": {"protocolo": None}},
}


@pytest.mark.parametrize("variacao", list(VARIACOES), ids=list(VARIACOES))
async def test_evento_que_nao_prova_este_cancelamento_nao_cancela(
    cliente, sessao_db, transporte_falso, doc, variacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave, assinado, enviados = await _com_631(cliente, tenant, transporte_falso, doc)
    dado = VARIACOES[variacao]
    texto = assinado.decode()
    if "pedido" in dado:
        velho, novo = (parte.format(ch=doc.perfil.ch, chave=chave) for parte in dado["pedido"])
        assert velho in texto
        texto = texto.replace(velho, novo)
    retorno = dict(dado.get("retorno", {}))
    alvo = retorno.pop("chave", chave)
    falso = doc.proc(texto, alvo, **retorno)

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101", eventos=falso)
    resposta = await _consultar(cliente, tenant, doc, chave)

    assert (resposta.json()["cancelado"], resposta.json()["situacao_incerta"]) == (False, True)
    assert (await _unico(NfeEvento)).proc_evento is None


async def test_631_com_a_prova_na_consulta_cancela_mesmo_sem_o_101(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave, assinado, enviados = await _com_631(cliente, tenant, transporte_falso, doc)

    _sefaz(transporte_falso, doc, chave, enviados, cstat="100", eventos=doc.proc(assinado, chave))
    repetido = await _cancelar(cliente, tenant, doc, chave)

    assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, True)
    assert enviados == ["evento", "consulta", "consulta"]
    assert (await _unico(FiscalDocument)).cancelado_em is not None


async def test_cancelamento_feito_por_outro_meio_e_gravado_pela_consulta(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave, assinado, enviados = await _com_631(cliente, tenant, transporte_falso, doc)
    await sessao_db.execute(delete(NfeEvento))
    await sessao_db.commit()

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101", eventos=doc.proc(assinado, chave))
    resposta = await _consultar(cliente, tenant, doc, chave)

    assert resposta.json()["cancelado"] is True, resposta.text
    gravado = await _unico(NfeEvento)
    assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == ("110111", 1, "135")
    assert f"<evento{doc.perfil.radical}" in (gravado.xml_evento or "")


async def test_repeticao_depois_da_queda_reenvia_o_mesmo_evento_e_outra_justificativa_e_409(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    from app.dfe_servicos import servico

    class Relogio(datetime):
        atual = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            cls.atual += timedelta(minutes=1)
            return cls.atual

    monkeypatch.setattr(servico, "datetime", Relogio)
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[bytes] = []

    def evento_do_envio(corpo: bytes) -> bytes:
        no = etree.fromstring(corpo).find(f".//{{{doc.ns}}}{doc.perfil.evento_raiz}")
        assert no is not None
        return etree.tostring(no, method="c14n")

    def cai(corpo: bytes) -> bytes:
        enviados.append(evento_do_envio(corpo))
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await _cancelar(cliente, tenant, doc, chave)).status_code == 504
    divergente = await _cancelar(cliente, tenant, doc, chave, "faturamento emitido em duplicidade")
    assert divergente.status_code == 409 and divergente.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    def registra(corpo: bytes) -> bytes:
        enviados.append(evento_do_envio(corpo))
        return doc.comum.ret_evento(chave)

    doc.autorizador(transporte_falso, evento=registra)
    repetido = await _cancelar(cliente, tenant, doc, chave)

    assert repetido.json()["comprovado"] is True, repetido.text
    assert len(enviados) == 2 and enviados[0] == enviados[1]
    outra = await _cancelar(cliente, tenant, doc, chave, "faturamento emitido em duplicidade")
    assert outra.status_code == 409 and outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"


async def test_v2_101_sem_o_evento_deixa_incerto_e_o_evento_resolve(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    assert emitido.json()["estado"] == "autorizado", emitido.text
    chave = emitido.json()["chave"]
    ref = f"{rota}/{corpo['referencia']}"
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, enviados, cstat="100")
    evento = {
        "tipo": "cancelamento",
        "idempotencia": "a" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    incerto = await cliente.post(f"{ref}/eventos", json=evento, headers=tenant["cabecalho"])
    assert incerto.json()["estado"] == "situacao_incerta", incerto.text
    assert (await _unico(DocumentoV2)).estado == "cancelamento_pendente"
    assinado = (await _unico(NfeEvento)).xml_evento

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101")
    reconsulta = await cliente.post(f"{ref}/reconsultar", headers=tenant["cabecalho"])
    assert reconsulta.json()["estado"] == "situacao_incerta", reconsulta.text
    novo = await cliente.post(
        f"{ref}/eventos", json={**evento, "idempotencia": "b" * 32}, headers=tenant["cabecalho"]
    )
    assert novo.status_code == 409

    _sefaz(transporte_falso, doc, chave, enviados, cstat="101", eventos=doc.proc(assinado, chave))
    cancelado = await cliente.post(f"{ref}/reconsultar", headers=tenant["cabecalho"])

    assert cancelado.json()["estado"] == "cancelado", cancelado.text
    repetido = await cliente.post(f"{ref}/eventos", json=evento, headers=tenant["cabecalho"])
    assert repetido.json()["estado"] == "registrado", repetido.text
