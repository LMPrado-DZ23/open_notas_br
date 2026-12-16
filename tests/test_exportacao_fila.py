"""Fila da exportação (ADR 0025): retomada após falha, trava com dono, tentativas, documento que muda durante a
geração, lote grande com memória limitada e download em fluxo. PostgreSQL real, sem rede."""

from __future__ import annotations

import asyncio
import os
import tracemalloc
import uuid
from datetime import UTC, datetime

import pytest
from app.api.v1.exportacoes import DownloadInterrompido, _partes
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.enums import TipoDocumento
from app.db.models.exportacao import Exportacao, ExportacaoItem, ExportacaoParte
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from app.exportacao import processamento
from app.exportacao.zip_fluxo import FluxoZip, segmento_seguro
from sqlalchemy import delete, func, select, update

from tests.exportacao_comum import (
    baixar,
    chave,
    configuracao,
    documento,
    evento,
    manifesto,
    montar_cenario,
    pedir,
    proc,
    processar,
    recebido,
    sha256,
)


@pytest.fixture
async def cenario(cliente, app_teste, sessao_db):
    dados = await montar_cenario(cliente, app_teste)
    a = dados["tenant_a"]
    docs = [
        documento(a, TipoDocumento.NFE, chave("55", n), xml_autorizado=proc(chave("55", n)))
        for n in range(1, 6)
    ]
    sessao_db.add_all(docs)
    await sessao_db.commit()
    dados["docs"] = docs
    return dados


async def _exportacao(sessao_db) -> Exportacao:
    sessao_db.expire_all()
    exportacao = await sessao_db.scalar(select(Exportacao))
    assert exportacao is not None
    return exportacao


async def _pegar(settings=None) -> processamento.Pedido:
    async with obter_sessionmaker()() as sessao:
        pedido = await processamento.pegar_proximo(sessao, settings or configuracao())
    assert pedido is not None
    return pedido


class TestRetomada:
    async def test_queda_na_coleta_retoma_do_cursor_sem_duplicar(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        monkeypatch.setattr(processamento, "PAGINA", 2)
        original = processamento._pagina_de_candidatos
        chamadas = 0

        async def cai_na_segunda(*args, **kwargs):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                raise OSError("conexão perdida no meio da coleta")
            return await original(*args, **kwargs)

        monkeypatch.setattr(processamento, "_pagina_de_candidatos", cai_na_segunda)
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        assert [d for _, d in await processar()] == ["erro"]
        exportacao = await _exportacao(sessao_db)
        # A primeira página ficou gravada com o cursor; a trava foi solta para outro worker retomar.
        assert (exportacao.estado, exportacao.etapa, exportacao.total_itens) == (
            "processando",
            "coleta",
            2,
        )
        assert exportacao.processador is None and exportacao.travada_ate is None
        assert exportacao.cursor["ultimo"] is not None
        # O cliente lê `erro`: só o aviso, nunca o texto da exceção (que pode trazer dado do SQL ou do ambiente).
        detalhe = await cliente.get(f"/v1/exportacoes/{pedido['id']}", headers=cenario["a"]["cab"])
        assert detalhe.json()["erro"] == processamento.ERRO_INESPERADO
        assert "conexão perdida" not in detalhe.text and "OSError" not in detalhe.text

        assert [d for _, d in await processar()] == ["concluida"]
        exportacao = await _exportacao(sessao_db)
        assert (exportacao.estado, exportacao.total_itens, exportacao.tentativas) == (
            "concluida",
            5,
            2,
        )
        assert exportacao.erro is None
        ordens = (
            (await sessao_db.execute(select(ExportacaoItem.ordem).order_by(ExportacaoItem.ordem)))
            .scalars()
            .all()
        )
        assert ordens == [1, 2, 3, 4, 5]
        dados = manifesto((await baixar(cliente, cenario["a"]["cab"], pedido["id"]))[0])
        assert dados["contagem"]["documentos"] == 5

    async def test_queda_na_montagem_recomeca_com_o_mesmo_resultado(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        sessao_db.add(evento(cenario["tenant_a"], cenario["docs"][0].id, "110110"))
        await sessao_db.commit()
        monkeypatch.setattr(processamento, "PAGINA", 1)
        original = processamento._montar_item
        chamadas = 0

        async def cai_na_terceira(*args, **kwargs):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 3:
                raise OSError("worker caiu no meio do ZIP")
            return await original(*args, **kwargs)

        monkeypatch.setattr(processamento, "_montar_item", cai_na_terceira)
        pedido = (await pedir(cliente, cenario["a"]["cab"], documentos=["nfe"])).json()
        assert [d for _, d in await processar()] == ["erro"]
        exportacao = await _exportacao(sessao_db)
        assert exportacao.etapa == "montagem" and exportacao.itens_processados == 2
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoParte)) == 0

        assert [d for _, d in await processar(exportacao_parte_bytes=512)] == ["concluida"]
        exportacao = await _exportacao(sessao_db)
        arquivo, corpo, _ = await baixar(cliente, cenario["a"]["cab"], pedido["id"])
        assert exportacao.partes == len(corpo) // 512 + (1 if len(corpo) % 512 else 0) > 1
        numeros = (
            (
                await sessao_db.execute(
                    select(ExportacaoParte.numero).order_by(ExportacaoParte.numero)
                )
            )
            .scalars()
            .all()
        )
        assert numeros == list(range(exportacao.partes))
        dados = manifesto(arquivo)
        assert (
            dados["contagem"]["eventos"] == 2
        )  # pedido e prova da CC-e, sem resto da tentativa anterior
        assert len(arquivo.namelist()) == 1 + dados["contagem"]["arquivos"] == 8

    async def test_trava_vencida_passa_para_outro_worker_e_o_antigo_para(
        self, cliente, sessao_db, cenario
    ) -> None:
        await pedir(cliente, cenario["a"]["cab"])
        antigo = await _pegar()
        # Sem trava vencida, ninguém mais pega o pedido.
        assert await processar() == []
        await sessao_db.execute(
            update(Exportacao).values(travada_ate=func.now() - func.make_interval(0, 0, 0, 0, 0, 1))
        )
        await sessao_db.commit()
        assert [d for _, d in await processar()] == ["concluida"]
        async with obter_sessionmaker()() as sessao:
            assert await processamento.processar(sessao, antigo, configuracao()) == "trava_perdida"
        exportacao = await _exportacao(sessao_db)
        assert exportacao.estado == "concluida" and exportacao.tentativas == 2

    async def test_dois_workers_com_o_pedido_so_o_dono_da_trava_grava(
        self, cliente, sessao_db, cenario
    ) -> None:
        """A travou (sem cair), a trava venceu e B pegou: os dois veem o pedido `processando`. Só B grava."""
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        primeiro = await _pegar()
        await sessao_db.execute(
            update(Exportacao).values(travada_ate=func.now() - func.make_interval(0, 0, 0, 0, 0, 1))
        )
        await sessao_db.commit()
        segundo = await _pegar()
        assert segundo.processador != primeiro.processador
        async with obter_sessionmaker()() as sessao:
            assert (
                await processamento.processar(sessao, primeiro, configuracao()) == "trava_perdida"
            )
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem)) == 0
        async with obter_sessionmaker()() as sessao:
            assert await processamento.processar(sessao, segundo, configuracao()) == "concluida"
        dados = manifesto((await baixar(cliente, cenario["a"]["cab"], pedido["id"]))[0])
        assert dados["contagem"]["documentos"] == 5

    async def test_cancelado_durante_o_processamento_para_o_worker(
        self, cliente, sessao_db, cenario
    ) -> None:
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        em_curso = await _pegar()
        cancelada = await cliente.delete(
            f"/v1/exportacoes/{pedido['id']}", headers=cenario["a"]["cab"]
        )
        assert cancelada.json()["estado"] == "cancelada"
        async with obter_sessionmaker()() as sessao:
            assert (
                await processamento.processar(sessao, em_curso, configuracao()) == "trava_perdida"
            )
            # Interromper (revogação) com a trava perdida também não grava nada.
            with pytest.raises(processamento.TravaPerdida):
                await processamento._interromper(sessao, em_curso, estado="cancelada", erro="x")
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem)) == 0

    async def test_desligamento_do_worker_solta_a_trava_e_propaga_o_cancelamento(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """`CancelledError` não é `Exception`: sem tratar, a trava ficava presa até vencer."""
        await pedir(cliente, cenario["a"]["cab"])

        async def cancelado(*args, **kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr(processamento, "processar", cancelado)
        with pytest.raises(asyncio.CancelledError):
            await processar()
        exportacao = await _exportacao(sessao_db)
        assert exportacao.processador is None and exportacao.travada_ate is None
        assert (exportacao.estado, exportacao.erro) == (
            "processando",
            processamento.ERRO_INESPERADO,
        )
        monkeypatch.undo()
        assert [d for _, d in await processar()] == ["concluida"]

    async def test_tentativas_esgotadas_viram_falhou(self, cliente, sessao_db, cenario) -> None:
        await pedir(cliente, cenario["a"]["cab"])
        await sessao_db.execute(update(Exportacao).values(tentativas=5))
        await sessao_db.commit()
        assert await processar() == []
        exportacao = await _exportacao(sessao_db)
        assert exportacao.estado == "falhou" and "5 vezes" in exportacao.erro
        acoes = (await sessao_db.execute(select(AuditoriaEvento.acao))).scalars().all()
        assert "exportacao.falhar" in acoes

    async def test_acima_do_limite_de_documentos_falha_pedindo_periodo_menor(
        self, cliente, sessao_db, cenario
    ) -> None:
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        assert [d for _, d in await processar(exportacao_max_documentos=4)] == ["encerrada"]
        detalhe = (
            await cliente.get(f"/v1/exportacoes/{pedido['id']}", headers=cenario["a"]["cab"])
        ).json()
        assert detalhe["estado"] == "falhou" and "períodos menores" in detalhe["erro"]
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem)) == 0


class TestDocumentoMudaDuranteAGeracao:
    async def test_estado_lido_na_montagem_e_corte_na_criacao(
        self, cliente, sessao_db, cenario
    ) -> None:
        a = cenario["tenant_a"]
        docs = cenario["docs"]
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        pegado = await _pegar()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.coletar(sessao, pegado, configuracao())
        # Entre a coleta e a montagem: um documento é cancelado (só o evento, a linha ainda não foi marcada),
        # outro é marcado cancelado, um é apagado e um novo é autorizado depois do corte.
        sessao_db.add(evento(a, docs[0].id, "110111"))
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.id == docs[1].id)
            .values(codigo_status="CANCELADA")
        )
        await sessao_db.execute(delete(FiscalDocument).where(FiscalDocument.id == docs[2].id))
        novo = documento(
            a, TipoDocumento.NFE, chave("55", 50), xml_autorizado=proc(chave("55", 50))
        )
        sessao_db.add(novo)
        await sessao_db.commit()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.montar(sessao, pegado, configuracao())

        dados = manifesto((await baixar(cliente, cenario["a"]["cab"], pedido["id"]))[0])
        situacao = {i["chave"]: i["situacao"] for i in dados["itens"] if i["tipo"] == "documento"}
        assert situacao == {
            docs[0].chave: "cancelado",
            docs[1].chave: "cancelado",
            docs[3].chave: "autorizado",
            docs[4].chave: "autorizado",
        }
        assert any(i["evento"] == "110111" and i["chave"] == docs[0].chave for i in dados["itens"])
        assert dados["contagem"]["descartados"] == {"documento_apagado": 1}
        assert novo.chave not in {i["chave"] for i in dados["itens"]}

    async def test_documento_que_deixou_de_casar_com_o_filtro_sai_contado(
        self, cliente, sessao_db, cenario
    ) -> None:
        docs = cenario["docs"]
        pedido = (await pedir(cliente, cenario["a"]["cab"], situacoes=["autorizado"])).json()
        pegado = await _pegar()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.coletar(sessao, pegado, configuracao())
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.id == docs[0].id)
            .values(codigo_status="CANCELADA")
        )
        await sessao_db.commit()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.montar(sessao, pegado, configuracao())
        dados = manifesto((await baixar(cliente, cenario["a"]["cab"], pedido["id"]))[0])
        assert dados["contagem"]["documentos"] == 4
        assert dados["contagem"]["descartados"] == {"situacao_fora_do_filtro": 1}


class TestDefesaEmProfundidade:
    async def test_item_que_aponta_para_documento_de_outro_tenant_nao_entra(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Mesmo com um item adulterado (origem de outro tenant), a montagem só lê linhas do tenant do pedido."""
        b = cenario["tenant_b"]
        de_b = documento(
            b, TipoDocumento.NFE, chave("55", 90), xml_autorizado=proc(chave("55", 90))
        )
        recebido_b = recebido(b, chave("55", 91))
        sessao_db.add_all([de_b, recebido_b])
        await sessao_db.commit()
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        pegado = await _pegar()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.coletar(sessao, pegado, configuracao())
        itens = (
            (await sessao_db.execute(select(ExportacaoItem).order_by(ExportacaoItem.ordem)))
            .scalars()
            .all()
        )
        await sessao_db.execute(
            update(ExportacaoItem).where(ExportacaoItem.id == itens[0].id).values(origem_id=de_b.id)
        )
        await sessao_db.execute(
            update(ExportacaoItem)
            .where(ExportacaoItem.id == itens[1].id)
            .values(origem="documentos_recebidos", origem_id=recebido_b.id)
        )
        await sessao_db.commit()
        async with obter_sessionmaker()() as sessao:
            assert await processamento.montar(sessao, pegado, configuracao())
        arquivo, corpo, _ = await baixar(cliente, cenario["a"]["cab"], pedido["id"])
        assert proc(chave("55", 90)).encode() not in b"".join(
            arquivo.read(n) for n in arquivo.namelist()
        )
        assert chave("55", 91).encode() not in corpo
        dados = manifesto(arquivo)
        assert dados["contagem"]["descartados"] == {"documento_apagado": 2}
        assert dados["contagem"]["documentos"] == 3


class TestSituacao:
    def test_cstat_de_xml_ilegivel_cai_no_codigo_da_linha(self) -> None:
        ilegivel = FiscalDocument(xml_autorizado="<nfeProc><sem-fim>", codigo_status="100")
        assert processamento._cstat(ilegivel) == "100"
        ilegivel.codigo_status = "AUTORIZADA"
        assert processamento._cstat(ilegivel) == ""

    def test_duplicidade_e_processamento_sao_pendentes_nao_rejeicao(self) -> None:
        for cstat in ("204", "539", "103", "105"):
            doc = FiscalDocument(xml_assinado="<NFe/>", codigo_status=cstat)
            assert processamento._arquivo_emitido(doc, False).situacao == "pendente"


class TestMemoriaLimitada:
    async def test_lote_grande_nao_carrega_o_lote_na_memoria(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """XML de ~100 KB, pouco compressíveis: 60 em junho e 180 em julho. O pico de memória do processamento de
        240 XML (24 MB) é praticamente o mesmo de 60 (6 MB) — não cresce com o lote — e fica bem abaixo do lote. O ZIP
        sai em várias partes e volta inteiro."""
        a = cenario["tenant_a"]
        await sessao_db.execute(delete(FiscalDocument))
        for lote in range(4):
            emitido = datetime(2026, 6 if lote == 0 else 7, 15, tzinfo=UTC)
            sessao_db.add_all(
                documento(
                    a,
                    TipoDocumento.NFE,
                    chave("55", 1000 + lote * 60 + n),
                    xml_autorizado=proc(
                        chave("55", 1000 + lote * 60 + n), corpo=os.urandom(50_000).hex()
                    ),
                    emitido_em=emitido,
                )
                for n in range(60)
            )
            await sessao_db.commit()
        monkeypatch.setattr(processamento, "PAGINA", 10)
        so_junho = await pedir(
            cliente, cenario["a"]["cab"], incluir_eventos=False, fim="2026-06-30T23:59:59Z"
        )
        o_ano = (await pedir(cliente, cenario["a"]["cab"], incluir_eventos=False)).json()
        assert so_junho.status_code == 201

        picos = []
        for _ in range(2):
            tracemalloc.start()
            try:
                # Um pedido por execução: o laço para no máximo, sem pegar o seguinte.
                feitos = await processamento.processar_fila(
                    obter_sessionmaker(), configuracao(), maximo=1
                )
                _, pico = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            assert [d for _, d in feitos] == ["concluida"]
            picos.append(pico)
        pico_60, pico_240 = picos
        assert pico_240 < pico_60 * 1.5, f"pico {pico_240} com 240 XML contra {pico_60} com 60"
        assert pico_240 < 24_000_000 / 2

        exportacao = await sessao_db.get(Exportacao, uuid.UUID(o_ano["id"]))
        assert exportacao is not None and exportacao.partes > 5
        arquivo, corpo, _ = await baixar(cliente, cenario["a"]["cab"], o_ano["id"])
        assert sha256(corpo) == exportacao.arquivo_sha256
        dados = manifesto(arquivo)
        assert dados["contagem"]["documentos"] == 240
        for item in dados["itens"][:5]:
            assert sha256(arquivo.read(item["arquivo"])) == item["sha256"]


class TestDownloadEmFluxo:
    async def test_pedido_que_deixou_de_estar_pronto_interrompe(self, cenario, sessao_db) -> None:
        with pytest.raises(DownloadInterrompido):
            async for _ in _partes(uuid.uuid4(), cenario["tenant_a"]):
                pass

    async def test_parte_que_sumiu_interrompe(self, cliente, sessao_db, cenario) -> None:
        pedido = (await pedir(cliente, cenario["a"]["cab"])).json()
        await processar()
        await sessao_db.execute(update(Exportacao).values(partes=Exportacao.partes + 1))
        await sessao_db.commit()
        recebidas = []
        with pytest.raises(DownloadInterrompido):
            async for parte in _partes(uuid.UUID(pedido["id"]), cenario["tenant_a"]):
                recebidas.append(parte)
        assert recebidas


class TestZipFluxo:
    def test_segmento_seguro(self) -> None:
        assert segmento_seguro("../a/b\\c..d", vazio="v") == "a_b_c_d"
        assert segmento_seguro(None, vazio="v") == "v"
        assert segmento_seguro("ÇÃ", vazio="v") == "v"
        assert len(segmento_seguro("9" * 100, vazio="v")) == 60

    def test_parte_de_tamanho_invalido(self) -> None:
        with pytest.raises(ValueError):
            FluxoZip(0, datetime(2026, 1, 1, tzinfo=UTC))
        fluxo = FluxoZip(1, datetime(1970, 1, 1, tzinfo=UTC))
        fluxo.flush()
        fluxo.close()
        fluxo.escrever("a.xml", b"<a/>")
        fluxo.fechar()
        assert b"".join(fluxo.retirar(final=True))[:2] == b"PK"
