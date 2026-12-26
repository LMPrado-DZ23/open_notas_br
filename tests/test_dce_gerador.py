"""Gerador da DC-e (`app.dce.gerador`) e montagem das mensagens (autorização, consulta, status, evento): XML aceito
pelo XSD oficial carregado pelo teste, chave do §2.2.4, assinatura recalculada sem `signxml`, QR em CDATA e o `sign`
da contingência off-line. Sem banco e sem rede.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import pytest
from app.certificates.cofre import CertificadoA1
from app.contingencia.assinatura import assinar_chave
from app.dce import REGRA_XSD, ErroDCe, autorizacao, consulta, evento, gerador, xsd
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, conferir
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509 import load_der_x509_certificate
from lxml import etree

from notasbr.chave import calcular_dv
from tests import dce_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

NS = f"{{{c.NS}}}"
MOMENTO = datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=-3)))


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def certificado(pfx: bytes) -> CertificadoA1:
    return CertificadoA1.de_pfx(pfx, SENHA.decode())


def _gerar(
    certificado,
    emissor: dict | None = None,
    documento: dict | None = None,
    *,
    ambiente: str = "2",
    tp_emis: str = "1",
    numero: int = 7,
) -> tuple[str, bytes]:
    emissor_in = EmissorDCeIn.model_validate(emissor or c.emissor())
    documento_in = DocumentoDCeIn.model_validate(documento or c.documento())
    totais = conferir(emissor_in, documento_in, dh_emissao=MOMENTO, ambiente=ambiente, papeis=None)
    identificacao = gerador.Identificacao(
        serie=1,
        numero=numero,
        cdc="123456",
        ambiente=ambiente,
        dh_emissao=MOMENTO,
        tp_emis=tp_emis,
    )
    return gerador.gerar_assinado(
        emissor_in,
        documento_in,
        identificacao,
        certificado,
        cuf="41",
        vdc=totais.vDC,
        sign=(lambda chave: assinar_chave(chave, certificado)) if tp_emis == "2" else None,
    )


class TestChave:
    def test_digito_do_exemplo_do_manual(self) -> None:
        # Visão Geral §2.2.4.1: a soma das ponderações é 644, resto 6, DV 5.
        assert calcular_dv("5206043300991100250655012000000780026730161") == "5"

    def test_posicoes_da_nt_2024_001(self) -> None:
        chave = gerador.montar_chave(
            cuf="41",
            dh_emissao=MOMENTO,
            cnpj=c.CNPJ,
            serie=12,
            numero=345,
            tp_emis="2",
            tp_emit="3",
            cdc="654321",
        )
        assert len(chave) == 44
        assert chave[:2] == "41" and chave[2:6] == "2612" and chave[6:20] == c.CNPJ
        assert chave[20:22] == "99" and chave[22:25] == "012" and chave[25:34] == "000000345"
        assert chave[34] == "2" and chave[35] == "3" and chave[36] == "0"
        assert chave[37:43] == "654321" and chave[43] == calcular_dv(chave[:43])

    @pytest.mark.parametrize(
        "campo",
        [
            {"cuf": "4"},
            {"cnpj": "1122233300018"},
            {"serie": 910},
            {"numero": 0},
            {"numero": 1_000_000_000},
            {"tp_emis": "9"},
            {"tp_emit": "12"},
            {"cdc": "12345"},
        ],
    )
    def test_campo_fora_da_largura_e_recusado(self, campo: dict) -> None:
        base = {
            "cuf": "41",
            "dh_emissao": MOMENTO,
            "cnpj": c.CNPJ,
            "serie": 1,
            "numero": 1,
            "tp_emis": "1",
            "tp_emit": "1",
            "cdc": "123456",
        }
        with pytest.raises(ErroDCe) as erro:
            gerador.montar_chave(**{**base, **campo})
        assert erro.value.regra == gerador.REGRA_CHAVE

    def test_cdc_nunca_repete_um_digito_nem_igual_ao_numero(self) -> None:
        sorteios = iter([111111, 42, 777777, 654321])
        assert gerador.cdc_aleatorio(42, sortear=lambda _n: next(sorteios)) == "654321"
        assert len(gerador.cdc_aleatorio(1)) == 6


class TestDocumento:
    def test_xml_passa_no_xsd_e_confere_com_o_pedido(self, certificado) -> None:
        chave, xml = _gerar(certificado)
        assert erros_xsd(xml, "dce-1.00/dce_v1.00.xsd") == []
        raiz = etree.fromstring(xml)
        inf = raiz.find(f"{NS}infDCe")
        assert inf.attrib["Id"] == f"DCe{chave}" and inf.attrib["versao"] == "1.00"
        ide = inf.find(f"{NS}ide")
        assert [no.tag.removeprefix(NS) for no in ide] == [
            "cUF",
            "cDC",
            "mod",
            "serie",
            "nDC",
            "dhEmi",
            "tpEmis",
            "tpEmit",
            "nSiteAutoriz",
            "cDV",
            "tpAmb",
            "verProc",
        ]
        assert ide.findtext(f"{NS}mod") == "99" and ide.findtext(f"{NS}tpEmit") == "1"
        assert ide.findtext(f"{NS}cDV") == chave[-1] and ide.findtext(f"{NS}cDC") == "123456"
        assert inf.findtext(f"{NS}emit/{NS}CPF") == c.CPF_REMETENTE
        assert inf.findtext(f"{NS}emit/{NS}enderEmit/{NS}xMun") == "Curitiba"
        assert inf.findtext(f"{NS}emit/{NS}enderEmit/{NS}cPais") == "1058"
        assert inf.findtext(f"{NS}Marketplace/{NS}CNPJ") == c.CNPJ
        assert inf.findtext(f"{NS}det/{NS}prod/{NS}qCom") == "2.0000"
        assert inf.findtext(f"{NS}det/{NS}prod/{NS}vUnCom") == "25.00"
        assert inf.findtext(f"{NS}total/{NS}vDC") == "50.00"
        assert inf.find(f"{NS}transp/{NS}CNPJTransp").text is None
        assert inf.findtext(f"{NS}infDec/{NS}xObs1") == gerador.X_OBS1
        assert raiz.find(f"{NS}infSolicDCe/{NS}xSolic") is not None

    def test_homologacao_escreve_a_literal_da_e04_20(self, certificado) -> None:
        _, xml = _gerar(certificado)
        nome = etree.fromstring(xml).findtext(f"{NS}infDCe/{NS}dest/{NS}xNome")
        assert nome == "DCE EMITIDA EM AMBIENTE DE HOMOLOGACAO"
        _, producao = _gerar(certificado, ambiente="1")
        assert (
            etree.fromstring(producao).findtext(f"{NS}infDCe/{NS}dest/{NS}xNome")
            == c.NOME_DESTINATARIO
        )

    def test_qr_code_em_cdata_com_o_endereco_da_pagina_oficial(self, certificado) -> None:
        chave, xml = _gerar(certificado)
        esperado = f"https://www.fazenda.pr.gov.br/dce/qrcode?chDCe={chave}&tpAmb=2"
        assert f"<qrCodDCe><![CDATA[{esperado}]]></qrCodDCe>".encode() in xml
        assert b"&amp;tpAmb" not in xml
        assert etree.fromstring(xml).findtext(f"{NS}infDCeSupl/{NS}urlChave") == (
            "https://www.fazenda.pr.gov.br/dce/qrcode"
        )

    def test_assinatura_recalculada_e_byte_adulterado_invalida(self, certificado, pfx) -> None:
        _, xml = _gerar(certificado)
        der = certificado_der(pfx, SENHA.decode())
        assert verificar_assinatura(xml, der).tag == f"{NS}infDCe"
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(adulterar_um_byte(xml, b"<nDC>"), der)

    def test_transportadora_emissao_propria_exterior_e_adicionais(self, certificado) -> None:
        documento = c.documento(
            autXML=[{"CNPJ": c.CNPJ_OUTRO}, {"CPF": c.CPF_REMETENTE}],
            transp={"modTrans": "2", "CNPJTransp": c.CNPJ},
            infAdic={
                "infCpl": "FRAGIL",
                "obsEmit": [{"xCampo": "CAIXA", "xTexto": "1 DE 1"}],
                "obsMarketplace": [{"xCampo": "PEDIDO", "xTexto": "99"}],
            },
            det=[c.item(infAdProd="CAPA DURA")],
        )
        documento["emit"]["enderEmit"].update(
            {"xCpl": "APTO 1", "fone": "4133334444", "xMun": "CURITIBA"}
        )
        documento["dest"] = {
            "idOutros": "PASS-123",
            "xNome": c.NOME_DESTINATARIO,
            "enderDest": {
                "xLgr": "RUA EXTERIOR",
                "nro": "1",
                "xBairro": "CENTRO",
                "cMun": "9999999",
                "UF": "EX",
                "CEP": "00000000",
                "cPais": "1600",
                "xPais": "CHINA",
                "email": "destino@teste.invalid",
            },
        }
        _, xml = _gerar(certificado, c.emissor("transportadora"), documento)
        assert erros_xsd(xml, "dce-1.00/dce_v1.00.xsd") == []
        inf = etree.fromstring(xml).find(f"{NS}infDCe")
        assert inf.findtext(f"{NS}Transportadora/{NS}xNome") == "TRANSPORTADORA TESTE LTDA"
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "3"
        assert inf.findtext(f"{NS}dest/{NS}enderDest/{NS}xMun") == "EXTERIOR"
        assert [a[0].tag.removeprefix(NS) for a in inf.findall(f"{NS}autXML")] == ["CNPJ", "CPF"]
        assert inf.find(f"{NS}infAdic/{NS}obsEmit").attrib["xCampo"] == "CAIXA"
        assert inf.findtext(f"{NS}det/{NS}infAdProd") == "CAPA DURA"
        assert inf.findtext(f"{NS}transp/{NS}CNPJTransp") == c.CNPJ

        propria = c.documento(infAdic={"infCpl": "X"})
        propria["emit"] = {**propria["emit"], "CPF": None, "CNPJ": c.CNPJ}
        chave, xml = _gerar(certificado, {"tipo": "emissao_propria"}, propria)
        inf = etree.fromstring(xml).find(f"{NS}infDCe")
        assert inf.find(f"{NS}Marketplace") is None and inf.find(f"{NS}Transportadora") is None
        assert chave[6:20] == c.CNPJ and chave[35] == "2"

    def test_infadic_do_marketplace(self, certificado) -> None:
        _, xml = _gerar(
            certificado, documento=c.documento(infAdic={"infAdMarketplace": "PEDIDO 1"})
        )
        assert (
            etree.fromstring(xml).findtext(f"{NS}infDCe/{NS}infAdic/{NS}infAdMarketplace")
            == "PEDIDO 1"
        )

    def test_fora_do_xsd_e_erro_sem_o_valor_recusado(self, certificado) -> None:
        documento = c.documento()
        documento["dest"]["xNome"] = " NOME COM ESPACO "
        with pytest.raises(ErroDCe) as erro:
            _gerar(certificado, documento=documento, ambiente="1")
        assert "xNome" in str(erro.value) and "NOME COM ESPACO" not in str(erro.value)
        assert erro.value.regra.startswith("XSD oficial dce_v1.00.xsd")

    def test_valor_unitario_com_mais_casas(self) -> None:
        assert gerador.valor_unitario("1.5") == "1.50"
        assert gerador.valor_unitario("0.33333333") == "0.33333333"
        assert gerador.quantidade("0.5") == "0.5000"
        assert gerador.moeda(5) == "0.05"


class TestContingencia:
    def test_qr_code_com_sign_da_chave_e_tp_emis_2(self, certificado, pfx) -> None:
        chave, xml = _gerar(certificado, tp_emis="2")
        assert erros_xsd(xml, "dce-1.00/dce_v1.00.xsd") == []
        raiz = etree.fromstring(xml)
        assert raiz.findtext(f"{NS}infDCe/{NS}ide/{NS}tpEmis") == "2" and chave[34] == "2"
        qr = raiz.findtext(f"{NS}infDCeSupl/{NS}qrCodDCe")
        prefixo = f"https://www.fazenda.pr.gov.br/dce/qrcode?chDCe={chave}&tpAmb=2&sign="
        assert qr.startswith(prefixo)
        # Anexo II §3.2.2: RSA-SHA1 da chave (44 caracteres), em Base64, com o certificado que assina a DC-e.
        publica = load_der_x509_certificate(certificado_der(pfx, SENHA.decode())).public_key()
        publica.verify(
            base64.b64decode(qr.removeprefix(prefixo)),
            chave.encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA1(),
        )
        # Sem o identificador do usuário emitente na URL (o XSD não o aceita; ADR 0030, item 4.2).
        assert "CPF=" not in qr and c.CPF_REMETENTE not in qr


class TestMensagens:
    def test_consulta_e_status_validam_no_xsd(self) -> None:
        chave = "41261211222333000181990010000000071101234561"
        assert (
            erros_xsd(consulta.montar(chave=chave, tp_amb="2"), "dce-1.00/consSitDCe_v1.00.xsd")
            == []
        )
        assert (
            erros_xsd(
                consulta.montar_status(tp_amb="1", cuf="41"), "dce-1.00/consStatServDCe_v1.00.xsd"
            )
            == []
        )

    def test_evento_de_cancelamento_valido_e_assinado(self, certificado, pfx) -> None:
        chave, xml = _gerar(certificado)
        autor = evento.autor_da_dce(xml)
        assert autor == evento.Autor(
            cnpj=c.CNPJ, tp_emit="1", tag_usuario="CPFUsEmit", usuario=c.CPF_REMETENTE
        )
        pedido = evento.montar_cancelamento(
            chave=chave,
            autor=autor,
            protocolo=c.PROTOCOLO,
            justificativa="DESISTENCIA DO ENVIO",
            tp_amb="2",
            momento=MOMENTO,
        )
        assinado = evento.assinar(pedido, certificado)
        assert erros_xsd(assinado, "dce-1.00/eventoDCe_v1.00.xsd") == []
        inf = etree.fromstring(assinado).find(f"{NS}infEvento")
        assert inf.attrib["Id"] == f"ID110111{chave}001"
        assert [no.tag.removeprefix(NS) for no in inf][:9] == [
            "cOrgao",
            "tpAmb",
            "tpEmit",
            "CNPJAutor",
            "CPFUsEmit",
            "chDCe",
            "dhEvento",
            "tpEvento",
            "nSeqEvento",
        ]
        assert (
            verificar_assinatura(assinado, certificado_der(pfx, SENHA.decode())).tag
            == f"{NS}infEvento"
        )

    def test_justificativa_curta_fora_do_xsd_do_evento(self) -> None:
        autor = evento.Autor(cnpj=c.CNPJ, tp_emit="1", tag_usuario="CNPJUsEmit", usuario=c.CNPJ)
        with pytest.raises(ErroDCe, match="evCancDCe"):
            evento.montar_cancelamento(
                chave="41261211222333000181990010000000071101234561",
                autor=autor,
                protocolo=c.PROTOCOLO,
                justificativa="CURTA",
                tp_amb="2",
                momento=MOMENTO,
            )

    def test_proc_monta_com_o_protocolo_e_mantem_o_cdata(self, certificado) -> None:
        chave, xml = _gerar(certificado)
        retorno = etree.fromstring(c.ret_dce(chave)).find(f".//{NS}retDCe")
        resultado = autorizacao.interpretar_retorno(retorno)
        assert resultado.autorizada and resultado.autoriza(chave=chave, tp_amb="2")
        assert not resultado.autoriza(chave=chave, tp_amb="1")
        proc = autorizacao.montar_proc(xml, resultado.protocolo_xml)
        assert erros_xsd(proc, "dce-1.00/procDCe_v1.00.xsd") == []
        assert b"<![CDATA[" in proc

    @pytest.mark.parametrize(
        ("cstat", "protocolo", "autorizada"),
        [
            ("100", c.PROTOCOLO, True),
            ("100", None, False),
            ("100", "341260000000012", False),
            ("452", c.PROTOCOLO, False),
        ],
    )
    def test_so_100_com_protocolo_de_16_autoriza(self, cstat, protocolo, autorizada) -> None:
        retorno = etree.fromstring(c.ret_dce("4" * 44, cstat=cstat, protocolo=protocolo)).find(
            f".//{NS}retDCe"
        )
        assert autorizacao.interpretar_retorno(retorno).autorizada is autorizada

    def test_retorno_sem_protocolo_e_rejeicao_sem_chave(self) -> None:
        retorno = etree.fromstring(c.ret_dce("4" * 44, cstat="215", com_protocolo=False)).find(
            f".//{NS}retDCe"
        )
        resultado = autorizacao.interpretar_retorno(retorno)
        assert (resultado.cstat, resultado.chave, resultado.autorizada) == ("215", None, False)

    def test_evento_registrado_so_com_protocolo_e_nunca_por_573(self) -> None:
        def ler(**campos):
            corpo = c.ret_evento("4" * 44, **campos)
            return evento.interpretar_retorno(etree.fromstring(corpo).find(f".//{NS}retEventoDCe"))

        assert ler().registrado and ler(cstat="155").registrado
        assert not ler(protocolo=None).registrado
        assert not ler(cstat="573").registrado
        assert not ler(protocolo="12345").registrado

    def test_xsd_carrega_cada_esquema_uma_vez(self) -> None:
        assert xsd.esquema("dce_v1.00.xsd") is xsd.esquema("dce_v1.00.xsd")


async def test_envio_exige_dce_assinada() -> None:
    with pytest.raises(ValueError, match="assinada"):
        await autorizacao.enviar(object(), url="https://x.invalid", dce_assinada=b"<DCe/>")


@pytest.mark.parametrize("ruim", ["\x00", "\x08"], ids=["nulo", "controle"])
def test_texto_relido_do_banco_com_caractere_fora_do_xml_e_erro_de_leiaute(ruim: str) -> None:
    """A API recusa na entrada; o gerador também é chamado com dado gravado antes dela."""
    raiz = etree.Element("raiz")
    with pytest.raises(ErroDCe) as recusa:
        gerador._sub(raiz, "xNome", f"NOME{ruim}")
    assert recusa.value.regra == REGRA_XSD and ruim not in str(recusa.value)
    with pytest.raises(ErroDCe):
        gerador._sub(raiz, "obsCont", None, xCampo=f"CAMPO{ruim}")
