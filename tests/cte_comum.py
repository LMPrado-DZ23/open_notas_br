"""Dados de teste compartilhados do CT-e (modelo 57).

Um lugar só para o pedido de exemplo: domínio, borda HTTP, rotas e DACTE usam o mesmo caso. O caso é uma
prestação interestadual GO -> DF, tomador destinatário contribuinte, ICMS00 a 12% sobre o frete, carga de valor
próprio (bem maior que o frete) e uma NF-e transportada, válido no XSD e nas regras locais do Anexo I.

Nenhum dado é real: CNPJ 11.222.333/0001-81 e 11.444.777/0001-61 são os exemplos didáticos públicos já usados no
projeto; nomes e números são inventados.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from notasbr.chave import montar_chave

NS = "http://www.portalfiscal.inf.br/cte"
CNPJ = "11222333000181"
CNPJ_DESTINATARIO = "11444777000161"
CPF = "11144477735"
EMISSAO = datetime(2026, 11, 26, 12, 0)


def chave_cte(*, numero: int = 1, serie: int = 1, tp_emis: str = "1", c_uf: str = "52") -> str:
    return montar_chave(
        c_uf=c_uf,
        aamm="2611",
        cnpj=CNPJ,
        modelo="57",
        serie=str(serie),
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


def chave_nfe(numero: int = 1, *, cnpj: str = CNPJ) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=cnpj,
        modelo="55",
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf="87654321",
    )


CHAVE = chave_cte()
CHAVE_NFE = chave_nfe()


def endereco(**extra: Any) -> dict[str, Any]:
    base = {
        "logradouro": "RUA A",
        "numero": "100",
        "bairro": "CENTRO",
        "municipio_ibge": "5208707",
        "municipio": "GOIANIA",
        "uf": "GO",
    }
    base.update(extra)
    return base


ENDERECO_DF = {"municipio_ibge": "5300108", "municipio": "BRASILIA", "uf": "DF"}


def pessoa(nome: str, *, cnpj: str | None = CNPJ, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"nome": nome, "cnpj": cnpj, "ie": "123456789", "endereco": endereco()}
    base.update(extra)
    return base


def pedido(**extra: Any) -> dict[str, Any]:
    """Pedido HTTP completo do CT-e normal rodoviário GO -> DF."""
    base: dict[str, Any] = {
        "numero": 1,
        "serie": 1,
        "chave": CHAVE,
        "tipo_cte": "0",
        "cfop": "6353",
        "natureza_operacao": "PRESTACAO DE SERVICO DE TRANSPORTE",
        "data_emissao": "2026-11-26T12:00:00",
        "modal": "01",
        "tipo_servico": "0",
        "inicio": {"municipio_ibge": "5208707", "municipio": "GOIANIA", "uf": "GO"},
        "fim": dict(ENDERECO_DF),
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
        "remetente": pessoa("REMETENTE TESTE"),
        "destinatario": pessoa(
            "DESTINO TESTE",
            cnpj=CNPJ_DESTINATARIO,
            ie="0734567890123",
            endereco=endereco(**ENDERECO_DF),
        ),
        "valor_total": "100.00",
        "valor_receber": "100.00",
        "componentes": [{"nome": "FRETE PESO", "valor": "100.00"}],
        "icms": {"grupo": "ICMS00", "base": "100.00", "aliquota": "12.00", "valor": "12.00"},
        "carga": {
            "valor": "5000.00",
            "produto_predominante": "CARGA",
            "quantidades": [
                {"unidade": "01", "tipo_medida": "PESO BRUTO", "quantidade": "10.0000"}
            ],
        },
        "rntrc": "12345678",
        "chaves_documentos": [CHAVE_NFE],
    }
    base.update(extra)
    return base


def dados(**extra: Any):
    """`DadosCTe` do mesmo caso de `pedido()`, pela borda HTTP (o domínio é o que a rota monta)."""
    from app.cte.schemas import CTeIn

    ambiente = extra.pop("ambiente", "2")
    from dataclasses import replace

    base = CTeIn(**pedido()).para_dominio(ambiente=ambiente)
    return replace(base, **extra)


def ibscbs_2026(**extra: Any) -> dict[str, Any]:
    """IBS/CBS de 2026 sobre o frete de 100,00: IBS UF 0,1%, IBS municipal 0%, CBS 0,9% (LC 214/25)."""
    base: dict[str, Any] = {
        "cst": "000",
        "c_class_trib": "000001",
        "valores": {
            "base": "100.00",
            "ibs_uf": {"aliquota": "0.10", "valor": "0.10"},
            "ibs_mun": {"aliquota": "0.00", "valor": "0.00"},
            "valor_ibs": "0.10",
            "cbs": {"aliquota": "0.90", "valor": "0.90"},
        },
    }
    base.update(extra)
    return base


__all__ = [
    "CHAVE",
    "CHAVE_NFE",
    "CNPJ",
    "CNPJ_DESTINATARIO",
    "CPF",
    "EMISSAO",
    "NS",
    "chave_cte",
    "chave_nfe",
    "dados",
    "endereco",
    "ibscbs_2026",
    "pedido",
    "pessoa",
]
