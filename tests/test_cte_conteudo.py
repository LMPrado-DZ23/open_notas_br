"""Conteúdo do CT-e 57: todo valor fiscal vem do pedido e é conferido (MOC 4.00, Anexo I, item 2.1).

O gerador escrevia CFOP 5353, natureza fixa, ICMS00 a 12%, CRT 3, `retira` 1, `indIEToma` 1, início no município
do emitente e valor da carga igual ao do frete em todo documento. Estes testes provam o contrário: cada campo sai
do pedido, cada regra local recusa com o código de rejeição do MOC, e o pedido reduzido do contrato anterior recebe
um erro que diz o que informar.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import PapelTomador, comum
from app.cte import ibscbs as reforma
from app.cte.comum import Endereco, Icms00, Icms60, IcmsUFFim, Local
from app.cte.gerador import (
    DocumentoNFe,
    EmissorDocumentoAnterior,
    OutroDocumento,
    Pessoa,
    gerar,
    gerar_assinado,
)
from app.cte.schemas import MUDANCA_DO_CONTRATO, CTeIn
from app.danfe.comum import chave_em_blocos
from app.danfe.cte import extrair_dacte, gerar_dacte
from lxml import etree
from pydantic import ValidationError

from tests.contrato_v2_tags_comum import chave
from tests.cte_comum import (
    CNPJ,
    CNPJ_DESTINATARIO,
    CPF,
    ENDERECO_DF,
    NS,
    chave_cte,
    chave_nfe,
    dados,
    endereco,
    ibscbs_2026,
    pedido,
    pessoa,
)
from tests.golden_pdf import colapsar, texto_normalizado

#: CNPJ válido de terceiro (nem emitente, nem remetente, nem destinatário do caso).
CNPJ_TERCEIRO = "33444555000181"
CHAVE_DCE = chave("99", 7)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _dominio(**extra: Any):
    return CTeIn(**pedido(**extra)).para_dominio(ambiente="2")


def _t(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext("/".join(f"{{{NS}}}{p}" for p in caminho.split("/")))


def _pessoa(nome: str = "TERCEIRO", **extra: Any) -> Pessoa:
    base: dict[str, Any] = {"nome": nome, "endereco": Endereco(**endereco()), "cnpj": CNPJ_TERCEIRO}
    base.update(extra)
    return Pessoa(**base)


# ---------------------------------------------------------------------------
# Nada fixo: o XML traz o que o pedido manda
# ---------------------------------------------------------------------------


class TestValoresDoPedido:
    def test_campos_fiscais_saem_do_pedido(self, certificado) -> None:
        corpo = pedido(
            cfop="6357",
            natureza_operacao="FRETE A NAO CONTRIBUINTE",
            ind_ie_tomador="9",
            retira="0",
            detalhe_retira="RETIRA NO TERMINAL",
            emitente={
                **pedido()["emitente"],
                "crt": "1",
                "regime_ibscbs": "1",
                "ie_st": "99887766",
            },
            icms={"grupo": "ICMSSN"},
            carga={
                "valor": "7300.10",
                "produto_predominante": "MOVEIS",
                "outras_caracteristicas": "FRAGIL",
                "quantidades": [
                    {"unidade": "00", "tipo_medida": "CUBAGEM", "quantidade": "3.5000"}
                ],
                "valor_averbacao": "7300.10",
            },
            valor_total="250.00",
            valor_receber="200.00",
            componentes=[
                {"nome": "FRETE VALOR", "valor": "200.00"},
                {"nome": "PEDAGIO", "valor": "50.00"},
            ],
            formato_impressao="2",
        )
        raiz = etree.fromstring(
            gerar_assinado(CTeIn(**corpo).para_dominio(ambiente="2"), certificado)
        )
        inf = raiz.find(f"{{{NS}}}infCte")
        assert _t(inf, "ide/CFOP") == "6357"
        assert _t(inf, "ide/natOp") == "FRETE A NAO CONTRIBUINTE"
        assert _t(inf, "ide/tpImp") == "2"
        assert (_t(inf, "ide/retira"), _t(inf, "ide/xDetRetira")) == ("0", "RETIRA NO TERMINAL")
        assert _t(inf, "ide/indIEToma") == "9"
        assert (_t(inf, "ide/cMunIni"), _t(inf, "ide/cMunFim")) == ("5208707", "5300108")
        assert _t(inf, "emit/CRT") == "1"
        assert _t(inf, "emit/IEST") == "99887766"
        assert _t(inf, "emit/tpRegimeIBSCBS") == "1"
        assert inf.find(f"{{{NS}}}imp/{{{NS}}}ICMS/{{{NS}}}ICMSSN") is not None
        assert _t(inf, "vPrest/vRec") == "200.00"
        assert [c.findtext(f"{{{NS}}}xNome") for c in inf.iter(f"{{{NS}}}Comp")] == [
            "FRETE VALOR",
            "PEDAGIO",
        ]
        assert _t(inf, "infCTeNorm/infCarga/vCarga") == "7300.10"
        assert _t(inf, "infCTeNorm/infCarga/xOutCat") == "FRAGIL"
        assert _t(inf, "infCTeNorm/infCarga/vCargaAverb") == "7300.10"
        assert _t(inf, "infCTeNorm/infCarga/infQ/cUnid") == "00"
        assert _t(inf, "infCTeNorm/infCarga/infQ/tpMed") == "CUBAGEM"

    def test_grupos_completos_validam_no_xsd(self, certificado) -> None:
        corpo = pedido(
            papel_tomador="4",
            ind_ie_tomador="9",
            tomador=pessoa(
                "TOMADOR OUTRO",
                cnpj=None,
                cpf=CPF,
                ie=None,
                nome_fantasia="TOMA",
                email="tomador@exemplo.com.br",
                fone="6233334444",
                endereco=endereco(**ENDERECO_DF, complemento="SALA 1", cep="70000000"),
            ),
            remetente=pessoa("REMETENTE", nome_fantasia="REM FANTASIA"),
            expedidor=pessoa("EXPEDIDOR"),
            recebedor=pessoa("RECEBEDOR", endereco=endereco(**ENDERECO_DF)),
            destinatario=pessoa(
                "DESTINO",
                cnpj=CNPJ_DESTINATARIO,
                inscricao_suframa="12345678",
                endereco=endereco(**ENDERECO_DF),
            ),
            icms={
                "grupo": "ICMS20",
                "reducao_base": "10.00",
                "base": "90.00",
                "aliquota": "12.00",
                "valor": "10.80",
                "desoneracao": {"valor": "1.20", "codigo_beneficio": "GO123456"},
            },
            icms_uf_fim={
                "base": "100.00",
                "percentual_fcp": "2.00",
                "aliquota_interna": "18.00",
                "aliquota_interestadual": "12.00",
                "valor_fcp": "2.00",
                "valor_uf_fim": "6.00",
                "valor_uf_inicio": "0.00",
            },
            ibscbs=ibscbs_2026(),
            valor_total_dfe="100.00",
            valor_total_tributos="13.00",
            valor_liquido="87.00",
            informacoes_fisco="INFORMACAO AO FISCO",
            caracteristica_transporte="CARAC",
            caracteristica_servico="SERVICO",
            funcionario_emissor="JOAO",
            origem_calculo="GOIANIA",
            destino_calculo="BRASILIA",
            observacoes="OBSERVACAO GERAL",
            observacoes_contribuinte=[{"campo": "PEDIDO", "texto": "123"}],
            observacoes_fisco=[{"campo": "FISCO", "texto": "X"}],
            autorizados_xml=[CNPJ_TERCEIRO, "52998224725"],
            chaves_documentos=[],
            documentos_nfe=[
                {"chave": chave_nfe(), "pin_suframa": "12345", "data_prevista": "2026-11-30"}
            ],
        )
        raiz = etree.fromstring(
            gerar_assinado(CTeIn(**corpo).para_dominio(ambiente="2"), certificado)
        )
        inf = raiz.find(f"{{{NS}}}infCte")
        assert _t(inf, "ide/toma4/xFant") == "TOMA"
        assert _t(inf, "rem/xFant") == "REM FANTASIA"
        assert _t(inf, "dest/ISUF") == "12345678"
        assert _t(inf, "imp/ICMS/ICMS20/cBenef") == "GO123456"
        assert _t(inf, "imp/ICMSUFFim/vICMSUFFim") == "6.00"
        assert _t(inf, "imp/IBSCBS/gIBSCBS/gCBS/vCBS") == "0.90"
        assert _t(inf, "imp/vTotDFe") == "100.00"
        assert _t(inf, "vPrest/vTPrestLiq") == "87.00"
        assert _t(inf, "compl/xObs") == "OBSERVACAO GERAL"
        assert inf.find(f"{{{NS}}}compl/{{{NS}}}ObsCont").get("xCampo") == "PEDIDO"
        assert [a[0].text for a in inf.iter(f"{{{NS}}}autXML")] == [CNPJ_TERCEIRO, "52998224725"]
        assert _t(inf, "infCTeNorm/infDoc/infNFe/PIN") == "12345"

    @pytest.mark.parametrize(
        "extra",
        [
            {"icms": {"grupo": "ICMS45", "cst": "51"}},
            {
                "icms": {
                    "grupo": "ICMS60",
                    "base_st_retido": "100.00",
                    "valor_st_retido": "12.00",
                    "aliquota_st_retido": "12.00",
                    "credito": "1.00",
                }
            },
            {
                "icms": {
                    "grupo": "ICMS90",
                    "base": "100.00",
                    "aliquota": "12.00",
                    "valor": "12.00",
                    "credito": "1.00",
                }
            },
            {
                "icms": {
                    "grupo": "ICMSOutraUF",
                    "base": "100.00",
                    "aliquota": "12.00",
                    "valor": "12.00",
                }
            },
            {
                "chaves_documentos": [],
                "outros_documentos": [
                    {
                        "tipo": "65",
                        "numero": "10",
                        "data_emissao": "2026-11-20",
                        "valor": "10.00",
                        "data_prevista": "2026-11-30",
                    }
                ],
            },
            {"chaves_documentos": [], "chaves_dce": [CHAVE_DCE]},
            {
                "tipo_servico": "1",
                "documentos_anteriores": [
                    {
                        "cnpj": CNPJ,
                        "ie": "123456789",
                        "uf": "GO",
                        "nome": "ANTERIOR",
                        "chaves_cte": [chave_cte(numero=9)],
                        "papeis": [
                            {
                                "tipo": "07",
                                "serie": "1",
                                "subserie": "1",
                                "numero": "55",
                                "data_emissao": "2026-11-01",
                            }
                        ],
                    }
                ],
            },
            {
                "tipo_servico": "4",
                "expedidor": pessoa("EXP"),
                "recebedor": pessoa("REC"),
                "chaves_documentos": [],
                "chaves_multimodal": [chave_cte(numero=8)],
            },
            {
                "tipo_servico": "4",
                "papel_tomador": "1",
                "remetente": None,
                "destinatario": None,
                "expedidor": pessoa("EXP"),
                "recebedor": pessoa("REC"),
                "chaves_documentos": [],
                "chaves_multimodal": [chave_cte(numero=8)],
            },
            {
                "tipo_servico": "2",
                "documentos_anteriores": [
                    {
                        "cnpj": CNPJ,
                        "ie": "123456789",
                        "uf": "GO",
                        "nome": "SO PAPEL",
                        "papeis": [
                            {
                                "tipo": "08",
                                "serie": "2",
                                "numero": "77",
                                "data_emissao": "2026-11-02",
                            }
                        ],
                    },
                    {
                        "cnpj": CNPJ,
                        "ie": "123456789",
                        "uf": "GO",
                        "nome": "SO CHAVE",
                        "chaves_cte": [chave_cte(numero=7)],
                    },
                ],
            },
            {
                "cfop": "7358",
                "fim": {"municipio_ibge": "9999999", "municipio": "EXTERIOR", "uf": "EX"},
                "destinatario": pessoa(
                    "DESTINO EXTERIOR",
                    cnpj=CNPJ_DESTINATARIO,
                    endereco=endereco(
                        municipio_ibge="9999999",
                        municipio="EXTERIOR",
                        uf="EX",
                        codigo_pais="249",
                        pais="EUA",
                    ),
                ),
            },
        ],
        ids=[
            "icms45",
            "icms60",
            "icms90",
            "outra-uf",
            "outros-docs",
            "dce",
            "subcontratacao",
            "multimodal",
            "multimodal-sem-rem-dest",
            "anteriores-separados",
            "exterior",
        ],
    )
    def test_variantes_validam_no_xsd(self, certificado, extra: dict[str, Any]) -> None:
        assert gerar_assinado(_dominio(**extra), certificado).startswith(b"<?xml")

    def test_ibscbs_com_todos_os_grupos_valida_no_xsd(self, certificado, monkeypatch) -> None:
        """Só a montagem e o XSD: nenhum cClassTrib do CT-e admite juntos diferimento, redução, tributação regular e
        estorno, e as tabelas recusam o conjunto com uma regra por grupo indevido."""
        extra: dict[str, Any] = {
            "ibscbs": {
                "cst": "200",
                "c_class_trib": "200001",
                "doacao": True,
                "valores": {
                    "base": "100.00",
                    "ibs_uf": {
                        "aliquota": "0.10",
                        "valor": "0.05",
                        "percentual_diferimento": "50.00",
                        "valor_diferimento": "0.05",
                        "valor_devolvido": "0.00",
                    },
                    "ibs_mun": {
                        "aliquota": "0.00",
                        "valor": "0.00",
                        "valor_devolvido": "0.00",
                        "percentual_devolvido": "0.00",
                    },
                    "valor_ibs": "0.05",
                    "cbs": {
                        "aliquota": "0.90",
                        "valor": "0.54",
                        "percentual_reducao": "40.00",
                        "aliquota_efetiva": "0.54",
                    },
                    "tributacao_regular": {
                        "cst": "000",
                        "c_class_trib": "000001",
                        "aliquota_ibs_uf": "0.10",
                        "valor_ibs_uf": "0.10",
                        "aliquota_ibs_mun": "0",
                        "valor_ibs_mun": "0",
                        "aliquota_cbs": "0.90",
                        "valor_cbs": "0.90",
                    },
                },
                "simples_nacional": {"aliquota_ibs": "0.10", "valor_ibs": "0.10"},
                "estorno_credito": {"valor_ibs": "0.01", "valor_cbs": "0.02"},
            },
            "valor_total_dfe": "100.00",
        }
        with pytest.raises(reforma.RecusaPelasTabelas) as exc:
            gerar_assinado(_dominio(**extra), certificado)
        cstats = {str(d["regra"]).rsplit(" ", 1)[1] for d in exc.value.detalhes}
        assert cstats == {"368", "366", "369", "393", "322", "303", "1056"}
        monkeypatch.setattr(reforma, "conferir_tabelas", lambda *_args, **_kwargs: None)
        assert gerar_assinado(_dominio(**extra), certificado).startswith(b"<?xml")


# ---------------------------------------------------------------------------
# Contrato: pedido reduzido recebe erro claro
# ---------------------------------------------------------------------------


class TestContratoAnterior:
    def _reduzido(self) -> dict[str, Any]:
        """O corpo que o contrato anterior aceitava (o motor presumia o resto)."""
        return {
            "serie": 1,
            "emitente": {
                "nome": "X",
                "cnpj": CNPJ,
                "municipio_ibge": "5208707",
                "municipio": "GOIANIA",
                "uf": "GO",
            },
            "destinatario": {
                "nome": "Y",
                "cnpj": CNPJ,
                "municipio_ibge": "5208707",
                "municipio": "GOIANIA",
                "uf": "GO",
            },
            "papel_tomador": "3",
            "valor_total": "100.00",
            "peso": "10.00",
            "produto": "CARGA",
            "data_emissao": "2026-11-26T12:00:00",
            "rntrc": "12345678",
            "chaves_documentos": [chave_nfe()],
        }

    def test_pedido_reduzido_lista_tudo_o_que_falta(self) -> None:
        with pytest.raises(ValidationError) as erro:
            CTeIn(**self._reduzido())
        mensagem = str(erro.value)
        assert MUDANCA_DO_CONTRATO in mensagem
        for campo in (
            "cfop",
            "natureza_operacao",
            "icms",
            "carga",
            "ind_ie_tomador",
            "inicio",
            "fim",
        ):
            assert campo in mensagem
        assert "peso (use carga.quantidades" in mensagem
        assert "produto (use carga.produto_predominante)" in mensagem

    def test_so_campo_antigo_tambem_e_explicado(self) -> None:
        with pytest.raises(ValidationError, match=r"deixaram de existir: peso") as erro:
            CTeIn(**pedido(peso="10.00"))
        assert "informe" not in str(erro.value)

    def test_so_campo_fiscal_faltando(self) -> None:
        corpo = pedido()
        del corpo["cfop"]
        with pytest.raises(ValidationError, match="informe cfop") as erro:
            CTeIn(**corpo)
        assert "deixaram de existir" not in str(erro.value)

    def test_corpo_que_nao_e_objeto_segue_para_o_pydantic(self) -> None:
        with pytest.raises(ValidationError, match="dictionary"):
            CTeIn.model_validate(["não", "é", "objeto"])

    async def test_rota_responde_422_com_a_lista(self, cliente) -> None:
        from tests.nfe_comum import tenant_com_escopo

        tenant = await tenant_com_escopo(cliente)
        resposta = await cliente.post(
            "/v1/transportes/cte", json=self._reduzido(), headers=tenant["cabecalho"]
        )
        assert resposta.status_code == 422
        assert "não tem mais valor fiscal presumido" in resposta.text
        assert "cfop" in resposta.text


class TestCamposDeTipoMalformados:
    """`tipo_cte` e `modal` como lista ou objeto no JSON: 422, nunca TypeError (500) no `in` do dicionário."""

    @pytest.mark.parametrize("campo", ["tipo_cte", "modal"])
    @pytest.mark.parametrize(
        "valor", [["5"], {"a": 1}, 5, None], ids=["lista", "objeto", "numero", "nulo"]
    )
    def test_pydantic_recusa_com_validation_error(self, campo: str, valor: Any) -> None:
        with pytest.raises(ValidationError):
            CTeIn(**pedido(**{campo: valor}))

    @pytest.mark.parametrize("campo", ["tipo_cte", "modal"])
    @pytest.mark.parametrize("valor", [["5"], {"a": 1}], ids=["lista", "objeto"])
    async def test_rotas_respondem_422(self, cliente, campo: str, valor: Any) -> None:
        from tests.nfe_comum import tenant_com_escopo

        tenant = await tenant_com_escopo(cliente)
        for rota in ("/v1/transportes/cte", "/v1/transportes/cte/emitir"):
            resposta = await cliente.post(
                rota, json=pedido(**{campo: valor}), headers=tenant["cabecalho"]
            )
            assert resposta.status_code == 422, (rota, resposta.text)


# ---------------------------------------------------------------------------
# Regras locais do Anexo I (item 2.1)
# ---------------------------------------------------------------------------


def _rejeita(padrao: str, **extra: Any) -> None:
    with pytest.raises(ValueError, match=padrao):
        gerar(dados(**extra))


class TestIdentificacao:
    def test_tipo_de_servico_e_modal_invalidos(self) -> None:
        _rejeita("tpServ", tipo_servico="9")
        _rejeita("modal '07' inválido", modal="07")

    def test_uf_do_emitente_diverge_da_chave(self) -> None:
        emitente = replace(dados().emitente, endereco=Endereco(**endereco(**ENDERECO_DF)))
        _rejeita("rejeição 247", emitente=emitente)

    def test_uf_sem_codigo_ibge(self) -> None:
        emitente = replace(dados().emitente, endereco=Endereco(**endereco(uf="XX")))
        _rejeita("rejeição 247", emitente=emitente)

    def test_serie_reservada(self) -> None:
        _rejeita("rejeição 670", serie=890, chave=chave_cte(serie=890))

    @pytest.mark.parametrize(
        ("campo", "regra"),
        [("emitente", "712"), ("inicio", "456"), ("fim", "414")],
    )
    def test_municipio_fora_da_uf(self, campo: str, regra: str) -> None:
        if campo == "emitente":
            valor: Any = replace(
                dados().emitente, endereco=Endereco(**endereco(municipio_ibge="3550308"))
            )
        else:
            valor = Local("3550308", "SAO PAULO", "GO" if campo == "inicio" else "DF")
        _rejeita(f"rejeição {regra}", **{campo: valor})


class TestCfop:
    def test_cfop_fora_da_lista_do_moc(self) -> None:
        _rejeita("rejeição 676", cfop="6101")

    def test_operacao_interestadual_exige_6(self) -> None:
        _rejeita("rejeição 519: .*iniciar por 6", cfop="5353")

    def test_operacao_interna_exige_5(self) -> None:
        _rejeita("rejeição 519: .*iniciar por 5", fim=Local("5208707", "GOIANIA", "GO"))

    def test_exterior_exige_7(self) -> None:
        _rejeita("rejeição 519: .*iniciar por 7", fim=Local("9999999", "EXTERIOR", "EX"))

    def test_uf_diversa_do_emitente_exige_5932_ou_6932(self) -> None:
        trecho = {
            "inicio": Local("5300108", "BRASILIA", "DF"),
            "fim": Local("5208707", "GOIANIA", "GO"),
        }
        _rejeita("rejeição 524", cfop="6353", **trecho)
        gerar(dados(cfop="6932", **trecho))

    def test_5932_so_com_uf_diversa(self) -> None:
        _rejeita("rejeição 908", cfop="6932")


class TestPessoas:
    def test_dois_documentos(self) -> None:
        _rejeita("remetente exige exatamente um documento", remetente=_pessoa(cpf=CPF))

    @pytest.mark.parametrize(
        ("papel", "regra_cnpj", "regra_cpf"),
        [("remetente", "415", "416"), ("expedidor", "428", "429"), ("destinatario", "208", "237")],
    )
    def test_documento_invalido(self, papel: str, regra_cnpj: str, regra_cpf: str) -> None:
        _rejeita(f"rejeição {regra_cnpj}", **{papel: _pessoa(cnpj="11222333000182")})
        _rejeita(f"rejeição {regra_cpf}", **{papel: _pessoa(cnpj=None, cpf="11144477736")})

    def test_municipio_da_pessoa_fora_da_uf(self) -> None:
        _rejeita("rejeição 418", remetente=_pessoa(endereco=Endereco(**endereco(uf="DF"))))

    def test_nome_fantasia_e_suframa_so_onde_o_xsd_tem(self) -> None:
        _rejeita("xFant", destinatario=_pessoa(nome_fantasia="FANTASIA"))
        _rejeita("ISUF", remetente=_pessoa(inscricao_suframa="12345678"))


class TestTomador:
    def test_outros_exige_dados_proprios(self) -> None:
        _rejeita("toma4", papel_tomador=PapelTomador.OUTROS)

    def test_dados_proprios_so_com_papel_4(self) -> None:
        _rejeita("só com papel_tomador 4", tomador=_pessoa())

    @pytest.mark.parametrize(
        ("papel", "regra"),
        [
            (PapelTomador.REMETENTE, "460"),
            (PapelTomador.EXPEDIDOR, "461"),
            (PapelTomador.RECEBEDOR, "462"),
            (PapelTomador.DESTINATARIO, "463"),
        ],
    )
    def test_papel_sem_a_pessoa(self, papel: PapelTomador, regra: str) -> None:
        atributo = {
            "460": "remetente",
            "461": "expedidor",
            "462": "recebedor",
            "463": "destinatario",
        }[regra]
        _rejeita(f"rejeição {regra}", papel_tomador=papel, **{atributo: None})

    def test_indicador_de_ie(self) -> None:
        sem_ie = replace(dados().destinatario, ie=None)
        _rejeita("rejeição 481", destinatario=sem_ie)
        _rejeita("rejeição 482", ind_ie_tomador="2")
        isento_go = replace(dados().destinatario, ie="ISENTO", endereco=Endereco(**endereco()))
        _rejeita("rejeição 617", ind_ie_tomador="2", destinatario=isento_go)
        isento_df = replace(dados().destinatario, ie="ISENTO")
        gerar(dados(ind_ie_tomador="2", destinatario=isento_df))

    def test_toma4_nao_repete_outro_papel(self) -> None:
        remetente = dados().remetente
        _rejeita(
            "rejeição 799",
            papel_tomador=PapelTomador.OUTROS,
            tomador=replace(remetente, nome="OUTRO"),
        )


class TestServico:
    def test_remetente_e_destinatario_no_servico_normal(self) -> None:
        _rejeita("rejeição 469", remetente=None, papel_tomador=PapelTomador.DESTINATARIO)
        _rejeita("rejeição 470", destinatario=None, papel_tomador=PapelTomador.REMETENTE)

    def test_expedidor_e_recebedor_no_redespacho_intermediario(self) -> None:
        _rejeita("rejeição 474", tipo_servico="3", chaves_documentos=())
        _rejeita("rejeição 475", tipo_servico="3", chaves_documentos=(), expedidor=_pessoa())

    def test_multimodal(self) -> None:
        papeis = {"expedidor": _pessoa("EXP"), "recebedor": _pessoa("REC", cnpj=CNPJ_DESTINATARIO)}
        _rejeita("rejeição 651", tipo_servico="4", chaves_documentos=(), **papeis)
        _rejeita("rejeição 814", chaves_multimodal=(chave_cte(numero=8),))
        dup = (chave_cte(numero=8),) * 2
        _rejeita(
            "rejeição 714", tipo_servico="4", chaves_documentos=(), chaves_multimodal=dup, **papeis
        )
        _rejeita(
            "rejeição 845",
            tipo_servico="4",
            chaves_documentos=(),
            chaves_multimodal=(chave_nfe(),),
            **papeis,
        )

    def _anterior(self, **extra: Any) -> EmissorDocumentoAnterior:
        base: dict[str, Any] = {
            "nome": "ANTERIOR",
            "ie": "123456789",
            "uf": "GO",
            "cnpj": CNPJ,
            "chaves_cte": (chave_cte(numero=9),),
        }
        base.update(extra)
        return EmissorDocumentoAnterior(**base)

    def test_documentos_anteriores(self) -> None:
        _rejeita("rejeição 521", tipo_servico="2")
        _rejeita("rejeição 747", documentos_anteriores=(self._anterior(),))
        _rejeita(
            "exatamente um documento",
            tipo_servico="2",
            documentos_anteriores=(self._anterior(cpf=CPF),),
        )
        _rejeita(
            "ao menos um documento",
            tipo_servico="2",
            documentos_anteriores=(self._anterior(chaves_cte=()),),
        )
        dup = (self._anterior(), self._anterior())
        _rejeita("rejeição 543", tipo_servico="2", documentos_anteriores=dup)
        invalida = (self._anterior(chaves_cte=(chave_nfe(),)),)
        _rejeita("rejeição 844", tipo_servico="2", documentos_anteriores=invalida)
        outro = (self._anterior(cnpj=CNPJ_DESTINATARIO),)
        _rejeita("rejeição 733", tipo_servico="2", documentos_anteriores=outro)
        _rejeita(
            "rejeição 733",
            tipo_servico="2",
            documentos_anteriores=(self._anterior(cnpj=None, cpf=CPF),),
        )


class TestDocumentos:
    def test_um_tipo_so(self) -> None:
        _rejeita("um tipo só", chaves_dce=(CHAVE_DCE,))

    def test_redespacho_intermediario_sem_documentos(self) -> None:
        anterior = EmissorDocumentoAnterior(
            nome="ANTERIOR", ie="123456789", uf="GO", cnpj=CNPJ, chaves_cte=(chave_cte(numero=9),)
        )
        _rejeita(
            "rejeição 694",
            tipo_servico="3",
            expedidor=_pessoa(),
            recebedor=_pessoa(cnpj=CNPJ_DESTINATARIO),
            documentos_anteriores=(anterior,),
        )

    def test_dce_duplicada_ou_de_outro_modelo(self) -> None:
        """G045b e G045c, NT CT-e 2025.001 v1.14b, p. 19."""
        _rejeita("rejeição 375", chaves_documentos=(), chaves_dce=(CHAVE_DCE, CHAVE_DCE))
        _rejeita("rejeição 376", chaves_documentos=(), chaves_dce=(chave_nfe(7),))

    def test_limite_de_2000(self) -> None:
        chaves = tuple(chave_nfe(n) for n in range(1, 2002))
        _rejeita("rejeição 601", chaves_documentos=chaves)

    def test_chave_duplicada_ou_de_outro_modelo(self) -> None:
        _rejeita("rejeição 527", chaves_documentos=(chave_nfe(), chave_nfe()))
        _rejeita("rejeição 843", chaves_documentos=(chave_cte(),))
        _rejeita(
            "rejeição 527", chaves_documentos=(), documentos_nfe=(DocumentoNFe(chave_nfe()),) * 2
        )

    def test_outros_documentos_na_operacao_interestadual(self) -> None:
        _rejeita(
            "rejeição 813", chaves_documentos=(), outros_documentos=(OutroDocumento(tipo="99"),)
        )
        interna = {"fim": Local("5208707", "GOIANIA", "GO"), "cfop": "5353"}
        destino_go = replace(dados().destinatario, endereco=Endereco(**endereco()))
        gerar(
            dados(
                chaves_documentos=(),
                outros_documentos=(OutroDocumento(tipo="99"),),
                destinatario=destino_go,
                **interna,
            )
        )

    def test_valor_da_carga_e_obrigatorio(self) -> None:
        _rejeita("rejeição 581", carga=replace(dados().carga, valor=None))


class TestValores:
    def test_limite_e_valor_a_receber(self) -> None:
        _rejeita("rejeição 650", valor_total=Decimal("10000000.00"), valor_receber=Decimal("1"))
        _rejeita("rejeição 531", valor_receber=Decimal("100.01"))

    def test_icms_confere_base_x_aliquota(self) -> None:
        _rejeita(
            "rejeição 675",
            icms=Icms00(base=Decimal("100"), aliquota=Decimal("12"), valor=Decimal("12.02")),
        )
        icms60 = Icms60(
            base_st_retido=Decimal("100"),
            valor_st_retido=Decimal("13"),
            aliquota_st_retido=Decimal("12"),
        )
        _rejeita("rejeição 675", icms=icms60)

    def test_partilha_so_interestadual_a_nao_contribuinte(self) -> None:
        partilha = IcmsUFFim(*(Decimal("1"),) * 7)
        _rejeita("ICMSUFFim", icms_uf_fim=partilha)
        gerar(dados(icms_uf_fim=partilha, ind_ie_tomador="9"))
        interna = {"fim": Local("5208707", "GOIANIA", "GO"), "cfop": "5353", "ind_ie_tomador": "9"}
        destino_go = replace(dados().destinatario, endereco=Endereco(**endereco()))
        _rejeita("ICMSUFFim", icms_uf_fim=partilha, destinatario=destino_go, **interna)

    def test_total_do_documento(self) -> None:
        tributos = CTeIn(
            **pedido(ibscbs=ibscbs_2026(), valor_total_dfe="100.00")
        ).ibscbs.para_dominio()
        _rejeita("rejeição 360", ibscbs=tributos)
        _rejeita("rejeição 365", valor_total_dfe=Decimal("99.00"))
        # Desde 01/03/2027 o total soma IBS e CBS (NT 2027.001 §6); IBS 0,05 % + 0,05 %, CBS 10,4 %.
        tributos = reforma.IbsCbs(
            "000",
            "000001",
            valores=_valores(
                ibs_uf=_parcela("0.05", "0.05"),
                ibs_mun=_parcela("0.05", "0.05"),
                cbs=_parcela("10.40", "10.40"),
            ),
        )
        em_2027 = {
            "data_emissao": datetime(2027, 3, 1, 0, 0),
            "chave": chave_cte(),
            "ambiente": "2",
        }
        with pytest.raises(ValueError, match="rejeição 365"):
            gerar(dados(ibscbs=tributos, valor_total_dfe=Decimal("100.00"), **em_2027))
        gerar(
            dados(
                ibscbs=tributos,
                valor_total_dfe=Decimal("110.50"),
                valor_receber=Decimal("110.50"),
                **em_2027,
            )
        )

    def _doacao(self, **extra: Any) -> dict[str, Any]:
        tributos = replace(CTeIn(**pedido(ibscbs=ibscbs_2026())).ibscbs.para_dominio(), doacao=True)
        return {"ibscbs": tributos, "valor_total_dfe": Decimal("100"), **extra}

    def test_doacao_com_o_proprio_tomador(self) -> None:
        """Rejeição 1055 (NT 2026.004 v1.02 §3, p. 9): CNPJ-Base do emitente igual ao do tomador."""
        destino = replace(dados().destinatario, cnpj=CNPJ)
        _rejeita("rejeição 1055", **self._doacao(destinatario=destino))

    def test_doacao_a_outro_estabelecimento_da_mesma_raiz_e_1055(self) -> None:
        """A regra diz "CNPJ-Base/CPF"; só o texto curto da rejeição diz "CNPJ/CPF". A outra raiz passa."""
        destino = replace(dados().destinatario, cnpj=_cnpj_com_dv(CNPJ[:8] + "0002"))
        _rejeita("rejeição 1055", **self._doacao(destinatario=destino))
        outra_raiz = replace(dados().destinatario, cnpj=_cnpj_com_dv("112223340001"))
        gerar(dados(**self._doacao(destinatario=outra_raiz)))

    def test_doacao_a_cpf_que_comeca_como_a_raiz_do_emitente_nao_e_1055(self) -> None:
        cpf = _cpf_com_dv(CNPJ[:8] + "0")
        destino = replace(dados().destinatario, cnpj=None, cpf=cpf, ie=None)
        gerar(dados(**self._doacao(destinatario=destino, ind_ie_tomador="9")))


def _digito(base: str, pesos: list[int]) -> str:
    resto = sum(int(d) * p for d, p in zip(base, pesos, strict=True)) % 11
    return "0" if resto < 2 else str(11 - resto)


def _cnpj_com_dv(base12: str) -> str:
    primeiro = _digito(base12, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    segundo = _digito(base12 + primeiro, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    return base12 + primeiro + segundo


def _cpf_com_dv(base9: str) -> str:
    primeiro = _digito(base9, list(range(10, 1, -1)))
    segundo = _digito(base9 + primeiro, list(range(11, 1, -1)))
    return base9 + primeiro + segundo


class TestRntrcAntesDeGastarNumero:
    """Modal rodoviário sem RNTRC é 422 do pedido, antes de transmitir e sem consumir número."""

    async def test_gerar_recusa_e_devolve_o_numero(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        sem = await cliente.post(
            "/v1/transportes/cte", json=pedido(rntrc=None, numero=None, chave=None), headers=cab
        )
        assert sem.status_code == 422, sem.text
        assert "RNTRC" in sem.text
        # O número reservado voltou com o rollback: o primeiro pedido válido sai com o número 1.
        com = await cliente.post(
            "/v1/transportes/cte", json=pedido(numero=1, chave=None), headers=cab
        )
        assert com.status_code == 200, com.text

    async def test_emitir_recusa_sem_transmitir(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.invoice import FiscalDocument
        from sqlalchemy import select

        enviados: list[bytes] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return b""

        transporte_falso["impl"] = impl
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=pedido(rntrc=None),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert "RNTRC" in resposta.text
        assert enviados == []
        assert (await sessao_db.execute(select(FiscalDocument))).scalars().all() == []


class TestAutorizados:
    @pytest.mark.parametrize(
        ("autorizados", "padrao"),
        [
            ((CNPJ_TERCEIRO,) * 11, "no máximo 10"),
            (("11222333000182",), "rejeição 699"),
            (("11144477736",), "rejeição 700"),
            ((CNPJ_TERCEIRO, CNPJ_TERCEIRO), "rejeição 715"),
            ((CNPJ_DESTINATARIO,), "rejeição 828"),
            (("1234567890",), "CNPJ \\(14 dígitos\\) ou CPF \\(11 dígitos\\)"),
            (("123456789012345",), "CNPJ \\(14 dígitos\\) ou CPF \\(11 dígitos\\)"),
            (("",), "CNPJ \\(14 dígitos\\) ou CPF \\(11 dígitos\\)"),
        ],
    )
    def test_regras(self, autorizados: tuple[str, ...], padrao: str) -> None:
        _rejeita(padrao, autorizados_xml=autorizados)

    @pytest.mark.parametrize(
        "autorizados",
        [("11144477736",), ("11144477735", "11144477735"), ("111.444.777-35",)],
        ids=["dv-invalido", "duplicado", "com-mascara"],
    )
    def test_mensagem_aponta_a_posicao_e_nao_repete_o_cpf(
        self, autorizados: tuple[str, ...]
    ) -> None:
        with pytest.raises(ValueError, match=f"{len(autorizados)}º da lista") as erro:
            comum.conferir_autorizados(
                autorizados, atores=set(), ambiente="2", emissao=datetime(2026, 12, 1)
            )
        assert "111" not in str(erro.value)

    def test_cnpj_com_letra_valido_passa_pela_posicao_e_cai_na_vigencia(self) -> None:
        """Junção do CNPJ alfanumérico com a mensagem por posição: o CNPJ com letra bem formado não é 699; antes da
        implantação no ambiente, a recusa é a da vigência, e o CPF da lista continua fora da mensagem."""
        from notasbr.cadastros import CnpjAlfanumericoNaoAceito

        alfa = "12ABC34501DE35"
        comum.conferir_autorizados(
            (alfa, "11144477735"), atores=set(), ambiente="2", emissao=datetime(2026, 12, 1)
        )
        with pytest.raises(CnpjAlfanumericoNaoAceito) as erro:
            comum.conferir_autorizados(
                ("11144477735", alfa), atores=set(), ambiente="2", emissao=datetime(2026, 1, 5)
            )
        assert "11144477735" not in str(erro.value)


# ---------------------------------------------------------------------------
# IBS/CBS (NT CT-e 2025.001 v1.14b e 2026.004 v1.02; Simples pela 2026.005 SN v1.02)
# ---------------------------------------------------------------------------


def _parcela(aliquota: str, valor: str, **extra: Any) -> reforma.Parcela:
    return reforma.Parcela(aliquota=Decimal(aliquota), valor=Decimal(valor), **extra)


def _valores(**extra: Any) -> reforma.ValoresIbsCbs:
    base: dict[str, Any] = {
        "base": Decimal("100.00"),
        "ibs_uf": _parcela("0.10", "0.10"),
        "ibs_mun": _parcela("0", "0"),
        "valor_ibs": Decimal("0.10"),
        "cbs": _parcela("0.90", "0.90"),
    }
    base.update(extra)
    return reforma.ValoresIbsCbs(**base)


def _validar(
    valores: reforma.ValoresIbsCbs, *, emissao: date = date(2026, 11, 26), homologacao: bool = False
) -> None:
    reforma.validar(
        reforma.IbsCbs("000", "000001", valores=valores),
        emissao=emissao,
        homologacao=homologacao,
        crt="3",
        regime=None,
        uf_emitente="GO",
    )


class TestIbsCbs:
    def test_sem_valores_nao_ha_conta_a_conferir(self) -> None:
        reforma.validar(
            reforma.IbsCbs("410", "410001"),
            emissao=date(2026, 1, 1),
            homologacao=False,
            crt="3",
            regime=None,
            uf_emitente="GO",
        )

    @pytest.mark.parametrize(
        ("campo", "regras"),
        [
            ("ibs_uf", ("390", "320", "395", "318")),
            ("ibs_mun", ("392", "325", "396", "323")),
            ("cbs", ("394", "329", "397", "327")),
        ],
    )
    def test_contas_de_cada_parcela(self, campo: str, regras: tuple[str, ...]) -> None:
        aliquota = {"ibs_uf": "0.10", "ibs_mun": "0", "cbs": "0.90"}[campo]
        red = reforma.ReducaoAliquota(Decimal("40"), Decimal("0.01"))
        with pytest.raises(ValueError, match=f"rejeição {regras[0]}"):
            _validar(_valores(**{campo: _parcela(aliquota, "0", reducao=red)}))
        dif = reforma.Diferimento(Decimal("50"), Decimal("9.99"))
        with pytest.raises(ValueError, match=f"rejeição {regras[1]}"):
            _validar(_valores(**{campo: _parcela(aliquota, "0", diferimento=dif)}))
        dev = reforma.Devolucao(Decimal("5.00"))
        with pytest.raises(ValueError, match=f"rejeição {regras[2]}"):
            _validar(_valores(**{campo: _parcela(aliquota, "0", devolucao=dev)}))
        with pytest.raises(ValueError, match=f"rejeição {regras[3]}"):
            _validar(_valores(**{campo: _parcela(aliquota, "5.00")}))

    def test_reducao_diferimento_e_devolucao_corretos(self) -> None:
        cbs = _parcela(
            "0.90",
            "0.17",
            reducao=reforma.ReducaoAliquota(Decimal("40"), Decimal("0.54")),
            diferimento=reforma.Diferimento(Decimal("50"), Decimal("0.27")),
            devolucao=reforma.Devolucao(Decimal("0.10"), Decimal("10")),
        )
        # As contas passam; o que resta é da tabela: o CST 000 não admite diferimento nem redução na CBS.
        with pytest.raises(reforma.RecusaPelasTabelas) as exc:
            _validar(_valores(cbs=cbs))
        assert [str(d["regra"]).rsplit(" ", 1)[1] for d in exc.value.detalhes] == [
            "384",
            "385",
            "393",
        ]

    def test_soma_do_ibs(self) -> None:
        with pytest.raises(ValueError, match="rejeição 317"):
            _validar(_valores(valor_ibs=Decimal("0.11")))

    @pytest.mark.parametrize(("indice", "regra"), [(0, "333"), (1, "334"), (2, "335")])
    def test_tributacao_regular(self, indice: int, regra: str) -> None:
        valores = [Decimal("0.10"), Decimal("0.00"), Decimal("0.90")]
        valores[indice] += Decimal("1")
        regular = reforma.TributacaoRegular(
            "000",
            "000001",
            Decimal("0.10"),
            valores[0],
            Decimal("0"),
            valores[1],
            Decimal("0.90"),
            valores[2],
        )
        with pytest.raises(ValueError, match=f"rejeição {regra}"):
            _validar(_valores(tributacao_regular=regular))

    @pytest.mark.parametrize(
        ("campo", "aliquota", "regra"),
        [("ibs_uf", "0.05", "316"), ("ibs_mun", "0.05", "321"), ("cbs", "0.80", "326")],
    )
    def test_aliquota_do_ano_pelo_motor(self, campo: str, aliquota: str, regra: str) -> None:
        valor = f"{Decimal(aliquota):.2f}"
        extra: dict[str, Any] = {campo: _parcela(aliquota, valor)}
        if campo != "cbs":
            outro = "ibs_mun" if campo == "ibs_uf" else "ibs_uf"
            extra["valor_ibs"] = Decimal(valor) + (Decimal("0.10") if outro == "ibs_uf" else 0)
        with pytest.raises(ValueError, match=f"rejeição {regra}"):
            _validar(_valores(**extra))

    def test_homologacao_de_2026_aceita_aliquotas_de_2027(self) -> None:
        valores = _valores(ibs_uf=_parcela("0.05", "0.05"), ibs_mun=_parcela("0.05", "0.05"))
        _validar(valores, homologacao=True)
        with pytest.raises(ValueError, match="rejeição 316"):
            _validar(valores)

    def test_ano_sem_aliquota_publicada_nao_e_conferido(self) -> None:
        livre = _valores(ibs_uf=_parcela("9", "9"), valor_ibs=Decimal("9"), cbs=_parcela("9", "9"))
        _validar(livre, emissao=date(2029, 1, 1))
        # Em 2028 só a CBS não tem número: o IBS é 0,05 % para a UF e 0,05 % para o município (art. 344).
        ibs = _parcela("0.05", "0.05")
        _validar(
            _valores(ibs_uf=ibs, ibs_mun=ibs, cbs=_parcela("9", "9")), emissao=date(2028, 1, 1)
        )
        with pytest.raises(reforma.RecusaPelasTabelas) as exc:
            _validar(livre, emissao=date(2027, 3, 1))
        assert [str(d["regra"]).rsplit(" ", 1)[1] for d in exc.value.detalhes] == [
            "316",
            "321",
            "326",
        ]

    @pytest.mark.parametrize(
        ("funcao", "valor", "padrao"),
        [
            (reforma.valor_rtc, Decimal("1.234"), "2 casas"),
            (reforma.valor_rtc, Decimal("-1"), "inválido"),
            (reforma.percentual_rtc, Decimal("1.23456"), "4 casas"),
            (reforma.percentual_rtc, Decimal("NaN"), "inválido"),
        ],
    )
    def test_formatos_do_leiaute(self, funcao, valor: Decimal, padrao: str) -> None:
        with pytest.raises(ValueError, match=padrao):
            funcao(valor, "campo")

    def test_percentual_com_4_casas(self) -> None:
        assert reforma.percentual_rtc(Decimal("0.1234"), "p") == "0.1234"
        assert reforma.percentual_rtc(Decimal("1"), "p") == "1.00"


class TestSimplesNacional:
    SN = reforma.SimplesNacional(Decimal("1"), Decimal("1"), Decimal("1"), Decimal("1"))
    SO_CBS = reforma.SimplesNacional(aliquota_cbs=Decimal("1"), valor_cbs=Decimal("1"))

    @pytest.mark.parametrize(
        ("crt", "regime", "ibscbs", "regra"),
        [
            ("1", "2", None, "1090"),
            ("3", "1", None, "1091"),
            ("4", "1", None, "1092"),
            ("4", None, reforma.IbsCbs("000", "000001", simples=SN), "1107"),
            ("1", None, reforma.IbsCbs("000", "000001", valores=_valores(), simples=SN), "1100"),
            ("1", None, reforma.IbsCbs("000", "000001", simples=SO_CBS), "1101"),
            ("1", "1", reforma.IbsCbs("000", "000001", simples=SN), "1102"),
            ("3", "4", reforma.IbsCbs("000", "000001", simples=SN), "1102"),
            ("2", None, reforma.IbsCbs("000", "000001"), "1103"),
            ("2", None, reforma.IbsCbs("000", "000001", simples=SN), "1104"),
            ("3", "3", reforma.IbsCbs("000", "000001"), "1106"),
            ("3", "3", reforma.IbsCbs("000", "000001", simples=SN), "1106"),
            ("3", "2", reforma.IbsCbs("000", "000001", simples=SN), "1105"),
            ("3", "2", reforma.IbsCbs("410", "410001", simples=SO_CBS), "1105"),
            ("3", "2", reforma.IbsCbs("999", "999999", simples=SN), "1105"),
        ],
    )
    def test_regras(self, crt: str, regime: str | None, ibscbs, regra: str) -> None:
        """NT CT-e 2026.005 SN v1.02: em produção, a 1101 e as 1103 a 1106 só valem desde 01/03/2027 (pp. 6 a 8)."""

        def validar(dia: date, homologacao: bool) -> None:
            reforma.validar_regime(
                ibscbs, crt=crt, regime=regime, emissao=dia, homologacao=homologacao
            )

        for dia, homologacao in ((date(2026, 12, 20), True), (date(2027, 3, 1), False)):
            with pytest.raises(ValueError, match=f"rejeição {regra}"):
                validar(dia, homologacao)
        for dia in (date(2026, 12, 20), date(2027, 1, 1), date(2027, 2, 28)):
            if regra in {"1101", "1103", "1104", "1105", "1106"}:
                validar(dia, False)
                continue
            with pytest.raises(ValueError, match=f"rejeição {regra}"):
                validar(dia, False)

    @pytest.mark.parametrize(
        ("crt", "regime", "ibscbs"),
        [
            ("1", None, reforma.IbsCbs("000", "000001", simples=SN)),
            ("2", None, reforma.IbsCbs("000", "000001", simples=SO_CBS)),
            ("3", "2", reforma.IbsCbs("000", "000001", valores=_valores(), simples=SN)),
            ("3", None, None),
            ("4", None, reforma.IbsCbs("410", "410001")),
            # §6, regra 01: imunidade e não incidência não levam o gIBSCBS (314), nem na opção pendente.
            ("3", "2", reforma.IbsCbs("410", "410001", simples=SN)),
        ],
    )
    def test_combinacoes_aceitas(self, crt: str, regime: str | None, ibscbs) -> None:
        for homologacao in (True, False):
            reforma.validar_regime(
                ibscbs, crt=crt, regime=regime, emissao=date(2027, 3, 1), homologacao=homologacao
            )


class TestBordaDoIbsCbs:
    def test_pares_da_parcela(self) -> None:
        base = {"aliquota": "0.9", "valor": "0.9"}
        with pytest.raises(ValidationError, match="vão juntos"):
            CTeIn(
                **pedido(
                    ibscbs=ibscbs_2026(
                        valores={
                            **ibscbs_2026()["valores"],
                            "cbs": {**base, "percentual_reducao": "1"},
                        }
                    )
                )
            )
        with pytest.raises(ValidationError, match="exige valor_devolvido"):
            CTeIn(
                **pedido(
                    ibscbs=ibscbs_2026(
                        valores={
                            **ibscbs_2026()["valores"],
                            "cbs": {**base, "percentual_devolvido": "1"},
                        }
                    )
                )
            )

    def test_pares_do_simples(self) -> None:
        with pytest.raises(ValidationError, match="aliquota_ibs e valor_ibs"):
            CTeIn(**pedido(ibscbs=ibscbs_2026(simples_nacional={"aliquota_ibs": "1"})))

    @pytest.mark.parametrize("campo", ["aliquota_ibs", "valor_ibs", "aliquota_cbs", "valor_cbs"])
    async def test_rota_recusa_o_par_incompleto_do_simples_antes_de_gastar_numero(
        self, cliente, tenant_pronto, campo: str
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        completo = {"aliquota_ibs": "1", "valor_ibs": "1", "aliquota_cbs": "1", "valor_cbs": "1"}
        incompleto = {k: v for k, v in completo.items() if k != campo}
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=pedido(numero=None, chave=None, ibscbs=ibscbs_2026(simples_nacional=incompleto)),
            headers=cab,
        )
        assert resposta.status_code == 422, resposta.text
        assert campo.replace("aliquota", "valor") in resposta.text or "vão juntas" in resposta.text

    @pytest.mark.parametrize(
        "simples",
        [
            reforma.SimplesNacional(
                aliquota_ibs=Decimal("1"), aliquota_cbs=Decimal("1"), valor_cbs=Decimal("1")
            ),
            reforma.SimplesNacional(
                aliquota_ibs=Decimal("1"), valor_ibs=Decimal("1"), valor_cbs=Decimal("1")
            ),
            reforma.SimplesNacional(
                valor_ibs=Decimal("1"), aliquota_cbs=Decimal("1"), valor_cbs=Decimal("1")
            ),
            reforma.SimplesNacional(
                aliquota_ibs=Decimal("1"), valor_ibs=Decimal("1"), aliquota_cbs=Decimal("1")
            ),
        ],
        ids=["ibs-sem-valor", "cbs-sem-aliquota", "ibs-sem-aliquota", "cbs-sem-valor"],
    )
    def test_dominio_recusa_o_par_incompleto_do_simples(self, simples) -> None:
        """No domínio o grupo só existe com alíquota **e** valor: o XML omite o par incompleto, e a
        conferência local o dava por presente (passava sem gIBSSN/gCBSSN)."""
        ibscbs = reforma.IbsCbs("000", "000001", simples=simples)
        with pytest.raises(ValueError, match="alíquota e valor"):
            reforma.validar_regime(
                ibscbs, crt="1", regime=None, emissao=date(2026, 12, 20), homologacao=False
            )

    def test_email_no_padrao_novo_do_xsd(self) -> None:
        with pytest.raises(ValidationError, match="pattern"):
            CTeIn(**pedido(remetente=pessoa("R", email="a b@c.com")))


# ---------------------------------------------------------------------------
# DACTE com o que o gerador montou
# ---------------------------------------------------------------------------


def _texto_dacte(documento: etree._Element) -> str:
    """DACTE do documento sem protocolo dentro do `cteProc`, como a rota de contingência o guarda."""
    proc = etree.Element(f"{{{NS}}}cteProc", nsmap={None: NS}, versao="4.00")
    proc.append(documento)
    return colapsar(texto_normalizado(gerar_dacte(extrair_dacte(etree.tostring(proc)))))


class TestDacte:
    def test_imprime_os_grupos_novos(self) -> None:
        corpo = pedido(
            tipo_servico="2",
            ind_ie_tomador="9",
            documentos_anteriores=[
                {
                    "cnpj": CNPJ,
                    "ie": "123456789",
                    "uf": "GO",
                    "nome": "ANTERIOR",
                    "chaves_cte": [chave_cte(numero=9)],
                    "papeis": [
                        {"tipo": "07", "serie": "1", "numero": "55", "data_emissao": "2026-11-01"}
                    ],
                }
            ],
            chaves_documentos=[],
            outros_documentos=[
                {"tipo": "65", "descricao": "CUPOM", "numero": "10", "valor": "10.00"}
            ],
            icms={
                "grupo": "ICMS90",
                "base": "100.00",
                "aliquota": "12.00",
                "valor": "12.00",
                "desoneracao": {"valor": "1.00", "codigo_beneficio": "GO123456"},
            },
            icms_uf_fim={
                "base": "100.00",
                "percentual_fcp": "2.00",
                "aliquota_interna": "18.00",
                "aliquota_interestadual": "12.00",
                "valor_fcp": "2.00",
                "valor_uf_fim": "6.00",
                "valor_uf_inicio": "0.00",
            },
            ibscbs=ibscbs_2026(),
            valor_total_dfe="100.00",
            valor_total_tributos="13.00",
            informacoes_fisco="NOTA AO FISCO",
            observacoes="ENTREGA AGENDADA",
            observacoes_contribuinte=[{"campo": "PEDIDO", "texto": "777"}],
            carga={
                **pedido()["carga"],
                "valor_averbacao": "5000.00",
                "outras_caracteristicas": "FRAGIL",
            },
        )
        documento = gerar(CTeIn(**corpo).para_dominio(ambiente="2"))
        texto = _texto_dacte(documento)
        for trecho in (
            "NAT. DA OPERAÇÃO 6353 - ",
            "INDICADOR DE IE DO TOMADOR 9-Não contribuinte",
            "IE 0734567890123",
            "PESO BRUTO (KG) 10,0000",
            "VALOR PARA AVERBAÇÃO 5.000,00",
            "OUTRAS CARACTERÍSTICAS DA CARGA FRAGIL",
            "NFC-e CUPOM 10 10,00",
            "ANTERIOR: 07 série 1 nº 55",
            f"ANTERIOR: {chave_cte(numero=9)}",
            "ICMS DESONERADO 1,00 (cBenef GO123456)",
            "VALOR TOTAL DOS TRIBUTOS 13,00",
            "PARTILHA DO ICMS COM A UF DE TÉRMINO",
            "ICMS PARA A UF DE TÉRMINO 6,00",
            "IBS E CBS",
            "CST IBS/CBS 000",
            "VALOR DA CBS 0,90",
            "VALOR TOTAL DO DOCUMENTO 100,00",
            "OBSERVAÇÕES GERAIS ENTREGA AGENDADA",
            "USO EXCLUSIVO DO EMISSOR DO CT-E",
            "777",
            "INFORMAÇÕES AO FISCO NOTA AO FISCO",
            "INÍCIO DA PRESTAÇÃO GOIANIA/GO",
            "TÉRMINO DA PRESTAÇÃO BRASILIA/DF",
        ):
            assert trecho in texto, trecho

    def test_dce_e_multimodal(self) -> None:
        papeis = {"expedidor": pessoa("EXP"), "recebedor": pessoa("REC", cnpj=CNPJ_DESTINATARIO)}
        doc = gerar(
            _dominio(
                tipo_servico="4",
                chaves_documentos=[],
                chaves_multimodal=[chave_cte(numero=8)],
                **papeis,
            )
        )
        texto = _texto_dacte(doc)
        assert chave_em_blocos(chave_cte(numero=8)) in texto and "MULTIMODAL" in texto
        doc = gerar(_dominio(chaves_documentos=[], chaves_dce=[CHAVE_DCE]))
        texto = _texto_dacte(doc)
        assert chave_em_blocos(CHAVE_DCE) in texto and "DC-e" in texto

    def test_ibscbs_sem_valores_imprime_so_o_que_existe(self) -> None:
        texto = _texto_dacte(
            gerar(
                _dominio(ibscbs={"cst": "410", "c_class_trib": "410001"}, valor_total_dfe="100.00")
            )
        )
        assert "CST IBS/CBS 410" in texto and "VALOR DA CBS" not in texto

    def test_sem_imp_e_sem_observacoes(self) -> None:
        documento = gerar(dados())
        inf = documento.find(f"{{{NS}}}infCte")
        inf.remove(inf.find(f"{{{NS}}}imp"))
        texto = _texto_dacte(documento)
        assert "IBS E CBS" not in texto


# ---------------------------------------------------------------------------
# Tipos do CT-e (tpCTe 0, 1 e 3) e o que fica recusado (simplificado e outros modais)
# ---------------------------------------------------------------------------


def _complementar(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tipo_cte": "1",
        "carga": None,
        "rntrc": None,
        "chaves_documentos": [],
        "chaves_complementadas": [chave_cte(numero=5)],
    }
    base.update(extra)
    return base


class TestTiposDeCTe:
    def test_complementar_valida_no_xsd(self, certificado) -> None:
        corpo = pedido(
            **_complementar(chaves_complementadas=[chave_cte(numero=5), chave_cte(numero=6)])
        )
        raiz = etree.fromstring(
            gerar_assinado(CTeIn(**corpo).para_dominio(ambiente="2"), certificado)
        )
        inf = raiz.find(f"{{{NS}}}infCte")
        assert _t(inf, "ide/tpCTe") == "1"
        assert inf.find(f"{{{NS}}}infCTeNorm") is None
        assert [e.findtext(f"{{{NS}}}chCTe") for e in inf.iter(f"{{{NS}}}infCteComp")] == [
            chave_cte(numero=5),
            chave_cte(numero=6),
        ]

    def test_substituicao_valida_no_xsd(self, certificado) -> None:
        corpo = pedido(
            tipo_cte="3", substituicao={"chave": chave_cte(numero=4), "altera_tomador": True}
        )
        raiz = etree.fromstring(
            gerar_assinado(CTeIn(**corpo).para_dominio(ambiente="2"), certificado)
        )
        inf = raiz.find(f"{{{NS}}}infCte")
        assert _t(inf, "ide/tpCTe") == "3"
        assert _t(inf, "infCTeNorm/infCteSub/chCte") == chave_cte(numero=4)
        assert _t(inf, "infCTeNorm/infCteSub/indAlteraToma") == "1"

    def test_substituicao_sem_alterar_tomador(self) -> None:
        documento = gerar(_dominio(tipo_cte="3", substituicao={"chave": chave_cte(numero=4)}))
        assert _t(documento, "infCte/infCTeNorm/infCteSub/indAlteraToma") is None

    def test_regras_do_complementar(self) -> None:
        def complementar(**extra: Any):
            return replace(
                dados(),
                **{
                    **{"tipo_cte": "1", "carga": None, "rntrc": None, "chaves_documentos": ()},
                    **extra,
                },
            )

        with pytest.raises(ValueError, match="retire carga, rntrc"):
            gerar(
                complementar(
                    carga=dados().carga,
                    rntrc="12345678",
                    chaves_complementadas=(chave_cte(numero=5),),
                )
            )
        with pytest.raises(ValueError, match="rejeição 459"):
            gerar(complementar())
        with pytest.raises(ValueError, match="no máximo 10"):
            gerar(
                complementar(chaves_complementadas=tuple(chave_cte(numero=n) for n in range(2, 13)))
            )
        with pytest.raises(ValueError, match="rejeição 907"):
            gerar(complementar(chaves_complementadas=(chave_cte(numero=5),) * 2))
        with pytest.raises(ValueError, match="rejeição 849"):
            gerar(complementar(chaves_complementadas=(chave_nfe(),)))
        from notasbr.chave import montar_chave

        outro = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=CNPJ_DESTINATARIO,
            modelo="57",
            serie="1",
            numero="5",
            tp_emis="1",
            c_nf="1",
        )
        with pytest.raises(ValueError, match="rejeição 269"):
            gerar(complementar(chaves_complementadas=(outro,)))
        svc = {"chave": chave_cte(tp_emis="7"), "tipo_emissao": "7"}
        with pytest.raises(ValueError, match="rejeição 517"):
            gerar(complementar(chaves_complementadas=(chave_cte(numero=5),), **svc))

    def test_regras_da_substituicao(self) -> None:
        from app.cte.gerador import Substituicao

        from notasbr.chave import montar_chave

        _rejeita("rejeição 505", tipo_cte="3")
        offline = {
            "chave": chave_cte(tp_emis="2"),
            "tipo_emissao": "2",
            "dh_cont": datetime(2026, 11, 26, 11, 0).astimezone(),
            "justificativa": "AUTORIZADOR FORA DO AR",
            "data_emissao": datetime(2026, 11, 26, 12, 0).astimezone(),
        }
        _rejeita(
            "rejeição 503", tipo_cte="3", substituicao=Substituicao(chave_cte(numero=4)), **offline
        )
        _rejeita("rejeição 847", tipo_cte="3", substituicao=Substituicao(chave_nfe()))
        outro = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=CNPJ_DESTINATARIO,
            modelo="57",
            serie="1",
            numero="4",
            tp_emis="1",
            c_nf="1",
        )
        _rejeita("rejeição 510", tipo_cte="3", substituicao=Substituicao(outro))

    def test_grupos_fora_do_tipo(self) -> None:
        from app.cte.gerador import Substituicao

        _rejeita("só no CT-e complementar", chaves_complementadas=(chave_cte(numero=5),))
        _rejeita("só no CT-e de substituição", substituicao=Substituicao(chave_cte(numero=4)))
        _rejeita("exigem a carga", carga=None)
        _rejeita("tpCTe\\) '2'", tipo_cte="2")

    @pytest.mark.parametrize("tipo", ["5", "6"])
    def test_simplificado_recusa_com_motivo(self, tipo: str) -> None:
        with pytest.raises(ValidationError, match="CT-e Simplificado"):
            CTeIn(**pedido(tipo_cte=tipo))
