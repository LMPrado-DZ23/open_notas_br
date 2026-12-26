"""Dados de teste compartilhados do CT-e OS (modelo 67).

Um lugar só para o pedido de exemplo: domínio, borda HTTP e rotas usam o mesmo caso, e um ajuste de leiaute
não precisa ser repetido em quatro arquivos.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from notasbr.chave import montar_chave

NS = "http://www.portalfiscal.inf.br/cte"
CNPJ = "11222333000181"
FUSO = timezone(timedelta(hours=-3))
EMISSAO = datetime(2026, 11, 26, 12, 0, tzinfo=FUSO)


def chave_os(*, numero: int = 1, serie: int = 1, c_uf: str = "52", tp_emis: str = "1") -> str:
    return montar_chave(
        c_uf=c_uf,
        aamm="2611",
        cnpj=CNPJ,
        modelo="67",
        serie=str(serie),
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


CHAVE = chave_os()


def chave_bpe(**mudar: str) -> str:
    """Chave de BP-e (modelo 63) com DV certo, para `infDocRef/chBPe`."""
    partes = {
        "c_uf": "52",
        "aamm": "2611",
        "cnpj": CNPJ,
        "modelo": "63",
        "serie": "1",
        "numero": "7",
        "tp_emis": "1",
        "c_nf": "12345678",
        **mudar,
    }
    return montar_chave(**partes)


CHAVE_BPE = chave_bpe()


def gtves(valor: str = "1000.00", *, aamm: str = "2611") -> list[dict[str, Any]]:
    """`infGTVe` do pedido v1: obrigatório no transporte de valores (927), somando o valor da prestação (899)."""
    return [
        {
            "chave": chave_bpe(modelo="64", aamm=aamm),
            "componentes": [{"tipo": "1", "valor": valor}],
        }
    ]


def endereco(**extra: Any) -> dict[str, Any]:
    base = {
        "logradouro": "RUA A",
        "numero": "100",
        "bairro": "CENTRO",
        "municipio_ibge": "5208707",
        "municipio": "GOIANIA",
        "uf": "GO",
    }
    base.update(extra)
    return base


def pedido(**extra: Any) -> dict[str, Any]:
    """Pedido HTTP de transporte de pessoas interestadual GO -> DF, válido no XSD e nas regras locais."""
    base: dict[str, Any] = {
        "numero": 1,
        "serie": 1,
        "chave": CHAVE,
        "tipo_servico": "6",
        "cfop": "6357",
        "natureza_operacao": "PRESTACAO DE SERVICO DE TRANSPORTE DE PESSOAS",
        "data_emissao": "2026-11-26T12:00:00-03:00",
        "ind_ie_tomador": "1",
        "emitente": {
            "cnpj": CNPJ,
            "ie": "123456789",
            "nome": "TRANSPORTADORA TESTE",
            "crt": "3",
            "endereco": endereco(cep="74000000"),
        },
        "tomador": {
            "cnpj": CNPJ,
            "ie": "123456789",
            "nome": "TOMADOR TESTE",
            "endereco": endereco(),
        },
        "inicio": {"municipio_ibge": "5208707", "municipio": "GOIANIA", "uf": "GO"},
        "fim": {"municipio_ibge": "5300108", "municipio": "BRASILIA", "uf": "DF"},
        "valor_total": "1000.00",
        "valor_receber": "1000.00",
        "componentes": [{"nome": "FRETAMENTO", "valor": "1000.00"}],
        "icms": {"grupo": "ICMS00", "base": "1000.00", "aliquota": "12.00", "valor": "120.00"},
        "tributos_federais": {"inss": "110.00"},
        "descricao_servico": "FRETAMENTO EVENTUAL",
        "quantidade": "40.0000",
        "modal": {
            "taf": "123456789012",
            "fretamento": {"tipo": "1", "dh_viagem": "2026-11-27T08:00:00-03:00"},
        },
    }
    base.update(extra)
    return base


def dados(**extra: Any):
    """`DadosCTeOS` do mesmo caso de `pedido()`, montado direto no domínio."""
    from app.cteos import TipoServicoOS
    from app.cteos.gerador import (
        Componente,
        DadosCTeOS,
        Emitente,
        Endereco,
        Fretamento,
        Icms00,
        Local,
        ModalRodoviarioOS,
        Tomador,
        TributosFederais,
    )

    base: dict[str, Any] = {
        "numero": 1,
        "serie": 1,
        "chave": CHAVE,
        "ambiente": "2",
        "tipo_servico": TipoServicoOS.PESSOAS,
        "cfop": "6357",
        "natureza_operacao": "PRESTACAO DE SERVICO DE TRANSPORTE DE PESSOAS",
        "data_emissao": EMISSAO,
        "ind_ie_tomador": "1",
        "emitente": Emitente(
            cnpj=CNPJ,
            ie="123456789",
            nome="TRANSPORTADORA TESTE",
            crt="3",
            endereco=Endereco(**endereco(cep="74000000")),
        ),
        "tomador": Tomador(
            nome="TOMADOR TESTE", cnpj=CNPJ, ie="123456789", endereco=Endereco(**endereco())
        ),
        "inicio": Local("5208707", "GOIANIA", "GO"),
        "fim": Local("5300108", "BRASILIA", "DF"),
        "valor_total": Decimal("1000.00"),
        "valor_receber": Decimal("1000.00"),
        "componentes": (Componente("FRETAMENTO", Decimal("1000.00")),),
        "icms": Icms00(base=Decimal("1000.00"), aliquota=Decimal("12.00"), valor=Decimal("120.00")),
        "tributos_federais": TributosFederais(inss=Decimal("110.00")),
        "descricao_servico": "FRETAMENTO EVENTUAL",
        "quantidade": Decimal("40.0000"),
        "modal": ModalRodoviarioOS(
            taf="123456789012",
            fretamento=Fretamento(tipo="1", dh_viagem=EMISSAO + timedelta(hours=20)),
        ),
    }
    base.update(extra)
    return DadosCTeOS(**base)


#: Endpoints do CT-e OS gravados na tabela pelos testes do ciclo de vida (domínio inválido de propósito: o
#: transporte é sempre o dublê, e uma URL real nunca é chamada).
URL_RECEPCAO = "https://cte-homologacao.svrs.invalido/ws/CTeRecepcaoOSV4"
URL_CONSULTA = "https://cte-homologacao.svrs.invalido/ws/CTeConsultaV4"
URL_EVENTO = "https://cte-homologacao.svrs.invalido/ws/CTeRecepcaoEventoV4"
PROTOCOLO = "152260000000001"
PROTOCOLO_EVENTO = "152260000000099"
FONTE_ENDPOINT = "https://dfe-portal.svrs.rs.gov.br/cte/Servicos"


def endpoints_cteos(*, uf: str = "GO", ambiente: str = "2") -> list[Any]:
    """Linhas de `webservices_sefaz` do modelo 67: recepção, consulta e evento."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    return [
        WebserviceSefaz(
            modelo="67",
            uf=uf,
            ambiente=ambiente,
            servico=servico,
            url=url,
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url=FONTE_ENDPOINT,
            autorizador="SVRS",
        )
        for servico, url in (
            (ServicoSefaz.CTE_RECEPCAO_OS, URL_RECEPCAO),
            (ServicoSefaz.CTE_CONSULTA_PROTOCOLO, URL_CONSULTA),
            (ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_EVENTO),
        )
    ]


def envelope(retorno: str, *, resultado: str, servico: str) -> bytes:
    """SOAP 1.2 com o elemento de resultado do serviço, como o transporte devolve."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<{resultado} xmlns="http://www.portalfiscal.inf.br/cte/wsdl/{servico}">{retorno}</{resultado}>'
        "</soap:Body></soap:Envelope>"
    ).encode()


def ret_cons_sit(
    cstat: str = "100",
    *,
    chave: str = CHAVE,
    com_protocolo: bool = True,
    motivo: str = "Autorizado o uso do CT-e",
    protocolo: str = PROTOCOLO,
    soap: bool = True,
) -> bytes:
    """`retConsSitCTe` 4.00 na ordem do `consSitCTeTiposBasico_v4.00.xsd` (tpAmb, verAplic, cStat, xMotivo,
    cUF, protCTe); o `protCTe` traz o `infProt` do `TProtCTeOS`."""
    prot = ""
    if com_protocolo:
        prot = (
            '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
            f"<chCTe>{chave}</chCTe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
            f"<nProt>{protocolo}</nProt><digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal>"
            f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo></infProt></protCTe>"
        )
    retorno = (
        f'<retConsSitCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><cUF>52</cUF>{prot}</retConsSitCTe>"
    )
    if not soap:
        return retorno.encode()
    return envelope(retorno, resultado="cteConsultaCTResult", servico="CTeConsultaV4")


def ret_evento(
    cstat: str = "135",
    *,
    tipo: str = "110111",
    sequencia: int = 1,
    chave: str = CHAVE,
    motivo: str = "Evento registrado e vinculado ao CT-e",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    com_vinculo: bool = True,
    com_versao: bool = True,
    soap: bool = True,
) -> bytes:
    """`retEventoCTe` 4.00 na ordem do `TRetEvento` de `eventoCTeTiposBasico_v4.00.xsd`."""
    vinculo = ""
    if com_vinculo:
        vinculo = (
            f"<chCTe>{chave}</chCTe><tpEvento>{tipo}</tpEvento><xEvento>Evento CT-e</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento>"
        )
        if protocolo:
            vinculo += (
                f"<dhRegEvento>2026-11-27T10:00:00-03:00</dhRegEvento><nProt>{protocolo}</nProt>"
            )
    versao = ' versao="4.00"' if com_versao else ""
    retorno = (
        f'<retEventoCTe xmlns="{NS}"{versao}><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>SVRS-TESTE</verAplic><cOrgao>52</cOrgao><cStat>{cstat}</cStat>"
        f"<xMotivo>{motivo}</xMotivo>{vinculo}</infEvento></retEventoCTe>"
    )
    if not soap:
        return retorno.encode()
    return envelope(retorno, resultado="cteRecepcaoEventoResult", servico="CTeRecepcaoEventoV4")


def ret_cteos(
    cstat: str = "100",
    *,
    chave: str = CHAVE,
    com_protocolo: bool = True,
    motivo: str = "Autorizado o uso do CT-e",
    envelope: bool = True,
) -> bytes:
    """`retCTeOS` no leiaute oficial, opcionalmente dentro do envelope SOAP 1.2 que o transporte devolve."""
    protocolo = ""
    if com_protocolo:
        protocolo = (
            '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
            f"<chCTe>{chave}</chCTe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
            f"<nProt>152260000000001</nProt><digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal>"
            f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo></infProt></protCTe>"
        )
    retorno = (
        f'<retCTeOS xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
        f"<verAplic>SVRS-TESTE</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"{protocolo}</retCTeOS>"
    )
    if not envelope:
        return retorno.encode()
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<cteRecepcaoOSResult xmlns="http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoOSV4">'
        f"{retorno}</cteRecepcaoOSResult></soap:Body></soap:Envelope>"
    ).encode()
