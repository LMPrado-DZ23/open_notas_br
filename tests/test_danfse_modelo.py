"""O DANFSe no modelo do Anexo I da NT 008 v1.03.01: uma página, blocos na ordem, QR code, ambientes e rotas."""

from __future__ import annotations

import hashlib
import re
import time
from io import BytesIO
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
from app.db.models.invoice import FiscalDocument, Invoice
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from sqlalchemy import select, update

from tests.consumidor_comum import CORPO_NFSE, preparar_emissao_nfse
from tests.impressos_comum import MM, defeitos_de_desenho, ler_paginas, marcas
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


# --------------------------------------------------- informações complementares (NT 008, 2.1.13 e 2.4.5)

#: Todos os campos complementares menos o `xInfComp`, que é o único que a NT deixa abreviar.
DEMAIS = [
    f"NFS-e Subst.: {'5' * 50}",
    f"Doc. Ref.: {'DOCREF-' + 'D' * 248}",
    "Inf. Obra - Cód. Obra: OBRA-0000000000000000000000001",
    "Inf. Obra - CIB: CIB00001",
    "Inf. Obra - CEP: 74000000",
    "Inf. Imóvel - CIB: CIB00002",
    f"Insc. Imob.: {'9' * 30}",
    "Cod. Evt.: EVENTO-0000000000000001",
    f"Doc. Tec.: {'T' * 40}",
    f"Núm. Ped.: {'P' * 60}",
    "Item Ped.: " + ", ".join(f"ITEM{n:02d}-{'I' * 40}" for n in range(1, 11)),
    f"Inf. A. T. Mun.: {'MUNICIPIO ' * 40}FIM-DA-ADMINISTRACAO",
]


def _bloco_complementar(pdf: bytes) -> str:
    """O texto abaixo do título "INFORMAÇÕES COMPLEMENTARES", sem espaços."""
    (pagina,) = ler_paginas(pdf)
    textos = [t for t in pagina.textos if abs(t.seno) < 0.001]
    (titulo,) = [t for t in textos if t.texto == "INFORMAÇÕES COMPLEMENTARES"]
    return "".join("".join(t.texto.split()) for t in textos if t.y < titulo.y)


def test_so_o_xinfcomp_e_abreviado_e_os_demais_saem_inteiros() -> None:
    dados = parse_danfse(XML)
    dados.descricao_servico = "DESCRICAO LONGA " * 90
    dados.informacoes_complementares = [f"Inf. Cont.: {'CONTRIBUINTE ' * 160}", *DEMAIS]
    pdf = gerar_danfse(dados)
    bloco = _bloco_complementar(pdf)
    for campo in DEMAIS:
        assert "".join(campo.split()) in bloco, campo[:30]
    assert re.search(r"Inf\.Cont\.:(CONTRIBUINTE)+[A-Z]*\.\.\.\|NFS-eSubst\.:", bloco)
    assert "TotaisAproximadosdosTributos" in bloco
    (pagina,) = ler_paginas(pdf)
    assert defeitos_de_desenho(pagina, margem=MARGEM_MM) == []


def test_o_que_nao_cabe_numa_folha_e_avisado_e_nao_some_em_silencio() -> None:
    """99 itens de pedido de 60 letras não cabem na única folha: os que faltam são anunciados."""
    dados = parse_danfse(XML)
    itens = ", ".join(f"ITEM{n:02d}-{'W' * 50}" for n in range(1, 100))
    dados.informacoes_complementares = ["Inf. Cont.: texto", f"Item Ped.: {itens}"]
    pdf = gerar_danfse(dados)
    bloco = _bloco_complementar(pdf)
    assert "ITEM99-" not in bloco
    assert "".join(render.AVISO_DE_CORTE.split()) in bloco
    assert "TotaisAproximadosdosTributos" in bloco
    (pagina,) = ler_paginas(pdf)
    assert defeitos_de_desenho(pagina, margem=MARGEM_MM) == []


def test_dado_cadastral_no_limite_da_nt_nao_some() -> None:
    """2.4.5: nome e endereço só viram reticências acima de 77 caracteres (com 7 pt, em caixa mista)."""
    dados = parse_danfse(XML)
    nome = "Razão Social de Exemplo Comércio e Serviços Profissionais Reunidos Ltda"
    dados.prestador.nome = nome
    (pagina,) = ler_paginas(gerar_danfse(dados))
    assert nome in [t.texto for t in pagina.textos]


def test_conteudo_nunca_sai_abaixo_de_7_pontos() -> None:
    """2.4.3 e 2.4.4: o conteúdo dos campos tem 7 pt; texto longo termina em reticências, não encolhe."""
    dados = parse_danfse(_longos())
    (pagina,) = ler_paginas(gerar_danfse(dados))
    rotulos = [t for t in pagina.textos if t.fonte == "Helvetica" and abs(t.seno) < 0.001]
    assert min(t.corpo for t in rotulos if t.texto.endswith("...")) >= 7


def test_qr_code_tem_o_simbolo_com_1_52_cm() -> None:
    """2.4.3: o QR Code, e não só o quadro dele, tem no mínimo 1,52 cm."""
    (pagina,) = ler_paginas(gerar_danfse(parse_danfse(XML)))
    pretos = [
        r
        for r in pagina.retangulos
        if r.cor == ("rg", (0.0, 0.0, 0.0)) and r.x > 17 * 10 * MM and r.topo > 800 - 4 * 10 * MM
    ]
    largura = max(r.direita for r in pretos) - min(r.x for r in pretos)
    altura = max(r.topo for r in pretos) - min(r.y for r in pretos)
    assert largura >= 1.52 * 10 * MM - 0.01 and altura >= 1.52 * 10 * MM - 0.01


async def test_chave_de_idempotencia_v2_do_cliente_nao_derruba_o_impresso(
    cliente, tenant, sessao_db
) -> None:
    """A `/v1` recusa a chave com o começo `v2:`, mas a linha gravada antes da recusa continua com ela."""
    cab = cabecalho(tenant)
    await preparar_emissao_nfse(cliente, cab)
    emitido = await cliente.post(
        "/v1/emissoes", json=CORPO_NFSE, headers={**cab, "Idempotency-Key": "pedido-0001"}
    )
    assert emitido.status_code == 201, emitido.text
    emissao = emitido.json()["invoice_id"]
    await sessao_db.execute(update(Invoice).values(idempotency_key="v2:pedido-0001"))
    await sessao_db.commit()
    for rota in ("danfse", "representacao?formato=danfse"):
        resposta = await cliente.get(f"/v1/emissoes/{emissao}/{rota}", headers=cab)
        assert resposta.status_code == 200, (rota, resposta.text)


# --------------------------------------------------------------------------- logomarca (NT 008, p. 17)


def _imagens(pdf: bytes) -> list[tuple[float, float, float, float]]:
    """(x, y, largura, altura) em pontos de cada imagem posta na folha."""
    conteudo = PdfReader(BytesIO(pdf)).pages[0].get_contents().get_data()
    achadas = re.findall(rb"([\d.]+) 0 0 ([\d.]+) ([\d.]+) ([\d.]+) cm\s*/\S+ Do", conteudo)
    return [(float(x), float(y), float(w), float(h)) for w, h, x, y in achadas]


def test_logomarca_oficial_e_a_do_manifesto() -> None:
    manifesto = Path("sources/manifest.yaml").read_text(encoding="utf-8")
    for caminho in (
        render.LOGOMARCA,
        Path("sources/oficiais/marca-nfse-2026-12-28") / render.LOGOMARCA.name,
    ):
        assert hashlib.sha256(caminho.read_bytes()).hexdigest() in manifesto, caminho


def test_logomarca_sai_no_quadro_da_nt_sem_deformar() -> None:
    pdf = gerar_danfse(parse_danfse(XML))
    ((x, y, largura, altura),) = _imagens(pdf)
    # Quadro de 4,00 x 0,85 cm a 0,49 cm da esquerda e 0,44 cm do topo.
    assert x >= 0.49 * 10 * MM - 0.01 and x + largura <= 4.49 * 10 * MM + 0.01
    assert y >= A4[1] - 1.29 * 10 * MM - 0.01 and y + altura <= A4[1] - 0.44 * 10 * MM + 0.01
    assert max(largura / (4.00 * 10 * MM), altura / (0.85 * 10 * MM)) == pytest.approx(1, 0.001)
    assert largura / altura == pytest.approx(540 / 107, 0.001)
    (pagina,) = ler_paginas(pdf)
    assert "NFS-e" not in [t.texto for t in pagina.textos]


def test_sem_o_arquivo_da_logomarca_o_nome_sai_por_extenso(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(render, "LOGOMARCA", tmp_path / "ausente.png")
    pdf = gerar_danfse(parse_danfse(XML))
    assert _imagens(pdf) == []
    (pagina,) = ler_paginas(pdf)
    assert "NFS-e" in [t.texto for t in pagina.textos]
