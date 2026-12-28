"""DANFE NFC-e (cupom) no modelo do Manual de Padrões 6.0, em bobina de 80 mm e de 58 mm.

O manual: 3.1.1 a 3.1.8 (divisões e textos), 3.1.5 e 3.4 (QR Code de 25 mm com 3 mm de margem), 3.3 (papel de 56 mm ou
mais e margens laterais de 2 mm ou mais).
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from app.danfe import gerar, nfce_desenho
from app.danfe.comum import InfoContingencia
from app.danfe.marca_dagua import TEXTO_DA_FAIXA

from tests import golden_documentos as g
from tests.construir import com_campo, sem_campo, transformar
from tests.impressos_comum import (
    MM,
    Pagina,
    caixa_do_texto,
    chave_do_xml,
    defeitos_de_desenho,
    ler_paginas,
    marcas,
)

LARGURAS = (80, 58)
INF = "NFe/infNFe"
#: Texto com as letras mais largas da Helvetica.
LARGO = "MW" * 60


def _cupom(xml: bytes, largura: int, **opcoes: object) -> list[Pagina]:
    return ler_paginas(gerar("nfce", xml, formato="cupom", largura_mm=largura, **opcoes))


def _linhas(pagina: Pagina) -> list[str]:
    """O texto de cada linha da folha, de cima para baixo, sem a marca d'água."""
    por_altura: dict[float, list[tuple[float, str]]] = {}
    for t in pagina.textos:
        if abs(t.seno) < 0.001:
            por_altura.setdefault(round(t.y, 1), []).append((t.x, t.texto))
    return [" ".join(p for _, p in sorted(por_altura[y])) for y in sorted(por_altura, reverse=True)]


def _corpo(paginas: list[Pagina]) -> str:
    return " ".join(" ".join(linha for p in paginas for linha in _linhas(p)).split())


def _sem_espaco(texto: str) -> str:
    return "".join(texto.split())


def _cheio() -> bytes:
    """Todos os campos no tamanho máximo do XSD."""
    xml = g.nfce_cupom(extras=True, consumidor="estrangeiro")
    for caminho, valor in (
        ("emit/xNome", LARGO[:60]),
        ("emit/enderEmit/xLgr", LARGO[:60]),
        ("dest/idEstrangeiro", "W" * 20),
        ("dest/xNome", LARGO[:60]),
        ("dest/enderDest/xLgr", LARGO[:60]),
        ("total/ICMSTot/vProd", "9999999999999.99"),
        ("total/ICMSTot/vNF", "9999999999999.99"),
        ("total/ICMSTot/vDesc", "9999999999999.99"),
        ("pag/vTroco", "9999999999999.99"),
        ("infAdic/infAdFisco", "F" * 2000),
    ):
        xml = com_campo(xml, f"{INF}/{caminho}", valor)

    def itens(raiz) -> None:
        for elemento in raiz.iter():
            nome = elemento.tag.rsplit("}", 1)[-1]
            novo = {
                "cProd": "9" * 60,
                "xProd": LARGO[:120],
                "uCom": "WWWWWW",
                "qCom": "99999999999.9999",
                "vUnCom": "99999999999.9999999999",
                "vPag": "9999999999999.99",
            }.get(nome)
            if novo:
                elemento.text = novo

    return transformar(xml, itens)


CASOS: dict[str, Callable[[], bytes]] = {
    "producao": g.nfce_cupom,
    "homologacao": lambda: g.nfce_cupom(tp_amb="2"),
    "contingencia": lambda: g.nfce_cupom(tp_emis="9", com_protocolo=False),
    "sem_qr": lambda: g.nfce_cupom(com_qr=False, com_url=False),
    "extras": lambda: g.nfce_cupom(extras=True),
    "maximos": _cheio,
    "muitos_itens": lambda: g.com_itens(g.nfce_cupom(), 60),
    "texto_hostil": lambda: com_campo(
        g.nfce_cupom(), f"{INF}/det/prod/xProd", "<b>%s</b> \\ (\u20ac)\t\n" + "x" * 90
    ),
}


@pytest.mark.parametrize("largura", LARGURAS)
@pytest.mark.parametrize("caso", CASOS)
def test_nada_sobreposto_cortado_ou_fora_da_margem(caso: str, largura: int) -> None:
    paginas = _cupom(CASOS[caso](), largura)
    for pagina in paginas:
        assert pagina.largura == pytest.approx(largura * MM)
        # 3.3: margens laterais de 2 mm ou mais.
        assert defeitos_de_desenho(pagina, margem=2.0) == []


@pytest.mark.parametrize("largura", LARGURAS)
def test_nenhum_valor_do_item_e_cortado(largura: int) -> None:
    corpo = _sem_espaco(_corpo(_cupom(_cheio(), largura)))
    for valor in (
        "9" * 60,
        "99.999.999.999,9999999999",
        "99.999.999.999,9999",
        "9.999.999.999.999,99",
        LARGO[:120],
        "F" * 2000,
    ):
        assert valor in corpo, valor[:30]


def test_a_conferencia_reprova_texto_deslocado(monkeypatch) -> None:
    original = nfce_desenho._Bobina.linha_de_base
    monkeypatch.setattr(
        nfce_desenho._Bobina, "linha_de_base", lambda self, corpo: original(self, corpo) + 4
    )
    (pagina,) = _cupom(g.nfce_cupom(), 58)
    assert defeitos_de_desenho(pagina, margem=2.0)


@pytest.mark.parametrize("largura", LARGURAS)
def test_divisoes_e_rotulos_na_ordem_do_modelo(largura: int) -> None:
    xml = transformar(
        g.nfce_cupom(extras=True),
        lambda raiz: g._definir(
            g._achar(raiz, "NFe", "infNFe", "total", "ICMSTot"), "vTotTrib", "9.87"
        ),
    )
    corpo = _corpo(_cupom(xml, largura))
    ordem = [
        "CNPJ 11.222.333/0001-81",
        "Documento Auxiliar da Nota Fiscal de Consumidor Eletrônica",
        "CÓDIGO",
        "VL TOTAL",
        "Qtde. total de itens 2",
        "Valor total R$ 77,80",
        "Desconto R$ 1,00",
        "Acréscimos R$ 2,00",
        "Valor a Pagar R$",
        "FORMA PAGAMENTO VALOR PAGO R$",
        "Dinheiro 77,80",
        "PIX 50,00",
        "Troco R$ 0,20",
        "Consulte pela Chave de Acesso em",
        g.URL_CONSULTA_NFCE[:30],
        " ".join(chave_do_xml(xml)[i : i + 4] for i in range(0, 44, 4)),
        "CONSUMIDOR CPF: 111.444.777-35",
        "Consumidor Exemplo",
        "Rua Entrega, 9, Centro, Sao Paulo, SP",
        "NFC-e nº 000.000.123 Série 001 15/01/2025 10:30",
        "Protocolo de autorização: ",
        "Data de autorização",
        "Mensagem fiscal da UF",
        "Tributos Totais Incidentes (Lei Federal 12.741/2012): R$ 9,87",
    ]
    posicoes = [corpo.index(trecho) for trecho in ordem]
    assert posicoes == sorted(posicoes), list(zip(ordem, posicoes, strict=True))
    assert "DANFE" not in corpo and "open_notas_br" not in corpo, "nada fora do modelo"


@pytest.mark.parametrize("largura", LARGURAS)
def test_item_com_os_numeros_em_colunas_e_o_valor_do_xml_sem_arredondar(largura: int) -> None:
    xml = com_campo(g.nfce_cupom(), f"{INF}/det/prod/vUnCom", "3.8912000000")
    linhas = _linhas(_cupom(xml, largura)[0])
    assert "QTD UN VL UNIT VL TOTAL" in linhas and "10 UN 3,8912 38,90" in linhas


def test_endereco_completo_do_emitente_e_endereco_de_entrega() -> None:
    xml = g.nfce_cupom(extras=True)
    emit = f"{INF}/emit/enderEmit"
    for campo, valor in (("xLgr", "Rua A"), ("nro", "7"), ("xBairro", "Vila"), ("CEP", "01310100")):
        xml = com_campo(xml, f"{emit}/{campo}", valor)

    def entrega(raiz) -> None:
        inf = g._achar(raiz, "NFe", "infNFe")
        grupo = g._filho(inf, "entrega")
        g._filho(grupo, "xLgr", "Rua da Entrega")

    corpo = _corpo(_cupom(transformar(xml, entrega), 80))
    assert "Rua A, 7, Vila" in corpo and "CEP 01310-100" in corpo and "Brasil" not in corpo
    assert "Endereço de entrega: Rua da Entrega" in corpo


@pytest.mark.parametrize("largura", LARGURAS)
def test_qr_code_de_25_mm_com_margem_clara_de_3_mm(largura: int) -> None:
    (pagina,) = _cupom(g.nfce_cupom(), largura)
    (qr,) = pagina.imagens
    # A imagem leva um módulo de borda de cada lado: o conteúdo é menor que ela, e ainda passa dos 25 mm.
    assert qr.largura >= 28 * MM - 0.01 and qr.altura == pytest.approx(qr.largura)
    assert qr.x >= 5 * MM and qr.direita <= pagina.largura - 5 * MM
    assert qr.x + qr.largura / 2 == pytest.approx(pagina.largura / 2)
    for texto in pagina.textos:
        if abs(texto.seno) < 0.001:
            _, base, _, topo = caixa_do_texto(texto)
            assert base >= qr.topo + 3 * MM or topo <= qr.y - 3 * MM, texto.texto


@pytest.mark.parametrize("largura", LARGURAS)
def test_simulacao_tem_so_a_faixa_e_os_campos_do_protocolo_vazios(largura: int) -> None:
    xml = g.nfce_cupom(tp_amb="2")
    paginas = _cupom(xml, largura, simulacao=True)
    corpo = _corpo(paginas)
    assert all(TEXTO_DA_FAIXA in [t.texto for t in marcas(p)] for p in paginas)
    assert "HOMOLOGAÇÃO" not in corpo
    assert "Protocolo de autorização: Data de autorização" in corpo
    assert _sem_espaco(chave_do_xml(xml)) in _sem_espaco(corpo)


@pytest.mark.parametrize("largura", LARGURAS)
@pytest.mark.parametrize("ambiente", ["1", "2"])
def test_producao_e_homologacao_nao_levam_a_faixa(largura: int, ambiente: str) -> None:
    paginas = _cupom(g.nfce_cupom(tp_amb=ambiente), largura)
    assert not any(marcas(p) for p in paginas)
    assert ("HOMOLOGAÇÃO" in _corpo(paginas)) is (ambiente == "2")


def test_cupom_que_nao_cabe_numa_pagina_do_pdf_continua_em_outra() -> None:
    paginas = _cupom(g.com_itens(g.nfce_cupom(), 990), 58)
    assert len(paginas) > 1
    for pagina in paginas:
        assert pagina.altura <= 14400 and defeitos_de_desenho(pagina, margem=2.0) == []
    corpo = _corpo(paginas)
    assert "Qtde. total de itens 990" in corpo and "Consulte pela Chave" in corpo


@pytest.mark.parametrize("largura", LARGURAS)
def test_letra_que_a_fonte_nao_tem_nao_quebra_o_cupom(largura: int) -> None:
    xml = com_campo(g.nfce_cupom(), f"{INF}/det/prod/xProd", "CAIXA \U0001f600 \u4e2d")
    assert gerar("nfce", xml, formato="cupom", largura_mm=largura).startswith(b"%PDF")


def test_campo_ausente_nao_vira_linha_vazia_nem_valor_inventado() -> None:
    xml = sem_campo(g.nfce_cupom(), f"{INF}/pag/detPag/vPag")
    corpo = _corpo(_cupom(xml, 80))
    assert "Dinheiro —" in corpo and "Tributos" not in corpo and "entrega" not in corpo


@pytest.mark.parametrize(
    ("formato", "largura", "trecho"), [("cupom", "58", None), ("danfe", "58", "cupom")]
)
async def test_rota_de_representacao_aceita_a_largura_so_no_cupom(
    cliente, formato: str, largura: str, trecho: str | None
) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"bobina-{formato}", "nome": "Bobina LTDA"}
    )
    xml = g.nfce_cupom() if formato == "cupom" else g.nfe_danfe()
    resposta = await cliente.post(
        f"/v1/representacoes?formato={formato}&largura={largura}",
        files={"arquivo": ("nota.xml", xml, "application/xml")},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    if trecho:
        assert resposta.status_code == 422 and trecho in resposta.text
    else:
        assert resposta.status_code == 200, resposta.text
        assert ler_paginas(resposta.content)[0].largura == pytest.approx(58 * MM)


async def test_rota_da_emissao_recusa_largura_fora_do_cupom(cliente) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "bobina-emissao", "nome": "Bobina LTDA"}
    )
    resposta = await cliente.get(
        "/v1/emissoes/00000000-0000-0000-0000-000000000001/representacao?formato=danfse&largura=58",
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert resposta.status_code == 422 and "cupom" in resposta.text


def test_numero_que_nao_e_numero_sai_como_veio_e_campos_vazios_viram_travessao() -> None:
    xml = com_campo(g.nfce_cupom(), f"{INF}/det/prod/qCom", "dez")
    xml = com_campo(xml, f"{INF}/emit/enderEmit/xLgr", LARGO[:60])
    xml = sem_campo(xml, f"{INF}/emit/enderEmit/CEP")

    def sem_identificacao(raiz) -> None:
        inf = g._achar(raiz, "NFe", "infNFe")
        inf.attrib.pop("Id")
        for nome in ("nNF", "serie", "dhEmi"):
            g._definir(g._achar(inf, "ide"), nome, "")

    corpo = _corpo(_cupom(transformar(xml, sem_identificacao), 80))
    assert "dez UN" in corpo and "NFC-e nº — Série — —" in corpo
    assert "Campos ausentes no XML: chave, numero" in corpo


def test_epec_e_segunda_via_da_contingencia() -> None:
    epec = InfoContingencia(epec_protocolo="135250000000009", epec_data="15/01/2025 10:32:00")
    xml = g.nfce_cupom(tp_emis="4", com_protocolo=False)
    corpo = _corpo(_cupom(xml, 58, contingencia=epec))
    assert "Protocolo do EPEC: 135250000000009" in corpo and "Motivo: —" in corpo
    xml = g.nfce_cupom(tp_emis="9", com_protocolo=False)
    corpo = _corpo(_cupom(xml, 58, contingencia=InfoContingencia(via_estabelecimento=True)))
    assert "Via do Estabelecimento" in corpo
