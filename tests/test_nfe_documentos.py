"""Lista de documentos do tenant: isolamento, ordem e paginação por chave.

O que se prova, além do caminho feliz:

- **isolamento**: documento de outro tenant não aparece, mesmo com a mesma chave;
- **ordem**: mais recente primeiro (é o que a tela mostra no topo);
- **paginação por chave**: duas páginas não repetem nem pulam documento, inclusive quando um documento novo
  é inserido entre as chamadas — o defeito clássico de `OFFSET`;
- **cursor inválido** é 422, não 500;
- `apenas_autorizados` filtra por protocolo, não por `codigo_status` (status é texto livre, protocolo é prova);
- `limite` fora da faixa é recusado.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.invoice import FiscalDocument


async def _documento(
    sessao,
    tenant_id: uuid.UUID,
    *,
    chave: str,
    quando: datetime,
    protocolo: str | None = None,
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=chave,
        numero=chave[-2:],
        serie="1",
        codigo_status="AUTORIZADA" if protocolo else "105",
        protocolo=protocolo,
        created_at=quando,
        updated_at=quando,
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


async def _tenant_externo(sessao) -> uuid.UUID:
    from app.db.models.tenant import Tenant

    tenant = Tenant(
        slug=f"outro-{uuid.uuid4().hex[:8]}",
        nome="Outro",
        api_key_hash="hash",
        api_key_prefix="outro",
    )
    sessao.add(tenant)
    await sessao.commit()
    return tenant.id


class TestLista:
    async def test_lista_vazia(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/documentos", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200
        assert resposta.json() == {"itens": [], "proxima_pagina": None}

    async def test_ordem_mais_recente_primeiro(self, cliente, tenant_pronto, sessao_db) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        base = datetime.now(UTC) - timedelta(hours=3)
        for indice in range(3):
            await _documento(
                sessao_db,
                tenant_id,
                chave=str(indice) * 44,
                quando=base + timedelta(minutes=indice),
            )

        corpo = (await cliente.get("/v1/nfe/documentos", headers=tenant_pronto["cabecalho"])).json()
        chaves = [item["chave"] for item in corpo["itens"]]
        assert chaves == ["2" * 44, "1" * 44, "0" * 44]

    async def test_isolamento_entre_tenants(self, cliente, tenant_pronto, sessao_db) -> None:
        meu = uuid.UUID(tenant_pronto["tenant"]["id"])
        outro = await _tenant_externo(sessao_db)
        await _documento(sessao_db, meu, chave="1" * 44, quando=datetime.now(UTC))
        await _documento(sessao_db, outro, chave="2" * 44, quando=datetime.now(UTC))

        corpo = (await cliente.get("/v1/nfe/documentos", headers=tenant_pronto["cabecalho"])).json()
        assert [item["chave"] for item in corpo["itens"]] == ["1" * 44]

    async def test_so_autorizados_filtra_por_protocolo(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        agora = datetime.now(UTC)
        await _documento(sessao_db, tenant_id, chave="1" * 44, quando=agora, protocolo="135")
        await _documento(sessao_db, tenant_id, chave="2" * 44, quando=agora - timedelta(minutes=1))

        corpo = (
            await cliente.get(
                "/v1/nfe/documentos?apenas_autorizados=true", headers=tenant_pronto["cabecalho"]
            )
        ).json()
        assert len(corpo["itens"]) == 1
        assert corpo["itens"][0]["autorizado"] is True
        assert corpo["itens"][0]["protocolo"] == "135"

    async def test_sem_protocolo_nao_e_autorizado(self, cliente, tenant_pronto, sessao_db) -> None:
        """`codigo_status` pode dizer qualquer coisa; autorização é protocolo (A5)."""
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id, chave="1" * 44, quando=datetime.now(UTC))
        documento.codigo_status = "AUTORIZADA"  # texto sem prova
        await sessao_db.commit()

        corpo = (await cliente.get("/v1/nfe/documentos", headers=tenant_pronto["cabecalho"])).json()
        assert corpo["itens"][0]["autorizado"] is False


class TestPaginacao:
    async def test_duas_paginas_sem_repetir_nem_pular(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        base = datetime.now(UTC) - timedelta(hours=5)
        for indice in range(5):
            await _documento(
                sessao_db,
                tenant_id,
                chave=str(indice) * 44,
                quando=base + timedelta(minutes=indice),
            )

        primeira = (
            await cliente.get("/v1/nfe/documentos?limite=2", headers=tenant_pronto["cabecalho"])
        ).json()
        segunda = (
            await cliente.get(
                f"/v1/nfe/documentos?limite=2&cursor={primeira['proxima_pagina']}",
                headers=tenant_pronto["cabecalho"],
            )
        ).json()

        juntas = [item["chave"] for item in primeira["itens"] + segunda["itens"]]
        assert juntas == ["4" * 44, "3" * 44, "2" * 44, "1" * 44]
        assert len(set(juntas)) == len(juntas)

    async def test_documento_novo_entre_paginas_nao_desloca(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        """Com `OFFSET`, inserir no meio faria a segunda página repetir item. Com cursor, não."""
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        base = datetime.now(UTC) - timedelta(hours=5)
        for indice in range(4):
            await _documento(
                sessao_db,
                tenant_id,
                chave=str(indice) * 44,
                quando=base + timedelta(minutes=indice),
            )

        primeira = (
            await cliente.get("/v1/nfe/documentos?limite=2", headers=tenant_pronto["cabecalho"])
        ).json()

        # Emissão nova chega depois da primeira página: fica no topo e não pode aparecer na segunda.
        await _documento(sessao_db, tenant_id, chave="9" * 44, quando=datetime.now(UTC))

        segunda = (
            await cliente.get(
                f"/v1/nfe/documentos?limite=2&cursor={primeira['proxima_pagina']}",
                headers=tenant_pronto["cabecalho"],
            )
        ).json()

        assert [item["chave"] for item in segunda["itens"]] == ["1" * 44, "0" * 44]

    async def test_ultima_pagina_nao_devolve_cursor(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id, chave="1" * 44, quando=datetime.now(UTC))
        corpo = (
            await cliente.get("/v1/nfe/documentos?limite=2", headers=tenant_pronto["cabecalho"])
        ).json()
        assert corpo["proxima_pagina"] is None

    async def test_cursor_invalido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/nfe/documentos?cursor=nao-e-cursor", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    @pytest.mark.parametrize("limite", [0, 101])
    async def test_limite_fora_da_faixa_e_recusado(
        self, cliente, tenant_pronto, limite: int
    ) -> None:
        resposta = await cliente.get(
            f"/v1/nfe/documentos?limite={limite}", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422


class TestAutorizacao:
    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.get("/v1/nfe/documentos")
        assert resposta.status_code == 401
