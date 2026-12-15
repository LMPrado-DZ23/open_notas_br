"""Propriedades de dinheiro (arredondamento, soma dos itens e total) e do QR Code da NFC-e.

Dinheiro (`app.nfe.totais`, MOC 7.0 Anexo I grupo W e NT 2023.004 W16-10; `app.contrato_v2.pedido`):

- `arredonda_par` é o arredondamento da ABNT NBR 5891: o inteiro mais próximo, empate para o par, nunca mais de
  meio centavo de distância;
- o `vNF` do `ICMSTot` é a soma do `vItem` (VB01-10) de cada item, menos o `vProd` dos itens que não compõem o
  total (`indTot=0`), e não depende da ordem dos itens; `vProd`, `vDesc`, `vFrete`, `vSeg`, `vOutro`, `vBC` e
  `vICMS` são somas exatas, sem arredondamento no meio;
- `vNFTot` é a soma exata do `vItem` informado.

QR Code (`app.nfe.qrcode`, Manual DANFE NFC-e/QR Code v6.0):

- o v3 on-line e o v2 levam a chave e o ambiente que receberam, nessa ordem, depois de `?p=`;
- o hash do v2 é determinístico, tem 40 hexadecimais maiúsculos e muda quando muda o CSC;
- o payload off-line tem sete campos, o dia com dois dígitos e o valor com duas casas, igual ao valor arredondado;
- chave que não tem 44 dígitos ASCII e ambiente fora de `1`/`2` são recusados com `ErroQrCodeNfce`.
"""

from __future__ import annotations

import random
import string
from decimal import ROUND_HALF_EVEN, Decimal
from urllib.parse import urlsplit

import pytest
from app.contrato_v2.pedido import arredonda_par
from app.nfe import totais
from app.nfe.qrcode import (
    ErroQrCodeNfce,
    hash_online_v2,
    montar_offline_v3,
    montar_online_v2,
    montar_online_v3,
    montar_payload_offline_v3,
)
from hypothesis import assume, example, given
from hypothesis import strategies as st

CENTAVOS = st.integers(min_value=0, max_value=10**11)


def reais(centavos: int) -> Decimal:
    return Decimal(centavos).scaleb(-2)


VALOR = CENTAVOS.map(reais)
TALVEZ_VALOR = st.one_of(st.none(), VALOR)


class TestArredondamento:
    @given(st.decimals(min_value=-(10**12), max_value=10**12, places=6))
    @example(Decimal("0.5"))
    @example(Decimal("1.5"))
    @example(Decimal("2.5"))
    @example(Decimal("-2.5"))
    def test_inteiro_mais_proximo_empate_para_o_par(self, valor: Decimal) -> None:
        inteiro = arredonda_par(valor)
        distancia = abs(valor - inteiro)
        assert distancia <= Decimal("0.5")
        if distancia == Decimal("0.5"):
            assert inteiro % 2 == 0
        assert inteiro == int(valor.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))

    @given(st.integers(-(10**12), 10**12))
    def test_inteiro_fica_como_esta(self, inteiro: int) -> None:
        assert arredonda_par(Decimal(inteiro)) == inteiro

    @given(st.integers(1, 10**7), st.integers(1, 10**8))
    def test_vprod_de_quantidade_inteira_e_exato(
        self, quantidade: int, unitario_cents: int
    ) -> None:
        """`vProd = qCom x vUnCom` (MOC I11): quantidade inteira e unitário em centavos não arredondam."""
        assert arredonda_par(Decimal(quantidade) * reais(unitario_cents) * 100) == (
            quantidade * unitario_cents
        )


@st.composite
def itens(draw: st.DrawFn) -> dict[str, object]:
    prod: dict[str, object] = {
        "vProd": draw(VALOR),
        "indTot": draw(st.sampled_from(["1", "1", "1", "0"])),
        "CFOP": draw(st.sampled_from(["5102", "6102", "5405"])),
    }
    for campo in ("vDesc", "vFrete", "vSeg", "vOutro"):
        valor = draw(TALVEZ_VALOR)
        if valor is not None:
            prod[campo] = valor
    imposto: dict[str, object] = {
        "ICMS": {"ICMS00": {"orig": "0", "CST": "00", "vBC": draw(VALOR), "vICMS": draw(VALOR)}}
    }
    ipi = draw(TALVEZ_VALOR)
    if ipi is not None:
        imposto["IPI"] = {"IPITrib": {"vIPI": ipi}}
    det: dict[str, object] = {"prod": prod, "imposto": imposto}
    v_item = draw(TALVEZ_VALOR)
    if v_item is not None:
        det["vItem"] = v_item
    return det


def _icms_tot(det: list[dict[str, object]]) -> dict[str, object]:
    grupo = totais.calcular(det).grupo["ICMSTot"]
    assert isinstance(grupo, dict)
    return grupo


class TestTotais:
    @given(st.lists(itens(), min_size=1, max_size=12))
    def test_vnf_e_a_soma_do_vitem_dos_itens(self, det: list[dict[str, object]]) -> None:
        fora_do_total = sum(
            (
                totais.caminho(d, "prod", "vProd")
                for d in det
                if totais.caminho(d, "prod", "indTot") == "0"
            ),
            Decimal(0),
        )
        soma_itens = sum((totais.valor_item(d) for d in det), Decimal(0))
        assert _icms_tot(det)["vNF"] == soma_itens - fora_do_total

    @given(st.lists(itens(), min_size=1, max_size=12))
    def test_somas_sao_exatas(self, det: list[dict[str, object]]) -> None:
        total = _icms_tot(det)
        prods = [d["prod"] for d in det]

        def soma(campo: str, de: list[dict[str, object]]) -> Decimal:
            return sum((Decimal(str(p.get(campo, 0))) for p in de), Decimal(0))

        no_total = [p for p in prods if p["indTot"] == "1"]
        assert total["vProd"] == soma("vProd", no_total)
        for campo in ("vDesc", "vFrete", "vSeg", "vOutro"):
            assert total[campo] == soma(campo, prods)
        icms = [d["imposto"]["ICMS"]["ICMS00"] for d in det]
        assert total["vBC"] == sum((i["vBC"] for i in icms), Decimal(0))
        assert total["vICMS"] == sum((i["vICMS"] for i in icms), Decimal(0))
        # Somas de valores com duas casas continuam com duas casas: nada foi arredondado no caminho.
        for campo in ("vProd", "vNF", "vBC", "vICMS"):
            assert -total[campo].as_tuple().exponent <= 2

    @given(st.lists(itens(), min_size=1, max_size=12), st.randoms(use_true_random=False))
    def test_ordem_dos_itens_nao_muda_o_total(
        self, det: list[dict[str, object]], aleatorio: random.Random
    ) -> None:
        embaralhado = list(det)
        aleatorio.shuffle(embaralhado)
        assert totais.calcular(det).grupo == totais.calcular(embaralhado).grupo

    @given(st.lists(itens(), min_size=1, max_size=12))
    def test_vnftot_e_a_soma_do_vitem_informado(self, det: list[dict[str, object]]) -> None:
        informados = [d["vItem"] for d in det if "vItem" in d]
        grupo = totais.calcular(det).grupo
        if informados:
            assert grupo["vNFTot"] == sum(informados, Decimal(0))
        else:
            assert "vNFTot" not in grupo

    def test_valor_nao_decimal_nunca_vira_zero(self) -> None:
        with pytest.raises(TypeError):
            totais.calcular([{"prod": {"vProd": 10.5, "indTot": "1"}, "imposto": {"ICMS": {}}}])


DIGITOS = st.text(alphabet=string.digits, min_size=44, max_size=44)
AMBIENTE = st.sampled_from(["1", "2"])
URL_BASE = st.sampled_from(
    [
        "https://www.sefaz.exemplo.gov.br/nfce/qrcode",
        "https://www.sefaz.exemplo.gov.br/nfce/qrcode?p=",
        "http://homologacao.exemplo.gov.br/qrcode?",
    ]
)
CSC = st.text(
    alphabet=st.characters(categories=["L", "N"], max_codepoint=0x7F), min_size=1, max_size=36
)


def _parametros(url: str) -> list[str]:
    partes = urlsplit(url)
    assert partes.query.startswith("p=")
    return partes.query[2:].split("|")


class TestQrCode:
    @given(DIGITOS, AMBIENTE, URL_BASE)
    def test_online_v3_leva_chave_versao_e_ambiente(
        self, chave: str, ambiente: str, base: str
    ) -> None:
        url = montar_online_v3(chave=chave, ambiente=ambiente, url_base=base)
        assert _parametros(url) == [chave, "3", ambiente]
        assert url.count("?") == 1

    @given(DIGITOS, AMBIENTE, st.integers(1, 999999).map(str), CSC, CSC, URL_BASE)
    def test_online_v2_hash_deterministico_e_depende_do_csc(
        self, chave: str, ambiente: str, id_csc: str, csc: str, outro_csc: str, base: str
    ) -> None:
        um = hash_online_v2(chave=chave, ambiente=ambiente, id_csc=id_csc, csc=csc)
        assert um == hash_online_v2(chave=chave, ambiente=ambiente, id_csc=id_csc, csc=csc)
        assert len(um) == 40 and all(c in "0123456789ABCDEF" for c in um)
        if outro_csc != csc:
            assert um != hash_online_v2(
                chave=chave, ambiente=ambiente, id_csc=id_csc, csc=outro_csc
            )
        url = montar_online_v2(
            chave=chave, ambiente=ambiente, id_csc=id_csc, csc=csc, url_base=base
        )
        # Os cinco parâmetros do leiaute, e só eles: o CSC entra no hash, nunca na URL.
        assert _parametros(url) == [chave, "2", ambiente, id_csc, um]

    @given(
        DIGITOS,
        AMBIENTE,
        st.integers(1, 31),
        st.decimals(min_value=0, max_value=Decimal("9999999999999.99"), places=4),
        st.sampled_from([("", ""), ("1", "12345678901"), ("2", "12345678000195"), ("3", "")]),
    )
    def test_payload_offline_tem_sete_campos_e_o_valor_arredondado(
        self,
        chave: str,
        ambiente: str,
        dia: int,
        valor: Decimal,
        destinatario: tuple[str, str],
    ) -> None:
        arredondado = valor.quantize(Decimal("0.01"))
        assume(arredondado <= Decimal("9999999999999.99"))
        tipo, documento = destinatario
        payload = montar_payload_offline_v3(
            chave=chave,
            ambiente=ambiente,
            dia_emissao=dia,
            valor_total=valor,
            tipo_destinatario=tipo,
            destinatario=documento,
        )
        campos = payload.split("|")
        assert campos == [chave, "3", ambiente, f"{dia:02d}", f"{arredondado:.2f}", tipo, documento]
        assert Decimal(campos[4]) == arredondado
        url = montar_offline_v3(
            chave=chave,
            ambiente=ambiente,
            dia_emissao=dia,
            valor_total=valor,
            assinatura="QVNTSU5BVFVSQQ==",
            url_base="https://www.sefaz.exemplo.gov.br/nfce/qrcode",
            tipo_destinatario=tipo,
            destinatario=documento,
        )
        assert _parametros(url) == [*campos, "QVNTSU5BVFVSQQ=="]

    @given(st.text(max_size=50), st.text(max_size=3))
    @example("\uff13" * 44, "2")
    @example("1" * 44, " 2")
    def test_chave_ou_ambiente_invalido_e_recusado(self, chave: str, ambiente: str) -> None:
        valida = len(chave) == 44 and chave.isascii() and chave.isdigit() and ambiente in {"1", "2"}
        if valida:
            assert montar_online_v3(chave=chave, ambiente=ambiente, url_base="https://x.gov.br/q")
            return
        with pytest.raises(ErroQrCodeNfce):
            montar_online_v3(chave=chave, ambiente=ambiente, url_base="https://x.gov.br/q")
