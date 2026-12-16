"""Propriedades da chave de acesso (DV módulo 11) e da normalização de CNPJ e CPF.

Fonte das regras: o próprio módulo (`notasbr.chave`, leiaute da chave no MOC 7.0, Anexo I, campo `chNFe`) e
`notasbr.cadastros` (IN RFB 2.229/2024 para o CNPJ alfanumérico). O que se prova aqui, para entradas geradas:

- toda chave montada com `montar_chave` é válida, e `ChaveAcesso.parse` devolve os campos que a montaram;
- trocar o DV por outro dígito sempre invalida a chave; trocar um dígito do corpo invalida, salvo quando o
  resto do módulo 11 passa de 0 para 1 (ou o contrário), que a regra "resto < 2 vira 0" não distingue;
- a chave, o CPF e o CNPJ só aceitam dígitos ASCII: o `\\d` do `re` do Python casa qualquer dígito Unicode
  (U+FF13, U+0663), e uma chave com dígitos de largura cheia passava como válida e ia para o XML e o banco;
- normalizar é idempotente, formatar e normalizar de novo devolve o mesmo documento, e todo CNPJ (numérico
  ou alfanumérico) e CPF gerado com o DV calculado é válido.
"""

from __future__ import annotations

import string

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from notasbr.cadastros import (
    apenas_digitos,
    cnpj_alfanumerico,
    cnpj_valido,
    cpf_valido,
    documento_valido,
    dv_cnpj,
    dv_cpf,
    formatar_cnpj,
    formatar_cpf,
    normalizar_cnpj,
    normalizar_cpf,
)
from notasbr.chave import UFS, ChaveAcesso, calcular_dv, chave_valida, montar_chave
from notasbr.erros import ChaveInvalida

DIGITOS = string.digits


def digitos(n: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=DIGITOS, min_size=n, max_size=n)


#: Dígitos decimais Unicode que não são ASCII: `str.isdigit()` e o `\d` do `re` aceitam todos.
DIGITO_NAO_ASCII = st.characters(categories=["Nd"]).filter(lambda c: c not in DIGITOS)


def _resto(base: str) -> int:
    pesos = (2, 3, 4, 5, 6, 7, 8, 9)
    return sum(int(c) * pesos[i % 8] for i, c in enumerate(reversed(base))) % 11


@st.composite
def chaves(draw: st.DrawFn) -> dict[str, str]:
    campos = {
        "c_uf": draw(st.sampled_from(sorted(UFS))),
        "aamm": draw(digitos(4)),
        "cnpj": draw(digitos(14)),
        "modelo": draw(st.sampled_from(["55", "65", "57", "58", "67"])),
        "serie": draw(digitos(3)),
        "numero": draw(digitos(9)),
        "tp_emis": draw(st.sampled_from(["1", "2", "3", "4", "5", "6", "7", "9"])),
        "c_nf": draw(digitos(8)),
    }
    return campos


class TestChaveDeAcesso:
    @given(chaves())
    def test_montar_e_decompor_devolve_os_mesmos_campos(self, campos: dict[str, str]) -> None:
        chave = montar_chave(**campos)
        assert len(chave) == 44 and chave.isascii() and chave.isdigit()
        assert chave_valida(chave)
        decomposta = ChaveAcesso.parse(chave)
        for nome, valor in campos.items():
            assert getattr(decomposta, nome) == valor, nome
        assert decomposta.dv == chave[43] == calcular_dv(chave[:43])

    @given(chaves(), st.sampled_from(DIGITOS))
    def test_qualquer_outro_dv_invalida(self, campos: dict[str, str], outro: str) -> None:
        chave = montar_chave(**campos)
        assume(outro != chave[43])
        adulterada = chave[:43] + outro
        assert not chave_valida(adulterada)
        with pytest.raises(ChaveInvalida):
            ChaveAcesso.parse(adulterada)

    @given(chaves(), st.integers(0, 42), st.sampled_from(DIGITOS))
    def test_digito_trocado_no_corpo_invalida_salvo_resto_zero_ou_um(
        self, campos: dict[str, str], posicao: int, novo: str
    ) -> None:
        chave = montar_chave(**campos)
        assume(chave[posicao] != novo)
        corpo = chave[:posicao] + novo + chave[posicao + 1 : 43]
        # Módulo 11 com pesos < 11 sempre muda o resto quando um dígito muda; só os restos 0 e 1 dão o mesmo DV.
        mesmo_dv = {_resto(chave[:43]), _resto(corpo)} == {0, 1}
        assert chave_valida(corpo + chave[43]) is mesmo_dv

    @given(st.text(max_size=60))
    @example("\uff13\uff15" + "2" * 41 + calcular_dv("35" + "2" * 41))
    def test_texto_qualquer_nunca_estoura_e_valida_so_chave_ascii(self, texto: str) -> None:
        valida = chave_valida(texto)
        if valida:
            chave = ChaveAcesso.parse(texto)
            assert chave.valor.isascii() and len(chave.valor) == 44
        else:
            with pytest.raises(ChaveInvalida):
                ChaveAcesso.parse(texto)

    @given(chaves(), st.integers(0, 42), DIGITO_NAO_ASCII)
    def test_digito_unicode_na_chave_e_recusado(
        self, campos: dict[str, str], posicao: int, estranho: str
    ) -> None:
        """Defeito achado pelo fuzz: U+FF13 U+FF15 no início (dígitos de largura cheia) passava como chave válida."""
        chave = montar_chave(**campos)
        base = chave[:posicao] + estranho + chave[posicao + 1 : 43]
        # O DV calculado pela lógica antiga (int() aceita o dígito Unicode) faria a chave "conferir".
        dv_que_conferiria = str(11 - r) if (r := _resto(apenas_ascii(base))) >= 2 else "0"
        assert not chave_valida(base + dv_que_conferiria)
        with pytest.raises(ChaveInvalida):
            ChaveAcesso.parse(base + dv_que_conferiria)
        with pytest.raises(ValueError):
            calcular_dv(base)


def apenas_ascii(texto: str) -> str:
    """O valor numérico de cada dígito, em ASCII (U+FF13 vira 3)."""
    return "".join(str(int(c)) for c in texto)


@st.composite
def cnpjs(draw: st.DrawFn, *, alfanumerico: bool) -> str:
    alfabeto = DIGITOS + string.ascii_uppercase if alfanumerico else DIGITOS
    base = draw(st.text(alphabet=alfabeto, min_size=12, max_size=12))
    assume(len(set(base + dv_cnpj(base))) > 1)
    return base + dv_cnpj(base)


@st.composite
def cpfs(draw: st.DrawFn) -> str:
    base = draw(digitos(9))
    assume(len(set(base + dv_cpf(base))) > 1)
    return base + dv_cpf(base)


class TestDocumentos:
    @given(st.one_of(cnpjs(alfanumerico=False), cnpjs(alfanumerico=True)))
    def test_cnpj_com_dv_calculado_e_valido_e_formatar_ida_e_volta(self, cnpj: str) -> None:
        assert cnpj_valido(cnpj)
        assert documento_valido(cnpj)
        assert cnpj_alfanumerico(cnpj) is (not cnpj.isdigit())
        formatado = formatar_cnpj(cnpj)
        assert normalizar_cnpj(formatado) == cnpj
        assert cnpj_valido(formatado)
        # Caixa baixa é a mesma inscrição: a normalização sobe para maiúsculas.
        assert normalizar_cnpj(cnpj.lower()) == cnpj

    @given(cpfs())
    def test_cpf_com_dv_calculado_e_valido_e_formatar_ida_e_volta(self, cpf: str) -> None:
        assert cpf_valido(cpf) and documento_valido(cpf)
        assert normalizar_cpf(formatar_cpf(cpf)) == cpf

    @given(st.text(max_size=40))
    @example("١٢٣.\uff14\uff15\uff16-\uff17\uff18")
    def test_normalizar_e_idempotente_e_so_devolve_ascii(self, texto: str) -> None:
        for normalizar in (normalizar_cnpj, normalizar_cpf, apenas_digitos):
            uma = normalizar(texto)
            assert normalizar(uma) == uma
            assert uma.isascii(), (normalizar.__name__, uma)

    @given(st.text(max_size=40))
    def test_validos_so_tem_ascii(self, texto: str) -> None:
        if cpf_valido(texto):
            assert normalizar_cpf(texto).isascii()
        if cnpj_valido(texto):
            assert normalizar_cnpj(texto).isascii()

    @given(cpfs(), st.integers(0, 8), DIGITO_NAO_ASCII)
    def test_cpf_com_digito_unicode_e_recusado(self, cpf: str, posicao: int, estranho: str) -> None:
        adulterado = cpf[:posicao] + estranho + cpf[posicao + 1 :]
        assert not cpf_valido(adulterado)
        assert not documento_valido(adulterado)
