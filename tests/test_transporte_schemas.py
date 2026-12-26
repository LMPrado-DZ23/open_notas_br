"""Schemas de entrada de CT-e e MDF-e: validação de borda antes do gerador.

Passo 1 de 5 da exposição na API (auditoria §25). O gerador já recusa dados inválidos, mas
lança `ValueError`; a borda HTTP precisa de 422 com mensagem de campo. Estes testes cobrem a
conversão e as recusas — não a rota, que ainda não existe.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.cte import PapelTomador
from app.cte.schemas import CTeIn, PessoaIn
from app.mdfe.schemas import MDFeIn
from pydantic import ValidationError

from notasbr.chave import montar_chave
from tests.cte_comum import CHAVE as CHAVE_CTE
from tests.cte_comum import pedido as pedido_cte
from tests.cte_comum import pessoa
from tests.mdfe_comum import modal_minimo

CHAVE = CHAVE_CTE
CHAVE_MDFE = montar_chave(
    c_uf="52",
    aamm="2611",
    cnpj="11222333000181",
    modelo="58",
    serie="1",
    numero="1",
    tp_emis="1",
    c_nf="23456789",
)


def chave_nfe(numero: int) -> str:
    """NF-e relacionada: do mês da emissão, com dígito válido (MOC MDF-e, F37; NT MDF-e 2024.001, F37a)."""
    return montar_chave(
        c_uf="52", aamm="2611", cnpj="11222333000181", modelo="55", serie="1", numero=str(numero),
        tp_emis="1", c_nf="12345678",
    )  # fmt: skip


CHAVE_DOC, CHAVE_DOC_2 = chave_nfe(1), chave_nfe(2)


def cte(**extra) -> dict:
    """Pedido completo do CT-e (`tests.cte_comum.pedido`); mantido aqui porque as rotas o importam deste módulo."""
    return pedido_cte(**extra)


class TestCTeIn:
    def test_converte_para_dominio(self) -> None:
        dados = CTeIn(**cte()).para_dominio(ambiente="2")
        assert dados.chave == CHAVE
        assert dados.papel_tomador is PapelTomador.DESTINATARIO
        assert dados.emitente.cnpj == "11222333000181"
        assert dados.cfop == "6353"
        assert dados.carga.valor == Decimal("5000.00")

    def test_nao_aceita_tenant_no_corpo(self) -> None:
        # Regra dura do projeto: tenant vem da API key. O schema não tem o campo — provar isso
        # evita que alguém o adicione "para facilitar" no futuro.
        assert "tenant_id" not in CTeIn.model_fields
        with pytest.raises(ValidationError, match="Extra inputs"):
            CTeIn(**cte(tenant_id="x"))

    def test_cnpj_com_letra_no_dv_recusa(self) -> None:
        # NT 2025.001 §4: letra só nas 12 primeiras posições; o DV continua numérico.
        with pytest.raises(ValidationError, match="CNPJ deve ter 14 posições"):
            CTeIn(**cte(remetente=pessoa("R", cnpj="1122233300018X")))

    def test_cnpj_alfanumerico_aceito_e_normalizado(self) -> None:
        emitente = {**cte()["emitente"], "cnpj": "12abc34501de35"}
        dados = CTeIn(**cte(emitente=emitente)).para_dominio(ambiente="2")
        assert dados.emitente.cnpj == "12ABC34501DE35"

    def test_chave_curta_recusa(self) -> None:
        with pytest.raises(ValidationError):
            CTeIn(**cte(chave="123"))

    def test_chave_de_outro_modelo_recusa(self) -> None:
        from tests.cte_comum import CHAVE_NFE

        with pytest.raises(ValidationError, match="modelo diferente de 57"):
            CTeIn(**cte(chave=CHAVE_NFE))

    def test_chave_com_dv_errado_recusa(self) -> None:
        with pytest.raises(ValidationError, match="dígito verificador"):
            CTeIn(**cte(chave=CHAVE[:-1] + ("0" if CHAVE[-1] != "0" else "1")))

    def test_chave_de_documento_invalida_recusa(self) -> None:
        with pytest.raises(ValidationError, match="pattern"):
            CTeIn(**cte(chaves_documentos=["curta"]))

    def test_valor_zero_recusa(self) -> None:
        with pytest.raises(ValidationError):
            CTeIn(**cte(valor_total="0"))

    def test_papel_tomador_invalido_recusa(self) -> None:
        with pytest.raises(ValidationError):
            CTeIn(**cte(papel_tomador="9"))

    def test_pessoa_exige_um_documento(self) -> None:
        with pytest.raises(ValidationError, match="exatamente um documento"):
            PessoaIn(**pessoa("SEM DOCUMENTO", cnpj=None))
        with pytest.raises(ValidationError, match="exatamente um documento"):
            PessoaIn(**pessoa("DOIS", cpf="11144477735"))

    def test_numero_e_chave_podem_ser_omitidos_para_numeracao_do_motor(self) -> None:
        modelo = CTeIn(**cte(numero=None, chave=None))
        with pytest.raises(ValueError, match="preenchidos"):
            modelo.para_dominio(ambiente="2")

    def test_autorizado_ao_xml_so_cnpj_ou_cpf(self) -> None:
        with pytest.raises(ValidationError, match="autorizado ao XML"):
            CTeIn(**cte(autorizados_xml=["123"]))


class TestMDFeIn:
    def base(self, **extra) -> dict:
        dados = {
            "numero": 1,
            "serie": 1,
            "chave": CHAVE_MDFE,
            "emitente": {
                "cnpj": "11222333000181",
                "nome": "EMPRESA TESTE",
                "ie": "123456789",
                "municipio_ibge": "5208707",
                "municipio": "GOIANIA",
                "uf": "GO",
                "logradouro": "RUA A",
                "numero": "S/N",
                "bairro": "CENTRO",
            },
            "uf_inicio": "GO",
            "uf_fim": "GO",
            "municipios_carregamento": [{"codigo_ibge": "5208707", "nome": "GOIANIA"}],
            "valor_carga": "1000.00",
            "peso": "10.00",
            "data_emissao": "2026-11-26T12:00:00",
            "descargas": [{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_nfe": [CHAVE_DOC]}],
            "modal_rodoviario": modal_minimo(),
            # Carga própria relaciona NF-e (MOC, F15) e não cai nas regras de prestador (seguro, produto, CIOT).
            "tipo_emitente": "2",
        }
        dados.update(extra)
        return dados

    @pytest.mark.parametrize(
        ("campo", "ruim", "bom"), [("uf", "XX", "GO"), ("bairro", "A", "AB")], ids=["uf", "bairro"]
    )
    def test_endereco_do_emitente_recusado_na_entrada(
        self, campo: str, ruim: str, bom: str
    ) -> None:
        """UF que não existe não chega à chave (`cUF`), e o bairro tem de 2 a 60 caracteres no `enderEmit` do XSD."""
        base = self.base()
        with pytest.raises(ValidationError) as erro:
            MDFeIn(**{**base, "emitente": {**base["emitente"], campo: ruim}})
        assert [item["loc"] for item in erro.value.errors()] == [("emitente", campo)]
        aceito = MDFeIn(**{**base, "emitente": {**base["emitente"], campo: bom}})
        assert getattr(aceito.emitente, campo) == bom

    def test_converte_para_dominio(self) -> None:
        dados = MDFeIn(**self.base()).para_dominio(ambiente="2")
        assert dados.ambiente == "2"
        assert dados.emitente.cnpj == "11222333000181"
        assert dados.descargas[0].chaves_nfe == (CHAVE_DOC,)

    def test_nao_aceita_tenant_no_corpo(self) -> None:
        assert "tenant_id" not in MDFeIn.model_fields

    def test_numero_e_chave_podem_ser_omitidos_para_numeracao_do_motor(self) -> None:
        modelo = MDFeIn(**self.base(numero=None, chave=None))
        with pytest.raises(ValueError, match="preenchidos"):
            modelo.para_dominio(ambiente="2")

    def test_sem_descarga_recusa(self) -> None:
        with pytest.raises(ValidationError):
            MDFeIn(**self.base(descargas=[]))

    def test_descarga_sem_chave_recusa(self) -> None:
        with pytest.raises(ValidationError):
            MDFeIn(
                **self.base(
                    descargas=[{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_nfe": []}]
                )
            )

    def test_chave_de_nfe_invalida_recusa(self) -> None:
        with pytest.raises(ValidationError, match="44 dígitos"):
            MDFeIn(
                **self.base(
                    descargas=[{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_nfe": ["x"]}]
                )
            )


class TestRoundTripComGerador:
    """Prova que o schema alimenta o gerador de verdade — não é DTO decorativo."""

    def test_cte_do_schema_gera_xml_valido(self) -> None:
        from app.certificates.cofre import CertificadoA1
        from app.cte.gerador import gerar_assinado

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        cert = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        dados = CTeIn(**cte(data_emissao=datetime(2026, 11, 26, 12, 0))).para_dominio(ambiente="2")
        xml = gerar_assinado(dados, cert)
        assert b"Signature" in xml

    def test_mdfe_do_schema_gera_xml_valido(self) -> None:
        from app.certificates.cofre import CertificadoA1
        from app.mdfe.gerador import gerar_assinado

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        cert = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        bruto = TestMDFeIn().base(
            valor_carga=Decimal("1000.00"), data_emissao=datetime(2026, 11, 26, 12, 0)
        )
        dados = MDFeIn(**bruto).para_dominio(ambiente="2")
        xml = gerar_assinado(dados, cert)
        assert b"Signature" in xml
