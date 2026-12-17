"""Emissão de NFS-e: da fatura ao XML autorizado.

Fluxo, em ordem, com as decisões que importam:

1. **Idempotência primeiro.** Se a fatura já tem documento com chave, devolve o
   existente. Reenviar não duplica nota.
2. **Configuração fiscal é pré-requisito.** Sem município, código de tributação e
   classificação do IBS/CBS não há DPS válida — o erro é local e explicado.
3. **Certificado ativo é obrigatório.** Abre em memória só durante a assinatura.
4. **Número da DPS é consumido de forma monotônica**, com incremento no banco,
   para que dois workers não montem a mesma DPS.
5. **Timeout é ambíguo.** Antes de marcar erro, consulta `GET /dps/{id}`: se a
   SEFIN já gerou a nota, o resultado é sucesso, não falha. Sem isso, a
   retentativa duplicaria documento.

Rota municipal: quando `decidir_rota` diz **municipal**, a nota sai pelo driver ABRASF 2.04 do
município (`app/nfse/emissao_municipal.py`), com as mesmas garantias e na mesma ordem. O registro do
município é resolvido antes do certificado e do número; sem registro utilizável a emissão falha com
código estável, nunca pelo nacional nem pelo dublê.

Leiaute nacional (ADR 0017): a versão da DPS (1.01 ou 1.02) é decidida uma vez, na emissão, por
`versao_para_emissao` com `NFSE_VERSAO_LEIAUTE_PRODUCAO`, e a mesma versão escolhe o endpoint do cliente. A
reconciliação usa a versão guardada com a tentativa; a NFS-e autorizada é lida (`app.nfse.leitura`) para
registrar versão, representação (`emitRepres`) e a conferência da série da DPS na chave 1.02.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core.config import Settings, get_settings
from app.core.erro_seguro import descrever_erro
from app.core.transmissao import (
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    exigir_producao_habilitada,
)
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.procuracao import Procuracao
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import grupos_nt009
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.roteamento import Emissor
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import RespostaEmissao, SefinAdapter, SefinNacionalClient
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    VER_APLIC_PADRAO,
    DpsInput,
    ErroDps,
    Ibscbs,
    Prestador,
    Tomador,
    Tributacao,
    construir_dps,
    dps_para_bytes,
    extrair_id,
)
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.executor import em_thread
from app.nfse.leiaute import versao_do_xml, versao_para_emissao
from app.nfse.leitura import conferir_serie_na_chave, ler_nfse
from app.nfse.procuracao import ResultadoProcuracao, avaliar
from app.nfse.roteamento import decidir_rota
from app.nfse.schemas import GruposNt009In
from app.nfse.signer import ErroAssinatura, assinar_dps
from app.tax import indicadores_operacao
from app.tax.indicadores_operacao import Situacao
from notasbr.cadastros import normalizar_cnpj

logger = logging.getLogger(__name__)

#: Chaves esperadas em `tenant_fiscal_configs.extra` para o grupo IBS/CBS.
#: Ficam em JSONB porque ainda não têm coluna própria; a validação é explícita.
CHAVES_IBSCBS = ("c_nbs", "c_ind_op", "c_class_trib")


class ErroDeEmissao(Exception):
    """Falha de emissão que o chamador precisa conhecer."""


class ConfiguracaoFiscalAmbigua(ErroDeEmissao):
    """Há mais de uma configuração para o ambiente e nenhuma foi escolhida."""


class RotaNaoPermitida(ErroDeEmissao):
    """A rota da NFS-e não pode ser a nacional para este contribuinte/município (§77).

    Carrega `pendencia`: o pré-requisito exato que falta. Erro de emissão sem essa informação
    obriga o operador a adivinhar por que a nota não sai.
    """

    def __init__(self, motivo: str, *, pendencia: str | None = None) -> None:
        super().__init__(motivo)
        self.pendencia = pendencia


class ConfiguracaoFiscalAusente(ErroDeEmissao):
    """O tenant não configurou o município/ambiente para emitir."""


class CertificadoAusente(ErroDeEmissao):
    """O tenant não tem certificado A1 ativo."""


class IndicadorOperacaoRecusado(ErroDeEmissao):
    """O `c_ind_op` da configuração não está no catálogo do Anexo VII ou não vale na data da DPS.

    Carrega `situacao` (`inexistente` ou `fora_de_vigencia`), o código e a data conferida: "cIndOp
    inválido" não diz ao operador se o código nunca existiu ou se a tabela que o trazia deixou de valer.
    """

    def __init__(self, motivo: str, *, situacao: str, c_ind_op: str, data: date) -> None:
        super().__init__(motivo)
        self.situacao = situacao
        self.c_ind_op = c_ind_op
        self.data = data


class RepresentacaoNaoAutorizada(ErroDeEmissao):
    """O certificado não é do emitente e não há procuração vigente que autorize (ADR-016).

    Carrega `situacao` (`AUSENTE`, `VENCIDA`, `REVOGADA`, ...) porque "sem permissão" não diz ao operador se ele
    precisa conceder a procuração, renová-la ou descobrir que ela foi revogada.
    """

    def __init__(self, motivo: str, *, situacao: str) -> None:
        super().__init__(motivo)
        self.situacao = situacao


async def _config_do_tenant(
    sessao: AsyncSession,
    tenant_id: Any,
    ambiente: AmbienteFiscal,
    municipio_ibge: str | None = None,
) -> TenantFiscalConfig:
    """Configuração fiscal a usar na emissão.

    Um tenant pode ter configuração por município (o `upsert` é por
    município+ambiente). Quando existe **mais de uma** para o mesmo ambiente e o
    chamador não diz qual, escolher uma em silêncio é o pior resultado possível:
    a nota sai com o município errado, com chave e tudo, e o erro só aparece na
    apuração. Por isso aqui levanta erro pedindo o município.
    """
    consulta = select(TenantFiscalConfig).where(
        TenantFiscalConfig.tenant_id == tenant_id,
        TenantFiscalConfig.ambiente == ambiente,
    )
    if municipio_ibge:
        consulta = consulta.where(TenantFiscalConfig.municipio_ibge == municipio_ibge)

    resultado = await sessao.execute(consulta.order_by(TenantFiscalConfig.created_at))
    configs = list(resultado.scalars().all())

    if not configs:
        alvo = f" no município {municipio_ibge}" if municipio_ibge else ""
        raise ConfiguracaoFiscalAusente(
            f"nenhuma configuração fiscal para o ambiente {ambiente.value!r}{alvo}. "
            "Cadastre com PUT /v1/me/config-fiscal antes de emitir."
        )

    if len(configs) > 1:
        municipios = ", ".join(sorted(c.municipio_ibge for c in configs))
        raise ConfiguracaoFiscalAmbigua(
            "este tenant tem configuração fiscal para mais de um município "
            f"({municipios}) no ambiente {ambiente.value!r}. Informe `municipio_ibge` "
            "na emissão: a nota não pode escolher o município por conta própria."
        )

    return configs[0]


async def _notificar_autorizacao(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    extra: dict[str, Any] | None = None,
) -> None:
    """Registra o evento de webhook da nota autorizada (`extra`: campos a mais do payload, como `substitui`).

    Isolado e tolerante a falha de propósito: webhook é notificação, não parte da
    transação fiscal. Se a criação do registro falhar, a nota continua autorizada
    e o erro vai para o log — o inverso seria perder nota porque o cliente tem
    endpoint mal configurado.
    """
    from app.webhooks import service as webhook_service

    try:
        await webhook_service.enfileirar(
            sessao,
            tenant,
            tipo_evento="nfse.autorizada",
            payload={
                "invoice_id": str(invoice.id),
                "chave": documento.chave,
                "valor": str(invoice.valor_servico),
                "competencia": invoice.competencia,
                "idempotency_key": invoice.idempotency_key,
                "tipo_documento": documento.tipo_documento.value,
                **(extra or {}),
            },
            consumidor_origem=invoice.consumidor_id,
        )
    except Exception as exc:
        logger.warning(
            "webhook_nao_enfileirado",
            extra={"invoice_id": str(invoice.id), "erro": descrever_erro(exc, limite=200)},
        )


def _somente_digitos(valor: str) -> str:
    return "".join(caractere for caractere in valor if caractere.isdigit())


def _data_da_emissao(invoice: Invoice) -> date:
    """Data considerada para a vigência da procuração.

    A DPS é emitida hoje, não na competência: usar `competencia` faria uma procuração vencida "voltar a valer" só
    porque a fatura é de mês anterior.
    """
    criado = getattr(invoice, "created_at", None)
    return criado.date() if criado else date.today()


async def _decidir_procuracao(
    sessao: AsyncSession,
    *,
    tenant_id: Any,
    outorgante: str,
    procurador: str,
    data_emissao: date,
) -> ResultadoProcuracao:
    """Carrega as procurações do par no tenant e decide. Consulta escopada: outro tenant não vaza autorização."""
    registros = (
        await sessao.execute(
            select(Procuracao).where(
                Procuracao.tenant_id == tenant_id,
                Procuracao.outorgante_cnpj.in_([outorgante, _somente_digitos(outorgante)]),
                Procuracao.procurador_cnpj.in_([procurador, _somente_digitos(procurador)]),
                Procuracao.tipo == "nfse_nacional",
            )
        )
    ).scalars()
    return avaliar(
        outorgante=outorgante,
        procurador=procurador,
        procuracoes=tuple(registros),
        data_emissao=data_emissao,
    )


async def _reservar_numero_dps_no_banco(sessao: AsyncSession, config: TenantFiscalConfig) -> int:
    """Incrementa o contador de DPS atomicamente e devolve o número reservado.

    Dois workers concorrentes recebem números distintos porque o incremento
    acontece no banco, em uma única instrução.
    """
    resultado = await sessao.execute(
        update(TenantFiscalConfig)
        .where(TenantFiscalConfig.id == config.id)
        .values(proximo_numero_dps=TenantFiscalConfig.proximo_numero_dps + 1)
        .returning(TenantFiscalConfig.proximo_numero_dps)
    )
    novo = resultado.scalar_one()
    await sessao.refresh(config)
    return int(novo) - 1


def _aliquota_em_percentual(aliquota: Decimal | None) -> Decimal | None:
    """Converte a alíquota guardada como FRAÇÃO (0,05 = 5%) para o percentual do XML.

    O campo `pAliq` da DPS é percentual. Enviar 0,05 faz a SEFIN entender 0,05% e
    recusar com **E0429** (carga abaixo do mínimo de 2% do ISSQN) — observado na
    primeira emissão real. O erro de unidade vale 100x no valor do imposto, então a
    conversão fica numa função com nome em vez de inline.
    """
    if aliquota is None:
        return None
    return (Decimal(aliquota) * 100).quantize(Decimal("0.01"))


def _ibscbs_da_config(config: TenantFiscalConfig) -> Ibscbs | None:
    """Monta o grupo IBS/CBS a partir de `extra`, ou devolve None.

    Se qualquer chave estiver presente, todas passam a ser exigidas: meio grupo
    IBS/CBS é rejeição garantida pela SEFIN, e é melhor falhar aqui com mensagem
    clara do que receber recusa opaca.
    """
    extra = config.extra or {}
    presentes = [chave for chave in CHAVES_IBSCBS if extra.get(chave)]
    if not presentes:
        return None
    faltando = [chave for chave in CHAVES_IBSCBS if not extra.get(chave)]
    if faltando:
        raise ConfiguracaoFiscalAusente(
            "configuração de IBS/CBS incompleta: falta "
            + ", ".join(faltando)
            + " em tenant_fiscal_configs.extra. Informe todos ou nenhum."
        )
    return Ibscbs(
        c_ind_op=str(extra["c_ind_op"]),
        c_class_trib=str(extra["c_class_trib"]),
        c_nbs=str(extra["c_nbs"]),
        ind_final=str(extra.get("ind_final") or "1"),
        tp_oper=str(extra["tp_oper"]) if extra.get("tp_oper") else None,
    )


def _conferir_indicador_operacao(config: TenantFiscalConfig, quando: date) -> None:
    """Recusa `c_ind_op` fora do catálogo do Anexo VII ou fora de vigência na data da DPS.

    Roda antes de abrir certificado e de reservar número: a recusa é local e não gasta DPS. A data é a
    da emissão, a mesma que vai em `dCompet` (e a que a calculadora oficial usa na consulta). Sem
    `c_ind_op` na configuração não há grupo IBS/CBS a conferir — completude do grupo continua sendo
    decidida em `_ibscbs_da_config`.
    """
    c_ind_op = str((config.extra or {}).get("c_ind_op") or "")
    if not c_ind_op:
        return
    situacao = indicadores_operacao.situacao(c_ind_op, quando=quando)
    if situacao is Situacao.VIGENTE:
        return
    if situacao is Situacao.INEXISTENTE:
        motivo = (
            f"cIndOp {c_ind_op!r} não existe no catálogo do indicador de operação (Anexo VII da "
            "NFS-e, calculadora oficial da Receita)"
        )
    else:
        motivo = (
            f"cIndOp {c_ind_op!r} existe no catálogo do Anexo VII, mas não está em vigência em "
            f"{quando.isoformat()} (data da DPS)"
        )
    raise IndicadorOperacaoRecusado(motivo, situacao=situacao.value, c_ind_op=c_ind_op, data=quando)


def _montar_entrada(
    *,
    invoice: Invoice,
    config: TenantFiscalConfig,
    numero_dps: int,
    certificado_cnpj: str | None,
    settings: Settings,
    agora: datetime | None = None,
    versao_leiaute: VersaoLeiaute | None = None,
) -> DpsInput:
    """Converte fatura + configuração em `DpsInput`."""
    if not config.codigo_tributacao_nacional:
        raise ConfiguracaoFiscalAusente(
            "configuração fiscal sem código de tributação nacional (cTribNac). "
            "Cadastre em PUT /v1/me/config-fiscal."
        )

    documento_prestador = certificado_cnpj or ""
    if not documento_prestador:
        raise CertificadoAusente(
            "não foi possível determinar o CNPJ do prestador: o certificado não "
            "traz CNPJ e a configuração fiscal não informa. Ajuste um dos dois."
        )

    tomador = None
    if invoice.tomador_documento or invoice.tomador_nome:
        tomador = Tomador(
            nome=invoice.tomador_nome or "Consumidor não identificado",
            documento=invoice.tomador_documento,
            email=invoice.tomador_email,
        )

    # O grupo IBS/CBS declara se o tomador é o destinatário. Sem tomador, é 0.
    ibscbs = _ibscbs_da_config(config)
    if ibscbs is not None:
        ibscbs.ind_dest = "1" if tomador is not None else "0"

    valor = Decimal(invoice.valor_servico)
    desconto = Decimal(invoice.valor_desconto or 0)
    if desconto and desconto >= valor:
        raise ErroDeEmissao(
            "desconto maior ou igual ao valor do serviço: a DPS ficaria com valor não positivo"
        )

    # Regime do Simples: CRT 1/2/4 -> 3 (ME/EPP), MEI -> 2, regime normal -> 1.
    op_simp_nac = "2" if config.optante_mei else ("3" if config.simples_nacional else "1")

    return DpsInput(
        ambiente=config.ambiente,
        c_mun_emissor=config.municipio_ibge,
        serie=int(config.serie_dps or 1),
        n_dps=numero_dps,
        # `agora` vem de `emitir`, que já conferiu a vigência do cIndOp nesta data: a DPS sai com o
        # mesmo dia que foi validado, mesmo que a montagem passe da meia-noite.
        dh_emi=agora or datetime.now(FUSO_BR),
        prestador=Prestador(
            documento=documento_prestador,
            op_simp_nac=op_simp_nac,
            reg_esp_trib=str((config.extra or {}).get("reg_esp_trib") or "0"),
            reg_ap_trib_sn=str((config.extra or {}).get("reg_ap_trib_sn") or "1")
            if op_simp_nac == "3"
            else None,
            inscricao_municipal=config.inscricao_municipal,
        ),
        tomador=tomador,
        c_trib_nac=config.codigo_tributacao_nacional,
        c_trib_mun=str((config.extra or {}).get("c_trib_mun") or "") or None,
        c_loc_prestacao=config.municipio_ibge,
        x_desc_serv=invoice.descricao_servico,
        valor=valor,
        v_desc_incond=desconto or None,
        tributacao=Tributacao(
            trib_issqn="1",
            tp_ret_issqn="1",
            # E0617 (observado em produção restrita): prestador NÃO optante do
            # Simples (opSimpNac = 1) em município ATIVO no padrão nacional não
            # pode informar alíquota — quem calcula é o município. Informar a
            # alíquota nesse caso é recusa certa.
            p_aliq=(None if op_simp_nac == "1" else _aliquota_em_percentual(config.aliquota_iss)),
        ),
        ibscbs=ibscbs,
        ver_aplic=VER_APLIC_PADRAO,
        versao_leiaute=versao_leiaute,
    )


async def emitir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    municipio_ibge: str | None = None,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> FiscalDocument:
    """Emite a NFS-e da fatura e devolve o documento autorizado.

    Levanta :class:`ErroDeEmissao` para falha local,
    :class:`~app.nfse.errors.ErroSefin` para recusa/falha do autorizador (SEFIN ou município) e
    :class:`~app.nfse.abrasf204.roteamento.ErroRotaMunicipal` quando a rota é municipal e o município
    não tem registro utilizável. `adapter` só vale para o nacional; `transporte_municipal` só para o
    municipal (sem ele, o transporte mTLS do tenant).
    """
    from app.nfse import emissao_municipal

    conf = settings or get_settings()

    # 1) idempotência: documento já autorizado encerra aqui.
    resultado = await sessao.execute(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.invoice_id == invoice.id,
            FiscalDocument.chave.is_not(None),
        )
    )
    existente = resultado.scalars().first()
    if existente is not None:
        logger.info(
            "emissao_idempotente",
            extra={"invoice_id": str(invoice.id), "chave": existente.chave},
        )
        return existente

    config = await _config_do_tenant(sessao, tenant.id, invoice.ambiente, municipio_ibge)

    # 1b) Preflight de rota ANTES de assinar e transmitir (§77).
    #
    # Antes disto o sistema sempre tentava o Emissor Nacional: para município cujo parâmetro oficial
    # diz "não aderente", o erro só aparecia como rejeição E0312 depois de gerar, assinar e enviar.
    # Bloquear aqui evita transmissão fadada e diz qual pré-requisito falta.
    decisao = decidir_rota(
        aderente_emissor_nacional=config.aderente_emissor_nacional,
        aderente_confirmado=config.aderente_confirmado_em is not None,
        simples_nacional=config.simples_nacional,
        optante_mei=config.optante_mei,
        competencia=invoice.competencia,
        ambiente=str(config.ambiente),
    )
    # 1a) Produção é flag desligada por padrão, por tenant e documento (E9): a recusa vem antes de resolver o
    # município, abrir o certificado, reservar número ou transmitir. Homologação não passa por aqui.
    exigir_producao_habilitada(
        tenant,
        modelo=MODELO_NFSE_MUNICIPAL if decisao.rota == "municipal" else MODELO_NFSE_NACIONAL,
        ambiente=config.ambiente,
    )
    emissor: Emissor | None = None
    if decisao.rota == "municipal":
        # Preflight municipal: o registro do município decide antes do certificado e do número.
        emissor = await emissao_municipal.resolver(
            sessao, tenant=tenant, config=config, decisao=decisao, settings=conf
        )
    elif not decisao.permitido:
        logger.warning(
            "emissao_bloqueada_por_rota",
            extra={
                "invoice_id": str(invoice.id),
                "rota": decisao.rota,
                "motivo": decisao.motivo,
                "pendencia": decisao.pendencia,
            },
        )
        raise RotaNaoPermitida(decisao.motivo, pendencia=decisao.pendencia)
    if not decisao.confirmado:
        logger.info(
            "rota_nao_confirmada",
            extra={"invoice_id": str(invoice.id), "motivo": decisao.motivo},
        )
    grupos = grupos_nt009.do_payload(invoice.payload)
    if emissor is not None and grupos.tem_grupos():
        raise ErroDeEmissao(
            "rota municipal ABRASF 2.04: ajuste_bc, atividade_evento, imovel, bens_moveis e condominios são "
            "grupos da DPS nacional (NT 009) e o RPS do município não os tem"
        )

    # 1c) cIndOp contra o catálogo do Anexo VII, ANTES de abrir o certificado, reservar número e montar
    # a DPS. Só a rota nacional leva o grupo IBS/CBS; o RPS ABRASF não tem cIndOp.
    agora = datetime.now(FUSO_BR)
    # A versão do leiaute nacional só existe na rota nacional: a ABRASF não depende desta escolha nem recebe um valor
    # dela (ADR 0017). `None` na rota municipal, que retorna antes de qualquer uso.
    versao: VersaoLeiaute | None = None
    if emissor is None:
        versao = versao_para_emissao(
            config.ambiente, agora, preferencia_producao=conf.nfse_versao_leiaute_producao
        )
        try:
            _conferir_indicador_operacao(config, agora.date())
        except IndicadorOperacaoRecusado as exc:
            logger.warning(
                "emissao_bloqueada_por_cindop",
                extra={"invoice_id": str(invoice.id), "situacao": exc.situacao},
            )
            raise

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise CertificadoAusente(
            "nenhum certificado A1 ativo. Envie o .pfx em POST /v1/me/certificados."
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="emissao", settings=conf
    )

    # 2) Quem responde pelo documento é o CNPJ do tenant; quem assina é o titular do certificado. Enquanto os dois
    # são iguais isto é o caso normal. Quando divergem, só a procuração autoriza (ADR-016) — e ela pode estar
    # ausente, vencida, revogada ou ainda não vigente, e o operador precisa saber qual.
    prestador_cnpj = (
        (getattr(config, "cnpj_prestador", None) or "").strip() or certificado.cnpj or ""
    )
    if normalizar_cnpj(prestador_cnpj) != normalizar_cnpj(certificado.cnpj):
        if emissor is not None:
            # O padrão ABRASF 2.04 não tem procurador: o pedido é assinado pelo próprio prestador. A
            # procuração da ADR-016 é do Emissor Nacional e não se estende ao webservice municipal.
            motivo = (
                "rota municipal ABRASF: o certificado não é do prestador e o padrão 2.04 não prevê "
                "procuração"
            )
            await _registrar_evento(sessao, invoice, "representacao_bloqueada", mensagem=motivo)
            raise RepresentacaoNaoAutorizada(motivo, situacao="MUNICIPAL_SEM_PROCURACAO")
        procuracao = await _decidir_procuracao(
            sessao,
            tenant_id=tenant.id,
            outorgante=prestador_cnpj,
            procurador=certificado.cnpj or "",
            data_emissao=_data_da_emissao(invoice),
        )
        if not procuracao.permite:
            await _registrar_evento(
                sessao, invoice, "representacao_bloqueada", mensagem=procuracao.motivo
            )
            raise RepresentacaoNaoAutorizada(procuracao.motivo, situacao=procuracao.situacao.value)

    # Rota municipal: o RPS é montado e validado no XSD antes da reserva; recusa local não gasta número.
    rascunho = (
        None
        if emissor is None
        else emissao_municipal.preparar(
            invoice,
            config,
            emissor=emissor,
            prestador_cnpj=prestador_cnpj,
            agora=datetime.now(FUSO_BR),
        )
    )

    if emissor is None and grupos.tem_grupos():
        # Grupos da NT 009 conferidos na montagem ANTES da reserva: recusa local não gasta número de DPS.
        await _conferir_grupos(sessao, invoice, config, grupos, prestador_cnpj, conf, agora, versao)

    numero_dps = await _reservar_numero_dps_no_banco(sessao, config)

    if emissor is not None and rascunho is not None:
        return await emissao_municipal.emitir(
            sessao,
            tenant,
            invoice,
            config=config,
            emissor=emissor,
            certificado=certificado,
            rascunho=rascunho,
            numero_rps=numero_dps,
            transporte=transporte_municipal
            or TransporteAbrasfDoTenant(
                sessao, tenant.id, ambiente=config.ambiente.value, settings=conf
            ),
        )
    assert versao is not None  # rota nacional: decidida acima, antes do certificado e do número

    entrada = _montar_entrada(
        invoice=invoice,
        config=config,
        numero_dps=numero_dps,
        certificado_cnpj=prestador_cnpj,
        settings=conf,
        agora=agora,
        versao_leiaute=versao,
    )
    grupos_nt009.aplicar(entrada, grupos)

    try:
        # dps_para_bytes serializa com a stdlib; o assinador parseia com lxml.
        dps_xml = dps_para_bytes(entrada)
        dps_assinada = assinar_dps(dps_xml, certificado)
    except (ErroDps, ErroAssinatura) as exc:
        await _registrar_evento(
            sessao, invoice, "erro_local", mensagem=str(exc), requisicao={"numero_dps": numero_dps}
        )
        invoice.status = StatusFatura.ERRO
        invoice.erro = str(exc)
        await sessao.flush()
        raise ErroDeEmissao(str(exc)) from exc

    id_dps = extrair_id(dps_assinada)
    invoice.status = StatusFatura.PROCESSANDO
    await sessao.flush()

    cliente = adapter or SefinNacionalClient(
        config.ambiente,
        certificado,
        base_url=conf.sefin_base_url or None,
        adn_base_url=None,
        permitir_host_nao_oficial=bool(conf.sefin_permitir_host_nao_oficial),
        versao_leiaute=versao,
    )
    proprio = adapter is None

    try:
        resposta = await em_thread(cliente.emitir, dps_assinada)
    except ErroSefin as erro:
        # Timeout ambíguo: a nota pode existir. Consultar antes de acusar falha.
        if erro.pode_ter_sido_processada and id_dps:
            recuperada = await _tentar_recuperar(cliente, id_dps, erro)
            if recuperada is None:
                # A nota **pode** existir: marcar ERRO seria mentir, e não registrar nada deixa a
                # fatura em PROCESSANDO sem explicação. Registra o evento e mantém o status para
                # reconciliação — o operador precisa saber por que a fatura parou (§101).
                await _registrar_evento(
                    sessao,
                    invoice,
                    "timeout_ambiguo",
                    status=erro.tipo.value,
                    mensagem=str(erro),
                    resposta=erro.as_dict(),
                    # Sem o `id_dps` gravado, ninguém — nem o operador — consegue consultar a DPS
                    # depois: o identificador só existia em memória. É o que torna a
                    # reconciliação (rota e varredor) possível mais tarde.
                    requisicao={
                        "id_dps": id_dps,
                        "numero_dps": numero_dps,
                        "serie": str(config.serie_dps or 1),
                        "ambiente": config.ambiente.value,
                        # A reconciliação consulta a DPS no endpoint da versão em que ela saiu.
                        "versao_leiaute": versao.value,
                    },
                )
                raise
            resposta = recuperada
            logger.warning(
                "emissao_recuperada_apos_timeout",
                extra={"invoice_id": str(invoice.id), "chave": resposta.chave_acesso},
            )
        else:
            await _registrar_falha(sessao, invoice, erro, numero_dps=numero_dps)
            raise
    finally:
        if proprio:
            cliente.fechar()

    documento = await _persistir_autorizacao(
        sessao,
        invoice=invoice,
        resposta=resposta,
        dps_assinada=dps_assinada,
        ambiente=config.ambiente,
    )
    await _notificar_autorizacao(sessao, tenant, invoice, documento)
    return documento


async def _conferir_grupos(
    sessao: AsyncSession,
    invoice: Invoice,
    config: TenantFiscalConfig,
    grupos: GruposNt009In,
    prestador_cnpj: str,
    conf: Settings,
    agora: datetime,
    versao: VersaoLeiaute | None,
) -> None:
    """Monta a DPS com número provisório só para conferir os grupos da NT 009; falha vira `erro_local`."""
    previa = _montar_entrada(
        invoice=invoice,
        config=config,
        numero_dps=1,
        certificado_cnpj=prestador_cnpj,
        settings=conf,
        agora=agora,
        versao_leiaute=versao,
    )
    try:
        grupos_nt009.aplicar(previa, grupos)
        construir_dps(previa)
    except grupos_nt009.GruposSemIbscbs as exc:
        raise ConfiguracaoFiscalAusente(str(exc)) from exc
    except ErroDps as exc:
        await _registrar_evento(sessao, invoice, "erro_local", mensagem=str(exc))
        invoice.status = StatusFatura.ERRO
        invoice.erro = str(exc)
        await sessao.flush()
        raise ErroDeEmissao(str(exc)) from exc


async def _tentar_recuperar(
    cliente: SefinAdapter, id_dps: str, erro_original: ErroSefin
) -> RespostaEmissao | None:
    """Depois de timeout ambíguo, verifica se a SEFIN já gerou a nota."""
    try:
        chave = await em_thread(cliente.consultar_dps, id_dps)
    except ErroSefin:
        return None
    if not chave:
        return None
    try:
        return await em_thread(cliente.consultar_nfse, chave)
    except ErroSefin:
        logger.warning(
            "nota_existe_mas_nao_foi_baixada",
            extra={"chave": chave, "erro_original": erro_original.tipo.value},
        )
        return None


async def _persistir_autorizacao(
    sessao: AsyncSession,
    *,
    invoice: Invoice,
    resposta: RespostaEmissao,
    dps_assinada: bytes,
    ambiente: AmbienteFiscal,
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=ambiente,
        chave=resposta.chave_acesso,
        xml_assinado=dps_assinada.decode("utf-8", errors="replace"),
        xml_autorizado=resposta.nfse_xml.decode("utf-8", errors="replace"),
        # Índice do código de autorização, para não obrigar a abrir o XML (§78). `protocolo` fica
        # nulo de propósito: a NFS-e Nacional não tem número de protocolo.
        codigo_status=resposta.codigo_status,
        resposta_bruta=resposta.bruto or None,
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)

    invoice.status = StatusFatura.AUTORIZADA
    invoice.processada_em = datetime.now(UTC)
    invoice.erro = None
    await sessao.flush()

    await _registrar_evento(
        sessao,
        invoice,
        "autorizada",
        status="autorizado",
        mensagem=f"chave {resposta.chave_acesso}",
        resposta={
            "chave": resposta.chave_acesso,
            "alertas": [a.as_dict() for a in resposta.alertas],
            "leiaute": _leitura_da_autorizacao(resposta),
        },
        fiscal_document_id=documento.id,
    )
    return documento


def _leitura_da_autorizacao(resposta: RespostaEmissao) -> dict[str, Any] | None:
    """Versão, representação e conferência da série na chave (NT 009 v1.02, itens 2.17 e 2.18).

    A nota já está autorizada: nada aqui pode impedir a gravação. Divergência de série fica registrada; **qualquer**
    falha da leitura auxiliar (XML ilegível, versão desconhecida, erro de programação) vira `erro_leitura` com o
    **tipo** da exceção (nunca a mensagem, que pode trazer dado do XML) e um aviso no log, e a nota é persistida.
    """
    try:
        lida = ler_nfse(resposta.nfse_xml)
        dados = lida.como_dict()
        dados["serie_confere_com_a_chave"] = conferir_serie_na_chave(lida)
    # A leitura é auxiliar: exceção de qualquer tipo não pode derrubar a persistência da nota autorizada.
    except Exception as exc:
        logger.warning(
            "nfse_leitura_auxiliar_falhou",
            extra={"chave": resposta.chave_acesso, "erro": type(exc).__name__},
        )
        # Só o tipo: a mensagem pode carregar trecho do XML autorizado (dado pessoal) e não vai ao banco nem ao log.
        return {"erro_leitura": type(exc).__name__}
    if dados["serie_confere_com_a_chave"] is False:
        logger.warning(
            "nfse_serie_da_chave_diverge",
            extra={"chave": lida.chave, "serie_dps": lida.serie_dps},
        )
    return dados


async def _registrar_falha(
    sessao: AsyncSession, invoice: Invoice, erro: ErroSefin, *, numero_dps: int | None = None
) -> None:
    """Grava a falha da emissão; `numero_dps` liga o evento ao número reservado (é o que explica a lacuna na série)."""
    invoice.status = (
        StatusFatura.REJEITADA if erro.tipo is TipoErroFiscal.REJEICAO else StatusFatura.ERRO
    )
    invoice.erro = str(erro)
    await sessao.flush()
    await _registrar_evento(
        sessao,
        invoice,
        "rejeitada" if erro.tipo is TipoErroFiscal.REJEICAO else "erro_sefin",
        status=erro.tipo.value,
        mensagem=str(erro),
        resposta=erro.as_dict(),
        requisicao=None if numero_dps is None else {"numero_dps": numero_dps},
    )


async def _registrar_evento(
    sessao: AsyncSession,
    invoice: Invoice,
    tipo: str,
    *,
    status: str | None = None,
    mensagem: str | None = None,
    resposta: dict[str, Any] | None = None,
    requisicao: dict[str, Any] | None = None,
    fiscal_document_id: Any = None,
) -> None:
    sessao.add(
        InvoiceEvent(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            fiscal_document_id=fiscal_document_id,
            tipo=tipo,
            status=status,
            mensagem=mensagem,
            resposta=resposta,
            requisicao=requisicao,
        )
    )
    await sessao.flush()


class ReconciliacaoInvalida(Exception):
    """Não há o que reconciliar: fatura em outro estado ou sem o identificador da DPS."""


#: Idade mínima (minutos) para o varredor tocar uma fatura em `PROCESSANDO`. Consultar a SEFIN
#: cedo demais interroga uma DPS que ainda pode estar sendo processada do outro lado.
IDADE_MINIMA_RECONCILIACAO = 15


async def reconciliar_emissao(
    sessao: AsyncSession,
    *,
    tenant: Tenant,
    invoice_id: Any,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> Invoice:
    """Consulta a DPS persistida e conclui a fatura se a SEFAZ já tiver gerado a nota.

    É o caminho que faltava: uma emissão com timeout ambíguo fica em `PROCESSANDO`, com o `id_dps`
    gravado no evento. Sem esta consulta, nem o operador nem o varredor conseguem sair do estado —
    a nota existe na SEFIN e não aqui.

    Emissão municipal ABRASF: o evento guarda o RPS (não há `id_dps`) e a consulta é
    `ConsultarNfsePorRps` no município onde o RPS foi enviado.
    """
    from app.nfse import emissao_municipal, substituicao

    conf = settings or get_settings()
    # Leitura SEM trava: a pergunta à SEFIN vem antes de qualquer trava (`app/db/documento_travado.py`). Quem
    # grava relê a fatura travada depois da resposta (`_reler_processando`); duas reconciliações simultâneas
    # podem perguntar as duas, e só a primeira grava.
    invoice = await sessao.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant.id)
        .execution_options(populate_existing=True)
    )
    if invoice is None:
        raise ReconciliacaoInvalida("fatura não encontrada para este tenant")
    substituida_id = (invoice.payload or {}).get("substitui_invoice_id")
    vinculo_aberto = (
        await substituicao.confirmacao_aberta(sessao, uuid.UUID(str(substituida_id)))
        if invoice.status is StatusFatura.AUTORIZADA and substituida_id is not None
        else None
    )
    if vinculo_aberto is not None and vinculo_aberto.get("substituta_invoice_id") == str(
        invoice.id
    ):
        # Substituta autorizada sem a prova da troca: a reconciliação dela confirma ou nega a troca.
        documento = await sessao.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == invoice.id
            )
        )
        assert documento is not None and documento.chave is not None  # autorizada
        if emissao_municipal.eh_municipal(documento):
            return await emissao_municipal.reconciliar_confirmacao(
                sessao,
                tenant,
                invoice,
                vinculo_aberto,
                transporte=transporte_municipal
                or TransporteAbrasfDoTenant(
                    sessao, tenant.id, ambiente=invoice.ambiente.value, settings=conf
                ),
                settings=conf,
            )
        cliente, proprio = await _cliente_da_reconciliacao(
            sessao, tenant, invoice.ambiente, adapter, conf, versao_do_xml(documento.xml_autorizado)
        )
        try:
            return await substituicao.reconciliar_confirmacao(
                sessao, tenant, invoice, vinculo_aberto, cliente
            )
        finally:
            if proprio:
                cliente.fechar()
    if invoice.status is not StatusFatura.PROCESSANDO:
        raise ReconciliacaoInvalida(
            f"fatura não está em PROCESSANDO (status {invoice.status.value}); não há o que reconciliar"
        )

    evento = await sessao.scalar(
        select(InvoiceEvent)
        .where(
            InvoiceEvent.invoice_id == invoice.id,
            InvoiceEvent.tipo.in_(("timeout_ambiguo", "envio_iniciado")),
            InvoiceEvent.requisicao.isnot(None),
        )
        .order_by(InvoiceEvent.id)
        .limit(1)
    )
    requisicao: dict[str, Any] = dict(evento.requisicao or {}) if evento is not None else {}
    if requisicao.get("rota") == emissao_municipal.ROTA_ABRASF:
        # A rota municipal segue a mesma regra: pergunta ao município sem trava e relê a fatura travada para
        # gravar, dentro de `emissao_municipal.reconciliar`.
        return await emissao_municipal.reconciliar(
            sessao,
            tenant,
            invoice,
            requisicao=requisicao,
            transporte=transporte_municipal
            or TransporteAbrasfDoTenant(
                sessao, tenant.id, ambiente=invoice.ambiente.value, settings=conf
            ),
            settings=conf,
        )
    id_dps = requisicao.get("id_dps")
    if not id_dps:
        raise ReconciliacaoInvalida(
            "a tentativa anterior não guardou o id da DPS; consulte a chave na SEFAZ antes de repetir"
        )

    # Tentativa gravada antes do 1.02 não tem a chave: era 1.01, o único leiaute de então. Valor desconhecido não
    # vira 1.01 nem 1.02 por palpite: a consulta iria ao endpoint errado. Fica PROCESSANDO, com o motivo na trilha.
    gravada = requisicao.get("versao_leiaute") or VersaoLeiaute.V1_01.value
    try:
        versao = VersaoLeiaute(gravada)
    except (ValueError, TypeError):
        motivo = (
            f"versão de leiaute gravada na tentativa não é conhecida ({str(gravada)[:20]!r}); a DPS não foi "
            "consultada para não ir ao endpoint errado"
        )
        logger.warning(
            "reconciliacao_inconclusiva",
            extra={"invoice_id": str(invoice.id), "versao_leiaute": str(gravada)[:20]},
        )
        await _registrar_evento(
            sessao,
            invoice,
            "reconciliacao_inconclusiva",
            mensagem=motivo,
            resposta={"versao_leiaute": str(gravada)[:20]},
        )
        return invoice

    config = await _config_do_tenant(sessao, tenant.id, invoice.ambiente)
    cliente, proprio = await _cliente_da_reconciliacao(
        sessao, tenant, config.ambiente, adapter, conf, versao
    )

    substitui: dict[str, Any] | None = requisicao.get("substitui")
    evento_xml: bytes | None = None
    try:
        chave = await em_thread(cliente.consultar_dps, str(id_dps))
        if not chave:
            # A DPS não gerou nota: mantém PROCESSANDO e deixa a decisão com quem chamou.
            return invoice
        resposta = await em_thread(cliente.consultar_nfse, chave)
        if substitui is not None:
            # Substituta: a prova do cancelamento da substituída também é pergunta à SEFIN, antes de qualquer trava.
            evento_xml = await substituicao.evento_da_substituicao(cliente, str(substitui["chave"]))
    except ErroSefin as erro:
        logger.warning(
            "reconciliacao_inconclusiva",
            extra={"invoice_id": str(invoice.id), "erro": erro.tipo.value},
        )
        return invoice
    finally:
        if proprio:
            cliente.fechar()

    # Releitura com trava DEPOIS da rede. Enquanto a SEFIN respondia, outra reconciliação (rota, varredor) pode ter
    # gravado a nota: a resposta atrasada não grava segundo documento nem mexe no que já foi concluído.
    invoice = await _reler(sessao, tenant, invoice.id)
    if invoice.status is not StatusFatura.PROCESSANDO:
        logger.warning(
            "reconciliacao_resposta_atrasada",
            extra={"invoice_id": str(invoice.id), "status": invoice.status.value},
        )
        return invoice

    if substitui is not None:
        await substituicao.concluir(
            sessao,
            tenant,
            invoice,
            resposta=resposta,
            dps_assinada=b"",
            substitui=substitui,
            evento_xml=evento_xml,
        )
    else:
        documento = await _persistir_autorizacao(
            sessao,
            invoice=invoice,
            resposta=resposta,
            dps_assinada=b"",
            ambiente=config.ambiente,
        )
        await _notificar_autorizacao(sessao, tenant, invoice, documento)
    logger.warning(
        "emissao_reconciliada",
        extra={"invoice_id": str(invoice.id), "chave": resposta.chave_acesso},
    )
    return invoice


async def _cliente_da_reconciliacao(
    sessao: AsyncSession,
    tenant: Tenant,
    ambiente: AmbienteFiscal,
    adapter: SefinAdapter | None,
    conf: Settings,
    versao: VersaoLeiaute,
) -> tuple[SefinAdapter, bool]:
    """O cliente da SEFIN para consultar (o dublê, se veio) e se quem chama tem de fechá-lo."""
    if adapter is not None:
        return adapter, False
    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise CertificadoAusente(
            "nenhum certificado A1 ativo. Envie o .pfx em POST /v1/me/certificados."
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="emissao", settings=conf
    )
    cliente = SefinNacionalClient(
        ambiente,
        certificado,
        base_url=conf.sefin_base_url or None,
        adn_base_url=None,
        permitir_host_nao_oficial=bool(conf.sefin_permitir_host_nao_oficial),
        versao_leiaute=versao,
    )
    return cliente, True


async def _reler(sessao: AsyncSession, tenant: Tenant, invoice_id: Any) -> Invoice:
    """A fatura como está gravada agora, travada até o fim da transação.

    `populate_existing`: o objeto que já está na sessão pode ser de antes da rede.
    """
    relida: Invoice = (
        await sessao.scalars(
            select(Invoice)
            .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return relida


async def reconciliar_pendentes(
    sessao: AsyncSession,
    *,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    idade_min: int = IDADE_MINIMA_RECONCILIACAO,
    limite: int = 20,
) -> list[Any]:
    """Varre faturas antigas em `PROCESSANDO` e tenta concluir cada uma.

    Cada fatura é reconciliada na própria transação: uma falha não desfaz as anteriores.
    """
    conf = settings or get_settings()
    corte = datetime.now(UTC) - timedelta(minutes=idade_min)
    resultado = await sessao.execute(
        select(Invoice)
        .where(Invoice.status == StatusFatura.PROCESSANDO, Invoice.updated_at <= corte)
        .order_by(Invoice.updated_at)
        .limit(limite)
    )
    faturas = list(resultado.scalars().all())

    concluidas: list[Any] = []
    for fatura in faturas:
        fatura_id = fatura.id
        tenant = await sessao.get(Tenant, fatura.tenant_id)
        if tenant is None:  # pragma: no cover - integridade referencial impede
            continue
        try:
            await reconciliar_emissao(
                sessao, tenant=tenant, invoice_id=fatura_id, adapter=adapter, settings=conf
            )
            # Lido ANTES do commit: depois dele o objeto é expirado e tocar no atributo fora do
            # `await` vira `MissingGreenlet`.
            resolvida = fatura.status is StatusFatura.AUTORIZADA
            await sessao.commit()
        except Exception as exc:
            await sessao.rollback()
            logger.warning(
                "reconciliacao_varredura_falhou",
                extra={"invoice_id": str(fatura_id), "erro": descrever_erro(exc, limite=200)},
            )
            continue
        if resolvida:
            concluidas.append(fatura_id)
    return concluidas
