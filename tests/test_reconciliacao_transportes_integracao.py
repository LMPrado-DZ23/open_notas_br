import uuid
from types import SimpleNamespace

import pytest
from app.db.models.invoice import FiscalDocument
from app.transportes.reconciliacao import DocumentoNaoEncontrado, aplicar_retorno
from sqlalchemy import select

from tests.apoio_origem import ORIGEM


@pytest.mark.parametrize("tipo", ["cte", "mdfe"])
@pytest.mark.parametrize(
    ("cstat", "gravado"),
    # Na consulta, a rejeição é do pedido de consulta (252: ambiente), não do documento: o `SEM_CONF` fica. O 217
    # ("não consta") é gravado como informação.
    [("252", ("SEM_CONF", "sem resposta")), ("217", ("217", "retorno da consulta"))],
)
async def test_consulta_so_grava_o_que_diz_do_documento(sessao_db, tenant_id, tipo, cstat, gravado):
    def callback(*args):
        pytest.fail("rejeição não deve montar ou validar documento autorizado")

    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        xml_assinado="<signed />",
        codigo_status="SEM_CONF",
        mensagem_status="sem resposta",
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    documento_id = documento.id
    retorno = SimpleNamespace(
        chave="5" * 44,
        cstat=cstat,
        motivo="retorno da consulta",
        autorizada=False,
        protocolo=None,
    )
    resultado = await aplicar_retorno(
        sessao_db,
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        ambiente="2",
        retorno=retorno,
        montar_proc=callback,
        validar_proc=callback,
        origem=ORIGEM,
    )
    sessao_db.expire_all()
    salvo = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.id == documento_id))
    ).scalar_one()
    assert (resultado.cstat, resultado.autorizada) == (cstat, False)
    assert (salvo.codigo_status, salvo.mensagem_status) == gravado
    assert salvo.xml_autorizado is None


@pytest.mark.parametrize("tipo", ["cte", "mdfe"])
async def test_outro_tenant_nao_altera_documento(sessao_db, tenant_id, tipo):
    def falha(*args):
        pytest.fail("não deve montar/validar documento de outro tenant")

    documento = FiscalDocument(
        tenant_id=tenant_id, tipo_documento=tipo, chave="5" * 44, xml_assinado="<signed />"
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    documento_id = documento.id
    with pytest.raises(DocumentoNaoEncontrado):
        await aplicar_retorno(
            sessao_db,
            tenant_id=uuid.uuid4(),
            tipo_documento=tipo,
            chave="5" * 44,
            ambiente="2",
            retorno=SimpleNamespace(),
            montar_proc=falha,
            validar_proc=falha,
            origem=ORIGEM,
        )
    sessao_db.expire_all()
    salvo = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.id == documento_id))
    ).scalar_one()
    assert salvo.xml_assinado == "<signed />"
    assert salvo.protocolo is None
    assert salvo.xml_autorizado is None
