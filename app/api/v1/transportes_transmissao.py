"""Transmissão do CT-e (modelo 57): gera, assina, valida, transmite e persiste a prova.

O caminho é o mesmo da NF-e, porque o problema é o mesmo: emitir sem protocolo gravado é emitir sem prova.
Ordem, e por que ela importa:

1. **escopo de transmissão** — emitir não é leitura;
2. **certificado do tenant** — sem A1 não há assinatura, e o CT-e sem assinatura é inválido pelo schema;
3. **gera e assina** (reusa `app.cte.gerador`), **valida no XSD** antes de sair;
4. **URL da tabela oficial** — por UF do emitente e ambiente; nenhum endereço literal no código;
5. **circuito por UF** — autorizador de CT-e caindo não pode derrubar a NF-e;
6. **interpreta** `retCTe` e **só persiste autorizado com `protCTe`**; `103`/`105` ficam como processamento;
7. **grava `cteProc`** (CT-e assinado + protocolo) e audita.

Sem retentativa automática: reenviar CT-e às cegas pode duplicar documento. Timeout vira `SEM_CONF` e o caminho
de volta é a consulta por chave, como na NF-e.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao, obter_transporte
from app.certificates import service as certificados
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import ErroCTe
from app.cte.autorizacao import interpretar_retorno, validar_proc
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cte.schemas import CTeIn
from app.cte.transmissao import enviar
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_CTE = "57"
CSTAT_AUTORIZADA = {"100", "150"}


class CTeTransmissaoIn(CTeIn):
    """CT-e para transmissão: o payload de geração mais o ambiente."""

    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )


class CTeEmitidoOut(BaseModel):
    chave: str
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com cStat 100/150 e protCTe gravado")
    em_processamento: bool = False


async def _url_cte(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_CTE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_SINC,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de CT-e para {uf.upper()} no ambiente {ambiente.value}",
        )
    return url


@router.post(
    "/cte/emitir",
    response_model=CTeEmitidoOut,
    summary="Emite CT-e: gera, assina, valida, transmite e persiste o protocolo",
)
async def emitir_cte(
    pedido: CTeTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> CTeEmitidoOut:
    _exigir_escopo_de_transmissao(tenant)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o CT-e precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")

    try:
        assinado = gerar_cte(pedido.para_dominio(), certificado)
    except (ErroCTe, ValueError) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    ambiente = (
        AmbienteFiscal.PRODUCAO if pedido.ambiente == "producao" else AmbienteFiscal.HOMOLOGACAO
    )
    url = await _url_cte(db, uf=pedido.emitente.uf, ambiente=ambiente)

    async def chamada():
        return await enviar(ClienteSefaz(transporte), url=url, cte_assinado=assinado)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(pedido.emitente.uf.upper(), "cte"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {pedido.emitente.uf.upper()}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroTransporte as exc:
        await _marcar_sem_confirmacao(db, tenant_id=tenant_id, chave=pedido.chave, motivo=str(exc))
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
        ) from exc

    resultado = interpretar_retorno(resposta.elemento)
    chave = resultado.chave or pedido.chave

    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="cte",
        ambiente="producao" if ambiente == AmbienteFiscal.PRODUCAO else "homologacao",
        chave=chave,
        numero=str(pedido.numero),
        serie=str(pedido.serie),
        codigo_status=resultado.cstat,
        mensagem_status=resultado.motivo,
        protocolo=resultado.protocolo,
        xml_assinado=assinado.decode("utf-8"),
    )

    if resultado.autorizada:
        proc = resultado.procnfe(assinado)
        if proc is None:
            # Autorização sem protocolo não é autorização (A5): não grava como autorizada.
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe="autorizador respondeu 100 sem protCTe: documento não será marcado como autorizado",
            )
        validar_proc(proc)
        documento.xml_autorizado = proc.decode("utf-8")

    db.add(documento)
    await db.commit()

    await auditoria.registrar(
        db,
        acao="cte.emissao",
        recurso_tipo="cte",
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado="autorizada" if resultado.autorizada else resultado.cstat,
        detalhe={
            "chave": chave,
            "cstat": resultado.cstat,
            "uf": pedido.emitente.uf.upper(),
            "modelo": MODELO_CTE,
            "serie": str(pedido.serie),
            "numero": str(pedido.numero),
        },
    )
    await db.commit()

    return CTeEmitidoOut(
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        autorizado=resultado.autorizada,
        em_processamento=resultado.em_processamento,
    )


async def _marcar_sem_confirmacao(
    db: AsyncSession, *, tenant_id: uuid.UUID, chave: str, motivo: str
) -> None:
    """Timeout depois do envio: grava `SEM_CONF` para o documento não ficar invisível.

    Mesmo valor-sentinela usado na NF-e (`VARCHAR(10)`): `SEM_CONF` significa "foi enviado e não sabemos o
    desfecho", e é o que a consulta por chave resolve depois.
    """
    db.add(
        FiscalDocument(
            tenant_id=tenant_id,
            tipo_documento="cte",
            ambiente="homologacao",
            chave=chave,
            codigo_status="SEM_CONF",
            mensagem_status=motivo[:500],
        )
    )
    await db.commit()


__all__ = ["router"]
