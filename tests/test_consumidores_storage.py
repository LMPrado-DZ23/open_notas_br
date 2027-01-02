"""Isolamento cruzado em storage por consumidor (ADR 0015, 2ª fatia) — PostgreSQL real, sem rede.

O que o motor guarda fora das linhas de negócio são **arquivos fiscais**: XML autorizado, XML de evento, XML
recebido e os PDFs gerados deles (DANFSe, DANFE, representação). Não há blob store: o XML fica em coluna do
documento e o PDF é gerado na hora, e a única saída de arquivo é a rota de download. A exportação do tenant
(`/v1/me/exportacao`) é a saída em lote. Arquivo temporário só existe para o mTLS (pasta privada apagada ao sair).

Cenário: os tenants A e B do ataque BOLA (`tests/seguranca_rotas.py`), cada um de um consumidor diferente (X e Y);
o consumidor V tem vínculo com A, e o consumidor Z tem vínculo com B. Para **cada** rota de download:

- B (consumidor Y) e Z (vinculado de B) pedindo o arquivo de A recebem exatamente o que recebem para um arquivo
  que não existe;
- V (vinculado de A) recebe exatamente o que o dono de A recebe — o acesso por vínculo alcança os arquivos do
  tenant vinculado, e só eles;
- nenhuma linha de A muda.

O inventário falha se aparecer rota de download sem caso aqui.
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.tenant import Tenant
from app.dce import xsd as xsd_dce
from sqlalchemy import update

from tests import seguranca_rotas
from tests.consumidor_comum import criar_consumidor, ligar_admin, vincular
from tests.seguranca_rotas import CASOS, _chamar
from tests.test_seguranca_bola import _foto_de_a, _normalizar

cenario = seguranca_rotas.cenario

#: Rotas que entregam arquivo **guardado** (identificador de documento). As `POST` de geração (`/v1/transportes/cte`,
#: `/v1/representacoes`...) devolvem o arquivo do próprio pedido e não leem nada do banco.
DOWNLOADS = frozenset(
    {
        "GET /v1/emissoes/{invoice_id}/danfse",
        "GET /v1/emissoes/{invoice_id}/representacao",
        "GET /v1/contingencia/{chave}/representacao",
        "GET /v1/nfe/{chave}/danfe",
        "GET /v1/transportes/cte-os/{chave}/xml",
        "GET /v1/nf3e/{chave}/xml",
        "GET /v1/nf3e/{chave}/pdf",
        "GET /v2/nf3e/documentos/{referencia}/xml",
        "GET /v2/nf3e/documentos/{referencia}/pdf",
        "GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v1/nfcom/{chave}/xml",
        "GET /v1/nfcom/{chave}/danfecom",
        "GET /v2/nfcom/documentos/{referencia}/xml",
        "GET /v2/nfcom/documentos/{referencia}/pdf",
        "GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v1/nfag/{chave}/xml",
        "GET /v1/nfag/{chave}/danfag",
        "GET /v2/nfag/documentos/{referencia}/xml",
        "GET /v2/nfag/documentos/{referencia}/pdf",
        "GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v1/nfgas/{chave}/xml",
        "GET /v1/nfgas/{chave}/danfgas",
        "GET /v2/nfgas/documentos/{referencia}/xml",
        "GET /v2/nfgas/documentos/{referencia}/pdf",
        "GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/{modelo}/documentos/{referencia}/xml",
        "GET /v2/{modelo}/documentos/{referencia}/pdf",
        "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/recebidos/{chave}/xml",
        "GET /v2/recebidos/{chave}/pdf",
        "GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml",
        # CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional: rotas literais do v2.
        *(
            f"GET /v2/{modelo}/documentos/{{referencia}}/{arquivo}"
            for modelo in (
                "cte",
                "cteos",
                "cte-simplificado",
                "mdfe",
                "nfse-nacional",
                "nfse-municipal",
            )
            for arquivo in ("xml", "pdf", "eventos/{tipo}/{sequencia}/xml")
            # A municipal não tem representação: o PDF é sempre recusado.
            if (modelo, arquivo) != ("nfse-municipal", "pdf")
        ),
        "GET /v1/bpe-ta/{chave}/dabpe",
        "GET /v1/bpe-ta/{chave}/protocolo",
        "GET /v1/bpe-ta/{chave}/xml-assinado",
        "GET /v1/bpe-tm/{chave}/xml",
        "GET /v1/bpe/{chave}/dabpe",
        "GET /v1/bpe/{chave}/xml",
        "GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/bpe-ta/documentos/{referencia}/pdf",
        "GET /v2/bpe-ta/documentos/{referencia}/protocolo",
        "GET /v2/bpe-ta/documentos/{referencia}/xml-assinado",
        "GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/bpe-tm/documentos/{referencia}/xml",
        "GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/bpe/documentos/{referencia}/pdf",
        "GET /v2/bpe/documentos/{referencia}/xml",
        # DC-e: `dceProc`, DACE e o `procEventoDCe` do cancelamento.
        "GET /v1/dce/{chave}/dace",
        "GET /v1/dce/{chave}/xml",
        "GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        "GET /v2/dce/documentos/{referencia}/pdf",
        "GET /v2/dce/documentos/{referencia}/xml",
    }
)
#: PDF montado do XML guardado, que no cenário é real: o controle positivo é o PDF, não um erro igual para os dois.
PDF_DE_XML_REAL = frozenset(
    {
        "GET /v1/nf3e/{chave}/pdf",
        "GET /v1/nfcom/{chave}/danfecom",
        "GET /v1/nfag/{chave}/danfag",
        "GET /v1/nfgas/{chave}/danfgas",
        "GET /v2/nf3e/documentos/{referencia}/pdf",
        "GET /v2/nfcom/documentos/{referencia}/pdf",
        "GET /v2/nfag/documentos/{referencia}/pdf",
        "GET /v2/nfgas/documentos/{referencia}/pdf",
        "GET /v1/bpe/{chave}/dabpe",
        "GET /v1/bpe-ta/{chave}/dabpe",
        "GET /v2/bpe/documentos/{referencia}/pdf",
        "GET /v2/bpe-ta/documentos/{referencia}/pdf",
        "GET /v1/dce/{chave}/dace",
        "GET /v2/dce/documentos/{referencia}/pdf",
    }
)
#: XML guardado do BP-e, do TM e do TA (assinado, autorizado ou o `protBPe`): o documento do cenário traz a prova de
#: autorização, então o controle positivo é o XML do dono e o mesmo para o vinculado.
XML_DE_BPE = frozenset(
    {
        "GET /v1/bpe/{chave}/xml",
        "GET /v1/bpe-tm/{chave}/xml",
        "GET /v1/bpe-ta/{chave}/protocolo",
        "GET /v1/bpe-ta/{chave}/xml-assinado",
        "GET /v2/bpe/documentos/{referencia}/xml",
        "GET /v2/bpe-tm/documentos/{referencia}/xml",
        "GET /v2/bpe-ta/documentos/{referencia}/protocolo",
        "GET /v2/bpe-ta/documentos/{referencia}/xml-assinado",
    }
)
#: XML guardado da DC-e, também real no cenário: o arquivo entregue é a prova, válida no XSD oficial.
XSD_DO_XML_REAL = {
    "GET /v1/dce/{chave}/xml": "procDCe_v1.00.xsd",
    "GET /v2/dce/documentos/{referencia}/xml": "procDCe_v1.00.xsd",
    "GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": "procEventoDCe_v1.00.xsd",
}
_GERACAO = frozenset(
    {
        "POST /v1/nfag",
        "POST /v1/nfcom",
        "POST /v1/nfgas",
        "POST /v1/representacoes",
        "POST /v1/transportes/cte",
        "POST /v1/transportes/cte-os",
        "POST /v1/transportes/cte-simplificado",
        "POST /v1/transportes/mdfe",
        "POST /v1/bpe",
        "POST /v1/bpe-ta",
        "POST /v1/bpe-tm",
        "POST /v1/dce",
        # Papel de treino: o PDF sai do pedido, e a empresa é a da credencial (`tests/test_contrato_v2_previa.py`).
        "POST /v2/cte-simplificado/previa",
        "POST /v2/cte/previa",
        "POST /v2/cteos/previa",
        "POST /v2/mdfe/previa",
        "POST /v2/nfse-nacional/previa",
        "POST /v2/{modelo}/previa",
    }
)
#: ZIP da exportação em lote (ADR 0025): isolado **por solicitante**, não só por tenant — o vinculado enxerga só o
#: que o vínculo dele pediu, e o dono enxerga tudo do tenant. Por isso fica fora da regra "vinculado recebe o mesmo
#: que o dono" desta varredura; o isolamento entre tenants, delegados e dono está em
#: `tests/test_exportacao_delegacao.py::TestIsolamento`, e o ataque de outro tenant no cenário BOLA.
#: O CSV das recusadas da importação em lote segue a mesma regra: `tests/test_importacao_emissao.py`
#: (`test_vinculado_emite_com_a_credencial_dele_e_so_ve_o_que_pediu`) e o cenário BOLA.
_POR_SOLICITANTE = frozenset(
    {
        "GET /v1/exportacoes/{exportacao_id}/arquivo",
        "GET /v2/{modelo}/importacoes/{importacao_id}/recusadas",
    }
)
#: Documentação pública gerada do OpenAPI (`llms.txt`, `docs/API.md`): mesmo conteúdo para qualquer chamador, sem
#: dado de tenant nem de consumidor, então não há o que isolar.
_DOCUMENTACAO_PUBLICA = frozenset({"GET /llms.txt", "GET /api.md"})


def _rotas_de_arquivo() -> set[str]:
    """Rotas do app vivo cujo `200` não é JSON (PDF, XML, ZIP...)."""
    from app.main import criar_app

    rotas: set[str] = set()
    for caminho, operacoes in criar_app().openapi()["paths"].items():
        for metodo, operacao in operacoes.items():
            conteudo = operacao.get("responses", {}).get("200", {}).get("content", {})
            if any(tipo != "application/json" for tipo in conteudo):
                rotas.add(f"{metodo.upper()} {caminho}")
    return rotas


@pytest.fixture
async def consumidores(cliente, app_teste, sessao_db, cenario):
    ligar_admin(app_teste)
    dono_a = await criar_consumidor(cliente, f"arq-x-{uuid.uuid4().hex[:6]}")
    dono_b = await criar_consumidor(cliente, f"arq-y-{uuid.uuid4().hex[:6]}")
    vinculado_a = await criar_consumidor(cliente, f"arq-v-{uuid.uuid4().hex[:6]}")
    vinculado_b = await criar_consumidor(cliente, f"arq-z-{uuid.uuid4().hex[:6]}")
    tenant_b = uuid.UUID((await cliente.get("/v1/me", headers=cenario["cab_b"])).json()["id"])
    for tenant_id, consumidor in ((cenario["tenant_a"], dono_a), (tenant_b, dono_b)):
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(consumidor_id=uuid.UUID(consumidor["id"]))
        )
    await sessao_db.commit()
    vinculo_a = await vincular(cliente, {"cab": cenario["cab_a"]}, vinculado_a, ["leitura"])
    vinculo_b = await vincular(cliente, {"cab": cenario["cab_b"]}, vinculado_b, ["leitura"])
    return {"cab_v": vinculo_a["cab"], "cab_z": vinculo_b["cab"]}


class TestInventario:
    def test_toda_rota_de_arquivo_tem_caso_aqui_ou_e_geracao(self) -> None:
        decididas = DOWNLOADS | _GERACAO | _DOCUMENTACAO_PUBLICA | _POR_SOLICITANTE
        assert _rotas_de_arquivo() == decididas, (
            "rota de arquivo sem decisão de isolamento por consumidor: "
            + ", ".join(sorted(_rotas_de_arquivo() ^ decididas))
        )

    def test_todo_download_tem_ataque_no_cenario_bola(self) -> None:
        assert set(CASOS) >= DOWNLOADS | _POR_SOLICITANTE
        assert PDF_DE_XML_REAL | XML_DE_BPE | set(XSD_DO_XML_REAL) <= DOWNLOADS


class TestDownloadPorConsumidor:
    @pytest.mark.parametrize("rota", sorted(DOWNLOADS))
    async def test_outro_consumidor_e_o_vinculado_dele_nao_alcancam_o_arquivo(
        self, cliente, sessao_db, cenario, consumidores, rota: str
    ) -> None:
        caso = CASOS[rota]
        de_a, inexistente = cenario["ids"][caso.recurso]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        for quem, cab in (
            ("dono de B", cenario["cab_b"]),
            ("vinculado de B", consumidores["cab_z"]),
        ):
            alheio = await _chamar(cliente, rota, caso, de_a, cab)
            nada = await _chamar(cliente, rota, caso, inexistente, cab)
            assert alheio.status_code == nada.status_code == 404, (quem, rota, alheio.text)
            assert _normalizar(alheio.text, de_a, inexistente) == _normalizar(
                nada.text, de_a, inexistente
            ), f"{quem} em {rota}: a resposta revela que o arquivo de A existe"

        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes

    @pytest.mark.parametrize("rota", sorted(DOWNLOADS))
    async def test_vinculado_de_a_alcanca_exatamente_o_que_o_dono_de_a_alcanca(
        self, cliente, cenario, consumidores, rota: str
    ) -> None:
        caso = CASOS[rota]
        de_a, _ = cenario["ids"][caso.recurso]

        do_dono = await _chamar(cliente, rota, caso, de_a, cenario["cab_a"])
        do_vinculado = await _chamar(cliente, rota, caso, de_a, consumidores["cab_v"])

        assert do_vinculado.status_code == do_dono.status_code, (rota, do_vinculado.text)
        assert do_vinculado.status_code != 404, (
            f"{rota}: o vinculado de A deveria alcançar o arquivo de A"
        )
        assert do_vinculado.content == do_dono.content
        if rota in PDF_DE_XML_REAL:
            assert do_dono.status_code == 200, (rota, do_dono.text)
            assert do_dono.content.startswith(b"%PDF")
        if rota in XML_DE_BPE:
            assert do_dono.status_code == 200, (rota, do_dono.text)
            assert do_dono.content.lstrip().startswith(b"<")
        if rota in XSD_DO_XML_REAL:
            assert do_dono.status_code == 200, (rota, do_dono.text)
            xsd_dce.validar(do_dono.content, XSD_DO_XML_REAL[rota])


class TestExportacao:
    async def test_exportacao_em_lote_e_so_do_dono_e_so_do_tenant_dele(
        self, cliente, cenario, consumidores
    ) -> None:
        tenant_b = (await cliente.get("/v1/me", headers=cenario["cab_b"])).json()["id"]

        do_dono = await cliente.get("/v1/me/exportacao", headers=cenario["cab_a"])
        do_vinculado = await cliente.get("/v1/me/exportacao", headers=consumidores["cab_v"])

        assert do_dono.status_code == 200, do_dono.text
        assert tenant_b not in do_dono.text
        assert do_vinculado.status_code == 403, (
            "a exportação do tenant inteiro é do dono, não do vínculo"
        )
        assert do_vinculado.json()["codigo"] == "ESCOPO_INSUFICIENTE"
