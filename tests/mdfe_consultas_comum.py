"""Apoio das consultas do MDF-e ao autorizador (não encerrados e distribuição DF-e) nos testes.

- `catalogo_mdfe`: carrega `data/endpoints_mdfe_oficial.json` no banco pelo mesmo caminho do
  `scripts.importar_catalogo` (`validar_lote` + `planejar`/`aplicar`), como em produção;
- `autorizador_falso`: troca o transporte do tenant das duas rotas (`obter_transporte`) por um dublê que devolve
  a resposta combinada e guarda cada envelope enviado (URL, `action` e versão SOAP pedidas pela chamada, e o
  corpo). Nenhuma chamada sai para a rede.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app.api.v1 import transportes_mdfe_dfe as rota_dfe
from app.api.v1 import transportes_mdfe_nao_encerrados as rota_nao_enc

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_CATALOGO = RAIZ / "data" / "endpoints_mdfe_oficial.json"


def envelope(retorno: str | bytes) -> bytes:
    corpo = retorno.encode() if isinstance(retorno, str) else retorno
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + corpo
        + b"</soap:Body></soap:Envelope>"
    )


@pytest.fixture
async def catalogo_mdfe(sessao_db) -> list[dict[str, Any]]:
    from app.catalogo import aplicar_endpoints_sefaz, planejar_endpoints_sefaz, validar_lote

    linhas = json.loads(ARQUIVO_CATALOGO.read_text(encoding="utf-8"))
    validas, erros = validar_lote(linhas)
    assert erros == []
    plano = await planejar_endpoints_sefaz(sessao_db, validas)
    await aplicar_endpoints_sefaz(sessao_db, plano, dry_run=False)
    await sessao_db.commit()
    return linhas


@pytest.fixture
def autorizador_falso(app_teste):
    """Estado do dublê: `respostas` (fila; a última se repete), `erro` (exceção a levantar) e `enviados`."""
    estado: dict[str, Any] = {"respostas": [], "erro": None, "enviados": []}

    class Dublê:
        def __init__(self, acao: str = "", versao: str = "") -> None:
            self.acao = acao
            self.versao = versao

        def para_servico(self, *, soap_action: str, soap_versao: str) -> Dublê:
            return Dublê(soap_action, soap_versao)

        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"].append(
                {"url": url, "acao": self.acao, "versao": self.versao, "corpo": corpo}
            )
            if estado["erro"] is not None:
                raise estado["erro"]
            fila = estado["respostas"]
            return fila.pop(0) if len(fila) > 1 else fila[0]

    dependencias = (rota_nao_enc.obter_transporte, rota_dfe.obter_transporte)
    for dependencia in dependencias:
        app_teste.dependency_overrides[dependencia] = Dublê
    yield estado
    for dependencia in dependencias:
        app_teste.dependency_overrides.pop(dependencia, None)
