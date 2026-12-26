"""Eventos da reforma e manifestação do destinatário: retorno que não fala do evento enviado não é gravado.

A conferência é a de `tests/test_prova_do_evento.py`. Estes dois fluxos ficam em arquivo próprio porque ainda seguram a trava da
chave durante a rede, e lá o vigia é sempre estrito.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.core.retorno_de_evento import MARCA
from app.db.models.invoice import NfeEventoRTC, NfeManifestacao
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests import eventos_rtc_comum as rtc
from tests import test_nfe_manifestacao_rota as manifestacao
from tests.test_nfe_eventos_rtc_rota import _svrs_cadastrada, transporte_rtc
from tests.test_nfe_manifestacao_rota import transporte_manifestacao

__all__ = ["_svrs_cadastrada", "transporte_manifestacao", "transporte_rtc"]

OUTRA = "52261211222333000181550010000000021000000021"


def _trocar(xml: bytes, de: bytes, para: bytes) -> bytes:
    assert xml.count(de) == 1, "o retorno sintético mudou"
    return xml.replace(de, para)


DIVERGENCIAS_DO_LOTE = {
    "chave": (rtc.CHAVE.encode(), OUTRA.encode()),
    "sequencia": (b"<nSeqEvento>1<", b"<nSeqEvento>7<"),
    "ambiente": (b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<"),
    "tipo": (b"<tpEvento>", b"<tpEvento>9"),
    "sem-protocolo": (b"<nProt>", b"<nProt>x"),
    "dois-eventos": (
        b"</retEvento>",
        b'</retEvento><retEvento versao="1.00"><infEvento/></retEvento>',
    ),
}


async def _gravados(modelo: type) -> list[Any]:
    async with obter_sessionmaker()() as sessao:
        return list(await sessao.scalars(select(modelo)))


@pytest.mark.parametrize("cstat", ["135", "573"])
@pytest.mark.parametrize("divergencia", DIVERGENCIAS_DO_LOTE)
async def test_evento_da_reforma_de_outro_nao_e_gravado(
    divergencia, cstat, cliente, tenant_pronto, transporte_rtc
) -> None:
    transporte_rtc["resposta"] = _trocar(
        rtc.retorno_evento(cstat=cstat), *DIVERGENCIAS_DO_LOTE[divergencia]
    )
    resposta = await cliente.post(
        f"/v1/nfe/{rtc.CHAVE}/eventos-rtc",
        json={"tipo": "112110", "ind_quitacao": "1"},
        headers=tenant_pronto["cabecalho"],
    )
    if (cstat, divergencia) == ("573", "sem-protocolo"):
        # A duplicidade não traz protocolo, e ele não é exigido nela.
        assert resposta.status_code == 200, resposta.text
        return
    assert resposta.status_code == 504, resposta.text
    assert await _gravados(NfeEventoRTC) == []


@pytest.mark.usefixtures("endpoint_an_manifestacao")
@pytest.mark.parametrize("divergencia", sorted(set(DIVERGENCIAS_DO_LOTE) - {"tipo"}))
async def test_manifestacao_de_outro_nao_e_gravada(
    divergencia, cliente, tenant_pronto, transporte_manifestacao
) -> None:
    transporte_manifestacao["resposta"] = _trocar(
        manifestacao.retorno_evento(), *DIVERGENCIAS_DO_LOTE[divergencia]
    )
    resposta = await cliente.post(
        f"/v1/nfe/{manifestacao.CHAVE}/manifestar",
        json={"tipo": "210210"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 504, resposta.text
    # Só a intenção, com o retorno bruto e sem desfecho: não é aceite, e o mesmo pedido a retoma.
    [intencao] = await _gravados(NfeManifestacao)
    assert (intencao.cstat, intencao.protocolo, intencao.proc_evento) == (None, None, None)
    assert intencao.motivo.startswith(MARCA) and intencao.reservado_ate is None
