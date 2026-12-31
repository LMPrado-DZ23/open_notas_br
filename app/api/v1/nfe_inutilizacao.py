"""Rota de inutilização: `POST /v1/nfe/inutilizacao`.

Três decisões que a rota carrega:

- **CNPJ vem do certificado**, não do corpo. Inutilização é ato do emitente; aceitar CNPJ do pedido deixaria
  inutilizar faixa em nome de outro (o certificado é a identidade, o corpo é a intenção).
- **cUF vem do certificado/UF do emitente**? Não: a UF do autorizador é a do emitente da faixa. Ela é
  obrigatória no corpo porque o certificado guarda o CNPJ, não necessariamente a UF de credenciamento — e
  chutar UF mandaria o pedido ao autorizador errado.
- **faixa já inutilizada** devolve 422 com o protocolo existente, em vez de repetir a transmissão. A que ficou sem
  resposta é repetida: é a repetição que prova o desfecho (`app.nfe.inutilizacao_servico`).

Escopo de transmissão, circuito por UF separado e auditoria nos dois desfechos.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.certificates import service as certificados
from app.contrato_v2.tipos import Estrito
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, definicao
from app.core.circuit import CircuitoAberto
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import (
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
    modelo_do_codigo,
)
from app.core.ufs import UfDesconhecida, codigo_de
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.identidade import recusar_inutilizacao_de_cpf
from app.nfe.inutilizacao import (
    MAX_JUSTIFICATIVA,
    MIN_JUSTIFICATIVA,
    exigir_inutilizacao,
    montar_inutilizacao,
)
from app.nfe.inutilizacao_servico import (
    FaixaJaInutilizada,
    InutilizacaoRecusada,
    desistir,
    proxima_acao_da_recusa,
    reservar_faixa,
    transmitir,
)
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

router = APIRouter(prefix="/nfe", tags=["nfe"])


class InutilizacaoIn(Estrito):
    uf: str = Field(min_length=2, max_length=2, description="sigla da UF do emitente (ex.: GO)")
    ano: str = Field(min_length=2, max_length=4, description="ano da numeração (ex.: 26)")
    serie: int = Field(ge=0, le=999)
    numero_inicial: int = Field(ge=1, le=999_999_999)
    numero_final: int = Field(ge=1, le=999_999_999)
    justificativa: str = Field(min_length=MIN_JUSTIFICATIVA, max_length=MAX_JUSTIFICATIVA)
    modelo: str = Field(default="55", pattern="^(55|65)$")
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6); o padrão é homologação",
    )


class InutilizacaoOut(BaseModel):
    cuf: str
    ano: str
    serie: str
    numero_inicial: str
    numero_final: str
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    homologada: bool = Field(
        description="true só com cStat 102; 563 diz que a mesma faixa já estava inutilizada"
    )


async def _url_inutilizacao(db: AsyncSession, *, uf: str, ambiente: str, modelo: str) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_INUTILIZACAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de inutilização do modelo {modelo} para {uf.upper()}",
        )
    return url


def _ja_inutilizada(exc: FaixaJaInutilizada) -> ErroDeCliente:
    anterior = exc.registro
    return ErroDeCliente(
        CodigoErro.PEDIDO_INVALIDO,
        detalhe=(
            f"faixa série {anterior.serie} nº {anterior.numero_inicial}-{anterior.numero_final} "
            f"já inutilizada (cStat {anterior.cstat}, protocolo {anterior.protocolo})"
        ),
    )


@router.post(
    "/inutilizacao",
    response_model=InutilizacaoOut,
    summary="Inutiliza faixa de numeração de NF-e ou NFC-e (transmite ao autorizador)",
)
async def inutilizar_numeracao(
    pedido: InutilizacaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> InutilizacaoOut:
    exigir_escopo_de_transmissao(tenant)
    # `ambiente` do pedido é nome ("homologacao"/"producao"): uma conversão só, pela fonte única.
    ambiente_pedido = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(
        tenant, modelo=modelo_do_codigo(pedido.modelo), ambiente=ambiente_pedido
    )
    exigir_inutilizacao(pedido.uf)
    # Valores do tenant capturados antes de qualquer transação: depois de commit/rollback o ORM expira os
    # atributos e o acesso em código síncrono estoura MissingGreenlet em sessão assíncrona.
    tenant_id = tenant.id
    ator = tenant.api_key_prefix

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a inutilização precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    recusar_inutilizacao_de_cpf(certificado, pedido.serie)
    if not certificado.cnpj:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="certificado sem CNPJ no titular: não há emitente para a inutilização",
        )

    ambiente = tp_amb(ambiente_pedido)
    try:
        # O leiaute pede `cUF` numérico (IBGE); a tabela de endpoints usa a sigla. Uma tabela oficial resolve.
        cuf = codigo_de(pedido.uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    url = await _url_inutilizacao(db, uf=pedido.uf, ambiente=ambiente, modelo=pedido.modelo)

    try:
        faixa = montar_inutilizacao(
            cuf=cuf,
            ano=pedido.ano,
            cnpj=certificado.cnpj,
            modelo=pedido.modelo,
            serie=pedido.serie,
            numero_inicial=pedido.numero_inicial,
            numero_final=pedido.numero_final,
            justificativa=pedido.justificativa,
            tp_amb=ambiente,
        )
        reserva = await reservar_faixa(
            db, tenant_id=tenant_id, pedido=faixa, certificado=certificado
        )
    except ErroValidacaoNFe as exc:
        # Validação local (faixa invertida, série fora da faixa): é erro de pedido, não do autorizador.
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    except FaixaJaInutilizada as exc:
        raise _ja_inutilizada(exc) from exc
    # A faixa fica reservada antes da rede, e nada fica travado durante ela.
    await db.commit()

    try:
        registro = await executar(
            registro_padrao,
            chave_sefaz(pedido.uf, "inutilizacao", ambiente=ambiente, modelo=pedido.modelo),
            lambda: transmitir(
                db, tenant_id=tenant_id, reserva=reserva, url=url, transporte=transporte
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        await desistir(db, tenant_id, reserva)
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {pedido.uf.upper()}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=reserva.repetida,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte, ErroValidacaoNFe) as exc:
        # O SOAP Fault, a resposta ilegível e a de outra faixa, como a queda, não provam que a inutilização ficou de fora.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"{exc or 'o autorizador de inutilização não respondeu'}; a faixa segue reservada: repita o mesmo pedido "
                "para ver o desfecho"
            ),
            pode_ter_sido_processada=True,
        ) from exc
    except FaixaJaInutilizada as exc:
        raise _ja_inutilizada(exc) from exc
    except InutilizacaoRecusada as exc:
        await auditoria.registrar(
            db,
            acao="nfe.inutilizacao.recusada",
            recurso_tipo="nfe",
            recurso_id=f"{pedido.serie}-{pedido.numero_inicial}-{pedido.numero_final}",
            ator=ator,
            tenant_id=tenant_id,
            resultado="recusada",
            detalhe={
                "cstat": exc.cstat,
                "uf": pedido.uf.upper(),
                "serie": str(pedido.serie),
                "motivo": exc.motivo,
            },
        )
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"inutilização recusada pela SEFAZ (cStat {exc.cstat}): {exc.motivo or ''}".strip(),
            proxima_acao=proxima_acao_da_recusa(exc.cstat)
            or definicao(CodigoErro.PEDIDO_INVALIDO).proxima_acao,
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfe.inutilizacao.registrada",
        recurso_tipo="nfe",
        recurso_id=f"{registro.serie}-{registro.numero_inicial}-{registro.numero_final}",
        ator=ator,
        tenant_id=tenant_id,
        resultado="registrada",
        detalhe={
            "cstat": registro.cstat,
            "protocolo": registro.protocolo,
            "uf": registro.cuf,
            "serie": registro.serie,
            "numero": registro.numero_inicial,
        },
    )
    await db.commit()
    metricas.registrar_evento(tipo="inutilizacao", cstat=registro.cstat or "0000")

    return InutilizacaoOut(
        cuf=registro.cuf,
        ano=registro.ano,
        serie=registro.serie,
        numero_inicial=registro.numero_inicial,
        numero_final=registro.numero_final,
        cstat=registro.cstat,
        motivo=registro.motivo,
        protocolo=registro.protocolo,
        homologada=registro.homologada,
    )


__all__ = ["router"]
