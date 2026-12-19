"""Consulta ao autorizador de produção: a que não parte de um documento do tenant exige o modelo habilitado e o escopo
`producao`, como no `/v2`; a de um documento exige o escopo de emissão. Homologação não muda.

A recusa vem antes do certificado e da rede: o transporte falso registra cada chamada e nenhuma acontece.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.catalogo_erros import CodigoErro
from app.db.models.tenant import Tenant
from app.nfe.transporte import ErroTransporte

from tests.cte_comum import CHAVE
from tests.test_producao_trava import SEM_EFEITO_FISCAL
from tests.test_transporte_inventario import CONHECIDAS

#: (rota, modelo habilitável, função no inventário, pedido por `ambiente`).
SEM_DOCUMENTO = [
    ("GET /v1/nfe/status", "nfe", "nfe_emissao.status_nfe", {"uf": "GO"}),
    ("GET /v1/nfcom/status-servico", "nfcom", "nfcom.status_nfcom", {"uf": "GO"}),
    ("GET /v1/nfag/status-servico", "nfag", "nfag.status_nfag", {"uf": "GO"}),
    ("GET /v1/nfgas/status-servico", "nfgas", "nfgas.status_nfgas", {"uf": "GO"}),
    ("GET /v1/bpe/status", "bpe", "bpe.status_bpe", {"uf": "GO"}),
    ("GET /v1/dce/status", "dce", "dce.status_dce", {"uf": "GO"}),
    (
        "GET /v1/transportes/status",
        "cte",
        "transportes_status.consultar_status_transporte",
        {"uf": "GO", "documento": "cte"},
    ),
    (
        "GET /v1/transportes/status",
        "mdfe",
        "transportes_status.consultar_status_transporte",
        {"uf": "GO", "documento": "mdfe"},
    ),
    (
        "GET /v1/transportes/mdfe/nao-encerrados",
        "mdfe",
        "transportes_mdfe_nao_encerrados.consultar_nao_encerrados",
        {"uf": "GO"},
    ),
    (
        "POST /v1/transportes/mdfe/distribuicao/consultar",
        "mdfe",
        "transportes_mdfe_dfe.consultar_distribuicao",
        {"uf": "GO"},
    ),
    ("POST /v1/nfe/dfe/consultar", "nfe", "nfe_dfe.consultar_dfe", {}),
]
#: Estas rotas recebem o ambiente pelo nome; as demais, pelo `tpAmb`.
_PELO_NOME = ("nfcom", "nfag", "nfgas", "bpe", "dce")


class _Transporte:
    def __init__(self) -> None:
        self.chamadas = 0

    async def enviar(self, **_: object) -> bytes:
        self.chamadas += 1
        raise ErroTransporte("sem resposta")


@pytest.fixture
def transporte(app_teste) -> _Transporte:
    duble = _Transporte()
    for dependencia in CONHECIDAS:
        app_teste.dependency_overrides[dependencia] = lambda: duble
    return duble


async def _tenant(sessao_db, tenant_pronto, *, modelos: list[str], escopos: list[str]) -> None:
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    tenant.producao_modelos = modelos
    tenant.api_key_escopos = escopos
    await sessao_db.commit()


async def _pedir(cliente, tenant_pronto, rota: str, modelo: str, dados: dict, *, producao: bool):
    metodo, caminho = rota.split()
    pelo_nome = caminho.split("/")[2] in _PELO_NOME
    nomes = ("producao", "homologacao") if pelo_nome else ("1", "2")
    corpo = {**dados, "ambiente": nomes[0] if producao else nomes[1]}
    onde = {"json": corpo} if metodo == "POST" else {"params": corpo}
    return await cliente.request(metodo, caminho, headers=tenant_pronto["cabecalho"], **onde)


@pytest.mark.parametrize(("rota", "modelo", "funcao", "dados"), SEM_DOCUMENTO)
async def test_consulta_sem_documento_passa_pela_trava(
    cliente, tenant_pronto, sessao_db, transporte, rota, modelo, funcao, dados
) -> None:
    completos = ["leitura", "emissao", "producao"]
    await _tenant(sessao_db, tenant_pronto, modelos=[], escopos=completos)
    resposta = await _pedir(cliente, tenant_pronto, rota, modelo, dados, producao=True)
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO
    assert modelo in resposta.json()["detail"]

    await _tenant(sessao_db, tenant_pronto, modelos=[modelo], escopos=["leitura", "emissao"])
    resposta = await _pedir(cliente, tenant_pronto, rota, modelo, dados, producao=True)
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["escopo_exigido"] == "producao"

    # Com as duas chaves, e em homologação sem nenhuma, a trava sai do caminho.
    await _tenant(sessao_db, tenant_pronto, modelos=[modelo], escopos=completos)
    resposta = await _pedir(cliente, tenant_pronto, rota, modelo, dados, producao=True)
    assert resposta.status_code != 403, resposta.text
    await _tenant(sessao_db, tenant_pronto, modelos=[], escopos=["leitura", "emissao"])
    resposta = await _pedir(cliente, tenant_pronto, rota, modelo, dados, producao=False)
    assert resposta.status_code != 403, resposta.text


async def test_consulta_de_transporte_por_chave_exige_o_escopo_de_emissao(
    cliente, tenant_pronto, sessao_db, transporte
) -> None:
    async def consultar(ambiente: str):
        return await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": "cte", "chave": CHAVE, "uf": "GO", "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )

    await _tenant(sessao_db, tenant_pronto, modelos=[], escopos=["leitura"])
    recusada = await consultar("1")
    assert recusada.status_code == 403, recusada.text
    assert recusada.json()["escopo_exigido"] == "emissao"
    assert transporte.chamadas == 0
    assert (await consultar("2")).status_code == 501  # sem endpoint cadastrado: passou da trava
    await _tenant(sessao_db, tenant_pronto, modelos=[], escopos=["leitura", "emissao"])
    assert (await consultar("1")).status_code == 501


def test_toda_consulta_v1_de_status_ou_distribuicao_esta_aqui() -> None:
    """Nova rota do tipo entra no inventário da trava com este motivo, e então precisa entrar na prova acima."""
    com_trava = {nome for nome, m in SEM_EFEITO_FISCAL.items() if "habilitação e escopo" in m}
    assert com_trava == {funcao for _, _, funcao, _ in SEM_DOCUMENTO}
    soltas = {
        nome
        for nome, motivo in SEM_EFEITO_FISCAL.items()
        if motivo.startswith(("status do serviço", "distribuição")) and nome not in com_trava
    }
    # As do `/v2` passam por `exigir_ambiente`/`_exigir_producao`.
    v2 = {"operacoes.status_servico", "recebidos.sincronizar"}
    assert soltas == v2 | {f"v2.{slug}.status_servico" for slug in ("nfcom", "nfag", "nfgas")}
