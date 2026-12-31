"""O impresso do ambiente de simulação: a faixa "SEM VALOR FISCAL" em toda folha, e nenhum dado que pareça do Fisco.

A faixa é lida do próprio PDF. Vale para toda representação do catálogo; a chave e o protocolo impressos são conferidos pela
rota, contra o XML que ela entrega.
"""

from __future__ import annotations

import itertools
import re

import pytest
from app.bpe import simulador as simulador_bpe
from app.contrato_v2 import simulador as simulador_v2
from app.danfe import base
from app.danfe.marca_dagua import (
    APLICATIVO_SIMULADOR,
    CanvasComMarca,
    SituacaoImpressa,
    em_simulacao,
    marca_de_simulacao,
    xml_do_simulador,
)
from app.dce import simulador as simulador_dce
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests import golden_documentos as g
from tests.contrato_v2_comum import cabecalho, pedido
from tests.danfe_casos import logo_de_exemplo
from tests.impressos_comum import (
    MM,
    VARIANTES,
    XML_POR_REPRESENTACAO,
    Pagina,
    Texto,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
)

FAIXA = "SEM VALOR FISCAL"
CINZA = ("k", (0.0, 0.0, 0.0, 0.17))
TEXTO_SEM_PROTOCOLO_COMPLETO = (
    "SEM VALOR FISCAL \u2013 DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO"
)
CANCELADA = SituacaoImpressa.CANCELADA


def _xmls(representacao) -> list[bytes]:
    achados = [XML_POR_REPRESENTACAO[representacao]()]
    if representacao in VARIANTES:
        achados.append(VARIANTES[representacao]())
    return achados


def _faixas(pagina: Pagina) -> list[Texto]:
    return [m for m in marcas(pagina) if m.texto == FAIXA]


def _sem_faixa(paginas: list[Pagina]) -> list[int]:
    return [n for n, pagina in enumerate(paginas, start=1) if not _faixas(pagina)]


def _coberta(pagina: Pagina, faixa: Texto) -> float:
    """Quanto da faixa fica debaixo de fundo opaco ou imagem, medido no eixo dela."""
    comprimento = stringWidth(faixa.texto, faixa.fonte, faixa.corpo)
    opacos = [r for r in (*pagina.retangulos, *pagina.imagens) if r.cor or r in pagina.imagens]
    pontos = 200
    cobertos = 0
    for n in range(pontos):
        ao_longo, acima = comprimento * (n + 0.5) / pontos, 0.36 * faixa.corpo
        x = faixa.x + ao_longo * faixa.cosseno - acima * faixa.seno
        y = faixa.y + ao_longo * faixa.seno + acima * faixa.cosseno
        cobertos += any(r.x <= x <= r.direita and r.y <= y <= r.topo for r in opacos)
    return cobertos / pontos


# --------------------------------------------------------------------------- a faixa


@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_toda_folha_de_todo_impresso_tem_a_faixa_por_baixo_do_conteudo(representacao) -> None:
    documento, formato = representacao
    for xml in _xmls(representacao):
        paginas = ler_paginas(base.gerar(documento, xml, formato=formato, simulacao=True))
        assert _sem_faixa(paginas) == []
        for pagina in paginas:
            faixas = _faixas(pagina)
            assert marcas(pagina) == faixas
            # Sombreado pode vir antes da faixa (assim não a corta); texto e traço vêm sempre depois.
            conteudo = [t for t in pagina.textos if t not in faixas]
            conteudo += [r for r in pagina.retangulos if r.cor is None]
            assert min(c.ordem for c in conteudo) > max(f.ordem for f in faixas)
            for faixa in faixas:
                assert faixa.cor == CINZA and faixa.fonte == "Helvetica-Bold"
                assert faixa.seno > 0.4 and faixa.cosseno > 0.4
                comprimento = stringWidth(faixa.texto, faixa.fonte, faixa.corpo)
                assert faixa.x >= 0 and faixa.x + comprimento * faixa.cosseno <= pagina.largura
                assert faixa.y >= 0 and faixa.y + comprimento * faixa.seno <= pagina.altura
                assert _coberta(pagina, faixa) < 0.5


@pytest.mark.parametrize("formato", ["danfe", "danfe_simplificado"])
def test_na_folha_a4_a_faixa_e_grande_e_vai_de_canto_a_canto(formato) -> None:
    for pagina in ler_paginas(base.gerar("nfe", g.nfe_danfe(), formato=formato, simulacao=True)):
        (faixa,) = _faixas(pagina)
        comprimento = stringWidth(faixa.texto, faixa.fonte, faixa.corpo)
        assert faixa.corpo > 50 and comprimento * faixa.cosseno > 0.6 * pagina.largura


def test_nota_de_990_itens_tem_a_faixa_em_todas_as_folhas() -> None:
    xml = g.com_itens(g.nfe_danfe(itens=1), 990)
    paginas = ler_paginas(base.gerar("nfe", xml, formato="danfe", simulacao=True))
    assert len(paginas) > 10 and _sem_faixa(paginas) == []


def test_cupom_longo_repete_a_faixa_e_etiqueta_leva_uma_por_volume() -> None:
    cupom = g.com_itens(g.nfce_cupom(), 60)
    (pagina,) = ler_paginas(base.gerar("nfce", cupom, formato="cupom", simulacao=True))
    alturas = sorted(f.y for f in _faixas(pagina))
    assert len(alturas) >= 3
    assert all(b - a <= 2 * pagina.largura for a, b in itertools.pairwise(alturas))
    etiquetas = base.gerar("nfe", g.nfe_danfe(), formato="etiquetas", simulacao=True)
    for folha in ler_paginas(etiquetas):
        faixas = _faixas(folha)
        assert len(faixas) == len(ler_codigos_de_barras(folha)) > 0
        fundos = [r for r in folha.retangulos if r.cor is not None and r.largura > 150 * MM]
        assert len(fundos) == len(faixas)
        for faixa, fundo in zip(
            sorted(faixas, key=lambda f: f.y), sorted(fundos, key=lambda r: r.y), strict=True
        ):
            comprimento = stringWidth(faixa.texto, faixa.fonte, faixa.corpo)
            fim = faixa.y + comprimento * faixa.seno + 0.72 * faixa.corpo * faixa.cosseno
            assert fim < fundo.y


def test_a_conferencia_reprova_folha_sem_a_faixa(monkeypatch) -> None:
    original = CanvasComMarca._marcar_area

    def so_na_primeira(self, situacao, simulacao, area) -> None:
        if self.getPageNumber() == 1:
            original(self, situacao, simulacao, area)

    monkeypatch.setattr(CanvasComMarca, "_marcar_area", so_na_primeira)
    xml = g.com_itens(g.nfe_danfe(itens=1), 60)
    paginas = ler_paginas(base.gerar("nfe", xml, formato="danfe", simulacao=True))
    assert _sem_faixa(paginas) == list(range(2, len(paginas) + 1)) != []


def test_logotipo_no_tamanho_maximo_nao_esconde_a_faixa() -> None:
    pdf = base.gerar("nfe", g.nfe_danfe(), formato="danfe", simulacao=True, logo=logo_de_exemplo())
    (pagina,) = ler_paginas(pdf)
    assert len(pagina.imagens) == 1
    assert _coberta(pagina, _faixas(pagina)[0]) < 0.5


@pytest.mark.parametrize(
    "representacao",
    sorted(
        set(XML_POR_REPRESENTACAO) - {("bpe", "dabpe"), ("nfce", "cupom"), ("nfe", "etiquetas")}
    ),
)
def test_a_faixa_ocupa_o_meio_da_folha_a4_a_45_graus_sem_sair_dela(representacao) -> None:
    documento, formato = representacao
    pdf = base.gerar(documento, _xmls(representacao)[0], formato=formato, simulacao=True)
    for pagina in ler_paginas(pdf):
        (faixa,) = _faixas(pagina)
        assert faixa.seno == pytest.approx(faixa.cosseno, abs=1e-3)
        # O DAMDFE tem o código de barras no alto, à direita (figura 2.7.1): a marca encolhe para não passar por ele.
        fracao = 0.65 if formato == "damdfe" else 0.75
        comprimento = stringWidth(faixa.texto, faixa.fonte, faixa.corpo)
        cantos = [
            (
                faixa.x + ao_longo * faixa.cosseno - acima * faixa.seno,
                faixa.y + ao_longo * faixa.seno + acima * faixa.cosseno,
            )
            for ao_longo in (0, comprimento)
            for acima in (0, 0.72 * faixa.corpo)
        ]
        assert all(0 < x < pagina.largura and 0 < y < pagina.altura for x, y in cantos)
        # No DACE o QR Code fica na diagonal: a marca se desloca o bastante para o fundo branco dele não a cortar.
        folga = 10 * 72 / 25.4 if formato == "dace" else 1
        assert sum(x for x, _ in cantos) / 4 == pytest.approx(pagina.largura / 2, abs=folga)
        assert sum(y for _, y in cantos) / 4 == pytest.approx(pagina.altura / 2, abs=folga)
        # Lida de longe: ocupa mais de três quartos do menor lado.
        assert comprimento * faixa.cosseno > fracao * min(pagina.largura, pagina.altura)


@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_documento_simulado_e_cancelado_leva_as_duas_marcas_sem_se_cruzarem(representacao) -> None:
    documento, formato = representacao
    pdf = base.gerar(
        documento, _xmls(representacao)[0], formato=formato, simulacao=True, situacao=CANCELADA
    )
    for pagina in ler_paginas(pdf):
        faixas = _faixas(pagina)
        situacoes = [m for m in marcas(pagina) if m.texto == CANCELADA.value]
        assert len(faixas) == len(situacoes) > 0
        for faixa, situacao in zip(faixas, situacoes, strict=True):
            # Linhas paralelas: a distância entre elas é a projeção na perpendicular.
            assert faixa.seno == pytest.approx(situacao.seno, abs=1e-4)
            distancia = abs(
                (situacao.y - faixa.y) * faixa.cosseno - (situacao.x - faixa.x) * faixa.seno
            )
            assert distancia > faixa.corpo and situacao.cor != faixa.cor


def test_xml_sem_registro_com_o_protocolo_do_simulador_leva_a_faixa() -> None:
    xml = re.sub(
        rb"(<(\w+:)?infProt>.*?</(?:\w+:)?tpAmb>)",
        rb"\1<\2verAplic>SIMULADOR-ONB</\2verAplic>",
        g.nfe_danfe(),
        flags=re.S,
    ).replace(b"tpAmb>1<", b"tpAmb>2<")
    assert xml != g.nfe_danfe()
    for opcoes in ({}, {"situacao": CANCELADA}):
        assert _sem_faixa(ler_paginas(base.gerar("nfe", xml, formato="danfe", **opcoes))) == []
    assert _sem_faixa(ler_paginas(base.gerar("nfe", g.nfe_danfe(), formato="danfe"))) == [1]


def test_nenhum_bloco_de_dentro_tira_a_faixa_pedida_de_fora() -> None:
    with marca_de_simulacao(True):
        with marca_de_simulacao(False):
            assert em_simulacao()
        pdf = base.gerar("nfe", g.nfe_danfe(), formato="danfe", simulacao=False)
        assert _sem_faixa(ler_paginas(pdf)) == []
    assert not em_simulacao()


def test_os_simuladores_assinam_com_o_nome_que_liga_a_faixa() -> None:
    nomes = {m.VER_APLIC for m in (simulador_bpe, simulador_dce, simulador_v2)}
    assert nomes == {APLICATIVO_SIMULADOR}


# --------------------------------------------------------------------------- o conteúdo


@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_simulacao_nao_imprime_protocolo_nem_aviso_em_vermelho(representacao) -> None:
    documento, formato = representacao
    for xml in _xmls(representacao):
        protocolos = [p.decode() for p in re.findall(rb"<(?:\w+:)?nProt>([0-9]+)<", xml)]
        (normal, simulado) = (
            ler_paginas(base.gerar(documento, xml, formato=formato, simulacao=simulacao))
            for simulacao in (False, True)
        )
        escrito = " ".join(t.texto for p in simulado for t in p.textos)
        assert not any(protocolo in escrito for protocolo in protocolos)
        assert len(normal) == len(simulado)
        vermelhos = [
            t.texto
            for p in simulado
            for t in p.textos
            if t.cor and t.cor[0] == "rg" and t.cor[1][0] > 0.5 > t.cor[1][1]
        ]
        if formato == "dabpe" and vermelhos:
            # Papel de cupom: o aviso continua na linha de baixo.
            vermelhos = [" ".join(vermelhos)]
        # Sem protocolo nenhum no XML, o aviso é da falta dele, e não da simulação; o da NFS-e é da NT 008 para `tpAmb` 2.
        esperados = {"NFS-e SEM VALIDADE JURÍDICA"} if documento == "nfse" else set()
        if not protocolos and documento != "nfse":
            esperados = {TEXTO_SEM_PROTOCOLO_COMPLETO}
        assert set(vermelhos) == esperados


def _digito(chave43: str) -> str:
    """Módulo 11 com pesos de 2 a 9, da direita para a esquerda (MOC 7.0, item 2.2.6.2)."""
    pesos = itertools.cycle(range(2, 10))
    resto = sum((ord(c) - 48) * p for c, p in zip(reversed(chave43), pesos, strict=False)) % 11
    return str(11 - resto) if resto > 1 else "0"


async def _emitir(cliente, tenant, corpo) -> tuple[str, dict]:
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.json()["estado"] == "autorizado", resposta.text
    return f"/v2/nfe/documentos/{corpo['referencia']}", resposta.json()


def _do_xml(xml: str, tag: str) -> str:
    return re.search(rf"<{tag}>([^<]*)</{tag}>", xml)[1]


@pytest.mark.parametrize("formato", ["a4", "simplificado"])
async def test_pela_rota_a_nfe_simulada_sai_com_a_chave_do_xml_e_sem_protocolo(
    formato, cliente, tenant_pronto
) -> None:
    rota, _ = await _emitir(cliente, tenant_pronto, pedido())
    quem = tenant_pronto["cabecalho"]
    xml = (await cliente.get(f"{rota}/xml", headers=quem)).text
    pdf = await cliente.get(f"{rota}/pdf", params={"formato": formato}, headers=quem)
    assert pdf.status_code == 200, pdf.text

    chave = re.search(r'Id="NFe([0-9A-Z]{44})"', xml)[1]
    assert _digito(chave[:43]) == chave[43] == _do_xml(xml, "cDV")
    assert _do_xml(xml, "tpAmb") == "2" and chave[35:43] == _do_xml(xml, "cNF")
    paginas = ler_paginas(pdf.content)
    assert _sem_faixa(paginas) == []
    for pagina in paginas:
        (codigo,) = ler_codigos_de_barras(pagina)
        assert codigo.texto == chave
        assert " ".join(re.findall("....", chave)) in " ".join(t.texto for t in pagina.textos)
    escrito = " ".join(t.texto for p in paginas for t in p.textos)
    assert _do_xml(xml, "nProt") not in escrito and _do_xml(xml, "verAplic") not in escrito
    if formato == "a4":
        (pagina,) = paginas
        rotulo = next(t for t in pagina.textos if t.texto == "PROTOCOLO DE AUTORIZAÇÃO DE USO")
        no_campo = [
            t.texto
            for t in pagina.textos
            if t.x >= rotulo.x - MM
            and rotulo.y - 6 * MM < t.y < rotulo.y
            and t not in marcas(pagina)
        ]
        assert no_campo == []


async def test_pela_rota_o_codigo_numerico_da_nota_simulada_e_sorteado(
    cliente, tenant_pronto
) -> None:
    codigos = set()
    for _ in range(3):
        rota, _ = await _emitir(cliente, tenant_pronto, pedido())
        xml = (await cliente.get(f"{rota}/xml", headers=tenant_pronto["cabecalho"])).text
        codigos.add(_do_xml(xml, "cNF"))
        assert int(_do_xml(xml, "cNF")) != int(_do_xml(xml, "nNF"))
    assert len(codigos) == 3 and "00000000" not in codigos


# --------------------------------------------------------------------------- de onde vem a faixa no XML sem registro


def _producao(xml: bytes, **campos: bytes) -> bytes:
    """`xml` com cada campo do cliente trocado pelo nome do simulador."""
    for tag in campos:
        xml, trocados = re.subn(
            rb"(<(?:\w+:)?" + tag.encode() + rb">)[^<]*", rb"\g<1>SIMULADOR-ONB", xml, count=1
        )
        assert trocados == 1, tag
    return xml


@pytest.mark.parametrize("campo", ["xProd", "infCpl", "xNome", "verProc"])
@pytest.mark.parametrize("tp_amb", [b"1", b"2"])
def test_campo_que_o_cliente_escreve_nao_liga_a_faixa(campo, tp_amb) -> None:
    base_ = g.nfe_danfe().replace(b"tpAmb>1<", b"tpAmb>" + tp_amb + b"<")
    xml = _producao(base_, **{campo: b""})
    assert not xml_do_simulador(xml)
    (pagina,) = ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    assert not _faixas(pagina)
    escrito = " ".join(t.texto for t in pagina.textos)
    protocolo = re.search(rb"nProt>([0-9]+)<", xml)[1].decode()
    assert protocolo in escrito


def _com_ver_aplic(tp_amb: bytes) -> bytes:
    xml = g.nfe_danfe().replace(b"tpAmb>1<", b"tpAmb>" + tp_amb + b"<")
    return re.sub(rb"(verAplic>)SP<", rb"\g<1>SIMULADOR-ONB<", xml)


def test_so_o_protocolo_do_simulador_liga_e_producao_nunca() -> None:
    assert xml_do_simulador(_com_ver_aplic(b"2"))
    assert not xml_do_simulador(_com_ver_aplic(b"1"))
    assert _sem_faixa(ler_paginas(base.gerar("nfe", _com_ver_aplic(b"1"), formato="danfe"))) == [1]
    # O registro diz que não é simulação: o XML não decide.
    nao = base.gerar("nfe", _com_ver_aplic(b"2"), formato="danfe", simulacao=False)
    assert _sem_faixa(ler_paginas(nao)) == [1]


@pytest.mark.parametrize(
    "xml",
    [
        b"nao e xml",
        # Outro namespace, o mesmo nome.
        b'<a xmlns="urn:x"><protNFe><infProt><verAplic>SIMULADOR-ONB</verAplic></infProt></protNFe></a>',
        # Fora do protocolo.
        b'<a xmlns="http://www.portalfiscal.inf.br/nfe"><infProt><verAplic>SIMULADOR-ONB</verAplic>'
        b"</infProt><verAplic>SIMULADOR-ONB</verAplic></a>",
        b'<a xmlns="http://www.portalfiscal.inf.br/nfe"><NFe><protNFe><infProt>'
        b"<verAplic>SIMULADOR-ONB</verAplic></infProt></protNFe></NFe></a>",
    ],
)
def test_fora_do_lugar_do_protocolo_nao_conta(xml) -> None:
    assert not xml_do_simulador(xml)
