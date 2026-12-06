"""Contrato local de cancelamento NFC-e, sem transporte ou prova fiscal."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.api.v1 import nfce
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.enums import StatusCancelamentoNfce, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.db.models.tenant import Tenant
from app.nfe import cancelamento_nfce_offline
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

CHAVE_NFCE = "5" * 20 + "65" + "5" * 22
CHAVE_NFCE_OUTRA = "6" * 20 + "65" + "6" * 22
CHAVE_NFE = "5" * 20 + "55" + "5" * 22
PROTOCOLO = "135260000000099"
JUSTIFICATIVA = "Operação não realizada pelo consumidor"


async def _documento_autorizado(sessao_db, tenant_id: str, *, chave: str = CHAVE_NFCE):
    documento = FiscalDocument(
        tenant_id=uuid.UUID(str(tenant_id)),
        tipo_documento=TipoDocumento.NFCE,
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        protocolo=PROTOCOLO,
        codigo_status="100",
        xml_assinado=(
            f'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{chave}"/></NFe>'
        ),
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    return documento


async def test_enfileira_cancelamento_nfce_idempotente(cliente, tenant_pronto, sessao_db) -> None:
    chave = CHAVE_NFCE
    await _documento_autorizado(sessao_db, tenant_pronto["tenant"]["id"], chave=chave)

    primeira = await cliente.post(
        f"/v1/nfce/{chave}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    segunda = await cliente.post(
        f"/v1/nfce/{chave}/cancelamento",
        json={"justificativa": f"  {JUSTIFICATIVA}  "},
        headers=tenant_pronto["cabecalho"],
    )

    assert primeira.status_code == 200, primeira.text
    assert segunda.status_code == 200, segunda.text
    assert primeira.json()["status"] == StatusCancelamentoNfce.PENDENTE.value
    assert primeira.json()["justificativa"] == JUSTIFICATIVA
    tenant_atual = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    assert tenant_atual is not None
    assert primeira.json()["solicitado_por"] == tenant_atual.api_key_prefix
    assert primeira.json()["origem"] == "api_key"
    assert primeira.json()["autorizada"] is False
    assert primeira.json()["protocolo"] is None
    assert segunda.json()["chave"] == chave
    assert segunda.json()["solicitado_por"] == tenant_atual.api_key_prefix
    assert segunda.json()["origem"] == "api_key"
    assert (
        await sessao_db.scalar(
            select(func.count())
            .select_from(NfceCancelamento)
            .where(NfceCancelamento.chave == chave)
        )
        == 1
    )

    consulta = await cliente.get(
        f"/v1/nfce/{chave}/cancelamento", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["status"] == StatusCancelamentoNfce.PENDENTE.value


async def test_cancelamento_rejeita_proveniencia_enviada_no_corpo(
    cliente, tenant_pronto, sessao_db
) -> None:
    await _documento_autorizado(sessao_db, tenant_pronto["tenant"]["id"])

    resposta = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={
            "justificativa": JUSTIFICATIVA,
            "solicitado_por": "ator-forjado",
            "origem": "interno",
        },
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    assert "extra_forbidden" in resposta.text


async def test_cancelamento_simulado_nao_marca_documento_como_cancelado(
    cliente, tenant_pronto, sessao_db
) -> None:
    documento = await _documento_autorizado(sessao_db, tenant_pronto["tenant"]["id"])
    cabecalho = tenant_pronto["cabecalho"]
    criado = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=cabecalho,
    )
    assert criado.status_code == 200, criado.text

    aceito = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "135", "motivo": "Cancelamento sintético aceito"},
        headers=cabecalho,
    )
    assert aceito.status_code == 200, aceito.text
    assert aceito.json()["status"] == StatusCancelamentoNfce.SIMULADO_ACEITO.value
    assert aceito.json()["aceito_sinteticamente"] is True
    assert aceito.json()["autorizada"] is False
    assert aceito.json()["protocolo"] is None

    documento_atual = await sessao_db.get(FiscalDocument, documento.id)
    assert documento_atual is not None
    assert documento_atual.codigo_status == "100"
    assert documento_atual.cancelado_em is None
    assert documento_atual.protocolo == PROTOCOLO

    duplicado = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "573"},
        headers=cabecalho,
    )
    assert duplicado.status_code == 200, duplicado.text
    assert duplicado.json()["status"] == StatusCancelamentoNfce.SIMULADO_ACEITO.value

    recusado = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "999"},
        headers=cabecalho,
    )
    assert recusado.status_code == 200, recusado.text
    assert recusado.json()["status"] == StatusCancelamentoNfce.SIMULADO_RECUSADO.value
    assert recusado.json()["aceito_sinteticamente"] is False


async def test_cancelamento_isola_tenant_e_exige_protocolo(
    cliente, tenant_pronto, sessao_db
) -> None:
    await _documento_autorizado(sessao_db, tenant_pronto["tenant"]["id"])
    outro = await cliente.post("/v1/tenants", json={"slug": "outro-cancel", "nome": "Outro"})
    assert outro.status_code in (200, 201)

    escondido = await cliente.get(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        headers={"X-API-Key": outro.json()["api_key"]},
    )
    assert escondido.status_code == 404
    assert escondido.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    sem_protocolo = FiscalDocument(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        tipo_documento=TipoDocumento.NFCE,
        ambiente="homologacao",
        chave=CHAVE_NFCE_OUTRA,
        xml_assinado="<NFe/>",
    )
    sessao_db.add(sem_protocolo)
    await sessao_db.commit()
    barrado = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE_OUTRA}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    assert barrado.status_code == 422
    assert barrado.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_cancelamento_valida_modelo_justificativa_e_fila_ausente(
    cliente, tenant_pronto, monkeypatch
) -> None:
    chave_nfe = CHAVE_NFE
    modelo_invalido = await cliente.post(
        f"/v1/nfce/{chave_nfe}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    assert modelo_invalido.status_code == 422
    assert modelo_invalido.json()["codigo"] == "PEDIDO_INVALIDO"

    curta = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={"justificativa": "curta"},
        headers=tenant_pronto["cabecalho"],
    )
    assert curta.status_code == 422

    ausente_fila = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    assert ausente_fila.status_code == 404
    assert ausente_fila.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    ausente = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "135"},
        headers=tenant_pronto["cabecalho"],
    )
    assert ausente.status_code == 404

    cstat_invalido = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "xx"},
        headers=tenant_pronto["cabecalho"],
    )
    assert cstat_invalido.status_code == 422

    async def retorno_invalido(*args, **kwargs):
        raise cancelamento_nfce_offline.CancelamentoNfceInvalido("retorno sintético inválido")

    monkeypatch.setattr(cancelamento_nfce_offline, "simular_retorno", retorno_invalido)
    erro_servico = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento/simular",
        json={"cstat": "135"},
        headers=tenant_pronto["cabecalho"],
    )
    assert erro_servico.status_code == 422
    assert erro_servico.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_cancelamento_rejeita_justificativa_diferente_e_fk_cruzada(
    cliente, tenant_pronto, sessao_db
) -> None:
    documento = await _documento_autorizado(sessao_db, tenant_pronto["tenant"]["id"])
    cabecalho = tenant_pronto["cabecalho"]
    criado = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={"justificativa": JUSTIFICATIVA},
        headers=cabecalho,
    )
    assert criado.status_code == 200, criado.text
    conflito = await cliente.post(
        f"/v1/nfce/{CHAVE_NFCE}/cancelamento",
        json={"justificativa": "Outra justificativa válida"},
        headers=cabecalho,
    )
    assert conflito.status_code == 409
    assert conflito.json()["codigo"] == "CANCELAMENTO_NFCE_CONFLITO"
    assert "outra justificativa" in conflito.json()["detail"]

    outro = await cliente.post("/v1/tenants", json={"slug": "outro-fk-cancel", "nome": "Outro FK"})
    assert outro.status_code in (200, 201)
    sessao_db.add(
        NfceCancelamento(
            tenant_id=uuid.UUID(outro.json()["id"]),
            fiscal_document_id=documento.id,
            chave="9" * 44,
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="interno",
            ambiente=documento.ambiente,
            status=StatusCancelamentoNfce.PENDENTE,
        )
    )
    with pytest.raises(IntegrityError):
        await sessao_db.commit()
    await sessao_db.rollback()


async def test_rota_mapeia_conflito_para_codigo_409(monkeypatch) -> None:
    async def conflito(*args, **kwargs):
        raise cancelamento_nfce_offline.ConflitoCancelamento("não expor no HTTP")

    monkeypatch.setattr(nfce, "_exigir_escopo_de_transmissao", lambda tenant: None)
    monkeypatch.setattr(nfce.cancelamento_nfce_offline, "enfileirar", conflito)

    with pytest.raises(ErroDeCliente) as erro:
        await nfce.enfileirar_cancelamento_nfce(
            CHAVE_NFCE,
            nfce.CancelamentoNfceIn(justificativa=JUSTIFICATIVA),
            tenant=SimpleNamespace(id=uuid.uuid4(), api_key_prefix="teste"),
            db=SimpleNamespace(),
        )

    assert erro.value.codigo.value == "CANCELAMENTO_NFCE_CONFLITO"


async def test_rota_mapeia_cancelamento_invalido_para_pedido_invalido(monkeypatch) -> None:
    async def invalido(*args, **kwargs):
        raise cancelamento_nfce_offline.CancelamentoNfceInvalido("entrada inválida")

    monkeypatch.setattr(nfce, "_exigir_escopo_de_transmissao", lambda tenant: None)
    monkeypatch.setattr(nfce.cancelamento_nfce_offline, "enfileirar", invalido)

    with pytest.raises(ErroDeCliente) as erro:
        await nfce.enfileirar_cancelamento_nfce(
            CHAVE_NFCE,
            nfce.CancelamentoNfceIn(justificativa=JUSTIFICATIVA),
            tenant=SimpleNamespace(id=uuid.uuid4(), api_key_prefix="teste"),
            db=SimpleNamespace(),
        )

    assert erro.value.codigo.value == "PEDIDO_INVALIDO"
    assert erro.value.detalhe == "entrada inválida"


async def test_servico_cancelamento_rejeita_entradas_invalidas(sessao_db, tenant_id) -> None:
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFE,
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="interno",
        )
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave="invalida",
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="interno",
        )
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=" " * 20,
            solicitado_por="teste",
            origem="interno",
        )
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.simular_retorno(
            sessao_db, tenant_id=tenant_id, chave=CHAVE_NFCE, cstat="xx"
        )

    with pytest.raises(cancelamento_nfce_offline.DocumentoNaoEncontrado):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="interno",
        )

    cancelado = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=TipoDocumento.NFCE,
        ambiente="homologacao",
        chave=CHAVE_NFCE,
        protocolo=PROTOCOLO,
        codigo_status="CANCELADA",
    )
    sessao_db.add(cancelado)
    await sessao_db.commit()
    with pytest.raises(cancelamento_nfce_offline.DocumentoNaoCancelavel):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="interno",
        )


async def test_servico_cancelamento_exige_proveniencia_valida(sessao_db, tenant_id) -> None:
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=JUSTIFICATIVA,
            solicitado_por=" ",
            origem="interno",
        )
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=JUSTIFICATIVA,
            solicitado_por="teste",
            origem="x-api-key-crua",
        )
    with pytest.raises(cancelamento_nfce_offline.CancelamentoNfceInvalido):
        await cancelamento_nfce_offline.enfileirar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            justificativa=JUSTIFICATIVA,
            solicitado_por="a" * 121,
            origem="interno",
        )
