"""O que se confere antes de enviar o cancelamento do CT-e (`app.cte.cancelamento`), pelas rotas.

- **168 h** (Ajuste SINIEF 09/2007, cl. 14ª; MOC CT-e 4.00, O06): avisa e envia; a UF pode aceitar fora do prazo;
- **MDF-e autorizado** (Q15, 528) e **comprovante de entrega** (Q16, 862): recusa antes da rede o que está provado,
  avisa e envia o que está sem desfecho.

PostgreSQL real e transporte falso: nada fala com a SEFAZ. O relógio do prazo é fixado em cada teste.
"""

# ruff: noqa: F811 - as fixtures importadas reaparecem como parâmetro

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_emissao, transportes_consulta
from app.cte import cancelamento
from app.cte import eventos_prestacao as ev
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.transporte import ErroTransporte
from app.tenants import chaves
from sqlalchemy import select

from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA as JUSTIFICATIVA_V2,
)
from tests.contrato_v2_transportes_comum import autorizado, emitir, pedido, pedir, preparar
from tests.cte_comum import CHAVE_NFE
from tests.mdfe_comum import CHAVES_CTE, documento_prestador
from tests.test_cte_evento_rotas import (  # noqa: F401 - fixtures
    CHAVE,
    cancelar,
    capturar,
    circuitos_limpos,
    documento_cte,
    endpoints,
    ret_evento,
)
from tests.test_mdfe_evento_rotas import endpoint_emissao  # noqa: F401 - fixture
from tests.test_mdfe_transmissao import CHAVE_MDFE, payload, ret_mdfe

#: `dhRecbto` do CT-e de `documento_cte` (2026-12-03T10:00:00-03:00) mais 168 horas.
PRAZO = datetime.fromisoformat("2026-12-10T10:00:00-03:00")
UM_SEGUNDO = timedelta(seconds=1)
PROTOCOLO_CTE = "135260000000001"


@pytest.fixture
def relogio(monkeypatch):
    """Fixa o relógio do prazo; sem chamada, um dia depois da autorização."""

    def fixar(instante: datetime = PRAZO - timedelta(days=6)) -> None:
        monkeypatch.setattr(cancelamento, "agora", lambda: instante)

    fixar()
    return fixar


@pytest.fixture
async def mdfe_com_o_cte(
    cliente,
    tenant_pronto,
    transporte_falso,
    documento_cte,
    endpoint_emissao,
) -> None:
    """Um MDF-e autorizado, emitido pela rota, que relaciona o CT-e do teste."""
    transporte_falso["resposta"] = ret_mdfe()
    descarga = {"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_cte": [CHAVE, CHAVES_CTE[0]]}
    emitido = await cliente.post(
        "/v1/transportes/mdfe/emitir",
        json=payload(**documento_prestador(descargas=[descarga])),
        headers=tenant_pronto["cabecalho"],
    )
    assert emitido.status_code == 200, emitido.text


async def _doc(sessao_db, chave: str = CHAVE) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


async def _evento(sessao_db, chave: str, tipo: str, *, sequencia: int = 1, **campos) -> None:
    """Evento gravado no documento: `cstat` nulo é a tentativa sem resposta."""
    documento = await _doc(sessao_db, chave)
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
            **campos,
        )
    )
    await sessao_db.commit()


async def _alterar(sessao_db, chave: str, **campos) -> None:
    documento = await _doc(sessao_db, chave)
    for nome, valor in campos.items():
        setattr(documento, nome, valor)
    await sessao_db.commit()


def _codigos(resposta) -> list[str]:
    assert resposta.status_code == 200, resposta.text
    return [aviso["codigo"] for aviso in resposta.json()["avisos"]]


def _recusa(resposta, enviados: list, *trechos: str) -> None:
    assert resposta.status_code == 409, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    texto = f"{corpo['detail']} {corpo['proxima_acao']}"
    assert not [trecho for trecho in trechos if trecho not in texto], texto
    assert enviados == []


class TestPrazo:
    @pytest.mark.parametrize(
        ("instante", "avisa"),
        [
            (PRAZO - UM_SEGUNDO, False),
            (PRAZO, False),
            (PRAZO + UM_SEGUNDO, True),
            (PRAZO.astimezone(UTC), False),
            ((PRAZO + UM_SEGUNDO).astimezone(UTC), True),
        ],
    )
    async def test_limite_das_168_horas_em_qualquer_fuso(
        self,
        instante,
        avisa,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
    ) -> None:
        _estado, enviados = capturar
        relogio(instante)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert _codigos(resposta) == (["CANCELAMENTO_CTE_FORA_DO_PRAZO"] if avisa else [])
        assert resposta.json()["aceito"] is True and len(enviados) == 1

    async def test_aviso_traz_o_prazo_final_a_fonte_e_a_proxima_acao_na_rejeicao_220(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("220", motivo="Rejeicao: mais de 7 dias", protocolo=None)
        relogio(PRAZO + UM_SEGUNDO)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["cstat"], resposta.json()["aceito"]) == ("220", False)
        [aviso] = resposta.json()["avisos"]
        assert "2026-12-10T10:00:00-03:00" in aviso["mensagem"]
        assert "peça a liberação à SEFAZ" in aviso["mensagem"]
        assert "Ajuste SINIEF 09/2007, cláusula 14ª" in aviso["fonte"]

    async def test_cancelamento_ja_registrado_repete_depois_do_prazo_sem_aviso(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
    ) -> None:
        _estado, enviados = capturar
        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []
        relogio(PRAZO + timedelta(days=30))

        repetido = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert _codigos(repetido) == [] and repetido.json()["duplicado"] is True
        assert len(enviados) == 1

    async def test_protocolo_sem_data_nao_inventa_prazo(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        documento = await _doc(sessao_db)
        xml = documento.xml_autorizado.replace("<dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>", "")
        assert xml != documento.xml_autorizado
        await _alterar(sessao_db, CHAVE, xml_autorizado=xml)
        relogio(PRAZO + timedelta(days=30))

        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []

    def test_relogio_padrao_tem_fuso(self) -> None:
        assert cancelamento.agora().tzinfo is UTC


class TestMDFe:
    async def test_mdfe_autorizado_recusa_antes_da_rede_e_diz_qual(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        relogio(PRAZO + UM_SEGUNDO)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        _recusa(resposta, enviados, "rejeição 528", CHAVE_MDFE, "/v1/transportes/mdfe/")
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []

    async def test_mdfe_cancelado_nao_impede(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        await _alterar(sessao_db, CHAVE_MDFE, cancelado_em=datetime.now(UTC))

        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []

    async def test_mdfe_encerrado_continua_impedindo_e_nao_manda_cancelar_o_mdfe(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE_MDFE, "110112", cstat="135")

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        _recusa(resposta, enviados, f"encerrado {CHAVE_MDFE}", "K06", "não pode ser cancelado")
        assert "/v1/transportes/mdfe/" not in resposta.json()["proxima_acao"]

    async def test_cancelamento_do_mdfe_recusado_nao_libera(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE_MDFE, "110111", cstat="220")

        _recusa(await cancelar(cliente, tenant_pronto["cabecalho"]), enviados, CHAVE_MDFE)

    @pytest.mark.parametrize("cstat", [None, "631"])
    async def test_cancelamento_do_mdfe_sem_prova_so_avisa(
        self,
        cstat,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE_MDFE, "110111", cstat=cstat)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert _codigos(resposta) == ["CTE_EM_MDFE_A_CONFIRMAR"] and len(enviados) == 1
        assert CHAVE_MDFE in resposta.json()["avisos"][0]["mensagem"]

    async def test_consulta_que_disse_o_mdfe_cancelado_so_avisa(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        await _alterar(sessao_db, CHAVE_MDFE, resposta_bruta={"consulta_encerrada": "101"})

        codigos = _codigos(await cancelar(cliente, tenant_pronto["cabecalho"]))

        assert codigos == ["CTE_EM_MDFE_A_CONFIRMAR"]

    @pytest.mark.parametrize(
        ("status", "codigos"),
        [
            (status, ["CTE_EM_MDFE_A_CONFIRMAR"])
            for status in ("SEM_CONF", "100", "150", "204", "539", "103", "105")
        ]
        + [("215", []), (None, [])],
    )
    async def test_mdfe_sem_prova_de_autorizacao(
        self,
        status,
        codigos,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        await _alterar(sessao_db, CHAVE_MDFE, codigo_status=status, xml_autorizado=None)

        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == codigos

    async def test_encerramento_acusado_em_duplicidade_tambem_conta(
        self, cliente, tenant_pronto, mdfe_com_o_cte, capturar, relogio, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE_MDFE, "110112", cstat="631")

        _recusa(
            await cancelar(cliente, tenant_pronto["cabecalho"]), enviados, f"encerrado {CHAVE_MDFE}"
        )

    async def test_cancelamento_do_mdfe_que_voltou_218_so_avisa_e_manda_consultar(
        self, cliente, tenant_pronto, mdfe_com_o_cte, capturar, relogio, sessao_db
    ) -> None:
        """218 é o autorizador dizendo que o MDF-e já está cancelado: mandar cancelar de novo seria um laço."""
        await _evento(sessao_db, CHAVE_MDFE, "110111", cstat="218")

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert _codigos(resposta) == ["CTE_EM_MDFE_A_CONFIRMAR"]
        mensagem = resposta.json()["avisos"][0]["mensagem"]
        assert f"consulta?documento=mdfe&chave={CHAVE_MDFE}&uf=" in mensagem
        assert "/cancelar" not in mensagem

    async def test_cancelamento_do_mdfe_que_voltou_609_recusa_como_encerrado(
        self, cliente, tenant_pronto, mdfe_com_o_cte, capturar, relogio, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE_MDFE, "110111", cstat="609")

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        _recusa(resposta, enviados, f"encerrado {CHAVE_MDFE}", "não pode ser cancelado")
        assert "/cancelar" not in resposta.json()["proxima_acao"]

    async def test_recusa_anterior_do_cancelamento_do_cte_nao_desliga_a_conferencia(
        self, cliente, tenant_pronto, mdfe_com_o_cte, capturar, relogio, sessao_db
    ) -> None:
        """Só a tentativa sem resposta dispensa a recusa: a rejeitada já teve desfecho."""
        _estado, enviados = capturar
        await _evento(sessao_db, CHAVE, "110111", cstat="220")

        _recusa(await cancelar(cliente, tenant_pronto["cabecalho"]), enviados, "rejeição 528")

    @pytest.mark.parametrize(("horas_antes", "impede"), [(24, True), (25, False)])
    async def test_janela_da_busca_pela_emissao_do_cte(
        self,
        horas_antes,
        impede,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        """O MDF-e não sai mais de 24 h antes de um CT-e que ele lista (228 e 671): o mais antigo nem é lido."""
        emissao = (await _doc(sessao_db, CHAVE_MDFE)).emitido_em
        await _alterar(sessao_db, CHAVE, emitido_em=emissao + timedelta(hours=horas_antes))

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == (409 if impede else 200), resposta.text

    async def test_mdfe_de_outro_tenant_ambiente_ou_simulacao_nao_conta_nem_aparece(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        mdfe = await _doc(sessao_db, CHAVE_MDFE)
        dono, identificador, xml = mdfe.tenant_id, mdfe.id, mdfe.xml_assinado
        outro = Tenant(
            consumidor_id=(await sessao_db.get(Tenant, dono)).consumidor_id,
            slug="outra-empresa",
            nome="Outra Empresa",
            api_key_hash="0" * 64,
            api_key_prefix="outra",
        )
        sessao_db.add(outro)
        await sessao_db.commit()

        await _alterar(sessao_db, CHAVE_MDFE, tenant_id=outro.id)
        de_outra_empresa = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert _codigos(de_outra_empresa) == [] and CHAVE_MDFE not in de_outra_empresa.text
        assert xml and f"<chCTe>{CHAVE}</chCTe>" in xml

        # Os outros dois recortes, sobre o mesmo CT-e ainda não cancelado.
        cte = await _doc(sessao_db)
        cte.cancelado_em = None
        for evento in (await sessao_db.scalars(select(NfeEvento))).all():
            await sessao_db.delete(evento)
        await sessao_db.commit()
        await _alterar(sessao_db, CHAVE_MDFE, tenant_id=dono, ambiente="producao")
        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []

        cte = await _doc(sessao_db)
        cte.cancelado_em = None
        for evento in (await sessao_db.scalars(select(NfeEvento))).all():
            await sessao_db.delete(evento)
        sessao_db.add(
            DocumentoV2(
                tenant_id=dono,
                modelo="mdfe",
                referencia="simulado-0001",
                hash_pedido="0" * 64,
                ambiente="simulacao",
                estado="autorizado",
                calculo={},
                fiscal_document_id=identificador,
            )
        )
        await sessao_db.commit()
        await _alterar(sessao_db, CHAVE_MDFE, ambiente="homologacao")
        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []

    async def test_repeticao_de_cancelamento_sem_resposta_nao_e_recusada(
        self,
        cliente,
        tenant_pronto,
        mdfe_com_o_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        """O primeiro envio pode estar registrado: só a repetição resolve, com MDF-e ou sem."""
        estado, enviados = capturar
        await _alterar(sessao_db, CHAVE_MDFE, cancelado_em=datetime.now(UTC))
        estado["resposta"] = ErroTransporte("sem resposta")
        assert (await cancelar(cliente, tenant_pronto["cabecalho"])).status_code == 504
        await _alterar(sessao_db, CHAVE_MDFE, cancelado_em=None)
        estado["resposta"] = ret_evento()
        relogio(PRAZO + UM_SEGUNDO)

        repetido = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert _codigos(repetido) == ["CANCELAMENTO_CTE_FORA_DO_PRAZO"]
        assert repetido.json()["aceito"] is True and len(enviados) == 2


def _cancela_comprovante(protocolo: str) -> str:
    return ev.montar_cancelamento_comprovante(
        chave=CHAVE,
        cnpj=CHAVE[6:20],
        protocolo_cte=PROTOCOLO_CTE,
        protocolo_comprovante=protocolo,
        ambiente="2",
    ).decode("utf-8")


P1, P2 = "135260000000011", "135260000000012"


class TestComprovanteDeEntrega:
    async def _comprovante(self, sessao_db, protocolo: str = P1, *, sequencia: int = 1) -> None:
        await _evento(
            sessao_db,
            CHAVE,
            "110180",
            sequencia=sequencia,
            cstat="135",
            protocolo_evento=protocolo,
        )

    async def test_comprovante_registrado_recusa_antes_da_rede(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        await self._comprovante(sessao_db)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        _recusa(resposta, enviados, "rejeição 862", P1, f"{CHAVE}/comprovante-entrega/cancelar")

    async def test_comprovante_cancelado_nao_impede(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        await self._comprovante(sessao_db)
        await _evento(sessao_db, CHAVE, "110181", cstat="135", xml_evento=_cancela_comprovante(P1))

        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == []

    @pytest.mark.parametrize(("cstat", "enviado"), [(None, True), ("631", True), ("631", False)])
    async def test_cancelamento_do_comprovante_sem_prova_so_avisa(
        self,
        cstat,
        enviado,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        """Sem XML é o 631 de outra origem: não diz qual comprovante, e o registrado segue valendo."""
        _estado, enviados = capturar
        await self._comprovante(sessao_db)
        xml = _cancela_comprovante(P1) if enviado else None
        await _evento(sessao_db, CHAVE, "110181", cstat=cstat, xml_evento=xml)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        if enviado:
            assert _codigos(resposta) == ["COMPROVANTE_ENTREGA_A_CONFIRMAR"]
        else:
            _recusa(resposta, enviados, P1)

    async def test_um_comprovante_em_duvida_nao_libera_o_outro(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        _estado, enviados = capturar
        await self._comprovante(sessao_db)
        await self._comprovante(sessao_db, P2, sequencia=2)
        await _evento(sessao_db, CHAVE, "110181", xml_evento=_cancela_comprovante(P1))

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        _recusa(resposta, enviados, P2)
        assert P1 not in resposta.json()["detail"]

    @pytest.mark.parametrize(
        ("cstat", "codigos"),
        [
            (None, ["COMPROVANTE_ENTREGA_A_CONFIRMAR"]),
            ("631", ["COMPROVANTE_ENTREGA_A_CONFIRMAR"]),
            ("580", []),
        ],
    )
    async def test_comprovante_sem_prova_ou_recusado(
        self,
        cstat,
        codigos,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
    ) -> None:
        await _evento(sessao_db, CHAVE, "110180", cstat=cstat)

        assert _codigos(await cancelar(cliente, tenant_pronto["cabecalho"])) == codigos


@pytest.mark.parametrize("modelo", ["cte", "cte-simplificado", "cteos"])
async def test_v2_avisa_o_prazo_no_envio_e_a_repeticao_continua_respondendo(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso, relogio
) -> None:
    autorizador = await preparar(sessao_db, transporte_falso)
    doc = await autorizado(cliente, tenant_pronto, modelo)
    relogio(datetime.now(UTC) + timedelta(hours=169))
    dados = {"justificativa": JUSTIFICATIVA_V2}

    primeira = await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", dados)
    repetida = await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", dados)

    assert primeira.status_code == 201, primeira.text
    assert [a["codigo"] for a in primeira.json()["avisos"]] == ["CANCELAMENTO_CTE_FORA_DO_PRAZO"]
    assert (repetida.status_code, repetida.json()["estado"]) == (200, "registrado")
    assert repetida.json()["avisos"] == [] and autorizador.envios["evento"] == 1


async def test_v2_simulacao_recusa_o_cte_que_esta_no_mdfe_simulado(
    cliente, tenant_pronto, sessao_db, transporte_falso, relogio
) -> None:
    await preparar(sessao_db, transporte_falso)
    doc = await autorizado(cliente, tenant_pronto, "cte", ambiente="simulacao")
    prestador = documento_prestador()
    prestador["descargas"][0]["chaves_cte"] = [doc["chave"], CHAVES_CTE[0]]
    mdfe = await autorizado(cliente, tenant_pronto, "mdfe", ambiente="simulacao", **prestador)

    resposta = await pedir(
        cliente,
        tenant_pronto,
        "cte",
        doc["referencia"],
        "cancelamento",
        {"justificativa": JUSTIFICATIVA_V2},
    )

    assert resposta.status_code == 409, resposta.text
    assert mdfe["chave"] in resposta.json()["detail"]


# ------------------------------------------------------------- a próxima ação funciona como está escrita

_ACAO = re.compile(r"(GET|POST) (/v[12]/[^ ;]+?)(?=[.;,]?(?: |$))( com (?=\{))?")


def _acoes(texto: str) -> list[tuple[str, str, dict | None]]:
    """(método, endereço, corpo) de cada ação escrita na mensagem, com os marcadores de texto livre preenchidos."""
    achadas = []
    for numero, achado in enumerate(_ACAO.finditer(texto)):
        corpo = None
        if achado[3]:
            escrito = texto[achado.end() :].replace(
                "<motivo, de 15 a 255 caracteres>", JUSTIFICATIVA_V2
            )
            escrito = escrito.replace("<nova, de 8 a 64 caracteres>", f"acao-da-mensagem-{numero}")
            corpo, _fim = json.JSONDecoder().raw_decode(escrito)
        achadas.append((achado[1], achado[2], corpo))
    return achadas


async def _executar(cliente, tenant_pronto, texto: str) -> list[str]:
    """Executa cada ação como escrita; devolve os endereços. Falta de dado daria 4xx."""
    acoes = _acoes(texto)
    assert acoes, texto
    for metodo, endereco, corpo in acoes:
        assert "{" not in endereco, endereco
        resposta = await cliente.request(
            metodo, endereco, json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code < 300, f"{metodo} {endereco}: {resposta.text}"
    return [endereco for _metodo, endereco, _corpo in acoes]


@pytest.fixture
def consulta_falsa(app_teste, transporte_falso):
    """A consulta da `/v1` abre o transporte por outra dependência: o mesmo autorizador falso."""
    dependencia = transportes_consulta.obter_transporte_consulta
    app_teste.dependency_overrides[dependencia] = app_teste.dependency_overrides[
        nfe_emissao.obter_transporte
    ]
    yield
    app_teste.dependency_overrides.pop(dependencia, None)


async def _cte_no_mdfe(cliente, tenant_pronto, sessao_db, transporte_falso, ambiente: str):
    autorizador = await preparar(sessao_db, transporte_falso)
    doc = await autorizado(cliente, tenant_pronto, "cte", ambiente=ambiente)
    prestador = documento_prestador()
    prestador["descargas"][0]["chaves_cte"] = [doc["chave"], CHAVES_CTE[0]]
    return autorizador, doc, prestador


async def _cancelar_cte(cliente, tenant_pronto, contrato: str, doc: dict, idem="cancela-cte-1"):
    dados = {"justificativa": JUSTIFICATIVA_V2}
    if contrato == "v2":
        return await pedir(
            cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", dados, idem=idem
        )
    return await cliente.post(
        f"/v1/transportes/cte/{doc['chave']}/cancelar",
        json=dados,
        headers=tenant_pronto["cabecalho"],
    )


CONTRATOS = [("v1", "homologacao"), ("v2", "homologacao"), ("v2", "simulacao")]


@pytest.mark.parametrize(("contrato", "ambiente"), CONTRATOS)
async def test_acoes_da_recusa_528_funcionam_no_contrato_de_quem_pediu(
    contrato, ambiente, cliente, tenant_pronto, sessao_db, transporte_falso, consulta_falsa, relogio
) -> None:
    autorizador, doc, prestador = await _cte_no_mdfe(
        cliente, tenant_pronto, sessao_db, transporte_falso, ambiente
    )
    mdfe = await autorizado(cliente, tenant_pronto, "mdfe", ambiente=ambiente, **prestador)
    recusa = await _cancelar_cte(cliente, tenant_pronto, contrato, doc)
    assert recusa.status_code == 409, recusa.text
    antes = dict(autorizador.envios)

    enderecos = await _executar(cliente, tenant_pronto, recusa.json()["proxima_acao"])

    cancelar_v2 = f"/v2/mdfe/documentos/{mdfe['referencia']}/eventos"
    cancelar_v1 = f"/v1/transportes/mdfe/{mdfe['chave']}/cancelar"
    assert (cancelar_v2 if contrato == "v2" else cancelar_v1) in enderecos
    assert (cancelar_v1 if contrato == "v2" else cancelar_v2) not in enderecos
    if ambiente == "simulacao":
        assert enderecos == [cancelar_v2] and dict(autorizador.envios) == antes
    else:
        assert enderecos[1].startswith("/v1/transportes/consulta?documento=mdfe&chave=")
    # Feito o que a mensagem manda, o CT-e se cancela.
    feito = await _cancelar_cte(cliente, tenant_pronto, contrato, doc, idem="cancela-cte-2")
    assert feito.status_code in (200, 201), feito.text
    if ambiente == "simulacao":
        assert dict(autorizador.envios) == antes


@pytest.mark.parametrize(("contrato", "ambiente"), CONTRATOS)
async def test_acoes_da_recusa_862_funcionam_no_contrato_de_quem_pediu(
    contrato, ambiente, cliente, tenant_pronto, sessao_db, transporte_falso, consulta_falsa, relogio
) -> None:
    autorizador = await preparar(sessao_db, transporte_falso)
    doc = await autorizado(cliente, tenant_pronto, "cte", ambiente=ambiente)
    entrega = {
        "data_hora": "2026-12-01T10:00:00-03:00",
        "documento_recebedor": "52998224725",
        "nome_recebedor": "MARIA",
        "imagem_base64": "aGVsbG8=",
        "data_hora_hash": "2026-12-01T10:05:00-03:00",
        "chaves_nfe": [CHAVE_NFE],
    }
    registrado = await pedir(
        cliente, tenant_pronto, "cte", doc["referencia"], "comprovante_entrega", entrega
    )
    assert registrado.status_code == 201, registrado.text
    recusa = await _cancelar_cte(cliente, tenant_pronto, contrato, doc)
    assert recusa.status_code == 409, recusa.text
    antes = dict(autorizador.envios)

    enderecos = await _executar(cliente, tenant_pronto, recusa.json()["proxima_acao"])

    if contrato == "v2":
        assert enderecos[0] == f"/v2/cte/documentos/{doc['referencia']}/eventos"
    else:
        assert enderecos[0] == f"/v1/transportes/cte/{doc['chave']}/comprovante-entrega/cancelar"
    if ambiente == "simulacao":
        assert len(enderecos) == 1 and dict(autorizador.envios) == antes
    else:
        assert enderecos[1].startswith("/v1/transportes/consulta?documento=cte&chave=")
    feito = await _cancelar_cte(cliente, tenant_pronto, contrato, doc, idem="cancela-cte-2")
    assert feito.status_code in (200, 201), feito.text


@pytest.mark.parametrize(("contrato", "ambiente"), CONTRATOS)
async def test_acoes_do_aviso_de_mdfe_sem_resposta_funcionam(
    contrato, ambiente, cliente, tenant_pronto, sessao_db, transporte_falso, consulta_falsa, relogio
) -> None:
    autorizador, doc, prestador = await _cte_no_mdfe(
        cliente, tenant_pronto, sessao_db, transporte_falso, ambiente
    )
    extra = {"cenario_simulacao": "sem_resposta"} if ambiente == "simulacao" else {}
    autorizador.cai = True
    emitido = await emitir(
        cliente, tenant_pronto, "mdfe", pedido("mdfe", ambiente=ambiente, **prestador, **extra)
    )
    assert emitido.status_code == 504, emitido.text
    autorizador.cai = False
    # O CT-e sai no simulador ou no autorizador falso; o MDF-e segue sem desfecho.
    enviado = await _cancelar_cte(cliente, tenant_pronto, contrato, doc)
    assert enviado.status_code in (200, 201), enviado.text
    mensagem = enviado.json()["avisos"][0]["mensagem"]
    antes = dict(autorizador.envios)

    enderecos = await _executar(cliente, tenant_pronto, mensagem)

    if contrato == "v2":
        assert enderecos == [f"/v2/mdfe/documentos/{emitido.json()['referencia']}/reconsultar"]
    else:
        assert enderecos[0].startswith("/v1/transportes/consulta?documento=mdfe&chave=")
    if ambiente == "simulacao":
        assert dict(autorizador.envios) == antes


async def test_v2_com_218_manda_a_unica_consulta_que_grava_o_cancelamento_de_fora(
    cliente, tenant_pronto, sessao_db, transporte_falso, consulta_falsa, relogio
) -> None:
    autorizador, doc, prestador = await _cte_no_mdfe(
        cliente, tenant_pronto, sessao_db, transporte_falso, "homologacao"
    )
    mdfe = await autorizado(cliente, tenant_pronto, "mdfe", **prestador)
    autorizador.cstat_evento = "218"
    await pedir(
        cliente,
        tenant_pronto,
        "mdfe",
        mdfe["referencia"],
        "cancelamento",
        {"justificativa": JUSTIFICATIVA_V2},
    )
    autorizador.cstat_evento = "135"

    enviado = await _cancelar_cte(cliente, tenant_pronto, "v2", doc)

    assert enviado.status_code == 201, enviado.text
    enderecos = await _executar(cliente, tenant_pronto, enviado.json()["avisos"][0]["mensagem"])
    assert enderecos[0].startswith(f"/v1/transportes/consulta?documento=mdfe&chave={mdfe['chave']}")


@pytest.mark.parametrize(("contrato", "trecho"), [("v2", "outra `idempotencia`"), ("v1", None)])
async def test_aviso_do_prazo_diz_como_repetir_em_cada_contrato(
    contrato, trecho, cliente, tenant_pronto, sessao_db, transporte_falso, relogio
) -> None:
    await preparar(sessao_db, transporte_falso)
    doc = await autorizado(cliente, tenant_pronto, "cte")
    relogio(datetime.now(UTC) + timedelta(hours=169))

    enviado = await _cancelar_cte(cliente, tenant_pronto, contrato, doc)

    mensagem = enviado.json()["avisos"][0]["mensagem"]
    assert "repita o cancelamento" in mensagem
    assert ("idempotencia" in mensagem) == bool(trecho)


class TestCredencial:
    """A conferência e o envio seguem os escopos da chave que pede, e não os da principal. Na `/v1`, evento pede `emissao`."""

    @pytest.mark.parametrize(
        ("escopos", "status"),
        [(["leitura"], 403), (["leitura", "eventos"], 403), (["leitura", "emissao"], 200)],
    )
    async def test_chave_adicional(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        capturar,
        relogio,
        sessao_db,
        escopos,
        status,
    ) -> None:
        _estado, enviados = capturar
        documento = await _doc(sessao_db)
        chave, valor = await chaves.criar(
            sessao_db,
            documento.tenant_id,
            nome="loja",
            escopos=escopos,
            expira_em=None,
            ator="teste",
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, {"X-API-Key": valor})

        assert resposta.status_code == status, resposta.text
        assert len(enviados) == (status == 200)
        if status == 200:
            await chaves.revogar(sessao_db, documento.tenant_id, chave.id, ator="teste")
            await sessao_db.commit()
            assert (await cancelar(cliente, {"X-API-Key": valor})).status_code == 401

    @pytest.mark.parametrize(
        ("escopos", "status"),
        [(["leitura"], 403), (["leitura", "eventos"], 201), (["leitura", "recebidos"], 403)],
    )
    async def test_chave_adicional_na_v2(
        self, cliente, tenant_pronto, sessao_db, transporte_falso, relogio, escopos, status
    ) -> None:
        """Na `/v2`, `eventos` basta, e o aviso do prazo sai do mesmo jeito."""
        autorizador = await preparar(sessao_db, transporte_falso)
        doc = await autorizado(cliente, tenant_pronto, "cte")
        relogio(datetime.now(UTC) + timedelta(hours=169))
        tenant_id = (await _doc(sessao_db, doc["chave"])).tenant_id
        _, valor = await chaves.criar(
            sessao_db, tenant_id, nome="loja", escopos=escopos, expira_em=None, ator="teste"
        )
        await sessao_db.commit()

        resposta = await pedir(
            cliente,
            {"cabecalho": {"X-API-Key": valor}},
            "cte",
            doc["referencia"],
            "cancelamento",
            {"justificativa": JUSTIFICATIVA_V2},
        )

        assert resposta.status_code == status, resposta.text
        assert autorizador.envios["evento"] == (status == 201)
        if status == 201:
            avisos = [a["codigo"] for a in resposta.json()["avisos"]]
            assert avisos == ["CANCELAMENTO_CTE_FORA_DO_PRAZO"]
