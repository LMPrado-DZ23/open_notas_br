"""Extrai a "Relação de Serviços Web" da NF-e 4.00 (Portal Nacional e Portal SVRS) para dado estruturado.

Fontes (bytes versionados em `sources/oficiais/webservices-nfe-2026-12-15/`, sha256 em `ORIGEM.md` e em
`sources/manifest.yaml`, conferido antes de ler). Nenhum endereço foi chamado: só as páginas salvas são lidas.

- **Portal Nacional, produção e homologação** (`webServices.aspx`): lista de UF por autorizador, UF por SVC e uma
  tabela por autorizador (AM, BA, GO, MG, MS, MT, PE, PR, RS, SP, SVAN, SVRS, SVC-AN, SVC-RS e AN), cada uma
  com `caption` "<nome> - (<sigla>)" e linhas de três células (serviço, versão, URL);
- **Portal SVRS** (`/Nfe/Servicos`): as mesmas tabelas, sem SVC e AN, uma por autorizador e ambiente. Serve de
  segunda fonte: o que as duas páginas dizem do mesmo serviço tem de coincidir;
- **Portal SVRS da NFC-e** (`/Nfce/Servicos`): tabelas de AM, GO, MS, MT, PR, RS, SP e SVRS (modelo 65). Não publica
  a relação UF -> autorizador.

Gera, sempre os mesmos bytes para a mesma entrada:

- `data/nfe_servicos_oficial.json`: autorizador, ambiente, modelo, serviço, versão e URL; a relação UF -> autorizador
  (e as UF de cada SVC, por ambiente) que a página publica; a conferência contra a página da SVRS; as anomalias;
- `data/endpoints_nfe_oficial.json`: linhas do catálogo `webservices_sefaz` (formato de `app.catalogo`) da NF-e
  (modelo 55) para as 27 UF e da NFC-e (modelo 65) para as 7 UF com tabela própria na página dela, com os seis
  serviços que o enum conhece. O Ambiente Nacional (`uf = AN`) não é UF e
  continua em `data/endpoints_an.json`; o teste de integração confere que os dois arquivos dizem o mesmo.

Regras, todas explícitas e testadas:

1. **Formato estrito.** Tabelas e listas de UF são lidas pela estrutura da página (`caption`, `id` dos `span`).
   Linha de tabela com número de células errado, serviço fora da lista fechada, versão diferente da esperada,
   URL que não seja https, autorizador repetido ou fora do conjunto conhecido abortam com `ErroExtracao`.
2. **O autorizador vem da seção da página, nunca do host.** UF -> autorizador: as UF listadas para SVAN e SVRS;
   as demais, a UF que tem tabela própria. Cada uma das 27 UF tem de ter exatamente um autorizador.
3. **O caminho da URL tem de combinar com o serviço do rótulo** (ex.: `RecepcaoEvento` aponta para um caminho que
   contém `recepcaoevento`). Rótulo trocado de lugar aborta: é endereço de outro serviço.
4. **`?wsdl` não é endpoint.** O Portal Nacional publica várias URL (GO, MT, PR e parte de PE) com `?wsdl`; a
   página da SVRS as publica sem e diz como obter o WSDL ("URL do serviço concatenada com ?wsdl"). O sufixo é
   removido, e cada remoção fica em `anomalias`. Qualquer outro `?`/`#` aborta. É a mesma regra de
   `scripts.converter_acbr_nfe.limpar`.
5. **Produção e homologação nunca se misturam**: cada ambiente sai da sua página, e a relação de UF por
   autorizador tem de ser a mesma nas duas (a de SVC pode diferir, e fica por ambiente).
6. **O que a fonte não cobre não é presumido.** A página da NFC-e não diz quais UF a SVRS atende, e a relação da NF-e
   não vale para o modelo 65: só AM, GO, MS, MT, PR, RS e SP (tabela própria) têm linha oficial de NFC-e. As outras 20
   UF ficam em `nfce.ufs_sem_fonte_oficial`, com a fonte que falta, e seguem com a linha de terceiro, se houver.

Uso::

    python -m scripts.extrair_webservices_nfe --apply   # grava os dois JSON
    python -m scripts.extrair_webservices_nfe --check   # sai 1 se algum JSON divergir
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import html

from scripts.extrair_servicos_svrs import (
    UFS,
    ErroExtracao,
    conferir_ou_gravar,
    ler_origem,
    serializar,
)

RAIZ = Path(__file__).resolve().parent.parent
PASTA = "sources/oficiais/webservices-nfe-2026-12-15"
DESTINO_SERVICOS = RAIZ / "data" / "nfe_servicos_oficial.json"
DESTINO_ENDPOINTS = RAIZ / "data" / "endpoints_nfe_oficial.json"
MODELO = "55"
DATA_ACESSO = "2026-12-15"

PRODUCAO, HOMOLOGACAO = "1", "2"
AMBIENTES = (PRODUCAO, HOMOLOGACAO)
NOME_AMBIENTE = {"Produção": PRODUCAO, "Homologação": HOMOLOGACAO}

SVAN, SVRS, SVC_AN, SVC_RS, AN = "SVAN", "SVRS", "SVC-AN", "SVC-RS", "AN"
AUTORIZADORES_VIRTUAIS = frozenset({SVAN, SVRS, SVC_AN, SVC_RS, AN})
CONTINGENCIAS = (SVC_AN, SVC_RS)


@dataclass(frozen=True, slots=True)
class Fonte:
    chave: str
    arquivo: str
    sha256: str
    url_pagina: str

    @property
    def origem(self) -> Path:
        return RAIZ / PASTA / self.arquivo

    def descricao(self) -> dict[str, str]:
        return {
            "url": self.url_pagina,
            "arquivo": f"{PASTA}/{self.arquivo}",
            "sha256": self.sha256,
            "data_acesso": DATA_ACESSO,
        }


PORTAL_PRODUCAO = Fonte(
    "portal_producao",
    "portal-nacional-producao.html",
    "22401dd2e7e6fe4dfa71e596d55e016908c941e9b3422b9909f56adfd4c9e6bf",
    "https://www.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC/YVNWZfo=",
)
PORTAL_HOMOLOGACAO = Fonte(
    "portal_homologacao",
    "portal-nacional-homologacao.html",
    "27159aa6aaefac6f74f00924da99c420d47244d5cebfb1db73463d88843a28f2",
    "https://hom.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC/YVNWZfo=",
)
PORTAL_SVRS = Fonte(
    "svrs",
    "svrs-servicos.html",
    "572c7e1cfb20f1c15c5531831e5c0acb907aa3efc2c8ce22867499140e1e9cc1",
    "https://dfe-portal.svrs.rs.gov.br/Nfe/Servicos",
)
PORTAL_SVRS_NFCE = Fonte(
    "svrs_nfce",
    "svrs-nfce-servicos.html",
    "eb3357174cb9ccecda6ad2d9034c9b6ef1c96b3407be4a66591efbca06d63f3d",
    "https://dfe-portal.svrs.rs.gov.br/Nfce/Servicos",
)
PORTAL_DO_AMBIENTE = {PRODUCAO: PORTAL_PRODUCAO, HOMOLOGACAO: PORTAL_HOMOLOGACAO}

#: Serviço da página -> versão esperada. Lista fechada: rótulo novo ou versão nova aborta, para alguém olhar.
VERSOES = {
    "NfeInutilizacao": "4.00",
    "NfeConsultaProtocolo": "4.00",
    "NfeStatusServico": "4.00",
    "NfeConsultaCadastro": "4.00",
    "RecepcaoEvento": "4.00",
    "NFeAutorizacao": "4.00",
    "NFeRetAutorizacao": "4.00",
    "NFeDistribuicaoDFe": "1.00",
}
#: Serviço da página -> `ServicoSefaz`. `NfeConsultaCadastro` não existe no enum (o projeto não o consome) e a
#: distribuição DF-e só existe no AN: nenhum dos dois vira linha por UF.
CATALOGO = {
    "NfeInutilizacao": "NFeInutilizacao",
    "NfeConsultaProtocolo": "NFeConsultaProtocolo",
    "NfeStatusServico": "NFeStatusServico",
    "RecepcaoEvento": "NFeRecepcaoEvento",
    "NFeAutorizacao": "NFeAutorizacao",
    "NFeRetAutorizacao": "NFeRetAutorizacao",
}
#: Serviço da página -> `ServicoSefaz` na SVC (MOC 7.0 Anexo III §2.1.3.4): autorização (a), consulta da situação (f),
#: cancelamento (c) e status (g). Retorno de recibo (b) não entra: a emissão é síncrona. CC-e (d) e inutilização (e)
#: a SVC não atende, e a página da SVC-RS nem traz a inutilização.
CATALOGO_SVC = {
    "NFeAutorizacao": "NFeAutorizacaoSVC",
    "NfeConsultaProtocolo": "NFeConsultaProtocoloSVC",
    "RecepcaoEvento": "NFeRecepcaoEventoSVC",
    "NfeStatusServico": "NFeStatusServicoSVC",
}
SO_NO_AN = "NFeDistribuicaoDFe"
#: Rótulo da página da NF-e -> ele mesmo (a página da NF-e é a referência de versão e de caminho).
CANONICO_NFE = {rotulo: rotulo for rotulo in VERSOES}
#: Rótulo da página da NFC-e -> rótulo canônico (a página da NFC-e grafa `NFe...` onde a da NF-e grafa `Nfe...`).
CANONICO_NFCE = {
    "NFeAutorizacao": "NFeAutorizacao",
    "NFeRetAutorizacao": "NFeRetAutorizacao",
    "NFeInutilizacao": "NfeInutilizacao",
    "NFeConsultaProtocolo": "NfeConsultaProtocolo",
    "NFeStatusServico": "NfeStatusServico",
    "NFeConsultaCadastro": "NfeConsultaCadastro",
    "RecepcaoEvento": "RecepcaoEvento",
}
CATALOGO_NFCE = {
    rotulo: CATALOGO[canonico] for rotulo, canonico in CANONICO_NFCE.items() if canonico in CATALOGO
}
MODELO_NFCE = "65"
#: A página da NFC-e traz tabela própria só para estes autorizadores. Não traz UF -> autorizador (nem para a SVRS).
AUTORIZADORES_NFCE = frozenset({"AM", "GO", "MS", "MT", "PR", "RS", "SP", "SVRS"})
#: A página da SVRS não traz a consulta cadastro de todos os autorizadores; qualquer outra diferença aborta.
SO_NO_PORTAL_NACIONAL_PERMITIDO = frozenset({"NfeConsultaCadastro"})

#: Último segmento do caminho da URL (minúsculo, sem `.asmx`/`4`): tem de conter o primeiro e não o segundo.
CAMINHO_DO_SERVICO: dict[str, tuple[str, str | None]] = {
    "NfeInutilizacao": ("inutilizacao", None),
    "NfeConsultaProtocolo": ("consulta", "cadastro"),
    "NfeStatusServico": ("statusservico", None),
    "NfeConsultaCadastro": ("cadconsultacadastro", None),
    "RecepcaoEvento": ("recepcaoevento", None),
    "NFeAutorizacao": ("autorizacao", "ret"),
    "NFeRetAutorizacao": ("retautorizacao", None),
    "NFeDistribuicaoDFe": ("distribuicaodfe", None),
}

SPAN_UFS = {
    "svan": "ctl00_ContentPlaceHolder1_lblUsuariosSVAN",
    "svrs_consulta_cadastro": "ctl00_ContentPlaceHolder1_lblUsuarioSVRS_ConsCad",
    "svrs": "ctl00_ContentPlaceHolder1_lblUsuarioSVRS_DemServ",
    SVC_AN: "ctl00_ContentPlaceHolder1_lblUsuariosSVCAN",
    SVC_RS: "ctl00_ContentPlaceHolder1_lblUsuariosSVCRS",
}

RE_CAPTION_PORTAL = re.compile(r"^(?P<nome>.+) - \((?P<sigla>[A-Z]{2}|SVAN|SVRS|SVC-AN|SVC-RS)\)$")
RE_CAPTION_SVRS = re.compile(
    r"^SEFAZ (?P<nome>.+) \((?P<sigla>[A-Z]{2,4})\) - (?P<amb>Produção|Homologação)$"
)
RE_URL = re.compile(r"^https://[^\s?#]+(\?wsdl)?$", re.IGNORECASE)
RE_WSDL = re.compile(r"\?wsdl$", re.IGNORECASE)
VOLTAR = "Voltar ao topo da página"

REGRAS = {
    "autorizador": (
        "o autorizador de cada URL é a seção (tabela) da página em que ela está; a UF -> autorizador é a das "
        "listas da página (SVAN, SVRS) e, para as demais, a UF que tem tabela própria"
    ),
    "wsdl": (
        "`?wsdl` no fim da URL publicada é removido (a SVRS publica sem e diz que o WSDL é a URL do serviço "
        "concatenada com ?wsdl); cada remoção vai para `anomalias`"
    ),
    "ambiente": "produção e homologação saem de páginas diferentes e nunca se misturam",
}
FONTE_QUE_FALTA_NFCE = (
    "relação UF -> autorizador da NFC-e (Portal da NFC-e / ENCAT): a página da SVRS da NFC-e traz só as tabelas "
    "de AM, GO, MS, MT, PR, RS, SP e SVRS e não diz quais UF a SVRS atende; a relação da NF-e não vale para o "
    "modelo 65 (BA, MA, MG e PE, por exemplo, têm autorizador próprio na NF-e e não aparecem na página da NFC-e)"
)


# --- leitura -------------------------------------------------------------------------------------------------


def _texto(elemento: Any) -> str:
    return " ".join(" ".join(elemento.itertext()).split())


def _documento(dados: bytes) -> Any:
    return html.fromstring(dados.decode("utf-8"))


def _siglas(texto: str, onde: str) -> list[str]:
    siglas = [parte.strip() for parte in texto.split(",")]
    if not siglas or any(sigla not in UFS for sigla in siglas) or len(set(siglas)) != len(siglas):
        raise ErroExtracao(f"{onde}: lista de UF inválida: {texto!r}")
    return siglas


def _listas_de_uf(documento: Any, ambiente: str) -> dict[str, list[str]]:
    listas: dict[str, list[str]] = {}
    for nome, identificador in SPAN_UFS.items():
        spans = documento.xpath(f"//span[@id='{identificador}']")
        if len(spans) != 1:
            raise ErroExtracao(f"ambiente {ambiente}: lista de UF {nome} ausente ou repetida")
        listas[nome] = _siglas(_texto(spans[0]), f"ambiente {ambiente}, lista {nome}")
    return listas


def normalizar_url(url: str, onde: str) -> tuple[str, bool]:
    """URL do endpoint (sem `?wsdl`) e se o sufixo foi removido. Só https; outro `?`/`#` aborta."""
    if not RE_URL.match(url):
        raise ErroExtracao(f"{onde}: URL inválida ou fora de https: {url!r}")
    sem = RE_WSDL.sub("", url)
    return sem, sem != url


def _caminho_confere(rotulo: str, url: str) -> bool:
    segmento = url.rstrip("/").rsplit("/", 1)[-1].lower()
    if segmento.endswith(".asmx"):
        segmento = segmento[: -len(".asmx")]
    exigido, proibido = CAMINHO_DO_SERVICO[rotulo]
    return exigido in segmento and (proibido is None or proibido not in segmento)


def _linha_de_servico(
    onde: str, rotulo: str, versao: str, url: str, canonico: dict[str, str] = CANONICO_NFE
) -> dict[str, Any]:
    if rotulo not in canonico:
        raise ErroExtracao(f"{onde}: serviço desconhecido {rotulo!r}")
    if versao != VERSOES[canonico[rotulo]]:
        raise ErroExtracao(
            f"{onde}: versão {versao!r} em {rotulo}, esperado {VERSOES[canonico[rotulo]]}"
        )
    endpoint, com_wsdl = normalizar_url(url, f"{onde}, {rotulo}")
    if not _caminho_confere(canonico[rotulo], endpoint):
        raise ErroExtracao(f"{onde}: o caminho da URL de {rotulo} é de outro serviço: {endpoint}")
    return {"versao": versao, "url": endpoint, "com_wsdl": com_wsdl}


def _tabelas_do_portal(documento: Any, ambiente: str) -> dict[str, dict[str, Any]]:
    """Sigla do autorizador -> {nome, servicos: {rótulo: {versao, url, com_wsdl}}}, pela seção da página."""
    tabelas = documento.xpath(
        "//table[contains(concat(' ', @class, ' '), ' tabelaListagemDados ')]"
    )
    if not tabelas:
        raise ErroExtracao(f"ambiente {ambiente}: nenhuma tabela de serviços no portal nacional")
    achadas: dict[str, dict[str, Any]] = {}
    for tabela in tabelas:
        captions = tabela.xpath("./caption")
        if len(captions) != 1:
            raise ErroExtracao(f"ambiente {ambiente}: tabela sem caption única")
        caption = _texto(captions[0])
        achado = RE_CAPTION_PORTAL.match(caption)
        if achado is None:
            raise ErroExtracao(f"ambiente {ambiente}: caption fora do formato: {caption!r}")
        sigla = achado["sigla"]
        if sigla not in UFS and sigla not in AUTORIZADORES_VIRTUAIS:
            raise ErroExtracao(f"ambiente {ambiente}: sigla desconhecida: {caption!r}")
        if sigla in achadas:
            raise ErroExtracao(f"ambiente {ambiente}: autorizador {sigla} repetido")
        onde = f"{caption} (ambiente {ambiente})"
        servicos: dict[str, dict[str, Any]] = {}
        for linha in tabela.xpath(".//tr"):
            if linha.xpath("./th"):
                continue
            celulas = [_texto(celula) for celula in linha.xpath("./td")]
            if len(celulas) != 3:
                raise ErroExtracao(f"{onde}: linha com {len(celulas)} célula(s), esperado 3")
            rotulo, versao, url = celulas
            if rotulo in servicos:
                raise ErroExtracao(f"{onde}: serviço {rotulo} repetido")
            servicos[rotulo] = _linha_de_servico(onde, rotulo, versao, url)
        if (SO_NO_AN in servicos) != (sigla == AN):
            raise ErroExtracao(f"{onde}: {SO_NO_AN} só existe no Ambiente Nacional")
        achadas[sigla] = {"nome": achado["nome"], "servicos": servicos}
    return achadas


def _ler_portal(dados: bytes, ambiente: str) -> dict[str, Any]:
    documento = _documento(dados)
    return {
        "listas": _listas_de_uf(documento, ambiente),
        "tabelas": _tabelas_do_portal(documento, ambiente),
    }


def _tabelas_da_svrs(
    dados: bytes, canonico: dict[str, str] = CANONICO_NFE, pagina: str = "página da SVRS"
) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """(sigla, ambiente) -> serviços, da página da SVRS (tabelas do corpo do artigo)."""
    tabelas = _documento(dados).xpath("//div[contains(@class, 'artigo__texto')]//table")
    achadas: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for tabela in tabelas:
        captions = tabela.xpath("./caption")
        if len(captions) != 1:
            raise ErroExtracao(f"{pagina}: tabela sem caption única")
        caption = _texto(captions[0])
        achado = RE_CAPTION_SVRS.match(caption)
        if achado is None:
            # A página tem uma tabela de estatística ("UFs que mais autorizaram DFes"): só as de serviço contam.
            continue
        chave = (achado["sigla"], NOME_AMBIENTE[achado["amb"]])
        if chave in achadas:
            raise ErroExtracao(f"{pagina}: {caption!r} repetido")
        servicos: dict[str, dict[str, Any]] = {}
        for linha in tabela.xpath(".//tr"):
            if linha.xpath("./th"):
                continue
            celulas = [_texto(celula) for celula in linha.xpath("./td")]
            if celulas == [VOLTAR]:
                continue
            if len(celulas) != 4 or celulas[0]:
                raise ErroExtracao(f"{pagina}, {caption}: linha fora do formato: {celulas!r}")
            _, rotulo, versao, url = celulas
            if rotulo in servicos:
                raise ErroExtracao(f"{pagina}, {caption}: serviço {rotulo} repetido")
            servicos[rotulo] = _linha_de_servico(
                f"{pagina}, {caption}", rotulo, versao, url, canonico
            )
        achadas[chave] = servicos
    if not achadas:
        raise ErroExtracao(f"{pagina}: nenhuma tabela de serviços")
    return achadas


def _ler_nfce(dados: bytes) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """Tabelas da página da SVRS da NFC-e: exatamente os autorizadores esperados, nos dois ambientes."""
    tabelas = _tabelas_da_svrs(dados, CANONICO_NFCE, "página da NFC-e")
    esperados = {(sigla, ambiente) for sigla in AUTORIZADORES_NFCE for ambiente in AMBIENTES}
    if set(tabelas) != esperados:
        raise ErroExtracao("página da NFC-e: autorizadores diferentes dos esperados")
    for (sigla, ambiente), servicos in tabelas.items():
        faltam = sorted(set(CATALOGO_NFCE) - set(servicos))
        if faltam:
            raise ErroExtracao(f"página da NFC-e: {sigla}/{ambiente} sem {faltam}")
    return tabelas


# --- relações e conferências ---------------------------------------------------------------------------------


def _uf_autorizador(portal: dict[str, Any], ambiente: str) -> dict[str, str]:
    """UF -> autorizador: listas SVAN/SVRS da página e, no resto, a UF que tem tabela própria."""
    donos: dict[str, list[str]] = {uf: [] for uf in sorted(UFS)}
    for uf in portal["listas"]["svan"]:
        donos[uf].append(SVAN)
    for uf in portal["listas"]["svrs"]:
        donos[uf].append(SVRS)
    for sigla in portal["tabelas"]:
        if sigla in UFS:
            donos[sigla].append(sigla)
    for uf, quem in donos.items():
        if len(quem) != 1:
            raise ErroExtracao(
                f"ambiente {ambiente}: UF {uf} com {len(quem)} autorizador(es): {quem}"
            )
    if not set(portal["listas"]["svrs_consulta_cadastro"]) <= set(portal["listas"]["svrs"]):
        raise ErroExtracao(f"ambiente {ambiente}: consulta cadastro na SVRS fora da lista da SVRS")
    return {uf: quem[0] for uf, quem in donos.items()}


def _contingencia(portal: dict[str, Any], ambiente: str) -> dict[str, list[str]]:
    """UF de cada SVC. As duas listas particionam as 27 UF; a sigla da SVC tem de ter tabela na página."""
    svc = {sigla: sorted(portal["listas"][sigla]) for sigla in CONTINGENCIAS}
    todas = svc[SVC_AN] + svc[SVC_RS]
    if sorted(todas) != sorted(UFS):
        raise ErroExtracao(
            f"ambiente {ambiente}: SVC-AN e SVC-RS não cobrem cada UF exatamente uma vez"
        )
    return svc


def _exigir_servicos_das_uf(
    portal: dict[str, Any], uf_autorizador: dict[str, str], ambiente: str
) -> None:
    for sigla in sorted(set(uf_autorizador.values())):
        if sigla not in portal["tabelas"]:
            raise ErroExtracao(f"ambiente {ambiente}: autorizador {sigla} sem tabela na página")
        faltam = sorted(set(CATALOGO) - set(portal["tabelas"][sigla]["servicos"]))
        if faltam:
            raise ErroExtracao(f"ambiente {ambiente}: autorizador {sigla} sem {faltam}")
    for sigla in (*CONTINGENCIAS, AN):
        if sigla not in portal["tabelas"]:
            raise ErroExtracao(f"ambiente {ambiente}: autorizador {sigla} sem tabela na página")
    for sigla in CONTINGENCIAS:
        faltam = sorted(set(CATALOGO_SVC) - set(portal["tabelas"][sigla]["servicos"]))
        if faltam:
            raise ErroExtracao(f"ambiente {ambiente}: {sigla} sem {faltam}")
    if "RecepcaoEvento" not in portal["tabelas"][AN]["servicos"]:
        raise ErroExtracao(f"ambiente {ambiente}: AN sem RecepcaoEvento")


def _conferir_com_a_svrs(
    portais: dict[str, dict[str, Any]], svrs: dict[tuple[str, str], dict[str, dict[str, Any]]]
) -> dict[str, Any]:
    """O que a SVRS publica tem de ser o que o Portal Nacional publica, serviço a serviço."""
    conferidos: list[str] = []
    so_no_nacional: list[dict[str, str]] = []
    for (sigla, ambiente), servicos in sorted(svrs.items()):
        tabelas = portais[ambiente]["tabelas"]
        if sigla not in tabelas or sigla in (*CONTINGENCIAS, AN):
            raise ErroExtracao(f"página da SVRS: autorizador {sigla} sem par no Portal Nacional")
        nacional = tabelas[sigla]["servicos"]
        so_na_svrs = sorted(set(servicos) - set(nacional))
        so_no_portal = sorted(set(nacional) - set(servicos))
        if so_na_svrs or not set(so_no_portal) <= SO_NO_PORTAL_NACIONAL_PERMITIDO:
            raise ErroExtracao(
                f"{sigla}/{ambiente}: serviços diferentes entre as páginas: "
                f"{so_na_svrs + so_no_portal}"
            )
        for rotulo, linha in servicos.items():
            if (linha["versao"], linha["url"]) != (
                nacional[rotulo]["versao"],
                nacional[rotulo]["url"],
            ):
                raise ErroExtracao(f"{sigla}/{ambiente}: {rotulo} difere entre as páginas")
        conferidos.append(f"{sigla}/{ambiente}")
        so_no_nacional.extend(
            {"autorizador": sigla, "ambiente": ambiente, "servico": rotulo}
            for rotulo in so_no_portal
        )
    esperados = {
        (sigla, ambiente)
        for ambiente in AMBIENTES
        for sigla in portais[ambiente]["tabelas"]
        if sigla not in (*CONTINGENCIAS, AN)
    }
    if set(svrs) != esperados:
        raise ErroExtracao("página da SVRS: autorizadores diferentes dos do Portal Nacional")
    return {"conferidos": conferidos, "so_no_portal_nacional": so_no_nacional}


# --- extração ------------------------------------------------------------------------------------------------


def extrair_de_bytes(
    producao: bytes, homologacao: bytes, svrs: bytes, nfce: bytes
) -> dict[str, Any]:
    """Dado estruturado das quatro páginas. Determinístico e estrito (ver docstring do módulo)."""
    portais = {
        PRODUCAO: _ler_portal(producao, PRODUCAO),
        HOMOLOGACAO: _ler_portal(homologacao, HOMOLOGACAO),
    }

    relacoes = {amb: _uf_autorizador(portais[amb], amb) for amb in AMBIENTES}
    if relacoes[PRODUCAO] != relacoes[HOMOLOGACAO]:
        raise ErroExtracao("UF -> autorizador diferente entre produção e homologação")
    uf_autorizador = relacoes[PRODUCAO]
    consulta_cadastro = [
        sorted(portais[amb]["listas"]["svrs_consulta_cadastro"]) for amb in AMBIENTES
    ]
    if consulta_cadastro[0] != consulta_cadastro[1]:
        raise ErroExtracao("UF da consulta cadastro na SVRS diferem entre produção e homologação")
    contingencia = {amb: _contingencia(portais[amb], amb) for amb in AMBIENTES}
    for amb in AMBIENTES:
        _exigir_servicos_das_uf(portais[amb], uf_autorizador, amb)

    # Os dois ambientes têm as mesmas tabelas: a relação UF -> autorizador é igual (conferida acima) e cada
    # autorizador virtual (SVAN, SVRS, SVC-AN, SVC-RS, AN) já foi exigido em cada página.
    nomes: dict[str, str] = {}
    for sigla, tabela in portais[PRODUCAO]["tabelas"].items():
        if tabela["nome"] != portais[HOMOLOGACAO]["tabelas"][sigla]["nome"]:
            raise ErroExtracao(f"autorizador {sigla} com nome diferente entre os ambientes")
        nomes[sigla] = tabela["nome"]

    conferencia = _conferir_com_a_svrs(portais, _tabelas_da_svrs(svrs))

    servicos: list[dict[str, Any]] = []
    anomalias: list[dict[str, Any]] = []
    for ambiente in AMBIENTES:
        for sigla, tabela in sorted(portais[ambiente]["tabelas"].items()):
            com_wsdl = []
            for rotulo, linha in sorted(tabela["servicos"].items()):
                servicos.append(
                    {
                        "autorizador": sigla,
                        "ambiente": ambiente,
                        "modelo": MODELO,
                        "servico": rotulo,
                        "servico_catalogo": (
                            CATALOGO_SVC if sigla in CONTINGENCIAS else CATALOGO
                        ).get(rotulo),
                        "versao": linha["versao"],
                        "url": linha["url"],
                    }
                )
                if linha["com_wsdl"]:
                    com_wsdl.append(rotulo)
            if com_wsdl:
                anomalias.append(
                    {
                        "tipo": "sufixo_wsdl_removido",
                        "autorizador": sigla,
                        "ambiente": ambiente,
                        "servicos": com_wsdl,
                    }
                )

    tabelas_nfce = _ler_nfce(nfce)
    for (sigla, ambiente), tabela in sorted(tabelas_nfce.items(), key=lambda i: (i[0][1], i[0][0])):
        for rotulo, linha in sorted(tabela.items()):
            servicos.append(
                {
                    "autorizador": sigla,
                    "ambiente": ambiente,
                    "modelo": MODELO_NFCE,
                    "servico": rotulo,
                    "servico_catalogo": CATALOGO_NFCE.get(rotulo),
                    "versao": linha["versao"],
                    "url": linha["url"],
                }
            )
    ufs_nfce = sorted(AUTORIZADORES_NFCE & UFS)

    autorizadores = {
        sigla: {
            "nome": nomes[sigla],
            "ufs": sorted(uf for uf, dono in uf_autorizador.items() if dono == sigla),
        }
        for sigla in sorted(nomes)
    }
    return {
        "fontes": {
            fonte.chave: fonte.descricao()
            for fonte in (PORTAL_PRODUCAO, PORTAL_HOMOLOGACAO, PORTAL_SVRS, PORTAL_SVRS_NFCE)
        },
        "regras": REGRAS,
        "nfce": {
            "uf_autorizador": {uf: uf for uf in ufs_nfce},
            "ufs_sem_fonte_oficial": sorted(UFS - set(ufs_nfce)),
            "fonte_que_falta": FONTE_QUE_FALTA_NFCE,
        },
        "uf_autorizador": uf_autorizador,
        "uf_consulta_cadastro_svrs": consulta_cadastro[0],
        "contingencia": contingencia,
        "autorizadores": autorizadores,
        "servicos": servicos,
        "conferencia_svrs": conferencia,
        "anomalias": anomalias,
    }


def linhas_catalogo(dado: dict[str, Any]) -> list[dict[str, str]]:
    """Linhas de `webservices_sefaz`: NF-e (55) nas 27 UF, NFC-e (65) só nas UF com tabela própria na página e a SVC da NF-e."""
    por_autorizador: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for servico in dado["servicos"]:
        if servico["servico_catalogo"] is not None:
            chave = (servico["modelo"], servico["autorizador"], servico["ambiente"])
            por_autorizador.setdefault(chave, []).append(servico)
    fonte_do_modelo = {MODELO: None, MODELO_NFCE: PORTAL_SVRS_NFCE.url_pagina}
    linhas = [
        {
            "uf": uf,
            "modelo": modelo,
            "ambiente": ambiente,
            "servico": servico["servico_catalogo"],
            "url": servico["url"],
            "versao_soap": "1.2",
            "versao_layout": servico["versao"],
            "fonte_url": fonte_do_modelo[modelo] or PORTAL_DO_AMBIENTE[ambiente].url_pagina,
            "autorizador": sigla,
        }
        for modelo, relacao in (
            (MODELO, dado["uf_autorizador"]),
            (MODELO_NFCE, dado["nfce"]["uf_autorizador"]),
        )
        for uf, sigla in relacao.items()
        for ambiente in AMBIENTES
        for servico in por_autorizador[(modelo, sigla, ambiente)]
    ]
    # SVC: uma linha por UF atendida, no ambiente da lista (a de homologação difere da de produção no PI), com
    # o endereço da SVC e `autorizador` = SVC-AN/SVC-RS. É a convenção de `ServicoSefaz.NFE_AUTORIZACAO_SVC`.
    linhas += [
        {
            "uf": uf,
            "modelo": MODELO,
            "ambiente": ambiente,
            "servico": servico["servico_catalogo"],
            "url": servico["url"],
            "versao_soap": "1.2",
            "versao_layout": servico["versao"],
            "fonte_url": PORTAL_DO_AMBIENTE[ambiente].url_pagina,
            "autorizador": svc,
        }
        for ambiente in AMBIENTES
        for svc in CONTINGENCIAS
        for uf in dado["contingencia"][ambiente][svc]
        for servico in por_autorizador[(MODELO, svc, ambiente)]
    ]
    return sorted(linhas, key=lambda e: (e["uf"], e["modelo"], e["ambiente"], e["servico"]))


def gerar() -> dict[Path, bytes]:
    dado = extrair_de_bytes(
        ler_origem(PORTAL_PRODUCAO.origem, PORTAL_PRODUCAO.sha256),
        ler_origem(PORTAL_HOMOLOGACAO.origem, PORTAL_HOMOLOGACAO.sha256),
        ler_origem(PORTAL_SVRS.origem, PORTAL_SVRS.sha256),
        ler_origem(PORTAL_SVRS_NFCE.origem, PORTAL_SVRS_NFCE.sha256),
    )
    return {
        DESTINO_SERVICOS: serializar(dado),
        DESTINO_ENDPOINTS: serializar(linhas_catalogo(dado)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extrai os web services da NF-e 4.00 do Portal Nacional e do Portal SVRS."
    )
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava os JSON")
    grupo.add_argument("--check", action="store_true", help="sai 1 se os JSON em disco divergirem")
    args = parser.parse_args(argv)
    return conferir_ou_gravar(gerar(), raiz=RAIZ, documento="NF-e", checar=args.check)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
