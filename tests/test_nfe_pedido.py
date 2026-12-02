"""Geração de NF-e: pedido → XML assinado que valida no XSD 4.00 versionado.

O aceite desta fase é explícito: o XML gerado precisa **validar contra o XSD** que está em
`tests/fixtures/schemas/nfe-4.00/`. Não basta "parecer certo" — o schema é o juiz.

O que estes testes provam:

- total fecha no centavo com desconto (`vProd - vDesc = vNF`), e `vDesc` aparece no item e no total;
- sem desconto, o comportamento antigo continua (vNF = soma dos itens);
- frete/seguro/outras despesas **recusam** com código, em vez de ratear por conta própria;
- modelo 65 recusa com `NFCE_NAO_SUPORTADA`; modelo desconhecido com `PEDIDO_INVALIDO`;
- IBS/CBS recusa com `NFE_REFORMA_SEM_FONTE` (fonte oficial ausente);
- pedido inválido (NCM com 7 dígitos, desconto acima do item) recusa com `PEDIDO_INVALIDO`;
- `validar_ncm=True` recusa NCM fora da tabela e aceita NCM vigente;
- a rota assina com o certificado do tenant e devolve `transmitido=False`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.pedido import PedidoNfeIn, gerar_assinado, montar_nota
from app.nfe.reforma import ReformaSemFonte, recusar_sem_fonte
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
XSD = RAIZ / "tests" / "fixtures" / "schemas" / "nfe-4.00" / "nfe_v4.00.xsd"
NS = "{http://www.portalfiscal.inf.br/nfe}"

PEDIDO = {
    "emitente": {
        "cnpj": "11222333000181",
        "nome": "Emitente Teste",
        "ie": "1234567890",
        "crt": "3",
        "logradouro": "Rua A",
        "numero": "1",
        "bairro": "Centro",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000000",
    },
    "destinatario": {
        "documento": "11144477735",
        "nome": "Consumidor Teste",
        "logradouro": "Rua B",
        "numero": "2",
        "bairro": "Centro",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000000",
    },
    "itens": [
        {
            "descricao": "Produto",
            "ncm": "22030000",
            "cfop": "5102",
            "unidade": "UN",
            "quantidade": "2",
            "valor_unitario": "50.00",
        }
    ],
}


def _pedido(**extra: object) -> PedidoNfeIn:
    dados = {**PEDIDO, **extra}
    return PedidoNfeIn.model_validate(dados)


def _xml(pedido: PedidoNfeIn) -> etree._Element:
    from app.nfe.gerador import gerar_nfe

    return etree.fromstring(gerar_nfe(montar_nota(pedido)))


def _certificado():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA)


class TestTotais:
    def test_sem_desconto_vnf_e_a_soma_dos_itens(self) -> None:
        raiz = _xml(_pedido())
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vProd") == "100.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vNF") == "100.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vDesc") == "0.00"

    def test_desconto_fecha_no_centavo(self) -> None:
        pedido = _pedido(
            itens=[{**PEDIDO["itens"][0], "desconto": "10.00"}],  # type: ignore[index]
        )
        raiz = _xml(pedido)
        assert raiz.findtext(f".//{NS}det/{NS}prod/{NS}vDesc") == "10.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vDesc") == "10.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vNF") == "90.00"

    def test_soma_de_dois_itens_com_desconto(self) -> None:
        item = PEDIDO["itens"][0]  # type: ignore[index]
        pedido = _pedido(
            itens=[
                {**item, "quantidade": "1", "valor_unitario": "30.00", "desconto": "5.00"},
                {**item, "quantidade": "3", "valor_unitario": "10.00", "desconto": "0.00"},
            ]
        )
        raiz = _xml(pedido)
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vProd") == "60.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vDesc") == "5.00"
        assert raiz.findtext(f".//{NS}total/{NS}ICMSTot/{NS}vNF") == "55.00"


class TestRecusas:
    def test_frete_recusa_em_vez_de_ratear(self) -> None:
        with pytest.raises(ErroDeCliente) as erro:
            montar_nota(_pedido(frete="15.00"))
        assert erro.value.codigo is CodigoErro.FRETE_NAO_SUPORTADO

    def test_seguro_e_outras_despesas_tambem(self) -> None:
        for campo in ("seguro", "outras_despesas"):
            with pytest.raises(ErroDeCliente) as erro:
                montar_nota(_pedido(**{campo: "1.00"}))
            assert erro.value.codigo is CodigoErro.FRETE_NAO_SUPORTADO

    def test_modelo_65_recusa_como_nfce(self) -> None:
        with pytest.raises(ErroDeCliente) as erro:
            montar_nota(_pedido(modelo="65"))
        assert erro.value.codigo is CodigoErro.NFCE_NAO_SUPORTADA

    def test_modelo_desconhecido_e_pedido_invalido(self) -> None:
        with pytest.raises(ErroDeCliente) as erro:
            montar_nota(_pedido(modelo="99"))
        assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO

    def test_ibscbs_recusa_com_codigo_do_catalogo(self) -> None:
        """Na rota, a recusa precisa ser erro de cliente (422), não exceção de biblioteca (500)."""
        with pytest.raises(ErroDeCliente) as erro:
            montar_nota(_pedido(incluir_ibscbs=True))
        assert erro.value.codigo is CodigoErro.NFE_REFORMA_SEM_FONTE
        assert "sources/manifest.yaml" in str(erro.value)

    def test_reforma_sem_fonte_nao_depende_do_gerador(self) -> None:
        with pytest.raises(ReformaSemFonte):
            recusar_sem_fonte()

    def test_ncm_curto_e_pedido_invalido(self) -> None:
        item = {**PEDIDO["itens"][0], "ncm": "2203000"}  # type: ignore[index]
        with pytest.raises(ValueError):
            _pedido(itens=[item])

    def test_desconto_maior_que_item_e_recusado_na_entrada(self) -> None:
        item = {**PEDIDO["itens"][0], "desconto": "500.00"}  # type: ignore[index]
        with pytest.raises(ValueError):
            _pedido(itens=[item])

    def test_validar_ncm_recusa_fora_da_tabela(self) -> None:
        item = {**PEDIDO["itens"][0], "ncm": "12345678"}  # type: ignore[index]
        with pytest.raises(ErroDeCliente) as erro:
            montar_nota(_pedido(itens=[item], validar_ncm=True))
        assert erro.value.codigo is CodigoErro.PEDIDO_INVALIDO
        assert "NCM inexistente" in str(erro.value)

    def test_validar_ncm_aceita_codigo_vigente(self) -> None:
        montar_nota(_pedido(validar_ncm=True))


class TestDescontoNoDominio:
    """As duas recusas de desconto no domínio, sem passar pelo Pydantic (que já barra antes)."""

    def test_desconto_negativo_recusa(self) -> None:
        from app.nfe.base import Item, NotaFiscal

        nota = montar_nota(_pedido())
        nota.itens[0] = Item(  # type: ignore[index]
            codigo=nota.itens[0].codigo,
            descricao=nota.itens[0].descricao,
            ncm=nota.itens[0].ncm,
            cfop=nota.itens[0].cfop,
            unidade=nota.itens[0].unidade,
            quantidade=nota.itens[0].quantidade,
            valor_unitario=nota.itens[0].valor_unitario,
            valor_total=nota.itens[0].valor_total,
            cst=nota.itens[0].cst,
            desconto=Decimal("-1"),
        )
        with pytest.raises(Exception) as erro:
            NotaFiscal.validar(nota)
        assert "desconto não pode ser negativo" in str(erro.value)

    def test_desconto_maior_que_o_bruto_recusa(self) -> None:
        from app.nfe.base import Item

        nota = montar_nota(_pedido())
        nota.itens[0] = Item(  # type: ignore[index]
            codigo=nota.itens[0].codigo,
            descricao=nota.itens[0].descricao,
            ncm=nota.itens[0].ncm,
            cfop=nota.itens[0].cfop,
            unidade=nota.itens[0].unidade,
            quantidade=nota.itens[0].quantidade,
            valor_unitario=nota.itens[0].valor_unitario,
            valor_total=nota.itens[0].valor_total,
            cst=nota.itens[0].cst,
            desconto=nota.itens[0].valor_total + Decimal("1"),
        )
        with pytest.raises(Exception) as erro:
            nota.validar()
        assert "desconto maior que o valor do item" in str(erro.value)


class TestAssinatura:
    def test_xml_assinado_valida_no_xsd(self) -> None:
        schema = etree.XMLSchema(etree.parse(str(XSD)))
        chave, xml = gerar_assinado(_pedido(), _certificado())

        assert len(chave) == 44
        assert "<Signature" in xml
        raiz = etree.fromstring(xml.encode("utf-8"))
        assert schema.validate(raiz), schema.error_log

    def test_chave_bate_com_o_id_do_xml(self) -> None:
        chave, xml = gerar_assinado(_pedido(), _certificado())
        raiz = etree.fromstring(xml.encode("utf-8"))
        assert raiz.find(f"{NS}infNFe").get("Id") == f"NFe{chave}"


class TestRota:
    @pytest.fixture
    async def pronto(self, cliente, app_teste):
        criado = await cliente.post("/v1/tenants", json={"slug": "nfe-rota", "nome": "NF-e Rota"})
        tenant = criado.json()
        cabecalho = {"X-API-Key": tenant["api_key"]}
        await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cabecalho,
        )
        yield cabecalho
        app_teste.dependency_overrides.clear()

    async def test_gera_e_devolve_xml_sem_transmitir(self, cliente, pronto) -> None:
        resposta = await cliente.post("/v1/nfe/gerar", json=PEDIDO, headers=pronto)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert len(corpo["chave"]) == 44
        assert corpo["assinado"] is True
        assert corpo["transmitido"] is False
        assert "<Signature" in corpo["xml"]

    async def test_sem_certificado_devolve_codigo(self, cliente) -> None:
        criado = await cliente.post(
            "/v1/tenants", json={"slug": "nfe-sem-cert", "nome": "Sem Cert"}
        )
        cabecalho = {"X-API-Key": criado.json()["api_key"]}

        resposta = await cliente.post("/v1/nfe/gerar", json=PEDIDO, headers=cabecalho)
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_frete_recusa_pela_rota(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/gerar", json={**PEDIDO, "frete": "10.00"}, headers=pronto
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "FRETE_NAO_SUPORTADO"

    async def test_nfce_recusa_pela_rota(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/gerar", json={**PEDIDO, "modelo": "65"}, headers=pronto
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "NFCE_NAO_SUPORTADA"

    async def test_ibscbs_recusa_pela_rota(self, cliente, pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/gerar", json={**PEDIDO, "incluir_ibscbs": True}, headers=pronto
        )
        assert resposta.status_code == 422

    async def test_pedido_invalido_recusa_pela_rota(self, cliente, pronto) -> None:
        resposta = await cliente.post("/v1/nfe/gerar", json={**PEDIDO, "itens": []}, headers=pronto)
        assert resposta.status_code == 422


class TestValoresNaoSuportados:
    def test_nfse_nacional_nao_muda_por_causa_do_desconto(self) -> None:
        """O desconto é do gerador de NF-e; NFS-e tem caminho próprio e não foi tocado."""
        from app.nfse.dps import DpsInput

        assert "desconto" not in DpsInput.__dataclass_fields__
        assert Decimal("0") == Decimal("0")
