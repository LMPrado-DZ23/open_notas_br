"""Exportação de XML em lote (V7 §10.9, ADR 0025) — PostgreSQL real, sem rede.

Pedido → fila → ZIP: conteúdo byte a byte, manifesto com SHA-256 e contagem conferível, situação e eventos,
filtros, nomes seguros, repetição idempotente (também concorrente), limite por tenant, cancelamento e expiração.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.db.models.enums import TipoDocumento
from app.db.models.exportacao import Exportacao, ExportacaoItem, ExportacaoParte
from app.db.models.invoice import (
    FiscalDocument,
    Invoice,
    InvoiceEvent,
    NfeEventoRTC,
    NfeManifestacao,
)
from sqlalchemy import func, select, update

from tests.exportacao_comum import (
    CNPJ,
    baixar,
    chave,
    delegar,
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
    a, b = dados["tenant_a"], dados["tenant_b"]
    nfe = documento(a, TipoDocumento.NFE, chave("55", 1), xml_autorizado=proc(chave("55", 1)))
    nfe_cancelada = documento(
        a, TipoDocumento.NFE, chave("55", 2), xml_autorizado=proc(chave("55", 2))
    )
    nfe_cancelada.codigo_status = "CANCELADA"
    nfce_rejeitada = documento(
        a, TipoDocumento.NFCE, chave("65", 3), codigo_status="225", protocolo="135260000000009"
    )
    nfce_denegada = documento(
        a, TipoDocumento.NFCE, chave("65", 4), xml_autorizado=proc(chave("65", 4), "302")
    )
    nfe_pendente = documento(a, TipoDocumento.NFE, chave("55", 5), codigo_status="SEM_CONF")
    cte = documento(a, TipoDocumento.CTE, chave("57", 6), xml_autorizado=proc(chave("57", 6)))
    nfse = documento(
        a, TipoDocumento.NFSE, None, xml_autorizado="<NFSe><infNFSe>serviço</infNFSe></NFSe>"
    )
    fora_do_periodo = documento(
        a,
        TipoDocumento.NFE,
        chave("55", 7),
        xml_autorizado=proc(chave("55", 7)),
        emitido_em=datetime(2025, 6, 1, tzinfo=UTC),
    )
    sem_xml = documento(a, TipoDocumento.MDFE, chave("58", 8), xml_assinado=None)
    de_b = documento(b, TipoDocumento.NFE, chave("55", 9), xml_autorizado=proc(chave("55", 9)))
    sessao_db.add_all(
        [
            *(nfe, nfe_cancelada, nfce_rejeitada, nfce_denegada, nfe_pendente, cte, nfse),
            *(fora_do_periodo, sem_xml, de_b),
        ]
    )
    fatura = Invoice(
        tenant_id=a,
        idempotency_key="exp-nfse-1",
        valor_servico="10.00",
        descricao_servico="Servico",
    )
    sessao_db.add(fatura)
    await sessao_db.flush()
    nfse.invoice_id = fatura.id
    sessao_db.add_all(
        [
            evento(a, nfe_cancelada.id, "110111"),
            evento(a, nfe.id, "110110", proc_evento=None),
            evento(a, cte.id, "110110", cstat="999"),
            NfeEventoRTC(
                tenant_id=a,
                chave=nfe.chave,
                tipo_evento="112110",
                sequencia=1,
                cstat="135",
                xml_evento="<evento><rtc/></evento>",
            ),
            InvoiceEvent(
                tenant_id=a,
                invoice_id=fatura.id,
                fiscal_document_id=nfse.id,
                tipo="cancelamento",
                sequencia=1,
                status="registrado",
                xml_evento="<evento><nfse-cancelada/></evento>",
            ),
            recebido(a, chave("55", 20)),
            recebido(a, chave("55", 21), situacao="cancelada", completo=False),
            recebido(a, chave("57", 22), modelo="cte"),
            recebido(b, chave("55", 23)),
            DistribuicaoDfeDocumento(
                tenant_id=a,
                documento="nfe",
                cnpj=CNPJ,
                ambiente="2",
                nsu="000000000000002",
                schema="procEventoNFe_v1.00.xsd",
                chave=chave("55", 21),
                xml="<procEventoNFe><cancelamento/></procEventoNFe>",
            ),
            NfeManifestacao(
                tenant_id=a,
                chave=chave("55", 20),
                tipo_evento="210210",
                sequencia=1,
                cstat="135",
                xml_evento="<evento><ciencia/></evento>",
            ),
        ]
    )
    await sessao_db.commit()
    dados["docs"] = {
        "nfe": nfe,
        "nfe_cancelada": nfe_cancelada,
        "nfce_rejeitada": nfce_rejeitada,
        "nfce_denegada": nfce_denegada,
        "nfe_pendente": nfe_pendente,
        "cte": cte,
        "nfse": nfse,
        "de_b": de_b,
    }
    return dados


async def _concluir(cliente, cab: dict, **campos) -> dict:
    pedido = await pedir(cliente, cab, **campos)
    assert pedido.status_code == 201, pedido.text
    await processar()
    detalhe = await cliente.get(f"/v1/exportacoes/{pedido.json()['id']}", headers=cab)
    assert detalhe.status_code == 200, detalhe.text
    assert detalhe.json()["estado"] == "concluida", detalhe.json()
    return detalhe.json()


class TestConteudo:
    async def test_manifestacao_entra_uma_vez_com_a_nota_guardada_para_dois_cnpj(
        self, cliente, sessao_db, cenario
    ) -> None:
        """A mesma NF-e em dois CNPJ do tenant divide a manifestação, que é da chave (Codex, PR #223)."""
        copia = recebido(cenario["tenant_a"], chave("55", 20))
        copia.cnpj = "11222333000262"
        await sessao_db.execute(
            update(NfeManifestacao).values(proc_evento="<procEventoNFe><ciencia/></procEventoNFe>")
        )
        outro_ambiente = NfeManifestacao(
            tenant_id=cenario["tenant_a"],
            chave=chave("55", 20),
            tipo_evento="210200",
            sequencia=1,
            ambiente="1",
            cstat="135",
            xml_evento="<evento><confirmacao/></evento>",
        )
        sessao_db.add_all([copia, outro_ambiente])
        await sessao_db.commit()

        detalhe = await _concluir(cliente, cenario["a"]["cab"], documentos=["nfe"])

        arquivo, _corpo, _resposta = await baixar(cliente, cenario["a"]["cab"], detalhe["id"])
        da_nota = [i for i in manifesto(arquivo)["itens"] if i["chave"] == chave("55", 20)]
        assert [i["tipo"] for i in da_nota].count("documento") == 2
        eventos = [arquivo.read(i["arquivo"]) for i in da_nota if i["tipo"] == "evento"]
        # Uma vez só, com a prova do registro, e a do outro ambiente não acompanha esta nota.
        assert sorted(eventos) == [
            b"<evento><ciencia/></evento>",
            b"<procEventoNFe><ciencia/></procEventoNFe>",
        ]
        assert {i["situacao"] for i in da_nota if i["tipo"] == "evento"} == {"registrado"}

    @pytest.mark.parametrize("cstat", [None, "573"])
    async def test_manifestacao_sem_prova_sai_como_pendente(
        self, cliente, sessao_db, cenario, cstat
    ) -> None:
        await sessao_db.execute(update(NfeManifestacao).values(cstat=cstat))
        await sessao_db.commit()
        detalhe = await _concluir(cliente, cenario["a"]["cab"], documentos=["nfe"])
        arquivo, _corpo, _resposta = await baixar(cliente, cenario["a"]["cab"], detalhe["id"])
        [evento] = [
            i
            for i in manifesto(arquivo)["itens"]
            if i["chave"] == chave("55", 20) and i["tipo"] == "evento"
        ]
        assert evento["situacao"] == "pendente"

    async def test_zip_tem_cada_xml_byte_a_byte_e_manifesto_conferivel(
        self, cliente, sessao_db, cenario
    ) -> None:
        detalhe = await _concluir(cliente, cenario["a"]["cab"])
        arquivo, corpo, resposta = await baixar(cliente, cenario["a"]["cab"], detalhe["id"])

        # Integridade do arquivo inteiro: cabeçalho, detalhe e bytes recebidos dizem o mesmo.
        assert sha256(corpo) == detalhe["arquivo"]["sha256"] == resposta.headers["x-arquivo-sha256"]
        assert len(corpo) == detalhe["arquivo"]["bytes"]
        assert resposta.headers["content-type"] == "application/zip"
        assert arquivo.testzip() is None

        dados = manifesto(arquivo)
        nomes = set(arquivo.namelist()) - {"manifesto.json"}
        # Contagem conferível: cada arquivo do ZIP está no manifesto e vice-versa, com o SHA-256 do conteúdo.
        assert {i["arquivo"] for i in dados["itens"]} == nomes
        assert dados["contagem"]["arquivos"] == len(nomes) == len(dados["itens"])
        assert dados["contagem"] == detalhe["contagem"]
        for item in dados["itens"]:
            conteudo = arquivo.read(item["arquivo"])
            assert sha256(conteudo) == item["sha256"]
            assert len(conteudo) == item["bytes"]
        por_documento = {i["arquivo"]: i for i in dados["itens"] if i["tipo"] == "documento"}
        assert dados["contagem"]["documentos"] == len(por_documento)
        assert dados["contagem"]["eventos"] == len(dados["itens"]) - len(por_documento)

        # Byte a byte como foi guardado (o acento ocupa dois bytes em UTF-8).
        docs = cenario["docs"]
        nfe = next(
            i
            for i in dados["itens"]
            if i["chave"] == docs["nfe"].chave and i["tipo"] == "documento"
        )
        assert arquivo.read(nfe["arquivo"]) == docs["nfe"].xml_autorizado.encode("utf-8")

        # O manifesto diz o que é autorizado, cancelado, denegado, rejeitado ou sem desfecho.
        situacao = {i["chave"]: i["situacao"] for i in por_documento.values() if i["chave"]}
        assert situacao[docs["nfe"].chave] == "autorizado"
        assert situacao[docs["nfe_cancelada"].chave] == "cancelado"
        assert situacao[docs["nfce_rejeitada"].chave] == "rejeitado"
        assert situacao[docs["nfce_denegada"].chave] == "denegado"
        assert situacao[docs["nfe_pendente"].chave] == "pendente"
        rejeitada = next(
            i for i in por_documento.values() if i["chave"] == docs["nfce_rejeitada"].chave
        )
        # Rejeição com protocolo gravado não vira autorização: sai o XML assinado, com o cStat da rejeição.
        assert rejeitada["xml"] == "xml_assinado" and rejeitada["cstat"] == "225"
        assert (
            next(i for i in por_documento.values() if i["documento"] == "nfse")["situacao"]
            == "cancelado"
        )
        assert dados["contagem"]["por_situacao"] == {
            "autorizado": 4,
            "cancelado": 3,
            "denegado": 1,
            "pendente": 1,
            "rejeitado": 1,
        }
        assert dados["contagem"]["descartados"] == {"sem_xml": 1}

        # Eventos: cancelamento (pedido e prova), carta de correção, RTC, NFS-e, distribuição e manifestação.
        eventos = [i for i in dados["itens"] if i["tipo"] == "evento"]
        assert {(i["evento"], i["xml"], i["situacao"]) for i in eventos} == {
            ("110111", "xml_evento", "registrado"),
            ("110111", "proc_evento", "registrado"),
            ("110110", "xml_evento", "registrado"),
            ("110110", "xml_evento", "rejeitado"),
            ("110110", "proc_evento", "rejeitado"),
            ("112110", "xml_evento", "registrado"),
            ("cancelamento", "xml_evento", "registrado"),
            ("distribuicao", "xml", "registrado"),
            ("210210", "xml_evento", "registrado"),
        }

        # Fora do período, de outro tenant e sem XML: não entram.
        chaves = {i["chave"] for i in dados["itens"]}
        assert chave("55", 7) not in chaves and chave("55", 9) not in chaves
        assert chave("55", 23) not in chaves
        assert dados["tenant_id"] == str(cenario["tenant_a"])

    async def test_filtros_de_situacao_documento_direcao_e_sem_eventos(
        self, cliente, cenario
    ) -> None:
        cab = cenario["a"]["cab"]
        canceladas = await _concluir(cliente, cab, situacoes=["cancelado"], documentos=["nfe"])
        dados = manifesto((await baixar(cliente, cab, canceladas["id"]))[0])
        documentos = [i for i in dados["itens"] if i["tipo"] == "documento"]
        assert {(i["documento"], i["direcao"], i["situacao"]) for i in documentos} == {
            ("nfe", "emitidos", "cancelado"),
            ("nfe", "recebidos", "cancelado"),
        }
        assert dados["contagem"]["descartados"]["situacao_fora_do_filtro"] == 3

        recebidos = await _concluir(
            cliente, cab, direcoes=["recebidos"], documentos=["cte"], incluir_eventos=False
        )
        dados = manifesto((await baixar(cliente, cab, recebidos["id"]))[0])
        assert [(i["documento"], i["direcao"], i["tipo"]) for i in dados["itens"]] == [
            ("cte", "recebidos", "documento")
        ]
        assert dados["filtros"]["incluir_eventos"] is False

    async def test_recebidos_so_de_documento_sem_distribuicao_nao_consulta_a_fonte(
        self, cliente, cenario
    ) -> None:
        """NFC-e e CT-e OS não chegam por distribuição: pedir só eles em `recebidos` dá ZIP só com o manifesto."""
        detalhe = await _concluir(
            cliente, cenario["a"]["cab"], direcoes=["recebidos"], documentos=["nfce", "cteos"]
        )
        arquivo = (await baixar(cliente, cenario["a"]["cab"], detalhe["id"]))[0]
        assert arquivo.namelist() == ["manifesto.json"]
        assert manifesto(arquivo)["contagem"]["arquivos"] == 0

    async def test_nome_hostil_vira_nome_seguro(self, cliente, sessao_db, cenario) -> None:
        a = cenario["tenant_a"]
        hostil = recebido(a, "../../etc/passwd\\..\x01Ç:*?" + "9" * 20)
        sessao_db.add(hostil)
        await sessao_db.commit()
        detalhe = await _concluir(cliente, cenario["a"]["cab"], direcoes=["recebidos"])
        arquivo = (await baixar(cliente, cenario["a"]["cab"], detalhe["id"]))[0]
        for nome in arquivo.namelist():
            assert not nome.startswith("/") and "\\" not in nome and ".." not in nome, nome
            assert nome.isascii() and nome.isprintable(), nome
        dados = manifesto(arquivo)
        do_hostil = next(i for i in dados["itens"] if i["chave"] == hostil.chave)
        assert do_hostil["arquivo"].startswith("recebidos/nfe/")
        assert do_hostil["arquivo"].endswith("-etc_passwd_9999999999" + "9" * 10 + ".xml")

    async def test_resumo_recebido_sai_como_resumo(self, cliente, cenario) -> None:
        detalhe = await _concluir(cliente, cenario["a"]["cab"], direcoes=["recebidos"])
        dados = manifesto((await baixar(cliente, cenario["a"]["cab"], detalhe["id"]))[0])
        resumo = next(
            i for i in dados["itens"] if i["chave"] == chave("55", 21) and i["tipo"] == "documento"
        )
        assert (resumo["xml"], resumo["situacao"]) == ("xml_resumo", "cancelado")


class TestPedido:
    async def test_pedido_igual_devolve_o_mesmo_e_concorrente_nao_duplica(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab = cenario["a"]["cab"]
        respostas = await asyncio.gather(
            *(pedir(cliente, cab, documentos=["nfe"]) for _ in range(2))
        )
        assert sorted(r.status_code for r in respostas) == [200, 201]
        assert respostas[0].json()["id"] == respostas[1].json()["id"]
        # Mesmo conteúdo em outra ordem e com outro fuso é o mesmo pedido.
        de_novo = await pedir(
            cliente,
            cab,
            documentos=["nfe", "nfe"],
            inicio="2026-01-01T03:00:00+00:00",
            fim="2027-01-01T02:59:59Z",
        )
        assert de_novo.status_code == 200 and de_novo.json()["id"] == respostas[0].json()["id"]
        total = await sessao_db.scalar(select(func.count()).select_from(Exportacao))
        assert total == 1

    async def test_limite_por_tenant_conta_dono_e_delegado(self, cliente, cenario) -> None:
        cab = cenario["a"]["cab"]
        assert (await pedir(cliente, cab, documentos=["nfe"])).status_code == 201
        contador = await delegar(cliente, cenario["a"], cenario["contador_c"])
        assert (await pedir(cliente, contador["cab"], documentos=["cte"])).status_code == 201
        terceiro = await pedir(cliente, cab, documentos=["mdfe"])
        assert terceiro.status_code == 429, terceiro.text
        assert terceiro.json()["codigo"] == "EXPORTACAO_LIMITE"
        # Outro tenant tem o próprio limite.
        assert (await pedir(cliente, cenario["b"]["cab"])).status_code == 201

    async def test_periodo_invertido_e_corpo_invalido(self, cliente, cenario) -> None:
        invertido = await pedir(
            cliente, cenario["a"]["cab"], inicio="2026-02-01T00:00:00Z", fim="2026-01-01T00:00:00Z"
        )
        assert invertido.status_code == 422
        sem_fuso = await pedir(cliente, cenario["a"]["cab"], inicio="2026-01-01T00:00:00")
        assert sem_fuso.status_code == 422

    async def test_progresso_antes_do_worker_e_download_cedo_da_409(self, cliente, cenario) -> None:
        cab = cenario["a"]["cab"]
        pedido = (await pedir(cliente, cab)).json()
        assert pedido["estado"] == "pendente" and pedido["arquivo"] is None
        assert pedido["progresso"] == {"total_itens": 0, "itens_processados": 0}
        cedo = await cliente.get(f"/v1/exportacoes/{pedido['id']}/arquivo", headers=cab)
        assert cedo.status_code == 409 and cedo.json()["codigo"] == "EXPORTACAO_NAO_CONCLUIDA"
        await processar()
        pronto = (await cliente.get(f"/v1/exportacoes/{pedido['id']}", headers=cab)).json()
        assert pronto["progresso"]["total_itens"] == pronto["progresso"]["itens_processados"] == 11
        assert pronto["etapa"] == "fim" and pronto["expira_em"] is not None
        lista = (await cliente.get("/v1/exportacoes", headers=cab)).json()
        assert [e["id"] for e in lista] == [pedido["id"]]

    async def test_cancelar_apaga_a_copia_e_nao_o_xml_fiscal(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab = cenario["a"]["cab"]
        detalhe = await _concluir(cliente, cab)
        cancelada = await cliente.delete(f"/v1/exportacoes/{detalhe['id']}", headers=cab)
        assert cancelada.status_code == 200 and cancelada.json()["estado"] == "cancelada"
        assert cancelada.json()["arquivo"] is None
        partes = await sessao_db.scalar(select(func.count()).select_from(ExportacaoParte))
        itens = await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem))
        assert partes == itens == 0
        assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 10
        download = await cliente.get(f"/v1/exportacoes/{detalhe['id']}/arquivo", headers=cab)
        assert download.status_code == 409
        # Cancelar de novo não muda nada; e o mesmo pedido pode ser feito outra vez.
        assert (await cliente.delete(f"/v1/exportacoes/{detalhe['id']}", headers=cab)).json()[
            "estado"
        ] == "cancelada"
        assert (await pedir(cliente, cab)).status_code == 201
        acoes = (await sessao_db.execute(select(AuditoriaEvento.acao))).scalars().all()
        assert "exportacao.cancelar" in acoes


class TestExpiracao:
    async def test_vencida_responde_410_e_apaga_a_copia(self, cliente, sessao_db, cenario) -> None:
        cab = cenario["a"]["cab"]
        detalhe = await _concluir(cliente, cab)
        await sessao_db.execute(
            update(Exportacao).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        download = await cliente.get(f"/v1/exportacoes/{detalhe['id']}/arquivo", headers=cab)
        assert download.status_code == 410 and download.json()["codigo"] == "EXPORTACAO_EXPIRADA"
        assert (await cliente.get(f"/v1/exportacoes/{detalhe['id']}", headers=cab)).json()[
            "estado"
        ] == "expirada"
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoParte)) == 0
        # O mesmo pedido pode ser feito de novo depois de expirar.
        assert (await pedir(cliente, cab)).status_code == 201

    async def test_detalhe_vencido_expira_na_hora_e_o_download_depois_da_410(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab = cenario["a"]["cab"]
        detalhe = await _concluir(cliente, cab)
        await sessao_db.execute(
            update(Exportacao).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        visto = (await cliente.get(f"/v1/exportacoes/{detalhe['id']}", headers=cab)).json()
        assert visto["estado"] == "expirada" and visto["arquivo"] is None
        download = await cliente.get(f"/v1/exportacoes/{detalhe['id']}/arquivo", headers=cab)
        assert download.status_code == 410

    async def test_detalhe_e_pedido_igual_expiram_na_hora(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab = cenario["a"]["cab"]
        detalhe = await _concluir(cliente, cab)
        await sessao_db.execute(
            update(Exportacao).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        de_novo = await pedir(cliente, cab)
        assert de_novo.status_code == 201 and de_novo.json()["id"] != detalhe["id"]
        estados = (
            (await sessao_db.execute(select(Exportacao.estado).order_by(Exportacao.created_at)))
            .scalars()
            .all()
        )
        assert estados == ["expirada", "pendente"]

    async def test_cron_expira_as_vencidas(self, cliente, sessao_db, cenario) -> None:
        from app.worker.main import expirar_exportacoes

        cab = cenario["a"]["cab"]
        await _concluir(cliente, cab)
        assert (await expirar_exportacoes({}))["expiradas"] == 0
        await sessao_db.execute(
            update(Exportacao).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        assert (await expirar_exportacoes({}))["expiradas"] == 1
        assert await sessao_db.scalar(select(func.count()).select_from(ExportacaoItem)) == 0


class TestWorkerJob:
    async def test_job_do_worker_processa_a_fila(self, cliente, cenario) -> None:
        from app.worker.main import WorkerSettings, processar_exportacoes

        nomes = {getattr(c.coroutine, "__name__", "") for c in WorkerSettings.cron_jobs}
        assert {"processar_exportacoes", "expirar_exportacoes"} <= nomes
        await pedir(cliente, cenario["a"]["cab"])
        assert await processar_exportacoes({}) == {"processadas": 1}
        assert await processar_exportacoes({}) == {"processadas": 0}
