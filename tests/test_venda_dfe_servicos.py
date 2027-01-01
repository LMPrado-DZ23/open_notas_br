"""Uma venda, uma nota na NFCom, na NFAg e na NFGás (lote `onb-venda-modelos`).

A venda é a cadeia de `substitui_referencia` (a tentativa nova de um pedido que terminou sem nota). Antes, estes modelos
conferiam só a tentativa anterior direta: duas substitutas da mesma anterior saíam as duas, e a prova que chegava tarde
para a primeira tentativa não barrava. Documento fiscal novo, sem `substitui_referencia`, não é tentativa: sai sempre.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime

import pytest
from app.contrato_v2 import venda
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave
from tests.venda_comum import referencias_gravadas

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def _responde(doc: Doc, estado, cstat: str | None, enviados: list[str] | None = None) -> None:
    def recepcao(corpo: bytes) -> bytes:
        if cstat is None:
            return doc.autoriza(corpo)
        return doc.ret_autorizacao(
            doc.comum.chave_do_envio(corpo), cstat=cstat, com_protocolo=False
        )

    doc.autorizador(estado, recepcao=recepcao, enviados=enviados)


async def _v2(cliente, tenant, doc: Doc, **extra):
    corpo = doc.pedido_v2(**{"ambiente": "homologacao", **extra})
    resposta = await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
    )
    return corpo["referencia"], resposta


async def _rejeitada(cliente, tenant, doc, transporte_falso) -> str:
    _responde(doc, transporte_falso, "407")
    referencia, resposta = await _v2(cliente, tenant, doc)
    assert resposta.json()["estado"] == "rejeitado", resposta.text
    _responde(doc, transporte_falso, None)
    return referencia


async def _gravar_no_documento(referencia: str, **valores) -> None:
    """Grava no documento fiscal da referência, por outra conexão (como a v1 ou a consulta gravariam)."""
    async with obter_sessionmaker()() as outra:
        registro = await outra.scalar(
            select(DocumentoV2).where(DocumentoV2.referencia == referencia)
        )
        await outra.execute(
            update(FiscalDocument)
            .where(FiscalDocument.id == registro.fiscal_document_id)
            .values(**valores)
        )
        await outra.commit()


_PROVA = {"protocolo": "3" * 15, "codigo_status": "100", "xml_autorizado": "<prova/>"}


def _barrada(resposta, referencia: str) -> None:
    assert resposta.status_code == 409, resposta.text
    corpo = resposta.json()
    assert (corpo["codigo"], corpo["referencia"]) == ("TENTATIVA_ANTERIOR_NAO_FINAL", referencia)


async def test_segunda_substituta_da_mesma_venda_e_recusada(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    b, autorizada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert autorizada.json()["estado"] == "autorizado", autorizada.text
    _, segunda = await _v2(cliente, tenant, doc, substitui_referencia=a)
    _barrada(segunda, b)
    assert await referencias_gravadas() == {a, b}


async def test_prova_tardia_da_primeira_tentativa_barra_a_cadeia(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """Cadeia A, B (as duas sem nota) e C: a prova de A chega tarde (v1, consulta). C não sai: daria a segunda nota."""
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    _responde(doc, transporte_falso, "407")
    b, recusada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert recusada.json()["estado"] == "rejeitado", recusada.text
    _responde(doc, transporte_falso, None)
    await _gravar_no_documento(a, **_PROVA)
    _, c = await _v2(cliente, tenant, doc, substitui_referencia=b)
    _barrada(c, a)


async def test_cancelamento_sem_prova_barra_mas_cancelada_e_outro_ambiente_nao(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    b, autorizada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert autorizada.json()["estado"] == "autorizado"
    # A consulta disse 101, sem o procEvento: pode estar autorizada.
    await _gravar_no_documento(b, codigo_status="101")
    _, sem_prova = await _v2(cliente, tenant, doc, substitui_referencia=a)
    _barrada(sem_prova, b)
    assert venda.CANCELAMENTO_SEM_PROVA in sem_prova.json()["detail"]
    # Cancelada com a prova: não barra.
    await _gravar_no_documento(b, codigo_status="CANCELADA", cancelado_em=datetime.now(UTC))
    _, depois = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert depois.status_code == 201, depois.text


async def test_tentativa_de_outro_ambiente_nao_barra(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    b, autorizada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert autorizada.json()["estado"] == "autorizado", autorizada.text
    await sessao_db.execute(
        update(DocumentoV2).where(DocumentoV2.referencia == b).values(ambiente="simulacao")
    )
    await sessao_db.commit()
    _, homologacao = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert homologacao.status_code == 201, homologacao.text


@pytest.mark.parametrize("series", [None, (2, 3)], ids=["mesma-serie", "series-diferentes"])
async def test_duas_substitutas_ao_mesmo_tempo_so_uma_sai(
    cliente, sessao_db, transporte_falso, doc, monkeypatch, series
) -> None:
    """Duas conexões: C substitui B e D substitui A, na mesma venda (A e B sem nota). As travas das referências são
    outras; a da venda é a mesma, e só uma sai. Sem a trava da venda, as duas leem a cadeia antes de qualquer uma
    gravar. Tempo limite: impasse acusa, não trava a suíte."""
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    _responde(doc, transporte_falso, "407")
    b, recusada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert recusada.json()["estado"] == "rejeitado", recusada.text
    _responde(doc, transporte_falso, None)
    original = venda.tentativas_da_cadeia
    barreira = asyncio.Barrier(2)

    async def junto(*args, **kwargs):
        lidas = await original(*args, **kwargs)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(barreira.wait(), 2)
        return lidas

    monkeypatch.setattr(venda, "tentativas_da_cadeia", junto)
    respostas = await asyncio.wait_for(
        asyncio.gather(
            *(
                _v2(cliente, tenant, doc, substitui_referencia=anterior, **serie)
                for anterior, serie in zip(
                    (b, a),
                    [{}, {}] if series is None else [{"serie": n} for n in series],
                    strict=True,
                )
            )
        ),
        60,
    )
    assert sorted(r.status_code for _, r in respostas) == [201, 409], [r.text for _, r in respostas]
    # A trava da venda na entrada: a recusada espera e é barrada antes de gravar qualquer coisa. Sem ela, só a
    # reconferência antes do envio a pegaria, depois de gravar a tentativa (que ficaria `erro_envio`).
    async with obter_sessionmaker()() as outra:
        gravadas = (await outra.scalars(select(DocumentoV2.referencia))).all()
    assert len(gravadas) == 3, gravadas


async def test_prova_gravada_depois_do_commit_barra_antes_do_envio(
    cliente, sessao_db, transporte_falso, doc, monkeypatch
) -> None:
    """A prova de A chega entre o commit que grava a substituta e o envio: a substituta não vai ao autorizador."""
    from app.api.v2 import documentos
    from app.dfe_servicos import v2

    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    enviados: list[str] = []
    _responde(doc, transporte_falso, None, enviados)
    original = v2._transporte

    def no_meio(*args, **kwargs):
        transporte = original(*args, **kwargs)
        pendente.append(asyncio.get_running_loop().create_task(_gravar_no_documento(a, **_PROVA)))
        return transporte

    pendente: list[asyncio.Task] = []
    original_reconferir = documentos.conferir_e_soltar

    async def depois_da_prova(*args, **kwargs):
        await asyncio.wait_for(asyncio.gather(*pendente), 30)
        return await original_reconferir(*args, **kwargs)

    monkeypatch.setattr(v2, "_transporte", no_meio)
    monkeypatch.setattr(documentos, "conferir_e_soltar", depois_da_prova)
    b, resposta = await _v2(cliente, tenant, doc, substitui_referencia=a)
    _barrada(resposta, a)
    assert enviados == [], "a substituta não pode ir ao autorizador"
    registro = (
        await cliente.get(f"/v2/{doc.slug}/documentos/{b}", headers=tenant["cabecalho"])
    ).json()
    assert registro["estado"] == "erro_envio"


async def test_documento_novo_sem_substitui_referencia_sai_com_a_anterior_autorizada(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """Outro documento fiscal da mesma operação (substituição fiscal, ajuste, complemento) não é tentativa da venda: sem
    `substitui_referencia`, sai mesmo com a nota anterior autorizada."""
    tenant = await doc.tenant(cliente, sessao_db)
    _responde(doc, transporte_falso, None)
    _, primeira = await _v2(cliente, tenant, doc)
    _, outra = await _v2(cliente, tenant, doc)
    assert (primeira.json()["estado"], outra.json()["estado"]) == ("autorizado", "autorizado")


async def test_a_outra_nota_da_venda_aparece_na_saida(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """A anterior que chega tarde depois de a substituta sair: as duas notas aparecem, cada uma apontando a outra."""
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    b, autorizada = await _v2(cliente, tenant, doc, substitui_referencia=a)
    assert autorizada.json()["outra_nota_da_venda"] is None
    await _gravar_no_documento(a, **_PROVA)
    lida = (await cliente.get(f"/v2/{doc.slug}/documentos/{b}", headers=tenant["cabecalho"])).json()
    assert lida["outra_nota_da_venda"] == a


async def test_raiz_calculada_sem_a_anterior_em_criacao_recusa_retentavel(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """Revisão def7: a raiz calculada antes de a anterior existir era a própria anterior. Travada a anterior, a raiz é
    outra: 409 retentável, e a repetição trava a venda certa."""
    from app.contrato_v2.modelos import ModeloV2
    from app.core.catalogo_erros import ErroDeCliente
    from app.db.models.tenant import Tenant

    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    _responde(doc, transporte_falso, "407")
    b, _ = await _v2(cliente, tenant, doc, substitui_referencia=a)
    dono = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    modelo = ModeloV2(doc.slug)
    await venda.conferir_raiz(sessao_db, dono, modelo, b, a)
    with pytest.raises(ErroDeCliente) as recusa:
        await venda.conferir_raiz(sessao_db, dono, modelo, b, b)
    assert recusa.value.extras["retryable"] is True and recusa.value.extras["referencia"] == b
