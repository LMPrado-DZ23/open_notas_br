"""Chamadores do registro de serviços SOAP: as recusas que acontecem antes da rede.

- `recepcao_compactada.enviar` só aceita entrada de recepção compactada e documento assinado.
"""

from __future__ import annotations

import pytest
from app.core import recepcao_compactada, servicos_soap


class _SemRede:
    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise AssertionError("nada pode sair para a rede")


async def test_recepcao_compactada_recusa_entrada_que_nao_e_de_recepcao() -> None:
    with pytest.raises(ValueError, match="não é recepção compactada"):
        await recepcao_compactada.enviar(
            _SemRede(),
            url="https://exemplo.invalido/ws",
            xml_assinado=b"<eventoCTe><Signature/></eventoCTe>",
            servico=servicos_soap.CTE_RECEPCAO_EVENTO,
            rotulo="CT-e",
        )


async def test_recepcao_compactada_recusa_documento_sem_assinatura() -> None:
    with pytest.raises(ValueError, match="precisa estar assinado"):
        await recepcao_compactada.enviar(
            _SemRede(),
            url="https://exemplo.invalido/ws",
            xml_assinado=b"<CTe/>",
            servico=servicos_soap.CTE_RECEPCAO_SINC,
            rotulo="CT-e",
        )
