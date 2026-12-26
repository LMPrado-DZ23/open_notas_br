"""Borda HTTP do CT-e OS: formatos do XSD viram 422 de campo, antes do gerador."""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.cteos import TipoServicoOS
from app.cteos.gerador import Icms20, Icms45, Icms90, IcmsOutraUF, IcmsSN, gerar
from app.cteos.schemas import CTeOSIn, DocumentoReferenciadoIn, ModalRodoviarioOSIn, TomadorIn
from pydantic import ValidationError

from tests.cteos_comum import CHAVE_BPE, endereco, pedido


class TestConversao:
    def test_pedido_completo_vira_dominio_e_gera(self) -> None:
        dados = CTeOSIn(**pedido()).para_dominio(ambiente="2")
        assert dados.tipo_servico is TipoServicoOS.PESSOAS
        assert dados.valor_total == Decimal("1000.00")
        assert dados.tomador is not None and dados.tomador.cnpj is not None
        assert dados.modal is not None and dados.modal.fretamento is not None
        assert gerar(dados) is not None

    def test_grupos_opcionais_convertem(self) -> None:
        dados = CTeOSIn(
            **pedido(
                tributos_federais=None,
                tomador=None,
                tipo_servico="8",
                modal={
                    "nro_reg_estadual": "1" * 25,
                    "veiculo": {"placa": "ABC1234", "renavam": "123456789", "uf": "GO"},
                },
                documentos_referenciados=[
                    {"chave_bpe": CHAVE_BPE},
                    {"numero": "10", "data_emissao": "2026-11-25", "valor": "5.00"},
                ],
                percurso=["MG"],
                observacoes="OBS",
                valor_total_tributos="1.00",
                informacoes_fisco="FISCO",
                formato_impressao="2",
            )
        ).para_dominio(ambiente="1")
        assert dados.ambiente == "1"
        assert dados.tomador is None
        assert dados.tributos_federais is None
        assert dados.modal is not None and dados.modal.veiculo is not None
        assert dados.modal.fretamento is None
        assert len(dados.documentos_referenciados) == 2
        assert dados.percurso == ("MG",)

    def test_sem_inicio_fim_e_modal_converte_para_none(self) -> None:
        dados = CTeOSIn(**pedido(inicio=None, fim=None, modal=None)).para_dominio(ambiente="2")
        assert dados.inicio is None and dados.fim is None and dados.modal is None

    def test_tomador_cpf_converte(self) -> None:
        tomador = TomadorIn(nome="PASSAGEIRO", cpf="12345678909", endereco=endereco())
        assert tomador.para_dominio().cpf == "12345678909"

    @pytest.mark.parametrize(
        ("icms", "tipo"),
        [
            (
                {
                    "grupo": "ICMS20",
                    "reducao_base": "10.00",
                    "base": "900.00",
                    "aliquota": "12.00",
                    "valor": "108.00",
                },
                Icms20,
            ),
            ({"grupo": "ICMS45", "cst": "51"}, Icms45),
            (
                {
                    "grupo": "ICMS90",
                    "base": "1.00",
                    "aliquota": "1.00",
                    "valor": "0.01",
                    "credito": "0.50",
                },
                Icms90,
            ),
            (
                {"grupo": "ICMSOutraUF", "base": "1.00", "aliquota": "1.00", "valor": "0.01"},
                IcmsOutraUF,
            ),
            ({"grupo": "ICMSSN"}, IcmsSN),
        ],
    )
    def test_grupos_de_icms(self, icms, tipo) -> None:
        assert isinstance(CTeOSIn(**pedido(icms=icms)).para_dominio(ambiente="2").icms, tipo)

    def test_identidade_ausente_nao_converte(self) -> None:
        entrada = CTeOSIn(**pedido(numero=None, chave=None))
        with pytest.raises(ValueError, match="número e chave"):
            entrada.para_dominio(ambiente="2")

    def test_uf_do_emitente_vem_do_endereco(self) -> None:
        assert CTeOSIn(**pedido()).emitente.uf == "GO"

    def test_nao_aceita_tenant_no_corpo(self) -> None:
        assert "tenant_id" not in CTeOSIn.model_fields


class TestRecusas:
    @pytest.mark.parametrize(
        "mudanca",
        [
            {"data_emissao": "2026-11-26T12:00:00"},  # sem fuso
            {"valor_total": "1000.001"},  # três casas: recusa, não arredonda
            {"tipo_servico": "0"},  # tpServ do CT-e 57 não existe no CT-e OS
            {"cfop": "5353x"},
            {"serie": 0},
            {"ind_ie_tomador": "3"},
            {"chave": "1" * 44},  # dígito verificador
            {"icms": {"grupo": "ICMS99"}},
            {"percurso": ["GO"] * 26},
            {"emitente": {**pedido()["emitente"], "cnpj": "1122233300018X"}},
            {"emitente": {**pedido()["emitente"], "endereco": endereco(uf="EX")}},
        ],
    )
    def test_campo_invalido_e_422(self, mudanca) -> None:
        with pytest.raises(ValidationError):
            CTeOSIn(**pedido(**mudanca))

    def test_chave_de_outro_modelo_recusa(self) -> None:
        from notasbr.chave import montar_chave

        chave_57 = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo="57",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="12345678",
        )
        with pytest.raises(ValidationError, match="modelo diferente de 67"):
            CTeOSIn(**pedido(chave=chave_57))

    @pytest.mark.parametrize(
        "tomador",
        [
            {"nome": "SEM DOC", "endereco": endereco()},
            {
                "nome": "DOIS",
                "cnpj": "11222333000181",
                "cpf": "12345678909",
                "endereco": endereco(),
            },
        ],
    )
    def test_tomador_exige_um_documento(self, tomador) -> None:
        with pytest.raises(ValidationError, match="exatamente um documento"):
            TomadorIn(**tomador)

    def test_modal_leva_um_registro_e_sem_nenhum_vale_o_do_cofre(self) -> None:
        with pytest.raises(ValidationError, match="só um"):
            ModalRodoviarioOSIn(taf="123456789012", nro_reg_estadual="1" * 25)
        modal = ModalRodoviarioOSIn()
        assert (modal.taf, modal.nro_reg_estadual) == (None, None)

    @pytest.mark.parametrize(
        ("documento", "mensagem"),
        [
            ({"chave_bpe": CHAVE_BPE, "numero": "1"}, "não leva dados"),
            ({"numero": "1"}, "numero e data_emissao"),
            ({}, "numero e data_emissao"),
        ],
    )
    def test_documento_referenciado_invalido(self, documento, mensagem) -> None:
        with pytest.raises(ValidationError, match=mensagem):
            DocumentoReferenciadoIn(**documento)

    def test_fretamento_sem_fuso_recusa(self) -> None:
        modal = {
            "taf": "123456789012",
            "fretamento": {"tipo": "1", "dh_viagem": "2026-11-27T08:00"},
        }
        with pytest.raises(ValidationError):
            CTeOSIn(**pedido(modal=modal))
