"""O PDF sai de outro processo, com prazo e vagas (`app/danfe/fora_do_laco.py`), e nenhuma rota o gera no laço.

As provas são de causa, não de relógio: a geração espera um sinal que só o laço livre consegue dar; o processo que passou
do prazo deixou de existir. Só o prazo do próprio gerador conta tempo.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import os
import re
import signal
import uuid
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from app.api.v1 import representacoes
from app.consumidores import contexto
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.danfe import ErroRepresentacao, avisos_do_impresso, fora_do_laco, gerar
from app.danfe.comum import InfoContingencia
from app.danfe.etiquetas import LIMITE_ETIQUETAS
from app.danfe.fora_do_laco import Gerador, gerar_pdf
from app.danfe.nfe import EtiquetasVolume
from app.danfse.service import ErroDanfse, gerar_do_xml
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.main import app as aplicacao

from notasbr.erros import XmlInvalido
from tests import golden_documentos, pdf_de_mentira
from tests.construir import nfe
from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular
from tests.danfe_casos import logo_de_exemplo
from tests.impressos_comum import XML_POR_REPRESENTACAO
from tests.test_emissoes_ramos import NFSE_XML
from tests.test_impressos_situacao import _cancelar, _documento, _marca, _pdf_do_xml

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module", autouse=True)
def _sem_filho_no_fim():
    yield
    fora_do_laco.encerrar()


@pytest.fixture
def no_processo(monkeypatch, pdf_em_thread) -> None:
    monkeypatch.setattr(fora_do_laco, "executar", fora_do_laco.no_processo)


@pytest.fixture
def gerador():
    """Um gerador só do teste, com uma vaga e prazo de 1 s."""
    criado = Gerador(1, 1.0)
    yield criado
    criado.encerrar()


async def _comecou(sinal: Path) -> None:
    async with asyncio.timeout(60):
        while not Path(f"{sinal}.comecou").exists():
            await asyncio.sleep(0.01)


class TestMesmoPdf:
    @pytest.mark.parametrize(
        "chamada",
        [
            partial(gerar, "nfe", nfe(), formato="danfe"),
            partial(gerar, "nfe", nfe(), formato="danfe_simplificado", simulacao=True),
            partial(
                gerar,
                "nfe",
                nfe(),
                formato="danfe",
                contingencia=InfoContingencia(via_estabelecimento=True),
            ),
            partial(gerar, "nfe", nfe(), formato="danfe", logo=logo_de_exemplo()),
            partial(EtiquetasVolume(quantidade_volumes=3).gerar, nfe()),
            partial(gerar_do_xml, NFSE_XML),
        ],
        ids=["danfe", "simulacao", "contingencia", "logo", "etiquetas", "danfse"],
    )
    async def test_os_bytes_sao_os_mesmos_de_dentro_do_processo(self, no_processo, chamada) -> None:
        pdf = await gerar_pdf(chamada.func, *chamada.args, **chamada.keywords)

        assert pdf.startswith(b"%PDF")
        assert pdf == chamada()

    async def test_o_mesmo_filho_atende_o_pedido_seguinte(self, gerador) -> None:
        assert await gerador.gerar(pdf_de_mentira.pid) == await gerador.gerar(pdf_de_mentira.pid)


class TestErroDoGerador:
    @pytest.mark.parametrize(
        ("chamada", "tipo", "texto"),
        [
            (partial(gerar, "nfe", nfe(), formato="nenhum"), ErroRepresentacao, "nfe/nenhum"),
            (partial(EtiquetasVolume().gerar, b"<x"), XmlInvalido, "XML"),
            (partial(gerar_do_xml, None), ErroDanfse, "sem XML autorizado"),
            (partial(pdf_de_mentira.levantar, "xml"), ErroRepresentacao, "aberto"),
        ],
        ids=["representacao", "xml-invalido", "danfse", "sintaxe"],
    )
    async def test_sobe_com_o_tipo_que_a_rota_trata(
        self, no_processo, chamada, tipo, texto: str
    ) -> None:
        with pytest.raises(tipo, match=texto):
            await gerar_pdf(chamada.func, *chamada.args, **chamada.keywords)

    async def test_o_que_nao_atravessa_vira_erro_sem_o_texto(self, gerador) -> None:
        with pytest.raises(RuntimeError) as erro:
            await gerador.gerar(pdf_de_mentira.levantar, "outra")

        assert str(erro.value) == "a geração do PDF falhou: SoAqui"


class TestPrazoEVagas:
    async def test_passou_do_prazo_o_processo_acaba_e_a_vaga_volta(self, gerador) -> None:
        antes = await gerador.gerar(pdf_de_mentira.pid)
        filho = gerador._livres[0]

        with pytest.raises(ErroRepresentacao, match="passou de 1 s"):
            await gerador.gerar(pdf_de_mentira.sem_fim)

        assert not filho.processo.is_alive()
        assert await gerador.gerar(pdf_de_mentira.pid) != antes

    async def test_filho_que_morre_no_meio_e_503_repetivel(self, gerador) -> None:
        with pytest.raises(ErroDeCliente) as erro:
            await gerador.gerar(pdf_de_mentira.morrer)

        assert erro.value.codigo is CodigoErro.GERADOR_DE_PDF_OCUPADO
        assert erro.value.retry_after == 5
        assert (gerador._pedidos, gerador._cotas) == (0, {})

    async def test_filho_ocioso_que_morreu_e_trocado(self, gerador) -> None:
        antes = await gerador.gerar(pdf_de_mentira.pid)
        gerador._livres[0].processo.kill()
        gerador._livres[0].processo.join()

        assert await gerador.gerar(pdf_de_mentira.pid) != antes

    async def test_cano_fechado_ao_pedir_e_503(self, gerador, monkeypatch) -> None:
        await gerador.gerar(pdf_de_mentira.pid)
        filho = gerador._livres[0]
        filho.processo.kill()
        filho.processo.join()
        # Morreu entre a conferência e o envio.
        monkeypatch.setattr(filho.processo, "is_alive", lambda: True)

        with pytest.raises(ErroDeCliente):
            await gerador.gerar(pdf_de_mentira.pid)

    async def test_filho_que_nao_parte_e_503(self, gerador, monkeypatch) -> None:
        monkeypatch.setattr(fora_do_laco, "PRAZO_DE_PARTIDA_S", 0.0)

        with pytest.raises(ErroDeCliente):
            await gerador.gerar(pdf_de_mentira.pid)

        assert gerador._livres == []

    async def test_fila_cheia_recusa_na_hora_e_a_espera_tem_limite(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setattr(fora_do_laco, "FILA_MAXIMA", 1)
        gerador = Gerador(1, 60.0)
        sinal, nunca = tmp_path / "sinal", tmp_path / "nunca"
        ocupa = asyncio.create_task(gerador.gerar(pdf_de_mentira.esperar, str(sinal)))
        try:
            await _comecou(sinal)
            monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 0.05)
            na_fila = asyncio.create_task(gerador.gerar(pdf_de_mentira.esperar, str(nunca)))
            await asyncio.sleep(0)
            with pytest.raises(ErroDeCliente):
                await gerador.gerar(pdf_de_mentira.pid)
            assert not na_fila.done(), "a recusa por fila cheia não espera"
            with pytest.raises(ErroDeCliente) as erro:
                await na_fila
            assert erro.value.codigo is CodigoErro.GERADOR_DE_PDF_OCUPADO

            desistiu = asyncio.create_task(gerador.gerar(pdf_de_mentira.esperar, str(nunca)))
            await asyncio.sleep(0)
            desistiu.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await desistiu
        finally:
            sinal.touch()
        assert await ocupa == b"%PDF-1.4 fim"
        assert await gerador.gerar(pdf_de_mentira.pid)
        assert not Path(f"{nunca}.comecou").exists(), "quem saiu da fila não gera"
        assert (gerador._pedidos, gerador._cotas) == (0, {})
        await asyncio.to_thread(gerador.encerrar)

    async def test_encerrar_acaba_com_os_filhos_e_o_proximo_pedido_cria_outros(
        self, no_processo
    ) -> None:
        antes = await gerar_pdf(pdf_de_mentira.pid)
        filho = fora_do_laco._gerador()._livres[0]

        fora_do_laco.encerrar()
        fora_do_laco.encerrar()  # sem gerador, nada a fazer

        assert filho.processo._closed or not filho.processo.is_alive()
        assert await gerar_pdf(pdf_de_mentira.pid) != antes


class TestVagasPorEmpresa:
    """Uma empresa não ocupa todas as vagas: a vaga que sobra atende as outras, e a recusa é só de quem passou do limite."""

    @pytest.fixture
    def duas_vagas(self):
        criado = Gerador(2, 60.0)
        yield criado
        criado.encerrar()

    @staticmethod
    def _pedir(
        gerador: Gerador,
        empresa: uuid.UUID,
        *pedido: Any,
        dono: uuid.UUID | None = None,
        age: uuid.UUID | None = None,
    ) -> asyncio.Task[bytes]:
        async def pedir() -> bytes:
            contexto.definir(age or dono, empresa, dono)
            return await gerador.gerar(*pedido)

        return asyncio.create_task(pedir())

    async def test_uma_empresa_no_limite_nao_fecha_a_porta_das_outras(
        self, duas_vagas, tmp_path
    ) -> None:
        empresa, outra = uuid.uuid4(), uuid.uuid4()
        sinal, segundo = tmp_path / "sinal", tmp_path / "segundo"
        dela = [self._pedir(duas_vagas, empresa, pdf_de_mentira.esperar, str(sinal))]
        try:
            await _comecou(sinal)
            dela += [
                self._pedir(duas_vagas, empresa, pdf_de_mentira.esperar, str(segundo))
                for _ in range(fora_do_laco.FILA_POR_EMPRESA)
            ]
            await asyncio.sleep(0)

            with pytest.raises(ErroDeCliente) as recusa:
                await self._pedir(duas_vagas, empresa, pdf_de_mentira.pid)
            assert recusa.value.codigo is CodigoErro.GERADOR_DE_PDF_OCUPADO
            assert recusa.value.retry_after == 5

            assert await self._pedir(duas_vagas, outra, pdf_de_mentira.pid)
            assert not any(pedido.done() for pedido in dela)
            assert not Path(f"{segundo}.comecou").exists(), "a segunda vaga não é dela"
        finally:
            sinal.touch()
            segundo.touch()
        assert await asyncio.gather(*dela) == [b"%PDF-1.4 fim"] * len(dela)
        assert (duas_vagas._pedidos, duas_vagas._cotas) == (0, {}), "nada fica por empresa"

    @pytest.mark.parametrize("quem", ["dono", "vinculado"])
    async def test_um_consumidor_com_varias_empresas_nao_fecha_a_porta_dos_outros(
        self, duas_vagas, tmp_path, quem
    ) -> None:
        """Empresa por empresa caberia: é a soma das do mesmo dono, ou de quem age por vínculo, que tem limite."""
        consumidor = uuid.uuid4()
        sinal, segundo = tmp_path / "sinal", tmp_path / "segundo"

        def pedir(*pedido: Any) -> asyncio.Task[bytes]:
            de_quem = (
                {"dono": consumidor}
                if quem == "dono"
                else {"dono": uuid.uuid4(), "age": consumidor}
            )
            return self._pedir(duas_vagas, uuid.uuid4(), *pedido, **de_quem)

        dele = [pedir(pdf_de_mentira.esperar, str(sinal))]
        try:
            await _comecou(sinal)
            dele += [
                pedir(pdf_de_mentira.esperar, str(segundo))
                for _ in range(fora_do_laco.FILA_POR_CONSUMIDOR)
            ]
            await asyncio.sleep(0)

            with pytest.raises(ErroDeCliente) as recusa:
                await pedir(pdf_de_mentira.pid)
            assert recusa.value.codigo is CodigoErro.GERADOR_DE_PDF_OCUPADO
            assert recusa.value.retry_after == 5

            outro = uuid.uuid4()
            assert await self._pedir(duas_vagas, uuid.uuid4(), pdf_de_mentira.pid, dono=outro)
            assert await self._pedir(duas_vagas, uuid.uuid4(), pdf_de_mentira.pid)
            assert not any(pedido.done() for pedido in dele)
            assert not Path(f"{segundo}.comecou").exists(), "a segunda vaga não é dele"
        finally:
            sinal.touch()
            segundo.touch()
        assert await asyncio.gather(*dele) == [b"%PDF-1.4 fim"] * len(dele)
        assert (duas_vagas._pedidos, duas_vagas._cotas) == (0, {})

    def test_na_configuracao_padrao_cabe_a_fila_de_outra_empresa(self) -> None:
        conf = get_settings()
        do_consumidor = conf.pdf_geracoes_por_consumidor + fora_do_laco.FILA_POR_CONSUMIDOR
        de_outra = conf.pdf_geracoes_por_empresa + fora_do_laco.FILA_POR_EMPRESA

        assert do_consumidor + de_outra <= conf.pdf_geracoes_simultaneas + fora_do_laco.FILA_MAXIMA

    async def test_empresa_esperando_a_vaga_dela_nao_segura_a_do_consumidor(self, tmp_path) -> None:
        gerador, dono, empresa = Gerador(3, 60.0, por_consumidor=2), uuid.uuid4(), uuid.uuid4()
        sinal = tmp_path / "sinal"
        dela = [self._pedir(gerador, empresa, pdf_de_mentira.esperar, str(sinal), dono=dono)]
        try:
            await _comecou(sinal)
            dela.append(self._pedir(gerador, empresa, pdf_de_mentira.pid, dono=dono))
            await asyncio.sleep(0)

            assert await self._pedir(gerador, uuid.uuid4(), pdf_de_mentira.pid, dono=dono)
            assert not dela[1].done()
        finally:
            sinal.touch()
        await asyncio.gather(*dela)
        await asyncio.to_thread(gerador.encerrar)

    async def test_quem_desiste_so_devolve_a_vaga_quando_o_filho_termina(
        self, duas_vagas, tmp_path, monkeypatch
    ) -> None:
        empresa, sinal = uuid.uuid4(), tmp_path / "sinal"
        desistiu = self._pedir(duas_vagas, empresa, pdf_de_mentira.esperar, str(sinal))
        try:
            await _comecou(sinal)
            desistiu.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await desistiu
            assert duas_vagas._pedidos == 1, "o filho segue ocupado"
            with monkeypatch.context() as curta:
                curta.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 0.05)
                with pytest.raises(ErroDeCliente):
                    await self._pedir(duas_vagas, empresa, pdf_de_mentira.pid)
        finally:
            sinal.touch()
        assert await self._pedir(duas_vagas, empresa, pdf_de_mentira.pid)
        assert (duas_vagas._pedidos, duas_vagas._cotas) == (0, {})

    async def test_quem_desiste_na_fila_do_processo_nao_gera(self, tmp_path) -> None:
        gerador = Gerador(1, 60.0)
        sinal, nunca = tmp_path / "sinal", tmp_path / "nunca"
        ocupa = self._pedir(gerador, uuid.uuid4(), pdf_de_mentira.esperar, str(sinal))
        try:
            await _comecou(sinal)
            na_fila = self._pedir(gerador, uuid.uuid4(), pdf_de_mentira.esperar, str(nunca))
            while not gerador._threads._work_queue.qsize():
                await asyncio.sleep(0)
            na_fila.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await na_fila
        finally:
            sinal.touch()
        assert await ocupa == b"%PDF-1.4 fim"
        assert await self._pedir(gerador, uuid.uuid4(), pdf_de_mentira.pid)
        assert not Path(f"{nunca}.comecou").exists()
        assert (gerador._pedidos, gerador._cotas) == (0, {})
        await asyncio.to_thread(gerador.encerrar)

    async def test_quem_desiste_na_fila_da_empresa_sai_dela(self, duas_vagas, tmp_path) -> None:
        empresa, sinal = uuid.uuid4(), tmp_path / "sinal"
        ocupa = self._pedir(duas_vagas, empresa, pdf_de_mentira.esperar, str(sinal))
        try:
            await _comecou(sinal)
            na_fila = self._pedir(duas_vagas, empresa, pdf_de_mentira.pid)
            await asyncio.sleep(0)
            na_fila.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await na_fila
            assert duas_vagas._pedidos == 1
        finally:
            sinal.touch()
        assert await ocupa == b"%PDF-1.4 fim"

    async def test_a_espera_pela_vaga_da_empresa_conta_no_mesmo_limite(
        self, duas_vagas, tmp_path, monkeypatch
    ) -> None:
        empresa, sinal = uuid.uuid4(), tmp_path / "sinal"
        ocupa = self._pedir(duas_vagas, empresa, pdf_de_mentira.esperar, str(sinal))
        try:
            await _comecou(sinal)
            monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 0.05)
            with pytest.raises(ErroDeCliente):
                await self._pedir(duas_vagas, empresa, pdf_de_mentira.pid)
        finally:
            sinal.touch()
        assert await ocupa == b"%PDF-1.4 fim"

    async def test_com_o_total_tomado_por_outras_a_espera_tambem_tem_fim(
        self, duas_vagas, tmp_path, monkeypatch
    ) -> None:
        sinais = [tmp_path / "a", tmp_path / "b"]
        ocupam = [
            self._pedir(duas_vagas, uuid.uuid4(), pdf_de_mentira.esperar, str(sinal))
            for sinal in sinais
        ]
        try:
            for sinal in sinais:
                await _comecou(sinal)
            monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 0.05)
            with pytest.raises(ErroDeCliente):
                await self._pedir(duas_vagas, uuid.uuid4(), pdf_de_mentira.pid)
        finally:
            for sinal in sinais:
                sinal.touch()
        assert await asyncio.gather(*ocupam) == [b"%PDF-1.4 fim"] * 2

    async def test_mais_vagas_por_empresa_quando_configurado(self, tmp_path) -> None:
        gerador, empresa = Gerador(3, 60.0, por_empresa=2), uuid.uuid4()
        sinais = [tmp_path / "a", tmp_path / "b"]
        pedidos = [
            self._pedir(gerador, empresa, pdf_de_mentira.esperar, str(sinal)) for sinal in sinais
        ]
        try:
            for sinal in sinais:
                await _comecou(sinal)
        finally:
            for sinal in sinais:
                sinal.touch()
        await asyncio.gather(*pedidos)
        await asyncio.to_thread(gerador.encerrar)

    def test_as_vagas_vem_da_configuracao(self, monkeypatch) -> None:
        conf = get_settings().model_copy(
            update={
                "pdf_geracoes_simultaneas": 5,
                "pdf_geracoes_por_empresa": 3,
                "pdf_geracoes_por_consumidor": 4,
            }
        )
        monkeypatch.setattr(fora_do_laco, "get_settings", lambda: conf)
        fora_do_laco.encerrar()

        gerador = fora_do_laco._gerador()

        assert gerador._limite == 5 + fora_do_laco.FILA_MAXIMA
        assert (gerador._por_empresa, gerador._por_consumidor) == (3, 4)
        fora_do_laco.encerrar()

    @pytest.mark.parametrize("de_quem", ["empresa", "consumidor"])
    async def test_pela_rota_a_outra_empresa_recebe_o_pdf(
        self, cliente, app_teste, monkeypatch, no_processo, tmp_path, de_quem
    ) -> None:
        """`empresa`: as duas sem consumidor próprio, que contam sozinhas. `consumidor`: a conta com várias empresas."""
        # O que gera e os da fila esperam a outra empresa ser atendida: em máquina carregada, mais que o prazo e a espera padrão.
        monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 600.0)
        monkeypatch.setattr(fora_do_laco._gerador(), "_prazo_s", 600.0)
        sinal = tmp_path / "sinal"
        if de_quem == "empresa":
            dela, da_outra = [
                {"X-API-Key": (await cliente.post("/v1/tenants", json=corpo)).json()["api_key"]}
                for corpo in (
                    {"slug": "pdf-a", "nome": "Empresa A"},
                    {"slug": "pdf-b", "nome": "Empresa B"},
                )
            ]
            ocupam, passou = [dela] * (1 + fora_do_laco.FILA_POR_EMPRESA), dela
        else:
            ligar_admin(app_teste)
            dono, vinculado = await criar_consumidor(cliente), await criar_consumidor(cliente)
            empresas = [
                await criar_tenant(cliente, dono)
                for _ in range(
                    get_settings().pdf_geracoes_por_consumidor + fora_do_laco.FILA_POR_CONSUMIDOR
                )
            ]
            ocupam = [empresa["cab"] for empresa in empresas]
            # A empresa é do dono, seja quem for que age nela.
            passou = (await vincular(cliente, empresas[0], vinculado, ["leitura", "emissao"]))[
                "cab"
            ]
            da_outra = (await criar_tenant(cliente, vinculado))["cab"]

        def pedir(cab: dict[str, str]) -> Any:
            return cliente.post(
                "/v1/representacoes?formato=danfe",
                files={"arquivo": ("nfe.xml", nfe(), "application/xml")},
                headers=cab,
            )

        original = representacoes.obter
        monkeypatch.setattr(representacoes, "obter", lambda *_a: _Lenta(str(sinal)))
        presos = [asyncio.create_task(pedir(cab)) for cab in ocupam]
        try:
            await _comecou(sinal)
            async with asyncio.timeout(60):
                while fora_do_laco._gerador()._pedidos < len(presos):
                    await asyncio.sleep(0.01)
            recusada = await pedir(passou)
            assert (recusada.status_code, recusada.headers["retry-after"]) == (503, "5")
            assert recusada.json()["codigo"] == "GERADOR_DE_PDF_OCUPADO"

            monkeypatch.setattr(representacoes, "obter", original)
            atendida = await pedir(da_outra)
            assert atendida.status_code == 200, atendida.text
            assert atendida.content.startswith(b"%PDF")
        finally:
            sinal.touch()
        assert {r.status_code for r in await asyncio.gather(*presos)} == {200}
        app_teste.dependency_overrides.clear()


class TestImpressosPelaRota:
    """`POST /v1/representacoes` com o processo de verdade: a marca o atravessa, e prazo e vagas valem para todo formato."""

    #: Um formato de cada gerador que a rota chama de um jeito próprio.
    FORMATOS = (
        ("nfe", "danfe", TipoDocumento.NFE),
        ("nfe", "etiquetas", TipoDocumento.NFE),
        ("cte", "dacte", TipoDocumento.CTE),
        ("nfse", "danfse", TipoDocumento.NFSE),
    )
    por_formato = pytest.mark.parametrize(
        ("documento", "formato", "tipo"), FORMATOS, ids=[f for _, f, _ in FORMATOS]
    )

    @staticmethod
    def _configurar(monkeypatch, **valores: Any) -> None:
        conf = get_settings().model_copy(update=valores)
        monkeypatch.setattr(fora_do_laco, "get_settings", lambda: conf)
        fora_do_laco.encerrar()

    @pytest.fixture(autouse=True)
    def _gerador_padrao_no_fim(self):
        yield
        fora_do_laco.encerrar()

    @por_formato
    async def test_a_marca_sai_no_pdf_que_o_processo_gera(
        self, cliente, sessao_db, tenant_pronto, no_processo, documento, formato, tipo
    ) -> None:
        xml = XML_POR_REPRESENTACAO[documento, formato]()
        ambiente = AmbienteFiscal.PRODUCAO if b"tpAmb>1<" in xml else AmbienteFiscal.HOMOLOGACAO
        gravado = await _documento(sessao_db, tenant_pronto, tipo, xml, ambiente=ambiente)
        cabecalho = tenant_pronto["cabecalho"]
        assert _marca((await _pdf_do_xml(cliente, cabecalho, xml, formato)).content) == ""
        if tipo is not TipoDocumento.NFSE:  # na NFS-e a consulta não deixa este sinal
            gravado.resposta_bruta = {"consulta_encerrada": "101"}
            await sessao_db.commit()
            duvida = await _pdf_do_xml(cliente, cabecalho, xml, formato)
            assert _marca(duvida.content) == "SITUAÇÃO A CONFIRMAR"
        await _cancelar(sessao_db, gravado)
        assert _marca((await _pdf_do_xml(cliente, cabecalho, xml, formato)).content) == "CANCELADA"

    @por_formato
    async def test_o_prazo_vale(
        self, cliente, tenant_pronto, monkeypatch, no_processo, documento, formato, tipo
    ) -> None:
        self._configurar(monkeypatch, pdf_prazo_segundos=0.0001)
        xml = XML_POR_REPRESENTACAO[documento, formato]()
        resposta = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, formato)
        assert resposta.status_code == 422, resposta.text
        assert "a geração do PDF passou de" in resposta.json()["detail"]

    @por_formato
    async def test_sem_vaga_e_503(
        self, cliente, tenant_pronto, monkeypatch, no_processo, tmp_path, documento, formato, tipo
    ) -> None:
        monkeypatch.setattr(fora_do_laco, "FILA_MAXIMA", 0)
        self._configurar(monkeypatch, pdf_geracoes_simultaneas=1)
        sinal = tmp_path / "sinal"
        ocupa = asyncio.create_task(gerar_pdf(pdf_de_mentira.esperar, str(sinal)))
        xml = XML_POR_REPRESENTACAO[documento, formato]()
        try:
            await _comecou(sinal)
            recusa = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, formato)
            assert (recusa.status_code, recusa.json()["codigo"]) == (503, "GERADOR_DE_PDF_OCUPADO")
        finally:
            sinal.touch()
        await ocupa
        depois = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, formato)
        assert depois.status_code == 200 and depois.content.startswith(b"%PDF")

    async def test_o_maior_pedido_de_etiquetas_cabe_no_prazo(
        self, cliente, tenant_pronto, no_processo
    ) -> None:
        xml = re.sub(
            rb"<((?:\w+:)?qVol)>[^<]*<",
            rb"<\1>%d<" % LIMITE_ETIQUETAS,
            XML_POR_REPRESENTACAO["nfe", "etiquetas"](),
        )
        resposta = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, "etiquetas")
        assert resposta.status_code == 200, resposta.text
        assert resposta.content.count(b"/Type /Page\n") == LIMITE_ETIQUETAS / 2


class TestCorpoDoFilho:
    async def test_o_filho_nao_fica_com_o_ambiente_da_api(self, gerador, monkeypatch) -> None:
        """O gerador só desenha: chave-mestra, senha do banco e tokens não são dele."""
        monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "valor-de-sonda")
        monkeypatch.setenv("QUALQUER_OUTRO_SEGREDO", "valor-de-sonda")

        assert (await gerador.gerar(pdf_de_mentira.ambiente)).split() == []

    def test_atende_ate_o_cano_fechar(self, monkeypatch) -> None:
        pedidos: list[Any] = [
            (pdf_de_mentira.pid, (), {}),
            (pdf_de_mentira.levantar, ("outra",), {}),
            (pdf_de_mentira.levantar, ("xml",), {}),
            (int, ("x",), {}),
        ]
        respostas: list[Any] = []

        class Cano:
            def recv(self) -> Any:
                if not pedidos:
                    raise EOFError
                return pedidos.pop(0)

            def send(self, valor: Any) -> None:
                respostas.append(valor)

        antes = signal.getsignal(signal.SIGINT)
        monkeypatch.setattr(os, "environ", {"MASTER_ENCRYPTION_KEY": "valor-de-sonda"})
        try:
            fora_do_laco._atender(Cano())  # type: ignore[arg-type]
            assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
            assert os.environ == {}
        finally:
            signal.signal(signal.SIGINT, antes)

        assert respostas[0] is None, "avisa que está pronto antes do primeiro pedido"
        assert respostas[1] == (True, (pdf_de_mentira.pid(), [])), "o PDF e os avisos anotados"
        assert respostas[2][0] is False and isinstance(respostas[2][1], RuntimeError)
        assert str(respostas[2][1]) == "a geração do PDF falhou: SoAqui", "sem o dado do cliente"
        assert respostas[3][0] is False and isinstance(respostas[3][1], ErroRepresentacao)
        assert respostas[4][0] is False and type(respostas[4][1]) is ValueError, "volta a própria"


async def test_a_api_responde_enquanto_um_pdf_e_gerado(
    cliente, monkeypatch, no_processo, tmp_path
) -> None:
    """A geração só termina depois do sinal, e quem dá o sinal é este laço, depois de a sonda responder."""
    criado = await cliente.post("/v1/tenants", json={"slug": "pdf-laco", "nome": "PDF"})
    sinal = tmp_path / "sinal"
    monkeypatch.setattr(representacoes, "obter", lambda *_a: _Lenta(str(sinal)))

    pedido = asyncio.create_task(
        cliente.post(
            "/v1/representacoes?formato=danfe",
            files={"arquivo": ("nfe.xml", nfe(), "application/xml")},
            headers={"X-API-Key": criado.json()["api_key"]},
        )
    )
    await _comecou(sinal)
    saude = await cliente.get("/health/live")
    assert saude.status_code == 200 and not pedido.done()
    sinal.touch()

    resposta = await pedido
    assert (resposta.status_code, resposta.content) == (200, b"%PDF-1.4 fim")


class _Lenta:
    def __init__(self, sinal: str) -> None:
        self.gerar = partial(pdf_de_mentira.esperar, sinal)


async def test_sem_vaga_a_rota_responde_503_com_retry_after(cliente, monkeypatch) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "pdf-cheio", "nome": "PDF"})

    async def cheio(*_a: Any, **_k: Any) -> bytes:
        raise fora_do_laco._ocupado()

    monkeypatch.setattr(fora_do_laco, "executar", cheio)
    resposta = await cliente.post(
        "/v1/representacoes",
        files={"arquivo": ("nfe.xml", nfe(), "application/xml")},
        headers={"X-API-Key": criado.json()["api_key"]},
    )

    assert (resposta.status_code, resposta.headers["retry-after"]) == (503, "5")
    assert resposta.json()["codigo"] == "GERADOR_DE_PDF_OCUPADO"
    assert resposta.json()["retryable"] is True


# ---------------------------------------------------------------------------
# Inventário: rota que devolve PDF não desenha no laço
# ---------------------------------------------------------------------------

#: Onde o PDF é desenhado. Fora daqui, ninguém importa o ReportLab e ninguém chama um gerador direto.
DESENHO = ("app/danfe/", "app/danfse/")
PACOTES = ("app.danfe", "app.danfse")
#: Toda função `gerar*` dos pacotes de desenho, menos a que tira o trabalho do laço.
GERADORES = {
    no.name
    for pasta in DESENHO
    for caminho in (RAIZ / pasta).rglob("*.py")
    for no in ast.walk(ast.parse(caminho.read_text(encoding="utf-8")))
    if isinstance(no, ast.FunctionDef) and no.name.startswith("gerar")
}


def _geradores_importados(arvore: ast.Module) -> set[str]:
    """Nomes que o módulo traz dos pacotes de desenho e que geram PDF (`gerar`, `gerar_danf3e`, `gerar_do_xml`...)."""
    return {
        nome.asname or nome.name
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and (no.module or "").startswith(PACOTES)
        for nome in no.names
        if nome.name in GERADORES
    }


def _violacoes(codigo: str) -> list[str]:
    arvore = ast.parse(codigo)
    geradores = _geradores_importados(arvore)
    importa_desenho = any(
        isinstance(no, ast.ImportFrom | ast.Import)
        and any(
            nome.startswith(PACOTES)
            for nome in (
                [no.module or ""] if isinstance(no, ast.ImportFrom) else [a.name for a in no.names]
            )
        )
        for no in ast.walk(arvore)
    )
    achados = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.ImportFrom | ast.Import):
            modulos = (
                [no.module or ""] if isinstance(no, ast.ImportFrom) else [a.name for a in no.names]
            )
            achados += [
                f"linha {no.lineno}: importa {m}" for m in modulos if m.startswith("reportlab")
            ]
        elif isinstance(no, ast.Call):
            alvo = no.func
            if isinstance(alvo, ast.Name) and alvo.id in geradores:
                achados.append(f"linha {no.lineno}: chama {alvo.id}")
            elif isinstance(alvo, ast.Attribute) and importa_desenho and alvo.attr in GERADORES:
                achados.append(f"linha {no.lineno}: chama .{alvo.attr}")
    return achados


def _modulos() -> dict[str, str]:
    return {
        caminho.relative_to(RAIZ).as_posix(): caminho.read_text(encoding="utf-8")
        for caminho in (RAIZ / "app").rglob("*.py")
        if not caminho.relative_to(RAIZ).as_posix().startswith(DESENHO)
    }


def test_inventario_ninguem_gera_pdf_no_laco() -> None:
    erros = {
        nome: achados for nome, codigo in _modulos().items() if (achados := _violacoes(codigo))
    }

    assert erros == {}, "use `await gerar_pdf(gerador, ...)` (app/danfe/fora_do_laco.py)"


@pytest.mark.parametrize(
    "codigo",
    [
        "from app.danfe import gerar as g\npdf = g('nfe', xml, formato='danfe')",
        "from app.danfe.nf3e import gerar_danf3e\npdf = gerar_danf3e(xml)",
        "from app.danfse.service import gerar_do_xml\npdf = gerar_do_xml(xml)",
        "from app.danfe import obter\npdf = obter('nfe', 'danfe').gerar(xml)",
        "from app import danfe\nimport app.danfe\npdf = app.danfe.gerar('nfe', xml, formato='danfe')",
        "from reportlab.pdfgen import canvas",
        "import reportlab",
    ],
)
def test_inventario_enxerga_a_geracao_direta(codigo: str) -> None:
    assert _violacoes(codigo)


def test_inventario_aceita_a_geracao_fora_do_laco() -> None:
    codigo = "from app.danfe import gerar\npdf = await_(gerar_pdf(gerar, 'nfe', xml))"

    assert _violacoes(codigo) == []


def test_inventario_toda_rota_que_declara_pdf_esta_num_modulo_que_usa_gerar_pdf() -> None:
    """Pelo contrato: cada operação que responde `application/pdf` vem de um módulo que passa por `gerar_pdf`."""
    declaram = {
        f"{metodo} {caminho}"
        for caminho, operacoes in aplicacao.openapi()["paths"].items()
        for metodo, operacao in operacoes.items()
        if "application/pdf" in operacao["responses"].get("200", {}).get("content", {})
    }
    modulos = _modulos()
    declarantes = {nome for nome, codigo in modulos.items() if '"application/pdf"' in codigo}
    #: Só declaram a resposta; o corpo é de `app/dfe_servicos` ou de `obter_danfse`, que já passam por `gerar_pdf`.
    delegam = {f"app/api/{v}/{m}.py" for v in ("v1", "v2") for m in ("nfag", "nfcom", "nfgas")}

    assert len(declaram) >= 25, declaram
    assert {nome for nome in declarantes if "gerar_pdf(" not in modulos[nome]} == delegam
    for nome in delegam:
        assert "dfe_servicos" in modulos[nome]


def test_inventario_toda_chamada_trata_o_prazo_vencido() -> None:
    """Prazo vencido é `ErroRepresentacao`: sem o `except`, a rota responderia 500."""
    soltas = []
    for nome, codigo in _modulos().items():
        arvore = ast.parse(codigo)
        tratadas = {
            id(chamada)
            for no in ast.walk(arvore)
            if isinstance(no, ast.Try)
            and any("ErroRepresentacao" in ast.unparse(h.type) for h in no.handlers if h.type)
            for chamada in ast.walk(no)
        }
        soltas += [
            f"{nome}:{no.lineno}"
            for no in ast.walk(arvore)
            if isinstance(no, ast.Call)
            and isinstance(no.func, ast.Name)
            and no.func.id == "gerar_pdf"
            and id(no) not in tratadas
        ]

    assert soltas == []


async def test_o_campo_ausente_anotado_no_processo_volta_para_a_resposta(no_processo) -> None:
    """O X-Representacao-Avisos nasce em quem desenha, e quem desenha é outro processo."""
    xml = golden_documentos.cte_dacte(com_protocolo=False)
    with avisos_do_impresso.coletar() as ausentes:
        pdf = await gerar_pdf(gerar, "cte", xml, formato="dacte")
    assert pdf.startswith(b"%PDF") and "protocolo" in ausentes
