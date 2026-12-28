"""Transmissão posterior da contingência sem trava durante a rede (`POST /v1/contingencia/{chave}/transmitir`).

A rota segurava a linha de `documentos_contingencia` e a trava da chave enquanto o autorizador não respondia. Agora
marca o envio na linha, confirma, transmite e relê. Aqui se prova, com PostgreSQL real e transporte falso:

- nada travado no ponto da rede (o vigia de `tests/rede_sem_trava.py`, sempre no modo estrito neste arquivo);
- queda do processo logo depois da autorização: o registro existe e a repetição acha a autorização sem reenviar;
- duas requisições ao mesmo tempo, em envio novo e em envio vencido: uma transmite;
- desfecho gravado por outra requisição nunca é sobrescrito, pela rota nem pelo worker da NFC-e.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.contingencia import regularizacao_nfce
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_sessionmaker
from app.nfe import reconciliacao
from sqlalchemy import select, text, update

from tests import cteos_comum
from tests import test_contingencia_cte as cte
from tests import test_contingencia_mdfe as mdfe
from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
from tests.rede_sem_trava import TRAVAS_ADVISORY_DO_BANCO
from tests.test_contingencia_cte import endpoints
from tests.test_contingencia_mdfe import endpoint_mdfe
from tests.test_contingencia_nfce import endpoints_nfce
from tests.test_contingencia_nfe import Roteador
from tests.test_nfce_regularizacao_worker import Sefaz, _documento, _emitir, _linha, _rodar

__all__ = ["endpoint_mdfe", "endpoints", "endpoints_nfce"]

EM_VOO = "transmissão em andamento: aguardando o autorizador"


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    """Estrito sempre: aviso do vigia (linha ou advisory travada na rede) também falha."""
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    duble = Sefaz()
    transporte_falso["impl"] = duble
    return duble


@pytest.fixture
async def chave(cliente, tenant_pronto, endpoints_nfce) -> str:
    [emitida] = await _emitir(cliente, tenant_pronto["cabecalho"])
    return emitida


async def _transmitir(cliente, tenant_pronto, chave: str):
    return await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )


async def _gravar(chave: str, **valores: Any) -> None:
    """Outra transação mexe na linha (outro processo, ou o relógio que passou)."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(DocumentoContingencia)
            .where(DocumentoContingencia.chave == chave)
            .values(**valores)
        )
        await sessao.commit()


async def _conferir_livre(chave: str) -> None:
    """De outra conexão, sem espera: a linha da contingência e a trava da chave estão livres."""
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            select(DocumentoContingencia.id)
            .where(DocumentoContingencia.chave == chave)
            .with_for_update(nowait=True)
        )
        travas = TRAVAS_ADVISORY_DO_BANCO
        assert await outra.scalar(text(travas)) == 0


async def _vencer(chave: str) -> None:
    await _gravar(chave, proxima_tentativa=datetime.now(UTC) - timedelta(seconds=1))


def _derrubar_depois(sefaz: Sefaz, *, recebeu: bool):
    """O processo cai no envio: com o documento já autorizado (`recebeu`) ou antes de chegar."""
    original = Sefaz.__call__

    async def enviar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if recebeu:
            await original(sefaz, url=url, corpo=corpo, timeout_s=timeout_s)
        raise QuedaDoProcesso()

    return enviar


async def test_envio_nao_trava_nada_e_a_repeticao_simultanea_nao_reenvia(
    cliente, tenant_pronto, chave, sefaz
) -> None:
    na_rede, liberar = asyncio.Event(), asyncio.Event()

    async def parar(_chave: str) -> None:
        na_rede.set()
        await liberar.wait()

    sefaz.antes_de_responder = parar
    primeira = asyncio.create_task(_transmitir(cliente, tenant_pronto, chave))
    await asyncio.wait_for(na_rede.wait(), 30)
    try:
        await _conferir_livre(chave)
        em_voo = await _linha(chave)
        assert (em_voo.status, em_voo.ultimo_motivo) == ("sem_confirmacao", EM_VOO)
        segunda = await asyncio.wait_for(_transmitir(cliente, tenant_pronto, chave), 30)
    finally:
        liberar.set()
    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert (await primeira).json()["autorizado"] is True
    assert sefaz.envios[chave] == 1 and sefaz.consultas[chave] == 0
    linha = await _linha(chave)
    assert (linha.status, linha.proxima_tentativa, linha.tentativas) == ("autorizada", None, 1)
    assert linha.ultimo_motivo != EM_VOO


async def test_duas_ao_mesmo_tempo_transmitem_uma_vez(cliente, tenant_pronto, chave, sefaz) -> None:
    async def demorar(_chave: str) -> None:
        await asyncio.sleep(0.5)

    sefaz.antes_de_responder = demorar
    respostas = await asyncio.gather(
        *(_transmitir(cliente, tenant_pronto, chave) for _ in range(2))
    )
    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert sefaz.envios[chave] == 1


async def test_queda_depois_da_autorizacao_a_repeticao_acha_sem_reenviar(
    cliente, tenant_pronto, chave, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = _derrubar_depois(sefaz, recebeu=True)
    await derrubada(_transmitir(cliente, tenant_pronto, chave))
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_motivo) == ("sem_confirmacao", EM_VOO)

    transporte_falso["impl"] = sefaz
    cedo = await _transmitir(cliente, tenant_pronto, chave)
    assert cedo.status_code == 409 and sefaz.consultas[chave] == 0

    await _vencer(chave)
    achada = await _transmitir(cliente, tenant_pronto, chave)
    assert achada.status_code == 200, achada.text
    assert achada.json()["autorizado"] is True and achada.json()["ja_autorizado"] is True
    assert sefaz.envios[chave] == 1 and sefaz.consultas[chave] == 1
    assert (await _documento(chave)).xml_autorizado
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_motivo) == ("autorizada", None)


async def test_queda_com_a_rota_o_worker_consulta_e_fecha(
    cliente, tenant_pronto, chave, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = _derrubar_depois(sefaz, recebeu=True)
    await derrubada(_transmitir(cliente, tenant_pronto, chave))
    agora = datetime.now(UTC)
    assert (await _rodar(sefaz, agora))["autorizadas"] == 0, "reserva da rota ainda vale"
    contagem = await _rodar(sefaz, agora + timedelta(minutes=4))
    assert contagem["autorizadas"] == 1 and sefaz.envios[chave] == 1


async def test_queda_antes_de_chegar_duas_repeticoes_reenviam_uma_vez(
    cliente, tenant_pronto, chave, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = _derrubar_depois(sefaz, recebeu=False)
    await derrubada(_transmitir(cliente, tenant_pronto, chave))
    await _vencer(chave)

    async def demorar(_chave: str) -> None:
        await asyncio.sleep(0.5)

    transporte_falso["impl"] = sefaz
    sefaz.antes_de_responder = demorar
    respostas = await asyncio.gather(
        *(_transmitir(cliente, tenant_pronto, chave) for _ in range(2))
    )
    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert sefaz.envios[chave] == 1 and sefaz.consultas[chave] == 1


@pytest.mark.parametrize("consulta", ["cair", "656"])
async def test_consulta_sem_desfecho_nao_reenvia(
    consulta, cliente, tenant_pronto, chave, sefaz
) -> None:
    sefaz.modo = "cair"
    assert (await _transmitir(cliente, tenant_pronto, chave)).status_code == 504
    antes = await _linha(chave)
    assert antes.status == "sem_confirmacao" and antes.proxima_tentativa is not None

    sefaz.modo, sefaz.consulta = "autorizar", consulta
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == 504, resposta.text
    assert "nada foi reenviado" in resposta.json()["detail"]
    assert "/reconciliar" in resposta.json()["proxima_acao"]
    assert sefaz.envios[chave] == 1
    depois = await _linha(chave)
    assert (depois.status, depois.ultimo_motivo, depois.proxima_tentativa) == (
        antes.status,
        antes.ultimo_motivo,
        antes.proxima_tentativa,
    )


async def test_sem_endpoint_de_consulta_nao_reenvia(
    cliente, tenant_pronto, chave, sefaz, sessao_db
) -> None:
    sefaz.modo = "cair"
    await _transmitir(cliente, tenant_pronto, chave)
    await sessao_db.execute(
        text("DELETE FROM webservices_sefaz WHERE servico::text ILIKE '%consulta%'")
    )
    await sessao_db.commit()
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == 501, resposta.text
    assert sefaz.envios[chave] == 1


async def test_soap_fault_deixa_a_linha_sem_confirmacao_e_a_proxima_consulta(
    cliente, tenant_pronto, chave, sefaz
) -> None:
    """O SOAP Fault não prova que a NFC-e ficou de fora: a linha fica sem confirmação (antes, voltava ao que era, com a
    chave livre), e a próxima transmissão consulta a chave antes de reenviar."""
    sefaz.modo = "fault"
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is True
    assert (await _linha(chave)).status == "sem_confirmacao"
    sefaz.modo = "autorizar"
    await _transmitir(cliente, tenant_pronto, chave)
    assert sefaz.consultas[chave] == 1


async def test_nada_enviado_a_linha_volta_ao_que_era(cliente, tenant_pronto, chave, sefaz) -> None:
    antes = await _linha(chave)
    circuito = registro_padrao.obter("sefaz:GO:homologacao:65:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    circuito_aberto = await _transmitir(cliente, tenant_pronto, chave)
    assert circuito_aberto.status_code == 504
    assert circuito_aberto.json()["pode_ter_sido_processada"] is False
    registro_padrao.resetar()
    depois = await _linha(chave)
    for campo in ("status", "ultimo_motivo", "proxima_tentativa", "tentativas", "transmitido_em"):
        assert getattr(depois, campo) == getattr(antes, campo), campo
    # E a chave continua livre: a próxima transmite sem consultar.
    sefaz.modo = "autorizar"
    assert (await _transmitir(cliente, tenant_pronto, chave)).json()["autorizado"] is True
    assert sefaz.consultas[chave] == 0


@pytest.mark.parametrize("status", ["pendente", "sem_confirmacao"])
async def test_certificado_que_nao_abre_no_mtls_solta_a_reserva(
    status, cliente, tenant_pronto, chave, transporte_falso
) -> None:
    await _gravar(chave, status=status)

    async def sem_a1(**_: Any) -> bytes:
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE)

    transporte_falso["impl"] = sem_a1
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_motivo, linha.proxima_tentativa) == (status, None, None)


OUTRO = datetime(2100, 1, 1, tzinfo=UTC)


def _assumir(chave: str, **valores: Any):
    """Durante o envio, outra requisição assume a linha e grava o desfecho dela."""

    async def gravar(_chave: str) -> None:
        await _gravar(
            chave,
            **{
                "status": "rejeitada",
                "ultimo_cstat": "539",
                "ultimo_motivo": "da outra",
                "proxima_tentativa": None,
                **valores,
            },
        )

    return gravar


@pytest.mark.parametrize(
    # O Fault é como a queda: a linha que outra requisição resolveu responde 409, e o desfecho dela fica.
    ("modo", "status_http"),
    [("rejeitar", 409), ("cair", 409), ("fault", 409)],
)
async def test_desfecho_de_outra_requisicao_nao_e_sobrescrito(
    modo, status_http, cliente, tenant_pronto, chave, sefaz
) -> None:
    sefaz.modo, sefaz.antes_de_responder = modo, _assumir(chave)
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == status_http, resposta.text
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_cstat, linha.ultimo_motivo) == (
        "rejeitada",
        "539",
        "da outra",
    )


async def test_nada_enviado_nao_desfaz_o_que_outra_requisicao_gravou(
    cliente, tenant_pronto, chave, transporte_falso
) -> None:
    """O A1 não abriu, mas a linha já é de outra requisição: o erro sobe e o desfecho dela fica."""

    async def sem_a1(**_: Any) -> bytes:
        await _assumir(chave)(chave)
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE)

    transporte_falso["impl"] = sem_a1
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_cstat, linha.ultimo_motivo) == (
        "rejeitada",
        "539",
        "da outra",
    )


async def test_autorizacao_com_prova_vale_sobre_o_desfecho_de_outra(
    cliente, tenant_pronto, chave, sefaz
) -> None:
    sefaz.antes_de_responder = _assumir(chave)
    assert (await _transmitir(cliente, tenant_pronto, chave)).json()["autorizado"] is True
    assert (await _linha(chave)).status == "autorizada"


@pytest.mark.parametrize("modo", ["cair", "fault", "autorizar"])
async def test_autorizada_pela_reconciliacao_durante_o_envio(
    modo, cliente, tenant_pronto, chave, sefaz
) -> None:
    async def reconciliar(_chave: str) -> None:
        sefaz.recebidas[chave] = (await _documento(chave)).xml_assinado.encode()
        resposta = await cliente.post(
            f"/v1/nfce/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text

    sefaz.modo, sefaz.antes_de_responder = modo, reconciliar
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["ja_autorizado"] is True
    assert (await _linha(chave)).status == "autorizada"


async def test_outra_assume_durante_a_consulta(
    cliente, tenant_pronto, chave, sefaz, transporte_falso
) -> None:
    await _gravar(chave, status="sem_confirmacao")

    async def consulta_e_perde(**kwargs: Any) -> bytes:
        resposta = await sefaz(**kwargs)
        await _gravar(chave, proxima_tentativa=OUTRO)
        return resposta

    transporte_falso["impl"] = consulta_e_perde
    resposta = await _transmitir(cliente, tenant_pronto, chave)
    assert resposta.status_code == 409, resposta.text
    assert sefaz.envios[chave] == 0
    assert (await _linha(chave)).proxima_tentativa == OUTRO


def _autorizada_logo_depois_do_217(monkeypatch, sefaz: Sefaz, chave: str) -> None:
    """A consulta responde 217 e, antes de a trava voltar, outra requisição grava a autorização."""
    original = reconciliacao.reconciliar

    async def consultar(sessao: Any, **campos: Any) -> Any:
        monkeypatch.setattr(reconciliacao, "reconciliar", original)
        resultado = await original(sessao, **campos)
        assert resultado.cstat == "217"
        sefaz.recebidas[chave] = (await _documento(chave)).xml_assinado.encode()
        async with obter_sessionmaker()() as outra:
            assert (await original(outra, **campos)).autorizada
        return resultado

    monkeypatch.setattr(reconciliacao, "reconciliar", consultar)


@pytest.mark.parametrize("quem", ["rota", "worker"])
async def test_autorizada_entre_a_consulta_e_o_envio_nao_reenvia(
    quem, cliente, tenant_pronto, chave, sefaz, monkeypatch
) -> None:
    await _gravar(chave, status="sem_confirmacao")
    _autorizada_logo_depois_do_217(monkeypatch, sefaz, chave)
    if quem == "rota":
        resposta = await _transmitir(cliente, tenant_pronto, chave)
        assert resposta.json()["ja_autorizado"] is True, resposta.text
    else:
        assert (await _rodar(sefaz, datetime.now(UTC)))["autorizadas"] == 1
    assert sefaz.envios[chave] == 0
    assert (await _linha(chave)).status == "autorizada"


# ---------------------------------------------------------------- worker da NFC-e off-line


async def test_worker_transmitindo_a_rota_responde_em_andamento(
    cliente, tenant_pronto, chave, sefaz
) -> None:
    rota: list[int] = []

    async def pela_rota(_chave: str) -> None:
        rota.append((await _transmitir(cliente, tenant_pronto, chave)).status_code)

    sefaz.antes_de_responder = pela_rota
    contagem = await _rodar(sefaz, datetime.now(UTC))
    assert contagem["autorizadas"] == 1
    assert rota == [409] and sefaz.envios[chave] == 1


@pytest.mark.parametrize("resultado", ["autorizar", "rejeitar"])
async def test_rota_assume_enquanto_o_worker_consulta(
    resultado, cliente, tenant_pronto, chave, sefaz
) -> None:
    """O worker consultou (217), a rota transmitiu e gravou: o worker não envia de novo nem regride a linha."""
    await _gravar(chave, status="sem_confirmacao")
    original, na_rota = sefaz.__call__, False

    class Intercalada:
        async def __call__(self, **kwargs: Any) -> bytes:
            nonlocal na_rota
            resposta = await original(**kwargs)
            if b"<consSitNFe" in kwargs["corpo"] and not na_rota:
                na_rota = True
                sefaz.modo = resultado
                assert (await _transmitir(cliente, tenant_pronto, chave)).status_code == 200
            return resposta

    contagem = await _rodar(Intercalada(), datetime.now(UTC))  # type: ignore[arg-type]
    assert sefaz.envios[chave] == 1
    esperado = (
        ("autorizadas", "autorizada") if resultado == "autorizar" else ("adiadas", "rejeitada")
    )
    assert contagem[esperado[0]] == 1
    assert (await _linha(chave)).status == esperado[1]


async def test_rota_em_voo_enquanto_a_consulta_do_worker_falha(
    cliente, tenant_pronto, chave, sefaz
) -> None:
    """A espera que o worker gravaria encurtaria a reserva da rota."""
    await _gravar(chave, status="sem_confirmacao")

    class Cai:
        async def __call__(self, **_: Any) -> bytes:
            await _gravar(chave, ultimo_motivo=EM_VOO, proxima_tentativa=OUTRO)
            raise TimeoutError("consulta sem resposta")

    assert (await _rodar(Cai(), datetime.now(UTC)))["adiadas"] == 1  # type: ignore[arg-type]
    linha = await _linha(chave)
    assert (linha.ultimo_motivo, linha.proxima_tentativa) == (EM_VOO, OUTRO)


async def test_worker_sem_envio_nao_desfaz_o_que_outra_requisicao_gravou(
    cliente, tenant_pronto, chave, sefaz, monkeypatch
) -> None:
    """Circuito aberto depois de a reserva do worker passar a outra requisição: nada sai, e o desfecho dela fica."""
    circuito = registro_padrao.obter("sefaz:GO:homologacao:65:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    original = regularizacao_nfce.executar

    async def assumida_antes(*args: Any, **opcoes: Any) -> Any:
        await _assumir(chave)(chave)
        return await original(*args, **opcoes)

    monkeypatch.setattr(regularizacao_nfce, "executar", assumida_antes)
    assert (await _rodar(sefaz, datetime.now(UTC)))["adiadas"] == 1
    assert sefaz.envios[chave] == 0
    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_motivo, linha.proxima_tentativa) == (
        "rejeitada",
        "da outra",
        None,
    )


@pytest.mark.parametrize("modo", ["rejeitar", "cair", "fault"])
async def test_worker_nao_sobrescreve_o_desfecho_de_outra(
    modo, cliente, tenant_pronto, chave, sefaz
) -> None:
    sefaz.modo, sefaz.antes_de_responder = modo, _assumir(chave)
    assert (await _rodar(sefaz, datetime.now(UTC)))["adiadas"] == 1
    assert (await _linha(chave)).ultimo_motivo == "da outra"


@pytest.mark.parametrize(
    ("outra", "esperado"),
    [
        ({"status": "rejeitada"}, "da outra"),
        (
            {"status": "sem_confirmacao", "ultimo_motivo": EM_VOO, "proxima_tentativa": OUTRO},
            EM_VOO,
        ),
        ({"status": "sem_confirmacao", "ultimo_motivo": "x"}, "falha inesperada no worker"),
    ],
    ids=["desfecho", "em-voo", "solta"],
)
async def test_falha_inesperada_do_worker_respeita_quem_assumiu(
    outra, esperado, cliente, tenant_pronto, chave, sefaz, monkeypatch
) -> None:
    sefaz.antes_de_responder = _assumir(chave, **outra)

    def quebra(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("inesperado")

    perfil = regularizacao_nfce.perfil_de("65")
    monkeypatch.setattr(
        regularizacao_nfce, "perfil_de", lambda _m: replace(perfil, interpretar=quebra)
    )
    assert (await _rodar(sefaz, datetime.now(UTC)))["falhas"] == 1
    assert (await _linha(chave)).ultimo_motivo.startswith(esperado)


async def test_epec_espera_a_transmissao_em_voo(cliente, tenant_pronto, chave) -> None:
    await _gravar(chave, status="sem_confirmacao", ultimo_motivo=EM_VOO, proxima_tentativa=OUTRO)
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"


# ---------------------------------------------------------------- CT-e, CT-e OS e MDF-e: a consulta do próprio modelo


URL_MDFE = "https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx"
URL_CONSULTA_MDFE = "https://mdfe-homologacao.go.invalido/ws/MDFeConsulta"


def _sit_mdfe(cstat: str, *, com_protocolo: bool = True) -> bytes:
    """`retConsSitMDFe` com o protocolo do `retMDFe` de `tests.test_contingencia_mdfe`."""
    recepcao = mdfe.ret_mdfe(mdfe.CHAVE, cstat).decode()
    inicio, fim = recepcao.index("<protMDFe"), recepcao.index("</protMDFe>") + len("</protMDFe>")
    corpo = recepcao.replace("<retMDFe ", "<retConsSitMDFe ").replace(
        "</retMDFe>", "</retConsSitMDFe>"
    )
    if not com_protocolo:
        corpo = corpo.replace(recepcao[inicio:fim], "")
    return corpo.encode()


MODELOS = {
    "57": (
        "/v1/transportes/cte/emitir",
        cte.pedido_offline,
        cte.CHAVE_OFFLINE,
        (cte.URL_NORMAL, cte.ret_cte(cte.CHAVE_OFFLINE)),
        (
            cte.URL_CONSULTA_NORMAL,
            lambda *a, **k: cteos_comum.ret_cons_sit(*a, chave=cte.CHAVE_OFFLINE, **k),
        ),
    ),
    "67": (
        "/v1/transportes/cte-os/emitir",
        cte.pedido_offline_os,
        cte.CHAVE_OFFLINE_OS,
        (cte.URL_OS_NORMAL, cteos_comum.ret_cteos(chave=cte.CHAVE_OFFLINE_OS)),
        (
            cte.URL_CONSULTA_NORMAL,
            lambda *a, **k: cteos_comum.ret_cons_sit(*a, chave=cte.CHAVE_OFFLINE_OS, **k),
        ),
    ),
    "58": (
        "/v1/transportes/mdfe/emitir",
        mdfe.payload,
        mdfe.CHAVE,
        (URL_MDFE, mdfe.ret_mdfe(mdfe.CHAVE)),
        (URL_CONSULTA_MDFE, _sit_mdfe),
    ),
}


@pytest.mark.parametrize("consulta", ["autorizado", "nao_consta", "outra_chave"])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_transportes_queda_consulta_antes_de_reenviar(
    modelo, consulta, cliente, tenant_pronto, endpoints, endpoint_mdfe, transporte_falso, sessao_db
) -> None:
    sessao_db.add(
        cte._linha_ws("58", "GO", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, URL_CONSULTA_MDFE, "SVRS")
    )
    await sessao_db.commit()
    rota, pedido, chave, (url_envio, retorno), (url_consulta, situacao) = MODELOS[modelo]
    emitido = await cliente.post(rota, json=pedido(), headers=tenant_pronto["cabecalho"])
    assert emitido.status_code == 200, emitido.text

    async def cair(**_: Any) -> bytes:
        raise QuedaDoProcesso()

    transporte_falso["impl"] = cair
    await derrubada(_transmitir(cliente, tenant_pronto, chave))
    assert (await _linha(chave)).ultimo_motivo == EM_VOO
    await _vencer(chave)

    roteador = Roteador()
    roteador.respostas[url_envio] = retorno
    roteador.respostas[url_consulta] = {
        "autorizado": lambda: situacao("100"),
        "nao_consta": lambda: situacao("217", com_protocolo=False),
        "outra_chave": lambda: situacao("100").replace(chave.encode(), b"5" * 44),
    }[consulta]()
    transporte_falso["impl"] = roteador
    resposta = await _transmitir(cliente, tenant_pronto, chave)

    urls = [url for url, _ in roteador.enviados]
    if consulta == "outra_chave":
        assert resposta.status_code == 504, resposta.text
        assert urls == [url_consulta]
        assert (await _linha(chave)).status == "sem_confirmacao"
        return
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    assert resposta.json()["ja_autorizado"] is (consulta == "autorizado")
    assert urls == ([url_consulta] if consulta == "autorizado" else [url_consulta, url_envio])
    assert (await _documento(chave)).xml_autorizado
    linha = await _linha(chave)
    assert (linha.status, linha.proxima_tentativa) == ("autorizada", None)
