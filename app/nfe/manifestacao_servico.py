"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

`sequencia` é a contagem por (tenant, chave, tipo) e vai no `nSeqEvento`: até 2 de cada tipo
(`manifestacao.SEQUENCIA_MAXIMA`). O registro segue `app.core.retorno_de_evento`, como os eventos do CT-e:

- **a intenção é gravada antes da rede** (`cstat` nulo) e a trava não fica aberta durante ela. Sem resposta, a linha fica
  pendente, e o mesmo pedido reenvia o **mesmo** XML na mesma sequência;
- registro é 135 ou 136 (NT 2020.001 v1.60, 6.3.9), com o `procEventoNFe` válido no XSD oficial;
- **573**: já há evento deste tipo nesta sequência. O retorno não traz o protocolo, e nenhuma consulta o devolve a quem
  manifestou: a de situação lista "unicamente" cancelamento, carta de correção e EPEC (MOC 7.0, §5.4.3, p. 83; NT 2015.002
  v1.41), e a distribuição não entrega a manifestação ao destinatário (MOC 7.0, Tabela 5-25). A linha fica sem prova, e
  repetir o pedido não envia nada: a sequência seguinte seria o mesmo evento duas vezes;
- **recusa** apaga a intenção nova, mas não resolve a dúvida de uma tentativa anterior sem resposta.

Entre as conclusivas vale a mais recente (Ajuste SINIEF 07/05, cláusula 15-C, §2º). Só a última linha responde pela
manifestação: pendente ou em 573, ela tira a vigência da anterior.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import ErroCertificado
from app.core import servicos_soap, xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.core.retorno_de_evento import (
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
        key=lambda item: (item.created_at, item.sequencia),
    )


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


async def manifestar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    tipo: str,
    cnpj: str,
    url: str,
    ambiente: str,
    certificado,
    transporte: TransporteSOAP,
    justificativa: str | None = None,
    quando: datetime | None = None,
) -> ResultadoManifestacaoRegistrada:
    """Registra a manifestação e persiste a prova. Repetir a que vale, ou a que está em dúvida, não a envia de novo."""
    if tipo not in DESCRICOES:
        raise ErroManifestacao(f"tipo de evento inválido: {tipo!r}")

    async def retomar_trava() -> None:
        await travar(sessao, tenant_id, chave)

    await retomar_trava()
    gravados = list(
        await sessao.scalars(
            select(NfeManifestacao)
            .where(NfeManifestacao.tenant_id == tenant_id, NfeManifestacao.chave == chave)
            .execution_options(populate_existing=True)
        )
    )
    rivais = ultimas([item for item in gravados if item.ambiente == ambiente], tipo)
    for item in rivais:
        # Com outra na rede não se sabe qual será a mais recente.
        exigir_sem_reserva_vigente(item)
    texto = " ".join((justificativa or "").split())

    def igual(item: NfeManifestacao) -> bool:
        return item.tipo_evento == tipo and _justificativa(item.xml_evento) == texto

    iguais = [item for item in rivais if igual(item)]
    #: Outra conclusiva foi registrada depois da última igual a esta: pedir de novo é evento novo (NT 2020.001, 3.E).
    substituida = bool(iguais) and any(
        item.cstat in CSTAT_REGISTRADO for item in rivais[rivais.index(iguais[-1]) + 1 :]
    )
    if iguais and (
        (iguais[-1] is rivais[-1] and iguais[-1].cstat is not None)
        or (iguais[-1].cstat in CSTAT_JA_REGISTRADO and not substituida)
    ):
        await sessao.commit()
        return _resultado(iguais[-1], ja_estava=True)

    pendente = next((item for item in iguais if item.cstat is None), None)
    momento = quando or datetime.now(UTC)
    if pendente is not None:
        # O mesmo XML: se a tentativa anterior chegou, o autorizador responde 573.
        registro = pendente
    else:
        sequencia = _proxima_sequencia(gravados, tipo)
        evento = montar_evento(
            chave=chave,
            cnpj=cnpj,
            tipo=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            justificativa=justificativa,
            dh_evento=dh_emi(momento),
        )
        assinado = assinar_env_evento(
            montar_env_evento((evento,), id_lote=str(int(momento.timestamp()))), certificado
        )
        registro = NfeManifestacao(
            tenant_id=tenant_id,
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            xml_evento=assinado.decode("utf-8"),
            # Com a trava na mão: o `now()` do banco é o do começo da transação, e quem esperou pareceria mais antigo.
            created_at=datetime.now(UTC),
        )
        sessao.add(registro)
    envelope, sequencia = registro.xml_evento.encode("utf-8"), registro.sequencia
    dono = reservar(registro)
    await sessao.commit()
    registro_id = registro.id

    async def enviar() -> tuple[_Desfecho, bytes | None]:
        resposta = await ClienteSefaz(transporte).chamar(
            url=url, xml_fiscal=envelope, servico=servicos_soap.NFE_RECEPCAO_EVENTO
        )
        # Raiz errada não chega aqui: o `ClienteSefaz` só entrega o `retEnvEvento` do serviço e recusa o resto como
        # `ErroTransporte` (resposta inesperada, retentável).
        retorno = interpretar_retorno(resposta.elemento)
        do_tipo = next((item for item in retorno.eventos if item.get("tipo_evento") == tipo), None)
        if do_tipo is None and retorno.cstat_lote != CSTAT_LOTE_PROCESSADO:
            return _Desfecho(retorno.cstat_lote, retorno.motivo_lote, None), None
        lido = do_tipo or {}
        desfecho = _Desfecho(lido.get("cstat") or "", lido.get("motivo"), lido.get("protocolo"))
        if (
            do_tipo is not None
            and not desfecho.registrado
            and desfecho.cstat not in CSTAT_JA_REGISTRADO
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
            if not desfecho.registrado:
                return desfecho, None
            proc = montar_proc(envelope, resposta.elemento)
            validar_proc(proc)
        except (ErroDeCliente, ErroValidacaoNFe) as exc:
            raise RetornoSemProva(
                detalhe=(
                    "o retorno do autorizador não prova esta manifestação (chave, tipo, sequência, ambiente, protocolo "
                    "ou leiaute): o desfecho é desconhecido. Repita o mesmo pedido: nada é registrado em dobro"
                ),
                elemento=resposta.elemento,
            ) from exc
        return desfecho, proc

    try:
        desfecho, proc = await transmitir(
            sessao, registro, retomar_trava=retomar_trava, enviar=enviar, dono=dono
        )
    except RetornoSemProva:
        raise
    except (ErroSefazDefinitivo, ErroCertificado, ErroDeCliente):
        # SOAP Fault recusa o envelope, e A1 que não abre nem conecta: o evento não existe lá.
        if pendente is None:
            await _desistir(sessao, tenant_id, chave, registro_id)
        raise

    recusada = not desfecho.registrado and desfecho.cstat not in CSTAT_JA_REGISTRADO
    async with concluindo(sessao, registro, retomar_trava, dono):
        if not recusada:
            registro.cstat = desfecho.cstat
            registro.motivo = desfecho.motivo
        elif pendente is None:
            await sessao.delete(registro)
        if desfecho.registrado and proc is not None:
            registro.protocolo = desfecho.protocolo
            registro.proc_evento = proc.decode("utf-8")
            # Registrada agora: é a mais recente, mesmo que a primeira tentativa seja antiga.
            registro.created_at = datetime.now(UTC)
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
            justificativa=justificativa,
            quando=quando,
        )
    return _resultado(registro, ja_estava=not desfecho.registrado)


def em_duvida(registros: list[NfeManifestacao]) -> bool:
    """A última manifestação da nota não tem prova: pendente (sem resposta) ou em 573. Sem conclusiva, vale a ciência."""
    da_nota = ultimas(registros, TIPO_CONFIRMACAO) or ultimas(registros, TIPO_CIENCIA)
    return bool(da_nota) and da_nota[-1].cstat not in CSTAT_REGISTRADO


async def _desistir(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str, registro_id: uuid.UUID
) -> None:
    """A intenção nova que não saiu some, e a sequência fica livre. Se outra requisição já a retomou, ela fica."""
    await travar(sessao, tenant_id, chave)
    await sessao.execute(
        delete(NfeManifestacao).where(
            NfeManifestacao.id == registro_id,
            NfeManifestacao.cstat.is_(None),
            NfeManifestacao.reservado_ate.is_(None),
        )
    )
    await sessao.commit()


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
        .order_by(NfeManifestacao.created_at.desc())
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
    "ultimas",
]
