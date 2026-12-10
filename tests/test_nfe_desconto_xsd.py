"""Regressão: NF-e com desconto no item passa no XSD 4.00 (`vDesc` depois de `vUnTrib`).

Antes, o gerador escrevia `vDesc` logo depois de `vProd`; o schema exige `cEANTrib`, `uTrib`, `qTrib` e
`vUnTrib` antes. Toda NF-e com desconto era recusada na validação — inclusive pelas rotas v1.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfe.assinatura import assinar_nfe
from app.nfe.gerador import gerar_nfe
from app.nfe.pedido import PedidoNfeIn, montar_nota
from app.nfe.validacao import ErroValidacaoNFe, validar_xsd
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import PEDIDO

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _xml(desconto: str) -> bytes:
    corpo = {**PEDIDO, "itens": [{**PEDIDO["itens"][0], "desconto": desconto}]}
    nota = montar_nota(PedidoNfeIn.model_validate(corpo))
    return assinar_nfe(gerar_nfe(nota), CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()))


def test_nfe_com_desconto_passa_no_xsd_com_vdesc_depois_de_vuntrib() -> None:
    assinado = _xml("1.00")
    validar_xsd(assinado)
    prod = etree.fromstring(assinado).find(f".//{NS}prod")
    tags = [filho.tag.removeprefix(NS) for filho in prod]
    assert tags.index("vDesc") == tags.index("vUnTrib") + 1


def test_controle_negativo_vdesc_na_posicao_antiga_e_recusado() -> None:
    """Controle negativo: o mesmo XML com `vDesc` logo após `vProd` falha no schema."""
    raiz = etree.fromstring(_xml("1.00"))
    prod = raiz.find(f".//{NS}prod")
    vdesc = prod.find(f"{NS}vDesc")
    prod.remove(vdesc)
    prod.insert([f.tag for f in prod].index(f"{NS}vProd") + 1, vdesc)
    with pytest.raises(ErroValidacaoNFe):
        validar_xsd(etree.tostring(raiz))
