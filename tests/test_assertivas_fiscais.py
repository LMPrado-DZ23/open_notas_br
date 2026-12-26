"""Asserções que quebram quando a regra fiscal enfraquece.

Cada teste aqui é um **pino**, não uma reexibição do código: ele afirma o valor/estrutura que o leiaute
oficial exige, e falha se alguém trocar o algoritmo, ignorar um item na soma, aceitar XML sem assinatura,
mudar o DV ou deixar de emitir `finNFSe`/`indDest` no leiaute NT 009.

Aceite desta fase: cada teste foi verificado por **mutação** — a regra foi revertida de propósito, o teste
falhou, e a regra foi restaurada. O comentário no topo de cada caso diz qual mutação derruba o teste.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.cte.transmissao import enviar as enviar_cte
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import Destinatario, Emitente, Item, NotaFiscal
from app.nfe.gerador import gerar_nfe
from app.nfse.constants import FUSO_BR
from app.nfse.dps import DpsInput, Ibscbs, Prestador, Tomador, dps_para_bytes
from app.nfse.signer import assinar_bytes
from lxml import etree

from notasbr.chave import calcular_dv
from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
URI_RSA_SHA1 = f"{NS_DSIG}rsa-sha1"
URI_RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
URI_SHA1 = f"{NS_DSIG}sha1"
URI_SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"

EMITENTE = Emitente(
    cnpj="11222333000181",
    nome="Emitente Teste",
    ie="1234567890",
    crt="3",
    logradouro="Rua A",
    numero="1",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)
DESTINATARIO = Destinatario(
    documento="11144477735",
    ind_ie_dest="9",
    nome="Consumidor Teste",
    logradouro="Rua B",
    numero="2",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)


def _item(codigo: str, valor: Decimal) -> Item:
    return Item(
        codigo=codigo,
        **ITEM_DOMINIO,
        descricao=f"Produto {codigo}",
        ncm="12345678",
        cfop="5102",
        unidade="UN",
        quantidade=Decimal("1"),
        valor_unitario=valor,
        valor_total=valor,
        cst="00",
    )


def _certificado():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA)


def test_dv_da_chave_de_44_posicoes_bate_o_vetor_e_muda_com_a_base() -> None:
    """Mutação que derruba: retornar DV fixo, ou inverter o peso do módulo 11.

    A chave de 44 posições é o endereço do documento no fisco; DV errado é rejeição garantida. Aqui o
    valor de um vetor conhecido fica preso, e uma base alterada em um dígito precisa produzir outro DV —
    é o que separa "calcula" de "devolve constante".
    """
    base = "5226071122233300018155001000000001112345678"
    assert len(base) == 43

    assert calcular_dv(base) == "4"

    mutada = base[:42] + ("0" if base[42] != "0" else "1")
    assert calcular_dv(mutada) != calcular_dv(base)


def test_total_da_nfe_e_a_soma_dos_itens() -> None:
    """Mutação que derruba: usar o valor do primeiro item, ou ignorar um item no laço de soma.

    Três itens com valores distintos: qualquer soma que não percorra todos dá outro total.
    """
    valores = [Decimal("10.00"), Decimal("20.00"), Decimal("30.50")]
    nota = NotaFiscal(
        numero=1,
        serie=1,
        **NOTA_DOMINIO,
        emitente=EMITENTE,
        destinatario=DESTINATARIO,
        itens=[_item(f"SKU-{i}", valor) for i, valor in enumerate(valores, start=1)],
        ambiente="2",
    )
    xml = etree.fromstring(gerar_nfe(nota))
    ns = "{http://www.portalfiscal.inf.br/nfe}"
    total = xml.find(f"{ns}infNFe/{ns}total/{ns}ICMSTot")

    esperado = sum(valores)
    assert total is not None
    assert Decimal(total.findtext(f"{ns}vProd")) == esperado
    assert Decimal(total.findtext(f"{ns}vNF")) == esperado


async def test_transporte_recusa_xml_sem_assinatura() -> None:
    """Mutação que derruba: remover a guarda `b"<Signature" not in ...` de `app/cte/transmissao.py`.

    A SEFAZ recusa CT-e sem assinatura; recusar antes da rede é o que impede a viagem inútil. O teste
    passa um cliente que **não** deve ser chamado: se a guarda cair, ele é chamado e o teste falha.
    """

    class ClienteQueNaoDeveSerChamado:
        async def chamar(self, **_kwargs: object) -> None:  # pragma: no cover - só se a guarda cair
            raise AssertionError("transporte foi chamado com XML sem assinatura")

    with pytest.raises(ValueError, match="assinado"):
        await enviar_cte(
            ClienteQueNaoDeveSerChamado(),  # type: ignore[arg-type]
            url="https://exemplo.invalido/cte",
            cte_assinado=b"<CTe xmlns='http://www.portalfiscal.inf.br/cte'></CTe>",
        )


def test_algoritmos_de_assinatura_sao_fixos_por_documento() -> None:
    """Mutação que derruba: trocar RSA-SHA1 por SHA-256 na NF-e (ou o inverso na DPS).

    O leiaute da NF-e 4.00 exige RSA-SHA1; a DPS da NFS-e usa RSA-SHA256. Trocar "para modernizar" ou
    "para padronizar" gera rejeição de assinatura — por isso o algoritmo é asserção, não estilo.
    """
    certificado = _certificado()

    nota = NotaFiscal(
        numero=7,
        serie=1,
        **NOTA_DOMINIO,
        emitente=EMITENTE,
        destinatario=DESTINATARIO,
        itens=[_item("SKU-1", Decimal("100.00"))],
        ambiente="2",
    )
    nfe_assinada = etree.fromstring(assinar_nfe(gerar_nfe(nota), certificado))
    nfe_metodo = nfe_assinada.find(f".//{{{NS_DSIG}}}SignatureMethod")
    nfe_digest = nfe_assinada.find(f".//{{{NS_DSIG}}}DigestMethod")
    assert nfe_metodo is not None and nfe_metodo.get("Algorithm") == URI_RSA_SHA1
    assert nfe_digest is not None and nfe_digest.get("Algorithm") == URI_SHA1

    dps = dps_para_bytes(_dps_nt009())
    dps_assinada = etree.fromstring(assinar_bytes(dps, certificado))
    dps_metodo = dps_assinada.find(f".//{{{NS_DSIG}}}SignatureMethod")
    dps_digest = dps_assinada.find(f".//{{{NS_DSIG}}}DigestMethod")
    assert dps_metodo is not None and dps_metodo.get("Algorithm") == URI_RSA_SHA256
    assert dps_digest is not None and dps_digest.get("Algorithm") == URI_SHA256


def _dps_nt009() -> DpsInput:
    """DPS no leiaute NT 009: produção a partir de 01/12/2026, com o grupo IBS/CBS declarado."""
    from app.db.models.enums import AmbienteFiscal

    return DpsInput(
        ambiente=AmbienteFiscal.PRODUCAO,
        c_mun_emissor="3550308",
        serie=1,
        n_dps=1,
        dh_emi=datetime(2026, 12, 1, 10, 0, tzinfo=FUSO_BR),
        prestador=Prestador(documento="11222333000181"),
        tomador=Tomador(nome="Tomador de Teste", documento="11144477735"),
        c_trib_nac="010701",
        x_desc_serv="Servico de teste",
        valor=Decimal("10.00"),
        ibscbs=Ibscbs(c_ind_op="010101", c_class_trib="000001", c_nbs="115011000"),
    )


def test_dps_nt009_emite_finnfse_e_inddest() -> None:
    """Mutação que derruba: remover `_sub(grupo, "finNFSe", "0")` ou parar de emitir `indDest`.

    O leiaute NT 009 move `finNFSe` para `infDPS` e exige `indDest` no grupo IBS/CBS. Faltando qualquer
    um, a DPS não valida no XSD oficial — por isso os dois são asserção explícita, não detalhe.
    """
    xml = etree.fromstring(dps_para_bytes(_dps_nt009()))

    fin_nfse = xml.find(".//{*}finNFSe")
    ind_dest = xml.find(".//{*}indDest")
    assert fin_nfse is not None, "leiaute NT 009 exige finNFSe dentro de infDPS"
    assert fin_nfse.text == "0"
    assert ind_dest is not None, "grupo IBS/CBS exige indDest"
    assert ind_dest.text == "0", "sem o grupo dest, o destinatário é o próprio tomador"
