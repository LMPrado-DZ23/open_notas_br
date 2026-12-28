"""Uma venda, uma nota depois da substituição fiscal: a nota que entrou no lugar de outra é da mesma venda.

A substituição fiscal troca uma nota **autorizada** por outra e cancela a primeira (NFS-e nacional e municipal; na NFC-e, o
cancelamento por substituição, 110112). Ela não passa por `substitui_referencia`: o vínculo está na fatura ou no evento, e é
por ele que a venda enxerga a nota que vale. Autoridades falsas; nada sai da máquina."""

from __future__ import annotations

import re
from typing import Any

import pytest
from app.contrato_v2 import venda
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests import test_contrato_v2_cancelamento_substituicao as subst_nfce
from tests import test_contrato_v2_nfse_conteudo as nacional
from tests.contrato_v2_comum import cabecalho, pedido_nfce, resposta_homologacao
from tests.test_integracoes import cabecalho as cabecalho_do_tenant
from tests.test_integracoes import pronto
from tests.venda_comum import barrada, gravar_no_documento, referencias_gravadas, registro_de
from tests.venda_nfse_comum import (
    Nacional,
    autorizada,
    cena_municipal,
    cena_nacional,
    nfse,
    normal,
    provar,
    sefin,
    tenant,
)

__all__ = ["cena_municipal", "cena_nacional", "nfse", "normal", "pronto", "sefin", "tenant"]

endpoints_65 = subst_nfce.endpoints_65


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()
    assert rede_sem_trava.avisos == {}


async def test_a_nota_que_substituiu_barra_a_nova_tentativa(nfse) -> None:
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    f = await nfse.substituir(b)
    _, recusada = await nfse.emitir(substitui_referencia=a)
    barrada(recusada, f)
    assert await referencias_gravadas() == {a, b, f}


async def test_a_cadeia_de_substituicoes_e_a_mesma_venda(nfse) -> None:
    """F foi substituída por G: quem barra é G. Cancelada G, com prova, a venda aceita outra nota."""
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    g = await nfse.substituir(await nfse.substituir(b))
    _, recusada = await nfse.emitir(substitui_referencia=a)
    barrada(recusada, g)
    await nfse.cancelar(g)
    assert (await nfse.ler(g))["estado"] == "cancelado"
    await autorizada(nfse, substitui_referencia=a)


async def test_a_outra_nota_aparece_dos_dois_lados(nfse) -> None:
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    f = await nfse.substituir(b)
    assert (await nfse.ler(f))["outra_nota_da_venda"] is None, "a substituída não é outra nota"
    assert (await nfse.ler(b))["outra_nota_da_venda"] is None
    await provar(nfse.modelo, a)
    assert (await nfse.ler(a))["outra_nota_da_venda"] == f
    assert (await nfse.ler(f))["outra_nota_da_venda"] == a


async def test_a_substituicao_fiscal_nao_e_barrada(nfse) -> None:
    """Com a prova tardia de A na mesma venda, B ainda pode ser substituída: a troca não soma nota."""
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    await provar(nfse.modelo, a)
    f = await nfse.substituir(b)
    assert (await nfse.ler(f))["estado"] == "autorizado"


async def test_a_troca_a_confirmar_nao_mostra_a_substituida_como_outra_nota(
    cliente, normal, sefin, monkeypatch
) -> None:
    from app.nfse import substituicao

    cena = Nacional(cliente, normal, sefin)
    b = await autorizada(cena)
    monkeypatch.setattr(substituicao, "substituida_na_nota", lambda _xml: None)
    f = await cena.substituir(b)
    lida = await cena.ler(f)
    assert lida["substituicao"]["situacao"] == "a_confirmar"
    assert (await cena.ler(b))["estado"] == "autorizado"
    assert lida["outra_nota_da_venda"] is None


async def test_a_substituta_feita_pela_v1_tambem_barra(cliente, normal, sefin, sessao_db) -> None:
    """As notas da v1 não têm referência: a recusa aponta a tentativa que elas substituíram."""
    cena = Nacional(cliente, normal, sefin)
    a = await cena.rejeitada()
    b = await autorizada(cena, substitui_referencia=a)
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            codigo_tributacao_nacional="010701", inscricao_municipal=None, extra={}
        )
    )
    await sessao_db.commit()

    async def pela_v1(original: Any, chave: str) -> Any:
        resposta = await cliente.post(
            f"/v1/emissoes/{original}/substituicao",
            json={
                "valor": "10.00",
                "descricao": "Refeito",
                "codigo_cancelamento": "99",
                "motivo": nacional.MOTIVO,
            },
            headers={**cabecalho_do_tenant(normal), "Idempotency-Key": chave},
        )
        assert resposta.status_code == 201, resposta.text
        return resposta.json()["invoice_id"]

    fatura = await sessao_db.scalar(
        select(Invoice.id).where(Invoice.idempotency_key == f"v2:nfse-nacional:{b}")
    )
    ultima = await pela_v1(await pela_v1(fatura, "substituta-v1-0001"), "substituta-v1-0002")
    _, recusada = await cena.emitir(substitui_referencia=a)
    barrada(recusada, b)
    assert venda.SUBSTITUIDA_POR_OUTRA in recusada.json()["detail"]
    await provar("nfse-nacional", a)
    assert (await cena.ler(a))["outra_nota_da_venda"] == b
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(Invoice).where(Invoice.id == ultima).values(status=StatusFatura.CANCELADA)
        )
        await outra.commit()
    assert (await cena.ler(a))["outra_nota_da_venda"] is None


@pytest.mark.parametrize("atrasado", ["processando", "situacao_incerta"])
async def test_o_registro_atrasado_da_nfse_nao_barra(atrasado, nfse) -> None:
    """O processo caiu depois de gravar o desfecho na fatura e antes de atualizar o registro: quem decide é a fatura."""
    a = await nfse.rejeitada()
    b = await nfse.rejeitada(substitui_referencia=a)
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(estado=atrasado))
        await outra.commit()
    await autorizada(nfse, substitui_referencia=b)


# ---------------------------------------------------------------------------- NFC-e (110112)


class Nfce:
    def __init__(self, cliente, quem, transporte_falso, sessao_db) -> None:
        self.cliente, self.quem, self.sessao_db = cliente, quem, sessao_db
        self.recusar = False
        self.eventos = subst_nfce.Sefaz()
        transporte_falso["impl"] = self

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo and self.recusar:
            return re.sub(
                rb"<protNFe.*</protNFe>",
                lambda achado: achado.group(0).replace(b"<cStat>100<", b"<cStat>203<"),
                resposta_homologacao(corpo),
            )
        return await self.eventos(url=url, corpo=corpo, timeout_s=timeout_s)

    async def emitir(self, **extra: Any):
        pedido = pedido_nfce(ambiente="homologacao", **extra)
        resposta = await self.cliente.post(
            "/v2/nfce/documentos", json=pedido, headers=cabecalho(self.quem["cabecalho"], pedido)
        )
        return pedido["referencia"], resposta

    async def rejeitada(self, **extra: Any) -> str:
        self.recusar = True
        referencia, resposta = await self.emitir(**extra)
        assert resposta.json()["estado"] == "rejeitado", resposta.text
        self.recusar = False
        return str(referencia)

    async def ler(self, referencia: str) -> dict[str, Any]:
        lido: dict[str, Any] = (
            await self.cliente.get(
                f"/v2/nfce/documentos/{referencia}", headers=self.quem["cabecalho"]
            )
        ).json()
        return lido

    async def cancelar_por(self, referencia: str) -> str:
        """A substituta off-line entra autorizada, e o 110112 cancela a nota `referencia` citando a chave dela."""
        chave = await subst_nfce._gravar_substituta(
            self.sessao_db, (await self.ler(referencia))["chave"]
        )
        resposta = await subst_nfce._pedir(
            self.cliente, self.quem, referencia, subst_nfce._pedido(chave)
        )
        assert resposta.status_code == 201, resposta.text
        assert (await self.ler(referencia))["estado"] == "cancelado"
        return chave


@pytest.fixture
def nfce(cliente, tenant_pronto, transporte_falso, sessao_db, endpoints_65) -> Nfce:
    return Nfce(cliente, tenant_pronto, transporte_falso, sessao_db)


async def _registrar(chave: str, referencia: str, *, substitui: str | None) -> None:
    """A substituta como documento do `/v2` (a off-line emitida por ele e já transmitida)."""
    async with obter_sessionmaker()() as outra:
        documento = await outra.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
        assert documento is not None
        outra.add(
            DocumentoV2(
                tenant_id=documento.tenant_id,
                modelo="nfce",
                referencia=referencia,
                hash_pedido="0" * 64,
                substitui_referencia=substitui,
                ambiente="homologacao",
                estado="autorizado",
                fiscal_document_id=documento.id,
                calculo={"id": "c", "motor": "m", "arredondamento": "a"},
            )
        )
        await outra.commit()


async def test_a_nfce_que_substituiu_pelo_110112_barra(nfce) -> None:
    a = await nfce.rejeitada()
    b = await autorizada(nfce, substitui_referencia=a)
    chave = await nfce.cancelar_por(b)
    _, recusada = await nfce.emitir(substitui_referencia=a)
    barrada(recusada, b)
    assert venda.SUBSTITUIDA_POR_OUTRA in recusada.json()["detail"]
    s = "S" * 32
    await _registrar(chave, s, substitui=None)
    _, recusada = await nfce.emitir(substitui_referencia=a)
    barrada(recusada, s)


async def test_a_venda_da_nfce_substituta_e_a_da_substituida(nfce) -> None:
    """As duas cadeias viram uma venda só: a de A e B, e a de X e S, que cancelou B. Vale nos dois sentidos."""
    a = await nfce.rejeitada()
    b = await autorizada(nfce, substitui_referencia=a)
    x = await nfce.rejeitada()
    s = "S" * 32
    await _registrar(await nfce.cancelar_por(b), s, substitui=x)
    assert (await nfce.ler(s))["outra_nota_da_venda"] is None
    await gravar_no_documento(a, protocolo="1" * 15, xml_autorizado="<prova/>")
    assert (await nfce.ler(s))["outra_nota_da_venda"] == a
    assert (await nfce.ler(a))["outra_nota_da_venda"] == s
    await gravar_no_documento(a, protocolo=None, xml_autorizado=None)

    await gravar_no_documento(s, codigo_status="CANCELADA")
    y = await autorizada(nfce, substitui_referencia=x)
    _, recusada = await nfce.emitir(substitui_referencia=a)
    barrada(recusada, y)
    registro = await registro_de(y)
    assert registro is not None
    await gravar_no_documento(y, codigo_status="CANCELADA")
    c = await autorizada(nfce, substitui_referencia=a)
    _, recusada = await nfce.emitir(substitui_referencia=x)
    barrada(recusada, c)
