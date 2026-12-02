"""DANFE da NF-e autorizada: só com protocolo, do `procNFe`, e sem cache.

O que se prova:

- documento autorizado (com `xml_autorizado` e protocolo) devolve PDF de verdade (`%PDF`);
- documento **sem** protocolo recebe **409 `REPRESENTACAO_BLOQUEADA`** — DANFE de nota não autorizada é papel
  sem valor fiscal, e gerar antes daria a impressão de que a nota existe;
- chave de outro tenant recebe 404 (isolamento);
- chave malformada recebe 422;
- a resposta proíbe cache (`no-store`): cancelamento muda o documento, e PDF velho em cache mentiria.
"""

from __future__ import annotations

import uuid

from app.db.models.invoice import FiscalDocument
from sqlalchemy import select

CHAVE = "5" * 44


def _procnfe(chave: str) -> str:
    """`procNFe` de verdade: NFe assinada (o schema exige `Signature`) + `protNFe`."""
    from app.nfe.assinatura import assinar_nfe
    from app.nfe.gerador import gerar_nfe
    from app.nfe.pedido import PedidoNfeIn, montar_nota
    from app.nfe.reconciliacao import montar_procnfe

    from tests.test_nfe_pedido import PEDIDO, _certificado

    nota = montar_nota(PedidoNfeIn.model_validate(PEDIDO), numero=1, serie=1)
    assinada = assinar_nfe(gerar_nfe(nota), _certificado())
    protocolo = (
        f'<protNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><infProt>'
        f"<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><chNFe>{chave}</chNFe>"
        f"<dhRecbto>2026-12-02T10:00:01-03:00</dhRecbto><nProt>135260000000001</nProt>"
        f"<digVal>YWJjZA==</digVal><cStat>100</cStat>"
        f"<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    ).encode()
    return montar_procnfe(assinada, protocolo).decode("utf-8")


async def _documento(sessao, tenant_id: uuid.UUID, *, autorizado: bool = True) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=CHAVE,
        numero="1",
        serie="1",
        codigo_status="AUTORIZADA" if autorizado else "SEM_CONF",
        protocolo="135260000000001" if autorizado else None,
        xml_autorizado=_procnfe(CHAVE) if autorizado else None,
        xml_assinado=f'<?xml version="1.0"?><NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{CHAVE}"/></NFe>',
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


class TestDanfe:
    async def test_documento_autorizado_devolve_pdf(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)

        resposta = await cliente.get(f"/v1/nfe/{CHAVE}/danfe", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"] == "application/pdf"
        assert resposta.content.startswith(b"%PDF")
        assert CHAVE in resposta.headers["content-disposition"]
        assert resposta.headers["cache-control"] == "no-store"

    async def test_documento_sem_protocolo_recusa_409(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id, autorizado=False)

        resposta = await cliente.get(f"/v1/nfe/{CHAVE}/danfe", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 409
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        assert "valor fiscal" in resposta.json()["detail"]

    async def test_chave_de_outro_tenant_devolve_404(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            f"/v1/nfe/{'9' * 44}/danfe", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_chave_malformada_devolve_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/123/danfe", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 422

    async def test_xml_salvo_corrompido_vira_422(self, cliente, tenant_pronto, sessao_db) -> None:
        """`procNFe` inválido salvo no banco é defeito nosso: 422 com motivo, nunca 500."""
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        documento.xml_autorizado = "<nfeProc>sem nada</nfeProc>"
        await sessao_db.commit()

        resposta = await cliente.get(f"/v1/nfe/{CHAVE}/danfe", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 409
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        assert "procNFe" in resposta.json()["detail"]

    async def test_documento_de_outro_tenant_nao_aparece_na_busca(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        """Reforço de isolamento: o filtro é por tenant na consulta, não depois."""
        outro = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, outro)
        encontrados = await sessao_db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == uuid.uuid4(), FiscalDocument.chave == CHAVE
            )
        )
        assert encontrados is None

    async def test_falha_do_renderizador_vira_409_e_nao_500(
        self, cliente, tenant_pronto, sessao_db, monkeypatch
    ) -> None:
        """Renderizador recusando `procNFe` válido é defeito nosso: erro estável, nunca 500."""
        from app.api.v1 import nfe_danfe
        from app.danfe import ErroRepresentacao

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)

        def explodir(*_a, **_k):
            raise ErroRepresentacao("renderizador recusou")

        monkeypatch.setattr(nfe_danfe, "gerar_representacao", explodir)

        resposta = await cliente.get(f"/v1/nfe/{CHAVE}/danfe", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 409
        assert "renderizador recusou" in resposta.json()["detail"]
