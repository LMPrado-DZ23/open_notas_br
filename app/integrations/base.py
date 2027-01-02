"""Contrato comum dos conectores de parceiro.

Um conector recebe o payload do parceiro e devolve um pedido de emissão
normalizado. Nada além disso: quem emite é o serviço fiscal, com a mesma
idempotência, o mesmo certificado e o mesmo registro.

Regra de idempotência entre sistemas: a `idempotency_key` é derivada do
identificador do evento no parceiro, com prefixo do parceiro. Assim, webhook
repetido do parceiro (que acontece) cai no caminho "já existe" em vez de emitir
nota nova.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol, runtime_checkable

from app.core.competencia import competencia_valida
from app.db.models.enums import AmbienteFiscal
from app.nfse.competencia import CAMPO, ErroCompetencia, conferir_mes, ler_data


class ErroDeIntegracao(Exception):
    """Payload do parceiro inválido ou incompleto."""


@dataclass(slots=True)
class PedidoEmissao:
    """Pedido normalizado, pronto para o serviço fiscal."""

    parceiro: str
    idempotency_key: str
    valor: Decimal
    descricao: str
    competencia: str | None = None
    #: Data da prestação do serviço (`data_competencia`).
    data_competencia: date | None = None
    tomador_nome: str | None = None
    tomador_documento: str | None = None
    tomador_email: str | None = None
    referencia_externa: str | None = None
    #: Produção só quando o evento a pede por extenso.
    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
    #: Payload original, guardado para auditoria e para reprocessamento.
    origem_payload: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class ConectorDeParceiro(Protocol):
    """Contrato de um conector."""

    nome: str

    def interpretar(self, payload: dict[str, Any]) -> PedidoEmissao: ...


def chave_do_evento(parceiro: str, evento_id: str) -> str:
    """A chave de idempotência do evento no parceiro."""
    return f"{parceiro}:{evento_id}"


def exigir(payload: dict[str, Any], campo: str, *, tipo: type | None = None) -> Any:
    """Lê um campo obrigatório, com mensagem que diz qual parceiro e qual campo."""
    if campo not in payload or payload[campo] in (None, ""):
        raise ErroDeIntegracao(f"campo obrigatório ausente: {campo}")
    valor = payload[campo]
    if tipo is not None and not isinstance(valor, tipo):
        raise ErroDeIntegracao(
            f"campo {campo} deveria ser {tipo.__name__}; recebeu {type(valor).__name__}"
        )
    return valor


def ambiente_opcional(payload: dict[str, Any]) -> AmbienteFiscal:
    """`ambiente` do parceiro: ausente ou vazio é homologação, o que não tem efeito fiscal. Outro texto é recusa."""
    valor = payload.get("ambiente")
    if valor in (None, ""):
        return AmbienteFiscal.HOMOLOGACAO
    if valor not in (AmbienteFiscal.HOMOLOGACAO, AmbienteFiscal.PRODUCAO):
        raise ErroDeIntegracao("campo ambiente deve ser `homologacao` ou `producao`")
    return AmbienteFiscal(valor)


def competencia_opcional(payload: dict[str, Any]) -> str | None:
    """`competencia` do parceiro: ausente ou vazia usa o padrão; fora do calendário é recusa, não nota."""
    valor = payload.get("competencia")
    if valor in (None, ""):
        return None
    if not competencia_valida(valor):
        raise ErroDeIntegracao("campo competencia deve ser AAAA-MM, de um mês do calendário")
    return str(valor)


def data_competencia_opcional(payload: dict[str, Any]) -> date | None:
    """`data_competencia` do parceiro (AAAA-MM-DD): obrigatória só quando `competencia` não é o mês corrente."""
    valor = payload.get(CAMPO)
    if valor in (None, ""):
        return None
    try:
        data = ler_data(valor)
        conferir_mes(competencia_opcional(payload), data)
    except ErroCompetencia as exc:
        raise ErroDeIntegracao(str(exc)) from exc
    return data


#: A partir daqui o valor não cabe na coluna (`Numeric(15, 2)`) depois de arredondado.
_TETO_DO_VALOR = Decimal("9999999999999.995")


def para_decimal(valor: Any, campo: str) -> Decimal:
    """Valor monetário em centavos inteiros, de número ou texto com vírgula. `NaN`, infinito e o que não cabe são recusa.

    Arredonda como a coluna (meio para cima): quem chama confere o valor com que a nota sai.
    """
    numero = _ler_decimal(valor, campo)
    # `copy_abs` não usa o contexto: `abs` estouraria num expoente enorme.
    if not numero.is_finite() or numero.copy_abs() >= _TETO_DO_VALOR:
        raise ErroDeIntegracao(f"campo {campo} fora da faixa de um valor monetário")
    return numero.quantize(Decimal("0.01"), ROUND_HALF_UP)


def _ler_decimal(valor: Any, campo: str) -> Decimal:
    if isinstance(valor, Decimal):
        return valor
    if isinstance(valor, int | float) and not isinstance(valor, bool):
        return Decimal(str(valor))
    if isinstance(valor, str):
        texto = valor.strip().replace("R$", "").replace(" ", "")
        if "," in texto and "." in texto:
            texto = texto.replace(".", "").replace(",", ".")
        elif "," in texto:
            texto = texto.replace(",", ".")
        try:
            return Decimal(texto)
        except Exception as exc:
            raise ErroDeIntegracao(f"campo {campo} não é valor monetário: {valor!r}") from exc
    raise ErroDeIntegracao(f"campo {campo} não é valor monetário: {valor!r}")
