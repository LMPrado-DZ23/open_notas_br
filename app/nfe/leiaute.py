"""Modelo de conteúdo da NF-e 4.00 lido do XSD oficial, e o montador genérico que o usa.

**Fonte única: o XSD.** Ordem dos grupos, obrigatoriedade (`minOccurs`), repetição (`maxOccurs`), escolhas
(`xs:choice`), sequências opcionais aninhadas, enumerações, padrões (`xs:pattern`) e tamanhos
(`minLength`/`maxLength`) vêm de `leiauteNFe_v4.00.xsd` + `tiposBasico_v4.00.xsd` +
`DFeTiposBasicos_v1.00.xsd` (pacote PL 010i v1.03, os mesmos arquivos que `app.nfe.validacao` usa para validar o
XML assinado). Nenhuma lista de tags, de CST por grupo ou de ordem é escrita à mão neste módulo: quem
precisa de um domínio (por exemplo, os CST aceitos pelo grupo `ICMS40`) pergunta a `enumeracao()`.

O que o módulo oferece:

- `elemento(caminho)` — o nó do leiaute (`"det/imposto/ICMS/ICMS10"`, a partir de `infNFe`);
- `conferir(elemento, dados)` — divergências entre um conjunto de dados e o modelo do grupo: campo que o
  grupo não tem, obrigatório ausente (respeitando sequências opcionais "tudo ou nada"), duas alternativas de
  uma mesma escolha, repetição acima do máximo e valor que não cabe no tipo simples;
- `montar(pai, elemento, dados)` — escreve o grupo na ordem do XSD.

`dados` é um mapeamento `tag -> valor`: texto (`str`), número (`Decimal`, formatado com as casas que o tipo
aceita, **sem arredondar**), outro mapeamento (grupo filho) ou lista (tag repetida). Chave iniciada por `@`
é atributo (`{"@nItem": "1"}`).

O XSD não diz o significado das regras de negócio (MOC 7.0, Anexo I, seção 4): essas ficam em quem chama.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

from app.core.schemas import raiz_schemas

XS = "{http://www.w3.org/2001/XMLSchema}"
#: Os três arquivos que definem o conteúdo de `infNFe` (o `nfe_v4.00.xsd` só inclui o leiaute).
ARQUIVOS = ("leiauteNFe_v4.00.xsd", "tiposBasico_v4.00.xsd", "DFeTiposBasicos_v1.00.xsd")
#: Maior número de casas decimais tentado ao formatar um número para um tipo do leiaute (`TDec_1110v`).
MAX_CASAS = 10


@dataclass(frozen=True, slots=True)
class TipoSimples:
    """Restrições de um tipo simples, já com toda a cadeia de derivação (`restriction base=...`)."""

    nome: str
    enumeracao: frozenset[str] | None
    #: Um item por passo de derivação: dentro do passo os padrões são alternativos (OU); entre passos, todos
    #: valem (E) — regra do XSD 1.0 para `xs:pattern`.
    padroes: tuple[tuple[re.Pattern[str], ...], ...]
    tamanho_minimo: int | None
    tamanho_maximo: int | None
    #: Derivado de `xs:base64Binary`: o tamanho conta os **octetos** decodificados, não os caracteres (XSD 1.0,
    #: parte 2, §4.3.1). É o caso do `hashCSRT` (`length 20`: 20 bytes do SHA-1, 28 caracteres em base64).
    binario: bool = False

    def _tamanho(self, texto: str) -> int | None:
        if not self.binario:
            return len(texto)
        try:
            return len(base64.b64decode(texto, validate=True))
        except ValueError:  # `binascii.Error` (alfabeto/padding) e texto fora do ASCII
            return None

    def aceita(self, texto: str) -> bool:
        if self.enumeracao is not None and texto not in self.enumeracao:
            return False
        tamanho = self._tamanho(texto)
        if tamanho is None:
            return False
        if self.tamanho_minimo is not None and tamanho < self.tamanho_minimo:
            return False
        if self.tamanho_maximo is not None and tamanho > self.tamanho_maximo:
            return False
        return all(any(p.fullmatch(texto) for p in passo) for passo in self.padroes)


@dataclass(frozen=True, slots=True)
class Grupo:
    """`xs:sequence` (escolha=False) ou `xs:choice` (escolha=True)."""

    escolha: bool
    minimo: int
    maximo: int | None
    itens: tuple[Elemento | Grupo, ...]
    #: Elementos filhos diretos, atravessando sequências e escolhas aninhadas, e os nomes deles. Guardados aqui porque a
    #: conferência os lê a cada item da nota, e o leiaute não muda.
    elementos: tuple[Elemento, ...] = field(init=False, repr=False, compare=False)
    nomes: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        elementos: list[Elemento] = []
        for item in self.itens:
            elementos.extend((item,) if isinstance(item, Elemento) else item.elementos)
        object.__setattr__(self, "elementos", tuple(elementos))
        object.__setattr__(self, "nomes", frozenset(e.nome for e in elementos))


@dataclass(frozen=True, slots=True)
class Elemento:
    nome: str
    minimo: int
    maximo: int | None
    #: Preenchido quando o elemento tem conteúdo de texto.
    simples: TipoSimples | None
    #: Preenchido quando o elemento é um grupo (tipo complexo).
    conteudo: Grupo | None
    atributos: tuple[str, ...] = ()


Particula = Elemento | Grupo


@dataclass(frozen=True, slots=True)
class Divergencia:
    """Uma diferença entre os dados e o leiaute. `caminho` usa `/` e `[n]` (1-based) para repetições."""

    caminho: str
    problema: str
    detalhe: str


TEXTO_LIVRE = TipoSimples("xs:string", None, (), None, None)
SEM_UNIDADE = "campo numérico do leiaute exige valor com sufixo de unidade (_cents, _ppm ou _dec)"


def numerico(tipo: TipoSimples) -> bool:
    """Tipo decimal do leiaute (`TDec_1302`, `TDec1302RTC`, ...): o valor tem de chegar como número.

    Texto num campo assim escaparia da totalização (que só soma números) e iria para o XML do mesmo jeito.
    """
    return tipo.nome.startswith("TDec")


def sem_unidade(alvo: Elemento, dados: Mapping[str, object], *, onde: str = "") -> list[str]:
    """Caminhos das folhas numéricas do XSD em `dados` cujo valor não é número (só isso é conferido)."""
    achados: list[str] = []
    filhos_por_nome = {f.nome: f for f in filhos(alvo.conteudo)}
    for chave, valor in dados.items():
        filho = filhos_por_nome.get(chave)
        if filho is None:
            continue
        caminho = f"{onde}/{chave}" if onde else chave
        for ocorrencia in _lista(valor):
            if isinstance(ocorrencia, Mapping):
                achados += sem_unidade(filho, ocorrencia, onde=caminho)
            elif (
                filho.simples is not None
                and numerico(filho.simples)
                and not isinstance(ocorrencia, Decimal)
            ):
                achados.append(caminho)
    return achados


def _minimo(no: etree._Element) -> int:
    return int(no.get("minOccurs", "1"))


def _maximo(no: etree._Element) -> int | None:
    valor = no.get("maxOccurs", "1")
    return None if valor == "unbounded" else int(valor)


class _Leitor:
    """Constrói o modelo a partir dos três XSD. Uma instância por carga (o resultado fica em cache)."""

    def __init__(self, base: Path) -> None:
        self.tipos: dict[str, etree._Element] = {}
        for arquivo in ARQUIVOS:
            raiz = etree.parse(str(base / arquivo)).getroot()
            for filho in raiz:
                nome = filho.get("name")
                if nome and filho.tag in (f"{XS}complexType", f"{XS}simpleType"):
                    self.tipos[nome] = filho
        self._simples: dict[str, TipoSimples] = {}

    def tipo_simples(self, no: etree._Element, nome: str) -> TipoSimples:
        restricao = no.find(f"{XS}restriction")
        # Todo tipo simples do leiaute 4.00 é `xs:restriction` (nenhum `xs:list` nem `xs:union`).
        assert restricao is not None, nome
        base = restricao.get("base", "")
        herdado = (
            self.simples_nomeado(base)
            if base in self.tipos
            else TipoSimples(base, None, (), None, None)
        )
        enumeracao = frozenset(e.get("value", "") for e in restricao.findall(f"{XS}enumeration"))
        padroes = tuple(re.compile(p.get("value", "")) for p in restricao.findall(f"{XS}pattern"))

        def faceta(tag: str, anterior: int | None) -> int | None:
            achado = restricao.find(f"{XS}{tag}")
            return int(achado.get("value", "0")) if achado is not None else anterior

        tamanho = restricao.find(f"{XS}length")
        minimo = faceta("minLength", herdado.tamanho_minimo)
        maximo = faceta("maxLength", herdado.tamanho_maximo)
        if tamanho is not None:
            minimo = maximo = int(tamanho.get("value", "0"))
        return TipoSimples(
            nome=nome,
            enumeracao=enumeracao or herdado.enumeracao,
            padroes=herdado.padroes + ((padroes,) if padroes else ()),
            tamanho_minimo=minimo,
            tamanho_maximo=maximo,
            binario=herdado.binario or base == "xs:base64Binary",
        )

    def simples_nomeado(self, nome: str) -> TipoSimples:
        if nome not in self._simples:
            self._simples[nome] = self.tipo_simples(self.tipos[nome], nome)
        return self._simples[nome]

    def grupo(self, no: etree._Element) -> Grupo:
        itens: list[Particula] = []
        for filho in no:
            if filho.tag == f"{XS}element":
                itens.append(self.elemento(filho))
            elif filho.tag in (f"{XS}sequence", f"{XS}choice"):
                itens.append(self.grupo(filho))
        return Grupo(
            escolha=no.tag == f"{XS}choice",
            minimo=_minimo(no),
            maximo=_maximo(no),
            itens=tuple(itens),
        )

    def complexo(self, no: etree._Element) -> tuple[Grupo, tuple[str, ...]]:
        atributos = tuple(a.get("name", "") for a in no.findall(f"{XS}attribute"))
        modelo = next(
            (f for f in no if f.tag in (f"{XS}sequence", f"{XS}choice")),
            None,
        )
        conteudo = self.grupo(modelo) if modelo is not None else Grupo(False, 1, 1, ())
        return conteudo, atributos

    def elemento(self, no: etree._Element) -> Elemento:
        nome = no.get("name") or no.get("ref", "").rpartition(":")[2]
        minimo = _minimo(no)
        maximo = _maximo(no)
        complexo = no.find(f"{XS}complexType")
        simples = no.find(f"{XS}simpleType")
        tipo = no.get("type", "")
        if complexo is None and tipo in self.tipos and self.tipos[tipo].tag == f"{XS}complexType":
            complexo = self.tipos[tipo]
        if complexo is not None:
            conteudo, atributos = self.complexo(complexo)
            return Elemento(nome, minimo, maximo, None, conteudo, atributos)
        if simples is not None:
            return Elemento(nome, minimo, maximo, self.tipo_simples(simples, tipo or nome), None)
        if tipo in self.tipos:
            return Elemento(nome, minimo, maximo, self.simples_nomeado(tipo), None)
        return Elemento(nome, minimo, maximo, TipoSimples(tipo, None, (), None, None), None)


@lru_cache(maxsize=1)
def _inf_nfe() -> Elemento:
    leitor = _Leitor(raiz_schemas() / "nfe-4.00")
    tnfe = leitor.tipos["TNFe"]
    inf = next(e for e in tnfe.iter(f"{XS}element") if e.get("name") == "infNFe")
    return leitor.elemento(inf)


def filhos(grupo: Grupo | None) -> tuple[Elemento, ...]:
    """Elementos filhos diretos, atravessando sequências e escolhas aninhadas."""
    return grupo.elementos if grupo is not None else ()


@lru_cache(maxsize=512)
def elemento(caminho: str) -> Elemento:
    """Nó do leiaute a partir de `infNFe` (`"det/imposto/ICMS"`). `KeyError` se o caminho não existe."""
    atual = _inf_nfe()
    for parte in (p for p in caminho.split("/") if p):
        proximo = next((f for f in filhos(atual.conteudo) if f.nome == parte), None)
        if proximo is None:
            raise KeyError(f"{caminho}: {parte!r} não existe no leiaute 4.00")
        atual = proximo
    return atual


def enumeracao(caminho: str) -> frozenset[str]:
    """Valores aceitos por um campo de texto do leiaute (vazio quando o tipo não enumera)."""
    simples = elemento(caminho).simples
    return (simples.enumeracao if simples is not None else None) or frozenset()


def formatar(valor: object, tipo: TipoSimples) -> str | None:
    """Texto do valor para o tipo, ou `None` se o valor não cabe nele **sem arredondar**.

    `Decimal` é tentado primeiro com as próprias casas (centavos chegam com 2, percentuais com 4) e depois
    com 0 a `MAX_CASAS` casas, só quando a troca de casas é exata. Ex.: `Decimal("4.0000")` em `pICMSInter`
    (enumeração `4.00`, `7.00`, `12.00`) sai `4.00`; `Decimal("12.3456")` num tipo de 2 casas não cabe.
    """
    if not isinstance(valor, Decimal):
        texto = str(valor)
        return texto if tipo.aceita(texto) else None
    preferidas = max(0, -int(valor.as_tuple().exponent))
    for casas in (preferidas, *range(MAX_CASAS + 1)):
        exato = valor.quantize(Decimal(1).scaleb(-casas))
        if exato != valor:
            continue
        texto = f"{exato:.{casas}f}"
        if tipo.aceita(texto):
            return texto
    return None


# ----------------------------------------------------------------------------------- conferência


def _presente(particula: Particula, dados: Mapping[str, object]) -> bool:
    if isinstance(particula, Elemento):
        return particula.nome in dados
    return not particula.nomes.isdisjoint(dados)


def _pode_ficar_vazio(particula: Particula) -> bool:
    if isinstance(particula, Elemento):
        return particula.minimo == 0
    if particula.minimo == 0:
        return True
    if particula.escolha:
        return any(_pode_ficar_vazio(item) for item in particula.itens)
    return all(_pode_ficar_vazio(item) for item in particula.itens)


def _nomes(particula: Particula | None) -> frozenset[str]:
    if isinstance(particula, Elemento):
        return frozenset((particula.nome,))
    return particula.nomes if particula is not None else frozenset()


def _rotulo(particula: Particula) -> str:
    if isinstance(particula, Elemento):
        return particula.nome
    return " | ".join(e.nome for e in particula.elementos)


def _lista(valor: object) -> list[object]:
    return list(valor) if isinstance(valor, list | tuple) else [valor]


def _alternativas(escolha: Grupo, dados: Mapping[str, object]) -> list[Particula]:
    """Alternativas de uma escolha com dados. Quando uma tag aparece em mais de uma alternativa (o `IPI` está
    nos dois ramos de `imposto`), vence a primeira que contém **todas** as tags informadas; sobra mais de uma
    só se nenhuma as contém — e aí é conflito de verdade."""
    presentes = [item for item in escolha.itens if _presente(item, dados)]
    if len(presentes) <= 1:
        return presentes
    usadas = {nome for item in presentes for nome in _nomes(item) if nome in dados}
    cobrem = [item for item in presentes if usadas <= _nomes(item)]
    return cobrem[:1] or presentes


def _conferir_elemento(alvo: Elemento, valor: object, onde: str, erros: list[Divergencia]) -> None:
    ocorrencias = _lista(valor)
    if not ocorrencias:
        erros.append(Divergencia(onde, "ausente", "lista vazia"))
    if alvo.maximo is not None and len(ocorrencias) > alvo.maximo:
        erros.append(Divergencia(onde, "excesso", f"no máximo {alvo.maximo} ocorrência(s)"))
    for indice, ocorrencia in enumerate(ocorrencias, start=1):
        caminho = onde if len(ocorrencias) == 1 else f"{onde}[{indice}]"
        if alvo.conteudo is not None:
            if not isinstance(ocorrencia, Mapping):
                erros.append(Divergencia(caminho, "formato", "esperado um grupo"))
                continue
            erros.extend(conferir(alvo, ocorrencia, onde=caminho))
            continue
        tipo = alvo.simples or TEXTO_LIVRE
        if numerico(tipo) and not isinstance(ocorrencia, Decimal | Mapping):
            erros.append(Divergencia(caminho, "unidade", SEM_UNIDADE))
            continue
        if isinstance(ocorrencia, Mapping) or formatar(ocorrencia, tipo) is None:
            erros.append(
                Divergencia(
                    caminho,
                    "formato",
                    f"valor {ocorrencia!r} não atende ao tipo {tipo.nome} do leiaute",
                )
            )


def _verificar(
    particula: Particula,
    dados: Mapping[str, object],
    onde: str,
    exigido: bool,
    erros: list[Divergencia],
) -> None:
    if isinstance(particula, Elemento):
        caminho = f"{onde}/{particula.nome}" if onde else particula.nome
        if particula.nome not in dados:
            if exigido and particula.minimo > 0:
                erros.append(Divergencia(caminho, "ausente", "obrigatório no leiaute"))
            return
        _conferir_elemento(particula, dados[particula.nome], caminho, erros)
        return
    ativo = (exigido and particula.minimo > 0) or _presente(particula, dados)
    if not particula.escolha:
        for item in particula.itens:
            _verificar(item, dados, onde, ativo, erros)
        return
    presentes = _alternativas(particula, dados)
    if len(presentes) > 1:
        erros.append(
            Divergencia(
                onde or "/",
                "conflito",
                "informe só uma das alternativas: "
                + "; ".join(_rotulo(item) for item in presentes),
            )
        )
        return
    if presentes:
        _verificar(presentes[0], dados, onde, True, erros)
    elif ativo and not _pode_ficar_vazio(particula):
        erros.append(
            Divergencia(
                onde or "/",
                "ausente",
                "informe uma das alternativas: "
                + "; ".join(_rotulo(item) for item in particula.itens),
            )
        )


def conferir(alvo: Elemento, dados: Mapping[str, object], *, onde: str = "") -> list[Divergencia]:
    """Divergências entre `dados` e o conteúdo de `alvo` (vazia = cabe no leiaute)."""
    erros: list[Divergencia] = []
    conhecidos = _nomes(alvo.conteudo)
    for chave in dados:
        if chave.startswith("@"):
            if chave[1:] not in alvo.atributos:
                erros.append(Divergencia(f"{onde}/{chave}", "desconhecido", "atributo inexistente"))
        elif chave not in conhecidos:
            caminho = f"{onde}/{chave}" if onde else chave
            erros.append(
                Divergencia(caminho, "desconhecido", f"o grupo {alvo.nome} não tem {chave}")
            )
    if alvo.conteudo is not None:
        _verificar(alvo.conteudo, dados, onde, True, erros)
    return erros


# ----------------------------------------------------------------------------------- montagem


def _escrever(
    pai: etree._Element, particula: Particula, dados: Mapping[str, object], ns: str
) -> None:
    if isinstance(particula, Grupo):
        itens = _alternativas(particula, dados) if particula.escolha else particula.itens
        for item in itens:
            _escrever(pai, item, dados, ns)
        return
    if particula.nome not in dados:
        return
    for ocorrencia in _lista(dados[particula.nome]):
        if particula.conteudo is not None:
            assert isinstance(ocorrencia, Mapping)  # garantido por conferir()
            montar(pai, particula, ocorrencia, ns=ns)
            continue
        texto = formatar(ocorrencia, particula.simples or TEXTO_LIVRE)
        # Sem `conferir()` antes (caminho do contrato v1), o valor fora do tipo vai como veio: quem recusa é
        # a validação no XSD oficial, como antes deste montador existir.
        etree.SubElement(pai, f"{ns}{particula.nome}").text = (
            texto if texto is not None else str(ocorrencia)
        )


def montar(
    pai: etree._Element, alvo: Elemento, dados: Mapping[str, object], *, ns: str
) -> etree._Element:
    """Escreve `alvo` sob `pai` com os filhos na ordem do XSD (rode `conferir()` antes para recusar cedo)."""
    no = etree.SubElement(pai, f"{ns}{alvo.nome}")
    for chave, valor in dados.items():
        if chave.startswith("@"):
            no.set(chave[1:], str(valor))
    if alvo.conteudo is not None:
        _escrever(no, alvo.conteudo, dados, ns)
    return no


@lru_cache(maxsize=32)
def _codigos_por_grupo(pai: str, campo: str) -> tuple[tuple[str, frozenset[str]], ...]:
    """Cada grupo filho de `pai` que tem `campo`, na ordem do XSD, com os códigos que o campo aceita."""
    return tuple(
        (f.nome, enumeracao(f"{pai}/{f.nome}/{campo}"))
        for f in filhos(elemento(pai).conteudo)
        if campo in _nomes(f.conteudo)
    )


def escolher_grupo(
    pai: str, campo: str, codigo: str, tags: Sequence[str]
) -> tuple[str | None, tuple[str, ...]]:
    """Grupo filho de `pai` cujo `campo` enumera `codigo` (ex.: `ICMS`, `CST`, `"10"`).

    Devolve `(grupo, candidatos)`. Quando mais de um grupo aceita o código (CST 10 está em `ICMS10` e em
    `ICMSPart`; CST 41 em `ICMS40` e `ICMSST`), vence o primeiro, na ordem do XSD, que tem **todas** as tags
    informadas; se nenhum tem, o primeiro candidato (a conferência aponta as tags que sobram). `None` quando
    nenhum grupo aceita o código.
    """
    candidatos = tuple(
        nome for nome, codigos in _codigos_por_grupo(pai, campo) if codigo in codigos
    )
    if not candidatos:
        return None, candidatos
    for nome in candidatos:
        if set(tags) <= _nomes(elemento(f"{pai}/{nome}").conteudo):
            return nome, candidatos
    return candidatos[0], candidatos


__all__ = [
    "Divergencia",
    "Elemento",
    "Grupo",
    "TipoSimples",
    "conferir",
    "elemento",
    "enumeracao",
    "escolher_grupo",
    "filhos",
    "formatar",
    "montar",
]
