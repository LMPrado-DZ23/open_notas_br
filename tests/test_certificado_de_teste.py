"""O A1 de teste do integrador (`scripts/gerar_a1_de_teste.py`) e a documentação sobre o certificado na simulação."""

from __future__ import annotations

import pathlib
import re

import pytest
from app.certificates import conferencia, icp_brasil
from app.certificates.cofre import CertificadoA1
from app.core.config import Settings
from scripts import gerar_a1_de_teste

RAIZ = pathlib.Path(__file__).resolve().parent.parent
CNPJS = ("11222333000181", "12ABC34501DE35")


def _gerar(pasta: pathlib.Path) -> None:
    argumentos = [parte for cnpj in CNPJS for parte in ("--cnpj", cnpj)]
    assert gerar_a1_de_teste.main([*argumentos, "--saida", str(pasta)]) == 0


def _abrir(pasta: pathlib.Path, cnpj: str) -> CertificadoA1:
    senha = (pasta / "senha.txt").read_text("ascii")
    return CertificadoA1.de_pfx((pasta / f"{cnpj}.pfx").read_bytes(), senha)


async def test_gera_um_por_cnpj_e_so_vale_onde_a_raiz_foi_configurada(tmp_path, capsys) -> None:
    pasta = tmp_path / "a1"
    _gerar(pasta)
    raiz = (pasta / "raiz.pem").read_text("ascii")
    assert "CERTIFICADO_RAIZES_SINTETICAS_PEM" in capsys.readouterr().out
    assert sorted(p.name for p in pasta.iterdir()) == sorted(
        [*(f"{c}.pfx" for c in CNPJS), ".gitignore", "raiz.pem", "senha.txt"]
    ), "as chaves da raiz e da AC não são gravadas"

    conf = Settings(environment="test", certificado_raizes_sinteticas_pem=raiz)
    for cnpj in CNPJS:
        certificado = _abrir(pasta, cnpj)
        assert certificado.cnpj == cnpj
        conferida, _ = await conferencia.conferir(certificado, conf=conf, usar_cache=False)
        assert conferida.raiz_sintetica

    # Fora da instalação que configurou a raiz, o motor recusa.
    sem_raiz = Settings(environment="test", certificado_raizes_sinteticas_pem="")
    with pytest.raises(icp_brasil.ErroCadeia):
        await conferencia.conferir(_abrir(pasta, CNPJS[0]), conf=sem_raiz, usar_cache=False)
    # E produção não sobe com a variável, nem monta o repositório de confiança com ela.
    with pytest.raises(icp_brasil.ErroRepositorioICP):
        icp_brasil._montar(
            conf.certificado_icp_pacote, conf.certificado_icp_pacote_sha512, raiz, True
        )


@pytest.mark.parametrize("cnpj", ["11222333000180", "123", ""])
def test_cnpj_invalido_nao_grava_nada(tmp_path, capsys, cnpj) -> None:
    assert gerar_a1_de_teste.main(["--cnpj", cnpj, "--saida", str(tmp_path / "a1")]) == 2
    assert "CNPJ inválido" in capsys.readouterr().err
    assert not (tmp_path / "a1").exists()


def test_nao_sobrescreve_uma_pasta_usada(tmp_path, capsys) -> None:
    (tmp_path / "raiz.pem").write_text("outra", encoding="ascii")

    assert gerar_a1_de_teste.main(["--cnpj", CNPJS[0], "--saida", str(tmp_path)]) == 2

    assert (tmp_path / "raiz.pem").read_text("ascii") == "outra"
    assert "pasta nova" in capsys.readouterr().err


#: A afirmação errada que já esteve nos documentos: a de que a simulação dispensa o A1.
_DISPENSA = re.compile(
    r"mock[^.\n]{0,60}(não exige|não precisa|dispensa|sem)[^.\n]{0,20}certificado(?! real)"
    r"|certificado (não é obrigatório|é dispensável|é opcional)"
    r"|certificado[^.\n]{0,40}dispensável[^.\n]{0,40}(mock|simula)",
    re.IGNORECASE,
)


def _documentos() -> list[pathlib.Path]:
    return [
        RAIZ / "README.md",
        RAIZ / "CONTRIBUTING.md",
        RAIZ / ".env.example",
        RAIZ / "llms.txt",
        *sorted((RAIZ / "docs").rglob("*.md")),
    ]


@pytest.mark.parametrize(
    "frase",
    [
        "cp .env.example .env  # o mock não exige certificado",
        "**Certificado não é obrigatório para contribuir.**",
        "No mock o certificado é dispensável",
        "o certificado é dispensável na simulação",
        "NFSE_ADAPTER=mock dispensa certificado",
    ],
)
def test_a_guarda_pega_a_afirmacao_errada(frase: str) -> None:
    assert _DISPENSA.search(frase)


def test_nenhum_documento_diz_que_a_simulacao_dispensa_o_certificado() -> None:
    achados = [
        f"{caminho.relative_to(RAIZ)}: {achado.group(0)}"
        for caminho in _documentos()
        for achado in _DISPENSA.finditer(caminho.read_text(encoding="utf-8"))
    ]
    assert achados == []


def test_saida_que_e_um_arquivo_e_recusada_sem_mexer_nele(tmp_path, capsys) -> None:
    arquivo = tmp_path / "a1"
    arquivo.write_text("meu", encoding="ascii")

    assert gerar_a1_de_teste.main(["--cnpj", CNPJS[0], "--saida", str(arquivo)]) == 2
    assert arquivo.read_text("ascii") == "meu" and "pasta" in capsys.readouterr().err
