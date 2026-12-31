"""Recepção de eventos da SVRS: o endereço único dos eventos que ela autoriza para NF-e de qualquer UF."""

from __future__ import annotations

from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

AUTORIZADOR_SVRS: Final = "SVRS"
MODELO_NFE: Final = "55"


async def url_de_eventos(sessao: AsyncSession, *, ambiente: str, motivo: str) -> str:
    """A única URL das linhas de `NFeRecepcaoEvento` do modelo 55 com `autorizador = 'SVRS'`.

    Sem linha, ou com URLs diferentes entre as linhas (tabela incoerente), recusa: não escolhe host (A4).
    """
    urls = set(
        await sessao.scalars(
            select(WebserviceSefaz.url).where(
                WebserviceSefaz.modelo == MODELO_NFE,
                WebserviceSefaz.ambiente == ambiente,
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.autorizador == AUTORIZADOR_SVRS,
            )
        )
    )
    if len(urls) != 1:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint único de eventos da SVRS no ambiente {ambiente} ({len(urls)} cadastrado(s)): {motivo} e "
                "o host não é inventado"
            ),
        )
    return urls.pop()


__all__ = ["AUTORIZADOR_SVRS", "url_de_eventos"]
