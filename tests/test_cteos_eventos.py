"""Eventos do CT-e OS pela rota: cancelamento (110111) e carta de correção (110110).

Tudo pela rota HTTP real, com PostgreSQL real e o transporte SOAP falso (`transporte_falso`): nada fala com a
SEFAZ. O CT-e OS de cada teste sai da própria rota de emissão (`/cte-os/emitir`), com protocolo e
`cteOSProc` gravados — é ele que os eventos referenciam.

O que se prova (MOC CT-e 4.00, Visão Geral):

- o evento enviado passa no `eventoCTe_v4.00.xsd` **e** no XSD do evento (`evCancCTe`/`evCCeCTe`); o
  registro grava o `procEventoCTe` válido no `procEventoCTe_v4.00.xsd`;
- sequência: cancelamento sempre 1 (§6.2.1 O01), carta de correção de 1 a 20 (§6.4.1 O01); rejeição não
  consome sequência; tentativa pendente repetida sai na mesma sequência;
- **o mesmo evento repetido não é transmitido de novo nem duplicado**;
- 631 (§5 N16) aceita o cancelamento sem prova; na carta de correção só repetindo pendente nossa;
- recusas conferíveis aqui não vão ao autorizador: CT-e OS cancelado, cancelamento com CC-e registrada
  (§6.2.1 O14), documento sem autorização, XML fora do XSD (422 `REGRA_LEIAUTE`, sem gravar nem transmitir);
- falha de transporte é 504 retentável e deixa a tentativa pendente; recusa do autorizador é resposta com
  `aceito = false`, sem retentativa;
- **isolamento**: outro tenant recebe 404 e nada é enviado.

As respostas sintéticas são validadas no `retEventoCTe_v4.00.xsd` antes do uso (`test_respostas_seguem_o_xsd`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from app.core.resiliencia import registro_padrao
from app.cte import cancelamento
from app.cte.evento import SCHEMA_DO_DETALHE, SCHEMA_EVENTO, X_COND_USO
from app.cte.evento_retorno import SCHEMA_PROC
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import select

from tests.cteos_comum import (
    CHAVE,
    NS,
    PROTOCOLO,
    PROTOCOLO_EVENTO,
    URL_EVENTO,
    endpoints_cteos,
    pedido,
    ret_cteos,
    ret_evento,
)

NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoEventoV4"
BASE = f"/v1/transportes/cte-os/{CHAVE}"
JUSTIFICATIVA = "servico de fretamento nao realizado"
CORRECAO = {"grupo": "compl", "campo": "xObs", "valor": "VIAGEM REMARCADA PARA 28/11"}
SCHEMAS = SCHEMA_EVENTO.parent


def schema(arquivo) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(arquivo)))


@pytest.fixture(autouse=True)
def prazo_em_aberto(monkeypatch):
    """O CT-e daqui tem data fixa: o aviso das 168 h não pode depender do dia em que o teste roda."""
    monkeypatch.setattr(cancelamento, "agora", lambda: datetime(2026, 11, 1, tzinfo=UTC))


@pytest.fixture(autouse=True)
def circuitos_limpos():
    """Falha simulada de um teste não pode abrir o circuito da UF para o seguinte."""
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    for linha in endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()


@pytest.fixture
async def emitido(cliente, tenant_pronto, transporte_falso, endpoints) -> dict:
    """CT-e OS autorizado pela rota de emissão (o que os eventos referenciam)."""
    transporte_falso["resposta"] = ret_cteos()
    resposta = await cliente.post(
        "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    return tenant_pronto["cabecalho"]


@pytest.fixture
def capturar(transporte_falso):
    """Responde o combinado (ou levanta a exceção combinada) e guarda cada envelope enviado."""
    enviados: list[dict] = []
    estado: dict = {"resposta": ret_evento()}

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        resposta = estado["resposta"]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    transporte_falso["impl"] = impl
    return estado, enviados


def evento_enviado(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}cteDadosMsg")
    assert dados is not None, "wrapper cteDadosMsg ausente ou em namespace errado"
    return etree.fromstring(etree.tostring(dados[0]))


def detalhe(evento: etree._Element) -> etree._Element:
    return etree.fromstring(etree.tostring(evento.find(f".//{{{NS}}}detEvento")[0]))  # type: ignore[index]


async def _documento(sessao_db) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    ).scalar_one()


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


async def cancelar(cliente, cabecalho, **extra):
    return await cliente.post(
        f"{BASE}/cancelar", json={"justificativa": JUSTIFICATIVA, **extra}, headers=cabecalho
    )


async def corrigir(cliente, cabecalho, *correcoes: dict, **extra):
    return await cliente.post(
        f"{BASE}/carta-correcao",
        json={"correcoes": list(correcoes or (CORRECAO,)), **extra},
        headers=cabecalho,
    )


@pytest.mark.parametrize(
    "resposta",
    [
        ret_evento(soap=False),
        ret_evento("134", soap=False),
        ret_evento("631", motivo="Rejeicao: Duplicidade de evento", protocolo=None, soap=False),
        ret_evento("220", motivo="Rejeicao: CT-e autorizado ha mais de 7 dias", soap=False),
        ret_evento("135", tipo="110110", sequencia=2, soap=False),
    ],
)
def test_respostas_seguem_o_xsd(resposta: bytes) -> None:
    assert schema(SCHEMAS / "retEventoCTe_v4.00.xsd").validate(etree.fromstring(resposta))


def sem_campo(corpo: bytes, campo: str) -> bytes:
    """Tira um campo do `infEvento` do retorno, como o XSD permite (e o `tpAmb`, que a leitura tolera)."""
    return re.sub(rf"<{campo}>[^<]*</{campo}>".encode(), b"", corpo)


class TestProvaDoRetorno:
    """Ambiente, chave, tipo e sequência têm de vir e bater para o aceite valer; senão fica pendente."""

    @pytest.mark.parametrize("campo", ["tpAmb", "chCTe", "tpEvento", "nSeqEvento"])
    async def test_aceite_sem_um_dos_quatro_campos_fica_pendente(
        self, cliente, emitido, capturar, sessao_db, campo
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = sem_campo(ret_evento(), campo)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.protocolo_evento, pendente.proc_evento) == (
            None,
            None,
            None,
        )
        estado["resposta"] = ret_evento()
        assert (await cancelar(cliente, emitido)).status_code == 200

    @pytest.mark.parametrize(
        "troca",
        [{"tp_amb": "1"}, {"tipo": "110110"}, {"sequencia": 2}, {"chave": "9" * 44}],
        ids=["ambiente", "tipo", "sequencia", "chave"],
    )
    async def test_aceite_com_campo_trocado_fica_pendente(
        self, cliente, emitido, capturar, sessao_db, troca
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(**troca)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None

    @pytest.mark.parametrize("campo", ["tpAmb", "chCTe", "tpEvento", "nSeqEvento"])
    async def test_631_sem_um_dos_quatro_campos_nao_e_aceite(
        self, cliente, emitido, capturar, sessao_db, campo
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = sem_campo(ret_evento("631", protocolo=None), campo)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_631_com_campo_trocado_nao_e_aceite(self, cliente, emitido, capturar) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("631", protocolo=None, sequencia=2)

        assert (await cancelar(cliente, emitido)).status_code == 504

    async def test_rejeicao_sem_os_campos_continua_rejeicao(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("574", protocolo=None, com_vinculo=False)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["aceito"] is False
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "574")]


class TestCancelamento:
    async def test_135_cancela_e_grava_a_prova(self, cliente, emitido, capturar, sessao_db) -> None:
        _estado, enviados = capturar

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "chave": CHAVE,
            "tipo_evento": "110111",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado ao CT-e",
            "protocolo": PROTOCOLO_EVENTO,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
            "avisos": [],
        }
        # Uma chamada, para a URL do modelo 67 na tabela, com evento válido nos dois XSD.
        assert [item["url"] for item in enviados] == [URL_EVENTO]
        evento = evento_enviado(enviados[0]["corpo"])
        assert schema(SCHEMA_EVENTO).validate(evento)
        assert schema(SCHEMA_DO_DETALHE["evCancCTe"]).validate(detalhe(evento))
        assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO
        assert evento.findtext(f".//{{{NS}}}xJust") == JUSTIFICATIVA
        assert evento.findtext(f".//{{{NS}}}CNPJ") == "11222333000181"
        assert evento.findtext(f".//{{{NS}}}chCTe") == CHAVE
        assert evento.findtext(f".//{{{NS}}}tpAmb") == "2"
        assert evento.findtext(f".//{{{NS}}}nSeqEvento") == "1"
        assert evento.find(f"{{{NS}}}infEvento").get("Id") == f"ID110111{CHAVE}001"  # type: ignore[union-attr]

        documento = await _documento(sessao_db)
        assert documento.cancelado_em is not None and documento.cancelado_em.tzinfo is not None
        [gravado] = await _eventos(sessao_db)
        assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == ("110111", 1, "135")
        assert gravado.protocolo_evento == PROTOCOLO_EVENTO
        assert "<Signature" in (gravado.xml_evento or "")
        proc = etree.fromstring((gravado.proc_evento or "").encode("utf-8"))
        assert schema(SCHEMA_PROC).validate(proc)
        assert [etree.QName(filho).localname for filho in proc] == ["eventoCTe", "retEventoCTe"]

        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao == "cteos.evento")
                )
            )
            .scalars()
            .all()
        )
        assert [(item.recurso_id, item.resultado) for item in auditoria] == [(CHAVE, "135")]

    async def test_repetido_devolve_o_gravado_sem_transmitir(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        primeira = await cancelar(cliente, emitido)
        segunda = await cancelar(cliente, emitido)

        assert primeira.status_code == segunda.status_code == 200
        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1
        assert len(await _eventos(sessao_db)) == 1

    async def test_rejeicao_nao_cancela_e_nao_consome_sequencia(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(
            "220", motivo="Rejeicao: CT-e autorizado ha mais de 7 dias", protocolo=None
        )

        recusado = await cancelar(cliente, emitido)

        assert recusado.status_code == 200, recusado.text
        assert recusado.json()["aceito"] is False
        assert recusado.json()["cstat"] == "220"
        assert recusado.json()["comprovado"] is False
        assert (await _documento(sessao_db)).cancelado_em is None

        estado["resposta"] = ret_evento()
        aceito = await cancelar(cliente, emitido)
        assert aceito.json()["sequencia"] == 1
        assert aceito.json()["aceito"] is True
        assert len(enviados) == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    async def test_631_aceita_sem_prova(self, cliente, emitido, capturar, sessao_db) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(
            "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (True, True, False)
        # O 631 não diz qual autorização foi cancelada: quem prova é o evento que a consulta lista.
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_queda_e_504_retentavel_e_a_repeticao_resolve(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")

        caiu = await cancelar(cliente, emitido)

        assert caiu.status_code == 504, caiu.text
        assert caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert caiu.json()["retryable"] is True
        assert (await _documento(sessao_db)).cancelado_em is None
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

        estado["resposta"] = ret_evento(
            "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )
        repetido = await cancelar(cliente, emitido)
        assert repetido.status_code == 200, repetido.text
        assert repetido.json()["aceito"] is True
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_cancelamento_com_cce_registrada_nao_e_enviado(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        assert (await corrigir(cliente, emitido)).status_code == 200

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "O14" in resposta.json()["detail"]
        assert len(enviados) == 1

    async def test_documento_so_gerado_nao_recebe_evento(
        self, cliente, tenant_pronto, endpoints, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        gerado = await cliente.post(
            "/v1/transportes/cte-os", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert gerado.status_code == 200, gerado.text

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_outro_tenant_e_404_e_nada_e_enviado(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)

        resposta = await cancelar(cliente, outro["cabecalho"])

        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert enviados == []
        assert (await _documento(sessao_db)).cancelado_em is None
        assert await _eventos(sessao_db) == []

    async def test_cte_57_de_mesma_chave_nao_e_cancelado_por_esta_rota(
        self, cliente, tenant_pronto, endpoints, capturar, sessao_db
    ) -> None:
        """A rota lê só `cteos`: um CT-e 57 gravado com a mesma chave não é achado."""
        from uuid import UUID

        _estado, enviados = capturar
        sessao_db.add(
            FiscalDocument(
                tenant_id=UUID(tenant_pronto["tenant"]["id"]),
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo=PROTOCOLO,
                codigo_status="100",
                xml_assinado=f'<CTe xmlns="{NS}"/>',
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 404, resposta.text
        assert enviados == []

    async def test_sem_endpoint_e_501_sem_gravar(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from sqlalchemy import delete

        _estado, enviados = capturar
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_EVENTO
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "CT-e OS" in resposta.json()["detail"]
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_ambiente_divergente_e_422(self, cliente, emitido, capturar) -> None:
        _estado, enviados = capturar
        resposta = await cancelar(cliente, emitido, ambiente="producao")
        assert resposta.status_code == 422, resposta.text
        assert "diverge" in resposta.json()["detail"]
        assert enviados == []

    async def test_ambiente_confirmado_segue(self, cliente, emitido, capturar) -> None:
        resposta = await cancelar(cliente, emitido, ambiente="homologacao")
        assert resposta.status_code == 200, resposta.text

    @pytest.mark.parametrize(
        ("retorno", "trecho"),
        [
            (ret_evento(chave="52" + "0" * 42), "não corresponde"),
            (ret_evento(tp_amb="1"), "não corresponde"),
            (ret_evento(sequencia=2), "não corresponde"),
            (ret_evento(com_versao=False), "procEventoCTe"),
            (ret_evento(cstat=""), "ilegível"),
        ],
        ids=["outra-chave", "outro-ambiente", "outra-sequencia", "proc-fora-do-xsd", "sem-cstat"],
    )
    async def test_retorno_sem_prova_e_504_e_nao_cancela(
        self, cliente, emitido, capturar, sessao_db, retorno: bytes, trecho: str
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = retorno

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 504, resposta.text
        assert trecho in resposta.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

    async def test_soap_fault_fica_sem_desfecho_como_a_queda(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        """SOAP Fault no evento é tratado como a queda: não prova que o evento ficou de fora."""
        estado, _enviados = capturar
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha interna</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )
        resposta = await cancelar(cliente, emitido)
        # O Fault no evento não prova que ele ficou de fora: como a queda, desfecho desconhecido e retentável.
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        assert "desfecho desconhecido" in resposta.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_resposta_que_nao_e_retevento_e_504(self, cliente, emitido, capturar) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_cteos()  # envelope de outro serviço
        resposta = await cancelar(cliente, emitido)
        assert resposta.status_code == 504, resposta.text

    async def test_circuito_aberto_e_504(self, cliente, emitido, capturar, monkeypatch) -> None:
        from app.core.circuit import CircuitoAberto
        from app.cteos import evento_servico

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(evento_servico, "executar", abre)
        resposta = await cancelar(cliente, emitido)
        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]

    async def test_concorrencia_transmite_no_maximo_uma_vez_por_pedido(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        import asyncio

        _estado, enviados = capturar
        respostas = await asyncio.gather(*(cancelar(cliente, emitido) for _ in range(3)))

        assert {r.status_code for r in respostas} <= {200, 409}
        assert any(r.status_code == 200 and r.json()["aceito"] for r in respostas)
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]
        # Repetido depois de concluído, devolve o gravado sem transmitir.
        antes = len(enviados)
        assert (await cancelar(cliente, emitido)).json()["duplicado"] is True
        assert len(enviados) == antes


class TestRecusasDoPedido:
    async def test_sem_certificado_e_422(self, cliente, emitido, capturar, sessao_db) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import update

        _estado, enviados = capturar
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
        assert enviados == []

    async def test_certificado_de_outro_cnpj_base_e_422(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        from app.certificates import service as certificados
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import update

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        _estado, enviados = capturar
        documento = await _documento(sessao_db)
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await certificados.registrar(
            sessao_db,
            documento.tenant_id,
            apelido="outro",
            pfx=gerar_pfx(cnpj="11444777000161"),
            senha=SENHA.decode(),
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert enviados == []

    async def test_justificativa_que_encolhe_ao_normalizar_e_pedido_invalido(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        """O corpo passa no tamanho mínimo, mas os espaços repetidos são colapsados no `xJust`."""
        _estado, enviados = capturar
        resposta = await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": "a" + " " * 20 + "b"}, headers=emitido
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "justificativa" in resposta.json()["detail"]
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_outra_requisicao_que_conclui_o_evento_durante_a_rede_e_409_sem_sobrescrever(
        self, cliente, emitido, capturar, sessao_db, monkeypatch
    ) -> None:
        """A trava só volta depois da rede, com a linha relida: outra requisição resolveu a mesma linha e vale."""
        from app.cteos import evento_servico
        from app.db.session import obter_sessionmaker
        from sqlalchemy import update

        _estado, enviados = capturar
        original = evento_servico.travar
        chamadas = {"n": 0}

        async def travar_e_concluir_por_fora(sessao, tenant_id, chave):
            chamadas["n"] += 1
            if chamadas["n"] == 2:
                async with obter_sessionmaker()() as outra:
                    await outra.execute(
                        update(NfeEvento).values(cstat="135", proc_evento="<procEventoCTe/>")
                    )
                    await outra.commit()
            await original(sessao, tenant_id, chave)

        monkeypatch.setattr(evento_servico, "travar", travar_e_concluir_por_fora)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert len(enviados) == 1
        sessao_db.expire_all()
        [linha] = (await sessao_db.execute(select(NfeEvento))).scalars().all()
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)

    async def test_retorno_sem_prova_e_504_do_catalogo_e_fica_guardado(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(motivo="x" * 300)

        resposta = await cancelar(cliente, emitido)

        assert resposta.status_code == 504, resposta.text
        assert "não respondeu" not in resposta.json()["detail"]
        sessao_db.expire_all()
        [linha] = (await sessao_db.execute(select(NfeEvento))).scalars().all()
        assert linha.cstat is None and linha.reservado_ate is None
        assert "x" * 300 in (linha.motivo or "")

    async def test_justificativa_curta_e_422(self, cliente, emitido, capturar) -> None:
        resposta = await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": "curta"}, headers=emitido
        )
        assert resposta.status_code == 422

    async def test_chave_torta_e_422(self, cliente, emitido) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte-os/123/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=emitido,
        )
        assert resposta.status_code == 422

    async def test_sem_credencial_e_401(self, cliente) -> None:
        resposta = await cliente.post(f"{BASE}/cancelar", json={"justificativa": JUSTIFICATIVA})
        assert resposta.status_code == 401


class TestCartaCorrecao:
    async def test_135_registra_com_condicao_de_uso_e_prova(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")

        resposta = await corrigir(cliente, emitido)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["tipo_evento"], corpo["sequencia"], corpo["aceito"]) == ("110110", 1, True)
        assert corpo["comprovado"] is True
        evento = evento_enviado(enviados[0]["corpo"])
        assert schema(SCHEMA_EVENTO).validate(evento)
        assert schema(SCHEMA_DO_DETALHE["evCCeCTe"]).validate(detalhe(evento))
        assert evento.findtext(f".//{{{NS}}}xCondUso") == X_COND_USO
        assert evento.findtext(f".//{{{NS}}}valorAlterado") == CORRECAO["valor"]
        assert evento.find(f"{{{NS}}}infEvento").get("Id") == f"ID110110{CHAVE}001"  # type: ignore[union-attr]
        [gravado] = await _eventos(sessao_db)
        assert schema(SCHEMA_PROC).validate(etree.fromstring(gravado.proc_evento.encode()))  # type: ignore[union-attr]
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_igual_a_ultima_registrada_nao_retransmite(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        primeira = await corrigir(cliente, emitido)
        segunda = await corrigir(cliente, emitido)

        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1
        assert len(await _eventos(sessao_db)) == 1

    async def test_conteudo_novo_sai_na_sequencia_seguinte(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        await corrigir(cliente, emitido)
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)

        segunda = await corrigir(cliente, emitido, {**CORRECAO, "valor": "OUTRO TEXTO"})

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["sequencia"] == 2
        assert evento_enviado(enviados[1]["corpo"]).findtext(f".//{{{NS}}}nSeqEvento") == "2"
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [
            (1, "135"),
            (2, "135"),
        ]

    async def test_rejeitada_nao_consome_sequencia(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(
            "681",
            tipo="110110",
            motivo="Rejeicao: Informacao nao pode ser alterada",
            protocolo=None,
        )
        recusada = await corrigir(cliente, emitido)
        assert recusada.json()["aceito"] is False

        estado["resposta"] = ret_evento(tipo="110110")
        aceita = await corrigir(cliente, emitido, {**CORRECAO, "valor": "CORRIGIDO"})
        assert aceita.json()["sequencia"] == 1
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    async def test_pendente_repetida_sai_na_mesma_sequencia(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        assert (await corrigir(cliente, emitido)).status_code == 504

        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        repetida = await corrigir(cliente, emitido)

        assert repetida.status_code == 200, repetida.text
        assert (repetida.json()["sequencia"], repetida.json()["aceito"]) == (1, True)
        assert repetida.json()["comprovado"] is False
        # O XML guardado é o da tentativa pendente: é o que pode estar no autorizador.
        [gravado] = await _eventos(sessao_db)
        assert gravado.cstat == "631"
        assert evento_enviado(enviados[0]["corpo"]).findtext(f".//{{{NS}}}dhEvento") in (
            gravado.xml_evento or ""
        )

    async def test_pendente_de_outro_conteudo_e_pulada(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        await corrigir(cliente, emitido)

        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        nova = await corrigir(cliente, emitido, {**CORRECAO, "valor": "OUTRA"})

        assert nova.json()["sequencia"] == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [
            (1, None),
            (2, "135"),
        ]

    async def test_631_sem_pendente_nossa_e_409_e_ocupa_a_sequencia(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)

        ocupada = await corrigir(cliente, emitido)

        assert ocupada.status_code == 409, ocupada.text
        assert ocupada.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        seguinte = await corrigir(cliente, emitido, {**CORRECAO, "valor": "OUTRA"})
        assert seguinte.json()["sequencia"] == 2

    async def test_limite_de_20_recusa_sem_transmitir(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        documento = await _documento(sessao_db)
        for sequencia in range(1, 21):
            sessao_db.add(
                NfeEvento(
                    tenant_id=documento.tenant_id,
                    fiscal_document_id=documento.id,
                    tipo_evento="110110",
                    sequencia=sequencia,
                    cstat="631",
                    xml_evento=None,  # evento de outra origem
                )
            )
        await sessao_db.commit()

        resposta = await corrigir(cliente, emitido)

        assert resposta.status_code == 422, resposta.text
        assert "636" in resposta.json()["detail"]
        assert enviados == []

    async def test_cte_os_cancelado_nao_recebe_cce(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        assert (await cancelar(cliente, emitido)).json()["aceito"] is True

        resposta = await corrigir(cliente, emitido)

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "218" in resposta.json()["detail"]
        assert len(enviados) == 1

    async def test_fora_do_xsd_e_regra_leiaute_sem_gravar_nem_transmitir(
        self, cliente, emitido, capturar, sessao_db
    ) -> None:
        """`nroItemAlterado` é de 01 a 99 no `evCCeCTe_v4.00.xsd` (MOC §6.4.1 O03)."""
        _estado, enviados = capturar

        resposta = await corrigir(cliente, emitido, {**CORRECAO, "item": 100})

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "evento do CT-e 4.00" in resposta.json()["detalhes"][0]["regra"]
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_sem_correcoes_e_422(self, cliente, emitido) -> None:
        resposta = await cliente.post(
            f"{BASE}/carta-correcao", json={"correcoes": []}, headers=emitido
        )
        assert resposta.status_code == 422
