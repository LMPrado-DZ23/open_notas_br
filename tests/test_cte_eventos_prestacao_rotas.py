"""Eventos da prestação do emitente pela rota: multimodal, GTV, comprovante e insucesso de entrega.

Rota HTTP real, PostgreSQL real e transporte SOAP falso: nada fala com a SEFAZ. O CT-e (e o CT-e OS de valores)
de cada teste sai da rota de emissão, com protocolo gravado. O registro é o comum
(`app.cte.evento_registro`, o do cancelamento e da carta de correção); o que se prova aqui, por evento
(MOC CT-e 4.00 §6.3, §6.7, §6.8 e §6.9; NT CT-e 2023.002 v1.01):

- 135 grava o `procEventoCTe` validado no XSD e a rota devolve protocolo e sequência; o evento enviado passa
  no `eventoCTe_v4.00.xsd` e no XSD do evento específico, e o protocolo do CT-e vem do documento gravado;
- rejeição não consome sequência; o mesmo pedido repetido não é retransmitido; queda é 504 com a tentativa
  pendente, e a repetição sai na mesma sequência; 631 sem pendente nossa é 409; SOAP Fault é 502;
- retorno que não bate com o enviado (chave, tipo, sequência, ambiente) não é prova;
- as recusas do MOC que dão para conferir aqui não vão ao autorizador (679, 889, 869, 870, 920, 865, 921, 922,
  864, 866, 218);
- isolamento: outro tenant recebe 404; ambiente divergente do CT-e gravado é 422; UF sem endpoint é 501.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import pytest
from app.core.resiliencia import registro_padrao
from app.cte import eventos_prestacao as ev
from app.cte.evento import SCHEMA_DO_DETALHE, SCHEMA_EVENTO
from app.cte.evento_retorno import SCHEMA_PROC
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import select, update

from tests import cteos_comum
from tests.cte_comum import CHAVE_NFE, chave_nfe
from tests.cteos_comum import ret_evento as ret_evento_os
from tests.test_cte_evento_rotas import CHAVE, RET_CTE_AUTORIZADO, _emitir_cte
from tests.test_integracao_transportes import _TIPOS_SERVICO_OS

NS = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoEventoV4"
CHAVE_OS = cteos_comum.CHAVE
PROTOCOLO_CTE = "135260000000001"
PROTOCOLO_EVENTO = "135260000000002"
FUSO = timezone(timedelta(hours=-3))
IMAGEM = b"imagem-do-comprovante"

MULTIMODAL = {"registro": "TRANSBORDO NO PORTO DE SANTOS", "documento": "123"}
COMPROVANTE = {
    "data_hora": "2026-11-27T10:00:00-03:00",
    "documento_recebedor": "12345678",
    "nome_recebedor": "RECEBEDOR TESTE",
    "imagem_base64": base64.b64encode(IMAGEM).decode(),
    "data_hora_hash": "2026-11-27T10:05:00-03:00",
    "chaves_nfe": [CHAVE_NFE],
    "posicao": {"latitude": "-16.686891", "longitude": "-49.264794"},
}
INSUCESSO = {
    "data_hora_tentativa": "2026-11-27T10:00:00-03:00",
    "motivo": "4",
    "justificativa": "PORTARIA FECHADA NO HORARIO",
    "tentativa": 1,
    "chaves_nfe": [CHAVE_NFE],
}
GTV = {
    "guias": [
        {
            "numero": "1001",
            "identificador": "AIDF1",
            "data_emissao": "2026-11-26",
            "digito": "7",
            "quantidade": "3",
            "especies": [{"tipo": "1", "valor": "1000.00"}, {"tipo": "2"}],
            "remetente": {"nome": "BANCO REMETENTE", "uf": "GO", "cnpj": "11222333000181"},
            "destinatario": {"nome": "LOJA DESTINO", "uf": "DF", "cpf": "11144477735"},
        }
    ]
}

CAMINHOS = {
    "110160": "registro-multimodal",
    "110180": "comprovante-entrega",
    "110181": "comprovante-entrega/cancelar",
    "110190": "insucesso-entrega",
    "110191": "insucesso-entrega/cancelar",
}
CORPOS = {"110160": MULTIMODAL, "110180": COMPROVANTE, "110190": INSUCESSO}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    """Falha simulada de um teste não pode abrir o circuito da UF para o seguinte."""
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    """Endpoints oficiais de emissão e evento do modelo 57 (GO, homologação) e do 67 (`endpoints_cteos`)."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.CTE_RECEPCAO_SINC, "https://cte-homologacao.svrs.invalido/ws/Sinc"),
        (ServicoSefaz.CTE_RECEPCAO_EVENTO, "https://cte-homologacao.svrs.invalido/ws/Evento"),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="2",
                servico=servico,
                url=url,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
    for linha in cteos_comum.endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()


@pytest.fixture
async def cabecalho(cliente, tenant_pronto, transporte_falso, endpoints) -> dict:
    """CT-e 57 autorizado (rodoviário, com a NF-e `CHAVE_NFE`) emitido pela rota."""
    transporte_falso["resposta"] = RET_CTE_AUTORIZADO
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])
    return tenant_pronto["cabecalho"]


@pytest.fixture
def capturar(transporte_falso):
    """Responde o combinado (ou levanta a exceção combinada) e guarda cada envelope enviado."""
    enviados: list[dict] = []
    estado: dict = {"resposta": ret(), "tipo": "110180"}

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        resposta = estado["resposta"]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    transporte_falso["impl"] = impl
    return estado, enviados


def ret(tipo: str = "110180", cstat: str = "135", **extra) -> bytes:
    extra.setdefault("chave", CHAVE)
    if cstat == "631":
        extra.setdefault("protocolo", None)
    return ret_evento_os(cstat, tipo=tipo, **extra)


async def enviar(
    cliente, cab, tipo: str, corpo: dict | None = None, *, chave: str = CHAVE, **extra
):
    return await cliente.post(
        f"/v1/transportes/cte/{chave}/{CAMINHOS[tipo]}",
        json={**(CORPOS[tipo] if corpo is None else corpo), **extra},
        headers=cab,
    )


async def cancelar_comprovante(cliente, cab, protocolo: str = PROTOCOLO_EVENTO):
    return await cliente.post(
        f"/v1/transportes/cte/{CHAVE}/comprovante-entrega/cancelar",
        json={"protocolo_comprovante": protocolo},
        headers=cab,
    )


async def cancelar_insucesso(cliente, cab, protocolo: str = PROTOCOLO_EVENTO):
    return await cliente.post(
        f"/v1/transportes/cte/{CHAVE}/insucesso-entrega/cancelar",
        json={"protocolo_insucesso": protocolo},
        headers=cab,
    )


def evento_enviado(corpo: bytes) -> etree._Element:
    """O `eventoCTe` do envelope enviado, já conferido nos dois XSD (o genérico e o do evento específico)."""
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}cteDadosMsg")
    assert dados is not None, "wrapper cteDadosMsg ausente ou em namespace errado"
    evento = etree.fromstring(etree.tostring(dados[0]))
    assert etree.XMLSchema(etree.parse(str(SCHEMA_EVENTO))).validate(evento)
    interno = etree.fromstring(etree.tostring(evento.find(f".//{{{NS}}}detEvento")[0]))  # type: ignore[index]
    arquivo = SCHEMA_DO_DETALHE[etree.QName(interno).localname]
    assert etree.XMLSchema(etree.parse(str(arquivo))).validate(interno)
    return evento


def detalhe(corpo: bytes) -> etree._Element:
    """A parte específica (`evCECTe`, `evIECTe`, ...) do evento enviado."""
    evento = evento_enviado(corpo)
    return etree.fromstring(etree.tostring(evento.find(f".//{{{NS}}}detEvento")[0]))  # type: ignore[index]


async def _eventos(sessao_db) -> list[NfeEvento]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(NfeEvento).order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )


async def _alterar_xml(sessao_db, antigo: str, novo: str, *, chave: str = CHAVE) -> None:
    """Troca um trecho do XML assinado gravado (o documento de teste), para pôr o CT-e em outro estado."""
    sessao_db.expire_all()
    documento = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()
    assert antigo in (documento.xml_assinado or ""), antigo
    documento.xml_assinado = (documento.xml_assinado or "").replace(antigo, novo, 1)
    await sessao_db.commit()


async def _situacao(sessao_db, **valores) -> None:
    await sessao_db.execute(update(FiscalDocument).values(**valores))
    await sessao_db.commit()


async def _multimodal(sessao_db) -> None:
    await _alterar_xml(sessao_db, "<modal>01</modal>", "<modal>06</modal>")


@pytest.fixture
async def cabecalho_os(cliente, tenant_pronto, transporte_falso, endpoints) -> dict:
    """CT-e OS de transporte de valores autorizado, pela rota de emissão."""
    transporte_falso["resposta"] = cteos_comum.ret_cteos()
    pedido = {**cteos_comum.pedido(), **_TIPOS_SERVICO_OS["7"]}
    resposta = await cliente.post(
        "/v1/transportes/cte-os/emitir", json=pedido, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    return tenant_pronto["cabecalho"]


async def enviar_gtv(cliente, cab, **extra):
    return await cliente.post(
        f"/v1/transportes/cte-os/{CHAVE_OS}/gtv", json={**GTV, **extra}, headers=cab
    )


@pytest.fixture
async def alvo(request, cliente, tenant_pronto, transporte_falso, endpoints, sessao_db):
    """O evento sob teste e o caminho para enviá-lo: `(tipo, enviar(), chave)` já com o CT-e no estado certo."""
    tipo = request.param
    if tipo == "110170":
        transporte_falso["resposta"] = cteos_comum.ret_cteos()
        pedido = {**cteos_comum.pedido(), **_TIPOS_SERVICO_OS["7"]}
        emitido = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido, headers=tenant_pronto["cabecalho"]
        )
        assert emitido.status_code == 200, emitido.text
        return (
            tipo,
            CHAVE_OS,
            lambda **extra: enviar_gtv(cliente, tenant_pronto["cabecalho"], **extra),
        )
    transporte_falso["resposta"] = RET_CTE_AUTORIZADO
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])
    if tipo == "110160":
        await _multimodal(sessao_db)
    return tipo, CHAVE, lambda **extra: enviar(cliente, tenant_pronto["cabecalho"], tipo, **extra)


PRIMARIOS = pytest.mark.parametrize(
    "alvo", ["110160", "110170", "110180", "110190"], indirect=True, ids=lambda t: t
)


class TestRegistroComum:
    """O que vale para os quatro eventos que se pedem sem referenciar outro evento."""

    @PRIMARIOS
    async def test_135_grava_a_prova_e_o_evento_passa_nos_dois_xsd(
        self, alvo, capturar, sessao_db
    ) -> None:
        tipo, chave, enviar_evento = alvo
        estado, enviados = capturar
        estado["resposta"] = ret(tipo, chave=chave)

        resposta = await enviar_evento()

        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "chave": chave,
            "tipo_evento": tipo,
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado ao CT-e",
            "protocolo": cteos_comum.PROTOCOLO_EVENTO,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
        }
        evento = evento_enviado(enviados[0]["corpo"])
        assert evento.findtext(f".//{{{NS}}}tpEvento") == tipo
        assert evento.findtext(f".//{{{NS}}}nSeqEvento") == "1"
        assert (
            evento.find(f".//{{{NS}}}Signature") is not None or b"Signature" in enviados[0]["corpo"]
        )
        if tipo in ("110180", "110190"):
            # O protocolo do CT-e é o do documento gravado (regra 222), nunca o do cliente.
            assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO_CTE
        [gravado] = await _eventos(sessao_db)
        assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == (tipo, 1, "135")
        proc = etree.fromstring((gravado.proc_evento or "").encode("utf-8"))
        assert etree.XMLSchema(etree.parse(str(SCHEMA_PROC))).validate(proc)
        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.recurso_id == chave)
                )
            )
            .scalars()
            .all()
        )
        assert [
            (item.recurso_id, item.resultado) for item in auditoria if item.acao.endswith("evento")
        ] == [(chave, "135")]

    @PRIMARIOS
    async def test_rejeicao_nao_consome_sequencia_e_a_repeticao_reenvia(
        self, alvo, capturar, sessao_db
    ) -> None:
        tipo, chave, enviar_evento = alvo
        estado, enviados = capturar
        estado["resposta"] = ret(tipo, "574", chave=chave, protocolo=None)

        recusado = await enviar_evento()
        assert recusado.status_code == 200, recusado.text
        assert (recusado.json()["aceito"], recusado.json()["comprovado"]) == (False, False)

        estado["resposta"] = ret(tipo, chave=chave)
        aceito = await enviar_evento()
        assert (aceito.json()["sequencia"], aceito.json()["aceito"]) == (1, True)
        assert len(enviados) == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    @PRIMARIOS
    async def test_o_mesmo_pedido_nao_e_transmitido_de_novo(self, alvo, capturar) -> None:
        tipo, chave, enviar_evento = alvo
        estado, enviados = capturar
        estado["resposta"] = ret(tipo, chave=chave)

        primeira = await enviar_evento()
        segunda = await enviar_evento()

        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1

    @pytest.mark.parametrize("alvo", ["110160", "110170"], indirect=True)
    async def test_conteudo_novo_sai_na_sequencia_seguinte(self, alvo, capturar, sessao_db) -> None:
        tipo, chave, enviar_evento = alvo
        estado, enviados = capturar
        estado["resposta"] = ret(tipo, chave=chave)
        await enviar_evento()
        estado["resposta"] = ret(tipo, chave=chave, sequencia=2)
        if tipo == "110160":
            novo = {"registro": "OUTRO REGISTRO DO MULTIMODAL", "documento": "456"}
        else:
            guia = {**GTV["guias"][0], "numero": "1002"}
            novo = {"guias": [guia]}

        segunda = await enviar_evento(**novo)

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["sequencia"] == 2
        assert len(enviados) == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [
            (1, "135"),
            (2, "135"),
        ]

    @PRIMARIOS
    async def test_queda_e_504_com_a_tentativa_pendente_e_a_repeticao_resolve(
        self, alvo, capturar, sessao_db
    ) -> None:
        tipo, chave, enviar_evento = alvo
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")

        caiu = await enviar_evento()

        assert caiu.status_code == 504, caiu.text
        assert caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert caiu.json()["retryable"] is True
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

        # Pode já estar registrado no autorizador: o 631 de uma tentativa pendente nossa vale como aceite.
        estado["resposta"] = ret(tipo, "631", chave=chave)
        repetido = await enviar_evento()
        assert repetido.status_code == 200, repetido.text
        assert (repetido.json()["aceito"], repetido.json()["duplicado"]) == (True, True)
        assert repetido.json()["comprovado"] is False
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    @PRIMARIOS
    async def test_falha_de_transporte_tipada_tambem_e_504(self, alvo, capturar) -> None:
        _tipo, _chave, enviar_evento = alvo
        estado, _enviados = capturar
        estado["resposta"] = ErroTransporte("timeout")

        resposta = await enviar_evento()

        assert resposta.status_code == 504, resposta.text

    @PRIMARIOS
    async def test_631_sem_tentativa_pendente_nossa_e_409(self, alvo, capturar, sessao_db) -> None:
        """O autorizador acusa duplicidade e este sistema não enviou nada antes: o pedido NÃO foi registrado."""
        tipo, chave, enviar_evento = alvo
        estado, _enviados = capturar
        estado["resposta"] = ret(tipo, "631", chave=chave)

        resposta = await enviar_evento()

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        assert tipo in resposta.json()["detail"]
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    @PRIMARIOS
    async def test_soap_fault_fica_sem_desfecho_como_a_queda(self, alvo, capturar) -> None:
        _tipo, _chave, enviar_evento = alvo
        estado, _enviados = capturar
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha interna</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )

        resposta = await enviar_evento()

        # O Fault no evento não prova que ele ficou de fora: como a queda, desfecho desconhecido e retentável.
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True

    @PRIMARIOS
    @pytest.mark.parametrize(
        "troca",
        [
            {"sequencia": 2},
            {"chave": "52261211222333000181570010000000011000000099"},
            {"tp_amb": "1"},
            {"tipo": "110111"},
        ],
        ids=["sequencia", "chave", "ambiente", "tipo"],
    )
    async def test_retorno_que_nao_bate_com_o_enviado_nao_e_prova(
        self, alvo, capturar, sessao_db, troca: dict
    ) -> None:
        tipo, chave, enviar_evento = alvo
        estado, _enviados = capturar
        argumentos = {"chave": chave, **troca}
        estado["resposta"] = ret(argumentos.pop("tipo", tipo), **argumentos)

        resposta = await enviar_evento()

        assert resposta.status_code == 504, resposta.text
        assert "não corresponde" in resposta.json()["detail"]
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.proc_evento) == (None, None)

    @PRIMARIOS
    async def test_outro_tenant_recebe_404_e_nada_e_enviado(self, alvo, capturar, cliente) -> None:
        from tests.nfe_comum import tenant_com_escopo

        tipo, _chave, _enviar = alvo
        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)
        if tipo == "110170":
            resposta = await enviar_gtv(cliente, outro["cabecalho"])
        else:
            resposta = await enviar(cliente, outro["cabecalho"], tipo)
        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert enviados == []

    @PRIMARIOS
    async def test_ambiente_divergente_do_documento_e_422(self, alvo, capturar) -> None:
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar

        resposta = await enviar_evento(ambiente="producao")

        assert resposta.status_code == 422, resposta.text
        assert "diverge" in resposta.json()["detail"]
        assert enviados == []

    @PRIMARIOS
    async def test_cte_cancelado_nao_recebe_o_evento(self, alvo, capturar, sessao_db) -> None:
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar
        await _situacao(sessao_db, cancelado_em=datetime.now(FUSO))

        resposta = await enviar_evento()

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "218" in resposta.json()["detail"]
        assert enviados == []

    @PRIMARIOS
    async def test_cte_sem_autorizacao_nao_recebe_o_evento(self, alvo, capturar, sessao_db) -> None:
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar
        await _situacao(sessao_db, codigo_status="110")

        resposta = await enviar_evento()

        assert resposta.status_code == 409, resposta.text
        assert "não está autorizado" in resposta.json()["detail"]
        assert enviados == []

    @PRIMARIOS
    async def test_uf_sem_endpoint_de_evento_e_501(self, alvo, capturar, sessao_db) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from sqlalchemy import delete

        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_EVENTO
            )
        )
        await sessao_db.commit()

        resposta = await enviar_evento()

        assert resposta.status_code == 501, resposta.text
        assert enviados == []
        assert await _eventos(sessao_db) == []

    @PRIMARIOS
    async def test_o_evento_vai_ao_endpoint_de_evento_da_uf_do_documento(
        self, alvo, capturar
    ) -> None:
        """Na SVC só o cancelamento é aceito (NT 2026.004 §6, N09): o evento da prestação vai à UF."""
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar

        await enviar_evento()

        assert "Evento" in enviados[0]["url"]

    @PRIMARIOS
    async def test_documento_de_producao_nao_transmite_sem_a_habilitacao(
        self, alvo, capturar, sessao_db
    ) -> None:
        """A trava de produção (`exigir_producao_habilitada`) vale para o evento: falha fechada, nada enviado."""
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar
        await _situacao(sessao_db, ambiente="producao")

        resposta = await enviar_evento(ambiente="producao")

        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", resposta.text
        assert enviados == []
        assert await _eventos(sessao_db) == []

    @PRIMARIOS
    @pytest.mark.parametrize("escopos", [None, ["leitura"]], ids=["chave-legada", "so-leitura"])
    async def test_sem_o_escopo_de_emissao_nao_transmite(
        self, alvo, capturar, sessao_db, escopos
    ) -> None:
        from app.db.models.tenant import Tenant

        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar
        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        assert tenant is not None
        tenant.api_key_escopos = escopos
        await sessao_db.commit()

        resposta = await enviar_evento()

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_chave_com_digito_de_outro_alfabeto_e_422(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar
        arabe = chr(0x0661)
        for tipo in ("110160", "110180", "110190"):
            resposta = await enviar(cliente, cabecalho, tipo, chave=CHAVE[:-1] + arabe)
            assert resposta.status_code == 422, resposta.text
        assert enviados == []

    @pytest.mark.parametrize("alvo", ["110180"], indirect=True)
    async def test_fora_do_xsd_e_regra_leiaute_sem_gravar_nem_transmitir(
        self, alvo, capturar, sessao_db
    ) -> None:
        """O registro do multimodal exige `[!-ÿ]` no XSD: caractere fora de Latin-1 passa no Pydantic e não no XSD."""
        _tipo, _chave, enviar_evento = alvo
        _estado, enviados = capturar

        resposta = await enviar_evento(nome_recebedor="RECEBEDOR 日本")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert enviados == []
        assert await _eventos(sessao_db) == []


class TestMultimodal:
    async def test_cte_multimodal_emitido_pela_rota_recebe_o_registro(
        self, cliente, tenant_pronto, transporte_falso, endpoints, capturar
    ) -> None:
        """Ponta a ponta: o CT-e modal 06 sai da emissão (modal `multimodal`) e recebe o 110160, sem mexer no XML."""
        from tests.cte_comum import pedido as pedido_cte
        from tests.test_cte_modais import MULTIMODAL as GRUPO_MULTIMODAL

        estado, enviados = capturar
        estado["resposta"] = RET_CTE_AUTORIZADO
        emitido = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=pedido_cte(
                data_emissao="2026-11-26T12:00:00",
                modal="06",
                rntrc=None,
                multimodal=GRUPO_MULTIMODAL,
            ),
            headers=tenant_pronto["cabecalho"],
        )
        assert emitido.status_code == 200, emitido.text
        estado["resposta"] = ret("110160")
        enviados.clear()

        resposta = await enviar(cliente, tenant_pronto["cabecalho"], "110160")

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["tipo_evento"], resposta.json()["aceito"]) == ("110160", True)
        assert len(enviados) == 1

    async def test_cte_que_nao_e_multimodal_nao_recebe_o_registro(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110160")

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert (
            "679" in resposta.json()["detail"] and "nada foi enviado" in resposta.json()["detail"]
        )
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_registro_curto_e_documento_nao_numerico_sao_422(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar
        for corpo in ({"registro": "CURTO"}, {"registro": "X" * 20, "documento": "AB"}):
            assert (await enviar(cliente, cabecalho, "110160", corpo)).status_code == 422
        assert enviados == []

    async def test_registro_so_de_espacos_e_recusado_pelo_construtor(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        await _multimodal(sessao_db)
        _estado, enviados = capturar

        resposta = await enviar(
            cliente, cabecalho, "110160", {"registro": " " * 15 + "A" + " " * 15}
        )

        assert resposta.status_code == 422, resposta.text
        assert enviados == []


class TestGTV:
    async def test_cte_os_que_nao_e_de_valores_nao_recebe_a_gtv(
        self, cliente, tenant_pronto, transporte_falso, endpoints, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = cteos_comum.ret_cteos()
        emitido = await cliente.post(
            "/v1/transportes/cte-os/emitir",
            json=cteos_comum.pedido(),
            headers=tenant_pronto["cabecalho"],
        )
        assert emitido.status_code == 200, emitido.text
        enviados.clear()

        resposta = await enviar_gtv(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert "889" in resposta.json()["detail"]
        assert enviados == []

    async def test_gtv_repetida_no_pedido_e_422_sem_enviar(
        self, cliente, cabecalho_os, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar_gtv(cliente, cabecalho_os, guias=GTV["guias"] * 2)

        assert resposta.status_code == 422, resposta.text
        assert "repetida" in resposta.json()["detail"]
        assert enviados == []

    async def test_documento_invalido_da_gtv_e_422(self, cliente, cabecalho_os, capturar) -> None:
        _estado, enviados = capturar
        guia = {
            **GTV["guias"][0],
            "remetente": {"nome": "BANCO", "uf": "GO", "cnpj": "11222333000182"},
        }

        resposta = await enviar_gtv(cliente, cabecalho_os, guias=[guia])

        assert resposta.status_code == 422, resposta.text
        assert "415" in resposta.json()["detail"]
        assert enviados == []

    async def test_o_cte_57_nao_e_achado_na_rota_do_cte_os(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await cliente.post(
            f"/v1/transportes/cte-os/{CHAVE}/gtv", json=GTV, headers=cabecalho
        )

        assert resposta.status_code == 404, resposta.text
        assert enviados == []


class TestComprovante:
    async def test_hash_e_calculado_da_imagem_e_as_nfe_entram_no_evento(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110180")

        assert resposta.status_code == 200, resposta.text
        corpo = detalhe(enviados[0]["corpo"])
        assert corpo.findtext(f"{{{NS}}}hashEntrega") == ev.hash_imagem(CHAVE, IMAGEM)
        assert [e.text for e in corpo.iterfind(f"{{{NS}}}infEntrega/{{{NS}}}chNFe")] == [CHAVE_NFE]
        assert corpo.findtext(f"{{{NS}}}latitude") == "-16.686891"

    async def test_so_um_comprovante_ativo_e_o_segundo_nao_e_enviado(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await enviar(cliente, cabecalho, "110180")

        segundo = await enviar(cliente, cabecalho, "110180", nome_recebedor="OUTRO RECEBEDOR")

        assert segundo.status_code == 409, segundo.text
        assert "870" in segundo.json()["detail"]
        assert len(enviados) == 1
        assert len(await _eventos(sessao_db)) == 1

    async def test_depois_do_cancelamento_o_mesmo_conteudo_e_um_evento_novo(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        """O comprovante cancelado não conta como aceito: repetir o pedido igual não devolve o revogado."""
        estado, enviados = capturar
        primeiro = await enviar(cliente, cabecalho, "110180")
        estado["resposta"] = ret("110181", sequencia=1, protocolo="135260000000003")
        cancelado = await cancelar_comprovante(cliente, cabecalho, primeiro.json()["protocolo"])
        assert cancelado.status_code == 200, cancelado.text
        estado["resposta"] = ret("110180", sequencia=2, protocolo="135260000000004")

        novo = await enviar(cliente, cabecalho, "110180")

        assert novo.status_code == 200, novo.text
        assert (novo.json()["sequencia"], novo.json()["duplicado"]) == (2, False)
        assert novo.json()["protocolo"] == "135260000000004"
        assert len(enviados) == 3

    async def test_cte_complementar_nao_recebe_comprovante(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await _alterar_xml(sessao_db, "<tpCTe>0</tpCTe>", "<tpCTe>1</tpCTe>")

        resposta = await enviar(cliente, cabecalho, "110180")

        assert resposta.status_code == 409, resposta.text
        assert "869" in resposta.json()["detail"]
        assert enviados == []

    async def test_cte_normal_com_nfe_exige_a_entrega_das_nfe(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110180", chaves_nfe=[])

        assert resposta.status_code == 409, resposta.text
        assert "865" in resposta.json()["detail"]
        assert enviados == []

    async def test_servico_diferente_de_normal_nao_informa_nfe_no_comprovante(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        """MOC §6.8.1 O10 (871), conferida pelas coordenadas da página 74 do PDF."""
        _estado, enviados = capturar
        await _alterar_xml(sessao_db, "<tpServ>0</tpServ>", "<tpServ>1</tpServ>")

        resposta = await enviar(cliente, cabecalho, "110180")

        assert resposta.status_code == 409, resposta.text
        assert "871" in resposta.json()["detail"]
        assert enviados == []

    async def test_servico_diferente_de_normal_sem_nfe_passa_no_comprovante(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await _alterar_xml(sessao_db, "<tpServ>0</tpServ>", "<tpServ>1</tpServ>")

        resposta = await enviar(cliente, cabecalho, "110180", chaves_nfe=[])

        assert resposta.status_code == 200, resposta.text
        assert len(enviados) == 1

    async def test_nfe_que_nao_e_do_cte_e_recusada(self, cliente, cabecalho, capturar) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110180", chaves_nfe=[chave_nfe(7)])

        assert resposta.status_code == 409, resposta.text
        assert "864" in resposta.json()["detail"] and chave_nfe(7) in resposta.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize(
        ("campo", "valor", "rejeicao"),
        [
            ("data_hora", "2026-11-25T10:00:00-03:00", "872"),
            ("data_hora", "2999-01-01T10:00:00-03:00", "872"),
            ("data_hora_hash", "2026-11-25T10:00:00-03:00", "873"),
            ("data_hora_hash", "2999-01-01T10:00:00-03:00", "873"),
        ],
        ids=["entrega-antes-da-emissao", "entrega-no-futuro", "hash-antes", "hash-no-futuro"],
    )
    async def test_datas_fora_da_janela_da_emissao_a_agora(
        self, cliente, cabecalho, capturar, campo: str, valor: str, rejeicao: str
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110180", **{campo: valor})

        assert resposta.status_code == 422, resposta.text
        assert f"rejeição {rejeicao}" in resposta.json()["detail"]
        assert enviados == []

    async def test_corpo_invalido_e_422(self, cliente, cabecalho, capturar) -> None:
        _estado, enviados = capturar
        for troca in (
            {"imagem_base64": "isto não é base64!"},
            {"data_hora": "2026-11-27T10:00:00"},
            {"chaves_nfe": ["123"]},
            {"posicao": {"latitude": "91", "longitude": "0"}},
        ):
            assert (await enviar(cliente, cabecalho, "110180", **troca)).status_code == 422
        assert enviados == []

    @pytest.mark.parametrize("imagem", ["isto não é base64!", "abcde"])
    async def test_imagem_que_nao_e_base64_diz_o_motivo(
        self, cliente, cabecalho, capturar, imagem: str
    ) -> None:
        _estado, enviados = capturar
        for evento in ("110180", "110190"):
            resposta = await enviar(cliente, cabecalho, evento, imagem_base64=imagem)
            assert resposta.status_code == 422, resposta.text
            assert "imagem_base64 não é Base64 válido" in resposta.text
        assert enviados == []

    async def test_imagem_nula_no_insucesso_e_como_nao_informar(
        self, cliente, cabecalho, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret("110190")
        resposta = await enviar(cliente, cabecalho, "110190", imagem_base64=None)
        assert resposta.status_code == 200, resposta.text
        assert b"hashTentativaEntrega" not in enviados[-1]

    async def test_cte_gravado_sem_data_de_emissao_legivel_e_recusado(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        import re

        sessao_db.expire_all()
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        original = documento.xml_assinado or ""
        _estado, enviados = capturar
        for trocado in (
            re.sub(r"<dhEmi>[^<]*</dhEmi>", "<dhEmi>ontem</dhEmi>", original),
            re.sub(r"<dhEmi>[^<]*</dhEmi>", "<dhEmi>2026-11-26T12:00:00</dhEmi>", original),
        ):
            documento.xml_assinado = trocado
            await sessao_db.commit()
            resposta = await enviar(cliente, cabecalho, "110180")
            assert resposta.status_code == 422, resposta.text
            assert "data de emissão" in resposta.json()["detail"]
        assert enviados == []


class TestCancelamentoDoComprovante:
    async def test_cancela_o_comprovante_registrado_e_grava_a_prova(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        registrado = await enviar(cliente, cabecalho, "110180")
        estado["resposta"] = ret("110181", sequencia=1, protocolo="135260000000003")

        resposta = await cancelar_comprovante(cliente, cabecalho, registrado.json()["protocolo"])

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["tipo_evento"], resposta.json()["aceito"]) == ("110181", True)
        corpo = detalhe(enviados[1]["corpo"])
        assert corpo.findtext(f"{{{NS}}}nProt") == PROTOCOLO_CTE
        assert corpo.findtext(f"{{{NS}}}nProtCE") == registrado.json()["protocolo"]
        assert [(e.tipo_evento, e.cstat) for e in await _eventos(sessao_db)] == [
            ("110180", "135"),
            ("110181", "135"),
        ]

    async def test_cancelar_de_novo_devolve_o_gravado_e_outro_cancelamento_e_recusado(
        self, cliente, cabecalho, capturar
    ) -> None:
        estado, enviados = capturar
        registrado = await enviar(cliente, cabecalho, "110180")
        protocolo = registrado.json()["protocolo"]
        estado["resposta"] = ret("110181", protocolo="135260000000003")
        primeiro = await cancelar_comprovante(cliente, cabecalho, protocolo)

        repetido = await cancelar_comprovante(cliente, cabecalho, protocolo)

        assert repetido.json() == {**primeiro.json(), "duplicado": True}
        assert len(enviados) == 2

    async def test_protocolo_que_nao_e_de_comprovante_ativo_deste_cte_e_866(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await cancelar_comprovante(cliente, cabecalho, "999999999999999")

        assert resposta.status_code == 409, resposta.text
        assert "866" in resposta.json()["detail"]
        assert enviados == []

    async def test_comprovante_ja_cancelado_nao_se_cancela_com_outro_pedido(
        self, cliente, cabecalho, capturar
    ) -> None:
        estado, enviados = capturar
        registrado = await enviar(cliente, cabecalho, "110180")
        protocolo = registrado.json()["protocolo"]
        estado["resposta"] = ret("110181", protocolo="135260000000003")
        await cancelar_comprovante(cliente, cabecalho, protocolo)
        # `nProt` do CT-e e `nProtCE` idênticos devolvem o gravado; protocolo cancelado vira recusa quando
        # o pedido muda (aqui: o cancelamento do insucesso não conhece o comprovante).
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/insucesso-entrega/cancelar",
            json={"protocolo_insucesso": protocolo},
            headers=cabecalho,
        )

        assert resposta.status_code == 409, resposta.text
        assert "866" in resposta.json()["detail"]
        assert len(enviados) == 2

    async def test_protocolo_fora_de_15_digitos_e_422(self, cliente, cabecalho, capturar) -> None:
        _estado, enviados = capturar
        for protocolo in ("123", "1234567890123A5", chr(0x0661) * 15):
            resposta = await cancelar_comprovante(cliente, cabecalho, protocolo)
            assert resposta.status_code == 422, resposta.text
        assert enviados == []


class TestInsucesso:
    async def test_so_um_insucesso_ativo_e_depois_do_cancelamento_outro_e_aceito(
        self, cliente, cabecalho, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret("110190")
        primeiro = await enviar(cliente, cabecalho, "110190")
        assert primeiro.status_code == 200, primeiro.text

        segundo = await enviar(
            cliente, cabecalho, "110190", justificativa="OUTRA JUSTIFICATIVA DE TESTE"
        )
        assert segundo.status_code == 409, segundo.text
        assert "920" in segundo.json()["detail"]

        estado["resposta"] = ret("110191", protocolo="135260000000003")
        cancelado = await cancelar_insucesso(cliente, cabecalho, primeiro.json()["protocolo"])
        assert cancelado.status_code == 200, cancelado.text
        corpo = detalhe(enviados[1]["corpo"])
        assert corpo.findtext(f"{{{NS}}}nProtIE") == primeiro.json()["protocolo"]

        estado["resposta"] = ret("110190", sequencia=2, protocolo="135260000000004")
        novo = await enviar(cliente, cabecalho, "110190")
        assert novo.status_code == 200, novo.text
        assert (novo.json()["sequencia"], novo.json()["duplicado"]) == (2, False)

    async def test_complementar_e_servico_normal_sem_nfe(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        sem_nfe = await enviar(cliente, cabecalho, "110190", chaves_nfe=[])
        assert sem_nfe.status_code == 409, sem_nfe.text
        assert "921" in sem_nfe.json()["detail"]

        await _alterar_xml(sessao_db, "<tpCTe>0</tpCTe>", "<tpCTe>1</tpCTe>")
        complementar = await enviar(cliente, cabecalho, "110190")
        assert complementar.status_code == 409, complementar.text
        assert "869" in complementar.json()["detail"]
        assert enviados == []

    async def test_nfe_do_insucesso_que_nao_e_do_cte_e_864(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await enviar(cliente, cabecalho, "110190", chaves_nfe=[chave_nfe(7)])

        assert resposta.status_code == 409, resposta.text
        assert "864" in resposta.json()["detail"]
        assert enviados == []

    async def test_servico_diferente_de_normal_nao_informa_nfe(
        self, cliente, cabecalho, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret("110190")
        await _alterar_xml(sessao_db, "<tpServ>0</tpServ>", "<tpServ>1</tpServ>")

        com_nfe = await enviar(cliente, cabecalho, "110190")
        assert com_nfe.status_code == 409, com_nfe.text
        assert "922" in com_nfe.json()["detail"]
        assert enviados == []

        sem_nfe = await enviar(cliente, cabecalho, "110190", chaves_nfe=[])
        assert sem_nfe.status_code == 200, sem_nfe.text

    async def test_regras_do_corpo_sao_422(self, cliente, cabecalho, capturar) -> None:
        _estado, enviados = capturar
        for troca in (
            {"justificativa": None},  # motivo 4 exige justificativa (926)
            {"motivo": "2"},  # justificativa só com motivo 4 (926)
            {"imagem_base64": "AAAA"},  # imagem e data do hash vão juntas
            {"imagem_base64": "não é base64!", "data_hora_hash": "2026-11-27T10:00:00-03:00"},
            {"data_hora_tentativa": "2026-11-25T10:00:00-03:00"},  # 918
            {"data_hora_tentativa": "2999-01-01T10:00:00-03:00"},  # 918
            {
                "imagem_base64": "AAAA",
                "data_hora_hash": "2999-01-01T10:00:00-03:00",
            },  # 919
            {
                "imagem_base64": "AAAA",
                "data_hora_hash": "2026-11-25T10:00:00-03:00",
            },  # 919
            {"motivo": "9"},
        ):
            resposta = await enviar(cliente, cabecalho, "110190", **troca)
            assert resposta.status_code == 422, (troca, resposta.text)
        assert enviados == []

    async def test_insucesso_com_imagem_calcula_o_hash(self, cliente, cabecalho, capturar) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret("110190")

        resposta = await enviar(
            cliente,
            cabecalho,
            "110190",
            imagem_base64=base64.b64encode(IMAGEM).decode(),
            data_hora_hash="2026-11-27T10:01:00-03:00",
            posicao={"latitude": "1.5", "longitude": "2.5"},
        )

        assert resposta.status_code == 200, resposta.text
        corpo = detalhe(enviados[0]["corpo"])
        assert corpo.findtext(f"{{{NS}}}hashTentativaEntrega") == ev.hash_imagem(CHAVE, IMAGEM)

    async def test_cancelamento_de_protocolo_inexistente_e_866(
        self, cliente, cabecalho, capturar
    ) -> None:
        _estado, enviados = capturar

        resposta = await cancelar_insucesso(cliente, cabecalho, "999999999999999")

        assert resposta.status_code == 409, resposta.text
        assert "866" in resposta.json()["detail"]
        assert enviados == []


class TestFonteOficial:
    """As regras citadas nos módulos, lidas no MOC e na NT versionados (extração do PDF)."""

    def test_sequencia_maxima_de_cada_evento(self) -> None:
        from tests.test_cteos_nao_aplicavel import MOC, _paginas

        texto = " ".join(_paginas(MOC)[62:76])
        assert "(1-999)" in texto and "(1-99)" in texto and "(1-20)" in texto
        assert ev.SEQUENCIA_MAXIMA["110180"] == ev.SEQUENCIA_MAXIMA["110181"] == 999
        assert ev.SEQUENCIA_MAXIMA["110190"] == ev.SEQUENCIA_MAXIMA["110191"] == 999
        assert ev.SEQUENCIA_MAXIMA["110170"] == 99
        assert ev.SEQUENCIA_MAXIMA["110160"] == 20
