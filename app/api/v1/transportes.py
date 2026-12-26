"""Emissão de CT-e e MDF-e: gera, assina com o certificado do tenant e devolve o XML.

**Isto não transmite.** Devolve o XML assinado e validado contra o schema oficial; o envio ao
autorizador depende de credenciamento e não é feito aqui. A rota é honesta quanto a isso: o
`summary` diz "gera e assina", não "emite".

O tenant vem da API key (`tenant_atual`). Não há `tenant_id` no corpo — aceitá-lo permitiria
assinar em nome de outro CNPJ.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1 import transportes_idempotencia as idempotencia
from app.api.v1.transportes_idempotencia import ChaveOpcional
from app.certificates import service as certificados
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.erro_seguro import cnpj_recebido
from app.core.fiscal import em_brasilia
from app.cte import REGRA_XSD as REGRA_XSD_CTE
from app.cte import ErroCTe, ibscbs_pedido
from app.cte.gerador import DadosCTe
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cte.schemas import CTeIn
from app.cteos.gerador import DadosCTeOS
from app.ctesimp.gerador import DadosCTeSimp
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.mdfe import REGRA_XSD as REGRA_XSD_MDFE
from app.mdfe import ErroMDFe
from app.mdfe.gerador import DadosMDFe
from app.mdfe.gerador import gerar_assinado as gerar_mdfe
from app.mdfe.schemas import MDFeIn
from app.nfe import numeracao, responsavel_tecnico_servico
from app.transportes import registro
from app.tributario.aviso_total_dfe import CABECALHO_OPENAPI, cabecalho_do_xml
from notasbr.cadastros import CnpjAlfanumericoNaoAceito, normalizar_cnpj
from notasbr.chave import ChaveAcesso, codigo_uf, montar_chave

logger = logging.getLogger(__name__)

HTTP_422 = 422
router = APIRouter(prefix="/transportes", tags=["transporte"])

#: O XML assinado é a resposta; o cliente decide se transmite.
MEDIA_XML = "application/xml"


async def _identidade_documento(payload, *, tenant: Tenant, sessao: AsyncSession, modelo: int):
    """Reserva número por emitente, modelo, série e ambiente e completa a chave quando omitida.

    A chave fornecida pelo consumidor continua aceita para compatibilidade. Nesse caso ela precisa
    representar exatamente o número reservado; não existe caminho para escolher uma sequência já
    consumida. O cNF é apenas o componente aleatório da chave, não é segredo nem autorização.
    """
    reservado = await numeracao.reservar(
        sessao,
        tenant.id,
        emitente=payload.emitente.cnpj,
        # As rotas que chamam aqui só geram, em homologação.
        ambiente=tp_amb(AmbienteFiscal.HOMOLOGACAO),
        serie=payload.serie,
        modelo=modelo,
    )
    numero = payload.numero
    if numero is None and payload.chave is not None:
        numero = ChaveAcesso.parse(payload.chave).numero_int
    if numero is None:
        numero = reservado
    if numero != reservado:
        await sessao.rollback()
        raise HTTPException(
            status_code=409,
            detail="número fora da próxima sequência fiscal do emitente, série e modelo",
        )

    chave = payload.chave
    if chave is None:
        chave = montar_chave(
            c_uf=codigo_uf(payload.emitente.uf),
            aamm=em_brasilia(payload.data_emissao).strftime("%y%m"),
            cnpj=payload.emitente.cnpj,
            modelo=str(modelo),
            serie=payload.serie,
            numero=numero,
            tp_emis="1",
            c_nf=f"{secrets.randbelow(100_000_000):08d}",
        )
    return payload.model_copy(update={"numero": numero, "chave": chave})


async def com_dados_do_tenant[D: (DadosCTe, DadosCTeOS, DadosCTeSimp, DadosMDFe)](
    dados: D, *, sessao: AsyncSession, tenant: Tenant
) -> D:
    """O que o documento leva e é do tenant: o registro do transportador, quando o pedido não o traz (ONB-073), e o
    `infRespTec`.

    `infRespTec` no CT-e, CT-e OS, CT-e Simplificado e MDF-e (V7 §10.10): CNPJ, contato, e-mail e telefone, sem CSRT.

    Tenant sem os dados (D23) segue sem o grupo. O cofre não é aberto: o XSD desses documentos não define o
    cálculo do `hashCSRT` (`app.nfe.responsavel_tecnico`).
    """
    dados = await registro.completar(sessao, tenant.id, dados)
    responsavel = await responsavel_tecnico_servico.sem_csrt(sessao, tenant.id)
    return replace(dados, responsavel_tecnico=responsavel)


def recusa_de_leiaute(exc: Exception, *, regra: str) -> ErroDeCliente:
    """Leiaute recusou o documento montado: erro do pedido (`REGRA_LEIAUTE`, 422), o mesmo da NF-e v1 e do v2.

    `regra` é a fonte que recusou (XSD do documento/modal ou regra do MOC); a exceção pode trazer a própria
    (`ErroMDFe.regra`), que prevalece. Levantada **antes** de gravar e de transmitir: o `rollback` da sessão
    devolve o número reservado.
    """
    if isinstance(exc, CnpjAlfanumericoNaoAceito):
        # Não é erro do pedido: o leiaute oficial vigente ainda não aceita o CNPJ alfanumérico (ou a data).
        return ErroDeCliente(
            CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO,
            detalhe=str(exc),
            detalhes=[{"regra": regra, "recebido": str(exc)[:500]}],
        )
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": getattr(exc, "regra", regra), "recebido": str(exc)[:500]}],
    )


def exigir_certificado_do_emitente(certificado: object, cnpj_emitente: str | None) -> None:
    """Recusa assinar CT-e, CT-e OS ou MDF-e com o A1 de outro CNPJ.

    Uma guarda só para as rotas de geração (57, 58, 67) e para o fluxo de transmissão: assinar com
    certificado de outro titular produz documento que o autorizador recusa, e nas rotas de geração isso
    ainda queimaria número. Chamar **antes** de reservar a numeração.
    """
    cnpj_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    cnpj_do_emitente = normalizar_cnpj(cnpj_emitente)
    if cnpj_certificado != cnpj_do_emitente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ do emitente: "
                f"certificado {cnpj_certificado or 'sem CNPJ'}, emitente {cnpj_recebido(cnpj_do_emitente)}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )


async def _certificado_do_tenant(sessao: AsyncSession, tenant: Tenant, conf: Settings):
    """Carrega o A1 ativo do tenant ou recusa com mensagem acionável.

    Sem certificado não há assinatura, e sem assinatura o CT-e/MDF-e é inválido pelo schema —
    então a recusa é 422 com o endpoint que resolve, não 500.
    """
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise HTTPException(
            status_code=HTTP_422,
            detail=(
                "nenhum certificado A1 ativo para este tenant. "
                "Envie o .pfx em POST /v1/me/certificados."
            ),
        )
    return await certificados.abrir_para_uso(
        sessao, registro, operacao="consulta_transporte", settings=conf
    )


@router.post(
    "/cte",
    summary="Gera e assina um CT-e (não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "headers": CABECALHO_OPENAPI,
            "description": "XML do CT-e assinado e validado",
        },
        HTTP_422: {
            "description": (
                "Dados inválidos, certificado ausente ou CT-e fora do leiaute (`REGRA_LEIAUTE`: XSD do "
                "documento ou do modal rodoviário)"
            )
        },
    },
)
async def gerar_cte_assinado(
    payload: CTeIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    idempotency_key: ChaveOpcional = None,
) -> Response:
    idem = await idempotencia.abrir(
        sessao,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE,
        rota="POST /v1/transportes/cte",
        corpo=payload,
    )
    if idem is not None and idem.existente is not None:
        return Response(
            content=(idem.existente.xml_assinado or "").encode("utf-8"),
            media_type=MEDIA_XML,
            headers=cabecalho_do_xml(idem.existente.xml_assinado),
        )
    # Geração local, sem transmissão (a rota que transmite é `/cte/emitir`): o documento sai e fica em
    # homologação, e o `tpAmb` declarado vem do mesmo valor que é gravado.
    ambiente = AmbienteFiscal.HOMOLOGACAO
    ibscbs_pedido.conferir(
        [(None, payload.ibscbs)],
        emitente=payload.emitente,
        data_emissao=payload.data_emissao,
        ambiente=ambiente,
    )
    certificado = await _certificado_do_tenant(sessao, tenant, conf)
    exigir_certificado_do_emitente(certificado, payload.emitente.cnpj)
    payload = await _identidade_documento(
        payload, tenant=tenant, sessao=sessao, modelo=numeracao.MODELO_CTE
    )
    try:
        dados = await com_dados_do_tenant(
            payload.para_dominio(ambiente=tp_amb(ambiente)), sessao=sessao, tenant=tenant
        )
        xml = gerar_cte(dados, certificado)
    except ErroCTe as exc:
        # O schema (documento ou modal) recusou: é erro do cliente (dados), não do servidor.
        raise recusa_de_leiaute(exc, regra=REGRA_XSD_CTE) from exc
    except CnpjAlfanumericoNaoAceito as exc:
        raise recusa_de_leiaute(exc, regra=REGRA_XSD_CTE) from exc
    except ValueError as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.CTE,
        ambiente=ambiente,
        chave=payload.chave,
        numero=str(payload.numero),
        serie=str(payload.serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    if idem is not None:
        idem.vincular(documento)
    # A rota só gera localmente: sem transmissão, não há protocolo nem status de autorização.
    await sessao.commit()
    logger.info(
        "CT-e gerado e assinado",
        extra={"tenant_id": str(tenant.id), "chave": payload.chave},
    )
    return Response(content=xml, media_type=MEDIA_XML, headers=cabecalho_do_xml(xml.decode()))


@router.post(
    "/mdfe",
    summary="Gera e assina um MDF-e (não transmite)",
    response_class=Response,
    responses={
        200: {"content": {MEDIA_XML: {}}, "description": "XML do MDF-e assinado e validado"},
        HTTP_422: {
            "description": (
                "Dados inválidos, certificado ausente ou MDF-e fora do leiaute (`REGRA_LEIAUTE`: XSD do "
                "documento, XSD do modal rodoviário ou regra do MOC)"
            )
        },
    },
)
async def gerar_mdfe_assinado(
    payload: MDFeIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    idempotency_key: ChaveOpcional = None,
) -> Response:
    idem = await idempotencia.abrir(
        sessao,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.MDFE,
        rota="POST /v1/transportes/mdfe",
        corpo=payload,
    )
    if idem is not None and idem.existente is not None:
        return Response(
            content=(idem.existente.xml_assinado or "").encode("utf-8"), media_type=MEDIA_XML
        )
    certificado = await _certificado_do_tenant(sessao, tenant, conf)
    exigir_certificado_do_emitente(certificado, payload.emitente.cnpj)
    payload = await _identidade_documento(
        payload, tenant=tenant, sessao=sessao, modelo=numeracao.MODELO_MDFE
    )
    # Geração local, sem transmissão (a rota que transmite é `/mdfe/emitir`): o documento sai e fica em
    # homologação, e o `tpAmb` declarado vem do mesmo valor que é gravado.
    ambiente = AmbienteFiscal.HOMOLOGACAO
    try:
        dados = await com_dados_do_tenant(
            payload.para_dominio(ambiente=tp_amb(ambiente)), sessao=sessao, tenant=tenant
        )
        xml = gerar_mdfe(dados, certificado)
    except ErroMDFe as exc:
        # XSD do documento, XSD do modal ou regra do MOC: nada é gravado e o número volta com o rollback.
        raise recusa_de_leiaute(exc, regra=REGRA_XSD_MDFE) from exc
    except CnpjAlfanumericoNaoAceito as exc:
        raise recusa_de_leiaute(exc, regra=REGRA_XSD_MDFE) from exc
    except ValueError as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.MDFE,
        ambiente=ambiente,
        chave=payload.chave,
        numero=str(payload.numero),
        serie=str(payload.serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    if idem is not None:
        idem.vincular(documento)
    # A rota só gera localmente: sem transmissão, não há protocolo nem status de autorização.
    await sessao.commit()
    logger.info(
        "MDF-e gerado e assinado",
        extra={"tenant_id": str(tenant.id), "chave": payload.chave},
    )
    return Response(content=xml, media_type=MEDIA_XML)
