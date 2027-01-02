"""DACE pelo modelo (Manual DC-e, Anexo II §2.5): cada campo pelo rótulo, na ordem do manual, em toda folha.

O valor é conferido dentro da célula em que o rótulo está, não no texto solto da folha.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.danfe import gerar
from app.danfe.dce import extrair_dace, gerar_dace
from app.danfe.marca_dagua import SituacaoImpressa
from app.dce import autorizacao, gerador, xsd
from lxml import etree

from tests import dce_comum as c
from tests.impressos_comum import (
    MM,
    Pagina,
    Retangulo,
    certificado,
    defeitos_de_desenho,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
    marcas_encobertas,
)
from tests.test_dace import _xml

REMETENTE = "IDENTIFICAÇÃO DO REMETENTE (USUÁRIO EMITENTE)"
BENS = "IDENTIFICAÇÃO DOS BENS OU MERCADORIAS"


def _documento(itens: int = 2, **extra: Any) -> dict[str, Any]:
    documento = c.documento()
    documento["emit"]["enderEmit"]["xCpl"] = "BLOCO A"
    documento["det"] = [
        c.item(
            prod={
                "xProd": f"BEM NUMERO {n}",
                "NCM": "49",
                "qCom_dec": str(n),
                "vUnCom_dec": "10.00",
                "vProd_cents": n * 1000,
            }
        )
        for n in range(1, itens + 1)
    ]
    documento["total"] = {"vDC_cents": sum(range(1, itens + 1)) * 1000}
    documento["infAdic"] = {"infCpl": "COMPLEMENTO DO PEDIDO"}
    documento.update(extra)
    return documento


def _com_recado_ao_fisco(xml: bytes, recado: str) -> bytes:
    """O pedido não tem `infAdFisco` (é do Fisco): o teste o põe no XML, antes do `infCpl`, e confere o XSD."""
    raiz = etree.fromstring(xml)
    complemento = raiz.find(f".//{{{c.NS}}}infCpl")
    elemento = etree.Element(f"{{{c.NS}}}infAdFisco")
    elemento.text = recado
    complemento.addprevious(elemento)
    xsd.validar(raiz, "dce_v1.00.xsd")
    return etree.tostring(raiz)


def _proc(
    ambiente: str = "1", *, itens: int = 2, recado: str = "RECADO AO FISCO", **extra: Any
) -> bytes:
    chave, xml = _xml(certificado(), ambiente=ambiente, documento=_documento(itens, **extra))
    xml = _com_recado_ao_fisco(xml, recado)
    retorno = etree.fromstring(c.ret_dce(chave, tp_amb=ambiente))
    return autorizacao.montar_proc(xml, etree.tostring(retorno.find(f".//{{{c.NS}}}protDCe")))


def _dentro(pagina: Pagina, caixa: Retangulo) -> list[str]:
    return [
        t.texto
        for t in pagina.textos
        if abs(t.seno) < 0.001
        and caixa.x - 0.5 <= t.x <= caixa.direita
        and caixa.y <= t.y <= caixa.topo
    ]


def _celulas(pagina: Pagina) -> list[tuple[Retangulo, list[str]]]:
    """Cada quadro traçado e o que está escrito dentro dele, de cima para baixo e da esquerda para a direita."""
    traçados = [r for r in pagina.retangulos if r.cor is None]
    ordem = sorted(traçados, key=lambda r: (-r.topo, r.x))
    return [(r, _dentro(pagina, r)) for r in ordem]


def _campo(pagina: Pagina, rotulo: str) -> str:
    (achado,) = [textos for _, textos in _celulas(pagina) if textos[:1] == [rotulo]]
    return " ".join(achado[1:])


def _linhas(pagina: Pagina) -> list[tuple[str, ...]]:
    """As células de mesma altura, encostadas lado a lado, como uma linha de tabela."""
    linhas: list[list[str]] = []
    topo, direita = None, 0.0
    celulas = sorted(_celulas(pagina), key=lambda c: (-round(c[0].topo, 1), c[0].x))
    for caixa, textos in celulas:
        if round(caixa.topo, 1) != topo or caixa.x > direita + 1:
            linhas.append([])
        linhas[-1].append(" ".join(textos))
        topo, direita = round(caixa.topo, 1), caixa.x + caixa.largura
    return [tuple(linha) for linha in linhas]


def _conferir_folhas(pdf: bytes) -> list[Pagina]:
    paginas = ler_paginas(pdf)
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=6) == []
    return paginas


def test_cada_campo_do_modelo_sai_no_seu_quadro() -> None:
    xml = _proc()
    (pagina,) = _conferir_folhas(gerar("dce", xml, formato="dace"))
    dados = extrair_dace(xml)
    assert _campo(pagina, "DATA DE EMISSÃO") == "15-12-2026 10:00:00"
    assert _campo(pagina, "MODALIDADE DO TRANSPORTE") == "0-Transporte pelos correios"
    assert _campo(pagina, "PROTOCOLO DE AUTORIZAÇÃO") == c.PROTOCOLO
    assert _campo(pagina, "CNPJ/CPF REMETENTE") == "111.***.***-35"
    assert _campo(pagina, "NOME REMETENTE") == c.NOME_REMETENTE
    assert _campo(pagina, "CIDADE-UF REMETENTE") == "Curitiba-PR"
    assert _campo(pagina, "ENDEREÇO REMETENTE") == (
        f"{c.RUA_REMETENTE}, 10, BLOCO A, CENTRO, Curitiba-PR, 80010-000"
    )
    assert _campo(pagina, "CNPJ/CPF DESTINATÁRIO") == "529.***.***-25"
    assert _campo(pagina, "NOME DESTINATÁRIO") == c.NOME_DESTINATARIO
    assert _campo(pagina, "CIDADE-UF DESTINATÁRIO") == "Porto Alegre-RS"
    assert _campo(pagina, "ENDEREÇO DESTINATÁRIO") == (
        "AVENIDA SINTETICA, 200, CENTRO, Porto Alegre-RS, 90020-000"
    )
    assert _campo(pagina, "CNPJ FISCO/ MARKET/ TRANSP") == "11.222.333/0001-81"
    assert _campo(pagina, "NOME FISCO/ MARKETPLACE/ TRANSPORTADORA") == "MARKETPLACE TESTE LTDA"
    assert _campo(pagina, "INFORMAÇÕES COMPLEMENTARES") == "COMPLEMENTO DO PEDIDO"
    assert _campo(pagina, "INFORMAÇÕES ADICIONAIS DO FISCO") == "RECADO AO FISCO"
    linhas = _linhas(pagina)
    assert ("ITEM", "DESCRIÇÃO", "QUANTIDADE", "VALOR") in linhas
    assert ("1", "BEM NUMERO 1", "1", "R$ 10,00") in linhas
    assert ("2", "BEM NUMERO 2", "2", "R$ 20,00") in linhas
    assert ("VALOR TOTAL", "R$ 30,00") in linhas
    texto = " ".join(t.texto for t in pagina.textos)
    for observacao in (gerador.X_OBS1, gerador.X_OBS2):
        for palavra in observacao.split():
            assert palavra in texto
    assert "Nº 000.001.234" in texto and "SÉRIE 3" in texto and "FOLHA 01/01" in texto
    assert c.CPF_REMETENTE not in texto and "open_notas" not in texto
    assert dados.chave in texto.replace(" ", "")


def test_quadros_na_ordem_do_manual() -> None:
    (pagina,) = ler_paginas(gerar("dce", _proc(), formato="dace"))
    textos = [t.texto for t in pagina.textos]
    ordem = [
        "DACE",
        "DATA DE EMISSÃO",
        "PROTOCOLO DE AUTORIZAÇÃO",
        REMETENTE,
        "IDENTIFICAÇÃO DO DESTINATÁRIO",
        "IDENTIFICAÇÃO DO FISCO, MARKETPLACE ou TRANSPORTADORA",
        BENS,
        "VALOR TOTAL",
        "DADOS ADICIONAIS",
        "QR-CODE",
        "OBSERVAÇÕES",
    ]
    assert [textos.index(t) for t in ordem] == sorted(textos.index(t) for t in ordem)


def test_codigo_de_barras_e_qr_code_sao_os_do_xml(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.danfe import dace_desenho

    lidos: list[str] = []
    original = dace_desenho.qr_para_imagem
    monkeypatch.setattr(dace_desenho, "qr_para_imagem", lambda s: lidos.append(s) or original(s))
    xml = _proc()
    (pagina,) = ler_paginas(gerar("dce", xml, formato="dace"))
    (codigo,) = ler_codigos_de_barras(pagina)
    assert codigo.texto == extrair_dace(xml).chave
    (qr,) = pagina.imagens
    assert qr.largura >= 22 * MM
    assert set(lidos) == {extrair_dace(xml).qr_code}


def test_muitos_itens_repetem_identificacao_e_colunas() -> None:
    paginas = _conferir_folhas(gerar("dce", _proc(itens=60), formato="dace"))
    assert len(paginas) >= 2
    achados: list[str] = []
    for numero, pagina in enumerate(paginas, start=1):
        texto = [t.texto for t in pagina.textos]
        assert f"FOLHA {numero:02d}/{len(paginas):02d}" in texto
        assert "DACE" in texto and "NOME REMETENTE" in texto
        assert len(ler_codigos_de_barras(pagina)) == 1
        itens = [linha for linha in _linhas(pagina) if linha[1:2] and linha[1].startswith("BEM ")]
        # Nenhum quadro fica só com o título: os bens só aparecem na folha que tem item ou o total.
        assert (BENS in texto) == bool(itens or "VALOR TOTAL" in texto)
        if itens:
            assert ("ITEM", "DESCRIÇÃO", "QUANTIDADE", "VALOR") in _linhas(pagina)
        achados += [linha[1] for linha in itens]
    assert achados == [f"BEM NUMERO {n}" for n in range(1, 61)]


def test_textos_no_maximo_do_leiaute_saem_inteiros() -> None:
    xml = _proc(
        recado=("FISCAL " * 153).strip(), infAdic={"infCpl": ("COMPLEMENTO " * 416).strip()}
    )
    paginas = _conferir_folhas(gerar("dce", xml, formato="dace"))
    textos = " ".join(t.texto for p in paginas for t in p.textos)
    assert textos.split().count("COMPLEMENTO") == 416 and textos.split().count("FISCAL") == 153


def test_palavra_sem_espaco_e_marcacao_nao_quebram() -> None:
    documento = _documento()
    documento["emit"]["xNome"] = "W" * 60
    documento["det"][0]["prod"]["xProd"] = "<b>" + "M" * 110 + " & fim"
    _, xml = _xml(certificado(), documento=documento)
    paginas = _conferir_folhas(gerar("dce", xml, formato="dace"))
    junto = "".join(t.texto for p in paginas for t in p.textos)
    assert "<b>" in junto and "& fim" in junto and junto.count("M") >= 110


@pytest.mark.parametrize("formato", ["dace", "dace_resumida"])
def test_faixa_so_na_simulacao_e_situacao_na_cancelada(formato: str) -> None:
    xml = _proc("2", itens=60)
    for pagina in ler_paginas(gerar("dce", xml, formato=formato, simulacao=True)):
        assert [m.texto for m in marcas(pagina)] == ["SEM VALOR FISCAL"]
        assert marcas_encobertas(pagina) == []
        textos = " ".join(t.texto for t in pagina.textos)
        assert "HOMOLOGAÇÃO" not in textos
    for pagina in ler_paginas(gerar("dce", xml, formato=formato)):
        assert marcas(pagina) == []
    producao = _proc("1")
    for pagina in ler_paginas(gerar("dce", producao, formato=formato)):
        assert marcas(pagina) == []
    for pagina in ler_paginas(
        gerar("dce", producao, formato=formato, situacao=SituacaoImpressa.CANCELADA)
    ):
        assert marcas(pagina) and marcas_encobertas(pagina) == []


def test_homologacao_no_quadro_de_informacoes_complementares() -> None:
    (pagina,) = _conferir_folhas(gerar("dce", _proc("2"), formato="dace"))
    assert _campo(pagina, "INFORMAÇÕES COMPLEMENTARES") == (
        "EMITIDA EM HOMOLOGAÇÃO COMPLEMENTO DO PEDIDO"
    )


def test_contingencia_no_protocolo_e_sem_protocolo_fica_vazio() -> None:
    _, offline = _xml(certificado(), tp_emis="2", documento=_documento())
    (pagina,) = _conferir_folhas(gerar("dce", offline, formato="dace"))
    assert _campo(pagina, "PROTOCOLO DE AUTORIZAÇÃO") == "EMITIDA EM CONTINGÊNCIA"
    _, assinada = _xml(certificado(), documento=_documento())
    (pagina,) = _conferir_folhas(gerar("dce", assinada, formato="dace"))
    assert _campo(pagina, "PROTOCOLO DE AUTORIZAÇÃO") == ""
    texto = " ".join(t.texto for t in pagina.textos)
    assert "SEM VALOR FISCAL" in texto and "no XML" not in texto


def test_emissao_propria_deixa_o_quadro_do_modelo_em_branco() -> None:
    documento = _documento()
    documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ}
    _, xml = _xml(certificado(), emissor={"tipo": "emissao_propria"}, documento=documento)
    (pagina,) = _conferir_folhas(gerar("dce", xml, formato="dace"))
    assert _campo(pagina, "CNPJ FISCO/ MARKET/ TRANSP") == ""
    assert _campo(pagina, "NOME FISCO/ MARKETPLACE/ TRANSPORTADORA") == ""


def test_resumida_segue_o_desenho_do_manual() -> None:
    xml = _proc()
    (pagina,) = _conferir_folhas(gerar("dce", xml, formato="dace_resumida"))
    textos = [t.texto for t in pagina.textos]
    chave = extrair_dace(xml).chave
    esperado = [
        "DACE RESUMIDA - DECLARAÇÃO AUXILIAR DE CONTEÚDO ELETRÔNICA",
        "Nº 000.001.234 SÉRIE 3",
        "DATA DE EMISSÃO: 15-12-2026 10:00:00",
        f"PROTOCOLO DE AUTORIZAÇÃO: {c.PROTOCOLO}",
        "MODALIDADE DO TRANSPORTE: 0-Transporte pelos correios",
        "CNPJ/CPF REMETENTE (USUÁRIO EMITENTE): 111.***.***-35",
        f"NOME REMETENTE: {c.NOME_REMETENTE}",
        "CIDADE-UF REMETENTE: Curitiba-PR",
        f"ENDEREÇO REMETENTE: {c.RUA_REMETENTE}, 10, BLOCO A, CENTRO, Curitiba-PR, 80010-000",
        "CNPJ/CPF DESTINATÁRIO: 529.***.***-25",
        f"NOME DESTINATÁRIO: {c.NOME_DESTINATARIO}",
        "CIDADE-UF DESTINATÁRIO: Porto Alegre-RS",
        "ENDEREÇO DESTINATÁRIO: AVENIDA SINTETICA, 200, CENTRO, Porto Alegre-RS, 90020-000",
        "CNPJ FISCO/ MARKETPLACE/ TRANSPORTADOR: 11.222.333/0001-81",
        "NOME FISCO/ MARKETPLACE/ TRANSPORTADOR: MARKETPLACE TESTE LTDA",
    ]
    assert " ".join(textos).startswith(" ".join(esperado))
    assert textos[-2] == "Chave de Acesso DC-e" and textos[-1].replace(" ", "") == chave
    assert not ler_codigos_de_barras(pagina) and len(pagina.imagens) == 1
    assert "BEM NUMERO 1" not in " ".join(textos)


def test_sem_qr_code_as_observacoes_ocupam_a_linha() -> None:
    from app.danfe.dce import DadosDace

    dados = DadosDace(chave="4" * 44, numero="1", serie="1", observacoes=["OBSERVACAO"])
    for resumida in (False, True):
        (pagina,) = _conferir_folhas(gerar_dace(dados, resumida=resumida))
        assert not pagina.imagens
        assert "QR-CODE" not in [t.texto for t in pagina.textos]


@pytest.mark.parametrize("itens", [14, 18, 22])
def test_observacoes_e_qr_code_passam_inteiros_de_folha(itens: int) -> None:
    paginas = _conferir_folhas(gerar("dce", _proc(itens=itens), formato="dace"))
    com_obs = [p for p in paginas if "OBSERVAÇÕES" in [t.texto for t in p.textos]]
    assert len(com_obs) == 1 and len(com_obs[0].imagens) == 1


def test_sem_chave_no_xml_nao_desenha_codigo_de_barras() -> None:
    from app.danfe.dce import DadosDace

    (pagina,) = _conferir_folhas(gerar_dace(DadosDace(numero="1", serie="1")))
    assert ler_codigos_de_barras(pagina) == []
