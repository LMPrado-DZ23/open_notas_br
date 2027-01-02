"""A impressão de um pedido já gravado não muda: hash congelado de cada rota de emissão e de evento, `/v1` e `/v2`.

A repetição de uma referência compara o corpo com o hash gravado na primeira vez. Campo novo no contrato que entre nesse hash
quando ausente faz o reenvio idêntico responder `409 IDEMPOTENCIA_CONFLITO`. `fixtures/idempotencia_corpos.json` traz, por rota e
modelo, corpos reais e o hash que o commit 0edb9caf gravava para cada um; eles passam aqui pela rota de verdade, até a linha
que calcula o hash.

- Rota ou modelo novo com idempotência entra no inventário sozinho (sai do OpenAPI) e reprova até ter corpo mínimo e completo.
- Rota ou grupo que nasceu depois de 0edb9caf leva o hash do lote em que nasceu: antes dele, nenhum pedido assim era gravado.
- O valor congelado não se atualiza para o teste passar: se ele mudou, a referência já gravada pelo cliente deixou de valer.
- Fora: evento e consulta da `/v1`, que não têm chave de idempotência; `/v1/lotes` e `/v1/integracoes`, que comparam as
  colunas da fatura, sem hash do corpo (`conferir_campos`).
"""

from __future__ import annotations

import json
import sys
import types
import uuid
from functools import cache
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from app.api.admin_operador import Operador, exigir_operador_ou_servico
from app.api.deps import registrar_tenant_autenticado, tenant_atual
from app.api.v1 import consumidores
from app.api.v1.integra_contador import _Contexto
from app.api.v2.documentos import _modelo_com_motor
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.pedido import hash_canonico
from app.core import idempotencia_corpo
from app.core.catalogo_erros import ErroDeCliente
from app.core.idempotencia_corpo import sem_nulos
from app.db.models.enums import TipoDocumento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.main import criar_app
from fastapi import HTTPException, Request
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, TypeAdapter

from tests.test_entrada_inventario import _corpos, _percorrer

ARQUIVO = Path(__file__).parent / "fixtures" / "idempotencia_corpos.json"
#: O hash foi calculado: a rota para aqui, antes de gravar ou enviar.
CALCULADO = 418
#: Rotas da `/v1` que guardam o corpo inteiro na fatura e comparam sem os nulos, em vez de guardar o hash.
COMPARAM_O_CORPO = {
    "/v1/emissoes",
    "/v1/emissoes/{invoice_id}/substituicao",
    "/v1/nfse/lotes-rps",
}

#: Papel de treino: recebe o corpo da emissão, com a `referencia`, e não grava nada que uma repetição pudesse achar.
NAO_GRAVAM = {"/v2/{modelo}/previa"}


@cache
def aplicacao() -> Any:
    return criar_app()


def _tem_chave(operacao: dict[str, Any], esquemas: dict[str, Any]) -> bool:
    """`Idempotency-Key` no cabeçalho, ou `idempotencia`/`referencia` no corpo (evento e inutilização da `/v2`)."""
    if any(p["name"] == "Idempotency-Key" for p in operacao.get("parameters", ())):
        return True
    corpo = operacao.get("requestBody", {}).get("content", {}).get("application/json", {})
    nome = corpo.get("schema", {}).get("$ref", "").rsplit("/", 1)[-1]
    return bool(
        {"idempotencia", "referencia"} & esquemas.get(nome, {}).get("properties", {}).keys()
    )


def _com_motor(modelo: ModeloV2) -> bool:
    try:
        _modelo_com_motor(modelo)
    except ErroDeCliente:
        return False
    return True


@cache
def rotas_com_idempotencia() -> dict[str, str]:
    """As rotas que guardam a impressão do corpo e o endereço delas no contrato; `{modelo}` vira uma por modelo atendido."""
    contrato = aplicacao().openapi()
    esquemas = contrato["components"]["schemas"]
    return {
        endereco.replace("{modelo}", str(modelo)): endereco
        for endereco, metodos in contrato["paths"].items()
        if "post" in metodos
        and endereco not in NAO_GRAVAM
        and _tem_chave(metodos["post"], esquemas)
        for modelo in (filter(_com_motor, ModeloV2) if "{modelo}" in endereco else ("",))
    }


@cache
def congelados() -> dict[str, dict[str, Any]]:
    """Por rota: `corpos` (com o hash de cada um), `nulos` (campo ausente entra no hash como nulo) e `grupos_sem_corpo`."""
    linhas: dict[str, dict[str, Any]] = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return linhas


def caminho(rota: str) -> str:
    """O endereço com os parâmetros preenchidos por valores fixos: em alguns pedidos eles entram no hash."""
    return (
        rota.replace("{referencia}", "a" * 32)
        .replace("{invoice_id}", str(uuid.UUID(int=1)))
        .replace("{consumidor_id}", str(uuid.UUID(int=1)))
        .replace("{chave}", "43261211222333000181550010000000421234567890")
    )


class _Espiao:
    """Troca, em todo módulo do `app`, a função que dá a impressão: guarda o valor e interrompe a rota."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, corpo_inteiro: bool) -> None:
        self.valor: str | None = None
        self.nulos = False
        self.vistos = 0
        trocas = (
            {sem_nulos: self._sem_nulos}
            if corpo_inteiro
            else {
                hash_canonico: self._parar(hash_canonico),
                idempotencia_corpo.impressao: self._parar(idempotencia_corpo.impressao),
            }
        )
        for nome, modulo in list(sys.modules.items()):
            if not nome.startswith("app.") or (corpo_inteiro and modulo is idempotencia_corpo):
                continue
            for original, dublê in trocas.items():
                if modulo.__dict__.get(original.__name__) is original:
                    monkeypatch.setattr(modulo, original.__name__, dublê)

    def _parar(self, original: Any) -> Any:
        def dublê(*args: Any, **kwargs: Any) -> None:
            self.valor = str(original(*args, **kwargs))
            self.nulos = original is hash_canonico and args[0] != sem_nulos(args[0])
            raise HTTPException(CALCULADO)

        return dublê

    def _sem_nulos(self, valor: Any) -> Any:
        """O primeiro corpo é o guardado; o segundo, o do pedido."""
        limpo = sem_nulos(valor)
        self.vistos += 1
        if self.vistos == 2:
            self.valor = hash_canonico(limpo)
            raise HTTPException(CALCULADO)
        return limpo


@pytest.fixture
async def http(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A aplicação sem banco: o tenant é fixo, a trava passa e toda busca acha um registro."""
    achado = types.SimpleNamespace(
        id=uuid.UUID(int=2),
        ambiente="homologacao",
        payload={},
        hash_pedido="",
        tipo_documento=TipoDocumento.NFSE,
    )
    sessao = AsyncMock()
    sessao.scalar.return_value = achado
    for nome, modulo in list(sys.modules.items()):
        for busca in ("travar", "registro_obrigatorio", "_linha", "_buscar_por_idempotencia"):
            if nome.startswith(("app.api.", "app.dfe_servicos.")) and busca in modulo.__dict__:
                monkeypatch.setattr(modulo, busca, AsyncMock(return_value=achado))
    monkeypatch.setattr("app.api.v2.recebidos_eventos._definicao_do_pedido", lambda *_: None)
    monkeypatch.setattr("app.api.v2.recebidos_eventos._slug", lambda *_: "nfe")
    monkeypatch.setattr(_Contexto, "chamada", AsyncMock())
    tenant = Tenant(id=uuid.UUID(int=3), api_key_escopos=["emissao", "producao"])

    def autenticado(request: Request) -> Tenant:
        registrar_tenant_autenticado(request, tenant)
        return tenant

    app = aplicacao()
    monkeypatch.setattr(
        app,
        "dependency_overrides",
        {
            tenant_atual: autenticado,
            get_session: lambda: sessao,
            exigir_operador_ou_servico: lambda: Operador("operador", "operador"),
            consumidores._tenants: lambda: types.SimpleNamespace(
                consumidor=achado, credencial=achado
            ),
            consumidores.reconferencia_do_consumidor: lambda: AsyncMock(),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as cliente:
        yield cliente


async def passar(http: AsyncClient, monkeypatch: Any, rota: str, corpo: Any) -> _Espiao:
    """Manda o corpo pela rota até a linha do hash."""
    espiao = _Espiao(monkeypatch, corpo_inteiro=rota in COMPARAM_O_CORPO)
    chave = corpo.get("referencia") or "chave-de-idempotencia"
    resposta = await http.post(caminho(rota), json=corpo, headers={"Idempotency-Key": chave})
    assert resposta.status_code == CALCULADO, f"{rota} não chegou ao hash: {resposta.text}"
    return espiao


# ------------------------------------------------------------------------------- grupos do corpo


@cache
def tipo_do_corpo(rota: str) -> Any:
    endereco = rotas_com_idempotencia()[rota]
    achada = next(
        r
        for r in iter_route_contexts(aplicacao().routes)
        if r.path == endereco and "POST" in (r.methods or ())
    )
    return next(_corpos(achada.dependant)).field_info.annotation


def classes_do_contrato(rota: str) -> set[type[BaseModel]]:
    modelos: set[type[BaseModel]] = set()
    _percorrer(tipo_do_corpo(rota), rota, modelos, set())
    return modelos


def entram_ausentes(classe: type[BaseModel], *, nulos: bool) -> list[str]:
    """Os campos que vão ao hash sem o cliente os mandar: os que têm padrão e, onde o nulo entra, os opcionais."""
    return sorted(
        nome
        for nome, campo in classe.model_fields.items()
        if not campo.is_required()
        and (nulos or campo.get_default(call_default_factory=True) is not None)
    )


def classes_do_corpo(rota: str, corpo: Any) -> set[type[BaseModel]]:
    achadas: set[type[BaseModel]] = set()

    def andar(valor: Any) -> None:
        if isinstance(valor, BaseModel):
            achadas.add(type(valor))
            for nome in type(valor).model_fields:
                andar(getattr(valor, nome))
        elif isinstance(valor, list | tuple):
            for interno in valor:
                andar(interno)
        elif isinstance(valor, dict):
            for interno in valor.values():
                andar(interno)

    andar(TypeAdapter(tipo_do_corpo(rota)).validate_python(corpo))
    return achadas


def grupos_sem_corpo(rota: str, corpos: list[Any], *, nulos: bool) -> dict[str, list[str]]:
    """Os grupos que nenhum corpo congelado traz, com os campos que vão ao hash sem ser mandados."""
    trazidos = set().union(*(classes_do_corpo(rota, corpo) for corpo in corpos))
    return {
        classe.__name__: entram_ausentes(classe, nulos=nulos)
        for classe in sorted(classes_do_contrato(rota) - trazidos, key=lambda c: c.__name__)
    }


# ------------------------------------------------------------------------------------------- testes


def test_toda_rota_com_idempotencia_tem_corpo_minimo_e_completo_congelado() -> None:
    linhas = congelados()
    assert set(linhas) == set(rotas_com_idempotencia())
    for rota, linha in linhas.items():
        assert len(linha["corpos"]) >= 2, f"{rota}: faltam o corpo mínimo e o completo"


@pytest.mark.parametrize(
    ("rota", "indice"),
    [
        (rota, i)
        for rota, linha in sorted(congelados().items())
        for i in range(len(linha["corpos"]))
    ],
)
async def test_hash_do_pedido_gravado_na_base_nao_muda(
    http: AsyncClient, monkeypatch: pytest.MonkeyPatch, rota: str, indice: int
) -> None:
    gravado = congelados()[rota]["corpos"][indice]
    assert (await passar(http, monkeypatch, rota, gravado["corpo"])).valor == gravado["hash"]


@pytest.mark.parametrize(
    "rota", sorted(rota for rota, linha in congelados().items() if "grupos_sem_corpo" in linha)
)
def test_grupo_que_nenhum_corpo_traz_nao_ganha_campo_que_entre_no_hash(rota: str) -> None:
    """O hash congelado só acusa campo novo de grupo que algum corpo traz. Nos outros grupos, a lista dos campos é a de
    0edb9caf: campo novo reprova até um corpo congelado trazer o grupo. A impressão da `/v1` fica de fora, porque
    descarta o que não veio (`exclude_defaults`)."""
    linha = congelados()[rota]
    corpos = [c["corpo"] for c in linha["corpos"]]
    for grupo, campos in grupos_sem_corpo(rota, corpos, nulos=linha["nulos"]).items():
        # Grupo que não existia chega por um campo do grupo que o contém, e é esse campo que a trava vê.
        congelada = linha["grupos_sem_corpo"].get(grupo, campos)
        assert set(campos) <= set(congelada), f"{rota}: campo novo em {grupo} entra no hash"
