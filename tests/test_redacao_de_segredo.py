"""Erro de validação de rota com segredo no corpo não ecoa o segredo (ONB-073, revisão do PR #209).

O 422 do Pydantic leva o `input` de cada erro. Em campo faltando, o `input` é o **corpo inteiro**, e o
`SecretStr` do campo vizinho não mascara esse dicionário: o segredo voltaria em claro em `detail` e `errors`.
As rotas com segredo no corpo ficam em `ROTAS_COM_SEGREDO_NO_CORPO`, e o inventário abaixo obriga toda rota
com campo `SecretStr` a estar lá. Os valores são sintéticos.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from app.main import PREFIXOS_COM_CPF_NO_CORPO, ROTAS_COM_SEGREDO_NO_CORPO, criar_app

CSRT = "SEGREDOCSRT" + uuid.uuid4().hex[:25].upper()
SENHA = "SENHAWS" + uuid.uuid4().hex.upper()
TOKEN = "TOKENWS" + uuid.uuid4().hex.upper()


def _tem_segredo(schema: Any, componentes: dict[str, Any]) -> bool:
    """`SecretStr` sai no OpenAPI como `format: password` (`writeOnly`); procura no corpo, seguindo `$ref`."""
    if isinstance(schema, list):
        return any(_tem_segredo(item, componentes) for item in schema)
    if not isinstance(schema, dict):
        return False
    if schema.get("format") == "password":
        return True
    if "$ref" in schema:
        return _tem_segredo(componentes[schema["$ref"].rsplit("/", 1)[-1]], componentes)
    return any(_tem_segredo(valor, componentes) for valor in schema.values())


def test_toda_rota_com_secretstr_no_corpo_esta_na_lista_de_redacao() -> None:
    spec = criar_app().openapi()
    componentes = spec["components"]["schemas"]
    com_segredo = {
        caminho
        for caminho, operacoes in spec["paths"].items()
        for operacao in operacoes.values()
        if _tem_segredo(operacao.get("requestBody", {}), componentes)
    }
    # O CPF do produtor rural também é `SecretStr`: a redação dele é por prefixo (a rota tem a série no caminho), e
    # `tests/test_produtor_rural_rotas.py` prova que o 422 não o devolve.
    assert com_segredo >= ROTAS_COM_SEGREDO_NO_CORPO
    por_prefixo = com_segredo - ROTAS_COM_SEGREDO_NO_CORPO
    assert por_prefixo == {"/v1/me/produtores-rurais/{serie}"}
    assert all(rota.startswith(PREFIXOS_COM_CPF_NO_CORPO) for rota in por_prefixo)
    # O handler compara o caminho exato: rota com parâmetro de caminho não casaria.
    assert not any("{" in caminho for caminho in ROTAS_COM_SEGREDO_NO_CORPO)


def _sem_eco(resposta, *segredos: str) -> None:
    assert resposta.status_code == 422, resposta.text
    for segredo in segredos:
        assert segredo not in resposta.text


CSRT_ROTA = "/v1/me/responsavel-tecnico/csrt"


@pytest.mark.parametrize(
    ("corpo", "bruto"),
    [
        ({"uf": "GO", "csrt": CSRT}, None),
        ({"id_csrt": "01", "csrt": CSRT}, None),
        ({"uf": "GO", "id_csrt": "01", "csrt": CSRT, "extra": 1}, None),
        ({"uf": "GOI", "id_csrt": "01", "csrt": CSRT}, None),
        ({"uf": "GO", "id_csrt": 1, "csrt": CSRT}, None),
        ({"uf": "GO", "id_csrt": "01", "csrt": int("9" * 20)}, None),
        (None, '{"uf": "GO", "id_csrt": "01", "csrt": "' + CSRT + '",'),
        (None, '["' + CSRT + '"]'),
    ],
    ids=[
        "falta_id_csrt",
        "falta_uf",
        "campo_extra",
        "uf_longa",
        "id_csrt_numero",
        "csrt_numero",
        "json_malformado",
        "corpo_lista",
    ],
)
async def test_422_do_csrt_nunca_ecoa_o_csrt(cliente, tenant_pronto, caplog, corpo, bruto) -> None:
    caplog.set_level(logging.DEBUG)
    cab = tenant_pronto["cabecalho"]
    if bruto is None:
        resposta = await cliente.put(CSRT_ROTA, json=corpo, headers=cab)
    else:
        resposta = await cliente.put(
            CSRT_ROTA, content=bruto, headers={**cab, "Content-Type": "application/json"}
        )
    _sem_eco(resposta, CSRT, "9" * 20)
    assert CSRT not in caplog.text
    # A redação tira só `input`/`ctx`: o cliente ainda sabe qual campo e por quê.
    assert all({"loc", "msg", "type"} <= set(erro) for erro in resposta.json()["errors"])


CPF_DA_DCE = "11144477735"


@pytest.mark.parametrize("rota", ["/v1/dce", "/v1/dce/emitir", "/v2/dce/documentos"])
@pytest.mark.parametrize(
    "corpo",
    [
        {"documento": {"emit": {"CPF": CPF_DA_DCE}}},
        {"documento": {"emit": {"CPF": CPF_DA_DCE + "0"}}, "serie": 1},
        {"documento": {"dest": {"CPF": int(CPF_DA_DCE), "extra": CPF_DA_DCE}}},
    ],
    ids=["campo_faltando", "cpf_longo", "cpf_numero"],
)
async def test_422_da_dce_nunca_ecoa_o_cpf(cliente, tenant_pronto, caplog, rota, corpo) -> None:
    """Remetente e destinatário da DC-e costumam ser pessoas físicas (ADR 0030)."""
    caplog.set_level(logging.DEBUG)
    resposta = await cliente.post(
        rota, json=corpo, headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "idem-dce-422"}
    )
    _sem_eco(resposta, CPF_DA_DCE)
    assert CPF_DA_DCE not in caplog.text
    assert all({"loc", "msg", "type"} <= set(erro) for erro in resposta.json()["errors"])


CREDENCIAL_ROTA = "/v1/credenciais-municipais"


@pytest.mark.parametrize(
    "corpo",
    [
        {"senha_ws": SENHA, "token_ws": TOKEN},
        {"codigo_ibge": "5208707", "senha_ws": SENHA * 10, "token_ws": TOKEN},
        {"codigo_ibge": "5208707", "senha_ws": SENHA, "token_ws": TOKEN * 20},
        {"codigo_ibge": "52087", "senha_ws": SENHA, "token_ws": TOKEN},
        {"codigo_ibge": "5208707", "senha_ws": 12345678901234567890, "token_ws": TOKEN},
    ],
    ids=["falta_codigo", "senha_longa", "token_longo", "codigo_curto", "senha_numero"],
)
async def test_422_da_credencial_municipal_nunca_ecoa_senha_nem_token(
    cliente, tenant_pronto, corpo
) -> None:
    resposta = await cliente.post(CREDENCIAL_ROTA, json=corpo, headers=tenant_pronto["cabecalho"])
    _sem_eco(resposta, SENHA, TOKEN, "12345678901234567890")


@pytest.mark.parametrize(
    "dados",
    [{"senha": SENHA}, {"senha": SENHA, "apelido": "x" * 101}],
    ids=["falta_arquivo_e_apelido", "apelido_longo"],
)
async def test_422_do_certificado_nunca_ecoa_a_senha(cliente, tenant_pronto, dados) -> None:
    resposta = await cliente.post(
        "/v1/me/certificados", data=dados, headers=tenant_pronto["cabecalho"]
    )
    _sem_eco(resposta, SENHA)
