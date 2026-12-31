"""Gravação do desfecho da transmissão posterior, comum à rota `/v1/contingencia/{chave}/transmitir` e ao worker.

Quem chama já releu a linha e o documento com trava **depois** da resposta da rede (nunca antes: a trava não
atravessa o envio) e decide sobre o que está gravado agora:

- documento já autorizado por outro caminho (consulta, reconciliação): a linha acompanha (`sincronizar`);
- retorno com protocolo e `proc`: autorizado, fatura autorizada;
- 204 (duplicidade): a chave já está no autorizador, desfecho por consulta (`sem_confirmacao`), nunca rejeitada; o mesmo
  vale para o veredito de autorização que veio sem a prova;
- outro `cStat`: rejeitada, com o código literal.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bpe.variante import da_raiz
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import (
    CSTAT_DUPLICIDADE,
    NUCLEO,
    RetornoTransmissao,
    perfil_de,
)
from app.core import auditoria
from app.db.documento_travado import fechar_fatura
from app.db.models.contingencia import STATUS_AUTORIZADA, DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument
from app.nfe.reconciliacao import foi_cancelada, registrar_autorizacao, tem_autorizacao
from app.nfe.transporte import TransporteSOAP
from app.nfe.veredito import Alerta

#: Documento de `GET /v1/transportes/consulta`, que consulta a chave e grava o `proc` (transporte).
_CONSULTA_TRANSPORTE = {"57": "cte", "67": "cteos", "58": "mdfe"}
#: NF3e e documentos do núcleo comum (NFCom, NFAg, NFGás): a rota de consulta pela chave grava o `proc` (e o
#: cancelamento).
_CONSULTA_PROPRIA = {"66": "nf3e", **{modelo: perfil.slug for modelo, perfil in NUCLEO.items()}}


def como_consultar(linha: DocumentoContingencia, documento: FiscalDocument) -> str:
    """Rota que consulta a chave e grava o `proc` quando o autorizador acusa duplicidade."""
    proprio = _CONSULTA_PROPRIA.get(linha.modelo)
    if proprio is not None:
        return f"POST /v1/{proprio}/{linha.chave}/consultar"
    transporte = _CONSULTA_TRANSPORTE.get(linha.modelo)
    if transporte is not None:
        return (
            f"GET /v1/transportes/consulta?documento={transporte}&chave={linha.chave}&uf={linha.uf}"
            f"&ambiente={linha.ambiente}"
        )
    if linha.modelo == "63":
        # BP-e normal, TM e TA têm rota própria; a variante sai da raiz do XML gravado.
        slug = da_raiz(documento.xml_assinado).slug
        return f"POST /v1/{slug}/{linha.chave}/consultar"
    if linha.modelo == "99":
        return f"POST /v1/dce/{linha.chave}/consultar"
    rota = "nfce" if linha.modelo == "65" else "nfe"
    return f"POST /v1/{rota}/{linha.chave}/reconciliar?uf={linha.uf}"


def status_efetivo(linha: DocumentoContingencia, documento: FiscalDocument) -> str:
    """A situação da linha como ela está de fato: autorizada se o documento já tem a autorização gravada por outro
    caminho (consulta, reconciliação), senão a gravada. Sem banco e sem gravar: `sincronizar` decide por ela antes de
    gravar, e a lista de pendentes, que é só leitura, mostra o que ela devolve."""
    if linha.status == STATUS_AUTORIZADA or tem_autorizacao(documento):
        return STATUS_AUTORIZADA
    return contingencia.status_vigente(linha)


async def acompanhar_v2(
    db: AsyncSession,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
    *,
    alertas: Sequence[Alerta] = (),
) -> None:
    """Leva ao registro do contrato v2, se houver, o que a linha e o documento dizem agora, com os avisos (sem commit).

    Importado aqui dentro: a camada do v2 usa este módulo."""
    from app.api.v2 import contingencia as contingencia_v2

    await contingencia_v2.acompanhar(db, linha, documento, alertas=alertas)


async def normalizar(
    db: AsyncSession, linha: DocumentoContingencia, documento: FiscalDocument
) -> None:
    """A linha rejeitada por engano (o 120 que o motor não reconhecia) volta a ser linha sem confirmação, e o registro do
    `/v2` acompanha (sem commit). As outras ficam como estão."""
    vigente = contingencia.status_vigente(linha)
    if linha.status != vigente:
        linha.status = vigente
        await acompanhar_v2(db, linha, documento)


async def resolver_anterior(
    db: AsyncSession, *, linha: DocumentoContingencia, transporte: TransporteSOAP, ator: str
) -> bool:
    """Antes de transmitir: a tentativa anterior da mesma venda sem desfecho é consultada (`app.api.v2.contingencia`).

    Importado aqui dentro, como em `acompanhar_v2`."""
    from app.api.v2 import contingencia as contingencia_v2

    return await contingencia_v2.resolver_anterior(db, linha, transporte=transporte, ator=ator)


async def sincronizar(
    db: AsyncSession,
    *,
    ator: str,
    tenant_id: uuid.UUID,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
) -> bool:
    """Documento autorizado por outro caminho: a linha acompanha. Devolve `True` se a linha está autorizada.

    Vale também para o documento já cancelado: o autorizador o aceitou, e a contingência terminou. Quem fecha como
    cancelada é a fatura.
    """
    if linha.status == STATUS_AUTORIZADA:
        return True
    if status_efetivo(linha, documento) != STATUS_AUTORIZADA:
        return False
    contingencia.anotar_autorizada_por_consulta(linha)
    linha.proxima_tentativa = None
    await acompanhar_v2(db, linha, documento)
    cancelada = foi_cancelada(documento)
    await fechar_fatura(
        db, documento, StatusFatura.CANCELADA if cancelada else StatusFatura.AUTORIZADA
    )
    await _auditar_sincronia(db, linha, documento, ator=ator, cancelada=cancelada)
    await db.commit()
    return True


async def fechar_linha_do_cancelado(
    db: AsyncSession, documento: FiscalDocument, *, ator: str
) -> None:
    """A linha da contingência do documento que uma consulta acaba de provar cancelado: o autorizador o aceitou, e a
    contingência terminou. Sem commit, na transação que grava o cancelamento: fora dela a linha ficaria pendente, porque
    `sincronizar` decide pelo registro do `/v2`, que já passou a `cancelado`. Quem chama relê o documento com
    `reler_com_trava`, que trava a linha antes dele, e já levou o estado ao registro e à fatura."""
    # A releitura repõe a linha com o que está gravado: o que quem chama anotou nela vai ao banco antes.
    await db.flush()
    linha = await db.scalar(
        select(DocumentoContingencia)
        .where(
            DocumentoContingencia.tenant_id == documento.tenant_id,
            DocumentoContingencia.fiscal_document_id == documento.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if linha is None or linha.status == STATUS_AUTORIZADA:
        return
    contingencia.anotar_autorizada_por_consulta(linha)
    linha.proxima_tentativa = None
    await _auditar_sincronia(db, linha, documento, ator=ator, cancelada=True)


async def _auditar_sincronia(
    db: AsyncSession,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
    *,
    ator: str,
    cancelada: bool,
) -> None:
    await auditoria.registrar(
        db,
        acao="contingencia.sincronizar",
        recurso_tipo=documento.tipo_documento,
        recurso_id=linha.chave,
        ator=ator,
        tenant_id=linha.tenant_id,
        resultado="cancelada" if cancelada else "autorizada",
        detalhe={"chave": linha.chave, "modelo": linha.modelo, "protocolo": documento.protocolo},
    )


async def gravar_retorno(
    db: AsyncSession,
    *,
    ator: str,
    tenant_id: uuid.UUID,
    tipo_documento: str,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
    retorno: RetornoTransmissao,
) -> str | None:
    """Grava o retorno na linha, no documento e na fatura (sem commit). Devolve a próxima ação na duplicidade."""
    fora_do_prazo = contingencia.para_saida(linha).fora_do_prazo
    documento.codigo_status = retorno.cstat[:10]
    documento.mensagem_status = (retorno.motivo or "")[:500] or None
    proxima_acao: str | None = None
    # Autorizado só com os três (A5): veredito de autorização, `proc` montado e protocolo. Denegação com protocolo e
    # `proc` não é autorização.
    autorizado = retorno.autorizada and retorno.proc is not None and bool(retorno.protocolo)
    proc = retorno.proc if autorizado else None
    if proc is not None:
        contingencia.anotar_tentativa(
            linha, cstat=retorno.cstat, motivo=retorno.motivo, autorizada=True
        )
        await registrar_autorizacao(
            db, documento, protocolo=retorno.protocolo, xml_autorizado=proc.decode("utf-8")
        )
        await fechar_fatura(db, documento, StatusFatura.AUTORIZADA)
    elif (
        retorno.cstat in CSTAT_DUPLICIDADE
        or retorno.cstat in perfil_de(linha.modelo).autorizacao_sem_prova
    ):
        # 204: a mesma chave já está no autorizador (MOC 7.0 Anexo I 2B08-20; MOC MDF-e Anexo I F82; MOC CT-e Anexo
        # I G158; MOC NFCom Anexo I G40; na DC-e, 451 a 453, Anexo I B06-10 a B06-30): o documento pode estar AUTORIZADO
        # lá. Autorização sem prova que confere também (núcleo: 100/150 sem protocolo desta chave e ambiente; NF-e e
        # NFC-e: 100, 120, 150 ou o lote 104 sem o da nota). Não é rejeição: consultar a chave e gravar o `proc`.
        proxima_acao = f"consulte a situação e grave a prova: {como_consultar(linha, documento)}"
        contingencia.anotar_duplicidade(linha, cstat=retorno.cstat, motivo=retorno.motivo)
    else:
        contingencia.anotar_tentativa(
            linha, cstat=retorno.cstat, motivo=retorno.motivo, autorizada=False
        )
        await fechar_fatura(db, documento, StatusFatura.REJEITADA)
    await acompanhar_v2(db, linha, documento, alertas=retorno.alertas)
    await auditoria.registrar(
        db,
        acao="contingencia.transmitir",
        recurso_tipo=tipo_documento,
        recurso_id=linha.chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado="autorizada" if proc is not None else retorno.cstat,
        detalhe={
            "chave": linha.chave,
            "modelo": linha.modelo,
            "tp_emis": linha.tp_emis,
            "cstat": retorno.cstat,
            "fora_do_prazo": fora_do_prazo,
        },
    )
    return proxima_acao


__all__ = [
    "acompanhar_v2",
    "como_consultar",
    "fechar_linha_do_cancelado",
    "gravar_retorno",
    "normalizar",
    "resolver_anterior",
    "sincronizar",
    "status_efetivo",
]
