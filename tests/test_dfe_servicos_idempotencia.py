"""Núcleo dos DF-e de serviços: `Idempotency-Key` obrigatória na emissão v1 da NFCom, da NFAg e da NFGás, com o
mecanismo de `POST /v1/nfe/emitir` (trava por tenant e chave, fatura única), com PostgreSQL real.

- sem a chave (ou fora de 8 a 120 caracteres): 422 antes de número, certificado e rede;
- mesma chave e mesmo corpo: o mesmo documento, uma linha, um envio, também com duas requisições simultâneas;
- mesma chave e outro corpo: 409 `IDEMPOTENCIA_CONFLITO`;
- sem desfecho, a repetição não reenvia: manda consultar; o que comprovadamente não foi recebido (circuito aberto,
  SOAP Fault) sai de novo com o MESMO documento assinado;
- a repetição não gasta cota nem passa pela trava de produção; a emissão nova e o reenvio do que nunca saiu passam pelas
  duas;
- a fatura da chave acompanha o documento (autorizada, rejeitada, cancelada);
- depois do `rollback` de `app.core.retorno_de_evento` (linha resolvida por outra requisição) nada lê objeto
  expirado: a resposta do evento sai, sem 500.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_emissao
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.dfe_servicos import servico, v1
from app.nfse import servico as nfse
from sqlalchemy import select, update

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

CHAVE = "venda-2026-0001"
JUSTIFICATIVA = "erro de faturamento do periodo"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _todos(modelo) -> list:
    async with obter_sessionmaker()() as outra:
        return list((await outra.scalars(select(modelo))).all())


async def _emitir(cliente, tenant, doc: Doc, chave: str | None = CHAVE, **extra):
    cabecalho = tenant["cabecalho"]
    return await cliente.post(
        f"/v1/{doc.slug}/emitir",
        json={**doc.corpo_v1(), **extra},
        headers=cabecalho if chave is None else com_chave(cabecalho, chave),
    )


def _envios(doc: Doc, estado, resposta=None) -> list[bytes]:
    """Transporte que guarda cada corpo da recepção (o documento assinado vai compactado nele)."""
    corpos: list[bytes] = []

    def recepcao(corpo: bytes) -> bytes:
        corpos.append(corpo)
        return (resposta or doc.autoriza)(corpo)

    doc.autorizador(estado, recepcao=recepcao)
    return corpos


def _cai(corpo: bytes) -> bytes:
    raise TimeoutError("sem resposta")


@pytest.mark.parametrize("chave", [None, "curta-7", "x" * 121], ids=["ausente", "curta", "longa"])
async def test_sem_chave_valida_recusa_antes_de_numero_certificado_e_rede(
    cliente, sessao_db, transporte_falso, monkeypatch, doc, chave
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)
    with monkeypatch.context() as certificado:
        certificado.setattr(servico, "certificado_do_emitente", None)
        recusado = await _emitir(cliente, tenant, doc, chave)

    assert recusado.status_code == 422 and "Idempotency-Key" in recusado.text, recusado.text
    assert enviados == [] and await _todos(FiscalDocument) == [] and await _todos(Invoice) == []
    for limite in ("12345678", "y" * 120):
        assert (await _emitir(cliente, tenant, doc, limite)).status_code == 200
    assert sorted(int(d.numero) for d in await _todos(FiscalDocument)) == [1, 2]


async def test_repeticao_devolve_o_mesmo_documento_sem_reenviar(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)

    primeira = await _emitir(cliente, tenant, doc)
    segunda = await _emitir(cliente, tenant, doc)

    assert primeira.json()["ja_existia"] is False and primeira.json()["autorizado"] is True
    assert segunda.status_code == 200, segunda.text
    assert segunda.json() == {**primeira.json(), "ja_existia": True}
    assert len(enviados) == 1 and len(await _todos(FiscalDocument)) == 1
    fatura = (await _todos(Invoice))[0]
    assert (fatura.status, fatura.tipo_documento) == (
        StatusFatura.AUTORIZADA,
        doc.perfil.tipo_documento,
    )


async def test_outro_corpo_ou_chave_de_outro_documento_e_conflito(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)
    assert (await _emitir(cliente, tenant, doc)).status_code == 200
    inquilino = (await _todos(FiscalDocument))[0].tenant_id
    sessao_db.add(
        Invoice(
            tenant_id=inquilino,
            idempotency_key="chave-da-nfe",
            tipo_documento=TipoDocumento.NFE,
            valor_servico=0,
            descricao_servico="NF-e",
        )
    )
    await sessao_db.commit()

    outro_corpo = await _emitir(cliente, tenant, doc, serie=2)
    de_outro = await _emitir(cliente, tenant, doc, "chave-da-nfe")

    for recusado in (outro_corpo, de_outro):
        assert recusado.status_code == 409, recusado.text
        assert recusado.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        assert "Idempotency-Key nova" in recusado.json()["proxima_acao"]
    assert len(enviados) == 1 and len(await _todos(FiscalDocument)) == 1
    # A chave é do tenant: a mesma em outro tenant é outro pedido.
    outro = await getattr(doc.comum, f"tenant_{doc.slug}")(cliente, sessao_db)
    assert (await _emitir(cliente, outro, doc)).json()["ja_existia"] is False
    assert len(await _todos(FiscalDocument)) == 2


async def test_pedido_recusado_nao_gasta_a_chave(cliente, sessao_db, transporte_falso, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _envios(doc, transporte_falso)
    errado = doc.comum.documento()
    errado["total"]["vNF_cents"] += 1

    recusado = await _emitir(cliente, tenant, doc, documento=errado)
    corrigido = await _emitir(cliente, tenant, doc)

    assert recusado.status_code == 422, recusado.text
    assert corrigido.status_code == 200 and corrigido.json()["ja_existia"] is False, corrigido.text


async def test_duas_requisicoes_simultaneas_criam_um_documento_e_fazem_um_envio(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    """A primeira demora para gerar (as duas passariam pela consulta sem a trava) e fica presa na rede: a segunda
    espera a trava, encontra o documento em voo e não envia."""
    tenant = await doc.tenant(cliente, sessao_db)
    gerar, gerados = v1.gerar, []
    em_voo, solta = asyncio.Event(), asyncio.Event()
    enviados: list[bytes] = []

    async def lento(*args, **kwargs):
        gerados.append(1)
        await asyncio.sleep(0.5)
        return await gerar(*args, **kwargs)

    async def sefaz(*, url, corpo, timeout_s):
        enviados.append(corpo)
        em_voo.set()
        await solta.wait()
        return doc.autoriza(corpo)

    monkeypatch.setattr(v1, "gerar", lento)
    transporte_falso["impl"] = sefaz
    tarefas = [asyncio.create_task(_emitir(cliente, tenant, doc)) for _ in range(2)]
    prontas, _ = await asyncio.wait(tarefas, timeout=20, return_when=asyncio.FIRST_COMPLETED)
    solta.set()
    respostas = await asyncio.gather(*tarefas)

    em_andamento = next(iter(prontas)).result()
    feita = next(r for r in respostas if r is not em_andamento)
    documento = (await _todos(FiscalDocument))[0]
    assert em_voo.is_set() and em_andamento.status_code == 504, em_andamento.text
    assert em_andamento.json()["chave"] == documento.chave
    assert em_andamento.json()["proxima_acao"] == f"POST /v1/{doc.slug}/{documento.chave}/consultar"
    assert feita.status_code == 200 and feita.json()["autorizado"] is True, feita.text
    assert len(enviados) == len(gerados) == 1
    assert len(await _todos(FiscalDocument)) == len(await _todos(Invoice)) == 1
    depois = await _emitir(cliente, tenant, doc)
    assert depois.json() == {**feita.json(), "ja_existia": True}


async def test_sem_resposta_nao_reenvia_e_a_consulta_resolve(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso, _cai)

    assert (await _emitir(cliente, tenant, doc)).status_code == 504
    repetida = await _emitir(cliente, tenant, doc)

    chave = (await _todos(FiscalDocument))[0].chave
    assert repetida.status_code == 504 and repetida.json()["chave"] == chave, repetida.text
    assert len(enviados) == 1 and (await _todos(Invoice))[0].status is StatusFatura.PROCESSANDO
    doc.autorizador(transporte_falso, consulta=lambda corpo: doc.comum.ret_cons_sit(chave))
    await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    resolvida = await _emitir(cliente, tenant, doc)
    assert resolvida.json()["autorizado"] is True and resolvida.json()["chave"] == chave
    assert (await _todos(Invoice))[0].status is StatusFatura.AUTORIZADA


async def test_nao_recebido_sai_de_novo_com_o_mesmo_documento(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    with monkeypatch.context() as fora:
        fora.setattr(servico, "executar", aberto)
        primeira = await _emitir(cliente, tenant, doc)
    assert primeira.status_code == 504 and "nada foi enviado" in primeira.text
    antes = (await _todos(FiscalDocument))[0]
    assert (await _todos(Invoice))[0].status is StatusFatura.ERRO

    enviados = _envios(doc, transporte_falso, _cai)
    assert (await _emitir(cliente, tenant, doc)).status_code == 504
    # Esta tentativa saiu e ficou sem resposta: a próxima não reenvia.
    assert (await _emitir(cliente, tenant, doc)).status_code == 504

    assert len(enviados) == 1 and doc.comum.chave_do_envio(enviados[0]) == antes.chave
    documentos = await _todos(FiscalDocument)
    assert [(d.chave, d.xml_assinado) for d in documentos] == [(antes.chave, antes.xml_assinado)]
    assert [f.status for f in await _todos(Invoice)] == [StatusFatura.PROCESSANDO]


async def test_soap_fault_fica_sem_confirmacao_e_nao_sai_de_novo(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """O SOAP Fault não prova que o documento ficou de fora: fica como a queda, e a repetição não reenvia."""
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso, lambda corpo: FAULT)
    primeira = await _emitir(cliente, tenant, doc)
    assert primeira.status_code == 504, primeira.text
    assert primeira.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    repetida = await _emitir(cliente, tenant, doc)
    assert repetida.status_code == 504 and len(enviados) == 1
    assert [f.status for f in await _todos(Invoice)] == [StatusFatura.PROCESSANDO]


async def test_fault_atrasado_nao_reabre_o_documento_que_a_consulta_autorizou(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            return doc.comum.ret_cons_sit((await _todos(FiscalDocument))[0].chave)
        chave = doc.comum.chave_do_envio(corpo)
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
        return FAULT

    transporte_falso["impl"] = sefaz
    assert (await _emitir(cliente, tenant, doc)).status_code == 504

    assert (await _todos(Invoice))[0].status is StatusFatura.AUTORIZADA
    assert (await _emitir(cliente, tenant, doc)).json()["autorizado"] is True


async def test_rejeicao_e_cancelamento_voltam_gravados_e_fecham_a_fatura(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(
        doc,
        transporte_falso,
        lambda corpo: doc.ret_autorizacao(
            doc.comum.chave_do_envio(corpo), cstat="407", com_protocolo=False
        ),
    )
    rejeitada = await _emitir(cliente, tenant, doc)
    repetida = await _emitir(cliente, tenant, doc)

    assert rejeitada.json()["cstat"] == "407", rejeitada.text
    assert repetida.json() == {**rejeitada.json(), "ja_existia": True}
    assert len(enviados) == 1 and (await _todos(Invoice))[0].status is StatusFatura.REJEITADA

    _envios(doc, transporte_falso)
    chave = (await _emitir(cliente, tenant, doc, "venda-a-cancelar")).json()["chave"]
    doc.autorizador(transporte_falso, evento=lambda corpo: doc.comum.ret_evento(chave))
    await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )
    cancelada = (await _emitir(cliente, tenant, doc, "venda-a-cancelar")).json()
    assert (cancelada["cancelado"], cancelada["ja_existia"]) == (True, True)
    situacoes = {f.idempotency_key: f.status for f in await _todos(Invoice)}
    assert situacoes["venda-a-cancelar"] is StatusFatura.CANCELADA


async def test_offline_repetido_devolve_a_mesma_contingencia(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)
    offline = {
        "dhEmi": "2026-12-11T10:00:00-03:00",
        "tipo_emissao": "2",
        "contingencia": {
            "dh_cont": "2026-12-11T09:30:00-03:00",
            "justificativa": "queda do link com o autorizador",
        },
    }

    primeira = await _emitir(cliente, tenant, doc, **offline)
    segunda = await _emitir(cliente, tenant, doc, **offline)

    assert primeira.status_code == 200 and primeira.json()["contingencia"], primeira.text
    antes, depois = primeira.json(), segunda.json()
    # O prazo é o mesmo instante (o banco o devolve em UTC).
    prazos = {
        datetime.fromisoformat(r["contingencia"].pop("prazo_transmissao")) for r in (antes, depois)
    }
    assert len(prazos) == 1
    assert depois["ja_existia"] is True and depois["chave"] == antes["chave"]
    assert depois["contingencia"]["modalidade"] == "off-line"
    assert enviados == [] and len(await _todos(FiscalDocument)) == len(await _todos(Invoice)) == 1


OFFLINE = {
    "tipo_emissao": "2",
    "contingencia": {
        "dh_cont": "2026-12-11T09:30:00-03:00",
        "justificativa": "queda do link com o autorizador",
    },
}


@pytest.mark.parametrize("primeiro", ["normal", "offline"])
async def test_mesma_venda_refeita_em_outro_modo_devolve_a_nota_gravada(
    cliente, sessao_db, transporte_falso, doc, primeiro
) -> None:
    """O modo de emissão fica fora da impressão, como na NF-e, na NFC-e e na NF3e."""
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)
    modos: list[dict] = [{}, OFFLINE] if primeiro == "normal" else [OFFLINE, {}]

    gravada = await _emitir(cliente, tenant, doc, **modos[0])
    refeita = await _emitir(cliente, tenant, doc, **modos[1])

    assert gravada.status_code == refeita.status_code == 200, refeita.text
    assert refeita.json()["ja_existia"] is True
    assert refeita.json()["chave"] == gravada.json()["chave"]
    assert bool(refeita.json()["contingencia"]) is (primeiro == "offline")
    assert len(enviados) == (1 if primeiro == "normal" else 0)
    assert len(await _todos(FiscalDocument)) == len(await _todos(Invoice)) == 1


async def test_sem_desfecho_refeita_em_contingencia_manda_consultar(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """A primeira pode ter sido autorizada: a off-line da mesma venda duplicaria a nota."""
    tenant = await doc.tenant(cliente, sessao_db)
    _envios(doc, transporte_falso, _cai)
    assert (await _emitir(cliente, tenant, doc)).status_code == 504

    refeita = await _emitir(cliente, tenant, doc, **OFFLINE)

    assert refeita.status_code == 504, refeita.text
    assert refeita.json()["proxima_acao"].endswith("/consultar")
    assert len(await _todos(FiscalDocument)) == 1


async def test_a_que_nunca_saiu_segue_em_contingencia_com_o_mesmo_numero(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    """Circuito aberto (nada foi enviado): a venda segue off-line, com a fatura e o número da que não saiu."""
    tenant = await doc.tenant(cliente, sessao_db)

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    with monkeypatch.context() as fora:
        fora.setattr(servico, "executar", aberto)
        assert (await _emitir(cliente, tenant, doc)).status_code == 504
    nao_enviada = (await _todos(FiscalDocument))[0]
    enviados = _envios(doc, transporte_falso)

    offline = await _emitir(cliente, tenant, doc, **OFFLINE)
    repetida = await _emitir(cliente, tenant, doc)

    assert offline.status_code == 200 and offline.json()["contingencia"], offline.text
    assert offline.json()["ja_existia"] is False
    assert offline.json()["numero"] == int(nao_enviada.numero)
    assert offline.json()["chave"] != nao_enviada.chave
    # Dali em diante a chave é da off-line, também para quem repete no modo normal.
    assert repetida.json()["chave"] == offline.json()["chave"] and enviados == []
    antiga = await cliente.get(f"/v1/{doc.slug}/{nao_enviada.chave}", headers=tenant["cabecalho"])
    assert "não chegou ao autorizador" in antiga.json()["motivo"]
    fatura = (await _todos(Invoice))[0]
    assert fatura.status is StatusFatura.PROCESSANDO
    # A fatura é só da off-line: com as duas presas a ela, a repetição devolveria qualquer uma.
    donos = {d.chave: d.invoice_id for d in await _todos(FiscalDocument)}
    assert donos == {nao_enviada.chave: None, offline.json()["chave"]: fatura.id}
    seguinte = await _emitir(cliente, tenant, doc, "venda-seguinte")
    assert seguinte.json()["numero"] == int(nao_enviada.numero) + 1


async def test_documento_removido_e_cancelado_sem_autorizacao(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _envios(doc, transporte_falso, _cai)
    await _emitir(cliente, tenant, doc)
    # Cancelado por outro meio e provado pela consulta sem o protocolo da autorização: o desfecho é conhecido.
    await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
    await sessao_db.commit()
    cancelada = await _emitir(cliente, tenant, doc)
    assert cancelada.status_code == 200 and cancelada.json()["cancelado"] is True, cancelada.text

    await sessao_db.execute(update(FiscalDocument).values(invoice_id=None))
    await sessao_db.commit()
    removido = await _emitir(cliente, tenant, doc)
    assert removido.status_code == 404, removido.text
    assert removido.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_varredura_da_nfse_ignora_a_fatura_do_nucleo(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    _envios(doc, transporte_falso, _cai)
    await _emitir(cliente, tenant, doc)
    ontem = datetime.now(UTC) - timedelta(days=1)
    await sessao_db.execute(update(Invoice).values(updated_at=ontem))
    inquilino = (await _todos(FiscalDocument))[0].tenant_id
    servico_prestado = Invoice(
        tenant_id=inquilino,
        idempotency_key="nfse-antiga",
        status=StatusFatura.PROCESSANDO,
        valor_servico=1,
        descricao_servico="servico",
        updated_at=ontem,
    )
    sessao_db.add(servico_prestado)
    await sessao_db.commit()
    vistas = []

    async def anotar(sessao, *, tenant, invoice_id, adapter, settings):
        vistas.append(invoice_id)

    monkeypatch.setattr(nfse, "reconciliar_emissao", anotar)
    esperada = servico_prestado.id
    await nfse.reconciliar_pendentes(sessao_db)

    assert vistas == [esperada]


# ------------------------------------------------------------- cota e trava de produção


class _Cota:
    """Cota que conta as emissões e pode recusar."""

    def __init__(self, erro: Exception | None = None) -> None:
        self.contadas: list[str] = []
        self.erro = erro

    async def verificar(self, tenant_id: str) -> None:
        self.contadas.append(tenant_id)
        if self.erro is not None:
            raise self.erro


@pytest.fixture
def cota(app_teste):
    contador = _Cota()
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: contador
    yield contador
    app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)


@pytest.mark.parametrize(
    ("erro", "status", "codigo"),
    [
        (CotaDeEmissaoExcedida(17), 429, "COTA_EXCEDIDA"),
        (LimitadorIndisponivel(19), 503, "LIMITADOR_INDISPONIVEL"),
    ],
)
async def test_cota_barra_a_emissao_nova_e_nao_a_repeticao(
    cliente, sessao_db, transporte_falso, cota, doc, erro, status, codigo
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados = _envios(doc, transporte_falso)
    primeira = await _emitir(cliente, tenant, doc)
    cota.erro = erro

    repetida = await _emitir(cliente, tenant, doc)
    conflito = await _emitir(cliente, tenant, doc, serie=2)
    nova = await _emitir(cliente, tenant, doc, "venda-nova-1")

    assert primeira.status_code == 200, primeira.text
    assert repetida.json() == {**primeira.json(), "ja_existia": True}
    assert conflito.status_code == 409
    assert nova.status_code == status and nova.json()["codigo"] == codigo, nova.text
    assert f"{erro.retry_after_s}s" in nova.json()["detail"]
    assert cota.contadas == [tenant["id"]] * 2, "a emitida e a recusada; nunca a repetição"
    assert len(enviados) == len(await _todos(FiscalDocument)) == len(await _todos(Invoice)) == 1
    # A recusa não gasta a chave nem número.
    cota.erro = None
    assert (await _emitir(cliente, tenant, doc, "venda-nova-1")).json()["numero"] == 2


async def _producao(sessao_db, tenant, modelos: list[str]) -> None:
    await sessao_db.execute(
        update(Tenant).where(Tenant.id == uuid.UUID(tenant["id"])).values(producao_modelos=modelos)
    )
    await sessao_db.commit()


async def _tenant_de_producao(cliente, sessao_db, doc: Doc) -> dict:
    tenant = await getattr(doc.comum, f"tenant_{doc.slug}")(
        cliente, sessao_db, escopos=("leitura", "emissao", "producao")
    )
    await doc.comum.cadastrar_endpoints(sessao_db, ambiente="1")
    await _producao(sessao_db, tenant, [doc.slug])
    return tenant


async def test_repeticao_com_a_producao_desligada_devolve_o_gravado(
    cliente, sessao_db, transporte_falso, cota, doc
) -> None:
    tenant = await _tenant_de_producao(cliente, sessao_db, doc)
    enviados = _envios(
        doc,
        transporte_falso,
        lambda corpo: doc.ret_autorizacao(doc.comum.chave_do_envio(corpo), tp_amb="1"),
    )
    primeira = await _emitir(cliente, tenant, doc, ambiente="producao")
    assert primeira.json()["autorizado"] is True, primeira.text
    await _producao(sessao_db, tenant, [])

    repetida = await _emitir(cliente, tenant, doc, ambiente="producao")
    nova = await _emitir(cliente, tenant, doc, "venda-nova-1", ambiente="producao")

    assert repetida.status_code == 200, repetida.text
    assert repetida.json() == {**primeira.json(), "ja_existia": True}
    assert nova.status_code == 403
    assert nova.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert len(enviados) == 1 and len(await _todos(FiscalDocument)) == 1


async def test_o_que_nunca_saiu_confere_a_producao_e_a_cota_de_novo(
    cliente, sessao_db, transporte_falso, monkeypatch, cota, doc
) -> None:
    tenant = await _tenant_de_producao(cliente, sessao_db, doc)

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    with monkeypatch.context() as fora:
        fora.setattr(servico, "executar", aberto)
        assert (await _emitir(cliente, tenant, doc, ambiente="producao")).status_code == 504
    antes = (await _todos(FiscalDocument))[0]
    enviados = _envios(
        doc,
        transporte_falso,
        lambda corpo: doc.ret_autorizacao(doc.comum.chave_do_envio(corpo), tp_amb="1"),
    )

    await _producao(sessao_db, tenant, [])
    desligada = await _emitir(cliente, tenant, doc, ambiente="producao")
    await _producao(sessao_db, tenant, [doc.slug])
    cota.erro = CotaDeEmissaoExcedida(5)
    sem_cota = await _emitir(cliente, tenant, doc, ambiente="producao")

    assert desligada.status_code == 403, desligada.text
    assert desligada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert sem_cota.status_code == 429, sem_cota.text
    assert enviados == [] and (await _todos(Invoice))[0].status is StatusFatura.ERRO
    cota.erro = None
    reenviada = await _emitir(cliente, tenant, doc, ambiente="producao")
    assert reenviada.json()["autorizado"] is True, reenviada.text
    assert reenviada.json()["chave"] == antes.chave and len(enviados) == 1
    assert len(await _todos(FiscalDocument)) == 1


# ------------------------------------------------------------- objetos expirados pelo rollback


async def _v2_autorizado(cliente, tenant, transporte_falso, doc: Doc) -> tuple[str, str]:
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers=com_chave(tenant["cabecalho"], corpo["referencia"])
    )
    assert emitido.json()["estado"] == "autorizado", emitido.text
    return f"{rota}/{corpo['referencia']}", emitido.json()["chave"]


PEDIDO_V2 = {
    "tipo": "cancelamento",
    "idempotencia": "r" * 32,
    "dados": {"justificativa": JUSTIFICATIVA},
}


@pytest.mark.parametrize("desfecho", ["resposta", "fault", "queda"])
async def test_v2_evento_provado_pela_consulta_durante_a_rede(
    cliente, sessao_db, transporte_falso, doc, desfecho
) -> None:
    """A consulta grava a prova enquanto o evento está na rede. Responda o que responder, a linha já é da prova:
    o módulo da reserva faz `rollback`, e o pedido sai registrado."""
    tenant = await doc.tenant(cliente, sessao_db)
    ref, chave = await _v2_autorizado(cliente, tenant, transporte_falso, doc)
    consultas = []

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            assinado = (await _todos(NfeEvento))[0].xml_evento
            return doc.comum.ret_cons_sit(
                chave, cstat="101", eventos=doc.proc(assinado.split("?>", 1)[-1], chave)
            )
        consulta = await cliente.post(
            f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"]
        )
        consultas.append(consulta.json()["cancelado"])
        if desfecho == "queda":
            raise TimeoutError("sem resposta")
        return FAULT if desfecho == "fault" else doc.comum.ret_evento(chave)

    transporte_falso["impl"] = sefaz
    resposta = await cliente.post(f"{ref}/eventos", json=PEDIDO_V2, headers=tenant["cabecalho"])

    assert consultas == [True]
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert resposta.json()["prova_evento"]["cStat"] == "135"
    assert (await cliente.get(ref, headers=tenant["cabecalho"])).json()["estado"] == "cancelado"
    assert [e.estado for e in await _todos(EventoV2)] == ["registrado"]


@pytest.mark.parametrize(("desfecho", "status"), [("fault", 504), ("queda", 504)])
@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_falha_com_a_reserva_de_outra_tentativa_responde_o_erro_dela(
    cliente, sessao_db, transporte_falso, doc, versao, desfecho, status
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    ref, chave = await _v2_autorizado(cliente, tenant, transporte_falso, doc)
    depois = datetime.now(UTC) + timedelta(hours=1)

    async def sefaz(*, url, corpo: bytes, timeout_s):
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(NfeEvento).values(reservado_ate=depois))
            await outra.commit()
        if desfecho == "queda":
            raise TimeoutError("sem resposta")
        return FAULT

    transporte_falso["impl"] = sefaz
    if versao == "v2":
        resposta = await cliente.post(f"{ref}/eventos", json=PEDIDO_V2, headers=tenant["cabecalho"])
    else:
        resposta = await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )

    assert resposta.status_code == status, resposta.text
    linha = (await _todos(NfeEvento))[0]
    assert linha.reservado_ate == depois and linha.cstat is None
