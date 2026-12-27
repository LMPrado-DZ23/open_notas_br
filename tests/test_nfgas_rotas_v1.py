"""NFGas (modelo 76) pela rota real `/v1/nfgas`, PostgreSQL real e transporte falso (nada sai da máquina).

Prova, por célula da matriz da NFGas (o fluxo é o do núcleo comum, provado também pela NFCom):

- **geração**: XML conferido campo a campo contra o pedido, chave do MOC §2.1.3 (`Id` "NFGas" + chave, cNF de 7,
  site 0), `xMun` do IBGE, QR Code da página oficial (§9.2.1) e o XSD oficial (PL NT2026.004 RTC 1.02);
- **pedido**: 409 para `finNFGas`/`tpFat` fora da entrega, G67 (gFat) e NT 2026.004 regra 09 (gAgencia), G70,
  NT 2026.004 rejeição 1050 (vProdLiq), NBR 5891 nos tributos e totais com o sinal do `cClass`;
- **assinatura**: DigestValue e SignatureValue recalculados sem `signxml`;
- **transmissão e autorização**: envelope SOAP 1.2 com a NFGas em GZip + Base64 em `nfgasDadosMsg`; só 100/150 com
  `nProt` de 16 dígitos desta chave e ambiente autoriza; timeout, SOAP Fault, circuito aberto;
- **consulta, status, cancelamento, armazenamento, numeração e produção desligada**;
- **dado do consumidor fora de log e de mensagem de erro**.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import logging
import uuid

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import dispose_engine
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import select

from tests import nfgas_comum as c
from tests.idempotencia_comum import com_chave
from tests.verificacao_xmldsig import adulterar_um_byte, erros_xsd, verificar_assinatura

NS = f"{{{c.NS}}}"


def _pedido(**extra) -> dict:
    return {
        "serie": 1,
        "dhEmi": c.DH_EMI,
        "emitente": c.emitente(),
        "documento": c.documento(),
        **extra,
    }


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _autorizador(estado, *, recepcao=None, consulta=None, evento=None, status=None, enviados=None):
    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append({"url": url, "corpo": corpo})
        if b"eventoNFGas" in corpo:
            return evento(corpo)
        if b"consSitNFGas" in corpo:
            return consulta(corpo)
        if b"consStatServNFGas" in corpo:
            return status(corpo)
        return recepcao(corpo)

    estado["impl"] = responder


async def _emitir(cliente, tenant, **extra):
    return await cliente.post(
        "/v1/nfgas/emitir", json=_pedido(**extra), headers=com_chave(tenant["cabecalho"])
    )


async def _autorizada(cliente, tenant, transporte_falso) -> str:
    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
    resposta = await _emitir(cliente, tenant)
    assert resposta.status_code == 200 and resposta.json()["autorizado"], resposta.text
    return resposta.json()["chave"]


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


def _icms(documento: dict, imposto: dict, **icmstot: int) -> dict:
    """Troca o ICMS do item único e o `ICMSTot` correspondente."""
    base = documento["det"][0]["imposto"]
    for tag in ("orig", "ICMS00", "ICMS40", "ICMS90", "indSemCST"):
        base.pop(tag, None)
    base.update(imposto)
    documento["total"]["ICMSTot"] = {
        "vBC_cents": 0,
        "vICMS_cents": 0,
        "vICMSDeson_cents": 0,
        "vFCP_cents": 0,
        **icmstot,
    }
    return documento


class TestGeracao:
    async def test_xml_confere_com_o_pedido_e_passa_no_xsd_oficial(self, cliente, tenant) -> None:
        resposta = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        xml = resposta.content
        assert erros_xsd(xml, "nfgas-1.00/nfgas_v1.00.xsd") == []
        raiz = etree.fromstring(xml)
        inf = raiz.find(f"{NS}infNFGas")
        assert inf.attrib["Id"].startswith("NFGas")
        chave = inf.attrib["Id"][5:]
        # MOC §2.1.3: cUF, AAMM, CNPJ, 76, série, número, tpEmis 1, site 0, cNF de 7, DV.
        assert chave[:2] == "43" and chave[6:20] == c.emitente()["CNPJ"] and chave[20:22] == "76"
        assert chave[22:25] == "001" and chave[25:34] == "000000001" and chave[34:36] == "10"
        assert inf.findtext(f"{NS}ide/{NS}cNF") == chave[36:43]
        assert (
            inf.findtext(f"{NS}ide/{NS}finNFGas") == "0"
            and inf.findtext(f"{NS}ide/{NS}tpFat") == "1"
        )
        assert inf.findtext(f"{NS}emit/{NS}IE") == "0960012345"
        assert inf.findtext(f"{NS}emit/{NS}enderEmit/{NS}xMun") == "Porto Alegre"
        assert inf.findtext(f"{NS}instalacao/{NS}idInstalacao") == "INS-0001"
        assert inf.find(f"{NS}gMed").attrib["nMed"] == "01"
        assert inf.findtext(f"{NS}gMed/{NS}vMedAtu") == "1100.00"
        normal = inf.find(f"{NS}det/{NS}gNormal")
        assert inf.find(f"{NS}det").attrib["nItem"] == "1"
        assert normal.findtext(f"{NS}gTarif/{NS}vTarifAplic") == "2.50000000"
        prod = normal.find(f"{NS}prod")
        assert prod.findtext(f"{NS}gMedicao/{NS}gMedida/{NS}vMed") == "100.00"
        assert prod.findtext(f"{NS}CFOP") == "5352"
        assert (
            prod.findtext(f"{NS}vProd") == "250.00" and prod.findtext(f"{NS}qFaturada") == "100.00"
        )
        imposto = normal.find(f"{NS}imposto")
        assert imposto.findtext(f"{NS}orig") == "0"
        assert imposto.findtext(f"{NS}ICMS00/{NS}pICMS") == "17.00"
        assert imposto.findtext(f"{NS}ICMS00/{NS}vICMS") == "42.50"
        assert imposto.findtext(f"{NS}IBSCBS/{NS}gIBSCBS/{NS}gIBSUF/{NS}pIBSUF") == "0.10"
        assert imposto.findtext(f"{NS}IBSCBS/{NS}gIBSCBS/{NS}gCBS/{NS}vCBS") == "2.25"
        assert imposto.findtext(f"{NS}PIS/{NS}vPIS") == "1.62"
        assert imposto.findtext(f"{NS}TxReg/{NS}vTaxa") == "1.25"
        total = inf.find(f"{NS}total")
        assert total.findtext(f"{NS}vNF") == "250.00" and total.findtext(f"{NS}vTxReg") == "1.25"
        # O XSD exige o ICMS ST no total; o motor não aceita grupo de ST, então sai zerado.
        assert [total.findtext(f"{NS}ICMSTot/{NS}{tag}") for tag in ("vBCST", "vST", "vFCPST")] == [
            "0.00",
            "0.00",
            "0.00",
        ]
        # NT 2026.004 §4: em 2026 vTotDFe = vNF.
        assert total.findtext(f"{NS}vTotDFe") == "250.00"
        assert total.findtext(f"{NS}IBSCBSTot/{NS}gCBS/{NS}vCBS") == "2.25"
        assert inf.findtext(f"{NS}gAgencia/{NS}gHistCons/{NS}medMensal") == "95.00"
        assert raiz.findtext(f"{NS}infNFGasSupl/{NS}qrCodNFGas") == (
            f"https://dfe-portal.svrs.rs.gov.br/nfgas/qrCode?chNFGas={chave}&tpAmb=2"
        )

    async def test_grupos_opcionais_vao_ao_xml_e_passam_no_xsd(self, cliente, tenant) -> None:
        documento = c.documento()
        documento["dest"].update(
            {"CNPJ": "11222333000181", "CPF": None, "IE": "ISENTO", "NB": "1234567890"}
        )
        documento["instalacao"].update(
            {"nContrato": "CT-77", "xClasse": "OUTROS", "codRoteiroLeitura": "ROTA 12"}
        )
        documento["instalacao"]["tpClasse"] = "99"
        documento["gMed"][0].update(
            {"dMedProx": "2027-01-10", "descPontoCons": "COZINHA", "tpMedidor": "4"}
        )
        item = documento["det"][0]
        item["gTarif"][0].update({"dFimTarif": "2026-12-31", "vTarifAplic_dec": "0.12345678"})
        item["gTarif"][0]["vTarifAplic_dec"] = "2.5"
        item["prod"].update(
            {
                "fatorPCS_dec": "1.00",
                "fatorPTZ_dec": "1.00",
                "fatorP_dec": "1.01",
                "fatorT_dec": "1.02",
                "vItemLiq_dec": "2.4",
                "vProdLiq_cents": 24000,
            }
        )
        item["prod"]["gMedicao"]["gMedida"]["vMed_dec"] = "100.5"
        item["imposto"]["ICMS00"].update({"pFCP_ppm": 20000, "vFCP_cents": 500})
        item["infAdProd"] = "LEITURA REAL"
        documento["total"].update({"vProdLiq_cents": 24000})
        documento["total"]["ICMSTot"]["vFCP_cents"] = 500
        documento["gFat"].update(
            {
                "codDebAuto": None,
                "codBanco": "001",
                "codAgencia": "1234",
                "nFat": "77",
                "dApresFat": "2026-12-12",
                "gPIX": {"urlQRCodePIX": "pix://cobranca"},
                "enderCorresp": c.documento()["dest"]["enderDest"],
                "infAdFat": "FATURA DE TESTE",
            }
        )
        documento["gAgencia"].update(
            {"sitioAgenciaAtend": "https://agencia.example", "infAdReg": "AVISO DA REGULACAO"}
        )
        documento["gAgencia"]["gHistCons"][0]["gCons"][0].update(
            {"medDiaria_dec": "3", "consumo_dec": "90"}
        )
        documento["autXML"] = [{"CNPJ": "11222333000181"}, {"CPF": "12345678909"}]
        documento["infAdic"] = {"infAdFisco": "FISCO", "infCpl": ["AVISO AO CONSUMIDOR"]}
        documento["dest"] = {k: v for k, v in documento["dest"].items() if v is not None}
        documento["gFat"] = {k: v for k, v in documento["gFat"].items() if v is not None}

        resposta = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
        inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
        assert inf.findtext(f"{NS}det/{NS}gNormal/{NS}prod/{NS}vProdLiq") == "240.00"
        assert inf.findtext(f"{NS}total/{NS}vProdLiq") == "240.00"
        assert inf.findtext(f"{NS}total/{NS}ICMSTot/{NS}vFCP") == "5.00"
        assert inf.findtext(f"{NS}det/{NS}gNormal/{NS}imposto/{NS}ICMS00/{NS}pFCP") == "2.00"
        assert inf.findtext(f"{NS}gFat/{NS}codBanco") == "001"
        assert inf.findtext(f"{NS}gFat/{NS}infAdFat") == "FATURA DE TESTE"
        assert inf.findtext(f"{NS}gAgencia/{NS}infAdReg") == "AVISO DA REGULACAO"
        assert len(inf.findall(f"{NS}autXML")) == 2

    @pytest.mark.parametrize(
        ("imposto", "totais", "tags"),
        [
            (
                {
                    "orig": "1",
                    "ICMS40": {"CST": "40", "vICMSDeson_cents": 4250, "cBenef": "RS123456"},
                },
                {"vICMSDeson_cents": 4250},
                ("CST", "vICMSDeson", "cBenef"),
            ),
            ({"orig": "0", "ICMS40": {"CST": "41"}}, {}, ("CST",)),
            (
                {
                    "orig": "0",
                    "ICMS90": {
                        "CST": "90",
                        "vBC_cents": 25000,
                        "pICMS_ppm": 120000,
                        "vICMS_cents": 3000,
                        "vICMSDeson_cents": 100,
                        "cBenef": "RS12345678",
                        "pFCP_ppm": 20000,
                        "vFCP_cents": 500,
                    },
                },
                {
                    "vBC_cents": 25000,
                    "vICMS_cents": 3000,
                    "vICMSDeson_cents": 100,
                    "vFCP_cents": 500,
                },
                ("CST", "vBC", "pICMS", "vICMS", "vICMSDeson", "cBenef", "pFCP", "vFCP"),
            ),
            ({"orig": "0", "ICMS90": {"CST": "90"}}, {}, ("CST",)),
            ({"indSemCST": "1"}, {}, ()),
        ],
        ids=["icms40-com-desoneracao", "icms41", "icms90-completo", "icms90-vazio", "ind-sem-cst"],
    )
    async def test_cada_tributacao_de_icms_sai_na_ordem_do_xsd(
        self, cliente, tenant, imposto, totais, tags
    ) -> None:
        documento = _icms(c.documento(), imposto, **totais)
        if "indSemCST" in imposto:
            documento["det"][0]["prod"].pop("CFOP")

        resposta = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
        imposto_xml = etree.fromstring(resposta.content).find(
            f"{NS}infNFGas/{NS}det/{NS}gNormal/{NS}imposto"
        )
        if "indSemCST" in imposto:
            assert imposto_xml.find(f"{NS}orig") is None
            assert imposto_xml.findtext(f"{NS}indSemCST") == "1"
        else:
            grupo = next(g for g in imposto_xml if etree.QName(g).localname.startswith("ICMS"))
            assert tuple(etree.QName(f).localname for f in grupo) == tags

    async def test_medicao_sem_leitura_e_item_sem_gtarif(self, cliente, tenant) -> None:
        documento = c.documento()
        item = documento["det"][0]
        item.pop("gTarif")
        item["prod"]["gMedicao"] = {
            "nMed": "01",
            "tpMotNaoLeitura": "2",
            "xMotNaoLeitura": "IMOVEL FECHADO",
        }

        resposta = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
        prod = etree.fromstring(resposta.content).find(f"{NS}infNFGas/{NS}det/{NS}gNormal/{NS}prod")
        assert prod.findtext(f"{NS}gMedicao/{NS}tpMotNaoLeitura") == "2"
        assert prod.findtext(f"{NS}gMedicao/{NS}xMotNaoLeitura") == "IMOVEL FECHADO"
        assert prod.find(f"{NS}gMedicao/{NS}gMedida") is None

    async def test_assinatura_recalculada_sem_signxml_e_byte_adulterado_invalida(
        self, cliente, tenant
    ) -> None:
        from tests.verificacao_xmldsig import AssinaturaInvalida

        xml = (await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])).content

        assert verificar_assinatura(xml, tenant["cert_der"]).tag == f"{NS}infNFGas"
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), tenant["cert_der"])

    @pytest.mark.parametrize(
        ("mudar", "codigo", "trecho"),
        [
            (lambda d: d["ide"].update(finNFGas="3"), "REGRA_LEIAUTE", "G36 (rejeição 411"),
            (lambda d: d["ide"].update(tpFat="2"), "REGRA_LEIAUTE", "G168 (rejeição 273"),
            (lambda d: d.pop("gFat"), "REGRA_LEIAUTE", "G167"),
            (lambda d: d.pop("gAgencia"), "REGRA_LEIAUTE", "G169"),
            (lambda d: d["det"][0]["prod"].update(vProd_cents=25010), "REGRA_LEIAUTE", "G58"),
            (
                lambda d: d["det"][0]["prod"].update(fatorPCS_dec="1.5", vProd_cents=37500),
                "REGRA_LEIAUTE",
                "(rejeição 435): vItem x qFaturada, tolerância",
            ),
            (
                lambda d: d["det"][0]["prod"].update(vItemLiq_dec="2.4", vProdLiq_cents=23000),
                "REGRA_LEIAUTE",
                "1050",
            ),
            (lambda d: d["det"][0]["prod"].pop("CFOP"), "REGRA_LEIAUTE", "G66 (rejeição 540)"),
            (lambda d: d["det"][0]["prod"].update(CFOP="5102"), "REGRA_LEIAUTE", "G66a"),
            (
                lambda d: d["det"][0]["imposto"]["ICMS00"].update(vICMS_cents=4251),
                "TRIBUTO_INCONSISTENTE",
                "NBR 5891",
            ),
            (
                lambda d: d["det"][0]["imposto"]["ICMS00"].update(pFCP_ppm=20000, vFCP_cents=501),
                "TRIBUTO_INCONSISTENTE",
                "ICMS00.FCP",
            ),
            (
                lambda d: d["det"][0]["imposto"]["PIS"].update(vPIS_cents=163),
                "TRIBUTO_INCONSISTENTE",
                "PIS",
            ),
            (
                lambda d: d["det"][0]["imposto"]["COFINS"].update(vCOFINS_cents=751),
                "TRIBUTO_INCONSISTENTE",
                "COFINS",
            ),
            (
                lambda d: d["det"][0]["imposto"]["TxReg"].update(vTaxa_cents=126),
                "TRIBUTO_INCONSISTENTE",
                "TxReg",
            ),
            (
                lambda d: d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"].update(vIBS_cents=26),
                "TRIBUTO_INCONSISTENTE",
                "G96 (rejeição 317, p. 16)",
            ),
            (lambda d: d["total"].update(vNF_cents=24999), "TOTAL_DIVERGENTE", "vNF_cents"),
            (
                lambda d: d["total"]["ICMSTot"].update(vICMS_cents=4251),
                "TOTAL_DIVERGENTE",
                "ICMSTot.vICMS_cents",
            ),
            (lambda d: d["total"].update(vTxReg_cents=1), "TOTAL_DIVERGENTE", "vTxReg_cents"),
            (lambda d: d["total"].update(vTotDFe_cents=25050), "TOTAL_DIVERGENTE", "vTotDFe_cents"),
            (lambda d: d["total"].update(vProdLiq_cents=1), "TOTAL_DIVERGENTE", "vProdLiq_cents"),
            (lambda d: d["dest"]["enderDest"].update(cMun="3550308"), "REGRA_LEIAUTE", "G24"),
            (
                lambda d: d["det"][0]["prod"]["gMedicao"].update(nMed="02"),
                "REGRA_LEIAUTE",
                "keyref",
            ),
            (lambda d: d["gMed"].append(dict(d["gMed"][0])), "REGRA_LEIAUTE", "nMed repetido"),
            (lambda d: d["ide"].update(cMunFG="9999999"), "REGRA_LEIAUTE", "município inexistente"),
        ],
        ids=[
            "fin-3",
            "tpfat-2",
            "sem-gfat",
            "sem-gagencia",
            "g58",
            "g58-fator",
            "vprodliq",
            "sem-cfop",
            "cfop-fora-da-lista",
            "icms",
            "fcp",
            "pis",
            "cofins",
            "txreg",
            "vibs",
            "vnf",
            "total-icms",
            "total-txreg",
            "vtotdfe",
            "total-liquido",
            "cmun-de-outra-uf",
            "nmed-sem-gmed",
            "nmed-repetido",
            "cmunfg",
        ],
    )
    async def test_pedido_conferido_antes_de_numerar(
        self, cliente, tenant, mudar, codigo, trecho
    ) -> None:
        documento = c.documento()
        mudar(documento)

        recusado = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert recusado.status_code in (409, 422), recusado.text
        assert recusado.json()["codigo"] == codigo
        assert trecho in recusado.text
        aceito = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
        assert etree.fromstring(aceito.content).find(f"{NS}infNFGas/{NS}ide/{NS}nNF").text == "1"

    async def test_item_de_deducao_subtrai_e_valor_liquido_nao_vai_nele(
        self, cliente, tenant
    ) -> None:
        documento = c.documento()
        deducao = c.item()
        deducao.pop("gTarif")
        deducao["prod"].update(
            {
                "cClass": "5001001",
                "xProd": "DESCONTO TARIFA SOCIAL",
                "qFaturada_dec": "1",
                "vItem_dec": "10",
                "vProd_cents": 1000,
            }
        )
        deducao["prod"].pop("gMedicao")
        deducao["imposto"] = {
            "orig": "0",
            "ICMS40": {"CST": "40"},
            "IBSCBS": {"CST": "410", "cClassTrib": "410999"},
        }
        documento["det"].append(deducao)
        documento["total"].update({"vProd_cents": 24000, "vNF_cents": 24000})
        aceito = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert aceito.status_code == 200, aceito.text
        assert (
            etree.fromstring(aceito.content).findtext(f"{NS}infNFGas/{NS}total/{NS}vNF") == "240.00"
        )

        deducao["prod"].update({"vItemLiq_dec": "10", "vProdLiq_cents": 1000})
        recusado = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
        assert recusado.status_code == 422, recusado.text
        assert "não vai em item de dedução" in recusado.text

    async def test_valor_liquido_nao_vai_em_item_sem_cst_de_icms(self, cliente, tenant) -> None:
        documento = _icms(c.documento(), {"indSemCST": "1"})
        prod = documento["det"][0]["prod"]
        prod.pop("CFOP")
        prod.update({"vItemLiq_dec": "2.4", "vProdLiq_cents": 24000})
        documento["total"]["vProdLiq_cents"] = 24000

        recusado = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert recusado.status_code == 422, recusado.text
        assert "indSemCST" in recusado.text

    async def test_indsemcst_com_cfop_e_recusado(self, cliente, tenant) -> None:
        documento = _icms(c.documento(), {"indSemCST": "1"})

        recusado = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert recusado.status_code == 422, recusado.text
        assert "G67 (rejeição 541)" in recusado.text

    @pytest.mark.parametrize(
        "mudar",
        [
            lambda d: d["dest"].update(CNPJ="11222333000181"),
            lambda d: d["dest"].update(cNIS="123456789012345", NB="1234567890"),
            lambda d: d["det"][0]["prod"]["gMedicao"].update(tpMotNaoLeitura="1"),
            lambda d: d["det"][0]["prod"].update(vItemLiq_dec="2.4"),
            lambda d: d["gFat"].update(codBanco="001"),
            lambda d: d["gFat"].update(codDebAuto=None),
            lambda d: d.update(autXML=[{"CNPJ": "11222333000181", "CPF": "12345678909"}]),
            lambda d: d["det"][0]["imposto"].update(indSemCST="1"),
            lambda d: d["det"][0]["imposto"].update(ICMS40={"CST": "40"}),
            lambda d: d["det"][0]["imposto"].pop("ICMS00"),
            lambda d: d["det"][0]["imposto"]["ICMS00"].update(pFCP_ppm=20000),
            lambda d: d["det"][0]["imposto"].update(ICMS40={"CST": "40", "cBenef": "RS123456"}),
            lambda d: d["det"][0]["imposto"].update(
                ICMS00=None, ICMS90={"CST": "90", "vBC_cents": 25000}
            ),
            lambda d: d["det"][0]["prod"]["gMedicao"].update(xMotNaoLeitura="X"),
        ],
        ids=[
            "dois-ids",
            "nis-e-nb",
            "medida-e-motivo",
            "liquido-sem-par",
            "debito-e-banco",
            "sem-debito",
            "autxml-duplo",
            "icms-e-semcst",
            "dois-icms",
            "sem-icms",
            "fcp-pela-metade",
            "desoneracao-pela-metade",
            "icms90-base-pela-metade",
            "motivo-so-com-motivo",
        ],
    )
    async def test_escolhas_do_xsd_recusadas_na_entrada(self, cliente, tenant, mudar) -> None:
        documento = c.documento()
        mudar(documento)
        documento["gFat"] = {k: v for k, v in documento["gFat"].items() if v is not None}
        documento["det"][0]["imposto"] = {
            k: v for k, v in documento["det"][0]["imposto"].items() if v is not None
        }

        recusado = await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )

        assert recusado.status_code == 422, recusado.text

    async def test_serie_esgotada_recusa_sem_gravar(self, cliente, tenant, sessao_db) -> None:
        from app.db.models import NumeracaoIdentidade

        assert (
            await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
        ).status_code == 200
        contador = (await sessao_db.scalars(select(NumeracaoIdentidade))).one()
        contador.proximo_numero = 1_000_000_000
        await sessao_db.commit()

        recusado = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])

        assert recusado.status_code == 422, recusado.text
        assert recusado.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "use outra série" in recusado.json()["detail"]
        assert len((await sessao_db.scalars(select(FiscalDocument))).all()) == 1

    async def test_qualquer_uf_vai_a_svrs_e_sem_certificado_recusa(
        self, cliente, sessao_db, tenant
    ) -> None:
        from app.db.models.tenant import TenantCertificate

        emitente = c.emitente()
        emitente["enderEmit"].update({"cMun": "3550308", "UF": "SP", "CEP": "01001000"})
        documento = c.documento()
        documento["ide"]["cMunFG"] = "3550308"
        sp = await cliente.post(
            "/v1/nfgas",
            json=_pedido(emitente=emitente, documento=documento),
            headers=tenant["cabecalho"],
        )
        assert sp.status_code == 200, sp.text
        assert (
            etree.fromstring(sp.content)
            .findtext(f"{NS}infNFGasSupl/{NS}qrCodNFGas")
            .startswith("https://dfe-portal.svrs.rs.gov.br/nfgas/qrCode?chNFGas=35")
        )

        outro = await cliente.post(
            "/v1/nfgas",
            json=_pedido(emitente=c.emitente(CNPJ="99888777000190")),
            headers=tenant["cabecalho"],
        )
        assert outro.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        for certificado in (await sessao_db.scalars(select(TenantCertificate))).all():
            await sessao_db.delete(certificado)
        await sessao_db.commit()
        sem = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
        assert sem.json()["codigo"] == "CERTIFICADO_AUSENTE"


class TestEmissao:
    async def test_100_grava_nfgasproc_valido_e_envelope_compactado(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados: list = []
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)),
            enviados=enviados,
        )

        resposta = await _emitir(cliente, tenant)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["cstat"] == "100"
        assert corpo["protocolo"] == c.PROTOCOLO
        assert enviados[0]["url"] == c.URL_RECEPCAO
        envelope = etree.fromstring(enviados[0]["corpo"])
        dados = envelope.find(
            ".//{http://www.portalfiscal.inf.br/NFGas/wsdl/NFGasRecepcao}nfgasDadosMsg"
        )
        assert dados is not None
        assert etree.fromstring(gzip.decompress(base64.b64decode(dados.text))).tag == f"{NS}NFGas"
        documento = await _documento(sessao_db, corpo["chave"])
        assert erros_xsd(documento.xml_autorizado.encode(), "nfgas-1.00/procNFGas_v1.00.xsd") == []
        xml = await cliente.get(f"/v1/nfgas/{corpo['chave']}/xml", headers=tenant["cabecalho"])
        assert xml.content == documento.xml_autorizado.encode()

    @pytest.mark.parametrize(
        "retorno",
        [
            lambda chave: c.ret_nfgas(chave, cstat="228", com_protocolo=False),
            lambda chave: c.ret_nfgas(chave, protocolo="343260000000012"),
            lambda chave: c.ret_nfgas("4" * 44),
            lambda chave: c.ret_nfgas(chave, tp_amb="1"),
        ],
        ids=["rejeicao", "nprot-15", "outra-chave", "outro-ambiente"],
    )
    async def test_sem_prova_nao_autoriza(self, cliente, tenant, transporte_falso, retorno) -> None:
        _autorizador(transporte_falso, recepcao=lambda corpo: retorno(c.chave_do_envio(corpo)))

        corpo = (await _emitir(cliente, tenant)).json()

        assert corpo["autorizado"] is False and corpo["protocolo"] is None
        assert corpo["cstat"] != "SEM_CONF"

    async def test_timeout_fault_e_circuito(
        self, cliente, tenant, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.dfe_servicos import servico
        from app.nfe.transporte import ErroSefazDefinitivo

        def sem_resposta(corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, recepcao=sem_resposta)
        timeout = await _emitir(cliente, tenant)
        assert timeout.status_code == 504
        situacao = (
            await cliente.get(
                f"/v1/nfgas/{timeout.json()['proxima_acao'].split('/')[3]}",
                headers=tenant["cabecalho"],
            )
        ).json()
        assert situacao["cstat"] is None and situacao["sem_confirmacao"] is True

        def fault(corpo):
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, recepcao=fault)
        assert (await _emitir(cliente, tenant)).json()[
            "codigo"
        ] == "AUTORIZADOR_INACESSIVEL"  # Fault como a queda

        async def aberto(*args, **kwargs):
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico, "executar", aberto)
        assert (await _emitir(cliente, tenant)).json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_producao_desligada_por_padrao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        resposta = await _emitir(cliente, tenant, ambiente="producao")

        assert resposta.status_code in (403, 409), resposta.text
        assert (await sessao_db.scalars(select(FiscalDocument))).all() == []

    async def test_sem_endpoint_recusa_antes_de_numerar(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        tenant = await c.tenant_nfgas(cliente, sessao_db)

        resposta = await _emitir(cliente, tenant)

        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


class TestConsultaEStatus:
    async def test_consulta_completa_a_prova_e_o_101_sem_o_evento_deixa_incerta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        def sem_resposta(corpo):
            raise TimeoutError("sem resposta")

        _autorizador(transporte_falso, recepcao=sem_resposta)
        chave = (await _emitir(cliente, tenant)).json()["proxima_acao"].split("/")[3]
        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave))
        assert (
            await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
        ).json()["autorizado"] is True

        _autorizador(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, cstat="101"))
        cancelada = (
            await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
        ).json()
        # 101 sozinho não prova o cancelamento (tests/test_dfe_servicos_prova.py): fica incerta.
        assert cancelada["cancelado"] is False and cancelada["cstat"] == "100"
        assert (cancelada["situacao_incerta"], cancelada["autorizado"]) == (True, False)

    async def test_status_do_servico(self, cliente, tenant, transporte_falso) -> None:
        enviados: list = []
        _autorizador(transporte_falso, status=lambda corpo: c.ret_status(), enviados=enviados)

        resposta = await cliente.get(
            "/v1/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["cstat"] == "107" and resposta.json()["em_operacao"] is True
        assert enviados[0]["url"] == c.URL_STATUS
        consulta = etree.fromstring(enviados[0]["corpo"]).find(f".//{NS}consStatServNFGas")
        assert consulta.findtext(f"{NS}xServ") == "STATUS"
        _autorizador(transporte_falso, status=lambda corpo: c.ret_status("108"))
        assert (
            await cliente.get(
                "/v1/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
            )
        ).json()["em_operacao"] is False

    @pytest.mark.parametrize("falha", ["timeout", "fault"])
    async def test_status_e_consulta_sem_resposta_ou_recusados(
        self, cliente, tenant, transporte_falso, falha
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        chave = await _autorizada(cliente, tenant, transporte_falso)

        def erro(corpo):
            if falha == "timeout":
                raise TimeoutError("sem resposta")
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, status=erro, consulta=erro)
        status = await cliente.get(
            "/v1/nfgas/status-servico", params={"uf": "RS"}, headers=tenant["cabecalho"]
        )
        consulta = await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
        codigo = "AUTORIZADOR_INACESSIVEL" if falha == "timeout" else "AUTORIZADOR_RECUSOU"
        assert status.json()["codigo"] == consulta.json()["codigo"] == codigo


class TestArmazenamentoEDanfgas:
    async def test_isolado_por_tenant_e_danfgas(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        from tests.golden_pdf import texto_normalizado

        chave = await _autorizada(cliente, tenant, transporte_falso)
        outro = await c.tenant_nfgas(cliente, sessao_db)
        for rota in (f"/v1/nfgas/{chave}", f"/v1/nfgas/{chave}/xml", f"/v1/nfgas/{chave}/danfgas"):
            assert (await cliente.get(rota, headers=outro["cabecalho"])).status_code == 404

        pdf = await cliente.get(f"/v1/nfgas/{chave}/danfgas", headers=tenant["cabecalho"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        texto = texto_normalizado(pdf.content)
        assert c.PROTOCOLO in texto and "FORNECIMENTO DE GAS CANALIZADO" in texto

    async def test_sem_xml_autorizado_e_409(self, cliente, tenant, transporte_falso) -> None:
        _autorizador(
            transporte_falso,
            recepcao=lambda corpo: c.ret_nfgas(
                c.chave_do_envio(corpo), cstat="228", com_protocolo=False
            ),
        )
        chave = (await _emitir(cliente, tenant)).json()["chave"]

        assert (
            await cliente.get(f"/v1/nfgas/{chave}/xml", headers=tenant["cabecalho"])
        ).status_code == 409


class TestCancelamento:
    async def test_135_grava_proc_e_repeticao_nao_reenvia(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        chave = await _autorizada(cliente, tenant, transporte_falso)
        enviados: list = []
        _autorizador(
            transporte_falso, evento=lambda corpo: c.ret_do_evento_enviado(corpo), enviados=enviados
        )
        pedido = {"justificativa": "Fatura emitida em duplicidade"}

        primeira = await cliente.post(
            f"/v1/nfgas/{chave}/cancelar", json=pedido, headers=tenant["cabecalho"]
        )
        segunda = await cliente.post(
            f"/v1/nfgas/{chave}/cancelar", json=pedido, headers=tenant["cabecalho"]
        )

        assert primeira.status_code == 200, primeira.text
        assert primeira.json()["cstat"] == "135" and primeira.json()["comprovado"] is True
        assert segunda.json()["duplicado"] is True and len(enviados) == 1
        registro = (await sessao_db.scalars(select(NfeEvento))).one()
        assert (
            erros_xsd(registro.proc_evento.encode(), "nfgas-1.00/procEventoNFGas_v1.00.xsd") == []
        )
        assert (await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])).json()[
            "cancelado"
        ]

    @pytest.mark.parametrize("falha", ["timeout", "fault"])
    async def test_cancelamento_sem_resposta_ou_recusado(
        self, cliente, tenant, transporte_falso, falha
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        chave = await _autorizada(cliente, tenant, transporte_falso)

        def erro(corpo):
            if falha == "timeout":
                raise TimeoutError("sem resposta")
            raise ErroSefazDefinitivo("soap:Receiver")

        _autorizador(transporte_falso, evento=erro)
        resposta = await cliente.post(
            f"/v1/nfgas/{chave}/cancelar",
            json={"justificativa": "Fatura emitida em duplicidade"},
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code in (502, 504), resposta.text


async def test_numeracao_concorrente_sem_repetir_nem_pular(
    cliente, sessao_db, transporte_falso
) -> None:
    """Cinco requisições simultâneas, cada uma com app e sessão próprios, recebem 1 a 5."""
    from app.main import criar_app

    tenant = await c.tenant_nfgas(cliente, sessao_db)
    await dispose_engine()

    async def uma() -> str:
        async with AsyncClient(
            transport=ASGITransport(app=criar_app()), base_url="http://teste"
        ) as outro:
            resposta = await outro.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
            assert resposta.status_code == 200, resposta.text
            return etree.fromstring(resposta.content).findtext(f"{NS}infNFGas/{NS}ide/{NS}nNF")

    numeros = await asyncio.gather(*(uma() for _ in range(5)))
    assert sorted(int(n) for n in numeros) == [1, 2, 3, 4, 5]


async def test_dado_do_consumidor_nao_vai_a_log_nem_a_mensagem_de_erro(
    cliente, tenant, transporte_falso, caplog
) -> None:
    """Nome, CPF, endereço e consumo do destinatário não aparecem em log nem no corpo de erro.

    Os níveis das bibliotecas são os que `configurar_logging` aplica em produção (`BIBLIOTECAS_QUE_VAZAM_DADO`:
    o `signxml` em DEBUG escreveria o documento canonicalizado); o resto fica em DEBUG.
    """
    from app.core.logging import BIBLIOTECAS_QUE_VAZAM_DADO

    for nome in BIBLIOTECAS_QUE_VAZAM_DADO:
        caplog.set_level(logging.WARNING, logger=nome)
    sensiveis = (
        "CONSUMIDOR DE TESTE",
        "12345678909",
        "1234567890X",
        "RUA DOS ANDRADAS",
        "MED-0001",
        "INS-0001",
        "CLI-0001",
    )
    caplog.set_level(logging.DEBUG)

    def sem_resposta(corpo):
        raise TimeoutError("sem resposta")

    _autorizador(transporte_falso, recepcao=sem_resposta)
    erros = [await _emitir(cliente, tenant)]
    documento = c.documento()
    documento["total"]["vNF_cents"] = 1
    erros.append(
        await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
    )
    documento = c.documento()
    documento["dest"]["CPF"] = "1234567890X"
    documento["dest"]["xNome"] = "C"
    erros.append(
        await cliente.post(
            "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
        )
    )
    metricas = await cliente.get("/metrics")

    for valor in sensiveis:
        assert valor not in caplog.text
        assert valor not in metricas.text
        for erro in erros:
            assert erro.status_code >= 400
            assert valor not in erro.text


async def test_chave_inexistente_e_404(cliente, tenant) -> None:
    chave = str(uuid.uuid4().int)[:44].ljust(44, "0")
    assert (await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])).status_code == 404
