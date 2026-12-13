"""Transmissão posterior do documento emitido em contingência, com a **mesma chave** e o mesmo XML assinado.

Os manuais são unânimes: superado o problema, o documento vai ao autorizador normal sem mudar a chave — "deve-se
manter a mesma chave de acesso, inclusive com a manutenção do mesmo código numérico original" (MOC 7.0 Anexo IV
§3; MOC MDF-e 3.00b §11.1); "A Chave de Acesso desta NF-e é exatamente a mesma Chave de Acesso do EPEC" (MOC 7.0
§3.3.1). Por isso aqui não se gera nada: lê-se o `xml_assinado` gravado na emissão e envia-se como está.

Cada modelo muda só o que é dele — serviço da tabela oficial, envelope e leitura do retorno. O resto (trava,
circuito, erros, gravação) é comum e fica na rota `/v1/contingencia/{chave}/transmitir`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from lxml import etree

from app.core import servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe.transmissao import enviar as enviar_mdfe
from app.nfe.lote import montar_enviNFe
from app.nfe.servico import interpretar_autorizacao
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP


@dataclass(frozen=True, slots=True)
class RetornoTransmissao:
    """Desfecho de uma transmissão: autorizado só com protocolo e `proc` montado (A5)."""

    cstat: str
    motivo: str | None
    protocolo: str | None
    proc: bytes | None

    @property
    def autorizada(self) -> bool:
        return self.proc is not None and bool(self.protocolo)


@dataclass(frozen=True, slots=True)
class PerfilTransmissao:
    modelo: str
    tipo_documento: str
    rotulo: str
    #: Serviço da tabela `webservices_sefaz` no autorizador normal da UF.
    servico: ServicoSefaz
    #: Circuito do autorizador: o mesmo da emissão normal, porque é o mesmo autorizador.
    circuito: str
    enviar: Callable[[TransporteSOAP, str, bytes], Awaitable[RespostaSefaz]]
    interpretar: Callable[[RespostaSefaz, bytes, str], RetornoTransmissao]


def _numero(assinado: bytes) -> str:
    achado = etree.fromstring(assinado).findtext(".//{*}ide/{*}nNF")
    return achado or "1"


async def _enviar_nfe(transporte: TransporteSOAP, url: str, assinado: bytes) -> RespostaSefaz:
    envelope = montar_enviNFe([assinado], id_lote=_numero(assinado), sincrono=True)
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=envelope, servico=servicos_soap.NFE_AUTORIZACAO
    )


def _interpretar_nfe(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    retorno = interpretar_autorizacao(resposta, assinado, chave)
    return RetornoTransmissao(
        cstat=retorno.cstat,
        motivo=retorno.motivo,
        protocolo=retorno.protocolo,
        proc=retorno.procnfe,
    )


def _tp_amb(xml: bytes) -> str | None:
    """`tpAmb` do MDF-e assinado ou do `protMDFe`: um só lugar, o primeiro `tpAmb` do documento."""
    return etree.fromstring(xml).findtext(".//{*}tpAmb")


def _interpretar_mdfe(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = mdfe_autorizacao.interpretar_retorno(resposta.elemento)
    if (
        resultado.protocolo_xml is None
        or resultado.chave != chave
        or _tp_amb(resultado.protocolo_xml) != _tp_amb(assinado)
    ):
        # Protocolo de outra chave ou de outro ambiente não prova este documento: nada de `proc` (A5), como na
        # NF-e (`interpretar_autorizacao` só aceita o `protNFe` da chave enviada).
        return RetornoTransmissao(resultado.cstat, resultado.motivo, None, None)
    proc = resultado.proc(assinado)
    if proc is not None:
        mdfe_autorizacao.validar_proc(proc)
    return RetornoTransmissao(resultado.cstat, resultado.motivo, resultado.protocolo, proc)


PERFIS: dict[str, PerfilTransmissao] = {
    "55": PerfilTransmissao(
        "55",
        TipoDocumento.NFE.value,
        "NF-e",
        ServicoSefaz.NFE_AUTORIZACAO,
        "autorizacao",
        _enviar_nfe,
        _interpretar_nfe,
    ),
    "65": PerfilTransmissao(
        "65",
        TipoDocumento.NFCE.value,
        "NFC-e",
        ServicoSefaz.NFE_AUTORIZACAO,
        "nfce-autorizacao",
        _enviar_nfe,
        _interpretar_nfe,
    ),
    "58": PerfilTransmissao(
        "58",
        TipoDocumento.MDFE.value,
        "MDF-e",
        ServicoSefaz.MDFE_RECEPCAO_SINC,
        "mdfe",
        lambda transporte, url, assinado: enviar_mdfe(transporte, url=url, mdfe_assinado=assinado),
        _interpretar_mdfe,
    ),
}


#: Duplicidade da mesma chave: NF-e/NFC-e "204 Duplicidade de NF-e" (MOC 7.0 Anexo I, regra 2B08-20) e MDF-e
#: "204 Duplicidade de MDFe [nProt][dhAut]" (MOC MDF-e 3.00b Anexo I, regra F82). O documento pode estar autorizado:
#: o desfecho é por consulta da chave, nunca rejeição. 539 (mesmo número, outra chave) é rejeição de verdade.
CSTAT_DUPLICIDADE = frozenset({"204"})


def perfil_de(modelo: str) -> PerfilTransmissao:
    """Perfil do modelo, ou erro de domínio: só 55, 58 e 65 têm transmissão aqui."""
    perfil = PERFIS.get(modelo)
    if perfil is None:
        raise ErroDeCliente(
            CodigoErro.CONTINGENCIA_NAO_SUPORTADA,
            detalhe=f"transmissão posterior não implementada para o modelo {modelo}",
        )
    return perfil


__all__ = ["CSTAT_DUPLICIDADE", "PERFIS", "PerfilTransmissao", "RetornoTransmissao", "perfil_de"]
