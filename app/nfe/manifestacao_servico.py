"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

`sequencia` é a contagem por (tenant, chave, ambiente, tipo) e vai no `nSeqEvento`: até 2 de cada tipo
(`manifestacao.SEQUENCIA_MAXIMA`). O registro segue `app.core.retorno_de_evento`, como os eventos do CT-e.

**Estados da linha.** `cstat` nulo é tentativa **sem resposta**, 135 e 136 são **registro** (NT 2020.001 v1.60, 6.3.9), com o
`procEventoNFe` válido no XSD, e 573 é evento **registrado sem prova**: o retorno não traz o protocolo, e nenhuma consulta o
devolve a quem manifestou. A de situação lista "unicamente" cancelamento, carta de correção e EPEC (MOC 7.0, §5.4.3, p. 83;
NT 2015.002 v1.41), e a distribuição não entrega a manifestação ao destinatário (MOC 7.0, Tabela 5-25). A recusa não é estado:
apaga a intenção nova e não resolve a dúvida de um envio anterior sem resposta.

**Ordem.** Entre as conclusivas vale a mais recente (Ajuste SINIEF 07/05, cláusula 15-C, §2º). `enviado_em` é gravado a cada
envio, antes da rede, e guarda o último envio que **pode** ter registrado o evento: a resposta que diz que aquele envio nada
registrou (573 ou recusa) devolve o valor anterior. Só a linha mais recente responde pela nota; sem prova, a nota está em
dúvida.

**O que cada pedido faz**, pela última linha de mesmo tipo e justificativa:

| Linha | Pedido repetido |
|---|---|
| registrada, e a mais recente | devolve o registro, nada sai |
| registrada, com outra depois (registrada ou em dúvida) | evento novo, na sequência seguinte (NT 2020.001, item 3.E) |
| sem resposta | reenvia na mesma sequência |
| 573, sem outra registrada depois | devolve a dúvida, nada sai: a sequência seguinte seria o mesmo evento duas vezes |
| 573, com outra registrada depois de todo envio dela | evento novo, na sequência seguinte |

`nova_sequencia` é a saída do 573: o destinatário declara que quer a sequência seguinte sabendo que a anterior pode existir.
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core import auditoria, servicos_soap, xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.core.retorno_de_evento import (
    MARCA,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    reservar,
    transmitir,
)
from app.db.models.invoice import NfeManifestacao
from app.nfe.evento import exigir_retorno_do_evento
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_LOTE_PROCESSADO
from app.nfe.manifestacao import (
    CONCLUSIVAS,
    DESCRICOES,
    NS,
    SEQUENCIA_MAXIMA,
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    montar_proc,
    validar_proc,
)
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

#: 135: registrado e vinculado à NF-e; 136: registrado, com a vinculação prejudicada (NT 2020.001 v1.60, 6.3.9).
CSTAT_REGISTRADO = frozenset({"135", "136"})
NS_ASSINATURA = "http://www.w3.org/2000/09/xmldsig#"


class ManifestacaoRecusada(Exception):
    """O autorizador recusou a manifestação; `cstat` e `motivo` vêm do retorno."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"manifestação recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class ResultadoManifestacaoRegistrada:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    ja_estava_registrada: bool
    registro: NfeManifestacao


@dataclass(frozen=True, slots=True)
class _Desfecho:
    cstat: str
    motivo: str | None
    protocolo: str | None

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_REGISTRADO


def _resultado(registro: NfeManifestacao, *, ja_estava: bool) -> ResultadoManifestacaoRegistrada:
    return ResultadoManifestacaoRegistrada(
        chave=registro.chave,
        tipo_evento=registro.tipo_evento,
        sequencia=registro.sequencia,
        cstat=registro.cstat or "",
        motivo=registro.motivo,
        protocolo=registro.protocolo,
        ja_estava_registrada=ja_estava,
        registro=registro,
    )


def _justificativa(xml_evento: str) -> str:
    raiz = etree.fromstring(xml_evento.encode("utf-8"), xml_seguro.parser_endurecido())
    return " ".join("".join(raiz.itertext(f"{{{NS}}}xJust")).split())


def ultimas(registros: list[NfeManifestacao], tipo: str) -> list[NfeManifestacao]:
    """As linhas que disputam a vigência com `tipo`, da mais antiga para a mais nova: as conclusivas entre si, e a ciência
    só com ela mesma."""
    grupo = CONCLUSIVAS if tipo in CONCLUSIVAS else {tipo}
    return sorted(
        (item for item in registros if item.tipo_evento in grupo),
        key=lambda item: (item.enviado_em, item.sequencia),
    )


def _da_nota(registros: list[NfeManifestacao]) -> list[NfeManifestacao]:
    """As linhas que respondem pela nota: as conclusivas ou, sem nenhuma, a ciência."""
    return ultimas(registros, TIPO_CONFIRMACAO) or ultimas(registros, TIPO_CIENCIA)


def em_duvida(registros: list[NfeManifestacao]) -> bool:
    """A última manifestação da nota não tem prova: sem resposta, ou em 573."""
    da_nota = _da_nota(registros)
    return bool(da_nota) and da_nota[-1].cstat not in CSTAT_REGISTRADO


def ultima_registrada(registros: list[NfeManifestacao]) -> NfeManifestacao | None:
    """A manifestação com registro que a nota mostra: a última conclusiva ou, sem nenhuma registrada, a última ciência."""
    com_registro = [item for item in registros if item.cstat in CSTAT_REGISTRADO]
    return next(reversed(_da_nota(com_registro)), None)


def _proxima_sequencia(registros: list[NfeManifestacao], tipo: str) -> int:
    sequencia = max((r.sequencia for r in registros if r.tipo_evento == tipo), default=0) + 1
    if sequencia > SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o evento {tipo} ({DESCRICOES[tipo]}) já foi usado {SEQUENCIA_MAXIMA} vezes nesta NF-e, o máximo de "
                "cada tipo (Ajuste SINIEF 07/05, cláusula 15-C, §2º; NT 2020.001 v1.60, H02, rejeição 594); nada foi "
                "enviado"
            ),
        )
    return sequencia


def _ainda_serve(registro: NfeManifestacao, *, autor: str, certificado: CertificadoA1) -> bool:
    """O XML guardado ainda pode ser aceito: mesmo autor, assinado com o certificado de hoje, e nenhuma recusa a ele."""
    if registro.motivo is not None and not registro.motivo.startswith(MARCA):
        return False
    raiz = etree.fromstring(registro.xml_evento.encode("utf-8"), xml_seguro.parser_endurecido())
    inf = f".//{{{NS}}}infEvento/{{{NS}}}"
    if (raiz.findtext(f"{inf}CNPJ") or raiz.findtext(f"{inf}CPF")) != autor:
        return False
    assinante = base64.b64decode(raiz.findtext(f".//{{{NS_ASSINATURA}}}X509Certificate") or "")
    return hashlib.sha256(assinante).hexdigest() == certificado.fingerprint_sha256


async def manifestar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    tipo: str,
    cnpj: str,
    url: str,
    ambiente: str,
    certificado: CertificadoA1,
    transporte: TransporteSOAP,
    ator: str,
    justificativa: str | None = None,
    quando: datetime | None = None,
    nova_sequencia: bool = False,
) -> ResultadoManifestacaoRegistrada:
    """Registra a manifestação e persiste a prova. O que cada repetição faz está na tabela do módulo."""
    if tipo not in DESCRICOES:
        raise ErroManifestacao(f"tipo de evento inválido: {tipo!r}")

    async def retomar_trava() -> None:
        await travar(sessao, tenant_id, chave)

    await retomar_trava()
    gravados = list(
        await sessao.scalars(
            select(NfeManifestacao)
            .where(
                NfeManifestacao.tenant_id == tenant_id,
                NfeManifestacao.chave == chave,
                NfeManifestacao.ambiente == ambiente,
            )
            .execution_options(populate_existing=True)
        )
    )
    rivais = ultimas(gravados, tipo)
    for item in rivais:
        # Com outra na rede não se sabe qual será a mais recente.
        exigir_sem_reserva_vigente(item)
    if nova_sequencia and not any(
        item.tipo_evento == tipo and item.cstat in CSTAT_JA_REGISTRADO for item in rivais
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"registrar_nova_sequencia só vale quando o evento {tipo} ({DESCRICOES[tipo]}) está em 573 (registrado "
                "sem prova) nesta NF-e; nada foi enviado"
            ),
            proxima_acao="repita o pedido sem registrar_nova_sequencia",
        )
    texto = " ".join((justificativa or "").split())
    iguais = [
        item
        for item in rivais
        if item.tipo_evento == tipo and _justificativa(item.xml_evento) == texto
    ]
    igual = iguais[-1] if iguais else None
    if igual is not None and igual.cstat is not None:
        depois = rivais[rivais.index(igual) + 1 :]
        parada = (
            not depois
            if igual.cstat in CSTAT_REGISTRADO
            else not (nova_sequencia or any(item.cstat in CSTAT_REGISTRADO for item in depois))
        )
        if parada:
            await sessao.commit()
            return _resultado(igual, ja_estava=True)

    pendente = igual if igual is not None and igual.cstat is None else None
    momento = quando or datetime.now(UTC)

    def montar(sequencia: int) -> str:
        evento = montar_evento(
            chave=chave,
            cnpj=cnpj,
            tipo=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            justificativa=justificativa,
            dh_evento=dh_emi(momento),
        )
        lote = montar_env_evento((evento,), id_lote=str(int(momento.timestamp())))
        return assinar_env_evento(lote, certificado).decode("utf-8")

    anterior: datetime | None = None
    if pendente is not None:
        # A duplicidade é por chave, tipo e sequência (NT 2020.001 v1.60, 3P15-10): remontado, continua o mesmo evento, e
        # se a tentativa anterior chegou, o autorizador responde 573.
        registro, anterior = pendente, pendente.enviado_em
        if not _ainda_serve(registro, autor=cnpj, certificado=certificado):
            registro.xml_evento = montar(registro.sequencia)
        registro.motivo = None
    else:
        sequencia = _proxima_sequencia(gravados, tipo)
        registro = NfeManifestacao(
            tenant_id=tenant_id,
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            xml_evento=montar(sequencia),
            sequencia_declarada=nova_sequencia,
        )
        sessao.add(registro)
    envelope, sequencia = registro.xml_evento.encode("utf-8"), registro.sequencia
    # Com a trava na mão: a ordem entre as manifestações é a dos envios.
    registro.enviado_em = datetime.now(UTC)
    dono = reservar(registro)
    await sessao.flush()
    registro_id = registro.id
    if nova_sequencia and pendente is None:
        await auditoria.registrar(
            sessao,
            acao="nfe.manifestacao.nova_sequencia_declarada",
            recurso_tipo="nfe",
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado="declarada",
            detalhe={"chave": chave, "tipo_evento": tipo, "sequencia": sequencia},
        )
    await sessao.commit()

    async def enviar() -> tuple[_Desfecho, bytes | None]:
        resposta = await ClienteSefaz(transporte).chamar(
            url=url, xml_fiscal=envelope, servico=servicos_soap.NFE_RECEPCAO_EVENTO
        )
        # Raiz errada não chega aqui: o `ClienteSefaz` só entrega o `retEnvEvento` do serviço e recusa o resto como
        # `ErroTransporte` (resposta inesperada, retentável).
        retorno = interpretar_retorno(resposta.elemento)
        if not retorno.eventos and retorno.cstat_lote not in ("", CSTAT_LOTE_PROCESSADO):
            return _Desfecho(retorno.cstat_lote, retorno.motivo_lote, None), None
        lido = retorno.eventos[0] if len(retorno.eventos) == 1 else {}
        desfecho = _Desfecho(lido.get("cstat") or "", lido.get("motivo"), lido.get("protocolo"))
        if (
            desfecho.cstat
            and not desfecho.registrado
            and desfecho.cstat not in CSTAT_JA_REGISTRADO
            # O leiaute deixa chave, tipo e sequência opcionais: na recusa, os que vierem têm de ser os deste evento.
            and lido.get("chave") in (None, chave)
            and lido.get("tipo_evento") in (None, tipo)
            and (lido.get("sequencia") or str(sequencia)).lstrip("0") == str(sequencia)
            and lido.get("ambiente") == ambiente
        ):
            return desfecho, None
        try:
            exigir_retorno_do_evento(
                resposta.elemento,
                chave=chave,
                tipo=tipo,
                sequencia=sequencia,
                tp_amb=ambiente,
                com_protocolo=desfecho.registrado,
            )
            if desfecho.cstat in CSTAT_JA_REGISTRADO:
                return desfecho, None
            proc = montar_proc(envelope, resposta.elemento)
            validar_proc(proc)
        except (ErroDeCliente, ErroValidacaoNFe) as exc:
            sem_prova = RetornoSemProva(
                detalhe=(
                    "o retorno do autorizador não prova o desfecho desta manifestação (chave, tipo, sequência, "
                    "ambiente, cStat, protocolo ou leiaute), que fica desconhecido. Repita o mesmo pedido"
                ),
                elemento=resposta.elemento,
            )
            sem_prova.extras["pode_ter_sido_processada"] = True
            raise sem_prova from exc
        return desfecho, proc

    try:
        desfecho, proc = await transmitir(
            sessao, registro, retomar_trava=retomar_trava, enviar=enviar, dono=dono
        )
    except RetornoSemProva:
        raise
    except (ErroSefazDefinitivo, ErroCertificado, ErroDeCliente):
        # SOAP Fault recusa o envelope, e A1 que não abre nem conecta: este envio não registrou nada.
        await _desistir(sessao, tenant_id, chave, registro_id, anterior=anterior)
        raise

    recusada = not desfecho.registrado and desfecho.cstat not in CSTAT_JA_REGISTRADO
    with (
        sessao.no_autoflush
    ):  # `transmitir` já soltou a reserva em memória: importa a que está gravada
        reserva = await sessao.scalar(
            select(NfeManifestacao.reservado_ate).where(NfeManifestacao.id == registro_id)
        )
    minha = reserva == dono
    if not minha:
        # Vencida, a reserva passou a outra requisição, que está enviando esta linha: ela não some, nem perde o envio dela.
        registro.reservado_ate = reserva
    async with concluindo(sessao, registro, retomar_trava, dono):
        if desfecho.registrado and proc is not None:
            registro.cstat = desfecho.cstat
            registro.motivo = desfecho.motivo
            registro.protocolo = desfecho.protocolo
            registro.proc_evento = proc.decode("utf-8")
        else:
            if not recusada:
                registro.cstat = desfecho.cstat
                registro.motivo = desfecho.motivo
            elif anterior is not None:
                registro.motivo = f"{desfecho.cstat} {desfecho.motivo or ''}".strip()
            if minha and anterior is not None:
                # Este envio não registrou nada: o que pode ter registrado é o anterior.
                registro.enviado_em = anterior
            elif minha and recusada:
                await sessao.delete(registro)
        await sessao.commit()
    if recusada:
        raise ManifestacaoRecusada(desfecho.cstat, desfecho.motivo)
    if not desfecho.registrado and pendente is not None:
        # A tentativa antiga tinha chegado. Se outra conclusiva foi registrada depois dela, este pedido é um evento novo;
        # se não, a volta devolve a mesma linha, em dúvida.
        return await manifestar(
            sessao,
            tenant_id=tenant_id,
            chave=chave,
            tipo=tipo,
            cnpj=cnpj,
            url=url,
            ambiente=ambiente,
            certificado=certificado,
            transporte=transporte,
            ator=ator,
            justificativa=justificativa,
            quando=quando,
        )
    return _resultado(registro, ja_estava=not desfecho.registrado)


async def _desistir(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    chave: str,
    registro_id: uuid.UUID,
    *,
    anterior: datetime | None,
) -> None:
    """O envio não registrou nada: a intenção nova some e a sequência fica livre; a que já tinha um envio sem resposta volta
    à hora dele. Se outra requisição já retomou a linha, ela não é tocada."""
    await travar(sessao, tenant_id, chave)
    sem_dono = (
        NfeManifestacao.id == registro_id,
        NfeManifestacao.cstat.is_(None),
        NfeManifestacao.reservado_ate.is_(None),
    )
    await sessao.execute(
        delete(NfeManifestacao).where(*sem_dono)
        if anterior is None
        else update(NfeManifestacao).where(*sem_dono).values(enviado_em=anterior)
    )
    await sessao.commit()


def proxima_acao(registro: NfeManifestacao) -> str | None:
    """O que o destinatário pode fazer com um 573: a saída existe, e é decisão dele."""
    if registro.cstat not in CSTAT_JA_REGISTRADO or registro.sequencia == SEQUENCIA_MAXIMA:
        return None
    return (
        "o autorizador já tem este tipo de evento nesta sequência e não devolve a prova. Para registrar outro mesmo assim, "
        "repita o pedido com registrar_nova_sequencia=true: gasta a segunda e última sequência do tipo"
    )


async def manifestacoes_da_chave(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> list[NfeManifestacao]:
    """Histórico da chave, do evento mais recente para o mais antigo. Tentativa sem desfecho não é histórico."""
    resultado = await sessao.execute(
        select(NfeManifestacao)
        .where(
            NfeManifestacao.tenant_id == tenant_id,
            NfeManifestacao.chave == chave,
            NfeManifestacao.cstat.is_not(None),
        )
        .order_by(NfeManifestacao.enviado_em.desc())
    )
    return list(resultado.scalars().all())


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_REGISTRADO",
    "ManifestacaoRecusada",
    "ResultadoManifestacaoRegistrada",
    "em_duvida",
    "manifestacoes_da_chave",
    "manifestar",
    "proxima_acao",
    "ultima_registrada",
    "ultimas",
]
