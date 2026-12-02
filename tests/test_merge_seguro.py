"""A decisão de merge é código: só libera com os checks obrigatórios verdes.

Testes da função pura `decidir` — o efeito colateral (`gh pr merge`) não roda aqui. O caso real que
motivou: PR #61 mergeado com `Testes e lint` reprovado porque a decisão vivia na cabeça de quem digitava.
"""

from __future__ import annotations

import pytest
from scripts.merge_seguro import EXIGIDOS, decidir, todas_concluidas


def _checks(**estados: str) -> list[dict[str, str]]:
    return [{"name": nome.replace("_", " "), "state": estado} for nome, estado in estados.items()]


class TestDecidir:
    def test_todos_verdes_libera(self) -> None:
        ok, motivo = decidir(
            _checks(Testes_e_lint="SUCCESS", Contrato_e_schemas_oficiais="SUCCESS")
        )
        assert ok is True
        assert "verdes" in motivo

    def test_check_reprovado_recusa(self) -> None:
        """O caso do PR #61: cobertura abaixo do piso e o merge seguindo adiante."""
        ok, motivo = decidir(
            _checks(Testes_e_lint="FAILURE", Contrato_e_schemas_oficiais="SUCCESS")
        )
        assert ok is False
        assert "FAILURE" in motivo

    def test_check_pendente_recusa(self) -> None:
        """'Ainda não registrou' nunca é 'pode mergear' — a lição do PR #50."""
        ok, motivo = decidir(
            _checks(Testes_e_lint="PENDING", Contrato_e_schemas_oficiais="SUCCESS")
        )
        assert ok is False
        assert "PENDING" in motivo

    def test_check_ausente_recusa(self) -> None:
        ok, motivo = decidir(_checks(Testes_e_lint="SUCCESS"))
        assert ok is False
        assert "ausentes" in motivo

    def test_lista_vazia_recusa(self) -> None:
        ok, motivo = decidir([], exigidos=EXIGIDOS)
        assert ok is False
        assert "ausentes" in motivo

    def test_estado_desconhecido_recusa(self) -> None:
        ok, _ = decidir(_checks(Testes_e_lint="ALGO_NOVO", Contrato_e_schemas_oficiais="SUCCESS"))
        assert ok is False

    @pytest.mark.parametrize("estado", ["FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"])
    def test_estados_de_falha_recusam(self, estado: str) -> None:
        ok, _ = decidir(_checks(Testes_e_lint="SUCCESS", Contrato_e_schemas_oficiais=estado))
        assert ok is False


class TestTodasConcluidas:
    def test_verdades_estao_concluidas(self) -> None:
        assert todas_concluidas(
            _checks(Testes_e_lint="SUCCESS", Contrato_e_schemas_oficiais="FAILURE")
        )

    @pytest.mark.parametrize(
        "estado", ["PENDING", "IN_PROGRESS", "QUEUED", "WAITING", "REQUESTED", "EXPECTED", ""]
    )
    def test_estado_pendente_nao_esta_concluido(self, estado: str) -> None:
        """O caso do PR #63: run recém-enfileirado aparecia como pendente e o merge seria recusado à toa."""
        assert (
            todas_concluidas(_checks(Testes_e_lint="SUCCESS", Contrato_e_schemas_oficiais=estado))
            is False
        )

    def test_lista_vazia_nao_esta_concluida(self) -> None:
        """O caso do PR #50: nenhum check registrado não pode ser lido como "concluído"."""
        assert todas_concluidas([]) is False
