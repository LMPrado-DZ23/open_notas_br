"""`/v2/{cte,cteos,cte-simplificado,mdfe}/documentos` — o envelope único (ONB-003) sobre o motor de transporte.

As rotas têm a forma das genéricas de `app.api.v2.documentos` e são incluídas **antes** delas. Nada aqui refaz regra
fiscal nem fluxo: a emissão é a das rotas v1 (`transportes_transmissao._fluxo`), os eventos são os de
`app.cte.evento_registro` e `app.mdfe.evento_servico`, a consulta é a de `transportes_consulta`. O que o v2 acrescenta:

- **emitir** — ONB-020/021: idempotente por `referencia`; corpo diferente é 409; tentativa nova só com outra referência
  e `substitui_referencia` de uma tentativa terminada sem documento. ONB-022: o número da rejeitada é reaproveitado,
  salvo 218/539/609, que dizem que ele está ocupado no autorizador. ONB-023: número e chave são do serviço.
  ONB-070/074: `simulacao`, `homologacao` e `producao` (recusada até a homologação real, ONB-106). ONB-142/150/173:
  contingência por `tipo_emissao`;
- **consultar / reconsultar** — ONB-030/031/032: o estado sai do que o documento fiscal prova **agora** (a regularização
  da contingência ou o cancelamento feitos pela v1 aparecem aqui); `autorizado` só com cStat 100/150, `nProt` de 15
  dígitos, chave do modelo, `tpAmb` e `dhRecbto`; a reconsulta nunca reenvia, e duplicidade (204/539) é incerta;
- **xml / pdf** — ONB-050/051: o `proc` com `ETag` e `X-Sha256`; DACTE, DACTE OS e DAMDFE;
- **eventos** — ONB-040/041/052/142/151/171: idempotentes por `idempotencia`, com a linha do evento gravada antes da
  rede; `registrado` só com o `procEvento` (o 631 sozinho fica incerto) e a reconsulta lê a prova na consulta da chave;
- **MDF-e não encerrados** — ONB-172: a consulta por emitente da v1 (`MDFeConsNaoEnc`), só leitura;
- **avisos** — ONB-060: toda mudança de estado gera `documento.estado_alterado` com `sequencia_aviso`.

O corpo da emissão tem duas formas, e só uma por pedido. A do contrato (`dhEmi`, `emitente` e `documento` com as tags do
leiaute e `_cents`/`_ppm`/`_dec`, ONB-011/012) está em `app.contrato_v2.tags_*`; a anterior, com os campos da v1 em texto
decimal, continua aceita e é obsoleta. `_corpo` as distingue; misturadas, o pedido é 422. O conteúdo fiscal chega pronto
do cliente e é conferido, nunca recalculado (ONB-010/140/150/160/170).
"""

import copy
import hashlib
import secrets
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field, ValidationError, WrapValidator
from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Sequencia
from app.api.v1 import (
    nfe_emissao,
    transportes_consulta,
    transportes_cteos,
    transportes_ctesimp,
    transportes_transmissao,
)
from app.api.v1 import transportes_eventos as ev_cte
from app.api.v1 import transportes_eventos_mdfe as ev_mdfe
from app.api.v1 import transportes_mdfe_nao_encerrados as nao_encerrados_v1
from app.api.v1.contingencia import xml_do_impresso
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v1.transportes_eventos import AVISOS_DO_CANCELAMENTO
from app.api.v2.documentos import (
    A_RECONSULTAR,
    DUPLICIDADE_DE_EVENTO,
    HTTP_200,
    HTTP_201,
    MOTORES_PROPRIOS,
    SUBSTITUIVEIS,
    DocumentoV2Out,
    EventoV2Out,
    PedidoAnterior,
    ProvaEventoOut,
    ProvaOut,
    _documento,
    avisar,
    avisar_mudanca,
    avisar_registrado,
    buscar_registro,
    cancelamentos_incertos,
    descartar_intencao_ausente,
    desde_o_pedido,
    desfazer_tentativa,
    emissao_pode_estar_ativa,
    envio_recente,
    evento_cabe,
    evento_de_outro_pedido,
    exigir_ambiente,
    linha_do_pedido,
    pedido_anterior,
    reconsultar_cancelamentos,
    registro_da_emissao,
    registro_obrigatorio,
    reler_pedido,
    reproduz_o_hash,
    rotas_de_contingencia,
)
from app.cadastro.logos import logo_do_emitente
from app.certificates.cofre import ErroCertificado
from app.contingencia.regras import AUTORIZADOR_NORMAL
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import prova as provas
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.numeracao import manter_marca_do_numero
from app.contrato_v2.pedido import CalculoIn, hash_canonico
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.contrato_v2.tags_base import PedidoEmTags
from app.contrato_v2.tags_cte import CTeTagsV2In
from app.contrato_v2.tags_cteos import CTeOSTagsV2In
from app.contrato_v2.tags_ctesimp import CTeSimplificadoTagsV2In
from app.contrato_v2.tags_mdfe import MDFeTagsV2In
from app.contrato_v2.venda import (
    conferir_venda,
    outra_nota_da_venda,
    reconferir_antes_do_envio,
    travar_anterior,
)
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import em_brasilia
from app.core.idempotencia import travar
from app.core.identificadores import Cnpj
from app.core.rejeicoes import com_orientacao
from app.core.retorno_de_evento import (
    CSTAT_DUPLICIDADE,
    detalhe_do_evento,
    ligar_pedido,
    limite_da_ausencia,
    registrar_pedido,
)
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.core.ufs import sigla_de
from app.cte import evento as evento_cte
from app.cte import evento_retorno as retorno_cte
from app.cte import evento_servico as servico_cte
from app.cte.pedido_comum import UF as UF_DO_EMITENTE
from app.cteos import evento_servico as servico_cteos
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import situacao_do_documento
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import (
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.mdfe import evento as evento_mdfe
from app.mdfe import evento_retorno as retorno_mdfe
from app.mdfe import evento_servico as servico_mdfe
from app.nfe import numeracao
from app.nfe.reconciliacao import anotar_consulta, protocolo_diverge, veredito_gravado
from app.nfe.transporte import TransporteSOAP
from app.nfe.trilha_da_consulta import Origem, cancelado_pela_consulta
from app.nfe.validacao import ErroValidacaoNFe
from app.transportes.eventos_da_consulta import gravar_eventos, travar_cancelamento
from app.transportes.reconciliacao import DocumentoNaoEncontrado, RetornoInconsistente
from app.tributario.aviso_total_dfe import AvisoOut, avisos_do_xml
from notasbr.chave import cnpj_da_chave, codigo_uf, montar_chave
from notasbr.erros import XmlInvalido

REFERENCIA = r"^[A-Za-z0-9]{32}$"
TIPO_CANCELAMENTO = "110111"
TIPO_ENCERRAMENTO = "110112"
#: Estados com documento no autorizador (ou emitido em contingência): têm XML por rota (ONB-050).
COM_XML = frozenset(
    {"autorizado", "cancelado", "cancelamento_pendente", "encerrado", "em_contingencia"}
)
#: Documento já denegado (205), cancelado (218) ou substituído (224), número de outro documento (539) e MDF-e já encerrado
#: (609): o autorizador tem o número e ele não volta (`data/rejeicoes.json`, fontes `cte` e `mdfe`).
CSTAT_NUMERO_OCUPADO = frozenset({"205", "218", "224", "539", "609"})
CSTAT_NAO_CONSTA = "217"
#: Campos do envelope que não são do documento fiscal.
ENVELOPE = frozenset(
    {"referencia", "ambiente", "calculo", "substitui_referencia", "cenario_simulacao"}
)


# ---------------------------------------------------------------------------- corpos


class _Envelope(BaseModel):
    """O envelope com os campos da v1. `numero` e `chave` são do serviço (ONB-023)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "deprecated": True,
            "description": (
                "Obsoleto: os campos da rota v1, em texto decimal. Continua aceito; use o corpo com dhEmi, emitente e "
                "documento nas tags do leiaute. Os dois formatos não se misturam no mesmo pedido"
            ),
        },
    )

    referencia: str = Field(pattern=REFERENCIA)
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    substitui_referencia: str | None = Field(default=None, pattern=REFERENCIA)
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None
    numero: None = Field(default=None, description="o número é do serviço (ONB-023): não envie")
    chave: None = Field(default=None, description="a chave é do serviço (ONB-023): não envie")


class CTeV2In(_Envelope, transportes_transmissao.CTeTransmissaoIn):
    pass


class CTeOSV2In(_Envelope, transportes_cteos.CTeOSTransmissaoIn):
    pass


class CTeSimplificadoV2In(_Envelope, transportes_ctesimp.CTeSimplificadoTransmissaoIn):
    pass


class MDFeV2In(_Envelope, transportes_transmissao.MDFeTransmissaoIn):
    pass


def _corpo(em_tags: type[PedidoEmTags], obsoleto: type[BaseModel]) -> Any:
    """O tipo do corpo da emissão. É o obsoleto só quando traz campo que só ele tem e nenhum dos do contrato
    (`dhEmi`, `documento`); no resto vale o do contrato, e o campo do outro formato é recusado como desconhecido."""
    so_do_contrato = set(em_tags.model_fields) - set(obsoleto.model_fields)
    so_do_obsoleto = set(obsoleto.model_fields) - set(em_tags.model_fields)

    def escolher(dados: Any, _: Any) -> BaseModel:
        antigo = (
            isinstance(dados, dict)
            and dados.keys() & so_do_obsoleto
            and not dados.keys() & so_do_contrato
        )
        return (obsoleto if antigo else em_tags).model_validate(dados)

    return Annotated[em_tags | obsoleto, WrapValidator(escolher)]


class EventoTransporteV2In(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tipo: str = Field(min_length=1, max_length=30)
    idempotencia: str = Field(min_length=8, max_length=64)
    dados: dict[str, Any] = Field(
        default_factory=dict, description="os campos do evento, os mesmos da rota v1 dele"
    )


class ProvaEventoTransporteOut(ProvaEventoOut):
    chave: str | None = None
    tpAmb: str | None = None


class EventoTransporteV2Out(EventoV2Out):
    prova_evento: ProvaEventoTransporteOut
    avisos: list[AvisoOut] = Field(default_factory=list, description=AVISOS_DO_CANCELAMENTO)


# ---------------------------------------------------------------------------- o que muda por documento


@dataclass(frozen=True, slots=True)
class _Leiaute:
    """O evento de cada família: onde está a chave, o `procEvento` e quem o valida no XSD."""

    ns: str
    tag_chave: str
    proc: str
    evento: str
    retorno: str
    registrado: frozenset[str]
    validar: Callable[[bytes], None]


_CTE = _Leiaute(
    evento_cte.NS_CTE,
    "chCTe",
    "procEventoCTe",
    "eventoCTe",
    "retEventoCTe",
    frozenset(retorno_cte.CSTAT_REGISTRADO),
    retorno_cte.validar_proc,
)
_MDFE = _Leiaute(
    evento_mdfe.NS_MDFE,
    "chMDFe",
    "procEventoMDFe",
    "eventoMDFe",
    "retEventoMDFe",
    frozenset(retorno_mdfe.CSTAT_REGISTRADO),
    retorno_mdfe.validar_proc,
)


@dataclass(frozen=True, slots=True)
class _Doc:
    modelo: ModeloV2
    nome: str
    tipo: TipoDocumento
    #: Corpo do contrato, em tags do leiaute, e o obsoleto, com os campos da v1 (é nele que o primeiro se converte).
    em_tags: type[PedidoEmTags]
    pedido: type[BaseModel]
    pedido_v1: type[BaseModel]
    emitir: Callable[..., Awaitable[transportes_transmissao.DocumentoEmitidoOut]]
    #: Do pedido da v1 ao XML, como a transmissão o faz (`transportes_transmissao.Montagem`).
    montagem: Callable[[Any, Any], transportes_transmissao.Montagem]
    #: Nome do documento na consulta da v1.
    consulta: Literal["cte", "cteos", "mdfe"]
    #: (documento, formato) do gerador de representações.
    representacao: tuple[str, str]
    #: Corpo de `dados` por tipo de evento: o da rota v1, que monta o pedido do serviço (`para_servico`).
    eventos: dict[str, type[BaseModel]]
    registrar_evento: Callable[..., Awaitable[Any]]
    leiaute: _Leiaute
    proc: str

    @property
    def codigo(self) -> str:
        return str(MODELOS[self.modelo].codigo)


_EVENTOS_CTE: dict[str, type[BaseModel]] = {
    "cancelamento": ev_cte.CancelamentoIn,
    "carta_correcao": ev_cte.CartaCorrecaoIn,
    "registro_multimodal": ev_cte.RegistroMultimodalIn,
    "comprovante_entrega": ev_cte.ComprovanteEntregaIn,
    "cancelamento_comprovante": ev_cte.CancelamentoComprovanteIn,
    "insucesso_entrega": ev_cte.InsucessoEntregaIn,
    "cancelamento_insucesso": ev_cte.CancelamentoInsucessoIn,
}

DOCUMENTOS = (
    _Doc(
        modelo=ModeloV2.CTE,
        nome="CT-e",
        tipo=TipoDocumento.CTE,
        em_tags=CTeTagsV2In,
        pedido=CTeV2In,
        pedido_v1=transportes_transmissao.CTeTransmissaoIn,
        emitir=transportes_transmissao.transmitir_cte,
        montagem=transportes_transmissao.montagem_cte,
        consulta="cte",
        representacao=("cte", "dacte"),
        eventos=_EVENTOS_CTE,
        registrar_evento=servico_cte.registrar_pedido,
        leiaute=_CTE,
        proc="cteProc",
    ),
    _Doc(
        modelo=ModeloV2.CTEOS,
        nome="CT-e OS",
        tipo=TipoDocumento.CTE_OS,
        em_tags=CTeOSTagsV2In,
        pedido=CTeOSV2In,
        pedido_v1=transportes_cteos.CTeOSTransmissaoIn,
        emitir=transportes_cteos.transmitir_cteos,
        montagem=transportes_cteos.montagem_cteos,
        consulta="cteos",
        representacao=("cteos", "dacte_os"),
        eventos={
            "cancelamento": ev_cte.CancelamentoIn,
            "carta_correcao": ev_cte.CartaCorrecaoIn,
            "gtv": ev_cte.GTVIn,
        },
        registrar_evento=servico_cteos.registrar,
        leiaute=_CTE,
        proc="cteOSProc",
    ),
    _Doc(
        modelo=ModeloV2.CTE_SIMPLIFICADO,
        nome="CT-e Simplificado",
        tipo=TipoDocumento.CTE,
        em_tags=CTeSimplificadoTagsV2In,
        pedido=CTeSimplificadoV2In,
        pedido_v1=transportes_ctesimp.CTeSimplificadoTransmissaoIn,
        emitir=transportes_ctesimp.transmitir_cte_simplificado,
        montagem=transportes_ctesimp.montagem_ctesimp,
        consulta="cte",
        representacao=("cte", "dacte"),
        eventos=_EVENTOS_CTE,
        registrar_evento=servico_cte.registrar_pedido,
        leiaute=_CTE,
        proc="cteSimpProc",
    ),
    _Doc(
        modelo=ModeloV2.MDFE,
        nome="MDF-e",
        tipo=TipoDocumento.MDFE,
        em_tags=MDFeTagsV2In,
        pedido=MDFeV2In,
        pedido_v1=transportes_transmissao.MDFeTransmissaoIn,
        emitir=transportes_transmissao.transmitir_mdfe,
        montagem=transportes_transmissao.montagem_mdfe,
        consulta="mdfe",
        representacao=("mdfe", "damdfe"),
        eventos={
            "cancelamento": ev_mdfe.CancelamentoMDFeIn,
            "encerramento": ev_mdfe.EncerramentoMDFeIn,
            "inclusao_condutor": ev_mdfe.CondutorMDFeIn,
            "inclusao_dfe": ev_mdfe.InclusaoDFeMDFeIn,
            "pagamento_operacao": ev_mdfe.PagamentoOperacaoMDFeIn,
            "alteracao_pagamento": ev_mdfe.AlteracaoPagamentoMDFeIn,
        },
        registrar_evento=servico_mdfe.registrar,
        leiaute=_MDFE,
        proc="mdfeProc",
    ),
)


# ---------------------------------------------------------------------------- estado e saída


async def eventos_com_prova(
    db: AsyncSession, documentos: Collection[uuid.UUID]
) -> dict[uuid.UUID, frozenset[str]]:
    """Tipos de evento com `procEvento` gravado, por documento, numa consulta só. (Até 2026-12-28 o 631
    marcava a data do cancelamento sem trazer o protocolo: data sem `procEvento` não é prova.)"""
    if not documentos:
        return {}
    linhas = await db.execute(
        select(NfeEvento.fiscal_document_id, NfeEvento.tipo_evento)
        .where(
            NfeEvento.fiscal_document_id.in_(documentos),
            NfeEvento.tipo_evento.in_((TIPO_CANCELAMENTO, TIPO_ENCERRAMENTO)),
            NfeEvento.proc_evento.is_not(None),
        )
        .distinct()
    )
    provados: dict[uuid.UUID, set[str]] = {}
    for documento_id, tipo in linhas:
        provados.setdefault(documento_id, set()).add(tipo)
    return {documento_id: frozenset(tipos) for documento_id, tipos in provados.items()}


def cancelamento_em_duplicidade() -> ColumnElement[bool]:
    """Do `FiscalDocument` da consulta: o autorizador disse que já há um cancelamento (631). Pedido pela v1, ele não tem
    `EventoV2` que diga que falta o desfecho. Quando o evento chega, a prova dele vale antes disto (`estado_de`)."""
    return exists().where(
        NfeEvento.fiscal_document_id == FiscalDocument.id,
        NfeEvento.tipo_evento == TIPO_CANCELAMENTO,
        NfeEvento.cstat == CSTAT_DUPLICIDADE,
    )


async def com_cancelamento_em_duplicidade(
    db: AsyncSession, documentos: Collection[uuid.UUID]
) -> frozenset[uuid.UUID]:
    """Dos documentos dados, os de `cancelamento_em_duplicidade`, numa consulta só."""
    if not documentos:
        return frozenset()
    return frozenset(
        await db.scalars(
            select(FiscalDocument.id).where(
                FiscalDocument.id.in_(documentos), cancelamento_em_duplicidade()
            )
        )
    )


async def chaves_em_contingencia(
    db: AsyncSession, tenant_id: uuid.UUID, chaves: Collection[str]
) -> frozenset[str]:
    """Chaves do tenant emitidas sem autorização prévia e ainda sem desfecho do autorizador normal, numa consulta só.

    O envio sem resposta da transmissão posterior não tira o documento da contingência: ele já circula, e só o autorizador
    encerra o caso. Na SVC quem decide é o retorno dela."""
    if not chaves:
        return frozenset()
    linhas = await db.scalars(
        select(DocumentoContingencia.chave).where(
            DocumentoContingencia.tenant_id == tenant_id,
            DocumentoContingencia.chave.in_(chaves),
            DocumentoContingencia.autorizador == AUTORIZADOR_NORMAL,
            DocumentoContingencia.status.in_((STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO)),
        )
    )
    return frozenset(linhas)


def estado_de(
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    eventos_provados: Collection[str],
    em_contingencia: bool,
    cancelamento_incerto: bool,
) -> str:
    """O estado que o documento fiscal prova agora; sem nada provado nele, vale o do registro (ONB-030/031).

    A regra, sem banco: `eventos_provados` são os tipos com `procEvento` gravado (`eventos_com_prova`) e
    `em_contingencia` diz se a chave tem linha de contingência sem desfecho (`chaves_em_contingencia`), e
    `cancelamento_incerto`, se há cancelamento pedido e sem desfecho (`cancelamentos_incertos`, e na v1
    `com_cancelamento_em_duplicidade`). A leitura de um
    documento e a lista de pendentes buscam esses fatos e chamam esta mesma função.
    """
    if documento is None:
        return registro.estado
    if documento.xml_autorizado:
        if documento.cancelado_em is not None:
            return "cancelado" if TIPO_CANCELAMENTO in eventos_provados else "cancelamento_pendente"
        if not provas.prova_completa(
            provas.extrair_prova_de_transporte(documento.xml_autorizado),
            modelo=str(MODELOS[ModeloV2(registro.modelo)].codigo),
            tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
        ):
            return "situacao_incerta"
        if documento.encerrado_em is not None and TIPO_ENCERRAMENTO in eventos_provados:
            return "encerrado"
        return "cancelamento_pendente" if cancelamento_incerto else "autorizado"
    if em_contingencia:
        return "em_contingencia"
    if veredito_gravado(documento):
        return "rejeitado"
    if (
        documento.codigo_status in (None, CSTAT_NAO_CONSTA)
        or documento.mensagem_status == transportes_transmissao.EM_VOO
    ):
        return registro.estado
    if documento.codigo_status in provas.CSTAT_PROCESSANDO:
        return "processando"
    return "situacao_incerta"


async def _estado(db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument | None) -> str:
    """`estado_de` com os fatos deste documento, buscados só quando a regra os usa."""
    eventos: frozenset[str] = frozenset()
    contingencia_pendente = False
    incerto = False
    if documento is not None and documento.xml_autorizado:
        incerto = bool(
            await cancelamentos_incertos(db, [registro.id])
            or await com_cancelamento_em_duplicidade(db, [documento.id])
        )
        if documento.cancelado_em is not None or documento.encerrado_em is not None:
            eventos = (await eventos_com_prova(db, [documento.id])).get(documento.id, frozenset())
    elif documento is not None:
        chave = documento.chave or ""
        contingencia_pendente = chave in await chaves_em_contingencia(
            db, registro.tenant_id, [chave]
        )
    return estado_de(
        registro,
        documento,
        eventos_provados=eventos,
        em_contingencia=contingencia_pendente,
        cancelamento_incerto=incerto,
    )


def _resposta_gravada(documento: FiscalDocument) -> dict[str, Any] | None:
    """`cStat` e `xMotivo` literais da autoridade; `SEM_CONF` é rótulo interno e não sai (ONB-033)."""
    cstat = documento.codigo_status or ""
    if not (cstat.isascii() and cstat.isdigit()):
        return None
    return {"cStat": cstat, "xMotivo": documento.mensagem_status}


async def _saida(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
) -> DocumentoV2Out:
    cfg = MODELOS[ModeloV2(registro.modelo)]
    estado = await _estado(db, registro, documento)
    rejeicao = None
    if documento is not None and estado == "rejeitado":
        rejeicao = _resposta_gravada(documento)
    elif estado in ("erro_envio", "situacao_incerta"):
        rejeicao = registro.rejeicao
    return DocumentoV2Out(
        modelo=registro.modelo,
        referencia=registro.referencia,
        estado=estado,
        ja_existia=ja_existia,
        ambiente=registro.ambiente,
        autoridade="simulador" if registro.ambiente == "simulacao" else "sefaz",
        numero=int(documento.numero or 0) if documento else None,
        serie=int(documento.serie or 0) if documento else None,
        chave=documento.chave if documento else None,
        prova=ProvaOut(
            **provas.extrair_prova_de_transporte(documento.xml_autorizado if documento else None)
        ),
        rejeicao=com_orientacao(cfg.codigo, rejeicao),
        contingencia=contingencia_v2.bloco(await contingencia_v2.linha_de(db, registro)),
        leiaute=MOTORES_PROPRIOS[cfg.slug].leiaute,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        sequencia_aviso=registro.sequencia_aviso,
        avisos=avisos_do_xml(documento.xml_assinado if documento else None),
    )


async def _reler(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    """Depois da rede: documento e registro relidos com trava, nessa ordem (a do v2, que evita deadlock)."""
    documento = (
        await reler_com_trava(
            db, registro.tenant_id, FiscalDocument.id == registro.fiscal_document_id
        )
        if registro.fiscal_document_id is not None
        else None
    )
    await db.refresh(registro, with_for_update=True)
    return documento


async def _gravar_estado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, documento: FiscalDocument | None
) -> None:
    """Leva ao registro o que o documento prova, com aviso quando muda."""
    estado = await _estado(db, registro, documento)
    if estado == registro.estado:
        return
    anterior, registro.estado = registro.estado, estado
    registro.rejeicao = (
        _resposta_gravada(documento)
        if documento is not None and estado in ("rejeitado", "situacao_incerta")
        else None
    )
    await avisar_mudanca(db, tenant, registro, anterior=anterior)


async def registro_acompanha_cancelamento(db: AsyncSession, documento: FiscalDocument) -> None:
    """O registro do `/v2` do documento que uma consulta provou cancelado passa a `cancelado`, com aviso. Na transação de
    quem chama, que já travou o documento."""
    await db.flush()
    registro = await db.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == documento.tenant_id,
            DocumentoV2.fiscal_document_id == documento.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if registro is None:
        return
    tenant = await db.get(Tenant, registro.tenant_id)
    assert tenant is not None  # chave estrangeira com CASCADE
    await _gravar_estado(db, tenant, registro, documento)


# ---------------------------------------------------------------------------- emissão


async def _tentativa_anterior(
    db: AsyncSession, tenant: Tenant, doc: _Doc, pedido: Any
) -> int | None:
    """ONB-021/022: só tentativa terminada sem documento, numa venda sem outro documento; devolve o número dela, se livre
    e da mesma sequência (emitente, série e ambiente)."""
    substitui: str = pedido.substitui_referencia
    raiz, anterior = await travar_anterior(
        db, tenant, doc.modelo, substitui, ambiente=pedido.ambiente
    )
    documento = await _documento(db, anterior)
    # Trava a transmissão posterior da anterior: ela não sai enquanto a substituta nasce.
    await contingencia_v2.linha_da_anterior(db, tenant.id, documento, tp_emis=pedido.tipo_emissao)
    estado = await _estado(db, anterior, documento)
    if estado not in SUBSTITUIVEIS:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=f"a referência anterior está em {estado}",
        )
    if anterior.estado != estado:
        # A v1 decidiu o documento sem passar pelo registro: ele acompanha antes de a venda ser conferida.
        documento = await _reler(db, anterior)
        await _gravar_estado(db, tenant, anterior, documento)
        await db.flush()
    # Uma venda, uma nota: a cadeia inteira, não só a anterior direta.
    await conferir_venda(db, tenant, doc.modelo, raiz, ambiente=pedido.ambiente)
    ja_substituida = await db.scalar(
        select(DocumentoV2.referencia).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(doc.modelo),
            DocumentoV2.substitui_referencia == substitui,
        )
    )
    # O número já foi para a outra substituta (que terminou sem documento): esta recebe um novo.
    if (
        ja_substituida is not None
        or documento is None
        or documento.serie != str(pedido.serie)
        or cnpj_da_chave(documento.chave or "") != pedido.emitente.cnpj
        or tp_amb_do_contrato_v2(anterior.ambiente) != tp_amb_do_contrato_v2(pedido.ambiente)
    ):
        return None
    if {(anterior.rejeicao or {}).get("cStat"), documento.codigo_status} & CSTAT_NUMERO_OCUPADO:
        return None
    return int(documento.numero or 0)


def conferir_simulacao(pedido: Any) -> None:
    if pedido.ambiente == "simulacao" and pedido.tipo_emissao not in ("1", "2"):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe="a simulação não tem SVC: use tipo_emissao 1 ou 2"
        )


def _chave_nova(doc: _Doc, pedido: Any, numero: int) -> str:
    return montar_chave(
        c_uf=codigo_uf(pedido.emitente.uf),
        aamm=em_brasilia(pedido.data_emissao).strftime("%y%m"),
        cnpj=pedido.emitente.cnpj,
        modelo=doc.codigo,
        serie=pedido.serie,
        numero=numero,
        tp_emis=pedido.tipo_emissao,
        c_nf=f"{secrets.randbelow(100_000_000):08d}",
    )


def _pedido_v1(doc: _Doc, pedido: Any, *, numero: int, chave: str) -> Any:
    """O pedido do v2 na forma da rota v1, com o número e a chave já decididos."""
    return doc.pedido_v1.model_validate(
        {
            **pedido.model_dump(exclude=ENVELOPE | {"numero", "chave"}),
            "numero": numero,
            "chave": chave,
            "ambiente": ambiente_do_contrato_v2(pedido.ambiente).value,
        }
    )


def pedido_de_previa(doc: _Doc, pedido: Any) -> Any:
    """O pedido da prévia, convertido como na emissão, com o número 1: nenhum é reservado."""
    conferir_simulacao(pedido)
    if isinstance(pedido, PedidoEmTags):
        pedido = pedido.converter(doc.pedido)
    return _pedido_v1(doc, pedido, numero=1, chave=_chave_nova(doc, pedido, 1))


async def _emitir(
    doc: _Doc,
    pedido: Any,
    response: Response,
    idempotency_key: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_real: TransporteSOAP,
    cota: EmissaoCota,
) -> DocumentoV2Out:
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, doc.modelo)
    exigir_escopo_de_transmissao(tenant)
    simulado = pedido.ambiente == "simulacao"
    conferir_simulacao(pedido)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json", exclude_none=True))
    tenant_id = tenant.id
    await travar(db, tenant_id, f"v2:{doc.modelo}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, doc.modelo, pedido.referencia)
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        return await _saida(db, existente, await _documento(db, existente), ja_existia=True)
    if isinstance(pedido, PedidoEmTags):
        # O hash é o do corpo recebido; daqui em diante o fluxo é um só.
        pedido = pedido.converter(doc.pedido)

    numero: int | None = None
    if pedido.substitui_referencia is not None:
        numero = await _tentativa_anterior(db, tenant, doc, pedido)
    if numero is None:
        numero = await numeracao.reservar(
            db,
            tenant_id,
            emitente=pedido.emitente.cnpj,
            ambiente=tp_amb_do_contrato_v2(pedido.ambiente),
            serie=pedido.serie,
            modelo=int(doc.codigo),
        )
    chave = _chave_nova(doc, pedido, numero)
    ambiente = ambiente_do_contrato_v2(pedido.ambiente)
    # A linha nasce como a das rotas que só geram: `_fluxo` a transforma na reserva do envio e, se nada sair (SOAP
    # Fault, circuito aberto), ela volta a ser o que era, com o número pronto para a tentativa que a substituir.
    gerado = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=doc.tipo,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(pedido.serie),
        emitido_em=datetime.now(UTC),
    )
    db.add(gerado)
    await db.flush()
    nascente = DocumentoV2(
        tenant_id=tenant_id,
        modelo=str(doc.modelo),
        referencia=pedido.referencia,
        hash_pedido=hash_pedido,
        substitui_referencia=pedido.substitui_referencia,
        ambiente=pedido.ambiente,
        estado="processando",
        fiscal_document_id=gerado.id,
        calculo=pedido.calculo.model_dump(mode="json"),
        sequencia_aviso=0,
    )
    db.add(nascente)
    await db.flush()
    pedido_v1 = _pedido_v1(doc, pedido, numero=numero, chave=chave)
    falha: ErroDeCliente | None = None
    try:
        # A cota é contada dentro do fluxo: depois da repetição e antes do certificado e da rede. O número reservado
        # acima está na mesma transação e volta com ela.
        await doc.emitir(
            pedido_v1,
            db=db,
            tenant=tenant,
            transporte=_transporte(pedido.ambiente, transporte_real, pedido.cenario_simulacao),
            cota=cota,
            simulado=simulado,
            antes_de_enviar=lambda: reconferir_antes_do_envio(db, tenant, nascente),
        )
    except ErroDeCliente as exc:
        # O `rollback` desfaz a recusa local inteira (número e registro voltam) e expira os objetos; o que o fluxo
        # confirmou antes da rede continua gravado, e é isso que diz o que aconteceu.
        await db.rollback()
        await db.refresh(tenant)
        falha = exc
    registro = await buscar_registro(db, tenant, doc.modelo, pedido.referencia)
    if registro is None:
        assert falha is not None
        raise falha
    documento = await _reler(db, registro)
    assert documento is not None  # ligado na mesma transação da reserva
    nao_saiu = falha is not None and documento.codigo_status is None
    if nao_saiu:
        registro.estado = "erro_envio"
        registro.rejeicao = {"cStat": None, "xMotivo": str(falha)[:255]}
        await avisar(db, tenant, registro)
    else:
        await _gravar_estado(db, tenant, registro, documento)
    await auditoria.registrar(
        db,
        acao=f"v2.{doc.modelo}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant_id,
        recurso_id=chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": pedido.referencia,
            "cstat": documento.codigo_status,
            "ambiente": pedido.ambiente,
            "modelo": str(doc.modelo),
        },
    )
    await db.commit()
    if falha is not None and nao_saiu:
        raise falha
    if falha is not None and registro.estado == "situacao_incerta":
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="o autorizador não confirmou o desfecho; reconsulte antes de qualquer reenvio",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from falha
    return await _saida(db, registro, documento)


def _transporte(ambiente: str, real: TransporteSOAP, cenario: str | None = None) -> TransporteSOAP:
    if ambiente == "simulacao":
        return AutorizadorDeTransporteSimulado(cenario or "autorizar")
    return real


# ---------------------------------------------------------------------------- consulta


async def _consultar(
    db: AsyncSession,
    doc: _Doc,
    registro: DocumentoV2,
    chave: str,
    transporte_real: TransporteSOAP,
) -> etree._Element:
    """Pergunta a situação da chave, sem trava nenhuma durante a rede. A resposta volta crua."""
    destino = await transportes_consulta.destino(
        db,
        documento=doc.consulta,
        chave=chave,
        uf=sigla_de(chave[:2]),
        ambiente=tp_amb_do_contrato_v2(registro.ambiente),
        simulado=registro.ambiente == "simulacao",
    )
    await db.commit()
    return await transportes_consulta.perguntar(
        destino, _transporte(registro.ambiente, transporte_real)
    )


def _resposta_invalida(referencia: str, exc: Exception) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=f"consulta com resposta inválida ({exc}); nada foi gravado",
        pode_ter_sido_processada=True,
        referencia=referencia,
    )


async def _reconsultar(
    doc: _Doc, referencia: str, *, tenant: Tenant, db: AsyncSession, transporte_real: TransporteSOAP
) -> DocumentoV2Out:
    await travar(db, tenant.id, f"v2:{doc.modelo}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
    if await rotas_de_contingencia().reconsultar(db, tenant, registro, transporte=transporte_real):
        return await _saida(db, registro, await _documento(db, registro))
    documento = await _reler(db, registro)
    # O que a v1 fez no documento (regularização, cancelamento) passa ao registro antes de perguntar.
    await _gravar_estado(db, tenant, registro, documento)
    if registro.estado == "cancelamento_pendente":
        await reconsultar_cancelamentos(
            db,
            tenant,
            registro,
            lambda pendente: _reconsultar_evento(
                doc, referencia, pendente, tenant=tenant, db=db, transporte_real=transporte_real
            ),
        )
        return await _saida(db, registro, await _documento(db, registro))
    # Em `erro_envio` de documento que foi transmitido, pergunta de novo: o "não consta" (217) pode ser desmentido pelo envio
    # que chega depois. O que nunca saiu (sem `codigo_status`) não tem o que perguntar.
    if documento is None or not (
        registro.estado in A_RECONSULTAR
        or (registro.estado == "erro_envio" and documento.codigo_status is not None)
    ):
        await db.commit()
        return await _saida(db, registro, documento)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    chave = documento.chave or ""
    elemento = await _consultar(db, doc, registro, chave, transporte_real)
    try:
        resultado = await transportes_consulta.aplicar(
            db,
            tenant_id=tenant.id,
            documento=doc.consulta,
            chave=chave,
            ambiente=tp_amb_do_contrato_v2(registro.ambiente),
            elemento=elemento,
            origem=Origem(tenant.api_key_prefix, f"v2.{doc.modelo}.reconsultar"),
        )
    except (ValueError, RetornoInconsistente, ErroValidacaoNFe, DocumentoNaoEncontrado) as exc:
        raise _resposta_invalida(referencia, exc) from exc
    documento = await _reler(db, registro)
    if (
        resultado.cstat == CSTAT_NAO_CONSTA
        and registro.estado in A_RECONSULTAR
        and not emissao_ativa
        and not (documento is not None and documento.xml_autorizado)
    ):
        # "Não consta" depois que a emissão original terminou: nada chegou à autoridade e a tentativa pode ser
        # substituída. O 539 (número de outro documento) segue marcado: o número não volta.
        registro.estado = "erro_envio"
        registro.rejeicao = manter_marca_do_numero(
            registro.rejeicao, {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
        )
        await avisar(db, tenant, registro)
    else:
        await _gravar_estado(db, tenant, registro, documento)
    await auditoria.registrar(
        db,
        acao=f"v2.{doc.modelo}.reconsultar",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=registro.estado,
        detalhe={"chave": chave, "cstat": resultado.cstat, "idempotency_key": referencia},
    )
    await db.commit()
    return await _saida(db, registro, documento)


def com_sha(corpo: bytes, media: str, if_none_match: str | None = None) -> Response:
    """Corpo com `ETag` e `X-Sha256` (ONB-050); `If-None-Match` igual devolve 304 sem corpo."""
    resumo = hashlib.sha256(corpo).hexdigest()
    cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
    if if_none_match == cabecalhos["ETag"]:
        return Response(status_code=304, headers=cabecalhos)
    return Response(content=corpo, media_type=media, headers=cabecalhos)


async def _xml_do_documento(
    doc: _Doc, referencia: str, *, tenant: Tenant, db: AsyncSession, com_prova: bool
) -> tuple[str, DocumentoV2]:
    registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
    documento = await _documento(db, registro)
    estado = await _estado(db, registro, documento)
    xml = (documento.xml_autorizado or documento.xml_assinado) if documento else None
    if not xml or (com_prova and estado not in COM_XML):
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {estado}"
        )
    return xml, registro


async def _pdf(
    doc: _Doc, referencia: str, if_none_match: str | None, *, tenant: Tenant, db: AsyncSession
) -> Response:
    xml, registro = await _xml_do_documento(doc, referencia, tenant=tenant, db=db, com_prova=False)
    documento = await _documento(db, registro)
    assert documento is not None  # de onde saiu o XML
    registrar_representacoes()
    tipo, formato = doc.representacao
    try:
        corpo = xml.encode("utf-8")
        pdf = await gerar_pdf(
            gerar_representacao,
            tipo,
            corpo if documento.xml_autorizado else xml_do_impresso(doc.codigo, corpo),
            formato=formato,
            simulacao=registro.ambiente == "simulacao",
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, corpo),
        )
    except (ErroRepresentacao, XmlInvalido, etree.XMLSyntaxError) as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return com_sha(pdf, "application/pdf", if_none_match)


# ---------------------------------------------------------------------------- eventos


def _prova_evento(doc: _Doc, proc: str | None) -> ProvaEventoTransporteOut:
    """A prova da ONB-031, com a chave e o ambiente do retorno (ONB-T28)."""
    if not proc:
        return ProvaEventoTransporteOut()
    ns = doc.leiaute.ns
    inf = etree.fromstring(proc.encode("utf-8"), provas.PARSER_SEGURO).find(
        f"{{{ns}}}{doc.leiaute.retorno}/{{{ns}}}infEvento"
    )
    if inf is None:
        return ProvaEventoTransporteOut()

    def campo(tag: str) -> str | None:
        return (inf.findtext(f"{{{ns}}}{tag}") or "").strip() or None

    return ProvaEventoTransporteOut(
        cStat=campo("cStat"),
        xMotivo=campo("xMotivo"),
        nProt=campo("nProt"),
        tpEvento=campo("tpEvento"),
        nSeqEvento=campo("nSeqEvento"),
        dhRegEvento=campo("dhRegEvento"),
        chave=campo(doc.leiaute.tag_chave),
        tpAmb=campo("tpAmb"),
    )


async def _saida_evento(
    db: AsyncSession, doc: _Doc, evento: EventoV2, *, ja_existia: bool
) -> EventoTransporteV2Out:
    gravado = await linha_do_pedido(db, evento)
    return EventoTransporteV2Out(
        tipo=evento.tipo,
        idempotencia=evento.idempotencia,
        estado=evento.estado,
        ja_existia=ja_existia,
        sequencia=gravado.sequencia if gravado else None,
        prova_evento=_prova_evento(doc, gravado.proc_evento if gravado else None),
        rejeicao=com_orientacao(doc.codigo, evento.rejeicao),
    )


def conferir_dados(corpo: type[BaseModel], tipo: str, dados: dict[str, Any]) -> Any:
    """`dados` conferido com o corpo da rota v1 do evento; campo desconhecido é recusado, nunca ignorado."""
    aceitos = set(corpo.model_fields) - {"ambiente"}
    sobra = sorted(set(dados) - aceitos)
    if sobra:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do evento {tipo} não aceita {sobra}; aceita {sorted(aceitos)}",
        )
    # Caractere que o XML 1.0 não aceita não chega aqui: a entrada da API o recusa (`app.core.texto_limpo`).
    try:
        return corpo.model_validate(dados)
    except ValidationError as exc:
        # Só o campo e a regra, sem o valor recebido: `dados` pode trazer nome e CPF.
        detalhes = [
            {"campo": ".".join(["dados", *map(str, erro["loc"])]), "regra": erro["msg"]}
            for erro in exc.errors(include_input=False, include_url=False)
        ]
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do evento {tipo} inválido: {detalhes[0]['campo']}",
            detalhes=detalhes,
        ) from None


def evento_implementado(modelo: ModeloV2, tipo: str) -> None:
    definicao = MODELOS[modelo].evento(tipo)
    if definicao is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"o modelo {modelo} não tem o evento {tipo!r}",
        )
    if definicao.revogado is not None:
        raise ErroDeCliente(CodigoErro.EVENTO_REVOGADO, detalhe=definicao.revogado)
    if not definicao.implementado:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"o evento {tipo} ({definicao.codigo}) não é transmitido pelo v2",
        )


async def evento_gravado(
    db: AsyncSession, registro_id: uuid.UUID, idempotencia: str
) -> EventoV2 | None:
    achado: EventoV2 | None = await db.scalar(
        select(EventoV2)
        .where(EventoV2.documento_id == registro_id, EventoV2.idempotencia == idempotencia)
        # O que está gravado agora: depois da rede, o objeto da sessão pode ser o de antes da espera.
        .execution_options(populate_existing=True)
    )
    return achado


async def evento_obrigatorio(
    db: AsyncSession, registro: DocumentoV2, idempotencia: str
) -> EventoV2:
    evento = await evento_gravado(db, registro.id, idempotencia)
    if evento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=f"não há evento com idempotência {idempotencia} na referência {registro.referencia}",
        )
    return evento


def conferir_hash(guardado: str, recebido: str) -> None:
    if guardado != recebido:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_CONFLITO, hash_guardado=guardado, hash_recebido=recebido
        )


async def _pedir_evento(
    doc: _Doc,
    referencia: str,
    pedido: EventoTransporteV2In,
    response: Response,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
) -> EventoTransporteV2Out:
    exigir_escopo_de_transmissao(tenant)
    definicao = MODELOS[doc.modelo].evento(pedido.tipo)
    # O evento revogado só é recusado depois da repetição: o pedido registrado antes continua respondendo.
    revogado = definicao is not None and definicao.revogado is not None
    if not revogado:
        evento_implementado(doc.modelo, pedido.tipo)
    dados = conferir_dados(doc.eventos[pedido.tipo], pedido.tipo, pedido.dados)
    registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
    tenant_id, registro_id = tenant.id, registro.id
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant_id, f"v2ev:{registro_id}:{pedido.idempotencia}")
    existente = await evento_gravado(db, registro_id, pedido.idempotencia)
    if existente is not None:
        conferir_hash(existente.hash_pedido, hash_pedido)
        if existente.estado != "nao_registrado":
            response.status_code = HTTP_200
            return await _saida_evento(db, doc, existente, ja_existia=True)
        # O autorizador confirmou que não tem este evento: a mesma `idempotencia` transmite de novo.
    if revogado:
        evento_implementado(doc.modelo, pedido.tipo)
    documento = await _documento(db, registro)
    estado = await _estado(db, registro, documento)
    if not evento_cabe(estado, pedido.tipo) or documento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede documento autorizado; estado atual: {estado}",
        )
    chave, documento_id = documento.chave or "", documento.id
    anterior = pedido_anterior(existente)
    evento = existente or EventoV2(
        tenant_id=tenant_id,
        documento_id=registro_id,
        tipo=pedido.tipo,
        idempotencia=pedido.idempotencia,
        hash_pedido=hash_pedido,
    )
    enviado = False
    tentativa = datetime.now(UTC)

    def ligar(linha: NfeEvento) -> None:
        """Na transação que grava a intenção, antes da rede: a queda do processo deixa o evento incerto, com a linha."""
        nonlocal enviado, tentativa
        enviado, tentativa = True, datetime.now(UTC)
        ligar_pedido(evento, linha)
        evento.estado = "situacao_incerta"
        evento.rejeicao = None
        # A janela de "transmissão ainda em andamento" da reconsulta conta a partir desta tentativa.
        evento.created_at = tentativa
        db.add(evento)

    try:
        resultado = await doc.registrar_evento(
            db,
            tenant=tenant,
            transporte=_transporte(registro.ambiente, transporte_real),
            chave=chave,
            pedido=dados.para_servico(),
            ao_reservar=ligar,
            simulado=registro.ambiente == "simulacao",
        )
    except evento_cte.ErroLeiauteEventoCTe as exc:
        raise recusa_de_leiaute(exc, regra=evento_cte.REGRA_XSD) from exc
    except ErroCertificado:
        # O A1 não abriu a conexão mTLS: nada saiu, como no circuito aberto.
        await db.rollback()
        # Sem a intenção gravada (`enviado` falso) não há pedido sem desfecho a desfazer.
        await _pedido_nao_saiu(db, tenant, registro_id, pedido, anterior, tentativa=tentativa)
        raise
    except ErroDeCliente as exc:
        await db.rollback()
        if enviado:
            raise await _falha_do_evento(
                db,
                tenant,
                exc,
                registro_id=registro_id,
                pedido=pedido,
                anterior=anterior,
                tentativa=tentativa,
                referencia=referencia,
            ) from exc
        raise  # recusa local: nada foi gravado nem enviado

    documento = await _reler(db, registro)
    gravado = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento_id,
            NfeEvento.tipo_evento == resultado.tipo_evento,
            NfeEvento.sequencia == resultado.sequencia,
        )
    )
    assert gravado is not None  # o serviço só responde sobre linha gravada
    ja_existia = False
    if enviado:
        await db.refresh(evento, with_for_update=True)
    else:
        # O mesmo evento já estava registrado (pela v1 ou por outra `idempotencia`): nada foi enviado agora.
        ja_existia = evento_de_outro_pedido(evento, gravado)
        ligar(gravado)
        await db.flush()
    if evento.estado == "situacao_incerta":
        registrado = gravado.proc_evento is not None and await _marcar_registrado(
            db, tenant, registro, evento, gravado
        )
        if not registrado and not resultado.aceito:
            evento.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
            # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
            if not resultado.desfecho_pendente:
                evento.estado = "rejeitado"
                await avisar(
                    db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo
                )
        await _gravar_estado(db, tenant, registro, documento)
    await _auditar_evento(db, tenant, doc, evento, gravado, chave=chave, acao="evento")
    await db.commit()
    saida = await _saida_evento(db, doc, evento, ja_existia=ja_existia)
    # Só na resposta deste envio: a consulta e a repetição da `idempotencia` respondem do gravado, sem eles.
    saida.avisos = list(getattr(resultado, "avisos", ()))
    return saida


async def _falha_do_evento(
    db: AsyncSession,
    tenant: Tenant,
    falha: ErroDeCliente,
    *,
    registro_id: uuid.UUID,
    pedido: EventoTransporteV2In,
    anterior: PedidoAnterior | None,
    tentativa: datetime,
    referencia: str,
) -> ErroDeCliente:
    """A tentativa saiu (a intenção foi confirmada antes da rede) e terminou em erro: o que fica do pedido."""
    if (
        falha.codigo is CodigoErro.EVENTO_SEQUENCIA_EM_USO
        or falha.extras.get("pode_ter_sido_processada") is False
    ):
        # Circuito aberto (nada saiu) ou sequência ocupada por evento de outra origem: este pedido não foi registrado, e
        # a mesma `idempotencia` pode ir de novo. O SOAP Fault não entra: fica sem desfecho, como a queda.
        await _pedido_nao_saiu(db, tenant, registro_id, pedido, anterior, tentativa=tentativa)
        return falha
    await _acompanhar(db, tenant, registro_id)
    if falha.codigo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO:
        return falha
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_TIMEOUT,
        detalhe="o autorizador não confirmou o evento; reconsulte o evento antes de repetir",
        pode_ter_sido_processada=True,
        referencia=referencia,
    )


async def _pedido_nao_saiu(
    db: AsyncSession,
    tenant: Tenant,
    registro_id: uuid.UUID,
    pedido: EventoTransporteV2In,
    anterior: PedidoAnterior | None,
    *,
    tentativa: datetime,
) -> None:
    """O pedido não chegou ao autorizador: volta ao que era antes desta requisição (ou some, se ela o criou)."""
    evento = await evento_gravado(db, registro_id, pedido.idempotencia)
    if evento is not None:
        registro = await db.get(DocumentoV2, registro_id)
        assert registro is not None  # o pedido aponta para ele
        await desfazer_tentativa(db, tenant, registro, evento, anterior, tentativa=tentativa)
        await _acompanhar(db, tenant, registro_id)


async def _acompanhar(db: AsyncSession, tenant: Tenant, registro_id: uuid.UUID) -> None:
    """O documento segue o pedido de evento: cancelamento sem desfecho o deixa `cancelamento_pendente` (ONB-030)."""
    await db.flush()
    await db.refresh(tenant)
    registro = await db.get(DocumentoV2, registro_id, populate_existing=True)
    assert registro is not None
    await _gravar_estado(db, tenant, registro, await _reler(db, registro))
    await db.commit()


async def _marcar_registrado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, evento: EventoV2, gravado: NfeEvento
) -> bool:
    registrado = registrar_pedido(evento, gravado, duplicidade=DUPLICIDADE_DE_EVENTO)
    await avisar_registrado(db, tenant, registro, evento)
    return registrado


async def _auditar_evento(
    db: AsyncSession,
    tenant: Tenant,
    doc: _Doc,
    evento: EventoV2,
    gravado: NfeEvento | None,
    *,
    chave: str,
    acao: str,
) -> None:
    await auditoria.registrar(
        db,
        acao=f"v2.{doc.modelo}.{acao}",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=evento.estado,
        detalhe={
            "chave": chave,
            "tipo_evento": gravado.tipo_evento if gravado else None,
            "sequencia": gravado.sequencia if gravado else None,
            "cstat": gravado.cstat if gravado else None,
            "idempotency_key": evento.idempotencia,
        },
    )


def _provas_listadas(
    doc: _Doc, elemento: etree._Element, *, chave: str, tp_amb: str, tipo_evento: str
) -> Iterator[tuple[int, etree._Element]]:
    """Os `procEvento` da consulta que provam um evento do tipo neste documento, com a sequência de cada um: chave,
    ambiente e tipo iguais no pedido e no retorno, a mesma sequência nos dois, `cStat` de registro e protocolo. Fora do
    XSD, ou divergindo em qualquer um, não prova nada."""
    leiaute = doc.leiaute
    ns = leiaute.ns
    esperado = {leiaute.tag_chave: chave, "tpAmb": tp_amb, "tpEvento": tipo_evento}
    prefixo, pedido = (
        f"{{{ns}}}{parte}/{{{ns}}}infEvento/{{{ns}}}" for parte in (leiaute.retorno, leiaute.evento)
    )
    for achado in elemento.iter(f"{{{ns}}}{leiaute.proc}"):
        item = copy.deepcopy(achado)
        etree.cleanup_namespaces(item)
        if (
            any(
                item.findtext(parte + tag) != valor
                for parte in (prefixo, pedido)
                for tag, valor in esperado.items()
            )
            or item.findtext(f"{prefixo}cStat") not in leiaute.registrado
            or not item.findtext(f"{prefixo}nProt")
            or not item.findtext(f"{prefixo}nSeqEvento")
        ):
            continue
        try:
            leiaute.validar(etree.tostring(item))
        except (ValueError, ErroValidacaoNFe):
            continue
        sequencia = int(item.findtext(f"{prefixo}nSeqEvento") or "")
        if sequencia == int(item.findtext(f"{pedido}nSeqEvento") or ""):
            yield sequencia, item


def _prova_na_consulta(
    doc: _Doc, elemento: etree._Element, gravado: NfeEvento, *, chave: str, tp_amb: str
) -> etree._Element | None:
    """O `procEvento` da consulta que prova **este** evento: também a sequência e o conteúdo iguais."""
    nosso = detalhe_do_evento(gravado.xml_evento)
    listadas = _provas_listadas(
        doc, elemento, chave=chave, tp_amb=tp_amb, tipo_evento=gravado.tipo_evento
    )
    return next(
        (
            item
            for sequencia, item in listadas
            if sequencia == gravado.sequencia and _detalhe_do_proc(doc, item) == nosso
        ),
        None,
    )


def _detalhe_do_proc(doc: _Doc, item: etree._Element) -> bytes:
    return detalhe_do_evento(item.find(f"{{{doc.leiaute.ns}}}{doc.leiaute.evento}"))


def _reproduz_o_pedido(evento: EventoV2, detalhe: bytes) -> bool:
    """O `detEvento` registrado, de volta aos `dados` da rota, tem o hash deste pedido. Só para os eventos de conteúdo
    curto (cancelamento, carta de correção, condutor e encerramento); os outros nunca reproduzem."""
    raiz = etree.fromstring(detalhe, provas.PARSER_SEGURO)

    def campo(tag: str, no: etree._Element = raiz) -> str:
        return no.findtext(f".//{{*}}{tag}") or ""

    possiveis: list[dict[str, Any]] = []
    if evento.tipo == "cancelamento":
        possiveis = [{"justificativa": campo("xJust")}]
    elif evento.tipo == "inclusao_condutor":
        possiveis = [{"nome": campo("xNome"), "cpf": campo("CPF")}]
    elif evento.tipo == "encerramento":
        # A data é opcional no pedido.
        municipio = {"municipio_ibge": campo("cMun")}
        possiveis = [municipio, {**municipio, "data_encerramento": campo("dtEnc")}]
    elif evento.tipo == "carta_correcao":
        correcoes = [
            {
                "grupo": campo("grupoAlterado", no),
                "campo": campo("campoAlterado", no),
                "valor": campo("valorAlterado", no),
                **({"item": int(item)} if (item := campo("nroItemAlterado", no)) else {}),
            }
            for no in raiz.iterfind(".//{*}infCorrecao")
        ]
        possiveis = [{"correcoes": correcoes}]
    return any(reproduz_o_hash(evento, dados) for dados in possiveis)


async def _registro_que_reproduz(
    db: AsyncSession,
    doc: _Doc,
    documento: FiscalDocument,
    evento: EventoV2,
    elemento: etree._Element,
    *,
    tp_amb: str,
    tipo_evento: str,
) -> NfeEvento | None:
    """Para o pedido sem linha: o evento com prova, gravado aqui ou listado na consulta, com o conteúdo dele e que não é
    de antes dele. O listado ganha a linha dele, nunca a de outro conteúdo."""
    linhas = {
        linha.sequencia: linha
        for linha in await db.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo_evento
            )
            .order_by(NfeEvento.sequencia)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    for linha in linhas.values():
        if (
            linha.proc_evento is not None
            and _reproduz_o_pedido(evento, detalhe_do_evento(linha.xml_evento))
            and desde_o_pedido(evento, linha)
        ):
            return linha
    for sequencia, item in _provas_listadas(
        doc, elemento, chave=documento.chave or "", tp_amb=tp_amb, tipo_evento=tipo_evento
    ):
        detalhe = _detalhe_do_proc(doc, item)
        gravado = linhas.get(sequencia)
        # Sem XML, a linha é a de um envio daqui recusado em 631: ele não é o do evento que está lá.
        nosso = gravado if gravado is not None and gravado.xml_evento else None
        if (
            not _reproduz_o_pedido(evento, detalhe)
            or (nosso is not None and detalhe_do_evento(nosso.xml_evento) != detalhe)
            or not desde_o_pedido(
                evento,
                nosso,
                item.findtext(".//{*}dhRegEvento"),
                item.findtext(".//{*}dhEvento"),
            )
        ):
            continue
        if gravado is None:
            gravado = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=tipo_evento,
                sequencia=sequencia,
            )
            db.add(gravado)
        if nosso is None:
            gravado.ultimo_envio_em = None
        _gravar_prova(doc, documento, gravado, item)
        await db.flush()
        return gravado
    return None


def _pode_listar(
    doc: _Doc, elemento: etree._Element, tipo_evento: str, sequencia_evento: int | None
) -> bool:
    """A consulta fala deste evento, no pedido ou no retorno, com prova ou sem, ou lista um que não se lê: ele não está
    ausente. Sem a `sequencia_evento`, vale qualquer evento do `tipo_evento`."""
    ns, leiaute = doc.leiaute.ns, doc.leiaute
    proc = f"{{{ns}}}{leiaute.proc}"
    for item in elemento.iter(proc):
        if item.find(proc) is not None:
            continue  # invólucro (`xs:any`): o evento processado vem dentro, e é lido na volta dele
        for parte in (leiaute.evento, leiaute.retorno):
            inf = f"{{{ns}}}{parte}/{{{ns}}}infEvento/{{{ns}}}"
            tipo = (item.findtext(f"{inf}tpEvento") or "").strip()
            sequencia = (item.findtext(f"{inf}nSeqEvento") or "").strip().lstrip("0")
            if parte == leiaute.evento and not (tipo and sequencia):
                return True
            if tipo == tipo_evento and (
                sequencia_evento is None or sequencia == str(sequencia_evento)
            ):
                return True
    return False


async def _reconsultar_evento(
    doc: _Doc,
    referencia: str,
    idempotencia: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
) -> EventoTransporteV2Out:
    """ONB-040: a consulta da chave lista os eventos com prova → `registrado`; o autorizador conhece o documento, não
    lista o evento e a transmissão já terminou → `nao_registrado` (a mesma `idempotencia` pode ir de novo); qualquer
    outra resposta mantém `situacao_incerta`."""
    registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
    await travar(db, tenant.id, f"v2ev:{registro.id}:{idempotencia}")
    evento = await evento_obrigatorio(db, registro, idempotencia)
    if evento.estado != "situacao_incerta":
        return await _saida_evento(db, doc, evento, ja_existia=True)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    documento = await _documento(db, registro)
    assert documento is not None  # evento só é gravado para documento autorizado
    chave = documento.chave or ""
    definicao = MODELOS[doc.modelo].evento(evento.tipo)
    assert definicao is not None  # evento só é gravado com tipo do catálogo do modelo
    tipo_evento = str(definicao.codigo)
    limite = await limite_da_ausencia(db)
    elemento = await _consultar(db, doc, registro, chave, transporte_real)
    try:
        situacao = transportes_consulta.interpretar(
            doc.consulta,
            elemento,
            chave=chave,
            ambiente=tp_amb_do_contrato_v2(registro.ambiente),
        )
    except ValueError as exc:
        raise _resposta_invalida(referencia, exc) from exc

    # A trava de quem envia o evento, antes do documento, como lá: a linha não some sob uma tentativa que a esteja reservando.
    await travar(db, tenant.id, f"evento:{documento.tipo_documento}:{chave}:{tipo_evento}")
    # A consulta pode listar o cancelamento feito em outro sistema, seja qual for o evento deste pedido.
    if situacao.encerramentos:
        await travar_cancelamento(db, tenant.id, documento.tipo_documento, chave)
    documento = await _reler(db, registro)
    await reler_pedido(db, evento)
    if evento.estado != "situacao_incerta":
        # Outra requisição decidiu enquanto esta esperava a resposta (e já avisou), e pode ter apagado a linha.
        await db.commit()
        return await _saida_evento(db, doc, evento, ja_existia=True)
    assert documento is not None  # evento só é gravado para documento autorizado
    # Toda intenção é ligada antes da rede (`ligar`). Sem ligação, o serviço a apagou porque nada saiu, e o processo caiu
    # antes de desfazer o pedido.
    gravado = (
        await db.get(NfeEvento, evento.nfe_evento_id, populate_existing=True)
        if evento.nfe_evento_id
        else None
    )
    tp_amb = tp_amb_do_contrato_v2(registro.ambiente)
    if gravado is None and evento.created_at < limite:
        gravado = await _registro_que_reproduz(
            db, doc, documento, evento, elemento, tp_amb=tp_amb, tipo_evento=tipo_evento
        )
        if gravado is not None:
            ligar_pedido(evento, gravado)
    # Sem XML, a sequência é de um evento de outra origem (631): o deste pedido foi recusado, e não há o que procurar.
    alheio = gravado is not None and gravado.proc_evento is None and not gravado.xml_evento
    if gravado is not None and gravado.proc_evento is None and not alheio:
        item = _prova_na_consulta(doc, elemento, gravado, chave=chave, tp_amb=tp_amb)
        if item is not None:
            _gravar_prova(doc, documento, gravado, item)
            await db.flush()
    if gravado is not None and gravado.proc_evento is not None:
        await _marcar_registrado(db, tenant, registro, evento, gravado)
        await _gravar_estado(db, tenant, registro, documento)
    elif alheio or (
        # Com 631 gravado o autorizador já disse que o evento existe: sem a prova, continua incerto.
        (gravado is None or gravado.cstat is None)
        and situacao.protocolo_xml is not None
        and not _pode_listar(doc, elemento, tipo_evento, gravado.sequencia if gravado else None)
        and evento.created_at < limite
        # Sem linha deste pedido, conta o envio de qualquer outro do mesmo tipo.
        and (
            gravado is not None
            or not await envio_recente(
                db, documento.id, tipo_evento, limite, duplicidade=DUPLICIDADE_DE_EVENTO
            )
        )
        and await descartar_intencao_ausente(db, evento.nfe_evento_id, limite=limite)
    ):
        evento.estado = "nao_registrado"
        await db.flush()
        await _gravar_estado(db, tenant, registro, documento)
    # Depois do evento deste pedido: o cancelamento de outro sistema na mesma sequência não é o dele.
    if not protocolo_diverge(documento, situacao.protocolo):
        gravados = await gravar_eventos(db, documento, situacao.encerramentos)
        anotar_consulta(documento, situacao.cstat_consulta)
        await _gravar_estado(db, tenant, registro, documento)
        if gravados.cancelamento is not None:
            origem = Origem(tenant.api_key_prefix, f"v2.{doc.modelo}.evento.reconsultar")
            await cancelado_pela_consulta(db, documento, gravados.cancelamento, origem)
    await _auditar_evento(db, tenant, doc, evento, gravado, chave=chave, acao="evento.reconsultar")
    await db.commit()
    return await _saida_evento(db, doc, evento, ja_existia=False)


def _gravar_prova(
    doc: _Doc, documento: FiscalDocument, gravado: NfeEvento, item: etree._Element
) -> None:
    ns, leiaute = doc.leiaute.ns, doc.leiaute
    prefixo = f"{{{ns}}}{leiaute.retorno}/{{{ns}}}infEvento/{{{ns}}}"
    gravado.cstat = item.findtext(f"{prefixo}cStat")
    gravado.motivo = item.findtext(f"{prefixo}xMotivo")
    gravado.protocolo_evento = item.findtext(f"{prefixo}nProt")
    gravado.xml_evento = etree.tostring(item.find(f"{{{ns}}}{leiaute.evento}"), encoding="unicode")
    gravado.proc_evento = etree.tostring(item, encoding="unicode")
    gravado.reservado_ate = None
    if gravado.tipo_evento == TIPO_CANCELAMENTO:
        documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
    if gravado.tipo_evento == TIPO_ENCERRAMENTO:
        documento.encerrado_em = documento.encerrado_em or datetime.now(UTC)


# ---------------------------------------------------------------------------- rotas


def _rotas(doc: _Doc) -> APIRouter:
    """As rotas do contrato v2 para um documento de transporte. O corpo da emissão é o do modelo (ONB-003)."""
    router = APIRouter(prefix=f"/{doc.modelo}", tags=["contrato-v2"])
    nome = doc.nome
    Pedido = _corpo(doc.em_tags, doc.pedido)

    @router.post(
        "/documentos",
        response_model=DocumentoV2Out,
        status_code=HTTP_201,
        summary=f"Emite {nome}: numera, monta, assina, valida no XSD e transmite",
        responses={
            200: {
                "description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"
            },
            409: {"description": "Referência com outro corpo, ou tentativa anterior não final"},
            422: {"description": "Pedido inválido ou fora do leiaute"},
            504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
        },
    )
    async def emitir(
        pedido: Pedido,  # type: ignore[valid-type]
        response: Response,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        settings: Settings = Depends(get_settings),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
        cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
    ) -> DocumentoV2Out:
        return await _emitir(
            doc,
            pedido,
            response,
            idempotency_key,
            tenant=tenant,
            db=db,
            settings=settings,
            transporte_real=transporte_real,
            cota=cota,
        )

    @router.get(
        "/documentos/{referencia}",
        response_model=DocumentoV2Out,
        summary=f"Estado do {nome} com prova, sem ir à autoridade",
    )
    async def consultar(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> DocumentoV2Out:
        registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
        return await _saida(db, registro, await _documento(db, registro))

    @router.post(
        "/documentos/{referencia}/reconsultar",
        response_model=DocumentoV2Out,
        summary=f"Consulta a autoridade pela chave do {nome} e grava o veredito com prova (nunca reenvia)",
        description=DESCRICAO_RECONSULTAR,
    )
    async def reconsultar(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    ) -> DocumentoV2Out:
        return await _reconsultar(
            doc, referencia, tenant=tenant, db=db, transporte_real=transporte_real
        )

    @router.get(
        "/documentos/{referencia}/xml",
        summary=f"XML autorizado com o protocolo ({doc.proc}); em contingência, o assinado",
        response_class=Response,
        responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
    )
    async def xml(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        conteudo, _ = await _xml_do_documento(doc, referencia, tenant=tenant, db=db, com_prova=True)
        return com_sha(conteudo.encode("utf-8"), "application/xml")

    @router.get(
        "/documentos/{referencia}/pdf",
        summary=f"Representação impressa do {nome}; sem prova, com a marca de sem valor fiscal",
        response_class=Response,
        responses={
            200: {"content": {"application/pdf": {}}, "description": "PDF"},
            304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
            409: {"description": "Documento sem XML gerado"},
        },
    )
    async def pdf(
        referencia: str,
        if_none_match: str | None = Header(default=None, alias="If-None-Match"),
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        return await _pdf(doc, referencia, if_none_match, tenant=tenant, db=db)

    @router.post(
        "/documentos/{referencia}/eventos",
        response_model=EventoTransporteV2Out,
        status_code=HTTP_201,
        summary=f"Pede um evento do {nome}, com prova: {', '.join(doc.eventos)}",
        responses={
            200: {"description": "Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar"},
            409: {"description": "Idempotência com outro corpo, ou estado que não permite evento"},
            422: {"description": "Evento inexistente no modelo ou `dados` inválido"},
        },
    )
    async def pedir_evento(
        referencia: str,
        pedido: EventoTransporteV2In,
        response: Response,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    ) -> EventoTransporteV2Out:
        return await _pedir_evento(
            doc,
            referencia,
            pedido,
            response,
            tenant=tenant,
            db=db,
            transporte_real=transporte_real,
        )

    @router.post(
        "/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
        response_model=EventoTransporteV2Out,
        summary="Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)",
        responses={404: {"description": "Referência ou evento inexistente para este tenant"}},
    )
    async def reconsultar_evento(
        referencia: str,
        idempotencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    ) -> EventoTransporteV2Out:
        return await _reconsultar_evento(
            doc, referencia, idempotencia, tenant=tenant, db=db, transporte_real=transporte_real
        )

    @router.get(
        "/documentos/{referencia}/eventos",
        response_model=list[EventoTransporteV2Out],
        summary="Linha do tempo de eventos com prova",
    )
    async def listar_eventos(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> list[EventoTransporteV2Out]:
        registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
        eventos = await db.scalars(
            select(EventoV2)
            .where(EventoV2.documento_id == registro.id)
            .order_by(EventoV2.created_at, EventoV2.id)
        )
        return [await _saida_evento(db, doc, item, ja_existia=False) for item in eventos.all()]

    @router.get(
        "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        summary=f"XML do evento com o protocolo ({doc.leiaute.proc})",
        response_class=Response,
        responses={200: {"content": {"application/xml": {}}}},
    )
    async def xml_evento(
        referencia: str,
        tipo: str,
        sequencia: Sequencia,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        registro = await registro_obrigatorio(db, tenant, doc.modelo, referencia)
        definicao = MODELOS[doc.modelo].evento(tipo)
        proc = await db.scalar(
            select(NfeEvento.proc_evento).where(
                NfeEvento.fiscal_document_id == registro.fiscal_document_id,
                NfeEvento.tipo_evento == (definicao.codigo if definicao else None),
                NfeEvento.sequencia == sequencia,
            )
        )
        if proc is None:
            raise ErroDeCliente(
                CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
                detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
            )
        return com_sha(proc.encode("utf-8"), "application/xml")

    return router


router = APIRouter()
for _doc in DOCUMENTOS:
    router.include_router(_rotas(_doc))


@router.get(
    "/mdfe/nao-encerrados",
    response_model=nao_encerrados_v1.NaoEncerradosOut,
    tags=["contrato-v2"],
    summary="MDF-e não encerrados do emitente, perguntados ao autorizador (só leitura)",
    responses={
        403: {"description": "Produção não habilitada para o tenant"},
        409: {"description": "Produção ainda não disponível no v2 (ONB-106)"},
        422: {"description": "Sem certificado A1, ou CNPJ de outra base"},
        504: {"description": "Autorizador sem resposta"},
    },
)
async def mdfe_nao_encerrados(
    uf: Annotated[UF_DO_EMITENTE, Query(description="UF do emitente")],
    ambiente: Annotated[Literal["simulacao", "homologacao", "producao"], Query()],
    cnpj: Annotated[
        Cnpj | None,
        Query(description="outro estabelecimento da mesma base; omitido, o do certificado ativo"),
    ] = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nao_encerrados_v1.obter_transporte),
) -> nao_encerrados_v1.NaoEncerradosOut:
    """ONB-172. O serviço da rota v1, com o `ambiente` no vocabulário do contrato. A simulação não guarda base: responde
    sempre 112 (`nenhum`)."""
    exigir_ambiente(ambiente, settings, tenant, ModeloV2.MDFE)
    achados = await nao_encerrados_v1.consultar_emitente(
        db,
        tenant,
        _transporte(ambiente, transporte_real),
        uf=uf,
        ambiente=tp_amb_do_contrato_v2(ambiente),
        cnpj=cnpj,
        simulado=ambiente == "simulacao",
    )
    return achados.model_copy(update={"ambiente": ambiente})


__all__ = [
    "DOCUMENTOS",
    "chaves_em_contingencia",
    "com_sha",
    "conferir_dados",
    "conferir_hash",
    "estado_de",
    "evento_gravado",
    "evento_implementado",
    "evento_obrigatorio",
    "eventos_com_prova",
    "registro_acompanha_cancelamento",
    "router",
]
