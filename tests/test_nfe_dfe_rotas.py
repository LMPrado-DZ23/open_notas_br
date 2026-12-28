"""Rotas de notas recebidas (DF-e): lista e controle de NSU.

`schema` é palavra reservada no Pydantic, então o campo é `schema_` com alias de serialização — o JSON continua
saindo `schema`, que é o nome que o `docZip` usa. Há teste do JSON, não só do objeto: se o alias quebrar, o
integrador quebra.

`lacunas` é lista, não booleano: um `true` faria o integrador procurar quais NSUs faltam; a lista diz o que pedir.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import DfeControle
from app.db.models.tenant import Tenant
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe
from app.nfe.dfe_repositorio import guardar
from sqlalchemy import select

from tests.test_fase2_certificado import CNPJ as CNPJ_DO_A1

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"


def res_nfe(chave: str = CHAVE) -> bytes:
    return f'<resNFe xmlns="{NS}"><chNFe>{chave}</chNFe></resNFe>'.encode()


async def _tenant_da_resposta(sessao_db, dados: dict) -> Tenant:
    """O fixture devolve a resposta da API; o objeto ORM vem do banco pelo slug."""
    from sqlalchemy import select

    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant


async def _tenant(sessao_db) -> Tenant:
    tenant = Tenant(
        slug="dfe-rota", nome="DF-e Rota", api_key_prefix="dfr", api_key_hash="hash-dfr"
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


class TestRecebidos:
    async def test_lista_vazia(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {"total": 0, "documentos": []}

    async def test_devolve_documento_com_schema_no_json(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
                nsus=tuple(
                    d.nsu
                    for d in (
                        DocumentoDFe(
                            nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()
                        ),
                    )
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["total"] == 1
        assert corpo["documentos"][0]["schema"] == "resNFe_v1.01.xsd"
        assert corpo["documentos"][0]["chave"] == CHAVE
        assert corpo["documentos"][0]["nsu"] == "000000000000001"

    async def test_limite_fora_da_faixa_e_422(self, cliente, tenant_pronto) -> None:
        for limite in ("0", "101"):
            resposta = await cliente.get(
                f"/v1/nfe/dfe/recebidos?limite={limite}", headers=tenant_pronto["cabecalho"]
            )
            assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/nfe/dfe/recebidos")).status_code == 401

    async def test_isolamento_entre_tenants(self, cliente, sessao_db, tenant_pronto) -> None:
        outro = await _tenant(sessao_db)
        await guardar(
            sessao_db,
            tenant_id=outro.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
                nsus=tuple(
                    d.nsu
                    for d in (
                        DocumentoDFe(
                            nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()
                        ),
                    )
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])
        assert resposta.json()["total"] == 0


class TestControle:
    async def test_cria_no_inicial(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["ultimo_nsu"] == "000000000000000"
        assert corpo["lacunas"] == []

    async def test_mostra_lacuna(self, cliente, sessao_db, tenant_pronto) -> None:
        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000001",
                max_nsu="000000000000003",
                documentos=(
                    DocumentoDFe(nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()),
                ),
                nsus=tuple(
                    d.nsu
                    for d in (
                        DocumentoDFe(
                            nsu="000000000000001", schema="resNFe_v1.01.xsd", xml=res_nfe()
                        ),
                    )
                ),
            ),
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        corpo = resposta.json()
        assert corpo["ultimo_nsu"] == "000000000000001"
        assert corpo["max_nsu"] == "000000000000003"
        assert corpo["lacunas"] == ["2", "3"]

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/nfe/dfe/controle")).status_code == 401

    async def test_leitura_do_controle_nao_grava(self, cliente, sessao_db, tenant_pronto) -> None:
        """`GET` não grava: efeito colateral em leitura é surpresa, e num pedido sem commit nem persistiria."""
        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200

        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        linha = await sessao_db.scalar(
            select(DfeControle).where(DfeControle.tenant_id == tenant.id)
        )
        assert linha is None


def _retorno_dfe(*, cstat: str = "138", nsu: str = "000000000000011") -> bytes:
    import base64
    import gzip

    xml = f'<resNFe xmlns="{NS}"><chNFe>{CHAVE}</chNFe></resNFe>'.encode()
    lote = (
        f'<loteDistDFeInt><docZip NSU="{nsu}" schema="resNFe_v1.01.xsd">'
        f"{base64.b64encode(gzip.compress(xml)).decode()}</docZip></loteDistDFeInt>"
    )
    interno = (
        f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Documento localizado</xMotivo>"
        f"<dhResp>2026-12-03T10:00:00-03:00</dhResp><ultNSU>{nsu}</ultNSU>"
        f"<maxNSU>{nsu}</maxNSU>{lote}</retDistDFeInt>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno.encode()
        + b"</soap:Body></soap:Envelope>"
    )


@pytest.fixture
async def endpoints_an(sessao_db):
    """Semeia os endpoints do AN no banco de teste, a partir do arquivo de dados.

    O seed real (`scripts.registrar_endpoints_an`) roda contra o banco de desenvolvimento; o banco de teste nasce
    vazio. Usar o **mesmo arquivo** aqui garante que teste e produção não divirjam sobre a URL.
    """
    import json
    from pathlib import Path as _Path

    from app.db.models.webservice_sefaz import ServicoSefaz, VersaoSOAP, WebserviceSefaz

    dados = json.loads(_Path("data/endpoints_an.json").read_text(encoding="utf-8"))
    for linha in dados:
        sessao_db.add(
            WebserviceSefaz(
                uf=linha["uf"],
                modelo=linha["modelo"],
                ambiente=linha["ambiente"],
                servico=ServicoSefaz(linha["servico"]),
                url=linha["url"],
                versao_soap=VersaoSOAP(linha["versao_soap"]),
                versao_layout=linha["versao_layout"],
                fonte_url=linha["fonte_url"],
                autorizador=linha["autorizador"],
            )
        )
    await sessao_db.commit()


@pytest.fixture
def transporte_dfe(app_teste):
    from app.api.v1 import nfe_dfe

    estado: dict[str, object] = {"resposta": _retorno_dfe(), "chamadas": 0}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["chamadas"] = int(estado["chamadas"]) + 1  # type: ignore[call-overload]
            return estado["resposta"]  # type: ignore[return-value]

    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: Duble()
    yield estado
    app_teste.dependency_overrides.pop(nfe_dfe.obter_transporte, None)


class TestConsulta:
    async def test_consulta_grava_e_devolve_resumo(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "138"
        assert corpo["documentos_gravados"] == 1
        assert corpo["ultimo_nsu"] == "000000000000011"
        assert corpo["consumo_indevido"] is False

        listagem = await cliente.get("/v1/nfe/dfe/recebidos", headers=tenant_pronto["cabecalho"])
        assert listagem.json()["total"] == 1

    async def test_dois_modos_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0", "chave": CHAVE},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text

    async def test_nenhum_modo_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar", json={}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_ambiente_invalido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0", "ambiente": "3"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (
            await cliente.post("/v1/nfe/dfe/consultar", json={"ult_nsu": "0"})
        ).status_code == 401

    async def test_sem_endpoint_do_an_e_501(self, cliente, sessao_db, tenant_pronto) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from sqlalchemy import delete

        await sessao_db.execute(
            delete(WebserviceSefaz).where(WebserviceSefaz.servico == ServicoSefaz.NFE_DISTRIBUICAO)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501, resposta.text
        assert "DistribuicaoDFe" in resposta.json()["detail"]

    async def test_intervalo_minimo_bloqueia_repeticao(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        """Repetir de imediato é o que provoca 656: a rota recusa em vez de insistir."""
        primeira = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert primeira.status_code == 200, primeira.text

        segunda = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert segunda.status_code == 422, segunda.text
        assert "consumo indevido" in segunda.json()["detail"]

    async def test_consumo_indevido_nao_continua(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        transporte_dfe["resposta"] = _retorno_dfe(cstat="656")
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"nsu": "000000000000011"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["consumo_indevido"] is True
        assert resposta.json()["deve_continuar"] is False

    async def test_falha_de_transporte_e_504(
        self, cliente, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        transporte_dfe["resposta"] = b"<nao-e-soap/>"
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 504, resposta.text

    async def test_soap_fault_e_502_como_no_v2(
        self, cliente, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        """SOAP Fault do AN: 502 `AUTORIZADOR_RECUSOU`, como em `/v2/recebidos` (antes, a exceção saía crua: 500)."""
        transporte_dfe["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
        )
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 502, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"


class TestConsultaBordas:
    async def test_sem_certificado_e_422(self, cliente, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import delete

        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        await sessao_db.execute(
            delete(TenantCertificate).where(TenantCertificate.tenant_id == tenant.id)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "certificado" in resposta.json()["detail"].lower()

    async def test_certificado_sem_cnpj_e_422(
        self, cliente, sessao_db, tenant_pronto, transporte_dfe
    ) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import update

        # O CNPJ consultado é o do cadastro do A1: a consulta barrada não pode precisar abrir o PFX.
        await sessao_db.execute(update(TenantCertificate).values(cnpj=None))
        await sessao_db.commit()
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "CNPJ" in resposta.json()["detail"]

    async def test_intervalo_libera_depois_do_piso(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        """O piso é de tempo, não permanente: passado o intervalo, a consulta volta a ser aceita."""
        from datetime import UTC, datetime, timedelta

        from app.db.models.invoice import DfeControle
        from app.nfe.dfe_repositorio import NSU_INICIAL

        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        sessao_db.add(
            DfeControle(
                tenant_id=tenant.id,
                ultimo_nsu=NSU_INICIAL,
                max_nsu=NSU_INICIAL,
                updated_at=datetime.now(UTC) - timedelta(minutes=5),
            )
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar",
            json={"ult_nsu": "0"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text


class TestLoteInconsistente:
    async def test_ultnsu_absurdo_e_recusado_e_nada_e_gravado(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        """Resposta com `ultNSU` 999999999999999 para `ult_nsu` 0: o lote inteiro volta, sem gravar."""
        from app.db.models.invoice import DfeDocumento
        from sqlalchemy import func

        absurdo = (
            _retorno_dfe()
            .replace(b"<ultNSU>000000000000011</ultNSU>", b"<ultNSU>999999999999999</ultNSU>")
            .replace(b"<maxNSU>000000000000011</maxNSU>", b"<maxNSU>999999999999999</maxNSU>")
        )
        assert b"<ultNSU>999999999999999</ultNSU>" in absurdo
        transporte_dfe["resposta"] = absurdo

        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar", json={"ult_nsu": "0"}, headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "LOTE_DFE_INCONSISTENTE"
        assert corpo["retryable"] is False
        assert "excede o limite de 50" in corpo["detail"]
        assert corpo["proxima_acao"]

        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        documentos = await sessao_db.scalar(
            select(func.count())
            .select_from(DfeDocumento)
            .where(DfeDocumento.tenant_id == tenant.id)
        )
        assert documentos == 0
        # Do lote nada fica; o que fica é o instante da tentativa, que arma o intervalo mínimo.
        controle = await sessao_db.scalar(
            select(DfeControle).where(DfeControle.tenant_id == tenant.id)
        )
        assert controle is not None
        assert controle.ultimo_nsu == "000000000000000"
        assert controle.max_nsu == "000000000000000"

    async def test_repetir_o_lote_inconsistente_nao_vai_ao_autorizador(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        """Não retentável e determinístico: repetir de imediato não pode martelar o autorizador."""
        transporte_dfe["resposta"] = (
            _retorno_dfe()
            .replace(b"<ultNSU>000000000000011</ultNSU>", b"<ultNSU>999999999999999</ultNSU>")
            .replace(b"<maxNSU>000000000000011</maxNSU>", b"<maxNSU>999999999999999</maxNSU>")
        )
        primeira = await cliente.post(
            "/v1/nfe/dfe/consultar", json={"ult_nsu": "0"}, headers=tenant_pronto["cabecalho"]
        )
        assert primeira.status_code == 422, primeira.text
        assert transporte_dfe["chamadas"] == 1

        segunda = await cliente.post(
            "/v1/nfe/dfe/consultar", json={"ult_nsu": "0"}, headers=tenant_pronto["cabecalho"]
        )
        assert segunda.status_code == 422, segunda.text
        assert "consumo indevido" in segunda.json()["detail"]
        assert transporte_dfe["chamadas"] == 1, "a repetição foi ao autorizador antes do intervalo"

    async def test_consulta_expoe_total_e_truncamento_das_lacunas(
        self, cliente, tenant_pronto, endpoints_an, transporte_dfe
    ) -> None:
        transporte_dfe["resposta"] = _retorno_dfe().replace(
            b"<maxNSU>000000000000011</maxNSU>", b"<maxNSU>999999999999999</maxNSU>"
        )
        resposta = await cliente.post(
            "/v1/nfe/dfe/consultar", json={"ult_nsu": "10"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert len(corpo["lacunas"]) == 50
        assert corpo["lacunas_total"] == 999999999999999 - 11
        assert corpo["lacunas_truncadas"] is True

    async def test_controle_com_max_absurdo_responde_com_teto(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        """`GET /controle` não enumera 10^15 NSUs: devolve no máximo um lote de pendentes."""
        tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
        sessao_db.add(
            DfeControle(
                tenant_id=tenant.id, ultimo_nsu="000000000000000", max_nsu="999999999999999"
            )
        )
        await sessao_db.commit()

        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["lacunas"] == [str(n) for n in range(1, 51)]
        assert corpo["lacunas_total"] == 999999999999999
        assert corpo["lacunas_truncadas"] is True

    async def test_controle_sem_truncamento_diz_o_total(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/nfe/dfe/controle", headers=tenant_pronto["cabecalho"])
        corpo = resposta.json()
        assert corpo["lacunas"] == []
        assert corpo["lacunas_total"] == 0
        assert corpo["lacunas_truncadas"] is False
