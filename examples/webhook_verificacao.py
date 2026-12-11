"""Verificação de webhook do open_notas_br — exemplo executável, sem dependência.

Rode:

    python examples/webhook_verificacao.py            # demonstra três casos e o resultado
    python examples/webhook_verificacao.py --self-test # só os asserts (usado no CI)

O servidor envia:

    X-Notasbr-Signature: t=<epoch>,v1=<hmac_sha256_hex>
    X-Notasbr-Event: nota.autorizada
    X-Notasbr-Delivery: <uuid>

O que é assinado é `"{t}.{corpo}"` — o timestamp entra na mensagem. Sem ele, um corpo capturado pode ser
reenviado para sempre com a assinatura ainda correta. Por isso a verificação tem duas checagens
independentes: **dentro da janela** (300 s) e **HMAC em tempo constante**.
"""

from __future__ import annotations

import hashlib
import hmac
import sys
import time

#: Mesma tolerância usada pelo servidor (`app/webhooks/assinatura.py`).
TOLERANCIA_SEGUNDOS = 300
CABECALHO = "X-Notasbr-Signature"


class AssinaturaInvalida(Exception):
    """Assinatura ausente, malformada, expirada ou incorreta."""


def assinar(segredo: bytes, corpo: bytes, *, timestamp: int) -> str:
    """HMAC-SHA256 hexadecimal de `timestamp.corpo`."""
    return hmac.new(segredo, f"{timestamp}.".encode("ascii") + corpo, hashlib.sha256).hexdigest()


def verificar(
    segredo: bytes,
    corpo: bytes,
    cabecalho: str,
    *,
    agora: int | None = None,
    tolerancia: int = TOLERANCIA_SEGUNDOS,
) -> None:
    """Valida o cabeçalho; levanta `AssinaturaInvalida` se não conferir.

    Duas falhas distintas, com mensagens distintas: janela de tempo (replay) e HMAC (forja). Misturar as
    duas faz o suporte investigar a coisa errada.
    """
    partes: dict[str, str] = {}
    # Na rotação do segredo o cabeçalho traz um `v1` por segredo válido: vale qualquer um.
    assinaturas: list[str] = []
    for item in (cabecalho or "").split(","):
        if "=" in item:
            chave, valor = item.split("=", 1)
            partes[chave.strip()] = valor.strip()
            if chave.strip() == "v1":
                assinaturas.append(valor.strip())

    if "t" not in partes or not assinaturas:
        raise AssinaturaInvalida("cabeçalho sem `t` ou `v1`")

    try:
        momento = int(partes["t"])
    except ValueError as exc:
        raise AssinaturaInvalida("timestamp não é inteiro") from exc

    atual = int(time.time()) if agora is None else agora
    if abs(atual - momento) > tolerancia:
        raise AssinaturaInvalida(
            f"fora da janela de {tolerancia}s (t={momento}, agora={atual}) — possível replay"
        )

    esperada = assinar(segredo, corpo, timestamp=momento)
    # `compare_digest` compara em tempo constante: `==` vaza o prefixo correto pelo tempo de resposta.
    if not any([hmac.compare_digest(esperada, v1) for v1 in assinaturas]):
        raise AssinaturaInvalida("HMAC não confere")


def _self_test() -> int:
    segredo = b"segredo-de-teste"
    corpo = b'{"evento":"nota.autorizada","invoice_id":"abc"}'
    momento = 1_800_000_000

    cabecalho_ok = f"t={momento},v1={assinar(segredo, corpo, timestamp=momento)}"
    verificar(segredo, corpo, cabecalho_ok, agora=momento)

    casos = {
        "corpo alterado": (segredo, b'{"evento":"outro"}', cabecalho_ok, momento),
        "segredo errado": (b"outro-segredo", corpo, cabecalho_ok, momento),
        "expirado": (segredo, corpo, cabecalho_ok, momento + TOLERANCIA_SEGUNDOS + 1),
        "sem v1": (segredo, corpo, f"t={momento}", momento),
    }
    for nome, (s, c, cab, agora) in casos.items():
        try:
            verificar(s, c, cab, agora=agora)
        except AssinaturaInvalida:
            print(f"ok  rejeitou: {nome}")
        else:
            print(f"FALHOU  aceitou: {nome}")
            return 1

    print("ok  aceitou assinatura válida")
    return 0


def _demonstracao() -> int:
    segredo = b"segredo-do-tenant"
    corpo = b'{"evento":"nota.autorizada","invoice_id":"abc"}'
    momento = int(time.time())
    cabecalho = f"t={momento},v1={assinar(segredo, corpo, timestamp=momento)}"

    print(f"{CABECALHO}: {cabecalho}")
    verificar(segredo, corpo, cabecalho)
    print("aceito")

    try:
        verificar(segredo, corpo + b" ", cabecalho)
    except AssinaturaInvalida as exc:
        print(f"rejeitado (corpo diferente): {exc}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_self_test() if "--self-test" in sys.argv else _demonstracao())
