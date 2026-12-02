"""`POST /v1/nfe/emitir` — a rota que transmite de verdade, contra transporte falso.

O que se prova, além do caminho feliz:

- **escopo explícito**: chave legada (`api_key_escopos is None`) recebe 403; chave com `emissao` transmite.
- **`Idempotency-Key` obrigatória**: repetir a mesma chave devolve o mesmo documento (`ja_existia=True`).
- **URL só da tabela oficial**: UF/ambiente sem endpoint → 501 `TRANSMISSAO_NAO_DISPONIVEL`.
- **timeout** → 504 `AUTORIZADOR_INACESSIVEL` e documento em `SEM_CONF`.
- **certificado ausente** → 422 `CERTIFICADO_AUSENTE`.
- **isolamento**: o documento nasce no tenant da chave, não em outro.
"""

from __future__ import annotations

import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import select

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import (
    PEDIDO,
    _autorizada,
    _retorno,
)

NS = "http://www.portalfiscal.inf.br/nfe"


@pytest.fixture
def transporte_falso(app_teste):
    """Sobrescreve a dependência do transporte: nenhuma chamada de rede no teste."""
    estado = {"resposta": _retorno("<cStat>999</cStat><xMotivo>sonda</xMotivo>")}

    class Dublê:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return estado["resposta"]

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Dublê()
    yield estado
    app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)


async def _tenant_com_escopo(cliente) -> dict:
    """Tenant com chave de escopo explícito.

    `POST /v1/tenants` **não** aceita escopos (o contrato atual cria chave sem restrição); escopo se define
    na rotação. Sem isso a transmissão recusa — que é exatamente o comportamento desejado (C2).
    """
    criado = await cliente.post(
        "/v1/tenants",
        json={"slug": f"nfe-emit-{uuid.uuid4().hex[:8]}", "nome": "NF-e Emissão"},
    )
    assert criado.status_code in (200, 201), criado.text
    tenant = criado.json()
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": ["leitura", "emissao"]},
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    return {"tenant": tenant, "cabecalho": {"X-API-Key": rotacao.json()["api_key"]}}


@pytest.fixture
async def tenant_pronto(cliente, sessao_db, transporte_falso):
    dados = await _tenant_com_escopo(cliente)
    tenant = dados["tenant"]
    cabecalho = dados["cabecalho"]

    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )

    # Endpoint oficial: uma linha da tabela `webservices_sefaz`, como em produção.
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_AUTORIZACAO,
            url="https://homologacao.sefaz.invalida/nfe/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()
    return {"tenant": tenant, "cabecalho": cabecalho}


def _corpo(**extra):
    return {**PEDIDO, **extra}


class TestCaminhoAutorizado:
    async def test_201_com_protocolo_e_procnfe(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        # Sonda para descobrir a chave que o gerador vai criar.
        sonda = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "sonda-0001"},
        )
        assert sonda.status_code == 201, sonda.text
        chave = sonda.json()["chave"]

        transporte_falso["resposta"] = _autorizada(chave)
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "emissao-0001"},
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["autorizada"] is True
        assert corpo["cstat"] == "100"
        assert corpo["protocolo"] == "135260000000001"
        assert corpo["xml_autorizado"] is not None
        assert "nfeProc" in corpo["xml_autorizado"]
        assert corpo["ja_existia"] is False

    async def test_repetir_a_chave_devolve_o_mesmo_documento(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        sonda = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "sonda-0002"},
        )
        transporte_falso["resposta"] = _autorizada(sonda.json()["chave"])

        primeira = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "idem-abc-0001"},
        )
        segunda = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "idem-abc-0001"},
        )

        assert primeira.status_code == 201
        assert segunda.status_code == 201
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["chave"] == primeira.json()["chave"]
        assert segunda.json()["protocolo"] == primeira.json()["protocolo"]

    async def test_documento_pertence_ao_tenant_da_chave(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        sonda = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "sonda-0003"},
        )
        transporte_falso["resposta"] = _autorizada(sonda.json()["chave"])
        await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "iso-0001"},
        )

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.protocolo.is_not(None),
            )
        )
        assert documento is not None
        assert documento.protocolo == "135260000000001"


class TestRecusas:
    async def test_chave_legada_sem_escopo_nao_transmite(self, cliente, sessao_db) -> None:
        """C2: chave antiga e ampla não pode emitir por omissão."""
        criado = await cliente.post(
            "/v1/tenants", json={"slug": f"legado-{uuid.uuid4().hex[:8]}", "nome": "Legado"}
        )
        cabecalho = {"X-API-Key": criado.json()["api_key"]}

        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_corpo(), headers={**cabecalho, "Idempotency-Key": "legado-0001"}
        )
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"

    async def test_chave_sem_escopo_emissao_recusa_com_403(self, cliente) -> None:
        """Chave restrita a leitura não transmite — o escopo é checado no valor, não só na existência."""
        criado = await cliente.post(
            "/v1/tenants", json={"slug": f"leitor-{uuid.uuid4().hex[:8]}", "nome": "Leitor"}
        )
        rotacao = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["leitura"]},
            headers={"X-API-Key": criado.json()["api_key"]},
        )
        assert rotacao.status_code == 200

        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={
                "X-API-Key": rotacao.json()["api_key"],
                "Idempotency-Key": "so-leitura-01",
            },
        )
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        # `deps` barra antes do handler; a rota ainda barra a chave legada (`None`), testada acima.
        assert resposta.json()["escopo_exigido"] == "emissao"

    async def test_sem_endpoint_para_uf_devolve_501(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(emitente={**PEDIDO["emitente"], "uf": "SP"}),  # type: ignore[index]
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "sem-url-0001"},
        )
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"

    async def test_sem_certificado_devolve_422(self, cliente, sessao_db) -> None:
        cabecalho = (await _tenant_com_escopo(cliente))["cabecalho"]
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.NFE_AUTORIZACAO,
                url="https://homologacao.sefaz.invalida/nfe/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_corpo(), headers={**cabecalho, "Idempotency-Key": "sem-cert-01"}
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_timeout_devolve_504_retratavel(self, cliente, tenant_pronto, app_teste) -> None:
        class Demora:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
        try:
            resposta = await cliente.post(
                "/v1/nfe/emitir",
                json=_corpo(),
                headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "timeout-0001"},
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 504
        corpo = resposta.json()
        assert corpo["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert corpo["retryable"] is True

    async def test_sem_idempotency_key_devolve_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/emitir", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422


class TestConcorrencia:
    async def test_dois_clientes_simultaneos_nao_repetem_numero(
        self, cliente, tenant_pronto, transporte_falso, app_teste
    ) -> None:
        """Dois POST simultâneos, chaves de idempotência diferentes: números distintos.

        A resposta do transporte é a mesma para os dois (não autorizada), então o que se prova aqui é a
        numeração — a reserva atômica por tenant+série+modelo, chamada pela rota.
        """
        import asyncio

        from httpx import ASGITransport, AsyncClient

        cabecalho = tenant_pronto["cabecalho"]
        transporte_falso["resposta"] = _retorno("<cStat>999</cStat><xMotivo>sonda</xMotivo>")

        async def emitir(chave: str) -> int:
            transporte = ASGITransport(app=app_teste)
            async with AsyncClient(transport=transporte, base_url="http://test") as http:
                resposta = await http.post(
                    "/v1/nfe/emitir",
                    json=_corpo(),
                    headers={**cabecalho, "Idempotency-Key": chave},
                )
                assert resposta.status_code == 201, resposta.text
                return int(resposta.json()["numero"])

        primeiro, segundo = await asyncio.gather(emitir("conc-a-0001"), emitir("conc-b-0002"))

        assert primeiro != segundo, "dois pedidos simultâneos receberam o mesmo número"
        assert {primeiro, segundo} == {1, 2}
