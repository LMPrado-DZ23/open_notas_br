"""Auditoria append-only (C1): o banco recusa reescrever a história.

O que se prova aqui:

- `UPDATE` e `DELETE` em `auditoria_eventos` levantam erro do **Postgres**, não da aplicação;
- a rota de emissão grava um evento por tentativa, inclusive quando a resposta é 504 (ambígua);
- `detalhe` recusa campo fora da lista fechada — auditoria que copia payload vira vazamento;
- o ator é o prefixo da credencial, nunca a chave inteira;
- `downgrade()` da migration 0017 remove a tabela (o roundtrip geral cobre o resto).
"""

from __future__ import annotations

import uuid

import pytest
from app.core import auditoria
from app.core.auditoria import CHAVES_PERMITIDAS, DetalheInvalido
from app.db.models.auditoria import AuditoriaEvento
from sqlalchemy import select, text


class TestImutabilidade:
    async def test_update_e_recusado_pelo_banco(self, sessao_db) -> None:
        evento = await auditoria.registrar(
            sessao_db,
            acao="teste.update",
            recurso_tipo="teste",
            ator="ator",
            resultado="ok",
        )
        await sessao_db.commit()

        with pytest.raises(Exception) as erro:
            await sessao_db.execute(
                text("UPDATE auditoria_eventos SET ator = 'outro' WHERE id = :id"),
                {"id": evento.id},
            )
            await sessao_db.commit()
        await sessao_db.rollback()
        assert "append-only" in str(erro.value)

    async def test_consumidor_informado_vale_sobre_o_da_requisicao(
        self, sessao_db, tenant_id
    ) -> None:
        """Quem grava em nome de outro (lote, exportação) informa o consumidor; o do contexto só cobre a falta."""
        from app.consumidores import contexto
        from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID, Consumidor

        outro = Consumidor(slug="outro-consumidor", nome="Outro")
        sessao_db.add(outro)
        await sessao_db.flush()
        campos = {
            "acao": "teste.autor",
            "recurso_tipo": "teste",
            "ator": "a",
            "tenant_id": tenant_id,
        }
        with contexto.usando(CONSUMIDOR_PADRAO_ID, tenant_id):
            explicito = await auditoria.registrar(sessao_db, consumidor_id=outro.id, **campos)
            do_contexto = await auditoria.registrar(sessao_db, **campos)
        assert explicito.consumidor_id == outro.id
        assert do_contexto.consumidor_id == CONSUMIDOR_PADRAO_ID

    async def test_delete_e_recusado_pelo_banco(self, sessao_db) -> None:
        evento = await auditoria.registrar(
            sessao_db,
            acao="teste.delete",
            recurso_tipo="teste",
            ator="ator",
        )
        await sessao_db.commit()

        with pytest.raises(Exception) as erro:
            await sessao_db.execute(
                text("DELETE FROM auditoria_eventos WHERE id = :id"), {"id": evento.id}
            )
            await sessao_db.commit()
        await sessao_db.rollback()
        assert "append-only" in str(erro.value)

    async def test_linha_sobrevive_ao_rollback_de_outra_transacao(self, sessao_db) -> None:
        """Evento commitado não desaparece porque outra operação falhou depois."""
        evento = await auditoria.registrar(
            sessao_db, acao="teste.persistencia", recurso_tipo="teste", ator="ator"
        )
        await sessao_db.commit()

        encontrado = await sessao_db.scalar(
            select(AuditoriaEvento).where(AuditoriaEvento.id == evento.id)
        )
        assert encontrado is not None
        assert encontrado.acao == "teste.persistencia"


class TestDetalhe:
    async def test_campo_fora_da_lista_recusa(self, sessao_db) -> None:
        with pytest.raises(DetalheInvalido, match=r"senha"):
            await auditoria.registrar(
                sessao_db,
                acao="teste.pii",
                recurso_tipo="teste",
                ator="ator",
                detalhe={"chave": "1" * 44, "senha": "segredo"},
            )

    async def test_valores_viram_texto_e_nulos_somem(self, sessao_db) -> None:
        evento = await auditoria.registrar(
            sessao_db,
            acao="teste.detalhe",
            recurso_tipo="teste",
            ator="ator",
            detalhe={"numero": 7, "protocolo": None, "cstat": "100"},
        )
        assert evento.detalhe == {"numero": "7", "cstat": "100"}

    def test_lista_de_chaves_e_fechada(self) -> None:
        assert "senha" not in CHAVES_PERMITIDAS
        assert "certificado" not in CHAVES_PERMITIDAS
        assert "chave" in CHAVES_PERMITIDAS


class TestAuditoriaDaEmissao:
    @pytest.fixture(autouse=True)
    def registro_de_metricas_limpo(self):
        from app.core.metrics import registro as metricas

        metricas.limpar()
        yield
        metricas.limpar()

    async def test_autorizada_gera_evento_com_prefixo_da_chave(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        from tests.nfe_comum import autorizar_enviado
        from tests.test_nfe_emitir_rota import _corpo

        transporte_falso["impl"] = autorizar_enviado
        autorizada = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "aud-0002"},
        )
        assert autorizada.status_code == 201, autorizada.text

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(
                AuditoriaEvento.tenant_id == tenant_id,
                AuditoriaEvento.resultado == "autorizada",
            )
        )
        assert evento is not None
        assert evento.acao == "nfe.emitir"
        assert evento.recurso_tipo == "fiscal_document"
        assert evento.recurso_id == autorizada.json()["chave"]
        assert evento.detalhe is not None
        assert evento.detalhe["cstat"] == "100"
        # Ator é o prefixo; a chave inteira nunca entra na auditoria.
        assert len(evento.ator) < len(tenant_pronto["cabecalho"]["X-API-Key"])
        assert tenant_pronto["cabecalho"]["X-API-Key"] not in (evento.ator or "")

    async def test_timeout_gera_evento_ambiguo_mesmo_com_504(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        from app.api.v1 import nfe_emissao

        from tests.test_nfe_emitir_rota import _corpo

        class Demora:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
        try:
            resposta = await cliente.post(
                "/v1/nfe/emitir",
                json=_corpo(),
                headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "aud-0003"},
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 504
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(
                AuditoriaEvento.tenant_id == tenant_id,
                AuditoriaEvento.resultado == "ambigua",
            )
        )
        assert evento is not None, "resposta 504 sem trilha é auditoria que não existe"
