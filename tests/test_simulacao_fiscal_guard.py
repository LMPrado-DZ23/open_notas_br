import pytest
from app.api.v1 import nfce
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings, validar_ambiente_de_execucao
from app.core.simulacao import exigir_simulacao_fiscal_habilitada


def test_boot_recusa_simulacao_fiscal_em_producao():
    with pytest.raises(ValueError, match="SIMULACAO_FISCAL_HABILITADA"):
        validar_ambiente_de_execucao(
            Settings(
                environment="production",
                nfse_adapter="sefin",
                simulacao_fiscal_habilitada=True,
            )
        )


@pytest.mark.parametrize(
    "settings",
    [
        Settings(environment="production", simulacao_fiscal_habilitada=False),
        Settings(environment="production", simulacao_fiscal_habilitada=True),
        Settings(environment="test", simulacao_fiscal_habilitada=False),
    ],
)
def test_guard_bloqueia_producao_e_flag_desligada(settings):
    with pytest.raises(ErroDeCliente) as erro:
        exigir_simulacao_fiscal_habilitada(settings)
    assert erro.value.codigo.value == "SIMULACAO_FISCAL_DESABILITADA"


def test_guard_permite_flag_ligada_fora_de_producao():
    exigir_simulacao_fiscal_habilitada(
        Settings(environment="test", simulacao_fiscal_habilitada=True)
    )


def test_as_duas_rotas_sinteticas_exigem_o_guard():
    rotas = {
        rota.path: rota
        for rota in nfce.router.routes
        if rota.path.endswith(("/regularizacao/simular", "/cancelamento/simular"))
    }
    assert set(rotas) == {
        "/nfce/{chave}/regularizacao/simular",
        "/nfce/{chave}/cancelamento/simular",
    }
    for rota in rotas.values():
        assert any(
            dependencia.call is exigir_simulacao_fiscal_habilitada
            for dependencia in rota.dependant.dependencies
        )
