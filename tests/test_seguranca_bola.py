"""BOLA/IDOR: toda rota `/v1` e `/v2` que recebe identificador de recurso tem caso de "outro tenant" (E9).

Duas travas, de naturezas diferentes:

1. **Inventário pelo roteador** (`TestInventario`): enumera as rotas reais do app com parâmetro de
   caminho (e as que recebem identificador na query) e falha se alguma não estiver classificada aqui —
   ou como dado público, ou como rota de plataforma, ou com um caso de ataque. Rota nova sem decisão de
   isolamento quebra a suíte, em vez de passar despercebida.
2. **Ataque de equivalência** (`TestAtaque`): o tenant A tem recursos reais (emissão, certificado,
   apuração, lote, laudo, credencial, NF-e, NFC-e e filas, CT-e). O tenant B — com chave de escopo
   completo, certificado ativo e endpoints configurados, para que a recusa venha do vínculo do recurso
   e não de pré-condição faltando — chama cada rota com o identificador de A e com um identificador
   que **não existe**. As duas respostas têm de ser iguais (mesmo status, mesmo corpo, a menos do
   próprio identificador): a resposta para recurso alheio não pode revelar que ele existe. E nenhuma
   linha de A pode mudar no banco por causa das chamadas de B.

Os testes por recurso que já existiam (`test_isolamento_recursos.py`, `test_nfe_eventos_transmissao.py`
etc.) continuam valendo; este módulo é a varredura que garante que nenhuma rota ficou de fora.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app.contrato_v2 import processamento
from sqlalchemy import select

from tests import seguranca_rotas
from tests.consumidor_comum import ROTAS_MULTICONSUMIDOR
from tests.nfe_comum import tenant_com_escopo
from tests.seguranca_rotas import CASOS, MODELOS_V2_LITERAIS, _chamar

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


#: Parâmetros de query que carregam identificador de recurso (além dos de caminho).
_QUERY_DE_RECURSO = frozenset({"chave", "trace_id"})
#: Parâmetro de caminho que **não** identifica recurso: `{modelo}` do `/v2` é um catálogo fixo (enum), igual
#: para todo tenant. Rota `/v2` só com `{modelo}` não tem o que isolar; as demais (`{referencia}`, `{tipo}`,
#: `{sequencia}`, `{serie}`...) têm.
_CAMINHO_DE_CATALOGO = frozenset({"modelo"})
_VERSOES = ("/v1", "/v2")


def _rotas_com_identificador() -> set[str]:
    """Rotas `/v1` e `/v2` do app **vivo** (não do `openapi.json` em disco) que recebem identificador.

    O esquema é gerado na hora a partir do roteador: rota nova aparece aqui sem ninguém lembrar de
    regenerar arquivo. `include_in_schema=False` esconderia a rota — e por isso
    `test_nenhuma_rota_v1_fora_do_esquema` trava esse atalho.
    """
    from app.main import criar_app

    encontradas: set[str] = set()
    for caminho, operacoes in criar_app().openapi()["paths"].items():
        if not caminho.startswith(_VERSOES):
            continue
        for metodo, operacao in operacoes.items():
            parametros = operacao.get("parameters") or []
            no_caminho = any(
                p["in"] == "path" and p["name"] not in _CAMINHO_DE_CATALOGO for p in parametros
            )
            na_query = any(
                p["in"] == "query" and p["name"] in _QUERY_DE_RECURSO for p in parametros
            )
            if no_caminho or na_query:
                encontradas.add(f"{metodo.upper()} {caminho}")
    return encontradas


class TestInventario:
    def test_toda_rota_com_identificador_tem_decisao_de_isolamento(self) -> None:
        classificadas = (
            set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS) | set(ROTAS_MULTICONSUMIDOR)
        )
        sem_decisao = sorted(_rotas_com_identificador() - classificadas)
        assert not sem_decisao, (
            "rota com identificador de recurso sem caso de 'outro tenant' em "
            "tests/test_seguranca_bola.py: " + ", ".join(sem_decisao)
        )

    def test_nenhuma_classificacao_aponta_para_rota_que_nao_existe(self) -> None:
        classificadas = (
            set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS) | set(ROTAS_MULTICONSUMIDOR)
        )
        orfas = sorted(classificadas - _rotas_com_identificador())
        assert not orfas, "classificação sem rota (removida ou renomeada?): " + ", ".join(orfas)

    def test_inventario_enxerga_as_rotas_v2(self) -> None:
        """O filtro de coleta pegava só `/v1`: rota `/v2` com referência ficava fora da varredura."""
        rotas = _rotas_com_identificador()
        assert "GET /v2/{modelo}/documentos/{referencia}" in rotas
        assert "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml" in rotas
        # `{modelo}` sozinho é catálogo, não recurso: a emissão não entra no inventário.
        assert "POST /v2/{modelo}/documentos" not in rotas

    def test_nenhuma_rota_v1_fora_do_esquema(self) -> None:
        """`include_in_schema=False` em rota `/v1` ou `/v2` tiraria a rota do inventário acima."""
        import pathlib

        raiz = pathlib.Path(__file__).resolve().parent.parent / "app" / "api"
        escondidas = [
            str(arquivo.relative_to(raiz))
            for arquivo in raiz.rglob("*.py")
            if "include_in_schema=False" in arquivo.read_text(encoding="utf-8")
        ]
        # A única responde 404 a tudo, e não traz recurso nenhum (`tests/test_chave_servico.py`).
        assert escondidas == ["porta_do_servico.py"], (
            "rota de API fora do esquema escapa do inventário: " + ", ".join(escondidas)
        )

    def test_as_classes_sao_disjuntas(self) -> None:
        assert not (set(ROTAS_PUBLICAS) & set(ROTAS_ADMIN))
        assert not (set(ROTAS_PUBLICAS) & set(CASOS))
        assert not (set(ROTAS_ADMIN) & set(CASOS))
        # Rota multiconsumidor (consumidor contra consumidor) é atacada em `test_consumidores_isolamento.py`.
        assert not (
            set(ROTAS_MULTICONSUMIDOR) & (set(ROTAS_PUBLICAS) | set(ROTAS_ADMIN) | set(CASOS))
        )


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
#: `criado_em`/`atualizado_em`: instante da gravação do próprio B (PUT no espaço dele), não do recurso de A.
_VOLATEIS = frozenset(
    {
        "instance",
        "request_id",
        "trace_id",
        "correlation_id",
        "timestamp",
        "criado_em",
        "atualizado_em",
    }
)


def _normalizar(texto: str, *identificadores: str) -> Any:
    for ident in identificadores:
        texto = texto.replace(ident, "<ID>")
    try:
        corpo = json.loads(texto)
    except ValueError:
        return re.sub(r"\s+", " ", texto)

    def limpar(valor: Any) -> Any:
        if isinstance(valor, dict):
            return {k: limpar(v) for k, v in valor.items() if k not in _VOLATEIS}
        if isinstance(valor, list):
            return [limpar(v) for v in valor]
        return valor

    return limpar(corpo)


class TestAtaque:
    @pytest.mark.parametrize("rota", sorted(CASOS))
    async def test_outro_tenant_recebe_o_mesmo_que_recurso_inexistente(
        self, cliente, sessao_db, cenario, rota: str
    ) -> None:
        # ONB-071: tenant B não lê, não consulta nem baixa o que é do A, rota a rota (inclusive `/v2`).
        caso = CASOS[rota]
        de_a, inexistente = cenario["ids"][caso.recurso]
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])

        alheio = await _chamar(cliente, rota, caso, de_a, cenario["cab_b"])
        nada = await _chamar(cliente, rota, caso, inexistente, cenario["cab_b"])

        assert alheio.status_code == nada.status_code, (
            f"{rota}: recurso de A deu {alheio.status_code}, inexistente deu {nada.status_code} "
            f"— a diferença revela que o recurso existe\nA: {alheio.text}\nnada: {nada.text}"
        )
        assert _normalizar(alheio.text, de_a, inexistente) == _normalizar(
            nada.text, de_a, inexistente
        ), f"{rota}: corpo difere entre recurso de A e inexistente"
        if caso.espera_404:
            assert alheio.status_code == 404, f"{rota}: {alheio.status_code} {alheio.text}"
        else:
            # Erro mapeado (504 de autorizador, por exemplo) é aceitável; exceção não tratada, não.
            assert alheio.status_code != 500, f"{rota}: {alheio.status_code} {alheio.text}"

        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes, (
            f"{rota}: chamada do tenant B alterou dado do tenant A"
        )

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
