"""Rota dos eventos RTC: registro com transporte falso, recusas, histórico e isolamento.

O que se prova, e por que importa:

- **grava só o que o autorizador aceitou** (`135`); `573` (duplicado) é sucesso com marca própria — tratar como
  falha seria mentira sobre o estado do evento;
- **recusa do autorizador** vira 422 com o `cStat` dele, não 500 e não "sucesso vazio";
- **sem endpoint cadastrado** a rota recusa com `TRANSMISSAO_NAO_DISPONIVEL` em vez de inventar host (A4);
- **erro de dado do evento** (faltou `nItem`, por exemplo) vira `PEDIDO_INVALIDO`, com a mensagem do leiaute;
- **isolamento entre tenants**: o histórico de um não mostra o do outro.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import NfeEventoRTC
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select

from tests.eventos_rtc_comum import CHAVE, NS, endpoints_svrs, retorno_evento
from tests.nfe_comum import ecoar

__all__ = ["CHAVE", "NS", "retorno_evento"]


@pytest.fixture(autouse=True)
async def _svrs_cadastrada(sessao_db):
    """NT 2026.011, 2.1: o destino dos eventos é a SVRS, não a UF da chave."""
    await endpoints_svrs(sessao_db, ("2",))


@pytest.fixture
def transporte_rtc(app_teste):
    """Dublê ligado à dependência **desta** rota (`obter_transporte`), não à da emissão."""
    from app.api.v1 import nfe_eventos_rtc

    estado: dict[str, object] = {"resposta": None, "enviados": []}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"].append(corpo)  # type: ignore[union-attr]
            # Sem resposta fixada pelo teste, o autorizador fala do evento que recebeu.
            return estado["resposta"] or ecoar(retorno_evento(), corpo)  # type: ignore[return-value]

    app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: Duble()
    yield estado
    app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)


async def _tenant(sessao_db, dados: dict) -> Tenant:
    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant


class TestRegistro:
    async def test_evento_registrado_e_persistido(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110", "ind_quitacao": "1"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "135"
        assert corpo["protocolo"] == "152260000000009"
        assert corpo["sequencia"] == 1
        assert corpo["ja_estava_registrado"] is False
        assert "efetivo pagamento" in corpo["descricao"]

        tenant = await _tenant(sessao_db, tenant_pronto)
        registros = list(
            (
                await sessao_db.execute(
                    select(NfeEventoRTC).where(NfeEventoRTC.tenant_id == tenant.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(registros) == 1
        assert registros[0].tipo_evento == "112110"
        # O XML assinado é a evidência do que foi enviado: precisa estar gravado.
        assert "Signature" in registros[0].xml_evento

    async def test_573_marca_ja_registrado(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        transporte_rtc["resposta"] = retorno_evento(cstat="573")

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["ja_estava_registrado"] is True

    async def test_recusa_do_autorizador_devolve_o_cstat(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        transporte_rtc["resposta"] = retorno_evento(cstat="574")

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "574" in resposta.json()["detail"]

    async def test_segundo_evento_do_mesmo_tipo_incrementa_sequencia(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        for esperado in (1, 2):
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/eventos-rtc",
                json={"tipo": "112150", "data_previsao_entrega": "2026-12-20"},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text
            assert resposta.json()["sequencia"] == esperado

        enviados = transporte_rtc["enviados"]
        assert [
            etree.fromstring(xml).find(f".//{{{NS}}}nSeqEvento").text  # type: ignore[union-attr]
            for xml in enviados
        ] == ["1", "2"]
        ids = [
            etree.fromstring(xml).find(f".//{{{NS}}}infEvento").get("Id")  # type: ignore[union-attr]
            for xml in enviados
        ]
        assert ids[0] != ids[1]


class TestValidacao:
    async def test_evento_sem_numero_item_e_recusado(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112120", "quantidade": "1.0000", "unidade": "UN"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "nItem" in resposta.json()["detail"]

    async def test_tipo_fora_do_leiaute_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "211110"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 422

    async def test_chave_invalida_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/123/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        # `Path` já barra pelo tamanho; a rota repete a checagem de dígitos.
        assert resposta.status_code == 422

    async def test_sem_endpoint_cadastrado_recusa(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        """Sem a linha da SVRS em `webservices_sefaz`, recusa — não inventa host (A4) nem usa a UF da chave."""
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.autorizador == "SVRS",
                WebserviceSefaz.ambiente == "2",
            )
        )
        await sessao_db.commit()
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        # 501 é o status do catálogo para "capacidade não disponível" — é limitação nossa, não erro do cliente.
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "SVRS" in resposta.json()["detail"]
        assert transporte_rtc["enviados"] == []  # a linha da UF da chave (GO) existe e não é usada

    async def test_svrs_com_urls_diferentes_e_tabela_incoerente(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        sessao_db.add(
            WebserviceSefaz(
                uf="AC",
                ambiente="2",
                servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
                url="https://outra.svrs.invalida/ws",
                versao_soap="1.2",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501 and "2 cadastrado(s)" in resposta.json()["detail"]
        assert transporte_rtc["enviados"] == []

    async def test_sem_certificado_ativo_e_422(self, cliente, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import delete

        tenant = await _tenant(sessao_db, tenant_pronto)
        await sessao_db.execute(
            delete(TenantCertificate).where(TenantCertificate.tenant_id == tenant.id)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_chave_com_44_caracteres_nao_numericos(self, cliente, tenant_pronto) -> None:
        """`Path` valida o tamanho; a rota valida que são dígitos — o leiaute exige 44 dígitos."""
        resposta = await cliente.post(
            f"/v1/nfe/{'A' * 44}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "44 dígitos" in resposta.json()["detail"]

    async def test_transporte_fora_do_ar_vira_504(
        self, cliente, app_teste, sessao_db, tenant_pronto
    ) -> None:
        """Autorizador inacessível é `AUTORIZADOR_INACESSIVEL`, não 500."""
        from app.api.v1 import nfe_eventos_rtc

        class Caiu:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise __import__("app.nfe.transporte", fromlist=["ErroTransporte"]).ErroTransporte(
                    "timeout"
                )

        assert app_teste is not None
        app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: Caiu()
        try:
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/eventos-rtc",
                json={"tipo": "112110"},
                headers=tenant_pronto["cabecalho"],
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)

        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_soap_fault_vira_504_sem_desfecho(
        self, cliente, app_teste, sessao_db, tenant_pronto
    ) -> None:
        """O SOAP Fault não prova que o evento da reforma ficou de fora: 504 com `pode_ter_sido_processada`, nunca 500."""
        from app.api.v1 import nfe_eventos_rtc
        from app.nfe.transporte import ErroSefazDefinitivo

        class ComFault:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise ErroSefazDefinitivo("soap:Receiver")

        app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: ComFault()
        try:
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/eventos-rtc",
                json={"tipo": "112110"},
                headers=tenant_pronto["cabecalho"],
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["pode_ter_sido_processada"] is True

    async def test_certificado_sem_cnpj_recusa(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc, monkeypatch
    ) -> None:
        """Certificado sem CNPJ no titular não identifica emitente: recusa clara, não assinatura órfã."""
        from app.api.v1 import nfe_eventos_rtc

        class SemCnpj:
            cnpj = None

        async def abrir(db, registro, *, operacao):
            return SemCnpj()

        monkeypatch.setattr(nfe_eventos_rtc.certificados, "abrir_para_uso", abrir)
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "sem CNPJ" in resposta.json()["detail"]

    async def test_servico_recusa_tipo_fora_do_leiaute(self, sessao_db, tenant_pronto) -> None:
        """O serviço também barra tipo não suportado, sem depender da rota."""
        from app.nfe.eventos_rtc import ErroEventoRTC
        from app.nfe.eventos_rtc_servico import registrar

        tenant = await _tenant(sessao_db, tenant_pronto)
        with pytest.raises(ErroEventoRTC, match="não suportado"):
            await registrar(
                sessao_db,
                tenant_id=tenant.id,
                chave=CHAVE,
                tipo="211110",
                cnpj="11222333000181",
                uf="GO",
                url="https://exemplo.invalido/ws",
                ambiente="2",
                certificado=None,
                transporte=None,  # type: ignore[arg-type]
            )

    async def test_sem_autenticacao_e_401(self, cliente) -> None:
        resposta = await cliente.post(f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112110"})
        assert resposta.status_code == 401


class TestHistorico:
    async def test_historico_lista_o_que_foi_registrado(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        for tipo in ("112110", "112150"):
            corpo = {"tipo": tipo}
            if tipo == "112150":
                corpo["data_previsao_entrega"] = "2026-12-20"
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/eventos-rtc",
                json=corpo,
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text

        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/eventos-rtc", headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200
        tipos = [item["tipo_evento"] for item in resposta.json()["eventos"]]
        assert tipos == ["112110", "112150"]

    async def test_outro_tenant_nao_ve_o_historico(
        self, cliente, sessao_db, tenant_pronto, transporte_rtc
    ) -> None:
        """IDOR: evento de um tenant não aparece no histórico de outro."""
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text

        outro = Tenant(
            slug="rtc-outro", nome="Outro", api_key_prefix="rtc-out", api_key_hash="hash-out"
        )
        sessao_db.add(outro)
        await sessao_db.commit()

        # Lê direto pelo serviço do outro tenant: a rota exige chave de API que não temos de propósito.
        from app.nfe.eventos_rtc_servico import eventos_da_chave

        assert await eventos_da_chave(sessao_db, outro.id, CHAVE) == []
