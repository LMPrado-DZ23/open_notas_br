"""CNPJ alfanumérico e chave de acesso com letras: a função comum contra a Nota Técnica Conjunta.

Fonte: `sources/oficiais/insumos-2026-12-03/tabelas-e-informes/notas-tecnicas-conjuntas/
DFe-NTCJ-2025.001-CNPJ-Alfa-v1.00.pdf` (NT Conjunta DF-e 2025.001 v1.00, SHA-256 671d546b...f964 no manifesto).

- §2 e as figuras das páginas 5 e 6: tabela de valores (``ASCII - 48``: A=17 ... Z=42) e o exemplo
  ``12.ABC.345/01DE-35`` (somatório 459, resto 8, 1º DV 3; somatório 424, resto 6, 2º DV 5);
- §4: expressão ``[A-Z0-9]{12}[0-9]{2}``;
- §5: expressão da chave ``[0-9]{6}[A-Z0-9]{12}[0-9]{26}`` e DV pelo mesmo ``ASCII - 48``;
- Anexo I (JavaScript) e Anexo II (VB .NET): os algoritmos transcritos abaixo, linha a linha, para servirem de
  oráculo independente nos testes de propriedade.

Os testes de propriedade usam `random.Random` com semente fixa: sem biblioteca nova e reproduzíveis.
"""

from __future__ import annotations

import random
import string
from datetime import date

import pytest

from notasbr.cadastros import (
    VIGENCIA_CNPJ_ALFA_DFE,
    CnpjAlfanumericoNaoAceito,
    buscar_cnpj,
    cnpj_alfa_vigente,
    cnpj_alfanumerico,
    cnpj_valido,
    cpf_valido,
    dv_cnpj,
    exigir_cnpj_numerico,
    forma_cnpj,
    forma_cnpj_ou_cpf,
    formatar_cnpj,
    mesma_raiz,
    mesmo_cnpj,
    normalizar_cnpj,
    normalizar_documento,
    raiz_cnpj,
)
from notasbr.chave import (
    ChaveAcesso,
    calcular_dv,
    chave_alfanumerica,
    chave_valida,
    cnpj_da_chave,
    dv_modulo11,
    exigir_chave_numerica,
    forma_chave,
    modelo_da_chave,
    montar_chave,
    normalizar_chave,
)
from notasbr.erros import ChaveInvalida

SEMENTE = 20250425  # data da NT 2025.001 v1.00
CASOS = 5000
ALFABETO = string.digits + string.ascii_uppercase

EXEMPLO_NT = "12ABC34501DE35"
EXEMPLO_NT_MASCARA = "12.ABC.345/01DE-35"


# -- oráculos transcritos da NT ----------------------------------------------------------------------------


def _dv_cnpj_anexo_i(cnpj12: str) -> str:
    """Anexo I, `calculaDV`: pesosDV = [6,5,4,3,2,9,8,7,6,5,4,3,2]; DV1 usa pesosDV[i+1], DV2 pesosDV[i]."""
    pesos_dv = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    valor_base = ord("0")
    somatorio_dv1 = 0
    somatorio_dv2 = 0
    for i in range(12):
        ascii_digito = ord(cnpj12[i]) - valor_base
        somatorio_dv1 += ascii_digito * pesos_dv[i + 1]
        somatorio_dv2 += ascii_digito * pesos_dv[i]
    dv1 = 0 if somatorio_dv1 % 11 < 2 else 11 - (somatorio_dv1 % 11)
    somatorio_dv2 += dv1 * pesos_dv[12]
    dv2 = 0 if somatorio_dv2 % 11 < 2 else 11 - (somatorio_dv2 % 11)
    return f"{dv1}{dv2}"


def _dv_chave_anexo_ii(chave43: str) -> str:
    """Anexo II, `CalculaDigitoVerificadorChaveAcesso`: peso de 2 a 9 do fim para o início; dv >= 10 vira 0."""
    bytes_chave = [ord(c) - 48 for c in chave43]
    soma = 0
    peso = 2
    for i in range(42, -1, -1):
        soma += bytes_chave[i] * peso
        peso += 1
        if peso > 9:
            peso = 2
    dv = 11 - (soma % 11)
    if dv >= 10:
        dv = 0
    return str(dv)


def _cnpj12(gerador: random.Random) -> str:
    return "".join(gerador.choice(ALFABETO) for _ in range(12))


def _chave_aleatoria(gerador: random.Random) -> str:
    base12 = _cnpj12(gerador)
    cnpj = base12 + dv_cnpj(base12)
    return montar_chave(
        c_uf=gerador.choice(["35", "52", "43", "31"]),
        aamm=f"26{gerador.randint(1, 12):02d}",
        cnpj=cnpj,
        modelo=gerador.choice(["55", "65", "57", "58", "67"]),
        serie=gerador.randint(0, 999),
        numero=gerador.randint(1, 999_999_999),
        tp_emis=gerador.choice("1234679"),
        c_nf=f"{gerador.randint(0, 99_999_999):08d}",
    )


# -- exemplos oficiais ---------------------------------------------------------------------------------------


class TestExemploDaNotaTecnica:
    def test_tabela_de_valores_e_ascii_menos_48(self) -> None:
        # Figura da página 5: "Tabela Resumo".
        assert [ord(c) - 48 for c in "09AZ"] == [0, 9, 17, 42]
        assert [ord(c) - 48 for c in "12ABC34501DE"] == [1, 2, 17, 18, 19, 3, 4, 5, 0, 1, 20, 21]

    def test_primeiro_e_segundo_dv_do_exemplo(self) -> None:
        # Página 6: somatório 459, resto 8, 1º DV 3; somatório 424, resto 6, 2º DV 5.
        valores = [ord(c) - 48 for c in "12ABC34501DE"]
        assert (
            sum(v * p for v, p in zip(valores, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], strict=True))
            == 459
        )
        valores.append(3)
        assert (
            sum(
                v * p for v, p in zip(valores, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], strict=True)
            )
            == 424
        )
        assert dv_cnpj("12ABC34501DE") == "35"
        assert _dv_cnpj_anexo_i("12ABC34501DE") == "35"

    def test_resultado_final_valida_com_e_sem_mascara(self) -> None:
        assert cnpj_valido(EXEMPLO_NT)
        assert cnpj_valido(EXEMPLO_NT_MASCARA)
        assert cnpj_valido(EXEMPLO_NT_MASCARA.lower())
        assert formatar_cnpj(EXEMPLO_NT) == EXEMPLO_NT_MASCARA
        assert not cnpj_valido("12ABC34501DE36")
        assert not cnpj_valido("12ABC34501DE3A")  # §4: as 2 últimas posições são numéricas

    def test_expressao_do_campo_cnpj(self) -> None:
        assert forma_cnpj(EXEMPLO_NT)
        assert forma_cnpj("11222333000181")
        assert not forma_cnpj(
            "12abc34501de35"
        )  # forma canônica é maiúscula; a entrada é normalizada antes
        assert not forma_cnpj("12ABC34501DE3")
        assert not forma_cnpj("")
        assert not forma_cnpj(None)

    def test_expressao_da_chave(self) -> None:
        chave = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="12345678"
        )
        assert forma_chave(chave)
        assert chave[6:20] == EXEMPLO_NT
        assert chave_alfanumerica(chave)
        assert not forma_chave("A" + chave[1:])  # letra fora do CNPJ
        assert not forma_chave(chave[:20] + "A" + chave[21:])  # letra no modelo
        assert not forma_chave(chave.lower())


# -- CNPJ ------------------------------------------------------------------------------------------------------


class TestCnpj:
    def test_normalizacao_tira_mascara_espaco_e_minuscula(self) -> None:
        assert normalizar_cnpj(" 12.abc.345/01de-35 ") == EXEMPLO_NT
        assert normalizar_documento("111.444.777-35") == "11144477735"
        assert normalizar_cnpj(None) == ""

    def test_cpf_nao_muda(self) -> None:
        assert cpf_valido("111.444.777-35")
        assert not cpf_valido("1114447773A")
        assert forma_cnpj_ou_cpf("11144477735")
        assert not forma_cnpj_ou_cpf("1114447773A")
        assert forma_cnpj_ou_cpf(EXEMPLO_NT)
        assert not forma_cnpj_ou_cpf(None)

    def test_comparacao_ignora_mascara_e_caixa(self) -> None:
        assert mesmo_cnpj(EXEMPLO_NT_MASCARA.lower(), EXEMPLO_NT)
        assert not mesmo_cnpj(EXEMPLO_NT, "12ABC34501DF35")
        assert not mesmo_cnpj("", "")
        assert not mesmo_cnpj(None, None)

    def test_raiz_tem_letras(self) -> None:
        assert raiz_cnpj(EXEMPLO_NT_MASCARA) == "12ABC345"
        assert mesma_raiz("12.abc.345/0001-xx", EXEMPLO_NT)
        assert not mesma_raiz("12ABC346" + "01DE35", EXEMPLO_NT)
        assert not mesma_raiz("", "")

    def test_buscar_cnpj_em_texto_livre(self) -> None:
        assert buscar_cnpj("EMPRESA TESTE LTDA:11222333000181") == "11222333000181"
        assert buscar_cnpj(f"Empresa Teste LTDA:{EXEMPLO_NT}") == EXEMPLO_NT
        assert buscar_cnpj(f"Empresa:{EXEMPLO_NT_MASCARA.lower()}") == EXEMPLO_NT
        # 14 letras e dígitos com DV errado não é CNPJ: não vira titular de certificado por acaso.
        assert buscar_cnpj("CERTIFICADORAXX12") is None
        assert buscar_cnpj("ABCDEFGHIJKL99") is None
        assert buscar_cnpj("sem documento") is None
        assert buscar_cnpj(None) is None

    def test_vigencia_por_ambiente(self) -> None:
        # NT 2025.001, cronograma: homologação 06/04/2026, produção 06/07/2026.
        assert {"1": date(2026, 7, 6), "2": date(2026, 4, 6)} == VIGENCIA_CNPJ_ALFA_DFE
        assert not cnpj_alfa_vigente(EXEMPLO_NT, ambiente="1", quando=date(2026, 7, 5))
        assert cnpj_alfa_vigente(EXEMPLO_NT, ambiente="1", quando=date(2026, 7, 6))
        assert not cnpj_alfa_vigente(EXEMPLO_NT, ambiente="2", quando=date(2026, 4, 5))
        assert cnpj_alfa_vigente(EXEMPLO_NT, ambiente="2", quando=date(2026, 4, 6))
        assert not cnpj_alfa_vigente(
            EXEMPLO_NT, ambiente="9", quando=date(2026, 5, 1)
        )  # usa a de produção
        assert cnpj_alfa_vigente("11222333000181", ambiente="1", quando=date(2020, 1, 1))

    def test_leiaute_numerico_recusa_com_mensagem_que_diz_o_leiaute(self) -> None:
        assert exigir_cnpj_numerico("11.222.333/0001-81", leiaute="X 1.00") == "11222333000181"
        with pytest.raises(
            CnpjAlfanumericoNaoAceito, match=r"leiaute X 1\.00 ainda não aceita CNPJ alfanumérico"
        ):
            exigir_cnpj_numerico(EXEMPLO_NT, leiaute="X 1.00")


# -- chave de acesso -------------------------------------------------------------------------------------------


class TestChave:
    def test_chave_alfanumerica_ida_e_volta(self) -> None:
        chave = montar_chave(
            c_uf="52",
            aamm="2607",
            cnpj=EXEMPLO_NT_MASCARA,
            modelo="57",
            serie=1,
            numero=7,
            c_nf="00000001",
        )
        assert chave_valida(chave)
        assert chave_valida(" ".join(chave[i : i + 4] for i in range(0, 44, 4)).lower())
        decomposta = ChaveAcesso.parse(chave.lower())
        assert decomposta.valor == chave
        assert decomposta.cnpj == EXEMPLO_NT
        assert decomposta.modelo == "57"
        assert cnpj_da_chave(chave) == EXEMPLO_NT
        assert modelo_da_chave(chave.lower()) == "57"
        assert normalizar_chave(chave.lower()) == chave

    def test_dv_adulterado_ou_letra_fora_do_cnpj(self) -> None:
        chave = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="12345678"
        )
        outro_dv = str((int(chave[43]) + 1) % 10)
        assert not chave_valida(chave[:43] + outro_dv)
        with pytest.raises(ChaveInvalida, match="dígito verificador"):
            ChaveAcesso.parse(chave[:43] + outro_dv)
        with pytest.raises(ChaveInvalida, match="formato"):
            ChaveAcesso.parse(chave[:30] + "A" + chave[31:])
        with pytest.raises(ValueError, match="43"):
            calcular_dv(chave[:30] + "A" + chave[31:43])
        with pytest.raises(ValueError, match=r"\[0-9A-Z\]"):
            dv_modulo11("12ab")

    def test_cpf_do_emitente_completa_com_zeros(self) -> None:
        chave = montar_chave(
            c_uf="35",
            aamm="2607",
            cnpj="111.444.777-35",
            modelo="58",
            serie=1,
            numero=1,
            c_nf="12345678",
        )
        assert cnpj_da_chave(chave) == "00011144477735"
        assert not chave_alfanumerica(chave)

    def test_leiaute_numerico_recusa_chave_com_letra(self) -> None:
        chave = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="12345678"
        )
        numerica = montar_chave(
            c_uf="52",
            aamm="2607",
            cnpj="11222333000181",
            modelo="55",
            serie=1,
            numero=1,
            c_nf="12345678",
        )
        assert exigir_chave_numerica(numerica, leiaute="Y") == numerica
        with pytest.raises(CnpjAlfanumericoNaoAceito, match="leiaute Y ainda não aceita chave"):
            exigir_chave_numerica(chave, leiaute="Y")


# -- propriedades --------------------------------------------------------------------------------------------


class TestPropriedades:
    def test_normalizar_e_idempotente(self) -> None:
        gerador = random.Random(SEMENTE)
        sujeira = string.ascii_letters + string.digits + " ./-\t_ºª²"
        for _ in range(CASOS):
            bruto = "".join(gerador.choice(sujeira) for _ in range(gerador.randint(0, 24)))
            uma = normalizar_cnpj(bruto)
            assert normalizar_cnpj(uma) == uma
            assert normalizar_chave(normalizar_chave(bruto)) == normalizar_chave(bruto)
            assert uma == uma.upper() and all(c in ALFABETO for c in uma)

    def test_dv_do_cnpj_confere_com_o_anexo_i(self) -> None:
        gerador = random.Random(SEMENTE)
        for _ in range(CASOS):
            base = _cnpj12(gerador)
            dv = dv_cnpj(base)
            assert dv == _dv_cnpj_anexo_i(base), base
            cnpj = base + dv
            assert cnpj_valido(cnpj) is (len(set(cnpj)) > 1)
            assert cnpj_valido(formatar_cnpj(cnpj).lower()) is cnpj_valido(cnpj)
            assert normalizar_cnpj(formatar_cnpj(cnpj)) == cnpj
            assert cnpj_alfanumerico(cnpj) is (not cnpj.isdigit())

    def test_dv_da_chave_confere_com_o_anexo_ii(self) -> None:
        gerador = random.Random(SEMENTE + 1)
        for _ in range(CASOS):
            chave = _chave_aleatoria(gerador)
            assert chave[43] == _dv_chave_anexo_ii(chave[:43]), chave
            assert chave_valida(chave)
            assert ChaveAcesso.parse(chave).cnpj == chave[6:20]


# -- código de barras (NT §6) ------------------------------------------------------------------------------


class TestCodigoDeBarras:
    """CODE-128 híbrido C/A do §6. O oráculo é o exemplo da página 11 (`5225AB83`, soma 1987, DV 30) e o texto
    "123A" da página 13."""

    def test_exemplo_da_pagina_11(self) -> None:
        from app.danfe.comum import dv_code128, simbolos_code128_chave

        simbolos = simbolos_code128_chave("5225AB83")
        assert simbolos == [105, 52, 25, 101, 33, 34, 99, 83]
        assert simbolos[0] + sum(i * v for i, v in enumerate(simbolos[1:], start=1)) == 1987
        assert dv_code128(simbolos) == 30

    def test_exemplo_impar_antes_de_letra(self) -> None:
        from app.danfe.comum import simbolos_code128_chave

        # "12" no C, troca para A antes do "3", "3" e "A" no A.
        assert simbolos_code128_chave("123A") == [105, 12, 101, 19, 33]

    def test_corridas_no_conjunto_a(self) -> None:
        from app.danfe.comum import simbolos_code128_chave

        # Três dígitos no meio (menos de quatro) ficam no A; quatro ou mais ímpares: o primeiro no A e depois C.
        assert simbolos_code128_chave("12A345B") == [105, 12, 101, 33, 19, 20, 21, 34]
        assert simbolos_code128_chave("12A12345") == [105, 12, 101, 33, 17, 99, 23, 45]
        # Corrida ímpar curta no fim continua no A.
        assert simbolos_code128_chave("12A345") == [105, 12, 101, 33, 19, 20, 21]

    def test_chave_alfanumerica_e_numerica(self) -> None:
        from app.danfe.comum import CodigoDeBarrasChave, simbolos_code128_chave
        from reportlab.graphics.barcode import code128

        alfa = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="1"
        )
        assert simbolos_code128_chave(alfa)[:10] == [105, 52, 26, 7, 12, 101, 33, 34, 35, 19]
        numerica = montar_chave(
            c_uf="52", aamm="2607", cnpj="11222333000181", modelo="55", serie=1, numero=1, c_nf="1"
        )
        nosso = CodigoDeBarrasChave(numerica)
        do_reportlab = code128.Code128(numerica)
        for barra in (nosso, do_reportlab):
            barra.validate()
            barra.encode()
        # Chave só de dígitos: START C e 22 pares, como o ReportLab sempre desenhou.
        assert nosso.encoded == do_reportlab.encoded and len(nosso.encoded) == 25
        com_letra = CodigoDeBarrasChave(alfa)
        com_letra.validate()
        assert com_letra.encode()[-1] == 106 and 100 not in com_letra.encoded  # nunca o conjunto B

    def test_so_digitos_e_maiusculas(self) -> None:
        from app.danfe.comum import simbolos_code128_chave

        for invalido in ("", "12a3", "12-3", "١٢"):
            with pytest.raises(ValueError, match="maiúsculas"):
                simbolos_code128_chave(invalido)


# -- tipos e ajudantes da borda HTTP (app/core/identificadores.py) -----------------------------------------


class TestIdentificadores:
    def test_tipos_normalizam_antes_da_expressao(self) -> None:
        from app.core.identificadores import ChaveDeAcesso, Cnpj, CnpjNormalizado, CnpjOuCpf
        from pydantic import BaseModel, ValidationError

        class Corpo(BaseModel):
            cnpj: Cnpj
            documento: CnpjOuCpf
            chave: ChaveDeAcesso
            bruto: CnpjNormalizado

        chave = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="1"
        )
        corpo = Corpo(
            cnpj=EXEMPLO_NT_MASCARA.lower(),
            documento="111.444.777-35",
            chave=chave.lower(),
            bruto="12.abc",
        )
        assert (corpo.cnpj, corpo.documento, corpo.chave, corpo.bruto) == (
            EXEMPLO_NT,
            "11144477735",
            chave,
            "12ABC",
        )
        with pytest.raises(ValidationError):
            Corpo(cnpj="12ABC34501DE3X", documento="1", chave=chave, bruto="")
        with pytest.raises(ValidationError):
            Corpo(cnpj=12, documento=1, chave=1, bruto=1)  # não-texto não é normalizado nem aceito
        esquema = Corpo.model_json_schema()["properties"]
        assert esquema["cnpj"]["pattern"] == "^[0-9A-Z]{12}[0-9]{2}$"
        assert esquema["chave"]["pattern"] == "^[0-9]{6}[0-9A-Z]{12}[0-9]{26}$"

    def test_chave_da_rota(self) -> None:
        from app.core.catalogo_erros import CodigoErro, ErroDeCliente
        from app.core.identificadores import chave_da_rota

        chave = montar_chave(
            c_uf="52", aamm="2607", cnpj=EXEMPLO_NT, modelo="55", serie=1, numero=1, c_nf="1"
        )
        assert chave_da_rota(chave.lower()) == chave
        with pytest.raises(ErroDeCliente) as erro:
            chave_da_rota("123")
        assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO

    def test_cnpj_do_leiaute_numerico(self) -> None:
        from app.core.catalogo_erros import CodigoErro, ErroDeCliente
        from app.core.identificadores import cnpj_do_leiaute_numerico

        assert cnpj_do_leiaute_numerico("11.222.333/0001-81", leiaute="X") == "11222333000181"
        with pytest.raises(ErroDeCliente) as erro:
            cnpj_do_leiaute_numerico(EXEMPLO_NT, leiaute="X")
        assert erro.value.codigo is CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO

    @pytest.mark.parametrize(
        ("informado", "gravado"),
        [
            ("12.abc.345/01de-35", "12ABC34501DE35"),
            ("11.222.333/0001-81", "11222333000181"),
            ("11222333000100", "11222333000100"),  # só dígitos: o cadastro nunca conferiu o DV
            (None, None),
        ],
    )
    def test_cnpj_do_prestador_no_cadastro(
        self, informado: str | None, gravado: str | None
    ) -> None:
        from app.tenants.schemas import TenantFiscalConfigIn

        config = TenantFiscalConfigIn(
            simples_nacional=True,
            regime_tributario=1,
            municipio_ibge="5208707",
            cnpj_prestador=informado,
        )
        assert config.cnpj_prestador == gravado

    def test_cnpj_do_prestador_com_letra_e_dv_errado_e_recusado(self) -> None:
        from app.tenants.schemas import TenantFiscalConfigIn

        with pytest.raises(ValueError, match="dígito verificador não confere"):
            TenantFiscalConfigIn(
                simples_nacional=True,
                regime_tributario=1,
                municipio_ibge="5208707",
                cnpj_prestador="12ABC34501DE36",
            )
