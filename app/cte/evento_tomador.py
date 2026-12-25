"""Eventos do tomador sobre CT-e e CT-e OS recebidos: prestação em desacordo (610110) e seu cancelamento (610111).

O evento é do **tomador**, não do emitente: o documento que ele conhece é o que chegou pela distribuição DF-e
(`documentos_recebidos`), e não o `fiscal_documents` que este motor grava ao emitir. Por isso o registro mora em
tabela própria (`eventos_recebido`, migration 0070), como a manifestação do destinatário da NF-e. O que vale para
o registro (intenção antes do envio, prova `procEventoCTe` conferida, repetição sem reenviar, retomada de queda,
SOAP Fault) é o comum de `app.cte.evento_registro`.

Fontes (MOC CT-e 4.00 Visão Geral, lidas pelas coordenadas do texto no PDF, porque a extração linear embaralha as
colunas):

- **Autor** (§6.5 e §6.6): o tomador do serviço do CT-e. A mensagem é assinada com certificado de CNPJ base do
  tomador, ou o da SVRS para tomador pessoa física identificado no gov.br. N19 (§5.1.5): "Autor do evento
  prestação do serviço em desacordo deve ser o tomador do serviço do CTe" (755). Tomador pessoa física não passa
  por aqui: é pelo portal da SVRS.
- **Órgão receptor**: a tabela §3.7.1 (p. 28) traz, nas linhas do 610110 e do 610111, `6-Tomador`, "1=via WS Evento
  ou Portal da" e `SVRS` na coluna "Tipo de Meio Informação" (o `SVRS` está em x=439, a mesma coluna de "1=via WS
  Evento", e não em x=591, a do "Local Evento") e `SEFAZ Autoriz.` na coluna "Local Evento" (x=591), igual às
  linhas dos eventos do emitente. Ou seja: o serviço web é o da SEFAZ autorizadora, o `SVRS` é o portal. O §5.1.4
  (grupo D) manda "Detectar UF pela UF da chave de acesso" e o campo `cOrgao` é o "código de órgão de recepção do
  evento" (IP05), a UF da chave, como nos demais eventos (N02: "órgão de recepção do evento diverge do
  solicitado"). A URL vem da tabela oficial de endpoints, por UF da chave.
- **Regras do evento** (§6.5.1 e §6.6.1): 636 (sequência até 20), 205 (denegado), 218 (cancelado), 664 (CT-e
  substituído: não conferido, depende da base), **787** (data do evento a mais de 45 dias da autorização do
  CT-e, só no 610110) e **866** (protocolo do desacordo a cancelar existe e está ativo, só no 610111).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria, xml_seguro
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar
from app.core.retorno_de_evento import (
    Duvida,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    sem_os_de_outra_origem,
    transmitir,
)
from app.core.transmissao import exigir_producao_habilitada, modelo_do_codigo
from app.core.ufs import sigla_de
from app.cte import NS
from app.cte import evento as construtor
from app.cte import eventos_prestacao as ev
from app.cte.evento import ErroEventoCTe
from app.cte.evento_prestacao import protocolos_cancelados, registrados
from app.cte.evento_registro import (
    EventoRegistrado,
    PerfilEvento,
    enviar_evento,
    ja_registrado,
    ler_desfecho,
    proxima_sequencia,
    resposta_do_evento,
    url_evento,
)
from app.cte.evento_retorno import CSTAT_DUPLICADO, ResultadoEventoCTe
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

#: Prazo do desacordo: "data de autorização há mais de 45 dias" é rejeição 787 (§6.5.1 O05).
PRAZO_DESACORDO = timedelta(days=45)
#: `ide/toma3/toma`: 0 remetente, 1 expedidor, 2 recebedor, 3 destinatário.
GRUPO_DO_TOMADOR = {"0": "rem", "1": "exped", "2": "receb", "3": "dest"}

PERFIL_CTE = PerfilEvento(
    tipo_documento="cte",
    modelo="57",
    rotulo="CT-e",
    acao_auditoria="cte.evento_tomador",
    circuito="cte-evento",
    status_autorizado=frozenset(),
)
PERFIL_CTEOS = PerfilEvento(
    tipo_documento="cteos",
    modelo="67",
    rotulo="CT-e OS",
    acao_auditoria="cteos.evento_tomador",
    circuito="cteos-evento",
    status_autorizado=frozenset(),
)


@dataclass(frozen=True, slots=True)
class Desacordo:
    observacao: str


@dataclass(frozen=True, slots=True)
class CancelamentoDesacordo:
    protocolo_desacordo: str


Pedido = Desacordo | CancelamentoDesacordo


def _tipo(pedido: Pedido) -> str:
    return ev.TIPO_DESACORDO if isinstance(pedido, Desacordo) else ev.TIPO_CANCELAMENTO_DESACORDO


def _montar(pedido: Pedido, *, chave: str, cnpj: str, ambiente: str, n_seq: int) -> bytes:
    if isinstance(pedido, Desacordo):
        return ev.montar_desacordo(
            chave=chave,
            cnpj_tomador=cnpj,
            observacao=pedido.observacao,
            ambiente=ambiente,
            n_seq=n_seq,
        )
    return ev.montar_cancelamento_desacordo(
        chave=chave,
        cnpj_tomador=cnpj,
        protocolo_desacordo=pedido.protocolo_desacordo,
        ambiente=ambiente,
        n_seq=n_seq,
    )


async def documento_recebido(
    db: AsyncSession,
    *,
    rotulo: str,
    modelo: str,
    tenant_id: uuid.UUID,
    chave: str,
    ambiente: str | None,
    interessado: str | None = None,
) -> DocumentoRecebido:
    """Linha de `documentos_recebidos` do tenant para a chave, com XML completo; senão, recusa com código próprio."""
    consulta = select(DocumentoRecebido).where(
        DocumentoRecebido.tenant_id == tenant_id,
        DocumentoRecebido.modelo == modelo,
        DocumentoRecebido.chave == chave,
    )
    if ambiente is not None:
        consulta = consulta.where(DocumentoRecebido.ambiente == tp_amb(ambiente))
    if interessado is not None:
        consulta = consulta.where(DocumentoRecebido.cnpj == interessado)
    linhas = list((await db.execute(consulta)).scalars().all())
    if not linhas:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_RECEBIDO_NAO_ENCONTRADO,
            detalhe=f"{rotulo} {chave} não consta entre os documentos recebidos deste tenant",
        )
    if len(linhas) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o {rotulo} {chave} foi recebido em mais de um escopo (interessado ou ambiente): "
                "informe o `ambiente` do documento"
            ),
        )
    linha = linhas[0]
    if linha.tipo != "completo" or not linha.xml_completo:
        raise ErroDeCliente(
            CodigoErro.RECEBIDO_SEM_XML_COMPLETO,
            detalhe=f"só o resumo do {rotulo} {chave} chegou: sem o XML não há como identificar o autor do evento",
        )
    return linha


def _exigir_vivo(linha: DocumentoRecebido, *, perfil: PerfilEvento) -> None:
    """205, 218 e a falta de protocolo (§6.5.1 e §6.6.1) conferidos pela situação gravada do documento recebido."""
    problema = {
        "denegada": ("205", "denegado"),
        "cancelada": ("218", "cancelado"),
    }.get(linha.situacao) or (
        None if linha.protocolo else ("222", "sem protocolo de autorização gravado")
    )
    if problema is not None:
        regra, motivo = problema
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o {perfil.rotulo} está {motivo} (rejeição {regra}): o autorizador recusa o evento do "
                "tomador; nada foi enviado"
            ),
        )


def _cnpj_do_tomador(raiz: etree._Element, *, perfil: PerfilEvento) -> str:
    """CNPJ do tomador, lido do XML do documento recebido (nunca do corpo do pedido)."""
    inf = f"{{{NS}}}infCte"

    def ler(caminho: str) -> tuple[str, str]:
        pai = raiz.find(f".//{inf}/" + "/".join(f"{{{NS}}}{parte}" for parte in caminho.split("/")))
        if pai is None:
            return "", ""
        return (
            (pai.findtext(f"{{{NS}}}CNPJ") or "").strip(),
            (pai.findtext(f"{{{NS}}}CPF") or "").strip(),
        )

    if raiz.find(f".//{inf}/{{{NS}}}toma") is not None:
        # CT-e OS e CT-e Simplificado: o tomador tem grupo próprio no `infCte`.
        cnpj, cpf = ler("toma")
    else:
        papel = (raiz.findtext(f".//{inf}/{{{NS}}}ide/{{{NS}}}toma3/{{{NS}}}toma") or "").strip()
        grupo = GRUPO_DO_TOMADOR.get(papel)
        cnpj, cpf = ler(grupo) if grupo else ler("ide/toma4")
    if not cnpj:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o tomador do {perfil.rotulo} é "
                f"{'pessoa física (CPF)' if cpf else 'desconhecido neste XML'}: o evento dele é assinado pela "
                "SVRS com login gov.br, pelo portal (MOC CT-e 4.00 §6.5); este motor só transmite pelo serviço "
                "web com certificado de CNPJ; nada foi enviado"
            ),
        )
    return cnpj


def _exigir_certificado_do_tomador(certificado, cnpj_tomador: str, *, perfil: PerfilEvento) -> None:
    do_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    if not mesma_raiz(do_certificado, cnpj_tomador):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"o evento do tomador do {perfil.rotulo} é assinado com certificado do CNPJ base do tomador "
                f"(MOC CT-e 4.00 §6.5 e §6.6; N19, rejeição 755): certificado {do_certificado or 'sem CNPJ'}, "
                f"tomador {cnpj_tomador}"
            ),
        )


def _exigir_prazo(linha: DocumentoRecebido, *, agora: datetime, perfil: PerfilEvento) -> None:
    """787 (§6.5.1 O05): o desacordo vai até 45 dias da autorização do CT-e."""
    if linha.autorizado_em is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o {perfil.rotulo} recebido não traz a data de autorização: o prazo de 45 dias do desacordo "
                "(rejeição 787) não pode ser conferido; nada foi enviado"
            ),
        )
    if agora - linha.autorizado_em > PRAZO_DESACORDO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_FORA_DO_PRAZO,
            detalhe=(
                "rejeição 787: a data do evento de prestação em desacordo deve ocorrer em até 45 dias da "
                f"autorização do {perfil.rotulo} (autorizado em {linha.autorizado_em.isoformat()}); nada foi enviado"
            ),
        )


def _exigir_desacordo_ativo(anteriores: list[EventoRecebido], protocolo: str) -> None:
    """866 (§6.6.1 O03): o protocolo a cancelar é de desacordo registrado deste CT-e e ainda não cancelado."""
    anulados = protocolos_cancelados(anteriores, ev.TIPO_CANCELAMENTO_DESACORDO, "nProtEvPrestDes")
    ativos = {
        item.protocolo_evento
        for item in registrados(anteriores, ev.TIPO_DESACORDO)
        if item.protocolo_evento not in anulados
    }
    if protocolo not in ativos:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"rejeição 866: o protocolo {protocolo} não é de desacordo registrado e ativo deste CT-e "
                "(MOC CT-e 4.00 §6.6.1 O03); nada foi enviado"
            ),
        )


def trava_do_evento(perfil: PerfilEvento, chave: str, tipo: str) -> str:
    """Quem grava o desfecho do evento, inclusive a reconsulta, passa por esta trava."""
    return f"evento-tomador:{perfil.tipo_documento}:{chave}:{tipo}"


async def registrar(
    db: AsyncSession,
    *,
    perfil: PerfilEvento,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ambiente: str | None = None,
    interessado: str | None = None,
    ao_reservar: Callable[[EventoRecebido], None] | None = None,
) -> EventoRegistrado:
    """Registra o evento do tomador e persiste a prova (evento assinado e `procEventoCTe`).

    `ao_reservar` recebe a linha da intenção na transação que a confirma, antes da rede.
    """
    tipo = _tipo(pedido)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    linha = await documento_recebido(
        db,
        rotulo=perfil.rotulo,
        modelo="cte",
        tenant_id=tenant_id,
        chave=chave,
        ambiente=ambiente,
        interessado=interessado,
    )
    linha_id = linha.id
    ambiente_documento = ambiente_fiscal(linha.ambiente)
    tp_amb_evento = tp_amb(ambiente_documento)
    try:
        raiz = xml_seguro.ler_xml_externo((linha.xml_completo or "").encode("utf-8"))
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd) as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"o XML recebido gravado não é legível ({exc}): não é possível identificar o autor",
        ) from exc
    cnpj = _cnpj_do_tomador(raiz, perfil=perfil)

    def montar(n_seq: int) -> bytes:
        try:
            return _montar(pedido, chave=chave, cnpj=cnpj, ambiente=tp_amb_evento, n_seq=n_seq)
        except ErroEventoCTe as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    _exigir_vivo(linha, perfil=perfil)
    trava = trava_do_evento(perfil, chave, tipo)
    await travar(db, tenant_id, trava)
    todos = list(
        (
            await db.execute(
                select(EventoRecebido)
                .where(EventoRecebido.documento_recebido_id == linha_id)
                .order_by(EventoRecebido.tipo_evento, EventoRecebido.sequencia)
            )
        )
        .scalars()
        .all()
    )
    do_tipo = [item for item in todos if item.tipo_evento == tipo]
    detalhe = construtor.detalhe_canonico(montar(1))
    revogados = (
        protocolos_cancelados(todos, ev.TIPO_CANCELAMENTO_DESACORDO, "nProtEvPrestDes")
        if isinstance(pedido, Desacordo)
        else frozenset()
    )
    proprios = await sem_os_de_outra_origem(db, do_tipo, chave=chave)
    gravado = ja_registrado(tipo, proprios, detalhe, revogados=revogados)
    if gravado is None:
        # 631 de tentativa nossa: o evento está no autorizador, sem a prova. Enviar de novo o registraria outra vez.
        gravado = next(
            (
                item
                for item in proprios
                if item.cstat in CSTAT_DUPLICADO
                and item.xml_evento
                and construtor.detalhe_canonico(item.xml_evento) == detalhe
            ),
            None,
        )
    if gravado is not None:
        return resposta_do_evento(gravado, chave=chave, aceito=True, duplicado=True)
    # Produção (E9) depois da repetição, que só devolve o gravado, e antes do certificado e da rede.
    exigir_producao_habilitada(
        tenant, modelo=modelo_do_codigo(perfil.modelo), ambiente=ambiente_documento
    )
    if isinstance(pedido, Desacordo):
        _exigir_prazo(linha, agora=datetime.now(UTC), perfil=perfil)
    else:
        _exigir_desacordo_ativo(todos, pedido.protocolo_desacordo)

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo tomador",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    _exigir_certificado_do_tomador(certificado, cnpj, perfil=perfil)

    sequencia, repetida = proxima_sequencia(
        perfil=perfil, tipo=tipo, anteriores=do_tipo, detalhe=detalhe
    )
    assinado = construtor.assinar(montar(sequencia), certificado)

    # Autorizador: a UF da chave (MOC §5.1.4, grupo D); só o cancelamento do emitente tem rota para a SVC.
    uf = sigla_de(chave[:2])
    url = await url_evento(db, perfil=perfil, uf=uf, ambiente=ambiente_documento)

    registro = next((item for item in do_tipo if item.sequencia == sequencia), None)
    exigir_sem_reserva_vigente(registro)
    nova = registro is None
    # Tentativa anterior nossa nesta sequência, sem resposta: pode estar registrada.
    duvida = Duvida(pode_estar_registrado(registro))
    recusada: dict[str, Any] | None = None
    if registro is None:
        registro = EventoRecebido(
            tenant_id=tenant_id,
            documento_recebido_id=linha_id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
    elif not duvida.existe:
        recusada = foto_do_desfecho(registro)
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
    dono = reservar(registro)
    if ao_reservar is not None:
        await db.flush()
        ao_reservar(registro)
    await db.commit()

    # Sem trava durante a rede: a tentativa fica reservada e a trava volta depois, com a linha relida.
    async def enviar() -> tuple[ResultadoEventoCTe, bytes | None]:
        resposta = await enviar_evento(
            transporte=transporte,
            executar=executar,
            circuito=chave_sefaz(
                uf, perfil.circuito, ambiente=ambiente_documento, modelo=perfil.modelo
            ),
            autorizador=uf,
            url=url,
            assinado=assinado,
        )
        return ler_desfecho(
            resposta,
            assinado=assinado,
            ambiente=tp_amb_evento,
            chave=chave,
            tipo=tipo,
            sequencia=sequencia,
        )

    resultado, proc = await transmitir(
        db,
        registro,
        retomar_trava=lambda: travar(db, tenant_id, trava),
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    async with concluindo(db, registro, lambda: travar(db, tenant_id, trava), dono):
        registrado, duplicado = resultado.registrado, resultado.duplicado
        aceito = registrado or (duplicado and (duvida.existe or repetida is not None))
        # A recusa de uma nova tentativa não diz se a anterior, sem resposta, foi registrada: a linha segue pendente.
        em_duvida = duvida.existe and not aceito
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = proc.decode("utf-8") if proc is not None else None
        if registrado:
            registro.xml_evento = assinado.decode("utf-8")
        elif duplicado and not aceito:
            # O evento desta sequência é de outra origem: o conteúdo dele não é o que este pedido enviou.
            registro.xml_evento = None

        await auditoria.registrar(
            db,
            acao=perfil.acao_auditoria,
            recurso_tipo=perfil.tipo_documento,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": tipo,
                "sequencia": sequencia,
                "cstat": resultado.cstat,
                "aceito": aceito,
            },
        )
        await db.commit()

    if duplicado and not aceito:
        raise ErroDeCliente(
            CodigoErro.EVENTO_SEQUENCIA_EM_USO,
            detalhe=(
                f"o autorizador acusou duplicidade na sequência {sequencia} do evento {tipo}, e não há "
                "tentativa pendente deste sistema com o mesmo conteúdo: o evento deste pedido NÃO foi "
                "registrado; o próximo pedido sai na sequência seguinte"
            ),
        )
    resposta = resposta_do_evento(registro, chave=chave, aceito=aceito, duplicado=duplicado)
    if em_duvida:
        return replace(
            resposta, cstat=resultado.cstat, motivo=resultado.motivo, desfecho_pendente=True
        )
    return resposta


__all__ = [
    "PERFIL_CTE",
    "PERFIL_CTEOS",
    "PRAZO_DESACORDO",
    "CancelamentoDesacordo",
    "Desacordo",
    "documento_recebido",
    "registrar",
    "trava_do_evento",
]
