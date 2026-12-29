"""Contingência no contrato v2 (ONB-043, 104, 112, 180, 191 e 201): o que o pedido traz, o estado e o bloco da resposta.

A regra fiscal é a de `app.contingencia` (modalidades, prazos, transmissão posterior); aqui fica só o que o contrato
acrescenta, igual para todo modelo:

- **estado** — o documento emitido sem autorização prévia (off-line, FS-DA ou EPEC registrado) é `em_contingencia` até o
  autorizador normal responder. Enquanto isso nenhuma resposta o devolve a `erro_envio`: ele já circula, e o 217 da
  consulta só diz que ainda falta transmitir. Na SVC não há esse estado: a SVC autoriza, e a nota não vai à SEFAZ de origem
  (MOC 7.0 Anexo III §2.3.1; MOC CT-e 4.00 §11.2 c);
- **EPEC sem registro comprovado** — `situacao_incerta`: o DANFE não pode ser impresso (MOC 7.0 §3.3.1);
- **número** — a contingência não reutiliza o número transmitido em outro `tpEmis` (MOC 7.0 Anexo IV §5 e §3.3.1; Anexo
  III §2.1.3.5); a nota rejeitada na regularização é refeita "com a mesma numeração e série" (Anexo IV §5).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.contingencia import nfce_epec, regras
from app.contingencia import servico as contingencia
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.prova import denegada
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_EPEC_RECUSADO,
    STATUS_REJEITADA,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.nfe import veredito

EM_CONTINGENCIA = "em_contingencia"
SITUACAO_INCERTA = "situacao_incerta"
TPEMIS_NORMAL = "1"
TPEMIS_EPEC = "4"
XJUST_MIN = 15
XJUST_MAX = 256

ModalidadeV2 = Literal["svc", "epec", "fs_da", "offline"]
_MODALIDADE: dict[str, ModalidadeV2] = {
    "SVC-AN": "svc",
    "SVC-RS": "svc",
    "SVC-SP": "svc",
    "EPEC": "epec",
    "FS-DA": "fs_da",
    "off-line": "offline",
}
#: Modelos que o `/v2` emite em contingência. O BP-e, o TM, o TA e a NF3e têm o off-line só no `/v1`.
MODELOS_EM_CONTINGENCIA = frozenset(
    {
        ModeloV2.NFE,
        ModeloV2.NFCE,
        ModeloV2.CTE,
        ModeloV2.CTEOS,
        ModeloV2.CTE_SIMPLIFICADO,
        ModeloV2.MDFE,
        ModeloV2.DCE,
        ModeloV2.NFCOM,
        ModeloV2.NFAG,
        ModeloV2.NFGAS,
    }
)


# ---------------------------------------------------------------------------- pedido


class EntradaEmContingencia(Estrito):
    """`dhCont` e `xJust` do `ide`, com as tags do leiaute (ONB-011). Vão juntos, e só com `tpEmis` diferente de 1."""

    tpEmis: str = TPEMIS_NORMAL
    dhCont: AwareDatetime | None = Field(
        default=None,
        description="data e hora da entrada em contingência, com fuso; só com tpEmis diferente de 1",
    )
    xJust: str | None = Field(
        default=None,
        min_length=XJUST_MIN,
        max_length=XJUST_MAX,
        description="motivo da entrada em contingência; só com tpEmis diferente de 1",
    )

    @model_validator(mode="after")
    def _dados_so_na_contingencia(self) -> EntradaEmContingencia:
        informados = (self.dhCont is not None, self.xJust is not None)
        if self.tpEmis == TPEMIS_NORMAL:
            if any(informados):
                raise ValueError("dhCont e xJust só existem com tpEmis diferente de 1")
        elif not all(informados):
            raise ValueError(f"tpEmis {self.tpEmis} exige dhCont e xJust")
        elif len((self.xJust or "").strip()) < XJUST_MIN:
            raise ValueError(f"xJust precisa de {XJUST_MIN} caracteres sem os espaços das pontas")
        return self


class EntradaOffline(EntradaEmContingencia):
    """Documento com uma contingência só, a off-line (`tpEmis` 2)."""

    tpEmis: Literal["1", "2"] = Field(
        default="1",
        description=(
            "1 normal; 2 contingência off-line: gera, assina e grava sem transmitir (estado `em_contingencia`); o serviço "
            "transmite depois, com a mesma chave, no prazo do manual"
        ),
    )


def sem_campos_de_contingencia(dados: dict[str, Any]) -> dict[str, Any]:
    """O pedido como entra no hash: a emissão normal não leva os campos de contingência, e o hash das referências
    gravadas antes deles continua o mesmo."""
    if dados.get("tpEmis", TPEMIS_NORMAL) != TPEMIS_NORMAL:
        return dados
    return {
        campo: valor for campo, valor in dados.items() if campo not in ("tpEmis", "dhCont", "xJust")
    }


def conferir_entrada(dh_cont: datetime | None, *, emissao: datetime) -> None:
    """A entrada em contingência não é posterior à emissão: 558 na NF-e, 417 nos DF-e de serviço (regra G06)."""
    if dh_cont is not None and dh_cont > emissao:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="a entrada em contingência (dhCont) não pode ser posterior à emissão (dhEmi)",
            detalhes=[{"campo": "dhCont", "regra": "dhCont <= dhEmi"}],
        )


# ---------------------------------------------------------------------------- resposta


class EpecV2Out(BaseModel):
    cStat: str | None = None
    xMotivo: str | None = None
    nProt: str | None = None
    dhRegEvento: datetime | None = None


class ContingenciaV2Out(BaseModel):
    """O bloco `contingencia` da consulta. A prova da autorização continua em `prova`."""

    modalidade: ModalidadeV2
    tpEmis: str
    autorizador: str = Field(
        description="SVC-AN, SVC-RS ou SVC-SP; `normal` na transmissão posterior"
    )
    dhCont: datetime | None = None
    xJust: str | None = None
    situacao: str = Field(
        description="pendente, autorizada, rejeitada, sem_confirmacao ou epec_recusado"
    )
    prazo_transmissao: datetime | None = Field(
        default=None, description="limite do manual para chegar ao autorizador normal"
    )
    prazo_regra: str = ""
    fora_do_prazo: bool = False
    epec: EpecV2Out | None = Field(
        default=None, description="o registro do EPEC, que não é autorização da nota"
    )
    proxima_acao: str | None = Field(
        default=None,
        description="o que fazer quando só a SEFAZ destrava o EPEC desta nota (MOC 7.0 §3.3.17.2)",
    )


def bloco(linha: DocumentoContingencia | None) -> ContingenciaV2Out | None:
    if linha is None:
        return None
    saida = contingencia.para_saida(linha)
    return ContingenciaV2Out(
        modalidade=_MODALIDADE[saida.modalidade],
        tpEmis=linha.tp_emis,
        autorizador=linha.autorizador,
        dhCont=linha.dh_cont,
        xJust=linha.justificativa,
        situacao=saida.status,
        prazo_transmissao=linha.prazo_transmissao,
        prazo_regra=saida.prazo_regra,
        fora_do_prazo=saida.fora_do_prazo,
        epec=(
            EpecV2Out(
                cStat=linha.epec_cstat,
                xMotivo=linha.epec_motivo,
                nProt=linha.epec_protocolo,
                dhRegEvento=linha.epec_registrado_em,
            )
            if linha.tp_emis == TPEMIS_EPEC
            else None
        ),
        proxima_acao=(
            contingencia.pedir_liberacao_do_epec(linha)
            if contingencia.epec_preso_na_sefaz(linha)
            else None
        ),
    )


def modalidades(modelo: ModeloV2) -> list[ModalidadeV2]:
    """As modalidades que o `/v2` transmite para o modelo, no vocabulário do bloco `contingencia` (ONB-043)."""
    if modelo not in MODELOS_EM_CONTINGENCIA:
        return []
    codigo = MODELOS[modelo].codigo
    return list(
        dict.fromkeys(
            _MODALIDADE[regra.nome]
            for (do_modelo, tp_emis), regra in regras.MODALIDADES.items()
            if do_modelo == codigo and not pendencias(do_modelo, tp_emis)
        )
    )


def pendencias(codigo: str, tp_emis: str) -> list[str]:
    """O que falta na fonte para transmitir a modalidade: hoje, só o serviço de EPEC da NFC-e em SP."""
    if (codigo, tp_emis) != ("65", TPEMIS_EPEC):
        return []
    return nfce_epec.pendencias(nfce_epec.RECEPCAO, "2")


# ---------------------------------------------------------------------------- estado


async def linha_de(
    db: AsyncSession, registro: DocumentoV2, *, travar: bool = False, reler: bool = False
) -> DocumentoContingencia | None:
    """A linha da contingência do documento do registro. `reler`: o que está gravado agora, e não o objeto da sessão.
    `travar`: relida com trava, na ordem única (antes do documento e do registro; `app.contrato_v2.venda.travar_cadeia`)."""
    if registro.fiscal_document_id is None:
        return None
    consulta = select(DocumentoContingencia).where(
        DocumentoContingencia.tenant_id == registro.tenant_id,
        DocumentoContingencia.fiscal_document_id == registro.fiscal_document_id,
    )
    if travar or reler:
        consulta = consulta.execution_options(populate_existing=True)
    if travar:
        consulta = consulta.with_for_update()
    linha: DocumentoContingencia | None = await db.scalar(consulta)
    return linha


def estado_da_linha(linha: DocumentoContingencia) -> str | None:
    """Estado do documento sem autorização provada, pela linha da regularização.

    `None` quando quem decide é outro: a prova no documento (linha autorizada) ou a própria emissão (SVC)."""
    if linha.autorizador != regras.AUTORIZADOR_NORMAL or linha.status == STATUS_AUTORIZADA:
        return None
    if linha.status == STATUS_EPEC_RECUSADO:
        # O EPEC recusado que voltou à rede: até a resposta (ou a reconsulta, se o processo caiu), pode estar registrado.
        return SITUACAO_INCERTA if linha.epec_motivo == contingencia.EPEC_EM_VOO else "rejeitado"
    if contingencia.status_vigente(linha) == STATUS_REJEITADA:
        return "denegado" if denegada(linha.modelo, linha.ultimo_cstat) else "rejeitado"
    if epec_sem_registro(linha):
        return SITUACAO_INCERTA
    return EM_CONTINGENCIA


def estado_vigente(registro: DocumentoV2) -> str:
    """O estado gravado, salvo a NF-e ou NFC-e `rejeitado` com `cStat` de autorização: a autorizada com alerta (120) que o
    motor não reconhecia. Ela pode valer na SEFAZ: está em `situacao_incerta`, a reconsulta a fecha com a prova, e até lá
    nenhuma outra nota da mesma venda sai nem reaproveita o número."""
    cstat = (registro.rejeicao or {}).get("cStat")
    if (
        registro.estado == "rejeitado"
        and MODELOS[ModeloV2(registro.modelo)].codigo in veredito.MODELOS
        and cstat in veredito.CSTAT_SEM_PROVA
    ):
        return SITUACAO_INCERTA
    return registro.estado


def epec_sem_registro(linha: DocumentoContingencia) -> bool:
    return linha.tp_emis == TPEMIS_EPEC and contingencia.epec_registro(linha) is None


def falta_o_epec(linha: DocumentoContingencia) -> bool:
    """O evento precisa sair antes da nota: sem registro, e o autorizador não disse que já o tem (573 ou 485)."""
    return (
        epec_sem_registro(linha) and linha.epec_cstat not in contingencia.CSTAT_EPEC_JA_REGISTRADO
    )


def rejeicao_da_linha(linha: DocumentoContingencia) -> dict[str, Any] | None:
    """`cStat` e `xMotivo` literais da recusa (ONB-033): do EPEC ou da transmissão posterior."""
    if linha.status == STATUS_EPEC_RECUSADO:
        return {"cStat": linha.epec_cstat, "xMotivo": linha.epec_motivo}
    if contingencia.status_vigente(linha) == STATUS_REJEITADA:
        return {"cStat": linha.ultimo_cstat, "xMotivo": linha.ultimo_motivo}
    return None


# ---------------------------------------------------------------------------- substituição


async def linha_da_anterior(
    db: AsyncSession, tenant_id: uuid.UUID, documento: FiscalDocument | None, *, tp_emis: str
) -> DocumentoContingencia | None:
    """A linha da tentativa que o pedido quer substituir, relida sob a trava da chave. 409 se ela ainda pode virar nota.

    A trava é a da transmissão posterior: ou ela já marcou o envio (e aqui recusa), ou encontra a tentativa substituída
    (`exigir_nao_substituida`). Nunca as duas notas valem. A linha não é travada aqui: o contador da numeração vem antes dela
    (ordem em `app.contrato_v2.venda`), e a prova que chegar no meio é achada, com ela travada, na reconferência da venda.
    """
    if documento is None or not documento.chave:
        return None
    await travar(db, tenant_id, f"contingencia:{documento.chave}")
    linha = await contingencia.obter(db, tenant_id=tenant_id, chave=documento.chave, reler=True)
    if linha is None:
        return None
    if estado_da_linha(linha) in (EM_CONTINGENCIA, SITUACAO_INCERTA):
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe="a tentativa anterior foi emitida em contingência e está sendo transmitida de novo",
        )
    if contingencia.epec_registro(linha) is not None and tp_emis != TPEMIS_EPEC:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                "a tentativa anterior tem EPEC registrado: refaça a nota com tpEmis 4, a mesma série e os mesmos dados do "
                "EPEC, porque sem ela o EPEC fica pendente de conciliação e bloqueia o emitente (MOC 7.0 §3.3.8 e §3.3.11)"
            ),
        )
    return linha


def numero_volta(documento: FiscalDocument, *, tp_emis: str) -> bool:
    """O número da tentativa anterior pode ir na nova? Sim no mesmo `tpEmis`, no que não chegou a ser transmitido e na
    emissão normal que refaz a nota sem autorização prévia; não no transmitido em outro `tpEmis`. O documento que já
    cedeu o número fica sem chave: quem responde por ele é `numeracao.numero_reaproveitavel`."""
    anterior = (documento.chave or "")[34:35]
    if not anterior or anterior == tp_emis or documento.codigo_status is None:
        return True
    modelo = (documento.chave or "")[20:22]
    regra = regras.MODALIDADES.get((modelo, anterior))
    return (
        tp_emis == TPEMIS_NORMAL
        and regra is not None
        and regra.transmissao_posterior
        and not regra.evento_previo
    )


def substituida() -> Any:
    """Condição SQL: o documento da linha é de uma referência v2 que outra já substituiu."""
    nova = aliased(DocumentoV2)
    return exists().where(
        DocumentoV2.tenant_id == DocumentoContingencia.tenant_id,
        DocumentoV2.fiscal_document_id == DocumentoContingencia.fiscal_document_id,
        nova.tenant_id == DocumentoV2.tenant_id,
        nova.modelo == DocumentoV2.modelo,
        nova.substitui_referencia == DocumentoV2.referencia,
    )


async def exigir_nao_substituida(db: AsyncSession, linha: DocumentoContingencia) -> None:
    """A nota de uma tentativa já substituída não sai mais: a venda tem outro documento."""
    achada = await db.scalar(
        select(DocumentoContingencia.id).where(DocumentoContingencia.id == linha.id, substituida())
    )
    if achada is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="a referência deste documento já foi substituída por outra: transmiti-lo daria duas notas à mesma venda",
            proxima_acao=(
                contingencia.pedir_liberacao_do_epec(linha)
                if contingencia.epec_no_autorizador(linha)
                else None
            ),
        )


def exigir_nao_denegada(linha: DocumentoContingencia) -> None:
    """A rejeição se corrige (o cadastro do emitente ou do destinatário, por exemplo) e o mesmo XML pode voltar. A denegação
    não: a nota ficou registrada no autorizador, com o número, e retransmiti-la não muda o desfecho."""
    if estado_da_linha(linha) == "denegado":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o documento foi denegado (cStat {linha.ultimo_cstat}): o desfecho é definitivo, e ele não é retransmitido",
        )


def simulada() -> Any:
    """Condição SQL: o documento da linha nasceu no ambiente `simulacao` do v2."""
    return exists().where(
        DocumentoV2.tenant_id == DocumentoContingencia.tenant_id,
        DocumentoV2.fiscal_document_id == DocumentoContingencia.fiscal_document_id,
        DocumentoV2.ambiente == "simulacao",
    )


async def e_simulada(db: AsyncSession, linha: DocumentoContingencia) -> bool:
    achada = await db.scalar(
        select(DocumentoContingencia.id).where(DocumentoContingencia.id == linha.id, simulada())
    )
    return achada is not None


__all__ = [
    "EM_CONTINGENCIA",
    "MODELOS_EM_CONTINGENCIA",
    "ContingenciaV2Out",
    "EntradaEmContingencia",
    "EntradaOffline",
    "bloco",
    "conferir_entrada",
    "e_simulada",
    "epec_sem_registro",
    "estado_da_linha",
    "estado_vigente",
    "exigir_nao_denegada",
    "exigir_nao_substituida",
    "falta_o_epec",
    "linha_da_anterior",
    "linha_de",
    "modalidades",
    "numero_volta",
    "pendencias",
    "rejeicao_da_linha",
    "sem_campos_de_contingencia",
    "simulada",
    "substituida",
]
