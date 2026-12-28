"""`/v2/recebidos?modelo=cte` de ponta a ponta: rota HTTP real, PostgreSQL real, transporte falso com leiaute oficial.

Caminho inteiro provado aqui (célula "CT-e recebido via distribuição" da matriz e a parte do CT-e de "NSU contínuo
e cooldown persistido", "webhook de documento recebido" e "consulta estruturada, XML e PDF"):

1. `POST /v2/recebidos/sincronizar` com `modelo=cte` e `uf_autor` sai para o `CTeDistribuicaoDFe` do Ambiente
   Nacional (URL da Relação de Serviços Web do Portal de Homologação do CT-e, `data/endpoints_an.json`), com o
   pedido validado no `distDFeInt_v1.00.xsd` do CT-e (`cUFAutor` da UF informada), e grava o `cteProc` e o
   `cteOSProc` (validados no XSD), uma linha por chave;
2. a listagem do CT-e não se mistura com a da NF-e nem com a do MDF-e; detalhe com os eventos (carta de
   correção), XML com `ETag`/`X-Sha256`, DACTE em PDF para o modelo 57 e DACTE OS para o 67;
3. a manifestação do destinatário, que o CT-e não tem, é `422 EVENTO_INEXISTENTE_NO_MODELO` sem transmitir;
4. o cancelamento distribuído depois muda a situação da mesma linha;
5. a espera gravada barra a próxima chamada **sem tocar o transporte** e continua valendo depois de reiniciar a
   aplicação; o 656 barra também o `consNSU`;
6. falhas (recusa do autorizador, transporte, resposta fora do XSD, lote incoerente) não gravam nada; `uf_autor`
   ausente no CT-e, ou presente em outro modelo, é 422 sem tocar o transporte; produção passa pela mesma trava;
   outro tenant não vê nada (o mesmo 404 da chave inexistente);
7. cada CT-e novo vira **um** aviso `recebido.novo`; cancelamento e reprocessamento não avisam.

Todas as respostas do autorizador são sintéticas, validadas no XSD oficial (`tests/recebidos_cte_comum.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle
from app.db.models.ops import WebhookDelivery
from app.webhooks import service as webhooks
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import select, update

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import CNPJ_EMITENTE, CNPJ_INTERESSADO, conferir, zipado
from tests.recebidos_cte_comum import (
    NS,
    NS_WSDL,
    URL_DIST_HOMOLOGACAO,
    chave,
    cte_proc,
    cteos_proc,
    ctesimp_proc,
    proc_evento,
    ret_dist,
)
from tests.test_recebidos_rotas import endpoints_an

__all__ = ["endpoints_an"]

AGORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b'<soap:Reason><soap:Text xml:lang="pt">Rejeicao: CNPJ-Base difere</soap:Text></soap:Reason>'
    b"</soap:Fault></soap:Body></soap:Envelope>"
)
DESTINO = "https://erp.example.com/webhook"


class _AutorizadorFalso:
    """AN do CT-e de mentira: fila de respostas e registro do que chegou."""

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
    autorizador.app = app_teste  # type: ignore[attr-defined]
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: autorizador
    app_teste.dependency_overrides[rota.agora] = lambda: AGORA
    app_teste.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: AGORA
    yield autorizador
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)
    app_teste.dependency_overrides.pop(rota.agora, None)


async def _sincronizar(cliente, cabecalho, **corpo):
    return await cliente.post(
        "/v2/recebidos/sincronizar",
        json={"modelo": "cte", "uf_autor": "GO", **corpo},
        headers=cabecalho,
    )


def _cte(numero: int) -> bytes:
    return cte_proc(numero)[1]


class TestCaminhoInteiro:
    async def test_sincroniza_lista_detalha_xml_dacte_dacte_os_e_cancelamento(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        c1, xml1 = cte_proc(1, valor="250.00")
        c_os, xml_os = cteos_proc()
        an.respostas.append(
            ret_dist(
                "138",
                ult=3,
                maximo=4,
                docs=((1, xml1), (2, xml_os), (3, proc_evento(c1, tipo="110110"))),
            )
        )

        sincronizada = await _sincronizar(cliente, cab)
        assert sincronizada.status_code == 200, sincronizada.text
        corpo = sincronizada.json()
        assert (corpo["modelo"], corpo["modo"], corpo["interessado"]) == (
            "cte",
            "distNSU",
            CNPJ_INTERESSADO,
        )
        assert (corpo["documentos_novos"], corpo["nsus_gravados"], corpo["lacunas"]) == (2, 3, [])
        assert corpo["deve_continuar"] is True and corpo["motivo_espera"] is None
        url, enviado = an.pedidos[0]
        assert url == URL_DIST_HOMOLOGACAO, (
            "o CTeDistribuicaoDFe do Ambiente Nacional (Portal do CT-e)"
        )
        pedido = etree.fromstring(enviado).find(
            f".//{{{NS_WSDL}}}cteDistDFeInteresse/{{{NS_WSDL}}}cteDadosMsg/{{{NS}}}distDFeInt"
        )
        assert pedido is not None
        conferir(etree.tostring(pedido), "cte-distdfe-1.00", "distDFeInt_v1.00.xsd")
        assert pedido.findtext(f"{{{NS}}}CNPJ") == CNPJ_INTERESSADO
        assert pedido.findtext(f"{{{NS}}}cUFAutor") == "52"
        assert pedido.findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == "0" * 15

        lista = (await cliente.get("/v2/recebidos", params={"modelo": "cte"}, headers=cab)).json()
        assert [item["chave"] for item in lista["itens"]] == [c1, c_os], "ordem de NSU"
        item = next(item for item in lista["itens"] if item["chave"] == c1)
        assert (item["modelo"], item["tipo"], item["situacao"], item["valor_cents"]) == (
            "cte",
            "completo",
            "autorizada",
            25000,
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
        for outro in ({}, {"modelo": "mdfe"}):
            alheia = (await cliente.get("/v2/recebidos", params=outro, headers=cab)).json()
            assert alheia["itens"] == [] and alheia["completo"] is False, outro

        detalhe = (await cliente.get(f"/v2/recebidos/{c1}", headers=cab)).json()
        assert detalhe["modelo"] == "cte" and detalhe["nsu"] == f"{1:015d}"
        assert [
            (e["tipo_evento"], e["descricao"], e["registrado"], e["autor"])
            for e in detalhe["eventos"]
        ] == [("110110", "Carta de Correcao", True, CNPJ_EMITENTE)]

        xml = await cliente.get(f"/v2/recebidos/{c1}/xml", headers=cab)
        assert xml.status_code == 200 and xml.content == xml1
        assert xml.headers["etag"] == f'"{xml.headers["x-sha256"]}"'
        igual = await cliente.get(
            f"/v2/recebidos/{c1}/xml", headers={**cab, "If-None-Match": xml.headers["etag"]}
        )
        assert igual.status_code == 304
        assert (await cliente.get(f"/v2/recebidos/{c_os}/xml", headers=cab)).content == xml_os

        for chave_pdf in (c1, c_os):
            pdf = await cliente.get(f"/v2/recebidos/{chave_pdf}/pdf", headers=cab)
            assert pdf.status_code == 200, pdf.text
            assert pdf.headers["content-type"] == "application/pdf"
            assert pdf.content.startswith(b"%PDF")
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
        assert "610110" in manifestacao.json()["detail"]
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
        assert [e["tipo_evento"] for e in cancelado["eventos"]] == ["110110", "110111"]
        lista = (
            await cliente.get(
                "/v2/recebidos", params={"modelo": "cte", "situacao": "cancelada"}, headers=cab
            )
        ).json()
        assert [item["chave"] for item in lista["itens"]] == [c1] and lista["completo"] is True

        chamadas = len(an.pedidos)
        em_espera = await _sincronizar(cliente, cab)
        assert em_espera.status_code == 429, em_espera.text
        assert em_espera.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert len(an.pedidos) == chamadas, "a recusa é local: o transporte não foi chamado"


async def test_onb_143_onb_223_tomador_recebe_o_cte_simplificado_sem_lacuna(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """O `cteSimpProc` (modelo 57) entra como os outros: valor de `total/vTPrest`, XML byte a byte e o DACTE dele."""
    cab = tenant_pronto["cabecalho"]
    chave_simp, xml = ctesimp_proc()
    an.respostas.append(ret_dist("138", ult=1, maximo=1, docs=((1, xml),)))
    sincronizada = await _sincronizar(cliente, cab)
    assert sincronizada.status_code == 200, sincronizada.text
    assert (sincronizada.json()["nsus_recusados"], sincronizada.json()["lacunas"]) == ([], [])

    lista = (await cliente.get("/v2/recebidos", params={"modelo": "cte"}, headers=cab)).json()
    assert lista["completo"] is True
    [item] = lista["itens"]
    assert (item["chave"], item["valor_cents"], item["emitente"]) == (
        chave_simp,
        10000,
        {
            "documento": CNPJ_EMITENTE,
            "CNPJ": CNPJ_EMITENTE,
            "nome": "TRANSPORTADORA SIMP FICTICIA",
        },
    )
    assert (await cliente.get(f"/v2/recebidos/{chave_simp}/xml", headers=cab)).content == xml
    pdf = await cliente.get(f"/v2/recebidos/{chave_simp}/pdf", headers=cab)
    assert pdf.status_code == 200, pdf.text
    texto = " ".join(pagina.extract_text() for pagina in PdfReader(BytesIO(pdf.content)).pages)
    assert "5-Simplificado" in texto

    # O cancelamento dele chega pelo mesmo `procEventoCTe` do CT-e.
    an.respostas.append(ret_dist("138", ult=2, maximo=2, docs=((2, proc_evento(chave_simp)),)))
    rota_relogio = AGORA + timedelta(hours=1, minutes=2)
    an.app.dependency_overrides[rota.agora] = lambda: rota_relogio
    assert (await _sincronizar(cliente, cab)).status_code == 200
    detalhe = (await cliente.get(f"/v2/recebidos/{chave_simp}", headers=cab)).json()
    assert detalhe["situacao"] == "cancelada"


class TestEspera:
    async def test_espera_gravada_vale_depois_de_reiniciar_a_aplicacao(
        self, cliente, tenant_pronto, endpoints_an, an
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
                await outro.get("/v2/recebidos/controle", params={"modelo": "cte"}, headers=cab)
            ).json()["controles"]
            assert controle[0]["motivo_espera"] == "sem_documentos"
            assert controle[0]["ultimo_cstat"] == "137" and controle[0]["completo"] is True
            for modelo in ("nfe", "mdfe"):
                alheio = await outro.get(
                    "/v2/recebidos/controle", params={"modelo": modelo}, headers=cab
                )
                assert alheio.json() == {"controles": []}, "o controle do CT-e é só do CT-e"

    async def test_656_barra_tambem_o_consnsu(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido"))
        primeira = await _sincronizar(cliente, cab)
        assert primeira.json()["motivo_espera"] == "consumo_indevido"
        lacuna = await _sincronizar(cliente, cab, nsu="3")
        assert lacuna.status_code == 429 and lacuna.json()["motivo_espera"] == "consumo_indevido"
        assert len(an.pedidos) == 1


class TestRecusas:
    async def test_lacuna_e_consnsu(self, cliente, tenant_pronto, endpoints_an, an) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(
            ret_dist(
                "138",
                ult=3,
                maximo=9,
                docs=((1, _cte(1)),),
                brutos=(
                    (2, "procCTe_v4.00.xsd", zipado(b"<quebrado/>")),
                    (3, "procCTe_v4.00.xsd", zipado(_cte(3))),
                ),
            )
        )
        an.respostas.append(ret_dist("138", ult=0, maximo=0, docs=((2, _cte(2)),)))
        aberta = await _sincronizar(cliente, cab)
        assert aberta.status_code == 200, aberta.text
        assert aberta.json()["nsus_recusados"] == aberta.json()["lacunas"] == [f"{2:015d}"]
        lista = (await cliente.get("/v2/recebidos", params={"modelo": "cte"}, headers=cab)).json()
        assert lista["lacunas"] == [
            {"interessado": CNPJ_INTERESSADO, "ambiente": "homologacao", "nsu": f"{2:015d}"}
        ]
        fechada = await _sincronizar(cliente, cab, nsu="2")
        assert fechada.status_code == 200 and fechada.json()["modo"] == "consNSU"
        assert fechada.json()["lacunas"] == [] and fechada.json()["documentos_novos"] == 1
        pedido = etree.fromstring(an.pedidos[-1][1]).find(f".//{{{NS}}}distDFeInt")
        assert pedido is not None and pedido.findtext(f"{{{NS}}}consNSU/{{{NS}}}NSU") == f"{2:015d}"
        conferir(etree.tostring(pedido), "cte-distdfe-1.00", "distDFeInt_v1.00.xsd")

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
                ret_dist("138", ult=1, maximo=1, docs=((5, _cte(5)),)),
                422,
                "LOTE_DFE_INCONSISTENTE",
            ),
        ],
    )
    async def test_falha_nao_grava_nada(
        self, cliente, tenant_pronto, endpoints_an, an, resposta, status, codigo
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        an.respostas.append(resposta)
        falha = await _sincronizar(cliente, cab)
        assert falha.status_code == status, falha.text
        assert falha.json()["codigo"] == codigo
        if codigo == "AUTORIZADOR_RECUSOU":
            assert falha.json()["retryable"] is False
        controles = await cliente.get(
            "/v2/recebidos/controle", params={"modelo": "cte"}, headers=cab
        )
        assert controles.json() == {"controles": []}, "nada do pedido que falhou ficou gravado"

    async def test_uf_autor_obrigatoria_no_cte_e_recusada_nos_outros(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        sem_uf = await cliente.post(
            "/v2/recebidos/sincronizar", json={"modelo": "cte"}, headers=cab
        )
        assert sem_uf.status_code == 422 and sem_uf.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "cUFAutor" in sem_uf.json()["detail"]
        for modelo in ("nfe", "mdfe"):
            com_uf = await _sincronizar(cliente, cab, modelo=modelo)
            assert com_uf.status_code == 422 and com_uf.json()["codigo"] == "PEDIDO_INVALIDO"
            assert "só do CT-e" in com_uf.json()["detail"]
        fora_da_tabela = await _sincronizar(cliente, cab, uf_autor="XX")
        assert fora_da_tabela.status_code == 422
        assert an.pedidos == [], "nenhuma recusa local toca o transporte"

    async def test_producao_passa_pela_trava_sem_tocar_o_transporte(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        producao = await _sincronizar(cliente, tenant_pronto["cabecalho"], ambiente="producao")
        assert producao.status_code == 403
        assert producao.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert an.pedidos == []

    async def test_catalogo_sem_url_e_501(self, cliente, tenant_pronto, an) -> None:
        vazio = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert vazio.status_code == 501 and vazio.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "CTeDistribuicaoDFe" in vazio.json()["detail"]
        assert an.pedidos == []


class TestIsolamento:
    async def test_cte_de_outro_tenant_e_igual_a_inexistente(
        self, cliente, tenant_pronto, endpoints_an, an
    ) -> None:
        c1 = chave(1)
        an.respostas.append(ret_dist("138", ult=1, maximo=1, docs=((1, _cte(1)),)))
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
            "/v2/recebidos", params={"modelo": "cte"}, headers=outro["cabecalho"]
        )
        assert lista.json()["itens"] == [] and lista.json()["lacunas"] == []
        controle = await cliente.get(
            "/v2/recebidos/controle", params={"modelo": "cte"}, headers=outro["cabecalho"]
        )
        assert controle.json() == {"controles": []}

    @pytest.mark.parametrize(
        ("documento", "esperado"),
        [(lambda: cte_proc(1), ("cte", "dacte")), (cteos_proc, ("cteos", "dacte_os"))],
    )
    async def test_falha_do_dacte_vira_erro_do_catalogo(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an, monkeypatch, documento, esperado
    ) -> None:
        from app.danfe import ErroRepresentacao
        from app.db.models.documento_recebido import DocumentoRecebido

        chave_cte, xml = documento()
        an.respostas.append(ret_dist("138", ult=1, maximo=1, docs=((1, xml),)))
        assert (await _sincronizar(cliente, tenant_pronto["cabecalho"])).status_code == 200
        await sessao_db.execute(update(DocumentoRecebido).values(xml_completo="<cteProc/>"))
        await sessao_db.commit()

        chamadas: list[tuple[str, str]] = []

        def explodir(tipo: str, _xml: bytes, *, formato: str, **_k: object) -> bytes:
            chamadas.append((tipo, formato))
            raise ErroRepresentacao("proc ilegível")

        monkeypatch.setattr(rota, "gerar_representacao", explodir)
        resposta = await cliente.get(
            f"/v2/recebidos/{chave_cte}/pdf", headers=tenant_pronto["cabecalho"]
        )
        assert (
            resposta.status_code == 409 and resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        )
        assert chamadas == [esperado], "a representação sai do modelo da chave (57 ou 67)"


@pytest.fixture
def _dns_publico(monkeypatch):
    """Nenhum teste consulta DNS real: o destino resolve para um endereço público."""

    async def publico(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "resolver_nome", publico)


class TestWebhook:
    async def test_cte_novo_avisa_uma_vez_e_cancelamento_ou_repeticao_nao(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an, _dns_publico
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        configurado = await cliente.post("/v1/me/webhook", json={"url": DESTINO}, headers=cab)
        assert configurado.status_code == 200, configurado.text
        c1, xml1 = cte_proc(1)
        c_os, xml_os = cteos_proc()
        lote = ret_dist("138", ult=3, maximo=9, docs=((1, xml1), (2, xml_os), (3, proc_evento(c1))))
        an.respostas.append(lote)
        corpo = (await _sincronizar(cliente, cab)).json()
        assert (corpo["documentos_novos"], corpo["documentos_atualizados"]) == (2, 1)

        async def avisos() -> list[WebhookDelivery]:
            sessao_db.expire_all()
            return list(
                (
                    await sessao_db.scalars(
                        select(WebhookDelivery)
                        .where(WebhookDelivery.tipo_evento == "recebido.novo")
                        .order_by(WebhookDelivery.chave_evento)
                    )
                ).all()
            )

        enviados = await avisos()
        assert sorted(aviso.payload["chave"] for aviso in enviados) == sorted([c1, c_os])
        aviso = next(item for item in enviados if item.payload["chave"] == c1)
        assert {
            campo: aviso.payload[campo] for campo in aviso.payload if campo != "ocorrido_em"
        } == {
            "chave": c1,
            "modelo": "cte",
            "direcao": "recebido",
            "ambiente": "homologacao",
            "interessado": CNPJ_INTERESSADO,
            "tipo": "completo",
        }, "corpo mínimo: nada do XML nem do emitente"
        assert aviso.chave_evento == (
            f"recebido:cte-homologacao-{CNPJ_INTERESSADO}-{c1}:recebido.novo:novo"
        )

        # Reprocessar o mesmo lote (controle voltado à mão) e repetir um NSU por consNSU não avisa de novo.
        await sessao_db.execute(update(DistribuicaoDfeControle).values(ultimo_nsu="0" * 15))
        await sessao_db.commit()
        an.respostas.append(lote)
        repetido = (await _sincronizar(cliente, cab)).json()
        assert (repetido["nsus_repetidos"], repetido["documentos_novos"]) == (3, 0)
        an.respostas.append(ret_dist("138", ult=0, maximo=0, docs=((1, xml1),)))
        assert (await _sincronizar(cliente, cab, nsu="1")).status_code == 200
        assert len(await avisos()) == 2, "nenhum aviso além dos dois documentos novos"


async def test_onb_221_656_do_cte_com_ult_nsu_distante_grava_o_bloqueio_sem_adotar_o_nsu(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.respostas.append(ret_dist("656", ult=500, maximo=500, motivo="Rejeicao: Consumo Indevido"))
    recebida = await _sincronizar(cliente, cab)
    assert recebida.status_code == 200, recebida.text
    assert (recebida.json()["motivo_espera"], recebida.json()["ultimo_nsu"]) == (
        "consumo_indevido",
        "0" * 15,
    )

    barrada = await _sincronizar(cliente, cab, nsu="7")
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "consumo_indevido"
    assert len(an.pedidos) == 1
