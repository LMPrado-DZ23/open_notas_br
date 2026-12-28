"""PDF determinístico: o mesmo XML gera sempre os mesmos bytes.

Sem isto o ReportLab grava no PDF a hora da geração (`/CreationDate`, `/ModDate`) e um `/ID` no trailer que
deriva dessa hora — duas chamadas para o mesmo documento davam hashes diferentes, e o `ETag`/`X-Sha256` do
`/v2` não serviam para o cliente conferir o que guardou.

Aqui:

- a data do PDF é a **do documento**: `dhRecbto` do protocolo de autorização (na NFS-e, `dhProc`); sem
  protocolo, `dhEmi` (ou `dhEvento`); sem nenhuma, a época fixa do modo invariante do
  ReportLab (2000-01-01 UTC) — nunca o relógio;
- o canvas é criado em modo **invariante**, que tira os comentários com hora e faz o `/ID` do trailer ser o
  hash do próprio conteúdo (sem componente aleatório).

O momento vale para a geração em curso (`ContextVar`): `com_momento_do_xml` o define a partir do XML, e
`novo_canvas` — o único construtor de canvas dos geradores — o aplica.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from reportlab.lib.utils import TimeStamp

from app.danfe.marca_dagua import CanvasComMarca
from app.nfe.validacao import ErroValidacaoNFe, _parse_xml

#: Ordem de preferência da data do documento (namespace qualquer: NF-e, CT-e, MDF-e, NFS-e).
_CAMPOS_DE_DATA = (
    ".//{*}infProt/{*}dhRecbto",
    ".//{*}dhRecbto",
    # NFS-e: `dhProc` é o processamento pela autoridade, o equivalente ao recebimento do protocolo.
    ".//{*}dhProc",
    ".//{*}dhEmi",
    ".//{*}dhEvento",
)

_MOMENTO: ContextVar[datetime | None] = ContextVar("momento_do_documento", default=None)


def momento_do_xml(xml: bytes | str) -> datetime | None:
    """A data que o PDF deve carregar, lida do XML. `None` se não houver data legível."""
    # Parser seguro do projeto (sem DTD, sem entidades, sem rede; DOCTYPE recusado antes do parse).
    try:
        raiz = _parse_xml(
            xml.encode("utf-8") if isinstance(xml, str) else xml, contexto="representação"
        )
    except ErroValidacaoNFe:
        return None
    for caminho in _CAMPOS_DE_DATA:
        texto = (raiz.findtext(caminho) or "").strip()
        if not texto:
            continue
        try:
            valor = datetime.fromisoformat(texto)
        except ValueError:
            continue
        return valor if valor.tzinfo is not None else valor.replace(tzinfo=UTC)
    return None


@contextmanager
def com_momento_do_xml(xml: bytes | str) -> Iterator[None]:
    marca = _MOMENTO.set(momento_do_xml(xml))
    try:
        yield
    finally:
        _MOMENTO.reset(marca)


def _carimbo(momento: datetime) -> TimeStamp:
    carimbo = TimeStamp(invariant=1)
    epoca = int(momento.timestamp())
    tupla = time.gmtime(epoca)
    carimbo.t = epoca
    carimbo.lt = tupla
    carimbo.YMDhms = tuple(tupla)[:6]
    return carimbo


def novo_canvas(
    destino: Any, *, classe: type[CanvasComMarca] = CanvasComMarca, **opcoes: Any
) -> CanvasComMarca:
    """`canvas.Canvas` invariante, com a data do documento em curso (se houver) e a marca da situação dele."""
    pdf = classe(destino, invariant=1, **opcoes)
    momento = _MOMENTO.get()
    if momento is not None:
        pdf._doc._timeStamp = _carimbo(momento)
    return pdf


__all__ = ["com_momento_do_xml", "momento_do_xml", "novo_canvas"]
