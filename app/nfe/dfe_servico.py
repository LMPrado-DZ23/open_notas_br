"""Cliente SOAP do `NFeDistribuicaoDFe`: consulta, persiste e respeita o consumo.

**Procedência do contrato, explicitamente separada** (detalhe em `docs/INVESTIGACAO-WSDL-DFE.md`):

| Elemento | Onde veio |
|---|---|
| endpoint de produção `www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/...asmx`, serviço 1.00 | **página oficial** do portal NF-e (sha256 registrado em `sources/`) |
| endpoint de homologação `hom1.nfe.fazenda.gov.br/...` | **página oficial** do portal NF-e de homologação (`sources/oficiais/webservices-nfe-2026-12-15`); o `hom.nfe...` informado antes pelo dono não consta nela |
| namespace, operação, `nfeDadosMsg`, SOAP 1.2, wrapper `nfeDistDFeInteresse` | **duas implementações independentes** (NFePHP e Zeus DFe.NET) que concordam entre si |
| `distDFeInt`, `docZip`, `cStat` | **XSD oficial** do leiaute 1.01 (já no repositório) |

O WSDL oficial em si não foi obtido: os hosts do Ambiente Nacional respondem **403** a cliente automatizado
(homologação e produção, GET e POST, com e sem cookies/Referer). O 403 é de HTTP, não de mTLS: o aperto de mão TLS
conclui com o certificado do servidor e **sem exigir certificado de cliente** — não há A1 no ambiente para testar
mTLS de qualquer forma (D27-A).

Controle de consumo: `656` (consumo indevido) **não é retentado**. Repetir de imediato é exatamente o que agrava o
bloqueio; o retorno traz a marca e quem chama decide quando voltar.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.nfe import dfe_repositorio
from app.nfe.dfe import (
    CSTAT_COM_DOCUMENTO,
    CSTAT_CONSUMO_INDEVIDO,
    CSTAT_SEM_DOCUMENTO,
    ResultadoDistDFe,
    interpretar_retorno,
    montar_cons_chave,
    montar_cons_nsu,
    montar_dist_nsu,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.recebidos.intervalos import ilegivel, pendente_ilegivel, retomar_do_an, sem_nsu

#: Envelope de dois níveis, action e retorno: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.NFE_DISTRIBUICAO_DFE


class ConsultaDFeInvalida(ValueError):
    """Pedido mal formado: dois modos ao mesmo tempo, ou nenhum."""


@dataclass(frozen=True, slots=True)
class PedidoDFe:
    """Um dos três modos do leiaute. Exatamente um campo preenchido."""

    ult_nsu: str | None = None
    nsu: str | None = None
    chave: str | None = None

    def __post_init__(self) -> None:
        preenchidos = [campo for campo in (self.ult_nsu, self.nsu, self.chave) if campo]
        if len(preenchidos) != 1:
            raise ConsultaDFeInvalida(
                "informe exatamente um modo: ult_nsu (distNSU), nsu (consNSU) ou chave (consChNFe)"
            )


@dataclass(frozen=True, slots=True)
class ResumoConsulta:
    resultado: ResultadoDistDFe
    persistencia: dfe_repositorio.ResumoPersistencia
    xml_pedido: bytes

    @property
    def consumo_indevido(self) -> bool:
        return self.resultado.cstat == CSTAT_CONSUMO_INDEVIDO

    @property
    def deve_continuar(self) -> bool:
        """Ainda há NSU a buscar: quem chama pode pedir outro lote (respeitando o intervalo oficial)."""
        return self.resultado.ha_mais and not self.consumo_indevido


def montar_pedido(*, cnpj: str, pedido: PedidoDFe, ambiente: str, uf: str | None) -> bytes:
    if pedido.ult_nsu is not None:
        return montar_dist_nsu(cnpj=cnpj, ult_nsu=pedido.ult_nsu, ambiente=ambiente, uf=uf)
    if pedido.nsu is not None:
        return montar_cons_nsu(cnpj=cnpj, nsu=pedido.nsu, ambiente=ambiente, uf=uf)
    return montar_cons_chave(cnpj=cnpj, chave=pedido.chave or "", ambiente=ambiente, uf=uf)


async def consultar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    pedido: PedidoDFe,
    url: str,
    ambiente: str,
    transporte: TransporteSOAP,
    uf: str | None = None,
    persistir: bool = True,
    ao_chegar: Callable[[], Awaitable[None]] | None = None,
    ao_responder: Callable[[ResultadoDistDFe], Awaitable[None]] | None = None,
) -> ResumoConsulta:
    """Monta o pedido, envia ao autorizador, interpreta o retorno e persiste o que veio.

    `ao_chegar` roda com o `retDistDFeInt` na mão, antes de interpretá-lo; Fault, HTML, bytes inválidos e tempo
    esgotado não chegam até ele. `ao_responder` vê
    o retorno antes de qualquer conferência do lote. No consumo indevido (656) nada do lote é gravado; o `ultNSU` de um
    `distNSU` é o ponto de retomada (NT 2014.002 §3.11.4.1, p. 15) e o controle o adota, registrando o intervalo pulado
    (`app.recebidos.intervalos`).
    """
    xml = montar_pedido(cnpj=cnpj, pedido=pedido, ambiente=ambiente, uf=uf)
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=xml,
        servico=SERVICO,
    )
    if ao_chegar is not None:
        await ao_chegar()
    resultado = interpretar_retorno(resposta.elemento)
    if pedido.nsu is not None:
        resultado = _com_o_nsu_pedido(resultado, pedido.nsu)
    if ao_responder is not None:
        await ao_responder(resultado)
    if persistir:
        await dfe_repositorio.travar_controle(sessao, tenant_id, cnpj=cnpj, ambiente=ambiente)

    if resultado.cstat == CSTAT_CONSUMO_INDEVIDO and persistir:
        # A tentativa arma o intervalo mínimo entre consultas.
        await dfe_repositorio.registrar_tentativa(sessao, tenant_id, cnpj=cnpj, ambiente=ambiente)
        if pedido.ult_nsu is not None:
            await _retomar(
                sessao,
                resultado,
                tenant_id=tenant_id,
                cnpj=cnpj,
                ambiente=ambiente,
                pedido=pedido.ult_nsu,
            )
        await sessao.commit()
        persistir = False

    if persistir:
        resumo = await dfe_repositorio.guardar(
            sessao,
            tenant_id=tenant_id,
            cnpj=cnpj,
            ambiente=ambiente,
            resultado=resultado,
            nsu_pedido=pedido.ult_nsu,
            pontual=pedido.ult_nsu is None,
            por_chave=pedido.chave is not None,
        )
        await _anotar_resposta(sessao, resultado, tenant_id, cnpj, ambiente, pedido)
        # `guardar` só faz `flush`; sem commit a consulta responderia 200 e o documento sumiria ao fechar a
        # sessão. Custou um teste para aparecer: a rota dizia "1 documento gravado" e a listagem vinha vazia.
        await sessao.commit()
    else:
        controle = await dfe_repositorio.controle_para_leitura(
            sessao, tenant_id, cnpj=cnpj, ambiente=ambiente
        )
        resumo = dfe_repositorio.ResumoPersistencia(
            novos=0,
            repetidos=len(resultado.documentos),
            ultimo_nsu=controle.ultimo_nsu,
            max_nsu=controle.max_nsu,
            lacunas=(),
        )
    return ResumoConsulta(resultado=resultado, persistencia=resumo, xml_pedido=xml)


def par(ambiente: str, cnpj: str) -> str:
    """Chave de `DfeControle.cursores`."""
    return f"{ambiente}:{cnpj}"


async def _retomar(
    sessao: AsyncSession,
    resultado: ResultadoDistDFe,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
    pedido: str,
) -> None:
    controle = await dfe_repositorio.controle_do_par(
        sessao, tenant_id, cnpj=cnpj, ambiente=ambiente
    )
    cursor = dict(controle.cursores.get(par(ambiente, cnpj), {}))
    ja_coberto = max(cursor.get("nsu", "").zfill(15), pedido.zfill(15))
    adotou = await retomar_do_an(
        sessao,
        controle,
        do_an=resultado.ultimo_nsu,
        max_do_an=resultado.max_nsu,
        ja_coberto=ja_coberto,
        tenant_id=tenant_id,
        modelo="nfe",
        interessado=cnpj,
        ambiente=ambiente,
        marca={"ambiente": ambiente, "interessado": cnpj},
        gravados=cursor.get("avulsos", []),
    )
    if adotou:
        cursor["nsu"] = resultado.ultimo_nsu.zfill(15)
        controle.cursores = {**controle.cursores, par(ambiente, cnpj): cursor}


def _com_o_nsu_pedido(resultado: ResultadoDistDFe, pedido: str) -> ResultadoDistDFe:
    """O `consNSU` devolve um único documento, "referente ao NSU informado" (NT 2014.002 v1.40 §3.6, p. 9): sem número
    próprio (atributo ausente ou 15 zeros), ele leva o pedido. Com mais de um `docZip` não há como saber qual é o
    pedido, e a resposta segue como veio. O `ultNSU` é o "Último NSU pesquisado" (campo B08, p. 6): preenchido e
    diferente do pedido, a resposta é de outra consulta, e o número não é emprestado.
    """
    if len(resultado.documentos) != 1 or len(resultado.nsus) != 1 or resultado.nsu_vazio:
        return resultado
    (documento,) = resultado.documentos
    if documento.nsu.strip("0"):
        return resultado
    numero = pedido.zfill(15)
    if resultado.ultimo_nsu.strip("0") and resultado.ultimo_nsu.zfill(15) != numero:
        return resultado
    return replace(resultado, documentos=(replace(documento, nsu=numero),), nsus=(numero,))


async def _anotar_resposta(
    sessao: AsyncSession,
    resultado: ResultadoDistDFe,
    tenant_id: uuid.UUID,
    cnpj: str,
    ambiente: str,
    pedido: PedidoDFe,
) -> None:
    """Depois de o lote ser gravado: fecha o que chegou nos intervalos do par e, no `distNSU`, anda o cursor dele."""
    if resultado.cstat not in (CSTAT_SEM_DOCUMENTO, CSTAT_COM_DOCUMENTO):
        return
    controle = await dfe_repositorio.controle_do_par(
        sessao, tenant_id, cnpj=cnpj, ambiente=ambiente
    )
    marca = {"ambiente": ambiente, "interessado": cnpj}
    intervalos = controle.intervalos_pulados
    # Sem `NSU` (ou zero) o documento não é posição na fila: fora do cursor, dos intervalos e dos avulsos.
    entregues = {
        int(d.nsu) for d in resultado.documentos if d.nsu.isascii() and d.nsu.isdigit()
    } - {0}
    for numero in entregues:
        intervalos = sem_nsu(intervalos, numero, **marca)
    if pedido.nsu is not None:
        if resultado.cstat == CSTAT_SEM_DOCUMENTO:
            intervalos = sem_nsu(intervalos, pedido.nsu, **marca)
        elif int(pedido.nsu) not in entregues:
            intervalos = ilegivel(intervalos, pedido.nsu, **marca)
    if pedido.ult_nsu is not None:
        # O ilegível da fila fica registrado: o `/v1` não guarda lacunas, e o cursor já passou dele. O que está em
        # `dfe_documentos` não entra aqui: a pendência a mais só repete uma consulta.
        ja = set(controle.cursores.get(par(ambiente, cnpj), {}).get("avulsos", []))
        for nsu in resultado.ilegiveis:
            if int(nsu) not in ja:
                intervalos = pendente_ilegivel(intervalos, nsu, **marca)
    controle.intervalos_pulados = intervalos
    if pedido.ult_nsu is None and entregues:
        # Obtido fora da sequência: um intervalo registrado depois não o inclui.
        cursor = dict(controle.cursores.get(par(ambiente, cnpj), {}))
        # Com teto: quem só usa `consNSU` nunca poda a lista, e o que sai dela só repete uma consulta.
        cursor["avulsos"] = sorted(set(cursor.get("avulsos", [])) | entregues)[-1000:]
        controle.cursores = {**controle.cursores, par(ambiente, cnpj): cursor}
    if pedido.ult_nsu is not None:
        anterior = controle.cursores.get(par(ambiente, cnpj), {})
        nsu = max(
            anterior.get("nsu", "").zfill(15),
            pedido.ult_nsu.zfill(15),
            resultado.ultimo_nsu.zfill(15),
        )
        avulsos = [n for n in anterior.get("avulsos", []) if n > int(nsu)]
        cursor = {"nsu": nsu, "em": datetime.now(UTC).isoformat(), "avulsos": avulsos}
        controle.cursores = {**controle.cursores, par(ambiente, cnpj): cursor}
        controle.barrado_desde = controle.barrado_motivo = None


__all__ = [
    "SERVICO",
    "ConsultaDFeInvalida",
    "PedidoDFe",
    "ResumoConsulta",
    "consultar",
    "montar_pedido",
]
