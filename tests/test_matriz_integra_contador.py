"""Domínio "Integra Contador" da matriz (Emenda 02 §2): as células conferem com as fontes oficiais baixadas.

Nada aqui chama API: o teste lê os bytes versionados em `sources/oficiais/integra-contador-2026-12-13/`, confere o
hash do manifesto e cruza cada `idServico` da matriz com o catálogo e com as páginas de especificação.
"""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
from dataclasses import replace
from functools import cache
from pathlib import Path

import pytest
import yaml
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
DIR = RAIZ / "sources" / "oficiais" / "integra-contador-2026-12-13"
CATALOGO = DIR / "doc-catalogo-de-servicos.html"
PAGINAS = DIR / "doc-integra-contador-paginas-20261213.tar.xz"
INDICE = DIR / "doc-integra-contador-indice-paginas.tsv"


def _celulas() -> list[matriz.Celula]:
    return [c for c in matriz.CELULAS if c.documento == matriz.DOMINIO_INTEGRA_CONTADOR]


@cache
def _paginas() -> dict[str, bytes]:
    with tarfile.open(PAGINAS, "r:xz") as arquivo:
        membros = {}
        for membro in arquivo.getmembers():
            extraido = arquivo.extractfile(membro)
            assert extraido is not None
            membros[membro.name] = extraido.read()
    return membros


def _texto(pagina: bytes) -> str:
    return re.sub(r"<[^>]+>", " ", pagina.decode("utf-8"))


@cache
def _ids_do_catalogo() -> frozenset[str]:
    texto = _texto(CATALOGO.read_bytes())
    return frozenset(re.findall(r"\b[A-Z][A-Z0-9]{3,}\d{2,3}\b", texto))


@cache
def _ids_com_pagina_de_servico() -> frozenset[str]:
    achados: set[str] = set()
    for nome, pagina in _paginas().items():
        if "__servicos__" in nome and "__exemplos__" not in nome:
            achados.update(re.findall(r"idServico:\s*([A-Z0-9]+)", _texto(pagina)))
    return frozenset(achados)


def test_dominio_declara_um_conector_e_os_servicos_da_secao_2() -> None:
    celulas = _celulas()
    sistemas = {c.escopo.identidade for c in celulas}
    assert {
        "PGDASD",
        "DEFIS",
        "REGIMEAPURACAO",
        "PGMEI",
        "CCMEI",
        "DASNSIMEI",
        "PROCURACOES",
        "SITFIS",
        "SICALC",
        "PAGTOWEB",
        "CAIXAPOSTAL",
        "DTE",
        "DCTFWEB",
        "MIT",
        "plataforma Integra Contador",
    } <= sistemas
    assert [c for c in celulas if c.capacidade == "conector comum"] == [
        matriz._CELULA_CONECTOR_INTEGRA
    ]
    assert matriz.DOMINIO_INTEGRA_CONTADOR in matriz.DOMINIOS_UNIVERSAIS
    assert matriz.validar() == []


def test_pgdasd_tem_leitura_guia_e_transmissao_com_contrato_serpro() -> None:
    por_capacidade = {c.capacidade: c for c in _celulas() if c.escopo.identidade == "PGDASD"}
    assert set(por_capacidade) == {"leitura", "geração de guia", "transmissão"}
    for celula in por_capacidade.values():
        assert celula.dependencia is matriz.Dependencia.CONTRATO_SERPRO
        assert celula.implementacao is matriz.Implementacao.NOT_STARTED
        assert celula.validacao is matriz.Validacao.NONE
        assert "nenhuma chamada foi feita" in celula.nota
    assert "TRANSDECLARACAO11" in por_capacidade["transmissão"].escopo.operacao
    assert "autorização escrita do dono" in por_capacidade["transmissão"].nota
    assert "autorização escrita" not in por_capacidade["leitura"].nota


def test_servicos_sem_pagina_de_especificacao_ficam_fonte_oficial_indisponivel() -> None:
    indisponiveis = [
        c for c in _celulas() if c.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
    ]
    assert {(c.escopo.identidade, c.capacidade) for c in indisponiveis} == {
        ("DCTFWEB", "leitura"),
        ("DCTFWEB", "geração de guia"),
        ("PARC-PAEX e PARC-SIPADE", "leitura"),
        ("PARC-PAEX e PARC-SIPADE", "geração de guia"),
        ("SICALC", "leitura"),
    }
    assert all("pesquisa 2026-12-13" in c.nota for c in indisponiveis)


def test_ids_da_matriz_existem_no_catalogo_oficial_baixado() -> None:
    catalogo = _ids_do_catalogo()
    # Caixa Postal 64, 65 e 66 têm página de especificação mas ainda não constam do catálogo.
    fora_do_catalogo = {"QTQMSG64", "ANEXOSMSG65", "URLANEXOMSG66"}
    ids = {
        i.strip()
        for c in _celulas()
        if c.escopo.operacao and c.capacidade != "conector comum"
        for i in c.escopo.operacao.split(",")
    }
    assert ids - catalogo == fora_do_catalogo
    assert fora_do_catalogo <= _ids_com_pagina_de_servico()


def test_servico_publicado_tem_pagina_e_o_indisponivel_nao_tem() -> None:
    com_pagina = _ids_com_pagina_de_servico()
    for celula in _celulas():
        if celula.capacidade == "conector comum":
            continue
        ids = {i.strip() for i in celula.escopo.operacao.split(",")}
        if celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL:
            assert ids.isdisjoint(com_pagina), celula.escopo
        else:
            assert ids <= com_pagina, celula.escopo


def test_validar_detecta_celula_do_dominio_ausente(monkeypatch: pytest.MonkeyPatch) -> None:
    removida = matriz._CELULA_CONECTOR_INTEGRA
    monkeypatch.setattr(matriz, "CELULAS", tuple(c for c in matriz.CELULAS if c is not removida))
    assert any("célula Integra Contador ausente" in erro for erro in matriz.validar())


@pytest.mark.parametrize(
    ("mudanca", "trecho"),
    [
        ({"dependencia": matriz.Dependencia.NONE}, "dependência deve ser CONTRATO_SERPRO"),
        (
            {"implementacao": matriz.Implementacao.IMPLEMENTED},
            "só vale NOT_STARTED/NONE",
        ),
        ({"validacao": matriz.Validacao.TESTED_LOCAL}, "só vale NOT_STARTED/NONE"),
        ({"fonte": "sources/inexistente.html"}, "fonte oficial baixada não existe"),
    ],
)
def test_validar_recusa_estado_do_dominio_sem_contrato(
    monkeypatch: pytest.MonkeyPatch, mudanca: dict[str, object], trecho: str
) -> None:
    alvo = matriz._CELULA_CONECTOR_INTEGRA
    monkeypatch.setattr(
        matriz,
        "CELULAS",
        tuple(replace(c, **mudanca) if c is alvo else c for c in matriz.CELULAS),
    )
    assert any(trecho in erro for erro in matriz.validar())


def test_simples_x_cbs_e_ibs_reavaliadas_so_no_texto() -> None:
    celulas = [
        c
        for c in matriz.CELULAS
        if c.escopo.regime == "Simples Nacional" and c.escopo.tributo in ("CBS", "IBS")
    ]
    assert {c.escopo.tributo for c in celulas} == {"CBS", "IBS"}
    for celula in celulas:
        assert (celula.implementacao, celula.validacao, celula.dependencia) == (
            matriz.Implementacao.NOT_STARTED,
            matriz.Validacao.NONE,
            matriz.Dependencia.NONE,
        )
        assert "reavaliada em 2026-12-13" in celula.nota
        assert "PGDAS de 2027" in celula.nota
        assert "não calcula IBS nem CBS" in celula.nota
        assert not celula.evidencia


def _manifesto() -> dict[str, dict[str, object]]:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    return {f["id"]: f for f in dados["fontes"]}


def test_manifesto_registra_cada_fonte_com_os_bytes_baixados() -> None:
    ids = [i for i in _manifesto() if i.startswith(("F-IC-", "F-PGDASD-REFORMA-"))]
    assert len(ids) == 16
    for id_ in ids:
        fonte = _manifesto()[id_]
        caminho = RAIZ / str(fonte["arquivo"])
        dados = caminho.read_bytes()
        assert len(dados) == fonte["bytes"], id_
        assert hashlib.sha256(dados).hexdigest() == fonte["sha256"], id_
        assert fonte["status_coleta"] == "coletado"
        assert fonte["oficial"] is True
        assert str(fonte["url_arquivo"]).startswith("https://")


def test_indice_de_paginas_confere_com_o_arquivo_e_so_tem_html_de_documentacao() -> None:
    linhas = INDICE.read_text(encoding="utf-8").splitlines()
    assert linhas[0].split("\t") == [
        "url",
        "membro_no_tar_xz",
        "http",
        "content_type",
        "bytes",
        "sha256",
    ]
    paginas = _paginas()
    assert len(linhas) - 1 == len(paginas) == 315
    for linha in linhas[1:]:
        url, membro, http, tipo, tamanho, sha = linha.split("\t")
        assert url.startswith("https://apicenter.estaleiro.serpro.gov.br/documentacao/")
        assert (http, tipo) == ("200", "text/html")
        dados = paginas[membro]
        assert len(dados) == int(tamanho)
        assert hashlib.sha256(dados).hexdigest() == sha
        # HTML de erro (página de 403 ou 500) não é fonte: toda página tem o miolo do mkdocs e o título.
        assert b"md-content" in dados
        assert b"<title>" in dados
    manifesto = _manifesto()["F-IC-DOC-PAGINAS-20261213"]
    assert hashlib.sha256(INDICE.read_bytes()).hexdigest() == manifesto["indice_sha256"]


def test_openapi_oficial_e_so_o_envelope_com_cinco_caminhos() -> None:
    especificacao = yaml.safe_load(
        (DIR / "api-integra-contador-sp.yaml").read_text(encoding="utf-8")
    )
    assert especificacao["openapi"].startswith("3.0")
    assert sorted(especificacao["paths"]) == [
        "/Apoiar",
        "/Consultar",
        "/Declarar",
        "/Emitir",
        "/Monitorar",
    ]
    assert especificacao["servers"][0]["url"] == (
        "https://gateway.apiserpro.serpro.gov.br/integra-contador/v1"
    )
    assert "integra-contador-trial" not in (DIR / "api-integra-contador-sp.yaml").read_text(
        encoding="utf-8"
    )


def test_tabela_de_precos_oficial_tem_tres_categorias_de_oito_faixas() -> None:
    produto = (DIR / "loja-serpro-produto-integracontador.json").read_bytes().decode("utf-8")
    assert "Você paga apenas pelo que consumir" in produto
    for categoria, primeira, ultima in (
        ("Consulta", "R$ 0,24", "R$ 0,06"),
        ("Emissão", "R$ 0,32", "R$ 0,08"),
        ("Declaração", "R$ 0,40", "R$ 0,12"),
    ):
        inicio = produto.index(f"<strong>{categoria}</strong>")
        faixas = re.findall(r"R\$ \d,\d\d", produto[inicio : inicio + 2600])
        assert faixas[:8][0] == primeira
        assert faixas[:8][7] == ultima
        assert len(set(faixas[:8])) == 8


def test_catalogo_e_loja_nao_dao_gratuidade_ao_pgdasd() -> None:
    """A afirmação "gratuito a partir de janeiro de 2027" não tem fonte oficial baixada (nao_encontrado)."""
    for nome in ("doc-catalogo-de-servicos.html", "doc-faq.html", "doc-codigos-de-retorno.html"):
        texto = _texto((DIR / nome).read_bytes()).lower()
        assert "janeiro de 2027" not in texto
        assert "pgdas-d gratuito" not in texto
    loja = (DIR / "loja-serpro-produto-integracontador.json").read_text(encoding="utf-8").lower()
    assert "pgdasd - gerar das" in loja
    nao_encontrado = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))[
        "nao_encontrado"
    ]
    assert any(
        n.get("requisito") == "EMENDA-02" and "gratuito" in n["procurado"] for n in nao_encontrado
    )


def test_pgdasd_oficial_nao_expoe_ibs_nem_cbs_no_dominio_de_tributos() -> None:
    dominio = _texto(_paginas()["pt__solucoes__integra-sn__pgdasd__dados_de_dominio.html"])
    codigos = re.findall(r"\b(10\d\d)\s+(IRPJ|CSLL|COFINS|PIS|INSS/CPP|ICMS|IPI|ISS)\b", dominio)
    assert len(codigos) == 8
    assert not re.search(r"\b(?:IBS|CBS)\b", dominio)
    log = _texto(_paginas()["pt__solucoes__integra-sn__pgdasd__changelog.html"])
    assert "folhasSalario passa a ser obrigatório para PA posterior a 10/2026" in re.sub(
        r"\s+", " ", log
    )


def test_arquivo_tar_xz_abre_como_arquivo_regular() -> None:
    assert tarfile.is_tarfile(io.BytesIO(PAGINAS.read_bytes()))
