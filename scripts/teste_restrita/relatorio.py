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
#: O que aparece entre os dígitos de um documento: espaço, ponto, barra, hífen e os travessões.
_ENTRE = r"\s./\-\u2010-\u2015\u2212"
#: CPF, CNPJ (também o alfanumérico), chave, `Id` de DPS e de evento: com pontuação, espaço ou letras coladas.
_IDENTIFICADORES = re.compile(
    rf"""
    \b\d{{4}}\s(?:[0-9A-Z]{{4}}\s){{9,}}[0-9A-Z]{{2,4}}\b  # chave em grupos de quatro
    | \b[0-9A-Z]{{2}}[0-9A-Z./\-\u2010-\u2015\u2212]{{8,}}[0-9]{{2}}\b  # sem espaço no meio
    | (?<!\d)\d(?:[{_ENTRE}]{{0,3}}\d){{10,}}  # 11 dígitos ou mais, separados ou não
    | \b[0-9A-Z]{{2}}\s[0-9A-Z]{{3}}\s[0-9A-Z]{{3}}\s?[/\s]\s?[0-9A-Z]{{4}}[\s-]\d{{2}}\b  # CNPJ alfanumérico com espaços
    """,
    re.VERBOSE | re.IGNORECASE,
)
#: Número escondido com menos que isto só some inteiro: "12" não pode apagar "1-2".
_MINIMO_SEPARAVEL = 5


def _sem_acento(texto: str) -> str:
    """Um caractere para cada caractere: as posições valem no texto original."""
    return "".join(unicodedata.normalize("NFD", letra)[0] for letra in texto)


_PALAVRA = re.compile(r"[^\W_]+")


def _separavel(parte: str) -> str:
    """O CEP ou a inscrição que a pessoa digitou sem hífen também some quando volta com ele."""
    if len(parte) < _MINIMO_SEPARAVEL or not any(letra.isdigit() for letra in parte):
        return re.escape(parte)
    return rf"[{_ENTRE}]{{0,2}}".join(map(re.escape, parte))


def _sem_nome_abreviado(nome: str, texto: str) -> str:
    """Esconde "Ana S. Cliente", "A. Silva" e "Ana Cliente" de "Ana Silva Cliente".

    O trecho começa pelo primeiro nome, segue a ordem dos demais, tem duas palavras ou mais e ao menos uma inteira.
    """
    do_nome = _PALAVRA.findall(_sem_acento(nome).lower())
    achadas = list(re.finditer(r"[^\W_]+\.?", _sem_acento(texto)))
    trechos: list[tuple[int, int]] = []
    inicio = 0
    while inicio < len(achadas):
        proxima, atual, fim, inteiras = 0, inicio, 0, 0
        while atual < len(achadas) and (atual == inicio or achadas[atual].start() - fim <= 2):
            palavra = achadas[atual].group()
            candidatas = do_nome[:1] if atual == inicio else do_nome[proxima:]
            casou = next((n for n, c in enumerate(candidatas) if _abrevia(palavra, c)), None)
            if casou is None:
                break
            inteira = palavra.rstrip(".").lower() == candidatas[casou]
            inteiras += inteira and len(candidatas[casou]) > 2
            # O ponto depois da palavra inteira é da frase, não dela.
            fim = achadas[atual].end() - (inteira and palavra.endswith("."))
            proxima += casou + 1
            atual += 1
        if atual - inicio > 1 and inteiras:
            trechos.append((achadas[inicio].start(), fim))
            inicio = atual
        else:
            inicio += 1
    for comeco, fim in reversed(trechos):
        texto = texto[:comeco] + OCULTO + texto[fim:]
    return texto


def _abrevia(palavra: str, inteira: str) -> bool:
    """`S.`, `Sil.`, `S` (maiúsculo) ou a própria `Silva`, para `silva`."""
    curta = palavra.rstrip(".").lower()
    abreviada = palavra.endswith(".") or (len(palavra) == 1 and palavra.isupper())
    return curta == inteira or (abreviada and inteira.startswith(curta))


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
            partes = [_separavel(parte) for parte in _PALAVRA.findall(_sem_acento(segredo))]
            if not partes:
                continue
            padrao = rf"(?<![^\W_]){r'[\W_]*'.join(partes)}(?![^\W_])"
            # A busca é na cópia sem acento, do mesmo tamanho; de trás para a frente, as posições continuam valendo.
            for achado in reversed(list(re.finditer(padrao, _sem_acento(texto), re.IGNORECASE))):
                texto = texto[: achado.start()] + OCULTO + texto[achado.end() :]
            texto = _sem_nome_abreviado(segredo, texto)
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
