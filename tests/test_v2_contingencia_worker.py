"""O worker regulariza sozinho o que o `/v2` emitiu em contingência (`app.contingencia.regularizacao_v2`, ONB-043 e 060)."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.contingencia import regularizacao_nfce, regularizacao_v2
from app.contingencia import servico as contingencia
from app.core import retorno_de_evento
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusWebhook
from app.db.models.invoice import FiscalDocument
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.tenants import chaves
from sqlalchemy import delete, func, select, update

from tests.contingencia_v2_comum import (
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cai,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    epec,
    recusa,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import pedido
from tests.test_contingencia_nfe import _pedido as pedido_v1

ZERO = dict.fromkeys(("autorizadas", "rejeitadas", "adiadas", "bloqueadas", "falhas", "avisos"), 0)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    return autoridade


async def _emitida(cliente, tenant, modelo: str, tp_emis: str, **extra) -> dict:
    resposta = await emitir(
        cliente, tenant, modelo, corpo_em_contingencia(modelo, tp_emis, **extra)
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _linha(sessao_db) -> DocumentoContingencia:
    return await sessao_db.scalar(
        select(DocumentoContingencia).execution_options(populate_existing=True)
    )


@pytest.mark.parametrize(("modelo", "tp_emis"), [("nfe", "4"), ("nfe", "5")])
async def test_onb_043_060_104_worker_transmite_e_avisa_a_saida(
    modelo, tp_emis, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _emitida(cliente, tenant_pronto, modelo, tp_emis)
    assert await rodar_worker(sefaz) == {**ZERO, "autorizadas": 1}
    final = (await rota(cliente, tenant_pronto, modelo, doc["referencia"])).json()
    assert final["estado"] == "autorizado" and final["chave"] == doc["chave"]
    assert (await avisos(sessao_db, doc["referencia"]))[-1] == ("contingencia.saiu", "autorizado")
    assert (await _linha(sessao_db)).proxima_tentativa is None
    assert await rodar_worker(sefaz) == ZERO and sefaz.quantas("envio") == 1


async def test_onb_112_a_nfce_do_v2_sai_pela_fila_dela_com_o_mesmo_aviso(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _emitida(cliente, tenant_pronto, "nfce", "9")
    assert await rodar_worker(sefaz) == ZERO

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    async def rodar(**extra) -> dict[str, int]:
        async with obter_sessionmaker()() as sessao:
            return await regularizacao_nfce.processar_pendentes(
                sessao, transporte_de=lambda _s, _t: Transporte(), **extra
            )

    # Sem resposta: continua em contingência, sem aviso a mais; depois, autorizada e avisada.
    sefaz.envio = cai
    assert (await rodar(limite=1))["sem_confirmacao"] == 1
    lida = (await rota(cliente, tenant_pronto, "nfce", doc["referencia"])).json()
    assert lida["estado"] == "em_contingencia"
    assert len(await avisos(sessao_db, doc["referencia"])) == 2
    sefaz.envio = Autoridade().envio
    depois = datetime.now(UTC) + timedelta(hours=2)
    assert (await rodar(relogio=lambda: depois))["autorizadas"] == 1
    assert (await avisos(sessao_db, doc["referencia"]))[-1] == ("contingencia.saiu", "autorizado")


async def test_onb_070_documento_simulado_nao_entra_em_fila_nenhuma(
    cliente, tenant_pronto, sefaz
) -> None:
    for modelo, tp_emis in (("nfe", "4"), ("nfce", "9")):
        await _emitida(cliente, tenant_pronto, modelo, tp_emis, ambiente="simulacao")
    assert await rodar_worker(sefaz) == ZERO
    async with obter_sessionmaker()() as sessao:
        contagem = await regularizacao_nfce.processar_pendentes(sessao)
    assert set(contagem.values()) == {0} and sefaz.chamadas == []


async def test_documento_do_v1_continua_com_quem_o_emitiu(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=pedido_v1("5"),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "fsda-do-v1"},
    )
    assert resposta.status_code == 201, resposta.text
    assert await rodar_worker(sefaz) == ZERO and sefaz.chamadas == []


async def test_onb_104_worker_registra_o_epec_que_faltou_e_depois_transmite(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    assert (await emitir(cliente, tenant_pronto, "nfe", corpo)).status_code == 504
    sefaz.evento = epec()
    assert await rodar_worker(sefaz, limite=1) == {**ZERO, "adiadas": 1}
    lida = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert lida["estado"] == "em_contingencia" and sefaz.quantas("envio") == 0
    depois = datetime.now(UTC) + timedelta(hours=2)
    assert await rodar_worker(sefaz, relogio=lambda: depois) == {**ZERO, "autorizadas": 1}


async def test_onb_043_queda_espera_consulta_e_so_entao_reenvia(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _emitida(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = cai
    antes = datetime.now(UTC)
    assert await rodar_worker(sefaz) == {**ZERO, "adiadas": 1}
    linha = await _linha(sessao_db)
    assert linha.status == "sem_confirmacao"
    assert antes < linha.proxima_tentativa <= datetime.now(UTC) + timedelta(hours=1)
    # Na espera, o worker não insiste.
    assert await rodar_worker(sefaz) == ZERO

    sefaz.envio = Autoridade().envio
    depois = datetime.now(UTC) + timedelta(hours=2)
    assert await rodar_worker(sefaz, relogio=lambda: depois) == {**ZERO, "autorizadas": 1}
    assert [nome for nome, _, _ in sefaz.chamadas] == ["envio", "consulta", "envio"]
    final = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert final["estado"] == "autorizado"
    # ONB-060: a queda não mudou o estado, então não avisou nada.
    assert [tipo for tipo, _ in await avisos(sessao_db, doc["referencia"])] == [
        "documento.estado_alterado",
        "contingencia.entrou",
        "documento.estado_alterado",
        "contingencia.saiu",
    ]


async def test_onb_043_documento_reservado_nao_e_de_outro_worker(
    cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    """Entre a reserva e o envio a linha está sem trava: é a próxima tentativa gravada que a tira dos outros."""
    await _emitida(cliente, tenant_pronto, "nfe", "5")
    original, outros = regularizacao_v2.contingencia_v2.dar_um_passo, []

    async def passo(*args, **kwargs) -> None:
        if not outros:
            outros.append(None)
            outros[0] = await rodar_worker(sefaz)
        await original(*args, **kwargs)

    monkeypatch.setattr(regularizacao_v2.contingencia_v2, "dar_um_passo", passo)
    assert await rodar_worker(sefaz) == {**ZERO, "autorizadas": 1}
    assert outros == [ZERO]


async def test_onb_043_rejeitada_sai_da_fila(cliente, tenant_pronto, sefaz) -> None:
    doc = await _emitida(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = recusa("610")
    assert await rodar_worker(sefaz) == {**ZERO, "rejeitadas": 1}
    assert await rodar_worker(sefaz) == ZERO
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == "rejeitado"


async def test_onb_021_rejeitada_e_substituida_que_voltou_a_fila_nao_sai(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    doc = await _emitida(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = recusa("610")
    await rodar_worker(sefaz)
    sefaz.envio = Autoridade().envio
    nova = pedido(ambiente="homologacao", substitui_referencia=doc["referencia"], serie=2)
    assert (await emitir(cliente, tenant_pronto, "nfe", nova)).json()["estado"] == "autorizado"
    await sessao_db.execute(update(DocumentoContingencia).values(status="pendente"))
    await sessao_db.commit()
    envios = sefaz.quantas("envio")
    assert await rodar_worker(sefaz) == ZERO and sefaz.quantas("envio") == envios


async def test_onb_043_prazo_vencido_avisa_uma_vez_e_transmite(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _emitida(cliente, tenant_pronto, "nfe", "4")
    sefaz.envio = cai
    vencido = datetime.now(UTC) + timedelta(days=8)
    contagem = await rodar_worker(sefaz, relogio=lambda: vencido)
    assert contagem == {**ZERO, "adiadas": 1, "avisos": 1}
    sefaz.envio = Autoridade().envio
    mais = vencido + timedelta(hours=2)
    assert await rodar_worker(sefaz, relogio=lambda: mais) == {**ZERO, "autorizadas": 1}
    do_prazo = await sessao_db.scalar(
        select(func.count()).where(
            WebhookDelivery.tipo_evento == "contingencia.prazo_vencido",
            WebhookDelivery.status == StatusWebhook.PENDENTE,
        )
    )
    assert do_prazo == 1
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == "autorizado"


@pytest.mark.parametrize("bloqueio", ["escopo", "certificado"])
async def test_onb_070_worker_nao_transmite_o_que_a_rota_recusaria(
    bloqueio, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    chamadas = len(sefaz.chamadas)
    if bloqueio == "escopo":
        await sessao_db.execute(update(Tenant).values(api_key_escopos=["leitura"]))
    else:
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    agora = datetime.now(UTC)
    assert await rodar_worker(sefaz) == {**ZERO, "bloqueadas": 1}
    linha = await _linha(sessao_db)
    assert linha.proxima_tentativa > agora + timedelta(minutes=55)
    assert len(sefaz.chamadas) == chamadas


@pytest.mark.parametrize(("revogada", "esperado"), [(False, "autorizadas"), (True, "bloqueadas")])
async def test_worker_transmite_por_uma_adicional_com_emissao(
    revogada, esperado, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A principal só de leitura não segura a contingência enquanto outra chave em vigor da empresa puder emitir."""
    await _emitida(cliente, tenant_pronto, "nfe", "4")
    await sessao_db.execute(update(Tenant).values(api_key_escopos=["leitura"]))
    tenant_id = await sessao_db.scalar(select(DocumentoContingencia.tenant_id))
    chave, _ = await chaves.criar(
        sessao_db, tenant_id, nome="loja", escopos=["emissao"], expira_em=None, ator="teste"
    )
    if revogada:
        await chaves.revogar(sessao_db, tenant_id, chave.id, ator="teste")
    await sessao_db.commit()
    assert await rodar_worker(sefaz) == {**ZERO, esperado: 1}


async def test_onb_043_falha_inesperada_nao_trava_a_fila(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    for _ in range(2):
        await _emitida(cliente, tenant_pronto, "nfe", "5")
    normal, vezes = sefaz.envio, []

    def quebra_na_primeira(corpo: bytes) -> bytes:
        vezes.append(1)
        if len(vezes) == 1:
            raise RuntimeError("defeito")
        return normal(corpo)

    sefaz.envio = quebra_na_primeira
    contagem = await rodar_worker(sefaz)
    assert (contagem["falhas"], contagem["autorizadas"]) == (1, 1), contagem


async def test_onb_043_documento_apagado_durante_a_rodada(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await _emitida(cliente, tenant_pronto, "nfe", "5")

    async def apaga(**_: object) -> bytes:
        async with obter_sessionmaker()() as outra:
            await outra.execute(delete(FiscalDocument))
            await outra.commit()
        raise RuntimeError("defeito")

    assert (await rodar_worker(apaga))["falhas"] == 1
    assert await _linha(sessao_db) is None


async def test_onb_043_dois_workers_nao_transmitem_o_mesmo_documento(
    cliente, tenant_pronto, sefaz
) -> None:
    await _emitida(cliente, tenant_pronto, "nfe", "5")
    na_rede, liberar = asyncio.Event(), asyncio.Event()

    async def lento(**pedido_http) -> bytes:
        na_rede.set()
        await liberar.wait()
        return await sefaz(**pedido_http)

    primeiro = asyncio.create_task(rodar_worker(lento))
    await na_rede.wait()
    assert await rodar_worker(sefaz) == ZERO
    liberar.set()
    assert await primeiro == {**ZERO, "autorizadas": 1} and sefaz.quantas("envio") == 1


class ProcessoCaiu(BaseException):
    """O processo morre com o pedido na rede: nenhum `except Exception` do worker ou da rota roda."""


@pytest.fixture
def relogio(monkeypatch):
    """Um relógio só para a fila e para o prazo do envio em voo; `relogio.avancar` o move."""

    class Relogio:
        instante = datetime.now(UTC)

        def __call__(self) -> datetime:
            return self.instante

        def avancar(self, **quanto: int) -> None:
            self.instante += timedelta(**quanto)

    unico = Relogio()
    monkeypatch.setattr(retorno_de_evento, "agora", unico)
    return unico


def _morre(_corpo: bytes) -> bytes:
    raise ProcessoCaiu


async def _envio_abandonado(
    cliente, tenant, sefaz, sessao_db, relogio, servico: str, ao_morrer=_morre
) -> dict:
    """Uma NF-e cujo envio (`envio` ou `evento`, o EPEC) ficou marcado em voo por um worker que morreu na rede."""
    if servico == "evento":
        sefaz.evento = cai
        doc = corpo_em_contingencia("nfe", "4")
        assert (await emitir(cliente, tenant, "nfe", doc)).status_code == 504
    else:
        doc = await _emitida(cliente, tenant, "nfe", "5")
    setattr(sefaz, servico, ao_morrer)
    with pytest.raises(ProcessoCaiu):
        await rodar_worker(sefaz, relogio=relogio)
    assert contingencia.envio_vigente(await _linha(sessao_db))
    sefaz.chamadas.clear()
    return doc


@pytest.mark.parametrize("chegou", [False, True])
async def test_onb_043_worker_retoma_a_transmissao_abandonada(
    chegou, cliente, tenant_pronto, sefaz, sessao_db, relogio
) -> None:
    """A reserva do worker não revalida a marca de quem morreu: a chave é consultada, e só o 217 reenvia."""
    doc = await _envio_abandonado(cliente, tenant_pronto, sefaz, sessao_db, relogio, "envio")
    sefaz.envio = Autoridade().envio
    if chegou:
        documento = await sessao_db.scalar(select(FiscalDocument))
        sefaz.recebidas[documento.chave] = documento.xml_assinado.encode()
    # Com o prazo do envio ainda no futuro, ninguém mexe.
    assert await rodar_worker(sefaz, relogio=relogio) == ZERO and sefaz.chamadas == []

    rodadas = []
    for _ in range(3):
        relogio.avancar(minutes=10)
        rodadas.append(await rodar_worker(sefaz, relogio=relogio))
    assert rodadas == [{**ZERO, "autorizadas": 1}, ZERO, ZERO]
    esperadas = ["consulta"] if chegou else ["consulta", "envio"]
    assert [nome for nome, _, _ in sefaz.chamadas] == esperadas
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == "autorizado"


async def test_onb_104_worker_retoma_o_epec_abandonado(
    cliente, tenant_pronto, sefaz, sessao_db, relogio
) -> None:
    doc = await _envio_abandonado(cliente, tenant_pronto, sefaz, sessao_db, relogio, "evento")
    sefaz.evento = epec()
    assert await rodar_worker(sefaz, relogio=relogio) == ZERO and sefaz.chamadas == []

    rodadas = []
    for _ in range(3):
        relogio.avancar(minutes=10)
        rodadas.append(await rodar_worker(sefaz, relogio=relogio))
    assert rodadas == [{**ZERO, "adiadas": 1}, {**ZERO, "autorizadas": 1}, ZERO]
    assert [nome for nome, _, _ in sefaz.chamadas] == ["evento", "envio"]
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == "autorizado"


def _sem_chave(corpo: bytes) -> bytes:
    """573 que não diz de qual nota é (`chNFe` é opcional no `retEvento`)."""
    return re.sub(rb"<chNFe>\d+</chNFe>", b"", epec("573")(corpo))


@pytest.mark.parametrize(
    ("repetido", "protocolo"),
    [
        (epec("573"), "891260000000001"),
        (epec("573", None), None),
        (_sem_chave, None),
        (epec("485", None), None),
    ],
    ids=["573", "573-sem-protocolo", "573-sem-chave", "485"],
)
async def test_onb_104_epec_abandonado_que_ja_estava_registrado(
    repetido, protocolo, cliente, tenant_pronto, sefaz, sessao_db, relogio
) -> None:
    """O EPEC chegou e o processo morreu antes da resposta: o reenvio volta como duplicidade, e a nota segue."""
    registrados: list[str] = []

    def ambiente_nacional(corpo: bytes) -> bytes:
        if chave_de(corpo) in registrados:
            return repetido(corpo)
        registrados.append(chave_de(corpo))
        raise ProcessoCaiu

    doc = await _envio_abandonado(
        cliente, tenant_pronto, sefaz, sessao_db, relogio, "evento", ambiente_nacional
    )
    relogio.avancar(minutes=10)
    assert await rodar_worker(sefaz, relogio=relogio) == {**ZERO, "adiadas": 1}
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == ("em_contingencia" if protocolo else "situacao_incerta"), lida
    assert lida["contingencia"]["epec"]["nProt"] == protocolo

    relogio.avancar(minutes=10)
    assert await rodar_worker(sefaz, relogio=relogio) == {**ZERO, "autorizadas": 1}
    assert [nome for nome, _, _ in sefaz.chamadas] == ["evento", "envio"]
    assert registrados == [lida["chave"]]
    lida = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert lida["estado"] == "autorizado"
    assert (await _linha(sessao_db)).epec_protocolo == protocolo


@pytest.mark.parametrize("servico", ["envio", "evento"])
async def test_onb_043_a_marca_da_retomada_e_de_quem_envia(
    servico, cliente, tenant_pronto, sefaz, sessao_db, relogio, monkeypatch
) -> None:
    """Só reservada, a linha não diz que há envio; na rede diz, e nem outro worker nem a rota a tomam."""
    doc = await _envio_abandonado(cliente, tenant_pronto, sefaz, sessao_db, relogio, servico)
    setattr(sefaz, servico, getattr(Autoridade(), servico))
    relogio.avancar(minutes=10)
    original, reservada, na_rede = regularizacao_v2.contingencia_v2.dar_um_passo, [], []

    async def passo(*args, **kwargs) -> None:
        if not reservada:  # a rota, lá embaixo, também passa por aqui
            reservada.append(contingencia.envio_vigente(await _linha(sessao_db)))
            await sessao_db.rollback()
            reservada.append(await rodar_worker(sefaz, relogio=relogio))
        await original(*args, **kwargs)

    async def rede(**pedido_http) -> bytes:
        if not na_rede:
            na_rede.append(contingencia.envio_vigente(await _linha(sessao_db)))
            await sessao_db.rollback()
            na_rede.append(await rodar_worker(sefaz, relogio=relogio))
            resposta = await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/regularizar")
            na_rede.append((resposta.status_code, resposta.json()["codigo"]))
        return await sefaz(**pedido_http)

    monkeypatch.setattr(regularizacao_v2.contingencia_v2, "dar_um_passo", passo)
    await rodar_worker(rede, relogio=relogio, limite=1)
    assert reservada == [False, ZERO]
    assert na_rede == [True, ZERO, (409, "IDEMPOTENCIA_EM_ANDAMENTO")]
    assert sefaz.quantas(servico) == 1


async def test_onb_043_consulta_sem_resposta_na_retomada_nao_ressuscita_a_marca(
    cliente, tenant_pronto, sefaz, sessao_db, relogio
) -> None:
    """Sem veredito nada sai, a espera é a da fila, e a linha não volta a parecer em voo."""
    await _envio_abandonado(cliente, tenant_pronto, sefaz, sessao_db, relogio, "envio")
    sefaz.consulta = cai
    relogio.avancar(minutes=10)
    assert await rodar_worker(sefaz, relogio=relogio) == {**ZERO, "adiadas": 1}
    linha = await _linha(sessao_db)
    assert linha.status == "sem_confirmacao" and not contingencia.envio_vigente(linha)
    assert linha.proxima_tentativa == relogio() + regularizacao_v2.espera(
        relogio() - linha.emitido_em
    )
    assert sefaz.quantas("envio") == 0


@pytest.mark.parametrize(
    ("idade", "minutos"),
    [(-1, 1), (0, 1), (9, 1), (10, 5), (59, 5), (60, 15), (359, 15), (360, 60), (10_000, 60)],
)
def test_a_espera_cresce_com_a_idade_da_contingencia(idade, minutos) -> None:
    assert regularizacao_v2.espera(timedelta(minutes=idade)) == timedelta(minutes=minutos)


async def test_tarefa_do_worker_roda_a_fila_do_v2(cliente, tenant_pronto, monkeypatch) -> None:
    from app.worker import main

    monkeypatch.setattr("app.db.session.obter_sessionmaker_worker", obter_sessionmaker)
    assert await main.regularizar_contingencia_v2({}) == ZERO
    nomes = {getattr(c.coroutine, "__name__", "") for c in main.WorkerSettings.cron_jobs}
    assert "regularizar_contingencia_v2" in nomes
