"""Encerrar todas as credenciais do consumidor e emitir a nova, num ato só: efeito, repetição, queda no meio e corridas."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.consumidores import encerramento, service
from app.consumidores import origem as origens
from app.consumidores.schemas import SubstituirCredenciaisIn
from app.core import auditoria
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    Empresa,
    EncerramentoDeCredenciais,
    Estabelecimento,
)
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select, update

from tests.consumidor_comum import CAB_ADMIN, criar_consumidor, criar_tenant, vincular
from tests.servico_comum import (
    Servico,
    ate_esperar_por,
    consumidor_do,
    emitir,
    eventos,
    fixture_contagem,  # noqa: F401
    fixture_servico,  # noqa: F401
    novo_servico,
)

TODOS = ["leitura", "tenants", "vinculos", "credenciais", "chaves"]
NOVA = {"nome": "painel", "escopos": ["leitura", "tenants"]}


async def _substituir(
    cliente, cab: dict, consumidor: dict, chave: str = "troca-0001", **corpo: Any
):
    return await cliente.post(
        f"/v1/admin/consumidores/{consumidor['id']}/credenciais/substituir",
        json={**NOVA, **corpo},
        headers={**cab, "Idempotency-Key": chave},
    )


async def _vale(cliente, cab: dict) -> bool:
    codigo = (await cliente.get("/v1/consumidor", headers=cab)).status_code
    assert codigo in (200, 401)
    return codigo == 200


def _cab(resposta) -> dict[str, str]:
    return {"X-API-Key": resposta.json()["credencial"]["chave"]}


async def _adicional(cliente, cab: dict, tenant: dict, nome: str = "ia") -> dict[str, Any]:
    rota = "consumidor" if "X-API-Key" in cab else "admin"
    resposta = await cliente.post(
        f"/v1/{rota}/tenants/{tenant['id']}/chaves",
        json={"nome": nome, "escopos": ["leitura"], "dias_validade": None},
        headers=cab,
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _empresa_vale(cliente, chave: str) -> bool:
    """Adicional e vínculo autenticam e recebem 403, porque não administram a empresa."""
    codigo = (await cliente.get("/v1/me", headers={"X-API-Key": chave})).status_code
    assert codigo in (200, 401, 403)
    return codigo != 401


async def _contar(modelo: Any) -> int:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(modelo)) or 0


@pytest.fixture
async def conta(cliente, servico: Servico) -> dict[str, Any]:
    """Consumidor do serviço com credencial que pode tudo, a que vazou."""
    dono = await consumidor_do(cliente, servico, TODOS)
    return {"dono": dono, "tenant": await criar_tenant(cliente, dono)}


class TestTroca:
    async def test_caem_todas_sai_a_nova_e_a_trilha_diz_quem_fez(
        self, cliente, conta, servico
    ) -> None:
        dono = conta["dono"]
        outra = await emitir(cliente, servico, dono, ["leitura"])
        vizinho = await consumidor_do(cliente, servico)
        resposta = await _substituir(cliente, servico.cab, dono, dias_validade=30)
        assert resposta.status_code == 201, resposta.text
        assert resposta.headers["Cache-Control"] == "no-store"
        corpo = resposta.json()
        assert corpo["ja_existia"] is False and corpo["consumidor_id"] == dono["id"]
        assert set(corpo["credenciais_encerradas"]) == {dono["credencial_id"], outra["id"]}
        assert corpo["credenciais_poupadas"] == []
        assert (
            corpo["credencial"]["escopos"] == NOVA["escopos"] and corpo["credencial"]["expira_em"]
        )
        assert not await _vale(cliente, dono["cab"]) and not await _vale(cliente, outra["cab"])
        assert await _vale(cliente, _cab(resposta)) and await _vale(cliente, vizinho["cab"])
        [evento] = await eventos("consumidor.credenciais.substituir")
        assert (evento.ator, str(evento.consumidor_id)) == (servico.prefixo, dono["id"])
        assert set(evento.detalhe["credenciais_encerradas"].split(",")) == {
            dono["credencial_id"],
            outra["id"],
        }
        assert evento.detalhe["credencial_emitida"] == corpo["credencial"]["id"]

    async def test_poupa_so_a_de_integracao_que_veio_de_cima(self, cliente, conta, servico) -> None:
        dono = conta["dono"]
        do_servico = await emitir(cliente, servico, dono, ["leitura", "tenants"])
        da_plataforma = await emitir(cliente, CAB_ADMIN, dono, ["webhooks"])
        que_emite = await emitir(cliente, servico, dono, ["credenciais"])
        da_vazada = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "intrusa", "escopos": ["leitura"]},
            headers=dono["cab"],
        )
        antiga = await emitir(cliente, servico, dono, ["leitura"])
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(CredencialConsumidor)
                .where(CredencialConsumidor.id == uuid.UUID(antiga["id"]))
                .values(origem=None)
            )
            await sessao.commit()
        resposta = await _substituir(cliente, servico.cab, dono, poupar_integracao=True)
        corpo = resposta.json()
        assert set(corpo["credenciais_poupadas"]) == {do_servico["id"], da_plataforma["id"]}
        assert set(corpo["credenciais_encerradas"]) == {
            dono["credencial_id"],
            que_emite["id"],
            da_vazada.json()["id"],
            antiga["id"],
        }
        assert await _vale(cliente, do_servico["cab"])
        assert not await _vale(cliente, {"X-API-Key": da_vazada.json()["chave"]})

    async def test_lista_as_chaves_que_ela_deixou_sem_cortar(self, cliente, conta, servico) -> None:
        dono, tenant = conta["dono"], conta["tenant"]
        poupada = await emitir(cliente, servico, dono, ["tenants", "chaves"])
        pela_poupada = await _adicional(cliente, poupada["cab"], tenant, "da poupada")
        da_plataforma = await _adicional(cliente, CAB_ADMIN, tenant, "da plataforma")
        da_vazada = await _adicional(cliente, dono["cab"], tenant)
        antiga = await _adicional(cliente, dono["cab"], tenant, "de antes")
        cortada_antes = await _adicional(cliente, dono["cab"], tenant, "já cortada")
        await cliente.delete(
            f"/v1/consumidor/tenants/{tenant['id']}/chaves/{cortada_antes['id']}",
            headers=dono["cab"],
        )
        dono_alheio = await criar_consumidor(cliente)
        alheia = await criar_tenant(cliente, dono_alheio)
        vinculo = await vincular(cliente, alheia, dono, ["leitura"])
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(ChaveDeTenant)
                .where(ChaveDeTenant.id == uuid.UUID(antiga["id"]))
                .values(origem=None)
            )
            await sessao.commit()
        trocada = await cliente.post(
            f"/v1/consumidor/tenants/{tenant['id']}/rotacionar-chave",
            json={"sobreposicao_segundos": 600},
            headers=dono["cab"],
        )
        resposta = await _substituir(cliente, servico.cab, dono, poupar_integracao=True)
        achadas = {(c["tipo"], c["prefixo"]): c for c in resposta.json()["chaves"]}
        assert {(c["tipo"], c["origem"], c["revogada"]) for c in achadas.values()} == {
            ("principal", "credencial_encerrada", False),
            ("anterior", "credencial_encerrada", False),
            ("adicional", "credencial_encerrada", False),
            ("adicional", "desconhecida", False),
            ("vinculo", "credencial_encerrada", False),
        }
        assert len(achadas) == 5
        prefixos = {prefixo for _, prefixo in achadas}
        assert {pela_poupada["prefixo"], da_plataforma["prefixo"]}.isdisjoint(prefixos)
        assert ("principal", trocada.json()["api_key_prefix"]) in achadas
        assert achadas["principal", trocada.json()["api_key_prefix"]]["chave_id"] is None
        [do_vinculo] = [c for c in achadas.values() if c["tipo"] == "vinculo"]
        assert (do_vinculo["chave_id"], do_vinculo["tenant_id"]) == (vinculo["id"], alheia["id"])
        for chave in (trocada.json(), da_vazada, antiga, pela_poupada):
            assert await _empresa_vale(cliente, chave["api_key"])
        assert await _empresa_vale(cliente, vinculo["cab"]["X-API-Key"])

    async def test_corta_as_criadas_menos_a_principal_e_a_desconhecida(
        self, cliente, conta, servico
    ) -> None:
        dono, tenant = conta["dono"], conta["tenant"]
        da_vazada = await _adicional(cliente, dono["cab"], tenant)
        antiga = await _adicional(cliente, dono["cab"], tenant, "de antes")
        alheia = await criar_tenant(cliente, await criar_consumidor(cliente))
        vinculo = await vincular(cliente, alheia, dono, ["leitura"])
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(ChaveDeTenant)
                .where(ChaveDeTenant.id == uuid.UUID(antiga["id"]))
                .values(origem=None)
            )
            await sessao.commit()
        resposta = await _substituir(
            cliente, servico.cab, dono, revogar_chaves_criadas=True, escopos=["vinculos", "leitura"]
        )
        situacao = {c["chave_id"]: c["revogada"] for c in resposta.json()["chaves"]}
        assert situacao == {
            None: False,
            da_vazada["id"]: True,
            antiga["id"]: False,
            vinculo["id"]: True,
        }
        assert not await _empresa_vale(cliente, da_vazada["api_key"])
        assert not await _empresa_vale(cliente, vinculo["cab"]["X-API-Key"])
        assert await _empresa_vale(cliente, antiga["api_key"])
        assert await _empresa_vale(cliente, tenant["cab"]["X-API-Key"])
        # A autorização da empresa ficou: a credencial nova emite outra chave do vínculo.
        de_novo = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=_cab(resposta)
        )
        assert de_novo.status_code == 200
        [da_chave] = await eventos("tenant.chave.revogar")
        [do_vinculo] = await eventos("vinculo.credencial.revogar")
        assert (str(da_chave.tenant_id), da_chave.ator) == (tenant["id"], servico.prefixo)
        assert (str(do_vinculo.tenant_id), do_vinculo.ator) == (alheia["id"], servico.prefixo)

    async def test_pela_plataforma_e_com_o_consumidor_suspenso(self, cliente, conta) -> None:
        dono = conta["dono"]
        rota = f"/v1/admin/consumidores/{dono['id']}"
        await cliente.patch(rota, json={"status": "suspenso"}, headers=CAB_ADMIN)
        # A plataforma dá o escopo que o serviço não dá.
        resposta = await _substituir(cliente, CAB_ADMIN, dono, escopos=["leitura", "webhooks"])
        assert resposta.status_code == 201
        assert not await _vale(cliente, _cab(resposta))
        await cliente.patch(rota, json={"status": "ativo"}, headers=CAB_ADMIN)
        assert await _vale(cliente, _cab(resposta)) and not await _vale(cliente, dono["cab"])

    async def test_recusas_nao_mudam_nada(self, cliente, conta, servico) -> None:
        dono = conta["dono"]
        escopo = await _substituir(cliente, servico.cab, dono, escopos=["webhooks"])
        assert escopo.status_code == 403 and escopo.json()["escopos_a_mais"] == ["webhooks"]
        sem_chave = await cliente.post(
            f"/v1/admin/consumidores/{dono['id']}/credenciais/substituir",
            json=NOVA,
            headers=servico.cab,
        )
        assert sem_chave.status_code == 422
        assert (await _substituir(cliente, servico.cab, dono, "curta")).status_code == 422
        vizinho = await novo_servico("vizinho")
        assert (await _substituir(cliente, vizinho.cab, dono)).status_code == 404
        assert await _vale(cliente, dono["cab"])
        assert await _contar(EncerramentoDeCredenciais) == 0


class TestRepeticao:
    async def test_resposta_perdida_traz_outra_e_a_perdida_morre(
        self, cliente, conta, servico
    ) -> None:
        primeira = await _substituir(cliente, servico.cab, conta["dono"])
        segunda = await _substituir(cliente, servico.cab, conta["dono"])
        assert segunda.status_code == 200 and segunda.json()["ja_existia"] is True
        assert segunda.json()["credencial"]["id"] != primeira.json()["credencial"]["id"]
        for campo in ("credenciais_encerradas", "credenciais_poupadas", "chaves"):
            assert segunda.json()[campo] == primeira.json()[campo]
        assert not await _vale(cliente, _cab(primeira)) and await _vale(cliente, _cab(segunda))
        assert len(await eventos("consumidor.credenciais.substituir")) == 1
        assert len(await eventos("consumidor.credencial.repor")) == 1
        outro_corpo = await _substituir(cliente, servico.cab, conta["dono"], nome="outro")
        assert outro_corpo.status_code == 409
        assert outro_corpo.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    @pytest.mark.parametrize("como", ["usada", "recusada", "encerrada", "vencida"])
    async def test_a_que_alguem_ja_tem_nao_se_repoe(self, cliente, conta, como, servico) -> None:
        primeira = await _substituir(cliente, servico.cab, conta["dono"])
        id_ = primeira.json()["credencial"]["id"]
        if como == "usada":
            assert await _vale(cliente, _cab(primeira))
        elif como == "recusada":
            recusada = await cliente.get("/v1/consumidor/credenciais", headers=_cab(primeira))
            assert recusada.status_code == 403
        else:
            async with obter_sessionmaker()() as sessao:
                coluna = "revogada_em" if como == "encerrada" else "expira_em"
                await sessao.execute(
                    update(CredencialConsumidor)
                    .where(CredencialConsumidor.id == uuid.UUID(id_))
                    .values({coluna: func.now()})
                )
                await sessao.commit()
        repetida = await _substituir(cliente, servico.cab, conta["dono"])
        assert repetida.status_code == 409, repetida.text
        assert repetida.json()["codigo"] == "CREDENCIAL_JA_EM_USO"
        assert repetida.json()["credencial_id"] == id_
        assert repetida.json()["credenciais_encerradas"] == [conta["dono"]["credencial_id"]]
        assert await _vale(cliente, _cab(primeira)) is (como in ("usada", "recusada"))
        # Com outra chave de idempotência, é outra troca, e a anterior cai.
        nova = await _substituir(cliente, servico.cab, conta["dono"], "troca-0002")
        assert nova.status_code == 201 and not await _vale(cliente, _cab(primeira))

    async def test_queda_no_meio_nao_muda_nada_e_repetir_completa(
        self, cliente, conta, servico, monkeypatch
    ) -> None:
        da_vazada = await _adicional(cliente, conta["dono"]["cab"], conta["tenant"])
        registrar = auditoria.registrar

        async def cai(sessao, **campos: Any):
            if campos["acao"] == "consumidor.credenciais.substituir":
                raise RuntimeError("caiu")
            return await registrar(sessao, **campos)

        monkeypatch.setattr(auditoria, "registrar", cai)
        with pytest.raises(RuntimeError, match="caiu"):
            await _substituir(cliente, servico.cab, conta["dono"], revogar_chaves_criadas=True)
        assert await _vale(cliente, conta["dono"]["cab"])
        assert await _empresa_vale(cliente, da_vazada["api_key"])
        assert await _contar(EncerramentoDeCredenciais) == 0
        monkeypatch.setattr(auditoria, "registrar", registrar)
        feita = await _substituir(cliente, servico.cab, conta["dono"], revogar_chaves_criadas=True)
        assert feita.status_code == 201
        assert not await _empresa_vale(cliente, da_vazada["api_key"])


# ------------------------------------------------------------------------------------------------- corridas
def _pedido(**corpo: Any) -> SubstituirCredenciaisIn:
    return SubstituirCredenciaisIn(**{**NOVA, **corpo})


async def _encerrar_em(sessao, conta: dict, servico: Servico, **corpo: Any) -> encerramento.Troca:
    """A troca feita em `sessao`, ainda por confirmar."""
    id_ = uuid.UUID(conta["dono"]["id"])
    await service.travar_consumidor(sessao, id_)
    return await encerramento.substituir(
        sessao,
        id_,
        _pedido(**corpo),
        chave="troca-0001",
        ator=servico.prefixo,
        origem=origens.do_servico(servico.chave_id),
    )


class TestCorridas:
    @pytest.mark.parametrize(
        ("caminho", "corpo"),
        [
            ("credenciais", {"nome": "intrusa", "escopos": ["leitura"]}),
            ("tenants", {"slug": "intrusa", "nome": "Empresa"}),
            ("tenants/{t}/chaves", {"nome": "ia", "escopos": ["leitura"], "dias_validade": None}),
            ("tenants/{t}/rotacionar-chave", {}),
            ("tenants/{t}/empresas", {"cnpj_raiz": "11222333", "nome": "Empresa"}),
            (
                "tenants/{t}/empresas/{e}/estabelecimentos",
                {"cnpj": "55667788000186", "nome": "Matriz", "uf": "GO"},
            ),
            ("vinculos/{v}/credencial", None),
        ],
    )
    async def test_a_vazada_criando_durante_o_encerramento_e_recusada_sem_gravar(
        self, cliente, conta, servico, caminho, corpo
    ) -> None:
        dono = conta["dono"]
        empresa = await cliente.post(
            f"/v1/consumidor/tenants/{conta['tenant']['id']}/empresas",
            json={"cnpj_raiz": "55667788", "nome": "Empresa"},
            headers=dono["cab"],
        )
        vinculo = await vincular(
            cliente,
            await criar_tenant(cliente, await criar_consumidor(cliente)),
            dono,
            ["leitura"],
        )
        caminho = caminho.format(t=conta["tenant"]["id"], e=empresa.json()["id"], v=vinculo["id"])
        modelos = (CredencialConsumidor, Tenant, ChaveDeTenant, Empresa, Estabelecimento)
        antes = [await _contar(m) for m in modelos]
        async with obter_sessionmaker()() as sessao:
            await _encerrar_em(sessao, conta, servico)
            criar = asyncio.create_task(
                cliente.post(f"/v1/consumidor/{caminho}", json=corpo, headers=dono["cab"])
            )
            await ate_esperar_por(sessao, criar)
            await sessao.commit()
        resposta = await criar
        assert resposta.status_code == 401, resposta.text
        # Só a credencial nova, do encerramento.
        assert [await _contar(m) for m in modelos] == [antes[0] + 1, *antes[1:]]
        assert await _empresa_vale(cliente, conta["tenant"]["cab"]["X-API-Key"])
        assert await _empresa_vale(cliente, vinculo["cab"]["X-API-Key"])

    async def test_o_que_a_vazada_gravou_antes_esta_na_resposta(
        self, cliente, conta, servico
    ) -> None:
        dono = conta["dono"]
        async with obter_sessionmaker()() as sessao:
            acesso = await service.autenticar(sessao, dono["chave"], travar=True)
            intrusa, _ = await service.emitir_credencial(
                sessao,
                acesso.consumidor.id,
                nome="intrusa",
                escopos=["leitura"],
                dias_validade=None,
                origem=origens.da_credencial(acesso.credencial.id),
            )
            encerrar = asyncio.create_task(
                _substituir(cliente, servico.cab, dono, poupar_integracao=True)
            )
            await ate_esperar_por(sessao, encerrar)
            await sessao.commit()
        resposta = await encerrar
        assert str(intrusa.id) in resposta.json()["credenciais_encerradas"]

    async def test_a_emissao_pela_plataforma_em_curso_tambem_entra(
        self, cliente, conta, servico
    ) -> None:
        async with obter_sessionmaker()() as sessao:
            await _encerrar_em(sessao, conta, servico)
            emissao = asyncio.create_task(emitir(cliente, CAB_ADMIN, conta["dono"], ["leitura"]))
            await ate_esperar_por(sessao, emissao)
            await sessao.commit()
        assert await _vale(cliente, (await emissao)["cab"]), "pedida depois do encerramento"

    async def test_primeiro_uso_durante_a_repeticao_e_recusado(
        self, cliente, conta, servico
    ) -> None:
        primeira = await _substituir(cliente, servico.cab, conta["dono"])
        async with obter_sessionmaker()() as sessao:
            assert (await _encerrar_em(sessao, conta, servico)).ja_existia
            uso = asyncio.create_task(cliente.get("/v1/consumidor", headers=_cab(primeira)))
            await ate_esperar_por(sessao, uso)
            await sessao.commit()
        assert (await uso).status_code == 401

    async def test_primeiros_usos_simultaneos_passam_os_dois(self, cliente, conta, servico) -> None:
        nova = await _substituir(cliente, servico.cab, conta["dono"])
        id_ = uuid.UUID(nova.json()["credencial"]["id"])
        async with obter_sessionmaker()() as sessao:
            credencial = await sessao.get_one(CredencialConsumidor, id_)
            assert await service.marcar_primeiro_uso(sessao, credencial)
            uso = asyncio.create_task(cliente.get("/v1/consumidor", headers=_cab(nova)))
            await ate_esperar_por(sessao, uso)
            await sessao.commit()
        assert (await uso).status_code == 200

    async def test_duas_trocas_simultaneas_deixam_uma_credencial(
        self, cliente, conta, servico
    ) -> None:
        iguais = await asyncio.gather(
            *(_substituir(cliente, servico.cab, conta["dono"]) for _ in range(3))
        )
        assert sorted(r.status_code for r in iguais) == [200, 200, 201]
        diferentes = await asyncio.gather(
            *(_substituir(cliente, servico.cab, conta["dono"], f"troca-1{n:03}") for n in range(3))
        )
        assert [r.status_code for r in diferentes] == [201] * 3
        async with obter_sessionmaker()() as sessao:
            vivas = await sessao.scalar(
                select(func.count())
                .select_from(CredencialConsumidor)
                .where(
                    CredencialConsumidor.consumidor_id == uuid.UUID(conta["dono"]["id"]),
                    CredencialConsumidor.revogada_em.is_(None),
                )
            )
        assert vivas == 1

    async def test_corte_das_chaves_e_revogacao_do_acesso_nao_se_travam(
        self, cliente, conta, servico
    ) -> None:
        dono, tenant = conta["dono"], conta["tenant"]
        for n in range(4):
            await _adicional(cliente, dono["cab"], tenant, f"ia {n}")
        respostas = await asyncio.gather(
            _substituir(cliente, servico.cab, dono, revogar_chaves_criadas=True),
            cliente.post(f"/v1/admin/tenants/{tenant['id']}/revogar-chave", headers=CAB_ADMIN),
            cliente.post(f"/v1/admin/tenants/{tenant['id']}/revogar-chave", headers=servico.cab),
            _substituir(cliente, CAB_ADMIN, dono, "troca-0002", revogar_chaves_criadas=True),
        )
        assert [r.status_code for r in respostas] == [201, 200, 200, 201]
        async with obter_sessionmaker()() as sessao:
            vivas = await sessao.scalar(
                select(func.count())
                .select_from(ChaveDeTenant)
                .where(ChaveDeTenant.revogada_em.is_(None))
            )
        assert vivas == 0

    async def test_outro_consumidor_nao_espera(self, cliente, conta, servico) -> None:
        vizinho = await consumidor_do(cliente, servico)
        async with obter_sessionmaker()() as sessao:
            await service.travar_consumidor(sessao, uuid.UUID(conta["dono"]["id"]))
            resposta = await asyncio.wait_for(_substituir(cliente, servico.cab, vizinho), 30)
            assert resposta.status_code == 201
            assert await sessao.get(Consumidor, uuid.UUID(vizinho["id"]))
