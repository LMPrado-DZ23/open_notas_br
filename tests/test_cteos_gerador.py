"""Gerador do CT-e OS (modelo 67): XML assinado e validado no XSD oficial, e as regras locais do Anexo I.

Todo XML que sai daqui passa por `gerar_assinado`, que valida o documento em `cteOS_v4.00.xsd` **e** o
`rodoOS` em `cteModalRodoviarioOS_v4.00.xsd` — o XSD principal aceita qualquer coisa em `infModal`.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.cteos import (
    SCHEMA_CTEOS,
    ErroCTeOS,
    TipoServicoOS,
    _schema,
    ler_xml,
    validar,
    validar_no_schema,
)
from app.cteos.gerador import (
    DocumentoReferenciado,
    Emitente,
    Endereco,
    Fretamento,
    Icms00,
    Icms20,
    Icms45,
    Icms90,
    IcmsOutraUF,
    IcmsSN,
    Local,
    ModalRodoviarioOS,
    Tomador,
    TributosFederais,
    Veiculo,
    gerar,
    gerar_assinado,
)
from app.cteos.grupos import ComponenteGTVe, GTVe
from lxml import etree

from tests.cteos_comum import CHAVE_BPE, CNPJ, EMISSAO, NS, chave_bpe, chave_os, dados, endereco

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _no(raiz: etree._Element, caminho: str) -> etree._Element:
    alvo = raiz.find(caminho.replace("cte:", f"{{{NS}}}"))
    assert alvo is not None, caminho
    return alvo


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return _no(raiz, caminho).text


def _valores() -> dict:
    """Transporte de valores: sem modal (829), com tomador (757) e com o fim da prestação (380)."""
    return {
        "tipo_servico": TipoServicoOS.VALORES,
        "modal": None,
        "inicio": None,
        "fim": Local("5208707", "GOIANIA", "GO"),
        "tributos_federais": None,
        "cfop": "5357",
        "natureza_operacao": "TRANSPORTE DE VALORES",
        "gtves": (GTVe(chave_bpe(modelo="64"), (ComponenteGTVe("1", Decimal("1000.00")),)),),
    }


def _bagagem() -> dict:
    """Excesso de bagagem: modal obrigatório (798), documento referenciado obrigatório, tomador opcional."""
    return {
        "tipo_servico": TipoServicoOS.EXCESSO_BAGAGEM,
        "tomador": None,
        "inicio": None,
        "fim": None,
        "tributos_federais": None,
        "modal": ModalRodoviarioOS(nro_reg_estadual="1" * 25),
        "documentos_referenciados": (DocumentoReferenciado(chave_bpe=CHAVE_BPE),),
    }


class TestGeracaoValidaNoXSD:
    def test_transporte_de_pessoas_assinado_valida(self, certificado) -> None:
        xml = gerar_assinado(dados(), certificado)
        raiz = etree.fromstring(xml)
        assert raiz.tag == f"{{{NS}}}CTeOS"
        assert raiz.get("versao") == "4.00"
        assert raiz.find(f"{{{NS_DSIG}}}Signature") is not None
        assert _texto(raiz, "cte:infCte/cte:ide/cte:mod") == "67"
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpServ") == "6"
        assert _texto(raiz, "cte:infCte/cte:ide/cte:modal") == "01"
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpAmb") == "2"
        assert _texto(raiz, "cte:infCte/cte:ide/cte:cCT") == "12345678"
        assert _no(raiz, "cte:infCte").get("Id") == f"CTe{chave_os()}"
        rodo = "cte:infCte/cte:infCTeNorm/cte:infModal/cte:rodoOS"
        assert _texto(raiz, f"{rodo}/cte:TAF") == "123456789012"
        assert _texto(raiz, f"{rodo}/cte:infFretamento/cte:dhViagem") == "2026-11-27T08:00:00-03:00"
        # Valores vêm do pedido, sem arredondamento nem cálculo.
        assert _texto(raiz, "cte:infCte/cte:imp/cte:ICMS/cte:ICMS00/cte:vICMS") == "120.00"
        assert _texto(raiz, "cte:infCte/cte:imp/cte:infTribFed/cte:vINSS") == "110.00"

    def test_assinatura_referencia_o_infcte(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        referencia = raiz.find(f".//{{{NS_DSIG}}}Reference")
        assert referencia is not None
        assert referencia.get("URI") == f"#CTe{chave_os()}"

    def test_transporte_de_valores_valida_sem_modal(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(**_valores()), certificado))
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpServ") == "7"
        assert raiz.find(f".//{{{NS}}}infModal") is None
        assert raiz.find(f".//{{{NS}}}cMunIni") is None

    def test_excesso_de_bagagem_valida_sem_tomador(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(**_bagagem()), certificado))
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpServ") == "8"
        assert raiz.find(f"{{{NS}}}infCte/{{{NS}}}toma") is None
        assert _texto(raiz, "cte:infCte/cte:infCTeNorm/cte:infDocRef/cte:chBPe") == CHAVE_BPE
        assert (
            _texto(raiz, "cte:infCte/cte:infCTeNorm/cte:infModal/cte:rodoOS/cte:NroRegEstadual")
            == "1" * 25
        )

    def test_grupos_opcionais_completos_validam(self, certificado) -> None:
        completo = dados(
            emitente=Emitente(
                cnpj=CNPJ,
                ie="123456789",
                nome="TRANSPORTADORA TESTE",
                nome_fantasia="TRANSP",
                crt="1",
                endereco=Endereco(**endereco(complemento="SALA 1", cep="74000000")),
                fone="6233334444",
            ),
            tomador=Tomador(
                nome="PASSAGEIRO TESTE",
                cpf="12345678909",
                ie="ISENTO",
                nome_fantasia="PASSAGEIRO",
                fone="62999998888",
                email="passageiro@exemplo.com.br",
                endereco=Endereco(**endereco()),
            ),
            ind_ie_tomador="9",
            percurso=("MG",),
            fim=Local("3106200", "BELO HORIZONTE", "MG"),
            observacoes="VIAGEM DE TESTE",
            valor_total_tributos=Decimal("150.00"),
            informacoes_fisco="INFORMACAO AO FISCO",
            tributos_federais=TributosFederais(
                pis=Decimal("6.50"),
                cofins=Decimal("30.00"),
                ir=Decimal("15.00"),
                inss=Decimal("110.00"),
                csll=Decimal("10.00"),
            ),
            modal=ModalRodoviarioOS(
                taf="123456789012",
                veiculo=Veiculo(placa="ABC1D23", renavam="123456789", uf="GO"),
                fretamento=Fretamento(tipo="2"),
            ),
            documentos_referenciados=(
                DocumentoReferenciado(
                    numero="123",
                    serie="1",
                    subserie="2",
                    data_emissao=date(2026, 11, 25),
                    valor=Decimal("10.00"),
                ),
            ),
            formato_impressao="2",
        )
        raiz = etree.fromstring(gerar_assinado(completo, certificado))
        assert _texto(raiz, "cte:infCte/cte:compl/cte:xObs") == "VIAGEM DE TESTE"
        assert _texto(raiz, "cte:infCte/cte:ide/cte:infPercurso/cte:UFPer") == "MG"
        assert _texto(raiz, "cte:infCte/cte:toma/cte:CPF") == "12345678909"
        assert _texto(raiz, "cte:infCte/cte:toma/cte:email") == "passageiro@exemplo.com.br"
        assert _texto(raiz, "cte:infCte/cte:emit/cte:enderEmit/cte:fone") == "6233334444"
        assert _texto(raiz, "cte:infCte/cte:infCTeNorm/cte:infDocRef/cte:dEmi") == "2026-11-25"
        assert raiz.find(f".//{{{NS}}}infFretamento/{{{NS}}}dhViagem") is None
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpImp") == "2"

    def test_ambiente_de_producao_vai_para_tpamb(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(ambiente="1"), certificado))
        assert _texto(raiz, "cte:infCte/cte:ide/cte:tpAmb") == "1"

    def test_campos_opcionais_ausentes_nao_viram_zero(self) -> None:
        raiz = gerar(dados(**{**_valores(), "quantidade": None, "componentes": ()}))
        for tag in ("infQ", "infTribFed", "vTotTrib", "compl", "infPercurso"):
            assert raiz.find(f".//{{{NS}}}{tag}") is None, tag
        # O `Comp` da GTV-e, obrigatório nela, é outro.
        assert raiz.find(f".//{{{NS}}}vPrest/{{{NS}}}Comp") is None


@pytest.mark.parametrize(
    ("icms", "grupo", "esperado"),
    [
        (
            Icms20(
                reducao_base=Decimal("10.00"),
                base=Decimal("900.00"),
                aliquota=Decimal("12.00"),
                valor=Decimal("108.00"),
            ),
            "ICMS20",
            {"CST": "20", "pRedBC": "10.00", "vICMS": "108.00"},
        ),
        (Icms45(cst="41"), "ICMS45", {"CST": "41"}),
        (
            Icms90(
                base=Decimal("1000.00"),
                aliquota=Decimal("12.00"),
                valor=Decimal("120.00"),
                reducao_base=Decimal("5.00"),
                credito=Decimal("1.00"),
            ),
            "ICMS90",
            {"CST": "90", "pRedBC": "5.00", "vCred": "1.00"},
        ),
        (
            Icms90(base=Decimal("1000.00"), aliquota=Decimal("12.00"), valor=Decimal("120.00")),
            "ICMS90",
            {"CST": "90", "vBC": "1000.00"},
        ),
        (
            IcmsOutraUF(
                base=Decimal("1000.00"),
                aliquota=Decimal("7.00"),
                valor=Decimal("70.00"),
                reducao_base=Decimal("1.00"),
            ),
            "ICMSOutraUF",
            {"CST": "90", "pRedBCOutraUF": "1.00", "vICMSOutraUF": "70.00"},
        ),
        (
            IcmsOutraUF(base=Decimal("1000.00"), aliquota=Decimal("7.00"), valor=Decimal("70.00")),
            "ICMSOutraUF",
            {"CST": "90"},
        ),
        (IcmsSN(), "ICMSSN", {"CST": "90", "indSN": "1"}),
    ],
)
def test_grupos_de_icms_validam_no_xsd(certificado, icms, grupo, esperado) -> None:
    raiz = etree.fromstring(gerar_assinado(dados(icms=icms), certificado))
    alvo = _no(raiz, f"cte:infCte/cte:imp/cte:ICMS/cte:{grupo}")
    for tag, valor in esperado.items():
        assert _texto(alvo, f"cte:{tag}") == valor, tag


class TestRegrasDaChave:
    @pytest.mark.parametrize(
        ("mudanca", "mensagem"),
        [
            ({"chave": "123"}, "44 dígitos"),
            ({"chave": chave_os()[:-1] + "0"}, "dígito verificador"),
            (
                {"chave": chave_os().replace("67001", "57001", 1)[:-1] + "0"},
                "dígito verificador",
            ),
            ({"numero": 2}, "série/número"),
            ({"serie": 2}, "série/número"),
            ({"chave": chave_os(tp_emis="5")}, "tpEmis da chave \\(5\\) diverge"),
            ({"chave": chave_os(tp_emis="8")}, "tpEmis da chave \\(8\\) diverge"),
            ({"tipo_emissao": "4", "chave": chave_os(tp_emis="4")}, "EPEC é só do modelo 57"),
            ({"tipo_emissao": "2", "chave": chave_os(tp_emis="2")}, "rejeição 587"),
            ({"tipo_emissao": "5", "chave": chave_os(tp_emis="5")}, "não é emitido no CT-e OS"),
            ({"chave": chave_os(c_uf="35")}, "247"),
            ({"serie": 890}, "670"),
            ({"ambiente": "3"}, "ambiente"),
        ],
    )
    def test_recusa(self, mudanca, mensagem) -> None:
        with pytest.raises(ValueError, match=mensagem):
            gerar(dados(**mudanca))

    def test_modelo_57_recusa(self) -> None:
        from notasbr.chave import montar_chave

        chave_57 = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=CNPJ,
            modelo="57",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="12345678",
        )
        with pytest.raises(ValueError, match="modelo diferente de 67"):
            gerar(dados(chave=chave_57))

    def test_cnpj_do_emitente_diferente_da_chave_recusa(self) -> None:
        outro = dataclasses.replace(dados().emitente, cnpj="11444777000161")
        with pytest.raises(ValueError, match="CNPJ do emitente"):
            gerar(dados(emitente=outro))

    def test_cnpj_do_emitente_com_digito_errado_recusa_mesmo_batendo_com_a_chave(self) -> None:
        """Chamada direta do gerador: o domínio não passa pelo `Cnpj` do schema, e a chave não confere o dígito do CNPJ."""
        from notasbr.chave import montar_chave

        errado = CNPJ[:-1] + str((int(CNPJ[-1]) + 1) % 10)
        chave = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=errado,
            modelo="67",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="12345678",
        )
        emitente = dataclasses.replace(dados().emitente, cnpj=errado)
        with pytest.raises(
            ValueError, match=r"^CNPJ do emitente inválido: o dígito verificador não confere$"
        ):
            gerar(dados(emitente=emitente, chave=chave))

    def test_responsavel_tecnico_fecha_o_infcte_sem_csrt(self) -> None:
        from app.nfe.responsavel_tecnico import ResponsavelTecnico

        responsavel = ResponsavelTecnico(CNPJ, "Contato", "c@x.invalido", "6232221111")
        inf = _no(gerar(dados(responsavel_tecnico=responsavel)), "cte:infCte")
        resp = inf[-1]
        assert resp.tag == f"{{{NS}}}infRespTec"
        assert [(etree.QName(e).localname, e.text) for e in resp] == [
            ("CNPJ", CNPJ),
            ("xContato", "Contato"),
            ("email", "c@x.invalido"),
            ("fone", "6232221111"),
        ]
        assert not any(e.tag.endswith("infRespTec") for e in gerar(dados()).iter())

    def test_data_sem_fuso_recusa(self) -> None:
        with pytest.raises(ValueError, match="fuso"):
            gerar(dados(data_emissao=EMISSAO.replace(tzinfo=None)))


class TestRegrasDeValor:
    def test_valor_acima_do_limite_recusa(self) -> None:
        with pytest.raises(ValueError, match="650"):
            gerar(dados(valor_total=Decimal("10000000.00"), valor_receber=Decimal("1.00")))

    def test_valor_a_receber_maior_que_prestacao_recusa(self) -> None:
        with pytest.raises(ValueError, match="531"):
            gerar(dados(valor_receber=Decimal("1000.01")))

    def test_icms_divergente_da_base_vezes_aliquota_recusa(self) -> None:
        icms = Icms00(base=Decimal("1000.00"), aliquota=Decimal("12.00"), valor=Decimal("120.02"))
        with pytest.raises(ValueError, match="675"):
            gerar(dados(icms=icms))

    def test_icms_dentro_da_tolerancia_passa(self) -> None:
        icms = Icms00(base=Decimal("1000.00"), aliquota=Decimal("12.00"), valor=Decimal("120.01"))
        assert gerar(dados(icms=icms)) is not None

    def test_dinheiro_com_tres_casas_recusa_sem_arredondar(self) -> None:
        with pytest.raises(ValueError, match="casas decimais"):
            gerar(dados(valor_total=Decimal("1000.001"), valor_receber=Decimal("1.00")))

    def test_quantidade_com_cinco_casas_recusa(self) -> None:
        with pytest.raises(ValueError, match="qCarga"):
            gerar(dados(quantidade=Decimal("1.00001")))

    def test_valor_negativo_recusa(self) -> None:
        with pytest.raises(ValueError, match="negativo"):
            gerar(dados(valor_receber=Decimal("-1.00")))

    def test_valor_nao_numerico_recusa(self) -> None:
        with pytest.raises(ValueError, match="numérico"):
            gerar(dados(quantidade=Decimal("NaN")))


class TestRegrasPorTipoDeServico:
    def test_pessoas_sem_inicio_e_fim_recusa(self) -> None:
        with pytest.raises(ValueError, match="751/752"):
            gerar(dados(fim=None))

    @pytest.mark.parametrize("servico", [TipoServicoOS.PESSOAS, TipoServicoOS.VALORES])
    def test_pessoas_e_valores_sem_tomador_recusa(self, servico) -> None:
        extra = _valores() if servico is TipoServicoOS.VALORES else {}
        with pytest.raises(ValueError, match="757"):
            gerar(dados(**{**extra, "tomador": None}))

    @pytest.mark.parametrize("servico", [TipoServicoOS.PESSOAS, TipoServicoOS.EXCESSO_BAGAGEM])
    def test_pessoas_e_bagagem_sem_modal_recusa(self, servico) -> None:
        extra = _bagagem() if servico is TipoServicoOS.EXCESSO_BAGAGEM else {}
        with pytest.raises(ValueError, match="798"):
            gerar(dados(**{**extra, "modal": None}))

    def test_valores_com_modal_recusa(self) -> None:
        with pytest.raises(ValueError, match="829"):
            gerar(dados(**{**_valores(), "modal": ModalRodoviarioOS(taf="123456789012")}))

    def test_operacao_interna_sem_registro_estadual_recusa(self) -> None:
        with pytest.raises(ValueError, match="839"):
            gerar(dados(fim=Local("5201405", "APARECIDA DE GOIANIA", "GO")))

    def test_operacao_interna_com_registro_estadual_passa(self) -> None:
        modal = ModalRodoviarioOS(nro_reg_estadual="1" * 25, fretamento=Fretamento(tipo="2"))
        raiz = gerar(dados(fim=Local("5201405", "APARECIDA DE GOIANIA", "GO"), modal=modal))
        assert raiz.find(f".//{{{NS}}}NroRegEstadual") is not None

    def test_interestadual_sem_taf_recusa(self) -> None:
        modal = ModalRodoviarioOS(nro_reg_estadual="1" * 25, fretamento=Fretamento(tipo="2"))
        with pytest.raises(ValueError, match="840"):
            gerar(dados(modal=modal))

    def test_exterior_dispensa_taf_e_registro_estadual(self) -> None:
        modal = ModalRodoviarioOS(nro_reg_estadual="1" * 25, fretamento=Fretamento(tipo="2"))
        raiz = gerar(dados(fim=Local("9999999", "EXTERIOR", "EX"), modal=modal))
        assert _texto(raiz, "cte:infCte/cte:ide/cte:UFFim") == "EX"

    def test_pessoas_sem_fretamento_recusa(self) -> None:
        with pytest.raises(ValueError, match="fretamento é obrigatória"):
            gerar(dados(modal=ModalRodoviarioOS(taf="123456789012")))

    def test_fretamento_eventual_sem_data_da_viagem_recusa(self) -> None:
        modal = ModalRodoviarioOS(taf="123456789012", fretamento=Fretamento(tipo="1"))
        with pytest.raises(ValueError, match="fretamento eventual"):
            gerar(dados(modal=modal))

    def test_data_da_viagem_anterior_a_emissao_recusa(self) -> None:
        modal = ModalRodoviarioOS(
            taf="123456789012", fretamento=Fretamento(tipo="1", dh_viagem=EMISSAO)
        )
        with pytest.raises(ValueError, match="superiores à data de emissão"):
            gerar(dados(modal=modal))

    def test_data_da_viagem_sem_fuso_recusa(self) -> None:
        sem_fuso = (EMISSAO + timedelta(days=1)).replace(tzinfo=None)
        modal = ModalRodoviarioOS(
            taf="123456789012", fretamento=Fretamento(tipo="2", dh_viagem=sem_fuso)
        )
        with pytest.raises(ValueError, match="dhViagem"):
            gerar(dados(modal=modal))

    @pytest.mark.parametrize(
        "modal",
        [
            ModalRodoviarioOS(),
            ModalRodoviarioOS(taf="123456789012", nro_reg_estadual="1" * 25),
        ],
    )
    def test_modal_exige_exatamente_um_registro(self, modal) -> None:
        with pytest.raises(ValueError, match="exatamente um: TAF"):
            gerar(dados(modal=modal))

    @pytest.mark.parametrize("federais", [None, TributosFederais(pis=Decimal("1.00"))])
    def test_pessoas_com_tomador_pj_sem_inss_recusa(self, federais) -> None:
        with pytest.raises(ValueError, match="760"):
            gerar(dados(tributos_federais=federais))

    def test_pessoas_com_tomador_pf_dispensa_inss(self) -> None:
        tomador = Tomador(nome="PASSAGEIRO", cpf="12345678909", endereco=Endereco(**endereco()))
        assert gerar(dados(tomador=tomador, tributos_federais=None, ind_ie_tomador="9")) is not None

    def test_bagagem_sem_documento_referenciado_recusa(self) -> None:
        with pytest.raises(ValueError, match="excesso de bagagem"):
            gerar(dados(**{**_bagagem(), "documentos_referenciados": ()}))

    @pytest.mark.parametrize(
        "tomador",
        [
            Tomador(nome="SEM DOC", endereco=Endereco(**endereco())),
            Tomador(nome="DOIS", cnpj=CNPJ, cpf="12345678909", endereco=Endereco(**endereco())),
        ],
    )
    def test_tomador_exige_um_documento(self, tomador) -> None:
        with pytest.raises(ValueError, match="exatamente um documento"):
            gerar(dados(**{**_valores(), "tomador": tomador}))

    @pytest.mark.parametrize(
        ("documento", "mensagem"),
        [
            (DocumentoReferenciado(), "chave do BP-e ou número"),
            (DocumentoReferenciado(chave_bpe=CHAVE_BPE, numero="1"), "chave do BP-e ou número"),
            (DocumentoReferenciado(numero="1"), "número e data"),
            (DocumentoReferenciado(data_emissao=date(2026, 11, 25)), "número e data"),
        ],
    )
    def test_documento_referenciado_invalido_recusa(self, documento, mensagem) -> None:
        with pytest.raises(ValueError, match=mensagem):
            gerar(dados(**{**_bagagem(), "documentos_referenciados": (documento,)}))


class TestValidacaoNoSchema:
    def test_xml_malformado_recusa(self) -> None:
        with pytest.raises(ErroCTeOS, match="malformado"):
            validar(b"<CTeOS")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroCTeOS, match="DOCTYPE"):
            ler_xml(b'<!DOCTYPE x [<!ENTITY e "x">]><CTeOS/>')

    def test_sem_assinatura_o_xsd_recusa(self) -> None:
        xml = etree.tostring(gerar(dados()))
        with pytest.raises(ErroCTeOS, match="leiaute do CT-e OS"):
            validar(xml)

    def test_schema_ausente_recusa(self, tmp_path: Path) -> None:
        with pytest.raises(ErroCTeOS, match="ausente"):
            _schema(tmp_path / "nao-existe.xsd")

    def test_schema_valido_aceita_elemento(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        validar_no_schema(raiz, SCHEMA_CTEOS, rotulo="CT-e OS")


class TestModalValidadoAParte:
    """O XSD principal aceita qualquer coisa em `infModal` (`xs:any` skip); a validação do modal não."""

    def _alterar(self, xml: bytes, alteracao) -> bytes:
        raiz = etree.fromstring(xml)
        inf_modal = raiz.find(f".//{{{NS}}}infModal")
        assert inf_modal is not None
        alteracao(inf_modal)
        return etree.tostring(raiz)

    def test_rodoos_invalido_recusa_mesmo_passando_no_xsd_principal(self, certificado) -> None:
        def taf_curto(inf_modal: etree._Element) -> None:
            inf_modal[0][0].text = "123"

        xml = self._alterar(gerar_assinado(dados(), certificado), taf_curto)
        # Prova de que o XSD principal sozinho não pega o erro:
        validar_no_schema(etree.fromstring(xml), SCHEMA_CTEOS, rotulo="CT-e OS")
        with pytest.raises(ErroCTeOS, match="modal rodoviário"):
            validar(xml)

    def test_versao_do_modal_diferente_recusa(self, certificado) -> None:
        def versao(inf_modal: etree._Element) -> None:
            # O XSD aceita 4.xx; só 4.00 tem XSD de modal no pacote.
            inf_modal.set("versaoModal", "4.01")

        with pytest.raises(ErroCTeOS, match="versão do modal"):
            validar(self._alterar(gerar_assinado(dados(), certificado), versao))

    def test_outro_modal_recusa(self, certificado) -> None:
        def aereo(inf_modal: etree._Element) -> None:
            inf_modal.remove(inf_modal[0])
            etree.SubElement(inf_modal, f"{{{NS}}}aereo")

        with pytest.raises(ErroCTeOS, match="modal não suportado"):
            validar(self._alterar(gerar_assinado(dados(), certificado), aereo))
