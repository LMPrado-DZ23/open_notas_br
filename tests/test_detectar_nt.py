"""Detector de publicação técnica nova (V7 §10.8): registra fonte e hash, abre backlog e nunca ativa regra.

Sem rede: as "listas do portal" são as páginas "Documentos" do SVRS salvas em `sources/oficiais/` (registradas no
manifesto, com o SHA-256 conferido), e as variações vêm de cópias delas em `tmp_path`.
"""

from __future__ import annotations

import ast
import hashlib
import shutil
from pathlib import Path

import pytest
import yaml
from scripts import detectar_nt

RAIZ = Path(__file__).resolve().parent.parent
PAGINA = RAIZ / "sources/oficiais/cte-distdfe-2026-12-13/svrs-cte-documentos.html"
PORTAL = RAIZ / "sources/oficiais/portal-svrs-documentos-2026-12-15"
PAGINAS = sorted(PORTAL.glob("svrs-*-documentos.html"))
LINK = "<a href=\"#\" onclick=\"download_arquivo_estatico('{grupo}', {secao}, '{arquivo}');\">{titulo}</a>"
NT, IT, XSD = detectar_nt.NOTA_TECNICA, detectar_nt.INFORME_TECNICO, detectar_nt.SCHEMAS
#: NTs da página do CT-e que nenhuma fonte do manifesto cita (o identificador é novo para o CT-e).
NOVAS_DA_PAGINA_SALVA = {
    "2024.003",
    "2022.001",
    "2020.001",
    "2021.001",
    "2020.002",
    "2019.001",
}


def _link(arquivo: str, titulo: str = "", *, grupo: str = "CTE", secao: int = 3) -> str:
    return LINK.format(grupo=grupo, secao=secao, arquivo=arquivo, titulo=titulo)


def _manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))


def _manifesto_sem_os_pacotes_cte_de_dezembro() -> dict:
    """O manifesto como era antes de receber os pacotes CT-e de 15/12, e nada do que veio depois: a página traz novidade."""
    manifesto = _manifesto()
    fontes = manifesto["fontes"]
    manifesto["fontes"] = [
        f
        for f in fontes
        if "/cte-nts-2026-12-15/" not in f.get("arquivo", "")
        and str(f.get("data_acesso", "")) <= "2026-12-15"
    ]
    assert len(manifesto["fontes"]) < len(fontes)
    return manifesto


def _pagina_com(tmp_path: Path, *links: str, base: Path = PAGINA) -> Path:
    destino = tmp_path / f"portal-{len(list(tmp_path.iterdir()))}.html"
    destino.write_text(base.read_text(encoding="utf-8") + "\n".join(links), encoding="utf-8")
    return destino


def _impressao(*alvos: Path) -> dict[str, str]:
    digest = {}
    for alvo in alvos:
        arquivos = [alvo] if alvo.is_file() else sorted(p for p in alvo.rglob("*") if p.is_file())
        for arquivo in arquivos:
            if "__pycache__" not in arquivo.parts:
                digest[str(arquivo)] = hashlib.sha256(arquivo.read_bytes()).hexdigest()
    return digest


def _avaliacao(
    pagina: Path, manifesto: dict | None = None
) -> dict[tuple[str, str, str | None, str | None], tuple[str, list[str]]]:
    notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
    return {
        (n.documento, n.categoria, n.nt, n.versao): (motivo, versoes)
        for n, motivo, versoes in detectar_nt.avaliar(notas, manifesto or _manifesto())
    }


def _pagina_do(documento: str) -> Path:
    return PORTAL / f"svrs-{documento}-documentos.html"


class TestFontesDoPortal:
    def test_as_dez_paginas_estao_no_manifesto_com_o_hash_dos_bytes(self) -> None:
        assert [p.name.split("-")[1] for p in PAGINAS] == [
            "bpe",
            "cte",
            "dce",
            "mdfe",
            "nf3e",
            "nfag",
            "nfce",
            "nfcom",
            "nfe",
            "nfgas",
        ]
        fontes = {f.get("arquivo"): f for f in _manifesto()["fontes"]}
        for pagina in PAGINAS:
            fonte = fontes[pagina.relative_to(RAIZ).as_posix()]
            assert fonte["sha256"] == hashlib.sha256(pagina.read_bytes()).hexdigest()
            assert fonte["bytes"] == pagina.stat().st_size
            assert fonte["url_pagina"].startswith("https://dfe-portal.svrs.rs.gov.br/")
            assert fonte["url_pagina"].endswith("/Documentos")
            # A URL segue o link de navegação da própria página.
            caminho = fonte["url_pagina"].removeprefix("https://dfe-portal.svrs.rs.gov.br")
            assert f'href="{caminho}"' in pagina.read_text(encoding="utf-8")

    def test_origem_da_pasta_bate_com_o_manifesto(self) -> None:
        origem = (PORTAL / "ORIGEM.md").read_text(encoding="utf-8")
        for pagina in PAGINAS:
            assert (
                f"| {pagina.name} | {hashlib.sha256(pagina.read_bytes()).hexdigest()} |" in origem
            )


class TestLeituraDaPagina:
    def test_cada_pagina_publica_notas_e_pacotes(self) -> None:
        for pagina in PAGINAS:
            notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
            assert {n.categoria for n in notas} >= {NT, XSD}, pagina.name
            # Toda página repete a NT conjunta do DF-e e os informes de DF-e.
            assert any(n.documento == "DF-e" and n.categoria == IT for n in notas), pagina.name

    def test_secao_define_a_categoria_e_zip_e_sempre_pacote(self) -> None:
        pagina = (
            _link("NT_2027.001_v1.00_X.pdf", "Nota Técnica 2027.001", grupo="NFE")
            + _link("IT 2027.002 v.1.10 - Tabela.pdf", "Informe", grupo="NFE", secao=16)
            + _link("PL_010z_v1.00.zip", "Pacote", grupo="NFE", secao=2)
            + _link("PL_009f_NT_2020_005_v100.zip", "Apresentação", grupo="NFCE", secao=13)
            + _link("moc7-visao-geral.pdf", "Manual 2027.003", grupo="NFE", secao=1)
            + _link("Tabela 2027.004.xlsx", "Tabela", grupo="NFE", secao=12)
            + _link("NF3E_Nota_Explicativa_2020_001.pdf", "Diversos", grupo="NF3E", secao=14)
        )
        notas = detectar_nt.notas_da_pagina(pagina)
        assert [(n.documento, n.categoria, n.nt, n.versao) for n in notas] == [
            ("NF-e", NT, "2027.001", "1.00"),
            ("NF-e", IT, "2027.002", "1.10"),
            ("NF-e", XSD, None, "1.00"),
            ("NFC-e", XSD, "2020.005", "1.00"),
        ]

    @pytest.mark.parametrize(
        ("arquivo", "titulo", "nt", "versao"),
        [
            ("CTe_Nota_Tecnica_2026_004_v1.02.pdf", "", "2026.004", "1.02"),
            ("NT_2026.011.v_1_0 _Eventos_RTC.pdf", "", "2026.011", "1.00"),
            ("NT2018 005_v1_40-AlteracaodeleiauteNF-eNFC-e.pdf", "", "2018.005", "1.40"),
            ("NT_2016_002_v1 61.pdf", "", "2016.002", "1.61"),
            ("NT 2015.001 - v 1.30.pdf", "", "2015.001", "1.30"),
            ("IT_2023.003v1.04 - Tabela.pdf", "", "2023.003", "1.04"),
            ("NT_2026.001_v1.02b - PAA NFe.pdf", "", "2026.001", "1.02b"),
            ("MDFe_Nota_Tecnica_2022_02_PAA_v1.02.pdf", "", "2022.002", "1.02"),
            ("NT_2020_001.pdf", "", "2020.001", None),
            ("Nota sem número.pdf", "Nota Técnica 2027.009 v1.01", "2027.009", "1.01"),
        ],
    )
    def test_identificador_e_versao_saem_do_arquivo_e_na_falta_do_titulo(
        self, arquivo, titulo, nt, versao
    ) -> None:
        (nota,) = detectar_nt.notas_da_pagina(_link(arquivo, titulo, grupo="NFE"))
        assert (nota.nt, nota.versao) == (nt, versao)

    @pytest.mark.parametrize(
        ("arquivo", "nt", "versao"),
        [
            ("PL_MDFe_300b_NT012025_1.04.zip", "2025.001", "1.04"),
            ("PL_BPe_100b_NT022020.zip", "2020.002", None),
            ("PL_009n_NT2023_004_v101_e_NT2019_001_v162.zip", "2023.004", "1.01"),
            ("PL_NFCOM_1.00_NT2023002_Rev1.01.zip", "2023.002", "1.01"),
            ("PL_CTe_400_NT2026.001 RTC_VincPgto_1.01c_corr_2.zip", "2026.001", "1.01c"),
            ("PL_010i_v1.02.zip", None, "1.02"),
            ("PL_NFAg_1.00j.zip", None, "1.00j"),
            ("PL_NFAg_1.00e_NT2026.001 RTC_VincPgto_1.01_Corr.zip", "2026.001", "1.01"),
            ("PL_CTe_400.zip", None, None),
        ],
    )
    def test_pacote_de_schemas(self, arquivo, nt, versao) -> None:
        (nota,) = detectar_nt.notas_da_pagina(_link(arquivo, "Schemas", secao=2))
        assert (nota.categoria, nota.nt, nota.versao) == (XSD, nt, versao)

    def test_nt_sem_identificador_nem_no_titulo_fica_de_fora(self) -> None:
        assert (
            detectar_nt.notas_da_pagina(_link("CTe_Nota_Tecnica_sem_numero.pdf", "Sem número"))
            == []
        )

    def test_mesmo_arquivo_repetido_na_pagina_conta_uma_vez(self) -> None:
        pagina = _link("PL_BPe_100b_NT022020.zip", "Schemas", grupo="BPE", secao=2) + _link(
            "PL_BPe_100b_NT022020.zip", "Nota Técnica", grupo="BPE", secao=2
        )
        assert len(detectar_nt.notas_da_pagina(pagina)) == 1

    def test_titulo_e_nome_do_arquivo_vem_decodificados(self) -> None:
        pagina = _link("CTe_Nota_T&#233;cnica_2027_001_v1.00.pdf", "Nota T&#233;cnica   2027.001")
        (nota,) = detectar_nt.notas_da_pagina(pagina)
        assert nota.titulo == "Nota Técnica 2027.001"
        assert nota.arquivo_publicado == "CTe_Nota_Técnica_2027_001_v1.00.pdf"


class TestDeteccao:
    def test_pagina_do_cte_de_13_12_aponta_so_o_que_o_manifesto_nao_cita(self) -> None:
        avaliacao = _avaliacao(PAGINA)
        novas_nt = {
            nt
            for (doc, cat, nt, _), (motivo, _) in avaliacao.items()
            if cat == NT and motivo == "NOVA"
        }
        assert novas_nt == NOVAS_DA_PAGINA_SALVA
        assert {doc for doc, *_ in avaliacao} == {"CT-e"}

    def test_versao_nova_de_nt_conhecida_e_apontada_com_as_versoes_do_repositorio(self) -> None:
        avaliacao = _avaliacao(_pagina_do("cte"), _manifesto_sem_os_pacotes_cte_de_dezembro())
        # Repositório de então: pacote CT-e NT 2026.004 v1.01; portal: v1.02.
        assert avaliacao[("CT-e", XSD, "2026.004", "1.02")] == ("VERSAO_NOVA", ["1.01"])
        assert avaliacao[("CT-e", NT, "2026.005", "1.01")] == ("VERSAO_NOVA", ["1.00"])
        # A NT 2026.004 v1.02 em PDF já está no manifesto.
        assert ("CT-e", NT, "2026.004", "1.02") not in avaliacao

    def test_nt_conhecida_na_mesma_versao_ou_maior_nao_e_apontada(self) -> None:
        avaliacao = _avaliacao(_pagina_do("nfe"))
        conhecidas = {"2025.002", "2026.011", "2026.007", "2026.010", "2023.003", "2019.001"}
        conhecidas |= {"2015.001"}
        assert not {nt for (_, cat, nt, _) in avaliacao if cat == NT} & conhecidas
        assert avaliacao[("NF-e", NT, "2024.002", "1.10")] == ("VERSAO_NOVA", ["1.00"])

    def test_das_versoes_da_mesma_nt_na_pagina_so_a_maior_conta(self) -> None:
        pagina = (
            _link("NT_2027.008_v1.00_X.pdf", grupo="NFE")
            + _link("NT_2027.008_v1.02_X.pdf", grupo="NFE")
            + _link("NT_2027.008_v1.01_X.pdf", grupo="NFE")
            + _link("NT_2027.008_sem_versao.pdf", grupo="NFE")
        )
        notas = detectar_nt.notas_da_pagina(pagina)
        assert [n.versao for n in detectar_nt.novas(notas, _manifesto())] == ["1.02"]

    def test_versao_compara_numero_e_sufixo(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "CT-e Nota Técnica 2027.001 v1.09", "arquivo": "a.pdf"},
                {"titulo": "CT-e Nota Técnica 2027.002 v1.90", "arquivo": "b.pdf"},
                {"titulo": "CT-e Nota Técnica 2027.003 v.1.4", "arquivo": "c.pdf"},
            ]
        }
        notas = detectar_nt.notas_da_pagina(
            _link("CTe_Nota_Tecnica_2027_001_v1.10.pdf")
            + _link("CTe_Nota_Tecnica_2027_002_v1.90a.pdf")
            + _link("CTe_Nota_Tecnica_2027_003_v1.40.pdf")
        )
        assert [(n.nt, n.versao) for n in detectar_nt.novas(notas, manifesto)] == [
            ("2027.001", "1.10"),
            ("2027.002", "1.90a"),
        ]

    def test_publicacao_sem_versao_de_identificador_conhecido_nao_e_apontada(self) -> None:
        manifesto = {"fontes": [{"titulo": "CT-e Nota Técnica 2027.001 v1.00", "arquivo": "x.pdf"}]}
        notas = detectar_nt.notas_da_pagina(_link("CTe_Nota_Tecnica_2027_001.pdf"))
        assert detectar_nt.novas(notas, manifesto) == []

    def test_mesmo_identificador_em_outro_documento_continua_novo(self) -> None:
        manifesto = {
            "fontes": [{"titulo": "Nota Técnica NF-e 2027.009 v1.00", "arquivo": "nt.pdf"}]
        }
        cte = detectar_nt.NotaTecnica("CT-e", "2027.009", "x", "CTe_Nota_Tecnica_2027_009.pdf")
        nfce = detectar_nt.NotaTecnica("NFC-e", "2027.009", "x", "NT_2027.009.pdf")
        conjunta = detectar_nt.NotaTecnica("DF-e", "2027.009", "x", "DFe NTCJ 2027.009.pdf")
        # NF-e e NFC-e são um projeto só; a conjunta do DF-e precisa de fonte do DF-e.
        assert detectar_nt.novas([cte, nfce, conjunta], manifesto) == [cte, conjunta]

    def test_categoria_separa_nt_informe_e_pacote_de_mesmo_numero(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "CT-e Nota Técnica 2027.001 v1.00", "arquivo": "a.pdf"},
                {"titulo": "Informe Técnico 2027.002 v1.00", "arquivo": "b.pdf"},
                {"titulo": "Schemas CT-e NT 2027.003 v1.00", "arquivo": "c.zip"},
                {"titulo": "Schemas CT-e NT 2027.004 v1.00", "arquivo": "d.xsd"},
                {"titulo": "Planilha da NT CT-e 2027.005 v1.00", "arquivo": "e.xlsx"},
                {"titulo": "Ato CT-e 2027.006 v1.00", "arquivo": "f.pdf"},
            ]
        }
        pagina = (
            _link("CTe_Nota_Tecnica_2027_001_v1.00.pdf")
            + _link("CTe_IT_2027_001_v1.00.pdf", secao=16)
            + _link("PL_CTe_400_NT2027.001_1.00.zip", secao=2)
            + _link("CTe_Nota_Tecnica_2027_002_v1.00.pdf")
            + _link("IT 2027.002 v1.00.pdf", grupo="DFE", secao=16)
            + _link("PL_CTe_400_NT2027.003_1.00.zip", secao=2)
            + _link("PL_CTe_400_NT2027.004_1.00.zip", secao=2)
            + _link("CTe_Nota_Tecnica_2027_005_v1.00.pdf")
            + _link("CTe_Nota_Tecnica_2027_006_v1.00.pdf")
        )
        novas = detectar_nt.novas(detectar_nt.notas_da_pagina(pagina), manifesto)
        assert [(n.categoria, n.nt) for n in novas] == [
            (IT, "2027.001"),
            (XSD, "2027.001"),
            (NT, "2027.002"),
            (NT, "2027.005"),
            (NT, "2027.006"),
        ]

    def test_fonte_sem_documento_vale_para_dfe_e_nfe_mas_nao_para_os_outros(self) -> None:
        manifesto = {
            "fontes": [
                {
                    "titulo": "Informe Técnico 2025.002 v1.71",
                    "arquivo": "sources/oficiais/insumos/tabelas-e-informes/IT-2025.002-v1.71.pdf",
                }
            ]
        }
        pagina = (
            _link("IT 2025.002 v.1.71.pdf", grupo="DFE", secao=16)
            + _link("IT 2025.002 v.1.71 NF-e.pdf", grupo="NFE", secao=16)
            + _link("NF3e_Informe Técnico 2025.002 v1.0 - Novos cClass.pdf", grupo="NF3E", secao=16)
        )
        novas = detectar_nt.novas(detectar_nt.notas_da_pagina(pagina), manifesto)
        assert [n.documento for n in novas] == ["NF3e"]

    def test_fonte_do_dfe_conhece_a_conjunta(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "SVRS DFE: DFe NTCJ 2025.001_CNPJ Alfa_v1.00.pdf", "arquivo": "x.pdf"}
            ]
        }
        notas = detectar_nt.notas_da_pagina(
            _link("DFe NTCJ 2025.001_CNPJ Alfa_v1.00.pdf", grupo="DFE")
        )
        assert detectar_nt.novas(notas, manifesto) == []

    def test_nfe_abi_nao_e_nfe(self) -> None:
        manifesto = {
            "fontes": [
                {
                    "titulo": "Nota Técnica 2027.001 v1.00",
                    "arquivo": "sources/oficiais/insumos/nfe-abi/notas-tecnicas/NT-2027.001-v1.00.pdf",
                }
            ]
        }
        notas = detectar_nt.notas_da_pagina(_link("NT_2027.001_v1.00.pdf", grupo="NFE"))
        assert detectar_nt.novas(notas, manifesto) == notas

    def test_pacote_conhecido_pelo_nome_mesmo_renomeado(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "Pacote", "arquivo": "sources/oficiais/x/pl-010i-v1.02.zip"},
                {"titulo": "EPEC", "arquivo": "sources/oficiais/x/Evento_EPEC_v1.01.zip"},
                {"titulo": "CT-e", "arquivo": "sources/oficiais/x/PL_CTe_400_NT2027.001_v1.01.zip"},
            ]
        }
        pagina = (
            _link("PL_010i_v1.02.zip", grupo="NFE", secao=2)
            + _link("Evento_EPEC_PL_v1.01.zip", grupo="NFE", secao=2)
            + _link("PL_CTe_400.zip", secao=2)
        )
        novas = detectar_nt.novas(detectar_nt.notas_da_pagina(pagina), manifesto)
        # "PL_CTe_400" é prefixo do pacote da NT, mas é outro arquivo.
        assert [n.arquivo_publicado for n in novas] == ["PL_CTe_400.zip"]

    def test_pacote_de_nt_conhecido_pela_versao_da_nt(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "Schemas NF-e (NT 2025.002 v1.60 e NT 2026.011)", "arquivo": "a.zip"}
            ]
        }
        pagina = _link("PL_010b_NT2025_002_v1.30.zip", grupo="NFE", secao=2) + _link(
            "PL_010j_NT2025_002_v1.70.zip", grupo="NFE", secao=2
        )
        novas = detectar_nt.avaliar(detectar_nt.notas_da_pagina(pagina), manifesto)
        assert [(n.arquivo_publicado, motivo, versoes) for n, motivo, versoes in novas] == [
            ("PL_010j_NT2025_002_v1.70.zip", "VERSAO_NOVA", ["1.60"])
        ]

    def test_as_dez_paginas_reais(self) -> None:
        """O que o governo publicou e o repositório não tem, conferido por amostra em cada documento."""
        esperados = {
            "bpe": {("BP-e", XSD, "2026.002", "1.01"), ("BP-e", XSD, "2025.001", "1.14a")},
            "cte": {("CT-e", XSD, "2024.001", None), ("CT-e", NT, "2024.003", "1.01")},
            "dce": set(),
            "mdfe": {("MDF-e", NT, "2022.002", "1.02"), ("MDF-e", XSD, "2024.002", "1.02")},
            "nf3e": {("NF3e", IT, "2025.002", "1.00"), ("NF3e", NT, "2026.002", "1.01")},
            "nfag": {("NFAg", XSD, "2026.002", "1.01"), ("NFAg", XSD, None, "1.00j")},
            "nfce": {("NFC-e", XSD, "2023.004", "1.01")},
            "nfcom": {("NFCom", IT, "2025.001", "1.01"), ("NFCom", NT, "2024.001", "1.01")},
            "nfe": {("NF-e", NT, "2024.002", "1.10"), ("NF-e", XSD, None, "1.01")},
            "nfgas": {("NFGás", XSD, "2026.002", "1.01"), ("NFGás", XSD, None, "1.00e")},
        }
        for documento, amostra in esperados.items():
            avaliacao = _avaliacao(_pagina_do(documento))
            assert amostra <= set(avaliacao), documento
            # A NT conjunta e os informes de DF-e já estão no manifesto: nenhuma página os aponta.
            assert not any(doc == "DF-e" for doc, *_ in avaliacao), documento
        assert _avaliacao(_pagina_do("dce")) == {}
        # As notas que os lotes do BP-e, da NFCom, da NFAg e da NFGás versionaram deixam de ser novidade.
        for documento, versionada in (
            ("bpe", ("BP-e", NT, "2026.006", "1.00")),
            ("nfcom", ("NFCom", NT, "2026.002", "1.01a")),
            ("nfag", ("NFAg", NT, "2026.002", "1.00")),
            ("nfag", ("NFAg", XSD, "2026.004", "1.02")),
            ("nfgas", ("NFGás", NT, "2026.001", "1.01")),
            ("nfgas", ("NFGás", XSD, "2026.004", "1.02")),
        ):
            assert versionada not in _avaliacao(_pagina_do(documento)), versionada

    def test_a_pagina_da_dce_so_tem_o_que_o_lote_versionou(self) -> None:
        """Vazio porque está tudo versionado, não porque a página não traz nada: sem as fontes da DC-e no manifesto, a
        nota e os pacotes voltam a ser novidade."""
        manifesto = _manifesto()
        sem_dce = {
            **manifesto,
            "fontes": [f for f in manifesto["fontes"] if "/dce" not in str(f.get("arquivo"))],
        }
        assert _avaliacao(_pagina_do("dce")) == {}
        novas = _avaliacao(_pagina_do("dce"), sem_dce)
        assert ("DC-e", NT, "2024.001", "1.40") in novas, novas


class TestBacklog:
    def test_item_traz_fonte_versao_hash_e_nasce_aberto_e_inativo(self, tmp_path) -> None:
        pagina = _pagina_com(
            tmp_path, _link("CTe_Nota_Tecnica_2027_001_v1.00.pdf", "Nota Técnica 2027.001")
        )
        notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
        itens = detectar_nt.itens_de_backlog(notas, pagina, _manifesto(), detectado_em="2027-01-05")
        (item,) = [i for i in itens if i["nt"] == "2027.001"]
        assert item["sha256_pagina"] == hashlib.sha256(pagina.read_bytes()).hexdigest()
        assert item["pagina"] == str(pagina) and item["url_pagina"] is None
        assert item["arquivo_publicado"] == "CTe_Nota_Tecnica_2027_001_v1.00.pdf"
        assert (item["categoria"], item["versao"], item["motivo"], item["versoes_conhecidas"]) == (
            NT,
            "1.00",
            "NOVA",
            [],
        )
        assert (item["estado"], item["regra_ativada"], item["detectado_em"]) == (
            "ABERTO",
            False,
            "2027-01-05",
        )

    def test_copia_da_pagina_do_manifesto_acha_a_url_pelos_mesmos_bytes(self, tmp_path) -> None:
        copia = tmp_path / "outro-nome.html"
        shutil.copyfile(_pagina_do("nf3e"), copia)
        notas = detectar_nt.notas_da_pagina(copia.read_text(encoding="utf-8"))
        itens = detectar_nt.itens_de_backlog(notas, copia, _manifesto(), detectado_em="2026-12-15")
        assert itens and {i["url_pagina"] for i in itens} == {
            "https://dfe-portal.svrs.rs.gov.br/Nf3e/Documentos"
        }

    def test_pagina_do_repositorio_cita_a_url_do_portal_pelo_manifesto(self) -> None:
        fontes = {f.get("arquivo"): f for f in _manifesto()["fontes"]}
        for pagina in [PAGINA, *PAGINAS]:
            notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
            itens = detectar_nt.itens_de_backlog(
                notas, pagina, _manifesto(), detectado_em="2026-12-15"
            )
            relativo = pagina.relative_to(RAIZ).as_posix()
            for item in itens:
                assert item["pagina"] == relativo
                assert item["url_pagina"] == fontes[relativo]["url_pagina"]
                assert item["sha256_pagina"] == fontes[relativo]["sha256"]

    def test_registrar_e_idempotente_nas_dez_paginas(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        argumentos = [
            *map(str, PAGINAS),
            "--backlog",
            str(backlog),
            "--data",
            "2026-12-15",
            "--registrar",
        ]
        assert detectar_nt.principal(argumentos) == 0
        primeiro = backlog.read_bytes()
        itens = yaml.safe_load(primeiro)
        # Um item por publicação que a avaliação aponta, sem repetir. A contagem encolhe a cada fonte versionada, por
        # isso o piso de sanidade é só o de haver mais itens do que páginas.
        esperados = {
            (n.documento, n.nt, n.arquivo_publicado)
            for pagina in PAGINAS
            for n, _, _ in detectar_nt.avaliar(
                detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8")), _manifesto()
            )
        }
        assert {(i["documento"], i["nt"], i["arquivo_publicado"]) for i in itens} == esperados
        assert len(itens) == len(esperados) > len(PAGINAS)
        assert detectar_nt.principal(argumentos) == 0
        assert backlog.read_bytes() == primeiro

    def test_mesma_pagina_duas_vezes_na_mesma_execucao_nao_duplica(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        pagina = str(_pagina_do("nfag"))
        detectar_nt.principal([pagina, pagina, "--backlog", str(backlog), "--registrar"])
        sozinha = tmp_path / "sozinha.yaml"
        detectar_nt.principal([pagina, "--backlog", str(sozinha), "--registrar"])
        assert len(yaml.safe_load(backlog.read_text(encoding="utf-8"))) == len(
            yaml.safe_load(sozinha.read_text(encoding="utf-8"))
        )

    def test_backlog_vazio_no_disco_e_lista_vazia(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        backlog.write_text("", encoding="utf-8")
        detectar_nt.principal([str(_pagina_do("nfgas")), "--backlog", str(backlog), "--registrar"])
        assert {i["documento"] for i in yaml.safe_load(backlog.read_text(encoding="utf-8"))} == {
            "NFGás"
        }

    def test_nova_publicacao_depois_acrescenta_sem_apagar_o_que_ja_estava(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        detectar_nt.principal(
            [str(PAGINA), "--backlog", str(backlog), "--data", "2026-12-13", "--registrar"]
        )
        antes = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        pagina = _pagina_com(
            tmp_path, _link("CTe_Nota_Tecnica_2027_001_v1.00.pdf", "Nota Técnica 2027.001")
        )
        detectar_nt.principal(
            [str(pagina), "--backlog", str(backlog), "--data", "2027-01-05", "--registrar"]
        )
        depois = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        assert depois[: len(antes)] == antes
        assert [i["nt"] for i in depois[len(antes) :]] == ["2027.001"]

    def test_sem_registrar_so_lista(self, tmp_path, capsys) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        manifesto = tmp_path / "manifest.yaml"
        manifesto.write_text(
            yaml.safe_dump(_manifesto_sem_os_pacotes_cte_de_dezembro(), allow_unicode=True),
            encoding="utf-8",
        )
        argumentos = [str(_pagina_do("cte")), "--backlog", str(backlog)]
        assert detectar_nt.principal([*argumentos, "--manifesto", str(manifesto)]) == 0
        assert not backlog.exists()
        saida = capsys.readouterr().out.splitlines()
        assert (
            "CT-e Schemas 2026.004 v1.02 [VERSAO_NOVA]: PL_CTe_400_NT2026.004 RTC_1.02.zip" in saida
        )
        assert (
            "CT-e NT 2019.001 [NOVA]: CTe_Nota_Tecnica_2019_001_Comprovante de Entrega.pdf" in saida
        )
        assert "CT-e Schemas [NOVA]: PL_CTe_400.zip" in saida

    def test_backlog_do_repositorio_esta_em_dia_com_as_paginas_salvas(self, tmp_path) -> None:
        """Fluxo inteiro sobre as páginas reais: o backlog versionado já tem tudo, e só ele seria escrito."""
        copia = tmp_path / "BACKLOG-NT.yaml"
        shutil.copyfile(RAIZ / "docs/BACKLOG-NT.yaml", copia)
        argumentos = [str(PAGINA), *map(str, PAGINAS), "--backlog", str(copia), "--registrar"]
        assert detectar_nt.principal(argumentos) == 0
        assert copia.read_bytes() == (RAIZ / "docs/BACKLOG-NT.yaml").read_bytes()
        registrados = yaml.safe_load(copia.read_text(encoding="utf-8"))
        assert {i["nt"] for i in registrados if i["documento"] == "CT-e"} >= NOVAS_DA_PAGINA_SALVA
        assert all(i["regra_ativada"] is False and i["estado"] == "ABERTO" for i in registrados)


class TestPaginaMalformada:
    @pytest.mark.parametrize(
        "conteudo",
        [
            b"",
            b"\xff\xfe\x00<html>",
            b"<html><body>Erro 500</body></html>",
            # Corte no meio do link: sem o fechamento, não há publicação a ler.
            b"<a href=\"#\" onclick=\"download_arquivo_estatico('CTE', 3, 'CTe_Nota_Tecnica_2027_001",
        ],
    )
    def test_pagina_sem_link_e_recusada_e_as_outras_seguem(
        self, tmp_path, capsys, conteudo
    ) -> None:
        ruim = tmp_path / "ruim.html"
        ruim.write_bytes(conteudo)
        backlog = tmp_path / "BACKLOG-NT.yaml"
        argumentos = [str(ruim), str(_pagina_do("nfgas")), "--backlog", str(backlog), "--registrar"]
        assert detectar_nt.principal(argumentos) == 1
        assert (
            "ruim.html: sem link de download do portal; página recusada" in capsys.readouterr().err
        )
        itens = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        assert itens and {i["pagina"] for i in itens} == {
            _pagina_do("nfgas").relative_to(RAIZ).as_posix()
        }

    def test_so_pagina_ruim_nao_cria_backlog(self, tmp_path) -> None:
        ruim = tmp_path / "ruim.html"
        ruim.write_text("<html></html>", encoding="utf-8")
        backlog = tmp_path / "BACKLOG-NT.yaml"
        assert detectar_nt.principal([str(ruim), "--backlog", str(backlog), "--registrar"]) == 1
        assert not backlog.exists()


class TestNuncaAtivaRegra:
    def test_registrar_so_escreve_o_backlog_e_nao_toca_regra_nem_fonte(self, tmp_path) -> None:
        protegidos = (
            RAIZ / "app",
            RAIZ / "data",
            RAIZ / "src",
            RAIZ / "sources" / "manifest.yaml",
            RAIZ / "docs" / "MATRIZ-CAPACIDADES.md",
            RAIZ / "docs" / "BACKLOG-NT.yaml",
            PAGINA,
            PORTAL,
        )
        antes = _impressao(*protegidos)
        pagina = _pagina_com(
            tmp_path, _link("CTe_Nota_Tecnica_2027_001_v1.00.pdf", "Nota Técnica 2027.001")
        )
        backlog = tmp_path / "BACKLOG-NT.yaml"
        argumentos = [str(pagina), *map(str, PAGINAS), "--backlog", str(backlog), "--registrar"]
        assert detectar_nt.principal(argumentos) == 0
        assert backlog.is_file()
        assert _impressao(*protegidos) == antes
        itens = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        assert itens and {(i["estado"], i["regra_ativada"]) for i in itens} == {("ABERTO", False)}

    def test_o_detector_nao_importa_o_motor(self) -> None:
        arvore = ast.parse((RAIZ / "scripts/detectar_nt.py").read_text(encoding="utf-8"))
        importados = {
            (no.module if isinstance(no, ast.ImportFrom) else alias.name).split(".")[0]
            for no in ast.walk(arvore)
            if isinstance(no, (ast.Import, ast.ImportFrom))
            for alias in (no.names if isinstance(no, ast.Import) else [None])
            if (no.module if isinstance(no, ast.ImportFrom) else alias.name)
        }
        assert not importados & {"app", "notasbr", "src"}

    def test_unica_escrita_do_detector_e_o_backlog(self, tmp_path, monkeypatch) -> None:
        escritas: list[Path] = []
        original = Path.write_text

        def espiao(self: Path, *args, **kwargs):
            escritas.append(self)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", espiao)
        backlog = tmp_path / "BACKLOG-NT.yaml"
        detectar_nt.principal([*map(str, PAGINAS), "--backlog", str(backlog), "--registrar"])
        assert escritas == [backlog]

    @pytest.mark.parametrize("modulo", ["scripts/detectar_nt.py"])
    def test_nenhum_campo_do_item_ativa_regra(self, modulo) -> None:
        texto = (RAIZ / modulo).read_text(encoding="utf-8")
        assert '"regra_ativada": False' in texto and 'regra_ativada": True' not in texto


def test_execucao_como_modulo(monkeypatch, tmp_path) -> None:
    import runpy
    import sys

    monkeypatch.setattr(
        sys, "argv", ["detectar_nt", str(_pagina_do("dce")), "--backlog", str(tmp_path / "b")]
    )
    monkeypatch.delitem(sys.modules, "scripts.detectar_nt")
    with pytest.raises(SystemExit) as saida:
        runpy.run_module("scripts.detectar_nt", run_name="__main__")
    assert saida.value.code == 0


class TestContraprova:
    """Achados da contraprova da seção 10: nome de pacote comparado por igualdade e URL pelos mesmos bytes."""

    def test_pacote_cujo_nome_e_trecho_de_outro_conhecido_continua_novo(self) -> None:
        manifesto = {
            "fontes": [
                {"titulo": "Pacote NF-e", "arquivo": "sources/oficiais/x/NFe_Eventos_RTC.zip"},
                {"titulo": "Pacote", "arquivo": "sources/oficiais/x/PL_NFe_10.zip"},
            ]
        }
        pagina = _link("Eventos_RTC.zip", grupo="NFE", secao=2) + _link(
            "PL_NFe_1.zip", grupo="NFE", secao=2
        )
        novas = detectar_nt.novas(detectar_nt.notas_da_pagina(pagina), manifesto)
        assert [n.arquivo_publicado for n in novas] == ["Eventos_RTC.zip", "PL_NFe_1.zip"]

    def test_pacote_conhecido_pelo_nome_citado_no_titulo_ou_na_url(self) -> None:
        manifesto = {
            "fontes": [
                {
                    "titulo": "SVRS BPE: PL_BPe_100b_NT2026.004 RTC 1.02.zip",
                    "arquivo": "sources/oficiais/x/PL-BPe-renomeado.zip",
                },
                {
                    "titulo": "Pacote MDF-e",
                    "arquivo": "sources/oficiais/x/outro.zip",
                    "url_arquivo": (
                        "https://dfe-portal.svrs.rs.gov.br/MDFE/DownloadArquivoEstatico/?sistema=MDFE"
                        "&tipoArquivo=2&nomeArquivo=PL_MDFe_300b_NT012025_1.04.zip"
                    ),
                },
                {
                    "titulo": "Pacote",
                    "arquivo": "sources/oficiais/x/z.zip",
                    "versao_declarada": "pacote `Evento_CCe_PL_v1.01.zip`",
                },
            ]
        }
        pagina = (
            _link("PL_BPe_100b_NT2026.004 RTC 1.02.zip", grupo="BPE", secao=2)
            + _link("PL_MDFe_300b_NT012025_1.04.zip", grupo="MDFE", secao=2)
            + _link("Evento_CCe_v1.01.zip", grupo="NFE", secao=2)
        )
        assert detectar_nt.novas(detectar_nt.notas_da_pagina(pagina), manifesto) == []

    def test_url_vem_da_entrada_de_mesmo_hash_quando_a_do_caminho_nao_tem(self, tmp_path) -> None:
        pagina = _pagina_com(tmp_path, _link("CTe_Nota_Tecnica_2027_001_v1.00.pdf"))
        hash_pagina = hashlib.sha256(pagina.read_bytes()).hexdigest()
        manifesto = {
            "fontes": [
                {"arquivo": str(pagina), "sha256": hash_pagina},
                {
                    "arquivo": "outro/lugar.html",
                    "sha256": hash_pagina,
                    "url_pagina": "https://portal/Doc",
                },
            ]
        }
        notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
        itens = detectar_nt.itens_de_backlog(notas, pagina, manifesto, detectado_em="2027-01-05")
        assert itens and {i["url_pagina"] for i in itens} == {"https://portal/Doc"}
