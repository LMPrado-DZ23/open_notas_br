"""DANFE A4 no modelo do MOC 7.0, Anexo II (Anexo III.02, retrato, folhas soltas), medido no próprio PDF.

Cada teste cita o item do Anexo II que confere. Os casos estão em `tests/danfe_casos.py`: uma nota de um item, 60 itens,
todos os campos no tamanho máximo do XSD, todos os quadros, contingências, homologação, cancelada, sem CEP, com logotipo e
simulação.
"""

from __future__ import annotations

import itertools
import re

import pytest
from app.danfe import base
from app.danfe.a4 import TOTAIS_RTC, DadosDanfeA4, ItemNfe, Local, Volume, extrair_danfe_a4
from app.danfe.a4_desenho import COLUNAS, gerar_danfe_a4
from app.danfe.avisos_do_impresso import coletar
from app.danfe.comum import InfoContingencia, dados_de_contingencia
from app.danfe.quadros import Folha
from lxml import etree

from tests import danfe_casos as casos
from tests.construir import com_campo
from tests.golden_documentos import _achar, _definir, nfe_danfe
from tests.impressos_comum import (
    MM,
    Pagina,
    Texto,
    caixa_do_texto,
    chave_do_xml,
    defeitos_de_desenho,
    ler_codigos_de_barras,
    ler_paginas,
)

#: Rótulos do Anexo III.02 e do item 3.8.2, na ordem em que aparecem na folha.
CANHOTO = ("DATA DE RECEBIMENTO", "IDENTIFICAÇÃO E ASSINATURA DO RECEBEDOR")
TOPO = (
    "IDENTIFICAÇÃO DO EMITENTE",
    "DANFE",
    "0 - ENTRADA",
    "1 - SAÍDA",
    "CHAVE DE ACESSO",
    "NATUREZA DA OPERAÇÃO",
    "PROTOCOLO DE AUTORIZAÇÃO DE USO",
    "INSCRIÇÃO ESTADUAL",
    "INSCRIÇÃO ESTADUAL DO SUBSTITUTO TRIBUTÁRIO",
    "CNPJ / CPF",
)
QUADROS = {
    "DESTINATÁRIO / REMETENTE": (
        "NOME / RAZÃO SOCIAL",
        "CNPJ / CPF",
        "DATA DA EMISSÃO",
        "ENDEREÇO",
        "BAIRRO / DISTRITO",
        "CEP",
        "DATA DA ENTRADA / SAÍDA",
        "MUNICÍPIO",
        "FONE / FAX",
        "UF",
        "INSCRIÇÃO ESTADUAL",
        "HORA DA SAÍDA",
    ),
    "FATURA / DUPLICATA": (),
    "CÁLCULO DO IMPOSTO": (
        "BASE DE CÁLCULO DO ICMS",
        "VALOR DO ICMS",
        "BASE DE CÁLCULO DO ICMS ST",
        "VALOR DO ICMS SUBSTITUIÇÃO",
        "VALOR TOTAL DOS PRODUTOS",
        "VALOR DO FRETE",
        "VALOR DO SEGURO",
        "DESCONTO",
        "OUTRAS DESPESAS ACESSÓRIAS",
        "VALOR TOTAL DO IPI",
        "VALOR TOTAL DA NOTA",
    ),
    "TRANSPORTADOR / VOLUMES TRANSPORTADOS": (
        "NOME / RAZÃO SOCIAL",
        "FRETE POR CONTA",
        "CÓDIGO ANTT",
        "PLACA DO VEÍCULO",
        "UF",
        "CNPJ / CPF",
        "ENDEREÇO",
        "MUNICÍPIO",
        "UF",
        "INSCRIÇÃO ESTADUAL",
        "QUANTIDADE",
        "ESPÉCIE",
        "MARCA",
        "NUMERAÇÃO",
        "PESO BRUTO",
        "PESO LÍQUIDO",
    ),
    "DADOS DOS PRODUTOS / SERVIÇOS": tuple(parte for rotulo, *_ in COLUNAS for parte in rotulo),
    "DADOS ADICIONAIS": ("INFORMAÇÕES COMPLEMENTARES", "RESERVADO AO FISCO"),
}
ISSQN = (
    "INSCRIÇÃO MUNICIPAL",
    "VALOR TOTAL DOS SERVIÇOS",
    "BASE DE CÁLCULO DO ISSQN",
    "VALOR DO ISSQN",
)


def _escrito(pagina: Pagina) -> list[str]:
    return [t.texto for t in pagina.textos]


def _tudo(paginas: list[Pagina]) -> str:
    return " ".join(t for p in paginas for t in _escrito(p))


def _sem_espaco(texto: str) -> str:
    return re.sub(r"\s", "", texto)


def _achado(pagina: Pagina, inicio: str) -> Texto:
    return next(t for t in pagina.textos if t.texto.startswith(inicio))


def _em_ordem(escrito: list[str], rotulos: tuple[str, ...]) -> list[str]:
    """Os rótulos que faltam na ordem dada."""
    resto, faltam = iter(escrito), []
    for rotulo in rotulos:
        if rotulo not in resto:
            faltam.append(rotulo)
            break
    return faltam


# --------------------------------------------------------------------------- nada sobreposto, cortado ou fora


@pytest.mark.parametrize("caso", casos.CASOS)
def test_todo_texto_fica_no_seu_quadro_sem_cruzar_linha_nem_outro_texto(caso) -> None:
    paginas = ler_paginas(casos.pdf_do_caso(caso))
    assert [defeitos_de_desenho(p, margem=5) for p in paginas] == [[] for _ in paginas]
    # As linhas do modelo existem: sem elas a medida acima não provaria nada.
    assert all(len(p.linhas) + len(p.retangulos) > 80 for p in paginas)


@pytest.mark.parametrize(
    ("deslocar", "defeito"),
    [
        ((0, 1.8), "linha sobre o texto"),
        ((30, 0), "sobre o texto"),
        ((0, -4), "texto sobre texto"),
        ((-4, 0), "fora da margem"),
    ],
)
def test_a_medida_reprova_texto_fora_do_lugar(monkeypatch, deslocar, defeito) -> None:
    original = Folha.texto

    def torto(self, x, y, texto, **opcoes):
        if texto == "VENDA DE MERCADORIA" or (texto.startswith("3525 ") and deslocar[0] > 0):
            x, y = x + deslocar[0], y + deslocar[1]
        original(self, x, y, texto, **opcoes)

    monkeypatch.setattr(Folha, "texto", torto)
    (pagina,) = ler_paginas(casos.pdf_do_caso("um-item"))
    assert any(defeito in achado for achado in defeitos_de_desenho(pagina, margem=5))


# --------------------------------------------------------------------------- quadros e campos do modelo


@pytest.mark.parametrize("dados", [None, "um-item", "todos-os-quadros"])
def test_todo_campo_do_modelo_aparece_na_ordem_mesmo_sem_valor(dados) -> None:
    """Itens 3.1 e 3.6.3 e Anexo III.02."""
    pdf = gerar_danfe_a4(DadosDanfeA4()) if dados is None else casos.pdf_do_caso(dados)
    (pagina,) = ler_paginas(pdf)
    assert (pagina.largura / MM, pagina.altura / MM) == pytest.approx((210, 297), abs=0.1)
    escrito = _escrito(pagina)
    assert _em_ordem(escrito, (*CANHOTO, "NF-e", *TOPO)) == []
    assert _em_ordem(escrito, tuple(QUADROS)) == []
    limites = [escrito.index(titulo) for titulo in QUADROS] + [len(escrito)]
    for (titulo, rotulos), inicio, fim in zip(QUADROS.items(), limites, limites[1:], strict=False):
        conferidos = tuple("CSOSN" if r == "CST" and "CSOSN" in escrito else r for r in rotulos)
        assert _em_ordem(escrito[inicio:fim], conferidos) == [], titulo
    # O ISSQN é o único quadro suprimido, e só quando a nota não tem nada dele (item 3.3.3).
    assert (_em_ordem(escrito, ("CÁLCULO DO ISSQN", *ISSQN)) == []) is (dados == "todos-os-quadros")


def test_todo_valor_do_xml_sai_no_campo_dele() -> None:
    (pagina,) = ler_paginas(casos.pdf_do_caso("todos-os-quadros"))
    abaixo = {}
    for texto in pagina.textos:
        caixa = min(
            (
                r
                for r in pagina.retangulos
                if r.cor is None and r.x <= texto.x + 0.5 <= r.direita and r.y <= texto.y <= r.topo
            ),
            key=lambda r: r.largura * r.altura,
            default=None,
        )
        abaixo.setdefault((caixa.x, caixa.y) if caixa else None, []).append(texto.texto)
    campos = {tuple(textos) for textos in abaixo.values()}
    for esperado in (
        ("NATUREZA DA OPERAÇÃO", "VENDA DE MERCADORIA"),
        ("PROTOCOLO DE AUTORIZAÇÃO DE USO", "135250000000001 15/01/2025 10:31:00"),
        ("CNPJ / CPF", "11.222.333/0001-81"),
        ("DATA DA EMISSÃO", "15/01/2025"),
        ("DATA DA ENTRADA / SAÍDA", "15/01/2025"),
        ("HORA DA SAÍDA", "14:05:00"),
        ("ENDEREÇO", "Avenida de Exemplo, 200, Sala 4"),
        ("BAIRRO / DISTRITO", "Jardim Exemplo"),
        ("CEP", "01001-000"),
        ("FONE / FAX", "(21) 4444-5555"),
        ("BASE DE CÁLCULO DO ICMS ST", "2.300,00"),
        ("VALOR DO ICMS SUBSTITUIÇÃO", "54,00"),
        ("VALOR DO FRETE", "80,00"),
        ("VALOR DO SEGURO", "12,50"),
        ("DESCONTO", "10,00"),
        ("OUTRAS DESPESAS ACESSÓRIAS", "7,25"),
        ("VALOR TOTAL DO IPI", "100,00"),
        ("VALOR TOTAL DA NOTA", "3.243,75"),
        ("VALOR DA CBS", "18,00"),
        ("VALOR DO IBS UF", "1,50"),
        ("VALOR DO IBS MUNICÍPIO", "0,50"),
        ("VALOR DO IMPOSTO SELETIVO", "2,00"),
        ("FRETE POR CONTA", "1 - Destinatário"),
        ("CÓDIGO ANTT", "12345678"),
        ("PLACA DO VEÍCULO", "ABC1D23"),
        ("QUANTIDADE", "2"),
        ("ESPÉCIE", "Caixa"),
        ("NUMERAÇÃO", "A-1"),
        ("PESO BRUTO", "11,250"),
        ("PESO LÍQUIDO", "10,500"),
        ("VALOR TOTAL DOS SERVIÇOS", "300,00"),
        ("VALOR DO ISSQN", "15,00"),
        ("RESERVADO AO FISCO",),
    ):
        assert esperado in campos, esperado


def test_totais_do_ibs_cbs_e_is_logo_depois_do_calculo_do_imposto() -> None:
    """NT 2026.010 v1.10, item 4.1."""
    escrito = _escrito(ler_paginas(casos.pdf_do_caso("todos-os-quadros"))[0])
    titulos = [t for t in escrito if t in (*QUADROS, "TOTAL DO IBS/CBS/IS")]
    assert titulos[titulos.index("CÁLCULO DO IMPOSTO") + 1] == "TOTAL DO IBS/CBS/IS"


# --------------------------------------------------------------------------- letras e código de barras


@pytest.mark.parametrize("caso", ["todos-os-quadros", "maximos-do-xsd", "contingencia-epec"])
def test_corpos_minimos_do_item_3_7(caso) -> None:
    pagina = ler_paginas(casos.pdf_do_caso(caso))[0]
    rotulos = {r for grupo in QUADROS.values() for r in grupo} | {*TOPO, *CANHOTO, *ISSQN}
    rotulos |= {rotulo for rotulo, _ in TOTAIS_RTC} | {"PROTOCOLO DE AUTORIZAÇÃO DO EPEC"}
    colunas = {parte for rotulo, *_ in COLUNAS for parte in rotulo} | {"CSOSN"}
    alto_dos_itens = _achado(pagina, "DADOS DOS PRODUTOS").y
    fim_dos_itens = min(
        t.y for t in pagina.textos if t.texto in ("CÁLCULO DO ISSQN", "DADOS ADICIONAIS")
    )
    complementares = _achado(pagina, "INFORMAÇÕES COMPLEMENTARES").y
    canhoto = _achado(pagina, "SÉRIE").y - 1
    for texto in pagina.textos:
        assert texto.fonte in ("Times-Roman", "Times-Bold"), texto
        if texto.texto in (*QUADROS, "CÁLCULO DO ISSQN", "TOTAL DO IBS/CBS/IS"):
            assert texto.corpo >= 5 and texto.fonte == "Times-Bold" and texto.texto.isupper()
        elif texto.texto == "DANFE":
            assert texto.corpo >= 12 and texto.fonte == "Times-Bold"
        elif texto.texto in (
            "DOCUMENTO AUXILIAR",
            "DA NOTA FISCAL",
            "ELETRÔNICA",
        ) or texto.texto in ("0 - ENTRADA", "1 - SAÍDA"):
            assert texto.corpo >= 8
        elif re.match(r"(Nº|SÉRIE|FOLHA) |^[01]$|3525 0111", texto.texto):
            assert texto.corpo >= 10 and texto.fonte == "Times-Bold"
        elif texto.y < complementares or fim_dos_itens < texto.y < alto_dos_itens:
            assert texto.corpo >= (5 if texto.texto in colunas else 6)
        elif texto.texto in rotulos or texto.y > canhoto:
            assert texto.corpo >= 6
        elif texto.fonte == "Times-Bold":  # emitente: nome a partir de 12 pt, o resto a partir de 8
            assert texto.corpo >= 8
        else:
            assert texto.corpo >= 10, texto
    nome = _achado(pagina, "CASA RAMOS" if caso != "maximos-do-xsd" else "COMÉRCIO MWÃQ")
    assert nome.corpo >= 12 and nome.fonte == "Times-Bold"


@pytest.mark.parametrize("caso", casos.CASOS)
def test_codigo_de_barras_da_chave_em_toda_folha_na_medida_do_item_2(caso) -> None:
    chave = chave_do_xml(casos.CASOS[caso][0]())
    for pagina in ler_paginas(casos.pdf_do_caso(caso)):
        lidos = ler_codigos_de_barras(pagina)
        assert [c.texto for c in lidos][:1] == [chave]
        assert len(lidos) == (2 if caso in {"contingencia-fsda", "folha-no-limite"} else 1)
        for codigo in lidos:
            assert codigo.largura >= 60 and codigo.altura >= 8 and codigo.modulo >= 0.2
            assert (
                min(codigo.silencio_esquerda, codigo.silencio_direita) >= 10 * codigo.modulo - 0.001
            )
        # A chave escrita é a do código (item 3.1.1: onze blocos de quatro).
        assert " ".join(re.findall("....", chave)) in _escrito(pagina)


# --------------------------------------------------------------------------- folhas


def test_folhas_adicionais_repetem_o_topo_e_levam_todos_os_itens() -> None:
    """Itens 3.5 e 3.10.2."""
    paginas = ler_paginas(casos.pdf_do_caso("60-itens"))
    assert len(paginas) == 3
    primeira = paginas[0]
    alto = _achado(primeira, "IDENTIFICAÇÃO DO EMITENTE").y
    fim = _achado(primeira, "DESTINATÁRIO").y
    topo = [t for t in primeira.textos if fim < t.y <= alto + 1]
    for numero, pagina in enumerate(paginas, start=1):
        assert f"FOLHA {numero}/3" in _escrito(pagina)
        subiu = _achado(pagina, "IDENTIFICAÇÃO DO EMITENTE").y - alto
        repetidos = {(t.texto, round(t.x, 1), round(t.y, 1), t.corpo) for t in pagina.textos}
        for t in topo:
            if not t.texto.startswith("FOLHA"):
                assert (t.texto, round(t.x, 1), round(t.y + subiu, 1), t.corpo) in repetidos
        assert ("DATA DE RECEBIMENTO" in _escrito(pagina)) is (numero == 1)
    codigos = re.findall(r"\b00[0-6][0-9]\b", " ".join(_escrito_dos_itens(paginas)))
    assert codigos == [f"{n:04d}" for n in range(1, 61)]


def _escrito_dos_itens(paginas: list[Pagina]) -> list[str]:
    return [t.texto for p in paginas for t in p.textos if t.x < 8 * MM and t.corpo == 7]


@pytest.mark.parametrize("caso", casos.CASOS)
def test_toda_fila_de_campos_fecha_na_margem_direita(caso, monkeypatch) -> None:
    larguras = []
    original = Folha.fila

    def medir(self, y, fila):
        larguras.append(sum(campo.largura for campo in fila[0]))
        return original(self, y, fila)

    monkeypatch.setattr(Folha, "fila", medir)
    casos.pdf_do_caso(caso)
    # O canhoto termina no quadro "NF-e", de 40 mm.
    assert larguras.count(160) == 1 and set(larguras) == {160, 200}


def test_a_primeira_folha_guarda_espaco_para_os_produtos_no_pior_caso() -> None:
    for caso in casos.CASOS:
        primeira = ler_paginas(casos.pdf_do_caso(caso))[0]
        produtos = _achado(primeira, "DADOS DOS PRODUTOS").y
        assert produtos - _achado(primeira, "DADOS ADICIONAIS").y >= 22 * MM, caso


def test_linha_tracejada_entre_os_itens_de_margem_a_margem() -> None:
    """Item 3.1.7: destaque divisório entre os itens."""
    (pagina,) = ler_paginas(casos.pdf_do_caso("tres-itens"))
    itens = [_achado(pagina, codigo).y for codigo in ("0001", "0002", "0003")]
    for acima, abaixo in itertools.pairwise(itens):
        (divisoria,) = (r for r in pagina.linhas if abaixo < r.y < acima)
        assert divisoria.x == pytest.approx(5 * MM, abs=0.1)
        assert divisoria.direita == pytest.approx(205 * MM, abs=0.1)


def test_a_tabela_de_produtos_vai_ate_o_rodape_da_folha() -> None:
    for pagina in ler_paginas(casos.pdf_do_caso("60-itens"))[1:]:
        tabela = max(
            (r for r in pagina.retangulos if r.cor is None and r.largura > 199 * MM),
            key=lambda r: r.altura,
        )
        assert tabela.y == pytest.approx(5 * MM, abs=0.1)


def test_o_que_nao_cabe_no_campo_sai_inteiro_nas_informacoes_complementares() -> None:
    """Itens 3.1 e 3.1.8: nenhum valor é cortado sem sair inteiro em outro lugar."""
    xml = casos.CASOS["todos-os-quadros-e-maximos"][0]()
    paginas = ler_paginas(casos.pdf_do_caso("todos-os-quadros-e-maximos"))
    complementares = "".join(t.texto for p in paginas for t in p.textos if t.corpo == 7.5)
    escrito = _sem_espaco(_tudo(paginas[:1]) + complementares)
    dados = extrair_danfe_a4(xml)
    for valor in (
        dados.natureza,
        dados.emitente_nome,
        dados.emitente_endereco,
        dados.destinatario_nome,
        dados.destinatario_endereco,
        dados.destinatario_bairro,
        dados.destinatario_municipio,
        dados.transportador_nome,
        dados.transportador_endereco,
        dados.transportador_municipio,
        dados.veiculo_antt,
        dados.volumes[0].especie,
        dados.volumes[0].marca,
        dados.volumes[0].numeracao,
        dados.valor_total,
        *dados.duplicatas,
        *dados.informacoes_adicionais.split("\n"),
    ):
        assert valor and _sem_espaco(valor) in escrito, valor[:60]
    # Cada coluna dos itens, inteira, mesmo dividida entre duas folhas.
    colunas: dict[int, str] = {}
    for pagina in paginas:
        divisoes = sorted(
            {round(r.x) for r in pagina.linhas if r.largura == 0 and r.altura > 10 * MM}
        )
        for t in pagina.textos:
            if t.corpo == 6 and divisoes and t.y < _achado(pagina, "UNITÁRIO").y:
                coluna = sum(t.x >= x for x in divisoes)
                colunas[coluna] = colunas.get(coluna, "") + _sem_espaco(t.texto)
    for item in dados.itens:
        assert _sem_espaco(item.codigo) in colunas[0]
        assert _sem_espaco(item.descricao) in colunas[1]
        assert _sem_espaco(item.informacoes_adicionais) in colunas[1]
        assert item.quantidade in colunas[6] and item.valor_unitario in colunas[7]
        assert item.valor_total in colunas[8] and item.base_icms in colunas[9]
    assert "DADOS ADICIONAIS (continuação)" in _escrito(paginas[-1])


def test_item_curto_nao_se_divide_e_item_maior_que_a_folha_continua() -> None:
    curtos = [ItemNfe(codigo=f"C{n:03d}", descricao="linha " * 60) for n in range(40)]
    for pagina in ler_paginas(gerar_danfe_a4(DadosDanfeA4(itens=curtos)))[1:]:
        itens = [t for t in pagina.textos if re.fullmatch("C[0-9]{3}", t.texto)]
        primeira = min(
            (t for t in pagina.textos if t.texto.startswith("linha")), key=lambda t: -t.y
        )
        assert max(itens, key=lambda t: t.y).y == primeira.y
    longo = ItemNfe(codigo="C1", descricao=" ".join(f"p{n}" for n in range(6000)))
    paginas = ler_paginas(gerar_danfe_a4(DadosDanfeA4(itens=[longo])))
    assert len(paginas) > 2
    assert _tudo(paginas).split().count("p5999") == 1 and all(
        defeitos_de_desenho(p, margem=5) == [] for p in paginas
    )


def test_texto_longo_com_itens_continua_abaixo_deles_ou_em_folha_propria() -> None:
    itens = [ItemNfe(codigo=str(n), descricao="Produto") for n in range(60)]
    texto = " ".join(f"obs{n}" for n in range(700))
    paginas = ler_paginas(gerar_danfe_a4(DadosDanfeA4(itens=itens, informacoes_adicionais=texto)))
    escrito = _tudo(paginas).split()
    assert [p for p in escrito if p.startswith("obs")] == texto.split()
    assert {"DADOS DOS PRODUTOS / SERVIÇOS", "DADOS ADICIONAIS (continuação)"} <= set(
        _escrito(paginas[1])
    )


# --------------------------------------------------------------------------- conteúdo


def test_sem_cep_nao_sai_a_palavra_sozinha() -> None:
    (sem,) = ler_paginas(casos.pdf_do_caso("sem-cep"))
    assert "Ribeirao Preto/SP" in _escrito(sem)
    # Resta o rótulo do campo do destinatário, que o modelo exige.
    assert [t for t in _escrito(sem) if "CEP" in t] == ["CEP"]


def test_local_de_retirada_e_de_entrega_logo_depois_do_destinatario() -> None:
    """Itens 3.1.4 e 3.1.5: dois quadros com as três linhas do manual."""
    local = Local(
        "DEPOSITO", "11.222.333/0001-81", "123", "Rua A, 1", "Centro", "01001-000", "X", "SP"
    )
    (pagina,) = ler_paginas(gerar_danfe_a4(DadosDanfeA4(retirada=local, entrega=local)))
    escrito = _escrito(pagina)
    retirada = escrito.index("INFORMAÇÕES DO LOCAL DE RETIRADA")
    entrega = escrito.index("INFORMAÇÕES DO LOCAL DE ENTREGA")
    assert escrito.index("HORA DA SAÍDA") < retirada < entrega < escrito.index("FATURA / DUPLICATA")
    rotulos = (
        "NOME / RAZÃO SOCIAL",
        "DEPOSITO",
        "CNPJ / CPF",
        "INSCRIÇÃO ESTADUAL",
        "ENDEREÇO",
        "BAIRRO / DISTRITO",
        "CEP",
        "MUNICÍPIO",
        "UF",
        "FONE / FAX",
    )
    assert _em_ordem(escrito[retirada:entrega], rotulos) == []
    assert _em_ordem(escrito[entrega:], rotulos) == []


def test_locais_sem_espaco_na_folha_vao_para_as_informacoes_complementares() -> None:
    texto = _tudo(ler_paginas(casos.pdf_do_caso("todos-os-quadros")))
    assert (
        "INFORMAÇÕES DO LOCAL DE ENTREGA: OBRA DE ENTREGA EXEMPLO, CNPJ/CPF 11.222.333/0001-81, IE 000000000, "
        "Rodovia de Exemplo, KM 12, Distrito Industrial, CEP 75000-000, Anapolis/GO, fone (62) 0000-0000"
    ) in texto


def test_volumes_em_linhas_e_os_que_sobram_por_extenso() -> None:
    volumes = [Volume(quantidade=str(n), especie=f"CAIXA{n}") for n in range(1, 6)]
    (pagina,) = ler_paginas(gerar_danfe_a4(DadosDanfeA4(volumes=volumes)))
    assert _escrito(pagina).count("QUANTIDADE") == 3
    assert "DEMAIS VOLUMES: 4 CAIXA4; 5 CAIXA5" in _tudo([pagina])


def test_valor_tributavel_diferente_do_comercial_e_impresso() -> None:
    """Item 3.1.7."""
    dados = extrair_danfe_a4(casos.CASOS["todos-os-quadros"][0]())
    assert [i.tributavel for i in dados.itens] == ["Tributável: 250 KG x 4,00", "", ""]
    assert "Tributável: 250 KG x 4,00" in _tudo(ler_paginas(casos.pdf_do_caso("todos-os-quadros")))


@pytest.mark.parametrize(
    ("tag", "valor", "impresso"),
    [
        ("qCom", "1234.5000", "1.234,5"),
        ("qCom", "10.0000", "10"),
        ("qCom", "dez", "dez"),
        ("vUnCom", "1234.5678901200", "1.234,56789012"),
        ("vUnCom", "3.0000000000", "3,00"),
    ],
)
def test_quantidade_e_valor_unitario_no_formato_brasileiro(tag, valor, impresso) -> None:
    xml = com_campo(casos.simples(1), f"NFe/infNFe/det/prod/{tag}", valor)
    (item,) = extrair_danfe_a4(xml).itens
    assert (item.quantidade if tag == "qCom" else item.valor_unitario) == impresso


def _com_pagamento(**campos: str) -> bytes:
    def mudar(raiz) -> None:
        pagamento = _achar(raiz, "NFe", "infNFe", "pag", "detPag")
        for campo, valor in campos.items():
            _definir(pagamento, campo, valor)

    return casos.transformar(casos.simples(1), mudar)


@pytest.mark.parametrize(
    ("campos", "impresso"),
    [
        ({"tPag": "17", "indPag": "0", "vPag": "230.00"}, "PIX à vista 230,00"),
        ({"tPag": "15", "indPag": "1", "vPag": "230.00"}, "Boleto Bancário a prazo 230,00"),
        ({"tPag": "90", "vPag": "0.00", "indPag": ""}, "Sem Pagamento"),
        ({"tPag": "99", "xPag": "Permuta", "vPag": "1.00", "indPag": ""}, "Permuta 1,00"),
        ({"tPag": "88", "vPag": "1.00", "indPag": ""}, "88 1,00"),
    ],
)
def test_sem_cobranca_o_quadro_da_fatura_traz_o_pagamento(campos, impresso) -> None:
    """Item 3.1.6."""
    xml = _com_pagamento(**campos)
    assert extrair_danfe_a4(xml).pagamentos == [impresso]
    (pagina,) = ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    assert f"Pagamento: {impresso}" in _escrito(pagina)


def test_com_cobranca_o_pagamento_nao_se_repete() -> None:
    dados = extrair_danfe_a4(casos.CASOS["todos-os-quadros"][0]())
    assert dados.duplicatas and dados.pagamentos == []


def test_destinatario_do_exterior_sai_com_a_identificacao_estrangeira() -> None:
    def exterior(raiz) -> None:
        dest = _achar(raiz, "NFe", "infNFe", "dest")
        dest.remove(_achar(dest, "CNPJ"))
        _definir(dest, "idEstrangeiro", "PASSAPORTE-123")

    xml = casos.transformar(casos.simples(1), exterior)
    assert extrair_danfe_a4(xml).destinatario_documento == "PASSAPORTE-123"


def test_homologacao_leva_a_frase_no_quadro_que_o_manual_diz() -> None:
    """Item 3: "SEM VALOR FISCAL" no quadro "Informações Complementares", além da faixa do alto de cada folha."""
    (pagina,) = ler_paginas(casos.pdf_do_caso("homologacao"))
    frase = "EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO \u2013 SEM VALOR FISCAL"
    achados = [t for t in pagina.textos if t.texto.startswith(frase)]
    complementares = _achado(pagina, "INFORMAÇÕES COMPLEMENTARES")
    assert len(achados) == 2 and achados[1].y < complementares.y < achados[0].y


@pytest.mark.parametrize(
    ("caso", "rotulo", "consulta"),
    [
        ("contingencia-epec", "PROTOCOLO DE AUTORIZAÇÃO DO EPEC", "portal da NF-e"),
        ("contingencia-fsda", "DADOS DA NF-E", ""),
        ("contingencia-svc", "PROTOCOLO DE AUTORIZAÇÃO DE USO", "portal nacional da NF-e"),
    ],
)
def test_campos_1_e_2_de_cada_forma_de_emissao(caso, rotulo, consulta) -> None:
    """Item 3.9."""
    (pagina,) = ler_paginas(casos.pdf_do_caso(caso))
    texto = _tudo([pagina])
    assert rotulo in texto and "Emitida em contingência" in texto
    assert ("Consulta de autenticidade" in texto) is bool(consulta) and consulta in texto


def test_epec_sem_a_autorizacao_nao_mostra_protocolo_de_uso() -> None:
    with dados_de_contingencia(InfoContingencia(epec_protocolo="891", epec_data="01/01/2026")):
        dados = DadosDanfeA4(tipo_emissao="4", ambiente="1")
        texto = _tudo(ler_paginas(gerar_danfe_a4(dados)))
    assert "891 01/01/2026" in texto and "AUTORIZAÇÃO DE USO" not in texto


def test_o_que_falta_no_xml_vai_na_resposta_e_nada_e_suposto() -> None:
    with coletar() as avisados:
        (pagina,) = ler_paginas(gerar_danfe_a4(DadosDanfeA4(ausentes=["numero", "valor_total"])))
    escrito = _escrito(pagina)
    assert avisados == ["numero", "valor_total"]
    assert not any("Campos não encontrados" in t for t in escrito)
    assert not any("A VALIDAR" in t for t in escrito)


def test_logotipo_no_quadro_do_emitente_sem_cobrir_nada() -> None:
    """Item 3.1.3."""
    (com,) = ler_paginas(casos.pdf_do_caso("com-logo"))
    (sem,) = ler_paginas(casos.pdf_do_caso("tres-itens"))
    (imagem,) = com.imagens
    assert sem.imagens == [] and imagem.altura <= 22 * MM + 0.1
    quadro = min(
        (r for r in com.retangulos if r.cor is None and r.x <= imagem.x and r.y <= imagem.y),
        key=lambda r: (
            r.largura * r.altura
            if r.direita >= imagem.direita and r.topo >= imagem.topo
            else float("inf")
        ),
    )
    assert quadro.largura == pytest.approx(73 * MM, abs=0.1)
    # No meio da altura, descontado o rótulo do quadro.
    assert imagem.y + imagem.altura / 2 == pytest.approx(
        quadro.y + quadro.altura / 2 - 1 * MM, abs=0.2
    )
    # Sem o logotipo a área é do emitente: o nome fica mais à esquerda e ocupa menos linhas.
    assert caixa_do_texto(_achado(sem, "CASA RAMOS"))[0] < imagem.direita
    assert _sem_espaco(casos.NOME) in _sem_espaco(_tudo([com]))


def test_a_saida_em_paisagem_nao_existe_mais() -> None:
    for caso in casos.CASOS:
        assert all(p.altura > p.largura for p in ler_paginas(casos.pdf_do_caso(caso)))


def test_os_casos_maximos_tem_o_tamanho_do_leiaute() -> None:
    raiz = etree.fromstring(casos.CASOS["maximos-do-xsd"][0]())
    maior = {len(no.text or "") for no in raiz.iter() if etree.QName(no).localname == "xNome"}
    assert maior == {60}


# --------------------------------------------------------------------------- o que não pode sumir


@pytest.mark.parametrize("com_logo", [False, True])
def test_endereco_longo_do_emitente_nao_tira_a_uf_nem_o_cep_do_quadro(com_logo) -> None:
    xml = casos.CASOS["endereco-longo"][0]()
    logo = casos.logo_de_exemplo() if com_logo else None
    pagina = ler_paginas(base.gerar("nfe", xml, formato="danfe", logo=logo))[0]
    quadro = _achado(pagina, "IDENTIFICAÇÃO DO EMITENTE")
    seguinte = _achado(pagina, "INSCRIÇÃO ESTADUAL")
    no_quadro = " ".join(
        t.texto
        for t in pagina.textos
        if t.x < pagina.largura * 0.38 and seguinte.y < t.y < quadro.y
    )
    assert "SP CEP 01001-000" in no_quadro, no_quadro
    # O município inteiro continua na folha.
    assert _sem_espaco(casos.PALAVRAS_LARGAS) in _sem_espaco(_tudo([pagina]))


def test_placa_do_reboque_e_pais_do_exterior_saem_nas_informacoes_complementares() -> None:
    escrito = _tudo(ler_paginas(casos.pdf_do_caso("reboque-e-exterior")))
    assert "Reboque: REB1A23/MG, REB4B56." in escrito
    assert "País do destinatário: Estados Unidos." in escrito
    domestico = _tudo(ler_paginas(base.gerar("nfe", nfe_danfe(), formato="danfe")))
    assert "Reboque" not in domestico and "País do destinatário" not in domestico


def test_exterior_sem_o_nome_do_pais_sai_o_codigo() -> None:
    xml = com_campo(nfe_danfe(), "NFe/infNFe/dest/enderDest/cPais", "2496")
    xml = xml.replace(b"xPais>", b"xOutro>")
    assert "País do destinatário: 2496." in _tudo(
        ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    )
