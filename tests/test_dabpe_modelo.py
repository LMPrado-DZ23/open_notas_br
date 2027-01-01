"""O DABPE na disposição dos modelos 2.4.1 e 2.4.2 do MOC BP-e 1.00b, Anexo II: cada valor do XML na linha do seu
rótulo, na ordem das divisões, em papel de cupom, sem texto fora da folha. Sem banco.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from app.certificates.cofre import CertificadoA1
from app.danfe import dabpe_desenho, nfce_desenho
from app.danfe import gerar as gerar_representacao
from app.danfe.comum import InfoContingencia
from lxml import etree

from tests import bpe_comum as c
from tests.impressos_comum import MM, defeitos_de_desenho, ler_paginas, marcas, marcas_encobertas
from tests.test_bpe_dabpe import NS, _com_protocolo, _xml
from tests.test_fase2_certificado import SENHA, gerar_pfx

CONTINGENCIA = {"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"}


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _completo() -> dict:
    documento = c.documento()
    documento["agencia"] = {
        "xNome": "AGENCIA DE VIAGENS",
        "CNPJ": "11444777000161",
        "enderAgencia": {
            "xLgr": "RUA A",
            "nro": "10",
            "xBairro": "CENTRO",
            "cMun": c.PORTO_ALEGRE,
            "UF": "RS",
        },
    }
    documento["infValorBPe"].update(
        {
            "vDesconto_cents": 1000,
            "vPgto_cents": 7500,
            "vTroco_cents": 500,
            "tpDesconto": "03",
            "xDesconto": "Estudante",
        }
    )
    documento["pag"] = [{"tPag": "01", "vPag_cents": 8000}]
    documento["infAdic"] = {"infAdFisco": "Mensagem do fisco", "infCpl": "Boa viagem"}
    return documento


def _com_tributos(xml: bytes, valor: str) -> bytes:
    raiz = etree.fromstring(xml)
    imp = next(no for no in raiz.iter(f"{{{NS}}}imp"))
    tributos = etree.Element(f"{{{NS}}}vTotTrib")
    tributos.text = valor
    imp.insert(1, tributos)
    return etree.tostring(raiz)


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar_representacao("bpe", xml, formato="dabpe", **opcoes)


def _linhas(pdf: bytes) -> list[str]:
    """Uma linha por altura da folha, da esquerda para a direita, separadas por " | "."""
    linhas = []
    for pagina in ler_paginas(pdf):
        alturas: dict[float, list] = {}
        for texto in pagina.textos:
            if abs(texto.seno) < 0.001 and texto.texto.strip():
                alturas.setdefault(round(texto.y, 1), []).append(texto)
        linhas += [
            " | ".join(t.texto for t in sorted(alturas[y], key=lambda t: t.x))
            for y in sorted(alturas, reverse=True)
        ]
    return linhas


def _folha_limpa(pdf: bytes) -> None:
    for pagina in ler_paginas(pdf):
        assert pagina.largura == pytest.approx(80 * MM)
        assert defeitos_de_desenho(pagina, margem=3) == []


def test_cada_valor_na_linha_do_seu_rotulo_e_na_ordem_do_modelo(certificado) -> None:
    xml = _com_protocolo(
        _com_tributos(_xml(certificado, _completo(), ambiente="1"), "12.34"), tp_amb="1"
    )
    pdf = _pdf(xml)
    linhas = _linhas(pdf)
    for linha in (
        "TARIFA | 80,00",
        "PEDÁGIO | 5,00",
        "Valor total R$ | 85,00",
        "Desconto R$ | 10,00",
        "Valor a Pagar R$ | 75,00",
        "FORMA PAGAMENTO | VALOR PAGO R$",
        "DINHEIRO | 80,00",
        "Troco R$ | 5,00",
    ):
        assert linha in linhas, linha
    chave = etree.fromstring(xml).find(f".//{{{NS}}}infBPe").get("Id")[3:]
    corrido = " ".join(" ".join(linhas).split())
    ordem = [
        "CNPJ: 11.444.777/0001-61 AGENCIA DE VIAGENS",
        "VIACAO TESTE LTDA",
        "CNPJ: 11.222.333/0001-81 IE: 0960012345",
        "Documento Auxiliar do Bilhete de Passagem Eletrônico",
        "Origem: PORTO ALEGRE (RS)",
        "Destino: CAXIAS DO SUL (RS)",
        "Data: 16/12/2026 | Horário: 10:00",
        "(Poltrona: 12 Plataforma: B3)",
        "Linha: PORTO ALEGRE - CAXIAS DO SUL",
        "Tipo: CONVENCIONAL COM SANITÁRIO",
        "TARIFA",
        "Consulte pela Chave de Acesso em",
        "https://dfe-portal.svrs.rs.gov.br/bpe/qrCode",
        " ".join(chave[i : i + 4] for i in range(0, 44, 4)),
        "PASSAGEIRO: DOC: RG 1234567890 PASSAGEIRO TESTE",
        "TIPO DE DESCONTO: ESTUDANTE",
        "BP-e nº 000000042 Série 001 15/12/2026 10:00:00",
        f"Protocolo de autorização: {c.PROTOCOLO}",
        "Data de autorização: 15/12/2026 10:00:05",
        "Tributos Totais Incidentes (Lei Federal 12.741/2012) - R$ 12,34",
        "Mensagem do fisco",
        "Boa viagem",
    ]
    posicoes = [corrido.find(trecho) for trecho in ordem]
    assert -1 not in posicoes, [t for t, p in zip(ordem, posicoes, strict=True) if p < 0]
    assert posicoes == sorted(posicoes)
    assert "SEM VALOR FISCAL" not in corrido
    _folha_limpa(pdf)


def test_o_qr_code_e_o_do_xml_e_tem_o_tamanho_minimo(certificado, monkeypatch) -> None:
    lidos: list[str] = []
    original = dabpe_desenho.qr_para_imagem
    monkeypatch.setattr(dabpe_desenho, "qr_para_imagem", lambda q: lidos.append(q) or original(q))
    xml = _com_protocolo(_xml(certificado))
    pagina = ler_paginas(_pdf(xml))[0]
    esperado = etree.fromstring(xml).find(f".//{{{NS}}}qrCodBPe").text
    assert set(lidos) == {esperado}
    (qr,) = pagina.imagens
    # §2.2.9: mínimo de 25 mm x 25 mm, sendo 22 mm de conteúdo.
    assert qr.largura >= 22 * MM and qr.altura >= 22 * MM


def test_contingencia_no_cabecalho_e_abaixo_da_identificacao(certificado) -> None:
    pdf = _pdf(
        _xml(certificado, _completo(), contingencia=CONTINGENCIA),
        contingencia=InfoContingencia(via_estabelecimento=True),
    )
    corrido = " ".join(_linhas(pdf))
    primeiro = corrido.index("EMITIDO EM CONTINGÊNCIA")
    assert primeiro < corrido.index("Origem:")
    segundo = corrido.index("EMITIDO EM CONTINGÊNCIA", primeiro + 1)
    assert corrido.index("Via do Estabelecimento") < segundo
    assert corrido.count("EMITIDO EM CONTINGÊNCIA") == 2
    assert "Protocolo de autorização" not in corrido
    _folha_limpa(pdf)


def test_conexao_dois_pagamentos_sem_troco_e_sem_agencia(certificado) -> None:
    documento = c.documento()
    documento["ide"]["modal"] = "4"
    documento["infViagem"] = [
        c.viagem(tpTrecho="2", prefixo="TREM-1", poltrona=None, plataforma=None),
        c.viagem(tpTrecho="3", dhConexao=(c.EMBARQUE + timedelta(hours=2)).isoformat()),
    ]
    documento["pag"] = [{"tPag": "01", "vPag_cents": 5000}, {"tPag": "06", "vPag_cents": 3500}]
    documento["infValorBPe"]["vTroco_cents"] = 0
    pdf = _pdf(_com_protocolo(_xml(certificado, documento)))
    linhas = _linhas(pdf)
    for linha in ("DINHEIRO | 50,00", "PIX | 35,00", "Valor Pago R$ | 85,00", "Desconto R$ | 0,00"):
        assert linha in linhas, linha
    corrido = " ".join(linhas)
    assert corrido.index("Prefixo: TREM-1") < corrido.index("CONEXÃO") < corrido.index("12:00")
    assert corrido.count("Origem:") == 1 and corrido.count("(Poltrona:") == 1
    assert "Valor a Pagar" not in corrido and "Tributos Totais" not in corrido
    _folha_limpa(pdf)


@pytest.mark.parametrize(("opcoes", "faixa"), [({"simulacao": True}, True), ({}, False)])
def test_faixa_so_na_simulacao_e_nada_por_cima_dela(certificado, opcoes, faixa) -> None:
    xml = _com_protocolo(_xml(certificado, _completo()))
    pdf = _pdf(xml, **opcoes)
    pagina = ler_paginas(pdf)[0]
    assert bool(marcas(pagina)) is faixa
    assert marcas_encobertas(pagina) == []
    corrido = " ".join(_linhas(pdf))
    # Na simulação não há texto de homologação, e o número do simulador não sai como protocolo.
    assert ("SEM VALOR FISCAL" in corrido) is not faixa
    assert (c.PROTOCOLO in corrido) is not faixa


def test_texto_hostil_nao_sai_da_folha(certificado) -> None:
    xml = _xml(certificado, _completo())
    for original in (b"VIACAO TESTE LTDA", b"PASSAGEIRO TESTE", b"Boa viagem"):
        assert original in xml
        xml = xml.replace(original, b"W" * 400)
    _folha_limpa(_pdf(_com_protocolo(xml)))


def test_numero_fora_do_formato_sai_como_veio_e_sem_troco_nao_ha_a_linha(certificado) -> None:
    raiz = etree.fromstring(_xml(certificado))
    raiz.find(f".//{{{NS}}}nBP").text = "4A2"
    troco = raiz.find(f".//{{{NS}}}vTroco")
    if troco is not None:
        troco.getparent().remove(troco)
    corrido = " ".join(" ".join(_linhas(_pdf(etree.tostring(raiz)))).split())
    assert "BP-e nº 4A2 Série 001" in corrido and "Troco" not in corrido


def test_conteudo_maior_que_a_pagina_continua_na_seguinte(certificado, monkeypatch) -> None:
    for modulo in (dabpe_desenho, nfce_desenho):
        monkeypatch.setattr(modulo, "ALTURA_MAXIMA", 125 * MM)
    pdf = _pdf(_com_protocolo(_xml(certificado, _completo())))
    assert len(ler_paginas(pdf)) > 1
    assert "Boa viagem" in " ".join(_linhas(pdf))
    _folha_limpa(pdf)
