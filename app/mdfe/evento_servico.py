"""Registro de eventos do MDF-e: cancelamento, encerramento, inclusão de condutor e de DF-e.

Mesmo desenho do serviço de eventos do CT-e, com o que o MOC do MDF-e muda. Regras, e por quê:

1. **o MDF-e tem de existir, estar autorizado e não estar cancelado no tenant** — a consulta é sempre por
   `tenant_id` + `chave` + tipo de documento. "Autorizado" é o que este repositório grava para documento
   autorizado: protocolo presente e `codigo_status` `100`/`150` (emissão) ou `AUTORIZADA` (reconciliação);
2. **protocolo, CNPJ e ambiente vêm do documento gravado**, não do corpo da requisição;
3. **a intenção é gravada antes do envio** (linha com o XML assinado e `cstat` nulo, com commit). Se o
   autorizador não responder, o que foi tentado continua registrado com desfecho desconhecido — é isso que
   permite interpretar um 631 depois, em vez de aceitar às cegas;
4. **assina e valida nos XSD antes de enviar**;
5. **135, 134 e 136 registram**, e o retorno é conferido com o que foi enviado (ambiente, chave, tipo e
   sequência — só os campos que vierem, porque o schema do retorno os deixa opcionais);
6. **evento e auditoria vão no mesmo commit**: sem trilha não há aceite gravado;
7. **cancelamento marca `cancelado_em` e encerramento marca `encerrado_em`**, mas só com aceite — marcar antes
   seria mentir no banco. No cancelamento, o aceite por 631 não basta: falta o evento que cita o protocolo desta autorização;
8. **MDF-e encerrado não recebe evento novo, e a recusa é aqui, sem chamar o autorizador**: o MOC MDF-e 3.00b
   rejeita com 609 ("MDFe já está encerrado na base de dados") o cancelamento (§6.1.1, regra K06), a inclusão de
   condutor (§6.3.1, K04) e a inclusão de DF-e (§6.4.1, K04). O próprio encerramento já aceito é devolvido como
   está (regra de sequência única abaixo), sem reenvio — que daria a mesma 609 (§6.2.1, K09).

## Sequência

Cancelamento e encerramento usam sempre `nSeqEvento = 1`: o MOC limita os dois a um evento por MDF-e (itens
6.1.1 e 6.2.1, regra K01, rejeição 636). Já aceito, o evento é devolvido sem nova chamada.

Inclusão de condutor e de DF-e numeram em sequência. Cada sequência nossa está num de quatro estados:
registrada (135/134/136), duplicada (631), recusada (outro `cStat`) ou **pendente** (`cstat` nulo: foi
enviada e não sabemos o desfecho). A escolha da sequência de um pedido novo:

- se há tentativa **pendente com o mesmo `detEvento`**, o pedido é a repetição dela e sai na mesma sequência;
- senão, sai na sequência seguinte à maior já **registrada, duplicada ou pendente**. Rejeição não consome
  sequência (a linha recusada é reaproveitada). Sequência pendente de **outro** conteúdo é pulada: disputá-la
  é o que produziria um 631 impossível de interpretar. Pular pode deixar um número sem uso no autorizador, e
  o MOC não proíbe: a duplicidade é conferida por `cOrgao + tpEvento + chMDFe + nSeqEvento` (5.1.5, J08) e a
  regra específica só limita o valor máximo (6.3.1 e 6.4.1, K01) — não há validação de continuidade.

## O que um 631 (duplicidade) significa

O 631 diz que **existe** um evento naquela sequência; não diz qual, nem devolve protocolo. Por isso:

- **cancelamento e encerramento**: o evento é único por MDF-e, então "já existe" responde ao pedido. Vale
  como aceite, sem protocolo e sem `procEventoMDFe` (`comprovado = false`). O MDF-e só é dado por cancelado quando a
  consulta da chave lista o evento com o protocolo desta autorização. O XML guardado é o da tentativa
  pendente, se havia uma; senão, o enviado agora;
- **inclusão de condutor e de DF-e**: só é aceite quando o pedido repete uma tentativa pendente nossa de
  mesmo `detEvento` — aí o que está no autorizador só pode ser o que enviamos antes. Sem tentativa pendente
  nossa, o evento de lá veio de outra origem: a resposta é 409 `EVENTO_SEQUENCIA_EM_USO`, a linha fica como
  duplicada (sequência ocupada, sem XML, **não** aceita) e o próximo pedido sai na sequência seguinte.

Uma trava por (tenant, chave, tipo) serializa pedidos simultâneos. O commit da intenção solta a trava, que é
retomada antes do envio; se nesse intervalo outra requisição resolveu a mesma linha, esta desiste com 409
`IDEMPOTENCIA_EM_ANDAMENTO` em vez de enviar por cima.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contrato_v2.simulador_transporte import URL_SIMULADOR
from app.core import auditoria, xml_seguro
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import (
    Duvida,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    sem_os_de_outra_origem,
    transmitir,
    travar_linhas_do_evento,
)
from app.core.transmissao import MODELO_MDFE as SLUG_MDFE
from app.core.transmissao import exigir_producao_habilitada
from app.core.ufs import sigla_de
from app.db.models.documento_recebido import EventoRecebido
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import ErroMDFe
from app.mdfe import evento as construtor
from app.mdfe.autorizacao import CSTAT_AUTORIZADA
from app.mdfe.evento import AlteracaoPagamento, ErroEventoMDFe, PagamentoOperacao, Pedido
from app.mdfe.evento_retorno import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    ErroRetornoEventoMDFe,
    ResultadoEventoMDFe,
    interpretar_retorno,
    montar_proc,
    validar_proc,
)
from app.mdfe.rodoviario import conferir_pagamento
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
)
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

MODELO_MDFE = "58"
TIPO_DOCUMENTO = "mdfe"
#: `cStat` de linha gravada que ocupa a sequência no autorizador: registrada ou acusada como duplicada.
CSTAT_OCUPA_SEQUENCIA = CSTAT_REGISTRADO | CSTAT_DUPLICADO
#: O que este repositório grava em `codigo_status` de MDF-e autorizado: o `cStat` da emissão
#: (`app.mdfe.autorizacao`) ou o rótulo da reconciliação (`app.transportes.reconciliacao`).
STATUS_AUTORIZADO = frozenset(CSTAT_AUTORIZADA) | {"AUTORIZADA"}
#: Eventos que o MOC limita a um por MDF-e (`nSeqEvento` permitido = 1).
SEQUENCIA_UNICA = frozenset(
    {
        construtor.TIPO_CANCELAMENTO,
        construtor.TIPO_ENCERRAMENTO,
        construtor.TIPO_PAGAMENTO_OPERACAO,
    }
)
#: Séries em que o pedido igual ao último registrado devolve o gravado (alteração do pagamento: o mesmo `infPag`
#: não é um evento novo). Condutor e DF-e seguem como antes: repetir é incluir de novo.
REPETICAO_DEVOLVE_O_GRAVADO = frozenset({construtor.TIPO_ALTERACAO_PAGAMENTO})
#: Evento de sequência única cujo segundo pedido só devolve o gravado se pedir a MESMA coisa: com pagamento
#: diferente, o 110116 já registrado não pode ser dado como o que o cliente pediu.
COMPARA_O_CONTEUDO = frozenset({construtor.TIPO_PAGAMENTO_OPERACAO})
NS = {"mdfe": construtor.NS_MDFE}
#: `tpProp` do TAC agregado (`rodo/veicTracao/prop/tpProp`).
TAC_AGREGADO = "0"


@dataclass(frozen=True, slots=True)
class EventoRegistrado:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    #: Há `procEventoMDFe` gravado (evento + retorno de registro). Aceite por 631 não tem.
    comprovado: bool
    #: Recusa da repetição de tentativa sem resposta: não diz se a anterior foi registrada, e a linha segue pendente.
    desfecho_pendente: bool = False


async def url_evento(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_MDFE,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.MDFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de evento de MDF-e para {uf} no ambiente {ambiente.value}",
        )
    return url


async def _documento_com_protocolo(db: AsyncSession, *, tenant_id, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TIPO_DOCUMENTO,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"MDF-e {chave} não encontrado para este tenant",
        )
    if not documento.protocolo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o MDF-e não tem protocolo de autorização gravado: não há sobre o que registrar evento",
        )
    return documento


def _exigir_autorizado_e_vivo(documento: FiscalDocument) -> None:
    """Recusa evento em MDF-e cancelado, encerrado ou cujo status gravado não é de autorização."""
    if documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o MDF-e está cancelado: não recebe novos eventos",
        )
    if documento.encerrado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o MDF-e está encerrado: o autorizador recusa cancelamento e inclusões com 609 "
                "(MOC MDF-e 3.00b §6.1.1 K06, §6.3.1 K04 e §6.4.1 K04); nada foi enviado"
            ),
            proxima_acao="emita um novo MDF-e para a nova viagem; o encerrado não muda mais",
        )
    if documento.codigo_status not in STATUS_AUTORIZADO:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o MDF-e não está autorizado (status gravado: {documento.codigo_status or 'nenhum'}): "
                "não recebe eventos"
            ),
            proxima_acao="consulte a situação do MDF-e antes de registrar eventos",
        )


def _raiz_do_documento(documento: FiscalDocument) -> etree._Element:
    """Raiz do XML assinado gravado; vazio, nulo ou ilegível é erro do catálogo, não 500."""
    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o MDF-e gravado não tem XML assinado: não é possível identificar o emitente",
        )
    try:
        return xml_seguro.ler_xml_externo(documento.xml_assinado.encode("utf-8"))
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd) as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"o XML assinado gravado do MDF-e não é legível ({exc}): "
                "não é possível identificar o emitente"
            ),
        ) from exc


def _exigir_regras_do_pagamento(
    documento: FiscalDocument, pedido: PagamentoOperacao | AlteracaoPagamento
) -> None:
    """Regras do pagamento no MOC MDF-e 3.00b: §6.5.1 (110116: 722, 723 e K07 a K16) e §6.7.1 (110118: 749 e K05 a K13)."""
    raiz = _raiz_do_documento(documento)
    operacao = isinstance(pedido, PagamentoOperacao)
    rejeicao, regra = ("722", "§6.5.1 K05") if operacao else ("749", "§6.7.1 K04")
    evento = "pagamento da operação" if operacao else "alteração do pagamento do serviço"
    if not raiz.xpath("//mdfe:infModal/mdfe:rodo", namespaces=NS):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"rejeição {rejeicao}: o MDF-e deve ser do modal rodoviário para o evento de {evento} "
                f"(MOC MDF-e 3.00b {regra}); nada foi enviado"
            ),
        )
    if operacao:
        tipos = raiz.xpath(
            "//mdfe:rodo/mdfe:veicTracao/mdfe:prop/mdfe:tpProp/text()", namespaces=NS
        )
        if tipos != [TAC_AGREGADO]:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=(
                    "rejeição 723: o proprietário do veículo de tração do MDF-e deve ser do tipo TAC agregado "
                    "(tpProp 0) para o evento de pagamento da operação (MOC MDF-e 3.00b §6.5.1 K06); nada "
                    "foi enviado"
                ),
            )
    emissao = (raiz.xpath("//mdfe:ide/mdfe:dhEmi/text()", namespaces=NS) or [""])[0][:10]
    pagamentos = pedido.pagamentos if isinstance(pedido, PagamentoOperacao) else (pedido.pagamento,)
    try:
        for pagamento in pagamentos:
            conferir_pagamento(pagamento, data_emissao=date.fromisoformat(emissao))
    except (ErroMDFe, ValueError) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


def _cnpj_do_documento(documento: FiscalDocument) -> str:
    """CNPJ do emitente, tirado do XML assinado do próprio MDF-e.

    O evento tem de sair em nome de quem emitiu, e a linha do documento não guarda o CNPJ (ele está no XML).
    Emitente pessoa física (`emit/CPF`, séries 920-969) não é gerado por este motor e não é atendido aqui.
    """
    raiz = _raiz_do_documento(documento)
    valores = raiz.xpath("//mdfe:emit/mdfe:CNPJ/text()", namespaces=NS)
    if not valores:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="MDF-e sem CNPJ do emitente no XML")
    return valores[0].strip()


def _exigir_certificado_do_emitente(certificado, cnpj_emitente: str) -> None:
    """MOC 6.1 a 6.4: o evento é assinado com certificado do **CNPJ base** do emissor do MDF-e."""
    do_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    if not mesma_raiz(do_certificado, cnpj_emitente):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ base do emitente do MDF-e: "
                f"certificado {do_certificado or 'sem CNPJ'}, emitente {cnpj_emitente}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )


def confere_com_o_enviado(
    resultado: ResultadoEventoMDFe, *, ambiente: str, chave: str, tipo: str, sequencia: int
) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa `chMDFe`, `tpEvento` e `nSeqEvento` opcionais: o retorno sem eles é válido no XSD, mas não
    diz de qual documento nem de qual evento fala, e não prova o registro. Faltando ou divergindo um deles num
    retorno de aceite, a tentativa fica pendente (o mesmo desfecho da queda de rede) e quem fecha é a consulta
    ou a repetição. Retorno de rejeição não passa por aqui: pode vir sem os campos e continua rejeição.
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo_evento == tipo
        and resultado.sequencia == str(sequencia)
    )


def resposta_do_evento(
    evento: NfeEvento | EventoRecebido, *, chave: str, aceito: bool, duplicado: bool
) -> EventoRegistrado:
    return EventoRegistrado(
        chave=chave,
        tipo_evento=evento.tipo_evento,
        sequencia=evento.sequencia,
        cstat=evento.cstat or "",
        motivo=evento.motivo,
        protocolo=evento.protocolo_evento,
        aceito=aceito,
        duplicado=duplicado,
        comprovado=evento.proc_evento is not None,
    )


def repete(pendente: NfeEvento | EventoRecebido, detalhe: bytes) -> bool:
    """A tentativa pendente pedia a mesma coisa que o pedido atual?"""
    return construtor.detalhe_canonico(pendente.xml_evento or "") == detalhe


def _montar_evento(
    pedido: Pedido, documento: FiscalDocument, *, chave: str, cnpj: str, n_seq: int
) -> bytes:
    try:
        return construtor.montar(
            pedido,
            chave=chave,
            cnpj=cnpj,
            protocolo=documento.protocolo or "",
            n_seq=n_seq,
            ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        )
    except ErroEventoMDFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


def _exigir_mesmo_conteudo(
    pedido: Pedido, documento: FiscalDocument, *, chave: str, gravado: NfeEvento, pagamento: bool
) -> None:
    """O pedido repetido de sequência única tem de ser igual ao registrado; senão, recusa (nada é enviado)."""
    igual = construtor.detalhe_canonico(
        _montar_evento(pedido, documento, chave=chave, cnpj=_cnpj_do_documento(documento), n_seq=1)
    )
    if repete(gravado, igual):
        return
    raise ErroDeCliente(
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        detalhe=(
            "este MDF-e já tem o pagamento da operação (110116) registrado, com outro conteúdo, e o evento "
            "aceita uma só vez (nSeqEvento 1, rejeição 636). Para mudar o pagamento use a alteração do "
            "pagamento do serviço (110118, POST /v1/transportes/mdfe/{chave}/alteracao-pagamento); nada "
            "foi enviado"
        ),
    )


async def enviar_e_ler(
    transporte: TransporteSOAP,
    *,
    uf: str,
    url: str,
    assinado: bytes,
    ambiente: str,
    chave: str,
    tipo: str,
    sequencia: int,
    simulado: bool = False,
) -> tuple[ResultadoEventoMDFe, bytes | None]:
    """Envia o evento e devolve o desfecho com a prova (`procEventoMDFe` no XSD) só se o retorno bater."""

    async def chamada() -> RespostaSefaz:
        return await construtor.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=assinado
        )

    try:
        resposta = await executar(
            registro_padrao,
            "simulador:mdfe-evento"
            if simulado
            else chave_sefaz(uf, "mdfe-evento", ambiente=ambiente, modelo="58"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o evento ficou de fora; ele fica sem desfecho até a consulta.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o autorizador não respondeu ou respondeu SOAP Fault; a tentativa ficou gravada com desfecho "
                "desconhecido. Repita o MESMO pedido para conferir o desfecho"
            ),
            pode_ter_sido_processada=True,
        ) from exc

    try:
        resultado = interpretar_retorno(resposta.elemento)
    except ErroRetornoEventoMDFe as exc:
        raise RetornoSemProva(
            detalhe=f"resposta do autorizador ilegível ({exc}); o desfecho do evento é desconhecido",
            elemento=resposta.elemento,
        ) from exc
    if resultado.aceito and not confere_com_o_enviado(
        resultado, ambiente=ambiente, chave=chave, tipo=tipo, sequencia=sequencia
    ):
        raise RetornoSemProva(
            detalhe=(
                f"o autorizador respondeu {resultado.cstat}, mas o retorno não corresponde ao evento "
                "enviado (ambiente, chave, tipo e sequência têm de vir e bater): o desfecho não será "
                "gravado como aceite, o retorno fica guardado na tentativa pendente"
            ),
            elemento=resposta.elemento,
        )
    proc: bytes | None = None
    if resultado.registrado:
        proc = montar_proc(assinado, resposta.elemento)
        try:
            validar_proc(proc)
        except ErroRetornoEventoMDFe as exc:
            raise RetornoSemProva(
                detalhe=(
                    f"o autorizador respondeu {resultado.cstat}, mas o procEventoMDFe não passa no XSD "
                    f"({exc}): sem prova, o desfecho não será gravado como aceite; o retorno fica "
                    "guardado na tentativa pendente"
                ),
                elemento=resposta.elemento,
            ) from exc
    return resultado, proc


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ao_reservar: Callable[[NfeEvento], None] | None = None,
    simulado: bool = False,
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoMDFe`).

    `ao_reservar` recebe a linha da intenção na transação que a confirma, antes da rede. `simulado` (ambiente
    `simulacao` do v2) troca o endereço e o circuito, e mais nada.
    """
    tipo = construtor.TIPO_DO_PEDIDO[type(pedido)]
    unico = tipo in SEQUENCIA_UNICA
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    documento = await _documento_com_protocolo(db, tenant_id=tenant_id, chave=chave)
    documento_id = documento.id

    trava = f"evento:{TIPO_DOCUMENTO}:{chave}:{tipo}"
    await travar(db, tenant_id, trava)

    anteriores = list(
        (
            await db.execute(
                select(NfeEvento)
                .where(NfeEvento.fiscal_document_id == documento_id, NfeEvento.tipo_evento == tipo)
                .order_by(NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )
    ocupadas = [item for item in anteriores if item.cstat in CSTAT_OCUPA_SEQUENCIA]
    if unico and ocupadas:
        if tipo in COMPARA_O_CONTEUDO:
            _exigir_mesmo_conteudo(
                pedido, documento, chave=chave, gravado=ocupadas[-1], pagamento=True
            )
        # Já existe: devolve o que está gravado. Reenviar só renderia 631 ou a rejeição de "já cancelado".
        return resposta_do_evento(ocupadas[-1], chave=chave, aceito=True, duplicado=True)
    if tipo in REPETICAO_DEVOLVE_O_GRAVADO:
        # Série em que o mesmo pedido repetido não é evento novo: igual ao último registrado, devolve o gravado.
        # O 631 de tentativa nossa conta (está no autorizador, sem a prova); o de outra origem fica sem XML.
        registradas = [
            item
            for item in await sem_os_de_outra_origem(db, ocupadas, chave=chave)
            if item.cstat in CSTAT_REGISTRADO or item.xml_evento
        ]
        if registradas:
            igual = construtor.detalhe_canonico(
                _montar_evento(
                    pedido, documento, chave=chave, cnpj=_cnpj_do_documento(documento), n_seq=1
                )
            )
            if repete(registradas[-1], igual):
                return resposta_do_evento(registradas[-1], chave=chave, aceito=True, duplicado=True)
    # Produção (E9) depois da repetição, que só devolve o gravado, e antes do certificado e da rede.
    exigir_producao_habilitada(tenant, modelo=SLUG_MDFE, ambiente=documento.ambiente)
    _exigir_autorizado_e_vivo(documento)
    if isinstance(pedido, PagamentoOperacao | AlteracaoPagamento):
        _exigir_regras_do_pagamento(documento, pedido)

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    cnpj = _cnpj_do_documento(documento)
    _exigir_certificado_do_emitente(certificado, cnpj)

    # Fonte única do mapeamento: valor fora do domínio é erro, nunca homologação por omissão.
    ambiente = AmbienteFiscal(documento.ambiente)
    tp_amb_evento = tp_amb(ambiente)

    def montar(n_seq: int) -> bytes:
        return _montar_evento(pedido, documento, chave=chave, cnpj=cnpj, n_seq=n_seq)

    # O detalhe não depende da sequência: serve para reconhecer a repetição de uma tentativa pendente.
    detalhe = construtor.detalhe_canonico(montar(1))
    pendentes = [item for item in anteriores if item.cstat is None]
    if unico:
        sequencia = 1
    else:
        repetida = next((item for item in pendentes if repete(item, detalhe)), None)
        if repetida is not None:
            sequencia = repetida.sequencia
        else:
            sequencia = max((item.sequencia for item in ocupadas + pendentes), default=0) + 1
            if sequencia > (
                maximo := construtor.SEQUENCIA_MAX_DO_TIPO.get(tipo, construtor.SEQUENCIA_MAX)
            ):
                raise ErroDeCliente(
                    CodigoErro.PEDIDO_INVALIDO,
                    detalhe=(
                        f"a sequência do evento {tipo} deste MDF-e chegou a {maximo}, "
                        "o máximo do leiaute"
                    ),
                )
    registro = next((item for item in anteriores if item.sequencia == sequencia), None)
    exigir_sem_reserva_vigente(registro)
    nova = registro is None
    # Tentativa anterior nossa nesta sequência, sem resposta: pode estar registrada. Fora do evento único, ela pede a
    # mesma coisa (`repetida`), e é o que dá sentido a um 631.
    duvida = Duvida(pode_estar_registrado(registro))
    recusada: dict[str, Any] | None = None

    try:
        assinado = construtor.assinar(montar(sequencia), certificado)
    except ErroEventoMDFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    # A chave começa pelo cUF (código IBGE); a tabela de endpoints é por sigla. Converter, não adivinhar.
    uf = sigla_de(chave[:2])
    url = URL_SIMULADOR if simulado else await url_evento(db, uf=uf, ambiente=ambiente)

    # Intenção antes do envio. Linha pendente que já existe não é tocada: o XML dela é o da tentativa que
    # pode estar no autorizador, e só um desfecho conhecido a substitui.
    await travar_linhas_do_evento(db, documento_id)
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento_id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
    elif not duvida.existe:
        recusada = foto_do_desfecho(registro)
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
    dono = reservar(registro)
    if ao_reservar is not None:
        await db.flush()
        ao_reservar(registro)
    await db.commit()

    # Sem trava durante a rede: a tentativa fica reservada e a trava volta depois, com a linha relida.
    async def enviar() -> tuple[ResultadoEventoMDFe, bytes | None]:
        return await enviar_e_ler(
            transporte,
            uf=uf,
            url=url,
            assinado=assinado,
            ambiente=tp_amb_evento,
            chave=chave,
            tipo=tipo,
            sequencia=sequencia,
            simulado=simulado,
        )

    resultado, proc = await transmitir(
        db,
        registro,
        retomar_trava=lambda: travar(db, tenant_id, trava),
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    async with concluindo(db, registro, lambda: travar(db, tenant_id, trava), dono):
        aceito = resultado.registrado or (resultado.duplicado and (unico or duvida.existe))
        # A recusa de uma nova tentativa não diz se a anterior, sem resposta, foi registrada: a linha segue pendente.
        em_duvida = duvida.existe and not aceito
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = proc.decode("utf-8") if proc is not None else None
            if not resultado.duplicado:
                # Registro ou rejeição: o autorizador respondeu sobre o XML enviado agora. No 631 fica o que já
                # estava na linha: a tentativa pendente, quando havia uma.
                registro.xml_evento = assinado.decode("utf-8")
            elif not aceito:
                # O evento desta sequência é de outra origem: o conteúdo dele não é o que este pedido enviou.
                registro.xml_evento = None
        # O 631 não diz qual autorização o cancelamento de lá cita: só o evento registrado agora, ou o que a consulta lista
        # com o `nProt` desta (`app.transportes.eventos_da_consulta`), cancela o documento.
        if resultado.registrado and tipo == construtor.TIPO_CANCELAMENTO:
            documento.cancelado_em = datetime.now(UTC)
        if aceito and tipo == construtor.TIPO_ENCERRAMENTO:
            documento.encerrado_em = datetime.now(UTC)

        await auditoria.registrar(
            db,
            acao="mdfe.evento",
            recurso_tipo=TIPO_DOCUMENTO,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": tipo,
                "sequencia": sequencia,
                "cstat": resultado.cstat,
                "aceito": aceito,
            },
        )
        await db.commit()

    if resultado.duplicado and not aceito:
        raise ErroDeCliente(
            CodigoErro.EVENTO_SEQUENCIA_EM_USO,
            detalhe=(
                f"o autorizador acusou duplicidade na sequência {sequencia} do evento {tipo}, e não há "
                "tentativa pendente deste sistema com o mesmo conteúdo: a sequência já foi usada por um "
                "evento que este sistema não consegue provar. O evento deste pedido NÃO foi registrado"
            ),
        )

    resposta = resposta_do_evento(
        registro, chave=chave, aceito=aceito, duplicado=resultado.duplicado
    )
    if em_duvida:
        return replace(
            resposta, cstat=resultado.cstat, motivo=resultado.motivo, desfecho_pendente=True
        )
    return resposta


__all__ = [
    "SEQUENCIA_UNICA",
    "STATUS_AUTORIZADO",
    "EventoRegistrado",
    "confere_com_o_enviado",
    "enviar_e_ler",
    "registrar",
    "repete",
    "resposta_do_evento",
    "url_evento",
]
