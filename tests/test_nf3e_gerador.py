"""Gerador da NF3e: montagem no XSD oficial, chave, conferências do MOC/ONB-013 e leitura do retorno.

Sem banco e sem rede. Cada recusa tem o código estável da ONB-013 e a regra do MOC que a sustenta; cada
grupo montado é validado no `nf3e_v1.00.xsd` oficial (pacote da NT 2026.004 v1.02).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.nf3e import NS, ErroNF3e, ler_xml, validar
from app.nf3e.autorizacao import (
    chave_valida,
    extrair_prova,
    interpretar_retorno,
    montar_proc,
    prova_completa,
)
from app.nf3e.gerador import Identidade, chave_de, gerar_assinado, montar
from app.nf3e.pedido import FaturaNF3eIn, NF3eIn
from lxml import etree
from pydantic import ValidationError

from notasbr.chave import calcular_dv
from tests.nf3e_comum import PROTOCOLO, item, pedido, ret_nf3e
from tests.test_fase2_certificado import SENHA, gerar_pfx

IDENTIDADE = Identidade(numero=7, tp_amb="2", c_nf="1234567")


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA)


def _gerar(certificado, **extra) -> etree._Element:
    gerada = gerar_assinado(NF3eIn.model_validate(pedido(**extra)), IDENTIDADE, certificado)
    validar(gerada.xml)
    return ler_xml(gerada.xml)


def _t(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext(caminho, namespaces={"n": NS})


def _recusa(certificado, **extra) -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        gerar_assinado(NF3eIn.model_validate(pedido(**extra)), IDENTIDADE, certificado)
    return exc.value


class TestChave:
    def test_composicao_e_dv(self) -> None:
        chave = chave_de(NF3eIn.model_validate(pedido()), IDENTIDADE)
        assert chave[:2] == "43" and chave[2:6] == "2612" and chave[6:20] == "11222333000181"
        assert chave[20:22] == "66" and chave[22:25] == "001" and chave[25:34] == "000000007"
        assert chave[34] == "1" and chave[35] == "0" and chave[36:43] == "1234567"
        # Com CNPJ numérico, o DV ASCII-48 é o módulo 11 de sempre.
        assert calcular_dv(chave[:43]) == chave[43]
        assert chave_valida(chave)

    def test_cnpj_alfanumerico_usa_ascii_menos_48(self) -> None:
        dados = pedido()
        dados["emit"]["CNPJ"] = "12ABC34501DE35"
        chave = chave_de(NF3eIn.model_validate(dados), IDENTIDADE)
        assert chave[6:20] == "12ABC34501DE35"
        soma = sum(
            (ord(c) - 48) * (2, 3, 4, 5, 6, 7, 8, 9)[i % 8]
            for i, c in enumerate(reversed(chave[:43]))
        )
        assert chave[43] == ("0" if soma % 11 < 2 else str(11 - soma % 11))
        assert chave_valida(chave)

    @pytest.mark.parametrize(
        "chave",
        [
            None,
            "",
            "4326121122233300018166001000000001101234567",
            "4326121122233300018155001000000001101234567X",
        ],
    )
    def test_chave_invalida(self, chave) -> None:
        assert not chave_valida(chave)

    def test_modelo_e_dv_conferidos(self) -> None:
        chave = chave_de(NF3eIn.model_validate(pedido()), IDENTIDADE)
        outro_modelo = chave[:20] + "55" + chave[22:43]
        assert not chave_valida(outro_modelo + calcular_dv(outro_modelo))
        dv_errado = str((int(chave[43]) + 1) % 10)
        assert not chave_valida(chave[:43] + dv_errado)


class TestMontagem:
    def test_pedido_padrao_e_valido_e_completo(self, certificado) -> None:
        raiz = _gerar(certificado)
        assert _t(raiz, "n:infNF3e/n:ide/n:nNF") == "7"
        assert _t(raiz, "n:infNF3e/n:ide/n:finNF3e") == "1"
        assert _t(raiz, "n:infNF3e/n:ide/n:verProc").startswith("notasbr ")
        assert _t(raiz, "n:infNF3e/n:NFdet/n:det/n:detItem/n:prod/n:qFaturada") == "150.00"
        assert _t(raiz, "n:infNF3e/n:NFdet/n:det/n:detItem/n:prod/n:vItem") == "0.80"
        imposto = "n:infNF3e/n:NFdet/n:det/n:detItem/n:imposto"
        assert _t(raiz, f"{imposto}/n:ICMS00/n:pICMS") == "17.00"
        assert _t(raiz, f"{imposto}/n:PIS/n:pPIS") == "1.65"
        assert _t(raiz, f"{imposto}/n:IBSCBS/n:gIBSCBS/n:gIBSUF/n:pIBSUF") == "0.10"
        assert _t(raiz, f"{imposto}/n:IBSCBS/n:gIBSCBS/n:vIBS") == "0.12"
        tot = "n:infNF3e/n:total"
        assert _t(raiz, f"{tot}/n:ICMSTot/n:vICMS") == "20.40"
        assert _t(raiz, f"{tot}/n:IBSCBSTot/n:gIBS/n:vIBS") == "0.12"
        assert _t(raiz, f"{tot}/n:IBSCBSTot/n:gCBS/n:vCBS") == "1.08"
        assert _t(raiz, "n:infNF3e/n:gANEEL/n:gHistFat/n:gGrandFat/n:vFat") == "150.00"
        assert _t(raiz, "n:infNF3e/n:infAdic/n:infCpl") == "CONTA DE TESTE"

    def test_vtotdfe_soma_ibs_e_cbs_desde_a_incidencia(self, certificado) -> None:
        """NT NF3e 2027.001 v1.00 §5, p. 9 (365)."""
        for quando, total in (
            ("2027-02-28T23:59:00-03:00", "120.00"),
            ("2027-03-01T00:00:00-03:00", "121.20"),
        ):
            raiz = _gerar(certificado, dhEmi=quando)
            assert _t(raiz, "n:infNF3e/n:total/n:vTotDFe") == total

    def test_grupos_opcionais_e_variacoes(self, certificado) -> None:
        dados = pedido(
            itens=[
                item(
                    ICMS={"CST": "40", "vICMSDeson_cents": 500, "cBenef": "RS000001"},
                    PIS=None,
                    COFINS=None,
                    PISEfet={
                        "vBCPISEfet_cents": 12000,
                        "pPISEfet_ppm": 16500,
                        "vPISEfet_cents": 198,
                    },
                    COFINSEfet={
                        "vBCCOFINSEfet_cents": 12000,
                        "pCOFINSEfet_ppm": 76000,
                        "vCOFINSEfet_cents": 912,
                    },
                    IBSCBS={"CST": "410", "cClassTrib": "410001"},
                ),
                item(
                    ICMS={
                        "CST": "90",
                        "vBC_cents": 12000,
                        "pICMS_ppm": 120000,
                        "vICMS_cents": 1440,
                        "pFCP_ppm": 20000,
                        "vFCP_cents": 240,
                    },
                    PIS=None,
                    COFINS=None,
                    IBSCBS=None,
                    CFOP=None,
                ),
            ],
            vNF_cents=24000,
            gMed=[],
            infAdic={"infAdFisco": "INFORMACAO DO FISCO"},
        )
        dados["dest"] = {**dados["dest"], "CPF": None, "CNPJ": "11444777000161", "IE": "0960000002"}
        dados["dest"]["indIEDest"] = "1"
        dados["emit"]["xFant"] = "ENERGIA"
        dados["gFat"] = {
            **dados["gFat"],
            "codDebAuto": None,
            "codBanco": "001",
            "codAgencia": "1234",
        }
        raiz = _gerar(certificado, **dados)
        imposto = "n:infNF3e/n:NFdet/n:det/n:detItem/n:imposto"
        assert _t(raiz, f"{imposto}/n:ICMS40/n:cBenef") == "RS000001"
        assert raiz.find(".//n:IBSCBSTot", namespaces={"n": NS}) is None
        assert raiz.find(".//n:gMed", namespaces={"n": NS}) is None
        assert _t(raiz, "n:infNF3e/n:total/n:ICMSTot/n:vFCP") == "2.40"
        assert _t(raiz, "n:infNF3e/n:total/n:vPISEfet") == "1.98"
        assert _t(raiz, "n:infNF3e/n:gFat/n:codBanco") == "001"
        assert raiz.find(".//n:infCpl", namespaces={"n": NS}) is None

    def test_substituicao_com_gsub(self, certificado) -> None:
        anterior = chave_de(NF3eIn.model_validate(pedido()), IDENTIDADE)
        raiz = _gerar(certificado, finNF3e="2", gSub={"chNF3e": anterior, "motSub": "01"})
        assert _t(raiz, "n:infNF3e/n:gSub/n:chNF3e") == anterior

    def test_destinatario_estrangeiro(self, certificado) -> None:
        dados = pedido()
        dados["dest"] = {**dados["dest"], "CPF": None, "idOutros": "PASSAPORTE1"}
        assert _t(_gerar(certificado, **dados), "n:infNF3e/n:dest/n:idOutros") == "PASSAPORTE1"

    def test_uf_sem_qrcode_publicado(self) -> None:
        dados = pedido()
        dados["emit"]["enderEmit"]["UF"] = "PR"
        modelo = NF3eIn.model_validate(dados)
        with pytest.raises(ErroNF3e, match="QR Code") as exc:
            montar(modelo, IDENTIDADE, chave_de(modelo, IDENTIDADE))
        assert "§9.2" in exc.value.regra

    def test_aliquota_que_o_tipo_nao_representa(self, certificado) -> None:
        # pICMS é TDec_0302 (duas casas): 17,555 % não cabe; o ICMS confere, a montagem recusa.
        icms = {"CST": "00", "vBC_cents": 12000, "pICMS_ppm": 175550, "vICMS_cents": 2107}
        with pytest.raises(ErroNF3e, match="pICMS"):
            gerar_assinado(
                NF3eIn.model_validate(pedido(itens=[item(ICMS=icms)])), IDENTIDADE, certificado
            )

    def test_icms00_sem_base_e_fora_do_xsd(self, certificado) -> None:
        with pytest.raises(ErroNF3e, match="leiaute do NF3e"):
            gerar_assinado(
                NF3eIn.model_validate(pedido(itens=[item(ICMS={"CST": "00"})])),
                IDENTIDADE,
                certificado,
            )


class TestConferencias:
    def test_finalidade_3_descontinuada(self, certificado) -> None:
        erro = _recusa(certificado, finNF3e="3")
        assert erro.codigo == "REGRA_LEIAUTE"
        assert "370" in erro.extras["detalhes"][0]["regra"]

    def test_substituicao_sem_gsub(self, certificado) -> None:
        erro = _recusa(certificado, finNF3e="2")
        assert "G49 (411)" in erro.extras["detalhes"][0]["regra"]

    def test_normal_com_gsub(self, certificado) -> None:
        anterior = chave_de(NF3eIn.model_validate(pedido()), IDENTIDADE)
        erro = _recusa(certificado, gSub={"chNF3e": anterior, "motSub": "01"})
        assert "G51 (412)" in erro.extras["detalhes"][0]["regra"]

    def test_vprod_fora_da_tolerancia_de_dez_centavos(self, certificado) -> None:
        dentro = pedido(itens=[item(vProd_cents=12010)], vNF_cents=12010)
        dentro["itens"][0]["ICMS"]["vBC_cents"] = 12010
        dentro["itens"][0]["ICMS"]["vICMS_cents"] = 2042
        dentro["itens"][0]["PIS"] = None
        dentro["itens"][0]["COFINS"] = None
        dentro["itens"][0]["IBSCBS"] = None
        _gerar(certificado, **dentro)
        erro = _recusa(certificado, itens=[item(vProd_cents=12011)], vNF_cents=12011)
        assert erro.codigo == "REGRA_LEIAUTE"
        detalhe = erro.extras["detalhes"][0]
        assert detalhe["tag"] == "prod/vProd" and "G110 (435)" in detalhe["regra"]

    def test_so_item_de_deducao_deixa_a_soma_negativa(self, certificado) -> None:
        erro = _recusa(certificado, itens=[item(cClass="5000101")], vNF_cents=0)
        assert erro.codigo == "REGRA_LEIAUTE"
        negativos = {d["tag"] for d in erro.extras["detalhes"] if "soma negativa" in d["regra"]}
        assert {"total/vProd", "total/ICMSTot/vBC", "total/IBSCBSTot/vBCIBSCBS"} <= negativos

    @pytest.mark.parametrize(
        ("grupo", "campo", "tag"),
        [
            ("ICMS", "vICMS_cents", "ICMS/vICMS"),
            ("PIS", "vPIS_cents", "PIS/vPIS"),
            ("COFINS", "vCOFINS_cents", "COFINS/vCOFINS"),
        ],
    )
    def test_valor_diferente_de_base_vezes_aliquota(self, certificado, grupo, campo, tag) -> None:
        errado = item()
        errado[grupo][campo] += 1
        erro = _recusa(certificado, itens=[errado])
        assert erro.codigo == "TRIBUTO_INCONSISTENTE"
        (detalhe,) = erro.extras["detalhes"]
        assert detalhe["tag"] == tag and detalhe["recebido"] == detalhe["esperado"] + 1
        assert detalhe["regra"].startswith("nbr5891-half-even-v1")

    def test_fcp_efetivos_e_ibs_cbs_conferidos(self, certificado) -> None:
        errado = item(
            ICMS={
                "CST": "90",
                "vBC_cents": 12000,
                "pICMS_ppm": 120000,
                "vICMS_cents": 1440,
                "pFCP_ppm": 20000,
                "vFCP_cents": 241,
            },
            PISEfet={"vBCPISEfet_cents": 12000, "pPISEfet_ppm": 16500, "vPISEfet_cents": 199},
            COFINSEfet={
                "vBCCOFINSEfet_cents": 12000,
                "pCOFINSEfet_ppm": 76000,
                "vCOFINSEfet_cents": 913,
            },
        )
        errado["IBSCBS"]["gIBSCBS"].update(vIBSUF_cents=13, vIBSMun_cents=1, vCBS_cents=109)
        erro = _recusa(certificado, itens=[errado])
        tags = {d["tag"] for d in erro.extras["detalhes"]}
        assert tags == {
            "ICMS/vFCP",
            "PISEfet/vPISEfet",
            "COFINSEfet/vCOFINSEfet",
            "IBSCBS/gIBSUF/vIBSUF",
            "IBSCBS/gIBSMun/vIBSMun",
            "IBSCBS/gCBS/vCBS",
        }

    def test_meio_centavo_empata_para_o_par(self, certificado) -> None:
        # 12 345 x 1 % = 123,45 centavos -> 123; 12 350 x 1 % = 123,5 -> 124 (par); 12 250 x 1 % -> 122 (par).
        for base, esperado in ((12345, 123), (12350, 124), (12250, 122)):
            correto = item(
                vProd_cents=base,
                qFaturada_dec="1",
                vItem_dec=f"{base / 100:.2f}",
                ICMS={"CST": "00", "vBC_cents": base, "pICMS_ppm": 10000, "vICMS_cents": esperado},
                PIS=None,
                COFINS=None,
                IBSCBS=None,
            )
            _gerar(certificado, itens=[correto], vNF_cents=base)

    def test_vnf_diferente_da_soma(self, certificado) -> None:
        erro = _recusa(certificado, vNF_cents=11999)
        assert erro.codigo == "TOTAL_DIVERGENTE"
        assert erro.extras["detalhes"][0]["diferenca"] == -1


class TestPedido:
    def test_destinatario_com_dois_documentos(self) -> None:
        dados = pedido()
        dados["dest"]["CNPJ"] = "11444777000161"
        with pytest.raises(ValidationError, match="exatamente um"):
            NF3eIn.model_validate(dados)

    @pytest.mark.parametrize(
        "forma",
        [
            {"codDebAuto": "1", "codBanco": "001", "codAgencia": "1"},
            {"codBanco": "001"},
            {},
        ],
    )
    def test_fatura_com_forma_de_pagamento_ambigua(self, forma) -> None:
        base = {k: v for k, v in pedido()["gFat"].items() if k != "codDebAuto"}
        with pytest.raises(ValidationError, match="codDebAuto"):
            FaturaNF3eIn.model_validate({**base, **forma})

    def test_historico_exige_treze_meses(self) -> None:
        dados = pedido()
        dados["gHistFat"][0]["gGrandFat"].pop()
        with pytest.raises(ValidationError):
            NF3eIn.model_validate(dados)


class TestRetorno:
    def test_autorizado_monta_proc(self, certificado) -> None:
        gerada = gerar_assinado(NF3eIn.model_validate(pedido()), IDENTIDADE, certificado)
        elemento = ler_xml(ret_nf3e(gerada.chave, soap=False))
        resultado = interpretar_retorno(elemento)
        assert resultado.autorizada and resultado.protocolo == PROTOCOLO
        proc = resultado.proc(gerada.xml)
        prova = extrair_prova(proc.decode())
        assert prova_completa(prova, tp_amb="2")
        assert not prova_completa(prova, tp_amb="1")
        assert not prova_completa({**prova, "nProt": "123"}, tp_amb="2")
        # 15 posições é o protocolo da NF-e; o da NF3e (`TProt`) tem 16.
        assert not prova_completa({**prova, "nProt": PROTOCOLO[:15]}, tp_amb="2")
        assert not prova_completa({**prova, "dhRecbto": None}, tp_amb="2")

    def test_sem_protocolo_nao_ha_proc(self, certificado) -> None:
        gerada = gerar_assinado(NF3eIn.model_validate(pedido()), IDENTIDADE, certificado)
        rejeitado = interpretar_retorno(
            ler_xml(ret_nf3e(gerada.chave, "228", com_protocolo=False, soap=False))
        )
        assert (rejeitado.cstat, rejeitado.autorizada, rejeitado.proc(gerada.xml)) == (
            "228",
            False,
            None,
        )

    def test_retorno_de_outro_tipo_e_erro(self) -> None:
        with pytest.raises(ErroNF3e, match="não é retNF3e"):
            interpretar_retorno(etree.fromstring(f'<retEventoNF3e xmlns="{NS}"/>'))

    def test_proc_exige_nf3e(self) -> None:
        with pytest.raises(ErroNF3e, match="não é NF3e"):
            montar_proc(f'<outro xmlns="{NS}"/>'.encode(), b"<protNF3e/>")

    def test_prova_vazia(self) -> None:
        assert (
            extrair_prova(None)
            == extrair_prova(f'<nf3eProc xmlns="{NS}"/>')
            == dict.fromkeys(("cStat", "xMotivo", "nProt", "chave", "tpAmb", "dhRecbto", "digVal"))
        )


class TestLeitura:
    def test_doctype_e_malformado_sao_recusados(self) -> None:
        with pytest.raises(ErroNF3e, match="DOCTYPE"):
            ler_xml(b'<!DOCTYPE x [<!ENTITY a "b">]><x/>')
        with pytest.raises(ErroNF3e, match="malformado"):
            ler_xml(b"<x>")

    @pytest.mark.parametrize("codificacao", ["utf-16", "utf-8"])
    def test_doctype_em_qualquer_codificacao(self, codificacao) -> None:
        """A busca de bytes `<!DOCTYPE` não via o texto em UTF-16; a conferência é no documento lido."""
        xml = f'<?xml version="1.0" encoding="{codificacao}"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'
        with pytest.raises(ErroNF3e, match="DOCTYPE"):
            ler_xml(xml.encode(codificacao))
        with pytest.raises(ErroNF3e, match="DOCTYPE"):
            ler_xml(
                f'<?xml version="1.0" encoding="{codificacao}"?><!DOCTYPE x><x/>'.encode(
                    codificacao
                )
            )


class TestContingenciaOffline:
    """Anexo I, G04 e G05: `dhCont`/`xJust` só e sempre com `tpEmis` 2 (a rota já recusa; o gerador também)."""

    @pytest.mark.parametrize(
        ("identidade", "regra"),
        [
            (Identidade(numero=7, tp_amb="2", c_nf="1234567", tp_emis="2"), "G05 (416)"),
            (
                Identidade(
                    numero=7,
                    tp_amb="2",
                    c_nf="1234567",
                    tp_emis="2",
                    dh_cont=datetime(2026, 12, 10, 9, 0, tzinfo=FUSO_BRASILIA),
                ),
                "G05 (416)",
            ),
            (
                Identidade(
                    numero=7, tp_amb="2", c_nf="1234567", x_just="Falha de comunicacao com a UF"
                ),
                "G04 (415)",
            ),
        ],
    )
    def test_dhcont_xjust(self, certificado, identidade, regra) -> None:
        with pytest.raises(ErroDeCliente) as exc:
            gerar_assinado(NF3eIn.model_validate(pedido()), identidade, certificado)
        assert regra in exc.value.extras["detalhes"][0]["regra"]

    def test_offline_valida_no_xsd_com_tpemis_2_e_sign(self, certificado) -> None:
        identidade = Identidade(
            numero=7,
            tp_amb="2",
            c_nf="1234567",
            tp_emis="2",
            dh_cont=datetime(2026, 12, 10, 9, 0, tzinfo=FUSO_BRASILIA),
            x_just="Falha de comunicacao com a UF",
        )
        gerada = gerar_assinado(NF3eIn.model_validate(pedido()), identidade, certificado)
        validar(gerada.xml)
        assert gerada.chave[34] == "2"
        raiz = ler_xml(gerada.xml)
        assert _t(raiz, "n:infNF3e/n:ide/n:tpEmis") == "2"
        assert "&sign=" in (_t(raiz, "n:infNF3eSupl/n:qrCodNF3e") or "")
