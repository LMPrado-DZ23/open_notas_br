"""Fluxos do BP-e com banco: gerar, transmitir, consultar, registrar eventos e status. Usados pela rota v1 e pelo
`/v2/bpe`.

Ordem da emissão, e por que ela importa:

1. **conferência** do pedido (`app.bpe.pedido.conferir`), sem efeito colateral;
2. **certificado** do emitente (CNPJ-base igual ao do emitente: MOC BP-e 1.00b §3.2 e regra E03, rejeição 213);
3. **número** reservado por identidade, série e ambiente (`app.dfe_servicos.numeracao`), na mesma transação;
4. **gera, assina e valida** no XSD; fora do leiaute é `REGRA_LEIAUTE` e o rollback devolve o número;
5. o documento é **gravado antes do envio** (commit de quem chama): se a conexão cai depois de enviar, o BP-e existe
   aqui, com o XML assinado, e a consulta pela chave resolve o desfecho — reenviar às cegas pode duplicar;
6. **transmite** e, depois da resposta, **relê o documento com trava** (`reler_com_trava`) antes de gravar: uma
   resposta atrasada nunca troca a prova que outra transação gravou nesse meio tempo. Autorizado só com `protBPe`
   desta chave e deste `tpAmb`, `nProt` de 15 dígitos e `bpeProc` válido no XSD; o resto fica sem prova.

**Contingência off-line** (`tpEmis` 2, MOC §12): o bilhete é gerado com `dhCont`, `xJust` e o `sign` no QR Code, e
nasce com a linha de `documentos_contingencia` (prazo até o fim do primeiro dia útil seguinte); a transmissão é a
posterior, com a mesma chave, por `/v1/contingencia/{chave}/transmitir`.

**Eventos** (`registrar_evento`): os tipos são dado (`app.bpe.evento.TIPOS`). Uma trava por (tenant, chave do
BP-e) serializa os pedidos de **todos** os eventos do bilhete, e o estado é conferido no documento relido depois dela;
a intenção (evento assinado, `cstat` nulo) é gravada antes do envio e a trava é retomada para a janela da rede.
Pedido igual (mesmos campos do `detEvento`) de evento de sequência única já registrado devolve o gravado, e um de
outro conteúdo é recusado (409); evento sem desfecho é reenviado com os mesmos bytes gravados, e pedido diferente com
um sem desfecho é recusado (409) em vez de abrir outra sequência ou trocar o XML que pode estar no autorizador.

Produção fica **desligada por padrão**, por tenant e por variante: exige o modelo (`bpe`, `bpe-tm` ou `bpe-ta`)
habilitado pelo operador (`tenants.producao_modelos`) **e** o escopo `producao` na chave de API
(`app.core.transmissao.exigir_producao_habilitada`, ONB-070/074), conferido antes do certificado, do número, da linha
e da rede, na emissão e no evento. A consulta em produção exige o escopo de emissão (`exigir_escopo_de_consulta`).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lxml import etree
from sqlalchemy import inspect as inspecionar
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bpe import MODELO, NS, ErroBPe, consulta, evento, gerador, transmissao, xsd
from app.bpe.autorizacao import CSTAT_AUTORIZADA, ResultadoBPe, interpretar_retorno
from app.bpe.pedido import ContingenciaBPeIn, DocumentoBPeIn, EmitenteBPeIn, Totais
from app.bpe.qrcode import SemFonteOficial
from app.bpe.variante import COMUM, TA, Variante, da_raiz
from app.certificates import service as certificados
from app.contingencia import servico as contingencia_servico
from app.contrato_v2.tipos import lendo_texto
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import (
    Duvida,
    RetornoSemProva,
    concluindo,
    detalhe_do_evento,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    travar_linhas_do_evento,
)
from app.core.retorno_de_evento import transmitir as transmitir_evento
from app.core.transmissao import exigir_producao_habilitada
from app.core.ufs import codigo_de, sigla_de
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.dfe_servicos import numeracao as numeracao_identidade
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from notasbr.cadastros import (
    CnpjAlfanumericoNaoAceito,
    exigir_cnpj_alfa_vigente,
    mesma_raiz,
    raiz_cnpj,
)

logger = logging.getLogger(__name__)

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = "bpe"
SEM_CONFIRMACAO = "SEM_CONF"
#: `mensagem_status` do documento que já foi gravado e ainda não tem desfecho: a emissão está no ar, aguardando o
#: autorizador (o mesmo desenho do CT-e e do MDF-e). Quem repete vê `SEM_CONF`, não uma rejeição que não houve.
EM_VOO = "transmissão em andamento: aguardando o autorizador"
#: SOAP Fault: o autorizador recusou o envelope sem receber o bilhete.
RECUSA_ENVELOPE = "FAULT"
#: Cancelamento registrado com prova (o mesmo rótulo da NF-e, `app.nfe.reconciliacao.foi_cancelada`).
CANCELADA = "CANCELADA"


def foi_substituido(documento: FiscalDocument) -> bool:
    """A consulta deu a situação 102: o bilhete foi autorizado e depois substituído (MOC §4.2); não vale mais
    ("O BP-e foi Substituído - Documento Inválido - Sem Valor Fiscal", §11.3) e não recebe evento (J06, §6)."""
    return documento.codigo_status == consulta.CSTAT_SUBSTITUIDA


def recusa_de_leiaute(exc: ErroBPe) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": exc.regra, "recebido": str(exc)[:500]}],
    )


def sem_fonte(exc: SemFonteOficial) -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.CAPACIDADE_INDISPONIVEL, detalhe=str(exc), capacidade="bpe")


async def url_servico(db: AsyncSession, *, uf: str, ambiente: str, servico: ServicoSefaz) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint {servico} do BP-e para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def certificado_do_emitente(db: AsyncSession, tenant: Tenant, cnpj: str):
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o BP-e precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    do_certificado = getattr(certificado, "cnpj", None)
    if not mesma_raiz(do_certificado, cnpj):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {raiz_cnpj(do_certificado) or 'ausente'} ≠ CNPJ-base do emitente "
                f"{raiz_cnpj(cnpj)} (MOC BP-e 1.00b, regra E03, rejeição 213)"
            ),
        )
    return certificado


def _cnpjs_do_pedido(*partes: object) -> list[str]:
    """Todo valor de campo `CNPJ` do pedido (emitente, componentes, agência, autorizados e cartão), em qualquer nível."""
    achados: list[str] = []

    def varrer(no: object) -> None:
        if isinstance(no, dict):
            for chave, valor in no.items():
                if chave == "CNPJ" and isinstance(valor, str):
                    achados.append(valor)
                else:
                    varrer(valor)
        elif isinstance(no, list):
            for item in no:
                varrer(item)

    for parte in partes:
        varrer(parte.model_dump() if hasattr(parte, "model_dump") else parte)
    return achados


def exigir_cnpjs_vigentes(
    emitente: object,
    documento: object,
    *,
    ambiente: str,
    dh_emissao: datetime,
    variante: Variante = COMUM,
) -> None:
    """CNPJ com letra só a partir da implantação do ambiente (NT Conjunta DF-e 2025.001 v1.00, §1, p. 4, que abrange
    "BPe, BPe TM"): antes disso, 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`, antes do número e do certificado.

    O BP-e TA não está na lista da NT Conjunta e a NT BP-e TA 2025.002 v2.00 (§8.2) só traz o cálculo do dígito, sem
    cronograma: não há data a aplicar, e o TA aceita as letras (o `TCnpj` do pacote as aceita), como a NFAg e a NFGás
    (docs/DECISOES.md).
    """
    if variante is TA:
        return
    for cnpj in _cnpjs_do_pedido(emitente, documento):
        try:
            exigir_cnpj_alfa_vigente(
                cnpj, ambiente=ambiente, quando=dh_emissao.date(), documento=variante.nome
            )
        except CnpjAlfanumericoNaoAceito as exc:
            raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc


async def gerar_documento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    emitente: EmitenteBPeIn,
    documento: DocumentoBPeIn,
    totais: Totais,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    contingencia: ContingenciaBPeIn | None = None,
    numero: int | None = None,
    gerar=gerador.gerar_assinado,
    em_voo: bool = False,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit).

    Em contingência, a linha de `documentos_contingencia` entra na mesma transação.
    """
    tp = tp_amb(ambiente)
    if numero is None:
        numero = await numeracao_identidade.reservar(
            db, tenant.id, modelo=MODELO, cnpj=emitente.CNPJ, serie=serie, ambiente=tp
        )
    identificacao = gerador.Identificacao(
        serie=serie,
        numero=numero,
        cbp=gerador.cbp_aleatorio(),
        ambiente=tp,
        dh_emissao=dh_emissao,
        contingencia=contingencia,
    )
    uf = emitente.enderEmit.UF
    try:
        chave, xml = gerar(
            emitente, documento, identificacao, totais, certificado, cuf=codigo_de(uf)
        )
    except ErroBPe as exc:
        raise recusa_de_leiaute(exc) from exc
    except SemFonteOficial as exc:
        raise sem_fonte(exc) from exc
    gravado = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.BPE,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
        # Gravado antes da rede e já marcado "em voo": a queda do processo deixa `SEM_CONF`, que a consulta resolve.
        codigo_status=SEM_CONFIRMACAO if em_voo else None,
        mensagem_status=EM_VOO if em_voo else None,
    )
    db.add(gravado)
    await db.flush()
    if contingencia is not None:
        contingencia_servico.registrar(
            db,
            documento=gravado,
            modelo=MODELO,
            tp_emis=gerador.TP_EMIS_OFFLINE,
            uf=uf,
            ambiente=tp,
            emitido_em=dh_emissao,
            dh_cont=contingencia.dhCont,
            justificativa=contingencia.xJust,
        )
        await db.flush()
    return gravado


def uf_do_documento(documento: FiscalDocument) -> str:
    """UF do autorizador: a do emitente, pela posição cUF da chave."""
    return sigla_de((documento.chave or "")[:2])


def circuito(uf: str, variante: Variante = COMUM, *, ambiente: AmbienteFiscal | str) -> str:
    return chave_sefaz(uf, variante.slug, ambiente=ambiente, modelo=MODELO)


def _ambiente(documento: FiscalDocument) -> str:
    return tp_amb(AmbienteFiscal(documento.ambiente))


def _autoriza(documento: FiscalDocument, resultado: ResultadoBPe) -> bool:
    return resultado.autoriza(chave=documento.chave or "", tp_amb=_ambiente(documento))


def proc_autorizado(documento: FiscalDocument, resultado: ResultadoBPe) -> str | None:
    """`bpeProc` validado no XSD (o da variante), só com o protocolo **deste** bilhete; o que não monta um
    processado não é prova. No BP-e TA, sem XSD de processado publicado, é o `protBPe`."""
    if not _autoriza(documento, resultado):
        return None
    assert resultado.protocolo_xml is not None  # `autoriza` exige o protBPe
    try:
        return (
            da_raiz(documento.xml_assinado)
            .montar_proc((documento.xml_assinado or "").encode("utf-8"), resultado.protocolo_xml)
            .decode("utf-8")
        )
    except ErroBPe:
        return None


def xml_da_representacao(documento: FiscalDocument) -> bytes:
    """XML que o documento auxiliar lê: o processado; no BP-e TA, que não tem processado publicado, o assinado com o
    `protBPe` ao lado (um contêiner só de leitura, que nunca é gravado nem devolvido)."""
    assinado = documento.xml_assinado or ""
    if da_raiz(assinado) is TA and documento.xml_autorizado:
        entrada = etree.Element("entradaDabpe")
        entrada.append(etree.fromstring(assinado.encode("utf-8"), xsd.parser()))
        entrada.append(etree.fromstring(documento.xml_autorizado.encode("utf-8"), xsd.parser()))
        return etree.tostring(entrada)
    return (documento.xml_autorizado or assinado).encode("utf-8")


async def _reler(db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    atual = await reler_com_trava(db, documento.tenant_id, FiscalDocument.id == documento.id)
    # O documento foi gravado e commitado antes do envio; só a exclusão do tenant o apagaria (CASCADE).
    assert atual is not None
    return atual


async def transmitir(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    circuito: str,
) -> ResultadoBPe:
    """Envia o BP-e gravado e anota o desfecho no documento relido com trava (sem commit).

    Levanta `CircuitoAberto` (nada saiu), `ErroSefazDefinitivo` (SOAP Fault, documento marcado `FAULT`) e
    `ErroTransporte` (sem resposta, documento `SEM_CONF`). Prova já gravada nunca é trocada.
    """
    assinado = (documento.xml_assinado or "").encode("utf-8")

    async def chamada():
        variante = da_raiz(documento.xml_assinado)
        return await transmissao.enviar(
            transporte,
            url=url,
            bpe_assinado=assinado,
            servico=variante.recepcao,
            rotulo=variante.nome,
        )

    try:
        resposta = await executar(
            registro_padrao, circuito, chamada, erros_transitorios=(ErroTransporte,)
        )
    except CircuitoAberto:
        # Nada saiu: o documento volta a ser só gravado (sem o "em voo" que prometia uma resposta).
        atual = await _reler(db, documento)
        if not tem_autorizacao(atual) and atual.mensagem_status == EM_VOO:
            atual.codigo_status = None
            atual.mensagem_status = None
        raise
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        atual = await _reler(db, documento)
        if not tem_autorizacao(atual):
            # O SOAP Fault não prova que o bilhete não foi recebido: sem confirmação, como a queda.
            atual.codigo_status = SEM_CONFIRMACAO
            atual.mensagem_status = str(exc)[:500] or None
        raise
    resultado = interpretar_retorno(resposta.elemento)
    atual = await _reler(db, documento)
    if tem_autorizacao(atual):
        return resultado
    atual.codigo_status = resultado.cstat
    atual.mensagem_status = (resultado.motivo or "")[:500] or None
    proc = proc_autorizado(atual, resultado)
    if proc is not None:
        atual.xml_autorizado = proc
        atual.protocolo = resultado.protocolo
    elif not resultado.cstat:
        # Retorno sem `cStat` não é desfecho: "rejeitado" seria final e liberaria o número de um bilhete que pode
        # ter sido autorizado. Fica sem prova, e a consulta pela chave resolve.
        atual.codigo_status = SEM_CONFIRMACAO
        atual.mensagem_status = "retorno do autorizador sem cStat"
    elif resultado.cstat in CSTAT_AUTORIZADA:
        # Autorização sem protocolo de 15 dígitos, de outra chave ou ambiente, ou com `protBPe` fora do leiaute,
        # não é autorização (A5): o desfecho fica sem prova, e a consulta pela chave resolve.
        atual.codigo_status = SEM_CONFIRMACAO
        atual.mensagem_status = f"autorizador respondeu {resultado.cstat} sem protocolo válido"
    return resultado


async def consultar(
    db: AsyncSession, documento: FiscalDocument, *, transporte: TransporteSOAP, url: str
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    Documento sem desfecho que o autorizador lista como autorizado ganha o `bpeProc`; a situação 101 ("Cancelamento de
    BP-e homologado") ou 102 (substituído) de um bilhete autorizado o marca cancelado ou substituído, só quando a
    resposta traz a prova que combina com o desfecho (`_prova_da_situacao`); evento gravado aqui sem desfecho ganha o
    `procEventoBPe` que a consulta lista. Nada que já tem prova é trocado.
    """
    situacao = await consulta.consultar(
        transporte, url=url, chave=documento.chave or "", tp_amb=_ambiente(documento)
    )
    atual = await _reler(db, documento)
    # O `retConsSitBPe` não repete a chave: a situação só vale com a prova que combina com ela.
    # Os eventos do leiaute são lidos uma vez: a leitura deixa rastro de cada um que fica de fora.
    validos = _eventos_do_leiaute(situacao)
    prova = _prova_da_situacao(atual, situacao, validos)
    if not tem_autorizacao(atual):
        proc = proc_autorizado(atual, situacao.autorizacao)
        if proc is not None:
            atual.xml_autorizado = proc
            atual.protocolo = situacao.autorizacao.protocolo
            atual.codigo_status = situacao.autorizacao.cstat
            atual.mensagem_status = (situacao.autorizacao.motivo or "")[:500] or None
    if prova.cancelado and situacao.cstat == consulta.CSTAT_CANCELADA and tem_autorizacao(atual):
        _marcar_cancelado(atual, situacao.motivo)
    elif (
        prova.substituido
        and situacao.cstat == consulta.CSTAT_SUBSTITUIDA
        and tem_autorizacao(atual)
    ):
        # O `protBPe` gravado acima prova a autorização; a situação diz que ela não vale mais. Cancelado não chega
        # aqui: o autorizador não substitui BP-e cancelado (MOC §5.3, regra F78, rejeição 451).
        atual.codigo_status = consulta.CSTAT_SUBSTITUIDA
        atual.mensagem_status = (situacao.motivo or "")[:500] or None
    await _provas_dos_eventos(db, atual, validos)
    await db.flush()
    return situacao


@dataclass(frozen=True, slots=True)
class ProvaDaSituacao:
    """O que a consulta prova deste bilhete, por desfecho. O `retConsSitBPe` não traz `chBPe` no nível de cima: a chave
    só vem nos grupos que a trazem (`consSitBPeTiposBasico_v1.00.xsd`), o `protBPe` e o `procEventoBPe`."""

    #: Resposta do ambiente do bilhete com o `protBPe` da autorização dele.
    protocolo: bool = False
    #: Resposta do ambiente do bilhete com o `procEventoBPe` do cancelamento dele, vinculado (`_cancelamento_listado`).
    cancelamento: bool = False

    @property
    def cancelado(self) -> bool:
        """101: o protocolo deste bilhete ou o cancelamento dele."""
        return self.protocolo or self.cancelamento

    @property
    def substituido(self) -> bool:
        """102: o protocolo deste bilhete, e nenhum cancelamento dele. O autorizador não substitui bilhete cancelado (MOC
        §5.3, regra F78, rejeição 451): o 102 que lista o cancelamento é contraditório e não muda nada."""
        return self.protocolo and not self.cancelamento


def _prova_da_situacao(
    documento: FiscalDocument,
    situacao: consulta.Situacao,
    validos: list[tuple[consulta.EventoConsultado, etree._Element]],
) -> ProvaDaSituacao:
    ambiente = _ambiente(documento)
    if situacao.ambiente != ambiente:
        return ProvaDaSituacao()
    return ProvaDaSituacao(
        protocolo=_autoriza(documento, situacao.autorizacao),
        cancelamento=any(
            _cancelamento_listado(proc, chave=documento.chave or "", ambiente=ambiente)
            for _item, proc in validos
        ),
    )


def _cancelamento_listado(proc: etree._Element, *, chave: str, ambiente: str) -> bool:
    """O `procEventoBPe` (já validado no XSD) é o cancelamento deste bilhete, homologado e vinculado: no retorno e no
    pedido, a chave, o ambiente e o tipo."""
    retorno = proc.find(f"{{{NS}}}retEventoBPe")
    assert retorno is not None  # obrigatório no procEventoBPe validado
    resultado = evento.interpretar_retorno(retorno)
    tipo = evento.POR_CODIGO.get(resultado.tipo or "")
    return (
        tipo is not None
        and tipo.cancela
        and resultado.cstat == evento.CSTAT_VINCULADO
        and _confere(
            resultado, chave=chave, ambiente=ambiente, codigo=tipo.codigo or "", sequencia=1
        )
        and _pedido_do_bilhete(proc, chave=chave, ambiente=ambiente)
        and proc.findtext(f"{{{NS}}}eventoBPe/{{{NS}}}infEvento/{{{NS}}}tpEvento") == tipo.codigo
    )


def _pedido_do_bilhete(proc: etree._Element, *, chave: str, ambiente: str) -> bool:
    """O `eventoBPe` do `procEventoBPe` fala deste bilhete e deste ambiente."""
    inf = proc.find(f"{{{NS}}}eventoBPe/{{{NS}}}infEvento")
    assert inf is not None  # obrigatório no procEventoBPe validado

    def campo(tag: str) -> str:
        return (inf.findtext(f"{{{NS}}}{tag}") or "").strip()

    return campo("tpAmb") == ambiente and campo("chBPe") == chave


def _confere(
    resultado: evento.ResultadoEvento, *, chave: str, ambiente: str, codigo: str, sequencia: int
) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa `chBPe`, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles é válido no XSD, mas
    não diz de qual BP-e nem de qual evento fala. Num aceite (135, 134, 136 ou 631) sem eles, a tentativa fica
    pendente e o desfecho sai da consulta, que traz o `procEventoBPe` completo; a rejeição é gravada sem eles.
    """
    return not _divergencias(
        resultado, chave=chave, ambiente=ambiente, codigo=codigo, sequencia=sequencia
    )


def _divergencias(
    resultado: evento.ResultadoEvento, *, chave: str, ambiente: str, codigo: str, sequencia: int
) -> list[str]:
    """Os campos do retorno que não batem com o pedido, **só pelo nome**: o valor recebido pode ser de outro bilhete
    (a chave embute o CNPJ de outro emitente) e não vai para a mensagem, nem para a linha, nem para o cliente."""
    return [
        nome
        for nome, bate in (
            ("ambiente", resultado.ambiente == ambiente),
            ("chave", resultado.chave == chave),
            ("tipo", resultado.tipo == codigo),
            ("sequência", resultado.sequencia == str(sequencia)),
        )
        if not bate
    ]


def _so_os_campos(*campos: str) -> etree._Element:
    """O que a linha pendente guarda do retorno que não provou: o nome dos campos que não bateram, nunca o retorno."""
    return etree.Element("semProva", campos=", ".join(campos))


def _pedido_confere(proc: etree._Element, linha: NfeEvento, *, chave: str, ambiente: str) -> bool:
    """O `eventoBPe` do `procEventoBPe` é o pedido **deste** evento: o bilhete e o ambiente (tipo e sequência já
    escolheram a linha, e o retorno os repete: `_confere`) e o mesmo `detEvento` que enviamos. Pedido de outro bilhete,
    de outro ambiente ou com outro conteúdo não prova a linha."""
    return _pedido_do_bilhete(proc, chave=chave, ambiente=ambiente) and detalhe_do_evento(
        proc
    ) == detalhe_do_evento(linha.xml_evento)


def _registrado(linha: NfeEvento) -> bool:
    return linha.proc_evento is not None or linha.cstat == evento.CSTAT_DUPLICADO


async def _provas_dos_eventos(
    db: AsyncSession,
    documento: FiscalDocument,
    validos: list[tuple[consulta.EventoConsultado, etree._Element]],
) -> None:
    """Evento gravado aqui sem `procEventoBPe` ganha o que a consulta lista, se vinculado (135), desta chave e deste
    ambiente, com protocolo de 15 dígitos e válido no XSD (§4.2, `procEventoBPe` 0-N)."""
    linhas = (
        await db.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id, NfeEvento.proc_evento.is_(None)
            )
        )
    ).all()
    ambiente = _ambiente(documento)
    for linha in linhas:
        for item, proc in validos:
            retorno = proc.find(f"{{{NS}}}retEventoBPe")
            assert retorno is not None  # obrigatório no procEventoBPe validado
            resultado = evento.interpretar_retorno(retorno)
            vinculado = resultado.registrado and resultado.cstat == evento.CSTAT_VINCULADO
            if (
                not vinculado
                or not _confere(
                    resultado,
                    chave=documento.chave or "",
                    ambiente=ambiente,
                    codigo=linha.tipo_evento,
                    sequencia=linha.sequencia,
                )
                or not _pedido_confere(proc, linha, chave=documento.chave or "", ambiente=ambiente)
            ):
                continue
            linha.cstat = resultado.cstat
            linha.motivo = resultado.motivo
            linha.protocolo_evento = resultado.protocolo
            linha.proc_evento = item.xml.decode("utf-8")
            tipo = evento.POR_CODIGO.get(linha.tipo_evento)
            if tipo is not None and tipo.cancela:
                _marcar_cancelado(documento, resultado.motivo)
            break


def _eventos_do_leiaute(
    situacao: consulta.Situacao,
) -> list[tuple[consulta.EventoConsultado, etree._Element]]:
    """Os `procEventoBPe` da consulta que são do leiaute (número de sequência e `procEventoBPe_v1.00.xsd`). Os outros
    não derrubam a consulta: são ignorados, com rastro no log (sem o valor recebido: ele pode ser de outro bilhete)."""
    validos: list[tuple[consulta.EventoConsultado, etree._Element]] = []
    for item in situacao.eventos:
        if item.sequencia is None:
            logger.warning("bpe_evento_da_consulta_ignorado", extra={"motivo": "nSeqEvento"})
            continue
        proc = etree.fromstring(item.xml, xsd.parser())
        try:
            xsd.validar(proc, "procEventoBPe_v1.00.xsd")
        except ErroBPe:
            logger.warning(
                "bpe_evento_da_consulta_ignorado", extra={"motivo": "procEventoBPe_v1.00.xsd"}
            )
            continue
        validos.append((item, proc))
    return validos


def _marcar_cancelado(documento: FiscalDocument, motivo: str | None) -> None:
    documento.codigo_status = CANCELADA
    documento.mensagem_status = (motivo or "")[:500] or None
    documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)


async def status_servico(
    transporte: TransporteSOAP, *, url: str, tp_amb: str, uf: str
) -> consulta.Status:
    """`BPeStatusServico` (§4.3), pelo circuito do autorizador da UF."""
    return await executar(
        registro_padrao,
        chave_sefaz(uf, "bpe-status", ambiente=tp_amb, modelo=MODELO),
        lambda: consulta.status(transporte, url=url, tp_amb=tp_amb),
        erros_transitorios=(ErroTransporte,),
    )


# ------------------------------------------------------------------------------------------- eventos


@dataclass(frozen=True, slots=True)
class RegistroEvento:
    registro: NfeEvento
    aceito: bool
    duplicado: bool
    #: O BP-e ficou cancelado: cancelamento 135 ou 631 (o evento é único por bilhete). 134 e 136 registram o
    #: evento sem vinculá-lo a um BP-e autorizado (§6, "Final do Processamento") e não cancelam.
    cancelou: bool
    #: Recusa da repetição de tentativa sem resposta: não diz se a anterior foi registrada, e a linha segue pendente
    #: (`app.core.retorno_de_evento`). `cstat` e `motivo` são os desta recusa, que a linha não grava.
    desfecho_pendente: bool = False
    cstat: str | None = None
    motivo: str | None = None


def tipo_disponivel(nome: str, variante: Variante = COMUM) -> evento.TipoEvento:
    """O tipo do registro, ou a recusa com o motivo (tipo desconhecido, vedado à variante, sem XSD ou sem código)."""
    definicao = evento.POR_TIPO.get(nome)
    if definicao is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"o {variante.nome} não tem o evento {nome!r} do emitente ({variante.fonte_dos_eventos})",
        )
    if nome not in variante.eventos and nome not in variante.pendentes:
        motivo = variante.fonte_da_recusa(nome)
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"o {variante.nome} não aceita o evento {nome!r}: {motivo}",
        )
    if nome in variante.pendentes:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"evento {nome} no {variante.nome} ainda não é transmitido: {variante.pendentes[nome]}",
            capacidade=f"{variante.slug}.evento.{nome}",
        )
    if not definicao.disponivel:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=f"evento {nome} ainda não é transmitido: {definicao.pendencia} ({definicao.fonte})",
            capacidade=f"bpe.evento.{nome}",
        )
    return definicao


def _exigir_vivo(documento: FiscalDocument, definicao: evento.TipoEvento) -> None:
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{definicao.tipo} pede BP-e autorizado e não cancelado",
        )
    if foi_substituido(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o BP-e foi substituído: o autorizador recusa {definicao.tipo} (MOC BP-e 1.00b §6, J06)",
        )


def _cnpj_emitente(documento: FiscalDocument) -> str:
    raiz = etree.fromstring((documento.xml_assinado or "").encode("utf-8"), xsd.parser())
    return raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CNPJ") or ""


def _detalhe(xml_evento: str | None) -> list[evento.Campo]:
    """Campos do `detEvento` gravado, sem `descEvento` e `nProt` (o que o pedido informa)."""
    raiz = etree.fromstring((xml_evento or "").encode("utf-8"), xsd.parser())
    especifico = raiz.find(f".//{{{NS}}}detEvento")
    if especifico is None or not len(especifico):
        # Dado do banco: sem o `detEvento` não há o que comparar, e nenhum pedido é a repetição dele.
        return [("detEvento", "ausente")]
    return evento.campos_gravados(especifico[0])


async def _linhas(db: AsyncSession, documento: FiscalDocument, codigo: str) -> list[NfeEvento]:
    return list(
        (
            await db.scalars(
                select(NfeEvento)
                .where(
                    NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == codigo
                )
                .order_by(NfeEvento.sequencia)
            )
        ).all()
    )


async def _pendentes_do_bilhete(db: AsyncSession, documento: FiscalDocument) -> list[NfeEvento]:
    return list(
        (
            await db.scalars(
                select(NfeEvento).where(
                    NfeEvento.fiscal_document_id == documento.id, NfeEvento.cstat.is_(None)
                )
            )
        ).all()
    )


async def registrar_evento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    definicao: evento.TipoEvento,
    dados: dict[str, Any],
    transporte: TransporteSOAP,
    url: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> RegistroEvento:
    """Registra o evento e grava a prova. Commit próprio (ver o topo do módulo).

    `ao_registrar_intencao` recebe a linha do evento (com `id`) antes do commit que a grava: é o que liga o pedido do
    chamador (`EventoV2`) ao evento na mesma transação, e a repetição depois de uma queda acha o evento gravado."""
    assert definicao.codigo is not None and definicao.campos is not None
    chave = documento.chave or ""
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    # Uma trava por bilhete, não por tipo: o cancelamento e outro evento do mesmo BP-e não correm juntos.
    trava = f"evento:bpe:{chave}"
    await travar(db, tenant.id, trava)
    # O estado é o de agora, relido com trava: o objeto da rota foi lido antes dela.
    documento = await _reler(db, documento)
    await travar_linhas_do_evento(db, documento.id)
    try:
        agora = datetime.now(UTC)
        evento.exigir_vigencia(definicao, tp_amb=_ambiente(documento), momento=agora)
        # Texto em `_cents` só se lê para achar o evento já gravado; o evento novo o recusa, adiante.
        with lendo_texto():
            pedidos = definicao.campos(dados)
            if definicao.conferir is not None:
                definicao.conferir(dados, agora)
    except ErroBPe as exc:
        raise recusa_de_leiaute(exc) from exc
    linhas = await _linhas(db, documento, definicao.codigo)
    registrados = [linha for linha in linhas if _registrado(linha)]
    if definicao.sequencia_maxima == 1 and registrados:
        # Evento único já registrado: só o MESMO pedido é a repetição dele.
        if _detalhe(registrados[0].xml_evento) != pedidos:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=(
                    f"{definicao.tipo} já registrado neste BP-e com outro conteúdo; o evento é único "
                    f"({definicao.fonte})"
                ),
            )
        return RegistroEvento(
            registrados[0], aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    _exigir_vivo(documento, definicao)
    for codigo, regra in definicao.impedido_por:
        if any(_registrado(linha) for linha in await _linhas(db, documento, codigo)):
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=(
                    f"o BP-e tem o evento {codigo} registrado: o autorizador recusa {definicao.tipo} "
                    f"({regra}); nada foi enviado"
                ),
            )
    ambiente = _ambiente(documento)
    pendente = next((linha for linha in linhas if linha.cstat is None), None)
    # Outro evento do mesmo bilhete em voo (reserva vigente): a trava não segura a rede, então a ordem entre eventos do
    # bilhete é esta. O mesmo evento em voo é a repetição, tratada abaixo.
    for outra in await _pendentes_do_bilhete(db, documento):
        if outra is not pendente:
            exigir_sem_reserva_vigente(outra)
    if pendente is not None:
        variante = da_raiz(documento.xml_assinado).slug
        if _detalhe(pendente.xml_evento) != pedidos:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=(
                    f"há {definicao.tipo} sequência {pendente.sequencia} sem desfecho: repita o MESMO pedido "
                    "antes de pedir outro"
                ),
                proxima_acao=(
                    f"consulte o bilhete (POST /v1/{variante}/{chave}/consultar): com o "
                    "BP-e autorizado e sem o evento "
                    "listado, 10 minutos depois do envio, a tentativa é solta e este pedido pode sair"
                ),
            )
        # Tentativa em voo (reserva vigente) responde sem enviar: duas requisições iguais enviam uma vez.
        exigir_sem_reserva_vigente(pendente)
    # Produção depois da repetição, que só devolve o gravado, e antes do certificado, da linha e da rede: o
    # modelo é o da variante do documento (`bpe`, `bpe-tm` ou `bpe-ta`).
    exigir_producao_habilitada(
        tenant, modelo=da_raiz(documento.xml_assinado).slug, ambiente=documento.ambiente
    )
    #: A linha nasce nesta tentativa: se o A1 não abre a conexão, ela some (`transmitir`).
    nova = False
    #: O desfecho da linha recusada que esta tentativa reaproveita; volta se nada sair (`transmitir`).
    recusada: dict[str, Any] | None = None
    if pendente is not None:
        # Reenviado igual: os bytes da tentativa que pode ter chegado ao autorizador (um 631 fala dela).
        registro, sequencia = pendente, pendente.sequencia
        assinado = (pendente.xml_evento or "").encode("utf-8")
    else:
        try:
            definicao.campos(dados)
        except ErroBPe as exc:
            raise recusa_de_leiaute(exc) from exc
        sequencia = max((linha.sequencia for linha in registrados), default=0) + 1
        if sequencia > definicao.sequencia_maxima:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"{definicao.tipo} chegou à sequência máxima {definicao.sequencia_maxima} ({definicao.fonte})",
            )
        registro = next(
            (linha for linha in linhas if linha.sequencia == sequencia), None
        ) or NfeEvento(
            tenant_id=tenant.id,
            fiscal_document_id=documento.id,
            tipo_evento=definicao.codigo,
            sequencia=sequencia,
        )
        nova = inspecionar(registro).transient
        if not nova:
            recusada = foto_do_desfecho(registro)
        cnpj = _cnpj_emitente(documento)
        certificado = await certificado_do_emitente(db, tenant, cnpj)
        assinado = evento.assinar(
            evento.montar(
                definicao,
                chave=chave,
                cnpj=cnpj,
                protocolo=documento.protocolo or "",
                dados=dados,
                tp_amb=ambiente,
                momento=datetime.now(UTC),
                sequencia=sequencia,
            ),
            certificado,
        )
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
        db.add(registro)
    # Intenção gravada e tentativa reservada (`reservado_ate`); o commit solta a trava e ela NÃO é retomada antes do
    # envio: nada fica travado durante a rede. A trava volta depois da resposta, com a linha relida.
    dono = reservar(registro)
    if ao_registrar_intencao is not None:
        await db.flush()
        ao_registrar_intencao(registro)
    await db.commit()

    cod_evento: str = definicao.codigo

    async def enviar() -> tuple[evento.ResultadoEvento, bytes | None]:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf_do_documento(documento), "bpe-evento", ambiente=ambiente, modelo=MODELO),
            lambda: evento.enviar(transporte, url=url, evento_assinado=assinado),
            erros_transitorios=(ErroTransporte,),
        )
        resultado = evento.interpretar_retorno(resposta.elemento)
        return resultado, _prova_do_retorno(
            resultado,
            resposta.elemento,
            assinado=assinado,
            chave=chave,
            ambiente=ambiente,
            codigo=cod_evento,
            sequencia=sequencia,
        )

    def retomar_trava():
        # `tenant_id` capturado antes: depois de um rollback o objeto `tenant` expira e não se lê sem E/S.
        return travar(db, tenant_id, trava)

    # O reenvio da tentativa sem resposta pode estar registrado; outra que tome a reserva na rede também liga.
    duvida = Duvida(pendente is not None and pode_estar_registrado(pendente))
    resultado, proc = await transmitir_evento(
        db,
        registro,
        retomar_trava=retomar_trava,
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    async with concluindo(db, registro, retomar_trava, dono):
        # A trava voltou e a linha foi relida: o desfecho que outra transação gravou nunca é sobrescrito. O
        # documento é relido agora, com trava, antes de marcar o cancelamento.
        atual = await _reler(db, documento)
        aceito = proc is not None
        # A recusa do reenvio da tentativa sem resposta fala só dele: a linha segue pendente, com o XML que tinha.
        em_duvida = duvida.existe and not aceito
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo if aceito else None
            registro.proc_evento = proc.decode("utf-8") if proc is not None else None
        # Aceite sem prova já levantou `RetornoSemProva` acima: aqui 135 sempre tem `procEventoBPe`.
        cancelou = definicao.cancela and resultado.cstat == evento.CSTAT_VINCULADO
        if cancelou:
            _marcar_cancelado(atual, resultado.motivo)
        await auditoria.registrar(
            db,
            acao="bpe.evento",
            recurso_tipo=SLUG,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={"chave": chave, "tipo_evento": definicao.codigo, "aceito": aceito},
        )
        await db.commit()
    return RegistroEvento(
        registro,
        aceito=aceito,
        duplicado=False,
        cancelou=cancelou,
        desfecho_pendente=em_duvida,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
    )


async def evento_ja_desfechado(
    db: AsyncSession, evento_id: uuid.UUID, documento: FiscalDocument, definicao: evento.TipoEvento
) -> RegistroEvento | None:
    """O evento que a intenção do chamador já ligou, se o desfecho dele está gravado (o processo caiu depois do
    commit do serviço e antes de o chamador gravar o dele): repetir o pedido não registra outro evento. `None` se não
    há linha ou ela ainda está sem desfecho (a repetição reenvia a mesma intenção)."""
    linha = await db.get(NfeEvento, evento_id)
    if linha is None or linha.cstat is None:
        return None
    return RegistroEvento(
        linha,
        aceito=linha.proc_evento is not None,
        duplicado=False,
        cancelou=definicao.cancela
        and linha.cstat == evento.CSTAT_VINCULADO
        and documento.cancelado_em is not None,
    )


def _prova_do_retorno(
    resultado: evento.ResultadoEvento,
    elemento: etree._Element,
    *,
    assinado: bytes,
    chave: str,
    ambiente: str,
    codigo: str,
    sequencia: int,
) -> bytes | None:
    """O `procEventoBPe` deste evento, ou `None` na rejeição. Aceite sem a prova (duplicidade 631, 134/135/136 sem
    protocolo de 15 dígitos, retorno de outra chave, tipo, sequência ou ambiente, ou fora do XSD) **não é aceite**:
    levanta `RetornoSemProva`, a tentativa fica pendente com o retorno bruto e a consulta (que traz o
    `procEventoBPe`) resolve."""
    if resultado.cstat == evento.CSTAT_DUPLICADO:
        raise RetornoSemProva(
            detalhe=(
                "o autorizador acusou duplicidade (631) sem procEventoBPe: não é aceite; consulte a chave, que traz "
                "a prova do evento, ou repita o mesmo pedido"
            ),
            elemento=_so_os_campos("cStat"),
        )
    if resultado.cstat not in evento.CSTAT_REGISTRADO:
        return None
    nao_bateram = [
        *([] if resultado.registrado else ["protocolo"]),
        *_divergencias(
            resultado, chave=chave, ambiente=ambiente, codigo=codigo, sequencia=sequencia
        ),
    ]
    if nao_bateram:
        raise RetornoSemProva(
            detalhe=(
                f"o retorno não prova este evento (não bateu: {', '.join(nao_bateram)}); o desfecho não foi "
                "gravado. Repita o mesmo pedido"
            ),
            elemento=_so_os_campos(*nao_bateram),
        )
    try:
        return evento.montar_proc(assinado, elemento)
    except ErroBPe as exc:
        raise RetornoSemProva(
            detalhe="o retorno não forma um procEventoBPe válido no XSD; o desfecho não foi gravado. Repita o mesmo pedido",
            elemento=_so_os_campos("procEventoBPe"),
        ) from exc


__all__ = [
    "CANCELADA",
    "RECUSA_ENVELOPE",
    "SEM_CONFIRMACAO",
    "SLUG",
    "RegistroEvento",
    "certificado_do_emitente",
    "circuito",
    "consultar",
    "foi_substituido",
    "gerar_documento",
    "proc_autorizado",
    "recusa_de_leiaute",
    "registrar_evento",
    "sem_fonte",
    "status_servico",
    "tipo_disponivel",
    "transmitir",
    "uf_do_documento",
    "url_servico",
]
