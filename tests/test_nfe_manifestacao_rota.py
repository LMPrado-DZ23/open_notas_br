"""Rota de manifestação do destinatário: registro com transporte falso, recusas e histórico.

O que se prova, e por que importa:

- **grava só o que o autorizador aceitou** (`135`), e `573` (duplicado) é sucesso com marca própria — dizer
  "falhou" quando o evento já estava lá seria mentira;
- **recusa do autorizador** vira resposta com o `cStat` dele, não 500 nem "sucesso vazio";
- **sem endpoint cadastrado** a rota recusa com `TRANSMISSAO_NAO_DISPONIVEL` em vez de inventar host;
- **justificativa** é exigida em 210240, opcional em 210220 e recusada nos outros dois (o XSD não tem `xJust` lá);
- **até 2 eventos de cada tipo** (NT 2020.001 v1.60, H02): o terceiro é recusado sem transmitir;
- **isolamento entre tenants**: o histórico de um não mostra o do outro.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import NfeManifestacao
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select

from tests.nfe_comum import ecoar

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"
JUSTIFICATIVA = "mercadoria devolvida por divergencia de preco"

#: A manifestação (`cOrgao` 90) vai à linha do Ambiente Nacional, não à UF da chave.
pytestmark = pytest.mark.usefixtures("endpoint_an_manifestacao")


def retorno_evento(*, cstat: str = "135", tipo: str = "210210") -> bytes:
    """Envelope SOAP: o `ClienteSefaz` desenvelopa a resposta; corpo cru vira erro de transporte."""
    interno = (
        f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
        "<verAplic>AN</verAplic><cOrgao>90</cOrgao><cStat>128</cStat>"
        "<xMotivo>Lote de Evento Processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
        "<cOrgao>90</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo>"
        f"<chNFe>{CHAVE}</chNFe><tpEvento>{tipo}</tpEvento>"
        "<xEvento>Ciencia da Operacao</xEvento><nSeqEvento>1</nSeqEvento>"
        "<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento><nProt>135260000000003</nProt>"
        "</infEvento></retEvento></retEnvEvento>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno.encode()
        + b"</soap:Body></soap:Envelope>"
    )


@pytest.fixture
def transporte_manifestacao(app_teste):
    """Dublê do transporte ligado à dependência **desta** rota.

    `transporte_falso` (conftest) sobrescreve a dependência da emissão; cada rota tem a sua, então o teste precisa
    registrar a dele — sem isso o cliente HTTP tenta a rede e falha por DNS, que é o que aconteceu na primeira
    tentativa.
    """
    from app.api.v1 import nfe_manifestacao

    estado: dict[str, object] = {"resposta": None, "enviados": []}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"].append(corpo)  # type: ignore[union-attr]
            # Sem resposta fixada pelo teste, o autorizador fala do evento que recebeu.
            return estado["resposta"] or ecoar(retorno_evento(), corpo)  # type: ignore[return-value]

    app_teste.dependency_overrides[nfe_manifestacao.obter_transporte] = lambda: Duble()
    yield estado
    app_teste.dependency_overrides.pop(nfe_manifestacao.obter_transporte, None)


async def _tenant(sessao_db, dados: dict) -> Tenant:
    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant


class TestRegistro:
    async def test_ciencia_registrada_e_persistida(
        self, cliente, sessao_db, tenant_pronto, transporte_manifestacao
    ) -> None:
        transporte_manifestacao["resposta"] = retorno_evento()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "135"
        assert corpo["protocolo"] == "135260000000003"
        assert corpo["sequencia"] == 1
        assert corpo["descricao"] == "Ciencia da Operacao"
        assert corpo["ja_estava_registrada"] is False

        tenant = await _tenant(sessao_db, tenant_pronto)
        registros = (
            (
                await sessao_db.execute(
                    select(NfeManifestacao).where(NfeManifestacao.tenant_id == tenant.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(registros) == 1
        assert registros[0].tipo_evento == "210210"
        assert registros[0].protocolo == "135260000000003"

    async def test_segunda_manifestacao_envia_nseq_incremental(
        self, cliente, tenant_pronto, transporte_manifestacao
    ) -> None:
        for tipo, esperado in (("210200", 1), ("210220", 1), ("210200", 2), ("210220", 2)):
            for repetida in (False, True):
                resposta = await cliente.post(
                    f"/v1/nfe/{CHAVE}/manifestar",
                    json={"tipo": tipo},
                    headers=tenant_pronto["cabecalho"],
                )
                assert resposta.status_code == 200, resposta.text
                assert resposta.json()["sequencia"] == esperado
                # A que já vale, repetida, não gasta outra sequência.
                assert resposta.json()["ja_estava_registrada"] is repetida

        enviados = transporte_manifestacao["enviados"]
        assert [
            etree.fromstring(xml).find(f".//{{{NS}}}nSeqEvento").text  # type: ignore[union-attr]
            for xml in enviados
        ] == ["1", "1", "2", "2"]
        ids = [
            etree.fromstring(xml).find(f".//{{{NS}}}infEvento").get("Id")  # type: ignore[union-attr]
            for xml in enviados
        ]
        assert len(set(ids)) == 4

        terceira = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210200"},
            headers=tenant_pronto["cabecalho"],
        )
        assert terceira.status_code == 409, terceira.text
        assert terceira.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert len(enviados) == 4

    async def test_onb_222_a_terceira_do_mesmo_tipo_nao_sai(
        self, cliente, tenant_pronto, transporte_manifestacao
    ) -> None:
        # Repetir a que vale só devolve a gravada: cada evento novo do tipo vem depois de outra conclusiva.
        for tipo in ("210200", "210220", "210200", "210220"):
            assert (
                await cliente.post(
                    f"/v1/nfe/{CHAVE}/manifestar",
                    json={"tipo": tipo},
                    headers=tenant_pronto["cabecalho"],
                )
            ).status_code == 200
        terceira = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210200"},
            headers=tenant_pronto["cabecalho"],
        )
        assert terceira.status_code == 409, terceira.text
        assert terceira.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "15ª-C, §2º" in terceira.json()["fonte"]
        assert len(transporte_manifestacao["enviados"]) == 4

    async def test_573_marca_ja_registrada(
        self, cliente, sessao_db, tenant_pronto, transporte_manifestacao
    ) -> None:
        transporte_manifestacao["resposta"] = retorno_evento(cstat="573")

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["ja_estava_registrada"] is True

    async def test_recusa_do_autorizador_devolve_o_cstat(
        self, cliente, sessao_db, tenant_pronto, transporte_manifestacao
    ) -> None:
        """Recusa não é erro de entrada nem indisponibilidade: é resposta com o motivo dele."""
        transporte_manifestacao["resposta"] = retorno_evento(cstat="574")

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 422, resposta.text
        assert "574" in resposta.json()["detail"]
        tenant = await _tenant(sessao_db, tenant_pronto)
        assert (
            await sessao_db.scalar(
                select(NfeManifestacao).where(NfeManifestacao.tenant_id == tenant.id)
            )
        ) is None

    async def test_justificativa_obrigatoria(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210240"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "justificativa" in resposta.json()["detail"]

    async def test_justificativa_recusada_em_210210(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210", "justificativa": JUSTIFICATIVA},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "não aceita justificativa" in resposta.json()["detail"]

    async def test_tipo_invalido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "110111"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_chave_com_tamanho_errado_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/123/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(f"/v1/nfe/{CHAVE}/manifestar", json={"tipo": "210210"})
        assert resposta.status_code == 401


class TestSemEndpoint:
    async def test_recusa_quando_nao_ha_linha_na_tabela(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        """Sem endpoint oficial cadastrado a rota recusa — não inventa host."""
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 501, resposta.text
        assert "endpoint" in resposta.json()["detail"].lower()


class TestHistorico:
    async def test_vazio(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/manifestacoes", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert resposta.json() == {"chave": CHAVE, "manifestacoes": []}

    async def test_lista_o_que_existe(self, cliente, sessao_db, tenant_pronto) -> None:
        tenant = await _tenant(sessao_db, tenant_pronto)
        sessao_db.add(
            NfeManifestacao(
                tenant_id=tenant.id,
                chave=CHAVE,
                tipo_evento="210210",
                sequencia=1,
                ambiente="2",
                cstat="135",
                motivo="Evento registrado",
                protocolo="135260000000003",
                xml_evento="<evento/>",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/manifestacoes", headers=tenant_pronto["cabecalho"]
        )

        corpo = resposta.json()
        assert len(corpo["manifestacoes"]) == 1
        assert corpo["manifestacoes"][0]["tipo_evento"] == "210210"
        assert corpo["manifestacoes"][0]["protocolo"] == "135260000000003"

    async def test_isolamento_entre_tenants(self, cliente, sessao_db, tenant_pronto) -> None:
        outro = Tenant(
            slug="manifest-outro", nome="Outro", api_key_prefix="out", api_key_hash="hash-out"
        )
        sessao_db.add(outro)
        await sessao_db.commit()
        sessao_db.add(
            NfeManifestacao(
                tenant_id=outro.id,
                chave=CHAVE,
                tipo_evento="210210",
                sequencia=1,
                ambiente="2",
                cstat="135",
                motivo="Evento registrado",
                protocolo="135260000000003",
                xml_evento="<evento/>",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/manifestacoes", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.json()["manifestacoes"] == []

    async def test_chave_invalida_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/nfe/abc/manifestacoes", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422


class TestBordas:
    async def test_chave_com_44_nao_numericos_e_422(self, cliente, tenant_pronto) -> None:
        """O `Path` só valida tamanho; o conteúdo numérico é checado aqui."""
        resposta = await cliente.post(
            "/v1/nfe/" + "a" * 44 + "/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "44 dígitos" in resposta.json()["detail"]

    async def test_sem_certificado_ativo_e_422(self, cliente, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import delete

        tenant = await _tenant(sessao_db, tenant_pronto)
        await sessao_db.execute(
            delete(TenantCertificate).where(TenantCertificate.tenant_id == tenant.id)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "certificado" in resposta.json()["detail"].lower()

    async def test_certificado_sem_cnpj_e_422(
        self, cliente, tenant_pronto, transporte_manifestacao, monkeypatch
    ) -> None:
        from app.api.v1 import nfe_manifestacao

        class SemCnpj:
            cnpj = None

        async def abrir(*args, **kwargs):
            return SemCnpj()

        monkeypatch.setattr(nfe_manifestacao.certificados, "abrir_para_uso", abrir)
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "CNPJ" in resposta.json()["detail"]

    async def test_falha_de_transporte_e_504(
        self, cliente, tenant_pronto, transporte_manifestacao
    ) -> None:
        """Certificado OK e endpoint OK: o que falha é a rede, e isso é 504, não 500."""
        transporte_manifestacao["resposta"] = b"<nao-e-soap/>"

        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 504, resposta.text


class TestServico:
    async def test_tipo_invalido_no_servico(self, sessao_db, tenant_pronto) -> None:
        from app.nfe.manifestacao import ErroManifestacao
        from app.nfe.manifestacao_servico import manifestar

        tenant = await _tenant(sessao_db, tenant_pronto)
        with pytest.raises(ErroManifestacao, match="tipo de evento inválido"):
            await manifestar(
                sessao_db,
                tenant_id=tenant.id,
                chave=CHAVE,
                tipo="110111",
                cnpj="11222333000181",
                url="https://exemplo.invalid/ws",
                ambiente="2",
                certificado=None,
                transporte=None,  # type: ignore[arg-type]
                ator="teste",
            )
