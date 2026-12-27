"""Regularização da NFC-e off-line pelo worker (`app.contingencia.regularizacao_nfce`), com PostgreSQL real.

As NFC-e nascem pela rota (`POST /v1/nfce/emitir` com tpEmis 9); o worker roda com sessões próprias, como no ARQ.
O relógio é passado (`relogio`), nunca o de parede; a ordem entre os workers é imposta por eventos, não por sleep.
Nenhum endereço é chamado: o autorizador é um dublê que conta envios e consultas por chave.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from app.contingencia import regularizacao_nfce as worker
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import func, select, update

from tests.contrato_v2_comum import NS_DSIG, prot_nfe, resposta_homologacao, situacao
from tests.nfe_comum import NS, retorno_nfe, tenant_com_escopo
from tests.test_contingencia_nfce import _offline, endpoints_nfce
from tests.test_fase2_certificado import SENHA, gerar_pfx

__all__ = ["endpoints_nfce"]

FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b"<soap:Reason><soap:Text>Erro</soap:Text></soap:Reason></soap:Fault>"
    b"</soap:Body></soap:Envelope>"
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def _chave(corpo: bytes) -> str:
    inf = etree.fromstring(corpo).find(f".//{{{NS}}}infNFe")
    if inf is not None:
        return inf.attrib["Id"][3:]
    return etree.fromstring(corpo).findtext(f".//{{{NS}}}chNFe") or ""


class Sefaz:
    """Autorizador falso: `modo` decide o envio; a consulta autoriza a chave que recebeu (ou 217)."""

    def __init__(self) -> None:
        self.envios: Counter[str] = Counter()
        self.consultas: Counter[str] = Counter()
        self.recebidas: dict[str, bytes] = {}
        self.modo = "autorizar"
        self.consulta = "pela_recepcao"
        self.antes_de_responder = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chave = _chave(corpo)
        if b"<consSitNFe" in corpo:
            self.consultas[chave] += 1
            if self.consulta == "cair":
                raise TimeoutError("consulta sem resposta")
            if self.consulta == "pela_recepcao" and chave in self.recebidas:
                digest = etree.fromstring(self.recebidas[chave]).findtext(
                    f".//{{{NS_DSIG}}}DigestValue"
                )
                return situacao(chave, protocolo=prot_nfe(chave, digest))
            return situacao(chave, cstat=self.consulta if self.consulta.isdigit() else "217")
        self.envios[chave] += 1
        if self.antes_de_responder is not None:
            await self.antes_de_responder(chave)
        if self.modo == "cair":
            raise TimeoutError("SEFAZ sem resposta")
        if self.modo == "fault":
            return FAULT
        if self.modo == "rejeitar":
            return retorno_nfe(
                "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
                f'<protNFe versao="4.00"><infProt><chNFe>{chave}</chNFe>'
                "<cStat>225</cStat><xMotivo>Falha no Schema XML</xMotivo></infProt></protNFe>"
            )
        if self.modo == "duplicidade":
            return retorno_nfe("<cStat>204</cStat><xMotivo>Duplicidade de NF-e</xMotivo>")
        self.recebidas[chave] = corpo
        return resposta_homologacao(corpo)


@pytest.fixture
def sefaz() -> Sefaz:
    return Sefaz()


async def _emitir(cliente, cab: dict, quantas: int = 1) -> list[str]:
    chaves = []
    for _ in range(quantas):
        resposta = await cliente.post(
            "/v1/nfce/emitir",
            json=_offline(),
            headers={**cab, "Idempotency-Key": f"pdv-{uuid.uuid4().hex[:16]}"},
        )
        assert resposta.status_code == 201, resposta.text
        chaves.append(resposta.json()["chave"])
    return chaves


async def _linha(chave: str) -> DocumentoContingencia:
    async with obter_sessionmaker()() as sessao:
        linha = await sessao.scalar(
            select(DocumentoContingencia).where(DocumentoContingencia.chave == chave)
        )
        assert linha is not None
        return linha


async def _documento(chave: str) -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
        assert documento is not None
        return documento


async def _rodar(
    sefaz: Sefaz, agora: datetime, *, limite: int = 20, transportes=None
) -> dict[str, int]:
    def transporte_de(_sessao, tenant_id):
        if transportes is not None:
            transportes.append(tenant_id)
        return Transporte(sefaz)

    async with obter_sessionmaker()() as sessao:
        return await worker.processar_pendentes(
            sessao, transporte_de=transporte_de, limite=limite, relogio=lambda: agora
        )


class Transporte:
    def __init__(self, sefaz: Sefaz) -> None:
        self._sefaz = sefaz

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return await self._sefaz(url=url, corpo=corpo, timeout_s=timeout_s)


async def _agora(chave: str) -> datetime:
    """Um instante dentro do prazo legal da NFC-e (o prazo conta da emissão gravada)."""
    return (await _linha(chave)).emitido_em + timedelta(minutes=10)


# ------------------------------------------------------------------ sucesso, rejeição, queda, repetição


async def test_pendente_e_transmitida_autorizada_e_sai_da_fila(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    contagem = await _rodar(sefaz, agora)

    assert contagem["autorizadas"] == 1 and sefaz.envios == Counter({chave: 1})
    assert sefaz.consultas == Counter(), "pendente sem envio anterior não precisa de consulta"
    linha = await _linha(chave)
    assert (linha.status, linha.tentativas, linha.proxima_tentativa) == ("autorizada", 1, None)
    documento = await _documento(chave)
    assert documento.protocolo and documento.xml_autorizado
    async with obter_sessionmaker()() as sessao:
        fatura = await sessao.get(Invoice, documento.invoice_id)
        assert fatura is not None and fatura.status is StatusFatura.AUTORIZADA
    # Repetir a rodada não transmite de novo.
    assert (await _rodar(sefaz, agora + timedelta(days=1)))["autorizadas"] == 0
    assert sefaz.envios[chave] == 1


async def test_rejeicao_fica_rejeitada_e_nao_volta_a_fila(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "rejeitar"

    assert (await _rodar(sefaz, agora))["rejeitadas"] == 1

    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_cstat, linha.proxima_tentativa) == ("rejeitada", "225", None)
    assert (await _rodar(sefaz, agora + timedelta(hours=2)))["rejeitadas"] == 0
    assert sefaz.envios[chave] == 1


async def test_queda_espera_e_consulta_antes_de_reenviar(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "cair"

    assert (await _rodar(sefaz, agora))["sem_confirmacao"] == 1
    linha = await _linha(chave)
    assert (linha.status, linha.tentativas) == ("sem_confirmacao", 1)
    assert linha.proxima_tentativa == agora + timedelta(minutes=1)
    assert (await _documento(chave)).codigo_status == "SEM_CONF"

    # Antes da espera, nada; depois, consulta (não consta) e só então transmite.
    assert sum((await _rodar(sefaz, agora + timedelta(seconds=30))).values()) == 0
    sefaz.modo = "autorizar"
    sefaz.consulta = "217"
    assert (await _rodar(sefaz, agora + timedelta(minutes=1)))["autorizadas"] == 1
    assert sefaz.consultas[chave] == 1 and sefaz.envios[chave] == 2


async def test_sem_desfecho_ja_autorizada_la_nao_reenvia(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    """O envio chegou, a resposta não: a consulta acha a autorização e grava a prova, sem segundo envio."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    async def chegou_e_caiu(chave_enviada: str) -> None:
        sefaz.recebidas[chave_enviada] = b""

    sefaz.modo = "cair"
    sefaz.antes_de_responder = chegou_e_caiu
    await _rodar(sefaz, agora)
    sefaz.antes_de_responder = None
    # O dublê guarda o XML que recebeu (a consulta devolve o digest dele).
    sefaz.recebidas[chave] = (await _documento(chave)).xml_assinado.encode()

    assert (await _rodar(sefaz, agora + timedelta(minutes=1)))["autorizadas"] == 1
    assert sefaz.envios[chave] == 1 and sefaz.consultas[chave] == 1
    linha = await _linha(chave)
    assert linha.status == "autorizada" and (await _documento(chave)).protocolo


@pytest.mark.parametrize("consulta", ["105", "cair"])
async def test_consulta_sem_veredito_adia_sem_reenviar(
    cliente, tenant_pronto, endpoints_nfce, sefaz, consulta
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "cair"
    await _rodar(sefaz, agora)
    sefaz.consulta = consulta

    contagem = await _rodar(sefaz, agora + timedelta(minutes=1))

    assert contagem["adiadas"] == 1 and sefaz.envios[chave] == 1
    linha = await _linha(chave)
    assert linha.status == "sem_confirmacao"
    assert linha.proxima_tentativa == agora + timedelta(minutes=2)


async def test_duplicidade_fica_sem_confirmacao_para_consultar(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "duplicidade"

    assert (await _rodar(sefaz, agora))["sem_confirmacao"] == 1

    linha = await _linha(chave)
    assert (linha.status, linha.ultimo_cstat) == ("sem_confirmacao", "204")
    assert linha.proxima_tentativa == agora + timedelta(minutes=1)


async def test_soap_fault_fica_sem_confirmacao_como_a_queda(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    """O SOAP Fault não prova que a NFC-e não foi recebida: a linha fica sem confirmação, com a tentativa contada, e a
    próxima rodada consulta antes de reenviar."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "fault"
    assert (await _rodar(sefaz, agora))["sem_confirmacao"] == 1
    linha = await _linha(chave)
    assert (linha.status, linha.tentativas) == ("sem_confirmacao", 1)


async def test_nada_enviado_volta_a_pendente(cliente, tenant_pronto, endpoints_nfce, sefaz) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    circuito = registro_padrao.obter("sefaz:GO:homologacao:65:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()

    assert (await _rodar(sefaz, agora))["adiadas"] == 1

    linha = await _linha(chave)
    assert (linha.status, linha.tentativas) == ("pendente", 0)
    assert linha.proxima_tentativa == agora + timedelta(minutes=1)


def test_espera_crescente() -> None:
    assert [worker.espera(n) for n in range(6)] == [
        timedelta(minutes=1),
        timedelta(minutes=1),
        timedelta(minutes=5),
        timedelta(minutes=15),
        timedelta(hours=1),
        timedelta(hours=1),
    ]


# ------------------------------------------------------------------ dois workers e worker que cai


async def test_dois_workers_sem_dupla_transmissao_nem_numero_repetido(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    chaves = await _emitir(cliente, tenant_pronto["cabecalho"], quantas=6)
    agora = max([await _agora(chave) for chave in chaves])
    em_voo: list[str] = []
    primeiro_na_rede, dois = asyncio.Event(), asyncio.Event()

    async def segurar(chave: str) -> None:
        # O 1º envio só termina quando o 2º worker também estiver na rede: os dois trabalham ao mesmo tempo, e o 2º
        # escolhe o item enquanto o 1º está no meio do envio (sem trava, só com a reserva).
        em_voo.append(chave)
        primeiro_na_rede.set()
        if len(em_voo) >= 2:
            dois.set()
        await asyncio.wait_for(dois.wait(), timeout=60)

    sefaz.antes_de_responder = segurar
    tarefa_a = asyncio.create_task(_rodar(sefaz, agora))
    await primeiro_na_rede.wait()
    tarefa_b = asyncio.create_task(_rodar(sefaz, agora))
    primeiro, segundo = await tarefa_a, await tarefa_b

    assert em_voo[0] != em_voo[1], "o 2º worker pegou o item que o 1º estava transmitindo"
    assert primeiro["autorizadas"] >= 1 and segundo["autorizadas"] >= 1, (primeiro, segundo)
    assert primeiro["autorizadas"] + segundo["autorizadas"] == 6
    assert sefaz.envios == Counter(dict.fromkeys(chaves, 1)), "alguma NFC-e saiu duas vezes"
    async with obter_sessionmaker()() as sessao:
        numeros = (
            await sessao.scalars(
                select(FiscalDocument.numero).where(FiscalDocument.chave.in_(chaves))
            )
        ).all()
        assert len(set(numeros)) == 6
        autorizadas = await sessao.scalar(
            select(func.count())
            .select_from(DocumentoContingencia)
            .where(DocumentoContingencia.status == "autorizada")
        )
        assert autorizadas == 6


async def test_worker_que_cai_no_meio_devolve_o_item_e_o_outro_consulta_antes(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    na_rede = asyncio.Event()

    async def cair_o_processo(chave_enviada: str) -> None:
        sefaz.recebidas[chave_enviada] = b""
        na_rede.set()
        await asyncio.Event().wait()  # o processo morre aqui (a tarefa é cancelada)

    sefaz.antes_de_responder = cair_o_processo
    tarefa = asyncio.create_task(_rodar(sefaz, agora))
    await na_rede.wait()
    tarefa.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarefa
    sefaz.antes_de_responder = None
    sefaz.recebidas[chave] = (await _documento(chave)).xml_assinado.encode()

    linha = await _linha(chave)
    assert linha.status == "sem_confirmacao" and linha.proxima_tentativa == agora + worker.RESERVA
    # Enquanto a reserva vale, ninguém pega o item.
    assert sum((await _rodar(sefaz, agora + timedelta(minutes=4))).values()) == 0
    # Vencida, o outro worker consulta antes: a NFC-e já estava lá, e não sai de novo.
    contagem = await _rodar(sefaz, agora + worker.RESERVA)
    assert contagem["autorizadas"] == 1
    assert sefaz.envios[chave] == 1 and sefaz.consultas[chave] == 1


@pytest.mark.parametrize("retomada_por", ["fila", "chave"])
async def test_envio_abandonado_na_espera_da_fila_nao_parece_em_voo_para_a_rota(
    retomada_por, cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso, monkeypatch
) -> None:
    """A consulta da retomada não respondeu: a linha espera a vez dela, e a rota pode transmitir enquanto isso."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    async def cair_o_processo(_chave: str) -> None:
        raise asyncio.CancelledError

    sefaz.antes_de_responder = cair_o_processo
    with pytest.raises(asyncio.CancelledError):
        await _rodar(sefaz, agora)
    sefaz.antes_de_responder = None
    sefaz.consulta = "cair"
    retomada = agora + worker.RESERVA
    if retomada_por == "fila":
        assert (await _rodar(sefaz, retomada))["adiadas"] == 1
    else:
        async with obter_sessionmaker()() as sessao:
            await worker.regularizar_agora(
                sessao,
                tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
                chave=chave,
                transporte=Transporte(sefaz),
                relogio=lambda: retomada,
            )
    linha = await _linha(chave)
    assert linha.status == "sem_confirmacao"
    assert linha.proxima_tentativa == retomada + timedelta(minutes=1)

    monkeypatch.setattr("app.core.retorno_de_evento.agora", lambda: retomada)
    sefaz.consulta = "217"
    transporte_falso["impl"] = sefaz
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200 and resposta.json()["autorizado"], resposta.text
    assert sefaz.consultas[chave] == 2 and sefaz.envios[chave] == 2


async def test_autorizada_por_outro_caminho_durante_o_envio(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    """A rota (ou a reconciliação) grava a autorização enquanto o worker espera a rede: vale a gravada."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    async def outro_autoriza(chave_enviada: str) -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(FiscalDocument)
                .where(FiscalDocument.chave == chave_enviada)
                .values(
                    protocolo="152260000000777", xml_autorizado="<nfeProc/>", codigo_status="100"
                )
            )
            await outra.commit()

    sefaz.antes_de_responder = outro_autoriza
    sefaz.modo = "rejeitar"

    assert (await _rodar(sefaz, agora))["autorizadas"] == 1

    linha = await _linha(chave)
    assert linha.status == "autorizada"
    assert (await _documento(chave)).protocolo == "152260000000777"


async def test_autorizada_por_outro_caminho_e_a_resposta_nao_volta(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    async def outro_autoriza(chave_enviada: str) -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(FiscalDocument)
                .where(FiscalDocument.chave == chave_enviada)
                .values(protocolo="152260000000778", xml_autorizado="<nfeProc/>")
            )
            await outra.commit()

    sefaz.antes_de_responder = outro_autoriza
    sefaz.modo = "cair"

    assert (await _rodar(sefaz, agora))["autorizadas"] == 1
    assert (await _linha(chave)).status == "autorizada"


async def test_ja_autorizada_antes_da_rodada_so_sincroniza(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(protocolo="152260000000779", xml_autorizado="<nfeProc/>")
        )
        await outra.commit()

    assert (await _rodar(sefaz, await _agora(chave)))["autorizadas"] == 1
    assert sefaz.envios == Counter()


async def test_falha_inesperada_isola_o_item(
    cliente, tenant_pronto, endpoints_nfce, sefaz, monkeypatch
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    def explode(*_args):
        raise RuntimeError("retorno ilegível")

    from app.contingencia import transmissao

    perfil = transmissao.perfil_de("65")
    monkeypatch.setattr(
        worker,
        "perfil_de",
        lambda _modelo: perfil.__class__(
            **{
                **{c: getattr(perfil, c) for c in perfil.__dataclass_fields__},
                "interpretar": explode,
            }
        ),
    )

    assert (await _rodar(sefaz, agora))["falhas"] == 1

    # A linha diz que há envio sem desfecho (a próxima rodada consulta antes de qualquer reenvio), guarda o motivo
    # visível em GET /v1/contingencia/{chave} e espera a maior espera: a fila não repete o erro a cada rodada.
    linha = await _linha(chave)
    assert linha.status == "sem_confirmacao"
    assert linha.proxima_tentativa == agora + worker.ESPERAS[-1]
    # Só a frase estável com o tipo: o texto da exceção ("retorno ilegível") fica no log, nunca na resposta.
    assert (
        linha.ultimo_motivo == "falha inesperada no worker (RuntimeError); detalhe no log do worker"
    )
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert "falha inesperada" in estado.json()["ultimo_motivo"]
    assert sum((await _rodar(sefaz, agora + timedelta(minutes=59))).values()) == 0


async def test_erro_da_consulta_fora_da_lista_conhecida_fica_visivel(
    cliente, tenant_pronto, endpoints_nfce, sefaz, monkeypatch
) -> None:
    """Só queda, recusa do envelope e resposta fora do leiaute adiam; outro erro (aqui, resposta de outra chave) não
    vira 'sem veredito' silencioso: a linha anota a falha."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    sefaz.modo = "cair"
    await _rodar(sefaz, agora)

    async def outra_chave(*_args, **_kwargs):
        raise ValueError("resposta de consulta pertence a outra chave")

    monkeypatch.setattr(worker.reconciliacao, "reconciliar", outra_chave)

    contagem = await _rodar(sefaz, agora + timedelta(minutes=1))

    assert (contagem["falhas"], contagem["adiadas"]) == (1, 0)
    linha = await _linha(chave)
    assert (
        linha.ultimo_motivo == "falha inesperada no worker (ValueError); detalhe no log do worker"
    )
    assert sefaz.envios[chave] == 1


async def test_a_linha_que_sumiu_durante_a_rodada_nao_trava_a_anotacao(
    cliente, tenant_pronto, endpoints_nfce, sefaz, monkeypatch
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)

    async def some(sessao, linha, **_kwargs):
        await sessao.delete(linha)
        await sessao.commit()
        raise RuntimeError("documento apagado")

    monkeypatch.setattr(worker, "_uma", some)

    assert (await _rodar(sefaz, agora))["falhas"] == 1


async def test_documento_relido_com_trava_antes_de_sincronizar(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    """Outra sessão autoriza a nota e segura a linha do documento: o worker espera a trava, relê e só sincroniza."""
    from sqlalchemy import text

    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(protocolo="152260000000780", xml_autorizado="<nfeProc/>")
        )
        tarefa = asyncio.create_task(_rodar(sefaz, agora))
        # Espera o worker ficar bloqueado na linha do documento (sem relógio: a condição, não um tempo).
        async with obter_sessionmaker()() as observador:
            for _ in range(10_000):
                esperando = await observador.scalar(
                    text(
                        "select count(*) from pg_stat_activity "
                        "where wait_event_type = 'Lock' and datname = current_database()"
                    )
                )
                if esperando or tarefa.done():
                    break
                await asyncio.sleep(0)
        await outra.commit()
    contagem = await tarefa

    assert contagem["autorizadas"] == 1
    assert sefaz.envios == Counter(), "documento lido sem trava: a nota autorizada saiu de novo"


# ------------------------------------------------------------------ prazo, produção, escopo, tenant


async def test_prazo_vencido_avisa_uma_vez_e_transmite(
    cliente, tenant_pronto, endpoints_nfce, sefaz, sessao_db
) -> None:
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == tenant_pronto["tenant"]["id"])
        .values(webhook_url="https://cliente.invalido/webhook")
    )
    await sessao_db.commit()
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    linha = await _linha(chave)
    depois = linha.prazo_transmissao + timedelta(minutes=1)
    sefaz.modo = "cair"

    assert (await _rodar(sefaz, depois))["avisos"] == 1
    assert sefaz.envios[chave] == 1, "o prazo vencido não impede a transmissão (150, fora de prazo)"
    assert (await _rodar(sefaz, depois + timedelta(hours=2)))["avisos"] == 0
    async with obter_sessionmaker()() as sessao:
        avisos = (
            await sessao.scalars(
                select(WebhookDelivery).where(WebhookDelivery.tipo_evento == worker.AVISO_PRAZO)
            )
        ).all()
    assert len(avisos) == 1 and avisos[0].payload["chave"] == chave
    assert avisos[0].payload["prazo_regra"].startswith("fim do primeiro dia útil")


async def test_producao_desligada_nao_transmite(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    agora = await _agora(chave)
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoContingencia)
            .where(DocumentoContingencia.chave == chave)
            .values(ambiente="1")
        )
        # Endpoints de produção existem: sem a trava, a NFC-e sairia.
        for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_CONSULTA_PROTOCOLO):
            outra.add(
                WebserviceSefaz(
                    uf="GO",
                    modelo="65",
                    ambiente="1",
                    servico=servico,
                    url="https://producao.sefaz.invalida/nfce/ws",
                    versao_soap="1.2",
                    versao_layout="4.00",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
        await outra.commit()

    assert (await _rodar(sefaz, agora))["bloqueadas"] == 1

    assert sefaz.envios == Counter()
    linha = await _linha(chave)
    assert linha.status == "pendente" and linha.proxima_tentativa == agora + timedelta(hours=1)


@pytest.mark.parametrize("escopos", [None, ["leitura"], ["leitura", "producao"], []])
async def test_chave_sem_escopo_de_emissao_nao_transmite(
    cliente, tenant_pronto, endpoints_nfce, sefaz, escopos
) -> None:
    """Sem lista, ou trocada por uma chave só de leitura enquanto a nota off-line esperava."""
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(Tenant)
            .where(Tenant.id == tenant_pronto["tenant"]["id"])
            .values(api_key_escopos=escopos)
        )
        await outra.commit()

    assert (await _rodar(sefaz, await _agora(chave)))["bloqueadas"] == 1
    assert sefaz.envios == Counter()


async def test_sem_endpoint_espera_sem_transmitir(cliente, tenant_pronto, sefaz) -> None:
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])

    assert (await _rodar(sefaz, await _agora(chave)))["bloqueadas"] == 1
    assert sefaz.envios == Counter() and (await _linha(chave)).status == "pendente"


async def test_cada_nfce_vai_com_o_transporte_do_proprio_tenant(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    outro = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=outro["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    await _emitir(cliente, tenant_pronto["cabecalho"])
    await _emitir(cliente, outro["cabecalho"])
    async with obter_sessionmaker()() as sessao:
        ultima = await sessao.scalar(select(func.max(DocumentoContingencia.emitido_em)))
    agora = ultima + timedelta(minutes=10)
    usados: list[uuid.UUID] = []

    assert (await _rodar(sefaz, agora, transportes=usados))["autorizadas"] == 2

    # Mesmo emitente e mesmo número nos dois tenants: a chave pode coincidir, o tenant não.
    donos = {uuid.UUID(tenant_pronto["tenant"]["id"]), uuid.UUID(outro["tenant"]["id"])}
    assert sorted(usados) == sorted(donos)


async def test_tarefa_do_worker_sem_pendentes(sessao_db) -> None:
    from app.worker.main import regularizar_nfce_offline

    contagem = await regularizar_nfce_offline({})
    assert sum(contagem.values()) == 0


async def test_a_rodada_para_no_limite_e_o_resto_fica_na_fila(
    cliente, tenant_pronto, endpoints_nfce, sefaz
) -> None:
    chaves = await _emitir(cliente, tenant_pronto["cabecalho"], quantas=2)
    agora = max([await _agora(chave) for chave in chaves])

    assert (await _rodar(sefaz, agora, limite=1))["autorizadas"] == 1
    assert sum(sefaz.envios.values()) == 1
    assert (await _rodar(sefaz, agora, limite=1))["autorizadas"] == 1
    assert sefaz.envios == Counter(dict.fromkeys(chaves, 1))


def test_o_transporte_padrao_e_o_mtls_do_tenant() -> None:
    from app.nfe.transporte_tenant import TransporteDoTenant

    assert isinstance(worker.transporte_do_tenant(object(), uuid.uuid4()), TransporteDoTenant)


# ------------------------------------------------------------------ POST /v1/nfce/{chave}/regularizacao


async def _regularizar(cliente, cab: dict, chave: str, uf: str = "GO"):
    return await cliente.post(f"/v1/nfce/{chave}/regularizacao?uf={uf}", headers=cab)


async def test_rota_regulariza_pelo_caminho_do_worker(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = sefaz
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    sefaz.antes_de_responder = None

    resposta = await _regularizar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["status"], corpo["autorizada"], corpo["simulada"]) == ("authorized", True, False)
    assert corpo["protocolo"] and corpo["tentativas"] == 1
    assert sefaz.envios == Counter({chave: 1})
    # Repetir não transmite de novo, e a consulta diz o mesmo.
    de_novo = await _regularizar(cliente, tenant_pronto["cabecalho"], chave)
    assert de_novo.json()["status"] == "authorized" and sefaz.envios[chave] == 1
    consulta = await cliente.get(
        f"/v1/nfce/{chave}/regularizacao", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.json() == de_novo.json()
    # A rodada do worker não encontra mais nada.
    assert sum((await _rodar(sefaz, await _agora(chave))).values()) == 0


async def test_rota_respeita_a_reserva_de_outro_worker(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = sefaz
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoContingencia)
            .where(DocumentoContingencia.chave == chave)
            .values(proxima_tentativa=func.now() + timedelta(minutes=5))
        )
        await outra.commit()

    resposta = await _regularizar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 200 and resposta.json()["status"] == "pending"
    assert sefaz.envios == Counter()


async def test_rota_com_rejeicao_e_queda(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = sefaz
    (queda, rejeicao) = await _emitir(cliente, tenant_pronto["cabecalho"], quantas=2)
    sefaz.modo = "cair"
    caiu = await _regularizar(cliente, tenant_pronto["cabecalho"], queda)
    assert caiu.json()["status"] == "processing" and caiu.json()["autorizada"] is False
    sefaz.modo = "rejeitar"
    rejeitada = await _regularizar(cliente, tenant_pronto["cabecalho"], rejeicao)
    assert (rejeitada.json()["status"], rejeitada.json()["cstat"]) == ("rejected", "225")
    # Rejeitada é veredito: repetir não transmite.
    await _regularizar(cliente, tenant_pronto["cabecalho"], rejeicao)
    assert sefaz.envios[rejeicao] == 1


async def test_rota_falha_inesperada_fica_na_linha(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso, monkeypatch
) -> None:
    transporte_falso["impl"] = sefaz
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])

    async def explode(*_args, **_kwargs):
        raise RuntimeError("inesperado")

    monkeypatch.setattr(worker, "_uma", explode)

    resposta = await _regularizar(cliente, tenant_pronto["cabecalho"], chave)

    assert resposta.status_code == 200
    assert (
        resposta.json()["motivo"]
        == "falha inesperada no worker (RuntimeError); detalhe no log do worker"
    )


async def test_rota_outro_tenant_e_chave_desconhecida(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso
) -> None:
    transporte_falso["impl"] = sefaz
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    outro = await tenant_com_escopo(cliente)

    resposta = await _regularizar(cliente, outro["cabecalho"], chave)
    consulta = await cliente.get(f"/v1/nfce/{chave}/regularizacao", headers=outro["cabecalho"])

    assert resposta.status_code == 404 and consulta.status_code == 404
    assert sefaz.envios == Counter()


async def test_regularizar_agora_de_chave_que_nao_e_off_line(sessao_db, tenant_pronto) -> None:
    linha = await worker.regularizar_agora(
        sessao_db,
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        chave="5" * 44,
        transporte=Transporte(Sefaz()),
    )
    assert linha is None


async def test_texto_da_excecao_nao_vaza_para_o_motivo(
    cliente, tenant_pronto, endpoints_nfce, sefaz, transporte_falso, monkeypatch
) -> None:
    """O texto da exceção pode trazer XML, chave ou documento: a resposta só tem o tipo."""
    transporte_falso["impl"] = sefaz
    (chave,) = await _emitir(cliente, tenant_pronto["cabecalho"])
    segredo = f"<NFe><infNFe Id='NFe{chave}'><dest><CPF>11144477735</CPF></dest></infNFe></NFe>"

    async def explode(*_args, **_kwargs):
        raise RuntimeError(segredo)

    monkeypatch.setattr(worker, "_uma", explode)

    resposta = await _regularizar(cliente, tenant_pronto["cabecalho"], chave)
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])

    for texto in (resposta.text, estado.text):
        assert "11144477735" not in texto and "<NFe>" not in texto
