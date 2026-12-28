from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.db.models.invoice import FiscalDocument
from app.transportes.reconciliacao import (
    DocumentoNaoEncontrado,
    RetornoInconsistente,
    aplicar_retorno,
)

from tests.apoio_origem import ORIGEM


class SessaoFalsa:
    def __init__(self, documento: FiscalDocument | None) -> None:
        self.documento = documento
        self.commits = 0

    async def scalar(self, _consulta: object) -> FiscalDocument | None:
        return self.documento

    async def commit(self) -> None:
        self.commits += 1


def retorno(**kwargs):
    return SimpleNamespace(
        chave=kwargs.get("chave"),
        cstat=kwargs.get("cstat", "100"),
        motivo=kwargs.get("motivo", "Autorizado"),
        autorizada=kwargs.get("autorizada", True),
        protocolo=kwargs.get("protocolo", "135260000000001"),
        protocolo_xml=kwargs.get("protocolo_xml", b"<prot />"),
    )


def doc(tenant_id: uuid.UUID, tipo: str = "cte") -> FiscalDocument:
    return FiscalDocument(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        tipo_documento=tipo,
        chave="5" * 44,
        xml_assinado="<signed />",
        codigo_status="SEM_CONF",
    )


@pytest.mark.asyncio
async def test_aplica_cte_autorizado_com_prova_e_preserva_tenant() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    sessao = SessaoFalsa(documento)
    validado: list[bytes] = []

    resultado = await aplicar_retorno(
        sessao,
        tenant_id=tenant,
        tipo_documento="cte",
        chave=documento.chave,
        ambiente="2",
        retorno=retorno(chave=documento.chave),
        montar_proc=lambda assinado, protocolo: assinado + protocolo,
        validar_proc=validado.append,
        origem=ORIGEM,
    )

    assert resultado.autorizada is True
    assert documento.codigo_status == "AUTORIZADA"
    assert documento.protocolo == "135260000000001"
    assert documento.xml_autorizado == "<signed /><prot />"
    assert validado == [b"<signed /><prot />"]
    assert sessao.commits == 1
    assert resultado.tenant_id == tenant


@pytest.mark.asyncio
async def test_aplica_rejeicao_sem_criar_prova_de_autorizacao() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    sessao = SessaoFalsa(documento)

    resultado = await aplicar_retorno(
        sessao,
        tenant_id=tenant,
        tipo_documento="cte",
        chave=documento.chave,
        ambiente="2",
        retorno=retorno(
            cstat="539", motivo="Rejeitado", autorizada=False, protocolo=None, protocolo_xml=None
        ),
        montar_proc=lambda *_: b"never",
        validar_proc=lambda _: pytest.fail("não valida proc de rejeição"),
        origem=ORIGEM,
    )

    assert resultado.autorizada is False
    # Na consulta, 539 não decide sobre o documento: o `SEM_CONF` continua mandando consultar.
    assert documento.codigo_status == "SEM_CONF"
    assert documento.mensagem_status is None
    assert documento.xml_autorizado is None


@pytest.mark.asyncio
async def test_documento_autorizado_nao_pode_ser_rebaixado() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    documento.codigo_status = "AUTORIZADA"
    documento.protocolo = "135260000000001"
    documento.xml_autorizado = "<signed /><prot />"
    sessao = SessaoFalsa(documento)

    with pytest.raises(RetornoInconsistente, match="não pode ser degradado"):
        await aplicar_retorno(
            sessao,
            tenant_id=tenant,
            tipo_documento="cte",
            chave=documento.chave,
            ambiente="2",
            retorno=retorno(
                cstat="539",
                motivo="Rejeitado",
                autorizada=False,
                protocolo=None,
                protocolo_xml=None,
            ),
            montar_proc=lambda *_: pytest.fail("não remonta prova existente"),
            validar_proc=lambda _: pytest.fail("não valida rejeição"),
            origem=ORIGEM,
        )

    assert documento.codigo_status == "AUTORIZADA"
    assert documento.protocolo == "135260000000001"
    assert documento.xml_autorizado == "<signed /><prot />"
    assert sessao.commits == 0


@pytest.mark.asyncio
async def test_retorno_autorizado_idempotente_preserva_prova() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    documento.codigo_status = "AUTORIZADA"
    documento.protocolo = "135260000000001"
    documento.xml_autorizado = "<signed /><prot />"
    sessao = SessaoFalsa(documento)

    resultado = await aplicar_retorno(
        sessao,
        tenant_id=tenant,
        tipo_documento="cte",
        chave=documento.chave,
        ambiente="2",
        retorno=retorno(chave=documento.chave),
        montar_proc=lambda *_: pytest.fail("não remonta prova existente"),
        validar_proc=lambda _: pytest.fail("não revalida prova existente"),
        origem=ORIGEM,
    )

    assert resultado.autorizada is True
    assert resultado.protocolo == "135260000000001"
    assert resultado.xml_autorizado == b"<signed /><prot />"
    assert documento.xml_autorizado == "<signed /><prot />"
    assert sessao.commits == 0


@pytest.mark.asyncio
async def test_protocolo_divergente_nao_substitui_prova_persistida() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    documento.codigo_status = "AUTORIZADA"
    documento.protocolo = "135260000000001"
    documento.xml_autorizado = "<signed /><prot />"

    with pytest.raises(RetornoInconsistente, match="protocolo divergente"):
        await aplicar_retorno(
            SessaoFalsa(documento),
            tenant_id=tenant,
            tipo_documento="cte",
            chave=documento.chave,
            ambiente="2",
            retorno=retorno(protocolo="999999999999999"),
            montar_proc=lambda *_: pytest.fail("não remonta prova conflitante"),
            validar_proc=lambda _: pytest.fail("não valida prova conflitante"),
            origem=ORIGEM,
        )

    assert documento.protocolo == "135260000000001"
    assert documento.xml_autorizado == "<signed /><prot />"


@pytest.mark.asyncio
@pytest.mark.parametrize("campo", ["protocolo", "protocolo_xml"])
async def test_autorizacao_sem_prova_e_recusada(campo: str) -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant)
    dados = {campo: None}

    with pytest.raises(RetornoInconsistente, match="sem protocolo"):
        await aplicar_retorno(
            SessaoFalsa(documento),
            tenant_id=tenant,
            tipo_documento="cte",
            chave=documento.chave,
            ambiente="2",
            retorno=retorno(**dados),
            montar_proc=lambda *_: b"never",
            validar_proc=lambda _: None,
            origem=ORIGEM,
        )


@pytest.mark.asyncio
async def test_chave_do_retorno_de_outro_documento_e_recusada() -> None:
    tenant = uuid.uuid4()
    documento = doc(tenant, tipo="mdfe")

    with pytest.raises(RetornoInconsistente, match="outra chave"):
        await aplicar_retorno(
            SessaoFalsa(documento),
            tenant_id=tenant,
            tipo_documento="mdfe",
            chave=documento.chave,
            ambiente="2",
            retorno=retorno(chave="6" * 44),
            montar_proc=lambda *_: b"never",
            validar_proc=lambda _: None,
            origem=ORIGEM,
        )


@pytest.mark.asyncio
async def test_tenant_ou_documento_inexistente_nao_e_reconciliado() -> None:
    with pytest.raises(DocumentoNaoEncontrado):
        await aplicar_retorno(
            SessaoFalsa(None),
            tenant_id=uuid.uuid4(),
            tipo_documento="mdfe",
            chave="7" * 44,
            ambiente="2",
            retorno=retorno(autorizada=False, protocolo=None, protocolo_xml=None),
            montar_proc=lambda *_: b"never",
            validar_proc=lambda _: None,
            origem=ORIGEM,
        )
