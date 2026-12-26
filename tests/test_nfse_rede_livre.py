"""Emissão de NFS-e com a intenção confirmada antes da rede (nacional e municipal ABRASF).

A fatura, o número da DPS (ou do RPS) e o documento assinado só iam ao banco depois da resposta: o processo que caísse
com a nota já autorizada não deixava registro local dela. Aqui se prova, com PostgreSQL real e autorizador falso:

- nada travado no ponto da rede (o vigia de `tests/rede_sem_trava.py`, sempre no modo estrito neste arquivo);
- queda logo depois da autorização: o registro existe, e a repetição, o varredor, o lote e a integração acham a nota
  sem emitir outra;
- repetição com a tentativa em voo é 409; vencida, consulta e só reenvia o mesmo documento que o autorizador afirma não
  conhecer;
- desfecho gravado por outra requisição não é sobrescrito.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.ops import BatchJob
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse import emissao_municipal
from app.nfse import servico as emissao_service
from app.nfse.abrasf204 import driver as driver_abrasf
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.soap import Operacao
from app.nfse.adapter import SefinMockAdapter, SefinNacionalClient
from app.nfse.drivers import CategoriaErro
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from app.worker import main as worker
from sqlalchemy import func, null, select, text, update

from tests.apoio_abrasf204 import (
    IBGE_FICTICIO,
    URL_FICTICIA,
    envelope_soap,
    lista_erros,
    resposta,
    rps_exemplo,
)
from tests.apoio_emissao_municipal import (
    CHAVE as CHAVE_MUNICIPAL,
)
from tests.apoio_emissao_municipal import (
    QuedaDoProcesso,
    cabecalho,
    consulta_ok,
    consulta_sem_nota,
    derrubada,
    emitir,
    gerar_ok,
    gerar_recusado,
)
from tests.rede_sem_trava import TRAVAS_ADVISORY_DO_BANCO
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_integracoes import PEDIDO, pronto, tenant
from tests.test_lotes import csv_de
from tests.test_nfse_emissao_municipal import prestador, sem_nacional, transporte
from tests.test_vendas import REGRA_NFSE, _pagar, _registrar, _regras, venda

__all__ = ["prestador", "pronto", "sem_nacional", "tenant", "transporte"]


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    """Estrito sempre: aviso do vigia (linha ou advisory travada na rede) também falha."""
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


class Sefin:
    """SEFIN falsa com memória entre requisições: a DPS recebida vira nota, e a consulta a acha."""

    def __init__(self) -> None:
        self.real = SefinMockAdapter()
        self.enviadas: list[bytes] = []
        self.consultas = 0
        self.processa = True
        #: Levantado depois de processar (ou não) a DPS.
        self.erro: BaseException | None = None
        self.erro_da_consulta: ErroSefin | None = None
        self.durante: Callable[[], Any] | None = None
        self.loop = asyncio.get_running_loop()

    def emitir(self, dps: bytes) -> Any:
        self.enviadas.append(dps)
        recebida = EMITIR(self.real, dps) if self.processa else None
        if self.durante is not None:
            asyncio.run_coroutine_threadsafe(self.durante(), self.loop).result(60)
        if self.erro is not None:
            raise self.erro
        return recebida

    def consultar_dps(self, id_dps: str) -> str | None:
        self.consultas += 1
        if self.erro_da_consulta is not None:
            raise self.erro_da_consulta
        return CONSULTAR_DPS(self.real, id_dps)


EMITIR = SefinMockAdapter.emitir
CONSULTAR_DPS = SefinMockAdapter.consultar_dps
CONSULTAR_NFSE = SefinMockAdapter.consultar_nfse


@pytest.fixture
async def sefin(monkeypatch) -> Sefin:
    duble = Sefin()
    monkeypatch.setattr(SefinMockAdapter, "emitir", lambda _s, dps: duble.emitir(dps))
    monkeypatch.setattr(SefinMockAdapter, "consultar_dps", lambda _s, i: duble.consultar_dps(i))
    monkeypatch.setattr(
        SefinMockAdapter, "consultar_nfse", lambda _s, c: CONSULTAR_NFSE(duble.real, c)
    )
    return duble


def _rejeicao(codigo: str = "E0001", descricao: str = "recusada") -> ErroSefin:
    return ErroSefin(
        TipoErroFiscal.REJEICAO, "a SEFIN recusou a DPS", [MensagemSefin(codigo, descricao)]
    )


async def _fatura(**filtro: Any) -> Invoice:
    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(Invoice).filter_by(**filtro))).one()


async def _documentos() -> list[FiscalDocument]:
    async with obter_sessionmaker()() as sessao:
        return list(await sessao.scalars(select(FiscalDocument)))


async def _trilha() -> list[str]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(select(InvoiceEvent.tipo).order_by(InvoiceEvent.created_at))
        )


async def _proximo_numero() -> int:
    async with obter_sessionmaker()() as sessao:
        return int(await sessao.scalar(select(TenantFiscalConfig.proximo_numero_dps)) or 0)


async def _executar(*comandos: Any) -> None:
    async with obter_sessionmaker()() as sessao:
        for comando in comandos:
            await sessao.execute(comando)
        await sessao.commit()


async def _vencer(minutos: int = 11) -> None:
    """O relógio passou: a tentativa e a fatura ficam `minutos` mais velhas."""
    atras = timedelta(minutes=minutos)
    await _executar(
        update(InvoiceEvent).values(created_at=InvoiceEvent.created_at - atras),
        update(Invoice).values(updated_at=Invoice.updated_at - atras),
    )


async def _outra_tentativa() -> None:
    """Outra requisição retomou a fatura: o último envio não é mais o desta."""
    async with obter_sessionmaker()() as sessao:
        fatura = (await sessao.scalars(select(Invoice))).one()
        sessao.add(
            InvoiceEvent(
                tenant_id=fatura.tenant_id,
                invoice_id=fatura.id,
                tipo="envio_iniciado",
                requisicao={"id_dps": "da-outra"},
                created_at=func.clock_timestamp(),
            )
        )
        await sessao.commit()


async def _conferir_banco_livre(invoice_id: uuid.UUID) -> None:
    async with obter_sessionmaker()() as sessao:
        for modelo, filtro in (
            (Invoice, Invoice.id == invoice_id),
            (TenantFiscalConfig, TenantFiscalConfig.id.is_not(None)),
        ):
            await sessao.execute(select(modelo.id).where(filtro).with_for_update(nowait=True))
        travas = TRAVAS_ADVISORY_DO_BANCO
        assert await sessao.scalar(text(travas)) == 0


# ---------------------------------------------------------------- nacional, pela rota


class TestNacional:
    async def test_na_rede_nada_travado_tudo_confirmado_e_a_repeticao_espera(
        self, cliente, pronto, sefin
    ) -> None:
        visto: dict[str, Any] = {}

        async def durante() -> None:
            fatura = await _fatura()
            visto["status"] = fatura.status
            visto["numero"] = await _proximo_numero()
            await _conferir_banco_livre(fatura.id)
            visto["repetida"] = await emitir(cliente, pronto, "rede-livre-1")
            visto["divergente"] = await emitir(cliente, pronto, "rede-livre-1", valor="9.00")

        sefin.durante = durante
        primeira = await emitir(cliente, pronto, "rede-livre-1")
        assert primeira.status_code == 201, primeira.text
        assert (visto["status"], visto["numero"]) == (StatusFatura.PROCESSANDO, 2)
        assert visto["repetida"].status_code == 409, visto["repetida"].text
        assert visto["repetida"].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert visto["divergente"].status_code == 409
        assert "codigo" not in visto["divergente"].json() or (
            visto["divergente"].json()["codigo"] != "IDEMPOTENCIA_EM_ANDAMENTO"
        )
        assert len(sefin.enviadas) == 1 and len(await _documentos()) == 1
        assert await _trilha() == ["envio_iniciado", "autorizada"]
        assert sefin.consultas == 0

    async def test_queda_depois_da_autorizacao_a_repeticao_acha_a_nota(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.erro = QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "queda-depois-1"))
        assert (await _fatura()).status is StatusFatura.PROCESSANDO
        assert await _proximo_numero() == 2

        sefin.erro = None
        assert (await emitir(cliente, pronto, "queda-depois-1")).status_code == 409
        assert sefin.consultas == 0
        await _vencer()
        achada = await emitir(cliente, pronto, "queda-depois-1")
        assert achada.status_code == 200, achada.text
        assert achada.json()["ja_existia"] is True
        assert achada.json()["status"] == StatusFatura.AUTORIZADA.value
        [documento] = await _documentos()
        assert documento.chave == achada.json()["chave"]
        assert documento.xml_assinado == sefin.enviadas[0].decode()
        assert len(sefin.enviadas) == 1 and await _proximo_numero() == 2

    async def test_queda_depois_da_autorizacao_o_varredor_acha_a_nota(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.erro = QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "queda-varredor"))
        assert (await worker.reconciliar_emissao_pendentes({}))["concluidas"] == 0
        assert sefin.consultas == 0, "tentativa vigente não é do varredor"
        await _vencer(16)
        assert (await worker.reconciliar_emissao_pendentes({}))["concluidas"] == 1
        assert len(sefin.enviadas) == 1
        assert (await _fatura()).status is StatusFatura.AUTORIZADA

    async def test_queda_antes_de_chegar_duas_repeticoes_reenviam_a_mesma_dps_uma_vez(
        self, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "queda-antes-1"))
        await _vencer()
        sefin.processa, sefin.erro = True, None

        async def demorar() -> None:
            await asyncio.sleep(0.5)

        sefin.durante = demorar
        respostas = await asyncio.gather(
            *(emitir(cliente, pronto, "queda-antes-1") for _ in range(2))
        )
        assert sorted(r.status_code for r in respostas) == [200, 409]
        assert len(sefin.enviadas) == 2 and sefin.enviadas[0] == sefin.enviadas[1]
        assert sefin.consultas == 1 and await _proximo_numero() == 2
        assert len(await _documentos()) == 1

    async def test_retomada_renova_a_idade_e_o_varredor_nao_a_toca(
        self, cliente, pronto, sefin
    ) -> None:
        """Fatura com mais de 15 minutos retomada agora: o varredor não pode perguntar por ela no meio do envio."""
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "retomada-idade"))
        await _vencer(20)
        sefin.processa, sefin.erro = True, None
        concluidas: list[int] = []

        async def varrer() -> None:
            concluidas.append((await worker.reconciliar_emissao_pendentes({}))["concluidas"])

        sefin.durante = varrer
        assert (await emitir(cliente, pronto, "retomada-idade")).status_code == 200
        assert concluidas == [0] and sefin.consultas == 1

    async def test_consulta_sem_desfecho_nao_reenvia(self, cliente, pronto, sefin) -> None:
        sefin.erro = QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "sem-desfecho-1"))
        await _vencer()
        sefin.erro = None
        sefin.erro_da_consulta = ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora do ar")
        resposta = await emitir(cliente, pronto, "sem-desfecho-1")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.PROCESSANDO.value
        assert len(sefin.enviadas) == 1
        assert await _trilha() == ["envio_iniciado", "envio_iniciado", "timeout_ambiguo"]
        # Tentativa encerrada e recente: a repetição só mostra o estado.
        consultas = sefin.consultas
        assert (await emitir(cliente, pronto, "sem-desfecho-1")).status_code == 200
        assert sefin.consultas == consultas

    @pytest.mark.parametrize(
        ("erro", "status_http", "fatura"),
        [
            (_rejeicao(), 502, StatusFatura.REJEITADA),
            (_rejeicao("E0014", "DPS já existe"), 200, StatusFatura.PROCESSANDO),
        ],
        ids=["recusada", "duplicada"],
    )
    async def test_recusa_do_reenvio_e_conferida(
        self, erro, status_http, fatura, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "reenvio-recusado"))
        await _vencer()
        sefin.erro = erro
        resposta = await emitir(cliente, pronto, "reenvio-recusado")
        assert resposta.status_code == status_http, resposta.text
        assert (await _fatura()).status is fatura
        assert sefin.consultas == 2, "antes do reenvio e depois da recusa"

    async def test_reenvio_recusado_com_a_nota_gerada_pela_primeira(
        self, cliente, pronto, sefin
    ) -> None:
        """A primeira DPS chegou atrasada, depois da consulta: a recusa da segunda esconde a nota."""
        sefin.processa, sefin.erro = False, QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "reenvio-atrasado"))
        await _vencer()
        sefin.processa, sefin.erro = True, _rejeicao("E0014", "DPS já existe")
        resposta = await emitir(cliente, pronto, "reenvio-atrasado")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value

    @pytest.mark.parametrize(
        "erro",
        [
            ErroSefin(TipoErroFiscal.INDISPONIVEL, "gateway", http_status=503),
            ErroSefin(TipoErroFiscal.INDISPONIVEL, "gateway", http_status=504),
            ErroSefin(TipoErroFiscal.RESPOSTA_INVALIDA, "sem o XML"),
        ],
        ids=["503", "504", "sem-xml"],
    )
    @pytest.mark.parametrize("processa", [True, False])
    async def test_resposta_que_nao_diz_o_que_houve_e_consultada(
        self, erro, processa, cliente, pronto, sefin
    ) -> None:
        sefin.processa, sefin.erro = processa, erro
        resposta = await emitir(cliente, pronto, "sem-veredito-1")
        assert sefin.consultas == 1
        if processa:
            assert resposta.status_code == 201, resposta.text
            return
        assert resposta.status_code == 502
        assert "pode_ter_sido_processada" in resposta.text
        assert (await _fatura()).status is StatusFatura.PROCESSANDO

    async def test_recusa_por_limite_nao_e_duvida(self, cliente, pronto, sefin) -> None:
        sefin.erro = ErroSefin(TipoErroFiscal.INDISPONIVEL, "limite", http_status=429)
        assert (await emitir(cliente, pronto, "sobrecarga-1")).status_code == 502
        assert sefin.consultas == 0 and (await _fatura()).status is StatusFatura.ERRO

    @pytest.mark.parametrize("erro", [None, _rejeicao()], ids=["autorizada", "recusada"])
    async def test_reconciliada_durante_o_envio_nao_grava_segundo_documento(
        self, erro, cliente, pronto, sefin
    ) -> None:
        async def reconciliar() -> None:
            fatura = await _fatura()
            resposta = await cliente.post(
                f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(pronto)
            )
            assert resposta.status_code == 200, resposta.text

        sefin.durante, sefin.erro = reconciliar, erro
        resposta = await emitir(cliente, pronto, "atrasada-1")
        assert resposta.status_code == 201, resposta.text
        assert len(await _documentos()) == 1
        assert (await _fatura()).status is StatusFatura.AUTORIZADA

    @pytest.mark.parametrize(
        ("erro", "status_http"), [(_rejeicao(), 409), (None, 201)], ids=["recusa", "nota"]
    )
    async def test_quem_perdeu_a_tentativa_so_grava_a_nota(
        self, erro, status_http, cliente, pronto, sefin
    ) -> None:
        sefin.durante, sefin.erro = _outra_tentativa, erro
        resposta = await emitir(cliente, pronto, "perdeu-1")
        assert resposta.status_code == status_http, resposta.text
        esperado = StatusFatura.PROCESSANDO if erro else StatusFatura.AUTORIZADA
        assert (await _fatura()).status is esperado

    async def test_circuito_aberto_nao_grava_nada(self, cliente, pronto, sefin) -> None:
        circuito = registro_padrao.obter("sefaz:NACIONAL:homologacao:nfse:autorizacao")
        for _ in range(circuito.limite_falhas):
            circuito.registrar_falha()
        assert (await emitir(cliente, pronto, "circuito-1")).status_code >= 500
        async with obter_sessionmaker()() as sessao:
            assert await sessao.scalar(select(func.count()).select_from(Invoice)) == 0
        assert await _proximo_numero() == 1 and sefin.enviadas == []
        registro_padrao.resetar()
        assert (await emitir(cliente, pronto, "circuito-1")).status_code == 201

    async def test_venda_interrompida_guarda_a_venda_e_nao_emite_de_novo(
        self, cliente, pronto, sefin
    ) -> None:
        cab = cabecalho(pronto)
        await _regras(cliente, cab, REGRA_NFSE)
        config = {
            "municipio_ibge": "5200258",
            "uf": "GO",
            "codigo_tributacao_nacional": "010701",
            "regime_inicio": "2020-01-01",
            "simples_nacional": True,
            "regime_tributario": 1,
        }
        configurado = await cliente.put("/v1/me/config-fiscal", json=config, headers=cab)
        assert configurado.status_code == 200, configurado.text
        pedido = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        registrada = await _registrar(cliente, cab, pedido)
        assert registrada.status_code == 201, registrada.text
        assert registrada.json()["estado"] == "aguardando_gatilho", registrada.text
        sefin.erro = QuedaDoProcesso()
        await derrubada(_pagar(cliente, cab, pedido["referencia"]))
        sefin.erro = None
        repetida = await _pagar(cliente, cab, pedido["referencia"])
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["documento"]["estado"] == StatusFatura.PROCESSANDO.value
        assert len(sefin.enviadas) == 1


# ---------------------------------------------------------------- retomada pelo serviço


async def _pelo_servico(sefin: Sefin | None, **campos: Any) -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        fatura = (await sessao.scalars(select(Invoice))).one()
        dono = await sessao.get(Tenant, fatura.tenant_id)
        assert dono is not None
        adapter = None if sefin is None else SefinMockAdapter()
        try:
            return await emissao_service.emitir(sessao, dono, fatura, adapter=adapter, **campos)
        finally:
            await sessao.commit()


class TestRetomada:
    @pytest.fixture
    async def caida(self, cliente, pronto, sefin) -> Sefin:
        sefin.erro = QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, "retomada-1"))
        sefin.erro = None
        await _vencer()
        return sefin

    @pytest.mark.parametrize("gravado", [null(), {}], ids=["nulo", "vazio"])
    async def test_sem_identificador_nada_e_enviado(self, gravado, caida) -> None:
        await _executar(update(InvoiceEvent).values(requisicao=gravado))
        with pytest.raises(emissao_service.ErroDeEmissao, match="nada foi enviado"):
            await _pelo_servico(caida)
        assert len(caida.enviadas) == 1

    @pytest.mark.parametrize("versao", ["9.99", {"x": 1}])
    async def test_versao_desconhecida_nada_e_enviado(self, versao, caida) -> None:
        await _executar(
            update(InvoiceEvent).values(requisicao={"id_dps": "X", "versao_leiaute": versao})
        )
        with pytest.raises(emissao_service.ErroDeEmissao, match="não é conhecida"):
            await _pelo_servico(caida)

    async def test_sem_o_xml_guardado_consulta_e_nao_reenvia(self, caida) -> None:
        caida.real = SefinMockAdapter()  # a SEFIN não conhece a DPS
        await _executar(update(InvoiceEvent).values(xml_evento=None))
        with pytest.raises(ErroSefin, match="nada foi reenviado"):
            await _pelo_servico(caida)
        assert len(caida.enviadas) == 1 and caida.consultas == 1

    @pytest.mark.parametrize("como", ["autorizada", "retomada"])
    async def test_outra_requisicao_resolve_antes_da_trava(
        self, como, caida, monkeypatch, cliente, pronto
    ) -> None:
        original = emissao_service._cliente_da_reconciliacao

        async def intercalar(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(emissao_service, "_cliente_da_reconciliacao", original)
            if como == "autorizada":
                await worker.reconciliar_emissao_pendentes({})
                await _pelo_servico(caida)
            else:
                await _outra_tentativa()
            return await original(*args, **kwargs)

        monkeypatch.setattr(emissao_service, "_cliente_da_reconciliacao", intercalar)
        if como == "autorizada":
            assert (await _pelo_servico(caida)).chave
            assert len(await _documentos()) == 1
        else:
            with pytest.raises(ErroDeCliente, match="outra requisição"):
                await _pelo_servico(caida)
        assert len(caida.enviadas) == 1

    @pytest.mark.parametrize("como", ["autorizada", "retomada"])
    async def test_outra_requisicao_resolve_durante_a_consulta(
        self, como, caida, monkeypatch
    ) -> None:
        caida.erro_da_consulta = ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora do ar")
        original = emissao_service._consultar_e_concluir

        async def intercalar(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(emissao_service, "_consultar_e_concluir", original)
            saida = await original(*args, **kwargs)
            if como == "autorizada":
                caida.erro_da_consulta = None
                fatura = await _fatura()
                async with obter_sessionmaker()() as sessao:
                    dono = await sessao.get(Tenant, fatura.tenant_id)
                    await emissao_service.reconciliar_emissao(
                        sessao, tenant=dono, invoice_id=fatura.id, adapter=SefinMockAdapter()
                    )
                    await sessao.commit()
            else:
                await _outra_tentativa()
            return saida

        monkeypatch.setattr(emissao_service, "_consultar_e_concluir", intercalar)
        if como == "autorizada":
            assert (await _pelo_servico(caida)).chave
        else:
            with pytest.raises(ErroDeCliente, match="outra requisição"):
                await _pelo_servico(caida)

    async def test_cliente_real_abre_uma_vez_e_e_fechado(
        self, caida, monkeypatch, cliente_real_com_rede_trocada
    ) -> None:
        """Sem dublê injetado e com o adaptador real configurado, o serviço monta o cliente da SEFIN, o reaproveita no
        reenvio e o fecha."""
        caida.real = SefinMockAdapter()
        fechados: list[bool] = []
        monkeypatch.setattr(SefinNacionalClient, "emitir", lambda _s, dps: caida.emitir(dps))
        monkeypatch.setattr(
            SefinNacionalClient, "consultar_dps", lambda _s, i: caida.consultar_dps(i)
        )
        original = SefinNacionalClient.fechar

        def fechar(self: SefinNacionalClient) -> None:
            fechados.append(True)
            original(self)

        monkeypatch.setattr(SefinNacionalClient, "fechar", fechar)
        real = Settings(environment="test", nfse_adapter="sefin")
        assert (await _pelo_servico(None, settings=real)).chave
        assert len(caida.enviadas) == 2 and fechados == [True]


# ---------------------------------------------------------------- varredor


async def test_varredor_gira_a_fila_e_sobrevive_a_falhas(cliente, pronto, sefin) -> None:
    """Com limite 1, a fatura sem desfecho não ocupa todas as rodadas; falha numa não derruba as outras."""
    for numero in (1, 2, 3):
        sefin.processa, sefin.erro = numero == 3, QuedaDoProcesso()
        await derrubada(emitir(cliente, pronto, f"fila-gira-{numero}"))
        await _vencer(1)
    await _executar(
        update(InvoiceEvent)
        .where(
            InvoiceEvent.invoice_id
            == select(Invoice.id).where(Invoice.idempotency_key == "fila-gira-1").scalar_subquery()
        )
        .values(requisicao=None)
    )
    await _vencer(20)
    async with obter_sessionmaker()() as sessao:

        async def varrer(limite: int) -> list[Any]:
            return await emissao_service.reconciliar_pendentes(
                sessao, adapter=SefinMockAdapter(), limite=limite
            )

        assert await varrer(1) == []  # sem identificador: falha e vai para o fim
        assert await varrer(2) != []
        assert await varrer(5) == []
    assert (await _fatura(idempotency_key="fila-gira-3")).status is StatusFatura.AUTORIZADA


async def test_varredor_nao_envelhece_a_fatura_que_outro_mexeu(
    cliente, pronto, sefin, monkeypatch
) -> None:
    sefin.processa, sefin.erro = False, QuedaDoProcesso()
    await derrubada(emitir(cliente, pronto, "fila-mexida"))
    await _vencer(20)
    agora = datetime.now(UTC)
    sefin.durante = None

    async def mexer(*_a: Any, **_k: Any) -> Any:
        await _executar(update(Invoice).values(updated_at=agora))
        return SimpleNamespace(status=StatusFatura.PROCESSANDO)

    monkeypatch.setattr(emissao_service, "reconciliar_emissao", mexer)
    async with obter_sessionmaker()() as sessao:
        await emissao_service.reconciliar_pendentes(sessao, adapter=SefinMockAdapter())
    assert (await _fatura()).updated_at == agora


# ---------------------------------------------------------------- integração e lote


async def _integrar(cliente, tenant_: dict[str, Any]):
    return await cliente.post(
        "/v1/integracoes/dz23/vendas", json=PEDIDO, headers=cabecalho(tenant_)
    )


async def test_integracao_interrompida_acha_a_nota(cliente, pronto, sefin) -> None:
    sefin.erro = QuedaDoProcesso()
    await derrubada(_integrar(cliente, pronto))
    sefin.erro = None
    cedo = await _integrar(cliente, pronto)
    assert cedo.status_code == 409 and cedo.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    await _vencer()
    achada = await _integrar(cliente, pronto)
    assert achada.status_code == 200, achada.text
    assert achada.json()["ja_existia"] is True and achada.json()["chave"]
    assert len(sefin.enviadas) == 1


async def test_integracao_recusada_fica_gravada_e_o_evento_emite_de_novo(
    cliente, pronto, sefin
) -> None:
    sefin.erro = _rejeicao()
    assert (await _integrar(cliente, pronto)).status_code == 422
    assert (await _fatura()).status is StatusFatura.REJEITADA
    sefin.erro = None
    nova = await _integrar(cliente, pronto)
    assert nova.status_code == 201, nova.text
    assert nova.json()["ja_existia"] is False
    assert await _proximo_numero() == 3 and len(await _documentos()) == 1


async def test_reconciliacao_usa_a_ultima_dps_da_fatura(cliente, pronto, sefin) -> None:
    """Recusada e emitida de novo, a fatura tem duas DPS: a consulta é a da segunda."""
    sefin.processa, sefin.erro = False, _rejeicao()
    await _integrar(cliente, pronto)
    sefin.processa, sefin.erro = True, QuedaDoProcesso()
    await derrubada(_integrar(cliente, pronto))
    sefin.erro = None
    resposta = await cliente.post(
        f"/v1/emissoes/{(await _fatura()).id}/reconciliar", headers=cabecalho(pronto)
    )
    assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value


async def _lote(cliente, tenant_: dict[str, Any], conteudo: bytes):
    return await cliente.post(
        "/v1/lotes",
        files={"arquivo": ("lote.csv", conteudo, "text/csv")},
        headers=cabecalho(tenant_),
    )


async def test_lote_interrompido_roda_de_novo_sem_duplicar(cliente, pronto, sefin) -> None:
    criado = await _lote(
        cliente,
        pronto,
        csv_de("rl-lote-1,10.00,Um,,,", "rl-lote-2,20.00,Dois,,,", "rl-lote-3,30.00,Tres,,,"),
    )
    lote_id = criado.json()["id"]

    async def cair_na_segunda() -> None:
        sefin.erro = QuedaDoProcesso() if len(sefin.enviadas) == 2 else None

    sefin.durante = cair_na_segunda
    with pytest.raises(QuedaDoProcesso):
        await worker.processar_lote({}, lote_id)
    assert (await _fatura(idempotency_key="rl-lote-1")).status is StatusFatura.AUTORIZADA
    assert (await _fatura(idempotency_key="rl-lote-2")).status is StatusFatura.PROCESSANDO
    async with obter_sessionmaker()() as sessao:
        job = await sessao.get(BatchJob, uuid.UUID(lote_id))
        assert job is not None and (job.processadas, job.sucesso) == (1, 1)

    sefin.durante = sefin.erro = None
    await _vencer()
    assert "3 sucesso, 0 falha" in await worker.processar_lote({}, lote_id)
    assert len(sefin.enviadas) == 3 and len(await _documentos()) == 3


async def test_lote_grava_a_recusa_da_sefin_e_desfaz_a_falha_local(
    cliente, pronto, sefin, monkeypatch
) -> None:
    sefin.erro = _rejeicao()
    original = emissao_service._montar_entrada

    def local(**kwargs: Any) -> Any:
        if kwargs["invoice"].idempotency_key == "rl-falha-local":
            raise emissao_service.ErroDeEmissao("recusa local")
        return original(**kwargs)

    monkeypatch.setattr(emissao_service, "_montar_entrada", local)
    conteudo = csv_de(
        "rl-falha-local,10.00,Um,,,", "rl-recusada-1,20.00,Dois,,,", "rl-recusada-2,30.00,Tres,,,"
    )
    lote_id = (await _lote(cliente, pronto, conteudo)).json()["id"]
    assert "0 sucesso, 3 falha" in await worker.processar_lote({}, lote_id)
    async with obter_sessionmaker()() as sessao:
        faturas = {f.idempotency_key: f.status for f in await sessao.scalars(select(Invoice))}
    assert faturas == {
        "rl-recusada-1": StatusFatura.REJEITADA,
        "rl-recusada-2": StatusFatura.REJEITADA,
    }
    assert await _proximo_numero() == 3, "a recusa local não gasta número"


# ---------------------------------------------------------------- municipal ABRASF


def _consulta(*codigos: str) -> bytes:
    return envelope_soap(
        Operacao.CONSULTAR_NFSE_POR_RPS,
        resposta("ConsultarNfseRpsResposta", lista_erros(*codigos)),
    )


class TestMunicipal:
    async def test_na_rede_nada_travado_e_a_repeticao_espera(
        self, cliente, prestador, transporte
    ) -> None:
        visto: list[Any] = []

        async def durante() -> None:
            fatura = await _fatura()
            assert fatura.status is StatusFatura.PROCESSANDO and await _proximo_numero() == 2
            await _conferir_banco_livre(fatura.id)
            visto.append(await emitir(cliente, prestador, "mun-livre-1"))

        transporte.segurar("GerarNfse", durante)
        primeira = await emitir(cliente, prestador, "mun-livre-1")
        assert primeira.status_code == 201, primeira.text
        assert visto[0].status_code == 409, visto[0].text
        assert visto[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert transporte.operacoes() == ["GerarNfse"]
        assert await _trilha() == ["envio_iniciado", "autorizada"]

    async def test_duas_ao_mesmo_tempo_geram_uma_nota(self, cliente, prestador, transporte) -> None:
        transporte.segurar("GerarNfse", lambda: asyncio.sleep(0.5))
        respostas = await asyncio.gather(
            *(emitir(cliente, prestador, "mun-dupla-1") for _ in range(2))
        )
        assert sorted(r.status_code for r in respostas) == [201, 409]
        assert transporte.operacoes() == ["GerarNfse"]

    async def _cair(self, cliente, prestador, transporte, chave: str) -> None:
        transporte.respostas["GerarNfse"] = [QuedaDoProcesso()]
        await derrubada(emitir(cliente, prestador, chave))
        assert (await _fatura()).status is StatusFatura.PROCESSANDO
        await _vencer()
        transporte.respostas["GerarNfse"] = [gerar_ok()]

    async def test_queda_depois_da_autorizacao_a_repeticao_acha_a_nota(
        self, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-queda-1")
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        achada = await emitir(cliente, prestador, "mun-queda-1")
        assert achada.status_code == 200, achada.text
        assert achada.json()["chave"] == CHAVE_MUNICIPAL
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps"]
        [documento] = await _documentos()
        assert "GerarNfseEnvio" in documento.xml_assinado

    @pytest.mark.parametrize("codigo", ["E4", "E89", "E91", "E212"])
    async def test_rps_desconhecido_reenvia_o_mesmo_rps(
        self, codigo, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-reenvio-1")
        transporte.respostas["ConsultarNfsePorRps"] = [_consulta(codigo)]
        resposta = await emitir(cliente, prestador, "mun-reenvio-1")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps", "GerarNfse"]
        assert transporte.envios[0]["corpo"] == transporte.envios[2]["corpo"], "mesma assinatura"
        assert await _proximo_numero() == 2

    @pytest.mark.parametrize(
        "consulta",
        [consulta_sem_nota(), _consulta("E4", "E92"), ErroTransporteAbrasf("caiu"), RuntimeError()],
        ids=["E92", "misto", "transporte", "inesperada"],
    )
    async def test_consulta_que_nao_nega_o_rps_nao_reenvia(
        self, consulta, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-duvida-1")
        transporte.respostas["ConsultarNfsePorRps"] = [consulta]
        resposta = await emitir(cliente, prestador, "mun-duvida-1")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.PROCESSANDO.value
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps"]

    @pytest.mark.parametrize(
        ("codigo", "depois", "status_http", "fatura"),
        [
            ("E10", consulta_sem_nota(), 200, StatusFatura.PROCESSANDO),
            ("E10", consulta_ok(), 200, StatusFatura.AUTORIZADA),
            ("E160", consulta_sem_nota(), 502, StatusFatura.REJEITADA),
        ],
        ids=["ja-informado", "ja-informado-com-nota", "recusado"],
    )
    async def test_recusa_do_reenvio_e_conferida(
        self, codigo, depois, status_http, fatura, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-recusa-1")
        transporte.respostas["GerarNfse"] = [gerar_recusado(codigo)]
        transporte.respostas["ConsultarNfsePorRps"] = [_consulta("E4"), depois]
        resposta = await emitir(cliente, prestador, "mun-recusa-1")
        assert resposta.status_code == status_http, resposta.text
        assert (await _fatura()).status is fatura

    async def test_ja_informado_depois_de_outro_erro_tambem_e_duvida(
        self, cliente, prestador, transporte
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-e10-segundo")
        transporte.respostas["GerarNfse"] = [gerar_recusado("E160", "E10")]
        transporte.respostas["ConsultarNfsePorRps"] = [_consulta("E4"), consulta_sem_nota()]
        resposta = await emitir(cliente, prestador, "mun-e10-segundo")
        assert resposta.status_code == 200, resposta.text
        assert (await _fatura()).status is StatusFatura.PROCESSANDO

    @pytest.mark.parametrize(
        "falha",
        [
            ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe="sem A1 ativo"),
            ErroCertificado("o A1 não carregou no TLS"),
        ],
        ids=["ausente", "tls"],
    )
    async def test_a1_que_nao_abre_no_mtls_e_erro_conhecido(
        self, falha, cliente, prestador, transporte
    ) -> None:
        """Nada saiu: `ERRO` com o motivo, sem consulta ao município e sem prender a repetição."""
        transporte.respostas["GerarNfse"] = [falha]
        resposta = await emitir(cliente, prestador, "mun-a1-1")
        assert 400 <= resposta.status_code < 500, resposta.text
        assert transporte.operacoes() == ["GerarNfse"]
        fatura = await _fatura()
        assert (fatura.status, fatura.erro) == (StatusFatura.ERRO, str(falha))
        assert await _trilha() == ["envio_iniciado", "erro_local"]
        repetida = await emitir(cliente, prestador, "mun-a1-1")
        assert repetida.status_code == 200 and repetida.json()["erro"] == str(falha)
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_a1_que_nao_abre_nao_mexe_na_tentativa_de_outra(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.segurar("GerarNfse", _outra_tentativa)
        transporte.respostas["GerarNfse"] = [ErroCertificado("não carregou")]
        await emitir(cliente, prestador, "mun-a1-outra")
        assert (await _fatura()).status is StatusFatura.PROCESSANDO

    async def test_transmitir_nao_tem_falha_local_do_driver(
        self, prestador, transporte, monkeypatch
    ) -> None:
        """Leiaute e assinatura falham em `preparar_geracao`, antes do commit. Depois dele, `transmitir` só serializa e
        envia: sem montar nem assinar, não há como devolver `VALIDACAO` ou `INTERNO`."""
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        driver = driver_abrasf.DriverAbrasf204(
            configuracao=driver_abrasf.ConfiguracaoAbrasf204(
                codigo_ibge=IBGE_FICTICIO, url=URL_FICTICIA
            ),
            transporte=transporte,
            certificado=certificado,
        )
        preparado = driver.preparar_geracao(rps_exemplo())

        def proibido(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("transmitir não monta nem assina")

        for nome in ("montar_rps", "montar_gerar_nfse"):
            monkeypatch.setattr(driver_abrasf, nome, proibido)
        monkeypatch.setattr(driver_abrasf.assinatura, "assinar", proibido)
        for resposta_ in (gerar_ok(), gerar_recusado("E160"), b"lixo", ErroTransporteAbrasf("x")):
            transporte.respostas["GerarNfse"] = [resposta_]
            resultado = await driver.transmitir(preparado)
            assert resultado.erro_categoria not in (CategoriaErro.VALIDACAO, CategoriaErro.INTERNO)

    async def test_reconciliada_durante_o_envio(self, cliente, prestador, transporte) -> None:
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]

        async def reconciliar() -> None:
            fatura = await _fatura()
            await cliente.post(
                f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(prestador)
            )

        transporte.segurar("GerarNfse", reconciliar)
        transporte.respostas["GerarNfse"] = [gerar_recusado("E160")]
        resposta = await emitir(cliente, prestador, "mun-atrasada-1")
        assert resposta.status_code == 201, resposta.text
        assert len(await _documentos()) == 1

    async def test_quem_perdeu_a_tentativa_nao_grava_a_recusa(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.segurar("GerarNfse", _outra_tentativa)
        transporte.respostas["GerarNfse"] = [gerar_recusado("E160")]
        assert (await emitir(cliente, prestador, "mun-perdeu-1")).status_code == 409
        assert (await _fatura()).status is StatusFatura.PROCESSANDO

    async def test_falha_ao_assinar_e_local_e_nada_sai(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        def recusa(*_a: Any, **_k: Any) -> Any:
            raise ErroAssinaturaAbrasf("sem chave")

        monkeypatch.setattr(driver_abrasf.assinatura, "assinar", recusa)
        resposta = await emitir(cliente, prestador, "mun-assina-1")
        assert resposta.status_code == 422, resposta.text
        assert transporte.envios == []
        assert (await _fatura()).status is StatusFatura.ERRO
        assert await _trilha() == ["erro_local"]

    async def test_transporte_do_tenant_quando_ninguem_injeta(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        await self._cair(cliente, prestador, transporte, "mun-padrao-1")
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        monkeypatch.setattr(
            emissao_service, "TransporteAbrasfDoTenant", lambda *_a, **_k: transporte
        )
        assert (await _pelo_servico(None)).chave == CHAVE_MUNICIPAL


def test_codigos_de_rps_inexistente_nao_incluem_o_em_processamento() -> None:
    assert "E92" not in emissao_municipal.CODIGOS_RPS_INEXISTENTE


async def test_a_contagem_de_travas_ve_a_trava_deste_banco() -> None:
    """Contraprova da consulta limitada ao banco: uma advisory segura neste banco ainda é contada."""
    async with obter_sessionmaker()() as dona, obter_sessionmaker()() as olheira:
        await dona.execute(text("SELECT pg_advisory_xact_lock(424242)"))
        assert await olheira.scalar(text(TRAVAS_ADVISORY_DO_BANCO)) >= 1
        await dona.rollback()
        assert await olheira.scalar(text(TRAVAS_ADVISORY_DO_BANCO)) == 0
