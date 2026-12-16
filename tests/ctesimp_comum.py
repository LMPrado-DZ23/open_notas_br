"""Dados de teste compartilhados do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6).

O caso: duas entregas rodoviárias GO -> DF para o mesmo tomador (contribuinte), terminando em municípios diferentes
(o que a NT CT-e 2026.004 §8 voltou a permitir ao revogar a G101a), cada uma com a sua NF-e e o seu IBS/CBS de 2026;
ICMS00 a 12% sobre o frete total. Em homologação o tomador leva a razão social literal da regra G003 (938).

Nenhum dado é real: CNPJ 11.222.333/0001-81 e 11.444.777/0001-61 são os exemplos didáticos públicos já usados no
projeto; nomes, números e chaves são inventados.
"""

from __future__ import annotations

from typing import Any

from tests.cte_comum import CNPJ, CNPJ_DESTINATARIO, chave_cte, chave_nfe, endereco

NS = "http://www.portalfiscal.inf.br/cte"
NOME_HOMOLOGACAO = "CTE EMITIDO EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
CHAVE = chave_cte()
GOIANIA = {"municipio_ibge": "5208707", "municipio": "GOIANIA"}
BRASILIA = {"municipio_ibge": "5300108", "municipio": "BRASILIA"}
#: Outro município do DF não existe na tabela do IBGE (o DF tem um só): o segundo término é Brasília também, e o
#: teste de destinos diferentes usa GO -> GO.
APARECIDA = {"municipio_ibge": "5201405", "municipio": "APARECIDA DE GOIANIA"}


def ibscbs_item(base: str = "50.00", **extra: Any) -> dict[str, Any]:
    """IBS/CBS de 2026 de um item: IBS UF 0,1%, IBS municipal 0%, CBS 0,9% (LC 214/25) sobre `base`."""
    from decimal import Decimal

    valor = Decimal(base)
    dados: dict[str, Any] = {
        "cst": "000",
        "c_class_trib": "000001",
        "valores": {
            "base": base,
            "ibs_uf": {"aliquota": "0.10", "valor": f"{valor * Decimal('0.001'):.2f}"},
            "ibs_mun": {"aliquota": "0.00", "valor": "0.00"},
            "valor_ibs": f"{valor * Decimal('0.001'):.2f}",
            "cbs": {"aliquota": "0.90", "valor": f"{valor * Decimal('0.009'):.2f}"},
        },
    }
    dados.update(extra)
    return dados


def entrega(numero_nfe: int = 1, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "inicio": dict(GOIANIA),
        "fim": dict(BRASILIA),
        "valor": "50.00",
        "valor_receber": "50.00",
        "componentes": [{"nome": "FRETE PESO", "valor": "50.00"}],
        "ibscbs": ibscbs_item(),
        "documentos_nfe": [{"chave": chave_nfe(numero_nfe)}],
    }
    base.update(extra)
    return base


def tomador(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "nome": NOME_HOMOLOGACAO,
        "cnpj": CNPJ_DESTINATARIO,
        "ie": "0734567890123",
        "endereco": endereco(municipio_ibge="5300108", municipio="BRASILIA", uf="DF"),
    }
    base.update(extra)
    return base


def pedido(**extra: Any) -> dict[str, Any]:
    """Pedido HTTP completo do CT-e Simplificado rodoviário GO -> DF, válido no XSD e nas regras locais."""
    base: dict[str, Any] = {
        "numero": 1,
        "serie": 1,
        "chave": CHAVE,
        "tipo_cte": "5",
        "cfop": "6353",
        "natureza_operacao": "PRESTACAO DE SERVICO DE TRANSPORTE",
        "data_emissao": "2026-11-26T12:00:00-03:00",
        "modal": "01",
        "tipo_servico": "0",
        "uf_inicio": "GO",
        "uf_fim": "DF",
        "retira": "1",
        "ind_ie_tomador": "1",
        "papel_tomador": "3",
        "emitente": {
            "cnpj": CNPJ,
            "ie": "123456789",
            "nome": "TRANSPORTADORA TESTE",
            "crt": "3",
            "endereco": endereco(cep="74000000"),
        },
        "tomador": tomador(),
        "carga": {
            "valor": "5000.00",
            "produto_predominante": "CARGA FRACIONADA",
            "quantidades": [{"unidade": "01", "tipo_medida": "02", "quantidade": "10.0000"}],
        },
        "entregas": [entrega(1), entrega(2)],
        "valor_total": "100.00",
        "valor_receber": "100.00",
        "valor_total_dfe": "100.00",
        "icms": {"grupo": "ICMS00", "base": "100.00", "aliquota": "12.00", "valor": "12.00"},
        "rntrc": "12345678",
    }
    base.update(extra)
    return base


def dados(**extra: Any):
    """`DadosCTeSimp` do mesmo caso de `pedido()`, pela borda HTTP (o domínio é o que a rota monta)."""
    from dataclasses import replace

    from app.ctesimp.schemas import CTeSimplificadoIn

    ambiente = extra.pop("ambiente", "2")
    return replace(CTeSimplificadoIn(**pedido()).para_dominio(ambiente=ambiente), **extra)


__all__ = [
    "APARECIDA",
    "BRASILIA",
    "CHAVE",
    "CNPJ",
    "GOIANIA",
    "NOME_HOMOLOGACAO",
    "NS",
    "dados",
    "entrega",
    "ibscbs_item",
    "pedido",
    "tomador",
]
