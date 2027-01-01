"""Dado declarativo do mapa do código (`docs/MAPA.md`): só o que o gerador não consegue tirar do código.

Cada caminho, tabela e prefixo de rota daqui é conferido por `python -m scripts.gerar_mapa --check`. O nome do arquivo
das rotas não entra aqui: o gerador o tira da aplicação, pelo prefixo.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Nao:
    """Assunto que não se aplica ao documento, com o motivo."""

    motivo: str


Onde = tuple[str, ...] | Nao


@dataclass(frozen=True, slots=True)
class Documento:
    nome: str
    #: Nome do modelo nas rotas do contrato v2 (`/v2/{slug}/...`).
    slug: str
    prefixos: tuple[str, ...]
    contrato: Onde
    regras: Onde
    gerador: Onde
    transporte: Onde
    eventos: Onde
    contingencia: Onde
    impresso: Onde
    tabelas: tuple[str, ...]
    testes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Area:
    """Grupo de rotas que não é de um documento só."""

    nome: str
    prefixos: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Dados:
    #: Toda pasta e todo arquivo da raiz.
    raiz: dict[str, str]
    #: Pasta de `app/` ou de `src/notasbr/` que não é pacote Python.
    pastas: dict[str, str]
    #: Arquivo de `docs/` ou `scripts/` sem título nem docstring, por padrão de nome (`fnmatch`).
    descricoes: dict[str, str]
    documentos: tuple[Documento, ...]
    areas: tuple[Area, ...]


RAIZ = {
    ".github": "CI, modelos de issue e de pull request, atualização de dependências",
    "alembic": "migrations do banco (PostgreSQL)",
    "app": "o serviço: API, motor fiscal, banco e worker",
    "clients": "SDK TypeScript",
    "data": "tabelas e endereços que o serviço lê em execução, gerados das fontes oficiais",
    "docs": "documentação (índice abaixo)",
    "examples": "exemplos de uso da API e do webhook",
    "ops": "observabilidade e dependências do gerenciador `uv`",
    "scripts": "geradores, gates e ferramentas de manutenção (índice abaixo)",
    "sources": "fontes oficiais baixadas, com o hash de cada uma em `manifest.yaml`",
    "src": "`notasbr`: auditoria de XML, SDK Python e os XSD oficiais",
    "tests": "suíte; dados de teste em `tests/fixtures/`",
    ".dockerignore": "o que não vai para a imagem",
    ".env.example": "todas as variáveis de ambiente, sem segredo",
    ".gitattributes": "fim de linha e arquivos comparados por bytes",
    ".gitignore": "o que não se versiona",
    ".release-please-manifest.json": "versão publicada, lida pelo release-please",
    "CHANGELOG.md": "histórico de mudanças",
    "CITATION.cff": "como citar o projeto",
    "CONTRIBUTING.md": "como contribuir",
    "Dockerfile": "imagem da API e do worker",
    "GOVERNANCE.md": "governança do projeto",
    "LICENSE": "licença MIT",
    "README.md": "apresentação e começo rápido",
    "SECURITY.md": "como relatar falha de segurança",
    "alembic.ini": "configuração do Alembic",
    "docker-compose.yml": "API, worker, PostgreSQL, Redis e migração",
    "llms.txt": "resumo da API para agentes (gerado)",
    "openapi.json": "contrato da API (gerado)",
    "pyproject.toml": "dependências, ruff, mypy, pytest e cobertura",
    "release-please-config.json": "configuração do release-please",
    "uv.lock": "versões travadas das dependências",
}

PASTAS = {
    "app/painel": "painel web estático, servido em `/painel`",
    "app/tax/data": "tabelas fiscais em JSON, lidas por `app/tax/`",
    "src/notasbr/schemas": "XSD oficiais por documento e versão, com a origem em `ORIGEM.md`",
}

DESCRICOES = {
    "docs/BACKLOG-NT.yaml": "notas técnicas por tratar",
    "docs/MCP-CONTRATO.json": "contrato do servidor MCP (gerado)",
    "docs/postman_collection.json": "coleção Postman (gerada)",
    "docs/carga/*.json": "medição de carga (a data está no nome)",
    "docs/mutacao/*.json": "medição do teste de mutação",
    "scripts/teste-restrita.cmd": "comando único da pessoa dona para `scripts/teste_restrita/`, no Windows",
}

_V1_CONTINGENCIA = "app/contingencia/servico.py"
_TESTE = "tests/test_{}.py".format


def _testes(*nomes: str) -> tuple[str, ...]:
    return tuple(_TESTE(nome) for nome in nomes)


def _em(pasta: str, *nomes: str) -> tuple[str, ...]:
    return tuple(f"{pasta}/{nome}.py" for nome in nomes)


def _dfe_de_servico(
    nome: str, slug: str, tabelas: tuple[str, ...], regras: Onde, testes: tuple[str, ...]
) -> Documento:
    """NFCom, NFAg e NFGás: pedido e gerador próprios, o resto no núcleo comum `app/dfe_servicos`."""
    proprios = ["gerador", "perfil"]
    return Documento(
        nome=nome,
        slug=slug,
        prefixos=(f"/v1/{slug}", f"/v2/{slug}"),
        contrato=(f"app/{slug}/pedido.py",),
        regras=regras,
        gerador=_em(f"app/{slug}", *proprios),
        transporte=(
            *_em("app/dfe_servicos", "servico", "autorizacao", "consulta"),
            "app/nfe/transporte.py",
        ),
        eventos=_em("app/dfe_servicos", "evento", "vinculacao"),
        contingencia=("app/dfe_servicos/servico.py", _V1_CONTINGENCIA),
        impresso=(f"app/danfe/{slug}.py",),
        tabelas=tabelas,
        testes=testes,
    )


def _cte(
    nome: str,
    slug: str,
    rota: str,
    contrato: tuple[str, ...],
    gerador: tuple[str, ...],
    transporte: tuple[str, ...],
    eventos: Onde,
    impresso: str,
    testes: tuple[str, ...],
) -> Documento:
    return Documento(
        nome=nome,
        slug=slug,
        prefixos=(f"/v1/transportes/{rota}", f"/v2/{slug}"),
        contrato=contrato,
        regras=("app/cte/comum.py", "app/cte/ibscbs.py"),
        gerador=gerador,
        transporte=transporte,
        eventos=eventos,
        contingencia=("app/contingencia/cte.py", _V1_CONTINGENCIA),
        impresso=(impresso,),
        tabelas=("fiscal_documents", "nfe_eventos", "documentos_v2", "documentos_contingencia"),
        testes=testes,
    )


_TABELAS_PROPRIO = ("fiscal_documents", "nfe_eventos", "documentos_v2", "eventos_v2")
_TABELAS_NFE = (
    "fiscal_documents",
    "nfe_eventos",
    "numeracao_identidade",
    "documentos_v2",
    "eventos_v2",
    "documentos_contingencia",
)
_TABELAS_NFSE = ("invoices", "invoice_events", "fiscal_documents", "documentos_v2")

DOCUMENTOS = (
    Documento(
        nome="NF-e",
        slug="nfe",
        prefixos=("/v1/nfe",),
        contrato=("app/contrato_v2/pedido.py", "app/contrato_v2/grupos.py", "app/nfe/pedido.py"),
        regras=_em("app/contrato_v2", "regras", "regras_cfop", "regras_rtc")
        + _em("app/nfe", "vigencias", "totais")
        + ("app/rtc/nfe.py",),
        gerador=_em("app/nfe", "gerador", "leiaute", "reforma", "assinatura", "validacao"),
        transporte=_em("app/nfe", "servico", "lote", "soap", "transporte", "transporte_tenant"),
        eventos=_em(
            "app/nfe",
            "evento",
            "evento_servico",
            "inutilizacao_servico",
            "manifestacao_servico",
            "eventos_rtc_servico",
        ),
        contingencia=(*_em("app/contingencia", "nfe", "svc"), "app/nfe/epec.py"),
        impresso=("app/danfe/a4.py", "app/danfe/nfe.py", "app/danfe/etiquetas.py"),
        tabelas=(*_TABELAS_NFE, "nfe_inutilizacoes", "nfe_manifestacoes", "nfe_eventos_rtc"),
        testes=_testes(
            "nfe_gerador",
            "nfe_emissao_servico",
            "nfe_emitir_rota",
            "contrato_v2",
            "nfe_evento",
            "nfe_contingencia",
            "danfe",
        ),
    ),
    Documento(
        nome="NFC-e",
        slug="nfce",
        prefixos=("/v1/nfce",),
        contrato=("app/contrato_v2/pedido.py", "app/contrato_v2/grupos.py", "app/nfe/pedido.py"),
        regras=_em("app/contrato_v2", "regras", "regras_cfop", "regras_rtc")
        + _em("app/nfe", "vigencias", "cancelamento_substituicao"),
        gerador=_em("app/nfe", "gerador", "qrcode", "qrcode_uf", "csc", "validacao"),
        transporte=_em("app/nfe", "servico", "lote", "soap", "transporte"),
        eventos=_em("app/nfe", "evento_servico", "inutilizacao_servico"),
        contingencia=(
            *_em("app/contingencia", "nfe", "nfce_epec", "regularizacao_nfce"),
            "app/nfe/regularizacao_offline.py",
        ),
        impresso=("app/danfe/nfce.py",),
        tabelas=(*_TABELAS_NFE, "nfce_regularizacoes", "nfce_cancelamentos", "credenciais_nfce"),
        testes=_testes(
            "nfce_gerador",
            "nfce_emissao_servico",
            "nfce_emitir_rota",
            "nfce_cancelamento_substituicao",
            "contingencia_nfce",
            "nfce_qrcode",
            "cupom_dacte",
        ),
    ),
    _cte(
        "CT-e",
        "cte",
        "cte",
        ("app/contrato_v2/tags_cte.py", "app/cte/schemas.py"),
        _em("app/cte", "gerador", "modais", "qrcode"),
        _em("app/cte", "transmissao", "autorizacao", "consulta_situacao"),
        _em("app/cte", "evento_servico", "evento_prestacao", "evento_tomador"),
        "app/danfe/cte.py",
        _testes(
            "cte_gerador",
            "cte_emissao_integracao",
            "cte_transmissao",
            "cte_evento_rotas",
            "contrato_v2_transportes",
        ),
    ),
    _cte(
        "CT-e OS",
        "cteos",
        "cte-os",
        ("app/contrato_v2/tags_cteos.py", "app/cteos/schemas.py"),
        _em("app/cteos", "gerador", "grupos", "grupo_h"),
        _em("app/cteos", "transmissao", "autorizacao"),
        ("app/cteos/evento_servico.py", "app/cte/evento_registro.py", "app/cte/evento_tomador.py"),
        "app/danfe/cteos.py",
        _testes("cteos_gerador", "cteos_rotas", "cteos_transmissao", "cteos_eventos"),
    ),
    _cte(
        "CT-e Simplificado",
        "cte-simplificado",
        "cte-simplificado",
        ("app/contrato_v2/tags_ctesimp.py", "app/ctesimp/schemas.py"),
        ("app/ctesimp/gerador.py",),
        ("app/ctesimp/transmissao.py", "app/cte/autorizacao.py"),
        ("app/cte/evento_servico.py",),
        "app/danfe/ctesimp.py",
        _testes("ctesimp_gerador", "ctesimp_rotas", "ctesimp_pedido_dacte"),
    ),
    Documento(
        nome="MDF-e",
        slug="mdfe",
        prefixos=("/v1/transportes/mdfe", "/v2/mdfe"),
        contrato=("app/contrato_v2/tags_mdfe.py", "app/mdfe/schemas.py"),
        regras=_em("app/mdfe", "rodoviario", "documento"),
        gerador=_em("app/mdfe", "gerador", "qrcode"),
        transporte=_em("app/mdfe", "transmissao", "autorizacao", "consulta_situacao"),
        eventos=_em("app/mdfe", "evento", "evento_servico", "evento_contratante"),
        contingencia=(_V1_CONTINGENCIA, "app/contingencia/transmissao.py"),
        impresso=("app/danfe/mdfe.py",),
        tabelas=("fiscal_documents", "nfe_eventos", "documentos_v2", "documentos_contingencia"),
        testes=_testes(
            "mdfe_gerador",
            "mdfe_transmissao",
            "mdfe_evento_rotas",
            "contingencia_mdfe",
            "mdfe_modal_rodoviario",
        ),
    ),
    Documento(
        nome="NFS-e nacional",
        slug="nfse-nacional",
        prefixos=("/v1/emissoes", "/v2/nfse-nacional"),
        contrato=("app/contrato_v2/nfse.py", "app/nfse/schemas.py"),
        regras=_em("app/nfse", "regras_conteudo", "regime", "competencia", "leiaute", "roteamento"),
        gerador=_em("app/nfse", "dps", "signer", "pedido_v2", "grupos_nt009"),
        transporte=_em("app/nfse", "servico", "adapter", "transport"),
        eventos=_em("app/nfse", "cancelamento", "eventos", "substituicao"),
        contingencia=Nao("a NFS-e não tem modalidade de contingência neste motor"),
        impresso=("app/danfse/service.py", "app/danfse/render.py"),
        tabelas=_TABELAS_NFSE,
        testes=_testes(
            "fase3_emissao",
            "nfse_servico",
            "contrato_v2_nfse",
            "nfse_substituicao_nacional",
            "cancelamento",
            "danfse",
        ),
    ),
    Documento(
        nome="NFS-e municipal (ABRASF 2.04)",
        slug="nfse-municipal",
        prefixos=(
            "/v1/emissoes",
            "/v1/nfse/municipal",
            "/v1/nfse/lotes-rps",
            "/v1/credenciais-municipais",
            "/v2/nfse-municipal",
        ),
        contrato=("app/contrato_v2/nfse_municipal.py", "app/nfse/abrasf204/modelo.py"),
        regras=_em("app/nfse", "atendimento", "roteamento", "competencia"),
        gerador=_em("app/nfse/abrasf204", "montagem", "assinatura", "esquema"),
        transporte=(
            "app/nfse/emissao_municipal.py",
            "app/nfse/lote_municipal.py",
            *_em("app/nfse/abrasf204", "driver", "soap", "transporte", "retorno"),
        ),
        eventos=_em("app/nfse", "cancelamento_em_voo", "substituicao_municipal"),
        contingencia=Nao("a NFS-e não tem modalidade de contingência neste motor"),
        impresso=Nao("não há leiaute oficial de impressão da NFS-e municipal no repositório"),
        tabelas=(
            *_TABELAS_NFSE,
            "nfse_lotes_municipais",
            "municipios_nfse",
            "credenciais_municipais",
        ),
        testes=_testes(
            "nfse_emissao_municipal",
            "nfse_municipal_v2",
            "nfse_lote_municipal",
            "abrasf204_driver",
            "nfse_substituicao_municipal",
        ),
    ),
    Documento(
        nome="NF3e",
        slug="nf3e",
        prefixos=("/v1/nf3e", "/v2/nf3e"),
        contrato=("app/nf3e/pedido.py",),
        regras=("app/nf3e/pedido.py", "app/nf3e/gerador.py"),
        gerador=("app/nf3e/gerador.py",),
        transporte=_em("app/nf3e", "servico", "transmissao", "autorizacao", "consulta"),
        eventos=("app/nf3e/evento.py",),
        contingencia=("app/nf3e/servico.py", _V1_CONTINGENCIA),
        impresso=("app/danfe/nf3e.py",),
        tabelas=(*_TABELAS_PROPRIO, "documentos_contingencia"),
        testes=_testes(
            "nf3e_gerador", "nf3e_rotas_v1", "nf3e_contrato_v2", "nf3e_contingencia", "nf3e_danf3e"
        ),
    ),
    _dfe_de_servico(
        "NFCom",
        "nfcom",
        (*_TABELAS_PROPRIO, "numeracao_identidade"),
        ("app/nfcom/pedido.py", "app/dfe_servicos/ibscbs.py"),
        _testes("nfcom_gerador", "nfcom_rotas_v1", "nfcom_v2", "contingencia_nfcom", "danfecom"),
    ),
    _dfe_de_servico(
        "NFAg",
        "nfag",
        _TABELAS_PROPRIO,
        ("app/nfag/pedido.py", "app/dfe_servicos/ibscbs.py"),
        _testes("nfag_rotas_v1", "nfag_v2", "nfag_ibscbs", "contingencia_nfag", "danfag"),
    ),
    _dfe_de_servico(
        "NFGás",
        "nfgas",
        _TABELAS_PROPRIO,
        ("app/nfgas/pedido.py", "app/dfe_servicos/ibscbs.py"),
        _testes("nfgas_pedido", "nfgas_rotas_v1", "nfgas_v2", "contingencia_nfgas", "danfgas"),
    ),
    Documento(
        nome="BP-e (com TM e TA)",
        slug="bpe",
        prefixos=("/v1/bpe", "/v1/bpe-tm", "/v1/bpe-ta", "/v2/bpe", "/v2/bpe-tm", "/v2/bpe-ta"),
        contrato=_em("app/bpe", "pedido", "pedido_tm", "pedido_ta"),
        regras=_em("app/bpe", "conferencia", "ibscbs", "variante"),
        gerador=_em("app/bpe", "gerador", "gerador_tm", "gerador_ta", "qrcode", "xsd"),
        transporte=_em("app/bpe", "servico", "transmissao", "autorizacao", "consulta"),
        eventos=("app/bpe/evento.py",),
        contingencia=("app/bpe/servico.py", _V1_CONTINGENCIA),
        impresso=("app/danfe/bpe.py",),
        tabelas=_TABELAS_PROPRIO,
        testes=_testes(
            "bpe_gerador", "bpe_rotas_v1", "bpe_v2", "bpe_tm_gerador", "bpe_ta_gerador", "bpe_dabpe"
        ),
    ),
    Documento(
        nome="DC-e",
        slug="dce",
        prefixos=("/v1/dce", "/v2/dce"),
        contrato=("app/dce/pedido.py",),
        regras=("app/dce/pedido.py",),
        gerador=_em("app/dce", "gerador", "xsd"),
        transporte=_em("app/dce", "servico", "autorizacao", "consulta", "servicos"),
        eventos=("app/dce/evento.py",),
        contingencia=("app/dce/servico.py", _V1_CONTINGENCIA),
        impresso=("app/danfe/dce.py",),
        tabelas=_TABELAS_PROPRIO,
        testes=_testes("dce_gerador", "dce_rotas_v1", "dce_v2", "dce_contingencia", "dace"),
    ),
)

AREAS = (
    Area("Rotas genéricas do contrato v2 (qualquer modelo)", ("/v2/{modelo}",)),
    Area(
        "Capacidades, preflight e pendências do v2",
        (
            "/v2/capacidades",
            "/v2/version",
            "/v2/preflight",
            "/v2/pendentes",
        ),
    ),
    Area(
        "Vendas, recebidos, credenciais e webhooks do v2",
        (
            "/v2/vendas",
            "/v2/recebidos",
            "/v2/transportador",
            "/v2/nfce/credenciais",
            "/v2/webhooks",
        ),
    ),
    Area(
        "Empresa (tenant), certificado e configuração",
        ("/v1/me", "/v1/tenants", "/v1/representacoes"),
    ),
    Area(
        "Consumidores, identidade e administração",
        (
            "/v1/admin",
            "/v1/consumidor",
            "/v1/eu",
        ),
    ),
    Area("Contingência (regularização)", ("/v1/contingencia",)),
    Area(
        "Transportes: rotas comuns a CT-e, CT-e OS e MDF-e",
        (
            "/v1/transportes/consulta",
            "/v1/transportes/status",
        ),
    ),
    Area("Cálculo de tributo e apuração", ("/v1/tax", "/v1/tributario", "/v1/apuracoes")),
    Area(
        "Consultas e tabelas",
        (
            "/v1/cadastro",
            "/v1/capacidades",
            "/v1/cep",
            "/v1/cnpj",
            "/v1/erros",
            "/v1/municipios",
            "/v1/rejeicoes",
            "/v1/tabelas",
        ),
    ),
    Area(
        "Lotes, exportação, frete e parceiros",
        (
            "/v1/lotes",
            "/v1/exportacoes",
            "/v1/fretes",
            "/v1/integracoes",
        ),
    ),
    Area("Integra Contador (Serpro)", ("/v1/integra-contador",)),
    Area(
        "Saúde, métricas e documentação",
        (
            "/health",
            "/version",
            "/v1/health",
            "/v1/version",
            "/metrics",
            "/openapi.json",
            "/docs",
            "/redoc",
            "/llms.txt",
            "/api.md",
            "/mcp",
        ),
    ),
)

DADOS = Dados(
    raiz=RAIZ,
    pastas=PASTAS,
    descricoes=DESCRICOES,
    documentos=DOCUMENTOS,
    areas=AREAS,
)
