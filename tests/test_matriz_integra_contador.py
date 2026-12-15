"""Domínio "Integra Contador" da matriz (Emenda 02 §2): as células conferem com as fontes oficiais baixadas.

Nada aqui chama API: o teste lê os bytes versionados em `sources/oficiais/integra-contador-2026-12-13/`, confere o
hash do manifesto e cruza cada `idServico` da matriz com o catálogo e com as páginas de especificação. A leitura do
HTML usa a estrutura da página (linhas de tabela e nós de texto), não troca de tags por espaço.
"""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import cache
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
DIR = RAIZ / "sources" / "oficiais" / "integra-contador-2026-12-13"
CATALOGO = DIR / "doc-catalogo-de-servicos.html"
PAGINAS = DIR / "doc-integra-contador-paginas-20261213.tar.xz"
INDICE = DIR / "doc-integra-contador-indice-paginas.tsv"
LOJA = DIR / "loja-serpro-produto-integracontador.json"
ADR = RAIZ / "docs" / "adr" / "0018-conector-integra-contador.md"
_PADRAO_ID_SERVICO = re.compile(r"\b[A-Z][A-Z0-9]{3,}\d{2,3}\b")


@dataclass
class _Estrutura:
    """O que interessa de uma página HTML: nós de texto, tabelas (com o título `h3` anterior) e linhas."""

    textos: list[str] = field(default_factory=list)
    tabelas: list[tuple[str, list[list[str]]]] = field(default_factory=list)


class _Extrator(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.estrutura = _Estrutura()
        self._titulo = ""
        self._em_h3 = False
        self._tabela: list[list[str]] | None = None
        self._linha: list[str] | None = None
        self._celula: list[str] | None = None
        self._ignorar = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._ignorar += 1
        elif tag == "h3":
            self._em_h3, self._titulo = True, ""
        elif tag == "table":
            self._tabela = []
        elif tag == "tr" and self._tabela is not None:
            self._linha = []
        elif tag in ("td", "th") and self._linha is not None:
            self._celula = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._ignorar -= 1
        elif tag == "h3":
            self._em_h3 = False
        elif tag in ("td", "th") and self._linha is not None and self._celula is not None:
            self._linha.append(" ".join(self._celula))
            self._celula = None
        elif tag == "tr" and self._tabela is not None and self._linha is not None:
            self._tabela.append(self._linha)
            self._linha = None
        elif tag == "table" and self._tabela is not None:
            self.estrutura.tabelas.append((self._titulo.strip(), self._tabela))
            self._tabela = None

    def handle_data(self, data: str) -> None:
        texto = " ".join(data.split())
        if self._ignorar or not texto:
            return
        self.estrutura.textos.append(texto)
        if self._em_h3:
            self._titulo += texto
        if self._celula is not None:
            self._celula.append(texto)


def _estrutura(html: str) -> _Estrutura:
    extrator = _Extrator()
    extrator.feed(html)
    return extrator.estrutura


def _celulas() -> list[matriz.Celula]:
    return [c for c in matriz.CELULAS if c.documento == matriz.DOMINIO_INTEGRA_CONTADOR]


def _ids(celula: matriz.Celula) -> set[str]:
    """Os `idServico` de uma célula; célula de serviço sem id falha dizendo qual é."""
    assert celula.escopo.operacao.strip(), (
        f"célula sem operacao: {celula.capacidade} x {celula.escopo}"
    )
    ids = {i.strip() for i in celula.escopo.operacao.split(",")}
    assert "" not in ids, f"operacao com id vazio: {celula.capacidade} x {celula.escopo}"
    return ids


def _celulas_de_servico() -> list[matriz.Celula]:
    return [c for c in _celulas() if c.capacidade != "conector comum"]


@cache
def _paginas() -> dict[str, bytes]:
    with tarfile.open(PAGINAS, "r:xz") as arquivo:
        membros = {}
        for membro in arquivo.getmembers():
            extraido = arquivo.extractfile(membro)
            assert extraido is not None
            membros[membro.name] = extraido.read()
    return membros


@cache
def _linhas_do_catalogo() -> list[list[str]]:
    tabelas = _estrutura(CATALOGO.read_bytes().decode("utf-8")).tabelas
    linhas = [
        linha
        for _, tabela in tabelas
        for linha in tabela
        if linha and re.fullmatch(r"\d{3}", linha[0])
    ]
    # A extração tem de achar toda a lista: sequencial contínuo de 001 até a última linha.
    assert [int(linha[0]) for linha in linhas] == list(range(1, len(linhas) + 1))
    assert len(linhas) >= 119
    return linhas


@cache
def _ids_do_catalogo() -> frozenset[str]:
    ids = [linha[3] for linha in _linhas_do_catalogo()]
    assert all(_PADRAO_ID_SERVICO.fullmatch(i) for i in ids), ids
    return frozenset(ids)


@cache
def _ids_com_pagina_de_servico() -> frozenset[str]:
    achados: set[str] = set()
    for nome, pagina in _paginas().items():
        if "__servicos__" in nome and "__exemplos__" not in nome:
            for texto in _estrutura(pagina.decode("utf-8")).textos:
                achados.update(re.findall(r"idServico:\s*([A-Z0-9]+)", texto))
    return frozenset(achados)


@cache
def _manifesto() -> dict[str, dict[str, object]]:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    return {f["id"]: f for f in dados["fontes"]}


@cache
def _nao_encontrado() -> list[dict[str, object]]:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    return list(dados["nao_encontrado"])


def test_extracao_do_catalogo_acha_todos_os_servicos_da_pagina() -> None:
    """A extração por linha de tabela coincide com cada `<code>idServico</code>` do HTML bruto."""
    bruto = CATALOGO.read_bytes().decode("utf-8")
    por_regex = re.findall(r"<code>([A-Z][A-Z0-9]{3,}\d{2,3})</code>", bruto)
    assert len(por_regex) == len(set(por_regex)) == len(_linhas_do_catalogo())
    assert set(por_regex) == _ids_do_catalogo()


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
        "AUTENTICAPROCURADOR",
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


def test_nenhuma_celula_do_dominio_se_repete() -> None:
    chaves = Counter((c.capacidade, c.escopo) for c in _celulas())
    repetidas = {chave: n for chave, n in chaves.items() if n > 1}
    assert not repetidas, repetidas
    # O mesmo idServico também não pode aparecer em duas células da mesma capacidade.
    por_id = Counter((c.capacidade, i) for c in _celulas_de_servico() for i in _ids(c))
    assert not {chave: n for chave, n in por_id.items() if n > 1}


def test_pgdasd_tem_exatamente_leitura_guia_transmissao_e_apoio_nenhum() -> None:
    celulas = [c for c in _celulas() if c.escopo.identidade == "PGDASD"]
    assert sorted(c.capacidade for c in celulas) == ["geração de guia", "leitura", "transmissão"]
    for celula in celulas:
        # Lote de 2026-12-15: implementado e testado contra o simulador; a chamada real segue do dono.
        assert celula.dependencia is matriz.Dependencia.CONTRATO_SERPRO
        assert celula.implementacao is matriz.Implementacao.IMPLEMENTED
        assert celula.validacao is matriz.Validacao.TESTED_INTEGRATION
        assert celula.evidencia == "tests/test_integra_contador_rotas.py"
        assert "nenhuma chamada real foi feita" in celula.nota
    transmissao = next(c for c in celulas if c.capacidade == "transmissão")
    leitura = next(c for c in celulas if c.capacidade == "leitura")
    assert _ids(transmissao) == {"TRANSDECLARACAO11"}
    assert "autorização escrita do dono" in transmissao.nota
    assert "autorização escrita" not in leitura.nota


def test_servicos_sem_pagina_de_especificacao_ficam_fonte_oficial_indisponivel() -> None:
    indisponiveis = [
        c for c in _celulas() if c.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
    ]
    assert {(c.escopo.identidade, c.capacidade) for c in indisponiveis} == {
        ("DCTFWEB", "leitura"),
        ("DCTFWEB", "geração de guia"),
        ("CAIXAPOSTAL", "leitura"),
        ("PARC-PAEX e PARC-SIPADE", "leitura"),
        ("PARC-PAEX e PARC-SIPADE", "geração de guia"),
        ("SICALC", "leitura"),
        ("EVENTOSATUALIZACAO", "apoio"),
        ("PNRCONTADOR", "leitura"),
        ("PNRCONTADOR", "geração de guia"),
        ("PNRCONTADOR", "transmissão"),
        ("EPROCESSO", "leitura"),
    }
    assert all("pesquisa 2026-12-13" in c.nota for c in indisponiveis)
    # QTQMSG64, ANEXOSMSG65 e URLANEXOMSG66: a página existe, o catálogo oficial é que não os lista.
    caixa = next(c for c in indisponiveis if c.escopo.identidade == "CAIXAPOSTAL")
    assert _ids(caixa) == {"QTQMSG64", "ANEXOSMSG65", "URLANEXOMSG66"}
    assert "Catálogo de Serviços do Integra Contador" in caixa.nota
    # A célula pendente diz qual documento falta, e cada idServico dela está nesse documento.
    for celula in indisponiveis:
        faltante = celula.nota.split("documento que falta: ", 1)[1]
        assert "API Center" in faltante or "pt/solucoes/" in faltante, celula.escopo
    # Serviço com página publicada que ainda não tem código não fica pendente de fonte.
    for celula in _celulas_de_servico():
        if celula.dependencia is not matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL:
            assert "documento que falta" not in celula.nota


def test_ids_da_matriz_existem_no_catalogo_oficial_baixado() -> None:
    catalogo = _ids_do_catalogo()
    # Caixa Postal 64, 65 e 66 têm página de especificação mas ainda não constam do catálogo.
    fora_do_catalogo = {"QTQMSG64", "ANEXOSMSG65", "URLANEXOMSG66"}
    ids = {i for c in _celulas_de_servico() for i in _ids(c)}
    assert ids - catalogo == fora_do_catalogo
    assert fora_do_catalogo <= _ids_com_pagina_de_servico()


def test_servico_publicado_tem_pagina_e_o_indisponivel_nao_tem() -> None:
    com_pagina = _ids_com_pagina_de_servico()
    for celula in _celulas_de_servico():
        ids = _ids(celula)
        if celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL:
            if celula.escopo.identidade == "CAIXAPOSTAL":
                assert ids <= com_pagina  # a página existe; falta o catálogo oficial
                continue
            assert ids.isdisjoint(com_pagina), (celula.capacidade, celula.escopo)
        else:
            assert ids <= com_pagina, (celula.capacidade, celula.escopo, ids - com_pagina)


def test_todo_servico_que_o_adr_usa_tem_celula() -> None:
    """O ADR cita `idServico` de apoio e de preflight (Autentica Procurador, Procurações, indicador): cada um precisa de célula."""
    texto = ADR.read_text(encoding="utf-8")
    citados = set(_PADRAO_ID_SERVICO.findall(texto)) & (
        _ids_do_catalogo() | _ids_com_pagina_de_servico()
    )
    assert {"ENVIOXMLASSINADO81", "OBTERPROCURACAO41", "INNOVAMSG63"} <= citados
    com_celula = {i for c in _celulas_de_servico() for i in _ids(c)}
    assert citados - com_celula == set()
    autentica = next(c for c in _celulas() if c.escopo.identidade == "AUTENTICAPROCURADOR")
    assert autentica.capacidade == "apoio"
    assert autentica.dependencia is matriz.Dependencia.CONTRATO_SERPRO


def test_apoio_e_monitorar_do_catalogo_tem_celula_quando_o_sistema_esta_no_dominio() -> None:
    """Todo serviço Apoiar ou Monitorar dos sistemas do domínio (exceto o descontinuado) tem célula de apoio."""
    sistemas = {c.escopo.identidade for c in _celulas_de_servico()}
    esperado = {
        linha[3]
        for linha in _linhas_do_catalogo()
        if linha[2] in sistemas
        and linha[5] in ("Apoiar", "Monitorar")
        and "Descontinuado" not in linha[4]
    }
    com_apoio = {i for c in _celulas_de_servico() if c.capacidade == "apoio" for i in _ids(c)}
    assert esperado == com_apoio


def test_validar_detecta_celula_do_dominio_ausente(monkeypatch: pytest.MonkeyPatch) -> None:
    removida = matriz._CELULA_CONECTOR_INTEGRA
    monkeypatch.setattr(matriz, "CELULAS", tuple(c for c in matriz.CELULAS if c is not removida))
    assert any("célula Integra Contador ausente" in erro for erro in matriz.validar())


@pytest.mark.parametrize(
    ("mudanca", "trecho"),
    [
        ({"dependencia": matriz.Dependencia.NONE}, "dependência deve ser CONTRATO_SERPRO"),
        (
            {"dependencia": matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL},
            "implementado sem chamada real segue com CONTRATO_SERPRO",
        ),
        ({"validacao": matriz.Validacao.HOMOLOGATED}, "só vale NOT_STARTED/NONE"),
        ({"validacao": matriz.Validacao.TESTED_LOCAL}, "só vale NOT_STARTED/NONE"),
        ({"evidencia": ""}, "TESTED_INTEGRATION sem arquivo de evidência"),
        ({"evidencia": "tests/inexistente.py"}, "TESTED_INTEGRATION sem arquivo de evidência"),
        (
            {"implementacao": matriz.Implementacao.NOT_STARTED},
            "só vale NOT_STARTED/NONE ou IMPLEMENTED/TESTED_INTEGRATION",
        ),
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


def test_celula_de_servico_sem_operacao_falha_dizendo_qual_e() -> None:
    vazia = replace(_celulas_de_servico()[0], escopo=matriz.Escopo(identidade="PGDASD"))
    with pytest.raises(AssertionError, match=r"célula sem operacao: leitura"):
        _ids(vazia)
    com_vazio = replace(
        _celulas_de_servico()[0], escopo=matriz.Escopo(identidade="PGDASD", operacao="A1, ,B2")
    )
    with pytest.raises(AssertionError, match="operacao com id vazio"):
        _ids(com_vazio)


def test_simples_x_cbs_e_ibs_reavaliadas_com_dependencia_e_nota() -> None:
    celulas = [
        c
        for c in matriz.CELULAS
        if c.escopo.regime == "Simples Nacional" and c.escopo.tributo in ("CBS", "IBS")
    ]
    assert {c.escopo.tributo for c in celulas} == {"CBS", "IBS"}
    for celula in celulas:
        # O estado e a evidência são os do motor tributário (prévia com a partilha da LC 214); aqui entra a nota da API.
        assert celula.implementacao is matriz.Implementacao.IMPLEMENTED
        assert celula.evidencia == "tests/test_simples_lc214.py"
        assert celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
        assert "reavaliada em 2026-12-13" in celula.nota
        assert "PGDAS de 2027" in celula.nota
        assert "domínio de tributos não tem IBS nem CBS" in celula.nota
        assert "FONTE_OFICIAL_INDISPONIVEL" in celula.nota
        # A nota do motor tributário vem na frente.
        assert celula.nota.startswith("POST /v1/tributario/simples/previa")
    assert matriz.validar() == []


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
    texto = (DIR / "api-integra-contador-sp.yaml").read_text(encoding="utf-8")
    especificacao = yaml.safe_load(texto)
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
    assert "integra-contador-trial" not in texto


@cache
def _strings_da_loja() -> tuple[str, ...]:
    achados: list[str] = []

    def percorrer(valor: object) -> None:
        if isinstance(valor, dict):
            for item in valor.values():
                percorrer(item)
        elif isinstance(valor, list):
            for item in valor:
                percorrer(item)
        elif isinstance(valor, str):
            achados.append(valor)

    percorrer(json.loads(LOJA.read_bytes().decode("utf-8")))
    return tuple(achados)


def _tabelas_de_preco() -> dict[str, list[list[str]]]:
    """Acha a tabela de preços pela estrutura: cada `h3` de categoria seguido da sua `table` de faixas."""
    achados = [s for s in _strings_da_loja() if "Tabela de preços" in s]
    assert achados, "tabela de preços não está no JSON da Loja"
    categorias: dict[str, list[list[str]]] = {}
    for html in achados:
        for titulo, linhas in _estrutura(html).tabelas:
            if titulo in ("Consulta", "Emissão", "Declaração"):
                categorias[titulo] = linhas
    return categorias


def test_tabela_de_precos_oficial_tem_tres_categorias_de_oito_faixas() -> None:
    categorias = _tabelas_de_preco()
    assert set(categorias) == {"Consulta", "Emissão", "Declaração"}
    esperado = {
        "Consulta": ("R$ 0,24", "R$ 0,06"),
        "Emissão": ("R$ 0,32", "R$ 0,08"),
        "Declaração": ("R$ 0,40", "R$ 0,12"),
    }
    for categoria, linhas in categorias.items():
        assert linhas[0] == ["Faixa", "Consumo", "Preço"]
        faixas = linhas[1:]
        assert [f[0] for f in faixas] == [str(n) for n in range(1, 9)]
        precos = [f[2] for f in faixas]
        assert all(re.fullmatch(r"R\$ \d,\d\d", p) for p in precos)
        assert (precos[0], precos[-1]) == esperado[categoria]
        valores = [float(p[3:].replace(",", ".")) for p in precos]
        assert valores == sorted(valores, reverse=True)
        assert len(set(precos)) == 8
        assert faixas[-1][1].startswith("Acima de")
    assert "Você paga apenas pelo que consumir" in LOJA.read_bytes().decode("utf-8")


def _frases(texto: str) -> list[str]:
    return [f.strip() for f in re.split(r"(?<=[.!?])\s+|\n", texto) if f.strip()]


def test_nenhuma_pagina_oficial_dá_gratuidade_ao_pgdasd_em_2027() -> None:
    """ "Gratuito a partir de janeiro de 2027" não tem fonte oficial baixada (`nao_encontrado`).

    Vale para as 315 páginas e para o JSON da Loja: nenhuma frase junta gratuidade com PGDAS-D ou com 2027.
    """
    nos: list[str] = []
    for pagina in _paginas().values():
        nos.extend(_estrutura(pagina.decode("utf-8")).textos)
    for texto in _strings_da_loja():
        nos.extend(_estrutura(texto).textos)
    verificadas = 0
    for no in nos:
        for frase in _frases(no):
            minuscula = frase.lower()
            if "gratuit" in minuscula or "sem custo" in minuscula or "sem cobran" in minuscula:
                verificadas += 1
                assert "pgdas" not in minuscula, frase
                assert "janeiro de 2027" not in minuscula, frase
    assert (
        verificadas > 0
    )  # a varredura enxerga as frases de gratuidade que existem (FAQ, MIT, Datavalid)
    # A Loja lista o PGDAS-D nas categorias cobradas.
    assert "PGDASD - Gerar DAS" in LOJA.read_bytes().decode("utf-8")
    assert any(
        n.get("requisito") == "EMENDA-02" and "gratuito" in str(n["procurado"])
        for n in _nao_encontrado()
    )


def test_pgdasd_oficial_nao_expoe_ibs_nem_cbs_no_dominio_de_tributos() -> None:
    dominio = _estrutura(
        _paginas()["pt__solucoes__integra-sn__pgdasd__dados_de_dominio.html"].decode("utf-8")
    )
    tributos = next(
        tabela
        for _, tabela in dominio.tabelas
        if tabela and tabela[0][:2] == ["Código", "Descrição"]
    )
    assert {linha[1] for linha in tributos[1:]} == {
        "IRPJ",
        "CSLL",
        "COFINS",
        "PIS",
        "INSS/CPP",
        "ICMS",
        "IPI",
        "ISS",
    }
    log = " ".join(
        _estrutura(
            _paginas()["pt__solucoes__integra-sn__pgdasd__changelog.html"].decode("utf-8")
        ).textos
    )
    assert "folhasSalario passa a ser obrigatório para PA posterior a 10/2026" in log


def _linhas_da_tabela_de_erros_do_adr() -> list[list[str]]:
    texto = ADR.read_text(encoding="utf-8")
    secao = texto.split("### 4. Erros no catálogo do motor", 1)[1].split("### 5.", 1)[0]
    linhas = [
        [c.strip() for c in linha.strip().strip("|").split("|")]
        for linha in secao.splitlines()
        if linha.startswith("|") and not linha.startswith("|---")
    ]
    assert linhas[0][0] == "Situação oficial"
    return linhas[1:]


def test_adr_so_repete_sozinha_a_leitura_e_trata_falha_de_transmissao_como_indeterminada() -> None:
    """Falha depois do envio em `/Declarar` ou `/Emitir` é resultado indeterminado, nunca retentável às cegas."""
    linhas = _linhas_da_tabela_de_erros_do_adr()
    for situacao, codigo, retentavel in linhas:
        if "/Declarar" in situacao or "/Emitir" in situacao:
            assert codigo == "`INTEGRA_CONTADOR_RESULTADO_INDETERMINADO`", situacao
            assert retentavel.startswith("não"), situacao
        if re.search(r"\b(429|500|503|504)\b", situacao) and "/Consultar" in situacao:
            assert codigo == "`INTEGRA_CONTADOR_INACESSIVEL`"
            assert retentavel.startswith("sim")
    # Nenhuma linha com 429, 500, 503 ou 504 fica sem dizer a que caminho se refere.
    for situacao, _, _ in linhas:
        if re.search(r"\b(429|500|503|504)\b", situacao):
            assert "/Consultar" in situacao or "/Declarar" in situacao, situacao
    cobertas = " ".join(s for s, _, _ in linhas)
    for codigo_http in ("429", "500", "503", "504"):
        assert codigo_http in cobertas
    adr = " ".join(ADR.read_text(encoding="utf-8").split())
    assert "Nunca reenvia às cegas" in adr
    assert "mesma que o motor aplica à SEFAZ" in adr


def test_servico_sem_codigo_continua_not_started_e_so_o_implementado_aparece() -> None:
    implementadas = {
        (c.escopo.identidade, c.capacidade)
        for c in _celulas_de_servico()
        if c.implementacao is matriz.Implementacao.IMPLEMENTED
    }
    assert implementadas == {
        ("PGDASD", "leitura"),
        ("PGDASD", "geração de guia"),
        ("PGDASD", "transmissão"),
        ("REGIMEAPURACAO", "leitura"),
        ("REGIMEAPURACAO", "transmissão"),
        ("DEFIS", "leitura"),
        ("DEFIS", "transmissão"),
        ("PROCURACOES", "leitura"),
        ("AUTENTICAPROCURADOR", "apoio"),
        ("PGMEI", "leitura"),
        ("PGMEI", "geração de guia"),
        ("CCMEI", "leitura"),
        ("CCMEI", "geração de guia"),
        ("DASNSIMEI", "leitura"),
        ("DASNSIMEI", "geração de guia"),
        ("DASNSIMEI", "transmissão"),
        ("PAGTOWEB", "leitura"),
        ("PAGTOWEB", "geração de guia"),
        ("SICALC", "geração de guia"),
        ("SICALC", "apoio"),
        ("SITFIS", "apoio"),
        ("SITFIS", "geração de guia"),
        ("CAIXAPOSTAL", "leitura"),
        ("CAIXAPOSTAL", "apoio"),
        ("DTE", "leitura"),
        ("DCTFWEB", "leitura"),
        ("DCTFWEB", "geração de guia"),
        ("DCTFWEB", "transmissão"),
        ("MIT", "leitura"),
        ("MIT", "apoio"),
        ("MIT", "transmissão"),
    } | {
        (sistema, capacidade)
        for sistema in (
            "PARCSN",
            "PARCSN-ESP",
            "PERTSN",
            "RELPSN",
            "PARCMEI",
            "PARCMEI-ESP",
            "PERTMEI",
            "RELPMEI",
        )
        for capacidade in ("leitura", "geração de guia")
    }
    for celula in _celulas_de_servico():
        if (celula.escopo.identidade, celula.capacidade) not in implementadas:
            assert celula.implementacao is matriz.Implementacao.NOT_STARTED
            assert "nenhuma chamada foi feita" in celula.nota
    conector = matriz._CELULA_CONECTOR_INTEGRA
    assert conector.implementacao is matriz.Implementacao.IMPLEMENTED
    assert (RAIZ / conector.evidencia).is_file()
    assert "OBTERPROCURACAO41" in conector.nota and "X-Request-Tag" in conector.nota
    assert "D37" in conector.nota and "enviando" in conector.nota


def test_ids_do_conector_sao_os_das_celulas_implementadas() -> None:
    """A matriz não declara implementado um idServico que o conector não tem (e vice-versa)."""
    from app.integra_contador import catalogo

    ids = {
        i
        for c in _celulas_de_servico()
        if c.implementacao is matriz.Implementacao.IMPLEMENTED
        for i in _ids(c)
    }
    assert ids == {s.id_servico for s in catalogo.SERVICOS} - catalogo.FORA_DO_CATALOGO
