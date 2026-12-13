"""Detector de Nota Técnica nova (V7 §10.8): registra fonte e hash, abre backlog e nunca ativa regra.

Sem rede: a "lista do portal" é a página do SVRS CT-e salva em `sources/oficiais/` (a mesma do manifesto, com
o SHA-256 conferido), e as variações vêm de cópias dela em `tmp_path`.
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
LINK = "<a href=\"#\" onclick=\"download_arquivo_estatico('CTE', 3, '{arquivo}');\">{titulo}</a>"
#: Nenhuma fonte do manifesto cita estes identificadores para o CT-e.
NOVAS_DA_PAGINA_SALVA = {
    "2024.003",
    "2023.002",
    "2022.001",
    "2020.001",
    "2021.001",
    "2020.002",
    "2019.001",
}


def _manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))


def _pagina_com(tmp_path: Path, *links: str) -> Path:
    destino = tmp_path / "portal.html"
    destino.write_text(PAGINA.read_text(encoding="utf-8") + "\n".join(links), encoding="utf-8")
    return destino


def _impressao(*alvos: Path) -> dict[str, str]:
    digest = {}
    for alvo in alvos:
        arquivos = [alvo] if alvo.is_file() else sorted(p for p in alvo.rglob("*") if p.is_file())
        for arquivo in arquivos:
            if "__pycache__" not in arquivo.parts:
                digest[str(arquivo)] = hashlib.sha256(arquivo.read_bytes()).hexdigest()
    return digest


class TestDeteccao:
    def test_pagina_salva_do_portal_aponta_so_o_que_o_manifesto_nao_cita(self) -> None:
        notas = detectar_nt.notas_da_pagina(PAGINA.read_text(encoding="utf-8"))
        assert {n.nt for n in notas} > NOVAS_DA_PAGINA_SALVA
        desconhecidas = detectar_nt.novas(notas, _manifesto())
        assert {n.nt for n in desconhecidas} == NOVAS_DA_PAGINA_SALVA
        assert {n.documento for n in desconhecidas} == {"CT-e"}

    def test_nt_conhecida_nao_e_apontada(self) -> None:
        notas = detectar_nt.notas_da_pagina(PAGINA.read_text(encoding="utf-8"))
        conhecidas = {n.nt for n in notas} - NOVAS_DA_PAGINA_SALVA
        assert {"2026.005", "2026.004", "2023.001", "2015.002", "2025.001"} <= conhecidas

    def test_so_link_de_nota_tecnica_conta(self) -> None:
        pagina = (
            LINK.format(arquivo="PL_CTe_400_NT2027.001.zip", titulo="Schemas NT 2027.001")
            + LINK.format(arquivo="CTe_Manual_2027_001.pdf", titulo="Manual").replace(
                "', 3", "', 1"
            )
            + LINK.format(arquivo="CTe_Nota_Tecnica_sem_numero.pdf", titulo="Sem número")
        )
        assert detectar_nt.notas_da_pagina(pagina) == []

    def test_mesmo_identificador_em_outro_documento_continua_novo(self) -> None:
        manifesto = {"fontes": [{"titulo": "Schemas XML NF-e - NT 2027.009 v1.00"}]}
        cte = detectar_nt.NotaTecnica("CT-e", "2027.009", "x", "CTe_Nota_Tecnica_2027_009.pdf")
        nfe = detectar_nt.NotaTecnica("NF-e", "2027.009", "x", "NFe_Nota_Tecnica_2027_009.pdf")
        conjunta = detectar_nt.NotaTecnica("DF-e", "2027.009", "x", "DFe NTCJ 2027.009.pdf")
        assert detectar_nt.novas([cte, nfe, conjunta], manifesto) == [cte]

    def test_titulo_e_nome_do_arquivo_vem_decodificados(self) -> None:
        pagina = LINK.format(
            arquivo="CTe_Nota_T&#233;cnica_2027_001_v1.00.pdf",
            titulo="Nota T&#233;cnica   2027.001",
        )
        (nota,) = detectar_nt.notas_da_pagina(pagina)
        assert nota.titulo == "Nota Técnica 2027.001"
        assert nota.arquivo_publicado == "CTe_Nota_Técnica_2027_001_v1.00.pdf"


class TestBacklog:
    def test_item_traz_fonte_hash_e_nasce_aberto_e_inativo(self, tmp_path) -> None:
        pagina = _pagina_com(
            tmp_path,
            LINK.format(
                arquivo="CTe_Nota_Tecnica_2027_001_v1.00.pdf", titulo="Nota Técnica 2027.001"
            ),
        )
        notas = detectar_nt.notas_da_pagina(pagina.read_text(encoding="utf-8"))
        itens = detectar_nt.itens_de_backlog(
            detectar_nt.novas(notas, _manifesto()), pagina, _manifesto(), detectado_em="2027-01-05"
        )
        (item,) = [i for i in itens if i["nt"] == "2027.001"]
        assert item["sha256_pagina"] == hashlib.sha256(pagina.read_bytes()).hexdigest()
        assert item["pagina"] == str(pagina) and item["url_pagina"] is None
        assert item["arquivo_publicado"] == "CTe_Nota_Tecnica_2027_001_v1.00.pdf"
        assert (item["estado"], item["regra_ativada"], item["detectado_em"]) == (
            "ABERTO",
            False,
            "2027-01-05",
        )

    def test_copia_da_pagina_do_manifesto_acha_a_url_pelos_mesmos_bytes(self, tmp_path) -> None:
        copia = tmp_path / "outro-nome.html"
        shutil.copyfile(PAGINA, copia)
        notas = detectar_nt.notas_da_pagina(copia.read_text(encoding="utf-8"))
        itens = detectar_nt.itens_de_backlog(
            detectar_nt.novas(notas, _manifesto()), copia, _manifesto(), detectado_em="2026-12-13"
        )
        assert itens and {i["url_pagina"] for i in itens} == {
            "https://dfe-portal.svrs.rs.gov.br/Cte/Documentos"
        }

    def test_pagina_do_repositorio_cita_a_url_do_portal_pelo_manifesto(self) -> None:
        itens = detectar_nt.itens_de_backlog(
            detectar_nt.novas(
                detectar_nt.notas_da_pagina(PAGINA.read_text(encoding="utf-8")), _manifesto()
            ),
            PAGINA,
            _manifesto(),
            detectado_em="2026-12-13",
        )
        assert {i["url_pagina"] for i in itens} == {
            "https://dfe-portal.svrs.rs.gov.br/Cte/Documentos"
        }
        assert {i["pagina"] for i in itens} == {PAGINA.relative_to(RAIZ).as_posix()}
        assert {i["sha256_pagina"] for i in itens} == {
            next(f["sha256"] for f in _manifesto()["fontes"] if f.get("arquivo") == i["pagina"])
            for i in itens
        }

    def test_registrar_e_idempotente(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        argumentos = [str(PAGINA), "--backlog", str(backlog), "--data", "2026-12-13", "--registrar"]
        assert detectar_nt.principal(argumentos) == 0
        primeiro = backlog.read_bytes()
        assert len(yaml.safe_load(primeiro)) == len(NOVAS_DA_PAGINA_SALVA)
        assert detectar_nt.principal(argumentos) == 0
        assert backlog.read_bytes() == primeiro

    def test_nt_nova_depois_acrescenta_sem_apagar_o_que_ja_estava(self, tmp_path) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        detectar_nt.principal(
            [str(PAGINA), "--backlog", str(backlog), "--data", "2026-12-13", "--registrar"]
        )
        antes = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        pagina = _pagina_com(
            tmp_path,
            LINK.format(
                arquivo="CTe_Nota_Tecnica_2027_001_v1.00.pdf", titulo="Nota Técnica 2027.001"
            ),
        )
        detectar_nt.principal(
            [str(pagina), "--backlog", str(backlog), "--data", "2027-01-05", "--registrar"]
        )
        depois = yaml.safe_load(backlog.read_text(encoding="utf-8"))
        assert depois[: len(antes)] == antes
        assert [i["nt"] for i in depois[len(antes) :]] == ["2027.001"]

    def test_sem_registrar_so_lista(self, tmp_path, capsys) -> None:
        backlog = tmp_path / "BACKLOG-NT.yaml"
        assert detectar_nt.principal([str(PAGINA), "--backlog", str(backlog)]) == 0
        assert not backlog.exists()
        assert "NT 2019.001" in capsys.readouterr().out

    def test_backlog_do_repositorio_tem_tudo_o_que_a_pagina_salva_aponta(self) -> None:
        registrados = yaml.safe_load((RAIZ / "docs/BACKLOG-NT.yaml").read_text(encoding="utf-8"))
        assert {i["nt"] for i in registrados if i["documento"] == "CT-e"} >= NOVAS_DA_PAGINA_SALVA
        assert all(i["regra_ativada"] is False for i in registrados)


class TestNuncaAtivaRegra:
    def test_registrar_so_escreve_o_backlog_e_nao_toca_regra_nem_fonte(self, tmp_path) -> None:
        protegidos = (
            RAIZ / "app",
            RAIZ / "data",
            RAIZ / "src",
            RAIZ / "sources" / "manifest.yaml",
            RAIZ / "docs" / "MATRIZ-CAPACIDADES.md",
            PAGINA,
        )
        antes = _impressao(*protegidos)
        pagina = _pagina_com(
            tmp_path,
            LINK.format(
                arquivo="CTe_Nota_Tecnica_2027_001_v1.00.pdf", titulo="Nota Técnica 2027.001"
            ),
        )
        backlog = tmp_path / "BACKLOG-NT.yaml"
        assert detectar_nt.principal([str(pagina), "--backlog", str(backlog), "--registrar"]) == 0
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
        detectar_nt.principal([str(PAGINA), "--backlog", str(backlog), "--registrar"])
        assert escritas == [backlog]

    @pytest.mark.parametrize("modulo", ["scripts/detectar_nt.py"])
    def test_nenhum_campo_do_item_ativa_regra(self, modulo) -> None:
        texto = (RAIZ / modulo).read_text(encoding="utf-8")
        assert '"regra_ativada": False' in texto and 'regra_ativada": True' not in texto
