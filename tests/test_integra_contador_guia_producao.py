"""A trava da guia simulada e o Integra Contador de verdade convivem.

`POST /v1/apuracoes/{id}/guia` devolve número e linha digitável inventados (`app/core/simulacao.py`): em produção é
recusada, mesmo com `SIMULACAO_FISCAL_HABILITADA=true`. O DAS que sai pelo Integra Contador (`GERARDAS12`) é da Receita
e não passa por essa trava. Aqui as duas metades, em produção, com um transporte falso em processo (nenhuma chamada
real ao Serpro, nenhuma credencial verdadeira):

* a guia simulada nunca passa, e nada chega ao transporte do Serpro por causa dela;
* o DAS real do Integra segue, com `ambiente=producao`, e sai do transporte falso, não do gerador sintético.
"""

from __future__ import annotations

from typing import Any

import httpx
from app.api.v1 import integra_contador as rotas
from app.core.config import Settings, get_settings
from app.integra_contador.simulador import SimuladorIntegraContador

from tests.test_apuracao import COMPETENCIA, emitir, preparar
from tests.test_integra_contador_rotas import (
    CHAVE,
    CHAVE_ADMIN,
    CONTRATANTE,
    CONTRIBUINTE,
    PA,
    SEGREDO,
    _cab,
    _configurar,
    _declaracao,
    _tenant,
)


class _SettingsProducao(Settings):
    """Produção de verdade, mas com a chave-mestra de desenvolvimento: o cofre abre o que o teste selou antes."""

    def master_key(self) -> bytes:
        return Settings(_env_file=None, environment="test").master_key()


def _envios(simulador: SimuladorIntegraContador, id_servico: str) -> int:
    return sum(1 for _, servico in simulador.chamadas if servico == id_servico)


async def test_guia_simulada_nunca_sai_e_o_das_real_do_integra_nao_e_bloqueado(
    cliente, app_teste
) -> None:
    estado: dict[str, Any] = {"producao": False}

    def settings() -> Settings:
        classe = _SettingsProducao if estado["producao"] else Settings
        return classe(
            _env_file=None,
            environment="production" if estado["producao"] else "test",
            nfse_adapter="mock",
            admin_habilitado=True,
            admin_api_key=CHAVE_ADMIN,
            simulacao_fiscal_habilitada=True,  # a pior configuração: a simulação liberada
            integra_contador_transmissao_habilitada=True,
        )

    app_teste.dependency_overrides[get_settings] = settings
    tenant = await _tenant(cliente, ["leitura", "emissao", "producao"])
    dono = {"api_key": tenant["X-API-Key"]}
    await preparar(cliente, dono)
    await emitir(cliente, dono, "guia-prod-1", "200.00")
    apuracoes = {}
    for provedor in ("man", "das"):
        criada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": provedor},
            headers=_cab(tenant),
        )
        assert criada.status_code == 200, criada.text
        apuracoes[provedor] = criada.json()["id"]

    await _configurar(cliente, tenant)
    habilitado = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": ["integra-contador"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert habilitado.status_code == 200, habilitado.text
    limites = await cliente.put(
        "/v1/me/integra-contador/limites",
        json={"janela": "mes", "teto_requisicoes": 100, "orcamento_centavos": 10000},
        headers=_cab(tenant),
    )
    assert limites.status_code == 200, limites.text
    real = SimuladorIntegraContador(
        consumer_key=CHAVE,
        consumer_secret=SEGREDO,
        contratante=CONTRATANTE,
        procuracao_universal=True,
    )

    async def fabrica(_db, _tenant, credencial, _settings) -> httpx.AsyncBaseTransport:
        assert credencial.consumer_key == CHAVE  # veio do cofre, não do gerador sintético
        return real.transporte()

    app_teste.dependency_overrides[rotas.obter_fabrica_transporte] = lambda: fabrica
    estado["producao"] = True

    # 1) a guia simulada é recusada em produção, para os dois provedores, sem gravar nada e sem tocar o Serpro.
    for provedor, apuracao_id in apuracoes.items():
        guia = await cliente.post(f"/v1/apuracoes/{apuracao_id}/guia", headers=_cab(tenant))
        assert guia.status_code == 403, (provedor, guia.text)
        assert guia.json()["codigo"] == "SIMULACAO_FISCAL_DESABILITADA"
        detalhe = (await cliente.get(f"/v1/apuracoes/{apuracao_id}", headers=_cab(tenant))).json()
        assert detalhe["guia_numero"] is None and detalhe["linha_digitavel"] is None
    assert real.chamadas == []

    # 2) o DAS do Integra, em produção, no mesmo processo e com a mesma configuração, sai pelo transporte.
    declarada = await cliente.post(
        "/v1/integra-contador/pgdasd/declaracoes",
        json=_declaracao(ambiente="producao"),
        headers=_cab(tenant, **{"Idempotency-Key": "gp-d"}),
    )
    assert declarada.status_code == 200, declarada.text
    das = await cliente.post(
        "/v1/integra-contador/pgdasd/das",
        json={
            "ambiente": "producao",
            "contribuinte": CONTRIBUINTE,
            "tipo": "mensal",
            "periodo_apuracao": PA,
            "data_consolidacao": "20261130",
        },
        headers=_cab(tenant, **{"Idempotency-Key": "gp-1"}),
    )
    assert das.status_code == 200, das.text
    assert das.json()["situacao"] == "concluida"
    assert das.json()["ambiente"] == "producao"
    assert len(das.json()["numero_das"]) == 17
    assert _envios(real, "GERARDAS12") == 1  # veio do transporte, não de um gerador local

    # 3) e a trava da guia simulada continua fechada depois do DAS real.
    de_novo = await cliente.post(f"/v1/apuracoes/{apuracoes['das']}/guia", headers=_cab(tenant))
    assert de_novo.json()["codigo"] == "SIMULACAO_FISCAL_DESABILITADA"
    assert _envios(real, "GERARDAS12") == 1
