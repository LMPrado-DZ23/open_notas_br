"""`/v2/recebidos/{chave}/eventos` — eventos de quem recebeu o documento (ONB-142, ONB-151 e ONB-222).

O ator interessado (110150) da NF-e é do **destinatário** ou do **transportador** (`app.nfe.ator_recebido`). Quem o recebe é o
Ambiente Nacional, e a consulta da nota é da UF, que pode não listá-lo: a ausência nela não prova nada, e a saída do evento sem
resposta é repetir o pedido, que reenvia o mesmo XML na mesma sequência.

O desacordo da prestação (610110) e o cancelamento dele (610111) são do **tomador** do CT-e, do CT-e Simplificado e do
CT-e OS (MOC CT-e 4.00 §3.7.1, §6.5 e §6.6): o documento é recebido, e por isso a rota é esta, e não a dos documentos
emitidos. O registro é o de `app.cte.evento_tomador`, o mesmo da v1; aqui ficam a `idempotencia` do contrato, o estado
com prova (ONB-031) e a reconsulta, como em `/v2/{modelo}/documentos/{referencia}/eventos`:

- `POST .../eventos` — mesma `idempotencia` e mesmo corpo devolvem o mesmo evento sem reenviar; outro corpo é 409. Sem
  resposta do autorizador o evento fica `situacao_incerta`;
- `POST .../eventos/{idempotencia}/reconsultar` — consulta a chave no autorizador, que lista os eventos com o protocolo
  (MOC CT-e 4.00 §4.5, GR09). Com prova vira `registrado`; sem registro vira `nao_registrado`, e a mesma `idempotencia`
  pode ir de novo;
- `GET .../eventos` e `GET .../eventos/{tipo}/{sequencia}/xml` — os eventos que o tenant registrou sobre o documento,
  com a prova e o XML dela, inclusive a manifestação da NF-e e o que foi pedido pela v1. Os eventos **distribuídos**
  (de outros autores) estão em `GET /v2/recebidos/{chave}`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Response
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Sequencia
from app.api.v1 import transportes_consulta
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v1.transportes_tomador import CancelamentoDesacordoIn, DesacordoIn
from app.api.v2 import transportes
from app.api.v2.documentos import _exigir_producao, _url
from app.api.v2.recebidos import (
    AmbienteDaChave,
    AmbienteV2,
    ChaveRecebida,
    InteressadoDaChave,
    ProvaEventoRecebidoOut,
    _linha,
    _nome_ambiente,
    _resposta_binaria,
    _url_evento_an,
    _xml_completo,
    certificado_do_interessado,
    obter_transporte,
    prova_do_evento,
)
from app.certificates.cofre import ErroCertificado
from app.contingencia import svc
from app.contrato_v2 import reconsulta
from app.contrato_v2.ator_interessado import DadosAtorRecebidoIn
from app.contrato_v2.modelos import EVENTOS_DO_RECEBIDO, EventoModelo, ModeloV2
from app.contrato_v2.pedido import hash_canonico
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.idempotencia import travar
from app.core.rejeicoes import com_orientacao
from app.core.retorno_de_evento import (
    AUSENTE,
    detalhe_do_evento,
    enviado_desde,
    limite_da_ausencia,
)
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.core.ufs import sigla_de
from app.cte import evento as evento_cte
from app.cte import evento_tomador as tomador
from app.cte.evento_registro import EventoRegistrado
from app.cte.evento_retorno import CSTAT_DUPLICADO
from app.db.models.documento_recebido import (
    DocumentoRecebido,
    EventoRecebido,
    PedidoEventoRecebido,
)
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import NfeEvento, NfeManifestacao
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfe import ator_recebido
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO
from app.nfe.manifestacao_servico import CSTAT_REGISTRADO as CSTAT_MANIFESTADA
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from app.recebidos import leitura_cte, repositorio

router = APIRouter(prefix="/recebidos", tags=["contrato-v2"])

HTTP_200 = 200
HTTP_201 = 201
ATOR = "ator_interessado"
#: `dados` de cada evento (o corpo da rota v1 dele) e o pedido do serviço.
_CORPOS: dict[str, tuple[type[BaseModel], Callable[[Any], Any]]] = {
    "desacordo": (DesacordoIn, lambda dados: tomador.Desacordo(dados.observacao)),
    "cancelamento_desacordo": (
        CancelamentoDesacordoIn,
        lambda dados: tomador.CancelamentoDesacordo(dados.protocolo_desacordo),
    ),
    ATOR: (DadosAtorRecebidoIn, DadosAtorRecebidoIn.autorizacao),
}
#: Definição do evento na consulta, pelo modelo do documento recebido.
_DOCUMENTOS: dict[ModeloV2, transportes._Doc] = {
    doc.modelo: doc
    for doc in transportes.DOCUMENTOS
    if doc.modelo in (ModeloV2.CTE, ModeloV2.CTEOS)
}
_PERFIS = {ModeloV2.CTE: tomador.PERFIL_CTE, ModeloV2.CTEOS: tomador.PERFIL_CTEOS}


class EventoRecebidoV2In(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tipo: str = Field(
        min_length=1,
        max_length=30,
        description="CT-e: `desacordo` ou `cancelamento_desacordo`; NF-e: `ator_interessado`",
    )
    idempotencia: str = Field(
        min_length=8,
        max_length=64,
        pattern=r"^[^/]+$",
        description="sem barra: ela vai no caminho de `.../eventos/{idempotencia}/reconsultar`",
    )
    dados: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "desacordo: `observacao` (15 a 255 caracteres); cancelamento_desacordo: `protocolo_desacordo`, o "
            "protocolo do desacordo registrado; ator_interessado: `autXML` (`CNPJ` ou `CPF`), `tpAutorizacao` (só o "
            "destinatário informa) e `ufAutor` (só se a nota não traz a UF do transportador)"
        ),
    )


class EventoRecebidoV2Out(BaseModel):
    tipo: str
    idempotencia: str
    estado: Literal["registrado", "rejeitado", "situacao_incerta", "nao_registrado"]
    ja_existia: bool = False
    sequencia: int | None = None
    prova_evento: ProvaEventoRecebidoOut
    rejeicao: dict[str, Any] | None = Field(
        default=None,
        description=(
            "a recusa do autorizador; com `situacao_incerta`, a da última tentativa, que não diz se uma anterior sem "
            "resposta foi registrada"
        ),
    )


class EventoDoRecebidoOut(BaseModel):
    """Evento que o tenant registrou, ou tentou registrar, sobre o documento recebido."""

    tipo: str
    tipo_evento: str = Field(description="`tpEvento` do leiaute")
    sequencia: int
    ambiente: AmbienteV2
    estado: Literal["registrado", "rejeitado", "situacao_incerta", "nao_registrado"]
    cstat: str | None = Field(
        description=(
            "`cStat` do desfecho; nulo é tentativa sem desfecho: um envio ficou sem resposta, e uma recusa posterior não "
            "o resolveu. 573 (NF-e) e 631 (CT-e) dizem que o evento está no autorizador, sem a prova"
        )
    )
    nova_sequencia_declarada: bool = Field(
        default=False, description="manifestação pedida com `registrar_nova_sequencia`"
    )
    prova_evento: ProvaEventoRecebidoOut


def _slug(linha: DocumentoRecebido) -> ModeloV2:
    if linha.modelo == repositorio.MODELO_CTE and leitura_cte.modelo_da_chave(linha.chave) == "67":
        return ModeloV2.CTEOS
    return ModeloV2(linha.modelo)


def _definicao(linha: DocumentoRecebido, tipo: str) -> EventoModelo:
    slug = _slug(linha)
    achado = next((item for item in EVENTOS_DO_RECEBIDO[slug] if item.tipo == tipo), None)
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"quem recebe um documento do modelo {slug} não tem o evento {tipo!r}",
        )
    return achado


def _definicao_do_pedido(linha: DocumentoRecebido, tipo: str) -> EventoModelo:
    definicao = _definicao(linha, tipo)
    if linha.modelo == repositorio.MODELO_NFE and tipo != ATOR:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a manifestação da NF-e é pedida em POST /v2/recebidos/{chave}/manifestacao",
        )
    if not definicao.implementado:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"o evento {tipo} ({definicao.codigo}) não é transmitido pelo v2",
        )
    return definicao


async def _pedido_gravado(
    db: AsyncSession, linha_id: uuid.UUID, idempotencia: str
) -> PedidoEventoRecebido | None:
    achado: PedidoEventoRecebido | None = await db.scalar(
        select(PedidoEventoRecebido)
        .where(
            PedidoEventoRecebido.documento_recebido_id == linha_id,
            PedidoEventoRecebido.idempotencia == idempotencia,
        )
        # O que está gravado agora: depois da rede, o objeto da sessão pode ser o de antes da espera.
        .execution_options(populate_existing=True)
    )
    return achado


async def _saida(
    db: AsyncSession, item: PedidoEventoRecebido, *, ja_existia: bool
) -> EventoRecebidoV2Out:
    evento = await db.get(EventoRecebido, item.evento_id) if item.evento_id else None
    # A sequência de um evento rejeitado volta a ser usada: a linha dele pode já ser de outro pedido.
    provado = evento is not None and item.estado == "registrado"
    return EventoRecebidoV2Out(
        tipo=item.tipo,
        idempotencia=item.idempotencia,
        estado=item.estado,
        ja_existia=ja_existia,
        sequencia=evento.sequencia if evento is not None else None,
        prova_evento=prova_do_evento(evento.proc_evento if evento and provado else None),
        rejeicao=com_orientacao("55" if item.tipo == ATOR else "57", item.rejeicao),
    )


def _duplicado(evento: EventoRecebido) -> bool:
    """O autorizador disse que o evento já existe (573 na NF-e, 631 no CT-e), sem dar a prova."""
    nfe = evento.tipo_evento == ator_recebido.TIPO.codigo
    return evento.cstat in (CSTAT_JA_REGISTRADO if nfe else CSTAT_DUPLICADO)


def _decidir(item: PedidoEventoRecebido, evento: EventoRecebido) -> None:
    """O estado do pedido pelo que está gravado do evento, sob a trava dele. Sem veredito, continua como estava."""
    if not evento.xml_evento or _detalhe(evento.xml_evento) != item.detalhe:
        # Só a linha recusada sem dúvida anterior dá lugar a outro conteúdo: este pedido não foi registrado.
        item.estado = "nao_registrado"
    elif evento.proc_evento is not None:
        item.estado = "registrado"
        item.rejeicao = None
    elif evento.cstat is not None and not _duplicado(evento):
        item.estado = "rejeitado"
        item.rejeicao = {"cStat": evento.cstat, "xMotivo": evento.motivo}


#: O que volta ao pedido repetido quando o novo envio não saiu.
_DO_PEDIDO_ANTERIOR = ("id", "evento_id", "detalhe", "estado", "rejeicao", "created_at")


async def _pedido_nao_saiu(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    linha_id: uuid.UUID,
    pedido: EventoRecebidoV2In,
    hash_pedido: str,
    anterior: dict[str, Any] | None,
) -> None:
    """Nada chegou ao autorizador: o pedido volta ao que era antes desta requisição (ou some, se ela o criou)."""
    await travar(db, tenant_id, f"v2rec:{linha_id}:{pedido.idempotencia}")
    atual = await _pedido_gravado(db, linha_id, pedido.idempotencia)
    if atual is None or atual.estado == "situacao_incerta":
        if atual is not None:
            await db.delete(atual)
            await db.flush()
        if anterior is not None:
            # Recriado, e não atualizado: a intenção desta tentativa, apagada, leva junto o pedido que apontava para ela.
            db.add(
                PedidoEventoRecebido(
                    tenant_id=tenant_id,
                    documento_recebido_id=linha_id,
                    tipo=pedido.tipo,
                    idempotencia=pedido.idempotencia,
                    hash_pedido=hash_pedido,
                    **anterior,
                )
            )
    await db.commit()


def _detalhe(xml_evento: str) -> str:
    if f'"{evento_cte.NS_CTE}"' in xml_evento:
        return evento_cte.detalhe_canonico(xml_evento).decode("utf-8")
    return detalhe_do_evento(xml_evento).decode("utf-8")


@router.post(
    "/{chave}/eventos",
    response_model=EventoRecebidoV2Out,
    status_code=HTTP_201,
    summary="Evento de quem recebeu o documento, com prova: desacordo (610110) e cancelamento do desacordo (610111) do "
    "tomador do CT-e; ator interessado (110150) do destinatário ou do transportador da NF-e",
    responses={
        200: {"description": "Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar"},
        409: {
            "description": "Idempotência com outro corpo, prazo vencido ou estado que não permite"
        },
        422: {"description": "Evento inexistente no modelo ou `dados` inválido"},
        504: {
            "description": "Autorizador sem resposta: no CT-e, reconsulte o evento antes de repetir; na NF-e, repita o mesmo "
            "pedido"
        },
    },
)
async def pedir_evento(
    chave: ChaveRecebida,
    pedido: EventoRecebidoV2In,
    response: Response,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    db: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> EventoRecebidoV2Out:
    exigir_escopo_de_transmissao(tenant)
    linha = await _linha(db, tenant, chave, ambiente=ambiente, interessado=interessado)
    _definicao_do_pedido(linha, pedido.tipo)
    corpo, para_servico = _CORPOS[pedido.tipo]
    dados = transportes.conferir_dados(corpo, pedido.tipo, pedido.dados)
    linha_id, tenant_id, slug = linha.id, tenant.id, _slug(linha)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant_id, f"v2rec:{linha_id}:{pedido.idempotencia}")
    existente = await _pedido_gravado(db, linha_id, pedido.idempotencia)
    if existente is not None:
        transportes.conferir_hash(existente.hash_pedido, hash_pedido)
        reenvia = existente.estado == "situacao_incerta" and existente.tipo == ATOR
        if existente.estado != "nao_registrado" and not reenvia:
            response.status_code = HTTP_200
            return await _saida(db, existente, ja_existia=True)
        # O autorizador confirmou que não tem este evento: a mesma `idempotencia` transmite de novo.
    if ambiente_fiscal(linha.ambiente) is AmbienteFiscal.PRODUCAO:
        _exigir_producao(tenant, slug)
    item = existente or PedidoEventoRecebido(
        tenant_id=tenant_id,
        documento_recebido_id=linha_id,
        tipo=pedido.tipo,
        idempotencia=pedido.idempotencia,
        hash_pedido=hash_pedido,
    )
    anterior = (
        {campo: getattr(existente, campo) for campo in _DO_PEDIDO_ANTERIOR}
        if existente is not None
        else None
    )
    enviado = False

    def ligar(evento: EventoRecebido) -> None:
        """Na transação que grava a intenção, antes da rede: a queda do processo deixa o pedido incerto, com a linha."""
        nonlocal enviado
        enviado = True
        item.evento_id = evento.id
        item.detalhe = _detalhe(evento.xml_evento or "")
        item.estado = "situacao_incerta"
        item.rejeicao = None
        # A janela de "transmissão ainda em andamento" da reconsulta conta a partir desta tentativa.
        item.created_at = datetime.now(UTC)
        db.add(item)

    async def registrar() -> EventoRegistrado:
        if pedido.tipo == ATOR:
            return await ator_recebido.registrar(
                db,
                linha,
                _xml_completo(linha),
                para_servico(dados),
                ator=tenant.api_key_prefix,
                url=await _url_evento_an(db, ambiente=linha.ambiente),
                abrir_certificado=lambda: certificado_do_interessado(
                    db, tenant, linha, evento="o ator interessado"
                ),
                transporte=transporte,
                agora=datetime.now(UTC),
                ao_reservar=ligar,
            )
        return await tomador.registrar(
            db,
            perfil=_PERFIS[slug],
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=para_servico(dados),
            ambiente=ambiente_fiscal(linha.ambiente).value,
            interessado=linha.cnpj,
            ao_reservar=ligar,
        )

    try:
        resultado = await registrar()
    except evento_cte.ErroLeiauteEventoCTe as exc:
        raise recusa_de_leiaute(exc, regra=evento_cte.REGRA_XSD) from exc
    except ErroCertificado:
        # O A1 não abriu a conexão mTLS: nada saiu, como no circuito aberto.
        await db.rollback()
        if enviado:
            await _pedido_nao_saiu(db, tenant_id, linha_id, pedido, hash_pedido, anterior)
        raise
    except ErroDeCliente as exc:
        await db.rollback()
        if not enviado or exc.codigo is CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO:
            raise
        if (
            exc.codigo is CodigoErro.EVENTO_SEQUENCIA_EM_USO
            or exc.extras.get("pode_ter_sido_processada") is False
        ):
            # Sequência ocupada por evento de outra origem, ou circuito aberto (nada saiu): a mesma `idempotencia` pode ir
            # de novo. O SOAP Fault não entra: fica sem desfecho, como a queda.
            await _pedido_nao_saiu(db, tenant_id, linha_id, pedido, hash_pedido, anterior)
            raise
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=(
                "o autorizador não confirmou o evento; repita o mesmo pedido, que sai na mesma sequência"
                if pedido.tipo == ATOR
                else "o autorizador não confirmou o evento; reconsulte o evento antes de repetir"
            ),
            pode_ter_sido_processada=True,
        ) from exc

    if enviado:
        # Antes da linha: a repetição do mesmo pedido pode estar gravando nela um desfecho mais novo que o desta tentativa.
        await db.refresh(item, with_for_update=True)
    evento = (
        await db.scalars(
            select(EventoRecebido)
            .where(
                EventoRecebido.documento_recebido_id == linha_id,
                EventoRecebido.tipo_evento == resultado.tipo_evento,
                EventoRecebido.sequencia == resultado.sequencia,
            )
            .execution_options(populate_existing=True)
        )
    ).one()
    ja_existia = not enviado and anterior is not None and anterior["estado"] == "situacao_incerta"
    if not enviado:
        # O mesmo evento já estava registrado (pela v1 ou por outra `idempotencia`): nada foi enviado agora.
        ligar(evento)
    if not resultado.aceito:
        item.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
    _decidir(item, evento)
    await db.commit()
    if ja_existia:
        # A resposta já estava gravada, e a requisição que a trouxe caiu antes de fechar o pedido: nada foi enviado.
        response.status_code = HTTP_200
    return await _saida(db, item, ja_existia=ja_existia)


async def _perguntar_nfe(
    db: AsyncSession, linha: DocumentoRecebido, transporte: TransporteSOAP
) -> reconsulta.SituacaoConsultada:
    """A situação da NF-e recebida em quem a autorizou. Confirma a transação antes da rede."""
    chave, tp_amb = linha.chave, linha.ambiente
    uf, servico = sigla_de(chave[:2]), ServicoSefaz.NFE_CONSULTA_PROTOCOLO
    na_svc = await svc.destino_da_chave(db, chave=chave, uf=uf, ambiente=tp_amb, servico=servico)
    url = (
        na_svc.url
        if na_svc is not None
        else await _url(
            db, ambiente=_nome_ambiente(tp_amb), modelo=chave[20:22], uf=uf, servico=servico
        )
    )
    await db.commit()
    try:
        return await reconsulta.consultar(transporte, url=url, chave=chave, tp_amb=tp_amb)
    except ErroSefazDefinitivo as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado. Repita a reconsulta",
            motivo=str(exc),
            retryable=True,
        ) from None
    except (ErroTransporte, ErroValidacaoNFe, reconsulta.RespostaDeOutraChave) as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta válida ({str(exc)[:300]}); nada foi gravado",
        ) from exc


@router.post(
    "/{chave}/eventos/{idempotencia}/reconsultar",
    response_model=EventoRecebidoV2Out,
    summary="Consulta no autorizador o desfecho do evento de quem recebeu o documento e grava a prova (nunca reenvia)",
)
async def reconsultar_evento(
    chave: ChaveRecebida,
    idempotencia: str,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    db: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> EventoRecebidoV2Out:
    linha = await _linha(db, tenant, chave, ambiente=ambiente, interessado=interessado)
    item = await _pedido_gravado(db, linha.id, idempotencia)
    if item is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=f"não há evento com idempotência {idempotencia} neste documento recebido",
        )
    if item.estado != "situacao_incerta":
        return await _saida(db, item, ja_existia=True)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_fiscal(linha.ambiente))
    tp_amb, tenant_id = linha.ambiente, tenant.id
    if item.tipo == ATOR:
        lida = await _perguntar_nfe(db, linha, transporte)
        trava = ator_recebido.trava_do_evento(chave)

        def procurar(evento: EventoRecebido) -> etree._Element | None:
            return ator_recebido.prova_na_consulta(lida, evento)

        def ausente(evento: EventoRecebido) -> bool:
            # Quem registra é o Ambiente Nacional, e a UF pode não listar o evento dele.
            return False

    else:
        slug = _slug(linha)
        doc = _DOCUMENTOS[slug]
        documento = doc.consulta
        trava = tomador.trava_do_evento(
            _PERFIS[slug], chave, _definicao(linha, item.tipo).codigo or ""
        )
        alvo = await transportes_consulta.destino(
            db, documento=documento, chave=chave, uf=sigla_de(chave[:2]), ambiente=tp_amb
        )
        limite = await limite_da_ausencia(db)
        await db.commit()
        elemento = await transportes_consulta.perguntar(alvo, transporte)
        try:
            situacao = transportes_consulta.interpretar(
                documento, elemento, chave=chave, ambiente=tp_amb
            )
        except ValueError as exc:
            raise consulta_sem_resposta(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=f"consulta com resposta inválida ({exc}); nada foi gravado",
            ) from exc

        # As duas tabelas têm as mesmas colunas de registro (`app.cte.evento_registro.EventoGravado`).
        def procurar(evento: EventoRecebido) -> etree._Element | None:
            return transportes._prova_na_consulta(
                doc, elemento, cast(NfeEvento, evento), chave=chave, tp_amb=tp_amb
            )

        def ausente(evento: EventoRecebido) -> bool:
            return situacao.protocolo_xml is not None and not transportes._pode_listar(
                doc, elemento, evento.tipo_evento, evento.sequencia
            )

    # A mesma trava de quem envia o evento: a prova não disputa a linha com o desfecho de outra tentativa.
    await travar(db, tenant_id, trava)
    await db.refresh(item, with_for_update=True)
    evento = await db.get(
        EventoRecebido, item.evento_id, populate_existing=True, with_for_update=True
    )
    if item.estado != "situacao_incerta":
        # Outra requisição decidiu enquanto esta esperava a resposta.
        await db.commit()
        return await _saida(db, item, ja_existia=True)
    assert evento is not None  # ligado antes da rede (`ligar`)
    _decidir(item, evento)
    if item.estado == "situacao_incerta":
        prova = procurar(evento)
        if prova is not None:
            _gravar_prova(evento, prova)
            _decidir(item, evento)
        elif (
            evento.cstat is None
            and ausente(evento)
            and await _sem_envio_recente(db, evento, limite)
        ):
            # Com 631 gravado o autorizador já disse que o evento existe: sem a prova, continua incerto.
            item.estado = "nao_registrado"
            # A linha fica (os pedidos e a lista a leem), marcada: a próxima recusa deste evento volta a ser final.
            evento.motivo = AUSENTE
    await auditoria.registrar(
        db,
        acao="v2.recebidos.evento.reconsultar",
        recurso_tipo="evento_recebido",
        ator=tenant.api_key_prefix,
        tenant_id=tenant_id,
        recurso_id=chave,
        resultado=item.estado,
        detalhe={
            "chave": chave,
            "tipo_evento": evento.tipo_evento,
            "sequencia": evento.sequencia,
            "cstat": evento.cstat,
            "idempotency_key": idempotencia,
        },
    )
    await db.commit()
    return await _saida(db, item, ja_existia=False)


async def _sem_envio_recente(db: AsyncSession, evento: EventoRecebido, limite: datetime) -> bool:
    """Nenhum envio deste evento, da `/v1` ou de qualquer pedido, é posterior ao `limite` da consulta."""
    if enviado_desde(evento, limite) or (
        evento.reservado_ate is not None and evento.reservado_ate > datetime.now(UTC)
    ):
        return False
    recentes = await db.scalar(
        select(func.count())
        .select_from(PedidoEventoRecebido)
        .where(
            PedidoEventoRecebido.evento_id == evento.id,
            PedidoEventoRecebido.created_at >= limite,
        )
    )
    return not recentes


def _gravar_prova(evento: EventoRecebido, prova: etree._Element) -> None:
    dados = prova_do_evento(etree.tostring(prova, encoding="unicode"))
    evento.cstat = dados.cStat
    evento.motivo = dados.xMotivo
    evento.protocolo_evento = dados.nProt
    evento.xml_evento = etree.tostring(prova[0], encoding="unicode")
    evento.proc_evento = etree.tostring(prova, encoding="unicode")


async def _registros(
    db: AsyncSession, linha: DocumentoRecebido
) -> list[NfeManifestacao | EventoRecebido]:
    """Os eventos do tenant sobre o documento, do mais antigo para o mais novo; na NF-e, primeiro as manifestações."""
    gravados: list[NfeManifestacao | EventoRecebido] = []
    if linha.modelo == repositorio.MODELO_NFE:
        gravados.extend(
            await db.scalars(
                select(NfeManifestacao)
                .where(
                    NfeManifestacao.tenant_id == linha.tenant_id,
                    NfeManifestacao.chave == linha.chave,
                    NfeManifestacao.ambiente == linha.ambiente,
                )
                .order_by(NfeManifestacao.enviado_em, NfeManifestacao.id)
            )
        )
    gravados.extend(
        await db.scalars(
            select(EventoRecebido)
            .where(EventoRecebido.documento_recebido_id == linha.id)
            .order_by(EventoRecebido.created_at, EventoRecebido.id)
        )
    )
    return gravados


async def _ausentes(db: AsyncSession, linha: DocumentoRecebido) -> set[uuid.UUID]:
    """Eventos que a reconsulta deu por não registrados e que nenhum outro pedido mantém em dúvida."""
    pedidos = (
        await db.execute(
            select(PedidoEventoRecebido.evento_id, PedidoEventoRecebido.estado).where(
                PedidoEventoRecebido.documento_recebido_id == linha.id
            )
        )
    ).all()
    incertos = {evento_id for evento_id, estado in pedidos if estado == "situacao_incerta"}
    return {evento_id for evento_id, estado in pedidos if estado == "nao_registrado"} - incertos


def _item(
    linha: DocumentoRecebido,
    registro: NfeManifestacao | EventoRecebido,
    ausentes: set[uuid.UUID],
) -> EventoDoRecebidoOut:
    tipo = next(
        item.tipo
        for item in EVENTOS_DO_RECEBIDO[_slug(linha)]
        if item.codigo == registro.tipo_evento
    )
    estado: Literal["registrado", "rejeitado", "situacao_incerta", "nao_registrado"]
    if isinstance(registro, NfeManifestacao):
        # A recusa não deixa linha: o que não é registro é tentativa sem resposta ou 573 (`manifestacao_servico`).
        prova = prova_do_evento(registro.proc_evento, manifestacao=registro)
        estado = "registrado" if registro.cstat in CSTAT_MANIFESTADA else "situacao_incerta"
    else:
        prova = prova_do_evento(registro.proc_evento)
        if registro.proc_evento is not None:
            estado = "registrado"
        elif registro.cstat is None:
            estado = "nao_registrado" if registro.id in ausentes else "situacao_incerta"
        elif _duplicado(registro):
            estado = "situacao_incerta"
        else:
            estado = "rejeitado"
    return EventoDoRecebidoOut(
        tipo=tipo,
        tipo_evento=registro.tipo_evento,
        sequencia=registro.sequencia,
        ambiente=_nome_ambiente(linha.ambiente),
        estado=estado,
        cstat=registro.cstat,
        nova_sequencia_declarada=isinstance(registro, NfeManifestacao)
        and registro.sequencia_declarada,
        prova_evento=prova,
    )


@router.get(
    "/{chave}/eventos",
    response_model=list[EventoDoRecebidoOut],
    summary="Eventos que o tenant registrou sobre o documento recebido (manifestação, ator interessado, desacordo), com prova",
)
async def listar_eventos(
    chave: ChaveRecebida,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    db: Annotated[AsyncSession, Depends(get_session)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> list[EventoDoRecebidoOut]:
    linha = await _linha(db, tenant, chave, ambiente=ambiente, interessado=interessado)
    ausentes = await _ausentes(db, linha)
    return [_item(linha, registro, ausentes) for registro in await _registros(db, linha)]


@router.get(
    "/{chave}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoNFe ou procEventoCTe), com ETag e X-Sha256",
    response_class=Response,
    responses={
        200: {"content": {"application/xml": {}}, "description": "o evento assinado e o registro"},
        409: {"description": "Não há esse evento registrado com prova"},
    },
)
async def xml_evento(
    chave: ChaveRecebida,
    tipo: str,
    sequencia: Sequencia,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    db: Annotated[AsyncSession, Depends(get_session)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> Response:
    linha = await _linha(db, tenant, chave, ambiente=ambiente, interessado=interessado)
    codigo = _definicao(linha, tipo).codigo
    proc = next(
        (
            registro.proc_evento
            for registro in await _registros(db, linha)
            if (registro.tipo_evento, registro.sequencia) == (codigo, sequencia)
        ),
        None,
    )
    if proc is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
        )
    return _resposta_binaria(proc.encode("utf-8"), "application/xml", None)


__all__ = ["router"]
