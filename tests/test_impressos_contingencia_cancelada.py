"""O documento emitido em contingência que a consulta encontra já cancelado: a linha da contingência fecha na transação do
cancelamento, em qualquer modelo e por qualquer caminho, com um aviso de cada mudança."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.contingencia import desfecho, regularizacao_nfce
from app.core import resiliencia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.ops import WebhookDelivery
from app.db.session import obter_sessionmaker
from app.nfe import trilha_da_consulta
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tests import test_contrato_v2_reconsulta as r
from tests.contingencia_v2_comum import (
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cai,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import prot_nfe, situacao
from tests.contrato_v2_transportes_comum import autorizado, gravar, ler
from tests.contrato_v2_transportes_comum import emitir as emitir_transporte
from tests.test_contrato_v2_transportes import _offline
from tests.test_impressos_consulta import TRANSPORTES, _consultar, _gravado, _pdf, sefaz
from tests.test_impressos_consulta_trilha import AUTORIZACAO, _registro_v2
from tests.test_impressos_sinal_da_consulta import (
    _evento_nfe,
    _eventos,
    _lista,
    _proc_transporte,
    _reconciliar,
)

__all__ = ["sefaz"]

#: Modelo e, na nota, o `tpEmis`: EPEC e FS-DA na NF-e, off-line na NFC-e.
NOTAS = {"nfe-epec": ("nfe", "4"), "nfe-fsda": ("nfe", "5"), "nfce": ("nfce", "9")}
MODELOS = (*TRANSPORTES, *NOTAS)
ENTRADA = [
    ("documento.estado_alterado", "em_contingencia"),
    ("contingencia.entrou", "em_contingencia"),
]
SAIDA = [("documento.estado_alterado", "cancelado"), ("contingencia.saiu", "cancelado")]
CAMINHOS = ("v1", "v2", "worker", "leitura")


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@dataclass
class Caso:
    """Um documento em contingência, enviado sem resposta, que outro sistema já cancelou no autorizador."""

    cliente: Any
    tenant: dict[str, Any]
    slug: str
    chave: str
    referencia: str
    autorizador: Any

    async def v1(self) -> Any:
        if self.slug in TRANSPORTES:
            return await _consultar(self.cliente, self.tenant, TRANSPORTES[self.slug], self.chave)
        return await _reconciliar(self.cliente, self.tenant, self.slug, self.chave)

    async def v2(self) -> Any:
        return await rota(self.cliente, self.tenant, self.slug, self.referencia, "/reconsultar")

    async def worker(self, depois: timedelta = timedelta(hours=2)) -> dict[str, int]:
        quando = datetime.now(UTC) + depois
        if self.slug != "nfce":
            return await rodar_worker(self.autorizador, relogio=lambda: quando)

        async def enviar(**pedido: Any) -> bytes:
            return await self.autorizador(**pedido)

        transporte = type("Transporte", (), {"enviar": staticmethod(enviar)})()
        async with obter_sessionmaker()() as sessao:
            return await regularizacao_nfce.processar_pendentes(
                sessao, transporte_de=lambda _s, _t: transporte, relogio=lambda: quando
            )

    async def perguntar(self, pela: str) -> Any:
        return await {"v2": self.v2, "worker": self.worker}.get(pela, self.v1)()

    def envios(self) -> int:
        if self.slug in TRANSPORTES:
            return self.autorizador.envios["documento"]
        return self.autorizador.quantas("envio")


async def _em_contingencia(
    cliente, tenant, sefaz_, transporte_falso, sessao_db, modelo: str
) -> Caso:
    await com_webhook(cliente, tenant)
    if modelo in TRANSPORTES:
        corpo = _offline(modelo)
        resposta = await emitir_transporte(cliente, tenant, modelo, corpo)
        caso = Caso(cliente, tenant, modelo, "", corpo["referencia"], sefaz_)
        sefaz_.cai = True
    else:
        slug, tp_emis = NOTAS[modelo]
        await cadastrar_endpoints(sessao_db)
        autoridade = Autoridade()
        transporte_falso["impl"] = autoridade
        corpo = corpo_em_contingencia(slug, tp_emis)
        resposta = await emitir(cliente, tenant, slug, corpo)
        caso = Caso(cliente, tenant, slug, "", corpo["referencia"], autoridade)
        autoridade.envio = cai
    assert resposta.status_code == 201, resposta.text
    caso.chave = resposta.json()["chave"]
    sem = await rota(cliente, tenant, caso.slug, caso.referencia, "/regularizar")
    assert sem.status_code == 504, sem.text
    if modelo in TRANSPORTES:
        sefaz_.troca_na_consulta = _lista("101", _proc_transporte(modelo, caso.chave))
    else:
        digest = await r._digest(sessao_db, caso.chave)
        evento = _evento_nfe(caso.chave, autorizacao=AUTORIZACAO)
        caso.autorizador.consulta = lambda _corpo: situacao(
            caso.chave, cstat="101", protocolo=prot_nfe(caso.chave, digest), eventos=(evento,)
        )
    assert (await _linha()).status == "sem_confirmacao"
    assert await avisos(sessao_db, caso.referencia) == ENTRADA
    await _prazo("+ interval '90 days'")
    return caso


async def _prazo(quando: str) -> None:
    await gravar(f"UPDATE documentos_contingencia SET prazo_transmissao = now() {quando}")


async def _so_leitura() -> None:
    await gravar("""UPDATE tenants SET api_key_escopos = '["leitura"]'""")


async def _linha() -> DocumentoContingencia:
    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(DocumentoContingencia))).one()


async def _trilha(acao: str) -> list[AuditoriaEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(select(AuditoriaEvento).where(AuditoriaEvento.acao == acao))
        )


async def _prazos_vencidos() -> int:
    async with obter_sessionmaker()() as sessao:
        tipos = await sessao.scalars(select(WebhookDelivery.tipo_evento))
        return list(tipos).count(regularizacao_nfce.AVISO_PRAZO)


async def _conferir_fechada(caso: Caso, sessao_db, *, vencidos: int = 0) -> None:
    """Nada diz mais que o documento está pendente: a linha, as duas listas, a trilha e os avisos."""
    linha = await _linha()
    assert (linha.status, linha.proxima_tentativa) == ("autorizada", None)
    cab = caso.tenant["cabecalho"]
    for status in ("sem_confirmacao", "pendente"):
        lista = await caso.cliente.get(f"/v1/contingencia?status={status}", headers=cab)
        assert (lista.status_code, lista.json()) == (200, [])
    assert (await caso.cliente.get("/v2/pendentes", headers=cab)).json()["total"] == 0
    registro = await _registro_v2(caso.referencia)
    assert (registro.estado, registro.rejeicao) == ("cancelado", None)
    assert await avisos(sessao_db, caso.referencia) == ENTRADA + SAIDA
    (fechou,) = await _trilha("contingencia.sincronizar")
    assert (fechou.resultado, fechou.recurso_id) == ("cancelada", caso.chave)
    (cancelou,) = await _trilha(trilha_da_consulta.ACAO)
    assert fechou.ator == cancelou.ator
    assert await _prazos_vencidos() == vencidos


@pytest.mark.parametrize("vencido", [False, True], ids=["no prazo", "prazo vencido"])
@pytest.mark.parametrize("pela", CAMINHOS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_contingencia_ja_cancelada_fecha_a_linha_com_o_cancelamento(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, modelo, pela, vencido
) -> None:
    caso = await _em_contingencia(
        cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, modelo
    )
    envios = caso.envios()
    if vencido:
        await _prazo("- interval '1 day'")
    # A chave de leitura consulta o transporte. A nota ela não reconcilia (403): ali a troca da chave vem depois, e quem
    # encontra a linha é o worker, que não pode transmitir por ela.
    if pela == "leitura" and modelo in TRANSPORTES:
        await _so_leitura()
    await caso.perguntar(pela)
    if pela == "leitura":
        await _so_leitura()
    # Só o worker avisa o prazo, e antes de perguntar: até ali ninguém sabia que o documento chegou.
    vencidos = int(vencido and pela == "worker")
    await _conferir_fechada(caso, sessao_db, vencidos=vencidos)
    # Muito depois do prazo, a fila não acha nada; a repetição de quem perguntou não muda nem avisa.
    assert set((await caso.worker(timedelta(days=120))).values()) == {0}
    await caso.perguntar(pela)
    await _conferir_fechada(caso, sessao_db, vencidos=vencidos)
    assert caso.envios() == envios


@pytest.mark.parametrize("pela", ["v1", "v2", "worker"])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_queda_antes_de_cada_commit_nao_deixa_metade(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, monkeypatch, modelo, pela
) -> None:
    """O processo cai antes do 1º commit, depois antes do 2º, e assim até o pedido terminar. Entre uma queda e outra, ou
    nada foi gravado, ou tudo: documento, linha, registro, avisos e trilha."""
    caso = await _em_contingencia(
        cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, modelo
    )
    original: Callable[[AsyncSession], Awaitable[None]] = AsyncSession.commit
    quedas = 0
    for alvo in range(1, 12):
        feitos = 0

        async def commit(sessao: AsyncSession, alvo: int = alvo) -> None:
            nonlocal feitos, quedas
            feitos += 1
            if feitos == alvo:
                quedas += 1
                raise RuntimeError("queda antes do commit")
            await original(sessao)

        resiliencia.registro_padrao.resetar()
        with monkeypatch.context() as troca:
            troca.setattr(AsyncSession, "commit", commit)
            try:
                if pela == "worker":
                    await caso.worker(timedelta(hours=2 * alvo))
                else:
                    await caso.perguntar(pela)
            except RuntimeError as exc:
                assert str(exc) == "queda antes do commit"
        documento = await _gravado(caso.chave)
        if documento.xml_autorizado is None:
            assert (await _linha()).status == "sem_confirmacao"
            assert (await _registro_v2(caso.referencia)).estado == "em_contingencia"
            assert await avisos(sessao_db, caso.referencia) == ENTRADA
            assert await _eventos_de_cancelamento() == 0
            assert await _trilha("contingencia.sincronizar") == []
        else:
            linha = await _linha()
            assert linha.status == "autorizada"
            assert await avisos(sessao_db, caso.referencia) == ENTRADA + SAIDA
        if feitos < alvo:
            break
    assert quedas >= 1 and feitos < alvo
    await caso.perguntar(pela)
    await _conferir_fechada(caso, sessao_db)


async def _eventos_de_cancelamento() -> int:
    return sum(evento.tipo_evento == "110111" for evento in await _eventos())


@pytest.mark.parametrize("modelo", MODELOS)
async def test_linha_aberta_por_versao_anterior_fecha_sem_aviso_falso_de_prazo(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, modelo
) -> None:
    """O documento já tem a prova e a linha ficou aberta. O worker a fecha antes de olhar o prazo e o escopo da chave."""
    caso = await _em_contingencia(
        cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, modelo
    )
    await caso.v1()
    await gravar(
        "UPDATE documentos_contingencia SET status = 'sem_confirmacao', autorizado_em = NULL, "
        "prazo_transmissao = now() - interval '1 day'"
    )
    await _so_leitura()
    envios = caso.envios()
    feito = await caso.worker()
    assert {k: v for k, v in feito.items() if v} == {"autorizadas": 1}
    assert (await _linha()).status == "autorizada" and caso.envios() == envios
    assert await _prazos_vencidos() == 0
    assert await avisos(sessao_db, caso.referencia) == ENTRADA + SAIDA


async def test_a_linha_do_documento_so_do_v1_tambem_fecha(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db
) -> None:
    """Sem registro no `/v2`: não há aviso, e a linha fecha do mesmo jeito."""
    caso = await _em_contingencia(cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, "cte")
    await gravar("DELETE FROM documentos_v2")
    await caso.v1()
    assert (await _linha()).status == "autorizada"
    assert len(await _trilha("contingencia.sincronizar")) == 1
    assert await avisos(sessao_db, caso.referencia) == ENTRADA


async def test_fechar_a_linha_guarda_o_que_quem_chama_anotou_nela(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db
) -> None:
    """A linha é relida do banco com a trava: o que a transação já tinha anotado nela não se perde."""
    await _em_contingencia(cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, "cte")
    async with obter_sessionmaker()() as db:
        linha = (await db.scalars(select(DocumentoContingencia))).one()
        documento = await db.get_one(FiscalDocument, linha.fiscal_document_id)
        linha.tentativas = 7
        await desfecho.fechar_linha_do_cancelado(db, documento, ator="teste")
        await db.commit()
    linha = await _linha()
    assert (linha.status, linha.tentativas) == ("autorizada", 7)

    # Documento que a contingência já tinha resolvido e que só depois foi cancelado: a linha fica como estava.
    async with obter_sessionmaker()() as db:
        documento = await db.get_one(FiscalDocument, linha.fiscal_document_id)
        await desfecho.fechar_linha_do_cancelado(db, documento, ator="teste")
        await db.commit()
    assert (await _linha()).autorizado_em == linha.autorizado_em
    assert len(await _trilha("contingencia.sincronizar")) == 1


async def test_recusa_de_uma_tentativa_anterior_nao_fica_no_documento_cancelado(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db
) -> None:
    caso = await _em_contingencia(
        cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, "nfce"
    )
    await gravar("""UPDATE documentos_v2 SET rejeicao = '{"cStat": "105", "xMotivo": "x"}'""")
    await caso.v1()
    registro = await _registro_v2(caso.referencia)
    assert (registro.estado, registro.rejeicao) == ("cancelado", None)


# --------------------------------------------------------------------------- duplicidade (631) sem o evento


@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_duplicidade_do_cancelamento_nao_cancela_sem_o_evento_desta_autorizacao(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    """O 631 diz que há um cancelamento, sem dizer de qual autorização. Só o evento listado, que cita o `nProt`, prova."""
    await com_webhook(cliente, tenant_pronto)
    doc = await autorizado(cliente, tenant_pronto, modelo)
    chave, base = doc["chave"], f"/v2/{modelo}/documentos/{doc['referencia']}"
    sefaz.cstat_evento, sefaz.prova_do_evento = "631", False
    v1 = {"cteos": "cte-os", "cte-simplificado": "cte"}.get(modelo, modelo)
    pedido_v1 = await cliente.post(
        f"/v1/transportes/{v1}/{chave}/cancelar",
        json={"justificativa": "Cancelado a pedido do tomador do servico"},
        headers=tenant_pronto["cabecalho"],
    )
    assert pedido_v1.status_code == 200, pedido_v1.text
    corpo = pedido_v1.json()
    assert (corpo["aceito"], corpo["comprovado"], corpo["protocolo"]) == (True, False, None)

    async def conferir_pendente() -> None:
        assert (await _gravado(chave)).cancelado_em is None
        assert (await ler(cliente, tenant_pronto, base)).json()["estado"] == "cancelamento_pendente"
        lista = (await ler(cliente, tenant_pronto, "/v2/pendentes")).json()
        assert [(i["referencia"], i["estado"]) for i in lista["itens"]] == [
            (doc["referencia"], "cancelamento_pendente")
        ]
        assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "SITUAÇÃO A CONFIRMAR"

    await conferir_pendente()
    com_prova = _lista("101", _proc_transporte(modelo, chave))

    def de_outra(raiz: Any) -> None:
        com_prova(raiz)
        for citado in raiz.iterfind(".//{*}detEvento/*/{*}nProt"):
            citado.text = "152269999999999"

    sefaz.troca_na_consulta = de_outra
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    await conferir_pendente()
    sefaz.troca_na_consulta = com_prova
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    assert (await _gravado(chave)).cancelado_em is not None
    assert (await ler(cliente, tenant_pronto, base)).json()["estado"] == "cancelado"
    assert (await ler(cliente, tenant_pronto, "/v2/pendentes")).json()["total"] == 0
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"
    estados = [estado for _, estado in await avisos(sessao_db, doc["referencia"])]
    assert estados.count("cancelado") == 1


# --------------------------------------------------------------------------- o item que falha não para a fila


@pytest.mark.parametrize("defeito", ["xml", "banco"])
@pytest.mark.parametrize("modelo", ["cte", "nfe-fsda"])
async def test_item_que_falha_antes_da_transmissao_e_adiado_e_a_fila_segue(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, monkeypatch, modelo, defeito
) -> None:
    """O primeiro da fila falha no `sincronizar`: documento que não abre ou erro de banco, que quebra a transação."""
    if modelo == "cte":
        autorizador: Any = sefaz
        docs = [
            (
                await emitir_transporte(
                    cliente, tenant_pronto, "cte", _offline("cte", referencia=ref)
                )
            )
            for ref in ("a" * 32, "b" * 32)
        ]
    else:
        await cadastrar_endpoints(sessao_db)
        autorizador = transporte_falso["impl"] = Autoridade()
        docs = [
            await emitir(
                cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "5", referencia=ref)
            )
            for ref in ("a" * 32, "b" * 32)
        ]
    assert [d.status_code for d in docs] == [201, 201], [d.text for d in docs]
    ruim, sadio = (d.json()["chave"] for d in docs)
    await gravar(
        "UPDATE documentos_contingencia SET emitido_em = emitido_em - interval '1 minute' "
        f"WHERE chave = '{ruim}'"
    )
    if defeito == "xml":
        await gravar(
            f"UPDATE fiscal_documents SET xml_autorizado = '<nao abre' WHERE chave = '{ruim}'"
        )
    else:
        original = desfecho.sincronizar

        async def com_erro_de_banco(db: AsyncSession, **pedido: Any) -> bool:
            if pedido["linha"].chave == ruim:
                await db.execute(text("SELECT 1 / 0"))
            return await original(db, **pedido)

        monkeypatch.setattr(desfecho, "sincronizar", com_erro_de_banco)

    antes = datetime.now(UTC)
    feito = await rodar_worker(autorizador)
    # `avisos` fica de fora: o prazo do pedido do CT-e já venceu, e o do sadio é avisado.
    assert {k: v for k, v in feito.items() if v and k != "avisos"} == {
        "autorizadas": 1,
        "falhas": 1,
    }
    async with obter_sessionmaker()() as db:
        linhas = {item.chave: item for item in await db.scalars(select(DocumentoContingencia))}
    assert linhas[sadio].status == "autorizada"
    assert linhas[ruim].status == "pendente"
    assert linhas[ruim].proxima_tentativa >= antes + timedelta(minutes=59)
    assert not any((await rodar_worker(autorizador)).values())
