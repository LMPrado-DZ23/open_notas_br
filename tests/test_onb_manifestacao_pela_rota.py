"""ONB-222 pela rota: limite por tipo, vale a última, prova do evento (ONB-031) e o XML dele.

Fontes: Ajuste SINIEF 07/05, cláusula 15-C, §2º (redação do Ajuste 43/23), e NT 2020.001 v1.60, item 3.E (duas de cada
conclusiva, com o exemplo confirma, desconhece, confirma), 6.3.8 (H01, H02) e 6.3.9 (135 e 136 são registro). O `an`
e o `endpoints_an` são os de `tests/test_recebidos_rotas.py`; o retorno passa no XSD oficial.
"""

from __future__ import annotations

import asyncio
import re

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
from tests.test_recebidos_rotas import FAULT, JUSTIFICATIVA, _sincronizar, an, endpoints_an
from tests.trava_controlada import ate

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


class _BaseNacional:
    """AN de mentira com memória: aceita cada (tipo, sequência) uma vez e responde 573 à repetição, como a base real."""

    def __init__(self) -> None:
        self.aceitos: list[tuple[str, int]] = []
        self.enviados: list[bytes] = []
        #: O próximo pedido: `perde` registra e some com a resposta; `cai` nem chega; um `cStat` recusa.
        self.proximo: str | None = None

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.enviados.append(corpo)
        raiz = etree.fromstring(corpo)
        chave_nfe, tipo, seq = (
            raiz.findtext(f".//{{{NS}}}{tag}") or "" for tag in ("chNFe", "tpEvento", "nSeqEvento")
        )
        como, self.proximo = self.proximo, None
        if como == "cai":
            raise TimeoutError("sem conexão")
        if como == "fault":
            return FAULT
        if como not in (None, "perde"):
            return ret_env_evento(chave_nfe, tipo=tipo, sequencia=int(seq), cstat=como)
        repetido = (tipo, int(seq)) in self.aceitos
        if not repetido:
            self.aceitos.append((tipo, int(seq)))
        if como == "perde":
            raise TimeoutError("resposta perdida")
        return ret_env_evento(
            chave_nfe, tipo=tipo, sequencia=int(seq), cstat="573" if repetido else "135"
        )


@pytest.fixture
def base(app_teste, recebida):
    nacional = _BaseNacional()
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: nacional
    return nacional


async def _eventos(cliente, dados, chave_nfe: str) -> list[tuple[str, int, str]]:
    lista = await cliente.get(f"/v2/recebidos/{chave_nfe}/eventos", headers=dados["cabecalho"])
    return [(item["tipo"], item["sequencia"], item["estado"]) for item in lista.json()]


async def test_onb_222_resposta_perdida_nao_registra_o_evento_duas_vezes_nem_gasta_o_limite(
    cliente, tenant_pronto, recebida, base
) -> None:
    cab = tenant_pronto["cabecalho"]
    base.proximo = "perde"
    caiu = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert (caiu.status_code, caiu.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert caiu.json()["pode_ter_sido_processada"] is True
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("confirmacao", 1, "situacao_incerta")
    ]
    detalhe = (await cliente.get(f"/v2/recebidos/{recebida}", headers=cab)).json()
    assert (detalhe["manifestacao"], detalhe["manifestacao_incerta"]) == (None, True)
    # Tentativa sem desfecho não entra no histórico da v1, que só tem registro.
    historico = await cliente.get(f"/v1/nfe/{recebida}/manifestacoes", headers=cab)
    assert historico.json()["manifestacoes"] == []

    for envios in (2, 2):  # o 573 não traz a prova, e depois dele nada mais sai
        repetida = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
        assert (repetida["estado"], repetida["sequencia"]) == ("situacao_incerta", 1)
        assert set(repetida["prova_evento"].values()) == {None}
        assert repetida["documento"]["manifestacao"] is None
        assert repetida["documento"]["manifestacao_incerta"] is True
        assert len(base.enviados) == envios
    assert base.enviados[0] == base.enviados[1], "a repetição manda o mesmo XML"
    assert base.aceitos == [("210200", 1)]
    xml = await cliente.get(f"/v2/recebidos/{recebida}/eventos/confirmacao/1/xml", headers=cab)
    assert xml.status_code == 409

    # O exemplo da NT, item 3.E, continua possível depois da queda.
    for tipo, sequencia in (("desconhecimento", 1), ("confirmacao", 2)):
        feita = (await manifestar(cliente, tenant_pronto, recebida, tipo)).json()
        assert (feita["estado"], feita["sequencia"]) == ("registrado", sequencia), feita
        assert feita["documento"]["manifestacao"] == tipo
        assert feita["documento"]["manifestacao_incerta"] is False
    assert base.aceitos == [("210200", 1), ("210220", 1), ("210200", 2)]


async def test_onb_222_tentativa_que_nao_chegou_sai_na_mesma_sequencia(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "cai"
    assert (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).status_code == 504
    # A recusa da nova tentativa não diz se a primeira chegou: a intenção fica, e a dúvida também.
    base.proximo = "596"
    recusada = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert recusada.json()["codigo"] == "MANIFESTACAO_RECUSADA"
    assert await _eventos(cliente, tenant_pronto, recebida) == [("ciencia", 1, "situacao_incerta")]
    feita = (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)
    assert base.aceitos == [("210210", 1)]


@pytest.mark.parametrize("como", ["596", "fault"])
async def test_onb_222_recusa_da_primeira_tentativa_nao_deixa_rastro_nem_gasta_sequencia(
    cliente, tenant_pronto, recebida, base, como
) -> None:
    base.proximo = como
    recusada = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert recusada.status_code in (422, 502), recusada.text
    assert await _eventos(cliente, tenant_pronto, recebida) == []
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)


async def test_onb_222_a_duvida_e_so_da_nota_e_do_ambiente_dela(
    cliente, sessao_db, tenant_pronto, an, recebida
) -> None:
    an.distribuicao.append(ret_dist("138", ult=2, maximo=3, docs=((2, res_nfe(chave(2))),)))
    assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200
    responder(an, recebida, "ciencia", cstat="573")
    await manifestar(cliente, tenant_pronto, recebida, "ciencia")

    async def incertas() -> dict[str, bool]:
        lista = await cliente.get("/v2/recebidos", headers=tenant_pronto["cabecalho"])
        return {item["chave"]: item["manifestacao_incerta"] for item in lista.json()["itens"]}

    assert await incertas() == {recebida: True, chave(2): False}
    await sessao_db.execute(update(NfeManifestacao).values(ambiente="1"))
    await sessao_db.commit()
    assert await incertas() == {recebida: False, chave(2): False}


async def test_onb_222_lote_recusado_sem_o_evento_e_recusa_e_nao_duvida(
    cliente, tenant_pronto, an, recebida
) -> None:
    lote = re.sub(rb"<retEvento .*</retEvento>", b"", ret_env_evento(recebida, tipo="210200"))
    an.eventos.append(lote.replace(b"<cStat>128<", b"<cStat>215<"))
    recusada = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert (recusada.json()["codigo"], recusada.json()["cstat"]) == ("MANIFESTACAO_RECUSADA", "215")
    assert await _eventos(cliente, tenant_pronto, recebida) == []


@pytest.mark.parametrize("repetiu", [False, True])
async def test_onb_222_conclusiva_posterior_em_duvida_tira_a_vigencia_da_anterior(
    cliente, tenant_pronto, recebida, base, repetiu
) -> None:
    """Vale a mais recente (Ajuste SINIEF 07/05, 15-C, §2º): a confirmação antiga não responde por um desconhecimento perdido."""
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    base.proximo = "perde"
    assert (
        await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    ).status_code == 504
    if repetiu:
        incerta = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
        assert (incerta["estado"], incerta["sequencia"]) == ("situacao_incerta", 1)
        assert incerta["documento"]["manifestacao_incerta"] is True
    lista = await cliente.get("/v2/recebidos", headers=tenant_pronto["cabecalho"])
    assert lista.json()["itens"][0]["manifestacao_incerta"] is True

    de_novo = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (de_novo["estado"], de_novo["ja_estava_registrada"], de_novo["sequencia"]) == (
        "registrado",
        False,
        2,
    )
    assert base.aceitos[-1] == ("210200", 2), "no autorizador, a última é a confirmação"
    assert de_novo["documento"]["manifestacao_incerta"] is False

    # O desconhecimento perdido tinha chegado, e a confirmação veio depois: pedi-lo de novo é o segundo dele.
    outra_vez = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (outra_vez["estado"], outra_vez["sequencia"]) == ("registrado", 2), outra_vez
    assert base.aceitos[-1] == ("210220", 2)
    assert outra_vez["documento"]["manifestacao"] == "desconhecimento"


async def test_onb_222_duvida_posterior_nao_libera_a_sequencia_seguinte_de_quem_esta_em_573(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "perde"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")  # 573
    base.proximo = "cai"
    assert (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).status_code == 504
    antes = len(base.enviados)
    ainda = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (ainda["estado"], ainda["sequencia"]) == ("situacao_incerta", 1)
    assert len(base.enviados) == antes and base.aceitos == [("210220", 1)]


async def test_onb_222_tentativa_antiga_que_so_chega_agora_e_a_que_vale(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    agora = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (agora["estado"], agora["sequencia"]) == ("registrado", 1)
    repetida = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert repetida["ja_estava_registrada"] is True
    assert base.aceitos == [("210200", 1), ("210220", 1)]


async def test_onb_222_136_e_registro(cliente, tenant_pronto, an, recebida) -> None:
    responder(an, recebida, "ciencia", cstat="136")
    provada = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert (provada.json()["estado"], provada.json()["cstat"]) == ("registrado", "136")
    assert provada.json()["documento"]["manifestacao"] == "ciencia"


@pytest.mark.parametrize(
    ("de", "para"),
    [
        (b"<dhRegEvento>2026-12-12T10:00:01-03:00</dhRegEvento>", b""),
        (b"<chNFe>", b"<chNFe>9"),
        (b"<retEvento versao", b"<outro versao"),
    ],
)
async def test_onb_222_135_fora_do_leiaute_ou_de_outro_evento_nao_e_prova(
    cliente, tenant_pronto, an, recebida, de, para
) -> None:
    resposta = ret_env_evento(recebida, tipo="210200")
    assert de in resposta
    trocada = resposta.replace(de, para).replace(
        b"</retEvento>", b"</outro>" if b"outro" in para else b"</retEvento>"
    )
    an.eventos.append(trocada)
    duvidosa = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert (duvidosa.status_code, duvidosa.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("confirmacao", 1, "situacao_incerta")
    ]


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


@pytest.mark.parametrize("outro", ["confirmacao", "desconhecimento"])
async def test_onb_222_com_uma_na_rede_nenhuma_outra_conclusiva_sai(
    app_teste, cliente, sessao_db, tenant_pronto, recebida, outro
) -> None:
    entrou, liberar = asyncio.Event(), asyncio.Event()
    chamadas: list[bytes] = []

    class Lento:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append(corpo)
            if len(chamadas) == 1:  # um segundo envio é o defeito: não prende o teste
                entrou.set()
                await liberar.wait()
            return ret_env_evento(recebida, tipo=CODIGOS["confirmacao"])

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: Lento()
    primeira = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "confirmacao"))
    await ate(entrou, primeira)
    # A trava não fica aberta durante a rede: a resposta é imediata.
    segunda = await manifestar(cliente, tenant_pronto, recebida, outro)
    assert (segunda.status_code, segunda.json()["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    liberar.set()
    assert (await primeira).json()["estado"] == "registrado"
    assert len(chamadas) == 1
    assert len((await sessao_db.scalars(select(NfeManifestacao))).all()) == 1
