import uuid
from types import SimpleNamespace

import pytest
from app.db.models.invoice import FiscalDocument
from app.transportes.reconciliacao import DocumentoNaoEncontrado, aplicar_retorno
from sqlalchemy import select


@pytest.mark.parametrize("tipo", ["cte", "mdfe"])
async def test_rejeicao_persistida_sem_autorizacao(sessao_db, tenant_id, tipo):
    def callback(*args):
        pytest.fail("rejeição não deve montar ou validar documento autorizado")

    documento = FiscalDocument(
        tenant_id=tenant_id, tipo_documento=tipo, chave="5" * 44, xml_assinado="<signed />"
    )
    sessao_db.add(documento)
    await sessao_db.commit()
    documento_id = documento.id
    retorno = SimpleNamespace(
        chave="5" * 44, cstat="244", motivo="rejeitado", autorizada=False, protocolo=None
    )
    await aplicar_retorno(
        sessao_db,
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        retorno=retorno,
        montar_proc=callback,
        validar_proc=callback,
    )
    sessao_db.expire_all()
    salvo = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.id == documento_id))
    ).scalar_one()
    assert salvo.codigo_status == "244"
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
            retorno=SimpleNamespace(),
            montar_proc=falha,
            validar_proc=falha,
        )
    sessao_db.expire_all()
    salvo = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.id == documento_id))
    ).scalar_one()
    assert salvo.xml_assinado == "<signed />"
    assert salvo.protocolo is None
    assert salvo.xml_autorizado is None
