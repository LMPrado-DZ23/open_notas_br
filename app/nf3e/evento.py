"""Eventos da NF3e registrados pelo emitente: XML, assinatura, validação, envio e leitura do retorno.

| `tpEvento` | Evento | Autor | `nSeqEvento` | Grupo e XSD | Fonte |
|---|---|---|---|---|---|
| 110111 | Cancelamento | emitente | 1 (L02) | `evCancNF3e_v1.00.xsd` | MOC NF3e 1.00a, Visão Geral §6.1 |
| 110300 | Vinculação do Pagamento | emitente (o emissor do DFe) | 1 a 999 (L02) | `evVincPgto_v1.00.xsd` | NT NF3e 2026.001 v1.01 §3 |
| 110301 | Cancelamento da vinculação do pagamento | emitente | 1 a 999 (Q02) | `evCancVincPgto_v1.00.xsd` | NT 2026.001 v1.01 §4 |

Os demais tipos da "Relação dos Tipos de Evento" (Visão Geral, p. 25: 240140 Autorizado Substituição, 240150
Autorizado Ajuste e 240170 Liberação Prazo Cancelamento) têm o **Fisco** como autor: o emitente não os registra.

- `Id` = "ID" + `tpEvento` + chave + `nSeqEvento` com 2 posições (FP04; K04, 628);
- `detEvento` é `xs:any` com `processContents="skip"` no XSD do envelope: o grupo próprio é validado no XSD dele
  (K06, 630) antes de assinar;
- 135 (vinculado), 134 (vinculado a NF3e em outra situação) e 136 (vinculação prejudicada) registram o evento;
  631 é duplicidade (K09) — o evento já existe no autorizador, sem prova nesta resposta;
- o `procEventoNF3e` só é montado com o retorno **deste** evento: chave, `tpEvento` e `nSeqEvento` do retorno, quando
  vêm, têm de ser os enviados (FR10 a FR13); o de outro evento não é prova deste.

**Vigência da vinculação (110300 e 110301).** Cronograma da NT 2026.001 v1.01 (p. 3, versão 1.01): implantação em
homologação em 06/04/2026 e em produção em 04/05/2026. O evento com `dhEvento` anterior à data do ambiente é
recusado aqui, sem ir à rede. A NT avisa que o split payment, que dá uso aos campos, está previsto para 2027 e que
não há exigência de uso em 2026; o evento já é aceito, e o motor o transmite quando pedido.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core import servicos_soap
from app.core.fiscal import FUSO_BRASILIA
from app.nf3e import (
    NS,
    SCHEMA_EV_CANC,
    SCHEMA_EV_CANC_VINC_PGTO,
    SCHEMA_EV_VINC_PGTO,
    SCHEMA_EVENTO,
    SCHEMA_PROC_EVENTO,
    SCHEMA_RET_EVENTO,
    VERSAO,
    ErroNF3e,
    ler_xml,
    validar_no_schema,
)
from app.nfe.assinatura import assinar_nfe
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from notasbr.chave import cnpj_da_chave

SERVICO = servicos_soap.NF3E_RECEPCAO_EVENTO
TIPO_CANCELAMENTO = "110111"
TIPO_VINCULACAO = "110300"
TIPO_CANCELAMENTO_VINCULACAO = "110301"
#: Tipos que o emitente registra (o resto da tabela do MOC é do Fisco).
TIPOS_DO_EMITENTE = frozenset({TIPO_CANCELAMENTO, TIPO_VINCULACAO, TIPO_CANCELAMENTO_VINCULACAO})
SEQUENCIA_CANCELAMENTO = 1
#: L02 (110300) e Q02 (110301): "nSeqEvento ... permitido (1 a 999)", rejeição 636.
SEQUENCIA_MAXIMA = 999
CSTAT_REGISTRADO = frozenset({"135", "134", "136"})
CSTAT_DUPLICADO = "631"
#: NT 2026.001 v1.01, cronograma (p. 3): homologação (tpAmb 2) e produção (tpAmb 1).
VIGENCIA_VINCULACAO = {"2": date(2026, 4, 6), "1": date(2026, 5, 4)}
REGRA_VIGENCIA = "NT NF3e 2026.001 v1.01, Histórico de Alterações / Cronograma (p. 3)"


@dataclass(frozen=True, slots=True)
class RetornoEvento:
    cstat: str
    motivo: str | None
    protocolo: str | None
    dh_registro: str | None
    retorno_xml: bytes

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_REGISTRADO and self.protocolo is not None


@dataclass(frozen=True, slots=True)
class Pagamento:
    """Um `pgto` (`TPagamentoRTC`) do `evVincPgto`: o XSD aceita um por evento."""

    n_pag: str
    id_transacao: str
    tp_meio_pgto: str
    cnpj_receb: str
    cnpj_base_psp: str


def exigir_vigencia(tp_amb: str, dh_evento: datetime) -> None:
    """Recusa a vinculação (ou o cancelamento dela) com `dhEvento` antes da implantação no ambiente."""
    inicio = VIGENCIA_VINCULACAO[tp_amb]
    dia = dh_evento.astimezone(FUSO_BRASILIA).date()
    if dia < inicio:
        raise ErroNF3e(
            f"evento de vinculação de pagamento em {dia:%d/%m/%Y}: implantado em {inicio:%d/%m/%Y} no tpAmb "
            f"{tp_amb}",
            regra=REGRA_VIGENCIA,
        )


def _montar(
    *,
    tipo: str,
    sequencia: int,
    chave: str,
    tp_amb: str,
    dh_evento: datetime,
    certificado: CertificadoA1,
    grupo: Callable[[etree._Element], etree._Element],
    schema_grupo: Path,
    rotulo: str,
) -> bytes:
    """`eventoNF3e` assinado, validado no XSD do envelope e no do grupo do tipo (K06, 630)."""
    raiz = etree.Element(f"{{{NS}}}eventoNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:02d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj_da_chave(chave)),
        ("chNF3e", chave),
        ("dhEvento", dh_evento.isoformat(timespec="seconds")),
        ("tpEvento", tipo),
        ("nSeqEvento", str(sequencia)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versaoEvento", VERSAO)
    elemento = grupo(det)
    # O XSD do grupo declara o elemento como raiz: valida-se o grupo como documento próprio.
    validar_no_schema(ler_xml(etree.tostring(elemento)), schema_grupo, rotulo=rotulo)
    assinado = assinar_nfe(etree.tostring(raiz), certificado)
    validar_no_schema(ler_xml(assinado), SCHEMA_EVENTO, rotulo="eventoNF3e")
    return assinado


def _filhos(pai: etree._Element, tag: str, *pares: tuple[str, str]) -> etree._Element:
    elemento = etree.SubElement(pai, f"{{{NS}}}{tag}")
    for nome, valor in pares:
        etree.SubElement(elemento, f"{{{NS}}}{nome}").text = valor
    return elemento


def montar_cancelamento(
    *,
    chave: str,
    tp_amb: str,
    protocolo: str,
    justificativa: str,
    dh_evento: datetime,
    certificado: CertificadoA1,
) -> bytes:
    """110111 (Visão Geral §6.1, GP01 a GP04): `nSeqEvento` 1."""
    return _montar(
        tipo=TIPO_CANCELAMENTO,
        sequencia=SEQUENCIA_CANCELAMENTO,
        chave=chave,
        tp_amb=tp_amb,
        dh_evento=dh_evento,
        certificado=certificado,
        grupo=lambda det: _filhos(
            det,
            "evCancNF3e",
            ("descEvento", "Cancelamento"),
            ("nProt", protocolo),
            ("xJust", justificativa),
        ),
        schema_grupo=SCHEMA_EV_CANC,
        rotulo="evCancNF3e",
    )


def montar_vinculacao(
    *,
    chave: str,
    tp_amb: str,
    protocolo: str,
    pagamento: Pagamento,
    sequencia: int,
    dh_evento: datetime,
    certificado: CertificadoA1,
) -> bytes:
    """110300 (NT 2026.001 v1.01 §3): `descEvento`, `nProt` da NF3e e um `pgto`."""
    exigir_vigencia(tp_amb, dh_evento)

    def grupo(det: etree._Element) -> etree._Element:
        vinculo = _filhos(
            det, "evVincPgto", ("descEvento", "Vinculação do Pagamento"), ("nProt", protocolo)
        )
        pgto = _filhos(
            vinculo,
            "pgto",
            ("tpMeioPgto", pagamento.tp_meio_pgto),
            ("CNPJReceb", pagamento.cnpj_receb),
            ("CNPJBasePSP", pagamento.cnpj_base_psp),
        )
        pgto.set("nPag", pagamento.n_pag)
        pgto.set("idTransacao", pagamento.id_transacao)
        return vinculo

    return _montar(
        tipo=TIPO_VINCULACAO,
        sequencia=sequencia,
        chave=chave,
        tp_amb=tp_amb,
        dh_evento=dh_evento,
        certificado=certificado,
        grupo=grupo,
        schema_grupo=SCHEMA_EV_VINC_PGTO,
        rotulo="evVincPgto",
    )


def montar_cancelamento_vinculacao(
    *,
    chave: str,
    tp_amb: str,
    protocolo: str,
    protocolo_vinculacao: str,
    sequencia: int,
    dh_evento: datetime,
    certificado: CertificadoA1,
) -> bytes:
    """110301 (NT 2026.001 v1.01 §4, IP01 a IP04): `nProt` da NF3e e `nProtVincPgto` do 110300 cancelado."""
    exigir_vigencia(tp_amb, dh_evento)
    return _montar(
        tipo=TIPO_CANCELAMENTO_VINCULACAO,
        sequencia=sequencia,
        chave=chave,
        tp_amb=tp_amb,
        dh_evento=dh_evento,
        certificado=certificado,
        grupo=lambda det: _filhos(
            det,
            "evCancVincPgto",
            ("descEvento", "Cancelamento da vinculação do pagamento"),
            ("nProt", protocolo),
            ("nProtVincPgto", protocolo_vinculacao),
        ),
        schema_grupo=SCHEMA_EV_CANC_VINC_PGTO,
        rotulo="evCancVincPgto",
    )


def interpretar(elemento: etree._Element) -> RetornoEvento:
    """Lê o `retEventoNF3e`, validado no XSD ao chegar."""
    validar_no_schema(elemento, SCHEMA_RET_EVENTO, rotulo="retEventoNF3e")

    def campo(tag: str) -> str | None:
        return (elemento.findtext(f"{{{NS}}}infEvento/{{{NS}}}{tag}") or "").strip() or None

    return RetornoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        protocolo=campo("nProt"),
        dh_registro=campo("dhRegEvento"),
        retorno_xml=etree.tostring(elemento),
    )


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> etree._Element:
    """Envia o evento assinado e devolve o `retEventoNF3e` desenvelopado (ainda não interpretado)."""
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )
    return resposta.elemento


class EventoSemProva(ErroNF3e):
    """O par pedido e retorno não prova o registro do evento desta nota. `campo` diz qual dado não bate, sem o valor:
    é o que pode ir para o log."""

    def __init__(self, campo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.campo = campo


def conferir_prova(
    evento: etree._Element, retorno: etree._Element, *, chave: str, tp_amb: str
) -> None:
    """Conferência única da prova de um evento, na resposta direta e no que a consulta lista.

    O retorno é de registro (135, 134 ou 136) com protocolo, e traz os quatro campos iguais aos do pedido: ambiente,
    chave, tipo e sequência. Ambiente e chave são os da nota. Retorno que não traz um deles não diz de que evento fala.
    """

    def campo(raiz: etree._Element, tag: str) -> str | None:
        return (raiz.findtext(f"{{{NS}}}infEvento/{{{NS}}}{tag}") or "").strip() or None

    for tag, da_nota in (
        ("tpAmb", tp_amb),
        ("chNF3e", chave),
        ("tpEvento", None),
        ("nSeqEvento", None),
    ):
        pedido, recebido = campo(evento, tag), campo(retorno, tag)
        if recebido != pedido:
            raise EventoSemProva(
                tag, f"retorno de outro evento: {tag} {recebido or 'ausente'}, enviado {pedido}"
            )
        if da_nota is not None and pedido != da_nota:
            raise EventoSemProva(tag, f"evento de outra NF3e: {tag} {pedido}, a nota tem {da_nota}")
    if campo(retorno, "cStat") not in CSTAT_REGISTRADO:
        raise EventoSemProva("cStat", "o retorno do evento não é de registro")
    if campo(retorno, "nProt") is None:
        raise EventoSemProva("nProt", "o retorno do evento não traz o protocolo")


def montar_proc(evento_assinado: bytes, retorno: bytes, *, chave: str, tp_amb: str) -> bytes:
    """`procEventoNF3e` = evento assinado + `retEventoNF3e` **deste** evento (`conferir_prova`), validado no XSD."""
    evento = ler_xml(evento_assinado)
    resposta = ler_xml(retorno)
    conferir_prova(evento, resposta, chave=chave, tp_amb=tp_amb)
    raiz = etree.Element(f"{{{NS}}}procEventoNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    raiz.append(evento)
    raiz.append(resposta)
    validar_no_schema(raiz, SCHEMA_PROC_EVENTO, rotulo="procEventoNF3e")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "REGRA_VIGENCIA",
    "SEQUENCIA_CANCELAMENTO",
    "SEQUENCIA_MAXIMA",
    "SERVICO",
    "TIPOS_DO_EMITENTE",
    "TIPO_CANCELAMENTO",
    "TIPO_CANCELAMENTO_VINCULACAO",
    "TIPO_VINCULACAO",
    "VIGENCIA_VINCULACAO",
    "EventoSemProva",
    "Pagamento",
    "RetornoEvento",
    "conferir_prova",
    "enviar",
    "exigir_vigencia",
    "interpretar",
    "montar_cancelamento",
    "montar_cancelamento_vinculacao",
    "montar_proc",
    "montar_vinculacao",
]
