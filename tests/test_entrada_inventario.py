"""Inventário dos corpos de entrada: campo desconhecido é 422 com o caminho, nunca ignorado.

Percorre todo modelo alcançável pelo corpo de alguma rota (v1 e v2, com os aninhados) e reprova o que aceita campo
desconhecido, e também todo campo de conteúdo livre (`Any`, `dict`) que não esteja nomeado aqui com o motivo.
"""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Iterator
from typing import Any

import pytest
from app.api.v2.dce import _justificativa as justificativa_dce
from app.api.v2.documentos import _texto_do_evento
from app.api.v2.transportes import DOCUMENTOS
from app.bpe import ErroBPe, evento
from app.contrato_v2.calculo_fora_do_laco import ComoVeio
from app.contrato_v2.tags_base import Indisponivel, destinos
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.rtc.grupos import TribCompraGovIn
from fastapi.datastructures import UploadFile
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel

from tests import cte_comum, cteos_comum
from tests.contrato_v2_tags_comum import classes

_NAO_MONTADO = "grupo que o motor não monta: informado, é 409 CAPACIDADE_INDISPONIVEL"
_LEIAUTE = "árvore com as tags do leiaute: a conferência do leiaute recusa a tag que sobra"

#: Conteúdo livre de propósito, e quem confere os nomes no lugar do modelo.
ABERTOS = {
    "app.api.v1.bpe.EventoBPeIn.dados": "cada tipo de evento confere os seus campos (app.bpe.evento)",
    "app.api.v1.emissoes.EventoIn.campos": "o catálogo de eventos da NFS-e confere (app.nfse.eventos_tipos)",
    "app.api.v1.integra_contador.ConferenciaPrevia.anexos": "mapa idAtividade -> anexo: a chave é dado, não campo",
    "app.api.v2.documentos.EventoNfeV2In.dados": (
        "modelo próprio nos eventos com leiaute próprio; nos outros tipos, a rota confere os campos do tipo"
    ),
    "app.api.v2.documentos.EventoV2In.dados": "a rota de cada modelo confere os campos do tipo",
    "app.api.v2.recebidos_eventos.EventoRecebidoV2In.dados": "conferido pelo corpo da rota v1 do evento (conferir_dados)",
    "app.api.v2.transportes.EventoTransporteV2In.dados": "conferido pelo corpo da rota v1 do evento (conferir_dados)",
    "app.contrato_v2.grupos.IbsCbsIn.gIBSCBSMono": _LEIAUTE,
    "app.contrato_v2.grupos.IbsCbsIn.gCredPresIBSZFM": _LEIAUTE,
    "app.contrato_v2.pedido.TotalV2In.IBSCBSTot": _LEIAUTE,
    "app.contrato_v2.tributos_venda_schemas.IbsCbsDaVendaIn.gIBSCBSMono": _LEIAUTE,
    "app.contrato_v2.vendas.VendaIn.mercadoria": "validado como PedidoV2NumeradoIn (fechado) antes de gravar",
    "app.contrato_v2.vendas.VendaIn.servico": "validado como EmissaoIn (fechado) antes de gravar",
    **{
        f"app.contrato_v2.numeracao.PedidoV2NumeradoIn.{campo}": _NAO_MONTADO
        for campo in (
            "retirada", "exporta", "infRespTec", "gPagAntecipado",
            "cana", "cIndOp",
        )
    },
    **{
        f"app.contrato_v2.pedido.ItemV2In.{campo}": _NAO_MONTADO
        for campo in (
            "veicProd", "med", "arma", "rastro", "detExport", "gCred",
            "infProdNFF",
        )
    },
    # Transportes em tags: o motivo é o da marca `Indisponivel`, e test_contrato_v2_tags.py prova a recusa de cada uma.
    **{
        f"{classe.__module__}.{classe.__qualname__}.{campo}": marca.motivo
        for documento in DOCUMENTOS
        for classe in classes(documento.em_tags)
        for campo, marca in destinos(classe).items()
        if isinstance(marca, Indisponivel) and classe.model_fields[campo].annotation != TribCompraGovIn | None
    },
    "/v1/integracoes/dz23/vendas": "payload do parceiro, guardado inteiro em `origem_payload`",
    "/v1/integracoes/brizu/atendimentos": "payload do parceiro, guardado inteiro em `origem_payload`",
}  # fmt: skip


def _partes(anotacao: Any) -> Iterator[Any]:
    """A anotação aberta nas folhas: uniões, listas, `Annotated` e `type X = ...`."""
    if isinstance(anotacao, typing.TypeAliasType):
        yield from _partes(anotacao.__value__)
    elif typing.get_origin(anotacao) is typing.Annotated:
        yield from _partes(anotacao.__origin__)
    elif typing.get_origin(anotacao) is dict:
        yield anotacao
    elif typing.get_origin(anotacao) is not typing.Literal and typing.get_args(anotacao):
        for parte in typing.get_args(anotacao):
            yield from _partes(parte)
    else:
        yield anotacao


def _livre(parte: Any) -> bool:
    return (
        parte in (Any, object, dict)
        or typing.get_origin(parte) is dict
        or typing.is_typeddict(parte)
        or dataclasses.is_dataclass(parte)
    )


def _percorrer(anotacao: Any, dono: str, modelos: set[type[BaseModel]], livres: set[str]) -> None:
    for parte in _partes(anotacao):
        if isinstance(parte, type) and issubclass(parte, BaseModel):
            if parte in modelos:
                continue
            modelos.add(parte)
            for nome, campo in parte.model_fields.items():
                _percorrer(
                    campo.annotation,
                    f"{parte.__module__}.{parte.__qualname__}.{nome}",
                    modelos,
                    livres,
                )
        elif parte is not UploadFile and _livre(parte):
            livres.add(dono)


def _corpos(dependant: Any) -> Iterator[Any]:
    yield from dependant.body_params
    for sub in dependant.dependencies:
        yield from _corpos(sub)


def anotacoes_do_corpo(corpo: Any) -> list[Any]:
    """O tipo do corpo. A rota que o recebe como veio valida depois, pelo modelo que a marca `ComoVeio` nomeia."""
    marcas = [m.modelo for m in corpo.field_info.metadata if isinstance(m, ComoVeio)]
    return marcas or [corpo.field_info.annotation]


def _entradas(rotas: Any) -> tuple[set[type[BaseModel]], set[str]]:
    modelos: set[type[BaseModel]] = set()
    livres: set[str] = set()
    for rota in iter_route_contexts(rotas):
        dependant = getattr(rota, "dependant", None)
        if dependant is not None:
            for corpo in _corpos(dependant):
                for anotacao in anotacoes_do_corpo(corpo):
                    _percorrer(anotacao, rota.path, modelos, livres)
    return modelos, livres


def _que_aceitam_desconhecido(modelos: set[type[BaseModel]]) -> list[str]:
    return sorted(
        f"{m.__module__}.{m.__qualname__}"
        for m in modelos
        if m.model_config.get("extra") != "forbid"
    )


def test_nenhum_corpo_de_entrada_ignora_campo_desconhecido() -> None:
    from app.main import criar_app

    modelos, livres = _entradas(criar_app().routes)
    # Prova de que o percurso vê as rotas e os aninhados, e não um conjunto vazio.
    assert {"Icms90In", "CTeV2In", "PedidoNfeIn", "TributosDaDevolucaoIn"} <= {
        m.__name__ for m in modelos
    }
    assert _que_aceitam_desconhecido(modelos) == [], "herde de app.contrato_v2.tipos.Estrito"
    assert livres == set(ABERTOS), "campo livre novo (ou que deixou de existir): confira e nomeie"


def test_o_inventario_reprova_modelo_aninhado_aberto() -> None:
    class Aninhado(BaseModel):
        valor: int
        extra: dict[str, Any]

    class Pedido(BaseModel):
        model_config = {"extra": "forbid"}
        itens: list[Aninhado] | None = None

    modelos: set[type[BaseModel]] = set()
    livres: set[str] = set()
    _percorrer(Pedido, "/x", modelos, livres)
    assert [nome.rsplit(".", 1)[1] for nome in _que_aceitam_desconhecido(modelos)] == ["Aninhado"]
    assert [nome.rsplit(".", 1)[1] for nome in livres] == ["extra"]


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [("/v1/transportes/cte", cte_comum.pedido), ("/v1/transportes/cte-os", cteos_comum.pedido)],
)
async def test_icms_com_reducao_escrita_errada_e_422_com_o_caminho(cliente, rota, corpo) -> None:
    """`reducao_bc` no lugar de `reducao_base` sumia, e o XML saía sem a redução da base."""
    criado = await cliente.post("/v1/tenants", json={"slug": "entrada", "nome": "Entrada"})
    icms = {"grupo": "ICMS90", "base": "100.00", "aliquota": "12.00", "valor": "12.00"}
    resposta = await cliente.post(
        rota,
        json=corpo(icms={**icms, "reducao_bc": "33.33"}),
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert resposta.status_code == 422, resposta.text
    (erro,) = resposta.json()["errors"]
    assert erro["loc"] == ["body", "icms", "ICMS90", "reducao_bc"]
    assert erro["type"] == "extra_forbidden"
    assert "33.33" not in resposta.text


@pytest.mark.parametrize(
    ("tipo", "dados"),
    [
        ("cancelamento", {"justificativa": "justificativa do teste"}),
        ("nao_embarque", {"justificativa": "justificativa do teste"}),
        ("alteracao_poltrona", {"poltrona": "7"}),
        ("excesso_bagagem", {"qBagagem": "1", "vTotBag_cents": 100}),
        ("fornecimento_nao_realizado", {"vIBS_cents": 1, "vCBS_cents": 1}),
        (
            "vinculacao_pagamento",
            {
                "nPag": "1",
                "idTransacao": "abc",
                "tpMeioPgto": "17",
                "CNPJReceb": "11222333000181",
                "CNPJBasePSP": "11222333",
            },
        ),
        ("cancelamento_vinculacao", {"nProtVincPgto": "1" * 15}),
    ],
)
def test_evento_do_bpe_recusa_dado_desconhecido(tipo, dados) -> None:
    campos = evento.POR_TIPO[tipo].campos
    assert campos is not None and campos(dados)
    with pytest.raises(ErroBPe, match=r"não aceita \['ibscbs'\]") as erro:
        campos({**dados, "ibscbs": "segredo"})
    assert "segredo" not in str(erro.value)


def test_todo_evento_do_bpe_com_montador_esta_no_teste_acima() -> None:
    marca = next(m for m in test_evento_do_bpe_recusa_dado_desconhecido.pytestmark)
    assert {tipo for tipo, _ in marca.args[1]} == {t.tipo for t in evento.TIPOS if t.campos}


def test_ibscbs_do_evento_do_bpe_diz_o_campo_recusado() -> None:
    campos = evento.POR_TIPO["excesso_bagagem"].campos
    assert campos is not None
    ibscbs = {"CST": "000", "cClassTrib": "000001", "gIBSCSB": {"vBC_cents": 987654}}
    with pytest.raises(ErroBPe, match=r"`IBSCBS\.gIBSCSB`") as erro:
        campos({"qBagagem": "1", "vTotBag_cents": 100, "IBSCBS": ibscbs})
    assert "987654" not in str(erro.value)


def test_evento_v2_da_nfe_recusa_dado_desconhecido() -> None:
    texto = "justificativa do teste"
    assert _texto_do_evento("cancelamento", {"justificativa": texto}) == texto
    with pytest.raises(ErroDeCliente) as erro:
        _texto_do_evento("cancelamento", {"justificativa": texto, "chave_substituta": "segredo"})
    assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO
    assert "chave_substituta" in str(erro.value.detalhe) and "segredo" not in str(
        erro.value.detalhe
    )


def test_evento_v2_da_dce_recusa_dado_desconhecido() -> None:
    texto = "justificativa do teste"
    assert justificativa_dce({"justificativa": texto}) == texto
    with pytest.raises(ErroDeCliente) as erro:
        justificativa_dce({"justificativa": texto, "motivo": "segredo"})
    assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO
    assert "motivo" in str(erro.value.detalhe) and "segredo" not in str(erro.value.detalhe)
