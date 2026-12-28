"""A marca do impresso de documento cancelado, substituído ou de situação incerta, em todo modelo e em toda rota de PDF.

NFS-e: NT 008 v1.03.01, itens 2.5.1 e 2.5.2 (diagonal, 50 pontos ou mais, Arial, cinza K35). Nos demais modelos o manual
não pede a marca: é regra do produto (`docs/DECISOES.md`). As linhas são gravadas direto no banco, no formato que as
versões anteriores deixaram, e o PDF é pedido pela rota antes e depois do evento.
"""

from __future__ import annotations

import ast
import itertools
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from app.danfe import base
from app.danfe.a4 import DadosDanfeA4
from app.danfe.a4_desenho import gerar_danfe_a4
from app.danfe.base import disponiveis
from app.danfe.marca_dagua import SituacaoImpressa, com_situacao, medida
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import situacao_do_documento, situacao_do_xml
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent, NfeEvento
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests import golden_documentos as g
from tests import test_nfe_danfe
from tests.impressos_comum import (
    MM,
    VARIANTES,
    XML_POR_REPRESENTACAO,
    Pagina,
    chave_do_xml,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
)

APP = Path(__file__).parents[1] / "app"
MARCADAS = [s for s in SituacaoImpressa if s]
K35 = ("k", (0.0, 0.0, 0.0, 0.35))


# --------------------------------------------------------------------------- inventário


def test_toda_representacao_do_catalogo_esta_no_inventario() -> None:
    registrar_representacoes()
    assert {(t.documento, t.formato) for t in disponiveis()} == set(XML_POR_REPRESENTACAO)


#: Quem desenha PDF e o que o chama com a situação: função → arquivos que a definem ou repassam.
GERADORES = {
    "gerar_representacao",
    "gerar_com_situacao",
    "gerar_danf3e",
    "gerar_do_xml",
    "obter_danfse",
}


def _chamadas_de_pdf() -> list[tuple[str, str, bool]]:
    achadas = []
    for arquivo in sorted(APP.rglob("*.py")):
        relativo = arquivo.relative_to(APP.parent).as_posix()
        for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
            if not isinstance(no, ast.Call):
                continue
            nome = getattr(no.func, "id", None) or getattr(no.func, "attr", "")
            com = any(k.arg == "situacao" for k in no.keywords)
            if nome in GERADORES or any(
                isinstance(a, ast.Name) and a.id in GERADORES for a in no.args
            ):
                achadas.append((relativo, nome, com))
    return achadas


def test_todo_caminho_que_gera_pdf_informa_a_situacao() -> None:
    chamadas = _chamadas_de_pdf()
    assert len(chamadas) >= 14
    assert [(arquivo, nome) for arquivo, nome, com in chamadas if not com] == []


# --------------------------------------------------------------------------- a marca no PDF


def _cabe_na_folha(pagina: Pagina) -> None:
    for marca in marcas(pagina):
        comprimento = stringWidth(marca.texto, marca.fonte, marca.corpo)
        assert marca.x >= 0 and marca.x + comprimento * marca.cosseno <= pagina.largura
        assert marca.y >= 0 and marca.y + comprimento * marca.seno <= pagina.altura


@pytest.mark.parametrize("situacao", MARCADAS)
@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_marca_diagonal_em_toda_folha_por_baixo_do_conteudo(representacao, situacao) -> None:
    documento, formato = representacao
    xmls = [XML_POR_REPRESENTACAO[representacao]()]
    if representacao in VARIANTES:
        xmls.append(VARIANTES[representacao]())
    for xml in xmls:
        limpo = ler_paginas(base.gerar(documento, xml, formato=formato))
        marcado = ler_paginas(base.gerar(documento, xml, formato=formato, situacao=situacao))
        assert len(limpo) == len(marcado)
        for sem, com in zip(limpo, marcado, strict=True):
            assert marcas(sem) == []
            escritas = marcas(com)
            assert {m.texto for m in escritas} == {situacao.value}
            assert {m.cor for m in escritas} == {K35}
            assert {m.fonte for m in escritas} == {"Helvetica"}
            assert all(m.seno > 0.4 and m.cosseno > 0.4 for m in escritas)
            _cabe_na_folha(com)
            # Tudo o que o impresso desenha vem depois da marca, e continua igual ao impresso sem ela.
            ultima = max(m.ordem for m in escritas)
            conteudo = [t for t in com.textos if t not in escritas]
            assert min(t.ordem for t in conteudo) > ultima
            # Só o sombreado (preenchimento) pode ficar por baixo da marca, para não a cortar.
            traco_ou_preto = [r for r in com.retangulos if r.cor is None or set(r.cor[1]) == {0.0}]
            assert all(r.ordem > ultima for r in traco_ou_preto)
            assert [(t.x, t.y, t.texto) for t in conteudo] == [
                (t.x, t.y, t.texto) for t in sem.textos
            ]
            assert [c.texto for c in ler_codigos_de_barras(com)] == [
                c.texto for c in ler_codigos_de_barras(sem)
            ]


@pytest.mark.parametrize("situacao", [SituacaoImpressa.CANCELADA, SituacaoImpressa.SUBSTITUIDA])
def test_marca_do_danfse_segue_a_nt_008(situacao) -> None:
    xml = XML_POR_REPRESENTACAO["nfse", "danfse"]()
    for pagina in ler_paginas(base.gerar("nfse", xml, formato="danfse", situacao=situacao)):
        (marca,) = marcas(pagina)
        assert marca.corpo >= 50 and marca.cor == K35


#: O DANFE da NF-e identifica-se pelo código de barras; as etiquetas também. Os demais impressos têm QR Code.
SEM_QR = {("nfe", "danfe"), ("nfe", "danfe_simplificado"), ("nfe", "etiquetas")}


@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_qr_code_tem_fundo_branco_sobre_a_marca(representacao) -> None:
    """O QR Code (imagem, ou módulos no DANFSe) cai num fundo branco desenhado depois da marca e antes dele."""
    documento, formato = representacao
    xml = XML_POR_REPRESENTACAO[representacao]()
    codigos = 0
    for pagina in ler_paginas(
        base.gerar(documento, xml, formato=formato, situacao=SituacaoImpressa.CANCELADA)
    ):
        fundos = [r for r in pagina.retangulos if r.cor == ("rg", (1.0, 1.0, 1.0))]
        # Só a imagem quadrada é código: a logomarca da NFS-e é larga e fica sobre o sombreado, transparente.
        modulos_e_imagens = [i for i in pagina.imagens if abs(i.largura - i.altura) < 0.01] + [
            r for r in pagina.retangulos if r.cor == ("rg", (0.0, 0.0, 0.0)) and r.altura <= 5 * MM
        ]
        for r in modulos_e_imagens:
            codigos += 1
            assert any(
                f.ordem < r.ordem
                and f.x <= r.x + 0.01
                and f.y <= r.y + 0.01
                and f.direita >= r.direita - 0.01
                and f.topo >= r.topo - 0.01
                for f in fundos
            ), r
    assert (codigos > 0) is (representacao not in SEM_QR)


def test_bobina_longa_leva_a_marca_em_todo_trecho() -> None:
    xml = g.com_itens(g.nfce_cupom(), 60)
    (pagina,) = ler_paginas(
        base.gerar("nfce", xml, formato="cupom", situacao=SituacaoImpressa.CANCELADA)
    )
    alturas = sorted(m.y for m in marcas(pagina))
    assert len(alturas) >= 3
    assert all(b - a <= 2 * pagina.largura for a, b in itertools.pairwise(alturas))


def test_etiqueta_leva_uma_marca_por_volume() -> None:
    pdf = base.gerar("nfe", g.nfe_danfe(), formato="etiquetas", situacao=SituacaoImpressa.CANCELADA)
    (pagina,) = ler_paginas(pdf)
    assert len(marcas(pagina)) == len(ler_codigos_de_barras(pagina)) == 2


def test_etiquetas_em_varias_folhas_levam_uma_marca_por_volume() -> None:
    xml = re.sub(rb"(<(?:\w+:)?qVol>)\d+", rb"\g<1>7", g.nfe_danfe())
    paginas = ler_paginas(
        base.gerar("nfe", xml, formato="etiquetas", situacao=SituacaoImpressa.CANCELADA)
    )
    assert len(paginas) > 1
    por_folha = [len(ler_codigos_de_barras(pagina)) for pagina in paginas]
    assert [len(marcas(pagina)) for pagina in paginas] == por_folha
    assert sum(por_folha) == 7


def test_situacao_do_bloco_nao_vaza_para_o_pdf_seguinte() -> None:
    with com_situacao(SituacaoImpressa.CANCELADA):
        assert _marca(gerar_danfe_a4(DadosDanfeA4())) == "CANCELADA"
    assert _marca(gerar_danfe_a4(DadosDanfeA4())) == ""


def test_situacao_vale_so_dentro_do_bloco() -> None:
    xml = g.nfe_danfe()
    limpo = base.gerar("nfe", xml, formato="danfe")
    with com_situacao(SituacaoImpressa.CANCELADA), pytest.raises(base.ErroRepresentacao):
        base.gerar("nfe", xml, formato="nao-existe")
    assert base.gerar("nfe", xml, formato="danfe") == limpo


def test_corpo_da_marca_nao_passa_do_maximo_e_cabe_na_menor_area() -> None:
    assert medida("CANCELADA", 595, 842) == (60.0, 72.0)
    graus, corpo = medida("SITUAÇÃO A CONFIRMAR", 226, 226)
    assert graus == pytest.approx(45) and 10 < corpo < 72


# --------------------------------------------------------------------------- as rotas


PDF_V1: dict[str, tuple[TipoDocumento, tuple[str, str], str]] = {
    "nfe": (TipoDocumento.NFE, ("nfe", "danfe"), "/v1/nfe/{chave}/danfe"),
    "bpe": (TipoDocumento.BPE, ("bpe", "dabpe"), "/v1/bpe/{chave}/dabpe"),
    "nfcom": (TipoDocumento.NFCOM, ("nfcom", "danfecom"), "/v1/nfcom/{chave}/danfecom"),
    "nfag": (TipoDocumento.NFAG, ("nfag", "danfag"), "/v1/nfag/{chave}/danfag"),
    "nfgas": (TipoDocumento.NFGAS, ("nfgas", "danfgas"), "/v1/nfgas/{chave}/danfgas"),
    "dce": (TipoDocumento.DCE, ("dce", "dace"), "/v1/dce/{chave}/dace"),
    "nf3e": (TipoDocumento.NF3E, ("nf3e", "danf3e"), "/v1/nf3e/{chave}/pdf"),
}
#: modelo do contrato v2 → tipo gravado, XML e parâmetros.
PDF_V2: dict[str, tuple[TipoDocumento, Callable[[], bytes], dict[str, str]]] = {
    "nfe": (TipoDocumento.NFE, XML_POR_REPRESENTACAO["nfe", "danfe"], {}),
    "nfe simplificado": (
        TipoDocumento.NFE,
        XML_POR_REPRESENTACAO["nfe", "danfe"],
        {"formato": "simplificado"},
    ),
    "nfce": (TipoDocumento.NFCE, XML_POR_REPRESENTACAO["nfce", "cupom"], {}),
    "cte": (TipoDocumento.CTE, XML_POR_REPRESENTACAO["cte", "dacte"], {}),
    "cteos": (TipoDocumento.CTE_OS, XML_POR_REPRESENTACAO["cteos", "dacte_os"], {}),
    "cte-simplificado": (TipoDocumento.CTE, VARIANTES["cte", "dacte"], {}),
    "mdfe": (TipoDocumento.MDFE, XML_POR_REPRESENTACAO["mdfe", "damdfe"], {}),
    "bpe": (TipoDocumento.BPE, XML_POR_REPRESENTACAO["bpe", "dabpe"], {}),
    "nfcom": (TipoDocumento.NFCOM, XML_POR_REPRESENTACAO["nfcom", "danfecom"], {}),
    "nfag": (TipoDocumento.NFAG, XML_POR_REPRESENTACAO["nfag", "danfag"], {}),
    "nfgas": (TipoDocumento.NFGAS, XML_POR_REPRESENTACAO["nfgas", "danfgas"], {}),
    "dce": (TipoDocumento.DCE, XML_POR_REPRESENTACAO["dce", "dace"], {}),
    "dce resumida": (
        TipoDocumento.DCE,
        XML_POR_REPRESENTACAO["dce", "dace_resumida"],
        {"formato": "dace_resumida"},
    ),
    "nf3e": (TipoDocumento.NF3E, XML_POR_REPRESENTACAO["nf3e", "danf3e"], {}),
}


async def _documento(sessao, tenant, tipo: TipoDocumento, xml: bytes, **campos) -> FiscalDocument:
    documento = FiscalDocument(
        **{
            "tenant_id": uuid.UUID(tenant["tenant"]["id"]),
            "tipo_documento": tipo,
            "ambiente": AmbienteFiscal.HOMOLOGACAO,
            "chave": chave_do_xml(xml),
            "numero": "1",
            "serie": "1",
            "protocolo": "135260000000001",
            "codigo_status": "100",
            "xml_assinado": xml.decode(),
            "xml_autorizado": xml.decode(),
            "emitido_em": datetime.now(UTC),
            **campos,
        }
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


async def _registro_v2(sessao, documento: FiscalDocument, modelo: str, **campos) -> DocumentoV2:
    registro = DocumentoV2(
        **{
            "tenant_id": documento.tenant_id,
            "modelo": modelo,
            "referencia": uuid.uuid4().hex,
            "hash_pedido": "0" * 64,
            "ambiente": "homologacao",
            "estado": "autorizado",
            "fiscal_document_id": documento.id,
            "calculo": {},
            **campos,
        }
    )
    sessao.add(registro)
    await sessao.commit()
    return registro


def _evento(documento: FiscalDocument, tipo: str = "110111", **campos) -> NfeEvento:
    return NfeEvento(
        **{
            "tenant_id": documento.tenant_id,
            "fiscal_document_id": documento.id,
            "tipo_evento": tipo,
            "sequencia": 1,
            "cstat": "135",
            "protocolo_evento": "135260000000099",
            "xml_evento": "<evento/>",
            "proc_evento": "<procEvento/>",
            **campos,
        }
    )


async def _cancelar(sessao, documento: FiscalDocument, *, cstat: str = "135") -> None:
    """O que o cancelamento homologado grava hoje e gravava antes: rótulo na NF-e, data no transporte."""
    sessao.add(_evento(documento, cstat=cstat))
    if documento.tipo_documento in (TipoDocumento.NFE, TipoDocumento.NFCE):
        documento.codigo_status = "CANCELADA"
    else:
        documento.cancelado_em = datetime.now(UTC)
    await sessao.commit()


def _nfe_no_xsd() -> bytes:
    """A rota `/v1/nfe/{chave}/danfe` confere o `procNFe` no XSD: a nota sai do gerador e da assinatura do motor."""
    return test_nfe_danfe._procnfe(test_nfe_danfe.CHAVE).encode()


def _marca(pdf: bytes) -> str:
    textos = {m.texto for pagina in ler_paginas(pdf) for m in marcas(pagina)}
    assert len(textos) <= 1
    return "".join(textos)


@pytest.mark.parametrize("modelo", sorted(PDF_V1))
async def test_v1_pdf_passa_a_sair_cancelado_e_nao_fica_em_cache(
    cliente, sessao_db, tenant_pronto, modelo
) -> None:
    tipo, representacao, rota = PDF_V1[modelo]
    xml = _nfe_no_xsd() if modelo == "nfe" else XML_POR_REPRESENTACAO[representacao]()
    documento = await _documento(sessao_db, tenant_pronto, tipo, xml)
    rota = rota.format(chave=documento.chave)

    antes = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert antes.status_code == 200, antes.text
    assert _marca(antes.content) == "" and antes.headers["Cache-Control"] == "no-store"

    await _cancelar(sessao_db, documento)
    depois = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
    assert depois.status_code == 200, depois.text
    assert _marca(depois.content) == "CANCELADA"


async def test_v1_dabpe_das_variantes_sai_cancelado(cliente, sessao_db, tenant_pronto) -> None:
    documento = await _documento(
        sessao_db,
        tenant_pronto,
        TipoDocumento.BPE,
        VARIANTES["bpe", "dabpe"](),
        xml_autorizado=None,
    )
    await _cancelar(sessao_db, documento)
    resposta = await cliente.get(
        f"/v1/bpe-ta/{documento.chave}/dabpe", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert _marca(resposta.content) == "CANCELADA"
    assert resposta.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("caso", sorted(PDF_V2))
async def test_v2_pdf_cancelado_troca_o_etag_e_derruba_a_copia_em_cache(
    cliente, sessao_db, tenant_pronto, caso
) -> None:
    tipo, xml, parametros = PDF_V2[caso]
    modelo = caso.split()[0]
    documento = await _documento(sessao_db, tenant_pronto, tipo, xml())
    registro = await _registro_v2(sessao_db, documento, modelo)
    rota = f"/v2/{modelo}/documentos/{registro.referencia}/pdf"

    antes = await cliente.get(rota, params=parametros, headers=tenant_pronto["cabecalho"])
    assert antes.status_code == 200, antes.text
    assert _marca(antes.content) == ""
    guardado = {**tenant_pronto["cabecalho"], "If-None-Match": antes.headers["ETag"]}
    igual = await cliente.get(rota, params=parametros, headers=guardado)
    # O DANF3E do `/v2` não lê o `If-None-Match`: devolve sempre o PDF.
    assert igual.status_code == (200 if modelo == "nf3e" else 304)
    assert igual.headers["Cache-Control"] == "no-cache"

    await _cancelar(sessao_db, documento)
    registro.estado = "cancelado"
    await sessao_db.commit()

    depois = await cliente.get(rota, params=parametros, headers=guardado)
    assert depois.status_code == 200, depois.text
    assert _marca(depois.content) == "CANCELADA"
    assert depois.headers["ETag"] != antes.headers["ETag"]
    assert depois.headers["Cache-Control"] == "no-cache"


# --------------------------------------------------------------------------- o que prova a situação


CASOS = [
    # (tipo, campos do documento, eventos gravados, situação)
    ("sem evento", TipoDocumento.NFE, {}, [], SituacaoImpressa.VIGENTE),
    (
        "cancelamento fora do prazo",
        TipoDocumento.NFE,
        {"codigo_status": "CANCELADA"},
        [{"cstat": "155"}],
        SituacaoImpressa.CANCELADA,
    ),
    (
        "rótulo antigo sem a linha do evento",
        TipoDocumento.NFE,
        {"codigo_status": "CANCELADA"},
        [],
        SituacaoImpressa.CANCELADA,
    ),
    (
        "NFC-e cancelada por substituição",
        TipoDocumento.NFCE,
        {"codigo_status": "CANCELADA"},
        [{"tipo": "110112"}],
        SituacaoImpressa.CANCELADA,
    ),
    (
        "cancelamento por substituição da NFC-e sem resposta",
        TipoDocumento.NFCE,
        {},
        [{"tipo": "110112", "cstat": None, "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "encerramento do MDF-e não cancela",
        TipoDocumento.MDFE,
        {"encerrado_em": datetime(2026, 1, 1, tzinfo=UTC)},
        [{"tipo": "110112"}],
        SituacaoImpressa.VIGENTE,
    ),
    (
        "encerramento do MDF-e sem resposta também não",
        TipoDocumento.MDFE,
        {},
        [{"tipo": "110112", "cstat": None, "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.VIGENTE,
    ),
    (
        "carta de correção não cancela",
        TipoDocumento.NFE,
        {},
        [{"tipo": "110110"}],
        SituacaoImpressa.VIGENTE,
    ),
    (
        "cancelamento sem resposta",
        TipoDocumento.NFE,
        {},
        [{"cstat": None, "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "cancelamento que a consulta provou ausente",
        TipoDocumento.NFE,
        {},
        [{"cstat": None, "protocolo_evento": None, "proc_evento": None, "motivo": "AUSENTE"}],
        SituacaoImpressa.VIGENTE,
    ),
    (
        "cancelamento rejeitado",
        TipoDocumento.NFE,
        {},
        [{"cstat": "501", "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.VIGENTE,
    ),
    (
        "duplicidade sem o evento",
        TipoDocumento.NFE,
        {},
        [{"cstat": "573", "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "consulta diz cancelada, sem a prova",
        TipoDocumento.NFE,
        {"codigo_status": "101"},
        [],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "transporte com o cancelamento homologado",
        TipoDocumento.CTE,
        {"cancelado_em": datetime(2026, 1, 1, tzinfo=UTC)},
        [{}],
        SituacaoImpressa.CANCELADA,
    ),
    (
        "transporte com data e sem a prova (631)",
        TipoDocumento.CTE,
        {"cancelado_em": datetime(2026, 1, 1, tzinfo=UTC)},
        [{"cstat": "631", "protocolo_evento": None, "proc_evento": None}],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "transporte: o processado de outro evento não prova o cancelamento",
        TipoDocumento.CTE,
        {"cancelado_em": datetime(2026, 1, 1, tzinfo=UTC)},
        [{"tipo": "110110"}],
        SituacaoImpressa.A_CONFIRMAR,
    ),
    (
        "BP-e substituído pela consulta",
        TipoDocumento.BPE,
        {"codigo_status": "102"},
        [],
        SituacaoImpressa.SUBSTITUIDA,
    ),
    (
        "nota substituída pelo evento do Fisco",
        TipoDocumento.NFCOM,
        {},
        [{"tipo": "240140"}],
        SituacaoImpressa.SUBSTITUIDA,
    ),
    (
        "102 fora do BP-e não prova substituição",
        TipoDocumento.NFCOM,
        {"codigo_status": "102"},
        [],
        SituacaoImpressa.A_CONFIRMAR,
    ),
]


@pytest.mark.parametrize(
    ("tipo", "campos", "eventos", "esperada"), [c[1:] for c in CASOS], ids=[c[0] for c in CASOS]
)
async def test_situacao_sai_da_prova_gravada(
    sessao_db, tenant_pronto, tipo, campos, eventos, esperada
) -> None:
    from app.core.retorno_de_evento import AUSENTE

    documento = await _documento(sessao_db, tenant_pronto, tipo, g.nfe_danfe(), **campos)
    for evento in eventos:
        if evento.get("motivo") == "AUSENTE":
            evento = {**evento, "motivo": AUSENTE}
        sessao_db.add(_evento(documento, **evento))
    await sessao_db.commit()

    assert await situacao_do_documento(sessao_db, documento) is esperada


async def test_situacao_incerta_nao_se_diz_cancelada_nem_valida(
    cliente, sessao_db, tenant_pronto
) -> None:
    documento = await _documento(sessao_db, tenant_pronto, TipoDocumento.NFE, _nfe_no_xsd())
    sessao_db.add(_evento(documento, cstat=None, protocolo_evento=None, proc_evento=None))
    await sessao_db.commit()
    resposta = await cliente.get(
        f"/v1/nfe/{documento.chave}/danfe", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200
    assert _marca(resposta.content) == "SITUAÇÃO A CONFIRMAR"


# --------------------------------------------------------------------------- recebidos e XML enviado


def _recebido(tenant, xml: bytes, situacao: str, **campos) -> DocumentoRecebido:
    return DocumentoRecebido(
        **{
            "tenant_id": uuid.UUID(tenant["tenant"]["id"]),
            "modelo": "nfe",
            "direcao": "recebido",
            "cnpj": "11222333000181",
            "ambiente": "2",
            "chave": chave_do_xml(xml),
            "nsu": "000000000000001",
            "tipo": "completo",
            "situacao": situacao,
            "xml_completo": xml.decode(),
            **campos,
        }
    )


@pytest.mark.parametrize("formato", ["a4", "simplificado"])
async def test_recebido_cancelado_na_distribuicao(
    cliente, sessao_db, tenant_pronto, formato
) -> None:
    xml = g.nfe_danfe()
    linha = _recebido(tenant_pronto, xml, "autorizada")
    sessao_db.add(linha)
    await sessao_db.commit()
    rota, parametros = f"/v2/recebidos/{linha.chave}/pdf", {"formato": formato}
    antes = await cliente.get(rota, params=parametros, headers=tenant_pronto["cabecalho"])
    assert antes.status_code == 200, antes.text
    assert _marca(antes.content) == ""

    linha.situacao = "cancelada"
    await sessao_db.commit()
    depois = await cliente.get(
        rota,
        params=parametros,
        headers={**tenant_pronto["cabecalho"], "If-None-Match": antes.headers["ETag"]},
    )
    assert depois.status_code == 200 and _marca(depois.content) == "CANCELADA"


async def test_emitido_com_cancelamento_vindo_da_distribuicao(sessao_db, tenant_pronto) -> None:
    xml = g.nfe_danfe()
    documento = await _documento(sessao_db, tenant_pronto, TipoDocumento.NFE, xml)
    sessao_db.add(_recebido(tenant_pronto, xml, "cancelada"))
    await sessao_db.commit()
    assert await situacao_do_documento(sessao_db, documento) is SituacaoImpressa.CANCELADA


async def test_distribuicao_de_nota_vigente_ou_de_outro_tenant_nao_marca(
    cliente, sessao_db, tenant_pronto
) -> None:
    from tests.nfe_comum import tenant_com_escopo

    xml = g.nfe_danfe()
    documento = await _documento(sessao_db, tenant_pronto, TipoDocumento.NFE, xml)
    outro = await tenant_com_escopo(cliente)
    sessao_db.add(_recebido(tenant_pronto, xml, "autorizada"))
    sessao_db.add(_recebido(outro, xml, "cancelada"))
    await sessao_db.commit()
    assert await situacao_do_documento(sessao_db, documento) is SituacaoImpressa.VIGENTE


async def _pdf_do_xml(cliente, cabecalho, xml: bytes, formato: str = "danfe"):
    return await cliente.post(
        "/v1/representacoes",
        params={"formato": formato},
        files={"arquivo": ("nota.xml", xml, "application/xml")},
        headers=cabecalho,
    )


@pytest.mark.parametrize("formato", ["danfe", "danfe_simplificado", "etiquetas"])
async def test_xml_enviado_de_nota_cancelada_do_tenant_leva_a_marca(
    cliente, sessao_db, tenant_pronto, formato
) -> None:
    xml = g.nfe_danfe()
    documento = await _documento(
        sessao_db, tenant_pronto, TipoDocumento.NFE, xml, ambiente=AmbienteFiscal.PRODUCAO
    )
    antes = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, formato)
    assert antes.status_code == 200 and _marca(antes.content) == ""
    assert antes.headers["Cache-Control"] == "no-store"
    await _cancelar(sessao_db, documento)
    depois = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml, formato)
    assert _marca(depois.content) == "CANCELADA"


async def test_xml_enviado_de_nota_recebida_cancelada_leva_a_marca(
    cliente, sessao_db, tenant_pronto
) -> None:
    xml = g.nfe_danfe()
    sessao_db.add(_recebido(tenant_pronto, xml, "cancelada", ambiente="1"))
    await sessao_db.commit()
    resposta = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml)
    assert _marca(resposta.content) == "CANCELADA"


async def test_cancelamento_recebido_em_outro_ambiente_nao_marca(
    cliente, sessao_db, tenant_pronto
) -> None:
    xml = g.nfe_danfe()
    sessao_db.add(_recebido(tenant_pronto, xml, "cancelada", ambiente="2"))
    await sessao_db.commit()
    enviado = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml)
    assert enviado.status_code == 200 and _marca(enviado.content) == ""
    documento = await _documento(
        sessao_db, tenant_pronto, TipoDocumento.NFE, xml, ambiente=AmbienteFiscal.PRODUCAO
    )
    assert await situacao_do_documento(sessao_db, documento) is SituacaoImpressa.VIGENTE


async def test_xml_enviado_de_outro_ambiente_nao_leva_a_marca_do_documento_gravado(
    cliente, sessao_db, tenant_pronto
) -> None:
    xml = g.nfe_danfe()
    documento = await _documento(
        sessao_db, tenant_pronto, TipoDocumento.NFE, xml, ambiente=AmbienteFiscal.HOMOLOGACAO
    )
    await _cancelar(sessao_db, documento)
    resposta = await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml)
    assert resposta.status_code == 200 and _marca(resposta.content) == ""


@pytest.mark.parametrize(
    ("ambiente", "marca"),
    [(AmbienteFiscal.HOMOLOGACAO, "CANCELADA"), (AmbienteFiscal.PRODUCAO, "")],
)
async def test_recebido_que_a_propria_empresa_emitiu_leva_a_situacao_da_emissao(
    cliente, sessao_db, tenant_pronto, ambiente, marca
) -> None:
    """Uma filial emitiu para a outra pela mesma conta: o cancelamento está na emissão, e a distribuição ainda não o
    entregou."""
    xml = g.nfe_danfe()
    linha = _recebido(tenant_pronto, xml, "autorizada")
    sessao_db.add(linha)
    documento = await _documento(
        sessao_db, tenant_pronto, TipoDocumento.NFE, xml, ambiente=ambiente
    )
    await _cancelar(sessao_db, documento)
    resposta = await cliente.get(
        f"/v2/recebidos/{linha.chave}/pdf", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200 and _marca(resposta.content) == marca


async def test_xml_enviado_nao_revela_a_situacao_da_nota_de_outro_tenant(
    cliente, sessao_db, tenant_pronto
) -> None:
    from tests.nfe_comum import tenant_com_escopo

    xml = g.nfe_danfe()
    documento = await _documento(
        sessao_db, tenant_pronto, TipoDocumento.NFE, xml, ambiente=AmbienteFiscal.PRODUCAO
    )
    await _cancelar(sessao_db, documento)
    outro = await tenant_com_escopo(cliente)
    resposta = await _pdf_do_xml(cliente, outro["cabecalho"], xml)
    assert resposta.status_code == 200 and _marca(resposta.content) == ""


async def test_xml_sem_chave_nao_leva_marca(sessao_db, tenant_pronto) -> None:
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    assert await situacao_do_xml(sessao_db, tenant_id, b"<nada/>") is SituacaoImpressa.VIGENTE


async def test_xml_sem_ambiente_nao_leva_marca(sessao_db, tenant_pronto) -> None:
    xml = g.nfe_danfe()
    sessao_db.add(_recebido(tenant_pronto, xml, "cancelada", ambiente="1"))
    await sessao_db.commit()
    sem = re.sub(rb"<([a-z0-9]+:)?tpAmb>.*?tpAmb>", b"", xml)
    assert sem != xml
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    assert await situacao_do_xml(sessao_db, tenant_id, sem) is SituacaoImpressa.VIGENTE


@pytest.mark.parametrize("xml", [b"<aberta>", b"nada"])
async def test_xml_enviado_ilegivel_mantem_a_recusa(cliente, tenant_pronto, xml) -> None:
    assert (await _pdf_do_xml(cliente, tenant_pronto["cabecalho"], xml)).status_code == 422


# --------------------------------------------------------------------------- NFS-e


async def _nfse(sessao, tenant, **campos) -> tuple[Invoice, FiscalDocument]:
    fatura = Invoice(
        tenant_id=uuid.UUID(tenant["tenant"]["id"]),
        idempotency_key=uuid.uuid4().hex,
        status=StatusFatura.AUTORIZADA,
        valor_servico=Decimal("85.00"),
        descricao_servico="Corte",
    )
    sessao.add(fatura)
    await sessao.flush()
    documento = await _documento(
        sessao,
        tenant,
        TipoDocumento.NFSE,
        XML_POR_REPRESENTACAO["nfse", "danfse"](),
        invoice_id=fatura.id,
        **campos,
    )
    return fatura, documento


def _trilha(fatura: Invoice, tipo: str, status: str = "registrado", **campos) -> InvoiceEvent:
    return InvoiceEvent(
        tenant_id=fatura.tenant_id, invoice_id=fatura.id, tipo=tipo, status=status, **campos
    )


NFSE = {
    "cancelada pelo emitente": ("evento_101101", "registrado", "CANCELADA"),
    "deferida por análise fiscal": ("evento_105104", "registrado", "CANCELADA"),
    "cancelada de ofício": ("evento_305101", "registrado", "CANCELADA"),
    "substituída": ("substituicao", "registrado", "SUBSTITUÍDA"),
    "cancelada por substituição": ("evento_105102", "registrado", "SUBSTITUÍDA"),
    "evento rejeitado": ("evento_101101", "rejeitado", ""),
    "solicitação de análise fiscal": ("evento_101103", "registrado", ""),
}


@pytest.mark.parametrize(("tipo", "status", "marca"), NFSE.values(), ids=NFSE)
async def test_nfse_nas_rotas_do_v1(cliente, sessao_db, tenant_pronto, tipo, status, marca) -> None:
    fatura, documento = await _nfse(sessao_db, tenant_pronto)
    rotas = [
        (f"/v1/emissoes/{fatura.id}/danfse", {}),
        (f"/v1/emissoes/{fatura.id}/representacao", {"formato": "danfse"}),
    ]
    cabecalho = tenant_pronto["cabecalho"]
    antes = [await cliente.get(rota, params=p, headers=cabecalho) for rota, p in rotas]
    assert [r.status_code for r in antes] == [200, 200], [r.text[:200] for r in antes]
    assert [_marca(r.content) for r in antes] == ["", ""]

    sessao_db.add(_trilha(fatura, tipo, status))
    await sessao_db.commit()
    depois = [await cliente.get(rota, params=p, headers=cabecalho) for rota, p in rotas]
    assert [_marca(r.content) for r in depois] == [marca] * 2
    assert [r.headers["Cache-Control"] for r in depois] == ["no-store", "no-store"]
    enviado = await _pdf_do_xml(cliente, cabecalho, documento.xml_autorizado.encode(), "danfse")
    assert _marca(enviado.content) == marca


async def test_nfse_cancelada_so_pelo_rotulo_antigo(sessao_db, tenant_pronto) -> None:
    _, documento = await _nfse(sessao_db, tenant_pronto, codigo_status="CANCELADA")
    assert await situacao_do_documento(sessao_db, documento) is SituacaoImpressa.CANCELADA


async def test_nfse_sem_fatura(sessao_db, tenant_pronto) -> None:
    xml = XML_POR_REPRESENTACAO["nfse", "danfse"]()
    documento = await _documento(sessao_db, tenant_pronto, TipoDocumento.NFSE, xml)
    assert await situacao_do_documento(sessao_db, documento) is SituacaoImpressa.VIGENTE


@pytest.mark.parametrize(
    ("tipo", "resposta", "esperada"),
    [
        ("cancelamento_iniciado", None, SituacaoImpressa.A_CONFIRMAR),
        ("cancelamento_falhou", {"tipo": "ambiguo"}, SituacaoImpressa.A_CONFIRMAR),
        ("cancelamento_falhou", {"tipo": "negocio"}, SituacaoImpressa.VIGENTE),
        ("substituicao_a_confirmar", None, SituacaoImpressa.A_CONFIRMAR),
    ],
)
async def test_nfse_com_pedido_sem_desfecho(
    sessao_db, tenant_pronto, tipo, resposta, esperada
) -> None:
    from app.nfse.cancelamento_em_voo import PASSOS
    from app.nfse.errors import TipoErroFiscal

    tipo = {
        "cancelamento_iniciado": PASSOS.iniciado,
        "cancelamento_falhou": PASSOS.falhou,
    }.get(tipo, tipo)
    if resposta == {"tipo": "ambiguo"}:
        resposta = {"tipo": TipoErroFiscal.AMBIGUO.value}
    fatura, documento = await _nfse(sessao_db, tenant_pronto)
    sessao_db.add(_trilha(fatura, tipo, "a_confirmar", resposta=resposta))
    await sessao_db.commit()
    assert await situacao_do_documento(sessao_db, documento) is esperada


def test_marca_e_so_a_do_enum() -> None:
    assert [s.value for s in MARCADAS] == ["CANCELADA", "SUBSTITUÍDA", "SITUAÇÃO A CONFIRMAR"]
    assert re.fullmatch(r"[A-ZÇÃÍ ]+", "".join(s.value for s in MARCADAS))
