"""Contingência no `/v2`: `POST /v2/{modelo}/documentos/{referencia}/regularizar` e o estado que a acompanha.

O documento nasce em contingência pela emissão do modelo (`tpEmis` diferente de 1). Daqui em diante tudo é comum, e a regra é
a do `/v1` (`app.api.v1.contingencia`, `app.contingencia.desfecho`):

- **acompanhar** — quem muda a linha da contingência (a rota do `/v1`, esta, o worker ou uma consulta) chama esta função
  na mesma transação; ela leva o estado ao registro do `/v2` e avisa (ONB-060): `documento.estado_alterado` sempre, e
  `contingencia.entrou` ou `contingencia.saiu` quando o documento entra em `em_contingencia` ou sai dele;
- **regularizar** — um passo agora, sem esperar o worker: registra o EPEC que falta ou transmite o XML gravado, com a
  mesma chave. Repetir é seguro: a chave é consultada antes do reenvio do que ficou sem desfecho;
- **reconsultar** — pergunta ao autorizador pela chave do documento já enviado e grava o veredito. O 217 não encerra nada: o
  documento continua em contingência, à espera da transmissão.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import contingencia as rotas_v1
from app.api.v1 import nfe_emissao
from app.api.v2 import dce, documentos, nfag, nfcom, nfgas, transportes
from app.api.v2.documentos import DocumentoV2Out, avisar_mudanca, registro_obrigatorio
from app.contingencia import consulta, desfecho
from app.contingencia import servico as contingencia
from app.contrato_v2 import avisos, reconsulta, venda
from app.contrato_v2 import contingencia as contrato
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.simulador_contingencia import autorizador_simulado
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dfe_servicos import v2 as nucleo
from app.nfe import epec
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import Alerta

router = APIRouter(tags=["contrato-v2"])

#: Modelos cuja leitura deriva o estado do documento fiscal.
TRANSPORTE = frozenset(str(doc.modelo) for doc in transportes.DOCUMENTOS)
#: Modelos em que a substituta pode sair com a chave da anterior e em que existe o 120.
DA_NFE = (ModeloV2.NFE.value, ModeloV2.NFCE.value)
_NUCLEO = {motor.modelo: motor for motor in (nfcom.MOTOR, nfag.MOTOR, nfgas.MOTOR)}


def _estado_provado(registro: DocumentoV2, documento: FiscalDocument) -> str:
    """O estado que o processado gravado prova, pela regra do modelo (ONB-031)."""
    modelo = ModeloV2(registro.modelo)
    if modelo in _NUCLEO:
        return nucleo.estado(_NUCLEO[modelo].perfil, documento, registro)
    if modelo is ModeloV2.DCE:
        return dce.estado(documento, registro)
    return documentos.estado_provado(documento, registro)


async def acompanhar(
    db: AsyncSession,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
    *,
    alertas: Sequence[Alerta] = (),
) -> None:
    """Estado do registro do `/v2` deste documento, com os avisos da mudança (sem commit). Documento do `/v1`: nada.
    `alertas`: os que vieram com a rejeição da NF-e ou da NFC-e."""
    # No banco antes de reler o registro: a releitura repõe o objeto com o que está gravado.
    await db.flush()
    registro = await db.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == linha.tenant_id,
            DocumentoV2.fiscal_document_id == documento.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if registro is None:
        return
    tenant = await db.get(Tenant, linha.tenant_id)
    assert tenant is not None  # chave estrangeira com CASCADE
    if registro.modelo in TRANSPORTE:
        await transportes._gravar_estado(db, tenant, registro, documento)
        return
    if documento.xml_autorizado:
        estado: str | None = _estado_provado(registro, documento)
    else:
        estado = contrato.estado_da_linha(linha)
    if estado is None or estado == registro.estado:
        return
    anterior, registro.estado = registro.estado, estado
    rejeicao = contrato.rejeicao_da_linha(linha)
    registro.rejeicao = rejeicao and avisos.com_alertas(rejeicao, alertas)
    await avisar_mudanca(db, tenant, registro, anterior=anterior)


async def _reler(
    db: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> tuple[DocumentoContingencia, FiscalDocument]:
    """A linha e o documento relidos com a trava da chave, na ordem da transmissão posterior."""
    await travar(db, tenant_id, f"contingencia:{chave}")
    linha = await contingencia.obter(db, tenant_id=tenant_id, chave=chave, para_atualizar=True)
    assert linha is not None  # só o CASCADE do tenant a apaga
    documento = await reler_com_trava(db, tenant_id, FiscalDocument.id == linha.fiscal_document_id)
    assert documento is not None
    return linha, documento


async def sincronizar(db: AsyncSession, tenant: Tenant, registro: DocumentoV2) -> None:
    """Documento em contingência autorizado por outro caminho (a consulta do `/v1`, por exemplo): o registro acompanha.
    O cancelado por uma consulta já teve a linha fechada com ele (`desfecho.fechar_linha_do_cancelado`)."""
    if registro.estado not in (contrato.EM_CONTINGENCIA, contrato.SITUACAO_INCERTA, "rejeitado"):
        return
    linha = await contrato.linha_de(db, registro)
    if linha is None or linha.status == STATUS_AUTORIZADA:
        return
    documento = await db.get(FiscalDocument, linha.fiscal_document_id)
    assert documento is not None  # a chave estrangeira da linha é composta com a do documento
    if desfecho.status_efetivo(linha, documento) != STATUS_AUTORIZADA:
        return
    linha, documento = await _reler(db, tenant.id, linha.chave)
    await desfecho.sincronizar(
        db, ator=tenant.api_key_prefix, tenant_id=tenant.id, linha=linha, documento=documento
    )


async def reconsultar(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    *,
    transporte: TransporteSOAP,
    ator: str | None = None,
) -> bool:
    """A reconsulta do documento emitido sem autorização prévia. `False`: não é o caso, e vale a reconsulta do modelo.

    Documento que nunca foi ao autorizador não tem o que perguntar, e a resposta é o estado gravado, a menos que tenha a
    chave de uma tentativa anterior que pode estar lá.
    """
    ator = ator or tenant.api_key_prefix
    linha = await contrato.linha_de(db, registro)
    if linha is None or contrato.estado_da_linha(linha) not in (
        contrato.EM_CONTINGENCIA,
        contrato.SITUACAO_INCERTA,
    ):
        return False
    if linha.status != contingencia.status_vigente(linha):
        linha, documento = await _reler(db, tenant.id, linha.chave)
        await desfecho.normalizar(db, linha, documento)
    enviada = linha.status == STATUS_SEM_CONFIRMACAO or await _chave_ja_enviada(
        db, tenant, registro, linha
    )
    if not enviada and not contrato.epec_sem_registro(linha):
        return True
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_fiscal(linha.ambiente))
    simulada = await contrato.e_simulada(db, linha)
    if simulada:
        transporte = autorizador_simulado(linha.modelo)
    alvo = await consulta.alvo_da_linha(db, linha, simulada=simulada)
    chave, referencia = linha.chave, registro.referencia
    # A consulta só lê: nada fica travado durante a rede.
    await db.commit()
    try:
        if enviada:
            origem = Origem(ator, f"v2.{registro.modelo}.reconsultar")
            cstat = await consulta.consultar(db, alvo, transporte, origem=origem)
        else:
            cstat = await _procurar_epec(db, alvo, transporte)
    except consulta.ChaveDeOutroXml:
        raise documentos.autorizacao_de_outro_xml(registro) from None
    except (
        consulta.ConsultaSemDesfecho,
        ErroTransporte,
        ErroSefazDefinitivo,
        ErroValidacaoNFe,
        reconsulta.RespostaDeOutraChave,
    ) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="a consulta não respondeu sobre esta chave; o documento continua em contingência",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    await db.refresh(registro)
    await sincronizar(db, tenant, registro)
    if cstat == consulta.CSTAT_NAO_CONSTA:
        await _soltar_reenvio_abandonado(db, registro, chave)
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.reconsultar",
        recurso_tipo="documento_v2",
        ator=ator,
        tenant_id=registro.tenant_id,
        recurso_id=chave,
        resultado=registro.estado,
        detalhe={"chave": chave, "cstat": cstat, "idempotency_key": referencia},
    )
    await db.commit()
    return True


async def _soltar_reenvio_abandonado(db: AsyncSession, registro: DocumentoV2, chave: str) -> None:
    """A rejeitada voltou ao autorizador e o processo caiu: com a reserva vencida e a chave desconhecida lá, o reenvio não
    chegou, e a recusa de antes volta a ser o desfecho. Com a reserva vigente ele ainda pode estar na rede: nada muda."""
    if registro.estado != "rejeitado":
        return
    linha, documento = await _reler(db, registro.tenant_id, chave)
    em_aberto = contrato.estado_da_linha(linha) in (
        contrato.EM_CONTINGENCIA,
        contrato.SITUACAO_INCERTA,
    )
    if not em_aberto or contingencia.envio_vigente(linha):
        return
    recusa = registro.rejeicao or {}
    if linha.status == STATUS_SEM_CONFIRMACAO:
        # A consulta deixou o 217 no documento; o desfecho dele é a recusa que a regularização gravou.
        documento.codigo_status, documento.mensagem_status = recusa["cStat"], recusa["xMotivo"]
    contingencia.soltar_abandonado(linha, recusa)


async def _chave_ja_enviada(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, linha: DocumentoContingencia
) -> bool:
    """A substituta ainda não saiu, mas a chave dela é a de uma tentativa anterior cuja nota pode estar no autorizador."""
    if registro.modelo not in DA_NFE:
        return False
    documento = await db.get(FiscalDocument, linha.fiscal_document_id)
    assert documento is not None  # a chave estrangeira da linha é composta com a do documento
    return await documentos._herdou_a_chave(db, tenant, registro, documento)


async def resolver_anterior(
    db: AsyncSession, linha: DocumentoContingencia, *, transporte: TransporteSOAP, ator: str
) -> bool:
    """A nota da venda que ainda não tem desfecho vem antes da substituta: consulta a tentativa anterior incerta (a
    autorizada com alerta que a versão anterior gravou `rejeitado` e deixou substituir) e grava o que ela for. `False`:
    não havia nenhuma, o documento é só do `/v1` ou já está autorizado.

    Sem desfecho, 504 `AUTORIZADOR_INACESSIVEL`, e quem chama não transmite nada: seriam duas notas se a anterior valer.
    A substituta que pode ter sido entregue ao comprador sai mesmo sem resposta na `FOLGA_DA_ANTERIOR` do fim do prazo
    dela, ou depois, e a leitura dela aponta a anterior (`outra_nota_da_venda`). A EPEC sem o evento registrado não tem
    impresso (MOC 7.0 §3.3.1): ninguém a recebeu, e ela espera, salvo com 573 ou 485: o evento já existe e, sem a nota,
    bloqueia o emitente (§3.3.8). Com outra nota da venda já autorizada, a EPEC a que falta o evento só sai se a consulta
    da chave dela trouxer o registro (`_exigir_o_epec`).
    Chamada sem trava nenhuma: a reconsulta toma as dela, na ordem única, e solta antes da rede."""
    registro = await db.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == linha.tenant_id,
            DocumentoV2.fiscal_document_id == linha.fiscal_document_id,
            DocumentoV2.modelo.in_(DA_NFE),
        )
    )
    if registro is None:
        return False
    documento = await documentos._documento(db, registro)
    if documento is not None and tem_autorizacao(documento):
        return False
    tenant = await db.get(Tenant, linha.tenant_id)
    assert tenant is not None  # chave estrangeira com CASCADE
    # Lido antes: o `rollback` abaixo expira a linha.
    no_fim = venda.fim_do_prazo(linha)
    incertas = [
        (anterior, ModeloV2(anterior.modelo), anterior.referencia, venda.chave_assinada(dela))
        async for anterior, dela in documentos.tentativas_anteriores(db, tenant, registro)
        if contrato.estado_vigente(anterior) in venda.A_RECONSULTAR
    ]
    for incerta, modelo, referencia, chave in incertas:
        erro: ErroDeCliente | None = None
        try:
            await documentos._reconsultar(
                modelo, referencia, tenant=tenant, db=db, transporte_real=transporte, ator=ator
            )
        except (ErroValidacaoNFe, ValueError):
            # Resposta fora do leiaute ou de outra chave: não diz nada sobre a nota.
            await db.rollback()
        except ErroDeCliente as exc:
            await db.rollback()
            erro = exc
        await db.refresh(tenant)
        await db.refresh(incerta)
        if contrato.estado_vigente(incerta) not in venda.A_RECONSULTAR:
            continue
        if not no_fim:
            if erro is not None and erro.codigo is not CodigoErro.AUTORIZADOR_INACESSIVEL:
                raise erro
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"a tentativa {referencia} (chave {chave}), anterior a esta na mesma venda, está sem desfecho e a "
                    "consulta não o trouxe; nada foi transmitido, porque seriam duas notas se ela estiver autorizada"
                ),
                pode_ter_sido_processada=True,
                referencia=referencia,
                proxima_acao=f"repita o pedido, ou POST /v2/{modelo}/documentos/{referencia}/reconsultar",
            )
    await db.refresh(linha)
    if linha.status != STATUS_AUTORIZADA and contrato.falta_o_epec(linha):
        autorizada = await venda.outra_autorizada(db, registro)
        if autorizada is not None:
            await _exigir_o_epec(db, linha, registro, autorizada, transporte=transporte)
    return bool(incertas)


async def _exigir_o_epec(
    db: AsyncSession,
    linha: DocumentoContingencia,
    registro: DocumentoV2,
    autorizada: str,
    *,
    transporte: TransporteSOAP,
) -> None:
    """Com a nota `autorizada` da mesma venda, a EPEC cujo evento ficou sem resposta só segue se a consulta da chave o
    listar: registrado sem a nota, ele bloqueia o emitente (MOC 7.0 §3.3.8). Senão, 504, e nada sai. O 217 não prova que o
    evento não existe: ele leva alguns minutos do Ambiente Nacional à SEFAZ (§3.3.17.2)."""
    simulada = await contrato.e_simulada(db, linha)
    alvo = await consulta.alvo_da_linha(db, linha, simulada=simulada)
    modelo, referencia = registro.modelo, registro.referencia
    # A consulta só lê: nada fica travado durante a rede.
    await db.commit()
    causa: Exception | None = None
    try:
        await _procurar_epec(
            db, alvo, autorizador_simulado(alvo.modelo) if simulada else transporte
        )
    except (ErroTransporte, ErroSefazDefinitivo, ErroValidacaoNFe, ValueError) as exc:
        # `ValueError`: resposta fora do leiaute ou de outra chave.
        causa = exc
    await db.refresh(linha)
    if contrato.falta_o_epec(linha):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"a outra nota da venda ({autorizada}) está autorizada, e a consulta desta não trouxe o registro do EPEC: "
                "sem ele, nem o evento nem a nota são enviados"
            ),
            pode_ter_sido_processada=True,
            referencia=referencia,
            proxima_acao=f"POST /v2/{modelo}/documentos/{referencia}/reconsultar, para procurar o EPEC de novo",
        ) from causa


async def _procurar_epec(
    db: AsyncSession, alvo: consulta.AlvoDaConsulta, transporte: TransporteSOAP
) -> str:
    """O EPEC que ficou sem resposta: a consulta da chave o lista com o protocolo (124, MOC 7.0 §3.3.16)."""
    situacao = await reconsulta.consultar(
        transporte, url=alvo.url, chave=alvo.chave, tp_amb=alvo.ambiente
    )
    prova = next(
        (
            item
            for item in situacao.eventos
            if item.tp_evento == epec.TIPO_EVENTO and item.com_prova
        ),
        None,
    )
    if prova is not None:
        linha, documento = await _reler(db, alvo.tenant_id, alvo.chave)
        if contrato.epec_sem_registro(linha) and not contingencia.envio_vigente(linha):
            contingencia.anotar_epec(
                linha,
                aceito=True,
                cstat=prova.cstat,
                motivo=prova.motivo,
                protocolo=prova.protocolo,
                registrado_em=contingencia.instante_do_registro(prova.dh_registro),
            )
            await acompanhar(db, linha, documento)
        await db.commit()
    return situacao.cstat


async def dar_um_passo(
    db: AsyncSession,
    tenant: Tenant,
    linha: DocumentoContingencia,
    *,
    transporte: TransporteSOAP,
    ator: str,
) -> None:
    """Um passo da regularização, comum à rota e ao worker: o EPEC que falta, ou a transmissão do XML gravado.

    EPEC que o autorizador diz já ter (573 ou 485) sem devolver o protocolo não sai de novo: a nota vai, e o autorizador
    a aceita porque o EPEC existe, ou recusa: 468 se ele não existe, 691 se é de outra chave (MOC 7.0 Anexo I, 2AB08-40 e
    2AB08-20).
    """
    if contrato.falta_o_epec(linha):
        await rotas_v1.enviar_epec_da_linha(
            db, tenant, linha.chave, transporte=transporte, ator=ator
        )
        return
    await rotas_v1.transmitir_linha(db, tenant, linha.chave, transporte=transporte, ator=ator)


#: Consulta de cada modelo: a resposta da regularização é a dela.
_CONSULTAS: dict[ModeloV2, Callable[..., Awaitable[DocumentoV2Out]]] = {
    ModeloV2.DCE: dce.consultar,
    ModeloV2.NFCOM: nfcom.consultar,
    ModeloV2.NFAG: nfag.consultar,
    ModeloV2.NFGAS: nfgas.consultar,
}


async def _consulta(
    modelo: ModeloV2, referencia: str, *, tenant: Tenant, db: AsyncSession
) -> DocumentoV2Out:
    if modelo in TRANSPORTE:
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        return await transportes._saida(db, registro, await documentos._documento(db, registro))
    if modelo in _CONSULTAS:
        return await _CONSULTAS[modelo](referencia, tenant=tenant, db=db)
    return await documentos.consultar_documento(modelo, referencia, tenant=tenant, db=db)


@router.post(
    "/{modelo}/documentos/{referencia}/regularizar",
    response_model=DocumentoV2Out,
    summary="Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho)",
    responses={
        404: {"description": "Referência inexistente para este tenant"},
        409: {
            "description": (
                "Documento que não foi emitido em contingência com transmissão posterior, já substituído por outra "
                "referência, ou com a transmissão em andamento"
            )
        },
        504: {
            "description": "Autorizador sem resposta: repetir é seguro, a chave é consultada antes"
        },
    },
)
async def regularizar(
    modelo: ModeloV2,
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    if modelo not in contrato.MODELOS_EM_CONTINGENCIA:
        raise ErroDeCliente(
            CodigoErro.CONTINGENCIA_NAO_SUPORTADA,
            detalhe=f"o modelo {modelo} não é emitido em contingência pelo contrato v2",
        )
    exigir_escopo_de_transmissao(tenant)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    linha = await contrato.linha_de(db, registro)
    if linha is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o documento não foi emitido em contingência; estado atual: {registro.estado}",
        )
    await dar_um_passo(db, tenant, linha, transporte=transporte, ator=tenant.api_key_prefix)
    return await _consulta(modelo, referencia, tenant=tenant, db=db)


__all__ = [
    "acompanhar",
    "dar_um_passo",
    "reconsultar",
    "resolver_anterior",
    "router",
    "sincronizar",
]
