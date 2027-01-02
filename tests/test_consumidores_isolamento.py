"""Isolamento cruzado entre consumidores: DB, API e sob concorrência (ADR 0015, V7 §10).

Três camadas, cada uma com prova própria:

1. **Inventário** (`TestInventario`): toda rota multiconsumidor com identificador tem um caso de ataque
   (`tests/consumidor_comum.py::ROTAS_MULTICONSUMIDOR`, que `tests/test_seguranca_bola.py` também conta), e toda rota `/v1/consumidor`
   recusa pedido sem credencial e com chave de tenant. Rota nova sem decisão quebra a suíte.
2. **API** (`TestAtaque`, `TestListagens`): o consumidor B, com credencial de escopo completo e recursos próprios,
   chama cada rota com os identificadores do consumidor A, com identificadores que não existem e — nas rotas com
   mais de um identificador — com o próprio tenant e o recurso de A. Recurso alheio e inexistente têm de dar a
   mesma resposta, e nenhuma linha muda. As listagens de B não podem conter nenhum identificador de A.
3. **DB** (`TestBanco`): as funções de serviço, chamadas direto com o consumidor B e os ids de A, não devolvem
   nada — o filtro de consumidor está no SQL, não só na rota.
4. **Concorrência** (`TestConcorrencia`): os dois consumidores em paralelo, por clientes independentes, lendo o
   que é seu e atacando o do outro; e dois consumidores emitindo no mesmo tenant ao mesmo tempo sem duplicar
   número.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any

import pytest
from app.consumidores import service
from app.consumidores.escopos import ESCOPOS_CONSUMIDOR_PADRAO
from app.db.models.consumidor import UsoConsumidor
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import TenantFiscalConfig
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from tests.consumidor_comum import (
    CORPO_NFSE,
    ROTAS_MULTICONSUMIDOR,
    Ataque,
    criar_consumidor,
    criar_hierarquia,
    criar_tenant,
    ja_conferida,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)

#: Parâmetro de caminho → recurso do cenário.
_RECURSO_DO_PARAMETRO = {
    "tenant_id": "tenant",
    "empresa_id": "empresa",
    "estabelecimento_id": "estabelecimento",
    "credencial_id": "credencial",
    "chave_id": "chave_da_empresa",
}


#: Tabelas do multiconsumidor cujo conteúdo um ataque não pode mudar (uso e trilha mudam por desenho: contam e
#: registram o pedido de quem ataca, atribuído a ele).
_TABELAS_PROTEGIDAS = (
    "consumidores",
    "credenciais_consumidor",
    "tenants",
    "empresas",
    "estabelecimentos",
    "vinculos_consumidor",
    "chaves_tenant",
)


async def _montar_lado(cliente, slug: str) -> dict:
    # `chaves` não vem por padrão; sem ele, a rota recusaria o ataque pelo escopo, e não pelo dono.
    consumidor = await criar_consumidor(cliente, slug, [*ESCOPOS_CONSUMIDOR_PADRAO, "chaves"])
    tenant = await criar_tenant(cliente, consumidor)
    hierarquia = await criar_hierarquia(cliente, consumidor, tenant)
    chave = await cliente.post(
        f"/v1/consumidor/tenants/{tenant['id']}/chaves",
        json={"nome": "leitura", "escopos": ["leitura"], "dias_validade": None},
        headers=consumidor["cab"],
    )
    assert chave.status_code == 201, chave.text
    return {
        "consumidor": consumidor,
        "tenant": tenant,
        "chave_da_empresa": chave.json()["id"],
        **hierarquia,
    }


@pytest.fixture
async def cenario(cliente, app_teste):
    """A e B com tenant, empresa e estabelecimento; C é dono de um tenant que autoriza A, e A autoriza C."""
    ligar_admin(app_teste)
    a = await _montar_lado(cliente, "consumidor-a")
    b = await _montar_lado(cliente, "consumidor-b")
    c = await _montar_lado(cliente, "consumidor-c")
    vinculo_para_a = await vincular(cliente, c["tenant"], a["consumidor"], ["leitura"])
    vinculo_do_tenant_de_a = await vincular(cliente, a["tenant"], c["consumidor"], ["leitura"])

    def ids(lado: dict, vinculo_consumidor: str, vinculo_tenant: str) -> dict[str, str]:
        return {
            "tenant": lado["tenant"]["id"],
            "empresa": lado["empresa_id"],
            "estabelecimento": lado["estabelecimento_id"],
            "credencial": lado["consumidor"]["credencial_id"],
            "chave_da_empresa": lado["chave_da_empresa"],
            "vinculo_consumidor": vinculo_consumidor,
            "vinculo_tenant": vinculo_tenant,
        }

    yield {
        "a": a,
        "b": b,
        "c": c,
        "ids_a": ids(a, vinculo_para_a["id"], vinculo_do_tenant_de_a["id"]),
        "ids_b": ids(b, str(uuid.uuid4()), str(uuid.uuid4())),
    }
    app_teste.dependency_overrides.clear()


def _caminho(molde: str, valores: dict[str, str], ataque: Ataque) -> str:
    def trocar(achado: re.Match[str]) -> str:
        nome = achado.group(1)
        if nome == "vinculo_id":
            return valores[f"vinculo_{ataque.vinculo}"]
        return valores[_RECURSO_DO_PARAMETRO[nome]]

    return re.sub(r"\{([^}]+)\}", trocar, molde)


async def _chamar(cliente, rota: str, valores: dict[str, str], cenario: dict):
    ataque = ROTAS_MULTICONSUMIDOR[rota]
    metodo, molde = rota.split(" ", 1)
    lado_b = cenario["b"]
    cab = (
        lado_b["tenant"]["cab"] if ataque.autenticacao == "tenant" else lado_b["consumidor"]["cab"]
    )
    return await cliente.request(
        metodo,
        _caminho(molde, valores, ataque),
        json=ataque.json,
        params=ataque.params,
        headers=cab,
    )


async def _foto(sessao_db) -> dict[str, list[str]]:
    foto: dict[str, list[str]] = {}
    for tabela in _TABELAS_PROTEGIDAS:
        linhas = (await sessao_db.execute(text(f"select * from {tabela}"))).all()
        foto[tabela] = sorted(repr(tuple(linha)) for linha in linhas)
    return foto


_VOLATEIS = frozenset({"instance", "request_id", "trace_id", "correlation_id", "timestamp"})


def _normalizar(texto: str, *identificadores: str) -> Any:
    for ident in identificadores:
        texto = texto.replace(ident, "<ID>")
    corpo = json.loads(texto)
    if isinstance(corpo, dict):
        return {k: v for k, v in corpo.items() if k not in _VOLATEIS}
    return corpo


def _inexistentes() -> dict[str, str]:
    return {
        chave: str(uuid.uuid4())
        for chave in (
            "tenant",
            "empresa",
            "estabelecimento",
            "credencial",
            "chave_da_empresa",
            "vinculo_consumidor",
            "vinculo_tenant",
        )
    }


# ---------------------------------------------------------------------------
# Inventário
# ---------------------------------------------------------------------------


def _rotas_multiconsumidor() -> dict[str, set[str]]:
    """Rotas do app vivo: todas as de `/v1/consumidor` e as com identificador de vínculo ou de consumidor."""
    from app.main import criar_app

    todas: set[str] = set()
    com_identificador: set[str] = set()
    for caminho, operacoes in criar_app().openapi()["paths"].items():
        if not (caminho.startswith("/v1/consumidor") or caminho.startswith("/v1/me/vinculos")):
            continue
        for metodo, operacao in operacoes.items():
            rota = f"{metodo.upper()} {caminho}"
            if caminho.startswith("/v1/consumidor"):
                todas.add(rota)
            if any(p["in"] == "path" for p in operacao.get("parameters") or []):
                com_identificador.add(rota)
    return {"todas": todas, "com_identificador": com_identificador}


class TestInventario:
    def test_toda_rota_com_identificador_tem_ataque(self) -> None:
        rotas = _rotas_multiconsumidor()["com_identificador"]
        assert rotas == set(ROTAS_MULTICONSUMIDOR), (
            "rota multiconsumidor sem caso de ataque (ou caso sem rota): "
            + ", ".join(sorted(rotas ^ set(ROTAS_MULTICONSUMIDOR)))
        )

    @pytest.mark.parametrize("rota", sorted(_rotas_multiconsumidor()["todas"]))
    async def test_rota_de_consumidor_exige_credencial_de_consumidor(
        self, cliente, cenario, rota: str
    ) -> None:
        metodo, molde = rota.split(" ", 1)
        caminho = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), molde)
        sem = await cliente.request(metodo, caminho)
        com_chave_de_tenant = await cliente.request(
            metodo, caminho, headers=cenario["a"]["tenant"]["cab"]
        )
        assert sem.status_code == 401, (rota, sem.text)
        assert com_chave_de_tenant.status_code == 401, (rota, com_chave_de_tenant.text)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


class TestAtaque:
    @pytest.mark.parametrize("rota", sorted(ROTAS_MULTICONSUMIDOR))
    async def test_recurso_de_outro_consumidor_responde_como_inexistente(
        self, cliente, sessao_db, cenario, rota: str
    ) -> None:
        ids_a, nada = cenario["ids_a"], _inexistentes()
        antes = await _foto(sessao_db)

        alheio = await _chamar(cliente, rota, ids_a, cenario)
        inexistente = await _chamar(cliente, rota, nada, cenario)

        assert alheio.status_code == inexistente.status_code == 404, (
            f"{rota}: A deu {alheio.status_code} {alheio.text}; inexistente {inexistente.status_code}"
        )
        todos = (*ids_a.values(), *nada.values())
        assert _normalizar(alheio.text, *todos) == _normalizar(inexistente.text, *todos)
        assert await _foto(sessao_db) == antes, f"{rota}: o ataque de B mudou dado protegido"

    @pytest.mark.parametrize("rota", sorted(r for r in ROTAS_MULTICONSUMIDOR if r.count("{") > 1))
    async def test_recurso_de_a_pendurado_no_tenant_de_b(
        self, cliente, sessao_db, cenario, rota: str
    ) -> None:
        """BOLA por composição: B usa o **próprio** tenant (e empresa) no caminho e o último id é de A."""
        ids_a, ids_b = cenario["ids_a"], cenario["ids_b"]
        ultimo = re.findall(r"\{([^}]+)\}", rota)[-1]
        recurso = _RECURSO_DO_PARAMETRO[ultimo]
        antes = await _foto(sessao_db)

        aleatorio = str(uuid.uuid4())
        misturado = await _chamar(cliente, rota, {**ids_b, recurso: ids_a[recurso]}, cenario)
        inexistente = await _chamar(cliente, rota, {**ids_b, recurso: aleatorio}, cenario)

        assert misturado.status_code == inexistente.status_code == 404, (rota, misturado.text)
        assert _normalizar(misturado.text, ids_a[recurso], aleatorio) == _normalizar(
            inexistente.text, ids_a[recurso], aleatorio
        )
        assert await _foto(sessao_db) == antes

    async def test_contraprova_o_dono_alcanca_os_proprios_recursos(self, cliente, cenario) -> None:
        """Sem isto, um 404 geral passaria por isolamento."""
        a, ids = cenario["a"], cenario["ids_a"]
        cab = a["consumidor"]["cab"]
        base = f"/v1/consumidor/tenants/{ids['tenant']}/empresas/{ids['empresa']}"
        for caminho in (
            f"/v1/consumidor/tenants/{ids['tenant']}",
            base,
            f"{base}/estabelecimentos",
            f"{base}/estabelecimentos/{ids['estabelecimento']}",
            f"/v1/consumidor/tenants/{ids['tenant']}/chaves",
        ):
            assert (await cliente.get(caminho, headers=cab)).status_code == 200, caminho
        credencial = await cliente.post(
            f"/v1/consumidor/vinculos/{ids['vinculo_consumidor']}/credencial", headers=cab
        )
        assert credencial.status_code == 200


class TestListagens:
    async def test_nada_de_a_aparece_para_b(self, cliente, cenario) -> None:
        a, b = cenario["a"], cenario["b"]
        segredos_de_a = {
            *cenario["ids_a"].values(),
            a["consumidor"]["id"],
            a["consumidor"]["slug"],
            a["tenant"]["slug"],
            a["consumidor"]["chave"][:12],
        }
        cab = b["consumidor"]["cab"]
        for caminho in (
            "/v1/consumidor",
            "/v1/consumidor/tenants",
            "/v1/consumidor/credenciais",
            "/v1/consumidor/vinculos",
            "/v1/consumidor/uso",
            "/v1/consumidor/auditoria",
            f"/v1/consumidor/tenants/{b['tenant']['id']}/empresas",
            f"/v1/consumidor/tenants/{b['tenant']['id']}/chaves",
        ):
            resposta = await cliente.get(caminho, headers=cab)
            assert resposta.status_code == 200, caminho
            vazados = sorted(s for s in segredos_de_a if s in resposta.text)
            assert not vazados, f"{caminho} mostra dado de A a B: {vazados}"

        [tenant_de_b] = (await cliente.get("/v1/consumidor/tenants", headers=cab)).json()
        assert tenant_de_b["id"] == b["tenant"]["id"]

    async def test_tenant_de_b_nao_lista_vinculos_do_tenant_de_a(self, cliente, cenario) -> None:
        vinculos = (
            await cliente.get("/v1/me/vinculos", headers=cenario["b"]["tenant"]["cab"])
        ).json()
        assert vinculos == []


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------


class TestBanco:
    async def test_servico_filtra_pelo_consumidor_no_sql(self, sessao_db, cenario) -> None:
        ids = {k: uuid.UUID(v) for k, v in cenario["ids_a"].items()}
        b = uuid.UUID(cenario["b"]["consumidor"]["id"])
        b_tenant = uuid.UUID(cenario["b"]["tenant"]["id"])
        b_empresa = uuid.UUID(cenario["b"]["empresa_id"])

        chamadas = [
            service.tenant_acessivel(sessao_db, b, ids["tenant"]),
            service.listar_empresas(sessao_db, b, ids["tenant"]),
            service.obter_empresa(sessao_db, b, ids["tenant"], ids["empresa"]),
            service.obter_empresa(sessao_db, b, b_tenant, ids["empresa"]),
            service.listar_estabelecimentos(sessao_db, b, ids["tenant"], ids["empresa"]),
            service.obter_estabelecimento(
                sessao_db, b, b_tenant, b_empresa, ids["estabelecimento"]
            ),
            service.criar_empresa(
                sessao_db,
                b,
                ids["tenant"],
                cnpj_raiz="99888777",
                nome="X",
                reconferir=ja_conferida,
            ),
            service.revogar_credencial(sessao_db, b, ids["credencial"]),
            service.emitir_credencial_de_vinculo(
                sessao_db, b, ids["vinculo_consumidor"], reconferir=ja_conferida
            ),
            service.revogar_vinculo(sessao_db, b_tenant, ids["vinculo_tenant"]),
        ]
        for chamada in chamadas:
            with pytest.raises(service.RecursoNaoEncontrado):
                await chamada

        alcancados = {t.id for t, _ in await service.listar_tenants(sessao_db, b)}
        assert alcancados == {b_tenant}
        assert {c.consumidor_id for c in await service.listar_credenciais(sessao_db, b)} == {b}
        assert await service.listar_vinculos_do_consumidor(sessao_db, b) == []
        assert {
            v.tenant_id for v, _ in await service.listar_vinculos_do_tenant(sessao_db, b_tenant)
        } == set()
        assert {e.consumidor_id for e in await service.auditoria(sessao_db, b, limite=500)} == {b}


# ---------------------------------------------------------------------------
# Concorrência
# ---------------------------------------------------------------------------


class TestConcorrencia:
    async def test_dois_consumidores_em_paralelo_sem_vazamento(self, app_teste, cenario) -> None:
        a, b = cenario["a"], cenario["b"]

        async def pedido(cab: dict, caminho: str) -> tuple[str, int, str]:
            transporte = ASGITransport(app=app_teste)
            async with AsyncClient(transport=transporte, base_url="http://test") as http:
                resposta = await http.get(caminho, headers=cab)
                return caminho, resposta.status_code, resposta.text

        def roteiro(meu: dict, outro: dict) -> list[tuple[dict, str, bool]]:
            cab = meu["consumidor"]["cab"]
            proprio = f"/v1/consumidor/tenants/{meu['tenant']['id']}/empresas/{meu['empresa_id']}"
            alheio = (
                f"/v1/consumidor/tenants/{outro['tenant']['id']}/empresas/{outro['empresa_id']}"
            )
            return [
                (cab, "/v1/consumidor/tenants", True),
                (cab, proprio, True),
                (cab, f"{proprio}/estabelecimentos", True),
                (cab, alheio, False),
                (cab, f"{alheio}/estabelecimentos", False),
            ]

        passos = (roteiro(a, b) + roteiro(b, a)) * 4
        respostas = await asyncio.gather(*(pedido(cab, caminho) for cab, caminho, _ in passos))

        for (_, caminho, permitido), (_, status, corpo) in zip(passos, respostas, strict=True):
            if permitido:
                assert status == 200, (caminho, corpo)
            else:
                assert status == 404, (caminho, corpo)
        for (cab, caminho, permitido), (_, _, corpo) in zip(passos, respostas, strict=True):
            dono = a if cab is a["consumidor"]["cab"] else b
            outro = b if dono is a else a
            if permitido:
                assert outro["tenant"]["id"] not in corpo and outro["empresa_id"] not in corpo, (
                    caminho
                )
                assert dono["tenant"]["id"] in corpo, caminho

    async def test_dono_e_vinculado_emitindo_juntos_nao_duplicam_numero(
        self, app_teste, cliente, sessao_db, cenario
    ) -> None:
        a, b = cenario["a"], cenario["b"]
        tenant = await criar_tenant(cliente, a["consumidor"], escopos=["leitura", "emissao"])
        await preparar_emissao_nfse(cliente, tenant["cab"])
        vinculo = await vincular(cliente, tenant, b["consumidor"], ["leitura", "emissao"])

        async def emitir(cab: dict, chave: str) -> int:
            transporte = ASGITransport(app=app_teste)
            async with AsyncClient(transport=transporte, base_url="http://test") as http:
                resposta = await http.post(
                    "/v1/emissoes", json=CORPO_NFSE, headers={**cab, "Idempotency-Key": chave}
                )
                return resposta.status_code

        pedidos = [
            emitir(cab, f"par-{lado}-{i}")
            for i in range(4)
            for lado, cab in (("dono", tenant["cab"]), ("vinculado", vinculo["cab"]))
        ]
        assert sorted(await asyncio.gather(*pedidos)) == [201] * 8

        tenant_id = uuid.UUID(tenant["id"])
        dps = (
            (
                await sessao_db.execute(
                    select(FiscalDocument.xml_assinado).where(FiscalDocument.tenant_id == tenant_id)
                )
            )
            .scalars()
            .all()
        )
        numeros = sorted(int(re.search(r"<nDPS>(\d+)</nDPS>", x).group(1)) for x in dps)
        assert numeros == list(range(1, 9)), f"numeração sob concorrência: {numeros}"
        proximo = (
            await sessao_db.execute(
                select(TenantFiscalConfig.proximo_numero_dps).where(
                    TenantFiscalConfig.tenant_id == tenant_id
                )
            )
        ).scalar_one()
        assert proximo == 9

    async def test_contador_de_uso_e_atomico(self, app_teste, sessao_db, cenario) -> None:
        a = cenario["a"]
        consumidor_id = uuid.UUID(a["consumidor"]["id"])

        async def total() -> int:
            sessao_db.expire_all()
            return (
                await sessao_db.execute(
                    select(UsoConsumidor.total).where(
                        UsoConsumidor.consumidor_id == consumidor_id,
                        UsoConsumidor.tenant_id.is_(None),
                        UsoConsumidor.operacao == "leitura",
                    )
                )
            ).scalar_one_or_none() or 0

        antes = await total()

        async def ler() -> int:
            transporte = ASGITransport(app=app_teste)
            async with AsyncClient(transport=transporte, base_url="http://test") as http:
                return (
                    await http.get("/v1/consumidor", headers=a["consumidor"]["cab"])
                ).status_code

        assert set(await asyncio.gather(*(ler() for _ in range(20)))) == {200}
        assert await total() == antes + 20
