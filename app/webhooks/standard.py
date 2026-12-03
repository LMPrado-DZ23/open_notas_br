"""Assinatura de webhook no padrão **Standard Webhooks**, com rotação de segredo.

O padrão (https://www.standardwebhooks.com) é o que bibliotecas de vários provedores já verificam, então
aderir a ele evita que o DZ23 escreva o próprio verificador — e errar verificação de assinatura é o tipo de erro
que ninguém percebe até alguém forjar um evento.

O que o padrão define, e este módulo implementa:

| Item | Regra |
|---|---|
| Cabeçalhos | `webhook-id`, `webhook-timestamp`, `webhook-signature` |
| Mensagem assinada | `"{id}.{timestamp}.{corpo}"` |
| Assinatura | `v1,<base64(HMAC-SHA256(chave, mensagem))>` |
| Segredo | `whsec_<base64 da chave>` |
| Múltiplas assinaturas | separadas por **espaço** (permite rotação) |
| Tolerância | 5 minutos |

**Rotação com janela de convivência:** durante a troca, o emissor assina com o segredo novo **e** com o antigo, e
o receptor aceita qualquer um dos dois. A janela é de 72h: depois disso, só o novo vale. Sem a janela, rotacionar
segredo derruba a integração no minuto da troca; com janela infinita, o segredo vazado continua válido para
sempre.

O módulo legado (`app.webhooks.assinatura`) continua existindo e sendo enviado até o DZ23 migrar — o cabeçalho
`X-Notasbr-Signature` fica como ponte, e a ADR-012 registra a depreciação.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

PREFIXO = "whsec_"
CABECALHO_ID = "webhook-id"
CABECALHO_TIMESTAMP = "webhook-timestamp"
CABECALHO_ASSINATURA = "webhook-signature"
TOLERANCIA_SEGUNDOS = 300
JANELA_ROTACAO = timedelta(hours=72)


class AssinaturaInvalida(Exception):
    """Assinatura ausente, malformada, expirada ou incorreta."""


def gerar_segredo() -> str:
    """Segredo novo no formato do padrão: `whsec_` + base64 de 32 bytes."""
    return PREFIXO + base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def de_bytes(chave: bytes) -> str:
    """Formata uma chave crua no segredo do padrão.

    O cofre guarda a chave crua (32 bytes) porque ela já era usada assim pelo assinador legado. Derivar o
    `whsec_` na hora de assinar evita migração de dados e mantém os dois formatos funcionando durante a
    transição.
    """
    if not chave:
        raise AssinaturaInvalida("chave vazia")
    return PREFIXO + base64.b64encode(chave).decode("ascii")


def _chave(segredo: str) -> bytes:
    if not segredo.startswith(PREFIXO):
        raise AssinaturaInvalida(f"segredo precisa começar com {PREFIXO!r}")
    try:
        decodificada = base64.b64decode(segredo[len(PREFIXO) :], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AssinaturaInvalida("segredo não é base64 válido") from exc
    if not decodificada:
        raise AssinaturaInvalida("segredo vazio")
    return decodificada


def _mensagem(entrega_id: str, timestamp: int, corpo: bytes) -> bytes:
    return f"{entrega_id}.{timestamp}.".encode() + corpo


def assinar(segredo: str, corpo: bytes, *, entrega_id: str, timestamp: int) -> str:
    """Assinatura `v1,<base64>` de uma entrega."""
    if not entrega_id.strip():
        raise AssinaturaInvalida("webhook-id não pode ser vazio")
    if timestamp <= 0:
        raise AssinaturaInvalida("webhook-timestamp precisa ser positivo")
    digest = hmac.new(
        _chave(segredo), _mensagem(entrega_id, timestamp, corpo), hashlib.sha256
    ).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


def cabecalhos(
    segredos: str | tuple[str, ...],
    corpo: bytes,
    *,
    entrega_id: str,
    evento: str,
    timestamp: int | None = None,
) -> dict[str, str]:
    """Cabeçalhos do padrão. Aceita vários segredos (rotação) e junta as assinaturas com espaço."""
    momento = int(time.time()) if timestamp is None else timestamp
    lista = (segredos,) if isinstance(segredos, str) else segredos
    if not lista:
        raise AssinaturaInvalida("informe ao menos um segredo para assinar")
    assinaturas = " ".join(
        assinar(segredo, corpo, entrega_id=entrega_id, timestamp=momento) for segredo in lista
    )
    return {
        CABECALHO_ID: entrega_id,
        CABECALHO_TIMESTAMP: str(momento),
        CABECALHO_ASSINATURA: assinaturas,
        # Cabeçalho informativo: o padrão não define evento, mas o integrador precisa saber o que chegou.
        "webhook-event": evento,
        "Content-Type": "application/json",
        "User-Agent": "open_notas_br-webhook/2",
    }


def verificar(
    segredos: str | tuple[str, ...],
    corpo: bytes,
    *,
    entrega_id: str,
    timestamp: int | str,
    assinatura: str,
    agora: int | None = None,
    tolerancia: int = TOLERANCIA_SEGUNDOS,
) -> str:
    """Verifica a assinatura e devolve o segredo que conferiu.

    Devolver **qual** segredo conferiu é o que permite operar em rotação: o integrador sabe que a entrega ainda
    usa o antigo (e que pode removê-lo quando a janela fechar).
    """
    if not entrega_id.strip():
        raise AssinaturaInvalida("webhook-id ausente")
    try:
        momento = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise AssinaturaInvalida("webhook-timestamp não é inteiro") from exc

    atual = int(time.time()) if agora is None else agora
    if abs(atual - momento) > tolerancia:
        raise AssinaturaInvalida(
            f"assinatura fora da tolerância de {tolerancia}s (t={momento}, agora={atual}) — possível replay"
        )

    candidatas = [parte for parte in assinatura.split(" ") if parte.strip()]
    if not candidatas:
        raise AssinaturaInvalida("cabeçalho de assinatura vazio")

    lista = (segredos,) if isinstance(segredos, str) else segredos
    mensagem = _mensagem(entrega_id, momento, corpo)
    for segredo in lista:
        esperada = hmac.new(_chave(segredo), mensagem, hashlib.sha256).digest()
        esperada_b64 = base64.b64encode(esperada).decode("ascii")
        for candidata in candidatas:
            versao, _, valor = candidata.partition(",")
            if versao != "v1" or not valor:
                continue
            # Comparação em tempo constante: `==` vaza o prefixo correto pelo tempo de resposta.
            if hmac.compare_digest(esperada_b64, valor):
                return segredo

    raise AssinaturaInvalida("nenhuma assinatura conferiu")


@dataclass(frozen=True, slots=True)
class Rotacao:
    """Troca de segredo com janela de convivência.

    `ativa` enquanto a janela não fecha: as duas assinaturas são aceitas. Depois disso, só a nova.
    """

    anterior: str
    nova: str
    iniciada_em: datetime
    janela: timedelta = JANELA_ROTACAO

    def __post_init__(self) -> None:
        if self.anterior == self.nova:
            raise AssinaturaInvalida("rotação exige segredo novo diferente do anterior")
        _chave(self.anterior)
        _chave(self.nova)

    @property
    def fecha_em(self) -> datetime:
        return self.iniciada_em + self.janela

    def vencida(self, *, agora: datetime | None = None) -> bool:
        atual = agora or datetime.now(UTC)
        return atual >= self.fecha_em

    def segredos(self, *, agora: datetime | None = None) -> tuple[str, ...]:
        """Segredos válidos agora: os dois durante a janela, só o novo depois."""
        if self.vencida(agora=agora):
            return (self.nova,)
        return (self.nova, self.anterior)


__all__ = [
    "CABECALHO_ASSINATURA",
    "CABECALHO_ID",
    "CABECALHO_TIMESTAMP",
    "JANELA_ROTACAO",
    "PREFIXO",
    "TOLERANCIA_SEGUNDOS",
    "AssinaturaInvalida",
    "Rotacao",
    "assinar",
    "cabecalhos",
    "de_bytes",
    "gerar_segredo",
    "verificar",
]
