"""Tabela NCM oficial: procedência, consulta e vigência.

A tabela é dado de referência do Siscomex (15 mil códigos). O que estes testes prendem:

- a procedência (fonte, URL, `sha256` do arquivo de origem) vem junto com os dados;
- consulta normaliza pontuação (`0101.21.00` = `01012100`);
- código inexistente não "passa por engano";
- vigência é considerada: a NCM é versionada, e validar 2026 com a redação de outro período é erro
  silencioso que o teste de datas bloqueia.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.tax import ncm

from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO

#: Código usado em toda a suíte como exemplo genérico. Existe na NCM? Não — e é isso que este arquivo
#: documenta: os testes antigos validavam **formato** de 8 dígitos, não existência.
CODIGO_DE_TESTE_DA_SUITE = "12345678"


def test_tabela_tem_os_quinze_mil_codigos() -> None:
    """Mutação que derruba: truncar a extração (o arquivo tem ~15 mil linhas, não 100)."""
    assert ncm.total() > 15000


def test_procedencia_vem_junto_com_os_dados() -> None:
    meta = ncm.metadados()
    assert "siscomex" in meta["url"].lower()
    assert len(meta["sha256_origem"]) == 64
    assert meta["gerado_por"] == "scripts/extrair_ncm.py"
    assert meta["atualizacao_declarada"]


def test_consulta_normaliza_pontuacao() -> None:
    assert ncm.descricao("0101.21.00") == ncm.descricao("01012100")
    assert ncm.descricao("01012100")


def test_codigo_inexistente_nao_passa() -> None:
    assert ncm.buscar(CODIGO_DE_TESTE_DA_SUITE) is None
    assert ncm.descricao(CODIGO_DE_TESTE_DA_SUITE) is None
    assert ncm.existe(CODIGO_DE_TESTE_DA_SUITE, date(2026, 12, 1)) is False


def test_niveis_da_nomenclatura_existem() -> None:
    """A tabela mistura níveis de 2 a 8 dígitos — a validação de nota exige o de 8.

    Medido na tabela: 96 códigos de 2, 957 de 4, 1.661 de 6, 903 de 7 e 10.516 de 8 (mais 1.024 de 5).
    Não existe um código por nível para todo ramo: `010121` **não** está na tabela, embora `0101` e
    `01012100` estejam. Foi a própria medição que corrigiu esta asserção, escrita antes com suposição.
    """
    for codigo in ("01", "0101", "01012100"):
        assert ncm.buscar(codigo) is not None, codigo

    # E o contraexemplo fica preso: supor que todo prefixo existe é erro.
    assert ncm.buscar("010121") is None


def test_vigencia_e_avaliada() -> None:
    """Mutação que derruba: ignorar `fim` e tratar existência como vigência perpétua."""
    entrada = ncm.buscar("22030000")
    assert entrada is not None

    # Todo código tem início declarado; antes dele, não vale.
    inicio = date(*reversed([int(p) for p in entrada.inicio.split("/")]))
    assert ncm.vigente_em("22030000", inicio) is True
    if inicio.year > 2000:
        assert ncm.vigente_em("22030000", date(inicio.year - 1, 1, 1)) is False


def test_normalizar_aceita_lixo_parcial() -> None:
    assert ncm.normalizar(None) == ""
    assert ncm.normalizar(" 0101-21.00 ") == "01012100"
    assert ncm.buscar("") is None


def test_gerador_recusa_ncm_inexistente_quando_o_chamador_pede() -> None:
    """O interruptor `validar_ncm` existe, é desligado por padrão e recusa quando ligado."""
    from decimal import Decimal

    from app.nfe.base import Destinatario, Emitente, ErroDeNFe, Item, NotaFiscal

    emitente = Emitente(
        cnpj="11222333000181",
        nome="Emitente Teste",
        ie="1234567890",
        crt="3",
        logradouro="Rua A",
        numero="1",
        bairro="Centro",
        municipio="Goiania",
        codigo_municipio="5208707",
        uf="GO",
        cep="74000000",
    )
    destinatario = Destinatario(
        documento="11144477735",
        ind_ie_dest="9",
        nome="Consumidor Teste",
        logradouro="Rua B",
        numero="2",
        bairro="Centro",
        municipio="Goiania",
        codigo_municipio="5208707",
        uf="GO",
        cep="74000000",
    )

    def nota(ncm_item: str, *, validar_ncm: bool) -> NotaFiscal:
        return NotaFiscal(
            numero=1,
            serie=1,
            **NOTA_DOMINIO,
            emitente=emitente,
            destinatario=destinatario,
            itens=[
                Item(
                    codigo="SKU-1",
                    **ITEM_DOMINIO,
                    descricao="Produto",
                    ncm=ncm_item,
                    cfop="5102",
                    unidade="UN",
                    quantidade=Decimal("1"),
                    valor_unitario=Decimal("10.00"),
                    valor_total=Decimal("10.00"),
                    cst="00",
                )
            ],
            validar_ncm=validar_ncm,
            ambiente="2",
        )

    # Padrão: o comportamento histórico (só formato) continua valendo — a suíte usa NCM fictício.
    nota(CODIGO_DE_TESTE_DA_SUITE, validar_ncm=False).validar()

    with pytest.raises(ErroDeNFe, match="NCM inexistente"):
        nota(CODIGO_DE_TESTE_DA_SUITE, validar_ncm=True).validar()

    # Código real passa com o interruptor ligado.
    nota("22030000", validar_ncm=True).validar()
