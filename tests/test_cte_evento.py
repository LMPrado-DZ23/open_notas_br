"""Eventos de CT-e: montagem, assinatura, leitura do retorno e recusas.

O que estes testes fixam, e por que cada um existe:

- **`descEvento` e `xCondUso` vêm do XSD** (enumeração oficial). Se alguém "melhorar" a acentuação, o teste
  contra o schema falha — e é isso que impede o autorizador de recusar por texto legal alterado;
- **o Id fecha em 53 caracteres** porque o `pattern` do schema exige 3 dígitos de sequência. Isso não estava no
  texto da documentação, foi descoberto validando;
- **`retEventoCTe` distingue lote de evento**: `135` registrado, `573` duplicado (ambos sucesso), o resto recusa;
- **entrada inválida é recusada antes da rede**: justificativa curta, protocolo vazio, correção vazia.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.schemas import raiz_schemas
from app.cte.evento import (
    DESC_CANCELAMENTO,
    DESC_CCE,
    SERVICO,
    TIPO_CANCELAMENTO,
    TIPO_CARTA_CORRECAO,
    X_COND_USO,
    Correcao,
    ErroEventoCTe,
    assinar,
    montar_cancelamento,
    montar_carta_correcao,
)
from app.cte.evento_retorno import interpretar_retorno
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS_CTE = "http://www.portalfiscal.inf.br/cte"
CHAVE = "52261211222333000181570010000000011000000019"
CNPJ = "11222333000181"
PROTOCOLO = "135260000000001"


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def texto_do_xsd(arquivo: str, elemento: str) -> list[str]:
    """Enumerações do elemento, lidas do próprio schema oficial."""
    raiz = etree.parse(str(raiz_schemas() / "cte-4.00" / arquivo)).getroot()
    valores: list[str] = []
    for alvo in raiz.iter():
        if etree.QName(alvo).localname == "element" and alvo.get("name") == elemento:
            for enumeracao in alvo.iter():
                if etree.QName(enumeracao).localname == "enumeration":
                    valores.append(enumeracao.get("value") or "")
    return valores


class TestParametrosDoServico:
    def test_soap_e_12(self) -> None:
        assert SERVICO.soap_versao == "1.2"

    def test_wrapper_e_cte_dados_msg(self) -> None:
        assert SERVICO.elemento_dados == "cteDadosMsg"

    def test_acao_e_do_evento(self) -> None:
        assert f"{SERVICO.ns_servico}/cteRecepcaoEvento" == SERVICO.acao


class TestTextosOficiais:
    def test_desc_cancelamento_e_o_do_schema(self) -> None:
        assert DESC_CANCELAMENTO in texto_do_xsd("evCancCTe_v4.00.xsd", "descEvento")

    def test_desc_cce_e_o_do_schema(self) -> None:
        assert DESC_CCE in texto_do_xsd("evCCeCTe_v4.00.xsd", "descEvento")

    def test_x_cond_uso_e_o_do_schema(self) -> None:
        """Texto legal é copiado do XSD, não reescrito: mudar acento faz o autorizador recusar."""
        assert X_COND_USO in texto_do_xsd("evCCeCTe_v4.00.xsd", "xCondUso")


class TestCancelamento:
    def test_monta_com_protocolo_e_justificativa(self) -> None:
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="erro de digitacao no valor da prestacao",
            ambiente="2",
        )
        raiz = etree.fromstring(xml)
        assert raiz.find(f".//{{{NS_CTE}}}nProt").text == PROTOCOLO  # type: ignore[union-attr]
        assert raiz.find(f".//{{{NS_CTE}}}descEvento").text == DESC_CANCELAMENTO  # type: ignore[union-attr]
        assert raiz.find(f".//{{{NS_CTE}}}tpEvento").text == TIPO_CANCELAMENTO  # type: ignore[union-attr]

    def test_id_usa_tres_digitos_de_sequencia(self) -> None:
        """O `pattern` do schema exige 53 caracteres depois de 'ID': só fecha com 3 dígitos."""
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="erro de digitacao no valor",
            ambiente="2",
        )
        identificador = etree.fromstring(xml).find(f".//{{{NS_CTE}}}infEvento").get("Id")  # type: ignore[union-attr]
        assert len(identificador) == 2 + 6 + 44 + 3

    def test_assinado_passa_no_xsd(self, certificado) -> None:
        bruto = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="erro de digitacao no valor",
            ambiente="2",
        )
        assinado = assinar(bruto, certificado)
        assert b"Signature" in assinado

    @pytest.mark.parametrize("justificativa", ["curta", "x" * 256, "   "])
    def test_justificativa_fora_da_faixa(self, justificativa: str) -> None:
        with pytest.raises(ErroEventoCTe, match="justificativa"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=justificativa,
                ambiente="2",
            )

    def test_sem_protocolo(self) -> None:
        with pytest.raises(ErroEventoCTe, match="protocolo"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo="  ",
                justificativa="erro de digitacao no valor",
                ambiente="2",
            )

    def test_chave_invalida(self) -> None:
        with pytest.raises(ErroEventoCTe, match="44 dígitos"):
            montar_cancelamento(
                chave="1",
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa="erro de digitacao no valor",
                ambiente="2",
            )

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroEventoCTe, match="CNPJ"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj="123",
                protocolo=PROTOCOLO,
                justificativa="erro de digitacao no valor",
                ambiente="2",
            )

    @pytest.mark.parametrize("sequencia", [0, 1000])
    def test_sequencia_fora_da_faixa(self, sequencia: int) -> None:
        with pytest.raises(ErroEventoCTe, match="sequência"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa="erro de digitacao no valor",
                n_seq=sequencia,
                ambiente="2",
            )


class TestCartaCorrecao:
    def test_monta_com_correcao_e_condicao_de_uso(self) -> None:
        xml = montar_carta_correcao(
            chave=CHAVE,
            cnpj=CNPJ,
            correcoes=(Correcao(grupo="ide", campo="natOp", valor="PRESTACAO DE SERVICO"),),
            ambiente="2",
        )
        raiz = etree.fromstring(xml)
        assert raiz.find(f".//{{{NS_CTE}}}grupoAlterado").text == "ide"  # type: ignore[union-attr]
        assert raiz.find(f".//{{{NS_CTE}}}xCondUso").text == X_COND_USO  # type: ignore[union-attr]
        assert raiz.find(f".//{{{NS_CTE}}}tpEvento").text == TIPO_CARTA_CORRECAO  # type: ignore[union-attr]

    def test_item_opcional(self) -> None:
        xml = montar_carta_correcao(
            chave=CHAVE,
            cnpj=CNPJ,
            correcoes=(Correcao(grupo="infCte", campo="nroItem", valor="2", item=2),),
            ambiente="2",
        )
        assert etree.fromstring(xml).find(f".//{{{NS_CTE}}}nroItemAlterado") is not None

    def test_assinado_passa_no_xsd(self, certificado) -> None:
        bruto = montar_carta_correcao(
            chave=CHAVE,
            cnpj=CNPJ,
            correcoes=(Correcao(grupo="ide", campo="natOp", valor="PRESTACAO"),),
            ambiente="2",
        )
        assert b"Signature" in assinar(bruto, certificado)

    def test_sem_correcoes(self) -> None:
        with pytest.raises(ErroEventoCTe, match="ao menos uma correção"):
            montar_carta_correcao(
                chave=CHAVE,
                cnpj=CNPJ,
                correcoes=(),
                ambiente="2",
            )

    @pytest.mark.parametrize(
        "correcao",
        [
            Correcao(grupo="", campo="natOp", valor="X"),
            Correcao(grupo="ide", campo="", valor="X"),
            Correcao(grupo="ide", campo="natOp", valor=""),
            Correcao(grupo="x" * 21, campo="natOp", valor="X"),
            Correcao(grupo="ide", campo="natOp", valor="X", item=0),
        ],
    )
    def test_correcao_invalida(self, correcao: Correcao) -> None:
        with pytest.raises(ErroEventoCTe):
            montar_carta_correcao(
                chave=CHAVE,
                cnpj=CNPJ,
                correcoes=(correcao,),
                ambiente="2",
            )


class TestValidacaoNoSchema:
    def test_evento_recusado_pelo_schema(self, certificado) -> None:
        """XML fora do leiaute não passa: `assinar` valida no XSD e recusa antes da rede."""
        from app.cte.evento import assinar

        invalido = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<eventoCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">'
            b'<infEvento Id="ID1"><cOrgao>52</cOrgao></infEvento></eventoCTe>'
        )
        with pytest.raises(ErroEventoCTe, match="recusado pelo schema"):
            assinar(invalido, certificado)

    def test_cce_com_item_fora_do_padrao_do_schema_especifico(self, certificado) -> None:
        """`eventoCTe` pula o `detEvento` (`processContents="skip"`); o `evCCeCTe_v4.00.xsd` não.

        `nroItemAlterado` é `[1-9][0-9]|0?[1-9]` (MOC 4.00 §6.4.1, regra O03: de 01 a 99): 100 passa no
        genérico e só é pego no schema do evento.
        """
        from app.cte.evento import ErroLeiauteEventoCTe

        bruto = montar_carta_correcao(
            chave=CHAVE,
            cnpj=CNPJ,
            correcoes=(Correcao(grupo="infQ", campo="qCarga", valor="2", item=100),),
            ambiente="2",
        )
        with pytest.raises(ErroLeiauteEventoCTe, match="nroItemAlterado"):
            assinar(bruto, certificado)

    def test_cancelamento_com_protocolo_fora_do_schema_especifico(self, certificado) -> None:
        from app.cte.evento import ErroLeiauteEventoCTe

        bruto = montar_cancelamento(
            chave=CHAVE, cnpj=CNPJ, protocolo="123", justificativa="x" * 20, ambiente="2"
        )
        with pytest.raises(ErroLeiauteEventoCTe, match="nProt"):
            assinar(bruto, certificado)

    def test_detalhe_canonico_ignora_data_e_sequencia(self) -> None:
        from app.cte.evento import detalhe_canonico

        def cce(valor: str, *, n_seq: int, dh: str) -> bytes:
            return montar_carta_correcao(
                chave=CHAVE,
                cnpj=CNPJ,
                correcoes=(Correcao(grupo="compl", campo="xObs", valor=valor),),
                ambiente="2",
                n_seq=n_seq,
                dh_evento=dh,
            )

        primeira = cce("A", n_seq=1, dh="2026-12-01T10:00:00-03:00")
        assert detalhe_canonico(primeira) == detalhe_canonico(
            cce("A", n_seq=2, dh="2026-12-02T10:00:00-03:00").decode("utf-8")
        )
        assert detalhe_canonico(primeira) != detalhe_canonico(
            cce("B", n_seq=1, dh="2026-12-01T10:00:00-03:00")
        )

    async def test_envio_assinado_chama_o_transporte(self) -> None:
        """Com assinatura presente, o evento vai para o transporte — e a URL é a recebida."""
        from app.cte.evento import enviar_evento

        class SefazFalsa:
            def __init__(self) -> None:
                self.chamadas: list[dict] = []

            async def chamar(self, **kwargs):
                self.chamadas.append(kwargs)
                return "resposta"

        sefaz = SefazFalsa()
        assinado = (
            b'<eventoCTe xmlns="http://www.portalfiscal.inf.br/cte">'
            b'<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></eventoCTe>'
        )
        resultado = await enviar_evento(
            sefaz, url="https://exemplo/evento", evento_assinado=assinado
        )

        assert resultado == "resposta"
        assert sefaz.chamadas[0]["url"] == "https://exemplo/evento"
        assert sefaz.chamadas[0]["xml_fiscal"] == assinado

    async def test_envio_sem_assinatura(self) -> None:
        """Enviar evento sem `Signature` é recusado aqui, não na SEFAZ."""
        from app.cte.evento import enviar_evento

        with pytest.raises(ErroEventoCTe, match="assinado"):
            await enviar_evento(None, url="https://exemplo", evento_assinado=b"<eventoCTe/>")  # type: ignore[arg-type]


class TestRetorno:
    def retorno(self, cstat: str = "135") -> bytes:
        """`retEventoCTe` com o `infEvento` do evento (nível que importa)."""
        return (
            f'<retEventoCTe xmlns="{NS_CTE}" versao="4.00"><infEvento><tpAmb>2</tpAmb>'
            "<verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
            f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo><chCTe>{CHAVE}</chCTe>"
            f"<tpEvento>{TIPO_CANCELAMENTO}</tpEvento><xEvento>Cancelamento</xEvento>"
            "<nSeqEvento>1</nSeqEvento><dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento>"
            "<nProt>135260000000002</nProt></infEvento></retEventoCTe>"
        ).encode()

    def test_135_e_registrado(self) -> None:
        resultado = interpretar_retorno(self.retorno())
        assert resultado.registrado is True
        assert resultado.aceito is True
        assert resultado.protocolo == "135260000000002"
        assert resultado.sequencia == "1"

    def test_631_e_duplicado(self) -> None:
        """Duplicidade no CT-e é 631 (MOC CT-e 4.00 §5, regra N16): já existe evento naquela sequência."""
        resultado = interpretar_retorno(self.retorno(cstat="631"))
        assert resultado.duplicado is True
        assert resultado.aceito is True
        assert resultado.registrado is False

    @pytest.mark.parametrize("cstat", ["134", "136"])
    def test_134_e_136_sao_registro(self, cstat: str) -> None:
        """MOC CT-e 4.00 §5: nProt e dhRegEvento vêm "no caso de homologação do evento cStat=135, 134 ou 136"."""
        assert interpretar_retorno(self.retorno(cstat=cstat)).registrado is True

    def test_573_nao_e_duplicidade_no_cte(self) -> None:
        """573 é a duplicidade da NF-e; o MOC do CT-e não o tem, então é recusa."""
        resultado = interpretar_retorno(self.retorno(cstat="573"))
        assert (resultado.duplicado, resultado.registrado, resultado.aceito) == (
            False,
            False,
            False,
        )

    def test_recusa_nao_e_aceita(self) -> None:
        resultado = interpretar_retorno(self.retorno(cstat="574"))
        assert resultado.aceito is False
        assert resultado.duplicado is False

    def test_aceita_envelope_soap(self) -> None:
        corpo = self.retorno().decode()
        envelope = (
            '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f"{corpo}</soap:Body></soap:Envelope>"
        ).encode()
        assert interpretar_retorno(envelope).aceito is True

    def test_resposta_que_nao_e_evento(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retEventoCTe"):
            interpretar_retorno(b'<retCTe xmlns="http://www.portalfiscal.inf.br/cte"/>')

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retEventoCTe")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(
                b'<!DOCTYPE x><retEventoCTe xmlns="http://www.portalfiscal.inf.br/cte"/>'
            )
