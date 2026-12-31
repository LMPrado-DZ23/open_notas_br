"""Um número nunca está ao mesmo tempo em envio de emissão e em envio de inutilização.

A inutilização e a emissão reservam o número no banco antes da rede, sob a trava do contador da série. Rota real, conexões
reais do PostgreSQL e autorizador dublê: um dos dois lados fica parado na rede enquanto o outro tenta entrar.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from collections.abc import Callable

import pytest
from app.certificates.cofre import ErroCertificado
from app.contingencia import servico as contingencia
from app.contrato_v2 import numeracao as numeracao_v2
from app.core import retorno_de_evento
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.nfe import numeracao
from lxml import etree
from sqlalchemy import delete, select, text, update

from tests.contingencia_v2_comum import cai, corpo_em_contingencia, emitir, epec, recusa, rota
from tests.contrato_v2_comum import NS, pedido, pedido_nfce
from tests.test_contrato_v2_nfse import ESPERANDO_POR_ESTA
from tests.test_contrato_v2_operacoes import _inutilizar, _pedido_inut
from tests.test_nfce_emitir_rota import _pedido_nfce
from tests.test_nfce_inutilizacao_integracao import ret_inut
from tests.test_nfe_autorizada_com_alerta import sefaz
from tests.test_nfe_emissao_servico import PEDIDO
from tests.trava_controlada import ate, controlar_trava

__all__ = ["sefaz"]

SERIE = 7
CONTINGENCIA = {
    "contingencia": {
        "dh_cont": "2026-01-02T08:00:00-03:00",
        "justificativa": "SEFAZ de origem fora do ar",
    }
}


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()
    assert rede_sem_trava.avisos == {}


def inutiliza(cstat: str = "102", **extra: str) -> Callable[[bytes], bytes]:
    """O `retInutNFe` da faixa que veio no pedido."""

    def responder(corpo: bytes) -> bytes:
        inf = etree.fromstring(corpo).find(f".//{{{NS}}}infInut")
        campos = {
            nome: inf.findtext(f"{{{NS}}}{tag}")
            for nome, tag in (
                ("modelo", "mod"),
                ("serie", "serie"),
                ("inicial", "nNFIni"),
                ("final", "nNFFin"),
                ("ano", "ano"),
                ("cnpj", "CNPJ"),
            )
        }
        return ret_inut(**{**campos, "cstat": cstat, **extra})

    return responder


class Cena:
    def __init__(self, cliente, tenant, sefaz, transporte) -> None:
        self.cliente, self.tenant, self.sefaz = cliente, tenant, sefaz
        self.inutilizacao: Callable[[bytes], bytes] = inutiliza()
        self.inutilizacoes = 0
        self.parar_em: str | None = None
        self.na_rede, self.liberar = asyncio.Event(), asyncio.Event()
        self.paradas: list[asyncio.Task] = []
        transporte["impl"] = self

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        servico = "inutilizacao" if b"<inutNFe" in corpo else "emissao"
        self.inutilizacoes += servico == "inutilizacao"
        if servico == self.parar_em and not self.na_rede.is_set():
            self.na_rede.set()
            await self.liberar.wait()
        if servico == "inutilizacao":
            return self.inutilizacao(corpo)
        return await self.sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    async def inutilizar(self, versao: str, modelo: str = "nfe", inicio=1, fim=2, **extra):
        if versao == "v2":
            corpo = _pedido_inut("homologacao", serie=SERIE) | extra
            corpo |= {"numero_inicial": inicio, "numero_final": fim}
            return await _inutilizar(self.cliente, self.tenant, corpo, modelo)
        corpo = {
            "uf": "GO",
            "ano": "26",
            "modelo": "55" if modelo == "nfe" else "65",
            "serie": SERIE,
            "numero_inicial": inicio,
            "numero_final": fim,
            "justificativa": "Falha de energia durante a emissao",
        }
        return await self.cliente.post(
            "/v1/nfe/inutilizacao", json=corpo, headers=self.tenant["cabecalho"]
        )

    async def emitir(self, forma: str, *, chave: str | None = None, **extra):
        """Uma emissão com número automático. `v2-nfce-9` é a NFC-e off-line pela /v2. `chave`: a `Idempotency-Key` da /v1."""
        versao, modelo, tipo = forma.split("-")
        if versao == "v2":
            if tipo == "1":
                montar = pedido if modelo == "nfe" else pedido_nfce
                corpo = montar(ambiente="homologacao", serie=SERIE, **extra)
            else:
                corpo = corpo_em_contingencia(modelo, tipo, serie=SERIE, **extra)
            return await emitir(self.cliente, self.tenant, modelo, corpo)
        if modelo == "nfe":
            corpo = {**copy.deepcopy(PEDIDO), "serie": SERIE}
        else:
            corpo = _pedido_nfce(serie=SERIE)
        rota = "gerar" if tipo == "gerar" else "emitir"
        if tipo not in ("1", "gerar"):
            corpo |= {**CONTINGENCIA, "tipo_emissao": tipo}
        return await self.cliente.post(
            f"/v1/{modelo}/{rota}",
            json=corpo,
            headers={**self.tenant["cabecalho"], "Idempotency-Key": chave or uuid.uuid4().hex},
        )

    async def segurar(self, servico: str, tarefa) -> asyncio.Task:
        """Começa `tarefa` e devolve quando ela está parada na rede."""
        self.parar_em = servico
        feita = asyncio.create_task(tarefa)
        self.paradas.append(feita)
        await ate(self.na_rede, feita)
        return feita

    async def numeros(self) -> list[int]:
        async with obter_sessionmaker()() as sessao:
            return sorted(int(n) for n in await sessao.scalars(select(FiscalDocument.numero)))

    async def reservas(self) -> list[tuple[str, str, str | None]]:
        async with obter_sessionmaker()() as sessao:
            linhas = await sessao.scalars(select(NfeInutilizacao))
            return [(i.numero_inicial, i.numero_final, i.cstat) for i in linhas]

    async def serie(self, modelo: str = "nfe") -> dict:
        lida = await self.cliente.get(
            f"/v2/{modelo}/series/{SERIE}", headers=self.tenant["cabecalho"]
        )
        assert lida.status_code == 200, lida.text
        return lida.json()


@pytest.fixture
async def cena(cliente, tenant_pronto, sefaz, transporte_falso, sessao_db):
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="65",
            ambiente="2",
            servico=ServicoSefaz.NFE_INUTILIZACAO,
            url="https://homologacao.sefaz.invalida/nfce/inut",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()
    montada = Cena(cliente, tenant_pronto, sefaz, transporte_falso)
    yield montada
    # O teste que falhou no meio não deixa requisição com transação aberta para trás.
    montada.liberar.set()
    await asyncio.gather(*montada.paradas, return_exceptions=True)


def _em_uso(resposta) -> None:
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "NUMERO_EM_USO", resposta.text


FORMAS = [
    "v1-nfe-1",
    "v1-nfe-4",
    "v1-nfe-5",
    "v1-nfce-1",
    "v1-nfce-gerar",
    "v2-nfe-1",
    "v2-nfe-4",
    "v2-nfe-5",
    "v2-nfce-1",
    "v2-nfce-9",
]


@pytest.mark.parametrize("versao", ["v1", "v2"])
@pytest.mark.parametrize("forma", FORMAS)
async def test_a_emissao_pula_a_faixa_que_esta_na_rede(cena, versao, forma) -> None:
    modelo = forma.split("-")[1]
    inutilizacao = await cena.segurar("inutilizacao", cena.inutilizar(versao, modelo))
    feita = await cena.emitir(forma)
    assert feita.status_code == 201, feita.text
    assert await cena.numeros() == [3], "o número da faixa em inutilização não se usa"
    assert await cena.reservas() == [("1", "2", None)]
    cena.liberar.set()
    assert (await inutilizacao).status_code in (200, 201)
    assert await cena.reservas() == [("1", "2", "102")]
    # Homologada, a faixa continua fora, e nenhum número se perde depois dela.
    assert (await cena.emitir(forma)).status_code == 201
    assert await cena.numeros() == [3, 4] and cena.inutilizacoes == 1


@pytest.mark.parametrize("versao", ["v1", "v2"])
@pytest.mark.parametrize("forma", ["v1-nfe-1", "v1-nfe-4", "v1-nfce-1", "v2-nfe-1", "v2-nfe-4"])
async def test_a_faixa_com_nota_na_rede_nao_se_inutiliza(cena, versao, forma) -> None:
    modelo = forma.split("-")[1]
    emissao = await cena.segurar("emissao", cena.emitir(forma))
    _em_uso(await cena.inutilizar(versao, modelo))
    cena.liberar.set()
    assert (await emissao).status_code == 201
    assert cena.inutilizacoes == 0 and await cena.reservas() == []


@pytest.mark.parametrize("versao", ["v1", "v2"])
@pytest.mark.parametrize("forma", ["v1-nfe-5", "v1-nfce-gerar", "v2-nfe-5", "v2-nfce-9"])
async def test_a_nota_gravada_e_ainda_nao_transmitida_segura_o_numero(cena, versao, forma) -> None:
    assert (await cena.emitir(forma)).status_code == 201
    _em_uso(await cena.inutilizar(versao, forma.split("-")[1]))
    assert cena.inutilizacoes == 0 and await cena.reservas() == []


async def test_o_numero_explicito_e_o_reaproveitado_nao_entram_na_faixa_em_envio(cena) -> None:
    cena.sefaz.envio = recusa("778")
    rejeitada = pedido(ambiente="homologacao", serie=SERIE)
    feita = await emitir(cena.cliente, cena.tenant, "nfe", rejeitada)
    assert (feita.json()["estado"], await cena.numeros()) == ("rejeitado", [1])

    inutilizacao = await cena.segurar("inutilizacao", cena.inutilizar("v2", fim=1))
    _em_uso(await cena.emitir("v2-nfe-1", numero=1, finalidade_numero="migracao"))
    feita = await cena.emitir("v2-nfe-1", substitui_referencia=rejeitada["referencia"])
    assert feita.status_code == 201 and await cena.numeros() == [1, 2]
    cena.liberar.set()
    assert (await inutilizacao).json()["estado"] == "homologada"


async def test_o_numero_escolhido_antes_da_faixa_nao_perde_o_seguinte(cena) -> None:
    """O contador para no fim da faixa inutilizada; escolher um número anterior a ela não gasta o próximo."""
    assert (await cena.inutilizar("v2", inicio=2, fim=3)).status_code == 201
    assert (await cena.emitir("v2-nfe-1")).status_code == 201
    assert (await cena.emitir("v2-nfe-1")).status_code == 201
    assert await cena.numeros() == [1, 4] and (await cena.serie())["proximo_numero"] == 5
    outra = await cena.emitir("v2-nfe-1", numero=9, finalidade_numero="migracao")
    assert outra.status_code == 201 and (await cena.serie())["proximo_numero"] == 10
    assert (await cena.inutilizar("v2", inicio=8, fim=8)).status_code == 201
    outra = await cena.emitir("v2-nfe-1", numero=7, finalidade_numero="migracao")
    assert outra.status_code == 201
    assert (await cena.emitir("v2-nfe-1")).status_code == 201
    assert await cena.numeros() == [1, 4, 7, 9, 10]


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_emissao_que_ainda_nao_confirmou_segura_a_inutilizacao(cena, versao) -> None:
    """Duas conexões: a emissão com o número reservado e o documento por confirmar; a inutilização espera e o vê."""
    async with obter_sessionmaker()() as emissao:
        tenant_id = uuid.UUID(cena.tenant["tenant"]["id"])
        numero = await numeracao.reservar(
            emissao, tenant_id, emitente="11222333000181", ambiente="2", serie=SERIE
        )
        tarefa = asyncio.create_task(cena.inutilizar(versao))
        while not await emissao.scalar(text(ESPERANDO_POR_ESTA)):
            assert not tarefa.done(), (await tarefa).text
            await asyncio.sleep(0.01)
        emissao.add(
            FiscalDocument(
                tenant_id=tenant_id,
                tipo_documento="nfe",
                ambiente="homologacao",
                chave=f"5226121122233300018155{SERIE:03d}{numero:09d}1000000000",
                numero=str(numero),
                serie=str(SERIE),
            )
        )
        await emissao.commit()
    _em_uso(await tarefa)
    assert cena.inutilizacoes == 0


@pytest.mark.parametrize("caminho", ["v1-transmitir", "v1-epec", "regularizar"])
async def test_a_nota_recusada_nao_volta_a_rede_com_a_faixa_em_envio(cena, caminho) -> None:
    """O EPEC recusado liberou o número; com a inutilização dele na rede, o reenvio espera o desfecho dela."""
    cena.sefaz.evento = epec("999")
    corpo = corpo_em_contingencia("nfe", "4", serie=SERIE)
    assert (await emitir(cena.cliente, cena.tenant, "nfe", corpo)).status_code == 201
    async with obter_sessionmaker()() as sessao:
        chave = await sessao.scalar(select(DocumentoContingencia.chave))
        if caminho == "v1-transmitir":
            # A nota com o EPEC registrado e recusada na transmissão.
            await sessao.execute(
                update(DocumentoContingencia).values(tp_emis="5", status="rejeitada")
            )
            await sessao.commit()
    inutilizacao = await cena.segurar("inutilizacao", cena.inutilizar("v1", fim=1))
    antes = len(cena.sefaz.chamadas)
    if caminho == "regularizar":
        feita = await rota(cena.cliente, cena.tenant, "nfe", corpo["referencia"], "/regularizar")
    else:
        feita = await cena.cliente.post(
            f"/v1/contingencia/{chave}/{caminho[3:]}", headers=cena.tenant["cabecalho"]
        )
    _em_uso(feita)
    assert len(cena.sefaz.chamadas) == antes
    cena.liberar.set()
    assert (await inutilizacao).status_code == 200


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_sem_resposta_a_faixa_continua_ocupada_ate_a_repeticao_provar(cena, versao) -> None:
    cena.inutilizacao = cai
    ref = {"referencia": uuid.uuid4().hex}
    perdida = await cena.inutilizar(versao, **ref)
    assert perdida.status_code == 504 and perdida.json()["pode_ter_sido_processada"] is True
    assert (await cena.emitir("v2-nfe-1")).status_code == 201
    assert await cena.numeros() == [3] and await cena.reservas() == [("1", "2", None)]
    vista = await cena.serie()
    [presa] = vista["em_inutilizacao"]
    assert (presa["inicio"], presa["fim"], presa["estado"]) == (1, 2, "sem_resposta")
    assert "repita o mesmo pedido" in presa["proxima_acao"]
    assert (vista["inutilizadas"], vista["lacunas"]) == ([], [])

    # Recusa que não chega a olhar a faixa: não diz nada do envio que se perdeu.
    cena.inutilizacao = inutiliza("108")
    incerta = await cena.inutilizar(versao, **ref)
    assert incerta.status_code == 504 and incerta.json()["pode_ter_sido_processada"] is True
    assert await cena.reservas() == [("1", "2", None)]

    # 563: a SEFAZ já tinha este pedido, e a resposta traz o protocolo dele (MOC 7.0 §5.3.5).
    cena.inutilizacao = inutiliza("563")
    provada = await cena.inutilizar(versao, **ref)
    assert provada.status_code in (200, 201), provada.text
    assert await cena.reservas() == [("1", "2", "563")]
    vista = await cena.serie()
    assert vista["inutilizadas"] == [{"inicio": 1, "fim": 2}] and vista["em_inutilizacao"] == []
    if versao == "v2":
        assert provada.json()["estado"] == "homologada"


async def test_a_serie_separa_a_faixa_na_rede_da_que_ficou_sem_resposta(cena, monkeypatch) -> None:
    inutilizacao = await cena.segurar("inutilizacao", cena.inutilizar("v2"))
    [na_rede] = (await cena.serie())["em_inutilizacao"]
    assert na_rede["estado"] == "na_rede" and na_rede["proxima_acao"].startswith("aguarde")
    # O processo caiu no meio: no fim da reserva, ninguém mais espera a resposta, e o pedido pode ser repetido.
    async with obter_sessionmaker()() as sessao:
        vencida = await sessao.scalar(select(NfeInutilizacao.reservada_ate))
    monkeypatch.setattr(retorno_de_evento, "agora", lambda: vencida)
    assert (await cena.serie())["em_inutilizacao"][0]["estado"] == "sem_resposta"
    cena.liberar.set()
    assert (await inutilizacao).status_code == 201
    assert (await cena.serie())["em_inutilizacao"] == []


async def test_a_referencia_incerta_da_versao_anterior_ocupa_a_faixa_na_repeticao(cena) -> None:
    """A versão anterior deixava a referência incerta sem a linha da faixa: a recusa da repetição também não a libera."""
    cena.inutilizacao = cai
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", **ref)).status_code == 504
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(delete(NfeInutilizacao))
        await sessao.commit()
    cena.inutilizacao = inutiliza("108")
    assert (await cena.inutilizar("v2", **ref)).status_code == 504
    assert await cena.reservas() == [("1", "2", None)]


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_recusa_provada_devolve_os_numeros(cena, versao) -> None:
    """O 241 vem depois da conferência do pedido igual (MOC 7.0 §5.3.3): prova que o envio perdido não ficou."""
    ref = {"referencia": uuid.uuid4().hex}
    cena.inutilizacao = cai
    assert (await cena.inutilizar(versao, **ref)).status_code == 504
    cena.inutilizacao = inutiliza("241")
    recusada = await cena.inutilizar(versao, **ref)
    assert recusada.status_code == (201 if versao == "v2" else 422), recusada.text
    assert await cena.reservas() == []
    # No primeiro envio, qualquer recusa basta: nada ficou na rede.
    cena.inutilizacao = inutiliza("108")
    await cena.inutilizar(versao)
    assert await cena.reservas() == []
    assert (await cena.emitir("v1-nfe-1")).status_code == 201
    assert await cena.numeros() == [1]


@pytest.mark.parametrize("versao", ["v1", "v2"])
@pytest.mark.parametrize("motivo", ["circuito", "certificado"])
async def test_o_que_nao_saiu_devolve_a_faixa(cena, versao, motivo, monkeypatch) -> None:
    """Circuito aberto ou A1 que não abre a conexão: nada foi enviado. A faixa que já tinha saído antes segue ocupada."""

    async def aberto(*_args, **_extra):
        raise CircuitoAberto(30.0)

    def sem_certificado(_corpo: bytes) -> bytes:
        raise ErroCertificado("o A1 não abriu")

    modulo = "app.api.v1.nfe_inutilizacao" if versao == "v1" else "app.api.v2.operacoes"
    ref = {"referencia": uuid.uuid4().hex}

    async def tentar() -> dict:
        with monkeypatch.context() as troca:
            if motivo == "circuito":
                troca.setattr(f"{modulo}.executar", aberto)
            else:
                cena.inutilizacao = sem_certificado
            recusada = await cena.inutilizar(versao, **ref)
        assert recusada.status_code >= 400, recusada.text
        return recusada.json()

    dados = await tentar()
    if motivo == "circuito":
        assert dados["pode_ter_sido_processada"] is False
        assert "nada foi enviado" in dados["detail"]
    assert await cena.reservas() == []

    cena.inutilizacao = cai
    assert (await cena.inutilizar(versao, **ref)).status_code == 504
    dados = await tentar()
    if motivo == "circuito":
        assert dados["pode_ter_sido_processada"] is True
        assert "nada foi enviado" not in dados["detail"]
        assert "o envio anterior desta faixa ficou sem resposta" in dados["detail"]
    assert await cena.reservas() == [("1", "2", None)]
    # A referência que não saiu foi esquecida, e a que saiu continua valendo para a repetição, com a mesma faixa.
    if versao == "v2":
        outra_faixa = await cena.inutilizar("v2", fim=3, **ref)
        assert outra_faixa.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    cena.inutilizacao = inutiliza("563")
    assert (await cena.inutilizar(versao, **ref)).status_code in (200, 201)
    assert await cena.reservas() == [("1", "2", "563")]


async def test_a_referencia_que_nao_saiu_pode_mudar_de_faixa(cena) -> None:
    def sem_certificado(_corpo: bytes) -> bytes:
        raise ErroCertificado("o A1 não abriu")

    cena.inutilizacao = sem_certificado
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", **ref)).status_code >= 400
    cena.inutilizacao = inutiliza()
    assert (await cena.inutilizar("v2", fim=3, **ref)).status_code == 201


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_faixa_ja_gravada_nao_volta_a_rede(cena, versao) -> None:
    assert (await cena.inutilizar("v1")).status_code == 200
    repetida = await cena.inutilizar(versao)
    assert repetida.status_code == (422 if versao == "v1" else 201), repetida.text
    assert cena.inutilizacoes == 1


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_resposta_atrasada_encontra_a_faixa_ja_provada(cena, versao, monkeypatch) -> None:
    """O envio durou mais que a reserva, e a repetição, por outra versão da API, provou a faixa antes dele."""
    cena.inutilizacao = inutiliza("108")
    atrasada = await cena.segurar("inutilizacao", cena.inutilizar(versao))
    vencida = retorno_de_evento.agora() + 2 * retorno_de_evento.RESERVA_DO_EVENTO
    monkeypatch.setattr(retorno_de_evento, "agora", lambda: vencida)
    respostas = {True: inutiliza("563"), False: inutiliza("108")}
    cena.inutilizacao = lambda corpo: respostas[not cena.liberar.is_set()](corpo)
    assert (await cena.inutilizar("v2")).json()["estado"] == "homologada"
    cena.liberar.set()
    feita = await atrasada
    if versao == "v1":
        assert feita.status_code == 422 and "já inutilizada" in feita.json()["detail"]
    else:
        assert (feita.status_code, feita.json()["estado"]) == (201, "homologada")
    assert await cena.reservas() == [("1", "2", "563")]


async def test_a_nota_de_pessoa_fisica_e_a_de_outro_modelo_nao_passam_pela_conferencia(
    cena,
) -> None:
    """Nenhuma das duas tem inutilização: nem trava nem contador novo."""
    chaves = {"55": "000" + "1" * 11 + "55" + "920", "57": "11222333000181" + "57" + "007"}
    async with obter_sessionmaker()() as sessao:
        for modelo, meio in chaves.items():
            linha = DocumentoContingencia(
                tenant_id=uuid.UUID(cena.tenant["tenant"]["id"]),
                modelo=modelo,
                ambiente="2",
                chave=f"522612{meio}{1:09d}1000000000",
            )
            await contingencia.travar_contador(
                sessao, tenant_id=linha.tenant_id, chave=linha.chave, ambiente=linha.ambiente
            )
            await contingencia.exigir_fora_de_inutilizacao(sessao, linha, simulada=False)
        assert (await sessao.scalars(select(NumeracaoIdentidade))).all() == []


async def test_o_numero_escolhido_da_serie_de_cpf_espera_a_troca_do_produtor(
    cena, monkeypatch
) -> None:
    """O número escolhido não passa pela reserva do contador, que toma a trava da série: `preparar` a toma."""
    tenant_id = uuid.UUID(cena.tenant["tenant"]["id"])

    async def escolher() -> int | None:
        async with obter_sessionmaker()() as sessao:
            numero = await numeracao_v2.preparar(
                sessao,
                tenant_id=tenant_id,
                emitente="000" + "1" * 11,
                tipo_documento="nfe",
                modelo="55",
                serie=920,
                tp_amb="2",
                numero=5,
                explicito=True,
            )
            await sessao.commit()
            return numero

    trava = controlar_trava(monkeypatch)
    async with obter_sessionmaker()() as troca:
        await numeracao.travar_serie_de_cpf(troca, tenant_id, 920)
        tarefa = asyncio.create_task(escolher())
        await trava.ate_ficar_ocupada(tarefa)
        await troca.commit()
    assert await tarefa == 5


@pytest.mark.parametrize("forma", ["v1-nfe-1", "v1-nfe-4", "v1-nfce-1"])
async def test_a_mesma_emissao_repetida_nao_reenvia_o_numero_em_inutilizacao(cena, forma) -> None:
    """A `/v1` recusada, repetida com a mesma `Idempotency-Key` com a inutilização do número na rede: devolve o que está
    gravado, e nada sai."""
    cena.sefaz.envio, cena.sefaz.evento = recusa("778"), epec("999")
    primeira = await cena.emitir(forma, chave="mesma-chave-0001")
    assert primeira.status_code == 201, primeira.text
    inutilizacao = await cena.segurar(
        "inutilizacao", cena.inutilizar("v1", forma.split("-")[1], fim=1)
    )
    antes = len(cena.sefaz.chamadas)
    repetida = await cena.emitir(forma, chave="mesma-chave-0001")
    assert repetida.json()["ja_existia"] is True, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]
    assert len(cena.sefaz.chamadas) == antes and await cena.numeros() == [1]
    cena.liberar.set()
    assert (await inutilizacao).status_code == 200


@pytest.mark.parametrize("forma", ["v1-nfe-1", "v1-nfce-1"])
async def test_a_emissao_que_nao_saiu_repetida_pula_a_faixa_em_envio(
    cena, monkeypatch, forma
) -> None:
    """Circuito aberto na primeira: nada numerado. Repetida com a mesma chave, a nota pula a faixa que está na rede."""
    from app.api.v1 import nfce, nfe_emissao

    async def aberto(*_args, **_kwargs):
        raise CircuitoAberto(30.0)

    with monkeypatch.context() as fora:
        fora.setattr(nfe_emissao, "executar", aberto)
        fora.setattr(nfce, "executar", aberto)
        barrada = await cena.emitir(forma, chave="mesma-chave-0002")
    assert barrada.status_code == 504 and await cena.numeros() == [], barrada.text
    inutilizacao = await cena.segurar("inutilizacao", cena.inutilizar("v1", forma.split("-")[1]))
    repetida = await cena.emitir(forma, chave="mesma-chave-0002")
    assert repetida.status_code == 201, repetida.text
    assert await cena.numeros() == [3]
    cena.liberar.set()
    assert (await inutilizacao).status_code == 200
