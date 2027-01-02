"""Vínculo autorizado: a mesma empresa atendida por dois consumidores sem duplicar certificado, cofre ou numeração.

Cenário: o consumidor A é dono do tenant T (A1 no cofre de T, numeração da DPS de T). T autoriza o consumidor B com a
própria chave; B emite a credencial dele para T. A e B emitem NFS-e em T — o certificado é o mesmo registro do
cofre, a numeração é o mesmo contador, e cada requisição fica atribuída ao consumidor que agiu (uso e trilha).

O que o vinculado **não** faz: trocar a chave do dono, mexer no cofre, autorizar terceiros, criar hierarquia, usar
escopo que o tenant não concedeu. Revogado o vínculo, a credencial dele morre na hora.
"""

from __future__ import annotations

import re
import uuid

import pytest
from app.consumidores.service import Conflito, autorizar_vinculo
from app.core.config import get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.consumidor import UsoConsumidor, VinculoConsumidor
from app.db.models.enums import StatusTenant
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant, TenantCertificate, TenantFiscalConfig
from sqlalchemy import func, select, text, update

from tests.consumidor_comum import (
    CORPO_NFSE,
    criar_consumidor,
    criar_hierarquia,
    criar_tenant,
    ja_conferida,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dz23-barber")
    vinculado = await criar_consumidor(cliente, "brizu")
    tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
    hierarquia = await criar_hierarquia(cliente, dono, tenant)
    yield {"dono": dono, "vinculado": vinculado, "tenant": tenant, **hierarquia}
    app_teste.dependency_overrides.clear()


async def _linha_do_tenant(sessao_db, tenant_id: str) -> tuple:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(
            select(Tenant.api_key_hash, Tenant.api_key_prefix, Tenant.api_key_escopos).where(
                Tenant.id == uuid.UUID(tenant_id)
            )
        )
    ).one()


class TestSemDuplicar:
    async def test_dois_consumidores_emitem_com_o_mesmo_certificado_e_a_mesma_numeracao(
        self, cliente, sessao_db, cenario
    ) -> None:
        tenant, dono, vinculado = cenario["tenant"], cenario["dono"], cenario["vinculado"]
        await preparar_emissao_nfse(cliente, tenant["cab"])
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura", "emissao"])
        linha_antes = await _linha_do_tenant(sessao_db, tenant["id"])

        notas = []
        for indice, cab in enumerate(
            (tenant["cab"], vinculo["cab"], tenant["cab"], vinculo["cab"])
        ):
            resposta = await cliente.post(
                "/v1/emissoes",
                json=CORPO_NFSE,
                headers={**cab, "Idempotency-Key": f"vinculo-{indice}"},
            )
            assert resposta.status_code == 201, resposta.text
            notas.append(resposta.json()["invoice_id"])
        assert len(set(notas)) == 4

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
        numeros = sorted(int(re.search(r"<nDPS>(\d+)</nDPS>", xml).group(1)) for xml in dps)
        assert numeros == [1, 2, 3, 4], "numeração duplicada ou com lacuna"
        proximo = (
            await sessao_db.execute(
                select(TenantFiscalConfig.proximo_numero_dps).where(
                    TenantFiscalConfig.tenant_id == tenant_id
                )
            )
        ).scalar_one()
        assert proximo == 5, "um contador só para os dois consumidores"

        certificados = (
            await sessao_db.execute(
                select(func.count())
                .select_from(TenantCertificate)
                .where(TenantCertificate.tenant_id == tenant_id)
            )
        ).scalar_one()
        assert certificados == 1, "o vínculo não pode duplicar o A1 no cofre"
        usados = (
            (
                await sessao_db.execute(
                    select(CertificadoUso.certificado_id).where(
                        CertificadoUso.tenant_id == tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(usados) >= 4 and len(set(usados)) == 1, (
            "as duas credenciais assinam com o mesmo A1"
        )
        assert (await sessao_db.execute(select(func.count()).select_from(Tenant))).scalar_one() == 1

        assert await _linha_do_tenant(sessao_db, tenant["id"]) == linha_antes, (
            "as requisições do vinculado não podem gravar escopo nem prefixo dele na linha do tenant"
        )

        uso = dict(
            (
                (str(consumidor), operacao),
                total,
            )
            for consumidor, operacao, total in (
                await sessao_db.execute(
                    select(
                        UsoConsumidor.consumidor_id, UsoConsumidor.operacao, UsoConsumidor.total
                    ).where(UsoConsumidor.tenant_id == tenant_id)
                )
            ).all()
        )
        assert uso[(vinculado["id"], "escrita")] == 2
        assert uso[(dono["id"], "escrita")] >= 2

    async def test_vinculado_enxerga_a_hierarquia_mas_nao_a_altera(self, cliente, cenario) -> None:
        tenant, vinculado = cenario["tenant"], cenario["vinculado"]
        await vincular(cliente, tenant, vinculado, ["leitura"])
        cab = vinculado["cab"]
        base = f"/v1/consumidor/tenants/{tenant['id']}"

        [listado] = (await cliente.get("/v1/consumidor/tenants", headers=cab)).json()
        assert (listado["id"], listado["relacao"]) == (tenant["id"], "vinculado")
        assert (await cliente.get(base, headers=cab)).json()["relacao"] == "vinculado"
        empresa = (
            await cliente.get(f"{base}/empresas/{cenario['empresa_id']}", headers=cab)
        ).json()
        assert empresa["cnpj_raiz"] == "11222333"
        estab = await cliente.get(
            f"{base}/empresas/{cenario['empresa_id']}/estabelecimentos/{cenario['estabelecimento_id']}",
            headers=cab,
        )
        assert estab.status_code == 200

        criar_empresa = await cliente.post(
            f"{base}/empresas", json={"cnpj_raiz": "99888777", "nome": "Não"}, headers=cab
        )
        assert criar_empresa.status_code == 403
        criar_estab = await cliente.post(
            f"{base}/empresas/{cenario['empresa_id']}/estabelecimentos",
            json={"cnpj": "11222333000262"},
            headers=cab,
        )
        assert criar_estab.status_code == 403


class TestLimitesDoVinculado:
    @pytest.mark.parametrize(
        ("metodo", "caminho", "corpo"),
        [
            ("POST", "/v1/me/rotacionar-chave", {"escopos": ["leitura", "emissao"]}),
            ("POST", "/v1/me/vinculos", {"consumidor": "dz23-barber", "escopos": ["leitura"]}),
            ("GET", "/v1/me/vinculos", None),
            ("GET", "/v1/me/certificados", None),
            ("GET", "/v1/me/webhook", None),
            ("PUT", "/v1/me/config-fiscal", {"municipio_ibge": "5200258"}),
            ("GET", "/v1/me/exportacao", None),
            ("GET", "/v2/nfce/credenciais/csc", None),
            ("GET", "/v2/transportador/credenciais", None),
            ("GET", "/v1/me", None),
            ("GET", "/v1/fretes/status", None),
            ("GET", "/v1/admin/permissoes", None),
            ("DELETE", "/v1/credenciais-municipais/5200258", None),
            ("DELETE", "/v1/fretes/credencial", None),
        ],
    )
    async def test_rota_que_administra_o_tenant_e_so_do_dono(
        self, cliente, sessao_db, cenario, metodo: str, caminho: str, corpo
    ) -> None:
        tenant = cenario["tenant"]
        vinculo = await vincular(cliente, tenant, cenario["vinculado"], ["leitura", "emissao"])
        antes = await _linha_do_tenant(sessao_db, tenant["id"])

        resposta = await cliente.request(metodo, caminho, json=corpo, headers=vinculo["cab"])

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert await _linha_do_tenant(sessao_db, tenant["id"]) == antes
        # A chave do dono continua valendo depois da tentativa.
        assert (await cliente.get("/v1/me", headers=tenant["cab"])).status_code == 200

    async def test_vinculado_nao_le_os_dados_do_tenant_em_v1_me(
        self, cliente, sessao_db, cenario
    ) -> None:
        """`GET /v1/me` mostra o webhook e o prefixo da chave do dono: é configuração, não operação."""
        tenant = cenario["tenant"]
        configurado = await cliente.post(
            "/v1/me/webhook",
            json={"url": "https://dono.exemplo.com.br/hook"},
            headers=tenant["cab"],
        )
        assert configurado.status_code == 200, configurado.text
        vinculo = await vincular(cliente, tenant, cenario["vinculado"], ["leitura"])
        visto = await cliente.get("/v1/me", headers=vinculo["cab"])
        assert visto.status_code == 403
        assert "dono.exemplo" not in visto.text
        assert (await cliente.get("/v1/emissoes", headers=vinculo["cab"])).status_code == 200

    async def test_escopo_do_vinculo_vale_e_nao_herda_o_do_dono(self, cliente, cenario) -> None:
        tenant = cenario["tenant"]
        vinculo = await vincular(cliente, tenant, cenario["vinculado"], ["leitura"])
        resposta = await cliente.post(
            "/v1/emissoes", json=CORPO_NFSE, headers={**vinculo["cab"], "Idempotency-Key": "x-1"}
        )
        assert resposta.status_code == 403
        assert resposta.json()["escopos"] == ["leitura"]

    async def test_tenant_suspenso_derruba_a_credencial_do_vinculo(
        self, cliente, sessao_db, cenario
    ) -> None:
        tenant = cenario["tenant"]
        vinculo = await vincular(cliente, tenant, cenario["vinculado"], ["leitura"])
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == uuid.UUID(tenant["id"]))
            .values(status=StatusTenant.SUSPENSO)
        )
        await sessao_db.commit()
        suspenso = await cliente.get("/v1/emissoes", headers=vinculo["cab"])
        assert suspenso.status_code == 403 and suspenso.json()["detail"] == "conta suspensa"


class TestCicloDoVinculo:
    async def test_autorizar_emitir_revogar_com_trilha(self, cliente, sessao_db, cenario) -> None:
        tenant, dono, vinculado = cenario["tenant"], cenario["dono"], cenario["vinculado"]
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura", "emissao"])

        listados = (await cliente.get("/v1/me/vinculos", headers=tenant["cab"])).json()
        assert [(v["id"], v["consumidor_id"], v["escopos"]) for v in listados] == [
            (vinculo["id"], vinculado["id"], ["leitura", "emissao"])
        ]
        assert listados[0]["autorizado_por"] == tenant["cab"]["X-API-Key"][:11]
        do_consumidor = (
            await cliente.get("/v1/consumidor/vinculos", headers=vinculado["cab"])
        ).json()
        assert [v["tenant_id"] for v in do_consumidor] == [tenant["id"]]
        assert "api_key" not in do_consumidor[0] and "chave_hash" not in do_consumidor[0]

        # Emitir de novo invalida a credencial anterior.
        reemitida = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=vinculado["cab"]
        )
        assert reemitida.status_code == 200
        assert (await cliente.get("/v1/emissoes", headers=vinculo["cab"])).status_code == 401
        cab_nova = {"X-API-Key": reemitida.json()["api_key"]}
        assert (await cliente.get("/v1/emissoes", headers=cab_nova)).status_code == 200

        revogado = await cliente.delete(f"/v1/me/vinculos/{vinculo['id']}", headers=tenant["cab"])
        assert revogado.status_code == 200 and revogado.json()["revogado_em"] is not None
        assert (await cliente.get("/v1/emissoes", headers=cab_nova)).status_code == 401
        sumiu = await cliente.get(
            f"/v1/consumidor/tenants/{tenant['id']}", headers=vinculado["cab"]
        )
        assert sumiu.status_code == 404
        assert (await cliente.get("/v1/consumidor/tenants", headers=vinculado["cab"])).json() == []
        nao_emite = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=vinculado["cab"]
        )
        assert nao_emite.status_code == 404
        de_novo = await cliente.delete(f"/v1/me/vinculos/{vinculo['id']}", headers=tenant["cab"])
        assert de_novo.json()["revogado_em"] == revogado.json()["revogado_em"]

        trilha = (
            await sessao_db.execute(
                select(
                    AuditoriaEvento.acao, AuditoriaEvento.consumidor_id, AuditoriaEvento.tenant_id
                )
                .where(AuditoriaEvento.recurso_tipo == "vinculo_consumidor")
                .order_by(AuditoriaEvento.criado_em)
            )
        ).all()
        por_acao = {(acao, str(consumidor)) for acao, consumidor, _ in trilha}
        assert ("vinculo.autorizar", dono["id"]) in por_acao, "quem autoriza é o tenant, pelo dono"
        assert ("vinculo.credencial.emitir", vinculado["id"]) in por_acao
        assert ("vinculo.revogar", dono["id"]) in por_acao
        assert {str(t) for _, _, t in trilha} == {tenant["id"]}

        # Depois de revogado, o tenant pode autorizar de novo.
        nova = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": vinculado["slug"], "escopos": ["leitura"]},
            headers=tenant["cab"],
        )
        assert nova.status_code == 201

    async def test_emissoes_simultaneas_deixam_valendo_so_a_chave_da_ultima(
        self, cliente, app_teste, sessao_db, cenario
    ) -> None:
        """Duas emissões ao mesmo tempo: as duas respondem 200 com a própria chave (o contrato diz que emitir
        de novo invalida a anterior); exatamente uma autentica — a que está gravada, da última a gravar."""
        import asyncio

        from app.core.security import hash_api_key
        from httpx import ASGITransport, AsyncClient

        tenant, vinculado = cenario["tenant"], cenario["vinculado"]
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura"])

        async def emitir() -> tuple[int, str]:
            async with AsyncClient(
                transport=ASGITransport(app=app_teste), base_url="http://test"
            ) as http:
                resposta = await http.post(
                    f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=vinculado["cab"]
                )
                return resposta.status_code, resposta.json()["api_key"]

        respostas = await asyncio.gather(emitir(), emitir())
        assert [s for s, _ in respostas] == [200, 200]
        chaves = [c for _, c in respostas]
        assert chaves[0] != chaves[1]

        sessao_db.expire_all()
        gravado = (
            await sessao_db.execute(
                select(VinculoConsumidor.chave_hash, VinculoConsumidor.chave_prefixo).where(
                    VinculoConsumidor.id == uuid.UUID(vinculo["id"])
                )
            )
        ).one()
        valem = [
            c
            for c in chaves
            if (await cliente.get("/v1/emissoes", headers={"X-API-Key": c})).status_code == 200
        ]
        assert len(valem) == 1, "uma e só uma das chaves emitidas em paralelo pode autenticar"
        assert hash_api_key(valem[0]) == gravado.chave_hash
        assert valem[0][:11] == gravado.chave_prefixo, "prefixo e hash vêm da mesma emissão"
        perdedora = next(c for c in chaves if c != valem[0])
        assert (
            await cliente.get("/v1/emissoes", headers={"X-API-Key": perdedora})
        ).status_code == 401

    async def test_segunda_autorizacao_simultanea_espera_a_primeira_e_vira_conflito(
        self, sessao_db, cenario
    ) -> None:
        """A primeira autorização ainda não gravou: a segunda não a vê na consulta, espera no índice único e, com a
        gravação da outra, recusa sem derrubar a transação."""
        import asyncio

        from app.db.session import obter_sessionmaker

        tenant = await sessao_db.get_one(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        pedido = {"consumidor_slug": "brizu", "escopos": ["leitura"], "autorizado_por": "teste"}
        async with obter_sessionmaker()() as primeira:
            await autorizar_vinculo(primeira, tenant, **pedido)
            segunda = asyncio.create_task(autorizar_vinculo(sessao_db, tenant, **pedido))
            async with asyncio.timeout(20):
                while not await primeira.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks"
                        " WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                    )
                ):
                    await asyncio.sleep(0.05)
            await primeira.commit()
            with pytest.raises(Conflito, match="já existe vínculo ativo"):
                await segunda
        assert await sessao_db.scalar(select(func.count()).select_from(VinculoConsumidor)) == 1

    async def test_emissao_concorrente_com_revogacao_nao_entrega_chave_de_vinculo_revogado(
        self, cliente, cenario
    ) -> None:
        """Prova no banco do `FOR UPDATE`: o tenant revoga (sem commit ainda) enquanto o consumidor emite. A
        emissão espera a revogação gravar, relê a linha e recusa. Sem a trava, a emissão leria o vínculo ainda
        ativo e devolveria 200 com uma chave para um vínculo revogado."""
        import asyncio

        from app.consumidores import service
        from app.db.session import obter_sessionmaker

        tenant, vinculado = cenario["tenant"], cenario["vinculado"]
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura"])
        consumidor_id, vinculo_id = uuid.UUID(vinculado["id"]), uuid.UUID(vinculo["id"])
        fabrica = obter_sessionmaker()

        async with fabrica() as do_tenant, fabrica() as do_consumidor:
            await service.revogar_vinculo(do_tenant, uuid.UUID(tenant["id"]), vinculo_id)
            emissao = asyncio.create_task(
                service.emitir_credencial_de_vinculo(
                    do_consumidor, consumidor_id, vinculo_id, reconferir=ja_conferida
                )
            )
            await asyncio.sleep(0.5)
            assert not emissao.done(), "a emissão leu o vínculo sem esperar a revogação gravar"
            await do_tenant.commit()
            with pytest.raises(service.RecursoNaoEncontrado):
                await asyncio.wait_for(emissao, timeout=10)
            await do_consumidor.rollback()

        async with fabrica() as leitura:
            linha = (
                await leitura.execute(
                    select(VinculoConsumidor.revogado_em, VinculoConsumidor.chave_hash).where(
                        VinculoConsumidor.id == vinculo_id
                    )
                )
            ).one()
        assert linha.revogado_em is not None and linha.chave_hash is None

    async def test_autorizacoes_recusadas(self, cliente, cenario) -> None:
        tenant, dono, vinculado = cenario["tenant"], cenario["dono"], cenario["vinculado"]
        cab = tenant["cab"]
        await vincular(cliente, tenant, vinculado, ["leitura"])

        duplicado = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": vinculado["slug"], "escopos": ["leitura"]},
            headers=cab,
        )
        assert duplicado.status_code == 409
        proprio = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": dono["slug"], "escopos": ["leitura"]},
            headers=cab,
        )
        assert proprio.status_code == 409
        desconhecido = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": "nao-existe", "escopos": ["leitura"]},
            headers=cab,
        )
        assert desconhecido.status_code == 201, "a resposta não diz se o consumidor existe"
        assert desconhecido.json()["consumidor_id"] is None
        sem_escopo = await cliente.post(
            "/v1/me/vinculos", json={"consumidor": vinculado["slug"], "escopos": []}, headers=cab
        )
        assert sem_escopo.status_code == 422
        producao = await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": vinculado["slug"], "escopos": ["producao"]},
            headers=cab,
        )
        assert producao.status_code == 422
        inexistente = await cliente.delete(f"/v1/me/vinculos/{uuid.uuid4()}", headers=cab)
        assert inexistente.status_code == 404

    async def test_consumidor_so_emite_credencial_do_proprio_vinculo(
        self, cliente, sessao_db, cenario
    ) -> None:
        tenant, vinculado = cenario["tenant"], cenario["vinculado"]
        terceiro = await criar_consumidor(cliente, "dz23-beleza")
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura"])
        alheio = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=terceiro["cab"]
        )
        inexistente = await cliente.post(
            f"/v1/consumidor/vinculos/{uuid.uuid4()}/credencial", headers=terceiro["cab"]
        )
        assert alheio.status_code == inexistente.status_code == 404
        assert alheio.json() == inexistente.json()
        hash_atual = (
            await sessao_db.execute(
                select(VinculoConsumidor.chave_hash).where(
                    VinculoConsumidor.id == uuid.UUID(vinculo["id"])
                )
            )
        ).scalar_one()
        assert hash_atual is not None
        assert (await cliente.get("/v1/emissoes", headers=vinculo["cab"])).status_code == 200


class TestTrilhaFiscal:
    async def test_emissao_de_nfe_fica_atribuida_ao_consumidor_que_agiu(
        self, cliente, app_teste, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        """A trilha de uma rota fiscal que já existia (`nfe.emitir`) ganha o consumidor sem mudar de assinatura.

        O tenant de `tenant_pronto` é do `POST /v1/tenants`, portanto do consumidor padrão. Dono e vinculado emitem
        NF-e: mesma numeração (`numeracao_nfe`), cada evento com o consumidor e o prefixo de quem agiu.
        """
        from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
        from app.db.models.numeracao import NumeracaoIdentidade

        from tests.nfe_comum import autorizar_enviado
        from tests.test_nfe_emitir_rota import _corpo

        ligar_admin(app_teste)
        vinculado = await criar_consumidor(cliente, "brizu-nfe")
        tenant = {"id": tenant_pronto["tenant"]["id"], "cab": tenant_pronto["cabecalho"]}
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura", "emissao"])
        transporte_falso["impl"] = autorizar_enviado

        chaves = {}
        for quem, cab in (("dono", tenant["cab"]), ("vinculado", vinculo["cab"])):
            resposta = await cliente.post(
                "/v1/nfe/emitir",
                json=_corpo(),
                headers={**cab, "Idempotency-Key": f"trilha-{quem}"},
            )
            assert resposta.status_code == 201, resposta.text
            chaves[quem] = resposta.json()["chave"]
        assert chaves["dono"] != chaves["vinculado"]

        eventos = {
            evento.recurso_id: evento
            for evento in (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(
                        AuditoriaEvento.acao == "nfe.emitir",
                        AuditoriaEvento.resultado == "autorizada",
                    )
                )
            ).scalars()
        }
        assert eventos[chaves["dono"]].consumidor_id == CONSUMIDOR_PADRAO_ID
        assert eventos[chaves["dono"]].ator == tenant["cab"]["X-API-Key"][:11]
        assert str(eventos[chaves["vinculado"]].consumidor_id) == vinculado["id"]
        assert eventos[chaves["vinculado"]].ator == vinculo["cab"]["X-API-Key"][:11]

        contadores = (
            (
                await sessao_db.execute(
                    select(NumeracaoIdentidade.proximo_numero).where(
                        NumeracaoIdentidade.tenant_id == uuid.UUID(tenant["id"])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert contadores == [3], "dono e vinculado usam o mesmo contador de NF-e"

        trilha_do_vinculado = (
            await cliente.get("/v1/consumidor/auditoria", headers=vinculado["cab"])
        ).json()
        assert chaves["vinculado"] in {e["recurso_id"] for e in trilha_do_vinculado}
        assert chaves["dono"] not in {e["recurso_id"] for e in trilha_do_vinculado}
        app_teste.dependency_overrides.pop(get_settings, None)


# ---------------------------------------------------------------------------
# Inventário: toda rota com chave de tenant tem decisão explícita para a credencial de vínculo
# ---------------------------------------------------------------------------

#: Grupo → decisão, com o motivo. A tabela abaixo usa estes nomes.
OPERACAO = "operação de documento (vinculado pode)"
ADMINISTRACAO = "administração do tenant (vinculado não pode)"

#: Catálogos públicos (tabelas fiscais, erros, credenciamento, CNPJ, alíquotas legais): sem dado do tenant.
_CATALOGOS = [
    "GET /v1/cadastro/credenciamento",
    "GET /v1/cadastro/credenciamento/{uf}",
    "GET /v1/cadastro/nfse/cobertura",
    "GET /v1/cadastro/nfse/municipios",
    "GET /v1/erros",
    "GET /v1/erros/{codigo}",
    "GET /v1/rejeicoes",
    "GET /v1/rejeicoes/{modelo}/{codigo}",
    "GET /v1/capacidades",
    "GET /v1/nfce/epec/servicos",
    "GET /v1/cnpj/{cnpj}",
    "GET /v1/tax/aliquotas",
    "GET /v1/tax/aliquotas/{ano}",
    "GET /v1/tax/classificacoes",
    "GET /v1/tax/classificacoes/catalogo",
    "GET /v1/tax/classificacoes/{codigo}",
    "GET /v1/tabelas/ncm",
    "GET /v1/tabelas/ncm/{codigo}",
    "GET /v1/tabelas/nbs",
    "GET /v1/tabelas/nbs/{codigo}",
    "GET /v1/tabelas/cclasstrib/{codigo}",
    "GET /v1/tabelas/imposto-seletivo/classificacoes",
    "GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}",
    "GET /v1/tabelas/imposto-seletivo/ncm/{ncm}",
    "GET /v1/tabelas/imposto-seletivo/conferencia",
    "GET /v1/tabelas/cest",
    "GET /v1/tabelas/cest/{codigo}",
    "GET /v1/tabelas/cfop",
    "GET /v1/tabelas/cfop/{codigo}",
    "GET /v1/tributario/codigos/{grupo}",
    "GET /v1/tributario/grupos",
]

#: Documento, evento, cálculo, apuração, recebidos e integração: é para isso que o vínculo existe. Usam o A1 e a
#: numeração do tenant sem expor nenhum dos dois. `GET /v1/eu` só descreve a própria credencial (papel
#: API_SERVICE), e `/v2/{modelo}/series/{serie}` mostra o próximo número, que quem emite precisa saber.
_OPERACOES = [
    "GET /v1/eu",
    # Exportação em lote (ADR 0025): operação sobre documentos; o vinculado só enxerga o que o vínculo dele pediu
    # (`tests/test_exportacao_delegacao.py`). É também a única área do acesso delegado.
    "POST /v1/exportacoes",
    "GET /v1/exportacoes",
    "GET /v1/exportacoes/{exportacao_id}",
    "DELETE /v1/exportacoes/{exportacao_id}",
    "GET /v1/exportacoes/{exportacao_id}/arquivo",
    "POST /mcp",
    "POST /v1/fretes/cotacao",
    "POST /v1/emissoes",
    "GET /v1/emissoes",
    "GET /v1/emissoes/{invoice_id}",
    "POST /v1/emissoes/{invoice_id}/reconciliar",
    "GET /v1/emissoes/{invoice_id}/danfse",
    "GET /v1/emissoes/{invoice_id}/representacao",
    "POST /v1/emissoes/{invoice_id}/cancelamento",
    "POST /v1/emissoes/{invoice_id}/eventos",
    "POST /v1/nfse/lotes-rps",
    "GET /v1/nfse/lotes-rps/{lote_id}",
    "POST /v1/nfse/lotes-rps/{lote_id}/consultar",
    "POST /v1/emissoes/{invoice_id}/substituicao",
    "GET /v1/nfse/municipal/prestadas",
    "GET /v1/nfse/municipal/tomadas",
    "GET /v1/nfse/municipal/faixa",
    "POST /v1/tax/simular",
    "GET /v1/tax/audit",
    "GET /v1/tax/audit/{registro_id}",
    "GET /v1/tax/audit/{registro_id}/integridade",
    "POST /v1/nfe/gerar",
    "POST /v1/nfe/emitir",
    "GET /v1/nfe/status",
    "GET /v1/nfe/documentos",
    "POST /v1/nfe/inutilizacao",
    "POST /v1/nfe/recibos/{recibo}",
    "GET /v1/nfe/{chave}/situacao",
    "POST /v1/nfe/{chave}/reconciliar",
    "GET /v1/nfe/{chave}/danfe",
    "POST /v1/nfe/{chave}/manifestar",
    "GET /v1/nfe/{chave}/manifestacoes",
    "POST /v1/nfe/{chave}/eventos-rtc",
    "GET /v1/nfe/{chave}/eventos-rtc",
    "POST /v1/nfe/{chave}/cancelar",
    "POST /v1/nfe/{chave}/carta-correcao",
    "POST /v1/nfe/dfe/consultar",
    "GET /v1/nfe/dfe/recebidos",
    "GET /v1/nfe/dfe/controle",
    "POST /v1/nfce/emitir",
    "POST /v1/nfce/gerar",
    "POST /v1/nfce/{chave}/regularizacao",
    "GET /v1/nfce/{chave}/regularizacao",
    "POST /v1/nfce/{chave}/regularizacao/simular",
    "POST /v1/nfce/{chave}/cancelamento",
    "GET /v1/nfce/{chave}/cancelamento",
    "POST /v1/nfce/{chave}/cancelamento-substituicao",
    "POST /v1/nfce/{chave}/cancelamento/preparar",
    "POST /v1/nfce/{chave}/cancelamento/simular",
    "POST /v1/nfce/{chave}/recibo",
    "GET /v1/nfce/{chave}/recibo",
    "POST /v1/nfce/{chave}/recibo/simular",
    "GET /v1/nfce/{chave}/situacao",
    "POST /v1/nfce/{chave}/reconciliar",
    "GET /v1/contingencia",
    "GET /v1/contingencia/{chave}",
    "POST /v1/contingencia/{chave}/transmitir",
    "POST /v1/contingencia/{chave}/epec",
    "GET /v1/contingencia/{chave}/representacao",
    "POST /v1/tributario/simples/previa",
    "POST /v1/tributario/simples/apuracao",
    "POST /v1/tributario/calcular",
    "POST /v1/tributario/simular",
    "POST /v1/tributario/regime/calcular",
    "POST /v1/tributario/devolucao/calcular",
    "POST /v1/tributario/venda/calcular",
    "POST /v1/apuracoes",
    "GET /v1/apuracoes",
    "GET /v1/apuracoes/{apuracao_id}",
    "POST /v1/apuracoes/{apuracao_id}/guia",
    "POST /v1/lotes",
    "GET /v1/lotes",
    "GET /v1/lotes/{lote_id}",
    "POST /v1/integracoes/dz23/vendas",
    "POST /v1/integracoes/brizu/atendimentos",
    "POST /v1/representacoes",
    "POST /v1/transportes/cte",
    "POST /v1/transportes/mdfe",
    "POST /v1/transportes/cte/{chave}/cancelar",
    "POST /v1/transportes/cte/{chave}/carta-correcao",
    "POST /v1/transportes/cte/{chave}/desacordo",
    "POST /v1/transportes/cte/{chave}/desacordo/cancelar",
    "POST /v1/transportes/cte/{chave}/registro-multimodal",
    "POST /v1/transportes/cte/{chave}/comprovante-entrega",
    "POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar",
    "POST /v1/transportes/cte/{chave}/insucesso-entrega",
    "POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar",
    "POST /v1/transportes/mdfe/{chave}/cancelar",
    "POST /v1/transportes/mdfe/{chave}/encerrar",
    "POST /v1/transportes/mdfe/{chave}/condutores",
    "POST /v1/transportes/mdfe/{chave}/dfe",
    "POST /v1/transportes/mdfe/{chave}/pagamento-operacao",
    "POST /v1/transportes/mdfe/{chave}/alteracao-pagamento",
    "POST /v1/transportes/mdfe/{chave}/confirmacao-servico",
    "POST /v1/transportes/cte/emitir",
    "POST /v1/transportes/mdfe/emitir",
    "POST /v1/nf3e/emitir",
    "GET /v1/nf3e/{chave}",
    "GET /v1/nf3e/{chave}/xml",
    "GET /v1/nf3e/{chave}/pdf",
    "POST /v1/nf3e/{chave}/consultar",
    "POST /v1/nf3e/{chave}/cancelar",
    "POST /v2/nf3e/documentos",
    "GET /v2/nf3e/documentos/{referencia}",
    "POST /v2/nf3e/documentos/{referencia}/reconsultar",
    "GET /v2/nf3e/documentos/{referencia}/xml",
    "GET /v2/nf3e/documentos/{referencia}/pdf",
    "POST /v2/nf3e/documentos/{referencia}/eventos",
    "GET /v2/nf3e/documentos/{referencia}/eventos",
    "POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    "GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/transportes/cte-simplificado",
    "POST /v1/transportes/cte-simplificado/emitir",
    "POST /v1/transportes/cte-os",
    "POST /v1/transportes/cte-os/emitir",
    "POST /v1/transportes/cte-os/{chave}/cancelar",
    "POST /v1/transportes/cte-os/{chave}/carta-correcao",
    "POST /v1/transportes/cte-os/{chave}/gtv",
    "POST /v1/transportes/cte-os/{chave}/desacordo",
    "POST /v1/transportes/cte-os/{chave}/desacordo/cancelar",
    "GET /v1/transportes/cte-os/{chave}",
    "GET /v1/transportes/cte-os/{chave}/xml",
    "GET /v1/transportes/status",
    "GET /v1/nfcom/status-servico",
    "GET /v1/transportes/consulta",
    "GET /v1/transportes/mdfe/nao-encerrados",
    "POST /v1/transportes/mdfe/distribuicao/consultar",
    "GET /v1/transportes/mdfe/distribuicao/recebidos",
    "GET /v1/transportes/mdfe/distribuicao/controle",
    "POST /v1/bpe",
    "POST /v1/bpe/emitir",
    "GET /v1/bpe/status",
    "GET /v1/bpe/{chave}",
    "POST /v1/bpe/{chave}/consultar",
    "GET /v1/bpe/{chave}/xml",
    "GET /v1/bpe/{chave}/dabpe",
    "POST /v1/bpe/{chave}/eventos",
    "GET /v1/bpe/{chave}/eventos",
    "POST /v2/bpe/documentos",
    "GET /v2/bpe/documentos/{referencia}",
    "POST /v2/bpe/documentos/{referencia}/reconsultar",
    "GET /v2/bpe/documentos/{referencia}/xml",
    "GET /v2/bpe/documentos/{referencia}/pdf",
    "POST /v2/bpe/documentos/{referencia}/eventos",
    "GET /v2/bpe/documentos/{referencia}/eventos",
    "GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/bpe-tm",
    "POST /v1/bpe-tm/emitir",
    "GET /v1/bpe-tm/{chave}",
    "POST /v1/bpe-tm/{chave}/consultar",
    "GET /v1/bpe-tm/{chave}/xml",
    "POST /v1/bpe-tm/{chave}/eventos",
    "GET /v1/bpe-tm/{chave}/eventos",
    "POST /v2/bpe-tm/documentos",
    "GET /v2/bpe-tm/documentos/{referencia}",
    "POST /v2/bpe-tm/documentos/{referencia}/reconsultar",
    "GET /v2/bpe-tm/documentos/{referencia}/xml",
    "POST /v2/bpe-tm/documentos/{referencia}/eventos",
    "GET /v2/bpe-tm/documentos/{referencia}/eventos",
    "GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/bpe-ta",
    "POST /v1/bpe-ta/emitir",
    "GET /v1/bpe-ta/{chave}",
    "POST /v1/bpe-ta/{chave}/consultar",
    "GET /v1/bpe-ta/{chave}/protocolo",
    "GET /v1/bpe-ta/{chave}/xml-assinado",
    "GET /v1/bpe-ta/{chave}/dabpe",
    "POST /v1/bpe-ta/{chave}/eventos",
    "GET /v1/bpe-ta/{chave}/eventos",
    "POST /v2/bpe-ta/documentos",
    "GET /v2/bpe-ta/documentos/{referencia}",
    "POST /v2/bpe-ta/documentos/{referencia}/reconsultar",
    "GET /v2/bpe-ta/documentos/{referencia}/protocolo",
    "GET /v2/bpe-ta/documentos/{referencia}/xml-assinado",
    "GET /v2/bpe-ta/documentos/{referencia}/pdf",
    "POST /v2/bpe-ta/documentos/{referencia}/eventos",
    "GET /v2/bpe-ta/documentos/{referencia}/eventos",
    "GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/nfcom",
    "POST /v1/nfcom/emitir",
    "GET /v1/nfcom/{chave}",
    "POST /v1/nfcom/{chave}/consultar",
    "GET /v1/nfcom/{chave}/xml",
    "GET /v1/nfcom/{chave}/danfecom",
    "POST /v1/nfcom/{chave}/cancelar",
    "POST /v1/nfcom/{chave}/vincular-pagamento",
    "POST /v1/nfcom/{chave}/cancelar-vinculacao",
    "GET /v2/nfcom/status-servico",
    "POST /v2/nfcom/documentos",
    "GET /v2/nfcom/documentos/{referencia}",
    "POST /v2/nfcom/documentos/{referencia}/reconsultar",
    "GET /v2/nfcom/documentos/{referencia}/xml",
    "GET /v2/nfcom/documentos/{referencia}/pdf",
    "POST /v2/nfcom/documentos/{referencia}/eventos",
    "GET /v2/nfcom/documentos/{referencia}/eventos",
    "GET /v2/nfcom/documentos/{referencia}/eventos-fisco",
    "GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/nfag",
    "POST /v1/nfag/emitir",
    "GET /v1/nfag/status-servico",
    "GET /v1/nfag/{chave}",
    "POST /v1/nfag/{chave}/consultar",
    "GET /v1/nfag/{chave}/xml",
    "GET /v1/nfag/{chave}/danfag",
    "POST /v1/nfag/{chave}/cancelar",
    "POST /v1/nfag/{chave}/vincular-pagamento",
    "POST /v1/nfag/{chave}/cancelar-vinculacao",
    "GET /v2/nfag/status-servico",
    "POST /v2/nfag/documentos",
    "GET /v2/nfag/documentos/{referencia}",
    "POST /v2/nfag/documentos/{referencia}/reconsultar",
    "GET /v2/nfag/documentos/{referencia}/xml",
    "GET /v2/nfag/documentos/{referencia}/pdf",
    "POST /v2/nfag/documentos/{referencia}/eventos",
    "GET /v2/nfag/documentos/{referencia}/eventos",
    "GET /v2/nfag/documentos/{referencia}/eventos-fisco",
    "GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/nfgas",
    "POST /v1/nfgas/emitir",
    "GET /v1/nfgas/status-servico",
    "GET /v1/nfgas/{chave}",
    "POST /v1/nfgas/{chave}/consultar",
    "GET /v1/nfgas/{chave}/xml",
    "GET /v1/nfgas/{chave}/danfgas",
    "POST /v1/nfgas/{chave}/cancelar",
    "POST /v1/nfgas/{chave}/vincular-pagamento",
    "POST /v1/nfgas/{chave}/cancelar-vinculacao",
    "GET /v2/nfgas/status-servico",
    "POST /v2/nfgas/documentos",
    "GET /v2/nfgas/documentos/{referencia}",
    "POST /v2/nfgas/documentos/{referencia}/reconsultar",
    "GET /v2/nfgas/documentos/{referencia}/xml",
    "GET /v2/nfgas/documentos/{referencia}/pdf",
    "POST /v2/nfgas/documentos/{referencia}/eventos",
    "GET /v2/nfgas/documentos/{referencia}/eventos",
    "GET /v2/nfgas/documentos/{referencia}/eventos-fisco",
    "GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v1/dce",
    "POST /v1/dce/emitir",
    "GET /v1/dce/status",
    "GET /v1/dce/{chave}",
    "POST /v1/dce/{chave}/consultar",
    "GET /v1/dce/{chave}/xml",
    "GET /v1/dce/{chave}/dace",
    "POST /v1/dce/{chave}/cancelar",
    "POST /v2/dce/documentos",
    "GET /v2/dce/documentos/{referencia}",
    "POST /v2/dce/documentos/{referencia}/reconsultar",
    "GET /v2/dce/documentos/{referencia}/xml",
    "GET /v2/dce/documentos/{referencia}/pdf",
    "POST /v2/dce/documentos/{referencia}/eventos",
    "GET /v2/dce/documentos/{referencia}/eventos",
    "POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    "GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "GET /v2/capacidades",
    "POST /v2/{modelo}/documentos",
    "GET /v2/{modelo}/documentos/{referencia}",
    "POST /v2/{modelo}/documentos/{referencia}/reconsultar",
    "GET /v2/{modelo}/documentos/{referencia}/xml",
    "GET /v2/{modelo}/documentos/{referencia}/pdf",
    "POST /v2/{modelo}/documentos/{referencia}/eventos",
    "GET /v2/{modelo}/documentos/{referencia}/eventos",
    "POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    "POST /v2/{modelo}/inutilizacoes",
    "GET /v2/{modelo}/series/{serie}",
    "GET /v2/nfse-nacional/series/{serie}",
    "GET /v2/nfse-municipal/series/{serie}",
    "POST /v2/nfse-municipal/documentos/{referencia}/substituicao",
    # Importação em lote da NFS-e: emite como a unitária; o vinculado só enxerga a que o vínculo dele pediu
    # (`tests/test_importacao_emissao.py`).
    "POST /v2/{modelo}/importacoes",
    "GET /v2/{modelo}/importacoes/{importacao_id}",
    "GET /v2/{modelo}/importacoes/{importacao_id}/linhas",
    "POST /v2/{modelo}/importacoes/{importacao_id}/confirmar",
    "POST /v2/{modelo}/importacoes/{importacao_id}/cancelar",
    "GET /v2/{modelo}/importacoes/{importacao_id}/recusadas",
    "POST /v2/nfse-municipal/lotes",
    "GET /v2/nfse-municipal/lotes/{referencia}",
    "POST /v2/nfse-municipal/lotes/{referencia}/reconsultar",
    "GET /v2/{modelo}/status-servico",
    "GET /v2/{modelo}/contingencia",
    "POST /v2/recebidos/sincronizar",
    "GET /v2/recebidos",
    "GET /v2/pendentes",
    "GET /v2/mdfe/nao-encerrados",
    "GET /v2/recebidos/controle",
    "GET /v2/recebidos/{chave}",
    "GET /v2/recebidos/{chave}/xml",
    "GET /v2/recebidos/{chave}/pdf",
    "POST /v2/recebidos/{chave}/manifestacao",
    "POST /v2/recebidos/{chave}/eventos",
    "GET /v2/recebidos/{chave}/eventos",
    "POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar",
    "GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml",
    "POST /v2/nfse-nacional/documentos/{referencia}/substituicao",
    "POST /v2/vendas",
    "GET /v2/vendas/{referencia}",
    "POST /v2/vendas/{referencia}/pagamento-confirmado",
    "GET /v2/preflight",
]

#: Chave, cofre (A1, CSC, credencial municipal, OAuth de frete e a situação dela), webhook, configuração fiscal,
#: alíquotas informadas, exportação (traz metadado de certificado e XML de tudo), vínculos e as visões de RBAC.
#: `GET /v1/me` entra aqui porque devolve o webhook e o prefixo da chave do dono.
_ADMINISTRACAO = [
    "GET /v1/me",
    "POST /v1/me/rotacionar-chave",
    "PUT /v1/me/config-fiscal",
    "GET /v1/me/config-fiscal",
    "GET /v1/me/exportacao",
    "POST /v1/me/vinculos",
    "GET /v1/me/vinculos",
    "DELETE /v1/me/vinculos/{vinculo_id}",
    "POST /v1/me/certificados",
    "GET /v1/me/certificados",
    "GET /v1/me/certificados/saude",
    "POST /v1/me/certificados/{certificado_id}/ativar",
    "DELETE /v1/me/certificados/{certificado_id}",
    "GET /v1/me/certificados/{certificado_id}/usos",
    "PUT /v1/me/aliquotas-ibscbs/{ano}",
    "GET /v1/me/aliquotas-ibscbs/{ano}",
    "DELETE /v1/me/aliquotas-ibscbs/{ano}",
    "POST /v1/me/webhook",
    "GET /v1/me/webhook",
    "POST /v1/me/webhook/confirmar-rotacao",
    "GET /v1/me/webhook/entregas",
    "GET /v1/credenciais-municipais",
    "POST /v1/credenciais-municipais",
    "DELETE /v1/credenciais-municipais/{codigo_ibge}",
    "GET /v1/fretes/oauth/iniciar",
    "GET /v1/fretes/status",
    "DELETE /v1/fretes/credencial",
    "GET /v1/admin/permissoes",
    "GET /v1/admin/tenants-alvo",
    "POST /v2/webhooks/entregas/{entrega_id}/reprocessar",
    "PUT /v2/nfce/credenciais/csc",
    # NSU inicial da distribuição: configuração do tenant, que faz pular documentos.
    "POST /v2/recebidos/configurar",
    "GET /v2/nfce/credenciais/csc",
    "PUT /v2/transportador/credenciais",
    "GET /v2/transportador/credenciais",
    "PUT /v1/me/responsavel-tecnico",
    "GET /v1/me/responsavel-tecnico",
    "PUT /v1/me/responsavel-tecnico/csrt",
    "DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}",
    "PUT /v1/me/produtores-rurais/{serie}",
    "GET /v1/me/produtores-rurais",
    "DELETE /v1/me/produtores-rurais/{serie}",
    "PUT /v1/me/logos/{documento}",
    "GET /v1/me/logos/{documento}",
    "DELETE /v1/me/logos/{documento}",
    # Contagem de documentos: o vinculado com leitura usa `/v1/consumidor/uso/documentos`.
    "GET /v1/me/uso/documentos",
    "PUT /v1/me/regras-documento",
    "GET /v1/me/regras-documento",
    # Integra Contador (ADR 0042): credencial do contrato com o Serpro e atos perante a Receita em nome do
    # contratante — do dono do tenant, nunca de um vinculado.
    "PUT /v1/me/integra-contador/credencial",
    "GET /v1/me/integra-contador/credencial",
    "DELETE /v1/me/integra-contador/credencial",
    "GET /v1/integra-contador/pgdasd/declaracoes",
    "GET /v1/integra-contador/pgdasd/declaracoes/ultima",
    "GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}",
    "GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato",
    "POST /v1/integra-contador/pgdasd/declaracoes/calculo",
    "POST /v1/integra-contador/pgdasd/declaracoes",
    "POST /v1/integra-contador/pgdasd/das",
    "GET /v1/integra-contador/operacoes/{operacao_id}",
    "POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar",
    # Teto e orçamento (D37), termo do procurador e os serviços pelas rotas genéricas: mesmos atos do dono.
    "PUT /v1/me/integra-contador/limites",
    "GET /v1/me/integra-contador/limites",
    "GET /v1/integra-contador/consumo",
    "POST /v1/integra-contador/procuradores/termo",
    "POST /v1/integra-contador/consultas",
    "POST /v1/integra-contador/transmissoes",
    "POST /v1/integra-contador/emissoes",
]

#: Motores próprios do v2: rotas literais com a mesma forma das genéricas `/v2/{modelo}/documentos`, e a mesma decisão.
_OPERACOES_V2_PROPRIAS = [
    rota.replace("{modelo}", modelo)
    for modelo in ("nfse-nacional", "nfse-municipal", "cte", "cteos", "cte-simplificado", "mdfe")
    for rota in _OPERACOES
    if " /v2/{modelo}/documentos" in rota
]

#: Papel de treino (`app/api/v2/previa.py`): o impresso do pedido, operação como a emissão dele.
_PREVIAS = [
    f"POST /v2/{modelo}/previa"
    for modelo in ("{modelo}", "nfse-nacional", "cte", "cteos", "cte-simplificado", "mdfe")
]

CLASSIFICACAO_DO_VINCULADO: dict[str, str] = {
    **dict.fromkeys(_CATALOGOS, OPERACAO),
    **dict.fromkeys(_OPERACOES, OPERACAO),
    **dict.fromkeys(_OPERACOES_V2_PROPRIAS, OPERACAO),
    **dict.fromkeys(_PREVIAS, OPERACAO),
    # Regularização da contingência (`app/api/v2/contingencia.py`): só a rota genérica, sem par nos motores próprios.
    "POST /v2/{modelo}/documentos/{referencia}/regularizar": OPERACAO,
    **dict.fromkeys(_ADMINISTRACAO, ADMINISTRACAO),
}


def _rotas_com_chave_de_tenant() -> set[str]:
    """Rotas do app vivo que autenticam por chave de tenant (`tenant_atual`, direto ou via `sujeito_atual`).

    As duas dependências declaram o header `X-API-Key`; a credencial de consumidor também o declara, mas só nas
    rotas `/v1/consumidor`, que recusam chave de tenant (`test_consumidores_isolamento.py::TestInventario`).
    """
    from app.main import criar_app

    rotas: set[str] = set()
    for caminho, operacoes in criar_app().openapi()["paths"].items():
        if caminho.startswith("/v1/consumidor"):
            continue
        for metodo, operacao in operacoes.items():
            if any(
                p["in"] == "header" and p["name"] == "X-API-Key"
                for p in operacao.get("parameters") or []
            ):
                rotas.add(f"{metodo.upper()} {caminho}")
    return rotas


def _so_do_dono(rota: str) -> bool:
    from app.api.deps import ROTAS_SO_DO_DONO

    caminho = rota.split(" ", 1)[1]
    return any(padrao.match(caminho) for padrao in ROTAS_SO_DO_DONO)


class TestInventarioDoVinculado:
    def test_toda_rota_com_chave_de_tenant_tem_decisao_para_o_vinculado(self) -> None:
        sem_decisao = sorted(_rotas_com_chave_de_tenant() - set(CLASSIFICACAO_DO_VINCULADO))
        assert not sem_decisao, (
            "rota com chave de tenant sem decisão para a credencial de vínculo: "
            + ", ".join(sem_decisao)
            + ". Classifique em tests/test_consumidores_vinculo.py::CLASSIFICACAO_DO_VINCULADO como "
            "OPERACAO (documento, evento, cálculo, catálogo) ou ADMINISTRACAO (chave, cofre, webhook, "
            "configuração, segredo); se for administração, inclua o caminho em app/api/deps.py::ROTAS_SO_DO_DONO."
        )

    def test_nenhuma_classificacao_aponta_para_rota_que_nao_existe(self) -> None:
        orfas = sorted(set(CLASSIFICACAO_DO_VINCULADO) - _rotas_com_chave_de_tenant())
        assert not orfas, "classificação sem rota (removida ou renomeada?): " + ", ".join(orfas)

    def test_administracao_casa_com_a_lista_de_bloqueio_e_operacao_nao(self) -> None:
        abertas = sorted(
            r
            for r, d in CLASSIFICACAO_DO_VINCULADO.items()
            if d == ADMINISTRACAO and not _so_do_dono(r)
        )
        fechadas = sorted(
            r for r, d in CLASSIFICACAO_DO_VINCULADO.items() if d == OPERACAO and _so_do_dono(r)
        )
        assert not abertas, "administração do tenant aberta à credencial de vínculo: " + ", ".join(
            abertas
        )
        assert not fechadas, "operação bloqueada para a credencial de vínculo: " + ", ".join(
            fechadas
        )

    def test_grupos_sao_disjuntos(self) -> None:
        assert not (set(_CATALOGOS) & set(_OPERACOES))
        assert not ((set(_CATALOGOS) | set(_OPERACOES)) & set(_ADMINISTRACAO))
