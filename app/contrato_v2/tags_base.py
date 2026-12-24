"""Corpo do contrato v2 dos transportes com as tags do leiaute e as unidades da ONB-011 (CT-e, CT-e OS, CT-e
Simplificado e MDF-e), convertido para o pedido que o motor já emite.

O campo tem o nome da tag do XSD mais o sufixo da unidade, como na NF-e, e a anotação `V1` diz onde ele entra no pedido
da rota v1 do documento. A conversão de unidade é a da NF-e (`app.contrato_v2.pedido._valor`): aqui não há outra regra de
dinheiro nem arredondamento, e valor que não cabe nas casas do leiaute é recusado pelo pedido v1, nunca aparado.
Formatos, enumerações e regras do MOC ficam num lugar só (o pedido v1 e o gerador); a recusa do pedido v1 volta com o
caminho da tag que o cliente mandou.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import pairwise
from typing import Any, ClassVar, Literal

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, model_validator

from app.contrato_v2.pedido import REFERENCIA, CalculoIn, _Coletor, _valor
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfse import localidades
from app.rtc import grupos as rtc
from notasbr.chave import codigo_uf

Local = tuple[str | int, ...]


@dataclass(frozen=True, slots=True)
class V1:
    """Onde o campo entra no pedido v1: caminho com ponto a partir do grupo, `/caminho` a partir do documento, ou `""`
    quando o valor é o próprio item da lista (`infPercurso/UFPer`)."""

    campo: str
    #: O `grupo` do ICMS no pedido v1, que no leiaute é o nome da tag.
    grupo: str | None = None
    #: Indicador que no XSD é `1` (ou `0`) e no pedido v1 é booleano.
    indicador: bool = False
    #: Código de município: onde entra o nome, que sai da tabela do IBGE quando o pedido não o traz.
    nome_municipio: str | None = None


@dataclass(frozen=True, slots=True)
class Conferido:
    """Tag que o motor escreve por conta própria: o valor é fixo no tipo, ou comparado em `divergencias`."""


@dataclass(frozen=True, slots=True)
class Indisponivel:
    """Grupo do leiaute que o motor não monta: informado, é `409 CAPACIDADE_INDISPONIVEL`."""

    motivo: str


@dataclass(frozen=True, slots=True)
class Somente:
    """Tag em que o motor só emite um dos valores do XSD; os outros são `409 CAPACIDADE_INDISPONIVEL`."""

    valor: str
    motivo: str


Marca = V1 | Conferido | Indisponivel | Somente

_PARCELA: dict[str, Marca | None] = {"gDif": None, "gDevTrib": None, "gRed": None}
#: Grupos do IBS/CBS iguais aos da NF-e: as classes são as de `app.rtc.grupos`, e o destino fica aqui.
DESTINOS_RTC: dict[type[BaseModel], dict[str, Marca | None]] = {
    rtc.DifIn: {"pDif_ppm": V1("percentual_diferimento"), "vDif_cents": V1("valor_diferimento")},
    rtc.DevTribIn: {
        "pDevTrib_ppm": V1("percentual_devolvido"),
        "vDevTrib_cents": V1("valor_devolvido"),
    },
    rtc.RedIn: {"pRedAliq_ppm": V1("percentual_reducao"), "pAliqEfet_ppm": V1("aliquota_efetiva")},
    rtc.IbsUfIn: {"pIBSUF_ppm": V1("aliquota"), "vIBSUF_cents": V1("valor"), **_PARCELA},
    rtc.IbsMunIn: {"pIBSMun_ppm": V1("aliquota"), "vIBSMun_cents": V1("valor"), **_PARCELA},
    rtc.TribRegularIn: {
        "CSTReg": V1("cst"),
        "cClassTribReg": V1("c_class_trib"),
        "pAliqEfetRegIBSUF_ppm": V1("aliquota_ibs_uf"),
        "vTribRegIBSUF_cents": V1("valor_ibs_uf"),
        "pAliqEfetRegIBSMun_ppm": V1("aliquota_ibs_mun"),
        "vTribRegIBSMun_cents": V1("valor_ibs_mun"),
        "pAliqEfetRegCBS_ppm": V1("aliquota_cbs"),
        "vTribRegCBS_cents": V1("valor_cbs"),
    },
    rtc.IbsSnIn: {"pIBSSN_ppm": V1("aliquota_ibs"), "vIBSSN_cents": V1("valor_ibs")},
    rtc.CbsSnIn: {"pCBSSN_ppm": V1("aliquota_cbs"), "vCBSSN_cents": V1("valor_cbs")},
}


def destinos(modelo: type[BaseModel]) -> dict[str, Marca | None]:
    """Campo -> marca. `None` é grupo que não existe no pedido v1: os campos dele entram no grupo de fora."""
    if modelo in DESTINOS_RTC:
        return DESTINOS_RTC[modelo]
    return {
        nome: next((m for m in campo.metadata if isinstance(m, Marca)), None)
        for nome, campo in modelo.model_fields.items()
    }


def _destino(base: Local, campo: str) -> Local:
    if campo.startswith("/"):
        return tuple(campo[1:].split("."))
    return (*base, *campo.split(".")) if campo else base


def _sem_zeros_a_direita(valor: Decimal) -> Decimal:
    """17,0000 % cabe nas duas casas do leiaute do CT-e e 17,0001 % não: o que conta é o valor, não a escala de ppm."""
    minimo = valor.normalize()
    expoente = minimo.as_tuple().exponent
    return minimo.quantize(Decimal(1)) if isinstance(expoente, int) and expoente > 0 else minimo


def _prefixos(local: Local) -> list[Local]:
    return [local[:n] for n in range(len(local), -1, -1)]


@dataclass(slots=True)
class Conversao:
    """O pedido em tags virando o corpo v1, com a tag de origem de cada campo (é ela que sai nas recusas)."""

    erros: _Coletor
    corpo: dict[str, Any] = field(default_factory=dict)
    #: Valor ou grupo já escrito no corpo v1 -> caminho no pedido.
    origem: dict[Local, str] = field(default_factory=dict)
    #: Grupo do corpo v1 -> campo v1 -> caminho no pedido, informado ou não (para a recusa do que falta).
    nomes: dict[Local, dict[str, str]] = field(default_factory=lambda: {(): {}})
    _valores: set[Local] = field(default_factory=set)
    _itens: Counter[Local] = field(default_factory=Counter)
    _municipios: list[tuple[str, Local, str]] = field(default_factory=list)

    def grupo(self, modelo: BaseModel, base: Local, onde: str) -> None:
        for nome, marca in destinos(type(modelo)).items():
            caminho = f"{onde}.{nome}"
            if isinstance(marca, V1):
                dono = () if marca.campo.startswith("/") else base
                self.nomes.setdefault(dono, {})[marca.campo.lstrip("/")] = caminho
            valor = getattr(modelo, nome)
            if valor is None or valor == [] or isinstance(marca, Conferido):
                continue
            if isinstance(marca, Indisponivel | Somente):
                if isinstance(marca, Indisponivel) or valor != marca.valor:
                    self.erros.add(
                        CodigoErro.CAPACIDADE_INDISPONIVEL,
                        tag=caminho,
                        capacidade=nome,
                        motivo=marca.motivo,
                    )
                continue
            itens = (
                [(item, f"{caminho}[{n}]") for n, item in enumerate(valor, start=1)]
                if isinstance(valor, list)
                else [(valor, caminho)]
            )
            for item, caminho_do_item in itens:
                if marca is None:
                    self.grupo(item, base, caminho_do_item)
                    continue
                destino = _destino(base, marca.campo)
                if isinstance(valor, list):
                    self._itens[destino] += 1
                    destino = (*destino, self._itens[destino] - 1)
                self._campo(nome, item, marca, base, destino, caminho_do_item)

    def _campo(
        self, nome: str, valor: Any, marca: V1, base: Local, destino: Local, onde: str
    ) -> None:
        if isinstance(valor, BaseModel):
            self.abrir(destino, onde)
            if marca.grupo is not None:
                self.por((*destino, "grupo"), marca.grupo, onde)
            self.grupo(valor, destino, onde)
            return
        if isinstance(valor, str) or nome.endswith(("_cents", "_ppm")):
            convertido = _valor(nome, valor, onde, self.erros)
            assert convertido is not None, onde  # o tipo do campo já garantiu a unidade
            valor = convertido[1]
            if isinstance(valor, Decimal):
                valor = _sem_zeros_a_direita(valor)
        if marca.nome_municipio is not None:
            self._municipios.append((valor, _destino(base, marca.nome_municipio), onde))
        self.por(destino, valor == "1" if marca.indicador else valor, onde)

    def _pai(self, local: Local) -> Any:
        no: Any = self.corpo
        for parte, proxima in pairwise(local):
            vazio: Any = [] if isinstance(proxima, int) else {}
            no = no.setdefault(parte, vazio) if isinstance(no, dict) else no[parte]
        return no

    def abrir(self, local: Local, onde: str) -> None:
        """Grupo presente no pedido, mesmo vazio: o que falta nele é recusado, não o grupo inteiro."""
        self.origem.setdefault(local, onde)
        pai = self._pai(local)
        if isinstance(pai, list):
            pai.append({})
        else:
            pai.setdefault(local[-1], {})

    def por(self, local: Local, valor: Any, onde: str) -> None:
        self._valores.add(local)
        self.origem[local] = onde
        pai = self._pai(local)
        if isinstance(pai, list) and local[-1] == len(pai):
            pai.append(valor)
        else:
            pai[local[-1]] = valor

    def nomear_municipios(self) -> None:
        for codigo, local, onde in self._municipios:
            if local in self._valores:
                continue
            achado = localidades.municipio(codigo)
            if achado is None:
                self.erros.add(
                    CodigoErro.PEDIDO_INVALIDO,
                    campo=onde,
                    regra="município fora da tabela do IBGE: confira o código ou informe o nome",
                )
                continue
            self.por(local, achado[0], onde)

    def recusa(self, erros: Iterable[Mapping[str, Any]]) -> ErroDeCliente:
        """Recusa do pedido v1 com o caminho e os nomes que o cliente mandou, sem o valor recebido (pode ser PII)."""
        conhecidos = {p for local in (*self.origem, *self.nomes) for p in _prefixos(local)}
        detalhes: list[dict[str, object]] = []
        for erro in erros:
            local: Local = ()
            resto: Local = ()
            for parte in erro["loc"]:
                # A união do ICMS põe o nome do grupo no caminho do erro: não é campo do pedido.
                if (*local, parte) in conhecidos:
                    local, resto = (*local, parte), ()
                else:
                    resto = (*resto, parte)
            perto = next(p for p in _prefixos(local) if p in self.nomes)
            nomes = self.nomes[perto]
            tags = {v1: tag.rpartition(".")[2] for v1, tag in nomes.items()}
            acima = next(
                (self.origem[p] for p in _prefixos(local) if p in self.origem), "documento"
            )
            falta = ".".join(map(str, (*local[len(perto) :], *resto)))
            detalhes.append(
                {
                    "campo": nomes.get(falta, acima) if resto else acima,
                    "regra": " ".join(tags.get(p, p) for p in str(erro["msg"]).split(" ")),
                }
            )
        return ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"{len(detalhes)} campo(s) fora do leiaute; veja `detalhes`",
            detalhes=detalhes,
        )


def exatamente_um(modelo: BaseModel, *campos: str) -> None:
    """Escolha (`xs:choice`) do leiaute."""
    informados = [campo for campo in campos if getattr(modelo, campo) is not None]
    if len(informados) != 1:
        raise ValueError(f"informe exatamente um de {', '.join(campos)}")


def _nao_inteiros(valor: object, onde: str) -> Iterator[str]:
    if isinstance(valor, dict):
        for nome, item in valor.items():
            caminho = f"{onde}.{nome}" if onde else str(nome)
            if (
                str(nome).endswith(("_cents", "_ppm"))
                and item is not None
                and type(item) is not int
            ):
                yield caminho
            else:
                yield from _nao_inteiros(item, caminho)
    elif isinstance(valor, list):
        for n, item in enumerate(valor, start=1):
            yield from _nao_inteiros(item, f"{onde}[{n}]")


class PedidoEmTags(Estrito):
    """O envelope do contrato v2 (ONB-003, 011, 012, 015, 020) com o documento em tags do leiaute.

    Número, chave, `cDV` e `tpAmb` são do serviço e do envelope (ONB-023, ONB-070): não vão no pedido.
    """

    #: Campos do envelope que entram no pedido v1 com o mesmo nome.
    ENVELOPE: ClassVar = (
        "referencia",
        "ambiente",
        "substitui_referencia",
        "cenario_simulacao",
    )

    referencia: str = Field(pattern=REFERENCIA)
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    substitui_referencia: str | None = Field(default=None, pattern=REFERENCIA)
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None
    dhEmi: AwareDatetime = Field(description="ISO 8601 com fuso")
    emitente: Any
    documento: Any

    @model_validator(mode="before")
    @classmethod
    def _unidade_e_inteira(cls, dados: object) -> object:
        """O Pydantic leria `"100.00"` (reais, como no corpo obsoleto) como 100 centavos."""
        achados = list(_nao_inteiros(dados, ""))
        if achados:
            raise ValueError(
                f"_cents e _ppm são inteiros, sem texto nem casas: {', '.join(achados)}"
            )
        return dados

    @property
    def tipo_emissao(self) -> str:
        return str(self.documento.ide.tpEmis)

    def divergencias(self, v1: Any) -> Iterable[tuple[str, object, object]]:
        """(campo, esperado, recebido) das tags que o motor escreve por conta própria."""
        return (("documento.ide.cUF", codigo_uf(v1.emitente.uf), self.documento.ide.cUF),)

    def totais(self, v1: Any, erros: _Coletor) -> None:
        """Totais informados contra os que o motor soma; documento sem total de itens não confere nada."""

    def converter[Pedido: BaseModel](self, pedido_v1: type[Pedido]) -> Pedido:
        """O pedido v1 equivalente; qualquer recusa volta com o caminho da tag."""
        erros = _Coletor()
        conversao = Conversao(erros)
        conversao.por(("data_emissao",), self.dhEmi, "dhEmi")
        conversao.abrir(("emitente",), "emitente")
        conversao.grupo(self.emitente, ("emitente",), "emitente")
        conversao.grupo(self.documento, (), "documento")
        conversao.nomear_municipios()
        erros.levantar()
        envelope = {campo: getattr(self, campo) for campo in self.ENVELOPE}
        try:
            convertido = pedido_v1.model_validate(
                {**conversao.corpo, **envelope, "calculo": self.calculo.model_dump()}
            )
        except ValidationError as exc:
            raise conversao.recusa(exc.errors(include_input=False, include_url=False)) from None
        for campo, esperado, recebido in self.divergencias(convertido):
            if recebido is not None and recebido != esperado:
                erros.add(CodigoErro.PEDIDO_INVALIDO, campo=campo, regra=f"deve ser {esperado}")
        self.totais(convertido, erros)
        erros.levantar()
        return convertido


__all__ = [
    "DESTINOS_RTC",
    "V1",
    "Conferido",
    "Conversao",
    "Indisponivel",
    "PedidoEmTags",
    "Somente",
    "destinos",
    "exatamente_um",
]
