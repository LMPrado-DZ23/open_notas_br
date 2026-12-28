"""Achados da revisão do PR #174: destinatário sem nome (P2-a) e número sem unidade em grupo livre (P2-b)."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.contrato_v2 import regras_combustivel
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe import leiaute
from app.nfe.assinatura import assinar_nfe
from app.nfe.validacao import validar_xsd
from app.rtc import nfe as rtc_nfe
from lxml import etree

from tests import nfe_conteudo_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "{http://www.portalfiscal.inf.br/nfe}"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _recusa(corpo: dict, modelo: str = "55") -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    return exc.value


# ------------------------------------------------------------------ P2-a: campo opcional vazio


@pytest.mark.parametrize(
    "destinatario",
    [
        {"documento": "11144477735"},
        {"documento": c.CNPJ_FORNECEDOR},
        {"idEstrangeiro": "PASS123456"},
    ],
    ids=["cpf", "cnpj", "estrangeiro"],
)
def test_nfce_com_consumidor_sem_nome_gera_xml_valido_no_xsd(destinatario, certificado):
    corpo = c.nfce_pagamentos()
    corpo["destinatario"] = {**destinatario, "indIEDest": "9"}
    xml = c.gerar(corpo, "65")
    validar_xsd(assinar_nfe(xml, certificado))
    dest = etree.fromstring(xml).find(f".//{NS}dest")
    assert dest is not None and dest.find(f"{NS}xNome") is None
    assert dest.find(f"{NS}enderDest") is None


def test_endereco_parcial_e_recusado_com_os_campos_ausentes():
    corpo = c.nfce_pagamentos()
    corpo["destinatario"] = {
        "documento": "11144477735",
        "indIEDest": "9",
        "logradouro": "Rua B",
    }
    erro = _recusa(corpo, "65")
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    tags = {d["tag"] for d in erro.extras["detalhes"]}
    assert {"dest/enderDest/nro", "dest/enderDest/xBairro", "dest/enderDest/UF"} <= tags


# ------------------------------------------------------------------ P2-b: número sem unidade


def _folhas_numericas(alvo: leiaute.Elemento, prefixo: str = "") -> list[tuple[str, str]]:
    """(caminho, tipo) de toda folha numérica (tipo `TDec*` no XSD) abaixo de `alvo`."""
    folhas: list[tuple[str, str]] = []
    for filho in leiaute.filhos(alvo.conteudo):
        caminho = f"{prefixo}{filho.nome}"
        if filho.conteudo is not None:
            folhas += _folhas_numericas(filho, f"{caminho}/")
        elif filho.simples is not None and filho.simples.nome.startswith("TDec"):
            folhas.append((caminho, filho.simples.nome))
    return folhas


GRUPOS_LIVRES = ("gIBSCBSMono", "gCredPresIBSZFM")
FOLHAS = [
    (grupo, caminho, tipo)
    for grupo in GRUPOS_LIVRES
    for caminho, tipo in _folhas_numericas(leiaute.elemento(f"det/imposto/IBSCBS/{grupo}"))
]


def test_lista_de_folhas_vem_do_xsd_e_nao_e_vazia():
    nomes = {caminho.rpartition("/")[2] for _, caminho, _ in FOLHAS}
    assert {"vIBSMono", "vCBSMonoReten", "qBCMono", "vCredPresIBSZFM"} <= nomes


def _arvore(caminho: str, valor: object) -> dict:
    raiz: dict = {}
    atual = raiz
    partes = caminho.split("/")
    for parte in partes[:-1]:
        atual = atual.setdefault(parte, {})
    atual[partes[-1]] = valor
    return raiz


def _com_grupo_livre(grupo: str, arvore: dict) -> dict:
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"][grupo] = arvore
    if grupo == "gIBSCBSMono":
        corpo["itens"][0]["IBSCBS"].pop("gIBSCBS")
        corpo["total"].pop("IBSCBSTot")
    return corpo


@pytest.mark.parametrize(("grupo", "caminho", "tipo"), FOLHAS, ids=[f[1] for f in FOLHAS])
def test_numero_sem_sufixo_de_unidade_e_recusado_em_grupo_livre(grupo, caminho, tipo):
    erro = _recusa(_com_grupo_livre(grupo, _arvore(caminho, "1.00")))
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO
    assert any(caminho.rpartition("/")[2] in str(d.get("campo")) for d in erro.extras["detalhes"])


def _sufixo(tipo: str) -> tuple[str, object]:
    """Unidade do pedido para o tipo do XSD: quantidade (4 casas), percentual ou dinheiro."""
    if tipo.startswith("TDec1104") or tipo.startswith("TDec_1104"):
        return "_dec", "2.0000"
    if tipo.startswith("TDec_0302"):
        return "_ppm", 10000
    return "_cents", 123


def _preencher(alvo: leiaute.Elemento, caminho_alvo: str, prefixo: str = "") -> dict:
    """Árvore mínima válida no XSD até `caminho_alvo`, com os irmãos obrigatórios preenchidos."""
    dados: dict = {}
    for filho in leiaute.filhos(alvo.conteudo):
        caminho = f"{prefixo}{filho.nome}"
        if filho.conteudo is not None:
            if caminho_alvo.startswith(f"{caminho}/"):
                dados[filho.nome] = _preencher(filho, caminho_alvo, f"{caminho}/")
            continue
        if filho.minimo == 0 and caminho != caminho_alvo:
            continue
        sufixo, valor = _sufixo(filho.simples.nome if filho.simples else "")
        dados[f"{filho.nome}{sufixo}"] = valor
    return dados


TOTAL_MONO = {f.nome for f in leiaute.filhos(leiaute.elemento("total/IBSCBSTot/gMono").conteudo)}
MONETARIAS_MONO = [
    caminho
    for grupo, caminho, tipo in FOLHAS
    if grupo == "gIBSCBSMono" and caminho.rpartition("/")[2] in TOTAL_MONO
]


@pytest.mark.parametrize("caminho", MONETARIAS_MONO)
def test_valor_monetario_do_grupo_livre_entra_no_total(caminho, monkeypatch):
    """Propriedade: toda folha do gIBSCBSMono com total homônimo no XSD é somada no IBSCBSTot.gMono.

    Uma folha por vez não faz um grupo monofásico coerente com o cClassTrib (`app.rtc.nfe`, coberto em
    `tests/test_rtc_documentos.py`) nem com as contas dele (`tests/test_nfe_combustivel.py`): aqui só a soma."""
    monkeypatch.setattr(rtc_nfe, "conferir_item", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(regras_combustivel, "conferir", lambda *_args: None)
    mono = _preencher(leiaute.elemento("det/imposto/IBSCBS/gIBSCBSMono"), caminho)
    corpo = _com_grupo_livre("gIBSCBSMono", mono)
    tag = caminho.rpartition("/")[2]
    gmono = {f"{nome}_cents": 0 for nome in sorted(TOTAL_MONO)}
    gmono[f"{tag}_cents"] = 123
    corpo["total"]["IBSCBSTot"] = {"vBCIBSCBS_cents": 0, "gMono": gmono}
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    assert convertido.conteudo.total["IBSCBSTot"]["gMono"][tag] == Decimal("1.23")
    errado = copy.deepcopy(corpo)
    errado["total"]["IBSCBSTot"]["gMono"][f"{tag}_cents"] = 0
    erro = _recusa(errado)
    assert erro.codigo == CodigoErro.TOTAL_DIVERGENTE
    assert erro.extras["detalhes"][0]["tag"] == f"IBSCBSTot/gMono/{tag}"


def test_total_livre_com_numero_sem_unidade_e_recusado():
    corpo = c.com_ibs_cbs()
    corpo["total"]["IBSCBSTot"]["vBCIBSCBS"] = "100.00"
    corpo["total"]["IBSCBSTot"].pop("vBCIBSCBS_cents")
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO
    assert "vBCIBSCBS" in str(erro.extras["detalhes"])
