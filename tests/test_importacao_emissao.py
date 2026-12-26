"""Emissão da importação confirmada pelo worker: idempotência, queda, concorrência, rodízio e acesso. PostgreSQL real.

A SEFIN é falsa e conta cada chamada: "não duplicou" é o número de chamadas e de documentos, e não o texto da resposta.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v2 import nfse as rota_nfse
from app.certificates.cofre import ErroCertificado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.core.cota_emissao import EmissaoCota
from app.db.models.consumidor import Consumidor, VinculoConsumidor
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusTenant
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.importacao import processamento
from app.importacao.processamento import (
    FALHA_INTERNA,
    Desfecho,
    Vez,
    apagar_vencidas,
    pegar_proxima,
)
from sqlalchemy import event, func, select, update

from tests.importacao_comum import (
    confirmada,
    confirmar,
    contar_documentos,
    ler,
    linhas,
    nota,
    opcoes,
    previa,
    recusadas,
    worker,
)
from tests.test_contrato_v2_nfse import (
    Sefin,
    _ambiguo,
    _circuitos_limpos,
    _estrito,
    _indisponivel,
    _rejeicao,
    pronto,
    sefin,
    tenant,
)
from tests.test_integracoes import cabecalho

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "sefin", "tenant"]


async def _liberar_espera(sessao) -> None:
    """O tempo de espera da importação passou."""
    await sessao.execute(update(Importacao).values(retomar_em=None))
    await sessao.commit()


async def _pegar(**campos: Any) -> Vez | None:
    async with obter_sessionmaker()() as sessao:
        return await pegar_proxima(sessao, opcoes(**campos))


def _erros(linha: dict[str, Any]) -> list[str]:
    return [e["codigo"] for e in linha["erros"]]


# ------------------------------------------------------------------------------------------- caminho feliz


async def test_emite_so_as_validas_e_conclui(cliente, pronto, sefin: Sefin) -> None:
    boa, outra = nota(), nota()
    uma = await confirmada(cliente, pronto, boa, nota(valor_servico=""), outra)
    assert await worker() == 2
    lidas = await linhas(cliente, pronto, uma)
    assert [li["situacao"] for li in lidas] == ["enviada", "recusada", "enviada"]
    assert [(li["documento"] or {}).get("estado") for li in lidas] == [
        "autorizado",
        None,
        "autorizado",
    ]
    fim = (await ler(cliente, pronto, uma)).json()
    assert fim["estado"] == "concluida" and fim["concluida_em"] and fim["expira_em"]
    assert fim["documentos"] == {"autorizado": 2}
    # O documento é o da emissão unitária, na referência da linha e com a mesma chave.
    unitaria = await cliente.get(
        f"/v2/nfse-nacional/documentos/{boa['referencia']}", headers=cabecalho(pronto)
    )
    assert unitaria.json()["chave"] == lidas[0]["documento"]["chave"]
    assert sefin.chamadas["emitir"] == 2 and await contar_documentos() == 2
    assert await worker() == 0
    de_novo = await confirmar(cliente, pronto, uma)
    assert (de_novo.status_code, de_novo.json()["codigo"]) == (409, "IMPORTACAO_JA_CONFIRMADA")


async def test_reenviar_o_arquivo_e_confirmar_de_novo_nao_duplica(cliente, pronto, sefin) -> None:
    notas = [nota(), nota()]
    await confirmada(cliente, pronto, *notas)
    outra = await previa(cliente, pronto, *notas)
    assert await worker() == 2
    # A segunda prévia foi feita antes da emissão: mesmo assim, confirmá-la devolve as mesmas notas.
    assert (await confirmar(cliente, pronto, outra)).status_code == 202
    assert await worker() == 2
    terceira = await confirmada(cliente, pronto, *notas)
    assert await worker() == 2
    assert [li["situacao"] for li in await linhas(cliente, pronto, terceira)] == ["enviada"] * 2
    assert sefin.chamadas["emitir"] == 2 and await contar_documentos() == 2


# ------------------------------------------------------------------------------------------- desfecho incerto


async def test_desfecho_incerto_espera_a_reconsulta_e_nunca_reemite(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    incerta = nota()
    uma = await confirmada(cliente, pronto, incerta, nota())
    sefin.erro = _ambiguo()
    sefin.erro_da_consulta = _indisponivel()
    assert await worker() == 1  # a autoridade não respondeu: a outra linha espera
    primeira, segunda = await linhas(cliente, pronto, uma)
    assert primeira["situacao"] == "enviada" and segunda["situacao"] == "na_fila"
    assert primeira["documento"]["estado"] in ("situacao_incerta", "processando")
    enviadas = sefin.chamadas["emitir"]
    sefin.erro = None
    await _liberar_espera(sessao_db)
    assert await worker() == 1
    assert sefin.chamadas["emitir"] == enviadas + 1  # só a segunda linha
    # Incerta não vai para o CSV de reenvio, e o progresso a mostra.
    assert await recusadas(cliente, pronto, uma) == []
    meio = (await ler(cliente, pronto, uma)).json()["documentos"]
    assert meio["autorizado"] == 1 and sum(meio.values()) == 2
    # A SEFIN tinha processado: a reconsulta acha a mesma nota, com o mesmo número.
    sefin.erro_da_consulta = None
    resposta = await cliente.post(
        f"/v2/nfse-nacional/documentos/{incerta['referencia']}/reconsultar",
        headers=cabecalho(pronto),
    )
    assert resposta.json()["estado"] == "autorizado", resposta.text
    assert (await ler(cliente, pronto, uma)).json()["documentos"] == {"autorizado": 2}
    assert sefin.chamadas["emitir"] == enviadas + 1 and await contar_documentos() == 2


async def test_rejeitada_sai_no_csv_com_nova_referencia_e_reenvia(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    ruim = nota()
    uma = await confirmada(cliente, pronto, ruim)
    sefin.erro, sefin.processa = _rejeicao(), False
    assert await worker() == 1
    (linha,) = await linhas(cliente, pronto, uma)
    assert linha["documento"]["estado"] == "rejeitado"
    assert linha["documento"]["motivo"] == {
        "codigo": "AUTORIZADOR_RECUSOU",
        "campo": None,
        "motivo": "E0120: IM não cadastrada",
    }
    (saida,) = await recusadas(cliente, pronto, uma)
    assert saida["substitui_referencia"] == ruim["referencia"] != saida["referencia"]
    assert (await recusadas(cliente, pronto, uma))[0]["referencia"] == saida["referencia"]
    sefin.erro, sefin.processa = None, True
    nova = await confirmada(cliente, pronto, saida)
    assert await worker() == 1
    assert (await linhas(cliente, pronto, nova))[0]["documento"]["estado"] == "autorizado"
    # O mesmo arquivo de novo: a nova referência já existe, e nada é emitido.
    assert (await previa(cliente, pronto, saida))["linhas"][0]["ja_existia"] is True
    registro = await sessao_db.scalar(
        select(DocumentoV2).where(DocumentoV2.referencia == saida["referencia"])
    )
    assert registro.substitui_referencia == ruim["referencia"]


async def test_autoridade_fora_do_ar_pausa_e_sai_no_csv(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    uma = await confirmada(cliente, pronto, nota(), nota(), nota())
    sefin.erro, sefin.processa = _indisponivel(), False
    assert await worker() == 1
    assert await worker() == 0  # em pausa
    primeira = (await linhas(cliente, pronto, uma))[0]
    assert primeira["documento"]["estado"] == "erro_envio"
    assert primeira["documento"]["motivo"]["codigo"] == "AUTORIZADOR_INACESSIVEL"
    (saida,) = await recusadas(cliente, pronto, uma)
    assert saida["recusa_codigo"] == "AUTORIZADOR_INACESSIVEL"
    pausa = await sessao_db.scalar(select(Importacao.retomar_em))
    assert timedelta(seconds=30) < pausa - datetime.now(UTC) < timedelta(seconds=90)


# ------------------------------------------------------------------------------------------- revalidação


async def test_cadastro_mudou_entre_a_previa_e_a_emissao(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    from app.db.models.tenant import TenantFiscalConfig

    uma = await confirmada(cliente, pronto, nota())
    await sessao_db.execute(update(TenantFiscalConfig).values(municipio_ibge="2304400"))
    await sessao_db.commit()
    assert await worker() == 1
    (linha,) = await linhas(cliente, pronto, uma)
    assert (linha["situacao"], _erros(linha)) == ("nao_emitida", ["PEDIDO_INVALIDO"])
    (saida,) = await recusadas(cliente, pronto, uma)
    assert saida["referencia"] == linha["referencia"] and not saida["substitui_referencia"]
    assert sefin.chamadas["emitir"] == 0 and await contar_documentos() == 0


async def test_referencia_usada_por_outro_pedido_depois_da_previa(cliente, pronto, sefin) -> None:
    de_uma = nota()
    primeira = await previa(cliente, pronto, de_uma)
    await confirmada(cliente, pronto, {**de_uma, "valor_servico": "99"})
    assert await worker() == 1
    assert (await confirmar(cliente, pronto, primeira)).status_code == 202
    assert await worker() == 1
    (linha,) = await linhas(cliente, pronto, primeira)
    assert (linha["situacao"], _erros(linha)) == ("nao_emitida", ["IDEMPOTENCIA_CONFLITO"])
    assert linha["documento"] is None and sefin.chamadas["emitir"] == 1


async def test_pedido_que_mudou_desde_a_previa_nao_e_emitido(
    cliente, pronto, sefin, sessao_db
) -> None:
    uma = await confirmada(cliente, pronto, nota(), nota())
    lidas = list(await sessao_db.scalars(select(ImportacaoLinha).order_by(ImportacaoLinha.linha)))
    lidas[0].celulas = {**lidas[0].celulas, "valor_servico": "1"}
    lidas[1].celulas = {**lidas[1].celulas, "valor_servico": "x"}
    await sessao_db.commit()
    assert await worker() == 2
    assert [_erros(li) for li in await linhas(cliente, pronto, uma)] == [
        ["IMPORTACAO_HASH_DIVERGENTE"],
        ["PEDIDO_INVALIDO"],
    ]
    assert sefin.chamadas["emitir"] == 0


@pytest.mark.parametrize("caso", ["tenant_suspenso", "consumidor_suspenso", "chave_so_leitura"])
async def test_acesso_acabou_depois_da_confirmacao(
    cliente, pronto, sefin, sessao_db, caso: str
) -> None:
    uma = await confirmada(cliente, pronto, nota())
    dono = await sessao_db.get(Tenant, uuid.UUID(pronto["id"]))
    if caso == "tenant_suspenso":
        dono.status = StatusTenant.SUSPENSO
    elif caso == "consumidor_suspenso":
        consumidor = await sessao_db.get(Consumidor, dono.consumidor_id)
        consumidor.status = "suspenso"
    else:
        dono.api_key_escopos = ["leitura"]
    await sessao_db.commit()
    assert await worker() == 1
    linha = await sessao_db.scalar(
        select(ImportacaoLinha).execution_options(populate_existing=True)
    )
    assert linha.situacao == "nao_emitida" and uma["id"]
    esperado = (
        "ESCOPO_INSUFICIENTE" if caso == "chave_so_leitura" else "IMPORTACAO_LINHA_NAO_EMITIDA"
    )
    assert linha.erros[0]["codigo"] == esperado and sefin.chamadas["emitir"] == 0


# ------------------------------------------------------------------------------------------- espera e tentativas


async def test_cota_excedida_espera_sem_gastar_tentativa(cliente, pronto, sefin, sessao_db) -> None:
    uma = await confirmada(cliente, pronto, nota(), nota())
    cota = EmissaoCota.padrao(limite=1)
    assert await worker(cota=cota) == 2
    lidas = await linhas(cliente, pronto, uma)
    assert [li["situacao"] for li in lidas] == ["enviada", "na_fila"]
    linha = await sessao_db.scalar(
        select(ImportacaoLinha).where(ImportacaoLinha.situacao == "na_fila")
    )
    assert linha.tentativas == 0
    assert (await sessao_db.scalar(select(Importacao.retomar_em))) is not None
    await _liberar_espera(sessao_db)
    assert await worker() == 1
    assert sefin.chamadas["emitir"] == 2


async def test_falha_interna_tenta_de_novo_e_desiste(
    cliente, pronto, sefin, sessao_db, monkeypatch, caplog
) -> None:
    sigiloso = "Fulana Sigilosa"

    async def quebra(*_a: object, **_k: object) -> None:
        raise RuntimeError(sigiloso)

    uma = await confirmada(cliente, pronto, nota())
    monkeypatch.setattr(rota_nfse, "_conferir_rota", quebra)
    for restante in (True, True, False):
        await _liberar_espera(sessao_db)
        assert await worker(importacao_max_tentativas=3) == 1
        (linha,) = await linhas(cliente, pronto, uma)
        assert (linha["situacao"] == "na_fila") is restante
    assert linha["erros"] == [
        {"codigo": "IMPORTACAO_LINHA_NAO_EMITIDA", "campo": None, "motivo": FALHA_INTERNA}
    ]
    # O log diz o tipo e onde foi; a mensagem da exceção pode citar o conteúdo da linha.
    registros = [r for r in caplog.records if r.message == "importacao_linha_erro"]
    assert len(registros) == 3 and all(r.tipo == "RuntimeError" for r in registros)
    assert "quebra" in registros[0].onde and sigiloso not in str(vars(registros[0]))
    assert sigiloso not in caplog.text
    assert sefin.chamadas["emitir"] == 0


def _vez(**campos: Any) -> Vez:
    base: dict[str, Any] = {nome: None for nome in Vez.__dataclass_fields__}
    return Vez(**{**base, "tentativas": 0, **campos})


def test_certificado_que_nao_abre_e_definitivo_e_a_trava_ocupada_e_passageira() -> None:
    da = processamento._da_falha
    certificado = da(ErroCertificado("venceu", codigo="CERTIFICADO_VENCIDO"), _vez(), opcoes())
    assert (certificado.situacao, certificado.erros[0]["codigo"]) == (
        "nao_emitida",
        "CERTIFICADO_VENCIDO",
    )
    assert da(ErroCertificado("x"), _vez(), opcoes()).erros[0]["codigo"] == "CERTIFICADO_AUSENTE"
    ocupada = da(ErroDeCliente(CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO), _vez(), opcoes())
    assert ocupada == Desfecho(None, espera_s=60)
    cota = da(ErroDeCliente(CodigoErro.COTA_EXCEDIDA), _vez(tentativas=99), opcoes())
    assert cota == Desfecho(None, espera_s=1, conta_tentativa=False)


async def test_emissao_sem_erro_e_sem_documento_e_defeito(
    cliente, pronto, monkeypatch, sessao_db
) -> None:
    async def nada(*_a: object, **_k: object) -> None:
        return None

    await confirmada(cliente, pronto, nota())
    monkeypatch.setattr(processamento, "_emitir", nada)
    assert await worker() == 1
    linha = await sessao_db.scalar(select(ImportacaoLinha))
    assert (linha.situacao, linha.tentativas) == ("na_fila", 1)


# ------------------------------------------------------------------------------------------- queda e concorrência


async def test_worker_cancelado_no_meio_da_rede_nao_reemite(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    uma = await confirmada(cliente, pronto, nota())
    sefin.espera = threading.Event()
    tarefa = asyncio.create_task(worker())
    async with asyncio.timeout(20):
        while not sefin.chamadas["emitir"]:
            await asyncio.sleep(0.02)
    tarefa.cancel()
    sefin.espera.set()
    with pytest.raises(asyncio.CancelledError):
        await tarefa
    # A trava foi solta na hora e a linha continua na fila; a repetição acha o documento já registrado.
    assert (await sessao_db.scalar(select(Importacao.processador))) is None
    assert (await linhas(cliente, pronto, uma))[0]["situacao"] == "na_fila"
    assert await worker() == 1
    assert (await linhas(cliente, pronto, uma))[0]["situacao"] == "enviada"
    assert sefin.chamadas["emitir"] == 1 and await contar_documentos() == 1
    assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 1


async def test_worker_morto_deixa_a_trava_ate_ela_vencer(cliente, pronto, sefin, sessao_db) -> None:
    await confirmada(cliente, pronto, nota())
    morto = await _pegar()
    assert morto is not None
    assert await worker() == 0 and sefin.chamadas["emitir"] == 0
    await sessao_db.execute(update(Importacao).values(travada_ate=datetime.now(UTC)))
    await sessao_db.commit()
    assert await worker() == 1 and sefin.chamadas["emitir"] == 1
    # O morto que volta não tem mais a trava: não grava nada por cima.
    situacao = await processamento.processar(
        obter_sessionmaker(),
        morto,
        opcoes(),
        EmissaoCota.padrao(),
        lambda *_: None,  # type: ignore[arg-type,return-value]
    )
    assert situacao == "trava_perdida" and sefin.chamadas["emitir"] == 1


async def test_dois_workers_ao_mesmo_tempo_nao_duplicam(cliente, pronto, sefin: Sefin) -> None:
    uma = await confirmada(cliente, pronto, *(nota() for _ in range(6)))
    outra = await confirmada(cliente, pronto, *(nota() for _ in range(6)))
    feitas = await asyncio.gather(*(worker() for _ in range(4)))
    while await worker():
        pass
    assert sum(feitas) <= 12
    for importacao in (uma, outra):
        estados = [li["documento"]["estado"] for li in await linhas(cliente, pronto, importacao)]
        assert estados == ["autorizado"] * 6
    assert sefin.chamadas["emitir"] == 12 and await contar_documentos() == 12


async def test_trava_gravada_depois_do_retrato_da_consulta_e_vista(cliente, pronto) -> None:
    """Um worker lê a fila, o outro pega a linha e grava, e só então o primeiro tenta bloqueá-la: ele não a leva.

    A espera entra na própria consulta do primeiro, depois do retrato dela e antes do bloqueio.
    """
    await confirmada(cliente, pronto, nota())
    motor = obter_sessionmaker().kw["bind"].sync_engine
    atrasar = [True]

    def com_espera(_con, _cur, comando, parametros, _ctx, _muitos):
        if atrasar and "SKIP LOCKED" in comando:
            atrasar.clear()
            assert comando.count("WHERE importacoes.estado") == 1
            comando = comando.replace(
                "WHERE importacoes.estado",
                "WHERE (SELECT pg_sleep(1)) IS NOT NULL AND importacoes.estado",
            )
        return comando, parametros

    event.listen(motor, "before_cursor_execute", com_espera, retval=True)
    try:
        lento = asyncio.create_task(_pegar())
        await asyncio.sleep(0.4)
        assert not atrasar and await _pegar() is not None
        assert await lento is None
    finally:
        event.remove(motor, "before_cursor_execute", com_espera)


async def test_a_mesma_linha_pega_duas_vezes_emite_uma(cliente, pronto, sefin, sessao_db) -> None:
    """Trava vencida com o primeiro ainda vivo: os dois emitem a mesma referência ao mesmo tempo."""
    uma = await confirmada(cliente, pronto, nota())
    primeira = await _pegar()
    await sessao_db.execute(update(Importacao).values(travada_ate=datetime.now(UTC)))
    await sessao_db.commit()
    segunda = await _pegar()
    assert primeira and segunda and primeira.linha_id == segunda.linha_id
    situacoes = await asyncio.gather(
        *(
            processamento.processar(
                obter_sessionmaker(),
                vez,
                opcoes(),
                EmissaoCota.padrao(),
                lambda *_: None,  # type: ignore[arg-type,return-value]
            )
            for vez in (primeira, segunda)
        )
    )
    assert "trava_perdida" in situacoes
    while await worker():
        await _liberar_espera(sessao_db)
    assert (await linhas(cliente, pronto, uma))[0]["situacao"] == "enviada"
    assert sefin.chamadas["emitir"] == 1 and await contar_documentos() == 1


async def test_orcamento_de_tempo_devolve_a_vez(cliente, pronto, sefin) -> None:
    await confirmada(cliente, pronto, nota())
    assert await worker(orcamento_s=0) == 0
    assert sefin.chamadas["emitir"] == 0


# ------------------------------------------------------------------------------------------- rodízio, guarda e job


async def test_empresa_com_lote_grande_nao_segura_a_outra(cliente, pronto, sessao_db) -> None:
    """Depois de uma linha da empresa grande, a vez é da outra, mesmo confirmada depois e em outra importação."""
    grande = await confirmada(cliente, pronto, nota(), nota(), nota())
    await confirmada(cliente, pronto, nota())
    primeira = await _pegar()
    assert primeira is not None and str(primeira.importacao_id) == grande["id"]
    modelo = await sessao_db.scalar(
        select(Importacao).where(Importacao.id == primeira.importacao_id)
    )
    dono = await sessao_db.get(Tenant, primeira.tenant_id)
    pequena = Tenant(
        slug="pequena",
        nome="Pequena",
        api_key_prefix="pequena",
        api_key_hash="p" * 64,
        consumidor_id=dono.consumidor_id,
    )
    sessao_db.add(pequena)
    await sessao_db.flush()
    copia = {
        coluna.name: getattr(modelo, coluna.name)
        for coluna in Importacao.__table__.columns
        if coluna.name not in ("id", "tenant_id", "processador", "travada_ate", "atendida_em")
    }
    copia["confirmada_em"] = modelo.confirmada_em + timedelta(hours=1)
    nova = Importacao(id=uuid.uuid4(), tenant_id=pequena.id, **copia)
    sessao_db.add(nova)
    await sessao_db.flush()
    sessao_db.add(
        ImportacaoLinha(
            importacao_id=nova.id,
            tenant_id=pequena.id,
            linha=2,
            situacao="na_fila",
            ja_existia=False,
            erros=[],
        )
    )
    await sessao_db.commit()
    # A linha da grande acabou e a trava foi solta: a ordem, e não a trava, é que dá a vez à outra.
    async with obter_sessionmaker()() as sessao:
        assert await processamento._soltar(sessao, primeira, Desfecho("enviada"))
    segunda = await _pegar()
    assert segunda is not None and segunda.tenant_id == pequena.id
    terceira = await _pegar()
    assert terceira is not None and terceira.tenant_id == primeira.tenant_id


async def test_importacao_presa_por_outra_transacao_e_pulada(cliente, pronto, sessao_db) -> None:
    """Outro worker está escolhendo esta importação agora: este segue em frente, sem esperar nem pegar a mesma linha."""
    await confirmada(cliente, pronto, nota())
    await sessao_db.scalar(select(Importacao).with_for_update())
    async with asyncio.timeout(5):
        assert await _pegar() is None
    await sessao_db.rollback()
    assert await _pegar() is not None


async def test_uma_empresa_nao_ocupa_duas_vagas(cliente, pronto) -> None:
    """Com uma importação da empresa em emissão, a outra dela espera: a vaga livre fica para as outras empresas."""
    await confirmada(cliente, pronto, nota())
    await confirmada(cliente, pronto, nota())
    assert await _pegar() is not None
    assert await _pegar() is None


async def test_importacao_nao_ocupa_todas_as_vagas_do_worker(
    cliente, pronto, sefin: Sefin, monkeypatch
) -> None:
    """O cron recomeça a cada 10 s: com as vagas ocupadas, o job novo devolve a vez na hora."""
    monkeypatch.setattr(processamento, "_em_curso", processamento.MAX_SIMULTANEOS)
    await confirmada(cliente, pronto, nota())
    assert await worker() == 0
    monkeypatch.setattr(processamento, "_em_curso", 0)
    assert await worker() == 1 and processamento._em_curso == 0
    assert sefin.chamadas["emitir"] == 1


async def test_conteudo_vencido_e_apagado_e_a_nota_fica(cliente, pronto, sefin, sessao_db) -> None:
    feita = await confirmada(cliente, pronto, nota())
    assert await worker() == 1 and await worker() == 0
    parada = await previa(cliente, pronto, nota())
    viva = await previa(cliente, pronto, nota())
    await sessao_db.execute(
        update(Importacao)
        .where(Importacao.id != uuid.UUID(viva["id"]))
        .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
    )
    await sessao_db.commit()
    assert await apagar_vencidas(sessao_db) == 2
    assert await apagar_vencidas(sessao_db) == 0
    guardadas = dict(
        (
            await sessao_db.execute(select(ImportacaoLinha.importacao_id, ImportacaoLinha.celulas))
        ).all()
    )
    assert [guardadas[uuid.UUID(i["id"])] is None for i in (feita, parada, viva)] == [
        True,
        True,
        False,
    ]
    assert (await ler(cliente, pronto, parada)).json()["estado"] == "expirada"
    assert (await ler(cliente, pronto, feita, "/recusadas")).status_code == 410
    assert (await confirmar(cliente, pronto, parada)).json()["codigo"] == "IMPORTACAO_EXPIRADA"
    assert (await linhas(cliente, pronto, feita))[0]["documento"]["estado"] == "autorizado"


async def test_job_do_worker_emite_e_apaga(cliente, pronto, sefin, monkeypatch) -> None:
    from app.db import session
    from app.worker import main

    monkeypatch.setattr(main, "get_settings", opcoes)
    monkeypatch.setattr(session, "obter_sessionmaker_worker", obter_sessionmaker)
    monkeypatch.setitem(processamento.processar_fila.__kwdefaults__, "cota", EmissaoCota.padrao())
    await confirmada(cliente, pronto, nota())
    assert await main.processar_importacoes({}) == {"linhas": 1, "vencidas": 0}
    assert sefin.chamadas["emitir"] == 1


# ------------------------------------------------------------------------------------------- vínculo


async def test_producao_nao_passa_pela_confirmacao_nem_pelo_worker(
    cliente, pronto, sefin, sessao_db
) -> None:
    """Prévia de produção não nasce pela rota; se uma existisse no banco, confirmação e emissão a recusariam."""
    uma = await previa(cliente, pronto, nota())
    await sessao_db.execute(update(Importacao).values(ambiente="producao"))
    await sessao_db.commit()
    assert (await confirmar(cliente, pronto, uma)).status_code in (403, 409)
    await sessao_db.execute(update(Importacao).values(estado="confirmada", expira_em=None))
    await sessao_db.execute(update(ImportacaoLinha).values(situacao="na_fila"))
    await sessao_db.commit()
    assert await worker() == 1
    (linha,) = await linhas(cliente, pronto, uma)
    assert linha["situacao"] == "nao_emitida" and sefin.chamadas["emitir"] == 0


async def _vinculado(cliente, app_teste, pronto) -> dict[str, Any]:
    from app.core.config import Settings

    from tests.consumidor_comum import CHAVE_ADMIN, criar_consumidor, vincular

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=True, admin_api_key=CHAVE_ADMIN, nfse_adapter="mock"
    )
    outro = await criar_consumidor(cliente)
    return await vincular(cliente, {"cab": cabecalho(pronto)}, outro, ["leitura", "emissao"])


async def test_vinculado_emite_com_a_credencial_dele_e_so_ve_o_que_pediu(
    cliente, pronto, app_teste, sefin, sessao_db
) -> None:
    dele = await _vinculado(cliente, app_teste, pronto)
    do_dono = await previa(cliente, pronto, nota())
    uma = await confirmada(cliente, dele, nota())
    assert (await ler(cliente, dele, do_dono)).status_code == 404
    assert (await confirmar(cliente, dele, do_dono)).status_code == 404
    assert (await ler(cliente, dele, do_dono, "/recusadas")).status_code == 404
    assert (await ler(cliente, pronto, uma)).status_code == 200
    assert await worker() == 1
    assert (await linhas(cliente, dele, uma))[0]["documento"]["estado"] == "autorizado"
    vinculo = await sessao_db.get(VinculoConsumidor, uuid.UUID(dele["id"]))
    fatura = await sessao_db.scalar(select(Invoice))
    assert fatura.consumidor_id == vinculo.consumidor_id


async def test_vinculo_revogado_depois_da_confirmacao_nao_emite(
    cliente, pronto, app_teste, sefin, sessao_db
) -> None:
    dele = await _vinculado(cliente, app_teste, pronto)
    uma = await confirmada(cliente, dele, nota())
    await sessao_db.execute(update(VinculoConsumidor).values(revogado_em=func.now()))
    await sessao_db.commit()
    assert await worker() == 1
    (linha,) = await linhas(cliente, pronto, uma)
    assert _erros(linha) == ["IMPORTACAO_LINHA_NAO_EMITIDA"]
    assert "revogado" in linha["erros"][0]["motivo"] and sefin.chamadas["emitir"] == 0


async def test_numero_nao_e_gasto_na_recusa_local(cliente, pronto, sefin, sessao_db) -> None:
    """Sem certificado, a linha não é emitida e nada fica reservado; resolvida a causa, a mesma referência emite."""
    from app.db.models.tenant import TenantCertificate

    uma_nota = nota()
    await confirmada(cliente, pronto, uma_nota)
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    assert await worker() == 1
    assert await contar_documentos() == 0
    assert await sessao_db.scalar(select(func.count()).select_from(InvoiceEvent)) == 0
    linha = await sessao_db.scalar(select(ImportacaoLinha))
    assert linha.erros[0]["codigo"] == "CERTIFICADO_AUSENTE"
    await sessao_db.execute(update(TenantCertificate).values(ativo=True))
    await sessao_db.commit()
    nova = await confirmada(cliente, pronto, uma_nota)
    assert await worker() == 1
    assert (await linhas(cliente, pronto, nova))[0]["documento"]["estado"] == "autorizado"
