"""`/v2/{modelo}/documentos` — o envelope único de emissão (ONB-003).

As rotas são as mesmas para todo modelo; o corpo muda por modelo. Nesta entrega (P0) só NF-e e NFC-e têm
motor; os demais respondem `501 MODELO_SEM_MOTOR` em toda rota (nenhuma rota finge funcionar).

O que cada rota garante:

- **emitir** — idempotente por `referencia` (ONB-020/021): mesma referência e mesmo corpo devolvem o mesmo
  documento sem retransmitir; corpo diferente é `409 IDEMPOTENCIA_CONFLITO`; a tentativa nova de um pedido
  rejeitado usa **outra** referência com `substitui_referencia` (sem "referência queimada"). O registro é
  gravado **antes** do envio, ligado ao documento fiscal, para um timeout virar `situacao_incerta`
  reconsultável — nunca "autorizado" sem prova.
- **consultar** — estado e prova sem ir à autoridade.
- **reconsultar** — pergunta à autoridade e grava o veredito; nunca reenvia. Com protocolo já gravado mas
  prova incompleta, a reconsulta completa a prova se a resposta trouxer os campos que faltavam; prova
  completa nunca é sobrescrita.
- **xml** — `nfeProc` com o protocolo, `ETag` e `X-Sha256`; só existe com prova.
- **eventos** — cancelamento, cancelamento por substituição da NFC-e (110112, NT 2018.004), carta de correção e
  eventos com leiaute próprio (`app.contrato_v2.eventos_proprios`) transmitidos, idempotentes por `idempotencia`, com o XML
  do evento (`procEventoNFe`) servido por rota. Evento em `situacao_incerta` é reconsultado pela consulta de
  situação (que lista os eventos registrados): com prova vira `registrado`; sem registro no autorizador vira
  `nao_registrado` e a mesma `idempotencia` pode ser transmitida de novo (ONB-040).

Toda mudança de estado gera aviso de webhook `documento.estado_alterado` com corpo mínimo e
`sequencia_aviso` crescente (ONB-060): o cliente nunca muda estado pelo corpo do aviso, sempre reconsulta.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Collection
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from types import ModuleType
from typing import Annotated, Any, Literal, NoReturn
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, Query, Response
from lxml import etree
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
)
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import bpe, dce, nf3e, nfag, nfcom, nfgas
from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v1.capacidades import servicos_da_uf
from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.contingencia import nfe as contingencia_nfe
from app.contingencia import regras, svc
from app.contingencia import servico as contingencia
from app.contrato_v2 import capacidades as recorte
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import numeracao as numeracao_v2
from app.contrato_v2 import prova as provas
from app.contrato_v2 import reconsulta, vigencia
from app.contrato_v2 import status_servico as status_por_modelo
from app.contrato_v2.avisos import AvisoV2Out, avisos_do_pedido, avisos_do_total
from app.contrato_v2.contingencia import ContingenciaV2Out
from app.contrato_v2.eventos_proprios import DADOS_POR_TIPO, EXEMPLOS, Dados, DadosProprios
from app.contrato_v2.modelos import (
    CONTEUDO_CTE,
    CONTEUDO_MDFE,
    CONTEUDO_NFSE,
    CONTEUDO_NFSE_MUNICIPAL,
    EVENTOS_DO_RECEBIDO,
    LEIAUTE_CTE,
    LEIAUTE_MDFE,
    LEIAUTE_NFSE,
    LEIAUTE_NFSE_MUNICIPAL,
    MODELOS,
    EventoModelo,
    Modelo,
    ModeloV2,
)
from app.contrato_v2.numeracao import PedidoV2NumeradoIn
from app.contrato_v2.pedido import (
    CAPACIDADES,
    CAPACIDADES_NFCE,
    NfceV2In,
    PedidoConvertido,
    converter,
    hash_canonico,
)
from app.contrato_v2.prorrogacao import RespostaDoFiscoOut
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.referencias import avisos_das_referencias, recusar_tipo_2
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.contrato_v2.simulador import URL_SIMULADOR, SefazSimulada
from app.contrato_v2.venda import (
    SUBSTITUIVEIS,
    conferir_e_soltar,
    conferir_raiz,
    conferir_venda,
    outra_nota_da_venda,
    travar_cadeia,
)
from app.contrato_v2.vigencias import capacidades_na_data
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.fiscal import FUSO_BRASILIA, em_brasilia, hoje_em_brasilia
from app.core.idempotencia import travar
from app.core.identificadores import cnpj_do_leiaute_numerico
from app.core.rejeicoes import com_orientacao
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import (
    EVENTOS_UNICOS,
    RESERVA_DO_EVENTO,
    conteudo_do_pedido,
    desligar_pedidos,
    detalhe_do_evento,
    enviado_desde,
    fault_no_evento,
    ligar_pedido,
    limite_da_ausencia,
    registrar_pedido,
    soltar_pedido,
)
from app.core.transmissao import exigir_escopo_de_transmissao
from app.core.ufs import codigo_de, siglas
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.contingencia import STATUS_AUTORIZADA, DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2, ReferenciaV2Removida
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nf3e.pedido import CAPACIDADES as CAPACIDADES_NF3E
from app.nfe import cancelamento_substituicao as substituicao
from app.nfe import (
    entrega,
    evento_proprio,
    evento_servico,
    prorrogacao,
    qrcode_uf,
    svrs,
    vinculacao_pagamento,
)
from app.nfe import evento as eventos_nfe
from app.nfe import servico as emissao
from app.nfe.base import NotaFiscal
from app.nfe.evento_proprio import ORGAO_NACIONAL, ORGAO_SVRS, TipoProprio
from app.nfe.identidade import (
    Identidade,
    do_xml,
    exigir_certificado_do_emitente,
    exigir_emitente_pf,
    exigir_tpemis_do_cpf,
)
from app.nfe.inutilizacao import FONTE_INUTILIZACAO_ENCERRADA, INUTILIZACAO_ENCERRADA
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.pedido import EPEC_NFCE_FORA, ContingenciaIn, PedidoNfeIn
from app.nfe.reconciliacao import DocumentoNaoEncontrado as DocumentoFiscalRemovido
from app.nfe.reconciliacao import (
    ProtocoloDeOutraAssinatura,
    digest_assinado,
    foi_cancelada,
    gravar_autorizacao,
    reconciliar,
    registrar_autorizacao,
    tem_autorizacao,
)
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import PACOTE_LEIAUTE, VERSAO_LEIAUTE, ErroValidacaoNFe
from app.nfse.atendimento import Atendimento
from app.transportes import registro as registro_do_transportador
from app.tributario.aviso_total_dfe import ComAvisos, avisos_do_xml
from app.versao import APP_VERSION
from app.webhooks import service as webhooks
from notasbr.chave import ChaveAcesso, forma_chave

router = APIRouter(tags=["contrato-v2"])

HTTP_200 = 200
HTTP_201 = 201
NS = "http://www.portalfiscal.inf.br/nfe"
#: Leiaute cujos XSD validam a NF-e e a NFC-e: sai de `app.nfe.validacao`, a mesma fonte da validação.
LEIAUTE_NFE = {"versao": VERSAO_LEIAUTE, "pacote": PACOTE_LEIAUTE}
#: Vocabulário de estado do documento no v2 (ONB-030), na ordem do ciclo de vida. `encerrado` só aparece no transporte
#: (`app.api.v2.transportes`).
ESTADOS_DOCUMENTO = (
    "recebido",
    "processando",
    "autorizado",
    "rejeitado",
    "denegado",
    "em_contingencia",
    "cancelamento_pendente",
    "cancelado",
    "encerrado",
    "situacao_incerta",
    "erro_envio",
)
#: Estados que têm XML com prova da autoridade (ONB-050).
COM_XML = frozenset({"autorizado", "cancelado", "cancelamento_pendente"})
#: Eventos que, registrados, deixam o documento `cancelado` (110111 e, na NFC-e, 110112 da NT 2018.004).
CODIGO_CANCELAMENTO = "110111"
EVENTOS_DE_CANCELAMENTO = frozenset({"cancelamento", "cancelamento_substituicao"})
#: Quem recebe estes eventos na NF-e é a SVRS ou o Ambiente Nacional, e a consulta da nota é da UF, que pode não listá-los: a ausência nela não prova nada. A saída do
#: evento sem desfecho é repetir o pedido, que reenvia o mesmo XML na mesma sequência (registrado,
#: volta 573). Com a resposta já gravada, nada sai.
EVENTOS_REENVIADOS = frozenset(DADOS_POR_TIPO)
#: Dos reenviados, os que cancelam outro evento: dois pedidos podem dividir a linha, com protocolos diferentes.
CANCELAMENTOS_REENVIADOS = frozenset(
    tipo for tipo, dados in DADOS_POR_TIPO.items() if dados.TIPO.cancela is not None
)
#: Os que o Fisco responde com outro evento.
EVENTOS_RESPONDIDOS = frozenset(
    tipo for tipo, dados in DADOS_POR_TIPO.items() if dados.TIPO.codigo in prorrogacao.RESPOSTA
)
#: Estados que ainda pedem veredito da autoridade (ONB-021, linha `situacao_incerta`).
A_RECONSULTAR = frozenset({"processando", "situacao_incerta"})


def nao_consta_a_confirmar(registro: DocumentoV2) -> bool:
    """`erro_envio` porque a consulta disse "não consta" (217): o documento foi transmitido, e o envio que chega depois
    desmente a resposta. A reconsulta pergunta de novo. No `erro_envio` de documento que nunca saiu (circuito aberto,
    barrado pela venda) não há 217 nem o que perguntar."""
    return registro.estado == "erro_envio" and (registro.rejeicao or {}).get("cStat") == "217"


#: Por quanto tempo um documento em `processando` ainda pode ter a emissão original em andamento. A
#: emissão grava `processando` e faz commit antes de ir à rede; enquanto ela não termina, um 217 ("não
#: consta") da consulta não prova que nada vai chegar à autoridade. O teto cobre com folga o envio (30 s
#: por tentativa, com as novas tentativas do `executar`); passado dele, a emissão morreu sem gravar desfecho.
EMISSAO_ATIVA_MAXIMA = timedelta(minutes=10)


class ProvaOut(BaseModel):
    """Prova da autoridade (ONB-032). Campo ausente = `null`, nunca string vazia."""

    cStat: str | None = None
    xMotivo: str | None = None
    nProt: str | None = None
    chave: str | None = None
    tpAmb: str | None = None
    dhRecbto: str | None = None
    digVal: str | None = None


class DocumentoV2Out(ComAvisos):
    modelo: str
    referencia: str
    estado: str = Field(description="vocabulário da ONB-030")
    ja_existia: bool = False
    ambiente: str
    autoridade: Literal["sefaz", "simulador"]
    numero: int | None = None
    serie: int | None = None
    chave: str | None = None
    prova: ProvaOut
    rejeicao: dict[str, Any] | None = Field(
        default=None, description="cStat e xMotivo literais da autoridade"
    )
    contingencia: ContingenciaV2Out | None = Field(
        default=None,
        description="presente no documento emitido em contingência: modalidade, dhCont, xJust, prazo e situação (ONB-043)",
    )
    leiaute: dict[str, str]
    calculo: dict[str, Any]
    substitui_referencia: str | None = None
    outra_nota_da_venda: str | None = Field(
        default=None,
        description=(
            "referência de outra tentativa da mesma venda (cadeia de substitui_referencia) que também está autorizada no "
            "autorizador: há duas notas para a mesma venda, e uma delas precisa ser cancelada pelo emitente dentro do "
            "prazo de cancelamento. O serviço mostra as duas e não escolhe. Qual cancelar: a que não acobertou a operação; "
            "com a substituta emitida em contingência (tpEmis 4, 5 ou 9), é a anterior. Na NFC-e, o cancelamento por "
            "substituição (evento 110112, referenciando a de contingência) vale só para a anterior em tpEmis 1 com a "
            "substituta em tpEmis 9 (rejeição 920), emitidas com até 2 h de diferença (rejeição 914), em até 168 h da "
            "autorização, prazo que a UF pode reduzir (MOC 7.0 §3.5; NT 2018.004 §2 e §2.7, regras P12-48 e 5P31-20); fora "
            "disso, o cancelamento comum. Só aparece quando as duas estão autorizadas: com a substituta ainda em "
            "contingência, os dois "
            "lados vêm nulos. Vale em todo modelo, menos na NFS-e municipal, que não aceita `substitui_referencia` "
            "e a traz sempre nula"
        ),
    )
    sequencia_aviso: int


class EmissaoV2Out(DocumentoV2Out):
    """Resposta do `POST` da emissão: o documento e os avisos do pedido, que as consultas não repetem, junto do aviso do
    total, que elas repetem."""

    avisos: list[AvisoV2Out] = Field(  # type: ignore[assignment]
        default_factory=list,
        description=(
            "não impedem a emissão: o que a norma pede e a nota não trouxe, `COMPRA_GOV_FORA_DO_ART_473`, quando a "
            "alíquota da compra governamental contraria o art. 473 da LC 214/2025 e nenhuma regra de validação a recusa "
            "(os dois só na resposta da emissão), e "
            "`TOTAL_COM_CBS_IBS_DE_TESTE`, quando o vNFTot de 01/01 a 28/02/2027 soma IBS ou CBS, ainda não cobrados "
            "(também na consulta)"
        ),
    )


class EventoV2In(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tipo: str = Field(min_length=1, max_length=30)
    idempotencia: str = Field(min_length=8, max_length=64)
    dados: dict[str, str] = Field(default_factory=dict)


_SO_TEXTO: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])


class EventoNfeV2In(EventoV2In):
    """Pedido de evento da NF-e e da NFC-e: o evento com leiaute próprio tem `dados` com tipo próprio."""

    model_config = ConfigDict(json_schema_extra={"examples": EXEMPLOS})

    dados: Dados | dict[str, str] = Field(  # type: ignore[assignment]
        default_factory=dict,
        description=(
            "campos do evento, pelo `tipo`: "
            + ", ".join(f"`{tipo}`" for tipo in DADOS_POR_TIPO)
            + " têm o corpo "
            "descrito aqui; os outros levam só texto (`justificativa`, `correcao`, `chave_substituta`). "
            "`vinculacao_pagamento` (110300): `idTransacao`, `tpMeioPgto`, `CNPJReceb` e `CNPJBasePSP`; "
            "`cancelamento_vinculacao` (110001): `idempotencia_vinculacao`, a da vinculação registrada. Outra `idempotencia` "
            "para um pagamento já registrado é outro pedido e gera novo registro: para não registrar em dobro, repita a mesma"
        ),
    )

    @field_validator("dados", mode="before")
    @classmethod
    def _pelo_tipo(cls, valor: Any, info: ValidationInfo) -> Any:
        """O `tipo` escolhe a forma: sem isso o erro viria repetido, uma vez por forma possível."""
        proprio = DADOS_POR_TIPO.get(info.data.get("tipo", ""))
        return (
            _SO_TEXTO.validate_python(valor) if proprio is None else proprio.model_validate(valor)
        )


class ProvaEventoOut(BaseModel):
    cStat: str | None = Field(
        default=None,
        description=(
            "resposta do autorizador. Na NF-e e na NFC-e, 135 é evento registrado e vinculado à nota; 136 também é registrado, "
            "e o autorizador do evento ainda não tinha a nota na base dele: não envie o evento de novo"
        ),
    )
    xMotivo: str | None = None
    nProt: str | None = None
    tpEvento: str | None = None
    nSeqEvento: str | None = None
    dhRegEvento: str | None = None


class EventoV2Out(BaseModel):
    tipo: str
    idempotencia: str
    estado: Literal["registrado", "rejeitado", "situacao_incerta", "nao_registrado"]
    ja_existia: bool = False
    sequencia: int | None = None
    prova_evento: ProvaEventoOut
    rejeicao: dict[str, Any] | None = None
    respostas_fisco: list[RespostaDoFiscoOut] | None = Field(
        default=None,
        description=(
            "só na prorrogação da suspensão do ICMS e no cancelamento dela: o que o Fisco respondeu a este evento, na ordem "
            "dele, e a última é a que vale. Vem da distribuição de DF-e (`POST /v2/recebidos/sincronizar`); lista vazia é "
            "resposta que ainda não chegou"
        ),
    )


# ---------------------------------------------------------------------------- modelos com motor próprio


@dataclass(frozen=True, slots=True)
class MotorProprio:
    """Modelo cujo motor v2 responde no router próprio (`/v2/<modelo>/documentos`), não nas rotas genéricas.

    As rotas genéricas deste módulo são da NF-e e da NFC-e; o modelo aqui registrado recebe 409 nelas e aparece em
    `/version` e `/capacidades` com o leiaute e o conteúdo fiscal do próprio pacote. O router próprio usa a
    interface pública deste módulo para o que é comum a todo modelo do v2: `buscar_registro`/`registro_obrigatorio`
    (referência do tenant), `exigir_ambiente` (ONB-070/074), `verificar_cota`, `avisar` (ONB-060),
    `emissao_pode_estar_ativa` (o 217 logo depois da emissão não é inexistência), `fechado_por_outra_requisicao`
    (releitura com trava depois da rede) e `estado_com_prova` (cancelada com prova é `cancelado`).
    """

    leiaute: dict[str, str]
    conteudo_fiscal: dict[str, Any]
    #: O router próprio responde `GET /v2/<modelo>/status-servico`.
    status_servico: bool = False


#: Registro único dos modelos com motor próprio; um modelo novo entra aqui e no seu router.
MOTORES_PROPRIOS: dict[ModeloV2, MotorProprio] = {
    ModeloV2.BPE: MotorProprio(leiaute=bpe.LEIAUTE, conteudo_fiscal=bpe.CAPACIDADES),
    ModeloV2.BPE_TM: MotorProprio(leiaute=bpe.LEIAUTE, conteudo_fiscal=bpe.CAPACIDADES_TM),
    ModeloV2.BPE_TA: MotorProprio(leiaute=bpe.LEIAUTE, conteudo_fiscal=bpe.CAPACIDADES_TA),
    ModeloV2.NFCOM: MotorProprio(
        leiaute=nfcom.LEIAUTE, conteudo_fiscal=nfcom.CAPACIDADES, status_servico=True
    ),
    ModeloV2.NFAG: MotorProprio(
        leiaute=nfag.LEIAUTE, conteudo_fiscal=nfag.CAPACIDADES, status_servico=True
    ),
    ModeloV2.NFGAS: MotorProprio(
        leiaute=nfgas.LEIAUTE, conteudo_fiscal=nfgas.CAPACIDADES, status_servico=True
    ),
    ModeloV2.NF3E: MotorProprio(
        leiaute=nf3e.LEIAUTE, conteudo_fiscal=CAPACIDADES_NF3E.model_dump(mode="json")
    ),
    **{
        slug: MotorProprio(leiaute=leiaute, conteudo_fiscal=conteudo.model_dump(mode="json"))
        for slug, leiaute, conteudo in (
            (ModeloV2.NFSE_NACIONAL, LEIAUTE_NFSE, CONTEUDO_NFSE),
            (ModeloV2.NFSE_MUNICIPAL, LEIAUTE_NFSE_MUNICIPAL, CONTEUDO_NFSE_MUNICIPAL),
            (ModeloV2.CTE, LEIAUTE_CTE, CONTEUDO_CTE),
            (ModeloV2.CTEOS, LEIAUTE_CTE, CONTEUDO_CTE),
            (ModeloV2.CTE_SIMPLIFICADO, LEIAUTE_CTE, CONTEUDO_CTE),
            (ModeloV2.MDFE, LEIAUTE_MDFE, CONTEUDO_MDFE),
        )
    },
    ModeloV2.DCE: MotorProprio(leiaute=dce.LEIAUTE, conteudo_fiscal=dce.CAPACIDADES),
}


# ---------------------------------------------------------------------------- apoio


def _modelo_com_motor(modelo: ModeloV2) -> Modelo:
    cfg = MODELOS[modelo]
    if modelo in MOTORES_PROPRIOS:
        # O motor do modelo responde no router próprio (`/v2/<modelo>/documentos/...`).
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"a operação não existe para o modelo {modelo} no contrato v2",
            capacidade=str(modelo),
        )
    if not cfg.motor_v2:
        raise ErroDeCliente(
            CodigoErro.MODELO_SEM_MOTOR,
            detalhe=(
                f"o modelo {modelo} ainda não tem motor no contrato v2"
                + ("; existe rota v1 para ele" if cfg.motor_v1 else "")
            ),
        )
    return cfg


def exigir_ambiente(ambiente: str, settings: Settings, tenant: Tenant, modelo: ModeloV2) -> None:
    if ambiente == "producao":
        _exigir_producao(tenant, modelo)
    if ambiente == "simulacao" and (
        settings.is_production or not settings.simulacao_fiscal_habilitada
    ):
        raise ErroDeCliente(CodigoErro.SIMULACAO_FISCAL_DESABILITADA)


def _exigir_producao(tenant: Tenant, modelo: ModeloV2) -> None:
    """Produção exige as duas chaves (ONB-070/074): a habilitação do modelo pelo operador **e** o escopo
    `producao` na chave de API — uma chave de homologação nunca emite em produção.

    Com as duas, a resposta ainda é `409 CAPACIDADE_INDISPONIVEL`: o v2 só transmite produção depois da
    homologação real com protocolo (ONB-106), que depende de credenciamento na SEFAZ.
    """
    habilitado = MODELOS[modelo].modelo_de_producao
    if habilitado not in (tenant.producao_modelos or []):
        raise ErroDeCliente(
            CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO,
            detalhe=f"produção do modelo {habilitado} não está habilitada para este tenant",
        )
    if "producao" not in (tenant.api_key_escopos or []):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="ambiente=producao exige o escopo `producao` na chave de API",
            escopo_exigido="producao",
        )
    raise ErroDeCliente(
        CodigoErro.CAPACIDADE_INDISPONIVEL,
        detalhe="transmissão em produção pelo /v2 só depois da homologação real (ONB-106)",
        capacidade="producao",
    )


async def _url(
    db: AsyncSession, *, ambiente: str, modelo: str, uf: str, servico: ServicoSefaz
) -> str:
    if ambiente == "simulacao":
        return URL_SIMULADOR
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb_do_contrato_v2(ambiente),
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint {servico} do modelo {modelo} para {uf.upper()} em {ambiente}",
        )
    return url


def _circuito(ambiente: str, uf: str, operacao: str, modelo: str) -> str:
    # A simulação não pode abrir (nem fechar) o circuito da SEFAZ real da UF.
    if ambiente == "simulacao":
        return f"simulador:{operacao}"
    return chave_sefaz(uf, operacao, ambiente=ambiente, modelo=modelo)


async def buscar_registro(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, referencia: str
) -> DocumentoV2 | None:
    return await db.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(modelo),
            DocumentoV2.referencia == referencia,
        )
    )


async def registro_da_emissao(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, referencia: str
) -> DocumentoV2 | None:
    """O registro da referência de um pedido novo. Recusa a que teve o registro apagado: o pedido que ela emitiu pode ter
    virado documento, e não resta com o que comparar o corpo."""
    registro = await buscar_registro(db, tenant, modelo, referencia)
    if registro is None and await db.scalar(
        select(ReferenciaV2Removida.referencia).where(
            ReferenciaV2Removida.tenant_id == tenant.id,
            ReferenciaV2Removida.modelo == str(modelo),
            ReferenciaV2Removida.referencia == referencia,
        )
    ):
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_CONFLITO,
            detalhe=(
                f"a referência {referencia} já foi usada e o registro dela foi apagado: confira no autorizador se o "
                "documento saiu antes de emitir com outra referência; nada foi enviado"
            ),
        )
    return registro


async def registro_obrigatorio(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, referencia: str
) -> DocumentoV2:
    registro = await buscar_registro(db, tenant, modelo, referencia)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"referência {referencia} não existe para este tenant no modelo {modelo}",
        )
    # Contingência autorizada por outro caminho (uma consulta do /v1): quem lê vê o estado provado.
    await rotas_de_contingencia().sincronizar(db, tenant, registro)
    return registro


def rotas_de_contingencia() -> ModuleType:
    """Importado na chamada: `app.api.v2.contingencia` reúne os modelos, e cada um usa este módulo."""
    from app.api.v2 import contingencia

    return contingencia


async def _documento(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    if registro.fiscal_document_id is None:
        return None
    return await db.get(FiscalDocument, registro.fiscal_document_id)


async def fechado_por_outra_requisicao(db: AsyncSession, registro: DocumentoV2) -> bool:
    """Outra requisição autorizou (ou já cancelou) o documento enquanto esta esperava a rede?

    O commit da emissão antes do envio solta a trava da referência, e o cancelamento nem a usa. Relê o registro com
    trava: estado com prova não volta atrás por uma resposta atrasada.

    Ordem das travas no v2: primeiro o documento fiscal, depois o registro. A inversa permite deadlock.
    """
    await db.refresh(registro, with_for_update=True)
    if registro.estado in COM_XML:
        return True
    # A tentativa cedeu a chave de volta à anterior que o autorizador autorizou (`_chave_de_outra_tentativa`): o
    # desfecho está gravado, e a resposta atrasada desta não o desfaz.
    return registro.estado == "rejeitado" and await _chave_devolvida(db, registro)


def _anotar_transmissao_sobre_a_prova(linhas: list[DocumentoContingencia], *, motivo: str) -> None:
    """O envio terminou sem resposta legível, e outra requisição já fechou o registro: a prova (da v1 no meio do envio)
    ou a devolução da chave, que fecha a linha autorizada com a dona (`_fechar_svc`). A tentativa conta, sem mexer no
    desfecho da linha."""
    for linha in linhas:
        contingencia.anotar_transmissao(linha, cstat="", motivo=motivo)


async def _travar_linhas(db: AsyncSession, linhas: list[DocumentoContingencia]) -> None:
    """As linhas da contingência, relidas com trava: na ordem única, antes do documento e do registro."""
    for linha in linhas:
        await db.refresh(linha, with_for_update=True)


def sem_apagar_divergencia(registro: DocumentoV2, nova: dict[str, Any]) -> dict[str, Any]:
    """A rejeição nova, sem apagar a divergência conhecida (a chave autorizada para outro XML), que barra a venda."""
    if (registro.rejeicao or {}).get("codigo") != CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value:
        return nova
    return {**nova, **(registro.rejeicao or {})}


async def _chave_devolvida(db: AsyncSession, registro: DocumentoV2) -> bool:
    documento = await db.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.id == registro.fiscal_document_id)
        .execution_options(populate_existing=True)
    )
    return documento is not None and not documento.chave and bool(documento.numero)


async def cancelamentos_incertos(
    db: AsyncSession, documentos: Collection[uuid.UUID]
) -> frozenset[uuid.UUID]:
    """Dos documentos v2 dados, os que têm cancelamento pedido e sem desfecho."""
    if not documentos:
        return frozenset()
    return frozenset(
        await db.scalars(
            select(EventoV2.documento_id).where(
                EventoV2.documento_id.in_(documentos),
                EventoV2.tipo.in_(EVENTOS_DE_CANCELAMENTO),
                EventoV2.estado == "situacao_incerta",
            )
        )
    )


async def refletir_cancelamento(db: AsyncSession, registro: DocumentoV2) -> None:
    """ONB-030: com um cancelamento sem desfecho, o documento autorizado é `cancelamento_pendente`; decidido que ele
    não existe (rejeitado, não registrado, nada enviado), volta a `autorizado`. Quem chama já tem o registro travado."""
    await db.flush()
    if registro.estado in ("autorizado", "cancelamento_pendente"):
        registro.estado = (
            "cancelamento_pendente"
            if await cancelamentos_incertos(db, [registro.id])
            else "autorizado"
        )


async def travar_linhas(db: AsyncSession, registro: DocumentoV2) -> None:
    """O documento fiscal e depois o registro, relidos com trava (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`).

    Quem só grava o registro também trava o documento antes: a segunda gravação da linha na mesma transação confere a chave
    estrangeira, e pediria a trava dele na ordem inversa."""
    # A releitura perde a alteração pendente nos dois; e o serviço do evento pode ter expirado o registro.
    await db.flush()
    await db.refresh(registro)
    await reler_com_trava(db, registro.tenant_id, FiscalDocument.id == registro.fiscal_document_id)
    await db.refresh(registro, with_for_update=True)


async def fechar_cancelamento(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, *, antes: str
) -> None:
    """`refletir_cancelamento` no fim da requisição, com aviso se o cliente vê um estado diferente do de antes dela."""
    await travar_linhas(db, registro)
    await refletir_cancelamento(db, registro)
    if registro.estado != antes:
        # O serviço do evento pode ter desfeito a transação no meio do envio, e o rollback expira a sessão inteira.
        await db.refresh(tenant)
        await avisar(db, tenant, registro)


#: Duplicidade de evento: `CSTAT_DUPLICADO` dos transportes, da NFCom, da NFAg, da NFGás e do BP-e.
DUPLICIDADE_DE_EVENTO = "631"


async def descartar_intencao_ausente(
    db: AsyncSession,
    intencao_id: uuid.UUID | None,
    *,
    limite: datetime,
    duplicidade: str | None = None,
) -> bool:
    """A consulta não listou o evento: a intenção gravada antes da rede sai, e a próxima recusa do mesmo pedido volta a ser
    final (`app.core.retorno_de_evento`). `limite`: o de `limite_da_ausencia`, tirado antes de a consulta sair.

    Falso, sem mexer em nada, se a linha tem desfecho, prova ou reserva vigente, ou se um envio dela, de qualquer rota,
    ou outro pedido que aponta para ela é posterior ao `limite`: essa tentativa ainda pode chegar lá. `duplicidade` é o
    `cStat` que não conta como desfecho (o 573 sem prova da DC-e).
    Os outros pedidos em dúvida da mesma linha, já antigos, ficam `nao_registrado`: a prova é sobre o mesmo evento.
    """
    intencao = await db.scalar(
        select(NfeEvento)
        .where(NfeEvento.id == intencao_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if intencao is None:
        return True
    if (
        intencao.cstat not in (None, duplicidade)
        or intencao.proc_evento is not None
        or enviado_desde(intencao, limite)
        or (intencao.reservado_ate is not None and intencao.reservado_ate > datetime.now(UTC))
    ):
        return False
    ligados = (
        await db.scalars(
            select(EventoV2).where(EventoV2.nfe_evento_id == intencao.id).with_for_update()
        )
    ).all()
    em_duvida = [ligado for ligado in ligados if ligado.estado == "situacao_incerta"]
    if any(ligado.created_at >= limite for ligado in em_duvida):
        return False
    for ligado in em_duvida:
        ligado.estado = "nao_registrado"
    for ligado in ligados:
        ligado.nfe_evento_id = None
    await db.flush()
    await db.delete(intencao)
    await db.flush()
    return True


async def descartar_ausentes_da_consulta(
    db: AsyncSession,
    documento_id: uuid.UUID,
    *,
    listados: Collection[tuple[str, int | None]],
    limite: datetime,
) -> None:
    """A consulta da v1 mostrou o documento autorizado: cada intenção sem desfecho cuja sequência ela não lista sai, nas
    condições de `descartar_intencao_ausente`. É a saída da v1 para a tentativa sem resposta que só recebe recusas
    (`desfecho_pendente`). `limite`: o de `limite_da_ausencia`, tirado antes de a consulta sair."""
    pendentes = (
        await db.execute(
            select(NfeEvento.id, NfeEvento.tipo_evento, NfeEvento.sequencia).where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.cstat.is_(None),
                NfeEvento.proc_evento.is_(None),
            )
        )
    ).all()
    for intencao_id, tipo, sequencia in pendentes:
        if (tipo, sequencia) not in listados:
            await descartar_intencao_ausente(db, intencao_id, limite=limite)


async def envio_recente(
    db: AsyncSession,
    documento_id: uuid.UUID,
    tipo_evento: str,
    limite: datetime,
    *,
    duplicidade: str | None = None,
) -> bool:
    """Algum envio deste tipo de evento do documento, ainda sem prova do registro, é posterior ao `limite`: a consulta não o
    prova ausente. Prova é o retorno guardado com protocolo: o do 573 da NF-e fica em `proc_evento` sem ele. Com a
    `duplicidade` (o `cStat` do modelo), conta também a linha que a recebeu, de qualquer data: o autorizador disse que o
    evento existe."""
    linhas = await db.scalars(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento_id,
            NfeEvento.tipo_evento == tipo_evento,
            or_(NfeEvento.proc_evento.is_(None), NfeEvento.protocolo_evento.is_(None)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return any(
        enviado_desde(linha, limite) or (duplicidade is not None and linha.cstat == duplicidade)
        for linha in linhas.all()
    )


async def decidir_cancelamentos(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    documento: FiscalDocument,
    *,
    ausente: bool,
    limite: datetime | None = None,
    listados: Collection[tuple[str, int | None]] | None = None,
) -> None:
    """Depois da consulta de situação, nos modelos sem rota de reconsulta do evento (NFCom, NFAg, NFGás e BP-e).

    Cancelamento com prova gravada no documento: o pedido é `registrado`. A autoridade conhece o documento, não lista
    o cancelamento (`ausente`) e nenhum envio dele, de qualquer rota, é posterior ao `limite` (`limite_da_ausencia`, tirado
    antes de a consulta sair): `nao_registrado`. Sem o `limite`, a consulta conta como de `RESERVA_DO_EVENTO` atrás, seis
    vezes o que ela pode durar. O resto continua sem desfecho. O estado
    do registro, que quem chama acabou de derivar do documento, acompanha.

    Os outros eventos (vinculação de pagamento, eventos do BP-e) seguem a mesma régua com o que a consulta trouxe:
    `listados` são os eventos que ela lista, (código, sequência), e o serviço já gravou a prova de cada um que combina
    com o pedido (`app.dfe_servicos.servico`, `app.bpe.servico`). Sem `listados`, eles não são decididos aqui.
    """
    if limite is None:
        limite = await limite_da_ausencia(db) - RESERVA_DO_EVENTO
    if listados is not None:
        await _decidir_outros_eventos(db, tenant, registro, documento, listados, limite=limite)
    for pedido in await db.scalars(
        select(EventoV2)
        .where(
            EventoV2.documento_id == registro.id,
            EventoV2.tipo.in_(EVENTOS_DE_CANCELAMENTO),
            EventoV2.estado == "situacao_incerta",
        )
        .with_for_update()
    ):
        if registro.estado == "cancelado":
            prova = await db.scalar(
                select(NfeEvento).where(
                    NfeEvento.fiscal_document_id == documento.id,
                    NfeEvento.tipo_evento == CODIGO_CANCELAMENTO,
                    NfeEvento.proc_evento.is_not(None),
                )
            )
            if prova is not None:
                registrar_pedido(pedido, prova, duplicidade=DUPLICIDADE_DE_EVENTO)
                await avisar_registrado(db, tenant, registro, pedido)
        elif (
            ausente
            and pedido.created_at < limite
            and not await envio_recente(db, documento.id, CODIGO_CANCELAMENTO, limite)
        ):
            # A intenção que o serviço gravou antes da rede (sem `cstat`) não chegou lá: sai, como na reconsulta do
            # evento da NF-e. Ficando, prendia o próximo cancelamento ao texto deste (409 "outra justificativa").
            intencoes = await db.scalars(
                select(NfeEvento.id).where(
                    NfeEvento.fiscal_document_id == documento.id,
                    NfeEvento.tipo_evento == CODIGO_CANCELAMENTO,
                    NfeEvento.cstat.is_(None),
                )
            )
            descartadas = [
                await descartar_intencao_ausente(db, item, limite=limite)
                for item in intencoes.all()
            ]
            if all(descartadas):
                pedido.estado = "nao_registrado"
    await refletir_cancelamento(db, registro)


async def evento_sem_desfecho(db: AsyncSession, registro: DocumentoV2) -> bool:
    """O documento tem pedido de evento em `situacao_incerta`: a reconsulta pergunta mesmo com o documento autorizado."""
    encontrado = await db.scalar(
        select(EventoV2.id)
        .where(EventoV2.documento_id == registro.id, EventoV2.estado == "situacao_incerta")
        .limit(1)
    )
    return encontrado is not None


async def _decidir_outros_eventos(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    documento: FiscalDocument,
    listados: Collection[tuple[str, int | None]],
    *,
    limite: datetime,
) -> None:
    """Pedido de evento que não é cancelamento, sem desfecho: com a prova gravada (a consulta a trouxe), `registrado`;
    com a consulta conhecendo o documento sem listar o evento, nenhum envio dele nem pedido ligado depois do `limite`,
    `nao_registrado`, e a intenção sem desfecho sai (`descartar_intencao_ausente`, que decide juntos os pedidos da mesma
    linha). O 631 gravado diz que o evento está lá: nunca `nao_registrado`.

    O pedido sem linha não tem sequência: conta qualquer evento do tipo dele, listado sem a prova gravada aqui, enviado há
    pouco ou acusado em duplicidade."""
    pedidos = (
        await db.scalars(
            select(EventoV2)
            .where(
                EventoV2.documento_id == registro.id,
                EventoV2.tipo.not_in(EVENTOS_DE_CANCELAMENTO),
                EventoV2.estado == "situacao_incerta",
            )
            .with_for_update()
        )
    ).all()
    for pedido in pedidos:
        if pedido.estado != "situacao_incerta":
            continue  # decidido junto com outro pedido da mesma linha
        gravado = (
            await db.get(NfeEvento, pedido.nfe_evento_id, populate_existing=True)
            if pedido.nfe_evento_id
            else None
        )
        if gravado is not None and gravado.proc_evento is not None:
            registrar_pedido(pedido, gravado, duplicidade=DUPLICIDADE_DE_EVENTO)
            await avisar_registrado(db, tenant, registro, pedido)
            continue
        if pedido.created_at >= limite:
            continue
        if gravado is not None and (
            (gravado.tipo_evento, gravado.sequencia) in set(listados)
            or gravado.cstat == DUPLICIDADE_DE_EVENTO
        ):
            # Listado sem a prova que combina com este pedido, ou acusado em duplicidade: não está ausente.
            continue
        if gravado is None:
            definicao = MODELOS[ModeloV2(registro.modelo)].evento(pedido.tipo)
            assert definicao is not None  # evento só é gravado com tipo do catálogo do modelo
            tipo_evento = str(definicao.codigo)
            provadas = await db.scalars(
                select(NfeEvento.sequencia).where(
                    NfeEvento.fiscal_document_id == documento.id,
                    NfeEvento.tipo_evento == tipo_evento,
                    NfeEvento.proc_evento.is_not(None),
                )
            )
            sem_prova = {sequencia for tipo, sequencia in listados if tipo == tipo_evento} - set(
                provadas
            )
            if not sem_prova and not await envio_recente(
                db, documento.id, tipo_evento, limite, duplicidade=DUPLICIDADE_DE_EVENTO
            ):
                pedido.estado = "nao_registrado"
        else:
            # Falso com reserva viva, envio ou pedido ligado posterior ao `limite`: segue sem desfecho.
            await descartar_intencao_ausente(db, gravado.id, limite=limite)


@dataclass(frozen=True, slots=True)
class PedidoAnterior:
    """O pedido de evento como estava antes desta requisição: a consulta tinha provado que ele não foi registrado."""

    nfe_evento_id: uuid.UUID | None
    rejeicao: dict[str, Any] | None
    created_at: datetime
    #: `situacao_incerta` só no evento que a repetição reenvia (`EVENTOS_REENVIADOS`).
    estado: str


def pedido_anterior(existente: EventoV2 | None) -> PedidoAnterior | None:
    """Chamar antes de mexer no pedido que esta requisição repete; `None` quando ela é que o cria."""
    if existente is None:
        return None
    return PedidoAnterior(
        existente.nfe_evento_id, existente.rejeicao, existente.created_at, existente.estado
    )


async def desfazer_pedido(
    db: AsyncSession, evento: EventoV2, anterior: PedidoAnterior | None
) -> None:
    """O evento não foi ao autorizador, ou não foi recebido. O pedido criado agora some, e a `idempotencia` fica livre; o que
    já existia volta ao estado, à data e à ligação ao evento de antes."""
    if anterior is None:
        if evento in db:
            await db.delete(evento)
        return
    # A intenção antiga pode ter dado lugar à desta tentativa: a ligação só volta se a linha ainda existe.
    evento.nfe_evento_id = await db.scalar(
        select(NfeEvento.id).where(NfeEvento.id == anterior.nfe_evento_id)
    )
    evento.estado = anterior.estado
    evento.rejeicao = anterior.rejeicao
    evento.created_at = anterior.created_at


async def desfazer_se_for_desta(
    db: AsyncSession, evento: EventoV2, anterior: PedidoAnterior | None, *, tentativa: datetime
) -> None:
    """`desfazer_pedido`, com o pedido relido com trava (quem chama já tem as anteriores), só se ele ainda está sem desfecho
    e é o desta requisição. `tentativa`: o `created_at` que ela gravou; quem retoma o pedido grava outro.

    O que a reconsulta já deu por `nao_registrado` fica assim. Se outra requisição o decidiu ou retomou, o erro desta não
    diz o que houve com ele: 409, e a repetição mostra o desfecho."""
    await db.refresh(evento, with_for_update=True)
    if evento.estado == "nao_registrado":
        return
    if evento.estado != "situacao_incerta" or evento.created_at != tentativa:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "esta requisição não enviou o evento, mas outra decidiu ou retomou o mesmo pedido enquanto ela terminava; "
                "repita o pedido para ver o desfecho"
            ),
        )
    await desfazer_pedido(db, evento, anterior)


async def desfazer_tentativa(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    evento: EventoV2,
    anterior: PedidoAnterior | None,
    *,
    tentativa: datetime,
) -> None:
    """`desfazer_se_for_desta` sob a trava do pedido, a do documento e a do registro.

    Nada desta requisição está por gravar. A transação é desfeita antes, para não esperar pela trava do pedido segurando o
    documento; o que quem chama ainda usa, além do tenant, do registro e do evento, ele relê."""
    await db.rollback()
    for objeto in (tenant, registro, evento):
        await db.refresh(objeto)
    await travar(db, tenant.id, f"v2ev:{registro.id}:{evento.idempotencia}")
    await travar_linhas(db, registro)
    await desfazer_se_for_desta(db, evento, anterior, tentativa=tentativa)


async def reler_pedido(db: AsyncSession, evento: EventoV2) -> None:
    """O pedido de evento relido com trava depois da rede. A recusa de quem o criou pode tê-lo apagado enquanto a consulta
    corria: 404, como se a pergunta chegasse agora."""
    idempotencia = evento.idempotencia
    achado = await db.scalar(
        select(EventoV2)
        .where(EventoV2.id == evento.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=(
                f"o pedido de evento {idempotencia} não foi ao autorizador e foi desfeito enquanto esta consulta corria: "
                "a mesma idempotência pode ser pedida de novo"
            ),
        )


def evento_de_outro_pedido(pedido: EventoV2, gravado: NfeEvento) -> bool:
    """Chamar antes de ligar os dois: o evento já tem a prova, e não é o que este pedido enviou. A resposta sai com
    `ja_existia: true`, e o conteúdo que vale é o registrado."""
    return gravado.proc_evento is not None and gravado.id != pedido.nfe_evento_id


def evento_cabe(estado: str, tipo: str) -> bool:
    """Evento pede documento autorizado. Com o cancelamento pendente, só outro pedido de cancelamento."""
    return estado == "autorizado" or (
        estado == "cancelamento_pendente" and tipo in EVENTOS_DE_CANCELAMENTO
    )


def estado_com_prova(*, cancelada: bool, prova_ok: bool) -> str:
    """Estado do documento que tem protocolo gravado. Sem prova completa, nem autorizado nem cancelado (ONB-031)."""
    if not prova_ok:
        return "situacao_incerta"
    return "cancelado" if cancelada else "autorizado"


def _documento_fiscal_removido(referencia: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
        detalhe=f"o documento fiscal da referência {referencia} não existe mais",
    )


async def avisar(db: AsyncSession, tenant: Tenant, registro: DocumentoV2, **extra: object) -> None:
    """Aviso de webhook com corpo mínimo (ONB-060); o cliente reconsulta a rota, nunca confia no corpo."""
    registro.sequencia_aviso += 1
    tipo = str(extra.pop("tipo_evento", "documento.estado_alterado"))
    await webhooks.enfileirar(
        db,
        tenant,
        tipo_evento=tipo,
        payload={
            "modelo": registro.modelo,
            "referencia": registro.referencia,
            "estado": registro.estado,
            "sequencia_aviso": registro.sequencia_aviso,
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
            **extra,
        },
        consumidor_origem=registro.consumidor_id,
    )


async def avisar_registrado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, pedido: EventoV2
) -> None:
    """`evento.registrado`, só se a prova era do conteúdo deste pedido (`registrar_pedido`)."""
    if pedido.estado == "registrado":
        await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=pedido.tipo)


async def avisar_mudanca(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, *, anterior: str
) -> None:
    """Avisos da mudança de estado já gravada no registro: `documento.estado_alterado` e, uma vez por mudança, a entrada
    em contingência e a saída dela (ONB-060)."""
    await avisar(db, tenant, registro)
    if registro.estado == contingencia_v2.EM_CONTINGENCIA:
        await avisar(db, tenant, registro, tipo_evento="contingencia.entrou")
    elif anterior == contingencia_v2.EM_CONTINGENCIA:
        await avisar(db, tenant, registro, tipo_evento="contingencia.saiu")


async def reconferir_no_envio(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, documento: FiscalDocument
) -> None:
    """Depois do commit que gravou a tentativa e antes de qualquer byte sair: a venda conferida de novo
    (`conferir_e_soltar`). Barrada, nada foi enviado: a tentativa termina `erro_envio`, sem nota, e o documento
    deixa de estar em voo."""
    try:
        await conferir_e_soltar(db, tenant, registro)
    except ErroDeCliente:
        await db.refresh(documento, with_for_update=True)
        if not tem_autorizacao(documento):
            # Com a prova já gravada nela, a tentativa tem nota: o registro fica como está, para a reconsulta.
            documento.codigo_status = documento.mensagem_status = None
            registro.estado = "erro_envio"
            await avisar(db, tenant, registro)
        await db.commit()
        raise


async def emitido_offline(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, documento: FiscalDocument
) -> None:
    """Fecha a emissão em contingência off-line: estado, trilha e avisos, no commit do documento e do prazo dele."""
    registro.estado = contingencia_v2.EM_CONTINGENCIA
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": registro.referencia,
            "tp_emis": (documento.chave or "")[34:35],
            "ambiente": registro.ambiente,
            "modelo": registro.modelo,
        },
    )
    await avisar_mudanca(db, tenant, registro, anterior="recebido")
    await db.commit()


def _cnf_da_mesma_chave(
    anterior: FiscalDocument | None,
    *,
    numero: int | None,
    serie: int,
    emitente: str,
    modelo: str,
    tp_emis: str,
    emissao: datetime | None,
    mesmo_ambiente: bool,
) -> str | None:
    """O `cNF` que dá à nova tentativa a chave da anterior, ou `None` quando a chave nova seria outra.

    A chave só passa quando todo campo dela, salvo o `cNF`, sai igual: emitente, modelo, série, número, `tpEmis` e o
    mês do `dhEmi` (o mesmo instante que o gerador usa), e no mesmo ambiente, que não está na chave mas é outra
    sequência no autorizador. Sem isso a anterior fica com a chave que tem.
    """
    if anterior is None or numero is None or not mesmo_ambiente or not forma_chave(anterior.chave):
        # Sem a chave (já cedida a outra tentativa) não há o que passar adiante.
        return None
    partes = ChaveAcesso.parse(anterior.chave or "")
    if (
        partes.numero_int != numero
        or partes.serie_int != serie
        or partes.cnpj != emitente
        or partes.modelo != modelo
        or partes.tp_emis != tp_emis
        or partes.aamm != f"{em_brasilia(emissao or datetime.now(UTC)):%y%m}"
    ):
        return None
    return partes.c_nf


def estado_provado(documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Estado da NF-e ou NFC-e que tem o `nfeProc` gravado (ONB-031)."""
    return estado_com_prova(
        cancelada=foi_cancelada(documento),
        prova_ok=provas.prova_completa(
            provas.extrair_prova(documento.xml_autorizado),
            modelo=str(MODELOS[ModeloV2(registro.modelo)].codigo),
            tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
        ),
    )


def xml_servido(registro: DocumentoV2, documento: FiscalDocument | None) -> bytes:
    """O XML que a rota devolve (ONB-050): o processado, com a prova; em contingência, o assinado, que é o documento que
    circula até a autorização."""
    xml = None
    if documento is not None and registro.estado in COM_XML:
        xml = documento.xml_autorizado
    elif documento is not None and registro.estado == contingencia_v2.EM_CONTINGENCIA:
        xml = documento.xml_assinado
    if not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {registro.estado}"
        )
    return xml.encode("utf-8")


async def _saida(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
) -> DocumentoV2Out:
    prova = provas.extrair_prova(documento.xml_autorizado if documento else None)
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
        rejeicao=com_orientacao(MODELOS[ModeloV2(registro.modelo)].codigo, registro.rejeicao),
        contingencia=contingencia_v2.bloco(await contingencia_v2.linha_de(db, registro)),
        leiaute=LEIAUTE_NFE,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        sequencia_aviso=registro.sequencia_aviso,
        avisos=avisos_do_xml(documento.xml_assinado if documento else None),
    )


_RE_DH_EMI = re.compile(r"<dhEmi>([^<]+)<")


async def _emitido(
    db: AsyncSession,
    tenant: Tenant,
    pedido: PedidoV2NumeradoIn,
    registro: DocumentoV2,
    saida: DocumentoV2Out,
) -> EmissaoV2Out:
    if pedido.dhEmi is None:
        # A repetição avisa pela emissão da nota, e não pela hora em que o pedido voltou.
        documento = await _documento(db, registro)
        gravada = _RE_DH_EMI.search((documento and documento.xml_assinado) or "")
        # O `dhEmi` não tem fração de segundo, e o registro tem.
        emissao = (
            datetime.fromisoformat(gravada[1])
            if gravada
            else registro.created_at.replace(microsecond=0)
        )
        pedido = pedido.model_copy(update={"dhEmi": emissao})
    avisos = [
        *avisos_do_pedido(pedido),
        *await avisos_das_referencias(db, tenant.id, pedido),
        *avisos_do_total(saida.avisos),
    ]
    return EmissaoV2Out(**saida.model_dump(exclude={"avisos"}), avisos=avisos)


async def _certificado_ativo(db: AsyncSession, tenant: Tenant):
    """A1 ativo do tenant, aberto para assinar; quem chama confere o titular com o emitente."""
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o documento precisa ser assinado pelo emitente",
        )
    return await certificados.abrir_para_uso(db, registro, operacao="assinatura")


async def verificar_cota(cota: EmissaoCota, tenant: Tenant) -> None:
    """Recusa com `CodigoErro.COTA_EXCEDIDA` ou `CodigoErro.LIMITADOR_INDISPONIVEL` (a página do v2 lista o que é
    citado aqui)."""
    await exigir_cota(cota, str(tenant.id))


# ---------------------------------------------------------------------------- versão e capacidades


@router.get("/version", summary="Versão da API e do contrato")
async def versao_v2() -> dict[str, Any]:
    return {
        "api": APP_VERSION,
        "contrato": 2,
        "commit": os.environ.get("GIT_COMMIT") or None,
        "leiautes": [
            {"modelo": "nfe", **LEIAUTE_NFE},
            {"modelo": "nfce", **LEIAUTE_NFE},
            *(
                {"modelo": str(modelo), **motor.leiaute}
                for modelo, motor in MOTORES_PROPRIOS.items()
            ),
        ],
    }


def _motor_nfe(cfg: Modelo) -> bool:
    """Motor das rotas genéricas (NF-e e NFC-e); o modelo com router próprio não passa por elas."""
    return cfg.motor_v2 and cfg.slug not in MOTORES_PROPRIOS


def _leiaute(cfg: Modelo) -> dict[str, str] | None:
    if cfg.slug in MOTORES_PROPRIOS:
        return MOTORES_PROPRIOS[cfg.slug].leiaute
    return LEIAUTE_NFE if cfg.motor_v2 else None


def _so_o_dia(valor: Any) -> Any:
    """Só AAAA-MM-DD: sem isto o Pydantic lê número (`0`) como instante e aceita data com hora."""
    if isinstance(valor, str) and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", valor):
        raise ValueError("use AAAA-MM-DD")
    return valor


def _leiaute_na_data(modelo: ModeloV2, quando: date) -> dict[str, dict[str, Any] | None]:
    """O leiaute de cada ambiente em `quando` (ONB-090), com a fonte da data ou a pendência; `None` sem vigente."""
    saida: dict[str, dict[str, Any] | None] = {}
    for ambiente in vigencia.TABELA.get(modelo, {}):
        linha = vigencia.vigente(modelo, ambiente, quando)
        saida[ambiente.value] = (
            None
            if linha is None
            else {
                **linha.leiaute,
                "vigente_desde": linha.inicio.isoformat() if linha.inicio else None,
                "fonte": linha.fonte.onde if linha.fonte else None,
                "pendencia": linha.pendencia,
            }
        )
    return saida


def _conteudo_fiscal(cfg: Modelo, *, ambiente: str, data: date | None) -> dict[str, Any] | None:
    """O que o modelo aceita, com a data de cada recurso (`app.contrato_v2.vigencias`)."""
    motor = MOTORES_PROPRIOS.get(cfg.slug)
    if motor is not None:
        fixo = motor.conteudo_fiscal
    elif cfg.motor_v2:
        fixo = CAPACIDADES_NFCE if cfg.codigo == "65" else CAPACIDADES
    else:
        return None
    return {**fixo, **capacidades_na_data(str(cfg.slug), ambiente=ambiente, data=data)}


def _evento_declarado(evento: EventoModelo) -> dict[str, Any]:
    return {
        "tipo": evento.tipo,
        "codigo": evento.codigo,
        "implementado": evento.implementado,
        "prazo_horas": int(evento.prazo.total_seconds() // 3600) if evento.prazo else None,
        "fonte_prazo": evento.fonte_prazo,
    }


@router.get(
    "/capacidades",
    summary="O que cada modelo faz no contrato v2, por UF, município, ambiente e data",
    responses={422: {"description": "UF, município ou data inválidos"}},
)
async def capacidades(
    uf: str | None = Query(default=None, pattern=r"^[A-Za-z]{2}$", description="sigla da UF"),
    municipio: str | None = Query(
        default=None,
        pattern=r"^[0-9]{7}$",
        description="código IBGE: diz por onde a NFS-e do município é emitida (`nfse_no_municipio`)",
    ),
    ambiente: Literal["simulacao", "homologacao", "producao"] = Query(default="homologacao"),
    data: Annotated[
        date | None,
        BeforeValidator(_so_o_dia),
        Query(
            description=(
                "data de transmissão pretendida (AAAA-MM-DD, Brasília) para `leiaute_na_data`, a vigência dos "
                "eventos e o atendimento do município; sem ela, vale hoje (ONB-090)"
            )
        ),
    ] = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """`leiaute` é o pacote instalado, com a situação dele no `ambiente` e na `data`; `leiaute_na_data`, o que o
    autorizador valida em documento transmitido em `data`, qualquer que seja o `dhEmi`, em cada ambiente (a simulação
    segue a homologação), com a fonte da data. `null` no ambiente: não há leiaute instalado para o dia; só a NF-e e a
    NFC-e recusam a emissão por isso."""
    hoje = hoje_em_brasilia()
    quando = data or hoje
    if uf is not None and uf.upper() not in siglas():
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=f"UF desconhecida: {uf.upper()}")
    nfse: Atendimento | None = None
    if municipio is not None:
        nfse = await recorte.nfse_no_municipio(
            db, tenant.id, municipio=municipio, ambiente=ambiente, quando=quando
        )
        if nfse is None:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"o município {municipio} não está na tabela do IBGE",
            )
        if uf is not None and uf.upper() != nfse.uf:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"a UF {uf.upper()} não é a do município {municipio} ({nfse.uf})",
            )
        uf = nfse.uf
    sigla = uf.upper() if uf is not None else None
    tp = ambiente_do_contrato_v2(ambiente)
    com_rntrc = await registro_do_transportador.cnpjs_com_rntrc(db, tenant.id)
    modelos = []
    for cfg in MODELOS.values():
        leiaute = _leiaute(cfg)
        motor = MOTORES_PROPRIOS.get(cfg.slug)
        modelos.append(
            {
                "modelo": str(cfg.slug),
                "codigo": cfg.codigo,
                # O nome do contrato (ONB-210); `motor_v2` é o mesmo valor, no nome anterior.
                "motor": cfg.motor_v2,
                "motor_v2": cfg.motor_v2,
                "motor_v1": cfg.motor_v1,
                "ambientes": ["simulacao", "homologacao"] if cfg.motor_v2 else [],
                "producao_habilitada": cfg.modelo_de_producao in (tenant.producao_modelos or []),
                "leiaute": leiaute
                and recorte.leiaute_na_data(cfg.slug, leiaute, quando=quando, ambiente=ambiente),
                "leiaute_na_data": _leiaute_na_data(cfg.slug, quando),
                # ONB-043: as modalidades que o v2 transmite e regulariza; o detalhe de cada uma está em
                # GET /v2/{modelo}/contingencia.
                "contingencia": contingencia_v2.modalidades(cfg.slug),
                # ONB-042: serviços do modelo no v2. A NFCom não tem inutilização (MOC NFCom 1.00a §3.1: recepção,
                # consulta, status e eventos).
                "servicos": {
                    "inutilizacao": _motor_nfe(cfg),
                    # UF -> primeiro dia sem o serviço (ONB-042); as demais UFs seguem com ele.
                    "inutilizacao_encerrada": (
                        {uf: fim.isoformat() for uf, fim in INUTILIZACAO_ENCERRADA.items()}
                        if _motor_nfe(cfg)
                        else {}
                    ),
                    "inutilizacao_fonte": FONTE_INUTILIZACAO_ENCERRADA if _motor_nfe(cfg) else None,
                    "series": cfg.motor_v2,
                    # Só quem tem a rota de status: a consulta do catálogo (`status_servico.CONSULTAS`) ou o router
                    # próprio do motor. A NFS-e não tem o serviço (nem o Sistema Nacional nem o ABRASF 2.04).
                    "status_servico": cfg.motor_v2
                    and (
                        cfg.slug in status_por_modelo.CONSULTAS
                        or (motor is not None and motor.status_servico)
                    ),
                    "contingencia_transmitida": bool(contingencia_v2.modalidades(cfg.slug)),
                },
                # Serviços do autorizador da UF no catálogo, como em GET /v1/capacidades; nulo sem `uf` e em modelo
                # sem autorizador por UF (DC-e e NFS-e).
                "servicos_registrados": await servicos_da_uf(db, str(cfg.codigo), sigla, tp),
                "conteudo_fiscal": _conteudo_fiscal(cfg, ambiente=ambiente, data=data),
                "atende_o_municipio": (
                    recorte.atende(cfg.slug, nfse)
                    if cfg.slug in (ModeloV2.NFSE_NACIONAL, ModeloV2.NFSE_MUNICIPAL)
                    else None
                ),
                "eventos": [
                    {
                        **_evento_declarado(evento),
                        **recorte.vigencia_do_evento(evento, quando=quando, ambiente=ambiente),
                    }
                    for evento in cfg.eventos
                ],
                # Eventos de quem recebe o documento, pedidos em /v2/recebidos/{chave}.
                "eventos_recebidos": [
                    _evento_declarado(evento) for evento in EVENTOS_DO_RECEBIDO.get(cfg.slug, ())
                ],
                # ONB-181: os papéis do tenant na DC-e; `null`, o operador não declarou.
                **({"papeis": tenant.papeis_dce} if cfg.slug is ModeloV2.DCE else {}),
            }
        )
    return {
        "contrato": 2,
        "data": quando.isoformat(),
        "filtros": {
            "uf": sigla,
            "municipio": municipio,
            "ambiente": ambiente,
            "data": quando.isoformat(),
        },
        "nfse_no_municipio": asdict(nfse) if nfse is not None else None,
        # ONB-T29: só sim, por CNPJ do estabelecimento; o número nunca sai do cofre.
        "transportador": {"rntrcConfigurado": dict.fromkeys(com_rntrc, True)},
        "modelos": modelos,
    }


# ---------------------------------------------------------------------------- emissão


@router.post(
    "/{modelo}/documentos",
    dependencies=[Depends(tolerar_texto)],
    response_model=EmissaoV2Out,
    status_code=HTTP_201,
    summary="Emite o documento: valida, monta, assina, valida no XSD e transmite",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, ou tentativa anterior não final"},
        422: {"description": "Pedido inválido, total ou tributo divergente"},
        501: {"description": "Modelo sem motor no contrato v2"},
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir_documento(
    modelo: ModeloV2,
    pedido: PedidoV2NumeradoIn,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
) -> EmissaoV2Out:
    cfg = _modelo_com_motor(modelo)
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, modelo)
    exigir_escopo_de_transmissao(tenant)

    dados = pedido.model_dump(mode="json")
    hash_pedido = hash_canonico(numeracao_v2.representacao_canonica(dados))
    await travar(db, tenant.id, f"v2:{modelo}:{pedido.referencia}")

    existente = await registro_da_emissao(db, tenant, modelo, pedido.referencia)
    if existente is not None:
        antes = numeracao_v2.representacao_canonica(numeracao_v2.representacao_anterior(dados))
        if existente.hash_pedido not in (hash_pedido, hash_canonico(antes)):
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        saida = await _saida(db, existente, await _documento(db, existente), ja_existia=True)
        return await _emitido(db, tenant, pedido, existente, saida)
    exigir_inteiros(pedido)

    numeracao_v2.conferir_numero_explicito(pedido)
    _conferir_tp_emis(pedido, str(cfg.codigo))
    convertido = _com_contingencia(converter(pedido, modelo_codigo=str(cfg.codigo)), pedido)
    await recusar_tipo_2(db, tenant.id, pedido)
    regra = regras.MODALIDADES.get((str(cfg.codigo), pedido.tpEmis))
    posterior = regra is not None and regra.transmissao_posterior
    if pedido.nfce is not None or pedido.tpImp == "6":
        # QR Code v3 (o /v2 não monta o v2) e URLs da UF conferidos no registry antes de numerar; sem URL no pedido,
        # as da fonte entram na nota. A NF-e com tpImp 6 usa as da NFC-e (NT 2026.002 v1.11, ZX02-20).
        informado = pedido.nfce or NfceV2In()
        try:
            urls = qrcode_uf.resolver(
                uf=pedido.emitente.uf,
                tp_amb=tp_amb_do_contrato_v2(pedido.ambiente),
                versao="3",
                url_qrcode=informado.url_qrcode,
                url_consulta=informado.url_consulta,
                tp_emis=pedido.tpEmis,
                pessoa_fisica=pedido.emitente.cpf is not None,
                hoje=datetime.now(FUSO_BRASILIA).date(),
            )
        except qrcode_uf.QrCodeRecusado as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
        convertido = replace(
            convertido,
            pedido=convertido.pedido.model_copy(
                update={"url_qrcode": urls.url_qrcode, "url_consulta": urls.url_consulta}
            ),
        )
    numero: int | None = pedido.numero
    raiz: str | None = None
    documento_anterior: FiscalDocument | None = None
    ambiente_anterior: str | None = None
    descartados: tuple[uuid.UUID, ...] = ()
    refeita: DocumentoContingencia | None = None
    if pedido.substitui_referencia is not None:
        # A trava da venda e a da referência anterior: a devolução da chave, a reconsulta da anterior e outra
        # substituição da mesma venda esperam. Quem grava a prova por outra rota (v1, recibo) não as toma; por isso a
        # cadeia é conferida de novo, com os documentos travados, logo antes do envio (`reconferir_venda`).
        raiz = await travar_cadeia(db, tenant, modelo, pedido.substitui_referencia)
        await travar(db, tenant.id, f"v2:{modelo}:{pedido.substitui_referencia}")
        # A anterior podia estar em criação quando a raiz foi calculada (revisão def7): conferida de novo, já travada.
        await conferir_raiz(db, tenant, modelo, pedido.substitui_referencia, raiz)
        anterior = await buscar_registro(db, tenant, modelo, pedido.substitui_referencia)
        if anterior is None:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"substitui_referencia {pedido.substitui_referencia} não existe",
            )
        await db.refresh(anterior)
        if anterior.estado not in SUBSTITUIVEIS:
            raise ErroDeCliente(
                CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
                detalhe=f"a referência anterior está em {anterior.estado}",
            )
        await conferir_venda(db, tenant, modelo, raiz, ambiente=pedido.ambiente)
        documento_anterior = await _documento(db, anterior)
        ambiente_anterior = tp_amb_do_contrato_v2(anterior.ambiente)
        refeita = await contingencia_v2.linha_da_anterior(
            db, tenant.id, documento_anterior, tp_emis=pedido.tpEmis
        )
        if numero is None and (
            documento_anterior is None
            or contingencia_v2.numero_volta(documento_anterior, tp_emis=pedido.tpEmis)
        ):
            # ONB-022: rejeição não consome o número (MOC 7.0 §5.1.6); a tentativa nova o reaproveita.
            numero = await numeracao_v2.numero_reaproveitavel(
                db,
                anterior=anterior,
                documento_anterior=documento_anterior,
                emitente=pedido.emitente.identificador,
                tp_amb=tp_amb_do_contrato_v2(pedido.ambiente),
                serie=pedido.serie,
            )
            # A cadeia inteira de tentativas descartadas: o número que passa de rejeitada em rejeitada.
            descartados = await numeracao_v2.documentos_descartados_da_cadeia(db, anterior)

    if pedido.tpEmis == contingencia_v2.TPEMIS_EPEC:
        destinatario = convertido.conteudo.destinatario
        await nfe_emissao.exigir_epec_possivel(
            db,
            tenant_id=tenant.id,
            pedido=convertido.pedido,
            destinatario=destinatario.documento if destinatario is not None else None,
            ambiente=ambiente_do_contrato_v2(pedido.ambiente),
        )
    enderecos_svc = await nfe_emissao.enderecos_da_svc(
        db, pedido=convertido.pedido, ambiente=ambiente_do_contrato_v2(pedido.ambiente)
    )
    await verificar_cota(cota, tenant)
    certificado = await _certificado_ativo(db, tenant)
    if enderecos_svc is not None:
        await nfe_emissao.exigir_svc_em_operacao(
            transporte_real,
            url=enderecos_svc.url_status,
            uf=pedido.emitente.uf.upper(),
            ambiente=ambiente_do_contrato_v2(pedido.ambiente),
            svc=enderecos_svc.svc,
        )
    # Depois do certificado: abri-lo pode esperar a LCR pela rede, e a trava da série não fica segura nessa espera.
    await exigir_emitente_pf(
        db,
        tenant.id,
        cpf=pedido.emitente.cpf,
        uf=pedido.emitente.uf,
        ie=pedido.emitente.ie,
        serie=pedido.serie,
        tipo_emissao=pedido.tpEmis,
        modelo=int(cfg.codigo or 0),
    )
    # CNPJ-base para o CNPJ (MOC 7.0, regra 213), CPF inteiro para o CPF (F03A, 227).
    exigir_certificado_do_emitente(
        certificado,
        Identidade("CPF", pedido.emitente.cpf)
        if pedido.emitente.cpf is not None
        else Identidade("CNPJ", pedido.emitente.cnpj or ""),
    )
    uf = pedido.emitente.uf.upper()
    if enderecos_svc is not None:
        url = enderecos_svc.url_autorizacao
    elif posterior:
        # Nada é transmitido agora: o autorizador normal pode nem estar no ar.
        url = ""
    else:
        url = await _url(
            db,
            ambiente=pedido.ambiente,
            modelo=str(cfg.codigo),
            uf=uf,
            servico=ServicoSefaz.NFE_AUTORIZACAO,
        )
    transporte: TransporteSOAP = (
        SefazSimulada(pedido.cenario_simulacao or "autorizar")
        if pedido.ambiente == "simulacao"
        else transporte_real
    )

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
    db.add(registro)
    await db.flush()

    escolhido: dict[str, int | None] = {"numero": None}
    #: `cNF` da tentativa descartada que entrega o número: a refeita sai com a mesma chave (MOC 7.0 §5.1.6).
    cnf_herdado: list[str] = []

    def ajustar(nota: NotaFiscal) -> None:
        # O conteúdo fiscal pronto já viaja no pedido convertido (`PedidoNfeProntoIn`); só falta o `dhEmi`.
        nota.dh_emissao = convertido.dh_emissao
        if escolhido["numero"] is not None:
            nota.numero = escolhido["numero"]
        if cnf_herdado:
            nota.codigo_numerico = cnf_herdado[0]

    def ao_persistir(documento: FiscalDocument) -> None:
        registro.fiscal_document_id = documento.id
        registro.estado = "processando"
        if escolhido["numero"] is not None:
            documento.numero = str(escolhido["numero"])
        if enderecos_svc is not None:
            linhas_svc.append(
                contingencia.registrar(
                    db,
                    documento=documento,
                    modelo=str(cfg.codigo),
                    tp_emis=pedido.tpEmis,
                    uf=uf,
                    ambiente=tp_amb_do_contrato_v2(pedido.ambiente),
                    emitido_em=convertido.dh_emissao or datetime.now(UTC),
                    autorizador=enderecos_svc.svc,
                    dh_cont=pedido.dhCont,
                    justificativa=(pedido.xJust or "").strip(),
                    refeita=linha_refeita(),
                )
            )

    #: A linha da NF-e enviada à SVC, gravada com o documento, antes do envio.
    linhas_svc: list[DocumentoContingencia] = []

    def linha_refeita() -> DocumentoContingencia | None:
        """A linha da tentativa anterior segue com o documento novo só se ele leva o número dela no mesmo `tpEmis`."""
        if refeita is None or not cnf_herdado or refeita.tp_emis != pedido.tpEmis:
            return None
        return refeita

    async def preparar_numero() -> None:
        if numero is not None:
            escolhido["numero"] = await numeracao_v2.preparar(
                db,
                tenant_id=tenant.id,
                emitente=pedido.emitente.identificador,
                tipo_documento=(TipoDocumento.NFCE if cfg.codigo == "65" else TipoDocumento.NFE),
                modelo=str(cfg.codigo),
                serie=pedido.serie,
                tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
                numero=numero,
                explicito=pedido.numero is not None,
                exceto=descartados,
            )
            cnf = _cnf_da_mesma_chave(
                documento_anterior,
                numero=escolhido["numero"],
                serie=pedido.serie,
                emitente=pedido.emitente.identificador,
                modelo=str(cfg.codigo),
                tp_emis=pedido.tpEmis,
                emissao=convertido.dh_emissao,
                mesmo_ambiente=ambiente_anterior == tp_amb_do_contrato_v2(registro.ambiente),
            )
            if cnf is not None and documento_anterior is not None:
                # Mesmo número no mesmo mês, com o `cNF` da anterior (o sorteio vale para número novo), dá a mesma
                # chave: é a NF-e rejeitada "corrigida e novamente transmitida" (MOC 7.0 §5.1.6). A tentativa
                # anterior, que o autorizador descartou, entrega a chave à nova; o XML dela continua guardado.
                # Outro número, outra série ou outra forma de emissão dariam outra chave: a anterior fica com a dela.
                cnf_herdado[:] = [cnf]
                documento_anterior.chave = None
                await db.flush()

    async def reconferir_venda() -> None:
        """A prova de outra tentativa da venda pode ter sido gravada enquanto esta esperava a rede (certificado, status da
        SVC): a cadeia é conferida de novo na transação que grava esta, logo antes do commit que a confirma, com os
        documentos travados (quem grava a prova trava o documento). Roda em todo caminho que grava a substituta: o envio
        (`tpEmis` 1, 6 e 7, simulação inclusive, por `app.nfe.servico.emitir`) e a contingência que grava antes de
        transmitir (EPEC, FS-DA, NFC-e off-line, por `_emitir_sem_autorizacao`). Barrada, a transação é desfeita, e o
        número volta."""
        if raiz is not None:
            await db.flush()
            await conferir_venda(
                db, tenant, modelo, raiz, ambiente=pedido.ambiente, exceto=registro.id, travar=True
            )

    if posterior:
        saida = await _emitir_sem_autorizacao(
            db,
            tenant,
            registro,
            pedido=convertido.pedido,
            certificado=certificado,
            transporte=transporte,
            preparar_numero=preparar_numero,
            ajustar_nota=ajustar,
            linha_refeita=linha_refeita,
            antes_de_confirmar=reconferir_venda,
            chave_do_epec=(
                refeita.chave
                if refeita is not None and contingencia.epec_registro(refeita)
                else None
            ),
        )
        return await _emitido(db, tenant, pedido, registro, saida)

    async def emitir_numerado() -> emissao.ResultadoEmissao:
        # Dentro do circuito: com ele aberto nada é reservado nem ajustado (ONB-022/023).
        await preparar_numero()
        return await emissao.emitir(
            db,
            tenant_id=tenant.id,
            pedido=convertido.pedido,
            certificado=certificado,
            transporte=transporte,
            url=url,
            ambiente=ambiente_do_contrato_v2(registro.ambiente),
            serie=pedido.serie,
            ajustar_nota=ajustar,
            ao_persistir=ao_persistir,
            antes_do_envio=reconferir_venda,
        )

    chave_circuito = _circuito(
        pedido.ambiente,
        enderecos_svc.svc if enderecos_svc is not None else uf,
        "autorizacao",
        str(cfg.codigo),
    )
    try:
        resultado = await executar(
            registro_padrao,
            chave_circuito,
            emitir_numerado,
            erros_transitorios=(ErroTransporte,),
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
    except ErroValidacaoNFe as exc:
        # XSD oficial recusou o XML montado: nada saiu. A transação é desfeita (número e registro
        # voltam), então a mesma referência pode ser corrigida e reenviada.
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=str(exc),
            detalhes=[{"regra": "XSD oficial do leiaute 4.00", "recebido": str(exc)[:500]}],
        ) from exc
    except ErroDeCliente as exc:
        # O serviço não achou o documento ao voltar da rede: a chave dele voltou à tentativa anterior, que o
        # autorizador autorizou (`_chave_de_outra_tentativa`), e o desfecho desta já está gravado.
        if (
            exc.codigo is not CodigoErro.DOCUMENTO_NAO_ENCONTRADO
            or not await fechado_por_outra_requisicao(db, registro)
        ):
            raise
        await db.commit()
        return await _emitido(
            db, tenant, pedido, registro, await _saida(db, registro, await _documento(db, registro))
        )
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que a nota não foi recebida (`soap:Receiver` acusa o servidor), e o
        # número fica preso até a reconsulta decidir. Fechado por outra requisição (a devolução da chave, por exemplo),
        # nem o registro nem a linha mudam. A linha da SVC antes do registro.
        await _travar_linhas(db, linhas_svc)
        if not await fechado_por_outra_requisicao(db, registro):
            for linha in linhas_svc:
                contingencia.anotar_sem_confirmacao(linha, motivo=str(exc) or "sem resposta")
            registro.estado = "situacao_incerta"
            await avisar(db, tenant, registro)
        else:
            _anotar_transmissao_sobre_a_prova(linhas_svc, motivo=str(exc) or "sem resposta")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=str(exc) or "o autorizador não respondeu depois do envio",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc

    prova = provas.extrair_prova(
        resultado.xml_autorizado.decode("utf-8") if resultado.xml_autorizado else None
    )
    # O documento está travado pelo serviço (documento antes do registro). Outro caminho que decidiu o registro enquanto
    # este estava na rede (a prova gravada por `registrar_autorizacao`, a devolução da chave) o tirou de `processando`.
    # A rejeição que chega depois de a reconsulta ter dado o 217 (`erro_envio`) também é descartada: os dois estados são
    # substituíveis, e a autorização, se vier, já levou o registro junto (`registro_acompanha_prova`).
    fechado = await fechado_por_outra_requisicao(db, registro) or registro.estado != "processando"
    prova_ok = provas.prova_completa(
        prova, modelo=str(cfg.codigo), tp_amb=tp_amb_do_contrato_v2(registro.ambiente)
    )
    if resultado.cancelada and not fechado:
        registro.estado = estado_com_prova(cancelada=True, prova_ok=prova_ok)
    elif not fechado:
        registro.estado = provas.estado_do_desfecho(
            cstat=resultado.cstat, autorizada=resultado.autorizada, prova_ok=prova_ok
        )
        if not resultado.autorizada and registro.estado != "processando":
            registro.rejeicao = sem_apagar_divergencia(
                registro, {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
            )
    # As linhas foram lidas antes da rede: relidas (já travadas pelo serviço, antes do documento), mostram se a prova
    # (da v1 no meio do envio, ou a do próprio retorno) já as fechou.
    await _travar_linhas(db, linhas_svc)
    for linha in linhas_svc:
        if linha.status == STATUS_AUTORIZADA:
            # A prova fechou a linha antes desta resposta (no próprio envio ou pela v1 no meio dele).
            contingencia.anotar_transmissao(linha, cstat=resultado.cstat, motivo=resultado.motivo)
        elif resultado.cstat in provas.CSTAT_INCERTA:
            contingencia.anotar_duplicidade(linha, cstat=resultado.cstat, motivo=resultado.motivo)
        else:
            contingencia.anotar_tentativa(
                linha,
                cstat=resultado.cstat,
                motivo=resultado.motivo,
                # A contingência acaba na autorização; o cancelamento posterior não a transforma em rejeição.
                autorizada=resultado.autorizada or resultado.cancelada,
            )
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": pedido.referencia,
            "cstat": resultado.cstat,
            "ambiente": pedido.ambiente,
            "modelo": str(modelo),
        },
    )
    if not fechado:
        await avisar(db, tenant, registro)
    await db.commit()
    return await _emitido(
        db, tenant, pedido, registro, await _saida(db, registro, await _documento(db, registro))
    )


#: `tpEmis` de cada modelo do router genérico (MOC 7.0 Anexo III §2.1.5 e Anexo IV §3).
_TPEMIS = {"55": ("1", "4", "5", "6", "7"), "65": ("1", "4", "9")}


def _conferir_tp_emis(pedido: PedidoV2NumeradoIn, codigo: str) -> None:
    """A forma de emissão existe no modelo, na UF e no ambiente; recusa antes do número, do certificado e da rede."""
    motivo = None
    if pedido.tpEmis not in _TPEMIS[codigo]:
        motivo = f"tpEmis {pedido.tpEmis} não existe no modelo {codigo}: use {', '.join(_TPEMIS[codigo])}"
    elif codigo == "65" and pedido.tpEmis == "4" and pedido.emitente.uf.upper() != "SP":
        motivo = EPEC_NFCE_FORA
    elif pedido.tpEmis in regras.TPEMIS_SVC_NFE and pedido.ambiente == "simulacao":
        motivo = "a simulação não tem SVC: use tpEmis 1, 4 ou 5"
    if motivo is not None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=motivo,
            detalhes=[{"campo": "tpEmis", "recebido": pedido.tpEmis}],
        )
    exigir_tpemis_do_cpf(pedido.emitente.cpf, tipo_emissao=pedido.tpEmis, modelo=int(codigo))
    contingencia_v2.conferir_entrada(
        pedido.dhCont, emissao=pedido.dhEmi or datetime.now(FUSO_BRASILIA)
    )


def _com_contingencia(convertido: PedidoConvertido, pedido: PedidoV2NumeradoIn) -> PedidoConvertido:
    if pedido.dhCont is None or pedido.xJust is None:
        return convertido
    entrada = ContingenciaIn(dh_cont=pedido.dhCont, justificativa=pedido.xJust)
    return replace(
        convertido,
        pedido=convertido.pedido.model_copy(
            update={"tipo_emissao": pedido.tpEmis, "contingencia": entrada}
        ),
    )


async def _emitir_sem_autorizacao(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    *,
    pedido: PedidoNfeIn,
    certificado: Any,
    transporte: TransporteSOAP,
    preparar_numero: Callable[[], Awaitable[None]],
    ajustar_nota: Callable[[NotaFiscal], None],
    linha_refeita: Callable[[], DocumentoContingencia | None],
    antes_de_confirmar: Callable[[], Awaitable[None]],
    chave_do_epec: str | None,
) -> DocumentoV2Out:
    """Off-line (NFC-e), FS-DA e EPEC: gera, assina e grava com o prazo da regularização, sem transmitir a nota.

    `antes_de_confirmar` roda na transação que grava o documento, antes da trilha e do primeiro commit (e, no EPEC,
    antes do envio do evento): a venda conferida de novo (`reconferir_venda`), com os documentos da cadeia travados
    antes da cabeça da trilha (ordem única das travas). O que ela recusar desfaz o documento e o número.

    O EPEC sai logo depois, com o documento já confirmado; sem resposta, o documento fica em `situacao_incerta` e a
    regularização (rota ou worker) o repete. A nota refeita de um EPEC registrado leva a chave dele, e o EPEC não sai
    de novo.
    """
    await preparar_numero()
    try:
        emitido = await contingencia_nfe.emitir_sem_autorizacao(
            db,
            tenant_id=tenant.id,
            invoice_id=None,
            pedido=pedido,
            certificado=certificado,
            ambiente=ambiente_do_contrato_v2(registro.ambiente),
            ator=tenant.api_key_prefix,
            ajustar_nota=ajustar_nota,
            refeita=linha_refeita(),
            antes_de_auditar=antes_de_confirmar,
        )
    except ErroValidacaoNFe as exc:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=str(exc),
            detalhes=[{"regra": "XSD oficial do leiaute 4.00", "recebido": str(exc)[:500]}],
        ) from exc
    linha = emitido.linha
    if chave_do_epec not in (None, linha.chave):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "a nota refeita precisa da chave do EPEC registrado: mesma série, mesmo emitente e dhEmi no mesmo mês "
                "(MOC 7.0 §3.3.11)"
            ),
        )
    registro.fiscal_document_id = emitido.documento.id
    estado = contingencia_v2.estado_da_linha(linha)
    assert estado is not None  # linha recém-criada, do autorizador normal
    registro.estado = estado
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=linha.chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": registro.referencia,
            "tp_emis": linha.tp_emis,
            "ambiente": registro.ambiente,
            "modelo": registro.modelo,
        },
    )
    if registro.estado == contingencia_v2.EM_CONTINGENCIA:
        await avisar_mudanca(db, tenant, registro, anterior="recebido")
        await db.commit()
        return await _saida(db, registro, emitido.documento)

    # Documento e prazo gravados antes de falar com o autorizador do EPEC.
    await db.commit()
    falha: ErroDeCliente | None = None
    try:
        await contingencia_nfe.registrar_epec_da_nfe(
            db,
            tenant_id=tenant.id,
            ator=tenant.api_key_prefix,
            linha=linha,
            documento=emitido.documento,
            certificado=certificado,
            transporte=transporte,
            url=URL_SIMULADOR if registro.ambiente == "simulacao" else None,
        )
    except ErroDeCliente as exc:
        falha = exc
    await db.refresh(registro, with_for_update=True)
    if registro.sequencia_aviso == 0:
        # Sem desfecho do EPEC: nada mudou o estado, e o cliente ainda não foi avisado do documento.
        await avisar(db, tenant, registro)
    await db.commit()
    if falha is not None and falha.codigo is CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL:
        # Barrado antes de sair: a resposta diz qual tentativa da venda barra.
        raise falha
    if falha is not None:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="o EPEC ficou sem registro confirmado; o documento está gravado e o DANFE não pode ser impresso",
            pode_ter_sido_processada=True,
            referencia=registro.referencia,
            proxima_acao=f"POST /v2/{registro.modelo}/documentos/{registro.referencia}/regularizar",
        ) from falha
    return await _saida(db, registro, emitido.documento)


# ---------------------------------------------------------------------------- consulta


@router.get(
    "/{modelo}/documentos/{referencia}",
    response_model=DocumentoV2Out,
    summary="Estado do documento com prova, sem ir à autoridade",
)
async def consultar_documento(
    modelo: ModeloV2,
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> DocumentoV2Out:
    _modelo_com_motor(modelo)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    return await _saida(db, registro, await _documento(db, registro))


def emissao_pode_estar_ativa(registro: DocumentoV2) -> bool:
    """`processando` recente: a emissão original pode ainda estar enviando o lote.

    `situacao_incerta` só é gravado pela própria emissão depois que o envio falhou, então ali ela já
    terminou. `processando` é gravado antes da rede e só muda quando a emissão grava o desfecho.
    """
    if registro.estado != "processando":
        return False
    return datetime.now(UTC) - registro.updated_at < EMISSAO_ATIVA_MAXIMA


@router.post(
    "/{modelo}/documentos/{referencia}/reconsultar",
    response_model=DocumentoV2Out,
    summary="Consulta a autoridade agora e grava o veredito (nunca reenvia)",
    description=DESCRICAO_RECONSULTAR,
)
async def reconsultar_documento(
    modelo: ModeloV2,
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    return await _reconsultar(
        modelo, referencia, tenant=tenant, db=db, transporte_real=transporte_real
    )


async def _reconsultar(
    modelo: ModeloV2,
    referencia: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
    pela_anterior: bool = False,
) -> DocumentoV2Out:
    """A reconsulta do documento. `pela_anterior`: chamada pela reconsulta da tentativa que cedeu a chave a esta, que
    pergunta pela chave também com esta terminada sem nota (`rejeitado`, `erro_envio`): o lote da anterior pode ter
    chegado depois."""
    cfg = _modelo_com_motor(modelo)
    # Mesma trava da emissão e da substituição: a troca para `erro_envio` e a checagem de
    # `substitui_referencia` não se cruzam.
    await travar(db, tenant.id, f"v2:{modelo}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    if await rotas_de_contingencia().reconsultar(db, tenant, registro, transporte=transporte_real):
        return await _saida(db, registro, await _documento(db, registro))
    documento = await _documento(db, registro)
    if registro.estado == "cancelamento_pendente":
        # Quem decide é a prova do evento, que a consulta de situação lista.
        await reconsultar_cancelamentos(
            db,
            tenant,
            registro,
            lambda pendente: reconsultar_evento(
                modelo, referencia, pendente, tenant, db, transporte_real
            ),
        )
        return await _saida(db, registro, await _documento(db, registro))
    if documento is not None and not documento.chave and documento.numero:
        herdeira = await _herdeira_da_chave(db, tenant, modelo, registro, documento)
        if herdeira is not None and (
            herdeira.estado in A_RECONSULTAR
            or (registro.estado == "erro_envio" and herdeira.estado in SUBSTITUIVEIS)
        ):
            # A chave passou à substituta: quem pergunta é ela, com o desfecho dela desconhecido ou também sem nota
            # (o "não consta" que encerrou esta não é definitivo enquanto a chave não tem nota de outro XML). A
            # resposta pode devolver a autorização a esta tentativa (`_chave_de_outra_tentativa`). Sem segurar a
            # trava desta: a da substituta vem antes, como na reconsulta dela.
            await db.commit()
            await _reconsultar(
                modelo,
                herdeira.referencia,
                tenant=tenant,
                db=db,
                transporte_real=transporte_real,
                pela_anterior=True,
            )
            await db.refresh(registro)
            return await _saida(db, registro, await _documento(db, registro))
    if (
        documento is None
        or not documento.chave
        or not await _perguntar(db, tenant, registro, documento, pela_anterior=pela_anterior)
    ):
        # Estado final, ou nada saiu do serviço: não há o que perguntar à autoridade.
        return await _saida(db, registro, documento)
    if documento.protocolo:
        return await _completar_prova(
            db, tenant, cfg, registro, documento, transporte_real, referencia=referencia
        )

    url = await _url_consulta(db, cfg, registro, documento)
    transporte = SefazSimulada() if registro.ambiente == "simulacao" else transporte_real
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    # A consulta só lê: a trava da referência sai antes da rede e volta para gravar.
    await db.commit()
    try:
        resultado = await reconciliar(
            db,
            tenant_id=tenant.id,
            chave=documento.chave,
            transporte=transporte,
            url=url,
            ambiente=tp_amb_do_contrato_v2(registro.ambiente),
            modelo_esperado=str(cfg.codigo),
            origem=Origem(tenant.api_key_prefix, f"v2.{modelo}.reconsultar"),
        )
    except ProtocoloDeOutraAssinatura as exc:
        return await _chave_de_outra_tentativa(
            db, tenant, modelo, registro, documento, exc, referencia=referencia
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na consulta: ela só lê, nada é gravado, e a reconsulta seguinte decide (502, como nos outros
        # modelos).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado. Repita a reconsulta",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta: {exc}",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    except DocumentoFiscalRemovido as exc:
        # A chave mudou de documento enquanto esta perguntava (outra reconsulta a devolveu à anterior): vale o
        # estado gravado. Só é 404 se o documento deste registro não existe mais.
        await db.commit()
        await db.refresh(registro)
        atual = await _documento(db, registro)
        if atual is None:
            raise _documento_fiscal_removido(referencia) from exc
        await db.refresh(atual)
        return await _saida(db, registro, atual)
    except NfeProcInvalido as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"a consulta devolveu protocolo que não prova esta chave ({exc.motivo}: {exc.detalhe}); "
                "nada foi gravado. Reconsulte"
            ),
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc

    await travar(db, tenant.id, f"v2:{modelo}:{referencia}")
    await contingencia_v2.linha_de(db, registro, travar=True)  # a linha antes do registro
    fechado = await fechado_por_outra_requisicao(db, registro)
    anterior = registro.estado
    if (resultado.autorizada or resultado.cancelada) and not fechado:
        registro.estado = estado_provado(documento, registro)
        registro.rejeicao = None
    elif resultado.cstat == "217" and not emissao_ativa and anterior in A_RECONSULTAR:
        # "Não consta" depois que a emissão original terminou: nada chegou à autoridade. A tentativa
        # terminou sem nota e pode ser substituída. Com a emissão ainda em andamento o 217 não prova nada
        # (o lote pode estar a caminho), e o estado fica como está.
        registro.estado = "erro_envio"
        # 539 (número de outra nota) segue marcado depois do 217: a marca prende o número para sempre.
        registro.rejeicao = sem_apagar_divergencia(
            registro,
            numeracao_v2.manter_marca_do_numero(
                registro.rejeicao, {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
            ),
        )
    await _fechar_svc(db, registro, documento, cstat=resultado.cstat)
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
        detalhe={"chave": documento.chave, "cstat": resultado.cstat, "idempotency_key": referencia},
    )
    await db.commit()
    return await _saida(db, registro, documento)


async def _perguntar(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    documento: FiscalDocument,
    *,
    pela_anterior: bool,
) -> bool:
    """A reconsulta pergunta ao autorizador? Sempre sem desfecho (`A_RECONSULTAR`). Em `erro_envio` também, e na
    herdeira da chave terminada sem nota: o "não consta" (217) pode ser desmentido pelo lote que chega depois, e só deixa
    de valer a pergunta com o número inutilizado ou com nota de outro XML na chave (a protocolada não pergunta)."""
    if registro.estado in A_RECONSULTAR:
        return True
    divergente = (registro.rejeicao or {}).get(
        "codigo"
    ) == CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value
    if divergente or not (
        registro.estado == "erro_envio"
        or (
            registro.estado in SUBSTITUIVEIS
            and (pela_anterior or await _herdou_a_chave(db, tenant, registro, documento))
        )
    ):
        return False
    # A chave gravada; o documento que já tem o protocolo segue para `_completar_prova`, que não pergunta de novo.
    partes = ChaveAcesso.parse(documento.chave or "")
    return not await numeracao_v2.numero_inutilizado(
        db,
        tenant_id=tenant.id,
        emitente=partes.cnpj,
        tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
        modelo=partes.modelo,
        serie=int(partes.serie),
        numero=partes.numero_int,
    )


async def _herdou_a_chave(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, documento: FiscalDocument
) -> bool:
    """Uma tentativa anterior da cadeia em `erro_envio` (lote que pode chegar depois do 217) cedeu a chave a esta
    (`_cnf_da_mesma_chave`): a nota dela pode chegar com esta chave, e a reconsulta desta, terminada sem nota, pergunta.
    A rejeitada que cedeu a chave não tem nota a chegar."""
    referencia = registro.substitui_referencia
    while referencia and (
        anterior := await buscar_registro(db, tenant, ModeloV2(registro.modelo), referencia)
    ):
        dela = await _documento(db, anterior)
        if (
            anterior.estado == "erro_envio"
            and dela is not None
            and not dela.chave
            and dela.numero == documento.numero
        ):
            return True
        referencia = anterior.substitui_referencia
    return False


#: Estados do registro que a prova gravada no documento ainda decide: sem desfecho ou terminados sem nota.
SEM_NOTA = frozenset({"recebido"}) | A_RECONSULTAR | SUBSTITUIVEIS


async def registro_acompanha_prova(db: AsyncSession, documento: FiscalDocument) -> None:
    """O registro do `/v2` da NF-e ou NFC-e cujo documento acabou de ganhar a prova passa ao estado provado, com aviso,
    em qualquer estado em que ainda não tinha nota (`SEM_NOTA`). Chamada por
    `app.nfe.reconciliacao.registrar_autorizacao`, na transação dela, com o documento já travado: o registro vem depois
    dele, relido com trava (o aviso numera sobre o valor gravado, não sobre o da sessão). A linha da contingência vai
    junto: quem travou o documento já a travou antes dele (`reler_com_trava`, a ordem de `travar_cadeia`)."""
    # O que quem chama anotou e ainda não gravou (a tentativa na linha da contingência, na regularização) vai ao banco
    # antes das releituras abaixo, que trocam os objetos da sessão pelo que está gravado.
    await db.flush()
    registro = await db.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == documento.tenant_id,
            DocumentoV2.fiscal_document_id == documento.id,
            DocumentoV2.modelo.in_((ModeloV2.NFE.value, ModeloV2.NFCE.value)),
            DocumentoV2.estado.in_(SEM_NOTA),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if registro is None or estado_provado(documento, registro) == registro.estado:
        return
    registro.estado = estado_provado(documento, registro)
    registro.rejeicao = None
    # A linha da SVC fecha com a prova, em qualquer estado; o retorno do envio que chegar depois só anota a transmissão
    # (`contingencia.anotar_transmissao`), sem reabrir a linha.
    await _fechar_svc(db, registro, documento, cstat="100")
    tenant = await db.get(Tenant, registro.tenant_id)
    assert tenant is not None
    await avisar(db, tenant, registro)


async def registro_acompanha_cancelamento(db: AsyncSession, documento: FiscalDocument) -> None:
    """O registro do `/v2` da nota que uma consulta provou cancelada passa a `cancelado`, com aviso. Na transação de quem
    chama, que já travou o documento. Vale de qualquer estado: a nota que estava em contingência também avisa a saída
    dela, e a que estava sem desfecho passa direto a `cancelado`, com um aviso só."""
    await db.flush()
    registro = await db.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == documento.tenant_id,
            DocumentoV2.fiscal_document_id == documento.id,
            DocumentoV2.modelo.in_((ModeloV2.NFE.value, ModeloV2.NFCE.value)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if registro is None:
        return
    anterior, registro.estado = registro.estado, "cancelado"
    registro.rejeicao = None
    tenant = await db.get(Tenant, registro.tenant_id)
    assert tenant is not None
    await avisar_mudanca(db, tenant, registro, anterior=anterior)


async def _herdeira_da_chave(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    registro: DocumentoV2,
    documento: FiscalDocument,
) -> DocumentoV2 | None:
    """A substituta que está com a chave que esta tentativa cedeu (`_cnf_da_mesma_chave`): a chave do XML assinado desta."""
    inf = etree.fromstring(
        (documento.xml_assinado or "<x/>").encode("utf-8"), parser_endurecido()
    ).find(f".//{{{NS}}}infNFe")
    cedida = inf.get("Id", "").removeprefix("NFe") if inf is not None else "-"
    fila = [registro.referencia]
    while fila:
        substitutas = await db.scalars(
            select(DocumentoV2)
            .where(
                DocumentoV2.tenant_id == tenant.id,
                DocumentoV2.modelo == str(modelo),
                DocumentoV2.substitui_referencia == fila.pop(0),
            )
            .order_by(DocumentoV2.created_at.desc())
        )
        for substituta in substitutas:
            dela = await _documento(db, substituta)
            if dela is not None and dela.chave == cedida:
                return substituta
            if dela is not None and not dela.chave and dela.numero == documento.numero:
                # Também cedeu a chave, adiante na cadeia.
                fila.append(substituta.referencia)
    return None


async def _dono_da_assinatura(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, registro: DocumentoV2, dig_val: str
) -> tuple[DocumentoV2, FiscalDocument] | None:
    """Na cadeia de `substitui_referencia` que termina em `registro`, a tentativa que cedeu a chave e cujo XML
    assinado tem o `DigestValue` do protocolo."""
    referencia = registro.substitui_referencia
    # Sem ciclo: cada tentativa só substitui uma que já existia. Elo que não existe mais encerra a busca.
    while referencia and (anterior := await buscar_registro(db, tenant, modelo, referencia)):
        dela = await _documento(db, anterior)
        if dela is not None and not dela.chave and digest_assinado(dela.xml_assinado) == dig_val:
            return anterior, dela
        referencia = anterior.substitui_referencia
    return None


async def _chave_de_outra_tentativa(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    registro: DocumentoV2,
    documento: FiscalDocument,
    exc: ProtocoloDeOutraAssinatura,
    *,
    referencia: str,
) -> DocumentoV2Out:
    """A consulta trouxe a chave deste documento autorizada para outro XML (`digVal` de outra assinatura).

    É a tentativa anterior da cadeia, que cedeu a chave a esta (`_cnf_da_mesma_chave`) e chegou ao autorizador depois de
    dada como não enviada: o 204 desta é a duplicidade com ela. A chave e a autorização voltam à anterior, com o
    `nfeProc` verificado contra o XML dela, e esta termina sem nota (`rejeitado`; a que já era `rejeitado` ou
    `erro_envio` fica como estava). Se ninguém da cadeia assinou aquele XML, ou o `nfeProc` de quem assinou não confere,
    nada é autorizado: o documento fica como está, o protocolo recebido e a causa vão para `rejeicao`, a trilha registra,
    o primeiro caso avisa (`documento.autorizacao_divergente`) e a resposta é `409 AUTORIZACAO_DE_OUTRO_XML`.
    """
    # A consulta deixou o documento travado (`reconciliar`): solta, e as travas vêm na ordem única (`travar_cadeia`):
    # venda, referência desta e da dona (consultivas), depois a linha da contingência, os documentos e os registros.
    await db.commit()
    await travar_cadeia(db, tenant, modelo, referencia)
    await travar(db, tenant.id, f"v2:{modelo}:{referencia}")
    achado = await _dono_da_assinatura(db, tenant, modelo, registro, exc.dig_val)
    if achado is not None:
        await travar(db, tenant.id, f"v2:{modelo}:{achado[0].referencia}")
    linha = await contingencia_v2.linha_de(db, registro, travar=True)
    await db.refresh(documento, with_for_update=True)
    if achado is not None:
        await db.refresh(achado[1], with_for_update=True)
    await db.refresh(registro, with_for_update=True)
    if (
        registro.estado not in A_RECONSULTAR | SUBSTITUIVEIS
        or documento.chave != exc.chave
        or tem_autorizacao(documento)
    ):
        # Outra requisição resolveu o caso enquanto a consulta estava na rede.
        await db.commit()
        return await _saida(db, registro, documento)
    falha: str | None = None
    if achado is not None:
        dono, documento_dono = achado
        await db.refresh(dono, with_for_update=True)
        try:
            if documento_dono.chave:
                raise NfeProcInvalido("chave_divergente", "ela já tem outra chave")
            # Verifica o `nfeProc` com o XML dela antes de gravar; o registro dela acompanha (`registrar_autorizacao`).
            await gravar_autorizacao(
                db,
                documento_dono,
                chave=exc.chave,
                protocolo_xml=exc.protocolo_xml,
                protocolo=exc.protocolo,
                motivo=exc.motivo_autorizador,
            )
        except NfeProcInvalido as erro:
            falha = f"a tentativa {dono.referencia} assinou esse XML, mas o nfeProc dela não confere ({erro.motivo})"
    if achado is None or falha is not None:
        return await _divergencia(
            db, tenant, modelo, registro, exc, falha=falha, referencia=referencia
        )
    documento.chave = None
    await db.flush()
    documento_dono.chave = exc.chave
    # A linha de contingência que a substituta herdou (`linha_refeita`) volta com a chave (travada no começo).
    if linha is not None:
        linha.fiscal_document_id = documento_dono.id
    await db.flush()
    await _fechar_svc(db, dono, documento_dono, cstat="100")
    estado = registro.estado
    if estado in A_RECONSULTAR:
        registro.estado = "rejeitado"
        registro.rejeicao = {
            "cStat": "204",
            "xMotivo": (
                f"Duplicidade de NF-e: a chave {exc.chave} está autorizada para a tentativa {dono.referencia}, "
                "que chegou ao autorizador depois de dada como não enviada"
            ),
        }
    if registro.estado != estado:
        await avisar(db, tenant, registro)
    for quem, resultado, motivo in (
        (dono, dono.estado, f"autorização trazida pela consulta da tentativa {referencia}"),
        (registro, registro.estado, f"chave devolvida à tentativa {dono.referencia}"),
    ):
        await auditoria.registrar(
            db,
            acao=f"v2.{modelo}.reconsultar",
            recurso_tipo="documento_v2",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=exc.chave,
            resultado=resultado,
            detalhe={
                "chave": exc.chave,
                "cstat": "100" if quem is dono else "204",
                "idempotency_key": quem.referencia,
                "motivo": motivo,
            },
        )
    await db.commit()
    return await _saida(db, registro, documento)


async def _divergencia(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    registro: DocumentoV2,
    exc: ProtocoloDeOutraAssinatura,
    *,
    falha: str | None,
    referencia: str,
) -> NoReturn:
    """A chave autorizada para um XML que não se devolve a ninguém: guarda o protocolo para o operador, registra na
    trilha, avisa no primeiro caso e responde 409. O protocolo não tem dado pessoal: chave, nProt, digVal e datas."""
    causa = falha or f"nenhuma tentativa da cadeia assinou o XML do digVal {exc.dig_val}"
    primeira = (registro.rejeicao or {}).get("codigo") != CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value
    registro.rejeicao = {
        **(registro.rejeicao or {}),
        "codigo": CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value,
        "xMotivo": f"a chave {exc.chave} está autorizada (nProt {exc.protocolo}) para outro XML: {causa}",
        "nProt": exc.protocolo,
        "digVal": exc.dig_val,
        "protNFe": exc.protocolo_xml.decode("utf-8", "replace"),
    }
    if primeira:
        await avisar(db, tenant, registro, tipo_evento="documento.autorizacao_divergente")
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.reconsultar",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=exc.chave,
        resultado="autorizacao_de_outro_xml",
        detalhe={
            "chave": exc.chave,
            "cstat": "100",
            "idempotency_key": referencia,
            "motivo": causa,
        },
    )
    await db.commit()
    raise ErroDeCliente(
        CodigoErro.AUTORIZACAO_DE_OUTRO_XML,
        detalhe=str(registro.rejeicao["xMotivo"]),
        referencia=referencia,
    )


async def _fechar_svc(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument, *, cstat: str
) -> None:
    """A linha da NF-e enviada à SVC acompanha o desfecho que a consulta trouxe: não fica pendente para sempre."""
    linha = await contingencia_v2.linha_de(db, registro, travar=True)
    if linha is None or linha.status == STATUS_AUTORIZADA:
        return
    if documento.xml_autorizado:
        contingencia.anotar_autorizada_por_consulta(linha)
    elif registro.estado == "erro_envio":
        contingencia.anotar_tentativa(
            linha, cstat=cstat, motivo="não consta na SVC", autorizada=False
        )


async def cancelamentos_pendentes(db: AsyncSession, registro: DocumentoV2) -> list[str]:
    """A `idempotencia` de cada cancelamento sem desfecho: reconsultar o documento é reconsultar esses eventos."""
    return list(
        await db.scalars(
            select(EventoV2.idempotencia)
            .where(
                EventoV2.documento_id == registro.id,
                EventoV2.tipo.in_(EVENTOS_DE_CANCELAMENTO),
                EventoV2.estado == "situacao_incerta",
            )
            .order_by(EventoV2.created_at)
        )
    )


async def reconsultar_cancelamentos(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    reconsultar: Callable[[str], Awaitable[object]],
) -> None:
    """A reconsulta do documento com cancelamento pendente: a de cada evento sem desfecho. O pedido desfeito no meio não foi
    ao autorizador: não há evento a consultar, e quem perguntou pela nota recebe o estado dela, não um 404 do evento."""
    pendentes = await cancelamentos_pendentes(db, registro)
    await db.commit()
    for pendente in pendentes:
        try:
            await reconsultar(pendente)
        except ErroDeCliente as exc:
            if exc.codigo is not CodigoErro.EVENTO_NAO_ENCONTRADO:
                raise
            await db.rollback()
            await db.refresh(tenant)
    await db.refresh(registro)


async def _url_consulta(
    db: AsyncSession, cfg: Modelo, registro: DocumentoV2, documento: FiscalDocument
) -> str:
    xml = etree.fromstring((documento.xml_assinado or "").encode("utf-8"))
    uf = xml.findtext(f".//{{{NS}}}enderEmit/{{{NS}}}UF") or ""
    destino = await _na_svc(db, registro, documento, uf, ServicoSefaz.NFE_CONSULTA_PROTOCOLO)
    if destino is not None:
        return destino.url
    return await _url(
        db,
        ambiente=registro.ambiente,
        modelo=str(cfg.codigo),
        uf=uf,
        servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
    )


async def _na_svc(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument,
    uf: str,
    servico: ServicoSefaz,
) -> svc.DestinoSvc | None:
    """A SVC que autorizou a NF-e atende a consulta e o cancelamento dela (MOC 7.0 Anexo III §2.1.3.4); `None` nas
    outras. Na simulação não há SVC."""
    if registro.ambiente == "simulacao":
        return None
    return await svc.destino_da_chave(
        db,
        chave=documento.chave or "",
        uf=uf,
        ambiente=tp_amb_do_contrato_v2(registro.ambiente),
        servico=servico,
    )


async def _consultar_situacao(
    db: AsyncSession,
    cfg: Modelo,
    registro: DocumentoV2,
    documento: FiscalDocument,
    transporte_real: TransporteSOAP,
    *,
    referencia: str,
) -> reconsulta.SituacaoConsultada:
    """Pergunta a situação sem nada travado: confirma a transação antes, e quem chama retoma a trava depois."""
    url = await _url_consulta(db, cfg, registro, documento)
    transporte = SefazSimulada() if registro.ambiente == "simulacao" else transporte_real
    await db.commit()
    try:
        return await reconsulta.consultar(
            transporte,
            url=url,
            chave=documento.chave or "",
            tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na consulta: ela só lê, nada é gravado, e a reconsulta seguinte decide (502, como nos outros
        # modelos).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado. Repita a reconsulta",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta: {exc}",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    except (ErroValidacaoNFe, reconsulta.RespostaDeOutraChave) as exc:
        # Resposta fora do leiaute ou sobre outra chave: nada dela é gravado, e o estado fica como está.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta com resposta inválida: {str(exc)[:300]}",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc


async def _completar_prova(
    db: AsyncSession,
    tenant: Tenant,
    cfg: Modelo,
    registro: DocumentoV2,
    documento: FiscalDocument,
    transporte_real: TransporteSOAP,
    *,
    referencia: str,
) -> DocumentoV2Out:
    """Protocolo gravado com prova incompleta: a consulta pode trazer os campos que faltaram (ONB-031).

    Prova já completa nunca é trocada: o estado passa a `autorizado` sem ir à autoridade. A resposta da
    consulta só substitui o `nfeProc` gravado se o novo artefato for verificado (XSD, chave, assinatura) e a
    prova dele for completa; qualquer outra resposta deixa tudo como está. Documento e registro são relidos com
    trava depois da consulta: vale o que outra requisição gravou no meio.
    """
    tp_amb = tp_amb_do_contrato_v2(registro.ambiente)

    def completa(xml: str | None) -> bool:
        return provas.prova_completa(
            provas.extrair_prova(xml), modelo=str(cfg.codigo), tp_amb=tp_amb
        )

    nfeproc: str | None = None
    situacao: reconsulta.SituacaoConsultada | None = None
    if not completa(documento.xml_autorizado):
        situacao = await _consultar_situacao(
            db, cfg, registro, documento, transporte_real, referencia=referencia
        )
        await travar(db, tenant.id, f"v2:{registro.modelo}:{referencia}")
        nfeproc = reconsulta.nfeproc_da_consulta(
            documento.xml_assinado or "", situacao, tp_amb=tp_amb
        )
        await evento_servico.travar_para_a_consulta(
            db, tenant.id, documento.chave or "", situacao.eventos
        )

    atual = await reler_com_trava(db, tenant.id, FiscalDocument.id == documento.id)
    if atual is None:
        raise _documento_fiscal_removido(referencia)
    documento = atual
    fechado = await fechado_por_outra_requisicao(db, registro)
    if situacao is not None:
        if not completa(documento.xml_autorizado) and completa(nfeproc):
            # Grava a prova e leva o registro junto, com o aviso (`registro_acompanha_prova`).
            await registrar_autorizacao(
                db, documento, protocolo=situacao.protocolo, xml_autorizado=str(nfeproc)
            )
        await evento_servico.aplicar_consulta(
            db,
            documento,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            eventos=situacao.eventos,
            origem=Origem(tenant.api_key_prefix, f"v2.{registro.modelo}.reconsultar"),
        )
    anterior = registro.estado
    if not fechado and completa(documento.xml_autorizado):
        registro.estado = estado_com_prova(cancelada=foi_cancelada(documento), prova_ok=True)
        registro.rejeicao = None
    if registro.estado != anterior:
        await avisar(db, tenant, registro)
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.reconsultar.prova",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={"chave": documento.chave, "idempotency_key": referencia},
    )
    await db.commit()
    return await _saida(db, registro, documento)


@router.get(
    "/{modelo}/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (nfeProc); em contingência, o assinado",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_documento(
    modelo: ModeloV2,
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    _modelo_com_motor(modelo)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    documento = await _documento(db, registro)
    corpo = xml_servido(registro, documento)
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo,
        media_type="application/xml",
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
    )


# ---------------------------------------------------------------------------- eventos


def _prova_evento(proc: str | None) -> ProvaEventoOut:
    if not proc:
        return ProvaEventoOut()
    inf = etree.fromstring(proc.encode("utf-8"), provas.PARSER_SEGURO).find(f".//{{{NS}}}infEvento")
    if inf is None:
        return ProvaEventoOut()

    def campo(tag: str) -> str | None:
        return (inf.findtext(f"{{{NS}}}{tag}") or "").strip() or None

    return ProvaEventoOut(
        cStat=campo("cStat"),
        xMotivo=campo("xMotivo"),
        nProt=campo("nProt"),
        tpEvento=campo("tpEvento"),
        nSeqEvento=campo("nSeqEvento"),
        dhRegEvento=campo("dhRegEvento"),
    )


async def linha_do_pedido(db: AsyncSession, evento: EventoV2) -> NfeEvento | None:
    """A linha a mostrar no pedido. A que passou a evento de outro conteúdo não é dele: nem a sequência, nem a prova."""
    linha = await db.get(NfeEvento, evento.nfe_evento_id) if evento.nfe_evento_id else None
    return linha if linha is not None and conteudo_do_pedido(evento, linha) else None


async def _saida_evento(
    db: AsyncSession,
    evento: EventoV2,
    *,
    ja_existia: bool,
    lidas: prorrogacao.Respostas | None = None,
) -> EventoV2Out:
    """`lidas` são as respostas do Fisco da nota, para a lista não as ler por evento."""
    registrado = await linha_do_pedido(db, evento)
    documento = await db.get(DocumentoV2, evento.documento_id)
    assert documento is not None
    if (
        registrado is not None
        and evento.estado == "situacao_incerta"
        and _com_prova_local(registrado)
        and not _prova_deste_pedido(evento, registrado)
    ):
        registrado = None
    respostas = None
    if registrado is not None and evento.tipo in EVENTOS_RESPONDIDOS:
        nota = await _documento(db, documento)
        assert nota is not None
        if lidas is None:
            lidas = await prorrogacao.respostas_do_fisco(db, nota)
        id_evento = f"ID{registrado.tipo_evento}{nota.chave}{registrado.sequencia:02d}"
        respostas = [RespostaDoFiscoOut.do_xml(raiz) for raiz in lidas.get(id_evento, ())]
    return EventoV2Out(
        tipo=evento.tipo,
        idempotencia=evento.idempotencia,
        estado=evento.estado,
        ja_existia=ja_existia,
        sequencia=registrado.sequencia if registrado else None,
        prova_evento=_prova_evento(registrado.proc_evento if registrado else None),
        rejeicao=com_orientacao(MODELOS[ModeloV2(documento.modelo)].codigo, evento.rejeicao),
        respostas_fisco=respostas,
    )


def _texto_do_evento(tipo: str, dados: dict[str, str]) -> str:
    """Texto do evento conferido com os limites do leiaute antes de gravar qualquer registro."""
    aceitos = {nome for nome, _ in _CAMPOS_DO_PEDIDO[tipo]}
    sobra = sorted(set(dados) - aceitos)
    if sobra:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do evento {tipo} não aceita {sobra}; aceita {sorted(aceitos)}",
        )
    if tipo in EVENTOS_DE_CANCELAMENTO:
        campo, minimo, maximo, regra = (
            "justificativa",
            eventos_nfe.MIN_JUSTIFICATIVA,
            eventos_nfe.MAX_JUSTIFICATIVA,
            "xJust, MOC §4.9.1",
        )
    else:
        campo, minimo, maximo, regra = (
            "correcao",
            eventos_nfe.MIN_CORRECAO,
            eventos_nfe.MAX_CORRECAO,
            "xCorrecao, MOC §4.10.1",
        )
    texto = dados.get(campo)
    if not texto:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=f"`dados.{campo}` é obrigatório")
    tamanho = len(texto.strip())
    if not minimo <= tamanho <= maximo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados.{campo}` precisa ter {minimo} a {maximo} caracteres; recebido {tamanho}",
            detalhes=[
                {
                    "campo": f"dados.{campo}",
                    "regra": f"{minimo} a {maximo} caracteres ({regra})",
                    "recebido": tamanho,
                }
            ],
        )
    return texto


@router.post(
    "/{modelo}/documentos/{referencia}/eventos",
    response_model=EventoV2Out,
    status_code=HTTP_201,
    summary=(
        "Pede um evento (cancelamento, cancelamento por substituição, carta de correção, conciliação financeira, insucesso na "
        "entrega, ator interessado, comprovante de entrega, prorrogação da suspensão do ICMS, vinculação de pagamento e o "
        "cancelamento dela) com prova"
    ),
)
async def pedir_evento(
    modelo: ModeloV2,
    referencia: str,
    pedido: EventoNfeV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    cfg = _modelo_com_motor(modelo)
    exigir_escopo_de_transmissao(tenant)
    definicao = cfg.evento(pedido.tipo)
    if definicao is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"o modelo {modelo} não tem o evento {pedido.tipo!r}",
        )
    if not definicao.implementado:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"o evento {pedido.tipo} ({definicao.codigo}) ainda não é transmitido pelo v2",
        )
    if definicao.codigo in vinculacao_pagamento.TIPOS:
        # Importado na chamada: `vinculacao_nfe` usa este módulo.
        from app.api.v2 import vinculacao_nfe

        return await vinculacao_nfe.pedir(
            cfg,
            definicao,
            referencia,
            pedido,
            response,
            tenant=tenant,
            db=db,
            transporte_real=transporte_real,
        )
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json", exclude_none=True))
    trava = f"v2ev:{registro.id}:{pedido.idempotencia}"
    await travar(db, tenant.id, trava)
    existente = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == pedido.idempotencia
        )
    )
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        reenvia = existente.estado == "situacao_incerta" and pedido.tipo in EVENTOS_REENVIADOS
        if reenvia:
            ligada = await _linha_ligada(db, existente)
            if ligada is not None and _com_prova_local(ligada):
                # A resposta chegou e foi gravada, e a requisição caiu antes de fechar o pedido: nada a enviar.
                if not _prova_deste_pedido(existente, ligada):
                    soltar_pedido(existente, "573")
                    await db.commit()
                    assert isinstance(pedido.dados, DadosProprios)
                    raise pedido.dados.TIPO.ja_cancelado(ligada.sequencia)
                await travar_linhas(db, registro)
                chave = await db.scalar(
                    select(FiscalDocument.chave).where(
                        FiscalDocument.id == ligada.fiscal_document_id
                    )
                )
                await _fechar_registrado(db, tenant, registro, existente, chave, ligada)
                response.status_code = HTTP_200
                return await _saida_evento(db, existente, ja_existia=True)
            if ligada is not None and evento_servico.reserva_vigente(ligada):
                raise evento_servico.EventoEmAndamento()
        if existente.estado != "nao_registrado" and not reenvia:
            response.status_code = HTTP_200
            return await _saida_evento(db, existente, ja_existia=True)
        # O autorizador confirmou que não tem este evento, ou a repetição é a saída: a mesma `idempotencia` transmite de novo.

    antes = registro.estado
    anterior = pedido_anterior(existente)
    if not evento_cabe(antes, pedido.tipo):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede documento autorizado; estado atual: {registro.estado}",
        )
    documento = await _documento(db, registro)
    assert documento is not None and documento.chave  # `autorizado` só existe com documento e prova
    prova = provas.extrair_prova(documento.xml_autorizado)
    recebido_em = provas.instante(prova["dhRecbto"])
    if (
        definicao.prazo is not None
        and recebido_em is not None
        and datetime.now(UTC) - recebido_em > definicao.prazo
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_FORA_DO_PRAZO,
            detalhe=f"prazo de {definicao.prazo} ({definicao.fonte_prazo}) vencido",
            prazo_horas=int(definicao.prazo.total_seconds() // 3600),
        )
    texto, chave_substituta = "", None
    if isinstance(pedido.dados, dict):
        texto = _texto_do_evento(pedido.tipo, pedido.dados)
        chave_substituta = await _conferir_substituicao(
            db, tenant, documento, pedido.tipo, pedido.dados
        )

    xml = etree.fromstring((documento.xml_assinado or "").encode("utf-8"))
    emitente = do_xml(xml) or Identidade("CNPJ", "")
    uf = xml.findtext(f".//{{{NS}}}enderEmit/{{{NS}}}UF") or ""
    destino = (
        await _na_svc(db, registro, documento, uf, ServicoSefaz.NFE_RECEPCAO_EVENTO)
        if pedido.tipo == "cancelamento"
        else None
    )
    proprio: evento_servico.EventoProprio | None = None
    # Quem recebe o evento, para o circuito: a SVC, a SVRS ou a UF.
    autoridade = destino.svc if destino is not None else uf
    if destino is not None:
        url = destino.url
    elif not isinstance(pedido.dados, DadosProprios):
        url = await _url(
            db,
            ambiente=registro.ambiente,
            modelo=str(cfg.codigo),
            uf=uf,
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    else:
        url, orgao = await _destino_proprio(db, cfg, registro, uf, pedido.dados.TIPO)
        autoridade = _AUTORIDADE_DO_ORGAO.get(orgao, uf)
        proprio = await _evento_proprio(
            db, documento, pedido.dados, emitente, orgao, existente, autorizada_em=recebido_em
        )
    certificado = await _certificado_ativo(db, tenant)
    exigir_certificado_do_emitente(certificado, emitente)
    transporte: TransporteSOAP = transporte_real
    if registro.ambiente == "simulacao":
        transporte = SefazSimulada(recusas=await entrega.recusas_da_simulacao(db, documento.id))
    try:
        # Prova do cancelamento que volta 573 (`evento_servico.registrar`). Sem endpoint, o evento fica incerto, e
        # a reconsulta do evento resolve depois.
        url_consulta: str | None = await _url_consulta(db, cfg, registro, documento)
    except ErroDeCliente:
        url_consulta = None
    evento = existente or EventoV2(
        tenant_id=tenant.id,
        documento_id=registro.id,
        tipo=pedido.tipo,
        idempotencia=pedido.idempotencia,
        hash_pedido=hash_pedido,
    )

    def abrir() -> None:
        evento.estado = "situacao_incerta"
        # A janela de "transmissão ainda em andamento" da reconsulta conta a partir desta tentativa.
        evento.created_at = datetime.now(UTC)
        db.add(evento)

    if proprio is None:
        # O documento e o registro antes do pedido: gravá-lo já trava o registro (chave estrangeira), e dois pedidos se
        # esperariam.
        await travar_linhas(db, registro)
        abrir()
        # Na mesma transação da intenção: a queda do processo no envio já deixa o documento `cancelamento_pendente`.
        await refletir_cancelamento(db, registro)
        # `registrar` faz commit próprio; o evento v2 já fica gravado como incerto antes do envio.
        await db.commit()
        tentativa = evento.created_at
    saiu = False

    def ligar(linha: NfeEvento) -> None:
        """Na transação da intenção do serviço: a queda depois do desfecho deixa o evento ligado ao pedido certo. O evento que
        a repetição reenvia só é gravado aqui: a trava do pedido vai da leitura dele até a linha reservada, e quem repete
        em paralelo vê os dois ou nenhum."""
        nonlocal saiu
        if proprio is not None:
            abrir()
        ligar_pedido(evento, linha)
        saiu = True

    async def retomar() -> bool:
        """Depois da rede, com o pedido relido: falso se o que voltou da linha não decide, porque ela é de outra tentativa que
        segue sem desfecho. Ordem das travas: pedido, documento, registro."""
        await travar(db, tenant.id, trava)
        await travar_linhas(db, registro)
        await db.refresh(evento, with_for_update=True)
        linha = await _linha_ligada(db, evento)
        if evento.estado != "situacao_incerta" or (
            linha is not None and evento_servico.reserva_vigente(linha)
        ):
            raise _RetomadoPorOutraRequisicao
        return linha is None or linha.cstat is not None

    decide = True

    async def desfazer() -> None:
        if proprio is None:
            await desfazer_tentativa(db, tenant, registro, evento, anterior, tentativa=tentativa)
        else:
            # Se algo foi gravado, `retomar` já tem as travas e releu o pedido.
            await desfazer_pedido(db, evento, anterior)

    async def transmitir() -> evento_servico.ResultadoRegistro:
        nonlocal decide
        try:
            resultado = await enviar()
        except Exception:
            if proprio is not None and saiu:
                decide = await retomar()
            raise
        if proprio is not None:
            await retomar()
        return resultado

    async def enviar() -> evento_servico.ResultadoRegistro:
        return await executar(
            registro_padrao,
            _circuito(
                registro.ambiente,
                autoridade,
                "evento",
                str(cfg.codigo),
            ),
            lambda: evento_servico.registrar(
                db,
                tenant_id=tenant.id,
                chave=documento.chave or "",
                tipo=str(definicao.codigo),
                texto=texto,
                cnpj=emitente.documento,
                url=url,
                id_lote=str(int(registro.id.int % 10**15)),
                certificado=certificado,
                transporte=transporte,
                tipo_documento=documento.tipo_documento,
                chave_substituta=chave_substituta,
                url_consulta=url_consulta,
                ao_reservar=ligar,
                proprio=proprio,
            ),
            erros_transitorios=(ErroTransporte,),
        )

    try:
        resultado = await transmitir()
    except _RetomadoPorOutraRequisicao:
        # A repetição do mesmo pedido chegou entre o desfecho da linha e o deste pedido, e quem responde é ela.
        await db.commit()
        if evento.estado == "situacao_incerta":
            raise evento_servico.EventoEmAndamento() from None
        return await _saida_evento(db, evento, ja_existia=False)
    except evento_servico.EventoJaRegistrado as exc:
        if (
            existente is None
            or existente.nfe_evento_id != exc.linha.id
            or not _prova_deste_pedido(existente, exc.linha)
        ):
            # Outro pedido cancelou o mesmo evento enquanto este esperava a trava: nada saiu, e a prova dele fica.
            assert isinstance(pedido.dados, DadosProprios)
            raise pedido.dados.TIPO.ja_cancelado(exc.linha.sequencia) from None
        await travar_linhas(db, registro)
        await _fechar_registrado(db, tenant, registro, evento, documento.chave, exc.linha)
        response.status_code = HTTP_200
        return await _saida_evento(db, evento, ja_existia=True)
    except evento_servico.DocumentoJaCancelado as exc:
        # Outro pedido (com outra `idempotencia`) cancelou a nota enquanto este esperava a trava: nada saiu.
        await desfazer()
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o documento {referencia} foi cancelado por outro pedido; nada foi enviado",
        ) from exc
    except evento_servico.EventoEmAndamento:
        # O mesmo evento está na rede por outro pedido: nada saiu deste, e a `idempotencia` continua livre.
        await desfazer()
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise
    except evento_servico.SequenciaDeOutraOrigem as exc:
        if not decide:
            await db.commit()
            raise evento_servico.EventoEmAndamento() from exc
        # O registro nesta sequência é de outro sistema, e este pedido não foi registrado. O evento sai na próxima
        # sequência, com a mesma `idempotencia`; o cancelamento dele não tem outra, e o 573 é a resposta final.
        await travar_linhas(db, registro)
        await db.refresh(evento, with_for_update=True)
        evento.rejeicao = {"cStat": exc.cstat, "xMotivo": exc.motivo}
        evento.nfe_evento_id = None
        evento.estado = "nao_registrado"
        if proprio is not None and proprio.sequencia is not None:
            evento.estado = "rejeitado"
            await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
        await db.commit()
        return await _saida_evento(db, evento, ja_existia=False)
    except evento_servico.EventoRecusado as exc:
        await travar_linhas(db, registro)
        await db.refresh(evento, with_for_update=True)
        if evento.estado == "registrado":
            # A reconsulta registrou o pedido enquanto esta resposta vinha (e já avisou): nada a regravar.
            await db.commit()
            return await _saida_evento(db, evento, ja_existia=False)
        evento.rejeicao = {"cStat": exc.cstat, "xMotivo": exc.motivo}
        # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
        pendente = exc.desfecho_pendente or not decide
        if not pendente:
            evento.estado = "rejeitado"
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        if not pendente:
            await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
        await db.commit()
        if proprio is not None and pendente:
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"o autorizador recusou a repetição (cStat {exc.cstat}), e a recusa não diz se a tentativa anterior foi "
                    "registrada: o evento segue sem desfecho. Repita o mesmo pedido"
                ),
                cstat=exc.cstat,
                motivo=exc.motivo,
                pode_ter_sido_processada=True,
                desfecho_pendente=True,
                referencia=referencia,
            ) from exc
        return await _saida_evento(db, evento, ja_existia=False)
    except ErroValidacaoNFe as exc:
        # O evento montado não passou na validação local: nada saiu. O registro some, como no circuito
        # aberto, para a mesma `idempotencia` não ficar presa num estado incerto que nunca se resolve.
        await desfazer()
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=str(exc),
            detalhes=[{"regra": "leiaute do evento", "recebido": str(exc)[:500]}],
        ) from exc
    except ErroCertificado:
        # O A1 não abriu a conexão mTLS: nada saiu, como no circuito aberto.
        await desfazer()
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise
    except CircuitoAberto as exc:
        # Nada saiu: a mesma `idempotencia` pode ser repetida depois.
        await desfazer()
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
        if proprio is not None:
            if isinstance(exc, ErroSefazDefinitivo):
                raise fault_no_evento(exc, referencia=referencia) from None
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=f"o autorizador não respondeu ao evento: {exc}. Repita o mesmo pedido",
                pode_ter_sido_processada=True,
                referencia=referencia,
            ) from exc
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=str(exc) or "o autorizador não respondeu ao evento",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc

    gravado = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == resultado.tipo_evento,
            NfeEvento.sequencia == resultado.sequencia,
        )
    )
    # A resposta chegou depois da rede: documento fiscal e registro relidos com trava, nessa ordem, antes do pedido.
    await travar_linhas(db, registro)
    await db.refresh(evento, with_for_update=True)
    if gravado is None or resultado.cancelamento_a_confirmar:
        # Sem o `NfeEvento` gravado, ou só com o 573 do cancelamento sem a prova da consulta, não há prova local do
        # registro: nunca anunciar evento registrado nem documento cancelado sem prova (ONB-031). Fica incerto, como
        # um timeout, e a reconsulta do evento acha o 573 sem vínculo e consulta de novo.
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    elif proprio is not None:
        await _fechar_registrado(db, tenant, registro, evento, documento.chave, gravado)
        return await _saida_evento(db, evento, ja_existia=False)
    else:
        # A reconsulta pode ter registrado o pedido enquanto esta resposta vinha (e já avisou): nada a regravar.
        if evento.estado != "registrado":
            registrar_pedido(evento, gravado, duplicidade="573")
            await avisar_registrado(db, tenant, registro, evento)
            if pedido.tipo in EVENTOS_DE_CANCELAMENTO:
                registro.estado = "cancelado"
                await avisar(db, tenant, registro)
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.evento",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=evento.estado,
        detalhe={
            "chave": documento.chave,
            "tipo_evento": str(definicao.codigo),
            "sequencia": resultado.sequencia,
            "cstat": resultado.cstat,
            "idempotency_key": pedido.idempotencia,
        },
    )
    await db.commit()
    return await _saida_evento(db, evento, ja_existia=False)


class _RetomadoPorOutraRequisicao(Exception):
    """Entre o desfecho gravado na linha e o deste pedido, a repetição dele o decidiu ou o reenviou."""


async def _linha_ligada(db: AsyncSession, evento: EventoV2) -> NfeEvento | None:
    """A linha fiscal deste pedido, como está gravada agora."""
    if evento.nfe_evento_id is None:
        return None
    linha: NfeEvento | None = await db.get(NfeEvento, evento.nfe_evento_id, populate_existing=True)
    return linha


async def _fechar_registrado(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    evento: EventoV2,
    chave: str | None,
    linha: NfeEvento,
) -> None:
    """O evento com leiaute próprio que a linha prova: pedido fechado, aviso e trilha, uma vez só. Quem chama tem a trava do
    pedido e o documento travado. Comita."""
    await db.refresh(evento, with_for_update=True)
    if evento.estado == "registrado":
        await db.commit()
        return
    registrar_pedido(evento, linha, duplicidade="573")
    await avisar_registrado(db, tenant, registro, evento)
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.evento",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=evento.estado,
        detalhe={
            "chave": chave,
            "tipo_evento": linha.tipo_evento,
            "sequencia": linha.sequencia,
            "cstat": linha.cstat,
            "idempotency_key": evento.idempotencia,
        },
    )
    await db.commit()


#: Campos do pedido v2 e a tag do `detEvento` que os leva, por tipo (os que `_texto_do_evento` confere).
_CAMPOS_DO_PEDIDO = {
    "cancelamento": (("justificativa", "xJust"),),
    "carta_correcao": (("correcao", "xCorrecao"),),
    "cancelamento_substituicao": (("justificativa", "xJust"), ("chave_substituta", "chNFeRef")),
}


#: Quem é, no catálogo de endereços e no circuito, a autoridade de cada `cOrgao` que não é o de uma UF.
_AUTORIDADE_DO_ORGAO = {ORGAO_SVRS: svrs.AUTORIZADOR_SVRS, ORGAO_NACIONAL: "AN"}


async def _destino_proprio(
    db: AsyncSession, cfg: Modelo, registro: DocumentoV2, uf: str, tipo: TipoProprio
) -> tuple[str, str]:
    """Endereço e `cOrgao` do evento com leiaute próprio: na NF-e, a autoridade única que a NT dele diz para todas as UFs, ou a
    recepção de eventos da UF quando ela não diz; na NFC-e (só o ECONF, NT 2024.002 §2.1 e P08), a da própria UF, com 92 só se
    quem a atende é a SVRS."""
    tipo.conferir_uf(uf)
    ambiente = tp_amb_do_contrato_v2(registro.ambiente)
    if str(cfg.codigo) == svrs.MODELO_NFE and tipo.orgao is not None:
        if registro.ambiente == "simulacao":
            return URL_SIMULADOR, tipo.orgao
        if tipo.orgao == ORGAO_NACIONAL:
            nacional = await _url(
                db,
                ambiente=registro.ambiente,
                modelo=svrs.MODELO_NFE,
                uf=_AUTORIDADE_DO_ORGAO[ORGAO_NACIONAL],
                servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            )
            return nacional, tipo.orgao
        motivo = f"{tipo.nome} da NF-e é da SVRS para todas as UFs ({tipo.norma})"
        return await svrs.url_de_eventos(db, ambiente=ambiente, motivo=motivo), tipo.orgao
    url = await _url(
        db,
        ambiente=registro.ambiente,
        modelo=str(cfg.codigo),
        uf=uf,
        servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
    )
    autorizador = await db.scalar(
        select(WebserviceSefaz.autorizador).where(
            WebserviceSefaz.modelo == str(cfg.codigo),
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    return url, ORGAO_SVRS if autorizador == svrs.AUTORIZADOR_SVRS else codigo_de(uf)


async def _evento_proprio(
    db: AsyncSession,
    documento: FiscalDocument,
    dados: DadosProprios,
    emitente: Identidade,
    orgao: str,
    existente: EventoV2 | None,
    *,
    autorizada_em: datetime | None,
) -> evento_servico.EventoProprio:
    """O evento conferido pelas regras da NT que não dependem do autorizador."""
    tipo, agora = dados.TIPO, datetime.now(UTC)
    if emitente.tipo == "CNPJ":
        cnpj_do_leiaute_numerico(emitente.documento, leiaute=tipo.leiaute)
    nota = evento_proprio.ler_nota(documento.xml_assinado or "")
    evento_proprio.conferir_datas(tipo, nota, autorizada_em=autorizada_em, agora=agora)
    conteudo = await dados.conteudo(
        evento_proprio.Contexto(sessao=db, documento=documento, nota=nota, agora=agora)
    )
    return evento_servico.EventoProprio(
        montar=lambda sequencia, quando: tipo.evento(
            chave=documento.chave or "",
            cnpj=emitente.documento,
            orgao=orgao,
            tp_amb=tp_amb(documento.ambiente),
            detalhe=conteudo.detalhe,
            sequencia=sequencia,
            quando=quando,
        ),
        nome=tipo.nome,
        linha=existente.nfe_evento_id if existente is not None else None,
        sequencia=conteudo.sequencia,
        pedido_cancelado=conteudo.pedido_cancelado,
    )


async def _conferir_substituicao(
    db: AsyncSession, tenant: Tenant, documento: FiscalDocument, tipo: str, dados: dict[str, str]
) -> str | None:
    """110112: regras da NT 2018.004 antes de gravar o pedido. A substituta é procurada só neste tenant."""
    if tipo != "cancelamento_substituicao":
        return None
    chave_substituta = dados.get("chave_substituta") or ""
    if not forma_chave(chave_substituta):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="`dados.chave_substituta` é obrigatório: a chave de 44 posições da NFC-e substituta",
        )
    try:
        par = await substituicao.localizar(
            db,
            tenant_id=tenant.id,
            chave=documento.chave or "",
            chave_substituta=chave_substituta,
        )
        substituicao.conferir(par, agora=datetime.now(UTC))
    except substituicao.SubstituicaoRecusada as exc:
        raise substituicao.erro_de_cliente(exc) from exc
    return chave_substituta


async def _registro_deste_pedido(
    db: AsyncSession, evento: EventoV2, documento_id: Any, codigo: str
) -> NfeEvento | None:
    """O `NfeEvento` ligado na intenção (`ao_reservar`); sem ligação (pedido de antes dela), o órfão de mesmo texto.

    A linha ligada que o serviço apagou (pedido recusado) zera a ligação pela FK: aí não há registro deste pedido.
    """
    if evento.nfe_evento_id is not None:
        ligado: NfeEvento | None = await db.get(
            NfeEvento, evento.nfe_evento_id, populate_existing=True
        )
        return ligado
    for orfao in await _orfaos_de_mesmo_texto(db, evento, documento_id, codigo):
        if desde_o_pedido(evento, orfao):
            return orfao
    return None


async def _orfaos_de_mesmo_texto(
    db: AsyncSession, evento: EventoV2, documento_id: Any, codigo: str
) -> list[NfeEvento]:
    """`NfeEvento` do documento e do tipo, sem `EventoV2` ligado, cujo texto reproduz o hash deste pedido."""
    vinculados = select(EventoV2.nfe_evento_id).where(EventoV2.nfe_evento_id.is_not(None))
    candidatos = (
        await db.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.tipo_evento == codigo,
                NfeEvento.id.not_in(vinculados),
            )
            .order_by(NfeEvento.sequencia)
        )
    ).all()
    return [item for item in candidatos if _reproduz_o_pedido(evento, item.xml_evento)]


async def _orfao_sem_data(
    db: AsyncSession, evento: EventoV2, documento_id: Any, codigo: str
) -> bool:
    """Há evento registrado com o texto deste pedido, sem outro dono e sem o instante do envio (veio da consulta, ou é de
    antes da coluna): a data do registro não o deu a este pedido, mas também não prova que não é dele."""
    return any(
        orfao.proc_evento is not None and orfao.ultimo_envio_em is None
        for orfao in await _orfaos_de_mesmo_texto(db, evento, documento_id, codigo)
    )


def _mesmo_pedido(evento: EventoV2, gravado: NfeEvento | None, xml: str | None) -> bool:
    """O evento listado (`xml`) é o deste pedido? Com a intenção gravada, o mesmo `detEvento` dela
    (`detalhe_do_evento`, a comparação única); sem ela, o texto que reproduz o hash do pedido. A intenção do cancelamento
    de outro evento pode ser a de outro pedido, com outro protocolo: nele vale sempre o hash."""
    if evento.tipo in CANCELAMENTOS_REENVIADOS:
        return _cancela_o_mesmo(evento, xml)
    if gravado is not None and gravado.xml_evento:
        return detalhe_do_evento(xml) == detalhe_do_evento(gravado.xml_evento)
    return _reproduz_o_pedido(evento, xml)


def reproduz_o_hash(evento: EventoV2, dados: dict[str, Any]) -> bool:
    """O pedido com estes `dados` tem o hash deste: o conteúdo é o mesmo, na forma em que o cliente o mandou."""
    pedido: dict[str, object] = {
        "tipo": evento.tipo,
        "idempotencia": evento.idempotencia,
        "dados": dados,
    }
    return bool(hash_canonico(pedido) == evento.hash_pedido)


def desde_o_pedido(
    evento: EventoV2,
    linha: NfeEvento | None,
    registrado_em: str | None = None,
    montado_em: str | None = None,
) -> bool:
    """O evento de mesmo conteúdo não é de antes do pedido, e pode ser o dele: a carta X, a Y e a X de novo são três.

    Vale o início do envio, se ele saiu daqui; se veio da consulta, a data do registro (`registrado_em`, `dhRegEvento`) e a
    de quem o montou (`montado_em`, `dhEvento`), ou as da linha. São dois relógios: o do autorizador adiantado não basta
    para dar ao pedido um evento anterior a ele, e qualquer um atrasado deixa a dúvida."""
    if evento.tipo in EVENTOS_UNICOS:
        return True
    if linha is not None:
        if linha.ultimo_envio_em is not None or linha.proc_evento is None:
            return enviado_desde(linha, evento.created_at)
        prova = etree.fromstring(linha.proc_evento.encode("utf-8"), provas.PARSER_SEGURO)
        registrado_em = prova.findtext(".//{*}dhRegEvento")
        montado_em = _raiz(linha.xml_evento).findtext(".//{*}dhEvento")
    registro, montagem = provas.instante(registrado_em), provas.instante(montado_em)
    return (
        registro is not None
        and montagem is not None
        and registro >= evento.created_at
        # Sem fração de segundo no leiaute: o evento montado logo depois do pedido traz o segundo dele.
        and montagem >= evento.created_at.replace(microsecond=0)
    )


def _raiz(xml: str | None) -> etree._Element:
    return etree.fromstring((xml or "<x/>").encode("utf-8"), provas.PARSER_SEGURO)


def _cancela_o_mesmo(evento: EventoV2, xml: str | None) -> bool:
    """O protocolo e a sequência que o XML cancela reproduzem o hash deste pedido, que pode ter informado a sequência ou não."""
    raiz = etree.fromstring((xml or "<x/>").encode("utf-8"), provas.PARSER_SEGURO)
    protocolo = raiz.findtext(f".//{{{NS}}}detEvento/{{{NS}}}nProtEvento") or raiz.findtext(
        f".//{{{NS}}}detEvento/{{{NS}}}nProt"
    )
    cancelado = raiz.findtext(f".//{{{NS}}}detEvento/{{{NS}}}idPedidoCancelado")
    sequencia = cancelado[-2:] if cancelado else raiz.findtext(f".//{{{NS}}}nSeqEvento")
    informados: tuple[dict[str, Any], ...] = ({}, {"nSeqEvento": int(sequencia or 0)})
    return any(
        reproduz_o_hash(evento, {"nProtEvento": protocolo, **informado}) for informado in informados
    )


def _prova_deste_pedido(evento: EventoV2, linha: NfeEvento) -> bool:
    """A prova da linha ligada é a deste pedido? Só no cancelamento a linha pode ser de dois."""
    return evento.tipo not in CANCELAMENTOS_REENVIADOS or _cancela_o_mesmo(evento, linha.xml_evento)


def _reproduz_o_pedido(evento: EventoV2, xml: str | None) -> bool:
    """O texto do evento no XML (justificativa, correção, chave substituta) reproduz o hash deste pedido."""
    raiz = _raiz(xml)
    dados = {
        campo: raiz.findtext(f".//{{{NS}}}{tag}")
        for campo, tag in _CAMPOS_DO_PEDIDO.get(evento.tipo, ())
    }
    # O evento com leiaute próprio não se reconhece pelo texto: dois pagamentos iguais são dois eventos.
    return bool(dados) and None not in dados.values() and reproduz_o_hash(evento, dados)


async def _mesma_autoridade(
    db: AsyncSession,
    cfg: Modelo,
    registro: DocumentoV2,
    documento: FiscalDocument,
    tipo: TipoProprio,
) -> bool:
    """Quem responde a consulta da nota é quem recebe o evento dela: só aí a ausência do evento na consulta prova algo. A
    nota da SVC é consultada lá, e a SVC não recebe estes eventos, mesmo quando divide o endereço com a SVRS."""
    xml = etree.fromstring((documento.xml_assinado or "").encode("utf-8"), provas.PARSER_SEGURO)
    uf = xml.findtext(f".//{{{NS}}}enderEmit/{{{NS}}}UF") or ""
    try:
        if await _na_svc(db, registro, documento, uf, ServicoSefaz.NFE_CONSULTA_PROTOCOLO):
            return False
        evento, _ = await _destino_proprio(db, cfg, registro, uf, tipo)
        consulta = await _url_consulta(db, cfg, registro, documento)
    except ErroDeCliente:
        return False
    return urlsplit(evento).hostname == urlsplit(consulta).hostname


def _prova_este_pedido(
    evento: EventoV2, gravado: NfeEvento | None, item: reconsulta.EventoConsultado
) -> bool:
    """O evento listado pode ser o registro deste pedido? O cancelamento é um só por nota; a carta de correção vale com o
    mesmo texto. A vinculação de pagamento e o cancelamento dela, só na sequência em que saíram e com o mesmo `detEvento`:
    a nota pode ter a de outro pagamento."""
    if evento.tipo in EVENTOS_DE_CANCELAMENTO:
        return True
    if evento.tipo != "carta_correcao" and (gravado is None or gravado.sequencia != item.sequencia):
        return False
    return _mesmo_pedido(evento, gravado, item.xml_evento)


def _com_prova_local(gravado: NfeEvento) -> bool:
    """Registrado (135/136/155; no cancelamento, 135/155) com protocolo do `TProt`; o 573 (duplicidade) não traz prova própria."""
    return gravado.cstat in reconsulta.cstat_registrado(gravado.tipo_evento) and bool(
        re.fullmatch(eventos_nfe.PADRAO_PROTOCOLO, gravado.protocolo_evento or "")
    )


@router.post(
    "/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    response_model=EventoV2Out,
    summary="Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)",
    responses={404: {"description": "Referência ou evento inexistente para este tenant"}},
)
async def reconsultar_evento(
    modelo: ModeloV2,
    referencia: str,
    idempotencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    """ONB-040: evento em `situacao_incerta` é resolvido pela consulta de situação da NF-e.

    - o autorizador lista o evento com prova → `registrado` (e o documento `cancelado`, se for cancelamento),
      com o `procEventoNFe` gravado como veio;
    - o autorizador conhece a NF-e, não lista o evento e a transmissão original já terminou →
      `nao_registrado`: a mesma `idempotencia` pode ser pedida de novo;
    - qualquer outra resposta (evento sem prova, NF-e desconhecida, transmissão ainda em andamento) → fica
      `situacao_incerta`. Nunca `registrado` sem prova;
    - vinculação de pagamento e o cancelamento dela: quem registra é a SVRS, e a consulta é a da UF da nota. A ausência
      na UF não prova nada, e o evento segue `situacao_incerta`: a saída é repetir o mesmo pedido, que reenvia o mesmo XML.
    """
    cfg = _modelo_com_motor(modelo)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    await travar(db, tenant.id, f"v2ev:{registro.id}:{idempotencia}")
    evento = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == idempotencia
        )
    )
    if evento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=f"não há evento com idempotência {idempotencia} na referência {referencia}",
        )
    if evento.estado != "situacao_incerta":
        return await _saida_evento(db, evento, ja_existia=True)

    definicao = cfg.evento(evento.tipo)
    documento = await _documento(db, registro)
    # Evento só é gravado para documento autorizado, com tipo do catálogo do modelo.
    assert definicao is not None and documento is not None and documento.chave

    async def marcar_registrado(gravado: NfeEvento) -> None:
        if evento.tipo in EVENTOS_DE_CANCELAMENTO:
            # Antes do aviso, que grava o registro: o documento é sempre travado primeiro.
            documento.codigo_status = "CANCELADA"
            await db.flush()
        if evento.nfe_evento_id is None:
            # Sem linha, foi o texto do pedido que reconheceu o evento: o conteúdo guardado era o da linha que saiu.
            ligar_pedido(evento, gravado)
        registrar_pedido(evento, gravado, duplicidade="573")
        await avisar_registrado(db, tenant, registro, evento)
        if evento.tipo in EVENTOS_DE_CANCELAMENTO:
            registro.estado = "cancelado"
            await avisar(db, tenant, registro)
            # A fatura por último: documento, registro, fatura.
            await db.flush()
            await fechar_fatura(db, documento, StatusFatura.CANCELADA)

    # Queda entre o commit do `NfeEvento` (feito por `evento_servico.registrar`) e o do vínculo: o registro
    # local existe, com o mesmo tipo e o mesmo texto deste pedido, mas sem `EventoV2` apontando para ele.
    orfao = await _registro_deste_pedido(db, evento, documento.id, str(definicao.codigo))
    cstat_consulta: str | None = None
    if orfao is not None and _com_prova_local(orfao):
        # Com o documento já `CANCELADA`, só o registro é gravado: as duas linhas travadas antes, na ordem de todos.
        await travar_linhas(db, registro)
        await reler_pedido(db, evento)
        if evento.estado != "situacao_incerta":
            await db.commit()
            return await _saida_evento(db, evento, ja_existia=True)
        if _prova_deste_pedido(evento, orfao):
            await marcar_registrado(orfao)
        else:
            soltar_pedido(evento, "573")
    else:
        limite = await limite_da_ausencia(db)
        situacao = await _consultar_situacao(
            db, cfg, registro, documento, transporte_real, referencia=referencia
        )
        cstat_consulta = situacao.cstat
        await travar(db, tenant.id, f"v2ev:{registro.id}:{idempotencia}")
        # A trava de quem envia o evento, por qualquer rota: a linha não some sob uma tentativa que a esteja reservando.
        await travar(
            db,
            tenant.id,
            evento_servico.trava_do_evento(documento.chave, str(definicao.codigo)),
        )
        # A consulta pode listar o cancelamento feito em outro sistema, seja qual for o evento deste pedido.
        await evento_servico.travar_para_a_consulta(
            db, tenant.id, documento.chave, situacao.eventos
        )
        await travar_linhas(db, registro)
        await reler_pedido(db, evento)
        if evento.estado != "situacao_incerta":
            await db.commit()
            return await _saida_evento(db, evento, ja_existia=True)
        orfao = await _registro_deste_pedido(db, evento, documento.id, str(definicao.codigo))
        conhecidas = set(
            (
                await db.scalars(
                    select(NfeEvento.sequencia).where(
                        NfeEvento.fiscal_document_id == documento.id,
                        NfeEvento.tipo_evento == definicao.codigo,
                    )
                )
            ).all()
        )
        if orfao is not None:
            # O registro local deste pedido (o 573 sem prova) não é "outro evento já gravado": a prova da consulta
            # na mesma sequência é a dele.
            conhecidas.discard(orfao.sequencia)
        #: Evento que a repetição reenvia: a ausência só prova algo se quem responde a consulta é quem o recebe.
        proprio = evento.tipo in EVENTOS_REENVIADOS

        def prova_este(item: reconsulta.EventoConsultado) -> bool:
            """Fora da sequência deste pedido, a carta de mesmo texto registrada antes dele é outra."""
            return item.prova_na_nota(documento.protocolo) and (
                (orfao is not None and item.sequencia == orfao.sequencia)
                or desde_o_pedido(
                    evento,
                    None,
                    item.dh_registro,
                    _raiz(item.xml_evento).findtext(".//{*}dhEvento"),
                )
            )

        candidato = min(
            (
                item
                for item in situacao.eventos
                if item.tp_evento == definicao.codigo
                and item.sequencia not in conhecidas
                and _prova_este_pedido(evento, orfao, item)
            ),
            # O que prova vem antes: um evento listado que não confere não esconde o que confere.
            key=lambda item: (not prova_este(item), item.sequencia),
            default=None,
        )
        #: Cancelamento fora: ele é um só por nota, e qualquer um provado resolve o pedido.
        outro_evento = next(
            (
                item
                for item in situacao.eventos
                if evento.tipo not in EVENTOS_DE_CANCELAMENTO
                and orfao is not None
                and item.com_prova
                and item.tp_evento == definicao.codigo
                and item.sequencia == orfao.sequencia
                and not _mesmo_pedido(evento, orfao, item.xml_evento)
            ),
            None,
        )
        if (candidato is None or not prova_este(candidato)) and outro_evento is not None:
            # A sequência deste pedido é de outro evento do tipo, com prova: este conteúdo não foi registrado nela (o 573
            # falava do outro). O de lá fica gravado na sequência, e o pedido sai livre para a seguinte.
            do_outro = await evento_servico.gravar_prova(
                db, tenant_id=tenant.id, documento=documento, prova=outro_evento
            )
            do_outro.ultimo_envio_em = None  # o envio daqui era deste conteúdo, não do evento de lá
            if evento.tipo in CANCELAMENTOS_REENVIADOS:
                # A linha pode ser também de outro pedido, e a prova ser a dele: sai só este.
                soltar_pedido(evento, "573")
            else:
                # O achado só pelo texto (de antes da ligação) sai com os outros pedidos desta sequência.
                evento.nfe_evento_id = do_outro.id
                await db.flush()
                await desligar_pedidos(db, do_outro.id, duplicidade="573")
        elif candidato is not None and prova_este(candidato):
            gravado = await evento_servico.gravar_prova(
                db, tenant_id=tenant.id, documento=documento, prova=candidato
            )
            await db.flush()
            await marcar_registrado(gravado)
        elif (
            candidato is None
            # A UF não responde pelos eventos da SVRS.
            and definicao.codigo not in vinculacao_pagamento.TIPOS
            and situacao.documento_conhecido
            and evento.created_at < limite
            and (
                orfao is None
                or not proprio
                or await _mesma_autoridade(
                    db, cfg, registro, documento, DADOS_POR_TIPO[evento.tipo].TIPO
                )
            )
            # Sem linha deste pedido, conta o envio de qualquer outro do mesmo tipo (o cancelamento é um só por nota).
            and (
                orfao is not None
                or not (
                    await envio_recente(
                        db, documento.id, str(definicao.codigo), limite, duplicidade="573"
                    )
                    or await _orfao_sem_data(db, evento, documento.id, str(definicao.codigo))
                )
            )
            and await descartar_intencao_ausente(db, orfao.id if orfao else None, limite=limite)
        ):
            # Nunca `nao_registrado` com registro local deste pedido ainda sem vínculo (mesmo sem prova). A linha
            # pendente não é registro: é a intenção gravada antes da rede, que não chegou lá, e sai com a sequência.
            evento.estado = "nao_registrado"
            await fechar_cancelamento(db, tenant, registro, antes=registro.estado)
        await evento_servico.aplicar_consulta(
            db,
            documento,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            eventos=situacao.eventos,
            origem=Origem(tenant.api_key_prefix, f"v2.{modelo}.evento.reconsultar"),
        )
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.evento.reconsultar",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=evento.estado,
        detalhe={
            "chave": documento.chave,
            "tipo_evento": str(definicao.codigo),
            "cstat": cstat_consulta,
            "idempotency_key": idempotencia,
        },
    )
    await db.commit()
    return await _saida_evento(db, evento, ja_existia=False)


@router.get(
    "/{modelo}/documentos/{referencia}/eventos",
    response_model=list[EventoV2Out],
    summary="Linha do tempo de eventos com prova",
)
async def listar_eventos(
    modelo: ModeloV2,
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[EventoV2Out]:
    _modelo_com_motor(modelo)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    eventos = (
        await db.scalars(
            select(EventoV2)
            .where(EventoV2.documento_id == registro.id)
            .order_by(EventoV2.created_at, EventoV2.id)
        )
    ).all()
    lidas = None
    if any(evento.tipo in EVENTOS_RESPONDIDOS for evento in eventos):
        documento = await _documento(db, registro)
        assert documento is not None
        lidas = await prorrogacao.respostas_do_fisco(db, documento)
    return [await _saida_evento(db, evento, ja_existia=False, lidas=lidas) for evento in eventos]


@router.get(
    "/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoNFe)",
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento(
    modelo: ModeloV2,
    referencia: str,
    tipo: str,
    sequencia: int,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    cfg = _modelo_com_motor(modelo)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    definicao = cfg.evento(tipo)
    gravado = None
    if definicao is not None and registro.fiscal_document_id is not None:
        gravado = await db.scalar(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == registro.fiscal_document_id,
                NfeEvento.tipo_evento == definicao.codigo,
                NfeEvento.sequencia == sequencia,
            )
        )
    if gravado is None or not gravado.xml_evento or not gravado.proc_evento:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
        )
    raiz = etree.Element(f"{{{NS}}}procEventoNFe", nsmap={None: NS}, versao="1.00")
    raiz.append(etree.fromstring(gravado.xml_evento.encode("utf-8")))
    raiz.append(etree.fromstring(gravado.proc_evento.encode("utf-8")))
    corpo = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo,
        media_type="application/xml",
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
    )


__all__ = [
    "MOTORES_PROPRIOS",
    "MotorProprio",
    "avisar",
    "avisar_mudanca",
    "buscar_registro",
    "emissao_pode_estar_ativa",
    "emitido_offline",
    "estado_com_prova",
    "estado_provado",
    "exigir_ambiente",
    "fechado_por_outra_requisicao",
    "registro_da_emissao",
    "registro_obrigatorio",
    "rotas_de_contingencia",
    "router",
    "verificar_cota",
    "xml_servido",
]
