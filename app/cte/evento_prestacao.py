"""Registro dos eventos da prestação do emitente: multimodal, GTV, comprovante e insucesso de entrega.

O XML, a assinatura e os dois XSD são os de `app.cte.eventos_prestacao`; o registro (intenção gravada antes do
envio, prova `procEventoCTe`, repetição sem reenviar, retomada depois de queda, roteamento por autorizador) é o
`app.cte.evento_registro`, o mesmo do cancelamento e da carta de correção. Este módulo só diz **o que muda**
em cada evento: como montar a partir do CT-e gravado e quais recusas o MOC fixa e dá para conferir sem o
autorizador. Tudo o que o cliente não pode inventar sai do documento gravado: o protocolo do CT-e (regra 222),
o CNPJ do emitente (certificado do CNPJ base do emissor, MOC CT-e 4.00 §6.3, §6.7, §6.8 e §6.9) e a data de
emissão (872/873/918/919).

| Evento | Código | Modelo | Recusas locais (regra, rejeição) |
|---|---|---|---|
| Registro do multimodal | 110160 | 57 | O02 (679): o modal do CT-e é multimodal (`ide/modal` = 06) |
| Informações da GTV | 110170 | 67 | O05 (889): o CT-e OS é de transporte de valores (`tpServ` = 7) |
| Comprovante de entrega | 110180 | 57 | O05 (869) complementar; O08 (870) um só ativo; O09 (865) NF-e do CT-e exige `infEntrega`; O10 (871) serviço não normal não leva `infEntrega`; O17 (864, facultativa) NF-e do evento é do CT-e |
| Cancelamento do comprovante | 110181 | 57 | O03 (866): o protocolo cancelado é de comprovante registrado e ativo |
| Insucesso na entrega | 110190 | 57 | O05 (869); O08 (920); O09 (921); O10 (922); O17 (864, facultativa) |
| Cancelamento do insucesso | 110191 | 57 | O03 (866), como o do comprovante |

Fontes: MOC CT-e 4.00 §6.3.1, §6.7.1, §6.8.1 e §6.9.1; NT CT-e 2023.002 v1.01 (insucesso). O código de cada
rejeição vem da coluna "cStat" do leiaute, conferida pelas coordenadas do texto no PDF (a extração linear
embaralha as colunas): 889 é a O05 e 890 a O06 da GTV (§6.7.1, p. 71); 864 é a O17, facultativa, do comprovante
(§6.8.1, p. 75) e do insucesso (NT, O17); 871 é a O10 do comprovante.

O que **não** é conferido aqui, porque depende da base do autorizador: CT-e de substituição associado (664),
NF-e inexistente (661), GTV já informada em outro evento (619, facultativa), GTV já relacionada no CT-e OS (890,
o `cteOS` do leiaute não leva `infGTVe`) e o prazo de cancelamento. O CT-e globalizado é vedado desde a NT
2026.004 §9 e este motor nunca o emite: por isso o O08 não tem exceção. A exceção do O10 (regime especial NFF,
`tpEmis` 3) também não se aplica a CT-e emitido aqui.

`travar` e `executar` são lidos deste módulo na hora da chamada: quem os troca (teste) vale.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import executar
from app.core.xml_seguro import parser_endurecido
from app.cte import NS
from app.cte import evento_registro as registro
from app.cte import eventos_prestacao as ev
from app.cte.evento_registro import (
    CSTAT_REGISTRADO,
    EventoGravado,
    EventoRegistrado,
    LeituraCTe,
    PerfilEvento,
    Prestacao,
)
from app.db.models.invoice import NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP

MODAL_MULTIMODAL = "06"
TIPO_COMPLEMENTAR = "1"
SERVICO_NORMAL = "0"
#: `ide/tpServ` do CT-e OS de transporte de valores (`app.cteos.TipoServicoOS.VALORES`).
SERVICO_OS_VALORES = "7"


def _ide(leitura: LeituraCTe, tag: str) -> str:
    return (leitura.raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}{tag}") or "").strip()


#: NF-e transportadas: no CT-e, `infCTeNorm/infDoc/infNFe/chave`; no CT-e Simplificado (mesmo modelo 57, o mesmo
#: registro de eventos), as de cada entrega, `det/infNFe/chNFe` (NT CT-e 2024.002 v1.05 §3).
CAMINHOS_NFE = (
    f"{{{NS}}}infCte/{{{NS}}}infCTeNorm/{{{NS}}}infDoc/{{{NS}}}infNFe/{{{NS}}}chave",
    f"{{{NS}}}infCte/{{{NS}}}det/{{{NS}}}infNFe/{{{NS}}}chNFe",
)


def _nfe_do_cte(leitura: LeituraCTe) -> set[str]:
    return {
        (el.text or "").strip() for caminho in CAMINHOS_NFE for el in leitura.raiz.iterfind(caminho)
    }


def _recusa(detalhe: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO, detalhe=f"{detalhe}; nada foi enviado"
    )


def registrados(eventos: Sequence[EventoGravado], tipo: str) -> list[EventoGravado]:
    return [item for item in eventos if item.tipo_evento == tipo and item.cstat in CSTAT_REGISTRADO]


def protocolos_cancelados(
    eventos: Sequence[EventoGravado], tipo_cancelamento: str, tag: str
) -> frozenset[str]:
    """Protocolos que um cancelamento registrado já anulou: o `nProtCE`/`nProtIE` gravado no evento enviado."""
    anulados: set[str] = set()
    for item in registrados(eventos, tipo_cancelamento):
        raiz = etree.fromstring((item.xml_evento or "").encode("utf-8"), parser_endurecido())
        anulados.add((raiz.findtext(f".//{{{NS}}}{tag}") or "").strip())
    return frozenset(anulados)


def ativos(
    eventos: Sequence[EventoGravado], tipo: str, tipo_cancelamento: str, tag: str
) -> list[EventoGravado]:
    anulados = protocolos_cancelados(eventos, tipo_cancelamento, tag)
    return [item for item in registrados(eventos, tipo) if item.protocolo_evento not in anulados]


def _exigir_alvo_ativo(
    eventos: list[NfeEvento],
    *,
    protocolo: str,
    tipo: str,
    tipo_cancelamento: str,
    tag: str,
    nome: str,
) -> None:
    """O03 (866): o protocolo a cancelar é de um evento registrado deste CT-e e ainda não cancelado."""
    if protocolo not in {
        item.protocolo_evento for item in ativos(eventos, tipo, tipo_cancelamento, tag)
    }:
        raise _recusa(
            f"rejeição 866: o protocolo {protocolo} não é de {nome} registrado e ativo deste CT-e "
            "(MOC CT-e 4.00 §6.9.1 O03 e NT CT-e 2023.002 v1.01)"
        )


def _exigir_nao_complementar(leitura: LeituraCTe) -> None:
    if _ide(leitura, "tpCTe") == TIPO_COMPLEMENTAR:
        raise _recusa(
            "rejeição 869: evento não permitido para CT-e complementar (regra O05 do evento)"
        )


# ---------------------------------------------------------------------------
# Registro do multimodal (110160) e GTV (110170)
# ---------------------------------------------------------------------------


def registro_multimodal(registro_texto: str, documento: str | None = None) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_registro_multimodal(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            registro=registro_texto,
            documento=documento,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(leitura: LeituraCTe, _eventos: list[NfeEvento]) -> None:
        if _ide(leitura, "modal") != MODAL_MULTIMODAL:
            raise _recusa(
                "rejeição 679: o modal do CT-e deve ser multimodal (06) para o registro do multimodal "
                "(MOC CT-e 4.00 §6.3.1 O02)"
            )

    return Prestacao(
        tipo=ev.TIPO_REGISTRO_MULTIMODAL,
        nome="registro do multimodal",
        montar=montar,
        verificar=verificar,
    )


def gtv(guias: tuple[ev.GTV, ...]) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_gtv(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            guias=guias,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(leitura: LeituraCTe, _eventos: list[NfeEvento]) -> None:
        if _ide(leitura, "tpServ") != SERVICO_OS_VALORES:
            raise _recusa(
                "rejeição 889: o CT-e OS deve ser do tipo de serviço transporte de valores para "
                "receber a GTV (MOC CT-e 4.00 §6.7.1 O05)"
            )

    return Prestacao(
        tipo=ev.TIPO_GTV, nome="informações da GTV", montar=montar, verificar=verificar
    )


# ---------------------------------------------------------------------------
# Comprovante de entrega (110180/110181) e insucesso (110190/110191)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DadosEntrega:
    """`ev.Entrega` sem o protocolo do CT-e, que sai do documento gravado (regra 222)."""

    data_hora: datetime
    documento_recebedor: str
    nome_recebedor: str
    imagem: bytes
    data_hora_hash: datetime
    chaves_nfe: tuple[str, ...] = ()
    posicao: ev.Posicao | None = None

    def com_protocolo(self, protocolo_cte: str) -> ev.Entrega:
        return ev.Entrega(
            protocolo_cte=protocolo_cte,
            data_hora=self.data_hora,
            documento_recebedor=self.documento_recebedor,
            nome_recebedor=self.nome_recebedor,
            imagem=self.imagem,
            data_hora_hash=self.data_hora_hash,
            chaves_nfe=self.chaves_nfe,
            posicao=self.posicao,
        )


@dataclass(frozen=True, slots=True)
class DadosInsucesso:
    """`ev.Insucesso` sem o protocolo do CT-e, que sai do documento gravado (regra 222)."""

    data_hora_tentativa: datetime
    motivo: str
    justificativa: str | None = None
    tentativa: int | None = None
    imagem: bytes | None = None
    data_hora_hash: datetime | None = None
    chaves_nfe: tuple[str, ...] = ()
    posicao: ev.Posicao | None = None

    def com_protocolo(self, protocolo_cte: str) -> ev.Insucesso:
        return ev.Insucesso(
            protocolo_cte=protocolo_cte,
            data_hora_tentativa=self.data_hora_tentativa,
            motivo=self.motivo,
            justificativa=self.justificativa,
            tentativa=self.tentativa,
            imagem=self.imagem,
            data_hora_hash=self.data_hora_hash,
            chaves_nfe=self.chaves_nfe,
            posicao=self.posicao,
        )


def _exigir_nfe_quando_ha(
    leitura: LeituraCTe, chaves: tuple[str, ...], *, rejeicao: str, nome: str
) -> None:
    """O09: CT-e de serviço normal com `infNFe` exige `infEntrega` (865 no comprovante, 921 no insucesso)."""
    if _ide(leitura, "tpServ") == SERVICO_NORMAL and _nfe_do_cte(leitura) and not chaves:
        raise _recusa(
            f"rejeição {rejeicao}: {nome} deve relacionar as NF-e para CT-e de serviço normal "
            "que tem NF-e (regra O09 do evento)"
        )


def _exigir_nfe_do_cte(leitura: LeituraCTe, chaves: tuple[str, ...]) -> None:
    """O17 (864, facultativa no autorizador): a NF-e do evento tem de estar nos documentos do CT-e."""
    fora = [chave for chave in chaves if chave not in _nfe_do_cte(leitura)]
    if fora:
        raise _recusa(
            f"rejeição 864: a NF-e {fora[0]} não está relacionada nos documentos transportados do CT-e "
            "(regra O17 do evento)"
        )


def comprovante_entrega(entrega: DadosEntrega) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_comprovante_entrega(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            entrega=entrega.com_protocolo(leitura.protocolo),
            emissao_cte=leitura.emissao,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(leitura: LeituraCTe, eventos: list[NfeEvento]) -> None:
        _exigir_nao_complementar(leitura)
        if ativos(
            eventos, ev.TIPO_COMPROVANTE_ENTREGA, ev.TIPO_CANCELAMENTO_COMPROVANTE, "nProtCE"
        ):
            raise _recusa(
                "rejeição 870: não é permitido mais de um comprovante de entrega para o CT-e; "
                "cancele o registrado (110181) antes de informar outro (regra O08 do evento)"
            )
        if _ide(leitura, "tpServ") == SERVICO_NORMAL:
            _exigir_nfe_quando_ha(
                leitura, entrega.chaves_nfe, rejeicao="865", nome="o comprovante de entrega"
            )
        elif entrega.chaves_nfe:
            raise _recusa(
                "rejeição 871: o comprovante de entrega não pode informar NF-e para CT-e de serviço "
                "diferente de normal (regra O10 do evento)"
            )
        _exigir_nfe_do_cte(leitura, entrega.chaves_nfe)

    return Prestacao(
        tipo=ev.TIPO_COMPROVANTE_ENTREGA,
        nome="comprovante de entrega",
        montar=montar,
        verificar=verificar,
        revogados=lambda eventos: protocolos_cancelados(
            eventos, ev.TIPO_CANCELAMENTO_COMPROVANTE, "nProtCE"
        ),
    )


def cancelamento_comprovante(protocolo_comprovante: str) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_cancelamento_comprovante(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            protocolo_cte=leitura.protocolo,
            protocolo_comprovante=protocolo_comprovante,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(_leitura: LeituraCTe, eventos: list[NfeEvento]) -> None:
        _exigir_alvo_ativo(
            eventos,
            protocolo=protocolo_comprovante,
            tipo=ev.TIPO_COMPROVANTE_ENTREGA,
            tipo_cancelamento=ev.TIPO_CANCELAMENTO_COMPROVANTE,
            tag="nProtCE",
            nome="comprovante de entrega",
        )

    return Prestacao(
        tipo=ev.TIPO_CANCELAMENTO_COMPROVANTE,
        nome="cancelamento do comprovante de entrega",
        montar=montar,
        verificar=verificar,
    )


def insucesso_entrega(insucesso: DadosInsucesso) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_insucesso_entrega(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            insucesso=insucesso.com_protocolo(leitura.protocolo),
            emissao_cte=leitura.emissao,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(leitura: LeituraCTe, eventos: list[NfeEvento]) -> None:
        _exigir_nao_complementar(leitura)
        if ativos(eventos, ev.TIPO_INSUCESSO_ENTREGA, ev.TIPO_CANCELAMENTO_INSUCESSO, "nProtIE"):
            raise _recusa(
                "rejeição 920: não é permitido mais de um insucesso de entrega para o CT-e; "
                "cancele o registrado (110191) antes de informar outro (regra O08 da NT 2023.002)"
            )
        if _ide(leitura, "tpServ") == SERVICO_NORMAL:
            _exigir_nfe_quando_ha(
                leitura, insucesso.chaves_nfe, rejeicao="921", nome="o insucesso de entrega"
            )
        elif insucesso.chaves_nfe:
            raise _recusa(
                "rejeição 922: o insucesso de entrega não pode informar NF-e para CT-e de serviço "
                "diferente de normal (regra O10 da NT 2023.002)"
            )
        _exigir_nfe_do_cte(leitura, insucesso.chaves_nfe)

    return Prestacao(
        tipo=ev.TIPO_INSUCESSO_ENTREGA,
        nome="insucesso na entrega",
        montar=montar,
        verificar=verificar,
        revogados=lambda eventos: protocolos_cancelados(
            eventos, ev.TIPO_CANCELAMENTO_INSUCESSO, "nProtIE"
        ),
    )


def cancelamento_insucesso(protocolo_insucesso: str) -> Prestacao:
    def montar(leitura: LeituraCTe, n_seq: int) -> bytes:
        return ev.montar_cancelamento_insucesso(
            chave=leitura.chave,
            cnpj=leitura.cnpj,
            protocolo_cte=leitura.protocolo,
            protocolo_insucesso=protocolo_insucesso,
            ambiente=leitura.ambiente,
            n_seq=n_seq,
        )

    def verificar(_leitura: LeituraCTe, eventos: list[NfeEvento]) -> None:
        _exigir_alvo_ativo(
            eventos,
            protocolo=protocolo_insucesso,
            tipo=ev.TIPO_INSUCESSO_ENTREGA,
            tipo_cancelamento=ev.TIPO_CANCELAMENTO_INSUCESSO,
            tag="nProtIE",
            nome="insucesso na entrega",
        )

    return Prestacao(
        tipo=ev.TIPO_CANCELAMENTO_INSUCESSO,
        nome="cancelamento do insucesso na entrega",
        montar=montar,
        verificar=verificar,
    )


async def registrar(
    db: AsyncSession,
    *,
    perfil: PerfilEvento,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Prestacao,
    ambiente: str | None = None,
) -> EventoRegistrado:
    """Registra o evento da prestação no autorizador e persiste a prova (evento assinado e `procEventoCTe`)."""
    return await registro.registrar(
        db,
        perfil=perfil,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        pedido=pedido,
        ambiente=ambiente,
        travar=travar,
        executar=executar,
    )


__all__ = [
    "DadosEntrega",
    "DadosInsucesso",
    "Prestacao",
    "ativos",
    "cancelamento_comprovante",
    "cancelamento_insucesso",
    "comprovante_entrega",
    "gtv",
    "insucesso_entrega",
    "protocolos_cancelados",
    "registrados",
    "registrar",
    "registro_multimodal",
]
