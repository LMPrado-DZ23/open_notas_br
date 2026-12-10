"""Registro de eventos do MDF-e: cancelamento, encerramento, inclusão de condutor e de DF-e.

Mesmo desenho do serviço de eventos do CT-e, com o que o MOC do MDF-e muda. Regras, e por quê:

1. **o MDF-e tem de existir e estar autorizado no tenant** — registrar evento em chave de outro tenant é o
   pior defeito possível; a consulta é sempre por `tenant_id` + `chave` + tipo de documento;
2. **protocolo, CNPJ e ambiente vêm do documento gravado**, não do corpo da requisição: aceitar do cliente
   deixaria alguém "cancelar" com número inventado ou mandar para produção evento de documento de teste;
3. **a sequência é a próxima depois do último evento aceito** — rejeição não consome sequência. No MDF-e isso
   não é detalhe: o MOC fixa `nSeqEvento = 1` para cancelamento e encerramento (itens 6.1.1 e 6.2.1, regra
   K01, rejeição 636), então um cancelamento recusado e refeito com sequência 2 nunca seria aceito;
4. **cancelamento ou encerramento já aceito é devolvido sem nova chamada** — o evento é único por MDF-e;
5. **assina e valida nos XSD antes de enviar**;
6. **135, 134 e 136 registram; 631 é duplicidade** (o evento já estava lá): os quatro são aceite. Registro só
   vale se o retorno disser que é **deste** evento (chave, tipo e sequência);
7. **cancelamento marca `cancelado_em`**, mas só com aceite — marcar antes seria mentir no banco.

Uma trava por (tenant, chave, tipo) serializa pedidos simultâneos: sem ela, dois leem a mesma sequência e o
segundo morre na constraint única com 500.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import sigla_de
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import evento as construtor
from app.mdfe.evento import ErroEventoMDFe, Pedido
from app.mdfe.evento_retorno import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    ErroRetornoEventoMDFe,
    ResultadoEventoMDFe,
    interpretar_retorno,
    montar_proc,
)
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
)

MODELO_MDFE = "58"
TIPO_DOCUMENTO = "mdfe"
CSTAT_ACEITO = CSTAT_REGISTRADO | CSTAT_DUPLICADO
#: Eventos que o MOC limita a um por MDF-e (`nSeqEvento` permitido = 1).
SEQUENCIA_UNICA = frozenset({construtor.TIPO_CANCELAMENTO, construtor.TIPO_ENCERRAMENTO})
NS = {"mdfe": construtor.NS_MDFE}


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


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_MDFE,
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == ServicoSefaz.MDFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de evento de MDF-e para {uf} no ambiente {ambiente.value}",
        )
    return url


async def _documento_autorizado(db: AsyncSession, *, tenant_id, chave: str) -> FiscalDocument:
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


def _cnpj_do_documento(documento: FiscalDocument) -> str:
    """CNPJ do emitente, tirado do XML assinado do próprio MDF-e.

    O evento tem de sair em nome de quem emitiu, e a linha do documento não guarda o CNPJ (ele está no XML).
    Emitente pessoa física (`emit/CPF`, séries 920-969) não é gerado por este motor e não é atendido aqui.
    """
    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o MDF-e gravado não tem XML assinado: não é possível identificar o emitente",
        )
    raiz = etree.fromstring(documento.xml_assinado.encode("utf-8"))
    valores = raiz.xpath("//mdfe:emit/mdfe:CNPJ/text()", namespaces=NS)
    if not valores:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="MDF-e sem CNPJ do emitente no XML")
    return valores[0].strip()


def _exigir_certificado_do_emitente(certificado, cnpj_emitente: str) -> None:
    """MOC 6.1 a 6.4: o evento é assinado com certificado do **CNPJ base** do emissor do MDF-e."""
    do_certificado = re.sub(r"[^0-9A-Z]", "", (getattr(certificado, "cnpj", None) or "").upper())
    if do_certificado[:8] != cnpj_emitente[:8]:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ base do emitente do MDF-e: "
                f"certificado {do_certificado or 'sem CNPJ'}, emitente {cnpj_emitente}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )


def _confere_com_o_enviado(
    resultado: ResultadoEventoMDFe, *, chave: str, tipo: str, sequencia: int
) -> bool:
    """O retorno de registro é deste evento? O leiaute obriga os três campos quando há registro."""
    return (
        resultado.chave == chave
        and resultado.tipo_evento == tipo
        and (resultado.sequencia or "").isdigit()
        and int(resultado.sequencia or "0") == sequencia
    )


def _resposta(evento: NfeEvento, *, chave: str, duplicado: bool) -> EventoRegistrado:
    cstat = evento.cstat or ""
    return EventoRegistrado(
        chave=chave,
        tipo_evento=evento.tipo_evento,
        sequencia=evento.sequencia,
        cstat=cstat,
        motivo=evento.motivo,
        protocolo=evento.protocolo_evento,
        aceito=cstat in CSTAT_ACEITO,
        duplicado=duplicado,
    )


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoMDFe`)."""
    tipo = construtor.TIPO_DO_PEDIDO[type(pedido)]
    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    documento = await _documento_autorizado(db, tenant_id=tenant_id, chave=chave)

    await travar(db, tenant_id, f"evento:{TIPO_DOCUMENTO}:{chave}:{tipo}")

    anteriores = list(
        (
            await db.execute(
                select(NfeEvento)
                .where(NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo)
                .order_by(NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )
    aceitos = [item for item in anteriores if item.cstat in CSTAT_ACEITO]
    if tipo in SEQUENCIA_UNICA:
        if aceitos:
            # Já registrado: devolve a prova gravada. Reenviar só renderia 631 ou a rejeição de "já cancelado".
            return _resposta(aceitos[-1], chave=chave, duplicado=True)
        sequencia = 1
    else:
        sequencia = max((item.sequencia for item in aceitos), default=0) + 1
        if sequencia > construtor.SEQUENCIA_MAX:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    f"a sequência do evento {tipo} deste MDF-e chegou a {construtor.SEQUENCIA_MAX}, "
                    "o máximo do leiaute"
                ),
            )
    # Tentativa anterior recusada na mesma sequência: a linha é reaproveitada (a auditoria guarda o histórico).
    registro = next((item for item in anteriores if item.sequencia == sequencia), None)

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    cnpj = _cnpj_do_documento(documento)
    _exigir_certificado_do_emitente(certificado, cnpj)

    ambiente = (
        AmbienteFiscal.PRODUCAO
        if documento.ambiente == AmbienteFiscal.PRODUCAO
        else AmbienteFiscal.HOMOLOGACAO
    )
    try:
        bruto = construtor.montar(
            pedido,
            chave=chave,
            cnpj=cnpj,
            protocolo=documento.protocolo or "",
            n_seq=sequencia,
            ambiente="1" if ambiente == AmbienteFiscal.PRODUCAO else "2",
        )
        assinado = construtor.assinar(bruto, certificado)
    except ErroEventoMDFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    # A chave começa pelo cUF (código IBGE); a tabela de endpoints é por sigla. Converter, não adivinhar.
    uf = sigla_de(chave[:2])
    url = await _url_evento(db, uf=uf, ambiente=ambiente)

    async def chamada() -> RespostaSefaz:
        return await construtor.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=assinado
        )

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf, "mdfe-evento"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; repita o pedido para conferir o desfecho do evento",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc)) from exc

    try:
        resultado = interpretar_retorno(resposta.elemento)
    except ErroRetornoEventoMDFe as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador ilegível ({exc}); o desfecho do evento é desconhecido",
        ) from exc
    if resultado.registrado and not _confere_com_o_enviado(
        resultado, chave=chave, tipo=tipo, sequencia=sequencia
    ):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o autorizador respondeu {resultado.cstat}, mas o retorno não corresponde ao evento "
                "enviado (chave, tipo ou sequência): o registro não será gravado"
            ),
        )

    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
        )
        db.add(registro)
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo
    registro.xml_evento = assinado.decode("utf-8")
    registro.proc_evento = (
        montar_proc(assinado, resposta.elemento).decode("utf-8") if resultado.registrado else None
    )
    if resultado.aceito and tipo == construtor.TIPO_CANCELAMENTO:
        documento.cancelado_em = datetime.now(UTC)
    await db.commit()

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
            "aceito": resultado.aceito,
        },
    )
    await db.commit()

    return EventoRegistrado(
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        aceito=resultado.aceito,
        duplicado=resultado.duplicado,
    )


__all__ = ["SEQUENCIA_UNICA", "EventoRegistrado", "registrar"]
