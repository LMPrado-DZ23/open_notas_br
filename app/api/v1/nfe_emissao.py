"""`POST /v1/nfe/emitir` — NF-e de pedido até protocolo, com transmissão.

Diferente de `/v1/nfe/gerar`, esta rota **transmite**. Por isso ela é mais exigente que as demais:

- **escopo explícito**: chave legada sem `escopos` (isto é, `null`, sem restrição) **não** transmite. É o
  risco C2 fechado onde importa: uma chave antiga e ampla não pode emitir em produção por omissão.
- **`Idempotency-Key` obrigatória**: a mesma chave devolve o mesmo documento; a trava é por
  `(tenant, chave)` e é o que impede duas transmissões concorrentes do mesmo pedido.
- **URL só da tabela oficial** (`webservices_sefaz`), por UF e ambiente — sem host vindo do corpo (SSRF).
- **sem endpoint** para a UF/ambiente → `TRANSMISSAO_NAO_DISPONIVEL` (501), não 500.
- **timeout** → `AUTORIZADOR_INACESSIVEL` (504, `retryable`), com o documento em `SEM_CONF`: a resposta diz
  para repetir a **mesma** chave e consultar antes de reenviar.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.contingencia import nfe as contingencia_nfe
from app.contingencia import regras
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contingencia.svc import url_na_svc
from app.core import auditoria, idempotencia_corpo, servicos_soap
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import LEITURA_SO_LE, CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import (
    COTA_PADRAO,
    EmissaoCota,
    exigir_cota,
)
from app.core.erro_seguro import cnpj_recebido
from app.core.idempotencia import travar
from app.core.identificadores import cnpj_do_leiaute_numerico
from app.core.marca_simulada import SobreDocumento
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import MODELO_NFE as SLUG_NFE
from app.core.transmissao import (
    RESPOSTA_SEM_PRODUCAO,
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import epec
from app.nfe import servico as emissao
from app.nfe.identidade import exigir_certificado_do_cpf, exigir_emitente_pf, exigir_tpemis_do_cpf
from app.nfe.pedido import PedidoNfeIn, erro_de_leiaute
from app.nfe.reconciliacao import (
    autorizacao_vigente,
    cstat_da_prova,
    cstat_gravado,
    motivo_gravado,
    tem_autorizacao,
    veredito_gravado,
)
from app.nfe.retentativa import RetentativasEsgotadas, com_retentativa
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.nfe.validacao import ErroValidacaoNFe
from notasbr.cadastros import normalizar_cnpj

router = APIRouter(prefix="/nfe", tags=["nfe"])
#: Rota na impressão do corpo da `Idempotency-Key` (ver `app/core/idempotencia_corpo.py`).
ROTA_EMITIR = "POST /v1/nfe/emitir"
#: Como emitir (normal, EPEC, SVC, off-line) não muda a venda: a mesma chave refeita em contingência vale.
MODO_DE_EMISSAO = ("tipo_emissao", "contingencia")

MODELO_NFE = "55"
TPEMIS_NORMAL = "1"
TPEMIS_EPEC = "4"
TPEMIS_FSDA = "5"
#: SVC em operação: o único status que libera a recepção (MOC 7.0 Anexo III §2.1.3.4 g).
CSTAT_SVC_EM_OPERACAO = "107"
HTTP_200 = 200
HTTP_201 = 201


class NfeEmitidaOut(SobreDocumento):
    """Resultado da transmissão. `autorizada` só é `true` com protocolo do autorizador (A5)."""

    chave: str = Field(description="Chave de acesso (44 dígitos)")
    numero: int
    serie: int
    cstat: str = Field(description="cStat do leiaute")
    autorizada: bool
    protocolo: str | None = None
    recibo: str | None = None
    motivo: str | None = None
    xml_autorizado: str | None = Field(
        default=None, description="procNFe (NFe + protNFe); presente só quando autorizada"
    )
    ja_existia: bool = False
    contingencia: ContingenciaOut | None = Field(
        default=None,
        description="presente quando a emissão foi em contingência (tpEmis 4, 5, 6, 7 ou 9): prazo e situação",
    )
    proxima_acao: str | None = Field(
        default=None, description="o que fazer a seguir quando a contingência ainda depende de ação"
    )


def desfecho_da_emissao(resultado: emissao.ResultadoEmissao) -> str:
    """Rótulo do desfecho na auditoria."""
    if resultado.cancelada:
        return "cancelada"
    if resultado.sem_prova:
        return "sem_confirmacao"
    return "autorizada" if resultado.autorizada else "rejeitada"


def desfecho_na_metrica(resultado: emissao.ResultadoEmissao) -> str:
    if resultado.sem_prova:
        return "ambigua"
    return "autorizada" if resultado.autorizada else "rejeitada"


def status_da_fatura(
    resultado: emissao.ResultadoEmissao, *, sem_autorizacao: StatusFatura
) -> StatusFatura:
    if resultado.cancelada:
        return StatusFatura.CANCELADA
    if resultado.sem_prova:
        return StatusFatura.PROCESSANDO
    return StatusFatura.AUTORIZADA if resultado.autorizada else sem_autorizacao


def obter_cota() -> EmissaoCota:
    """Cota de emissão. Testes sobrescrevem com limite pequeno."""
    return COTA_PADRAO


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte HTTP real com o certificado A1 **do tenant** (mTLS), aberto só quando for usado.

    É a dependência das rotas de NF-e, NFC-e, CT-e, MDF-e e do contrato `/v2` que falam com o autorizador.
    Antes devolvia `TransporteHTTP()` sem certificado de cliente: nenhuma chamada real autenticaria. Agora
    devolve `TransporteDoTenant`, que abre o A1 pelo cofre (uso registrado como `transmissao`) na primeira
    chamada de rede e falha com erro estável — `CERTIFICADO_AUSENTE` ou `CERTIFICADO_VENCIDO` — antes de
    conectar. A dependência em si não toca o cofre: a ordem das recusas da rota (escopo, cota, idempotência,
    validação) é a mesma de antes, e a repetição idempotente não depende de certificado.

    O tenant é o que a rota já autenticou (`tenant_autenticado`). O nome e a forma de dependência são
    contrato: outras frentes importam `obter_transporte` e os testes o substituem por
    `app.dependency_overrides`.
    """
    return TransporteDoTenant(db, tenant.id)


def _ambiente_do_pedido(codigo: str) -> AmbienteFiscal:
    """`ambiente` do pedido (`tpAmb` "1"/"2") → ambiente fiscal. Outro valor é 422 antes de reservar número ou
    escolher endpoint — nunca homologação por omissão."""
    try:
        return ambiente_fiscal(codigo)
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


async def _url_do_autorizador(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    """Endpoint da tabela oficial. Sem linha, a transmissão não existe para essa UF/ambiente."""
    consulta = select(WebserviceSefaz.url).where(
        WebserviceSefaz.modelo == MODELO_NFE,
        WebserviceSefaz.uf == uf.upper(),
        WebserviceSefaz.ambiente == tp_amb(ambiente),
        WebserviceSefaz.servico == ServicoSefaz.NFE_AUTORIZACAO,
    )
    url = (await db.execute(consulta)).scalar_one_or_none()
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de autorização de NF-e para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def _fatura_da_chave(
    db: AsyncSession, tenant_id: uuid.UUID, chave_idempotencia: str
) -> Invoice | None:
    return await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant_id, Invoice.idempotency_key == chave_idempotencia
        )
    )


@router.post(
    "/emitir",
    response_model=NfeEmitidaOut,
    status_code=HTTP_201,
    summary="Emite a NF-e: reserva número, assina, valida e transmite",
    responses={
        200: {"description": "Requisição repetida com a mesma Idempotency-Key"},
        409: {
            "description": "`IDEMPOTENCIA_CONFLITO`: a Idempotency-Key já foi usada com outro corpo ou por outro tipo de documento; nada foi gravado nem enviado"
        },
        403: {"description": "Chave sem escopo explícito de emissão"},
        422: {"description": "Pedido inválido ou certificado ausente"},
        501: {"description": "Sem endpoint de autorização para a UF/ambiente"},
        504: {"description": "Autorizador inacessível — repetir a mesma chave"},
    },
)
async def emitir_nfe(
    pedido: PedidoNfeIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> NfeEmitidaOut:
    exigir_escopo_de_transmissao(tenant)
    exigir_tpemis_do_cpf(pedido.emitente.cpf, tipo_emissao=pedido.tipo_emissao, modelo=55)
    await travar(db, tenant.id, idempotency_key)

    # A chave é do pedido: outro corpo ou outro tipo de documento com ela é conflito, antes de devolver ou retomar.
    assinatura = idempotencia_corpo.impressao(ROTA_EMITIR, pedido, fora=MODO_DE_EMISSAO)
    fatura_existente = await _fatura_da_chave(db, tenant.id, idempotency_key)
    existente: FiscalDocument | None = None
    if fatura_existente is not None:
        idempotencia_corpo.conferir(fatura_existente, tipo=TipoDocumento.NFE, assinatura=assinatura)
        existente = await db.scalar(
            select(FiscalDocument).where(FiscalDocument.invoice_id == fatura_existente.id)
        )
        if existente is None and fatura_existente.status is not StatusFatura.ERRO:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe="a emissão desta Idempotency-Key ainda não tem documento associado",
            )
    if existente is not None:
        linha = await contingencia.obter(db, tenant_id=tenant.id, chave=existente.chave or "")
        saida = contingencia.para_saida(linha) if linha is not None else None
        if tem_autorizacao(existente):
            vigente = autorizacao_vigente(existente)
            return NfeEmitidaOut(
                chave=existente.chave or "",
                numero=int(existente.numero or 0),
                serie=int(existente.serie or 1),
                cstat=cstat_gravado(existente),
                autorizada=vigente,
                protocolo=existente.protocolo,
                motivo=None if vigente else motivo_gravado(existente),
                xml_autorizado=existente.xml_autorizado if vigente else None,
                ja_existia=True,
                contingencia=saida,
            )
        if linha is not None and linha.tp_emis == TPEMIS_FSDA and linha.ultimo_cstat is None:
            # FS-DA: sem autorização de propósito até a transmissão posterior.
            return _emitida_em_fsda(existente, linha, ja_existia=True)
        if linha is not None and linha.tp_emis == TPEMIS_EPEC:
            # EPEC: o documento existe de propósito sem autorização; a regularização é outra rota. Sem protocolo do
            # EPEC, a resposta diz que ele está pendente e como reenviar — nunca parece EPEC registrado.
            sem_epec = contingencia.epec_registro(linha) is None
            return NfeEmitidaOut(
                chave=existente.chave or "",
                numero=int(existente.numero or 0),
                serie=int(existente.serie or 1),
                cstat=linha.epec_cstat or "",
                autorizada=False,
                motivo=(
                    f"EPEC não registrado ({linha.epec_motivo or 'sem resposta do AN'})"
                    if sem_epec
                    else linha.epec_motivo
                ),
                ja_existia=True,
                contingencia=saida,
                proxima_acao=(
                    f"reenvie o EPEC em POST /v1/contingencia/{linha.chave}/epec"
                    if sem_epec
                    else f"transmita em POST /v1/contingencia/{linha.chave}/transmitir"
                ),
            )
        cstat = (
            cstat_da_prova(existente) or (linha.ultimo_cstat if linha is not None else None) or ""
        )
        if veredito_gravado(existente, cstat):
            # O autorizador (o normal ou a SVC) recusou: o desfecho é conhecido e está gravado; não é "sem
            # confirmação", e mandar consultar seria à toa.
            return NfeEmitidaOut(
                chave=existente.chave or "",
                numero=int(existente.numero or 0),
                serie=int(existente.serie or 1),
                cstat=cstat,
                autorizada=False,
                motivo=existente.mensagem_status or (linha.ultimo_motivo if linha else None),
                ja_existia=True,
                contingencia=saida,
            )
        # Tentativa anterior sem confirmação (timeout/DLQ). Reemitir aqui criaria uma
        # segunda fatura com a mesma Idempotency-Key e um segundo número para a mesma
        # venda: a operação é ambígua, não repetível.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "tentativa anterior desta chave terminou sem confirmação "
                f"(status {existente.codigo_status or 'SEM_CONF'}); reemitir pode duplicar"
            ),
            proxima_acao=f"consulte /v1/nfe/{existente.chave}/situacao antes de repetir",
            pode_ter_sido_processada=True,
        )

    # Cota depois da repetição: devolver o gravado (ou recusar o corpo diferente) não gasta cota nem leva 429.
    await exigir_cota(cota, str(tenant.id))
    # Produção é flag por tenant e modelo (E9). Depois da repetição (devolver o gravado não transmite nada) e
    # antes do número, do certificado e da rede.
    ambiente = _ambiente_do_pedido(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=SLUG_NFE, ambiente=ambiente)
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NF-e precisa ser assinada pelo emitente",
        )

    url = (
        await _url_do_autorizador(db, uf=pedido.emitente.uf, ambiente=ambiente)
        if pedido.tipo_emissao == TPEMIS_NORMAL
        else ""
    )
    # SVC: os endereços (e o `tpEmis` da SVC da UF no ambiente) saem da tabela antes de abrir o certificado, gastar
    # número ou chamar a rede; linha ausente, de outra SVC ou sem `autorizador` é 501/422 aqui.
    enderecos_svc = await enderecos_da_svc(db, pedido=pedido, ambiente=ambiente)
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")

    # Assinar com certificado de outro CNPJ produz XML que a SEFAZ recusa (e, em produção, queima
    # número). A NFS-e já compara titular e prestador (com procuração como caminho alternativo); a
    # NF-e não tem representação, então a divergência é erro de pedido, não de transporte.
    # Depois do certificado: abri-lo pode esperar a LCR pela rede, e a trava da série não fica segura nessa espera.
    await exigir_emitente_pf(
        db,
        tenant.id,
        cpf=pedido.emitente.cpf,
        uf=pedido.emitente.uf,
        ie=pedido.emitente.ie,
        serie=pedido.serie,
        tipo_emissao=pedido.tipo_emissao,
        modelo=55,
    )
    exigir_certificado_do_cpf(certificado, pedido.emitente.cpf)
    cnpj_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    cnpj_emitente = normalizar_cnpj(pedido.emitente.cnpj)
    if pedido.emitente.cpf is None and cnpj_certificado != cnpj_emitente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ do emitente: "
                f"certificado {cnpj_certificado or 'sem CNPJ'}, emitente {cnpj_recebido(cnpj_emitente)}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )

    if fatura_existente is not None:
        # Falha antes de qualquer tentativa externa (circuito aberto): a mesma intenção, com a mesma fatura.
        fatura = fatura_existente
        fatura.status = StatusFatura.PENDENTE
        fatura.erro = None
    else:
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key=idempotency_key,
            status=StatusFatura.PENDENTE,
            tipo_documento=TipoDocumento.NFE,
            valor_servico="0",
            descricao_servico="NF-e emitida por /v1/nfe/emitir",
            competencia=None,
            payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
        )
        db.add(fatura)
    await db.flush()

    if pedido.tipo_emissao == TPEMIS_EPEC:
        return await _emitir_com_epec(
            db,
            tenant=tenant,
            pedido=pedido,
            certificado=certificado,
            transporte=transporte,
            ambiente=ambiente,
            fatura=fatura,
        )
    if pedido.tipo_emissao == TPEMIS_FSDA:
        emitido = await _sem_autorizacao(
            db,
            tenant=tenant,
            pedido=pedido,
            certificado=certificado,
            ambiente=ambiente,
            fatura=fatura,
        )
        await db.commit()
        return _emitida_em_fsda(emitido.documento, emitido.linha)
    if enderecos_svc is not None:
        return await _emitir_na_svc(
            db,
            enderecos=enderecos_svc,
            tenant=tenant,
            pedido=pedido,
            certificado=certificado,
            transporte=transporte,
            ambiente=ambiente,
            fatura=fatura,
            idempotency_key=idempotency_key,
        )

    chave_circuito = chave_sefaz(
        pedido.emitente.uf, "autorizacao", ambiente=ambiente, modelo=MODELO_NFE
    )

    try:
        resultado = await executar(
            registro_padrao,
            chave_circuito,
            lambda: emissao.emitir(
                db,
                tenant_id=tenant.id,
                invoice_id=fatura.id,
                pedido=pedido,
                certificado=certificado,
                transporte=transporte,
                url=url,
                ambiente=ambiente,
                serie=pedido.serie,
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except ErroValidacaoNFe as exc:
        # XSD oficial recusou o XML montado antes do envio: nada saiu e a sessão é desfeita (número, fatura).
        raise erro_de_leiaute(exc) from exc
    except CircuitoAberto as exc:
        # Circuito aberto = a UF está fora. Não chamamos o autorizador (evita queimar timeout) e dizemos
        # quanto falta — mas o documento pode ter sido recebido antes: a mensagem manda consultar.
        metricas.registrar_emissao(autorizador=pedido.emitente.uf.upper(), resultado="indisponivel")
        await auditoria.registrar(
            db,
            acao="nfe.emitir",
            recurso_tipo="fiscal_document",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="indisponivel",
            detalhe={"uf": pedido.emitente.uf.upper(), "serie": pedido.serie},
        )
        fatura.status = StatusFatura.ERRO
        fatura.erro = "circuito do autorizador aberto; nenhuma tentativa externa realizada"
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"circuito aberto para {pedido.emitente.uf.upper()}: falhas transitórias recentes; "
                f"tente em {exc.retry_after_s:.0f}s"
            ),
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # O documento já foi commitado antes do envio: pode ter sido recebido (o SOAP Fault também não prova o
        # contrário). Conta como ambígua, nunca como indisponível — são alertas diferentes ("pode duplicar" x "não
        # saiu").
        metricas.registrar_emissao(autorizador=pedido.emitente.uf.upper(), resultado="ambigua")
        await auditoria.registrar(
            db,
            acao="nfe.emitir",
            recurso_tipo="fiscal_document",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="ambigua",
            detalhe={"uf": pedido.emitente.uf.upper(), "serie": pedido.serie},
        )
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
            pode_ter_sido_processada=True,
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfe.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado=desfecho_da_emissao(resultado),
        detalhe={
            "chave": resultado.chave,
            "cstat": resultado.cstat,
            "uf": pedido.emitente.uf.upper(),
            "serie": resultado.serie,
            "numero": resultado.numero,
            "protocolo": resultado.protocolo,
            "recibo": resultado.recibo,
            "idempotency_key": idempotency_key,
        },
    )

    # Desfecho do leiaute: autorizada (com protocolo) ou rejeitada. É o que o alerta consome.
    if not resultado.cancelada:
        metricas.registrar_emissao(
            autorizador=pedido.emitente.uf.upper(),
            resultado=desfecho_na_metrica(resultado),
        )

    # `emitir()` devolve o id do documento que ele mesmo criou nesta sessão: vínculo direto, sem `get`
    # com ramo de "não achei" que nunca acontece.
    await db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == resultado.documento_id)
        .values(invoice_id=fatura.id)
    )
    fatura.status = status_da_fatura(resultado, sem_autorizacao=StatusFatura.PROCESSANDO)
    await db.commit()

    return NfeEmitidaOut(
        chave=resultado.chave,
        numero=resultado.numero,
        serie=resultado.serie,
        cstat=resultado.cstat,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        recibo=resultado.recibo,
        motivo=resultado.motivo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8", errors="replace")
            if resultado.xml_autorizado and resultado.autorizada
            else None
        ),
    )


async def _sem_autorizacao(
    db: AsyncSession,
    *,
    tenant: Tenant,
    pedido: PedidoNfeIn,
    certificado: object,
    ambiente: AmbienteFiscal,
    fatura: Invoice,
) -> contingencia_nfe.EmitidoEmContingencia:
    """Gera e grava a nota com o prazo da regularização, sem transmitir (sem commit)."""
    try:
        emitido = await contingencia_nfe.emitir_sem_autorizacao(
            db,
            tenant_id=tenant.id,
            invoice_id=fatura.id,
            pedido=pedido,
            certificado=certificado,
            ambiente=ambiente,
            ator=tenant.api_key_prefix,
        )
    except ErroValidacaoNFe as exc:
        raise erro_de_leiaute(exc) from exc
    fatura.status = StatusFatura.PROCESSANDO
    return emitido


def _emitida_em_fsda(
    documento: FiscalDocument, linha: DocumentoContingencia, *, ja_existia: bool = False
) -> NfeEmitidaOut:
    """NF-e em FS-DA (tpEmis 5, MOC 7.0 Anexo III §2.1.2): o DANFE sai em formulário de segurança e a nota vai à SEFAZ
    de origem depois, com a mesma chave."""
    return NfeEmitidaOut(
        chave=linha.chave,
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 1),
        cstat="",
        autorizada=False,
        motivo="emitida em contingência FS-DA: imprima em formulário de segurança",
        ja_existia=ja_existia,
        contingencia=contingencia.para_saida(linha),
        proxima_acao=f"transmita em POST /v1/contingencia/{linha.chave}/transmitir",
    )


async def exigir_epec_possivel(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    pedido: PedidoNfeIn,
    destinatario: str | None,
    ambiente: AmbienteFiscal,
) -> None:
    """Recusa o EPEC antes de gastar número: CNPJ que o leiaute dele não aceita, ou sem serviço para enviar o evento."""
    # Leiaute do EPEC ainda numérico.
    for documento in (pedido.emitente.cnpj, destinatario):
        cnpj_do_leiaute_numerico(documento, leiaute=epec.LEIAUTE)
    # O serviço do AN na NF-e, o da SEFAZ-SP na NFC-e.
    await contingencia_nfe.exigir_epec_disponivel(
        db,
        modelo=pedido.modelo,
        ambiente=tp_amb(ambiente),
        tenant_id=tenant_id,
        cnpj=pedido.emitente.identificador,
    )


async def _emitir_com_epec(
    db: AsyncSession,
    *,
    tenant: Tenant,
    pedido: PedidoNfeIn,
    certificado: object,
    transporte: TransporteSOAP,
    ambiente: AmbienteFiscal,
    fatura: Invoice,
) -> NfeEmitidaOut:
    """NF-e em contingência EPEC (tpEmis 4): gera sem autorização e registra o EPEC no Ambiente Nacional.

    MOC 7.0 §3.3.1: gerar a NF-e com tpEmis 4 (número novo, `dhCont`/`xJust`), gerar o EPEC com os dados dela,
    assinar e enviar ao AN; o DANFE sai em papel comum com o protocolo do EPEC; depois a NF-e vai à SEFAZ de origem
    com a **mesma chave** (`POST /v1/contingencia/{chave}/transmitir`), em até 168 h (§3.3.8).
    """
    await exigir_epec_possivel(
        db,
        tenant_id=tenant.id,
        pedido=pedido,
        destinatario=pedido.destinatario.documento,
        ambiente=ambiente,
    )
    emitido = await _sem_autorizacao(
        db,
        tenant=tenant,
        pedido=pedido,
        certificado=certificado,
        ambiente=ambiente,
        fatura=fatura,
    )
    # Documento e prazo gravados antes de falar com o AN: queda no EPEC não apaga a nota já numerada.
    await db.commit()
    await contingencia_nfe.registrar_epec_da_nfe(
        db,
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        linha=emitido.linha,
        documento=emitido.documento,
        certificado=certificado,
        transporte=transporte,
    )
    await db.commit()
    linha = emitido.linha
    return NfeEmitidaOut(
        chave=linha.chave,
        numero=emitido.numero,
        serie=pedido.serie,
        cstat=linha.epec_cstat or "",
        autorizada=False,
        motivo=linha.epec_motivo,
        contingencia=contingencia.para_saida(linha),
    )


@dataclass(frozen=True, slots=True)
class EnderecosSvc:
    svc: str
    url_autorizacao: str
    url_status: str


async def enderecos_da_svc(
    db: AsyncSession, *, pedido: PedidoNfeIn, ambiente: AmbienteFiscal
) -> EnderecosSvc | None:
    """SVC e endereços de autorização e status para `tpEmis` 6/7; `None` nos outros modos."""
    if pedido.tipo_emissao not in regras.TPEMIS_SVC_NFE:
        return None
    uf = pedido.emitente.uf.upper()
    tp = tp_amb(ambiente)
    try:
        svc = regras.conferir_svc(MODELO_NFE, uf, pedido.tipo_emissao, tp)
    except regras.ContingenciaInvalida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return EnderecosSvc(
        svc=svc,
        url_autorizacao=await url_na_svc(
            db,
            svc=svc,
            uf=uf,
            ambiente=tp,
            servico=ServicoSefaz.NFE_AUTORIZACAO_SVC,
            rotulo=f"autorização na {svc}",
        ),
        url_status=await url_na_svc(
            db,
            svc=svc,
            uf=uf,
            ambiente=tp,
            servico=ServicoSefaz.NFE_STATUS_SVC,
            rotulo=f"status da {svc}",
        ),
    )


async def exigir_svc_em_operacao(
    transporte: TransporteSOAP, *, url: str, uf: str, ambiente: AmbienteFiscal, svc: str
) -> None:
    """Consulta o status da SVC e só segue com `107` (MOC 7.0 Anexo III §2.1.3.4 g: "somente poderá utilizar os
    serviços de recepção e autorização de NF-e da SVC quando obtiver o Status 107")."""
    from app.nfe.lote import montar_consStatServ

    consulta = montar_consStatServ(uf=uf, ambiente=tp_amb(ambiente))
    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(svc, "status", ambiente=ambiente, modelo=MODELO_NFE),
            lambda: ClienteSefaz(transporte).chamar(
                url=url, xml_fiscal=consulta, servico=servicos_soap.NFE_STATUS
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para a {svc}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"a {svc} recusou a consulta de status ({exc}); nada foi emitido",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"a {svc} não respondeu ao status; nada foi emitido",
            pode_ter_sido_processada=False,
        ) from exc
    if resposta.cstat != CSTAT_SVC_EM_OPERACAO:
        motivo = resposta.texto("xMotivo") or ""
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=(
                f"a {svc} não está em operação para {uf} (cStat {resposta.cstat or 'ausente'}: {motivo}); "
                "nada foi emitido — a SVC só recebe NF-e com status 107 (MOC 7.0 Anexo III §2.1.3.4 g)"
            ),
            motivo=motivo or None,
        )


async def _emitir_na_svc(
    db: AsyncSession,
    *,
    enderecos: EnderecosSvc,
    tenant: Tenant,
    pedido: PedidoNfeIn,
    certificado: object,
    transporte: TransporteSOAP,
    ambiente: AmbienteFiscal,
    fatura: Invoice,
    idempotency_key: str,
) -> NfeEmitidaOut:
    """NF-e na SVC-AN (tpEmis 6) ou SVC-RS (tpEmis 7): autorização imediata no ambiente de contingência.

    MOC 7.0 Anexo III §2.1.3.5: confirmar pela consulta de status que a SVC foi ativada para a UF, gerar a NF-e
    com o `tpEmis` da SVC da UF e `dhCont`/`xJust`, transmitir à SVC e imprimir em papel comum. O `tpEmis` está na
    chave, então a NF-e da SVC nunca colide com uma da SEFAZ de origem (§2.1.3.5 b); o número é novo
    (§2.1.3.5, nota). Não há transmissão posterior (§2.3.1).
    """
    uf = pedido.emitente.uf.upper()
    svc, url = enderecos.svc, enderecos.url_autorizacao
    await exigir_svc_em_operacao(
        transporte, url=enderecos.url_status, uf=uf, ambiente=ambiente, svc=svc
    )
    contingencia_pedido = pedido.contingencia
    # Inalcançável: `PedidoNfeIn._contingencia_coerente` recusa tpEmis diferente de 1 sem `contingencia` (422).
    assert contingencia_pedido is not None
    linhas: list[DocumentoContingencia] = []

    def ao_persistir(documento: FiscalDocument) -> None:
        # Mesma transação do documento, gravada antes do envio: queda no meio não deixa NF-e da SVC sem registro.
        linhas.append(
            contingencia.registrar(
                db,
                documento=documento,
                modelo=MODELO_NFE,
                tp_emis=pedido.tipo_emissao,
                uf=uf,
                ambiente=tp_amb(ambiente),
                emitido_em=documento.emitido_em or datetime.now(UTC),
                autorizador=svc,
                dh_cont=contingencia_pedido.dh_cont,
                justificativa=contingencia_pedido.justificativa.strip(),
            )
        )

    try:
        resultado = await executar(
            registro_padrao,
            chave_sefaz(svc, "autorizacao", ambiente=ambiente, modelo=MODELO_NFE),
            lambda: emissao.emitir(
                db,
                tenant_id=tenant.id,
                invoice_id=fatura.id,
                pedido=pedido,
                certificado=certificado,
                transporte=transporte,
                url=url,
                ambiente=ambiente,
                serie=pedido.serie,
                ao_persistir=ao_persistir,
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except ErroValidacaoNFe as exc:
        raise erro_de_leiaute(exc) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para a {svc}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    # `ao_persistir` roda uma vez, antes de qualquer envio (`emitir`: reserva, gera, persiste e só então transmite;
    # `executar` não repete a ação). Transporte e SOAP Fault só existem depois dele: `linhas` tem a linha.
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        contingencia.anotar_sem_confirmacao(linhas[0], motivo=str(exc) or "sem resposta")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"a {svc} não respondeu; consulte a chave antes de repetir",
            pode_ter_sido_processada=True,
        ) from exc

    linha = linhas[0]
    if resultado.sem_prova:
        contingencia.anotar_duplicidade(linha, cstat=resultado.cstat, motivo=resultado.motivo)
    else:
        contingencia.anotar_tentativa(
            linha,
            cstat=resultado.cstat,
            motivo=resultado.motivo,
            # A contingência acaba na autorização; o cancelamento posterior não a transforma em rejeição.
            autorizada=resultado.autorizada or resultado.cancelada,
        )
    await db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == resultado.documento_id)
        .values(invoice_id=fatura.id)
    )
    fatura.status = status_da_fatura(resultado, sem_autorizacao=StatusFatura.REJEITADA)
    await auditoria.registrar(
        db,
        acao="nfe.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado=desfecho_da_emissao(resultado),
        detalhe={
            "chave": resultado.chave,
            "cstat": resultado.cstat,
            "uf": uf,
            "autorizador": svc,
            "tp_emis": pedido.tipo_emissao,
            "idempotency_key": idempotency_key,
        },
    )
    await db.commit()
    return NfeEmitidaOut(
        chave=resultado.chave,
        numero=resultado.numero,
        serie=resultado.serie,
        cstat=resultado.cstat,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        motivo=resultado.motivo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8")
            if resultado.xml_autorizado and resultado.autorizada
            else None
        ),
        contingencia=contingencia.para_saida(linha),
    )


__all__ = ["NfeEmitidaOut", "obter_transporte", "router"]


class NfeStatusOut(BaseModel):
    """Status do serviço de autorização. `cStat 107` NÃO é autorização (A5)."""

    uf: str
    ambiente: str = Field(description="homologacao ou producao")
    cstat: str
    motivo: str | None = None
    circuito: str = Field(description="estado do circuito: fechado, aberto ou meio_aberto")
    observacao: str = Field(
        default="status do serviço não é autorização: nenhum documento foi emitido por esta consulta"
    )


@router.get(
    "/status",
    response_model=NfeStatusOut,
    summary="Consulta o status do serviço de autorização de NF-e (não emite)",
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def status_nfe(
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    ambiente: Literal["1", "2"] = "2",
) -> NfeStatusOut:
    from app.nfe.lote import montar_consStatServ

    exigir_producao_habilitada(tenant, modelo=SLUG_NFE, ambiente=ambiente_fiscal(ambiente))
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_STATUS,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de status de NF-e para {uf.upper()} no ambiente {ambiente}",
        )

    chave_circuito = chave_sefaz(uf, "status", ambiente=ambiente, modelo=MODELO_NFE)
    consulta = montar_consStatServ(uf=uf.upper(), ambiente=ambiente)
    # Consulta é idempotente: repetir aqui é seguro (diferente de autorização, que nunca se repete).
    try:
        resposta = await executar(
            registro_padrao,
            chave_circuito,
            lambda: com_retentativa(
                lambda: ClienteSefaz(transporte).chamar(
                    url=url,
                    xml_fiscal=consulta,
                    servico=servicos_soap.NFE_STATUS,
                )
            ),
            erros_transitorios=(ErroTransporte, RetentativasEsgotadas),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf.upper()}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroTransporte, RetentativasEsgotadas) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault no status: ele só lê, nada muda; repetir é seguro.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou o pedido de status (SOAP Fault)",
            motivo=str(exc),
            retryable=True,
            proxima_acao=LEITURA_SO_LE,
        ) from exc

    return NfeStatusOut(
        uf=uf.upper(),
        ambiente=ambiente_fiscal(ambiente).value,
        cstat=resposta.cstat or "",
        motivo=next(
            (
                elemento.text
                for elemento in resposta.elemento.iter()
                if elemento.tag.endswith("xMotivo")
            ),
            None,
        ),
        circuito=str(registro_padrao.obter(chave_circuito).estado),
    )
