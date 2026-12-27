from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from app.cte.consulta_situacao import consultar_situacao as consultar_cte
from app.cte.consulta_situacao import interpretar_retorno as interpretar_cte
from app.cte.consulta_situacao import montar_cons_sit_cte
from app.mdfe.consulta_situacao import consultar_situacao as consultar_mdfe
from app.mdfe.consulta_situacao import interpretar_retorno as interpretar_mdfe
from app.mdfe.consulta_situacao import montar_cons_sit_mdfe
from app.nfe.transporte import ClienteSefaz, RespostaSefaz
from lxml import etree

CHAVE = "5" * 44


def envelope(documento: str, protocolo: str = "protCTe", cstat: str = "100") -> bytes:
    ns = (
        "http://www.portalfiscal.inf.br/cte"
        if documento == "cte"
        else "http://www.portalfiscal.inf.br/mdfe"
    )
    chave = "chCTe" if documento == "cte" else "chMDFe"
    raiz = "retConsSitCTe" if documento == "cte" else "retConsSitMDFe"
    prot = "protCTe" if documento == "cte" else "protMDFe"
    return (
        f'<{raiz} xmlns="{ns}"><tpAmb>2</tpAmb><cStat>{cstat}</cStat>'
        f"<xMotivo>Motivo externo</xMotivo>"
        f'<{prot} versao="4.00"><infProt><{chave}>{CHAVE}</{chave}>'
        f"<nProt>135260000000001</nProt><cStat>{cstat}</cStat>"
        f"<xMotivo>Motivo do protocolo</xMotivo></infProt></{prot}></{raiz}>"
    ).encode()


class TestPedidos:
    @pytest.mark.parametrize(
        "consultar,montar,documento,servico,acao",
        [
            (consultar_cte, montar_cons_sit_cte, "cte", "CTeConsultaV4", "cteConsultaCT"),
            (consultar_mdfe, montar_cons_sit_mdfe, "mdfe", "MDFeConsulta", "mdfeConsultaMDF"),
        ],
    )
    async def test_encaminha_pedido_ao_transporte(
        self, consultar, montar, documento, servico, acao
    ):
        cliente = AsyncMock(spec=ClienteSefaz)
        xml = envelope(documento)
        resposta = RespostaSefaz(xml=xml, elemento=etree.fromstring(xml))
        cliente.chamar.return_value = resposta
        url = f"https://consulta.invalid/{documento}"
        assert await consultar(cliente, url=url, chave=CHAVE, ambiente="1") is resposta
        cliente.chamar.assert_awaited_once()
        argumentos = cliente.chamar.await_args.kwargs
        assert argumentos.keys() == {"url", "xml_fiscal", "servico"}
        assert argumentos["url"] == url
        assert argumentos["xml_fiscal"] == montar(chave=CHAVE, ambiente="1")
        entrada = argumentos["servico"]
        assert entrada.ns_servico == f"http://www.portalfiscal.inf.br/{documento}/wsdl/{servico}"
        assert entrada.soap_versao == "1.2"
        assert entrada.acao == f"http://www.portalfiscal.inf.br/{documento}/wsdl/{servico}/{acao}"
        assert entrada.elemento_dados == f"{documento}DadosMsg"

    def test_cte_valida_no_xsd(self) -> None:
        xml = montar_cons_sit_cte(
            chave=CHAVE,
            ambiente="2",
        )
        schema = etree.XMLSchema(etree.parse("src/notasbr/schemas/cte-4.00/consSitCTe_v4.00.xsd"))
        assert schema.validate(etree.fromstring(xml))

    def test_mdfe_valida_no_xsd(self) -> None:
        xml = montar_cons_sit_mdfe(
            chave=CHAVE,
            ambiente="2",
        )
        schema = etree.XMLSchema(etree.parse("src/notasbr/schemas/mdfe-3.00/consSitMDFe_v3.00.xsd"))
        assert schema.validate(etree.fromstring(xml))

    @pytest.mark.parametrize("func", [montar_cons_sit_cte, montar_cons_sit_mdfe])
    def test_chave_e_ambiente_invalidos(self, func) -> None:
        with pytest.raises(ValueError):
            func(chave="1", ambiente="2")
        with pytest.raises(ValueError, match="ambiente"):
            func(chave=CHAVE, ambiente="9")


class TestRetornos:
    @pytest.mark.parametrize(
        "interpretar,documento",
        [(interpretar_cte, "cte"), (interpretar_mdfe, "mdfe")],
    )
    @pytest.mark.parametrize("nprot_subst", [b"", b"<nProt></nProt>"])
    def test_nprot_vazio_ou_removido_cstat100_nao_autoriza(
        self, interpretar, documento: str, nprot_subst: bytes
    ) -> None:
        xml_invalido = envelope(documento).replace(b"<nProt>135260000000001</nProt>", nprot_subst)
        resultado_invalido = interpretar(xml_invalido, chave=CHAVE, ambiente="2")
        assert resultado_invalido.cstat == "100"
        assert resultado_invalido.autorizada is False
        resultado_valido = interpretar(envelope(documento), chave=CHAVE, ambiente="2")
        assert resultado_valido.cstat == "100"
        assert resultado_valido.autorizada is True

    @pytest.mark.parametrize(
        "interpretar,documento", [(interpretar_cte, "cte"), (interpretar_mdfe, "mdfe")]
    )
    @pytest.mark.parametrize("chave_recebida", ["9" * 44, ""])
    def test_protocolo_exige_chave_consultada(self, interpretar, documento, chave_recebida):
        xml = envelope(documento).replace(CHAVE.encode(), chave_recebida.encode())
        with pytest.raises(ValueError, match="chave"):
            interpretar(xml, chave=CHAVE, ambiente="2")

    @pytest.mark.parametrize(
        "interpretar,documento", [(interpretar_cte, "cte"), (interpretar_mdfe, "mdfe")]
    )
    @pytest.mark.parametrize("ambiente", [b"<tpAmb>1</tpAmb>", b""])
    def test_retorno_tem_de_ser_do_ambiente_consultado(self, interpretar, documento, ambiente):
        xml = envelope(documento).replace(b"<tpAmb>2</tpAmb>", ambiente)
        with pytest.raises(ValueError, match="ambiente ausente ou divergente"):
            interpretar(xml, chave=CHAVE, ambiente="2")

    def test_cte_preserva_protocolo(self) -> None:
        resultado = interpretar_cte(envelope("cte"), chave=CHAVE, ambiente="2")
        assert resultado.autorizada is True
        assert resultado.protocolo == "135260000000001"
        assert b"protCTe" in (resultado.protocolo_xml or b"")
        assert resultado.motivo == "Motivo do protocolo"

    def test_mdfe_rejeitado_nao_autoriza(self) -> None:
        resultado = interpretar_mdfe(envelope("mdfe", cstat="244"), chave=CHAVE, ambiente="2")
        assert resultado.autorizada is False
        assert resultado.cstat == "244"

    @pytest.mark.parametrize(
        "func, nome", [(interpretar_cte, "retConsSitCTe"), (interpretar_mdfe, "retConsSitMDFe")]
    )
    def test_retorno_malformado_e_doctype(self, func, nome: str) -> None:
        with pytest.raises(ValueError, match="não é"):
            func(b"<outro />", chave=CHAVE, ambiente="2")
        with pytest.raises(ValueError, match="DOCTYPE"):
            func(b"<!DOCTYPE x><x />", chave=CHAVE, ambiente="2")
        with pytest.raises(ValueError, match="mal formada"):
            func(b"<x", chave=CHAVE, ambiente="2")

    @pytest.mark.parametrize(
        "interpretar,nome,documento",
        [(interpretar_cte, "retConsSitCTe", "cte"), (interpretar_mdfe, "retConsSitMDFe", "mdfe")],
    )
    def test_retorno_sem_protocolo_nao_autoriza(self, interpretar, nome, documento) -> None:
        soap = etree.fromstring(
            (
                '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
                f'<{nome} xmlns="http://www.portalfiscal.inf.br/{documento}">'
                f"<tpAmb>2</tpAmb><cStat>100</cStat><xMotivo>ok</xMotivo></{nome}></s:Body></s:Envelope>"
            ).encode()
        )
        resultado = interpretar(soap, chave=CHAVE, ambiente="2")
        assert resultado.cstat == "100"
        assert resultado.motivo == "ok"
        assert resultado.protocolo is None
        assert resultado.protocolo_xml is None
        assert resultado.autorizada is False
