"""Credenciamento por UF e cobertura municipal: o que sabemos e o que não sabemos.

O ponto destes testes não é "a função devolve algo". É que a interface **não minta**:

- UF sem roteiro conferido devolve passo **genérico** e `conferido == False`, para o onboarding avisar o cliente
  em vez de fingir precisão;
- UF conferida devolve passos específicos, com pré-requisitos na ordem certa;
- documento sem roteiro naquela UF **estoura** em vez de devolver o roteiro de outro documento;
- cobertura municipal separa quem o padrão nacional atende de quem depende de driver próprio — e a priorização
  da F9 coloca o padrão nacional antes do driver caro.
"""

from __future__ import annotations

import json

import pytest
from app.cadastro import credenciamento, municipios
from app.cadastro.credenciamento import UfSemRoteiro
from app.cadastro.municipios import MunicipioDesconhecido
from scripts import gerar_municipios_nfse as gerador


class TestCredenciamento:
    def test_goias_esta_conferido(self) -> None:
        roteiro = credenciamento.roteiro("GO")
        assert roteiro.conferido is True
        assert roteiro.credenciamento == "portal-uf-com-certificado"
        assert roteiro.exige_cadastro_software is True
        assert roteiro.homologacao_separada is True

    def test_goias_nf_e_tem_pre_requisitos_e_passos(self) -> None:
        roteiro = credenciamento.roteiro("GO", "55")
        titulos = [passo.titulo for passo in roteiro.passos]
        assert titulos[:3] == ["Pré-requisito", "Pré-requisito", "Pré-requisito"]
        assert any("DT-e" in (passo.detalhe or "") for passo in roteiro.passos)

    def test_goias_nfce_nao_pede_credenciamento_novo(self) -> None:
        roteiro = credenciamento.roteiro("go", "65")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert "nao ha credenciamento separado" in textos
        assert roteiro.onde_gerar_csc is not None

    def test_goias_cte_exige_cnae_de_transporte(self) -> None:
        roteiro = credenciamento.roteiro("GO", "57")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert "CNAE de transporte" in textos

    def test_goias_mdfe_e_automatico(self) -> None:
        roteiro = credenciamento.roteiro("GO", "58")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert "automatico" in textos

    def test_uf_sem_roteiro_devolve_generico_e_avisa(self) -> None:
        """O onboarding precisa poder dizer "confirme na sua SEFAZ" — sem isso, ele inventa."""
        roteiro = credenciamento.roteiro("SP")
        assert roteiro.conferido is False
        assert roteiro.status == "A_CONFIRMAR"
        assert roteiro.credenciamento is None
        assert roteiro.observacoes and "varia por UF" in roteiro.observacoes[0]

    def test_documento_sem_roteiro_na_uf_estoura(self, monkeypatch) -> None:
        """UF conferida para um documento não pode responder por outro: melhor erro que roteiro errado."""
        dados = json.loads(credenciamento.ARQUIVO.read_text(encoding="utf-8"))
        dados["ufs"]["XX"] = {
            "status": "CONFERIDO",
            "credenciamento": "automatico",
            "homologacao_separada": False,
            "exige_cadastro_software": False,
            "documentos": {"55": {"passos": ["unico passo"]}},
        }
        monkeypatch.setattr(credenciamento, "_dados", lambda: dados)
        with pytest.raises(UfSemRoteiro, match="não tem roteiro"):
            credenciamento.roteiro("XX", "57")

    def test_documento_invalido(self) -> None:
        with pytest.raises(UfSemRoteiro, match="documento inválido"):
            credenciamento.roteiro("GO", "99")

    def test_ufs_conferidas_so_conta_status_conferido(self) -> None:
        """PR, SC e PA têm requisito conhecido mas credenciamento não confirmado: não são "conferidas"."""
        assert credenciamento.ufs_conferidas() == ("GO",)

    def test_pr_exige_csrt_e_cadastro_do_sistema(self) -> None:
        roteiro = credenciamento.roteiro("PR", "55")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert roteiro.exige_acao_da_software_house is True
        assert roteiro.conferido is False
        assert "CSRT" in textos
        assert "NPF 063/2012" in textos

    def test_sc_exige_paf_nfce(self) -> None:
        roteiro = credenciamento.roteiro("SC", "65")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert "PAF-NFC-e" in textos
        assert "Ato DIAT 54/2026" in textos

    def test_pa_exige_cadastro_de_software_nfce(self) -> None:
        roteiro = credenciamento.roteiro("PA", "65")
        textos = " ".join(passo.detalhe or "" for passo in roteiro.passos)
        assert "Cadastro de Software NFC-e" in textos

    def test_pr_sem_roteiro_de_mdfe_estoura(self) -> None:
        """PR tem roteiro para 55/65/57; MDF-e não foi levantado — melhor erro que roteiro inventado."""
        with pytest.raises(UfSemRoteiro, match="não tem roteiro"):
            credenciamento.roteiro("PR", "58")

    def test_documentos_da_uf(self) -> None:
        assert set(credenciamento.documentos_da_uf("GO")) == {"55", "65", "57", "58"}
        assert set(credenciamento.documentos_da_uf("SC")) == {"55", "65"}
        assert credenciamento.documentos_da_uf("SP") == ()


class TestMunicipios:
    def test_total_e_cobertura(self) -> None:
        assert municipios.total() == 5571
        cobertura = municipios.cobertura()
        assert cobertura["total"] == 5571
        assert (
            cobertura["atendidos_padrao_nacional"] + cobertura["dependem_de_driver_municipal"]
            == 5571
        )

    def test_prioridade_comeca_pelos_maiores(self) -> None:
        fila = municipios.prioridade(3)
        assert [m.uf for m in fila] == ["SP", "RJ", "DF"]

    def test_prioridade_nao_inventa(self) -> None:
        with pytest.raises(MunicipioDesconhecido, match="positivo"):
            municipios.prioridade(0)

    def test_busca_por_uf_e_nome(self) -> None:
        municipio = municipios.buscar("go", "goiania")
        assert municipio.uf == "GO"
        assert municipio.cnpj.isdigit()

    def test_busca_inexistente(self) -> None:
        with pytest.raises(MunicipioDesconhecido, match="não encontrado"):
            municipios.buscar("GO", "CIDADE INEXISTENTE")

    def test_por_uf_inexistente(self) -> None:
        with pytest.raises(MunicipioDesconhecido, match="nenhum município"):
            municipios.por_uf("ZZ")

    def test_por_uf_ordena_por_populacao(self) -> None:
        fila = municipios.por_uf("GO")
        populacoes = [m.populacao or 0 for m in fila]
        assert populacoes == sorted(populacoes, reverse=True)

    def test_ufs_tem_27(self) -> None:
        assert len(municipios.ufs()) == 27

    def test_atende_padrao_nacional_reflete_adesao(self) -> None:
        for municipio in municipios.prioridade(5):
            assert municipio.atende_padrao_nacional == municipio.emissor_nacional


class TestGerador:
    def test_json_confere_com_o_csv(self) -> None:
        esperado = gerador.montar()
        atual = json.loads(gerador.DESTINO.read_text(encoding="utf-8"))
        assert atual["total"] == esperado["total"]
        assert atual["sha256_fonte"] == esperado["sha256_fonte"]

    def test_check_passa(self) -> None:
        assert gerador.main(["--check"]) == 0

    def test_check_falha_com_arquivo_estragado(self, tmp_path, monkeypatch) -> None:
        estragado = tmp_path / "municipios.json"
        estragado.write_text('{"municipios": []}', encoding="utf-8")
        monkeypatch.setattr(gerador, "DESTINO", estragado)
        assert gerador.main(["--check"]) == 1

    def test_check_sem_arquivo(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(gerador, "DESTINO", tmp_path / "nao-existe.json")
        assert gerador.main(["--check"]) == 1

    def test_origem_ausente(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(gerador, "ORIGEM", tmp_path / "nao-existe.csv")
        assert gerador.main(["--check"]) == 2
