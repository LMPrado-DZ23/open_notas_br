"""Cancelamento de NFS-e com o pedido confirmado antes da rede (nacional e municipal ABRASF).

O cancelamento só ia ao banco depois da resposta, com a transação aberta durante a espera: o processo que caísse com o
evento já aceito deixava a nota autorizada aqui e cancelada lá fora. PostgreSQL real, autorizador falso, vigia estrito.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app.certificates.cofre import ErroCertificado
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.session import obter_sessionmaker
from app.nfse.abrasf204 import driver as driver_abrasf
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.adapter import RespostaEvento, SefinMockAdapter
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from sqlalchemy import func, select, update

from tests.apoio_emissao_municipal import (
    NUMERO_NFSE,
    QuedaDoProcesso,
    cabecalho,
    cancelamento_ok,
    cancelamento_recusado,
    consulta_ok,
    consulta_sem_nota,
    derrubada,
    emitir,
)
from tests.apoio_evento_nfse import MOTIVOS_SEM_PROVA, evento_xml, sem_prova
from tests.test_integracoes import pronto, tenant
from tests.test_nfse_emissao_municipal import prestador, sem_nacional, transporte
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

__all__ = [
    "_circuitos_limpos",
    "_estrito",
    "prestador",
    "pronto",
    "sem_nacional",
    "tenant",
    "transporte",
]

MOTIVO = "Cliente desistiu do servico antes da execucao"
REGISTRAR = SefinMockAdapter.registrar_evento
CONSULTAR = SefinMockAdapter.consultar_evento


class Sefin:
    """SEFIN falsa com memória entre requisições: o cancelamento recebido fica registrado e a consulta o acha."""

    def __init__(self) -> None:
        self.real = SefinMockAdapter()
        self.envios = 0
        self.consultas = 0
        self.processa = True
        self.devolve: bytes | None = None
        self.erro: BaseException | None = None
        self.erro_da_consulta: ErroSefin | None = None
        self.durante: Callable[[], Any] | None = None
        self.loop = asyncio.get_running_loop()

    def registrar(self, chave: str, pedido: bytes) -> Any:
        self.envios += 1
        resposta = REGISTRAR(self.real, chave, pedido) if self.processa else None
        if self.durante is not None:
            asyncio.run_coroutine_threadsafe(self.durante(), self.loop).result(60)
        if self.erro is not None:
            raise self.erro
        return resposta if self.devolve is None else RespostaEvento(self.devolve)

    def consultar(self, chave: str) -> bytes | None:
        self.consultas += 1
        if self.erro_da_consulta is not None:
            raise self.erro_da_consulta
        return CONSULTAR(self.real, chave, "101101", 1)


@pytest.fixture
async def sefin(monkeypatch) -> Sefin:
    duble = Sefin()
    monkeypatch.setattr(
        SefinMockAdapter, "registrar_evento", lambda _s, c, x, **_k: duble.registrar(c, x)
    )
    monkeypatch.setattr(
        SefinMockAdapter, "consultar_evento", lambda _s, c, _t, _n=1: duble.consultar(c)
    )
    return duble


def _erro(tipo: TipoErroFiscal = TipoErroFiscal.REJEICAO, **campos: Any) -> ErroSefin:
    return ErroSefin(tipo, "a SEFIN respondeu", [MensagemSefin("E1", "motivo")], **campos)


async def _cancelar(cliente, tenant_: dict[str, Any], motivo: str = MOTIVO):
    fatura = await _fatura()
    return await cliente.post(
        f"/v1/emissoes/{fatura.id}/cancelamento",
        json={"c_motivo": "1", "x_motivo": motivo},
        headers=cabecalho(tenant_),
    )


async def _outro_pedido() -> None:
    fatura = await _fatura()
    await _executar(
        InvoiceEvent.__table__.insert().values(
            id=uuid.uuid4(),
            tenant_id=fatura.tenant_id,
            invoice_id=fatura.id,
            tipo="cancelamento_iniciado",
            created_at=func.clock_timestamp(),
        )
    )


async def _recebidos() -> list[str]:
    async with obter_sessionmaker()() as sessao:
        linhas = (await sessao.scalars(select(InvoiceEvent))).all()
    return [e.resposta["xml_recebido"] for e in linhas if "xml_recebido" in (e.resposta or {})]


async def _cancelada_por_outro() -> None:
    await _executar(
        update(Invoice).values(status=StatusFatura.CANCELADA),
        update(FiscalDocument).values(cancelado_em=func.now()),
    )


async def _cancelamentos() -> list[str]:
    return [tipo for tipo in await _trilha() if tipo.startswith("cancelamento")]


class TestNacional:
    @pytest.fixture(autouse=True)
    async def emitida(self, cliente, pronto) -> None:
        assert (await emitir(cliente, pronto, "cancelar-rede-livre")).status_code == 201

    async def test_na_rede_nada_travado_e_o_segundo_pedido_espera(
        self, cliente, pronto, sefin
    ) -> None:
        segundo: list[Any] = []

        async def durante() -> None:
            await _conferir_banco_livre((await _fatura()).id)
            segundo.append(await _cancelar(cliente, pronto))

        sefin.durante = durante
        primeiro = await _cancelar(cliente, pronto)
        assert primeiro.status_code == 200, primeiro.text
        assert segundo[0].status_code == 409, segundo[0].text
        assert segundo[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert (sefin.envios, sefin.consultas) == (1, 0)
        assert await _cancelamentos() == ["cancelamento_iniciado", "cancelamento"]
        assert (await _documentos())[0].cancelado_em is not None

    async def test_queda_depois_de_aceito_a_repeticao_acha_o_evento(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.erro = QuedaDoProcesso()
        await derrubada(_cancelar(cliente, pronto))
        assert (await _fatura()).status is StatusFatura.AUTORIZADA
        sefin.erro = None
        assert (await _cancelar(cliente, pronto)).status_code == 409
        await _vencer()
        achado = await _cancelar(cliente, pronto)
        assert achado.status_code == 200, achado.text
        assert (await _fatura()).status is StatusFatura.CANCELADA
        assert (sefin.envios, sefin.consultas) == (1, 1)

    async def test_queda_antes_de_chegar_duas_repeticoes_enviam_uma_vez(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(_cancelar(cliente, pronto))
        await _vencer()
        sefin.processa, sefin.erro = True, None

        async def demorar() -> None:
            await asyncio.sleep(0.5)

        sefin.durante = demorar
        respostas = await asyncio.gather(*(_cancelar(cliente, pronto) for _ in range(2)))
        assert sorted(r.status_code for r in respostas) == [200, 409]
        assert (sefin.envios, sefin.consultas) == (2, 1)

    @pytest.mark.parametrize("motivo", MOTIVOS_SEM_PROVA)
    @pytest.mark.parametrize("pela_consulta", [False, True])
    async def test_xml_que_nao_prova_o_cancelamento_fica_em_duvida(
        self, pela_consulta, motivo, cliente, pronto, sefin
    ) -> None:
        """Na resposta do envio ou na consulta: a nota segue autorizada, o XML na trilha, a repetição consulta."""
        chave = (await _documentos())[0].chave
        ruim = sem_prova(chave, "101101")[motivo]
        if pela_consulta:
            sefin.erro = QuedaDoProcesso()
            await derrubada(_cancelar(cliente, pronto))
            sefin.erro = None
            await _vencer()
            sefin.real._eventos[(chave, "101101", 1)] = ruim
        else:
            sefin.devolve = ruim
            sefin.erro_da_consulta = _erro(TipoErroFiscal.INDISPONIVEL)
        resposta = await _cancelar(cliente, pronto)
        assert resposta.status_code == 502, resposta.text
        assert resposta.json()["pode_ter_sido_processada"] is True
        assert (await _fatura()).status is StatusFatura.AUTORIZADA
        assert (await _documentos())[0].cancelado_em is None
        assert await _recebidos() == [
            ruim.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
        ]
        sefin.devolve = sefin.erro_da_consulta = None
        sefin.real._eventos[(chave, "101101", 1)] = evento_xml(chave)
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert (await _fatura()).status is StatusFatura.CANCELADA and sefin.envios == 1

    async def test_xml_grande_e_gravado_inteiro(self, cliente, pronto, sefin) -> None:
        sefin.devolve = evento_xml((await _documentos())[0].chave, extra="x" * 60_000)
        assert (await _cancelar(cliente, pronto)).status_code == 200
        async with obter_sessionmaker()() as sessao:
            gravado = await sessao.scalar(
                select(InvoiceEvent.xml_evento).where(InvoiceEvent.tipo == "cancelamento")
            )
        assert gravado.encode() == sefin.devolve

    async def test_consulta_sem_resposta_nao_reenvia(self, cliente, pronto, sefin) -> None:
        sefin.erro = QuedaDoProcesso()
        await derrubada(_cancelar(cliente, pronto))
        await _vencer()
        sefin.erro, sefin.erro_da_consulta = None, _erro(TipoErroFiscal.INDISPONIVEL)
        for _ in range(2):  # encerrado em dúvida: não espera a reserva, e consulta de novo
            resposta = await _cancelar(cliente, pronto)
            assert resposta.status_code == 502 and "nada foi reenviado" in resposta.text
        assert (sefin.envios, sefin.consultas) == (1, 2)
        sefin.erro_da_consulta = None
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert sefin.envios == 1

    @pytest.mark.parametrize("status", [500, 503, 504])
    async def test_resposta_sem_veredito_e_consultada(self, status, cliente, pronto, sefin) -> None:
        sefin.erro = _erro(TipoErroFiscal.INDISPONIVEL, http_status=status)
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert sefin.consultas == 1 and (await _fatura()).status is StatusFatura.CANCELADA

    async def test_recusa_conhecida_nao_consulta_e_o_proximo_envia_direto(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = False, _erro()
        assert (await _cancelar(cliente, pronto)).status_code == 502
        sefin.processa, sefin.erro = True, None
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert (sefin.envios, sefin.consultas) == (2, 0)

    async def test_recusa_depois_de_duvida_e_conferida(self, cliente, pronto, sefin) -> None:
        """O primeiro pedido chegou depois da consulta: a recusa do segundo é a de evento que já existe."""
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(_cancelar(cliente, pronto))
        await _vencer()
        sefin.processa, sefin.erro = True, _erro()
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert (sefin.envios, sefin.consultas) == (2, 2)

    async def test_recusa_depois_de_duvida_sem_evento_e_recusa(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(_cancelar(cliente, pronto))
        await _vencer()
        sefin.erro = _erro()
        resposta = await _cancelar(cliente, pronto)
        assert resposta.status_code == 502 and "rejeicao" in resposta.text

    @pytest.mark.parametrize("erro", [None, _erro()], ids=["aceito", "recusado"])
    async def test_cancelada_por_outra_requisicao_no_meio(
        self, erro, cliente, pronto, sefin
    ) -> None:
        sefin.durante, sefin.erro = _cancelada_por_outro, erro
        assert (await _cancelar(cliente, pronto)).status_code == 200
        assert await _cancelamentos() == ["cancelamento_iniciado"], "nada gravado por cima"

    @pytest.mark.parametrize(
        ("erro", "status", "fatura"),
        [(None, 200, StatusFatura.CANCELADA), (_erro(), 409, StatusFatura.AUTORIZADA)],
        ids=["aceito", "recusado"],
    )
    async def test_quem_perdeu_o_pedido_so_grava_a_prova(
        self, erro, status, fatura, cliente, pronto, sefin
    ) -> None:
        sefin.durante, sefin.erro = _outro_pedido, erro
        assert (await _cancelar(cliente, pronto)).status_code == status
        assert (await _fatura()).status is fatura
        assert "cancelamento_falhou" not in await _trilha()

    async def test_cancelada_por_outra_enquanto_assinava(
        self, cliente, pronto, sefin, monkeypatch
    ) -> None:
        from app.nfse import cancelamento

        original = cancelamento.certificados.abrir_para_uso

        async def abrir(*args: Any, **kwargs: Any) -> Any:
            await _cancelada_por_outro()
            return await original(*args, **kwargs)

        monkeypatch.setattr(cancelamento.certificados, "abrir_para_uso", abrir)
        assert (await _cancelar(cliente, pronto)).status_code == 409
        assert sefin.envios == 0


class TestMunicipal:
    @pytest.fixture(autouse=True)
    async def emitida(self, cliente, prestador, transporte) -> None:
        assert (await emitir(cliente, prestador, "mun-cancelar-livre")).status_code == 201
        transporte.envios.clear()

    async def test_na_rede_nada_travado_e_o_segundo_pedido_espera(
        self, cliente, prestador, transporte
    ) -> None:
        segundo: list[Any] = []

        async def durante() -> None:
            await _conferir_banco_livre((await _fatura()).id)
            segundo.append(await _cancelar(cliente, prestador))

        transporte.segurar("CancelarNfse", durante)
        assert (await _cancelar(cliente, prestador)).status_code == 200
        assert segundo[0].status_code == 409, segundo[0].text
        assert transporte.operacoes() == ["CancelarNfse"]

    async def _cair(self, cliente, prestador, transporte) -> None:
        transporte.respostas["CancelarNfse"] = [QuedaDoProcesso()]
        await derrubada(_cancelar(cliente, prestador))
        await _vencer()
        transporte.respostas["CancelarNfse"] = [cancelamento_ok()]

    async def test_queda_depois_de_aceito_a_consulta_por_rps_prova(
        self, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]
        assert (await _cancelar(cliente, prestador)).status_code == 200
        assert transporte.operacoes() == ["CancelarNfse", "ConsultarNfsePorRps"]
        assert (await _fatura()).status is StatusFatura.CANCELADA

    async def test_queda_antes_de_chegar_a_nota_ativa_libera_um_envio(
        self, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        transporte.segurar("CancelarNfse", lambda: asyncio.sleep(0.5))
        respostas = await asyncio.gather(*(_cancelar(cliente, prestador) for _ in range(2)))
        assert sorted(r.status_code for r in respostas) == [200, 409]
        assert transporte.operacoes() == ["CancelarNfse", "ConsultarNfsePorRps", "CancelarNfse"]

    @pytest.mark.parametrize(
        "consulta", [consulta_sem_nota(), ErroTransporteAbrasf("caiu")], ids=["sem-nota", "queda"]
    )
    async def test_consulta_que_nao_mostra_a_nota_nao_reenvia(
        self, consulta, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta]
        resposta = await _cancelar(cliente, prestador)
        assert resposta.status_code == 502 and "nada foi reenviado" in resposta.text
        assert transporte.operacoes() == ["CancelarNfse", "ConsultarNfsePorRps"]

    @pytest.mark.parametrize("de_quem", ["outra-nota", "cancelamento-de-outra"])
    @pytest.mark.parametrize("pela_consulta", [False, True])
    async def test_cancelamento_de_outra_nota_nao_prova_o_desta(
        self, pela_consulta, de_quem, cliente, prestador, transporte
    ) -> None:
        """O município confirma outro número: a nota segue autorizada, em dúvida, e a repetição consulta de novo."""
        outro = f"Numero&gt;{int(NUMERO_NFSE) + 1}&lt;".encode()
        certo = f"Numero&gt;{NUMERO_NFSE}&lt;".encode()
        if de_quem == "outra-nota":
            consulta = consulta_ok(str(int(NUMERO_NFSE) + 1), cancelada=True)
        else:  # a nota é esta; o `NfseCancelamento` dentro dela é o de outra
            cabeca, marca, cauda = consulta_ok(cancelada=True).partition(b"NfseCancelamento versao")
            assert marca and certo in cauda, "o retorno mudou de forma"
            consulta = cabeca + marca + cauda.replace(certo, outro, 1)
        if pela_consulta:
            await self._cair(cliente, prestador, transporte)
        else:
            transporte.respostas["CancelarNfse"] = [cancelamento_ok().replace(certo, outro)]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta]
        resposta = await _cancelar(cliente, prestador)
        assert resposta.status_code == 502 and "ambiguo" in resposta.text, resposta.text
        assert transporte.operacoes() == ["CancelarNfse", "ConsultarNfsePorRps"]
        assert (await _fatura()).status is StatusFatura.AUTORIZADA
        assert len(await _recebidos()) == (0 if pela_consulta else 1)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]
        assert (await _cancelar(cliente, prestador)).status_code == 200
        assert transporte.operacoes().count("CancelarNfse") == 1

    async def test_retorno_grande_e_gravado_inteiro(self, cliente, prestador, transporte) -> None:
        enchimento = b"&lt;!--" + b"x" * 60_000 + b"--&gt;&lt;RetCancelamento&gt;"
        transporte.respostas["CancelarNfse"] = [
            cancelamento_ok().replace(b"&lt;RetCancelamento&gt;", enchimento)
        ]
        assert (await _cancelar(cliente, prestador)).status_code == 200
        async with obter_sessionmaker()() as sessao:
            gravado = await sessao.scalar(
                select(InvoiceEvent.xml_evento).where(InvoiceEvent.tipo == "cancelamento")
            )
        assert len(gravado) > 60_000 and gravado.rstrip().endswith("CancelarNfseResposta>")

    @pytest.mark.parametrize(
        ("depois", "status", "tipo"),
        [
            (consulta_ok(cancelada=True), 200, ""),
            (consulta_ok(), 502, "rejeicao"),
            (consulta_sem_nota(), 502, "ambiguo"),
        ],
        ids=["cancelada", "ativa", "sem-nota"],
    )
    async def test_recusa_depois_de_duvida_e_conferida(
        self, depois, status, tipo, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte)
        transporte.respostas["CancelarNfse"] = [cancelamento_recusado()]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(), depois]
        resposta = await _cancelar(cliente, prestador)
        assert resposta.status_code == status and tipo in resposta.text

    @pytest.mark.parametrize("depois_da_queda", [False, True])
    async def test_a1_que_nao_abre_nao_prende_e_nao_apaga_a_duvida(
        self, depois_da_queda, cliente, prestador, transporte
    ) -> None:
        if depois_da_queda:
            await self._cair(cliente, prestador, transporte)
            transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        transporte.envios.clear()
        transporte.respostas["CancelarNfse"] = [ErroCertificado("não carregou")]
        assert 400 <= (await _cancelar(cliente, prestador)).status_code < 500
        transporte.respostas["CancelarNfse"] = [cancelamento_ok()]
        assert (await _cancelar(cliente, prestador)).status_code == 200
        consulta = ["ConsultarNfsePorRps"] if depois_da_queda else []
        assert transporte.operacoes() == [*consulta, "CancelarNfse", *consulta, "CancelarNfse"]

    async def test_a1_que_nao_abre_nao_mexe_no_pedido_de_outra(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.segurar("CancelarNfse", _outro_pedido)
        transporte.respostas["CancelarNfse"] = [ErroCertificado("não carregou")]
        await _cancelar(cliente, prestador)
        assert "cancelamento_falhou" not in await _trilha()

    async def test_cancelada_por_outra_requisicao_no_meio(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.segurar("CancelarNfse", _cancelada_por_outro)
        assert (await _cancelar(cliente, prestador)).status_code == 200
        assert await _cancelamentos() == ["cancelamento_iniciado"]

    async def test_quem_perdeu_o_pedido_nao_grava_a_recusa(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.segurar("CancelarNfse", _outro_pedido)
        transporte.respostas["CancelarNfse"] = [cancelamento_recusado()]
        assert (await _cancelar(cliente, prestador)).status_code == 409
        assert "cancelamento_falhou" not in await _trilha()

    async def test_falha_ao_assinar_e_local(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        def recusa(*_a: Any, **_k: Any) -> Any:
            raise ErroAssinaturaAbrasf("sem chave")

        monkeypatch.setattr(driver_abrasf.assinatura, "assinar", recusa)
        assert (await _cancelar(cliente, prestador)).status_code == 409
        assert transporte.envios == [] and await _cancelamentos() == ["cancelamento_falhou"]

    async def test_cancelada_por_outra_enquanto_assinava(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        from app.nfse import emissao_municipal

        original = emissao_municipal.certificados.abrir_para_uso

        async def abrir(*args: Any, **kwargs: Any) -> Any:
            await _cancelada_por_outro()
            return await original(*args, **kwargs)

        monkeypatch.setattr(emissao_municipal.certificados, "abrir_para_uso", abrir)
        assert (await _cancelar(cliente, prestador)).status_code == 409
        assert transporte.envios == []
