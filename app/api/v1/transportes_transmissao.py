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
   Timeout é 504 `AUTORIZADOR_INACESSIVEL` (grava `SEM_CONF`); SOAP Fault é 502 `AUTORIZADOR_RECUSOU`
   (não retentável, nada gravado);
7. **grava o `proc`** (documento assinado + protocolo) validado no schema, e audita.

Sem retentativa automática: reenviar às cegas pode duplicar documento fiscal. Timeout depois do envio grava
`SEM_CONF` e a mensagem manda consultar a chave antes de reenviar (504 `AUTORIZADOR_INACESSIVEL`).

**Contingência** (`tpEmis` diferente de 1; regras em `app.contingencia.regras`), com a linha em
`documentos_contingencia` no mesmo commit do documento e a regularização por `/v1/contingencia`:

- **SVC** (CT-e e CT-e OS, tpEmis 7/8): a SVC tem de ser a da UF (mapa oficial; Anexo I G011) e estar em operação
  (`113`, MOC CT-e 4.00 §11.3.3), e o documento vai a ela — o fluxo de cima, com o endereço da SVC e circuito
  próprio. Não há transmissão posterior;
- **sem transmissão agora** (MDF-e off-line, tpEmis 2; CT-e em EPEC, tpEmis 4): grava o assinado e o prazo. No
  EPEC o evento 110113 vai em seguida à SVC da UF (`app.contingencia.cte`).

SOAP Fault (`ErroSefazDefinitivo`) é outra coisa: o autorizador respondeu e recusou o pedido no envelope, sem
receber o documento. Para CT-e (57), CT-e OS (67) e MDF-e (58) sai 502 `AUTORIZADOR_RECUSOU`, não retentável e
sem gravar nada (`_Perfil.recusas_definitivas`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from lxml import etree
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao, obter_transporte
from app.api.v1.transportes import exigir_certificado_do_emitente, recusa_de_leiaute
from app.certificates import service as certificados
from app.contingencia import cte as contingencia_cte
from app.contingencia import regras
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contingencia.transmissao import prova_da_chave
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import REGRA_XSD as REGRA_XSD_CTE
from app.cte import ErroCTe
from app.cte import autorizacao as cte_autorizacao
from app.cte.evento import ErroEventoCTe
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cte.schemas import CTeIn
from app.cte.transmissao import enviar as enviar_cte
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import AmbienteFiscal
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
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_CTE = "57"
MODELO_MDFE = "58"


class CTeTransmissaoIn(CTeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: str = Field(min_length=44, max_length=44, pattern=r"^[0-9]{44}$")
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )
    tipo_emissao: Literal["1", "4", "7", "8"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 4 EPEC (MOC CT-e 4.00 §11.3.4): emite sem transmitir, registra o evento 110113 na "
            "SVC da UF e transmite em até 168 h por POST /v1/contingencia/{chave}/transmitir; 7 SVC-RS e 8 SVC-SP "
            "(§11.3.3): a SVC da UF, em operação (113), autoriza. A chave tem de trazer o mesmo tpEmis"
        ),
    )
    justificativa_epec: str | None = Field(
        default=None,
        min_length=15,
        max_length=255,
        description="xJust do evento EPEC (MOC CT-e 4.00 §6.1, IP04): obrigatória com tipo_emissao 4, e só nele",
    )

    @model_validator(mode="after")
    def _justificativa_so_no_epec(self) -> CTeTransmissaoIn:
        # O CT-e em EPEC e na SVC não leva dhCont/xJust (Anexo I G008); a justificativa é do evento.
        if (self.tipo_emissao == "4") != (self.justificativa_epec is not None):
            raise ValueError("justificativa_epec é obrigatória com tipo_emissao 4 e só com ele")
        return self


class MDFeTransmissaoIn(MDFeIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: str = Field(min_length=44, max_length=44, pattern=r"^[0-9]{44}$")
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


class DocumentoEmitidoOut(BaseModel):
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
    #: Recusa definitiva do autorizador no envelope (SOAP Fault): 502 `AUTORIZADOR_RECUSOU`, sem gravar.
    #: Vazio = a exceção não é tratada aqui.
    recusas_definitivas: tuple[type[Exception], ...] = ()


PERFIL_CTE = _Perfil(
    tipo="cte",
    modelo=MODELO_CTE,
    servico=ServicoSefaz.CTE_RECEPCAO_SINC,
    rotulo="CT-e",
    erros_de_leiaute=(ErroCTe,),
    regra_leiaute=REGRA_XSD_CTE,
    erros_de_geracao=(ValueError,),
    recusas_definitivas=(ErroSefazDefinitivo,),
)
PERFIL_MDFE = _Perfil(
    tipo="mdfe",
    modelo=MODELO_MDFE,
    servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
    rotulo="MDF-e",
    erros_de_leiaute=(ErroMDFe,),
    regra_leiaute=REGRA_XSD_MDFE,
    erros_de_geracao=(ValueError,),
    recusas_definitivas=(ErroSefazDefinitivo,),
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
    tp_emis: str = "1",
    justificativa: str | None = None,
) -> DocumentoEmitidoOut:
    _exigir_escopo_de_transmissao(tenant)
    tenant_id = tenant.id
    ator = tenant.api_key_prefix

    # Duas transmissões simultâneas da mesma chave passam pelo pré-check e **as duas chamam o
    # autorizador**; a segunda só descobre a duplicata ao commitar. Serializa por (tipo, chave)
    # antes de consultar: a segunda espera o commit da primeira e devolve a prova, sem retransmitir.
    await travar(db, tenant_id, f"transmissao:{perfil.tipo}:{chave}")

    # Replay da mesma chave: transmitir de novo e só então descobrir que o documento
    # existe custa uma segunda chamada ao autorizador e termina em 500 na constraint.
    # Sucesso anterior devolve a prova; tentativa sem confirmação devolve 504 com a
    # instrução de consultar — reenviar às cegas é como se duplica documento fiscal.
    existente = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento == perfil.tipo,
            FiscalDocument.chave == chave,
        )
    )
    if existente is not None:
        linha = await contingencia.obter(db, tenant_id=tenant_id, chave=chave)
        saida = contingencia.para_saida(linha) if linha is not None else None
        if existente.protocolo:
            return DocumentoEmitidoOut(
                chave=existente.chave or chave,
                cstat=existente.codigo_status or "",
                motivo=existente.mensagem_status,
                protocolo=existente.protocolo,
                autorizado=True,
                contingencia=saida,
            )
        if saida is not None:
            # Emitido em contingência: existe de propósito sem protocolo; regulariza-se por /v1/contingencia.
            return DocumentoEmitidoOut(
                chave=existente.chave or chave,
                cstat=existente.codigo_status or "",
                motivo=existente.mensagem_status,
                autorizado=False,
                contingencia=saida,
            )
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"tentativa anterior deste {perfil.rotulo} terminou sem confirmação "
                f"(status {existente.codigo_status or 'SEM_CONF'}); reenviar pode duplicar"
            ),
            proxima_acao=f"consulte a chave {chave} antes de reenviar",
        )

    regra = regras.modalidade(perfil.modelo, tp_emis) if tp_emis != "1" else None
    svc = _svc_da_uf(perfil, uf=uf, tp_emis=tp_emis, regra=regra)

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

    try:
        assinado = assinar(para_dominio, certificado)
    except perfil.erros_de_leiaute as exc:
        # Fora do leiaute: nada é gravado nem transmitido.
        raise recusa_de_leiaute(exc, regra=perfil.regra_leiaute) from exc
    except perfil.erros_de_geracao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    if regra is not None and regra.transmissao_posterior:
        return await _emitir_sem_transmitir(
            db,
            tenant=tenant,
            perfil=perfil,
            regra=regra,
            chave=chave,
            numero=numero,
            serie=serie,
            uf=uf,
            ambiente=ambiente,
            assinado=assinado,
            justificativa=justificativa,
            certificado=certificado,
            transporte=transporte,
        )

    if svc is None:
        url = await _url_do_servico(db, perfil=perfil, uf=uf, ambiente=ambiente)
    else:
        url = await contingencia_cte.url_da_svc(
            db, svc=svc, modelo=perfil.modelo, ambiente=tp_amb(ambiente), servico=perfil.servico
        )
        await contingencia_cte.exigir_svc_em_operacao(
            db, transporte, svc=svc, uf=uf, modelo=perfil.modelo, ambiente=tp_amb(ambiente)
        )

    def em_contingencia(documento: FiscalDocument) -> DocumentoContingencia | None:
        """Na SVC, a linha nasce com o documento, na mesma transação, antes de anotar o desfecho."""
        if svc is None:
            return None
        return contingencia.registrar(
            db,
            documento=documento,
            modelo=perfil.modelo,
            tp_emis=tp_emis,
            uf=uf,
            ambiente=tp_amb(ambiente),
            emitido_em=_emissao(assinado),
            autorizador=svc,
        )

    async def chamada() -> RespostaSefaz:
        return await transmitir(assinado, url)

    circuito = svc or uf.upper()
    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(circuito, perfil.tipo),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {circuito}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except perfil.recusas_definitivas as exc:
        # O autorizador respondeu e recusou o envelope: o documento não foi recebido, e repetir o mesmo
        # pedido daria a mesma recusa. Nada é gravado (não é `SEM_CONF`: o desfecho é conhecido).
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o {perfil.rotulo} ({exc}); nada foi gravado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        sem_confirmacao = await _marcar_sem_confirmacao(
            db,
            tenant_id=tenant_id,
            tipo=perfil.tipo,
            ambiente=ambiente,
            chave=chave,
            motivo=str(exc),
            numero=numero,
            serie=serie,
            xml_assinado=assinado.decode("utf-8", errors="replace"),
        )
        linha_svc = em_contingencia(sem_confirmacao)
        if linha_svc is not None:
            contingencia.anotar_sem_confirmacao(linha_svc, motivo=str(exc) or "sem resposta")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
        ) from exc

    resultado = interpretar(resposta.elemento)

    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=perfil.tipo,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        codigo_status=resultado.cstat,
        mensagem_status=resultado.motivo,
        protocolo=resultado.protocolo,
        xml_assinado=assinado.decode("utf-8"),
    )

    if resultado.autorizada:
        # Protocolo de outra chave ou de outro `tpAmb` não prova este documento (A5): é como não ter protocolo.
        desta_chave = prova_da_chave(
            chave_retorno=resultado.chave,
            protocolo_xml=resultado.protocolo_xml,
            chave=chave,
            ambiente=tp_amb(ambiente),
        )
        proc = montar_proc(resultado, assinado) if desta_chave else None
        if proc is None:
            # Autorização sem protocolo não é autorização (A5): não grava como autorizada.
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"autorizador respondeu {resultado.cstat} sem protocolo de {perfil.rotulo} desta chave: "
                    "o documento não será marcado como autorizado"
                ),
            )
        validar_proc(proc)
        documento.xml_autorizado = proc.decode("utf-8")

    db.add(documento)
    await db.flush()
    linha_svc = em_contingencia(documento)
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


async def _emitir_sem_transmitir(
    db: AsyncSession,
    *,
    tenant: Tenant,
    perfil: _Perfil,
    regra: regras.Modalidade,
    chave: str,
    numero: int,
    serie: int,
    uf: str,
    ambiente: AmbienteFiscal,
    assinado: bytes,
    justificativa: str | None,
    certificado: object,
    transporte: TransporteSOAP,
) -> DocumentoEmitidoOut:
    """MDF-e off-line e CT-e em EPEC: grava o assinado e o prazo; no EPEC, registra o evento na SVC em seguida.

    O EPEC é montado e validado no XSD **antes** de gravar o CT-e: um CT-e que não dá EPEC (tomador ausente,
    evento fora do leiaute) não é emitido. Depois de gravado, queda no EPEC não apaga o CT-e: repetir
    `POST /v1/contingencia/{chave}/epec` é seguro (631 = já registrado).
    """
    evento_epec: bytes | None = None
    if regra.evento_previo:
        try:
            evento_epec = contingencia_cte.epec_assinado(
                assinado, justificativa=justificativa or "", certificado=certificado
            )
        except ErroEventoCTe as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    linha = await _gravar_em_contingencia(
        db,
        tenant=tenant,
        perfil=perfil,
        chave=chave,
        numero=numero,
        serie=serie,
        uf=uf,
        ambiente=ambiente,
        tp_emis=regra.tp_emis,
        assinado=assinado,
        justificativa=justificativa,
    )
    cstat = ""
    motivo: str | None = (
        f"emitido em contingência: transmita até {linha.prazo_transmissao:%d/%m/%Y %H:%M}"
    )
    if evento_epec is not None:
        await contingencia_cte.registrar_epec(
            db,
            tenant_id=tenant.id,
            ator=tenant.api_key_prefix,
            linha=linha,
            evento_assinado=evento_epec,
            transporte=transporte,
        )
        await db.commit()
        cstat, motivo = linha.epec_cstat or "", linha.epec_motivo
    return DocumentoEmitidoOut(
        chave=chave,
        cstat=cstat,
        motivo=motivo,
        autorizado=False,
        contingencia=contingencia.para_saida(linha),
    )


def _emissao(assinado: bytes) -> datetime:
    """`dhEmi` do documento assinado: o prazo da contingência conta da emissão (MOC §11.1 e §11.3.4)."""
    return datetime.fromisoformat(etree.fromstring(assinado).findtext(".//{*}ide/{*}dhEmi") or "")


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
    justificativa: str | None,
) -> DocumentoContingencia:
    """Documento emitido sem autorização prévia: grava o assinado e o prazo, e não transmite.

    MDF-e off-line (MOC 3.00b §11.1): "emiti-lo em contingência Off-line, imprimir o DAMDFE e depois de superado o
    problema técnico, transmitir o arquivo XML do MDFe para autorização", em até 168 horas, com a mesma chave.
    CT-e em EPEC (MOC CT-e 4.00 §11.3.4): o CT-e com tpEmis 4 é gerado antes do evento e transmitido depois à SEFAZ
    autorizadora; a justificativa gravada é a do evento.
    """
    emissao = _emissao(assinado)
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=perfil.tipo,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        xml_assinado=assinado.decode("utf-8"),
        emitido_em=emissao,
        mensagem_status=f"emitido em contingência (tpEmis {tp_emis}), sem autorização",
    )
    db.add(documento)
    await db.flush()
    linha = contingencia.registrar(
        db,
        documento=documento,
        modelo=perfil.modelo,
        tp_emis=tp_emis,
        uf=uf,
        ambiente=tp_amb(ambiente),
        emitido_em=emissao,
        justificativa=justificativa,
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
    return linha


async def _marcar_sem_confirmacao(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tipo: str,
    ambiente: AmbienteFiscal,
    chave: str,
    motivo: str,
    numero: int | None = None,
    serie: int | None = None,
    xml_assinado: str | None = None,
) -> FiscalDocument:
    """Timeout depois do envio: grava `SEM_CONF` para o documento não ficar invisível (o chamador faz o commit).

    `SEM_CONF` (o mesmo sentinela da NF-e) significa "foi enviado e não sabemos o desfecho"; a consulta por
    chave é que resolve. O ambiente é o que foi usado no envio, não um palpite.

    O XML assinado vai junto: sem ele, uma autorização descoberta depois na consulta não teria como
    montar o `cteProc`/`mdfeProc` — a prova fiscal existiria no autorizador e não aqui.
    """
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero) if numero is not None else None,
        serie=str(serie) if serie is not None else None,
        codigo_status="SEM_CONF",
        mensagem_status=motivo[:500],
        xml_assinado=xml_assinado,
    )
    db.add(documento)
    await db.flush()
    return documento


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
) -> DocumentoEmitidoOut:
    # Um só valor para o `tpAmb` do XML e do QR Code, o endpoint e o ambiente gravado.
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        perfil=PERFIL_CTE,
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        uf=pedido.emitente.uf,
        ambiente=ambiente,
        assinar=gerar_cte,
        para_dominio=replace(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), tipo_emissao=pedido.tipo_emissao
        ),
        tp_emis=pedido.tipo_emissao,
        justificativa=pedido.justificativa_epec,
        transmitir=lambda assinado, url: enviar_cte(transporte, url=url, cte_assinado=assinado),
        interpretar=cte_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.procnfe(assinado),
        validar_proc=cte_autorizacao.validar_proc,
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
) -> DocumentoEmitidoOut:
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        perfil=PERFIL_MDFE,
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj or "",
        numero=pedido.numero,
        serie=pedido.serie,
        uf=pedido.uf_inicio,
        ambiente=ambiente,
        assinar=gerar_mdfe,
        # O mesmo ambiente escolhe o endpoint, é gravado no documento e vai no `tpAmb` (ide e QR Code).
        para_dominio=replace(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), tipo_emissao=pedido.tipo_emissao
        ),
        tp_emis=pedido.tipo_emissao,
        transmitir=lambda assinado, url: enviar_mdfe(transporte, url=url, mdfe_assinado=assinado),
        interpretar=mdfe_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=mdfe_autorizacao.validar_proc,
    )


def _ambiente(nome: str) -> AmbienteFiscal:
    """Nome do ambiente → enum; fora do domínio é `ValueError`, nunca homologação por omissão."""
    return AmbienteFiscal(nome)


__all__ = [
    "MODELO_CTE",
    "MODELO_MDFE",
    "router",
]
