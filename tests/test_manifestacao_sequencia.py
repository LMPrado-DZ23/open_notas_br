"""Sequência das manifestações da mesma nota, no serviço: `nSeqEvento` por tipo, histórico e requisições simultâneas.

O defeito de origem (D43, em outro serviço): a sequência era calculada e gravada, mas o XML saía sempre com
`nSeqEvento=1`. A vigência, a dúvida e a repetição pela rota estão em `tests/test_onb_manifestacao_pela_rota.py`.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.nfe import manifestacao_servico
from app.nfe.manifestacao import TIPO_CONFIRMACAO, TIPO_DESCONHECIMENTO
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import select

from tests.recebidos_comum import CNPJ_INTERESSADO, NS, ret_env_evento
from tests.test_nfe_manifestacao import CHAVE
from tests.test_nfe_pedido import _certificado
from tests.trava_controlada import ate


@pytest.fixture
async def tenant_manifesto(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"manif-{uuid.uuid4().hex[:8]}",
        nome="Manifesto LTDA",
        api_key_prefix="mani",
        api_key_hash="7" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


class _Autorizador:
    """Registra tudo o que chega; com `liberar`, segura a resposta até o teste mandar."""

    def __init__(self, liberar: asyncio.Event | None = None) -> None:
        self.enviados: list[tuple[str, str]] = []
        self.na_rede = asyncio.Event()
        self.liberar = liberar

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raiz = etree.fromstring(corpo)
        tipo, sequencia = (
            raiz.findtext(f".//{{{NS}}}{tag}") or "" for tag in ("tpEvento", "nSeqEvento")
        )
        self.enviados.append((tipo, sequencia))
        self.na_rede.set()
        if self.liberar is not None and len(self.enviados) == 1:
            await self.liberar.wait()
        return ret_env_evento(CHAVE, tipo=tipo, sequencia=int(sequencia))


async def _manifestar(sessao, tenant: Tenant, tipo: str, autorizador):
    return await manifestacao_servico.manifestar(
        sessao,
        tenant_id=tenant.id,
        chave=CHAVE,
        tipo=tipo,
        cnpj=CNPJ_INTERESSADO,
        url="https://exemplo.invalido/ws",
        ambiente="2",
        certificado=_certificado(),
        transporte=autorizador,
        ator="teste",
    )


async def test_segunda_manifestacao_do_mesmo_tipo_usa_sequencia_dois(
    tenant_manifesto, sessao_db
) -> None:
    autorizador = _Autorizador()
    for tipo in (TIPO_CONFIRMACAO, TIPO_DESCONHECIMENTO, TIPO_CONFIRMACAO):
        await _manifestar(sessao_db, tenant_manifesto, tipo, autorizador)
    assert autorizador.enviados == [
        (TIPO_CONFIRMACAO, "1"),
        (TIPO_DESCONHECIMENTO, "1"),
        (TIPO_CONFIRMACAO, "2"),
    ]


async def test_historico_segue_a_ordem_do_registro_e_nao_a_do_comeco_da_transacao(
    tenant_manifesto,
) -> None:
    """Quem abriu a transação antes e registrou depois é o mais novo: é por essa ordem que se sabe qual manifestação vale."""
    from app.db.session import obter_sessionmaker

    autorizador = _Autorizador()
    async with obter_sessionmaker()() as aberta_antes, obter_sessionmaker()() as outra:
        await aberta_antes.execute(select(1))
        await _manifestar(outra, tenant_manifesto, TIPO_CONFIRMACAO, autorizador)
        await _manifestar(aberta_antes, tenant_manifesto, TIPO_DESCONHECIMENTO, autorizador)
        historico = await manifestacao_servico.manifestacoes_da_chave(
            outra, tenant_manifesto.id, CHAVE
        )
    assert [item.tipo_evento for item in historico] == [TIPO_DESCONHECIMENTO, TIPO_CONFIRMACAO]


async def test_intencao_de_transacao_antiga_ainda_e_a_mais_recente(tenant_manifesto) -> None:
    """A tentativa sem resposta também conta pela hora em que saiu: ela põe em dúvida a registrada antes dela."""
    from app.db.models.invoice import NfeManifestacao
    from app.db.session import obter_sessionmaker

    class SemResposta:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

    async with obter_sessionmaker()() as aberta_antes, obter_sessionmaker()() as outra:
        await aberta_antes.execute(select(1))
        await _manifestar(outra, tenant_manifesto, TIPO_CONFIRMACAO, _Autorizador())
        with pytest.raises(ErroTransporte):
            await _manifestar(aberta_antes, tenant_manifesto, TIPO_DESCONHECIMENTO, SemResposta())
        gravadas = list(await outra.scalars(select(NfeManifestacao)))
    assert manifestacao_servico.em_duvida(gravadas) is True


async def test_duas_manifestacoes_simultaneas_nao_colidem(tenant_manifesto) -> None:
    from app.db.session import obter_sessionmaker

    liberar = asyncio.Event()
    autorizador = _Autorizador(liberar)
    fabrica = obter_sessionmaker()
    async with fabrica() as a, fabrica() as b:
        primeira = asyncio.create_task(
            _manifestar(a, tenant_manifesto, TIPO_CONFIRMACAO, autorizador)
        )
        await ate(autorizador.na_rede, primeira)
        with pytest.raises(ErroDeCliente) as recusa:
            await _manifestar(b, tenant_manifesto, TIPO_DESCONHECIMENTO, autorizador)
        assert recusa.value.codigo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO
        await b.rollback()
        liberar.set()
        assert (await primeira).sequencia == 1
        assert (
            await _manifestar(b, tenant_manifesto, TIPO_DESCONHECIMENTO, autorizador)
        ).cstat == "135"
    assert autorizador.enviados == [(TIPO_CONFIRMACAO, "1"), (TIPO_DESCONHECIMENTO, "1")]


async def test_intencao_retomada_por_outra_requisicao_nao_e_apagada(
    tenant_manifesto, sessao_db
) -> None:
    """Quem não chegou a enviar só apaga a própria intenção: com outra reserva em curso, a linha fica."""
    from app.core.retorno_de_evento import agora
    from app.db.models.invoice import NfeManifestacao

    linha = NfeManifestacao(
        tenant_id=tenant_manifesto.id,
        chave=CHAVE,
        tipo_evento=TIPO_CONFIRMACAO,
        sequencia=1,
        xml_evento="<x/>",
        reservado_ate=agora(),
    )
    sessao_db.add(linha)
    await sessao_db.commit()
    for reservado, resta in ((agora(), 1), (None, 0)):
        linha.reservado_ate = reservado
        await sessao_db.commit()
        await manifestacao_servico._desistir(
            sessao_db, tenant_manifesto.id, CHAVE, linha.id, anterior=None
        )
        assert len((await sessao_db.scalars(select(NfeManifestacao.id))).all()) == resta
