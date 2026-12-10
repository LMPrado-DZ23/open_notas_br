"""Retorno do CT-e OS (`retCTeOS`) e montagem do `cteOSProc` validado no XSD oficial.

As respostas de teste são, elas próprias, validadas no `retCTeOS_v4.00.xsd`: um dublê fora do leiaute provaria
só que o código lê o dublê.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.cteos import SCHEMA_RETORNO, ErroCTeOS, validar_no_schema
from app.cteos.autorizacao import (
    ResultadoCTeOS,
    interpretar_retorno,
    montar_proc,
    validar_proc,
)
from app.cteos.gerador import gerar_assinado
from lxml import etree

from tests.cteos_comum import CHAVE, NS, dados, ret_cteos


@pytest.fixture(scope="module")
def assinado() -> bytes:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    return gerar_assinado(dados(), certificado)


@pytest.mark.parametrize(
    "resposta",
    [
        ret_cteos(envelope=False),
        ret_cteos("539", com_protocolo=False, envelope=False),
        ret_cteos("232", motivo="Rejeicao: IE do destinatario nao informada", envelope=False),
    ],
)
def test_respostas_de_teste_seguem_o_xsd_oficial(resposta) -> None:
    validar_no_schema(etree.fromstring(resposta), SCHEMA_RETORNO, rotulo="retCTeOS")


class TestInterpretacao:
    def test_autorizado_com_protocolo(self) -> None:
        resultado = interpretar_retorno(ret_cteos(envelope=False))
        assert resultado.autorizada is True
        assert resultado.cstat == "100"
        assert resultado.chave == CHAVE
        assert resultado.protocolo == "152260000000001"
        assert resultado.protocolo_xml is not None and b"protCTe" in resultado.protocolo_xml
        assert resultado.em_processamento is False

    def test_rejeicao_sem_protocolo(self) -> None:
        resultado = interpretar_retorno(
            ret_cteos("539", com_protocolo=False, motivo="Rejeicao: duplicidade", envelope=False)
        )
        assert resultado.autorizada is False
        assert resultado.cstat == "539"
        assert resultado.motivo == "Rejeicao: duplicidade"
        assert resultado.chave is None and resultado.protocolo is None

    def test_rejeicao_com_protocolo_usa_o_cstat_do_documento(self) -> None:
        resultado = interpretar_retorno(ret_cteos("232", motivo="Rejeicao: IE", envelope=False))
        assert resultado.autorizada is False
        assert resultado.cstat == "232"
        assert resultado.motivo == "Rejeicao: IE"

    def test_aceita_elemento_ja_lido(self) -> None:
        raiz = etree.fromstring(ret_cteos(envelope=False))
        assert interpretar_retorno(raiz).cstat == "100"

    def test_encontra_retcteos_dentro_de_outro_elemento(self) -> None:
        assert interpretar_retorno(ret_cteos()).cstat == "100"

    def test_resposta_que_nao_e_retcteos_recusa(self) -> None:
        with pytest.raises(ErroCTeOS, match="não é retCTeOS"):
            interpretar_retorno(f'<retCTe xmlns="{NS}"/>'.encode())

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroCTeOS, match="DOCTYPE"):
            interpretar_retorno(b'<!DOCTYPE r [<!ENTITY e "x">]><retCTeOS/>')

    def test_campos_vazios_viram_none(self) -> None:
        resultado = interpretar_retorno(
            f'<retCTeOS xmlns="{NS}" versao="4.00"><cStat> </cStat></retCTeOS>'.encode()
        )
        assert resultado.cstat == "" and resultado.motivo is None


class TestProc:
    def test_autorizado_monta_proc_valido_no_xsd(self, assinado) -> None:
        proc = interpretar_retorno(ret_cteos()).proc(assinado)
        assert proc is not None
        validar_proc(proc)
        raiz = etree.fromstring(proc)
        assert raiz.tag == f"{{{NS}}}cteOSProc"
        assert raiz.get("versao") == "4.00"
        assert [etree.QName(filho).localname for filho in raiz] == ["CTeOS", "protCTe"]

    def test_rejeicao_nao_monta_proc(self, assinado) -> None:
        assert interpretar_retorno(ret_cteos("539", com_protocolo=False)).proc(assinado) is None

    def test_cstat_100_sem_protocolo_nao_monta_proc(self, assinado) -> None:
        resultado = interpretar_retorno(ret_cteos(com_protocolo=False))
        assert resultado.autorizada is True
        assert resultado.proc(assinado) is None

    def test_protocolo_sem_nprot_nao_monta_proc(self, assinado) -> None:
        resultado = ResultadoCTeOS(
            cstat="100", motivo=None, chave=CHAVE, protocolo=None, protocolo_xml=b"<protCTe/>"
        )
        assert resultado.proc(assinado) is None

    def test_proc_com_documento_que_nao_e_cteos_recusa(self) -> None:
        with pytest.raises(ErroCTeOS, match="não é CTeOS"):
            montar_proc(f'<CTe xmlns="{NS}"/>'.encode(), b"<protCTe/>")

    def test_proc_invalido_no_xsd_recusa(self, assinado) -> None:
        protocolo = f'<protCTe xmlns="{NS}" versao="4.00"/>'.encode()
        with pytest.raises(ErroCTeOS, match="cteOSProc"):
            validar_proc(montar_proc(assinado, protocolo))
