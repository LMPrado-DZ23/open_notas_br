"""Regressões de instante fiscal: UTC não pode ser rotulado como Brasília."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfce
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.nfe.cancelamento_nfce_offline import CancelamentoNfceInvalido
from app.nfe.cancelamento_nfce_offline import _validar_chave as validar_cancelamento
from app.nfe.epec import montar_evento as montar_epec
from app.nfe.eventos_rtc import montar_evento as montar_rtc
from app.nfe.regularizacao_offline import RegularizacaoInvalida
from app.nfe.regularizacao_offline import _validar_chave as validar_regularizacao

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE_NFE = "52261211222333000181550010000000011000000019"
CHAVE_NFCE = "52261211222333000181650010000000011000000011"
CNPJ = "11222333000181"


def _instante(texto: str | None) -> datetime:
    assert texto is not None
    return datetime.fromisoformat(texto)


def _assert_instante_atual(texto: str | None) -> None:
    instante = _instante(texto)
    assert instante.utcoffset() == timedelta(hours=-3)
    assert abs((instante.astimezone(UTC) - datetime.now(UTC)).total_seconds()) < 5


def test_epec_usa_instante_atual_com_offset_brasilia() -> None:
    evento = montar_epec(
        chave=CHAVE_NFE,
        cnpj=CNPJ,
        uf="GO",
        ie="1234567890",
        valor_nf="1500.00",
        dest_uf="SP",
        dest_cnpj="98765432000110",
        ambiente="2",
    )
    inf = evento.find(f"{{{NS}}}infEvento")
    assert inf is not None
    _assert_instante_atual(inf.findtext(f"{{{NS}}}dhEvento"))
    _assert_instante_atual(inf.findtext(f"{{{NS}}}detEvento/{{{NS}}}dhEmi"))


def test_evento_rtc_usa_instante_atual_com_offset_brasilia() -> None:
    evento = montar_rtc(tipo="112110", chave=CHAVE_NFE, cnpj=CNPJ, uf="GO", ambiente="2")
    inf = evento.find(f"{{{NS}}}infEvento")
    assert inf is not None
    _assert_instante_atual(inf.findtext(f"{{{NS}}}dhEvento"))


@pytest.mark.parametrize(
    ("validar", "erro"),
    [
        (validar_cancelamento, CancelamentoNfceInvalido),
        (validar_regularizacao, RegularizacaoInvalida),
    ],
)
def test_chave_modelo_55_nao_engole_erro_de_modelo(validar, erro) -> None:
    with pytest.raises(erro, match="não é NFC-e modelo 65"):
        validar(CHAVE_NFE)


def test_chave_comprimento_invalido_mantem_mensagem_de_formato() -> None:
    with pytest.raises(CancelamentoNfceInvalido, match="44 dígitos"):
        validar_cancelamento("1")
    with pytest.raises(RegularizacaoInvalida, match="44 dígitos"):
        validar_regularizacao("1")


def test_simulacao_fiscal_fica_bloqueada_em_producao_por_padrao(monkeypatch) -> None:
    monkeypatch.setattr(
        nfce, "get_settings", lambda: Settings(environment="production", master_encryption_key="x")
    )
    with pytest.raises(ErroDeCliente) as erro:
        nfce._exigir_simulacao_fiscal_habilitada()
    assert erro.value.codigo is CodigoErro.SIMULACAO_FISCAL_DESABILITADA
