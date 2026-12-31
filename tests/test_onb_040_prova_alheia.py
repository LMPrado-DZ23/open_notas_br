"""ONB-040: pedido de evento só é `registrado` com prova do conteúdo dele.

Outro sistema registrou, na mesma sequência, um evento de outro conteúdo. Ele chega pela consulta por duas portas: a
reconsulta do pedido que ficou sem resposta, e uma consulta que corre com o pedido ainda na rede, antes de o autorizador
responder a duplicidade. Todos os modelos, com o simulador de cada um guardando os eventos como o autorizador.
"""

from __future__ import annotations

import ast
import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.api.v2 import bpe as bpe_v2
from app.api.v2 import dce as dce_v2
from app.api.v2 import documentos as documentos_v2
from app.api.v2 import nf3e as nf3e_v2
from app.api.v2 import transportes as transportes_v2
from app.api.v2.documentos import desde_o_pedido
from app.bpe import servico as bpe_servico
from app.bpe.simulador import SefazSimuladaBPe
from app.certificates.cofre import ErroCertificado
from app.contingencia.consulta import AlvoDaConsulta
from app.contingencia.consulta import consultar as consultar_na_contingencia
from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.core.resiliencia import CircuitoAberto
from app.core.retorno_de_evento import detalhe_do_evento, ligar_pedido, registrar_pedido
from app.core.ufs import sigla_de
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.dce import servico as dce_servico
from app.dfe_servicos import servico as dfe_servico
from app.dfe_servicos import v2 as dfe_v2
from app.dfe_servicos import vinculacao as dfe_vinculacao
from app.dfe_servicos.simulador import SefazSimulada as SefazSimuladaDfe
from app.nf3e import servico as nf3e_servico
from app.nf3e.simulador import AutorizadorSimulado
from app.nfag.perfil import PERFIL as PERFIL_NFAG
from app.nfcom.perfil import PERFIL as PERFIL_NFCOM
from app.nfe import evento_servico as nfe_servico
from app.nfe.trilha_da_consulta import Origem
from app.nfgas.perfil import PERFIL as PERFIL_NFGAS
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_transportes_comum import envelhecer, gravar, linha
from tests.test_cancelamento_pendente import SIMULADORES, _Documento, rede

__all__ = ["rede"]

PERFIS = {"nfcom": PERFIL_NFCOM, "nfag": PERFIL_NFAG, "nfgas": PERFIL_NFGAS}
CTE_EVENTO = (ServicoSefaz.CTE_RECEPCAO_EVENTO,)
#: O que a `/v1` procura no cadastro para mandar o evento e consultar o documento.
SERVICOS = {
    "cte": CTE_EVENTO,
    "cte-simplificado": CTE_EVENTO,
    "cteos": CTE_EVENTO,
    "mdfe": (ServicoSefaz.MDFE_RECEPCAO_EVENTO,),
    "bpe": (ServicoSefaz.BPE_RECEPCAO_EVENTO, ServicoSefaz.BPE_CONSULTA),
    "nfcom": (ServicoSefaz.NFCOM_RECEPCAO_EVENTO, ServicoSefaz.NFCOM_CONSULTA),
    "nfag": (ServicoSefaz.NFAG_RECEPCAO_EVENTO, ServicoSefaz.NFAG_CONSULTA),
    "nfgas": (ServicoSefaz.NFGAS_RECEPCAO_EVENTO, ServicoSefaz.NFGAS_CONSULTA),
    "nf3e": (ServicoSefaz.NF3E_CONSULTA,),
}
#: Os modelos em que a consulta da `/v1` grava os eventos que ela lista.
CONSULTA_V1 = ("bpe", "nfcom", "nfag", "nfgas", "nf3e")
#: Os modelos em que a linha passa a ser a do evento de lá, e o código da duplicidade de cada um.
SOLTAM_O_PEDIDO = {"nfe": "573", "nf3e": "631"}
PAGAMENTO = {
    "nPag": "1",
    "idTransacao": "E1234567820261210PIX0001",
    "tpMeioPgto": "17",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "60701190",
}
OUTRO_PAGAMENTO = {**PAGAMENTO, "idTransacao": "E1234567820261210PIX0002"}
CORRECOES = [
    {"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"},
    {"grupo": "infQ", "campo": "qCarga", "valor": "10.0000", "item": 1},
]
CARTA_CTE = ("carta_correcao", {"correcoes": CORRECOES}, {"correcoes": CORRECOES[:1]})
VINCULACAO = ("vinculacao_pagamento", PAGAMENTO, OUTRO_PAGAMENTO)
#: Na NF-e e na NFC-e o pagamento não leva `nPag`.
VINCULACAO_NFE = (
    "vinculacao_pagamento",
    *({k: v for k, v in dados.items() if k != "nPag"} for dados in VINCULACAO[1:]),
)
#: modelo -> (tipo que se repete, o conteúdo deste pedido, o do outro sistema).
REPETIVEIS: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "nfe": (
        "carta_correcao",
        {"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
        {"correcao": "Corrigir o numero do endereco para 300"},
    ),
    "cte": CARTA_CTE,
    "cte-simplificado": CARTA_CTE,
    "cteos": CARTA_CTE,
    "mdfe": (
        "inclusao_condutor",
        {"nome": "JOAO DA SILVA", "cpf": "11144477735"},
        {"nome": "MARIA DE SOUZA", "cpf": "52998224725"},
    ),
    **dict.fromkeys(("bpe", "nfcom", "nfag", "nfgas", "nf3e"), VINCULACAO),
}


class Fisco:
    """Guarda os eventos que registra: a consulta os lista, e a sequência ocupada responde duplicidade."""

    def __init__(self) -> None:
        self.eventos: dict[tuple[str, str], str] = {}
        #: Ligado, recusa o evento em vez de o registrar.
        self.recusa = False
        #: Corre com o evento já registrado e a resposta ainda a caminho; ``falha`` é o que o pedido recebe no lugar dela.
        self.registrado: Callable[[], Awaitable[None]] | None = None
        self.falha: Exception | None = None

    async def responde(self, corpo: bytes, resposta: bytes) -> bytes:
        resposta = self.recebe(corpo, resposta)
        if self.registrado is not None:
            corre, self.registrado = self.registrado, None
            await corre()
            if self.falha is not None:
                raise self.falha
        return resposta

    def recebe(self, corpo: bytes, resposta: bytes) -> bytes:
        raiz = etree.fromstring(corpo)
        inf = raiz.find(".//{*}infEvento")
        if inf is None:
            return re.sub(
                rb"</retConsSit\w+>",
                lambda fim: "".join(self.eventos.values()).encode() + fim[0],
                resposta,
            )
        lugar = (inf.findtext("{*}tpEvento"), inf.findtext("{*}nSeqEvento").lstrip("0"))
        retorno = etree.fromstring(resposta).xpath("//*[starts-with(local-name(), 'retEvento')]")[0]
        if self.recusa or lugar in self.eventos:
            codigo = b"573" if etree.QName(retorno).localname == "retEvento" else b"631"
            codigo = b"999" if self.recusa else codigo
            resposta = re.sub(rb"<nProt>\d+</nProt>", b"", resposta)
            return resposta.replace(b"<cStat>135<", b"<cStat>%s<" % codigo)
        # O protocolo do simulador é o mesmo para os dois conteúdos; aqui cada registro tem o seu.
        protocolo = retorno.find(".//{*}nProt")
        novo = protocolo.text[:-3] + f"{len(self.eventos) + 101}"
        resposta = resposta.replace(protocolo.text.encode(), novo.encode())
        protocolo.text = novo
        evento = inf.getparent()
        ns, sufixo = etree.QName(evento).namespace, etree.QName(retorno).localname[9:] or "NFe"
        partes = b"".join(etree.tostring(p, with_tail=False) for p in (evento, retorno)).decode()
        versao = f'versao="{evento.get("versao")}"'
        proc = f'<procEvento{sufixo} xmlns="{ns}" {versao}>{partes}</procEvento{sufixo}>'
        if sufixo in ("NF3e", "DCe", "NFCom", "NFAg", "NFGas"):
            proc = f'<procEvento{sufixo} xmlns="{ns}" {versao}>{proc}</procEvento{sufixo}>'
        self.eventos[lugar] = proc
        return resposta


@pytest.fixture
def fisco(rede, monkeypatch) -> Fisco:
    guarda = Fisco()
    rede.protocolo_todos = True
    for classe in SIMULADORES:
        original = classe.enviar

        async def enviar(self, *, _original=original, **pedido: Any) -> bytes:
            return await guarda.responde(pedido["corpo"], await _original(self, **pedido))

        monkeypatch.setattr(classe, "enviar", enviar)
    return guarda


#: As rotas da `/v1` que mandam o mesmo evento, e o corpo delas.
ROTA_V1: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "nfe": ("nfe/{}/carta-correcao", dict),
    "cte": ("transportes/cte/{}/carta-correcao", dict),
    "cte-simplificado": ("transportes/cte/{}/carta-correcao", dict),
    "cteos": ("transportes/cte-os/{}/carta-correcao", dict),
    "mdfe": ("transportes/mdfe/{}/condutores", dict),
    "bpe": ("bpe/{}/eventos", lambda dados: {"tipo": "vinculacao_pagamento", "dados": dados}),
    **dict.fromkeys(
        ("nfcom", "nfag", "nfgas"),
        ("{m}/{}/vincular-pagamento", lambda dados: {"pgto": {**dados, "nPag": 1}}),
    ),
}


def _simulador(modelo: str) -> Any:
    if modelo in ("nfcom", "nfag", "nfgas"):
        return SefazSimuladaDfe(PERFIS[modelo])
    return {"nfe": SefazSimulada, "bpe": SefazSimuladaBPe, "nf3e": AutorizadorSimulado}.get(
        modelo, AutorizadorDeTransporteSimulado
    )()


async def _com_evento_alheio(
    cliente, tenant, modelo: str, alheio: dict[str, Any] | None = None
) -> _Documento:
    """Documento autorizado, com o evento de outro sistema na sequência 1: só o autorizador sabe dele."""
    documento = _Documento(cliente, tenant, modelo)
    await documento.emitir()
    tipo, _, outro = REPETIVEIS[modelo]
    feito = await documento.pedir(tipo, alheio or outro, "alheio-0001")
    assert feito.json()["estado"] == "registrado", feito.text
    await gravar("DELETE FROM eventos_v2")
    await gravar("DELETE FROM nfe_eventos")
    return documento


async def _pela_v1(documento: _Documento, app, sessao_db) -> str:
    """A `/v1` fala com o mesmo autorizador. Devolve a chave do documento."""
    app.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _simulador(documento.modelo)
    chave: str = (await linha(FiscalDocument)).chave
    modelo, uf = chave[20:22], sigla_de(chave[:2])
    for servico in SERVICOS.get(documento.modelo, ()):
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf=uf,
                ambiente="2",
                servico=servico,
                url=f"https://sefaz.invalido/{servico}",
                versao_layout="1.00",
                versao_soap="1.2",
                fonte_url="https://sefaz.invalido",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()
    return chave


async def _consultar_v1(documento: _Documento, chave: str) -> None:
    lido = await documento.cliente.post(
        f"/v1/{documento.modelo}/{chave}/consultar", headers=documento.cab
    )
    assert lido.status_code == 200, lido.text


async def _reconsultar(documento: _Documento, *idempotencias: str) -> None:
    """Pela rota do evento, onde há; e pela do documento, que também grava o que a consulta lista."""
    for idempotencia in idempotencias:
        lido = await documento.cliente.post(
            f"{documento.rota}/eventos/{idempotencia}/reconsultar", headers=documento.cab
        )
        assert lido.status_code in (200, 409), lido.text
    await documento.reconsultar()


async def _estados(conteudo: bytes) -> dict[str, str]:
    """O estado de cada pedido. A linha ligada é do conteúdo dele em qualquer estado; o `registrado` tem linha, com a prova."""
    async with obter_sessionmaker()() as sessao:
        pedidos = (await sessao.scalars(select(EventoV2))).all()
        for pedido in pedidos:
            ligada = pedido.nfe_evento_id and await sessao.get(NfeEvento, pedido.nfe_evento_id)
            if ligada:
                assert detalhe_do_evento(ligada.xml_evento) == conteudo, "linha de outro evento"
            if pedido.estado == "registrado":
                assert ligada, "registrado sem linha"
                assert ligada.proc_evento, "registrado sem prova"
        return {pedido.idempotencia: pedido.estado for pedido in pedidos}


@pytest.mark.parametrize(
    ("modelo", "primeira"),
    [
        *((modelo, primeira) for modelo in REPETIVEIS for primeira in ("evento", "documento")),
        *((modelo, "v1") for modelo in CONSULTA_V1),
    ],
)
async def test_reconsulta_nao_registra_o_pedido_com_a_prova_de_outro_conteudo(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, modelo, primeira
) -> None:
    """Dois pedidos iguais ficaram sem resposta. Onde a reconsulta os solta, a repetição vai à sequência seguinte."""
    tipo, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
    rede.cai = True
    assert (await documento.pedir(tipo, dados, "deste-0001")).status_code == 504
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    await documento.pedir(tipo, dados, "deste-0002")
    rede.cai = False
    await envelhecer()
    if primeira == "documento":
        await documento.reconsultar()
    if primeira == "v1":
        await _consultar_v1(documento, await _pela_v1(documento, app_teste, sessao_db))
    await _reconsultar(documento, "deste-0001", "deste-0002")
    estados = await _estados(conteudo)
    assert "registrado" not in estados.values(), estados
    if modelo in SOLTAM_O_PEDIDO:
        assert estados == {"deste-0001": "nao_registrado", "deste-0002": "nao_registrado"}
        async with obter_sessionmaker()() as sessao:
            recusa = await sessao.scalar(
                select(EventoV2.rejeicao).where(EventoV2.idempotencia == "deste-0001")
            )
        assert recusa["cStat"] == SOLTAM_O_PEDIDO[modelo]
        feito = await documento.pedir(tipo, dados, "deste-0001")
        assert feito.json()["estado"] == "registrado", feito.text
        assert (await _estados(conteudo))["deste-0001"] == "registrado"


@pytest.mark.parametrize("modelo", list(REPETIVEIS))
async def test_consulta_com_o_pedido_na_rede_nao_o_registra_com_a_prova_de_outro_conteudo(
    cliente, tenant_pronto, rede, fisco, modelo
) -> None:
    tipo, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
    conteudos: list[bytes] = []

    async def consulta_no_meio() -> None:
        rede.durante = None
        conteudos.append(detalhe_do_evento((await linha(NfeEvento)).xml_evento))
        await _reconsultar(documento, "deste-0001")

    rede.durante = consulta_no_meio
    resposta = await documento.pedir(tipo, dados, "deste-0001")
    assert resposta.json().get("estado") != "registrado", resposta.text
    estados = await _estados(conteudos[0])
    assert "registrado" not in estados.values()
    if modelo == "nf3e":
        assert resposta.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO", resposta.text
        assert estados == {"deste-0001": "nao_registrado"}


def _portas(modelo: str) -> tuple[str, ...]:
    return ("evento", "documento", *(("v1",) if modelo in CONSULTA_V1 else ()))


@pytest.mark.parametrize("falha", [None, TimeoutError("sem resposta")], ids=["responde", "cai"])
@pytest.mark.parametrize(
    ("modelo", "tipo", "porta"),
    [
        (modelo, tipo, porta)
        for modelo in (*REPETIVEIS, "nfce", "dce")
        for tipo in ("cancelamento", *(REPETIVEIS[modelo][:1] if modelo in REPETIVEIS else ()))
        for porta in _portas(modelo)
    ],
)
async def test_consulta_que_prova_o_evento_antes_da_resposta_nao_derruba_o_pedido(
    cliente, tenant_pronto, rede, fisco, avisos, app_teste, sessao_db, modelo, tipo, porta, falha
) -> None:
    """O autorizador registrou o evento, e a consulta grava a prova dele em outra conexão antes de a resposta chegar."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    chave = await _pela_v1(documento, app_teste, sessao_db)
    dados = REPETIVEIS[modelo][1] if tipo != "cancelamento" else None

    async def consulta_no_meio() -> None:
        if porta == "v1":
            await _consultar_v1(documento, chave)
        elif porta == "documento":
            await documento.reconsultar()
        else:
            await cliente.post(
                f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
            )

    fisco.registrado, fisco.falha = consulta_no_meio, falha
    avisos.clear()
    feito = await documento.pedir(tipo, dados, "deste-0001")
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    if feito.status_code == 409:
        # Onde o serviço não devolve a linha que outra requisição concluiu, ele manda repetir o pedido.
        assert feito.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", feito.text
        feito = await documento.pedir(tipo, dados, "deste-0001")
    if feito.status_code == 504:
        assert falha is not None, feito.text
        await envelhecer()
        await _reconsultar(documento, "deste-0001")
    else:
        assert feito.status_code in (200, 201), feito.text
        assert feito.json()["estado"] == "registrado", feito.text
    assert await _estados(conteudo) == {"deste-0001": "registrado"}
    assert await documento.estado() == ("cancelado" if tipo == "cancelamento" else "autorizado")
    assert avisos.count("evento.registrado") == 1


@pytest.mark.parametrize(
    ("modelo", "tipo", "modulo", "funcao"),
    [
        ("nfe", "cancelamento", nfe_servico, "registrar"),
        ("nfe", "carta_correcao", nfe_servico, "registrar"),
        ("bpe", "cancelamento", bpe_servico, "registrar_evento"),
        ("bpe", "vinculacao_pagamento", bpe_servico, "registrar_evento"),
        ("nfcom", "cancelamento", dfe_servico, "cancelar"),
        ("nfcom", "vinculacao_pagamento", dfe_vinculacao, "vincular"),
        ("nf3e", "cancelamento", nf3e_servico, "cancelar"),
        ("dce", "cancelamento", dce_servico, "cancelar"),
    ],
    ids=lambda valor: valor if isinstance(valor, str) else "",
)
async def test_consulta_que_registra_antes_da_releitura_avisa_uma_vez(
    cliente, tenant_pronto, rede, fisco, avisos, monkeypatch, modelo, tipo, modulo, funcao
) -> None:
    """O serviço gravou o desfecho, e a consulta de outra conexão registra o pedido antes de quem o enviou o reler."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    original = getattr(modulo, funcao)

    async def seguido_da_consulta(*args: Any, **campos: Any) -> Any:
        feito = await original(*args, **campos)
        await _reconsultar(documento, "deste-0001")
        return feito

    monkeypatch.setattr(modulo, funcao, seguido_da_consulta)
    avisos.clear()
    dados = REPETIVEIS[modelo][1] if tipo != "cancelamento" else None
    feito = await documento.pedir(tipo, dados, "deste-0001")
    assert (feito.status_code, feito.json()["estado"]) == (201, "registrado"), feito.text
    assert await documento.estado() == ("cancelado" if tipo == "cancelamento" else "autorizado")
    assert avisos.count("evento.registrado") == 1


@pytest.mark.parametrize("modelo", ["nfe", "bpe", "nfcom"])
async def test_resposta_com_prova_vale_sobre_o_pedido_dado_por_ausente_no_meio(
    cliente, tenant_pronto, rede, fisco, avisos, modelo
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def dado_por_ausente() -> None:
        await gravar("UPDATE eventos_v2 SET estado = 'nao_registrado'")

    fisco.registrado = dado_por_ausente
    avisos.clear()
    feito = await documento.pedir()
    assert (feito.json()["estado"], await documento.estado()) == ("registrado", "cancelado")
    assert avisos.count("evento.registrado") == 1


@pytest.mark.parametrize("modelo", ["nfe", "cte", "bpe", "nfcom", "nf3e", "dce"])
async def test_circuito_aberto_com_a_linha_ja_de_outra_tentativa_responde_que_nada_saiu(
    cliente, tenant_pronto, rede, modelo
) -> None:
    """A reserva da linha passou a outra requisição: o serviço desfaz a transação, e a resposta ainda usa o documento."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()

    async def outra_toma_a_linha() -> None:
        rede.durante = None
        await gravar("UPDATE nfe_eventos SET reservado_ate = now() + interval '9 minutes'")
        raise CircuitoAberto(5)

    rede.durante = outra_toma_a_linha
    resposta = await documento.pedir()
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is False
    assert await documento.estado() == "autorizado"


@pytest.mark.parametrize("modelo", list(ROTA_V1))
async def test_consulta_com_o_envio_da_v1_na_rede_nao_o_da_por_aceito(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, modelo
) -> None:
    _, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
    chave = await _pela_v1(documento, app_teste, sessao_db)

    async def consulta_no_meio() -> None:
        rede.durante = None
        await documento.reconsultar()

    rede.durante = consulta_no_meio
    caminho, corpo = ROTA_V1[modelo]
    resposta = await cliente.post(
        f"/v1/{caminho.format(chave, m=modelo)}", json=corpo(dados), headers=documento.cab
    )
    assert resposta.status_code != 200 or resposta.json()["aceito"] is False, resposta.text


@pytest.mark.parametrize(
    ("registrado", "sequencia"), [(PAGAMENTO, 1), (OUTRO_PAGAMENTO, 2)], ids=["deste", "de-outro"]
)
async def test_nf3e_repeticao_rele_a_linha_que_a_consulta_provou_no_meio(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, monkeypatch, registrado, sequencia
) -> None:
    """A consulta grava a prova depois de a repetição ler a linha e antes de ela travar o documento. Se o evento é o deste
    pedido, nada sai de novo; se é de outro, a repetição vai à sequência seguinte e não toca na linha dele."""
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e", registrado)
    chave = await _pela_v1(documento, app_teste, sessao_db)
    guardados, fisco.eventos = fisco.eventos, {}
    rede.cai = True
    assert (
        await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    ).status_code == 504
    rede.cai = False
    await envelhecer()
    await _reconsultar(documento, "deste-0001")
    intencao = await linha(NfeEvento)
    conteudo = detalhe_do_evento(intencao.xml_evento)
    assert await _estados(conteudo) == {"deste-0001": "nao_registrado"}

    original = nf3e_v2._travar_documento_e_registro

    async def trava_depois_da_consulta(*args: Any) -> Any:
        monkeypatch.setattr(nf3e_v2, "_travar_documento_e_registro", original)
        fisco.eventos = guardados
        await asyncio.wait_for(_consultar_v1(documento, chave), timeout=20)
        return await original(*args)

    monkeypatch.setattr(nf3e_v2, "_travar_documento_e_registro", trava_depois_da_consulta)
    feito = await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", sequencia)
    assert await _estados(conteudo) == {"deste-0001": "registrado"}
    assert len(fisco.eventos) == sequencia
    async with obter_sessionmaker()() as sessao:
        primeira = await sessao.get(NfeEvento, intencao.id)
        assert primeira.proc_evento and primeira.cstat == "135"
        assert detalhe_do_evento(primeira.xml_evento) == detalhe_do_evento(primeira.proc_evento)


async def test_nf3e_pedido_rejeitado_nao_mostra_a_prova_de_outro_conteudo(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db
) -> None:
    """A linha do pedido recusado passa a ser a do evento de lá; o pedido segue rejeitado, sem a prova alheia."""
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    rede.cai = True
    await documento.pedir(*VINCULACAO[:2], "deste-0001")
    rede.cai = False
    await gravar("UPDATE nfe_eventos SET cstat = '999', motivo = 'recusado'")
    await gravar("UPDATE eventos_v2 SET estado = 'rejeitado', rejeicao = '{\"cStat\": \"999\"}'")
    await _consultar_v1(documento, await _pela_v1(documento, app_teste, sessao_db))
    lidos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert [(e["estado"], e["rejeicao"], e["sequencia"]) for e in lidos] == [
        ("rejeitado", {"cStat": "999"}, None)
    ]
    assert lidos[0]["prova_evento"]["nProt"] is None
    assert (await linha(EventoV2)).nfe_evento_id is None


def _com_data(xml: str, tag: str, daqui_a: timedelta) -> str:
    quando = (datetime.now(UTC) + daqui_a).isoformat(timespec="seconds")
    return re.sub(f"(?<=<{tag}>)[^<]+", quando, xml)


def _de_antes(xml: str) -> str:
    """O mesmo evento, registrado uma hora antes."""
    return _com_data(xml, "dhRegEvento", -timedelta(hours=1))


async def test_nfe_envio_recusado_em_573_nao_data_a_carta_de_outro_sistema(
    cliente, tenant_pronto, rede, fisco
) -> None:
    """A carta Y de outro sistema é de antes do pedido Y daqui, que caiu sem linha. A carta X, enviada depois, perdeu a
    sequência para ela: o envio de X não é o de Y, e não a faz deste pedido."""
    tipo, dados, alheio = REPETIVEIS["nfe"]
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nfe")
    fisco.eventos = {lugar: _de_antes(xml) for lugar, xml in fisco.eventos.items()}
    rede.cai = True
    assert (await documento.pedir(tipo, alheio, "igual-0001")).status_code == 504
    await gravar("DELETE FROM nfe_eventos")
    assert (await documento.pedir(tipo, dados, "deste-0001")).status_code == 504
    rede.cai = False
    await envelhecer()
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    await _reconsultar(documento, "deste-0001", "igual-0001")
    assert await _estados(conteudo) == {
        "deste-0001": "nao_registrado",
        "igual-0001": "situacao_incerta",
    }


SEM_PROVA = "NULL, cstat = NULL, protocolo_evento = NULL, proc_evento = NULL"


@pytest.mark.parametrize(
    ("enviada_em", "estado"),
    [
        ("NULL", "situacao_incerta"),
        ("created_at - interval '1 day'", "nao_registrado"),
        (f"{SEM_PROVA}, created_at = created_at - interval '1 day'", "nao_registrado"),
    ],
    ids=["sem-instante", "enviada-antes-do-pedido", "de-antes-e-sem-prova"],
)
async def test_nfe_carta_solta_de_mesmo_texto_que_a_data_nao_confirma(
    cliente, tenant_pronto, rede, fisco, enviada_em, estado
) -> None:
    """Sem o instante do envio (linha de antes da coluna), a data do registro não basta para negar a carta ao pedido: dizer
    `nao_registrado` mandaria a mesma carta de novo. Com ele, a carta enviada antes do pedido é de outro."""
    tipo, dados, _ = REPETIVEIS["nfe"]
    documento = _Documento(cliente, tenant_pronto, "nfe")
    await documento.emitir()
    assert (await documento.pedir(tipo, dados, "deste-0001")).json()["estado"] == "registrado"
    gravada = await linha(NfeEvento)
    fisco.eventos = {lugar: _de_antes(xml) for lugar, xml in fisco.eventos.items()}
    async with obter_sessionmaker()() as sessao:
        (await sessao.get(NfeEvento, gravada.id)).proc_evento = _de_antes(gravada.proc_evento)
        await sessao.commit()
    await gravar("UPDATE eventos_v2 SET nfe_evento_id = NULL, estado = 'situacao_incerta'")
    await envelhecer()
    await gravar(f"UPDATE nfe_eventos SET ultimo_envio_em = {enviada_em}")
    await _reconsultar(documento, "deste-0001")
    assert await _estados(detalhe_do_evento(gravada.xml_evento)) == {"deste-0001": estado}


@pytest.mark.parametrize("modelo", ["nfe", "cte", "mdfe", "nf3e"])
async def test_evento_montado_antes_do_pedido_nao_o_fecha_com_o_relogio_do_autorizador_adiantado(
    cliente, tenant_pronto, rede, fisco, modelo
) -> None:
    """O evento igual de outro sistema é de antes do pedido, e o autorizador o datou dez minutos à frente. Quem o montou
    diz quando foi (`dhEvento`)."""
    tipo, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo, dados)
    fisco.eventos = {
        lugar: _com_data(
            _com_data(xml, "dhRegEvento", timedelta(minutes=10)), "dhEvento", -timedelta(hours=1)
        )
        for lugar, xml in fisco.eventos.items()
    }
    rede.cai = True
    assert (await documento.pedir(tipo, dados, "deste-0001")).status_code == 504
    rede.cai = False
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    await gravar("DELETE FROM nfe_eventos")
    await envelhecer()
    await _reconsultar(documento, "deste-0001")
    assert await _estados(conteudo) == {"deste-0001": "situacao_incerta"}


@pytest.mark.parametrize(
    ("registro", "montagem", "vale"),
    [
        ("10:00:01", "10:00:00", True),
        ("10:00:00", "10:00:00", False),
        ("10:00:01", "09:59:59", False),
        ("10:00:01", None, False),
        (None, "10:00:00", False),
    ],
)
def test_evento_listado_e_do_pedido_pelas_duas_datas(registro, montagem, vale) -> None:
    """O pedido é das 10:00:00,6. O leiaute não tem fração: o evento montado em seguida traz 10:00:00."""
    pedido = EventoV2(
        tipo="carta_correcao", created_at=datetime(2026, 12, 28, 10, 0, 0, 600_000, tzinfo=UTC)
    )
    datas = [hora and f"2026-12-28T{hora}+00:00" for hora in (registro, montagem)]
    assert desde_o_pedido(pedido, None, *datas) is vale


async def test_nfe_pedido_de_antes_da_ligacao_tambem_sai_da_sequencia_de_outro(
    cliente, tenant_pronto, rede, fisco
) -> None:
    """O pedido achado só pelo texto da linha, sem ligação com ela."""
    tipo, dados, _ = REPETIVEIS["nfe"]
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nfe")
    rede.cai = True
    assert (await documento.pedir(tipo, dados, "deste-0001")).status_code == 504
    rede.cai = False
    await envelhecer()
    await gravar("UPDATE eventos_v2 SET nfe_evento_id = NULL")
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    await _reconsultar(documento, "deste-0001")
    assert await _estados(conteudo) == {"deste-0001": "nao_registrado"}
    assert (await linha(EventoV2)).nfe_evento_id is None


@pytest.mark.parametrize("na_rede", [False, True], ids=["reconsulta", "na-rede"])
async def test_nf3e_cancelamento_de_outro_sistema_cumpre_o_pedido(
    cliente, tenant_pronto, rede, fisco, na_rede
) -> None:
    """O cancelamento é um só por nota: o registrado com outra justificativa é o que vale, e o pedido o mostra."""
    documento = _Documento(cliente, tenant_pronto, "nf3e")
    await documento.emitir()
    outra = {"justificativa": "Cancelada no portal, por outro motivo"}
    assert (await documento.pedir("cancelamento", outra)).json()["estado"] == "registrado"
    await gravar("DELETE FROM eventos_v2")
    await gravar("DELETE FROM nfe_eventos")
    await gravar("UPDATE fiscal_documents SET cancelado_em = NULL, codigo_status = '100'")
    await gravar("UPDATE documentos_v2 SET estado = 'autorizado'")

    async def consulta_no_meio() -> None:
        rede.durante = None
        await _reconsultar(documento, "cancela-0002")

    rede.cai, rede.durante = not na_rede, consulta_no_meio if na_rede else None
    pedido = await documento.pedir("cancelamento", idempotencia="cancela-0002")
    assert pedido.status_code == (201 if na_rede else 504), pedido.text
    rede.cai = False
    await _reconsultar(documento, "cancela-0002")
    (lido,) = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert (lido["estado"], await documento.estado()) == ("registrado", "cancelado")
    assert outra["justificativa"] in (await linha(NfeEvento)).xml_evento


#: Rodadas das disputas: a ordem das duas conexões é a que o banco der, sem atraso injetado.
RODADAS = 12


async def _dois_pedidos_sem_resposta(
    documento: _Documento, rede, modelo: str, *, linha_comum: bool = True
) -> bytes:
    """Dois pedidos iguais que caíram, ligados à mesma linha. Devolve o conteúdo deles."""
    tipo, dados, _ = REPETIVEIS[modelo]
    rede.cai = True
    for idempotencia in ("deste-0001", "deste-0002"):
        caiu = await documento.pedir(tipo, dados, idempotencia)
        assert caiu.status_code == 504 or not linha_comum, caiu.text
    rede.cai = False
    await envelhecer()
    async with obter_sessionmaker()() as sessao:
        primeira = await sessao.scalar(select(NfeEvento).where(NfeEvento.sequencia == 1))
        return detalhe_do_evento(primeira.xml_evento)


@pytest.fixture
def avisos(monkeypatch) -> list[str]:
    """Os `tipo_evento` dos webhooks que as rotas mandaram gravar; do `documento.estado_alterado`, o estado avisado."""
    vistos: list[str] = []
    for modulo in (bpe_v2, dce_v2, dfe_v2, documentos_v2, nf3e_v2, transportes_v2):
        original = modulo.avisar

        async def avisar(db, tenant, registro, _original=original, **campos: Any) -> None:
            vistos.append(campos.get("tipo_evento") or registro.estado)
            await _original(db, tenant, registro, **campos)

        monkeypatch.setattr(modulo, "avisar", avisar)
    return vistos


@pytest.mark.parametrize("modelo", ["nfe", "nf3e", "cte", "mdfe"])
async def test_duas_reconsultas_ao_mesmo_tempo_nao_registram_com_a_prova_de_outro(
    cliente, tenant_pronto, rede, fisco, avisos, modelo
) -> None:
    """Uma reconsulta por pedido, em duas conexões, com os dois pedidos na mesma linha."""
    for _ in range(RODADAS):
        fisco.eventos.clear()
        documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
        conteudo = await _dois_pedidos_sem_resposta(
            documento, rede, modelo, linha_comum=modelo == "nfe"
        )
        avisos.clear()
        respostas = await asyncio.gather(
            *(
                cliente.post(
                    f"{documento.rota}/eventos/{idempotencia}/reconsultar", headers=documento.cab
                )
                for idempotencia in ("deste-0001", "deste-0002")
            )
        )
        lidos = [resposta.json() for resposta in respostas if resposta.status_code == 200]
        assert len(lidos) == 2, [resposta.text for resposta in respostas]
        assert "registrado" not in {lido["estado"] for lido in lidos}, lidos
        assert [lido["prova_evento"]["nProt"] for lido in lidos] == [None, None]
        estados = await _estados(conteudo)
        if modelo in SOLTAM_O_PEDIDO:
            assert estados == {"deste-0001": "nao_registrado", "deste-0002": "nao_registrado"}
        if modelo == "nfe":
            # A segunda relê o pedido que a primeira soltou, e não o decide de novo.
            assert sorted(lido["ja_existia"] for lido in lidos) == [False, True]
        assert "evento.registrado" not in avisos


@pytest.mark.parametrize("modelo", ["nfe", "nf3e"])
async def test_pedido_que_outra_transacao_segurava_sai_na_reconsulta_dele(
    cliente, tenant_pronto, rede, fisco, avisos, modelo
) -> None:
    """A linha do pedido estava presa quando a consulta entregou a sequência ao evento de lá: ele fica para trás, incerto e
    ligado, e a reconsulta dele o solta. A repetição, com a mesma `idempotencia`, registra na sequência seguinte."""
    tipo, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
    rede.cai = True
    assert (await documento.pedir(tipo, dados, "deste-0001")).status_code == 504
    rede.cai = False
    await envelhecer()
    conteudo = detalhe_do_evento((await linha(NfeEvento)).xml_evento)
    # Outro pedido da mesma linha: é a reconsulta dele que entrega a sequência.
    await gravar(
        "INSERT INTO eventos_v2 (id, tenant_id, documento_id, tipo, idempotencia, hash_pedido, estado, nfe_evento_id, "
        "created_at) SELECT gen_random_uuid(), tenant_id, documento_id, tipo, 'outro-0001', hash_pedido, estado, "
        "nfe_evento_id, created_at FROM eventos_v2"
    )
    avisos.clear()
    async with obter_sessionmaker()() as detentora:
        await detentora.scalar(
            select(EventoV2).where(EventoV2.idempotencia == "deste-0001").with_for_update()
        )
        await asyncio.wait_for(
            cliente.post(f"{documento.rota}/eventos/outro-0001/reconsultar", headers=documento.cab),
            timeout=20,
        )
        await detentora.rollback()
    lido = await cliente.post(
        f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
    )
    assert (lido.json()["estado"], lido.json()["prova_evento"]["nProt"]) == ("nao_registrado", None)
    assert lido.json()["rejeicao"]["cStat"] == SOLTAM_O_PEDIDO[modelo]
    assert "evento.registrado" not in avisos
    await gravar("DELETE FROM eventos_v2 WHERE idempotencia = 'outro-0001'")
    assert await _estados(conteudo) == {"deste-0001": "nao_registrado"}
    feito = await documento.pedir(tipo, dados, "deste-0001")
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2), feito.text
    assert await _estados(conteudo) == {"deste-0001": "registrado"}


@pytest.mark.parametrize("modelo", ["nfe", "nf3e"])
async def test_reconsulta_que_solta_o_pedido_deixa_trilha_e_responde_por_ela(
    cliente, tenant_pronto, rede, fisco, modelo
) -> None:
    tipo, dados, _ = REPETIVEIS[modelo]
    documento = await _com_evento_alheio(cliente, tenant_pronto, modelo)
    rede.cai = True
    await documento.pedir(tipo, dados, "deste-0001")
    rede.cai = False
    await envelhecer()
    rota = f"{documento.rota}/eventos/deste-0001/reconsultar"
    lidos = [(await cliente.post(rota, headers=documento.cab)).json() for _ in range(2)]
    assert [(lido["estado"], lido["ja_existia"]) for lido in lidos] == [
        ("nao_registrado", False),
        ("nao_registrado", True),
    ]
    async with obter_sessionmaker()() as sessao:
        trilha = await sessao.scalars(
            select(AuditoriaEvento.resultado).where(
                AuditoriaEvento.acao == f"v2.{modelo}.evento.reconsultar"
            )
        )
        assert trilha.all() == ["nao_registrado"]


@pytest.mark.parametrize("porta", ["evento", "v1"])
async def test_nf3e_pedido_solto_tem_trilha_mesmo_se_o_processo_cai_depois(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, monkeypatch, porta
) -> None:
    """A consulta solta o pedido no commit dela; a trilha vai junto, e não no commit seguinte da rota."""
    tipo, dados, _ = REPETIVEIS["nf3e"]
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    chave = await _pela_v1(documento, app_teste, sessao_db)
    rede.cai = True
    await documento.pedir(tipo, dados, "deste-0001")
    rede.cai = False
    await envelhecer()

    async def cai(*_args: Any) -> None:
        raise RuntimeError("o processo caiu")

    if porta == "v1":
        await _consultar_v1(documento, chave)
    else:
        monkeypatch.setattr(nf3e_v2, "_travar_documento_e_registro", cai)
        with pytest.raises(RuntimeError, match="caiu"):
            await _reconsultar(documento, "deste-0001")
    assert (await linha(EventoV2)).estado == "nao_registrado"
    async with obter_sessionmaker()() as sessao:
        trilha = await sessao.scalars(
            select(AuditoriaEvento.resultado).where(
                AuditoriaEvento.acao == "v2.nf3e.evento.reconsultar"
            )
        )
        assert trilha.all() == ["nao_registrado"]


@pytest.mark.parametrize("porta", ["evento", "documento", "v1", "contingencia"])
async def test_nf3e_a_trilha_do_pedido_solto_diz_quem_consultou(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, porta
) -> None:
    tipo, dados, _ = REPETIVEIS["nf3e"]
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    chave = await _pela_v1(documento, app_teste, sessao_db)
    rede.cai = True
    await documento.pedir(tipo, dados, "deste-0001")
    rede.cai = False
    await envelhecer()
    tenant = await linha(Tenant)
    quem = tenant.api_key_prefix
    if porta == "evento":
        await cliente.post(
            f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
        )
    elif porta == "documento":  # a rota do documento só consulta o que está sem desfecho
        await gravar("UPDATE documentos_v2 SET estado = 'situacao_incerta'")
        await documento.reconsultar()
    elif porta == "v1":
        await _consultar_v1(documento, chave)
    else:
        quem = "quem-transmitiu"
        alvo = AlvoDaConsulta(
            tenant_id=tenant.id,
            modelo="66",
            chave=chave,
            uf=sigla_de(chave[:2]),
            ambiente="2",
            url="https://sefaz.invalido",
        )
        async with obter_sessionmaker()() as sessao:
            await consultar_na_contingencia(
                sessao, alvo, AutorizadorSimulado(), origem=Origem(quem, "contingencia.transmitir")
            )
    async with obter_sessionmaker()() as sessao:
        atores = await sessao.scalars(
            select(AuditoriaEvento.ator).where(AuditoriaEvento.acao == "v2.nf3e.evento.reconsultar")
        )
        assert atores.all() == [quem]


async def test_nf3e_pedido_solto_por_outra_consulta_ja_estava_decidido(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, monkeypatch
) -> None:
    """A consulta da `/v1` solta o pedido com a reconsulta dele na rede: esta não o decide de novo."""
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    chave = await _pela_v1(documento, app_teste, sessao_db)
    rede.cai = True
    await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    rede.cai = False
    original = nf3e_servico.reconsultar

    async def depois_da_v1(*args: Any, **campos: Any) -> Any:
        monkeypatch.setattr(nf3e_servico, "reconsultar", original)
        await _consultar_v1(documento, chave)
        return await original(*args, **campos)

    monkeypatch.setattr(nf3e_servico, "reconsultar", depois_da_v1)
    lido = await cliente.post(
        f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
    )
    assert (lido.json()["estado"], lido.json()["ja_existia"]) == ("nao_registrado", True)


async def test_nf3e_pedido_solto_nao_fica_com_evento_igual_de_outra_sequencia(
    cliente, tenant_pronto, rede, fisco
) -> None:
    """O autorizador tem o de outro conteúdo na sequência que este usou, e um igual ao deste na seguinte: não foi ele."""
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    pedido = ("vinculacao_pagamento", PAGAMENTO)
    rede.cai = True
    await documento.pedir(*pedido, "igual-0001")
    rede.cai = False
    await envelhecer()
    await _reconsultar(documento, "igual-0001")
    assert (await documento.pedir(*pedido, "igual-0001")).json()["sequencia"] == 2
    await gravar("DELETE FROM eventos_v2")
    await gravar("DELETE FROM nfe_eventos")

    rede.cai = True
    await documento.pedir(*pedido, "deste-0001")
    rede.cai = False
    await envelhecer()
    lido = await cliente.post(
        f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
    )
    assert (lido.json()["estado"], lido.json()["sequencia"]) == ("nao_registrado", None), lido.text


async def test_nf3e_repeticao_que_cai_no_meio_nao_mostra_o_protocolo_de_outro(
    cliente, tenant_pronto, rede, fisco, app_teste, sessao_db, monkeypatch
) -> None:
    """A consulta entrega a sequência ao evento de lá com a repetição já aberta, e a repetição não chega a sair."""
    documento = await _com_evento_alheio(cliente, tenant_pronto, "nf3e")
    chave = await _pela_v1(documento, app_teste, sessao_db)
    guardados, fisco.eventos = fisco.eventos, {}
    rede.cai = True
    await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    rede.cai = False
    await envelhecer()
    await _reconsultar(documento, "deste-0001")

    original, registrar = nf3e_v2._travar_documento_e_registro, nf3e_servico.registrar_de_pagamento

    async def trava_depois_da_consulta(*args: Any) -> Any:
        monkeypatch.setattr(nf3e_v2, "_travar_documento_e_registro", original)
        fisco.eventos = guardados
        await asyncio.wait_for(_consultar_v1(documento, chave), timeout=20)
        return await original(*args)

    async def nao_abre(*_args: Any, **_campos: Any) -> None:
        raise ErroCertificado("o A1 não abriu a conexão")

    monkeypatch.setattr(nf3e_v2, "_travar_documento_e_registro", trava_depois_da_consulta)
    monkeypatch.setattr(nf3e_servico, "registrar_de_pagamento", nao_abre)
    caiu = await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    assert caiu.status_code >= 400, caiu.text
    (lido,) = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert (lido["estado"], lido["sequencia"]) == ("nao_registrado", None)
    assert lido["prova_evento"]["nProt"] is None

    monkeypatch.setattr(nf3e_servico, "registrar_de_pagamento", registrar)
    feito = await documento.pedir("vinculacao_pagamento", PAGAMENTO, "deste-0001")
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2), feito.text


@pytest.mark.parametrize("modelo", ["cte", "cte-simplificado", "cteos", "mdfe", "bpe"])
async def test_linha_recusada_que_deu_lugar_a_outro_pedido_nao_prova_o_primeiro(
    cliente, tenant_pronto, rede, fisco, modelo
) -> None:
    """O processo caiu entre gravar a recusa e fechar o pedido, e a sequência livre foi para outro pedido daqui."""
    tipo, dados, outro = REPETIVEIS[modelo]
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    fisco.recusa = True
    recusado = await documento.pedir(tipo, dados, "deste-0001")
    assert recusado.json()["estado"] == "rejeitado", recusado.text
    fisco.recusa = False
    await gravar("UPDATE eventos_v2 SET estado = 'situacao_incerta', rejeicao = NULL")
    feito = await documento.pedir(tipo, outro, "outro-0001")
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 1), feito.text
    await envelhecer()
    await _reconsultar(documento, "deste-0001")
    lidos = (await cliente.get(f"{documento.rota}/eventos", headers=documento.cab)).json()
    assert {
        lido["idempotencia"]: (
            lido["estado"],
            lido["sequencia"],
            bool(lido["prova_evento"]["nProt"]),
        )
        for lido in lidos
    } == {"deste-0001": ("nao_registrado", None, False), "outro-0001": ("registrado", 1, True)}


def test_pedido_de_evento_so_vira_registrado_numa_funcao() -> None:
    """A conferência do conteúdo está em `registrar_pedido`. Ficam fora a NFS-e e os recebidos, que têm tabela de evento e
    conferência próprias."""
    fora = {
        "app/core/retorno_de_evento.py",
        "app/api/v2/nfse.py",
        "app/api/v2/recebidos_eventos.py",
    }
    raiz = Path(__file__).parents[1]
    achados = [
        f"{arquivo.relative_to(raiz).as_posix()}:{alvo.lineno}"
        for arquivo in (raiz / "app").rglob("*.py")
        if arquivo.relative_to(raiz).as_posix() not in fora
        for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8")))
        if isinstance(no, ast.Assign)
        for destino in no.targets
        # `a.estado, a.rejeicao = "registrado", None` também é gravar.
        for alvo, valor in (
            zip(destino.elts, no.value.elts, strict=True)
            if isinstance(destino, ast.Tuple) and isinstance(no.value, ast.Tuple)
            else [(destino, no.value)]
        )
        if isinstance(alvo, ast.Attribute)
        and alvo.attr == "estado"
        and isinstance(valor, ast.Constant)
        and valor.value == "registrado"
    ]
    assert achados == []


def _pedido_e_linha(tipo: str = "carta_correcao") -> tuple[EventoV2, NfeEvento]:
    linha_dele = NfeEvento(id=uuid.uuid4(), xml_evento="<e><detEvento>daqui</detEvento></e>")
    pedido = EventoV2(tipo=tipo, estado="situacao_incerta")
    ligar_pedido(pedido, linha_dele)
    return pedido, linha_dele


def test_registrar_pedido_confere_o_conteudo_da_linha() -> None:
    pedido, linha_dele = _pedido_e_linha()
    pedido.rejeicao = {"cStat": "108"}
    assert registrar_pedido(pedido, linha_dele, duplicidade="573")
    assert (pedido.estado, pedido.nfe_evento_id, pedido.rejeicao) == (
        "registrado",
        linha_dele.id,
        None,
    )

    pedido, linha_dele = _pedido_e_linha()
    linha_dele.xml_evento = "<e><detEvento>de outro</detEvento></e>"
    assert not registrar_pedido(pedido, linha_dele, duplicidade="573")
    assert (pedido.estado, pedido.nfe_evento_id) == ("nao_registrado", None)
    assert pedido.rejeicao["cStat"] == "573"

    # Único por documento: o cancelamento de outro texto cumpre o pedido.
    pedido, linha_dele = _pedido_e_linha("cancelamento")
    linha_dele.xml_evento = "<e><detEvento>de outro</detEvento></e>"
    assert registrar_pedido(pedido, linha_dele, duplicidade="573")

    # Pedido de antes da coluna: não há conteúdo guardado, e vale a ligação.
    pedido, linha_dele = _pedido_e_linha()
    pedido.detalhe_sha256 = None
    assert registrar_pedido(pedido, linha_dele, duplicidade="573")


async def test_registrar_pedido_grava_a_ligacao_que_outra_transacao_zerou(
    cliente, tenant_pronto, rede, fisco
) -> None:
    """O pedido lido antes de a ligação cair não fica `registrado` sem linha."""
    tipo, dados, _ = REPETIVEIS["nfe"]
    documento = _Documento(cliente, tenant_pronto, "nfe")
    await documento.emitir()
    assert (await documento.pedir(tipo, dados, "deste-0001")).json()["estado"] == "registrado"
    await gravar("UPDATE eventos_v2 SET estado = 'situacao_incerta'")
    async with obter_sessionmaker()() as sessao:
        pedido = await sessao.scalar(select(EventoV2))
        gravada = await sessao.scalar(select(NfeEvento))
        await gravar("UPDATE eventos_v2 SET nfe_evento_id = NULL")
        assert registrar_pedido(pedido, gravada, duplicidade="573")
        await sessao.commit()
    assert (await linha(EventoV2)).nfe_evento_id == gravada.id


async def test_nfe_sem_linha_quem_reconhece_a_carta_e_o_texto(
    cliente, tenant_pronto, rede, fisco
) -> None:
    """O autorizador lista o mesmo texto com outra descrição do evento (`descEvento` com acento): o conteúdo guardado, da
    linha que saiu, não o recusa."""
    tipo, dados, _ = REPETIVEIS["nfe"]
    documento = _Documento(cliente, tenant_pronto, "nfe")
    await documento.emitir()
    feito = await documento.pedir(tipo, dados, "deste-0001")
    await gravar("DELETE FROM nfe_eventos")
    await gravar(
        "UPDATE eventos_v2 SET estado = 'situacao_incerta', detalhe_sha256 = repeat('0', 64), "
        "created_at = created_at - interval '1 minute'"
    )
    lido = await cliente.post(
        f"{documento.rota}/eventos/deste-0001/reconsultar", headers=documento.cab
    )
    assert lido.json()["estado"] == "registrado", lido.text
    assert lido.json()["prova_evento"]["nProt"] == feito.json()["prova_evento"]["nProt"]
