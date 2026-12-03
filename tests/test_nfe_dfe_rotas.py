"""Rotas de notas recebidas (DF-e): lista e controle de NSU.

`schema` é palavra reservada no Pydantic, então o campo é `schema_` com alias de serialização — o JSON continua
saindo `schema`, que é o nome que o `docZip` usa. Há teste do JSON, não só do objeto: se o alias quebrar, o
integrador quebra.

`lacunas` é lista, não booleano: um `true` faria o integrador procurar quais NSUs faltam; a lista diz o que pedir.
"""

from __future__ import annotations

from app.db.models.invoice import DfeControle
from app.db.models.tenant import Tenant
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe
from app.nfe.dfe_repositorio import guardar
from sqlalchemy import select

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"


def res_nfe(chave: str = CHAVE) -> bytes:
    return f'<resNFe xmlns="{NS}"><chNFe>{chave}</chNFe></resNFe>'.encode()


async def _tenant_da_resposta(sessao_db, dados: dict) -> Tenant:
    """O fixture devolve a resposta da API; o objeto ORM vem do banco pelo slug."""
    from sqlalchemy import select

    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant


async def _tenant(sessao_db) -> Tenant:
    tenant = Tenant(
        slug="dfe-rota", nome="DF-e Rota", api_key_prefix="dfr", api_key_hash="hash-dfr"
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


class TestRecebidos:
    async def test_lista_vazia(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {"total": 0, "documentos": []}

    async def test_devolve_documento_com_schema_no_json(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        await guardar(
            sessao_db,
            tenant_id=tenant.id,
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["total"] == 1
        assert corpo["documentos"][0]["schema"] == "resNFe_v1.01.xsd"
        assert corpo["documentos"][0]["chave"] == CHAVE
        assert corpo["documentos"][0]["nsu"] == "000000000000001"

    async def test_limite_fora_da_faixa_e_422(self, cliente, tenant_pronto) -> None:
        for limite in ("0", "101"):
            resposta = await cliente.get(
                f"/v1/nfe/dfe/recebidos?limite={limite}", headers=tenant_pronto["cabecalho"]
            )
            assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/nfe/dfe/recebidos")).status_code == 401

    async def test_isolamento_entre_tenants(self, cliente, sessao_db, tenant_pronto) -> None:
        outro = await _tenant(sessao_db)
        await guardar(
            sessao_db,
            tenant_id=outro.id,
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])
        assert resposta.json()["total"] == 0


class TestControle:
    async def test_cria_no_inicial(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["ultimo_nsu"] == "000000000000000"
        assert corpo["lacunas"] == []

    async def test_mostra_lacuna(self, cliente, sessao_db, tenant_pronto) -> None:
        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        await guardar(
            sessao_db,
            tenant_id=tenant.id,
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000003",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        corpo = resposta.json()
        assert corpo["ultimo_nsu"] == "000000000000001"
        assert corpo["max_nsu"] == "000000000000003"
        assert corpo["lacunas"] == ["2", "3"]

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/nfe/dfe/controle")).status_code == 401

    async def test_leitura_do_controle_nao_grava(self, cliente, sessao_db, tenant_pronto) -> None:
        """`GET` não grava: efeito colateral em leitura é surpresa, e num pedido sem commit nem persistiria."""
        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200

        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        linha = await sessao_db.scalar(
            select(DfeControle).where(DfeControle.tenant_id == tenant.id)
        )
        assert linha is None
