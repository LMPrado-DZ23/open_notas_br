"""Catálogo de permissões e papéis — deny-by-default, sem texto livre em banco.

A regra que este módulo existe para garantir: **autorização é decisão de código**, não de string que alguém gravou
na tabela. As permissões são constantes; o banco guarda **quais** delas cada papel tem, nunca o contrário.

Formato: `recurso:acao`. Recurso é o domínio (`nfe`, `dfe`, `tenant`, `usuario`, `certificado`, `relatorio`, `admin`,
`lgpd`, `retencao`); ação é o verbo. Permissão inexistente no catálogo é **erro na concessão**, não acesso negado
silencioso — assim um papel mal configurado aparece na hora.

Papéis iniciais (Adendo F7), com o mínimo que cada um precisa:

| Papel | Para quê |
|---|---|
| `SUPER_ADMIN` | operação da plataforma; atravessa tenants por definição e é auditado |
| `TENANT_ADMIN` | administra a própria empresa: usuários, certificados, configuração |
| `FISCAL_MANAGER` | responde pelo fiscal: emite, cancela, configura séries e regras |
| `FISCAL_OPERATOR` | emite e consulta no dia a dia |
| `ACCOUNTANT` | lê tudo do fiscal e exporta para a contabilidade |
| `FINANCE` | vê valores e apurações; não emite |
| `AUDITOR` | lê e audita; não altera |
| `SUPPORT` | atende chamado; vê estado, **não** vê chave nem dado pessoal sensível |
| `PDV_OPERATOR` | emite NFC-e no ponto de venda, só isso |
| `PRIVACY_OFFICER` | conduz LGPD e retenção |
| `API_SERVICE` | integração máquina a máquina: escopos explícitos, sem MFA interativo |
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Permissao(StrEnum):
    """Permissões granulares. Nome estável: mudar é quebra de contrato com quem já configurou papel."""

    # NF-e / documentos
    NFE_EMITIR = "nfe:emitir"
    NFE_CANCELAR = "nfe:cancelar"
    NFE_CARTA_CORRECAO = "nfe:carta_correcao"
    NFE_INUTILIZAR = "nfe:inutilizar"
    NFE_MANIFESTAR = "nfe:manifestar"
    NFE_LER = "nfe:ler"
    NFE_EVENTO_RTC = "nfe:evento_rtc"
    # DF-e / recebidos
    DFE_LER = "dfe:ler"
    DFE_CONSULTAR = "dfe:consultar"
    # NFS-e
    NFSE_EMITIR = "nfse:emitir"
    NFSE_CANCELAR = "nfse:cancelar"
    NFSE_LER = "nfse:ler"
    # CT-e / MDF-e
    CTE_EMITIR = "cte:emitir"
    MDFE_EMITIR = "mdfe:emitir"
    # Fiscal / configuração
    FISCAL_CONFIGURAR = "fiscal:configurar"
    FISCAL_SERIES = "fiscal:series"
    CERTIFICADO_LER = "certificado:ler"
    CERTIFICADO_GERENCIAR = "certificado:gerenciar"
    # Tenant / usuários
    USUARIO_LER = "usuario:ler"
    USUARIO_GERENCIAR = "usuario:gerenciar"
    PAPEL_GERENCIAR = "papel:gerenciar"
    TENANT_CONFIGURAR = "tenant:configurar"
    # Plataforma
    ADMIN_TENANT_CRIAR = "admin:tenant_criar"
    ADMIN_TENANT_LISTAR = "admin:tenant_listar"
    ADMIN_DLQ_REPROCESSAR = "admin:dlq_reprocessar"
    # Dados e conformidade
    RELATORIO_LER = "relatorio:ler"
    AUDITORIA_LER = "auditoria:ler"
    LGPD_SOLICITACAO_GERENCIAR = "lgpd:solicitacao_gerenciar"
    LGPD_EXPORTAR = "lgpd:exportar"
    RETENCAO_GERENCIAR = "retencao:gerenciar"
    RETENCAO_ELIMINAR = "retencao:eliminar"


@dataclass(frozen=True, slots=True)
class DefinicaoPapel:
    nome: str
    descricao: str
    permissoes: frozenset[Permissao]
    #: `True` significa "atravessa tenants". Só papéis de plataforma.
    atravessa_tenants: bool = False


def _p(*itens: Permissao) -> frozenset[Permissao]:
    return frozenset(itens)


PERMISSOES_DE_LEITURA = _p(
    Permissao.NFE_LER,
    Permissao.DFE_LER,
    Permissao.NFSE_LER,
    Permissao.RELATORIO_LER,
)

PAPEIS: dict[str, DefinicaoPapel] = {
    "SUPER_ADMIN": DefinicaoPapel(
        nome="SUPER_ADMIN",
        descricao="Operação da plataforma; atravessa tenants e é auditado em cada ação",
        permissoes=frozenset(Permissao),
        atravessa_tenants=True,
    ),
    "TENANT_ADMIN": DefinicaoPapel(
        nome="TENANT_ADMIN",
        descricao="Administra a própria empresa: usuários, papéis, certificados e configuração",
        permissoes=PERMISSOES_DE_LEITURA
        | _p(
            Permissao.NFE_EMITIR,
            Permissao.NFE_CANCELAR,
            Permissao.NFE_CARTA_CORRECAO,
            Permissao.NFE_INUTILIZAR,
            Permissao.NFE_MANIFESTAR,
            Permissao.NFE_EVENTO_RTC,
            Permissao.DFE_CONSULTAR,
            Permissao.NFSE_EMITIR,
            Permissao.NFSE_CANCELAR,
            Permissao.CTE_EMITIR,
            Permissao.MDFE_EMITIR,
            Permissao.FISCAL_CONFIGURAR,
            Permissao.FISCAL_SERIES,
            Permissao.CERTIFICADO_LER,
            Permissao.CERTIFICADO_GERENCIAR,
            Permissao.USUARIO_LER,
            Permissao.USUARIO_GERENCIAR,
            Permissao.PAPEL_GERENCIAR,
            Permissao.TENANT_CONFIGURAR,
            Permissao.AUDITORIA_LER,
            Permissao.LGPD_SOLICITACAO_GERENCIAR,
            Permissao.RETENCAO_GERENCIAR,
        ),
    ),
    "FISCAL_MANAGER": DefinicaoPapel(
        nome="FISCAL_MANAGER",
        descricao="Responde pelo fiscal: emite, cancela, configura séries e regras",
        permissoes=PERMISSOES_DE_LEITURA
        | _p(
            Permissao.NFE_EMITIR,
            Permissao.NFE_CANCELAR,
            Permissao.NFE_CARTA_CORRECAO,
            Permissao.NFE_INUTILIZAR,
            Permissao.NFE_MANIFESTAR,
            Permissao.NFE_EVENTO_RTC,
            Permissao.DFE_CONSULTAR,
            Permissao.NFSE_EMITIR,
            Permissao.NFSE_CANCELAR,
            Permissao.CTE_EMITIR,
            Permissao.MDFE_EMITIR,
            Permissao.FISCAL_CONFIGURAR,
            Permissao.FISCAL_SERIES,
            Permissao.CERTIFICADO_LER,
            Permissao.RETENCAO_GERENCIAR,
        ),
    ),
    "FISCAL_OPERATOR": DefinicaoPapel(
        nome="FISCAL_OPERATOR",
        descricao="Emite e consulta no dia a dia",
        permissoes=PERMISSOES_DE_LEITURA
        | _p(
            Permissao.NFE_EMITIR,
            Permissao.NFE_MANIFESTAR,
            Permissao.DFE_CONSULTAR,
            Permissao.NFSE_EMITIR,
            Permissao.CTE_EMITIR,
            Permissao.MDFE_EMITIR,
            Permissao.CERTIFICADO_LER,
        ),
    ),
    "ACCOUNTANT": DefinicaoPapel(
        nome="ACCOUNTANT",
        descricao="Lê tudo do fiscal e exporta para a contabilidade",
        permissoes=PERMISSOES_DE_LEITURA | _p(Permissao.DFE_CONSULTAR, Permissao.AUDITORIA_LER),
    ),
    "FINANCE": DefinicaoPapel(
        nome="FINANCE",
        descricao="Vê valores e apurações; não emite",
        permissoes=_p(Permissao.NFE_LER, Permissao.NFSE_LER, Permissao.RELATORIO_LER),
    ),
    "AUDITOR": DefinicaoPapel(
        nome="AUDITOR",
        descricao="Lê e audita; não altera",
        permissoes=PERMISSOES_DE_LEITURA
        | _p(Permissao.DFE_LER, Permissao.AUDITORIA_LER, Permissao.RETENCAO_GERENCIAR),
    ),
    "SUPPORT": DefinicaoPapel(
        nome="SUPPORT",
        descricao="Atende chamado: vê estado, não vê chave nem dado pessoal sensível",
        permissoes=_p(Permissao.NFE_LER, Permissao.NFSE_LER, Permissao.DFE_LER),
    ),
    "PDV_OPERATOR": DefinicaoPapel(
        nome="PDV_OPERATOR",
        descricao="Emite NFC-e no ponto de venda, só isso",
        permissoes=_p(Permissao.NFSE_EMITIR, Permissao.NFSE_LER),
    ),
    "PRIVACY_OFFICER": DefinicaoPapel(
        nome="PRIVACY_OFFICER",
        descricao="Conduz LGPD e retenção",
        permissoes=_p(
            Permissao.LGPD_SOLICITACAO_GERENCIAR,
            Permissao.LGPD_EXPORTAR,
            Permissao.RETENCAO_GERENCIAR,
            Permissao.RETENCAO_ELIMINAR,
            Permissao.AUDITORIA_LER,
        ),
    ),
    "API_SERVICE": DefinicaoPapel(
        nome="API_SERVICE",
        descricao="Integração máquina a máquina: escopos explícitos, sem MFA interativo",
        permissoes=_p(
            Permissao.NFE_EMITIR,
            Permissao.NFE_LER,
            # Estas quatro já eram permitidas pelo escopo `emissao` da chave legada: incluir aqui mantém o
            # contrato DZ23/Brizu funcionando quando a rota passa a exigir permissão (A2).
            Permissao.NFE_CANCELAR,
            Permissao.NFE_CARTA_CORRECAO,
            Permissao.NFE_INUTILIZAR,
            Permissao.NFE_MANIFESTAR,
            Permissao.NFE_EVENTO_RTC,
            Permissao.NFSE_EMITIR,
            Permissao.NFSE_LER,
            Permissao.DFE_LER,
            Permissao.DFE_CONSULTAR,
            Permissao.CTE_EMITIR,
            Permissao.MDFE_EMITIR,
        ),
    ),
}

#: Papéis de sistema gravados no banco na primeira subida (`tenant_id IS NULL`).
PAPEIS_DE_SISTEMA: tuple[str, ...] = tuple(PAPEIS)


def permissoes_do_papel(nome: str) -> frozenset[Permissao]:
    """Permissões de um papel de sistema. Papel desconhecido é erro de configuração, não negação silenciosa."""
    definicao = PAPEIS.get(nome)
    if definicao is None:
        raise ValueError(f"papel desconhecido: {nome!r}")
    return definicao.permissoes


def permissoes_desconhecidas(permissoes: list[str]) -> list[str]:
    """Devolve o que não existe no catálogo — usado ao criar papel personalizado, antes de gravar."""
    validas = {item.value for item in Permissao}
    return [item for item in permissoes if item not in validas]


__all__ = [
    "PAPEIS",
    "PAPEIS_DE_SISTEMA",
    "PERMISSOES_DE_LEITURA",
    "DefinicaoPapel",
    "Permissao",
    "permissoes_desconhecidas",
    "permissoes_do_papel",
]
