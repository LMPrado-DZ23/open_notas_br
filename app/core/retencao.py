"""Retenção de documento fiscal: por quanto tempo, e por quê — com a fonte citada.

A pergunta "posso apagar este XML?" tem resposta **legal**, não técnica. Este módulo responde com o prazo e o
dispositivo, para o código não inventar número.

**O que a fonte diz (lida do arquivo, não de memória):**

- **Ajuste SINIEF 07/05**, cláusula quarta, § 3º, II: a chave de acesso "identifica de forma única, pelo **prazo
  decadencial estabelecido pela legislação tributária**, uma NF-e…". O ajuste **não fixa o número** — remete à lei.
- **CTN (Lei 5.172/1966), art. 173**: "O direito de a Fazenda Pública constituir o crédito tributário extingue-se
  após **5 (cinco) anos**…".
- **CTN, art. 195**: não há disposição que limite o direito da Fazenda de examinar "livros, arquivos, documentos".

Logo o prazo é **5 anos**, contados de forma **conservadora**: até 1º de janeiro do ano seguinte ao quinto ano
posterior à emissão. A escolha é conservadora de propósito — apagar um dia cedo demais é pior que guardar um ano a
mais, e o custo de guardar é disco.

Isto é política **fiscal**, e vale acima de qualquer pedido de eliminação (LGPD): dado pessoal em documento fiscal
tem base legal de guarda, e a eliminação é recusada enquanto o prazo correr — com o motivo escrito, não com erro
genérico.
"""

from __future__ import annotations

from datetime import date

from app.core.fiscal import hoje_em_brasilia

#: Fonte do prazo. Caminho relativo à raiz do repositório, registrado em `sources/manifest.yaml`.
ARQUIVO_CTN = "sources/oficiais/insumos-2026-12-03/legislacao/ctn-l5172-compilado.htm"
#: Hash do conteúdo com fim de linha **normalizado** (`\\r\\n` -> `\\n`).
#:
#: O arquivo foi salvo com CRLF (é o que o Planalto entrega) e o git reescreve o fim de linha no checkout: comparar o
#: byte cru passaria aqui e falharia no CI — foi o que aconteceu com a LC 214/2025. Normalizar compara **conteúdo**.
SHA256_CTN = "2f28b149c4bb5b1ae40d7ba31a0e90b5e9fca1cf95768b374b5d09f67d805f25"
ARQUIVO_AJUSTE = "sources/oficiais/insumos-2026-12-03/legislacao/ajuste-sinief-07-2005-NFe.htm"

#: `CTN art. 173`: o direito de constituir o crédito extingue-se após 5 anos.
PRAZO_DECADENCIAL_ANOS = 5
DISPOSITIVO = "CTN art. 173 (Lei 5.172/1966) c/c Ajuste SINIEF 07/05, cláusula quarta, § 3º, II"


def data_limite_guarda(emitido_em: date) -> date:
    """Primeiro dia em que o documento **pode** ser eliminado, na leitura conservadora.

    Emissão em 2026 → guarda até 01/01/2032 (2026 + 5 = 2031; o exercício seguinte começa em 2032). Guardar um
    exercício a mais é barato; apagar antes do prazo é infração.
    """
    return date(emitido_em.year + PRAZO_DECADENCIAL_ANOS + 1, 1, 1)


def deve_guardar(emitido_em: date, *, hoje: date | None = None) -> bool:
    """`True` enquanto o prazo decadencial corre — ou seja, enquanto o documento não pode ser eliminado."""
    referencia = hoje or hoje_em_brasilia()
    return referencia < data_limite_guarda(emitido_em)


def pode_eliminar(emitido_em: date, *, hoje: date | None = None) -> bool:
    """O contrário de `deve_guardar`, com o mesmo critério."""
    return not deve_guardar(emitido_em, hoje=hoje)


def motivo_da_recusa(emitido_em: date) -> str:
    """Texto para a resposta de eliminação recusada. Cita o dispositivo: o cliente precisa saber por quê."""
    return (
        f"documento fiscal de {emitido_em.isoformat()} está no prazo de guarda legal "
        f"({DISPOSITIVO}): pode ser eliminado a partir de {data_limite_guarda(emitido_em).isoformat()}"
    )


def sha256_ctn() -> str:
    """SHA-256 do CTN com fim de linha normalizado — é o valor de `SHA256_CTN`."""
    import hashlib
    from pathlib import Path as _Path

    bruto = _Path(ARQUIVO_CTN).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(bruto).hexdigest()


__all__ = [
    "ARQUIVO_AJUSTE",
    "ARQUIVO_CTN",
    "DISPOSITIVO",
    "PRAZO_DECADENCIAL_ANOS",
    "SHA256_CTN",
    "data_limite_guarda",
    "deve_guardar",
    "motivo_da_recusa",
    "pode_eliminar",
    "sha256_ctn",
]
