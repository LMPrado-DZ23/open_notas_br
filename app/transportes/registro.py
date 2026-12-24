"""Registro do transportador (RNTRC, TAF, registro estadual) do cofre no documento que não o traz (ONB-073).

O número é do estabelecimento emitente: a busca é pelo CNPJ inteiro dele, e o do pedido sempre prevalece. Quando cada
um vai ao XML:

- **RNTRC** — CT-e e CT-e Simplificado rodoviários (`cteModalRodoviario_v4.00.xsd`, `RNTRC` 1-1) e MDF-e de `tpEmit` 1
  ou 3, onde só a operação interestadual o exige (MOC MDF-e 3.00b, Anexo I, F108, rejeição 688);
- **TAF ou registro estadual** — CT-e OS (`rodoOS`, escolha 1-1): registro estadual na operação interna e TAF na
  interestadual (MOC CT-e 4.00, Anexo I, H023/H024, rejeições 839 e 840). O registro estadual é de um estado: o do cofre
  só vale para a prestação interna na UF do emitente.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.vault import obter_cofre
from app.cte.gerador import TIPO_COMPLEMENTAR, DadosCTe
from app.cte.modais import MODAL_RODOVIARIO
from app.cteos.gerador import DadosCTeOS
from app.ctesimp.gerador import DadosCTeSimp
from app.db.models.credencial_transportador import CredencialTransportador
from app.mdfe.gerador import DadosMDFe
from app.mdfe.rodoviario import EMITENTES_COM_RNTRC, InformacoesANTT

Tipo = Literal["rntrc", "taf", "registro_estadual"]

#: Forma de cada número: `RNTRC`/`TRNTRC` (8), `TAF` (12) e `NroRegEstadual` (25) dos XSD dos modais.
ALGARISMOS: Final[dict[Tipo, int]] = {"rntrc": 8, "taf": 12, "registro_estadual": 25}
ROTA: Final = "PUT /v2/transportador/credenciais"


def aad(tenant_id: object, cnpj: str, tipo: str) -> bytes:
    """Contexto da selagem: o blob só abre no mesmo tenant, CNPJ e tipo."""
    return f"tenant:{tenant_id}:transportador:{cnpj}:{tipo}".encode()


async def do_cofre(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, tipo: Tipo
) -> str | None:
    selado = await sessao.scalar(
        select(CredencialTransportador.numero_selado).where(
            CredencialTransportador.tenant_id == tenant_id,
            CredencialTransportador.cnpj == cnpj,
            CredencialTransportador.tipo == tipo,
        )
    )
    if selado is None:
        return None
    return obter_cofre().abrir(selado, aad=aad(tenant_id, cnpj, tipo)).decode()


async def cnpjs_com_rntrc(sessao: AsyncSession, tenant_id: uuid.UUID) -> list[str]:
    """Estabelecimentos com RNTRC no cofre (ONB-T29), sem abrir nenhum."""
    return list(
        await sessao.scalars(
            select(CredencialTransportador.cnpj)
            .where(
                CredencialTransportador.tenant_id == tenant_id,
                CredencialTransportador.tipo == "rntrc",
            )
            .order_by(CredencialTransportador.cnpj)
        )
    )


async def completar[D: (DadosCTe, DadosCTeOS, DadosCTeSimp, DadosMDFe)](
    sessao: AsyncSession, tenant_id: uuid.UUID, dados: D
) -> D:
    """`dados` com o registro do cofre onde o pedido não o trouxe; exigido e ausente nos dois, é 422."""
    if isinstance(dados, DadosCTeOS):
        return await _passageiros(sessao, tenant_id, dados)
    if isinstance(dados, DadosMDFe):
        antt = dados.modal_rodoviario.antt or InformacoesANTT()
        if antt.rntrc is not None or dados.tipo_emitente not in EMITENTES_COM_RNTRC:
            return dados
        rntrc = await do_cofre(sessao, tenant_id, cnpj=dados.emitente.cnpj, tipo="rntrc")
        if rntrc is None:
            if dados.uf_inicio != dados.uf_fim:
                raise _sem_rntrc("documento.infModal.rodo.infANTT.RNTRC")
            return dados
        modal = replace(dados.modal_rodoviario, antt=replace(antt, rntrc=rntrc))
        return replace(dados, modal_rodoviario=modal)
    if dados.rntrc or dados.modal != MODAL_RODOVIARIO or dados.tipo_cte == TIPO_COMPLEMENTAR:
        return dados
    rntrc = await do_cofre(sessao, tenant_id, cnpj=dados.emitente.cnpj, tipo="rntrc")
    if rntrc is None:
        raise _sem_rntrc("infModal.rodo.RNTRC")
    return replace(dados, rntrc=rntrc)


async def _passageiros(sessao: AsyncSession, tenant_id: uuid.UUID, dados: DadosCTeOS) -> DadosCTeOS:
    modal = dados.modal
    if modal is None or modal.taf is not None or modal.nro_reg_estadual is not None:
        return dados
    inicio, fim = dados.inicio, dados.fim
    interna = inicio is not None and fim is not None and inicio.uf == fim.uf
    tipo: Tipo = "registro_estadual" if interna else "taf"
    numero = None
    if not interna or (inicio is not None and inicio.uf == dados.emitente.endereco.uf):
        numero = await do_cofre(sessao, tenant_id, cnpj=dados.emitente.cnpj, tipo=tipo)
    if numero is None:
        tag = "NroRegEstadual" if interna else "TAF"
        raise ErroDeCliente(
            CodigoErro.TAF_AUSENTE,
            detalhe=(
                f"sem {tag} no pedido nem no cofre para o CNPJ do emitente "
                f"(prestação {'interna' if interna else 'interestadual'}): grave em {ROTA}"
            ),
            detalhes=[{"campo": f"documento.infCTeNorm.infModal.rodoOS.{tag}", "esperado": tipo}],
        )
    completo = replace(modal, nro_reg_estadual=numero) if interna else replace(modal, taf=numero)
    return replace(dados, modal=completo)


def _sem_rntrc(tag: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.RNTRC_AUSENTE,
        detalhe=f"sem RNTRC no pedido nem no cofre para o CNPJ do emitente: grave em {ROTA}",
        detalhes=[{"campo": tag, "esperado": "rntrc"}],
    )


__all__ = ["ALGARISMOS", "Tipo", "aad", "cnpjs_com_rntrc", "completar", "do_cofre"]
