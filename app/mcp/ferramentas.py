"""Ferramentas do servidor MCP: cada uma é uma rota da API com os argumentos que ela aceita.

A lista é curta de propósito e confere com o OpenAPI (`tests/test_mcp.py`): ferramenta cuja rota deixou de
existir reprova o teste. Escrita é toda ferramenta que não é `GET`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from app.core.identificadores import REGEX_CHAVE, REGEX_CNPJ, REGEX_CNPJ_OU_CPF

CHAVE = {
    "type": "string",
    "pattern": REGEX_CHAVE,
    "description": "chave de acesso de 44 posições (CNPJ alfanumérico aceito)",
}
MODELO_RECEBIDO = {
    "type": "string",
    "enum": ["nfe", "cte", "mdfe"],
    "description": "documento recebido",
}
MODELO_REJEICAO = {
    "type": "string",
    "enum": ["55", "65", "57", "67", "58", "62", "63", "75", "76", "99", "nfse-nacional"],
}
AMBIENTE = {"type": "string", "enum": ["homologacao", "producao"]}
CNPJ = {"type": "string", "pattern": REGEX_CNPJ}
#: O máximo de cada ferramenta é o da rota que ela chama (`le` do `limite`); `tests/test_mcp.py` confere.
LIMITE_CATALOGO = {"type": "integer", "minimum": 1, "maximum": 500}
LIMITE_RECEBIDOS = {"type": "integer", "minimum": 1, "maximum": 100}


@dataclass(frozen=True, slots=True)
class Ferramenta:
    nome: str
    descricao: str
    metodo: str
    caminho: str
    propriedades: dict[str, dict[str, Any]]
    obrigatorios: tuple[str, ...] = ()
    #: Onde cada argumento vai na requisição. O que não é de caminho nem de corpo vai na consulta.
    no_caminho: tuple[str, ...] = ()
    no_corpo: tuple[str, ...] = ()

    @property
    def escrita(self) -> bool:
        return self.metodo != "GET"

    def esquema(self) -> dict[str, Any]:
        """JSON Schema dos argumentos; a escrita ganha o `confirmacao` (token da primeira chamada)."""
        propriedades = dict(self.propriedades)
        if self.escrita:
            propriedades["confirmacao"] = {
                "type": "string",
                "pattern": "^[A-Za-z0-9_-]{12}$",
                "description": (
                    "token que a primeira chamada devolve; só o envie, repetindo os mesmos argumentos, "
                    "depois de o usuário confirmar a ação descrita acima"
                ),
            }
        return {
            "type": "object",
            "properties": propriedades,
            "required": list(self.obrigatorios),
            "additionalProperties": False,
        }


FERRAMENTAS: Final = (
    Ferramenta(
        "consultar_capacidades",
        "Lista o que o motor oferece por documento (55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, BP-e TM e TA, NFS-e), com o estado de cada "
        "operação; com uf e ambiente, os serviços do autorizador cadastrados.",
        "GET",
        "/v1/capacidades",
        {
            "modelo": {
                "type": "string",
                "description": "55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal",
            },
            "uf": {"type": "string", "pattern": "^[A-Za-z]{2}$"},
            "ambiente": {"type": "string", "enum": ["producao", "homologacao"]},
        },
    ),
    Ferramenta(
        "listar_rejeicoes",
        "Lista rejeições do autorizador com causa, ação recomendada e se repetir adianta.",
        "GET",
        "/v1/rejeicoes",
        {
            "modelo": MODELO_REJEICAO,
            "tipo": {"type": "string", "enum": ["rejeicao", "resultado", "denegacao"]},
            "retentavel": {"type": "boolean"},
            "limite": LIMITE_CATALOGO,
            "deslocamento": {"type": "integer", "minimum": 0},
        },
    ),
    Ferramenta(
        "consultar_rejeicao",
        "Detalha o código (cStat) de rejeição de um modelo: mensagem oficial, causa, ação e retentabilidade.",
        "GET",
        "/v1/rejeicoes/{modelo}/{codigo}",
        {
            "modelo": MODELO_REJEICAO,
            "codigo": {"type": "string", "pattern": "^([0-9]{3}|E[0-9]{4})$"},
        },
        ("modelo", "codigo"),
        ("modelo", "codigo"),
    ),
    Ferramenta(
        "listar_recebidos",
        "Lista os documentos fiscais recebidos (NF-e, CT-e, MDF-e) do tenant, por cursor.",
        "GET",
        "/v2/recebidos",
        {
            "modelo": MODELO_RECEBIDO,
            "ambiente": AMBIENTE,
            "cursor": {"type": "string", "maxLength": 200},
            "limite": LIMITE_RECEBIDOS,
            "emitente": {"type": "string", "pattern": REGEX_CNPJ_OU_CPF},
        },
    ),
    Ferramenta(
        "consultar_recebido",
        "Detalha um documento recebido pela chave, com os eventos distribuídos.",
        "GET",
        "/v2/recebidos/{chave}",
        {"chave": CHAVE, "ambiente": AMBIENTE, "interessado": CNPJ},
        ("chave",),
        ("chave",),
    ),
    Ferramenta(
        "consultar_documento",
        "Consulta um documento emitido pelo contrato v2 pela referência: estado, prova e rejeição.",
        "GET",
        "/v2/{modelo}/documentos/{referencia}",
        {
            "modelo": {"type": "string", "enum": ["nfe", "nfce", "nf3e"]},
            "referencia": {"type": "string", "pattern": "^[0-9A-Za-z_-]{8,64}$"},
        },
        ("modelo", "referencia"),
        ("modelo", "referencia"),
    ),
    Ferramenta(
        "sincronizar_recebidos",
        "ESCRITA: busca um lote na distribuição DF-e do autorizador e grava o que veio. Consome a cota de "
        "consulta do autorizador e pode impor espera de 1 hora.",
        "POST",
        "/v2/recebidos/sincronizar",
        {
            "modelo": MODELO_RECEBIDO,
            "ambiente": AMBIENTE,
            "interessado": CNPJ,
            "nsu": {"type": "string", "pattern": "^[0-9]{1,15}$"},
            "uf_autor": {"type": "string", "pattern": "^[A-Z]{2}$"},
        },
        (),
        (),
        ("modelo", "ambiente", "interessado", "nsu", "uf_autor"),
    ),
    Ferramenta(
        "manifestar_recebido",
        "ESCRITA: registra a manifestação do destinatário (ciência, confirmação, desconhecimento, não "
        "realizada) de uma NF-e recebida no Ambiente Nacional. Tem efeito fiscal.",
        "POST",
        "/v2/recebidos/{chave}/manifestacao",
        {
            "chave": CHAVE,
            "tipo": {
                "type": "string",
                "enum": ["ciencia", "confirmacao", "desconhecimento", "nao_realizada"],
            },
            "justificativa": {"type": "string", "maxLength": 255},
        },
        ("chave", "tipo"),
        ("chave",),
        ("tipo", "justificativa"),
    ),
)
POR_NOME: Final = {ferramenta.nome: ferramenta for ferramenta in FERRAMENTAS}
