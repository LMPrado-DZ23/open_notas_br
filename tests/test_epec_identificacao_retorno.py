"""Retorno do EPEC só prova o desfecho **deste** EPEC com lote 128 e chave, tipo, sequência e ambiente iguais.

`chNFe`, `tpEvento` e `nSeqEvento` são opcionais em `retEvento/infEvento` nos dois XSD (leiauteEPEC_v1.00 da NF-e e
retEventoEPEC_v0.01 da NFC-e). Faltando ou divergindo, o 136/573 da NF-e e o 136/485 da NFC-e não registram nem
recusam: a linha fica pendente, sem protocolo, a confirmar pela consulta. Cada campo ausente e cada campo trocado,
pela rota de emissão (`/v1/nfe/emitir` e `/v1/nfce/emitir`), com transporte simulado.
"""

from __future__ import annotations

import re

import pytest
from app.db.models.contingencia import DocumentoContingencia
from sqlalchemy import select

from tests.nfe_comum import retorno_evento
from tests.test_contingencia_nfe import URL_AN, _cab, _pedido, endpoints  # noqa: F401
from tests.test_nfce_epec_sp import URL_EPEC, _emitir, fonte_resolvida  # noqa: F401

CHAVE_DE_OUTRA = "35261211222333000181650010000000991400000009"
CASOS = [
    ("lote", {"cStat_lote": "999"}, "lote não processado"),
    ("sem chNFe", {"omitir": "chNFe"}, "chNFe ausente"),
    ("sem tpEvento", {"omitir": "tpEvento"}, "tpEvento ausente"),
    ("sem nSeqEvento", {"omitir": "nSeqEvento"}, "nSeqEvento ausente"),
    ("sem tpAmb", {"omitir": "tpAmb"}, "tpAmb ausente"),
    ("outra chave", {"chNFe": CHAVE_DE_OUTRA}, "chNFe do retorno"),
    ("outro tipo", {"tpEvento": "110111"}, "tpEvento do retorno"),
    ("outra sequencia", {"nSeqEvento": "2"}, "nSeqEvento do retorno"),
    ("outro ambiente", {"tpAmb": "1"}, "tpAmb do retorno"),
]


def _resposta(cstat: str, mudar: dict):
    """`retEnvEvento` completo e certo, com um campo tirado ou trocado."""

    async def responde(*, url, corpo, timeout_s):
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo).group(1).decode()  # type: ignore[union-attr]
        bruto = retorno_evento(
            chave=chave,
            tipo="110140",
            cstat=cstat,
            protocolo="535260000000077",
            cstat_lote=mudar.get("cStat_lote", "128"),
        ).decode()
        inf = re.search(r"<retEvento.*?</retEvento>", bruto, re.S).group(0)  # type: ignore[union-attr]
        novo = inf
        for campo in ("chNFe", "tpEvento", "nSeqEvento", "tpAmb"):
            if mudar.get("omitir") == campo:
                novo = re.sub(rf"<{campo}>[^<]*</{campo}>", "", novo, count=1)
            elif campo in mudar:
                novo = re.sub(
                    rf"<{campo}>[^<]*</{campo}>",
                    f"<{campo}>{mudar[campo]}</{campo}>",
                    novo,
                    count=1,
                )
        return bruto.replace(inf, novo).encode()

    return responde


async def _linha(sessao_db) -> DocumentoContingencia:
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).execution_options(populate_existing=True)
    )
    assert linha is not None
    return linha


def _a_confirmar(linha: DocumentoContingencia, trecho: str) -> None:
    assert linha.status == "pendente", linha.status
    assert linha.epec_protocolo is None and linha.epec_registrado_em is None
    assert "a confirmar" in (linha.epec_motivo or "") and trecho in (linha.epec_motivo or "")


@pytest.mark.parametrize("cstat", ["136", "485"])
@pytest.mark.parametrize(("nome", "mudar", "trecho"), CASOS, ids=[c[0] for c in CASOS])
async def test_nfce_retorno_que_nao_identifica_o_epec_fica_a_confirmar(
    cstat,
    nome,
    mudar,
    trecho,
    cliente,
    tenant_pronto,
    transporte_falso,
    sessao_db,
    fonte_resolvida,  # noqa: F811
) -> None:
    responde = _resposta(cstat, mudar)

    async def sefaz(*, url, corpo, timeout_s):
        assert url == URL_EPEC
        return await responde(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = sefaz
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 201, resposta.text
    _a_confirmar(await _linha(sessao_db), trecho)
    danfe = await cliente.get(
        f"/v1/contingencia/{resposta.json()['chave']}/representacao",
        headers=tenant_pronto["cabecalho"],
    )
    assert danfe.status_code == 409, "sem prova do EPEC não há DANFE de contingência"


@pytest.mark.parametrize("cstat", ["136", "573"])
@pytest.mark.parametrize(("nome", "mudar", "trecho"), CASOS, ids=[c[0] for c in CASOS])
async def test_nfe_retorno_que_nao_identifica_o_epec_fica_a_confirmar(
    cstat,
    nome,
    mudar,
    trecho,
    cliente,
    tenant_pronto,
    endpoints,  # noqa: F811
    transporte_falso,
    sessao_db,
) -> None:
    responde = _resposta(cstat, mudar)

    async def an(*, url, corpo, timeout_s):
        assert url == URL_AN
        return await responde(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = an
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, f"ident-{nome}-{cstat}")
    )
    assert resposta.status_code == 201, resposta.text
    _a_confirmar(await _linha(sessao_db), trecho)


@pytest.mark.parametrize("cstat", ["136", "573"])
async def test_nfe_retorno_completo_e_certo_registra(
    cstat,
    cliente,
    tenant_pronto,
    endpoints,  # noqa: F811
    transporte_falso,
    sessao_db,
) -> None:
    """Controle da NF-e: o mesmo construtor sem mudança nenhuma registra (o teste não passa por acidente)."""
    transporte_falso["impl"] = _resposta(cstat, {})
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, f"ident-ok-{cstat}")
    )
    assert resposta.status_code == 201, resposta.text
    linha = await _linha(sessao_db)
    assert linha.epec_protocolo == "535260000000077" and linha.status == "pendente"
    assert linha.epec_registrado_em is not None


@pytest.mark.parametrize("cstat", ["136", "485"])
async def test_nfce_retorno_completo_e_certo_registra_ou_aceita_a_duplicidade(
    cstat,
    cliente,
    tenant_pronto,
    transporte_falso,
    sessao_db,
    fonte_resolvida,  # noqa: F811
) -> None:
    """Controle da NFC-e: 136 completo registra com protocolo e data; 485 (duplicidade) fica pendente sem recusa."""
    responde = _resposta(cstat, {})

    async def sefaz(*, url, corpo, timeout_s):
        assert url == URL_EPEC
        return await responde(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = sefaz
    resposta = await _emitir(cliente, tenant_pronto, f"ident-ok-nfce-{cstat}")
    assert resposta.status_code == 201, resposta.text
    linha = await _linha(sessao_db)
    assert linha.status == "pendente" and linha.epec_cstat == cstat
    if cstat == "136":
        assert linha.epec_protocolo == "535260000000077"
        assert linha.epec_registrado_em is not None
    else:
        # A resposta de duplicidade não traz o protocolo do EPEC já registrado: nada é inventado, nem recusado.
        assert linha.epec_protocolo is None and linha.epec_registrado_em is None
        assert "já tem EPEC para esta numeração" in (linha.epec_motivo or "")
        assert "a confirmar" not in (linha.epec_motivo or "")
