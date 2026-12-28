"""Transmissão posterior do documento emitido em contingência, com a **mesma chave** e o mesmo XML assinado.

Os manuais são unânimes: superado o problema, o documento vai ao autorizador normal sem mudar a chave — "deve-se
manter a mesma chave de acesso, inclusive com a manutenção do mesmo código numérico original" (MOC 7.0 Anexo IV
§3; MOC MDF-e 3.00b §11.1); "A Chave de Acesso desta NF-e é exatamente a mesma Chave de Acesso do EPEC" (MOC 7.0
§3.3.1); no CT-e e no CT-e OS off-line, o mesmo XML vai depois à SEFAZ autorizadora (NT CT-e 2026.004 v1.02 §6),
e depois de 168 h a autorização sai "fora de prazo" (150, regra G103/H077), que continua sendo autorização; na NFCom
off-line, "deve-se manter a mesma chave de acesso, inclusive com a manutenção do mesmo código numérico original"
(MOC NFCom 1.00a §11.1), e depois de 120 h a autorização sai fora de prazo (150, Anexo I G38). Por isso aqui não se
gera nada: lê-se o `xml_assinado` gravado na emissão e envia-se como está.

Cada modelo muda só o que é dele — serviço da tabela oficial, envelope e leitura do retorno. O resto (trava,
circuito, erros, gravação) é comum e fica na rota `/v1/contingencia/{chave}/transmitir`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from lxml import etree

from app.bpe import autorizacao as bpe_autorizacao
from app.bpe import xsd as bpe_xsd
from app.bpe.transmissao import enviar as enviar_bpe
from app.bpe.variante import COMUM, VARIANTES, Variante, da_raiz
from app.core import recepcao_compactada, servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.cte import autorizacao as cte_autorizacao
from app.cte.transmissao import enviar as enviar_cte
from app.cteos import autorizacao as cteos_autorizacao
from app.cteos.transmissao import enviar as enviar_cteos
from app.ctesimp.transmissao import enviar as enviar_ctesimp
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dce import autorizacao as dce_autorizacao
from app.dce import servicos as dce_servicos
from app.dfe_servicos import ErroLeiaute, Perfil
from app.dfe_servicos import autorizacao as nucleo_autorizacao
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe.transmissao import enviar as enviar_mdfe
from app.nf3e import SCHEMA_RETORNO as SCHEMA_RET_NF3E
from app.nf3e import ErroNF3e, validar_no_schema
from app.nf3e import autorizacao as nf3e_autorizacao
from app.nf3e.servico import RespostaForaDoLeiaute
from app.nf3e.transmissao import enviar as enviar_nf3e
from app.nfag.perfil import PERFIL as PERFIL_NFAG
from app.nfcom.perfil import PERFIL as PERFIL_NFCOM
from app.nfe.lote import montar_enviNFe
from app.nfe.servico import interpretar_autorizacao
from app.nfe.transporte import ClienteSefaz, ErroTransporte, RespostaSefaz, TransporteSOAP
from app.nfe.veredito import CSTAT_AUTORIZADA as CSTAT_AUTORIZADA_NFE
from app.nfe.veredito import CSTAT_SEM_PROVA as CSTAT_SEM_PROVA_NFE
from app.nfe.veredito import Alerta
from app.nfgas.perfil import PERFIL as PERFIL_NFGAS

#: Duplicidade da mesma chave: NF-e/NFC-e "204 Duplicidade de NF-e" (MOC 7.0 Anexo I, regra 2B08-20), MDF-e
#: "204 Duplicidade de MDFe [nProt][dhAut]" (MOC MDF-e 3.00b Anexo I, regra F82) e CT-e "204 Duplicidade de CTe
#: [nProt][dhAut]" (MOC CT-e 4.00 Anexo I, regra G158). O documento pode estar autorizado:
#: o desfecho é por consulta da chave, nunca rejeição. 539 (mesmo número, outra chave) é rejeição de verdade.
CSTAT_DUPLICIDADE = frozenset({"204"})
#: Veredito de autorização (uso autorizado e autorizado fora de prazo) nos modelos com contingência; a NF-e e a NFC-e têm
#: a tabela delas (`app.nfe.veredito`), que a leitura do retorno informa em `autorizam`.
CSTAT_AUTORIZADA = frozenset({"100", "150"})


@dataclass(frozen=True, slots=True)
class RetornoTransmissao:
    """Desfecho de uma transmissão: autorizado só com veredito de autorização, protocolo e `proc` montado (A5).

    Denegação (110, 301, 302...) traz protocolo e pode trazer o `proc`, e não é autorização."""

    cstat: str
    motivo: str | None
    protocolo: str | None
    proc: bytes | None
    autorizam: frozenset[str] = CSTAT_AUTORIZADA
    #: Alertas da NF-e ou da NFC-e (NT 2026.002 v1.11, §2.2, p. 5), também na rejeição.
    alertas: tuple[Alerta, ...] = ()

    @property
    def autorizada(self) -> bool:
        return self.cstat in self.autorizam and self.proc is not None and bool(self.protocolo)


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
    #: Endereço fora de `webservices_sefaz` (autorizador único, sem UF), pelo `tpAmb`: DC-e (ADR 0030).
    endereco: Callable[[str], str] | None = None
    #: `cStat` de autorização que chegou sem prova que confere (protocolo de outra chave ou ambiente, fora do
    #: tamanho ou do XSD), ou a duplicidade do modelo além do 204 (o 539 do núcleo; 451 a 453 na DC-e): o documento pode estar autorizado,
    #: e o desfecho é por consulta, nunca rejeição.
    autorizacao_sem_prova: frozenset[str] = frozenset()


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
        autorizam=CSTAT_AUTORIZADA_NFE,
        alertas=retorno.alertas,
    )


def _tp_amb(xml: bytes) -> str | None:
    """`tpAmb` do documento assinado ou do protocolo: um só lugar, o primeiro `tpAmb` do XML."""
    return etree.fromstring(xml).findtext(".//{*}tpAmb")


def prova_da_chave(
    *, chave_retorno: str | None, protocolo_xml: bytes | None, chave: str, ambiente: str | None
) -> bool:
    """Só o protocolo da chave enviada, no `tpAmb` do documento, prova a autorização (A5).

    Protocolo de outra chave ou de outro ambiente não prova este documento, como na NF-e
    (`interpretar_autorizacao` só aceita o `protNFe` da chave enviada).
    """
    return (
        protocolo_xml is not None and chave_retorno == chave and _tp_amb(protocolo_xml) == ambiente
    )


def _protocolo_da_chave(
    *,
    cstat: str,
    motivo: str | None,
    chave_retorno: str | None,
    protocolo: str | None,
    protocolo_xml: bytes | None,
    proc: Callable[[], bytes | None],
    validar_proc: Callable[[bytes], None],
    assinado: bytes,
    chave: str,
) -> RetornoTransmissao:
    """Retorno da transmissão posterior: sem `prova_da_chave`, nada de protocolo nem `proc`."""
    if not prova_da_chave(
        chave_retorno=chave_retorno,
        protocolo_xml=protocolo_xml,
        chave=chave,
        ambiente=_tp_amb(assinado),
    ):
        return RetornoTransmissao(cstat, motivo, None, None)
    montado = proc()
    if montado is not None:
        validar_proc(montado)
    return RetornoTransmissao(cstat, motivo, protocolo, montado)


def _interpretar_mdfe(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = mdfe_autorizacao.interpretar_retorno(resposta.elemento)
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo,
        protocolo_xml=resultado.protocolo_xml,
        proc=lambda: resultado.proc(assinado),
        validar_proc=mdfe_autorizacao.validar_proc,
        assinado=assinado,
        chave=chave,
    )


def _interpretar_cteos(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = cteos_autorizacao.interpretar_retorno(resposta.elemento)
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo,
        protocolo_xml=resultado.protocolo_xml,
        proc=lambda: resultado.proc(assinado),
        validar_proc=cteos_autorizacao.validar_proc,
        assinado=assinado,
        chave=chave,
    )


def _interpretar_cte(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = cte_autorizacao.interpretar_retorno(resposta.elemento)
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo,
        protocolo_xml=resultado.protocolo_xml,
        proc=lambda: resultado.procnfe(assinado),
        validar_proc=cte_autorizacao.validar_proc,
        assinado=assinado,
        chave=chave,
    )


def _interpretar_bpe(
    resposta: RespostaSefaz, assinado: bytes, chave: str, variante: Variante = COMUM
) -> RetornoTransmissao:
    resultado = bpe_autorizacao.interpretar_retorno(resposta.elemento)
    xsd_proc = variante.xsd_proc
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo if resultado.autorizada else None,
        protocolo_xml=resultado.protocolo_xml if resultado.autorizada else None,
        proc=lambda: variante.montar_proc(assinado, resultado.protocolo_xml or b""),
        # O BP-e TA não tem XSD de processado: a prova é o `protBPe`, já validado no retorno.
        validar_proc=lambda proc: bpe_xsd.validar(proc, xsd_proc) if xsd_proc else None,
        assinado=assinado,
        chave=chave,
    )


#: BP-e (e TM e TA): 100/150 sem o `protBPe` desta chave e ambiente, ou a duplicidade além do 204 (o 539), não é
#: rejeição: o documento pode estar autorizado, e o desfecho é consultar a chave (como na transmissão normal).
_SEM_PROVA_BPE = bpe_autorizacao.CSTAT_AUTORIZADA | bpe_autorizacao.CSTAT_INCERTA


def _do_nucleo(perfil: Perfil) -> PerfilTransmissao:
    """Perfil de transmissão de um DF-e do núcleo comum (`app.dfe_servicos`): recepção compactada síncrona e o
    `*Proc` só com o `prot*` desta chave e deste ambiente, `nProt` de 16 dígitos e válido no XSD."""

    async def enviar(transporte: TransporteSOAP, url: str, assinado: bytes) -> RespostaSefaz:
        return await recepcao_compactada.enviar(
            transporte,
            url=url,
            xml_assinado=assinado,
            servico=perfil.recepcao,
            rotulo=perfil.rotulo,
        )

    def interpretar(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
        resultado = nucleo_autorizacao.interpretar_retorno(perfil, resposta.elemento)

        def proc() -> bytes | None:
            # `autorizada` exige o `prot*` e o `nProt` de 16 dígitos (§7.4); fora do XSD não é prova.
            if not resultado.autorizada:
                return None
            assert resultado.protocolo_xml is not None  # `autorizada` exige o prot*
            try:
                return nucleo_autorizacao.montar_proc(perfil, assinado, resultado.protocolo_xml)
            except ErroLeiaute:
                return None

        return _protocolo_da_chave(
            cstat=resultado.cstat,
            motivo=resultado.motivo,
            chave_retorno=resultado.chave,
            protocolo=resultado.protocolo,
            protocolo_xml=resultado.protocolo_xml,
            proc=proc,
            # `montar_proc` já validou no XSD do processado.
            validar_proc=lambda _proc: None,
            assinado=assinado,
            chave=chave,
        )

    return PerfilTransmissao(
        perfil.modelo,
        perfil.tipo_documento.value,
        perfil.rotulo,
        perfil.ws_recepcao,
        perfil.slug,
        enviar,
        interpretar,
        autorizacao_sem_prova=nucleo_autorizacao.CSTAT_AUTORIZADA
        | nucleo_autorizacao.CSTAT_INCERTA,
    )


#: DF-e do núcleo comum com transmissão posterior (off-line), por modelo.
NUCLEO: dict[str, Perfil] = {
    perfil.modelo: perfil for perfil in (PERFIL_NFCOM, PERFIL_NFAG, PERFIL_NFGAS)
}


async def _enviar_nf3e(transporte: TransporteSOAP, url: str, assinado: bytes) -> RespostaSefaz:
    """`retNF3e` validado no XSD ainda dentro do envio: fora do leiaute é como não ter resposta (incerto)."""
    resposta = await enviar_nf3e(transporte, url=url, nf3e_assinada=assinado)
    try:
        validar_no_schema(resposta.elemento, SCHEMA_RET_NF3E, rotulo="retNF3e")
    except ErroNF3e as exc:
        raise RespostaForaDoLeiaute(str(exc)) from exc
    return resposta


def _interpretar_nf3e(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = nf3e_autorizacao.interpretar_retorno(resposta.elemento)
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo,
        protocolo_xml=resultado.protocolo_xml,
        # `proc` já valida o `nf3eProc` no XSD (`montar_proc`).
        proc=lambda: resultado.proc(assinado),
        validar_proc=lambda _proc: None,
        assinado=assinado,
        chave=chave,
    )


async def _enviar_dce(transporte: TransporteSOAP, url: str, assinado: bytes) -> RespostaSefaz:
    """`retDCe` conferido ainda dentro do envio: fora do XSD, veredito de outra DC-e ou 100 sem protocolo é como não
    ter resposta (incerto), nunca rejeição."""
    try:
        resposta = await dce_autorizacao.enviar(transporte, url=url, dce_assinada=assinado)
    except ErroTransporte as exc:
        # O motivo vai para a linha da contingência, que a API devolve: sem o texto da exceção.
        raise ErroTransporte("sem resposta do autorizador") from exc
    resultado = dce_autorizacao.conferir_retorno(resposta.elemento)
    chave = dce_autorizacao.chave_da_dce(assinado)
    if resultado.cstat in dce_autorizacao.CSTAT_INCERTA:
        return resposta
    sem_prova = resultado.cstat in dce_autorizacao.CSTAT_AUTORIZADA and not resultado.autorizada
    if sem_prova or resultado.alheia(chave=chave, tp_amb=_tp_amb(assinado) or ""):
        raise dce_autorizacao.RespostaForaDoLeiaute("o retorno não prova o desfecho desta DC-e")
    return resposta


def _interpretar_dce(resposta: RespostaSefaz, assinado: bytes, chave: str) -> RetornoTransmissao:
    resultado = dce_autorizacao.interpretar_retorno(resposta.elemento)
    return _protocolo_da_chave(
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        chave_retorno=resultado.chave,
        protocolo=resultado.protocolo if resultado.autorizada else None,
        protocolo_xml=resultado.protocolo_xml if resultado.autorizada else None,
        proc=lambda: dce_autorizacao.montar_proc(assinado, resultado.protocolo_xml or b""),
        validar_proc=lambda _proc: None,
        assinado=assinado,
        chave=chave,
    )


PERFIS: dict[str, PerfilTransmissao] = {
    "55": PerfilTransmissao(
        "55",
        TipoDocumento.NFE.value,
        "NF-e",
        ServicoSefaz.NFE_AUTORIZACAO,
        "autorizacao",
        _enviar_nfe,
        _interpretar_nfe,
        autorizacao_sem_prova=CSTAT_SEM_PROVA_NFE,
    ),
    "65": PerfilTransmissao(
        "65",
        TipoDocumento.NFCE.value,
        "NFC-e",
        ServicoSefaz.NFE_AUTORIZACAO,
        "autorizacao",
        _enviar_nfe,
        _interpretar_nfe,
        autorizacao_sem_prova=CSTAT_SEM_PROVA_NFE,
    ),
    "57": PerfilTransmissao(
        "57",
        TipoDocumento.CTE.value,
        "CT-e",
        ServicoSefaz.CTE_RECEPCAO_SINC,
        "cte",
        lambda transporte, url, assinado: enviar_cte(transporte, url=url, cte_assinado=assinado),
        _interpretar_cte,
    ),
    "67": PerfilTransmissao(
        "67",
        TipoDocumento.CTE_OS.value,
        "CT-e OS",
        ServicoSefaz.CTE_RECEPCAO_OS,
        "cteos",
        lambda transporte, url, assinado: enviar_cteos(
            transporte, url=url, cteos_assinado=assinado
        ),
        _interpretar_cteos,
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
    # BP-e off-line (MOC BP-e 1.00b §12.1): "deve-se manter a mesma chave de acesso, inclusive com a manutenção do
    # mesmo código numérico original (campo cBP)".
    "63": PerfilTransmissao(
        "63",
        TipoDocumento.BPE.value,
        "BP-e",
        ServicoSefaz.BPE_RECEPCAO,
        "bpe",
        lambda transporte, url, assinado: enviar_bpe(transporte, url=url, bpe_assinado=assinado),
        _interpretar_bpe,
        autorizacao_sem_prova=_SEM_PROVA_BPE,
    ),
    **{modelo: _do_nucleo(perfil) for modelo, perfil in NUCLEO.items()},
    "66": PerfilTransmissao(
        "66",
        TipoDocumento.NF3E.value,
        "NF3e",
        ServicoSefaz.NF3E_RECEPCAO_SINC,
        "nf3e-autorizacao",
        _enviar_nf3e,
        _interpretar_nf3e,
        autorizacao_sem_prova=nf3e_autorizacao.CSTAT_AUTORIZADA | nf3e_autorizacao.CSTAT_INCERTA,
    ),
    # DC-e off-line (Visão Geral §7): o mesmo XML assinado, com a mesma chave, ao Ambiente Nacional da DCe.
    # Duplicidade (451, 452 e 453, Anexo I B06-10 a B06-30): o número está lá — consultar, nunca rejeitar.
    "99": PerfilTransmissao(
        "99",
        TipoDocumento.DCE.value,
        "DC-e",
        ServicoSefaz.DCE_AUTORIZACAO,
        "dce",
        _enviar_dce,
        _interpretar_dce,
        endereco=lambda tp_amb: dce_servicos.url(dce_servicos.AUTORIZACAO, tp_amb=tp_amb),
        autorizacao_sem_prova=dce_autorizacao.CSTAT_INCERTA,
    ),
}


#: CT-e Simplificado (modelo 57, raiz `CTeSimp`): o mesmo do CT-e, com a recepção própria `CTeRecepcaoSimpV4` (NT CT-e
#: 2024.002 v1.05 §2) e o mesmo retorno (`retCTeSimp` com `protCTe`, lido por `app.cte.autorizacao`). O circuito é o do
#: CT-e porque o autorizador é o mesmo.
PERFIL_CTE_SIMPLIFICADO = PerfilTransmissao(
    "57",
    TipoDocumento.CTE.value,
    "CT-e Simplificado",
    ServicoSefaz.CTE_RECEPCAO_SIMP,
    "cte",
    lambda transporte, url, assinado: enviar_ctesimp(
        transporte, url=url, ctesimp_assinado=assinado
    ),
    _interpretar_cte,
)


#: Duplicidade da mesma chave: NF-e/NFC-e "204 Duplicidade de NF-e" (MOC 7.0 Anexo I, regra 2B08-20), MDF-e
#: "204 Duplicidade de MDFe [nProt][dhAut]" (MOC MDF-e 3.00b Anexo I, regra F82), CT-e "204 Duplicidade de CTe
#: [nProt][dhAut]" (MOC CT-e 4.00 Anexo I, regra G158), NFCom "204 Duplicidade de NFCom [nProt][dhAut]" (MOC NFCom
#: 1.00a Anexo I, regra G40) e NF3e "204 Duplicidade de NF3e [nProt][dhAut]" (MOC NF3e 1.00a Anexo I, regra G46). O
#: documento pode estar autorizado:
#: o desfecho é por consulta da chave, nunca rejeição. 539 (mesmo número, outra chave) é rejeição de verdade.
CSTAT_DUPLICIDADE = frozenset({"204"})
#: BP-e: "204 Duplicidade de BP-e [nProt][dhAut]" (MOC BP-e 1.00b §5.3, "Validações de Banco de Dados"), a mesma
#: leitura: consultar a chave.


def _perfil_bpe(variante: Variante) -> PerfilTransmissao:
    return PerfilTransmissao(
        "63",
        TipoDocumento.BPE.value,
        variante.nome,
        variante.servico_sefaz,
        variante.slug,
        lambda transporte, url, assinado: enviar_bpe(
            transporte,
            url=url,
            bpe_assinado=assinado,
            servico=variante.recepcao,
            rotulo=variante.nome,
        ),
        lambda resposta, assinado, chave: _interpretar_bpe(resposta, assinado, chave, variante),
        autorizacao_sem_prova=_SEM_PROVA_BPE,
    )


#: O modelo 63 tem um perfil por variante (o serviço de recepção e o processado mudam): o do documento sai da raiz.
PERFIS_BPE = {variante.slug: _perfil_bpe(variante) for variante in VARIANTES}


def perfil_de(modelo: str) -> PerfilTransmissao:
    """Perfil do modelo, ou erro de domínio: 55, 57, 58, 62, 63, 65, 66, 67, 75, 76 e 99 têm transmissão posterior aqui."""
    perfil = PERFIS.get(modelo)
    if perfil is None:
        raise ErroDeCliente(
            CodigoErro.CONTINGENCIA_NAO_SUPORTADA,
            detalhe=f"transmissão posterior não implementada para o modelo {modelo}",
        )
    return perfil


def perfil_do_documento(modelo: str, assinado: bytes) -> PerfilTransmissao:
    """`perfil_de`, com os modelos 57 e 63 separados pela raiz do XML assinado: CT-e e CT-e Simplificado, e BP-e
    normal, TM e TA, vão a serviços diferentes."""
    if modelo == "63":
        # O modelo 63 tem um perfil por variante (BP-e normal, TM ou TA): o do documento sai da raiz do XML.
        return PERFIS_BPE[da_raiz(assinado.decode("utf-8")).slug]
    raiz = etree.fromstring(assinado, etree.XMLParser(resolve_entities=False, no_network=True))
    if modelo == "57" and raiz.tag == cte_autorizacao.TAG_CTE_SIMP:
        return PERFIL_CTE_SIMPLIFICADO
    return perfil_de(modelo)


__all__ = [
    "CSTAT_DUPLICIDADE",
    "NUCLEO",
    "PERFIL_CTE_SIMPLIFICADO",
    "PERFIS",
    "PERFIS_BPE",
    "PerfilTransmissao",
    "RetornoTransmissao",
    "perfil_de",
    "perfil_do_documento",
    "prova_da_chave",
]
