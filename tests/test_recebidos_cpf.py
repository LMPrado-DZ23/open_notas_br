# ruff: noqa: F811  (os parâmetros `an` e `endpoints_an` são as fixtures importadas abaixo)
"""Distribuição DF-e da NF-e, documentos recebidos e manifestação para o interessado pessoa física (CPF).

Fontes: NT 2014.002 v1.40 (distribuição: 3.4.2 "CNPJ ou CPF do Interessado", A06, H03, H05 e rejeição 472) e
NT 2020.001 v1.60 (manifestação do destinatário pessoa física: P11 e regra P11-10). Nenhuma das duas restringe o CPF.

- o pedido `distDFeInt` sai com `CPF` (validado no XSD) e o retorno grava NSU, espera e documentos por
  (tipo, documento): o CPF 472.514.205-03 e o CNPJ 00.047.251/4205-03 têm controles separados;
- o tenant só consulta o CPF que cadastrou em `/v1/me/produtores-rurais`, e só com o e-CPF daquele CPF;
- resposta, lista, controle e erro trazem o CPF mascarado; o log também não o tem;
- manifestação com autor `CPF`, e-CPF de outro CPF recusado; download do XML funciona;
- queda, repetição e outro tenant.
"""

from __future__ import annotations

import pytest
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle
from app.db.models.documento_recebido import DocumentoRecebido
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    NS,
    URL_DIST_HOMOLOGACAO,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    conferir,
    nota_completa,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_fase2_certificado import gerar_pfx
from tests.test_produtor_rural_rotas import (
    CPF,
    CPF_GEMEO,
    OUTRO_CPF,
    _cadastrar,
    _logs_como_no_boot,
    _sem_cpf,
    _subir_certificado,
    pfx_e_cpf,
)

# Fixtures do caminho inteiro dos recebidos (transporte falso do AN e endpoints oficiais).
from tests.test_recebidos_rotas import an, endpoints_an  # noqa: F401

MASCARADO = "***.982.247-**"


@pytest.fixture
async def destinatario_pf(cliente, tenant_pronto, endpoints_an, an):
    cab = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, cab, pfx_e_cpf())
    assert (await _cadastrar(cliente, cab)).status_code == 200
    return tenant_pronto


async def _sincronizar(cliente, cab, **corpo):
    return await cliente.post("/v2/recebidos/sincronizar", json=corpo, headers=cab)


def _pedido(an_falso, indice: int = 0) -> etree._Element:
    pedido = etree.fromstring(an_falso.pedidos[indice][1]).find(f".//{{{NS}}}distDFeInt")
    assert pedido is not None
    return pedido


class TestDistribuicaoPorCpf:
    async def test_sincroniza_lista_manifesta_e_baixa_com_cpf_mascarado(
        self,
        cliente,
        destinatario_pf,
        an,
        caplog,
        sessao_db,
    ):
        _logs_como_no_boot(caplog)
        cab = destinatario_pf["cabecalho"]
        chave_nfe, proc = nota_completa()
        an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave_nfe)),)))
        sincronizada = await _sincronizar(cliente, cab)
        assert sincronizada.status_code == 200, sincronizada.text
        assert sincronizada.json()["interessado"] == MASCARADO
        pedido = _pedido(an)
        conferir(etree.tostring(pedido), "nfe-distdfe-1.01", "distDFeInt_v1.01.xsd")
        assert (pedido.findtext(f"{{{NS}}}CPF"), pedido.find(f"{{{NS}}}CNPJ")) == (CPF, None)

        lista = await cliente.get("/v2/recebidos", headers=cab)
        assert [item["interessado"] for item in lista.json()["itens"]] == [MASCARADO]
        controle = await cliente.get("/v2/recebidos/controle", headers=cab)
        assert [c["interessado"] for c in controle.json()["controles"]] == [MASCARADO]

        an.eventos.append(ret_env_evento(chave_nfe, tipo="210210"))
        ciencia = await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert ciencia.status_code == 200, ciencia.text
        url, enviado = an.pedidos[-1]
        assert url == URL_EVENTO_HOMOLOGACAO
        inf = etree.fromstring(enviado).find(f".//{{{NS}}}infEvento")
        assert inf is not None
        assert (inf.findtext(f"{{{NS}}}CPF"), inf.find(f"{{{NS}}}CNPJ")) == (CPF, None)
        assert ciencia.json()["documento"]["interessado"] == MASCARADO

        an.distribuicao.append(ret_dist("138", ult=2, maximo=2, docs=((2, proc),)))
        assert (await _sincronizar(cliente, cab)).status_code == 200
        xml = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
        assert xml.status_code == 200 and xml.content == proc
        detalhe = await cliente.get(f"/v2/recebidos/{chave_nfe}", headers=cab)
        assert detalhe.json()["interessado"] == MASCARADO

        textos = (
            sincronizada.text
            + lista.text
            + controle.text
            + ciencia.text
            + detalhe.text
            + caplog.text
        )
        _sem_cpf(textos)
        linhas = (await sessao_db.scalars(select(DocumentoRecebido))).all()
        assert [(linha.tipo_interessado, linha.cnpj) for linha in linhas] == [("CPF", CPF)]

    async def test_repeticao_nao_duplica_e_queda_nao_avanca_o_nsu(
        self,
        cliente,
        destinatario_pf,
        an,
        sessao_db,
    ):
        cab = destinatario_pf["cabecalho"]
        lote = ret_dist("138", ult=1, maximo=3, docs=((1, res_nfe(chave(1))),))
        an.distribuicao.extend([lote, ErroTransporte("queda simulada")])
        assert (await _sincronizar(cliente, cab)).status_code == 200
        caiu = await _sincronizar(cliente, cab)
        assert caiu.status_code == 504, caiu.text
        an.distribuicao.append(ret_dist("138", ult=1, maximo=3, docs=((1, res_nfe(chave(1))),)))
        repetida = await _sincronizar(cliente, cab, nsu="1")
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["nsus_repetidos"] == 1 and repetida.json()["documentos_novos"] == 0
        assert _pedido(an, 1).findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == f"{1:015d}"
        controle = await sessao_db.scalar(select(DistribuicaoDfeControle))
        assert (controle.tipo_interessado, controle.ultimo_nsu) == ("CPF", f"{1:015d}")

    async def test_e_cpf_de_outro_cpf_e_cpf_sem_cadastro(self, cliente, destinatario_pf, an):
        cab = destinatario_pf["cabecalho"]
        await _subir_certificado(cliente, cab, pfx_e_cpf(OUTRO_CPF))
        sem_cadastro = await _sincronizar(cliente, cab)
        assert sem_cadastro.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
        outro = await _sincronizar(cliente, cab, interessado=CPF)
        assert outro.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        cnpj = await _sincronizar(cliente, cab, interessado="11222333000181")
        assert cnpj.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        assert "pessoa física" in cnpj.json()["detail"]
        _sem_cpf(sem_cadastro.text + outro.text + cnpj.text, CPF, OUTRO_CPF)
        assert an.pedidos == [], "nada foi ao Ambiente Nacional"

    async def test_e_cnpj_nao_consulta_cpf(self, cliente, destinatario_pf, an):
        cab = destinatario_pf["cabecalho"]
        await _subir_certificado(cliente, cab, gerar_pfx())
        resposta = await _sincronizar(cliente, cab, interessado=CPF)
        assert resposta.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        assert an.pedidos == []

    @pytest.mark.parametrize("modelo", ["cte", "mdfe"])
    async def test_cte_e_mdfe_por_cpf_ficam_para_depois(self, cliente, destinatario_pf, an, modelo):
        corpo = {"modelo": modelo, **({"uf_autor": "GO"} if modelo == "cte" else {})}
        resposta = await _sincronizar(cliente, destinatario_pf["cabecalho"], **corpo)
        assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
        assert an.pedidos == []

    async def test_outro_tenant_nao_ve(self, cliente, destinatario_pf, an):
        chave_nfe = chave(5)
        an.distribuicao.append(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave_nfe)),)))
        assert (await _sincronizar(cliente, destinatario_pf["cabecalho"])).status_code == 200
        outro = await tenant_com_escopo(cliente)
        assert (await cliente.get("/v2/recebidos", headers=outro["cabecalho"])).json()[
            "itens"
        ] == []
        alheio = await cliente.get(f"/v2/recebidos/{chave_nfe}", headers=outro["cabecalho"])
        assert alheio.status_code == 404

    async def test_manifestacao_com_e_cpf_de_outro_cpf_e_recusada(
        self,
        cliente,
        destinatario_pf,
        an,
    ):
        cab = destinatario_pf["cabecalho"]
        chave_nfe = chave(6)
        an.distribuicao.append(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave_nfe)),)))
        assert (await _sincronizar(cliente, cab)).status_code == 200
        await _subir_certificado(cliente, cab, pfx_e_cpf(OUTRO_CPF))
        recusada = await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert recusada.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0
        _sem_cpf(recusada.text, CPF, OUTRO_CPF)

    async def test_manifestacao_sem_o_cadastro_do_cpf_e_recusada(
        self, cliente, destinatario_pf, an
    ):
        """O CPF recebeu a nota e o e-CPF é o dele, mas o tenant desfez o cadastro: a manifestação não sai."""
        cab = destinatario_pf["cabecalho"]
        chave_nfe = chave(9)
        an.distribuicao.append(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave_nfe)),)))
        assert (await _sincronizar(cliente, cab)).status_code == 200
        assert (
            await cliente.delete("/v1/me/produtores-rurais/920", headers=cab)
        ).status_code == 204
        recusada = await cliente.post(
            f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert recusada.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0


async def test_cpf_e_cnpj_de_mesmos_digitos_tem_controles_separados(
    cliente,
    tenant_pronto,
    endpoints_an,
    an,
    sessao_db,
):
    """O CNPJ 00.047.251/4205-03 e o CPF 472.514.205-03 têm as mesmas 14 posições: NSU e espera de cada um."""
    cab = tenant_pronto["cabecalho"]
    cnpj = "000" + CPF_GEMEO
    await _subir_certificado(cliente, cab, gerar_pfx(cnpj=cnpj))
    an.distribuicao.append(ret_dist("138", ult=4, maximo=9, docs=((4, res_nfe(chave(4))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    await _subir_certificado(cliente, cab, pfx_e_cpf(CPF_GEMEO))
    await _cadastrar(cliente, cab, cpf=CPF_GEMEO)
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    por_cpf = await _sincronizar(cliente, cab)
    assert por_cpf.status_code == 200, por_cpf.text
    assert _pedido(an, 1).findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == "0" * 15, (
        "o CPF começa do zero: não herda o NSU do CNPJ de mesmos dígitos"
    )
    sessao_db.expire_all()
    controles = (await sessao_db.scalars(select(DistribuicaoDfeControle))).all()
    assert sorted((c.tipo_interessado, c.cnpj, c.ultimo_nsu) for c in controles) == [
        ("CNPJ", cnpj, f"{4:015d}"),
        ("CPF", CPF_GEMEO, "0" * 15),
    ]
    # A espera de uma hora do CPF (137) não barra o CNPJ, e vice-versa.
    await _subir_certificado(cliente, cab, gerar_pfx(cnpj=cnpj))
    an.distribuicao.append(ret_dist("138", ult=5, maximo=9, docs=((5, res_nfe(chave(5))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert URL_DIST_HOMOLOGACAO in {url for url, _ in an.pedidos}


async def test_webhook_de_recebido_novo_mascara_o_cpf(
    cliente, destinatario_pf, an, sessao_db, monkeypatch
):
    """O aviso `recebido.novo` leva o interessado CPF mascarado, e a chave de idempotência dele não tem o CPF."""
    from app.db.models.ops import WebhookDelivery
    from app.webhooks import service as webhooks

    async def publico(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "resolver_nome", publico)
    cab = destinatario_pf["cabecalho"]
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    assert configurado.status_code == 200, configurado.text
    an.distribuicao.append(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave(8))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    sessao_db.expire_all()
    avisos = (
        await sessao_db.scalars(
            select(WebhookDelivery).where(WebhookDelivery.tipo_evento == "recebido.novo")
        )
    ).all()
    assert [aviso.payload["interessado"] for aviso in avisos] == [MASCARADO]
    _sem_cpf(repr([(aviso.payload, aviso.chave_evento) for aviso in avisos]))
