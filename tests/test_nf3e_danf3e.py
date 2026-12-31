"""DANF3E conferido contra o MOC NF3e 1.00a, Anexo II: cada divisão obrigatória aparece no PDF, com o texto
tirado do XML; homologação e documento sem protocolo levam a marca de sem valor fiscal (item 2.7).

O PDF é lido com `pypdf` (texto) — a conferência é do conteúdo, não das medidas, que o anexo não regula.
"""

from __future__ import annotations

import io

import pytest
from app.certificates.cofre import CertificadoA1
from app.danfe import ErroRepresentacao
from app.danfe.comum import TEXTO_HOMOLOGACAO, TEXTO_SEM_PROTOCOLO
from app.danfe.nf3e import TITULO, gerar_danf3e
from app.nf3e.autorizacao import interpretar_retorno
from app.nf3e.gerador import Identidade, gerar_assinado
from app.nf3e.pedido import NF3eIn
from pypdf import PdfReader

from tests.golden_pdf import faixa_em_toda_folha
from tests.nf3e_comum import PROTOCOLO, item, pedido, ret_nf3e
from tests.test_fase2_certificado import SENHA, gerar_pfx

IDENTIDADE = Identidade(numero=42, tp_amb="2", c_nf="7654321")


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA)


def _texto(pdf: bytes) -> str:
    return " ".join(
        " ".join((pagina.extract_text() or "").split())
        for pagina in PdfReader(io.BytesIO(pdf)).pages
    )


def _proc(certificado, tp_amb: str = "2", **extra) -> tuple[str, bytes]:
    gerada = gerar_assinado(
        NF3eIn.model_validate(pedido(**extra)),
        Identidade(numero=42, tp_amb=tp_amb, c_nf="7654321"),
        certificado,
    )
    retorno = ret_nf3e(gerada.chave, soap=False)
    if tp_amb == "1":
        retorno = retorno.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")
    from app.nf3e import ler_xml

    proc = interpretar_retorno(ler_xml(retorno)).proc(gerada.xml)
    assert proc is not None
    return gerada.chave, proc


def test_divisoes_obrigatorias_do_anexo_ii(certificado) -> None:
    chave, proc = _proc(certificado)
    texto = _texto(gerar_danf3e(proc))
    blocos = " ".join(chave[i : i + 4] for i in range(0, 44, 4))
    for esperado in (
        # I (2.2)
        "DISTRIBUIDORA DE ENERGIA TESTE",
        "CNPJ 11.222.333/0001-81",
        "AVENIDA BORGES DE MEDEIROS, 1501, CENTRO, PORTO ALEGRE/RS, CEP 90110150",
        TITULO,
        # II (2.3)
        "CONSUMIDOR TESTE",
        "123.456.789-09",
        "UC123456",
        "28/12/2026",
        "R$ 120,00",
        "12/2026",
        "Monofásico",
        "anterior 09/11/2026, atual 09/12/2026",
        "09/01/2027",
        "Dias faturados 30",
        # III (2.4)
        "42 / 1",
        "10/12/2026",
        "123456",
        "Consulte pela Chave de Acesso em https://dfe-portal.svrs.rs.gov.br/nf3e/qrCode",
        f"Chave de acesso {blocos} Protocolo de autorização:",
        f"Protocolo de autorização: {PROTOCOLO} 10/12/2026 10:00:05",
        # IV (2.5) e linha TOTAL
        "CONSUMO DE ENERGIA ELETRICA",
        "PIS/COFINS R$ 11,10",
        "alíq. 17.00%",
        "ICMS R$ 20,40",
        "TOTAL",
        # V (2.6)
        "base R$ 120,00 | alíq. 1.65% | valor R$ 1,98",
        "IBS UF",
        "CBS",
        # VIII (2.7): homologação
        TEXTO_HOMOLOGACAO["nf3e"],
        # IX (2.8) e X/XI (2.9, 2.10)
        "CONTA DE TESTE",
        "CONSUMO KWH",
        "11/2025 150.00 (30 dias)",
    ):
        assert esperado in texto, esperado


ROTULO_TOTAL_DFE = "Total do documento com IBS e CBS"


def test_total_com_ibs_e_cbs_por_fora_sai_ao_lado_do_total_a_pagar(certificado) -> None:
    """NT 2027.001 §5: de 01/03/2027 em diante `vTotDFe` = vNF + IBS + CBS. O Anexo II manda `vNF` no "Total a Pagar" e
    nenhuma nota trata do DANF3E: os dois saem, cada um com o seu nome."""
    _, proc = _proc(certificado, dhEmi="2027-03-01T00:00:00-03:00")
    assert b"<vTotDFe>121.20</vTotDFe>" in proc
    texto = _texto(gerar_danf3e(proc))
    assert "Total a pagar R$ 120,00" in texto
    assert f"{ROTULO_TOTAL_DFE} R$ 121,20 (IBS R$ 0,12 | CBS R$ 1,08)" in texto


def test_sem_diferenca_ou_sem_o_campo_nao_ha_segundo_total(certificado) -> None:
    """Até 28/02/2027 `vTotDFe` = vNF; e o campo é opcional no leiaute."""
    _, proc = _proc(certificado)
    assert b"<vTotDFe>120.00</vTotDFe>" in proc
    assert ROTULO_TOTAL_DFE not in _texto(gerar_danf3e(proc))
    sem = proc.replace(b"<vTotDFe>120.00</vTotDFe>", b"")
    assert ROTULO_TOTAL_DFE not in _texto(gerar_danf3e(sem))


def test_producao_autorizada_sem_marca(certificado) -> None:
    _, proc = _proc(certificado, tp_amb="1")
    texto = _texto(gerar_danf3e(proc))
    assert "SEM VALOR FISCAL" not in texto


def test_sem_protocolo_e_simulacao_levam_marca(certificado) -> None:
    assinado = gerar_assinado(NF3eIn.model_validate(pedido()), IDENTIDADE, certificado).xml
    assert TEXTO_SEM_PROTOCOLO in _texto(gerar_danf3e(assinado))
    simulado = gerar_danf3e(assinado, simulacao=True)
    assert TEXTO_SEM_PROTOCOLO in _texto(simulado) and faixa_em_toda_folha(simulado)


def test_variacoes_de_destinatario_e_tributos(certificado) -> None:
    dados = pedido(
        itens=[
            item(
                PIS=None,
                COFINS=None,
                IBSCBS=None,
                PISEfet={"vBCPISEfet_cents": 12000, "pPISEfet_ppm": 16500, "vPISEfet_cents": 198},
                COFINSEfet={
                    "vBCCOFINSEfet_cents": 12000,
                    "pCOFINSEfet_ppm": 76000,
                    "vCOFINSEfet_cents": 912,
                },
            )
        ],
        gMed=[],
        infAdic=None,
    )
    dados["dest"] = {**dados["dest"], "CPF": None, "idOutros": "PASSAPORTE1"}
    _, proc = _proc(certificado, **dados)
    texto = _texto(gerar_danf3e(proc))
    assert "PASSAPORTE1" in texto and "PIS/COFINS R$ 11,10" in texto
    assert "IBS UF" not in texto and "Dias faturados" not in texto


def test_deterministico(certificado) -> None:
    _, proc = _proc(certificado)
    assert gerar_danf3e(proc) == gerar_danf3e(proc)


@pytest.mark.parametrize("xml", [b"<x>", b"<outro/>"])
def test_xml_que_nao_e_nf3e(xml) -> None:
    with pytest.raises(ErroRepresentacao):
        gerar_danf3e(xml)


def test_preco_unitario_e_quantidade_com_as_casas_do_xml(certificado) -> None:
    """2.5: preço e quantidade saem como o XML traz (sem arredondar a tarifa), com separador brasileiro."""
    _, proc = _proc(certificado)
    assert "qtd. 150,00 | preço unit. R$ 0,80 |" in _texto(gerar_danf3e(proc))
    # Tarifa com 8 casas e quantidade com 3: nada é arredondado para 2.
    tarifa = proc.replace(b"<vItem>0.80</vItem>", b"<vItem>0.81234567</vItem>").replace(
        b"<qFaturada>150.00</qFaturada>", b"<qFaturada>1500.125</qFaturada>"
    )
    assert "qtd. 1.500,125 | preço unit. R$ 0,81234567 |" in _texto(gerar_danf3e(tarifa))


@pytest.mark.parametrize(
    ("antes", "depois", "icms"),
    [
        # Comentário antes do grupo: o ICMS é achado pelo nome, não pela posição.
        (b"<imposto><ICMS00>", b"<imposto><!-- x --><ICMS00>", "ICMS R$ 20,40"),
        # `indSemCST` (a outra escolha do leiaute): sem ICMS, zerado.
        (
            b"<ICMS00><CST>00</CST><vBC>120.00</vBC><pICMS>17.00</pICMS><vICMS>20.40</vICMS></ICMS00>",
            b"<indSemCST>1</indSemCST>",
            "ICMS R$ 0,00",
        ),
    ],
)
def test_grupo_do_icms_pelo_nome(certificado, antes, depois, icms) -> None:
    _, proc = _proc(certificado)
    assert antes in proc
    texto = _texto(gerar_danf3e(proc.replace(antes, depois, 1)))
    assert f"{icms} TOTAL" in texto


@pytest.mark.parametrize(
    ("antes", "depois", "falta"),
    [
        (rb"<vNF>120.00</vNF>", b"", "vNF"),
        (rb"<CPF>12345678909</CPF>", b"", "destinatário"),
        (rb"<qrCodNF3e>[^<]+</qrCodNF3e>", b"<qrCodNF3e></qrCodNF3e>", "qrCodNF3e"),
        (rb"<vProd>120.00</vProd>", b"<vProd></vProd>", "vProd"),
        (rb"<vItem>0.80</vItem>", b"<vItem>x</vItem>", "vItem"),
        (rb"<vPIS>1.98</vPIS>", b"<vPIS></vPIS>", "PIS/vPIS"),
        (rb"<vBCIBSCBS>120.00</vBCIBSCBS>", b"", "vBCIBSCBS"),
        (rb"<dMedAnt>2026-11-09</dMedAnt>", b"<dMedAnt></dMedAnt>", "dMedAnt"),
        (rb"<detItem>.*?</prod>", b"<detItem>", "detItem/prod"),
    ],
)
def test_dado_ausente_e_erro_de_representacao(certificado, antes, depois, falta) -> None:
    """XML guardado sem um dado que o DANF3E imprime: erro do catálogo de representações, nunca 500."""
    import re

    _, proc = _proc(certificado)
    adulterado = re.sub(antes, depois, proc, count=1, flags=re.S)
    assert adulterado != proc
    with pytest.raises(ErroRepresentacao, match=re.escape(falta)):
        gerar_danf3e(adulterado)
