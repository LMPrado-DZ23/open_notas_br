"""CT-e (57) e CT-e OS (67) na SVC: o endereço da SVC que atende a UF e a confirmação de que ela está em operação.

Fontes: MOC CT-e 4.00 Visão Geral §4.6.5 e §11.3.3; página "Relação de Serviços Web" do Portal Nacional do CT-e
(`sources/oficiais/cte-distdfe-2026-12-13/cte-portal-webservices-producao.aspx`).

**Endpoint da SVC.** A página oficial publica um bloco só para "Sefaz Virtual Rio Grande do Sul - (SVRS) e Sefaz
Virtual de Contingência do RS (SVC-RS)" e outro para "Sefaz Virtual São Paulo - (SVSP) e Sefaz Virtual de
Contingência de SP (SVC-SP)": a SVC atende nos endereços da SEFAZ virtual. Por isso o endereço sai da tabela
`webservices_sefaz` pela coluna `autorizador` (`SVRS`/`SVSP`), sem URL no código.

**SVC em operação.** "Identificação que a SVC-XX foi ativada pela SEFAZ de origem da sua circunscrição, conforme
resultado do Web Service de Consulta Status do Serviço" (§11.3.3). A consulta vai à SVC com o `cUF` do emitente; a
SVC ativada para a UF responde `113` ("Serviço SVC em operação", §4.6.5, regra M04) e a desativada `114` (M05). Só
o `113` libera a emissão: nada é gerado nem gravado antes disso.

**Consulta e cancelamento.** O documento autorizado na SVC é consultado nela "a qualquer tempo, independente da SVC
estar ativa para recepção" (MOC CT-e 4.00 §4.5.6), e o cancelamento na SVC só atinge o que ela autorizou (§6.2.1). A
SVC recusa os demais eventos (regra N09, 530): a carta de correção vai ao autorizador normal.

O EPEC do CT-e (evento 110113 na SVC) deixou de ser aceito com a NT CT-e 2026.004 v1.02 §6 (rejeição 629); a
contingência sem autorização prévia do CT-e e do CT-e OS é o off-line (tpEmis 2), regularizado por
`/v1/contingencia` como o do MDF-e.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import consulta as cte_consulta
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from notasbr.chave import codigo_uf

#: SEFAZ virtual cujos endereços a SVC usa (página "Relação de Serviços Web" do portal CT-e).
AUTORIZADOR_DA_SVC = {"SVC-RS": "SVRS", "SVC-SP": "SVSP"}
#: Consulta Status na SVC: "Serviço SVC em operação" (MOC CT-e 4.00 §4.6.5, regra M04).
CSTAT_SVC_EM_OPERACAO = "113"
_SVC_DO_TPEMIS = {"7": "SVC-RS", "8": "SVC-SP"}


def svc_da_chave(chave: str) -> str | None:
    """SVC que autorizou o CT-e ou CT-e OS, pelo modelo e pelo `tpEmis` da chave; `None` no autorizador normal."""
    return _SVC_DO_TPEMIS.get(chave[34]) if chave[20:22] in {"57", "67"} else None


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


__all__ = [
    "AUTORIZADOR_DA_SVC",
    "CSTAT_SVC_EM_OPERACAO",
    "exigir_svc_em_operacao",
    "svc_da_chave",
    "url_da_svc",
]
