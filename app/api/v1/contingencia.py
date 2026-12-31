"""`/v1/contingencia` — regularização dos documentos emitidos em contingência (NF-e, NFC-e, CT-e, CT-e OS, MDF-e e
NFCom, NF3e, NFAg e NFGás).

O documento nasce nas rotas de emissão de cada modelo (`/v1/nfe/emitir`, `/v1/nfce/emitir`, `/v1/nfce/gerar`,
`/v1/transportes/cte/emitir`, `/v1/transportes/cte-os/emitir`, `/v1/transportes/mdfe/emitir`, `/v1/nfcom/emitir`,
`/v1/nf3e/emitir`, `/v1/nfag/emitir`, `/v1/nfgas/emitir`) com o `tpEmis` da contingência. Daqui em diante o caminho é
comum:

- `GET /v1/contingencia` lista o que está em contingência, com o prazo do manual e `fora_do_prazo`;
- `POST /v1/contingencia/{chave}/transmitir` envia ao autorizador **normal** o XML gravado na emissão, com a mesma
  chave (MOC 7.0 Anexo IV §3; Anexo III §2.3.1; MOC MDF-e 3.00b §11.1; MOC CT-e 4.00 §11.3.4). Documento autorizado
  na SVC não é retransmitido ("As NF-e emitidas com uma das SVC não precisam ser transmitidas para a SEFAZ de
  origem"; no CT-e, "não existe necessidade de transmissão do CTe para SEFAZ de origem", MOC CT-e 4.00 §11.2 c));
- `POST /v1/contingencia/{chave}/epec` (re)envia o EPEC da NF-e ao AN — repetir é seguro: `573` é "já registrado".
  O EPEC do CT-e deixou de ser aceito (NT CT-e 2026.004 v1.02 §6, rejeição 629);
- `GET /v1/contingencia/{chave}/representacao` imprime o documento em contingência (antes da autorização, com o
  texto que o manual manda), ou o autorizado depois.

Erros do catálogo, como nas demais transmissões: queda e SOAP Fault (que não prova que o documento ficou de fora) são
504 `AUTORIZADOR_INACESSIVEL` com a linha em `sem_confirmacao` — repetir é seguro: a chave é consultada antes, e o
documento só é reenviado se o autorizador responder que ela não consta (217).

Nada fica travado no banco durante a rede: o envio é marcado na linha e confirmado antes (`app.contingencia.servico`),
e a repetição com o envio em voo responde 409 `IDEMPOTENCIA_EM_ANDAMENTO`.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from lxml import etree
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.bpe import servico as bpe_servico
from app.bpe.variante import TA, TM, da_raiz
from app.cadastro.logos import logo_do_emitente
from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.contingencia import consulta, desfecho, regras
from app.contingencia import nfe as contingencia_nfe
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import NUCLEO, perfil_do_documento
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import marca_simulada
from app.contrato_v2.simulador_contingencia import (
    URL_SIMULADOR,
    autorizador_simulado,
    circuito_simulado,
)
from app.contrato_v2.venda import conferir_documento_e_soltar
from app.core import auditoria, retorno_de_evento
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.identificadores import ChaveDeAcesso
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import (
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
    modelo_do_codigo,
)
from app.cte.autorizacao import TAG_CTE_SIMP
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.comum import InfoContingencia, data_hora_completa
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfce_desenho import DESCRICAO_DA_LARGURA, LarguraDaBobina
from app.danfe.situacao import situacao_do_documento
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import (
    STATUS,
    STATUS_AUTORIZADA,
    STATUS_FINAIS,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.reconciliacao import (
    autorizacao_vigente,
    cstat_gravado,
    motivo_gravado,
    tem_autorizacao,
)
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem

router = APIRouter(prefix="/contingencia", tags=["contingencia"])

ChaveDaContingencia = Annotated[
    ChaveDeAcesso, Path(description="chave de acesso (44 posições; CNPJ alfanumérico aceito)")
]
StatusContingencia = Literal[
    "pendente", "autorizada", "rejeitada", "sem_confirmacao", "epec_recusado"
]
assert set(StatusContingencia.__args__) == set(STATUS)  # type: ignore[attr-defined]

#: Representação por modelo: (documento, formato, raiz do `proc`, namespace, versão do leiaute).
_REPRESENTACAO: dict[str, tuple[str, str, str, str, str]] = {
    "55": ("nfe", "danfe", "nfeProc", "http://www.portalfiscal.inf.br/nfe", "4.00"),
    "65": ("nfce", "cupom", "nfeProc", "http://www.portalfiscal.inf.br/nfe", "4.00"),
    "58": ("mdfe", "damdfe", "mdfeProc", "http://www.portalfiscal.inf.br/mdfe", "3.00"),
    "57": ("cte", "dacte", "cteProc", "http://www.portalfiscal.inf.br/cte", "4.00"),
    "67": ("cteos", "dacte_os", "cteOSProc", "http://www.portalfiscal.inf.br/cte", "4.00"),
    "63": ("bpe", "dabpe", "bpeProc", "http://www.portalfiscal.inf.br/bpe", "1.00"),
    # DF-e do núcleo comum (NFCom, NFAg, NFGás): o documento auxiliar do perfil.
    **{
        modelo: (perfil.slug, perfil.formato_pdf, perfil.proc, perfil.ns, perfil.versao)
        for modelo, perfil in NUCLEO.items()
    },
    "66": ("nf3e", "danf3e", "nf3eProc", "http://www.portalfiscal.inf.br/nf3e", "1.00"),
    "99": ("dce", "dace", "dceProc", "http://www.portalfiscal.inf.br/dce", "1.00"),
}


class TransmissaoContingenciaOut(BaseModel):
    """Desfecho da transmissão posterior. `autorizado` só com protocolo gravado no documento (A5)."""

    contingencia: contingencia.ContingenciaOut
    cstat: str = ""
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = False
    ja_autorizado: bool = Field(default=False, description="já estava autorizado: nada foi enviado")
    proxima_acao: str | None = Field(
        default=None,
        description="o que fazer quando o desfecho não é conclusivo (duplicidade: consultar a situação)",
    )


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


def _slug_do_modelo(linha: DocumentoContingencia, documento: FiscalDocument) -> str:
    """Slug de `producao_modelos`: o do modelo, e no 63 o da variante (BP-e normal, TM ou TA) pela raiz do XML."""
    if linha.modelo == "63":
        return da_raiz(documento.xml_assinado).slug
    return modelo_do_codigo(linha.modelo)


async def _documento(
    db: AsyncSession, linha: DocumentoContingencia, *, para_atualizar: bool = False
) -> FiscalDocument:
    if para_atualizar:
        documento = await reler_com_trava(
            db, linha.tenant_id, FiscalDocument.id == linha.fiscal_document_id
        )
    else:
        documento = await db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == linha.tenant_id,
                FiscalDocument.id == linha.fiscal_document_id,
            )
        )
    # Inalcançável: a chave estrangeira composta (tenant_id, fiscal_document_id) com CASCADE impede a linha órfã.
    assert documento is not None
    return documento


def _xml_assinado(documento: FiscalDocument) -> bytes:
    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe="documento em contingência sem o XML assinado gravado na emissão",
        )
    return documento.xml_assinado.encode("utf-8")


async def _sincronizar(
    db: AsyncSession, tenant: Tenant, linha: DocumentoContingencia, documento: FiscalDocument
) -> bool:
    return await desfecho.sincronizar(
        db, ator=tenant.api_key_prefix, tenant_id=tenant.id, linha=linha, documento=documento
    )


def _ja_autorizada(
    linha: DocumentoContingencia, documento: FiscalDocument
) -> TransmissaoContingenciaOut:
    vigente = autorizacao_vigente(documento)
    return TransmissaoContingenciaOut(
        contingencia=contingencia.para_saida(linha),
        cstat=cstat_gravado(documento),
        motivo=linha.ultimo_motivo if vigente else motivo_gravado(documento),
        protocolo=documento.protocolo,
        autorizado=vigente,
        ja_autorizado=True,
    )


def _concluida_por_outra() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe=(
            "outra requisição concluiu ou retomou a transmissão deste documento enquanto esta aguardava o "
            "autorizador; repita o pedido para ver o desfecho"
        ),
    )


@router.get(
    "",
    response_model=list[contingencia.ContingenciaOut],
    summary="Documentos emitidos em contingência, com prazo de transmissão e situação",
)
async def listar(
    status: StatusContingencia | None = None,
    modelo: Literal["55", "57", "58", "62", "63", "65", "66", "67", "75", "76", "99"] | None = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[contingencia.ContingenciaOut]:
    linhas = await contingencia.listar(db, tenant_id=tenant.id, status=status, modelo=modelo)
    await marca_simulada.anotar(db, tenant.id, chaves=[linha.chave for linha in linhas])
    return [contingencia.para_saida(linha) for linha in linhas]


@router.get(
    "/{chave}",
    response_model=contingencia.ContingenciaOut,
    summary="Situação da contingência de um documento",
)
async def consultar(
    chave: ChaveDaContingencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> contingencia.ContingenciaOut:
    linha = await _linha(db, tenant, chave)
    await _sincronizar(db, tenant, linha, await _documento(db, linha))
    return contingencia.para_saida(linha)


@router.post(
    "/{chave}/transmitir",
    response_model=TransmissaoContingenciaOut,
    summary="Transmite ao autorizador normal o documento emitido em contingência (mesma chave)",
    responses={
        409: {
            "description": (
                "Documento autorizado na SVC: não se retransmite; ou IDEMPOTENCIA_EM_ANDAMENTO: outra requisição "
                "está transmitindo este documento, e nada foi reenviado; ou NF-e em EPEC sem o evento registrado"
            )
        },
        504: {
            "description": "Autorizador inacessível ou SOAP Fault: pode ter sido recebido; a linha fica em sem_confirmacao"
        },
    },
)
async def transmitir(
    chave: ChaveDaContingencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> TransmissaoContingenciaOut:
    return await transmitir_linha(
        db, tenant, chave, transporte=transporte, ator=tenant.api_key_prefix
    )


async def transmitir_linha(
    db: AsyncSession, tenant: Tenant, chave: str, *, transporte: TransporteSOAP, ator: str
) -> TransmissaoContingenciaOut:
    """A transmissão posterior, comum a esta rota, à do `/v2` e ao worker (`app.contingencia.regularizacao_v2`)."""
    exigir_escopo_de_transmissao(tenant)
    # Fotografia do tenant: o `rollback` depois da rede expira o objeto da sessão.
    tenant_id = tenant.id
    lida = await _linha(db, tenant, chave)
    ambiente = lida.ambiente
    await desfecho.resolver_anterior(db, linha=lida, transporte=transporte, ator=ator)
    trava = f"contingencia:{chave}"
    # Serializa a leitura e a marca do envio; o commit a solta **antes** da rede.
    await travar(db, tenant_id, trava)
    await contingencia.travar_contador(db, tenant_id=tenant_id, chave=chave, ambiente=ambiente)
    linha = await _linha(db, tenant, chave, para_atualizar=True)
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    if not regra.transmissao_posterior:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"documento emitido na {regra.nome}: a SVC já é o autorizador e não há transmissão posterior "
                f"({regra.fonte})"
            ),
            proxima_acao=f"consulte GET /v1/contingencia/{chave}",
        )
    documento = await _documento(db, linha)
    if await _sincronizar(db, tenant, linha, documento):
        return _ja_autorizada(linha, documento)
    if contingencia.encerrada_sem_epec(linha):
        await db.commit()
        return TransmissaoContingenciaOut(
            contingencia=contingencia.para_saida(linha),
            cstat=linha.ultimo_cstat or "",
            motivo=linha.ultimo_motivo,
            proxima_acao=(
                "a nota terminou sem nada transmitido: o EPEC dela nunca foi registrado, e outra nota da mesma venda vale"
            ),
        )
    contingencia.exigir_sem_envio_vigente(linha)
    contingencia_v2.exigir_nao_denegada(linha)
    await contingencia_v2.exigir_nao_substituida(db, linha)
    # Produção (E9) depois de devolver a autorização já gravada e antes da rede.
    exigir_producao_habilitada(
        tenant, modelo=_slug_do_modelo(linha, documento), ambiente=ambiente_fiscal(linha.ambiente)
    )

    assinado = _xml_assinado(documento)
    perfil = perfil_do_documento(linha.modelo, assinado)
    simulada = await contingencia_v2.e_simulada(db, linha)
    circuito = chave_sefaz(linha.uf, perfil.circuito, ambiente=linha.ambiente, modelo=perfil.modelo)
    if simulada:
        transporte = autorizador_simulado(linha.modelo)
        url, circuito = URL_SIMULADOR, circuito_simulado(perfil.circuito)
    elif perfil.endereco is not None:
        url = perfil.endereco(linha.ambiente)
    else:
        url = await contingencia.url_do_servico(
            db,
            uf=linha.uf,
            modelo=linha.modelo,
            ambiente=linha.ambiente,
            servico=perfil.servico,
            rotulo=f"autorização de {perfil.rotulo}",
        )

    # Envio anterior sem desfecho (queda, 204, autorização sem prova ou processo que caiu no meio): o documento pode estar
    # autorizado.
    alvo = (
        await consulta.alvo_da_linha(db, linha, simulada=simulada)
        if contingencia.status_vigente(linha) == STATUS_SEM_CONFIRMACAO
        else None
    )
    falta_o_epec = (
        ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="o EPEC desta NF-e não está registrado: a nota só é transmitida depois dele (MOC 7.0 §3.3.1)",
            proxima_acao=f"envie o EPEC em POST /v1/contingencia/{chave}/epec",
        )
        if contingencia_v2.falta_o_epec(linha)
        else None
    )
    if falta_o_epec is not None and alvo is None:
        raise falta_o_epec
    uf, modelo, tp_emis, documento_id = linha.uf, linha.modelo, linha.tp_emis, documento.id
    como_consultar = desfecho.como_consultar(linha, documento)
    await contingencia.exigir_fora_de_inutilizacao(db, linha, simulada=simulada)
    reservado = contingencia.reservar_envio(
        linha, ate=retorno_de_evento.agora() + contingencia.RESERVA_DO_ENVIO
    )
    await db.commit()

    async def retomar() -> tuple[DocumentoContingencia, FiscalDocument, bool]:
        """Depois da rede: trava da chave, linha e documento relidos, nesta ordem (a mesma do worker). O último valor
        diz se o documento já está autorizado: a consulta pela chave pode ter gravado a prova enquanto isso."""
        await db.rollback()
        await travar(db, tenant_id, trava)
        linha = await contingencia.obter(db, tenant_id=tenant_id, chave=chave, para_atualizar=True)
        assert linha is not None  # só o CASCADE do tenant a apaga
        documento = await _documento(db, linha, para_atualizar=True)
        autorizada = await desfecho.sincronizar(
            db, ator=ator, tenant_id=tenant_id, linha=linha, documento=documento
        )
        return linha, documento, autorizada

    async def sem_envio(erro: Exception) -> TransmissaoContingenciaOut:
        """Nada saiu: a linha volta a ser o que era e o erro sobe, a menos que o documento já esteja autorizado."""
        linha, documento, autorizada = await retomar()
        if autorizada:
            return _ja_autorizada(linha, documento)
        if contingencia.e_dono(linha, reservado.dono):
            contingencia.desfazer_envio(linha, reservado)
        await db.commit()
        raise erro

    if alvo is not None:
        try:
            cstat = await consulta.consultar(
                db, alvo, transporte, origem=Origem(ator, "contingencia.transmitir")
            )
        except consulta.ConsultaSemDesfecho:
            cstat = None
        except (ErroDeCliente, ErroCertificado) as exc:
            # O A1 não abriu para o mTLS: nenhuma conexão foi feita.
            return await sem_envio(exc)
        if cstat != consulta.CSTAT_NAO_CONSTA:
            achado = "não respondeu" if cstat is None else f"respondeu cStat {cstat}"
            return await sem_envio(
                ErroDeCliente(
                    CodigoErro.AUTORIZADOR_INACESSIVEL,
                    detalhe=(
                        f"o envio anterior ficou sem desfecho e a consulta da chave {achado}; nada foi reenviado"
                    ),
                    proxima_acao=f"repita o pedido, ou consulte a chave: {como_consultar}",
                    pode_ter_sido_processada=True,
                )
            )
        if falta_o_epec is not None:
            return await sem_envio(falta_o_epec)
        linha, documento, autorizada = await retomar()
        if autorizada:
            return _ja_autorizada(linha, documento)
        if not contingencia.e_dono(linha, reservado.dono):
            raise _concluida_por_outra()
        await db.commit()

    try:
        # Uma venda, uma nota: a prova de outra tentativa pode ter chegado depois que o documento foi emitido.
        await conferir_documento_e_soltar(db, tenant_id, documento_id)
    except ErroDeCliente as exc:
        return await sem_envio(exc)

    async def chamada():
        return await perfil.enviar(transporte, url, assinado)

    try:
        resposta = await executar(
            registro_padrao,
            circuito,
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        return await sem_envio(
            ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=f"circuito aberto para {uf}; tente em {exc.retry_after_s:.0f}s",
                pode_ter_sido_processada=False,
            )
        )
    except (ErroDeCliente, ErroCertificado) as exc:
        return await sem_envio(exc)
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: não prova que o documento não foi recebido; a linha fica sem confirmação.
        linha, documento, autorizada = await retomar()
        if autorizada:
            return _ja_autorizada(linha, documento)
        if not contingencia.e_dono(linha, reservado.dono):
            raise _concluida_por_outra() from exc
        contingencia.anotar_sem_confirmacao(linha, motivo=str(exc) or "sem resposta")
        contingencia.devolver_a_fila(linha)
        documento.codigo_status = "SEM_CONF"
        await desfecho.acompanhar_v2(db, linha, documento)
        await auditoria.registrar(
            db,
            acao="contingencia.transmitir",
            recurso_tipo=perfil.tipo_documento,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado="sem_confirmacao",
            detalhe={"chave": chave, "modelo": modelo, "tp_emis": tp_emis},
        )
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o autorizador não respondeu; repetir esta transmissão é seguro: a chave é consultada antes de "
                "qualquer reenvio"
            ),
            pode_ter_sido_processada=True,
        ) from exc

    retorno = perfil.interpretar(resposta, assinado, chave)
    linha, documento, autorizada = await retomar()
    if autorizada:
        return _ja_autorizada(linha, documento)
    # A autorização com prova é gravada sempre; recusa e duplicidade, só por quem ainda é o dono do envio.
    if not (retorno.autorizada or contingencia.e_dono(linha, reservado.dono)):
        raise _concluida_por_outra()
    proxima_acao = await desfecho.gravar_retorno(
        db,
        ator=ator,
        tenant_id=tenant_id,
        tipo_documento=perfil.tipo_documento,
        linha=linha,
        documento=documento,
        retorno=retorno,
    )
    contingencia.devolver_a_fila(linha)
    gravou_autorizacao = linha.status == STATUS_AUTORIZADA and tem_autorizacao(documento)
    protocolo_gravado = documento.protocolo
    await db.commit()
    return TransmissaoContingenciaOut(
        contingencia=contingencia.para_saida(linha),
        cstat=retorno.cstat,
        motivo=retorno.motivo,
        # A5: autorizado só com o protocolo e o `proc` gravados no documento, não pelo que o retorno diz de si.
        protocolo=protocolo_gravado if gravou_autorizacao else None,
        autorizado=gravou_autorizacao,
        proxima_acao=proxima_acao,
    )


@router.post(
    "/{chave}/epec",
    response_model=contingencia.ContingenciaOut,
    summary="(Re)envia o EPEC da NF-e ao Ambiente Nacional",
    responses={
        409: {
            "description": (
                "NF-e sem EPEC ou já autorizada; ou IDEMPOTENCIA_EM_ANDAMENTO: o EPEC ou a transmissão desta nota está "
                "na rede por outra requisição, e nada foi reenviado"
            )
        },
        504: {
            "description": "AN inacessível ou SOAP Fault (o Fault não prova que o EPEC ficou de fora): repita o mesmo pedido (573 = já registrado)"
        },
    },
)
async def enviar_epec(
    chave: ChaveDaContingencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> contingencia.ContingenciaOut:
    return await enviar_epec_da_linha(
        db, tenant, chave, transporte=transporte, ator=tenant.api_key_prefix
    )


async def enviar_epec_da_linha(
    db: AsyncSession, tenant: Tenant, chave: str, *, transporte: TransporteSOAP, ator: str
) -> contingencia.ContingenciaOut:
    """O registro do EPEC, comum a esta rota, à do `/v2` e ao worker."""
    exigir_escopo_de_transmissao(tenant)
    lida = await _linha(db, tenant, chave)
    terminada, ambiente = lida.status in STATUS_FINAIS, lida.ambiente
    await desfecho.resolver_anterior(db, linha=lida, transporte=transporte, ator=ator)
    await travar(db, tenant.id, f"contingencia:{chave}")
    await contingencia.travar_contador(db, tenant_id=tenant.id, chave=chave, ambiente=ambiente)
    linha = await _linha(db, tenant, chave, para_atualizar=True)
    if contingencia.encerrada_sem_epec(linha) or (not terminada and linha.status in STATUS_FINAIS):
        # O desfecho que a consulta deste pedido achou é a resposta dele: nada a enviar.
        await db.commit()
        return contingencia.para_saida(linha)
    # O EPEC regrava o estado da linha: com a transmissão da NF-e em voo, apagaria a marca do envio.
    contingencia.exigir_sem_envio_vigente(linha)
    await contingencia_v2.exigir_nao_substituida(db, linha)
    exigir_producao_habilitada(
        tenant, modelo=modelo_do_codigo(linha.modelo), ambiente=ambiente_fiscal(linha.ambiente)
    )
    if not regras.modalidade(linha.modelo, linha.tp_emis).evento_previo:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "EPEC só existe para NF-e emitida com tpEmis 4 (MOC 7.0 §3.3); o do CT-e deixou de ser aceito "
                "(NT CT-e 2026.004 v1.02 §6)"
            ),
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
    simulada = await contingencia_v2.e_simulada(db, linha)
    if simulada:
        transporte = autorizador_simulado(linha.modelo)
    await contingencia_nfe.registrar_epec_da_nfe(
        db,
        tenant_id=tenant.id,
        ator=ator,
        linha=linha,
        documento=documento,
        certificado=certificado,
        transporte=transporte,
        url=URL_SIMULADOR if simulada else None,
    )
    await db.commit()
    return contingencia.para_saida(linha)


def _embrulhar(xml_assinado: bytes, raiz: str, ns: str, versao: str) -> bytes:
    """Põe o documento assinado dentro do `proc` (sem protocolo) para o gerador ler os mesmos caminhos.

    Só para desenhar o impresso: sem `protNFe`/`protMDFe` o resultado não é um `proc` válido e nunca é gravado. O
    CT-e Simplificado (modelo 57, raiz `CTeSimp`) vai no `cteSimpProc` (NT CT-e 2024.002 v1.05 §2.1.4).
    """
    documento = etree.fromstring(xml_assinado)
    if documento.tag == TAG_CTE_SIMP:
        raiz = "cteSimpProc"
    proc = etree.Element(f"{{{ns}}}{raiz}", nsmap={None: ns}, versao=versao)
    proc.append(documento)
    return etree.tostring(proc, xml_declaration=True, encoding="UTF-8")


def xml_do_impresso(modelo: str, xml_assinado: bytes) -> bytes:
    """O documento ainda sem processado no invólucro que o gerador do modelo lê (`_embrulhar`)."""
    _tipo, _formato, raiz, ns, versao = _REPRESENTACAO[modelo]
    return _embrulhar(xml_assinado, raiz, ns, versao)


def info_do_impresso(
    linha: DocumentoContingencia | None, *, via_estabelecimento: bool
) -> InfoContingencia:
    """O que o impresso do documento ainda sem autorização exige e o XML não traz: a via e o protocolo do EPEC.

    EPEC sem registro não tem impresso (MOC 7.0 §3.3.1)."""
    if linha is None or not regras.modalidade(linha.modelo, linha.tp_emis).evento_previo:
        return InfoContingencia(via_estabelecimento=via_estabelecimento)
    epec = contingencia.epec_registro(linha)
    if epec is None:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=(
                "EPEC ainda não registrado: o DANFE em contingência EPEC só é impresso depois do protocolo do "
                "evento (MOC 7.0 §3.3.1)"
            ),
            proxima_acao=f"envie o EPEC em POST /v1/contingencia/{linha.chave}/epec",
        )
    momento = epec[1].astimezone(FUSO_BRASILIA)
    return InfoContingencia(
        via_estabelecimento=via_estabelecimento,
        epec_protocolo=epec[0],
        epec_data=data_hora_completa(momento.isoformat(timespec="seconds")),
    )


@router.get(
    "/{chave}/representacao",
    summary="DANFE, DANFE NFC-e, DACTE, DACTE OS, DAMDFE, DANFE-COM, DANF3E, DANFAG, DANFGas ou DABPE do documento em contingência",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        409: {
            "description": "Contingência sem direito a impresso (EPEC não registrado, SVC sem autorização)"
        },
    },
)
async def representacao(
    chave: ChaveDaContingencia,
    via: Literal["consumidor", "estabelecimento"] = Query(
        default="consumidor",
        description=(
            "NFC-e e BP-e off-line: `estabelecimento` imprime a 2ª via (MOC 7.0 Anexo IV §4; MOC BP-e 1.00b "
            "Anexo II §2.2.10)"
        ),
    ),
    largura: LarguraDaBobina | None = Query(default=None, description=DESCRICAO_DA_LARGURA),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    linha = await _linha(db, tenant, chave)
    documento = await _documento(db, linha)
    tipo, formato, *_ = _REPRESENTACAO[linha.modelo]
    if largura and linha.modelo != "65":
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="`largura` é só do cupom da NFC-e")
    if via == "estabelecimento" and linha.modelo not in ("65", "63"):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "a 2ª via 'do estabelecimento' é só da NFC-e e do BP-e off-line (MOC 7.0 Anexo IV §4; MOC BP-e "
                "1.00b Anexo II §2.2.10)"
            ),
        )
    if linha.modelo == "63" and da_raiz(documento.xml_assinado) is TM:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=(
                "o BP-e TM não tem documento auxiliar: o leiaute da NT BP-e 2020.002 v1.01 não tem o QR Code "
                "que a Divisão X do Anexo II do MOC exige"
            ),
        )
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    info = InfoContingencia(via_estabelecimento=via == "estabelecimento")
    if documento.xml_autorizado and linha.modelo == "63":
        # No BP-e TA o autorizado é só o `protBPe` (sem processado): o DABPE lê o assinado com o protocolo ao lado.
        xml = bpe_servico.xml_da_representacao(documento)
    elif documento.xml_autorizado:
        xml = documento.xml_autorizado.encode("utf-8")
    elif not regra.transmissao_posterior:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=f"documento da {regra.nome} sem autorização: não há impresso sem o protocolo da SVC",
        )
    elif linha.modelo == "63" and da_raiz(documento.xml_assinado) is TA:
        # O BP-e TA não tem XSD de processado: o DABPE sai do assinado, que é o que o leiaute dá.
        xml = _xml_assinado(documento)
    else:
        info = info_do_impresso(linha, via_estabelecimento=info.via_estabelecimento)
        xml = xml_do_impresso(linha.modelo, _xml_assinado(documento))
    simulacao = await contingencia_v2.e_simulada(db, linha)
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            tipo,
            xml,
            formato=formato,
            simulacao=simulacao,
            contingencia=info,
            situacao=await situacao_do_documento(db, documento),
            largura_mm=int(largura or 80),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    sufixo = "-via-estabelecimento" if info.via_estabelecimento else ""
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{tipo}-{chave}{sufixo}.pdf"',
            "Cache-Control": "no-store",
        },
    )


__all__ = [
    "enviar_epec_da_linha",
    "info_do_impresso",
    "router",
    "transmitir_linha",
    "xml_do_impresso",
]
