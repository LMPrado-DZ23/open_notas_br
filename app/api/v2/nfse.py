"""`/v2/nfse-nacional/documentos` — o envelope único (ONB-003) sobre a emissão da NFS-e do padrão nacional.

A emissão é a de `POST /v1/emissoes` (`emitir_nfse`), a consulta é a da reconciliação e os eventos são os de
`app.nfse.cancelamento` e `app.nfse.eventos`: nada de regra fiscal nem de fluxo é refeito. O que o v2 acrescenta:

- **emitir** — ONB-020/021/121: idempotente por `referencia`; corpo diferente é 409; tentativa nova só com outra
  referência e `substitui_referencia` de uma tentativa terminada sem nota. O número da DPS é do serviço (ONB-023) e
  cada tentativa leva o seu. ONB-070/074: `simulacao`, `homologacao` e `producao` (recusada até a homologação real,
  ONB-106);
- **consultar / reconsultar** — ONB-030/031/032: `autorizado` só com a chave de 50 posições no padrão do leiaute, o
  número da NFS-e, `dhProc` e `tpAmb`; a reconsulta pergunta pela DPS e nunca reenvia. Rejeição da SEFIN é estado do
  documento, com o código e o texto literais (ONB-033);
- **xml / pdf** — ONB-050/051: a NFS-e autorizada com `ETag` e `X-Sha256`; DANFSe;
- **substituição** — ONB-122: a nota nova, com referência própria, no lugar de uma autorizada, pelo serviço de `POST
  /v1/emissoes/{id}/substituicao` (`app.nfse.substituicao`); o vínculo aparece nas duas pontas;
- **eventos** — ONB-040/041/052/122: cancelamento (101101) e confirmação/rejeição do prestador (202201/202205),
  idempotentes por `idempotencia`, com o XML do evento por rota; o incerto é reconsultado pelo evento na SEFIN;
- **avisos** — ONB-060.

**Dois corpos, sem mistura** (ONB-010 e ONB-120). O do contrato (`PedidoNfseV2In`) traz o conteúdo fiscal da DPS, e nada
dele é completado pela configuração do tenant. O anterior (`NfseNacionalV2In`), com os campos de `POST /v1/emissoes` e os
tributos da configuração, continua aceito e está obsoleto. Quem tem `emitente` ou `documento` é o primeiro, e campo do
outro formato nele é recusado.

`apurado_pela_autoridade` (ONB-014 e ONB-123) é o que a SEFIN calculou, lido da NFS-e autorizada: não muda o estado.

A municipal (`app.api.v2.nfse_municipal`) usa este fluxo com a `Via` dela.
"""

import uuid
from collections.abc import Awaitable, Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Sequencia
from app.api.v1 import emissoes, emissoes_substituicao, nfe_emissao
from app.api.v2.documentos import (
    A_RECONSULTAR,
    COM_XML,
    HTTP_200,
    HTTP_201,
    MOTORES_PROPRIOS,
    SUBSTITUIVEIS,
    DocumentoV2Out,
    ProvaOut,
    avisar,
    buscar_registro,
    cancelamentos_incertos,
    desfazer_se_for_desta,
    evento_cabe,
    exigir_ambiente,
    pedido_anterior,
    reconsultar_cancelamentos,
    registro_da_emissao,
    registro_obrigatorio,
    reler_pedido,
    verificar_cota,
)
from app.api.v2.transportes import (
    REFERENCIA,
    EventoTransporteV2In,
    EventoTransporteV2Out,
    ProvaEventoTransporteOut,
    com_sha,
    conferir_dados,
    conferir_hash,
    evento_gravado,
    evento_implementado,
    evento_obrigatorio,
)
from app.cadastro.logos import logo_do_emitente
from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import prova as provas
from app.contrato_v2 import vigencia
from app.contrato_v2.modelos import MODELOS, EventoModelo, ModeloV2
from app.contrato_v2.nfse import ConteudoNfseV2In, PedidoNfseV2In
from app.contrato_v2.pedido import CalculoIn, hash_canonico
from app.contrato_v2.venda import (
    conferir_venda,
    outra_nota_da_venda,
    travar_anterior,
)
from app.core import auditoria, idempotencia_corpo
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import hoje_em_brasilia
from app.core.idempotencia import travar
from app.core.retorno_de_evento import limite_da_ausencia
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.danfe import ErroRepresentacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import situacao_do_documento
from app.danfse.service import ErroDanfse, gerar_do_xml
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import get_session
from app.nfse import (
    cancelamento,
    cancelamento_em_voo,
    emissao_municipal,
    evento_em_voo,
    pedido_v2,
    recusa,
    substituicao,
    tentativa,
)
from app.nfse import eventos as eventos_nfse
from app.nfse import servico as nfse
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.roteamento import ErroRotaMunicipal
from app.nfse.adapter import SefinAdapter, SefinMockAdapter
from app.nfse.atendimento import exigir_rota, recusa_do_contrato
from app.nfse.competencia import mes, mes_pedido
from app.nfse.constants import FUSO_BR
from app.nfse.errors import ErroSefin
from app.nfse.eventos_tipos import ErroDeEventoCatalogo
from app.nfse.leiaute import versao_do_xml, versao_para_emissao
from app.nfse.schemas import EmissaoIn
from app.tributario.aviso_total_dfe import aviso_sem_tributos, avisos_do_xml

router = APIRouter(prefix="/nfse-nacional", tags=["contrato-v2"])
BASE = "/v2/nfse-nacional/documentos"

MODELO = ModeloV2.NFSE_NACIONAL
CANCELAMENTO = "cancelamento"
#: Marca do pedido v2 na trilha do evento: liga a linha de `invoice_events` ao `EventoV2`.
MARCA = "idempotencia_v2"
HTTP_422 = 422
HTTP_502 = 502


class NfseNacionalV2In(EmissaoIn):
    """Corpo obsoleto: serviço e tributos saem da configuração fiscal do tenant. Use o corpo com `emitente` e `documento`."""

    model_config = ConfigDict(json_schema_extra={"deprecated": True})

    referencia: str = Field(pattern=REFERENCIA)
    ambiente: Literal["simulacao", "homologacao", "producao"]  # type: ignore[assignment]
    calculo: CalculoIn
    substitui_referencia: str | None = Field(default=None, pattern=REFERENCIA)
    idempotency_key: None = Field(
        default=None, description="a chave é a `referencia`, no cabeçalho `Idempotency-Key`"
    )


def _formato(corpo: Any) -> str:
    """`dps` para o corpo do contrato, `obsoleto` para o anterior."""
    do_contrato = isinstance(corpo, dict) and {"emitente", "documento"} & corpo.keys()
    return "dps" if do_contrato else "obsoleto"


CorpoDaEmissao = Annotated[
    Annotated[PedidoNfseV2In, Tag("dps")] | Annotated[NfseNacionalV2In, Tag("obsoleto")],
    Discriminator(_formato),
]


class SubstituicaoNfseV2In(ConteudoNfseV2In):
    """A nota que entra no lugar de uma NFS-e autorizada. `documento.dCompet` é a data de competência da substituída."""

    referencia: str = Field(pattern=REFERENCIA, description="a da nota nova")
    cMotivo: str = Field(
        pattern=r"^(0[1-5]|99)$",
        description=(
            "01 desenquadramento e 02 enquadramento no Simples Nacional, 03 inclusão e 04 exclusão retroativa de "
            "imunidade ou isenção, 05 rejeição pelo tomador ou intermediário, 99 outros"
        ),
    )
    xMotivo: str | None = Field(
        default=None, min_length=15, max_length=255, description="obrigatório com cMotivo 99"
    )


class VinculoNfseV2Out(BaseModel):
    """As duas pontas de uma substituição, vistas de qualquer uma delas."""

    substitui_referencia: str | None = Field(
        default=None,
        description="referência da NFS-e que esta substituiu; nula quando aquela nasceu na v1",
    )
    substitui_chave: str | None = Field(
        default=None, description="chave de acesso da NFS-e que esta substituiu (só a nacional tem)"
    )
    substituida_por_referencia: str | None = Field(
        default=None,
        description="referência da NFS-e que substituiu esta; nula quando aquela nasceu na v1",
    )
    substituida_por_chave: str | None = Field(
        default=None, description="chave de acesso da NFS-e que substituiu esta (só a nacional tem)"
    )
    situacao: Literal["substituida", "a_confirmar", "aguardando_autorizador", "nao_substituida"] = (
        Field(
            description=(
                "`substituida`, `a_confirmar` (a substituta existe e o cancelamento desta não foi provado: reconsulte a "
                "substituta), `aguardando_autorizador` ou `nao_substituida`"
            ),
        )
    )


class ProvaNfseOut(ProvaOut):
    """A prova da NFS-e (ONB-031) não tem `nProt`: é a chave, o número, o instante do processamento e o `tpAmb`."""

    nNFSe: str | None = None
    dhProc: str | None = None


class ApuradoNfseOut(BaseModel):
    """O que a SEFIN calculou, lido da NFS-e autorizada. O que ela não traz é nulo, nunca zero."""

    model_config = ConfigDict(extra="allow")

    vBC_cents: int | None = Field(
        default=None,
        description="base do ISSQN; a do IBS e da CBS está em `IBSCBS.valores.vBC_cents`",
    )
    pAliqAplic_ppm: int | None = None
    vISSQN_cents: int | None = None
    vTotalRet_cents: int | None = None
    vLiq_cents: int | None = Field(
        default=None, description="serviço menos descontos e retenções, com o ISSQN quando retido"
    )
    vIBSUF_cents: int | None = None
    vIBSMun_cents: int | None = None
    vIBSTot_cents: int | None = None
    vCBS_cents: int | None = None
    vTotNF_cents: int | None = Field(
        default=None,
        description=(
            "total da nota (`IBSCBS/totCIBS/vTotNF`): igual a `vLiq` nas competências de 2026, e `vLiq` + `vCBS` + "
            "`vIBSTot` a partir de 2027 (Anexo I v1.02, linha 73, E1555). Até 28/02/2027 a CBS e o IBS são destaque de "
            "teste, sem cobrança: o valor a cobrar é `vLiq_cents`, e a resposta traz o aviso `TOTAL_COM_CBS_IBS_DE_TESTE`"
        ),
    )
    IBSCBS: dict[str, Any] | None = Field(
        default=None, description="o grupo inteiro, com as tags do leiaute e a unidade no nome"
    )


def _apurado(xml: str | None) -> ApuradoNfseOut | None:
    lido = provas.apurado_pela_autoridade_nfse(xml)
    if lido is None:
        return None
    return ApuradoNfseOut(**{**lido, **provas.totais_do_ibs_cbs_nfse(lido)})


class DocumentoNfseV2Out(DocumentoV2Out):
    autoridade: Literal["sefin_nacional", "simulador"]  # type: ignore[assignment]
    prova: ProvaNfseOut
    leiaute: dict[str, str] | None = Field(  # type: ignore[assignment]
        description="lido do XML da NFS-e ou, sem ela, da DPS enviada; nulo sem XML ou com versão que não se reconhece"
    )
    apurado_pela_autoridade: ApuradoNfseOut | None = Field(
        default=None,
        description=(
            "o que a SEFIN calculou (`infNFSe/valores` e `infNFSe/IBSCBS`), com as tags do leiaute e `_cents`/`_ppm`. "
            "O que o emissor declarou está no XML da DPS. Divergência com o cálculo do cliente não muda o estado"
        ),
    )
    substituicao: VinculoNfseV2Out | None = None
    recusada_em: datetime | None = Field(
        default=None,
        description="quando a autoridade recusou a nota; só no estado `rejeitado`",
    )


class ProvaNfseMunicipalOut(BaseModel):
    """A prova da NFS-e municipal (ONB-031): ela não tem chave, protocolo de autorização nem `tpAmb`."""

    numero: str | None = None
    codigo_verificacao: str | None = None
    data_emissao: str | None = None


class RpsOut(BaseModel):
    numero: int
    serie: str
    tipo: int


class VinculoNfseMunicipalV2Out(BaseModel):
    """O vínculo da substituição na municipal: só as referências, porque a NFS-e ABRASF não tem chave de acesso."""

    substitui_referencia: str | None = Field(
        default=None, description="referência da NFS-e que esta substituiu"
    )
    substituida_por_referencia: str | None = Field(
        default=None, description="referência da NFS-e que substituiu esta"
    )
    situacao: str | None = Field(
        default=None,
        description=(
            "`substituida`, `a_confirmar` (a substituta existe e o cancelamento desta não foi provado: reconsulte a "
            "substituta) ou `aguardando_autorizador`"
        ),
    )


class DocumentoNfseMunicipalV2Out(DocumentoNfseV2Out):
    autoridade: Literal["prefeitura", "simulador"]  # type: ignore[assignment]
    prova: ProvaNfseMunicipalOut  # type: ignore[assignment]
    #: O pacote ABRASF 2.04 do motor: o RPS não declara versão que se possa ler, como a DPS.
    leiaute: dict[str, str]
    rps: RpsOut | None = None
    substituicao: VinculoNfseMunicipalV2Out | None = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class Via:
    """O que muda entre a NFS-e nacional e a municipal no mesmo fluxo do contrato v2."""

    modelo: ModeloV2
    autoridade: str
    #: Como a mensagem cita quem autoriza e o que é enviado.
    nome: str
    enviado: str


NACIONAL = Via(MODELO, "sefin_nacional", "a SEFIN", "a DPS")
MUNICIPAL = Via(ModeloV2.NFSE_MUNICIPAL, "prefeitura", "o município", "o RPS")
VIAS: dict[str, Via] = {str(via.modelo): via for via in (NACIONAL, MUNICIPAL)}


# ---------------------------------------------------------------------------- estado e saída


def chave_da_fatura(modelo: str, referencia: str) -> str:
    return f"v2:{modelo}:{referencia}"


def referencia_da_fatura(chave: str | None) -> str | None:
    """A referência da NFS-e municipal do v2 dona da fatura; `None` na fatura que nasceu na v1."""
    prefixo = chave_da_fatura(MUNICIPAL.modelo, "")
    return chave.removeprefix(prefixo) if chave and chave.startswith(prefixo) else None


def _provada(registro: DocumentoV2, documento: FiscalDocument | None) -> bool:
    """O documento tem a prova da ONB-031 para o modelo dele?"""
    xml = documento.xml_autorizado if documento else None
    if registro.modelo == MUNICIPAL.modelo:
        return provas.prova_nfse_municipal_completa(provas.extrair_prova_nfse_municipal(xml))
    enviada = documento.xml_assinado if documento else None
    return provas.prova_nfse_completa(
        provas.extrair_prova_nfse(xml),
        xml=xml,
        tp_amb=tp_amb_do_contrato_v2(registro.ambiente),
        prestador=provas.prestador_da_dps(enviada),
        simulacao=registro.ambiente == "simulacao",
    ) and provas.nota_da_dps(xml, enviada)


async def _fatura(
    db: AsyncSession, registro: DocumentoV2, *, travada: bool = False
) -> tuple[Invoice | None, FiscalDocument | None]:
    """A fatura da referência e o documento dela, como estão gravados agora."""
    consulta = (
        select(Invoice)
        .where(
            Invoice.tenant_id == registro.tenant_id,
            Invoice.idempotency_key == chave_da_fatura(registro.modelo, registro.referencia),
        )
        .execution_options(populate_existing=True)
    )
    fatura: Invoice | None = await db.scalar(consulta.with_for_update() if travada else consulta)
    documento: FiscalDocument | None = None
    if fatura is not None:
        documento = await db.scalar(
            select(FiscalDocument)
            .where(
                FiscalDocument.tenant_id == registro.tenant_id,
                FiscalDocument.invoice_id == fatura.id,
            )
            .execution_options(populate_existing=True)
        )
    return fatura, documento


def estado_de(
    registro: DocumentoV2,
    fatura: Invoice | None,
    documento: FiscalDocument | None,
    *,
    tentativa_em_voo: bool,
    cancelamento_incerto: bool,
) -> str:
    """O estado que a fatura prova agora (a v1 e o varredor também a concluem).

    A regra, sem banco: `tentativa_em_voo` diz se a última tentativa da fatura ainda está em voo e recente
    (`tentativa.ultimas`), e `cancelamento_incerto`, se há cancelamento pedido e sem desfecho. A leitura de um documento e a lista de pendentes buscam os fatos e chamam esta função.
    """
    if fatura is None:
        return registro.estado
    if fatura.status is StatusFatura.CANCELADA:
        return "cancelado"
    if fatura.status is StatusFatura.AUTORIZADA:
        if not _provada(registro, documento):
            return "situacao_incerta"
        return "cancelamento_pendente" if cancelamento_incerto else "autorizado"
    if fatura.status is StatusFatura.REJEITADA:
        return "rejeitado"
    if fatura.status is StatusFatura.PROCESSANDO:
        return "processando" if tentativa_em_voo else "situacao_incerta"
    return "erro_envio"


def em_voo(ultima: tentativa.Tentativa | None) -> bool:
    return ultima is not None and ultima.em_voo and ultima.recente


async def _estado(
    db: AsyncSession,
    registro: DocumentoV2,
    fatura: Invoice | None,
    documento: FiscalDocument | None,
) -> str:
    """`estado_de` com a tentativa desta fatura, buscada só quando ela está em `PROCESSANDO`."""
    voando = False
    if fatura is not None and fatura.status is StatusFatura.PROCESSANDO:
        voando = em_voo(await tentativa.ultima(db, fatura.id))
    return estado_de(
        registro,
        fatura,
        documento,
        tentativa_em_voo=voando,
        cancelamento_incerto=registro.id in await cancelamentos_incertos(db, [registro.id]),
    )


async def faturas(
    db: AsyncSession, tenant_id: uuid.UUID, registros: Collection[DocumentoV2]
) -> dict[uuid.UUID, tuple[Invoice, FiscalDocument | None]]:
    """A fatura de cada registro e o documento dela, em duas consultas (a de `_fatura`, para muitos)."""
    if not registros:
        return {}
    por_chave = {chave_da_fatura(r.modelo, r.referencia): r.id for r in registros}
    lista = list(
        await db.scalars(
            select(Invoice).where(
                Invoice.tenant_id == tenant_id, Invoice.idempotency_key.in_(por_chave)
            )
        )
    )
    documentos = {
        documento.invoice_id: documento
        for documento in await db.scalars(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.invoice_id.in_([fatura.id for fatura in lista]),
            )
        )
    }
    return {
        por_chave[str(fatura.idempotency_key)]: (fatura, documentos.get(fatura.id))
        for fatura in lista
    }


def numero_da_nfse(texto: str | None) -> int | None:
    """`nNFSe` da prova como número; vazio ou com dígito fora de `0-9` (que `int()` aceitaria) fica sem número."""
    valor = texto or ""
    return int(valor) if valor.isascii() and valor.isdigit() else None


async def _saida(
    db: AsyncSession, registro: DocumentoV2, *, ja_existia: bool = False
) -> DocumentoNfseV2Out:
    fatura, documento = await _fatura(db, registro)
    estado = await _estado(db, registro, fatura, documento)
    xml = documento.xml_autorizado if documento else None
    municipal = registro.modelo == MUNICIPAL.modelo
    vinculo = await _vinculo(db, registro.modelo, fatura)
    extras: dict[str, Any] = {}
    if municipal:
        prova_municipal = provas.extrair_prova_nfse_municipal(xml)
        numero = prova_municipal["numero"]
        extras = {
            "prova": ProvaNfseMunicipalOut(**prova_municipal),
            "rps": await _rps(db, fatura),
            "leiaute": MOTORES_PROPRIOS[ModeloV2(registro.modelo)].leiaute,
            "substituicao": None
            if vinculo is None
            else VinculoNfseMunicipalV2Out(
                **vinculo.model_dump(
                    include={"substitui_referencia", "substituida_por_referencia", "situacao"}
                )
            ),
        }
    else:
        prova = provas.extrair_prova_nfse(xml)
        numero = prova["nNFSe"]
        extras = {
            "prova": ProvaNfseOut(**prova),
            "chave": documento.chave if documento else None,
            "leiaute": await _leiaute_usado(db, fatura, documento),
            "apurado_pela_autoridade": _apurado(xml),
            "substituicao": vinculo,
        }
    if estado == "rejeitado" and fatura is not None:
        recusadas = await recusa.datas_de_recusa(db, registro.tenant_id, [fatura.id])
        extras["recusada_em"] = recusadas.get(fatura.id)
    saida = DocumentoNfseMunicipalV2Out if municipal else DocumentoNfseV2Out
    return saida(
        modelo=registro.modelo,
        referencia=registro.referencia,
        estado=estado,
        ja_existia=ja_existia,
        ambiente=registro.ambiente,
        autoridade="simulador"
        if registro.ambiente == "simulacao"
        else VIAS[registro.modelo].autoridade,
        numero=numero_da_nfse(numero),
        serie=None,
        rejeicao=registro.rejeicao if estado in ("rejeitado", "erro_envio") else None,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        sequencia_aviso=registro.sequencia_aviso,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        avisos=[
            *avisos_do_xml(xml),
            *aviso_sem_tributos(xml, fatura.payload if fatura else None),
        ],
        **extras,
    )


async def _rps(db: AsyncSession, fatura: Invoice | None) -> RpsOut | None:
    ultima = await tentativa.ultima(db, fatura.id) if fatura is not None else None
    rps = ultima.requisicao.get("rps") if ultima is not None else None
    return RpsOut(**rps) if rps else None


async def _leiaute_usado(
    db: AsyncSession, fatura: Invoice | None, documento: FiscalDocument | None
) -> dict[str, str] | None:
    """O leiaute lido do próprio documento (ONB-090): o da NFS-e; sem ela, o da DPS da última tentativa.

    `None` quando nenhum XML foi gravado, ou quando o que há é ilegível ou de versão que o motor não conhece.
    """
    xml = documento.xml_autorizado if documento else None
    if not xml and fatura is not None:
        ultima = await tentativa.ultima(db, fatura.id)
        xml = ultima.xml if ultima else None
    if not xml:
        return None
    try:
        return vigencia.leiaute_da_nfse(versao_do_xml(xml))
    except ValueError:
        return None


async def _vinculo(
    db: AsyncSession, modelo: str, fatura: Invoice | None
) -> VinculoNfseV2Out | None:
    """As pontas da substituição pelas referências do v2 do mesmo modelo (a ponta criada pela v1 só tem a chave)."""
    achado = None if fatura is None else await substituicao.vinculo(db, fatura)
    if achado is None:
        return None
    ids = {achado["substitui_invoice_id"], achado["substituida_por_invoice_id"]} - {None}
    chaves = dict(
        (
            await db.execute(select(Invoice.id, Invoice.idempotency_key).where(Invoice.id.in_(ids)))
        ).all()
    )
    prefixo = chave_da_fatura(modelo, "")

    def referencia(ponta: str) -> str | None:
        chave = chaves.get(achado[ponta]) or ""
        return chave.removeprefix(prefixo) if chave.startswith(prefixo) else None

    return VinculoNfseV2Out(
        substitui_referencia=referencia("substitui_invoice_id"),
        substitui_chave=achado["substitui_chave"],
        substituida_por_referencia=referencia("substituida_por_invoice_id"),
        substituida_por_chave=achado["substituida_por_chave"],
        situacao=achado["situacao"],
    )


async def _gravar_estado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, rejeicao: dict[str, Any] | None = None
) -> tuple[Invoice | None, FiscalDocument | None]:
    """Fatura e registro relidos com trava, nessa ordem; o registro acompanha a fatura, com aviso quando muda."""
    fatura, documento = await _fatura(db, registro, travada=True)
    await db.refresh(registro, with_for_update=True)
    estado = await _estado(db, registro, fatura, documento)
    if documento is not None:
        registro.fiscal_document_id = documento.id
    if estado != registro.estado:
        registro.estado = estado
        registro.rejeicao = rejeicao
        await avisar(db, tenant, registro)
    return fatura, documento


async def _acompanhar_substituida(db: AsyncSession, tenant: Tenant, fatura: Invoice | None) -> None:
    """A NFS-e nacional que esta substituta cancelou muda de estado, com aviso."""
    original_id = (fatura.payload or {}).get("substitui_invoice_id") if fatura else None
    if original_id is None:
        return
    chave = await db.scalar(
        select(Invoice.idempotency_key).where(
            Invoice.tenant_id == tenant.id, Invoice.id == uuid.UUID(str(original_id))
        )
    )
    registro = await buscar_registro(
        db, tenant, MODELO, str(chave).removeprefix(chave_da_fatura(MODELO, ""))
    )
    assert registro is not None  # a substituição pelo v2 parte da referência da substituída
    await _gravar_estado(db, tenant, registro)


async def acompanhar_fatura(
    db: AsyncSession, tenant: Tenant, fatura: Invoice, recusa: dict[str, Any] | None = None
) -> bool:
    """A fatura que nasceu aqui foi concluída (pela emissão, pela v1 ou pelo varredor): o registro segue, com o aviso do
    contrato v2. `False` quando a fatura não é do v2."""
    chave = fatura.idempotency_key or ""
    registro: DocumentoV2 | None = None
    for via in (NACIONAL, MUNICIPAL):
        prefixo = chave_da_fatura(via.modelo, "")
        if chave.startswith(prefixo):
            registro = await buscar_registro(db, tenant, via.modelo, chave.removeprefix(prefixo))
    if registro is None:
        return False
    await db.flush()
    await _gravar_estado(db, tenant, registro, _recusa(recusa))
    return True


def _recusa(detalhe: Any) -> dict[str, Any] | None:
    """Código e descrição literais da SEFIN (ONB-033), da primeira mensagem da recusa."""
    mensagens = detalhe.get("mensagens") if isinstance(detalhe, dict) else None
    if not mensagens:
        return None
    return {"cStat": mensagens[0]["codigo"], "xMotivo": mensagens[0]["descricao"]}


async def _auditar(
    db: AsyncSession,
    tenant: Tenant,
    modelo: str,
    *,
    acao: str,
    recurso_tipo: str,
    chave: str | None,
    resultado: str,
    idempotencia: str,
) -> None:
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.{acao}",
        recurso_tipo=recurso_tipo,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=resultado,
        detalhe={"chave": chave, "idempotency_key": idempotencia, "modelo": str(modelo)},
    )


def _recusa_local(exc: BaseException, detalhe: str) -> ErroDeCliente:
    """O 422 do serviço com o código do catálogo: sem A1 utilizável é `CERTIFICADO_AUSENTE`, como nos outros modelos."""
    causa: BaseException | None = exc
    while causa is not None and not isinstance(causa, nfse.CertificadoAusente):
        causa = causa.__cause__
    return ErroDeCliente(
        CodigoErro.CERTIFICADO_AUSENTE if causa is not None else CodigoErro.PEDIDO_INVALIDO,
        detalhe=detalhe,
    )


def _settings(settings: Settings, ambiente: str) -> Settings:
    """Na simulação a autoridade é o dublê determinístico da SEFIN; nos outros, a configurada."""
    if ambiente == "simulacao":
        return settings.model_copy(update={"nfse_adapter": "mock"})
    return settings


def _adaptador(settings: Settings, fatura: Invoice) -> SefinAdapter | None:
    return SefinMockAdapter(fatura.ambiente) if settings.nfse_adapter == "mock" else None


# ---------------------------------------------------------------------------- emissão


async def _conferir_rota(
    db: AsyncSession, tenant: Tenant, pedido: PedidoNfseV2In | NfseNacionalV2In, settings: Settings
) -> None:
    """O município do tenant tem de ser do padrão nacional: aqui nunca sai RPS municipal.

    Com o conteúdo no pedido, ele também é conferido inteiro aqui, antes de gravar, abrir o certificado e numerar.
    A rota é a de `decidir_rota_da_emissao`: o regime da competência, não o de hoje.
    """
    ambiente = ambiente_do_contrato_v2(pedido.ambiente)
    hoje = hoje_em_brasilia()
    try:
        if isinstance(pedido, PedidoNfseV2In):
            config = await _conferir_conteudo(db, tenant, pedido, pedido.ambiente, settings)
            competencia = mes(pedido.documento.dCompet)
            data, declarado = pedido.documento.dCompet, pedido_v2.regime(pedido)
        else:
            competencia = mes_pedido(pedido.competencia, pedido.data_competencia, hoje)
            config = await nfse._config_do_tenant(
                db, tenant.id, ambiente, pedido.municipio_ibge, prestador_cnpj=pedido.prestador_cnpj
            )
            data, declarado = pedido.data_competencia or hoje, None
        # A mesma decisão da emissão (`decidir_rota_da_emissao`); a recusa do contrato vem de `exigir_rota`.
        rota = nfse.decidir_rota_da_emissao(config, data, hoje, declarado=declarado, pedida=None)
    except nfse.ErroDeEmissao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    exigir_rota(config, competencia, rota.regime, municipal=False)


async def _conferir_conteudo(
    db: AsyncSession,
    tenant: Tenant,
    conteudo: ConteudoNfseV2In,
    ambiente: str,
    settings: Settings,
) -> TenantFiscalConfig:
    """A configuração do município emissor e o conteúdo do pedido, sem nada gravado nem reservado."""
    try:
        config = await nfse._config_do_tenant(
            db,
            tenant.id,
            ambiente_do_contrato_v2(ambiente),
            conteudo.documento.cLocEmi,
            # A filial do pedido (ONB-071): a configuração do `emitente.CNPJ`, ou a que não diz o prestador.
            prestador_cnpj=conteudo.emitente.CNPJ,
        )
    except nfse.ErroDeEmissao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    agora = datetime.now(FUSO_BR)
    versao = versao_para_emissao(
        config.ambiente, agora, preferencia_producao=settings.nfse_versao_leiaute_producao
    )
    pedido_v2.conferir(conteudo, config, agora=agora, versao=versao)
    return config


async def _exigir_certificado(db: AsyncSession, tenant: Tenant) -> None:
    if await certificados.ativo(db, tenant.id) is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado por quem responde pela nota",
        )


async def _conferir_anterior(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, substitui: str, *, ambiente: str
) -> None:
    """ONB-021/121: só tentativa terminada sem nota, numa venda (a cadeia inteira) sem outra nota."""
    raiz, anterior = await travar_anterior(db, tenant, modelo, substitui, ambiente=ambiente)
    fatura, documento = await _fatura(db, anterior)
    if fatura is not None and (fatura.payload or {}).get("substitui_invoice_id") is not None:
        # A nota comum emitida no lugar de uma substituição deixaria a original autorizada: duas notas do mesmo serviço.
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                f"a referência {substitui} era uma substituição: repita POST /v2/{modelo}/documentos/{{original}}/"
                "substituicao com nova referência"
            ),
        )
    estado = await _estado(db, anterior, fatura, documento)
    if estado not in SUBSTITUIVEIS:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=f"a referência anterior está em {estado}",
        )
    await conferir_venda(db, tenant, modelo, raiz, ambiente=ambiente)


async def aceitar(
    via: Via,
    pedido: Any,
    response: Response,
    idempotency_key: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
) -> DocumentoV2 | None:
    """Ambiente, escopo e idempotência do pedido. O registro, quando a referência já existe com o mesmo corpo."""
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, via.modelo)
    exigir_escopo_de_transmissao(tenant)
    await travar(db, tenant.id, f"v2:{via.modelo}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, via.modelo, pedido.referencia)
    if existente is not None:
        conferir_hash(existente.hash_pedido, hash_do_pedido(pedido))
        response.status_code = HTTP_200
        return existente
    if pedido.substitui_referencia is not None:
        await _conferir_anterior(
            db, tenant, via.modelo, pedido.substitui_referencia, ambiente=pedido.ambiente
        )
    return None


def hash_do_pedido(pedido: BaseModel) -> str:
    return hash_canonico(pedido.model_dump(mode="json", exclude_none=True))


async def _exigir_referencia_livre(
    db: AsyncSession, tenant: Tenant, modelo: str, referencia: str
) -> None:
    """A fatura com a chave deste pedido nasce junto do registro. Se já existe sem ele, é de outro pedido (a chave foi
    informada numa rota do `/v1`), e o registro novo diria a natureza de uma nota que não é dele."""
    alheia = await db.scalar(
        select(Invoice.id).where(
            Invoice.tenant_id == tenant.id,
            Invoice.idempotency_key == chave_da_fatura(modelo, referencia),
        )
    )
    if alheia is not None:
        raise idempotencia_corpo.conflito()


async def registrar(via: Via, db: AsyncSession, tenant: Tenant, pedido: Any) -> DocumentoV2:
    """Nasce `processando` e vai ao banco no commit que precede a rede, junto da fatura e do documento assinado."""
    await _exigir_referencia_livre(db, tenant, via.modelo, pedido.referencia)
    registro = DocumentoV2(
        tenant_id=tenant.id,
        modelo=str(via.modelo),
        referencia=pedido.referencia,
        hash_pedido=hash_do_pedido(pedido),
        substitui_referencia=pedido.substitui_referencia,
        ambiente=pedido.ambiente,
        estado="processando",
        calculo=pedido.calculo.model_dump(mode="json"),
        sequencia_aviso=0,
    )
    db.add(registro)
    await db.flush()
    return registro


async def enviar(
    via: Via, referencia: str, chamada: Awaitable[object]
) -> tuple[Exception | None, dict[str, Any] | None]:
    """A chamada ao serviço da v1: a falha traduzida e a recusa literal da autoridade, quando houver."""
    try:
        await chamada
    except HTTPException as exc:
        return exc, _recusa(exc.detail)
    except ErroDeCliente as exc:
        return exc, None
    except ErroRotaMunicipal as exc:
        return recusa_do_contrato(exc), None
    except ErroCertificado as exc:
        return exc, None
    except CircuitoAberto as exc:
        return ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {via.nome}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ), None
    return None, None


def recusa_local(falha: Exception) -> Exception:
    """O 422 do serviço da v1 com o código do contrato; o resto, como veio."""
    if isinstance(falha, HTTPException) and falha.status_code == HTTP_422:
        return _recusa_local(falha, str(falha.detail))
    return falha


async def concluir(
    via: Via,
    db: AsyncSession,
    tenant: Tenant,
    referencia: str,
    *,
    falha: Exception | None,
    recusa: dict[str, Any] | None,
    acao: str = "emitir",
    repetir: str = "emita com nova referência e `substitui_referencia`",
) -> DocumentoV2:
    """O registro com o desfecho da emissão. Recusa local e desfecho desconhecido saem como erro HTTP.

    `repetir` é o que o cliente faz quando a autoridade não recebeu o documento.
    """
    if falha is not None:
        # Recusa local volta inteira (número e registro); o que foi confirmado antes da rede continua gravado.
        await db.rollback()
        await db.refresh(tenant)
    registro = await buscar_registro(db, tenant, via.modelo, referencia)
    if registro is None:
        assert falha is not None
        if isinstance(falha.__cause__, substituicao.SubstituicaoInvalida):
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO, detalhe=str(falha.__cause__)
            ) from falha
        raise recusa_local(falha) from falha
    fatura, documento = await _gravar_estado(db, tenant, registro, recusa)
    if via is NACIONAL:
        await _acompanhar_substituida(db, tenant, fatura)
    await _auditar(
        db,
        tenant,
        registro.modelo,
        acao=acao,
        recurso_tipo="documento_v2",
        chave=documento.chave if documento else None,
        resultado=registro.estado,
        idempotencia=referencia,
    )
    await db.commit()
    if falha is not None and registro.estado in ("situacao_incerta", "processando"):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=f"{via.nome} não confirmou o desfecho; reconsulte antes de qualquer reenvio",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from falha
    if isinstance(falha, ErroCertificado):
        # O A1 não abriu para a conexão: nada saiu, e a resposta diz o que há com ele.
        raise falha
    if isinstance(falha, ErroDeCliente) and falha.codigo is CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL:
        # Barrada na conferência do envio: nada saiu, e a resposta diz qual tentativa da venda barra.
        raise falha
    if falha is not None and registro.estado == "erro_envio":
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{via.nome} não recebeu {via.enviado}; {repetir}",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from falha
    return registro


@router.post(
    "/documentos",
    response_model=DocumentoNfseV2Out,
    status_code=HTTP_201,
    summary="Emite a NFS-e nacional: numera a DPS, monta, assina, valida no XSD e transmite à SEFIN",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, ou tentativa anterior não final"},
        422: {"description": "Pedido inválido, configuração fiscal ou certificado ausente"},
        504: {"description": "SEFIN sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir_nfse_v2(
    pedido: CorpoDaEmissao,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
) -> DocumentoNfseV2Out:
    existente = await aceitar(
        NACIONAL, pedido, response, idempotency_key, tenant=tenant, db=db, settings=settings
    )
    if existente is not None:
        return await _saida(db, existente, ja_existia=True)
    await verificar_cota(cota, tenant)
    await _conferir_rota(db, tenant, pedido, settings)
    await registrar(NACIONAL, db, tenant, pedido)
    falha, recusa = await enviar(
        NACIONAL,
        pedido.referencia,
        emissoes.emitir_nfse(
            _dados_da_emissao(pedido),
            chave_da_fatura(MODELO, pedido.referencia),
            tenant=tenant,
            db=db,
            settings=_settings(settings, pedido.ambiente),
            transporte_municipal=emissoes.obter_transporte_municipal(tenant, db),
            confirmar_falha_local=False,
        ),
    )
    return await _saida(
        db, await concluir(NACIONAL, db, tenant, pedido.referencia, falha=falha, recusa=recusa)
    )


def _dados_da_emissao(pedido: PedidoNfseV2In | NfseNacionalV2In) -> EmissaoIn:
    """O pedido na forma que o serviço da v1 recebe; com o conteúdo fiscal, a DPS sai dele (`Invoice.payload`)."""
    ambiente = ambiente_do_contrato_v2(pedido.ambiente)
    if isinstance(pedido, PedidoNfseV2In):
        return pedido_v2.EmissaoDoPedidoIn(
            ambiente=ambiente,
            municipio_ibge=pedido.documento.cLocEmi,
            prestador_cnpj=pedido.emitente.CNPJ,
            **pedido_v2.campos_da_fatura(_conteudo(pedido)),
        )
    return EmissaoIn.model_validate(
        {
            **pedido.model_dump(
                exclude={"referencia", "calculo", "substitui_referencia", "idempotency_key"},
                exclude_unset=True,
            ),
            "ambiente": ambiente,
        }
    )


def _conteudo(pedido: ConteudoNfseV2In) -> ConteudoNfseV2In:
    """Só os campos do conteúdo: é o que a fatura guarda."""
    return ConteudoNfseV2In.model_construct(
        **{campo: getattr(pedido, campo) for campo in ConteudoNfseV2In.model_fields}
    )


@router.post(
    "/documentos/{referencia}/substituicao",
    response_model=DocumentoNfseV2Out,
    status_code=HTTP_201,
    summary="Substitui a NFS-e autorizada por uma nova, com referência própria (DPS com `subst`)",
    responses={
        200: {
            "description": "Mesma referência nova e mesmo corpo: a mesma substituta, sem reenviar"
        },
        409: {
            "description": "Referência com outro corpo, ou nota que não pode ser substituída no estado em que está"
        },
        422: {
            "description": "Conteúdo inválido, ou campo que a substituição não deixa mudar (E0059 a E0064)"
        },
        504: {"description": "SEFIN sem resposta: reconsulte a referência nova antes de repetir"},
    },
)
async def substituir_nfse_v2(
    referencia: str,
    pedido: SubstituicaoNfseV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
) -> DocumentoNfseV2Out:
    """ONB-122. A antiga só fica `cancelado` quando a SEFIN confirma a troca na nota nova; o evento 105102 é dela, e o
    XML dele, quando ela o devolve, sai em `/eventos/cancelamento_substituicao/1/xml` da antiga."""
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_escopo_de_transmissao(tenant)
    original = await registro_obrigatorio(db, tenant, MODELO, referencia)
    ambiente = original.ambiente
    exigir_ambiente(ambiente, settings, tenant, MODELO)
    hash_pedido = hash_canonico(
        {"substitui": referencia, **pedido.model_dump(mode="json", exclude_none=True)}
    )
    await travar(db, tenant.id, f"v2:{MODELO}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, MODELO, pedido.referencia)
    if existente is not None:
        conferir_hash(existente.hash_pedido, hash_pedido)
        response.status_code = HTTP_200
        return await _saida(db, existente, ja_existia=True)
    await verificar_cota(cota, tenant)
    fatura, documento = await _fatura(db, original)
    estado = await _estado(db, original, fatura, documento)
    if estado != "autorizado" or fatura is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"a substituição pede uma NFS-e autorizada; estado atual: {estado}",
        )
    await _conferir_conteudo(db, tenant, pedido, ambiente, settings)
    await _exigir_referencia_livre(db, tenant, MODELO, pedido.referencia)
    db.add(
        DocumentoV2(
            tenant_id=tenant.id,
            modelo=str(MODELO),
            referencia=pedido.referencia,
            hash_pedido=hash_pedido,
            ambiente=ambiente,
            estado="processando",
            calculo=pedido.calculo.model_dump(mode="json"),
            sequencia_aviso=0,
        )
    )
    await db.flush()
    falha, recusa = await enviar(
        NACIONAL,
        pedido.referencia,
        emissoes_substituicao.substituir_nfse(
            fatura.id,
            pedido_v2.SubstituicaoDoPedidoIn(
                codigo_cancelamento=pedido.cMotivo,
                motivo=pedido.xMotivo,
                **pedido_v2.campos_da_fatura(_conteudo(pedido)),
            ),
            idempotency_key=chave_da_fatura(MODELO, pedido.referencia),
            tenant=tenant,
            db=db,
            settings=_settings(settings, ambiente),
            transporte_municipal=emissoes.obter_transporte_municipal(tenant, db),
        ),
    )
    registro = await concluir(
        NACIONAL,
        db,
        tenant,
        pedido.referencia,
        falha=falha,
        recusa=recusa,
        acao="substituir",
        repetir=f"repita POST {BASE}/{referencia}/substituicao com nova referência",
    )
    return await _saida(db, registro)


# ---------------------------------------------------------------------------- consulta


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoNfseV2Out,
    summary="Estado da NFS-e com prova, sem ir à autoridade",
)
async def consultar_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> DocumentoNfseV2Out:
    return await _saida(db, await registro_obrigatorio(db, tenant, MODELO, referencia))


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoNfseV2Out,
    summary="Pergunta à SEFIN pela DPS e grava o veredito com prova (nunca reenvia)",
)
async def reconsultar_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> DocumentoNfseV2Out:
    return await reconsultar(NACIONAL, referencia, tenant=tenant, db=db, settings=settings)


async def reconsultar(
    via: Via,
    referencia: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> DocumentoNfseV2Out:
    await travar(db, tenant.id, f"v2:{via.modelo}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, via.modelo, referencia)
    fatura, documento = await _gravar_estado(db, tenant, registro)
    if registro.estado == "cancelamento_pendente":
        # O documento está autorizado e o cancelamento pedido ficou sem desfecho: a reconsulta é a do evento.
        await reconsultar_cancelamentos(
            db,
            tenant,
            registro,
            lambda pendente: reconsultar_evento(
                via,
                referencia,
                pendente,
                tenant=tenant,
                db=db,
                settings=settings,
                transporte_municipal=transporte_municipal,
            ),
        )
        return await _saida(db, registro)
    if fatura is None or not (
        (registro.estado in A_RECONSULTAR and fatura.status is StatusFatura.PROCESSANDO)
        or (via is NACIONAL and await _troca_a_confirmar(db, fatura))
    ):
        await db.commit()
        return await _saida(db, registro)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    conf = _settings(settings, registro.ambiente)
    negada: tentativa.Tentativa | None = None
    # Nenhuma trava atravessa a pergunta à SEFIN; quem grava relê a fatura travada.
    await db.commit()
    try:
        _, negada = await nfse._consultar_e_concluir(
            db,
            tenant=tenant,
            invoice_id=fatura.id,
            adapter=_adaptador(conf, fatura),
            settings=conf,
            transporte_municipal=transporte_municipal,
        )
    except nfse.ReconciliacaoInvalida:
        # Outra requisição concluiu a fatura no meio: vale o que está gravado.
        pass
    except nfse.ErroDeEmissao as exc:
        raise _recusa_local(exc, str(exc)) from exc
    await db.commit()
    rejeicao: dict[str, Any] | None = None
    if negada is not None and not negada.recente:
        # A autoridade afirma que o documento não gerou nota e o envio já terminou: a tentativa acabou sem documento, e fechar a
        # fatura impede que a v1 reenvie o mesmo documento depois de a referência ser substituída. A tentativa que a v1
        # iniciou durante a consulta é outra, e o documento dela pode estar a caminho: não se fecha.
        fatura, _, dona = await nfse.depois_da_rede(db, tenant, fatura.id, negada.evento_id)
        if dona:
            rejeicao = {
                "cStat": None,
                "xMotivo": nfse.motivo_sem_reenvio(fatura.ambiente, negada.requisicao)
                or f"{via.nome} não tem nota para {via.enviado} desta tentativa",
            }
            fatura.status = StatusFatura.ERRO
            fatura.erro = rejeicao["xMotivo"]
            await db.flush()
    fatura, documento = await _gravar_estado(db, tenant, registro, rejeicao)
    if via is NACIONAL:
        await _acompanhar_substituida(db, tenant, fatura)
    await _auditar(
        db,
        tenant,
        registro.modelo,
        acao="reconsultar",
        recurso_tipo="documento_v2",
        chave=documento.chave if documento else None,
        resultado=registro.estado,
        idempotencia=referencia,
    )
    await db.commit()
    return await _saida(db, registro)


async def _troca_a_confirmar(db: AsyncSession, fatura: Invoice) -> bool:
    """A substituta foi autorizada sem a prova de que a antiga foi cancelada: a reconsulta pergunta pela troca."""
    achado = await substituicao.vinculo(db, fatura)
    return (
        achado is not None
        and achado["substitui_invoice_id"] is not None
        and achado["situacao"] == "a_confirmar"
    )


async def autorizado(
    db: AsyncSession, tenant: Tenant, referencia: str, modelo: ModeloV2 = MODELO
) -> tuple[FiscalDocument, DocumentoV2]:
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    fatura, documento = await _fatura(db, registro)
    estado = await _estado(db, registro, fatura, documento)
    if estado not in COM_XML or documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {estado}"
        )
    return documento, registro


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML da NFS-e autorizada",
    response_class=Response,
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento, _ = await autorizado(db, tenant, referencia)
    return com_sha((documento.xml_autorizado or "").encode("utf-8"), "application/xml")


@router.get(
    "/documentos/{referencia}/pdf",
    summary="DANFSe gerado do XML autorizado",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Sem XML autorizado"},
    },
)
async def pdf_nfse_v2(
    referencia: str,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento, registro = await autorizado(db, tenant, referencia)
    try:
        pdf = await gerar_pdf(
            gerar_do_xml,
            documento.xml_autorizado,
            situacao=await situacao_do_documento(db, documento),
            simulacao=registro.ambiente == "simulacao",
            logo=await logo_do_emitente(db, tenant.id, documento.xml_autorizado),
        )
    except (ErroDanfse, ErroRepresentacao) as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return com_sha(pdf, "application/pdf", if_none_match)


# ---------------------------------------------------------------------------- eventos


async def _linha_do_evento(db: AsyncSession, evento: EventoV2) -> InvoiceEvent | None:
    """A linha da trilha que prova o evento: a marcada com a `idempotencia` deste pedido."""
    registro = await db.get(DocumentoV2, evento.documento_id)
    assert registro is not None
    fatura, _ = await _fatura(db, registro)
    linha: InvoiceEvent | None = await db.scalar(
        select(InvoiceEvent).where(
            InvoiceEvent.invoice_id == (fatura.id if fatura else None),
            InvoiceEvent.status == "registrado",
            InvoiceEvent.requisicao[MARCA].astext == evento.idempotencia,
        )
    )
    return linha


async def _definicao(db: AsyncSession, evento: EventoV2) -> EventoModelo | None:
    registro = await db.get(DocumentoV2, evento.documento_id)
    assert registro is not None
    return MODELOS[ModeloV2(registro.modelo)].evento(evento.tipo)


async def _saida_evento(
    db: AsyncSession, evento: EventoV2, *, ja_existia: bool
) -> EventoTransporteV2Out:
    linha = await _linha_do_evento(db, evento)
    definicao = await _definicao(db, evento)
    prova = ProvaEventoTransporteOut()
    if linha is not None and definicao is not None:
        requisicao = linha.requisicao or {}
        prova = ProvaEventoTransporteOut(
            tpEvento=definicao.codigo,
            nSeqEvento=str(linha.sequencia),
            dhRegEvento=(linha.resposta or {}).get("data_processamento"),
            chave=requisicao.get("chave"),
            tpAmb=requisicao.get("ambiente"),
        )
    return EventoTransporteV2Out(
        tipo=evento.tipo,
        idempotencia=evento.idempotencia,
        estado=evento.estado,
        ja_existia=ja_existia,
        sequencia=linha.sequencia if linha else None,
        prova_evento=prova,
        rejeicao=evento.rejeicao,
    )


async def _marcar_registrado(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    evento: EventoV2,
    linha: InvoiceEvent,
) -> None:
    linha.requisicao = {
        **(linha.requisicao or {}),
        MARCA: evento.idempotencia,
        "ambiente": tp_amb_do_contrato_v2(registro.ambiente),
    }
    evento.estado = "registrado"
    evento.rejeicao = None
    await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=evento.tipo)
    await db.flush()


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoTransporteV2Out,
    status_code=HTTP_201,
    summary="Pede um evento da NFS-e, com prova: cancelamento, confirmação ou rejeição do prestador",
    responses={
        200: {"description": "Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar"},
        409: {"description": "Idempotência com outro corpo, ou estado que não permite evento"},
        422: {"description": "Evento inexistente no modelo ou `dados` inválido"},
    },
)
async def pedir_evento_nfse_v2(
    referencia: str,
    pedido: EventoTransporteV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EventoTransporteV2Out:
    return await pedir_evento(
        NACIONAL,
        referencia,
        pedido,
        response,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_municipal=emissoes.obter_transporte_municipal(tenant, db),
    )


async def pedir_evento(
    via: Via,
    referencia: str,
    pedido: EventoTransporteV2In,
    response: Response,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_municipal: TransporteSoapAbrasf,
) -> EventoTransporteV2Out:
    # O cancelamento que este pedido gravar é avisado aqui, depois do `evento.registrado`.
    db.info[nfse.AVISO_PELO_V2] = True
    exigir_escopo_de_transmissao(tenant)
    evento_implementado(via.modelo, pedido.tipo)
    definicao = MODELOS[via.modelo].evento(pedido.tipo)
    assert definicao is not None  # conferido acima
    cancelando = pedido.tipo == CANCELAMENTO
    if cancelando:
        dados: Any = conferir_dados(emissoes.CancelamentoIn, pedido.tipo, pedido.dados)
    else:
        dados = conferir_dados(
            emissoes.EventoIn,
            pedido.tipo,
            {"codigo": definicao.codigo, "campos": pedido.dados},
        )
    registro = await registro_obrigatorio(db, tenant, via.modelo, referencia)
    registro_id = registro.id
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2ev:{registro_id}:{pedido.idempotencia}")
    existente = await evento_gravado(db, registro_id, pedido.idempotencia)
    if existente is not None:
        conferir_hash(existente.hash_pedido, hash_pedido)
        if existente.estado != "nao_registrado":
            response.status_code = HTTP_200
            return await _saida_evento(db, existente, ja_existia=True)
        # A autoridade confirmou que não tem este evento: a mesma `idempotencia` transmite de novo.
    # As linhas antes de conferir o estado e o pedido pendente, que outra requisição pode estar gravando.
    fatura, documento = await _fatura(db, registro, travada=True)
    await db.refresh(registro, with_for_update=True)
    estado = await _estado(db, registro, fatura, documento)
    if not evento_cabe(estado, pedido.tipo) or fatura is None or documento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede documento autorizado; estado atual: {estado}",
        )
    anterior = pedido_anterior(existente)
    campos = {"cMotivo": dados.c_motivo, "xMotivo": dados.x_motivo} if cancelando else dados.campos
    try:
        # Antes de gravar o `EventoV2`: o que o leiaute não aceita não fica na linha do tempo.
        if via is MUNICIPAL:
            emissao_municipal.conferir_motivo(dados.c_motivo)
        else:
            eventos_nfse.conferir_pedido(str(definicao.codigo), campos, documento)
    except (ErroDeEventoCatalogo, cancelamento.MotivoInvalido) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    await _exigir_certificado(db, tenant)
    pendente = await db.scalar(
        select(EventoV2.idempotencia).where(
            EventoV2.documento_id == registro_id,
            EventoV2.tipo == pedido.tipo,
            EventoV2.estado == "situacao_incerta",
        )
    )
    if pendente is not None:
        # A NFS-e não tem sequência que separe dois pedidos iguais em voo: o primeiro tem de ser decidido antes.
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=f"há um evento {pedido.tipo} sem desfecho neste documento; reconsulte-o antes de pedir outro",
        )
    evento = existente or EventoV2(
        tenant_id=tenant.id,
        documento_id=registro_id,
        tipo=pedido.tipo,
        idempotencia=pedido.idempotencia,
        hash_pedido=hash_pedido,
    )
    evento.estado = "situacao_incerta"
    # Relógio do banco, o mesmo do pedido que o serviço grava logo depois (`_iniciado`).
    evento.created_at = func.clock_timestamp()
    db.add(evento)
    await db.flush()
    await db.refresh(evento)
    tentativa = evento.created_at
    # Intenção confirmada antes da rede: a queda do processo deixa o evento incerto, reconsultável.
    await db.commit()

    conf = _settings(settings, registro.ambiente)
    argumentos: dict[str, Any] = {"tenant": tenant, "db": db, "settings": conf}
    fatura_id, chave = fatura.id, documento.chave
    falha: HTTPException | None = None
    nao_saiu: Exception | None = None
    try:
        if cancelando:
            await emissoes.cancelar_emissao(
                fatura_id,
                dados,
                transporte_municipal=transporte_municipal,
                **argumentos,
            )
        else:
            await emissoes.registrar_evento(fatura_id, dados, **argumentos)
    except HTTPException as exc:
        if exc.status_code == HTTP_502:
            falha = exc
        else:
            nao_saiu = _recusa_local(exc, str(exc.detail)) if exc.status_code == HTTP_422 else exc
    except ErroDeCliente as exc:
        if exc.extras.get("pode_ter_sido_processada"):
            # O pedido saiu e outra requisição retomou a série: o evento fica incerto, e a reconsulta decide.
            raise
        nao_saiu = exc
    except ErroRotaMunicipal as exc:
        nao_saiu = recusa_do_contrato(exc)
    except CircuitoAberto as exc:
        nao_saiu = ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        )
    if nao_saiu is not None:
        # Recusa local: nada saiu, e a mesma `idempotencia` pode ser corrigida e repetida.
        await db.rollback()
        for objeto in (tenant, registro, evento):
            await db.refresh(objeto)
        # A ordem da reconsulta do evento: a trava do pedido, a fatura, o registro e o pedido.
        await travar(db, tenant.id, f"v2ev:{registro_id}:{pedido.idempotencia}")
        await _fatura(db, registro, travada=True)
        await db.refresh(registro, with_for_update=True)
        await desfazer_se_for_desta(db, evento, anterior, tentativa=tentativa)
        await db.flush()
        await _gravar_estado(db, tenant, registro)
        await db.commit()
        raise nao_saiu

    await _fatura(db, registro, travada=True)
    await db.refresh(registro, with_for_update=True)
    await db.refresh(evento, with_for_update=True)
    detalhe: dict[str, Any] = (
        falha.detail if falha is not None and isinstance(falha.detail, dict) else {}
    )
    incerto = falha is not None and bool(detalhe.get("pode_ter_sido_processada"))
    if evento.estado == "situacao_incerta" and falha is None:
        iniciado = await _iniciado(db, fatura_id, definicao, evento)
        assert iniciado is not None  # o serviço grava o pedido antes de enviar
        linha = await evento_em_voo.registrada(
            db, fatura_id, _passos(definicao), iniciado.sequencia
        )
        if linha is not None:
            await _marcar_registrado(db, tenant, registro, evento, linha)
        # Sem linha, a nota foi cancelada por outro caminho (a substituta): a reconsulta decide este evento.
        await _gravar_estado(db, tenant, registro)
    elif evento.estado == "situacao_incerta" and not incerto:
        evento.estado = "rejeitado"
        evento.rejeicao = _recusa(detalhe) or {"cStat": None, "xMotivo": detalhe.get("resumo")}
        await db.flush()
        await _gravar_estado(db, tenant, registro)
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    else:
        await _gravar_estado(db, tenant, registro)
    await _auditar(
        db,
        tenant,
        registro.modelo,
        acao="evento",
        recurso_tipo="evento_v2",
        chave=chave,
        resultado=evento.estado,
        idempotencia=pedido.idempotencia,
    )
    await db.commit()
    if incerto and evento.estado == "situacao_incerta":
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=f"{via.nome} não confirmou o evento; reconsulte o evento antes de repetir",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from falha
    return await _saida_evento(db, evento, ja_existia=False)


def _passos(definicao: EventoModelo) -> evento_em_voo.Passos:
    if definicao.tipo == CANCELAMENTO:
        return cancelamento_em_voo.PASSOS
    if str(definicao.codigo) == substituicao.EVENTO_CANCELAMENTO_POR_SUBSTITUICAO:
        # Quem registra é a SEFIN, e a trilha o guarda com o nome da troca.
        return evento_em_voo.Passos("", "", "substituicao", "o cancelamento por substituição")
    return evento_em_voo.do_evento(str(definicao.codigo))


async def _iniciado(
    db: AsyncSession, fatura_id: uuid.UUID, definicao: EventoModelo, evento: EventoV2
) -> InvoiceEvent | None:
    """O pedido que o serviço gravou para este `EventoV2`: o primeiro da série depois dele, pelo relógio do banco."""
    linha: InvoiceEvent | None = await db.scalar(
        select(InvoiceEvent)
        .where(
            InvoiceEvent.invoice_id == fatura_id,
            InvoiceEvent.tipo == _passos(definicao).iniciado,
            InvoiceEvent.created_at >= evento.created_at,
        )
        .order_by(InvoiceEvent.created_at)
        .limit(1)
    )
    return linha


async def _enviado_desde(
    db: AsyncSession, fatura_id: uuid.UUID, definicao: EventoModelo, limite: datetime
) -> bool:
    """Algum envio deste evento, pela `/v1` ou por outro pedido, começou depois do `limite` da consulta. O passo inicial da
    série é gravado antes da rede, com a hora do banco."""
    return bool(
        await db.scalar(
            select(func.count())
            .select_from(InvoiceEvent)
            .where(
                InvoiceEvent.invoice_id == fatura_id,
                InvoiceEvent.tipo == _passos(definicao).iniciado,
                InvoiceEvent.created_at >= limite,
            )
        )
    )


@router.post(
    "/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    response_model=EventoTransporteV2Out,
    summary="Pergunta à SEFIN por um evento incerto e grava o veredito com prova (nunca reenvia)",
    responses={404: {"description": "Referência ou evento inexistente para este tenant"}},
)
async def reconsultar_evento_nfse_v2(
    referencia: str,
    idempotencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EventoTransporteV2Out:
    """ONB-040: a SEFIN devolve o XML do evento → `registrado`; diz que não o tem e a transmissão já terminou →
    `nao_registrado` (a mesma `idempotencia` pode ir de novo); qualquer outra resposta mantém `situacao_incerta`."""
    return await reconsultar_evento(
        NACIONAL, referencia, idempotencia, tenant=tenant, db=db, settings=settings
    )


async def reconsultar_evento(
    via: Via,
    referencia: str,
    idempotencia: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> EventoTransporteV2Out:
    # O cancelamento que este pedido gravar é avisado aqui, depois do `evento.registrado`.
    db.info[nfse.AVISO_PELO_V2] = True
    registro = await registro_obrigatorio(db, tenant, via.modelo, referencia)
    await travar(db, tenant.id, f"v2ev:{registro.id}:{idempotencia}")
    evento = await evento_obrigatorio(db, registro, idempotencia)
    if evento.estado != "situacao_incerta":
        return await _saida_evento(db, evento, ja_existia=True)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    definicao = MODELOS[via.modelo].evento(evento.tipo)
    fatura, documento = await _fatura(db, registro)
    # Evento só é gravado para documento autorizado, com tipo do catálogo do modelo.
    assert definicao is not None
    assert fatura is not None and documento is not None and documento.chave is not None
    iniciado = await _iniciado(db, fatura.id, definicao, evento)
    conf = _settings(settings, registro.ambiente)
    limite = await limite_da_ausencia(db)
    await db.commit()
    linha: InvoiceEvent | None = None
    # A SEFIN responde pelo evento; o município, pela nota: só a nota ativa prova que o cancelamento não valeu.
    ausente = True
    try:
        if iniciado is not None and transporte_municipal is not None:
            linha, ausente = await emissao_municipal.reconsultar_cancelamento(
                db,
                tenant,
                fatura,
                documento,
                iniciado=iniciado,
                transporte=transporte_municipal,
                settings=conf,
            )
        elif iniciado is not None:
            linha = await eventos_nfse.reconsultar(
                db,
                tenant,
                fatura,
                documento,
                iniciado=iniciado,
                adapter=_adaptador(conf, fatura),
                settings=conf,
            )
    except ErroSefin as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta do evento sem resposta conclusiva da SEFIN ({exc.tipo.value})",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    except eventos_nfse.ErroDeEvento as exc:
        raise _recusa_local(exc, str(exc)) from exc

    fatura, documento = await _fatura(db, registro, travada=True)
    await db.refresh(registro, with_for_update=True)
    await reler_pedido(db, evento)
    assert fatura is not None and documento is not None
    if evento.estado != "situacao_incerta":
        # Outra requisição decidiu enquanto esta esperava a resposta (e já avisou).
        await db.commit()
        return await _saida_evento(db, evento, ja_existia=True)
    if linha is not None:
        await _marcar_registrado(db, tenant, registro, evento, linha)
        await _gravar_estado(db, tenant, registro)
    elif (
        ausente
        and evento.created_at < limite
        and not await _enviado_desde(db, fatura.id, definicao, limite)
    ):
        evento.estado = "nao_registrado"
        await db.flush()
        await _gravar_estado(db, tenant, registro)
    await _auditar(
        db,
        tenant,
        registro.modelo,
        acao="evento.reconsultar",
        recurso_tipo="evento_v2",
        chave=documento.chave,
        resultado=evento.estado,
        idempotencia=idempotencia,
    )
    await db.commit()
    return await _saida_evento(db, evento, ja_existia=False)


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoTransporteV2Out],
    summary="Linha do tempo de eventos com prova",
)
async def listar_eventos_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[EventoTransporteV2Out]:
    return await listar_eventos(db, await registro_obrigatorio(db, tenant, MODELO, referencia))


async def listar_eventos(db: AsyncSession, registro: DocumentoV2) -> list[EventoTransporteV2Out]:
    eventos = await db.scalars(
        select(EventoV2)
        .where(EventoV2.documento_id == registro.id)
        .order_by(EventoV2.created_at, EventoV2.id)
    )
    return [await _saida_evento(db, item, ja_existia=False) for item in eventos.all()]


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento da NFS-e como a SEFIN o devolveu",
    response_class=Response,
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento_nfse_v2(
    referencia: str,
    tipo: str,
    sequencia: Sequencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    return await xml_do_evento(db, registro, tipo, sequencia)


async def xml_do_evento(
    db: AsyncSession, registro: DocumentoV2, tipo: str, sequencia: int
) -> Response:
    fatura, _ = await _fatura(db, registro)
    definicao = MODELOS[ModeloV2(registro.modelo)].evento(tipo)
    linha = (
        await evento_em_voo.registrada(db, fatura.id, _passos(definicao), sequencia)
        if fatura is not None and definicao is not None
        else None
    )
    if linha is None or not linha.xml_evento:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
        )
    return com_sha(linha.xml_evento.encode("utf-8"), "application/xml")


__all__ = ["acompanhar_fatura", "em_voo", "estado_de", "faturas", "router"]
