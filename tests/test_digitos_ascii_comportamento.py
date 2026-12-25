"""Dígito de outro alfabeto é recusado onde o leiaute pede `0-9` (CEP, município, recibo, lote, NSU, protocolo).

Complementa o inventário (`tests/test_digitos_ascii_inventario.py`), que prova que não sobrou `isdigit()` nem `\\d`
sem exceção: aqui se exercita a recusa em alguns dos pontos trocados. Cada valor vem em três formas: ASCII (passa),
árabe-índico e largura total (recusados).
"""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Callable

import pytest
from app.api.v1.credenciais import CredencialIn
from app.contrato_v2.pedido import DestinatarioV2In
from app.nfe.evento import cancelamento, montar_env_evento
from app.nfe.recibo import montar_consReciNFe
from app.nfe.validacao import ErroValidacaoNFe
from app.recebidos.repositorio import CursorInvalido, decodificar_cursor
from pydantic import ValidationError

ARABE_INDICO = "\u0663"  # ٣, `isdigit()` e `\d` verdadeiros
LARGURA_TOTAL = "\uff13"  # 3 em largura total, idem
OUTROS = [ARABE_INDICO, LARGURA_TOTAL]


def _numero(tamanho: int, digito: str = "3") -> str:
    return digito * tamanho


def _credencial(valor: str) -> None:
    CredencialIn(codigo_ibge=valor)


def _cep_do_destinatario(valor: str) -> None:
    DestinatarioV2In(indIEDest="9", cep=valor)


def _recibo(valor: str) -> None:
    montar_consReciNFe(recibo=valor, ambiente="2")


def _lote_de_evento(valor: str) -> None:
    montar_env_evento([b"<evento/>"], id_lote=valor)


def _cursor(valor: str) -> None:
    bruto = f"{valor}:{uuid.uuid4()}".encode()
    decodificar_cursor(base64.urlsafe_b64encode(bruto).decode())


def _protocolo_do_cancelamento(valor: str) -> None:
    cancelamento(
        chave="3" * 44,
        cnpj="12345678000195",
        protocolo=valor,
        justificativa="justificativa com mais de quinze caracteres",
        tp_amb="2",
    )


# (nome, função, tamanho do número válido, o que a recusa levanta)
PONTOS: list[tuple[str, Callable[[str], None], int, type[BaseException]]] = [
    ("codigo_ibge da credencial", _credencial, 7, ValidationError),
    ("cep do destinatário v2", _cep_do_destinatario, 8, ValidationError),
    ("recibo da consulta", _recibo, 15, ErroValidacaoNFe),
    ("idLote do evento", _lote_de_evento, 15, ErroValidacaoNFe),
    ("NSU do cursor", _cursor, 15, CursorInvalido),
    ("protocolo do cancelamento", _protocolo_do_cancelamento, 15, ErroValidacaoNFe),
]


@pytest.mark.parametrize(("nome", "ponto", "tamanho", "erro"), PONTOS, ids=[p[0] for p in PONTOS])
def test_ascii_passa_e_outro_alfabeto_e_recusado(
    nome: str, ponto: Callable[[str], None], tamanho: int, erro: type[BaseException]
) -> None:
    ponto(_numero(tamanho))
    for outro in OUTROS:
        with pytest.raises(erro):
            ponto(_numero(tamanho, outro))


def test_o_detector_de_unicode_do_teste_pega_o_que_o_python_aceita() -> None:
    """O defeito existe: `isdigit()` e `\\d` aceitam estes caracteres."""
    for caractere in OUTROS:
        assert caractere.isdigit()
        assert re.fullmatch(r"\d", caractere)
        assert not caractere.isascii()
