"""`/v2/bpe/documentos` — o BP-e (modelo 63) no envelope único do contrato v2 (ONB-003, ONB-210).

Mesmas rotas e mesmo vocabulário do `/v2/{modelo}/documentos` da NF-e; o corpo é o do BP-e (`app.bpe.pedido`). Este
router é incluído **antes** do genérico, e as rotas genéricas que ele não define (inutilização, séries, status,
contingência) respondem `409 CAPACIDADE_INDISPONIVEL` para o BP-e.

ONB atendidos, cada um com teste que cita o id (`tests/test_bpe_v2.py`):

- **ONB-010 a 013**: tributos e valores vêm prontos; o serviço confere (NBR 5891, somas e regras do MOC §5.3) e
  recusa, nunca corrige;
- **ONB-020/021**: idempotência por `referencia` com hash canônico do pedido; tentativa nova de pedido que terminou
  sem bilhete (`rejeitado`, `erro_envio`) usa outra referência com `substitui_referencia`;
- **ONB-022/023**: número do emissor, por identidade, série e ambiente; a tentativa nova reaproveita o número da
  rejeitada (MOC BP-e 1.00b §4.1: o BP-e rejeitado é "descartado, não sendo armazenado no Banco de Dados podendo ser
  corrigido e novamente transmitido");
- **ONB-030 a 033**: `autorizado` só com prova completa — cStat 100/150, `nProt` de **15** dígitos (§8.5), a chave
  deste bilhete, `tpAmb` igual ao pedido e `dhRecbto`; sem prova, `situacao_incerta`;
- **ONB-040/041/052**: eventos do registro do motor (cancelamento, não embarque, alteração de poltrona, excesso de
  bagagem, vinculação do pagamento e o cancelamento dela, fornecimento não realizado) idempotentes por
  `idempotencia`, com o `procEventoBPe` por rota;
- **ONB-050/051**: `bpeProc` com `ETag`/`X-Sha256` e DABPE em PDF;
- **ONB-060**: aviso de webhook a cada mudança de estado;
- **ONB-070/074**: `simulacao` (autorizador em processo), `homologacao`, e `producao` recusada até a homologação
  real (habilitação do modelo e escopo `producao` conferidos antes).

Escrita depois da rede: o serviço relê o documento fiscal com trava (`app.bpe.servico`) e só depois esta rota retoma
a trava da referência v2 e relê o registro — a ordem das travas é sempre documento fiscal, depois registro v2.
"""

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from lxml import etree
from pydantic import AwareDatetime, Field, create_model
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import bpe
from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import (
    A_RECONSULTAR,
    CODIGO_CANCELAMENTO,
    COM_XML,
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
    evento_cabe,
    evento_de_outro_pedido,
    evento_sem_desfecho,
    exigir_ambiente,
    fechar_cancelamento,
    linha_do_pedido,
    nao_consta_a_confirmar,
    pedido_anterior,
    reconferir_no_envio,
    refletir_cancelamento,
    registro_da_emissao,
    registro_obrigatorio,
    travar_linhas,
    verificar_cota,
)
from app.bpe import ErroBPe, gerador, gerador_ta, gerador_tm, pedido_ta, pedido_tm, servico
from app.bpe.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA, NUMERO_GUARDADO_NO_AUTORIZADOR
from app.bpe.consulta import CSTAT_CANCELADA, CSTAT_NAO_CONSTA
from app.bpe.pedido import DocumentoBPeIn, EmitenteBPeIn, conferir
from app.bpe.simulador import URL_SIMULADOR, SefazSimuladaBPe
from app.bpe.variante import COMUM, TA, TM, Variante
from app.cadastro.logos import logo_do_emitente
from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import prova as provas
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import REFERENCIA, CalculoIn, hash_canonico
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.contrato_v2.venda import conferir_venda, outra_nota_da_venda, travar_anterior
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.retorno_de_evento import ligar_pedido, limite_da_ausencia, nada_saiu, registrar_pedido
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import situacao_do_documento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import avisos_do_xml

NS = bpe.NS
HTTP_200 = 200
HTTP_201 = 201
_PARSER = provas.PARSER_SEGURO


class PedidoV2Base(Estrito):
    """Envelope do pedido de emissão no contrato v2 (tags do leiaute + sufixo de unidade); o `emitente` e o
    `documento` têm o tipo de cada variante nas subclasses (`pedido_v2_in`)."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description="tentativa anterior que terminou sem bilhete (rejeitado ou erro de envio)",
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    serie: int = Field(default=1, ge=0, le=999)
    emitente: Any
    documento: Any
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


def pedido_v2_in(
    nome: str, emitente_in: type[Estrito], documento_in: type[Estrito]
) -> type[PedidoV2Base]:
    """Corpo do pedido de emissão de cada variante: o envelope do contrato v2 com o leiaute dela."""

    # `create_model` com o nome final: classe criada aqui dentro sairia no OpenAPI com o nome interno da função.
    return create_model(
        nome,
        __base__=PedidoV2Base,
        __module__=__name__,
        emitente=(emitente_in, ...),
        documento=(documento_in, ...),
    )


PedidoBPeV2In = pedido_v2_in("PedidoBPeV2In", EmitenteBPeIn, DocumentoBPeIn)


# ----------------------------------------------------------------------------------- prova


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """`infProt` do `bpeProc`; campo ausente vira `None` (ONB-032)."""
    prova = provas.prova_vazia()
    if not xml_autorizado:
        return prova
    inf = etree.fromstring(xml_autorizado.encode("utf-8"), _PARSER).find(f".//{{{NS}}}infProt")
    if inf is None:
        # Dado do banco, não invariante do código: sem `infProt` não há prova (e `prova_completa` a recusa).
        return prova
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", "chBPe"),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        prova[campo] = (inf.findtext(f"{{{NS}}}{tag}") or "").strip() or None
    return prova


def prova_completa(prova: dict[str, str | None], *, tp_amb: str, chave: str | None) -> bool:
    """ONB-031 para o BP-e: cStat 100/150, `nProt` de 15 dígitos, a chave **deste** documento, `tpAmb` e `dhRecbto`."""
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(re.fullmatch(r"[0-9]{15}", prova["nProt"] or ""))
        and prova["chave"] == chave
        and prova["tpAmb"] == tp_amb
        and provas.instante(prova["dhRecbto"]) is not None
    )


def _estado(documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Desfecho da transmissão no vocabulário da ONB-030 (o BP-e não tem denegação nem lote em processamento).

    A ONB-030 não tem estado de substituição: o bilhete substituído (situação 102) é, como o cancelado, "Documento
    Inválido - Sem Valor Fiscal" (MOC BP-e 1.00b §11.3) e sai `cancelado`, com a prova da autorização.
    """
    if documento.xml_autorizado:
        if documento.cancelado_em is not None or servico.foi_substituido(documento):
            return "cancelado"
        prova = extrair_prova(documento.xml_autorizado)
        return (
            "autorizado"
            if prova_completa(prova, tp_amb=_tp(registro), chave=documento.chave)
            else "situacao_incerta"
        )
    if documento.codigo_status in CSTAT_INCERTA | {servico.SEM_CONFIRMACAO}:
        return "situacao_incerta"
    return "rejeitado"


def _tp(registro: DocumentoV2) -> str:
    return tp_amb_do_contrato_v2(registro.ambiente)


async def _documento(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    if registro.fiscal_document_id is None:
        return None
    return await db.get(FiscalDocument, registro.fiscal_document_id)


async def _saida(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
) -> DocumentoV2Out:
    prova = extrair_prova(documento.xml_autorizado if documento else None)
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
        rejeicao=registro.rejeicao,
        leiaute=bpe.LEIAUTE,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        sequencia_aviso=registro.sequencia_aviso,
        avisos=avisos_do_xml(documento.xml_assinado if documento else None),
    )


def dados_do_envelope(dados: dict[str, str]) -> dict[str, Any]:
    """`dados` do envelope v2 (texto) para o registro de eventos: `*_cents` só com dígitos `0-9` vira inteiro."""
    return {
        chave: int(valor)
        if chave.endswith("_cents") and valor.isascii() and valor.isdigit()
        else valor
        for chave, valor in dados.items()
    }


def _simulacao(registro: DocumentoV2) -> bool:
    return registro.ambiente == "simulacao"


async def _url(
    db: AsyncSession, registro: DocumentoV2, uf: str, servico_sefaz: ServicoSefaz
) -> str:
    if _simulacao(registro):
        return URL_SIMULADOR
    return await servico.url_servico(db, uf=uf, ambiente=_tp(registro), servico=servico_sefaz)


def montar_router(
    modelo: ModeloV2,
    variante: Variante,
    corpo_in: type[PedidoV2Base],
    conferir: Callable[..., Any],
    gerar: Callable[..., Any],
) -> APIRouter:
    """Rotas `/v2/<modelo>/documentos` de uma variante; o corpo, o XSD e o serviço mudam, o resto é do contrato."""
    router = APIRouter(prefix=f"/{modelo}", tags=["contrato-v2"])
    nome = variante.nome
    if TYPE_CHECKING:  # o tipo em tempo de execução é `corpo_in`; para o mypy, o envelope comum

        class PedidoIn(PedidoV2Base):
            pass

    else:
        PedidoIn = corpo_in

    def _circuito(registro: DocumentoV2, uf: str, operacao: str) -> str:
        # A simulação não abre (nem fecha) o circuito do autorizador real da UF.
        if _simulacao(registro):
            return f"simulador:{operacao}"
        return servico.circuito(uf, variante, ambiente=registro.ambiente)

    # ----------------------------------------------------------------------------------- emissão

    async def _retomar(db: AsyncSession, registro: DocumentoV2) -> None:
        """Depois da rede: o documento fiscal e o registro relidos com trava, nessa ordem, para gravar o estado sobre o que
        está no banco agora. São as últimas da ordem única (`app.contrato_v2.venda`): a consultiva da referência vem antes."""
        await travar_linhas(db, registro)

    async def _numero_reaproveitado(
        db: AsyncSession,
        tenant: Tenant,
        pedido: PedidoIn,
    ) -> int | None:
        """ONB-021/022: confere a tentativa anterior e devolve o número dela, se ainda puder ser usado."""
        if pedido.substitui_referencia is None:
            return None
        raiz = await travar_anterior(db, tenant, modelo, pedido.substitui_referencia)
        anterior = await buscar_registro(db, tenant, modelo, pedido.substitui_referencia)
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
        await conferir_venda(db, tenant, modelo, raiz, ambiente=pedido.ambiente)
        documento = await _documento(db, anterior)
        ja_reaproveitado = await db.scalar(
            select(DocumentoV2.id).where(
                DocumentoV2.tenant_id == tenant.id,
                DocumentoV2.modelo == str(modelo),
                DocumentoV2.substitui_referencia == anterior.referencia,
            )
        )
        # Rejeição não consome o número no autorizador (MOC BP-e 1.00b §4.1); a mesma identidade, série e ambiente.
        if (
            documento is None
            or ja_reaproveitado is not None
            or documento.protocolo
            # O autorizador guardou este número: o bilhete já está cancelado (218) ou substituído (224) na base, a
            # resposta foi a situação 101/102, ou o 539 mostrou que o número é de outro bilhete (nem o 217 da nossa
            # chave o libera). Não volta: a tentativa nova recebe número novo.
            or documento.codigo_status in NUMERO_GUARDADO_NO_AUTORIZADOR
            or documento.serie != str(pedido.serie)
            or anterior.ambiente != pedido.ambiente
            # A numeração é por CNPJ do emitente (filial): o número rejeitado de uma não sai na sequência de outra.
            or (documento.chave or "")[6:20] != pedido.emitente.CNPJ
        ):
            return None
        return int(documento.numero or 0) or None

    @router.post(
        "/documentos",
        dependencies=[Depends(tolerar_texto)],
        response_model=DocumentoV2Out,
        status_code=HTTP_201,
        summary="Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)",
        responses={
            200: {
                "description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"
            },
            409: {"description": "Referência com outro corpo, capacidade fora desta entrega"},
            422: {"description": "Pedido inválido, regra do leiaute, tributo ou total divergente"},
            504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
        },
    )
    async def emitir(
        pedido: PedidoIn,
        response: Response,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        settings: Settings = Depends(get_settings),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
        cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
    ) -> DocumentoV2Out:
        if idempotency_key != pedido.referencia:
            raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
        exigir_ambiente(pedido.ambiente, settings, tenant, modelo)
        exigir_escopo_de_transmissao(tenant)

        dados = pedido.model_dump(mode="json", exclude_none=True)
        hash_pedido = hash_canonico(dados)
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
            return await _saida(db, existente, await _documento(db, existente), ja_existia=True)
        exigir_inteiros(pedido)

        # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi`, validade e a regra do `vTotDFe` (NT 2027.001 §6).
        momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
        servico.exigir_cnpjs_vigentes(
            pedido.emitente,
            pedido.documento,
            ambiente=tp_amb_do_contrato_v2(pedido.ambiente),
            dh_emissao=momento,
            variante=variante,
        )
        totais = conferir(
            pedido.emitente, pedido.documento, dh_emissao=momento, ambiente=pedido.ambiente
        )
        numero = await _numero_reaproveitado(db, tenant, pedido)
        await verificar_cota(cota, tenant)
        certificado = await servico.certificado_do_emitente(db, tenant, pedido.emitente.CNPJ)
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
        url = await _url(db, registro, uf, variante.servico_sefaz)
        db.add(registro)
        await db.flush()
        documento = await servico.gerar_documento(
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
            gerar=gerar,
            em_voo=True,
        )
        registro.fiscal_document_id = documento.id
        registro.estado = "processando"
        # Gravado antes do envio: um timeout vira `situacao_incerta` reconsultável, nunca "autorizado" sem prova.
        await db.commit()

        transporte = (
            SefazSimuladaBPe(pedido.cenario_simulacao or "autorizar")
            if _simulacao(registro)
            else transporte_real
        )
        await reconferir_no_envio(db, tenant, registro, documento)
        try:
            await servico.transmitir(
                db,
                documento,
                transporte=transporte,
                url=url,
                circuito=_circuito(registro, uf, "bpe"),
            )
        except CircuitoAberto as exc:
            await _retomar(db, registro)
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
            await _retomar(db, registro)
            registro.estado = _estado(documento, registro)
            await avisar(db, tenant, registro)
            await db.commit()
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_TIMEOUT,
                detalhe=str(exc) or "o autorizador não respondeu depois do envio",
                pode_ter_sido_processada=True,
                referencia=pedido.referencia,
            ) from exc

        await _retomar(db, registro)
        registro.estado = _estado(documento, registro)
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
        await avisar(db, tenant, registro)
        await db.commit()
        return await _saida(db, registro, documento)

    # ----------------------------------------------------------------------------------- consulta

    @router.get(
        "/documentos/{referencia}",
        response_model=DocumentoV2Out,
        summary="Estado do BP-e com prova, sem ir à autoridade",
    )
    async def consultar(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> DocumentoV2Out:
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        return await _saida(db, registro, await _documento(db, registro))

    @router.post(
        "/documentos/{referencia}/reconsultar",
        response_model=DocumentoV2Out,
        summary="Consulta a autoridade agora e grava o veredito (nunca reenvia)",
        description=DESCRICAO_RECONSULTAR,
    )
    async def reconsultar(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    ) -> DocumentoV2Out:
        # Sem trava antes da rede: a ordem das travas é documento fiscal (relido pelo serviço depois da resposta), depois
        # registro v2 (`_retomar`). O estado é decidido de novo sobre o que estiver gravado.
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
        documento = await _documento(db, registro)
        a_decidir = A_RECONSULTAR | {"cancelamento_pendente"}
        if await evento_sem_desfecho(db, registro):
            # Evento sem desfecho num bilhete autorizado: a consulta traz a prova dele, ou mostra que não está lá.
            a_decidir = a_decidir | {"autorizado", "cancelado"}
        if nao_consta_a_confirmar(registro):
            a_decidir = a_decidir | {"erro_envio"}
        if registro.estado not in a_decidir or documento is None:
            return await _saida(db, registro, documento)
        uf = servico.uf_do_documento(documento)
        url = await _url(db, registro, uf, ServicoSefaz.BPE_CONSULTA)
        transporte = SefazSimuladaBPe() if _simulacao(registro) else transporte_real
        limite = await limite_da_ausencia(db)
        try:
            situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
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
        await _retomar(db, registro)
        anterior = registro.estado
        if registro.estado not in a_decidir:
            # Outra transação concluiu a referência enquanto esta esperava a resposta: o veredito gravado fica.
            await db.commit()
            return await _saida(db, registro, documento)
        if documento.xml_autorizado:
            registro.estado = _estado(documento, registro)
            registro.rejeicao = None
            await decidir_cancelamentos(
                db,
                tenant,
                registro,
                documento,
                ausente=situacao.cstat in CSTAT_AUTORIZADA
                and all(item.tipo != CODIGO_CANCELAMENTO for item in situacao.eventos),
                listados=(
                    [(item.tipo, item.sequencia) for item in situacao.eventos]
                    if situacao.cstat in CSTAT_AUTORIZADA | {CSTAT_CANCELADA}
                    else None
                ),
                limite=limite,
            )
        elif situacao.cstat == CSTAT_NAO_CONSTA and not emissao_pode_estar_ativa(registro):
            # "Não consta" depois que a emissão terminou: nada chegou à autoridade; a tentativa pode ser substituída.
            registro.estado = "erro_envio"
            registro.rejeicao = {"cStat": situacao.cstat, "xMotivo": situacao.motivo}
        elif anterior == "erro_envio" and situacao.cstat in CSTAT_AUTORIZADA | {CSTAT_CANCELADA}:
            # O "não consta" foi desmentido, mas a prova ainda não veio: o bilhete existe.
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
            detalhe={
                "chave": documento.chave,
                "cstat": situacao.cstat,
                "idempotency_key": referencia,
            },
        )
        await db.commit()
        return await _saida(db, registro, documento)

    def _xml(corpo: bytes) -> Response:
        resumo = hashlib.sha256(corpo).hexdigest()
        return Response(
            content=corpo,
            media_type="application/xml",
            headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
        )

    async def _prova_gravada(
        db: AsyncSession, tenant: Tenant, referencia: str
    ) -> tuple[DocumentoV2, str]:
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        documento = await _documento(db, registro)
        if registro.estado not in COM_XML or documento is None or not documento.xml_autorizado:
            raise ErroDeCliente(
                CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {registro.estado}"
            )
        return registro, documento.xml_autorizado

    if variante.raiz_proc is not None:

        @router.get(
            "/documentos/{referencia}/xml",
            summary=f"XML autorizado com o protocolo ({variante.raiz_proc})",
            responses={
                200: {"content": {"application/xml": {}}},
                409: {"description": "Sem prova"},
            },
        )
        async def xml_documento(
            referencia: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            _, xml_autorizado = await _prova_gravada(db, tenant, referencia)
            return _xml(xml_autorizado.encode("utf-8"))

    else:

        @router.get(
            "/documentos/{referencia}/protocolo",
            summary=f"protBPe: a prova de autorização do {nome} (o pacote oficial não traz XSD do processado)",
            responses={
                200: {"content": {"application/xml": {}}},
                409: {"description": "Sem prova"},
            },
        )
        async def protocolo_documento(
            referencia: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            _, xml_autorizado = await _prova_gravada(db, tenant, referencia)
            return _xml(xml_autorizado.encode("utf-8"))

        @router.get(
            "/documentos/{referencia}/xml-assinado",
            summary=f"{variante.raiz} assinado, como foi transmitido",
            responses={200: {"content": {"application/xml": {}}}},
        )
        async def xml_assinado_documento(
            referencia: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            registro = await registro_obrigatorio(db, tenant, modelo, referencia)
            documento = await _documento(db, registro)
            if documento is None:
                raise ErroDeCliente(
                    CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
                    detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
                )
            return _xml((documento.xml_assinado or "").encode("utf-8"))

    if variante is not TM:

        @router.get(
            "/documentos/{referencia}/pdf",
            summary="DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)",
            response_class=Response,
            responses={
                200: {"content": {"application/pdf": {}}, "description": "PDF"},
                304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
                409: {"description": "Documento sem XML gerado"},
            },
        )
        async def pdf_documento(
            referencia: str,
            formato: Literal["dabpe"] | None = Query(default=None, description="só dabpe"),
            if_none_match: str | None = Header(default=None, alias="If-None-Match"),
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            registro = await registro_obrigatorio(db, tenant, modelo, referencia)
            documento = await _documento(db, registro)
            if documento is None or not (documento.xml_autorizado or documento.xml_assinado):
                raise ErroDeCliente(
                    CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
                    detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
                )
            try:
                pdf = await gerar_pdf(
                    gerar_representacao,
                    "bpe",
                    servico.xml_da_representacao(documento),
                    formato=formato or "dabpe",
                    simulacao=_simulacao(registro),
                    situacao=await situacao_do_documento(db, documento),
                    logo=await logo_do_emitente(
                        db, tenant.id, servico.xml_da_representacao(documento)
                    ),
                )
            except ErroRepresentacao as exc:
                raise ErroDeCliente(
                    CodigoErro.REPRESENTACAO_BLOQUEADA,
                    detalhe=f"não foi possível gerar o PDF: {exc}",
                ) from exc
            resumo = hashlib.sha256(pdf).hexdigest()
            cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
            if if_none_match == cabecalhos["ETag"]:
                return Response(status_code=304, headers=cabecalhos)
            return Response(content=pdf, media_type="application/pdf", headers=cabecalhos)

    # ----------------------------------------------------------------------------------- eventos

    def _prova_evento(proc: str | None) -> ProvaEventoOut:
        if not proc:
            return ProvaEventoOut()
        raiz = etree.fromstring(proc.encode("utf-8"), _PARSER)

        def campo(caminho: str) -> str | None:
            return (raiz.findtext(caminho) or "").strip() or None

        retorno = f"{{{NS}}}retEventoBPe/{{{NS}}}infEvento/{{{NS}}}"
        return ProvaEventoOut(
            cStat=campo(f"{retorno}cStat"),
            xMotivo=campo(f"{retorno}xMotivo"),
            nProt=campo(f"{retorno}nProt"),
            tpEvento=campo(f"{{{NS}}}eventoBPe/{{{NS}}}infEvento/{{{NS}}}tpEvento"),
            nSeqEvento=campo(f"{{{NS}}}eventoBPe/{{{NS}}}infEvento/{{{NS}}}nSeqEvento"),
            dhRegEvento=campo(f"{retorno}dhRegEvento"),
        )

    async def _saida_evento(db: AsyncSession, item: EventoV2, *, ja_existia: bool) -> EventoV2Out:
        registrado = await linha_do_pedido(db, item)
        return EventoV2Out(
            tipo=item.tipo,
            idempotencia=item.idempotencia,
            estado=item.estado,
            ja_existia=ja_existia,
            sequencia=registrado.sequencia if registrado else None,
            prova_evento=_prova_evento(registrado.proc_evento if registrado else None),
            rejeicao=item.rejeicao,
        )

    @router.post(
        "/documentos/{referencia}/eventos",
        response_model=EventoV2Out,
        status_code=HTTP_201,
        summary=(
            "Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por "
            "`idempotencia` (ONB-040/041)"
        ),
    )
    async def pedir_evento(
        referencia: str,
        pedido: EventoV2In,
        response: Response,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    ) -> EventoV2Out:
        exigir_escopo_de_transmissao(tenant)
        if MODELOS[modelo].evento(pedido.tipo) is None:
            raise ErroDeCliente(
                CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
                detalhe=(
                    f"o {nome} não tem o evento {pedido.tipo!r} do emitente "
                    f"({variante.fonte_da_recusa(pedido.tipo)})"
                ),
            )
        definicao = servico.tipo_disponivel(pedido.tipo, variante)
        dados = dados_do_envelope(pedido.dados)
        assert definicao.campos is not None  # `tipo_disponivel` só devolve tipo com montador
        try:
            # Os campos do `detEvento` conferidos antes de gravar o pedido: recusa de leiaute não deixa evento pendente.
            definicao.campos(dados)
        except ErroBPe as exc:
            raise servico.recusa_de_leiaute(exc) from exc
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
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
                return await _saida_evento(db, item, ja_existia=True)
            # Sem desfecho: o mesmo pedido reenvia a mesma intenção (um 631 depois dela vale como aceite).
        if primeira and not evento_cabe(registro.estado, pedido.tipo):
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"{pedido.tipo} pede BP-e autorizado; estado atual: {registro.estado}",
            )
        documento = await _documento(db, registro)
        assert documento is not None  # `autorizado` (ou evento já pedido) só existe com documento
        uf = servico.uf_do_documento(documento)
        url = await _url(db, registro, uf, ServicoSefaz.BPE_RECEPCAO_EVENTO)
        # O documento e o registro antes do pedido: gravá-lo já trava o registro (chave estrangeira), e dois pedidos se
        # esperariam.
        await _retomar(db, registro)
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
        await db.commit()
        tentativa = item.created_at
        transporte = SefazSimuladaBPe() if _simulacao(registro) else transporte_real
        evento_v2 = item

        #: A intenção desta tentativa foi gravada (logo antes da rede): recusa do serviço antes disso não saiu.
        gravou: list[bool] = []

        def ligar(intencao: NfeEvento) -> None:
            ligar_pedido(evento_v2, intencao)
            gravou.append(True)

        # O processo pode ter caído depois de o serviço gravar o desfecho e antes de o `EventoV2` ser fechado: o evento
        # ligado à intenção é o que vale, e repetir o pedido não registra outro (excesso de bagagem e alteração de
        # poltrona têm várias sequências).
        resultado = (
            await servico.evento_ja_desfechado(db, item.nfe_evento_id, documento, definicao)
            if item.nfe_evento_id is not None
            else None
        )
        try:
            if resultado is None:
                resultado = await servico.registrar_evento(
                    db,
                    tenant=tenant,
                    documento=documento,
                    definicao=definicao,
                    dados=dados,
                    transporte=transporte,
                    url=url,
                    ao_registrar_intencao=ligar,
                )
        except (ErroCertificado, ErroDeCliente) as exc:
            if not (nada_saiu(exc) or (isinstance(exc, ErroDeCliente) and not gravou)):
                raise
            # O A1 não abriu a conexão mTLS, ou o serviço recusou antes de gravar a intenção (sem certificado ativo,
            # outro pedido em voo): nada saiu, como no circuito aberto.
            if primeira:
                await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
            else:
                await _retomar_evento(db, tenant, registro, item)
            await fechar_cancelamento(db, tenant, registro, antes=antes)
            await db.commit()
            raise
        except CircuitoAberto as exc:
            if primeira:
                # Nada saiu nesta nem em outra tentativa: o bilhete segue como estava.
                await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
            else:
                await _retomar_evento(db, tenant, registro, item)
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
            await _retomar_evento(db, tenant, registro, item)
            await fechar_cancelamento(db, tenant, registro, antes=antes)
            await db.commit()
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_TIMEOUT,
                detalhe=f"{exc}; o evento ficou sem desfecho. Repita o MESMO pedido",
                pode_ter_sido_processada=True,
                referencia=referencia,
            ) from exc
        # O serviço gravou o desfecho e o documento fiscal (commit): agora a referência v2 e o pedido de evento. O evento que
        # já existia volta sem commit: solta as travas do serviço, sem expirar o resultado.
        await db.commit()
        await _retomar_evento(db, tenant, registro, item)
        ja_existia = evento_de_outro_pedido(item, resultado.registro)
        if item.estado == "registrado":
            # A consulta registrou o pedido enquanto esta resposta vinha (e já avisou): nada a regravar.
            pass
        elif resultado.aceito:
            registrar_pedido(item, resultado.registro, duplicidade=DUPLICIDADE_DE_EVENTO)
            await refletir_cancelamento(db, registro)
            await avisar_registrado(db, tenant, registro, item)
            if resultado.cancelou and registro.estado != "cancelado":
                registro.estado = "cancelado"
                await avisar(db, tenant, registro)
        elif resultado.desfecho_pendente:
            # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
            item.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
            await fechar_cancelamento(db, tenant, registro, antes=antes)
        else:
            item.estado = "rejeitado"
            item.rejeicao = {
                "cStat": resultado.registro.cstat,
                "xMotivo": resultado.registro.motivo,
            }
            await fechar_cancelamento(db, tenant, registro, antes=antes)
            await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
        await db.commit()
        return await _saida_evento(db, item, ja_existia=ja_existia)

    async def _retomar_evento(
        db: AsyncSession, tenant: Tenant, registro: DocumentoV2, item: EventoV2
    ) -> None:
        """O pedido de evento travado, e depois a linha da referência (`ORDEM_DAS_TRAVAS`, a de `pedir_evento`), relidos.

        O envio do evento pode ter terminado em `rollback()` (a reserva era de outra tentativa): ele expira `tenant`,
        `registro` e `item` mesmo com `expire_on_commit=False`, e ler atributo expirado fora de E/S assíncrona é
        `MissingGreenlet`. Por isso os três são relidos antes de qualquer atributo.

        A transação do serviço que recusou acaba aqui: esperar pela trava do pedido segurando o documento pararia quem tem
        o pedido e quer o documento.
        """
        await db.rollback()
        for objeto in (tenant, registro, item):
            await db.refresh(objeto)
        await travar(db, tenant.id, f"v2ev:{registro.id}:{item.idempotencia}")
        await _retomar(db, registro)
        await db.refresh(item, with_for_update=True)

    @router.get(
        "/documentos/{referencia}/eventos",
        response_model=list[EventoV2Out],
        summary="Linha do tempo de eventos do BP-e com prova",
    )
    async def listar_eventos(
        referencia: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> list[EventoV2Out]:
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        itens = (
            await db.scalars(
                select(EventoV2)
                .where(EventoV2.documento_id == registro.id)
                .order_by(EventoV2.created_at, EventoV2.id)
            )
        ).all()
        return [await _saida_evento(db, item, ja_existia=False) for item in itens]

    @router.get(
        "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
        summary="XML do evento com o protocolo (procEventoBPe, ONB-052)",
        responses={200: {"content": {"application/xml": {}}}},
    )
    async def xml_evento(
        referencia: str,
        tipo: str,
        sequencia: int,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        registro = await registro_obrigatorio(db, tenant, modelo, referencia)
        definicao = MODELOS[modelo].evento(tipo)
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
        return _xml(gravado.proc_evento.encode("utf-8"))

    return router


router = montar_router(ModeloV2.BPE, COMUM, PedidoBPeV2In, conferir, gerador.gerar_assinado)
router_tm = montar_router(
    ModeloV2.BPE_TM,
    TM,
    pedido_v2_in("PedidoBPeTMV2In", EmitenteBPeIn, pedido_tm.DocumentoTMIn),
    pedido_tm.conferir,
    gerador_tm.gerar_assinado,
)
router_ta = montar_router(
    ModeloV2.BPE_TA,
    TA,
    pedido_v2_in("PedidoBPeTAV2In", pedido_ta.EmitenteTAIn, pedido_ta.DocumentoTAIn),
    pedido_ta.conferir,
    gerador_ta.gerar_assinado,
)

__all__ = [
    "PedidoBPeV2In",
    "extrair_prova",
    "montar_router",
    "pedido_v2_in",
    "prova_completa",
    "router",
    "router_ta",
    "router_tm",
]
