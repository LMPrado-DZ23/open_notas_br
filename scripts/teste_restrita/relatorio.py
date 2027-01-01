"""Relatório do roteiro em Markdown e JSON, sem dado que identifique a empresa, o cliente ou a nota."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.nfse.constants import FUSO_BR

RAIZ = Path(__file__).resolve().parents[2]
#: XML, PDF, respostas e relatórios ficam só aqui; a pasta está no `.gitignore`.
PASTA = RAIZ / "teste-restrita-local"
OCULTO = "[oculto]"
#: CPF, CNPJ (também o alfanumérico), chave, `Id` de DPS e de evento, com ou sem pontuação.
_IDENTIFICADORES = re.compile(
    r"\b(?:DPS|NFS|PRE)?[0-9A-Z]{2}[0-9A-Z./-]{8,}[0-9]{2}\b|\b[0-9]{3}\.?[0-9]{3}\.?[0-9]{3}-?[0-9]{2}\b"
)


@dataclass(frozen=True, slots=True)
class Etapa:
    nome: str
    quando: str
    resultado: str
    codigo: str
    leiaute: str
    detalhe: str


@dataclass(slots=True)
class Relatorio:
    modo: str
    versao_do_motor: str
    segredos: set[str] = field(default_factory=set, repr=False)
    etapas: list[Etapa] = field(default_factory=list)

    def esconder(self, *valores: str | None) -> None:
        """Textos que nunca podem sair no relatório nem na tela (CNPJ, nomes, inscrição)."""
        self.segredos.update(valor for valor in valores if valor and valor.strip())

    def mascarar(self, texto: str) -> str:
        for segredo in sorted(self.segredos, key=len, reverse=True):
            # Entre não alfanuméricos: a inscrição "12" não pode apagar o "12" de "1200".
            padrao = rf"(?<![^\W_]){re.escape(segredo)}(?![^\W_])"
            texto = re.sub(padrao, OCULTO, texto, flags=re.IGNORECASE)
        return _IDENTIFICADORES.sub(OCULTO, texto)

    def anotar(
        self, nome: str, resultado: str, *, codigo: str = "", leiaute: str = "", detalhe: str = ""
    ) -> Etapa:
        quando = datetime.now(FUSO_BR).isoformat(timespec="seconds")
        etapa = Etapa(
            nome, quando, resultado, self.mascarar(codigo), leiaute, self.mascarar(detalhe)
        )
        self.etapas.append(etapa)
        return etapa

    @property
    def resultado(self) -> str:
        return "REPROVADO" if any(e.resultado == "FALHOU" for e in self.etapas) else "APROVADO"

    def gravar(self, pasta: Path) -> Path:
        dados = {
            "modo": self.modo,
            "resultado": self.resultado,
            "versao_do_motor": self.versao_do_motor,
            "etapas": [asdict(etapa) for etapa in self.etapas],
        }
        (pasta / "relatorio.json").write_text(
            json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        linhas = [
            f"# Teste da NFS-e nacional: {self.modo}",
            "",
            f"Resultado: **{self.resultado}**. Versão do motor: `{self.versao_do_motor}`.",
            "",
            "| Etapa | Data e hora | Resultado | Código | Leiaute | Detalhe |",
            "|---|---|---|---|---|---|",
        ]
        for e in self.etapas:
            celulas = (e.nome, e.quando, e.resultado, e.codigo, e.leiaute, e.detalhe)
            limpas = (" ".join(c.replace("|", "/").split()) or "-" for c in celulas)
            linhas.append(f"| {' | '.join(limpas)} |")
        destino = pasta / "relatorio.md"
        destino.write_text("\n".join(linhas) + "\n", encoding="utf-8")
        return destino


def versao_do_motor() -> str:
    """SHA do código que rodou; a marca avisa que havia alteração fora do commit."""

    def git(*argumentos: str) -> str:
        return subprocess.run(
            ["git", "-C", str(RAIZ), *argumentos], capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        sha = git("rev-parse", "HEAD")
        return f"{sha} (com alterações locais)" if git("status", "--porcelain") else sha
    except (OSError, subprocess.CalledProcessError):
        return "desconhecida"


def nova_pasta(modo: str) -> Path:
    pasta = PASTA / f"{datetime.now(FUSO_BR):%Y%m%d-%H%M%S-%f}-{modo}"
    pasta.mkdir(parents=True)
    return pasta
