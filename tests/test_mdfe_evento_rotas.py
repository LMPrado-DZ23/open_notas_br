"""Rotas de evento do MDF-e: cancelamento, encerramento, inclusão de condutor e de DF-e.

O que se prova, além do caminho feliz de cada evento:

- **`135` registra** (e, no cancelamento, marca `cancelado_em`), grava o evento assinado e o
  `procEventoMDFe` válido no schema; **`631`** (duplicidade no autorizador) também conta como aceite;
- **rejeição não muda o documento** e **não consome a sequência**: o MOC fixa `nSeqEvento = 1` para
  cancelamento e encerramento (itens 6.1.1 e 6.2.1), então a nova tentativa tem de sair com a mesma sequência;
- **evento único já aceito é devolvido sem nova chamada** ao autorizador;
- **chave de outro tenant é 404**, chave torta é 422, sem credencial é 401;
- **timeout, SOAP Fault, circuito aberto e resposta ilegível são 504** e não gravam aceite, nos quatro eventos;
- **sem endpoint de `MDFeRecepcaoEvento` é 501**, com o que falta dito na mensagem;
- **o ambiente é o do documento gravado**, não um campo do pedido.

Nada aqui fala com a SEFAZ: o transporte é o dublê de `transporte_falso`.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from app.core.schemas import raiz_schemas
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_tags_comum import chave_impossivel
from tests.disputa import outro_envio_no_meio
from tests.nfe_comum import habilitar_producao
from tests.test_mdfe_evento import ret_evento
from tests.test_mdfe_transmissao import payload, ret_mdfe
from tests.test_transporte_schemas import CHAVE_DOC, CHAVE_DOC_2, CHAVE_MDFE

NS = "http://www.portalfiscal.inf.br/mdfe"
NS_SERVICO = "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeRecepcaoEvento"
CHAVE = CHAVE_MDFE
PROTOCOLO_MDFE = "135260000000077"
JUSTIFICATIVA = "erro de digitacao no valor da carga"
URL_EVENTO = "https://mdfe-homologacao.svrs.rs.gov.br/ws/mdferecepcaoevento/MDFeRecepcaoEvento.asmx"
FONTE = "https://svn.code.sf.net/p/acbr/code/trunk2/Fontes/ACBrDFe/ACBrMDFe/ACBrMDFeServicos.ini"
BASE = f"/v1/transportes/mdfe/{CHAVE}"
DIR = raiz_schemas() / "mdfe-3.00"

CONDUTOR = {"nome": "JOAO DA SILVA", "cpf": "12345678909"}
ENCERRAMENTO = {"municipio_ibge": "5208707", "data_encerramento": "2026-12-03"}
INCLUSAO_DFE = {
    "municipio_carregamento_ibge": "5208707",
    "municipio_carregamento": "GOIANIA",
    "documentos": [
        {
            "municipio_descarga_ibge": "5208707",
            "municipio_descarga": "GOIANIA",
            "chave_nfe": CHAVE_DOC,
        },
        {
            "municipio_descarga_ibge": "5201108",
            "municipio_descarga": "ANAPOLIS",
            "chave_nfe": CHAVE_DOC_2,
        },
    ],
}


def envelope(retorno: bytes) -> bytes:
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + retorno
        + b"</soap:Body></soap:Envelope>"
    )


def resposta(cstat: str = "135", **extra) -> bytes:
    return envelope(ret_evento(cstat, **extra))


def sem_campo(corpo: bytes, campo: str) -> bytes:
    """Tira um campo do `infEvento` do retorno, como o XSD permite (e o `tpAmb`, que a leitura tolera)."""
    import re

    return re.sub(rf"<{campo}>[^<]*</{campo}>".encode(), b"", corpo)


def schema(arquivo: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(DIR / arquivo)))


def _endpoint(servico: ServicoSefaz, url: str, *, ambiente: str = "2") -> WebserviceSefaz:
    return WebserviceSefaz(
        modelo="58",
        uf="GO",
        ambiente=ambiente,
        servico=servico,
        url=url,
        versao_layout="3.00",
        versao_soap="1.2",
        fonte_url=FONTE,
        autorizador="SVRS",
    )


@pytest.fixture
async def endpoint_emissao(sessao_db) -> None:
    sessao_db.add(
        _endpoint(
            ServicoSefaz.MDFE_RECEPCAO_SINC,
            "https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx",
        )
    )
    await sessao_db.commit()


@pytest.fixture
async def endpoint_evento(sessao_db) -> None:
    sessao_db.add(_endpoint(ServicoSefaz.MDFE_RECEPCAO_EVENTO, URL_EVENTO))
    await sessao_db.commit()


async def _emitir(cliente, cabecalho, transporte_falso) -> None:
    """Emite pelo caminho que **persiste** o MDF-e com protocolo: é ele que os eventos referenciam."""
    transporte_falso["resposta"] = ret_mdfe()
    emitido = await cliente.post("/v1/transportes/mdfe/emitir", json=payload(), headers=cabecalho)
    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["protocolo"] == PROTOCOLO_MDFE


@pytest.fixture
async def documento_mdfe(
    cliente, tenant_pronto, transporte_falso, endpoint_emissao, endpoint_evento
) -> None:
    await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso)


@pytest.fixture
def capturar(transporte_falso):
    """Devolve a resposta combinada e guarda cada envelope enviado, para conferir o que saiu."""
    enviados: list[dict] = []
    estado = {"resposta": resposta()}

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        return estado["resposta"]

    transporte_falso["impl"] = impl
    return estado, enviados


def evento_enviado(corpo: bytes) -> etree._Element:
    """O `eventoMDFe` de dentro do envelope, como documento próprio."""
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}mdfeDadosMsg")
    assert dados is not None, "wrapper mdfeDadosMsg ausente ou em namespace errado"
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


async def _tenant_do_cabecalho(sessao_db, dados: dict) -> Tenant:
    return (
        await sessao_db.execute(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    ).scalar_one()


def _documento_manual(tenant_id, **extra) -> FiscalDocument:
    dados = {
        "tenant_id": tenant_id,
        "tipo_documento": "mdfe",
        "ambiente": "homologacao",
        "chave": CHAVE,
        "protocolo": PROTOCOLO_MDFE,
        "codigo_status": "100",
        "xml_assinado": (
            f'<MDFe xmlns="{NS}"><infMDFe><emit><CNPJ>11222333000181</CNPJ></emit></infMDFe></MDFe>'
        ),
    }
    dados.update(extra)
    return FiscalDocument(**dados)


async def _trava_livre_na_rede(tenant_id, chave_trava: str) -> bool:
    """Numa segunda conexão: a trava do evento está livre agora? (`pg_try_advisory_xact_lock`)."""
    from app.core.idempotencia import identificador
    from app.db.session import obter_sessionmaker
    from sqlalchemy import text

    async with obter_sessionmaker()() as outra:
        obtida = (
            await outra.execute(
                text("select pg_try_advisory_xact_lock(:c)"),
                {"c": identificador(tenant_id, chave_trava)},
            )
        ).scalar_one()
        await outra.rollback()
    return bool(obtida)


class TestTravaDuranteARede:
    """Nada fica travado enquanto o autorizador responde; a trava volta depois, com a linha relida."""

    async def test_cancelamento_nao_segura_a_trava_na_rede(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        vistas: list[bool] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            vistas.append(await _trava_livre_na_rede(tenant.id, f"evento:mdfe:{CHAVE}:110111"))
            return resposta()

        transporte_falso["impl"] = impl
        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert retorno.status_code == 200, retorno.text
        assert vistas == [True]

    async def test_confirmacao_do_contratante_nao_segura_a_trava_na_rede(
        self, cliente, tenant_pronto, endpoint_evento, transporte_falso, sessao_db
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(sessao_db, tenant)
        vistas: list[bool] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            vistas.append(await _trava_livre_na_rede(tenant.id, f"evento:mdfe:{CHAVE}:110117"))
            return _ret("110117")

        transporte_falso["impl"] = impl
        retorno = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert retorno.status_code == 200, retorno.text
        assert vistas == [True]

    async def test_linha_resolvida_por_outra_requisicao_durante_a_rede_nao_e_sobrescrita(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        from app.db.session import obter_sessionmaker

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            # Outra requisição conclui a mesma linha enquanto esta espera a rede.
            async with obter_sessionmaker()() as outra:
                linha = (await outra.execute(select(NfeEvento))).scalars().one()
                linha.cstat = "135"
                linha.protocolo_evento = "935260000000999"
                linha.proc_evento = "<procEventoMDFe/>"
                await outra.commit()
            return resposta()

        transporte_falso["impl"] = impl
        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 409, retorno.text
        assert retorno.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        [linha] = await _eventos(sessao_db)
        assert linha.protocolo_evento == "935260000000999"

    @pytest.mark.parametrize("rota", ["cancelar", "pagamento-operacao", "alteracao-pagamento"])
    async def test_retorno_sem_prova_fica_guardado_na_tentativa_pendente(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, rota: str
    ) -> None:
        estado, _enviados = capturar
        tipo = {
            "cancelar": "110111",
            "pagamento-operacao": "110116",
            "alteracao-pagamento": "110118",
        }[rota]
        # 135 que fala deste evento, mas cujo `xMotivo` estoura o XSD do `procEventoMDFe` (255).
        estado["resposta"] = _ret(tipo, motivo="x" * 300)
        if rota == "pagamento-operacao":
            await _como_tac_agregado(sessao_db)
        corpo = {
            "cancelar": {"justificativa": JUSTIFICATIVA},
            "pagamento-operacao": PAGAMENTO,
            "alteracao-pagamento": {"pagamento": PAGAMENTO["pagamentos"][0]},
        }[rota]

        retorno = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 504, retorno.text
        detalhe_http = retorno.json()["detail"]
        assert "respondeu 135" in detalhe_http and "não passa no XSD" in detalhe_http
        assert "não respondeu" not in detalhe_http
        [linha] = await _eventos(sessao_db)
        assert linha.cstat is None and linha.proc_evento is None
        assert (linha.motivo or "").startswith("retorno do autorizador sem prova")
        assert "<retEvento" in (linha.motivo or "") and "x" * 300 in (linha.motivo or "")
        assert (await _documento(sessao_db)).cancelado_em is None


class TestCancelamento:
    async def test_135_marca_cancelado_e_grava_a_prova(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json() == {
            "chave": CHAVE,
            "tipo_evento": "110111",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado a MDF-e",
            "protocolo": "935260000000123",
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
        }

        # O que saiu: uma chamada, para a URL da tabela, com evento válido nos dois schemas.
        assert [item["url"] for item in enviados] == [URL_EVENTO]
        evento = evento_enviado(enviados[0]["corpo"])
        assert schema("eventoMDFe_v3.00.xsd").validate(evento)
        assert schema("evCancMDFe_v3.00.xsd").validate(detalhe(evento))
        assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert evento.findtext(f".//{{{NS}}}CNPJ") == "11222333000181"
        assert evento.findtext(f".//{{{NS}}}tpAmb") == "2"
        assert evento.find(f"{{{NS}}}infEvento").get("Id") == f"ID110111{CHAVE}01"  # type: ignore[union-attr]

        documento = await _documento(sessao_db)
        assert documento.cancelado_em is not None
        assert documento.cancelado_em.tzinfo is not None

        eventos = await _eventos(sessao_db)
        assert len(eventos) == 1
        assert eventos[0].tipo_evento == "110111"
        assert eventos[0].sequencia == 1
        assert eventos[0].cstat == "135"
        assert eventos[0].protocolo_evento == "935260000000123"
        assert "<Signature" in (eventos[0].xml_evento or "")
        proc = etree.fromstring((eventos[0].proc_evento or "").encode("utf-8"))
        assert schema("procEventoMDFe_v3.00.xsd").validate(proc)

        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao == "mdfe.evento")
                )
            )
            .scalars()
            .all()
        )
        assert len(auditoria) == 1
        assert auditoria[0].recurso_id == CHAVE
        assert auditoria[0].resultado == "135"

    async def test_631_do_autorizador_conta_como_aceite(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = resposta(
            "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["duplicado"] is True
        assert retorno.json()["aceito"] is True
        # Duplicidade diz que o evento existe, mas não devolve protocolo: o aceite vem sem prova.
        assert retorno.json()["comprovado"] is False
        assert retorno.json()["protocolo"] is None
        # O 631 não diz qual autorização foi cancelada: quem prova é o evento que a consulta lista.
        assert (await _documento(sessao_db)).cancelado_em is None
        eventos = await _eventos(sessao_db)
        # Duplicidade não devolve o par evento/protocolo: não há `proc` a montar.
        assert eventos[0].proc_evento is None

    async def test_rejeicao_nao_cancela_e_guarda_o_motivo(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = resposta(
            "220", motivo="Rejeicao: MDF-e autorizado ha mais de 24 horas", protocolo=None
        )

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 200, retorno.text
        corpo = retorno.json()
        assert corpo["aceito"] is False
        assert corpo["cstat"] == "220"
        assert "24 horas" in corpo["motivo"]
        assert (await _documento(sessao_db)).cancelado_em is None
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "220")]

    async def test_nova_tentativa_depois_de_rejeicao_reusa_a_sequencia_1(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        """MOC 6.1.1 (K01): cancelamento com `nSeqEvento` maior que 1 é rejeição 636."""
        estado, enviados = capturar
        estado["resposta"] = resposta("220", motivo="Rejeicao: prazo", protocolo=None)
        primeira = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        estado["resposta"] = resposta()
        segunda = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert primeira.json()["sequencia"] == 1
        assert segunda.json()["sequencia"] == 1
        assert segunda.json()["aceito"] is True
        sequencias = [
            evento_enviado(item["corpo"]).findtext(f".//{{{NS}}}nSeqEvento") for item in enviados
        ]
        assert sequencias == ["1", "1"]
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "135")]
        assert eventos[0].proc_evento is not None

    async def test_repetir_cancelamento_aceito_nao_chama_o_autorizador(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        primeira = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        segunda = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert primeira.status_code == 200, primeira.text
        assert segunda.status_code == 200, segunda.text
        assert len(enviados) == 1
        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(await _eventos(sessao_db)) == 1

    async def test_timeout_e_504_e_nao_cancela(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroTransporte("timeout")

        transporte_falso["impl"] = cai

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert retorno.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert (await _documento(sessao_db)).cancelado_em is None
        pendentes = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in pendentes] == [(1, None)]
        assert "<Signature" in (pendentes[0].xml_evento or "")

        # A nova tentativa sai com a mesma sequência: se o primeiro envio tiver chegado, o autorizador
        # responde 631 e o motor trata como aceite, em vez de queimar a sequência 2.
        transporte_falso["impl"] = None
        transporte_falso["resposta"] = resposta(
            "631", motivo="Rejeicao: Duplicidade", protocolo=None
        )
        de_novo = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert de_novo.json()["sequencia"] == 1
        assert de_novo.json()["aceito"] is True

    @pytest.mark.parametrize(
        ("rota", "corpo"),
        [
            ("cancelar", {"justificativa": JUSTIFICATIVA}),
            ("encerrar", ENCERRAMENTO),
            ("condutores", CONDUTOR),
            ("dfe", INCLUSAO_DFE),
        ],
    )
    async def test_soap_fault_fica_sem_desfecho_como_a_queda(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, rota, corpo
    ) -> None:
        """SOAP Fault no evento é tratado como a queda (504, retentável): não prova que o evento ficou de fora."""
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha interna</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )

        retorno = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 504, retorno.text
        assert retorno.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert retorno.json()["retryable"] is True
        assert "SOAP Fault" in retorno.json()["detail"]
        # A tentativa fica gravada sem aceite, e o documento não muda.
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]
        documento = await _documento(sessao_db)
        assert documento.cancelado_em is None
        assert documento.encerrado_em is None

    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.mdfe import evento_servico

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(evento_servico, "executar", abre)

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert retorno.status_code == 504, retorno.text
        assert "circuito aberto" in retorno.json()["detail"]

    async def test_resposta_ilegivel_e_504_e_nao_grava(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        # Raiz certa, conteúdo ilegível (sem `cStat`): passa pelo envelope e o intérprete recusa.
        transporte_falso["resposta"] = envelope(
            f'<retEventoMDFe xmlns="{NS}" versao="3.00"/>'.encode()
        )

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert "retEventoMDFe" in retorno.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

    async def test_retorno_de_outro_servico_e_504_e_nao_grava(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        # Raiz de outro serviço: barrada no `desenvelopar` (registro de serviços) — resposta inesperada do
        # autorizador, desfecho desconhecido, nunca sucesso.
        transporte_falso["resposta"] = envelope(f'<retConsSitMDFe xmlns="{NS}"/>'.encode())

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert "desfecho desconhecido" in retorno.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

    @pytest.mark.parametrize(
        "extra",
        [
            {"chave": "52" + "9" * 42},
            {"tipo": "110112"},
            {"sequencia": 2},
            {"tp_amb": "1"},
        ],
    )
    async def test_registro_que_nao_corresponde_ao_evento_enviado_nao_e_aceite(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, extra
    ) -> None:
        """`135` de outra chave, tipo, sequência ou ambiente não prova o registro **deste** evento."""
        transporte_falso["resposta"] = resposta("135", **extra)

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert "não corresponde" in retorno.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None
        # O desfecho fica desconhecido: a intenção continua gravada, sem aceite.
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]


class TestEncerramento:
    async def test_135_grava_evento_e_nao_marca_cancelamento(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110112")

        retorno = await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["tipo_evento"] == "110112"
        assert retorno.json()["aceito"] is True
        assert retorno.json()["sequencia"] == 1

        evento = evento_enviado(enviados[0]["corpo"])
        assert schema("eventoMDFe_v3.00.xsd").validate(evento)
        dados = detalhe(evento)
        assert schema("evEncMDFe_v3.00.xsd").validate(dados)
        assert dados.findtext(f"{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert dados.findtext(f"{{{NS}}}dtEnc") == "2026-12-03"
        # A UF sai do próprio código do município (MOC 6.2.1, K03): não há como divergirem.
        assert dados.findtext(f"{{{NS}}}cUF") == "52"
        assert dados.findtext(f"{{{NS}}}cMun") == "5208707"

        assert (await _documento(sessao_db)).cancelado_em is None
        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.sequencia, e.cstat) for e in eventos] == [("110112", 1, "135")]

    async def test_sem_data_usa_o_dia_de_brasilia(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110112")
        antes = datetime.now(timezone(timedelta(hours=-3))).date()

        retorno = await cliente.post(
            f"{BASE}/encerrar",
            json={"municipio_ibge": "5208707"},
            headers=tenant_pronto["cabecalho"],
        )

        depois = datetime.now(timezone(timedelta(hours=-3))).date()
        assert retorno.status_code == 200, retorno.text
        data = detalhe(evento_enviado(enviados[0]["corpo"])).findtext(f"{{{NS}}}dtEnc")
        assert data in {antes.isoformat(), depois.isoformat()}

    async def test_encerramento_no_exterior_usa_uf_99(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        """MOC 6.2.1 (K04): exterior é `cUF` 99 com município 9999999."""
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110112")

        retorno = await cliente.post(
            f"{BASE}/encerrar",
            json={"municipio_ibge": "9999999", "data_encerramento": "2026-12-03"},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 200, retorno.text
        dados = detalhe(evento_enviado(enviados[0]["corpo"]))
        assert dados.findtext(f"{{{NS}}}cUF") == "99"
        assert schema("evEncMDFe_v3.00.xsd").validate(dados)

    async def test_rejeicao_guarda_o_motivo(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = resposta(
            "609",
            tipo="110112",
            motivo="Rejeicao: MDF-e ja esta encerrado na base de dados da SEFAZ",
            protocolo=None,
        )

        retorno = await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["aceito"] is False
        assert retorno.json()["cstat"] == "609"
        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.cstat) for e in eventos] == [("110112", "609")]

    async def test_repetir_encerramento_aceito_nao_chama_o_autorizador(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110112")
        await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )
        segunda = await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["duplicado"] is True
        assert len(enviados) == 1

    async def test_aceite_marca_encerrado_e_rejeicao_nao(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = resposta("609", tipo="110112", motivo="Rejeicao", protocolo=None)
        await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )
        assert (await _documento(sessao_db)).encerrado_em is None

        estado["resposta"] = resposta(tipo="110112")
        aceito = await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )
        assert aceito.json()["aceito"] is True
        documento = await _documento(sessao_db)
        assert documento.encerrado_em is not None
        assert documento.encerrado_em.tzinfo is not None
        assert documento.cancelado_em is None

    @pytest.mark.parametrize(
        ("rota", "corpo"),
        [
            ("cancelar", {"justificativa": JUSTIFICATIVA}),
            ("condutores", CONDUTOR),
            ("dfe", INCLUSAO_DFE),
        ],
    )
    async def test_mdfe_encerrado_recusa_evento_sem_chamar_o_autorizador(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, rota, corpo
    ) -> None:
        """MOC 3.00b: cancelamento (§6.1.1 K06) e inclusões (§6.3.1 e §6.4.1 K04) de encerrado são 609."""
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110112")
        await cliente.post(
            f"{BASE}/encerrar", json=ENCERRAMENTO, headers=tenant_pronto["cabecalho"]
        )
        assert len(enviados) == 1

        retorno = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 409, retorno.text
        assert retorno.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "609" in retorno.json()["detail"]
        assert len(enviados) == 1
        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.cstat) for e in eventos] == [("110112", "135")]

    async def test_uf_do_municipio_fora_da_tabela_e_422(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        """Passa no formato do corpo (7 dígitos) e é recusado pelo XSD do evento, antes da rede."""
        _estado, enviados = capturar
        retorno = await cliente.post(
            f"{BASE}/encerrar",
            json={"municipio_ibge": "0012345"},
            headers=tenant_pronto["cabecalho"],
        )
        assert retorno.status_code == 422, retorno.text
        assert retorno.json()["codigo"] == "PEDIDO_INVALIDO"
        assert enviados == []

    @pytest.mark.parametrize(
        "corpo",
        [
            {},
            {"municipio_ibge": "52087"},
            {"municipio_ibge": "5208707", "data_encerramento": "03/12/2026"},
        ],
    )
    async def test_corpo_invalido_e_422(
        self, cliente, tenant_pronto, documento_mdfe, corpo: dict
    ) -> None:
        retorno = await cliente.post(
            f"{BASE}/encerrar", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert retorno.status_code == 422, retorno.text


class TestInclusaoDeCondutor:
    async def test_135_registra_e_a_sequencia_incrementa(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110114", sequencia=1)
        primeira = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )
        estado["resposta"] = resposta(tipo="110114", sequencia=2)
        segunda = await cliente.post(
            f"{BASE}/condutores",
            json={"nome": "MARIA DE SOUZA", "cpf": "98765432100"},
            headers=tenant_pronto["cabecalho"],
        )

        assert primeira.status_code == 200, primeira.text
        assert segunda.status_code == 200, segunda.text
        assert primeira.json()["tipo_evento"] == "110114"
        assert (primeira.json()["sequencia"], segunda.json()["sequencia"]) == (1, 2)

        evento = evento_enviado(enviados[0]["corpo"])
        assert schema("eventoMDFe_v3.00.xsd").validate(evento)
        dados = detalhe(evento)
        assert schema("evIncCondutorMDFe_v3.00.xsd").validate(dados)
        assert dados.findtext(f".//{{{NS}}}xNome") == "JOAO DA SILVA"
        assert dados.findtext(f".//{{{NS}}}CPF") == "12345678909"
        assert evento_enviado(enviados[1]["corpo"]).findtext(f".//{{{NS}}}nSeqEvento") == "2"

        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.sequencia, e.cstat) for e in eventos] == [
            ("110114", 1, "135"),
            ("110114", 2, "135"),
        ]
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_rejeicao_nao_consome_a_sequencia(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = resposta(
            "645", tipo="110114", motivo="Rejeicao: CPF do condutor invalido", protocolo=None
        )
        recusada = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )
        estado["resposta"] = resposta(tipo="110114", sequencia=1)
        aceita = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert recusada.json()["aceito"] is False
        assert recusada.json()["cstat"] == "645"
        assert (recusada.json()["sequencia"], aceita.json()["sequencia"]) == (1, 1)
        assert aceita.json()["aceito"] is True
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "135")]

    async def test_sequencia_esgotada_e_422(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        """`nSeqEvento` tem 3 dígitos no schema: depois de 999 não há sequência válida a enviar."""
        _estado, enviados = capturar
        documento = await _documento(sessao_db)
        sessao_db.add(
            NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento="110114",
                sequencia=999,
                cstat="135",
            )
        )
        await sessao_db.commit()

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 422, retorno.text
        assert "sequência" in retorno.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize(
        "corpo",
        [
            {"nome": "J", "cpf": "12345678909"},
            {"nome": "JOAO DA SILVA", "cpf": "123"},
            {"nome": "JOAO DA SILVA", "cpf": "1234567890A"},
            {"nome": "JOAO DA SILVA"},
        ],
    )
    async def test_corpo_invalido_e_422(
        self, cliente, tenant_pronto, documento_mdfe, corpo: dict
    ) -> None:
        retorno = await cliente.post(
            f"{BASE}/condutores", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert retorno.status_code == 422, retorno.text


class TestInclusaoDeDFe:
    @pytest.mark.parametrize(
        "defeito", ["dv", "modelo", "ano", "mes", "uf", "cnpj", "numero", "tp_emis"]
    )
    async def test_709_chave_invalida_nao_vai_ao_autorizador(
        self, defeito, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        """MOC MDF-e 3.00b, Visão Geral, K10 (p. 58)."""
        _, enviados = capturar
        corpo = copy.deepcopy(INCLUSAO_DFE)
        corpo["documentos"][1]["chave_nfe"] = chave_impossivel(defeito)
        retorno = await cliente.post(f"{BASE}/dfe", json=corpo, headers=tenant_pronto["cabecalho"])
        assert retorno.status_code == 422 and "rejeição 709" in retorno.text, retorno.text
        assert enviados == []

    async def test_135_registra_com_os_documentos(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110115")

        retorno = await cliente.post(
            f"{BASE}/dfe", json=INCLUSAO_DFE, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["tipo_evento"] == "110115"
        assert retorno.json()["aceito"] is True

        evento = evento_enviado(enviados[0]["corpo"])
        assert schema("eventoMDFe_v3.00.xsd").validate(evento)
        dados = detalhe(evento)
        assert schema("evInclusaoDFeMDFe_v3.00.xsd").validate(dados)
        assert dados.findtext(f"{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert dados.findtext(f"{{{NS}}}cMunCarrega") == "5208707"
        chaves = [item.findtext(f"{{{NS}}}chNFe") for item in dados.findall(f"{{{NS}}}infDoc")]
        assert chaves == [CHAVE_DOC, CHAVE_DOC_2]

        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.sequencia, e.cstat) for e in eventos] == [("110115", 1, "135")]

    async def test_rejeicao_guarda_o_motivo(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = resposta(
            "708",
            tipo="110115",
            motivo="Rejeicao: MDF-e deve possuir indicacao de carregamento posterior",
            protocolo=None,
        )

        retorno = await cliente.post(
            f"{BASE}/dfe", json=INCLUSAO_DFE, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["aceito"] is False
        assert retorno.json()["cstat"] == "708"
        eventos = await _eventos(sessao_db)
        assert [(e.tipo_evento, e.cstat) for e in eventos] == [("110115", "708")]

    @pytest.mark.parametrize(
        "mudanca",
        [
            {"documentos": []},
            {"municipio_carregamento_ibge": "52"},
            {"municipio_carregamento": "G"},
            {
                "documentos": [
                    {
                        "municipio_descarga_ibge": "5208707",
                        "municipio_descarga": "GOIANIA",
                        "chave_nfe": "123",
                    }
                ]
            },
        ],
    )
    async def test_corpo_invalido_e_422(
        self, cliente, tenant_pronto, documento_mdfe, mudanca: dict
    ) -> None:
        retorno = await cliente.post(
            f"{BASE}/dfe", json={**INCLUSAO_DFE, **mudanca}, headers=tenant_pronto["cabecalho"]
        )
        assert retorno.status_code == 422, retorno.text


ROTAS = [
    ("cancelar", {"justificativa": JUSTIFICATIVA}),
    ("encerrar", ENCERRAMENTO),
    ("condutores", CONDUTOR),
    ("dfe", INCLUSAO_DFE),
]


class TestRecusasComuns:
    """O que vale para as quatro rotas: posse, formato da chave e credencial."""

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    async def test_chave_de_outro_tenant_e_404(
        self, cliente, tenant_pronto, documento_mdfe, capturar, rota: str, corpo: dict
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)
        retorno = await cliente.post(f"{BASE}/{rota}", json=corpo, headers=outro["cabecalho"])

        assert retorno.status_code == 404, retorno.text
        assert retorno.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert enviados == []

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    async def test_chave_inexistente_e_404(
        self, cliente, tenant_pronto, endpoint_evento, rota: str, corpo: dict
    ) -> None:
        retorno = await cliente.post(
            f"/v1/transportes/mdfe/{'52' + '9' * 42}/{rota}",
            json=corpo,
            headers=tenant_pronto["cabecalho"],
        )
        assert retorno.status_code == 404, retorno.text

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    @pytest.mark.parametrize("chave", ["123", "A" * 44, CHAVE + "0"])
    async def test_chave_fora_do_formato_e_422(
        self, cliente, tenant_pronto, rota: str, corpo: dict, chave: str
    ) -> None:
        retorno = await cliente.post(
            f"/v1/transportes/mdfe/{chave}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert retorno.status_code == 422, retorno.text

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    async def test_sem_credencial_e_401(self, cliente, rota: str, corpo: dict) -> None:
        retorno = await cliente.post(f"{BASE}/{rota}", json=corpo)
        assert retorno.status_code == 401, retorno.text

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    async def test_chave_legada_sem_escopo_nao_registra_evento(
        self, cliente, sessao_db, rota: str, corpo: dict
    ) -> None:
        """Registrar evento não é leitura: exige escopo declarado, como a emissão."""
        criado = await cliente.post(
            "/v1/tenants", json={"slug": "mdfe-evento-legado", "nome": "Sem escopo"}
        )
        assert criado.status_code in (200, 201), criado.text

        retorno = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers={"X-API-Key": criado.json()["api_key"]}
        )
        assert retorno.status_code == 403, retorno.text
        assert retorno.json()["codigo"] == "ESCOPO_INSUFICIENTE"

    async def test_documento_de_outro_tipo_com_a_mesma_chave_e_404(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento
    ) -> None:
        """A busca filtra por `tipo_documento`: um CT-e gravado não recebe evento de MDF-e."""
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, tipo_documento="cte"))
        await sessao_db.commit()

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert retorno.status_code == 404, retorno.text

    async def test_justificativa_curta_e_422(self, cliente, tenant_pronto, documento_mdfe) -> None:
        retorno = await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": "curta"}, headers=tenant_pronto["cabecalho"]
        )
        assert retorno.status_code == 422, retorno.text


class TestGuardasDoServico:
    """As recusas que o serviço aplica antes de chamar o autorizador."""

    async def _cancelar(self, cliente, cabecalho):
        return await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cabecalho
        )

    async def test_documento_sem_protocolo_nao_recebe_evento(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, protocolo=None, codigo_status="SEM_CONF"))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert "protocolo" in retorno.json()["detail"]
        assert enviados == []

    async def test_protocolo_gravado_fora_do_leiaute_vira_422(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        """Dado que explode no construtor é erro de pedido, não 500 — e não chega à rede."""
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, protocolo="123"))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert "protocolo" in retorno.json()["detail"]
        assert enviados == []

    async def test_documento_sem_xml_assinado_nao_identifica_o_emitente(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, xml_assinado=None))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert "XML assinado" in retorno.json()["detail"]

    @pytest.mark.parametrize(
        "xml",
        ["", "   ", "<MDFe", "nao e xml", '<!DOCTYPE a [<!ENTITY x "y">]><MDFe/>'],
        ids=["vazio", "so-espaco", "truncado", "texto", "doctype"],
    )
    async def test_xml_gravado_ilegivel_e_erro_do_catalogo_e_nao_500(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, xml: str
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, xml_assinado=xml))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert retorno.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "emitente" in retorno.json()["detail"]

    async def test_pagamento_com_xml_ilegivel_e_erro_do_catalogo(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, xml_assinado="<MDFe"))
        await sessao_db.commit()

        retorno = await alterar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert retorno.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_mdfe_sem_cnpj_no_xml(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, xml_assinado=f'<MDFe xmlns="{NS}"/>'))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert "CNPJ" in retorno.json()["detail"]

    async def test_tenant_sem_certificado_nao_registra_evento(
        self, cliente, sessao_db, transporte_falso, endpoint_evento
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        tenant = await _tenant_do_cabecalho(sessao_db, sem_certificado)
        sessao_db.add(_documento_manual(tenant.id))
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, sem_certificado["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert retorno.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_certificado_de_outra_empresa_nao_assina_o_evento(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        """MOC 6.1: o evento é assinado com certificado do CNPJ **base** do emissor do MDF-e."""
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(
            _documento_manual(
                tenant.id,
                xml_assinado=(
                    f'<MDFe xmlns="{NS}"><infMDFe><emit><CNPJ>99888777000100</CNPJ></emit>'
                    "</infMDFe></MDFe>"
                ),
            )
        )
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 422, retorno.text
        assert "certificado" in retorno.json()["detail"]
        assert enviados == []

    async def test_filial_do_mesmo_cnpj_base_assina(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        """Mesma raiz de CNPJ, outro estabelecimento: o MOC fala em CNPJ base, não em CNPJ completo."""
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(
            _documento_manual(
                tenant.id,
                xml_assinado=(
                    f'<MDFe xmlns="{NS}"><infMDFe><emit><CNPJ>11222333000262</CNPJ></emit>'
                    "</infMDFe></MDFe>"
                ),
            )
        )
        await sessao_db.commit()

        retorno = await self._cancelar(cliente, tenant_pronto["cabecalho"])

        assert retorno.status_code == 200, retorno.text
        assert evento_enviado(enviados[0]["corpo"]).findtext(f".//{{{NS}}}CNPJ") == "11222333000262"


class TestEndpointEAmbiente:
    async def test_sem_endpoint_de_evento_e_501(
        self, cliente, tenant_pronto, transporte_falso, endpoint_emissao
    ) -> None:
        """Emitir tem endpoint, evento não: a recusa diz o que falta e não tenta a rede."""
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso)
        enviados: list[bytes] = []

        async def registra(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return resposta()

        transporte_falso["impl"] = registra

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 501, retorno.text
        assert retorno.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "sem endpoint de evento de MDF-e para GO" in retorno.json()["detail"]
        assert enviados == []

    async def test_documento_de_producao_nao_usa_endpoint_de_homologacao(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, ambiente="producao"))
        await sessao_db.commit()
        await habilitar_producao(sessao_db, tenant.id, "mdfe")

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 501, retorno.text
        assert "producao" in retorno.json()["detail"]
        assert enviados == []

    async def test_ambiente_do_evento_e_o_do_documento(
        self, cliente, tenant_pronto, sessao_db, capturar
    ) -> None:
        """Com endpoint de produção na tabela, o evento sai com `tpAmb` 1 e para a URL de produção."""
        estado, enviados = capturar
        estado["resposta"] = resposta(tp_amb="1")
        url = "https://mdfe.svrs.rs.gov.br/ws/mdferecepcaoevento/MDFeRecepcaoEvento.asmx"
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_endpoint(ServicoSefaz.MDFE_RECEPCAO_EVENTO, url, ambiente="1"))
        sessao_db.add(_documento_manual(tenant.id, ambiente="producao"))
        await sessao_db.commit()
        await habilitar_producao(sessao_db, tenant.id, "mdfe")

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 200, retorno.text
        assert [item["url"] for item in enviados] == [url]
        assert evento_enviado(enviados[0]["corpo"]).findtext(f".//{{{NS}}}tpAmb") == "1"


OUTRO_CONDUTOR = {"nome": "MARIA DE SOUZA", "cpf": "98765432100"}


@pytest.fixture
def roteiro(transporte_falso):
    """Respostas em fila, uma por envio; exceção na fila simula queda. Guarda o que foi enviado."""
    fila: list[bytes | Exception] = []
    enviados: list[bytes] = []

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        item = fila.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    transporte_falso["impl"] = impl
    return fila, enviados


def _queda() -> Exception:
    from app.nfe.transporte import ErroTransporte

    return ErroTransporte("timeout")


def _sequencias(enviados: list[bytes]) -> list[str | None]:
    return [evento_enviado(corpo).findtext(f".//{{{NS}}}nSeqEvento") for corpo in enviados]


def _duplicidade(tipo: str, sequencia: int = 1) -> bytes:
    return resposta(
        "631",
        tipo=tipo,
        sequencia=sequencia,
        motivo="Rejeicao: Duplicidade de evento",
        protocolo=None,
    )


class TestDesfechoDesconhecido:
    """Timeout não apaga o que foi tentado: a intenção fica gravada e decide o que um 631 significa."""

    async def test_timeout_de_a_e_pedido_b_nao_vira_aceite_de_b_por_631(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        """O defeito original: B saía na sequência de A, o autorizador respondia 631 e B era "aceito"."""
        fila, enviados = roteiro
        fila.extend([_queda(), resposta(tipo="110114", sequencia=2)])

        de_a = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )
        de_b = await cliente.post(
            f"{BASE}/condutores", json=OUTRO_CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert de_a.status_code == 504, de_a.text
        assert de_b.status_code == 200, de_b.text
        # B não disputa a sequência de desfecho desconhecido: sai na seguinte e é provado por 135.
        assert _sequencias(enviados) == ["1", "2"]
        assert de_b.json()["sequencia"] == 2
        assert de_b.json()["comprovado"] is True
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, None), (2, "135")]
        assert "JOAO DA SILVA" in (eventos[0].xml_evento or "")
        assert "MARIA DE SOUZA" in (eventos[1].xml_evento or "")

    async def test_repetir_o_mesmo_pedido_depois_de_timeout_aceita_631_sem_prova(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        fila, enviados = roteiro
        fila.extend([_queda(), _duplicidade("110114")])

        await cliente.post(f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"])
        pendente = (await _eventos(sessao_db))[0].xml_evento
        de_novo = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert de_novo.status_code == 200, de_novo.text
        assert _sequencias(enviados) == ["1", "1"]
        corpo = de_novo.json()
        assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (True, True, False)
        assert corpo["protocolo"] is None
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "631")]
        # O que está no autorizador é a primeira tentativa: é o XML dela que fica.
        assert eventos[0].xml_evento == pendente
        assert eventos[0].proc_evento is None

    async def test_repetir_o_mesmo_pedido_depois_de_timeout_e_receber_135(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        """O primeiro envio não chegou: o registro provado é o do segundo, com o XML do segundo."""
        fila, enviados = roteiro
        fila.extend([_queda(), resposta(tipo="110115")])

        await cliente.post(f"{BASE}/dfe", json=INCLUSAO_DFE, headers=tenant_pronto["cabecalho"])
        de_novo = await cliente.post(
            f"{BASE}/dfe", json=INCLUSAO_DFE, headers=tenant_pronto["cabecalho"]
        )

        assert de_novo.status_code == 200, de_novo.text
        assert _sequencias(enviados) == ["1", "1"]
        assert de_novo.json()["comprovado"] is True
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "135")]
        # O XML gravado é o do envio que o autorizador registrou (mesma assinatura).
        assinatura = "{http://www.w3.org/2000/09/xmldsig#}SignatureValue"
        gravada = etree.fromstring((eventos[0].xml_evento or "").encode("utf-8")).findtext(
            f".//{assinatura}"
        )
        assert gravada == evento_enviado(enviados[1]).findtext(f".//{assinatura}")
        assert eventos[0].proc_evento is not None

    @pytest.mark.parametrize(
        ("rota", "corpo", "tipo"),
        [("condutores", CONDUTOR, "110114"), ("dfe", INCLUSAO_DFE, "110115")],
    )
    async def test_631_sem_tentativa_pendente_nossa_e_409_e_a_proxima_segue(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db, rota, corpo, tipo
    ) -> None:
        fila, enviados = roteiro
        fila.extend([_duplicidade(tipo), resposta(tipo=tipo, sequencia=2)])

        recusada = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )

        assert recusada.status_code == 409, recusada.text
        assert recusada.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        assert "não consegue provar" in recusada.json()["detail"]
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat, e.proc_evento) for e in eventos] == [(1, "631", None)]
        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao == "mdfe.evento")
                )
            )
            .scalars()
            .all()
        )
        # A auditoria guarda o detalhe como texto.
        assert [(a.resultado, str(a.detalhe["aceito"])) for a in auditoria] == [("631", "False")]

        seguinte = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert seguinte.status_code == 200, seguinte.text
        assert seguinte.json()["sequencia"] == 2
        assert _sequencias(enviados) == ["1", "2"]

    async def test_631_em_sequencia_antes_recusada_tambem_e_409(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        """Linha recusada não é tentativa pendente: 631 ali é evento de outra origem."""
        fila, _enviados = roteiro
        fila.extend(
            [
                resposta("645", tipo="110114", motivo="Rejeicao: CPF invalido", protocolo=None),
                _duplicidade("110114"),
            ]
        )
        await cliente.post(f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"])
        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 409, retorno.text
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_cancelamento_com_justificativa_diferente_depois_de_timeout(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        """Evento único: 631 vale como "já existe", sem prova, e o XML guardado é o da tentativa pendente."""
        fila, enviados = roteiro
        fila.extend([_queda(), _duplicidade("110111")])

        await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        de_novo = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": "outro motivo, com tamanho suficiente"},
            headers=tenant_pronto["cabecalho"],
        )

        assert de_novo.status_code == 200, de_novo.text
        corpo = de_novo.json()
        assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (True, True, False)
        assert _sequencias(enviados) == ["1", "1"]
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "631")]
        assert JUSTIFICATIVA in (eventos[0].xml_evento or "")
        # O 631 não diz qual autorização foi cancelada: quem prova é o evento que a consulta lista.
        assert (await _documento(sessao_db)).cancelado_em is None

        # Repetir devolve o mesmo desfecho sem prova, sem nova chamada.
        replay = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert replay.json()["comprovado"] is False
        assert len(enviados) == 2

    async def test_cancelamento_pendente_que_recebe_135_guarda_o_que_foi_provado(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        fila, _enviados = roteiro
        fila.extend([_queda(), resposta()])
        await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        de_novo = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": "outro motivo, com tamanho suficiente"},
            headers=tenant_pronto["cabecalho"],
        )

        assert de_novo.json()["comprovado"] is True
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat) for e in eventos] == [(1, "135")]
        assert "outro motivo" in (eventos[0].xml_evento or "")

    @pytest.mark.parametrize("extra", [{"chave": "52" + "9" * 42}, {"tipo": "110114"}])
    async def test_631_que_nao_corresponde_ao_enviado_nao_e_aceite(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, extra
    ) -> None:
        transporte_falso["resposta"] = resposta("631", protocolo=None, **extra)

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert (await _documento(sessao_db)).cancelado_em is None

    @pytest.mark.parametrize("campo", ["tpAmb", "chMDFe", "tpEvento", "nSeqEvento"])
    async def test_aceite_sem_um_dos_quatro_campos_nao_e_prova(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, campo
    ) -> None:
        """`chMDFe`, `tpEvento` e `nSeqEvento` são opcionais no XSD, mas sem eles o retorno não diz de qual
        evento fala: o aceite fica pendente (como a queda de rede), nada é afirmado, e a repetição fecha."""
        transporte_falso["resposta"] = sem_campo(resposta("135", tipo="110114"), campo)

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 504, retorno.text
        assert retorno.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.protocolo_evento, pendente.proc_evento) == (
            None,
            None,
            None,
        )

        transporte_falso["resposta"] = resposta("135", tipo="110114")
        repetido = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )
        assert repetido.status_code == 200, repetido.text
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    @pytest.mark.parametrize(
        "extra",
        [{"tp_amb": "1"}, {"chave": "52" + "9" * 42}, {"tipo": "110111"}, {"sequencia": 2}],
        ids=["ambiente", "chave", "tipo", "sequencia"],
    )
    async def test_aceite_com_campo_trocado_nao_e_prova(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, extra
    ) -> None:
        transporte_falso["resposta"] = resposta("135", **{"tipo": "110114", **extra})

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 504, retorno.text
        [pendente] = await _eventos(sessao_db)
        assert pendente.cstat is None

    @pytest.mark.parametrize("campo", ["tpAmb", "chMDFe", "tpEvento", "nSeqEvento"])
    async def test_631_sem_um_dos_quatro_campos_nao_e_aceite(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, campo
    ) -> None:
        transporte_falso["resposta"] = sem_campo(resposta("631", protocolo=None), campo)

        retorno = await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert retorno.status_code == 504, retorno.text
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_rejeicao_sem_os_campos_continua_rejeicao(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        """O XSD deixa os campos opcionais: rejeição enxuta é rejeição, não falha de transporte."""
        transporte_falso["resposta"] = resposta("215", com_vinculo=False, protocolo=None)

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text
        assert retorno.json()["aceito"] is False
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "215")]

    async def test_outra_requisicao_resolveu_a_intencao_durante_a_espera(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, monkeypatch
    ) -> None:
        """Outra requisição conclui a linha enquanto esta espera: a trava volta DEPOIS da rede, com a linha relida,
        e o desfecho da outra vale (esta não grava por cima)."""
        from app.mdfe import evento_servico
        from sqlalchemy import update

        _estado, enviados = capturar
        original = evento_servico.travar
        chamadas = 0

        async def travar(db, tenant_id, chave):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                await sessao_db.execute(
                    update(NfeEvento).values(cstat="135", proc_evento="<procEventoMDFe/>")
                )
                await sessao_db.commit()
            await original(db, tenant_id, chave)

        monkeypatch.setattr(evento_servico, "travar", travar)

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 409, retorno.text
        assert retorno.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        # Sem trava durante a rede, esta requisição enviou; o que ela NÃO faz é gravar por cima do desfecho
        # que a outra já deixou na linha (135 com a prova dela, sem o protocolo desta).
        assert len(enviados) == 1
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)

    async def test_resolvida_por_outra_durante_a_espera_com_retorno_que_prova_nao_e_sobrescrita(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, monkeypatch
    ) -> None:
        """Outra requisição conclui a linha enquanto esta espera: a trava volta DEPOIS da rede, com a linha relida,
        e o desfecho da outra vale (esta não grava por cima)."""
        from app.mdfe import evento_servico
        from sqlalchemy import update

        estado, enviados = capturar
        estado["resposta"] = resposta(tipo="110114")
        original = evento_servico.travar
        chamadas = 0

        async def travar(db, tenant_id, chave):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                await sessao_db.execute(
                    update(NfeEvento).values(cstat="135", proc_evento="<procEventoMDFe/>")
                )
                await sessao_db.commit()
            await original(db, tenant_id, chave)

        monkeypatch.setattr(evento_servico, "travar", travar)

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 409, retorno.text
        assert retorno.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        # Sem trava durante a rede, esta requisição enviou; o que ela NÃO faz é gravar por cima do desfecho
        # que a outra já deixou na linha (135 com a prova dela, sem o protocolo desta).
        assert len(enviados) == 1
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)


class TestReservaDaTentativa:
    """Sem trava durante a rede, a reserva (`reservado_ate`) impede dois envios do mesmo evento em voo."""

    @staticmethod
    def _transporte_em_etapas(transporte_falso, respostas: list):
        """Cada chamada de rede avisa que está em voo e só devolve quando o teste a libera."""
        entradas = [asyncio.Event() for _ in respostas]
        liberacoes = [asyncio.Event() for _ in respostas]
        chamadas: list[int] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            n = len(chamadas)
            chamadas.append(n)
            entradas[n].set()
            await liberacoes[n].wait()
            if isinstance(respostas[n], BaseException):
                raise respostas[n]
            return respostas[n]

        transporte_falso["impl"] = impl
        return entradas, liberacoes, chamadas

    @staticmethod
    async def _cancelar(cliente, tenant_pronto):
        return await cliente.post(
            f"{BASE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

    async def test_duas_iguais_ao_mesmo_tempo_enviam_uma_vez_so(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        entradas, liberacoes, chamadas = self._transporte_em_etapas(transporte_falso, [resposta()])

        primeira = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[0].wait()
        segunda = await self._cancelar(cliente, tenant_pronto)

        assert segunda.status_code == 409, segunda.text
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert "já está sendo enviado" in segunda.json()["detail"]
        liberacoes[0].set()
        assert (await primeira).status_code == 200
        assert chamadas == [0]
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.reservado_ate) == ("135", None)

    async def test_processo_que_cai_libera_depois_do_prazo_e_o_631_vale(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.core import retorno_de_evento

        entradas, liberacoes, chamadas = self._transporte_em_etapas(
            transporte_falso, [resposta(), _ret("110111", cstat="631")]
        )
        primeira = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[0].wait()
        primeira.cancel()  # o processo "caiu": a reserva fica gravada e nada a solta
        with contextlib.suppress(asyncio.CancelledError):
            await primeira
        [linha] = await _eventos(sessao_db)
        assert linha.cstat is None and linha.reservado_ate is not None

        dentro_do_prazo = await self._cancelar(cliente, tenant_pronto)
        assert dentro_do_prazo.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert chamadas == [0]

        real = retorno_de_evento.agora
        monkeypatch.setattr(
            retorno_de_evento,
            "agora",
            lambda: real() + retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1),
        )
        liberacoes[1].set()
        depois = await self._cancelar(cliente, tenant_pronto)

        assert depois.status_code == 200, depois.text
        assert (depois.json()["cstat"], depois.json()["aceito"], depois.json()["comprovado"]) == (
            "631",
            True,
            False,
        )
        assert chamadas == [0, 1]
        assert (await _eventos(sessao_db))[0].reservado_ate is None

    @pytest.mark.parametrize("sem_prova", ["631", "999"])
    async def test_desfecho_sem_prova_da_segunda_nao_apaga_a_prova_da_primeira(
        self,
        cliente,
        tenant_pronto,
        documento_mdfe,
        transporte_falso,
        sessao_db,
        monkeypatch,
        sem_prova,
    ) -> None:
        """A primeira estoura a reserva (ainda em voo); a segunda reenvia e recebe 631 ou rejeição; a prova da
        primeira vale."""
        from app.core import retorno_de_evento

        entradas, liberacoes, _chamadas = self._transporte_em_etapas(
            transporte_falso, [resposta(), _ret("110111", cstat=sem_prova)]
        )
        primeira = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[0].wait()
        real = retorno_de_evento.agora
        monkeypatch.setattr(
            retorno_de_evento,
            "agora",
            lambda: real() + retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1),
        )
        segunda = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[1].wait()
        liberacoes[1].set()
        assert (await segunda).json()["cstat"] == sem_prova
        [linha] = await _eventos(sessao_db)
        # A recusa fala só da segunda: a primeira segue sem desfecho, e a linha, pendente.
        assert (linha.cstat, linha.proc_evento) == (
            None if sem_prova == "999" else sem_prova,
            None,
        )

        liberacoes[0].set()
        retorno = await primeira

        assert (retorno.status_code, retorno.json()["cstat"], retorno.json()["comprovado"]) == (
            200,
            "135",
            True,
        )
        [linha] = await _eventos(sessao_db)
        assert linha.cstat == "135" and linha.proc_evento and linha.protocolo_evento

    async def test_resposta_tardia_nao_sobrescreve_o_desfecho_gravado_por_outra(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.core import retorno_de_evento

        entradas, liberacoes, _chamadas = self._transporte_em_etapas(
            transporte_falso, [_ret("110111", cstat="631"), resposta()]
        )
        primeira = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[0].wait()
        real = retorno_de_evento.agora
        monkeypatch.setattr(
            retorno_de_evento,
            "agora",
            lambda: real() + retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1),
        )
        segunda = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[1].wait()
        liberacoes[1].set()
        assert (await segunda).json()["comprovado"] is True
        antes = (await _eventos(sessao_db))[0]
        protocolo = antes.protocolo_evento

        liberacoes[0].set()  # o 631 da primeira chega depois da prova da segunda
        tardia = await primeira

        assert tardia.status_code == 409, tardia.text
        assert tardia.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", protocolo)
        assert linha.proc_evento

    async def _a_vence_b_reserva_c_tenta(
        self, cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch, *, resposta_de_a
    ):
        """A passa do prazo em voo; B reserva a mesma linha e transmite; A termina mal; C tenta entrar."""
        from app.core import retorno_de_evento

        entradas, liberacoes, chamadas = self._transporte_em_etapas(
            transporte_falso, [resposta_de_a, resposta()]
        )
        a = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[0].wait()
        real = retorno_de_evento.agora
        monkeypatch.setattr(
            retorno_de_evento,
            "agora",
            lambda: real() + retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1),
        )
        b = asyncio.create_task(self._cancelar(cliente, tenant_pronto))
        await entradas[1].wait()
        [linha] = await _eventos(sessao_db)
        reserva_de_b = linha.reservado_ate

        liberacoes[0].set()  # A termina (mal) depois de B já estar em voo
        return a, b, liberacoes, chamadas, reserva_de_b

    async def _c_nao_entra_e_b_conclui(
        self, cliente, tenant_pronto, sessao_db, b, liberacoes, chamadas, reserva_de_b
    ) -> None:
        [linha] = await _eventos(sessao_db)
        assert linha.cstat is None and linha.motivo is None
        assert linha.reservado_ate == reserva_de_b  # a reserva de B segue intacta

        c = await self._cancelar(cliente, tenant_pronto)
        assert c.status_code == 409 and c.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert chamadas == [0, 1]  # nada saiu para a rede por causa de C

        liberacoes[1].set()
        concluida = await b
        assert (concluida.status_code, concluida.json()["cstat"]) == (200, "135")
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.reservado_ate) == ("135", None)

    async def test_falha_de_rede_tardia_de_a_nao_solta_a_reserva_de_b(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        a, b, lib, chamadas, reserva_de_b = await self._a_vence_b_reserva_c_tenta(
            cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch, resposta_de_a=_queda()
        )
        assert (await a).status_code == 504
        await self._c_nao_entra_e_b_conclui(
            cliente, tenant_pronto, sessao_db, b, lib, chamadas, reserva_de_b
        )

    async def test_recusa_tardia_de_a_nao_solta_a_reserva_nem_encerra_a_duvida_de_b(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        a, b, lib, chamadas, reserva_de_b = await self._a_vence_b_reserva_c_tenta(
            cliente,
            tenant_pronto,
            transporte_falso,
            sessao_db,
            monkeypatch,
            resposta_de_a=_ret("110111", cstat="108", protocolo=None),
        )
        resposta_de_a = await a
        assert (
            resposta_de_a.status_code == 504 and resposta_de_a.json()["desfecho_pendente"] is True
        )
        await self._c_nao_entra_e_b_conclui(
            cliente, tenant_pronto, sessao_db, b, lib, chamadas, reserva_de_b
        )

    async def test_retorno_sem_prova_tardio_de_a_nao_escreve_na_linha_de_b(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        a, b, lib, chamadas, reserva_de_b = await self._a_vence_b_reserva_c_tenta(
            cliente,
            tenant_pronto,
            transporte_falso,
            sessao_db,
            monkeypatch,
            resposta_de_a=_ret("110111", motivo="x" * 300),
        )
        tardia = await a
        assert tardia.status_code == 504, tardia.text  # responde o erro dela
        await self._c_nao_entra_e_b_conclui(
            cliente, tenant_pronto, sessao_db, b, lib, chamadas, reserva_de_b
        )

    async def test_falha_ao_gravar_o_desfecho_de_a_nao_solta_a_reserva_de_b(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.mdfe import evento_servico

        original = evento_servico.auditoria.registrar
        chamou = {"n": 0}

        async def quebra_so_a_primeira(*args, **kwargs):
            chamou["n"] += 1
            if chamou["n"] == 1:
                raise RuntimeError("auditoria fora do ar")
            return await original(*args, **kwargs)

        monkeypatch.setattr(evento_servico.auditoria, "registrar", quebra_so_a_primeira)
        a, b, lib, chamadas, reserva_de_b = await self._a_vence_b_reserva_c_tenta(
            cliente,
            tenant_pronto,
            transporte_falso,
            sessao_db,
            monkeypatch,
            resposta_de_a=resposta(),
        )
        with pytest.raises(RuntimeError, match="auditoria fora do ar"):
            await a
        await self._c_nao_entra_e_b_conclui(
            cliente, tenant_pronto, sessao_db, b, lib, chamadas, reserva_de_b
        )

    async def test_prova_de_a_depois_de_vencida_vale_e_b_nao_a_sobrescreve(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        a, b, lib, chamadas, _reserva = await self._a_vence_b_reserva_c_tenta(
            cliente,
            tenant_pronto,
            transporte_falso,
            sessao_db,
            monkeypatch,
            resposta_de_a=resposta(),
        )
        assert (await a).status_code == 200  # a prova de A vale mesmo com a reserva vencida
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.reservado_ate) == ("135", None)
        protocolo = linha.protocolo_evento

        lib[1].set()  # B, ainda em voo, acha a linha resolvida
        tardia = await b
        assert tardia.status_code == 409 and tardia.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", protocolo)
        assert chamadas == [0, 1]

    async def test_falha_da_rede_com_a_linha_ja_resolvida_por_outra_nao_a_mexe(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db
    ) -> None:
        from app.db.session import obter_sessionmaker

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            async with obter_sessionmaker()() as outra:
                linha = (await outra.execute(select(NfeEvento))).scalars().one()
                linha.cstat = "135"
                linha.protocolo_evento = "935260000000999"
                await outra.commit()
            raise _queda()

        transporte_falso["impl"] = impl
        retorno = await self._cancelar(cliente, tenant_pronto)

        assert retorno.status_code == 504, retorno.text
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", "935260000000999")

    async def test_falha_da_rede_solta_a_reserva_e_a_repeticao_reenvia_na_hora(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        fila, enviados = roteiro
        fila.append(_queda())
        assert (await self._cancelar(cliente, tenant_pronto)).status_code == 504
        [linha] = await _eventos(sessao_db)
        assert linha.cstat is None and linha.reservado_ate is None

        fila.append(_ret("110111", cstat="631"))
        repetido = await self._cancelar(cliente, tenant_pronto)

        assert repetido.status_code == 200, repetido.text
        assert len(enviados) == 2


class TestAuditoriaNaMesmaTransacao:
    async def test_falha_na_auditoria_nao_deixa_evento_aceito_sem_trilha(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db, monkeypatch
    ) -> None:
        from app.mdfe import evento_servico

        fila, enviados = roteiro
        fila.extend([resposta(tipo="110114"), _duplicidade("110114")])
        original = evento_servico.auditoria.registrar

        async def quebra(*_args, **_kwargs):
            raise RuntimeError("auditoria fora do ar")

        monkeypatch.setattr(evento_servico.auditoria, "registrar", quebra)
        with pytest.raises(RuntimeError, match="auditoria fora do ar"):
            await cliente.post(
                f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
            )

        # Nada de aceite sem auditoria: sobra só a intenção, com desfecho desconhecido.
        eventos = await _eventos(sessao_db)
        assert [(e.sequencia, e.cstat, e.proc_evento) for e in eventos] == [(1, None, None)]

        # A repetição não duplica a inclusão: reenvia na mesma sequência e o 631 fecha o desfecho.
        monkeypatch.setattr(evento_servico.auditoria, "registrar", original)
        de_novo = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )
        assert de_novo.status_code == 200, de_novo.text
        assert de_novo.json()["aceito"] is True
        assert _sequencias(enviados) == ["1", "1"]
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_falha_na_auditoria_do_cancelamento_nao_marca_cancelado(
        self, cliente, tenant_pronto, documento_mdfe, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        from app.mdfe import evento_servico

        transporte_falso["resposta"] = resposta()

        async def quebra(*_args, **_kwargs):
            raise RuntimeError("auditoria fora do ar")

        monkeypatch.setattr(evento_servico.auditoria, "registrar", quebra)
        with pytest.raises(RuntimeError):
            await cliente.post(
                f"{BASE}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=tenant_pronto["cabecalho"],
            )

        assert (await _documento(sessao_db)).cancelado_em is None


class TestSituacaoDoDocumento:
    """Evento só em MDF-e autorizado e vivo — conferido no que está gravado, sem chamar o autorizador."""

    @pytest.mark.parametrize(("rota", "corpo"), ROTAS)
    async def test_mdfe_cancelado_nao_recebe_evento(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar, rota, corpo
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, cancelado_em=datetime(2026, 12, 3, tzinfo=UTC)))
        await sessao_db.commit()

        retorno = await cliente.post(
            f"{BASE}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 422, retorno.text
        assert retorno.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "cancelado" in retorno.json()["detail"]
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_depois_de_cancelar_as_outras_rotas_recusam_e_o_cancelamento_repete(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        _estado, enviados = capturar
        cabecalho = tenant_pronto["cabecalho"]
        await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cabecalho
        )

        encerrar = await cliente.post(f"{BASE}/encerrar", json=ENCERRAMENTO, headers=cabecalho)
        repetido = await cliente.post(
            f"{BASE}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cabecalho
        )

        assert encerrar.status_code == 422, encerrar.text
        assert repetido.status_code == 200, repetido.text
        assert repetido.json()["duplicado"] is True
        assert len(enviados) == 1

    @pytest.mark.parametrize("status", ["204", "101", "132", "SEM_CONF", None])
    async def test_status_gravado_que_nao_e_de_autorizacao_recusa(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar, status
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, codigo_status=status))
        await sessao_db.commit()

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 422, retorno.text
        assert "não está autorizado" in retorno.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize("status", ["100", "150", "AUTORIZADA"])
    async def test_status_de_autorizacao_gravado_pela_emissao_ou_pela_reconciliacao_aceita(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar, status
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = resposta(tipo="110114")
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        sessao_db.add(_documento_manual(tenant.id, codigo_status=status))
        await sessao_db.commit()

        retorno = await cliente.post(
            f"{BASE}/condutores", json=CONDUTOR, headers=tenant_pronto["cabecalho"]
        )

        assert retorno.status_code == 200, retorno.text


# ---------------------------------------------------------------------------------------------------
# 110116 (pagamento da operação, emitente) e 110117 (confirmação do serviço, contratante): ONB-171
# ---------------------------------------------------------------------------------------------------

PROTOCOLO_EVENTO_MDFE = "935260000000123"
PAGAMENTO = {
    "quantidade_viagens": 3,
    "numero_viagem": 1,
    "pagamentos": [
        {
            "cnpj": "11222333000181",
            "componentes": [{"tipo": "04", "valor": "1000.00"}],
            "valor_contrato": "1000.00",
            "forma_pagamento": "0",
            "pix": "chave-pix-do-frete",
        }
    ],
}
PROP_TAC_AGREGADO = "<prop><CNPJ>11222333000181</CNPJ><RNTRC>12345678</RNTRC><xNome>TAC</xNome><tpProp>0</tpProp></prop>"


async def _como_tac_agregado(sessao_db, *, com_prop: str = PROP_TAC_AGREGADO) -> None:
    """O MDF-e emitido de teste não tem proprietário do veículo de tração: põe o TAC agregado (regra 723)."""
    documento = await _documento(sessao_db)
    xml = documento.xml_assinado or ""
    assert "</veicTracao>" in xml
    documento.xml_assinado = xml.replace("</veicTracao>", f"{com_prop}</veicTracao>", 1)
    await sessao_db.commit()


def _ret(tipo: str, cstat: str = "135", **extra) -> bytes:
    if cstat == "631":
        extra.setdefault("protocolo", None)
    return resposta(cstat, tipo=tipo, **extra)


async def pagar(cliente, cab, **extra):
    return await cliente.post(
        f"{BASE}/pagamento-operacao", json={**PAGAMENTO, **extra}, headers=cab
    )


class TestPagamentoOperacao:
    async def test_135_grava_a_prova_no_xsd_e_o_evento_passa_nos_dois_xsd(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        from app.mdfe import evento as construtor_mdfe
        from app.mdfe.evento_retorno import validar_proc

        estado, enviados = capturar
        estado["resposta"] = _ret("110116", protocolo=PROTOCOLO_EVENTO_MDFE)
        await _como_tac_agregado(sessao_db)

        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 200, resposta_http.text
        assert resposta_http.json() == {
            "chave": CHAVE,
            "tipo_evento": "110116",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado a MDF-e",
            "protocolo": PROTOCOLO_EVENTO_MDFE,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
        }
        evento = evento_enviado(enviados[0]["corpo"])
        construtor_mdfe._validar(etree.tostring(evento))
        assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert evento.findtext(f".//{{{NS}}}qtdViagens") == "00003"
        assert evento.findtext(f".//{{{NS}}}infPag/{{{NS}}}vContrato") == "1000.00"
        [gravado] = await _eventos(sessao_db)
        validar_proc((gravado.proc_evento or "").encode())
        assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == ("110116", 1, "135")

    async def test_evento_unico_o_segundo_pedido_devolve_o_gravado_sem_enviar(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = _ret("110116")
        await _como_tac_agregado(sessao_db)
        primeira = await pagar(cliente, tenant_pronto["cabecalho"])

        segunda = await pagar(cliente, tenant_pronto["cabecalho"])

        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1

        # Pedido DIFERENTE do registrado não é dado como o que o cliente pediu: recusa e remete ao 110118.
        diferente = await pagar(cliente, tenant_pronto["cabecalho"], numero_viagem=2)
        assert diferente.status_code == 409, diferente.text
        assert "110118" in diferente.json()["detail"]
        assert len(enviados) == 1

    async def test_rejeicao_nao_consome_a_sequencia_unica(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        await _como_tac_agregado(sessao_db)
        estado["resposta"] = _ret("110116", cstat="574", protocolo=None)
        recusado = await pagar(cliente, tenant_pronto["cabecalho"])
        assert (recusado.status_code, recusado.json()["aceito"]) == (200, False)

        estado["resposta"] = _ret("110116")
        aceito = await pagar(cliente, tenant_pronto["cabecalho"])

        assert (aceito.json()["sequencia"], aceito.json()["aceito"]) == (1, True)
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    async def test_queda_deixa_pendente_e_o_631_da_repeticao_vale_como_aceite(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        fila, _enviados = roteiro
        await _como_tac_agregado(sessao_db)
        fila.append(TimeoutError("sem resposta"))
        caiu = await pagar(cliente, tenant_pronto["cabecalho"])
        assert (caiu.status_code, caiu.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

        fila.append(_ret("110116", cstat="631"))
        repetido = await pagar(cliente, tenant_pronto["cabecalho"])

        assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, False)

    async def test_soap_fault_e_504_como_a_queda(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        await _como_tac_agregado(sessao_db)
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )
        assert (
            await pagar(cliente, tenant_pronto["cabecalho"])
        ).status_code == 504  # Fault como a queda

    @pytest.mark.parametrize(
        "troca",
        [{"sequencia": 2}, {"tp_amb": "1"}, {"chave": "52" + "9" * 42}, {"tipo": "110111"}],
        ids=["sequencia", "ambiente", "chave", "tipo"],
    )
    async def test_retorno_que_nao_bate_nao_e_prova(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, troca: dict
    ) -> None:
        estado, _enviados = capturar
        await _como_tac_agregado(sessao_db)
        argumentos = dict(troca)
        estado["resposta"] = _ret(argumentos.pop("tipo", "110116"), **argumentos)

        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 504, resposta_http.text
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.proc_evento) == (None, None)

    async def test_proc_fora_do_xsd_nao_e_prova(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, monkeypatch
    ) -> None:
        from app.mdfe import evento_servico

        estado, _enviados = capturar
        estado["resposta"] = _ret("110116")
        await _como_tac_agregado(sessao_db)

        def recusa(_xml: bytes) -> None:
            raise evento_servico.ErroRetornoEventoMDFe("fora do leiaute")

        monkeypatch.setattr(evento_servico, "validar_proc", recusa)

        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])

        assert (
            resposta_http.status_code == 504 and "procEventoMDFe" in resposta_http.json()["detail"]
        )
        [pendente] = await _eventos(sessao_db)
        assert pendente.cstat is None

    async def test_so_o_modal_rodoviario_722(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        await _como_tac_agregado(sessao_db)
        documento = await _documento(sessao_db)
        documento.xml_assinado = (
            (documento.xml_assinado or "")
            .replace("<rodo>", "<aereo>")
            .replace("</rodo>", "</aereo>")
        )
        await sessao_db.commit()

        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])

        assert (resposta_http.status_code, resposta_http.json()["codigo"]) == (
            409,
            "EVENTO_NAO_PERMITIDO_NO_ESTADO",
        )
        assert "722" in resposta_http.json()["detail"] and enviados == []

    async def test_so_proprietario_tac_agregado_723(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        # O MDF-e emitido de teste não tem proprietário: sem `prop` com tpProp 0, é 723.
        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])
        assert resposta_http.status_code == 409 and "723" in resposta_http.json()["detail"]
        await _como_tac_agregado(
            sessao_db, com_prop=PROP_TAC_AGREGADO.replace("<tpProp>0", "<tpProp>1")
        )
        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"])
        assert resposta_http.status_code == 409 and "723" in resposta_http.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize(
        ("troca", "rejeicao"),
        [
            ({"cnpj": "11222333000182"}, "727"),
            ({"valor_contrato": "900.00"}, "746"),
            ({"forma_pagamento": "1"}, "724"),
            ({"valor_adiantamento": "100.00"}, "739"),
            ({"pix": None, "cnpj_ipef": "11222333000182"}, "728"),
        ],
        ids=["727", "746", "724", "739", "728"],
    )
    async def test_regras_do_pagamento_do_moc(
        self,
        cliente,
        tenant_pronto,
        documento_mdfe,
        capturar,
        sessao_db,
        troca: dict,
        rejeicao: str,
    ) -> None:
        _estado, enviados = capturar
        await _como_tac_agregado(sessao_db)
        pagamento = {**PAGAMENTO["pagamentos"][0], **troca}
        pagamento = {k: v for k, v in pagamento.items() if v is not None}

        resposta_http = await pagar(cliente, tenant_pronto["cabecalho"], pagamentos=[pagamento])

        assert resposta_http.status_code == 422, resposta_http.text
        assert f"rejeição {rejeicao}" in resposta_http.json()["detail"]
        assert enviados == []

    async def test_corpo_invalido_e_422(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        _estado, enviados = capturar
        for troca in (
            {"pagamentos": []},
            {"quantidade_viagens": 0},
            {"numero_viagem": 100000},
            {"pagamentos": [{**PAGAMENTO["pagamentos"][0], "alto_desempenho": True}]},
        ):
            assert (await pagar(cliente, tenant_pronto["cabecalho"], **troca)).status_code == 422
        assert enviados == []

    async def test_outro_tenant_e_404_e_producao_e_escopo_fecham(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)
        assert (await pagar(cliente, outro["cabecalho"])).status_code == 404

        await _como_tac_agregado(sessao_db)
        documento = await _documento(sessao_db)
        documento.ambiente = "producao"
        await sessao_db.commit()
        bloqueado = await pagar(cliente, tenant_pronto["cabecalho"])
        assert bloqueado.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        documento.ambiente = "homologacao"
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        tenant.api_key_escopos = ["leitura"]
        await sessao_db.commit()
        sem_escopo = await pagar(cliente, tenant_pronto["cabecalho"])
        assert (sem_escopo.status_code, sem_escopo.json()["codigo"]) == (403, "ESCOPO_INSUFICIENTE")
        assert enviados == []

    async def test_bordas_do_construtor_do_pagamento(self) -> None:
        from app.mdfe.evento import ErroEventoMDFe, montar_pagamento_operacao
        from app.mdfe.rodoviario import ComponentePagamento, Pagamento

        valido = Pagamento(
            componentes=(ComponentePagamento("04", Decimal("1.00")),),
            valor_contrato=Decimal("1.00"),
            forma_pagamento="0",
            cnpj="11222333000181",
            pix="chave-pix",
        )
        base = {
            "chave": CHAVE,
            "cnpj": "11222333000181",
            "protocolo": PROTOCOLO_MDFE,
            "quantidade_viagens": 1,
            "numero_viagem": 1,
            "pagamentos": (valido,),
            "ambiente": "2",
        }
        for troca, trecho in (
            ({"quantidade_viagens": 0}, "qtdViagens"),
            ({"numero_viagem": 100000}, "nroViagem"),
            ({"pagamentos": ()}, "ao menos um infPag"),
            ({"pagamentos": (replace(valido, alto_desempenho=True),)}, "indAltoDesemp"),
        ):
            with pytest.raises(ErroEventoMDFe, match=trecho):
                montar_pagamento_operacao(**{**base, **troca})

    async def test_sequencia_maxima_636(self) -> None:
        from app.mdfe.evento import (
            ErroEventoMDFe,
            montar_confirmacao_servico,
            montar_pagamento_operacao,
        )
        from app.mdfe.rodoviario import ComponentePagamento, Pagamento

        pagamento = Pagamento(
            componentes=(ComponentePagamento("04", Decimal("1.00")),),
            valor_contrato=Decimal("1.00"),
            forma_pagamento="0",
            cnpj="11222333000181",
            pix="chave-pix",
        )
        with pytest.raises(ErroEventoMDFe, match="rejeição 636"):
            montar_pagamento_operacao(
                chave=CHAVE,
                cnpj="11222333000181",
                protocolo=PROTOCOLO_MDFE,
                quantidade_viagens=1,
                numero_viagem=1,
                pagamentos=(pagamento,),
                n_seq=2,
                ambiente="2",
            )
        with pytest.raises(ErroEventoMDFe, match="rejeição 636"):
            montar_confirmacao_servico(
                chave=CHAVE,
                cnpj="11222333000181",
                protocolo=PROTOCOLO_MDFE,
                n_seq=100,
                ambiente="2",
            )


async def alterar(cliente, cab, **extra):
    return await cliente.post(
        f"{BASE}/alteracao-pagamento",
        json={"pagamento": {**PAGAMENTO["pagamentos"][0], **extra}},
        headers=cab,
    )


class TestPagamentoJaRegistradoComOutroConteudo:
    async def test_segundo_110116_diferente_e_recusado_e_o_igual_devolve_o_gravado(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = _ret("110116")
        await _como_tac_agregado(sessao_db)
        primeira = await pagar(cliente, tenant_pronto["cabecalho"])
        assert primeira.status_code == 200, primeira.text

        igual = await pagar(cliente, tenant_pronto["cabecalho"])
        assert (igual.status_code, igual.json()["duplicado"]) == (200, True)

        outro = dict(PAGAMENTO["pagamentos"][0], pix="outra-chave-pix")
        diferente = await pagar(cliente, tenant_pronto["cabecalho"], pagamentos=[outro])

        assert diferente.status_code == 409, diferente.text
        assert diferente.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "110118" in diferente.json()["detail"]
        assert len(enviados) == 1


class TestAlteracaoDoPagamento:
    """110118 (MOC MDF-e 3.00b §6.7): autor é o emitente, sem exigir 110116 antes nem TAC agregado."""

    async def test_135_grava_a_prova_e_nao_exige_o_110116_nem_o_tac_agregado(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        from app.mdfe import evento as construtor_mdfe
        from app.mdfe.evento_retorno import validar_proc

        estado, enviados = capturar
        estado["resposta"] = _ret("110118", protocolo=PROTOCOLO_EVENTO_MDFE)

        resposta_http = await alterar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 200, resposta_http.text
        assert (resposta_http.json()["tipo_evento"], resposta_http.json()["sequencia"]) == (
            "110118",
            1,
        )
        evento = evento_enviado(enviados[0]["corpo"])
        construtor_mdfe._validar(etree.tostring(evento))
        assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert len(evento.findall(f".//{{{NS}}}infPag")) == 1
        [gravado] = await _eventos(sessao_db)
        validar_proc((gravado.proc_evento or "").encode())

    async def test_conteudo_novo_sai_na_sequencia_seguinte_e_o_mesmo_nao_retransmite(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = _ret("110118")
        primeira = await alterar(cliente, tenant_pronto["cabecalho"])
        repetida = await alterar(cliente, tenant_pronto["cabecalho"])
        assert repetida.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1

        estado["resposta"] = _ret("110118", sequencia=2)
        nova = await alterar(cliente, tenant_pronto["cabecalho"], pix="outra-chave-pix")

        assert (nova.status_code, nova.json()["sequencia"]) == (200, 2)
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [
            (1, "135"),
            (2, "135"),
        ]

    async def test_queda_pendente_631_so_vale_para_a_pendente_nossa_e_soap_fault(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        fila, _enviados = roteiro
        fila.append(TimeoutError("sem resposta"))
        assert (await alterar(cliente, tenant_pronto["cabecalho"])).status_code == 504
        fila.append(_ret("110118", cstat="631"))
        repetido = await alterar(cliente, tenant_pronto["cabecalho"])
        assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, False)

        fila.append(_ret("110118", cstat="631", sequencia=2))
        outro = await alterar(cliente, tenant_pronto["cabecalho"], pix="outra-chave-pix")
        assert (outro.status_code, outro.json()["codigo"]) == (409, "EVENTO_SEQUENCIA_EM_USO")

        fila.append(
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )
        assert (
            await alterar(cliente, tenant_pronto["cabecalho"], pix="terceira-chave")
        ).status_code == 504  # Fault como a queda

    @pytest.mark.parametrize(
        "troca",
        [{"sequencia": 2}, {"tp_amb": "1"}, {"chave": "52" + "9" * 42}, {"tipo": "110116"}],
        ids=["sequencia", "ambiente", "chave", "tipo"],
    )
    async def test_retorno_que_nao_bate_nao_e_prova(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db, troca: dict
    ) -> None:
        estado, _enviados = capturar
        argumentos = dict(troca)
        estado["resposta"] = _ret(argumentos.pop("tipo", "110118"), **argumentos)

        resposta_http = await alterar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 504, resposta_http.text
        [pendente] = await _eventos(sessao_db)
        assert pendente.cstat is None

    async def test_so_o_modal_rodoviario_749(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar
        documento = await _documento(sessao_db)
        documento.xml_assinado = (
            (documento.xml_assinado or "")
            .replace("<rodo>", "<aereo>")
            .replace("</rodo>", "</aereo>")
        )
        await sessao_db.commit()

        resposta_http = await alterar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 409 and "749" in resposta_http.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize(
        ("troca", "rejeicao"),
        [
            ({"cnpj": "11222333000182"}, "727"),
            ({"valor_contrato": "900.00"}, "746"),
            ({"forma_pagamento": "1"}, "724"),
            ({"valor_adiantamento": "100.00"}, "739"),
            ({"pix": None, "cnpj_ipef": "11222333000182"}, "728"),
        ],
        ids=["727", "746", "724", "739", "728"],
    )
    async def test_regras_do_pagamento_do_moc(
        self, cliente, tenant_pronto, documento_mdfe, capturar, troca: dict, rejeicao: str
    ) -> None:
        _estado, enviados = capturar
        pagamento = {**PAGAMENTO["pagamentos"][0], **troca}
        pagamento = {k: v for k, v in pagamento.items() if v is not None}

        resposta_http = await cliente.post(
            f"{BASE}/alteracao-pagamento",
            json={"pagamento": pagamento},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta_http.status_code == 422, resposta_http.text
        assert f"rejeição {rejeicao}" in resposta_http.json()["detail"]
        assert enviados == []

    async def test_um_so_infpag_por_evento_e_corpo_invalido_e_422(
        self, cliente, tenant_pronto, documento_mdfe, capturar
    ) -> None:
        _estado, enviados = capturar
        pagamento = PAGAMENTO["pagamentos"][0]
        for corpo in (
            {"pagamento": [pagamento]},
            {"pagamento": {**pagamento, "alto_desempenho": True}},
            {},
        ):
            resposta_http = await cliente.post(
                f"{BASE}/alteracao-pagamento", json=corpo, headers=tenant_pronto["cabecalho"]
            )
            assert resposta_http.status_code == 422
        assert enviados == []

    async def test_outro_tenant_producao_e_escopo(
        self, cliente, tenant_pronto, documento_mdfe, capturar, sessao_db
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)
        assert (await alterar(cliente, outro["cabecalho"])).status_code == 404
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        tenant.api_key_escopos = ["leitura"]
        await sessao_db.commit()
        sem_escopo = await alterar(cliente, tenant_pronto["cabecalho"])
        assert (sem_escopo.status_code, sem_escopo.json()["codigo"]) == (403, "ESCOPO_INSUFICIENTE")
        assert enviados == []

    async def test_sequencia_maxima_636_e_alto_desempenho(self) -> None:
        from app.mdfe.evento import ErroEventoMDFe, montar_alteracao_pagamento
        from app.mdfe.rodoviario import ComponentePagamento, Pagamento

        pagamento = Pagamento(
            componentes=(ComponentePagamento("04", Decimal("1.00")),),
            valor_contrato=Decimal("1.00"),
            forma_pagamento="0",
            cnpj="11222333000181",
            pix="chave-pix",
        )
        base = {
            "chave": CHAVE,
            "cnpj": "11222333000181",
            "protocolo": PROTOCOLO_MDFE,
            "pagamento": pagamento,
            "ambiente": "2",
        }
        with pytest.raises(ErroEventoMDFe, match="rejeição 636"):
            montar_alteracao_pagamento(**base, n_seq=100)
        with pytest.raises(ErroEventoMDFe, match="indAltoDesemp"):
            montar_alteracao_pagamento(
                **{**base, "pagamento": replace(pagamento, alto_desempenho=True)}
            )


async def _receber_mdfe(sessao_db, tenant: Tenant, *, xml: str | None = None, **campos):
    from app.db.models.documento_recebido import DocumentoRecebido

    base = {
        "tenant_id": tenant.id,
        "modelo": "mdfe",
        "direcao": "recebido",
        "cnpj": "11222333000181",
        "ambiente": "2",
        "chave": CHAVE,
        "nsu": "000000000000001",
        "tipo": "completo",
        "situacao": "autorizada",
        "protocolo": PROTOCOLO_MDFE,
        "xml_completo": xml
        or (
            f'<mdfeProc xmlns="{NS}" versao="3.00"><MDFe><infMDFe><infModal><rodo><infANTT>'
            "<infContratante><CNPJ>11222333000181</CNPJ></infContratante></infANTT></rodo></infModal>"
            "</infMDFe></MDFe></mdfeProc>"
        ),
    }
    linha = DocumentoRecebido(**{**base, **campos})
    sessao_db.add(linha)
    await sessao_db.commit()
    return linha


async def confirmar(cliente, cab, **extra):
    return await cliente.post(f"{BASE}/confirmacao-servico", json=extra, headers=cab)


@pytest.fixture
async def mdfe_recebido(sessao_db, tenant_pronto, endpoint_evento) -> Tenant:
    tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
    await _receber_mdfe(sessao_db, tenant)
    return tenant


async def _eventos_recebido(sessao_db):
    from app.db.models.documento_recebido import EventoRecebido

    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(EventoRecebido).order_by(
                    EventoRecebido.tipo_evento, EventoRecebido.sequencia
                )
            )
        )
        .scalars()
        .all()
    )


class TestConfirmacaoDoServico:
    async def test_retorno_sem_prova_e_504_do_catalogo_e_fica_guardado(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = _ret("110117", motivo="x" * 300)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 504, resposta_http.text
        assert "não respondeu" not in resposta_http.json()["detail"]
        [linha] = await _eventos_recebido(sessao_db)
        assert linha.cstat is None and linha.reservado_ate is None
        assert "x" * 300 in (linha.motivo or "")

    async def test_duas_iguais_ao_mesmo_tempo_enviam_uma_vez_so(
        self, cliente, tenant_pronto, mdfe_recebido, transporte_falso
    ) -> None:
        """Duas requisições iguais ao mesmo tempo: a segunda não envia (reserva), e a primeira conclui."""
        import asyncio

        entrou = asyncio.Event()
        liberar = asyncio.Event()
        chamadas: list[int] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append(1)
            if len(chamadas) > 1:  # um segundo envio é o defeito: não prende o teste
                return _ret("110117")
            entrou.set()
            await liberar.wait()
            return _ret("110117")

        transporte_falso["impl"] = impl
        primeira = asyncio.create_task(confirmar(cliente, tenant_pronto["cabecalho"]))
        await entrou.wait()
        segunda = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert segunda.status_code == 409, segunda.text
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        liberar.set()
        assert (await primeira).status_code == 200
        assert chamadas == [1]

    @pytest.mark.parametrize(
        "xml", ["<mdfeProc", "nao e xml", "   "], ids=["truncado", "texto", "espaco"]
    )
    async def test_xml_recebido_ilegivel_e_erro_do_catalogo(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar, xml: str
    ) -> None:
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(sessao_db, tenant, xml=xml)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 422, resposta_http.text
        assert resposta_http.json()["codigo"] == "PEDIDO_INVALIDO"
        assert await _eventos_recebido(sessao_db) == []

    async def test_135_grava_a_prova_e_o_autor_e_o_contratante_do_xml(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        from app.mdfe import evento as construtor_mdfe
        from app.mdfe.evento_retorno import validar_proc

        estado, enviados = capturar
        estado["resposta"] = _ret("110117", protocolo=PROTOCOLO_EVENTO_MDFE)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 200, resposta_http.text
        assert (resposta_http.json()["tipo_evento"], resposta_http.json()["aceito"]) == (
            "110117",
            True,
        )
        evento = evento_enviado(enviados[0]["corpo"])
        construtor_mdfe._validar(etree.tostring(evento))
        assert evento.findtext(f".//{{{NS}}}CNPJ") == "11222333000181"
        assert evento.findtext(f".//{{{NS}}}nProt") == PROTOCOLO_MDFE
        assert evento.findtext(f".//{{{NS}}}cOrgao") == CHAVE[:2]
        [gravado] = await _eventos_recebido(sessao_db)
        validar_proc((gravado.proc_evento or "").encode())
        assert (await _eventos(sessao_db)) == []
        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao == "mdfe.evento_contratante")
                )
            )
            .scalars()
            .all()
        )
        assert [(item.recurso_id, item.resultado) for item in auditoria] == [(CHAVE, "135")]

    async def test_repeticao_nao_retransmite_e_rejeicao_nao_consome_sequencia(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = _ret("110117", cstat="574", protocolo=None)
        recusado = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert recusado.json()["aceito"] is False
        estado["resposta"] = _ret("110117")
        primeira = await confirmar(cliente, tenant_pronto["cabecalho"])
        segunda = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert (primeira.json()["sequencia"], segunda.json()["duplicado"]) == (1, True)
        assert len(enviados) == 2

    async def test_queda_pendente_e_631_resolve_e_631_sem_pendente_e_409(
        self, cliente, tenant_pronto, mdfe_recebido, roteiro, sessao_db
    ) -> None:
        fila, _enviados = roteiro
        fila.append(TimeoutError("sem resposta"))
        caiu = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert caiu.status_code == 504
        assert [(e.sequencia, e.cstat) for e in await _eventos_recebido(sessao_db)] == [(1, None)]
        fila.append(_ret("110117", cstat="631"))
        repetido = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, False)

    async def test_631_de_outro_autor_sem_pendente_nossa_e_409(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = _ret("110117", cstat="631")

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert (resposta_http.status_code, resposta_http.json()["codigo"]) == (
            409,
            "EVENTO_SEQUENCIA_EM_USO",
        )

    async def test_soap_fault_e_retorno_que_nao_bate(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = _ret("110117", sequencia=2)
        assert (await confirmar(cliente, tenant_pronto["cabecalho"])).status_code == 504
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )
        assert (
            await confirmar(cliente, tenant_pronto["cabecalho"])
        ).status_code == 504  # Fault como a queda

    async def test_so_modal_rodoviario_747(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(
            sessao_db,
            tenant,
            xml=f'<mdfeProc xmlns="{NS}"><MDFe><infMDFe><infModal><aereo/></infModal></infMDFe></MDFe></mdfeProc>',
        )

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 409 and "747" in resposta_http.json()["detail"]
        assert enviados == []

    async def test_autor_tem_de_ser_um_dos_contratantes_748(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(
            sessao_db,
            tenant,
            xml=(
                f'<mdfeProc xmlns="{NS}"><MDFe><infMDFe><infModal><rodo><infANTT><infContratante>'
                "<CNPJ>11444777000161</CNPJ></infContratante></infANTT></rodo></infModal></infMDFe></MDFe></mdfeProc>"
            ),
        )

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert (resposta_http.status_code, resposta_http.json()["codigo"]) == (
            422,
            "CERTIFICADO_CNPJ_BASE_DIVERGENTE",
        )
        assert "748" in resposta_http.json()["detail"] and enviados == []

    @pytest.mark.parametrize(
        ("campos", "regra"),
        [({"situacao": "cancelada"}, "218"), ({"protocolo": None}, "222")],
        ids=["cancelado", "sem-protocolo"],
    )
    async def test_cancelado_ou_sem_protocolo(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar, campos: dict, regra: str
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(sessao_db, tenant, **campos)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 409 and regra in resposta_http.json()["detail"]
        assert enviados == []

    async def test_documento_nao_recebido_resumo_e_outro_tenant(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        nao_recebido = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert nao_recebido.json()["codigo"] == "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"

        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(
            sessao_db, tenant, tipo="resumo", xml_completo=None, xml_resumo="<resMDFe/>"
        )
        resumo = await confirmar(cliente, tenant_pronto["cabecalho"])
        assert resumo.json()["codigo"] == "RECEBIDO_SEM_XML_COMPLETO"

        outro = await tenant_com_escopo(cliente)
        assert (await confirmar(cliente, outro["cabecalho"])).status_code == 404
        assert enviados == []

    async def test_producao_escopo_endpoint_e_certificado(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db
    ) -> None:
        from app.db.models.documento_recebido import DocumentoRecebido
        from app.db.models.webservice_sefaz import WebserviceSefaz
        from sqlalchemy import delete, update

        _estado, enviados = capturar
        await sessao_db.execute(update(DocumentoRecebido).values(ambiente="1"))
        await sessao_db.commit()
        assert (await confirmar(cliente, tenant_pronto["cabecalho"])).json()[
            "codigo"
        ] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        await sessao_db.execute(update(DocumentoRecebido).values(ambiente="2"))
        await sessao_db.execute(delete(WebserviceSefaz))
        await sessao_db.commit()
        assert (await confirmar(cliente, tenant_pronto["cabecalho"])).status_code == 501
        mdfe_recebido.api_key_escopos = None
        await sessao_db.commit()
        assert (await confirmar(cliente, tenant_pronto["cabecalho"])).status_code == 403
        assert enviados == []

    async def test_tenant_sem_certificado(
        self, cliente, sessao_db, endpoint_evento, transporte_falso
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        sem = await tenant_com_escopo(cliente)
        dono = await _tenant_do_cabecalho(sessao_db, sem)
        await _receber_mdfe(sessao_db, dono)

        resposta_http = await confirmar(cliente, sem["cabecalho"])

        assert (resposta_http.status_code, resposta_http.json()["codigo"]) == (
            422,
            "CERTIFICADO_AUSENTE",
        )

    async def test_protocolo_malformado_no_documento_recebido_e_recusado(
        self, cliente, tenant_pronto, sessao_db, endpoint_evento, capturar
    ) -> None:
        _estado, enviados = capturar
        tenant = await _tenant_do_cabecalho(sessao_db, tenant_pronto)
        await _receber_mdfe(sessao_db, tenant, protocolo="123")

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert (resposta_http.status_code, resposta_http.json()["codigo"]) == (
            422,
            "PEDIDO_INVALIDO",
        )
        assert enviados == []

    async def test_sequencia_alem_do_maximo_636(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db, monkeypatch
    ) -> None:
        from app.db.models.documento_recebido import DocumentoRecebido
        from app.mdfe import evento_contratante
        from sqlalchemy import update

        estado, enviados = capturar
        monkeypatch.setitem(evento_contratante.SEQUENCIA_MAX_DO_TIPO, "110117", 1)
        estado["resposta"] = _ret("110117")
        assert (await confirmar(cliente, tenant_pronto["cabecalho"])).status_code == 200
        # Outro protocolo é outro pedido: a sequência 2 passa do máximo.
        await sessao_db.execute(update(DocumentoRecebido).values(protocolo="935260000000999"))
        await sessao_db.commit()

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.status_code == 422 and "636" in resposta_http.json()["detail"]
        assert len(enviados) == 1

    async def test_outra_requisicao_resolveu_a_intencao_durante_a_espera(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db, monkeypatch
    ) -> None:
        from app.db.models.documento_recebido import EventoRecebido
        from app.mdfe import evento_contratante
        from sqlalchemy import update

        _estado, enviados = capturar
        original = evento_contratante.travar
        chamadas = 0

        async def travar(db, tenant_id, nome):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                await sessao_db.execute(
                    update(EventoRecebido).values(cstat="135", proc_evento="<procEventoMDFe/>")
                )
                await sessao_db.commit()
            await original(db, tenant_id, nome)

        monkeypatch.setattr(evento_contratante, "travar", travar)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert len(enviados) == 1
        [linha] = await _eventos_recebido(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)

    async def test_resolvida_por_outra_durante_a_espera_com_retorno_que_prova_nao_e_sobrescrita(
        self, cliente, tenant_pronto, mdfe_recebido, capturar, sessao_db, monkeypatch
    ) -> None:
        from app.db.models.documento_recebido import EventoRecebido
        from app.mdfe import evento_contratante
        from sqlalchemy import update

        estado, enviados = capturar
        estado["resposta"] = _ret("110117")
        original = evento_contratante.travar
        chamadas = 0

        async def travar(db, tenant_id, nome):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                await sessao_db.execute(
                    update(EventoRecebido).values(cstat="135", proc_evento="<procEventoMDFe/>")
                )
                await sessao_db.commit()
            await original(db, tenant_id, nome)

        monkeypatch.setattr(evento_contratante, "travar", travar)

        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"])

        assert resposta_http.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert len(enviados) == 1
        [linha] = await _eventos_recebido(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)

    async def test_ambiente_do_corpo_filtra_ou_nao_acha(
        self, cliente, tenant_pronto, mdfe_recebido, capturar
    ) -> None:
        _estado, enviados = capturar
        resposta_http = await confirmar(cliente, tenant_pronto["cabecalho"], ambiente="producao")
        assert resposta_http.json()["codigo"] == "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"
        assert enviados == []


class TestRecusaDaRepeticao:
    """A recusa da repetição fala só dela: a tentativa sem resposta segue em dúvida, com o XML dela."""

    async def test_evento_de_serie_sem_resposta_108_631_e_novo_pedido_e_um_evento_so(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        fila, enviados = roteiro
        fila.extend(
            [
                _queda(),
                _ret("110118", cstat="108", protocolo=None, motivo="Servico paralisado"),
                _ret("110118", cstat="631"),
            ]
        )
        assert (await alterar(cliente, cab)).status_code == 504
        xml = (await _eventos(sessao_db))[0].xml_evento

        recusada = await alterar(cliente, cab)
        # A v1 nunca devolve a dúvida com status de sucesso: 504, em todo modelo.
        assert recusada.status_code == 504, recusada.text
        corpo = recusada.json()
        assert (corpo["cstat"], corpo["motivo"]) == ("108", "Servico paralisado")
        assert corpo["desfecho_pendente"] is True
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.xml_evento, linha.reservado_ate) == (None, xml, None)

        repetida = await alterar(cliente, cab)
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["aceito"] is True and "desfecho_pendente" not in repetida.json()
        assert (await alterar(cliente, cab)).json()["sequencia"] == 1
        assert _sequencias(enviados) == ["1", "1", "1"]
        assert [(e.sequencia, e.cstat, e.xml_evento) for e in await _eventos(sessao_db)] == [
            (1, "631", xml)
        ]

    @pytest.mark.parametrize(
        ("rota", "corpo", "tipo", "efeito"),
        [
            ("cancelar", {"justificativa": JUSTIFICATIVA}, "110111", "cancelado_em"),
            ("encerrar", ENCERRAMENTO, "110112", "encerrado_em"),
        ],
    )
    async def test_evento_unico_so_tem_efeito_quando_aceito(
        self,
        cliente,
        tenant_pronto,
        documento_mdfe,
        roteiro,
        sessao_db,
        rota,
        corpo,
        tipo,
        efeito,
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        fila, _enviados = roteiro
        fila.extend([_queda(), _ret(tipo, cstat="108", protocolo=None), _ret(tipo, cstat="631")])
        assert (await cliente.post(f"{BASE}/{rota}", json=corpo, headers=cab)).status_code == 504
        xml = (await _eventos(sessao_db))[0].xml_evento

        recusado = await cliente.post(f"{BASE}/{rota}", json=corpo, headers=cab)
        assert recusado.status_code == 504 and recusado.json()["desfecho_pendente"] is True, (
            recusado.text
        )
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.xml_evento) == (None, xml)
        assert getattr(await _documento(sessao_db), efeito) is None

        aceito = await cliente.post(f"{BASE}/{rota}", json=corpo, headers=cab)
        assert (aceito.json()["aceito"], aceito.json()["comprovado"]) == (True, False), aceito.text
        # O 631 encerra, mas não cancela: o cancelamento espera o evento que cita o protocolo desta autorização.
        gravado = getattr(await _documento(sessao_db), efeito)
        assert (gravado is None) == (rota == "cancelar")

    async def test_confirmacao_do_contratante_sem_resposta_108_631_e_novo_pedido(
        self, cliente, tenant_pronto, mdfe_recebido, roteiro, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        fila, enviados = roteiro
        fila.extend(
            [_queda(), _ret("110117", cstat="108", protocolo=None), _ret("110117", cstat="631")]
        )
        assert (await confirmar(cliente, cab)).status_code == 504
        xml = (await _eventos_recebido(sessao_db))[0].xml_evento

        recusada = await confirmar(cliente, cab)
        assert recusada.status_code == 504, recusada.text
        assert (recusada.json()["cstat"], recusada.json()["desfecho_pendente"]) == ("108", True)
        [linha] = await _eventos_recebido(sessao_db)
        assert (linha.cstat, linha.xml_evento, linha.reservado_ate) == (None, xml, None)

        repetida = await confirmar(cliente, cab)
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["aceito"] is True and "desfecho_pendente" not in repetida.json()
        assert (await confirmar(cliente, cab)).json()["sequencia"] == 1
        assert _sequencias(enviados) == ["1", "1", "1"]
        assert [
            (e.sequencia, e.cstat, e.xml_evento) for e in await _eventos_recebido(sessao_db)
        ] == [(1, "631", xml)]

    @pytest.mark.parametrize("servico", ["evento_servico", "evento_contratante"])
    async def test_circuito_aberto_devolve_a_linha_recusada_ao_que_era(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db, monkeypatch, servico
    ) -> None:
        """Nada saiu: a linha recusada não vira dúvida, e o 631 seguinte segue sendo evento de outra origem."""
        from app.core.circuit import CircuitoAberto
        from app.mdfe import evento_servico

        cab = tenant_pronto["cabecalho"]
        fila, _enviados = roteiro
        do_contratante = servico == "evento_contratante"
        if do_contratante:
            await _receber_mdfe(sessao_db, await _tenant_do_cabecalho(sessao_db, tenant_pronto))
        pedir, tipo, ler = (
            (confirmar, "110117", _eventos_recebido)
            if do_contratante
            else (alterar, "110118", _eventos)
        )
        fila.append(_ret(tipo, cstat="108", protocolo=None))
        assert "desfecho_pendente" not in (await pedir(cliente, cab)).json()
        [recusada] = await ler(sessao_db)
        antes = (recusada.cstat, recusada.motivo, recusada.xml_evento)

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        with monkeypatch.context() as remendo:
            remendo.setattr(evento_servico, "executar", abre)
            assert (await pedir(cliente, cab)).status_code == 504
        [linha] = await ler(sessao_db)
        assert (linha.cstat, linha.motivo, linha.xml_evento) == antes
        assert linha.reservado_ate is None

        fila.extend([_ret(tipo, cstat="631"), _ret(tipo, sequencia=2)])
        assert (await pedir(cliente, cab)).json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        seguinte = await pedir(cliente, cab)
        assert (seguinte.json()["sequencia"], seguinte.json()["comprovado"]) == (2, True)

    @pytest.mark.parametrize("da_primeira", ["108", "631"])
    @pytest.mark.parametrize("do_contratante", [False, True])
    async def test_resposta_de_quem_perdeu_a_reserva_nao_encerra_a_duvida_da_outra(
        self,
        cliente,
        tenant_pronto,
        documento_mdfe,
        transporte_falso,
        sessao_db,
        monkeypatch,
        do_contratante,
        da_primeira,
    ) -> None:
        """A primeira passa do prazo na rede; a segunda envia e fica sem resposta. A recusa da primeira não fala da
        segunda, e o 631 que ela recebe é o da segunda: um evento só, na sequência 1."""
        cab = tenant_pronto["cabecalho"]
        if do_contratante:
            await _receber_mdfe(sessao_db, await _tenant_do_cabecalho(sessao_db, tenant_pronto))
        pedir, tipo, ler = (
            (confirmar, "110117", _eventos_recebido)
            if do_contratante
            else (alterar, "110118", _eventos)
        )
        enviados, do_outro = outro_envio_no_meio(
            monkeypatch,
            transporte_falso,
            lambda: pedir(cliente, cab),
            [_ret(tipo, cstat=da_primeira, protocolo=None), _queda(), _ret(tipo, cstat="631")],
        )
        primeira = await pedir(cliente, cab)
        assert do_outro[0].status_code == 504
        assert primeira.status_code == (504 if da_primeira == "108" else 200), primeira.text
        assert (primeira.json()["cstat"], primeira.json().get("desfecho_pendente", False)) == (
            da_primeira,
            da_primeira == "108",
        )
        assert (await pedir(cliente, cab)).json()["aceito"] is True
        assert (await pedir(cliente, cab)).json()["sequencia"] == 1
        assert len(enviados) == (3 if da_primeira == "108" else 2)
        assert [(e.sequencia, e.cstat) for e in await ler(sessao_db)] == [(1, "631")]

    @pytest.mark.parametrize("do_contratante", [False, True])
    async def test_631_de_outra_origem_gravado_antes_com_xml_nao_vira_aceite(
        self, cliente, tenant_pronto, documento_mdfe, roteiro, sessao_db, do_contratante
    ) -> None:
        """A versão anterior deixava na linha o XML do pedido recusado com 409. A trilha diz que ele não foi aceito."""
        from app.db.models.documento_recebido import EventoRecebido
        from sqlalchemy import update

        cab = tenant_pronto["cabecalho"]
        fila, enviados = roteiro
        if do_contratante:
            await _receber_mdfe(sessao_db, await _tenant_do_cabecalho(sessao_db, tenant_pronto))
        pedir, tipo, modelo = (
            (confirmar, "110117", EventoRecebido)
            if do_contratante
            else (alterar, "110118", NfeEvento)
        )
        fila.extend([_ret(tipo, cstat="631"), _ret(tipo, sequencia=2)])
        assert (await pedir(cliente, cab)).json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        no = evento_enviado(enviados[0])
        etree.cleanup_namespaces(no)  # sem o prefixo do envelope, como ele foi gravado
        xml = etree.tostring(no, encoding="unicode")
        await sessao_db.execute(update(modelo).values(xml_evento=xml))
        await sessao_db.commit()
        seguinte = await pedir(cliente, cab)
        assert (seguinte.json()["sequencia"], seguinte.json()["comprovado"]) == (2, True)
        assert (await pedir(cliente, cab)).json()["sequencia"] == 2 and len(enviados) == 2
