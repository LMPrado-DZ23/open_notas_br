"""Regras comuns a todo documento do motor, provadas na DC-e pela rota real (`/v1` e `/v2`), com PostgreSQL real e
transporte falso:

- produção travada por modelo antes de certificado, número e rede, inclusive no evento e na contingência; consulta em
  produção só com o escopo `emissao`;
- emissão gravada em voo antes da rede e `Idempotency-Key` obrigatória no `/v1`;
- evento reservado, sem trava de banco durante a rede;
- número só volta com prova, para a mesma identidade;
- texto de exceção fora da resposta.

A prova dos retornos (XSD, chave, ambiente, duplicidade) está em `test_dce_prova_retorno.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_emissao
from app.core.cota_emissao import EmissaoCota
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select, text, update

from tests import dce_comum as c
from tests import test_dce_v2 as v2
from tests.contrato_v2_comum import envelhecer_envios
from tests.disputa import gravar, remover

JUSTIFICATIVA = {"justificativa": "desistencia do envio pelo remetente"}
SEGREDO = "https://usuario:senha@host-interno.exemplo/dce"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


def responder(estado, resposta, enviados: list[bytes] | None = None) -> None:
    async def atender(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append(corpo)
        return resposta(corpo)

    estado["impl"] = atender


def cair(estado) -> None:
    async def queda(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise ConnectionError(SEGREDO)

    estado["impl"] = queda


async def unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def todos(modelo) -> list:
    async with obter_sessionmaker()() as outra:
        return list((await outra.scalars(select(modelo))).all())


async def envelhecer_evento() -> None:
    """O pedido e o último envio dele são de antes da janela em que ainda poderiam estar a caminho."""
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(minutes=11))
        )
        await envelhecer_envios(outra)
        await outra.commit()


async def mudar(modelo, **valores) -> None:
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(modelo).values(**valores))
        await outra.commit()


def _pedido(**extra) -> dict:
    return {"serie": 1, "emissor": c.emissor(), "documento": c.documento(), **extra}


async def emitir(cliente, tenant, chave_idem: str | None = None, **extra):
    return await cliente.post(
        "/v1/dce/emitir",
        json=_pedido(**extra),
        headers=c.com_idempotencia(tenant["cabecalho"], chave_idem),
    )


async def autorizada(cliente, tenant, transporte_falso) -> str:
    responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
    resposta = await emitir(cliente, tenant)
    assert resposta.json()["autorizado"] is True, resposta.text
    return resposta.json()["chave"]


async def autorizada_v2(cliente, tenant, transporte_falso) -> tuple[str, str]:
    responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
    corpo = await v2.TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    return corpo["referencia"], (await unico(FiscalDocument)).chave


async def post(cliente, tenant, rota: str, corpo: dict | None = None):
    return await cliente.post(rota, json=corpo, headers=tenant["cabecalho"])


async def evento_v2(cliente, tenant, referencia: str, idempotencia: str = "cancel-0001"):
    return await v2.TestEventos()._evento(
        cliente, tenant, referencia, idempotencia=idempotencia, dados=JUSTIFICATIVA
    )


async def _em_producao(**extra) -> None:
    """Tudo o que está gravado passa a ser de produção; a habilitação do tenant continua desligada."""
    await mudar(FiscalDocument, ambiente="producao")
    await mudar(DocumentoV2, ambiente="producao")
    await mudar(DocumentoContingencia, ambiente="1")
    await mudar(Tenant, **{"api_key_escopos": ["leitura", "emissao", "producao"], **extra})


def _circuito_aberto(remendo) -> None:
    from app.core.circuit import CircuitoAberto
    from app.dce import servico

    async def aberto(*_args, **_kwargs):
        raise CircuitoAberto(30)

    remendo.setattr(servico, "executar", aberto)


@pytest.fixture
def sem_efeito(monkeypatch, transporte_falso):
    """Nem certificado aberto, nem rede: qualquer um dos dois falha o teste. Ligar depois de preparar o cenário."""

    def ligar() -> None:
        from app.certificates import service as certificados

        async def proibido(*_args, **_kwargs):
            raise AssertionError("certificado aberto antes da trava")

        async def rede(*, url, corpo, timeout_s):
            raise AssertionError("foi à rede antes da trava")

        monkeypatch.setattr(certificados, "abrir_para_uso", proibido)
        transporte_falso["impl"] = rede

    return ligar


class TestProducao:
    async def test_emissao_travada_antes_de_numero_certificado_e_rede(
        self, cliente, tenant, sem_efeito
    ) -> None:
        await mudar(Tenant, api_key_escopos=["leitura", "emissao", "producao"])
        sem_efeito()
        for extra in ({}, {"contingencia_offline": True}):
            resposta = await emitir(cliente, tenant, ambiente="producao", **extra)
            assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", resposta.text
        assert await todos(NumeracaoIdentidade) == [] and await todos(Invoice) == []

    async def test_habilitada_vai_ao_endereco_de_producao(
        self, cliente, tenant, transporte_falso
    ) -> None:
        from app.dce import servicos

        await mudar(
            Tenant, producao_modelos=["dce"], api_key_escopos=["leitura", "emissao", "producao"]
        )
        urls: list[str] = []

        async def autoriza(*, url, corpo, timeout_s):
            urls.append(url)
            return c.ret_dce(c.chave_do_envio(corpo)).replace(b"<tpAmb>2", b"<tpAmb>1")

        transporte_falso["impl"] = autoriza
        resposta = await emitir(cliente, tenant, ambiente="producao")
        assert resposta.json()["autorizado"] is True, resposta.text
        assert urls == [servicos.url(servicos.AUTORIZACAO, tp_amb="1")]
        assert "homologacao" not in urls[0]
        contador = await unico(NumeracaoIdentidade)
        identidade = (contador.modelo, contador.cnpj_emitente, contador.serie, contador.ambiente)
        assert identidade == (99, c.CNPJ, 1, "1"), "produção não divide a sequência da homologação"

    async def test_cancelamento_travado_na_v1_e_na_v2(
        self, cliente, tenant, transporte_falso, sem_efeito
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        await _em_producao()
        sem_efeito()
        v1 = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        assert v1.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", v1.text
        pela_v2 = await evento_v2(cliente, tenant, referencia)
        assert pela_v2.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", pela_v2.text
        assert await todos(NfeEvento) == [] and await todos(EventoV2) == []

    async def test_repeticao_do_cancelamento_registrado_nao_passa_pela_trava(
        self, cliente, tenant, transporte_falso, sem_efeito
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _corpo: c.ret_evento(chave))
        assert (await evento_v2(cliente, tenant, referencia)).json()["estado"] == "registrado"
        await _em_producao()
        sem_efeito()
        v1 = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        assert (v1.json()["aceito"], v1.json()["duplicado"]) == (True, True), v1.text
        assert (await evento_v2(cliente, tenant, referencia)).status_code == 200

    async def test_contingencia_travada(
        self, cliente, tenant, transporte_falso, sem_efeito
    ) -> None:
        chave = (await emitir(cliente, tenant, contingencia_offline=True)).json()["chave"]
        await _em_producao()
        sem_efeito()
        resposta = await post(cliente, tenant, f"/v1/contingencia/{chave}/transmitir")
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", resposta.text

    async def test_consulta_em_producao_exige_o_escopo_de_emissao(
        self, cliente, tenant, transporte_falso, sem_efeito
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        cair(transporte_falso)
        assert (await evento_v2(cliente, tenant, referencia)).status_code == 504
        await mudar(DocumentoV2, estado="situacao_incerta")
        await _em_producao(api_key_escopos=None)
        sem_efeito()
        base = f"/v2/dce/documentos/{referencia}"
        for rota in (
            f"/v1/dce/{chave}/consultar",
            f"{base}/reconsultar",
            f"{base}/eventos/cancel-0001/reconsultar",
        ):
            resposta = await post(cliente, tenant, rota)
            assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE", (rota, resposta.text)

    async def test_status_em_producao_exige_o_escopo_de_emissao(
        self, cliente, tenant, sem_efeito
    ) -> None:
        await mudar(Tenant, api_key_escopos=["leitura"])
        sem_efeito()
        resposta = await cliente.get(
            "/v1/dce/status?uf=PR&ambiente=producao", headers=tenant["cabecalho"]
        )
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE", resposta.text


class TestIdempotenciaEEnvioUnico:
    async def test_sem_a_chave_e_422(self, cliente, tenant) -> None:
        resposta = await cliente.post("/v1/dce/emitir", json=_pedido(), headers=tenant["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert await todos(FiscalDocument) == []

    async def test_repetir_devolve_a_gravada_sem_reenviar_e_outro_corpo_e_conflito(
        self, cliente, tenant, transporte_falso
    ) -> None:
        enviados: list[bytes] = []
        responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)), enviados)
        primeira = await emitir(cliente, tenant, "idem-dce-0001")
        segunda = await emitir(cliente, tenant, "idem-dce-0001")
        assert segunda.status_code == 200 and segunda.json() == primeira.json()
        assert len(enviados) == 1
        outro = await emitir(cliente, tenant, "idem-dce-0001", serie=2)
        assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        assert (await unico(Invoice)).status == StatusFatura.AUTORIZADA
        await remover((await unico(FiscalDocument)).id)
        removida = await emitir(cliente, tenant, "idem-dce-0001")
        assert removida.status_code == 404, removida.text
        assert len(enviados) == 1

    @pytest.mark.parametrize(
        ("consulta", "fatura"),
        [("100", StatusFatura.AUTORIZADA), ("217", StatusFatura.REJEITADA)],
    )
    async def test_soap_fault_deixa_a_fatura_pendente_ate_a_consulta(
        self, cliente, tenant, transporte_falso, consulta: str, fatura: StatusFatura
    ) -> None:
        """A recusa do envelope não é veredito sobre a DC-e: a repetição mostra a incerteza e não reenvia."""
        enviados: list[bytes] = []
        responder(transporte_falso, lambda _c: FAULT, enviados)
        recusada = await emitir(cliente, tenant, "idem-dce-fault")
        chave = (await unico(FiscalDocument)).chave
        rota = f"/v1/dce/{chave}/consultar"
        assert recusada.status_code == 504, recusada.text
        assert recusada.json()["pode_ter_sido_processada"] is True
        assert recusada.json()["proxima_acao"] == f"POST {rota}"
        assert (await unico(Invoice)).status == StatusFatura.PENDENTE
        repetida = (await emitir(cliente, tenant, "idem-dce-fault")).json()
        assert (repetida["chave"], repetida["cstat"]) == (chave, None)
        assert (repetida["sem_confirmacao"], repetida["proxima_acao"]) == (True, f"POST {rota}")
        assert len(enviados) == 1
        responder(
            transporte_falso,
            lambda _c: c.ret_cons_sit(chave, cstat=consulta, com_protocolo=consulta == "100"),
        )
        situacao = (await post(cliente, tenant, rota)).json()
        assert (situacao["cstat"], situacao["sem_confirmacao"]) == (consulta, False)
        assert (await unico(Invoice)).status == fatura
        # Depois da consulta, a repetição devolve o desfecho gravado.
        assert (await emitir(cliente, tenant, "idem-dce-fault")).json() == situacao

    async def test_contingencia_repetida_devolve_a_mesma(
        self, cliente, tenant, transporte_falso
    ) -> None:
        primeira = await emitir(cliente, tenant, "idem-dce-off1", contingencia_offline=True)
        segunda = await emitir(cliente, tenant, "idem-dce-off1", contingencia_offline=True)
        assert segunda.json() == primeira.json(), segunda.text
        assert primeira.json()["proxima_acao"].startswith("POST /v1/contingencia/")
        assert len(await todos(DocumentoContingencia)) == 1

    @pytest.mark.parametrize("primeiro_offline", [False, True])
    async def test_o_modo_de_emissao_nao_faz_outro_pedido(
        self, cliente, tenant, transporte_falso, primeiro_offline: bool
    ) -> None:
        """A mesma declaração refeita no outro modo é a mesma: devolve a gravada, sem emitir a segunda."""
        enviados: list[bytes] = []
        responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)), enviados)
        primeira = await emitir(
            cliente, tenant, "idem-dce-modo", contingencia_offline=primeiro_offline
        )
        segunda = await emitir(
            cliente, tenant, "idem-dce-modo", contingencia_offline=not primeiro_offline
        )
        assert segunda.status_code == 200 and segunda.json() == primeira.json(), segunda.text
        assert len(enviados) == (0 if primeiro_offline else 1)
        assert len(await todos(FiscalDocument)) == 1

    async def test_chave_de_outro_documento_e_conflito(
        self, cliente, tenant, transporte_falso
    ) -> None:
        responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        assert (await emitir(cliente, tenant, "idem-dce-tipo")).status_code == 200
        await mudar(Invoice, tipo_documento=TipoDocumento.NFE)
        outro = await emitir(cliente, tenant, "idem-dce-tipo")
        assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    async def test_gravada_em_voo_antes_da_rede_e_sem_trava_durante_ela(
        self, cliente, tenant, transporte_falso
    ) -> None:
        vistos: dict = {}

        async def autoriza(*, url, corpo, timeout_s):
            vistos["documento"] = await unico(FiscalDocument)
            vistos["travas"] = await _travas_de_aplicacao()
            vistos["repetida"] = await emitir(cliente, tenant, "idem-dce-voo1")
            return c.ret_dce(c.chave_do_envio(corpo))

        transporte_falso["impl"] = autoriza
        resposta = await emitir(cliente, tenant, "idem-dce-voo1")
        assert resposta.json()["autorizado"] is True, resposta.text
        assert vistos["documento"].codigo_status == "SEM_CONF"
        assert vistos["travas"] == 0
        assert vistos["repetida"].status_code == 409
        assert vistos["repetida"].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert len(await todos(FiscalDocument)) == 1

    async def test_reserva_vencida_mostra_a_incerteza_e_nao_reenvia(
        self, cliente, tenant, transporte_falso
    ) -> None:
        from app.core.retorno_de_evento import EM_VOO

        cair(transporte_falso)
        assert (await emitir(cliente, tenant, "idem-dce-cai1")).status_code == 504
        await mudar(
            FiscalDocument,
            mensagem_status=EM_VOO,
            updated_at=datetime.now(UTC) - timedelta(minutes=4),
        )
        enviados: list[bytes] = []
        responder(transporte_falso, lambda _corpo: b"", enviados)
        repetida = await emitir(cliente, tenant, "idem-dce-cai1")
        assert repetida.status_code == 200 and repetida.json()["sem_confirmacao"] is True
        assert enviados == []

    async def test_circuito_aberto_devolve_numero_e_chave(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        with monkeypatch.context() as remendo:
            _circuito_aberto(remendo)
            resposta = await emitir(cliente, tenant, "idem-dce-abre")
        assert resposta.json()["pode_ter_sido_processada"] is False, resposta.text
        assert await todos(FiscalDocument) == [] and await todos(Invoice) == []
        responder(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
        assert (await emitir(cliente, tenant, "idem-dce-abre")).json()["numero"] == 1

    async def test_cancelada_fecha_a_fatura_e_nao_devolve_o_100(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await autorizada(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _corpo: c.ret_evento(chave))
        await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        assert (await unico(Invoice)).status == StatusFatura.CANCELADA
        atual = (await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])).json()
        assert (atual["cstat"], atual["autorizado"], atual["cancelado"]) == (None, False, True)
        assert atual["motivo"] == "Evento 135"

    async def test_repeticao_do_que_nunca_saiu_confere_a_producao_de_novo(
        self, cliente, tenant, monkeypatch, sem_efeito
    ) -> None:
        """Circuito aberto: nada saiu nem ficou gravado. Com a produção desligada depois, a mesma chave é recusada."""
        await mudar(
            Tenant, producao_modelos=["dce"], api_key_escopos=["leitura", "emissao", "producao"]
        )
        with monkeypatch.context() as remendo:
            _circuito_aberto(remendo)
            aberta = await emitir(cliente, tenant, "idem-dce-prod", ambiente="producao")
        assert aberta.json()["pode_ter_sido_processada"] is False, aberta.text
        await mudar(Tenant, producao_modelos=[])
        sem_efeito()
        repetida = await emitir(cliente, tenant, "idem-dce-prod", ambiente="producao")
        assert repetida.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", repetida.text
        assert await todos(NumeracaoIdentidade) == [] and await todos(FiscalDocument) == []

    async def test_cancelamento_que_nunca_saiu_confere_a_producao_de_novo(
        self, cliente, tenant, transporte_falso, monkeypatch, sem_efeito
    ) -> None:
        chave = await autorizada(cliente, tenant, transporte_falso)
        await _em_producao(producao_modelos=["dce"])
        rota = f"/v1/dce/{chave}/cancelar"
        with monkeypatch.context() as remendo:
            _circuito_aberto(remendo)
            aberto = await post(cliente, tenant, rota, JUSTIFICATIVA)
        assert aberto.json()["pode_ter_sido_processada"] is False, aberto.text
        await mudar(Tenant, producao_modelos=[])
        sem_efeito()
        repetido = await post(cliente, tenant, rota, JUSTIFICATIVA)
        assert repetido.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", repetido.text


@pytest.fixture
def usar_cota(app_teste):
    """Troca a cota da rota pela dada; desfeito no fim do teste."""

    def trocar(cota: EmissaoCota) -> None:
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota

    yield trocar
    app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)


class TestCota:
    """A mesma cota da NF-e v1 e do /v2: por tenant e consumidor, com o limitador falhando fechado."""

    async def test_excedida_recusa_antes_de_certificado_numero_e_rede(
        self, cliente, tenant, usar_cota, transporte_falso, sem_efeito
    ) -> None:
        cota = EmissaoCota.padrao(limite=1)
        usar_cota(cota)
        await autorizada(cliente, tenant, transporte_falso)
        sem_efeito()
        for extra in ({}, {"contingencia_offline": True}):
            excedida = await emitir(cliente, tenant, **extra)
            assert excedida.status_code == 429, excedida.text
            assert excedida.json()["codigo"] == "COTA_EXCEDIDA"
        assert (await unico(NumeracaoIdentidade)).proximo_numero == 2
        assert len(await todos(Invoice)) == 1

    async def test_limitador_fora_do_ar_falha_fechado(
        self, cliente, tenant, usar_cota, sem_efeito
    ) -> None:
        class SemStorage:
            async def incrementar(self, *_args, **_kwargs):
                raise ConnectionError(SEGREDO)

        cota = EmissaoCota.padrao(armazenamento=SemStorage())
        usar_cota(cota)
        sem_efeito()
        resposta = await emitir(cliente, tenant)
        assert resposta.status_code == 503, resposta.text
        assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"
        assert "host-interno" not in resposta.text
        assert await todos(NumeracaoIdentidade) == []

    async def test_repeticao_nao_gasta_nem_e_barrada(
        self, cliente, tenant, usar_cota, transporte_falso
    ) -> None:
        cota = EmissaoCota.padrao(limite=2)
        usar_cota(cota)
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        primeira = await emitir(cliente, tenant, "idem-dce-cota")
        # Três repetições não gastam: a segunda emissão ainda cabe, e a terceira não.
        for _ in range(3):
            assert (await emitir(cliente, tenant, "idem-dce-cota")).json() == primeira.json()
        assert (await emitir(cliente, tenant)).status_code == 200
        assert (await emitir(cliente, tenant)).status_code == 429
        # Com a cota esgotada, a repetição continua devolvendo o gravado.
        repetida = await emitir(cliente, tenant, "idem-dce-cota")
        assert repetida.status_code == 200 and repetida.json() == primeira.json()


async def _travas_de_aplicacao() -> int:
    """`pg_advisory_xact_lock` em mãos de qualquer sessão deste banco, agora."""
    consulta = (
        "select count(*) from pg_locks where locktype = 'advisory' and granted and database = "
        "(select oid from pg_database where datname = current_database())"
    )
    async with obter_sessionmaker()() as outra:
        return int(await outra.scalar(text(consulta)))


class TestEventoReservado:
    async def test_segundo_pedido_durante_a_rede_nao_envia_e_nenhuma_trava_fica_aberta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        enviados: list[bytes] = []
        vistos: dict = {}

        async def registra(*, url, corpo, timeout_s):
            enviados.append(corpo)
            assert len(enviados) == 1, "o segundo pedido foi à rede"
            vistos["travas"] = await _travas_de_aplicacao()
            vistos["v1"] = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
            vistos["v2"] = await evento_v2(cliente, tenant, referencia, "cancel-0002")
            return c.ret_evento(chave)

        transporte_falso["impl"] = registra
        resposta = await evento_v2(cliente, tenant, referencia)
        assert resposta.json()["estado"] == "registrado", resposta.text
        assert len(enviados) == 1 and vistos["travas"] == 0
        for rota in ("v1", "v2"):
            assert vistos[rota].status_code == 409, vistos[rota].text
            assert vistos[rota].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert len(await todos(EventoV2)) == 1

    async def test_reserva_solta_depois_da_queda_e_o_mesmo_pedido_vai_de_novo(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await autorizada(cliente, tenant, transporte_falso)
        rota = f"/v1/dce/{chave}/cancelar"
        cair(transporte_falso)
        assert (await post(cliente, tenant, rota, JUSTIFICATIVA)).status_code == 504
        assert (await unico(NfeEvento)).reservado_ate is None
        responder(transporte_falso, lambda _corpo: c.ret_evento(chave))
        assert (await post(cliente, tenant, rota, JUSTIFICATIVA)).json()["aceito"] is True

    @pytest.mark.parametrize("queda", [False, True], ids=["135", "queda"])
    async def test_v2_consulta_que_fecha_o_evento_durante_a_rede_vale(
        self, cliente, tenant, transporte_falso, queda: bool
    ) -> None:
        """O rollback do serviço expira os objetos da sessão: a resposta sai inteira, com a prova da consulta."""
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)

        async def sefaz(*, url, corpo, timeout_s):
            if b"consSitDCe" in corpo:
                proc = c.proc_evento((await unico(NfeEvento)).xml_evento, chave)
                return c.ret_cons_sit(chave, cstat="101", eventos=proc)
            consulta = await post(cliente, tenant, f"/v1/dce/{chave}/consultar")
            assert consulta.json()["cancelado"] is True, consulta.text
            if queda:
                raise TimeoutError
            return c.ret_evento(chave)

        transporte_falso["impl"] = sefaz
        resposta = await evento_v2(cliente, tenant, referencia)
        if queda:
            assert resposta.status_code == 504, resposta.text
            resposta = await evento_v2(cliente, tenant, referencia)
        assert resposta.json()["estado"] == "registrado", resposta.text
        assert resposta.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
        assert (await unico(DocumentoV2)).estado == "cancelado"

    async def test_v2_reconsulta_do_evento_durante_o_envio_decide(
        self, cliente, tenant, transporte_falso
    ) -> None:
        """A reconsulta do evento grava `registrado` e avisa; a resposta atrasada não grava nem avisa de novo."""
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        rota = f"/v2/dce/documentos/{referencia}/eventos/cancel-0001/reconsultar"

        async def sefaz(*, url, corpo, timeout_s):
            if b"consSitDCe" in corpo:
                proc = c.proc_evento((await unico(NfeEvento)).xml_evento, chave)
                return c.ret_cons_sit(chave, cstat="101", eventos=proc)
            assert (await post(cliente, tenant, rota)).json()["estado"] == "registrado"
            return c.ret_evento(chave)

        transporte_falso["impl"] = sefaz
        resposta = await evento_v2(cliente, tenant, referencia)
        assert resposta.json()["estado"] == "registrado", resposta.text
        # Um aviso da emissão e dois do cancelamento (evento registrado e estado alterado).
        assert (await unico(DocumentoV2)).sequencia_aviso == 3

    async def test_desfecho_sem_prova_de_outra_tentativa_responde_em_andamento(
        self, cliente, tenant, transporte_falso
    ) -> None:
        chave = await autorizada(cliente, tenant, transporte_falso)

        async def rejeitado(*, url, corpo, timeout_s):
            await gravar((await unico(NfeEvento)).id, NfeEvento, cstat="501")
            return c.ret_evento(chave, cstat="594", protocolo=None)

        transporte_falso["impl"] = rejeitado
        resposta = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        assert resposta.status_code == 409, resposta.text
        assert (await unico(NfeEvento)).cstat == "501"

    @pytest.mark.parametrize(
        "retorno", [{}, {"cstat": "501", "protocolo": None}], ids=["135", "rejeicao"]
    )
    async def test_retorno_fora_do_xsd_fica_guardado_e_nao_sai_na_resposta(
        self, cliente, tenant, transporte_falso, retorno: dict
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        bruto = b"<verAplic>PR</verAplic><xBruto>segredo</xBruto>"
        responder(
            transporte_falso,
            lambda _corpo: c.ret_evento(chave, **retorno).replace(
                b"<verAplic>PR</verAplic>", bruto
            ),
        )
        for resposta in (
            await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA),
            await evento_v2(cliente, tenant, referencia),
        ):
            assert resposta.status_code == 504, resposta.text
            assert "segredo" not in resposta.text
        gravado = await unico(NfeEvento)
        assert gravado.cstat is None and "<xBruto>segredo</xBruto>" in gravado.motivo
        assert (await unico(EventoV2)).estado == "situacao_incerta"

    async def test_circuito_aberto_nao_deixa_intencao(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
        _circuito_aberto(monkeypatch)
        v1 = await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        pela_v2 = await evento_v2(cliente, tenant, referencia)
        for resposta in (v1, pela_v2):
            assert resposta.json()["pode_ter_sido_processada"] is False, resposta.text
        assert await todos(NfeEvento) == [] and await todos(EventoV2) == []

    async def test_falha_ao_gravar_o_desfecho_solta_a_reserva(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.dce import servico

        chave = await autorizada(cliente, tenant, transporte_falso)
        responder(transporte_falso, lambda _corpo: c.ret_evento(chave))

        def falha(*_args):
            raise RuntimeError("falha ao gravar")

        monkeypatch.setattr(servico, "_marcar_cancelada", falha)
        with pytest.raises(RuntimeError, match="falha ao gravar"):
            await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA)
        gravado = await unico(NfeEvento)
        assert (gravado.cstat, gravado.reservado_ate) == (None, None)


class TestNumero:
    async def _tentar(self, cliente, tenant, anterior: str, **extra):
        corpo = v2.pedido(ambiente="homologacao", substitui_referencia=anterior, **extra)
        return await v2._emitir(cliente, tenant, corpo)

    @pytest.mark.parametrize("falha", ["fault", "queda"])
    async def test_sem_prova_o_numero_nao_volta_e_o_217_o_libera(
        self, cliente, tenant, transporte_falso, falha: str
    ) -> None:
        corpo = v2.pedido(ambiente="homologacao")
        if falha == "fault":
            responder(transporte_falso, lambda _c: FAULT)
        else:
            cair(transporte_falso)
        await v2._emitir(cliente, tenant, corpo)
        ref = corpo["referencia"]
        await mudar(DocumentoV2, estado="erro_envio")
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        presa = await self._tentar(cliente, tenant, ref)
        assert presa.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", presa.text

        chave = (await unico(FiscalDocument)).chave
        responder(
            transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="217", com_protocolo=False)
        )
        await post(cliente, tenant, f"/v2/dce/documentos/{ref}/reconsultar")
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        nova = await self._tentar(cliente, tenant, ref)
        assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", 1), nova.text

    @pytest.mark.parametrize("cstat", ["451", "452", "453"])
    async def test_numero_ocupado_nao_volta_nem_depois_do_217(
        self, cliente, tenant, transporte_falso, cstat: str
    ) -> None:
        """B06-10, B06-20 e B06-30: a DC-e guardada (ou cancelada) lá pode ter outra chave, e a consulta da nossa dá 217."""
        corpo = v2.pedido(ambiente="homologacao")
        ref = corpo["referencia"]
        responder(
            transporte_falso,
            lambda e: c.ret_dce(c.chave_do_envio(e), cstat=cstat, com_protocolo=False),
        )
        incerta = await v2._emitir(cliente, tenant, corpo)
        assert incerta.json()["estado"] == "situacao_incerta", incerta.text
        assert incerta.json()["rejeicao"]["cStat"] == cstat
        presa = await self._tentar(cliente, tenant, ref)
        assert presa.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", presa.text

        chave = (await unico(FiscalDocument)).chave
        responder(
            transporte_falso, lambda _c: c.ret_cons_sit(chave, cstat="217", com_protocolo=False)
        )
        consultada = await post(cliente, tenant, f"/v2/dce/documentos/{ref}/reconsultar")
        assert consultada.json()["estado"] == "erro_envio", consultada.text
        assert consultada.json()["rejeicao"]["cStat"] == cstat
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        nova = await self._tentar(cliente, tenant, ref)
        assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", 2), nova.text
        # A marca não sai: nem outra reconsulta, nem a emissão seguinte devolvem o número 1.
        assert (await post(cliente, tenant, f"/v2/dce/documentos/{ref}/reconsultar")).json()[
            "rejeicao"
        ]["cStat"] == cstat
        seguinte = await v2._emitir(cliente, tenant, v2.pedido(ambiente="homologacao"))
        assert seguinte.json()["numero"] == 3, seguinte.text

    @pytest.mark.parametrize("com_protocolo", [True, False])
    async def test_453_que_a_consulta_responde_101_nao_cede_o_numero(
        self, cliente, tenant, transporte_falso, com_protocolo: bool
    ) -> None:
        corpo = v2.pedido(ambiente="homologacao")
        ref = corpo["referencia"]
        responder(
            transporte_falso,
            lambda e: c.ret_dce(c.chave_do_envio(e), cstat="453", com_protocolo=False),
        )
        await v2._emitir(cliente, tenant, corpo)
        chave = (await unico(FiscalDocument)).chave
        responder(
            transporte_falso,
            lambda _c: c.ret_cons_sit(chave, cstat="101", com_protocolo=com_protocolo),
        )
        consultada = await post(cliente, tenant, f"/v2/dce/documentos/{ref}/reconsultar")
        assert consultada.json()["estado"] == "situacao_incerta", consultada.text
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        presa = await self._tentar(cliente, tenant, ref)
        assert presa.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", presa.text
        seguinte = await v2._emitir(cliente, tenant, v2.pedido(ambiente="homologacao"))
        assert seguinte.json()["numero"] == 2, seguinte.text

    async def test_fault_que_a_consulta_prova_autorizada(
        self, cliente, tenant, transporte_falso
    ) -> None:
        corpo = v2.pedido(ambiente="homologacao")
        responder(transporte_falso, lambda _c: FAULT)
        await v2._emitir(cliente, tenant, corpo)
        chave = (await unico(FiscalDocument)).chave
        responder(transporte_falso, lambda _c: c.ret_cons_sit(chave))
        rota = f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"
        assert (await post(cliente, tenant, rota)).json()["estado"] == "autorizado"

    async def test_rejeitada_de_outra_serie_ou_outro_assinante_nao_cede_o_numero(
        self, cliente, tenant, transporte_falso
    ) -> None:
        responder(
            transporte_falso,
            lambda e: c.ret_dce(c.chave_do_envio(e), cstat="215", com_protocolo=False),
        )
        outra_serie = v2.pedido(ambiente="homologacao", serie=3)
        await v2._emitir(cliente, tenant, outra_serie)
        chave = (await unico(FiscalDocument)).chave
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        await v2._emitir(cliente, tenant, v2.pedido(ambiente="homologacao"))
        nova = await self._tentar(cliente, tenant, outra_serie["referencia"])
        assert (nova.json()["serie"], nova.json()["numero"]) == (1, 2), nova.text

        await mudar(FiscalDocument, serie="1")
        await mudar(DocumentoV2, substitui_referencia=None)
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(FiscalDocument)
                .where(FiscalDocument.chave == chave)
                .values(chave=chave[:6] + c.CNPJ_OUTRO + chave[20:])
            )
            await outra.commit()
        nova = await self._tentar(cliente, tenant, outra_serie["referencia"])
        assert nova.json()["numero"] == 3, nova.text

    async def test_rejeitada_de_outro_ambiente_nao_cede_o_numero(
        self, cliente, tenant, transporte_falso
    ) -> None:
        rejeitada = v2.pedido(cenario_simulacao="rejeitar")
        await v2._emitir(cliente, tenant, rejeitada)
        await mudar(FiscalDocument, ambiente="producao")
        await mudar(DocumentoV2, ambiente="producao")
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        nova = await self._tentar(cliente, tenant, rejeitada["referencia"])
        assert nova.json()["numero"] == 2, nova.text

    async def test_circuito_aberto_no_v2_cede_o_numero(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        corpo = v2.pedido(ambiente="homologacao")
        with monkeypatch.context() as remendo:
            _circuito_aberto(remendo)
            await v2._emitir(cliente, tenant, corpo)
        responder(transporte_falso, lambda e: c.ret_dce(c.chave_do_envio(e)))
        nova = await self._tentar(cliente, tenant, corpo["referencia"])
        assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", 1), nova.text


async def test_texto_da_excecao_nao_sai_em_rota_nenhuma(cliente, tenant, transporte_falso) -> None:
    referencia, chave = await autorizada_v2(cliente, tenant, transporte_falso)
    cair(transporte_falso)
    corpo = v2.pedido(ambiente="homologacao")
    respostas = [
        await emitir(cliente, tenant),
        await v2._emitir(cliente, tenant, corpo),
        await post(cliente, tenant, f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"),
        await post(cliente, tenant, f"/v1/dce/{chave}/consultar"),
        await post(cliente, tenant, f"/v1/dce/{chave}/cancelar", JUSTIFICATIVA),
    ]
    assert {r.status_code for r in respostas} == {504}
    for documento in await todos(FiscalDocument):
        respostas.append(
            await cliente.get(f"/v1/dce/{documento.chave}", headers=tenant["cabecalho"])
        )
    # O circuito conta as quedas acima; o evento e o status têm de cair na rede, não nele.
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    respostas.append(await evento_v2(cliente, tenant, referencia))
    off = (await emitir(cliente, tenant, contingencia_offline=True)).json()["chave"]
    respostas.append(await post(cliente, tenant, f"/v1/contingencia/{off}/transmitir"))
    respostas.append(await cliente.get(f"/v1/contingencia/{off}", headers=tenant["cabecalho"]))
    assert respostas[-1].json()["ultimo_motivo"] == "sem resposta do autorizador"
    respostas.append(await cliente.get("/v1/dce/status?uf=PR", headers=tenant["cabecalho"]))
    for resposta in respostas:
        assert "host-interno" not in resposta.text, resposta.text
        assert "circuito" not in resposta.text
