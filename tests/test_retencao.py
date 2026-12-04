"""Retenção fiscal: o prazo tem que casar com a **letra** da fonte, não com a minha memória.

O teste mais importante aqui não é de código: é o que lê o arquivo oficial do CTN e confere que o art. 173 diz
"5 (cinco) anos". Se a fonte mudar (ou se eu tiver citado errado), quebra aqui — e não numa conversa com o fisco.
"""

from __future__ import annotations

import html
import re
from datetime import date
from pathlib import Path

import pytest
from app.core.retencao import (
    ARQUIVO_AJUSTE,
    ARQUIVO_CTN,
    PRAZO_DECADENCIAL_ANOS,
    SHA256_CTN,
    data_limite_guarda,
    deve_guardar,
    motivo_da_recusa,
    pode_eliminar,
    sha256_ctn,
)


def _texto(caminho: str) -> str:
    """Decodifica tentando UTF-8 antes de latin-1.

    O CTN do Planalto vem em latin-1 e o Ajuste SINIEF em UTF-8: fixar um encoding só faz um dos dois virar
    mojibake e o teste falhar por motivo que não é o que ele quer provar.
    """
    bruto = Path(caminho).read_bytes()
    try:
        texto = bruto.decode("utf-8")
    except UnicodeDecodeError:
        texto = bruto.decode("latin-1", errors="replace")
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", texto)))


class TestFonte:
    def test_ctn_confere_o_hash_registrado(self) -> None:
        """Conteúdo diferente = fonte diferente.

        Compara com fim de linha normalizado: o git reescreve CRLF no checkout e o byte cru diverge entre Windows e
        Linux — armadilha que já custou um CI vermelho neste projeto.
        """
        assert sha256_ctn() == SHA256_CTN

    def test_art_173_fala_em_cinco_anos(self) -> None:
        texto = _texto(ARQUIVO_CTN)
        trecho = texto[texto.find("Art. 173") : texto.find("Art. 173") + 260]
        assert "5 (cinco) anos" in trecho
        assert PRAZO_DECADENCIAL_ANOS == 5

    def test_ajuste_sinief_remete_a_legislacao_tributaria(self) -> None:
        """O ajuste **não** fixa o número: remete à lei. É o encadeamento que sustenta a citação."""
        texto = _texto(ARQUIVO_AJUSTE)
        assert "prazo decadencial estabelecido pela legislação tributária" in texto

    def test_art_195_fala_em_exibir_documentos(self) -> None:
        texto = _texto(ARQUIVO_CTN)
        trecho = texto[texto.find("Art. 195") : texto.find("Art. 195") + 400]
        assert "arquivos, documentos" in trecho


class TestPrazo:
    @pytest.mark.parametrize(
        ("emissao", "esperado"),
        [
            (date(2026, 12, 31), date(2032, 1, 1)),
            (date(2026, 1, 1), date(2032, 1, 1)),
            (date(2020, 6, 15), date(2026, 1, 1)),
        ],
    )
    def test_data_limite(self, emissao: date, esperado: date) -> None:
        assert data_limite_guarda(emissao) == esperado

    def test_um_dia_antes_ainda_guarda(self) -> None:
        assert deve_guardar(date(2026, 5, 10), hoje=date(2031, 12, 31)) is True
        assert pode_eliminar(date(2026, 5, 10), hoje=date(2031, 12, 31)) is False

    def test_no_limite_ja_pode_eliminar(self) -> None:
        assert pode_eliminar(date(2026, 5, 10), hoje=date(2032, 1, 1)) is True
        assert deve_guardar(date(2026, 5, 10), hoje=date(2032, 1, 1)) is False

    def test_sem_data_de_referencia_usa_hoje(self) -> None:
        """Documento de 1990 não está mais no prazo; o padrão não pode ser "guardar tudo para sempre"."""
        assert pode_eliminar(date(1990, 1, 1)) is True

    def test_motivo_cita_dispositivo_e_data(self) -> None:
        motivo = motivo_da_recusa(date(2026, 5, 10))
        assert "CTN art. 173" in motivo
        assert "2032-01-01" in motivo
        assert "2026-05-10" in motivo
