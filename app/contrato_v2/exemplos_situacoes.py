"""Um pedido de cada situação fiscal que não é a venda comum: vai à página de integração e é emitido pelo teste.

Dados fictícios, só válidos no formato. CFOP, CSOSN, CST, natureza e CIOT são **escolha do contribuinte**, com o contador: o
exemplo mostra o caminho no contrato, e `Situacao.escolhas` diz o que foi escolhido aqui. Os CFOP existem na Tabela CFOP
(`app/tax/data/cfop.json`); os pedidos de NF-e usam o Simples Nacional sem destaque de imposto, para não fixar alíquota.
`tests/test_exemplos_situacoes.py` envia cada um pela rota, em `simulacao`.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from app.nfe.base import digito_verificador

CNPJ_LOJA = "11222333000181"
CNPJ_FILIAL = "11222333000262"
CNPJ_PARCEIRO = "11444777000161"
CPF_PESSOA = "11144477735"
CPF_PRODUTOR = "52998224725"
#: Inscrições de Goiás inventadas, com o dígito verificador certo; a filial tem a dela.
IE_LOJA = "109876547"
IE_FILIAL = "109876555"
IE_PARCEIRO = "105554448"
IE_PRODUTOR = "110004248"
DH_EMI = "2026-12-10T14:30:00-03:00"
GOIANIA = "5208707"
BRASILIA = "5300108"
SAO_PAULO = "3550308"


def chave_nfe(inscricao: str, numero: int, *, serie: int = 1) -> str:
    """Chave fictícia de NF-e de Goiás, de novembro de 2026, com o dígito verificador certo (CPF vai com zeros à esquerda)."""
    base = f"522611{inscricao.zfill(14)}55{serie:03d}{numero:09d}1{numero:08d}"
    return base + str(digito_verificador(base))


#: Venda da própria loja, referenciada pela devolução por recusa e pela complementar.
NOTA_DA_LOJA = chave_nfe(CNPJ_LOJA, 101)
#: Nota de outra empresa: a compra devolvida, a remessa de conserto ou de consignação que se está retornando.
NOTA_DO_PARCEIRO = chave_nfe(CNPJ_PARCEIRO, 202)
#: Série 920 a 969: emitente pessoa física.
NOTA_DO_PRODUTOR = chave_nfe(CPF_PRODUTOR, 303, serie=920)
FATURAMENTO = chave_nfe(CNPJ_LOJA, 404)
REMESSA_PARA_VENDA = chave_nfe(CNPJ_LOJA, 505)
REMESSA_PARA_DEMONSTRACAO = chave_nfe(CNPJ_LOJA, 606)


@dataclass(frozen=True)
class Situacao:
    """`pedido` é o corpo de `POST /v2/{modelo}/documentos`; `escolhas`, o que o contribuinte decide."""

    nome: str
    titulo: str
    modelo: str
    pedido: dict[str, Any]
    escolhas: str


def _endereco(municipio: str = "Goiania", codigo: str = GOIANIA, uf: str = "GO") -> dict[str, str]:
    return {
        "logradouro": "Rua do Exemplo",
        "numero": "10",
        "bairro": "Centro",
        "municipio": municipio,
        "codigo_municipio": codigo,
        "uf": uf,
        "cep": "74000000",
    }


def _empresa(cnpj: str, nome: str, ie: str = IE_PARCEIRO) -> dict[str, str]:
    return {"documento": cnpj, "indIEDest": "1", "IE": ie, "nome": nome, **_endereco()}


def _pessoa(cpf: str = CPF_PESSOA, nome: str = "Pessoa de Exemplo") -> dict[str, str]:
    return {"documento": cpf, "indIEDest": "9", "nome": nome, **_endereco()}


#: A própria loja como destinatária: remessa e retorno de venda fora do estabelecimento, perda.
A_PROPRIA_LOJA = _empresa(CNPJ_LOJA, "Loja de Exemplo", IE_LOJA)
LOJA = {
    "cnpj": CNPJ_LOJA,
    "nome": "Loja de Exemplo",
    "ie": IE_LOJA,
    "crt": "1",
    **_endereco(),
}


def _nfe(
    numero: int,
    *,
    cfop: str,
    natureza: str,
    destinatario: dict[str, str],
    csosn: str,
    tp_nf: str = "1",
    finalidade: str = "1",
    referencia: str | None = None,
    pagamento: str = "90",
    valor: int = 10000,
    **extra: Any,
) -> dict[str, Any]:
    """Um item de R$ 100,00 (ou `valor`), sem ICMS destacado; `pagamento` é o `tPag`, e o 90 (sem pagamento) vai zerado."""
    imposto_federal = {"CST": "49", "vBC_cents": 0}
    pedido: dict[str, Any] = {
        "referencia": f"situacao{numero:024d}",
        "ambiente": "simulacao",
        "calculo": {
            "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "dhEmi": DH_EMI,
        "natOp": natureza,
        "tpNF": tp_nf,
        "finNFe": finalidade,
        "indFinal": "0",
        "indPres": "1",
        "emitente": copy.deepcopy(LOJA),
        "destinatario": copy.deepcopy(destinatario),
        "itens": [
            {
                "cProd": "SKU1",
                "xProd": "Produto de exemplo",
                "NCM": "61091000",
                "CFOP": cfop,
                "uCom": "UN",
                "qCom_dec": "1.0000",
                "vUnCom_cents": valor,
                "vProd_cents": valor,
                "indTot": "1",
                "ICMS": {"orig": "0", "CSOSN": csosn},
                "PIS": {**imposto_federal, "pPIS_ppm": 0, "vPIS_cents": 0},
                "COFINS": {**imposto_federal, "pCOFINS_ppm": 0, "vCOFINS_cents": 0},
            }
        ],
        "total": {
            "vBC_cents": 0,
            "vICMS_cents": 0,
            "vProd_cents": valor,
            "vDesc_cents": 0,
            "vPIS_cents": 0,
            "vCOFINS_cents": 0,
            "vNF_cents": valor,
        },
        "transp": {"modFrete": "9"},
        "pag": {"detPag": [{"tPag": pagamento, "vPag_cents": 0 if pagamento == "90" else valor}]},
    }
    if referencia is not None:
        pedido["NFref"] = [{"refNFe": referencia}]
    pedido.update(extra)
    return pedido


def _com_contranota(pedido: dict[str, Any], indicador: str) -> dict[str, Any]:
    pedido["emitente"]["gContranotaPR"] = {"cIndOpCN": indicador}
    return pedido


_DO_CONTADOR = "CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação"

_NFE = (
    Situacao(
        "devolucao-de-compra",
        "Devolução de compra ao fornecedor",
        "nfe",
        _nfe(
            1,
            cfop="5202",
            natureza="DEVOLUCAO DE COMPRA",
            destinatario=_empresa(CNPJ_PARCEIRO, "Fornecedor de Exemplo"),
            csosn="900",
            finalidade="4",
            referencia=NOTA_DO_PARCEIRO,
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "entrada-por-recusa",
        "Entrada da mercadoria recusada na entrega",
        "nfe",
        _nfe(
            2,
            cfop="1202",
            natureza="DEVOLUCAO DE VENDA NAO ENTREGUE",
            destinatario=_pessoa(),
            csosn="900",
            tp_nf="0",
            finalidade="4",
            referencia=NOTA_DA_LOJA,
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "complementar",
        "Complementar de preço (só a diferença)",
        "nfe",
        _nfe(
            3,
            cfop="5102",
            natureza="COMPLEMENTO DE PRECO",
            destinatario=_pessoa(),
            csosn="102",
            finalidade="2",
            referencia=NOTA_DA_LOJA,
            valor=1500,
            indFinal="1",
            indPres="0",
        ),
        f"{_DO_CONTADOR}; quantidade e valor unitário que representam a diferença",
    ),
    Situacao(
        "brinde-ou-doacao",
        "Remessa de brinde ou doação",
        "nfe",
        _nfe(
            4,
            cfop="5910",
            natureza="REMESSA EM BONIFICACAO DOACAO OU BRINDE",
            destinatario=_pessoa(),
            csosn="400",
            indFinal="1",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "compra-de-pessoa-fisica",
        "Entrada de compra de pessoa física",
        "nfe",
        _nfe(
            5,
            cfop="1102",
            natureza="COMPRA DE PESSOA FISICA",
            destinatario=_pessoa(),
            csosn="900",
            tp_nf="0",
            pagamento="01",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "compra-de-produtor",
        "Entrada de compra de produtor rural, com contranota",
        "nfe",
        _com_contranota(
            _nfe(
                6,
                cfop="1101",
                natureza="COMPRA DE PRODUTOR RURAL",
                destinatario={
                    **_pessoa(CPF_PRODUTOR, "Produtor de Exemplo"),
                    "indIEDest": "1",
                    "IE": IE_PRODUTOR,
                },
                csosn="900",
                tp_nf="0",
                referencia=NOTA_DO_PRODUTOR,
                pagamento="01",
            ),
            "2",
        ),
        f"{_DO_CONTADOR}; o tipo de contranota (cIndOpCN)",
    ),
    Situacao(
        "transferencia",
        "Transferência para outra filial",
        "nfe",
        _nfe(
            7,
            cfop="5152",
            natureza="TRANSFERENCIA DE MERCADORIA",
            destinatario=_empresa(CNPJ_FILIAL, "Loja de Exemplo Filial", IE_FILIAL),
            csosn="900",
        ),
        f"{_DO_CONTADOR}; se a transferência destaca ICMS ou transfere crédito",
    ),
    Situacao(
        "entrega-futura-faturamento",
        "Venda para entrega futura: simples faturamento",
        "nfe",
        _nfe(
            8,
            cfop="5922",
            natureza="SIMPLES FATURAMENTO PARA ENTREGA FUTURA",
            destinatario=_pessoa(),
            csosn="400",
            pagamento="01",
            indFinal="1",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "entrega-futura-entrega",
        "Venda para entrega futura: entrega da mercadoria",
        "nfe",
        _nfe(
            9,
            cfop="5117",
            natureza="ENTREGA DE VENDA PARA ENTREGA FUTURA",
            destinatario=_pessoa(),
            csosn="102",
            referencia=FATURAMENTO,
            indFinal="1",
        ),
        f"{_DO_CONTADOR}; o controle do saldo a entregar é do seu sistema",
    ),
    Situacao(
        "demonstracao-remessa",
        "Remessa para demonstração",
        "nfe",
        _nfe(
            10,
            cfop="5912",
            natureza="REMESSA PARA DEMONSTRACAO",
            destinatario=_pessoa(),
            csosn="400",
            indFinal="1",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "demonstracao-retorno",
        "Retorno de demonstração feita a pessoa física (entrada da própria loja)",
        "nfe",
        _nfe(
            11,
            cfop="1913",
            natureza="RETORNO DE DEMONSTRACAO",
            destinatario=_pessoa(),
            csosn="400",
            tp_nf="0",
            referencia=REMESSA_PARA_DEMONSTRACAO,
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "consignacao-remessa",
        "Remessa em consignação",
        "nfe",
        _nfe(
            12,
            cfop="5917",
            natureza="REMESSA EM CONSIGNACAO MERCANTIL",
            destinatario=_empresa(CNPJ_PARCEIRO, "Consignatario de Exemplo"),
            csosn="900",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "consignacao-devolucao",
        "Devolução do que se recebeu em consignação",
        "nfe",
        _nfe(
            13,
            cfop="5918",
            natureza="DEVOLUCAO DE CONSIGNACAO",
            destinatario=_empresa(CNPJ_PARCEIRO, "Consignante de Exemplo"),
            csosn="900",
            finalidade="4",
            referencia=NOTA_DO_PARCEIRO,
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "perda",
        "Baixa de estoque por perda, roubo ou deterioração",
        "nfe",
        _nfe(
            14,
            cfop="5927",
            natureza="BAIXA DE ESTOQUE POR PERDA",
            destinatario=A_PROPRIA_LOJA,
            csosn="900",
        ),
        f"{_DO_CONTADOR}; se a baixa pede nota, o destinatário e o estorno do crédito",
    ),
    Situacao(
        "conserto-remessa",
        "Remessa para conserto",
        "nfe",
        _nfe(
            15,
            cfop="5915",
            natureza="REMESSA PARA CONSERTO",
            destinatario=_empresa(CNPJ_PARCEIRO, "Oficina de Exemplo"),
            csosn="400",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "conserto-retorno",
        "Retorno de conserto: a loja consertou o bem e o devolve ao dono",
        "nfe",
        _nfe(
            16,
            cfop="5916",
            natureza="RETORNO DE CONSERTO",
            destinatario=_empresa(CNPJ_PARCEIRO, "Dono do Bem de Exemplo"),
            csosn="400",
            referencia=NOTA_DO_PARCEIRO,
        ),
        f"{_DO_CONTADOR}. Aqui o emitente é a loja que consertou, o destinatário é o dono do bem e a chave em NFref é a "
        "da remessa que o dono emitiu",
    ),
    Situacao(
        "venda-fora-remessa",
        "Venda fora do estabelecimento: remessa da carga",
        "nfe",
        _nfe(
            17,
            cfop="5904",
            natureza="REMESSA PARA VENDA FORA DO ESTABELECIMENTO",
            destinatario=A_PROPRIA_LOJA,
            csosn="900",
            valor=50000,
        ),
        f"{_DO_CONTADOR}; o destinatário da remessa",
    ),
    Situacao(
        "venda-fora-venda",
        "Venda fora do estabelecimento: a venda feita na rua",
        "nfe",
        _nfe(
            18,
            cfop="5104",
            natureza="VENDA FORA DO ESTABELECIMENTO",
            destinatario=_pessoa(),
            csosn="102",
            referencia=REMESSA_PARA_VENDA,
            pagamento="01",
            indFinal="1",
            indPres="5",
        ),
        _DO_CONTADOR,
    ),
    Situacao(
        "venda-fora-retorno",
        "Venda fora do estabelecimento: retorno da sobra",
        "nfe",
        _nfe(
            19,
            cfop="1904",
            natureza="RETORNO DE REMESSA PARA VENDA FORA DO ESTABELECIMENTO",
            destinatario=A_PROPRIA_LOJA,
            csosn="900",
            tp_nf="0",
            referencia=REMESSA_PARA_VENDA,
            valor=40000,
        ),
        _DO_CONTADOR,
    ),
)

_SALAO: dict[str, Any] = {
    "referencia": f"situacao{20:024d}",
    "ambiente": "simulacao",
    "calculo": {
        "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
        "motor": "fiscal-engine:v1",
        "arredondamento": "nbr5891-half-even-v1",
    },
    "dhEmi": DH_EMI,
    "emitente": {
        "CNPJ": CNPJ_LOJA,
        "xNome": "SALAO DE EXEMPLO LTDA",
        "regTrib": {"opSimpNac": "1", "regEspTrib": "0"},
    },
    "documento": {
        "cLocEmi": SAO_PAULO,
        "dCompet": DH_EMI[:10],
        "tpEmit": "1",
        "toma": {"CPF": CPF_PESSOA, "xNome": "Cliente de Exemplo"},
        "serv": {
            "locPrest": {"cLocPrestacao": SAO_PAULO},
            "cServ": {"cTribNac": "060101", "cNBS": "126021000", "xDescServ": "Corte e escova"},
        },
        "valores": {
            "vServPrest": {"vServ_cents": 10000},
            "vAjusteBC": {
                "documentos": {
                    "docAjusteBC": [
                        {
                            # FAQ NFS-e v1.5, pergunta 32.2: 9 é o profissional parceiro.
                            "tpAjusteBC": "9",
                            "vTotDoc_cents": 4000,
                            "vAjusteAplic_cents": 4000,
                            "docOutro": {"nDoc": "1", "xDoc": "Recibo da cota-parte"},
                            "fornec": {"CNPJ": CNPJ_PARCEIRO, "xNome": "Profissional Parceiro"},
                        }
                    ]
                }
            },
            "trib": {
                "tribMun": {"tribISSQN": "1", "tpRetISSQN": "1"},
                "totTrib": {
                    "vTotTrib": {
                        "vTotTribFed_cents": 0,
                        "vTotTribEst_cents": 0,
                        "vTotTribMun_cents": 0,
                    }
                },
            },
        },
    },
}

_MDFE_AUTONOMO: dict[str, Any] = {
    "referencia": f"situacao{21:024d}",
    "ambiente": "simulacao",
    "calculo": {
        "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
        "motor": "fiscal-engine:v1",
        "arredondamento": "nbr5891-half-even-v1",
    },
    "dhEmi": DH_EMI,
    "emitente": {
        "CNPJ": CNPJ_LOJA,
        "IE": IE_LOJA,
        "xNome": "LOJA DE EXEMPLO LTDA",
        "enderEmit": {
            "xLgr": "RUA DO EXEMPLO",
            "nro": "10",
            "xBairro": "CENTRO",
            "cMun": GOIANIA,
            "CEP": "74000000",
            "UF": "GO",
        },
    },
    "documento": {
        "ide": {
            # Carga própria com transportador autônomo (TAC) e o veículo dele.
            "tpEmit": "2",
            "tpTransp": "2",
            "modal": "1",
            "UFIni": "GO",
            "UFFim": "DF",
            "infMunCarrega": [{"cMunCarrega": GOIANIA}],
        },
        "infModal": {
            "versaoModal": "3.00",
            "rodo": {
                "infANTT": {
                    "infCIOT": [{"CIOT": "123456789012", "CNPJ": CNPJ_LOJA}],
                    "infContratante": [{"CNPJ": CNPJ_LOJA, "xNome": "LOJA DE EXEMPLO LTDA"}],
                    "infPag": [
                        {
                            # Responsável pelo pagamento do frete (XSD do modal): a loja. O autônomo recebe.
                            "CNPJ": CNPJ_LOJA,
                            "xNome": "LOJA DE EXEMPLO LTDA",
                            "Comp": [{"tpComp": "99", "vComp_cents": 80000, "xComp": "FRETE"}],
                            "vContrato_cents": 80000,
                            "indPag": "0",
                            "infBanc": {"PIX": "chave-pix-de-exemplo"},
                        }
                    ],
                },
                "veicTracao": {
                    "placa": "ABC1D23",
                    "tara": 8500,
                    "prop": {
                        "CPF": CPF_PESSOA,
                        "RNTRC": "12345678",
                        "xNome": "TRANSPORTADOR AUTONOMO",
                        "IE": "ISENTO",
                        "UF": "GO",
                        "tpProp": "1",
                    },
                    "condutor": [{"xNome": "TRANSPORTADOR AUTONOMO", "CPF": CPF_PESSOA}],
                    "tpRod": "01",
                    "tpCar": "02",
                    "UF": "GO",
                },
            },
        },
        "infDoc": {
            "infMunDescarga": [
                {
                    "cMunDescarga": BRASILIA,
                    "infNFe": [
                        {"chNFe": chave_nfe(CNPJ_LOJA, 701)},
                        {"chNFe": chave_nfe(CNPJ_LOJA, 702)},
                    ],
                }
            ]
        },
        "prodPred": {"tpCarga": "05", "xProd": "Mercadorias diversas"},
        "tot": {"qNFe": 2, "vCarga_cents": 500000, "cUnid": "01", "qCarga_dec": "1500"},
    },
}

SITUACOES: tuple[Situacao, ...] = (
    *_NFE,
    Situacao(
        "salao-parceiro",
        "Salão com profissional parceiro (cota-parte fora da base)",
        "nfse-nacional",
        _SALAO,
        "cTribNac, NBS, o valor e o documento da cota-parte e o tratamento no seu regime; o cadastro (`PUT /v1/me/config-fiscal`) "
        "vem antes",
    ),
    Situacao(
        "mdfe-autonomo",
        "MDF-e de carga própria com transportador autônomo",
        "mdfe",
        _MDFE_AUTONOMO,
        "CIOT, pagamento do frete, tpProp, produto predominante e seguro",
    ),
)

__all__ = ["SITUACOES", "Situacao", "chave_nfe"]
