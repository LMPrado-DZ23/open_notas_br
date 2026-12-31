"""Rota de manifestação do destinatário: registrar e consultar o histórico.

Por que é uma rota e não parte da emissão: manifestação é sobre nota **de terceiro**, recebida por DF-e. Ela não
exige que exista `fiscal_document` nosso — e é exatamente por isso que tem tabela própria.

A URL vem da tabela `webservices_sefaz` (`NFeRecepcaoEvento`) e é a do **Ambiente Nacional** (`uf = 'AN'`): o evento
de manifestação leva `cOrgao` 90, que é o AN, e não a UF da chave (o cancelamento, esse sim, vai à UF do emitente). A
página oficial "Relação de Serviços Web" lista o `RecepcaoEvento` 4.00 na seção Ambiente Nacional. **Sem linha
na tabela, a rota recusa** com `TRANSMISSAO_NAO_DISPONIVEL`: melhor dizer que não há endpoint cadastrado do que
inventar host.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.contrato_v2.tipos import Estrito
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import chave_da_rota
from app.core.marca_simulada import SobreDocumento
from app.core.retorno_de_evento import fault_no_evento
from app.core.transmissao import MODELO_NFE as SLUG_NFE
from app.core.transmissao import exigir_producao_habilitada
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.manifestacao import DESCRICOES, ErroManifestacao, ErroManifestacaoCnpjAlfa
from app.nfe.manifestacao_servico import (
    ManifestacaoRecusada,
    manifestacoes_da_chave,
    manifestar,
    orientacao_da_recusa,
    proxima_acao,
)
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.rbac.deps import Sujeito, exigir_permissao, sujeito_atual
from app.rbac.permissoes import Permissao
from app.recebidos.manifestacao_nfe import acertar_nota, registrada_em

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
#: `cOrgao` 90 da manifestação: o endpoint é o da linha `AN` (ver docstring do módulo).
UF_AMBIENTE_NACIONAL = "AN"
TipoManifestacao = Literal["210200", "210210", "210220", "210240"]


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte HTTP real com o A1 do tenant (mTLS), montado pelo ponto único do cofre.

    O tenant é o que a rota já autenticou (token ou API key). Testes sobrescrevem esta dependência.
    Abertura preguiçosa: sem A1 ativo, `CERTIFICADO_AUSENTE` na primeira chamada de rede, antes de conectar.
    """
    return TransporteDoTenant(db, tenant.id, operacao="manifestacao")


class ManifestacaoIn(Estrito):
    tipo: TipoManifestacao = Field(
        description=(
            "210200 confirmação da operação; 210210 ciência da operação; "
            "210220 desconhecimento (justificativa opcional); 210240 não realizada (exige justificativa). Até 2 de cada"
        )
    )
    justificativa: str | None = Field(
        default=None,
        max_length=255,
        description="15 a 255 caracteres; obrigatória em 210240, opcional em 210220",
    )
    ambiente: Literal["1", "2"] = "2"
    registrar_nova_sequencia: bool = Field(
        default=False,
        description=(
            "decisão declarada do destinatário, aceita só quando este tipo está em 573 (o autorizador já tem o evento na "
            "sequência 1 e não devolve a prova): registra outro na sequência 2, sabendo que o primeiro pode existir. "
            "Gasta a segunda e última sequência do tipo (Ajuste SINIEF 07/05, cláusula 15-C, §2º) e fica na trilha de "
            "auditoria. Prazos da mesma cláusula: conclusiva em até 90 dias da autorização da NF-e (caput; "
            "não vale nas situações do Anexo II, §1º), "
            "retificação em até 30 dias da primeira manifestação (§3º) e ciência em até 10 dias (§4º)"
        ),
    )


class ManifestacaoOut(SobreDocumento):
    chave: str
    tipo_evento: str
    descricao: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    ja_estava_registrada: bool
    proxima_acao: str | None = Field(
        default=None,
        description="com 573, como registrar outra sequência por decisão declarada (`registrar_nova_sequencia`)",
    )
    nova_sequencia_declarada: bool = False


class ManifestacaoRegistradaOut(SobreDocumento):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    registrada_em: datetime
    ambiente: Literal["1", "2"] = Field(
        description="`tpAmb`: 1 produção, 2 homologação; a mesma sequência pode existir nos dois"
    )


class HistoricoOut(SobreDocumento):
    chave: str
    manifestacoes: list[ManifestacaoRegistradaOut]


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: str) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint de eventos de NF-e cadastrado para {uf} no ambiente {ambiente}: "
                "a manifestação não é enviada para host inventado"
            ),
        )
    return url


def _chave_valida(chave: str) -> str:
    return chave_da_rota(chave)


def _tenant_do_sujeito(sujeito: Sujeito) -> Tenant:
    """Tenant resolvido pela identidade (token ou API key)."""
    if sujeito.tenant is None:  # pragma: no cover - `sujeito_atual` sempre resolve um tenant
        raise RuntimeError("identidade sem tenant")
    return sujeito.tenant


@router.post(
    "/{chave}/manifestar",
    response_model=ManifestacaoOut,
    dependencies=[Depends(exigir_permissao(Permissao.NFE_MANIFESTAR))],
    summary="Manifesta ao autorizador uma NF-e recebida (ciência, confirmação, desconhecimento, não realizada)",
)
async def manifestar_chave(
    pedido: ManifestacaoIn,
    chave: str = Path(min_length=44, max_length=44),
    sujeito: Sujeito = Depends(sujeito_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> ManifestacaoOut:
    chave = _chave_valida(chave)
    tenant = _tenant_do_sujeito(sujeito)
    exigir_producao_habilitada(tenant, modelo=SLUG_NFE, ambiente=ambiente_fiscal(pedido.ambiente))

    registro_certificado = await certificados.ativo(db, tenant.id)
    if registro_certificado is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a manifestação é assinada pelo destinatário",
        )
    certificado = await certificados.abrir_para_uso(db, registro_certificado, operacao="assinatura")
    cnpj = getattr(certificado, "cnpj", None)
    if not cnpj:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="certificado sem CNPJ no titular: não há destinatário para manifestar",
        )

    url = await _url_evento(db, uf=UF_AMBIENTE_NACIONAL, ambiente=pedido.ambiente)

    try:
        resultado = await manifestar(
            db,
            tenant_id=_tenant_do_sujeito(sujeito).id,
            chave=chave,
            tipo=pedido.tipo,
            cnpj=cnpj,
            url=url,
            ambiente=pedido.ambiente,
            certificado=certificado,
            transporte=transporte,
            justificativa=pedido.justificativa,
            ator=sujeito.ator,
            nova_sequencia=pedido.registrar_nova_sequencia,
        )
        # A mesma nota pode estar entre as recebidas do `/v2`.
        await acertar_nota(db, tenant.id, chave, pedido.ambiente)
    except ErroManifestacaoCnpjAlfa as exc:
        raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc
    except ErroManifestacao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    except ManifestacaoRecusada as exc:
        # Recusa do autorizador: 422 com o `cStat` dele. Nem 500 (não é falha nossa) nem 5xx de
        # indisponibilidade (o autorizador respondeu, e responder "volte depois" esconderia o motivo).
        raise ErroDeCliente(
            CodigoErro.MANIFESTACAO_RECUSADA,
            detalhe=f"autorizador recusou a manifestação: {exc.cstat} {exc.motivo or ''}".strip(),
            cstat=exc.cstat,
            motivo=exc.motivo,
            orientacao=orientacao_da_recusa(exc.cstat),
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise fault_no_evento(
            exc, proxima_acao="repita o mesmo pedido, com a mesma justificativa"
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"falha de transporte ao manifestar: {exc}",
            pode_ter_sido_processada=True,
            proxima_acao="repita o mesmo pedido, com a mesma justificativa",
        ) from exc

    return ManifestacaoOut(
        chave=resultado.chave,
        tipo_evento=resultado.tipo_evento,
        descricao=DESCRICOES[resultado.tipo_evento],
        sequencia=resultado.sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        ja_estava_registrada=resultado.ja_estava_registrada,
        proxima_acao=proxima_acao(resultado.registro),
        nova_sequencia_declarada=resultado.registro.sequencia_declarada,
    )


@router.get(
    "/{chave}/manifestacoes",
    response_model=HistoricoOut,
    summary="Histórico de manifestações registradas do tenant para a chave",
)
async def historico(
    chave: str = Path(min_length=44, max_length=44),
    ambiente: Annotated[
        Literal["1", "2"] | None, Query(description="só deste ambiente; omitido, os dois")
    ] = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> HistoricoOut:
    chave = _chave_valida(chave)
    registros = await manifestacoes_da_chave(db, tenant.id, chave, ambiente=ambiente)
    return HistoricoOut(
        chave=chave,
        manifestacoes=[
            ManifestacaoRegistradaOut(
                chave=registro.chave,
                tipo_evento=registro.tipo_evento,
                sequencia=registro.sequencia,
                cstat=registro.cstat or "",
                motivo=registro.motivo,
                protocolo=registro.protocolo,
                registrada_em=registrada_em(registro),
                ambiente=registro.ambiente,
            )
            for registro in registros
        ],
    )


__all__ = ["HistoricoOut", "ManifestacaoIn", "ManifestacaoOut", "obter_transporte", "router"]
