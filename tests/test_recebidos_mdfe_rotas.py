"""`/v2/recebidos?modelo=mdfe` de ponta a ponta: rota HTTP real, PostgreSQL real, transporte falso com leiaute oficial.

Caminho inteiro provado aqui (célula "MDF-e recebido/distribuído" da matriz e a parte do MDF-e de "NSU contínuo e
cooldown persistido" e "consulta estruturada, XML e PDF"):

1. `POST /v2/recebidos/sincronizar` com `modelo=mdfe` sai para o `MDFeDistribuicaoDFe` do catálogo oficial (SVRS),
   com o pedido validado no `distDFeInt_v1.00.xsd`, e grava o `mdfeProc` (validado no XSD), uma linha por chave;
2. a listagem do MDF-e não se mistura com a da NF-e; detalhe com os eventos (encerramento), XML com
   `ETag`/`X-Sha256` e DAMDFE em PDF saem do documento recebido;
3. a manifestação do destinatário, que o MDF-e não tem, é `422 EVENTO_INEXISTENTE_NO_MODELO` sem transmitir;
4. o cancelamento distribuído depois muda a situação da mesma linha;
5. a espera gravada barra a próxima chamada **sem tocar o transporte** e continua valendo depois de reiniciar a
   aplicação; o 678 barra também o `consNSU`;
6. falhas (recusa do autorizador, transporte, resposta fora do XSD, lote incoerente) não gravam nada; produção
   passa pela mesma trava da NF-e; outro tenant não vê nada (o mesmo 404 da chave inexistente).

Todas as respostas do autorizador são sintéticas, validadas no XSD oficial (`tests/recebidos_mdfe_comum.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import update

from tests.mdfe_consultas_comum import catalogo_mdfe
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import CNPJ_EMITENTE, CNPJ_INTERESSADO, conferir, zipado
from tests.recebidos_mdfe_comum import (
    NS,
    URL_DIST_HOMOLOGACAO,
    chave,
    mdfe_proc,
    proc_evento,
    ret_dist,
)

__all__ = ["catalogo_mdfe"]

AGORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b'<soap:Reason><soap:Text xml:lang="pt">Rejeicao: CNPJ-Base difere</soap:Text></soap:Reason>'
    b"</soap:Fault></soap:Body></soap:Envelope>"
)


class _AutorizadorFalso:
    """AN do MDF-e de mentira: fila de respostas e registro do que chegou."""

    def __init__(self) -> None:
        self.respostas: list[bytes | Exception] = []
        self.pedidos: list[tuple[str, bytes]] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append((url, corpo))
        resposta = self.respostas.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


@pytest.fixture
def an(app_teste):
    autorizador = _AutorizadorFalso()
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: autorizador
    app_teste.dependency_overrides[rota.agora] = lambda: AGORA
    app_teste.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: AGORA
    yield autorizador
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)
    app_teste.dependency_overrides.pop(rota.agora, None)


async def _sincronizar(cliente, cabecalho, **corpo):
    return await cliente.post(
        "/v2/recebidos/sincronizar", json={"modelo": "mdfe", **corpo}, headers=cabecalho
    )


def _mdfe(numero: int) -> bytes:
    return mdfe_proc(numero)[1]


class TestCaminhoInteiro:
    async def test_sincroniza_lista_detalha_xml_damdfe_e_cancelamento(
        self, cliente, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        c1, xml1 = mdfe_proc(1, valor="1500.00")
        an.respostas.append(
            ret_dist(
                "138",
                ult=3,
                maximo=4,
                docs=((1, xml1), (2, _mdfe(2)), (3, proc_evento(c1, tipo="110112"))),
            )
        )

        sincronizada = await _sincronizar(cliente, cab)
        assert sincronizada.status_code == 200, sincronizada.text
        corpo = sincronizada.json()
        assert (corpo["modelo"], corpo["modo"], corpo["interessado"]) == (
            "mdfe",
            "distNSU",
            CNPJ_INTERESSADO,
        )
        assert (corpo["documentos_novos"], corpo["nsus_gravados"], corpo["lacunas"]) == (2, 3, [])
        assert corpo["deve_continuar"] is True and corpo["motivo_espera"] is None
        url, enviado = an.pedidos[0]
        assert url == URL_DIST_HOMOLOGACAO, "o MDFeDistribuicaoDFe do catálogo oficial (SVRS)"
        pedido = etree.fromstring(enviado).find(f".//{{{NS}}}distDFeInt")
        assert pedido is not None
        conferir(etree.tostring(pedido), "mdfe-distdfe-1.00", "distDFeInt_v1.00.xsd")
        assert pedido.findtext(f"{{{NS}}}CNPJ") == CNPJ_INTERESSADO
        assert pedido.findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == "0" * 15

        lista = (await cliente.get("/v2/recebidos", params={"modelo": "mdfe"}, headers=cab)).json()
        assert [item["chave"] for item in lista["itens"]] == [c1, chave(2)], "ordem de NSU"
        item = next(item for item in lista["itens"] if item["chave"] == c1)
        assert (item["modelo"], item["tipo"], item["situacao"], item["valor_cents"]) == (
            "mdfe",
            "completo",
            "autorizada",
            150000,
        )
        assert item["emitente"] == {
            "documento": CNPJ_EMITENTE,
            "CNPJ": CNPJ_EMITENTE,
            "nome": "TRANSPORTADORA FICTICIA LTDA",
        }
        assert item["xml_completo"] is True and item["manifestacao"] is None
        assert item["autorizado_em"] is not None and item["prazo_manifestacao"] is None, (
            "só da NF-e"
        )
        assert lista["completo"] is False, "ultNSU atrás do maxNSU"
        nfe = (await cliente.get("/v2/recebidos", headers=cab)).json()
        assert nfe["itens"] == [] and nfe["completo"] is False, "a lista da NF-e não vê MDF-e"

        detalhe = (await cliente.get(f"/v2/recebidos/{c1}", headers=cab)).json()
        assert detalhe["modelo"] == "mdfe" and detalhe["nsu"] == f"{1:015d}"
        assert [
            (e["tipo_evento"], e["descricao"], e["registrado"]) for e in detalhe["eventos"]
        ] == [("110112", "Encerramento", True)]

        xml = await cliente.get(f"/v2/recebidos/{c1}/xml", headers=cab)
        assert xml.status_code == 200 and xml.content == xml1
        assert xml.headers["etag"] == f'"{xml.headers["x-sha256"]}"'
        igual = await cliente.get(
            f"/v2/recebidos/{c1}/xml", headers={**cab, "If-None-Match": xml.headers["etag"]}
        )
        assert igual.status_code == 304

        pdf = await cliente.get(f"/v2/recebidos/{c1}/pdf", headers=cab)
        assert pdf.status_code == 200, pdf.text
        assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
        simplificado = await cliente.get(
            f"/v2/recebidos/{c1}/pdf", params={"formato": "simplificado"}, headers=cab
        )
        assert simplificado.status_code == 422
        assert simplificado.json()["codigo"] == "PEDIDO_INVALIDO"

        chamadas = len(an.pedidos)
        manifestacao = await cliente.post(
            f"/v2/recebidos/{c1}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert manifestacao.status_code == 422, manifestacao.text
        assert manifestacao.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
        assert len(an.pedidos) == chamadas, "nada foi transmitido"

        an.respostas.append(ret_dist("138", ult=4, maximo=4, docs=((4, proc_evento(c1)),)))
        cancelamento = await _sincronizar(cliente, cab)
        assert cancelamento.status_code == 200, cancelamento.text
        assert (
            cancelamento.json()["documentos_novos"],
            cancelamento.json()["documentos_atualizados"],
            cancelamento.json()["motivo_espera"],
        ) == (0, 1, "sem_documentos")
        cancelado = (await cliente.get(f"/v2/recebidos/{c1}", headers=cab)).json()
        assert (cancelado["situacao"], cancelado["nsu"]) == ("cancelada", f"{4:015d}")
        assert [e["tipo_evento"] for e in cancelado["eventos"]] == ["110112", "110111"]
        lista = (
            await cliente.get(
                "/v2/recebidos", params={"modelo": "mdfe", "situacao": "cancelada"}, headers=cab
            )
        ).json()
        assert [item["chave"] for item in lista["itens"]] == [c1] and lista["completo"] is True

        chamadas = len(an.pedidos)
        em_espera = await _sincronizar(cliente, cab)
        assert em_espera.status_code == 429, em_espera.text
        assert em_espera.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert len(an.pedidos) == chamadas, "a recusa é local: o transporte não foi chamado"


class TestEspera:
    async def test_espera_gravada_vale_depois_de_reiniciar_a_aplicacao(
        self, cliente, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        from app.db.session import dispose_engine, reset_engine
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        cab = tenant_pronto["cabecalho"]
        an.respostas.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
        primeira = await _sincronizar(cliente, cab)
        assert primeira.status_code == 200 and primeira.json()["motivo_espera"] == "sem_documentos"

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
            controle = (
                await outro.get("/v2/recebidos/controle", params={"modelo": "mdfe"}, headers=cab)
            ).json()["controles"]
            assert controle[0]["motivo_espera"] == "sem_documentos"
            assert controle[0]["ultimo_cstat"] == "137" and controle[0]["completo"] is True
            nfe = (await outro.get("/v2/recebidos/controle", headers=cab)).json()
            assert nfe == {"controles": []}, "o controle do MDF-e não aparece no da NF-e"

    async def test_678_barra_tambem_o_consnsu(
        self, cliente, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(ret_dist("678", ult=0, maximo=0, motivo="Rejeicao: Consumo indevido"))
        primeira = await _sincronizar(cliente, cab)
        assert primeira.json()["motivo_espera"] == "consumo_indevido"
        lacuna = await _sincronizar(cliente, cab, nsu="3")
        assert lacuna.status_code == 429 and lacuna.json()["motivo_espera"] == "consumo_indevido"
        assert len(an.pedidos) == 1


class TestRecusas:
    async def test_lacuna_e_consnsu(self, cliente, tenant_pronto, catalogo_mdfe, an) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(
            ret_dist(
                "138",
                ult=3,
                maximo=9,
                docs=((1, _mdfe(1)),),
                brutos=(
                    (2, "procMDFe_v3.00.xsd", zipado(b"<quebrado/>")),
                    (3, "procMDFe_v3.00.xsd", zipado(_mdfe(3))),
                ),
            )
        )
        an.respostas.append(ret_dist("138", ult=0, maximo=0, docs=((2, _mdfe(2)),)))
        aberta = await _sincronizar(cliente, cab)
        assert aberta.status_code == 200, aberta.text
        assert aberta.json()["nsus_recusados"] == aberta.json()["lacunas"] == [f"{2:015d}"]
        lista = (await cliente.get("/v2/recebidos", params={"modelo": "mdfe"}, headers=cab)).json()
        assert lista["lacunas"] == [
            {"interessado": CNPJ_INTERESSADO, "ambiente": "homologacao", "nsu": f"{2:015d}"}
        ]
        fechada = await _sincronizar(cliente, cab, nsu="2")
        assert fechada.status_code == 200 and fechada.json()["modo"] == "consNSU"
        assert fechada.json()["lacunas"] == [] and fechada.json()["documentos_novos"] == 1

    @pytest.mark.parametrize(
        ("resposta", "status", "codigo"),
        [
            (TimeoutError("sem resposta"), 504, "AUTORIZADOR_INACESSIVEL"),
            (FAULT, 502, "AUTORIZADOR_RECUSOU"),
            (
                b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
                + f'<retDistDFeInt xmlns="{NS}" versao="1.00"/>'.encode()
                + b"</soap:Body></soap:Envelope>",
                504,
                "AUTORIZADOR_INACESSIVEL",
            ),
            (
                ret_dist("138", ult=1, maximo=1, docs=((5, _mdfe(5)),)),
                422,
                "LOTE_DFE_INCONSISTENTE",
            ),
        ],
    )
    async def test_falha_nao_grava_nada(
        self, cliente, tenant_pronto, catalogo_mdfe, an, resposta, status, codigo
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(resposta)
        falha = await _sincronizar(cliente, cab)
        assert falha.status_code == status, falha.text
        assert falha.json()["codigo"] == codigo
        if codigo == "AUTORIZADOR_RECUSOU":
            assert falha.json()["retryable"] is False
        controles = await cliente.get(
            "/v2/recebidos/controle", params={"modelo": "mdfe"}, headers=cab
        )
        assert controles.json() == {"controles": []}, "nada do pedido que falhou ficou gravado"

    async def test_producao_passa_pela_trava_sem_tocar_o_transporte(
        self, cliente, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        producao = await _sincronizar(cliente, tenant_pronto["cabecalho"], ambiente="producao")
        assert producao.status_code == 403
        assert producao.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert an.pedidos == []

    async def test_modelo_sem_motor(self, cliente, tenant_pronto, an) -> None:
        cab = tenant_pronto["cabecalho"]
        for modelo in ("nfse-nacional",):
            resposta = await _sincronizar(cliente, cab, modelo=modelo)
            assert resposta.status_code == 501 and resposta.json()["codigo"] == "MODELO_SEM_MOTOR"
            assert "nfe, mdfe" in resposta.json()["detail"]
        assert an.pedidos == []

    async def test_catalogo_sem_url_ou_com_duas_e_501(
        self, cliente, sessao_db, tenant_pronto, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        vazio = await _sincronizar(cliente, cab)
        assert vazio.status_code == 501 and vazio.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "0 URL" in vazio.json()["detail"]

        for uf, url in (("GO", URL_DIST_HOMOLOGACAO), ("SP", "https://outro.exemplo.gov.br/dist")):
            sessao_db.add(
                WebserviceSefaz(
                    uf=uf,
                    modelo="58",
                    ambiente="2",
                    servico=ServicoSefaz.MDFE_DISTRIBUICAO,
                    url=url,
                    fonte_url="https://dfe-portal.svrs.rs.gov.br/Mdfe/Servicos",
                    autorizador="SVRS",
                )
            )
        await sessao_db.commit()
        duas = await _sincronizar(cliente, cab)
        assert duas.status_code == 501 and "2 URL" in duas.json()["detail"]
        assert an.pedidos == []


class TestIsolamento:
    async def test_mdfe_de_outro_tenant_e_igual_a_inexistente(
        self, cliente, sessao_db, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        c1 = chave(1)
        an.respostas.append(ret_dist("138", ult=1, maximo=1, docs=((1, _mdfe(1)),)))
        assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200

        outro = await tenant_com_escopo(cliente)
        for sufixo in ("", "/xml", "/pdf"):
            alheia = await cliente.get(f"/v2/recebidos/{c1}{sufixo}", headers=outro["cabecalho"])
            nenhuma = await cliente.get(
                f"/v2/recebidos/{chave(9)}{sufixo}", headers=outro["cabecalho"]
            )
            assert alheia.status_code == nenhuma.status_code == 404
            assert {**alheia.json(), "instance": ""} == {**nenhuma.json(), "instance": ""}
        manifestacao = await cliente.post(
            f"/v2/recebidos/{c1}/manifestacao", json={"tipo": "ciencia"}, headers=outro["cabecalho"]
        )
        assert manifestacao.status_code == 404
        lista = await cliente.get(
            "/v2/recebidos", params={"modelo": "mdfe"}, headers=outro["cabecalho"]
        )
        assert lista.json()["itens"] == [] and lista.json()["lacunas"] == []
        controle = await cliente.get(
            "/v2/recebidos/controle", params={"modelo": "mdfe"}, headers=outro["cabecalho"]
        )
        assert controle.json() == {"controles": []}

    async def test_falha_do_damdfe_vira_erro_do_catalogo(
        self, cliente, sessao_db, tenant_pronto, catalogo_mdfe, an, monkeypatch
    ) -> None:
        from app.danfe import ErroRepresentacao
        from app.db.models.documento_recebido import DocumentoRecebido

        an.respostas.append(ret_dist("138", ult=1, maximo=1, docs=((1, _mdfe(1)),)))
        assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200
        await sessao_db.execute(update(DocumentoRecebido).values(xml_completo="<mdfeProc/>"))
        await sessao_db.commit()

        chamadas: list[tuple[str, str]] = []

        def explodir(documento: str, _xml: bytes, *, formato: str, **_k: object) -> bytes:
            chamadas.append((documento, formato))
            raise ErroRepresentacao("mdfeProc ilegível")

        monkeypatch.setattr(rota, "gerar_representacao", explodir)
        resposta = await cliente.get(
            f"/v2/recebidos/{chave(1)}/pdf", headers=tenant_pronto["cabecalho"]
        )
        assert (
            resposta.status_code == 409 and resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        )
        assert chamadas == [("mdfe", "damdfe")]
