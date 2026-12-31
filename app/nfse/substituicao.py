"""Substituição de NFS-e nacional: uma DPS nova com o grupo `subst` (leiautes 1.01 e 1.02).

**Como funciona, pela fonte.** O emitente envia uma DPS comum com `subst/chSubstda` (a chave da nota antiga),
`cMotivo` e, se for o caso, `xMotivo`. O Sistema Nacional gera a substituta e, no mesmo processamento, cancela a
antiga com o evento 105102 "Cancelamento de NFS-e por Substituição", que **ele** registra: no Anexo II v1.02
(`F-NFSE-ANEXO-II-V1.02-20261208`, aba "TIPO EVENTOS DE NFSe", linha 3) o autor do 105102 é "MEmis" (município
emissor), não o emitente, e o `cMotivo`/`xMotivo` do evento são "obtidos do campo da DPS" (aba "LEIAUTE
EVENTO_PED.REG.EVENTO", linhas 31 e 32). As Perguntas Frequentes v1.5 (`F-FAQ-NFSE-V1.5`, 10.1 e 10.5) dizem o
mesmo: o cancelamento é efeito automático da substituição. Por isso o motor **nunca** envia o 105102.

**Quando cabe** (Anexo I v1.02, `F-NFSE-ANEXO-I-V1.02-20261210`, aba "RN DPS_NFS-e 1.02", linhas 183 a 205). O que dá
para saber aqui é recusado antes de reservar número, com o código da regra:

- só NFS-e nacional autorizada e não cancelada (E0046), sem confirmação de serviço registrada (E0070/E0072);
- mesmo município emissor e mesmo emitente da nota antiga (E0042) e mesmo ambiente (E0065: o da nota);
- quem emite não muda de papel (`tpEmit`): a nota do serviço comprado do exterior não vira nota de serviço prestado;
- `cMotivo` do `TSCodJustSubst` e `xMotivo` obrigatório com 99 (E0078);
- prazo (E0050): o município parametriza até **2 anos** (aba "LEIAUTE DPS_NFS-e 1.02", linha 121); 01 e 02 não
  têm prazo. Aqui só se recusa o que passa do teto de 2 anos: o prazo menor de cada município é dele (E0050);
- campos que não mudam (E0059 a E0064), conforme o regime da nota antiga e o da substituta: a competência sempre;
  `cTribNac`, `cTribMun` e `cLocPrestacao` quando a substituta é de não optante; o tomador identificado e `vServ`
  quando é do Simples. O que depende de parâmetro do município (E0056, E0058, E0066, E0074) fica com a SEFIN.

**Queda de rede no meio.** A substituta nasce como fatura nova, `PROCESSANDO`, com o evento `envio_iniciado` (id da
DPS e a nota substituída), gravada **antes** da rede, como a NF-e. Interrompido o envio, a reconciliação
(`POST /v1/emissoes/{id}/reconciliar` ou o varredor) consulta a DPS antes de qualquer reenvio. Enquanto houver
substituta sem desfecho, outra substituição da mesma nota é recusada: não há segunda substituta. A antiga só vira
`CANCELADA` quando a substituta está autorizada **e** traz `subst/chSubstda` com a chave dela; nunca antes.

**Travas.** Nenhuma atravessa a rede (`app/db/documento_travado.py`): a SEFIN responde primeiro e o desfecho é
gravado depois da releitura com trava, na ordem substituta e depois substituída (a mesma da reconciliação).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contrato_v2.nfse import ConteudoNfseV2In
from app.core.ambiente import tp_amb
from app.core.config import Settings
from app.core.transmissao import MODELO_NFSE_NACIONAL, exigir_producao_habilitada
from app.core.xml_seguro import XmlComDtd, ler_xml_externo
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import evento_em_voo, grupos_nt009, pedido_v2, tentativa
from app.nfse.adapter import RespostaEmissao, SefinAdapter
from app.nfse.competencia import mes
from app.nfse.constants import FUSO_BR, GRUPO_DO_EMITENTE
from app.nfse.dps import (
    MOTIVOS_SUBSTITUICAO,
    DpsInput,
    ErroDps,
    Substituicao,
    dps_para_bytes,
    extrair_id,
)
from app.nfse.emissao_municipal import eh_municipal
from app.nfse.errors import ErroSefin
from app.nfse.executor import em_thread
from app.nfse.factory import cliente_sefin
from app.nfse.leiaute import perfil, versao_para_emissao
from app.nfse.schemas import SubstituicaoIn
from app.nfse.servico import (
    ErroDeEmissao,
    RepresentacaoNaoAutorizada,
    RotaNaoPermitida,
    _conferir_configuracao,
    _conferir_indicador_operacao,
    _config_do_tenant,
    _data_da_emissao,
    _decidir_procuracao,
    _notificar_autorizacao,
    _persistir_autorizacao,
    _registrar_evento,
    _registrar_falha,
    _reler,
    _reservar_numero_dps_no_banco,
    _tentar_recuperar,
    aplicar_grupos,
    como_ambiguo,
    decidir_rota_da_emissao,
    documento_autorizado,
    entrada_da_dps,
    sem_veredito_da_sefin,
)
from app.nfse.signer import ErroAssinatura, assinar_dps
from app.nfse.simulada import adapter_da_nota, conferir_substituicao
from app.tax import auditoria_service, integracao_emissao
from notasbr.cadastros import normalizar_cnpj
from notasbr.xml_util import navegar, texto_em

logger = logging.getLogger(__name__)

#: Código do evento que o Sistema Nacional registra na nota substituída.
EVENTO_CANCELAMENTO_POR_SUBSTITUICAO = "105102"
#: Motivos sem prazo (E0050): desenquadramento e enquadramento no Simples Nacional.
MOTIVOS_SEM_PRAZO = frozenset({"01", "02"})
#: Teto do prazo parametrizável (Anexo I v1.02, "LEIAUTE DPS_NFS-e 1.02", linha 121: "Prazo máximo parametrizável é
#: 2 anos"). Dois anos de calendário têm no máximo 731 dias: com 731 o motor nunca recusa o que a SEFIN aceitaria.
PRAZO_MAXIMO = timedelta(days=731)
#: Manifestações que impedem a substituição (E0070 confirmação, E0072 confirmação tácita).
CONFIRMACOES = ("evento_202201", "evento_203202", "evento_204203", "evento_205204")


class SubstituicaoInvalida(ErroDeEmissao):
    """A nota não está em estado de ser substituída: o pedido conflita com o estado gravado."""


class SubstituicaoRecusada(ErroDeEmissao):
    """O pedido viola uma regra do Anexo I que se confere aqui (campos que não mudam, motivo)."""


def payload_da_substituicao(original_id: uuid.UUID, dados: SubstituicaoIn) -> dict[str, Any]:
    """Identidade do pedido para a idempotência: o corpo **e a fatura substituída**.

    A mesma `Idempotency-Key` com o mesmo corpo em outra fatura é outro pedido (409), nunca a substituta da
    primeira devolvida como sucesso.
    """
    return {**dados.model_dump(mode="json"), "substitui_invoice_id": str(original_id)}


@dataclass(frozen=True, slots=True)
class NotaOriginal:
    """O que a substituição precisa da nota antiga, lido da DPS dentro da NFS-e autorizada."""

    c_loc_emi: str | None
    #: 1 prestador, 2 tomador, 3 intermediário.
    tp_emit: str
    #: CNPJ ou CPF de quem emitiu a DPS: o prestador ou, na importação de serviço, o tomador ou o intermediário.
    emitente: str | None
    op_simp_nac: str | None
    tomador: str | None
    v_serv: Decimal | None
    c_trib_nac: str | None
    c_trib_mun: str | None
    c_loc_prestacao: str | None
    d_compet: date
    gerada_em: datetime


def ler_original(documento: FiscalDocument) -> NotaOriginal:
    """A DPS da nota antiga: a que veio dentro da NFS-e (`infNFSe/DPS/infDPS`) ou, sem ela, a DPS assinada."""
    inf = None
    gerada_em = documento.emitido_em or documento.created_at
    for xml, caminho in (
        (documento.xml_autorizado, "infNFSe/DPS/infDPS"),
        (documento.xml_assinado, "infDPS"),
    ):
        if not xml:
            continue
        try:
            raiz = ler_xml_externo(xml.encode("utf-8"))
        except (etree.XMLSyntaxError, XmlComDtd):
            continue
        inf = navegar(raiz, caminho)
        if inf is not None:
            gerada_em = _data_hora(texto_em(raiz, "infNFSe/dhProc")) or gerada_em
            break
    competencia = texto_em(inf, "dCompet")
    if inf is None or not competencia:
        raise SubstituicaoInvalida(
            "a NFS-e substituída não tem a DPS legível guardada (competência, prestador e serviço): sem ela não "
            "dá para conferir as regras da substituição"
        )
    valor = texto_em(inf, "valores/vServPrest/vServ")
    tp_emit = texto_em(inf, "tpEmit") or "1"
    quem = GRUPO_DO_EMITENTE.get(tp_emit, "prest")
    return NotaOriginal(
        c_loc_emi=texto_em(inf, "cLocEmi"),
        tp_emit=tp_emit,
        emitente=texto_em(inf, f"{quem}/CNPJ") or texto_em(inf, f"{quem}/CPF"),
        op_simp_nac=texto_em(inf, "prest/regTrib/opSimpNac"),
        tomador=texto_em(inf, "toma/CNPJ")
        or texto_em(inf, "toma/CPF")
        or texto_em(inf, "toma/NIF"),
        v_serv=Decimal(valor) if valor else None,
        c_trib_nac=texto_em(inf, "serv/cServ/cTribNac"),
        c_trib_mun=texto_em(inf, "serv/cServ/cTribMun"),
        c_loc_prestacao=texto_em(inf, "serv/locPrest/cLocPrestacao"),
        d_compet=date.fromisoformat(competencia),
        gerada_em=gerada_em if gerada_em.tzinfo else gerada_em.replace(tzinfo=UTC),
    )


def _data_hora(valor: str | None) -> datetime | None:
    """`dhProc` da NFS-e (`TSDateTimeUTC`); ilegível ou ausente, `None` (vale a data em que o motor a gravou)."""
    try:
        return datetime.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def _agora() -> datetime:
    """Momento da substituição: `dhEmi` da DPS, versão do leiaute e prazo. A competência é a da substituída."""
    return datetime.now(FUSO_BR)


def _documento(valor: str | None) -> str:
    return normalizar_cnpj(valor or "")


def tomador_da_dps(entrada: DpsInput) -> str | None:
    """Como a DPS identifica o tomador (CNPJ, CPF ou NIF), que é o que E0060, E0061 e E0063 comparam."""
    tomador = entrada.tomador
    return None if tomador is None else (tomador.documento or tomador.nif)


def conferir_campos_fixos(
    original: NotaOriginal,
    *,
    op_simp_nac: str,
    tomador: str | None,
    valor: Decimal,
    c_trib_nac: str,
    c_trib_mun: str | None,
    c_loc_prestacao: str | None,
) -> None:
    """Regras E0059 a E0064: o que não pode mudar depende do regime da nota antiga e do da substituta.

    Regime da nota antiga desconhecido (DPS sem `opSimpNac`) não decide nada: a SEFIN confere.
    """
    if original.op_simp_nac is None:
        return
    nao_optante = op_simp_nac == "1"
    if original.op_simp_nac == "1":
        regra = "E0059" if nao_optante else "E0060"
    elif original.op_simp_nac == "2":
        regra = "E0062" if nao_optante else "E0061"
    else:
        regra = "E0064" if nao_optante else "E0063"
    mudou: list[str] = []
    if nao_optante:
        if original.c_trib_nac not in (None, c_trib_nac):
            mudou.append("cTribNac")
        # E0062 (nota antiga de MEI) não fixa o código municipal; E0059 e E0064 fixam.
        if regra != "E0062" and (original.c_trib_mun or None) != (c_trib_mun or None):
            mudou.append("cTribMun")
        if original.c_loc_prestacao not in (None, c_loc_prestacao):
            mudou.append("cLocPrestacao")
    else:
        if original.tomador and _documento(original.tomador) != _documento(tomador):
            mudou.append("tomador")
        if original.v_serv is not None and original.v_serv != valor:
            mudou.append("vServ")
    if mudou:
        raise SubstituicaoRecusada(
            f"{regra}: a substituta não pode alterar {', '.join(mudou)} da NFS-e substituída nesta combinação de "
            f"regime (opSimpNac {original.op_simp_nac} na substituída, {op_simp_nac} na substituta), conforme o "
            "Anexo I v1.02"
        )


def _conferir_quem_emite(nota: NotaOriginal, conteudo: ConteudoNfseV2In | None) -> None:
    """A substituta tem o `tpEmit` da nota antiga. O corpo da `/v1` não tem o campo: é sempre o prestador."""
    tp_emit = "1" if conteudo is None else conteudo.documento.tpEmit
    if nota.tp_emit == tp_emit:
        return
    orientacao = (
        ": o corpo da /v1 só emite como prestador; substitua a importação de serviço em POST "
        "/v2/nfse-nacional/documentos/{referencia}/substituicao"
        if conteudo is None
        else ": cancele a nota e emita outra"
    )
    raise SubstituicaoRecusada(
        f"a substituição não muda quem emite a NFS-e (tpEmit {nota.tp_emit} na substituída, {tp_emit} na substituta)"
        f"{orientacao}"
    )


def validar_motivo(dados: SubstituicaoIn) -> None:
    """`cMotivo` do `TSCodJustSubst` e `xMotivo` obrigatório com 99 (E0078)."""
    if dados.codigo_cancelamento not in MOTIVOS_SUBSTITUICAO:
        raise SubstituicaoRecusada(
            "NFS-e nacional: `codigo_cancelamento` é o cMotivo da substituição (01, 02, 03, 04, 05 ou 99); "
            f"recebeu {dados.codigo_cancelamento!r}"
        )
    if dados.codigo_cancelamento == "99" and not (dados.motivo or "").strip():
        raise SubstituicaoRecusada("E0078: `codigo_cancelamento` 99 exige `motivo` (xMotivo)")


async def substituta_pendente(sessao: AsyncSession, original: Invoice) -> bool:
    """Já há substituta desta nota sem desfecho (`PROCESSANDO`) ou com a troca ainda a confirmar?"""
    achado = await sessao.scalar(
        select(InvoiceEvent.id)
        .join(Invoice, Invoice.id == InvoiceEvent.invoice_id)
        .where(
            InvoiceEvent.tenant_id == original.tenant_id,
            InvoiceEvent.tipo.in_(("timeout_ambiguo", "envio_iniciado")),
            InvoiceEvent.requisicao["substitui"]["invoice_id"].astext == str(original.id),
            Invoice.status == StatusFatura.PROCESSANDO,
        )
        .limit(1)
    )
    return achado is not None or await confirmacao_aberta(sessao, original.id) is not None


async def confirmacao_aberta(sessao: AsyncSession, original_id: uuid.UUID) -> dict[str, Any] | None:
    """O vínculo `substituicao_a_confirmar` da nota que nenhuma reconciliação resolveu ainda, ou `None`.

    A substituta foi autorizada sem trazer a chave desta nota: a troca pode ter acontecido. Enquanto ninguém prova
    que sim (evento `substituicao`, e a nota vira `CANCELADA`) ou que não (`substituicao_nao_ocorreu`), uma segunda
    substituição poderia gerar a segunda substituta: fica bloqueada. As duas provas fecham o vínculo.
    """
    eventos = (
        (
            await sessao.execute(
                select(InvoiceEvent)
                .where(
                    InvoiceEvent.invoice_id == original_id,
                    InvoiceEvent.tipo.in_(
                        ("substituicao_a_confirmar", "substituicao_nao_ocorreu", "substituicao")
                    ),
                )
                .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
            )
        )
        .scalars()
        .all()
    )
    abertos: dict[str, dict[str, Any]] = {}
    for evento in eventos:
        vinculo_evento = dict(evento.requisicao or {})
        substituta = str(vinculo_evento.get("substituta_invoice_id"))
        if evento.tipo == "substituicao_a_confirmar":
            abertos[substituta] = vinculo_evento
        else:
            abertos.pop(substituta, None)
    return next(iter(abertos.values()), None)


async def _documento_nacional(
    sessao: AsyncSession, tenant: Tenant, original: Invoice
) -> FiscalDocument:
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.invoice_id == original.id,
            FiscalDocument.chave.is_not(None),
        )
    )
    if documento is None or documento.tipo_documento is not TipoDocumento.NFSE:
        raise SubstituicaoInvalida("a fatura não tem NFS-e autorizada para substituir")
    if eh_municipal(documento):
        raise SubstituicaoInvalida(
            "NFS-e municipal ABRASF 2.04: a substituição dela é `SubstituirNfse` no município, não a DPS nacional"
        )
    return documento


async def _conferir_estado(
    sessao: AsyncSession,
    tenant: Tenant,
    original: Invoice,
    agora: datetime,
    nota: NotaOriginal,
    motivo: str,
) -> None:
    if original.status is not StatusFatura.AUTORIZADA:
        raise SubstituicaoInvalida(
            f"fatura {original.status.value}: só NFS-e autorizada e não cancelada pode ser substituída (E0046)"
        )
    if await substituta_pendente(sessao, original):
        raise SubstituicaoInvalida(
            "já há uma substituta desta NFS-e sem desfecho do autorizador ou com a troca ainda a confirmar: "
            "reconcilie a substituta em POST /v1/emissoes/{id}/reconciliar antes de pedir outra"
        )
    confirmada = await sessao.scalar(
        select(InvoiceEvent.tipo)
        .where(InvoiceEvent.invoice_id == original.id, InvoiceEvent.tipo.in_(CONFIRMACOES))
        .limit(1)
    )
    if confirmada is not None:
        raise SubstituicaoInvalida(
            f"E0070/E0072: a NFS-e tem manifestação de confirmação registrada ({confirmada}) e não pode ser "
            "substituída"
        )
    if motivo not in MOTIVOS_SEM_PRAZO and agora - nota.gerada_em > PRAZO_MAXIMO:
        raise SubstituicaoInvalida(
            "E0050: a NFS-e foi gerada há mais de 2 anos, o prazo máximo de substituição; só os motivos 01 e 02 "
            "(Simples Nacional) não têm prazo"
        )


def _competencia(nota: NotaOriginal, dados: SubstituicaoIn) -> str:
    competencia = mes(nota.d_compet)
    if dados.data_competencia not in (None, nota.d_compet):
        raise SubstituicaoRecusada(
            f"a substituta mantém a data de competência da NFS-e substituída ({nota.d_compet.isoformat()}); recebeu "
            f"{dados.data_competencia} (regras E0059 a E0064)"
        )
    if dados.competencia not in (None, competencia):
        raise SubstituicaoRecusada(
            f"a substituta mantém a competência da NFS-e substituída ({competencia}); recebeu "
            f"{dados.competencia} (regras E0059 a E0064)"
        )
    return competencia


async def _prestador(
    sessao: AsyncSession,
    tenant: Tenant,
    config: TenantFiscalConfig,
    nova: Invoice,
    certificado_cnpj: str | None,
) -> str:
    """Quem responde pela nota; certificado de outro CNPJ só com procuração vigente (ADR-016), como na emissão."""
    prestador = (getattr(config, "cnpj_prestador", None) or "").strip() or certificado_cnpj or ""
    if normalizar_cnpj(prestador) != normalizar_cnpj(certificado_cnpj or ""):
        procuracao = await _decidir_procuracao(
            sessao,
            tenant_id=tenant.id,
            outorgante=prestador,
            procurador=certificado_cnpj or "",
            data_emissao=_data_da_emissao(nova),
        )
        if not procuracao.permite:
            raise RepresentacaoNaoAutorizada(procuracao.motivo, situacao=procuracao.situacao.value)
    return prestador


async def substituir(
    sessao: AsyncSession,
    tenant: Tenant,
    original: Invoice,
    dados: SubstituicaoIn,
    *,
    chave: str,
    settings: Settings,
    adapter: SefinAdapter | None = None,
) -> Invoice:
    """Emite a substituta de `original` e, confirmada a troca pela SEFIN, marca `original` como `CANCELADA`.

    Levanta `SubstituicaoInvalida`, `SubstituicaoRecusada`, `ErroDeEmissao` e `RepresentacaoNaoAutorizada` para o
    que impede o envio (nada foi gravado: o chamador desfaz) e `ErroSefin` para a recusa ou o desfecho ambíguo da
    SEFIN (a substituta já está gravada, `REJEITADA` ou `PROCESSANDO`: o chamador confirma).
    """
    documento = await _documento_nacional(sessao, tenant, original)
    assert documento.chave is not None  # `_documento_nacional` só devolve documento com chave
    chave_original = documento.chave
    validar_motivo(dados)
    await conferir_substituicao(sessao, original, chave)
    adapter = await adapter_da_nota(sessao, original, adapter)
    nota = ler_original(documento)
    # Prazo, versão e estrutura pelo instante real; o `dhEmi` do pedido v2 só vai no campo.
    agora = _agora()
    conteudo = dados.dps if isinstance(dados, pedido_v2.SubstituicaoDoPedidoIn) else None
    await _conferir_estado(sessao, tenant, original, agora, nota, dados.codigo_cancelamento)
    _conferir_quem_emite(nota, conteudo)
    competencia = _competencia(nota, dados)

    config = await _config_do_tenant(
        sessao, tenant.id, documento.ambiente, nota.c_loc_emi, preferir_cnpj=nota.emitente
    )
    # A mesma decisão de rota da emissão (`decidir_rota_da_emissao`).
    rota = decidir_rota_da_emissao(
        config,
        nota.d_compet,
        agora.date(),
        declarado=None if conteudo is None else pedido_v2.regime(conteudo),
        pedida=None,
    )
    regime, decisao = rota.regime, rota.decisao
    if decisao.rota != "nacional" or not decisao.permitido:
        raise RotaNaoPermitida(
            f"a substituição nacional exige a rota nacional para o município {config.municipio_ibge}: "
            f"{decisao.motivo}",
            pendencia=decisao.pendencia,
        )
    exigir_producao_habilitada(tenant, modelo=MODELO_NFSE_NACIONAL, ambiente=documento.ambiente)
    versao = versao_para_emissao(
        config.ambiente, agora, preferencia_producao=settings.nfse_versao_leiaute_producao
    )
    if not perfil(versao).chave_valida(chave_original):
        raise SubstituicaoInvalida(
            f"a chave da NFS-e substituída não cabe no chSubstda do leiaute {versao.value}, em que a DPS sairia "
            "(TSChaveNFSe)"
        )
    if conteudo is None:
        _conferir_configuracao(config, regime, nota.d_compet, agora.date())
    else:
        _conferir_indicador_operacao(pedido_v2.c_ind_op(conteudo), nota.d_compet)

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise ErroDeEmissao(
            "nenhum certificado A1 ativo: a DPS substituta precisa ser assinada por quem responde pela nota"
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="substituicao", settings=settings
    )

    nova = Invoice(
        tenant_id=tenant.id,
        idempotency_key=chave,
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=documento.ambiente,
        valor_servico=dados.valor,
        valor_desconto=dados.desconto(),
        descricao_servico=dados.descricao,
        competencia=competencia,
        tomador_documento=dados.tomador_documento,
        tomador_nome=dados.tomador_nome,
        tomador_email=str(dados.tomador_email) if dados.tomador_email else None,
        referencia_externa=dados.referencia_externa,
        payload=payload_da_substituicao(original.id, dados),
    )
    prestador = await _prestador(sessao, tenant, config, nova, certificado.cnpj)
    # E0042: a chave da substituída tem o município e a inscrição do emitente desta DPS.
    if nota.emitente is None or _documento(nota.emitente) != _documento(prestador):
        raise SubstituicaoRecusada(
            "E0042: a substituta tem de ser emitida pelo mesmo emitente da NFS-e substituída"
        )

    sessao.add(nova)
    await sessao.flush()
    laudo = integracao_emissao.da_emissao(
        emitente={"uf": None},
        tomador=({"documento": nova.tomador_documento} if nova.tomador_documento else None),
        servico={"valor": nova.valor_servico, "municipio_ibge": config.municipio_ibge},
        resultado={},
        data_emissao=agora.date(),
        trace_id=nova.id,
    )
    await auditoria_service.registrar(sessao, tenant_id=tenant.id, laudo=laudo, invoice_id=nova.id)

    numero = await _reservar_numero_dps_no_banco(sessao, config)
    entrada = entrada_da_dps(
        nova,
        config,
        numero_dps=numero,
        prestador_cnpj=prestador,
        settings=settings,
        agora=agora,
        versao_leiaute=versao,
        d_compet=nota.d_compet,
        regime=regime,
    )
    entrada.substituicao = Substituicao(
        chave=chave_original, c_motivo=dados.codigo_cancelamento, x_motivo=dados.motivo
    )
    conferir_campos_fixos(
        nota,
        op_simp_nac=entrada.prestador.op_simp_nac,
        tomador=tomador_da_dps(entrada),
        valor=Decimal(nova.valor_servico),
        c_trib_nac=entrada.c_trib_nac,
        c_trib_mun=entrada.c_trib_mun,
        c_loc_prestacao=entrada.c_loc_prestacao,
    )
    grupos = grupos_nt009.do_payload(nova.payload)
    try:
        if grupos.tem_grupos():
            aplicar_grupos(entrada, grupos)
        dps_assinada = assinar_dps(dps_para_bytes(entrada), certificado)
    except (ErroDps, ErroAssinatura) as exc:
        raise ErroDeEmissao(str(exc)) from exc
    id_dps = extrair_id(dps_assinada)

    substitui = {"invoice_id": str(original.id), "chave": chave_original}
    requisicao = {
        "id_dps": id_dps,
        "numero_dps": numero,
        "serie": str(config.serie_dps or 1),
        "ambiente": config.ambiente.value,
        "versao_leiaute": versao.value,
        "substitui": substitui,
    }
    nova.status = StatusFatura.PROCESSANDO
    await _registrar_evento(
        sessao,
        nova,
        "envio_iniciado",
        status="enviando",
        mensagem="substituição: intenção gravada antes do envio à SEFIN",
        requisicao=requisicao,
        # A DPS enviada: a reconciliação grava a substituta com ela, e a prova confere o prestador nela (ONB-031).
        xml=dps_assinada.decode("utf-8", errors="replace"),
    )
    # Commit ANTES da rede: interrompido o envio, a substituta (PROCESSANDO, com a DPS e a nota que ela substitui)
    # existe e bloqueia outra substituição da mesma nota; a reconciliação consulta a DPS antes de qualquer reenvio.
    await sessao.commit()

    cliente = cliente_sefin(adapter, settings, config.ambiente, certificado, versao)
    resposta: RespostaEmissao | None = None
    erro: ErroSefin | None = None
    evento_xml: bytes | None = None
    try:
        try:
            resposta = await em_thread(cliente.emitir, dps_assinada)
        except ErroSefin as falha:
            erro = falha
            if sem_veredito_da_sefin(falha) and id_dps:
                resposta = await _tentar_recuperar(cliente, id_dps, falha)
        if resposta is not None:
            evento_xml = await evento_da_substituicao(cliente, chave_original)
    finally:
        if adapter is None:
            cliente.fechar()

    # Releitura com trava DEPOIS da rede, substituta e depois substituída: a reconciliação pode ter fechado a troca
    # enquanto a resposta não chegava, e a resposta atrasada não a desfaz nem grava segundo documento. Se ela encerrou a
    # substituta sem nota (`E2404`) e a nota chegou, a nota existe e é gravada, como na emissão comum.
    nova = await _reler(sessao, tenant, nova.id)
    if nova.status is not StatusFatura.PROCESSANDO:
        logger.warning(
            "substituicao_resposta_atrasada",
            extra={"invoice_id": str(nova.id), "status": nova.status.value},
        )
        if await documento_autorizado(sessao, nova) is not None:
            return nova
        if resposta is None:
            raise tentativa.concluida_por_outra()
    if resposta is None:
        assert erro is not None  # sem resposta só se a emissão levantou
        if sem_veredito_da_sefin(erro):
            erro = como_ambiguo(erro)
            await _registrar_evento(
                sessao,
                nova,
                "timeout_ambiguo",
                status=erro.tipo.value,
                mensagem=str(erro),
                resposta=erro.as_dict(),
                requisicao=requisicao,
            )
        else:
            await _registrar_falha(sessao, nova, erro)
        raise erro
    if erro is not None:
        logger.warning(
            "substituicao_recuperada_apos_timeout",
            extra={"invoice_id": str(nova.id), "chave": resposta.chave_acesso},
        )
    await concluir(
        sessao,
        tenant,
        nova,
        resposta=resposta,
        dps_assinada=dps_assinada,
        substitui=substitui,
        evento_xml=evento_xml,
    )
    return nova


async def evento_da_substituicao(cliente: SefinAdapter, chave: str) -> bytes | None:
    """O evento 105102 que a SEFIN registrou na nota substituída, como prova; `None` se não veio."""
    try:
        return await em_thread(
            cliente.consultar_evento, chave, EVENTO_CANCELAMENTO_POR_SUBSTITUICAO, 1
        )
    except ErroSefin as erro:
        logger.warning(
            "substituicao_evento_nao_consultado", extra={"chave": chave, "erro": erro.tipo.value}
        )
        return None


_SEM_SUBST = ""


def _subst_da_substituta(nfse_xml: bytes, chave_substituta: str) -> str | None:
    """`chSubstda` de uma NFS-e **válida e desta chave**; `""` se ela de fato não traz `subst`; `None` se não dá
    para afirmar nada (XML vazio ou ilegível, de outra chave, sem a DPS dentro)."""
    try:
        raiz = ler_xml_externo(nfse_xml)
    except (etree.XMLSyntaxError, XmlComDtd, ValueError):
        return None
    inf = navegar(raiz, "infNFSe")
    if (
        inf is None
        or inf.get("Id") != f"NFS{chave_substituta}"
        or navegar(inf, "DPS/infDPS") is None
    ):
        return None
    return texto_em(inf, "DPS/infDPS/subst/chSubstda") or _SEM_SUBST


def _evento_da_troca(
    evento_xml: bytes | None, chave_antiga: str, chave_substituta: str, ambiente: str
) -> bool | None:
    """O 105102 respondido: `False` sem evento, `True` se prova esta troca (`evento_em_voo.conferir_prova`), `None` se
    não prova nada. `ambiente` é o `tpAmb` da nota."""
    if evento_xml is None:
        return False
    try:
        campos = evento_em_voo.conferir_prova(
            evento_xml,
            chave=chave_antiga,
            codigo=EVENTO_CANCELAMENTO_POR_SUBSTITUICAO,
            sequencia=1,
            tp_amb=ambiente,
        )
    except evento_em_voo.EventoSemProva:
        return None
    return campos.get("chSubstituta") == chave_substituta or None


def desfecho_da_troca(
    nfse_xml: bytes,
    evento_xml: bytes | None,
    *,
    chave_antiga: str,
    chave_substituta: str,
    ambiente: str,
) -> bool | None:
    """`True` a troca aconteceu, `False` provadamente não, `None` inconclusivo (nada muda).

    Negativa só com as duas provas: a NFS-e válida da substituta sem `subst` **e** a consulta de eventos da antiga
    respondida sem o 105102. Qualquer leitura que não afirma nada é inconclusiva.
    """
    subst = _subst_da_substituta(nfse_xml, chave_substituta)
    evento = _evento_da_troca(evento_xml, chave_antiga, chave_substituta, ambiente)
    if subst == chave_antiga or evento is True:
        return True
    if subst == _SEM_SUBST and evento is False:
        return False
    return None


def substituida_na_nota(nfse_xml: bytes) -> str | None:
    """`subst/chSubstda` da NFS-e substituta: a chave que a SEFIN registrou como substituída."""
    try:
        raiz = ler_xml_externo(nfse_xml)
    except (etree.XMLSyntaxError, XmlComDtd):
        return None
    return texto_em(raiz, "infNFSe/DPS/infDPS/subst/chSubstda")


async def concluir(
    sessao: AsyncSession,
    tenant: Tenant,
    nova: Invoice,
    *,
    resposta: RespostaEmissao,
    dps_assinada: bytes,
    substitui: dict[str, Any],
    evento_xml: bytes | None,
) -> None:
    """Grava a substituta autorizada e, com a substituída travada, o efeito nela.

    `nova` vem relida com trava e sem nota gravada. A substituída só vira `CANCELADA` se a NFS-e substituta traz a
    chave dela em `subst/chSubstda`: é a SEFIN dizendo que a troca aconteceu (o cancelamento é parte do mesmo
    processamento). Sem isso, ela fica `AUTORIZADA` com `substituicao_a_confirmar`, e nada é inventado.
    """
    documento_novo = await _persistir_autorizacao(
        sessao,
        invoice=nova,
        resposta=resposta,
        dps_assinada=dps_assinada,
        ambiente=nova.ambiente,
    )
    await _notificar_autorizacao(
        sessao, tenant, nova, documento_novo, extra={"substitui": dict(substitui)}
    )
    original = await _reler(sessao, tenant, uuid.UUID(str(substitui["invoice_id"])))
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.invoice_id == original.id,
            FiscalDocument.chave == substitui["chave"],
        )
    )
    assert documento is not None  # a substituição só nasce de nota autorizada com chave
    vinculo = {
        "chave": substitui["chave"],
        "chave_substituta": resposta.chave_acesso,
        "substituta_invoice_id": str(nova.id),
    }
    if substituida_na_nota(resposta.nfse_xml) != substitui["chave"]:
        await _registrar_evento(
            sessao,
            original,
            "substituicao_a_confirmar",
            status="a_confirmar",
            mensagem=(
                f"a substituta {resposta.chave_acesso} foi autorizada, mas não traz subst/chSubstda com esta chave: "
                "consulte os eventos da nota no ADN antes de tratá-la como cancelada"
            ),
            requisicao=vinculo,
        )
        return
    if original.status is StatusFatura.CANCELADA:
        return
    await _cancelar_substituida(
        sessao,
        tenant,
        original,
        documento,
        vinculo,
        evento_xml,
        sem_evento="subst/chSubstda da substituta",
    )


async def _cancelar_substituida(
    sessao: AsyncSession,
    tenant: Tenant,
    original: Invoice,
    documento: FiscalDocument,
    vinculo: dict[str, Any],
    evento_xml: bytes | None,
    *,
    sem_evento: str,
) -> None:
    """A substituída, relida com trava, vira `CANCELADA` com o evento `substituicao` e o webhook.

    O 105102 só é gravado e citado como prova se for o desta troca; senão, quem prova é `sem_evento`, e o XML recebido
    fica em `resposta["xml_recebido"]`, para diagnóstico.
    """
    chaves = (vinculo["chave"], vinculo["chave_substituta"])
    recebido: dict[str, str] = {}
    if evento_xml is not None and not _evento_da_troca(
        evento_xml, *chaves, tp_amb(documento.ambiente)
    ):
        recebido = {"xml_recebido": evento_em_voo.texto_do_xml(evento_xml)}
        evento_xml = None
    original.status = StatusFatura.CANCELADA
    original.erro = None
    documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
    sessao.add(
        InvoiceEvent(
            tenant_id=tenant.id,
            invoice_id=original.id,
            fiscal_document_id=documento.id,
            tipo="substituicao",
            sequencia=1,
            status="registrado",
            mensagem=(
                f"NFS-e {vinculo['chave']} cancelada por substituição pela {vinculo['chave_substituta']}"
            )[:500],
            xml_evento=None if evento_xml is None else evento_em_voo.texto_do_xml(evento_xml),
            requisicao=vinculo,
            resposta={
                "confirmado_por": f"evento {EVENTO_CANCELAMENTO_POR_SUBSTITUICAO}"
                if evento_xml
                else sem_evento,
                **recebido,
            },
        )
    )
    await sessao.flush()
    await _notificar_substituida(sessao, tenant, original, vinculo)


async def _notificar_substituida(
    sessao: AsyncSession, tenant: Tenant, original: Invoice, vinculo: dict[str, str]
) -> None:
    """Webhook `nfse.substituida` da nota antiga. Notificação não desfaz a troca: falha vai para o log."""
    from app.webhooks import service as webhook_service

    try:
        await webhook_service.enfileirar(
            sessao,
            tenant,
            tipo_evento="nfse.substituida",
            payload={"invoice_id": str(original.id), **vinculo},
            consumidor_origem=original.consumidor_id,
        )
    except Exception as exc:
        logger.warning(
            "webhook_nao_enfileirado",
            extra={"invoice_id": str(original.id), "erro": str(exc)[:200]},
        )


def _situacao(substituta: Invoice, eventos: Sequence[InvoiceEvent]) -> str:
    """A troca por `substituta`, lida só nos eventos da original que são dela (`substituta_invoice_id`).

    Sem o filtro, a tentativa A rejeitada leria o `substituicao` da tentativa B e diria "substituida".
    """
    aberta = False
    for evento in eventos:
        if str((evento.requisicao or {}).get("substituta_invoice_id")) != str(substituta.id):
            continue
        if evento.tipo == "substituicao":
            return "substituida"
        aberta = evento.tipo == "substituicao_a_confirmar"
    if aberta:
        return "a_confirmar"
    if substituta.status is StatusFatura.PROCESSANDO:
        return "aguardando_autorizador"
    return "nao_substituida"


async def vinculo(sessao: AsyncSession, invoice: Invoice) -> dict[str, Any] | None:
    """As duas pontas da substituição de `invoice`, de qualquer lado; `None` se ela não participa de nenhuma.

    Do lado da original, a substituta mostrada é a mais recente. É a que valeu ou a aberta: substituição pendente,
    a confirmar ou confirmada bloqueia outra (`_conferir_estado`, `substituicao_municipal._pendente`), então uma
    tentativa só nasce depois de todas as anteriores terminarem sem troca.
    """
    substitui = (invoice.payload or {}).get("substitui_invoice_id")
    if substitui is not None:
        substituta, original_id = invoice, uuid.UUID(str(substitui))
    else:
        achada = (
            (
                await sessao.execute(
                    select(Invoice)
                    .where(
                        Invoice.tenant_id == invoice.tenant_id,
                        Invoice.payload["substitui_invoice_id"].astext == str(invoice.id),
                    )
                    .order_by(Invoice.created_at.desc(), Invoice.id.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
        if achada is None:
            return None
        substituta, original_id = achada, invoice.id
    chaves = dict(
        (
            await sessao.execute(
                select(FiscalDocument.invoice_id, FiscalDocument.chave).where(
                    FiscalDocument.tenant_id == invoice.tenant_id,
                    FiscalDocument.invoice_id.in_((substituta.id, original_id)),
                )
            )
        ).all()
    )
    eventos = (
        (
            await sessao.execute(
                select(InvoiceEvent)
                .where(
                    InvoiceEvent.tenant_id == invoice.tenant_id,
                    InvoiceEvent.invoice_id == original_id,
                    InvoiceEvent.tipo.in_(
                        ("substituicao", "substituicao_a_confirmar", "substituicao_nao_ocorreu")
                    ),
                )
                .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "substitui_invoice_id": original_id if substituta is invoice else None,
        "substitui_chave": chaves.get(original_id) if substituta is invoice else None,
        "substituida_por_invoice_id": substituta.id if substituta is not invoice else None,
        "substituida_por_chave": chaves.get(substituta.id) if substituta is not invoice else None,
        "situacao": _situacao(substituta, eventos),
    }


async def reconciliar_confirmacao(
    sessao: AsyncSession,
    tenant: Tenant,
    substituta: Invoice,
    vinculo_aberto: dict[str, Any],
    cliente: SefinAdapter,
) -> Invoice:
    """Resolve o `substituicao_a_confirmar` da nota que `substituta` (autorizada) deveria ter substituído.

    `vinculo_aberto` é o de `confirmacao_aberta` da antiga, com esta substituta. Pergunta à SEFIN, sem trava, a NFS-e
    substituta e o evento 105102 da antiga; depois relê com trava (substituta, depois substituída) e grava:

    - a NFS-e traz `subst/chSubstda` com a chave antiga, ou o 105102 existe: a troca aconteceu, a antiga vira
      `CANCELADA` com o evento `substituicao`;
    - a NFS-e substituta não traz a chave **e** a consulta de eventos respondeu sem o 105102: a troca não aconteceu,
      evento `substituicao_nao_ocorreu` e a antiga fica livre para outra substituição;
    - qualquer resposta faltando ou com erro: nada muda (inconclusiva), o bloqueio continua.
    """
    original_id = (substituta.payload or {})["substitui_invoice_id"]
    chave_antiga = str(vinculo_aberto["chave"])
    chave_substituta = str(vinculo_aberto["chave_substituta"])
    try:
        nfse = await em_thread(cliente.consultar_nfse, chave_substituta)
        evento_xml = await em_thread(
            cliente.consultar_evento, chave_antiga, EVENTO_CANCELAMENTO_POR_SUBSTITUICAO, 1
        )
    except ErroSefin as erro:
        logger.warning(
            "substituicao_confirmacao_inconclusiva",
            extra={"invoice_id": str(substituta.id), "erro": erro.tipo.value},
        )
        return substituta
    trocou = desfecho_da_troca(
        nfse.nfse_xml,
        evento_xml,
        chave_antiga=chave_antiga,
        chave_substituta=chave_substituta,
        ambiente=tp_amb(substituta.ambiente),
    )
    if trocou is None:
        logger.warning(
            "substituicao_confirmacao_inconclusiva", extra={"invoice_id": str(substituta.id)}
        )
        return substituta

    substituta = await _reler(sessao, tenant, substituta.id)
    original = await _reler(sessao, tenant, uuid.UUID(str(original_id)))
    if await confirmacao_aberta(sessao, original.id) != vinculo_aberto:
        return substituta  # outra reconciliação resolveu enquanto a SEFIN respondia
    if not trocou:
        await _registrar_evento(
            sessao,
            original,
            "substituicao_nao_ocorreu",
            status="nao_ocorreu",
            mensagem=(
                f"a SEFIN devolveu a NFS-e {chave_substituta} sem subst/chSubstda desta nota e não tem o evento "
                "105102 nela: a troca não aconteceu e a nota pode ser substituída"
            ),
            requisicao=vinculo_aberto,
        )
        return substituta
    # Mesmo já cancelada por outro caminho, a troca provada é registrada: o evento `substituicao` fecha o vínculo.
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.invoice_id == original.id,
            FiscalDocument.chave == chave_antiga,
        )
    )
    assert documento is not None  # o vínculo nasceu de nota autorizada com chave
    await _cancelar_substituida(
        sessao,
        tenant,
        original,
        documento,
        vinculo_aberto,
        evento_xml,
        sem_evento="subst/chSubstda da substituta (reconciliação)",
    )
    return substituta
