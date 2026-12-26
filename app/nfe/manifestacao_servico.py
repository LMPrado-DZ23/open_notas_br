"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

`sequencia` é a contagem por (tenant, chave, ambiente, tipo) e vai no `nSeqEvento`: até 2 de cada tipo
(`manifestacao.MAXIMO_POR_TIPO`). O registro segue `app.core.retorno_de_evento`, como os eventos do CT-e.

**Estados da linha.** `cstat` nulo é tentativa **sem resposta**, 135 e 136 são **registro** (NT 2020.001 v1.60, 6.3.9), com o
`procEventoNFe` válido no XSD, e 573 é evento **registrado sem prova**: o retorno não traz o protocolo, e nenhuma consulta o
devolve a quem manifestou. A de situação lista "unicamente" cancelamento, carta de correção e EPEC (MOC 7.0, §5.4.3, p. 83;
NT 2015.002 v1.41), e a distribuição não entrega a manifestação ao destinatário (MOC 7.0, Tabela 5-25). A recusa não é estado:
apaga a intenção nova. Com um envio anterior sem resposta, só a apaga a recusa que o autorizador dá depois de conferir a
duplicidade (`CSTAT_NAO_REGISTRADO`), porque ela prova que aquele envio não registrou nada; qualquer outra mantém a dúvida.

**Ordem.** Entre as conclusivas vale a mais recente (Ajuste SINIEF 07/05, cláusula 15-C, §2º). `enviado_em` é gravado a cada
envio, antes da rede, e guarda o último envio que **pode** ter registrado o evento: a resposta que diz que aquele envio nada
registrou (573 ou recusa) devolve o valor anterior. Só a linha mais recente responde pela nota; sem prova, a nota está em
dúvida.

**O que cada pedido faz**, pela última linha do tipo. A duplicidade no autorizador é por chave, tipo e sequência, e não olha a
justificativa: só a registrada com prova distingue um texto do outro.

| Última linha do tipo | Pedido |
|---|---|
| registrada, de mesmo texto e a mais recente da nota | devolve o registro, nada sai |
| registrada, de outro texto ou com outra conclusiva depois (registrada ou em dúvida) | evento novo, na sequência seguinte (NT 2020.001, item 3.E) |
| sem resposta, de mesmo texto | reenvia na mesma sequência |
| sem resposta, de outro texto | 409: primeiro se resolve a tentativa pendente |
| 573, sem outra registrada depois | devolve a dúvida, nada sai: a sequência seguinte seria o mesmo evento duas vezes |
| 573, com outra registrada depois de todo envio dela | evento novo, na sequência seguinte |

O SOAP Fault é tentativa sem resposta, como a queda: não prova que o evento ficou de fora (regra única do Fault em evento,
`app.core.retorno_de_evento`). A que certamente não saiu (A1 que não abre nem conecta) apaga a intenção que ela criou.

**Prazo.** O das finais é do autorizador (596): o do caput da cláusula 15ª-C não vale nas situações do Anexo II (§1º), que o motor
não reconhece. A ciência nova é recusada aqui depois dos 10 dias (§4º); a tentativa sem resposta é reenviada mesmo depois
deles, porque o reenvio é que diz se ela já estava registrada.

`nova_sequencia` é a saída do 573: o destinatário declara que quer a sequência seguinte sabendo que a anterior pode existir.
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from lxml import etree
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core import auditoria, servicos_soap, xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi, em_brasilia
from app.core.idempotencia import travar
from app.core.rejeicoes import orientacao_de
from app.core.retorno_de_evento import (
    MARCA,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    reservar,
    transmitir,
)
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.nfe.evento import exigir_retorno_do_evento
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_LOTE_PROCESSADO
from app.nfe.manifestacao import (
    CONCLUSIVAS,
    DESCRICOES,
    FONTE_LIMITE,
    FONTE_PRAZO_CIENCIA,
    MAXIMO_POR_TIPO,
    NS,
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    montar_proc,
    ultimo_dia_da_ciencia,
    validar_proc,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

#: A ação de cada classe do catálogo (`app.core.rejeicoes`) nas palavras da manifestação, que não tem `referencia` a trocar.
_ACAO_DA_RECUSA = {
    "CORRIGIR_PEDIDO": (
        "Corrija no pedido o que `causa` aponta e manifeste de novo. Prazo vencido não se corrige: repetir o mesmo pedido "
        "devolve a mesma recusa."
    ),
    "ESPERAR": (
        "O autorizador está paralisado ou limitou o consumo. Aguarde, sem laço, e repita a mesma manifestação."
    ),
}

#: 135: registrado e vinculado à NF-e; 136: registrado, com a vinculação prejudicada (NT 2020.001 v1.60, 6.3.9).
CSTAT_REGISTRADO = frozenset({"135", "136"})
#: Recusas que a NT 2020.001 v1.60 põe depois da duplicidade (573, regra 3P15-10, p. 15): autor que não é o destinatário
#: (575, 2P21-10, p. 15), justificativa (595, H01, p. 15), sequência (594, H02), prazo (596, H03), NF-e cancelada ou denegada
#: (650 e 651, H04 e H05) e ciência depois da conclusiva (655, H06), p. 16. Se o autorizador chegou a elas, não achou evento
#: deste tipo nesta sequência. A ordem é a da NT; a do autorizador real só se confere em homologação.
CSTAT_NAO_REGISTRADO = frozenset({"575", "594", "595", "596", "650", "651", "655"})
NS_ASSINATURA = "http://www.w3.org/2000/09/xmldsig#"


SEM_OUTRA_SEQUENCIA = "não há outra sequência deste tipo nesta NF-e; resta uma manifestação de outro tipo, se for o caso"


class ManifestacaoRecusada(Exception):
    """O autorizador recusou a manifestação; `cstat` e `motivo` vêm do retorno."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"manifestação recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


def orientacao_da_recusa(cstat: str) -> dict[str, Any] | None:
    """Causa, ação e retentabilidade da recusa, iguais na v1 e no `/v2`; `None` para código fora da fonte oficial."""
    orientacao = orientacao_de("55", cstat)
    if orientacao is None:
        return None
    return {**orientacao, "acao": _ACAO_DA_RECUSA.get(orientacao["classe"], orientacao["acao"])}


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
    if sequencia > MAXIMO_POR_TIPO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o evento {tipo} ({DESCRICOES[tipo]}) já foi usado {MAXIMO_POR_TIPO} vezes nesta NF-e, o máximo de "
                f"cada tipo ({FONTE_LIMITE}); nada foi enviado"
            ),
            fonte=FONTE_LIMITE,
            proxima_acao=SEM_OUTRA_SEQUENCIA,
        )
    return sequencia


async def _exigir_prazo_da_ciencia(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, momento: datetime
) -> None:
    """Recusa local da ciência nova depois dos 10 dias (§4º).

    A data da autorização vem do documento recebido pela distribuição. Nota que o tenant não recebeu por ali não a tem,
    e o prazo fica com o autorizador (rejeição 596).
    """
    autorizada_em = await sessao.scalar(
        select(DocumentoRecebido.autorizado_em)
        .where(
            DocumentoRecebido.tenant_id == tenant_id,
            DocumentoRecebido.chave == chave,
            DocumentoRecebido.autorizado_em.is_not(None),
        )
        .limit(1)
    )
    if autorizada_em is None:
        return
    limite = ultimo_dia_da_ciencia(autorizada_em)
    if em_brasilia(momento).date() > limite:
        raise ErroDeCliente(
            CodigoErro.EVENTO_FORA_DO_PRAZO,
            detalhe=(
                f"o prazo de {DESCRICOES[TIPO_CIENCIA]!r} desta NF-e acabou em {limite:%d/%m/%Y}; nada foi enviado"
            ),
            prazo=limite.isoformat(),
            fonte=FONTE_PRAZO_CIENCIA,
            proxima_acao=(
                "registre a manifestação final (confirmação, desconhecimento ou operação não realizada), que não depende "
                "da ciência; o prazo dela é outro, e quem o confere é o autorizador"
            ),
        )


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
    texto = " ".join((justificativa or "").split())
    do_tipo = [item for item in rivais if item.tipo_evento == tipo]
    atual = do_tipo[-1] if do_tipo else None
    pendente: NfeManifestacao | None = None
    indevida = (
        ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"registrar_nova_sequencia só vale quando o evento {tipo} ({DESCRICOES[tipo]}) está em 573 (registrado "
                "sem prova) nesta NF-e; nada foi enviado"
            ),
            proxima_acao="repita o pedido sem registrar_nova_sequencia",
        )
        if nova_sequencia and not any(item.cstat in CSTAT_JA_REGISTRADO for item in do_tipo)
        else None
    )
    if atual is not None:
        mesmo_texto = _justificativa(atual.xml_evento) == texto
        depois = rivais[rivais.index(atual) + 1 :]
        #: Outra conclusiva foi registrada depois de todo envio desta: pedi-la de novo é evento novo.
        substituida = any(item.cstat in CSTAT_REGISTRADO for item in depois)
        ultima_sequencia = atual.sequencia == MAXIMO_POR_TIPO
        if atual.cstat is None:
            if not mesmo_texto:
                raise ErroDeCliente(
                    CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                    detalhe=(
                        f"há uma tentativa do evento {tipo} ({DESCRICOES[tipo]}) sem resposta, com outra justificativa, na "
                        f"sequência {atual.sequencia}: ela pode já estar registrada, e o autorizador não distingue os "
                        "textos. Nada foi enviado"
                    ),
                    proxima_acao=(
                        SEM_OUTRA_SEQUENCIA
                        if substituida and ultima_sequencia
                        else "repita a tentativa pendente com a justificativa original para saber o desfecho dela"
                        + (
                            "; se ela já tiver chegado, como outra conclusiva veio depois, isso gasta a segunda e última "
                            "sequência do tipo"
                            if substituida
                            else ""
                        )
                    ),
                )
            pendente = atual
        elif (
            mesmo_texto and not depois
            if atual.cstat in CSTAT_REGISTRADO
            else not substituida and (ultima_sequencia or not nova_sequencia)
        ):
            if indevida is not None:
                raise indevida
            await sessao.commit()
            return _resultado(atual, ja_estava=True)
    sequencia = pendente.sequencia if pendente is not None else _proxima_sequencia(gravados, tipo)
    if indevida is not None:
        raise indevida

    momento = quando or datetime.now(UTC)

    def montar() -> str:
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
            registro.xml_evento = montar()
        registro.motivo = None
    else:
        registro = NfeManifestacao(
            tenant_id=tenant_id,
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            xml_evento=montar(),
            sequencia_declarada=nova_sequencia,
        )
        if tipo == TIPO_CIENCIA:
            await _exigir_prazo_da_ciencia(
                sessao, tenant_id=tenant_id, chave=chave, momento=momento
            )
        sessao.add(registro)
    envelope = registro.xml_evento.encode("utf-8")
    # Com a trava na mão: a ordem entre as manifestações é a dos envios, mesmo que o relógio recue ou seja o de outro servidor.
    enviado_em = max(
        [datetime.now(UTC), *(item.enviado_em + timedelta(microseconds=1) for item in rivais)]
    )
    registro.enviado_em = enviado_em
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
            sem_prova.extras["proxima_acao"] = "repita o mesmo pedido, com a mesma justificativa"
            raise sem_prova from exc
        return desfecho, proc

    try:
        desfecho, proc = await transmitir(
            sessao, registro, retomar_trava=retomar_trava, enviar=enviar, dono=dono
        )
    except RetornoSemProva:
        raise
    except (ErroCertificado, ErroDeCliente):
        # A1 que não abre nem conecta: este envio não saiu. O SOAP Fault não entra: fica sem resposta, como a queda.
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
            # A hora é a do envio que registrou, e não a de quem retomou a linha depois.
            registro.enviado_em = enviado_em
        else:
            if not recusada:
                registro.cstat = desfecho.cstat
                registro.motivo = desfecho.motivo
            elif anterior is not None:
                registro.motivo = f"{desfecho.cstat} {desfecho.motivo or ''}".strip()
            if minha and recusada and (anterior is None or desfecho.cstat in CSTAT_NAO_REGISTRADO):
                await sessao.delete(registro)
            elif minha and anterior is not None:
                # Este envio não registrou nada: o que pode ter registrado é o anterior.
                registro.enviado_em = anterior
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
    if registro.cstat not in CSTAT_JA_REGISTRADO or registro.sequencia == MAXIMO_POR_TIPO:
        return None
    return (
        "o autorizador já tem este tipo de evento nesta sequência e não devolve a prova. Para registrar outro mesmo assim, "
        "repita o pedido com registrar_nova_sequencia=true: gasta a segunda e última sequência do tipo"
    )


async def manifestacoes_da_chave(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str, *, ambiente: str | None = None
) -> list[NfeManifestacao]:
    """Histórico da chave, do evento mais recente para o mais antigo, de um ambiente ou dos dois. Tentativa sem desfecho não é
    histórico."""
    resultado = await sessao.execute(
        select(NfeManifestacao)
        .where(
            NfeManifestacao.tenant_id == tenant_id,
            NfeManifestacao.chave == chave,
            NfeManifestacao.cstat.is_not(None),
            *(() if ambiente is None else (NfeManifestacao.ambiente == ambiente,)),
        )
        .order_by(NfeManifestacao.enviado_em.desc())
    )
    return list(resultado.scalars().all())


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_NAO_REGISTRADO",
    "CSTAT_REGISTRADO",
    "ManifestacaoRecusada",
    "ResultadoManifestacaoRegistrada",
    "em_duvida",
    "manifestacoes_da_chave",
    "manifestar",
    "orientacao_da_recusa",
    "proxima_acao",
    "ultima_registrada",
    "ultimas",
]
