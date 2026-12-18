"""O CPF enviado errado não volta na resposta nem no log: MDF-e, CT-e, NF-e e NFS-e, pela rota real.

CPF é dado pessoal, e CPF com pontuação tem 14 posições (cai no ramo do CNPJ). A mensagem de recusa diz o campo e a
regra; o valor, com ou sem máscara, não aparece em nenhum lugar do que a rota devolve nem do que o processo logou.
Complementa o inventário `tests/test_pii_em_mensagem_inventario.py`, que olha o código.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import pytest

from tests import test_fase3_emissao as _fase3
from tests import test_transporte_emissao_rota as _transporte
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_transporte_schemas import TestMDFeIn, cte

# Fixtures dos testes de emissão, reusadas daqui (o pytest as acha como atributo do módulo).
tenant = _fase3.tenant
adapter_mock = _fase3.adapter_mock
ambiente_emissao = _transporte.ambiente_emissao
configurar_fiscal = _fase3.configurar_fiscal
enviar_certificado = _fase3.enviar_certificado
cabecalho = _fase3.cabecalho

CPF_COM_DV_ERRADO = "12345678900"
CPF_COM_MASCARA = "123.456.789-00"
CPF_12_DIGITOS = "123456789012"


def _sem_o_cpf(texto: str, cpf: str) -> None:
    digitos = re.sub(r"\D", "", cpf)
    sem_mascara = texto.replace(".", "").replace("-", "").replace("/", "")
    assert digitos not in sem_mascara, f"o CPF {digitos[:3]}... voltou no texto"


@pytest.fixture(autouse=True)
def _captura_de_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)


async def test_mdfe_cpf_de_condutor_invalido_nao_volta(
    cliente, ambiente_emissao, caplog: pytest.LogCaptureFixture
) -> None:
    corpo: dict[str, Any] = TestMDFeIn().base()
    corpo["modal_rodoviario"]["veiculo_tracao"]["condutores"][0]["cpf"] = CPF_COM_DV_ERRADO

    resposta = await cliente.post(
        "/v1/transportes/mdfe", json=corpo, headers=ambiente_emissao["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert "CPF do condutor inválido" in resposta.text, "a recusa diz o campo e a regra"
    _sem_o_cpf(resposta.text, CPF_COM_DV_ERRADO)
    _sem_o_cpf(caplog.text, CPF_COM_DV_ERRADO)


async def test_cte_cpf_com_mascara_no_pedido_nao_volta(
    cliente, ambiente_emissao, caplog: pytest.LogCaptureFixture
) -> None:
    corpo = cte(data_emissao="2026-11-26T12:00:00")
    corpo["destinatario"] = {**corpo["destinatario"], "cnpj": None, "cpf": CPF_COM_MASCARA}

    resposta = await cliente.post(
        "/v1/transportes/cte", json=corpo, headers=ambiente_emissao["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    _sem_o_cpf(resposta.text, CPF_COM_MASCARA)
    _sem_o_cpf(caplog.text, CPF_COM_MASCARA)


async def test_nfe_cpf_de_destinatario_com_dv_errado_nao_volta(
    cliente, tenant_pronto, caplog: pytest.LogCaptureFixture
) -> None:
    pedido = {**PEDIDO, "destinatario": {**PEDIDO["destinatario"], "documento": CPF_COM_DV_ERRADO}}

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "cpf-dv-errado-0001"},
    )

    assert resposta.status_code == 422, resposta.text
    assert "CPF do destinatário" in resposta.text
    _sem_o_cpf(resposta.text, CPF_COM_DV_ERRADO)
    _sem_o_cpf(caplog.text, CPF_COM_DV_ERRADO)


async def test_nfe_cpf_com_mascara_no_ramo_do_cnpj_nao_volta(
    cliente, tenant_pronto, caplog: pytest.LogCaptureFixture
) -> None:
    """CPF com pontuação tem 14 posições e cai na mensagem do CNPJ: o valor também não pode voltar ali."""
    pedido = {**PEDIDO, "destinatario": {**PEDIDO["destinatario"], "documento": CPF_COM_MASCARA}}

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "cpf-mascara-0001"},
    )

    assert resposta.status_code == 422, resposta.text
    _sem_o_cpf(resposta.text, CPF_COM_MASCARA)
    _sem_o_cpf(caplog.text, CPF_COM_MASCARA)


async def test_nfse_documento_do_tomador_com_tamanho_errado_nao_volta(
    cliente,
    tenant,
    adapter_mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await configurar_fiscal(cliente, tenant)
    await enviar_certificado(cliente, tenant)

    resposta = await cliente.post(
        "/v1/emissoes",
        json={
            "idempotency_key": "cpf-tamanho-0001",
            "valor": "85.00",
            "descricao": "Corte de cabelo masculino",
            "tomador_nome": "Cliente Exemplo",
            "tomador_documento": CPF_12_DIGITOS,
        },
        headers=cabecalho(tenant),
    )

    assert resposta.status_code in (400, 422), resposta.text
    _sem_o_cpf(resposta.text, CPF_12_DIGITOS)
    _sem_o_cpf(caplog.text, CPF_12_DIGITOS)


async def test_nfe_cpf_digitado_no_cnpj_do_emitente_nao_volta(
    cliente, tenant_pronto, caplog: pytest.LogCaptureFixture
) -> None:
    """CPF com máscara cabe no campo do CNPJ (14 caracteres). O campo normaliza a máscara (CNPJ alfanumérico) e sobra
    um CPF de 11 posições, que o schema recusa: o 422 aponta o campo e a regra, sem o valor."""
    pedido = {**PEDIDO, "emitente": {**PEDIDO["emitente"], "cnpj": CPF_COM_MASCARA}}

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "cpf-no-cnpj-0001"},
    )

    assert resposta.status_code == 422, resposta.text
    erros = resposta.json()["errors"]
    assert [erro["loc"][-2:] for erro in erros] == [["emitente", "cnpj"]], erros
    assert all(set(erro) == {"loc", "msg", "type"} for erro in erros)
    _sem_o_cpf(resposta.text, CPF_COM_MASCARA)
    _sem_o_cpf(caplog.text, CPF_COM_MASCARA)


async def test_cte_cpf_curto_no_campo_de_cnpj_nao_volta_no_422_do_schema(
    cliente, ambiente_emissao, caplog: pytest.LogCaptureFixture
) -> None:
    """O 422 do Pydantic repetia o `input`: CPF digitado no campo de CNPJ voltava na resposta."""
    corpo = cte(data_emissao="2026-11-26T12:00:00")
    corpo["destinatario"] = {**corpo["destinatario"], "cnpj": CPF_COM_DV_ERRADO}

    resposta = await cliente.post(
        "/v1/transportes/cte", json=corpo, headers=ambiente_emissao["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    _sem_o_cpf(resposta.text, CPF_COM_DV_ERRADO)
    _sem_o_cpf(caplog.text, CPF_COM_DV_ERRADO)


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        # Campo errado, campo de CNPJ com CPF, nome de pessoa, campo faltando (o erro traria o corpo inteiro), lista.
        ("/v1/nfe/gerar", {"emitente": {"cnpj": "472.514.205-03"}}),
        ("/v1/nfe/gerar", {"destinatario": {"nome": ["Fulana 472.514.205-03"]}}),
        ("/v1/nfe/gerar", {"sobra": "472.514.205-03"}),
        ("/v1/nfe/gerar", ["472.514.205-03"]),
        ("/v2/nfe/documentos", {"emitente": {"cnpj": "472.514.205-03"}}),
    ],
)
async def test_422_devolve_campo_regra_e_tipo_nunca_o_valor(
    cliente, tenant_pronto, rota: str, corpo: Any
) -> None:
    cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": "chave-422-sem-valor"}
    resposta = await cliente.post(rota, json=corpo, headers=cabecalho)

    assert resposta.status_code == 422, resposta.text
    assert "472" not in resposta.text
    assert resposta.json()["errors"]
    assert all(set(erro) == {"loc", "msg", "type"} for erro in resposta.json()["errors"])
