"""`/v1/contingencia` — regularização dos documentos emitidos em contingência (NF-e, NFC-e e MDF-e).

O documento nasce nas rotas de emissão de cada modelo (`/v1/nfe/emitir`, `/v1/nfce/emitir`, `/v1/nfce/gerar`,
`/v1/transportes/mdfe/emitir`) com o `tpEmis` da contingência. Daqui em diante o caminho é comum:

- `GET /v1/contingencia` lista o que está em contingência, com o prazo do manual e `fora_do_prazo`;
- `POST /v1/contingencia/{chave}/transmitir` envia ao autorizador **normal** o XML gravado na emissão, com a mesma
  chave (MOC 7.0 Anexo IV §3; Anexo III §2.3.1; MOC MDF-e 3.00b §11.1). Documento autorizado na SVC não é
  retransmitido ("As NF-e emitidas com uma das SVC não precisam ser transmitidas para a SEFAZ de origem");
- `POST /v1/contingencia/{chave}/epec` (re)envia o EPEC da NF-e ao AN — repetir é seguro: `573` é "já registrado";
- `GET /v1/contingencia/{chave}/representacao` imprime o documento em contingência (antes da autorização, com o
  texto que o manual manda), ou o autorizado depois.

Erros do catálogo, como nas demais transmissões: SOAP Fault é 502 `AUTORIZADOR_RECUSOU` (nada gravado); queda é
504 `AUTORIZADOR_INACESSIVEL` com a linha em `sem_confirmacao` — retransmitir a **mesma chave** não duplica
documento, porque o autorizador recusa a segunda autorização da mesma chave.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from lxml import etree
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao, obter_transporte
from app.certificates import service as certificados
from app.contingencia import nfe as contingencia_nfe
from app.contingencia import regras
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import PERFIS
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.danfe import gerar as gerar_representacao
from app.danfe.comum import InfoContingencia, data_hora_completa
from app.db.models.contingencia import STATUS, STATUS_AUTORIZADA, DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/contingencia", tags=["contingencia"])

CHAVE = Path(pattern=r"^[0-9]{44}$", description="chave de acesso (44 dígitos)")
StatusContingencia = Literal[
    "pendente", "autorizada", "rejeitada", "sem_confirmacao", "epec_recusado"
]
assert set(StatusContingencia.__args__) == set(STATUS)  # type: ignore[attr-defined]

#: Representação por modelo: (documento, formato, raiz do `proc`, namespace).
_REPRESENTACAO: dict[str, tuple[str, str, str, str]] = {
    "55": ("nfe", "danfe", "nfeProc", "http://www.portalfiscal.inf.br/nfe"),
    "65": ("nfce", "cupom", "nfeProc", "http://www.portalfiscal.inf.br/nfe"),
    "58": ("mdfe", "damdfe", "mdfeProc", "http://www.portalfiscal.inf.br/mdfe"),
}


class TransmissaoContingenciaOut(BaseModel):
    """Desfecho da transmissão posterior. `autorizado` só com protocolo gravado no documento (A5)."""

    contingencia: contingencia.ContingenciaOut
    cstat: str = ""
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = False
    ja_autorizado: bool = Field(default=False, description="já estava autorizado: nada foi enviado")


async def _linha(db: AsyncSession, tenant: Tenant, chave: str, *, para_atualizar: bool = False):
    linha = await contingencia.obter(
        db, tenant_id=tenant.id, chave=chave, para_atualizar=para_atualizar
    )
    if linha is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="não há documento em contingência com esta chave para o tenant",
        )
    return linha


async def _documento(db: AsyncSession, linha: DocumentoContingencia) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == linha.tenant_id,
            FiscalDocument.id == linha.fiscal_document_id,
        )
    )
    assert documento is not None  # chave estrangeira composta: a linha não existe sem o documento
    return documento


@router.get(
    "",
    response_model=list[contingencia.ContingenciaOut],
    summary="Documentos emitidos em contingência, com prazo de transmissão e situação",
)
async def listar(
    status: StatusContingencia | None = None,
    modelo: Literal["55", "58", "65"] | None = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[contingencia.ContingenciaOut]:
    linhas = await contingencia.listar(db, tenant_id=tenant.id, status=status, modelo=modelo)
    return [contingencia.para_saida(linha) for linha in linhas]


@router.get(
    "/{chave}",
    response_model=contingencia.ContingenciaOut,
    summary="Situação da contingência de um documento",
)
async def consultar(
    chave: str = CHAVE,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> contingencia.ContingenciaOut:
    return contingencia.para_saida(await _linha(db, tenant, chave))


@router.post(
    "/{chave}/transmitir",
    response_model=TransmissaoContingenciaOut,
    summary="Transmite ao autorizador normal o documento emitido em contingência (mesma chave)",
    responses={
        409: {"description": "Documento autorizado na SVC: não se retransmite"},
        502: {"description": "SOAP Fault: o autorizador recusou o envelope; nada gravado"},
        504: {"description": "Autorizador inacessível; a linha fica em sem_confirmacao"},
    },
)
async def transmitir(
    chave: str = CHAVE,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> TransmissaoContingenciaOut:
    _exigir_escopo_de_transmissao(tenant)
    # Duas transmissões da mesma chave ao mesmo tempo: a segunda espera e vê o desfecho da primeira.
    await travar(db, tenant.id, f"contingencia:{chave}")
    linha = await _linha(db, tenant, chave, para_atualizar=True)
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    if not regra.transmissao_posterior:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"documento emitido na {regra.nome}: a SVC já é o autorizador e não há transmissão posterior "
                "(MOC 7.0 Anexo III §2.3.1; MOC CT-e 4.00 §11.3.3)"
            ),
            proxima_acao=f"consulte GET /v1/contingencia/{chave}",
        )
    if linha.status == STATUS_AUTORIZADA:
        return TransmissaoContingenciaOut(
            contingencia=contingencia.para_saida(linha),
            cstat=linha.ultimo_cstat or "",
            motivo=linha.ultimo_motivo,
            protocolo=(await _documento(db, linha)).protocolo,
            autorizado=True,
            ja_autorizado=True,
        )

    perfil = PERFIS[linha.modelo]
    documento = await _documento(db, linha)
    assinado = (documento.xml_assinado or "").encode("utf-8")
    url = await contingencia.url_do_servico(
        db,
        uf=linha.uf,
        modelo=linha.modelo,
        ambiente=linha.ambiente,
        servico=perfil.servico,
        rotulo=f"autorização de {perfil.rotulo}",
    )

    async def chamada():
        return await perfil.enviar(transporte, url, assinado)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(linha.uf, perfil.circuito),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {linha.uf}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o {perfil.rotulo} ({exc}); nada foi gravado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        contingencia.anotar_sem_confirmacao(linha, motivo=str(exc) or "sem resposta")
        documento.codigo_status = "SEM_CONF"
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o autorizador não respondeu; repetir esta transmissão é seguro (mesma chave: o autorizador "
                "recusa a segunda autorização)"
            ),
        ) from exc

    retorno = perfil.interpretar(resposta, assinado, chave)
    fora_do_prazo = contingencia.para_saida(linha).fora_do_prazo
    contingencia.anotar_tentativa(
        linha, cstat=retorno.cstat, motivo=retorno.motivo, autorizada=retorno.autorizada
    )
    documento.codigo_status = retorno.cstat[:10]
    documento.mensagem_status = (retorno.motivo or "")[:500] or None
    if retorno.autorizada:
        assert retorno.proc is not None  # `autorizada` exige o proc
        documento.protocolo = retorno.protocolo
        documento.xml_autorizado = retorno.proc.decode("utf-8")
    await auditoria.registrar(
        db,
        acao="contingencia.transmitir",
        recurso_tipo=perfil.tipo_documento,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="autorizada" if retorno.autorizada else retorno.cstat,
        detalhe={
            "chave": chave,
            "modelo": linha.modelo,
            "tp_emis": linha.tp_emis,
            "cstat": retorno.cstat,
            "fora_do_prazo": fora_do_prazo,
        },
    )
    await db.commit()
    return TransmissaoContingenciaOut(
        contingencia=contingencia.para_saida(linha),
        cstat=retorno.cstat,
        motivo=retorno.motivo,
        protocolo=retorno.protocolo if retorno.autorizada else None,
        autorizado=retorno.autorizada,
    )


@router.post(
    "/{chave}/epec",
    response_model=contingencia.ContingenciaOut,
    summary="(Re)envia o EPEC da NF-e ao Ambiente Nacional",
    responses={
        502: {"description": "SOAP Fault no AN; nada gravado"},
        504: {"description": "AN inacessível; repetir é seguro (573 = já registrado)"},
    },
)
async def enviar_epec(
    chave: str = CHAVE,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> contingencia.ContingenciaOut:
    _exigir_escopo_de_transmissao(tenant)
    await travar(db, tenant.id, f"contingencia:{chave}")
    linha = await _linha(db, tenant, chave, para_atualizar=True)
    if not regras.modalidade(linha.modelo, linha.tp_emis).evento_previo or linha.modelo != "55":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="EPEC só existe para NF-e emitida com tpEmis 4 (MOC 7.0 §3.3)",
            proxima_acao=f"consulte GET /v1/contingencia/{chave}",
        )
    if linha.status == STATUS_AUTORIZADA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="a NF-e já foi autorizada: o EPEC não se registra depois da autorização (MOC 7.0 §5.12.4)",
            proxima_acao=f"consulte GET /v1/contingencia/{chave}",
        )
    documento = await _documento(db, linha)
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o EPEC é assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    await contingencia_nfe.registrar_epec_da_nfe(
        db,
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        linha=linha,
        documento=documento,
        certificado=certificado,
        transporte=transporte,
    )
    await db.commit()
    return contingencia.para_saida(linha)


def _embrulhar(xml_assinado: str, raiz: str, ns: str) -> bytes:
    """Põe o documento assinado dentro do `proc` (sem protocolo) para o gerador ler os mesmos caminhos."""
    proc = etree.Element(f"{{{ns}}}{raiz}", nsmap={None: ns})
    proc.append(etree.fromstring(xml_assinado.encode("utf-8")))
    return etree.tostring(proc, xml_declaration=True, encoding="UTF-8")


@router.get(
    "/{chave}/representacao",
    summary="DANFE, DANFE NFC-e ou DAMDFE do documento em contingência",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        409: {
            "description": "Contingência sem direito a impresso (EPEC não registrado, SVC sem autorização)"
        },
    },
)
async def representacao(
    chave: str = CHAVE,
    via: Literal["consumidor", "estabelecimento"] = Query(
        default="consumidor",
        description="NFC-e off-line: `estabelecimento` imprime a 2ª via (MOC 7.0 Anexo IV §4)",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    linha = await _linha(db, tenant, chave)
    documento = await _documento(db, linha)
    tipo, formato, raiz, ns = _REPRESENTACAO[linha.modelo]
    if via == "estabelecimento" and linha.modelo != "65":
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a 2ª via 'do estabelecimento' é só da NFC-e off-line (MOC 7.0 Anexo IV §4)",
        )
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    info = InfoContingencia(via_estabelecimento=via == "estabelecimento")
    if documento.xml_autorizado:
        xml = documento.xml_autorizado.encode("utf-8")
    elif not regra.transmissao_posterior:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=f"documento da {regra.nome} sem autorização: não há impresso sem o protocolo da SVC",
        )
    elif regra.evento_previo and not linha.epec_protocolo:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=(
                "EPEC ainda não registrado: o DANFE em contingência EPEC só é impresso depois do protocolo do "
                "evento (MOC 7.0 §3.3.1)"
            ),
            proxima_acao=f"envie o EPEC em POST /v1/contingencia/{chave}/epec",
        )
    else:
        xml = _embrulhar(documento.xml_assinado or "", raiz, ns)
        if linha.epec_protocolo and linha.epec_registrado_em is not None:
            momento = linha.epec_registrado_em.astimezone(FUSO_BRASILIA)
            info = InfoContingencia(
                via_estabelecimento=info.via_estabelecimento,
                epec_protocolo=linha.epec_protocolo,
                epec_data=data_hora_completa(momento.isoformat(timespec="seconds")),
            )
    pdf = gerar_representacao(tipo, xml, formato=formato, contingencia=info)
    sufixo = "-via-estabelecimento" if info.via_estabelecimento else ""
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{tipo}-{chave}{sufixo}.pdf"',
            "Cache-Control": "no-store",
        },
    )


__all__ = ["router"]
