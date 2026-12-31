"""Idempotência que confere **o corpo** e **o tipo de documento**, não só a chave.

A `Idempotency-Key` identifica o pedido do cliente. Repetida com o mesmo corpo, devolve o que já foi feito. Repetida
com **outro** corpo (ou usada para outro tipo de documento), o cliente está mandando uma segunda venda com a chave da
primeira: devolver o documento antigo deixa a segunda venda sem nota enquanto o cliente acha que foi emitida. É
`409 IDEMPOTENCIA_CONFLITO`, sem gravar nem enviar nada.

O que fica na fatura (`Invoice.payload`, sem migração): `{"hash": <impressão>, "rota": <rota>}`.

- **Impressão** (`impressao`): SHA-256 da rota e do corpo canônico do **pedido recebido** (campos omitidos, nulos ou
  iguais ao padrão não mudam o resultado; chaves ordenadas). Campo que o servidor preenche depois (URLs do QR Code,
  CSC, data de emissão) não entra: calcule-a **antes** de qualquer enriquecimento.
- **Fatura antiga**, sem impressão: não há como comparar o corpo e o comportamento é o de antes; o tipo diferente
  continua recusado.
- A mensagem do conflito é fixa: não expõe chave de acesso, número, valor ou qualquer dado do documento já emitido.

Uso: `await travar(...)`; achar a fatura; `conferir(fatura, tipo=..., impressao=...)` antes de devolver o documento
ou de retomar; ao criar a fatura, `payload=marca(rota, impressao)`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import Invoice

CAMPO_IMPRESSAO = "hash"
CAMPO_ROTA = "rota"
#: Escala de `Invoice.valor_servico` (`Numeric(15, 2)`): o valor recebido é comparado como a coluna o guarda.
CENTAVO = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Antes:
    """Marca (em `Annotated`) do campo que passou a ser obrigatório: o valor que saía no documento sem ele.

    É o padrão que o campo tinha ou, se o contrato não o tinha, o que o gerador escrevia fixo. A impressão gravada então
    não o continha. Sem a marca, o reenvio do mesmo pedido, agora com o campo declarado, viraria conflito e a emissão
    sem desfecho não poderia ser retomada pela chave. Declarar **outro** valor é outro documento, e continua conflito.
    """

    valor: object


class Impressao(str):
    """A impressão do corpo e a que o mesmo corpo teria antes de os campos marcados com `Antes` serem obrigatórios."""

    anterior: str

    def __new__(cls, valor: str, anterior: str) -> Impressao:
        nova = super().__new__(cls, valor)
        nova.anterior = anterior
        return nova


def _como_antes(modelo: object, bruto: Any) -> Any:
    """O `model_dump` sem a declaração que repete o que saía sem ela."""
    if isinstance(modelo, list | tuple):
        return [_como_antes(m, b) for m, b in zip(modelo, bruto, strict=True)]
    if not isinstance(modelo, BaseModel) or not isinstance(bruto, dict):
        return bruto
    saida = {}
    for nome, valor in bruto.items():
        atual = getattr(modelo, nome)
        marcas = [m for m in type(modelo).model_fields[nome].metadata if isinstance(m, Antes)]
        if any(m.valor == atual for m in marcas):
            continue
        saida[nome] = _como_antes(atual, valor)
    return saida


def impressao(
    rota: str, corpo: BaseModel | Mapping[str, Any], *, fora: Iterable[str] = ()
) -> Impressao:
    """SHA-256 da rota e do corpo canônico do pedido como foi recebido.

    `fora`: campos do primeiro nível que dizem **como** emitir e não **o que** (por exemplo `tipo_emissao` e
    `contingencia`): a mesma venda refeita em contingência continua sendo a mesma venda.
    """
    bruto = (
        corpo.model_dump(mode="json", exclude_defaults=True, exclude_none=True)
        if isinstance(corpo, BaseModel)
        else {k: v for k, v in corpo.items() if v is not None}
    )
    fora = set(fora)

    def resumo(dados: Mapping[str, Any]) -> str:
        canonico = json.dumps(
            {k: v for k, v in dados.items() if k not in fora},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(f"{rota}\n{canonico}".encode()).hexdigest()

    return Impressao(resumo(bruto), resumo(_como_antes(corpo, bruto)))


def sem_nulos(valor: Any) -> Any:
    """Corpo sem campo nulo, em qualquer nível: nulo é o mesmo que ausente. Campo opcional que o contrato ganhou depois
    de o pedido ser gravado não faz o reenvio idêntico parecer outro corpo. Posição de lista não é campo e fica."""
    if isinstance(valor, dict):
        return {k: sem_nulos(v) for k, v in valor.items() if v is not None}
    if isinstance(valor, list):
        return [sem_nulos(v) for v in valor]
    return valor


def marca(rota: str, assinatura: str) -> dict[str, Any]:
    """`payload` da fatura nova: a impressão do corpo e a rota que a criou."""
    return {CAMPO_IMPRESSAO: str(assinatura), CAMPO_ROTA: rota}


#: Começo da chave da fatura que nasce no `/v2` (`app.api.v2.nfse.chave_da_fatura`): é ela que liga a NFS-e ao registro.
PREFIXO_DO_V2 = "v2:"


def nota_do_v2(chave: str) -> tuple[str, str] | None:
    """Modelo e referência do registro dono da fatura de NFS-e (`v2:nfse-nacional:REF`); `None` na que nasceu no `/v1`.

    Só a fatura de NFS-e liga pela chave: os demais modelos ligam pelo documento, e a chave deles nada diz.
    """
    modelo, _, referencia = chave.removeprefix(PREFIXO_DO_V2).partition(":")
    if not chave.startswith(PREFIXO_DO_V2) or not modelo.startswith("nfse-"):
        return None
    return modelo, referencia


def recusar_chave_do_v2(chave: str, *, gravada: bool) -> None:
    """A chave que o cliente escolhe não pode ter o começo das do `/v2`: ligaria a nota dele ao registro de outro pedido.

    `gravada`: já há fatura ou lote com ela. A repetição de quem a usou antes desta regra continua valendo.
    """
    if chave.startswith(PREFIXO_DO_V2) and not gravada:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a chave de idempotência não pode começar com `{PREFIXO_DO_V2}`: esse começo é do contrato v2",
            proxima_acao="use outra Idempotency-Key para este pedido",
        )


def conflito() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_CONFLITO,
        detalhe="a mesma Idempotency-Key já foi usada com outro pedido; nada foi alterado",
        proxima_acao="use uma Idempotency-Key nova para um pedido diferente",
    )


def conferir(fatura: Invoice, *, tipo: TipoDocumento, assinatura: str) -> bool:
    """Recusa o tipo diferente e o corpo diferente; devolve se o corpo pôde ser comparado.

    `False` é a fatura antiga, sem impressão: segue como antes (só o tipo foi conferido).
    """
    if fatura.tipo_documento != tipo:
        raise conflito()
    guardada = (fatura.payload or {}).get(CAMPO_IMPRESSAO)
    if guardada is None:
        return False
    if guardada not in (assinatura, getattr(assinatura, "anterior", assinatura)):
        raise conflito()
    return True


def conferir_campos(fatura: Invoice, *, tipo: TipoDocumento, campos: Mapping[str, Any]) -> None:
    """Para a rota que grava o pedido nas colunas da fatura (sem impressão): tipo e cada coluna têm de coincidir."""
    if fatura.tipo_documento != tipo or not all(
        _igual(getattr(fatura, nome), valor) for nome, valor in campos.items()
    ):
        raise conflito()


def _igual(gravado: Any, recebido: Any) -> bool:
    """Só o que chega como `Decimal` é dinheiro e compara como número, em centavos; texto compara exato.

    Identificador em texto não é número: o pedido `001` e o pedido `1` são dois pedidos.
    """
    if not isinstance(recebido, Decimal):
        return bool(gravado == recebido)
    try:
        return Decimal(str(gravado)) == recebido.quantize(CENTAVO, rounding=ROUND_HALF_UP)
    except InvalidOperation:  # infinito ou fora da precisão: não é o valor gravado
        return False


__all__ = [
    "CAMPO_IMPRESSAO",
    "CAMPO_ROTA",
    "Antes",
    "conferir",
    "conferir_campos",
    "conflito",
    "impressao",
    "marca",
    "sem_nulos",
]
