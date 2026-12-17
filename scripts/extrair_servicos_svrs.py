"""Extrai a página oficial "Serviços" do Portal SVRS (CT-e, MDF-e e NFCom) para dado estruturado.

As duas páginas têm o mesmo formato (o portal é um só, `dfe-portal.svrs.rs.gov.br`): uma tabela por autorizador e
ambiente, com `caption` "<nome> (<siglas>) - Produção|Homologação" e linhas de quatro células (vazia, serviço,
versão, URL), a última delas a URL de consulta via QR Code. Um extrator só serve as duas; o que muda por documento
está em `Portal` (`CTE` e `MDFE` abaixo) e nada mais.

Fontes (bytes versionados em `sources/oficiais/`, sha256 em `sources/manifest.yaml`, conferido antes de ler):

- **CT-e** — https://dfe-portal.svrs.rs.gov.br/cte/Servicos (2026-12-10), indicada pelo MOC CT-e 4.00 §4 (c) e §9.2.1;
- **MDF-e** — https://dfe-portal.svrs.rs.gov.br/mdfe/Servicos (2026-12-10), indicada pelo MOC MDF-e 3.00b §4 (c)
  ("As URLs dos Web Services encontram-se no Portal Nacional do MDFe"), §9.2.1 (URL do QR Code) e pela regra F115
  do Anexo I ("Para consultar as URLs utilizadas no QR Code, acesse: https://dfe-portal.svrs.rs.gov.br/MDFe/Servicos").

Gera, por documento, dois arquivos — sempre os mesmos bytes para a mesma entrada:

- `data/<doc>_servicos_svrs.json`: por autorizador e ambiente, a URL de QR Code e a URL de cada serviço; a relação
  UF -> autorizador que a página permite afirmar; e as anomalias encontradas;
- `data/endpoints_<doc>_oficial.json`: linhas do catálogo `webservices_sefaz` (formato de `app.catalogo`).

Regras, todas explícitas e testadas:

1. **Formato estrito.** Cada tabela do corpo do artigo (`div.artigo__texto`) tem `caption` no formato acima; cada
   linha de dado tem exatamente quatro células; serviço e versão vêm de listas fechadas **por documento** (o MDF-e
   tem serviço de leiaute 3.00 e a distribuição DF-e em 1.00). Qualquer coisa fora disso aborta com `ErroExtracao`
   — nada é corrigido à mão.
2. **O caminho da URL identifica o serviço.** O último segmento do caminho (sem `.asmx`) tem de ser um nome de
   serviço conhecido. Quando ele diverge do rótulo da linha, vale a URL — o endpoint responde pelo serviço do seu
   caminho, não pelo texto ao lado —, e a divergência é gravada em `anomalias` (nunca corrigida em silêncio). Dois
   endereços diferentes para o mesmo serviço, depois dessa regra, abortam.
3. **UF -> autorizador só pelo que a fonte diz.** As siglas entre parênteses do nome do autorizador que são UF
   ficam ligadas a ele (`uf_autorizador`). Quando a página não nomeia UF nenhuma — a do MDF-e só diz "SEFAZ Virtual
   Rio Grande do Sul (SVRS)" —, a relação vem de outra fonte oficial declarada no `Portal`
   (`ufs_fora_da_pagina`) e é gravada **separada**, com a fonte, em `uf_autorizador_fora_da_pagina`.

Uso::

    python -m scripts.extrair_servicos_svrs --apply                 # grava CT-e e MDF-e
    python -m scripts.extrair_servicos_svrs --check                 # sai 1 se algum JSON divergir
    python -m scripts.extrair_servicos_svrs --documento mdfe --check

`python -m scripts.extrair_servicos_cte_svrs` continua valendo para o CT-e (mesmo resultado, mesmo código).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lxml import html

RAIZ = Path(__file__).resolve().parent.parent

AMBIENTES = {"Produção": "1", "Homologação": "2"}
ROTULO_QR = "QR Code"
UFS = frozenset(
    [
        "AC",
        "AL",
        "AM",
        "AP",
        "BA",
        "CE",
        "DF",
        "ES",
        "GO",
        "MA",
        "MG",
        "MS",
        "MT",
        "PA",
        "PB",
        "PE",
        "PI",
        "PR",
        "RJ",
        "RN",
        "RO",
        "RR",
        "RS",
        "SC",
        "SE",
        "SP",
        "TO",
    ]
)

RE_CAPTION = re.compile(r"^(?P<nome>.+) \((?P<siglas>[A-Z]{2,4}(?:/[A-Z]{2,4})*)\) - (?P<amb>\S+)$")
#: Caption sem siglas entre parênteses ("SEFAZ Minas Gerais - Produção", página da NFCom): a sigla vem de
#: `Portal.siglas_sem_parenteses`, nunca adivinhada do nome.
RE_CAPTION_SEM_SIGLA = re.compile(r"^(?P<nome>[^()]+) - (?P<amb>\S+)$")
RE_URL = re.compile(r"^https?://[^\s]+$")
REGRA_SERVICO = (
    "o último segmento do caminho da URL (sem .asmx) identifica o serviço; divergência com o rótulo "
    "da linha vai para 'anomalias' e vale a URL"
)


class ErroExtracao(Exception):
    """A página não está no formato esperado: a extração para, sem corrigir nada."""


@dataclass(frozen=True, slots=True)
class Portal:
    """O que muda de uma página de serviços para a outra. O resto da extração é comum."""

    documento: str
    arquivo_origem: str
    sha256: str
    url_pagina: str
    data_acesso: str
    #: Serviço da página -> versão esperada na coluna "Versão". Lista fechada: outro serviço aborta.
    versoes: Mapping[str, str]
    #: Serviço da página -> (valor de `ServicoSefaz`, modelos que o usam). Serviço fora daqui não vira linha.
    catalogo: Mapping[str, tuple[str, tuple[str, ...]]]
    destino_servicos: Path
    destino_endpoints: Path
    #: Autorizador -> UFs que ele atende, quando a **página** não as nomeia; vem de `fonte_ufs_fora_da_pagina`.
    ufs_fora_da_pagina: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    fonte_ufs_fora_da_pagina: str | None = None
    #: Rótulo e versão da linha de QR Code. CT-e e MDF-e: "QR Code" sem versão; NFCom: "QRCode" com "1.00".
    rotulo_qr: str = ROTULO_QR
    versao_qr: str = ""
    #: Autorizador e ambiente sem linha de QR Code são aceitos (a NFCom de MG em homologação não publica a URL);
    #: o dado extraído grava `qrcode: null`, e quem emite recusa em vez de inventar o endereço.
    qr_opcional: bool = False
    #: Nome do autorizador -> sigla, para caption sem siglas entre parênteses (índice de âncoras da página).
    siglas_sem_parenteses: Mapping[str, str] = field(default_factory=dict)

    @property
    def servicos(self) -> tuple[str, ...]:
        return tuple(self.versoes)

    @property
    def origem(self) -> Path:
        return RAIZ / self.arquivo_origem


CTE = Portal(
    documento="CT-e",
    arquivo_origem="sources/oficiais/svrs-cte-2026-12-10/cte-servicos.html",
    sha256="7165752d90bcdbb23ab17a569386f77e5eb2c7fadd985d5b13ed3d309edace7a",
    url_pagina="https://dfe-portal.svrs.rs.gov.br/cte/Servicos",
    data_acesso="2026-12-10",
    versoes={
        "CTeRecepcaoSincV4": "4.00",
        "CTeRecepcaoGTVeV4": "4.00",
        "CTeRecepcaoOSV4": "4.00",
        "CTeConsultaV4": "4.00",
        "CTeStatusServicoV4": "4.00",
        "CTeRecepcaoEventoV4": "4.00",
        "CTeRecepcaoSimpV4": "4.00",
    },
    # GTV-e (64) não tem emissão neste projeto e fica só no dado de serviços. O CT-e Simplificado é modelo 57
    # (NT CT-e 2024.002 v1.05 §2), com recepção própria.
    catalogo={
        "CTeRecepcaoSincV4": ("CTeRecepcaoSinc", ("57",)),
        "CTeRecepcaoOSV4": ("CTeRecepcaoOS", ("67",)),
        "CTeRecepcaoSimpV4": ("CTeRecepcaoSimp", ("57",)),
        "CTeConsultaV4": ("CTeConsultaV4", ("57", "67")),
        "CTeStatusServicoV4": ("CTeStatusServico", ("57", "67")),
        "CTeRecepcaoEventoV4": ("CTeRecepcaoEvento", ("57", "67")),
    },
    destino_servicos=RAIZ / "data" / "cte_servicos_svrs.json",
    destino_endpoints=RAIZ / "data" / "endpoints_cte_oficial.json",
)

#: MOC MDF-e 3.00b, Visão Geral, §3.9: "Os serviços de autorização serão providos pelo Ambiente Autorizador da
#: SEFAZ Virtual RS, que prestará o serviço para todos os Estados". A página só nomeia a SVRS; as 27 UFs vêm daqui.
FONTE_UFS_MDFE = (
    "MOC MDF-e 3.00b, Visão Geral, §3.9 (SEFAZ virtual): o Ambiente Autorizador da SEFAZ Virtual RS "
    "presta o serviço para todos os Estados"
)

MDFE = Portal(
    documento="MDF-e",
    arquivo_origem="sources/oficiais/svrs-mdfe-2026-12-10/mdfe-servicos.html",
    sha256="ece7858f39dab381144bfc44bab90e91b8a5c59a444fd9060ff2a0aa3c17d771",
    url_pagina="https://dfe-portal.svrs.rs.gov.br/mdfe/Servicos",
    data_acesso="2026-12-10",
    # Versões como a página publica: leiaute 3.00 (MOC 3.00b) e a distribuição DF-e 1.00 (NT 2015.002).
    versoes={
        "MDFeRecepcaoSinc": "3.00",
        "MDFeRecepcaoEvento": "3.00",
        "MDFeConsulta": "3.00",
        "MDFeStatusServico": "3.00",
        "MDFeConsNaoEnc": "3.00",
        "MDFeDistribuicaoDFe": "1.00",
    },
    catalogo={
        "MDFeRecepcaoSinc": ("MDFeRecepcaoSinc", ("58",)),
        "MDFeRecepcaoEvento": ("MDFeRecepcaoEvento", ("58",)),
        "MDFeConsulta": ("MDFeConsulta", ("58",)),
        "MDFeStatusServico": ("MDFeStatusServico", ("58",)),
        "MDFeConsNaoEnc": ("MDFeConsNaoEnc", ("58",)),
        "MDFeDistribuicaoDFe": ("MDFeDistribuicaoDFe", ("58",)),
    },
    destino_servicos=RAIZ / "data" / "mdfe_servicos_svrs.json",
    destino_endpoints=RAIZ / "data" / "endpoints_mdfe_oficial.json",
    ufs_fora_da_pagina={"SVRS": tuple(sorted(UFS))},
    fonte_ufs_fora_da_pagina=FONTE_UFS_MDFE,
)

#: NFCom: página de 2026-12-13, indicada pelo MOC NFCom 1.00a §4 (c), §9.2.1, §12 e pela regra G142 do Anexo I. Só
#: quatro autorizadores (MG, MS, MT e RS/SVRS) e nenhuma fonte oficial diz quais outras UFs a SVRS atende: o
#: catálogo fica nessas quatro UFs (`sources/manifest.yaml`, `nao_encontrado`).
NFCOM = Portal(
    documento="NFCom",
    arquivo_origem="sources/oficiais/nfcom-2026-12-13/nfcom-servicos.html",
    sha256="f4a24242a7a572cf4ffb842d52ce9d66a48c3074291e3892442d09b6ac4ebe21",
    url_pagina="https://dfe-portal.svrs.rs.gov.br/NFCOM/Servicos",
    data_acesso="2026-12-13",
    versoes={
        "NFComRecepcao": "1.00",
        "NFComConsulta": "1.00",
        "NFComRecepcaoEvento": "1.00",
        "NFComStatusServico": "1.00",
    },
    catalogo={
        "NFComRecepcao": ("NFComRecepcao", ("62",)),
        "NFComConsulta": ("NFComConsulta", ("62",)),
        "NFComRecepcaoEvento": ("NFComRecepcaoEvento", ("62",)),
        "NFComStatusServico": ("NFComStatusServico", ("62",)),
    },
    destino_servicos=RAIZ / "data" / "nfcom_servicos_svrs.json",
    destino_endpoints=RAIZ / "data" / "endpoints_nfcom_oficial.json",
    rotulo_qr="QRCode",
    versao_qr="1.00",
    qr_opcional=True,
    # Índice "Autorizadores Produção/Homologação" da página: <a title="SEFAZ Minas Gerais">MG</a> e
    # <a title="SEFAZ Mato Grosso">MT</a>, os dois títulos de tabela sem siglas.
    siglas_sem_parenteses={"SEFAZ Minas Gerais": "MG", "SEFAZ Mato Grosso": "MT"},
)

#: NFAg e NFGás: páginas de 2026-12-15, indicadas pelo MOC (Visão Geral §9.2.1 e §12) de cada documento. Cada página
#: publica um autorizador só, a SVRS, e o MOC diz que a autorização de uso é "pelo ambiente nacional" do documento
#: (§2.1.1) e que a forma de emissão e o site "podem indicar ambientes alternativos de autorização do Ambiente
#: Nacional" (§2.1.4): as 27 UFs vão à SVRS (ADR 0035), gravadas separadas da página, com a fonte.
FONTE_UFS_NFAG = (
    "MOC NFAg 1.00l, Visão Geral, §2.1.1 (autorização de uso 'pelo ambiente nacional da NFAg') e §2.1.4 "
    "('ambientes alternativos de autorização do Ambiente Nacional'), com a página de serviços publicando um único "
    "autorizador (SVRS); ADR 0035"
)
FONTE_UFS_NFGAS = (
    "MOC NFGas 1.00g, Visão Geral, §2.1.1 (autorização de uso 'pelo ambiente nacional da NFGas') e §2.1.4 "
    "('autorização do Ambiente Nacional'), com a página de serviços publicando um único autorizador (SVRS); "
    "ADR 0035"
)

NFAG = Portal(
    documento="NFAg",
    arquivo_origem="sources/oficiais/nfag-nfgas-servicos-2026-12-15/Nfag-Servicos.html",
    sha256="0e685fb90e111fb52f4773ec63b5eab589264f26344e14a5a436079bbbe90230",
    url_pagina="https://dfe-portal.svrs.rs.gov.br/Nfag/Servicos",
    data_acesso="2026-12-15",
    versoes={
        "NFAgRecepcao": "1.00",
        "NFAgConsulta": "1.00",
        "NFAgRecepcaoEvento": "1.00",
        "NFAgStatusServico": "1.00",
    },
    catalogo={
        "NFAgRecepcao": ("NFAgRecepcao", ("75",)),
        "NFAgConsulta": ("NFAgConsulta", ("75",)),
        "NFAgRecepcaoEvento": ("NFAgRecepcaoEvento", ("75",)),
        "NFAgStatusServico": ("NFAgStatusServico", ("75",)),
    },
    destino_servicos=RAIZ / "data" / "nfag_servicos_svrs.json",
    destino_endpoints=RAIZ / "data" / "endpoints_nfag_oficial.json",
    ufs_fora_da_pagina={"SVRS": tuple(sorted(UFS))},
    fonte_ufs_fora_da_pagina=FONTE_UFS_NFAG,
    rotulo_qr="QRCode",
    versao_qr="1.00",
)

#: A página da NFGás escreve "NFGasSatusServico" no rótulo da linha; a URL (que vale) termina em
#: `NFGasStatusServico`, e a divergência fica em `anomalias`.
NFGAS = Portal(
    documento="NFGás",
    arquivo_origem="sources/oficiais/nfag-nfgas-servicos-2026-12-15/Nfgas-Servicos.html",
    sha256="361953a58a0bad112b4962ed503bd4f96feeda996ab797cba455e71c213d0d92",
    url_pagina="https://dfe-portal.svrs.rs.gov.br/Nfgas/Servicos",
    data_acesso="2026-12-15",
    versoes={
        "NFGasRecepcao": "1.00",
        "NFGasConsulta": "1.00",
        "NFGasRecepcaoEvento": "1.00",
        "NFGasStatusServico": "1.00",
        "NFGasSatusServico": "1.00",
    },
    catalogo={
        "NFGasRecepcao": ("NFGasRecepcao", ("76",)),
        "NFGasConsulta": ("NFGasConsulta", ("76",)),
        "NFGasRecepcaoEvento": ("NFGasRecepcaoEvento", ("76",)),
        "NFGasStatusServico": ("NFGasStatusServico", ("76",)),
    },
    destino_servicos=RAIZ / "data" / "nfgas_servicos_svrs.json",
    destino_endpoints=RAIZ / "data" / "endpoints_nfgas_oficial.json",
    ufs_fora_da_pagina={"SVRS": tuple(sorted(UFS))},
    fonte_ufs_fora_da_pagina=FONTE_UFS_NFGAS,
    rotulo_qr="QRCode",
    versao_qr="1.00",
)

PORTAIS = {"cte": CTE, "mdfe": MDFE, "nfcom": NFCOM, "nfag": NFAG, "nfgas": NFGAS}


def _texto(celula: Any) -> str:
    return " ".join(" ".join(celula.itertext()).split())


def servico_da_url(url: str, servicos: tuple[str, ...]) -> str:
    """Nome do serviço pelo último segmento do caminho da URL (sem `.asmx`)."""
    caminho = url.split("?", 1)[0].rstrip("/")
    ultimo = caminho.rsplit("/", 1)[-1]
    if ultimo.lower().endswith(".asmx"):
        ultimo = ultimo[: -len(".asmx")]
    for servico in servicos:
        if servico.lower() == ultimo.lower():
            return servico
    raise ErroExtracao(f"URL sem serviço reconhecível no caminho: {url}")


def _tabela(
    tabela: Any, portal: Portal
) -> tuple[str, str, str, list[str], dict[str, Any], list[dict[str, str]]]:
    captions = tabela.xpath("./caption")
    if len(captions) != 1:
        raise ErroExtracao("tabela sem caption única")
    caption = _texto(captions[0])
    achado = RE_CAPTION.match(caption)
    if achado is not None:
        siglas = achado["siglas"].split("/")
    else:
        achado = RE_CAPTION_SEM_SIGLA.match(caption)
        sigla = portal.siglas_sem_parenteses.get(achado["nome"]) if achado else None
        siglas = [sigla] if sigla else []
    if achado is None or not siglas or achado["amb"] not in AMBIENTES:
        raise ErroExtracao(f"caption fora do formato: {caption!r}")
    autorizador = siglas[-1]
    ambiente = AMBIENTES[achado["amb"]]
    ufs = sorted(sigla for sigla in siglas if sigla in UFS)

    qrcode: str | None = None
    servicos: dict[str, str] = {}
    anomalias: list[dict[str, str]] = []
    for linha in tabela.xpath("./tbody/tr | ./tr"):
        if linha.xpath("./th"):
            continue
        celulas = linha.xpath("./td")
        if len(celulas) != 4:
            raise ErroExtracao(f"{caption}: linha com {len(celulas)} célula(s), esperado 4")
        vazia, rotulo, versao, url = (_texto(celula) for celula in celulas)
        if vazia:
            raise ErroExtracao(f"{caption}: primeira célula deveria ser vazia: {vazia!r}")
        if not RE_URL.match(url):
            raise ErroExtracao(f"{caption}: URL inválida na linha {rotulo!r}: {url!r}")
        if rotulo == portal.rotulo_qr:
            if versao != portal.versao_qr or qrcode is not None:
                raise ErroExtracao(f"{caption}: linha de QR Code repetida ou com versão inesperada")
            qrcode = url
            continue
        if rotulo not in portal.versoes:
            raise ErroExtracao(f"{caption}: serviço desconhecido {rotulo!r}")
        if versao != portal.versoes[rotulo]:
            raise ErroExtracao(
                f"{caption}: versão {versao!r} em {rotulo}, esperado {portal.versoes[rotulo]}"
            )
        if not url.startswith("https://"):
            raise ErroExtracao(f"{caption}: serviço {rotulo} fora de https: {url}")
        try:
            pela_url = servico_da_url(url, portal.servicos)
        except ErroExtracao as exc:
            # Falha fechada: serviço que não está na lista do documento não vira chave nem linha de catálogo.
            raise ErroExtracao(f"{caption}: {exc}") from exc
        if pela_url != rotulo:
            anomalias.append(
                {
                    "autorizador": autorizador,
                    "ambiente": ambiente,
                    "rotulo": rotulo,
                    "url": url,
                    "servico_pela_url": pela_url,
                }
            )
        if pela_url in servicos and servicos[pela_url] != url:
            raise ErroExtracao(f"{caption}: duas URLs diferentes para {pela_url}")
        servicos[pela_url] = url
    if qrcode is None and not portal.qr_opcional:
        raise ErroExtracao(f"{caption}: sem URL de QR Code")
    corpo = {"qrcode": qrcode, "servicos": dict(sorted(servicos.items()))}
    return autorizador, achado["nome"], ambiente, ufs, corpo, anomalias


def _fora_da_pagina(
    portal: Portal, autorizadores: dict[str, Any], uf_autorizador: dict[str, str]
) -> dict[str, Any]:
    """UF -> autorizador da fonte declarada no `Portal`, conferida contra o que a página já afirma."""
    ufs: dict[str, str] = {}
    for sigla, lista in portal.ufs_fora_da_pagina.items():
        if sigla not in autorizadores:
            raise ErroExtracao(f"autorizador {sigla} da fonte externa não está na página")
        for uf in lista:
            if uf not in UFS:
                raise ErroExtracao(f"UF {uf!r} inválida na fonte externa")
            if uf_autorizador.get(uf, sigla) != sigla or ufs.get(uf, sigla) != sigla:
                raise ErroExtracao(f"UF {uf} ligada a dois autorizadores")
            ufs[uf] = sigla
    return {"fonte": portal.fonte_ufs_fora_da_pagina, "ufs": dict(sorted(ufs.items()))}


def extrair_de_bytes(dados: bytes, portal: Portal) -> dict[str, Any]:
    """Dado estruturado da página. Determinístico e estrito (ver docstring do módulo)."""
    documento = html.fromstring(dados.decode("utf-8"))
    # Só as tabelas do corpo do artigo: a coluna lateral da página tem outras tabelas (estatísticas).
    tabelas = documento.xpath("//div[contains(@class, 'artigo__texto')]//table")
    if not tabelas:
        raise ErroExtracao("nenhuma tabela de serviços na página")

    autorizadores: dict[str, dict[str, Any]] = {}
    anomalias: list[dict[str, str]] = []
    for tabela in tabelas:
        autorizador, nome, ambiente, ufs, corpo, achadas = _tabela(tabela, portal)
        registro = autorizadores.setdefault(
            autorizador, {"nome": nome, "ufs": ufs, "ambientes": {}}
        )
        if registro["nome"] != nome or registro["ufs"] != ufs:
            raise ErroExtracao(f"autorizador {autorizador} com nomes diferentes nas tabelas")
        if ambiente in registro["ambientes"]:
            raise ErroExtracao(f"autorizador {autorizador} com ambiente {ambiente} repetido")
        registro["ambientes"][ambiente] = corpo
        anomalias.extend(achadas)

    uf_autorizador: dict[str, str] = {}
    for sigla, registro in autorizadores.items():
        if set(registro["ambientes"]) != set(AMBIENTES.values()):
            raise ErroExtracao(f"autorizador {sigla} sem os dois ambientes")
        registro["ambientes"] = dict(sorted(registro["ambientes"].items()))
        for uf in registro["ufs"]:
            if uf in uf_autorizador:
                raise ErroExtracao(f"UF {uf} ligada a dois autorizadores")
            uf_autorizador[uf] = sigla

    dado: dict[str, Any] = {
        "fonte": {
            "url": portal.url_pagina,
            "arquivo": portal.arquivo_origem,
            "sha256": portal.sha256,
            "data_acesso": portal.data_acesso,
        },
        "regra_servico": REGRA_SERVICO,
        "autorizadores": dict(sorted(autorizadores.items())),
        "uf_autorizador": dict(sorted(uf_autorizador.items())),
    }
    if portal.ufs_fora_da_pagina:
        dado["uf_autorizador_fora_da_pagina"] = _fora_da_pagina(
            portal, autorizadores, uf_autorizador
        )
    dado["anomalias"] = anomalias
    return dado


def linhas_catalogo(dado: dict[str, Any], portal: Portal) -> list[dict[str, str]]:
    """Linhas de `webservices_sefaz` das UFs com autorizador conhecido (pela página ou pela fonte declarada)."""
    uf_autorizador = dict(dado.get("uf_autorizador_fora_da_pagina", {}).get("ufs", {}))
    uf_autorizador.update(dado["uf_autorizador"])
    linhas: list[dict[str, str]] = []
    for uf, sigla in uf_autorizador.items():
        for ambiente, corpo in dado["autorizadores"][sigla]["ambientes"].items():
            for servico_pagina, url in corpo["servicos"].items():
                if servico_pagina not in portal.catalogo:
                    continue
                servico, modelos = portal.catalogo[servico_pagina]
                for modelo in modelos:
                    linhas.append(
                        {
                            "uf": uf,
                            "modelo": modelo,
                            "ambiente": ambiente,
                            "servico": servico,
                            "url": url,
                            "versao_soap": "1.2",
                            "fonte_url": portal.url_pagina,
                            "autorizador": sigla,
                        }
                    )
    return sorted(linhas, key=lambda e: (e["uf"], e["modelo"], e["ambiente"], e["servico"]))


def ler_origem(caminho: Path, sha256: str) -> bytes:
    dados = caminho.read_bytes()
    if hashlib.sha256(dados).hexdigest() != sha256:
        raise ErroExtracao(f"sha256 da página oficial divergente: {caminho}")
    return dados


def serializar(conteudo: object) -> bytes:
    return (json.dumps(conteudo, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def gerar(portal: Portal) -> dict[Path, bytes]:
    dado = extrair_de_bytes(ler_origem(portal.origem, portal.sha256), portal)
    return {
        portal.destino_servicos: serializar(dado),
        portal.destino_endpoints: serializar(linhas_catalogo(dado, portal)),
    }


def conferir_ou_gravar(
    esperado: dict[Path, bytes], *, raiz: Path, documento: str, checar: bool
) -> int:
    """`--check`: 1 se algum arquivo em disco divergir do gerado. Sem ele, grava."""
    if checar:
        divergentes = [
            caminho.relative_to(raiz).as_posix()
            for caminho, conteudo in esperado.items()
            if not caminho.is_file() or caminho.read_bytes() != conteudo
        ]
        if divergentes:
            print(f"[FALHOU] serviços do {documento} divergem do gerado: " + ", ".join(divergentes))
            return 1
        print(
            f"[OK] serviços do {documento} conferem com a página oficial ({len(esperado)} arquivo(s))"
        )
        return 0

    for caminho, conteudo in esperado.items():
        caminho.write_bytes(conteudo)
        print(f"gravado {caminho.relative_to(raiz).as_posix()}")
    return 0


def argumentos(
    argv: list[str] | None, *, escolhas: tuple[str, ...] = tuple(sorted(PORTAIS))
) -> argparse.Namespace:
    """`--apply`/`--check` e `--documento` (sempre presente; `None` = todos os de `escolhas`)."""
    parser = argparse.ArgumentParser(
        description="Extrai os serviços da página oficial do Portal SVRS (CT-e, MDF-e e NFCom)."
    )
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava os JSON")
    grupo.add_argument("--check", action="store_true", help="sai 1 se os JSON em disco divergirem")
    parser.add_argument("--documento", choices=escolhas, help="só este documento (padrão: todos)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = argumentos(argv)
    alvos = [args.documento] if args.documento else sorted(PORTAIS)
    saidas = [
        conferir_ou_gravar(
            gerar(PORTAIS[alvo]), raiz=RAIZ, documento=PORTAIS[alvo].documento, checar=args.check
        )
        for alvo in alvos
    ]
    return max(saidas)


if __name__ == "__main__":
    sys.exit(main())
