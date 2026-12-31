"""A chave revogada e a importação em lote ao lado do que trava a numeração: contingência e inutilização. PostgreSQL real,
autorizador dublê.

A revogação trava a empresa, a credencial e a trilha; a contingência e a inutilização, o contador, as linhas da nota e a
trilha. Ninguém pode esperar pelo outro nas duas pontas, e o corte não apaga o desfecho da nota que já está na rede.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.consumidores import service as consumidores
from app.core import auditoria_cadeia
from app.db.empresa_travada import travar_empresa
from app.db.models.auditoria import AuditoriaEvento
from app.db.session import obter_sessionmaker
from app.tenants import chaves, revogacao
from app.tenants import service as tenants
from sqlalchemy import select

from tests.contingencia_v2_comum import cai, corpo_em_contingencia, emitir, epec, rodar_worker
from tests.contrato_v2_nfse_comum import MUNICIPIO
from tests.importacao_comum import confirmar, nota, previa, worker
from tests.ordem_das_travas_comum import com_o_outro_esperando, gravador
from tests.test_contrato_v2_nfse import sefin
from tests.test_inutilizacao_emissao_corrida import SERIE, cena
from tests.test_nfe_autorizada_com_alerta import sefaz
from tests.test_venda_ordem_das_travas import CAMINHOS, _agir, _recusada_em_contingencia

__all__ = ["cena", "gravador", "sefaz", "sefin"]


def _pega_a_trilha(texto: str) -> bool:
    return "from auditoria_cadeias" in texto and "for update" in texto


def _empresa(cena) -> uuid.UUID:
    return uuid.UUID(cena.tenant["tenant"]["id"])


async def _com_chave_adicional(cena) -> uuid.UUID:
    """Quem age passa a ser uma chave adicional, que se revoga sozinha."""
    async with obter_sessionmaker()() as sessao:
        chave, valor = await chaves.criar(
            sessao,
            _empresa(cena),
            nome="loja",
            escopos=["leitura", "emissao"],
            expira_em=None,
            ator="teste",
        )
        await sessao.commit()
        cena.tenant = {**cena.tenant, "cabecalho": {"X-API-Key": valor}}
        return chave.id


async def _revogar_chave(cena, chave_id: uuid.UUID) -> None:
    async with obter_sessionmaker()() as sessao:
        await chaves.revogar(sessao, _empresa(cena), chave_id, ator="teste")
        await sessao.commit()


async def _revogar_acesso(cena, _chave_id: uuid.UUID) -> None:
    """Como a rota da plataforma: corta, confirma e registra à parte."""
    async with obter_sessionmaker()() as sessao:
        await consumidores.revogar_acesso(
            sessao, _empresa(cena), ator="operador", encerrar_vinculos=False
        )
        await sessao.commit()
    assert await revogacao.registrar_a_parte(_empresa(cena))


async def _trocar_a_principal(cena, _chave_id: uuid.UUID) -> None:
    async with obter_sessionmaker()() as sessao:
        await tenants.emitir_chave(
            sessao, _empresa(cena), ator="operador", dias_validade=None, escopos=["leitura"]
        )
        await sessao.commit()


CORTES = {"chave": _revogar_chave, "acesso": _revogar_acesso}
ACOES = {
    "chave": "tenant.chave.revogar",
    "acesso": "tenant.revogar_chave",
    "troca": "tenant.emitir_chave",
}
MUDANCAS = {**CORTES, "troca": _trocar_a_principal}


async def _conferir(cena, gravador, *acoes: str) -> None:
    """Nenhuma trava fora da ordem, a cadeia da trilha inteira e as ações nela."""
    gravador.conferir_com_a_nfse()
    async with obter_sessionmaker()() as sessao:
        registradas = await sessao.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.tenant_id == _empresa(cena))
        )
        assert set(acoes) <= set(registradas)
        assert (await auditoria_cadeia.verificar(sessao, cadeia_id=_empresa(cena))).integra


@pytest.mark.parametrize("corte", CORTES)
@pytest.mark.parametrize(("tp_emis", "caminho"), CAMINHOS)
async def test_a_chave_revogada_com_a_nota_na_rede_nao_perde_o_desfecho(
    cena, gravador, tp_emis, caminho, corte
) -> None:
    """A nota em contingência já saiu: o corte vale para o pedido seguinte, e o desfecho dela é gravado."""
    chave_id = await _com_chave_adicional(cena)
    _, b, chave = await _recusada_em_contingencia(cena, tp_emis)
    gravador.transacoes.clear()
    na_rede = await cena.segurar("emissao", _agir(cena, caminho, b, chave))
    await asyncio.wait_for(CORTES[corte](cena, chave_id), 30)
    cena.liberar.set()
    feita = await asyncio.wait_for(na_rede, 30)
    assert feita.status_code == 200, feita.text
    assert (await _agir(cena, caminho, b, chave)).status_code == 401
    gravador.conferir_o_contador()
    await _conferir(cena, gravador, ACOES[corte])


@pytest.mark.parametrize("corte", CORTES)
@pytest.mark.parametrize(("tp_emis", "caminho"), CAMINHOS)
async def test_o_corte_por_confirmar_nao_segura_a_nota_em_contingencia(
    cena, tp_emis, caminho, corte
) -> None:
    """A empresa travada pela revogação ainda aberta: a nota grava o documento, o desfecho e a trilha sem esperar por ela."""
    chave_id = await _com_chave_adicional(cena)
    _, b, chave = await _recusada_em_contingencia(cena, tp_emis)
    async with obter_sessionmaker()() as sessao:
        await travar_empresa(sessao, _empresa(cena))
        feita = await asyncio.wait_for(_agir(cena, caminho, b, chave), 30)
        assert feita.status_code == 200, feita.text
        await sessao.commit()
    await CORTES[corte](cena, chave_id)
    assert (await _agir(cena, caminho, b, chave)).status_code == 401


@pytest.mark.parametrize("corte", MUDANCAS)
@pytest.mark.parametrize(("tp_emis", "caminho"), CAMINHOS)
async def test_a_revogacao_espera_a_trilha_da_contingencia_e_as_duas_terminam(
    cena, gravador, tp_emis, caminho, corte
) -> None:
    """A regularização tem a trilha na mão, e a revogação ou a troca da principal, a empresa: a trilha ainda vai pedir a empresa pela chave
    estrangeira, e uma trava mais forte nela derrubaria uma das duas."""
    chave_id = await _com_chave_adicional(cena)
    _, b, chave = await _recusada_em_contingencia(cena, tp_emis)
    gravador.transacoes.clear()
    feita, _ = await com_o_outro_esperando(
        _agir(cena, caminho, b, chave), _pega_a_trilha, lambda: MUDANCAS[corte](cena, chave_id)
    )
    assert feita.status_code == 200, feita.text
    await _conferir(cena, gravador, ACOES[corte])


@pytest.mark.parametrize("tp_emis", ["4", "5"])
async def test_o_worker_transmite_a_nota_da_empresa_com_o_acesso_revogado(
    cena, gravador, tp_emis
) -> None:
    """A nota em contingência tem prazo legal: o corte chega com o worker na rede, e ela termina autorizada."""
    if tp_emis == "4":
        cena.sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", tp_emis, serie=SERIE)
    feita = await emitir(cena.cliente, cena.tenant, "nfe", corpo)
    # O EPEC sem resposta fica para o worker repetir.
    assert feita.status_code == (504 if tp_emis == "4" else 201), feita.text
    cena.sefaz.evento = epec()
    gravador.transacoes.clear()
    na_rede = await cena.segurar("emissao", rodar_worker(cena))
    await asyncio.wait_for(_revogar_acesso(cena, uuid.uuid4()), 30)
    cena.liberar.set()
    contagem = await asyncio.wait_for(na_rede, 60)
    assert contagem["falhas"] == contagem["bloqueadas"] == 0, contagem
    await _conferir(cena, gravador, "tenant.revogar_chave")


async def _importacao(cena) -> tuple[dict[str, Any], dict[str, Any]]:
    """A prévia de uma importação da mesma empresa que inutiliza."""
    quem = {"cab": cena.tenant["cabecalho"]}
    config = await cena.cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": True,
            "regime_tributario": 1,
            "municipio_ibge": MUNICIPIO,
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=quem["cab"],
    )
    assert config.status_code == 200, config.text
    return quem, await previa(cena.cliente, quem, nota(), nota())


async def _importar(cena, quem: dict[str, Any], uma: dict[str, Any]) -> int:
    confirmada = await confirmar(cena.cliente, quem, uma)
    assert confirmada.status_code == 202, confirmada.text
    return await worker()


@pytest.mark.parametrize("primeiro", ["inutilizacao", "importacao"])
@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_importacao_e_a_inutilizacao_ao_mesmo_tempo_nao_se_travam(
    cena, gravador, sefin, versao, primeiro
) -> None:
    """Quem chega primeiro tem a trilha na mão, e o outro espera por ela."""
    quem, uma = await _importacao(cena)
    gravador.transacoes.clear()
    lados = {
        "inutilizacao": lambda: cena.inutilizar(versao),
        "importacao": lambda: _importar(cena, quem, uma),
    }
    segundo = next(nome for nome in lados if nome != primeiro)
    feitos = await com_o_outro_esperando(lados[primeiro](), _pega_a_trilha, lados[segundo])
    por_nome = dict(zip((primeiro, segundo), feitos, strict=True))
    assert por_nome["inutilizacao"].status_code in (200, 201), por_nome["inutilizacao"].text
    assert por_nome["importacao"] == 2 and sefin.chamadas["emitir"] == 2
    assert await cena.reservas() == [("1", "2", "102")]
    await _conferir(cena, gravador, "importacao.confirmar", "importacao.concluir")


async def test_a_importacao_inteira_com_a_inutilizacao_na_rede(cena, gravador, sefin) -> None:
    quem, uma = await _importacao(cena)
    na_rede = await cena.segurar("inutilizacao", cena.inutilizar("v2"))
    assert await asyncio.wait_for(_importar(cena, quem, uma), 60) == 2
    cena.liberar.set()
    assert (await asyncio.wait_for(na_rede, 30)).status_code in (200, 201)
    assert await cena.reservas() == [("1", "2", "102")]
    await _conferir(cena, gravador, "importacao.concluir")
