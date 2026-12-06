"""Transmissão de CT-e (57) e MDF-e (58): gera, assina, valida, transmite e persiste a prova.

Os dois documentos têm o mesmo problema e o mesmo desenho, então compartilham o fluxo — duplicar cem linhas
duas vezes é como as duas cópias divergem. O que muda por documento é pequeno e explícito: modelo, serviço da
tabela oficial, gerador, transmissor e o par interpretar/validar do retorno.

Ordem do fluxo, e por que ela importa:

1. **escopo de transmissão** — emitir não é leitura;
2. **certificado do tenant** — sem A1 não há assinatura, e sem assinatura o documento é inválido pelo schema;
3. **gera e assina**, e o gerador já valida no XSD antes de sair;
4. **URL da tabela oficial** — por UF e ambiente; nenhum endereço literal no código;
5. **circuito por UF** — autorizador de CT-e/MDF-e caindo não pode derrubar a NF-e;
6. **interpreta** o retorno e **só marca autorizado com protocolo presente**; `103`/`105` são processamento;
7. **grava o `proc`** (documento assinado + protocolo) validado no schema, e audita.

Sem retentativa automática: reenviar às cegas pode duplicar documento fiscal. Timeout depois do envio grava
`SEM_CONF` e a mensagem manda consultar a chave antes de reenviar.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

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
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import ErroCTe
from app.cte import autorizacao as cte_autorizacao
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cte.schemas import CTeIn
from app.cte.transmissao import enviar as enviar_cte
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.mdfe import ErroMDFe
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe.gerador import gerar_assinado as gerar_mdfe
from app.mdfe.schemas import MDFeIn
from app.mdfe.transmissao import enviar as enviar_mdfe
from app.nfe.transporte import ClienteSefaz, ErroTransporte, RespostaSefaz, TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_CTE = "57"
MODELO_MDFE = "58"


class CTeTransmissaoIn(CTeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: str = Field(min_length=44, max_length=44, pattern=r"^\d{44}$")
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )


class MDFeTransmissaoIn(MDFeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: str = Field(min_length=44, max_length=44, pattern=r"^\d{44}$")
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )


class DocumentoEmitidoOut(BaseModel):
    chave: str
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com cStat 100/150 e protocolo gravado")
    em_processamento: bool = False


@dataclass(frozen=True, slots=True)
class _Perfil:
    """O que muda de um documento para o outro. O resto do fluxo é comum."""

    tipo: str
    modelo: str
    servico: ServicoSefaz
    rotulo: str
    erros_de_geracao: tuple[type[Exception], ...]


PERFIL_CTE = _Perfil(
    tipo="cte",
    modelo=MODELO_CTE,
    servico=ServicoSefaz.CTE_RECEPCAO_SINC,
    rotulo="CT-e",
    erros_de_geracao=(ErroCTe, ValueError),
)
PERFIL_MDFE = _Perfil(
    tipo="mdfe",
    modelo=MODELO_MDFE,
    servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
    rotulo="MDF-e",
    erros_de_geracao=(ErroMDFe, ValueError),
)


async def _url_do_servico(
    db: AsyncSession, *, perfil: _Perfil, uf: str, ambiente: AmbienteFiscal
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == perfil.modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == perfil.servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {perfil.rotulo} para {uf.upper()} no ambiente {ambiente.value}",
        )
    return url


async def _fluxo(
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    perfil: _Perfil,
    chave: str,
    cnpj_emitente: str,
    numero: int,
    serie: int,
    uf: str,
    ambiente: AmbienteFiscal,
    assinar: Callable[[Any, Any], bytes],
    para_dominio: Any,
    transmitir: Callable[[bytes, str], Awaitable[RespostaSefaz]],
    interpretar: Callable[[Any], Any],
    montar_proc: Callable[[Any, bytes], bytes | None],
    validar_proc: Callable[..., None],
) -> DocumentoEmitidoOut:
    _exigir_escopo_de_transmissao(tenant)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix

    # Duas transmissões simultâneas da mesma chave passam pelo pré-check e **as duas chamam o
    # autorizador**; a segunda só descobre a duplicata ao commitar. Serializa por (tipo, chave)
    # antes de consultar: a segunda espera o commit da primeira e devolve a prova, sem retransmitir.
    await travar(db, tenant_id, f"transmissao:{perfil.tipo}:{chave}")

    # Replay da mesma chave: transmitir de novo e só então descobrir que o documento
    # existe custa uma segunda chamada ao autorizador e termina em 500 na constraint.
    # Sucesso anterior devolve a prova; tentativa sem confirmação devolve 504 com a
    # instrução de consultar — reenviar às cegas é como se duplica documento fiscal.
    existente = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento == perfil.tipo,
            FiscalDocument.chave == chave,
        )
    )
    if existente is not None:
        if existente.protocolo:
            return DocumentoEmitidoOut(
                chave=existente.chave or chave,
                cstat=existente.codigo_status or "",
                motivo=existente.mensagem_status,
                protocolo=existente.protocolo,
                autorizado=True,
            )
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"tentativa anterior deste {perfil.rotulo} terminou sem confirmação "
                f"(status {existente.codigo_status or 'SEM_CONF'}); reenviar pode duplicar"
            ),
            proxima_acao=f"consulte a chave {chave} antes de reenviar",
        )

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=f"nenhum certificado A1 ativo: o {perfil.rotulo} precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")

    # Assinar com certificado de outro CNPJ produz XML recusado pela SEFAZ depois de queimar
    # número. NF-e já compara titular e emitente; CT-e/MDF-e precisam da mesma guarda.
    cnpj_certificado = re.sub(r"\D", "", getattr(certificado, "cnpj", None) or "")
    cnpj_do_emitente = re.sub(r"\D", "", cnpj_emitente or "")
    if cnpj_certificado != cnpj_do_emitente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ do emitente: "
                f"certificado {cnpj_certificado or 'sem CNPJ'}, emitente {cnpj_do_emitente or 'vazio'}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )

    try:
        assinado = assinar(para_dominio, certificado)
    except perfil.erros_de_geracao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    url = await _url_do_servico(db, perfil=perfil, uf=uf, ambiente=ambiente)

    async def chamada() -> RespostaSefaz:
        return await transmitir(assinado, url)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf.upper(), perfil.tipo),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf.upper()}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroTransporte as exc:
        await _marcar_sem_confirmacao(
            db,
            tenant_id=tenant_id,
            tipo=perfil.tipo,
            ambiente=ambiente,
            chave=chave,
            motivo=str(exc),
            numero=numero,
            serie=serie,
            xml_assinado=assinado.decode("utf-8", errors="replace"),
        )
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
        ) from exc

    resultado = interpretar(resposta.elemento)
    chave_final = getattr(resultado, "chave", None) or chave

    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=perfil.tipo,
        ambiente="producao" if ambiente == AmbienteFiscal.PRODUCAO else "homologacao",
        chave=chave_final,
        numero=str(numero),
        serie=str(serie),
        codigo_status=resultado.cstat,
        mensagem_status=resultado.motivo,
        protocolo=resultado.protocolo,
        xml_assinado=assinado.decode("utf-8"),
    )

    if resultado.autorizada:
        proc = montar_proc(resultado, assinado)
        if proc is None:
            # Autorização sem protocolo não é autorização (A5): não grava como autorizada.
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"autorizador respondeu {resultado.cstat} sem protocolo de {perfil.rotulo}: "
                    "o documento não será marcado como autorizado"
                ),
            )
        validar_proc(proc)
        documento.xml_autorizado = proc.decode("utf-8")

    db.add(documento)
    await db.commit()

    await auditoria.registrar(
        db,
        acao=f"{perfil.tipo}.emissao",
        recurso_tipo=perfil.tipo,
        recurso_id=chave_final,
        ator=ator,
        tenant_id=tenant_id,
        resultado="autorizada" if resultado.autorizada else resultado.cstat,
        detalhe={
            "chave": chave_final,
            "cstat": resultado.cstat,
            "uf": uf.upper(),
            "modelo": perfil.modelo,
            "serie": str(serie),
            "numero": str(numero),
        },
    )
    await db.commit()

    return DocumentoEmitidoOut(
        chave=chave_final,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        autorizado=resultado.autorizada,
        em_processamento=resultado.em_processamento,
    )


async def _marcar_sem_confirmacao(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tipo: str,
    ambiente: AmbienteFiscal,
    chave: str,
    motivo: str,
    numero: int | None = None,
    serie: int | None = None,
    xml_assinado: str | None = None,
) -> None:
    """Timeout depois do envio: grava `SEM_CONF` para o documento não ficar invisível.

    `SEM_CONF` (o mesmo sentinela da NF-e) significa "foi enviado e não sabemos o desfecho"; a consulta por
    chave é que resolve. O ambiente é o que foi usado no envio, não um palpite.

    O XML assinado vai junto: sem ele, uma autorização descoberta depois na consulta não teria como
    montar o `cteProc`/`mdfeProc` — a prova fiscal existiria no autorizador e não aqui.
    """
    db.add(
        FiscalDocument(
            tenant_id=tenant_id,
            tipo_documento=tipo,
            ambiente="producao" if ambiente == AmbienteFiscal.PRODUCAO else "homologacao",
            chave=chave,
            numero=str(numero) if numero is not None else None,
            serie=str(serie) if serie is not None else None,
            codigo_status="SEM_CONF",
            mensagem_status=motivo[:500],
            xml_assinado=xml_assinado,
        )
    )
    await db.commit()


@router.post(
    "/cte/emitir",
    response_model=DocumentoEmitidoOut,
    summary="Emite CT-e: gera, assina, valida, transmite e persiste o protocolo",
)
async def emitir_cte(
    pedido: CTeTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> DocumentoEmitidoOut:
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        perfil=PERFIL_CTE,
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        uf=pedido.emitente.uf,
        ambiente=_ambiente(pedido.ambiente),
        assinar=gerar_cte,
        para_dominio=pedido.para_dominio(),
        transmitir=lambda assinado, url: enviar_cte(
            ClienteSefaz(transporte), url=url, cte_assinado=assinado
        ),
        interpretar=cte_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.procnfe(assinado),
        validar_proc=cte_autorizacao.validar_proc,
    )


@router.post(
    "/mdfe/emitir",
    response_model=DocumentoEmitidoOut,
    summary="Emite MDF-e: gera, assina, valida, transmite e persiste o protocolo",
)
async def emitir_mdfe(
    pedido: MDFeTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> DocumentoEmitidoOut:
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        perfil=PERFIL_MDFE,
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        uf=pedido.uf_inicio,
        ambiente=_ambiente(pedido.ambiente),
        assinar=gerar_mdfe,
        para_dominio=pedido.para_dominio(),
        transmitir=lambda assinado, url: enviar_mdfe(
            ClienteSefaz(transporte), url=url, mdfe_assinado=assinado
        ),
        interpretar=mdfe_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=mdfe_autorizacao.validar_proc,
    )


def _ambiente(nome: str) -> AmbienteFiscal:
    return AmbienteFiscal.PRODUCAO if nome == "producao" else AmbienteFiscal.HOMOLOGACAO


__all__ = [
    "MODELO_CTE",
    "MODELO_MDFE",
    "router",
]
