"""Fluxos da NFCom com banco: gerar, transmitir, consultar e cancelar. Usados pela rota v1 e pelo `/v2/nfcom`.

O fluxo é o do núcleo comum (`app.dfe_servicos.servico`, com a ordem da emissão e a releitura com trava descritas
lá), com o perfil da NFCom; aqui ficam só a geração (pedido e gerador do modelo 62) e os nomes que as rotas usam.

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
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dfe_servicos import servico as _nucleo
from app.dfe_servicos.autorizacao import Resultado
from app.dfe_servicos.consulta import Situacao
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
from app.nfe.transporte import TransporteSOAP

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = PERFIL.slug


def sem_fonte(exc: SemFonteOficial):
    return _nucleo.sem_fonte(PERFIL, exc)


async def url_servico(db: AsyncSession, *, uf: str, ambiente: str, servico: ServicoSefaz) -> str:
    return await _nucleo.url_servico(PERFIL, db, uf=uf, ambiente=ambiente, servico=servico)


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


async def reler(db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    """O documento travado até o fim da transação, com o que está gravado agora (o mesmo objeto da sessão)."""
    return await _nucleo.reler(PERFIL, db, documento)


async def anotar_falha(
    db: AsyncSession, documento: FiscalDocument, *, mensagem: str, codigo: str | None = None
) -> None:
    """Falha de rede depois do envio: anota sem prova, salvo se outra requisição já fechou o documento."""
    await _nucleo.anotar_falha(PERFIL, db, documento, mensagem=mensagem, codigo=codigo)


async def transmitir(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    circuito: str,
) -> Resultado:
    """Envia a NFCom gravada e anota o desfecho no documento (sem commit)."""
    return await _nucleo.transmitir(
        PERFIL, db, documento, transporte=transporte, url=url, circuito=circuito
    )


def circuito(uf: str) -> str:
    return _nucleo.circuito(PERFIL, uf)


async def consultar(
    db: AsyncSession, documento: FiscalDocument, *, transporte: TransporteSOAP, url: str
) -> Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit)."""
    return await _nucleo.consultar(PERFIL, db, documento, transporte=transporte, url=url)


async def cancelar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    justificativa: str,
    transporte: TransporteSOAP,
    url: str,
    url_consulta: str,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova; o 631 só vale com a prova da consulta."""
    return await _nucleo.cancelar(
        PERFIL,
        db,
        tenant=tenant,
        documento=documento,
        justificativa=justificativa,
        transporte=transporte,
        url=url,
        url_consulta=url_consulta,
    )


__all__ = [
    "SEM_CONFIRMACAO",
    "SLUG",
    "Cancelamento",
    "anotar_falha",
    "cancelar",
    "certificado_do_emitente",
    "circuito",
    "consultar",
    "fechado",
    "gerar_documento",
    "recusa_de_leiaute",
    "reler",
    "sem_fonte",
    "transmitir",
    "uf_do_documento",
    "url_servico",
]
