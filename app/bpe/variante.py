"""As três variantes do modelo 63: BP-e normal, BP-e TM (transporte metropolitano) e BP-e TA (transporte aéreo).

Compartilham a chave de acesso, a numeração, a consulta, o status e o registro de eventos; mudam a raiz, o XSD, o
serviço de recepção, o documento processado e os eventos permitidos (ADR 0043 §4, com a fonte de cada linha). Um
documento gravado sabe a variante pela raiz do XML assinado: a chave é a mesma nas três.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from app.bpe import xsd
from app.bpe.autorizacao import montar_proc
from app.core import servicos_soap
from app.db.models.webservice_sefaz import ServicoSefaz


@dataclass(frozen=True, slots=True)
class Variante:
    slug: str
    nome: str
    raiz: str
    xsd: str
    recepcao: servicos_soap.ServicoSoap
    servico_sefaz: ServicoSefaz
    #: Raiz e XSD do documento processado; `None` = o pacote oficial não traz (BP-e TA).
    raiz_proc: str | None
    xsd_proc: str | None
    #: Eventos do registro (`app.bpe.evento.TIPOS`, pelo nome) que a fonte permite.
    eventos: frozenset[str]
    #: Onde a fonte relaciona os eventos da variante.
    fonte_dos_eventos: str
    #: Eventos que a fonte veda: nome -> trecho da fonte (422).
    vedados: dict[str, str] = field(default_factory=dict)
    #: Eventos que a fonte não resolve: nome -> pendência (409).
    pendentes: dict[str, str] = field(default_factory=dict)
    #: A variante tem QR Code (`infBPeSupl/qrCodBPe`) e, na contingência, o `sign`.
    qrcode: bool = True

    def fonte_da_recusa(self, evento: str) -> str:
        """O trecho que veda o evento à variante ou, sem um próprio, a relação de eventos dela."""
        return self.vedados.get(evento, self.fonte_dos_eventos)

    def montar_proc(self, bpe_assinado: bytes, protocolo_xml: bytes) -> bytes:
        """Documento processado. Sem XSD de processado publicado, a prova é o `protBPe` do autorizador."""
        if self.raiz_proc is None or self.xsd_proc is None:
            return protocolo_xml
        return montar_proc(bpe_assinado, protocolo_xml, raiz=self.raiz_proc, xsd_proc=self.xsd_proc)


_NT_TM = "NT BP-e 2020.002 v1.01"
_NT_TA = "NT BP-e TA 2025.002 v2.00"
_NT_2026_006 = "NT BP-e 2026.006 v1.00 §2 (tipos de BPe: BPe e BPeTA, não aplicável ao BPeTM)"

COMUM = Variante(
    slug="bpe",
    nome="BP-e",
    raiz="BPe",
    xsd="bpe_v1.00.xsd",
    recepcao=servicos_soap.BPE_RECEPCAO,
    servico_sefaz=ServicoSefaz.BPE_RECEPCAO,
    raiz_proc="bpeProc",
    xsd_proc="procBPe_v1.00.xsd",
    eventos=frozenset(
        {
            "cancelamento",
            "nao_embarque",
            "alteracao_poltrona",
            "fornecimento_nao_realizado",
            "excesso_bagagem",
            "vinculacao_pagamento",
            "cancelamento_vinculacao",
            "confirmacao_embarque",
            "cancelamento_confirmacao_embarque",
        }
    ),
    fonte_dos_eventos="MOC BP-e 1.00b §3.6",
)
TM = Variante(
    slug="bpe-tm",
    nome="BP-e TM",
    raiz="BPeTM",
    xsd="bpeTM_v1.00.xsd",
    recepcao=servicos_soap.BPE_RECEPCAO_TM,
    servico_sefaz=ServicoSefaz.BPE_RECEPCAO_TM,
    raiz_proc="bpeTMProc",
    xsd_proc="procBPeTM_v1.00.xsd",
    eventos=frozenset({"cancelamento", "vinculacao_pagamento", "cancelamento_vinculacao"}),
    fonte_dos_eventos=f"{_NT_TM} §3, regra I20a",
    vedados={
        "nao_embarque": f"{_NT_TM} §3, regra I20a (rejeição 703): o TM não aceita não embarque",
        "excesso_bagagem": f"{_NT_TM} §3, regra I20a (rejeição 703): o TM não aceita excesso de bagagem",
        "fornecimento_nao_realizado": (
            "NT BP-e 2026.004 v1.02 §6, regra J06 (rejeição 1083): evento não permitido para BPeTM"
        ),
        "confirmacao_embarque": _NT_2026_006,
        "cancelamento_confirmacao_embarque": _NT_2026_006,
    },
    pendentes={
        "alteracao_poltrona": (
            "a NT BP-e 2020.002 v1.01 não diz se o TM aceita o 110116 (e o TM não tem poltrona): regra pendente"
        ),
    },
    qrcode=False,
)
TA = Variante(
    slug="bpe-ta",
    nome="BP-e TA",
    raiz="BPeTA",
    xsd="bpeTA_v1.00.xsd",
    recepcao=servicos_soap.BPE_RECEPCAO_TA,
    servico_sefaz=ServicoSefaz.BPE_RECEPCAO_TA,
    raiz_proc=None,
    xsd_proc=None,
    eventos=frozenset(
        {
            "cancelamento",
            "nao_embarque",
            "fornecimento_nao_realizado",
            "vinculacao_pagamento",
            "cancelamento_vinculacao",
            "ajuste_bpe_ta",
            "confirmacao_embarque",
            "cancelamento_confirmacao_embarque",
        }
    ),
    fonte_dos_eventos=f"{_NT_TA} §2.6",
    vedados={
        "alteracao_poltrona": f"{_NT_TA} §2.6: o 110116 não consta da relação de eventos do TA",
        "excesso_bagagem": f"{_NT_TA} §2.6: o 110117 não consta da relação de eventos do TA",
    },
)

VARIANTES = (COMUM, TM, TA)
POR_RAIZ = {v.raiz: v for v in VARIANTES}
POR_SLUG = {v.slug: v for v in VARIANTES}


def da_raiz(xml_assinado: str | None) -> Variante:
    """Variante do XML assinado gravado; sem XML legível, o BP-e normal (o único que existia antes)."""
    if not xml_assinado:
        return COMUM
    try:
        raiz = etree.fromstring(xml_assinado.encode("utf-8"), xsd.parser())
    except etree.XMLSyntaxError:
        return COMUM
    return POR_RAIZ.get(etree.QName(raiz).localname, COMUM)


__all__ = ["COMUM", "POR_RAIZ", "POR_SLUG", "TA", "TM", "VARIANTES", "Variante", "da_raiz"]
