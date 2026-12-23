"""ONB-222 pela rota: limite por tipo, vale a última, prova do evento (ONB-031) e o XML dele.

Fontes: Ajuste SINIEF 07/05, cláusula 15-C, §2º (redação do Ajuste 43/23), e NT 2020.001 v1.60, item 3.E (duas de cada
conclusiva, com o exemplo confirma, desconhece, confirma), 6.3.8 (H01, H02) e 6.3.9 (135 e 136 são registro). O `an`
e o `endpoints_an` são os de `tests/test_recebidos_rotas.py`; o retorno passa no XSD oficial.
"""

from __future__ import annotations

import asyncio

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from lxml import etree
from sqlalchemy import select, update

from tests.recebidos_comum import (
    NS,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    conferir,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_recebidos_rotas import JUSTIFICATIVA, _sincronizar, an, endpoints_an
from tests.trava_controlada import ate, controlar_trava

__all__ = ["an", "endpoints_an"]

CODIGOS = {
    "ciencia": "210210",
    "confirmacao": "210200",
    "desconhecimento": "210220",
    "nao_realizada": "210240",
}
REGISTRO = "2026-12-12T13:00:01Z"


@pytest.fixture
async def recebida(cliente, tenant_pronto, endpoints_an, an) -> str:
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200
    return chave(1)


async def manifestar(cliente, dados, chave_nfe: str, tipo: str, justificativa: str | None = None):
    corpo = {"tipo": tipo} | ({"justificativa": justificativa} if justificativa else {})
    return await cliente.post(
        f"/v2/recebidos/{chave_nfe}/manifestacao", json=corpo, headers=dados["cabecalho"]
    )


def _canonico(no: etree._Element | None) -> bytes:
    assert no is not None
    return etree.tostring(no, method="c14n", exclusive=True)


def responder(an, chave_nfe: str, tipo: str, sequencia: int = 1, cstat: str = "135") -> None:
    an.eventos.append(
        ret_env_evento(chave_nfe, tipo=CODIGOS[tipo], sequencia=sequencia, cstat=cstat)
    )


async def test_onb_222_confirma_desconhece_confirma_e_a_terceira_do_mesmo_tipo_e_recusada(
    cliente, tenant_pronto, an, recebida
) -> None:
    """O exemplo da NT, item 3.E: três conclusivas válidas, e a última é a que vale."""
    passos = [
        ("confirmacao", 1),
        ("desconhecimento", 1),
        ("confirmacao", 2),
        ("desconhecimento", 2),
    ]
    for tipo, sequencia in passos:
        responder(an, recebida, tipo, sequencia)
        feita = await manifestar(cliente, tenant_pronto, recebida, tipo)
        assert feita.status_code == 200, feita.text
        assert (feita.json()["sequencia"], feita.json()["ja_estava_registrada"]) == (
            sequencia,
            False,
        )
        assert feita.json()["documento"]["manifestacao"] == tipo
        enviado = etree.fromstring(an.pedidos[-1][1])
        assert enviado.findtext(f".//{{{NS}}}nSeqEvento") == str(sequencia)
        # A mesma, repetida em seguida, é a que vale: não sai de novo.
        repetida = await manifestar(cliente, tenant_pronto, recebida, tipo)
        assert repetida.json()["ja_estava_registrada"] is True
        assert repetida.json()["sequencia"] == sequencia
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 4

    terceira = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert (terceira.status_code, terceira.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    ), terceira.text
    assert "594" in terceira.json()["detail"]
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 4, "a recusa é local"
    # O limite é de cada tipo: a que ainda não foi usada passa.
    responder(an, recebida, "nao_realizada")
    outra = await manifestar(cliente, tenant_pronto, recebida, "nao_realizada", JUSTIFICATIVA)
    assert outra.json()["documento"]["manifestacao"] == "nao_realizada", outra.text


async def test_onb_222_prova_do_evento_e_xml_por_rota(
    cliente, sessao_db, tenant_pronto, an, recebida
) -> None:
    cab = tenant_pronto["cabecalho"]
    responder(an, recebida, "confirmacao")
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert feita["estado"] == "registrado"
    assert feita["prova_evento"] == {
        "cStat": "135",
        "xMotivo": "Evento processado",
        "nProt": "891260000000001",
        "tpEvento": "210200",
        "nSeqEvento": "1",
        "dhRegEvento": "2026-12-12T10:00:01-03:00",
        "chave": recebida,
        "tpAmb": "2",
    }
    # A data é a do registro na autoridade, e não a do relógio local.
    assert feita["registrada_em"] == feita["documento"]["manifestacao_em"] == REGISTRO
    repetida = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert repetida == {**feita, "ja_estava_registrada": True}

    lista = (await cliente.get(f"/v2/recebidos/{recebida}/eventos", headers=cab)).json()
    assert lista == [
        {
            "tipo": "confirmacao",
            "tipo_evento": "210200",
            "sequencia": 1,
            "estado": "registrado",
            "prova_evento": feita["prova_evento"],
        }
    ]
    xml = await cliente.get(f"/v2/recebidos/{recebida}/eventos/confirmacao/1/xml", headers=cab)
    assert xml.status_code == 200, xml.text
    conferir(xml.content, "nfe-manifestacao-1.00", "procConfRecebtoNFe_v1.00.xsd")
    enviado = etree.fromstring(an.pedidos[-1][1]).find(f".//{{{NS}}}evento")
    servido = etree.fromstring(xml.content).find(f"{{{NS}}}evento")
    assert _canonico(servido) == _canonico(enviado)
    for tipo, sequencia, codigo in (
        ("confirmacao", 2, "DOCUMENTO_SEM_XML_AUTORIZADO"),
        ("ciencia", 1, "DOCUMENTO_SEM_XML_AUTORIZADO"),
        ("desacordo", 1, "EVENTO_INEXISTENTE_NO_MODELO"),
    ):
        falta = await cliente.get(
            f"/v2/recebidos/{recebida}/eventos/{tipo}/{sequencia}/xml", headers=cab
        )
        assert falta.json()["codigo"] == codigo

    # Registro anterior à 0081: o protocolo prova, sem `dhRegEvento` nem XML.
    await sessao_db.execute(update(NfeManifestacao).values(proc_evento=None))
    await sessao_db.commit()
    [antiga] = (await cliente.get(f"/v2/recebidos/{recebida}/eventos", headers=cab)).json()
    assert antiga["estado"] == "registrado"
    assert antiga["prova_evento"] == {**feita["prova_evento"], "dhRegEvento": None}


async def test_onb_222_136_e_registro_e_573_nao_e_prova(
    cliente, tenant_pronto, an, recebida
) -> None:
    # 573: já há evento nessa sequência, sem protocolo no retorno. A nota não vira manifestada.
    responder(an, recebida, "ciencia", cstat="573")
    duplicada = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert duplicada.status_code == 200, duplicada.text
    assert duplicada.json()["estado"] == "situacao_incerta"
    assert duplicada.json()["ja_estava_registrada"] is True
    assert set(duplicada.json()["prova_evento"].values()) == {None}
    assert duplicada.json()["documento"]["manifestacao"] is None
    lista = await cliente.get(
        f"/v2/recebidos/{recebida}/eventos", headers=tenant_pronto["cabecalho"]
    )
    assert [item["estado"] for item in lista.json()] == ["situacao_incerta"]
    assert set(lista.json()[0]["prova_evento"].values()) == {None}
    xml = await cliente.get(
        f"/v2/recebidos/{recebida}/eventos/ciencia/1/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 409

    # A repetição sai na sequência seguinte e traz a prova (136: registrado, NF-e ainda não vinculada).
    responder(an, recebida, "ciencia", 2, cstat="136")
    provada = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert provada.status_code == 200, provada.text
    assert (provada.json()["estado"], provada.json()["sequencia"]) == ("registrado", 2)
    assert provada.json()["documento"]["manifestacao"] == "ciencia"


@pytest.mark.parametrize("justificativa", [None, JUSTIFICATIVA])
async def test_onb_222_desconhecimento_com_e_sem_justificativa(
    cliente, tenant_pronto, an, recebida, justificativa
) -> None:
    """O `e210220_v1.00.xsd` traz `xJust` opcional e a H01 só a cobra do 210240."""
    responder(an, recebida, "desconhecimento")
    feita = await manifestar(cliente, tenant_pronto, recebida, "desconhecimento", justificativa)
    assert feita.status_code == 200, feita.text
    enviado = etree.fromstring(an.pedidos[-1][1])
    assert enviado.findtext(f".//{{{NS}}}xJust") == justificativa


async def test_onb_222_ciencia_repetida_depois_da_conclusiva_nao_muda_a_que_vale(
    cliente, tenant_pronto, an, recebida
) -> None:
    for tipo in ("ciencia", "confirmacao"):
        responder(an, recebida, tipo)
        assert (await manifestar(cliente, tenant_pronto, recebida, tipo)).status_code == 200
    repetida = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert repetida.json()["ja_estava_registrada"] is True
    assert repetida.json()["documento"]["manifestacao"] == "confirmacao"
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 2


async def test_onb_222_queda_entre_o_aceite_e_a_linha_e_reparada_na_repeticao(
    cliente, sessao_db, tenant_pronto, an, recebida
) -> None:
    for tipo in ("desconhecimento", "confirmacao"):
        responder(an, recebida, tipo)
        assert (await manifestar(cliente, tenant_pronto, recebida, tipo)).status_code == 200
    await sessao_db.execute(update(DocumentoRecebido).values(manifestacao="desconhecimento"))
    await sessao_db.commit()
    repetida = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert repetida.json()["documento"]["manifestacao"] == "confirmacao"
    assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 2


async def test_onb_222_duas_iguais_ao_mesmo_tempo_gastam_uma_sequencia_so(
    app_teste, cliente, sessao_db, tenant_pronto, an, recebida, monkeypatch
) -> None:
    entrou, liberar = asyncio.Event(), asyncio.Event()
    trava = controlar_trava(monkeypatch)
    chamadas: list[bytes] = []

    class Lento:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append(corpo)
            entrou.set()
            await liberar.wait()
            return ret_env_evento(recebida, tipo=CODIGOS["confirmacao"], sequencia=len(chamadas))

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: Lento()
    primeira = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "confirmacao"))
    await ate(entrou, primeira)
    segunda = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "confirmacao"))
    await trava.ate_ficar_ocupada(segunda)
    liberar.set()
    respostas = [(await primeira).json(), (await segunda).json()]
    assert [item["ja_estava_registrada"] for item in respostas] == [False, True], respostas
    assert len(chamadas) == 1
    assert len((await sessao_db.scalars(select(NfeManifestacao))).all()) == 1
