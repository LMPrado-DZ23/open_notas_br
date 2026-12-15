"""Dados comuns aos testes da rota de eventos RTC: chave da NF-e e retorno SOAP do autorizador (transporte falso)."""

from __future__ import annotations

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"
CNPJ = "11222333000181"


def retorno_evento(*, cstat: str = "135", tipo: str = "112110") -> bytes:
    """Envelope SOAP: o `ClienteSefaz` desenvelopa; corpo cru vira erro de transporte."""
    interno = (
        f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
        "<verAplic>AN</verAplic><cOrgao>52</cOrgao><cStat>128</cStat>"
        "<xMotivo>Lote de Evento Processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
        "<cOrgao>52</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo>"
        f"<chNFe>{CHAVE}</chNFe><tpEvento>{tipo}</tpEvento>"
        "<nSeqEvento>1</nSeqEvento><nProt>152260000000009</nProt>"
        "</infEvento></retEvento></retEnvEvento>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno.encode()
        + b"</soap:Body></soap:Envelope>"
    )


#: NT 2026.011 v1.00, 2.1: os eventos da reforma (menos o 211122) são autorizados na SVRS.
URL_SVRS = {
    "1": "https://producao.svrs.invalida/ws/recepcaoevento",
    "2": "https://homologacao.svrs.invalida/ws/recepcaoevento",
}


async def endpoints_svrs(sessao_db, ambientes: tuple[str, ...] = ("1", "2")) -> None:
    """Linhas `NFeRecepcaoEvento` com `autorizador='SVRS'` (UF RS, servida pela SVRS), uma por ambiente."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
    from sqlalchemy import delete

    await sessao_db.execute(
        delete(WebserviceSefaz).where(
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
            WebserviceSefaz.autorizador == "SVRS",
        )
    )
    for ambiente in ambientes:
        sessao_db.add(
            WebserviceSefaz(
                uf="RS",
                ambiente=ambiente,
                servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
                url=URL_SVRS[ambiente],
                versao_soap="1.2",
                versao_layout="1.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()
