"""Vinculação de pagamento (110300) e o cancelamento dela (110301): NT 2026.001 v1.01 da NFAg e da NFGás.

O que a NT diz, e o que o motor faz com isso:

- autor é o emitente, com o certificado do CNPJ-base (§3 e §4); o documento tem de estar autorizado e não
  cancelado (L03/L04, Q03); sequência de 1 a 999 por tipo (L02/Q02, rejeições 636/1002);
- 110300 leva o `nProt` do documento e um `pgto` (`TPagamentoRTC`, 1-1 no `evVincPgto`); o CNPJ do recebedor é
  conferido pelo dígito antes da rede (L11, rejeição 1001);
- 110301 leva o `nProt` do documento e o `nProtVincPgto` da vinculação **registrada** que cancela (Q05);
- vigência pelo cronograma da NT (p. 3): homologação a partir de 06/04/2026 e produção a partir de 04/05/2026,
  pela data do `dhEvento` em Brasília; antes disso, `409 CAPACIDADE_INDISPONIVEL`. A NT avisa que o uso efetivo
  (split payment) é de 2027, mas o serviço já aceita os eventos (ADR 0035).

O transporte do evento é o do cancelamento (`app.dfe_servicos.servico`): intenção gravada **antes** do envio,
trava retomada e documento e evento relidos com trava depois da rede; 135/134/136 com protocolo de 16 dígitos e
`procEvento*` válido no XSD é registro; 631 é aceite (o evento já existe naquela sequência). A intenção sem desfecho
é reaproveitada quando o mesmo pedido se repete, com a mesma sequência e o mesmo XML assinado.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from lxml import etree
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.xml_seguro import parser_endurecido
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.dfe_servicos import ErroLeiaute, Perfil, evento, servico
from app.nfe.transporte import ErroTransporte, TransporteSOAP
from notasbr.cadastros import cnpj_valido

#: Cronograma da NT 2026.001 v1.01 (p. 3), por `tpAmb`: "06 abril 2026" em homologação, "04 maio 2026" em produção.
VIGENCIA = {"2": date(2026, 4, 6), "1": date(2026, 5, 4)}
FONTE_VIGENCIA = "NT 2026.001 v1.01, Histórico de Alterações / Cronograma"


@dataclass(frozen=True, slots=True)
class Registro:
    registro: NfeEvento
    aceito: bool
    duplicado: bool


def exigir_vigencia(perfil: Perfil, tp: str, momento: datetime) -> None:
    """O evento só existe a partir da data do cronograma no ambiente (pela data de Brasília)."""
    inicio = VIGENCIA[tp]
    if momento.astimezone(FUSO_BRASILIA).date() < inicio:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=(
                f"a vinculação de pagamento da {perfil.rotulo} vale a partir de {inicio:%d/%m/%Y} no tpAmb {tp} "
                f"({FONTE_VIGENCIA})"
            ),
            capacidade=f"{perfil.slug}:110300",
        )


def conferir_pagamentos(pagamentos: list[evento.Pagamento]) -> None:
    """L11 (rejeição 1001): CNPJ do recebedor válido."""
    invalidos = [p.nPag for p in pagamentos if not cnpj_valido(p.CNPJReceb)]
    if invalidos:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=f"CNPJ do recebedor do pagamento inválido [nPag: {invalidos[0]:03d}]",
            detalhes=[
                {"campo": "pgto.CNPJReceb", "regra": "L11 (rejeição 1001)", "nPag": n}
                for n in invalidos
            ],
        )


def pagamentos_do_xml(perfil: Perfil, xml: str | None) -> list[evento.Pagamento]:
    """Os `pgto` gravados numa intenção de 110300 (para reaproveitá-la quando o mesmo pedido se repete)."""
    raiz = etree.fromstring((xml or "").encode("utf-8"), parser_endurecido())
    ns = perfil.ns
    return [
        evento.Pagamento(
            nPag=int(pgto.get("nPag") or "0"),
            idTransacao=pgto.get("idTransacao") or "",
            tpMeioPgto=pgto.findtext(f"{{{ns}}}tpMeioPgto") or "",
            CNPJReceb=pgto.findtext(f"{{{ns}}}CNPJReceb") or "",
            CNPJBasePSP=pgto.findtext(f"{{{ns}}}CNPJBasePSP") or "",
        )
        for pgto in raiz.iter(f"{{{ns}}}pgto")
    ]


def protocolo_vinculado_do_xml(perfil: Perfil, xml: str | None) -> str:
    raiz = etree.fromstring((xml or "").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{perfil.ns}}}nProtVincPgto") or ""


async def _eventos(db: AsyncSession, documento: FiscalDocument, tipo: str) -> list[NfeEvento]:
    return list(
        (
            await db.scalars(
                select(NfeEvento)
                .where(NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo)
                .order_by(NfeEvento.sequencia)
            )
        ).all()
    )


async def _proxima_sequencia(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument, tipo: str
) -> int:
    ultima = await db.scalar(
        select(func.max(NfeEvento.sequencia)).where(
            NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo
        )
    )
    proxima = int(ultima or 0) + 1
    if proxima > evento.SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"a {perfil.rotulo} já tem {evento.SEQUENCIA_MAXIMA} eventos {tipo} (L02/Q02: 1 a 999)",
        )
    return proxima


def _exigir_viva(perfil: Perfil, documento: FiscalDocument) -> None:
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o evento pede {perfil.rotulo} autorizada e não cancelada (L03/L04, rejeição 218)",
        )


def _pendente(registro: NfeEvento) -> bool:
    return registro.proc_evento is None and registro.cstat is None


async def _transmitir(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    registro: NfeEvento,
    tipo: str,
    trava: str,
    transporte: TransporteSOAP,
    url: str,
) -> Registro:
    """Envia a intenção gravada e grava o desfecho, relendo documento e evento com trava depois da rede."""
    assinado = (registro.xml_evento or "").encode("utf-8")
    chave = documento.chave or ""
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))

    async def chamada():
        return await evento.enviar(perfil, transporte, url=url, evento_assinado=assinado)

    resposta = await executar(
        registro_padrao,
        chave_sefaz(servico.uf_do_documento(documento), f"{perfil.slug}-evento"),
        chamada,
        erros_transitorios=(ErroTransporte,),
    )
    resultado = evento.interpretar_retorno(perfil, resposta.elemento)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    aceito = resultado.registrado or duplicado
    proc = None
    try:
        if aceito and not servico.confere(
            resultado, chave=chave, ambiente=ambiente, tipo=tipo, sequencia=registro.sequencia
        ):
            raise perfil.erro(
                "o retorno não corresponde ao evento enviado (ambiente, chave, tipo ou sequência ausente ou "
                "divergente) e não o prova; consulte o documento para gravar o desfecho",
                regra=perfil.regra_xsd,
            )
        if resultado.registrado:
            proc = evento.montar_proc(perfil, assinado, resposta.elemento).decode("utf-8")
    except ErroLeiaute as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{exc}; o desfecho não foi gravado. Repita o mesmo pedido",
        ) from exc
    await travar(db, tenant.id, trava)
    await servico.reler(perfil, db, documento)
    await db.refresh(registro, with_for_update=True)
    if registro.proc_evento is not None:
        return Registro(registro, aceito=True, duplicado=True)
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
    registro.proc_evento = proc
    await auditoria.registrar(
        db,
        acao=f"{perfil.slug}.evento",
        recurso_tipo=perfil.slug,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado.cstat,
        detalhe={
            "chave": chave,
            "tipo_evento": tipo,
            "sequencia": registro.sequencia,
            "aceito": aceito,
        },
    )
    await db.commit()
    return Registro(registro, aceito=aceito, duplicado=duplicado)


async def _intencao(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    tipo: str,
    reaproveitavel: Callable[[NfeEvento], bool],
    montar: Callable[[int, str, str, datetime], bytes],
    ao_registrar_intencao: Callable[[NfeEvento], None] | None,
) -> NfeEvento:
    """A intenção pendente que o mesmo pedido já gravou, ou uma nova, assinada e confirmada antes da rede."""
    for registro in await _eventos(db, documento, tipo):
        if _pendente(registro) and reaproveitavel(registro):
            if ao_registrar_intencao is not None:
                ao_registrar_intencao(registro)
            return registro
    momento = datetime.now(UTC)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    exigir_vigencia(perfil, ambiente, momento)
    cnpj = servico.cnpj_emitente(perfil, documento)
    certificado = await servico.certificado_do_emitente(perfil, db, tenant, cnpj)
    sequencia = await _proxima_sequencia(perfil, db, documento, tipo)
    # O corpo do pedido (`PagamentoIn`, `CancelamentoVinculacaoIn`) tem os padrões do XSD do evento: o que passou
    # por ele monta e assina sem recusa do leiaute.
    assinado = evento.assinar(perfil, montar(sequencia, cnpj, ambiente, momento), certificado)
    registro = NfeEvento(
        tenant_id=tenant.id,
        fiscal_document_id=documento.id,
        tipo_evento=tipo,
        sequencia=sequencia,
        xml_evento=assinado.decode("utf-8"),
    )
    db.add(registro)
    await db.flush()
    if ao_registrar_intencao is not None:
        ao_registrar_intencao(registro)
    await db.commit()
    return registro


async def vincular(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    pagamentos: list[evento.Pagamento],
    transporte: TransporteSOAP,
    url: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Registro:
    """Evento 110300. Commit próprio; a repetição do mesmo pedido sem desfecho reenvia a mesma intenção."""
    trava = f"evento:{perfil.slug}:{documento.chave}:{evento.TIPO_VINCULACAO}"
    await travar(db, tenant.id, trava)
    _exigir_viva(perfil, documento)
    conferir_pagamentos(pagamentos)
    protocolo = documento.protocolo or ""

    def montar(sequencia: int, cnpj: str, ambiente: str, momento: datetime) -> bytes:
        return evento.montar_vinculacao(
            perfil,
            chave=documento.chave or "",
            cnpj=cnpj,
            protocolo=protocolo,
            pagamentos=pagamentos,
            sequencia=sequencia,
            tp_amb=ambiente,
            momento=momento,
        )

    registro = await _intencao(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        tipo=evento.TIPO_VINCULACAO,
        reaproveitavel=lambda gravado: pagamentos_do_xml(perfil, gravado.xml_evento) == pagamentos,
        montar=montar,
        ao_registrar_intencao=ao_registrar_intencao,
    )
    return await _transmitir(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        registro=registro,
        tipo=evento.TIPO_VINCULACAO,
        trava=trava,
        transporte=transporte,
        url=url,
    )


async def cancelar_vinculacao(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    protocolo_vinculacao: str,
    transporte: TransporteSOAP,
    url: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Registro:
    """Evento 110301: só de vinculação registrada (com prova) desta nota (Q05); já cancelada, devolve a gravada."""
    trava = f"evento:{perfil.slug}:{documento.chave}:{evento.TIPO_CANCELAMENTO_VINCULACAO}"
    await travar(db, tenant.id, trava)
    _exigir_viva(perfil, documento)
    vinculacoes = await _eventos(db, documento, evento.TIPO_VINCULACAO)
    if not any(
        v.proc_evento is not None and v.protocolo_evento == protocolo_vinculacao
        for v in vinculacoes
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"não há vinculação de pagamento registrada com o protocolo {protocolo_vinculacao} nesta "
                f"{perfil.rotulo} (Q05)"
            ),
        )
    for gravado in await _eventos(db, documento, evento.TIPO_CANCELAMENTO_VINCULACAO):
        if gravado.proc_evento is not None and (
            protocolo_vinculado_do_xml(perfil, gravado.xml_evento) == protocolo_vinculacao
        ):
            if ao_registrar_intencao is not None:
                ao_registrar_intencao(gravado)
            return Registro(gravado, aceito=True, duplicado=True)
    protocolo = documento.protocolo or ""

    def montar(sequencia: int, cnpj: str, ambiente: str, momento: datetime) -> bytes:
        return evento.montar_cancelamento_vinculacao(
            perfil,
            chave=documento.chave or "",
            cnpj=cnpj,
            protocolo=protocolo,
            protocolo_vinculacao=protocolo_vinculacao,
            sequencia=sequencia,
            tp_amb=ambiente,
            momento=momento,
        )

    registro = await _intencao(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        tipo=evento.TIPO_CANCELAMENTO_VINCULACAO,
        reaproveitavel=lambda gravado: (
            protocolo_vinculado_do_xml(perfil, gravado.xml_evento) == protocolo_vinculacao
        ),
        montar=montar,
        ao_registrar_intencao=ao_registrar_intencao,
    )
    return await _transmitir(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        registro=registro,
        tipo=evento.TIPO_CANCELAMENTO_VINCULACAO,
        trava=trava,
        transporte=transporte,
        url=url,
    )


__all__ = [
    "FONTE_VIGENCIA",
    "VIGENCIA",
    "Registro",
    "cancelar_vinculacao",
    "conferir_pagamentos",
    "exigir_vigencia",
    "pagamentos_do_xml",
    "protocolo_vinculado_do_xml",
    "vincular",
]
