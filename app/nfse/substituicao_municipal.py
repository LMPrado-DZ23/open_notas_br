"""Substituição de NFS-e municipal ABRASF 2.04: `SubstituirNfse` (manual 6.1.5 e 7.2.5).

Um pedido só cancela a NFS-e substituída e gera a substituta, com o vínculo entre as duas. É o padrão do
cancelamento (`emissao_municipal.cancelar`) somado ao da emissão:

1. **Recusa antes do número**: só NFS-e municipal autorizada e ainda não cancelada; registro do município,
   certificado do próprio prestador (o 2.04 não tem procurador) e RPS da substituta validado no XSD antes
   de reservar numeração.
2. **Pedido e RPS assinados** (manual 7.3.5: o contribuinte assina o RPS e o pedido de cancelamento) e o
   `SubstituirNfseEnvio` validado no XSD antes de sair; falha local desfaz a requisição inteira.
3. **A substituta é uma fatura nova**, idempotente por chave, com laudo e métrica como toda emissão. A
   substituída só vira `CANCELADA` quando o município confirma a troca.
4. **Desfecho ambíguo consultado antes de qualquer reenvio**: sem retorno legível, `ConsultarNfsePorRps` do
   RPS da substituta; achando a nota, a troca aconteceu. Sem nota, a substituta fica `PROCESSANDO` com o
   evento `timeout_ambiguo` — que guarda qual nota ela substitui, para a reconciliação da fatura fechar a
   troca depois.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assessment.service import competencia_de
from app.certificates import service as certificados
from app.core.config import Settings
from app.core.transmissao import MODELO_NFSE_MUNICIPAL, exigir_producao_habilitada
from app.core.vault import obter_cofre
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse import emissao_municipal
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import CodigoCancelamento, CpfCnpj, PedidoCancelamento
from app.nfse.abrasf204.roteamento import emissor_do_registro
from app.nfse.constants import FUSO_BR
from app.nfse.drivers import ResultadoDriver
from app.nfse.emissao_municipal import (
    _ambiente,
    _ambiguo,
    _nota_do_rps,
    _persistir,
    _Referencia,
    _rejeicao,
    _rejeitado,
    _retorno,
    chamar_sem_excecao,
)
from app.nfse.rastro_emissao import registrar_laudo
from app.nfse.schemas import SubstituicaoIn
from app.nfse.servico import (
    ErroDeEmissao,
    RepresentacaoNaoAutorizada,
    _config_do_tenant,
    _registrar_evento,
    _registrar_falha,
    _reservar_numero_dps_no_banco,
)
from notasbr.cadastros import normalizar_cnpj

logger = logging.getLogger(__name__)


class SubstituicaoInvalida(ErroDeEmissao):
    """A fatura não está em estado de ser substituída (não é NFS-e municipal autorizada)."""


def payload_da_substituicao(original_id: uuid.UUID, dados: SubstituicaoIn) -> dict[str, Any]:
    """O que identifica o pedido para a idempotência: o corpo **e a fatura substituída**.

    A mesma `Idempotency-Key` com o mesmo corpo em outra fatura é outro pedido (409), nunca a substituta da
    primeira devolvida como sucesso.
    """
    return {**dados.model_dump(mode="json"), "substitui_invoice_id": str(original_id)}


async def _reler(sessao: AsyncSession, fatura: Invoice) -> Invoice:
    """A fatura como está gravada agora, travada até o fim da transação."""
    relida: Invoice = (
        await sessao.scalars(
            select(Invoice)
            .where(Invoice.tenant_id == fatura.tenant_id, Invoice.id == fatura.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return relida


async def _pendente(sessao: AsyncSession, tenant: Tenant, original: Invoice) -> bool:
    """Já existe substituta desta NFS-e esperando o município (desfecho ambíguo ainda sem nota)?"""
    achado = await sessao.scalar(
        select(InvoiceEvent.id)
        .join(Invoice, Invoice.id == InvoiceEvent.invoice_id)
        .where(
            InvoiceEvent.tenant_id == tenant.id,
            InvoiceEvent.tipo.in_(("timeout_ambiguo", "envio_iniciado")),
            InvoiceEvent.requisicao["substitui"]["invoice_id"].astext == str(original.id),
            Invoice.status == StatusFatura.PROCESSANDO,
        )
        .limit(1)
    )
    return achado is not None


async def substituir(
    sessao: AsyncSession,
    tenant: Tenant,
    original: Invoice,
    dados: SubstituicaoIn,
    *,
    chave: str,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
) -> Invoice:
    """`SubstituirNfse`: gera a fatura substituta e, confirmada a troca, cancela a `original`.

    Levanta `SubstituicaoInvalida`/`ErroDeEmissao` e `RepresentacaoNaoAutorizada` para o que impede o envio
    (o chamador desfaz a transação) e `ErroSefin` para a recusa ou o desfecho ambíguo do município (o
    chamador grava a transação: a substituta fica `REJEITADA` ou `PROCESSANDO`, com o evento).
    """
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.invoice_id == original.id,
            FiscalDocument.chave.is_not(None),
        )
    )
    if documento is None or not emissao_municipal.eh_municipal(documento):
        raise SubstituicaoInvalida("a fatura não tem NFS-e municipal ABRASF 2.04 para substituir")
    if original.status is not StatusFatura.AUTORIZADA:
        raise SubstituicaoInvalida(
            f"fatura {original.status.value}: só NFS-e autorizada e não cancelada pode ser substituída"
        )
    if await _pendente(sessao, tenant, original):
        raise SubstituicaoInvalida(
            "já há uma substituição desta NFS-e aguardando o município: reconcilie a substituta em "
            "POST /v1/emissoes/{id}/reconciliar antes de pedir outra"
        )
    antiga = _Referencia.de_dict(documento.resposta_bruta or {})
    numero_antigo = str((documento.resposta_bruta or {})["numero_nfse"])
    config = await _config_do_tenant(sessao, tenant.id, documento.ambiente, antiga.codigo_ibge)
    # Substituir cancela uma nota e gera outra: a mesma trava de produção da emissão e do cancelamento.
    exigir_producao_habilitada(tenant, modelo=MODELO_NFSE_MUNICIPAL, ambiente=documento.ambiente)
    emissor = await emissor_do_registro(
        sessao,
        codigo_ibge=antiga.codigo_ibge,
        ambiente=_ambiente(documento.ambiente.value),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=emissao_municipal.CREDENCIAL_SUPORTADA,
    )

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise ErroDeEmissao(
            "nenhum certificado A1 ativo: o pedido de substituição precisa ser assinado "
            "por quem responde pela nota"
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="substituicao", settings=settings
    )
    cnpj = antiga.prestador.cpf_cnpj.cnpj or ""
    if normalizar_cnpj(certificado.cnpj) != normalizar_cnpj(cnpj):
        raise RepresentacaoNaoAutorizada(
            "rota municipal ABRASF: o certificado não é do prestador da NFS-e e o padrão 2.04 não "
            "prevê procuração",
            situacao="MUNICIPAL_SEM_PROCURACAO",
        )

    nova = Invoice(
        tenant_id=tenant.id,
        idempotency_key=chave,
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=documento.ambiente,
        valor_servico=dados.valor,
        descricao_servico=dados.descricao,
        competencia=dados.competencia or competencia_de(),
        tomador_documento=dados.tomador_documento,
        tomador_nome=dados.tomador_nome,
        tomador_email=str(dados.tomador_email) if dados.tomador_email else None,
        referencia_externa=dados.referencia_externa,
        payload=payload_da_substituicao(original.id, dados),
    )
    rascunho = emissao_municipal.preparar(
        nova, config, emissor=emissor, prestador_cnpj=cnpj, agora=datetime.now(FUSO_BR)
    )
    sessao.add(nova)
    await sessao.flush()
    await registrar_laudo(sessao, tenant, nova, municipio_ibge=antiga.codigo_ibge)
    rps = emissao_municipal.numerar(rascunho, await _reservar_numero_dps_no_banco(sessao, config))
    referencia = _Referencia(antiga.codigo_ibge, rps.identificacao, rps.prestador)
    pedido = PedidoCancelamento(
        id_pedido=f"canc{numero_antigo}",
        numero_nfse=int(numero_antigo),
        cpf_cnpj=CpfCnpj(cnpj=cnpj),
        inscricao_municipal=antiga.prestador.inscricao_municipal,
        codigo_municipio=antiga.codigo_ibge,
        codigo_cancelamento=CodigoCancelamento(int(dados.codigo_cancelamento)),
    )
    substitui = {"invoice_id": str(original.id), "numero_nfse": numero_antigo}

    driver = emissor.montar_driver(transporte=transporte, certificado=certificado)
    try:
        preparado = driver.preparar_substituicao(pedido, rps)
    except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
        raise ErroDeEmissao(str(exc)) from exc
    nova.status = StatusFatura.PROCESSANDO
    await _registrar_evento(
        sessao,
        nova,
        "envio_iniciado",
        status="enviando",
        mensagem="substituição: intenção gravada antes do envio ao município",
        requisicao={
            **referencia.como_dict(),
            "ambiente": config.ambiente.value,
            "substitui": substitui,
        },
    )
    # Commit ANTES da rede (como a NF-e): interrompido o envio, a substituta (PROCESSANDO, com o RPS e a nota
    # que ela substitui) já existe e a reconciliação consulta antes de qualquer reenvio.
    await sessao.commit()
    resultado = await chamar_sem_excecao(driver.transmitir(preparado))

    # Toda a rede primeiro, sem trava nenhuma (`app/db/documento_travado.py`): no desfecho ambíguo, o RPS da
    # substituta e, achada a nota, a NFS-e antiga (achar a nova não prova o cancelamento da antiga).
    nota = _nota_do_rps(resultado)
    confirmada_pelo_municipio = nota is not None
    consulta: ResultadoDriver | None = None
    antiga_cancelada = False
    if nota is None and not _rejeitado(resultado):
        consulta = await chamar_sem_excecao(
            driver.consultar_nfse_por_rps(rps.identificacao, rps.prestador)
        )
        nota = _nota_do_rps(consulta)
        if nota is not None:
            antiga_cancelada = await emissao_municipal.substituida_cancelada(
                sessao, tenant, substitui, driver=driver
            )

    # Releitura com trava DEPOIS da rede (a substituta, depois a substituída: a ordem da reconciliação). Enquanto
    # a resposta não chegava, `POST /v1/emissoes/{id}/reconciliar` pode ter fechado a troca; a resposta atrasada
    # não a desfaz nem grava segundo documento.
    nova = await _reler(sessao, nova)
    if nova.status is not StatusFatura.PROCESSANDO:
        logger.warning(
            "substituicao_municipal_resposta_atrasada",
            extra={"invoice_id": str(nova.id), "status": nova.status.value},
        )
        return nova

    if consulta is None and nota is None:
        erro = _rejeicao(resultado, "o município recusou a substituição", config.ambiente.value)
        await _registrar_falha(sessao, nova, erro)
        raise erro
    if nota is None:
        erro = _ambiguo(
            resultado, "o município não confirmou a substituição e a consulta não achou a nota"
        )
        await _registrar_evento(
            sessao,
            nova,
            "timeout_ambiguo",
            status=erro.tipo.value,
            mensagem=str(erro),
            resposta=erro.as_dict(),
            requisicao={
                **referencia.como_dict(),
                "ambiente": config.ambiente.value,
                "substitui": substitui,
            },
        )
        raise erro
    if consulta is not None:
        logger.warning(
            "substituicao_municipal_recuperada",
            extra={"invoice_id": str(nova.id), "numero_nfse": nota.numero},
        )

    await _persistir(
        sessao,
        tenant,
        nova,
        referencia=referencia,
        nfse=nota,
        retorno=_retorno(consulta or resultado),
        xml_enviado=preparado.xml,
        ambiente=config.ambiente,
    )
    if confirmada_pelo_municipio:
        await emissao_municipal.cancelar_substituida(
            sessao,
            tenant,
            nova,
            substitui,
            confirmado_por="SubstituirNfse",
            xml=resultado.xml_retorno,
        )
    else:
        await emissao_municipal.registrar_confirmacao(
            sessao, tenant, nova, substitui, cancelada=antiga_cancelada
        )
    return nova

    nota = _nota_do_rps(resultado)
    confirmada_pelo_municipio = nota is not None
    if nota is not None:
        retorno = _retorno(resultado)
    elif _rejeitado(resultado):
        erro = _rejeicao(resultado, "o município recusou a substituição", config.ambiente.value)
        await _registrar_falha(sessao, nova, erro)
        raise erro
    else:
        # Desfecho ambíguo: a troca pode ter acontecido. Consultar o RPS da substituta antes de concluir.
        consulta = await chamar_sem_excecao(
            driver.consultar_nfse_por_rps(rps.identificacao, rps.prestador)
        )
        nota = _nota_do_rps(consulta)
        if nota is None:
            erro = _ambiguo(
                resultado, "o município não confirmou a substituição e a consulta não achou a nota"
            )
            await _registrar_evento(
                sessao,
                nova,
                "timeout_ambiguo",
                status=erro.tipo.value,
                mensagem=str(erro),
                resposta=erro.as_dict(),
                requisicao={
                    **referencia.como_dict(),
                    "ambiente": config.ambiente.value,
                    "substitui": substitui,
                },
            )
            raise erro
        logger.warning(
            "substituicao_municipal_recuperada",
            extra={"invoice_id": str(nova.id), "numero_nfse": nota.numero},
        )
        retorno = _retorno(consulta)

    await _persistir(
        sessao,
        tenant,
        nova,
        referencia=referencia,
        nfse=nota,
        retorno=retorno,
        xml_enviado=preparado.xml,
        ambiente=config.ambiente,
    )
    if confirmada_pelo_municipio:
        await emissao_municipal.cancelar_substituida(
            sessao,
            tenant,
            nova,
            substitui,
            confirmado_por="SubstituirNfse",
            xml=resultado.xml_retorno,
        )
    else:
        await emissao_municipal.confirmar_substituicao(
            sessao, tenant, nova, substitui, driver=driver
        )
    return nova
