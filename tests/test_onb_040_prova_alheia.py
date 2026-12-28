"""ONB-040: pedido de evento só é `registrado` com prova do conteúdo dele.

Outro sistema registrou, na mesma sequência, um evento de outro conteúdo. Ele chega pela consulta por duas portas: a
reconsulta do pedido que ficou sem resposta, e uma consulta que corre com o pedido ainda na rede, antes de o autorizador
responder a duplicidade. Todos os modelos, com o simulador de cada um guardando os eventos como o autorizador.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.api.v2 import nf3e as nf3e_v2
from app.api.v2.documentos import desde_o_pedido
from app.bpe.simulador import SefazSimuladaBPe
from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.core.retorno_de_evento import detalhe_do_evento
from app.core.ufs import sigla_de
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.dfe_servicos.simulador import SefazSimulada as SefazSimuladaDfe
from app.nf3e.simulador import AutorizadorSimulado
from app.nfag.perfil import PERFIL as PERFIL_NFAG
from app.nfcom.perfil import PERFIL as PERFIL_NFCOM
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
        if lugar in self.eventos:
            codigo = b"573" if etree.QName(retorno).localname == "retEvento" else b"631"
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
            return guarda.recebe(pedido["corpo"], await _original(self, **pedido))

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
    """O estado de cada pedido. A linha ligada é do conteúdo dele em qualquer estado; no `registrado`, com a prova."""
    async with obter_sessionmaker()() as sessao:
        pedidos = (await sessao.scalars(select(EventoV2))).all()
        for pedido in pedidos:
            ligada = pedido.nfe_evento_id and await sessao.get(NfeEvento, pedido.nfe_evento_id)
            if ligada:
                assert detalhe_do_evento(ligada.xml_evento) == conteudo, "linha de outro evento"
            assert pedido.estado != "registrado" or ligada.proc_evento, "registrado sem prova"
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
