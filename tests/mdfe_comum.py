"""Modal rodoviário do MDF-e para os testes: pedido mínimo e pedido com todos os grupos do leiaute.

Todos os dados são fictícios e só válidos no formato: placas no padrão Mercosul inventadas, CPF e CNPJ com dígito
verificador calculado (nenhum pertence a pessoa ou empresa real que se conheça), RNTRC e CIOT de oito e doze dígitos
arbitrários. O mínimo é o que o `mdfeModalRodoviario_v3.00.xsd` exige (`veicTracao` com placa, tara, um condutor,
tipo de rodado e de carroceria); o completo preenche cada grupo opcional uma vez, para o XSD do modal conferir tudo.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

#: Mesmo CNPJ do emitente de `tests/test_transporte_schemas.py`.
CNPJ_EMITENTE = "11222333000181"
CNPJ_TERCEIRO = "11444777000161"
CNPJ_FORNECEDOR = "22333444000181"
CNPJ_IPEF = "33444555000181"
CPF_CONDUTOR = "12345678909"
CPF_CONDUTOR_2 = "98765432100"
CPF_PROPRIETARIO = "11122233396"
CPF_PAGADOR = "24681357928"
RNTRC = "12345678"
PLACA_TRACAO = "ABC1D23"
PLACA_REBOQUE = "DEF4G56"

_MINIMO: dict[str, Any] = {
    "veiculo_tracao": {
        "placa": PLACA_TRACAO,
        "tara": 8500,
        # 01 truck: cavalo mecânico (03) sem reboque é recusado (NT MDF-e 2024.001, F89c, rejeição 523).
        "tipo_rodado": "01",
        "tipo_carroceria": "02",
        "condutores": [{"nome": "CONDUTOR DE TESTE", "cpf": CPF_CONDUTOR}],
    }
}

_COMPLETO: dict[str, Any] = {
    "antt": {
        "rntrc": RNTRC,
        "ciots": [
            {"codigo": "123456789012", "cnpj": CNPJ_EMITENTE},
            {"cpf": CPF_PAGADOR},
        ],
        "vale_pedagio": {
            "dispositivos": [
                {
                    "cnpj_fornecedor": CNPJ_FORNECEDOR,
                    "cnpj_pagador": CNPJ_TERCEIRO,
                    "numero_compra": "998877",
                    "valor": "45.90",
                    "tipo": "01",
                },
                {"cnpj_fornecedor": CNPJ_FORNECEDOR, "cpf_pagador": CPF_PAGADOR, "valor": "0.00"},
                {"cnpj_fornecedor": CNPJ_FORNECEDOR, "valor": "12.00", "tipo": "04"},
            ],
            "categoria_combinacao": "07",
        },
        "contratantes": [
            {
                "nome": "CONTRATANTE DE TESTE",
                "cnpj": CNPJ_TERCEIRO,
                "contrato": {"numero": "CT-2026-01", "valor_global": "15000.00"},
            },
            {"cpf": CPF_PAGADOR},
            {"id_estrangeiro": "EXT-001"},
        ],
        "pagamentos": [
            {
                "nome": "PAGADOR A PRAZO",
                "cnpj": CNPJ_TERCEIRO,
                "componentes": [
                    {"tipo": "04", "valor": "900.00"},
                    {"tipo": "99", "valor": "100.00", "descricao": "TAXA DE CARGA"},
                ],
                "valor_contrato": "1000.00",
                "alto_desempenho": True,
                "forma_pagamento": "1",
                "valor_adiantamento": "200.00",
                "antecipa_adiantamento": True,
                "parcelas": [
                    {"numero": 1, "vencimento": "2026-12-10", "valor": "400.00"},
                    {"numero": 2, "vencimento": "2026-12-20", "valor": "400.00"},
                ],
                "tipo_antecipacao": "2",
                "banco": {"codigo_banco": "001", "codigo_agencia": "1234"},
            },
            {
                "cpf": CPF_PAGADOR,
                "componentes": [{"tipo": "01", "valor": "50.00"}],
                "valor_contrato": "50.00",
                "forma_pagamento": "0",
                "cnpj_ipef": CNPJ_IPEF,
            },
            {
                "id_estrangeiro": "PAGADOR-EXT",
                "componentes": [{"tipo": "04", "valor": "10.00"}],
                "valor_contrato": "10.00",
                "forma_pagamento": "0",
                "pix": "+5562999999999",
            },
        ],
    },
    "veiculo_tracao": {
        "codigo_interno": "CAV-01",
        "placa": PLACA_TRACAO,
        "renavam": "12345678901",
        "tara": 8500,
        "capacidade_kg": 25000,
        "capacidade_m3": 90,
        "condutores": [
            {"nome": "CONDUTOR DE TESTE", "cpf": CPF_CONDUTOR},
            {"nome": "SEGUNDO CONDUTOR", "cpf": CPF_CONDUTOR_2},
        ],
        "tipo_rodado": "03",
        "tipo_carroceria": "00",
        "uf": "GO",
    },
    "reboques": [
        {
            "codigo_interno": "REB-01",
            "placa": PLACA_REBOQUE,
            "renavam": "987654321",
            "tara": 7000,
            "capacidade_kg": 30000,
            "capacidade_m3": 95,
            "proprietario": {
                "cpf": CPF_PROPRIETARIO,
                "rntrc": "87654321",
                "nome": "PROPRIETARIO DO REBOQUE",
                "ie": "ISENTO",
                "uf": "GO",
                "tipo": "1",
            },
            "tipo_carroceria": "02",
            "uf": "GO",
        },
        {
            "placa": "GHI7J89",
            "tara": 6000,
            "capacidade_kg": 28000,
            "proprietario": {
                "cnpj": CNPJ_TERCEIRO,
                "rntrc": "11223344",
                "nome": "LOCADORA DE TESTE",
                "tipo": "2",
            },
            "tipo_carroceria": "05",
        },
    ],
    "codigo_agendamento_porto": "AGD-0001",
    "lacres": ["LACRE-001", "LACRE-002"],
}


def modal_minimo(**extra: Any) -> dict[str, Any]:
    """`modal_rodoviario` com só o que o XSD do modal exige."""
    return {**deepcopy(_MINIMO), **extra}


def modal_completo(**extra: Any) -> dict[str, Any]:
    """`modal_rodoviario` com cada grupo opcional do leiaute preenchido."""
    return {**deepcopy(_COMPLETO), **extra}


def proprietario_da_tracao() -> dict[str, Any]:
    """Proprietário do veículo de tração (veículo de terceiro, regras F64 e F65)."""
    return {
        "cnpj": CNPJ_TERCEIRO,
        "rntrc": "55667788",
        "nome": "PROPRIETARIO DA TRACAO",
        "ie": "123456789",
        "uf": "SP",
        "tipo": "0",
    }


def _chave_cte(numero: int) -> str:
    from notasbr.chave import montar_chave

    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=CNPJ_EMITENTE,
        modelo="57",
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf="12345678",
    )


#: Dois CT-e do próprio emitente (chave com dígito verificador certo): prestador relaciona CT-e (MOC, F14).
CHAVES_CTE = (_chave_cte(101), _chave_cte(102))


def seguro_completo(**extra: Any) -> dict[str, Any]:
    """`seg` com tudo o que F92 confere: seguradora com CNPJ, apólice e averbação."""
    return {
        "responsavel": "1",
        "seguradora": {"nome": "SEGURADORA DE TESTE", "cnpj": CNPJ_FORNECEDOR},
        "apolice": "APOLICE-0001",
        "averbacoes": ["AVERB-0001", "AVERB-0002"],
        **extra,
    }


def produto_predominante(**extra: Any) -> dict[str, Any]:
    """`prodPred` com NCM e GTIN; sem lotação (só exigida com um único DF-e, F55)."""
    return {
        "tipo_carga": "05",
        "descricao": "ELETRONICOS DIVERSOS",
        "gtin": "SEM GTIN",
        "ncm": "85171300",
        **extra,
    }


def lotacao() -> dict[str, Any]:
    """`infLotacao`: carregamento por CEP, descarregamento por coordenadas (as duas formas do XSD)."""
    return {
        "carregamento": {"cep": "74000000"},
        "descarregamento": {"latitude": "-16.686891", "longitude": "-49.264794"},
    }


def documento_prestador(**extra: Any) -> dict[str, Any]:
    """Campos de `MDFeIn` de um prestador de serviço de transporte (`tipo_emitente` 1) que o MOC aceita.

    Dois CT-e (não é carga lotação), seguro completo, produto predominante e o modal completo (CIOT, contratantes e
    pagamento). Junte com `TestMDFeIn().base()`.
    """
    return {
        "tipo_emitente": "1",
        "descargas": [
            {"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_cte": list(CHAVES_CTE)}
        ],
        "seguros": [seguro_completo()],
        "produto_predominante": produto_predominante(),
        "modal_rodoviario": modal_completo(),
        **extra,
    }
