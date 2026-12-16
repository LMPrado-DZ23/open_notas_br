"""Substituição nacional em produção, onde o leiaute 1.02 existe (ADR 0017), e a trava de produção.

Serviço direto, PostgreSQL real e dublê da SEFIN (o mesmo para a emissão e a substituição). A DPS substituta é
validada no XSD da versão em que sai; a chave da substituída tem de caber no `TSChaveNFSe` dessa versão.
"""

from __future__ import annotations

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.nfse import servico, substituicao
from app.nfse.adapter import SefinMockAdapter
from app.nfse.constants import NS_NFSE, VersaoLeiaute
from app.nfse.emissao_municipal import ROTA_ABRASF
from app.nfse.leiaute import versao_do_xml
from app.nfse.schemas import SubstituicaoIn
from lxml import etree
from sqlalchemy import func, select

from tests.test_nfse_leiaute_102 import _erros, _schema
from tests.test_nfse_leiaute_102_servico import _fatura, producao  # noqa: F401
from tests.test_nfse_substituicao_nacional import AGORA

N = f"{{{NS_NFSE}}}"
DADOS = SubstituicaoIn(
    valor="85.00",
    descricao="Corte de cabelo e barba",
    codigo_cancelamento="99",
    motivo="Descricao do servico estava incompleta",
)
CONF_101 = Settings(environment="test", nfse_adapter="mock", nfse_versao_leiaute_producao="1.01")
CONF_102 = Settings(environment="test", nfse_adapter="mock", nfse_versao_leiaute_producao="1.02")


@pytest.fixture(autouse=True)
def relogio(monkeypatch) -> None:
    monkeypatch.setattr(substituicao, "_agora", lambda: AGORA)


async def _emitida(sessao_db, tenant, sefin, conf: Settings, chave: str = "original-prod"):
    fatura = _fatura(tenant, chave)
    sessao_db.add(fatura)
    await sessao_db.flush()
    documento = await servico.emitir(sessao_db, tenant, fatura, adapter=sefin, settings=conf)
    await sessao_db.commit()
    return fatura, documento.chave


@pytest.mark.parametrize(
    ("emissao", "versao_original"),
    [(CONF_102, VersaoLeiaute.V1_02), (CONF_101, VersaoLeiaute.V1_01)],
)
async def test_substituta_sai_em_102_e_valida_no_xsd(
    sessao_db,
    producao,  # noqa: F811
    emissao,
    versao_original,
) -> None:
    sefin = SefinMockAdapter(AmbienteFiscal.PRODUCAO)
    original, chave_antiga = await _emitida(sessao_db, producao, sefin, emissao)
    assert versao_do_xml(sefin.chamadas[0][1]) is versao_original

    nova = await substituicao.substituir(
        sessao_db, producao, original, DADOS, chave="subst-prod-1", settings=CONF_102, adapter=sefin
    )
    await sessao_db.commit()

    dps = [d for nome, d in sefin.chamadas if nome == "emitir"][-1]
    assert versao_do_xml(dps) is VersaoLeiaute.V1_02
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    assert etree.fromstring(dps).findtext(f"{N}infDPS/{N}subst/{N}chSubstda") == chave_antiga
    assert nova.status is StatusFatura.AUTORIZADA
    await sessao_db.refresh(original)
    assert original.status is StatusFatura.CANCELADA


async def test_nota_102_nao_e_substituida_por_dps_101(sessao_db, producao) -> None:  # noqa: F811
    sefin = SefinMockAdapter(AmbienteFiscal.PRODUCAO)
    original, _ = await _emitida(sessao_db, producao, sefin, CONF_102)
    enviadas = len(sefin.chamadas)

    with pytest.raises(substituicao.SubstituicaoInvalida, match="TSChaveNFSe"):
        await substituicao.substituir(
            sessao_db,
            producao,
            original,
            DADOS,
            chave="subst-prod-2",
            settings=CONF_101,
            adapter=sefin,
        )
    assert len(sefin.chamadas) == enviadas


async def test_producao_desligada_recusa_antes_de_tudo(sessao_db, producao) -> None:  # noqa: F811
    sefin = SefinMockAdapter(AmbienteFiscal.PRODUCAO)
    original, _ = await _emitida(sessao_db, producao, sefin, CONF_102)
    producao.producao_modelos = []
    await sessao_db.commit()
    enviadas = len(sefin.chamadas)

    with pytest.raises(ErroDeCliente) as erro:
        await substituicao.substituir(
            sessao_db,
            producao,
            original,
            DADOS,
            chave="subst-prod-3",
            settings=CONF_102,
            adapter=sefin,
        )
    assert erro.value.codigo is CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO
    assert len(sefin.chamadas) == enviadas


async def test_nota_municipal_nunca_vira_dps_nacional(sessao_db, producao) -> None:  # noqa: F811
    """A rota separa a nota municipal antes; o serviço, chamado direto, também recusa antes da rede."""
    sefin = SefinMockAdapter(AmbienteFiscal.PRODUCAO)
    original, chave = await _emitida(sessao_db, producao, sefin, CONF_102)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    documento.resposta_bruta = {"rota": ROTA_ABRASF}
    await sessao_db.commit()
    enviadas = len(sefin.chamadas)

    with pytest.raises(substituicao.SubstituicaoInvalida, match="municipal"):
        await substituicao.substituir(
            sessao_db,
            producao,
            original,
            DADOS,
            chave="subst-prod-4",
            settings=CONF_102,
            adapter=sefin,
        )
    assert len(sefin.chamadas) == enviadas
    assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 1
