"""CT-e (57) e CT-e OS (67) em contingência: a SVC que atende a UF e o EPEC do CT-e.

Fontes: MOC CT-e 4.00 Visão Geral §4.6.5, §6.1 e §11; Anexo I; página "Relação de Serviços Web" do Portal
Nacional do CT-e (`sources/oficiais/cte-distdfe-2026-12-13/cte-portal-webservices-producao.aspx`).

**Endpoint da SVC.** A página oficial publica um bloco só para "Sefaz Virtual Rio Grande do Sul - (SVRS) e Sefaz
Virtual de Contingência do RS (SVC-RS)" e outro para "Sefaz Virtual São Paulo - (SVSP) e Sefaz Virtual de
Contingência de SP (SVC-SP)": a SVC atende nos endereços da SEFAZ virtual. Por isso o endereço sai da tabela
`webservices_sefaz` pela coluna `autorizador` (`SVRS`/`SVSP`), sem URL no código.

**SVC em operação.** "Identificação que a SVC-XX foi ativada pela SEFAZ de origem da sua circunscrição, conforme
resultado do Web Service de Consulta Status do Serviço" (§11.3.3). A consulta vai à SVC com o `cUF` do emitente; a
SVC ativada para a UF responde `113` ("Serviço SVC em operação", §4.6.5, regra M04) e a desativada `114` (M05). Só
o `113` libera a emissão: nada é gerado nem gravado antes disso.

**EPEC (tpEmis 4, só modelo 57).** O evento 110113 vai à SVC que atende a UF (§11.2 d) e §11.3.4; "Eventos EPEC
somente serão aceitos em SVC", regra O02) com os dados do próprio CT-e (§6.1) e `nSeqEvento` 1 (O01). O registro é
`cStat 136` ("homologação do evento não vinculado", §11.3.4); `631` (duplicidade, §5 N16) quer dizer que o EPEC
já está registrado — repetir o envio depois de uma queda é seguro. Retorno de outra chave ou de outro `tpAmb` não
registra nada.
"""

from __future__ import annotations

import uuid

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import regras
from app.contingencia import servico as contingencia
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import consulta as cte_consulta
from app.cte import evento, evento_retorno
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from notasbr.chave import ChaveAcesso, codigo_uf

NS = {"c": "http://www.portalfiscal.inf.br/cte"}

#: SEFAZ virtual cujos endereços a SVC usa (página "Relação de Serviços Web" do portal CT-e).
AUTORIZADOR_DA_SVC = {"SVC-RS": "SVRS", "SVC-SP": "SVSP"}
#: Consulta Status na SVC: "Serviço SVC em operação" (MOC CT-e 4.00 §4.6.5, regra M04).
CSTAT_SVC_EM_OPERACAO = "113"
#: EPEC registrado: "homologação do evento não vinculado (cStat=136)" (MOC CT-e 4.00 §11.3.4).
CSTAT_EPEC_REGISTRADO = "136"
#: `toma` → grupo com os dados do tomador: a pessoa do CT-e (`toma3`) ou o próprio `toma4` (leiaute 4.00).
GRUPO_DO_TOMADOR = {
    "0": "c:rem",
    "1": "c:exped",
    "2": "c:receb",
    "3": "c:dest",
    "4": "c:ide/c:toma4",
}


async def url_da_svc(
    sessao: AsyncSession, *, svc: str, modelo: str, ambiente: str, servico: ServicoSefaz
) -> str:
    """Endereço do serviço na SVC (o da SEFAZ virtual que a abriga); sem linha, 501 `TRANSMISSAO_NAO_DISPONIVEL`."""
    autorizador = AUTORIZADOR_DA_SVC[svc]
    url: str | None = await sessao.scalar(
        select(WebserviceSefaz.url)
        .where(
            WebserviceSefaz.autorizador == autorizador,
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
        .limit(1)
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {servico.value} da {svc} ({autorizador}) para o modelo {modelo}, tpAmb {ambiente}",
        )
    return url


async def exigir_svc_em_operacao(
    sessao: AsyncSession,
    transporte: TransporteSOAP,
    *,
    svc: str,
    uf: str,
    modelo: str,
    ambiente: str,
) -> None:
    """Consulta o status na SVC com o `cUF` do emitente e só segue com `113` (§11.3.3; §4.6.5, M04)."""
    url = await url_da_svc(
        sessao, svc=svc, modelo=modelo, ambiente=ambiente, servico=ServicoSefaz.CTE_STATUS
    )
    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(svc, "status"),
            lambda: cte_consulta.consultar_status(
                ClienteSefaz(transporte), url=url, cuf=codigo_uf(uf), ambiente=ambiente
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para a {svc}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"a {svc} recusou a consulta de status ({exc}); nada foi emitido",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"a {svc} não respondeu ao status; nada foi emitido",
        ) from exc
    if resposta.cstat != CSTAT_SVC_EM_OPERACAO:
        motivo = resposta.texto("xMotivo") or ""
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=(
                f"a {svc} não está em operação para {uf.upper()} (cStat {resposta.cstat or 'ausente'}: {motivo}); "
                "nada foi emitido — a SVC só recebe o CT-e ativada pela SEFAZ de origem (cStat 113, MOC CT-e 4.00 "
                "§11.3.3 e §4.6.5)"
            ),
            motivo=motivo or None,
        )


def _valor(no: etree._Element, caminho: str) -> str:
    """Texto do caminho, ou vazio. Campo obrigatório no CT-e já validado no XSD sempre existe."""
    return str(no.xpath(f"string({caminho})", namespaces=NS))


def _opcional(no: etree._Element, caminho: str) -> str | None:
    return no.findtext(caminho, namespaces=NS)


def dados_do_epec(cte_assinado: bytes, *, justificativa: str) -> evento.DadosEPEC:
    """Os campos do `evEPECCTe` lidos do CT-e assinado (MOC §6.1): o CT-e transmitido depois tem de repeti-los.

    O CT-e chega aqui validado no XSD, que exige `toma3` ou `toma4` e o grupo `ICMS`. Tomador que aponta para uma
    pessoa ausente do CT-e (remetente, expedidor ou recebedor não informados) é recusado: o EPEC exige o
    documento e a UF do tomador (IP11 a IP13).
    """
    inf = etree.fromstring(cte_assinado)[0]  # `infCte`: o primeiro filho de `CTe` no XSD
    toma = _valor(inf, "c:ide/*[self::c:toma3 or self::c:toma4]/c:toma")
    tomador = inf.find(GRUPO_DO_TOMADOR[toma], NS)
    if tomador is None:
        raise evento.ErroEventoCTe(
            f"o EPEC exige os dados do tomador (toma {toma}) no próprio CT-e (MOC CT-e 4.00 §6.1, IP09 a IP14)"
        )
    # IP05: "Valor do ICMS: vICMS, vICMSRet ou vICMSOutraUF" — o grupo do ICMS traz no máximo um deles.
    icms = inf.xpath(
        "c:imp/c:ICMS/*/*[self::c:vICMS or self::c:vICMSSTRet or self::c:vICMSOutraUF]/text()",
        namespaces=NS,
    )
    return evento.DadosEPEC(
        justificativa=justificativa,
        valor_icms=str(icms[0]) if icms else "0.00",
        valor_prestacao=_valor(inf, "c:vPrest/c:vTPrest"),
        valor_carga=_valor(inf, "c:infCTeNorm/c:infCarga/c:vCarga"),
        toma=toma,
        uf_tomador=_valor(tomador, ".//c:UF"),
        cnpj_tomador=_opcional(tomador, "c:CNPJ"),
        cpf_tomador=_opcional(tomador, "c:CPF"),
        ie_tomador=_opcional(tomador, "c:IE"),
        modal=_valor(inf, "c:ide/c:modal"),
        uf_inicio=_valor(inf, "c:ide/c:UFIni"),
        uf_fim=_valor(inf, "c:ide/c:UFFim"),
        tipo_cte=_valor(inf, "c:ide/c:tpCTe"),
        dh_emi=_valor(inf, "c:ide/c:dhEmi"),
    )


def epec_assinado(cte_assinado: bytes, *, justificativa: str, certificado: object) -> bytes:
    """`eventoCTe` do EPEC com os dados do CT-e, assinado e validado nos dois XSD (genérico e `evEPECCTe`).

    Levanta `ErroEventoCTe` (`ErroLeiauteEventoCTe` fora do XSD) sem tocar o banco: quem emite monta o evento
    **antes** de gravar o CT-e, e um CT-e que não dá EPEC não é emitido.
    """
    raiz = etree.fromstring(cte_assinado)
    chave = ChaveAcesso.parse(_valor(raiz, "c:infCte/@Id")[3:])
    return evento.assinar(
        evento.montar_epec(
            chave=chave.valor,
            cnpj=chave.cnpj,
            dados=dados_do_epec(cte_assinado, justificativa=justificativa),
            ambiente=_valor(raiz, "c:infCte/c:ide/c:tpAmb"),
        ),
        certificado,
    )


async def registrar_epec(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    ator: str,
    linha: DocumentoContingencia,
    evento_assinado: bytes,
    transporte: TransporteSOAP,
) -> None:
    """Envia o EPEC (`epec_assinado`) à SVC da UF e anota o resultado, com os erros do catálogo.

    Queda (504) e SOAP Fault (502) gravam o que já existe — o CT-e e a linha sem EPEC — e mandam repetir
    `POST /v1/contingencia/{chave}/epec` (631 = já registrado).
    """
    svc, _tp = regras.svc_da_uf(linha.modelo, linha.uf)
    url = await url_da_svc(
        sessao,
        svc=svc,
        modelo=linha.modelo,
        ambiente=linha.ambiente,
        servico=ServicoSefaz.CTE_RECEPCAO_EVENTO,
    )
    repetir = f"POST /v1/contingencia/{linha.chave}/epec"
    try:
        resposta = await evento.enviar_evento(
            ClienteSefaz(transporte), url=url, evento_assinado=evento_assinado
        )
    except ErroSefazDefinitivo as exc:
        await sessao.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"a {svc} recusou o EPEC ({exc}); nada foi registrado",
            motivo=str(exc),
            proxima_acao=f"corrija a causa e repita {repetir}",
        ) from exc
    except ErroTransporte as exc:
        await sessao.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"a {svc} não respondeu ao EPEC; o CT-e está gravado sem EPEC",
            proxima_acao=f"repita {repetir} (631 = já registrado)",
        ) from exc
    resultado = evento_retorno.interpretar_retorno(resposta.elemento)
    # `chCTe` e `tpAmb` do retorno: ausentes não divergem; presentes e diferentes não provam este EPEC.
    aceito = (
        (resultado.cstat == CSTAT_EPEC_REGISTRADO or resultado.duplicado)
        and resultado.chave in (None, linha.chave)
        and resultado.ambiente in (None, linha.ambiente)
    )
    contingencia.anotar_epec(
        linha,
        aceito=aceito,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        registrado_em=contingencia.instante_do_registro(resultado.registrado_em),
    )
    await auditoria.registrar(
        sessao,
        acao="contingencia.epec",
        recurso_tipo=TipoDocumento.CTE.value,
        recurso_id=linha.chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado=linha.status,
        detalhe={
            "chave": linha.chave,
            "autorizador": svc,
            "cstat": linha.epec_cstat,
            "protocolo": linha.epec_protocolo,
        },
    )


__all__ = [
    "AUTORIZADOR_DA_SVC",
    "CSTAT_EPEC_REGISTRADO",
    "CSTAT_SVC_EM_OPERACAO",
    "dados_do_epec",
    "epec_assinado",
    "exigir_svc_em_operacao",
    "registrar_epec",
    "url_da_svc",
]
