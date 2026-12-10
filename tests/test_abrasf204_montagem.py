"""Montagem das mensagens ABRASF 2.04: ordem do XSD, formatos do manual 8.1 e recusas locais."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import pytest
from app.nfse.abrasf204.esquema import NS_NFSE, ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import (
    Contato,
    CpfCnpj,
    IdentificacaoPessoa,
    IdentificacaoRps,
    RegimeEspecialTributacao,
    ResponsavelRetencao,
    StatusRps,
    TipoRps,
    Tomador,
    Valores,
)
from app.nfse.abrasf204.montagem import (
    montar_cabecalho,
    montar_cancelar,
    montar_consulta_lote,
    montar_consulta_rps,
    montar_gerar_nfse,
    montar_lote,
    montar_pedido_cancelamento,
    montar_rps,
    serializar,
    validar_lote,
)
from lxml import etree

from tests.apoio_abrasf204 import lote_exemplo, pedido_exemplo, prestador, rps_exemplo

N = {"n": NS_NFSE}


def _filhos(elemento: etree._Element) -> list[str]:
    return [etree.QName(filho).localname for filho in elemento]


class TestRps:
    def test_gerar_nfse_valida_no_xsd_e_segue_a_ordem(self) -> None:
        envio = montar_gerar_nfse(montar_rps(rps_exemplo()))
        inf = envio.find("n:Rps/n:InfDeclaracaoPrestacaoServico", N)
        assert inf.get("Id") == "rps1"
        assert _filhos(inf) == [
            "Rps",
            "Competencia",
            "Servico",
            "Prestador",
            "TomadorServico",
            "OptanteSimplesNacional",
            "IncentivoFiscal",
        ]
        assert _filhos(inf.find("n:Servico", N)) == [
            "Valores",
            "IssRetido",
            "ItemListaServico",
            "Discriminacao",
            "CodigoMunicipio",
            "ExigibilidadeISS",
            "MunicipioIncidencia",
        ]

    def test_formatos_do_manual(self) -> None:
        inf = montar_rps(rps_exemplo()).find("n:InfDeclaracaoPrestacaoServico", N)
        assert inf.findtext("n:Rps/n:DataEmissao", namespaces=N) == "2026-12-10"
        assert inf.findtext("n:Competencia", namespaces=N) == "2026-12-01"
        assert inf.findtext("n:Servico/n:Valores/n:ValorServicos", namespaces=N) == "1500.00"
        assert inf.findtext("n:Servico/n:Valores/n:Aliquota", namespaces=N) == "5.00"
        # tsSimNao: 1 Sim, 2 Não.
        assert inf.findtext("n:Servico/n:IssRetido", namespaces=N) == "2"
        assert inf.findtext("n:OptanteSimplesNacional", namespaces=N) == "2"

    def test_valor_nulo_omite_a_tag(self) -> None:
        valores = montar_rps(rps_exemplo()).find(".//n:Valores", N)
        assert _filhos(valores) == ["ValorServicos", "ValorIss", "Aliquota"]

    def test_todos_os_opcionais_na_ordem_do_xsd(self) -> None:
        base = rps_exemplo()
        servico = replace(
            base.servico,
            iss_retido=True,
            responsavel_retencao=ResponsavelRetencao.TOMADOR,
            codigo_cnae="6209100",
            codigo_tributacao_municipio="0107",
            codigo_nbs="115013000",
            codigo_pais="1058",
            identif_nao_exigibilidade="X1",
            numero_processo="PROC-1",
            valores=Valores(
                valor_servicos=Decimal("100"),
                valor_deducoes=Decimal("1"),
                valor_pis=Decimal("0.65"),
                valor_cofins=Decimal("3"),
                valor_inss=Decimal("0"),
                valor_ir=Decimal("1.5"),
                valor_csll=Decimal("1"),
                outras_retencoes=Decimal("0"),
                val_tot_tributos=Decimal("10"),
                valor_iss=Decimal("2"),
                aliquota=Decimal("2"),
                desconto_incondicionado=Decimal("0"),
                desconto_condicionado=Decimal("0"),
            ),
        )
        rps = replace(
            base,
            servico=servico,
            status=StatusRps.CANCELADO,
            identificacao=IdentificacaoRps(numero=9, serie="B", tipo=TipoRps.CUPOM),
            tomador=Tomador(
                razao_social="Exterior Inc",
                nif="NIF-123",
                contato=Contato(telefone="6232320000", email="x@example.com"),
            ),
            regime_especial_tributacao=RegimeEspecialTributacao.ME_EPP,
            informacoes_complementares="Observação",
        )
        envio = montar_gerar_nfse(montar_rps(rps))
        inf = envio.find(".//n:InfDeclaracaoPrestacaoServico", N)
        assert _filhos(inf)[-4:] == [
            "RegimeEspecialTributacao",
            "OptanteSimplesNacional",
            "IncentivoFiscal",
            "InformacoesComplementares",
        ]
        assert _filhos(inf.find("n:Servico/n:Valores", N))[0] == "ValorServicos"
        assert len(inf.find("n:Servico/n:Valores", N)) == 13
        assert inf.findtext(".//n:ValorPis", namespaces=N) == "0.65"
        assert inf.findtext(".//n:ValorIr", namespaces=N) == "1.50"
        assert _filhos(inf.find("n:TomadorServico", N)) == ["NifTomador", "RazaoSocial", "Contato"]
        assert inf.findtext("n:Rps/n:IdentificacaoRps/n:Tipo", namespaces=N) == "3"
        assert inf.findtext("n:Servico/n:IssRetido", namespaces=N) == "1"

    def test_tomador_minimo(self) -> None:
        rps = replace(rps_exemplo(), tomador=Tomador(razao_social="Consumidor"))
        envio = montar_gerar_nfse(montar_rps(rps))
        assert _filhos(envio.find(".//n:TomadorServico", N)) == ["RazaoSocial"]

    def test_sem_tomador(self) -> None:
        envio = montar_gerar_nfse(montar_rps(replace(rps_exemplo(), tomador=None)))
        assert envio.find(".//n:TomadorServico", N) is None


class TestRecusasLocais:
    @pytest.mark.parametrize(
        "valor",
        [1500.0, Decimal("10.001"), Decimal("NaN"), Decimal("Infinity")],
        ids=["float", "tres_casas", "nan", "infinito"],
    )
    def test_dinheiro_invalido_nao_e_arredondado(self, valor) -> None:
        base = rps_exemplo()
        rps = replace(base, servico=replace(base.servico, valores=Valores(valor_servicos=valor)))
        with pytest.raises(ErroLeiauteAbrasf):
            montar_rps(rps)

    @pytest.mark.parametrize("valor", [datetime(2026, 12, 10, 8, 0), "2026-12-10"])
    def test_data_exige_date(self, valor) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="exige date"):
            montar_rps(replace(rps_exemplo(), data_emissao=valor))

    @pytest.mark.parametrize(
        "cpf_cnpj", [CpfCnpj(), CpfCnpj(cnpj="11222333000181", cpf="12345678909")]
    )
    def test_cpf_cnpj_exige_exatamente_um(self, cpf_cnpj) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="exatamente um"):
            montar_rps(replace(rps_exemplo(), prestador=IdentificacaoPessoa(cpf_cnpj)))

    def test_valor_fora_do_dominio_cai_no_xsd(self) -> None:
        base = rps_exemplo()
        rps = replace(base, servico=replace(base.servico, item_lista_servico="99.99"))
        with pytest.raises(ErroLeiauteAbrasf, match="fora do XSD"):
            montar_gerar_nfse(montar_rps(rps))


class TestLote:
    def test_lote_sincrono_conta_os_rps(self) -> None:
        lote = lote_exemplo(3)
        envio = validar_lote(montar_lote(lote, [montar_rps(r) for r in lote.rps], sincrono=True))
        assert etree.QName(envio).localname == "EnviarLoteRpsSincronoEnvio"
        grupo = envio.find("n:LoteRps", N)
        assert grupo.get("Id") == "lote7"
        assert grupo.get("versao") == "2.04"
        assert _filhos(grupo) == ["NumeroLote", "Prestador", "QuantidadeRps", "ListaRps"]
        assert grupo.findtext("n:QuantidadeRps", namespaces=N) == "3"
        assert len(grupo.find("n:ListaRps", N)) == 3

    def test_lote_assincrono(self) -> None:
        lote = lote_exemplo(1)
        envio = validar_lote(montar_lote(lote, [montar_rps(r) for r in lote.rps], sincrono=False))
        assert etree.QName(envio).localname == "EnviarLoteRpsEnvio"


class TestConsultasCancelamentoCabecalho:
    def test_consulta_por_rps(self) -> None:
        envio = montar_consulta_rps(IdentificacaoRps(numero=1, serie="A1"), prestador())
        assert _filhos(envio) == ["IdentificacaoRps", "Prestador"]

    def test_consulta_lote(self) -> None:
        envio = montar_consulta_lote("PROT-1", prestador())
        assert _filhos(envio) == ["Prestador", "Protocolo"]
        assert envio.findtext("n:Protocolo", namespaces=N) == "PROT-1"

    def test_cancelamento(self) -> None:
        envio = montar_cancelar(montar_pedido_cancelamento(pedido_exemplo()))
        inf = envio.find("n:Pedido/n:InfPedidoCancelamento", N)
        assert inf.get("Id") == "canc1"
        assert _filhos(inf.find("n:IdentificacaoNfse", N)) == [
            "Numero",
            "CpfCnpj",
            "InscricaoMunicipal",
            "CodigoMunicipio",
        ]
        assert inf.findtext("n:CodigoCancelamento", namespaces=N) == "1"

    def test_cancelamento_por_cpf_sem_inscricao(self) -> None:
        pedido = replace(
            pedido_exemplo(), cpf_cnpj=CpfCnpj(cpf="12345678909"), inscricao_municipal=None
        )
        envio = montar_cancelar(montar_pedido_cancelamento(pedido))
        assert envio.findtext(".//n:Cpf", namespaces=N) == "12345678909"

    def test_cabecalho(self) -> None:
        assert (
            serializar(montar_cabecalho())
            == (
                f'<cabecalho xmlns="{NS_NFSE}" versao="2.04"><versaoDados>2.04</versaoDados></cabecalho>'
            ).encode()
        )

    def test_serializa_sem_declaracao_e_em_utf8(self) -> None:
        bruto = serializar(montar_rps(rps_exemplo()))
        assert not bruto.startswith(b"<?xml")
        assert "técnico".encode() in bruto
        assert b"\n" not in bruto
