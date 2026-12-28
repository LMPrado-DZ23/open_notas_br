"""A fonte única do veredito de autorização da NF-e e da NFC-e (`app.nfe.veredito`; NT 2026.002 v1.11, §2, pp. 4 a 6) e a
varredura que recusa outra cópia dela. O 120 não vale nos outros modelos: nenhum manual ou nota em `sources/` o traz.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from app.api.v1 import nfe_emissao
from app.bpe import autorizacao as bpe
from app.contingencia import transmissao
from app.contrato_v2 import avisos, prova
from app.contrato_v2.contingencia import estado_da_linha, estado_vigente, rejeicao_da_linha
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.cte import autorizacao as cte
from app.cteos import autorizacao as cteos
from app.danfe import comum
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.dfe_servicos import autorizacao as servicos
from app.mdfe import autorizacao as mdfe
from app.nf3e import autorizacao as nf3e
from app.nfe import veredito
from app.nfe.servico import ResultadoEmissao
from lxml import etree

RAIZ = Path(__file__).resolve().parent.parent
NS = veredito.NS
OUTROS_MODELOS = tuple(
    modelo for modelo in ModeloV2 if MODELOS[modelo].codigo not in veredito.MODELOS
)

#: Conjuntos com 100 e 150 fora da NF-e e da NFC-e, um por família. Cópia nova é recusada: na NF-e e na NFC-e, importe
#: `app.nfe.veredito.CSTAT_AUTORIZADA`; noutro modelo, reaproveite a constante do pacote dele.
CONJUNTOS_DOS_OUTROS = {
    "app/bpe/autorizacao.py",
    "app/contingencia/transmissao.py",
    "app/contrato_v2/prova.py",
    "app/cte/autorizacao.py",
    "app/cte/consulta_situacao.py",
    "app/cteos/autorizacao.py",
    "app/danfe/comum.py",
    "app/dfe_servicos/autorizacao.py",
    "app/mdfe/autorizacao.py",
    "app/mdfe/consulta_situacao.py",
    "app/nf3e/autorizacao.py",
    "app/nf3e/consulta.py",
}


def _copias(fonte: str) -> int:
    """Conjuntos, tuplas ou listas literais com o 100 e o 150 (ou o 120), e a comparação direta com o 150 ou o 120."""
    achadas = 0
    for no in ast.walk(ast.parse(fonte)):
        if isinstance(no, ast.Set | ast.Tuple | ast.List):
            valores = {e.value for e in no.elts if isinstance(e, ast.Constant)}
            achadas += "100" in valores and bool(valores & {"120", "150"})
        elif isinstance(no, ast.Compare):
            lados = {c.value for c in (no.left, *no.comparators) if isinstance(c, ast.Constant)}
            achadas += bool(lados & {"120", "150"})
    return achadas


def test_so_ha_uma_fonte_do_veredito_da_nfe_e_da_nfce() -> None:
    com_copia = {
        arquivo.relative_to(RAIZ).as_posix(): copias
        for pasta in ("app", "src", "scripts", "clients/python")
        for arquivo in (RAIZ / pasta).rglob("*.py")
        if (copias := _copias(arquivo.read_text(encoding="utf-8")))
    }
    # O simulador compara o 120 para montar os alertas do cenário; não decide autorização.
    assert com_copia == dict.fromkeys(
        CONJUNTOS_DOS_OUTROS | {"app/nfe/veredito.py", "app/contrato_v2/simulador.py"}, 1
    )


@pytest.mark.parametrize(
    "fonte",
    [
        'X = frozenset({"100", "150"})',
        'if cstat in ("150", "100"): ...',
        'X = ["100", "120"]',
        'ok = cstat == "100" or cstat == "150"',
        'ok = "120" == cstat',
    ],
)
def test_a_varredura_acha_a_copia(fonte: str) -> None:
    assert _copias(fonte) == 1


def test_as_familias_da_nfe_usam_a_fonte() -> None:
    assert frozenset({"100", "120", "150"}) == veredito.CSTAT_AUTORIZADA
    assert {"100", "104", "120", "150"} == veredito.CSTAT_SEM_PROVA
    for modelo in ("55", "65"):
        assert prova.cstat_que_autoriza(modelo) == veredito.CSTAT_AUTORIZADA
        assert transmissao.perfil_de(modelo).autorizacao_sem_prova == veredito.CSTAT_SEM_PROVA
    assert set(comum._STATUS_DO_DOCUMENTO) == {"nfe", "nfce"}


def test_o_120_nao_autoriza_nos_outros_modelos() -> None:
    for modelo in OUTROS_MODELOS:
        codigo = MODELOS[modelo].codigo
        assert "120" not in prova.cstat_que_autoriza(codigo or "")
    for pacote in (bpe, cte, cteos, mdfe, nf3e, servicos):
        assert frozenset({"100", "150"}) == pacote.CSTAT_AUTORIZADA, pacote.__name__
    assert "120" not in transmissao.CSTAT_AUTORIZADA and "120" not in comum.STATUS_AUTORIZADO


# --------------------------------------------------------------------------------------------- leitura dos alertas


def _inf(conteudo: str) -> etree._Element:
    return etree.fromstring(f'<infProt xmlns="{NS}"><cStat>120</cStat>{conteudo}</infProt>')


@pytest.mark.parametrize(
    ("conteudo", "esperado"),
    [
        ("", ()),
        ("<cMsg>172</cMsg><xMsg>um</xMsg>", (("172", "um"),)),
        ("<xMsg>sem codigo</xMsg>", ((None, "sem codigo"),)),
        ("<cMsg>12345</cMsg><xMsg>a</xMsg>", ((None, "a"),)),
        ("<cMsg>1a</cMsg><xMsg>a</xMsg>", ((None, "a"),)),
        # O código órfão ou de um par sem texto não passa para o par seguinte.
        ("<cMsg>1</cMsg><xMsg> </xMsg><xMsg>b</xMsg>", ((None, "b"),)),
        ("<cMsg>1</cMsg>", ()),
        ("<xMsg/>", ()),
        ("<xMsg> a\n  b </xMsg>", ((None, "a b"),)),
        (f"<xMsg>{'x' * 256}</xMsg>", ((None, "x" * 255),)),
        ("<xMsg>a</xMsg>" * 6, ((None, "a"),) * 5),
        ('<xMsg xmlns="urn:outro">a</xMsg>', ()),
    ],
)
def test_ler_alertas(conteudo: str, esperado: tuple) -> None:
    lidos = veredito.ler_alertas(_inf(conteudo))
    assert tuple((a.codigo, a.mensagem) for a in lidos) == esperado


def test_alertas_sem_infprot_ou_sem_xml() -> None:
    assert veredito.ler_alertas(None) == ()
    assert veredito.alertas_do_xml(None) == ()
    assert veredito.alertas_do_xml("<nfeProc/>") == ()
    # `xMsg` fora do `protNFe` (um texto livre da nota, por exemplo) não é alerta da SEFAZ.
    fora = f'<nfeProc xmlns="{NS}"><NFe><xMsg>x</xMsg></NFe></nfeProc>'
    assert veredito.alertas_do_xml(fora) == ()


def test_tirar_alertas_so_mexe_no_infprot() -> None:
    raiz = etree.fromstring(
        f'<r xmlns="{NS}"><xMsg>fica</xMsg><cStat>104</cStat>'
        "<protNFe><infProt><cStat>120</cStat><cMsg>1</cMsg><xMsg>a</xMsg></infProt></protNFe>"
        "<protNFe><infProt><cMsg>2</cMsg><xMsg>b</xMsg><xMsg>c</xMsg></infProt></protNFe></r>"
    )
    assert veredito.tirar_alertas(raiz) is raiz
    assert raiz.xpath("count(//*[local-name()='infProt']/*)") == 1
    assert raiz.findtext(f"{{{NS}}}xMsg") == "fica"


# ------------------------------------------------------------------------------------------------- avisos e estado


def test_os_alertas_da_autorizacao_tem_a_vez_sobre_os_da_rejeicao_guardada() -> None:
    xml = f'<nfeProc xmlns="{NS}"><protNFe>{etree.tostring(_inf("<xMsg>a</xMsg>")).decode()}</protNFe></nfeProc>'
    guardada = {"cStat": "999", "alertas": [{"cMsg": "7", "xMsg": "b"}]}
    assert [a.mensagem for a in avisos.avisos_da_sefaz(xml, guardada)] == ["a"]
    assert [a.codigo for a in avisos.avisos_da_sefaz(None, guardada)] == ["ALERTA_SEFAZ_7"]
    assert avisos.avisos_da_sefaz(None, None) == []
    assert avisos.sem_alertas(None) is None and avisos.sem_alertas(guardada) == {"cStat": "999"}


@pytest.mark.parametrize(
    ("modelo", "estado", "cstat", "esperado"),
    [
        ("nfce", "rejeitado", "120", "situacao_incerta"),
        ("nfe", "rejeitado", "120", "situacao_incerta"),
        ("nfe", "rejeitado", "104", "situacao_incerta"),
        ("nfe", "rejeitado", "999", "rejeitado"),
        ("nfe", "erro_envio", "120", "erro_envio"),
        ("nfe", "rejeitado", None, "rejeitado"),
        ("cte", "rejeitado", "120", "rejeitado"),
        ("mdfe", "rejeitado", "100", "rejeitado"),
        ("nfcom", "rejeitado", "120", "rejeitado"),
    ],
)
def test_estado_vigente(modelo: str, estado: str, cstat: str | None, esperado: str) -> None:
    registro = DocumentoV2(
        modelo=modelo, estado=estado, rejeicao={"cStat": cstat} if cstat else None
    )
    assert estado_vigente(registro) == esperado


@pytest.mark.parametrize(
    ("modelo", "cstat", "volta"),
    [("65", "120", True), ("55", "100", True), ("65", "999", False), ("57", "120", False)],
)
def test_linha_rejeitada_com_autorizacao_volta_a_consulta(
    modelo: str, cstat: str, volta: bool
) -> None:
    linha = DocumentoContingencia(
        modelo=modelo, status="rejeitada", ultimo_cstat=cstat, autorizador="normal", tp_emis="9"
    )
    assert estado_da_linha(linha) == ("em_contingencia" if volta else "rejeitado")
    assert (rejeicao_da_linha(linha) is None) is volta


@pytest.mark.parametrize(
    ("cstat", "autorizada", "cancelada", "esperado", "trilha", "metrica"),
    [
        ("120", False, False, True, "sem_confirmacao", "ambigua"),
        ("104", False, False, True, "sem_confirmacao", "ambigua"),
        ("120", True, False, False, "autorizada", "autorizada"),
        ("120", False, True, False, "cancelada", "rejeitada"),
        ("204", False, False, False, "rejeitada", "rejeitada"),
        ("999", False, False, False, "rejeitada", "rejeitada"),
    ],
)
def test_sem_prova(
    cstat: str, autorizada: bool, cancelada: bool, esperado: bool, trilha: str, metrica: str
) -> None:
    campos = dict.fromkeys(ResultadoEmissao.__dataclass_fields__)
    campos.update(cstat=cstat, autorizada=autorizada, cancelada=cancelada)
    resultado = ResultadoEmissao(**campos)
    assert resultado.sem_prova is esperado
    assert nfe_emissao.desfecho_da_emissao(resultado) == trilha
    assert nfe_emissao.desfecho_na_metrica(resultado) == metrica


@pytest.mark.parametrize(
    ("documento", "invalido"), [("nfe", False), ("nfce", False), ("cte", True), ("mdfe", True)]
)
def test_o_impresso_so_aceita_120_na_nfe_e_na_nfce(documento: str, invalido: bool) -> None:
    impressos = comum.avisos_sem_valor_fiscal(
        documento, ambiente="1", status="120", protocolo="152260000000001"
    )
    assert any(comum.TEXTO_INVALIDO in aviso for aviso in impressos) is invalido
