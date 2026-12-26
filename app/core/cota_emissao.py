"""Cota de emissão: protege a rota que **gasta** (chamada ao autorizador, assinatura, numeração).

Por que só na emissão, e não no middleware global: ligar o limitador em todas as rotas muda o comportamento de
todo o `/v1` de uma vez e exige uma cota global medida em carga (F15). A emissão é diferente — cada chamada custa
uma transmissão ao autorizador e consome número de série. É onde o abuso dói **hoje**, e onde o número pode ser
escolhido com base em fato: uma empresa emite no máximo algumas centenas de notas por hora, e o limite padrão de
120 por minuto por tenant fica muito acima disso e muito abaixo de um laço acidental.

A cota é por **tenant**, nunca por IP: NAT agrupa empresas distintas e proxy distribui a mesma empresa.

Falha do storage é **fechada**: sem conseguir contar, a emissão é recusada com 503 `Retry-After` — não se emite
documento fiscal sem saber se a cota foi respeitada. `EmissaoCota.indisponivel` distingue "cota" de "limitador
fora", para o cliente saber se tenta de novo em segundos ou em minutos.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.consumidores import contexto as contexto_consumidor
from app.core.ratelimit import (
    ArmazenamentoContagem,
    ArmazenamentoMemoria,
    ArmazenamentoRedis,
    Limitador,
)

#: Padrão: 120 emissões por minuto por tenant. Justificativa acima; ajustável por ambiente.
LIMITE_EMISSAO_POR_MINUTO = 120
JANELA_S = 60
PREFIXO = "rl:emissao:"


class CotaDeEmissaoExcedida(Exception):
    """O tenant passou da cota de emissão na janela."""

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"cota de emissão excedida; tente em {retry_after_s}s")
        self.retry_after_s = retry_after_s


class LimitadorIndisponivel(Exception):
    """O storage do limitador falhou e a política é falhar fechada."""

    def __init__(self, retry_after_s: int) -> None:
        super().__init__("limitador de emissão indisponível")
        self.retry_after_s = retry_after_s


@dataclass(slots=True)
class EmissaoCota:
    """Fachada mínima: `verificar(tenant_id)` levanta ou deixa passar."""

    limitador: Limitador

    @classmethod
    def padrao(
        cls,
        *,
        limite: int = LIMITE_EMISSAO_POR_MINUTO,
        armazenamento: ArmazenamentoContagem | None = None,
    ) -> EmissaoCota:
        return cls(
            Limitador(
                armazenamento or ArmazenamentoMemoria(),
                limite=limite,
                janela_s=JANELA_S,
                prefixo=PREFIXO,
                falha_fechada=True,
            )
        )

    async def verificar(self, tenant_id: str) -> None:
        """Conta a emissão na cota do tenant **para o consumidor que age** (ADR 0015, 2ª fatia).

        Num tenant com vínculo, dono e vinculado emitem com o mesmo certificado e a mesma numeração; com uma cota só
        por tenant, o laço de um esgotaria a emissão do outro. A chave leva o tenant e o consumidor da requisição;
        fora de requisição (sem consumidor) continua só o tenant, como antes.
        """
        consumidor = contexto_consumidor.atual()
        chave = tenant_id if consumidor is None else f"{tenant_id}:consumidor:{consumidor}"
        resultado = await self.limitador.verificar(chave)
        if resultado.permitido:
            return
        if resultado.indisponivel:
            raise LimitadorIndisponivel(max(1, resultado.retry_after_s))
        raise CotaDeEmissaoExcedida(max(1, resultado.retry_after_s))


async def exigir_cota(cota: EmissaoCota, tenant_id: str) -> None:
    """Conta a emissão na cota e traduz a recusa em erro do catálogo (429 `COTA_EXCEDIDA`, 503 `LIMITADOR_INDISPONIVEL`).

    Ordem na rota de emissão: **depois** da repetição pela `Idempotency-Key` (devolver o gravado, ou recusar o corpo
    diferente, não gasta cota nem é barrado por ela: o retry legítimo depois de a cota esgotar continua devolvendo a
    nota) e **antes** da produção, do número, do certificado e da rede.
    """
    from app.core.catalogo_erros import CodigoErro, ErroDeCliente

    try:
        await cota.verificar(tenant_id)
    except CotaDeEmissaoExcedida as exc:
        raise ErroDeCliente(
            CodigoErro.COTA_EXCEDIDA,
            detalhe=f"cota de emissão excedida; tente de novo em {exc.retry_after_s}s",
            retry_after=exc.retry_after_s,
        ) from exc
    except LimitadorIndisponivel as exc:
        raise ErroDeCliente(
            CodigoErro.LIMITADOR_INDISPONIVEL,
            detalhe=(
                "não foi possível contar a cota de emissão e a política é falhar fechada: "
                f"repita em {exc.retry_after_s}s"
            ),
            retry_after=exc.retry_after_s,
        ) from exc


#: Instância do processo, com contagem **no Redis**: a cota vale para o conjunto de réplicas da API, não por
#: processo (em memória, N réplicas multiplicavam o limite documentado por N). Redis fora do ar não libera a
#: emissão: o `Limitador` com `falha_fechada=True` recusa com 503 `LIMITADOR_INDISPONIVEL`.
COTA_PADRAO = EmissaoCota.padrao(armazenamento=ArmazenamentoRedis())


__all__ = [
    "COTA_PADRAO",
    "JANELA_S",
    "LIMITE_EMISSAO_POR_MINUTO",
    "CotaDeEmissaoExcedida",
    "EmissaoCota",
    "LimitadorIndisponivel",
    "exigir_cota",
]
