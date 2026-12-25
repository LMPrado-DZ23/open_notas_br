"""ONB-222 pela rota: limite por tipo, vale a última, prova do evento (ONB-031) e o XML dele.

Fontes: Ajuste SINIEF 07/05, cláusula 15-C, §2º (redação do Ajuste 43/23), e NT 2020.001 v1.60, item 3.E (duas de cada
conclusiva, com o exemplo confirma, desconhece, confirma), 6.3.8 (H01, H02) e 6.3.9 (135 e 136 são registro). O `an`
e o `endpoints_an` são os de `tests/test_recebidos_rotas.py`; o retorno passa no XSD oficial.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_manifestacao as v1
from app.api.v2 import recebidos as rota
from app.certificates.cofre import ErroCertificado
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.db.session import obter_sessionmaker
from app.nfe import manifestacao_servico
from app.nfe.manifestacao_servico import SEM_OUTRA_SEQUENCIA
from app.recebidos.manifestacao_nfe import acertar_nota
from lxml import etree
from sqlalchemy import delete, select, text, update

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_INTERESSADO,
    NS,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    conferir,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_recebidos_rotas import AGORA, FAULT, JUSTIFICATIVA, _sincronizar, an, endpoints_an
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
            "ambiente": "homologacao",
            "estado": "registrado",
            "cstat": "135",
            "nova_sequencia_declarada": False,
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
    # O 290 é da assinatura, conferida antes da duplicidade: não diz se a primeira tentativa chegou.
    base.proximo = "290"
    recusada = await manifestar(cliente, tenant_pronto, recebida, "ciencia")
    assert recusada.json()["codigo"] == "MANIFESTACAO_RECUSADA"
    assert await _eventos(cliente, tenant_pronto, recebida) == [("ciencia", 1, "situacao_incerta")]
    feita = (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)
    assert base.aceitos == [("210210", 1)]


@pytest.mark.parametrize("cstat", ["575", "594", "595", "596", "650", "651", "655"])
async def test_onb_222_recusa_posterior_a_duplicidade_prova_que_o_envio_anterior_nao_registrou(
    cliente, tenant_pronto, recebida, base, cstat
) -> None:
    """NT 2020.001 v1.60, p. 15 e 16: o autorizador confere a duplicidade (573) antes destas regras."""
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", True)
    base.proximo = cstat
    recusada = await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    assert (recusada.json()["codigo"], recusada.json()["cstat"]) == ("MANIFESTACAO_RECUSADA", cstat)
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    assert await _eventos(cliente, tenant_pronto, recebida) == [("confirmacao", 1, "registrado")]
    # A confirmação voltou a ser a que vale, e a sequência do desconhecimento ficou livre.
    enviados = len(base.enviados)
    vale = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (vale["ja_estava_registrada"], len(base.enviados)) == (True, enviados)
    outra = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (outra["estado"], outra["sequencia"]) == ("registrado", 1)


@pytest.mark.parametrize("registrou", [False, True])
async def test_onb_222_fault_fica_sem_resposta_e_a_repeticao_sai_na_mesma_sequencia(
    cliente, tenant_pronto, recebida, base, registrou
) -> None:
    """Regra única do SOAP Fault em evento: ele não prova que a manifestação ficou de fora, e a intenção fica."""
    base.proximo = "fault"
    falha = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert falha.status_code == 504, falha.text
    corpo = falha.json()
    assert (corpo["codigo"], corpo["pode_ter_sido_processada"]) == ("AUTORIZADOR_INACESSIVEL", True)
    assert "mesma justificativa" in corpo["proxima_acao"]
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("confirmacao", 1, "situacao_incerta")
    ]
    assert await _nota(cliente, tenant_pronto, recebida) == (None, True)
    # Outro texto não sai por cima da dúvida; a repetição resolve, com registro ou com 573.
    outra = await manifestar(cliente, tenant_pronto, recebida, "nao_realizada", JUSTIFICATIVA)
    assert outra.status_code == 200, outra.text
    if registrou:
        base.aceitos.append(("210200", 1))
    enviados = len(base.enviados)
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert len(base.enviados) > enviados
    # Registrada antes da outra conclusiva (573), pedi-la de novo é evento novo; senão, é a mesma sequência.
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 2 if registrou else 1)


async def test_onb_222_fault_pela_v1_e_504_e_deixa_a_intencao(
    cliente, tenant_pronto, recebida, base, app_teste
) -> None:
    app_teste.dependency_overrides[v1.obter_transporte] = lambda: base

    async def pela_v1():
        return await cliente.post(
            f"/v1/nfe/{recebida}/manifestar",
            json={"tipo": "210200"},
            headers=tenant_pronto["cabecalho"],
        )

    base.proximo = "fault"
    falha = await pela_v1()
    assert falha.status_code == 504, falha.text
    assert falha.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert falha.json()["pode_ter_sido_processada"] is True
    assert falha.json()["proxima_acao"] == "repita o mesmo pedido, com a mesma justificativa"
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("confirmacao", 1, "situacao_incerta")
    ]
    feita = await pela_v1()
    assert (feita.status_code, feita.json()["cstat"], feita.json()["sequencia"]) == (200, "135", 1)


async def _pela_v1(cliente, dados, chave_nfe: str, tipo: str):
    return await cliente.post(
        f"/v1/nfe/{chave_nfe}/manifestar", json={"tipo": CODIGOS[tipo]}, headers=dados["cabecalho"]
    )


@pytest.mark.parametrize(
    ("cstat", "acao"),
    [
        ("596", "Prazo vencido não se corrige"),
        ("108", "repita a mesma manifestação"),
        ("999", "leve o `xMotivo` ao suporte do autorizador"),
        ("998", None),
    ],
    ids=["prazo", "paralisado", "nao_catalogado", "fora_da_fonte_oficial"],
)
async def test_onb_222_recusa_pela_v1_traz_cstat_motivo_e_orientacao(
    cliente, tenant_pronto, recebida, base, app_teste, cstat, acao
) -> None:
    """O mesmo erro do `/v2`: `MANIFESTACAO_RECUSADA`, com o código do autorizador num campo, e não só no texto."""
    app_teste.dependency_overrides[v1.obter_transporte] = lambda: base
    base.proximo = cstat
    recusada = await _pela_v1(cliente, tenant_pronto, recebida, "confirmacao")
    assert recusada.status_code == 422, recusada.text
    corpo = recusada.json()
    assert (corpo["codigo"], corpo["cstat"]) == ("MANIFESTACAO_RECUSADA", cstat)
    assert corpo["motivo"] and corpo["motivo"] in corpo["detail"]
    base.proximo = cstat
    pela_v2 = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert pela_v2.json().get("orientacao") == corpo.get("orientacao")
    if acao is None:
        assert corpo.get("orientacao") is None
    else:
        assert acao in corpo["orientacao"]["acao"]


async def test_onb_222_a1_que_nao_abre_a_conexao_nao_deixa_a_intencao(
    cliente, tenant_pronto, recebida, app_teste
) -> None:
    """O A1 falha na conexão mTLS, depois da intenção gravada: nada saiu, e a nota não fica em dúvida."""

    class NaoAbre:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroCertificado("o A1 não abriu")

    app_teste.dependency_overrides[rota.obter_transporte] = NaoAbre
    falha = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert falha.status_code == 422, falha.text
    assert await _eventos(cliente, tenant_pronto, recebida) == []
    nota = await cliente.get(f"/v2/recebidos/{recebida}", headers=tenant_pronto["cabecalho"])
    assert nota.json()["manifestacao_incerta"] is False


async def test_onb_222_prazo_da_ciencia_so_le_a_nota_do_proprio_tenant(
    cliente, sessao_db, tenant_pronto, recebida, base, app_teste
) -> None:
    """A data da autorização é a da nota deste tenant: a que outro recebeu, com a mesma chave, não recusa nada aqui."""
    app_teste.dependency_overrides[v1.obter_transporte] = lambda: base
    await sessao_db.execute(
        update(DocumentoRecebido).values(autorizado_em=datetime(2026, 1, 5, 12, tzinfo=UTC))
    )
    await sessao_db.commit()
    propria = await _pela_v1(cliente, tenant_pronto, recebida, "ciencia")
    assert propria.json()["codigo"] == "EVENTO_FORA_DO_PRAZO", propria.text
    assert base.enviados == []

    outro = await tenant_com_escopo(cliente)
    await sessao_db.execute(
        update(DocumentoRecebido).values(tenant_id=uuid.UUID(outro["tenant"]["id"]))
    )
    await sessao_db.commit()
    alheia = await _pela_v1(cliente, tenant_pronto, recebida, "ciencia")
    assert (alheia.status_code, len(base.enviados)) == (200, 1), alheia.text


async def test_onb_222_recusa_da_primeira_tentativa_nao_deixa_rastro_nem_gasta_sequencia(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "596"
    recusada = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert recusada.status_code == 422, recusada.text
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


async def _nota(cliente, dados, chave_nfe: str) -> tuple[str | None, bool]:
    corpo = (await cliente.get(f"/v2/recebidos/{chave_nfe}", headers=dados["cabecalho"])).json()
    return corpo["manifestacao"], corpo["manifestacao_incerta"]


async def test_onb_222_reenvio_antigo_que_perde_a_resposta_poe_a_nota_em_duvida(
    cliente, tenant_pronto, recebida, base
) -> None:
    """A ordem é a do último envio que pode ter registrado o evento, e não a da primeira tentativa."""
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    base.proximo = "perde"
    assert (
        await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    ).status_code == 504
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", True)

    # Há envio sem resposta depois da confirmação: o 573 não libera o segundo desconhecimento.
    for _ in range(2):
        ainda = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
        assert (ainda["estado"], ainda["sequencia"]) == ("situacao_incerta", 1)
    assert base.aceitos == [("210200", 1), ("210220", 1)]
    # A confirmação antiga não responde pela nota: pedida de novo, sai e passa a ser a última.
    de_novo = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (de_novo["ja_estava_registrada"], de_novo["sequencia"]) == (False, 2)
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    # Agora todos os envios sem resposta do desconhecimento são anteriores a ela: pedi-lo é evento novo.
    outra = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (outra["estado"], outra["sequencia"]) == ("registrado", 2)
    assert base.aceitos == [("210200", 1), ("210220", 1), ("210200", 2), ("210220", 2)]


async def test_onb_222_fault_no_reenvio_poe_a_nota_em_duvida(
    cliente, tenant_pronto, recebida, base
) -> None:
    """O reenvio com Fault pode ter registrado o desconhecimento depois da confirmação: a última é que está em dúvida."""
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    base.proximo = "fault"
    falha = await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    assert falha.status_code == 504, falha.text
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", True)
    resolvida = (await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")).json()
    assert (resolvida["estado"], resolvida["sequencia"]) == ("registrado", 1)
    assert await _nota(cliente, tenant_pronto, recebida) == ("desconhecimento", False)


async def test_onb_222_prazo_vale_para_evento_novo_e_nao_para_o_reenvio_da_duvida(
    cliente, tenant_pronto, recebida, base, app_teste
) -> None:
    """Autorizada em 01/12/2026: a ciência vai até 11/12. O reenvio da tentativa sem resposta diz se ela chegou."""

    def em(dia: int) -> None:
        app_teste.dependency_overrides[rota.agora] = lambda: datetime(
            2026, 12, dia, 15, 0, tzinfo=UTC
        )

    em(11)
    base.proximo = "cai"
    assert (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).status_code == 504
    em(12)
    pendente = (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).json()
    assert (pendente["estado"], pendente["sequencia"]) == ("registrado", 1)
    enviados = len(base.enviados)
    # Já registrada, a repetição só devolve a gravada, com o prazo vencido ou não.
    assert (await manifestar(cliente, tenant_pronto, recebida, "ciencia")).status_code == 200
    assert len(base.enviados) == enviados


async def test_onb_222_reenvio_que_nao_registrou_nada_nao_muda_a_ordem(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    base.proximo = "290"
    assert (
        await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    ).status_code >= 400
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    # O primeiro envio do desconhecimento segue sem resposta, na hora dele.
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("desconhecimento", 1, "situacao_incerta"),
        ("confirmacao", 1, "registrado"),
    ]
    repetida = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert repetida["ja_estava_registrada"] is True
    assert base.aceitos == [("210200", 1)]


async def test_onb_222_conclusivas_de_fora_e_a_nova_sequencia_por_decisao_declarada(
    cliente, sessao_db, tenant_pronto, recebida, base
) -> None:
    """Confirmada e desconhecida no portal; o destinatário quer confirmar de novo (NT 2020.001, item 3.E)."""
    base.aceitos = [("210200", 1), ("210220", 1), ("210240", 1)]
    for tipo in ("confirmacao", "desconhecimento", "nao_realizada", "confirmacao"):
        texto = JUSTIFICATIVA if tipo == "nao_realizada" else None
        parada = (await manifestar(cliente, tenant_pronto, recebida, tipo, texto)).json()
        assert (parada["estado"], parada["cstat"], parada["sequencia"]) == (
            "situacao_incerta",
            "573",
            1,
        )
        assert "registrar_nova_sequencia" in parada["proxima_acao"]
        assert parada["nova_sequencia_declarada"] is False
    assert len(base.enviados) == 3, "sem a declaração, nada mais sai"

    async def declarar(tipo: str = "confirmacao"):
        return await cliente.post(
            f"/v2/recebidos/{recebida}/manifestacao",
            json={"tipo": tipo, "registrar_nova_sequencia": True},
            headers=tenant_pronto["cabecalho"],
        )

    # A resposta da sequência 2 se perde: repetir o mesmo pedido a retoma, e não pede uma terceira.
    base.proximo = "cai"
    assert (await declarar()).status_code == 504
    feita = await declarar()
    assert feita.status_code == 200, feita.text
    assert (feita.json()["estado"], feita.json()["sequencia"]) == ("registrado", 2)
    assert feita.json()["nova_sequencia_declarada"] is True
    assert feita.json()["proxima_acao"] is None
    assert (await declarar()).json()["ja_estava_registrada"] is True
    assert base.aceitos[-1] == ("210200", 2)
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    lista = await cliente.get(
        f"/v2/recebidos/{recebida}/eventos", headers=tenant_pronto["cabecalho"]
    )
    assert [
        (e["tipo"], e["sequencia"], e["cstat"], e["nova_sequencia_declarada"]) for e in lista.json()
    ] == [
        ("confirmacao", 1, "573", False),
        ("desconhecimento", 1, "573", False),
        ("nao_realizada", 1, "573", False),
        ("confirmacao", 2, "135", True),
    ]
    trilha = (
        await sessao_db.scalars(
            select(AuditoriaEvento).where(
                AuditoriaEvento.acao == "nfe.manifestacao.nova_sequencia_declarada"
            )
        )
    ).all()
    assert [(item.recurso_id, item.detalhe["sequencia"]) for item in trilha] == [(recebida, "2")]


async def test_onb_222_segunda_sequencia_declarada_tambem_em_573_nao_abre_a_terceira(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.aceitos = [("210200", 1), ("210200", 2)]
    corpo = {"tipo": "confirmacao"}
    for esperado, extra in ((1, {}), (2, {"registrar_nova_sequencia": True})):
        feita = await cliente.post(
            f"/v2/recebidos/{recebida}/manifestacao",
            json={**corpo, **extra},
            headers=tenant_pronto["cabecalho"],
        )
        assert (feita.json()["cstat"], feita.json()["sequencia"]) == ("573", esperado)
    assert feita.json()["proxima_acao"] is None, "não há outra sequência a oferecer"
    repetida = await cliente.post(
        f"/v2/recebidos/{recebida}/manifestacao",
        json={**corpo, "registrar_nova_sequencia": True},
        headers=tenant_pronto["cabecalho"],
    )
    assert repetida.json() == feita.json(), "o mesmo pedido, a mesma resposta"
    assert len(base.enviados) == 2


OUTRO_TEXTO = "Nota de fornecedor que esta empresa nao conhece"


@pytest.mark.parametrize("tipo", ["nao_realizada", "desconhecimento"])
async def test_onb_222_outro_texto_nao_gasta_a_segunda_sequencia_sem_declaracao(
    cliente, sessao_db, tenant_pronto, recebida, base, tipo
) -> None:
    async def pedir(texto: str, **extra):
        return await cliente.post(
            f"/v2/recebidos/{recebida}/manifestacao",
            json={"tipo": tipo, "justificativa": texto, **extra},
            headers=tenant_pronto["cabecalho"],
        )

    base.proximo = "perde"
    assert (await pedir(JUSTIFICATIVA)).status_code == 504
    # Sem resposta: o outro texto espera o desfecho do primeiro.
    pendente = await pedir(OUTRO_TEXTO)
    assert (pendente.status_code, pendente.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert "outra justificativa" in pendente.json()["detail"]
    assert "justificativa original" in pendente.json()["proxima_acao"]
    assert len(base.enviados) == 1
    # Em 573: qualquer texto precisa da declaração.
    assert (await pedir(JUSTIFICATIVA)).json()["cstat"] == "573"
    parada = (await pedir(OUTRO_TEXTO)).json()
    assert (parada["estado"], parada["sequencia"]) == ("situacao_incerta", 1)
    assert "registrar_nova_sequencia=true" in parada["proxima_acao"]
    assert (len(base.enviados), base.aceitos) == (2, [(CODIGOS[tipo], 1)])
    declarada = (await pedir(OUTRO_TEXTO, registrar_nova_sequencia=True)).json()
    assert (declarada["sequencia"], declarada["nova_sequencia_declarada"]) == (2, True)


#: Passos de cada história: (tipo, justificativa, o que acontece na rede, declara nova sequência).
_HISTORIAS: dict[
    str, tuple[list[tuple[str, int]], list[tuple[str, str | None, str | None, bool]]]
] = {
    "resposta_perdida": (
        [],
        [
            ("confirmacao", None, "perde", False),
            ("confirmacao", None, None, False),
            ("desconhecimento", None, None, False),
            ("confirmacao", None, None, False),
        ],
    ),
    "tudo_de_fora": (
        [("210200", 1), ("210220", 1), ("210240", 1)],
        [
            ("confirmacao", None, None, False),
            ("desconhecimento", None, None, False),
            ("nao_realizada", JUSTIFICATIVA, None, False),
            ("confirmacao", None, "perde", True),
            ("confirmacao", None, None, True),
            ("confirmacao", None, None, False),
        ],
    ),
    "duas_de_fora": (
        [("210200", 1), ("210200", 2)],
        [
            ("confirmacao", None, None, False),
            ("confirmacao", None, None, True),
            ("confirmacao", None, None, True),
            ("confirmacao", None, None, False),
        ],
    ),
    "textos": (
        [],
        [
            ("nao_realizada", JUSTIFICATIVA, "perde", False),
            ("nao_realizada", OUTRO_TEXTO, None, False),
            ("nao_realizada", JUSTIFICATIVA, None, False),
            ("nao_realizada", OUTRO_TEXTO, "cai", True),
            ("nao_realizada", JUSTIFICATIVA, None, False),
            ("nao_realizada", OUTRO_TEXTO, None, False),
        ],
    ),
    "texto_pendente_na_ultima_sequencia_e_substituido": (
        [],
        [
            ("nao_realizada", JUSTIFICATIVA, None, False),
            ("nao_realizada", OUTRO_TEXTO, "perde", False),
            ("confirmacao", None, None, False),
            ("nao_realizada", JUSTIFICATIVA, None, False),
        ],
    ),
    "texto_pendente_substituido": (
        [],
        [
            ("desconhecimento", JUSTIFICATIVA, "perde", False),
            ("confirmacao", None, None, False),
            ("desconhecimento", OUTRO_TEXTO, None, False),
        ],
    ),
    "declaracao_indevida": (
        [],
        [
            ("confirmacao", None, None, True),
            ("confirmacao", None, "cai", False),
            ("confirmacao", None, None, True),
            ("confirmacao", None, None, False),
            ("confirmacao", None, None, True),
            ("desconhecimento", None, None, False),
            ("confirmacao", None, None, True),
        ],
    ),
    "limite": (
        [],
        [
            ("confirmacao", None, None, False),
            ("desconhecimento", None, None, False),
            ("confirmacao", None, None, False),
            ("desconhecimento", None, None, False),
            ("confirmacao", None, None, False),
            ("confirmacao", None, None, True),
        ],
    ),
}


@pytest.mark.parametrize("historia", _HISTORIAS)
async def test_onb_222_nenhuma_proxima_acao_leva_a_409(
    cliente, sessao_db, tenant_pronto, recebida, base, historia
) -> None:
    """Refaz a história até cada resposta que oferece um próximo passo, e segue o passo oferecido."""
    de_fora, passos = _HISTORIAS[historia]

    async def pedir(tipo: str, texto: str | None, declara: bool):
        corpo = {"tipo": tipo, "registrar_nova_sequencia": declara}
        return await cliente.post(
            f"/v2/recebidos/{recebida}/manifestacao",
            json=corpo | ({"justificativa": texto} if texto else {}),
            headers=tenant_pronto["cabecalho"],
        )

    ofertas = 0
    for ate_aqui in range(1, len(passos) + 1):
        await sessao_db.execute(delete(NfeManifestacao))
        await sessao_db.commit()
        base.aceitos = list(de_fora)
        for tipo, texto, rede, declara in passos[:ate_aqui]:
            base.proximo = rede
            resposta = await pedir(tipo, texto, declara)
            if rede == "perde" or rede == "cai":
                assert resposta.status_code == 504, resposta.text
                pendente = texto
        base.proximo = None
        acao = resposta.json().get("proxima_acao")
        if acao is None:
            continue
        ofertas += 1
        if acao == SEM_OUTRA_SEQUENCIA:
            assert resposta.status_code == 409
            continue
        if "registrar_nova_sequencia=true" in acao:
            seguida = await pedir(tipo, texto, True)
        elif "sem registrar_nova_sequencia" in acao:
            seguida = await pedir(tipo, texto, False)
        elif "justificativa original" in acao:
            seguida = await pedir(tipo, pendente, False)
        else:
            assert "repita o mesmo pedido" in acao, acao
            seguida = await pedir(tipo, texto, declara)
        assert seguida.status_code == 200, (historia, ate_aqui, acao, seguida.text)
    assert ofertas, "a história não ofereceu nenhum passo"


async def test_onb_222_relogio_que_recua_nao_muda_a_ordem(
    cliente, tenant_pronto, recebida, base, monkeypatch
) -> None:
    horas = iter(range(30))

    class Recuando(datetime):
        @classmethod
        def now(cls, tz=None):  # cada leitura é um minuto antes da anterior
            return datetime(2026, 12, 12, 15, 0, tzinfo=tz) - timedelta(minutes=next(horas))

    monkeypatch.setattr(manifestacao_servico, "datetime", Recuando)
    for tipo in ("confirmacao", "desconhecimento", "confirmacao", "nao_realizada"):
        texto = JUSTIFICATIVA if tipo == "nao_realizada" else None
        await manifestar(cliente, tenant_pronto, recebida, tipo, texto)
        assert await _nota(cliente, tenant_pronto, recebida) == (tipo, False)
    base.proximo = "perde"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    assert await _nota(cliente, tenant_pronto, recebida) == ("nao_realizada", True)


async def test_onb_222_a_nota_espera_o_registro_de_outra_requisicao(
    sessao_db, tenant_pronto, recebida
) -> None:
    """Quem acerta a nota relê os registros com a linha travada: o que outra comitou nesse meio-tempo entra na conta."""
    linha = (await sessao_db.scalars(select(DocumentoRecebido))).one()

    def registro(tipo: str, minuto: int) -> NfeManifestacao:
        return NfeManifestacao(
            tenant_id=linha.tenant_id,
            chave=recebida,
            tipo_evento=CODIGOS[tipo],
            sequencia=1,
            cstat="135",
            xml_evento="<x/>",
            enviado_em=AGORA + timedelta(minutes=minuto),
        )

    sessao_db.add(registro("confirmacao", 1))
    await sessao_db.commit()
    fabrica = obter_sessionmaker()
    async with fabrica() as outra, fabrica() as esta:
        outra.add(registro("desconhecimento", 2))
        await outra.execute(select(DocumentoRecebido.id).with_for_update())
        pid = await esta.scalar(text("select pg_backend_pid()"))
        tarefa = asyncio.create_task(acertar_nota(esta, linha.tenant_id, recebida, "2"))
        espera = text("select wait_event_type = 'Lock' from pg_stat_activity where pid = :pid")
        while not tarefa.done() and not await sessao_db.scalar(espera, {"pid": pid}):
            await sessao_db.rollback()
        assert not tarefa.done(), "ninguém esperou pela linha"
        await outra.commit()
        await tarefa
    await sessao_db.rollback()
    await sessao_db.refresh(linha)
    assert linha.manifestacao == "desconhecimento"


async def test_onb_222_recusa_de_quem_perdeu_a_reserva_nao_apaga_o_envio_da_outra(
    app_teste, cliente, sessao_db, tenant_pronto, recebida, base
) -> None:
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "desconhecimento")
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    portas = [(asyncio.Event(), asyncio.Event()) for _ in range(2)]
    vezes: list[int] = []

    class Lento:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            vez = len(vezes)
            vezes.append(vez)
            portas[vez][0].set()
            await portas[vez][1].wait()
            if vez:
                raise TimeoutError("resposta perdida")
            return ret_env_evento(recebida, tipo=CODIGOS["desconhecimento"], cstat="290")

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: Lento()
    a = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "desconhecimento"))
    await ate(portas[0][0], a)
    vencida = datetime.now(UTC) - timedelta(seconds=1)
    await sessao_db.execute(
        update(NfeManifestacao).where(NfeManifestacao.cstat.is_(None)).values(reservado_ate=vencida)
    )
    await sessao_db.commit()
    b = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "desconhecimento"))
    await ate(portas[1][0], b)
    portas[0][1].set()
    assert (await a).json()["cstat"] == "290"
    portas[1][1].set()
    assert (await b).status_code == 504
    # O envio da segunda é posterior à confirmação e ficou sem resposta.
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", True)


async def test_onb_222_resposta_tardia_fica_com_a_hora_do_proprio_envio(
    app_teste, cliente, sessao_db, tenant_pronto, recebida
) -> None:
    """Desconhecimento na rede, reserva vencida, confirmação registrada, desconhecimento retomado: o primeiro volta com 135."""
    portas = [(asyncio.Event(), asyncio.Event()) for _ in range(2)]
    enviados: list[str] = []

    class Lento:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            tipo = etree.fromstring(corpo).findtext(f".//{{{NS}}}tpEvento") or ""
            if tipo == CODIGOS["confirmacao"]:
                return ret_env_evento(recebida, tipo=tipo)
            vez = len(enviados)
            enviados.append(tipo)
            portas[vez][0].set()
            await portas[vez][1].wait()
            return ret_env_evento(recebida, tipo=tipo, cstat="573" if vez else "135")

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: Lento()
    a = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "desconhecimento"))
    await ate(portas[0][0], a)
    vencida = datetime.now(UTC) - timedelta(seconds=1)
    await sessao_db.execute(update(NfeManifestacao).values(reservado_ate=vencida))
    await sessao_db.commit()
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    b = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "desconhecimento"))
    await ate(portas[1][0], b)
    portas[0][1].set()
    await a
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)
    portas[1][1].set()
    await b
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)


async def test_onb_222_historico_da_v1_separa_os_ambientes(
    cliente, sessao_db, tenant_pronto, recebida, base
) -> None:
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    await sessao_db.execute(update(NfeManifestacao).values(ambiente="1"))
    await sessao_db.commit()
    base.aceitos.clear()
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")

    async def historico(**params) -> list[tuple[str, int]]:
        resposta = await cliente.get(
            f"/v1/nfe/{recebida}/manifestacoes", params=params, headers=tenant_pronto["cabecalho"]
        )
        return [(item["ambiente"], item["sequencia"]) for item in resposta.json()["manifestacoes"]]

    assert await historico() == [("2", 1), ("1", 1)]
    assert await historico(ambiente="1") == [("1", 1)]
    assert await historico(ambiente="2") == [("2", 1)]


@pytest.mark.parametrize("antes", ["nada", "sem_resposta", "registrada", "outro_tipo_em_573"])
async def test_onb_222_nova_sequencia_so_vale_com_o_tipo_em_573(
    cliente, tenant_pronto, recebida, base, antes
) -> None:
    if antes == "sem_resposta":
        base.proximo = "cai"
    if antes == "outro_tipo_em_573":
        base.aceitos = [("210220", 1)]
    if antes != "nada":
        tipo = "desconhecimento" if antes == "outro_tipo_em_573" else "confirmacao"
        await manifestar(cliente, tenant_pronto, recebida, tipo)
    enviados = len(base.enviados)
    recusada = await cliente.post(
        f"/v2/recebidos/{recebida}/manifestacao",
        json={"tipo": "confirmacao", "registrar_nova_sequencia": True},
        headers=tenant_pronto["cabecalho"],
    )
    assert (recusada.status_code, recusada.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert len(base.enviados) == enviados


def _assinante_e_autor(envio: bytes) -> tuple[str, str]:
    raiz = etree.fromstring(envio)
    return (
        raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate") or "",
        raiz.findtext(f".//{{{NS}}}CNPJ") or "",
    )


async def test_onb_222_certificado_trocado_reassina_o_mesmo_evento(
    cliente, tenant_pronto, recebida, base
) -> None:
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    trocado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "novo"},
        headers=tenant_pronto["cabecalho"],
    )
    assert trocado.status_code == 201, trocado.text
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)
    velho, novo = map(_assinante_e_autor, base.enviados)
    assert velho[0] != novo[0] and velho[1] == novo[1]


async def test_onb_222_xml_recusado_e_remontado_na_mesma_sequencia(
    cliente, tenant_pronto, recebida, base, an
) -> None:
    base.proximo = "cai"
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    for indice, como in enumerate(("290", "cai", None), 1):
        an.relogio["agora"] = AGORA + timedelta(minutes=indice)
        base.proximo = como
        ultima = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    primeiro, recusado, remontado, repetido = base.enviados
    assert primeiro == recusado, "sem recusa, o reenvio é idêntico"
    assert recusado != remontado, "o autorizador recusou aquele XML"
    assert remontado == repetido
    assert (ultima.json()["estado"], ultima.json()["sequencia"]) == ("registrado", 1)
    assert base.aceitos == [("210200", 1)]


async def test_onb_222_tentativa_da_v1_com_o_cnpj_da_matriz_sai_pela_v2_com_o_do_interessado(
    app_teste, cliente, sessao_db, tenant_pronto, recebida, base
) -> None:
    app_teste.dependency_overrides[v1.obter_transporte] = lambda: base
    cab = tenant_pronto["cabecalho"]
    filial = "11222333000262"
    await sessao_db.execute(update(DocumentoRecebido).values(cnpj=filial))
    await sessao_db.commit()

    async def pela_v1(tipo: str, **extra):
        return await cliente.post(
            f"/v1/nfe/{recebida}/manifestar", json={"tipo": tipo, **extra}, headers=cab
        )

    base.proximo = "cai"
    caiu = await pela_v1("210200")
    assert (caiu.status_code, caiu.json()["pode_ter_sido_processada"]) == (504, True)
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)
    assert [_assinante_e_autor(envio)[1] for envio in base.enviados] == [CNPJ_INTERESSADO, filial]

    # A v1 também acerta a nota do `/v2`, e tem a mesma saída para o 573.
    base.aceitos.append(("210220", 1))
    parada = (await pela_v1("210220")).json()
    assert parada["cstat"] == "573" and "registrar_nova_sequencia" in parada["proxima_acao"]
    declarada = (await pela_v1("210220", registrar_nova_sequencia=True)).json()
    assert (declarada["sequencia"], declarada["nova_sequencia_declarada"]) == (2, True)
    assert await _nota(cliente, tenant_pronto, recebida) == ("desconhecimento", False)


async def test_onb_222_ciencia_lenta_nao_esconde_a_conclusiva(
    app_teste, cliente, tenant_pronto, recebida
) -> None:
    entrou, liberar = asyncio.Event(), asyncio.Event()

    class CienciaLenta:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            tipo = etree.fromstring(corpo).findtext(f".//{{{NS}}}tpEvento") or ""
            if tipo == CODIGOS["ciencia"]:
                entrou.set()
                await liberar.wait()
            return ret_env_evento(recebida, tipo=tipo)

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: CienciaLenta()
    ciencia = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "ciencia"))
    await ate(entrou, ciencia)
    await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    liberar.set()
    assert (await ciencia).json()["documento"]["manifestacao"] == "confirmacao"
    assert await _nota(cliente, tenant_pronto, recebida) == ("confirmacao", False)


@pytest.mark.parametrize(
    ("original", "segunda", "respostas"),
    [
        ("596", "135", (422, 200)),
        ("135", "573", (200, 409)),
        ("573", "135", (200, 200)),
        ("596", "perde", (422, 504)),
    ],
)
async def test_onb_222_reserva_vencida_nao_tira_a_linha_de_quem_a_retomou(
    app_teste, cliente, sessao_db, tenant_pronto, recebida, original, segunda, respostas
) -> None:
    portas = [(asyncio.Event(), asyncio.Event()) for _ in range(2)]
    fins = [original, segunda]
    enviados: list[bytes] = []

    class Lento:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            vez = len(enviados)
            enviados.append(corpo)
            portas[vez][0].set()
            await portas[vez][1].wait()
            if fins[vez] == "perde":
                raise TimeoutError("resposta perdida")
            return ret_env_evento(recebida, tipo=CODIGOS["confirmacao"], cstat=fins[vez])

    app_teste.dependency_overrides[rota.obter_transporte] = lambda: Lento()
    a = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "confirmacao"))
    await ate(portas[0][0], a)
    vencida = datetime.now(UTC) - timedelta(seconds=1)
    await sessao_db.execute(update(NfeManifestacao).values(reservado_ate=vencida))
    await sessao_db.commit()
    b = asyncio.create_task(manifestar(cliente, tenant_pronto, recebida, "confirmacao"))
    await ate(portas[1][0], b)
    portas[0][1].set()
    primeira = (await a).status_code
    [em_uso] = (
        await sessao_db.scalars(select(NfeManifestacao).execution_options(populate_existing=True))
    ).all()
    assert em_uso.reservado_ate is not None, "a reserva é da segunda"
    portas[1][1].set()
    assert (primeira, (await b).status_code) == respostas
    fim = "situacao_incerta" if segunda == "perde" else "registrado"
    assert await _eventos(cliente, tenant_pronto, recebida) == [("confirmacao", 1, fim)]


@pytest.mark.parametrize(
    ("de", "para", "e_recusa"),
    [
        (b"<chNFe>", b"<chNFe>9", False),
        (b"<nSeqEvento>1<", b"<nSeqEvento>2<", False),
        (b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<", False),
        (b"<cStat>596</cStat>", b"", False),
        (b"<tpEvento>210200<", b"<tpEvento>210220<", False),
        (b"<tpEvento>210200</tpEvento>", b"", True),
        (b"<nSeqEvento>1</nSeqEvento>", b"", True),
        (b"<chNFe>{chave}</chNFe>", b"", True),
    ],
)
async def test_onb_222_recusa_so_vale_se_nao_falar_de_outro_evento(
    cliente, tenant_pronto, an, recebida, de, para, e_recusa
) -> None:
    resposta = ret_env_evento(recebida, tipo="210200", cstat="596")
    de = de.replace(b"{chave}", recebida.encode())
    assert resposta.count(de) == 1
    an.eventos.append(resposta.replace(de, para))
    feita = await manifestar(cliente, tenant_pronto, recebida, "confirmacao")
    if e_recusa:
        assert feita.json()["codigo"] == "MANIFESTACAO_RECUSADA"
        assert await _eventos(cliente, tenant_pronto, recebida) == []
    else:
        assert (feita.status_code, feita.json()["pode_ter_sido_processada"]) == (504, True)
        assert await _eventos(cliente, tenant_pronto, recebida) == [
            ("confirmacao", 1, "situacao_incerta")
        ]


async def test_onb_222_homologacao_nao_gasta_a_sequencia_da_producao(
    cliente, sessao_db, tenant_pronto, recebida, base
) -> None:
    for tipo in ("confirmacao", "desconhecimento", "confirmacao"):
        await manifestar(cliente, tenant_pronto, recebida, tipo)
    await sessao_db.execute(update(NfeManifestacao).values(ambiente="1"))
    await sessao_db.commit()
    base.aceitos.clear()
    feita = (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()
    assert (feita["estado"], feita["sequencia"]) == ("registrado", 1)

    # A mesma chave recebida em produção não mostra a manifestação da homologação.
    linha = (await sessao_db.scalars(select(DocumentoRecebido))).one()
    copia = {
        coluna.name: getattr(linha, coluna.name)
        for coluna in DocumentoRecebido.__table__.columns
        if coluna.name not in ("id", "created_at", "updated_at")
    }
    sessao_db.add(
        DocumentoRecebido(
            **{**copia, "ambiente": "1", "manifestacao": None, "manifestacao_em": None}
        )
    )
    await sessao_db.commit()
    repetida = await cliente.post(
        f"/v2/recebidos/{recebida}/manifestacao",
        params={"ambiente": "homologacao"},
        json={"tipo": "confirmacao"},
        headers=tenant_pronto["cabecalho"],
    )
    assert repetida.status_code == 200, repetida.text
    notas = await sessao_db.execute(
        select(DocumentoRecebido.ambiente, DocumentoRecebido.manifestacao)
    )
    assert dict(notas.all()) == {"1": None, "2": "confirmacao"}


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
    assert duvidosa.json()["proxima_acao"].startswith("repita o mesmo pedido")
    assert await _eventos(cliente, tenant_pronto, recebida) == [
        ("confirmacao", 1, "situacao_incerta")
    ]
    # Retorno que não prova não é recusa do XML: o reenvio é idêntico.
    an.relogio["agora"] = AGORA + timedelta(minutes=1)
    responder(an, recebida, "confirmacao", cstat="573")
    assert (await manifestar(cliente, tenant_pronto, recebida, "confirmacao")).json()[
        "cstat"
    ] == "573"
    assert an.pedidos[-1] == an.pedidos[-2]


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
    # Outro texto é outro evento, e não a repetição deste.
    responder(an, recebida, "desconhecimento", 2)
    outro = "Nota de fornecedor que esta empresa nao conhece"
    segunda = await manifestar(cliente, tenant_pronto, recebida, "desconhecimento", outro)
    assert (segunda.json()["sequencia"], segunda.json()["ja_estava_registrada"]) == (2, False)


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
