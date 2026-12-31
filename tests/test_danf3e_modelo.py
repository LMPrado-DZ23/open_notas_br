"""DANF3E pelo modelo (MOC NF3e 1.00a, Anexo II): cada campo pelo rótulo ou pela coluna da figura.

Os esperados saem do XML e do anexo. O pedido da API não gera `gMedicao`, `gTarif`, `gGrContrat` nem os códigos do
cliente; eles entram no XML assinado, conferido no XSD oficial antes de imprimir.
"""

from __future__ import annotations

import re

import pytest
from app.certificates.cofre import CertificadoA1
from app.danfe import gerar
from app.danfe.marca_dagua import SituacaoImpressa
from app.nf3e import ler_xml, validar
from app.nf3e.autorizacao import interpretar_retorno
from app.nf3e.gerador import Identidade, gerar_assinado
from app.nf3e.pedido import NF3eIn

from tests.impressos_comum import MM, Pagina, ler_paginas, marcas, marcas_encobertas
from tests.nf3e_comum import PROTOCOLO, item, pedido, ret_nf3e
from tests.test_dace_modelo import _campo, _conferir_folhas, _linhas
from tests.test_fase2_certificado import SENHA, gerar_pfx

GRANDEZAS = (
    '<gGrContrat nContrat="01"><tpGrContrat>1</tpGrContrat><tpPosTar>1</tpPosTar>'
    "<qUnidContrat>200.00</qUnidContrat></gGrContrat>"
    '<gGrContrat nContrat="02"><tpGrContrat>3</tpGrContrat><tpPosTar>2</tpPosTar>'
    "<qUnidContrat>150.00</qUnidContrat></gGrContrat>"
    '<gGrContrat nContrat="03"><tpGrContrat>4</tpGrContrat><tpPosTar>0</tpPosTar>'
    "<qUnidContrat>90.00</qUnidContrat></gGrContrat>"
)
MEDICAO = (
    "<gMedicao><nMed>01</nMed><gMedida><tpGrMed>03</tpGrMed><cPosTarif>1</cPosTarif><uMed>2</uMed>"
    "<vMedAnt>1000.00</vMedAnt><vMedAtu>1150.00</vMedAtu><vConst>1.00</vConst><vMed>150.00</vMed>"
    "</gMedida></gMedicao>"
)
TARIFA = (
    "<gTarif><dIniTarif>2026-01-01</dIniTarif><dFimTarif>2026-12-31</dFimTarif><tpAto>1</tpAto><nAto>1234</nAto><anoAto>2026</anoAto>"
    "<tpTarif>1</tpTarif><cPosTarif>0</cPosTarif><uMed>2</uMed><vTarifHom>0.61234567</vTarifHom>"
    "<vTarifAplic>0.61234567</vTarifAplic><motDifTarif>01</motDifTarif></gTarif>"
)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA)


def _proc(certificado: CertificadoA1, tp_amb: str = "1", **extra) -> bytes:
    gerada = gerar_assinado(
        NF3eIn.model_validate(pedido(**extra)),
        Identidade(numero=42, tp_amb=tp_amb, c_nf="7654321"),
        certificado,
    )
    retorno = ret_nf3e(gerada.chave, soap=False).replace(
        b"<tpAmb>2</tpAmb>", f"<tpAmb>{tp_amb}</tpAmb>".encode()
    )
    proc = interpretar_retorno(ler_xml(retorno)).proc(gerada.xml)
    assert proc is not None
    return proc


def _completo(certificado: CertificadoA1, tp_amb: str = "1") -> bytes:
    """XML com os grupos que só outro emissor preenche, validado no XSD."""
    xml = _proc(certificado, tp_amb)
    trocas = (
        (b"</tpAcesso>", b"</tpAcesso><xNomeUC>FAZENDA DE TESTE</xNomeUC>"),
        (b"</idAcesso>", b"</idAcesso><idCodCliente>CLI-77</idCodCliente>"),
        (b"<gMed ", (GRANDEZAS + "<gMed ").encode()),
        (b"</indOrigemQtd>", b"</indOrigemQtd>" + MEDICAO.encode()),
        (b"<detItem>", b"<detItem>" + TARIFA.encode()),
    )
    for antes, depois in trocas:
        assert antes in xml, antes
        xml = xml.replace(antes, depois, 1)
    assinada = re.search(rb"<NF3e[ >].*</NF3e>", xml, re.S).group(0)
    if b"xmlns=" not in assinada[:80]:
        assinada = assinada.replace(
            b"<NF3e", b'<NF3e xmlns="http://www.portalfiscal.inf.br/nf3e"', 1
        )
    validar(assinada)
    return xml


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("nf3e", xml, formato="danf3e", **opcoes)


def _textos(pagina: Pagina) -> list[str]:
    return [t.texto for t in pagina.textos]


def test_emitente_cliente_leituras_e_identificacao(certificado) -> None:
    xml = _completo(certificado)
    (pagina,) = _conferir_folhas(_pdf(xml))
    textos = _textos(pagina)
    junto = " ".join(textos)
    chave = re.search(rb'Id="NF3e(\d{44})"', xml).group(1).decode()
    assert "DANF3E - DOCUMENTO AUXILIAR DA NOTA FISCAL DE ENERGIA ELÉTRICA ELETRÔNICA" in textos
    assert "DISTRIBUIDORA DE ENERGIA TESTE" in textos
    assert "CNPJ 11.222.333/0001-81 - INSC. ESTADUAL 0960000001" in textos
    for rotulo, valor in (
        ("Classificação:", "Comercial"),
        ("Tipo de Fornecimento:", "Monofásico"),
        ("CÓDIGO DA INSTALAÇÃO", "UC123456"),
        ("CÓDIGO DO CLIENTE", "CLI-77"),
        ("REF: MÊS / ANO", "DEZ/2026"),
        ("VENCIMENTO", "28/12/2026"),
        ("TOTAL A PAGAR", "R$ 120,00"),
        ("Leitura anterior", "09/11/2026"),
        ("Leitura atual", "09/12/2026"),
        ("Nº de dias", "30"),
        ("Próxima Leitura", "09/01/2027"),
    ):
        assert _campo(pagina, rotulo) == valor, rotulo
    for esperado in (
        "CONSUMIDOR TESTE",
        "FAZENDA DE TESTE",
        "CPF/CNPJ/RANI: 123.456.789-09",
        "NOTA FISCAL Nº 000000042 - SÉRIE 001",
        "DATA DE EMISSÃO: 10/12/2026",
        "NÚMERO DA FATURA: 123456",
        "Consulte pela Chave de Acesso em:",
        " ".join(chave[i : i + 4] for i in range(0, 44, 4)),
        f"Protocolo de autorização: {PROTOCOLO} - 10/12/2026 10:00:05",
        "CÓDIGO DE BARRAS: 83600000001200000000000000000000000000000000",
        "DÉBITO AUTOMÁTICO: 998877",
        "CONTA DE TESTE",
    ):
        assert esperado in textos, esperado
    assert "AVENIDA BORGES DE MEDEIROS, 20, CENTRO" in junto
    assert "open_notas" not in junto and "no XML" not in junto
    (qr,) = pagina.imagens
    assert qr.largura >= 22 * MM
    # A margem branca do QR não apaga a linha do quadro em volta.
    (caixa,) = [
        r
        for r in pagina.retangulos
        if r.cor is None and r.x < qr.x < r.x + r.largura and r.y < qr.y < r.topo
    ]
    assert qr.x - caixa.x >= 3 * MM and qr.y - caixa.y >= 3 * MM
    assert caixa.topo - (qr.y + qr.altura) >= 3 * MM


def test_itens_tributos_grandezas_medidores_e_historico(certificado) -> None:
    (pagina,) = _conferir_folhas(_pdf(_completo(certificado)))
    linhas = _linhas(pagina)
    for esperada in (
        (
            "Itens de fatura",
            "Unid.",
            "Quant.",
            "Preço unit (R$) com tributos",
            "Valor (R$)",
            "PIS/COFINS",
            "Base Calc. ICMS (R$)",
            "Alíquota ICMS (%)",
            "ICMS",
            "Tarifa unit. (R$)",
        ),
        (
            "CONSUMO DE ENERGIA ELETRICA",
            "kWh",
            "150,00",
            "0,80",
            "120,00",
            "11,10",
            "120,00",
            "17,00",
            "20,40",
            "0,61234567",
        ),
        ("TOTAL", "", "", "", "120,00", "11,10", "120,00", "", "20,40", ""),
        ("Tributo", "Base de Cálc. (R$)", "Alíquota (%)", "Valor (R$)"),
        ("PIS", "120,00", "1,65", "1,98"),
        ("COFINS", "120,00", "7,60", "9,12"),
        ("IBS UF", "120,00", "0,10", "0,12"),
        ("IBS Mun", "120,00", "0,00", "0,00"),
        ("CBS", "120,00", "0,90", "1,08"),
        ("Demanda ponta", "200,00"),
        ("Reserva de capacidade fora ponta", "150,00"),
        ("Energia contratada", "90,00"),
        (
            "Medidor",
            "Grandezas",
            "Postos horários",
            "Leitura Anterior",
            "Leitura Atual",
            "Const. Medidor",
            "Consumo",
        ),
        ("MED0001", "Energia ativa - kWh", "Ponta", "1.000,00", "1.150,00", "1,00", "150,00"),
        ("Mês/Ano", "CONSUMO KWH", "Dias"),
        ("NOV/2025", "150,00", "30"),
        ("NOV/2026", "150,00", "30"),
    ):
        assert esperada in linhas, esperada
    textos = _textos(pagina)
    ordem = [
        "CONSUMIDOR TESTE",
        "CONTA DE TESTE",
        "Itens de fatura",
        "Tributo",
        "Medidor",
        "Reservado ao Fisco",
        "ÁREA DO CONTRIBUINTE E DETERMINAÇÕES DA ANEEL",
    ]
    assert [textos.index(t) for t in ordem] == sorted(textos.index(t) for t in ordem)


def test_sem_grandezas_o_historico_ocupa_o_lado_e_o_medidor_sai_sem_leitura(certificado) -> None:
    (pagina,) = _conferir_folhas(_pdf(_proc(certificado)))
    textos = _textos(pagina)
    assert "GRANDEZAS CONTRATADAS" not in textos
    posicao = {t.texto: t for t in pagina.textos}
    assert posicao["HISTÓRICO DE CONSUMO"].x > posicao["Tributo"].x
    assert ("MED0001", "", "", "", "", "", "") in _linhas(pagina)


def test_sem_historico_nem_dados_de_cobranca_os_quadros_nao_saem(certificado) -> None:
    xml = re.sub(rb"<gANEEL>.*</gANEEL>", b"", _proc(certificado), flags=re.S)
    xml = re.sub(rb"<codBarras>.*?</codBarras>|<codDebAuto>.*?</codDebAuto>", b"", xml)
    (pagina,) = _conferir_folhas(_pdf(xml))
    textos = _textos(pagina)
    assert "HISTÓRICO DE CONSUMO" not in textos and "Tributo" in textos
    assert not any("ÁREA DO CONTRIBUINTE" in t for t in textos)


def test_homologacao_contingencia_faixa_e_cancelada(certificado) -> None:
    producao = _proc(certificado)
    assert marcas(ler_paginas(_pdf(producao))[0]) == []
    (pagina,) = ler_paginas(_pdf(producao, situacao=SituacaoImpressa.CANCELADA))
    assert marcas(pagina) and marcas_encobertas(pagina) == []
    homologacao = _proc(certificado, "2")
    (pagina,) = _conferir_folhas(_pdf(homologacao))
    textos = _textos(pagina)
    assert marcas(pagina) == []
    (aviso,) = [t for t in textos if "HOMOLOGAÇÃO" in t]
    assert textos.index(aviso) > textos.index("Reservado ao Fisco")
    (pagina,) = ler_paginas(_pdf(homologacao, simulacao=True))
    assert [m.texto for m in marcas(pagina)] == ["SEM VALOR FISCAL"]
    assert marcas_encobertas(pagina) == [] and not any("HOMOLOGAÇÃO" in t for t in _textos(pagina))
    contingencia = re.sub(rb"<protNF3e.*</protNF3e>", b"", producao, flags=re.S).replace(
        b"<tpEmis>1</tpEmis>", b"<tpEmis>2</tpEmis>"
    )
    (pagina,) = _conferir_folhas(_pdf(contingencia))
    textos = _textos(pagina)
    assert "EMITIDO EM CONTINGÊNCIA" in textos and "Pendente de autorização" in textos
    assert not any(t.startswith("Protocolo de autorização") for t in textos)


def test_muitos_itens_textos_longos_e_dois_historicos(certificado) -> None:
    itens = [item(xProd=f"ITEM {n:02d} " + "DESCRICAO LONGA " * 6 + "FIM") for n in range(60)]
    historico = pedido()["gHistFat"][0]
    xml = _proc(
        certificado,
        itens=itens,
        vNF_cents=720000,
        gHistFat=[historico, {**historico, "xGrandFat": "DEMANDA KW"}],
        infAdic={"infCpl": ["AVISO " * 79 + "AVISO"] * 5, "infAdFisco": "FISCO " * 299 + "FISCO"},
    )
    paginas = _conferir_folhas(_pdf(xml))
    assert len(paginas) >= 2
    achados = []
    for numero, pagina in enumerate(paginas, start=1):
        textos = _textos(pagina)
        assert f"FOLHA {numero}/{len(paginas)}" in textos
        assert "DISTRIBUIDORA DE ENERGIA TESTE" in textos
        achados += [int(t.split()[1]) for t in textos if re.match(r"ITEM \d\d ", t)]
    assert achados == list(range(60))
    todos = [t for p in paginas for t in _textos(p)]
    assert "CONSUMO KWH" in todos and "DEMANDA KW" in todos
    palavras = " ".join(todos).split()
    assert palavras.count("AVISO") == 400 and palavras.count("FISCO") >= 300


@pytest.mark.parametrize("hostil", ["<b>&amp;</b>", "W" * 60])
def test_texto_hostil_nao_quebra(certificado, hostil: str) -> None:
    dados = pedido()
    dados["dest"]["xNome"] = hostil
    xml = _proc(certificado, dest=dados["dest"], itens=[item(xProd=hostil * 2)])
    _conferir_folhas(_pdf(xml))
