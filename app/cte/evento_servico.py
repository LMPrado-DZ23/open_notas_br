"""Registro de eventos de CT-e: cancelamento (110111) e carta de correção (110110).

Regras que o serviço aplica, e por quê:

1. **a nota tem de existir e estar autorizada no tenant** — cancelar chave de outro tenant é o pior defeito
   possível; a consulta é sempre por `tenant_id` + `chave`;
2. **o protocolo vem do documento gravado**, não do corpo da requisição: aceitar protocolo do cliente deixaria
   alguém "cancelar" com número inventado;
3. **a sequência é `max+1` por (chave, tipo)** — o autorizador recusa sequência repetida;
4. **assina e valida no XSD antes de enviar** — o schema exige `Signature` dentro do `eventoCTe`;
5. **135 e 573 são sucesso** (registrado e duplicado); o resto é recusa com motivo;
6. **cancelamento marca `cancelado_em`**, mas só com `cStat` de aceite — marca antes seria mentir no banco;
7. **o ambiente é o do CT-e gravado** — evento de CT-e de produção vai à produção com `tpAmb=1`. O ambiente do
   pedido, quando vem, só confirma: divergente é recusado antes de assinar.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import sigla_de
from app.cte import evento as construtor
from app.cte.evento import Correcao, ErroEventoCTe
from app.cte.evento_retorno import ResultadoEventoCTe, interpretar_retorno
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP

MODELO_CTE = "57"
TIPOS_DE_EVENTO = {construtor.TIPO_CANCELAMENTO, construtor.TIPO_CARTA_CORRECAO}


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


def _ambiente(documento: FiscalDocument, pedido: str | None) -> AmbienteFiscal:
    """Ambiente do CT-e gravado; o do pedido, se vier, tem de ser o mesmo (nada de homologação por omissão)."""
    ambiente = AmbienteFiscal(documento.ambiente)
    if pedido is not None and AmbienteFiscal(pedido) is not ambiente:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"ambiente do pedido ({pedido}) diverge do CT-e gravado ({ambiente.value}): "
                "o evento vai ao ambiente em que o CT-e foi autorizado"
            ),
        )
    return ambiente


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_CTE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.CTE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de evento de CT-e para {uf.upper()} no ambiente {ambiente.value}",
        )
    return url


async def _documento_autorizado(db: AsyncSession, *, tenant_id, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == "cte",
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"CT-e {chave} não encontrado para este tenant",
        )
    if not documento.protocolo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o CT-e não tem protocolo de autorização gravado: não há o que cancelar ou corrigir",
        )
    # Sem guarda de `chave` aqui: a consulta já filtra por ela, então o valor nunca é nulo neste ponto.
    return documento


async def _proxima_sequencia(db: AsyncSession, *, documento_id, tipo: str) -> int:
    atual = await db.scalar(
        select(func.max(NfeEvento.sequencia)).where(
            NfeEvento.fiscal_document_id == documento_id,
            NfeEvento.tipo_evento == tipo,
        )
    )
    return int(atual or 0) + 1


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    tipo_evento: str,
    ambiente: str | None,
    justificativa: str | None = None,
    correcoes: tuple[Correcao, ...] = (),
    n_seq: int | None = None,
) -> EventoRegistrado:
    if tipo_evento == construtor.TIPO_CANCELAMENTO and not justificativa:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="cancelamento exige justificativa")
    if tipo_evento == construtor.TIPO_CARTA_CORRECAO and not correcoes:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="carta de correção exige correções")

    tenant_id = tenant.id
    ator = tenant.api_key_prefix
    documento = await _documento_autorizado(db, tenant_id=tenant_id, chave=chave)
    sequencia = n_seq or await _proxima_sequencia(db, documento_id=documento.id, tipo=tipo_evento)
    # A chave começa pelo cUF (código IBGE); a tabela de endpoints é por sigla. Converter, não adivinhar.
    chave_gravada = documento.chave or chave
    uf = sigla_de(chave_gravada[:2])
    ambiente_fiscal = _ambiente(documento, ambiente)

    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")

    try:
        if tipo_evento == construtor.TIPO_CANCELAMENTO:
            bruto = construtor.montar_cancelamento(
                chave=chave,
                cnpj=_cnpj_do_documento(documento),
                protocolo=documento.protocolo or "",
                justificativa=justificativa or "",
                n_seq=sequencia,
                ambiente=tp_amb(ambiente_fiscal),
            )
        else:
            bruto = construtor.montar_carta_correcao(
                chave=chave,
                cnpj=_cnpj_do_documento(documento),
                correcoes=correcoes,
                n_seq=sequencia,
                ambiente=tp_amb(ambiente_fiscal),
            )
        assinado = construtor.assinar(bruto, certificado)
    except ErroEventoCTe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    url = await _url_evento(db, uf=uf, ambiente=ambiente_fiscal)

    async def chamada():
        return await construtor.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=assinado
        )

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf, "cte-evento"),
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
            detalhe="o autorizador não respondeu; consulte o evento antes de reenviar",
        ) from exc

    resultado: ResultadoEventoCTe = interpretar_retorno(resposta.elemento)

    db.add(
        NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo_evento,
            sequencia=sequencia,
            cstat=resultado.cstat,
            motivo=resultado.motivo,
            protocolo_evento=resultado.protocolo,
            xml_evento=assinado.decode("utf-8"),
        )
    )
    if resultado.aceito and tipo_evento == construtor.TIPO_CANCELAMENTO:
        documento.cancelado_em = datetime.now(UTC)
    await db.commit()

    await auditoria.registrar(
        db,
        acao="cte.evento",
        recurso_tipo="cte",
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado=resultado.cstat,
        detalhe={
            "chave": chave,
            "tipo_evento": tipo_evento,
            "sequencia": sequencia,
            "cstat": resultado.cstat,
            "aceito": resultado.aceito,
        },
    )
    await db.commit()

    return EventoRegistrado(
        chave=chave,
        tipo_evento=tipo_evento,
        sequencia=sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        aceito=resultado.aceito,
        duplicado=resultado.duplicado,
    )


def _cnpj_do_documento(documento: FiscalDocument) -> str:
    """CNPJ do emitente, tirado do XML assinado do próprio CT-e.

    O modelo não guarda o CNPJ do emitente na linha do documento (ele está no XML). Ler de lá é melhor que
    aceitar o CNPJ no corpo da requisição: o evento tem de sair em nome de quem emitiu.
    """
    from lxml import etree

    if not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o CT-e gravado não tem XML assinado: não é possível identificar o emitente",
        )
    raiz = etree.fromstring(documento.xml_assinado.encode("utf-8"))
    valores = raiz.xpath(
        "//cte:emit/cte:CNPJ/text()", namespaces={"cte": "http://www.portalfiscal.inf.br/cte"}
    )
    if not valores:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="CT-e sem CNPJ do emitente no XML")
    return valores[0].strip()


__all__ = ["TIPOS_DE_EVENTO", "EventoRegistrado", "registrar"]
