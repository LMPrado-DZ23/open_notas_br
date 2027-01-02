"""Transmissão de CT-e (57) e MDF-e (58): gera, assina, valida, transmite e persiste a prova.

Os dois documentos têm o mesmo problema e o mesmo desenho, então compartilham o fluxo — duplicar cem linhas
duas vezes é como as duas cópias divergem. O que muda por documento é pequeno e explícito: modelo, serviço da
tabela oficial, gerador, transmissor e o par interpretar/validar do retorno.

Ordem do fluxo, e por que ela importa:

1. **escopo de transmissão** — emitir não é leitura;
2. **certificado do tenant** — sem A1 não há assinatura, e sem assinatura o documento é inválido pelo schema;
3. **gera e assina**, e o gerador já valida no XSD (documento e modal) antes de sair; fora do leiaute é
   `REGRA_LEIAUTE`, sem gravar nem transmitir;
4. **URL da tabela oficial** — por UF e ambiente; nenhum endereço literal no código;
5. **circuito por UF** — autorizador de CT-e/MDF-e caindo não pode derrubar a NF-e;
6. **interpreta** o retorno e **só marca autorizado com protocolo presente**; `103`/`105` são processamento.
   Timeout e SOAP Fault são 504 `AUTORIZADOR_INACESSIVEL` (grava `SEM_CONF`: o Fault não prova que o documento
   ficou de fora);
7. **grava o `proc`** (documento assinado + protocolo) validado no schema, e audita.

Sem retentativa automática: reenviar às cegas pode duplicar documento fiscal. Timeout depois do envio grava
`SEM_CONF` e a mensagem manda consultar a chave antes de reenviar (504 `AUTORIZADOR_INACESSIVEL`).

**Contingência** (`tpEmis` diferente de 1; regras em `app.contingencia.regras`), com a linha em
`documentos_contingencia` no mesmo commit do documento e a regularização por `/v1/contingencia`:

- **SVC** (CT-e e CT-e OS, tpEmis 7/8): a SVC tem de ser a da UF (mapa oficial; Anexo I G011) e estar em operação
  (`113`, MOC CT-e 4.00 §11.3.3), e o documento vai a ela — o fluxo de cima, com o endereço da SVC e circuito
  próprio. Não há transmissão posterior;
- **off-line** (tpEmis 2 no MDF-e, no CT-e e no CT-e OS): grava o assinado e o prazo, sem transmitir. No CT-e e no
  CT-e OS o `dhCont`/`xJust` do pedido vai no XML e na linha (NT CT-e 2026.004 v1.02 §6).

SOAP Fault (`ErroSefazDefinitivo`) é tratado como a queda: o Fault não prova que o autorizador não recebeu o
documento (`soap:Receiver` acusa o servidor). O documento fica `SEM_CONF`, com o número preso, e a consulta pela chave
decide (504 `AUTORIZADOR_INACESSIVEL`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Any, Literal, TypedDict

from fastapi import APIRouter, Depends
from lxml import etree
from pydantic import Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import transportes_idempotencia as idempotencia
from app.api.v1.nfe_emissao import obter_cota, obter_transporte
from app.api.v1.transportes import (
    com_dados_do_tenant,
    exigir_certificado_do_emitente,
    recusa_de_leiaute,
)
from app.api.v1.transportes_idempotencia import ChaveOpcional, Idempotencia
from app.certificates import service as certificados
from app.contingencia import cte as contingencia_cte
from app.contingencia import regras
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contingencia.transmissao import prova_da_chave
from app.contrato_v2.simulador_transporte import URL_SIMULADOR
from app.contrato_v2.venda import conferir_documento_e_soltar
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.idempotencia import travar
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.core.rejeicoes import CSTAT_NAO_CONSTA
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import EM_VOO, RESERVA_DA_EMISSAO
from app.core.transmissao import (
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
    modelo_do_codigo,
)
from app.cte import EMISSAO_OFFLINE, ErroCTe, ibscbs_pedido
from app.cte import REGRA_XSD as REGRA_XSD_CTE
from app.cte import autorizacao as cte_autorizacao
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cte.schemas import CTeIn
from app.cte.transmissao import enviar as enviar_cte
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import STATUS_PENDENTE, DocumentoContingencia
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.mdfe import REGRA_XSD as REGRA_XSD_MDFE
from app.mdfe import ErroMDFe
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe.gerador import gerar_assinado as gerar_mdfe
from app.mdfe.schemas import MDFeIn
from app.mdfe.transmissao import enviar as enviar_mdfe
from app.nfe.pedido import ContingenciaIn
from app.nfe.reconciliacao import (
    autorizacao_vigente,
    cstat_gravado,
    motivo_gravado,
    tem_autorizacao,
    veredito_gravado,
)
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteSOAP
from app.tributario.aviso_total_dfe import ComAvisos, avisos_do_xml
from notasbr.cadastros import CnpjAlfanumericoNaoAceito

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_CTE = "57"
MODELO_MDFE = "58"


class CTeTransmissaoIn(CTeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: ChaveDeAcesso
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )
    tipo_emissao: Literal["1", "2", "7", "8"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 2 contingência off-line (NT CT-e 2026.004 v1.02 §6): emite e assina sem transmitir, "
            "com contingencia (dhCont/xJust) e sign no QR Code; transmita por POST /v1/contingencia/{chave}/"
            "transmitir (depois de 168 h a autorização sai fora de prazo, 150); 7 SVC-RS e 8 SVC-SP (MOC CT-e 4.00 "
            "§11.3.3): a SVC da UF, em operação (113), autoriza. A chave tem de trazer o mesmo tpEmis. EPEC (4) e "
            "FS-DA (5) deixaram de ser aceitos (NT 2026.004 §6)"
        ),
    )
    contingencia: ContingenciaIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (NT CT-e 2026.004 §6, G008/G009)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> CTeTransmissaoIn:
        exigir_contingencia_so_no_offline(self.tipo_emissao, self.contingencia)
        return self


#: `xJust` do `ide` do CT-e e do CT-e OS: `minLength` 15 no `cteTiposBasico_v4.00.xsd`.
XJUST_MIN = 15


def exigir_contingencia_so_no_offline(
    tipo_emissao: str, contingencia: ContingenciaIn | None
) -> None:
    """`contingencia` (dhCont/xJust) com o off-line e só com ele (G008/G009 e H004/H005: rejeições 586 e 587).

    O `xJust` vai ao XML sem os espaços das pontas (`com_contingencia`): é esse texto que tem de ter no mínimo 15
    caracteres (`xJust` do `ide` no XSD), não o pedido com espaços.
    """
    if (tipo_emissao == EMISSAO_OFFLINE) != (contingencia is not None):
        raise ValueError(
            "contingencia (dhCont/xJust) é obrigatória com tipo_emissao 2 e só com ele"
        )
    if contingencia is not None and len(contingencia.justificativa.strip()) < XJUST_MIN:
        raise ValueError(
            f"contingencia.justificativa precisa de {XJUST_MIN} caracteres sem os espaços das pontas (xJust)"
        )


def com_contingencia(dados: Any, tipo_emissao: str, contingencia: ContingenciaIn | None) -> Any:
    """O domínio do CT-e/CT-e OS com a forma de emissão e o `dhCont`/`xJust` do pedido."""
    return replace(
        dados,
        tipo_emissao=tipo_emissao,
        dh_cont=contingencia.dh_cont if contingencia else None,
        justificativa=contingencia.justificativa.strip() if contingencia else None,
    )


class MDFeTransmissaoIn(MDFeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: ChaveDeAcesso
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )
    tipo_emissao: Literal["1", "2"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal (transmite agora); 2 contingência off-line (MOC MDF-e 3.00b §11): emite e assina "
            "sem transmitir, com sign no QR Code; a chave tem de trazer o mesmo tpEmis. Transmita em até 168 h "
            "por POST /v1/contingencia/{chave}/transmitir"
        ),
    )


class DocumentoEmitidoOut(ComAvisos, SobreDocumento):
    chave: str
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com cStat 100/150 e protocolo gravado")
    em_processamento: bool = False
    contingencia: ContingenciaOut | None = Field(
        default=None, description="presente quando o documento foi emitido em contingência"
    )


@dataclass(frozen=True, slots=True)
class _Perfil:
    """O que muda de um documento para o outro. O resto do fluxo é comum."""

    tipo: str
    modelo: str
    servico: ServicoSefaz
    rotulo: str
    #: Leiaute (XSD do documento e do modal, regra do MOC conferível): `REGRA_LEIAUTE`.
    erros_de_leiaute: tuple[type[Exception], ...]
    #: Fonte citada em `detalhes[].regra` quando a exceção não traz a sua.
    regra_leiaute: str
    #: Demais recusas do gerador (regra local de montagem): `PEDIDO_INVALIDO`.
    erros_de_geracao: tuple[type[Exception], ...]


PERFIL_CTE = _Perfil(
    tipo="cte",
    modelo=MODELO_CTE,
    servico=ServicoSefaz.CTE_RECEPCAO_SINC,
    rotulo="CT-e",
    erros_de_leiaute=(ErroCTe,),
    regra_leiaute=REGRA_XSD_CTE,
    erros_de_geracao=(ValueError,),
)
PERFIL_MDFE = _Perfil(
    tipo="mdfe",
    modelo=MODELO_MDFE,
    servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
    rotulo="MDF-e",
    erros_de_leiaute=(ErroMDFe,),
    regra_leiaute=REGRA_XSD_MDFE,
    erros_de_geracao=(ValueError,),
)


async def _url_do_servico(
    db: AsyncSession, *, perfil: _Perfil, uf: str, ambiente: AmbienteFiscal
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == perfil.modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == perfil.servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {perfil.rotulo} para {uf.upper()} no ambiente {ambiente.value}",
        )
    return url


def _em_voo(documento: FiscalDocument, *, vigente: bool) -> bool:
    return documento.codigo_status == "SEM_CONF" and documento.mensagem_status == EM_VOO and vigente


def _gerado_sem_envio(documento: FiscalDocument, linha: DocumentoContingencia | None) -> bool:
    """Linha das rotas que só geram (`POST /cte`, `/cte-os`, `/cte-simplificado`, `/mdfe`): nunca foi enviada.

    Todo caminho que envia grava `codigo_status` (o `cStat`, ou `SEM_CONF` antes da rede); o off-line, que não envia,
    tem a linha de contingência. Sem nada disso, sem protocolo e sem cancelamento, o documento é só gerado: emitir
    a mesma chave não é repetição de envio, e a linha vira a reserva desta emissão.
    """
    return (
        documento.codigo_status is None
        and documento.protocolo is None
        and documento.xml_autorizado is None
        and documento.cancelado_em is None
        and linha is None
    )


def _nao_consta_no_autorizador(
    documento: FiscalDocument, linha: DocumentoContingencia | None
) -> bool:
    """A tentativa ficou sem desfecho e a consulta, depois dela, respondeu 217: o mesmo XML pode sair de novo.

    É a saída do documento que nunca chegou a sair (processo encerrado entre a reserva e o envio). Não há como duplicar: vai
    o XML gravado, com a mesma chave, e o autorizador só registra uma vez cada chave. O off-line sai por
    `/contingencia/transmitir`.
    """
    return (
        documento.codigo_status == CSTAT_NAO_CONSTA
        and documento.xml_assinado is not None
        and documento.xml_autorizado is None
        and documento.cancelado_em is None
        and (linha is None or linha.autorizador != regras.AUTORIZADOR_NORMAL)
    )


async def _resposta_do_gravado(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    perfil: _Perfil,
    chave: str,
    existente: FiscalDocument,
) -> DocumentoEmitidoOut:
    """Repetição da mesma chave: o gravado responde; sem veredito, 504 com a instrução de consultar."""
    linha = await contingencia.obter(db, tenant_id=tenant_id, chave=chave)
    saida = contingencia.para_saida(linha) if linha is not None else None
    com_prova = tem_autorizacao(existente)
    pendente = linha is not None and linha.status == STATUS_PENDENTE
    # Respondem com o que está gravado: o autorizado (ou cancelado), o que tem veredito do autorizador e o emitido
    # em contingência que espera a transmissão. O resto (processamento, serviço, duplicidade, "não consta") pode
    # existir no autorizador: só a consulta resolve.
    if com_prova or pendente or veredito_gravado(existente):
        return DocumentoEmitidoOut(
            chave=existente.chave or chave,
            cstat=cstat_gravado(existente),
            motivo=motivo_gravado(existente),
            protocolo=existente.protocolo if com_prova else None,
            autorizado=autorizacao_vigente(existente),
            contingencia=saida,
            avisos=avisos_do_xml(existente.xml_assinado),
        )
    raise ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=(
            f"o desfecho da tentativa anterior deste {perfil.rotulo} não está confirmado "
            f"(status gravado: {existente.codigo_status or 'SEM_CONF'}); reenviar pode duplicar"
        ),
        proxima_acao=(
            f"consulte a chave {chave}; se o autorizador disser que ela não consta (217), repita o mesmo pedido"
        ),
        pode_ter_sido_processada=True,
    )


class Montagem(TypedDict):
    """O que cada documento leva do pedido ao XML, igual na transmissão (`_fluxo`) e na prévia do `/v2`."""

    perfil: _Perfil
    uf: str
    tp_emis: str
    assinar: Callable[[Any, Any], bytes]
    para_dominio: Any
    conferir: Callable[[], None] | None


async def assinar_pedido(
    db: AsyncSession,
    tenant: Tenant,
    *,
    perfil: _Perfil,
    assinar: Callable[[Any, Any], bytes],
    para_dominio: Any,
    certificado: Any,
) -> bytes:
    """O XML do pedido, assinado e validado no XSD; o que o leiaute ou o gerador recusa sai como erro do pedido."""
    # Normal, SVC e off-line passam aqui: o documento da contingência também leva o registro e o `infRespTec`.
    para_dominio = await com_dados_do_tenant(para_dominio, sessao=db, tenant=tenant)
    return assinar_com_recusas(
        perfil=perfil, assinar=assinar, para_dominio=para_dominio, certificado=certificado
    )


def assinar_com_recusas(
    *,
    perfil: _Perfil,
    assinar: Callable[[Any, Any], bytes],
    para_dominio: Any,
    certificado: Any,
) -> bytes:
    """A parte de `assinar_pedido` que não usa o banco: só CPU, e a prévia a roda fora do laço de eventos."""
    try:
        return assinar(para_dominio, certificado)
    except perfil.erros_de_leiaute as exc:
        # Fora do leiaute: nada é gravado nem transmitido.
        raise recusa_de_leiaute(exc, regra=perfil.regra_leiaute) from exc
    except CnpjAlfanumericoNaoAceito as exc:
        raise recusa_de_leiaute(exc, regra=perfil.regra_leiaute) from exc
    except perfil.erros_de_geracao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


async def _fluxo(
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    perfil: _Perfil,
    chave: str,
    cnpj_emitente: str,
    numero: int,
    serie: int,
    uf: str,
    ambiente: AmbienteFiscal,
    assinar: Callable[[Any, Any], bytes],
    para_dominio: Any,
    transmitir: Callable[[bytes, str], Awaitable[RespostaSefaz]],
    interpretar: Callable[[Any], Any],
    montar_proc: Callable[[Any, bytes], bytes | None],
    validar_proc: Callable[..., None],
    cota: EmissaoCota,
    tp_emis: str = "1",
    conferir: Callable[[], None] | None = None,
    idem: Idempotencia | None = None,
    simulado: bool = False,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """O fluxo comum. `simulado` (ambiente `simulacao` do v2) troca só o destino: o endereço do simulador em vez da
    tabela oficial, e um circuito próprio, para a simulação não abrir nem fechar o do autorizador real.
    `antes_de_enviar` (a venda do v2) roda logo antes do envio, numa transação que termina antes da rede, ou
    na que grava a contingência off-line: a recusa dele impede a transmissão e desfaz a reserva.
    """
    exigir_escopo_de_transmissao(tenant)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    trava = f"transmissao:{perfil.tipo}:{chave}"

    # Duas transmissões simultâneas da mesma chave passariam as duas pelo pré-check e **as duas chamariam o
    # autorizador**. A trava serializa a leitura e a reserva: a primeira grava a linha "em voo" e solta a trava no
    # commit, **antes** da rede; a segunda acha a linha em voo e responde 409 sem enviar. Nada fica travado no banco
    # durante a chamada ao autorizador.
    await travar(db, tenant_id, trava)

    # Replay da mesma chave: transmitir de novo e só então descobrir que o documento existe custa uma segunda chamada
    # ao autorizador e termina em 500 na constraint. Sucesso anterior devolve a prova, e rejeição devolve a rejeição;
    # desfecho incerto devolve 504 com a instrução de consultar — reenviar às cegas é como se duplica documento fiscal.
    achado = (
        await db.execute(
            select(
                FiscalDocument, FiscalDocument.updated_at > func.now() - RESERVA_DA_EMISSAO
            ).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.tipo_documento == perfil.tipo,
                FiscalDocument.chave == chave,
            )
        )
    ).first()
    if achado is not None:
        existente, vigente = achado
        if _em_voo(existente, vigente=vigente):
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=(
                    f"este {perfil.rotulo} já está sendo transmitido por outra requisição; nada foi reenviado. "
                    "Repita o mesmo pedido em instantes para ver o desfecho"
                ),
            )
        linha_existente = await contingencia.obter(db, tenant_id=tenant_id, chave=chave)
        reenvio = _nao_consta_no_autorizador(existente, linha_existente) and (
            existente.ambiente == ambiente
        )
        if not reenvio and not _gerado_sem_envio(existente, linha_existente):
            if idem is not None:
                # A chave recebida responde por este documento a partir de agora: gravada antes de responder, a
                # mesma chave com outro corpo é 409, e não uma emissão nova. Nada vai à rede neste caminho.
                idem.vincular(existente)
                await db.commit()
            return await _resposta_do_gravado(
                db, tenant_id=tenant_id, perfil=perfil, chave=chave, existente=existente
            )
        gerado: FiscalDocument | None = existente
    else:
        gerado = None
        reenvio = False

    # Cota depois da repetição (devolver o gravado, ou recusar outro corpo, não gasta cota nem leva 429) e antes da
    # produção, do certificado e da rede.
    await exigir_cota(cota, str(tenant_id))
    # Produção (E9) depois da repetição, que só devolve o gravado, e antes do certificado e da rede. O modelo é o
    # do perfil da rota (57 CT-e e CT-e Simplificado, 67 CT-e OS, 58 MDF-e), não o `mod` da chave do pedido.
    exigir_producao_habilitada(tenant, modelo=modelo_do_codigo(perfil.modelo), ambiente=ambiente)
    regra = regras.modalidade(perfil.modelo, tp_emis) if tp_emis != "1" else None
    svc = _svc_da_uf(perfil, uf=uf, tp_emis=tp_emis, regra=regra)

    # Regras do pedido que não precisam do XML: depois da repetição (que só devolve o gravado) e antes do certificado.
    if conferir is not None:
        conferir()

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=f"nenhum certificado A1 ativo: o {perfil.rotulo} precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")

    # Assinar com certificado de outro CNPJ produz XML recusado pela SEFAZ depois de queimar
    # número. Mesma guarda das rotas de geração (57, 58 e 67).
    exigir_certificado_do_emitente(certificado, cnpj_emitente)

    assinado = await assinar_pedido(
        db,
        tenant,
        perfil=perfil,
        assinar=assinar,
        para_dominio=para_dominio,
        certificado=certificado,
    )
    if reenvio and gerado is not None and gerado.xml_assinado is not None:
        assinado = gerado.xml_assinado.encode("utf-8")

    if regra is not None and regra.transmissao_posterior:
        return await _gravar_em_contingencia(
            db,
            tenant=tenant,
            perfil=perfil,
            chave=chave,
            numero=numero,
            serie=serie,
            uf=uf,
            ambiente=ambiente,
            tp_emis=tp_emis,
            assinado=assinado,
            gerado=gerado,
            idem=idem,
            antes_de_confirmar=antes_de_enviar,
        )

    if simulado:
        url = URL_SIMULADOR
    elif svc is None:
        url = await _url_do_servico(db, perfil=perfil, uf=uf, ambiente=ambiente)
    else:
        url = await contingencia_cte.url_da_svc(
            db, svc=svc, modelo=perfil.modelo, ambiente=tp_amb(ambiente), servico=perfil.servico
        )

    # Reserva: o documento nasce "em voo" com o XML assinado (sem ele, uma autorização descoberta depois na consulta
    # não teria como montar o `proc`), e o commit solta a trava antes da rede.
    # O documento só gerado antes (mesma chave, mesmo número) vira a própria reserva: nada de segunda linha, e o
    # número não é consumido de novo. O que ele era fica guardado para `desfazer`.
    como_gerado = (
        None
        if gerado is None
        else (
            gerado.ambiente,
            gerado.xml_assinado,
            gerado.numero,
            gerado.serie,
            gerado.emitido_em,
            gerado.codigo_status,
            gerado.mensagem_status,
        )
    )
    reserva = gerado or FiscalDocument(tenant_id=tenant_id, tipo_documento=perfil.tipo, chave=chave)
    reserva.ambiente = ambiente
    reserva.numero = str(numero)
    reserva.serie = str(serie)
    reserva.codigo_status = "SEM_CONF"
    reserva.mensagem_status = EM_VOO
    reserva.xml_assinado = assinado.decode("utf-8")
    # A emissão é a do XML que sai (`dhEmi`), não a hora do registro: é por ela que a exportação filtra o período.
    reserva.emitido_em = _emissao(assinado)
    db.add(reserva)
    if idem is not None:
        idem.vincular(reserva)
    await db.flush()
    documento_id = reserva.id
    await db.commit()

    async def retomar() -> FiscalDocument:
        """Depois da rede: a trava volta e a linha é relida (outra transação pode tê-la reconciliado)."""
        await travar(db, tenant_id, trava)
        documento = await reler_com_trava(db, tenant_id, FiscalDocument.id == documento_id)
        # Só esta requisição apaga a reserva, e a repetição não a toca: a linha continua lá.
        assert documento is not None
        return documento

    async def desfazer(erro: ErroDeCliente) -> ErroDeCliente:
        """Nada foi enviado (SVC fora de operação, circuito aberto, SOAP Fault): a reserva sai, e nada fica gravado.

        Sem envio o autorizador não conhece o documento, então nenhuma consulta pode ter gravado prova nele. A linha
        que já existia como só gerada volta a ser o que era.
        """
        documento = await retomar()
        if como_gerado is None:
            await db.delete(documento)
        else:
            (
                documento.ambiente,
                documento.xml_assinado,
                documento.numero,
                documento.serie,
                documento.emitido_em,
                documento.codigo_status,
                documento.mensagem_status,
            ) = como_gerado
        await db.commit()
        return erro

    if svc is not None:
        try:
            await contingencia_cte.exigir_svc_em_operacao(
                db, transporte, svc=svc, uf=uf, modelo=perfil.modelo, ambiente=tp_amb(ambiente)
            )
        except ErroDeCliente as exc:
            raise await desfazer(exc) from exc
        # A consulta do status abriu uma transação de leitura: termina aqui, antes da recepção.
        await db.commit()
    if antes_de_enviar is None and gerado is not None:
        # O documento já existia (reenvio depois do 217): se é do v2, tem uma venda, conferida com a reserva gravada.
        antes_de_enviar = partial(conferir_documento_e_soltar, db, tenant_id, documento_id)
    if antes_de_enviar is not None:
        try:
            await antes_de_enviar()
        except ErroDeCliente as exc:
            raise await desfazer(exc) from exc
        # As travas da conferência terminam aqui: nada fica travado no banco durante a rede.
        await db.commit()
    try:
        resposta = await executar(
            registro_padrao,
            f"simulador:{perfil.tipo}"
            if simulado
            else chave_sefaz(svc or uf, perfil.tipo, ambiente=ambiente, modelo=perfil.modelo),
            lambda: transmitir(assinado, url),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise await desfazer(
            ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=f"circuito aberto para {svc or uf.upper()}; tente em {exc.retry_after_s:.0f}s",
                pode_ter_sido_processada=False,
            )
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso, e a
        # consulta pela chave decide.
        documento = await retomar()
        if tem_autorizacao(documento):
            # A consulta por chave gravou a prova enquanto esta aguardava a rede: ela vale.
            await db.commit()
            return await _resposta_do_gravado(
                db, tenant_id=tenant_id, perfil=perfil, chave=chave, existente=documento
            )
        documento.codigo_status = "SEM_CONF"
        documento.mensagem_status = str(exc)[:500]
        linha_svc = await _linha_da_svc(
            db, documento, perfil=perfil, svc=svc, tp_emis=tp_emis, uf=uf, assinado=assinado
        )
        if linha_svc is not None:
            contingencia.anotar_sem_confirmacao(linha_svc, motivo=str(exc) or "sem resposta")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
            pode_ter_sido_processada=True,
        ) from exc

    resultado = interpretar(resposta.elemento)
    proc: bytes | None = None
    if resultado.autorizada:
        # Protocolo de outra chave ou de outro `tpAmb` não prova este documento (A5): é como não ter protocolo.
        desta_chave = prova_da_chave(
            chave_retorno=resultado.chave,
            protocolo_xml=resultado.protocolo_xml,
            chave=chave,
            ambiente=tp_amb(ambiente),
        )
        proc = montar_proc(resultado, assinado) if desta_chave else None
        if proc is not None:
            validar_proc(proc)

    documento = await retomar()
    if tem_autorizacao(documento):
        # Outra transação (a consulta por chave) gravou a prova enquanto esta aguardava: ela vale.
        await db.commit()
        return await _resposta_do_gravado(
            db, tenant_id=tenant_id, perfil=perfil, chave=chave, existente=documento
        )
    if resultado.autorizada and proc is None:
        # Autorização sem protocolo não é autorização (A5): o desfecho fica por confirmar na consulta.
        documento.codigo_status = "SEM_CONF"
        documento.mensagem_status = f"{resultado.cstat} sem protocolo desta chave"[:500]
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"autorizador respondeu {resultado.cstat} sem protocolo de {perfil.rotulo} desta chave: "
                "o documento não será marcado como autorizado"
            ),
            pode_ter_sido_processada=True,
        )
    documento.codigo_status = resultado.cstat
    documento.mensagem_status = resultado.motivo
    if proc is not None:
        # Só com a prova: a rejeição também pode trazer `nProt`, e a coluna é lida como protocolo de autorização.
        documento.protocolo = resultado.protocolo
        documento.xml_autorizado = proc.decode("utf-8")
    linha_svc = await _linha_da_svc(
        db, documento, perfil=perfil, svc=svc, tp_emis=tp_emis, uf=uf, assinado=assinado
    )
    if linha_svc is not None:
        contingencia.anotar_tentativa(
            linha_svc,
            cstat=resultado.cstat,
            motivo=resultado.motivo,
            autorizada=resultado.autorizada,
        )
    await db.commit()

    await auditoria.registrar(
        db,
        acao=f"{perfil.tipo}.emissao",
        recurso_tipo=perfil.tipo,
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado="autorizada" if resultado.autorizada else resultado.cstat,
        detalhe={
            "chave": chave,
            "cstat": resultado.cstat,
            "uf": uf.upper(),
            "modelo": perfil.modelo,
            "serie": str(serie),
            "numero": str(numero),
            "tp_emis": tp_emis,
        },
    )
    await db.commit()

    return DocumentoEmitidoOut(
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        autorizado=resultado.autorizada,
        em_processamento=resultado.em_processamento,
        contingencia=contingencia.para_saida(linha_svc) if linha_svc is not None else None,
        avisos=avisos_do_xml(assinado.decode()),
    )


async def _linha_da_svc(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    perfil: _Perfil,
    svc: str | None,
    tp_emis: str,
    uf: str,
    assinado: bytes,
) -> DocumentoContingencia | None:
    """Na SVC, a linha nasce com o desfecho, na mesma transação que o anota; no reenvio, é a que já existe."""
    if svc is None:
        return None
    existente = await contingencia.obter(
        db, tenant_id=documento.tenant_id, chave=documento.chave or "", para_atualizar=True
    )
    return existente or contingencia.registrar(
        db,
        documento=documento,
        modelo=perfil.modelo,
        tp_emis=tp_emis,
        uf=uf,
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        emitido_em=_emissao(assinado),
        autorizador=svc,
    )


def _svc_da_uf(
    perfil: _Perfil, *, uf: str, tp_emis: str, regra: regras.Modalidade | None
) -> str | None:
    """Nome da SVC quando o pedido é de SVC; ela tem de ser a da UF (Anexo I G011, rejeição 516)."""
    if regra is None or regra.transmissao_posterior:
        return None
    try:
        return regras.conferir_svc(perfil.modelo, uf, tp_emis)
    except regras.ContingenciaInvalida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


def _ide(assinado: bytes, campo: str) -> str | None:
    return etree.fromstring(assinado).findtext(f".//{{*}}ide/{{*}}{campo}")


def _emissao(assinado: bytes) -> datetime:
    """`dhEmi` do documento assinado: o prazo da contingência conta da emissão (MOC MDF-e §11.1; NT CT-e 2026.004)."""
    return datetime.fromisoformat(_ide(assinado, "dhEmi") or "")


async def _gravar_em_contingencia(
    db: AsyncSession,
    *,
    tenant: Tenant,
    perfil: _Perfil,
    chave: str,
    numero: int,
    serie: int,
    uf: str,
    ambiente: AmbienteFiscal,
    tp_emis: str,
    assinado: bytes,
    gerado: FiscalDocument | None,
    idem: Idempotencia | None = None,
    antes_de_confirmar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """Documento emitido sem autorização prévia: grava o assinado e o prazo, e não transmite.

    A linha só gerada antes com a mesma chave (`_gerado_sem_envio`) é reaproveitada, sem segunda linha.

    MDF-e off-line (MOC 3.00b §11.1): "emiti-lo em contingência Off-line, imprimir o DAMDFE e depois de superado o
    problema técnico, transmitir o arquivo XML do MDFe para autorização", em até 168 horas, com a mesma chave.
    CT-e e CT-e OS off-line (NT CT-e 2026.004 v1.02 §6): o mesmo, com o `dhCont`/`xJust` do XML gravados na linha.
    """
    emissao = _emissao(assinado)
    documento = gerado or FiscalDocument(
        tenant_id=tenant.id, tipo_documento=perfil.tipo, chave=chave
    )
    documento.ambiente = ambiente
    documento.numero = str(numero)
    documento.serie = str(serie)
    documento.xml_assinado = assinado.decode("utf-8")
    documento.emitido_em = emissao
    documento.mensagem_status = f"emitido em contingência (tpEmis {tp_emis}), sem autorização"
    db.add(documento)
    if idem is not None:
        # Antes do commit: a chave fica presa ao documento, e outro corpo com ela é conflito.
        idem.vincular(documento)
    await db.flush()
    if antes_de_confirmar is not None:
        await antes_de_confirmar()
    linha = contingencia.registrar(
        db,
        documento=documento,
        modelo=perfil.modelo,
        tp_emis=tp_emis,
        uf=uf,
        ambiente=tp_amb(ambiente),
        emitido_em=emissao,
        dh_cont=datetime.fromisoformat(dh_cont) if (dh_cont := _ide(assinado, "dhCont")) else None,
        justificativa=_ide(assinado, "xJust"),
    )
    await auditoria.registrar(
        db,
        acao=f"{perfil.tipo}.emissao",
        recurso_tipo=perfil.tipo,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="contingencia",
        detalhe={
            "chave": chave,
            "uf": uf.upper(),
            "modelo": perfil.modelo,
            "serie": str(serie),
            "numero": str(numero),
            "tp_emis": tp_emis,
        },
    )
    await db.commit()
    return DocumentoEmitidoOut(
        chave=chave,
        cstat="",
        motivo=f"emitido em contingência: transmita até {linha.prazo_transmissao:%d/%m/%Y %H:%M}",
        autorizado=False,
        contingencia=contingencia.para_saida(linha),
        avisos=avisos_do_xml(assinado.decode()),
    )


@router.post(
    "/cte/emitir",
    response_model=DocumentoEmitidoOut,
    summary="Emite CT-e: gera, assina, valida, transmite e persiste o protocolo",
)
async def emitir_cte(
    pedido: CTeTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
    idempotency_key: ChaveOpcional = None,
) -> DocumentoEmitidoOut:
    idem = await idempotencia.abrir(
        db,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE,
        rota="POST /v1/transportes/cte/emitir",
        corpo=pedido,
    )
    return await transmitir_cte(
        pedido, db=db, tenant=tenant, transporte=transporte, cota=cota, idem=idem
    )


def montagem_cte(pedido: CTeTransmissaoIn, ambiente: AmbienteFiscal) -> Montagem:
    return Montagem(
        perfil=PERFIL_CTE,
        uf=pedido.emitente.uf,
        tp_emis=pedido.tipo_emissao,
        assinar=gerar_cte,
        conferir=lambda: ibscbs_pedido.conferir(
            [(None, pedido.ibscbs)],
            emitente=pedido.emitente,
            data_emissao=pedido.data_emissao,
            ambiente=ambiente,
        ),
        para_dominio=com_contingencia(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), pedido.tipo_emissao, pedido.contingencia
        ),
    )


async def transmitir_cte(
    pedido: CTeTransmissaoIn,
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    cota: EmissaoCota,
    idem: Idempotencia | None = None,
    simulado: bool = False,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """Transmite o CT-e com número e chave já decididos: o que a rota v1 e o v2 têm em comum."""
    # Um só valor para o `tpAmb` do XML e do QR Code, o endpoint e o ambiente gravado.
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        **montagem_cte(pedido, ambiente),
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        ambiente=ambiente,
        transmitir=lambda assinado, url: enviar_cte(transporte, url=url, cte_assinado=assinado),
        interpretar=cte_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.procnfe(assinado),
        validar_proc=cte_autorizacao.validar_proc,
        cota=cota,
        idem=idem,
        simulado=simulado,
        antes_de_enviar=antes_de_enviar,
    )


@router.post(
    "/mdfe/emitir",
    response_model=DocumentoEmitidoOut,
    summary="Emite MDF-e: gera, assina, valida, transmite e persiste o protocolo",
)
async def emitir_mdfe(
    pedido: MDFeTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
    idempotency_key: ChaveOpcional = None,
) -> DocumentoEmitidoOut:
    idem = await idempotencia.abrir(
        db,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.MDFE,
        rota="POST /v1/transportes/mdfe/emitir",
        corpo=pedido,
    )
    return await transmitir_mdfe(
        pedido, db=db, tenant=tenant, transporte=transporte, cota=cota, idem=idem
    )


def montagem_mdfe(pedido: MDFeTransmissaoIn, ambiente: AmbienteFiscal) -> Montagem:
    return Montagem(
        perfil=PERFIL_MDFE,
        uf=pedido.uf_inicio,
        tp_emis=pedido.tipo_emissao,
        assinar=gerar_mdfe,
        conferir=None,
        # O mesmo ambiente escolhe o endpoint, é gravado no documento e vai no `tpAmb` (ide e QR Code).
        para_dominio=replace(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), tipo_emissao=pedido.tipo_emissao
        ),
    )


async def transmitir_mdfe(
    pedido: MDFeTransmissaoIn,
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    cota: EmissaoCota,
    idem: Idempotencia | None = None,
    simulado: bool = False,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """Transmite o MDF-e com número e chave já decididos: o que a rota v1 e o v2 têm em comum."""
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        **montagem_mdfe(pedido, ambiente),
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        ambiente=ambiente,
        transmitir=lambda assinado, url: enviar_mdfe(transporte, url=url, mdfe_assinado=assinado),
        interpretar=mdfe_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=mdfe_autorizacao.validar_proc,
        cota=cota,
        idem=idem,
        simulado=simulado,
        antes_de_enviar=antes_de_enviar,
    )


def _ambiente(nome: str) -> AmbienteFiscal:
    """Nome do ambiente → enum; fora do domínio é `ValueError`, nunca homologação por omissão."""
    return AmbienteFiscal(nome)


__all__ = [
    "MODELO_CTE",
    "MODELO_MDFE",
    "Montagem",
    "assinar_pedido",
    "com_contingencia",
    "exigir_contingencia_so_no_offline",
    "montagem_cte",
    "montagem_mdfe",
    "router",
]
