"""Eventos do CT-e OS (modelo 67): cancelamento (110111) e carta de correção (110110).

O XML do evento, a assinatura, os dois XSD e o envio são os do CT-e 57 (`app.cte.evento`): o MOC CT-e 4.00
§3.7.1 define os dois eventos para os modelos 57 e 67, com o mesmo `eventoCTe` e o mesmo serviço
`CTeRecepcaoEventoV4`. O registro à prova de repetição também é o mesmo, em `app.cte.evento_registro`, com as
regras e as fontes citadas lá (sequência §6.2.1/§6.4.1 O01, registro 135/134/136, duplicidade 631 §5 N16,
recusas 218 e 523 conferidas antes do envio, intenção gravada antes de transmitir, SOAP Fault como a queda: 504, com a intenção pendente).

Este módulo só fixa o perfil do CT-e OS: documento `cteos`, endpoint do modelo 67, mensagens "CT-e OS",
auditoria `cteos.evento` e circuito `cteos-evento`.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.core.resiliencia import executar
from app.cte import evento_registro as registro
from app.cte.evento_registro import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    SEQUENCIA_MAXIMA,
    Cancelamento,
    CartaCorrecao,
    EventoRegistrado,
    Pedido,
)
from app.cteos import MODELO
from app.cteos.autorizacao import CSTAT_AUTORIZADA
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP

TIPO_DOCUMENTO = TipoDocumento.CTE_OS.value

PERFIL = registro.PerfilEvento(
    tipo_documento=TIPO_DOCUMENTO,
    modelo=str(MODELO),
    rotulo="CT-e OS",
    acao_auditoria="cteos.evento",
    circuito="cteos-evento",
    status_autorizado=frozenset(CSTAT_AUTORIZADA) | {"AUTORIZADA"},
)


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ambiente: str | None = None,
    ao_reservar: Callable[[NfeEvento], None] | None = None,
    simulado: bool = False,
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoCTe`)."""
    # `travar` e `executar` são lidos deste módulo na hora da chamada: quem os troca aqui (teste) vale.
    return await registro.registrar(
        db,
        perfil=PERFIL,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        pedido=pedido,
        ambiente=ambiente,
        travar=travar,
        executar=executar,
        ao_reservar=ao_reservar,
        simulado=simulado,
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "PERFIL",
    "SEQUENCIA_MAXIMA",
    "Cancelamento",
    "CartaCorrecao",
    "EventoRegistrado",
    "Pedido",
    "registrar",
]
