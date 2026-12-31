"""Vinculação de pagamento (110300) e o cancelamento dela (110301): NT 2026.001 v1.01 da NFCom, da NFAg e da NFGás.

O que a NT diz, e o que o motor faz com isso:

- autor é o emitente, com o certificado do CNPJ-base (§3 e §4); o documento tem de estar autorizado e não
  cancelado (L03/L04, Q03, rejeição 218); sequência de 1 a 999 por tipo (L02/Q02, rejeições 636/1002);
- 110300 leva o `nProt` do documento e um `pgto` (`TPagamentoRTC`, 1-1 no `evVincPgto`); o CNPJ do recebedor é
  conferido pelo dígito antes da rede (L11, rejeição 1001);
- 110301 leva o `nProt` do documento e o `nProtVincPgto` da vinculação **registrada** que cancela (Q05);
- vigência pelo cronograma da NT (p. 3): homologação a partir de 06/04/2026 e produção a partir de 04/05/2026,
  pela data do `dhEvento` em Brasília; antes disso, `422 REGRA_LEIAUTE` sem ir à rede. A NT avisa que o uso
  efetivo (split payment) é de 2027, mas o serviço já aceita os eventos (ADR 0035).

O transporte do evento é o do cancelamento (`app.dfe_servicos.servico`): intenção gravada **antes** do envio,
trava retomada e documento e evento relidos com trava depois da rede; 135/134/136 com protocolo de 16 dígitos e
`procEvento*` válido no XSD, com o retorno deste evento (`servico.confere`), é registro. O 631 diz que **um** evento
existe naquela sequência, não que é este: não é aceite, e o pedido repetido consulta a situação, que prova o
registro só com o `procEvento*` do evento assinado aqui (`servico.prova_listada`). O mesmo pedido (mesmo conteúdo)
nunca vira evento novo: com prova, volta sem rede; sem resposta, reenvia o mesmo XML assinado; com 631, consulta.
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
from app.core.retorno_de_evento import (
    Duvida,
    concluindo,
    exigir_sem_reserva_vigente,
    pode_estar_registrado,
    reservar,
    travar_linhas_do_evento,
)
from app.core.transmissao import exigir_producao_habilitada
from app.core.xml_seguro import parser_endurecido
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.dfe_servicos import Perfil, evento, servico
from app.nfe.transporte import TransporteSOAP
from notasbr.cadastros import cnpj_valido

#: Cronograma da NT 2026.001 v1.01 (p. 3), por `tpAmb`: "06 abril 2026" em homologação, "04 maio 2026" em produção.
VIGENCIA = {"2": date(2026, 4, 6), "1": date(2026, 5, 4)}
FONTE_VIGENCIA = "NT 2026.001 v1.01, Histórico de Alterações / Cronograma (p. 3)"


@dataclass(frozen=True, slots=True)
class Registro:
    registro: NfeEvento
    aceito: bool
    duplicado: bool
    #: Recusa da repetição de tentativa sem resposta: não diz se a anterior foi registrada, e a linha segue pendente
    #: (`app.core.retorno_de_evento`). `cstat` e `motivo` são os desta recusa, que a linha não grava.
    desfecho_pendente: bool = False
    cstat: str | None = None
    motivo: str | None = None


def exigir_vigencia(perfil: Perfil, tp: str, momento: datetime) -> None:
    """O evento só existe a partir da data do cronograma no ambiente (pela data de Brasília)."""
    inicio = VIGENCIA[tp]
    dia = momento.astimezone(FUSO_BRASILIA).date()
    if dia < inicio:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=(
                f"evento de vinculação de pagamento da {perfil.rotulo} em {dia:%d/%m/%Y}: implantado em "
                f"{inicio:%d/%m/%Y} no tpAmb {tp} ({FONTE_VIGENCIA})"
            ),
            detalhes=[{"campo": "dhEvento", "regra": FONTE_VIGENCIA}],
        )


def exigir_vigente(perfil: Perfil, tp: str) -> None:
    """`exigir_vigencia` agora (o `dhEvento` que a intenção levaria)."""
    exigir_vigencia(perfil, tp, datetime.now(UTC))


def conferir_pagamentos(pagamentos: list[evento.Pagamento]) -> None:
    """L11 (rejeição 1001): CNPJ do recebedor válido."""
    invalidos = [p.nPag for p in pagamentos if not cnpj_valido(p.CNPJReceb)]
    if invalidos:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=(
                f"CNPJ do recebedor do pagamento inválido [nPag: {invalidos[0]:03d}] "
                "(NT 2026.001 v1.01 §3, L11, rejeição 1001)"
            ),
            detalhes=[
                {"campo": "pgto.CNPJReceb", "regra": "L11 (rejeição 1001)", "nPag": n}
                for n in invalidos
            ],
        )


def pagamentos_do_xml(perfil: Perfil, xml: str | None) -> list[evento.Pagamento]:
    """Os `pgto` gravados num evento 110300 (para reconhecer o mesmo pedido quando ele se repete)."""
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
    """Rejeição também ocupa a sequência: a próxima tentativa sai na seguinte, e o autorizador nunca vê a mesma
    sequência com outro conteúdo."""
    ultima = await db.scalar(
        select(func.max(NfeEvento.sequencia)).where(
            NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo
        )
    )
    proxima = int(ultima or 0) + 1
    if proxima > evento.SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"a {perfil.rotulo} já tem {evento.SEQUENCIA_MAXIMA} eventos {tipo} (L02/Q02: 1 a 999, 636)",
        )
    return proxima


def _exigir_viva(perfil: Perfil, documento: FiscalDocument) -> None:
    if (
        not documento.protocolo
        or documento.cancelado_em is not None
        or servico.encerrado_sem_prova(documento)
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o evento pede {perfil.rotulo} autorizada e não cancelada (L03/L04, rejeição 218)",
        )


async def _do_mesmo_pedido(
    db: AsyncSession, documento: FiscalDocument, tipo: str, mesmo: Callable[[NfeEvento], bool]
) -> NfeEvento | None:
    """O evento que o mesmo pedido já gravou e que ainda vale: com prova, sem resposta ou com 631 sem prova.
    Rejeitado não conta (o pedido de novo sai na sequência seguinte)."""
    for registro in await _eventos(db, documento, tipo):
        vale = registro.proc_evento is not None or registro.cstat in (None, evento.CSTAT_DUPLICADO)
        if vale and mesmo(registro):
            return registro
    return None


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
    dono: datetime,
    nova: bool,
) -> Registro:
    """Envia a intenção reservada sem trava e grava o desfecho com documento e evento relidos com trava. `nova`: a
    intenção nasceu nesta tentativa (sai se nada sair)."""
    chave = documento.chave or ""
    # O reenvio da tentativa sem resposta pode estar registrado; outra tentativa que tome a reserva na rede também liga.
    duvida = Duvida(not nova and pode_estar_registrado(registro))
    enviado = await servico.enviar_evento(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        registro=registro,
        trava=trava,
        transporte=transporte,
        url=url,
        dono=dono,
        nova=nova,
        duvida=duvida,
    )
    if enviado is None:
        return Registro(registro, aceito=True, duplicado=True)
    resultado, proc = enviado
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    # O reenvio da tentativa sem resposta (`nova` falso) recusado: a recusa fala só dele, e a linha segue pendente,
    # com o XML que tinha. O 631 fica gravado: a repetição consulta.
    em_duvida = duvida.existe and proc is None and not duplicado
    retomar = servico.retomada(perfil, db, tenant, documento, trava, registro)
    async with concluindo(db, registro, retomar, dono):
        if not em_duvida:
            registro.reservado_ate = None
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
                "aceito": proc is not None,
            },
        )
        await db.commit()
    return Registro(
        registro,
        aceito=proc is not None,
        duplicado=duplicado,
        desfecho_pendente=em_duvida,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
    )


async def _provar_pela_consulta(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    registro: NfeEvento,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> Registro:
    """631 numa vinculação: só a consulta, com o evento assinado aqui, prova o registro (sem trocar prova)."""
    # Nada fica travado durante a rede: a trava do evento (e a do pedido do v2) cai aqui.
    await db.commit()
    await servico.consultar(perfil, db, documento, transporte=transporte, url=url)
    await db.commit()
    return Registro(registro, aceito=registro.proc_evento is not None, duplicado=True)


async def _registrar(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    tipo: str,
    trava: str,
    anterior: NfeEvento | None,
    montar: Callable[[int, str, str, datetime], bytes],
    transporte: TransporteSOAP,
    url: str,
    url_consulta: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None,
) -> Registro:
    """O evento do pedido: o gravado (prova, reenvio ou consulta) ou uma intenção nova, confirmada antes da rede."""
    if anterior is not None:
        if ao_registrar_intencao is not None:
            ao_registrar_intencao(anterior)
        if anterior.proc_evento is not None:
            return Registro(anterior, aceito=True, duplicado=True)
        if anterior.cstat == evento.CSTAT_DUPLICADO:
            return await _provar_pela_consulta(
                perfil, db, documento, anterior, transporte=transporte, url=url_consulta
            )
        # Documento cancelado depois da intenção: a pendente não vai mais à rede, e fica gravada (se chegou ao
        # autorizador, a consulta grava a prova dela).
        _exigir_viva(perfil, documento)
        # Tentativa em voo (reserva vigente): esta não envia (`app.core.retorno_de_evento`).
        exigir_sem_reserva_vigente(anterior)
        exigir_producao_habilitada(
            tenant, modelo=perfil.slug, ambiente=AmbienteFiscal(documento.ambiente)
        )
        registro = anterior
        dono = reservar(registro)
        # O reenvio vai à rede sem trava (a do evento e a do pedido do v2 caem no commit) e com a reserva gravada.
        await db.commit()
    else:
        _exigir_viva(perfil, documento)
        # O pedido novo transmite: a trava de produção (E9) do modelo, antes do certificado e da rede.
        exigir_producao_habilitada(
            tenant, modelo=perfil.slug, ambiente=AmbienteFiscal(documento.ambiente)
        )
        momento = datetime.now(UTC)
        ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
        exigir_vigencia(perfil, ambiente, momento)
        cnpj = servico.cnpj_emitente(perfil, documento)
        certificado = await servico.certificado_do_emitente(perfil, db, tenant, cnpj)
        sequencia = await _proxima_sequencia(perfil, db, documento, tipo)
        # O corpo do pedido (`PagamentoDfeIn`, `CancelamentoVinculacaoIn`, `dados` do v2) tem os padrões do XSD do
        # evento: o que passou por ele monta e assina sem recusa do leiaute.
        assinado = evento.assinar(perfil, montar(sequencia, cnpj, ambiente, momento), certificado)
        registro = NfeEvento(
            tenant_id=tenant.id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
        dono = reservar(registro)
        await db.flush()
        if ao_registrar_intencao is not None:
            ao_registrar_intencao(registro)
        await db.commit()
    return await _transmitir(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        registro=registro,
        tipo=tipo,
        trava=trava,
        transporte=transporte,
        url=url,
        dono=dono,
        nova=anterior is None,
    )


async def vincular(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    pagamentos: list[evento.Pagamento],
    transporte: TransporteSOAP,
    url: str,
    url_consulta: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Registro:
    """Evento 110300. Commit próprio; o mesmo pedido não vira evento novo (prova, reenvio ou consulta)."""
    trava = servico.trava_evento(perfil, documento, evento.TIPO_VINCULACAO)
    await travar(db, tenant.id, trava)
    # O estado que vale é o de depois da trava: outro pedido pode ter cancelado o documento enquanto este esperava.
    await servico.reler(perfil, db, documento)
    await travar_linhas_do_evento(db, documento.id)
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

    # A vinculação já cancelada não responde por este pedido: ele pede uma nova.
    desfeitas = {
        protocolo_vinculado_do_xml(perfil, desfeita.xml_evento)
        for desfeita in await _eventos(db, documento, evento.TIPO_CANCELAMENTO_VINCULACAO)
        if desfeita.proc_evento is not None
    }
    anterior = await _do_mesmo_pedido(
        db,
        documento,
        evento.TIPO_VINCULACAO,
        lambda gravado: (
            gravado.protocolo_evento not in desfeitas
            and pagamentos_do_xml(perfil, gravado.xml_evento) == pagamentos
        ),
    )
    return await _registrar(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        tipo=evento.TIPO_VINCULACAO,
        trava=trava,
        anterior=anterior,
        montar=montar,
        transporte=transporte,
        url=url,
        url_consulta=url_consulta,
        ao_registrar_intencao=ao_registrar_intencao,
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
    url_consulta: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Registro:
    """Evento 110301: só de vinculação registrada (com prova) desta nota (Q05); já cancelada, devolve a gravada."""
    trava = servico.trava_evento(perfil, documento, evento.TIPO_CANCELAMENTO_VINCULACAO)
    await travar(db, tenant.id, trava)
    await servico.reler(perfil, db, documento)
    await travar_linhas_do_evento(db, documento.id)
    vinculacoes = await _eventos(db, documento, evento.TIPO_VINCULACAO)
    if not any(
        v.proc_evento is not None and v.protocolo_evento == protocolo_vinculacao
        for v in vinculacoes
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"não há vinculação de pagamento registrada com o protocolo {protocolo_vinculacao} nesta "
                f"{perfil.rotulo} (NT 2026.001 v1.01 §4, Q05)"
            ),
        )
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

    anterior = await _do_mesmo_pedido(
        db,
        documento,
        evento.TIPO_CANCELAMENTO_VINCULACAO,
        lambda gravado: (
            protocolo_vinculado_do_xml(perfil, gravado.xml_evento) == protocolo_vinculacao
        ),
    )
    return await _registrar(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        tipo=evento.TIPO_CANCELAMENTO_VINCULACAO,
        trava=trava,
        anterior=anterior,
        montar=montar,
        transporte=transporte,
        url=url,
        url_consulta=url_consulta,
        ao_registrar_intencao=ao_registrar_intencao,
    )


__all__ = [
    "FONTE_VIGENCIA",
    "VIGENCIA",
    "Registro",
    "cancelar_vinculacao",
    "conferir_pagamentos",
    "exigir_vigencia",
    "exigir_vigente",
    "pagamentos_do_xml",
    "protocolo_vinculado_do_xml",
    "vincular",
]
