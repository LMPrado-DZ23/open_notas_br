"""Apoio dos testes da importação em lote da NFS-e do `/v2`: arquivo, envio, confirmação e o worker. Sem rede."""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

from app.core.config import Settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import hoje_em_brasilia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.session import obter_sessionmaker
from app.importacao.processamento import processar_fila
from sqlalchemy import func, select

from tests.contrato_v2_nfse_comum import CNPJ, MUNICIPIO

CPF = "11144477735"
NACIONAL = "/v2/nfse-nacional/importacoes"
MUNICIPAL = "/v2/nfse-municipal/importacoes"
EMITENTE = {
    "ambiente": "homologacao",
    "emitente_cnpj": CNPJ,
    "emitente_municipio": MUNICIPIO,
    # ME/EPP, como o cadastro de `pronto`.
    "emitente_simples": "3",
    "emitente_simples_apuracao": "1",
    "emitente_regime_especial": "0",
}


def referencia() -> str:
    return uuid.uuid4().hex


def nota(**trocas: str) -> dict[str, str]:
    return {
        "referencia": referencia(),
        "data_competencia": hoje_em_brasilia().isoformat(),
        "codigo_tributacao_nacional": "010701",
        "descricao": "Corte e barba",
        "municipio_prestacao": MUNICIPIO,
        "valor_servico": "150,50",
        "tributacao_issqn": "1",
        "retencao_issqn": "1",
        "tomador_cpf": CPF,
        "tomador_nome": "Ana Silva",
        **trocas,
    }


def arquivo(*notas: dict[str, str], separador: str = ";") -> bytes:
    nomes = list(dict.fromkeys(nome for uma in notas for nome in uma))
    saida = io.StringIO(newline="")
    escritor = csv.DictWriter(saida, nomes, delimiter=separador, restval="")
    escritor.writeheader()
    escritor.writerows(notas)
    return saida.getvalue().encode()


def cab(quem: dict[str, Any]) -> dict[str, str]:
    return quem.get("cab") or {"X-API-Key": quem["api_key"]}


async def enviar(
    cliente, quem, conteudo: bytes, *, base: str = NACIONAL, nome: str = "notas.csv", **campos: str
):
    return await cliente.post(
        base,
        files={"arquivo": (nome, conteudo, "text/csv")},
        data={**EMITENTE, **campos},
        headers=cab(quem),
    )


async def previa(cliente, quem, *notas: dict[str, str], **opcoes: str) -> dict[str, Any]:
    resposta = await enviar(cliente, quem, arquivo(*notas), **opcoes)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def confirmar(cliente, quem, uma: dict[str, Any], *, hash_previa: str | None = None):
    return await cliente.post(
        f"/v2/{uma['modelo']}/importacoes/{uma['id']}/confirmar",
        json={"hash_previa": hash_previa or uma["hash_previa"]},
        headers=cab(quem),
    )


async def confirmada(cliente, quem, *notas: dict[str, str], **opcoes: str) -> dict[str, Any]:
    uma = await previa(cliente, quem, *notas, **opcoes)
    resposta = await confirmar(cliente, quem, uma)
    assert resposta.status_code == 202, resposta.text
    return resposta.json()


async def cancelar(cliente, quem, uma: dict[str, Any]):
    return await cliente.post(
        f"/v2/{uma['modelo']}/importacoes/{uma['id']}/cancelar", headers=cab(quem)
    )


async def ler(cliente, quem, uma: dict[str, Any], resto: str = ""):
    return await cliente.get(
        f"/v2/{uma['modelo']}/importacoes/{uma['id']}{resto}", headers=cab(quem)
    )


async def linhas(cliente, quem, uma: dict[str, Any], filtro: str = "") -> list[dict[str, Any]]:
    resposta = await ler(cliente, quem, uma, f"/linhas{filtro}")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()["itens"]


async def recusadas(cliente, quem, uma: dict[str, Any]) -> list[dict[str, str]]:
    resposta = await ler(cliente, quem, uma, "/recusadas")
    assert resposta.status_code == 200, resposta.text
    return list(csv.DictReader(io.StringIO(resposta.content.decode("utf-8-sig")), delimiter=";"))


def opcoes(**campos: Any) -> Settings:
    return Settings(environment="test", nfse_adapter="mock", **campos)


async def worker(transporte: Any = None, **campos: Any) -> int:
    """Uma passada do job, com cota folgada e transporte falso."""
    cota = campos.pop("cota", None) or EmissaoCota.padrao(limite=10_000)
    orcamento = campos.pop("orcamento_s", 60.0)

    def fabrica_do_transporte(_db: Any, _tenant: Any) -> Any:
        assert transporte is not None, "a nacional não usa o transporte municipal"
        return transporte

    return await processar_fila(
        obter_sessionmaker(),
        opcoes(**campos),
        cota=cota,
        transporte=fabrica_do_transporte,
        orcamento_s=orcamento,
    )


async def contar_documentos() -> int:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(DocumentoV2)) or 0
