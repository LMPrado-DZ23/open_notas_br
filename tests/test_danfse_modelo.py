"""O DANFSe no modelo do Anexo I da NT 008 v1.03.01: uma página, blocos na ordem, QR code, ambientes e rotas."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfse import render
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from app.danfse.service import gerar_do_xml
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from sqlalchemy import select, update

from tests.impressos_comum import defeitos_de_desenho, ler_paginas, marcas
from tests.test_contrato_v2_nfse import autorizada, ler, pronto, sefin, tenant
from tests.test_integracoes import cabecalho

__all__ = ["pronto", "sefin", "tenant"]

XML = Path("tests/fixtures/danfse_oracle.xml").read_text(encoding="utf-8")
CHAVE = re.search(r'Id="NFS(\d+)"', XML)[1]  # type: ignore[index]
FAIXA = "SEM VALOR FISCAL"
AVISO = "NFS-e SEM VALIDADE JURÍDICA"
#: Margem de 0,15 a 0,20 cm em cada lado (NT 008, 2.2.2).
MARGEM_MM = 1.5

BLOCOS = (
    "DANFSe v2.1",
    "CHAVE DE ACESSO DA NFS-e",
    "NÚMERO DA NFS-e",
    "PRESTADOR / FORNECEDOR",
    "TOMADOR / ADQUIRENTE",
    "DESTINATÁRIO DA OPERAÇÃO",
    "INTERMEDIÁRIO DA OPERAÇÃO",
    "SERVIÇO PRESTADO",
    "TRIBUTAÇÃO MUNICIPAL (ISSQN)",
    "TRIBUTAÇÃO FEDERAL (EXCETO CBS)",
    "TRIBUTAÇÃO IBS / CBS",
    "SIMPLES NACIONAL",
    "VALOR TOTAL DA NFS-e",
    "INFORMAÇÕES COMPLEMENTARES",
)


def _longos() -> str:
    """Todo texto livre muito maior que a célula."""
    xml = XML
    for tag in (
        "xNome",
        "xLgr",
        "xBairro",
        "email",
        "xDescServ",
        "xInfComp",
        "xTribNac",
        "xOutInf",
    ):
        xml = re.sub(rf"<{tag}>[^<]+</{tag}>", f"<{tag}>{'PALAVRA LONGA ' * 200}</{tag}>", xml)
    return xml


def _minimo() -> str:
    xml = re.sub(r"<(dest|interm|toma|IBSCBS)>.*?</\1>", "", XML, flags=re.S)
    return xml.replace("<tribISSQN>1</tribISSQN>", "<tribISSQN>4</tribISSQN>")


def _simples() -> str:
    """Os campos do Simples Nacional nos caminhos do Anexo I da NT 008 (2.4.5)."""
    xml = XML.replace("</cServ>", "<cAtvSN>060101001</cAtvSN></cServ>")
    xml = xml.replace("</regTrib>", "<regApIBSCBSSN>1</regApIBSCBSSN></regTrib>")
    grupo = "<gTribSN><pIBSSN>0.10</pIBSSN><vIBSSN>0.11</vIBSSN><pCBSSN>0.90</pCBSSN><vCBSSN>0.99</vCBSSN></gTribSN>"
    xml = xml.replace("</totCIBS>", f"{grupo}</totCIBS>")
    return re.sub(
        r"(<infNFSe[^>]*>.*?<IBSCBS>.*?<valores>)",
        r"\g<1><vReceitaBrutaSN>123456.78</vReceitaBrutaSN>",
        xml,
        count=1,
        flags=re.S,
    )


CASOS = {"oraculo": lambda: XML, "longos": _longos, "minimo": _minimo, "simples": _simples}


def _texto(pdf: bytes) -> str:
    return " ".join(t.texto for p in ler_paginas(pdf) for t in p.textos)


def _faixas(pdf: bytes) -> list[str]:
    return [m.texto for p in ler_paginas(pdf) for m in marcas(p)]


# --------------------------------------------------------------------------- o desenho


@pytest.mark.parametrize("caso", CASOS)
def test_uma_pagina_sem_nada_sobreposto_cortado_ou_fora_da_margem(caso) -> None:
    paginas = ler_paginas(gerar_danfse(parse_danfse(CASOS[caso]())))
    assert len(paginas) == 1
    assert defeitos_de_desenho(paginas[0], margem=MARGEM_MM) == []


def test_blocos_na_ordem_do_anexo_i() -> None:
    texto = _texto(gerar_danfse(parse_danfse(XML)))
    posicoes = [texto.find(bloco) for bloco in BLOCOS]
    assert -1 not in posicoes, dict(zip(BLOCOS, posicoes, strict=True))
    assert posicoes == sorted(posicoes)


def test_qr_code_com_o_endereco_da_consulta_e_a_chave(monkeypatch) -> None:
    desenhados: list[str] = []
    original = render._qr_code

    def espiao(pdf, conteudo, x, y):
        desenhados.append(conteudo)
        original(pdf, conteudo, x, y)

    monkeypatch.setattr(render, "_qr_code", espiao)
    gerar_danfse(parse_danfse(XML))
    assert desenhados == [f"https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave={CHAVE}"]


def test_campos_do_simples_nacional() -> None:
    texto = _texto(gerar_danfse(parse_danfse(_simples())))
    for esperado in (
        "Código da Atividade do Simples Nacional",
        "060101001",
        "R$ 123.456,78",
        "0,10%",
        "R$ 0,11",
        "R$ 0,99",
    ):
        assert esperado in texto, esperado


def test_nao_optante_nao_leva_o_bloco_do_simples() -> None:
    """NT 008, 2.3.3."""
    xml = XML.replace("<opSimpNac>3</opSimpNac>", "<opSimpNac>1</opSimpNac>")
    assert xml != XML
    assert "SIMPLES NACIONAL" not in _texto(gerar_danfse(parse_danfse(xml)))


def test_item_99_nao_leva_o_municipio_no_cabecalho() -> None:
    xml = XML.replace("<cTribNac>060101</cTribNac>", "<cTribNac>990101</cTribNac>")
    assert xml != XML
    assert "Município: São Paulo" not in _texto(gerar_danfse(parse_danfse(xml)))


def test_linhas_opcionais_vazias_saem_fora() -> None:
    """NT 008, nota 6."""
    xml = XML
    for tag in ("regEspTrib", "tpSusp", "nProcesso", "tpImunidade"):
        xml = re.sub(rf"<{tag}>[^<]*</{tag}>", "", xml)
    texto = _texto(gerar_danfse(parse_danfse(xml)))
    assert "Regime Especial de Tributação" not in texto
    assert "Benefício Municipal" in texto


# --------------------------------------------------------------------------- ambientes


def _ambiente(tp: str) -> str:
    return XML.replace("<tpAmb>2</tpAmb>", f"<tpAmb>{tp}</tpAmb>")


@pytest.mark.parametrize(
    ("tp", "simulacao", "faixa", "aviso"),
    [("2", True, True, False), ("2", False, False, True), ("1", False, False, False)],
    ids=["simulacao", "homologacao", "producao"],
)
def test_faixa_so_na_simulacao_e_aviso_so_na_homologacao(tp, simulacao, faixa, aviso) -> None:
    pdf = gerar_do_xml(_ambiente(tp), simulacao=simulacao)
    assert (FAIXA in _faixas(pdf)) is faixa
    assert (AVISO in _texto(pdf)) is aviso


def test_xml_do_cliente_nao_vira_simulacao() -> None:
    """O sinal vem do registro: um XML que se diz do simulador não tira o aviso de homologação nem ganha a faixa."""
    xml = XML.replace("<verAplic>", "<verAplic>open_notas_br-simulador ", 1)
    assert xml != XML
    pdf = gerar_do_xml(xml)
    assert FAIXA not in _faixas(pdf) and AVISO in _texto(pdf)


def test_cancelada_continua_marcada_na_simulacao() -> None:
    pdf = gerar_do_xml(XML, simulacao=True, situacao=SituacaoImpressa.CANCELADA)
    assert set(_faixas(pdf)) >= {FAIXA, "CANCELADA"}


# --------------------------------------------------------------------------- rotas


async def _passar_para_producao(sessao_db) -> None:
    """O `/v2` ainda não transmite em produção: o registro e o XML autorizados passam a ser os de produção."""
    documento = await sessao_db.scalar(select(FiscalDocument))
    documento.xml_autorizado = documento.xml_autorizado.replace(
        "<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>"
    )
    assert "<tpAmb>1</tpAmb>" in documento.xml_autorizado
    await sessao_db.execute(update(DocumentoV2).values(ambiente="producao"))
    await sessao_db.commit()


async def _pdfs(cliente, quem, ref: str) -> dict[str, bytes]:
    """O impresso pelas três rotas que o geram a partir do registro."""
    listagem = await cliente.get("/v1/emissoes", headers=cabecalho(quem))
    assert listagem.status_code == 200, listagem.text
    emissao = listagem.json()[0]["invoice_id"]
    respostas = {
        "v2": await ler(cliente, quem, f"{ref}/pdf"),
        "v1-danfse": await cliente.get(f"/v1/emissoes/{emissao}/danfse", headers=cabecalho(quem)),
        "v1-representacao": await cliente.get(
            f"/v1/emissoes/{emissao}/representacao?formato=danfse", headers=cabecalho(quem)
        ),
    }
    for rota, resposta in respostas.items():
        assert resposta.status_code == 200, (rota, resposta.text)
    return {rota: resposta.content for rota, resposta in respostas.items()}


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
async def test_rotas_marcam_pelo_ambiente_do_registro(
    cliente, pronto, sefin, app_teste, sessao_db, ambiente
) -> None:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test",
        nfse_adapter="mock",
        simulacao_fiscal_habilitada=True,
    )
    emitido = "homologacao" if ambiente == "producao" else ambiente
    documento = await autorizada(cliente, pronto, ambiente=emitido)
    if ambiente == "producao":
        await _passar_para_producao(sessao_db)

    for rota, pdf in (await _pdfs(cliente, pronto, documento["referencia"])).items():
        assert (FAIXA in _faixas(pdf)) is (ambiente == "simulacao"), rota
        assert (AVISO in _texto(pdf)) is (ambiente == "homologacao"), rota


async def test_upload_de_xml_segue_o_tp_amb(cliente, tenant) -> None:
    """Sem registro não há simulação: o XML enviado pelo cliente sai como homologação ou produção, pelo `tpAmb`."""
    for tp, aviso in (("2", True), ("1", False)):
        resposta: Any = await cliente.post(
            "/v1/representacoes?formato=danfse",
            headers=cabecalho(tenant),
            files={"arquivo": ("nfse.xml", _ambiente(tp).encode(), "application/xml")},
        )
        assert resposta.status_code == 200, resposta.text
        assert FAIXA not in _faixas(resposta.content)
        assert (AVISO in _texto(resposta.content)) is aviso


def test_texto_enorme_do_xml_nao_prende_o_gerador() -> None:
    """O XML enviado pode ter megabytes num campo: o corte é linear, não medido letra por letra sobre o campo inteiro."""
    enorme = "x" * 2_000_000
    xml = XML.replace("CLIENTE EXEMPLO DA SILVA", enorme).replace(
        "Corte de cabelo masculino", enorme
    )
    xml = xml.replace("Atendimento agendado pelo aplicativo.", enorme)
    inicio = time.perf_counter()
    paginas = ler_paginas(gerar_danfse(parse_danfse(xml)))
    assert time.perf_counter() - inicio < 20
    assert len(paginas) == 1 and defeitos_de_desenho(paginas[0], margem=MARGEM_MM) == []
