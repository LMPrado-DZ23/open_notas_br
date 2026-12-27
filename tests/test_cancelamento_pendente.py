"""ONB-030 e ONB-040: cancelamento sem resposta deixa o documento `cancelamento_pendente`, em todo modelo do v2.

Pela rota, com PostgreSQL real e o simulador de cada modelo no lugar do autorizador: o envio do evento cai sem resposta, o
documento fica pendente (não `autorizado`), e só a consulta o tira dali. Aqui o desfecho "não existe lá"; o "existe, com
prova" está nas suítes de cada modelo, com o autorizador que lista o evento.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v2.documentos import decidir_cancelamentos
from app.bpe.simulador import SefazSimuladaBPe
from app.certificates.cofre import ErroCertificado
from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.core import resiliencia
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.dce.simulador import SefazSimuladaDCe
from app.dfe_servicos.simulador import SefazSimulada as SefazSimuladaDfe
from app.nf3e.simulador import AutorizadorSimulado
from sqlalchemy import func, select, update

from tests import contrato_v2_transportes_comum as transportes
from tests import (
    test_bpe_v2,
    test_dce_v2,
    test_nf3e_contrato_v2,
    test_nfag_v2,
    test_nfcom_v2,
    test_nfgas_v2,
)
from tests.contrato_v2_comum import cabecalho, envelhecer_envios, pedido, pedido_nfce
from tests.test_contingencia_nfe import FAULT

JUSTIFICATIVA = {"justificativa": "Cancelado a pedido do tomador, sem circulacao"}
PEDIDOS = {
    "nfe": pedido,
    "nfce": pedido_nfce,
    **{m: (lambda m=m: transportes.pedido(m, ambiente="simulacao")) for m in transportes.MODELOS},
    "bpe": lambda: test_bpe_v2.pedido(ambiente="simulacao"),
    "dce": lambda: test_dce_v2.pedido(ambiente="simulacao"),
    "nfcom": lambda: test_nfcom_v2.pedido(ambiente="simulacao"),
    "nfag": lambda: test_nfag_v2.pedido(ambiente="simulacao"),
    "nfgas": lambda: test_nfgas_v2.pedido(ambiente="simulacao"),
    "nf3e": lambda: test_nf3e_contrato_v2._corpo("simulacao"),
}
PROTOCOLO = re.compile(rb"<prot(NFe|CTe|MDFe)[ >].*</prot\1>", re.S)
FIM_DA_CONSULTA = re.compile(rb"</retConsSit(NFe|CTe|MDFe)>")
#: Os mesmos, para todo modelo (`Rede.fault_depois_de_registrar`).
_MODELOS_DA_PROVA = rb"(NFe|CTe|MDFe|BPe|DCe|NFCom|NFAg|NFGas|NF3e)"
PROTOCOLO_TODOS = re.compile(rb"<prot" + _MODELOS_DA_PROVA + rb"[ >].*</prot\1>", re.S)
FIM_DA_CONSULTA_TODOS = re.compile(rb"</retConsSit" + _MODELOS_DA_PROVA + rb">")
SIMULADORES = (
    SefazSimulada,
    SefazSimuladaBPe,
    SefazSimuladaDCe,
    SefazSimuladaDfe,
    AutorizadorSimulado,
    AutorizadorDeTransporteSimulado,
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


class Rede:
    def __init__(self) -> None:
        self.cai = False
        #: Ligado, o envio para aqui até `solta`: é o instante em que o pedido está na rede.
        self.espera: asyncio.Event | None = None
        self.parado = asyncio.Event()
        self.protocolo = b""
        #: Desligada, a consulta volta ao 217 do simulador.
        self.memoria = True
        #: Corre com o pedido na rede, antes da resposta.
        self.durante: Callable[[], Awaitable[None]] | None = None
        self.fault = False
        #: O autorizador registra (autoriza) e responde SOAP Fault; a consulta, depois, mostra o que ele registrou.
        self.fault_depois_de_registrar = False
        self.protocolo_todos = False

    def com_memoria(self, resposta: bytes) -> bytes:
        """O simulador não guarda estado e a consulta dele é sempre 217; aqui ela devolve o protocolo da autorização."""
        protocolo, fim = (
            (PROTOCOLO_TODOS, FIM_DA_CONSULTA_TODOS)
            if self.fault_depois_de_registrar or self.protocolo_todos
            else (PROTOCOLO, FIM_DA_CONSULTA)
        )
        if achado := protocolo.search(resposta):
            self.protocolo = achado.group(0)
        return fim.sub(
            lambda fim: self.protocolo + fim.group(0),
            resposta.replace(b"<cStat>217<", b"<cStat>100<"),
        )


@pytest.fixture
def rede(monkeypatch) -> Rede:
    estado = Rede()
    for classe in SIMULADORES:
        original = classe.enviar

        async def enviar(self, *, _original=original, **pedido: Any) -> bytes:
            if estado.espera is not None:
                estado.parado.set()
                await estado.espera.wait()
            if estado.durante is not None:
                await estado.durante()
            if estado.fault:
                return FAULT
            if estado.cai:
                raise TimeoutError("sem resposta")
            resposta: bytes = await _original(self, **pedido)
            if estado.fault_depois_de_registrar:
                estado.com_memoria(resposta)
                estado.fault_depois_de_registrar, estado.protocolo_todos = False, True
                return FAULT
            return estado.com_memoria(resposta) if estado.memoria else resposta

        monkeypatch.setattr(classe, "enviar", enviar)
    return estado


class _Documento:
    def __init__(self, cliente, tenant, modelo: str) -> None:
        self.cliente, self.cab, self.modelo = cliente, tenant["cabecalho"], modelo
        self.referencia = ""

    @property
    def rota(self) -> str:
        return f"/v2/{self.modelo}/documentos/{self.referencia}"

    async def emitir(self) -> None:
        corpo = PEDIDOS[self.modelo]()
        resposta = await self.cliente.post(
            f"/v2/{self.modelo}/documentos", json=corpo, headers=cabecalho(self.cab, corpo)
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["estado"] == "autorizado"
        self.referencia = corpo["referencia"]

    async def pedir(self, tipo: str = "cancelamento", dados=None, idempotencia="cancela-0001"):
        return await self.cliente.post(
            f"{self.rota}/eventos",
            json={"tipo": tipo, "idempotencia": idempotencia, "dados": dados or JUSTIFICATIVA},
            headers=self.cab,
        )

    async def estado(self) -> str:
        return (await self.cliente.get(self.rota, headers=self.cab)).json()["estado"]

    async def reconsultar(self) -> str:
        resposta = await self.cliente.post(f"{self.rota}/reconsultar", headers=self.cab)
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["estado"]

    async def pendentes(self) -> list[str]:
        resposta = await self.cliente.get("/v2/pendentes", headers=self.cab)
        return [i["estado"] for i in resposta.json()["itens"] if i["origem"] == "documento_v2"]


async def _envelhecer(sessao_db) -> None:
    await sessao_db.execute(
        update(EventoV2).values(created_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await envelhecer_envios(sessao_db)
    await sessao_db.commit()


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_030_040_cancelamento_sem_resposta_deixa_pendente_ate_a_consulta(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    caiu = await documento.pedir()
    assert caiu.status_code == 504 and caiu.json()["pode_ter_sido_processada"] is True, caiu.text
    rede.cai = False

    assert await documento.estado() == "cancelamento_pendente"
    assert await documento.pendentes() == ["cancelamento_pendente"]
    xml = await cliente.get(f"{documento.rota}/xml", headers=documento.cab)
    assert xml.status_code == 200, "a autorização continua provada"

    # A transmissão pode ainda estar a caminho: não constar agora não prova nada.
    assert await documento.reconsultar() == "cancelamento_pendente"
    await _envelhecer(sessao_db)
    assert await documento.reconsultar() == "autorizado"
    assert await documento.pendentes() == []
    eventos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert [e["estado"] for e in eventos] == ["nao_registrado"]

    # Provado que não está lá, o mesmo pedido pode ir de novo, e desta vez cancela.
    de_novo = await documento.pedir()
    assert de_novo.status_code == 201 and de_novo.json()["estado"] == "registrado", de_novo.text
    assert await documento.estado() == "cancelado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_030_consulta_que_nao_conhece_o_documento_nao_decide(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """217 sobre documento autorizado não diz que o cancelamento não existe, por mais que o tempo passe."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai, rede.memoria = False, False
    await _envelhecer(sessao_db)
    assert await documento.reconsultar() == "cancelamento_pendente"


@pytest.mark.parametrize("falha", ["queda", "fault"])
@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_reconsulta_do_documento_sem_resposta_diz_que_a_nota_pode_ter_sido_processada(
    modelo, falha, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Revisão fault4 (R2), pela rota do `/v2`: a emissão ficou sem resposta, e a reconsulta também (queda ou SOAP
    Fault). A nota pode estar no autorizador: `pode_ter_sido_processada` verdadeiro, retentável, e o documento segue
    `situacao_incerta`."""
    corpo = PEDIDOS[modelo]()
    rede.cai = True
    emitido = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitido.status_code == 504, emitido.text
    rota = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    rede.cai, rede.fault = falha == "queda", falha == "fault"
    resposta = await cliente.post(f"{rota}/reconsultar", headers=tenant_pronto["cabecalho"])
    esperado = (
        (504, "AUTORIZADOR_INACESSIVEL") if falha == "queda" else (502, "AUTORIZADOR_RECUSOU")
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == esperado, resposta.text
    assert (resposta.json()["pode_ter_sido_processada"], resposta.json()["retryable"]) == (
        True,
        True,
    )
    rede.cai = rede.fault = False
    estado = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert estado.json()["estado"] == "situacao_incerta"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_030_o_documento_ja_esta_pendente_com_o_pedido_na_rede(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """A queda do processo no meio do envio deixa o que está gravado neste instante."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.espera = asyncio.Event()
    envio = asyncio.create_task(documento.pedir())
    try:
        await asyncio.wait_for(rede.parado.wait(), timeout=20)
        assert await documento.estado() == "cancelamento_pendente"
    finally:
        rede.espera.set()
    assert (await envio).json()["estado"] == "registrado"
    assert await documento.estado() == "cancelado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_circuito_aberto_nao_deixa_pedido_nem_pendencia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Nada saiu: o documento segue autorizado, e a mesma `idempotencia` pode ir de novo."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def circuito_aberto() -> None:
        raise CircuitoAberto(30.0)

    rede.durante = circuito_aberto
    barrado = await documento.pedir()
    assert barrado.status_code == 504, barrado.text
    assert barrado.json()["pode_ter_sido_processada"] is False
    rede.durante = None
    assert await documento.estado() == "autorizado"
    assert (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json() == []
    assert (await documento.pedir()).json()["estado"] == "registrado"


async def _a1_nao_abre() -> None:
    raise ErroCertificado("o A1 não abriu a conexão mTLS")


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_a1_que_nao_abre_o_mtls_nao_deixa_pedido_nem_pendencia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """`ErroCertificado` no envio: nada saiu, como no circuito aberto."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.durante = _a1_nao_abre
    barrado = await documento.pedir()
    assert barrado.status_code == 422, barrado.text
    rede.durante = None
    assert await documento.estado() == "autorizado"
    assert (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json() == []
    assert (await documento.pedir()).json()["estado"] == "registrado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_a1_que_nao_abre_o_mtls_na_repeticao_guarda_o_pedido_que_ja_existia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    antes = _campos(await _nao_registrado(documento, rede, sessao_db))
    rede.durante = _a1_nao_abre
    barrado = await documento.pedir()
    assert barrado.status_code == 422, barrado.text
    depois = _campos(await _evento(sessao_db))
    assert depois[1] == "nao_registrado" and (depois[0], depois[3:]) == (antes[0], antes[3:])
    assert await documento.estado() == "autorizado"
    rede.durante = None
    assert (await documento.pedir()).json()["estado"] == "registrado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_a1_que_nao_abre_nao_prende_o_proximo_cancelamento_ao_mesmo_texto(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """A intenção que o serviço gravou antes do envio que o A1 barrou sai junto com o pedido: outro cancelamento, com
    outra justificativa, é registrado em todo modelo."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.durante = _a1_nao_abre
    assert (await documento.pedir()).status_code == 422
    rede.durante = None
    outra = {"justificativa": "Outro motivo de cancelamento, agora correto"}
    resposta = await documento.pedir(idempotencia="cancela-0002", dados=outra)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado"), resposta.text
    assert await documento.estado() == "cancelado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_a1_que_nao_abre_na_repeticao_do_incerto_mantem_o_pedido_incerto(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O pedido que caiu sem resposta pode ter sido registrado: a repetição que o A1 barra não o desfaz."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai = False
    rede.durante = _a1_nao_abre
    repetido = await documento.pedir()
    rede.durante = None
    assert repetido.status_code in (200, 422), repetido.text
    assert (await _evento(sessao_db)).estado == "situacao_incerta"
    assert await documento.estado() == "cancelamento_pendente"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_sem_certificado_ativo_o_cancelamento_nao_deixa_pendencia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Recusa local antes da rede (o serviço não acha o A1): nada saiu, em todo modelo. Na repetição de um pedido
    que a consulta provou não registrado, ele volta a `nao_registrado`."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    barrado = await documento.pedir()
    assert (barrado.status_code, barrado.json()["codigo"]) == (422, "CERTIFICADO_AUSENTE")
    assert await documento.estado() == "autorizado"
    assert (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json() == []


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_sem_certificado_ativo_a_repeticao_volta_a_nao_registrado(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    antes = _campos(await _nao_registrado(documento, rede, sessao_db))
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    barrado = await documento.pedir()
    assert (barrado.status_code, barrado.json()["codigo"]) == (422, "CERTIFICADO_AUSENTE")
    depois = _campos(await _evento(sessao_db))
    assert depois[1] == "nao_registrado" and (depois[0], depois[3:]) == (antes[0], antes[3:])
    assert await documento.estado() == "autorizado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_cancelamento_provado_inexistente_nao_prende_o_proximo_ao_mesmo_texto(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Depois de `nao_registrado`, outro cancelamento com outra justificativa sai e é registrado em todo modelo."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await _nao_registrado(documento, rede, sessao_db)
    outra = {"justificativa": "Outro motivo de cancelamento, agora correto"}
    resposta = await documento.pedir(idempotencia="cancela-0002", dados=outra)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado"), resposta.text
    assert await documento.estado() == "cancelado"


async def _nao_registrado(documento: _Documento, rede: Rede, sessao_db) -> EventoV2:
    """Um cancelamento que caiu e que a consulta provou não existir: o pedido fica, pronto para ir de novo."""
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai = False
    await _envelhecer(sessao_db)
    assert await documento.reconsultar() == "autorizado"
    return await _evento(sessao_db)


async def _evento(sessao_db) -> EventoV2:
    consulta = select(EventoV2).order_by(EventoV2.created_at).limit(1)
    return (await sessao_db.scalars(consulta.execution_options(populate_existing=True))).one()


def _campos(evento: EventoV2) -> tuple[Any, ...]:
    return (evento.id, evento.estado, evento.nfe_evento_id, evento.created_at, evento.rejeicao)


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_circuito_aberto_na_repeticao_guarda_o_pedido_que_ja_existia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    antes = _campos(await _nao_registrado(documento, rede, sessao_db))
    assert antes[1] == "nao_registrado"

    async def circuito_aberto() -> None:
        raise CircuitoAberto(30.0)

    rede.durante = circuito_aberto
    barrado = await documento.pedir()
    assert barrado.status_code == 504 and barrado.json()["pode_ter_sido_processada"] is False
    depois = _campos(await _evento(sessao_db))
    if antes[2] is not None and depois[2] is None:
        # A intenção antiga deu lugar à desta tentativa: não há mais linha a que ligar.
        assert await sessao_db.scalar(select(NfeEvento.id).where(NfeEvento.id == antes[2])) is None
        antes = (*antes[:2], None, *antes[3:])
    assert depois == antes
    assert await documento.estado() == "autorizado"
    rede.durante = None
    assert (await documento.pedir()).json()["estado"] == "registrado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_repetir_o_nao_registrado_depois_de_cancelado_por_outro_pedido_nao_transmite(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    antes = _campos(await _nao_registrado(documento, rede, sessao_db))
    assert (await documento.pedir(idempotencia="cancela-0002")).json()["estado"] == "registrado"

    async def proibido() -> None:
        raise AssertionError("o documento já está cancelado: nada pode sair")

    rede.durante = proibido
    repetido = await documento.pedir()
    assert repetido.status_code == 409, repetido.text
    assert repetido.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert _campos(await _evento(sessao_db)) == antes
    assert await documento.estado() == "cancelado"


async def test_onb_030_cancelado_sem_a_prova_do_evento_nao_registra_o_pedido(
    cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O estado do documento, sozinho, não é prova do evento: sem o `procEvento`, o pedido continua sem desfecho."""
    documento = _Documento(cliente, tenant_pronto, "nfcom")
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    registro = await sessao_db.scalar(select(DocumentoV2))
    fiscal = await sessao_db.get(FiscalDocument, registro.fiscal_document_id)
    tenant = await sessao_db.get(Tenant, registro.tenant_id)
    registro.estado = "cancelado"
    await decidir_cancelamentos(sessao_db, tenant, registro, fiscal, ausente=False)
    assert registro.estado == "cancelado"
    assert (await sessao_db.scalar(select(EventoV2.estado))) == "situacao_incerta"


@pytest.mark.parametrize("falha", ["queda", "fault"])
@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_reserva_tomada_por_outra_tentativa_no_meio_do_envio_nao_vira_500(
    modelo, falha, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Sem a reserva, o registro do evento desfaz a transação, e o rollback expira tudo o que a rota tinha lido."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def perder_a_reserva() -> None:
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=9))
            )
            await sessao.commit()

    rede.durante, rede.cai, rede.fault = perder_a_reserva, falha == "queda", falha == "fault"
    resposta = await documento.pedir()
    rede.durante, rede.cai, rede.fault = None, False, False
    # Queda e SOAP Fault: podem ter chegado (o Fault não prova o contrário), e só a consulta decide.
    http, codigo, estado = {
        "queda": (504, "AUTORIZADOR_TIMEOUT", "cancelamento_pendente"),
        "fault": (504, "AUTORIZADOR_TIMEOUT", "cancelamento_pendente"),
    }[falha]
    assert (resposta.status_code, resposta.json()["codigo"]) == (http, codigo), resposta.text
    assert await documento.estado() == estado


@pytest.mark.parametrize(
    ("modelo", "tipo", "dados"),
    [
        ("nfe", "carta_correcao", {"correcao": "Corrige a descricao do volume transportado"}),
        ("nf3e", "vinculacao_pagamento", None),
        ("mdfe", "encerramento", {"codigo_municipio": "5208707", "uf": "GO"}),
    ],
)
async def test_onb_030_com_o_cancelamento_pendente_nenhum_outro_evento_sai(
    modelo, tipo, dados, cliente, tenant_pronto, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    if tipo == "vinculacao_pagamento":
        dados = {
            "idTransacao": "T1",
            "tpMeioPgto": "17",
            "CNPJReceb": "11222333000181",
            "CNPJBasePSP": "11222333",
        }
    outro = await documento.pedir(tipo, dados, "outro-evento-0001")
    assert outro.status_code in (409, 422), outro.text
    if outro.status_code == 409:
        assert outro.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "cancelamento_pendente" in outro.json()["detail"]
    assert modelo != "nfe" or outro.status_code == 409


@pytest.mark.parametrize("modelo", ["nfe", "nfcom", "bpe", "dce", "nf3e"])
async def test_onb_030_060_cada_mudanca_do_documento_gera_um_aviso(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    configurado = await cliente.post(
        "/v1/me/webhook",
        json={"url": "https://erp.example.com/webhook"},
        headers=tenant_pronto["cabecalho"],
    )
    assert configurado.status_code in (200, 201), configurado.text
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    for _ in range(2):
        # A repetição que cai de novo não muda nada que o cliente já não saiba.
        await documento.pedir()
    avisos = [
        e.payload["estado"]
        for e in await sessao_db.scalars(
            select(WebhookDelivery)
            .where(WebhookDelivery.tipo_evento == "documento.estado_alterado")
            .order_by(WebhookDelivery.created_at)
        )
    ]
    assert avisos == ["autorizado", "cancelamento_pendente"]


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_dois_cancelamentos_com_textos_diferentes_ao_mesmo_tempo(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Um cancelamento está na rede e outro, com outro texto, chega: o segundo recebe 409 sem tocar na intenção do
    primeiro, e o primeiro termina registrado, com a prova guardada. O segundo não fica pedido."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.espera = asyncio.Event()
    primeiro = asyncio.create_task(documento.pedir(idempotencia="cancela-0001"))
    await asyncio.wait_for(rede.parado.wait(), timeout=20)
    outra = {"justificativa": "Outro motivo de cancelamento, agora correto"}
    segundo = await documento.pedir(idempotencia="cancela-0002", dados=outra)
    rede.espera.set()
    registrado = await primeiro
    assert segundo.status_code == 409, segundo.text
    assert (registrado.status_code, registrado.json()["estado"]) == (201, "registrado"), (
        registrado.text
    )
    assert registrado.json()["prova_evento"]["nProt"]
    assert await documento.estado() == "cancelado"
    pedidos = {
        evento.idempotencia: evento.estado
        for evento in await sessao_db.scalars(
            select(EventoV2).execution_options(populate_existing=True)
        )
    }
    assert pedidos.get("cancela-0002") in (None, "nao_registrado"), pedidos


async def _circuito_aberto() -> None:
    raise CircuitoAberto(30.0)


async def _sem_certificado_no_transporte() -> None:
    raise ErroDeCliente(
        CodigoErro.CERTIFICADO_AUSENTE, detalhe="nenhum A1 ativo ao abrir o transporte"
    )


@pytest.mark.parametrize("como", ["circuito", "a1", "recusa_local"])
@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_o_que_certamente_nao_saiu_nao_prende_o_proximo_cancelamento(
    modelo, como, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Circuito aberto, A1 que não abre e recusa do serviço ao abrir o transporte: o evento certamente não está no
    autorizador. A intenção que a tentativa gravou sai com ela, e outro cancelamento, com outro texto, é registrado."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.durante = {
        "circuito": _circuito_aberto,
        "a1": _a1_nao_abre,
        "recusa_local": _sem_certificado_no_transporte,
    }.get(como)
    falhou = await documento.pedir()
    assert falhou.status_code in (422, 504), falhou.text
    rede.durante = None
    outra = {"justificativa": "Outro motivo de cancelamento, agora correto"}
    resposta = await documento.pedir(idempotencia="cancela-0002", dados=outra)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado"), resposta.text
    assert await documento.estado() == "cancelado"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_dois_cancelamentos_com_o_mesmo_texto_ao_mesmo_tempo(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O segundo recebe 409 e não fica pedido; o primeiro termina registrado, com a prova."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.espera = asyncio.Event()
    primeiro = asyncio.create_task(documento.pedir(idempotencia="cancela-0001"))
    await asyncio.wait_for(rede.parado.wait(), timeout=20)
    segundo = await documento.pedir(idempotencia="cancela-0002")
    rede.espera.set()
    registrado = await primeiro
    assert segundo.status_code == 409, segundo.text
    assert (registrado.status_code, registrado.json()["estado"]) == (201, "registrado")
    pedidos = {
        evento.idempotencia: evento.estado
        for evento in await sessao_db.scalars(
            select(EventoV2).execution_options(populate_existing=True)
        )
    }
    assert pedidos.get("cancela-0002") in (None, "nao_registrado"), pedidos


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas", "bpe"])
async def test_onb_040_a1_apaga_so_a_intencao_que_a_reserva_ainda_e_desta_tentativa(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Durante a rede outra tentativa tomou a reserva da linha: o A1 que não abre nesta não apaga a intenção alheia."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def outra_toma_a_reserva_e_o_a1_nao_abre() -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(NfeEvento).values(reservado_ate=datetime.now(UTC) + timedelta(minutes=5))
            )
            await outra.commit()
        await _a1_nao_abre()

    rede.durante = outra_toma_a_reserva_e_o_a1_nao_abre
    assert (await documento.pedir()).status_code == 422
    linhas = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert len(linhas) == 1 and linhas[0].cstat is None


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas", "bpe"])
async def test_onb_040_a1_na_repeticao_nao_apaga_a_intencao_que_ja_existia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """A intenção que caiu sem resposta pode ter chegado: a repetição que o A1 barra não a apaga."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai = False
    rede.durante = _a1_nao_abre
    await documento.pedir()
    rede.durante = None
    linhas = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert len(linhas) == 1 and linhas[0].cstat is None and linhas[0].xml_evento


async def test_onb_040_vinculacao_que_o_a1_barra_nao_deixa_intencao(
    cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    documento = _Documento(cliente, tenant_pronto, "nfcom")
    await documento.emitir()
    dados = {
        "idTransacao": "T1",
        "tpMeioPgto": "17",
        "CNPJReceb": "11222333000181",
        "CNPJBasePSP": "11222333",
    }
    rede.durante = _a1_nao_abre
    assert (await documento.pedir("vinculacao_pagamento", dados, "vinc-0001")).status_code == 422
    rede.durante = None
    assert (await sessao_db.scalars(select(NfeEvento))).all() == []
    vinculada = await documento.pedir("vinculacao_pagamento", dados, "vinc-0002")
    assert (vinculada.status_code, vinculada.json()["sequencia"]) == (201, 1), vinculada.text


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas", "bpe"])
async def test_onb_040_soap_fault_no_cancelamento_guarda_a_intencao(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O SOAP Fault não garante que o cancelamento ficou de fora (`soap:Receiver` acusa o servidor): a intenção fica, sem
    reserva, e o documento segue `cancelamento_pendente` até a consulta."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.fault = True
    assert (await documento.pedir()).status_code == 504
    rede.fault = False
    assert await documento.estado() == "cancelamento_pendente"
    linhas = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert len(linhas) == 1 and linhas[0].cstat is None and linhas[0].reservado_ate is None
    pedidos = (await sessao_db.scalars(select(EventoV2))).all()
    assert len(pedidos) == 1  # o pedido do `/v2` também fica: a intenção foi gravada


@pytest.mark.parametrize("coluna", ["cstat", "proc_evento"])
@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas"])
async def test_onb_040_intencao_com_desfecho_gravado_no_meio_nao_e_apagada(
    modelo, coluna, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Com o pedido na rede, outra requisição grava o desfecho na linha (o `cStat`, a prova); depois a falha desta é das
    que garantem que nada saiu. A linha não é apagada: só sai a intenção sem desfecho."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def outra_grava_e_o_circuito_abre() -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(NfeEvento).values(**{coluna: "135" if coluna == "cstat" else "<prova/>"})
            )
            await outra.commit()
        await _circuito_aberto()

    rede.durante = outra_grava_e_o_circuito_abre
    resposta = await documento.pedir()
    rede.durante = None
    linhas = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert len(linhas) == 1 and getattr(linhas[0], coluna) is not None
    if coluna == "proc_evento":
        # A prova que a outra gravou encerra este pedido como registrado.
        assert resposta.status_code == 201, resposta.text


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas"])
async def test_onb_040_retorno_que_nao_confere_depois_da_intencao_guarda_o_pedido(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede, monkeypatch
) -> None:
    """O retorno do evento não corresponde ao enviado (recusa do serviço depois da rede, com a intenção gravada): o
    evento pode estar no autorizador, e o pedido do `/v2` fica sem desfecho; só a recusa antes da intenção o desfaz."""
    from app.dfe_servicos import servico

    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    monkeypatch.setattr(servico, "confere", lambda *args, **kwargs: False)
    resposta = await documento.pedir()
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    pedidos = (await sessao_db.scalars(select(EventoV2))).all()
    assert len(pedidos) == 1, resposta.text
    assert await documento.estado() == "cancelamento_pendente"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_040_soap_fault_deixa_o_cancelamento_sem_desfecho_ate_a_reconsulta(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """Regra única do Fault: ele não prova que o autorizador não registrou. Nenhuma camada grava desfecho: o pedido fica
    sem desfecho e o documento `cancelamento_pendente`. A reconsulta que não acha o evento o libera (`nao_registrado`),
    e outro cancelamento, com outro texto, sai."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.fault = True
    falhou = await documento.pedir()
    rede.fault = False
    assert falhou.status_code in (502, 504) and falhou.json()["pode_ter_sido_processada"] is True
    assert await documento.estado() == "cancelamento_pendente"
    [intencao] = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert intencao.cstat is None and intencao.reservado_ate is None  # a intenção fica
    assert await documento.pendentes() == ["cancelamento_pendente"]
    eventos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert [e["estado"] for e in eventos] == ["situacao_incerta"]
    await _envelhecer(sessao_db)
    await sessao_db.execute(
        update(NfeEvento).values(created_at=datetime.now(UTC) - timedelta(days=1))
    )
    await sessao_db.commit()
    assert await documento.reconsultar() == "autorizado"
    eventos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert [e["estado"] for e in eventos] == ["nao_registrado"]
    outra = {"justificativa": "Outro motivo de cancelamento, agora correto"}
    resposta = await documento.pedir(idempotencia="cancela-0002", dados=outra)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "registrado"), resposta.text
    assert await documento.estado() == "cancelado"


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas", "bpe"])
async def test_onb_040_soap_fault_e_reconsulta_que_acha_o_evento_registrado(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O autorizador registrou o cancelamento e respondeu Fault. A prova chega pela consulta (aqui gravada como a consulta
    a grava): a reconsulta encerra o pedido `registrado` e o documento `cancelado`."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.fault = True
    await documento.pedir()
    rede.fault = False
    await sessao_db.execute(update(NfeEvento).values(cstat="135", proc_evento="<prova/>"))
    await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
    await sessao_db.commit()
    assert await documento.reconsultar() == "cancelado"
    eventos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert [e["estado"] for e in eventos] == ["registrado"]


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_onb_fault_na_emissao_nao_libera_o_numero_e_a_reconsulta_decide(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, rede
) -> None:
    """O autorizador AUTORIZA e responde SOAP Fault. O Fault não prova que a nota não foi recebida: 504 com
    `pode_ter_sido_processada`, o documento fica sem desfecho, a substituta não sai (409) e a reconsulta acha a nota.
    No fim há uma nota só."""
    corpo = PEDIDOS[modelo]()
    rede.fault_depois_de_registrar = True
    falhou = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert falhou.status_code == 504, falhou.text
    assert falhou.json()["pode_ter_sido_processada"] is True
    rota = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    assert (await cliente.get(rota, headers=tenant_pronto["cabecalho"])).json()["estado"] in (
        "situacao_incerta",
        "processando",
    )
    substituta = {**PEDIDOS[modelo](), "substitui_referencia": corpo["referencia"]}
    barrada = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=substituta,
        headers=cabecalho(tenant_pronto["cabecalho"], substituta),
    )
    assert barrada.status_code == 409, barrada.text
    decidido = await cliente.post(f"{rota}/reconsultar", headers=tenant_pronto["cabecalho"])
    assert decidido.json()["estado"] == "autorizado", decidido.text
    autorizados = await sessao_db.scalar(
        select(func.count())
        .select_from(FiscalDocument)
        .where(FiscalDocument.xml_autorizado.is_not(None))
    )
    assert autorizados == 1
