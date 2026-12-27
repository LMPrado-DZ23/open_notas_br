"""Isolamento cruzado em logs (ADR 0015, 2ª fatia): o log de B não carrega nada de A, nem segredo de ninguém.

Os registros são lidos da **saída real** do processo: `configurar_logging` (o mesmo do boot) grava JSON no stdout
capturado, com o filtro de contexto e o redator de campos sensíveis do projeto. Nada de handler montado pelo teste.

O que se prova:

1. o filtro de contexto põe `consumidor_id` e `tenant_id` em toda linha emitida dentro de uma requisição (ou de um
   trabalho do worker), e a linha de resumo da requisição também os carrega;
2. varrendo todas as linhas emitidas durante uma bateria de requisições de B — inclusive as que atacam recursos de
   A e as recusadas —, nenhuma traz identificador, CNPJ, chave, prefixo ou segredo de A;
3. nenhuma linha traz segredo: chave de API (tenant ou consumidor), segredo de webhook, senha do certificado;
4. nem o texto livre da nota (descrição do serviço), que é dado de cliente.
"""

from __future__ import annotations

import io
import json
import logging
import sys
import uuid

import pytest
from app.consumidores import contexto as contexto_consumidor
from app.core.logging import FiltroContexto, configurar_logging

from tests.consumidor_comum import (
    CORPO_NFSE,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

#: CNPJ sintético de A (DV válido), diferente do certificado padrão dos testes, que B usa.
CNPJ_A = "11444777000161"


@pytest.fixture
def log_json(monkeypatch):
    """Logging do processo em JSON, como no boot (`configurar_logging` escreve no `sys.stdout`), com a saída
    num buffer; devolve uma função que lê as linhas emitidas desde a última leitura. Restaura tudo ao sair."""
    saida = io.StringIO()
    monkeypatch.setattr(sys, "stdout", saida)
    raiz = logging.getLogger()
    anteriores, nivel = list(raiz.handlers), raiz.level
    configurar_logging("INFO", json_output=True)
    lidas = 0

    def ler() -> list[dict]:
        nonlocal lidas
        texto = saida.getvalue()
        novas, lidas = texto[lidas:], len(texto)
        return [json.loads(linha) for linha in novas.splitlines() if linha.strip()]

    yield ler
    for manipulador in list(raiz.handlers):
        raiz.removeHandler(manipulador)
    for manipulador in anteriores:
        raiz.addHandler(manipulador)
    raiz.setLevel(nivel)


async def _preparar_a(cliente, cab: dict) -> None:
    config = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "5200258",
            "regime_inicio": "2020-01-01",
            "uf": "GO",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010501",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        },
        headers=cab,
    )
    assert config.status_code == 200, config.text
    certificado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(cnpj=CNPJ_A), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cab,
    )
    assert certificado.status_code in (200, 201), certificado.text


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    a = await criar_consumidor(cliente, f"log-a-{uuid.uuid4().hex[:6]}")
    b = await criar_consumidor(cliente, f"log-b-{uuid.uuid4().hex[:6]}")
    tenant_a = await criar_tenant(cliente, a, escopos=["leitura", "emissao"])
    tenant_b = await criar_tenant(cliente, b, escopos=["leitura", "emissao"])
    await _preparar_a(cliente, tenant_a["cab"])
    await preparar_emissao_nfse(cliente, tenant_b["cab"])
    empresa = await cliente.post(
        f"/v1/consumidor/tenants/{tenant_a['id']}/empresas",
        json={"cnpj_raiz": CNPJ_A[:8], "nome": "Empresa de A"},
        headers=a["cab"],
    )
    assert empresa.status_code == 201, empresa.text
    hook_a = await cliente.post(
        "/v1/me/webhook", json={"url": "https://a.example.com/hook"}, headers=tenant_a["cab"]
    )
    emitida = await cliente.post(
        "/v1/emissoes",
        json=CORPO_NFSE,
        headers={**tenant_a["cab"], "Idempotency-Key": "log-a-0001"},
    )
    assert emitida.status_code == 201, emitida.text
    yield {
        "a": a,
        "b": b,
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "empresa_a": empresa.json()["id"],
        "invoice_a": emitida.json()["invoice_id"],
        "segredo_a": hook_a.json()["segredo"],
    }
    app_teste.dependency_overrides.clear()


async def _bateria_de_b(cliente, cenario) -> dict[str, str]:
    """Requisições de B: as próprias (com sucesso e com erro) e os ataques aos recursos de A."""
    b, tenant_b = cenario["b"], cenario["tenant_b"]
    hook_b = await cliente.post(
        "/v1/consumidor/webhook", json={"url": "https://b.example.com/hook"}, headers=b["cab"]
    )
    assert hook_b.status_code == 200
    respostas = [
        await cliente.get("/v1/me", headers=tenant_b["cab"]),
        await cliente.post(
            "/v1/emissoes",
            json={**CORPO_NFSE, "descricao": "Servico sigiloso do consumidor B"},
            headers={**tenant_b["cab"], "Idempotency-Key": "log-b-0001"},
        ),
        await cliente.get(f"/v1/emissoes/{cenario['invoice_a']}", headers=tenant_b["cab"]),
        await cliente.get(f"/v1/emissoes/{cenario['invoice_a']}/danfse", headers=tenant_b["cab"]),
        await cliente.get(f"/v1/consumidor/tenants/{cenario['tenant_a']['id']}", headers=b["cab"]),
        await cliente.get(
            f"/v1/consumidor/tenants/{cenario['tenant_a']['id']}/empresas/{cenario['empresa_a']}",
            headers=b["cab"],
        ),
        await cliente.get("/v1/consumidor/uso", headers=b["cab"]),
        await cliente.get("/v1/me", headers={"X-API-Key": "nb_chave_que_nao_existe_000000"}),
        await cliente.get("/v1/consumidor", headers={"X-API-Key": "nbc_chave_que_nao_existe_0000"}),
    ]
    assert [r.status_code for r in respostas] == [200, 201, 404, 404, 404, 404, 200, 401, 401]
    return {"segredo_b": hook_b.json()["segredo"]}


class TestLogsDeB:
    async def test_nenhuma_linha_de_b_carrega_dado_de_a_nem_segredo(
        self, cliente, cenario, log_json
    ) -> None:
        """Mutações que derrubam: tirar o `FiltroContexto` do destino; tirar o consumidor da linha de resumo."""
        log_json()  # descarta o que A produziu na preparação
        segredos_b = await _bateria_de_b(cliente, cenario)
        linhas = log_json()
        texto = "\n".join(json.dumps(linha, ensure_ascii=False) for linha in linhas)

        a, tenant_a = cenario["a"], cenario["tenant_a"]
        de_a = {
            "consumidor de A": a["id"],
            "tenant de A": tenant_a["id"],
            "chave do tenant de A": tenant_a["cab"]["X-API-Key"],
            "prefixo da chave do tenant de A": tenant_a["cab"]["X-API-Key"][:11],
            "credencial de A": a["chave"],
            "prefixo da credencial de A": a["chave"][:12],
            "CNPJ de A": CNPJ_A,
            "raiz do CNPJ de A": CNPJ_A[:8],
            "empresa de A": cenario["empresa_a"],
            "nota de A": cenario["invoice_a"],
            "segredo de webhook de A": cenario["segredo_a"],
        }
        vazou = sorted(
            (nome, linha.get("mensagem"))
            for nome, valor in de_a.items()
            for linha in linhas
            if valor in json.dumps(linha, ensure_ascii=False)
        )
        assert vazou == [], f"o log de B carrega (dado de A, linha): {vazou}"

        b, tenant_b = cenario["b"], cenario["tenant_b"]
        segredos = {
            "chave do tenant de B": tenant_b["cab"]["X-API-Key"],
            "credencial de B": b["chave"],
            "segredo de webhook de B": segredos_b["segredo_b"],
            "senha do certificado": SENHA.decode(),
            "descrição do serviço (dado de cliente)": "Servico sigiloso do consumidor B",
        }
        vazou = sorted(nome for nome, valor in segredos.items() if valor in texto)
        assert vazou == [], f"segredo ou PII no log: {vazou}"

        resumos = [linha for linha in linhas if linha.get("mensagem") == "requisicao"]
        assert len(resumos) == 10  # o webhook de B e as nove da bateria
        autenticadas = [r for r in resumos if r["status"] != 401]
        assert {r["consumidor_id"] for r in autenticadas} == {b["id"]}
        assert {r.get("tenant_id") for r in autenticadas if r["rota"].startswith("/v1/me")} == {
            tenant_b["id"]
        }, [(r["rota"], r.get("tenant_id")) for r in autenticadas]
        assert all(r.get("consumidor_id") is None for r in resumos if r["status"] == 401)

        dentro_da_rota = [
            linha for linha in linhas if linha.get("mensagem") == "webhook_sem_endpoint"
        ]
        assert dentro_da_rota, "a emissão de B sem webhook do tenant registra a ausência"
        assert {(linha["consumidor_id"], linha["tenant_id"]) for linha in dentro_da_rota} == {
            (b["id"], tenant_b["id"])
        }, "o filtro de contexto põe consumidor e tenant em linha que não os passou"


class TestLinhaDeRequisicao:
    async def test_rota_sai_pelo_molde_mesmo_com_parametro_igual_a_segmento_fixo(
        self, cliente, cenario, log_json
    ) -> None:
        """Mutação que derruba: voltar a trocar o valor do parâmetro no caminho (`replace` global)."""
        cab = cenario["tenant_b"]["cab"]
        log_json()

        for valor in ("v1", "emissoes", "1"):
            resposta = await cliente.get(f"/v1/emissoes/{valor}", headers=cab)
            assert resposta.status_code == 422
        rotas = [linha["rota"] for linha in log_json() if linha.get("mensagem") == "requisicao"]
        assert rotas == ["/v1/emissoes/{invoice_id}"] * 3

    async def test_caminho_sem_rota_nao_leva_o_identificador_ao_log(
        self, cliente, cenario, log_json
    ) -> None:
        """Mutação que derruba: devolver `request.url.path` quando nenhuma rota casou."""
        identificador = "11444777000161-segredo-do-cliente"
        log_json()

        resposta = await cliente.get(
            f"/v1/rota-que-nao-existe/{identificador}", headers=cenario["tenant_b"]["cab"]
        )

        assert resposta.status_code == 404
        linhas = log_json()
        assert [linha["rota"] for linha in linhas if linha.get("mensagem") == "requisicao"] == [
            "<sem rota>"
        ]
        assert not [linha for linha in linhas if identificador in json.dumps(linha)]

    async def test_requisicao_que_falha_tambem_diz_quem_agiu(
        self, app_teste, cliente, cenario, log_json
    ) -> None:
        """Mutação que derruba: tirar `_quem_agiu` da linha `requisicao_falhou`."""
        from app.api.deps import tenant_atual
        from fastapi import Depends

        async def explode() -> None:
            raise RuntimeError("falha de teste sem tratamento")

        app_teste.add_api_route(
            "/v1/_teste/explode/{codigo}", explode, dependencies=[Depends(tenant_atual)]
        )
        log_json()

        with pytest.raises(RuntimeError, match="falha de teste"):
            await cliente.get("/v1/_teste/explode/1", headers=cenario["tenant_b"]["cab"])

        falhas = [linha for linha in log_json() if linha.get("mensagem") == "requisicao_falhou"]
        assert [
            (linha["rota"], linha["consumidor_id"], linha["tenant_id"]) for linha in falhas
        ] == [("/v1/_teste/explode/{codigo}", cenario["b"]["id"], cenario["tenant_b"]["id"])]


class TestFiltroDeContexto:
    def test_trabalho_do_worker_e_fora_de_contexto(self, log_json) -> None:
        consumidor, tenant = uuid.uuid4(), uuid.uuid4()
        logger = logging.getLogger("app.worker.teste")

        with contexto_consumidor.usando(consumidor, tenant):
            logger.warning("dentro")
        logger.warning("fora")
        logger.warning(
            "explicito", extra={"consumidor_id": "c-explicito", "tenant_id": "t-explicito"}
        )

        dentro, fora, explicito = log_json()
        assert (dentro["consumidor_id"], dentro["tenant_id"]) == (str(consumidor), str(tenant))
        assert (fora["consumidor_id"], fora["tenant_id"]) == (None, None)
        assert (explicito["consumidor_id"], explicito["tenant_id"]) == (
            "c-explicito",
            "t-explicito",
        )

    def test_o_trabalho_do_worker_nao_herda_e_devolve_o_contexto_inteiro(self) -> None:
        def contexto() -> tuple[uuid.UUID | None, ...]:
            return (
                contexto_consumidor.atual(),
                contexto_consumidor.tenant_atual(),
                contexto_consumidor.dono_atual(),
            )

        anterior = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
        trabalho = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
        with contexto_consumidor.usando(*anterior):
            with contexto_consumidor.usando(*trabalho[:2]):
                assert contexto() == (*trabalho[:2], None), "o dono anterior não vale aqui dentro"
            assert contexto() == anterior
            with (
                pytest.raises(RuntimeError, match="falha"),
                contexto_consumidor.usando(*trabalho),
            ):
                assert contexto() == trabalho
                raise RuntimeError("falha")
            assert contexto() == anterior, "devolve também quando o trabalho falha"
        assert contexto() == (None, None, None)

    def test_filtro_nunca_descarta_registro(self) -> None:
        registro = logging.LogRecord("x", logging.INFO, __file__, 1, "m", (), None)

        assert FiltroContexto().filter(registro) is True
        assert registro.consumidor_id is None and registro.tenant_id is None
