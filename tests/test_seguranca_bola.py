"""BOLA/IDOR: toda rota `/v1` e `/v2` que recebe identificador de recurso tem caso de "outro tenant" (E9).

Duas travas, de naturezas diferentes:

1. **Inventário pelo roteador** (`TestInventario`): percorre o que o app serve e falha se faltar decisão de isolamento.
   Toda rota tem classe (pública, plataforma, consumidor ou empresa), igual à que as credenciais dela mostram; todo campo
   que pode identificar recurso, no caminho, na query, no cabeçalho ou no corpo, é recurso com caso de ataque ou dado com
   motivo (`tests/seguranca_inventario.py`). `TestTrava` confere a própria trava.
2. **Ataque de equivalência** (`TestAtaque`): o tenant A tem recursos reais (emissão, certificado,
   apuração, lote, laudo, credencial, NF-e, NFC-e e filas, CT-e). O tenant B — com chave de escopo
   completo, certificado ativo e endpoints configurados, para que a recusa venha do vínculo do recurso
   e não de pré-condição faltando — chama cada rota com o identificador de A e com um identificador
   que **não existe**. As duas respostas têm de ser iguais (status, corpo e cabeçalhos, a menos do
   próprio identificador): a resposta para recurso alheio não pode revelar que ele existe. E nenhuma
   linha de A pode mudar no banco por causa das chamadas de B.

Os testes por recurso que já existiam (`test_isolamento_recursos.py`, `test_nfe_eventos_transmissao.py`
etc.) continuam valendo; este módulo é a varredura que garante que nenhuma rota ficou de fora.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.api.deps import tenant_atual
from app.api.porta_do_servico import ROTAS_ABERTAS
from app.contrato_v2 import processamento
from app.core.rede_real import RedeRealBloqueada
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeDocumento
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import TenantFiscalConfig
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.main import criar_app
from app.nfse.schemas import EmissaoIn
from fastapi import Cookie, Depends, FastAPI, Header, Request, WebSocket
from pydantic import BaseModel
from pypdf import PdfReader
from sqlalchemy import select

from tests import seguranca_inventario as inventario
from tests import seguranca_rotas
from tests import seguranca_sonda as sonda
from tests.consumidor_comum import ROTAS_MULTICONSUMIDOR
from tests.contrato_v2_comum import cabecalho as cabecalho_v2
from tests.contrato_v2_nfse_comum import corpo as corpo_da_nfse
from tests.nfe_comum import tenant_com_escopo
from tests.seguranca_rotas import CASOS, MODELOS_V2_LITERAIS, _chamar, _chave, _documento
from tests.test_apuracao import COMPETENCIA, preparar
from tests.test_cancelamento_pendente import PEDIDOS as PEDIDOS_V2
from tests.test_chave_servico import PEDIDOS_POR_ID
from tests.test_contrato_v2_previa import configurar_municipio
from tests.test_contrato_v2_previa import nota as nota_da_previa
from tests.test_entrada_inventario import anotacoes_do_corpo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_lotes import csv_de
from tests.test_nfse_municipal_v2 import corpo as corpo_da_nfse_municipal
from tests.test_vendas import venda as corpo_da_venda
from tests.venda_comum import PEDIDOS as PEDIDOS_DA_VENDA

#: Fixture do cenário A/B (definida no módulo de apoio, exposta aqui para o pytest achar).
cenario = seguranca_rotas.cenario

# ---------------------------------------------------------------------------
# Classificação de cada rota com identificador
# ---------------------------------------------------------------------------

#: Identificador de dado **público ou de catálogo**: não existe "recurso de outro tenant" a proteger.
ROTAS_PUBLICAS: dict[str, str] = {
    "GET /v1/cep/{cep}": "CEP é dado público dos Correios",
    "GET /v1/municipios/{codigo_ibge}": "cadastro público de municípios",
    "GET /v1/cadastro/credenciamento/{uf}": "tabela pública de credenciamento por UF",
    "GET /v1/erros/{codigo}": "catálogo de erros do produto",
    "GET /v1/rejeicoes/{modelo}/{codigo}": "catálogo de rejeições do autorizador, tabela oficial",
    "GET /v1/cnpj/{cnpj}": "consulta pública de CNPJ",
    "GET /v1/tax/aliquotas/{ano}": "tabela legal de alíquotas",
    "GET /v1/tax/classificacoes/{codigo}": "catálogo de classificação tributária",
    "GET /v1/tabelas/ncm/{codigo}": "tabela NCM",
    "GET /v1/tabelas/nbs/{codigo}": "tabela NBS",
    "GET /v1/tabelas/cest/{codigo}": "tabela CEST",
    "GET /v1/tabelas/cclasstrib/{codigo}": "tabela de cClassTrib",
    "GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}": "tabela do Imposto Seletivo",
    "GET /v1/tabelas/imposto-seletivo/ncm/{ncm}": "tabela do Imposto Seletivo",
    "GET /v1/tabelas/cfop/{codigo}": "tabela CFOP",
    "GET /v1/tributario/codigos/{grupo}": "tabela de códigos tributários",
}

#: Operação de **plataforma**: atravessa tenants por desenho, com auth administrativa (ADR-013).
#: A recusa a chave de tenant comum é provada em `TestPlataforma` abaixo.
ROTAS_ADMIN: dict[str, str] = {
    "POST /v1/admin/dlq/{item_id}/replay": "replay de DLQ com tenant_id explícito (ADR 0001)",
    "POST /v1/admin/dlq/{item_id}/descartar": "descarte de item da DLQ com tenant_id explícito (ADR 0001)",
    "POST /v1/admin/tenants/{tenant_id}/revogar-chave": "revogação de chave pelo operador",
    "POST /v1/admin/tenants/{tenant_id}/chave": "chave nova emitida pelo operador",
    "GET /v1/admin/tenants/{tenant_id}/chaves": "chaves da empresa, sem segredo, vistas pelo operador",
    "POST /v1/admin/tenants/{tenant_id}/chaves": "chave adicional criada pelo operador",
    "DELETE /v1/admin/tenants/{tenant_id}/chaves/{chave_id}": "chave adicional revogada pelo operador",
    "PUT /v1/admin/tenants/{tenant_id}/producao": "produção do v2 habilitada pelo operador (ONB-070)",
    "PUT /v1/admin/tenants/{tenant_id}/papeis-dce": "papéis da DC-e declarados pelo operador (ONB-181)",
    "POST /v1/admin/consumidores/{consumidor_id}/credenciais": "credencial de consumidor emitida pelo operador "
    "(ADR 0015)",
    "PATCH /v1/admin/consumidores/{consumidor_id}": "suspensão e cota do consumidor definidas pelo operador "
    "(ADR 0015, 2ª fatia)",
    "POST /v1/admin/consumidores/{consumidor_id}/credenciais/substituir": "troca de todas as credenciais pelo operador; "
    "alcance da chave de serviço em tests/test_chave_servico.py",
    "POST /v1/admin/servicos/{servico_id}/chaves": "chave de serviço emitida por SUPER_ADMIN",
    "DELETE /v1/admin/servicos/{servico_id}/chaves/{chave_id}": "chave de serviço revogada por SUPER_ADMIN",
    "POST /v1/admin/servicos/{servico_id}/consumidores": "consumidores passados ao serviço por SUPER_ADMIN",
    "DELETE /v1/admin/servicos/{servico_id}/consumidores/{consumidor_id}": "consumidor tirado do serviço por SUPER_ADMIN",
}


#: Parâmetro de caminho que **não** identifica recurso: `{modelo}` do `/v2` é um catálogo fixo (enum), igual
#: para todo tenant. Rota `/v2` só com `{modelo}` não tem o que isolar; as demais (`{referencia}`, `{tipo}`,
#: `{sequencia}`, `{serie}`...) têm.
_CAMINHO_DE_CATALOGO = frozenset({"modelo"})


@pytest.fixture(scope="module")
def servidas() -> Any:
    """As rotas do app vivo, e não as do `openapi.json`: rota escondida do contrato também atende."""
    return criar_app().routes


def _rotas_com_identificador(servidas: Any) -> set[str]:
    return {
        rota.nome
        for rota in inventario.rotas(servidas)
        if inventario.identificadores(rota, _CAMINHO_DE_CATALOGO)
    }


#: Onde está o ataque de cada recurso que chega fora do caminho (`tests/seguranca_inventario.py`).
ATAQUES_FORA_DO_CAMINHO: dict[str, str] = {
    "varredura": "test_seguranca_bola::test_outro_tenant_recebe_o_mesmo_que_recurso_inexistente",
    "substitui_referencia": "test_seguranca_bola::test_substituir_a_tentativa_de_outra_empresa",
    "referencia": "test_seguranca_bola::test_a_referencia_de_outra_empresa_e_nova_para_quem_a_usa",
    "idempotencia": "test_seguranca_bola::test_a_idempotencia_de_outra_empresa_nao_devolve_o_que_e_dela",
    "cursor": "test_seguranca_bola::test_cursor_de_outra_empresa_so_pagina_o_que_e_de_quem_pede",
    "chave_da_consulta": "test_seguranca_bola::test_consulta_pela_chave_de_outra_empresa",
    "chave_substituta": "test_seguranca_bola::test_nfce_substituta_de_outra_empresa",
    "citada_no_transporte": "test_seguranca_bola::test_nota_de_outra_empresa_citada_no_transporte",
    "citada_na_nfe": "test_nfe_dfe_referenciado::test_nota_cancelada_de_outra_conta_nao_e_revelada",
    "state": "test_frete_rotas::test_state_assinado_sem_pedido_gravado_nao_vale",
    "filtro": "test_seguranca_bola::test_filtrar_pelo_cnpj_de_outra_empresa",
    "slug_do_consumidor": "test_chave_servico::test_slug_em_uso_e_a_mesma_recusa_de_quem_quer_que_seja",
    "slug": "test_consumidores::test_slug_e_unico_dentro_do_consumidor",
    "cursor_de_empresas": "test_uso_documentos::test_cursor_com_empresa_de_outro_consumidor_e_como_o_de_inexistente",
}


class TestInventario:
    def test_toda_rota_tem_classe_e_todo_campo_tem_decisao(self, servidas) -> None:
        assert inventario.sem_decisao(servidas) == [], (
            "declare em tests/seguranca_inventario.py; o que for recurso ganha caso de ataque aqui"
        )

    def test_nenhuma_decisao_sobra(self, servidas) -> None:
        assert inventario.campos_que_nao_existem(servidas) == set()
        vivas = {rota.nome for rota in inventario.rotas(servidas)}
        declaradas = (
            set(inventario.DECLARADAS) | set(inventario.LEEM_O_PEDIDO) | inventario.FORA_DO_CONTRATO
        )
        assert declaradas - vivas == set()

    def test_todo_campo_que_e_recurso_tem_o_seu_ataque(self) -> None:
        assert inventario.casos_declarados() == set(ATAQUES_FORA_DO_CAMINHO)
        for ataque in ATAQUES_FORA_DO_CAMINHO.values():
            arquivo, teste = ataque.split("::")
            fonte = Path(__file__).with_name(f"{arquivo}.py").read_text(encoding="utf-8")
            assert f"def {teste}(" in fonte, ataque

    def test_toda_rota_aberta_a_chave_de_servico_tem_o_seu_ataque(self, servidas) -> None:
        """O ataque entre serviços está em `tests/test_chave_servico.py::TestAlcance`."""
        abertas = {" ".join(rota) for rota in ROTAS_ABERTAS}
        assert abertas <= inventario.DA_PLATAFORMA
        assert abertas & _rotas_com_identificador(servidas) == set(PEDIDOS_POR_ID)

    def test_toda_rota_com_identificador_tem_decisao_de_isolamento(self, servidas) -> None:
        classificadas = (
            set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS) | set(ROTAS_MULTICONSUMIDOR)
        )
        sem_decisao = sorted(_rotas_com_identificador(servidas) - classificadas)
        assert not sem_decisao, (
            "rota com identificador de recurso sem caso de 'outro tenant' em "
            "tests/test_seguranca_bola.py: " + ", ".join(sem_decisao)
        )

    def test_nenhuma_classificacao_aponta_para_rota_que_nao_existe(self, servidas) -> None:
        classificadas = (
            set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS) | set(ROTAS_MULTICONSUMIDOR)
        )
        orfas = sorted(classificadas - _rotas_com_identificador(servidas))
        assert not orfas, "classificação sem rota (removida ou renomeada?): " + ", ".join(orfas)

    def test_inventario_enxerga_as_rotas_v2(self, servidas) -> None:
        """O filtro de coleta pegava só `/v1`: rota `/v2` com referência ficava fora da varredura."""
        rotas = _rotas_com_identificador(servidas)
        assert "GET /v2/{modelo}/documentos/{referencia}" in rotas
        assert "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml" in rotas
        # `{modelo}` sozinho é catálogo, não recurso: a emissão não entra no inventário.
        assert "POST /v2/{modelo}/documentos" not in rotas

    def test_as_classes_sao_disjuntas(self) -> None:
        assert not (set(ROTAS_PUBLICAS) & set(ROTAS_ADMIN))
        assert not (set(ROTAS_PUBLICAS) & set(CASOS))
        assert not (set(ROTAS_ADMIN) & set(CASOS))
        # Rota multiconsumidor (consumidor contra consumidor) é atacada em `test_consumidores_isolamento.py`.
        assert not (
            set(ROTAS_MULTICONSUMIDOR) & (set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS))
        )


class _Autor(BaseModel):
    invoice_id: str


class _Nota(BaseModel):
    itens: list[_Autor | None]


class TestTrava:
    """A própria trava: rota, campo ou tipo sem declaração é acusado."""

    @staticmethod
    def _acusadas(montar: Callable[[FastAPI], object]) -> list[str]:
        app = FastAPI(openapi_url=None)
        montar(app)
        return inventario.sem_decisao(app.routes)

    @staticmethod
    def _rota(app: FastAPI, caminho: str, atende: Callable[..., Any], **opcoes: Any) -> None:
        app.add_api_route(caminho, atende, dependencies=[Depends(tenant_atual)], **opcoes)

    def _acusa(self, montar: Callable[[FastAPI], object], trecho: str) -> None:
        acusadas = self._acusadas(montar)
        assert any(trecho in acusada for acusada in acusadas), acusadas

    def test_identificador_no_corpo_aninhado(self) -> None:
        def atende(nota: _Nota) -> None: ...

        self._acusa(
            lambda app: self._rota(app, "/v1/nova", atende, methods=["POST"]),
            "corpo `tests.test_seguranca_bola._Autor.invoice_id` sem decisão",
        )

    def test_identificador_em_query(self) -> None:
        def atende(referencia: str) -> None: ...

        self._acusa(
            lambda app: self._rota(app, "/v1/nova", atende), "query `referencia` sem decisão"
        )

    @pytest.mark.parametrize("onde", [Header, Cookie])
    def test_identificador_em_cabecalho_ou_cookie(self, onde) -> None:
        def atende(documento_id: str = onde()) -> None: ...

        acusadas = self._acusadas(lambda app: self._rota(app, "/v1/nova", atende))
        assert any(re.search("cabeçalho `documento.id` sem decisão", a) for a in acusadas), acusadas

    def test_rota_sem_credencial(self) -> None:
        self._acusa(
            lambda app: app.add_api_route("/v1/notas/{chave}", lambda chave: None),
            "GET /v1/notas/{chave}: rota sem classe declarada (mostra pública)",
        )

    def test_rota_declarada_que_perdeu_a_credencial(self) -> None:
        self._acusa(
            lambda app: app.add_api_route("/v1/emissoes/{invoice_id}", lambda invoice_id: None),
            "GET /v1/emissoes/{invoice_id}: declarada empresa, mostra pública",
        )

    def test_rota_escondida_do_contrato_por_variavel(self) -> None:
        escondida = bool(0)
        self._acusa(
            lambda app: self._rota(app, "/v1/nova", lambda: None, include_in_schema=escondida),
            "GET /v1/nova: fora do OpenAPI sem declaração",
        )

    def test_rota_sem_metodo_declarado(self) -> None:
        def montar(app: FastAPI) -> None:
            self._rota(app, "/v1/nova", lambda: None, include_in_schema=False)
            app.router.routes[-1].methods = set()

        self._acusa(montar, "* /v1/nova: rota sem classe declarada (mostra empresa)")
        self._acusa(montar, "* /v1/nova: fora do OpenAPI sem declaração")

    def test_sub_aplicacao_montada(self) -> None:
        def montar(app: FastAPI) -> None:
            interna = FastAPI(openapi_url=None)
            self._rota(interna, "/notas/{chave}", lambda chave: None)
            app.mount("/anexo", interna)

        self._acusa(montar, "GET /anexo/notas/{chave}: rota sem classe declarada (mostra empresa)")

    def test_caminho_fora_das_versoes(self) -> None:
        self._acusa(
            lambda app: self._rota(app, "/interno/notas/{chave}", lambda chave: None),
            "GET /interno/notas/{chave}: rota sem classe declarada",
        )

    def test_leitura_direta_do_pedido(self) -> None:
        def atende(request: Request) -> None: ...

        self._acusa(lambda app: self._rota(app, "/v1/nova", atende), "lê o `Request` sem declarar")

    def test_a_decisao_de_uma_rota_nao_vale_para_outra(self) -> None:
        """`documento` e o modelo `EmissaoIn` têm decisão onde já são usados; na rota nova, pedem outra."""

        def por_query(documento: str) -> None: ...

        def por_corpo(pedido: EmissaoIn) -> None: ...

        def montar(app: FastAPI) -> None:
            self._rota(app, "/v1/notas", por_query)
            self._rota(app, "/v1/notas/consulta", por_corpo, methods=["POST"])

        assert inventario.QUERY["GET /v1/cadastro/credenciamento/{uf}"]["documento"] == "pessoa"
        self._acusa(montar, "GET /v1/notas: query `documento` sem decisão")
        self._acusa(
            montar,
            "POST /v1/notas/consulta: corpo `nfse.schemas.EmissaoIn.tomador_documento` sem decisão",
        )

    def test_uuid_nao_se_dispensa_do_ataque(self, monkeypatch) -> None:
        def atende(nota: uuid.UUID) -> None: ...

        def montar(app: FastAPI) -> None:
            self._rota(app, "/v1/nova", atende)

        monkeypatch.setitem(inventario.QUERY, "GET /v1/nova", {"nota": "pessoa"})
        self._acusa(montar, "query `nota` sem decisão")
        monkeypatch.setitem(inventario.QUERY, "GET /v1/nova", {"nota": "recurso: varredura"})
        assert not any("`nota`" in acusada for acusada in self._acusadas(montar))

    async def test_declarar_errado_aparece_no_banco(self, sessao_db, monkeypatch) -> None:
        """A consulta por documento que dispensa a empresa é acusada, tenha o campo a decisão que tiver; a que só acha linha
        da empresa é acusada se a decisão disser que o campo não escolhe nada."""
        rota, pedido = "POST /v1/notas/consulta", {"json": {"documento": "52998224725"}}
        por_documento = select(Invoice.id).where(
            Invoice.tomador_documento == pedido["json"]["documento"]
        )
        monkeypatch.setitem(inventario.CORPO, rota, {"Busca": {"documento": "pessoa"}})
        with sonda.ouvindo() as escuta:
            await sessao_db.execute(por_documento)
        assert len(escuta.sem_empresa(pedido)) == 1

        with sonda.ouvindo() as escuta:
            await sessao_db.execute(por_documento.where(Invoice.tenant_id == uuid.uuid4()))
        assert escuta.sem_empresa(pedido) == set()
        assert _mal_declarados(rota, escuta, pedido) == {
            "documento: escolhe linha da empresa, e a decisão diz pessoa"
        }
        monkeypatch.setitem(inventario.CORPO, rota, {"Busca": {"documento": "recurso: filtro"}})
        assert _mal_declarados(rota, escuta, pedido) == set()
        assert (rota, "documento") in inventario.do_caso("filtro") - set(FILTROS)

    def test_tipo_de_rota_desconhecido_e_erro(self) -> None:
        async def atende(websocket: WebSocket) -> None: ...

        with pytest.raises(TypeError, match="/v1/ao-vivo"):
            self._acusadas(lambda app: app.add_api_websocket_route("/v1/ao-vivo", atende))


# ---------------------------------------------------------------------------
# Cenário: A com recursos reais, B pronto para atacar
# ---------------------------------------------------------------------------


async def _foto_de_a(sessao_db, tenant_id: uuid.UUID) -> dict[str, list[str]]:
    """Todas as linhas do tenant A, em todas as tabelas com `tenant_id`, mais a linha do tenant."""
    from app.db.base import Base

    foto: dict[str, list[str]] = {}
    sessao_db.expire_all()
    for tabela in Base.metadata.sorted_tables:
        if "tenant_id" in tabela.c:
            filtro = tabela.c.tenant_id == tenant_id
        elif tabela.name == "tenants":
            filtro = tabela.c.id == tenant_id
        else:
            continue
        linhas = (await sessao_db.execute(select(tabela).where(filtro))).all()
        foto[tabela.name] = sorted(repr(tuple(linha)) for linha in linhas)
    return foto


#: Campos que mudam a cada requisição e não dizem nada sobre o recurso.
#: `criado_em`, `created_at` e afins: instante da gravação do próprio B (PUT no espaço dele), não do recurso de A.
_VOLATEIS = frozenset(
    {
        "instance",
        "request_id",
        "trace_id",
        "correlation_id",
        "timestamp",
        "criado_em",
        "atualizado_em",
        "created_at",
        "updated_at",
    }
)


def _normalizar(texto: str, *identificadores: str) -> Any:
    """O corpo com o identificador pedido trocado por `<ID>` e sem os campos voláteis."""

    def trocar(valor: str) -> str:
        for ident in identificadores:
            valor = valor.replace(ident, "<ID>")
        return valor

    def limpar(valor: Any) -> Any:
        if isinstance(valor, dict):
            return {trocar(k): limpar(v) for k, v in valor.items() if k not in _VOLATEIS}
        if isinstance(valor, list):
            return [limpar(v) for v in valor]
        if isinstance(valor, str):
            return trocar(valor)
        # Identificador numérico (o ano da alíquota): a troca no texto deixaria o JSON inválido.
        return "<ID>" if str(valor) in identificadores else valor

    try:
        return limpar(json.loads(texto))
    except ValueError:
        return re.sub(r"\s+", " ", trocar(texto))


#: Cabeçalho que é de cada resposta. O tamanho sai do corpo, já comparado sem os campos voláteis.
_CABECALHOS_VOLATEIS = frozenset({"x-request-id", "traceparent", "content-length", "date"})


def _cabecalhos(resposta: Any, *identificadores: str) -> dict[str, Any]:
    return {
        nome: _normalizar(valor, *identificadores)
        for nome, valor in resposta.headers.items()
        if nome not in _CABECALHOS_VOLATEIS
    }


def _iguais(alheio: Any, nada: Any, *identificadores: str) -> None:
    """A resposta para o recurso de A é a do que não existe: status, corpo e cabeçalhos."""
    assert alheio.status_code == nada.status_code, f"A: {alheio.text}\nnada: {nada.text}"
    assert _normalizar(alheio.text, *identificadores) == _normalizar(nada.text, *identificadores)
    assert _cabecalhos(alheio, *identificadores) == _cabecalhos(nada, *identificadores)


#: Rota sem o controle positivo no ataque, com o motivo.
SEM_CONTROLE_POSITIVO: dict[str, str] = {
    "POST /v1/transportes/cte-os/{chave}/gtv": "evento revogado: a recusa é igual para todos, antes do documento",
    "POST /v1/nfe/recibos/{recibo}": (
        "a resposta é o lote do autorizador; o dono e o estranho estão em `tests/test_nfce_recibo_integracao.py`"
    ),
    **dict.fromkeys(
        (
            "GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}",
            "GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato",
        ),
        "a pergunta é ao Serpro, com a credencial de quem chama, e não lê registro do motor; sem a credencial, que o cenário "
        "não tem, a recusa é a mesma para todos",
    ),
}


class TestAtaque:
    @pytest.mark.parametrize("rota", sorted(CASOS))
    async def test_outro_tenant_recebe_o_mesmo_que_recurso_inexistente(
        self, cliente, sessao_db, cenario, rota: str
    ) -> None:
        # ONB-071: tenant B não lê, não consulta nem baixa o que é do A, rota a rota (inclusive `/v2`).
        caso = CASOS[rota]
        de_a, inexistente = cenario["ids"][caso.recurso]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        def do_autorizador(ident: str) -> None:
            if caso.autorizador is not None:
                cenario["autorizador"].responder = partial(caso.autorizador, ident)

        do_autorizador(de_a)
        alheio = await _chamar(cliente, rota, caso, de_a, cenario["cab_b"])
        do_autorizador(inexistente)
        nada = await _chamar(cliente, rota, caso, inexistente, cenario["cab_b"])

        _iguais(alheio, nada, de_a, inexistente)
        if caso.espera_404:
            assert alheio.status_code == 404, f"{rota}: {alheio.status_code} {alheio.text}"
        else:
            # Erro mapeado (504 de autorizador, por exemplo) é aceitável; exceção não tratada, não.
            assert alheio.status_code != 500, f"{rota}: {alheio.status_code} {alheio.text}"

        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes, (
            f"{rota}: chamada do tenant B alterou dado do tenant A"
        )

        # Controle positivo: sem ele, uma rota quebrada para todos passaria como isolada.
        if rota in SEM_CONTROLE_POSITIVO:
            return
        do_autorizador(de_a)
        do_dono = await _chamar(cliente, rota, caso, de_a, cenario["cab_a"])
        assert do_dono.status_code != 500, f"{rota}: {do_dono.text}"
        if caso.efeito is not None:
            depois = await _foto_de_a(sessao_db, cenario["tenant_a"])
            assert depois[caso.efeito] != antes[caso.efeito], f"{rota}: {do_dono.text}"
        else:
            assert (do_dono.status_code, _normalizar(do_dono.text, de_a)) != (
                alheio.status_code,
                _normalizar(alheio.text, de_a),
            ), f"{rota}: o dono recebe a resposta de quem não é dono: {do_dono.text}"

    async def test_prova_estourada_e_duvida_igual_para_alheio_e_inexistente(
        self, cliente, cenario, monkeypatch
    ) -> None:
        """Sem tempo de provar, `pode_ter_sido_processada` é `true` nos dois: a dúvida não revela o recurso."""
        monkeypatch.setattr(processamento, "PRAZO_DA_PROVA_S", 0.0)
        rota = "GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml"
        de_a, inexistente = cenario["ids"][CASOS[rota].recurso]
        respostas = [
            await _chamar(cliente, rota, CASOS[rota], ident, cenario["cab_b"])
            for ident in (de_a, inexistente)
        ]
        assert [r.status_code for r in respostas] == [404, 404]
        assert [r.json()["pode_ter_sido_processada"] for r in respostas] == [True, True]
        alheio, nada = (_normalizar(r.text, de_a, inexistente) for r in respostas)
        assert alheio == nada

    async def test_contraprova_o_dono_enxerga_os_proprios_recursos(self, cliente, cenario) -> None:
        """Sem isto, um 404 geral passaria como isolamento funcionando."""
        ids = cenario["ids"]
        cab = cenario["cab_a"]
        caminhos: list[tuple[str, Callable[[str], str]]] = [
            ("invoice", lambda i: f"/v1/emissoes/{i}"),
            *(
                (f"referencia_{modelo}", lambda i, m=modelo: f"/v2/{m}/documentos/{i}")
                for modelo in MODELOS_V2_LITERAIS
            ),
            ("certificado", lambda i: f"/v1/me/certificados/{i}/usos"),
            ("apuracao", lambda i: f"/v1/apuracoes/{i}"),
            ("lote", lambda i: f"/v1/lotes/{i}"),
            ("laudo", lambda i: f"/v1/tax/audit/{i}"),
            ("aliquota_ano", lambda i: f"/v1/me/aliquotas-ibscbs/{i}"),
            ("nfce", lambda i: f"/v1/nfce/{i}/regularizacao"),
            ("nfce", lambda i: f"/v1/contingencia/{i}"),
            ("nfce", lambda i: f"/v1/nfce/{i}/cancelamento"),
            ("nfce", lambda i: f"/v1/nfce/{i}/recibo"),
            ("referencia_v2", lambda i: f"/v2/nfe/documentos/{i}"),
            ("referencia_v2", lambda i: f"/v2/nfe/documentos/{i}/eventos"),
            ("referencia_v2", lambda i: f"/v2/nfe/documentos/{i}/eventos/cancelamento/1/xml"),
            ("recebido", lambda i: f"/v2/recebidos/{i}"),
            ("recebido", lambda i: f"/v2/recebidos/{i}/xml"),
            ("exportacao", lambda i: f"/v1/exportacoes/{i}"),
            ("exportacao", lambda i: f"/v1/exportacoes/{i}/arquivo"),
            ("importacao", lambda i: f"/v2/nfse-nacional/importacoes/{i}"),
            ("importacao", lambda i: f"/v2/nfse-nacional/importacoes/{i}/linhas"),
            ("importacao", lambda i: f"/v2/nfse-nacional/importacoes/{i}/recusadas"),
        ]
        for recurso, montar in caminhos:
            resposta = await cliente.get(montar(ids[recurso][0]), headers=cab)
            assert resposta.status_code == 200, (recurso, resposta.text)
        # A lista responde 200 mesmo vazia: o que prova o dono é a nota dentro dela, e só na lista dele.
        filtro = {"chave": ids["recebido"][0]}
        do_dono = await cliente.get("/v1/nfe/dfe/recebidos", params=filtro, headers=cab)
        assert [d["chave"] for d in do_dono.json()["documentos"]] == [filtro["chave"]], do_dono.text
        alheia = await cliente.get("/v1/nfe/dfe/recebidos", params=filtro, headers=cenario["cab_b"])
        assert alheia.json()["documentos"] == [], alheia.text


#: Modelo do `/v2` → o recurso do cenário que guarda a referência de A.
_REFERENCIA_DE_A = {
    "nfe": "referencia_v2",
    "bpe-tm": "referencia_bpe_tm",
    "bpe-ta": "referencia_bpe_ta",
    **{m: f"referencia_{m}" for m in ("nfce", "bpe", "dce", "nf3e", "nfcom", "nfag", "nfgas")},
    **{m: f"referencia_{m}" for m in MODELOS_V2_LITERAIS},
}


def _pedido_v2(modelo: str, **campos: Any) -> dict[str, Any]:
    fabricas = {
        **PEDIDOS_V2,
        **PEDIDOS_DA_VENDA,
        "nfse-nacional": corpo_da_nfse,
        "nfse-municipal": corpo_da_nfse_municipal,
    }
    return {**fabricas[modelo](), **campos}


async def _emitir_v2(cliente, cab: dict[str, str], modelo: str, **campos: Any):
    corpo = _pedido_v2(modelo, **campos)
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho_v2(cab, corpo)
    )


class TestAtaqueForaDoCaminho:
    """O identificador que chega no corpo, no cabeçalho ou no cursor: o de A é, para B, o que não existe."""

    @pytest.mark.parametrize("modelo", sorted(_REFERENCIA_DE_A))
    async def test_substituir_a_tentativa_de_outra_empresa(
        self, cliente, sessao_db, cenario, modelo: str
    ) -> None:
        de_a, inexistente = cenario["ids"][_REFERENCIA_DE_A[modelo]]
        await preparar(cliente, {"api_key": cenario["cab_b"]["X-API-Key"]})
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        async def emitir(cab: dict[str, str], anterior: str):
            campos = {"ambiente": "homologacao", "substitui_referencia": anterior}
            return await _emitir_v2(cliente, cab, modelo, **campos)

        alheio, nada = [await emitir(cenario["cab_b"], r) for r in (de_a, inexistente)]
        _iguais(alheio, nada, de_a, inexistente)
        assert f"substitui_referencia {de_a} não existe" in alheio.text
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes
        assert "não existe" not in (await emitir(cenario["cab_a"], de_a)).text

    @pytest.mark.parametrize(
        "modelo", sorted(m for m in _REFERENCIA_DE_A if not m.startswith("nfse"))
    )
    async def test_a_referencia_de_outra_empresa_e_nova_para_quem_a_usa(
        self, cliente, sessao_db, cenario, modelo: str
    ) -> None:
        de_a, inexistente = cenario["ids"][_REFERENCIA_DE_A[modelo]]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])
        alheio, nada = [
            await _emitir_v2(cliente, cenario["cab_b"], modelo, referencia=r, ambiente="simulacao")
            for r in (de_a, inexistente)
        ]
        for resposta in (alheio, nada):
            assert resposta.status_code == 201, resposta.text
            assert resposta.json()["ja_existia"] is False
        assert alheio.json()["estado"] == nada.json()["estado"] == "autorizado"
        assert alheio.json()["avisos"] == nada.json()["avisos"]
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes
        do_dono = await _emitir_v2(
            cliente, cenario["cab_a"], modelo, referencia=de_a, ambiente="simulacao"
        )
        assert do_dono.status_code == 409, do_dono.text

    async def test_a_idempotencia_de_outra_empresa_nao_devolve_o_que_e_dela(
        self, cliente, sessao_db, cenario
    ) -> None:
        cab_a, cab_b = cenario["cab_a"], cenario["cab_b"]
        await preparar(cliente, {"api_key": cab_b["X-API-Key"]})
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        async def emitir(cab: dict[str, str], chave: str):
            corpo = {
                "idempotency_key": chave,
                "valor": "20.00",
                "descricao": "Outro servico",
                "competencia": COMPETENCIA,
                "data_competencia": f"{COMPETENCIA}-28",
            }
            return await cliente.post("/v1/emissoes", json=corpo, headers=cab)

        alheia, nova = await emitir(cab_b, "bola-0001"), await emitir(cab_b, "nunca-usada-01")
        assert alheia.status_code == nova.status_code == 201, alheia.text
        assert alheia.json()["invoice_id"] != cenario["ids"]["invoice"][0]
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes
        assert (await emitir(cab_a, "bola-0001")).status_code == 409
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        # O evento do `/v2`: a chave que A já usou registra, na nota de B, um evento de B.
        emitida = await _emitir_v2(cliente, cab_b, "nfe")
        evento = await cliente.post(
            f"/v2/nfe/documentos/{emitida.json()['referencia']}/eventos",
            json={
                "tipo": "cancelamento",
                "idempotencia": "evento-de-a-0001",
                "dados": {"justificativa": "Cliente desistiu da compra antes da entrega"},
            },
            headers=cab_b,
        )
        assert (evento.status_code, evento.json()["estado"]) == (201, "registrado"), evento.text
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes

    @pytest.mark.parametrize(
        ("rota", "modelo"),
        [("/v2/recebidos", DocumentoRecebido), ("/v1/nfe/documentos", FiscalDocument)],
    )
    async def test_cursor_de_outra_empresa_so_pagina_o_que_e_de_quem_pede(
        self, cliente, sessao_db, cenario, rota: str, modelo: Any
    ) -> None:
        """O cursor diz a posição, não a empresa: o de A não traz nada de A para B."""
        linha = await sessao_db.scalar(
            select(modelo).where(modelo.tenant_id == cenario["tenant_a"]).order_by(modelo.id)
        )

        def cursor(identificador: uuid.UUID) -> str:
            posicao = (
                f"{'0' * 15}:{identificador}"
                if modelo is DocumentoRecebido
                else f"2099-01-01T00:00:00+00:00|{identificador}"
            )
            return base64.urlsafe_b64encode(posicao.encode()).decode()

        de_a, inexistente = cursor(linha.id), cursor(uuid.uuid4())
        params = {"modelo": "nfe", "ambiente": "homologacao"} if rota.startswith("/v2") else {}

        async def pagina(cab: dict[str, str], posicao: str):
            return await cliente.get(rota, params={**params, "cursor": posicao}, headers=cab)

        alheio, nada = [await pagina(cenario["cab_b"], c) for c in (de_a, inexistente)]
        _iguais(alheio, nada, de_a, inexistente)
        assert (alheio.status_code, alheio.json()["itens"]) == (200, []), alheio.text
        assert (await pagina(cenario["cab_a"], de_a)).json()["itens"], (
            "a página de A tem documentos"
        )

    async def test_consulta_pela_chave_de_outra_empresa(self, cliente, sessao_db, cenario) -> None:
        """A pergunta vai ao Ambiente Nacional com o certificado de quem pede: o motor não diz que A tem a nota."""
        de_a, inexistente = cenario["ids"]["recebido"]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])
        alheio, nada = [
            await cliente.post(
                "/v1/nfe/dfe/consultar", json={"chave": chave}, headers=cenario["cab_b"]
            )
            for chave in (de_a, inexistente)
        ]
        _iguais(alheio, nada, de_a, inexistente)
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes

    async def test_nfce_substituta_de_outra_empresa(self, cliente, sessao_db, cenario) -> None:
        de_a, inexistente = cenario["ids"]["nfce"]
        propria = {"a": _chave("65", 51), "b": _chave("65", 52)}
        for quem, chave in propria.items():
            tenant = cenario[f"tenant_{quem}"]
            sessao_db.add(_documento(tenant, TipoDocumento.NFCE, chave))
        await sessao_db.commit()

        async def cancelar(quem: str, substituta: str):
            return await cliente.post(
                f"/v1/nfce/{propria[quem]}/cancelamento-substituicao",
                json={
                    "justificativa": "Cliente desistiu da compra antes da entrega",
                    "chave_substituta": substituta,
                },
                headers=cenario[f"cab_{quem}"],
            )

        alheio, nada = [await cancelar("b", c) for c in (de_a, inexistente)]
        _iguais(alheio, nada, de_a, inexistente)
        assert "5P31-10 (912)" in alheio.text
        assert "5P31-10 (912)" not in (await cancelar("a", de_a)).text

    @pytest.mark.parametrize("modelo", ["cte", "mdfe"])
    async def test_nota_de_outra_empresa_citada_no_transporte(
        self, cliente, sessao_db, cenario, modelo: str
    ) -> None:
        """A chave da carga é dado do documento: o motor não diz se a nota é de outra empresa, nem mexe nela."""
        de_a, inexistente = cenario["ids"]["nfe"]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        async def emitir(chave: str):
            corpo = _pedido_v2(modelo, ambiente="simulacao")
            if modelo == "cte":
                corpo["chaves_documentos"] = [chave]
            else:
                corpo["descargas"][0] |= {"chaves_nfe": [chave]}
            return await cliente.post(
                f"/v2/{modelo}/documentos",
                json=corpo,
                headers=cabecalho_v2(cenario["cab_b"], corpo),
            )

        alheio, nada = await emitir(de_a), await emitir(inexistente)
        assert alheio.status_code == nada.status_code == 201, alheio.text
        assert alheio.json()["estado"] == nada.json()["estado"] == "autorizado"
        assert alheio.json()["avisos"] == nada.json()["avisos"]
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes


_PREVIAS = ("nfe", "nfce", "nfse-nacional", "cte", "cteos", "cte-simplificado", "mdfe")


class TestPapelDeTreino:
    """A prévia recebe os mesmos campos da emissão e não olha registro nenhum por eles: o de A é o que não existe."""

    @pytest.mark.parametrize(
        ("modelo", "campo"),
        [
            *((m, c) for m in _PREVIAS for c in ("referencia", "substitui_referencia")),
            ("cte", "citada"),
            ("mdfe", "citada"),
        ],
    )
    async def test_o_que_e_de_outra_empresa_sai_como_o_que_nao_existe(
        self, cliente, sessao_db, cenario, modelo: str, campo: str
    ) -> None:
        de_a, inexistente = cenario["ids"]["nfe" if campo == "citada" else _REFERENCIA_DE_A[modelo]]
        if modelo == "nfse-nacional":
            # O corpo da NFS-e declara o regime: a configuração de B tem de ser a mesma, e o papel pede o endereço.
            await configurar_municipio(
                cliente, cenario["cab_b"], simples_nacional=False, regime_tributario=3
            )
        else:
            await preparar(cliente, {"api_key": cenario["cab_b"]["X-API-Key"]})
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        async def pedir(valor: str):
            corpo = (
                nota_da_previa(ambiente="homologacao")
                if modelo == "nfse-nacional"
                else _pedido_v2(modelo, ambiente="homologacao")
            )
            if campo != "citada":
                corpo[campo] = valor
            elif modelo == "cte":
                corpo["chaves_documentos"] = [valor]
            else:
                corpo["descargas"][0] |= {"chaves_nfe": [valor]}
            resposta = await cliente.post(
                f"/v2/{modelo}/previa", json=corpo, headers=cenario["cab_b"]
            )
            if resposta.status_code != 200:
                return resposta.status_code, _normalizar(resposta.text, de_a, inexistente)
            # Só os números mudam de um desenho para o outro (hora e chave do exemplo).
            texto = "".join(p.extract_text() for p in PdfReader(BytesIO(resposta.content)).pages)
            return resposta.status_code, re.sub(r"[0-9]+", "#", texto)

        alheio, nada = await pedir(de_a), await pedir(inexistente)
        assert alheio == nada and alheio[0] == 200, alheio
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes


#: Da empresa A e de mais ninguém: uma filial da base do certificado de teste e um CNPJ de outra base. Ao lado, o par que nenhuma
#: empresa usa.
_FILIAL = ("11222333000262", "11222333000343")
_OUTRA_BASE = ("11444777000161", "99888777000100")


@dataclass(frozen=True, slots=True)
class Filtro:
    """O pedido que leva o CNPJ, de A ou de ninguém, no campo atacado."""

    cnpjs: tuple[str, str] = _FILIAL
    params: dict[str, str] = field(default_factory=dict)
    json: dict[str, Any] | None = None
    fixos: dict[str, str] = field(default_factory=dict)
    #: A resposta do dono também é igual para os dois CNPJs: por quê.
    sem_controle: str | None = None


_EM_HOMOLOGACAO = {"ambiente": "homologacao"}
_DO_AUTORIZADOR = "a pergunta é ao autorizador, com o certificado de quem chama"
#: Cada (rota, campo) declarado `recurso: filtro` em `tests/seguranca_campos.json`.
FILTROS: dict[tuple[str, str], Filtro] = {
    ("GET /v1/transportes/mdfe/distribuicao/recebidos", "cnpj"): Filtro(_OUTRA_BASE),
    ("GET /v1/transportes/mdfe/nao-encerrados", "cnpj"): Filtro(
        params={"uf": "GO"}, sem_controle=_DO_AUTORIZADOR
    ),
    ("GET /v2/mdfe/nao-encerrados", "cnpj"): Filtro(
        params={"uf": "GO", **_EM_HOMOLOGACAO}, sem_controle=_DO_AUTORIZADOR
    ),
    **{
        (f"GET /v2/{modelo}/series/{{serie}}", "cnpj"): Filtro(
            _OUTRA_BASE, {**_EM_HOMOLOGACAO, "municipio": "3550308"}, fixos={"serie": "7"}
        )
        for modelo in ("nfse-nacional", "nfse-municipal")
    },
    ("GET /v2/{modelo}/series/{serie}", "cnpj"): Filtro(
        _OUTRA_BASE, _EM_HOMOLOGACAO, fixos={"modelo": "nfe", "serie": "7"}
    ),
    ("GET /v2/preflight", "cnpj"): Filtro(
        _OUTRA_BASE, {"modelo": "nfe", "uf": "GO", **_EM_HOMOLOGACAO}
    ),
    ("GET /v2/recebidos", "emitente"): Filtro(_OUTRA_BASE, {"modelo": "nfe", **_EM_HOMOLOGACAO}),
    ("GET /v2/recebidos", "interessado"): Filtro(params={"modelo": "nfe", **_EM_HOMOLOGACAO}),
    ("GET /v2/recebidos/controle", "interessado"): Filtro(
        params={"modelo": "nfe", **_EM_HOMOLOGACAO}
    ),
    ("POST /v2/recebidos/configurar", "interessado"): Filtro(json={"nsu_inicial": "5"}),
    ("POST /v2/recebidos/sincronizar", "interessado"): Filtro(json={}),
    **{
        (rota, "interessado"): Filtro(
            params=CASOS[rota].params, json=CASOS[rota].json, fixos=CASOS[rota].fixos
        )
        for rota in CASOS
        if "/v2/recebidos/{chave}" in rota
    },
}


class TestAtaquePeloFiltro:
    """O CNPJ que filtra a resposta: o que só A usa é, para B, igual ao que ninguém usa."""

    @staticmethod
    async def _dar_a_empresa_a(sessao_db, tenant_id: uuid.UUID) -> None:
        filial, outra = _FILIAL[0], _OUTRA_BASE[0]
        recebidos = await sessao_db.scalars(
            select(DocumentoRecebido).where(DocumentoRecebido.tenant_id == tenant_id)
        )
        for linha in recebidos.all():
            copia = {
                c.key: getattr(linha, c.key)
                for c in DocumentoRecebido.__table__.columns
                if c.key not in ("id", "created_at", "updated_at")
            }
            sessao_db.add(
                DocumentoRecebido(**{**copia, "cnpj": filial, "emitente_documento": outra})
            )
        sessao_db.add_all(
            [
                NumeracaoIdentidade(
                    tenant_id=tenant_id, cnpj_emitente=outra, modelo=55, serie=7, ambiente="2",
                    proximo_numero=321,
                ),
                TenantFiscalConfig(
                    tenant_id=tenant_id, municipio_ibge="3550308", cnpj_prestador=outra, serie_dps="7",
                    ambiente=AmbienteFiscal.HOMOLOGACAO, proximo_numero_dps=321,
                ),
                DistribuicaoDfeControle(
                    tenant_id=tenant_id, documento="nfe", cnpj=filial, ambiente="2",
                    ultimo_nsu="000000000000077", max_nsu="000000000000077", recebeu_da_fila=True,
                    proxima_consulta_em=datetime.now(UTC) + timedelta(hours=1), motivo_espera="consumo_indevido",
                ),
                WebserviceSefaz(
                    uf="AN", ambiente="2", modelo="55", servico=ServicoSefaz.NFE_DISTRIBUICAO, autorizador="AN",
                    url="https://homologacao.an.invalida/ws", versao_soap="1.2", versao_layout="1.01",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                ),
                DistribuicaoDfeDocumento(
                    tenant_id=tenant_id, documento="mdfe", cnpj=outra, ambiente="2",
                    nsu="000000000000077", schema="procMDFe_v3.00.xsd", chave=_chave("58", 77), xml="<mdfeProc/>",
                ),
            ]
        )  # fmt: skip
        await sessao_db.commit()

    def test_todo_filtro_declarado_tem_o_seu_ataque(self) -> None:
        assert set(FILTROS) == inventario.do_caso("filtro")

    @pytest.mark.parametrize(("rota", "campo"), sorted(FILTROS))
    async def test_filtrar_pelo_cnpj_de_outra_empresa(
        self, cliente, sessao_db, cenario, rota: str, campo: str
    ) -> None:
        filtro = FILTROS[rota, campo]
        await self._dar_a_empresa_a(sessao_db, cenario["tenant_a"])
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])
        metodo, caminho = rota.split(" ", 1)
        for nome, valor in filtro.fixos.items():
            caminho = caminho.replace(f"{{{nome}}}", valor)
        caso = CASOS.get(rota)
        if caso:
            caminho = re.sub(r"\{[^}]+\}", cenario["ids"][caso.recurso][0], caminho)
        no_corpo = campo in inventario.campos_do_corpo(rota)

        async def pedir(cab: dict[str, str], cnpj: str) -> httpx.Response:
            params, corpo = dict(filtro.params), filtro.json
            if no_corpo:
                corpo = {**(corpo or {}), campo: cnpj}
            else:
                params[campo] = cnpj
            return await cliente.request(
                metodo,
                caminho,
                params=params,
                json=corpo,
                headers={**cab, **(caso.cabecalhos if caso else {})},
            )

        de_a, de_ninguem = filtro.cnpjs
        alheio, nada = [await pedir(cenario["cab_b"], c) for c in (de_a, de_ninguem)]
        _iguais(alheio, nada, de_a, de_ninguem)
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes

        # O mesmo par muda a resposta do dono: o pedido chega de fato ao que é de A.
        dono, vazio = [await pedir(cenario["cab_a"], c) for c in (de_a, de_ninguem)]
        diferentes = (dono.status_code, _normalizar(dono.text, de_a, de_ninguem)) != (
            vazio.status_code,
            _normalizar(vazio.text, de_a, de_ninguem),
        )
        assert diferentes is (filtro.sem_controle is None), dono.text


#: A rota acaba com a credencial ou com a empresa: vai por último na sonda.
_ENCERRA = re.compile(r"^DELETE|^POST /v1/me/(?!certificados)")
#: O que vem junto com a empresa da credencial, em qualquer rota.
TABELAS_DA_CREDENCIAL = frozenset({"tenant_certificates", "tenant_fiscal_configs"})
#: A sonda não passa do começo: o pedido montado é recusado antes do banco. Ao lado, o teste que percorre a rota inteira. A
#: rota nova que parar também entra aqui.
PARA_NO_COMECO: dict[str, str] = {
    "GET /v1/admin/permissoes": "test_identidade_api",
    "GET /v1/cadastro/credenciamento/{uf}": "test_cadastro_rotas",
    "GET /v1/cnpj/{cnpj}": "test_api",
    "GET /v1/integra-contador/pgdasd/declaracoes": "test_integra_contador_regras",
    "GET /v1/rejeicoes/{modelo}/{codigo}": "test_rejeicoes",
    "GET /v1/tax/aliquotas/{ano}": "test_aliquotas_publicadas",
    "GET /v1/tributario/codigos/{grupo}": "test_tributario_rotas",
    "POST /v1/bpe": "test_bpe_rotas_v1",
    "POST /v1/bpe-ta": "test_bpe_variantes_rotas_v1",
    "POST /v1/bpe-tm": "test_bpe_variantes_rotas_v1",
    "POST /v1/dce": "test_dce_rotas_v1",
    "POST /v1/integra-contador/pgdasd/declaracoes": "test_integra_contador_regras",
    "POST /v1/integra-contador/procuradores/termo": "test_integra_contador_servicos",
    "POST /v1/integra-contador/transmissoes": "test_integra_contador_regras",
    "POST /v1/integracoes/brizu/atendimentos": "test_guia_brizu",
    "POST /v1/integracoes/dz23/vendas": "test_fatura_encerrada_repetida",
    "POST /v1/nfag": "test_nfag_rotas_v1",
    "POST /v1/nfce/gerar": "test_ambiente_fonte_unica",
    "POST /v1/nfe/dfe/consultar": "test_seguranca_bola",
    "POST /v1/nfgas": "test_nfgas_rotas_v1",
    "POST /v1/representacoes": "test_consumidores_storage",
    "POST /v1/tax/simular": "test_mcp_operacional",
    "POST /v1/tributario/regime/calcular": "test_motor_tributario_regimes",
    "POST /v1/tributario/simples/apuracao": "test_simples_apuracao_rota",
    "POST /v1/tributario/simples/previa": "test_tributario_simples_rota",
    "POST /v1/tributario/venda/calcular": "test_mcp_operacional",
    "POST /v2/nfse-nacional/previa": "test_contrato_v2_previa",
    "POST /v2/recebidos/sincronizar": "test_seguranca_bola",
    "POST /v2/{modelo}/importacoes": "test_importacao_previa",
    "POST /v2/{modelo}/previa": "test_contrato_v2_previa",
    "PUT /v1/me/integra-contador/credencial": "test_integra_contador_rotas",
    "PUT /v1/me/responsavel-tecnico": "test_responsavel_tecnico",
    "PUT /v1/me/responsavel-tecnico/csrt": "test_responsavel_tecnico",
    "PUT /v2/nfce/credenciais/csc": "test_contrato_v2_credenciais",
    "PUT /v2/transportador/credenciais": "test_onb_073_transportador",
    **dict.fromkeys(
        (
            "GET /v1/nfse/municipal/faixa",
            "GET /v1/nfse/municipal/prestadas",
            "GET /v1/nfse/municipal/tomadas",
        ),
        "test_nfse_consultas_municipais",
    ),
}


def _rotas_de_empresa(servidas: Any) -> list[inventario.Rota]:
    achadas = [
        rota
        for rota in inventario.rotas(servidas)
        if inventario.DECLARADAS.get(rota.nome) == inventario.EMPRESA
        and rota.dependant
        and rota.nome not in inventario.CREDENCIAL_DENTRO_DA_ROTA
    ]
    return sorted(achadas, key=lambda r: (bool(_ENCERRA.search(r.nome)), "chave" in r.nome))


def _pedidos(rota: inventario.Rota, ids: dict[str, tuple[str, str]]) -> list[dict[str, Any]]:
    """Os pedidos da sonda para a rota: o montado pelo modelo e, quando há, o do caso de ataque e o do contrato."""
    metodo, caminho = rota.nome.split(" ", 1)
    caso = CASOS.get(rota.nome)
    ident = ids[caso.recurso][0] if caso else ids["certificado"][0]
    for nome, valor in (caso.fixos if caso else {"modelo": "nfe"}).items():
        caminho = caminho.replace(f"{{{nome}}}", valor)
    slug = caminho.split("/")[2]
    caminho = re.sub(r"\{[^}]+\}", ident, caminho)
    proprios = (
        *(ids[m][0] for m in ("nfe", "nfce", "cte", "mdfe", "cteos")),
        ids["referencia_v2"][0],
        ids["invoice"][0],
    )
    formularios = {
        "POST /v1/lotes": ("arquivo", csv_de("sonda-lote-001,10.00,Servico,,,"), {}),
        "POST /v1/representacoes": ("arquivo", b"<x/>", {}),
        "POST /v1/me/certificados": (
            "arquivo", gerar_pfx(), {"senha": SENHA.decode(), "apelido": "sonda"},
        ),
    }  # fmt: skip
    query, corpo = {}, None
    for dependant in inventario._dependencias(rota.dependant):
        for parametro in dependant.query_params:
            # O cursor tem forma própria e caso de ataque; a largura só serve ao cupom.
            if parametro.alias not in ("cursor", "largura"):
                query[parametro.alias] = sonda.escolher(
                    parametro.alias, parametro.field_info, proprios
                )
        for parte in dependant.body_params if rota.nome not in formularios else ():
            (anotacao,) = anotacoes_do_corpo(parte)
            corpo = sonda.corpo_de(anotacao, proprios)
            assert corpo is not None or (caso and caso.json), (
                f"{rota.nome}: nenhum pedido serve; ensine a sonda"
            )
    envios: list[dict[str, Any]] = []
    if rota.nome in formularios:
        nome, conteudo, dados = formularios[rota.nome]
        envios.append({"params": query, "files": {nome: (nome, conteudo)}, "data": dados})
    else:
        envios.append({"params": query, "json": corpo})
    if caso:
        params = {**caso.params, **({caso.na_query: ident} if caso.na_query else {})}
        envio = {"params": params, "json": caso.json, "headers": caso.cabecalhos}
        envios.append({**envio, "do_caso": True})
    if rota.nome == "POST /v2/vendas":
        envios.append({"json": corpo_da_venda()})
    elif metodo == "POST" and caminho == f"/v2/{slug}/documentos":
        envios.append({"json": _pedido_v2(slug, ambiente="homologacao")})
    return [{"method": metodo, "url": caminho, **envio} for envio in envios]


_CNPJ_DO_CENARIO = "11222333000181"


def _mal_declarados(rota: str, escuta: sonda.Escuta, pedido: dict[str, Any]) -> set[str]:
    """Campo que escolheu linha de empresa e foi declarado como se não escolhesse.

    No corpo, o CNPJ da própria empresa não diz nada: a consulta pode tê-lo tirado do certificado ou do cadastro.
    """
    corpo = {
        campo for campo, valor in sonda.valores(pedido.get("json")) if valor in _CNPJ_DO_CENARIO
    }
    return {
        f"{campo}: escolhe linha da empresa, e a decisão diz {decisao}"
        for campo in escuta.escolhem(pedido) - corpo
        for decisao in inventario.decisoes(rota, campo)
        if not inventario.pode_escolher(decisao)
    }


class TestSonda:
    """O que a declaração diz de cada campo, conferido no que a rota pergunta ao banco."""

    @pytest.mark.parametrize("rota", sorted(PARA_NO_COMECO))
    def test_quem_percorre_a_rota_inteira_existe(self, rota: str) -> None:
        arquivo = Path(__file__).with_name(f"{PARA_NO_COMECO[rota]}.py")
        partes = [parte for parte in rota.split("/")[2:] if not parte.startswith("{")]
        fonte = arquivo.read_text(encoding="utf-8")
        assert [parte for parte in partes if parte not in fonte] == []

    async def test_nenhuma_rota_acha_linha_de_empresa_so_pelo_pedido(
        self, cliente, cenario, servidas
    ) -> None:
        acusadas: dict[str, set[str]] = {}
        pararam = set()
        for rota in _rotas_de_empresa(servidas):
            respostas = []
            caso = CASOS.get(rota.nome)
            for pedido in _pedidos(rota, cenario["ids"]):
                corpo = pedido.get("json")
                chave = corpo.get("referencia") if isinstance(corpo, dict) else None
                cabecalhos = {
                    **cenario["cab_a"],
                    "Idempotency-Key": chave or uuid.uuid4().hex,
                    **(pedido.pop("headers", None) or {}),
                }
                # A resposta do caso só serve ao pedido dele; para os outros, o autorizador simulado dá a de sempre.
                respondido = pedido.pop("do_caso", False) and caso and caso.autorizador
                cenario["autorizador"].responder = (
                    partial(respondido, cenario["ids"][caso.recurso][0]) if respondido else None
                )
                with sonda.ouvindo() as escuta:
                    try:
                        status = (await cliente.request(**pedido, headers=cabecalhos)).status_code
                    except RedeRealBloqueada:
                        # A rota foi até o autorizador: o pedido passou inteiro pelo banco.
                        status = 504
                respostas.append((status, escuta.lidas - TABELAS_DA_CREDENCIAL))
                levado = {k: pedido.get(k) for k in ("params", "json", "data")}
                levado["caminho"] = pedido["url"].split("/")
                if achadas := escuta.sem_empresa(levado) | _mal_declarados(
                    rota.nome, escuta, levado
                ):
                    acusadas.setdefault(rota.nome, set()).update(achadas)
            if all(status in (400, 401, 403, 422) and not lidas for status, lidas in respostas):
                pararam.add(rota.nome)
        assert acusadas == {}
        assert pararam == set(PARA_NO_COMECO)


class TestPlataforma:
    @pytest.mark.parametrize("rota", sorted(ROTAS_ADMIN))
    async def test_chave_de_tenant_nao_abre_rota_admin(self, cliente, rota: str) -> None:
        """Rota de plataforma recusa credencial de tenant: sem token admin, nada atravessa tenants."""
        tenant = await tenant_com_escopo(cliente)
        metodo, molde = rota.split(" ", 1)
        caminho = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), molde)

        resposta = await cliente.request(
            metodo, caminho, params={"tenant_id": str(uuid.uuid4())}, headers=tenant["cabecalho"]
        )

        assert resposta.status_code in (401, 403, 404), resposta.text
