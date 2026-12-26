"""`/v2/recebidos` de ponta a ponta: rota HTTP real, PostgreSQL real, transporte falso com leiaute oficial.

Caminho inteiro provado aqui (células "NF-e recebida via DistDFe e manifestação", "NSU contínuo e cooldown
persistido" e "consulta estruturada, XML e PDF" da matriz):

1. sincronizar grava o resumo de cada NF-e (`resNFe`, validado no XSD), uma linha por chave;
2. XML e PDF do resumo são `409 RECEBIDO_SEM_XML_COMPLETO` — nunca PDF em branco;
3. a ciência sai assinada para o `NFeRecepcaoEvento` do **Ambiente Nacional**, com o CNPJ do interessado, e
   atualiza a linha; repetir a mesma manifestação não transmite de novo;
4. a sincronização seguinte traz a `nfeProc` e **atualiza a mesma linha** (resumo → completo);
5. XML (com `ETag`/`X-Sha256`) e DANFE saem da nota completa;
6. a espera de uma hora gravada pelo `ultNSU == maxNSU` barra a próxima chamada **sem tocar o transporte**, e
   continua valendo depois de reiniciar a aplicação (engine e app novos);
7. outro tenant não vê nada disso (e a varredura de BOLA cobre cada rota).

Todas as respostas do autorizador são sintéticas, validadas no XSD oficial (`tests/recebidos_comum.py`).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, VersaoSOAP, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select, update

from notasbr.cadastros import dv_cnpj
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_EMITENTE,
    CNPJ_INTERESSADO,
    NS,
    URL_DIST_HOMOLOGACAO,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    conferir,
    envelope,
    nota_completa,
    res_evento,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

#: Dentro dos 10 dias da ciência, contados da autorização das notas de `recebidos_comum` (01/12).
AGORA = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
#: SOAP Fault: o autorizador respondeu e recusou o pedido (`ErroSefazDefinitivo`), não é queda de rede.
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b'<soap:Reason><soap:Text xml:lang="pt">Rejeicao: CNPJ nao autorizado</soap:Text></soap:Reason>'
    b"</soap:Fault></soap:Body></soap:Envelope>"
)
JUSTIFICATIVA = "Mercadoria nunca foi encomendada por esta empresa"


@pytest.fixture
async def endpoints_an(sessao_db):
    """Endpoints do Ambiente Nacional a partir do mesmo arquivo que o seed real usa (`data/endpoints_an.json`)."""
    for linha in json.loads(Path("data/endpoints_an.json").read_text(encoding="utf-8")):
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


class _AutorizadorFalso:
    """Distribuição e eventos do AN de mentira: filas por serviço e registro do que chegou."""

    def __init__(self) -> None:
        self.distribuicao: list[bytes | Exception] = []
        self.eventos: list[bytes | Exception] = []
        self.pedidos: list[tuple[str, bytes]] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append((url, corpo))
        fila = self.distribuicao if url == URL_DIST_HOMOLOGACAO else self.eventos
        assert url in (URL_DIST_HOMOLOGACAO, URL_EVENTO_HOMOLOGACAO), url
        resposta = fila.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    def chamadas(self, url: str) -> int:
        return sum(1 for destino, _ in self.pedidos if destino == url)


@pytest.fixture
def an(app_teste):
    autorizador = _AutorizadorFalso()
    relogio = {"agora": AGORA}
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: autorizador
    app_teste.dependency_overrides[rota.agora] = lambda: relogio["agora"]
    app_teste.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: relogio["agora"]
    autorizador.relogio = relogio  # type: ignore[attr-defined]
    yield autorizador
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)
    app_teste.dependency_overrides.pop(rota.agora, None)


async def _sincronizar(cliente, cabecalho, **corpo):
    return await cliente.post("/v2/recebidos/sincronizar", json=corpo, headers=cabecalho)


async def _tenant_id(sessao_db, dados: dict) -> uuid.UUID:
    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == dados["tenant"]["slug"]))
    assert tenant is not None
    return tenant.id


def _linha(tenant_id: uuid.UUID, chave_nfe: str, **campos) -> DocumentoRecebido:
    padrao = {
        "tenant_id": tenant_id,
        "modelo": "nfe",
        "direcao": "recebido",
        "cnpj": CNPJ_INTERESSADO,
        "ambiente": "2",
        "chave": chave_nfe,
        "nsu": "000000000000001",
        "tipo": "resumo",
        "situacao": "autorizada",
        "emitente_documento": CNPJ_EMITENTE,
        "emitente_nome": "EMITENTE",
        "emissao": datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
        "valor": Decimal("10.00"),
        "xml_resumo": res_nfe(chave_nfe).decode(),
    }
    return DocumentoRecebido(**{**padrao, **campos})


class TestCaminhoInteiro:
    async def test_resumo_ciencia_completo_xml_pdf_e_espera(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        # ONB-224: XML completo depois da ciência, com o hash (`x-sha256`).
        cab = tenant_pronto["cabecalho"]
        chave_nfe, proc = nota_completa()
        outra = chave(2)
        an.distribuicao.append(
            ret_dist(
                "138",
                ult=2,
                maximo=3,
                docs=((1, res_nfe(chave_nfe, valor="100.00")), (2, res_nfe(outra))),
            )
        )

        sincronizada = await _sincronizar(cliente, cab)
        assert sincronizada.status_code == 200, sincronizada.text
        corpo = sincronizada.json()
        assert corpo["modo"] == "distNSU" and corpo["interessado"] == CNPJ_INTERESSADO
        assert (corpo["documentos_novos"], corpo["nsus_gravados"], corpo["lacunas"]) == (2, 2, [])
        assert corpo["deve_continuar"] is True and corpo["motivo_espera"] is None
        # O pedido que saiu: distNSU do zero, do CNPJ do certificado, validado no XSD do pedido.
        pedido = etree.fromstring(an.pedidos[0][1]).find(f".//{{{NS}}}distDFeInt")
        assert pedido is not None
        conferir(etree.tostring(pedido), "nfe-distdfe-1.01", "distDFeInt_v1.01.xsd")
        assert pedido.findtext(f"{{{NS}}}CNPJ") == CNPJ_INTERESSADO
        assert pedido.findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == "0" * 15

        lista = (await cliente.get("/v2/recebidos", headers=cab)).json()
        assert [item["tipo"] for item in lista["itens"]] == ["resumo", "resumo"]
        assert lista["completo"] is False, "ultNSU atrás do maxNSU: ainda há o que buscar"
        item = lista["itens"][0]
        assert (item["chave"], item["valor_cents"], item["situacao"]) == (
            chave_nfe,
            10000,
            "autorizada",
        )
        assert item["emitente"] == {
            "documento": CNPJ_EMITENTE,
            "CNPJ": CNPJ_EMITENTE,
            "nome": "EMITENTE FICTICIO LTDA",
        }

        for sufixo in ("xml", "pdf"):
            resumo = await cliente.get(f"/v2/recebidos/{chave_nfe}/{sufixo}", headers=cab)
            assert resumo.status_code == 409, resumo.text
            assert resumo.json()["codigo"] == "RECEBIDO_SEM_XML_COMPLETO"
            assert "manifestacao" in resumo.json()["proxima_acao"]

        an.eventos.append(ret_env_evento(chave_nfe, tipo="210210"))
        ciencia = await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert ciencia.status_code == 200, ciencia.text
        dados = ciencia.json()
        assert (dados["tipo_evento"], dados["descricao"]) == ("210210", "Ciencia da Operacao")
        assert dados["ja_estava_registrada"] is False and dados["protocolo"] == "891260000000001"
        assert dados["documento"]["manifestacao"] == "ciencia"
        url, enviado = an.pedidos[-1]
        assert url == URL_EVENTO_HOMOLOGACAO, (
            "manifestação vai para o RecepcaoEvento do Ambiente Nacional"
        )
        inf = etree.fromstring(enviado).find(f".//{{{NS}}}infEvento")
        assert inf is not None
        assert (inf.findtext(f"{{{NS}}}cOrgao"), inf.findtext(f"{{{NS}}}CNPJ")) == (
            "90",
            CNPJ_INTERESSADO,
        )
        assert (inf.findtext(f"{{{NS}}}chNFe"), inf.findtext(f"{{{NS}}}tpAmb")) == (chave_nfe, "2")
        assert (
            etree.fromstring(enviado).find(".//{http://www.w3.org/2000/09/xmldsig#}Signature")
            is not None
        )

        de_novo = await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert de_novo.json()["ja_estava_registrada"] is True
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 1, (
            "a mesma manifestação não é transmitida de novo"
        )

        an.distribuicao.append(ret_dist("138", ult=3, maximo=3, docs=((3, proc),)))
        completa = await _sincronizar(cliente, cab)
        assert completa.status_code == 200, completa.text
        assert (completa.json()["documentos_novos"], completa.json()["documentos_atualizados"]) == (
            0,
            1,
        )
        assert completa.json()["motivo_espera"] == "sem_documentos"
        assert completa.json()["proxima_consulta_em"] == (
            AGORA + timedelta(hours=1, minutes=2)
        ).isoformat().replace("+00:00", "Z")

        lista = (await cliente.get("/v2/recebidos", headers=cab)).json()
        assert len(lista["itens"]) == 2, "o resumo virou completo na mesma linha, sem duplicar"
        atualizado = next(item for item in lista["itens"] if item["chave"] == chave_nfe)
        assert (atualizado["tipo"], atualizado["xml_completo"], atualizado["nsu"]) == (
            "completo",
            True,
            f"{3:015d}",
        )
        assert atualizado["manifestacao"] == "ciencia" and lista["completo"] is True

        xml = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
        assert xml.status_code == 200 and xml.content == proc
        assert xml.headers["content-type"].startswith("application/xml")
        assert xml.headers["x-sha256"] and xml.headers["etag"] == f'"{xml.headers["x-sha256"]}"'
        igual = await cliente.get(
            f"/v2/recebidos/{chave_nfe}/xml", headers={**cab, "If-None-Match": xml.headers["etag"]}
        )
        assert igual.status_code == 304 and igual.content == b""

        pdf = await cliente.get(f"/v2/recebidos/{chave_nfe}/pdf", headers=cab)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        assert (
            await cliente.get(
                f"/v2/recebidos/{chave_nfe}/pdf",
                headers={**cab, "If-None-Match": pdf.headers["etag"]},
            )
        ).status_code == 304
        simplificado = await cliente.get(
            f"/v2/recebidos/{chave_nfe}/pdf", params={"formato": "simplificado"}, headers=cab
        )
        assert simplificado.status_code == 200 and simplificado.content.startswith(b"%PDF")

        chamadas = len(an.pedidos)
        em_espera = await _sincronizar(cliente, cab)
        assert em_espera.status_code == 429, em_espera.text
        assert em_espera.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert em_espera.json()["motivo_espera"] == "sem_documentos"
        assert len(an.pedidos) == chamadas, "a recusa é local: o transporte não foi chamado"


class TestEsperaSobreviveAoReinicio:
    async def test_espera_gravada_vale_depois_de_reiniciar_a_aplicacao(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        from app.db.session import dispose_engine, reset_engine
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        cab = tenant_pronto["cabecalho"]
        an.distribuicao.append(
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")
        )
        primeira = await _sincronizar(cliente, cab)
        assert primeira.status_code == 200 and primeira.json()["motivo_espera"] == "sem_documentos"

        # "Reinício": engine descartado e app novo — nada de memória de processo sobrevive, só o banco.
        await dispose_engine()
        reset_engine()
        novo_app = criar_app()
        transporte = _AutorizadorFalso()
        novo_app.dependency_overrides[rota.obter_transporte] = lambda: transporte
        novo_app.dependency_overrides[rota.agora] = lambda: AGORA + timedelta(minutes=30)
        async with AsyncClient(
            transport=ASGITransport(app=novo_app), base_url="http://test"
        ) as outro:
            recusada = await _sincronizar(outro, cab)
            assert recusada.status_code == 429, recusada.text
            assert (
                recusada.json()["proxima_consulta_em"]
                == (AGORA + timedelta(hours=1, minutes=2)).isoformat()
            )
            assert transporte.pedidos == []

            controle = (await outro.get("/v2/recebidos/controle", headers=cab)).json()["controles"]
            assert controle[0]["motivo_espera"] == "sem_documentos"
            assert controle[0]["completo"] is True and controle[0]["ultimo_cstat"] == "137"

            # Passada a hora, sai.
            novo_app.dependency_overrides[rota.agora] = lambda: (
                AGORA + timedelta(hours=1, minutes=2)
            )
            transporte.distribuicao.append(
                ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")
            )
            assert (await _sincronizar(outro, cab)).status_code == 200

    async def test_656_barra_tambem_o_consnsu(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        # ONB-221: consumo indevido (656) respeitado; a sincronização não martela o Ambiente Nacional.
        cab = tenant_pronto["cabecalho"]
        an.distribuicao.append(
            ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido")
        )
        primeira = await _sincronizar(cliente, cab)
        assert (
            primeira.status_code == 200 and primeira.json()["motivo_espera"] == "consumo_indevido"
        )
        lacuna = await _sincronizar(cliente, cab, nsu="5")
        assert lacuna.status_code == 429 and lacuna.json()["motivo_espera"] == "consumo_indevido"
        assert len(an.pedidos) == 1


class TestSincronizarRecusas:
    async def test_consnsu_de_lacuna(self, cliente, tenant_pronto, endpoints_an, an) -> None:
        cab = tenant_pronto["cabecalho"]
        an.distribuicao.append(
            ret_dist("138", ult=3, maximo=9, docs=((1, res_nfe(chave(1))), (3, res_nfe(chave(3)))))
        )
        an.distribuicao.append(ret_dist("138", ult=0, maximo=0, docs=((2, res_nfe(chave(2))),)))
        aberta = await _sincronizar(cliente, cab)
        assert aberta.json()["lacunas"] == [f"{2:015d}"]
        lista = (await cliente.get("/v2/recebidos", headers=cab)).json()
        assert lista["lacunas"] == [
            {"interessado": CNPJ_INTERESSADO, "ambiente": "homologacao", "nsu": f"{2:015d}"}
        ]
        fechada = await _sincronizar(cliente, cab, nsu="2")
        assert fechada.status_code == 200 and fechada.json()["modo"] == "consNSU"
        assert fechada.json()["lacunas"] == []

    @pytest.mark.parametrize(
        ("resposta", "status", "codigo"),
        [
            (TimeoutError("sem resposta"), 504, "AUTORIZADOR_INACESSIVEL"),
            (FAULT, 502, "AUTORIZADOR_RECUSOU"),
            (
                envelope(f'<retDistDFeInt xmlns="{NS}" versao="1.01"/>'.encode()),
                504,
                "AUTORIZADOR_INACESSIVEL",
            ),
            (
                ret_dist("138", ult=1, maximo=1, docs=((5, res_nfe(chave(5))),)),
                422,
                "LOTE_DFE_INCONSISTENTE",
            ),
        ],
    )
    async def test_falha_nao_grava_nada(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an, resposta, status, codigo
    ) -> None:
        an.distribuicao.append(resposta)
        falha = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert falha.status_code == status, falha.text
        assert falha.json()["codigo"] == codigo
        controles = await cliente.get("/v2/recebidos/controle", headers=tenant_pronto["cabecalho"])
        assert controles.json() == {"controles": []}, "nada do pedido que falhou ficou gravado"

    async def test_recusa_definitiva_nao_grava_nem_avanca_o_nsu(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.distribuicao.append(ret_dist("138", ult=1, maximo=5, docs=((1, res_nfe(chave(1))),)))
        assert (await _sincronizar(cliente, cab)).status_code == 200
        antes = (await cliente.get("/v2/recebidos/controle", headers=cab)).json()

        an.distribuicao.append(FAULT)
        recusada = await _sincronizar(cliente, cab)
        assert recusada.status_code == 502, recusada.text
        corpo = recusada.json()
        assert (corpo["codigo"], corpo["retryable"]) == ("AUTORIZADOR_RECUSOU", False)
        # Só o código do Fault: o texto dele pode repetir o pedido (docs/DECISOES.md, 19/12).
        assert corpo["motivo"] == "SOAP Fault soap:Receiver"
        assert (await cliente.get("/v2/recebidos/controle", headers=cab)).json() == antes
        assert antes["controles"][0]["ultimo_nsu"] == f"{1:015d}"
        lista = (await cliente.get("/v2/recebidos", headers=cab)).json()
        assert [item["chave"] for item in lista["itens"]] == [chave(1)]

    async def test_modelo_sem_motor_e_producao(self, cliente, tenant_pronto, an) -> None:
        cab = tenant_pronto["cabecalho"]
        sem_motor = await _sincronizar(cliente, cab, modelo="nfse-nacional")
        assert sem_motor.status_code == 501 and sem_motor.json()["codigo"] == "MODELO_SEM_MOTOR"
        producao = await _sincronizar(cliente, cab, ambiente="producao")
        assert producao.status_code == 403
        assert producao.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert an.pedidos == []

    async def test_pedido_com_campo_desconhecido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await _sincronizar(cliente, tenant_pronto["cabecalho"], ult_nsu="0")
        assert resposta.status_code == 422

    async def test_sem_endpoint_do_an_e_501(self, cliente, tenant_pronto, an) -> None:
        resposta = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert (
            resposta.status_code == 501
            and resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        )

    async def test_sem_certificado_e_422(self, cliente, endpoints_an, an) -> None:
        dados = await tenant_com_escopo(cliente)
        resposta = await _sincronizar(cliente, dados["cabecalho"])
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_certificado_sem_cnpj_no_titular_e_422(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        await sessao_db.execute(
            update(TenantCertificate)
            .where(TenantCertificate.tenant_id == tenant_id)
            .values(cnpj="AB2223330001")
        )
        await sessao_db.commit()
        resposta = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert an.distribuicao == []

    async def test_certificado_com_cnpj_alfanumerico_sincroniza_a_nfe(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        """O `distDFeInt` v1.01 da NF-e (PL_NFeDistDFe_104) aceita `[0-9A-Z]{12}[0-9]{2}`: antes o motor recusava
        todo certificado de CNPJ alfanumérico com 422 ("só consulta CNPJ numérico")."""
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        await sessao_db.execute(
            update(TenantCertificate)
            .where(TenantCertificate.tenant_id == tenant_id)
            .values(cnpj="12.abc.345/01de-35")
        )
        await sessao_db.commit()
        an.distribuicao.append(
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")
        )
        resposta = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["interessado"] == "12ABC34501DE35"
        assert b"<CNPJ>12ABC34501DE35</CNPJ>" in an.pedidos[-1][1]
        # Outro estabelecimento da mesma raiz alfanumérica, com máscara e minúscula na entrada.
        an.distribuicao.append(
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")
        )
        filial = await _sincronizar(
            cliente,
            tenant_pronto["cabecalho"],
            interessado=f"12.abc.345/0002-{dv_cnpj('12ABC3450002')}",
        )
        assert filial.status_code == 200, filial.text
        assert filial.json()["interessado"] == "12ABC3450002" + dv_cnpj("12ABC3450002")

    async def test_interessado_de_outra_base_e_recusado_e_da_mesma_base_passa(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        outra_base = await _sincronizar(cliente, cab, interessado=CNPJ_EMITENTE)
        assert outra_base.status_code == 422
        assert outra_base.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        an.distribuicao.append(
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")
        )
        filial = await _sincronizar(cliente, cab, interessado="11222333000262")
        assert filial.status_code == 200 and filial.json()["interessado"] == "11222333000262"


class TestEscopoDaChave:
    async def test_chave_so_de_recebidos_sincroniza_e_manifesta_e_so_de_leitura_nao(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        restrita = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["leitura", "recebidos"]}, headers=cab
        )
        cab = {"X-API-Key": restrita.json()["api_key"]}
        an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
        assert (await _sincronizar(cliente, cab)).status_code == 200
        an.eventos.append(ret_env_evento(chave(1), tipo="210210"))
        manifestada = await cliente.post(
            f"/v2/recebidos/{chave(1)}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert manifestada.status_code == 200, manifestada.text

        # Outro tenant, só com `leitura` (a chave restrita acima não pode mais rotacionar: rotação é escrita).
        outro = await tenant_com_escopo(cliente)
        leitura = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["leitura"]}, headers=outro["cabecalho"]
        )
        so_leitura = {"X-API-Key": leitura.json()["api_key"]}
        negada = await _sincronizar(cliente, so_leitura)
        assert negada.status_code == 403 and negada.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert (await cliente.get("/v2/recebidos", headers=so_leitura)).status_code == 200


class TestListagem:
    async def test_cursor_filtros_e_isolamento(self, cliente, sessao_db, tenant_pronto) -> None:
        # ONB-220: `/v2/recebidos` em ordem de NSU, com cursor, filtros, `lacunas` e `completo`.
        cab = tenant_pronto["cabecalho"]
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        cpf = "11144477735"
        sessao_db.add_all(
            [
                _linha(tenant_id, chave(1), nsu=f"{1:015d}"),
                _linha(
                    tenant_id,
                    chave(2),
                    nsu=f"{2:015d}",
                    situacao="cancelada",
                    manifestacao="ciencia",
                    emitente_documento=cpf,
                    emissao=datetime(2026, 11, 1, tzinfo=UTC),
                ),
                _linha(
                    tenant_id,
                    chave(3),
                    nsu=f"{3:015d}",
                    ambiente="1",
                    tipo="completo",
                    xml_completo="<nfeProc/>",
                    valor=None,
                ),
            ]
        )
        await sessao_db.commit()

        primeira = (await cliente.get("/v2/recebidos", params={"limite": 2}, headers=cab)).json()
        assert [item["chave"] for item in primeira["itens"]] == [chave(1), chave(2)]
        segunda = (
            await cliente.get(
                "/v2/recebidos",
                params={"limite": 2, "cursor": primeira["proximo_cursor"]},
                headers=cab,
            )
        ).json()
        assert [item["chave"] for item in segunda["itens"]] == [chave(3)]
        assert segunda["proximo_cursor"] is None
        assert (
            segunda["itens"][0]["ambiente"] == "producao"
            and segunda["itens"][0]["valor_cents"] is None
        )
        assert primeira["completo"] is False and primeira["lacunas"] == [], (
            "linhas gravadas à mão, sem controle de NSU: nada prova que a lista está completa"
        )

        casos = [
            ({"situacao": "cancelada"}, [chave(2)]),
            ({"manifestacao": "ciencia"}, [chave(2)]),
            ({"manifestacao": "nenhuma"}, [chave(1), chave(3)]),
            ({"emitente": cpf}, [chave(2)]),
            ({"tipo": "completo"}, [chave(3)]),
            ({"ambiente": "producao"}, [chave(3)]),
            ({"interessado": CNPJ_INTERESSADO, "ambiente": "homologacao"}, [chave(1), chave(2)]),
            (
                {
                    "emitido_de": "2026-11-15T00:00:00-03:00",
                    "emitido_ate": "2026-12-31T23:59:59-03:00",
                },
                [chave(1), chave(3)],
            ),
        ]
        for filtros, esperadas in casos:
            corpo = (await cliente.get("/v2/recebidos", params=filtros, headers=cab)).json()
            assert [item["chave"] for item in corpo["itens"]] == esperadas, filtros

        outro = await tenant_com_escopo(cliente)
        vazio = (await cliente.get("/v2/recebidos", headers=outro["cabecalho"])).json()
        assert vazio == {"itens": [], "proximo_cursor": None, "lacunas": [], "completo": False}

    @pytest.mark.parametrize(
        "params",
        [
            {"cursor": "nao-e-cursor"},
            {"cursor": "MDAwOnh5eg"},
            {"emitido_de": "2026-12-01T00:00:00"},
            {"limite": "0"},
            {"limite": "101"},
            {"situacao": "rascunho"},
        ],
    )
    async def test_parametro_invalido_e_422(self, cliente, tenant_pronto, params) -> None:
        resposta = await cliente.get(
            "/v2/recebidos", params=params, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text

    async def test_modelo_sem_motor(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        for caminho in ("/v2/recebidos", "/v2/recebidos/controle"):
            resposta = await cliente.get(caminho, params={"modelo": "nfse-nacional"}, headers=cab)
            assert resposta.status_code == 501 and resposta.json()["codigo"] == "MODELO_SEM_MOTOR"

    async def test_sem_chave_de_api_e_401(self, cliente) -> None:
        assert (await cliente.get("/v2/recebidos")).status_code == 401


class TestDetalhe:
    async def test_detalhe_com_eventos_e_cancelamento(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.distribuicao.append(
            ret_dist(
                "138", ult=2, maximo=5, docs=((1, res_nfe(chave(1))), (2, res_evento(chave(1))))
            )
        )
        assert (await _sincronizar(cliente, cab)).status_code == 200

        detalhe = await cliente.get(f"/v2/recebidos/{chave(1)}", headers=cab)
        assert detalhe.status_code == 200, detalhe.text
        corpo = detalhe.json()
        assert corpo["situacao"] == "cancelada" and corpo["nsu"] == f"{2:015d}"
        assert corpo["eventos"] == [
            {
                "nsu": f"{2:015d}",
                "tipo_evento": "110111",
                "descricao": "Cancelamento",
                "sequencia": 1,
                "autor": CNPJ_EMITENTE,
                "ocorrido_em": "2026-12-02T09:00:00-03:00",
                "protocolo": "152260000000002",
                "registrado": True,
            }
        ]

    async def test_chave_em_dois_ambientes_pede_o_ambiente(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        sessao_db.add_all([_linha(tenant_id, chave(1)), _linha(tenant_id, chave(1), ambiente="1")])
        await sessao_db.commit()

        ambigua = await cliente.get(f"/v2/recebidos/{chave(1)}", headers=cab)
        assert ambigua.status_code == 422 and ambigua.json()["codigo"] == "PEDIDO_INVALIDO"
        assert len(ambigua.json()["detalhes"]) == 2
        escolhida = await cliente.get(
            f"/v2/recebidos/{chave(1)}",
            params={"ambiente": "homologacao", "interessado": CNPJ_INTERESSADO},
            headers=cab,
        )
        assert escolhida.status_code == 200 and escolhida.json()["eventos"] == []

    async def test_chave_de_outro_tenant_e_igual_a_inexistente(
        self, cliente, sessao_db, tenant_pronto
    ) -> None:
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        sessao_db.add(_linha(tenant_id, chave(1)))
        await sessao_db.commit()
        outro = await tenant_com_escopo(cliente)
        for sufixo in ("", "/xml", "/pdf"):
            alheia = await cliente.get(
                f"/v2/recebidos/{chave(1)}{sufixo}", headers=outro["cabecalho"]
            )
            nenhuma = await cliente.get(
                f"/v2/recebidos/{chave(9)}{sufixo}", headers=outro["cabecalho"]
            )
            assert alheia.status_code == nenhuma.status_code == 404
            assert alheia.json()["codigo"] == nenhuma.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_chave_malformada_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v2/recebidos/123", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 422

    async def test_falha_do_gerador_de_pdf_vira_erro_do_catalogo(
        self, cliente, sessao_db, tenant_pronto, monkeypatch
    ) -> None:
        from app.danfe import ErroRepresentacao

        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        sessao_db.add(_linha(tenant_id, chave(1), tipo="completo", xml_completo="<nfeProc/>"))
        await sessao_db.commit()

        def explodir(*_args, **_kwargs):
            raise ErroRepresentacao("procNFe ilegível")

        monkeypatch.setattr(rota, "gerar_representacao", explodir)
        resposta = await cliente.get(
            f"/v2/recebidos/{chave(1)}/pdf", headers=tenant_pronto["cabecalho"]
        )
        assert (
            resposta.status_code == 409 and resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        )


class TestManifestacao:
    async def _recebida(self, cliente, tenant_pronto, an) -> str:
        an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
        assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200
        return chave(1)

    async def _manifestar(self, cliente, tenant_pronto, chave_nfe: str, **corpo):
        return await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao",
            json=corpo,
            headers=tenant_pronto["cabecalho"],
        )

    async def test_conclusivas_com_justificativa_e_ultima_vale(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        # ONB-222: manifestação com justificativa; entre as conclusivas, vale a última.
        chave_nfe = await self._recebida(cliente, tenant_pronto, an)
        an.eventos.append(ret_env_evento(chave_nfe, tipo="210220"))
        desconhecida = await self._manifestar(
            cliente, tenant_pronto, chave_nfe, tipo="desconhecimento", justificativa=JUSTIFICATIVA
        )
        assert desconhecida.status_code == 200, desconhecida.text
        enviado = etree.fromstring(an.pedidos[-1][1])
        assert enviado.findtext(f".//{{{NS}}}xJust") == JUSTIFICATIVA

        an.eventos.append(ret_env_evento(chave_nfe, tipo="210240"))
        nao_realizada = await self._manifestar(
            cliente, tenant_pronto, chave_nfe, tipo="nao_realizada", justificativa=JUSTIFICATIVA
        )
        assert nao_realizada.json()["documento"]["manifestacao"] == "nao_realizada"

        an.eventos.append(ret_env_evento(chave_nfe, tipo="210220", sequencia=2))
        outra_justificativa = await self._manifestar(
            cliente,
            tenant_pronto,
            chave_nfe,
            tipo="desconhecimento",
            justificativa="Outra justificativa com mais de quinze letras",
        )
        assert outra_justificativa.json()["ja_estava_registrada"] is False
        assert outra_justificativa.json()["sequencia"] == 2
        # A repetição da que vale não transmite de novo.
        repetida = await self._manifestar(
            cliente,
            tenant_pronto,
            chave_nfe,
            tipo="desconhecimento",
            justificativa="Outra justificativa com mais de quinze letras",
        )
        assert repetida.json()["ja_estava_registrada"] is True
        assert repetida.json()["documento"]["manifestacao"] == "desconhecimento"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 3
        # Pedir de novo uma que outra já substituiu é evento novo (NT 2020.001 v1.60, item 3.E), e passa a valer.
        an.eventos.append(ret_env_evento(chave_nfe, tipo="210240", sequencia=2))
        de_volta = await self._manifestar(
            cliente, tenant_pronto, chave_nfe, tipo="nao_realizada", justificativa=JUSTIFICATIVA
        )
        assert de_volta.json()["ja_estava_registrada"] is False
        assert de_volta.json()["documento"]["manifestacao"] == "nao_realizada"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 4

    @pytest.mark.parametrize(
        "corpo",
        [
            {"tipo": "nao_realizada"},
            {"tipo": "desconhecimento", "justificativa": "curta"},
            {"tipo": "ciencia", "justificativa": JUSTIFICATIVA},
            {"tipo": "confirmacao", "justificativa": JUSTIFICATIVA},
        ],
    )
    async def test_justificativa_fora_da_regra_e_422_sem_transmitir(
        self, cliente, tenant_pronto, endpoints_an, an, corpo
    ) -> None:
        chave_nfe = await self._recebida(cliente, tenant_pronto, an)
        resposta = await self._manifestar(cliente, tenant_pronto, chave_nfe, **corpo)
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0

    async def test_recusa_do_an_e_falha_de_transporte(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        chave_nfe = await self._recebida(cliente, tenant_pronto, an)
        an.eventos.append(ret_env_evento(chave_nfe, tipo="210210", cstat="596"))
        recusada = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert recusada.status_code == 422, recusada.text
        assert (recusada.json()["codigo"], recusada.json()["cstat"]) == (
            "MANIFESTACAO_RECUSADA",
            "596",
        )
        assert recusada.json()["orientacao"]["classe"] == "CORRIGIR_PEDIDO"

        an.eventos.append(TimeoutError("sem resposta"))
        caida = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert caida.status_code == 504 and caida.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

        an.eventos.append(FAULT)
        recusada_no_envelope = await self._manifestar(
            cliente, tenant_pronto, chave_nfe, tipo="ciencia"
        )
        # O Fault não prova que a manifestação ficou de fora: 504, repita a mesma.
        assert recusada_no_envelope.status_code == 504, recusada_no_envelope.text
        assert recusada_no_envelope.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert recusada_no_envelope.json()["pode_ter_sido_processada"] is True
        detalhe = (
            await cliente.get(f"/v2/recebidos/{chave_nfe}", headers=tenant_pronto["cabecalho"])
        ).json()
        assert detalhe["manifestacao"] is None, "nada aceito, nada marcado"

    async def test_retomada_marca_a_linha_sem_transmitir(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        """Queda entre o aceite e a marcação: o registro aceito existe e a linha ficou sem manifestação."""
        chave_nfe = await self._recebida(cliente, tenant_pronto, an)
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)
        sessao_db.add(
            NfeManifestacao(
                tenant_id=tenant_id,
                chave=chave_nfe,
                tipo_evento="210200",
                sequencia=1,
                ambiente="2",
                cstat="135",
                protocolo="891260000000007",
                xml_evento=f'<envEvento xmlns="{NS}"/>',
            )
        )
        await sessao_db.commit()
        resposta = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="confirmacao")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["ja_estava_registrada"] is True
        assert resposta.json()["documento"]["manifestacao"] == "confirmacao"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0

    async def test_pre_condicoes(self, cliente, sessao_db, tenant_pronto, endpoints_an, an) -> None:
        chave_nfe = await self._recebida(cliente, tenant_pronto, an)
        tenant_id = await _tenant_id(sessao_db, tenant_pronto)

        inexistente = await self._manifestar(cliente, tenant_pronto, chave(9), tipo="ciencia")
        assert inexistente.status_code == 404

        await sessao_db.execute(
            update(DocumentoRecebido)
            .where(DocumentoRecebido.tenant_id == tenant_id)
            .values(cnpj=CNPJ_EMITENTE)
        )
        await sessao_db.commit()
        divergente = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert divergente.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"

        await sessao_db.execute(
            update(DocumentoRecebido)
            .where(DocumentoRecebido.tenant_id == tenant_id)
            .values(cnpj=CNPJ_INTERESSADO, ambiente="1")
        )
        await sessao_db.commit()
        producao = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert producao.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

        await sessao_db.execute(
            update(DocumentoRecebido)
            .where(DocumentoRecebido.tenant_id == tenant_id)
            .values(ambiente="2")
        )
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.uf == "AN",
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
            )
        )
        await sessao_db.commit()
        sem_endpoint = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert sem_endpoint.status_code == 501, sem_endpoint.text

        await sessao_db.execute(
            delete(TenantCertificate).where(TenantCertificate.tenant_id == tenant_id)
        )
        await sessao_db.commit()
        sem_certificado = await self._manifestar(cliente, tenant_pronto, chave_nfe, tipo="ciencia")
        assert sem_certificado.json()["codigo"] == "CERTIFICADO_AUSENTE"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0


async def test_sem_sincronizacao_nao_e_completo(cliente, tenant_pronto) -> None:
    """Nenhum controle (nunca sincronizou) não prova nada: `completo` é falso, não verdadeiro por vacuidade."""
    corpo = (await cliente.get("/v2/recebidos", headers=tenant_pronto["cabecalho"])).json()
    assert corpo == {"itens": [], "proximo_cursor": None, "lacunas": [], "completo": False}


def test_centavos() -> None:
    assert rota.centavos(None) is None
    assert rota.centavos(Decimal("1234.56")) == 123456


async def test_certificado_novo_de_outro_cnpj_nao_ve_controle_alheio(
    cliente, sessao_db, tenant_pronto, endpoints_an, an
) -> None:
    """Dois tenants com o mesmo interessado: cada um tem o próprio controle e a própria lista."""
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200

    outro = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=outro["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    segundo = await _sincronizar(cliente, outro["cabecalho"])
    assert segundo.status_code == 200 and segundo.json()["documentos_novos"] == 1
    assert etree.fromstring(an.pedidos[-1][1]).findtext(f".//{{{NS}}}ultNSU") == "0" * 15
    controles = (await cliente.get("/v2/recebidos/controle", headers=outro["cabecalho"])).json()
    assert len(controles["controles"]) == 1
