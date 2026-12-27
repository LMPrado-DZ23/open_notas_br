"""`POST /v1/nfce/{chave}/cancelamento` transmite o 110111 pelo mesmo serviço do `/v1/nfe` e do `/v2`.

Até 15/12/2026 a rota só gravava a intenção local. Agora: sucesso (135, prova gravada, nota cancelada, webhook),
rejeição com o `cStat` literal, queda (504 e a repetição segura), 573 sem prova (`cancelamento_a_confirmar`),
repetição depois do sucesso (nada sai), nota cancelada por 110112 (409), outro tenant (404) e produção desligada.
Nenhum endereço é chamado: o transporte é falso.
"""

from __future__ import annotations

import re
import uuid

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from sqlalchemy import func, select, update

from tests.nfe_comum import retorno_evento, tenant_com_escopo
from tests.test_contingencia_nfce import _pedido
from tests.test_nfce_cancelamento_substituicao import URL_EVENTO_65, _autorizacao, endpoints

__all__ = ["endpoints"]

JUSTIFICATIVA = "Consumidor desistiu da compra no caixa"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


class Sefaz:
    """Autoriza a NFC-e e responde o 110111 com o `cStat` configurado; guarda os eventos recebidos."""

    def __init__(self) -> None:
        self.eventos: list[tuple[str, bytes]] = []
        self.cstat = "135"
        self.cair = False

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            return _autorizacao(corpo)
        self.eventos.append((url, corpo))
        if self.cair:
            raise TimeoutError("SEFAZ sem resposta")
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        return retorno_evento(chave=chave.group(1).decode(), cstat=self.cstat, motivo="Retorno")


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falsa = Sefaz()
    transporte_falso["impl"] = falsa
    return falsa


async def _autorizada(cliente, tenant_pronto, sessao_db) -> str:
    """NFC-e autorizada, com o webhook do tenant configurado (o aviso `nfce.cancelada` precisa de destino)."""
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == tenant_pronto["tenant"]["id"])
        .values(webhook_url="https://cliente.invalido/webhook")
    )
    await sessao_db.commit()
    emitida = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": f"canc-{uuid.uuid4().hex[:12]}"},
    )
    assert emitida.status_code == 201 and emitida.json()["autorizada"], emitida.text
    return emitida.json()["chave"]


async def _cancelar(cliente, cab: dict, chave: str, justificativa: str = JUSTIFICATIVA):
    return await cliente.post(
        f"/v1/nfce/{chave}/cancelamento", json={"justificativa": justificativa}, headers=cab
    )


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    await sessao_db.refresh(documento)
    return documento


async def _avisos(sessao_db) -> int:
    return (
        await sessao_db.scalar(
            select(func.count())
            .select_from(WebhookDelivery)
            .where(WebhookDelivery.tipo_evento == "nfce.cancelada")
        )
        or 0
    )


async def test_sucesso_transmite_grava_a_prova_cancela_e_avisa(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["registrado"], corpo["autorizada"], corpo["ja_estava_registrado"]) == (
        True,
        True,
        False,
    )
    assert (corpo["cstat"], corpo["protocolo"], corpo["tipo_evento"], corpo["sequencia"]) == (
        "135",
        "135260000000099",
        "110111",
        1,
    )
    assert corpo["justificativa"] == JUSTIFICATIVA and corpo["simulada"] is False
    assert [url for url, _ in sefaz.eventos] == [URL_EVENTO_65]
    assert b"<tpEvento>110111</tpEvento>" in sefaz.eventos[0][1]
    documento = await _documento(sessao_db, chave)
    assert documento.codigo_status == "CANCELADA"
    gravado = await sessao_db.scalar(
        select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
    )
    assert gravado is not None and gravado.cstat == "135" and gravado.proc_evento
    autor = await sessao_db.scalar(
        select(AuditoriaEvento.ator).where(
            AuditoriaEvento.acao == "nfce.evento.110111.registrado",
        )
    )
    assert autor == await sessao_db.scalar(
        select(Tenant.api_key_prefix).where(Tenant.id == tenant_pronto["tenant"]["id"])
    )
    assert await _avisos(sessao_db) == 1
    consulta = await cliente.get(
        f"/v1/nfce/{chave}/cancelamento", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.status_code == 200 and consulta.json()["cstat"] == "135"


async def test_155_com_prova_cancela_e_avisa(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    """O MOC 7.0 (§5.9.4, p. 109) espera a rejeição 501 na NFC-e fora do prazo. Se o autorizador homologar (155) com a
    prova completa, a nota está cancelada lá, e aqui também."""
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    sefaz.cstat = "155"
    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)
    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cstat"], resposta.json()["registrado"]) == ("155", True)
    assert (await _documento(sessao_db, chave)).codigo_status == "CANCELADA"
    assert await _avisos(sessao_db) == 1


async def test_repeticao_devolve_o_evento_gravado_sem_enviar(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    primeiro = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)
    assert primeiro.status_code == 200, primeiro.text

    repetido = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert repetido.status_code == 200, repetido.text
    corpo = repetido.json()
    assert (corpo["ja_estava_registrado"], corpo["registrado"], corpo["cstat"]) == (
        True,
        True,
        "135",
    )
    assert corpo["protocolo"] == primeiro.json()["protocolo"]
    assert len(sefaz.eventos) == 1, "a repetição não pode transmitir de novo"
    assert await _avisos(sessao_db) == 1


async def test_rejeicao_devolve_o_cstat_literal_e_nao_muda_a_nota(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    sefaz.cstat = "501"

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 422, resposta.text
    assert "cStat 501" in resposta.json()["detail"]
    documento = await _documento(sessao_db, chave)
    assert documento.codigo_status != "CANCELADA"
    assert await _avisos(sessao_db) == 0


async def test_queda_e_504_e_repetir_o_mesmo_pedido_cancela(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    sefaz.cair = True

    caiu = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert caiu.status_code == 504, caiu.text
    assert caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert (await _documento(sessao_db, chave)).codigo_status != "CANCELADA"
    registro_padrao.resetar()
    sefaz.cair = False
    outra = await _cancelar(
        cliente, tenant_pronto["cabecalho"], chave, "Outra justificativa diferente"
    )
    assert outra.status_code == 409 and outra.json()["codigo"] == "CANCELAMENTO_NFCE_CONFLITO"
    repetido = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)
    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["registrado"] is True
    assert (await _documento(sessao_db, chave)).codigo_status == "CANCELADA"


async def test_573_sem_prova_fica_a_confirmar_e_nao_cancela(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    """Sem endpoint de consulta do modelo 65, o 573 não traz prova: nada é marcado como cancelado."""
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    sefaz.cstat = "573"

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    # Registrado só com a prova gravada (igual no /v1/nfe e no 110112): sem ela, a confirmar.
    assert (corpo["cancelamento_a_confirmar"], corpo["registrado"], corpo["autorizada"]) == (
        True,
        False,
        False,
    )
    assert corpo["cstat"] == "573"
    assert (await _documento(sessao_db, chave)).codigo_status != "CANCELADA"
    assert await _avisos(sessao_db) == 0


async def test_cancelada_por_substituicao_e_409_sem_enviar(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == chave)
        .values(codigo_status="CANCELADA")
    )
    await sessao_db.commit()

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefaz.eventos == []


async def test_outro_tenant_nao_cancela(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    outro = await tenant_com_escopo(cliente)

    resposta = await _cancelar(cliente, outro["cabecalho"], chave)

    assert resposta.status_code == 404 and resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
    assert sefaz.eventos == []


async def test_producao_desligada_nao_transmite(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.chave == chave).values(ambiente="producao")
    )
    await sessao_db.commit()

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert sefaz.eventos == []


async def test_nfe_de_outro_modelo_nao_passa_pela_rota_da_nfce(cliente, tenant_pronto) -> None:
    chave_nfe = "5" * 20 + "55" + "5" * 22
    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave_nfe)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_cancelada_por_substituicao_enquanto_esperava_a_trava_e_409(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz, monkeypatch
) -> None:
    """O 110112 de outro pedido ganhou a trava comum: o registro relê a nota, recusa, e a rota não envia nada."""
    from app.nfe import evento_servico

    chave = await _autorizada(cliente, tenant_pronto, sessao_db)

    async def outro_cancelou(*_args, **_kwargs):
        raise evento_servico.DocumentoJaCancelado(chave)

    monkeypatch.setattr(evento_servico, "registrar", outro_cancelou)
    from app.api.v1 import nfe_eventos

    monkeypatch.setattr(nfe_eventos, "registrar", outro_cancelou)

    resposta = await _cancelar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefaz.eventos == []


async def test_cancelada_pelo_mesmo_pedido_concorrente_devolve_o_registro_gravado(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz, monkeypatch
) -> None:
    """Dois cancelamentos iguais: o segundo espera a trava, acha a nota cancelada e devolve o evento do primeiro."""
    from app.api.v1 import nfe_eventos
    from app.nfe import evento_servico

    cab = tenant_pronto["cabecalho"]
    chave = await _autorizada(cliente, tenant_pronto, sessao_db)
    registrar = nfe_eventos.registrar
    primeiro: list[dict] = []

    async def perde_a_trava(*_args, **_kwargs):
        monkeypatch.setattr(nfe_eventos, "registrar", registrar)
        resposta = await _cancelar(cliente, cab, chave)
        assert resposta.status_code == 200, resposta.text
        primeiro.append(resposta.json())
        raise evento_servico.DocumentoJaCancelado(chave)

    monkeypatch.setattr(nfe_eventos, "registrar", perde_a_trava)
    resposta = await _cancelar(cliente, cab, chave)

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["registrado"], corpo["ja_estava_registrado"]) == (True, True)
    assert corpo["protocolo"] == primeiro[0]["protocolo"]
    assert len(sefaz.eventos) == 1


async def test_get_traz_a_situacao_real_do_evento(
    cliente, tenant_pronto, sessao_db, endpoints, sefaz
) -> None:
    """GET com os mesmos campos do POST: registrado e autorizada só com a prova; 573 sem prova fica a confirmar."""
    cab = tenant_pronto["cabecalho"]
    registrada, a_confirmar = (
        await _autorizada(cliente, tenant_pronto, sessao_db),
        await _autorizada(cliente, tenant_pronto, sessao_db),
    )
    assert (await _cancelar(cliente, cab, registrada)).status_code == 200
    sefaz.cstat = "573"
    assert (await _cancelar(cliente, cab, a_confirmar)).status_code == 200

    gravada = (await cliente.get(f"/v1/nfce/{registrada}/cancelamento", headers=cab)).json()
    pendente = (await cliente.get(f"/v1/nfce/{a_confirmar}/cancelamento", headers=cab)).json()

    assert (gravada["registrado"], gravada["autorizada"], gravada["cstat"]) == (True, True, "135")
    assert (gravada["tipo_evento"], gravada["sequencia"]) == ("110111", 1)
    assert gravada["protocolo"] == "135260000000099"
    assert (pendente["registrado"], pendente["autorizada"]) == (False, False)
    assert pendente["cancelamento_a_confirmar"] is True and pendente["tipo_evento"] == "110111"


async def test_v2_no_qrcode_com_epec_e_recusado_antes_de_numerar(
    cliente, tenant_pronto, sessao_db
) -> None:
    """QR Code v2 só na emissão normal: com tpEmis 4 (EPEC, SP) ou 9 a recusa vem antes do número."""
    from tests.test_nfce_epec_sp import _pedido_sp

    corpo = _pedido_sp(versao_qrcode="2")
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=corpo,
        headers={
            **tenant_pronto["cabecalho"],
            "Idempotency-Key": f"qr2-epec-{uuid.uuid4().hex[:8]}",
        },
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "só é montado na emissão normal" in resposta.json()["detail"]
    documentos = await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))
    assert documentos == 0
