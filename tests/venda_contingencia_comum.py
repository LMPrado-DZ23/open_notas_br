"""A venda nos dez documentos que o `/v2` emite off-line, num roteiro só: emitir, regularizar, consultar e o que
acontece enquanto o autorizador (dublê) responde. Nada sai da máquina."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from tests import contrato_v2_transportes_comum as transportes
from tests.contingencia_v2_comum import (
    Autoridade,
    cadastrar_endpoints,
    corpo_em_contingencia,
    emitir,
    recusa,
    rota,
)
from tests.contrato_v2_comum import pedido, pedido_nfce
from tests.test_contrato_v2_transportes import _offline
from tests.test_v2_contingencia_servicos import CASOS
from tests.test_v2_contingencia_servicos import Autoridade as AutoridadeDeServico
from tests.test_v2_contingencia_worker import ProcessoCaiu

SERVICOS = {caso.slug: caso for caso in CASOS}
MODELOS = (*SERVICOS, *transportes.MODELOS, "nfe", "nfce")
_SEM_ENVIO = (b"consSit", b"<envEvento", b"consStatServ")


class Cena:
    """Um tenant emitindo num modelo com contingência off-line (FS-DA na NF-e)."""

    def __init__(self, cliente, tenant: dict[str, Any], modelo: str, autoridade: Any) -> None:
        self.cliente, self.tenant, self.modelo, self.autoridade = (
            cliente,
            tenant,
            modelo,
            autoridade,
        )
        #: Envios que chegaram ao autorizador.
        self.envios = 0
        self.consultas = 0
        #: Corre uma vez, com o próximo envio na rede e antes da resposta.
        self.durante: Callable[[], Awaitable[Any]] | None = None
        #: O processo cai no próximo envio: depois de o autorizador receber (`True`) ou antes (`False`).
        self.queda: bool | None = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if any(marca in corpo for marca in _SEM_ENVIO):
            self.consultas += 1
            return await self.autoridade(url=url, corpo=corpo, timeout_s=timeout_s)
        self.envios += 1
        gancho, self.durante = self.durante, None
        queda, self.queda = self.queda, None
        if gancho is not None:
            await gancho()
        if queda is False:
            raise ProcessoCaiu
        if queda and self.modelo in ("nfe", "nfce"):
            self.autoridade.envio = self.autoridade.recebe_e_cai
            with pytest.raises(TimeoutError):
                await self.autoridade(url=url, corpo=corpo, timeout_s=timeout_s)
            self.autorizar()
            raise ProcessoCaiu
        resposta: bytes = await self.autoridade(url=url, corpo=corpo, timeout_s=timeout_s)
        if queda:
            if self.modelo in SERVICOS:
                caso, dublê = SERVICOS[self.modelo], self.autoridade
                dublê.consulta = lambda _corpo: caso.comum.ret_cons_sit(dublê.chave)
            raise ProcessoCaiu
        return resposta

    def recusar(self, cstat: str | None = None) -> None:
        if self.modelo in SERVICOS:
            caso = SERVICOS[self.modelo]
            self.autoridade.envio = lambda corpo: caso.ret(
                caso.comum.chave_do_envio(corpo), cstat=cstat or "610", com_protocolo=False
            )
        elif self.modelo in transportes.MODELOS:
            self.autoridade.cstat = cstat or "203"
        else:
            self.autoridade.envio = recusa(cstat or "203")

    def autorizar(self) -> None:
        if self.modelo in SERVICOS:
            self.autoridade.envio = self.autoridade.autoriza
        elif self.modelo in transportes.MODELOS:
            self.autoridade.cstat = "100"
        else:
            self.autoridade.envio = Autoridade().envio

    def corpo(self, *, offline: bool = False, **extra: Any) -> dict[str, Any]:
        if self.modelo in SERVICOS:
            corpo: dict[str, Any] = SERVICOS[self.modelo].corpo("2" if offline else "1", **extra)
            return corpo
        if self.modelo in transportes.MODELOS:
            montar = _offline if offline else transportes.pedido
            return montar(self.modelo, **extra)
        if offline:
            return corpo_em_contingencia(
                self.modelo, {"nfe": "5", "nfce": "9"}[self.modelo], **extra
            )
        feito: dict[str, Any] = {"nfe": pedido, "nfce": pedido_nfce}[self.modelo](
            ambiente="homologacao", **extra
        )
        return feito

    async def emitir(self, *, offline: bool = False, **extra: Any):
        corpo = self.corpo(offline=offline, **extra)
        return corpo["referencia"], await emitir(self.cliente, self.tenant, self.modelo, corpo)

    async def acao(self, referencia: str, nome: str):
        return await rota(self.cliente, self.tenant, self.modelo, referencia, f"/{nome}")

    async def ler(self, referencia: str) -> dict[str, Any]:
        resposta = await rota(self.cliente, self.tenant, self.modelo, referencia)
        assert resposta.status_code == 200, resposta.text
        lido: dict[str, Any] = resposta.json()
        return lido

    async def irma_rejeitada(self) -> tuple[str, str]:
        """A normal rejeitada (A) e a off-line que a substitui (B), rejeitada na transmissão posterior."""
        self.recusar()
        a, resposta = await self.emitir()
        assert resposta.json().get("estado") == "rejeitado", resposta.text
        b, resposta = await self.emitir(offline=True, substitui_referencia=a)
        assert resposta.json().get("estado") == "em_contingencia", resposta.text
        assert (await self.acao(b, "regularizar")).json()["estado"] == "rejeitado"
        self.autorizar()
        return a, b

    async def cair_no_reenvio(self, referencia: str, *, recebido: bool) -> None:
        """O processo morre com o reenvio na rede: nada depois do envio corre."""
        self.queda = recebido
        with pytest.raises(BaseExceptionGroup):
            await self.acao(referencia, "regularizar")


async def montar(cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str) -> Cena:
    if modelo in SERVICOS:
        tenant = await SERVICOS[modelo].tenant(cliente, sessao_db)
        cena = Cena(cliente, tenant, modelo, AutoridadeDeServico(SERVICOS[modelo]))
    elif modelo in transportes.MODELOS:
        dublê = await transportes.preparar(sessao_db, transporte_falso)
        cena = Cena(cliente, tenant_pronto, modelo, dublê)
    else:
        await cadastrar_endpoints(sessao_db)
        cena = Cena(cliente, tenant_pronto, modelo, Autoridade())
    transporte_falso["impl"] = cena
    return cena


__all__ = ["MODELOS", "SERVICOS", "Cena", "ProcessoCaiu", "montar"]
