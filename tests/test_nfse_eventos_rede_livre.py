"""Eventos do catálogo da NFS-e nacional com o pedido confirmado antes da rede (`app/nfse/evento_em_voo.py`).

O evento só ia ao banco depois da resposta: a queda do processo perdia um evento aceito, e dois pedidos simultâneos
saíam os dois. PostgreSQL real, SEFIN falsa com memória, vigia estrito de trava durante a rede.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from app.db.models.invoice import FiscalDocument, InvoiceEvent
from app.db.session import obter_sessionmaker
from app.nfse.adapter import RespostaEvento, SefinMockAdapter
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from sqlalchemy import Text, func, select

from tests.apoio_emissao_municipal import QuedaDoProcesso, cabecalho, derrubada, emitir
from tests.apoio_evento_nfse import MOTIVOS_SEM_PROVA, evento_do_pedido, evento_xml, sem_prova
from tests.test_integracoes import pronto, tenant
from tests.test_nfse_rede_livre import (
    _circuitos_limpos,
    _conferir_banco_livre,
    _documentos,
    _estrito,
    _executar,
    _fatura,
    _trilha,
    _vencer,
)

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "tenant"]

CONFIRMACAO, REJEICAO = "202201", "202205"


class Sefin:
    """Cada evento recebido ocupa a sequência seguinte do tipo, como a SEFIN o devolve na consulta."""

    def __init__(self) -> None:
        self.envios = 0
        self.consultas: list[int] = []
        self.eventos: dict[tuple[str, int], bytes] = {}
        self.processa = True
        self.devolve: bytes | None = None
        self.erro: BaseException | None = None
        self.erro_da_consulta: ErroSefin | None = None
        self.durante: Callable[[], Any] | None = None
        self.loop = asyncio.get_running_loop()

    def registrar(self, pedido: bytes) -> RespostaEvento:
        self.envios += 1
        codigo = evento_do_pedido(pedido)[0]
        sequencia = sum(c == codigo for c, _ in self.eventos) + 1
        xml = evento_do_pedido(pedido, sequencia)[1]
        if self.processa:
            self.eventos[(codigo, sequencia)] = xml
        if self.devolve is not None:
            xml = self.devolve
        if self.durante is not None:
            asyncio.run_coroutine_threadsafe(self.durante(), self.loop).result(60)
        if self.erro is not None:
            raise self.erro
        return RespostaEvento(evento_xml=xml, data_processamento="2026-12-01T10:00:00-03:00")

    def consultar(self, codigo: str, sequencia: int) -> bytes | None:
        self.consultas.append(sequencia)
        if self.erro_da_consulta is not None:
            raise self.erro_da_consulta
        return self.eventos.get((codigo, sequencia))


@pytest.fixture
async def sefin(monkeypatch, cliente, pronto) -> Sefin:
    duble = Sefin()
    monkeypatch.setattr(
        SefinMockAdapter, "registrar_evento", lambda _s, _c, x, **_k: duble.registrar(x)
    )
    monkeypatch.setattr(
        SefinMockAdapter, "consultar_evento", lambda _s, _c, t, n=1: duble.consultar(t, n)
    )
    assert (await emitir(cliente, pronto, "evento-rede-livre")).status_code == 201
    return duble


def _erro(tipo: TipoErroFiscal = TipoErroFiscal.REJEICAO, **campos: Any) -> ErroSefin:
    return ErroSefin(tipo, "a SEFIN respondeu", [MensagemSefin("E1", "motivo")], **campos)


async def _pedir(cliente, quem, codigo: str = CONFIRMACAO, **campos: str):
    fatura = await _fatura()
    return await cliente.post(
        f"/v1/emissoes/{fatura.id}/eventos",
        json={"codigo": codigo, "campos": campos},
        headers=cabecalho(quem),
    )


async def _passos() -> list[str]:
    return [tipo for tipo in await _trilha() if tipo.startswith("evento_")]


async def _registrados() -> list[InvoiceEvent]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(
                select(InvoiceEvent)
                .where(InvoiceEvent.tipo.like("evento_%"), InvoiceEvent.status == "registrado")
                .order_by(InvoiceEvent.created_at)
            )
        )


async def test_na_rede_nada_travado_e_o_segundo_pedido_espera(cliente, pronto, sefin) -> None:
    segundo: list[Any] = []

    async def durante() -> None:
        sefin.durante = None
        await _conferir_banco_livre((await _fatura()).id)
        assert await _passos() == [f"evento_{CONFIRMACAO}_iniciado"]  # já confirmado no banco
        segundo.append(await _pedir(cliente, pronto))

    sefin.durante = durante
    primeiro = await _pedir(cliente, pronto)
    assert primeiro.status_code == 200, primeiro.text
    assert segundo[0].status_code == 409, segundo[0].text
    assert segundo[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert (sefin.envios, sefin.consultas) == (1, [])
    assert await _passos() == [f"evento_{CONFIRMACAO}_iniciado", f"evento_{CONFIRMACAO}"]


async def test_dois_pedidos_simultaneos_enviam_um(cliente, pronto, sefin) -> None:
    async def demorar() -> None:
        await asyncio.sleep(0.5)

    sefin.durante = demorar
    respostas = await asyncio.gather(*(_pedir(cliente, pronto) for _ in range(2)))
    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert sefin.envios == 1 and len(await _registrados()) == 1


async def test_queda_depois_de_aceito_a_repeticao_grava_com_a_prova(cliente, pronto, sefin) -> None:
    sefin.erro = QuedaDoProcesso()
    await derrubada(_pedir(cliente, pronto, REJEICAO, cMotivo="1"))
    sefin.erro = None
    assert await _passos() == [f"evento_{REJEICAO}_iniciado"]
    assert (await _pedir(cliente, pronto, REJEICAO, cMotivo="1")).status_code == 409
    await _vencer()
    achado = await _pedir(cliente, pronto, REJEICAO, cMotivo="1")
    assert achado.status_code == 200, achado.text
    (gravado,) = await _registrados()
    assert (gravado.sequencia, gravado.requisicao["campos"]) == (1, {"cMotivo": "1"})
    assert gravado.xml_evento.encode() == sefin.eventos[(REJEICAO, 1)]
    assert (sefin.envios, sefin.consultas) == (1, [1])


async def test_queda_antes_de_chegar_a_repeticao_envia(cliente, pronto, sefin) -> None:
    sefin.processa, sefin.erro = False, QuedaDoProcesso()
    await derrubada(_pedir(cliente, pronto))
    sefin.processa, sefin.erro = True, None
    await _vencer()
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert (sefin.envios, sefin.consultas) == (2, [1])
    assert [e.sequencia for e in await _registrados()] == [1]


async def test_sequencia_seguinte_e_a_consulta_dela(cliente, pronto, sefin) -> None:
    """Com a 1 registrada, o pedido em dúvida é o 2, e é a 2 que a repetição consulta."""
    assert (await _pedir(cliente, pronto)).status_code == 200
    sefin.erro = QuedaDoProcesso()
    await derrubada(_pedir(cliente, pronto))
    sefin.erro = None
    await _vencer()
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert (sefin.envios, sefin.consultas) == (2, [2])
    assert [e.sequencia for e in await _registrados()] == [1, 2]


async def test_consulta_sem_resposta_nao_reenvia(cliente, pronto, sefin) -> None:
    sefin.erro = QuedaDoProcesso()
    await derrubada(_pedir(cliente, pronto))
    await _vencer()
    sefin.erro, sefin.erro_da_consulta = None, _erro(TipoErroFiscal.INDISPONIVEL)
    for _ in range(2):  # encerrado em dúvida: não espera a reserva, e consulta de novo
        resposta = await _pedir(cliente, pronto)
        assert resposta.status_code == 502, resposta.text
        assert "nada foi reenviado" in resposta.text
    assert sefin.envios == 1 and await _registrados() == []
    sefin.erro_da_consulta = None
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert sefin.envios == 1


async def test_resposta_ambigua_fica_em_duvida_e_recusa_definitiva_libera(
    cliente, pronto, sefin
) -> None:
    sefin.processa, sefin.erro = False, _erro()
    recusado = await _pedir(cliente, pronto)
    assert recusado.status_code == 502 and sefin.consultas == []
    sefin.erro = _erro(TipoErroFiscal.INDISPONIVEL, http_status=500)
    duvida = await _pedir(cliente, pronto)
    assert duvida.status_code == 502, duvida.text
    assert sefin.consultas == [
        1
    ]  # depois da recusa não houve consulta prévia; depois do 500, a conferência
    sefin.processa, sefin.erro = True, None
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert sefin.consultas == [1, 1]  # em dúvida, consulta antes de enviar de novo


async def test_500_com_o_evento_registrado_e_recuperado_na_hora(cliente, pronto, sefin) -> None:
    sefin.erro = _erro(TipoErroFiscal.INDISPONIVEL, http_status=500)
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert (sefin.envios, sefin.consultas, len(await _registrados())) == (1, [1], 1)


async def test_evento_anterior_de_outros_campos_e_gravado_como_dele(cliente, pronto, sefin) -> None:
    """A dúvida era da rejeição por um motivo, e o pedido novo traz outro: o gravado é o que a SEFIN tem."""
    sefin.erro = QuedaDoProcesso()
    await derrubada(_pedir(cliente, pronto, REJEICAO, cMotivo="1"))
    sefin.erro = None
    await _vencer()
    outro = await _pedir(cliente, pronto, REJEICAO, cMotivo="2")
    assert outro.status_code == 409 and "outros campos" in outro.text, outro.text
    assert sefin.envios == 1
    assert [e.requisicao["campos"] for e in await _registrados()] == [{"cMotivo": "1"}]
    assert (await _pedir(cliente, pronto, REJEICAO, cMotivo="2")).status_code == 200
    assert [(e.sequencia, e.requisicao["campos"]) for e in await _registrados()] == [
        (1, {"cMotivo": "1"}),
        (2, {"cMotivo": "2"}),
    ]


@pytest.mark.parametrize("motivo", MOTIVOS_SEM_PROVA)
@pytest.mark.parametrize("pela_consulta", [False, True])
async def test_xml_que_nao_prova_o_evento_fica_em_duvida(
    pela_consulta, motivo, cliente, pronto, sefin
) -> None:
    """Na resposta do envio ou na consulta: nada registrado, o XML na trilha, e a repetição consulta de novo."""
    chave = (await _documentos())[0].chave
    ruim = sem_prova(chave, CONFIRMACAO)[motivo]
    if pela_consulta:
        sefin.erro = QuedaDoProcesso()
        await derrubada(_pedir(cliente, pronto))
        sefin.erro = None
        await _vencer()
        sefin.eventos[(CONFIRMACAO, 1)] = ruim
    else:
        sefin.processa, sefin.devolve = False, ruim
    resposta = await _pedir(cliente, pronto)
    assert resposta.status_code == 502, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    assert await _registrados() == []
    assert await _recebidos() == [ruim.decode("utf-8", errors="replace").replace("\x00", "\ufffd")]
    sefin.processa, sefin.devolve = True, None
    sefin.eventos[(CONFIRMACAO, 1)] = evento_xml(chave, CONFIRMACAO)
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert sefin.envios == 1 and len(await _registrados()) == 1


async def _recebidos() -> list[str]:
    async with obter_sessionmaker()() as sessao:
        linhas = (await sessao.scalars(select(InvoiceEvent))).all()
    return [e.resposta["xml_recebido"] for e in linhas if "xml_recebido" in (e.resposta or {})]


async def test_resposta_com_outros_campos_nao_e_a_deste_pedido(cliente, pronto, sefin) -> None:
    """A SEFIN responde ao envio com o evento de outro motivo: em dúvida; a consulta mostra o que ela tem."""
    chave = (await _documentos())[0].chave
    sefin.devolve = evento_xml(chave, REJEICAO, grupo="<cMotivo>2</cMotivo>")
    sefin.erro_da_consulta = _erro(TipoErroFiscal.INDISPONIVEL)
    resposta = await _pedir(cliente, pronto, REJEICAO, cMotivo="1")
    assert resposta.status_code == 502 and "campos diferentes" in resposta.text, resposta.text
    assert await _registrados() == [] and len(await _recebidos()) == 1


async def test_resposta_sem_prova_e_consulta_com_prova_registram(cliente, pronto, sefin) -> None:
    sefin.devolve = b"<evento"
    assert (await _pedir(cliente, pronto)).status_code == 200
    (gravado,) = await _registrados()
    assert gravado.xml_evento.encode() == sefin.eventos[(CONFIRMACAO, 1)]
    assert (sefin.envios, sefin.consultas) == (1, [1])


async def test_diferenca_so_de_forma_nao_reprova(cliente, pronto, sefin) -> None:
    """Sequência com zeros, espaços, comentário, prefixo no namespace e espaço repetido no motivo: é o mesmo evento."""
    chave = (await _documentos())[0].chave
    grupo = "<!-- c --><cMotivo> 9 </cMotivo><xMotivo>\n motivo  detalhado do prestador </xMotivo>"
    xml = evento_xml(chave, REJEICAO, " 001 ", grupo=grupo).decode()
    xml = re.sub(r"<(/?)(?=[A-Za-z])", r"<\1n:", xml).replace("xmlns=", "xmlns:n=")
    sefin.devolve = xml.encode()
    campos = {"cMotivo": "9", "xMotivo": "motivo detalhado  do prestador"}
    resposta = await _pedir(cliente, pronto, REJEICAO, **campos)
    assert resposta.status_code == 200, resposta.text
    assert sefin.consultas == [] and (await _registrados())[0].xml_evento == xml


async def test_xml_grande_e_gravado_inteiro(cliente, pronto, sefin) -> None:
    chave = (await _documentos())[0].chave
    sefin.devolve = evento_xml(chave, CONFIRMACAO, extra="x" * 60_000)
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert (await _registrados())[0].xml_evento.encode() == sefin.devolve


async def _outra_requisicao(*, registra: bool) -> None:
    """Outra requisição retomou a série; `registra`: e já gravou o evento desta sequência."""
    fatura = await _fatura()
    for tipo, status in (("_iniciado", "enviando"), ("", "registrado"))[: 2 if registra else 1]:
        await _executar(
            InvoiceEvent.__table__.insert().values(
                id=uuid.uuid4(),
                tenant_id=fatura.tenant_id,
                invoice_id=fatura.id,
                tipo=f"evento_{CONFIRMACAO}{tipo}",
                status=status,
                requisicao={"codigo": CONFIRMACAO, "campos": {}},
                created_at=func.clock_timestamp(),
            )
        )


async def test_resposta_atrasada_nao_grava_segundo_registro(cliente, pronto, sefin) -> None:
    async def durante() -> None:
        sefin.durante = None
        await _outra_requisicao(registra=True)

    sefin.durante = durante
    assert (await _pedir(cliente, pronto)).status_code == 200
    assert [e.sequencia for e in await _registrados()] == [1]


async def test_falha_atrasada_nao_fala_pela_outra_requisicao(cliente, pronto, sefin) -> None:
    async def durante() -> None:
        sefin.durante = None
        await _outra_requisicao(registra=False)

    sefin.durante, sefin.processa, sefin.erro = durante, False, _erro()
    resposta = await _pedir(cliente, pronto)
    assert resposta.status_code == 409 and resposta.json()["pode_ter_sido_processada"] is True
    assert f"evento_{CONFIRMACAO}_falhou" not in await _passos()


def test_nenhum_xml_da_nfse_e_cortado_ao_gravar() -> None:
    """Prova cortada não é prova: todo `xml_evento` e `xml_autorizado` de `app/nfse` vai inteiro para a coluna `Text`."""
    raiz = Path(__file__).resolve().parents[1] / "app" / "nfse"
    cortes = [
        f"{arquivo.name}: {corte.group(0)}"
        for arquivo in sorted(raiz.rglob("*.py"))
        for corte in re.finditer(
            r'(?:texto_do_xml\([^)]*\)|errors="replace"\)|xml_evento)\[:[^\]]+\]',
            arquivo.read_text(encoding="utf-8"),
        )
    ]
    assert cortes == []
    for coluna in (InvoiceEvent.xml_evento, FiscalDocument.xml_autorizado):
        assert isinstance(coluna.type, Text)
