"""Logging estruturado em JSON.

Motivo de ser JSON: o serviço roda em container e o destino natural é agregador
de log. Texto livre com CNPJ e valores fiscais no meio é ruim de filtrar e pior
de auditar.

Regra de segurança: nada neste módulo formata conteúdo de certificado. O
`RedigirSegredos` existe para que, se algum campo sensível for passado por
engano, ele saia como `***` em vez de vazar para o disco.

Multiconsumidor (ADR 0015): `FiltroContexto`, instalado no destino por `configurar_logging`, põe em **toda** linha o
`consumidor_id` e o `tenant_id` da requisição (ou do trabalho do worker) em curso. É o que permite separar o log de
um consumidor do de outro sem depender de cada chamada lembrar de passar os dois.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.consumidores import contexto as contexto_consumidor
from app.core.erro_seguro import formatar_excecao
from app.core.trace import FiltroTrace

CAMPOS_SENSIVEIS = frozenset(
    {
        "senha",
        "password",
        "secret",
        "token",
        "api_key",
        "apikey",
        "master_encryption_key",
        "master_encryption_keys_anteriores",
        "pfx",
        "p12",
        "certificado",
        "private_key",
        "authorization",
    }
)

#: Bibliotecas cujo log, em INFO ou DEBUG, carrega **dado de cliente**, não só ruído:
#: - `sqlalchemy.engine`: em INFO grava cada SQL com os parâmetros (CNPJ, CPF, XML inteiro do documento);
#: - `signxml`: em DEBUG imprime o XML canonicalizado (emitente, destinatário, itens);
#: - `uvicorn.access`: a linha de acesso traz o caminho cru (chave de acesso, CNPJ) — o log da requisição
#:   (`app.main`) já registra o *template* da rota;
#: - `httpx`/`httpcore`: URL de cada chamada de saída (consulta de CNPJ, webhook do cliente);
#: - `PIL`: em DEBUG imprime os metadados (EXIF, blocos de texto) da imagem que o cliente enviou como logotipo;
#: Ficam em WARNING no mínimo, qualquer que seja o `LOG_LEVEL`: nenhum nível de diagnóstico as libera.
BIBLIOTECAS_QUE_VAZAM_DADO = (
    "sqlalchemy.engine",
    "sqlalchemy.engine.Engine",
    "signxml",
    "uvicorn.access",
    "httpx",
    "httpcore",
    "PIL",
)

_RESERVADOS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()) | {
    "asctime",
    "message",
    "taskName",
}


def _redigir(chave: str, valor: Any) -> Any:
    if chave.lower() in CAMPOS_SENSIVEIS:
        return "***"
    if isinstance(valor, (dict, list, tuple, set)):
        return "***"
    if isinstance(valor, bytes):
        return f"<{len(valor)} bytes>"
    return valor


class FiltroContexto(logging.Filter):
    """Acrescenta `consumidor_id` e `tenant_id` do contexto em curso a cada registro (nulos fora de contexto).

    Valor passado explicitamente em `extra` prevalece: quem registra sabe mais que o contexto (o worker que trata
    a entrega de outro tenant, por exemplo). Nunca descarta registro.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "consumidor_id", None) is None:
            consumidor = contexto_consumidor.atual()
            record.consumidor_id = str(consumidor) if consumidor else None
        if getattr(record, "tenant_id", None) is None:
            tenant = contexto_consumidor.tenant_atual()
            record.tenant_id = str(tenant) if tenant else None
        return True


class _SemTextoDeBiblioteca(logging.Formatter):
    """Exceção no log só com a pilha e o tipo; a mensagem fica para a do próprio `app` (`formatar_excecao`).

    Vale para `logger.exception`, `exc_info=True` e para o log de qualquer biblioteca que passe por este destino
    (uvicorn, arq, signxml...). O `str(exc)` de biblioteca pode levar dado de quem chamou (parâmetro de SQL, trecho de
    XML, CPF).
    """

    def formatException(self, ei: Any) -> str:
        return "" if ei[1] is None else formatar_excecao(ei[1])

    def format(self, record: logging.LogRecord) -> str:
        record.exc_text = (
            None  # o texto guardado por outro destino pode ter sido feito com `traceback`
        )
        return super().format(record)


class FormatadorJSON(_SemTextoDeBiblioteca):
    """Formata cada registro como uma linha JSON."""

    def format(self, record: logging.LogRecord) -> str:
        carga: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "nivel": record.levelname,
            "logger": record.name,
            "mensagem": record.getMessage(),
        }
        if record.exc_info:
            carga["excecao"] = self.formatException(record.exc_info)

        for chave, valor in record.__dict__.items():
            if chave in _RESERVADOS or chave.startswith("_"):
                continue
            carga[chave] = _redigir(chave, valor)

        return json.dumps(carga, ensure_ascii=False, default=str)


class FormatadorTexto(_SemTextoDeBiblioteca):
    """Formato curto para desenvolvimento no terminal."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-8s %(name)s %(message)s",
            datefmt="%H:%M:%S",
        )


def configurar_logging(nivel: str = "INFO", *, json_output: bool = True) -> None:
    """Configura o logger raiz uma vez, de forma idempotente."""
    raiz = logging.getLogger()
    raiz.setLevel(nivel.upper())

    for manipulador in list(raiz.handlers):
        raiz.removeHandler(manipulador)

    destino = logging.StreamHandler(sys.stdout)
    destino.addFilter(FiltroContexto())
    destino.setFormatter(FormatadorJSON() if json_output else FormatadorTexto())
    # `trace_id`/`request_id` em todo log de dentro da requisição, não só no log do middleware.
    destino.addFilter(FiltroTrace())
    raiz.addHandler(destino)
    # uvicorn e arq põem destino e formato próprios (com `traceback` inteiro): a exceção que a API deixa subir e a do
    # job do worker sairiam por eles, sem passar pelo formatador acima. Passam a subir para o destino único.
    for proprio in ("uvicorn", "uvicorn.error", "arq", "arq.worker", "arq.jobs"):
        registro = logging.getLogger(proprio)
        registro.handlers.clear()
        registro.propagate = True

    # Bibliotecas que falam demais em DEBUG.
    for ruidoso in ("asyncpg",):
        logging.getLogger(ruidoso).setLevel(max(logging.INFO, raiz.level))
    # Bibliotecas que escrevem dado da requisição ou do documento (ADR 0015, isolamento em logs; ver
    # `BIBLIOTECAS_QUE_VAZAM_DADO`). SQL no log só com `echo` explícito no engine.
    for verboso in BIBLIOTECAS_QUE_VAZAM_DADO:
        logging.getLogger(verboso).setLevel(max(logging.WARNING, raiz.level))
