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
from app.core.config import get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.consumidor import UsoConsumidor, VinculoConsumidor
from app.db.models.enums import StatusTenant
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant, TenantCertificate, TenantFiscalConfig
from sqlalchemy import func, select, update

from tests.consumidor_comum import (
    CORPO_NFSE,
    criar_consumidor,
    criar_hierarquia,
    criar_tenant,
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

    async def test_vinculado_ve_o_tenant_com_a_propria_credencial(self, cliente, cenario) -> None:
        tenant = cenario["tenant"]
        vinculo = await vincular(cliente, tenant, cenario["vinculado"], ["leitura"])
        dono = (await cliente.get("/v1/me", headers=tenant["cab"])).json()
        visto = (await cliente.get("/v1/me", headers=vinculo["cab"])).json()
        assert visto["id"] == dono["id"]
        assert visto["api_key_prefix"] == vinculo["cab"]["X-API-Key"][:11]
        assert visto["api_key_prefix"] != dono["api_key_prefix"]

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
        assert (await cliente.get("/v1/me", headers=vinculo["cab"])).status_code == 403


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
        assert (await cliente.get("/v1/me", headers=vinculo["cab"])).status_code == 401
        cab_nova = {"X-API-Key": reemitida.json()["api_key"]}
        assert (await cliente.get("/v1/me", headers=cab_nova)).status_code == 200

        revogado = await cliente.delete(f"/v1/me/vinculos/{vinculo['id']}", headers=tenant["cab"])
        assert revogado.status_code == 200 and revogado.json()["revogado_em"] is not None
        assert (await cliente.get("/v1/me", headers=cab_nova)).status_code == 401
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
        assert desconhecido.status_code == 404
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
        assert (await cliente.get("/v1/me", headers=vinculo["cab"])).status_code == 200


class TestTrilhaFiscal:
    async def test_emissao_de_nfe_fica_atribuida_ao_consumidor_que_agiu(
        self, cliente, app_teste, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        """A trilha de uma rota fiscal que já existia (`nfe.emitir`) ganha o consumidor sem mudar de assinatura.

        O tenant de `tenant_pronto` é do `POST /v1/tenants`, portanto do consumidor padrão. Dono e vinculado emitem
        NF-e: mesma numeração (`numeracao_nfe`), cada evento com o consumidor e o prefixo de quem agiu.
        """
        from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
        from app.db.models.numeracao import NumeracaoNFe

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
                    select(NumeracaoNFe.proximo_numero).where(
                        NumeracaoNFe.tenant_id == uuid.UUID(tenant["id"])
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
