"""Quem agiu fica na trilha: a pessoa identificada, a chave usada ou, sem nada disso, um nome fixo declarado aqui.

- toda ação de plataforma, pelo inventário das rotas: rota nova sem caso, ou que grave ator fixo, reprova;
- nenhum ator fixo no código fora dos processos do próprio motor;
- as rotas que aceitam pessoa ou chave gravam a que veio;
- o valor antigo (`admin`) continua legível e a cadeia continua íntegra.
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from app.core import auditoria
from app.core.config import Settings, get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.tenant import Tenant
from app.rbac.deps import sujeito_atual
from app.servicos import service as servicos
from app.worker import dlq as dlq_service
from sqlalchemy import select

from tests import test_nfe_eventos_endpoints_rotas as eventos_nfe
from tests import test_nfe_manifestacao_rota as manifestacao
from tests.consumidor_comum import CAB_ADMIN, CHAVE_ADMIN, criar_consumidor
from tests.test_admin_producao import _rotas_de_plataforma
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_identidade_api import AUDIENCE, ISSUER, PUBLICA, _vincular, token
from tests.test_transporte_inventario import _dependencias, _rotas_do_app

RAIZ = Path(__file__).resolve().parents[1]

catalogo = eventos_nfe.catalogo
envios = eventos_nfe.envios
transporte_manifestacao = manifestacao.transporte_manifestacao

#: Ator fixo permitido: não há pessoa nem chave por trás, quem age é o motor. Fora daqui, o autor vem da credencial.
DO_MOTOR = {
    (
        "app/api/admin_operador.py",
        "servico",
    ): "recusa de chave de serviço que não se reconhece: não há autor",
    ("app/certificates/service.py", "sistema:cofre"): "conferência feita ao usar o certificado",
    ("app/contingencia/regularizacao_nfce.py", "worker:regularizacao-nfce"): "tarefa do worker",
    ("app/contingencia/regularizacao_v2.py", "worker:regularizacao-v2"): "tarefa do worker",
    ("app/exportacao/processamento.py", "worker"): "tarefa do worker",
    ("app/importacao/processamento.py", "worker"): "tarefa do worker",
    (
        "app/recebidos/distribuicao.py",
        "sistema",
    ): "correção do NSU que o Ambiente Nacional devolveu",
    ("app/worker/main.py", "worker"): "tarefa do worker",
}


# ------------------------------------------------------------------------------------------------ inventário do código
def _atores(arvore: ast.AST) -> Iterator[ast.expr]:
    """Tudo o que vira `ator`: argumento, chave de dicionário, variável e valor padrão de parâmetro."""
    for no in ast.walk(arvore):
        match no:
            case ast.keyword(arg="ator", value=valor):
                yield valor
            case ast.Dict(keys=chaves, values=valores):
                for chave, valor in zip(chaves, valores, strict=True):
                    if isinstance(chave, ast.Constant) and chave.value == "ator":
                        yield valor
            case ast.Assign(targets=[ast.Name(id="ator")], value=valor):
                yield valor
            case ast.FunctionDef(args=args) | ast.AsyncFunctionDef(args=args):
                posicionais = [*args.posonlyargs, *args.args]
                padroes = [None] * (len(posicionais) - len(args.defaults)) + [*args.defaults]
                for arg, padrao in zip(
                    [*posicionais, *args.kwonlyargs], [*padroes, *args.kw_defaults], strict=True
                ):
                    if arg.arg == "ator" and padrao is not None:
                        yield padrao


def _fixos(codigo: str) -> set[str]:
    """Os atores fixos do módulo: texto escrito ou constante (com o valor, se ela é do próprio módulo)."""
    arvore = ast.parse(codigo)
    constantes = {
        alvo.id: no.value.value
        for no in arvore.body
        if isinstance(no, ast.Assign) and isinstance(no.value, ast.Constant)
        for alvo in no.targets
        if isinstance(alvo, ast.Name)
    }
    fixos = set()
    for expressao in _atores(arvore):
        for no in ast.walk(expressao):
            if isinstance(no, ast.Constant) and isinstance(no.value, str):
                fixos.add(no.value)
            elif isinstance(no, ast.Name) and no.id.isupper():
                fixos.add(str(constantes.get(no.id, no.id)))
    return fixos


def test_nenhum_ator_fixo_fora_do_que_o_motor_faz_sozinho() -> None:
    achados = {
        (arquivo.relative_to(RAIZ).as_posix(), fixo)
        for arquivo in (RAIZ / "app").rglob("*.py")
        for fixo in _fixos(arquivo.read_text(encoding="utf-8"))
    }

    assert achados == set(DO_MOTOR), (
        "o autor vem da credencial: `Sujeito.ator`, o portão ou a chave"
    )


@pytest.mark.parametrize(
    "codigo",
    [
        'registrar(ator="admin")',
        'campos = {"ator": "admin"}',
        'ator = "admin"\nregistrar(ator=ator)',
        'QUEM = "admin"\nregistrar(ator=QUEM)',
        'def rota(ator="admin"): ...',
        'async def rota(*, ator: str = "admin"): ...',
        'registrar(ator=quem or "admin")',
    ],
)
def test_o_inventario_enxerga_o_ator_fixo(codigo: str) -> None:
    assert _fixos(codigo) == {"admin"}


def test_constante_importada_tambem_e_ator_fixo() -> None:
    assert _fixos("registrar(ator=ATOR_SEM_PESSOA)") == {"ATOR_SEM_PESSOA"}
    assert _fixos("def f(a, ator, b=1): registrar(ator=ator)") == set()


def test_rota_que_aceita_pessoa_nao_grava_a_chave_da_empresa() -> None:
    """Com token de pessoa, ninguém usou a chave da empresa: o prefixo dela na trilha apontaria para quem não agiu."""
    modulos = {
        Path(rota.endpoint.__code__.co_filename)
        for rota in _rotas_do_app()
        if sujeito_atual in set(_dependencias(rota.dependant))
    }
    assert {"nfe_eventos.py", "nfe_manifestacao.py"} <= {modulo.name for modulo in modulos}

    com_prefixo = [
        modulo.name
        for modulo in modulos
        for expressao in _atores(ast.parse(modulo.read_text(encoding="utf-8")))
        if isinstance(expressao, ast.Attribute) and expressao.attr == "api_key_prefix"
    ]

    assert com_prefixo == []


# ------------------------------------------------------------------------------------------------ rotas de plataforma
@pytest.fixture
def plataforma(app_teste) -> Iterator[None]:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test",
        admin_habilitado=True,
        admin_api_key=CHAVE_ADMIN,
        oidc_issuer=ISSUER,
        oidc_audience=AUDIENCE,
        oidc_chave_publica=PUBLICA,
    )
    yield
    app_teste.dependency_overrides.pop(get_settings, None)


ADICIONAL = {"nome": "autor", "escopos": ["leitura"], "dias_validade": None}

#: Um caso por ação de plataforma: (corpo, ação na trilha). As que só leem não gravam.
ACOES: dict[tuple[str, str], tuple[dict[str, Any] | None, str]] = {
    ("POST", "/v1/admin/dlq/{item_id}/replay"): (None, "dlq.replay"),
    ("POST", "/v1/admin/dlq/{item_id}/descartar"): ({"motivo": "sem_efeito"}, "dlq.descartar"),
    ("POST", "/v1/admin/tenants/{tenant_id}/revogar-chave"): (None, "tenant.revogar_chave"),
    ("POST", "/v1/admin/tenants/{tenant_id}/chave"): (
        {"escopos": ["leitura"], "dias_validade": 90},
        "tenant.emitir_chave",
    ),
    ("POST", "/v1/admin/tenants/{tenant_id}/chaves"): (ADICIONAL, "tenant.chave.criar"),
    ("DELETE", "/v1/admin/tenants/{tenant_id}/chaves/{chave_id}"): (None, "tenant.chave.revogar"),
    ("PUT", "/v1/admin/tenants/{tenant_id}/producao"): ({"modelos": ["nfe"]}, "tenant.producao"),
    ("PUT", "/v1/admin/tenants/{tenant_id}/papeis-dce"): ({"papeis": []}, "tenant.papeis_dce"),
    ("POST", "/v1/admin/consumidores"): ({"slug": "autor", "nome": "Autor"}, "consumidor.criar"),
    ("POST", "/v1/admin/consumidores/{consumidor_id}/credenciais"): (
        {"nome": "autor", "escopos": ["leitura"]},
        "consumidor.credencial.emitir",
    ),
    ("POST", "/v1/admin/consumidores/{consumidor_id}/credenciais/substituir"): (
        {"nome": "autor", "escopos": ["leitura"]},
        "consumidor.credenciais.substituir",
    ),
    ("PATCH", "/v1/admin/consumidores/{consumidor_id}"): (
        {"limite_requisicoes_por_minuto": 50},
        "consumidor.ajustar",
    ),
    ("POST", "/v1/tenants"): ({"slug": "autor", "nome": "Autor"}, "tenant.criar"),
}
SERVICO = "/v1/admin/servicos/{servico_id}"
#: As que a chave estática não faz. `consumidor_ids` é preenchido no teste.
ACOES_SO_DE_PESSOA: dict[tuple[str, str], tuple[dict[str, Any] | None, str]] = {
    ("POST", "/v1/admin/servicos"): ({"nome": "autor", "dias_validade": None}, "servico.criar"),
    ("POST", f"{SERVICO}/chaves"): ({"dias_validade": None}, "servico.chave.emitir"),
    ("DELETE", f"{SERVICO}/chaves/{{chave_servico_id}}"): (None, "servico.chave.revogar"),
    ("POST", f"{SERVICO}/consumidores"): ({"consumidor_ids": []}, "servico.consumidores"),
    ("DELETE", f"{SERVICO}/consumidores/{{administrado_id}}"): (None, "servico.consumidores"),
}


def test_toda_acao_de_plataforma_tem_caso() -> None:
    de_pessoa = {
        (
            metodo,
            caminho.replace("chave_servico_id", "chave_id").replace("administrado", "consumidor"),
        )
        for metodo, caminho in ACOES_SO_DE_PESSOA
    }
    assert set(ACOES) | de_pessoa == {
        (metodo, f"/v1{caminho}") for metodo, caminho in _rotas_de_plataforma() if metodo != "GET"
    }


async def _pessoa(sessao_db, tenant_pronto, papel: str) -> tuple[str, dict[str, str]]:
    """O ator esperado e o cabeçalho de uma pessoa com `papel` na empresa."""
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    usuario = await _vincular(sessao_db, tenant, sujeito="quem-age", papel=papel)
    credencial = token(str(tenant.id), sujeito="quem-age", mfa=True)
    return f"usuario:{usuario.id}", {"Authorization": f"Bearer {credencial}"}


async def _autores(sessao_db, acao: str) -> list[str | None]:
    return list(
        await sessao_db.scalars(select(AuditoriaEvento.ator).where(AuditoriaEvento.acao == acao))
    )


@pytest.mark.parametrize(
    ("rota", "quem"),
    [(rota, quem) for rota in sorted(ACOES) for quem in ("pessoa", "chave_estatica")]
    + [(rota, "pessoa") for rota in sorted(ACOES_SO_DE_PESSOA)],
    ids=lambda valor: valor if isinstance(valor, str) else " ".join(valor),
)
async def test_a_acao_de_plataforma_grava_quem_agiu(
    cliente, sessao_db, tenant_pronto, plataforma, rota, quem
) -> None:
    metodo, caminho = rota
    corpo, acao = (ACOES | ACOES_SO_DE_PESSOA)[rota]
    consumidor, administrado = [await criar_consumidor(cliente) for _ in range(2)]
    if corpo and "consumidor_ids" in corpo:
        corpo = {"consumidor_ids": [consumidor["id"]]}
    servico, chave_servico, _ = await servicos.criar(
        sessao_db, nome="existente", dias_validade=None, ator="preparo"
    )
    await servicos.adotar(sessao_db, servico.id, [uuid.UUID(administrado["id"])], ator="preparo")
    alvo = await sessao_db.scalar(
        select(Tenant).where(Tenant.id == uuid.UUID(tenant_pronto["tenant"]["id"]))
    )
    if quem == "pessoa":
        ator, cabecalho = await _pessoa(sessao_db, tenant_pronto, "SUPER_ADMIN")
    else:
        ator, cabecalho = "admin", CAB_ADMIN
    item = await dlq_service.enfileirar(sessao_db, tenant_id=alvo.id, fila="lote", payload={})
    await sessao_db.commit()
    adicional = await cliente.post(
        f"/v1/admin/tenants/{alvo.id}/chaves", json=ADICIONAL, headers=CAB_ADMIN
    )
    antes = await _autores(sessao_db, acao)

    resposta = await cliente.request(
        metodo,
        caminho.format(
            item_id=item.id,
            tenant_id=alvo.id,
            consumidor_id=consumidor["id"],
            chave_id=adicional.json()["id"],
            servico_id=servico.id,
            chave_servico_id=chave_servico.id,
            administrado_id=administrado["id"],
        ),
        params={"tenant_id": str(alvo.id)} if "{item_id}" in caminho else None,
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": "autor-0001"},
    )

    assert resposta.is_success, resposta.text
    depois = await _autores(sessao_db, acao)
    assert sorted(depois) == sorted([*antes, ator])


# ------------------------------------------------------------------------------------------------ pessoa ou chave
@pytest.mark.parametrize("quem", ["pessoa", "chave"])
@pytest.mark.parametrize(
    ("caminho", "corpo", "acao"),
    [
        (
            "cancelar",
            {"justificativa": "Cliente desistiu da compra antes da entrega"},
            "nfe.evento.110111.registrado",
        ),
        (
            "carta-correcao",
            {"correcao": "Correcao do endereco de entrega do destinatario"},
            "nfe.evento.110110.registrado",
        ),
    ],
)
async def test_evento_da_nfe_grava_a_pessoa_ou_a_chave(
    cliente, sessao_db, tenant_pronto, plataforma, catalogo, envios, caminho, corpo, acao, quem
) -> None:
    chave = await eventos_nfe._documento(
        sessao_db,
        uuid.UUID(tenant_pronto["tenant"]["id"]),
        uf="GO",
        ambiente="homologacao",
        numero=1,
    )
    ator, cabecalho = await _credencial(sessao_db, tenant_pronto, quem)

    resposta = await cliente.post(f"/v1/nfe/{chave}/{caminho}", json=corpo, headers=cabecalho)

    assert resposta.status_code == 200, resposta.text
    assert await _autores(sessao_db, acao) == [ator]


async def test_evento_recusado_tambem_diz_quem_pediu(
    cliente, sessao_db, tenant_pronto, plataforma, catalogo, transporte_falso
) -> None:
    chave = await eventos_nfe._documento(
        sessao_db,
        uuid.UUID(tenant_pronto["tenant"]["id"]),
        uf="GO",
        ambiente="homologacao",
        numero=1,
    )

    async def recusar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return eventos_nfe.ecoar(eventos_nfe.retorno_evento(chave=chave, cstat="501"), corpo)

    transporte_falso["impl"] = recusar
    ator, cabecalho = await _pessoa(sessao_db, tenant_pronto, "TENANT_ADMIN")

    resposta = await cliente.post(
        f"/v1/nfe/{chave}/cancelar",
        json={"justificativa": "Cliente desistiu da compra antes da entrega"},
        headers=cabecalho,
    )

    assert resposta.status_code == 422, resposta.text
    assert await _autores(sessao_db, "nfe.evento.110111.recusado") == [ator]


@pytest.mark.parametrize("quem", ["pessoa", "chave"])
async def test_manifestacao_grava_a_pessoa_ou_a_chave(
    cliente,
    sessao_db,
    tenant_pronto,
    plataforma,
    endpoint_an_manifestacao,
    transporte_manifestacao,
    quem,
) -> None:
    """Das manifestações, a que vai para a trilha é a nova sequência, por decisão declarada."""
    ator, cabecalho = await _credencial(sessao_db, tenant_pronto, quem)
    rota = f"/v1/nfe/{manifestacao.CHAVE}/manifestar"
    transporte_manifestacao["resposta"] = manifestacao.retorno_evento(cstat="573", tipo="210200")
    primeira = await cliente.post(rota, json={"tipo": "210200"}, headers=cabecalho)
    transporte_manifestacao["resposta"] = None

    declarada = await cliente.post(
        rota, json={"tipo": "210200", "registrar_nova_sequencia": True}, headers=cabecalho
    )

    assert (primeira.status_code, declarada.status_code) == (200, 200), declarada.text
    assert await _autores(sessao_db, "nfe.manifestacao.nova_sequencia_declarada") == [ator]


async def _credencial(sessao_db, tenant_pronto, quem: str) -> tuple[str, dict[str, str]]:
    if quem == "pessoa":
        return await _pessoa(sessao_db, tenant_pronto, "TENANT_ADMIN")
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    return tenant.api_key_prefix, tenant_pronto["cabecalho"]


async def test_envio_do_certificado_diz_quem_enviou(cliente, sessao_db) -> None:
    criado = (await cliente.post("/v1/tenants", json={"slug": "envia", "nome": "Envia"})).json()

    resposta = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA, "apelido": "principal"},
        headers={"X-API-Key": criado["api_key"]},
    )

    assert resposta.status_code == 201, resposta.text
    assert await _autores(sessao_db, "certificado.conferencia_envio") == [criado["api_key_prefix"]]


# ------------------------------------------------------------------------------------------------ valor antigo
async def test_o_valor_antigo_continua_legivel_ao_lado_do_novo(
    cliente, sessao_db, tenant_pronto, plataforma
) -> None:
    consumidor = await criar_consumidor(cliente)
    base = f"/v1/admin/consumidores/{consumidor['id']}"
    await auditoria.registrar(  # como toda ação de plataforma gravava
        sessao_db,
        acao="consumidor.ajustar",
        recurso_tipo="consumidor",
        recurso_id=consumidor["id"],
        ator="admin",
        resultado="ativo",
        consumidor_id=uuid.UUID(consumidor["id"]),
    )
    await sessao_db.commit()
    ator, cabecalho = await _pessoa(sessao_db, tenant_pronto, "SUPER_ADMIN")
    ajuste = await cliente.patch(
        base, json={"limite_requisicoes_por_minuto": 50}, headers=cabecalho
    )
    assert ajuste.status_code == 200, ajuste.text

    trilha = await cliente.get("/v1/consumidor/auditoria", headers=consumidor["cab"])
    integridade = await cliente.get("/v1/admin/auditoria/integridade", headers=cabecalho)

    ajustes = [e["ator"] for e in trilha.json() if e["acao"] == "consumidor.ajustar"]
    assert ajustes == [ator, "admin"]
    assert integridade.json()["integra"] is True, integridade.text
