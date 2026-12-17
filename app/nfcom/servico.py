"""Geração da NFCom com banco, usada pela rota v1 e pelo `/v2/nfcom`.

Transmitir, consultar, cancelar e os eventos são do núcleo comum (`app.dfe_servicos.servico`, com a ordem da
emissão e a releitura com trava descritas lá), com o perfil da NFCom; aqui ficam só a geração (pedido e gerador do
modelo 62) e o certificado do emitente.

Produção fica **desligada por padrão**, por tenant: exige o modelo `nfcom` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import tp_amb
from app.core.ufs import codigo_de
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.dfe_servicos import servico as _nucleo
from app.dfe_servicos.servico import (
    SEM_CONFIRMACAO,
    Cancelamento,
    fechado,
    recusa_de_leiaute,
    uf_do_documento,
)
from app.nfcom import ErroNFCom, gerador, numeracao
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, Totais
from app.nfcom.perfil import PERFIL
from app.nfcom.qrcode import SemFonteOficial

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = PERFIL.slug


def sem_fonte(exc: SemFonteOficial):
    return _nucleo.sem_fonte(PERFIL, exc)


async def certificado_do_emitente(db: AsyncSession, tenant: Tenant, cnpj: str):
    return await _nucleo.certificado_do_emitente(PERFIL, db, tenant, cnpj)


async def gerar_documento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    totais: Totais,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    numero: int | None = None,
    contingencia: tuple[datetime, str] | None = None,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit).

    `contingencia` (`dhCont`, `xJust`) emite off-line (`tpEmis` 2, MOC §11.1): mesma numeração, chave com o tpEmis 2
    e QR Code com o `sign`; quem chama grava a linha de `documentos_contingencia` no mesmo commit.
    """
    tp = tp_amb(ambiente)
    if numero is None:
        numero = await numeracao.reservar(
            db, tenant.id, cnpj=emitente.CNPJ, serie=serie, ambiente=tp
        )
    identificacao = gerador.Identificacao(
        serie=serie,
        numero=numero,
        cnf=gerador.cnf_aleatorio(),
        ambiente=tp,
        dh_emissao=dh_emissao,
        tp_emis=gerador.TP_EMIS_OFFLINE if contingencia else gerador.TP_EMIS_NORMAL,
        dh_cont=contingencia[0] if contingencia else None,
        x_just=contingencia[1] if contingencia else None,
    )
    try:
        chave, xml = gerador.gerar_assinado(
            emitente,
            documento,
            identificacao,
            totais,
            certificado,
            cuf=codigo_de(emitente.enderEmit.UF),
        )
    except ErroNFCom as exc:
        raise recusa_de_leiaute(exc) from exc
    except SemFonteOficial as exc:
        raise sem_fonte(exc) from exc
    gravado = _nucleo.gravar(
        db,
        PERFIL,
        tenant=tenant,
        ambiente=ambiente,
        chave=chave,
        numero=numero,
        serie=serie,
        xml=xml,
        contingencia=contingencia is not None,
    )
    await db.flush()
    return gravado


__all__ = [
    "SEM_CONFIRMACAO",
    "SLUG",
    "Cancelamento",
    "certificado_do_emitente",
    "fechado",
    "gerar_documento",
    "recusa_de_leiaute",
    "sem_fonte",
    "uf_do_documento",
]
