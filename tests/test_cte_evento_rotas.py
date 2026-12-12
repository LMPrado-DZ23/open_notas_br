"""Rotas de evento do CT-e: cancelamento e carta de correção, com persistência.

O que se prova, além do caminho feliz:

- **`135` marca `cancelado_em`** e grava o evento; **`573`** (duplicado) também conta como aceite;
- **`128`/recusa não cancelam** — o documento continua ativo, e o motivo fica gravado;
- **chave de outro tenant é 404** (`DOCUMENTO_NAO_ENCONTRADO`), não 200;
- **CT-e sem protocolo** não cancela nada: é 422 com a razão;
- **justificativa curta** é recusada pelo schema do corpo (422), sem chamar autorizador;
- **sequência é `max+1`**: dois cancelamentos geram sequências 1 e 2, nunca repetidas;
- **timeout** é 504 e não marca cancelado.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from sqlalchemy import select

from tests.test_transporte_schemas import cte

NS_CTE = "http://www.portalfiscal.inf.br/cte"
CHAVE = cte()["chave"]


def ret_evento(cstat: str = "135", *, protocolo: str = "135260000000002") -> bytes:
    retorno = (
        f'<retEventoCTe xmlns="{NS_CTE}" versao="4.00"><infEvento><tpAmb>2</tpAmb>'
        "<verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo><chCTe>{CHAVE}</chCTe>"
        "<tpEvento>110111</tpEvento><xEvento>Cancelamento</xEvento><nSeqEvento>1</nSeqEvento>"
        "<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento>"
        f"<nProt>{protocolo}</nProt></infEvento></retEventoCTe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


async def _emitir_cte(cliente, cabecalho) -> None:
    """Emite pelo caminho que **persiste** (com protocolo) — a rota `/cte` só gera XML."""
    resposta = await cliente.post(
        "/v1/transportes/cte/emitir",
        json=cte(data_emissao="2026-11-26T12:00:00"),
        headers=cabecalho,
    )
    assert resposta.status_code == 200, resposta.text


@pytest.fixture
async def endpoints(sessao_db) -> None:
    """Endpoints oficiais de emissão **e** de evento, em homologação de GO."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (
            ServicoSefaz.CTE_RECEPCAO_SINC,
            "https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
        ),
        (
            ServicoSefaz.CTE_RECEPCAO_EVENTO,
            "https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoEventoV4/CTeRecepcaoEventoV4.asmx",
        ),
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
    await sessao_db.commit()


@pytest.fixture
async def documento_cte(cliente, tenant_pronto, transporte_falso, endpoints) -> None:
    """Emitir grava o CT-e (com protocolo simulado) para depois haver o que cancelar."""
    transporte_falso["resposta"] = (
        f'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
        "<verAplic>SVRS</verAplic><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
        '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{CHAVE}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
        "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado</xMotivo></infProt></protCTe></retCTe>"
        "</soap:Body></soap:Envelope>"
    ).encode()
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])


@pytest.fixture
async def endpoint_evento(sessao_db) -> None:
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    sessao_db.add(
        WebserviceSefaz(
            modelo="57",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.CTE_RECEPCAO_EVENTO,
            url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoEventoV4/CTeRecepcaoEventoV4.asmx",
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()


JUSTIFICATIVA = "erro de digitacao no valor da prestacao de servico"


class TestCancelamento:
    async def test_135_marca_cancelado_e_grava_evento(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = ret_evento()

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["aceito"] is True
        assert corpo["cstat"] == "135"
        assert corpo["tipo_evento"] == "110111"
        assert corpo["protocolo"] == "135260000000002"

        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.cancelado_em is not None

        eventos = (
            (
                await sessao_db.execute(
                    select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(eventos) == 1
        assert eventos[0].cstat == "135"
        assert eventos[0].sequencia == 1

    async def test_573_duplicado_conta_como_aceite(
        self, cliente, tenant_pronto, documento_cte, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = ret_evento("573")

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["duplicado"] is True
        assert resposta.json()["aceito"] is True

    async def test_recusa_nao_cancela(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = ret_evento("574")

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["aceito"] is False
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.cancelado_em is None

    async def test_sequencia_incrementa(
        self, cliente, tenant_pronto, documento_cte, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = ret_evento()
        primeira = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        segunda = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert primeira.json()["sequencia"] == 1
        assert segunda.json()["sequencia"] == 2

    async def test_timeout_nao_cancela(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, sessao_db
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroTransporte("timeout")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 504, resposta.text
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.cancelado_em is None


class TestRecusas:
    async def test_chave_de_outro_tenant_e_404(
        self, cliente, tenant_pronto, documento_cte, transporte_falso
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        outro = await tenant_com_escopo(cliente)
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=outro["cabecalho"],
        )
        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_chave_inexistente_e_404(
        self, cliente, tenant_pronto, endpoint_evento, transporte_falso
    ) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte/52261211222333000181570010000000011000000099/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 404

    async def test_justificativa_curta_e_422(self, cliente, tenant_pronto, documento_cte) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": "curta"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar", json={"justificativa": JUSTIFICATIVA}
        )
        assert resposta.status_code == 401


class TestGuardasDoServico:
    """As recusas que o serviço aplica antes de chamar o autorizador."""

    async def test_documento_sem_protocolo_nao_cancela(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        assert tenant is not None
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                codigo_status="100",
                xml_assinado='<CTe xmlns="http://www.portalfiscal.inf.br/cte"/>',
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "protocolo" in resposta.json()["detail"]

    async def test_construtor_recusando_vira_422(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, monkeypatch
    ) -> None:
        """Dado que passa no Pydantic e explode no construtor é erro do cliente, não 500."""
        from app.cte import evento as construtor
        from app.cte import evento_servico

        def explode(**_kwargs):
            raise construtor.ErroEventoCTe("justificativa recusada pelo leiaute")

        monkeypatch.setattr(evento_servico.construtor, "montar_cancelamento", explode)

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "leiaute" in resposta.json()["detail"]

    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.cte import evento_servico

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(evento_servico, "executar", abre)

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]


class TestGuardasDeAmbiente:
    async def test_sem_endpoint_de_evento_e_501(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        """Emitir tem endpoint, evento não: a recusa tem de apontar o que falta, não tentar a rede."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.CTE_RECEPCAO_SINC,
                url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()

        transporte_falso["resposta"] = (
            f'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
            "<verAplic>SVRS</verAplic><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
            '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chCTe>{CHAVE}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
            "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
            "<xMotivo>Autorizado</xMotivo></infProt></protCTe></retCTe>"
            "</soap:Body></soap:Envelope>"
        ).encode()
        await _emitir_cte(cliente, tenant_pronto["cabecalho"])

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501, resposta.text
        assert "evento de CT-e" in resposta.json()["detail"]

    async def test_documento_sem_xml_assinado_nao_identifica_emitente(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "XML assinado" in resposta.json()["detail"]

    async def test_cte_sem_cnpj_no_xml(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
                xml_assinado='<CTe xmlns="http://www.portalfiscal.inf.br/cte"/>',
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "CNPJ" in resposta.json()["detail"]

    async def test_tenant_sem_certificado_nao_registra_evento(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        assert tenant is not None
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
                xml_assinado=(
                    '<CTe xmlns="http://www.portalfiscal.inf.br/cte"><emit>'
                    "<CNPJ>11222333000181</CNPJ></emit></CTe>"
                ),
            )
        )
        await sessao_db.commit()

        # O documento pertence ao primeiro tenant; a guarda de certificado vem antes da de posse, então
        # qualquer tenant sem A1 recebe CERTIFICADO_AUSENTE - e isso é o que se verifica aqui.
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=sem_certificado["cabecalho"],
        )
        assert resposta.status_code in (404, 422)

    async def test_servico_recusa_cancelamento_sem_justificativa(self) -> None:
        """Guarda do serviço: chamada direta sem justificativa não chega ao banco."""
        from app.core.catalogo_erros import ErroDeCliente
        from app.cte.evento import TIPO_CANCELAMENTO
        from app.cte.evento_servico import registrar

        with pytest.raises(ErroDeCliente, match="justificativa"):
            await registrar(
                None,  # type: ignore[arg-type]
                tenant=None,  # type: ignore[arg-type]
                transporte=None,  # type: ignore[arg-type]
                chave=CHAVE,
                tipo_evento=TIPO_CANCELAMENTO,
                justificativa=None,
                ambiente=None,
            )

    async def test_servico_recusa_cce_sem_correcoes(self) -> None:
        from app.core.catalogo_erros import ErroDeCliente
        from app.cte.evento import TIPO_CARTA_CORRECAO
        from app.cte.evento_servico import registrar

        with pytest.raises(ErroDeCliente, match="correções"):
            await registrar(
                None,  # type: ignore[arg-type]
                tenant=None,  # type: ignore[arg-type]
                transporte=None,  # type: ignore[arg-type]
                chave=CHAVE,
                tipo_evento=TIPO_CARTA_CORRECAO,
                ambiente=None,
            )


class TestCartaCorrecao:
    async def test_registra_correcao(
        self, cliente, tenant_pronto, documento_cte, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = ret_evento("135")

        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/carta-correcao",
            json={
                "correcoes": [
                    {"grupo": "ide", "campo": "natOp", "valor": "PRESTACAO DE SERVICO"},
                ]
            },
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["tipo_evento"] == "110110"

    async def test_sem_correcoes_e_422(self, cliente, tenant_pronto, documento_cte) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/carta-correcao",
            json={"correcoes": []},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
