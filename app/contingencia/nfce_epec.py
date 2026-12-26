"""EPEC da NFC-e (tpEmis 4), só em São Paulo: evento, envio ao serviço próprio da SEFAZ-SP e o que falta na fonte.

Fontes (`sources/oficiais/nfce-epec-sp-2026-12-15/`, manifesto `F-SP-NFCE-*`):

- NT 2014.003 v1.01 (SEFAZ-SP): leiaute (§03.2/§03.3), regras (§03.9), sucesso só com `136` (§03.10), DANFE
  (§03.1 e §03.1a D), controle de pendência e bloqueio (§04), regularização com a mesma chave (§05.1);
- pacote "Evento EPEC NFC-e" PL 1.01 (XSD `eventoEPEC_v0.01`), instalado em `src/notasbr/schemas/nfe-epec-nfce-0.01/`;
- página "WebServices" da NFC-e no portal da SEFAZ-SP: os endereços do RecepcaoEPEC e do EPECStatusServico,
  transcritos como estão em `data/nfce_epec_sp.json`.

Só SP: a modalidade é "a critério da UF" (MOC 7.0 Anexo I, regra B22-60, rejeição 714) e só a SEFAZ-SP a mantém
(NT 2016.002 v1.61). As demais UFs seguem recusadas no pedido (`app.nfe.pedido`).

**O que a fonte não resolve, e por isso a transmissão recusa com o motivo** (nada é completado por conta própria):

1. três dos quatro endereços terminam em `.asm` na página (RecepcaoEPEC nos dois ambientes e EPECStatusServico em
   produção): provável `.asmx` cortado, mas não se completa endereço;
2. namespace e action do Web Service: a NT diz só que o endereço "deve ser informado pela UF" (§03.1a A) e a página
   não publica WSDL;
3. a NT cita o `nfeCabecMsg` no SOAP Header (§03.7, rejeições 242/409/411), que a NF-e 4.00 eliminou (MOC 7.0
   §4.4.1) e o envelope do motor não leva;
4. status do serviço: o rótulo na página é "NfeStatusServico2" (geração 3.10) e o schema dessa consulta não está no
   repositório.

`SERVICO_RECEPCAO` fica `None` enquanto 2 e 3 não tiverem fonte: é o ponto em que a definição SOAP entra quando
chegar. Os testes o preenchem com um dublê para exercitar o fluxo inteiro com transporte simulado.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from lxml import etree
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import servico as contingencia
from app.core import xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi
from app.core.servicos_soap import ServicoSoap
from app.db.models.contingencia import STATUS_AUTORIZADA, DocumentoContingencia
from app.nfe import epec
from app.nfe.pedido import _extrair_chave
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

RAIZ = Path(__file__).resolve().parents[2]
ARQUIVO_ENDERECOS = RAIZ / "data" / "nfce_epec_sp.json"
NS = {"n": "http://www.portalfiscal.inf.br/nfe"}
UF_EPEC = "SP"
RECEPCAO = "RecepcaoEPEC"
STATUS = "EPECStatusServico"

PENDENCIA_WSDL = (
    "namespace e action do Web Service {servico} da SEFAZ-SP: a NT 2014.003 só diz que o endereço é informado pela "
    "UF (§03.1a A) e a página de WebServices não publica WSDL"
)
PENDENCIA_CABECALHO = (
    "SOAP Header nfeCabecMsg (cUF e versaoDados) citado pela NT 2014.003 §03.7: o envelope 4.00 não o leva (MOC 7.0 "
    "§4.4.1) e a SEFAZ-SP não diz se o serviço de EPEC ainda o exige"
)
PENDENCIA_LEIAUTE_STATUS = (
    "leiaute da consulta de status do EPEC (rotulada 'NfeStatusServico2' na página, geração 3.10): o schema não está "
    "no repositório"
)

#: Definição SOAP do RecepcaoEPEC. `None` até namespace, action e cabeçalho terem fonte (pendências 2 e 3).
SERVICO_RECEPCAO: ServicoSoap | None = None


def _carregar() -> dict[tuple[str, str], str]:
    dados = json.loads(ARQUIVO_ENDERECOS.read_text(encoding="utf-8"))
    return {(item["servico"], item["ambiente"]): item["url_na_fonte"] for item in dados["servicos"]}


#: (serviço, tpAmb) -> URL exatamente como está na página oficial.
ENDERECOS: dict[tuple[str, str], str] = _carregar()


def pendencias(servico: str, ambiente: str) -> list[str]:
    """O que impede usar o serviço no ambiente, com a fonte; lista vazia = pode transmitir."""
    url = ENDERECOS[(servico, ambiente)]
    faltas: list[str] = []
    if not url.endswith(".asmx"):
        faltas.append(
            f"endereço do {servico} (tpAmb {ambiente}) termina em '.{url.rsplit('.', 1)[-1]}' na página oficial da "
            f"SEFAZ-SP ({url}); provável '.asmx' cortado, que não se completa"
        )
    if servico == STATUS:
        faltas += [PENDENCIA_WSDL.format(servico=servico), PENDENCIA_LEIAUTE_STATUS]
    elif SERVICO_RECEPCAO is None:
        faltas += [PENDENCIA_WSDL.format(servico=servico), PENDENCIA_CABECALHO]
    return faltas


def exigir_transmissivel(ambiente: str, servico: str = RECEPCAO) -> str:
    """URL do serviço, ou 501 `TRANSMISSAO_NAO_DISPONIVEL` com as pendências da fonte."""
    faltas = pendencias(servico, ambiente)
    if faltas:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"o {servico} da SEFAZ-SP (EPEC da NFC-e) não pode ser usado: "
            + "; ".join(faltas),
            pendencias=faltas,
        )
    return ENDERECOS[(servico, ambiente)]


async def exigir_sem_epec_vencido(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, cnpj: str, agora: datetime | None = None
) -> None:
    """EPEC de NFC-e do emitente pendente além do prazo: a SEFAZ-SP bloqueia novos EPEC (NT 2014.003 §04.2 A).

    Recusa antes de gastar número, com as chaves que precisam ser transmitidas (o desbloqueio vem com a
    conciliação, §04.2 B).
    """
    momento = agora or datetime.now(UTC)
    vencidos = (
        await sessao.scalars(
            select(DocumentoContingencia.chave)
            .where(
                DocumentoContingencia.tenant_id == tenant_id,
                DocumentoContingencia.modelo == "65",
                DocumentoContingencia.tp_emis == "4",
                DocumentoContingencia.status != STATUS_AUTORIZADA,
                # O 485 diz que a SEFAZ tem o EPEC desta numeração, sem devolver o protocolo: também bloqueia.
                or_(
                    DocumentoContingencia.epec_protocolo.is_not(None),
                    DocumentoContingencia.epec_cstat == epec.CSTAT_EPEC_DUPLICIDADE_DE_NUMERO,
                ),
                DocumentoContingencia.prazo_transmissao < momento,
                DocumentoContingencia.chave.like(f"______{cnpj}%"),
            )
            .order_by(DocumentoContingencia.chave)
        )
    ).all()
    if vencidos:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"há {len(vencidos)} EPEC de NFC-e pendente(s) de conciliação além do prazo: a SEFAZ-SP bloqueia "
                "novos EPEC do emitente (NT 2014.003 §04.2 A, rejeição 142)"
            ),
            pendentes=list(vencidos),
            proxima_acao="transmita essas NFC-e em POST /v1/contingencia/{chave}/transmitir",
        )


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    valores = raiz.xpath(f"{caminho}/text()", namespaces=NS)
    return str(valores[0]).strip() if valores else None


def montar(assinada: bytes, *, id_lote: str, certificado: object) -> bytes:
    """`envEvento` do EPEC com os dados da própria NFC-e (NT 2014.003 §03.1), assinado e validado no XSD oficial.

    Destinatário: vai quando a NFC-e o identifica (§05.1, "mesmos dados do destinatário (se houver)"). A UF é a do
    endereço dele; sem endereço, a do emitente, porque a NFC-e é operação interna (MOC 7.0 Anexo IV §4, idDest 1);
    estrangeiro vai com "EX" (NT §03.2, P27).
    """
    raiz = etree.fromstring(assinada, xml_seguro.parser_endurecido())
    chave = _extrair_chave(assinada)
    uf = _texto(raiz, "//n:emit/n:enderEmit/n:UF") or ""
    dest_cnpj = _texto(raiz, "//n:dest/n:CNPJ")
    dest_cpf = _texto(raiz, "//n:dest/n:CPF")
    dest_estrangeiro = _texto(raiz, "//n:dest/n:idEstrangeiro")
    dest_uf = None
    if dest_estrangeiro:
        dest_uf = "EX"
    elif dest_cnpj or dest_cpf:
        dest_uf = _texto(raiz, "//n:dest/n:enderDest/n:UF") or uf
    evento = epec.montar_evento_nfce(
        chave=chave,
        cnpj=_texto(raiz, "//n:emit/n:CNPJ") or "",
        uf=uf,
        ie=_texto(raiz, "//n:emit/n:IE") or "",
        valor_nf=_texto(raiz, "//n:total/n:ICMSTot/n:vNF") or "0",
        valor_icms=_texto(raiz, "//n:total/n:ICMSTot/n:vICMS") or "0",
        ambiente=_texto(raiz, "//n:ide/n:tpAmb") or "",
        dh_emi=_texto(raiz, "//n:ide/n:dhEmi") or "",
        dest_uf=dest_uf,
        dest_cnpj=dest_cnpj,
        dest_cpf=dest_cpf,
        dest_id_estrangeiro=dest_estrangeiro,
        dh_evento=dh_emi(datetime.now(UTC)),
    )
    return epec.assinar_env_evento(
        epec.montar_env_evento((evento,), id_lote=id_lote, versao=epec.VERSAO_NFCE),
        certificado,
        pasta=epec.PASTA_NFCE,
        arquivo=epec.ARQUIVO_ENVELOPE_NFCE,
    )


def anotar(linha: DocumentoContingencia, resultado: epec.ResultadoEPEC) -> None:
    """Desfecho do EPEC da NFC-e na linha. Só `136` da chave enviada registra (NT 2014.003 §03.10).

    `485` (duplicidade de numeração): o EPEC da numeração já existe na SEFAZ, mas sem o protocolo nesta resposta;
    a linha fica pendente, sem EPEC registrado e sem virar recusa. `142` traz as chaves pendentes no motivo.
    """
    cstat = resultado.cstat_evento or resultado.cstat_lote
    motivo = resultado.motivo_evento or resultado.motivo_lote
    if (
        resultado.cstat_evento in epec.CSTAT_EPEC_NFCE_ACEITO
        or resultado.cstat_evento == epec.CSTAT_EPEC_DUPLICIDADE_DE_NUMERO
    ):
        # 136 e 485 só valem com lote processado e chave, tipo, sequência e ambiente vindos e iguais ao enviado.
        falta = resultado.divergencia(chave=linha.chave, ambiente=linha.ambiente)
        if falta is not None:
            contingencia.anotar_epec_a_confirmar(linha, cstat=cstat, motivo=motivo, falta=falta)
            return
    if resultado.cstat_evento in epec.CSTAT_EPEC_NFCE_ACEITO:
        contingencia.anotar_epec(
            linha,
            aceito=True,
            cstat=cstat,
            motivo=motivo,
            protocolo=resultado.protocolo,
            registrado_em=contingencia.instante_do_registro(resultado.dh_registro),
        )
    elif resultado.cstat_evento == epec.CSTAT_EPEC_DUPLICIDADE_DE_NUMERO:
        contingencia.anotar_epec(
            linha,
            aceito=True,
            cstat=cstat,
            motivo=(
                f"{motivo or 'duplicidade de numeração do EPEC'}: a SEFAZ já tem EPEC para esta numeração e a "
                "resposta não traz o protocolo; consulte a situação da NFC-e (NT 2014.003 §05.4, cStat 124)"
            ),
            protocolo=None,
        )
    else:
        if resultado.pendentes:
            motivo = (
                f"{motivo or ''}; EPEC pendentes de conciliação: {', '.join(resultado.pendentes)}"
            )
        contingencia.anotar_epec(linha, aceito=False, cstat=cstat, motivo=motivo, protocolo=None)


#: Roda entre a resposta da rede e a gravação na linha (a trava volta e a linha é relida).
AntesDeAnotar = Callable[[epec.ResultadoEPEC], Awaitable[None]]


async def sem_preparo(_resultado: epec.ResultadoEPEC) -> None:
    """Quem chama já cuida da trava."""


async def registrar(
    linha: DocumentoContingencia,
    *,
    assinada: bytes,
    certificado: object,
    transporte: TransporteSOAP,
    antes_de_anotar: AntesDeAnotar = sem_preparo,
) -> epec.ResultadoEPEC:
    """Envia o EPEC ao RecepcaoEPEC da SEFAZ-SP e anota.

    Quem chama (`app.contingencia.nfe.registrar_epec_da_nfe`) não reenvia EPEC já registrado: a SEFAZ responderia 485,
    que não traz o protocolo e não pode apagar o que está gravado.
    """
    url = exigir_transmissivel(linha.ambiente)
    # Inalcançável sem a definição SOAP: `exigir_transmissivel` recusa antes (pendências 2 e 3).
    assert SERVICO_RECEPCAO is not None
    numero = (
        _texto(etree.fromstring(assinada, xml_seguro.parser_endurecido()), "//n:ide/n:nNF") or "1"
    )
    pedido = montar(assinada, id_lote=numero, certificado=certificado)
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=pedido, servico=SERVICO_RECEPCAO
    )
    resultado = epec.interpretar_retorno(resposta.elemento)
    await antes_de_anotar(resultado)
    anotar(linha, resultado)
    return resultado


__all__ = [
    "ENDERECOS",
    "PENDENCIA_CABECALHO",
    "PENDENCIA_LEIAUTE_STATUS",
    "PENDENCIA_WSDL",
    "RECEPCAO",
    "SERVICO_RECEPCAO",
    "STATUS",
    "UF_EPEC",
    "anotar",
    "exigir_sem_epec_vencido",
    "exigir_transmissivel",
    "montar",
    "pendencias",
    "registrar",
]
