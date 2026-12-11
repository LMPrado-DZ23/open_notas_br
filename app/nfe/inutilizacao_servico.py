"""Inutilização de NF-e/NFC-e: do pedido ao protocolo, com a faixa única no banco.

Fluxo e por que cada passo está onde está:

1. **CNPJ do certificado** — o pedido é assinado pelo emitente; aceitar CNPJ do corpo deixaria pedir
   inutilização em nome de outro. O certificado é a identidade, o corpo é a intenção;
2. **`UNIQUE` na faixa** — pedir duas vezes a mesma faixa é rejeição 256 e duas histórias para o mesmo fato.
   O banco recusa antes de transmitir;
3. **data UTC** — o `dhRecbto` do retorno e o `ano` do pedido usam o relógio do servidor, não o do cliente;
4. **assina → valida no XSD** — o schema de `inutNFe` exige `Signature`;
5. **transmite e persiste** — guarda `xml_pedido` e o retorno oficial (`proc_inutilizacao`) com protocolo.

`cStat 102` é homologação. `256` (já inutilizado) não é falha nossa, e também não é homologação nova: é
devolvido como já registrado, com o motivo do autorizador.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.db.models.invoice import NfeInutilizacao
from app.nfe import acoes
from app.nfe.inutilizacao import (
    CSTAT_HOMOLOGADA,
    Inutilizacao,
    assinar_inutilizacao,
    interpretar_retorno,
    montar_inut_nfe,
    montar_inutilizacao,
    validar_inut_nfe,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

#: 256 = "número já inutilizado": não é erro fatal, é o mesmo fato já registrado.
CSTAT_JA_INUTILIZADO = "256"


@dataclass(frozen=True, slots=True)
class ResultadoInutilizacaoRegistrada:
    """Desfecho já materializado: a rota responde com isto, sem tocar no ORM depois do commit."""

    cuf: str
    ano: str
    serie: str
    numero_inicial: str
    numero_final: str
    cstat: str | None
    motivo: str | None
    protocolo: str | None

    @property
    def homologada(self) -> bool:
        return self.cstat == CSTAT_HOMOLOGADA


class FaixaJaInutilizada(Exception):
    """A faixa já foi pedida por este emitente; repetir só cria lixo."""

    def __init__(self, registro: NfeInutilizacao) -> None:
        super().__init__(
            f"faixa {registro.serie}/{registro.numero_inicial}-{registro.numero_final} "
            f"já inutilizada (cStat {registro.cstat})"
        )
        self.registro = registro


class InutilizacaoRecusada(Exception):
    """Autorizador recusou a inutilização; a mensagem carrega o `cStat`."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"inutilização recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


def _chave_da_faixa(
    *,
    cnpj: str,
    modelo: str,
    serie: str,
    ano: str,
    numero_inicial: str,
    numero_final: str,
) -> dict[str, str]:
    return {
        "cnpj": cnpj,
        "modelo": modelo,
        "serie": str(int(serie)),
        "ano": ano,
        "numero_inicial": str(int(numero_inicial)),
        "numero_final": str(int(numero_final)),
    }


async def inutilizar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    cuf: str,
    ano: str | int,
    modelo: str,
    serie: str | int,
    numero_inicial: str | int,
    numero_final: str | int,
    justificativa: str,
    url: str,
    ns_servico: str | None,
    certificado,
    transporte: TransporteSOAP,
    tp_amb: str = "2",
) -> ResultadoInutilizacaoRegistrada:
    """Valida, assina, transmite e persiste a inutilização."""
    pedido: Inutilizacao = montar_inutilizacao(
        cuf=cuf,
        ano=ano,
        cnpj=cnpj,
        modelo=modelo,
        serie=serie,
        numero_inicial=numero_inicial,
        numero_final=numero_final,
        justificativa=justificativa,
        tp_amb=tp_amb,
    )

    faixa = _chave_da_faixa(
        cnpj=pedido.cnpj,
        modelo=pedido.modelo,
        serie=pedido.serie,
        ano=pedido.ano,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
    )
    chave_trava = (
        f"inutilizacao:{pedido.cnpj}:{pedido.modelo}:{pedido.serie}:"
        f"{pedido.ano}:{pedido.numero_inicial}:{pedido.numero_final}"
    )
    await travar(sessao, tenant_id, chave_trava)
    existente = (
        await sessao.execute(
            select(NfeInutilizacao).where(
                NfeInutilizacao.tenant_id == tenant_id,
                *(getattr(NfeInutilizacao, campo) == valor for campo, valor in faixa.items()),
            )
        )
    ).scalar_one_or_none()
    if existente is not None:
        raise FaixaJaInutilizada(existente)

    assinado = assinar_inutilizacao(montar_inut_nfe(pedido), certificado)
    validar_inut_nfe(assinado)

    cliente = ClienteSefaz(transporte)
    resposta: RespostaSefaz = await cliente.chamar(
        url=url,
        xml_fiscal=assinado,
        ns_servico=ns_servico,
        elemento_dados="inutNFe",
        soap_action=acoes.ACAO_INUTILIZACAO,
        soap_versao=acoes.SOAP_VERSAO,
    )
    resultado = interpretar_retorno(resposta.elemento)

    registro = NfeInutilizacao(
        tenant_id=tenant_id,
        cuf=pedido.cuf,
        ano=pedido.ano,
        cnpj=pedido.cnpj,
        modelo=pedido.modelo,
        serie=pedido.serie,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
        justificativa=pedido.justificativa,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        xml_pedido=assinado.decode("utf-8"),
        proc_inutilizacao=(
            resultado.xml_retorno.decode("utf-8") if resultado.xml_retorno else None
        ),
    )
    sessao.add(registro)

    if resultado.cstat not in {CSTAT_HOMOLOGADA, CSTAT_JA_INUTILIZADO}:
        await sessao.rollback()
        raise InutilizacaoRecusada(resultado.cstat, resultado.motivo)

    await sessao.commit()
    return ResultadoInutilizacaoRegistrada(
        cuf=registro.cuf,
        ano=registro.ano,
        serie=registro.serie,
        numero_inicial=registro.numero_inicial,
        numero_final=registro.numero_final,
        cstat=registro.cstat,
        motivo=registro.motivo,
        protocolo=registro.protocolo,
    )


__all__ = [
    "CSTAT_JA_INUTILIZADO",
    "FaixaJaInutilizada",
    "InutilizacaoRecusada",
    "ResultadoInutilizacaoRegistrada",
    "inutilizar",
]
