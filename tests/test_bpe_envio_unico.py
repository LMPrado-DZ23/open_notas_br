"""Envio único e nada travado durante a rede (BP-e, TM e TA).

- **Emissão:** o documento é gravado e commitado antes da rede, já marcado "em voo" (`SEM_CONF`): quem olha (ou
  consulta) durante o envio, ou depois de uma queda do processo, vê um desfecho incerto, nunca uma rejeição que não
  houve. Duas requisições `/v2` iguais enviam uma vez.
- **Evento:** a tentativa é reservada (`reservado_ate`) sob a trava e a trava é solta antes da rede
  (`app.core.retorno_de_evento`). Duas requisições iguais enviam uma; outro evento do mesmo bilhete em voo espera; a
  reserva vence se o processo cair e o MESMO evento é reenviado com os mesmos bytes; a resposta tardia da tentativa
  antiga não sobrescreve o desfecho já gravado.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from app.core import retorno_de_evento
from app.db.models.invoice import FiscalDocument, NfeEvento
from sqlalchemy import select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_rotas_v1 import JUSTIFICATIVA, _autorizado, _autorizador
from tests.test_bpe_variantes_rotas_v1 import _autorizado as _autorizado_variante
from tests.test_bpe_variantes_v2 import _emitir as _emitir_v2
from tests.test_bpe_variantes_v2 import pedido as pedido_v2

NS = f"{{{c.NS}}}"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


async def _cancelar(cliente, tenant, rota: str, chave: str):
    return await cliente.post(
        f"{rota}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )


class _Rede:
    """Autorizador falso em que a primeira chamada de evento espera ser liberada (a rede está no ar)."""

    def __init__(self, chave: str) -> None:
        self.chave = chave
        self.corpos: list[bytes] = []
        self.iniciou = asyncio.Event()
        self.liberar = asyncio.Event()

    def responder(self, corpo: bytes) -> bytes:
        inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
        return c.ret_evento(
            self.chave,
            tpEvento=inf.findtext(f"{NS}tpEvento"),
            nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
        )

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"eventoBPe" not in corpo:
            raise AssertionError("só o evento passa por aqui")
        self.corpos.append(corpo)
        if len(self.corpos) == 1:
            self.iniciou.set()
            await self.liberar.wait()
        return self.responder(corpo)


@pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
async def test_duas_requisicoes_iguais_de_evento_enviam_uma_vez(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    rota = {"bpe": "/v1/bpe", "tm": "/v1/bpe-tm", "ta": "/v1/bpe-ta"}[var]
    if var == "bpe":
        chave = await _autorizado(cliente, tenant, transporte_falso)
    else:
        chave = await _autorizado_variante(cliente, tenant, transporte_falso, var)
    rede = _Rede(chave)
    transporte_falso["impl"] = rede.enviar

    primeira = asyncio.create_task(_cancelar(cliente, tenant, rota, chave))
    await rede.iniciou.wait()
    # A trava não segura a rede: a segunda chega com a primeira no ar, e é recusada sem enviar.
    segunda = await _cancelar(cliente, tenant, rota, chave)
    assert segunda.status_code == 409 and segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert len(rede.corpos) == 1
    rede.liberar.set()
    resposta = await primeira

    assert resposta.status_code == 200 and resposta.json()["aceito"] is True, resposta.text
    assert len(rede.corpos) == 1
    sessao_db.expire_all()
    linha = (await sessao_db.scalars(select(NfeEvento))).one()
    assert linha.cstat == "135" and linha.proc_evento is not None
    # Repetida depois do desfecho, devolve o gravado sem enviar.
    repetida = await _cancelar(cliente, tenant, rota, chave)
    assert repetida.status_code == 200 and repetida.json()["duplicado"] is True
    assert len(rede.corpos) == 1


async def test_reserva_vencida_reenvia_os_mesmos_bytes_e_a_resposta_tardia_nao_sobrescreve(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch
) -> None:
    chave = await _autorizado(cliente, tenant, transporte_falso)
    relogio = {"desvio": timedelta(0)}
    real = retorno_de_evento.agora
    monkeypatch.setattr(retorno_de_evento, "agora", lambda: real() + relogio["desvio"])
    rede = _Rede(chave)
    transporte_falso["impl"] = rede.enviar

    primeira = asyncio.create_task(_cancelar(cliente, tenant, "/v1/bpe", chave))
    await rede.iniciou.wait()
    # O processo da primeira "caiu": o prazo da reserva passa e a mesma requisição pode ser refeita.
    relogio["desvio"] = retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)
    segunda = await _cancelar(cliente, tenant, "/v1/bpe", chave)
    assert segunda.status_code == 200 and segunda.json()["aceito"] is True, segunda.text
    assert len(rede.corpos) == 2 and rede.corpos[0] == rede.corpos[1]

    rede.liberar.set()
    tardia = await primeira
    # A resposta que chegou depois não troca o desfecho que a segunda gravou.
    assert tardia.status_code == 409 and tardia.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    sessao_db.expire_all()
    linhas = (await sessao_db.scalars(select(NfeEvento))).all()
    assert len(linhas) == 1 and linhas[0].cstat == "135" and linhas[0].proc_evento is not None


async def test_outro_evento_do_bilhete_em_voo_espera(cliente, tenant, transporte_falso) -> None:
    chave = await _autorizado(cliente, tenant, transporte_falso)
    rede = _Rede(chave)
    transporte_falso["impl"] = rede.enviar
    primeira = asyncio.create_task(_cancelar(cliente, tenant, "/v1/bpe", chave))
    await rede.iniciou.wait()
    outro = await cliente.post(
        f"/v1/bpe/{chave}/eventos",
        json={"tipo": "alteracao_poltrona", "dados": {"poltrona": "15"}},
        headers=tenant["cabecalho"],
    )
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    rede.liberar.set()
    assert (await primeira).status_code == 200
    assert len(rede.corpos) == 1


async def test_falha_ao_concluir_solta_a_reserva(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch
) -> None:
    """Erro ao gravar o desfecho (auditoria, por exemplo) não deixa a repetição esperando o prazo inteiro."""
    from app.bpe import servico

    chave = await _autorizado(cliente, tenant, transporte_falso)
    _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave))

    registrar = servico.auditoria.registrar

    async def quebra(*args, **kwargs):
        # Só a auditoria do desfecho do evento falha: a da abertura do certificado (que o vigia em modo sensível
        # exercita) é de outro ponto e acontece antes da reserva.
        if kwargs.get("acao") == "bpe.evento":
            raise RuntimeError("falha ao gravar a auditoria")
        return await registrar(*args, **kwargs)

    monkeypatch.setattr(servico.auditoria, "registrar", quebra)
    with pytest.raises(RuntimeError):
        await _cancelar(cliente, tenant, "/v1/bpe", chave)
    sessao_db.expire_all()
    linha = (await sessao_db.scalars(select(NfeEvento))).one()
    assert linha.cstat is None and linha.reservado_ate is None
    monkeypatch.undo()
    _autorizador(transporte_falso, evento=lambda corpo: c.ret_evento(chave))
    refeita = await _cancelar(cliente, tenant, "/v1/bpe", chave)
    assert refeita.status_code == 200 and refeita.json()["aceito"] is True


@pytest.mark.parametrize("var", ["tm", "ta"])
async def test_emissao_v2_igual_ao_mesmo_tempo_envia_uma_vez(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    corpo = pedido_v2(var, ambiente="homologacao")
    enviados: list[bytes] = []
    liberar = asyncio.Event()
    iniciou = asyncio.Event()

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        from tests.test_bpe_variantes_rotas_v1 import _ret

        enviados.append(corpo)
        iniciou.set()
        await liberar.wait()
        return _ret(corpo)

    transporte_falso["impl"] = responder
    primeira = asyncio.create_task(_emitir_v2(cliente, tenant, var, corpo))
    await iniciou.wait()
    segunda = await _emitir_v2(cliente, tenant, var, corpo)
    # A referência já existe (gravada antes da rede): a segunda devolve o que há, sem enviar.
    assert segunda.status_code == 200 and segunda.json()["ja_existia"] is True
    assert segunda.json()["estado"] in ("processando", "situacao_incerta")
    liberar.set()
    final = await primeira
    assert final.status_code == 201 and final.json()["estado"] == "autorizado"
    assert len(enviados) == 1


async def test_emissao_grava_em_voo_antes_da_rede_e_a_queda_deixa_sem_conf(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    visto: dict = {}

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        sessao_db.expire_all()
        documento = (await sessao_db.scalars(select(FiscalDocument))).one()
        visto["status"] = (documento.codigo_status, documento.mensagem_status, documento.protocolo)
        raise TimeoutError("o processo caiu")

    transporte_falso["impl"] = responder
    resposta = await cliente.post(
        "/v1/bpe/emitir",
        json={
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        },
        headers={**tenant["cabecalho"], **c.idem()},
    )
    assert resposta.status_code == 504
    assert visto["status"][0] == "SEM_CONF" and "andamento" in visto["status"][1]
    assert visto["status"][2] is None
    sessao_db.expire_all()
    depois = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert depois.codigo_status == "SEM_CONF" and depois.xml_autorizado is None
