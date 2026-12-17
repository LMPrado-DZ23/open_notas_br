"""Contingência e reconsulta da NFCom, NFAg, NFGás, NF3e, BP-e e DC-e sem trava durante a rede.

`POST /v1/contingencia/{chave}/transmitir` é a rota comum a todos os modelos: aqui se prova, com PostgreSQL real e
autorizador falso, que nestes seis ela também não segura linha nem trava enquanto espera, e que o envio sem desfecho é
consultado no serviço **do próprio modelo** antes de qualquer reenvio. O vigia fica sempre no modo estrito.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from sqlalchemy import text

from tests import bpe_comum, dce_comum, nf3e_comum
from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
from tests.dfe_servicos_comum import DOCUMENTOS, Doc
from tests.idempotencia_comum import com_chave
from tests.test_contingencia_rede_livre import (
    EM_VOO,
    _circuitos_limpos,
    _conferir_livre,
    _estrito,
    _transmitir,
    _vencer,
)
from tests.test_nf3e_rotas_v1 import _tenant
from tests.test_nfce_regularizacao_worker import _documento, _linha

__all__ = ["_circuitos_limpos", "_estrito"]

OFFLINE = {
    "tipo_emissao": "2",
    "contingencia": {
        "dh_cont": "2026-12-10T09:30:00-03:00",
        "justificativa": "Falha de comunicacao com o autorizador",
    },
}

CONTINGENCIA_BPE = {
    "dhCont": "2026-12-15T09:50:00-03:00",
    "xJust": "falha de comunicacao com a sefaz",
}


@dataclass
class Caso:
    """Um documento emitido off-line e o autorizador dele: `respostas` troca a recepção e a consulta."""

    chave: str
    tenant: dict[str, Any]
    respostas: dict[str, Callable[[], Any]]
    enviados: list[str]


def _caso_do_nucleo(doc: Doc):
    async def montar(cliente, sessao_db, app_teste) -> Caso:
        tenant = await doc.tenant(cliente, sessao_db)
        corpo = {**doc.corpo_v1(), "dhEmi": "2026-12-10T10:00:00-03:00", **OFFLINE}
        emitido = await cliente.post(
            f"/v1/{doc.slug}/emitir", json=corpo, headers=com_chave(tenant["cabecalho"])
        )
        assert emitido.status_code == 200, emitido.text
        chave = emitido.json()["chave"]
        caso = Caso(
            chave,
            tenant,
            {
                "recepcao": lambda: doc.ret_autorizacao(chave),
                "autorizado": lambda: doc.comum.ret_cons_sit(chave),
                "nao_consta": lambda: doc.comum.ret_cons_sit(
                    chave, cstat="217", com_protocolo=False
                ),
                "outra_chave": lambda: doc.comum.ret_cons_sit("4" * 44),
            },
            [],
        )
        _ligar(app_teste, caso, f"consSit{doc.perfil.radical}".encode())
        return caso

    return montar


async def _caso_da_nf3e(cliente, sessao_db, app_teste) -> Caso:
    sessao_db.add_all(nf3e_comum.endpoints())
    await sessao_db.commit()
    tenant = await _tenant(cliente, sessao_db, "nf3e-rede-livre")
    emitido = await cliente.post(
        "/v1/nf3e/emitir",
        json={**nf3e_comum.pedido(), **OFFLINE},
        headers=com_chave(tenant["cabecalho"]),
    )
    assert emitido.status_code == 201, emitido.text
    chave = emitido.json()["chave"]
    caso = Caso(
        chave,
        tenant,
        {
            "recepcao": lambda: nf3e_comum.ret_nf3e(chave),
            "autorizado": lambda: nf3e_comum.ret_cons_sit(chave),
            "nao_consta": lambda: nf3e_comum.ret_cons_sit(chave, "217", com_protocolo=False),
            "outra_chave": lambda: nf3e_comum.ret_cons_sit("4" * 44),
        },
        [],
    )
    _ligar(app_teste, caso, b"consSitNF3e")
    return caso


def _ligar(app_teste, caso: Caso, marca_da_consulta: bytes) -> None:
    class Autorizador:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            servico = "consulta" if marca_da_consulta in corpo else "recepcao"
            caso.enviados.append(servico)
            resposta = caso.respostas[servico]()
            return await resposta if asyncio.iscoroutine(resposta) else resposta

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Autorizador()


async def _caso_do_bpe(cliente, sessao_db, app_teste) -> Caso:
    tenant = await bpe_comum.tenant_bpe(cliente, sessao_db)
    await bpe_comum.cadastrar_endpoints(sessao_db)
    emitido = await cliente.post(
        "/v1/bpe/emitir",
        json={
            "serie": 1,
            "dhEmi": bpe_comum.MOMENTO.isoformat(),
            "emitente": bpe_comum.emitente(),
            "documento": bpe_comum.documento(),
            "contingencia": CONTINGENCIA_BPE,
        },
        headers={**tenant["cabecalho"], **bpe_comum.idem(None)},
    )
    assert emitido.status_code == 200, emitido.text
    chave = emitido.json()["chave"]
    caso = Caso(
        chave,
        tenant,
        {
            "recepcao": lambda: bpe_comum.ret_bpe(chave),
            "autorizado": lambda: bpe_comum.ret_cons_sit(chave),
            "nao_consta": lambda: bpe_comum.ret_cons_sit(chave, cstat="217", com_protocolo=False),
            "outra_chave": lambda: bpe_comum.ret_cons_sit("4" * 44),
        },
        [],
    )
    _ligar(app_teste, caso, b"consSitBPe")
    return caso


async def _caso_da_dce(cliente, sessao_db, app_teste) -> Caso:
    tenant = await dce_comum.tenant_dce(cliente, sessao_db)
    emitido = await cliente.post(
        "/v1/dce/emitir",
        json={
            "serie": 1,
            "emissor": dce_comum.emissor(),
            "documento": dce_comum.documento(),
            "contingencia_offline": True,
        },
        headers=dce_comum.com_idempotencia(tenant["cabecalho"]),
    )
    assert emitido.status_code == 200, emitido.text
    chave = emitido.json()["chave"]
    caso = Caso(
        chave,
        tenant,
        {
            "recepcao": lambda: dce_comum.ret_dce(chave),
            "autorizado": lambda: dce_comum.ret_cons_sit(chave),
            "nao_consta": lambda: dce_comum.ret_cons_sit(chave, cstat="217", com_protocolo=False),
            "outra_chave": lambda: dce_comum.ret_cons_sit(dce_comum.outra_chave(chave)),
        },
        [],
    )
    _ligar(app_teste, caso, b"consSitDCe")
    return caso


MODELOS = {
    **{doc.perfil.modelo: _caso_do_nucleo(doc) for doc in DOCUMENTOS},
    "66": _caso_da_nf3e,
    "63": _caso_do_bpe,
    "99": _caso_da_dce,
}


@pytest.fixture(params=MODELOS)
async def caso(request, cliente, sessao_db, app_teste) -> Caso:
    return await MODELOS[request.param](cliente, sessao_db, app_teste)


async def test_nada_travado_e_a_repeticao_simultanea_nao_reenvia(cliente, caso) -> None:
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    autorizar = caso.respostas["recepcao"]

    async def parar() -> bytes:
        na_rede.set()
        await liberar.wait()
        return autorizar()

    caso.respostas["recepcao"] = parar
    primeira = asyncio.create_task(_transmitir(cliente, caso.tenant, caso.chave))
    await asyncio.wait_for(na_rede.wait(), 60)
    try:
        await _conferir_livre(caso.chave)
        em_voo = await _linha(caso.chave)
        assert (em_voo.status, em_voo.ultimo_motivo) == ("sem_confirmacao", EM_VOO)
        segunda = await asyncio.wait_for(_transmitir(cliente, caso.tenant, caso.chave), 60)
    finally:
        liberar.set()
    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    resposta = await primeira
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    assert caso.enviados == ["recepcao"]


@pytest.mark.parametrize("consulta", ["autorizado", "nao_consta", "outra_chave"])
async def test_queda_consulta_no_proprio_modelo_antes_de_reenviar(consulta, cliente, caso) -> None:
    autorizar = caso.respostas["recepcao"]

    async def cair() -> bytes:
        raise QuedaDoProcesso()

    caso.respostas["recepcao"] = cair
    await derrubada(_transmitir(cliente, caso.tenant, caso.chave))
    await _vencer(caso.chave)
    caso.enviados.clear()
    caso.respostas |= {"recepcao": autorizar, "consulta": caso.respostas[consulta]}

    resposta = await _transmitir(cliente, caso.tenant, caso.chave)

    linha, documento = await _linha(caso.chave), await _documento(caso.chave)
    if consulta == "outra_chave":
        assert resposta.status_code == 504, resposta.text
        assert caso.enviados == ["consulta"]
        assert (linha.status, documento.xml_autorizado) == ("sem_confirmacao", None)
        return
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    assert resposta.json()["ja_autorizado"] is (consulta == "autorizado")
    assert caso.enviados == (["consulta"] if consulta == "autorizado" else ["consulta", "recepcao"])
    assert documento.xml_autorizado
    assert (linha.status, linha.proxima_tentativa) == ("autorizada", None)


@pytest.mark.parametrize("caso", ["66"], indirect=True)
async def test_consulta_da_nf3e_fora_do_leiaute_nao_reenvia(cliente, caso) -> None:
    """O retorno que o XSD recusa não diz nada sobre a nota: 504, e nada sai."""

    async def cair() -> bytes:
        raise QuedaDoProcesso()

    autorizado = caso.respostas["autorizado"]
    caso.respostas["recepcao"] = cair
    await derrubada(_transmitir(cliente, caso.tenant, caso.chave))
    await _vencer(caso.chave)
    caso.enviados.clear()
    caso.respostas["consulta"] = lambda: autorizado().replace(b"<cStat>", b"<cStat>9", 1)

    resposta = await _transmitir(cliente, caso.tenant, caso.chave)

    assert resposta.status_code == 504, resposta.text
    assert caso.enviados == ["consulta"]


@pytest.mark.parametrize("doc", DOCUMENTOS, ids=lambda doc: doc.slug)
async def test_reconsulta_do_v2_solta_a_referencia_na_rede_e_a_retoma_para_gravar(
    doc, cliente, sessao_db, transporte_falso, monkeypatch
) -> None:
    """O vigia estrito reprova a trava na mão durante a consulta; na hora de gravar ela está de volta."""
    # Importado com o app já montado: o módulo e as rotas dele se importam um ao outro.
    from app.dfe_servicos import v2 as nucleo_v2

    travas_ao_gravar: list[int] = []

    async def conferir(db, registro) -> bool:
        consulta = (
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        )
        travas_ao_gravar.append(await db.scalar(text(consulta)))
        return await nucleo_v2_fechado(db, registro)

    nucleo_v2_fechado = nucleo_v2.fechado_por_outra_requisicao
    tenant = await doc.tenant(cliente, sessao_db)
    chaves: list[str] = []

    def receber(corpo: bytes) -> bytes:
        chaves.append(doc.comum.chave_do_envio(corpo))
        return doc.autoriza(corpo)

    doc.autorizador(
        transporte_falso, recepcao=receber, consulta=lambda _c: doc.comum.ret_cons_sit(chaves[0])
    )
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitida = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    assert emitida.status_code == 201, emitida.text

    monkeypatch.setattr(nucleo_v2, "fechado_por_outra_requisicao", conferir)
    resposta = await cliente.post(
        f"{rota}/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    assert travas_ao_gravar == [1]
