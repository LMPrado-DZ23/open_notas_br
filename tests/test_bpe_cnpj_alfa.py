"""CNPJ alfanumérico (NT Conjunta DF-e 2025.001 v1.00, p. 4: "BPe, BPe TM") no BP-e, no TM e no TA.

Aceito do pedido ao cancelamento: o `TCnpj` do pacote (`[A-Z0-9]{12}[0-9]{2}`), a chave de acesso com letras nas posições 7
a 20, a consulta pela chave em qualquer caixa e o evento assinado pelo CNPJ do XML. Antes da implantação do ambiente
(homologação 06/04/2026, produção 06/07/2026) o BP-e e o TM recusam com `CNPJ_ALFANUMERICO_NAO_ACEITO`, antes do número e do
certificado. O TA não está na lista da NT Conjunta e a NT do TA só traz o cálculo do dígito (§8.2): sem data a aplicar, aceita
(docs/DECISOES.md). Valores sintéticos (o exemplo da NT, `12ABC34501DE35`).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from app.bpe import servico
from app.bpe.variante import COMUM, TA, TM
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.invoice import FiscalDocument, NfeEvento
from sqlalchemy import func, select

from notasbr.cadastros import cnpj_valido
from notasbr.chave import chave_valida
from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_idempotencia import ROTA, VARIANTES, _contagens
from tests.test_bpe_rotas_v1 import _autorizador
from tests.test_bpe_variantes_rotas_v1 import _ret

EMITENTE = "12ABC34501DE35"
NA_ENTRADA = "12.abc.345/01de-35"
JUSTIFICATIVA = "passageiro desistiu da viagem"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db, cnpj=EMITENTE)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


def _corpo(var: str, cnpj: str = NA_ENTRADA, **extra) -> dict:
    base = (
        {
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        }
        if var == "bpe"
        else v.pedido(var)
    )
    base["emitente"] = {**base["emitente"], "CNPJ": cnpj}
    return {**base, **extra}


def test_o_exemplo_da_nt_e_um_cnpj_alfanumerico_valido() -> None:
    assert cnpj_valido(EMITENTE)


@VARIANTES
async def test_do_pedido_ao_cancelamento_com_cnpj_alfanumerico(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    enviados: list[dict] = []
    chaves: dict[str, str] = {}

    def recepcao(corpo: bytes) -> bytes:
        chaves["chave"] = c.chave_do_envio(corpo)
        return _ret(corpo)

    _autorizador(
        transporte_falso,
        recepcao=recepcao,
        consulta=lambda corpo: c.ret_cons_sit(chaves["chave"]),
        evento=lambda corpo: c.ret_evento(chaves["chave"]),
        enviados=enviados,
    )
    emitida = await cliente.post(
        f"{ROTA[var]}/emitir",
        json=_corpo(var),
        headers={**tenant["cabecalho"], **c.idem()},
    )

    assert emitida.status_code == 200 and emitida.json()["autorizado"] is True, emitida.text
    chave = emitida.json()["chave"]
    # Máscara e minúscula na entrada, forma canônica na saída; a chave leva as letras do CNPJ.
    assert chave[6:20] == EMITENTE and chave_valida(chave)
    sessao_db.expire_all()
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert f"<CNPJ>{EMITENTE}</CNPJ>" in documento.xml_assinado

    # Consulta e situação pela chave em minúscula (a forma canônica é a maiúscula).
    situacao = await cliente.get(f"{ROTA[var]}/{chave.lower()}", headers=tenant["cabecalho"])
    assert situacao.status_code == 200 and situacao.json()["chave"] == chave
    consultada = await cliente.post(
        f"{ROTA[var]}/{chave.lower()}/consultar", headers=tenant["cabecalho"]
    )
    assert consultada.status_code == 200 and consultada.json()["autorizado"] is True

    cancelada = await cliente.post(
        f"{ROTA[var]}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )
    assert cancelada.status_code == 200 and cancelada.json()["aceito"] is True, cancelada.text
    sessao_db.expire_all()
    assert (await sessao_db.scalar(select(func.count()).select_from(NfeEvento))) == 1
    # O evento é assinado pelo CNPJ do XML: o `CNPJ` do `infEvento` é o alfanumérico.
    assert any(
        f"<CNPJ>{EMITENTE}</CNPJ>".encode() in e["corpo"]
        for e in enviados
        if b"eventoBPe" in e["corpo"]
    )


@pytest.mark.parametrize("var", ["bpe", "tm"])
async def test_antes_da_implantacao_recusa_antes_de_numero_e_certificado(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var
) -> None:
    abertos: list[str] = []
    original = servico.certificado_do_emitente

    async def espia(*args, **kwargs):
        abertos.append("certificado")
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "certificado_do_emitente", espia)
    enviados: list[dict] = []
    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo), enviados=enviados)
    antes = await _contagens(sessao_db)

    # Homologação (tpAmb 2): a implantação é 06/04/2026.
    resposta = await cliente.post(
        f"{ROTA[var]}/emitir",
        json=_corpo(var, dhEmi="2026-03-30T10:00:00-03:00"),
        headers={**tenant["cabecalho"], **c.idem()},
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert "06/04/2026" in resposta.json()["detail"]
    assert abertos == [] and enviados == [] and await _contagens(sessao_db) == antes


@pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
async def test_o_cnpj_numerico_nunca_e_recusado_por_data(
    cliente, tenant, transporte_falso, var
) -> None:
    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo))
    corpo = _corpo(var, cnpj=c.CNPJ, dhEmi="2026-03-30T10:00:00-03:00")
    resposta = await cliente.post(
        f"{ROTA[var]}/emitir", json=corpo, headers={**tenant["cabecalho"], **c.idem()}
    )
    assert resposta.json().get("codigo") != "CNPJ_ALFANUMERICO_NAO_ACEITO"


@pytest.mark.parametrize(
    ("variante", "ambiente", "dia", "recusa"),
    [
        (COMUM, "2", date(2026, 4, 5), True),
        (COMUM, "2", date(2026, 4, 6), False),
        (COMUM, "1", date(2026, 7, 5), True),
        (COMUM, "1", date(2026, 7, 6), False),
        (TM, "1", date(2026, 7, 5), True),
        (TM, "1", date(2026, 7, 6), False),
        # O TA não está na lista da NT Conjunta e a NT do TA não traz cronograma: sem data a aplicar.
        (TA, "1", date(2026, 7, 5), False),
        (TA, "2", date(2026, 1, 1), False),
    ],
)
def test_vigencia_por_ambiente_e_variante(variante, ambiente, dia, recusa) -> None:
    quando = datetime(dia.year, dia.month, dia.day, 10, tzinfo=timezone(timedelta(hours=-3)))
    emitente = {"CNPJ": EMITENTE}
    documento = {"comp": [{"CNPJ": None}], "agencia": {"CNPJ": None}}
    chamada = lambda: servico.exigir_cnpjs_vigentes(  # noqa: E731
        emitente, documento, ambiente=ambiente, dh_emissao=quando, variante=variante
    )
    if recusa:
        with pytest.raises(ErroDeCliente) as erro:
            chamada()
        assert erro.value.codigo.value == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    else:
        chamada()


def test_o_cnpj_alfanumerico_de_qualquer_nivel_do_pedido_e_conferido() -> None:
    quando = __import__("datetime").datetime(
        2026, 4, 1, 10, tzinfo=__import__("datetime").timezone.utc
    )
    documento = {
        "infPassagem": {"comp": {"CNPJ": EMITENTE}},
        "outros": [{"CNPJ": "11222333000181"}],
    }
    with pytest.raises(ErroDeCliente):
        servico.exigir_cnpjs_vigentes(
            {"CNPJ": "11222333000181"}, documento, ambiente="2", dh_emissao=quando
        )
