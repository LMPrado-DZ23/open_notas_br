"""Relatório do roteiro em Markdown e JSON, sem dado que identifique a empresa, o cliente ou a nota."""

from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.nfse.constants import FUSO_BR

RAIZ = Path(__file__).resolve().parents[2]
#: XML, PDF, respostas e relatórios ficam só aqui; a pasta está no `.gitignore`.
PASTA = RAIZ / "teste-restrita-local"
OCULTO = "[oculto]"
#: CPF, CNPJ (também o alfanumérico), chave, `Id` de DPS e de evento: com pontuação, espaço ou letras coladas.
_IDENTIFICADORES = re.compile(
    r"""
    \b\d{4}\s(?:[0-9A-Z]{4}\s){9,}[0-9A-Z]{2,4}\b                                  # chave em grupos de quatro
    | \b[0-9A-Z]{2}[0-9A-Z./-]{8,}[0-9]{2}\b                                      # sem espaço no meio
    | (?<!\d)\d(?:[\s./-]{0,3}\d){10,}                                        # 11 dígitos ou mais, separados ou não
    | \b[0-9A-Z]{2}\s[0-9A-Z]{3}\s[0-9A-Z]{3}\s?[/\s]\s?[0-9A-Z]{4}[\s-]\d{2}\b  # CNPJ alfanumérico com espaços
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _sem_acento(texto: str) -> str:
    """Um caractere para cada caractere: as posições valem no texto original."""
    return "".join(unicodedata.normalize("NFD", letra)[0] for letra in texto)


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
    #: O que um "APROVADO" deste modo não cobre, dito na mesma linha.
    ressalva: str = ""
    segredos: set[str] = field(default_factory=set, repr=False)
    etapas: list[Etapa] = field(default_factory=list)

    def esconder(self, *valores: str | None) -> None:
        """Textos que nunca podem sair no relatório nem na tela (CNPJ, nomes, inscrição)."""
        self.segredos.update(valor for valor in valores if valor and valor.strip())

    def mascarar(self, texto: str) -> str:
        for segredo in sorted(self.segredos, key=len, reverse=True):
            # O mesmo nome com outro acento, caixa, espaço ou pontuação. As bordas ficam: a inscrição "12" não pode apagar
            # o "12" de "1200".
            partes = [
                re.escape(parte) for parte in re.split(r"[\W_]+", _sem_acento(segredo)) if parte
            ]
            if not partes:
                continue
            padrao = rf"(?<![^\W_]){r'[\W_]*'.join(partes)}(?![^\W_])"
            # A busca é na cópia sem acento, do mesmo tamanho; de trás para a frente, as posições continuam valendo.
            for achado in reversed(list(re.finditer(padrao, _sem_acento(texto), re.IGNORECASE))):
                texto = texto[: achado.start()] + OCULTO + texto[achado.end() :]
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
    def reprovado(self) -> bool:
        return any(etapa.resultado == "FALHOU" for etapa in self.etapas)

    @property
    def resultado(self) -> str:
        return "REPROVADO" if self.reprovado else f"APROVADO{self.ressalva}"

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
