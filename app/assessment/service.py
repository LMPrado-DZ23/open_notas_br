"""Apuração por tenant e competência, e geração de guia.

Consolida o que foi **efetivamente autorizado** na competência — documento
autorizado é o único que gera obrigação. Nota rejeitada, cancelada ou em erro não
entra na apuração, e isso é verificado no filtro, não presumido.

ISS usa a alíquota configurada no município do tenant; IBS/CBS usa o motor
tributário com a tabela do ano da competência. As duas fontes são declaradas na
resposta para que a conferência seja possível sem abrir o banco.

A alíquota de IBS/CBS do ano vem da tabela oficial; sem ela, da alíquota que o contribuinte informou com o
ato que a sustenta (`app/assessment/aliquotas.py`). A origem vai no payload (`fonte_aliquota_ibscbs`), copiada:
mudar a alíquota depois não altera a apuração gravada, só reconsolidar.

Fatura cujo IBS/CBS não pôde ser calculado deixa a apuração **pendente**, não
fechada: `total_tributos` fica nulo (zero, ou a soma das outras faturas, seria lido
como valor apurado), cada fatura vira uma pendência com o código do catálogo, e
nenhuma guia sai dela. Duas causas, dois códigos: sem alíquota (nem oficial, hoje só
2026, nem informada, nem o padrão de 2027) é `ALIQUOTA_REFERENCIA_AUSENTE`; qualquer outra recusa do
motor (`ErroCalculoTributario`, ou resultado com `valido=False`) é `CALCULO_TRIBUTARIO_INVALIDO`.

Competência entre o início que a lei previa e o da incidência (`app.tributario.incidencia`: 01 e 02/2027) não tem CBS nem
IBS a recolher: `total_tributos` é zero apurado, sem pendência de alíquota, e o payload leva um aviso.

Fatura com desconto acima do valor do serviço tem base de ISS negativa: o ISS dela é indeterminado. Ela vira
pendência `CALCULO_TRIBUTARIO_INVALIDO` antes do motor, e `total_iss` fica nulo pelo mesmo motivo de
`total_tributos` — o ISS negativo reduziria o das outras faturas, e zero no lugar seria total incompleto.

Sem alíquota de ISS configurada no município do tenant (`TenantFiscalConfig.aliquota_iss` nula, ou nenhuma
configuração no ambiente), o ISS de cada fatura também é indeterminado: ela vira pendência `ALIQUOTA_ISS_AUSENTE`,
`total_iss` fica nulo e o motor de IBS/CBS não é chamado, porque o ISS entra na base dele. Alíquota configurada
como zero é valor, não ausência: calcula ISS zero e a apuração fecha.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, TypedDict

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assessment import aliquotas
from app.assessment.providers import (
    DadosApuracao,
    ErroDeGuia,
    Guia,
    obter_provedor,
)
from app.contrato_v2 import nfse_municipal
from app.contrato_v2.prova import PARSER_SEGURO, apurado_pela_autoridade_nfse
from app.core.catalogo_erros import CodigoErro
from app.core.fiscal import hoje_em_brasilia
from app.core.idempotencia import travar
from app.db.models.enums import (
    AmbienteFiscal,
    ProvedorGuia,
    StatusApuracao,
    StatusFatura,
    TipoDocumento,
)
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.ops import TaxAssessment
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import pedido_v2
from app.nfse.servico import CHAVES_DO_CONTRATO_V2
from app.tax.rtc import (
    BaseCalculoNfse,
    ErroCalculoTributario,
    SemAliquotaDeReferencia,
    calcular_ibscbs,
)
from app.tributario import incidencia
from app.tributario.aliquotas_publicadas import aviso_da_aliquota

logger = logging.getLogger(__name__)

FORMATO_COMPETENCIA = 7  # AAAA-MM


class _AliquotasExplicitas(TypedDict, total=False):
    """Parâmetros de alíquota repassados ao motor quando a alíquota do ano é a informada."""

    aliquota_cbs: Decimal
    aliquota_ibs: Decimal


class ApuracaoComGuia(Exception):
    """A apuração já tem guia emitida: reconsolidar deixaria a guia sem lastro."""


class ApuracaoPendente(Exception):
    """Guia pedida para apuração pendente: o total de tributos não foi apurado.

    Não herda de `ErroDeApuracao` de propósito: a rota traduz aquela em 404, e isto é 409.
    """

    def __init__(self, mensagem: str, pendencias: list[dict[str, str]]) -> None:
        super().__init__(mensagem)
        self.pendencias = pendencias


class ErroDeApuracao(Exception):
    """Falha de apuração."""


class CompetenciaInvalida(ErroDeApuracao):
    """Competência em formato inválido."""


def validar_competencia(competencia: str) -> str:
    """Valida ``AAAA-MM`` e devolve normalizado."""
    if len(competencia) != FORMATO_COMPETENCIA or competencia[4] != "-":
        raise CompetenciaInvalida(
            f"competência deve ser AAAA-MM (ex.: 2026-11); recebeu {competencia!r}"
        )
    try:
        ano, mes = int(competencia[:4]), int(competencia[5:])
    except ValueError as exc:
        raise CompetenciaInvalida(f"competência inválida: {competencia!r}") from exc
    if not 2000 <= ano <= 2100 or not 1 <= mes <= 12:
        raise CompetenciaInvalida(f"competência fora de faixa: {competencia!r}")
    return competencia


async def _aliquota_iss(
    sessao: AsyncSession, tenant_id: Any, ambiente: AmbienteFiscal
) -> Decimal | None:
    """Alíquota de ISS configurada para o município do tenant."""
    resultado = await sessao.execute(
        select(TenantFiscalConfig)
        .where(
            TenantFiscalConfig.tenant_id == tenant_id,
            TenantFiscalConfig.ambiente == ambiente,
        )
        .order_by(TenantFiscalConfig.created_at)
    )
    config = resultado.scalars().first()
    if config is None or config.aliquota_iss is None:
        return None
    return Decimal(config.aliquota_iss)


def iss_apurado(xml_autorizado: str | None) -> Decimal | None:
    """O ISS da NFS-e emitida com os tributos do pedido: o `vISSQN` que a SEFIN apurou, nunca a alíquota do cadastro.

    Sem `vISSQN` (o XSD o deixa opcional), a própria nota autorizada decide: com `tribISSQN` diferente de 1
    (imunidade, exportação, não incidência) o ISS é zero; tributável sem o valor é indeterminado (`None`).
    """
    apurado = apurado_pela_autoridade_nfse(xml_autorizado) or {}
    if "vISSQN_cents" in apurado:
        return Decimal(apurado["vISSQN_cents"]) / 100
    if xml_autorizado is None:
        return None
    raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    tributacao = raiz.findtext(".//{*}infDPS/{*}valores/{*}trib/{*}tribMun/{*}tribISSQN")
    return Decimal("0.00") if tributacao not in (None, "1") else None


#: `tsValor` do leiaute ABRASF 2.04: até 15 dígitos, 2 casas, não negativo.
_VALOR_ABRASF = re.compile(r"[0-9]{1,13}(\.[0-9]{1,2})?")
#: `tsExigibilidadeISS` em que o manual ABRASF 2.04 (p. 9) diz que o ISS não é devido: não incidência (2), e isenção (3),
#: exportação (4) e imunidade (5), "calculado com alíquota zero". Exigível (1) e suspensa (6, 7) sem valor: indeterminado.
_ISS_ZERO_ABRASF = frozenset({"2", "3", "4", "5"})


def iss_apurado_municipal(xml_autorizado: str | None) -> Decimal | None:
    """O ISS da NFS-e municipal (ABRASF 2.04) emitida com os tributos do pedido: o `ValorIss` que o município informou.

    Sem `ValorIss` (o XSD o deixa opcional), a exigibilidade da declaração dentro da nota decide: não incidência,
    isenção, exportação ou imunidade é ISS zero; exigível ou suspensa sem o valor é indeterminado (`None`). Valor fora
    do `tsValor` não é lido.
    """
    if not xml_autorizado:
        return None
    try:
        raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    except etree.XMLSyntaxError:
        return None
    valor = raiz.findtext(".//{*}InfNfse/{*}ValoresNfse/{*}ValorIss")
    if valor is not None:
        valor = valor.strip()
        return Decimal(valor).quantize(Decimal("0.01")) if _VALOR_ABRASF.fullmatch(valor) else None
    exigibilidade = raiz.findtext(
        ".//{*}InfDeclaracaoPrestacaoServico/{*}Servico/{*}ExigibilidadeISS"
    )
    return Decimal("0.00") if (exigibilidade or "").strip() in _ISS_ZERO_ABRASF else None


async def _xml_das_notas(sessao: AsyncSession, faturas: list[Invoice]) -> dict[Any, str | None]:
    """O XML autorizado de cada fatura (o documento que tem a prova)."""
    linhas = await sessao.execute(
        select(FiscalDocument.invoice_id, FiscalDocument.xml_autorizado).where(
            FiscalDocument.invoice_id.in_([f.id for f in faturas]),
            FiscalDocument.tipo_documento == TipoDocumento.NFSE,
            FiscalDocument.xml_autorizado.is_not(None),
        )
    )
    return {fatura_id: xml for fatura_id, xml in linhas.all()}


async def consolidar(
    sessao: AsyncSession,
    tenant_id: Any,
    competencia: str,
    *,
    provedor: ProvedorGuia = ProvedorGuia.MAN,
    ambiente: AmbienteFiscal,
) -> TaxAssessment:
    """Consolida a competência e grava (ou atualiza) a apuração."""
    competencia = validar_competencia(competencia)
    ano = int(competencia[:4])

    # Duas consolidações simultâneas da mesma competência passam pelo `select` sem ver uma à outra
    # e a segunda morre na constraint única (`uq_tax_assessments_tenant_competencia_provedor`), que
    # o handler não converte — vira 500. Serializa o par antes de olhar, como a emissão faz com a
    # Idempotency-Key; a trava é liberada no commit/rollback.
    await travar(sessao, tenant_id, f"apuracao:{competencia}:{provedor}")

    # Só documento AUTORIZADO gera obrigação.
    resultado = await sessao.execute(
        select(Invoice)
        .join(FiscalDocument, FiscalDocument.invoice_id == Invoice.id)
        .where(
            Invoice.tenant_id == tenant_id,
            Invoice.status == StatusFatura.AUTORIZADA,
            FiscalDocument.tipo_documento == TipoDocumento.NFSE,
            Invoice.competencia == competencia,
        )
        .distinct()
    )
    faturas = list(resultado.scalars().all())

    aliquota_iss = await _aliquota_iss(sessao, tenant_id, ambiente)
    # Tributos do pedido (`/v2`): a DPS nacional (`pedido_v2.CHAVE`) ou o RPS municipal (`conteudo_v2`).
    do_pedido = [f for f in faturas if CHAVES_DO_CONTRATO_V2 & (f.payload or {}).keys()]
    xmls = await _xml_das_notas(sessao, do_pedido) if do_pedido else {}
    sem_incidencia = incidencia.em_transicao(date(ano, int(competencia[5:]), 1))
    # Oficial vence; sem oficial, a informada pelo tenant; sem nenhuma, o motor recusa e a fatura vira pendência.
    fonte_aliquota = None if sem_incidencia else await aliquotas.resolver(sessao, tenant_id, ano)
    # Só a informada vai ao motor como parâmetro; a oficial ele lê da própria tabela (com a repartição do IBS).
    aliquotas_informadas: _AliquotasExplicitas = (
        {"aliquota_cbs": fonte_aliquota.aliquota_cbs, "aliquota_ibs": fonte_aliquota.aliquota_ibs}
        if fonte_aliquota is not None and fonte_aliquota.informada
        else {}
    )

    total_servicos = Decimal("0.00")
    total_iss = Decimal("0.00")
    iss_indeterminado = False
    total_tributos = Decimal("0.00")
    importacoes = 0
    avisos: list[str] = []
    pendencias: list[dict[str, str]] = []
    if sem_incidencia:
        avisos.append(
            f"CBS e IBS de {competencia} zerados: a incidência começa em {incidencia.inicio_por_extenso()}, e o "
            f"destaque nos documentos até a véspera é teste, sem recolhimento ({incidencia.DOCUMENTO}, itens 1 e 3.2). "
            "PIS/Cofins, IPI e IOF-Seguros seguem devidos no regime atual (item 2) e não entram neste total"
        )
    elif fonte_aliquota is not None and fonte_aliquota.origem == aliquotas.ORIGEM_PADRAO:
        avisos.append(
            f"{aviso_da_aliquota(ano)}. Com redução, redutor ou outra alíquota, grave a sua em PUT "
            f"/v1/me/aliquotas-ibscbs/{ano} e consolide de novo"
        )

    for fatura in faturas:
        valor = Decimal(fatura.valor_servico)
        desconto = Decimal(fatura.valor_desconto or 0)
        base = valor - desconto
        quem_emite = pedido_v2.quem_emite(fatura.payload)
        if quem_emite == "1":
            total_servicos += valor
        else:
            # Importação de serviço: quem emite comprou o serviço, e a nota não é faturamento dele.
            importacoes += 1

        if base < 0:
            # Desconto acima do valor: a base do ISS (e a do IBS/CBS) seria negativa. O ISS da fatura não é
            # zero nem negativo, é indeterminado — somar o negativo reduziria o das outras, somar zero deixaria
            # o total incompleto. A fatura vira pendência e o total de ISS fica nulo. O motor não é consultado:
            # o dado é inválido com qualquer alíquota, e num ano sem alíquota ele esconderia isto atrás de
            # ALIQUOTA_REFERENCIA_AUSENTE.
            iss_indeterminado = True
            detalhe = (
                "BASE-NEGATIVA: o desconto supera o valor do serviço; as bases do ISS e do IBS/CBS não "
                f"podem ser negativas e o ISS da fatura é indeterminado (valor do serviço {valor:.2f}, "
                f"desconto {desconto:.2f})"
            )
            avisos.append(f"fatura {fatura.id}: {detalhe}")
            pendencias.append(
                {
                    "fatura_id": str(fatura.id),
                    "codigo": CodigoErro.CALCULO_TRIBUTARIO_INVALIDO.value,
                    "detalhe": detalhe,
                }
            )
            continue

        if fatura in do_pedido:
            # Tributos do pedido (`/v2`): `pAliq`, retenção, benefício e imunidade são da nota, não da configuração.
            municipal = nfse_municipal.CHAVE in (fatura.payload or {})
            xml = xmls.get(fatura.id)
            apurado = iss_apurado_municipal(xml) if municipal else iss_apurado(xml)
            if apurado is None:
                iss_indeterminado = True
                quem = "pelo município (`ValorIss`)" if municipal else "pela SEFIN (`vISSQN`)"
                detalhe = (
                    f"a NFS-e saiu com os tributos do pedido e a nota autorizada guardada não traz o ISS apurado {quem}: "
                    "o ISS da fatura é indeterminado, e o IBS/CBS (que tem o ISS na base) não foi calculado. A nota vem "
                    "sem o valor, e reconsultar não o traz, no optante do Simples sem retenção (o ISS é recolhido no "
                    "DAS), nos regimes especiais de valor fixo ou estimativa e na tributação fora do município (o "
                    "valor é o que o prestador declara ao município de incidência): apure esse ISS fora desta "
                    "apuração. Fora desses casos, reconsulte a nota e consolide de novo"
                )
                avisos.append(f"fatura {fatura.id}: {detalhe}")
                pendencias.append(
                    {
                        "fatura_id": str(fatura.id),
                        "codigo": CodigoErro.ISS_NAO_APURADO.value,
                        "detalhe": detalhe,
                    }
                )
                continue
            iss_fatura = apurado
        elif aliquota_iss is None:
            # Sem alíquota configurada o ISS da fatura é indeterminado, não zero: somar 0,00 fecharia a apuração com
            # ISS falso e liberaria guia. O IBS/CBS fica de fora pelo mesmo motivo — o ISS entra na base dele, e
            # calculá-lo com ISS zero daria valor errado com cara de apurado. Zero configurado não passa por aqui.
            iss_indeterminado = True
            detalhe = (
                "alíquota de ISS não configurada para o município do tenant no ambiente "
                f"{ambiente.value}: o ISS da fatura é indeterminado, e o IBS/CBS (que tem o ISS na base) não foi "
                "calculado; informe `aliquota_iss` em PUT /v1/me/config-fiscal e consolide de novo"
            )
            avisos.append(f"fatura {fatura.id}: {detalhe}")
            pendencias.append(
                {
                    "fatura_id": str(fatura.id),
                    "codigo": CodigoErro.ALIQUOTA_ISS_AUSENTE.value,
                    "detalhe": detalhe,
                }
            )
            continue
        else:
            iss_fatura = (base * aliquota_iss).quantize(Decimal("0.01"))
        total_iss += iss_fatura
        # Na importação o contribuinte do IBS e da CBS é o adquirente (LC 214/2025, art. 64, § 5º, V): o tomador, não o
        # intermediário que emitiu a nota.
        if sem_incidencia or quem_emite == "3":
            continue

        try:
            calculo = calcular_ibscbs(
                BaseCalculoNfse(
                    valor_servico=valor, desconto_incondicional=desconto, iss=iss_fatura
                ),
                ano_fato_gerador=ano,
                **aliquotas_informadas,
            )
        except ErroCalculoTributario as exc:
            # Fatura fora da soma é total subdeclarado: toda recusa do motor vira pendência. O aviso fica
            # (quem já lia `avisos` continua vendo); a pendência é o que impede fechar.
            if isinstance(exc, SemAliquotaDeReferencia):
                # A mensagem do motor fala do parâmetro do simulador; na apuração o caminho é outro.
                codigo = CodigoErro.ALIQUOTA_REFERENCIA_AUSENTE
                detalhe = (
                    f"não há alíquota de referência oficial nem alíquota informada pelo contribuinte para "
                    f"{ano}; grave-as com o ato que as sustenta em PUT /v1/me/aliquotas-ibscbs/{ano} e "
                    "consolide de novo"
                )
            else:
                codigo, detalhe = CodigoErro.CALCULO_TRIBUTARIO_INVALIDO, str(exc)
            avisos.append(f"fatura {fatura.id}: {detalhe}")
            pendencias.append(
                {"fatura_id": str(fatura.id), "codigo": codigo.value, "detalhe": detalhe}
            )
            continue

        if not calculo.valido:
            # Resultado inválido não levanta exceção: o motor devolve `valido=False` com valor zero. Somar esse
            # zero seria o mesmo total subdeclarado — vira pendência com o motivo e os valores da fatura.
            motivo = "; ".join(e.strip() for e in calculo.erros if e.strip())
            valores = f"valor do serviço {valor:.2f}, desconto {desconto:.2f}, ISS {iss_fatura:.2f}"
            detalhe = (
                f"{motivo} ({valores})" if motivo else f"cálculo de IBS/CBS inválido ({valores})"
            )
            avisos.append(f"fatura {fatura.id}: {detalhe}")
            pendencias.append(
                {
                    "fatura_id": str(fatura.id),
                    "codigo": CodigoErro.CALCULO_TRIBUTARIO_INVALIDO.value,
                    "detalhe": detalhe,
                }
            )
            continue

        total_tributos += calculo.valor_total

    if importacoes:
        avisos.append(
            f"{importacoes} NFS-e de importação de serviço fora de `total_servicos`: é serviço comprado, não faturamento. "
            "`total_iss` soma o ISS retido por quem emitiu; `total_tributos` soma o IBS e a CBS só quando quem emitiu é o "
            "tomador, que é o contribuinte (LC 214/2025, art. 64, § 5º, V)"
        )

    existente = await sessao.execute(
        select(TaxAssessment).where(
            TaxAssessment.tenant_id == tenant_id,
            TaxAssessment.competencia == competencia,
            TaxAssessment.provedor == provedor,
        )
    )
    apuracao = existente.scalars().first()
    if apuracao is not None and apuracao.guia_numero:
        # Decisão do dono (D22): recusar em vez de gerar guia órfã. Reconsolidar com guia emitida
        # deixaria número e linha digitável presos a uma apuração que não existe mais — e a guia
        # pode já ter sido paga. Cancelar a guia é ação explícita de quem conhece o fato.
        raise ApuracaoComGuia(
            f"a apuração {competencia}/{provedor.value} já tem guia emitida; "
            "cancele a guia antes de reconsolidar"
        )
    if apuracao is None:
        apuracao = TaxAssessment(tenant_id=tenant_id, competencia=competencia, provedor=provedor)
        sessao.add(apuracao)

    apuracao.total_servicos = total_servicos
    # Nulo só com fatura de ISS indeterminado, que já é pendência: o CHECK do banco amarra nulo a `pending`.
    apuracao.total_iss = None if iss_indeterminado else total_iss
    # Uma fatura sem tributo calculável basta: a soma das outras seria um total incompleto com cara de
    # total apurado. Nulo, não zero — e o CHECK do banco amarra nulo a `pending`.
    apuracao.total_tributos = None if pendencias else total_tributos
    apuracao.quantidade_documentos = len(faturas)
    apuracao.status = StatusApuracao.PENDENTE if pendencias else StatusApuracao.FECHADA
    apuracao.erro = None
    apuracao.payload = {
        "avisos": avisos,
        "pendencias": pendencias,
        "aliquota_iss": str(aliquota_iss) if aliquota_iss is not None else None,
        "ambiente": ambiente.value,
        "ano_fato_gerador": ano,
        # Cópia da alíquota usada: mudar ou apagar a informada depois não altera esta apuração.
        "fonte_aliquota_ibscbs": fonte_aliquota.para_payload() if fonte_aliquota else None,
        "faturas": [str(f.id) for f in faturas],
    }
    await sessao.flush()
    return apuracao


def pendencias_de(apuracao: TaxAssessment) -> list[dict[str, str]]:
    """Pendências gravadas na consolidação (vazio para apuração anterior ao estado pendente)."""
    return list((apuracao.payload or {}).get("pendencias", []))


async def gerar_guia(sessao: AsyncSession, apuracao: TaxAssessment) -> Guia:
    """Gera a guia da apuração com o provedor configurado.

    Apuração pendente é recusada antes do provedor, para **qualquer** provedor (inclusive o MAN, que só
    olha o ISS): a competência não está fechada. A recusa não grava nada — não é falha do provedor.
    """
    if apuracao.status == StatusApuracao.PENDENTE:
        pendencias = pendencias_de(apuracao)
        raise ApuracaoPendente(
            f"a apuração {apuracao.competencia}/{apuracao.provedor.value} está pendente: "
            f"{len(pendencias)} fatura(s) sem tributo apurado; nenhuma guia sai de apuração pendente",
            pendencias,
        )
    # CHECK do banco: total nulo só em `pending`.
    assert apuracao.total_tributos is not None and apuracao.total_iss is not None
    dados = DadosApuracao(
        tenant_id=str(apuracao.tenant_id),
        competencia=apuracao.competencia,
        total_servicos=Decimal(apuracao.total_servicos),
        total_iss=Decimal(apuracao.total_iss),
        total_tributos=Decimal(apuracao.total_tributos),
        quantidade_documentos=apuracao.quantidade_documentos,
    )
    provedor = obter_provedor(apuracao.provedor)
    try:
        guia = provedor.gerar(dados)
    except ErroDeGuia as exc:
        apuracao.status = StatusApuracao.FALHOU
        apuracao.erro = str(exc)
        await sessao.flush()
        raise

    apuracao.guia_numero = guia.numero
    apuracao.vencimento = guia.vencimento
    apuracao.linha_digitavel = guia.linha_digitavel
    apuracao.status = StatusApuracao.ABERTA
    apuracao.erro = None
    apuracao.payload = {
        **(apuracao.payload or {}),
        "guia": guia.to_dict(),
        "gerado_em": datetime.now(UTC).isoformat(),
    }
    await sessao.flush()
    return guia


async def listar(
    sessao: AsyncSession, tenant_id: Any, *, limite: int = 50, deslocamento: int = 0
) -> list[TaxAssessment]:
    resultado = await sessao.execute(
        select(TaxAssessment)
        .where(TaxAssessment.tenant_id == tenant_id)
        .order_by(TaxAssessment.competencia.desc())
        .limit(limite)
        .offset(deslocamento)
    )
    return list(resultado.scalars().all())


async def por_id(sessao: AsyncSession, tenant_id: Any, apuracao_id: Any) -> TaxAssessment:
    resultado = await sessao.execute(
        select(TaxAssessment).where(
            TaxAssessment.tenant_id == tenant_id, TaxAssessment.id == apuracao_id
        )
    )
    apuracao = resultado.scalars().first()
    if apuracao is None:
        raise ErroDeApuracao("apuração não encontrada")
    return apuracao


def competencia_de(quando: date | None = None) -> str:
    """Competência ``AAAA-MM`` da data informada (padrão: hoje em Brasília)."""
    momento = quando or hoje_em_brasilia()
    return f"{momento.year:04d}-{momento.month:02d}"
