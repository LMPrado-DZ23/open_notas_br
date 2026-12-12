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

import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.core import auditoria, servicos_soap
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import (
    COTA_PADRAO,
    CotaDeEmissaoExcedida,
    EmissaoCota,
    LimitadorIndisponivel,
)
from app.core.idempotencia import travar
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import servico as emissao
from app.nfe.pedido import PedidoNfeIn, erro_de_leiaute
from app.nfe.retentativa import RetentativasEsgotadas, com_retentativa
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.nfe.validacao import ErroValidacaoNFe

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
HTTP_200 = 200
HTTP_201 = 201


class NfeEmitidaOut(BaseModel):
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


def _exigir_escopo_de_transmissao(tenant: Tenant) -> None:
    """Transmissão exige escopo **declarado**: chave legada (sem lista) não emite por omissão.

    Só o caso `None` é tratado aqui: chave com lista e sem `emissao` já é barrada por `deps._exigir_escopo`
    em qualquer método que não seja leitura, antes de chegar ao handler. Duplicar a checagem criaria um
    ramo que nenhum request alcança — cobertura morta disfarçada de defesa.
    """
    if tenant.api_key_escopos is None:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "transmissão exige chave com escopo explícito; esta chave é anterior ao conceito de escopo "
                "e não tem restrição declarada"
            ),
            proxima_acao="emita uma chave nova com escopo 'emissao' e use-a para transmitir",
        )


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


async def _documento_existente(
    db: AsyncSession, tenant_id: uuid.UUID, chave_idempotencia: str
) -> FiscalDocument | None:
    fatura = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant_id, Invoice.idempotency_key == chave_idempotencia
        )
    )
    if fatura is None:
        return None
    return await db.scalar(select(FiscalDocument).where(FiscalDocument.invoice_id == fatura.id))


@router.post(
    "/emitir",
    response_model=NfeEmitidaOut,
    status_code=HTTP_201,
    summary="Emite a NF-e: reserva número, assina, valida e transmite",
    responses={
        200: {"description": "Requisição repetida com a mesma Idempotency-Key"},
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
    _exigir_escopo_de_transmissao(tenant)
    # Cota **antes** da trava e de qualquer trabalho: o pedido repetido com a mesma chave de idempotência sai
    # pelo caminho de "já existia" abaixo, então a cota não pune retry legítimo — mas um laço novo, sim.
    try:
        await cota.verificar(str(tenant.id))
    except CotaDeEmissaoExcedida as exc:
        raise ErroDeCliente(
            CodigoErro.COTA_EXCEDIDA,
            detalhe=f"cota de emissão excedida; tente de novo em {exc.retry_after_s}s",
        ) from exc
    except LimitadorIndisponivel as exc:
        raise ErroDeCliente(
            CodigoErro.LIMITADOR_INDISPONIVEL,
            detalhe=(
                "não foi possível contar a cota de emissão e a política é falhar fechada: "
                f"repita em {exc.retry_after_s}s"
            ),
        ) from exc
    await travar(db, tenant.id, idempotency_key)

    existente = await _documento_existente(db, tenant.id, idempotency_key)
    if existente is not None:
        if existente.protocolo:
            return NfeEmitidaOut(
                chave=existente.chave or "",
                numero=int(existente.numero or 0),
                serie=int(existente.serie or 1),
                cstat=existente.codigo_status or "",
                autorizada=True,
                protocolo=existente.protocolo,
                xml_autorizado=existente.xml_autorizado,
                ja_existia=True,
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
        )

    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NF-e precisa ser assinada pelo emitente",
        )

    ambiente = _ambiente_do_pedido(pedido.ambiente)
    url = await _url_do_autorizador(db, uf=pedido.emitente.uf, ambiente=ambiente)
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")

    # Assinar com certificado de outro CNPJ produz XML que a SEFAZ recusa (e, em produção, queima
    # número). A NFS-e já compara titular e prestador (com procuração como caminho alternativo); a
    # NF-e não tem representação, então a divergência é erro de pedido, não de transporte.
    cnpj_certificado = re.sub(r"\D", "", getattr(certificado, "cnpj", None) or "")
    cnpj_emitente = re.sub(r"\D", "", pedido.emitente.cnpj or "")
    if cnpj_certificado != cnpj_emitente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ do emitente: "
                f"certificado {cnpj_certificado or 'sem CNPJ'}, emitente {cnpj_emitente or 'vazio'}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )

    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key=idempotency_key,
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFE,
        valor_servico="0",
        descricao_servico="NF-e emitida por /v1/nfe/emitir",
        competencia=None,
    )
    db.add(fatura)
    await db.flush()

    chave_circuito = chave_sefaz(pedido.emitente.uf, "autorizacao")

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
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"circuito aberto para {pedido.emitente.uf.upper()}: falhas transitórias recentes; "
                f"tente em {exc.retry_after_s:.0f}s"
            ),
        ) from exc
    except ErroTransporte as exc:
        # O documento já foi commitado antes do envio: pode ter sido recebido. Conta como ambígua, nunca
        # como indisponível — são alertas diferentes ("pode duplicar" x "não saiu").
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
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfe.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado="autorizada" if resultado.autorizada else "rejeitada",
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
    metricas.registrar_emissao(
        autorizador=pedido.emitente.uf.upper(),
        resultado="autorizada" if resultado.autorizada else "rejeitada",
    )

    # `emitir()` devolve o id do documento que ele mesmo criou nesta sessão: vínculo direto, sem `get`
    # com ramo de "não achei" que nunca acontece.
    await db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == resultado.documento_id)
        .values(invoice_id=fatura.id)
    )
    fatura.status = StatusFatura.AUTORIZADA if resultado.autorizada else StatusFatura.PROCESSANDO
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
            if resultado.xml_autorizado
            else None
        ),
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
)
async def status_nfe(
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    ambiente: Literal["1", "2"] = "2",
) -> NfeStatusOut:
    from app.nfe.lote import montar_consStatServ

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

    chave_circuito = chave_sefaz(uf, "status")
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
        ) from exc
    except (ErroTransporte, RetentativasEsgotadas) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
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
