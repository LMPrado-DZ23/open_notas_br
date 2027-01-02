"""Emissão de NFS-e: da fatura ao XML autorizado.

Fluxo, em ordem, com as decisões que importam:

1. **Idempotência primeiro.** Se a fatura já tem documento com chave, devolve o
   existente. Reenviar não duplica nota.
2. **Configuração fiscal é pré-requisito.** Sem município, código de tributação e
   classificação do IBS/CBS não há DPS válida — o erro é local e explicado.
3. **Certificado ativo é obrigatório.** Abre em memória só durante a assinatura.
4. **Número da DPS é consumido de forma monotônica**, com incremento no banco,
   para que dois workers não montem a mesma DPS.
5. **Intenção antes da rede** (`app/nfse/tentativa.py`). Fatura, número e DPS assinada são confirmados no banco
   antes do envio, e nada fica travado enquanto a SEFIN não responde. Recusa local acontece antes desse commit.
6. **Timeout é ambíguo.** Antes de marcar erro, consulta `GET /dps/{id}`: se a
   SEFIN já gerou a nota, o resultado é sucesso, não falha. Sem isso, a
   retentativa duplicaria documento.
7. **Retomada.** Emissão de fatura ainda `PROCESSANDO` não monta outra DPS: tentativa vigente responde
   `IDEMPOTENCIA_EM_ANDAMENTO`; vencida, consulta e só reenvia a mesma DPS se a SEFIN não a conhece.

Rota municipal: quando `decidir_rota` diz **municipal**, a nota sai pelo driver ABRASF 2.04 do
município (`app/nfse/emissao_municipal.py`), com as mesmas garantias e na mesma ordem. O registro do
município é resolvido antes do certificado e do número; sem registro utilizável a emissão falha com
código estável, nunca pelo nacional nem pelo dublê.

Leiaute nacional (ADR 0017): a versão da DPS (1.01 ou 1.02) é decidida uma vez, na emissão, por
`versao_para_emissao` com `NFSE_VERSAO_LEIAUTE_PRODUCAO`, e a mesma versão escolhe o endpoint do cliente. A
reconciliação usa a versão guardada com a tentativa (na Produção Restrita, sempre 1.02); a NFS-e autorizada é lida (`app.nfse.leitura`) para
registrar versão, representação (`emitRepres`) e a conferência da série da DPS na chave 1.02.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.erro_seguro import cnpj_recebido, descrever_erro
from app.core.fiscal import em_brasilia, hoje_em_brasilia
from app.core.transmissao import (
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    exigir_producao_habilitada,
)
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.procuracao import Procuracao
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import competencia as competencia_nfse
from app.nfse import grupos_nt009, pedido_v2, tentativa
from app.nfse import regime as regimes
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.roteamento import Emissor
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import RespostaEmissao, SefinAdapter
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    INICIO_IBSCBS,
    VER_APLIC_PADRAO,
    DpsInput,
    ErroDps,
    ErroRegraDps,
    Ibscbs,
    Prestador,
    Tomador,
    Tributacao,
    construir_dps,
    dps_para_bytes,
    extrair_id,
    versao_da_dps,
)
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.executor import em_thread
from app.nfse.factory import cliente_sefin
from app.nfse.leiaute import versao_do_xml, versao_no_ambiente, versao_para_emissao
from app.nfse.leitura import conferir_serie_na_chave, ler_nfse
from app.nfse.procuracao import ResultadoProcuracao, SituacaoProcuracao, avaliar
from app.nfse.roteamento import DecisaoRota, decidir_rota
from app.nfse.schemas import GruposNt009In
from app.nfse.signer import ErroAssinatura, assinar_dps
from app.nfse.simulada import adapter_da_nota, transporte_da_nota
from app.tax import indicadores_operacao
from app.tax.indicadores_operacao import Situacao
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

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


class RegraDpsRecusada(ErroDeEmissao):
    """A configuração fiscal ou o pedido levaria a nota a uma recusa certa; nada foi aberto, numerado nem enviado.

    Carrega `regra` (o código do Anexo I, o tipo do XSD ou o campo do leiaute) e `campo` (a chave da configuração ou do
    pedido a corrigir).
    """

    def __init__(self, motivo: str, *, regra: str, campo: str) -> None:
        super().__init__(motivo)
        self.regra = regra
        self.campo = campo


class RepresentacaoNaoAutorizada(ErroDeEmissao):
    """O certificado não é do emitente e não há procuração vigente que autorize (ADR-016).

    Carrega `situacao` (`AUSENTE`, `VENCIDA`, `REVOGADA`, ...) porque "sem permissão" não diz ao operador se ele
    precisa conceder a procuração, renová-la ou descobrir que ela foi revogada.
    """

    def __init__(self, motivo: str, *, situacao: str) -> None:
        super().__init__(motivo)
        self.situacao = situacao


def data_da_competencia(invoice: Invoice, hoje: date) -> date:
    """A data que vai em `dCompet` ou na `Competencia` do RPS: a pedida ou, no mês corrente, o dia da emissão.

    Fatura de outro mês sem `data_competencia` é recusada: a nota sairia com competência diferente da pedida.
    """
    try:
        return competencia_nfse.data_da_nota(
            invoice.competencia, competencia_nfse.data_gravada(invoice), hoje
        )
    except competencia_nfse.ErroCompetencia as exc:
        raise RegraDpsRecusada(str(exc), regra="dCompet", campo=competencia_nfse.CAMPO) from exc


def regime_na_competencia(config: TenantFiscalConfig, data: date, hoje: date) -> regimes.Regime:
    """O regime do prestador na data de competência; data que o cadastro não cobre é recusada, com a orientação."""
    try:
        return regimes.na_competencia(config, data, hoje)
    except regimes.RegimeDesconhecido as exc:
        raise RegraDpsRecusada(str(exc), regra="opSimpNac", campo="regime_inicio") from exc


def _conferir_regras_da_competencia(config: TenantFiscalConfig, data: date, hoje: date) -> None:
    """E0015 e E0850, as regras de `dCompet` que se decidem sem cadastro, antes do certificado e do número."""
    if data > hoje:
        raise RegraDpsRecusada(
            f"{competencia_nfse.CAMPO} {data.isoformat()} é posterior à emissão ({hoje.isoformat()}): a NFS-e nacional "
            "não aceita competência futura (regra E0015)",
            regra="E0015",
            campo=competencia_nfse.CAMPO,
        )
    if data < INICIO_IBSCBS and _ibscbs_da_config(config) is not None:
        raise RegraDpsRecusada(
            "a configuração fiscal tem o grupo IBS/CBS (c_ind_op, c_class_trib), que só é aceito a partir da "
            f"competência 01/01/2026 (regra E0850); a nota é de {data.isoformat()}",
            regra="E0850",
            campo="c_ind_op",
        )


async def _config_do_tenant(
    sessao: AsyncSession,
    tenant_id: Any,
    ambiente: AmbienteFiscal,
    municipio_ibge: str | None = None,
    *,
    prestador_cnpj: str | None = None,
    preferir_cnpj: str | None = None,
) -> TenantFiscalConfig:
    """Configuração fiscal a usar na emissão.

    Um tenant pode ter configuração por prestador, município e ambiente (duas filiais no mesmo município, ONB-071).
    `prestador_cnpj` é o do pedido: vale a configuração dele, ou a que não diz CNPJ (o do certificado, que quem emite
    confere). `preferir_cnpj` só desempata: o titular do A1 na rota municipal e o prestador da nota na substituição.

    Quando existe **mais de uma** para o mesmo ambiente e o chamador não diz qual, escolher uma em silêncio é o pior
    resultado possível: a nota sai com o município ou a filial errada, com chave e tudo, e o erro só aparece na
    apuração. Por isso aqui levanta erro pedindo o que falta.
    """
    consulta = select(TenantFiscalConfig).where(
        TenantFiscalConfig.tenant_id == tenant_id,
        TenantFiscalConfig.ambiente == ambiente,
    )
    if municipio_ibge:
        consulta = consulta.where(TenantFiscalConfig.municipio_ibge == municipio_ibge)

    resultado = await sessao.execute(consulta.order_by(TenantFiscalConfig.created_at))
    configs = list(resultado.scalars().all())
    if prestador_cnpj is not None:
        configs = [c for c in configs if c.cnpj_prestador == prestador_cnpj] or [
            c for c in configs if not c.cnpj_prestador
        ]
    elif preferir_cnpj and len({c.municipio_ibge for c in configs}) == 1 < len(configs):
        configs = [c for c in configs if c.cnpj_prestador == preferir_cnpj] or configs

    if not configs:
        alvo = f" no município {municipio_ibge}" if municipio_ibge else ""
        if prestador_cnpj is not None:
            alvo += f" para o prestador {cnpj_recebido(prestador_cnpj)}"
        raise ConfiguracaoFiscalAusente(
            f"nenhuma configuração fiscal para o ambiente {ambiente.value!r}{alvo}. "
            "Cadastre com PUT /v1/me/config-fiscal antes de emitir."
        )

    if len(configs) > 1 and len({c.municipio_ibge for c in configs}) == 1:
        raise ConfiguracaoFiscalAmbigua(
            f"este tenant tem mais de um prestador no município {configs[0].municipio_ibge} e ambiente "
            f"{ambiente.value!r} ({', '.join(c.cnpj_prestador or 'titular do certificado' for c in configs)}). "
            "Informe `prestador_cnpj` na emissão: a nota não escolhe a filial por conta própria."
        )
    if len(configs) > 1:
        municipios = ", ".join(sorted(c.municipio_ibge for c in configs))
        raise ConfiguracaoFiscalAmbigua(
            "este tenant tem configuração fiscal para mais de um município "
            f"({municipios}) no ambiente {ambiente.value!r}. Informe `municipio_ibge` "
            "na emissão: a nota não pode escolher o município por conta própria."
        )

    return configs[0]


def rota_da_configuracao(
    config: TenantFiscalConfig, competencia: str | None, regime: regimes.Regime
) -> DecisaoRota:
    """A rota (nacional ou municipal) que a emissão vai seguir com esta configuração, competência e regime.

    `regime` é o da data de competência, que a E0039 pede (`regime_na_competencia`), e não o de hoje.
    """
    return decidir_rota(
        aderente_emissor_nacional=config.aderente_emissor_nacional,
        aderente_confirmado=config.aderente_confirmado_em is not None,
        simples_nacional=regime.simples_nacional,
        optante_mei=regime.optante_mei,
        competencia=competencia,
        ambiente=str(config.ambiente),
    )


#: Chaves do `payload` da fatura em que o contrato v2 guarda o conteúdo fiscal do pedido: a DPS da nacional
#: (`pedido_v2.CHAVE`) e o RPS da municipal (`app.contrato_v2.nfse_municipal.CHAVE`). Corpo de outra origem (evento de
#: parceiro) não pode trazê-las.
CHAVES_DO_CONTRATO_V2: frozenset[str] = frozenset({pedido_v2.CHAVE, "conteudo_v2"})

#: A rota que o pedido pediu: `nacional` (corpo da DPS no `/v2/nfse-nacional`), `municipal` (corpo do RPS no
#: `/v2/nfse-municipal`) ou `None` (fatura da v1, cuja rota é a do cadastro).
RotaPedida = Literal["nacional", "municipal"] | None


@dataclass(frozen=True, slots=True)
class RotaDaEmissao:
    """A decisão de rota de uma NFS-e e o regime que vai no documento (`opSimpNac` ou `OptanteSimplesNacional`)."""

    regime: regimes.Regime
    decisao: DecisaoRota


def regime_declarado(payload: dict[str, Any] | None) -> tuple[regimes.Regime | None, RotaPedida]:
    """O regime que o pedido do v2 declara (`emitente.regTrib.opSimpNac`) e a rota do modelo dele.

    A fatura da v1 não declara regime: `(None, None)`.
    """
    from app.contrato_v2 import nfse_municipal

    nacional = pedido_v2.do_payload(payload)
    if nacional is not None:
        return pedido_v2.regime(nacional), "nacional"
    municipal = nfse_municipal.conteudo_da_fatura(payload)
    if municipal is not None:
        return pedido_v2.regime(municipal), "municipal"
    return None, None


def decidir_rota_da_emissao(
    config: TenantFiscalConfig,
    data: date,
    hoje: date,
    *,
    declarado: regimes.Regime | None,
    pedida: RotaPedida,
) -> RotaDaEmissao:
    """**O ponto único da decisão de rota da NFS-e** (E0039): emissão unitária, lote, substituição e conferência do
    município, na v1 e no `/v2`, decidem aqui, antes de qualquer reserva, gravação ou transmissão.

    - O regime é o que o pedido declara; sem declaração (v1), o do cadastro na data de competência, e data que o cadastro
      não cobre é recusada (`regime_na_competencia`).
    - Pedido e cadastro, quando o cadastro conhece o regime da data, têm de dizer o mesmo regime: regime diferente é
      recusa, com o campo, e nunca transmissão, leve ele à mesma rota ou não (E0160).
    - O pedido de um modelo nunca sai pela rota do outro: o do `/v2/nfse-municipal` só pela municipal, e o do
      `/v2/nfse-nacional` nunca pela municipal.
    """
    mes = competencia_nfse.mes(data)
    if declarado is None:
        regime = regime_na_competencia(config, data, hoje)
    else:
        regime = declarado
        cadastro = regimes.conhecido(config, data, hoje)
        if cadastro is not None and cadastro != declarado:
            # Como a E0160 da nacional: o regime vai no documento (`opSimpNac` ou `OptanteSimplesNacional`) e muda a
            # tributação; se o cadastro sabe outro para a data, um dos dois está errado, mesmo que a rota seja a mesma.
            raise RegraDpsRecusada(
                f"`emitente.regTrib.opSimpNac` {declarado.op_simp_nac} diverge do regime do cadastro em "
                f"{data.isoformat()} (opSimpNac {cadastro.op_simp_nac}): corrija o pedido ou o cadastro em PUT "
                "/v1/me/config-fiscal; a nota não sai com um regime que o outro contradiz (E0160, E0039)",
                regra="E0160",
                campo="emitente.regTrib.opSimpNac",
            )
    decisao = rota_da_configuracao(config, mes, regime)
    fora = (pedida == "municipal" and decisao.rota != "municipal") or (
        pedida == "nacional" and decisao.rota == "municipal"
    )
    if fora:
        origem = (
            f"`emitente.regTrib.opSimpNac` {regime.op_simp_nac}"
            if declarado is not None
            else f"o regime do cadastro em {data.isoformat()} (opSimpNac {regime.op_simp_nac})"
        )
        raise RegraDpsRecusada(
            f"{origem}: a NFS-e de {mes} sai pela rota {decisao.rota} ({decisao.motivo}), e o pedido é da "
            f"{pedida}; nada foi transmitido",
            regra="E0039",
            campo="emitente.regTrib.opSimpNac" if declarado is not None else "regime_inicio",
        )
    return RotaDaEmissao(regime, decisao)


async def _notificar_autorizacao(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    extra: dict[str, Any] | None = None,
) -> None:
    """Registra o evento de webhook da nota autorizada (`extra`: campos a mais do payload, como `substitui`)."""
    await avisar_desfecho(
        sessao,
        tenant,
        invoice,
        "nfse.autorizada",
        {
            "chave": documento.chave,
            "valor": str(invoice.valor_servico),
            "competencia": invoice.competencia,
            "idempotency_key": invoice.idempotency_key,
            "tipo_documento": documento.tipo_documento.value,
            **(extra or {}),
        },
    )


#: Posta pelas rotas de evento do `/v2` na sessão: lá o aviso do estado sai depois do `evento.registrado`, por elas.
AVISO_PELO_V2 = "aviso_do_cancelamento_pelo_v2"


async def avisar_cancelamento(
    sessao: AsyncSession, tenant: Tenant, invoice: Invoice, documento: FiscalDocument
) -> None:
    """`nfse.cancelada`, na transação que grava o cancelamento. A substituída avisa `nfse.substituida`, e só."""
    if sessao.info.get(AVISO_PELO_V2):
        return
    await avisar_desfecho(
        sessao,
        tenant,
        invoice,
        "nfse.cancelada",
        {
            "chave": documento.chave,
            "idempotency_key": invoice.idempotency_key,
            "tipo_documento": documento.tipo_documento.value,
        },
    )


async def avisar_desfecho(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    tipo_evento: str,
    campos: dict[str, Any],
    *,
    recusa: dict[str, Any] | None = None,
) -> None:
    """Um aviso por fato da NFS-e, na transação do desfecho. Nota do `/v2` avisa `documento.estado_alterado` (ONB-060/126),
    sem valor nem competência; as outras, o `tipo_evento` com `invoice_id` e `campos`.

    Isolado e tolerante a falha de propósito: webhook é notificação, não parte da
    transação fiscal. Se a criação do registro falhar, o desfecho continua gravado
    e o erro vai para o log — o inverso seria perder nota porque o cliente tem
    endpoint mal configurado.
    """
    from app.api.v2.nfse import acompanhar_fatura
    from app.webhooks import service as webhook_service

    try:
        if await acompanhar_fatura(sessao, tenant, invoice, recusa):
            return
        await webhook_service.enfileirar(
            sessao,
            tenant,
            tipo_evento=tipo_evento,
            payload={"invoice_id": str(invoice.id), **campos},
            consumidor_origem=invoice.consumidor_id,
        )
    except Exception as exc:
        logger.warning(
            "webhook_nao_enfileirado",
            extra={"invoice_id": str(invoice.id), "erro": descrever_erro(exc, limite=200)},
        )


def _data_da_emissao(invoice: Invoice) -> date:
    """Data considerada para a vigência da procuração.

    A DPS é emitida hoje, não na competência: usar `competencia` faria uma procuração vencida "voltar a valer" só
    porque a fatura é de mês anterior.
    """
    criado = getattr(invoice, "created_at", None)
    return em_brasilia(criado).date() if criado else hoje_em_brasilia()


async def _decidir_procuracao(
    sessao: AsyncSession,
    *,
    tenant_id: Any,
    outorgante: str,
    procurador: str,
    data_emissao: date,
) -> ResultadoProcuracao:
    """Carrega as procurações do par no tenant e decide. Consulta escopada: outro tenant não vaza autorização.

    Matriz e filial não precisam de procuração: a regra E0718 ("Validar CNPJ BASE - Uma matriz pode representar uma filial e
    vice-versa") compara as 8 primeiras posições. O texto é o mesmo no Anexo I v1.01 (RN DPS_NFS-e 1.01 #662) e no v1.02
    (aba "RN DPS_NFS-e 1.02", linha 692). O resto é a ADR-016 (docs/DECISOES.md, 2026-12-04).
    """
    if mesma_raiz(outorgante, procurador):
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.TITULAR,
            outorgante=outorgante,
            procurador=procurador,
            permite=True,
            motivo="o certificado é de outro estabelecimento da mesma empresa (CNPJ-base, E0718)",
        )
    registros = (
        await sessao.execute(
            select(Procuracao).where(
                Procuracao.tenant_id == tenant_id,
                Procuracao.outorgante_cnpj.in_([outorgante, normalizar_cnpj(outorgante)]),
                Procuracao.procurador_cnpj.in_([procurador, normalizar_cnpj(procurador)]),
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


def _conferir_indicador_operacao(c_ind_op: str | None, quando: date) -> None:
    """Recusa `c_ind_op` fora do catálogo do Anexo VII ou fora de vigência na data de competência.

    Roda antes de abrir certificado e de reservar número: a recusa é local e não gasta DPS. A data é a
    de `dCompet`, a que a calculadora oficial usa na consulta (Anexo I v1.02, linhas 610 e 611). Sem
    `c_ind_op` (do pedido v2 ou da configuração) não há o que conferir — completude do grupo da configuração
    continua sendo decidida em `_ibscbs_da_config`.
    """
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
            f"{quando.isoformat()} (data de competência da nota)"
        )
    raise IndicadorOperacaoRecusado(motivo, situacao=situacao.value, c_ind_op=c_ind_op, data=quando)


#: Teto exclusivo de `pTotTribSN` (`TSDec2V2`: até 2 dígitos inteiros e 2 casas, ou seja, de 0 a 99,99).
_TETO_P_TOT_TRIB_SN = Decimal(100)
_DUAS_CASAS = Decimal("0.01")


def _p_tot_trib_sn(config: TenantFiscalConfig) -> Decimal | None:
    """`pTotTribSN` de `extra["p_tot_trib_sn"]` (ME/EPP), `None` sem a chave; valor fora do `TSDec2V2` é recusado.

    O percentual é o da alíquota nominal da faixa do Simples (FAQ NFS-e v1.5, assunto 20.5). Sem ele a ME/EPP sai com
    `pTotTrib` (E0712: `indTotTrib` nunca); com valor que o XSD recusaria, a recusa é local e não ecoa o valor.
    """
    bruto = (config.extra or {}).get("p_tot_trib_sn")
    if bruto in (None, ""):
        return None
    try:
        valor = Decimal(str(bruto))
    except InvalidOperation:
        valor = None
    if (
        valor is None
        or not valor.is_finite()
        or valor.is_signed()
        or valor >= _TETO_P_TOT_TRIB_SN
        # A DPS leva duas casas. O que conta é o valor, não a escrita: "6.500" é 6,50; 99,995 sairia "100.00", fora do
        # tipo, e 6,005 sairia outro número.
        or valor != valor.quantize(_DUAS_CASAS)
    ):
        raise RegraDpsRecusada(
            "o percentual aproximado da alíquota do Simples Nacional (pTotTribSN, `TSDec2V2` do XSD) vai de 0 a "
            "99,99, com até 2 casas decimais; corrija `p_tot_trib_sn` em tenant_fiscal_configs.extra",
            regra="TSDec2V2",
            campo="p_tot_trib_sn",
        )
    return valor


def _conferir_configuracao(
    config: TenantFiscalConfig, regime: regimes.Regime, d_compet: date, hoje: date
) -> None:
    """O que a configuração fiscal põe na DPS, conferido antes do certificado e do número."""
    _conferir_regras_da_competencia(config, d_compet, hoje)
    _conferir_indicador_operacao(str((config.extra or {}).get("c_ind_op") or ""), d_compet)
    if regime.op_simp_nac == "3":
        # Valor de `p_tot_trib_sn` fora do XSD seria rejeição certa.
        _p_tot_trib_sn(config)


def entrada_da_dps(
    invoice: Invoice,
    config: TenantFiscalConfig,
    *,
    numero_dps: int,
    prestador_cnpj: str,
    settings: Settings,
    agora: datetime,
    versao_leiaute: VersaoLeiaute,
    d_compet: date,
    regime: regimes.Regime,
) -> DpsInput:
    """A DPS da fatura: do pedido v2 gravado nela ou, sem ele, da configuração fiscal. As duas fontes não se misturam."""
    conteudo = pedido_v2.do_payload(invoice.payload)
    if conteudo is None:
        return _montar_entrada(
            invoice=invoice,
            config=config,
            numero_dps=numero_dps,
            certificado_cnpj=prestador_cnpj,
            settings=settings,
            agora=agora,
            versao_leiaute=versao_leiaute,
            d_compet=d_compet,
            regime=regime,
        )
    if normalizar_cnpj(conteudo.emitente.CNPJ) != normalizar_cnpj(prestador_cnpj):
        raise ErroDeEmissao(
            "emitente.CNPJ não é o prestador da configuração fiscal deste município: cadastre o `cnpj_prestador` em PUT "
            "/v1/me/config-fiscal ou corrija o pedido"
        )
    return pedido_v2.montar(
        conteudo, config, numero_dps=numero_dps, enviada_em=agora, versao_leiaute=versao_leiaute
    )


def _montar_entrada(
    *,
    invoice: Invoice,
    config: TenantFiscalConfig,
    numero_dps: int,
    certificado_cnpj: str | None,
    settings: Settings,
    agora: datetime | None = None,
    versao_leiaute: VersaoLeiaute | None = None,
    d_compet: date | None = None,
    regime: regimes.Regime | None = None,
) -> DpsInput:
    """Converte fatura + configuração em `DpsInput`. `d_compet`: ver `data_da_competencia`; `regime`: o daquela data."""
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
        if not invoice.tomador_nome:
            raise ErroDeEmissao(
                "tomador com documento e sem nome: informe `tomador.nome` (toma/xNome)"
            )
        tomador = Tomador(
            nome=invoice.tomador_nome,
            documento=invoice.tomador_documento,
            email=invoice.tomador_email,
        )

    valor = Decimal(invoice.valor_servico)
    desconto = Decimal(invoice.valor_desconto or 0)
    if desconto and desconto >= valor:
        raise ErroDeEmissao(
            "desconto maior ou igual ao valor do serviço: a DPS ficaria com valor não positivo"
        )

    op_simp_nac = (regime or regimes.atual(config)).op_simp_nac
    reg_ap_trib_sn = str((config.extra or {}).get("reg_ap_trib_sn") or "1")
    mei = op_simp_nac == "2"
    # A configuração é a de hoje e a competência pode ser da época de MEI: o MEI não tem regime especial (E0174, linha
    # 253) nem código de tributação municipal (E0313, linha 376).
    reg_esp_trib = "0" if mei else str((config.extra or {}).get("reg_esp_trib") or "0")
    sem_incidencia = config.codigo_tributacao_nacional.startswith("99")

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
            reg_esp_trib=reg_esp_trib,
            reg_ap_trib_sn=reg_ap_trib_sn if op_simp_nac == "3" else None,
            inscricao_municipal=config.inscricao_municipal,
        ),
        tomador=tomador,
        c_trib_nac=config.codigo_tributacao_nacional,
        c_trib_mun=None if mei else str((config.extra or {}).get("c_trib_mun") or "") or None,
        c_loc_prestacao=config.municipio_ibge,
        x_desc_serv=invoice.descricao_servico,
        valor=valor,
        v_desc_incond=desconto or None,
        tributacao=Tributacao(
            # E0532 (Anexo I v1.02, linha 528): o serviço 99.XX.XX não tem incidência do ISSQN, tribISSQN = 4.
            trib_issqn="4" if sem_incidencia else "1",
            tp_ret_issqn="1",
            # E0617 (observado em produção restrita): prestador NÃO optante do
            # Simples (opSimpNac = 1) em município ATIVO no padrão nacional não
            # pode informar alíquota — quem calcula é o município. Informar a
            # alíquota nesse caso é recusa certa. E0602 (linha 567): sem incidência, alíquota nunca. E0600 (linha
            # 566): o MEI nunca. E0625 e E0631 (linhas 573 e 575): ME/EPP que apura pelo Simples só com retenção, e
            # daqui a nota sai sem ela. Sobra quem apura o ISSQN fora do Simples, sem regime especial (E0604, linha 568).
            p_aliq=(
                _aliquota_em_percentual(config.aliquota_iss)
                if op_simp_nac == "3"
                and reg_ap_trib_sn != "1"
                and reg_esp_trib == "0"
                and not sem_incidencia
                else None
            ),
            # E0712/E0710/E0713: só a ME/EPP leva pTotTribSN; o gerador escolhe o grupo de `totTrib` pelo regime.
            p_tot_trib_sn=_p_tot_trib_sn(config) if op_simp_nac == "3" else None,
        ),
        ibscbs=_ibscbs_da_config(config),
        ver_aplic=VER_APLIC_PADRAO,
        versao_leiaute=versao_leiaute,
        d_compet=d_compet,
    )


async def emitir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    municipio_ibge: str | None = None,
    prestador_cnpj: str | None = None,
    adapter: SefinAdapter | None = None,
    settings: Settings | None = None,
    transporte_municipal: TransporteSoapAbrasf | None = None,
) -> FiscalDocument:
    """Emite a NFS-e da fatura e devolve o documento autorizado.

    A fatura de uma tentativa do `/v2` tem a venda conferida depois do commit que grava o envio e antes da rede
    (`conferir_venda_da_fatura`), aqui e na retomada, nas duas rotas.

    Levanta :class:`ErroDeEmissao` para falha local,
    :class:`~app.nfse.errors.ErroSefin` para recusa/falha do autorizador (SEFIN ou município) e
    :class:`~app.nfse.abrasf204.roteamento.ErroRotaMunicipal` quando a rota é municipal e o município
    não tem registro utilizável. `adapter` só vale para o nacional; `transporte_municipal` só para o
    municipal (sem ele, o transporte mTLS do tenant).
    """
    from app.nfse import emissao_municipal

    conf = settings or get_settings()

    # 1) idempotência: documento já autorizado encerra aqui.
    existente = await documento_autorizado(sessao, invoice)
    if existente is not None:
        logger.info(
            "emissao_idempotente",
            extra={"invoice_id": str(invoice.id), "chave": existente.chave},
        )
        return existente
    if invoice.status is StatusFatura.PROCESSANDO:
        # Há uma tentativa sem desfecho: montar outra DPS ou outro RPS poderia gerar a segunda nota do mesmo serviço.
        return await _retomar(
            sessao,
            tenant,
            invoice,
            adapter=adapter,
            conf=conf,
            transporte_municipal=transporte_municipal,
        )

    config = await _config_do_tenant(
        sessao, tenant.id, invoice.ambiente, municipio_ibge, prestador_cnpj=prestador_cnpj
    )

    # Um instante só para a emissão inteira: competência, vigência do cIndOp, versão do leiaute, `dhEmi` e RPS. O
    # `dhEmi` do pedido v2 vai só no campo: versão, endpoint e estrutura são do instante real do envio.
    agora = datetime.now(FUSO_BR)
    conteudo = pedido_v2.do_payload(invoice.payload)
    d_compet = data_da_competencia(invoice, agora.date())
    # Parceiro pode não mandar a competência: sem ela a nota ficaria fora da apuração.
    invoice.competencia = invoice.competencia or competencia_nfse.mes(d_compet)
    declarado, pedida = regime_declarado(invoice.payload)
    # A decisão de rota é a mesma da conferência do `/v2`, do lote e da substituição (`decidir_rota_da_emissao`).
    rota = decidir_rota_da_emissao(
        config, d_compet, agora.date(), declarado=declarado, pedida=pedida
    )
    regime = rota.regime

    # 1b) Preflight de rota ANTES de assinar e transmitir (§77).
    #
    # Antes disto o sistema sempre tentava o Emissor Nacional: para município cujo parâmetro oficial
    # diz "não aderente", o erro só aparecia como rejeição E0312 depois de gerar, assinar e enviar.
    # Bloquear aqui evita transmissão fadada e diz qual pré-requisito falta.
    decisao = rota.decisao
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
    if pedida == "municipal" and emissor is None:
        # Segunda trava, independente da decisão: o corpo do RPS nunca vira DPS nacional, nem com a configuração tendo
        # os campos da nacional.
        raise ErroDeEmissao(
            "o pedido do /v2/nfse-municipal só sai pelo município; a DPS nacional não é montada a partir dele"
        )
    if not decisao.confirmado:
        logger.info(
            "rota_nao_confirmada",
            extra={"invoice_id": str(invoice.id), "motivo": decisao.motivo},
        )
    grupos = grupos_nt009.do_payload(invoice.payload)
    if emissor is not None and grupos.tem_grupos():
        raise ErroDeEmissao(grupos_nt009.SEM_GRUPOS_NO_RPS)

    # 1c) cIndOp contra o catálogo do Anexo VII, ANTES de abrir o certificado, reservar número e montar
    # a DPS. Só a rota nacional leva o grupo IBS/CBS; o RPS ABRASF não tem cIndOp.
    # A versão do leiaute nacional só existe na rota nacional: a ABRASF não depende desta escolha nem recebe um valor
    # dela (ADR 0017). `None` na rota municipal, que retorna antes de qualquer uso.
    versao: VersaoLeiaute | None = None
    if emissor is None:
        versao = versao_para_emissao(
            config.ambiente, agora, preferencia_producao=conf.nfse_versao_leiaute_producao
        )
        try:
            if conteudo is None:
                _conferir_configuracao(config, regime, d_compet, agora.date())
            else:
                _conferir_indicador_operacao(pedido_v2.c_ind_op(conteudo), d_compet)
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
    prestador_cnpj = _prestador_da_dps(config, certificado.cnpj, prestador_cnpj)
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
            agora=agora,
            competencia=d_compet,
            regime=regime,
        )
    )

    if emissor is None and grupos.tem_grupos():
        # Grupos da NT 009 conferidos na montagem ANTES da reserva: recusa local não gasta número de DPS.
        await _conferir_grupos(
            sessao, invoice, config, grupos, prestador_cnpj, conf, agora, versao, d_compet, regime
        )
    elif emissor is None and conteudo is None:
        # As regras do conteúdo também antes da reserva: a DPS da configuração recusada não gasta número nem a chave.
        _conferir_previa(
            _montar_entrada(
                invoice=invoice,
                config=config,
                numero_dps=1,
                certificado_cnpj=prestador_cnpj,
                settings=conf,
                agora=agora,
                versao_leiaute=versao,
                d_compet=d_compet,
                regime=regime,
            )
        )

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
            transporte=await transporte_da_nota(
                sessao,
                invoice,
                transporte_municipal
                or TransporteAbrasfDoTenant(
                    sessao, tenant.id, ambiente=config.ambiente.value, settings=conf
                ),
            ),
        )
    adapter = await adapter_da_nota(sessao, invoice, adapter)
    assert versao is not None  # rota nacional: decidida acima, antes do certificado e do número

    entrada = entrada_da_dps(
        invoice,
        config,
        numero_dps=numero_dps,
        prestador_cnpj=prestador_cnpj,
        settings=conf,
        agora=agora,
        versao_leiaute=versao,
        d_compet=d_compet,
        regime=regime,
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

    requisicao = {
        "id_dps": extrair_id(dps_assinada),
        "numero_dps": numero_dps,
        "serie": str(config.serie_dps or 1),
        "ambiente": config.ambiente.value,
        # A reconciliação consulta a DPS no endpoint da versão em que ela saiu.
        "versao_leiaute": versao.value,
    }
    # O cliente vem antes do commit: configuração recusada (host, par ambiente e versão) é local e não grava nada.
    cliente = cliente_sefin(adapter, conf, config.ambiente, certificado, versao)
    try:
        evento_id = await tentativa.iniciar(
            sessao,
            invoice,
            requisicao=requisicao,
            xml=dps_assinada.decode("utf-8"),
            mensagem="intenção gravada antes do envio da DPS à SEFIN",
        )
        await conferir_venda_da_fatura(sessao, tenant, invoice, evento_id, requisicao)
        return await _transmitir_dps(
            sessao,
            tenant,
            invoice,
            cliente=cliente,
            dps_assinada=dps_assinada,
            requisicao=requisicao,
            evento_id=evento_id,
        )
    finally:
        if adapter is None:
            cliente.fechar()


def _prestador_da_dps(
    config: TenantFiscalConfig, titular_cnpj: str | None, pedido_para: str | None
) -> str:
    """O CNPJ que a DPS declara: o da configuração ou, sem ele, o do titular do certificado; o pedido tem de ser dele."""
    prestador = (getattr(config, "cnpj_prestador", None) or "").strip() or titular_cnpj or ""
    if pedido_para is not None and pedido_para != normalizar_cnpj(prestador):
        raise ConfiguracaoFiscalAusente(
            f"a configuração do município {config.municipio_ibge} não diz o prestador e vale para o titular do "
            f"certificado, que não é o prestador pedido (`prestador_cnpj` ou `emitente.CNPJ`: {cnpj_recebido(pedido_para)}). "
            "Cadastre a filial com `cnpj_prestador` em PUT /v1/me/config-fiscal."
        )
    return prestador


async def dps_de_previa(
    sessao: AsyncSession,
    invoice: Invoice,
    *,
    municipio_ibge: str | None,
    prestador_cnpj: str | None,
    titular_cnpj: str | None,
    certificado: CertificadoA1,
    settings: Settings,
) -> tuple[bytes, VersaoLeiaute]:
    """A DPS da fatura, conferida, montada e assinada como a de `emitir`, para o papel de treino: nada é reservado,
    gravado nem enviado. O número é 1; quem assina é o certificado descartável; `titular_cnpj` é o do A1 ativo, se houver.
    """
    config = await _config_do_tenant(
        sessao, invoice.tenant_id, invoice.ambiente, municipio_ibge, prestador_cnpj=prestador_cnpj
    )
    agora = datetime.now(FUSO_BR)
    conteudo = pedido_v2.do_payload(invoice.payload)
    d_compet = data_da_competencia(invoice, agora.date())
    declarado, pedida = regime_declarado(invoice.payload)
    # Só o regime da competência: a rota, quem chama já a exigiu nacional, como o `/v2` antes de emitir.
    regime = decidir_rota_da_emissao(
        config, d_compet, agora.date(), declarado=declarado, pedida=pedida
    ).regime
    versao = versao_para_emissao(
        config.ambiente, agora, preferencia_producao=settings.nfse_versao_leiaute_producao
    )
    if conteudo is None:
        _conferir_configuracao(config, regime, d_compet, agora.date())
    else:
        _conferir_indicador_operacao(pedido_v2.c_ind_op(conteudo), d_compet)
    prestador = _prestador_da_dps(config, titular_cnpj or prestador_cnpj, prestador_cnpj)
    entrada = entrada_da_dps(
        invoice,
        config,
        numero_dps=1,
        prestador_cnpj=prestador,
        settings=settings,
        agora=agora,
        versao_leiaute=versao,
        d_compet=d_compet,
        regime=regime,
    )
    _conferir_previa(entrada)
    grupos = grupos_nt009.do_payload(invoice.payload)
    if grupos.tem_grupos():
        try:
            aplicar_grupos(entrada, grupos)
        except ErroDps as exc:
            raise ErroDeEmissao(str(exc)) from exc
    return assinar_dps(dps_para_bytes(entrada), certificado), versao


async def documento_autorizado(sessao: AsyncSession, invoice: Invoice) -> FiscalDocument | None:
    """A NFS-e gravada da fatura (documento com chave), ou `None`."""
    resultado = await sessao.execute(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == invoice.tenant_id,
            FiscalDocument.invoice_id == invoice.id,
            FiscalDocument.chave.is_not(None),
        )
    )
    return resultado.scalars().first()


#: HTTP em que o pedido chegou ao outro lado e a resposta não diz o que aconteceu com ele (erro interno, gateway). O 503
#: entra porque um gateway pode responder isso depois de repassar o pedido, e nenhuma fonte oficial garante o contrário.
#: Só o 429 é recusa por limite, antes do processamento.
_HTTP_SEM_VEREDITO = frozenset({500, 502, 503, 504})


def sem_veredito_da_sefin(erro: ErroSefin) -> bool:
    """A nota pode existir: queda depois do envio, resposta sem o XML ou erro interno do outro lado."""
    return (
        erro.pode_ter_sido_processada
        or erro.tipo is TipoErroFiscal.RESPOSTA_INVALIDA
        or erro.http_status in _HTTP_SEM_VEREDITO
    )


def como_ambiguo(erro: ErroSefin) -> ErroSefin:
    """O mesmo erro, com o tipo que diz ao cliente para consultar antes de repetir."""
    return ErroSefin(
        TipoErroFiscal.AMBIGUO,
        erro.resumo,
        erro.mensagens,
        http_status=erro.http_status,
        corpo=erro.corpo,
        ambiente=erro.ambiente,
    )


async def depois_da_rede(
    sessao: AsyncSession, tenant: Tenant, invoice_id: Any, evento_id: uuid.UUID
) -> tuple[Invoice, FiscalDocument | None, bool]:
    """A fatura relida com trava, a nota que outra requisição já gravou e se esta ainda é a dona da tentativa.

    Enquanto o autorizador respondia, a reconciliação (rota ou varredor) pode ter gravado a nota, e uma repetição pode
    ter retomado a tentativa vencida. Quem não é mais o dono não grava falha nem dúvida por cima.
    """
    invoice = await _reler(sessao, tenant, invoice_id)
    atual = await tentativa.ultima(sessao, invoice_id)
    dona = (
        invoice.status is StatusFatura.PROCESSANDO
        and atual is not None
        and atual.evento_id == evento_id
    )
    return invoice, await documento_autorizado(sessao, invoice), dona


async def encerrar_sem_envio(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice_id: uuid.UUID,
    evento_id: uuid.UUID,
    mensagem: str,
    *,
    requisicao: dict[str, Any],
) -> None:
    """Nada saiu: a fatura vai a `ERRO` com o motivo, e a tentativa deixa de reservar a repetição.

    O número não volta ao contador, e o evento da rota municipal diz qual RPS ficou sem uso (`RPS_SEM_USO`).

    Confirma aqui: a tentativa já está no banco, e o `rollback` posterior de quem trata recusa local (venda, lote, integração) a
    deixaria em voo. Fatura que outra requisição concluiu ou retomou não é tocada.
    """
    from app.nfse import emissao_municipal

    invoice, gravado, dona = await depois_da_rede(sessao, tenant, invoice_id, evento_id)
    if dona and gravado is None:
        municipal = requisicao.get("rota") == emissao_municipal.ROTA_ABRASF
        await _registrar_evento(
            sessao,
            invoice,
            "erro_local",
            mensagem=f"{mensagem}; {emissao_municipal.RPS_SEM_USO}" if municipal else mensagem,
            requisicao=requisicao,
        )
        invoice.status = StatusFatura.ERRO
        invoice.erro = mensagem
    await sessao.commit()


async def conferir_venda_da_fatura(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    evento_id: uuid.UUID,
    requisicao: dict[str, Any],
) -> None:
    """Uma venda, uma nota, com o envio já gravado e antes da rede (`app.contrato_v2.venda.conferir_fatura_e_soltar`).
    Barrada, nada sai, e a fatura termina `ERRO`, sem nota."""
    from app.contrato_v2.venda import conferir_fatura_e_soltar

    invoice_id = invoice.id
    try:
        await conferir_fatura_e_soltar(sessao, tenant, invoice)
    except ErroDeCliente as exc:
        await encerrar_sem_envio(
            sessao, tenant, invoice_id, evento_id, str(exc), requisicao=requisicao
        )
        raise


async def registrar_sem_desfecho(
    sessao: AsyncSession, invoice: Invoice, erro: ErroSefin, requisicao: dict[str, Any]
) -> None:
    """Encerra a tentativa sem desfecho. A nota **pode** existir: marcar ERRO seria mentir, e não registrar nada
    deixaria a fatura em PROCESSANDO sem explicação (§101). A `requisicao` é o que a reconciliação consulta."""
    await _registrar_evento(
        sessao,
        invoice,
        tentativa.SEM_DESFECHO,
        status=erro.tipo.value,
        mensagem=str(erro),
        resposta=erro.as_dict(),
        requisicao=requisicao,
    )


async def _transmitir_dps(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    cliente: SefinAdapter,
    dps_assinada: bytes,
    requisicao: dict[str, Any],
    evento_id: uuid.UUID,
    reenvio: bool = False,
) -> FiscalDocument:
    """Envia a DPS da tentativa já gravada, sem trava nenhuma, e grava o desfecho com a fatura relida.

    `reenvio`: a mesma DPS já pode ter chegado antes. A recusa então não prova nada sozinha (a SEFIN recusa a segunda
    DPS de mesmo identificador), e a consulta decide: só o `E2404` da DPS deixa a recusa valer.
    """
    invoice_id = invoice.id
    resposta: RespostaEmissao | None = None
    falha: ErroSefin | None = None
    sem_nota = False
    try:
        resposta = await em_thread(cliente.emitir, dps_assinada)
    except ErroSefin as erro:
        falha = erro
        # Timeout ambíguo: a nota pode existir. Consultar antes de acusar falha.
        if sem_veredito_da_sefin(erro) or reenvio:
            resposta, sem_nota = await _perguntar_pela_dps(cliente, str(requisicao["id_dps"]), erro)

    invoice, gravado, dona = await depois_da_rede(sessao, tenant, invoice_id, evento_id)
    if gravado is not None:
        logger.warning(
            "emissao_resposta_atrasada",
            extra={"invoice_id": str(invoice_id), "chave": gravado.chave},
        )
        return gravado
    if resposta is not None:
        if falha is not None:
            logger.warning(
                "emissao_recuperada_apos_timeout",
                extra={"invoice_id": str(invoice_id), "chave": resposta.chave_acesso},
            )
        documento = await _persistir_autorizacao(
            sessao,
            invoice=invoice,
            resposta=resposta,
            dps_assinada=dps_assinada,
            ambiente=invoice.ambiente,
        )
        await _notificar_autorizacao(sessao, tenant, invoice, documento)
        return documento
    assert falha is not None  # sem resposta só se chega aqui pela exceção
    if not dona:
        raise tentativa.concluida_por_outra()
    if sem_veredito_da_sefin(falha) or (reenvio and (falha.indica_duplicidade or not sem_nota)):
        ambiguo = como_ambiguo(falha)
        await registrar_sem_desfecho(sessao, invoice, ambiguo, requisicao)
        raise ambiguo from falha
    await _registrar_falha(sessao, invoice, falha, numero_dps=requisicao.get("numero_dps"))
    raise falha


async def _retomar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    adapter: SefinAdapter | None,
    conf: Settings,
    transporte_municipal: TransporteSoapAbrasf | None,
) -> FiscalDocument:
    """Fatura `PROCESSANDO`: consulta a tentativa anterior e só reenvia o que o autorizador diz não conhecer.

    O reenvio é o mesmo XML assinado, com o mesmo identificador. Sem resposta conclusiva, ou sem o XML guardado,
    nada é reenviado. A DPS 1.01 da Produção Restrita também não: provado que ela não gerou nota, a fatura termina `ERRO`.
    """
    from app.nfse import emissao_municipal

    invoice_id, ambiente = invoice.id, invoice.ambiente
    anterior = await tentativa.ultima(sessao, invoice_id)
    requisicao = {} if anterior is None else anterior.requisicao
    municipal = requisicao.get("rota") == emissao_municipal.ROTA_ABRASF
    if anterior is None or not (municipal or requisicao.get("id_dps")):
        raise ErroDeEmissao(
            "a tentativa anterior desta fatura não guardou o identificador da DPS ou do RPS: consulte o autorizador "
            "antes de emitir de novo; nada foi enviado"
        )
    tentativa.exigir_vencida(anterior)
    exigir_producao_habilitada(
        tenant,
        modelo=MODELO_NFSE_MUNICIPAL if municipal else MODELO_NFSE_NACIONAL,
        ambiente=invoice.ambiente,
    )
    cliente: SefinAdapter | None = None
    try:
        versao = _versao_gravada(requisicao)
    except (ValueError, TypeError) as exc:
        raise ErroDeEmissao(
            "a versão de leiaute gravada na tentativa anterior não é conhecida: a DPS não foi consultada para não ir "
            "ao endpoint errado; nada foi enviado"
        ) from exc
    if municipal:
        transporte_municipal = await transporte_da_nota(
            sessao,
            invoice,
            transporte_municipal
            or TransporteAbrasfDoTenant(
                sessao, tenant.id, ambiente=invoice.ambiente.value, settings=conf
            ),
        )
    else:
        adapter = await adapter_da_nota(sessao, invoice, adapter)
        # Antes da reserva: sem certificado a recusa é local, e a tentativa continua como estava.
        cliente, _ = await _cliente_da_reconciliacao(
            sessao, tenant, invoice.ambiente, adapter, conf, versao
        )
    try:
        # Decide com a fatura travada: duas repetições da mesma tentativa vencida não podem retomar as duas.
        invoice = await _reler(sessao, tenant, invoice_id)
        gravado = await documento_autorizado(sessao, invoice)
        if gravado is not None:
            return gravado
        atual = await tentativa.ultima(sessao, invoice_id)
        if (
            invoice.status is not StatusFatura.PROCESSANDO
            or atual is None
            or atual.evento_id != anterior.evento_id
        ):
            raise tentativa.concluida_por_outra()
        evento_id = await tentativa.iniciar(
            sessao,
            invoice,
            requisicao=requisicao,
            xml=anterior.xml,
            mensagem="retomada: consulta da tentativa anterior antes de qualquer reenvio",
        )
        invoice, negada = await _consultar_e_concluir(
            sessao,
            tenant=tenant,
            invoice_id=invoice_id,
            adapter=cliente,
            settings=conf,
            transporte_municipal=transporte_municipal,
        )
        motivo = None if negada is None else motivo_sem_reenvio(ambiente, requisicao)
        if motivo is not None:
            await encerrar_sem_envio(
                sessao, tenant, invoice_id, evento_id, motivo, requisicao=requisicao
            )
            raise ErroDeEmissao(motivo)
        if negada is not None and anterior.xml is not None:
            # A consulta abriu transação de leitura: termina aqui, antes do envio.
            await sessao.commit()
            await conferir_venda_da_fatura(sessao, tenant, invoice, evento_id, requisicao)
            if cliente is None:
                assert transporte_municipal is not None  # rota municipal: definido acima
                return await emissao_municipal.reenviar(
                    sessao,
                    tenant,
                    invoice,
                    requisicao=requisicao,
                    xml=anterior.xml.encode("utf-8"),
                    evento_id=evento_id,
                    transporte=transporte_municipal,
                    settings=conf,
                )
            return await _transmitir_dps(
                sessao,
                tenant,
                invoice,
                cliente=cliente,
                dps_assinada=anterior.xml.encode("utf-8"),
                requisicao=requisicao,
                evento_id=evento_id,
                reenvio=True,
            )
    finally:
        if cliente is not None and adapter is None:
            cliente.fechar()

    invoice, gravado, dona = await depois_da_rede(sessao, tenant, invoice_id, evento_id)
    if gravado is not None:
        return gravado
    if not dona:
        raise tentativa.concluida_por_outra()
    erro = ErroSefin(
        TipoErroFiscal.AMBIGUO,
        "a consulta da tentativa anterior não deu desfecho; nada foi reenviado",
        [MensagemSefin(None, "consulte de novo em POST /v1/emissoes/{id}/reconciliar")],
    )
    await registrar_sem_desfecho(sessao, invoice, erro, requisicao)
    raise erro


def _conferir_previa(previa: DpsInput) -> None:
    """A DPS da configuração com número provisório: regra do Anexo I violada ou forma que a montagem não aceita é
    recusa certa, antes da reserva (a mesma recusa local que a montagem daria depois dela)."""
    try:
        construir_dps(previa)
    except ErroRegraDps as exc:
        raise RegraDpsRecusada(str(exc), regra=exc.regra, campo=exc.campo) from exc
    except ErroDps as exc:
        raise ErroDeEmissao(str(exc)) from exc


def aplicar_grupos(entrada: DpsInput, grupos: GruposNt009In) -> None:
    """Os grupos do pedido na DPS, conferida inteira: regras da montagem e XSD da versão. A recusa é `ErroDps`."""
    try:
        grupos_nt009.aplicar(entrada, grupos)
    except grupos_nt009.GruposSemIbscbs as exc:
        raise ConfiguracaoFiscalAusente(str(exc)) from exc
    fora = pedido_v2.fora_do_xsd(dps_para_bytes(entrada), versao_da_dps(entrada))
    if fora:
        raise ErroDps("; ".join(dict.fromkeys(erro["motivo"] for erro in fora)))


async def _conferir_grupos(
    sessao: AsyncSession,
    invoice: Invoice,
    config: TenantFiscalConfig,
    grupos: GruposNt009In,
    prestador_cnpj: str,
    conf: Settings,
    agora: datetime,
    versao: VersaoLeiaute | None,
    d_compet: date,
    regime: regimes.Regime,
) -> None:
    """Monta a DPS com número provisório só para conferir os grupos do pedido; falha vira `erro_local`."""
    previa = _montar_entrada(
        invoice=invoice,
        config=config,
        numero_dps=1,
        certificado_cnpj=prestador_cnpj,
        settings=conf,
        agora=agora,
        versao_leiaute=versao,
        d_compet=d_compet,
        regime=regime,
    )
    try:
        aplicar_grupos(previa, grupos)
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
    return (await _perguntar_pela_dps(cliente, id_dps, erro_original))[0]


async def _perguntar_pela_dps(
    cliente: SefinAdapter, id_dps: str, erro_original: ErroSefin
) -> tuple[RespostaEmissao | None, bool]:
    """A nota da DPS, se deu para baixar, e se a SEFIN **afirmou** (404 com `E2404`) que não há nota. Consulta que falhou não afirma nada."""
    try:
        chave = await em_thread(cliente.consultar_dps, id_dps)
    except ErroSefin:
        return None, False
    if not chave:
        return None, True
    try:
        return await em_thread(cliente.consultar_nfse, chave), False
    except ErroSefin:
        logger.warning(
            "nota_existe_mas_nao_foi_baixada",
            extra={"chave": chave, "erro_original": erro_original.tipo.value},
        )
        return None, False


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
    if erro.tipo is TipoErroFiscal.REJEICAO:
        tenant = await sessao.get(Tenant, invoice.tenant_id)
        if tenant is not None:  # a chave estrangeira garante; sem a linha não há a quem avisar
            await avisar_desfecho(
                sessao,
                tenant,
                invoice,
                "nfse.rejeitada",
                {
                    "idempotency_key": invoice.idempotency_key,
                    "tipo_documento": TipoDocumento.NFSE.value,
                    "codigos": erro.codigos,
                },
                recusa=erro.as_dict(),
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
    xml: str | None = None,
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
            xml_evento=xml,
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

    A tentativa que a SEFIN afirma não ter gerado nota e que ninguém pode reenviar (`motivo_sem_reenvio`) termina a fatura em
    `ERRO`; só ela: a que outra requisição iniciou durante a consulta fica como está.
    """
    invoice, negada = await _consultar_e_concluir(
        sessao,
        tenant=tenant,
        invoice_id=invoice_id,
        adapter=adapter,
        settings=settings,
        transporte_municipal=transporte_municipal,
    )
    # Dentro da reserva a DPS pode estar a caminho: o "não consta" de agora ainda não é o desfecho.
    if negada is not None and not negada.recente:
        motivo = motivo_sem_reenvio(invoice.ambiente, negada.requisicao)
        if motivo is not None:
            await encerrar_sem_envio(
                sessao,
                tenant,
                invoice.id,
                negada.evento_id,
                motivo,
                requisicao=negada.requisicao,
            )
            await sessao.refresh(invoice)
    return invoice


def motivo_sem_reenvio(ambiente: AmbienteFiscal, requisicao: dict[str, Any]) -> str | None:
    """Por que a DPS desta tentativa, que a SEFIN afirma não ter gerado nota, não é reenviada; `None` se pode ser.

    Dois casos da NFS-e nacional (ADR 0017): a DPS assinada num leiaute que o ambiente não recebe mais (1.01 na Produção
    Restrita) e a da substituta, que nenhuma rota reenvia e que, em aberto, impede outra substituição da mesma nota.
    """
    from app.nfse import emissao_municipal

    if requisicao.get("rota") == emissao_municipal.ROTA_ABRASF:
        return None
    versao = _versao_gravada(requisicao)
    if versao_no_ambiente(ambiente, versao) == versao:
        if requisicao.get("substitui") is None:
            return None
        return (
            "a SEFIN respondeu que a DPS desta substituição não gerou nota, e nada foi reenviado. A nota original não foi "
            "substituída: peça a substituição de novo, com outra chave de idempotência (no /v2, outra referência)"
        )
    return (
        f"a DPS desta tentativa foi assinada no leiaute {versao.value}, e a Produção Restrita recebe o 1.02; a SEFIN respondeu "
        "que ela não gerou nota, e nada foi reenviado. Emita de novo, com outra chave de idempotência (no /v2, outra "
        "referência com `substitui_referencia`): a DPS nova sai no leiaute atual"
    )


def _versao_gravada(requisicao: dict[str, Any]) -> VersaoLeiaute:
    """A versão do leiaute em que a DPS saiu; `ValueError` quando o valor gravado não é conhecido.

    Tentativa gravada antes do 1.02 não tem a chave: era 1.01, o único leiaute de então.
    """
    return VersaoLeiaute(requisicao.get("versao_leiaute") or VersaoLeiaute.V1_01.value)


async def _consultar_e_concluir(
    sessao: AsyncSession,
    *,
    tenant: Tenant,
    invoice_id: Any,
    adapter: SefinAdapter | None,
    settings: Settings | None,
    transporte_municipal: TransporteSoapAbrasf | None,
) -> tuple[Invoice, tentativa.Tentativa | None]:
    """`reconciliar_emissao`, devolvendo também a tentativa consultada, se o autorizador afirmou que **não conhece** o documento.

    Só essa afirmação (404 com `E2404` para a DPS; código do município para RPS inexistente) autoriza um reenvio. Consulta que falhou
    ou que não é conclusiva devolve `None`. A afirmação vale só para aquela tentativa: quem encerra a fatura confere, com
    ela travada, que o `evento_id` ainda é o último.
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
    adapter = await adapter_da_nota(sessao, invoice, adapter)
    transporte = await transporte_da_nota(
        sessao,
        invoice,
        transporte_municipal
        or TransporteAbrasfDoTenant(
            sessao, tenant.id, ambiente=invoice.ambiente.value, settings=conf
        ),
    )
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
            invoice = await emissao_municipal.reconciliar_confirmacao(
                sessao,
                tenant,
                invoice,
                vinculo_aberto,
                transporte=transporte,
                settings=conf,
            )
            return invoice, None
        cliente, proprio = await _cliente_da_reconciliacao(
            sessao, tenant, invoice.ambiente, adapter, conf, versao_do_xml(documento.xml_autorizado)
        )
        try:
            invoice = await substituicao.reconciliar_confirmacao(
                sessao, tenant, invoice, vinculo_aberto, cliente
            )
            return invoice, None
        finally:
            if proprio:
                cliente.fechar()
    if invoice.status is not StatusFatura.PROCESSANDO:
        raise ReconciliacaoInvalida(
            f"fatura não está em PROCESSANDO (status {invoice.status.value}); não há o que reconciliar"
        )

    # A tentativa mais recente: a fatura recusada e emitida de novo pelo lote ou pela integração tem mais de uma DPS.
    ultima = await tentativa.ultima(sessao, invoice.id)
    requisicao: dict[str, Any] = {} if ultima is None else ultima.requisicao
    xml_enviado = b"" if ultima is None or ultima.xml is None else ultima.xml.encode("utf-8")
    if requisicao.get("rota") == emissao_municipal.ROTA_ABRASF:
        # A rota municipal segue a mesma regra: pergunta ao município sem trava e relê a fatura travada para
        # gravar, dentro de `emissao_municipal.reconciliar`.
        invoice, nao_consta = await emissao_municipal.consultar_e_concluir(
            sessao,
            tenant,
            invoice,
            requisicao=requisicao,
            xml_enviado=xml_enviado or None,
            transporte=transporte,
            settings=conf,
        )
        return invoice, ultima if nao_consta else None
    id_dps = requisicao.get("id_dps")
    if not id_dps:
        raise ReconciliacaoInvalida(
            "a tentativa anterior não guardou o id da DPS; consulte a chave na SEFAZ antes de repetir"
        )

    # Valor desconhecido não vira 1.01 nem 1.02 por palpite: a consulta iria ao endpoint errado. Fica PROCESSANDO, com
    # o motivo na trilha.
    try:
        versao = _versao_gravada(requisicao)
    except (ValueError, TypeError):
        gravada = requisicao["versao_leiaute"]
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
        return invoice, None

    # O ambiente é o da fatura: a configuração fiscal não entra na consulta (o tenant pode ter mais de um município).
    cliente, proprio = await _cliente_da_reconciliacao(
        sessao, tenant, invoice.ambiente, adapter, conf, versao
    )

    substitui: dict[str, Any] | None = requisicao.get("substitui")
    evento_xml: bytes | None = None
    try:
        chave = await em_thread(cliente.consultar_dps, str(id_dps))
        if not chave:
            # A DPS não gerou nota: mantém PROCESSANDO e deixa a decisão com quem chamou.
            return invoice, ultima
        resposta = await em_thread(cliente.consultar_nfse, chave)
        if substitui is not None:
            # Substituta: a prova do cancelamento da substituída também é pergunta à SEFIN, antes de qualquer trava.
            evento_xml = await substituicao.evento_da_substituicao(cliente, str(substitui["chave"]))
    except ErroSefin as erro:
        logger.warning(
            "reconciliacao_inconclusiva",
            extra={"invoice_id": str(invoice.id), "erro": erro.tipo.value},
        )
        return invoice, None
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
        return invoice, None

    if substitui is not None:
        await substituicao.concluir(
            sessao,
            tenant,
            invoice,
            resposta=resposta,
            dps_assinada=xml_enviado,
            substitui=substitui,
            evento_xml=evento_xml,
        )
    else:
        documento = await _persistir_autorizacao(
            sessao,
            invoice=invoice,
            resposta=resposta,
            dps_assinada=xml_enviado,
            ambiente=invoice.ambiente,
        )
        await _notificar_autorizacao(sessao, tenant, invoice, documento)
    logger.warning(
        "emissao_reconciliada",
        extra={"invoice_id": str(invoice.id), "chave": resposta.chave_acesso},
    )
    return invoice, None


async def _cliente_da_reconciliacao(
    sessao: AsyncSession,
    tenant: Tenant,
    ambiente: AmbienteFiscal,
    adapter: SefinAdapter | None,
    conf: Settings,
    versao: VersaoLeiaute,
) -> tuple[SefinAdapter, bool]:
    """O cliente da SEFIN para consultar (o dublê, se veio) e se quem chama tem de fechá-lo.

    `versao` é a do documento ou da tentativa; o endpoint é o da versão em que o ambiente a atende.
    """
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
    # O uso do certificado é um fato e fica gravado já: a pergunta à SEFIN vem a seguir, e nada fica travado nela.
    await sessao.commit()
    no_ambiente = versao_no_ambiente(ambiente, versao)
    return cliente_sefin(None, conf, ambiente, certificado, no_ambiente), True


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

    Cada fatura é reconciliada na própria transação: uma falha não desfaz as anteriores. Só consulta, nunca reenvia.
    Não toca em tentativa vigente: `tentativa.RESERVA` é menor que `idade_min`. A que continua sem desfecho vai para
    o fim da fila (`updated_at`), senão as `limite` mais antigas ocupariam todas as varreduras.
    """
    conf = settings or get_settings()
    corte = datetime.now(UTC) - timedelta(minutes=idade_min)
    resultado = await sessao.execute(
        select(Invoice.id, Invoice.tenant_id)
        .where(
            Invoice.status == StatusFatura.PROCESSANDO,
            Invoice.updated_at <= corte,
            # Os outros documentos têm a consulta deles: aqui só ocupariam o limite da varredura.
            Invoice.tipo_documento == TipoDocumento.NFSE,
        )
        .order_by(Invoice.updated_at)
        .limit(limite)
    )
    # Só os ids: o `rollback` de uma falha expira os objetos, e a próxima volta leria uma fatura expirada.
    faturas = [(linha[0], linha[1]) for linha in resultado.all()]

    concluidas: list[Any] = []
    for fatura_id, tenant_id in faturas:
        tenant = await sessao.get(Tenant, tenant_id, populate_existing=True)
        if tenant is None:  # pragma: no cover - integridade referencial impede
            continue
        try:
            fatura = await reconciliar_emissao(
                sessao, tenant=tenant, invoice_id=fatura_id, adapter=adapter, settings=conf
            )
            status = fatura.status
            await sessao.commit()
        except Exception as exc:
            await sessao.rollback()
            logger.warning(
                "reconciliacao_varredura_falhou",
                extra={"invoice_id": str(fatura_id), "erro": descrever_erro(exc, limite=200)},
            )
            status = StatusFatura.PROCESSANDO
        if status is StatusFatura.AUTORIZADA:
            concluidas.append(fatura_id)
        if status is StatusFatura.PROCESSANDO:
            # Condicional no banco: se alguém concluiu ou retomou a fatura neste meio-tempo, nada muda.
            await sessao.execute(
                update(Invoice)
                .where(
                    Invoice.id == fatura_id,
                    Invoice.status == StatusFatura.PROCESSANDO,
                    Invoice.updated_at <= corte,
                )
                .values(updated_at=func.now())
                .execution_options(synchronize_session=False)
            )
            await sessao.commit()
    return concluidas
