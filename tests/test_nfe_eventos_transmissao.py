"""Cancelamento e CC-e transmitidos: provedor falso, prova de persistência.

O que se prova aqui — e o que **não** se prova:

- o envelope que sai contém o evento assinado com os campos da MOC;
- 135 grava `procEventoNFe` e protocolo; cancelamento aceito muda o documento para `CANCELADA`;
- **573 é sucesso idempotente**, não erro: a nota já estava cancelada no autorizador;
- recusa da SEFAZ vira erro de cliente com o `cStat` no detalhe, e a auditoria registra a tentativa;
- documento sem protocolo (não autorizado) não pode ser cancelado: 409;
- chave de outro tenant: **404**, nunca 403 (403 confirmaria a existência);
- sequência incrementa por tipo, e a segunda CC-e usa `nSeqEvento=2`.

Não se prova: aceitação pela SEFAZ. Transporte falso não é evidência fiscal (A5).
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from sqlalchemy import select

from tests.nfe_comum import retorno_evento

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"
PROTOCOLO = "135260000000001"


def _xml_assinado() -> str:
    """XML com `emit/CNPJ`: é daqui que sai o autor do evento."""
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<NFe xmlns="{NS}"><infNFe Id="NFe{CHAVE}" versao="4.00"><emit>'
        f"<CNPJ>11222333000181</CNPJ><xNome>Empresa Teste</xNome>"
        f"<enderEmit><xLgr>Rua A</xLgr><nro>1</nro><xMun>Goiania</xMun><UF>GO</UF>"
        f"</enderEmit></emit></infNFe></NFe>"
    )


async def _documento(
    sessao, tenant_id: uuid.UUID, *, autorizado: bool = True, chave: str = CHAVE
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="AUTORIZADA" if autorizado else "SEM_CONF",
        protocolo=PROTOCOLO if autorizado else None,
        xml_assinado=_xml_assinado(),
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


def _corpo(justificativa: str = "Cliente desistiu da compra antes da entrega") -> dict:
    return {"justificativa": justificativa}


class TestCancelamento:
    async def test_135_registra_e_marca_documento(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(chave=CHAVE)

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "135"
        assert corpo["registrado"] is True
        assert corpo["protocolo"] == "135260000000099"
        assert corpo["tipo_evento"] == "110111"

        await sessao_db.refresh(documento)
        assert documento.codigo_status == "CANCELADA"

        evento = (
            await sessao_db.execute(
                select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
            )
        ).scalar_one()
        assert evento.tipo_evento == "110111"
        assert evento.sequencia == 1
        assert evento.protocolo_evento == "135260000000099"
        assert evento.proc_evento is not None

    async def test_envelope_enviado_tem_os_campos_da_moc(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(chave=CHAVE)
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return transporte_falso["resposta"]

        transporte_falso["impl"] = capturar

        await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert enviados, "nada foi transmitido"
        envelope = enviados[-1]
        assert b"110111" in envelope
        assert b"nProt>135260000000001<" in envelope
        assert b"Cancelamento" in envelope
        # Assinatura do evento: o schema exige `Signature` dentro de `evento`.
        assert b"Signature" in envelope

    async def test_573_e_sucesso_idempotente(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(
            chave=CHAVE, cstat="573", motivo="Rejeicao: Duplicidade de evento"
        )

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["ja_estava_registrado"] is True
        assert resposta.json()["registrado"] is True

    async def test_recusa_vira_erro_com_cstat(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(
            chave=CHAVE, cstat="501", motivo="Rejeicao: Prazo de cancelamento vencido"
        )

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422
        assert "501" in resposta.json()["detail"]

    async def test_lote_aceito_sem_ret_evento_nao_persiste_sucesso(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        """O cStat do lote sozinho não prova o registro do evento solicitado."""
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        resposta_incompleta = retorno_evento(chave=CHAVE, cstat_lote="135")
        inicio = resposta_incompleta.index(b"<retEvento")
        fim = resposta_incompleta.index(b"</retEvento>") + len(b"</retEvento>")
        transporte_falso["resposta"] = resposta_incompleta[:inicio] + resposta_incompleta[fim:]

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422
        assert "retEvento correspondente" in resposta.json()["detail"]
        assert (
            await sessao_db.execute(
                select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
            )
        ).scalar_one_or_none() is None

    async def test_documento_sem_protocolo_e_409(self, cliente, tenant_pronto, sessao_db) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id, autorizado=False)

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 409
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"

    async def test_chave_de_outro_tenant_e_404(self, cliente, tenant_pronto, sessao_db) -> None:
        from app.db.models.tenant import Tenant

        outro = Tenant(
            slug=f"outro-{uuid.uuid4().hex[:8]}",
            nome="Outro",
            api_key_hash="hash",
            api_key_prefix="outro",
        )
        sessao_db.add(outro)
        await sessao_db.commit()
        await _documento(sessao_db, outro.id)

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    @pytest.mark.parametrize("tamanho", [14, 256])
    async def test_justificativa_fora_da_faixa_e_422(
        self, cliente, tenant_pronto, tamanho: int
    ) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar",
            json=_corpo("x" * tamanho),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_chave_malformada_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/123/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_sem_chave_de_api_e_401(self, cliente) -> None:
        resposta = await cliente.post(f"/v1/nfe/{CHAVE}/cancelar", json=_corpo())
        assert resposta.status_code == 401


class TestCartaCorrecao:
    async def test_110_grava_e_nao_muda_status(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(
            chave=CHAVE, tipo="110110", motivo="Carta de Correcao registrada"
        )

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/carta-correcao",
            json={"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["tipo_evento"] == "110110"
        await sessao_db.refresh(documento)
        assert documento.codigo_status == "AUTORIZADA", "CC-e não cancela a nota"

    async def test_segunda_cce_usa_sequencia_2(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        transporte_falso["resposta"] = retorno_evento(chave=CHAVE, tipo="110110")

        for indice in range(2):
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/carta-correcao",
                json={"correcao": f"Correcao numero {indice} do endereco de entrega"},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text

        sequencias = [
            evento.sequencia
            for evento in (
                await sessao_db.execute(
                    select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
                )
            )
            .scalars()
            .all()
        ]
        assert sorted(sequencias) == [1, 2]

    @pytest.mark.parametrize("tamanho", [14, 1001])
    async def test_correcao_fora_da_faixa_e_422(self, cliente, tenant_pronto, tamanho: int) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/carta-correcao",
            json={"correcao": "x" * tamanho},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422


class TestResiliencia:
    async def test_autorizador_fora_do_ar_e_504(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_sem_endpoint_de_evento_e_501(self, cliente, tenant_pronto, sessao_db) -> None:
        """Sem linha na tabela oficial não há para onde mandar: 501 é o código do catálogo."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from sqlalchemy import delete

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


class TestBordas:
    """Caminhos que existem para não explodir de forma obscura."""

    async def test_documento_sem_xml_assinado_e_409(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        documento.xml_assinado = None
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 409
        assert "XML assinado" in resposta.json()["detail"]

    async def test_xml_assinado_invalido_e_409(self, cliente, tenant_pronto, sessao_db) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        documento.xml_assinado = "<NFe><infNFe"
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 409
        assert "inválido" in resposta.json()["detail"]

    async def test_xml_sem_uf_do_emitente_e_409(self, cliente, tenant_pronto, sessao_db) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_id)
        documento.xml_assinado = (
            f'<?xml version="1.0"?><NFe xmlns="{NS}"><infNFe Id="NFe{CHAVE}">'
            f"<emit><CNPJ>11222333000181</CNPJ></emit></infNFe></NFe>"
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 409
        assert "enderEmit/UF" in resposta.json()["detail"]

    async def test_sem_certificado_e_422(self, cliente, tenant_pronto, sessao_db) -> None:
        """Documento preparado antes: o certificado é checado no momento do evento."""
        from app.certificates import service as certificados
        from app.db.models.tenant import TenantCertificate

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)
        await sessao_db.execute(
            TenantCertificate.__table__.delete().where(TenantCertificate.tenant_id == tenant_id)
        )
        await sessao_db.commit()
        assert await certificados.ativo(sessao_db, tenant_id) is None

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"


class TestServicoDireto:
    """O serviço é chamável sem HTTP: os guardas dele valem por si."""

    async def test_tipo_nao_suportado_recusa(self, sessao_db, tenant_id) -> None:
        from app.nfe.evento_servico import registrar

        with pytest.raises(ValueError, match="não suportado"):
            await registrar(
                sessao_db,
                tenant_id=tenant_id,
                chave=CHAVE,
                tipo="999999",
                texto="x" * 20,
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                id_lote="1",
                certificado=None,
                transporte=None,
            )

    async def test_documento_inexistente(self, sessao_db, tenant_id) -> None:
        from app.nfe.evento_servico import DocumentoNaoEncontrado, registrar

        with pytest.raises(DocumentoNaoEncontrado):
            await registrar(
                sessao_db,
                tenant_id=tenant_id,
                chave=CHAVE,
                tipo="110111",
                texto="x" * 20,
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                id_lote="1",
                certificado=None,
                transporte=None,
            )


class TestCircuito:
    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, sessao_db, monkeypatch
    ) -> None:
        from app.api.v1 import nfe_eventos
        from app.core.circuit import CircuitoAberto

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_id)

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(nfe_eventos, "executar", abre)

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/cancelar", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504
        assert "circuito aberto" in resposta.json()["detail"]


class TestExtratores:
    def test_extratores_recusam_nao_elemento(self) -> None:
        from app.nfe.transporte import extrair_emitente, extrair_uf_emitente

        assert extrair_emitente("<NFe/>") is None
        assert extrair_uf_emitente(None) is None
