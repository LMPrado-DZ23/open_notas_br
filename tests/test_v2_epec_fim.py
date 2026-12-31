"""Fim da nota em EPEC cujo evento nunca foi registrado, com a outra nota da venda já autorizada (J47).

Dois 217 com a folga entre eles encerram a nota uma vez só, por qualquer caminho; o EPEC que aparece depois a reabre e o
emitente é avisado. Rota real, PostgreSQL real e o autorizador dublê de `tests.contingencia_v2_comum`.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.contingencia import servico
from app.contrato_v2 import venda
from app.core import auditoria, retorno_de_evento
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import identificador
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select, true, update

from tests.contingencia_v2_comum import (
    avisos,
    cai,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    epec,
    recusa,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import pedido, prot_nfe, situacao
from tests.ordem_das_travas_comum import gravador
from tests.test_contrato_v2_operacoes import _inutilizar, _pedido_inut
from tests.test_impressos_sinal_da_consulta import _evento_nfe
from tests.test_nfe_autorizada_com_alerta import protocolo_120, sefaz
from tests.test_v2_chave_cedida_contingencia import _gravar
from tests.test_v2_substituta_no_prazo import _autorizada_e_epec_sem_registro

__all__ = ["gravador", "sefaz"]

QUEM = ["worker", "regularizar", "reconsultar", "v1-transmitir", "v1-epec"]
FOLGA = timedelta(hours=1)
PROT_DA_NOTA = "152260000000077"
DE_OUTRO_XML = "A" * 27 + "="
PROTOCOLO = b"<nProt>891260000000001</nProt>"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
def relogio(monkeypatch):
    """O relógio do motor e o da fila; `relogio.avancar` o move."""

    class Relogio:
        instante = datetime.now(UTC)

        def __call__(self) -> datetime:
            return self.instante

        def avancar(self, quanto: timedelta) -> None:
            self.instante += quanto

    unico = Relogio()
    monkeypatch.setattr(retorno_de_evento, "agora", unico)
    return unico


def nao_consta(corpo: bytes) -> bytes:
    return situacao(chave_de(corpo), cstat="217")


@pytest.fixture
async def cena(cliente, tenant_pronto, sefaz, sessao_db, relogio, transporte_falso):
    """A autorizada, e B em EPEC sem resposta do evento, com fatura; a SEFAZ não conhece a chave de B."""
    await com_webhook(cliente, tenant_pronto)

    class Cena:
        cabecalho = tenant_pronto["cabecalho"]

        async def agir(self, quem: str, *, rede=None):
            """Um passo por um dos caminhos. No worker, a fila vence antes."""
            registro_padrao.resetar()
            if quem == "worker":
                await _gravar(update(DocumentoContingencia).values(proxima_tentativa=relogio()))
                return await rodar_worker(rede or sefaz, relogio=relogio)
            if quem.startswith("v1-"):
                return await cliente.post(
                    f"/v1/contingencia/{self.chave}/{quem[3:]}", headers=self.cabecalho
                )
            return await rota(cliente, tenant_pronto, "nfe", self.b, f"/{quem}")

        async def ler(self, ref: str | None = None) -> dict:
            return (await rota(cliente, tenant_pronto, "nfe", ref or self.b)).json()

        async def linha(self) -> DocumentoContingencia:
            async with obter_sessionmaker()() as sessao:
                return await sessao.scalar(
                    select(DocumentoContingencia).where(DocumentoContingencia.chave == self.chave)
                )

        async def documento(self) -> FiscalDocument:
            async with obter_sessionmaker()() as sessao:
                return await sessao.scalar(
                    select(FiscalDocument).where(FiscalDocument.chave == self.chave)
                )

        async def fatura(self) -> StatusFatura:
            async with obter_sessionmaker()() as sessao:
                return await sessao.scalar(
                    select(Invoice.status).where(Invoice.id == (await self.documento()).invoice_id)
                )

        async def trilha(self, acao: str) -> list[AuditoriaEvento]:
            async with obter_sessionmaker()() as sessao:
                return list(
                    await sessao.scalars(
                        select(AuditoriaEvento).where(AuditoriaEvento.acao == acao)
                    )
                )

        async def encerrar(self) -> None:
            await self.agir("regularizar")
            relogio.avancar(FOLGA)
            feito = await self.agir("regularizar")
            assert feito.json()["estado"] == "rejeitado", feito.text

        def enviados(self) -> tuple[int, int]:
            return sefaz.quantas("envio"), sefaz.quantas("evento")

    cena = Cena()
    cena.cliente, cena.transporte = cliente, transporte_falso
    cena.a, cena.b, cena.chave = await _autorizada_e_epec_sem_registro(
        cliente, tenant_pronto, sefaz, sessao_db, "sem-resposta"
    )
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == cena.chave)
        )
        fatura = Invoice(
            tenant_id=documento.tenant_id,
            idempotency_key="fatura-de-b",
            status=StatusFatura.PROCESSANDO,
            valor_servico=1,
            descricao_servico="venda",
        )
        sessao.add(fatura)
        await sessao.flush()
        documento.invoice_id = fatura.id
        # O estado que a emissão grava quando o evento fica sem resposta.
        await sessao.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == cena.b)
            .values(estado="situacao_incerta")
        )
        await sessao.commit()
    sefaz.consulta = nao_consta
    return cena


def _pendente(quem: str, feito) -> None:
    if quem == "worker":
        assert (feito["adiadas"], sum(feito.values())) == (1, 1), feito
    elif quem == "reconsultar":
        assert (feito.status_code, feito.json()["estado"]) == (200, "situacao_incerta"), feito.text
    else:
        assert (feito.status_code, feito.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")


@pytest.mark.parametrize("quem", QUEM)
async def test_dois_217_com_a_folga_encerram_uma_vez(cena, sessao_db, relogio, quem) -> None:
    antes, avisado = cena.enviados(), len(await avisos(sessao_db, cena.b))
    _pendente(quem, await cena.agir(quem))
    primeiro = relogio()
    assert (await cena.linha()).epec_ausente_desde == primeiro
    assert (await cena.ler())["estado"] == "situacao_incerta"
    relogio.avancar(FOLGA)

    feito = await cena.agir(quem)

    if quem == "worker":
        assert (feito["rejeitadas"], sum(feito.values())) == (1, 1), feito
    else:
        assert feito.status_code == 200, feito.text
    if quem == "v1-transmitir":
        dados = feito.json()
        assert (dados["cstat"], dados["motivo"], dados["autorizado"]) == ("217", "Situacao", False)
        assert dados["contingencia"]["status"] == "rejeitada" and dados["protocolo"] is None
    if quem == "v1-epec":
        assert (feito.json()["status"], feito.json()["ultimo_cstat"]) == ("rejeitada", "217")

    async def conferir() -> None:
        b = await cena.ler()
        assert (b["estado"], b["outra_nota_da_venda"]) == ("rejeitado", cena.a)
        assert (b["rejeicao"]["cStat"], b["rejeicao"]["xMotivo"]) == ("217", "Situacao")
        assert cena.a in b["rejeicao"]["motivo"] and "EPEC" in b["rejeicao"]["motivo"]
        assert b["contingencia"]["situacao"] == "rejeitada"
        linha, documento = await cena.linha(), await cena.documento()
        assert (linha.ultimo_cstat, linha.ultimo_motivo) == ("217", "Situacao")
        assert (documento.codigo_status, documento.mensagem_status) == ("217", "Situacao")
        assert await cena.fatura() is StatusFatura.REJEITADA
        ((evento),) = await cena.trilha("contingencia.encerrar")
        assert (evento.resultado, evento.recurso_id) == ("rejeitada", cena.chave)
        assert (evento.detalhe["chave"], evento.detalhe["cstat"]) == (cena.chave, "217")
        chave_a = (await cena.ler(cena.a))["chave"]
        for citado in (chave_a, primeiro.isoformat(), (primeiro + FOLGA).isoformat()):
            assert citado in evento.detalhe["motivo"]
        assert cena.a not in evento.detalhe["motivo"]  # a referência é texto livre do cliente
        assert (await avisos(sessao_db, cena.b))[avisado:] == [
            ("documento.estado_alterado", "rejeitado")
        ]

    await conferir()
    # Repetir por qualquer caminho devolve o mesmo desfecho, sem avisar outra vez e sem enviar nada.
    for outro in QUEM:
        repetido = await cena.agir(outro)
        assert outro == "worker" or repetido.status_code == 200, repetido.text
        await conferir()
    assert cena.enviados() == antes


@pytest.mark.parametrize("quem", QUEM)
async def test_sem_a_folga_os_217_nao_encerram(cena, relogio, quem) -> None:
    primeiro = relogio()
    for _ in range(3):
        _pendente(quem, await cena.agir(quem))
        relogio.avancar(timedelta(minutes=20) - timedelta(seconds=1))
    assert (await cena.linha()).epec_ausente_desde == primeiro
    assert (await cena.ler())["outra_nota_da_venda"] is None


async def test_a_ausencia_comeca_quando_a_primeira_resposta_chega(cena, sefaz, relogio) -> None:
    def demora(corpo: bytes) -> bytes:
        relogio.avancar(timedelta(seconds=20))
        return nao_consta(corpo)

    sefaz.consulta = demora
    await cena.agir("regularizar")
    assert (await cena.linha()).epec_ausente_desde == relogio()


async def test_a_folga_conta_ate_a_segunda_pergunta_sair(cena, sefaz, relogio) -> None:
    """A resposta que demora não completa a folga: a ausência é do instante da pergunta."""
    await cena.agir("regularizar")
    relogio.avancar(FOLGA - timedelta(seconds=10))

    def demora(corpo: bytes) -> bytes:
        relogio.avancar(timedelta(seconds=20))
        return nao_consta(corpo)

    sefaz.consulta = demora
    _pendente("regularizar", await cena.agir("regularizar"))


@pytest.mark.parametrize("resposta", ["656", "fora-do-ar", "ilegivel", "outra-chave"])
async def test_o_que_nao_fala_da_chave_nao_conta_nem_zera(cena, sefaz, relogio, resposta) -> None:
    respostas = {
        "656": lambda corpo: situacao(chave_de(corpo), cstat="656"),
        "fora-do-ar": cai,
        "ilegivel": lambda _corpo: b"<html/>",
        "outra-chave": lambda corpo: nao_consta(corpo).replace(chave_de(corpo).encode(), b"9" * 44),
    }
    sefaz.consulta = respostas[resposta]
    await cena.agir("regularizar")
    assert (await cena.linha()).epec_ausente_desde is None
    sefaz.consulta = nao_consta
    await cena.agir("regularizar")
    primeiro = relogio()
    relogio.avancar(FOLGA)
    sefaz.consulta = respostas[resposta]
    await cena.agir("regularizar")
    assert (await cena.linha()).epec_ausente_desde == primeiro
    assert (await cena.ler())["estado"] == "situacao_incerta"
    sefaz.consulta = nao_consta
    assert (await cena.agir("regularizar")).json()["estado"] == "rejeitado"


def _sem_protocolo(sefaz):
    return lambda corpo: sefaz.com_epec(corpo).replace(PROTOCOLO, b"")


async def test_a_resposta_que_conhece_o_epec_zera_a_ausencia(cena, sefaz, relogio) -> None:
    """124 sem o protocolo do evento: não dá para gravar o registro, mas a ausência foi desmentida."""
    await cena.agir("regularizar")
    sefaz.consulta = _sem_protocolo(sefaz)
    _pendente("regularizar", await cena.agir("regularizar"))
    assert (await cena.linha()).epec_ausente_desde is None
    relogio.avancar(FOLGA)
    sefaz.consulta = nao_consta
    _pendente("regularizar", await cena.agir("regularizar"))


@pytest.mark.parametrize("cstat", ["124", "217"])
async def test_o_que_prova_que_a_sefaz_conhece_a_chave(cena, sefaz, relogio, cstat) -> None:
    """O 124 sem evento nenhum, e o evento listado com outro código: cada um, sozinho, desmente a ausência."""
    await cena.agir("regularizar")
    relogio.avancar(FOLGA)
    if cstat == "124":
        sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="124")
    else:
        sefaz.consulta = lambda corpo: _sem_protocolo(sefaz)(corpo).replace(b">124<", b">217<")
    _pendente("regularizar", await cena.agir("regularizar"))
    assert (await cena.linha()).epec_ausente_desde is None


async def test_o_epec_enviado_de_novo_zera_a_ausencia(cena, sefaz, relogio) -> None:
    """Com A cancelada o evento volta a sair; sem a resposta dele, a ausência recomeça do zero."""
    await cena.agir("regularizar")
    await _cancelar_a(cena, sefaz)
    sefaz.evento = cai
    assert (await cena.agir("v1-epec")).status_code == 504
    assert (await cena.linha()).epec_ausente_desde is None


async def _cancelar_a(cena, sefaz) -> None:
    sefaz.evento = cancelamento
    pedido = {
        "tipo": "cancelamento",
        "idempotencia": "cancelar-0001",
        "dados": {"justificativa": "venda desfeita pelo cliente"},
    }
    feito = await cena.cliente.post(
        f"/v2/nfe/documentos/{cena.a}/eventos", json=pedido, headers=cena.cabecalho
    )
    assert feito.json()["estado"] == "registrado", feito.text
    sefaz.evento = epec()


async def test_sem_a_outra_nota_autorizada_nada_e_encerrado(cena, sefaz, relogio) -> None:
    await cena.agir("reconsultar")
    await _cancelar_a(cena, sefaz)
    relogio.avancar(FOLGA)
    assert (await cena.agir("reconsultar")).json()["estado"] == "situacao_incerta"
    for _ in range(2):
        await cena.agir("regularizar")
    b = await cena.ler()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", None)


async def test_a_cancelada_enquanto_a_consulta_esta_na_rede(cena, sefaz, relogio) -> None:
    """A outra nota é conferida de novo com a venda travada, depois da resposta."""
    await cena.agir("reconsultar")
    relogio.avancar(FOLGA)

    async def cancelando(**dados) -> bytes:
        if b"<consSitNFe" in dados["corpo"]:
            cena.transporte["impl"] = sefaz
            await _cancelar_a(cena, sefaz)
        return await sefaz(**dados)

    cena.transporte["impl"] = cancelando
    assert (await cena.agir("reconsultar")).json()["estado"] == "situacao_incerta"


@pytest.mark.parametrize("quem", QUEM)
async def test_a_encerrada_nao_volta_a_rede_mesmo_com_a_outra_cancelada(cena, sefaz, quem) -> None:
    await cena.encerrar()
    antes = cena.enviados()[0]
    await _cancelar_a(cena, sefaz)
    eventos = cena.enviados()[1]
    await cena.agir(quem)
    b = await cena.ler()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("rejeitado", None)
    assert cena.a in b["rejeicao"]["motivo"]
    assert cena.enviados() == (antes, eventos)


@pytest.mark.parametrize("quem", ["worker", "regularizar", "reconsultar"])
async def test_o_epec_que_aparece_depois_reabre_a_nota(cena, sefaz, sessao_db, quem) -> None:
    await cena.encerrar()
    avisado, antes = len(await avisos(sessao_db, cena.b)), cena.enviados()
    sefaz.consulta = sefaz.com_epec
    await cena.agir(quem)
    if quem == "reconsultar":
        b, linha, documento = await cena.ler(), await cena.linha(), await cena.documento()
        assert (b["estado"], b["rejeicao"]) == ("em_contingencia", None)
        assert b["outra_nota_da_venda"] is None
        assert b["contingencia"]["epec"]["nProt"] == "891260000000001"
        assert (linha.status, linha.ultimo_cstat, linha.ultimo_motivo) == ("pendente", None, None)
        assert (linha.epec_ausente_desde, linha.proxima_tentativa) == (None, None)
        assert (documento.codigo_status, documento.mensagem_status) == (None, None)
        assert await cena.fatura() is StatusFatura.PROCESSANDO
        await cena.agir("worker")
    ((evento),) = await cena.trilha("contingencia.reabrir")
    assert (evento.resultado, evento.detalhe["chave"]) == ("pendente", cena.chave)
    assert (evento.detalhe["cstat"], evento.detalhe["protocolo"]) == ("124", "891260000000001")
    # A nota sai: registrado sem ela, o EPEC bloqueia o emitente. As duas valem, e a resposta aponta a outra.
    b = await cena.ler()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", cena.a)
    assert await cena.fatura() is StatusFatura.AUTORIZADA
    assert cena.enviados() == (antes[0] + 1, antes[1])
    assert (await avisos(sessao_db, cena.b))[avisado:] == [
        ("documento.estado_alterado", "em_contingencia"),
        ("contingencia.entrou", "em_contingencia"),
        ("documento.estado_alterado", "autorizado"),
        ("contingencia.saiu", "autorizado"),
    ]


def _digest(assinado: str) -> str:
    return re.search("<DigestValue>([^<]+)<", assinado)[1]


def _conhecida(chave: str, digest: str, cstat: str):
    """A consulta de quem tem a nota: o `protNFe` dela, e na 101 também o evento do cancelamento."""
    nota = "100" if cstat == "101" else cstat
    prot = protocolo_120(chave, digest, cstat=nota, nprot=PROT_DA_NOTA)
    eventos = (_evento_nfe(chave, autorizacao=PROT_DA_NOTA),) if cstat == "101" else ()
    return lambda _corpo: situacao(chave, cstat=cstat, protocolo=prot, eventos=eventos)


@pytest.mark.parametrize("antes", ["encerrada", "incerta"])
@pytest.mark.parametrize("quem", ["worker", "regularizar", "reconsultar"])
@pytest.mark.parametrize(
    ("cstat", "estado", "fatura"),
    [
        ("100", "autorizado", StatusFatura.AUTORIZADA),
        ("302", "denegado", StatusFatura.REJEITADA),
        ("101", "cancelado", StatusFatura.CANCELADA),
    ],
)
async def test_a_nota_que_a_sefaz_tem_ganha_o_desfecho_dela(
    cena, sefaz, sessao_db, antes, quem, cstat, estado, fatura
) -> None:
    """O `protNFe` na consulta da nota sem EPEC é o desfecho da nota, com a prova; nada é enviado de novo."""
    if antes == "encerrada":
        await cena.encerrar()
    avisado, enviados = len(await avisos(sessao_db, cena.b)), cena.enviados()
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), cstat)
    passo = await cena.agir(quem)
    assert quem == "worker" or passo.status_code == 200, passo.text
    b, linha = await cena.ler(), await cena.linha()
    assert (b["estado"], await cena.fatura()) == (estado, fatura)
    assert cena.enviados() == enviados
    assert not servico.encerrada_sem_epec(linha) and linha.proxima_tentativa is None
    novos = [aviso for _, aviso in (await avisos(sessao_db, cena.b))[avisado:]]
    assert set(novos) == {estado}, novos
    if estado == "denegado":
        assert (linha.status, b["rejeicao"]["cStat"]) == ("rejeitada", "302")
    else:
        assert (linha.status, b["prova"]["nProt"]) == ("autorizada", PROT_DA_NOTA)
    # O desfecho é o fim: ninguém pergunta de novo.
    consultas = sefaz.quantas("consulta")
    await cena.agir("worker")
    assert (sefaz.quantas("consulta"), cena.enviados()) == (consultas, enviados)


async def test_a_denegacao_lida_com_o_envio_em_voo_espera_a_resposta_dele(
    cena, sefaz, relogio
) -> None:
    """Quem grava o desfecho é o envio que está na rede; a consulta só leu."""
    await _gravar(
        update(DocumentoContingencia).values(
            epec_motivo=servico.EPEC_EM_VOO, proxima_tentativa=relogio() + timedelta(minutes=3)
        )
    )
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), "302")
    assert (await cena.agir("reconsultar")).json()["estado"] == "situacao_incerta"
    linha = await cena.linha()
    assert (linha.status, linha.epec_motivo) == ("pendente", servico.EPEC_EM_VOO)


async def test_a_autorizada_achada_no_envio_pela_v1_nao_sai_de_novo(cena, sefaz) -> None:
    enviados = cena.enviados()
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), "100")
    feito = await cena.agir("v1-transmitir")
    assert feito.status_code == 200, feito.text
    assert feito.json()["contingencia"]["status"] == "autorizada"
    assert cena.enviados() == enviados
    # O EPEC pedido depois, com a autorização já gravada, é recusado.
    assert (await cena.agir("v1-epec")).status_code == 409
    assert cena.enviados() == enviados


@pytest.mark.parametrize("quem", ["worker", "regularizar", "v1-transmitir", "v1-epec"])
async def test_a_autorizada_achada_no_envio_trava_o_contador_na_ordem(
    cena, sefaz, sessao_db, gravador, quem
) -> None:
    """A consulta grava o desfecho e o envio segue para as travas dele: a linha e o documento já têm de estar soltos."""
    avisado = len(await avisos(sessao_db, cena.b))
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), "100")
    gravador.transacoes.clear()
    await cena.agir(quem)
    gravador.conferir_o_contador()
    assert (await cena.ler())["estado"] == "autorizado"
    assert (await avisos(sessao_db, cena.b))[avisado:] == [
        ("documento.estado_alterado", "autorizado")
    ]


async def test_a_queda_logo_depois_do_desfecho_achado_nao_perde_nada(
    cena, sefaz, sessao_db, monkeypatch
) -> None:
    """O processo cai depois de a consulta gravar o desfecho e antes das travas do envio."""
    avisado, enviados = len(await avisos(sessao_db, cena.b)), cena.enviados()
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), "100")

    async def cair(*_args, **_extra) -> None:
        raise RuntimeError("o processo caiu")

    with monkeypatch.context() as troca:
        troca.setattr(servico, "travar_contador", cair)
        with pytest.raises(RuntimeError, match="o processo caiu"):
            await cena.agir("v1-transmitir")

    async def conferir() -> None:
        linha, documento = await cena.linha(), await cena.documento()
        assert (linha.status, documento.protocolo) == ("autorizada", PROT_DA_NOTA)
        assert documento.xml_autorizado and await cena.fatura() is StatusFatura.AUTORIZADA
        assert (await cena.ler())["estado"] == "autorizado"
        assert (await avisos(sessao_db, cena.b))[avisado:] == [
            ("documento.estado_alterado", "autorizado")
        ]

    await conferir()
    assert (await cena.agir("v1-transmitir")).status_code == 200
    await conferir()
    assert cena.enviados() == enviados


@pytest.mark.parametrize("antes", ["encerrada", "incerta"])
@pytest.mark.parametrize("quem", ["regularizar", "reconsultar"])
async def test_o_protocolo_que_nao_confere_nao_grava_nada(cena, sefaz, antes, quem) -> None:
    """Autorizada para um XML que nenhuma tentativa da venda assinou: nada é gravado, e a encerrada segue vigiada."""
    if antes == "encerrada":
        await cena.encerrar()
    sefaz.consulta = _conhecida(cena.chave, DE_OUTRO_XML, "100")
    recusado = await cena.agir(quem)
    assert (recusado.status_code, recusado.json()["codigo"]) == (409, "AUTORIZACAO_DE_OUTRO_XML")
    assert (await cena.documento()).xml_autorizado is None
    encerrada = servico.encerrada_sem_epec(await cena.linha())
    assert ((await cena.ler())["estado"], encerrada) == (
        ("rejeitado", True) if antes == "encerrada" else ("situacao_incerta", False)
    )


@pytest.mark.parametrize(
    "sinal", ["124-sem-protocolo", "124-sem-evento", "outro-evento", "101-sem-prova"]
)
async def test_o_sinal_fraco_so_recomeca_a_contagem_da_encerrada(
    cena, sefaz, sessao_db, relogio, sinal
) -> None:
    """Sem o EPEC provado a encerrada não reabre nem avisa; a vigia recomeça, porque a SEFAZ conhece a chave."""
    await cena.encerrar()
    avisado = await avisos(sessao_db, cena.b)
    relogio.instante = (await cena.linha()).prazo_transmissao
    if sinal == "124-sem-protocolo":
        sefaz.consulta = _sem_protocolo(sefaz)
    elif sinal == "124-sem-evento":
        sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="124")
    elif sinal == "outro-evento":
        sefaz.consulta = lambda corpo: _sem_protocolo(sefaz)(corpo).replace(b">124<", b">217<")
    else:
        prot = prot_nfe(cena.chave, DE_OUTRO_XML)
        sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="101", protocolo=prot)
    assert (await cena.agir("reconsultar")).json()["estado"] == "rejeitado"
    linha = await cena.linha()
    assert servico.encerrada_sem_epec(linha) and linha.epec_ausente_desde == relogio()
    assert linha.proxima_tentativa == relogio() + timedelta(days=1)
    assert await avisos(sessao_db, cena.b) == avisado
    assert await cena.trilha("contingencia.reabrir") == []
    assert await cena.fatura() is StatusFatura.REJEITADA


async def _rodada(sefaz, relogio) -> int:
    """Uma rodada do worker na hora marcada. Devolve quantas consultas ela fez."""
    registro_padrao.resetar()
    consultas = sefaz.quantas("consulta")
    await rodar_worker(sefaz, relogio=relogio)
    return sefaz.quantas("consulta") - consultas


async def test_a_encerrada_e_vigiada_uma_vez_por_dia_ate_o_prazo(cena, sefaz, relogio) -> None:
    await cena.encerrar()
    prazo = (await cena.linha()).prazo_transmissao
    perguntas = 0
    while (proxima := (await cena.linha()).proxima_tentativa) is not None:
        assert proxima - relogio() <= timedelta(hours=24) and proxima <= prazo
        relogio.instante = proxima - timedelta(seconds=1)
        assert await _rodada(sefaz, relogio) == 0
        relogio.instante = proxima
        assert await _rodada(sefaz, relogio) == 1
        perguntas += 1
    assert relogio() == prazo and perguntas == 7
    relogio.avancar(timedelta(days=30))
    assert await _rodada(sefaz, relogio) == 0
    assert (await cena.ler())["estado"] == "rejeitado"


async def test_a_vigia_sem_resposta_volta_em_uma_hora_e_nao_avisa_prazo(
    cena, sefaz, relogio
) -> None:
    await cena.encerrar()
    linha = await cena.linha()
    relogio.instante = linha.prazo_transmissao + timedelta(minutes=5)
    sefaz.consulta = cai
    feito = await rodar_worker(sefaz, relogio=relogio)
    assert (feito["adiadas"], sum(feito.values())) == (1, 1), feito
    assert (await cena.linha()).proxima_tentativa == relogio() + timedelta(hours=1)


async def test_a_encerrada_com_o_prazo_vencido_ainda_e_vigiada_um_dia(cena, relogio) -> None:
    await _gravar(
        update(DocumentoContingencia).values(prazo_transmissao=relogio() - timedelta(days=1))
    )
    await cena.agir("regularizar")
    primeiro = relogio()
    relogio.avancar(FOLGA)
    await cena.agir("regularizar")
    assert (await cena.linha()).proxima_tentativa == primeiro + timedelta(hours=24)


async def test_o_numero_so_fica_livre_depois_do_fim(cena, sefaz, tenant_pronto) -> None:
    b = await cena.ler()
    numero, serie = b["numero"], b["serie"]
    # A consulta da /v1 deixa o 217 no documento, e o número continua preso.
    await _gravar(
        update(FiscalDocument).where(FiscalDocument.chave == cena.chave).values(codigo_status="217")
    )

    async def situacao_da_serie() -> tuple[bool, bool]:
        lida = await cena.cliente.get(f"/v2/nfe/series/{serie}", headers=cena.cabecalho)
        dados = lida.json()
        livre = any(faixa["inicio"] <= numero <= faixa["fim"] for faixa in dados["lacunas"])
        return livre, numero in dados["em_aberto"]

    faixa = {"serie": serie, "numero_inicial": numero, "numero_final": numero + 1}

    async def pedir(versao: str):
        corpo = _pedido_inut("homologacao", **faixa)
        if versao == "v2":
            return await _inutilizar(cena.cliente, tenant_pronto, corpo)
        del corpo["referencia"]
        return await cena.cliente.post("/v1/nfe/inutilizacao", json=corpo, headers=cena.cabecalho)

    assert await situacao_da_serie() == (False, True)
    consultados = len(sefaz.chamadas)
    for versao in ("v1", "v2"):
        recusado = await pedir(versao)
        assert (recusado.status_code, recusado.json()["codigo"]) == (409, "NUMERO_EM_USO")
        assert cena.chave in recusado.json()["detail"]
    assert len(sefaz.chamadas) == consultados

    await cena.encerrar()
    assert await situacao_da_serie() == (True, False)

    # Passa da conferência local: quem responde agora é o autorizador (o dublê não tem o serviço).
    class ForaDaConferencia(Exception):
        pass

    async def chegou(**_dados) -> bytes:
        raise ForaDaConferencia

    for versao in ("v1", "v2"):
        cena.transporte["impl"] = chegou
        with pytest.raises(ForaDaConferencia):
            await pedir(versao)


LIVRE = {"status": "rejeitada"}
COM_PROTOCOLO = {"epec_protocolo": "891260000000001"}


@pytest.mark.parametrize(
    ("linha", "pedido", "preso"),
    [
        ({}, {}, True),
        (LIVRE, {}, False),
        ({"status": "sem_confirmacao"}, {}, True),
        ({**LIVRE, **COM_PROTOCOLO}, {}, True),
        ({**LIVRE, "epec_cstat": "573"}, {}, True),
        ({**LIVRE, "epec_cstat": "485"}, {}, True),
        ({**LIVRE, "epec_cstat": "124"}, {}, True),
        ({**COM_PROTOCOLO, "status": "autorizada"}, {}, False),
        ({"status": "epec_recusado"}, {}, False),
        ({"status": "epec_recusado", "epec_motivo": servico.EPEC_EM_VOO}, {}, True),
        ({}, {"numero_inicial": 1}, True),
        ({}, {"numero_inicial": 1, "numero_final": 1}, False),
        ({}, {"numero_inicial": 3}, False),
        ({}, {"serie": 2}, False),
        ({}, {"modelo": "65"}, False),
        ({}, {"ambiente": "1"}, False),
        ({}, {"cnpj": "0" * 14}, False),
        ({}, {"tenant_id": uuid.UUID(int=0)}, False),
    ],
)
async def test_o_que_prende_o_numero(cena, linha, pedido, preso) -> None:
    await _gravar(update(DocumentoContingencia).values(**linha))
    gravada = await cena.linha()
    b = await cena.ler()
    assert (b["serie"], b["numero"]) == (1, 2)
    faixa = {
        "tenant_id": gravada.tenant_id,
        "cnpj": cena.chave[6:20],
        "ambiente": "2",
        "modelo": "55",
        "serie": 1,
        "numero_inicial": 2,
        "numero_final": 9,
        "da_origem": true(),
        **pedido,
    }
    async with obter_sessionmaker()() as sessao:
        if preso:
            with pytest.raises(ErroDeCliente) as recusado:
                await servico.exigir_numeros_livres(sessao, **faixa)
            assert recusado.value.codigo is CodigoErro.NUMERO_EM_USO
        else:
            await servico.exigir_numeros_livres(sessao, **faixa)


@pytest.mark.parametrize("quem", QUEM[:4])
async def test_epec_de_outra_chave_termina_com_691(cena, sefaz, quem) -> None:
    """485 sem dizer de quem é o EPEC: a nota vai, e a SEFAZ a recusa com 691 (MOC 7.0 Anexo I, 2AB08-20, p. 170)."""
    await _gravar(update(DocumentoContingencia).values(epec_cstat="485"))
    motivo = "Rejeicao: Chave de Acesso da NF-e diverge da Chave de Acesso do EPEC"
    sefaz.envio = recusa("691", motivo)
    if quem == "reconsultar":
        assert (await cena.agir(quem)).json()["estado"] == "situacao_incerta"
        assert (await cena.linha()).epec_ausente_desde is None
        quem = "regularizar"
    antes = cena.enviados()
    await cena.agir(quem)
    b = await cena.ler()
    assert (b["estado"], b["rejeicao"]["cStat"]) == ("rejeitado", "691")
    assert b["rejeicao"]["xMotivo"] == motivo
    assert cena.enviados() == (antes[0] + 1, antes[1])
    # O número é do EPEC de outra chave: não é lacuna.
    serie = (await cena.cliente.get(f"/v2/nfe/series/{b['serie']}", headers=cena.cabecalho)).json()
    assert not any(f["inicio"] <= b["numero"] <= f["fim"] for f in serie["lacunas"])


@pytest.mark.parametrize("status", ["pendente", "rejeitada"])
async def test_epec_repetido_com_o_registro_devolve_a_linha(cena, sefaz, status) -> None:
    registrado = datetime(2026, 12, 1, 12, tzinfo=UTC)
    await _gravar(
        update(DocumentoContingencia).values(
            epec_protocolo="891260000000001",
            epec_registrado_em=registrado,
            epec_cstat="136",
            status=status,
        )
    )
    sefaz.evento = epec("142")
    antes = cena.enviados()
    feito = await cena.agir("v1-epec")
    assert (feito.status_code, feito.json()["epec_protocolo"]) == (200, "891260000000001")
    linha = await cena.linha()
    assert (linha.status, linha.epec_cstat, linha.epec_registrado_em) == (status, "136", registrado)
    assert cena.enviados() == antes


@pytest.mark.parametrize("outro", QUEM)
async def test_duas_segundas_consultas_juntas_encerram_uma_vez(
    cena, sefaz, sessao_db, relogio, outro
) -> None:
    await cena.agir("regularizar")
    relogio.avancar(FOLGA)
    avisado = len(await avisos(sessao_db, cena.b))
    juntas, chamadas = asyncio.Barrier(2), []

    async def juntando(**dados) -> bytes:
        if b"<consSitNFe" in dados["corpo"] and len(chamadas) < 2:
            chamadas.append(1)
            async with asyncio.timeout(20):
                await juntas.wait()
        return await sefaz(**dados)

    cena.transporte["impl"] = juntando
    antes = cena.enviados()
    respostas = await asyncio.gather(cena.agir("regularizar"), cena.agir(outro, rede=juntando))
    assert len(chamadas) == 2
    for resposta in respostas:
        assert isinstance(resposta, dict) or resposta.status_code == 200, resposta
    assert len(await cena.trilha("contingencia.encerrar")) == 1
    assert (await avisos(sessao_db, cena.b))[avisado:] == [
        ("documento.estado_alterado", "rejeitado")
    ]
    assert cena.enviados() == antes


@pytest.mark.parametrize("acao", ["encerrar", "reabrir"])
async def test_a_queda_no_meio_nao_grava_metade(cena, sefaz, sessao_db, monkeypatch, acao) -> None:
    if acao == "reabrir":
        await cena.encerrar()
        sefaz.consulta = sefaz.com_epec
    else:
        await cena.agir("reconsultar")
        retorno_de_evento.agora.avancar(FOLGA)
    antes = (await cena.ler()), (await avisos(sessao_db, cena.b)), await cena.fatura()
    marca = (await cena.linha()).epec_ausente_desde
    original = auditoria.registrar

    class ProcessoCaiu(BaseException):
        pass

    async def morre(db, **dados):
        if dados["acao"] == f"contingencia.{acao}":
            raise ProcessoCaiu
        return await original(db, **dados)

    monkeypatch.setattr(auditoria, "registrar", morre)
    with pytest.raises(ProcessoCaiu):
        await cena.agir("worker")
    monkeypatch.setattr(auditoria, "registrar", original)
    sessao_db.expire_all()
    assert ((await cena.ler()), (await avisos(sessao_db, cena.b)), await cena.fatura()) == antes
    assert (await cena.linha()).epec_ausente_desde == marca
    final = {"encerrar": "rejeitado", "reabrir": "em_contingencia"}[acao]
    assert (await cena.agir("reconsultar")).json()["estado"] == final


@pytest.mark.parametrize("resposta", ["217", "124"])
async def test_a_consulta_nao_mexe_na_linha_com_o_evento_na_rede(
    cena, sefaz, relogio, resposta
) -> None:
    """A pergunta saiu antes, e o EPEC voltou à rede enquanto ela esperava: quem grava o desfecho é o dono do envio."""
    if resposta == "124":
        sefaz.consulta = sefaz.com_epec
    else:
        await cena.agir("reconsultar")
    relogio.avancar(FOLGA)

    async def enviando(**dados) -> bytes:
        await _gravar(
            update(DocumentoContingencia).values(
                epec_motivo=servico.EPEC_EM_VOO,
                epec_ausente_desde=None,
                proxima_tentativa=relogio() + timedelta(minutes=2),
            )
        )
        return await sefaz(**dados)

    cena.transporte["impl"] = enviando
    assert (await cena.agir("reconsultar")).json()["estado"] == "situacao_incerta"
    assert (await cena.linha()).epec_ausente_desde is None
    assert (await cena.linha()).epec_protocolo is None
    assert (await cena.linha()).epec_motivo == servico.EPEC_EM_VOO


async def test_o_reenvio_abandonado_do_recusado_volta_a_recusa(cena, relogio) -> None:
    """O EPEC recusado que voltou à rede e caiu: o desfecho dele é a recusa literal, e o 217 não conta."""
    await _gravar(
        update(DocumentoContingencia).values(
            status="epec_recusado",
            epec_cstat="142",
            epec_motivo=servico.EPEC_EM_VOO,
            proxima_tentativa=relogio() - timedelta(minutes=1),
        )
    )
    recusa_do_epec = {"cStat": "142", "xMotivo": "Rejeicao: EPEC bloqueado"}
    await _gravar(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == cena.b)
        .values(estado="rejeitado", rejeicao=recusa_do_epec)
    )
    await cena.agir("reconsultar")
    linha, b = await cena.linha(), await cena.ler()
    assert (linha.status, linha.epec_ausente_desde) == ("epec_recusado", None)
    assert (b["estado"], b["rejeicao"]["cStat"]) == ("rejeitado", "142")
    assert b["rejeicao"]["xMotivo"] == recusa_do_epec["xMotivo"]


async def test_a_outra_nota_e_conferida_com_a_venda_travada(cena, relogio, monkeypatch) -> None:
    """Sem a trava, A podia ser cancelada entre a conferência e o encerramento."""
    await cena.agir("reconsultar")
    relogio.avancar(FOLGA)
    original, livres = venda.outra_autorizada, []

    async def conferindo(db, registro):
        trava = identificador(registro.tenant_id, f"v2cadeia:nfe:{cena.a}")
        async with obter_sessionmaker()() as outra:
            livres.append(await outra.scalar(select(func.pg_try_advisory_xact_lock(trava))))
        return await original(db, registro)

    monkeypatch.setattr(venda, "outra_autorizada", conferindo)
    assert (await cena.agir("reconsultar")).json()["estado"] == "rejeitado"
    assert livres == [False]


@pytest.mark.parametrize("cstat", ["217", "124"])
async def test_o_epec_recusado_continua_com_a_recusa_dele(cena, sefaz, relogio, cstat) -> None:
    await _gravar(update(DocumentoContingencia).values(status="epec_recusado", epec_cstat="142"))
    if cstat == "124":
        sefaz.consulta = _sem_protocolo(sefaz)
    for _ in range(2):
        _pendente("regularizar", await cena.agir("regularizar"))
        relogio.avancar(FOLGA)
    linha = await cena.linha()
    assert (linha.epec_ausente_desde, linha.epec_cstat) == (None, "142")
    assert linha.status == "epec_recusado"


async def test_a_fsda_tem_o_prazo_das_168_horas(cliente, tenant_pronto, cena) -> None:
    """Ajuste SINIEF 07/05, cláusula décima primeira, § 7º: EPEC e FS-DA, 168 horas da emissão."""
    feita = (await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "5"))).json()
    async with obter_sessionmaker()() as sessao:
        linha = await sessao.scalar(
            select(DocumentoContingencia).where(DocumentoContingencia.chave == feita["chave"])
        )
    assert linha.prazo_transmissao - linha.emitido_em == timedelta(hours=168)
    assert "168 h" in feita["contingencia"]["prazo_regra"]
    assert "Ajuste SINIEF 07/05" in feita["contingencia"]["prazo_regra"]


def _pede_a_sefaz(cena, proxima_acao: str | None) -> bool:
    """A orientação do MOC 7.0 (§3.3.17.2, pp. 41-42): contatar a SEFAZ com a chave do EPEC."""
    texto = proxima_acao or ""
    return cena.chave in texto and "SEFAZ" in texto and "3.3.17.2" in texto


@pytest.mark.parametrize("sinal", ["124-sem-protocolo", "124-sem-evento"])
async def test_o_124_sem_protocolo_diz_o_que_fazer(cena, sefaz, sinal) -> None:
    """A SEFAZ conhece o EPEC e não devolve o registro: a nota espera, e a resposta diz a quem pedir a liberação."""
    assert (await cena.ler())["contingencia"]["proxima_acao"] is None
    if sinal == "124-sem-protocolo":
        sefaz.consulta = _sem_protocolo(sefaz)
    else:
        sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="124")
    b = (await cena.agir("reconsultar")).json()
    assert b["estado"] == "situacao_incerta"
    assert _pede_a_sefaz(cena, b["contingencia"]["proxima_acao"])
    for quem in ("regularizar", "v1-transmitir", "v1-epec"):
        recusado = await cena.agir(quem)
        assert recusado.status_code == 504
        assert _pede_a_sefaz(cena, recusado.json()["proxima_acao"]), recusado.text
        assert "reconsultar" in recusado.json()["proxima_acao"]
    # A leitura repete a orientação, e o 217 que vem depois a retira.
    assert _pede_a_sefaz(cena, (await cena.ler())["contingencia"]["proxima_acao"])
    sefaz.consulta = nao_consta
    assert (await cena.agir("reconsultar")).json()["contingencia"]["proxima_acao"] is None
    recusado = (await cena.agir("regularizar")).json()
    assert not _pede_a_sefaz(cena, recusado["proxima_acao"])


async def test_o_epec_achado_retira_a_orientacao(cena, sefaz) -> None:
    sefaz.consulta = _sem_protocolo(sefaz)
    await cena.agir("reconsultar")
    sefaz.consulta = sefaz.com_epec
    b = (await cena.agir("reconsultar")).json()
    assert (b["estado"], b["contingencia"]["proxima_acao"]) == ("em_contingencia", None)


async def test_a_autorizacao_achada_depois_do_124_retira_a_orientacao(cena, sefaz) -> None:
    sefaz.consulta = _sem_protocolo(sefaz)
    await cena.agir("reconsultar")
    sefaz.consulta = _conhecida(cena.chave, _digest((await cena.documento()).xml_assinado), "100")
    b = (await cena.agir("reconsultar")).json()
    assert (b["estado"], b["contingencia"]["proxima_acao"]) == ("autorizado", None)


async def test_a_encerrada_com_124_sem_protocolo_tambem_orienta(cena, sefaz) -> None:
    await cena.encerrar()
    assert (await cena.ler())["contingencia"]["proxima_acao"] is None
    sefaz.consulta = _sem_protocolo(sefaz)
    b = (await cena.agir("reconsultar")).json()
    assert b["estado"] == "rejeitado" and _pede_a_sefaz(cena, b["contingencia"]["proxima_acao"])


async def test_o_epec_que_aparece_na_nota_ja_substituida_orienta(
    cena, sefaz, tenant_pronto
) -> None:
    """A venda já tem outra nota: a do EPEC não sai mais, e só a SEFAZ libera a conciliação."""
    await cena.encerrar()
    await _cancelar_a(cena, sefaz)
    sefaz.evento = epec()
    epec_de_b = list(sefaz.eventos)
    refeita = pedido(ambiente="homologacao", substitui_referencia=cena.b)
    feita = await emitir(cena.cliente, tenant_pronto, "nfe", refeita)
    assert feita.json()["estado"] == "autorizado", feita.text
    sefaz.eventos = [e for e in epec_de_b if chave_de(e) == cena.chave]
    sefaz.consulta = sefaz.com_epec
    enviados = cena.enviados()
    recusado = await cena.agir("regularizar")
    assert recusado.status_code == 409, recusado.text
    assert _pede_a_sefaz(cena, recusado.json()["proxima_acao"])
    assert cena.enviados() == enviados
    # Sem EPEC, como na FS-DA, não há o que liberar.
    await _gravar(
        update(DocumentoContingencia)
        .where(DocumentoContingencia.chave == cena.chave)
        .values(status="rejeitada", tp_emis="5", epec_cstat=None, epec_protocolo=None)
    )
    recusado = await cena.agir("v1-transmitir")
    assert recusado.status_code == 409 and "substituída" in recusado.json()["detail"]
    assert not _pede_a_sefaz(cena, recusado.json()["proxima_acao"])


async def test_a_nota_do_epec_com_o_numero_inutilizado_orienta(cena, sefaz) -> None:
    """206 com o EPEC registrado (MOC 7.0 §3.3.17.2, B): a nota não será autorizada, e o EPEC fica sem ela."""
    sefaz.consulta = sefaz.com_epec
    await cena.agir("reconsultar")
    sefaz.envio = recusa("206", "Rejeicao: Numero ja inutilizado")
    await cena.agir("regularizar")
    b = await cena.ler()
    assert (b["estado"], b["rejeicao"]["cStat"]) == ("rejeitado", "206")
    assert _pede_a_sefaz(cena, b["contingencia"]["proxima_acao"])
    # Sem EPEC no autorizador, o mesmo 206 não tem o que liberar.
    await _gravar(update(DocumentoContingencia).values(epec_cstat=None, epec_protocolo=None))
    assert (await cena.ler())["contingencia"]["proxima_acao"] is None
