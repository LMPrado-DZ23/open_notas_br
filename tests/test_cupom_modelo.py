"""DANFE NFC-e (cupom) no modelo do Manual de Padrões 6.0, em bobina de 80 mm e de 58 mm.

O manual: 3.1.1 a 3.1.8 (divisões e textos), 3.1.5 e 3.4 (QR Code de 25 mm com 3 mm de margem), 3.3 (papel de 56 mm ou
mais e margens laterais de 2 mm ou mais).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from io import BytesIO

import pytest
import segno
from app.danfe import gerar, nfce_desenho
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import InfoContingencia
from app.danfe.marca_dagua import TEXTO_DA_FAIXA
from PIL import Image
from pypdf import PdfReader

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
    assert "Campos ausentes" not in corpo  # o aviso vai na resposta, nunca no papel


def test_epec_e_segunda_via_da_contingencia() -> None:
    epec = InfoContingencia(epec_protocolo="135250000000009", epec_data="15/01/2025 10:32:00")
    xml = g.nfce_cupom(tp_emis="4", com_protocolo=False)
    corpo = _corpo(_cupom(xml, 58, contingencia=epec))
    assert "Protocolo do EPEC: 135250000000009" in corpo and "Motivo: —" in corpo
    xml = g.nfce_cupom(tp_emis="9", com_protocolo=False)
    corpo = _corpo(_cupom(xml, 58, contingencia=InfoContingencia(via_estabelecimento=True)))
    assert "Via do Estabelecimento" in corpo


# ------------------------------------------------------- valor a pagar (manual 3.1.3; NT 2025.002, W60)


def _local(elemento) -> str:
    return elemento.tag.rsplit("}", 1)[-1]


def _primeiro(raiz, nome: str):
    return next(e for e in raiz.iter() if _local(e) == nome)


def _novo(pai, nome: str, texto: str | None = None):
    filho = pai.makeelement(pai.tag.rsplit("}", 1)[0] + "}" + nome, {})
    filho.text = texto
    pai.append(filho)
    return filho


def _no_total(campo: str, valor: str):
    def mudar(raiz) -> None:
        tot = _primeiro(raiz, "ICMSTot")
        alvo = next((e for e in tot if _local(e) == campo), None)
        if alvo is None:
            _novo(tot, campo, valor)
        else:
            alvo.text = valor

    return mudar


def _servicos(raiz) -> None:
    _novo(_novo(_primeiro(raiz, "total"), "ISSQNtot"), "vServ", "4.00")


def _pis_e_cofins_st(raiz) -> None:
    imposto = _primeiro(raiz, "imposto")
    for grupo, valor, soma in (
        ("PISST", ("vPIS", "1.50"), "indSomaPISST"),
        ("COFINSST", ("vCOFINS", "2.50"), "indSomaCOFINSST"),
    ):
        no = _novo(imposto, grupo)
        _novo(no, valor[0], valor[1])
        _novo(no, soma, "1")


def _desonerado(raiz) -> None:
    icms = _primeiro(raiz, "ICMS00")
    _novo(icms, "vICMSDeson", "7.00")
    _novo(icms, "indDeduzDeson", "1")


def _a_pagar(*mudancas, vnf: str, vnftot: str = "", troco: str = "") -> bytes:
    def mudar(raiz) -> None:
        for mudanca in mudancas:
            mudanca(raiz)
        _no_total("vNF", vnf)(raiz)
        if vnftot:
            _novo(_primeiro(raiz, "total"), "vNFTot", vnftot)
        pago = Decimal(vnftot or vnf) + Decimal(troco or "0")
        _primeiro(raiz, "vPag").text = f"{pago:.2f}"
        if troco:
            _novo(_primeiro(raiz, "pag"), "vTroco", troco)

    return transformar(g.nfce_cupom(), mudar)


#: (XML, linha do componente, valor a pagar). Os itens somam 77,80.
COMPONENTES = {
    "icms_st": (_a_pagar(_no_total("vST", "10.00"), vnf="87.80"), "ICMS-ST R$ 10,00", "87,80"),
    "fcp_st": (_a_pagar(_no_total("vFCPST", "2.00"), vnf="79.80"), "FCP-ST R$ 2,00", "79,80"),
    "monofasico": (
        _a_pagar(_no_total("vICMSMonoReten", "5.00"), vnf="82.80"),
        "ICMS monofásico retido R$ 5,00",
        "82,80",
    ),
    "ipi": (_a_pagar(_no_total("vIPI", "3.00"), vnf="80.80"), "IPI R$ 3,00", "80,80"),
    "ipi_devolvido": (
        _a_pagar(_no_total("vIPIDevol", "3.00"), vnf="80.80"),
        "IPI devolvido R$ 3,00",
        "80,80",
    ),
    "ii": (_a_pagar(_no_total("vII", "1.00"), vnf="78.80"), "II R$ 1,00", "78,80"),
    "servicos": (_a_pagar(_servicos, vnf="81.80"), "Serviços R$ 4,00", "81,80"),
    "pis_cofins_st": (
        _a_pagar(_pis_e_cofins_st, vnf="81.80"),
        "PIS-ST e COFINS-ST R$ 4,00",
        "81,80",
    ),
    "desonerado": (
        _a_pagar(_desonerado, vnf="70.80"),
        "ICMS desonerado deduzido R$ -7,00",
        "70,80",
    ),
    "ibs_cbs": (_a_pagar(vnf="77.80", vnftot="98.80"), "IBS/CBS/IS R$ 21,00", "98,80"),
    "ibs_cbs_com_frete": (
        _a_pagar(_no_total("vFrete", "3.00"), vnf="80.80", vnftot="101.80"),
        "IBS/CBS/IS R$ 21,00",
        "101,80",
    ),
    "st_com_troco": (
        _a_pagar(_no_total("vST", "10.00"), vnf="87.80", troco="4.00"),
        "ICMS-ST R$ 10,00",
        "87,80",
    ),
}


@pytest.mark.parametrize("largura", LARGURAS)
@pytest.mark.parametrize("caso", COMPONENTES)
def test_valor_a_pagar_e_o_total_do_xml_e_fecha_com_pagos_menos_troco(caso, largura) -> None:
    xml, componente, a_pagar = COMPONENTES[caso]
    paginas = _cupom(xml, largura)
    linhas = [" ".join(linha.split()) for p in paginas for linha in _linhas(p)]
    assert f"Valor a Pagar R$ {a_pagar}" in linhas
    assert "Valor total R$ 77,80" in linhas
    assert linhas.index("Valor total R$ 77,80") < linhas.index(componente)
    assert linhas.index(componente) < linhas.index(f"Valor a Pagar R$ {a_pagar}")

    def numero(texto: str) -> Decimal:
        return Decimal(texto.replace(".", "").replace(",", "."))

    inicio = linhas.index("FORMA PAGAMENTO VALOR PAGO R$") + 1
    pago = numero(linhas[inicio].rsplit(" ", 1)[1])
    troco = next((numero(t.rsplit(" ", 1)[1]) for t in linhas if t.startswith("Troco R$")), 0)
    assert pago - troco == numero(a_pagar)


def test_item_que_nao_soma_no_total_sai_marcado() -> None:
    def mudar(raiz) -> None:
        [e for e in raiz.iter() if _local(e) == "indTot"][1].text = "0"
        _no_total("vProd", "38.90")(raiz)
        _no_total("vNF", "38.90")(raiz)

    corpo = _corpo(_cupom(transformar(g.nfce_cupom(), mudar), 80))
    assert corpo.count("(não soma no total)") == 1
    assert "Valor total R$ 38,90" in corpo


@pytest.mark.parametrize(
    ("codigo", "nome"),
    [
        ("14", "Duplicata Mercantil"),
        ("16", "Depósito Bancário"),
        ("18", "Transferência Bancária"),
        ("19", "Fidelidade, Cashback"),
        ("20", "PIX Estático"),
        ("21", "Crédito em Loja"),
        ("22", "Pagamento Eletrônico não Informado"),
        ("23", "PIX Automático"),
        ("24", "TEF Book Transfer"),
        ("91", "Pagamento Posterior"),
    ],
)
def test_forma_de_pagamento_da_tabela_oficial_sai_pelo_nome(codigo, nome) -> None:
    xml = com_campo(g.nfce_cupom(), f"{INF}/pag/detPag/tPag", codigo)
    assert f"{nome} 77,80" in _corpo(_cupom(xml, 80))


def test_outros_sai_com_a_descricao_do_xml() -> None:
    def mudar(raiz) -> None:
        _primeiro(raiz, "tPag").text = "99"
        _novo(_primeiro(raiz, "detPag"), "xPag", "Vale da loja")

    assert "Vale da loja 77,80" in _corpo(_cupom(transformar(g.nfce_cupom(), mudar), 58))


def test_numero_gigante_no_xml_nao_derruba_o_cupom() -> None:
    xml = com_campo(g.nfce_cupom(), f"{INF}/ide/nNF", "9" * 5000)
    assert _cupom(xml, 80)


# ------------------------------------------------------------------ 58 mm: o mesmo conteúdo, nos casos difíceis


def _muitos_pagamentos() -> bytes:
    def mudar(raiz) -> None:
        pag = _primeiro(raiz, "pag")
        for numero in range(20):
            detalhe = _novo(pag, "detPag")
            _novo(detalhe, "tPag", "99")
            _novo(detalhe, "xPag", f"{numero:02d}-{LARGO[:57]}")
            _novo(detalhe, "vPag", "9999999999999.99")

    return transformar(g.nfce_cupom(extras=True), mudar)


def _contingencia_longa(tp_emis: str) -> bytes:
    xml = g.nfce_cupom(tp_emis=tp_emis, com_protocolo=False, extras=True)

    def mudar(raiz) -> None:
        ide = _primeiro(raiz, "ide")
        _novo(ide, "dhCont", "2025-01-15T10:00:00-03:00")
        _novo(ide, "xJust", LARGO[:256])

    return transformar(xml, mudar)


#: nome: (XML, opções de `gerar`).
DIFICEIS: dict[str, tuple[Callable[[], bytes], dict[str, object]]] = {
    **{nome: (caso, {}) for nome, caso in CASOS.items()},
    "muitos_pagamentos": (_muitos_pagamentos, {}),
    "epec": (
        lambda: _contingencia_longa("4"),
        {"contingencia": InfoContingencia(epec_protocolo="9" * 15, epec_data="15/01/2025 10:32")},
    ),
    "via_do_estabelecimento": (
        lambda: _contingencia_longa("9"),
        {"contingencia": InfoContingencia(via_estabelecimento=True)},
    ),
    "simulacao_nos_maximos": (_cheio, {"simulacao": True}),
}


@pytest.mark.parametrize("caso", DIFICEIS)
def test_58_mm_tem_o_mesmo_conteudo_de_80_mm_sem_defeito_de_desenho(caso: str) -> None:
    montar, opcoes = DIFICEIS[caso]
    xml = montar()
    paginas = {largura: _cupom(xml, largura, **opcoes) for largura in LARGURAS}
    for largura, folhas in paginas.items():
        for folha in folhas:
            assert folha.largura == pytest.approx(largura * MM)
            assert defeitos_de_desenho(folha, margem=2.0) == [], largura
    # A largura só muda onde a linha quebra: caractere por caractere, o texto é o mesmo e na mesma ordem.
    assert _sem_espaco(_corpo(paginas[58])) == _sem_espaco(_corpo(paginas[80]))


def _qr_de(tamanho: int) -> str:
    base = f"{g.URL_CONSULTA_NFCE}/qrcode?p="
    return base + ("Ab3+/9=|" * 200)[: tamanho - len(base)]


@pytest.mark.parametrize("largura", LARGURAS)
@pytest.mark.parametrize("tamanho", [100, 500, 1000], ids="{}_caracteres".format)
def test_qr_impresso_e_o_conteudo_do_xml_com_o_simbolo_de_25_mm(largura: int, tamanho: int) -> None:
    """Item 3.4: o símbolo, sem a borda da imagem, tem 25 mm ou mais em todo tamanho que o XSD admite."""
    conteudo = _qr_de(tamanho)
    pdf = gerar(
        "nfce",
        com_campo(g.nfce_cupom(), "NFe/infNFeSupl/qrCode", conteudo),
        formato="cupom",
        largura_mm=largura,
    )
    (impressa,) = PdfReader(BytesIO(pdf)).pages[0].images
    codigo = segno.make(conteudo, error="m")
    esperada = BytesIO()
    codigo.save(esperada, kind="png", scale=3, border=1)
    pontos = Image.open(esperada).convert("L")
    assert impressa.image.size == pontos.size
    assert impressa.image.convert("L").tobytes() == pontos.tobytes()

    (pagina,) = ler_paginas(pdf)
    (qr,) = pagina.imagens
    modulos = codigo.symbol_size(border=0)[0]
    assert qr.largura * modulos / (modulos + 2) >= 25 * MM
    assert defeitos_de_desenho(pagina, margem=2.0) == []


@pytest.mark.parametrize("largura", [0, 50, 57, 72])
def test_largura_que_nao_e_de_bobina_suportada_e_recusada_com_a_fonte(largura: int) -> None:
    with pytest.raises(ErroRepresentacao, match=r"use 80 ou 58 .*item 3\.3"):
        gerar("nfce", g.nfce_cupom(), formato="cupom", largura_mm=largura)


@pytest.mark.parametrize(
    ("metodo", "rota"),
    [
        ("POST", "/v1/representacoes?formato=cupom&largura=57"),
        ("GET", "/v1/emissoes/00000000-0000-0000-0000-000000000001/representacao?largura=57"),
        ("GET", f"/v1/contingencia/{'1' * 44}/representacao?largura=57"),
    ],
)
async def test_rotas_v1_recusam_largura_invalida_no_formato_de_erro(cliente, metodo, rota) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "bobina-57", "nome": "Bobina LTDA"})
    resposta = await cliente.request(metodo, rota, headers={"X-API-Key": criado.json()["api_key"]})
    assert resposta.status_code == 422, resposta.text
    assert resposta.headers["content-type"].startswith("application/problem+json")
    problema = resposta.json()
    assert problema["type"].endswith("/validacao")
    assert ["query", "largura"] in [erro["loc"] for erro in problema["errors"]]
