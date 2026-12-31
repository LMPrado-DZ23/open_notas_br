"""`/v2/<documento>/documentos` — o fluxo do contrato v2 dos DF-e do núcleo comum (ONB-003, ONB-190/191).

As rotas de cada documento (`app.api.v2.nfcom`, `app.api.v2.nfag`, `app.api.v2.nfgas`) declaram o corpo e a
resposta (o que vai ao OpenAPI) e delegam aqui; o comportamento é um só para os três, descrito pelo `Motor`:

- **ONB-010 a 013**: tributos e totais vêm prontos; o motor do documento confere e recusa, nunca corrige;
- **ONB-020/021**: idempotência por `referencia` com hash canônico do pedido; tentativa nova de pedido que terminou
  sem nota (`rejeitado`, `erro_envio`) usa outra referência com `substitui_referencia`;
- **ONB-022/023**: número do emissor, por identidade, modelo, série e ambiente; a tentativa nova reaproveita o
  número da rejeitada (§4.2.6 dos MOC: a rejeitada "podendo ser corrigida e novamente transmitida");
- **ONB-030 a 033**: `autorizado` só com prova completa — cStat 100/150, `nProt` de **16** dígitos (§7.4), a chave
  deste documento, `tpAmb` igual ao pedido e `dhRecbto`; sem prova, `situacao_incerta`;
- **ONB-040/041/052**: cancelamento 110111 idempotente por `idempotencia`, com o `procEvento*` por rota;
- **ONB-043/191/201**: contingência off-line (`tpEmis` 2, §11 dos MOC): o documento nasce `em_contingencia`, sem
  transmitir, e a regularização (worker ou `POST .../regularizar`) o transmite com a mesma chave;
- **ONB-050/051**: `*Proc` com `ETag`/`X-Sha256` (em contingência, o assinado) e documento auxiliar em PDF;
- **ONB-060**: aviso de webhook a cada mudança de estado, com a entrada e a saída da contingência;
- **ONB-070/074**: `simulacao` (autorizador em processo), `homologacao`, e `producao` recusada até a homologação
  real (habilitação do modelo e escopo `producao` conferidos antes).

Depois de cada chamada de rede, o documento fiscal e o registro do v2 são relidos **com trava**, nessa ordem, e
nenhuma resposta atrasada troca o estado com prova que outra requisição gravou.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Response
from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.documentos import (
    A_RECONSULTAR,
    DUPLICIDADE_DE_EVENTO,
    SUBSTITUIVEIS,
    DocumentoV2Out,
    EventoV2In,
    EventoV2Out,
    ProvaEventoOut,
    ProvaOut,
    avisar,
    avisar_registrado,
    buscar_registro,
    decidir_cancelamentos,
    desfazer_tentativa,
    emissao_pode_estar_ativa,
    emitido_offline,
    estado_com_prova,
    evento_cabe,
    evento_de_outro_pedido,
    evento_sem_desfecho,
    exigir_ambiente,
    fechado_por_outra_requisicao,
    fechar_cancelamento,
    linha_do_pedido,
    nao_consta_a_confirmar,
    pedido_anterior,
    reconferir_no_envio,
    refletir_cancelamento,
    registro_da_emissao,
    registro_obrigatorio,
    rotas_de_contingencia,
    travar_linhas,
    verificar_cota,
    xml_servido,
)
from app.cadastro.logos import logo_do_emitente
from app.certificates.cofre import ErroCertificado
from app.contingencia import servico as contingencia
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import prova as provas
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import hash_canonico
from app.contrato_v2.repeticao import exigir_inteiros
from app.contrato_v2.venda import (
    conferir_venda,
    outra_nota_da_venda,
    reconferir_antes_do_envio,
    travar_anterior,
)
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import LEITURA_SO_LE, CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.config import Settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.rejeicoes import com_orientacao
from app.core.retorno_de_evento import ligar_pedido, limite_da_ausencia, nada_saiu, registrar_pedido
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import situacao_do_documento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dfe_servicos import Perfil, evento, regime_cadastro, servico, vinculacao
from app.dfe_servicos.autorizacao import (
    CSTAT_AUTORIZADA,
    CSTAT_INCERTA,
    NUMERO_GUARDADO_NO_AUTORIZADOR,
)
from app.dfe_servicos.consulta import CSTAT_CANCELADA, CSTAT_NAO_CONSTA, Status, consultar_status
from app.dfe_servicos.simulador import SefazSimulada, url_simulador
from app.dfe_servicos.v1 import TP_EMIS_OFFLINE, EventoFiscoOut, eventos_fisco
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import avisos_do_xml
from notasbr.cadastros import normalizar_cnpj
from notasbr.chave import cnpj_da_chave

HTTP_200 = 200
_PARSER = provas.PARSER_SEGURO


@dataclass(frozen=True, slots=True)
class Motor:
    """O documento no v2: perfil, leiaute publicado, representação e as duas funções do pacote do documento."""

    perfil: Perfil
    modelo: ModeloV2
    leiaute: dict[str, str]
    #: `conferir(emitente, documento, dh_emissao=...)`: totais do motor; recusa o que diverge.
    conferir: Callable[..., Any]
    #: `gerar_documento(db, tenant=, emitente=, documento=, totais=, serie=, ambiente=, dh_emissao=,
    #: certificado=, numero=, contingencia=)`: reserva (ou usa) o número, gera, assina, valida e grava sem commit.
    gerar_documento: Callable[..., Awaitable[FiscalDocument]]
    #: O leiaute não traz o CRT: `conferir` recebe também o do cadastro fiscal, em `crt_cadastro` (NFAg e NFGás).
    crt_do_cadastro: bool = False


# ----------------------------------------------------------------------------------- prova


def extrair_prova(perfil: Perfil, xml_autorizado: str | None) -> dict[str, str | None]:
    """`infProt` do `*Proc`; campo ausente vira `None` (ONB-032)."""
    prova = provas.prova_vazia()
    if not xml_autorizado:
        return prova
    ns = perfil.ns
    inf = etree.fromstring(xml_autorizado.encode("utf-8"), _PARSER).find(f".//{{{ns}}}infProt")
    if inf is None:
        return prova
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", perfil.ch),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        prova[campo] = (inf.findtext(f"{{{ns}}}{tag}") or "").strip() or None
    return prova


def prova_completa(prova: dict[str, str | None], *, tp_amb: str, chave: str | None) -> bool:
    """ONB-031: cStat 100/150, `nProt` de 16 dígitos, a chave **deste** documento, `tpAmb` e `dhRecbto`."""
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(re.fullmatch(r"[0-9]{16}", prova["nProt"] or ""))
        and prova["chave"] == chave
        and prova["tpAmb"] == tp_amb
        and provas.instante(prova["dhRecbto"]) is not None
    )


def _tp(registro: DocumentoV2) -> str:
    return tp_amb_do_contrato_v2(registro.ambiente)


def estado(perfil: Perfil, documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Desfecho da transmissão no vocabulário da ONB-030 (a família não tem denegação nem lote em processamento).

    Com prova completa, o documento cancelado (`cancelado_em`, gravado só com o `procEvento*` do cancelamento) é
    `cancelado`: o protocolo de autorização que ele guarda não o faz autorizado. O 101 da consulta sem esse evento
    deixa a situação incerta.
    """
    if documento.xml_autorizado:
        prova = extrair_prova(perfil, documento.xml_autorizado)
        return estado_com_prova(
            cancelada=documento.cancelado_em is not None,
            prova_ok=prova_completa(prova, tp_amb=_tp(registro), chave=documento.chave)
            and not servico.encerrado_sem_prova(documento),
        )
    if documento.codigo_status in CSTAT_INCERTA | {servico.SEM_CONFIRMACAO}:
        return "situacao_incerta"
    return "rejeitado"


async def documento_do_registro(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    if registro.fiscal_document_id is None:
        return None
    return await db.get(FiscalDocument, registro.fiscal_document_id)


async def saida(
    db: AsyncSession,
    motor: Motor,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
) -> DocumentoV2Out:
    prova = extrair_prova(motor.perfil, documento.xml_autorizado if documento else None)
    return DocumentoV2Out(
        modelo=registro.modelo,
        referencia=registro.referencia,
        estado=registro.estado,
        ja_existia=ja_existia,
        ambiente=registro.ambiente,
        autoridade="simulador" if registro.ambiente == "simulacao" else "sefaz",
        numero=int(documento.numero) if documento and documento.numero else None,
        serie=int(documento.serie) if documento and documento.serie else None,
        chave=documento.chave if documento else None,
        prova=ProvaOut(**prova),
        rejeicao=com_orientacao(motor.perfil.modelo, registro.rejeicao),
        contingencia=contingencia_v2.bloco(await contingencia_v2.linha_de(db, registro)),
        leiaute=motor.leiaute,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        sequencia_aviso=registro.sequencia_aviso,
        avisos=avisos_do_xml(documento.xml_assinado if documento else None),
    )


async def _fechado(
    perfil: Perfil, db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument
) -> bool:
    """Depois da rede: relê o documento fiscal e o registro com trava (nessa ordem) e diz se outra requisição
    já gravou estado com prova (autorizado ou cancelado), que nenhuma resposta atrasada troca."""
    await servico.reler(perfil, db, documento)
    return await fechado_por_outra_requisicao(db, registro)


def _simulacao(registro: DocumentoV2) -> bool:
    return registro.ambiente == "simulacao"


async def _url(
    perfil: Perfil, db: AsyncSession, registro: DocumentoV2, uf: str, servico_sefaz: ServicoSefaz
) -> str:
    if _simulacao(registro):
        return url_simulador(perfil)
    return await servico.url_servico(
        perfil, db, uf=uf, ambiente=_tp(registro), servico=servico_sefaz
    )


def _circuito(perfil: Perfil, registro: DocumentoV2, uf: str) -> str:
    # A simulação não abre (nem fecha) o circuito do autorizador real da UF.
    if _simulacao(registro):
        return f"simulador:{perfil.slug}"
    return servico.circuito(perfil, uf, ambiente=registro.ambiente)


def _transporte(perfil: Perfil, registro: DocumentoV2, real: TransporteSOAP, cenario: str):
    return SefazSimulada(perfil, cenario) if _simulacao(registro) else real


# ----------------------------------------------------------------------------------- emissão


async def _numero_reaproveitado(
    motor: Motor, db: AsyncSession, tenant: Tenant, pedido: Any
) -> int | None:
    """ONB-021/022: confere a tentativa anterior e devolve o número dela, se ainda puder ser usado."""
    if pedido.substitui_referencia is None:
        return None
    # A venda e a anterior, na ordem única (`app.contrato_v2.venda`): duas substitutas da mesma venda não se cruzam.
    raiz = await travar_anterior(db, tenant, motor.modelo, pedido.substitui_referencia)
    anterior = await buscar_registro(db, tenant, motor.modelo, pedido.substitui_referencia)
    if anterior is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"substitui_referencia {pedido.substitui_referencia} não existe",
        )
    if anterior.estado not in SUBSTITUIVEIS:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=f"a referência anterior está em {anterior.estado}",
        )
    # Uma venda, uma nota: a cadeia inteira, não só a anterior direta.
    await conferir_venda(db, tenant, motor.modelo, raiz, ambiente=pedido.ambiente)
    documento = await documento_do_registro(db, anterior)
    await contingencia_v2.linha_da_anterior(db, tenant.id, documento, tp_emis=pedido.tpEmis)
    ja_reaproveitado = await db.scalar(
        select(DocumentoV2.id).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(motor.modelo),
            DocumentoV2.substitui_referencia == anterior.referencia,
        )
    )
    # Rejeição não consome o número no autorizador (§4.2.6); o mesmo emitente (a numeração é por CNPJ: o número de
    # outra filial sairia de novo na sequência desta), a mesma série e o mesmo ambiente. Número que o autorizador
    # guardou (cancelada, substituída ou em duplicidade na base dele) não volta: a tentativa nova ganha outro.
    if (
        documento is None
        or ja_reaproveitado is not None
        or documento.protocolo
        or documento.codigo_status in NUMERO_GUARDADO_NO_AUTORIZADOR
        or cnpj_da_chave(documento.chave) != pedido.emitente.CNPJ
        or documento.serie != str(pedido.serie)
        or anterior.ambiente != pedido.ambiente
        or not contingencia_v2.numero_volta(documento, tp_emis=pedido.tpEmis)
    ):
        return None
    return int(documento.numero or 0) or None


async def emitir(
    motor: Motor,
    pedido: Any,
    response: Response,
    *,
    idempotency_key: str,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_real: TransporteSOAP,
    cota: EmissaoCota,
) -> DocumentoV2Out:
    perfil, modelo = motor.perfil, motor.modelo
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, modelo)
    exigir_escopo_de_transmissao(tenant)

    dados = pedido.model_dump(mode="json", exclude_none=True)
    hash_pedido = hash_canonico(contingencia_v2.sem_campos_de_contingencia(dados))
    await travar(db, tenant.id, f"v2:{modelo}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, modelo, pedido.referencia)
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        return await saida(
            db, motor, existente, await documento_do_registro(db, existente), ja_existia=True
        )
    exigir_inteiros(pedido)

    # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi` e a regra do `vTotDFe` (NT 2027.001).
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    contingencia_v2.conferir_entrada(pedido.dhCont, emissao=momento)
    offline = pedido.tpEmis == TP_EMIS_OFFLINE
    cadastro = await regime_cadastro.argumento(
        motor.crt_do_cadastro,
        db,
        tenant,
        pedido.emitente.CNPJ,
        ambiente_do_contrato_v2(pedido.ambiente),
        momento.date(),
    )
    totais = motor.conferir(pedido.emitente, pedido.documento, dh_emissao=momento, **cadastro)
    numero = await _numero_reaproveitado(motor, db, tenant, pedido)
    await verificar_cota(cota, tenant)
    certificado = await servico.certificado_do_emitente(perfil, db, tenant, pedido.emitente.CNPJ)
    registro = DocumentoV2(
        tenant_id=tenant.id,
        modelo=str(modelo),
        referencia=pedido.referencia,
        hash_pedido=hash_pedido,
        substitui_referencia=pedido.substitui_referencia,
        ambiente=pedido.ambiente,
        estado="recebido",
        calculo=dados["calculo"],
        sequencia_aviso=0,
    )
    uf = pedido.emitente.enderEmit.UF
    # Off-line, nada é transmitido agora: o autorizador pode nem estar no ar.
    url = "" if offline else await _url(perfil, db, registro, uf, perfil.ws_recepcao)
    db.add(registro)
    await db.flush()
    documento = await motor.gerar_documento(
        db,
        tenant=tenant,
        emitente=pedido.emitente,
        documento=pedido.documento,
        totais=totais,
        serie=pedido.serie,
        ambiente=ambiente_do_contrato_v2(pedido.ambiente),
        dh_emissao=momento,
        certificado=certificado,
        numero=numero,
        contingencia=(
            (pedido.dhCont.astimezone(FUSO_BRASILIA), pedido.xJust.strip()) if offline else None
        ),
    )
    registro.fiscal_document_id = documento.id
    if offline:
        contingencia.registrar(
            db,
            documento=documento,
            modelo=perfil.modelo,
            tp_emis=TP_EMIS_OFFLINE,
            uf=uf,
            ambiente=_tp(registro),
            emitido_em=momento,
            dh_cont=pedido.dhCont,
            justificativa=pedido.xJust.strip(),
        )
        # Off-line não há envio agora: a venda é conferida de novo, com os documentos travados, antes do commit que grava.
        await reconferir_antes_do_envio(db, tenant, registro)
        await emitido_offline(db, tenant, registro, documento)
        return await saida(db, motor, registro, documento)
    registro.estado = "processando"
    # Gravado antes do envio: um timeout vira `situacao_incerta` reconsultável, nunca "autorizado" sem prova.
    await db.commit()

    transporte = _transporte(
        perfil, registro, transporte_real, pedido.cenario_simulacao or "autorizar"
    )
    await reconferir_no_envio(db, tenant, registro, documento)
    try:
        await servico.transmitir(
            perfil,
            db,
            documento,
            transporte=transporte,
            url=url,
            circuito=_circuito(perfil, registro, uf),
        )
    except CircuitoAberto as exc:
        registro.estado = "erro_envio"
        await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=pedido.referencia,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        await servico.anotar_falha(
            perfil, db, documento, codigo=servico.SEM_CONFIRMACAO, mensagem=str(exc)
        )
        if not await fechado_por_outra_requisicao(db, registro):
            registro.estado = "situacao_incerta"
            await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=str(exc) or "o autorizador não respondeu depois do envio",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc

    fechado = await _fechado(perfil, db, registro, documento)
    if not fechado:
        registro.estado = estado(perfil, documento, registro)
        if registro.estado == "rejeitado":
            registro.rejeicao = {
                "cStat": documento.codigo_status,
                "xMotivo": documento.mensagem_status,
            }
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": pedido.referencia,
            "cstat": documento.codigo_status,
            "ambiente": pedido.ambiente,
            "modelo": str(modelo),
        },
    )
    if not fechado:
        await avisar(db, tenant, registro)
    await db.commit()
    return await saida(db, motor, registro, documento)


# ----------------------------------------------------------------------------------- consulta


async def consultar(
    motor: Motor, referencia: str, *, tenant: Tenant, db: AsyncSession
) -> DocumentoV2Out:
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    return await saida(db, motor, registro, await documento_do_registro(db, registro))


async def reconsultar(
    motor: Motor,
    referencia: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
) -> DocumentoV2Out:
    perfil, modelo = motor.perfil, motor.modelo
    await travar(db, tenant.id, f"v2:{modelo}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    if await rotas_de_contingencia().reconsultar(db, tenant, registro, transporte=transporte_real):
        return await saida(db, motor, registro, await documento_do_registro(db, registro))
    documento = await documento_do_registro(db, registro)
    # Autorizado também é consultado: a consulta traz o cancelamento com prova (ou o 101 sem ela) e os eventos de
    # marcação do Fisco (§3.6.2, ONB-191).
    a_decidir = A_RECONSULTAR | {"autorizado", "cancelamento_pendente"}
    if await evento_sem_desfecho(db, registro):
        # Evento sem desfecho (a vinculação) num documento já cancelado: a consulta traz a prova dele, ou mostra que
        # não está lá.
        a_decidir = a_decidir | {"cancelado"}
    if nao_consta_a_confirmar(registro):
        a_decidir = a_decidir | {"erro_envio"}
    if registro.estado not in a_decidir or documento is None:
        return await saida(db, motor, registro, documento)
    uf = servico.uf_do_documento(documento)
    url = await _url(perfil, db, registro, uf, perfil.ws_consulta)
    transporte = _transporte(perfil, registro, transporte_real, "autorizar")
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    tenant_id = tenant.id
    # A consulta só lê: a trava da referência sai antes da rede e volta, antes das linhas, para gravar.
    await db.commit()
    # Antes da pergunta: envio que começar deste instante em diante pode não estar na resposta.
    limite = await limite_da_ausencia(db)
    try:
        situacao = await servico.consultar(
            perfil,
            db,
            documento,
            transporte=transporte,
            url=url,
            ao_voltar=lambda: travar(db, tenant_id, f"v2:{modelo}:{referencia}"),
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou a consulta; o estado não muda.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault); nada foi gravado",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta válida: {exc}",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.consultar` já releu o documento com trava; agora o registro.
    fechado = await fechado_por_outra_requisicao(db, registro)
    anterior = registro.estado
    if anterior == "cancelado":
        # Só os eventos sem desfecho: o cancelamento já está provado, e o estado não muda.
        await decidir_cancelamentos(
            db,
            tenant,
            registro,
            documento,
            limite=limite,
            ausente=False,
            listados=(
                [(item.tipo, item.sequencia) for item in situacao.eventos]
                if situacao.cstat in CSTAT_AUTORIZADA | {CSTAT_CANCELADA}
                else None
            ),
        )
    elif documento.xml_autorizado and (
        not fechado or registro.estado in ("autorizado", "cancelamento_pendente")
    ):
        # O estado sai do documento relido com trava (`servico.consultar`), o que inclui o que a v1 gravou
        # enquanto esta esperava a rede. Estado `cancelado` gravado por outra requisição no registro, relido com
        # trava, não é trocado; o `autorizado` é recalculado (a consulta pode ter trazido o cancelamento com
        # prova, ou o 101 sem ela).
        registro.estado = estado(perfil, documento, registro)
        registro.rejeicao = None
        await decidir_cancelamentos(
            db,
            tenant,
            registro,
            documento,
            limite=limite,
            ausente=situacao.cstat in CSTAT_AUTORIZADA
            and all(item.tipo != evento.TIPO_CANCELAMENTO for item in situacao.eventos),
            listados=(
                [(item.tipo, item.sequencia) for item in situacao.eventos]
                if situacao.cstat in CSTAT_AUTORIZADA
                else None
            ),
        )
    elif not fechado and situacao.cstat == CSTAT_NAO_CONSTA and not emissao_ativa:
        # "Não consta" depois que a emissão terminou: nada chegou à autoridade; a tentativa pode ser substituída.
        registro.estado = "erro_envio"
        registro.rejeicao = {"cStat": situacao.cstat, "xMotivo": situacao.motivo}
    elif nao_consta_a_confirmar(registro) and situacao.cstat in CSTAT_AUTORIZADA | {
        CSTAT_CANCELADA
    }:
        # O "não consta" foi desmentido, mas a prova ainda não veio: a nota existe.
        registro.estado, registro.rejeicao = "situacao_incerta", None
    if registro.estado != anterior:
        await avisar(db, tenant, registro)
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.reconsultar",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={"chave": documento.chave, "cstat": situacao.cstat, "idempotency_key": referencia},
    )
    await db.commit()
    return await saida(db, motor, registro, documento)


async def listar_eventos_fisco(
    motor: Motor, referencia: str, *, tenant: Tenant, db: AsyncSession
) -> list[EventoFiscoOut]:
    """Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; §3.6.2 dos MOC)."""
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    documento = await documento_do_registro(db, registro)
    if documento is None:
        return []
    return eventos_fisco(motor.perfil, await servico.situacao_fiscal(motor.perfil, db, documento))


def resposta_xml(corpo: bytes) -> Response:
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo,
        media_type="application/xml",
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
    )


async def xml_documento(
    motor: Motor, referencia: str, *, tenant: Tenant, db: AsyncSession
) -> Response:
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    documento = await documento_do_registro(db, registro)
    return resposta_xml(xml_servido(registro, documento))


async def pdf_documento(
    motor: Motor,
    referencia: str,
    *,
    formato: str | None,
    if_none_match: str | None,
    tenant: Tenant,
    db: AsyncSession,
) -> Response:
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    documento = await documento_do_registro(db, registro)
    xml = (documento.xml_autorizado or documento.xml_assinado) if documento else None
    if documento is None or not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            motor.perfil.slug,
            xml.encode("utf-8"),
            formato=formato or motor.perfil.formato_pdf,
            simulacao=_simulacao(registro),
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    resumo = hashlib.sha256(pdf).hexdigest()
    cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
    if if_none_match == cabecalhos["ETag"]:
        return Response(status_code=304, headers=cabecalhos)
    return Response(content=pdf, media_type="application/pdf", headers=cabecalhos)


async def status_servico(
    motor: Motor,
    *,
    uf: str,
    ambiente: str,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_real: TransporteSOAP,
) -> Status:
    """Status do serviço (§4.4) no autorizador da UF, ou no simulador (107); só leitura, nada é gravado."""
    perfil = motor.perfil
    assert perfil.ws_status is not None  # só documento com o serviço de status tem a rota
    exigir_ambiente(ambiente, settings, tenant, motor.modelo)
    tp = tp_amb_do_contrato_v2(ambiente)
    transporte: TransporteSOAP
    if ambiente == "simulacao":
        url, transporte = url_simulador(perfil), SefazSimulada(perfil)
    else:
        url = await servico.url_servico(perfil, db, uf=uf, ambiente=tp, servico=perfil.ws_status)
        transporte = transporte_real
    try:
        return await consultar_status(perfil, transporte, url=url, tp_amb=tp)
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


# ----------------------------------------------------------------------------------- eventos


def _prova_evento(perfil: Perfil, proc: str | None) -> ProvaEventoOut:
    if not proc:
        return ProvaEventoOut()
    raiz = etree.fromstring(proc.encode("utf-8"), _PARSER)

    def campo(caminho: str) -> str | None:
        return (raiz.findtext(caminho) or "").strip() or None

    ns = perfil.ns
    retorno = f"{{{ns}}}{perfil.ret_evento}/{{{ns}}}infEvento/{{{ns}}}"
    pedido = f"{{{ns}}}{perfil.evento_raiz}/{{{ns}}}infEvento/{{{ns}}}"
    return ProvaEventoOut(
        cStat=campo(f"{retorno}cStat"),
        xMotivo=campo(f"{retorno}xMotivo"),
        nProt=campo(f"{retorno}nProt"),
        tpEvento=campo(f"{pedido}tpEvento"),
        nSeqEvento=campo(f"{pedido}nSeqEvento"),
        dhRegEvento=campo(f"{retorno}dhRegEvento"),
    )


async def _saida_evento(
    perfil: Perfil, db: AsyncSession, item: EventoV2, *, ja_existia: bool
) -> EventoV2Out:
    registrado = await linha_do_pedido(db, item)
    return EventoV2Out(
        tipo=item.tipo,
        idempotencia=item.idempotencia,
        estado=item.estado,
        ja_existia=ja_existia,
        sequencia=registrado.sequencia if registrado else None,
        prova_evento=_prova_evento(perfil, registrado.proc_evento if registrado else None),
        rejeicao=com_orientacao(perfil.modelo, item.rejeicao),
    )


def _justificativa(perfil: Perfil, dados: dict[str, str]) -> str:
    texto = (dados.get("justificativa") or "").strip()
    if not evento.MIN_JUSTIFICATIVA <= len(texto) <= evento.MAX_JUSTIFICATIVA:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"`dados.justificativa` precisa ter {evento.MIN_JUSTIFICATIVA} a "
                f"{evento.MAX_JUSTIFICATIVA} caracteres (xJust, {perfil.moc} §6.1)"
            ),
            detalhes=[{"campo": "dados.justificativa", "recebido": len(texto)}],
        )
    return texto


#: `dados` aceitos por evento do emitente (o que sobra é recusado, nada é ignorado em silêncio).
DADOS_EVENTO: dict[str, frozenset[str]] = {
    evento.TIPO_CANCELAMENTO: frozenset({"justificativa"}),
    evento.TIPO_VINCULACAO: frozenset(
        {"nPag", "idTransacao", "tpMeioPgto", "CNPJReceb", "CNPJBasePSP"}
    ),
    evento.TIPO_CANCELAMENTO_VINCULACAO: frozenset({"idempotencia_vinculacao"}),
}


def _conferir_dados(codigo: str, dados: dict[str, str]) -> None:
    aceitos = DADOS_EVENTO[codigo]
    sobra = sorted(set(dados) - aceitos)
    if sobra:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do evento {codigo} não aceita {sobra} (aceita {sorted(aceitos)})",
        )
    if codigo == evento.TIPO_CANCELAMENTO:
        return
    faltam = sorted(aceitos - {"nPag"} - set(dados))
    if faltam:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"`dados` do evento {codigo} sem {faltam}"
        )
    if codigo == evento.TIPO_VINCULACAO:
        # L11 (rejeição 1001) antes de tudo: o pedido recusado não deixa evento na linha do tempo.
        vinculacao.conferir_pagamentos([_pagamento(dados)])


def _pagamento(dados: dict[str, str]) -> evento.Pagamento:
    """O `pgto` da vinculação pelo v2 (1-1 no `evVincPgto`, NT 2026.001 §3)."""
    n_pag = dados.get("nPag", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,2}", n_pag) or int(n_pag) > evento.NPAG_MAXIMO:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados.nPag` vai de 1 a {evento.NPAG_MAXIMO} (TPagamentoRTC, NT 2026.001 v1.01 §3)",
        )
    for campo, forma in evento.CAMPOS_DO_PAGAMENTO.items():
        if not re.fullmatch(forma, dados[campo]):
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"`dados.{campo}` fora do leiaute (TPagamentoRTC, NT 2026.001 v1.01 §3): {forma}",
                detalhes=[{"campo": f"dados.{campo}", "esperado": forma}],
            )
    return evento.Pagamento(
        nPag=int(n_pag),
        idTransacao=dados["idTransacao"],
        tpMeioPgto=dados["tpMeioPgto"],
        CNPJReceb=normalizar_cnpj(dados["CNPJReceb"]),
        CNPJBasePSP=dados["CNPJBasePSP"],
    )


async def _protocolo_da_vinculacao(
    perfil: Perfil, db: AsyncSession, registro: DocumentoV2, idempotencia: str
) -> str:
    """`nProtVincPgto`: o protocolo da vinculação **registrada** pedida com esta idempotência (Q05)."""
    vinculacao = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id,
            EventoV2.tipo == "vinculacao_pagamento",
            EventoV2.idempotencia == idempotencia,
        )
    )
    gravado = (
        await db.get(NfeEvento, vinculacao.nfe_evento_id)
        if vinculacao is not None and vinculacao.nfe_evento_id
        else None
    )
    if gravado is None or gravado.proc_evento is None or not gravado.protocolo_evento:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"não há vinculação de pagamento registrada com a idempotência {idempotencia} nesta "
                f"{perfil.rotulo} (Q05)"
            ),
        )
    return gravado.protocolo_evento


async def pedir_evento(
    motor: Motor,
    referencia: str,
    pedido: EventoV2In,
    response: Response,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
) -> EventoV2Out:
    perfil, modelo = motor.perfil, motor.modelo
    exigir_escopo_de_transmissao(tenant)
    definicao = MODELOS[modelo].evento(pedido.tipo)
    if definicao is None or definicao.codigo not in DADOS_EVENTO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"a {perfil.rotulo} não tem o evento {pedido.tipo!r} do emitente ({perfil.moc} §3.6.1)",
        )
    codigo = definicao.codigo
    _conferir_dados(codigo, pedido.dados)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    # Hoje o /v2 não emite em produção (ONB-106); no dia em que emitir, o evento passa pela mesma trava (E9).
    exigir_producao_habilitada(
        tenant, modelo=perfil.slug, ambiente=ambiente_do_contrato_v2(registro.ambiente)
    )
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2ev:{registro.id}:{pedido.idempotencia}")
    item = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == pedido.idempotencia
        )
    )
    anterior = pedido_anterior(item)
    #: Nenhuma transmissão anterior pode ter registrado o evento: é a primeira, ou a consulta provou que ele não está lá.
    primeira = item is None or item.estado == "nao_registrado"
    if item is not None:
        if item.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=item.hash_pedido,
                hash_recebido=hash_pedido,
            )
        if item.estado not in ("situacao_incerta", "nao_registrado"):
            response.status_code = HTTP_200
            return await _saida_evento(perfil, db, item, ja_existia=True)
        # Sem desfecho: o mesmo pedido reenvia a mesma intenção, ou consulta depois de um 631.
    if primeira and not evento_cabe(registro.estado, pedido.tipo):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede {perfil.rotulo} autorizada; estado atual: {registro.estado}",
        )
    justificativa = (
        _justificativa(perfil, pedido.dados) if codigo == evento.TIPO_CANCELAMENTO else ""
    )
    pagamento = _pagamento(pedido.dados) if codigo == evento.TIPO_VINCULACAO else None
    protocolo_vinculacao = (
        await _protocolo_da_vinculacao(
            perfil, db, registro, pedido.dados["idempotencia_vinculacao"]
        )
        if codigo == evento.TIPO_CANCELAMENTO_VINCULACAO
        else ""
    )
    if primeira and codigo == evento.TIPO_CANCELAMENTO:
        # Antes de gravar o pedido: a recusa conferível aqui (L06 a L09) não deixa evento incerto na linha do tempo.
        documento_fiscal = await documento_do_registro(db, registro)
        assert documento_fiscal is not None  # `autorizado` só existe com documento
        await servico.conferir_cancelamento(perfil, db, documento_fiscal)
    if primeira and codigo in servico.EVENTOS_DE_PAGAMENTO:
        # Antes de gravar o pedido: o evento antes da vigência não deixa evento incerto na linha do tempo.
        vinculacao.exigir_vigente(perfil, _tp(registro))
    documento = await documento_do_registro(db, registro)
    assert documento is not None  # `autorizado` (ou evento já pedido) só existe com documento
    uf = servico.uf_do_documento(documento)
    url = await _url(perfil, db, registro, uf, perfil.ws_evento)
    url_consulta = await _url(perfil, db, registro, uf, perfil.ws_consulta)
    # O documento e o registro antes do pedido: gravá-lo já trava o registro (chave estrangeira), e dois pedidos se
    # esperariam.
    await travar_linhas(db, registro)
    antes = registro.estado
    if item is None:
        item = EventoV2(
            tenant_id=tenant.id,
            documento_id=registro.id,
            tipo=pedido.tipo,
            idempotencia=pedido.idempotencia,
            hash_pedido=hash_pedido,
            estado="situacao_incerta",
        )
        db.add(item)
    item.estado = "situacao_incerta"
    # A janela de "transmissão ainda em andamento" da reconsulta conta a partir desta tentativa.
    item.created_at = datetime.now(UTC)
    await refletir_cancelamento(db, registro)
    # Gravado antes do serviço: o evento já registrado por outro caminho (a v1) volta sem commit, e o pedido
    # do v2 é relido depois.
    await db.commit()
    tentativa = item.created_at
    evento_v2 = item
    ja_existia = False

    #: A intenção desta tentativa foi gravada (logo antes da rede): recusa do serviço antes disso não saiu.
    gravou: list[bool] = []

    def ligar(intencao: NfeEvento) -> None:
        nonlocal ja_existia
        ja_existia = evento_de_outro_pedido(evento_v2, intencao)
        ligar_pedido(evento_v2, intencao)
        gravou.append(True)

    transporte = _transporte(perfil, registro, transporte_real, "autorizar")
    try:
        if codigo == evento.TIPO_CANCELAMENTO:
            cancelamento = await servico.cancelar(
                perfil,
                db,
                tenant=tenant,
                documento=documento,
                justificativa=justificativa,
                transporte=transporte,
                url=url,
                url_consulta=url_consulta,
                ao_registrar_intencao=ligar,
            )
            aceito, gravado, cancelou = (
                cancelamento.aceito,
                cancelamento.registro,
                cancelamento.cancelou,
            )
            duplicado = cancelamento.duplicado
            desfecho: servico.Cancelamento | vinculacao.Registro = cancelamento
        else:
            if pagamento is not None:
                desfecho = await vinculacao.vincular(
                    perfil,
                    db,
                    tenant=tenant,
                    documento=documento,
                    pagamentos=[pagamento],
                    transporte=transporte,
                    url=url,
                    url_consulta=url_consulta,
                    ao_registrar_intencao=ligar,
                )
            else:
                desfecho = await vinculacao.cancelar_vinculacao(
                    perfil,
                    db,
                    tenant=tenant,
                    documento=documento,
                    protocolo_vinculacao=protocolo_vinculacao,
                    transporte=transporte,
                    url=url,
                    url_consulta=url_consulta,
                    ao_registrar_intencao=ligar,
                )
            aceito, gravado, cancelou = desfecho.aceito, desfecho.registro, False
            duplicado = desfecho.duplicado
    except (ErroCertificado, ErroDeCliente) as exc:
        if not (nada_saiu(exc) or (isinstance(exc, ErroDeCliente) and not gravou)):
            raise
        # O A1 não abriu a conexão mTLS, ou o serviço recusou antes da rede (sem certificado ativo, por exemplo): nada
        # saiu, como no circuito aberto. O serviço pode ter desfeito a transação, e o rollback expira os objetos.
        if primeira:
            await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise
    except CircuitoAberto as exc:
        if primeira:
            # Nada saiu nesta nem em outra tentativa: o documento segue como estava.
            await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o autorizador não registrou (`soap:Receiver`), e o evento fica sem desfecho até a consulta.
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=f"{exc}; o evento ficou sem desfecho. Repita o MESMO pedido",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # O serviço gravou e confirmou o evento; o registro do v2 é relido com trava antes do aviso. Uma régua para os
    # três eventos: sem desfecho é só o 631 sem a prova da consulta; queda de rede levanta antes (504) e o pedido
    # fica `situacao_incerta`, e a rejeição é o resto.
    incerto = (duplicado and not aceito) or desfecho.desfecho_pendente
    await _fechado(perfil, db, registro, documento)
    # Se outra requisição concluiu a linha no meio do envio, o rollback do serviço expirou o pedido.
    await db.refresh(item, with_for_update=True)
    if aceito:
        ja_existia = ja_existia or evento_de_outro_pedido(item, gravado)
    if item.estado == "registrado":
        # A consulta registrou o pedido enquanto esta resposta vinha (e já avisou): nada a regravar.
        pass
    elif aceito:
        registrar_pedido(item, gravado, duplicidade=DUPLICIDADE_DE_EVENTO)
        await refletir_cancelamento(db, registro)
        # Contrato do aviso: o `evento.registrado` do cancelamento já sai com o documento `cancelado`.
        if cancelou:
            registro.estado = "cancelado"
        await avisar_registrado(db, tenant, registro, item)
        # 134 e 136 registram o cancelamento sem mudar o documento: não há estado novo a avisar.
        if cancelou:
            await avisar(db, tenant, registro)
    elif not incerto:
        # Rejeição. O 631 sem a prova que a consulta traria (incerto) deixa o evento em `situacao_incerta`: o mesmo
        # pedido volta a consultar, nunca reenvia.
        item.estado = "rejeitado"
        item.rejeicao = {"cStat": gravado.cstat, "xMotivo": gravado.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    else:
        if desfecho.desfecho_pendente:
            # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
            item.rejeicao = {"cStat": desfecho.cstat, "xMotivo": desfecho.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    await db.commit()
    return await _saida_evento(perfil, db, item, ja_existia=ja_existia)


async def listar_eventos(
    motor: Motor, referencia: str, *, tenant: Tenant, db: AsyncSession
) -> list[EventoV2Out]:
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    itens = (
        await db.scalars(
            select(EventoV2)
            .where(EventoV2.documento_id == registro.id)
            .order_by(EventoV2.created_at, EventoV2.id)
        )
    ).all()
    return [await _saida_evento(motor.perfil, db, item, ja_existia=False) for item in itens]


async def xml_evento(
    motor: Motor,
    referencia: str,
    tipo: str,
    sequencia: int,
    *,
    tenant: Tenant,
    db: AsyncSession,
) -> Response:
    registro = await registro_obrigatorio(db, tenant, motor.modelo, referencia)
    definicao = MODELOS[motor.modelo].evento(tipo)
    gravado = None
    if definicao is not None and registro.fiscal_document_id is not None:
        gravado = await db.scalar(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == registro.fiscal_document_id,
                NfeEvento.tipo_evento == definicao.codigo,
                NfeEvento.sequencia == sequencia,
            )
        )
    if gravado is None or not gravado.proc_evento:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
        )
    return resposta_xml(gravado.proc_evento.encode("utf-8"))


__all__ = [
    "Motor",
    "consultar",
    "documento_do_registro",
    "emitir",
    "estado",
    "extrair_prova",
    "listar_eventos",
    "listar_eventos_fisco",
    "pdf_documento",
    "pedir_evento",
    "prova_completa",
    "reconsultar",
    "resposta_xml",
    "saida",
    "status_servico",
    "xml_documento",
    "xml_evento",
]
