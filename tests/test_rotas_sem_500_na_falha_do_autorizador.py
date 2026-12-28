"""Inventário pelo comportamento: nenhuma rota que alcança o autorizador devolve 500 quando ele falha.

O inventário estático (`test_inventario_autorizador_inacessivel.py`) acusa o `try` que trata a queda sem tratar o SOAP
Fault, mas não a rota sem `try` para a rede, nem a que trata só o circuito aberto (revisão fault3, M1: o `reconciliar`
da NF-e e da NFC-e). Aqui cada rota de `tests/seguranca_rotas.py` (todas as que recebem identificador, alcancem ou não o autorizador)
é chamada pelo dono do recurso com o autorizador respondendo SOAP Fault, caindo (tempo esgotado) e devolvendo HTML. A
resposta pode ser qualquer erro do catálogo, nunca 500.

Limite: só as rotas com identificador estão em `CASOS`; as de emissão sem identificador têm os testes próprios do Fault e
da queda em cada modelo.
"""

from __future__ import annotations

import pytest

from tests import seguranca_rotas
from tests.seguranca_rotas import CASOS, _chamar

cenario = seguranca_rotas.cenario

FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)
HTML = b"<html><body><h1>503 Service Unavailable</h1></body></html>"


class _Falha:
    def __init__(self, modo: str) -> None:
        self.modo = modo

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if self.modo == "queda":
            raise TimeoutError("sem resposta")
        return FAULT if self.modo == "fault" else HTML


@pytest.mark.parametrize("modo", ["fault", "queda", "html"])
async def test_nenhuma_rota_que_alcanca_o_autorizador_da_500(
    modo, cliente, app_teste, cenario
) -> None:
    # Toda rota com identificador: a que não alcança o autorizador também não pode dar 500, e assim nenhuma escapa por
    # chegar a ele por um caminho que a análise estática não vê.
    rotas = sorted(CASOS)
    falha = _Falha(modo)
    for dependencia in list(app_teste.dependency_overrides):
        if getattr(dependencia, "__name__", "").startswith("obter_transporte"):
            app_teste.dependency_overrides[dependencia] = lambda: falha
    com_500 = []
    for rota in rotas:
        caso = CASOS[rota]
        de_a, _inexistente = cenario["ids"][caso.recurso]
        try:
            resposta = await _chamar(cliente, rota, caso, de_a, cenario["cab_a"])
        except (
            Exception
        ) as exc:  # o cliente de teste repassa a exceção que o app não tratou (seria 500)
            com_500.append(f"{rota}: {type(exc).__name__}: {str(exc)[:160]}")
            continue
        if resposta.status_code == 500:
            com_500.append(f"{rota}: {resposta.status_code} {resposta.text[:160]}")
    assert com_500 == [], "\n".join(com_500)
