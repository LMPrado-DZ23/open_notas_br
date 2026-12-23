"""Contingência: códigos do `tpEmis`, mapa UF → SVC e o que realmente funciona.

Testes que valem mais que os outros:

- **o enum bate com o XSD**: o conjunto de códigos é comparado à `enumeration` de `tpEmis` do leiaute 4.00. Se o
  leiaute mudar (ou alguém digitar um código a mais), o teste quebra;
- **as 27 UFs estão no mapa, uma vez cada**: 19 na SVC-AN e 8 na SVC-RS, sem sobreposição. UF sem mapa é recusada,
  porque inventar autorizador manda documento para o lugar errado;
- **só o que o motor emite está disponível**: normal, EPEC (4), SVC-AN (6), SVC-RS (7) e off-line da NFC-e (9),
  cada um com a rota no motivo; FS (2), NFF (3) e FS-DA (5) são `disponivel=False` com motivo escrito. Isso é o que
  impede a tela de oferecer contingência que não existe.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.contingencia.regras import ARQUIVO_SVC_NFE, ContingenciaInvalida, svc_da_uf
from app.core.schemas import raiz_schemas
from app.nfe.contingencia import (
    DESCRICOES,
    ContingenciaIndisponivel,
    ModoEmissao,
    classificar,
    disponiveis,
)
from lxml import etree

UFS = [
    "AC",
    "AL",
    "AP",
    "AM",
    "BA",
    "CE",
    "DF",
    "ES",
    "GO",
    "MA",
    "MT",
    "MS",
    "MG",
    "PA",
    "PB",
    "PR",
    "PE",
    "PI",
    "RJ",
    "RN",
    "RS",
    "RO",
    "RR",
    "SC",
    "SP",
    "SE",
    "TO",
]


def codigos_do_xsd() -> set[str]:
    """`enumeration` de `tpEmis` no leiaute oficial 4.00."""
    caminho = raiz_schemas() / "nfe-4.00" / "leiauteNFe_v4.00.xsd"
    raiz = etree.parse(str(caminho)).getroot()
    for elemento in raiz.iter():
        if etree.QName(elemento).localname == "element" and elemento.get("name") == "tpEmis":
            return {
                item.get("value") or ""
                for item in elemento.iter()
                if etree.QName(item).localname == "enumeration"
            }
    raise AssertionError("tpEmis não encontrado no leiaute")


class TestContraOXsd:
    def test_codigos_batem_com_o_leiaute(self) -> None:
        assert {modo.value for modo in ModoEmissao} == codigos_do_xsd()

    def test_todo_codigo_tem_descricao(self) -> None:
        assert set(DESCRICOES) == set(ModoEmissao)


def mapa_ufs() -> dict[str, list[str] | str]:
    dados: dict[str, list[str] | str] = json.loads(ARQUIVO_SVC_NFE.read_text(encoding="utf-8"))
    return dados


class TestMapaDeUfs:
    def test_total_de_ufs(self) -> None:
        dados = mapa_ufs()
        assert len(dados["svc_an"]) + len(dados["svc_rs"]) == 27  # type: ignore[arg-type]

    def test_sem_sobreposicao(self) -> None:
        dados = mapa_ufs()
        assert not set(dados["svc_an"]) & set(dados["svc_rs"])  # type: ignore[arg-type]

    def test_cobre_as_27_ufs(self) -> None:
        dados = mapa_ufs()
        assert set(dados["svc_an"]) | set(dados["svc_rs"]) == set(UFS)  # type: ignore[arg-type]

    def test_arquivo_declara_procedencia_oficial(self) -> None:
        dados = mapa_ufs()
        assert dados["procedencia"] == "oficial"
        assert str(dados["fonte_url"]).startswith("https://www.nfe.fazenda.gov.br/")
        assert len(str(dados["fonte_sha256"])) == 64

    @pytest.mark.parametrize("uf", ["SP", "MG", "RS", "TO"])
    def test_svc_an(self, uf: str) -> None:
        assert svc_da_uf("55", uf)[0] == "SVC-AN"

    @pytest.mark.parametrize("uf", ["GO", "AM", "PR", "MT"])
    def test_svc_rs(self, uf: str) -> None:
        assert svc_da_uf("55", uf)[0] == "SVC-RS"

    def test_aceita_minuscula_e_espaco(self) -> None:
        assert svc_da_uf("55", " go ")[0] == "SVC-RS"

    @pytest.mark.parametrize("uf", ["XX", "", "SPP"])
    def test_uf_desconhecida_recusa(self, uf: str) -> None:
        with pytest.raises(ContingenciaInvalida, match="sem SVC"):
            svc_da_uf("55", uf)


class TestDisponibilidade:
    def test_disponiveis_sao_os_que_o_motor_emite(self) -> None:
        assert set(disponiveis()) == {
            ModoEmissao.NORMAL,
            ModoEmissao.CONTINGENCIA_DPEC,
            ModoEmissao.CONTINGENCIA_FSDA,
            ModoEmissao.CONTINGENCIA_SVC_AN,
            ModoEmissao.CONTINGENCIA_SVC_RS,
            ModoEmissao.CONTINGENCIA_OFFLINE,
        }

    def test_normal(self) -> None:
        modo = classificar("1")
        assert modo.disponivel is True
        assert modo.descricao == "Normal"

    @pytest.mark.parametrize("codigo", ["2", "3"])
    def test_demais_indisponiveis_com_motivo(self, codigo: str) -> None:
        modo = classificar(codigo)
        assert modo.disponivel is False
        assert modo.motivo, "modo indisponível sem motivo escrito não explica nada ao usuário"

    @pytest.mark.parametrize(
        ("codigo", "trecho"),
        [
            ("6", "tipo_emissao 6"),
            ("7", "tipo_emissao 7"),
            ("4", "/v1/contingencia/{chave}/transmitir"),
            ("5", "tipo_emissao 5"),
            ("9", "/v1/nfce/emitir"),
        ],
    )
    def test_disponiveis_dizem_a_rota(self, codigo: str, trecho: str) -> None:
        modo = classificar(codigo)
        assert modo.disponivel is True
        assert trecho in modo.motivo

    @pytest.mark.parametrize("codigo", ["0", "8", "10", "", "abc"])
    def test_codigo_desconhecido_recusa(self, codigo: str) -> None:
        with pytest.raises(ContingenciaIndisponivel, match="tpEmis desconhecido"):
            classificar(codigo)


class TestArquivoDeDados:
    def test_json_e_valido_e_tem_as_listas(self) -> None:
        dados = json.loads(Path("data/contingencia_uf.json").read_text(encoding="utf-8"))
        assert isinstance(dados["svc_an"], list)
        assert isinstance(dados["svc_rs"], list)
