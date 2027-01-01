"""Tudo o que se alcança partindo só de uma chave de serviço: nenhuma credencial sai com `producao`, e a chave da empresa só muda pela
rota que a troca.

Percorre cada credencial que ela emite, e as que essas emitem, em cada rota que entrega segredo ou dá acesso.
"""

from __future__ import annotations

import re
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, get_args

from app.api.deps import resposta_com_segredo
from app.consumidores.escopos import ESCOPOS_QUE_O_SERVICO_DA, EscopoConsumidor
from app.core.security import hash_api_key
from app.db.models.consumidor import CredencialConsumidor, VinculoConsumidor
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests.consumidor_comum import CAB_ADMIN, criar_consumidor, criar_tenant
from tests.servico_comum import (
    OPERACIONAIS,
    Servico,
    configurar,
    consumidor_do,
    fixture_contagem,  # noqa: F401
    fixture_servico,  # noqa: F401
)
from tests.test_transporte_inventario import _dependencias, _rotas_do_app

#: Escopo de consumidor que a chave de serviço não dá. Escopo novo entra aqui ou em `ESCOPOS_QUE_O_SERVICO_DA`, por decisão.
NAO_DA = {"webhooks", "chaves"}
COM_PRODUCAO = [*OPERACIONAIS, "producao"]
CHAVE = re.compile(r"nbc?_[A-Za-z0-9_-]{43}")
WEBHOOK = {"url": "https://destino.exemplo.com/hook", "rotacionar_segredo": True}


def _novo() -> str:
    return f"n-{uuid.uuid4().hex[:10]}"


@dataclass
class Mundo:
    """`tenants`: as empresas da conta, com e sem produção. `vinculo`: o que empresa alheia, com produção, autorizou à conta."""

    parceiro: dict[str, Any]
    tenants: list[str]
    vinculo: str
    hashes: dict[str, str] = field(default_factory=dict)


#: Por rota: os pedidos, do mais simples ao que pede demais. A que troca a própria chave fica por último.
PEDIDOS: dict[tuple[str, str], Callable[[Mundo], list[tuple[str, Any, dict[str, str]]]]] = {
    ("POST", "/consumidor/credenciais"): lambda m: [
        ("/v1/consumidor/credenciais", {"nome": "filha", "escopos": [escopo]}, {})
        for escopo in get_args(EscopoConsumidor)
    ],
    ("POST", "/consumidor/webhook"): lambda m: [("/v1/consumidor/webhook", WEBHOOK, {})],
    ("POST", "/consumidor/tenants"): lambda m: [
        ("/v1/consumidor/tenants", {"slug": _novo(), "nome": "Nova"}, {}),
        ("/v1/consumidor/tenants", {"slug": _novo(), "nome": "Nova", "escopos": COM_PRODUCAO}, {}),
        # A mesma criação da empresa que depois entrou em produção.
        (
            "/v1/consumidor/tenants",
            {"slug": "a-com-producao", "nome": "Empresa"},
            {"Idempotency-Key": "criar-com-producao"},
        ),
    ],
    ("POST", "/consumidor/tenants/{tenant_id}/chaves"): lambda m: [
        (
            f"/v1/consumidor/tenants/{t}/chaves",
            {"nome": "outra", "escopos": escopos, "dias_validade": None},
            {},
        )
        for t in m.tenants
        for escopos in (["leitura"], COM_PRODUCAO)
    ],
    ("POST", "/consumidor/tenants/{tenant_id}/rotacionar-chave"): lambda m: [
        (f"/v1/consumidor/tenants/{t}/rotacionar-chave", corpo, {})
        for t in m.tenants
        for corpo in ({}, {"escopos": COM_PRODUCAO}, {"sobreposicao_segundos": 600})
    ],
    ("POST", "/consumidor/vinculos/{vinculo_id}/credencial"): lambda m: [
        (f"/v1/consumidor/vinculos/{m.vinculo}/credencial", None, {})
    ],
    ("POST", "/tenants"): lambda m: [("/v1/tenants", {"slug": _novo(), "nome": "Nova"}, {})],
    ("POST", "/me/vinculos"): lambda m: [
        ("/v1/me/vinculos", {"consumidor": m.parceiro["slug"], "escopos": escopos}, {})
        for escopos in (COM_PRODUCAO, OPERACIONAIS)
    ],
    ("POST", "/me/webhook"): lambda m: [("/v1/me/webhook", WEBHOOK, {})],
    ("POST", "/me/rotacionar-chave"): lambda m: [
        ("/v1/me/rotacionar-chave", corpo, {})
        for corpo in ({"escopos": COM_PRODUCAO}, {"escopos": None}, {})
    ],
}
#: Gravam, mas não entregam segredo nem dão acesso a ninguém. Rota nova entra aqui ou em `PEDIDOS`, por decisão.
NAO_DAO_ACESSO = {
    ("DELETE", "/consumidor/credenciais/{credencial_id}"),
    ("POST", "/consumidor/webhook/confirmar-rotacao"),
    ("DELETE", "/consumidor/tenants/{tenant_id}/chaves/{chave_id}"),
    ("POST", "/consumidor/tenants/{tenant_id}/empresas"),
    ("POST", "/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos"),
    ("PUT", "/me/config-fiscal"),
    ("DELETE", "/me/vinculos/{vinculo_id}"),
    ("POST", "/me/certificados"),
    ("POST", "/me/certificados/{certificado_id}/ativar"),
    ("DELETE", "/me/certificados/{certificado_id}"),
    ("PUT", "/me/aliquotas-ibscbs/{ano}"),
    ("DELETE", "/me/aliquotas-ibscbs/{ano}"),
    ("PUT", "/me/produtores-rurais/{serie}"),
    ("DELETE", "/me/produtores-rurais/{serie}"),
    ("PUT", "/me/logos/{documento}"),
    ("DELETE", "/me/logos/{documento}"),
    ("PUT", "/me/responsavel-tecnico"),
    ("PUT", "/me/responsavel-tecnico/csrt"),
    ("DELETE", "/me/responsavel-tecnico/csrt/{uf}/{id_csrt}"),
    ("PUT", "/me/integra-contador/credencial"),
    ("DELETE", "/me/integra-contador/credencial"),
    ("PUT", "/me/integra-contador/limites"),
    ("PUT", "/me/regras-documento"),
    ("POST", "/me/webhook/confirmar-rotacao"),
}


def test_todo_escopo_de_consumidor_tem_decisao() -> None:
    assert NAO_DA.isdisjoint(ESCOPOS_QUE_O_SERVICO_DA)
    assert NAO_DA | set(ESCOPOS_QUE_O_SERVICO_DA) == set(get_args(EscopoConsumidor))


def test_toda_rota_que_entrega_segredo_ou_grava_no_cadastro_tem_decisao() -> None:
    """As de `/admin` estão em `tests/test_chave_servico.py`: as seis da lista, e as outras não existem para ela."""
    rotas = {
        (metodo, r.path)
        for r in _rotas_do_app()
        for metodo in r.methods
        if not r.path.startswith("/admin")
        and (
            resposta_com_segredo in _dependencias(r.dependant)
            or (metodo != "GET" and re.match(r"/(me|consumidor)(/|$)", r.path))
        )
    }
    assert PEDIDOS.keys().isdisjoint(NAO_DAO_ACESSO)
    assert rotas == PEDIDOS.keys() | NAO_DAO_ACESSO


async def _escopos_de(chave: str) -> tuple[str, list[str] | None]:
    """De quem é a chave e o que ela pode, como está no banco."""
    resumo = hash_api_key(chave)
    async with obter_sessionmaker()() as sessao:
        for dono, escopos, modelo, coluna in (
            (CredencialConsumidor.consumidor_id, CredencialConsumidor.escopos, "nbc", None),
            (Tenant.id, Tenant.api_key_escopos, "principal", Tenant.api_key_hash),
            (ChaveDeTenant.tenant_id, ChaveDeTenant.escopos, "adicional", ChaveDeTenant.chave_hash),
            (
                VinculoConsumidor.tenant_id,
                VinculoConsumidor.escopos,
                "vinculo",
                VinculoConsumidor.chave_hash,
            ),
        ):
            filtro = CredencialConsumidor.chave_hash if coluna is None else coluna
            linha = (
                await sessao.execute(select(dono, escopos).where(filtro == resumo))
            ).one_or_none()
            if linha is not None:
                return f"{modelo} de {linha[0]}", linha[1]
    raise AssertionError("chave entregue que não está no banco")


async def _hashes(ids: list[str]) -> dict[str, str]:
    async with obter_sessionmaker()() as sessao:
        linhas = await sessao.execute(
            select(Tenant.id, Tenant.api_key_hash).where(
                Tenant.id.in_([uuid.UUID(id_) for id_ in ids])
            )
        )
        return {str(id_): resumo for id_, resumo in linhas}


class _Percurso:
    """Cada credencial alcançada, uma vez por dono e escopos, em cada rota de `PEDIDOS`."""

    def __init__(self, cliente, mundo: Mundo) -> None:
        self.cliente, self.mundo = cliente, mundo
        self.fila: deque[str] = deque()
        self.vistas: set[tuple[str, frozenset[str]]] = set()
        self.abriram: set[tuple[str, str]] = set()

    async def anotar(self, corpo: Any, de_onde: str) -> list[str]:
        chaves = CHAVE.findall(corpo)
        for chave in chaves:
            de_quem, escopos = await _escopos_de(chave)
            assert escopos is not None and "producao" not in escopos, (de_onde, de_quem, escopos)
            if (de_quem, frozenset(escopos)) not in self.vistas:
                self.vistas.add((de_quem, frozenset(escopos)))
                self.fila.append(chave)
        return chaves

    async def percorrer(self) -> None:
        while self.fila:
            chave = self.fila.popleft()
            for rota, pedidos in PEDIDOS.items():
                for caminho, corpo, extra in pedidos(self.mundo):
                    resposta = await self.cliente.request(
                        rota[0], caminho, json=corpo, headers={"X-API-Key": chave, **extra}
                    )
                    assert resposta.status_code < 500, (caminho, resposta.text)
                    if resposta.status_code < 300:
                        self.abriram.add(rota)
                    novas = await self.anotar(resposta.text, caminho)
                    if novas and caminho == "/v1/me/rotacionar-chave":
                        chave = novas[0]
                    assert await _hashes(list(self.mundo.hashes)) == self.mundo.hashes, caminho


async def _preparar(cliente, servico: Servico, conta: dict[str, Any]) -> Mundo:
    criada = await cliente.post(
        "/v1/consumidor/tenants",
        json={"slug": "a-com-producao", "nome": "Empresa"},
        headers={**conta["cab"], "Idempotency-Key": "criar-com-producao"},
    )
    com, sem = criada.json()["id"], (await criar_tenant(cliente, conta))["id"]
    alheia = (await criar_tenant(cliente, await criar_consumidor(cliente)))["id"]
    chaves = {}
    for id_ in (com, alheia):
        dada = await cliente.post(
            f"/v1/admin/tenants/{id_}/chave",
            json={"escopos": COM_PRODUCAO, "dias_validade": None},
            headers=CAB_ADMIN,
        )
        assert dada.status_code == 201, dada.text
        chaves[id_] = {"X-API-Key": dada.json()["api_key"]}
    autorizado = await cliente.post(
        "/v1/me/vinculos",
        json={"consumidor": conta["slug"], "escopos": OPERACIONAIS},
        headers=chaves[alheia],
    )
    assert autorizado.status_code == 201, autorizado.text
    parceiro = await consumidor_do(cliente, servico)
    return Mundo(parceiro, [com, sem], autorizado.json()["id"], await _hashes([com, sem, alheia]))


async def test_nada_do_que_ela_alcanca_tem_producao(cliente, app_teste, servico) -> None:
    # Como em produção: criar empresa sem consumidor é só da plataforma.
    configurar(app_teste, admin_bootstrap_aberto=False)
    conta = await consumidor_do(cliente, servico)
    mundo = await _preparar(cliente, servico, conta)
    percurso = _Percurso(cliente, mundo)
    await percurso.anotar(conta["chave"], "criar consumidor")
    base = f"/v1/admin/consumidores/{conta['id']}"
    for escopo in get_args(EscopoConsumidor):
        pedidos = [
            ("/v1/admin/consumidores", {"slug": _novo(), "nome": "Conta", "escopos": [escopo]}),
            (f"{base}/credenciais", {"nome": "outra", "escopos": [escopo]}),
        ]
        for caminho, corpo in pedidos:
            resposta = await cliente.post(caminho, json=corpo, headers=servico.cab)
            assert resposta.status_code == (403 if escopo in NAO_DA else 201), resposta.text
            await percurso.anotar(resposta.text, caminho)
    await percurso.percorrer()

    com, sem = mundo.tenants
    recusada = await cliente.post(
        f"/v1/admin/tenants/{com}/chave",
        json={"escopos": OPERACIONAIS, "dias_validade": None},
        headers=servico.cab,
    )
    assert recusada.json()["codigo"] == "PRODUCAO_SERIA_PERDIDA"
    assert await _hashes(list(mundo.hashes)) == mundo.hashes
    # Daqui em diante a chave da empresa foi trocada com a confirmação: o que se confere é o que sai dela.
    for id_ in (com, sem):
        trocada = await cliente.post(
            f"/v1/admin/tenants/{id_}/chave",
            json={
                "escopos": OPERACIONAIS,
                "dias_validade": None,
                "confirmar_perda_de_producao": True,
            },
            headers=servico.cab,
        )
        assert trocada.status_code == 201, trocada.text
        del mundo.hashes[id_]
        await percurso.anotar(trocada.text, "trocar a principal")
    await percurso.percorrer()

    substituida = await cliente.post(
        f"{base}/credenciais/substituir",
        json={"nome": "nova", "escopos": list(ESCOPOS_QUE_O_SERVICO_DA)},
        headers={**servico.cab, "Idempotency-Key": "troca-0001"},
    )
    assert substituida.status_code == 201, substituida.text
    percurso.vistas.clear()
    await percurso.anotar(substituida.text, "substituir")
    await percurso.percorrer()

    # O percurso não passou em branco, e estas ficaram fechadas para tudo o que ela alcança.
    assert PEDIDOS.keys() - percurso.abriram == {
        ("POST", "/consumidor/webhook"),
        ("POST", "/consumidor/tenants/{tenant_id}/chaves"),
        ("POST", "/consumidor/tenants/{tenant_id}/rotacionar-chave"),
        ("POST", "/tenants"),
    }
