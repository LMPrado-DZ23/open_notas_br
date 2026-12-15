"""Teto de requisições e orçamento por tenant no Integra Contador (D37, ADR 0018 item 5).

Fontes: preços por requisição da Loja Serpro (`F-IC-LOJA-PRODUTO`, aba Preço, faixa 1: Consulta R$ 0,24, Emissão
R$ 0,32, Declaração R$ 0,40) e bilhetagem de `doc-codigos-de-retorno.html` (200, 202 e 403 cobrados; `/Apoiar` e
`/Monitorar` nunca).

Regras:

1. **só produção conta e só produção exige limite**: o simulador não cobra; em produção, sem teto e orçamento do
   dono a chamada é recusada antes de sair (`INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO`);
2. **reserva antes do envio**: cada pedido ao gateway (cada tentativa, inclusive a repetida depois do 401) soma 1
   requisição e o preço do tipo de caminho numa transação própria, com a condição no próprio `UPDATE` — duas
   réplicas concorrentes não passam juntas do teto. Não coube: `LimiteExcedido`, nada enviado;
3. **o custo é teto, não fatura**: usa o preço da faixa mais cara; o pedido que o Serpro não bilhetou (resposta
   fora de 200/202/403, ou queda) devolve o custo, a requisição continua contada;
4. **aviso antes de gastar**: a partir de `aviso_percentual` do teto ou do orçamento, o medidor guarda o aviso, que a
   rota devolve no cabeçalho `X-Integra-Contador-Aviso`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.catalogo_erros import CodigoErro
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.integra_contador import LimiteIntegraContador, UsoIntegraContador
from app.integra_contador.catalogo import Servico, TipoCaminho
from app.integra_contador.cliente import LimiteExcedido

#: Faixa 1 da Loja (a mais cara), em centavos por requisição bilhetada.
PRECO_CENTAVOS: Final[dict[TipoCaminho, int]] = {
    TipoCaminho.CONSULTAR: 24,
    TipoCaminho.EMITIR: 32,
    TipoCaminho.DECLARAR: 40,
    TipoCaminho.APOIAR: 0,
    TipoCaminho.MONITORAR: 0,
}


def hoje_em_brasilia() -> date:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA).date()


def inicio_da_janela(janela: str, dia: date) -> date:
    return dia if janela == "dia" else dia.replace(day=1)


@dataclass(frozen=True, slots=True)
class Consumo:
    inicio: date
    requisicoes: int
    custo_centavos: int
    limite: LimiteIntegraContador

    @property
    def aviso(self) -> str | None:
        percentual = self.limite.aviso_percentual
        if (
            self.requisicoes * 100 >= percentual * self.limite.teto_requisicoes
            or self.custo_centavos * 100 >= percentual * self.limite.orcamento_centavos
        ):
            return (
                f"consumo da janela iniciada em {self.inicio.isoformat()}: {self.requisicoes} de "
                f"{self.limite.teto_requisicoes} requisições e {self.custo_centavos} de "
                f"{self.limite.orcamento_centavos} centavos (aviso a partir de {percentual}%)"
            )
        return None


async def limite_do_tenant(
    sessao: AsyncSession, tenant_id: uuid.UUID
) -> LimiteIntegraContador | None:
    return await sessao.scalar(
        select(LimiteIntegraContador).where(LimiteIntegraContador.tenant_id == tenant_id)
    )


async def consumo_atual(
    sessao: AsyncSession, tenant_id: uuid.UUID, limite: LimiteIntegraContador, dia: date
) -> Consumo:
    inicio = inicio_da_janela(limite.janela, dia)
    uso = await sessao.scalar(
        select(UsoIntegraContador).where(
            UsoIntegraContador.tenant_id == tenant_id, UsoIntegraContador.inicio == inicio
        )
    )
    return Consumo(
        inicio,
        uso.requisicoes if uso is not None else 0,
        uso.custo_centavos if uso is not None else 0,
        limite,
    )


class MedidorDoTenant:
    """Implementa `cliente.Medidor` para um tenant em produção, com sessão própria por pedido."""

    def __init__(
        self,
        tenant_id: uuid.UUID,
        sessoes: async_sessionmaker[AsyncSession],
        *,
        hoje: Callable[[], date] = hoje_em_brasilia,
        ao_medir: Callable[[Consumo], None] = lambda _consumo: None,
    ) -> None:
        self._tenant_id = tenant_id
        self._sessoes = sessoes
        self._hoje = hoje
        self._ao_medir = ao_medir
        self._ultimo: Consumo | None = None

    @property
    def ultimo(self) -> Consumo | None:
        return self._ultimo

    @ultimo.setter
    def ultimo(self, consumo: Consumo) -> None:
        self._ultimo = consumo
        self._ao_medir(consumo)

    @property
    def aviso(self) -> str | None:
        return self.ultimo.aviso if self.ultimo is not None else None

    async def reservar(self, servico: Servico) -> None:
        preco = PRECO_CENTAVOS[servico.tipo]
        async with self._sessoes() as sessao:
            limite = await limite_do_tenant(sessao, self._tenant_id)
            if limite is None:
                raise LimiteExcedido(
                    CodigoErro.INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO,
                    "teto e orçamento do Integra Contador não definidos pelo dono (D37)",
                )
            inicio = inicio_da_janela(limite.janela, self._hoje())
            await sessao.execute(
                insert(UsoIntegraContador)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=self._tenant_id,
                    inicio=inicio,
                    requisicoes=0,
                    custo_centavos=0,
                )
                .on_conflict_do_nothing(constraint="uq_integra_contador_uso_janela")
            )
            linha = (
                await sessao.execute(
                    update(UsoIntegraContador)
                    .where(
                        UsoIntegraContador.tenant_id == self._tenant_id,
                        UsoIntegraContador.inicio == inicio,
                        UsoIntegraContador.requisicoes + 1 <= limite.teto_requisicoes,
                        UsoIntegraContador.custo_centavos + preco <= limite.orcamento_centavos,
                    )
                    .values(
                        requisicoes=UsoIntegraContador.requisicoes + 1,
                        custo_centavos=UsoIntegraContador.custo_centavos + preco,
                    )
                    .returning(UsoIntegraContador.requisicoes, UsoIntegraContador.custo_centavos)
                )
            ).one_or_none()
            if linha is None:
                atual = await consumo_atual(sessao, self._tenant_id, limite, self._hoje())
                await sessao.commit()
                self.ultimo = atual
                raise LimiteExcedido(
                    CodigoErro.INTEGRA_CONTADOR_LIMITE_EXCEDIDO,
                    f"{servico.id_sistema}.{servico.id_servico} não cabe no limite: "
                    f"{atual.requisicoes} de {limite.teto_requisicoes} requisições e "
                    f"{atual.custo_centavos} de {limite.orcamento_centavos} centavos na janela "
                    f"iniciada em {inicio.isoformat()}",
                )
            await sessao.commit()
            self.ultimo = Consumo(inicio, linha.requisicoes, linha.custo_centavos, limite)

    async def devolver(self, servico: Servico) -> None:
        preco = PRECO_CENTAVOS[servico.tipo]
        if not preco or self.ultimo is None:
            return
        async with self._sessoes() as sessao:
            await sessao.execute(
                text(
                    "update integra_contador_uso set custo_centavos = greatest(custo_centavos - :preco, 0) "
                    "where tenant_id = :tenant and inicio = :inicio"
                ),
                {"preco": preco, "tenant": self._tenant_id, "inicio": self.ultimo.inicio},
            )
            await sessao.commit()
        self.ultimo = Consumo(
            self.ultimo.inicio,
            self.ultimo.requisicoes,
            max(self.ultimo.custo_centavos - preco, 0),
            self.ultimo.limite,
        )


__all__ = [
    "PRECO_CENTAVOS",
    "Consumo",
    "MedidorDoTenant",
    "consumo_atual",
    "hoje_em_brasilia",
    "inicio_da_janela",
    "limite_do_tenant",
]
