"""Ator interessado (110150) de quem **recebeu** a NF-e: NT 2020.007 v1.10, `tpAutor` 2 (destinatário) e 3 (transportador).

O autor sai da nota recebida e do interessado que a recebeu, nunca do pedido. O destinatário só autoriza quando o frete é por
conta dele (2P21-14). Quem não é parte da nota só a recebe inteira se foi autorizado a isso (NT 2014.002): é o transportador
contratado, que pode autorizar o subcontratado ou o redespachado. Se ele é emitente de CT-e (448) e se quem o autorizou deixou
(831), quem sabe é o Ambiente Nacional.

O registro usa as peças de `app.core.retorno_de_evento`, como os outros eventos de quem recebe (`app.cte.evento_tomador`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import reconsulta
from app.core import auditoria, servicos_soap, xml_seguro
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.identificadores import cnpj_do_leiaute_numerico
from app.core.resiliencia import chave_sefaz, executar
from app.core.retorno_de_evento import (
    Duvida,
    RetornoSemProva,
    concluindo,
    detalhe_do_evento,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    transmitir,
)
from app.core.ufs import codigo_de
from app.cte.evento_registro import EventoRegistrado, pelo_circuito, resposta_do_evento
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido
from app.nfe import ator_interessado
from app.nfe.evento import (
    assinar_evento,
    exigir_retorno_do_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    proc_evento_valido,
    validar_env_evento,
    validar_env_evento_proprio,
)
from app.nfe.evento_proprio import NS, conferir_datas, ler_nota
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_LOTE_PROCESSADO, CSTAT_SUCESSO_PROPRIO
from app.nfe.manifestacao import montar_proc
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from notasbr.cadastros import mesma_raiz

TIPO = ator_interessado.ATOR_INTERESSADO
AUTOR_DESTINATARIO: Final = "2"
AUTOR_TRANSPORTADOR: Final = "3"
#: `modFrete` por conta do destinatário: contratado por ele (1) ou transporte próprio dele (4).
FRETE_DO_DESTINATARIO: Final = frozenset({"1", "4"})


@dataclass(frozen=True, slots=True)
class Autorizacao:
    """O que o pedido diz: quem passa a baixar o XML e se ele pode autorizar outros."""

    #: `CNPJ` ou `CPF`.
    tag: str
    documento: str
    tipo_de_autorizacao: str | None
    uf_autor: str | None


@dataclass(frozen=True, slots=True)
class _Desfecho:
    cstat: str
    motivo: str | None
    protocolo: str | None = None

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_SUCESSO_PROPRIO


def trava_do_evento(chave: str) -> str:
    """Quem grava o desfecho do evento, inclusive a reconsulta, passa por esta trava."""
    return f"evento-recebido:{chave}:{TIPO.codigo}"


def _autor(nota: etree._Element, documento: str) -> tuple[str, str | None]:
    """`tpAutor` de `documento` nesta nota e a UF que ela traz para ele."""
    papeis = {grupo: ator_interessado.documentos(nota, grupo) for grupo in ("emit", "dest")}
    if documento in papeis["dest"]:
        return AUTOR_DESTINATARIO, nota.findtext(f".//{{{NS}}}enderDest/{{{NS}}}UF")
    for grupo, regra, nome in (
        ("emit", "P13-10 (574)", "do emitente, que gera o evento em /v2/nfe/documentos"),
        ("dest", "2P21-10 (575)", "do destinatário, e não o estabelecimento dele"),
    ):
        if any(mesma_raiz(documento, parte) for parte in papeis[grupo]):
            raise TIPO.recusa(regra, f"quem recebeu esta NF-e é da mesma empresa {nome}")
    transporta = nota.find(f".//{{{NS}}}transporta")
    if transporta is not None and documento in ator_interessado.documentos(nota, "transporta"):
        return AUTOR_TRANSPORTADOR, transporta.findtext(f"{{{NS}}}UF")
    return AUTOR_TRANSPORTADOR, None


def _uf_do_autor(da_nota: str | None, informada: str | None) -> str:
    """`cOrgaoAutor` (P20): a UF de quem gera o evento."""
    if da_nota is None and informada is None:
        raise TIPO.recusa(
            "P20", "a nota não traz a UF de quem gera o evento: informe dados.ufAutor"
        )
    if None not in (da_nota, informada) and da_nota != informada:
        raise TIPO.recusa("P20", f"dados.ufAutor difere da UF que a nota traz ({da_nota})")
    return codigo_de(da_nota or informada or "")


def _conferir_autorizacao(tp_autor: str, permite: str | None) -> None:
    if tp_autor == AUTOR_DESTINATARIO and permite is None:
        raise TIPO.recusa("P26-10 (827)", "o destinatário informa dados.tpAutorizacao")
    if tp_autor == AUTOR_TRANSPORTADOR and permite is not None:
        raise TIPO.recusa("P26-20 (828)", "o transportador não informa dados.tpAutorizacao")


def _ler_desfecho(
    resposta: RespostaSefaz, *, assinado: bytes, chave: str, sequencia: int, tp_amb: str
) -> tuple[_Desfecho, bytes | None]:
    """O desfecho deste evento e, se registrado, o `procEventoNFe` que o prova. O resto é desfecho desconhecido."""
    try:
        lote = interpretar_retorno(resposta.elemento)
        if not lote.eventos and lote.cstat not in ("", CSTAT_LOTE_PROCESSADO):
            return _Desfecho(lote.cstat, lote.motivo), None
        [lido] = lote.eventos
        desfecho = _Desfecho(lido.cstat, lido.motivo, lido.protocolo)
        if not desfecho.registrado and lido.cstat not in CSTAT_JA_REGISTRADO:
            # Na recusa, chave, tipo e sequência são opcionais: os que vierem têm de ser os deste evento.
            if (
                not lido.cstat
                or lido.cstat in reconsulta.CSTAT_EVENTO_REGISTRADO
                or lido.tp_amb != tp_amb
                or (lido.chave or chave) != chave
                or (lido.tp_evento or TIPO.codigo) != TIPO.codigo
                or (lido.sequencia or str(sequencia)).lstrip("0") != str(sequencia)
            ):
                raise ValueError("a recusa não é deste evento")
            return desfecho, None
        exigir_retorno_do_evento(
            resposta.elemento,
            chave=chave,
            tipo=TIPO.codigo,
            sequencia=sequencia,
            tp_amb=tp_amb,
            com_protocolo=desfecho.registrado,
        )
        if not desfecho.registrado:
            return desfecho, None
        proc = montar_proc(assinado, resposta.elemento)
        if not proc_evento_valido(proc, tipo=TIPO.codigo):
            raise ValueError("procEventoNFe fora do leiaute")
        return desfecho, proc
    except (ErroDeCliente, ErroValidacaoNFe, ValueError) as exc:
        raise RetornoSemProva(
            detalhe=(
                "o retorno do Ambiente Nacional não prova o desfecho deste evento (chave, tipo, sequência, ambiente, "
                "protocolo ou leiaute). Repita o mesmo pedido"
            ),
            elemento=resposta.elemento,
        ) from exc


async def registrar(
    db: AsyncSession,
    linha: DocumentoRecebido,
    xml_completo: str,
    pedido: Autorizacao,
    *,
    ator: str,
    url: str,
    abrir_certificado: Callable[[], Awaitable[Any]],
    transporte: TransporteSOAP,
    agora: datetime,
    ao_reservar: Callable[[EventoRecebido], None],
) -> EventoRegistrado:
    """Registra o evento e grava a prova. O que já está registrado, ou em 573 de tentativa nossa, volta sem novo envio."""
    tenant_id, linha_id, chave, tp_amb = linha.tenant_id, linha.id, linha.chave, linha.ambiente
    nota = ler_nota(xml_completo)
    if linha.tipo_interessado == "CNPJ":
        cnpj_do_leiaute_numerico(linha.cnpj, leiaute=TIPO.leiaute)
    autor = linha.cnpj
    tp_autor, uf_da_nota = _autor(nota, autor)
    _conferir_autorizacao(tp_autor, pedido.tipo_de_autorizacao)
    orgao_autor = _uf_do_autor(uf_da_nota, pedido.uf_autor)

    def montar(sequencia: int) -> bytes:
        return montar_evento(
            TIPO.evento(
                chave=chave,
                cnpj=autor,
                orgao=TIPO.orgao or "",
                tp_amb=tp_amb,
                detalhe=ator_interessado.detalhe(
                    pedido.tag, pedido.documento, pedido.tipo_de_autorizacao
                ),
                sequencia=sequencia,
                quando=agora,
                tp_autor=tp_autor,
                orgao_autor=orgao_autor,
            )
        )

    trava = trava_do_evento(chave)

    async def retomar_trava() -> None:
        await travar(db, tenant_id, trava)

    await retomar_trava()
    gravados = list(
        await db.scalars(
            select(EventoRecebido)
            .where(
                EventoRecebido.documento_recebido_id == linha_id,
                EventoRecebido.tipo_evento == TIPO.codigo,
            )
            .order_by(EventoRecebido.sequencia)
            .execution_options(populate_existing=True)
        )
    )
    detalhe = detalhe_do_evento(montar(1))
    # O 573 de outra origem fica sem XML: só os nossos têm conteúdo a comparar.
    iguais = [item for item in gravados if detalhe_do_evento(item.xml_evento) == detalhe]
    feito = next(
        (item for item in iguais if item.proc_evento or item.cstat in CSTAT_JA_REGISTRADO), None
    )
    if feito is not None:
        return resposta_do_evento(feito, chave=chave, aceito=True, duplicado=True)

    if linha.situacao != "autorizada":
        raise TIPO.recusa(
            "2P12-22 (580)",
            f"a NF-e está {linha.situacao}",
            codigo=CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        )
    if (
        tp_autor == AUTOR_DESTINATARIO
        and nota.findtext(f".//{{{NS}}}modFrete") not in FRETE_DO_DESTINATARIO
    ):
        raise TIPO.recusa("2P21-14 (449)", "o frete desta NF-e não é por conta do destinatário")
    ator_interessado.conferir_autorizado(
        nota,
        pedido.tag,
        pedido.documento,
        eventos=[item.xml_evento for item in gravados if item.proc_evento],
    )
    conferir_datas(TIPO, nota, autorizada_em=linha.autorizado_em, agora=agora)

    registro = next((item for item in iguais if item.cstat is None), None)
    if registro is None:
        sequencia = 1 + max(
            (
                item.sequencia
                for item in gravados
                if item.cstat is None or item.cstat in CSTAT_SUCESSO_PROPRIO | CSTAT_JA_REGISTRADO
            ),
            default=0,
        )
        if sequencia > TIPO.max_sequencia:
            raise TIPO.recusa("P15-10 (594)", f"a NF-e já tem {TIPO.max_sequencia} eventos destes")
        registro = next((item for item in gravados if item.sequencia == sequencia), None)
    else:
        sequencia = registro.sequencia
        exigir_sem_reserva_vigente(registro)
    nova = registro is None
    # Tentativa anterior desta autorização, sem resposta: pode estar registrada, e sai o mesmo XML.
    duvida = Duvida(pode_estar_registrado(registro))
    recusada: dict[str, Any] | None = None
    if registro is None or not duvida.existe:
        assinado = assinar_evento(montar(sequencia), await abrir_certificado())
        if registro is None:
            registro = EventoRecebido(
                tenant_id=tenant_id,
                documento_recebido_id=linha_id,
                tipo_evento=TIPO.codigo,
                sequencia=sequencia,
            )
            db.add(registro)
        else:
            recusada = foto_do_desfecho(registro)
            registro.cstat = registro.motivo = None
        registro.xml_evento = assinado.decode("utf-8")
    else:
        assinado = (registro.xml_evento or "").encode("utf-8")
    envelope = montar_env_evento([assinado], id_lote=str(int(agora.timestamp())))
    validar_env_evento(envelope)
    validar_env_evento_proprio(envelope, tipo=TIPO.codigo)
    dono = reservar(registro)
    await db.flush()
    ao_reservar(registro)
    await db.commit()

    async def chamar() -> RespostaSefaz:
        return await ClienteSefaz(transporte).chamar(
            url=url, xml_fiscal=envelope, servico=servicos_soap.NFE_RECEPCAO_EVENTO
        )

    async def enviar() -> tuple[_Desfecho, bytes | None]:
        resposta = await pelo_circuito(
            executar,
            chave_sefaz(
                "AN", "recebidos-evento", ambiente=ambiente_fiscal(tp_amb), modelo=chave[20:22]
            ),
            "o Ambiente Nacional",
            chamar,
        )
        return _ler_desfecho(
            resposta, assinado=assinado, chave=chave, sequencia=sequencia, tp_amb=tp_amb
        )

    resultado, proc = await transmitir(
        db,
        registro,
        retomar_trava=retomar_trava,
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    duplicado = resultado.cstat in CSTAT_JA_REGISTRADO
    aceito = resultado.registrado or (duplicado and duvida.existe)
    # A recusa de uma repetição não diz se a tentativa anterior foi registrada: a linha segue pendente.
    em_duvida = duvida.existe and not aceito
    async with concluindo(db, registro, retomar_trava, dono):
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo if proc else None
            registro.proc_evento = proc.decode("utf-8") if proc else None
            if duplicado and not aceito:
                # A sequência é de evento de outro sistema: o conteúdo dele não é o deste pedido.
                registro.xml_evento = None
        await _auditar(
            db,
            ator=ator,
            tenant_id=tenant_id,
            chave=chave,
            sequencia=sequencia,
            cstat=resultado.cstat,
            aceito=aceito,
        )
        await db.commit()
    if duplicado and not aceito:
        raise ErroDeCliente(
            CodigoErro.EVENTO_SEQUENCIA_EM_USO,
            detalhe=(
                f"a sequência {sequencia} do evento {TIPO.codigo} já é de outro sistema: este pedido NÃO foi registrado. "
                "Repita, e ele sai na sequência seguinte"
            ),
        )
    resposta = resposta_do_evento(registro, chave=chave, aceito=aceito, duplicado=duplicado)
    if em_duvida:
        return replace(
            resposta, cstat=resultado.cstat, motivo=resultado.motivo, desfecho_pendente=True
        )
    return resposta


async def _auditar(
    db: AsyncSession,
    *,
    ator: str,
    tenant_id: uuid.UUID,
    chave: str,
    sequencia: int,
    cstat: str,
    aceito: bool,
) -> None:
    await auditoria.registrar(
        db,
        acao="nfe.evento_recebido",
        recurso_tipo="nfe",
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado=cstat,
        detalhe={
            "chave": chave,
            "tipo_evento": TIPO.codigo,
            "sequencia": sequencia,
            "cstat": cstat,
            "aceito": aceito,
        },
    )


def prova_na_consulta(
    situacao: reconsulta.SituacaoConsultada, evento: EventoRecebido
) -> etree._Element | None:
    """O `procEventoNFe` deste evento na consulta da nota: mesma sequência e mesmo conteúdo, com protocolo."""
    achado = next(
        (
            item
            for item in situacao.eventos
            if item.com_prova
            and (item.tp_evento, item.sequencia) == (evento.tipo_evento, evento.sequencia)
            and detalhe_do_evento(item.xml_evento) == detalhe_do_evento(evento.xml_evento)
        ),
        None,
    )
    if achado is None:
        return None
    retorno = xml_seguro.ler_xml_externo(achado.xml_retorno.encode("utf-8"))
    proc = montar_proc(achado.xml_evento.encode("utf-8"), retorno)
    return xml_seguro.ler_xml_externo(proc) if proc_evento_valido(proc, tipo=TIPO.codigo) else None


__all__ = ["TIPO", "Autorizacao", "prova_na_consulta", "registrar", "trava_do_evento"]
