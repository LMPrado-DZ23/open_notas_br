"""API v1 dos DF-e do núcleo comum: gerar, emitir (normal e off-line), consultar, status, XML, PDF e cancelar.

As rotas de cada documento (`app.api.v1.nfcom`, `app.api.v1.nfag`, `app.api.v1.nfgas`) declaram o corpo e a
resposta e delegam aqui. O corpo é o mesmo do `/v2/<documento>/documentos` (tags do leiaute + sufixo de unidade):
o cliente manda os tributos e os totais calculados, e o serviço confere e monta — nunca corrige. O número é do
emissor (por identidade, modelo, série e ambiente). Referência e estado com prova são do `/v2`; aqui a resposta traz
`cStat`, motivo e protocolo como o autorizador os devolveu.

**`Idempotency-Key` obrigatória na emissão**, pelo mecanismo de `POST /v1/nfe/emitir`: trava por (tenant, chave) e
fatura única (`uq_invoices_tenant_idempotency_key`). Mesma chave e mesmo corpo, o mesmo documento; outro corpo, 409.

**Contingência off-line** (`tipo_emissao` 2, §11 dos MOC): o documento é gerado, assinado e gravado com `tpEmis` 2,
`dhCont`/`xJust` e o `sign` no QR Code, **sem transmitir**; a linha de `documentos_contingencia` nasce no mesmo
commit, com o prazo do manual, e a transmissão posterior, com a mesma chave, é `POST /v1/contingencia/{chave}/
transmitir`.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Response
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.nfe_emissao import MODO_DE_EMISSAO
from app.cadastro.logos import logo_do_emitente
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.repeticao import exigir_inteiros
from app.core import auditoria, idempotencia_corpo
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import LEITURA_SO_LE, CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.identificadores import Cnpj
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import limite_da_ausencia, recusa_em_duvida
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import e_de_simulacao, situacao_do_documento
from app.db.documento_travado import fechar_fatura
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.dfe_servicos import Perfil, evento, regime_cadastro, servico, vinculacao
from app.dfe_servicos.autorizacao import CSTAT_AUTORIZADA
from app.dfe_servicos.consulta import Status, consultar_status
from app.nfe.reconciliacao import cstat_da_prova
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import avisos_do_xml, cabecalho_do_xml
from notasbr.chave import normalizar_chave

MEDIA_XML = "application/xml"
TP_EMIS_OFFLINE = "2"
XJUST_MIN = 15


class ContingenciaOfflineIn(Estrito):
    """`dhCont` e `xJust` do `ide` (§11.1 dos MOC; Anexo I, regras G04 a G06). Não vão ao documento auxiliar."""

    dh_cont: AwareDatetime = Field(description="data e hora da entrada em contingência, com fuso")
    justificativa: str = Field(
        min_length=XJUST_MIN, max_length=256, description="xJust: motivo da entrada em contingência"
    )


class EmissaoV1(Estrito):
    """Campos da emissão v1 comuns aos documentos: ambiente, forma de emissão e contingência."""

    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção: modelo habilitado no tenant e escopo `producao`",
    )
    tipo_emissao: Literal["1", "2"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 2 contingência off-line (§11 do MOC): gera, assina e grava sem transmitir, com "
            "`contingencia` (dhCont/xJust) e sign no QR Code; transmita por POST /v1/contingencia/{chave}/transmitir "
            "no prazo do manual"
        ),
    )
    contingencia: ContingenciaOfflineIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (Anexo I, G04/G05)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> EmissaoV1:
        # G04/G05 (rejeições 415 e 416): dhCont e xJust no off-line, e só nele. O xJust sem os espaços das
        # pontas tem de ter o mínimo do XSD (15).
        if (self.tipo_emissao == TP_EMIS_OFFLINE) != (self.contingencia is not None):
            raise ValueError(
                "contingencia (dhCont/xJust) é obrigatória com tipo_emissao 2 e só com ele"
            )
        if (
            self.contingencia is not None
            and len(self.contingencia.justificativa.strip()) < XJUST_MIN
        ):
            raise ValueError(
                "contingencia.justificativa precisa de 15 caracteres sem os espaços das pontas"
            )
        return self


@dataclass(frozen=True, slots=True)
class Motor:
    """O documento na v1: perfil, representação e as duas funções do pacote do documento."""

    perfil: Perfil
    #: `conferir(emitente, documento, dh_emissao=...)`: totais do motor; recusa o que diverge.
    conferir: Callable[..., Any]
    #: `gerar_documento(db, tenant=, emitente=, documento=, totais=, serie=, ambiente=, dh_emissao=,
    #: certificado=, contingencia=)`: reserva o número, gera, assina, valida e grava sem commit.
    gerar_documento: Callable[..., Awaitable[FiscalDocument]]
    #: O leiaute não traz o CRT: `conferir` recebe também o do cadastro fiscal, em `crt_cadastro` (NFAg e NFGás).
    crt_do_cadastro: bool = False


def campos_saida(perfil: Perfil, documento: FiscalDocument) -> dict[str, Any]:
    """Campos da resposta v1. `cstat` é o do autorizador (o da prova); o rótulo interno nunca sai.

    `situacao_incerta`: a consulta deu o documento por cancelado (101) sem o `procEvento*` que prova o
    cancelamento: nem autorizado nem cancelado até a reconsulta trazer o evento.
    """
    incerta = servico.encerrado_sem_prova(documento)
    sem_confirmacao = servico.sem_confirmacao(documento)
    return {
        "chave": documento.chave or "",
        "numero": int(documento.numero or 0),
        "serie": int(documento.serie or 0),
        "ambiente": str(documento.ambiente),
        "cstat": cstat_da_prova(documento) or None,
        "motivo": documento.mensagem_status,
        "protocolo": documento.protocolo,
        "autorizado": bool(documento.xml_autorizado) and not incerta,
        "cancelado": documento.cancelado_em is not None,
        "situacao_incerta": incerta,
        "sem_confirmacao": sem_confirmacao,
        "proxima_acao": (
            f"POST /v1/{perfil.slug}/{documento.chave}/consultar" if sem_confirmacao else None
        ),
        "avisos": avisos_do_xml(documento.xml_assinado),
    }


class EventoFiscoOut(BaseModel):
    """Evento de marcação do Fisco (§3.6.2 dos MOC) gravado com prova pela consulta."""

    tipo_evento: str
    descricao: str
    sequencia: int
    cstat: str | None
    protocolo: str | None


def eventos_fisco(perfil: Perfil, fiscal: servico.SituacaoFiscal) -> list[EventoFiscoOut]:
    return [
        EventoFiscoOut(
            tipo_evento=item.tipo_evento,
            descricao=perfil.descricao_fisco(item.tipo_evento),
            sequencia=item.sequencia,
            cstat=item.cstat,
            protocolo=item.protocolo_evento,
        )
        for item in fiscal.eventos
    ]


async def saida(perfil: Perfil, db: AsyncSession, documento: FiscalDocument) -> dict[str, Any]:
    """`campos_saida` e o efeito dos eventos do Fisco gravados: `substituida` (240140) e a lista deles."""
    fiscal = await servico.situacao_fiscal(perfil, db, documento)
    return {
        **campos_saida(perfil, documento),
        "substituida": fiscal.substituida,
        "eventos_fisco": eventos_fisco(perfil, fiscal),
    }


async def documento(perfil: Perfil, db: AsyncSession, tenant: Tenant, chave: str) -> FiscalDocument:
    achado = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.tipo_documento == perfil.tipo_documento,
            FiscalDocument.chave == normalizar_chave(chave),
        )
    )
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"{perfil.rotulo} {chave} não encontrada para este tenant",
        )
    return achado


def momento(pedido: Any) -> datetime:
    """A data do leiaute é a de Brasília: AAMM da chave, `dhEmi` e a regra do `vTotDFe` (NT 2027.001)."""
    return (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)


async def gerar(
    motor: Motor,
    db: AsyncSession,
    tenant: Tenant,
    pedido: Any,
    ambiente: AmbienteFiscal,
    quando: datetime,
    dados: ContingenciaOfflineIn | None = None,
    *,
    numero: int | None = None,
) -> FiscalDocument:
    cadastro = await regime_cadastro.argumento(
        motor.crt_do_cadastro, db, tenant, pedido.emitente.CNPJ, ambiente, quando.date()
    )
    totais = motor.conferir(pedido.emitente, pedido.documento, dh_emissao=quando, **cadastro)
    if dados is not None and dados.dh_cont > quando:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="a entrada em contingência (dhCont) não pode ser posterior à emissão (dhEmi)",
            detalhes=[{"campo": "contingencia.dh_cont", "regra": "G06 (rejeição 417)"}],
        )
    certificado = await servico.certificado_do_emitente(
        motor.perfil, db, tenant, pedido.emitente.CNPJ
    )
    return await motor.gerar_documento(
        db,
        tenant=tenant,
        emitente=pedido.emitente,
        documento=pedido.documento,
        totais=totais,
        serie=pedido.serie,
        ambiente=ambiente,
        dh_emissao=quando,
        certificado=certificado,
        numero=numero,
        contingencia=(
            (dados.dh_cont.astimezone(FUSO_BRASILIA), dados.justificativa.strip())
            if dados is not None
            else None
        ),
    )


async def gerar_xml(motor: Motor, pedido: Any, *, tenant: Tenant, db: AsyncSession) -> Response:
    """Gera e assina em homologação, sem transmitir; devolve o XML."""
    gerado = await gerar(motor, db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO, momento(pedido))
    await db.commit()
    return Response(
        content=(gerado.xml_assinado or "").encode("utf-8"),
        media_type=MEDIA_XML,
        headers=cabecalho_do_xml(gerado.xml_assinado),
    )


@dataclass(frozen=True, slots=True)
class Emissao:
    """O documento da `Idempotency-Key`, com a linha da contingência quando é off-line."""

    documento: FiscalDocument
    contingencia: ContingenciaOut | None = None
    ja_existia: bool = False


def _rota_emitir(perfil: Perfil) -> str:
    """Rota na impressão do corpo, como em `nfe_emissao.ROTA_EMITIR`."""
    return f"POST /v1/{perfil.slug}/emitir"


async def _emissao_da_chave(
    perfil: Perfil, db: AsyncSession, tenant: Tenant, idempotency_key: str, assinatura: str
) -> tuple[Invoice, FiscalDocument] | None:
    """A emissão que a chave já criou (a fatura e o documento nascem no mesmo commit). Outro corpo, ou chave já
    usada em outro documento fiscal, é conflito."""
    fatura = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id, Invoice.idempotency_key == idempotency_key
        )
    )
    if fatura is None:
        return None
    idempotencia_corpo.conferir(fatura, tipo=perfil.tipo_documento, assinatura=assinatura)
    gravado = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == fatura.id
        )
    )
    if gravado is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a {perfil.rotulo} desta Idempotency-Key não existe mais",
        )
    return fatura, gravado


async def _repeticao(
    perfil: Perfil, db: AsyncSession, tenant: Tenant, gravado: FiscalDocument
) -> Emissao:
    """O pedido repetido devolve o gravado, sem número, certificado nem rede. Normal ainda sem desfecho (tentativa
    em voo ou sem resposta) é 504: só a consulta da chave diz o que houve."""
    linha = await contingencia.obter(db, tenant_id=tenant.id, chave=gravado.chave or "")
    sem_desfecho = not servico.fechado(gravado) and gravado.codigo_status in (
        None,
        servico.SEM_CONFIRMACAO,
    )
    if linha is None and sem_desfecho:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"a emissão desta Idempotency-Key ainda não tem desfecho; a {perfil.rotulo} já existe e nada foi "
                "reenviado"
            ),
            chave=gravado.chave,
            proxima_acao=f"POST /v1/{perfil.slug}/{gravado.chave}/consultar",
            pode_ter_sido_processada=True,
        )
    return Emissao(
        gravado,
        contingencia=contingencia.para_saida(linha) if linha is not None else None,
        ja_existia=True,
    )


async def _abrir_fatura(
    perfil: Perfil,
    db: AsyncSession,
    tenant: Tenant,
    gerado: FiscalDocument,
    idempotency_key: str,
    assinatura: str,
) -> None:
    """A fatura que prende a `Idempotency-Key` ao documento (`uq_invoices_tenant_idempotency_key`), no mesmo commit
    dele: pedido recusado antes daqui não gasta a chave."""
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key=idempotency_key,
        status=StatusFatura.PROCESSANDO,
        tipo_documento=perfil.tipo_documento,
        ambiente=gerado.ambiente,
        valor_servico="0",
        descricao_servico=f"{perfil.rotulo} emitida por /v1/{perfil.slug}/emitir",
        payload=idempotencia_corpo.marca(_rota_emitir(perfil), assinatura),
    )
    db.add(fatura)
    await db.flush()
    gerado.invoice_id = fatura.id


async def emitir(
    motor: Motor,
    pedido: Any,
    *,
    idempotency_key: str,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
    cota: EmissaoCota,
) -> Emissao:
    """Emite: off-line grava sem transmitir; normal grava, transmite e anota o desfecho.

    A mesma `Idempotency-Key` com o mesmo corpo devolve o documento que ela criou. Só a tentativa que comprovadamente
    não foi recebida (circuito aberto, SOAP Fault; fatura em `ERRO`) volta à rede, com o MESMO documento assinado.
    """
    perfil = motor.perfil
    exigir_escopo_de_transmissao(tenant)
    # Como emitir (normal ou off-line) não muda a venda: a mesma chave refeita em contingência vale (como na NF-e).
    assinatura = idempotencia_corpo.impressao(_rota_emitir(perfil), pedido, fora=MODO_DE_EMISSAO)
    await travar(db, tenant.id, idempotency_key)
    anterior = await _emissao_da_chave(perfil, db, tenant, idempotency_key, assinatura)
    if anterior is not None and anterior[0].status is not StatusFatura.ERRO:
        return await _repeticao(perfil, db, tenant, anterior[1])
    if anterior is None:
        exigir_inteiros(pedido)
    # Daqui em diante é emissão: conta na cota (a mesma do /v2 e da NF-e) e passa pela trava de produção, também o
    # reenvio do que nunca saiu. A repetição que só devolve o gravado (acima) não gasta nem é barrada.
    await exigir_cota(cota, str(tenant.id))
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=perfil.slug, ambiente=ambiente)
    uf = pedido.emitente.enderEmit.UF
    quando = momento(pedido)
    if pedido.contingencia is not None:
        return await _emitir_offline(
            motor, db, tenant, pedido, ambiente, quando, idempotency_key, assinatura, anterior
        )
    url = await servico.url_servico(
        perfil, db, uf=uf, ambiente=tp_amb(ambiente), servico=perfil.ws_recepcao
    )
    if anterior is not None:
        fatura, gerado = anterior
        fatura.status = StatusFatura.PROCESSANDO
    else:
        gerado = await gerar(motor, db, tenant, pedido, ambiente, quando)
        await _abrir_fatura(perfil, db, tenant, gerado, idempotency_key, assinatura)
    # Gravado antes do envio: uma queda depois de transmitir deixa o documento aqui, para a consulta resolver. O
    # commit solta a trava da chave: a repetição simultânea encontra o documento e não envia.
    await db.commit()
    try:
        await servico.transmitir(
            perfil,
            db,
            gerado,
            transporte=transporte,
            url=url,
            circuito=servico.circuito(perfil, uf, ambiente=gerado.ambiente),
        )
    except CircuitoAberto as exc:
        # Nada saiu: a repetição da mesma chave envia este mesmo documento.
        await fechar_fatura(db, gerado, StatusFatura.ERRO)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            chave=gerado.chave,
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        await servico.anotar_falha(
            perfil, db, gerado, codigo=servico.SEM_CONFIRMACAO, mensagem=str(exc)
        )
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
            chave=gerado.chave,
            proxima_acao=f"POST /v1/{perfil.slug}/{gerado.chave}/consultar",
            pode_ter_sido_processada=True,
        ) from exc
    await auditoria.registrar(
        db,
        acao=f"{perfil.slug}.emissao",
        recurso_tipo=perfil.slug,
        recurso_id=gerado.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=gerado.codigo_status,
        detalhe={
            "chave": gerado.chave,
            "cstat": gerado.codigo_status,
            "uf": uf,
            "idempotency_key": idempotency_key,
        },
    )
    await db.commit()
    return Emissao(gerado)


async def _emitir_offline(
    motor: Motor,
    db: AsyncSession,
    tenant: Tenant,
    pedido: Any,
    ambiente: AmbienteFiscal,
    quando: datetime,
    idempotency_key: str,
    assinatura: str,
    anterior: tuple[Invoice, FiscalDocument] | None,
) -> Emissao:
    """Documento emitido sem autorização prévia (§11 dos MOC): grava o assinado e o prazo, e não transmite.

    `anterior`: a tentativa normal da mesma venda que comprovadamente não chegou ao autorizador. A off-line fica com a
    fatura e com o número dela (a chave de acesso muda pelo `tpEmis`), e a que não saiu deixa de valer.
    """
    perfil = motor.perfil
    dados: ContingenciaOfflineIn = pedido.contingencia
    numero = int(anterior[1].numero or 0) if anterior is not None else None
    gerado = await gerar(motor, db, tenant, pedido, ambiente, quando, dados, numero=numero)
    if anterior is None:
        await _abrir_fatura(perfil, db, tenant, gerado, idempotency_key, assinatura)
    else:
        fatura, nao_enviada = anterior
        nao_enviada.invoice_id = None
        nao_enviada.mensagem_status = (
            f"não chegou ao autorizador; a venda seguiu em contingência off-line na {gerado.chave}"
        )
        gerado.invoice_id = fatura.id
        fatura.status = StatusFatura.PROCESSANDO
    uf = pedido.emitente.enderEmit.UF
    linha = contingencia.registrar(
        db,
        documento=gerado,
        modelo=perfil.modelo,
        tp_emis=TP_EMIS_OFFLINE,
        uf=uf,
        ambiente=tp_amb(ambiente),
        emitido_em=quando,
        dh_cont=dados.dh_cont,
        justificativa=dados.justificativa.strip(),
    )
    await auditoria.registrar(
        db,
        acao=f"{perfil.slug}.emissao",
        recurso_tipo=perfil.slug,
        recurso_id=gerado.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="contingencia",
        detalhe={
            "chave": gerado.chave,
            "uf": uf,
            "tp_emis": TP_EMIS_OFFLINE,
            "idempotency_key": idempotency_key,
        },
    )
    await db.commit()
    return Emissao(gerado, contingencia=contingencia.para_saida(linha))


async def consultar(
    motor: Motor, chave: str, *, tenant: Tenant, db: AsyncSession, transporte: TransporteSOAP
) -> FiscalDocument:
    perfil = motor.perfil
    # Vai ao autorizador com o A1 do tenant e grava o veredito: a régua da transmissão, como a reconciliação da
    # NF-e (`POST /v1/nfe/{chave}/reconciliar`).
    exigir_escopo_de_transmissao(tenant)
    gravado = await documento(perfil, db, tenant, chave)
    url = await servico.url_servico(
        perfil,
        db,
        uf=servico.uf_do_documento(gravado),
        ambiente=tp_amb(AmbienteFiscal(gravado.ambiente)),
        servico=perfil.ws_consulta,
    )
    # Antes da pergunta: envio que começar deste instante em diante pode não estar na resposta.
    limite = await limite_da_ausencia(db)
    try:
        situacao = await servico.consultar(perfil, db, gravado, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou a consulta; nada é gravado.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault); nada foi gravado",
            motivo=str(exc),
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta: {exc}",
        ) from exc
    if situacao.cstat in CSTAT_AUTORIZADA:
        # Na chamada: o `/v2` importa esta rota.
        from app.api.v2.documentos import descartar_ausentes_da_consulta

        # A nota autorizada, sem o evento listado e fora da janela: a intenção sem desfecho não chegou lá e sai.
        await descartar_ausentes_da_consulta(
            db,
            gravado.id,
            listados={(item.tipo, item.sequencia) for item in situacao.eventos},
            limite=limite,
        )
    await auditoria.registrar(
        db,
        acao=f"{perfil.slug}.consultar",
        recurso_tipo=perfil.slug,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=situacao.cstat,
        detalhe={"chave": chave, "cstat": situacao.cstat},
    )
    await db.commit()
    return gravado


async def status(
    motor: Motor,
    *,
    uf: str,
    ambiente: AmbienteFiscal,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> Status:
    """Status do serviço (§4.4) no autorizador da UF; só leitura, nada é gravado.

    Passa pelo circuito do serviço de status da UF (`<uf>/<documento>-status`): o laço de consultas que o MOC
    desaconselha (mínimo de 3 minutos entre elas) não martela um autorizador fora do ar.
    """
    perfil = motor.perfil
    assert perfil.ws_status is not None  # só documento com o serviço de status tem a rota
    exigir_producao_habilitada(tenant, modelo=perfil.slug, ambiente=ambiente)
    sigla = uf.upper()
    tp = tp_amb(ambiente)
    url = await servico.url_servico(perfil, db, uf=sigla, ambiente=tp, servico=perfil.ws_status)
    try:
        return await executar(
            registro_padrao,
            chave_sefaz(sigla, f"{perfil.slug}-status", ambiente=ambiente, modelo=perfil.modelo),
            lambda: consultar_status(perfil, transporte, url=url, tp_amb=tp),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {sigla}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta de status ({exc})",
            motivo=str(exc),
            retryable=True,
            proxima_acao=LEITURA_SO_LE,
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"status sem resposta: {exc}",
            pode_ter_sido_processada=False,
        ) from exc


async def xml(motor: Motor, chave: str, *, tenant: Tenant, db: AsyncSession) -> Response:
    gravado = await documento(motor.perfil, db, tenant, chave)
    if not gravado.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"{motor.perfil.rotulo} sem protocolo gravado (status {gravado.codigo_status or 'nenhum'})",
        )
    corpo = gravado.xml_autorizado.encode("utf-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo, media_type=MEDIA_XML, headers={"ETag": f'"{resumo}"', "X-Sha256": resumo}
    )


async def representacao(motor: Motor, chave: str, *, tenant: Tenant, db: AsyncSession) -> Response:
    gravado = await documento(motor.perfil, db, tenant, chave)
    conteudo = gravado.xml_autorizado or gravado.xml_assinado
    if not conteudo:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"a {motor.perfil.rotulo} {chave} não tem XML gravado para representar",
        )
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            motor.perfil.slug,
            conteudo.encode("utf-8"),
            formato=motor.perfil.formato_pdf,
            simulacao=await e_de_simulacao(db, gravado),
            situacao=await situacao_do_documento(db, gravado),
            logo=await logo_do_emitente(db, tenant.id, conteudo),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return Response(
        content=pdf, media_type="application/pdf", headers={"Cache-Control": "no-store"}
    )


async def cancelar(
    motor: Motor,
    chave: str,
    justificativa: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> servico.Cancelamento:
    gravado, url, url_consulta = await _evento_por_chave(motor, chave, tenant=tenant, db=db)
    return await _no_autorizador(
        servico.cancelar(
            motor.perfil,
            db,
            tenant=tenant,
            documento=gravado,
            justificativa=justificativa,
            transporte=transporte,
            url=url,
            url_consulta=url_consulta,
        ),
        consultar=f"POST /v1/{motor.perfil.slug}/{chave}/consultar",
    )


class PagamentoDfeIn(Estrito):
    """Um `pgto` do `TPagamentoRTC` (NT 2026.001 v1.01 §3)."""

    nPag: int = Field(
        ge=1, le=evento.NPAG_MAXIMO, description="numerador único do pagamento no evento (1 a 990)"
    )
    idTransacao: str = Field(min_length=2, max_length=35, pattern=r"^[!-ÿ]([ -ÿ]*[!-ÿ])?$")
    tpMeioPgto: str = Field(
        pattern=evento.CAMPOS_DO_PAGAMENTO["tpMeioPgto"],
        description="código do meio de pagamento (IT 2026.001)",
    )
    CNPJReceb: Cnpj
    CNPJBasePSP: str = Field(pattern=evento.CAMPOS_DO_PAGAMENTO["CNPJBasePSP"])


class VinculacaoIn(Estrito):
    """Evento 110300: o pagamento vinculado à nota autorizada (`pgto` é 1-1 no `evVincPgto`, NT 2026.001 §3)."""

    pgto: PagamentoDfeIn


class CancelamentoVinculacaoIn(Estrito):
    """Evento 110301: o protocolo (`nProt`) do evento de vinculação registrado que se cancela."""

    protocolo_vinculacao: str = Field(pattern=r"^[0-9]{16}$")


async def _evento_por_chave(
    motor: Motor, chave: str, *, tenant: Tenant, db: AsyncSession
) -> tuple[FiscalDocument, str, str]:
    """O documento e as URLs do evento e da consulta (o 631 só se prova pela consulta da situação)."""
    perfil = motor.perfil
    exigir_escopo_de_transmissao(tenant)
    gravado = await documento(perfil, db, tenant, chave)
    # Antes do endereço, do certificado e da rede: a trava de produção (E9) do modelo do documento.
    exigir_producao_habilitada(
        tenant, modelo=perfil.slug, ambiente=AmbienteFiscal(gravado.ambiente)
    )
    uf = servico.uf_do_documento(gravado)
    ambiente = tp_amb(AmbienteFiscal(gravado.ambiente))
    url = await servico.url_servico(perfil, db, uf=uf, ambiente=ambiente, servico=perfil.ws_evento)
    url_consulta = await servico.url_servico(
        perfil, db, uf=uf, ambiente=ambiente, servico=perfil.ws_consulta
    )
    return gravado, url, url_consulta


async def vincular(
    motor: Motor,
    chave: str,
    pedido: VinculacaoIn,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> vinculacao.Registro:
    gravado, url, url_consulta = await _evento_por_chave(motor, chave, tenant=tenant, db=db)
    pagamentos = [evento.Pagamento(**pedido.pgto.model_dump())]
    return await _no_autorizador(
        vinculacao.vincular(
            motor.perfil,
            db,
            tenant=tenant,
            documento=gravado,
            pagamentos=pagamentos,
            transporte=transporte,
            url=url,
            url_consulta=url_consulta,
        ),
        consultar=f"POST /v1/{motor.perfil.slug}/{chave}/consultar",
    )


async def cancelar_vinculacao(
    motor: Motor,
    chave: str,
    pedido: CancelamentoVinculacaoIn,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> vinculacao.Registro:
    gravado, url, url_consulta = await _evento_por_chave(motor, chave, tenant=tenant, db=db)
    return await _no_autorizador(
        vinculacao.cancelar_vinculacao(
            motor.perfil,
            db,
            tenant=tenant,
            documento=gravado,
            protocolo_vinculacao=pedido.protocolo_vinculacao,
            transporte=transporte,
            url=url,
            url_consulta=url_consulta,
        ),
        consultar=f"POST /v1/{motor.perfil.slug}/{chave}/consultar",
    )


async def _no_autorizador[R: servico.Cancelamento | vinculacao.Registro](
    chamada: Awaitable[R], *, consultar: str
) -> R:
    """Os erros de rede do evento no vocabulário do catálogo (a intenção fica gravada). A recusa em dúvida
    (`desfecho_pendente`) também é 504, como na NF-e e na NF3e: a v1 nunca a devolve com status de sucesso."""
    try:
        resultado = await chamada
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o evento ficou de fora; ele fica sem desfecho até a consulta.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o autorizador não respondeu ou respondeu SOAP Fault; a tentativa ficou gravada sem desfecho. "
                "Repita o MESMO pedido"
            ),
            pode_ter_sido_processada=True,
        ) from exc
    if resultado.desfecho_pendente:
        raise recusa_em_duvida(resultado.cstat, resultado.motivo, consultar=consultar)
    return resultado


def campos_evento(
    chave: str, resultado: servico.Cancelamento | vinculacao.Registro
) -> dict[str, Any]:
    registro = resultado.registro
    return {
        "chave": chave,
        "tipo_evento": registro.tipo_evento,
        "sequencia": registro.sequencia,
        "cstat": registro.cstat,
        "motivo": registro.motivo,
        "protocolo": registro.protocolo_evento,
        "aceito": resultado.aceito,
        "duplicado": resultado.duplicado,
        "comprovado": registro.proc_evento is not None,
    }


__all__ = [
    "MEDIA_XML",
    "CancelamentoVinculacaoIn",
    "ContingenciaOfflineIn",
    "Emissao",
    "EmissaoV1",
    "EventoFiscoOut",
    "Motor",
    "PagamentoDfeIn",
    "VinculacaoIn",
    "campos_evento",
    "campos_saida",
    "cancelar",
    "cancelar_vinculacao",
    "consultar",
    "documento",
    "emitir",
    "eventos_fisco",
    "gerar",
    "gerar_xml",
    "momento",
    "representacao",
    "saida",
    "status",
    "vincular",
    "xml",
]
