"""Campo de CNPJ que recebe CPF digitado: a mensagem de formato diz o tamanho, não o valor.

CPF com pontuação tem 14 posições, e sem ela, 11: caem no mesmo "precisa ter 14 dígitos" do CNPJ. CNPJ bem formado
(14 dígitos ou o alfanumérico) pode aparecer; qualquer outra coisa entra só como "recebido com N posições", o texto
que `claude/nfe-conteudo-2` já usa em `app/nfe/epec.py` e `app/nfe/identidade.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app.core.erro_seguro import cnpj_recebido

CPF = "123.456.789-09"
CPF_SO_DIGITOS = "12345678909"
CHAVE = "52261211222333000181550010000000011000000019"
CNPJ = "11222333000181"


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        (CNPJ, f"(recebido {CNPJ!r})"),
        ("12ABC34501DE35", "(recebido '12ABC34501DE35')"),
        (CPF, "(recebido com 14 posições)"),
        (CPF_SO_DIGITOS, "(recebido com 11 posições)"),
        ("12abc34501de35", "(recebido com 14 posições)"),
        ("", "(recebido com 0 posições)"),
        ("1122233300018", "(recebido com 13 posições)"),
        (
            11222333000181,
            "(recebido 11222333000181)".replace("11222333000181", repr("11222333000181")),
        ),
    ],
)
def test_cnpj_recebido(valor: Any, esperado: str) -> None:
    assert cnpj_recebido(valor) == esperado


def _epec(campo: str) -> Callable[[str], None]:
    from tests.test_nfe_epec import evento

    return lambda valor: evento(**{campo: valor})


def _dfe(valor: str) -> None:
    from app.nfe.dfe import _base

    _base(cnpj=valor, ambiente="2", uf=None)


def _cte(valor: str) -> None:
    from app.cte.evento import _cabecalho_evento

    _cabecalho_evento(chave=CHAVE, tipo="110111", cnpj=valor, n_seq=1, ambiente="2", dh_evento=None)


def _manifestacao(valor: str) -> None:
    from app.nfe.manifestacao import montar_evento

    montar_evento(chave=CHAVE, cnpj=valor, tipo="210200", ambiente="2")


def _cancelamento(valor: str) -> None:
    from app.nfe.evento import cancelamento

    cancelamento(
        chave=CHAVE, cnpj=valor, protocolo="123456789012345", justificativa="x" * 20, tp_amb="2"
    )


def _inutilizacao(valor: str) -> None:
    from app.nfe.inutilizacao import montar_inutilizacao

    montar_inutilizacao(
        cuf="52",
        ano="26",
        cnpj=valor,
        modelo="55",
        serie=1,
        numero_inicial=1,
        numero_final=1,
        justificativa="x" * 20,
        tp_amb="2",
    )


def _evento_rtc(valor: str) -> None:
    from app.nfe.eventos_rtc import EVENTOS, montar_evento

    montar_evento(tipo=next(iter(EVENTOS)), chave=CHAVE, cnpj=valor, uf="GO", ambiente="2")


def _nfse_pedido(valor: str) -> None:
    from app.nfse.evento import PedidoCancelamento

    PedidoCancelamento(
        chave="1" * 50, cnpj_autor=valor, c_motivo="1", x_motivo="x" * 20, ambiente="2"
    ).validar()


def _nfse_catalogo(valor: str) -> None:
    from app.nfse.eventos_tipos import construir_evento

    construir_evento(
        "101101",
        chave="1" * 50,
        cnpj_autor=valor,
        campos={},
        ambiente="2",
        dh_evento="2026-12-15T10:00:00+00:00",
    )


PONTOS: list[tuple[str, Callable[[str], None]]] = [
    ("epec cnpj", _epec("cnpj")),
    ("epec dest_cnpj", _epec("dest_cnpj")),
    ("dfe", _dfe),
    ("cte evento", _cte),
    ("manifestação", _manifestacao),
    ("evento nfe", _cancelamento),
    ("inutilização", _inutilizacao),
    ("evento rtc", _evento_rtc),
    ("nfse pedido", _nfse_pedido),
    ("nfse catálogo", _nfse_catalogo),
]


@pytest.mark.parametrize(("nome", "ponto"), PONTOS, ids=[p[0] for p in PONTOS])
@pytest.mark.parametrize("cpf", [CPF, CPF_SO_DIGITOS], ids=["com_mascara", "so_digitos"])
def test_cpf_no_campo_de_cnpj_nao_volta_na_mensagem(
    nome: str, ponto: Callable[[str], None], cpf: str
) -> None:
    try:
        ponto(cpf)
    except Exception as erro:  # cada ponto tem a sua exceção de domínio
        texto = str(erro)
    else:
        raise AssertionError(f"{nome}: o CPF no campo de CNPJ foi aceito")

    assert f"recebido com {len(cpf)} posições" in texto, nome
    assert CPF not in texto and CPF_SO_DIGITOS not in texto, "o CPF não pode voltar"


class TestInteressadoDeOutraBase:
    """`cnpj`/`interessado` do pedido de consulta: o certificado ativo é 11222333000181; o recebido, outro."""

    @staticmethod
    def _certificado(monkeypatch: pytest.MonkeyPatch, modulo: Any) -> None:
        from types import SimpleNamespace

        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            return SimpleNamespace(cnpj=CNPJ)

        monkeypatch.setattr(modulo.certificados, "ativo", ativo)

    async def _chamar(self, modulo: Any, nome: str, valor: str) -> str:
        from types import SimpleNamespace

        from app.core.catalogo_erros import ErroDeCliente

        with pytest.raises(ErroDeCliente) as erro:
            await getattr(modulo, nome)(object(), SimpleNamespace(id=1), cnpj=valor)
        return erro.value.detalhe

    @pytest.mark.parametrize(
        ("modulo", "funcao"),
        [
            ("app.api.v1.transportes_mdfe_nao_encerrados", "interessado_do_certificado"),
            ("app.api.v2.recebidos", "_interessado"),
        ],
    )
    async def test_cpf_digitado_nao_volta_e_cnpj_bem_formado_de_outra_base_pode(
        self, monkeypatch: pytest.MonkeyPatch, modulo: str, funcao: str
    ) -> None:
        import importlib

        alvo = importlib.import_module(modulo)
        self._certificado(monkeypatch, alvo)

        com_cpf = await self._chamar(alvo, funcao, CPF)
        assert "recebido com 14 posições" in com_cpf and CPF not in com_cpf

        outra_base = await self._chamar(alvo, funcao, "11444777000161")
        assert "11444777000161" in outra_base, (
            "CNPJ bem formado de outra base ajuda a achar o engano"
        )


class TestErroDeValidacaoDeCampoDeCnpj:
    def _erro(
        self, valor: Any, loc: tuple[str, ...] = ("body", "emitente", "cnpj")
    ) -> dict[str, Any]:
        return {"type": "x", "loc": loc, "msg": "m", "input": valor, "ctx": {"min_length": 14}}

    def test_cpf_no_campo_de_cnpj_perde_o_input(self) -> None:
        from app.main import _sem_dado_de_pessoa

        for valor in (CPF, CPF_SO_DIGITOS, "12abc34501de35", None, {"cnpj": CPF}):
            assert "input" not in _sem_dado_de_pessoa(self._erro(valor)), valor
        assert "input" not in _sem_dado_de_pessoa(self._erro(CPF, ("query", "interessado")))

    def test_cnpj_bem_formado_e_outros_campos_ficam(self) -> None:
        from app.main import _sem_dado_de_pessoa

        erro = self._erro(CNPJ)
        assert _sem_dado_de_pessoa(erro) == erro
        outro = self._erro(CPF, ("body", "valor_total"))
        assert _sem_dado_de_pessoa(outro) == outro
