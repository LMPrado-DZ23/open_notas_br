"""Eventos de NF-e e NFC-e com a intenção gravada antes da rede (`app/nfe/evento_servico.py`).

Cancelamento (110111), cancelamento por substituição (110112) e carta de correção (110110) só gravavam o evento depois
da resposta, com a trava do evento na mão durante a espera. PostgreSQL real, autorizador falso com memória e o vigia de
`tests/rede_sem_trava.py` sempre no modo estrito.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.certificates.cofre import ErroCertificado
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.nfe import evento_servico
from lxml import etree
from sqlalchemy import delete, select, text, update

from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
from tests.contrato_v2_comum import NS, evento_enviado, prot_nfe, ret_evento, situacao
from tests.nfe_comum import retorno_evento
from tests.rede_sem_trava import TRAVAS_ADVISORY_DO_BANCO
from tests.test_contingencia_rede_livre import _circuitos_limpos, _estrito
from tests.test_contrato_v2_reconsulta import (
    _consulta_cadastrada,
    _digest,
    _emitido,
    _envelhecer,
    _evento_incerto,
)
from tests.test_nfce_regularizacao_worker import FAULT
from tests.test_nfe_eventos_transmissao import CHAVE, _documento

__all__ = ["_circuitos_limpos", "_estrito"]

MOTIVO = "Cliente desistiu da compra antes da entrega"
CARTA = "Correcao do endereco do destinatario na nota"
PROTOCOLO = "135260000000099"


class Sefaz:
    """Autorizador falso: registra um evento por tipo e sequência, acusa 573 na repetição e lista na consulta."""

    def __init__(self) -> None:
        self.registrados: dict[tuple[str, int], str] = {}
        self.envios: list[str] = []
        self.consultas = 0
        self.processa = True
        self.cstat = "135"
        self.cstat_lote = "128"
        self.resposta: Any = None
        self.consulta: Any = None
        self.durante: Callable[[], Awaitable[Any]] | None = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consSitNFe" in corpo:
            self.consultas += 1
            if isinstance(self.consulta, BaseException):
                raise self.consulta
            return situacao(
                CHAVE,
                eventos=tuple(
                    xml + ret_evento(CHAVE, tipo=tipo, sequencia=seq, nprot=PROTOCOLO)
                    for (tipo, seq), xml in self.registrados.items()
                ),
            )
        evento = evento_enviado(corpo)
        self.envios.append(evento)
        tipo, seq = _tipo_e_sequencia(evento)
        cstat = self.cstat
        if self.processa and cstat == "135":
            if (tipo, seq) in self.registrados:
                cstat = "573"
            else:
                self.registrados[tipo, seq] = evento
        if self.durante is not None:
            await self.durante()
        if isinstance(self.resposta, BaseException):
            raise self.resposta
        if self.resposta is not None:
            return self.resposta
        return retorno_evento(
            chave=CHAVE, tipo=tipo, cstat=cstat, cstat_lote=self.cstat_lote, sequencia=seq
        )


def _tipo_e_sequencia(evento: str) -> tuple[str, int]:
    raiz = etree.fromstring(evento)
    return (
        raiz.findtext(f".//{{{NS}}}tpEvento") or "",
        int(raiz.findtext(f".//{{{NS}}}nSeqEvento") or 0),
    )


@pytest.fixture
async def sefaz(cliente, tenant_pronto, sessao_db, transporte_falso) -> Sefaz:
    await _consulta_cadastrada(sessao_db)
    await _documento(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
    duble = Sefaz()
    transporte_falso["impl"] = duble
    return duble


async def _cancelar(cliente, tenant_pronto, motivo: str = MOTIVO):
    return await cliente.post(
        f"/v1/nfe/{CHAVE}/cancelar",
        json={"justificativa": motivo},
        headers=tenant_pronto["cabecalho"],
    )


async def _carta(cliente, tenant_pronto, correcao: str = CARTA):
    return await cliente.post(
        f"/v1/nfe/{CHAVE}/carta-correcao",
        json={"correcao": correcao},
        headers=tenant_pronto["cabecalho"],
    )


PEDIDOS = {"cancelamento": _cancelar, "carta": _carta}


async def _eventos() -> list[NfeEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(
                select(NfeEvento).order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
            )
        )


async def _executar(*comandos: Any) -> None:
    async with obter_sessionmaker()() as sessao:
        for comando in comandos:
            await sessao.execute(comando)
        await sessao.commit()


async def _vencer() -> None:
    await _executar(
        update(NfeEvento).values(reservado_ate=datetime.now(UTC) - timedelta(seconds=1))
    )


async def _status() -> str | None:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(
            select(FiscalDocument.codigo_status).where(FiscalDocument.chave == CHAVE)
        )


async def _conferir_livre() -> None:
    async with obter_sessionmaker()() as sessao:
        for modelo in (FiscalDocument, NfeEvento):
            await sessao.execute(select(modelo.id).with_for_update(nowait=True))
        travas = TRAVAS_ADVISORY_DO_BANCO
        assert await sessao.scalar(text(travas)) == 0


@pytest.mark.parametrize("pedido", PEDIDOS)
async def test_na_rede_nada_travado_e_a_repeticao_espera(
    pedido, cliente, tenant_pronto, sefaz
) -> None:
    visto: list[Any] = []

    async def durante() -> None:
        await _conferir_livre()
        [pendente] = await _eventos()
        assert pendente.cstat is None and pendente.xml_evento
        visto.append(await PEDIDOS[pedido](cliente, tenant_pronto))

    sefaz.durante = durante
    primeira = await PEDIDOS[pedido](cliente, tenant_pronto)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["registrado"] is True and primeira.json()["sequencia"] == 1
    assert visto[0].status_code == 409, visto[0].text
    assert visto[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    [gravado] = await _eventos()
    assert (gravado.cstat, gravado.protocolo_evento, gravado.reservado_ate) == (
        "135",
        PROTOCOLO,
        None,
    )
    assert len(sefaz.envios) == 1


@pytest.mark.parametrize("pedido", PEDIDOS)
async def test_duas_ao_mesmo_tempo_enviam_uma_vez(pedido, cliente, tenant_pronto, sefaz) -> None:
    sefaz.durante = lambda: asyncio.sleep(0.5)
    respostas = await asyncio.gather(*(PEDIDOS[pedido](cliente, tenant_pronto) for _ in range(2)))
    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert len(sefaz.envios) == 1


@pytest.mark.parametrize("pedido", PEDIDOS)
async def test_queda_depois_de_registrado_a_repeticao_manda_o_mesmo_e_grava_a_prova(
    pedido, cliente, tenant_pronto, sefaz
) -> None:
    sefaz.resposta = QuedaDoProcesso()
    await derrubada(PEDIDOS[pedido](cliente, tenant_pronto))
    sefaz.resposta = None
    assert (await PEDIDOS[pedido](cliente, tenant_pronto)).status_code == 409
    await _vencer()
    await asyncio.sleep(1.1)  # outro `dhEvento`: um evento assinado de novo seria outro XML
    resposta = await PEDIDOS[pedido](cliente, tenant_pronto)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["registrado"] is True and corpo["ja_estava_registrado"] is True
    assert (corpo["sequencia"], corpo["protocolo"]) == (1, PROTOCOLO)
    assert len(sefaz.envios) == 2 and sefaz.envios[0] == sefaz.envios[1], "o mesmo XML assinado"
    [gravado] = await _eventos()
    assert (gravado.cstat, gravado.protocolo_evento) == ("135", PROTOCOLO)
    assert await _status() == ("CANCELADA" if pedido == "cancelamento" else "AUTORIZADA")


async def test_queda_sem_resposta_nao_prende_a_repeticao(cliente, tenant_pronto, sefaz) -> None:
    sefaz.processa, sefaz.resposta = False, TimeoutError("sem resposta")
    assert (await _cancelar(cliente, tenant_pronto)).status_code == 504
    [pendente] = await _eventos()
    assert (pendente.cstat, pendente.reservado_ate) == (None, None)
    sefaz.processa, sefaz.resposta = True, None
    # Outra justificativa: é outro XML, na mesma sequência.
    resposta = await _cancelar(cliente, tenant_pronto, "Pedido duplicado no sistema do cliente")
    assert resposta.json()["registrado"] is True and resposta.json()["sequencia"] == 1
    [gravado] = await _eventos()
    assert "Pedido duplicado" in (gravado.xml_evento or "")


async def test_cancelamento_com_outro_texto_depois_da_queda_acha_o_primeiro(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.resposta = QuedaDoProcesso()
    await derrubada(_cancelar(cliente, tenant_pronto))
    await _vencer()
    sefaz.resposta = None
    resposta = await _cancelar(cliente, tenant_pronto, "Pedido duplicado no sistema do cliente")
    assert resposta.json()["registrado"] is True, resposta.text
    [gravado] = await _eventos()
    assert MOTIVO in (gravado.xml_evento or ""), "a prova é a do evento que o autorizador tem"
    assert await _status() == "CANCELADA"


async def test_carta_diferente_usa_a_sequencia_seguinte(cliente, tenant_pronto, sefaz) -> None:
    sefaz.processa, sefaz.resposta = False, TimeoutError("sem resposta")
    await _carta(cliente, tenant_pronto)
    sefaz.processa, sefaz.resposta = True, None
    outra = await _carta(cliente, tenant_pronto, "Correcao do numero do pedido do destinatario")
    assert outra.json()["sequencia"] == 2
    primeira = await _carta(cliente, tenant_pronto)
    assert primeira.json()["sequencia"] == 1
    assert [e.cstat for e in await _eventos()] == ["135", "135"]


async def test_573_da_carta_nao_pega_a_prova_de_outra(cliente, tenant_pronto, sefaz) -> None:
    """A sequência 1 já é de uma carta de outro sistema: o protocolo dela não é prova deste texto, e o 573 não vira
    registro dele (504, sem desfecho; a reconsulta decide)."""
    await _carta(cliente, tenant_pronto, "Correcao feita por outro sistema do emitente")
    await _executar(delete(NfeEvento))
    resposta = await _carta(cliente, tenant_pronto)
    assert resposta.status_code == 504 and sefaz.consultas == 1, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    [gravado] = await _eventos()
    assert gravado.cstat is None and CARTA in (gravado.xml_evento or "")
    assert not gravado.proc_evento or "outro sistema" not in gravado.proc_evento


@pytest.mark.parametrize("pedido", PEDIDOS)
@pytest.mark.parametrize(
    "falha",
    [
        {"cstat": "594"},
        {"cstat": "594", "cstat_lote": "215"},
        {"resposta": ErroCertificado("não carregou")},
    ],
    ids=["recusado", "lote", "a1"],
)
async def test_evento_que_nao_existe_la_nao_deixa_linha(
    falha, pedido, cliente, tenant_pronto, sefaz
) -> None:
    for campo, valor in falha.items():
        setattr(sefaz, campo, valor)
    sefaz.processa = False
    assert (await PEDIDOS[pedido](cliente, tenant_pronto)).status_code >= 400
    assert await _eventos() == []
    sefaz.processa, sefaz.cstat, sefaz.cstat_lote, sefaz.resposta = True, "135", "128", None
    assert (await PEDIDOS[pedido](cliente, tenant_pronto)).json()["sequencia"] == 1


@pytest.mark.parametrize("pedido", PEDIDOS)
async def test_fault_no_evento_guarda_a_linha_e_a_repeticao_reenvia_a_mesma(
    pedido, cliente, tenant_pronto, sefaz
) -> None:
    """O SOAP Fault não prova que o evento ficou de fora: a linha fica, sem desfecho e sem reserva, e a repetição reenvia
    a mesma intenção (mesma sequência), que agora é registrada."""
    sefaz.resposta = FAULT
    sefaz.processa = False
    assert (await PEDIDOS[pedido](cliente, tenant_pronto)).status_code == 504
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate is None
    sefaz.processa, sefaz.cstat, sefaz.cstat_lote, sefaz.resposta = True, "135", "128", None
    assert (await PEDIDOS[pedido](cliente, tenant_pronto)).json()["sequencia"] == 1


@pytest.mark.parametrize("lote", ["128", "215"])
async def test_retorno_sem_o_evento(lote, cliente, tenant_pronto, sefaz) -> None:
    """Lote processado que não traz o evento é dúvida (504 com `desfecho_pendente`, como no `/v2`); lote recusado não
    registrou nada."""
    sefaz.resposta = retorno_evento(chave="5" * 44, cstat_lote=lote)
    resposta = await _cancelar(cliente, tenant_pronto)
    if lote == "128":
        assert resposta.status_code == 504 and resposta.json()["desfecho_pendente"] is True
    else:
        assert resposta.status_code == 422, resposta.text
    assert len(await _eventos()) == (1 if lote == "128" else 0)


# O 573 da carta sem a prova deste texto já fica sem desfecho (item b): só o cancelamento passa por ele.
@pytest.mark.parametrize(
    ("pedido", "antes"),
    [
        ("cancelamento", "sem_resposta"),
        ("carta", "sem_resposta"),
        ("cancelamento", "573_sem_prova"),
    ],
)
async def test_lote_108_depois_da_duvida_nao_e_recusa(
    pedido, antes, cliente, tenant_pronto, sefaz
) -> None:
    """A tentativa anterior ficou sem resposta (ou com 573 e a consulta fora). A repetição recebe o lote 108 sem
    `retEvento`: não prova que a anterior ficou de fora. 504 com `desfecho_pendente`, nunca 422 de recusa, e a linha
    segue como estava."""
    sefaz.resposta = TimeoutError("sem resposta")
    await PEDIDOS[pedido](cliente, tenant_pronto)  # registrado lá, sem resposta aqui
    if antes == "573_sem_prova":
        sefaz.resposta, sefaz.consulta = None, TimeoutError("consulta fora")
        assert (await PEDIDOS[pedido](cliente, tenant_pronto)).status_code == 200
    [linha_antes] = await _eventos()
    sefaz.resposta = retorno_evento(chave="5" * 44, cstat_lote="108")
    sefaz.consulta = TimeoutError("consulta fora")
    resposta = await PEDIDOS[pedido](cliente, tenant_pronto)
    assert resposta.status_code == 504, resposta.text
    assert (resposta.json()["desfecho_pendente"], resposta.json()["cstat"]) == (True, "108")
    # A linha que este envio criou (o 110111 seguinte ao 573) some; a da dúvida fica como estava.
    [linha] = await _eventos()
    assert (linha.cstat, linha.xml_evento, linha.reservado_ate) == (
        linha_antes.cstat,
        linha_antes.xml_evento,
        None,
    )


FORA_DO_PRAZO = retorno_evento(
    chave=CHAVE, cstat="155", motivo="Cancelamento homologado fora de prazo"
)


async def test_155_com_prova_cancela_como_o_135(cliente, tenant_pronto, sefaz) -> None:
    """MOC 7.0 Visão Geral, §5.9.4, p. 109: a SEFAZ pode aceitar o cancelamento fora de prazo, com o 155."""
    sefaz.resposta = FORA_DO_PRAZO
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["cstat"], corpo["registrado"], corpo["protocolo"]) == ("155", True, PROTOCOLO)
    assert corpo["ja_estava_registrado"] is False and corpo["cancelamento_a_confirmar"] is False
    [gravado] = await _eventos()
    assert (gravado.cstat, gravado.protocolo_evento) == ("155", PROTOCOLO)
    assert await _status() == "CANCELADA" and sefaz.consultas == 0
    # A repetição devolve o gravado, com o mesmo cStat, sem outro envio.
    repetida = (await _cancelar(cliente, tenant_pronto)).json()
    assert (repetida["cstat"], repetida["ja_estava_registrado"]) == ("155", True)
    assert len(sefaz.envios) == 1


@pytest.mark.parametrize(
    ("de", "para"),
    [
        (b"<nSeqEvento>1<", b"<nSeqEvento>2<"),
        (b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>1<"),
        (PROTOCOLO.encode(), b"13526000000009"),
        (f"<nProt>{PROTOCOLO}</nProt>".encode(), b""),
        (b"-03:00</dhRegEvento>", b"</dhRegEvento>"),
        (
            b"<verAplic>SVRS</verAplic><cOrgao>52</cOrgao><cStat>155",
            b"<cOrgao>52</cOrgao><cStat>155",
        ),
        (b"<cStat>155<", b"<cStat>136<"),
    ],
    ids=["sequencia", "ambiente", "protocolo", "sem-protocolo", "data", "xsd", "136"],
)
@pytest.mark.parametrize("consulta", ["acha", "nao_lista"])
async def test_homologacao_sem_prova_completa_fica_a_confirmar(
    consulta, de, para, cliente, tenant_pronto, sefaz
) -> None:
    """O retorno diz que registrou, mas não prova: a consulta decide, e sem ela nada é cancelado nem recusado.

    O 136 (registro sem a NF-e na base: MOC 7.0, §5.8.5, p. 104) não cabe em cancelamento, que exige a nota (494).
    """
    assert FORA_DO_PRAZO.count(de) == 1, "o retorno sintético mudou"
    sefaz.resposta, sefaz.processa = FORA_DO_PRAZO.replace(de, para), consulta == "acha"
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert sefaz.consultas == 1
    [linha] = await _eventos()
    if consulta == "acha":
        assert corpo["registrado"] is True and corpo["ja_estava_registrado"] is False
        assert (corpo["cstat"], linha.cstat, linha.protocolo_evento) == ("135", "135", PROTOCOLO)
        assert await _status() == "CANCELADA"
        return
    assert corpo["registrado"] is False and corpo["cancelamento_a_confirmar"] is True
    assert corpo["cstat"] in {"155", "136"} and corpo["protocolo"] is None
    assert (linha.cstat, linha.reservado_ate) == (None, None)
    assert await _status() == "AUTORIZADA"
    # Repetir o pedido resolve quando a consulta passa a mostrar o evento.
    sefaz.processa, sefaz.resposta = True, None
    assert (await _cancelar(cliente, tenant_pronto)).json()["registrado"] is True


def test_o_136_registra_evento_mas_nao_cancelamento() -> None:
    from app.contrato_v2 import reconsulta

    assert "136" in reconsulta.cstat_registrado("110110")
    assert reconsulta.cstat_registrado("110111") == reconsulta.cstat_registrado("110112")
    assert reconsulta.cstat_registrado("110112") == {"135", "155"}


async def test_carta_com_155_nao_e_sucesso(cliente, tenant_pronto, sefaz) -> None:
    """O 155 é de cancelamento: na carta, o retorno não diz o que houve, e a linha fica para a repetição."""
    sefaz.resposta = retorno_evento(chave=CHAVE, tipo="110110", cstat="155")
    assert (await _carta(cliente, tenant_pronto)).status_code == 422
    assert [e.cstat for e in await _eventos()] == [None]


async def test_110112_com_155_e_prova_cancela(sefaz) -> None:
    """NT 2018.004 v1.00, §2.8, p. 11: o 155 vale também para o cancelamento por substituição."""
    sefaz.resposta = retorno_evento(chave=CHAVE, tipo="110112", cstat="155")
    resultado = await _registrar(sefaz, "110112")
    assert (resultado.cstat, resultado.registrado) == ("155", True)
    assert await _status() == "CANCELADA"


def test_prova_completa_sem_o_retorno() -> None:
    campos = {"chave": CHAVE, "tipo": "110111", "sequencia": 1, "tp_amb": "2"}
    assert evento_servico._prova_completa(b"<evento/>", None, **campos) is False


async def test_schema_do_proc_por_tipo(cliente, tenant_pronto, sefaz) -> None:
    """O schema genérico aceita qualquer `detEvento`; o próprio do 110112 recusa o `detEvento` do 110111."""
    from app.nfe.evento import proc_evento_valido

    await _cancelar(cliente, tenant_pronto)
    [gravado] = await _eventos()
    evento = (gravado.xml_evento or "").split("?>")[-1]
    proc = (
        f'<procEventoNFe xmlns="{NS}" versao="1.00">{evento}{gravado.proc_evento}</procEventoNFe>'
    )
    assert proc_evento_valido(proc.encode(), tipo="110111") is True
    assert proc_evento_valido(proc.encode(), tipo="110112") is False


async def test_recusa_da_carta_repetida_nao_libera_a_sequencia(
    cliente, tenant_pronto, sefaz
) -> None:
    """A recusa da repetição não diz se a tentativa sem resposta foi registrada: a sequência segue com ela, e a consulta
    (que aqui não lista a carta) não basta para soltá-la enquanto a dúvida existir."""
    sefaz.processa, sefaz.resposta = False, TimeoutError("sem resposta")
    await _carta(cliente, tenant_pronto)
    sefaz.resposta, sefaz.cstat = None, "594"
    resposta = await _carta(cliente, tenant_pronto)
    assert resposta.status_code == 504 and resposta.json()["desfecho_pendente"] is True
    [linha] = await _eventos()
    assert (linha.cstat, linha.reservado_ate) == (None, None)


@pytest.mark.parametrize("consulta", ["acha", "cai"])
async def test_recusa_do_cancelamento_depois_de_duvida_e_conferida(
    consulta, cliente, tenant_pronto, sefaz
) -> None:
    sefaz.resposta = TimeoutError("sem resposta")
    await _cancelar(cliente, tenant_pronto)  # registrado lá, sem resposta aqui
    sefaz.resposta, sefaz.cstat = None, "218"  # "NF-e já está cancelada"
    if consulta == "cai":
        sefaz.consulta = TimeoutError("sem resposta")
    resposta = await _cancelar(cliente, tenant_pronto)
    [linha] = await _eventos()
    if consulta == "acha":
        assert resposta.status_code == 200 and resposta.json()["registrado"] is True, resposta.text
        assert linha.protocolo_evento == PROTOCOLO and await _status() == "CANCELADA"
    else:
        assert resposta.status_code == 504 and resposta.json()["desfecho_pendente"] is True
        assert (linha.cstat, linha.reservado_ate) == (None, None), "a dúvida continua"


async def test_prova_em_outra_sequencia_substitui_a_tentativa(
    cliente, tenant_pronto, sefaz
) -> None:
    await _cancelar(cliente, tenant_pronto)
    await _executar(delete(NfeEvento), update(FiscalDocument).values(codigo_status="AUTORIZADA"))
    sefaz.registrados["110111", 3] = sefaz.registrados.pop(("110111", 1)).replace(
        "<nSeqEvento>1<", "<nSeqEvento>3<"
    )
    sefaz.cstat = "573"
    assert (await _cancelar(cliente, tenant_pronto)).json()["sequencia"] == 3
    assert [e.sequencia for e in await _eventos()] == [3]


# ---------------------------------------------------------------- pelo serviço: 110112 e quem perdeu a reserva


async def _registrar(sefaz: Sefaz, tipo: str, **campos: Any) -> evento_servico.ResultadoRegistro:
    """O serviço com assinatura real, sem rota (o 110112 tem regras próprias de rota)."""
    from app.certificates.cofre import CertificadoA1

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    async with obter_sessionmaker()() as sessao:
        documento = (await sessao.scalars(select(FiscalDocument))).one()
        return await evento_servico.registrar(
            sessao,
            tenant_id=documento.tenant_id,
            chave=CHAVE,
            tipo=tipo,
            texto=MOTIVO,
            cnpj="11222333000181",
            url="https://homologacao.sefaz.invalida/nfe/ws",
            id_lote="1",
            certificado=CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()),
            transporte=Transporte(),  # type: ignore[arg-type]
            chave_substituta=f"{CHAVE[:20]}65{CHAVE[22:]}",
            url_consulta="https://homologacao.sefaz.invalida/nfe/consulta",
            **campos,
        )


async def test_110112_depois_de_um_110111_sem_desfecho_acha_o_outro_cancelamento(sefaz) -> None:
    sefaz.resposta = TimeoutError("sem resposta")
    with pytest.raises(Exception, match="sem resposta"):
        await _registrar(sefaz, "110111")
    sefaz.resposta, sefaz.cstat = None, "218"
    with pytest.raises(evento_servico.DocumentoJaCancelado):
        await _registrar(sefaz, "110112")
    assert await _status() == "CANCELADA"
    assert [e.tipo_evento for e in await _eventos() if e.protocolo_evento] == ["110111"]


async def test_110112_recusado_devolve_o_573_que_a_linha_tinha(sefaz) -> None:
    sefaz.cstat = "573"
    assert (await _registrar(sefaz, "110112")).cancelamento_a_confirmar is True
    [antes] = await _eventos()
    sefaz.cstat = "594"
    with pytest.raises(evento_servico.EventoRecusado):
        await _registrar(sefaz, "110112")
    [depois] = await _eventos()
    assert (depois.cstat, depois.motivo, depois.xml_evento, depois.reservado_ate) == (
        "573",
        antes.motivo,
        antes.xml_evento,
        None,
    )


async def _outra_retomou() -> None:
    await _executar(update(NfeEvento).values(reservado_ate=datetime(2100, 1, 1, tzinfo=UTC)))


async def test_recusa_em_duvida_de_quem_perdeu_a_reserva_nao_mexe_na_linha(sefaz) -> None:
    """A tentativa sem resposta; a repetição recebe 594 (dúvida), mas outra requisição retomou a linha no meio: esta não
    a toca."""
    sefaz.resposta = TimeoutError("sem resposta")
    with pytest.raises(Exception, match="sem resposta"):
        await _registrar(sefaz, "110111")
    sefaz.resposta, sefaz.cstat, sefaz.processa = None, "594", False
    sefaz.consulta = TimeoutError("consulta fora")
    sefaz.durante = _outra_retomou
    with pytest.raises(evento_servico.EventoRecusado) as recusa:
        await _registrar(sefaz, "110111")
    assert recusa.value.desfecho_pendente is True
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate == datetime(2100, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("campos", "erro"),
    [
        ({"cstat": "573", "processa": False}, ErroDeCliente),
        ({"cstat": "594"}, evento_servico.EventoRecusado),
        ({"resposta": TimeoutError("caiu")}, Exception),
    ],
    ids=["573", "recusa", "queda"],
)
async def test_quem_perdeu_a_reserva_nao_mexe_na_linha(campos, erro, sefaz) -> None:
    for campo, valor in campos.items():
        setattr(sefaz, campo, valor)
    sefaz.durante = _outra_retomou
    with pytest.raises(erro):
        await _registrar(sefaz, "110111")
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate == datetime(2100, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("como", ["retomada", "apagada", "provada"])
async def test_evento_registrado_e_gravado_mesmo_sem_a_reserva(como, sefaz) -> None:
    async def apagar() -> None:
        await _executar(delete(NfeEvento))

    async def provar() -> None:
        await _executar(
            update(NfeEvento).values(cstat="135", protocolo_evento="999999999999999"),
            update(FiscalDocument).values(codigo_status="CANCELADA", mensagem_status="de outra"),
        )

    sefaz.durante = {"retomada": _outra_retomou, "apagada": apagar, "provada": provar}[como]
    assert (await _registrar(sefaz, "110111")).registrado is True
    [linha] = await _eventos()
    assert linha.cstat == "135" and await _status() == "CANCELADA"
    assert linha.protocolo_evento == ("999999999999999" if como == "provada" else PROTOCOLO)


async def test_prova_do_573_com_a_nota_ja_cancelada_por_outra(sefaz) -> None:
    async def cancelar() -> None:
        await _executar(
            delete(NfeEvento),
            update(FiscalDocument).values(codigo_status="CANCELADA", mensagem_status="de outra"),
        )

    await _registrar(sefaz, "110111")
    await _executar(delete(NfeEvento), update(FiscalDocument).values(codigo_status="AUTORIZADA"))
    sefaz.durante = cancelar
    assert (await _registrar(sefaz, "110111")).protocolo == PROTOCOLO
    async with obter_sessionmaker()() as sessao:
        assert await sessao.scalar(select(FiscalDocument.mensagem_status)) == "de outra"


def test_conteudo_de_xml_ilegivel_ou_sem_os_campos() -> None:
    assert evento_servico._conteudo(None) is None
    assert evento_servico._conteudo("<x") is None
    assert evento_servico._conteudo(b"<evento/>") is None


# ---------------------------------------------------------------- v2


@pytest.mark.parametrize("com_linha", [True, False])
async def test_v2_evento_que_nao_chegou_libera_a_sequencia_na_reconsulta(
    com_linha, cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """A linha pendente é intenção, não registro: não pode prender o evento v2 em `situacao_incerta` para sempre."""
    await _consulta_cadastrada(sessao_db)
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    pedido, _ = await _evento_incerto(cliente, tenant_pronto, transporte_falso, corpo["referencia"])
    assert [e.cstat for e in await _eventos()] == [None]
    if not com_linha:  # evento v2 de antes desta versão: nenhuma intenção gravada
        await _executar(delete(NfeEvento))
    await _envelhecer(sessao_db, pedido["idempotencia"])
    chave = documento["chave"]
    digest = await _digest(sessao_db, chave)

    async def nao_consta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return situacao(chave, protocolo=prot_nfe(chave, digest))

    transporte_falso["impl"] = nao_consta
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido['idempotencia']}/reconsultar"
    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert resposta.json()["estado"] == "nao_registrado", resposta.text
    assert await _eventos() == []


async def test_v2_reconsultas_simultaneas_nao_travam_a_rede(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """Duas reconsultas do mesmo evento perguntam as duas; a que volta depois devolve o que a outra gravou."""
    await _consulta_cadastrada(sessao_db)
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    pedido, evento = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    # Evento antigo e nota conhecida: sem reler o evento, a resposta atrasada o daria por não registrado.
    await _envelhecer(sessao_db, pedido["idempotencia"])
    chave, perguntas = documento["chave"], 0
    protocolo = prot_nfe(chave, await _digest(sessao_db, chave))
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido['idempotencia']}/reconsultar"

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        nonlocal perguntas
        perguntas += 1
        if perguntas == 1:
            no_meio = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
            assert no_meio.json()["estado"] == "registrado", no_meio.text
        prova = evento + ret_evento(chave, nprot=PROTOCOLO)
        return situacao(chave, protocolo=protocolo, eventos=(prova,))

    transporte_falso["impl"] = responder
    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert resposta.json()["estado"] == "registrado" and perguntas == 2
    assert len(await _eventos()) == 1
    async with obter_sessionmaker()() as sessao:
        assert (await sessao.scalars(select(EventoV2.estado))).all() == ["registrado"]


async def test_v2_soap_fault_deixa_o_pedido_sem_desfecho(
    cliente, tenant_pronto, transporte_falso
) -> None:
    corpo, _ = await _emitido(cliente, tenant_pronto, transporte_falso)

    async def fault(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return FAULT

    transporte_falso["impl"] = fault
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"justificativa": MOTIVO},
        },
        headers=tenant_pronto["cabecalho"],
    )
    # Regra única do Fault: o evento pode ter sido registrado; a intenção e o pedido ficam, sem desfecho.
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate is None
    async with obter_sessionmaker()() as sessao:
        assert (await sessao.scalar(select(EventoV2.estado))) == "situacao_incerta"


async def test_v2_cancelamento_155_com_prova_fica_registrado(
    cliente, tenant_pronto, transporte_falso
) -> None:
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    com_prova = FORA_DO_PRAZO.replace(CHAVE.encode(), documento["chave"].encode())

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return com_prova

    transporte_falso["impl"] = responder
    rota = f"/v2/nfe/documentos/{corpo['referencia']}"
    resposta = await cliente.post(
        f"{rota}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"justificativa": MOTIVO},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "registrado"
    assert resposta.json()["prova_evento"]["cStat"] == "155"
    estado = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert estado.json()["estado"] == "cancelado"


async def test_v2_cancelamento_155_sem_prova_fica_incerto(
    cliente, tenant_pronto, transporte_falso
) -> None:
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    sem_prova = FORA_DO_PRAZO.replace(CHAVE.encode(), documento["chave"].encode()).replace(
        b"<nSeqEvento>1<", b"<nSeqEvento>2<"
    )

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return sem_prova

    transporte_falso["impl"] = responder
    rota = f"/v2/nfe/documentos/{corpo['referencia']}"
    resposta = await cliente.post(
        f"{rota}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"justificativa": MOTIVO},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.json()["estado"] == "situacao_incerta", resposta.text
    estado = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert estado.json()["estado"] == "cancelamento_pendente"


# ---------------------------------------------------------------- recusa em dúvida (onb-fault-emissao)


async def test_recusa_da_repeticao_da_carta_sem_resposta_nao_encerra_e_nao_duplica(
    cliente, tenant_pronto, sefaz
) -> None:
    """Carta sem resposta (registrada no autorizador); a repetição recebe 108, que não prova nada sobre a anterior: a
    linha segue pendente. A seguinte recebe 573 e a consulta prova a primeira: nenhuma carta em dobro."""
    sefaz.resposta = TimeoutError("sem resposta")
    assert (await _carta(cliente, tenant_pronto)).status_code == 504
    sefaz.resposta, sefaz.processa, sefaz.cstat = None, False, "108"
    sefaz.consulta = TimeoutError("consulta sem resposta")
    duvida = await _carta(cliente, tenant_pronto)
    assert duvida.status_code == 504, duvida.text
    assert duvida.json()["desfecho_pendente"] is True and duvida.json()["cstat"] == "108"
    [pendente] = await _eventos()
    assert pendente.cstat is None and CARTA in (pendente.xml_evento or "")
    sefaz.processa, sefaz.cstat, sefaz.consulta = True, "135", None
    # A terceira recebe 573 (a primeira está lá), e a consulta prova a sequência 1: nada sai na sequência 2. Antes, a
    # 108 encerrava a linha e esta ia à sequência 2, com uma segunda carta do mesmo texto.
    terceira = await _carta(cliente, tenant_pronto)
    assert terceira.status_code == 200, terceira.text
    assert terceira.json()["sequencia"] == 1 and terceira.json()["registrado"] is True
    assert list(sefaz.registrados) == [("110110", 1)]
    assert [(e.sequencia, e.protocolo_evento is not None) for e in await _eventos()] == [(1, True)]


async def test_recusa_sem_duvida_anterior_continua_encerrando_a_carta(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.processa, sefaz.cstat = False, "108"
    recusada = await _carta(cliente, tenant_pronto)
    assert recusada.status_code == 422, recusada.text
    # Sem dúvida anterior, a recusa encerra: nada fica pendente e não há consulta.
    assert [e for e in await _eventos() if e.cstat is None] == [] and sefaz.consultas == 0


@pytest.mark.parametrize(
    ("tipo", "nivel"),
    [("carta_correcao", "evento"), ("carta_correcao", "lote"), ("cancelamento", "lote")],
)
async def test_v2_recusa_da_repeticao_deixa_o_pedido_sem_desfecho(
    tipo, nivel, cliente, tenant_pronto, transporte_falso
) -> None:
    """No `/v2`: a carta ficou sem resposta; o pedido seguinte do mesmo texto reenvia e recebe 108. O pedido segue `situacao_incerta`
    (com o cStat dessa recusa), nunca `rejeitado`, e não há aviso de rejeição."""
    corpo, saida = await _emitido(cliente, tenant_pronto, transporte_falso)
    respostas: list[Any] = [TimeoutError("sem resposta"), "108"]

    async def sefaz(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consSitNFe" in corpo:
            raise TimeoutError("consulta sem resposta")
        proxima = respostas.pop(0)
        if isinstance(proxima, BaseException):
            raise proxima
        if nivel == "lote":
            # O 108 no lote, sem `retEvento` (o elemento é opcional no retorno).
            return retorno_evento(chave="5" * 44, cstat_lote=proxima)
        return retorno_evento(chave=saida["chave"], tipo="110110", cstat=proxima, sequencia=1)

    transporte_falso["impl"] = sefaz
    dados = {"correcao": CARTA} if tipo == "carta_correcao" else {"justificativa": MOTIVO}
    pedido = {"tipo": tipo, "idempotencia": uuid.uuid4().hex, "dados": dados}
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/eventos"
    caiu = await cliente.post(rota, json=pedido, headers=tenant_pronto["cabecalho"])
    assert caiu.status_code == 504, caiu.text
    # A mesma `idempotencia` só devolve o pedido; outro pedido do mesmo texto reenvia a tentativa sem resposta.
    outro = {**pedido, "idempotencia": uuid.uuid4().hex}
    repetida = await cliente.post(rota, json=outro, headers=tenant_pronto["cabecalho"])
    assert repetida.status_code in (200, 201), repetida.text
    assert repetida.json()["estado"] == "situacao_incerta"
    assert repetida.json()["rejeicao"]["cStat"] == "108" and respostas == []
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate is None


async def test_v2_reconsulta_do_antigo_espera_o_recente_da_mesma_intencao(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """O pedido A ficou sem resposta e envelheceu; o B (outra `idempotencia`) reenviou a mesma intenção, também sem
    resposta. A reconsulta de A não o dá por ausente pela idade dele, nem apaga a linha que B usa: antes, A virava
    `nao_registrado` e a intenção sumia. Passada a janela de B, A é decidido."""
    await _consulta_cadastrada(sessao_db)
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    pedido_a, _ = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    await _envelhecer(sessao_db, pedido_a["idempotencia"])
    pedido_b, _ = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )
    assert len(await _eventos()) == 1
    chave = documento["chave"]
    digest = await _digest(sessao_db, chave)

    async def nao_consta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return situacao(chave, protocolo=prot_nfe(chave, digest))

    transporte_falso["impl"] = nao_consta
    rota = (
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido_a['idempotencia']}/reconsultar"
    )
    assert (await cliente.post(rota, headers=tenant_pronto["cabecalho"])).json()["estado"] == (
        "situacao_incerta"
    )
    assert len(await _eventos()) == 1, "a intenção que B reenviou fica"
    await _envelhecer(sessao_db, pedido_b["idempotencia"])
    assert (await cliente.post(rota, headers=tenant_pronto["cabecalho"])).json()["estado"] == (
        "nao_registrado"
    )


async def test_v2_carta_sem_resposta_recusada_na_repeticao_e_provada_na_reconsulta(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """A carta ficou sem resposta e entrou no autorizador. O pedido seguinte do mesmo texto reenvia e recebe recusa
    (594): a linha da tentativa não é apagada, e a reconsulta acha a carta e diz `registrado` (antes, a recusa apagava a
    linha e a reconsulta dizia `nao_registrado` para a carta registrada). Outra carta, de texto novo, que recebe 573 sem a
    prova dela, nunca vira `registrado`."""
    await _consulta_cadastrada(sessao_db)
    corpo, documento = await _emitido(cliente, tenant_pronto, transporte_falso)
    chave = documento["chave"]
    digest = await _digest(sessao_db, chave)
    registrados: dict[int, str] = {}
    respostas: list[str] = []
    consulta_fora = {"agora": False}

    async def sefaz(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consSitNFe" in corpo:
            if consulta_fora["agora"]:
                raise TimeoutError("consulta fora")
            return situacao(
                chave,
                protocolo=prot_nfe(chave, digest),
                eventos=tuple(
                    xml + ret_evento(chave, tipo="110110", sequencia=seq, nprot=PROTOCOLO)
                    for seq, xml in registrados.items()
                ),
            )
        enviado = evento_enviado(corpo)
        _, seq = _tipo_e_sequencia(enviado)
        modo = respostas.pop(0)
        if modo == "registra_e_cai":
            registrados[seq] = enviado
            raise TimeoutError("registrado lá, sem resposta aqui")
        return retorno_evento(chave=chave, tipo="110110", cstat=modo, sequencia=seq)

    transporte_falso["impl"] = sefaz
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/eventos"

    def carta(texto: str) -> dict:
        return {
            "tipo": "carta_correcao",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"correcao": texto},
        }

    primeira = carta(CARTA)
    respostas.append("registra_e_cai")
    assert (
        await cliente.post(rota, json=primeira, headers=tenant_pronto["cabecalho"])
    ).status_code == 504
    respostas.append("594")
    consulta_fora["agora"] = True
    repetida = await cliente.post(rota, json=carta(CARTA), headers=tenant_pronto["cabecalho"])
    assert repetida.json()["estado"] == "situacao_incerta", repetida.text
    assert len(await _eventos()) == 1, "a recusa não apaga a linha da tentativa sem resposta"
    consulta_fora["agora"] = False
    reconsulta = await cliente.post(
        f"{rota}/{primeira['idempotencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert reconsulta.json()["estado"] == "registrado", reconsulta.text
    # Texto novo na sequência 2, que o autorizador diz ocupada (573) sem listar carta nenhuma ali.
    respostas.append("573")
    nova = carta("Correcao de outro campo da nota fiscal emitida")
    resposta = await cliente.post(rota, json=nova, headers=tenant_pronto["cabecalho"])
    assert resposta.json().get("estado") != "registrado", resposta.text
    reconsulta = await cliente.post(
        f"{rota}/{nova['idempotencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert reconsulta.json()["estado"] != "registrado", reconsulta.text


@pytest.mark.parametrize("diverge", ["sequencia", "ambiente"])
async def test_retevento_de_outra_sequencia_ou_ambiente_nao_e_o_desfecho(
    diverge, cliente, tenant_pronto, sefaz
) -> None:
    """O `retEvento` casa com o pedido pela chave, pelo tipo, pela sequência e pelo ambiente. A recusa de outra sequência
    (ou de outro ambiente) não é a deste envio: 504 sem desfecho, a linha fica, nunca 422 de recusa."""
    retorno = retorno_evento(
        chave=CHAVE, cstat="594", motivo="Rejeicao", sequencia=2 if diverge == "sequencia" else 1
    )
    if diverge == "ambiente":
        retorno = retorno.replace(
            b'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb>',
            b'<retEvento versao="1.00"><infEvento><tpAmb>1</tpAmb>',
        )
    sefaz.resposta = retorno
    resposta = await _cancelar(cliente, tenant_pronto)
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    [linha] = await _eventos()
    assert linha.cstat is None and linha.reservado_ate is None
