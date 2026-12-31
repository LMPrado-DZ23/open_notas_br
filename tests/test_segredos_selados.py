"""O inventário dos segredos selados está completo, e todo uso da chave-mestra fora de envelope é conhecido."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import app.db.models  # noqa: F401 - registra todos os modelos
import pytest
from app.db.base import Base
from app.segredos_selados import INVENTARIO
from sqlalchemy import LargeBinary

RAIZ = Path(__file__).resolve().parents[1]
NO_INVENTARIO = {f"{s.tabela}.{coluna}" for s in INVENTARIO for coluna in s.colunas}

#: Coluna binária que não é envelope, com o motivo.
NAO_SELADAS = {
    "auditoria_eventos.sal": "sal aleatório do compromisso pessoal (ADR 0041)",
    "exportacao_partes.dados": "pedaço do ZIP exportado",
    "logos_emitente.imagem": "logo regravada, impressa no documento",
}
_NOME_DE_SELADA = re.compile(r"selad|criptograf|cifrad|encrypt|envelope|segredo|secret")
#: Nome parecido, conteúdo que não é segredo.
_SO_NOME = {
    "tenants.webhook_secret_rotacionado_em": "data da rotação do segredo",
    "consumidores.webhook_secret_rotacionado_em": "data da rotação do segredo",
}

#: Onde `app/` sela e em que coluna o envelope vai parar.
SELAGENS = {
    ("app/api/v1/responsavel_tecnico.py", "gravar_csrt"): {"csrt_tenant.csrt_selado"},
    ("app/api/v2/credenciais.py", "gravar_csc"): {"credenciais_nfce.csc_selado"},
    ("app/api/v2/credenciais.py", "gravar_transportador"): {
        "credenciais_transportador.numero_selado"
    },
    ("app/certificates/service.py", "registrar"): {"tenant_certificates.pfx_selado"},
    ("app/frete/service.py", "salvar"): {
        "frete_credenciais.access_token_selado",
        "frete_credenciais.refresh_token_selado",
    },
    ("app/api/v1/integra_contador.py", "gravar_credencial"): {
        "integra_contador_credenciais.credencial_selada"
    },
    ("app/integra_contador/servico.py", "autenticar_procurador"): {
        "integra_contador_procuradores.token_selado"
    },
    ("app/nfse/credenciais.py", "salvar"): {
        "credenciais_municipais.usuario_ws_criptografado",
        "credenciais_municipais.senha_ws_criptografada",
        "credenciais_municipais.token_ws_criptografado",
    },
    ("app/tenants/service.py", "novo_segredo_de_webhook"): {"tenants.webhook_secret_selado"},
    ("app/webhooks/service.py", "configurar_endpoint"): {
        "tenants.webhook_secret_selado",
        "tenants.webhook_secret_anterior_selado",
        "consumidores.webhook_secret_selado",
        "consumidores.webhook_secret_anterior_selado",
    },
}
#: O próprio cofre, e funções que só repassam o envelope a quem chama; quem chama está acima.
REPASSAM = {
    ("app/certificates/cofre.py", "selar_pfx"),
    ("app/core/vault.py", "selar"),
    ("app/integra_contador/servico.py", "selar_credencial"),
    ("app/core/crypto.py", "selar"),
    ("app/core/crypto.py", "abrir"),
}
_SELAR = {"selar", "selar_pfx", "selar_credencial", "encrypt", "AESGCM", "Fernet"}

#: Uso da chave-mestra. Envelope é da rotação; o resto está em `docs/OPERACAO.md` §5.2, com o que o operador faz.
CHAVE_MESTRA = {
    ("app/certificates/service.py", "registrar"): "envelope",
    ("app/certificates/service.py", "abrir_em_memoria"): "envelope",
    ("app/core/vault.py", "obter_cofre"): "envelope",
    ("app/webhooks/service.py", "_cofre"): "envelope",
    ("app/frete/service.py", "_chave"): "envelope e assinatura do `state` do OAuth do frete",
    (
        "app/core/auditoria_cadeia.py",
        "_derivada",
    ): "HMAC da trilha de auditoria e resumo da chave do chamador",
    ("app/main.py", "lifespan"): "só confere que existe",
    ("app/worker/main.py", "ao_iniciar"): "só confere que existe",
}


def _colunas() -> dict[str, object]:
    return {f"{t.name}.{c.name}": c.type for t in Base.metadata.tables.values() for c in t.columns}


def _usos(nomes: set[str]) -> set[tuple[str, str]]:
    """`(arquivo, função)` de cada uso em `app/` de um dos `nomes`, chamado ali ou passado adiante."""
    achadas = set()
    for arquivo in sorted((RAIZ / "app").rglob("*.py")):
        relativo = arquivo.relative_to(RAIZ).as_posix()
        pilha: list[tuple[ast.AST, str]] = [
            (ast.parse(arquivo.read_text(encoding="utf-8")), "<módulo>")
        ]
        while pilha:
            no, funcao = pilha.pop()
            if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
                funcao = no.name
            nome = no.attr if isinstance(no, ast.Attribute) else getattr(no, "id", "")
            if nome in nomes:
                achadas.add((relativo, funcao))
            pilha.extend((filho, funcao) for filho in ast.iter_child_nodes(no))
    return achadas


def test_toda_coluna_binaria_ou_com_nome_de_selada_esta_no_inventario() -> None:
    colunas = _colunas()
    candidatas = {
        nome
        for nome, tipo in colunas.items()
        if isinstance(tipo, LargeBinary) or _NOME_DE_SELADA.search(nome.split(".")[1])
    }
    assert candidatas - NO_INVENTARIO - set(NAO_SELADAS) - set(_SO_NOME) == set()
    # As exceções e o inventário existem de verdade: nome velho não esconde coluna nova.
    assert NO_INVENTARIO | set(NAO_SELADAS) | set(_SO_NOME) <= set(colunas)
    assert len(NO_INVENTARIO) == sum(len(s.colunas) for s in INVENTARIO)


def test_toda_selagem_em_app_vai_para_coluna_do_inventario() -> None:
    """Pega o envelope que o nome da coluna não revela (JSON, coluna com outro nome)."""
    assert _usos(_SELAR) == set(SELAGENS) | REPASSAM
    # `senha_selada` só existe em linha antiga: nada a grava.
    assert set().union(*SELAGENS.values()) == NO_INVENTARIO - {"tenant_certificates.senha_selada"}


def test_todo_uso_da_chave_mestra_e_conhecido() -> None:
    assert _usos({"master_key"}) == set(CHAVE_MESTRA)


@pytest.mark.parametrize("selado", INVENTARIO, ids=lambda s: s.tabela)
def test_toda_tabela_do_inventario_tem_o_que_a_rotacao_usa(selado) -> None:
    assert {"id", "updated_at"} <= set(selado.modelo.__table__.columns.keys())
