"""`GET /v2/pendentes` pelo estado efetivo: o que a leitura do documento v2 mostra, não o estado gravado no registro.

Os serviços da v1 concluem a fatura ou o documento fiscal sem tocar em `documentos_v2.estado`:
`POST /v1/emissoes/{id}/reconciliar` (`app.nfse.servico.reconciliar_emissao`, o mesmo do varredor) autoriza a NFS-e
incerta, e `POST /v1/contingencia/{chave}/transmitir` regulariza o transporte emitido off-line. Depois disso a leitura do documento v2 já diz `autorizado`; a lista de
pendentes tem de dizer o mesmo, com `total` e paginação coerentes. Nada sai para autoridade: SEFIN e autorizador são
os dublês dos testes do v2.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from app.api.v1 import nfe_emissao, transportes_consulta
from app.api.v2 import pendentes
from app.core import resiliencia
from app.core.config import Settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_engine
from app.nfse import servico as servico_nfse
from app.nfse.factory import montar_adapter
from app.nfse.resiliencia import registro_padrao as registro_nfse
from sqlalchemy import event, func, select, update

from tests.contrato_v2_comum import pedido as pedido_nfe
from tests.contrato_v2_transportes_comum import emitir as emitir_transporte
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.contrato_v2_transportes_comum import preparar
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import _ambiguo, _envelhecer, sefin, tenant
from tests.test_contrato_v2_nfse import emitir as emitir_nfse
from tests.test_contrato_v2_nfse import pedido as pedido_nfse
from tests.test_integracoes import cabecalho, pronto

__all__ = ["pronto", "sefin", "tenant"]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    registro_nfse.resetar()
    yield
    resiliencia.registro_padrao.resetar()
    registro_nfse.resetar()


async def _pendentes(cliente, cab: dict[str, str], consulta: str = "") -> dict[str, Any]:
    resposta = await cliente.get(f"/v2/pendentes{consulta}", headers=cab)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def _referencias(lista: dict[str, Any]) -> list[tuple[str, str]]:
    return [(i["referencia"], i["estado"]) for i in lista["itens"] if i["origem"] == "documento_v2"]


async def _incerta(cliente, pronto) -> str:
    corpo = pedido_nfse()
    caiu = await emitir_nfse(cliente, pronto, corpo)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    return corpo["referencia"]


@pytest.mark.parametrize("caminho", ["rota", "varredor"])
async def test_nfse_incerta_reconciliada_pela_v1_sai_da_lista_e_do_total(
    cliente, sessao_db, pronto, sefin, caminho
) -> None:
    """(a) e (c): a v1 autoriza uma, pela rota de reconciliação ou pelo varredor do worker; a outra, sem nota na
    SEFIN, continua pendente.

    O varredor recebe o adaptador como o worker o monta (`montar_adapter`): com `NFSE_ADAPTER=mock`, o dublê. Chamado
    sem adaptador, ele monta o cliente real da SEFIN (é o comportamento de produção) — nunca num teste.
    """
    cab = cabecalho(pronto)
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _ambiguo()
    resolvida = await _incerta(cliente, pronto)
    antes = await _pendentes(cliente, cab, "?modelo=nfse-nacional")
    assert antes["total"] == 1 and _referencias(antes) == [(resolvida, "situacao_incerta")]

    sefin.erro_da_consulta = None
    await _envelhecer()  # a tentativa sai da reserva: a v1 só reconcilia o que não está mais em voo
    fatura = await sessao_db.scalar(
        select(Invoice.id).where(Invoice.idempotency_key == f"v2:nfse-nacional:{resolvida}")
    )
    if caminho == "rota":
        reconciliada = await cliente.post(f"/v1/emissoes/{fatura}/reconciliar", headers=cab)
        assert reconciliada.status_code == 200, reconciliada.text
        assert reconciliada.json()["status"] == StatusFatura.AUTORIZADA.value
    else:
        conf = Settings(environment="test", nfse_adapter="mock")
        concluidas = await servico_nfse.reconciliar_pendentes(
            sessao_db, adapter=montar_adapter(conf), settings=conf, idade_min=-1
        )
        assert concluidas == [fatura]
    lida = await cliente.get(f"/v2/nfse-nacional/documentos/{resolvida}", headers=cab)
    assert lida.json()["estado"] == "autorizado", "a leitura do v2 já vê a nota autorizada"

    sefin.processa = False  # a próxima DPS não vira nota: continua incerta de verdade
    continua = await _incerta(cliente, pronto)
    depois = await _pendentes(cliente, cab, "?modelo=nfse-nacional")
    assert depois["total"] == 1 and _referencias(depois) == [(continua, "situacao_incerta")]
    assert resolvida not in str(depois)
    tudo = await _pendentes(cliente, cab)
    assert tudo["total"] == 1 and tudo["itens"] == depois["itens"]


async def test_transporte_regularizado_pela_v1_sai_e_o_pendente_de_verdade_fica(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """(b), (c) e (d): o CT-e transmitido pela v1 sai; o outro, ainda off-line, fica; outro tenant não vê nada."""
    await preparar(sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    off_line = {
        "tipo_emissao": "2",
        "contingencia": {
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "Sem conexao com a internet",
        },
    }
    docs = []
    for _ in range(2):
        corpo = pedido_transporte("cte", **off_line)
        resposta = await emitir_transporte(cliente, tenant_pronto, "cte", corpo)
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "em_contingencia"
        docs.append(resposta.json())
    regularizado, ainda = docs
    antes = await _pendentes(cliente, cab, "?modelo=cte")
    assert sorted(_referencias(antes)) == sorted((d["referencia"], "em_contingencia") for d in docs)
    assert antes["total"] == 4, "cada CT-e aparece no v2 e na contingência"

    transmitida = await cliente.post(
        f"/v1/contingencia/{regularizado['chave']}/transmitir", headers=cab
    )
    assert transmitida.status_code == 200, transmitida.text
    lida = await cliente.get(f"/v2/cte/documentos/{regularizado['referencia']}", headers=cab)
    assert lida.json()["estado"] == "autorizado"

    depois = await _pendentes(cliente, cab, "?modelo=cte")
    assert _referencias(depois) == [(ainda["referencia"], "em_contingencia")]
    assert [i["chave"] for i in depois["itens"]] == [ainda["chave"], ainda["chave"]]
    assert depois["total"] == 2 and regularizado["referencia"] not in str(depois)
    # Paginação sobre o estado efetivo: o total não conta o que saiu, e a página não fica com buraco.
    pagina = await _pendentes(cliente, cab, "?modelo=cte&limite=1&deslocamento=1")
    assert pagina["total"] == 2 and pagina["itens"] == depois["itens"][1:]
    vazia = await _pendentes(cliente, cab, "?modelo=cte&limite=1&deslocamento=2")
    assert vazia["total"] == 2 and vazia["itens"] == []

    outro = await tenant_com_escopo(cliente)
    assert await _pendentes(cliente, outro["cabecalho"]) == {
        "total": 0,
        "limite": 50,
        "deslocamento": 0,
        "itens": [],
    }


# ------------------------------------------------------------------ recorte, contingência efetiva e custo


OFF_LINE = {
    "tipo_emissao": "2",
    "contingencia": {
        "dh_cont": "2026-11-26T11:00:00-03:00",
        "justificativa": "Sem conexao com a internet",
    },
}
CANCELAR = {"justificativa": "Cancelado a pedido do tomador do servico"}


async def _cte(cliente, tenant_pronto, **extra) -> dict[str, Any]:
    corpo = pedido_transporte("cte", **extra)
    resposta = await emitir_transporte(cliente, tenant_pronto, "cte", corpo)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _candidatos(sessao_db, tenant_pronto) -> set[str]:
    sessao_db.expire_all()
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    return {
        registro.referencia for registro, _ in await pendentes._candidatos(sessao_db, tenant, None)
    }


async def test_cancelamento_pela_v1_com_631_gravado_autorizado_aparece_e_sai_com_a_prova(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Ramo do recorte: gravado `autorizado`, a v1 cancela e recebe 631 sem protocolo; a leitura diz
    `cancelamento_pendente`. Com o `procEvento` gravado depois, `cancelado`, e o documento sai até do recorte."""
    sefaz = await preparar(sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    doc = await _cte(cliente, tenant_pronto)
    assert await _pendentes(cliente, cab) == {
        "total": 0,
        "limite": 50,
        "deslocamento": 0,
        "itens": [],
    }

    sefaz.cstat_evento, sefaz.prova_do_evento = "631", False
    v1 = await cliente.post(
        f"/v1/transportes/cte/{doc['chave']}/cancelar", json=CANCELAR, headers=cab
    )
    assert v1.status_code == 200 and v1.json()["protocolo"] is None, v1.text
    sessao_db.expire_all()
    gravado = await sessao_db.scalar(
        select(DocumentoV2.estado).where(DocumentoV2.referencia == doc["referencia"])
    )
    assert gravado == "autorizado", "a v1 não toca no registro do v2"
    lista = await _pendentes(cliente, cab)
    assert lista["total"] == 1 and _referencias(lista) == [
        (doc["referencia"], "cancelamento_pendente")
    ]
    lida = await cliente.get(f"/v2/cte/documentos/{doc['referencia']}", headers=cab)
    assert lida.json()["estado"] == "cancelamento_pendente"

    # Cancelado pela v1 com o `procEvento` (135): `cancelado`, fora da lista e fora do recorte.
    sefaz.cstat_evento, sefaz.prova_do_evento = "135", True
    outro = await _cte(cliente, tenant_pronto)
    com_prova = await cliente.post(
        f"/v1/transportes/cte/{outro['chave']}/cancelar", json=CANCELAR, headers=cab
    )
    assert com_prova.status_code == 200 and com_prova.json()["protocolo"], com_prova.text
    lida = await cliente.get(f"/v2/cte/documentos/{outro['referencia']}", headers=cab)
    assert lida.json()["estado"] == "cancelado"
    assert _referencias(await _pendentes(cliente, cab)) == [
        (doc["referencia"], "cancelamento_pendente")
    ]
    assert await _candidatos(sessao_db, tenant_pronto) == {doc["referencia"]}, (
        "cancelamento com prova não pode continuar no recorte"
    )


async def test_contingencia_resolvida_por_outro_caminho_sai_sem_a_lista_gravar(
    cliente, app_teste, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Linha `sem_confirmacao` cujo documento a consulta da v1 já autorizou: a lista mostra o status efetivo
    (`autorizada`, pela regra de `GET /v1/contingencia/{chave}`) e não grava nada; a leitura da linha, sim."""
    sefaz = await preparar(sessao_db, transporte_falso)
    # A consulta por chave usa o mesmo dublê do autorizador (nada sai para a rede).
    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = (
        app_teste.dependency_overrides[nfe_emissao.obter_transporte]
    )
    cab = tenant_pronto["cabecalho"]
    doc = await _cte(cliente, tenant_pronto, **OFF_LINE)
    sefaz.cai = True  # o autorizador recebe e autoriza, mas a resposta não volta
    caiu = await cliente.post(f"/v1/contingencia/{doc['chave']}/transmitir", headers=cab)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL", caiu.text
    sefaz.cai = False
    linha = await _linha_de_contingencia(sessao_db, doc["chave"])
    assert linha.status == "sem_confirmacao"
    assert {i["origem"] for i in (await _pendentes(cliente, cab))["itens"]} == {
        "documento_v2",
        "contingencia",
    }

    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": doc["chave"], "uf": "GO", "ambiente": "2"},
        headers=cab,
    )
    assert consulta.status_code == 200, consulta.text
    antes = await _linha_de_contingencia(sessao_db, doc["chave"])
    assert antes.status == "sem_confirmacao", "a consulta não sincroniza a linha"
    auditoria_antes = await _contar(sessao_db, AuditoriaEvento)

    assert await _pendentes(cliente, cab) == {
        "total": 0,
        "limite": 50,
        "deslocamento": 0,
        "itens": [],
    }
    depois = await _linha_de_contingencia(sessao_db, doc["chave"])
    assert (depois.status, depois.updated_at) == (antes.status, antes.updated_at), "a lista gravou"
    assert await _contar(sessao_db, AuditoriaEvento) == auditoria_antes

    lida = await cliente.get(f"/v1/contingencia/{doc['chave']}", headers=cab)
    assert lida.json()["status"] == "autorizada", "a leitura da linha sincroniza pela mesma regra"
    assert (await _linha_de_contingencia(sessao_db, doc["chave"])).status == "autorizada"


async def test_data_de_cancelamento_sem_evento_nenhum_aparece_como_na_leitura(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Data gravada sem prova não é cancelamento: a lista e a leitura dizem o mesmo."""
    await preparar(sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    doc = await _cte(cliente, tenant_pronto)
    await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
    await sessao_db.commit()
    lido = await cliente.get(f"/v2/cte/documentos/{doc['referencia']}", headers=cab)
    assert lido.json()["estado"] == "cancelamento_pendente"
    assert _referencias(await _pendentes(cliente, cab)) == [
        (doc["referencia"], "cancelamento_pendente")
    ]


async def test_consultas_da_lista_nao_crescem_com_os_candidatos(
    cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Custo: de 3 para 30 candidatos v2 (CT-e off-line, NF-e incerta e CT-e com 631, mais as linhas de contingência), o
    mesmo número de consultas SQL.
    O CT-e rejeitado nem entra no recorte."""
    sefaz = await preparar(sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]

    async def lote(quantos: int) -> None:
        for _ in range(quantos):
            await _cte(cliente, tenant_pronto, **OFF_LINE)
            resiliencia.registro_padrao.resetar()  # cada timeout simulado conta no circuito do simulador
            corpo = pedido_nfe(ambiente="simulacao", cenario_simulacao="sem_resposta")
            caiu = await cliente.post(
                "/v2/nfe/documentos",
                json=corpo,
                headers={**cab, "Idempotency-Key": corpo["referencia"]},
            )
            assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", (
                caiu.text
            )
            sefaz.cstat_evento, sefaz.prova_do_evento = "135", True
            cancelado = await _cte(cliente, tenant_pronto)
            sefaz.cstat_evento, sefaz.prova_do_evento = "631", False
            v1 = await cliente.post(
                f"/v1/transportes/cte/{cancelado['chave']}/cancelar", json=CANCELAR, headers=cab
            )
            assert v1.status_code == 200, v1.text
            sefaz.cstat = "580"  # veredito de recusa: o rejeitado não pode pesar na lista
            await _cte(cliente, tenant_pronto)
            sefaz.cstat = "100"

    async def contar_consultas() -> tuple[int, int]:
        comandos: list[str] = []

        def observar(_conn, _cursor, sql, *_args) -> None:
            comandos.append(sql)

        motor = obter_engine().sync_engine
        event.listen(motor, "before_cursor_execute", observar)
        try:
            lista = await _pendentes(cliente, cab)
        finally:
            event.remove(motor, "before_cursor_execute", observar)
        return lista["total"], len(comandos)

    await lote(1)
    total_pequeno, pequeno = await contar_consultas()
    await lote(9)
    total_grande, grande = await contar_consultas()
    # Por CT-e off-line: o registro v2 e a linha de contingência; mais a NF-e incerta e o CT-e com 631.
    assert (total_pequeno, total_grande) == (4, 40)
    assert pequeno > 0, "a contagem não mediu nenhum comando SQL"
    assert grande == pequeno, (
        f"{pequeno} comandos SQL com {total_pequeno} pendentes, {grande} com {total_grande}: "
        "o custo da lista não pode crescer com o número de pendentes"
    )
    assert len(await _candidatos(sessao_db, tenant_pronto)) == 30, "o rejeitado entrou no recorte"


async def _linha_de_contingencia(sessao_db, chave: str) -> DocumentoContingencia:
    sessao_db.expire_all()
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == chave)
    )
    assert linha is not None
    return linha


async def _contar(sessao_db, modelo: Any) -> int:
    sessao_db.expire_all()
    return int(await sessao_db.scalar(select(func.count()).select_from(modelo)) or 0)
