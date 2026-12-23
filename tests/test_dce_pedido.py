"""Pedido da DC-e (`app.dce.pedido`): conferência sem banco e sem rede, regra por regra do Anexo I e da NT 2024.001.

Cada teste cita a regra e a rejeição que o motor antecipa. O último bloco prova que nenhuma recusa repete CPF, nome
ou endereço do remetente e do destinatário (a DC-e é, na maioria, de pessoa física).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.dce import pedido as p
from pydantic import ValidationError

from tests import dce_comum as c

MOMENTO = datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=-3)))


def _conferir(
    emissor: dict | None = None,
    documento: dict | None = None,
    *,
    momento=MOMENTO,
    ambiente="2",
    papeis=None,
):
    return p.conferir(
        p.EmissorDCeIn.model_validate(emissor or c.emissor()),
        p.DocumentoDCeIn.model_validate(documento or c.documento()),
        dh_emissao=momento,
        ambiente=ambiente,
        papeis=papeis,
    )


def _recusa(emissor=None, documento=None, **kwargs) -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as erro:
        _conferir(emissor, documento, **kwargs)
    return erro.value


def _regras(erro: ErroDeCliente) -> str:
    return json.dumps(erro.extras.get("detalhes"), ensure_ascii=False)


class TestEsquema:
    def test_pedido_minimo_confere_e_soma_o_total(self) -> None:
        assert _conferir().vDC == 5000

    @pytest.mark.parametrize("grupo", ["emit", "dest"])
    def test_um_identificador_por_grupo(self, grupo: str) -> None:
        documento = c.documento()
        documento[grupo]["CNPJ"] = c.CNPJ
        with pytest.raises(ValidationError, match="exatamente um"):
            p.DocumentoDCeIn.model_validate(documento)

    def test_autxml_com_um_identificador(self) -> None:
        with pytest.raises(ValidationError, match="exatamente um"):
            p.AutXmlDCeIn.model_validate({})

    def test_emissao_propria_nao_tem_grupo_d(self) -> None:
        with pytest.raises(ValidationError, match="C02-40"):
            p.EmissorDCeIn.model_validate({"tipo": "emissao_propria", "CNPJ": c.CNPJ})

    @pytest.mark.parametrize(
        ("dados", "mensagem"),
        [
            ({"tipo": "marketplace", "CNPJ": c.CNPJ}, "exige CNPJ e xNome"),
            ({"tipo": "marketplace", "CNPJ": c.CNPJ, "xNome": "MKT LTDA"}, "Site"),
            (
                {"tipo": "transportadora", "CNPJ": c.CNPJ, "xNome": "TR LTDA", "Site": "https://x"},
                "Site",
            ),
        ],
    )
    def test_campos_do_grupo_d_por_emissor(self, dados: dict, mensagem: str) -> None:
        with pytest.raises(ValidationError, match=mensagem):
            p.EmissorDCeIn.model_validate(dados)

    def test_tp_emit_de_cada_emissor_vem_da_nt(self) -> None:
        assert {
            tipo: p.EmissorDCeIn.model_validate(c.emissor(tipo)).tp_emit
            for tipo in ("marketplace", "emissao_propria", "transportadora")
        } == {"marketplace": "1", "emissao_propria": "2", "transportadora": "3"}
        assert p.EmissorDCeIn.model_validate({"tipo": "fisco"}).tp_emit == "0"
        assert p.EmissorDCeIn.model_validate({"tipo": "ect"}).tp_emit == "4"

    def test_id_outros_so_com_os_caracteres_do_anexo(self) -> None:
        documento = c.documento()
        documento["dest"] = {**documento["dest"], "CPF": None, "idOutros": "PASSAPORTE#1"}
        with pytest.raises(ValidationError):
            p.DocumentoDCeIn.model_validate(documento)
        documento["dest"]["idOutros"] = "AB-123/45(X)"
        assert p.DocumentoDCeIn.model_validate(documento).dest.idOutros == "AB-123/45(X)"


class TestEmissores:
    @pytest.mark.parametrize("tipo", ["fisco", "ect"])
    def test_fisco_e_ect_sao_capacidade_indisponivel(self, tipo: str) -> None:
        erro = _recusa({"tipo": tipo})
        assert erro.codigo == "CAPACIDADE_INDISPONIVEL"
        assert "ADR 0030" in _regras(erro)

    def test_emissao_propria_por_cpf_e_c02a_20(self) -> None:
        erro = _recusa({"tipo": "emissao_propria"})
        assert erro.codigo == "REGRA_LEIAUTE" and "C02a-20 (rejeição 407)" in _regras(erro)

    def test_emissao_propria_com_cnpj_confere(self) -> None:
        documento = c.documento()
        documento["emit"] = {**documento["emit"], "CPF": None, "CNPJ": c.CNPJ}
        assert _conferir({"tipo": "emissao_propria"}, documento).vDC == 5000
        emit = p.EmitDCeIn.model_validate(documento["emit"])
        assert (
            p.cnpj_assinante(p.EmissorDCeIn.model_validate({"tipo": "emissao_propria"}), emit)
            == c.CNPJ
        )

    @pytest.mark.parametrize(
        ("tipo", "regra"),
        [("marketplace", "D09-10 (rejeição 270)"), ("transportadora", "D13-10 (rejeição 267)")],
    )
    def test_cnpj_do_grupo_d_com_dv_invalido(self, tipo: str, regra: str) -> None:
        erro = _recusa(c.emissor(tipo, CNPJ="11222333000180"))
        assert regra in _regras(erro)


class TestCnpjComLetras:
    """`TCnpj` `[0-9]{14}` no XSD vigente da DC-e, e a NT Conjunta 2025.001 (p. 4) não a lista: recusa clara."""

    ALFA = "12ABC34501DE35"

    @pytest.mark.parametrize("campo", ["emissor", "emit", "dest", "transp", "autXML"])
    def test_recusado_em_cada_campo_sem_repetir_o_valor(self, campo: str) -> None:
        documento, emissor = c.documento(), c.emissor()
        if campo == "emissor":
            emissor["CNPJ"] = self.ALFA
        elif campo == "transp":
            documento["transp"]["CNPJTransp"] = self.ALFA
        elif campo == "autXML":
            documento["autXML"] = [{"CNPJ": self.ALFA}]
        else:
            documento[campo] = {**documento[campo], "CPF": None, "CNPJ": self.ALFA}
        erro = _recusa(emissor, documento)
        assert erro.codigo == "CNPJ_ALFANUMERICO_NAO_ACEITO"
        detalhes = erro.extras["detalhes"]
        assert len(detalhes) == 1 and detalhes[0]["campo"].startswith(campo)
        assert self.ALFA not in str(erro) and self.ALFA not in str(detalhes)

    def test_a_mascara_do_cnpj_numerico_e_aceita(self) -> None:
        documento = c.documento()
        documento["dest"] = {**documento["dest"], "CPF": None, "CNPJ": "11.444.777/0001-61"}
        assert p.DocumentoDCeIn.model_validate(documento).dest.CNPJ == c.CNPJ_OUTRO
        assert _conferir(documento=documento).vDC == 5000


class TestAplicabilidade:
    """C02-30 (rejeição 812): a DC-e é de não contribuinte; a exceção do MEI é da NT 2024.001 v1.40."""

    def _mei(self, **dest) -> dict:
        documento = c.documento()
        documento["emit"] = {
            **documento["emit"],
            "CPF": None,
            "CNPJ": c.CNPJ_OUTRO,
            "condicao": "mei_consumidor_final",
        }
        documento["dest"].update(dest)
        return documento

    def test_mei_para_consumidor_cpf_depois_da_vigencia_confere(self) -> None:
        depois = datetime(2027, 1, 6, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
        assert _conferir(documento=self._mei(), momento=depois).vDC == 5000

    def test_mei_antes_da_vigencia_do_ambiente_e_recusado(self) -> None:
        # Produção só em 27/01/2027: no dia 26 em produção ainda vale a C02-30 sem exceção.
        dia_26 = datetime(2027, 1, 26, 23, 0, tzinfo=timezone(timedelta(hours=-3)))
        erro = _recusa(documento=self._mei(), momento=dia_26, ambiente="1")
        assert "2027-01-27" in _regras(erro)
        assert _conferir(documento=self._mei(), momento=dia_26, ambiente="2").vDC == 5000

    def test_mei_com_destinatario_cnpj_exige_documento_fiscal(self) -> None:
        depois = datetime(2027, 2, 1, tzinfo=timezone(timedelta(hours=-3)))
        erro = _recusa(documento=self._mei(CPF=None, CNPJ=c.CNPJ_OUTRO), momento=depois)
        assert "consumidor final" in _regras(erro)

    def test_mei_exige_cnpj_do_usuario(self) -> None:
        documento = c.documento()
        documento["emit"]["condicao"] = "mei_consumidor_final"
        depois = datetime(2027, 2, 1, tzinfo=timezone(timedelta(hours=-3)))
        assert "usuário emitente com CNPJ" in _regras(_recusa(documento=documento, momento=depois))

    def test_condicao_e_obrigatoria(self) -> None:
        documento = c.documento()
        del documento["emit"]["condicao"]
        with pytest.raises(ValidationError):
            p.DocumentoDCeIn.model_validate(documento)


class TestPartes:
    @pytest.mark.parametrize(
        ("grupo", "tag", "valor", "regra"),
        [
            ("emit", "CPF", "11144477736", "C02a-10 (rejeição 401)"),
            ("dest", "CPF", "52998224726", "E03-10 (rejeição 237)"),
        ],
    )
    def test_cpf_com_dv_invalido(self, grupo: str, tag: str, valor: str, regra: str) -> None:
        documento = c.documento()
        documento[grupo][tag] = valor
        assert regra in _regras(_recusa(documento=documento))

    @pytest.mark.parametrize(
        ("grupo", "regra"),
        [("emit", "C02-10 (rejeição 207)"), ("dest", "E02-10 (rejeição 208)")],
    )
    def test_cnpj_com_dv_invalido(self, grupo: str, regra: str) -> None:
        documento = c.documento()
        documento[grupo] = {**documento[grupo], "CPF": None, "CNPJ": "11444777000162"}
        assert regra in _regras(_recusa(documento=documento))

    def test_usuario_emitente_no_exterior_e_c13_10(self) -> None:
        documento = c.documento()
        documento["emit"]["enderEmit"].update({"UF": "EX", "cMun": "9999999"})
        assert "C13-10 (rejeição 276)" in _regras(_recusa(documento=documento))

    def test_uf_inexistente_do_usuario(self) -> None:
        documento = c.documento()
        documento["emit"]["enderEmit"]["UF"] = "XX"
        assert "UF fora da tabela" in _regras(_recusa(documento=documento))

    @pytest.mark.parametrize(
        ("grupo", "endereco", "cmun", "regra"),
        [
            ("emit", "enderEmit", "4106900", "C09-10 (rejeição 272)"),
            ("emit", "enderEmit", c.MUNICIPIO_RS, "C09-20 (rejeição 273)"),
            ("dest", "enderDest", "4314900", "E10-10 (rejeição 274)"),
            ("dest", "enderDest", c.MUNICIPIO_PR, "E10-20 (rejeição 275)"),
        ],
    )
    def test_municipio_inexistente_ou_de_outra_uf(
        self, grupo: str, endereco: str, cmun: str, regra: str
    ) -> None:
        documento = c.documento()
        documento[grupo][endereco]["cMun"] = cmun
        assert regra in _regras(_recusa(documento=documento))

    def test_destinatario_no_exterior(self) -> None:
        documento = c.documento()
        documento["dest"]["enderDest"].update(
            {"UF": "EX", "cMun": "9999999", "cPais": "1600", "xPais": "CHINA"}
        )
        assert _conferir(documento=documento).vDC == 5000
        documento["dest"]["enderDest"].update({"cMun": c.MUNICIPIO_RS, "cPais": "1058"})
        regras = _regras(_recusa(documento=documento))
        assert "E10-30 (rejeição 509)" in regras and "E14-30 (rejeição 926)" in regras

    @pytest.mark.parametrize(
        ("autorizado", "emissor", "regra"),
        [
            ({"CNPJ": "11444777000162"}, None, "F02-10 (rejeição 499)"),
            ({"CNPJ": c.CNPJ_OUTRO}, None, "F02-20 (rejeição 495)"),
            ({"CNPJ": c.CNPJ}, None, "F02-30 (rejeição 496)"),
            ({"CPF": "11144477736"}, None, "F03-10 (rejeição 497)"),
            ({"CPF": c.CPF_DESTINATARIO}, None, "F03-20 (rejeição 498)"),
        ],
    )
    def test_autorizados_a_obter_o_xml(self, autorizado: dict, emissor, regra: str) -> None:
        documento = c.documento(autXML=[autorizado])
        if regra.startswith("F02-20"):
            documento["dest"] = {**documento["dest"], "CPF": None, "CNPJ": c.CNPJ_OUTRO}
        assert regra in _regras(_recusa(emissor, documento))

    def test_autorizados_validos_conferem(self) -> None:
        documento = c.documento(autXML=[{"CNPJ": c.CNPJ_OUTRO}, {"CPF": c.CPF_REMETENTE}])
        assert _conferir(c.emissor("transportadora"), documento).vDC == 5000
        # O CNPJ do marketplace só é repetição quando o emissor é marketplace.
        assert _conferir(c.emissor("transportadora"), c.documento(autXML=[{"CNPJ": c.CNPJ}])).vDC

    def test_informacoes_do_marketplace_so_do_marketplace(self) -> None:
        adicionais = {
            "infAdMarketplace": "PEDIDO 123",
            "obsMarketplace": [{"xCampo": "PEDIDO", "xTexto": "123"}],
        }
        documento = c.documento(infAdic=adicionais)
        assert _conferir(c.emissor("marketplace"), documento).vDC == 5000
        regras = _regras(_recusa(c.emissor("transportadora"), documento))
        assert "Z04" in regras and "Z07" not in regras
        documento_propria = c.documento(infAdic=adicionais)
        documento_propria["emit"] = {**documento_propria["emit"], "CPF": None, "CNPJ": c.CNPJ}
        assert "Z07" in _regras(_recusa({"tipo": "emissao_propria"}, documento_propria))


class TestValores:
    def test_vprod_e_vuncom_vezes_qcom_com_tolerancia_de_um_centavo(self) -> None:
        documento = c.documento()
        documento["det"][0]["prod"]["vProd_cents"] = 5001
        documento["total"]["vDC_cents"] = 5001
        assert _conferir(documento=documento).vDC == 5001
        documento["det"][0]["prod"]["vProd_cents"] = 5002
        documento["total"]["vDC_cents"] = 5002
        erro = _recusa(documento=documento)
        assert "I06-20 (rejeição 629)" in _regras(erro)
        assert erro.extras["detalhes"][0]["esperado"] == 5000

    def test_arredondamento_da_i06_20_e_meio_para_cima(self) -> None:
        documento = c.documento()
        documento["det"][0]["prod"].update(
            {"qCom_dec": "3", "vUnCom_dec": "0.335", "vProd_cents": 101}
        )
        documento["total"]["vDC_cents"] = 101
        assert p.valor_esperado(p.ProdDCeIn.model_validate(documento["det"][0]["prod"])) == 101
        assert _conferir(documento=documento).vDC == 101

    def test_quantidade_zero_e_recusada(self) -> None:
        documento = c.documento()
        documento["det"][0]["prod"].update({"qCom_dec": "0", "vProd_cents": 0})
        documento["total"]["vDC_cents"] = 0
        assert "TDec_1104Opc" in _regras(_recusa(documento=documento))

    def test_limites_da_nt_2024_001(self) -> None:
        documento = c.documento()
        acima = p.LIMITE_CENTAVOS + 100
        documento["det"][0]["prod"].update(
            {"qCom_dec": "1", "vUnCom_dec": str(acima // 100), "vProd_cents": acima}
        )
        documento["total"]["vDC_cents"] = acima
        regras = _regras(_recusa(documento=documento))
        assert "I06-10 (rejeição 777)" in regras and "W16-10 (rejeição 776)" in regras

    def test_total_diferente_da_soma_e_total_divergente(self) -> None:
        documento = c.documento(det=[c.item(), c.item()])
        documento["total"]["vDC_cents"] = 5000
        erro = _recusa(documento=documento)
        assert erro.codigo == "TOTAL_DIVERGENTE"
        assert erro.extras["detalhes"][0]["esperado"] == 10000


class TestPrivacidade:
    """Nenhuma recusa da conferência repete CPF, nome ou endereço (ADR 0030, Consequências)."""

    def test_detalhes_de_recusa_nao_trazem_dado_pessoal(self) -> None:
        documento = c.documento(autXML=[{"CPF": c.CPF_DESTINATARIO}])
        documento["emit"]["CPF"] = "11144477736"
        documento["dest"]["CPF"] = "52998224726"
        documento["emit"]["enderEmit"]["cMun"] = c.MUNICIPIO_RS
        erro = _recusa(documento=documento)
        texto = _regras(erro) + str(erro.detalhe)
        assert len(erro.extras["detalhes"]) >= 3
        for valor in (*c.DADOS_PESSOAIS, "11144477736", "52998224726"):
            assert valor not in texto
