"""Trava do cliente real de autorizador: com `ENVIRONMENT=test` ou `NFSE_ADAPTER=mock`, nenhum é montado.

Autorizador real é toda borda fiscal de fora: SEFIN Nacional e ADN (NFS-e), o webservice municipal ABRASF, a SEFAZ
e o Ambiente Nacional por SOAP (NF-e, NFC-e, CT-e, MDF-e e os demais) e o Integra Contador (Serpro). O cinto de
`tests/conftest.py` (`NFSE_ADAPTER=mock`) só valia para quem passava pela fábrica de adaptadores; quem montava o
cliente direto (`adapter or SefinNacionalClient(...)`) falava com a SEFIN de homologação dentro de um teste. Aqui a
recusa é no ponto comum de cada borda (`app.nfse.transport.criar_cliente`,
`app.nfe.transporte.TransporteHTTP.enviar` sem cliente injetado e fora do loopback, `app.integra_contador.servico.transporte_real`), com o código que pediu.

Produção não muda: `ENVIRONMENT=production` com o adaptador real monta o cliente real.
"""

from __future__ import annotations

import ipaddress
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import Settings, get_settings

_ESTE_ARQUIVO = Path(__file__).resolve()
_RAIZ_APP = _ESTE_ARQUIVO.parent.parent


class RedeRealBloqueada(RuntimeError):
    """Cliente real de autorizador pedido num processo de teste ou com o dublê configurado."""


def bloqueada(conf: Settings) -> bool:
    return conf.environment == "test" or conf.nfse_adapter == "mock"


def _quem_montou() -> str:
    """As chamadas do `app` que levaram até aqui, da mais próxima para a mais distante (sem esta função)."""
    quadros = [
        f"{Path(q.filename).resolve().relative_to(_RAIZ_APP.parent).as_posix()}:{q.lineno} ({q.name})"
        for q in reversed(traceback.extract_stack()[:-2])
        if Path(q.filename).resolve().is_relative_to(_RAIZ_APP)
        and Path(q.filename).resolve() != _ESTE_ARQUIVO
    ]
    return " <- ".join(quadros[:4]) or "fora do app"


def _no_loopback(destino: str) -> bool:
    host = urlsplit(destino).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def exigir_rede_real(borda: str, *, destino: str | None = None) -> None:
    """Recusa o cliente real de `borda` com `ENVIRONMENT=test` ou `NFSE_ADAPTER=mock`.

    Com `destino` (o pedido já tem endereço), o loopback passa: não é autorizador, é o servidor do próprio teste.
    """
    conf = get_settings()
    if bloqueada(conf) and not (destino is not None and _no_loopback(destino)):
        para = f" para {destino}" if destino else ""
        raise RedeRealBloqueada(
            f"cliente real de {borda}{para} recusado (ENVIRONMENT={conf.environment}, "
            f"NFSE_ADAPTER={conf.nfse_adapter}): use o dublê. Montado por {_quem_montou()}"
        )


__all__ = ["RedeRealBloqueada", "bloqueada", "exigir_rede_real"]
