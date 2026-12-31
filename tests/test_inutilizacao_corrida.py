"""A mesma faixa inutilizada por mais de um pedido: uma transmissão por vez, e a resposta atrasada não apaga a prova.

O serviço direto, com conexões reais do PostgreSQL, certificado de teste e o autorizador dublê.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core import retorno_de_evento
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.invoice import NfeInutilizacao
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import inutilizacao_servico as servico
from app.nfe.inutilizacao import montar_inutilizacao
from app.nfe.transporte import ErroTransporte
from sqlalchemy import select

from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx
from tests.test_nfce_inutilizacao_integracao import ret_inut
from tests.trava_controlada import ate


class Queda(BaseException):
    """O processo caiu com o pedido na rede: nada do serviço roda depois."""


class Autorizador:
    """Uma resposta por chamada (`bytes` ou exceção), cada uma solta pelo seu evento."""

    def __init__(self, *respostas: bytes | BaseException) -> None:
        self.respostas = list(respostas)
        self.chegou = [asyncio.Event() for _ in respostas]
        self.soltar = [asyncio.Event() for _ in respostas]
        self.chamadas = 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        vez, self.chamadas = self.chamadas, self.chamadas + 1
        self.chegou[vez].set()
        await self.soltar[vez].wait()
        resposta = self.respostas[vez]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    def livre(self) -> Autorizador:
        for evento in self.soltar:
            evento.set()
        return self


@pytest.fixture
async def tenant_id(sessao_db) -> uuid.UUID:
    tenant = Tenant(
        slug=f"inut-{uuid.uuid4().hex[:8]}",
        nome="Inut LTDA",
        api_key_prefix="inut",
        api_key_hash="8" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant.id


@pytest.fixture
def relogio(monkeypatch):
    class Relogio:
        instante = datetime.now(UTC)

        def __call__(self) -> datetime:
            return self.instante

        def vencer(self) -> None:
            """Passa do prazo da reserva."""
            self.instante += retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)

    unico = Relogio()
    monkeypatch.setattr(retorno_de_evento, "agora", unico)
    return unico


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


@pytest.fixture
def inutilizar(tenant_id, certificado, relogio):
    async def pedir(autorizador: Autorizador, **extra: str) -> str | None:
        """O pedido inteiro, em conexão própria: o `cStat` gravado, o nome da recusa ou o código do 409."""
        pedido = montar_inutilizacao(
            **{
                "cuf": "52",
                "ano": "26",
                "cnpj": CNPJ,
                "modelo": "55",
                "serie": "1",
                "numero_inicial": "10",
                "numero_final": "12",
                "justificativa": "Falha de numeracao na faixa reservada para testes",
                "tp_amb": "2",
                **extra,
            }
        )
        async with obter_sessionmaker()() as sessao:
            try:
                reserva = await servico.reservar_faixa(
                    sessao, tenant_id=tenant_id, pedido=pedido, certificado=certificado
                )
                await sessao.commit()
                feito = await servico.transmitir(
                    sessao,
                    tenant_id=tenant_id,
                    reserva=reserva,
                    url="https://exemplo.invalido/ws",
                    transporte=autorizador,
                )
            except ErroDeCliente as exc:
                return exc.codigo.value
            except Exception as exc:
                return type(exc).__name__
        return feito.cstat

    return pedir


def resposta(cstat: str = "102", **extra: str) -> bytes:
    return ret_inut(modelo="55", cstat=cstat, **extra)


async def linhas() -> list[tuple[str | None, str | None, bool]]:
    """(cStat, protocolo, em envio) de cada faixa gravada."""
    async with obter_sessionmaker()() as sessao:
        achadas = await sessao.scalars(select(NfeInutilizacao).order_by(NfeInutilizacao.created_at))
        return [(i.cstat, i.protocolo, i.reservada_ate is not None) for i in achadas]


async def test_duas_inutilizacoes_simultaneas_fazem_uma_transmissao(inutilizar) -> None:
    autorizador = Autorizador(resposta())
    primeira = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[0], primeira)
    assert await inutilizar(autorizador) == CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO.value
    autorizador.livre()
    assert await primeira == "102"
    assert await inutilizar(autorizador) == "FaixaJaInutilizada"
    assert autorizador.chamadas == 1
    assert await linhas() == [("102", "152260000000654", False)]


async def test_a_queda_no_meio_segura_a_faixa_ate_a_repeticao(inutilizar, relogio) -> None:
    with pytest.raises(Queda):
        await inutilizar(Autorizador(Queda()).livre())
    assert await linhas() == [(None, None, True)]
    # Dentro do prazo, o envio pode estar vivo em outro processo.
    assert await inutilizar(Autorizador()) == CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO.value
    relogio.vencer()
    assert await inutilizar(Autorizador(resposta("563")).livre()) == "563"
    assert await linhas() == [("563", "152260000000654", False)]


@pytest.mark.parametrize("prova", ["102", "563"])
async def test_a_resposta_atrasada_nao_apaga_a_prova(inutilizar, relogio, prova) -> None:
    """A primeira demorou mais que a reserva, e a repetição já provou a faixa."""
    autorizador = Autorizador(resposta("241"), resposta(prova, protocolo="152260000000001"))
    autorizador.soltar[1].set()
    atrasada = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[0], atrasada)
    relogio.vencer()
    assert await inutilizar(autorizador) == prova
    autorizador.livre()
    assert await atrasada == "FaixaJaInutilizada"
    assert await linhas() == [(prova, "152260000000001", False)]


@pytest.mark.parametrize(
    ("primeira", "segunda", "fica"), [("102", "563", "102"), ("563", "102", "102")]
)
async def test_o_102_vale_mais_que_o_ja_inutilizada(
    inutilizar, relogio, primeira, segunda, fica
) -> None:
    autorizador = Autorizador(resposta(primeira), resposta(segunda))
    autorizador.soltar[1].set()
    atrasada = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[0], atrasada)
    relogio.vencer()
    assert await inutilizar(autorizador) == segunda
    autorizador.livre()
    assert await atrasada == fica
    assert [cstat for cstat, *_ in await linhas()] == [fica]


@pytest.mark.parametrize(
    "tardia", [resposta("241"), ErroTransporte("caiu"), ErroCertificado("o A1 não abriu")]
)
async def test_a_recusa_atrasada_nao_solta_a_faixa_de_quem_a_retomou(
    inutilizar, relogio, tardia
) -> None:
    autorizador = Autorizador(tardia, resposta())
    atrasada = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[0], atrasada)
    relogio.vencer()
    repeticao = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[1], repeticao)
    autorizador.soltar[0].set()
    esperado = (
        type(tardia).__name__ if isinstance(tardia, Exception) else "EnvioAnteriorSemDesfecho"
    )
    assert await atrasada == esperado
    assert await linhas() == [(None, None, True)]
    autorizador.livre()
    assert await repeticao == "102"


@pytest.mark.parametrize("tardia", ["102", "241", "caiu"])
async def test_a_resposta_atrasada_depois_da_faixa_devolvida(inutilizar, relogio, tardia) -> None:
    """A repetição foi recusada com prova (241) e devolveu a faixa; o 102 que chega depois a grava."""
    primeira = ErroTransporte("caiu") if tardia == "caiu" else resposta(tardia)
    autorizador = Autorizador(primeira, resposta("241"))
    autorizador.soltar[1].set()
    atrasada = asyncio.create_task(inutilizar(autorizador))
    await ate(autorizador.chegou[0], atrasada)
    relogio.vencer()
    assert await inutilizar(autorizador) == "InutilizacaoRecusada"
    assert await linhas() == []
    autorizador.livre()
    esperado = {"102": "102", "241": "InutilizacaoRecusada", "caiu": "ErroTransporte"}[tardia]
    assert await atrasada == esperado
    assert [cstat for cstat, *_ in await linhas()] == (["102"] if tardia == "102" else [])
    if tardia == "102":
        assert await inutilizar(autorizador) == "FaixaJaInutilizada"


async def test_o_certificado_que_nao_abre_devolve_a_faixa(inutilizar) -> None:
    """Nada saiu: a faixa volta. A que já tinha um envio sem resposta continua ocupada."""
    assert await inutilizar(Autorizador(ErroCertificado("A1")).livre()) == "ErroCertificado"
    assert await linhas() == []
    assert await inutilizar(Autorizador(ErroTransporte("caiu")).livre()) == "ErroTransporte"
    assert await inutilizar(Autorizador(ErroCertificado("A1")).livre()) == "ErroCertificado"
    assert await linhas() == [(None, None, False)]


async def test_a_mesma_faixa_em_cada_ambiente(inutilizar) -> None:
    """Homologação e produção são bases separadas (MOC 7.0): a de uma não responde pela outra."""
    producao = resposta().replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")
    assert await inutilizar(Autorizador(resposta()).livre()) == "102"
    assert await inutilizar(Autorizador(producao).livre(), tp_amb="1") == "102"
    assert await inutilizar(Autorizador(), tp_amb="1") == "FaixaJaInutilizada"
    assert len(await linhas()) == 2


async def test_o_pedido_fora_do_leiaute_nao_reserva(inutilizar, monkeypatch) -> None:
    def recusar(_xml: bytes) -> None:
        raise servico.ErroValidacaoNFe("fora do XSD")

    monkeypatch.setattr(servico, "validar_inut_nfe", recusar)
    assert await inutilizar(Autorizador()) == CodigoErro.PEDIDO_INVALIDO.value
    assert await linhas() == []
