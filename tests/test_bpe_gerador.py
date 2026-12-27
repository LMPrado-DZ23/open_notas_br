"""Pedido e gerador do BP-e (`app.bpe.pedido`, `app.bpe.gerador`): regras do MOC §5.3 conferidas antes de montar,
documento com todos os grupos aceito pelo XSD oficial, chave do §2.1, QR Code da página oficial, contingência com o
`sign` e a assinatura conferida com a chave do certificado. Sem banco e sem rede.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta, timezone

import pytest
from app.bpe import ErroBPe, gerador, qrcode, xsd
from app.bpe.pedido import (
    ContingenciaBPeIn,
    DocumentoBPeIn,
    EmitenteBPeIn,
    conferir,
    validade,
)
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import ErroDeCliente
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509 import load_der_x509_certificate
from lxml import etree
from pydantic import ValidationError

from notasbr.chave import ChaveAcesso, calcular_dv
from tests import bpe_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import certificado_der, erros_xsd, verificar_assinatura

NS = f"{{{c.NS}}}"
MOMENTO = c.MOMENTO
CONTINGENCIA = {
    "dhCont": (MOMENTO - timedelta(minutes=5)).isoformat(),
    "xJust": "falha de comunicacao com a sefaz",
}


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def certificado(pfx: bytes) -> CertificadoA1:
    return CertificadoA1.de_pfx(pfx, SENHA.decode())


def _modelos(emitente: dict, documento: dict) -> tuple[EmitenteBPeIn, DocumentoBPeIn]:
    return EmitenteBPeIn.model_validate(emitente), DocumentoBPeIn.model_validate(documento)


def _gerar(emitente: dict, documento: dict, certificado, *, ambiente: str = "2", contingencia=None):
    emit, doc = _modelos(emitente, documento)
    cont = ContingenciaBPeIn.model_validate(contingencia) if contingencia else None
    totais = conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao", contingencia=cont)
    identificacao = gerador.Identificacao(
        serie=7,
        numero=123456789,
        cbp="76543210",
        ambiente=ambiente,
        dh_emissao=MOMENTO,
        contingencia=cont,
    )
    return gerador.gerar_assinado(emit, doc, identificacao, totais, certificado, cuf="43")


def _completo() -> tuple[dict, dict]:
    """Todos os grupos opcionais que o motor monta: agência, comprador do exterior, passageiro completo, três
    trechos ferroviários com conexão, desconto, componentes, ICMS20 com desoneração, IBSCBS, cartão, autXML."""
    emitente = c.emitente(
        xFant="VIACAO",
        IEST="0960054321",
        IM="12345",
        CNAE="4922101",
        ISUFEmit="123456789",
        tpRegimeIBSCBS="4",
    )
    emitente["enderEmit"].update(
        {"xCpl": "SALA 2", "fone": "5133334444", "email": "fiscal@viacao.test"}
    )
    documento = c.documento()
    documento["ide"].update({"modal": "4", "UFFim": "SC", "cMunFim": c.FLORIANOPOLIS})
    documento["comp"] = {
        "xNome": "COMPRADOR DO EXTERIOR",
        "idEstrangeiro": "AB123456",
        "enderComp": {
            "xLgr": "RUA DE FORA",
            "nro": "1",
            "xBairro": "CENTRO",
            "cMun": "9999999",
            "UF": "EX",
            "cPais": "1058",
            "xPais": "BRASIL",
        },
    }
    documento["agencia"] = {
        "xNome": "AGENCIA DE VIAGENS",
        "CNPJ": "11444777000161",
        "enderAgencia": {
            "xLgr": "RUA DA AGENCIA",
            "nro": "10",
            "xBairro": "CENTRO",
            "cMun": c.PORTO_ALEGRE,
            "xMun": "PORTO ALEGRE",
            "UF": "RS",
            "CEP": "90010000",
        },
    }
    documento["infPassagem"]["infPassageiro"] = {
        "xNome": "PASSAGEIRO TESTE",
        "CPF": "12345678909",
        "tpDoc": "5",
        "nDoc": "XYZ123",
        "xDoc": "CARTEIRA FUNCIONAL",
        "dNasc": "1990-01-31",
        "fone": "51999998888",
        "email": "passageiro@teste.test",
    }
    conexao = c.EMBARQUE + timedelta(hours=3)
    documento["infViagem"] = [
        c.viagem(tpTrecho="2", prefixo="TREM-1"),
        c.viagem(tpTrecho="3", dhConexao=conexao.isoformat(), poltrona="0"),
        c.viagem(tpTrecho="3", dhConexao=(conexao + timedelta(hours=1)).isoformat(), poltrona=None),
    ]
    documento["infValorBPe"].update(
        {
            "vBPLiq_cents": 7000,
            "vDesconto_cents": 1000,
            "vPgto_cents": 7500,
            "vTroco_cents": 0,
            "tpDesconto": "99",
            "xDesconto": "DESCONTO DE FIDELIDADE",
            "cDesconto": "FID",
        }
    )
    documento["imp"] = {
        "ICMS20": {
            "CST": "20",
            "pRedBC_ppm": 100000,
            "vBC_cents": 7650,
            "pICMS_ppm": 120000,
            "vICMS_cents": 918,
            "vICMSDeson_cents": 102,
            "cBenef": "RS000001",
        },
        "vTotTrib_cents": 994,
        "infAdFisco": "Fisco no grupo de impostos",
        "IBSCBS": {**c.ibscbs(), "indDoacao": "1"},
        "vTotDFe_cents": 8500,
    }
    documento["pag"] = [
        {
            "tPag": "03",
            "vPag_cents": 5000,
            "card": {"tpIntegra": "1", "CNPJ": "11444777000161", "tBand": "01", "cAut": "A1"},
        },
        {"tPag": "99", "xPag": "VALE VIAGEM", "nDocPag": "VV-1", "vPag_cents": 2500},
    ]
    documento["autXML"] = [{"CNPJ": "11444777000161"}, {"CPF": "12345678909"}]
    documento["infAdic"] = {"infAdFisco": "Documento de teste", "infCpl": "Boa viagem"}
    return emitente, documento


def test_documento_completo_passa_no_xsd_e_a_assinatura_confere(pfx, certificado) -> None:
    chave, xml = _gerar(*_completo(), certificado)

    assert erros_xsd(xml, "bpe-1.00/bpe_v1.00.xsd") == []
    verificar_assinatura(xml, certificado_der(pfx, SENHA.decode()))
    inf = etree.fromstring(xml).find(f"{NS}infBPe")
    assert inf.findtext(f"{NS}emit/{NS}tpRegimeIBSCBS") == "4"
    assert inf.findtext(f"{NS}comp/{NS}enderComp/{NS}xMun") == "EXTERIOR"
    assert inf.findtext(f"{NS}agencia/{NS}enderAgencia/{NS}xMun") == "PORTO ALEGRE"
    assert inf.findtext(f"{NS}infPassagem/{NS}dhValidade") == "2027-12-15T10:00:00-03:00"
    viagens = inf.findall(f"{NS}infViagem")
    assert [v.findtext(f"{NS}tpTrecho") for v in viagens] == ["2", "3", "3"]
    assert viagens[2].find(f"{NS}poltrona") is None
    assert inf.findtext(f"{NS}infValorBPe/{NS}vBPLiq") == "70.00"
    assert inf.findtext(f"{NS}imp/{NS}ICMS/{NS}ICMS20/{NS}pRedBC") == "10.00"
    assert inf.findtext(f"{NS}imp/{NS}IBSCBS/{NS}gIBSCBS/{NS}gCBS/{NS}pCBS") == "0.90"
    # NT 2026.004 v1.02 §4: em 2026, vTotDFe = vBP.
    assert inf.findtext(f"{NS}imp/{NS}vTotDFe") == "85.00"
    assert inf.findtext(f"{NS}pag/{NS}card/{NS}tBand") == "01"
    assert [
        a.findtext(f"{NS}CNPJ") or a.findtext(f"{NS}CPF") for a in inf.findall(f"{NS}autXML")
    ] == [
        "11444777000161",
        "12345678909",
    ]
    assert chave[22:25] == "007" and chave[25:34] == "123456789" and chave[34] == "1"


def test_chave_do_moc_cbp_de_oito() -> None:
    chave = gerador.montar_chave(
        cuf="43",
        dh_emissao=MOMENTO,
        cnpj="11222333000181",
        serie=1,
        numero=42,
        tp_emis="2",
        cbp="00001234",
    )

    assert chave[:43] == "4326121122233300018163001000000042200001234"
    assert chave[43] == calcular_dv(chave[:43])
    lida = ChaveAcesso.parse(chave)
    assert (lida.modelo, lida.tp_emis, lida.c_nf) == ("63", "2", "00001234")


def test_chave_usa_o_mes_de_brasilia() -> None:
    """00:30 de 1º de janeiro em UTC ainda é dezembro em Brasília: o AAMM é 2612."""
    virada = datetime(2027, 1, 1, 0, 30, tzinfo=UTC)
    chave = gerador.montar_chave(
        cuf="43",
        dh_emissao=virada,
        cnpj="11222333000181",
        serie=1,
        numero=1,
        tp_emis="1",
        cbp="00000001",
    )
    assert chave[2:6] == "2612"


@pytest.mark.parametrize(
    "campos",
    [
        {"cuf": "4"},
        {"cnpj": "1122233300018"},
        {"serie": 1000},
        {"numero": 0},
        {"numero": 1_000_000_000},
        {"cbp": "1234567"},
    ],
)
def test_chave_recusa_campo_fora_da_largura(campos: dict) -> None:
    base = {
        "cuf": "43",
        "dh_emissao": MOMENTO,
        "cnpj": "11222333000181",
        "serie": 1,
        "numero": 1,
        "tp_emis": "1",
    }
    with pytest.raises(ErroBPe) as erro:
        gerador.montar_chave(**{**base, "cbp": "00000001", **campos})
    assert erro.value.regra.startswith("MOC BP-e 1.00b")


@pytest.mark.parametrize(
    ("ppm", "texto"), [(120000, "12.00"), (9000, "0.90"), (1, "0.0001"), (0, "0.00")]
)
def test_percentual_com_duas_ou_quatro_casas(ppm: int, texto: str) -> None:
    assert gerador.percentual(ppm) == texto


def test_cbp_aleatorio_tem_oito_digitos() -> None:
    assert len(gerador.cbp_aleatorio()) == 8 and gerador.cbp_aleatorio().isdigit()


def test_qrcode_por_autorizador_ambiente_e_sign() -> None:
    assert qrcode.montar(chave="4" * 44, uf="ms", ambiente="1") == (
        f"http://www.dfe.ms.gov.br/bpe/qrcode?chBPe={'4' * 44}&tpAmb=1"
    )
    assert qrcode.montar(chave="4" * 44, uf="SP", ambiente="2", sign="a+b/c=") == (
        f"https://homologacao.bpe.fazenda.sp.gov.br/BPe/qrcode?chBPe={'4' * 44}&tpAmb=2&sign=a+b/c="
    )
    assert qrcode.autorizador("RS") == "SVRS"
    with pytest.raises(qrcode.SemFonteOficial, match="GO"):
        qrcode.montar(chave="4" * 44, uf="GO", ambiente="2")


def test_xsd_recusa_com_a_regra_e_a_linha() -> None:
    with pytest.raises(ErroBPe) as erro:
        xsd.validar(f'<BPe xmlns="{c.NS}"/>'.encode(), "bpe_v1.00.xsd")

    assert "bpe_v1.00.xsd" in str(erro.value) and "linha 1" in str(erro.value)
    assert erro.value.regra.startswith("XSD oficial bpe_v1.00.xsd")


def test_producao_declara_1_no_ide_e_no_qrcode(certificado) -> None:
    _, xml = _gerar(c.emitente(), c.documento(), certificado, ambiente="1")

    raiz = etree.fromstring(xml)
    assert raiz.findtext(f"{NS}infBPe/{NS}ide/{NS}tpAmb") == "1"
    assert raiz.findtext(f"{NS}infBPeSupl/{NS}qrCodBPe").endswith("&tpAmb=1")
    assert raiz.findtext(f"{NS}infBPe/{NS}ide/{NS}dhEmi") == "2026-12-15T10:00:00-03:00"
    assert raiz.find(f"{NS}infBPe/{NS}ide/{NS}dhCont") is None
    assert raiz.find(f"{NS}infBPe/{NS}imp/{NS}vTotDFe") is None


def test_contingencia_offline_leva_dhcont_xjust_e_o_sign_da_chave(pfx, certificado) -> None:
    """MOC §12.1 e §12.2: tpEmis 2, dhCont e xJust no ide, e o sign RSA-SHA1 (Base64) da chave no QR Code."""
    chave, xml = _gerar(c.emitente(), c.documento(), certificado, contingencia=CONTINGENCIA)

    assert erros_xsd(xml, "bpe-1.00/bpe_v1.00.xsd") == []
    ide = etree.fromstring(xml).find(f"{NS}infBPe/{NS}ide")
    assert ide.findtext(f"{NS}tpEmis") == "2" and chave[34] == "2"
    assert ide.findtext(f"{NS}dhCont") == "2026-12-15T09:55:00-03:00"
    assert ide.findtext(f"{NS}xJust") == CONTINGENCIA["xJust"]
    qr = etree.fromstring(xml).findtext(f"{NS}infBPeSupl/{NS}qrCodBPe")
    assert qr.startswith(
        f"https://dfe-portal.svrs.rs.gov.br/bpe/qrCode?chBPe={chave}&tpAmb=2&sign="
    )
    assinatura = base64.b64decode(qr.split("&sign=", 1)[1])
    publica = load_der_x509_certificate(certificado_der(pfx, SENHA.decode())).public_key()
    publica.verify(assinatura, chave.encode(), padding.PKCS1v15(), hashes.SHA1())


def test_validade_de_um_ano_com_bissexto() -> None:
    """F55: 365 dias, ou 366 quando o período passa por 29 de fevereiro."""
    fuso = timezone(timedelta(hours=-3))
    assert validade(datetime(2026, 12, 15, 10, 0, tzinfo=fuso)) == datetime(
        2027, 12, 15, 10, 0, tzinfo=fuso
    )
    assert validade(datetime(2027, 3, 1, 10, 0, tzinfo=fuso)) == datetime(
        2028, 3, 1, 10, 0, tzinfo=fuso
    )
    assert validade(datetime(2028, 2, 29, 10, 0, tzinfo=fuso)) == datetime(
        2029, 2, 28, 10, 0, tzinfo=fuso
    )


# ----------------------------------------------------------------------------------- conferência


def _recusa(
    emitente: dict, documento: dict, *, contingencia=None, momento=MOMENTO
) -> ErroDeCliente:
    emit, doc = _modelos(emitente, documento)
    cont = ContingenciaBPeIn.model_validate(contingencia) if contingencia else None
    with pytest.raises(ErroDeCliente) as erro:
        conferir(emit, doc, dh_emissao=momento, ambiente="homologacao", contingencia=cont)
    return erro.value


def _regras(erro: ErroDeCliente) -> list[str]:
    return [d.get("regra", "") for d in erro.extras.get("detalhes", [])]


def _com(**alteracoes):
    documento = c.documento()
    for caminho, valor in alteracoes.items():
        alvo = documento
        partes = caminho.split("__")
        for parte in partes[:-1]:
            alvo = alvo[int(parte)] if parte.isdigit() else alvo[parte]
        alvo[partes[-1]] = valor
    return documento


@pytest.mark.parametrize(
    ("documento", "emitente", "regra"),
    [
        (_com(ide__cMunIni="1234567"), c.emitente(), "F14 (rejeição 405)"),
        (_com(ide__cMunIni=c.FLORIANOPOLIS), c.emitente(), "F12 (rejeição 409)"),
        (_com(ide__cMunFim="1234567"), c.emitente(), "F16 (rejeição 406)"),
        (_com(ide__cMunFim=c.FLORIANOPOLIS), c.emitente(), "F15 (rejeição 410)"),
        (_com(ide__UFFim="EX", ide__cMunFim=c.CAXIAS_DO_SUL), c.emitente(), "F17 (rejeição 411)"),
        (_com(ide__UFIni="SC", ide__cMunIni=c.FLORIANOPOLIS), c.emitente(), "F13 (rejeição 505)"),
        (c.documento(), c.emitente(CNPJ="11222333000182"), "F28 (rejeição 207)"),
        (c.documento(), c.emitente(TAR=None), "F37 (rejeição 414)"),
        (
            _com(ide__UFFim="SC", ide__cMunFim=c.FLORIANOPOLIS, infPassagem__infPassageiro=None),
            c.emitente(),
            "F18",
        ),
        (_com(infPassagem__infPassageiro__CPF="12345678900"), c.emitente(), "F19 (rejeição 497)"),
        (
            _com(infPassagem__dhEmb=(MOMENTO - timedelta(hours=1)).isoformat()),
            c.emitente(),
            "F54 (rejeição 254)",
        ),
        (
            _com(infPassagem__dhEmb=(MOMENTO + timedelta(days=400)).isoformat()),
            c.emitente(),
            "F53 (rejeição 219)",
        ),
        (_com(infViagem__0__tpTrecho="2"), c.emitente(), "F20 (rejeição 419)"),
        (
            _com(
                infViagem__0__infTravessia={"tpVeiculo": "01", "sitVeiculo": "1"},
                infViagem__0__tpServ="9",
            ),
            c.emitente(),
            "F27 (rejeição 498)",
        ),
        (_com(ide__modal="3", infViagem__0__tpServ="9"), c.emitente(), "F26 (rejeição 639)"),
        (
            _com(infViagem__0__dhConexao=(c.EMBARQUE + timedelta(hours=1)).isoformat()),
            c.emitente(),
            "F24 (rejeição 485)",
        ),
        (
            _com(
                infValorBPe__vBP_cents=100_000_000,
                infValorBPe__Comp=[{"tpComp": "01", "vComp_cents": 100_000_000}],
                infValorBPe__vPgto_cents=100_000_000,
                pag=[{"tPag": "01", "vPag_cents": 100_000_500}],
            ),
            c.emitente(),
            "F57 (rejeição 434)",
        ),
        (
            _com(infValorBPe__tpDesconto="01", infValorBPe__vDesconto_cents=0),
            c.emitente(),
            "F60 (rejeição 437)",
        ),
        (
            _com(infValorBPe__tpDesconto="01", infValorBPe__xDesconto="PROMO"),
            c.emitente(),
            "F61 (rejeição 401)",
        ),
        (
            _com(
                infValorBPe__tpDesconto="99",
                infValorBPe__xDesconto="OUTRO",
                infValorBPe__vDesconto_cents=100,
                infValorBPe__vPgto_cents=8400,
                pag=[{"tPag": "01", "vPag_cents": 8900}],
            ),
            c.emitente(),
            "F63 (rejeição 511)",
        ),
        (_com(infValorBPe__xDesconto="SEM TIPO"), c.emitente(), "F62 (rejeição 500)"),
        (_com(pag=[{"tPag": "03", "vPag_cents": 9000}]), c.emitente(), "F69 (rejeição 475)"),
        (
            _com(
                pag=[
                    {
                        "tPag": "04",
                        "vPag_cents": 9000,
                        "card": {"tpIntegra": "1", "CNPJ": "11444777000162"},
                    }
                ]
            ),
            c.emitente(),
            "F71 (rejeição 502)",
        ),
        (_com(autXML=[{"CNPJ": "11444777000162"}]), c.emitente(), "F102 (rejeição 466)"),
        (_com(autXML=[{"CPF": "12345678900"}]), c.emitente(), "F103 (rejeição 467)"),
        (
            _com(autXML=[{"CPF": "12345678909"}, {"CPF": "12345678909"}]),
            c.emitente(),
            "F104 (rejeição 412)",
        ),
    ],
)
def test_regra_do_moc_recusa_antes_de_montar(documento: dict, emitente: dict, regra: str) -> None:
    erro = _recusa(emitente, documento)
    assert erro.codigo.value == "REGRA_LEIAUTE"
    assert any(r.startswith(regra) for r in _regras(erro)), _regras(erro)


def test_comprador_agencia_e_emitente_conferidos(certificado) -> None:
    documento = c.documento()
    documento["comp"] = {
        "xNome": "COMPRADOR",
        "CNPJ": "11444777000162",
        "enderComp": {"xLgr": "R", "nro": "1", "xBairro": "B", "cMun": "1234567", "UF": "RS"},
    }
    documento["agencia"] = {
        "xNome": "AGENCIA",
        "CNPJ": "11444777000162",
        "enderAgencia": {
            "xLgr": "R",
            "nro": "1",
            "xBairro": "B",
            "cMun": c.FLORIANOPOLIS,
            "UF": "RS",
        },
    }
    emitente = c.emitente()
    emitente["enderEmit"]["cMun"] = c.FLORIANOPOLIS
    regras = _regras(_recusa(emitente, documento))
    for regra in ("F38", "F41", "F47", "F48", "F35"):
        assert any(r.startswith(regra) for r in regras), (regra, regras)
    documento["comp"].update({"CNPJ": None, "CPF": "12345678900"})
    documento["comp"]["enderComp"].update({"cMun": c.FLORIANOPOLIS})
    documento["agencia"]["CNPJ"] = "00000000000000"
    documento["agencia"]["enderAgencia"].update({"UF": "EX", "cMun": "9999999"})
    emitente["enderEmit"]["cMun"] = "1234567"
    regras = _regras(_recusa(emitente, documento))
    for regra in ("F39", "F40", "F36"):
        assert any(r.startswith(regra) for r in regras), (regra, regras)
    assert not any(r.startswith(("F47", "F49", "F50")) for r in regras)


def test_viagens_com_conexao_fora_do_ferroviario_e_trechos_errados() -> None:
    documento = c.documento()
    documento["infViagem"] = [c.viagem(tpTrecho="1"), c.viagem(tpTrecho="3")]
    regras = _regras(_recusa(c.emitente(), documento))
    for regra in ("F21", "F22", "F23"):
        assert any(r.startswith(regra) for r in regras), (regra, regras)
    documento["ide"]["modal"] = "4"
    documento["infViagem"] = [
        c.viagem(tpTrecho="2"),
        c.viagem(tpTrecho="3", dhConexao=c.EMBARQUE.isoformat()),
    ]
    regras = _regras(_recusa(c.emitente(), documento))
    assert any(r.startswith("F25") for r in regras) and not any(
        r.startswith(("F21", "F22")) for r in regras
    )


def test_travessia_dispensa_o_passageiro_interestadual(certificado) -> None:
    documento = _com(
        ide__modal="3",
        ide__UFFim="SC",
        ide__cMunFim=c.FLORIANOPOLIS,
        infPassagem__infPassageiro=None,
        infViagem__0__tpServ="9",
        infViagem__0__infTravessia={"tpVeiculo": "01", "sitVeiculo": "1"},
    )
    _, xml = _gerar(c.emitente(), documento, certificado)
    assert (
        etree.fromstring(xml).findtext(f"{NS}infBPe/{NS}infViagem/{NS}infTravessia/{NS}tpVeiculo")
        == "01"
    )


@pytest.mark.parametrize(
    "imp",
    [
        {
            "ICMS45": {"CST": "51", "vICMSDeson_cents": 100, "cBenef": "RS000001"},
            "IBSCBS": {"CST": "410", "cClassTrib": "410001"},
        },
        {
            "ICMS90": {
                "CST": "90",
                "vBC_cents": 8500,
                "pICMS_ppm": 120000,
                "vICMS_cents": 1020,
                "vCred_cents": 10,
                "vICMSDeson_cents": 1,
                "cBenef": "RS00000001",
            }
        },
        {"ICMSSN": {"CST": "90", "indSN": "1"}},
    ],
)
def test_outros_grupos_de_icms_e_ibscbs_so_com_classificacao(imp: dict, certificado) -> None:
    _, xml = _gerar(c.emitente(), _com(imp=imp), certificado)
    assert erros_xsd(xml, "bpe-1.00/bpe_v1.00.xsd") == []
    inf = etree.fromstring(xml).find(f"{NS}infBPe")
    assert inf.find(f"{NS}imp/{NS}ICMS/{NS}{next(iter(imp))}") is not None
    assert inf.find(f"{NS}imp/{NS}IBSCBS/{NS}gIBSCBS") is None


def test_substituicao_e_capacidade_indisponivel() -> None:
    erro = _recusa(c.emitente(), _com(ide__tpBPe="3"))
    assert erro.codigo.value == "CAPACIDADE_INDISPONIVEL"


@pytest.mark.parametrize("valor", ["1", "2", "4", "9"])
def test_tpbpe_fora_da_tabela_e_erro_de_pedido_e_nao_capacidade(valor: str) -> None:
    """A tabela do XSD só tem 0 e 3 (o 4 é do TM): outro valor é 422, não "ainda não"."""
    erro = _recusa(c.emitente(), _com(ide__tpBPe=valor))
    assert erro.codigo.value == "REGRA_LEIAUTE"
    assert any(r.startswith("tabela do XSD (TTipoBPe)") for r in _regras(erro))


def test_contingencia_depois_da_emissao_e_recusada() -> None:
    depois = {**CONTINGENCIA, "dhCont": (MOMENTO + timedelta(minutes=1)).isoformat()}
    assert any(
        r.startswith("F07")
        for r in _regras(_recusa(c.emitente(), c.documento(), contingencia=depois))
    )


def test_bilhete_sem_desconto_de_valor_zero() -> None:
    documento = _com(
        infValorBPe__vBP_cents=0,
        infValorBPe__vPgto_cents=0,
        infValorBPe__vTroco_cents=0,
        infValorBPe__Comp=[{"tpComp": "01", "vComp_cents": 0}],
        pag=[{"tPag": "01", "vPag_cents": 0}],
        imp={"ICMS45": {"CST": "41"}},
    )
    assert any(r.startswith("F65") for r in _regras(_recusa(c.emitente(), documento)))


@pytest.mark.parametrize(
    ("alteracoes", "codigo", "campo"),
    [
        (
            {
                "imp": {
                    "ICMS00": {
                        "CST": "00",
                        "vBC_cents": 8500,
                        "pICMS_ppm": 120000,
                        "vICMS_cents": 1021,
                    }
                }
            },
            "TRIBUTO_INCONSISTENTE",
            "ICMS00",
        ),
        (
            {"infValorBPe__Comp": [{"tpComp": "01", "vComp_cents": 8000}]},
            "TOTAL_DIVERGENTE",
            "infValorBPe.Comp",
        ),
        ({"infValorBPe__vPgto_cents": 8400}, "TOTAL_DIVERGENTE", "infValorBPe.vPgto_cents"),
        ({"pag": [{"tPag": "01", "vPag_cents": 8500}]}, "TOTAL_DIVERGENTE", "pag.vPag_cents"),
    ],
)
def test_aritmetica_e_somas_exatas(alteracoes: dict, codigo: str, campo: str) -> None:
    documento = _com(**alteracoes)
    erro = _recusa(c.emitente(), documento)
    assert erro.codigo.value == codigo
    detalhes = erro.extras["detalhes"]
    assert any(d.get("grupo") == campo or d.get("tag") == campo for d in detalhes), detalhes


def test_icms_maior_que_o_bilhete_e_f66() -> None:
    igual = _com(
        imp={"ICMS90": {"CST": "90", "vBC_cents": 8500, "pICMS_ppm": 1000000, "vICMS_cents": 8500}}
    )
    emit, doc = _modelos(c.emitente(), igual)
    assert conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao").vTotDFe is None
    documento = _com(
        imp={"ICMS90": {"CST": "90", "vBC_cents": 9000, "pICMS_ppm": 1000000, "vICMS_cents": 9000}}
    )
    assert any(r.startswith("F66") for r in _regras(_recusa(c.emitente(), documento)))


def test_ibscbs_conferido_e_vtotdfe_por_data() -> None:
    documento = c.documento()
    documento["imp"]["IBSCBS"] = c.ibscbs()
    documento["imp"]["IBSCBS"]["gIBSCBS"]["gCBS"]["vCBS_cents"] = 77
    documento["imp"]["IBSCBS"]["gIBSCBS"]["vIBS_cents"] = 9
    erro = _recusa(c.emitente(), documento)
    grupos = {d["grupo"] for d in erro.extras["detalhes"]}
    assert grupos == {"gCBS", "gIBSCBS.vIBS"}

    # A partir de 01/03/2027: vTotDFe = vBP - vDesconto + vIBS + vCBS.
    em_2027 = datetime(2027, 3, 1, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
    documento = c.documento()
    documento["infPassagem"]["dhEmb"] = (em_2027 + timedelta(days=1)).isoformat()
    documento["infViagem"][0]["dhViagem"] = documento["infPassagem"]["dhEmb"]
    documento["imp"]["IBSCBS"] = c.ibscbs_de_2027()
    documento["imp"]["vTotDFe_cents"] = 8500
    erro = _recusa(c.emitente(), documento, momento=em_2027)
    assert erro.extras["detalhes"][0]["esperado"] == 8500 + 8 + 884
    documento["imp"]["vTotDFe_cents"] = 9392
    emit, doc = _modelos(c.emitente(), documento)
    assert conferir(emit, doc, dh_emissao=em_2027, ambiente="homologacao").vTotDFe == 9392


def test_vtotdfe_sem_ibscbs_so_quando_informado() -> None:
    emit, doc = _modelos(c.emitente(), c.documento())
    assert conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao").vTotDFe is None
    documento = c.documento()
    documento["imp"]["vTotDFe_cents"] = 8500
    emit, doc = _modelos(c.emitente(), documento)
    assert conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao").vTotDFe == 8500
    documento["imp"]["vTotDFe_cents"] = 8501
    assert _recusa(c.emitente(), documento).codigo.value == "TOTAL_DIVERGENTE"


@pytest.mark.parametrize(
    ("modelo", "dados"),
    [
        (EmitenteBPeIn, {**c.emitente(), "IM": "1"}),
        (
            DocumentoBPeIn,
            _com(
                imp={
                    "ICMS00": {"CST": "00", "vBC_cents": 1, "pICMS_ppm": 1, "vICMS_cents": 0},
                    "ICMSSN": {"CST": "90", "indSN": "1"},
                }
            ),
        ),
        (
            DocumentoBPeIn,
            _com(
                imp={
                    "ICMS20": {
                        "CST": "20",
                        "pRedBC_ppm": 1,
                        "vBC_cents": 1,
                        "pICMS_ppm": 1,
                        "vICMS_cents": 0,
                        "cBenef": "RS000001",
                    }
                }
            ),
        ),
        (
            DocumentoBPeIn,
            _com(
                comp={
                    "xNome": "SEM ID",
                    "enderComp": {
                        "xLgr": "R",
                        "nro": "1",
                        "xBairro": "B",
                        "cMun": c.PORTO_ALEGRE,
                        "UF": "RS",
                    },
                }
            ),
        ),
        (DocumentoBPeIn, _com(autXML=[{}])),
        (DocumentoBPeIn, _com(infPassagem__infPassageiro__dNasc="2026-02-30")),
    ],
)
def test_escolhas_do_xsd_recusadas_na_entrada(modelo, dados: dict) -> None:
    with pytest.raises(ValidationError):
        modelo.model_validate(dados)
