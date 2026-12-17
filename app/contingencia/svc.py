"""NF-e emitida na SVC: para onde vão a consulta e o cancelamento dessa chave.

MOC 7.0 Anexo III §2.1.3.4: a SVC atende, para a NF-e **que ela mesma autorizou**, a consulta da situação (f) e o
cancelamento 110111 (c); CC-e e outros eventos (d) e inutilização (e) ela não atende, e o ambiente normal da UF
continua sendo o destino deles. A NF-e autorizada na SVC leva `tpEmis` 6 (SVC-AN) ou 7 (SVC-RS) na posição 35 da
chave, então a chave basta para saber quem a autorizou. Perguntar ao autorizador normal, que é justamente o que
está fora do ar quando se usa a SVC, devolveria erro ou "não consta".

Uma função só decide o endereço e o circuito para consulta e evento: quem chama pergunta `destino_da_chave` e, se vier
`None`, segue o caminho normal sem mudar nada.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

MODELO_NFE = "55"
#: `tpEmis` da chave (posição 35) -> SVC que autorizou, por modelo. Regra única para todo documento com SVC:
#: NF-e 6/7 (MOC 7.0 Anexo III §2.1.3) e CT-e/CT-e OS 7/8 (MOC CT-e 4.00 §11.3.3). NFC-e e MDF-e não têm SVC.
SVC_POR_MODELO = {
    MODELO_NFE: {"6": "SVC-AN", "7": "SVC-RS"},
    "57": {"7": "SVC-RS", "8": "SVC-SP"},
    "67": {"7": "SVC-RS", "8": "SVC-SP"},
}
#: Serviço do ambiente normal -> o mesmo serviço na SVC. O que não está aqui a SVC não atende (Anexo III §2.1.3.4).
NA_SVC = {
    ServicoSefaz.NFE_CONSULTA_PROTOCOLO: ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC,
    ServicoSefaz.NFE_RECEPCAO_EVENTO: ServicoSefaz.NFE_RECEPCAO_EVENTO_SVC,
}


@dataclass(frozen=True, slots=True)
class DestinoSvc:
    """Endereço na SVC e o nome dela, que também é a chave do circuito (`chave_sefaz(svc, ...)`)."""

    url: str
    svc: str


def svc_da_chave(chave: str) -> str | None:
    """SVC que autorizou o documento, pelo modelo e pelo `tpEmis` da chave; `None` no autorizador normal, em modelo
    sem SVC ou em chave fora do formato."""
    if len(chave) != 44 or not (chave.isascii() and chave.isdigit()):
        return None
    return SVC_POR_MODELO.get(chave[20:22], {}).get(chave[34])


async def url_na_svc(
    db: AsyncSession, *, svc: str, uf: str, ambiente: str, servico: ServicoSefaz, rotulo: str
) -> str:
    """Endpoint da SVC para a UF. Sem linha, ou com linha de **outra** SVC para a UF no ambiente, é 501 com o motivo.

    A UF não é atendida pela mesma SVC em produção e em homologação em todos os casos (PI: SVC-AN em produção,
    SVC-RS em homologação, nas páginas oficiais): a linha diz quem atende, e `tpEmis` de outra SVC não vai ao endereço
    errado. Linha **sem** `autorizador` não pode ser conferida e é recusada também: nenhuma carga anterior trouxe linha
    destes serviços, então não há compatibilidade a manter (a carga atual sempre grava o `autorizador`).
    """
    achado = (
        await db.execute(
            select(WebserviceSefaz.url, WebserviceSefaz.autorizador).where(
                WebserviceSefaz.uf == uf.upper(),
                WebserviceSefaz.modelo == MODELO_NFE,
                WebserviceSefaz.ambiente == ambiente,
                WebserviceSefaz.servico == servico,
            )
        )
    ).one_or_none()
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {rotulo} para {uf.upper()} (modelo 55, tpAmb {ambiente})",
        )
    url, autorizador = achado
    if autorizador is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"a linha de {rotulo} para {uf.upper()} (tpAmb {ambiente}) não diz qual SVC a atende, e o "
                "endereço não é usado sem essa conferência: recarregue os endereços "
                "(python -m scripts.importar_catalogo data/endpoints_nfe_oficial.json --aplicar)"
            ),
        )
    if autorizador != svc:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"a UF {uf.upper()} é atendida pela {autorizador} no tpAmb {ambiente} (página oficial de "
                f"Relação de Serviços Web), não pela {svc}: {rotulo} não é enviado ao endereço de outra SVC"
            ),
        )
    return url


async def destino_da_chave(
    db: AsyncSession, *, chave: str, uf: str, ambiente: str, servico: ServicoSefaz
) -> DestinoSvc | None:
    """Destino na SVC da consulta ou do evento de cancelamento de `chave`; `None` se não é NF-e da SVC.

    `servico` é o serviço do ambiente normal (`NFE_CONSULTA_PROTOCOLO` ou `NFE_RECEPCAO_EVENTO`).
    """
    # Os serviços daqui são da NF-e: CT-e e CT-e OS da SVC vão por `app.contingencia.cte`.
    svc = svc_da_chave(chave) if chave[20:22] == MODELO_NFE else None
    if svc is None:
        return None
    url = await url_na_svc(
        db,
        svc=svc,
        uf=uf,
        ambiente=ambiente,
        servico=NA_SVC[servico],
        rotulo=f"{_NOME[servico]} na {svc} (NF-e autorizada pela SVC, tpEmis {chave[34]})",
    )
    return DestinoSvc(url=url, svc=svc)


_NOME = {
    ServicoSefaz.NFE_CONSULTA_PROTOCOLO: "consulta da situação",
    ServicoSefaz.NFE_RECEPCAO_EVENTO: "cancelamento",
}

__all__ = ["DestinoSvc", "destino_da_chave", "svc_da_chave", "url_na_svc"]
