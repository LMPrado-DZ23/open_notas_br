"""Verificação de procuração: a regra que separa outorgante de titular do certificado (ADR-016).

Por que uma função pura e não um `if` na rota: a decisão de "pode emitir em nome de outro CNPJ" é a que mais tenta
ser afrouxada com um flag quando alguém está com pressa. Aqui ela é testável, tem estados explícitos e **falha
fechado** — sem procuração vigente, não emite, mesmo com certificado válido.

Estados, e o que cada um significa:

- `TITULAR` — certificado é do próprio emitente; não precisa de procuração (caso normal);
- `VIGENTE` — procuração registrada, dentro da vigência, não revogada;
- `AUSENTE` — não há procuração para esse par;
- `VENCIDA` — existe, mas passou de `valida_ate` (ou **não tem** `valida_ate`: sem prazo não é prova de vigência);
- `AINDA_NAO_VIGENTE` — `valida_de` no futuro;
- `REVOGADA` — `revogada_em` preenchido.

A data considerada é a de **emissão** do documento, não a de hoje: emitir com procuração que venceu ontem e assinar
hoje é o mesmo erro de quem preencheu a data errada. Quem decide a data é o chamador.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from app.db.models.procuracao import Procuracao


class SituacaoProcuracao(StrEnum):
    TITULAR = "TITULAR"
    VIGENTE = "VIGENTE"
    AUSENTE = "AUSENTE"
    VENCIDA = "VENCIDA"
    AINDA_NAO_VIGENTE = "AINDA_NAO_VIGENTE"
    REVOGADA = "REVOGADA"


#: Situações em que a emissão em nome do outorgante é permitida.
PERMITIDAS = frozenset({SituacaoProcuracao.TITULAR, SituacaoProcuracao.VIGENTE})


@dataclass(frozen=True, slots=True)
class ResultadoProcuracao:
    """Decisão + o motivo em português, para a recusa não virar "acesso negado" seco."""

    situacao: SituacaoProcuracao
    outorgante: str
    procurador: str
    permite: bool
    motivo: str
    procuracao_id: str | None = None

    def exigir_permite(self) -> None:
        """Levanta `ValueError` quando a emissão não está autorizada. O chamador traduz para erro de API."""
        if not self.permite:
            raise ValueError(self.motivo)


def _somente_digitos(valor: str) -> str:
    return "".join(caractere for caractere in valor if caractere.isdigit())


def avaliar(
    *,
    outorgante: str,
    procurador: str,
    procuracoes: tuple[Procuracao, ...],
    data_emissao: date,
    agora: datetime | None = None,
) -> ResultadoProcuracao:
    """Decide se `procurador` pode emitir em nome de `outorgante` na `data_emissao`.

    `procuracoes` são **as do tenant** que o chamador já filtrou; esta função não acessa banco nem confia em nada
    além do que recebe — o que a torna trivial de testar em todos os estados.
    """
    outorgante_limpo = _somente_digitos(outorgante)
    procurador_limpo = _somente_digitos(procurador)

    if outorgante_limpo == procurador_limpo:
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.TITULAR,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=True,
            motivo="certificado do próprio emitente: não há representação",
        )

    candidatas = [
        item
        for item in procuracoes
        if _somente_digitos(item.outorgante_cnpj) == outorgante_limpo
        and _somente_digitos(item.procurador_cnpj) == procurador_limpo
    ]
    if not candidatas:
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.AUSENTE,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=False,
            motivo=(
                "não há procuração registrada deste procurador para este outorgante: conceda no Portal de Serviços "
                "da RFB e registre aqui (Guia NFS-e v1.4, seção 11.1.1)"
            ),
        )

    # Com mais de uma candidata (histórico de renovações), vale a mais recente — e ela precisa estar vigente.
    escolhida = sorted(
        candidatas,
        key=lambda item: (
            item.valida_de or date.min,
            item.criado_em if hasattr(item, "criado_em") else agora,
        ),
    )[-1]

    if escolhida.revogada_em is not None:
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.REVOGADA,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=False,
            motivo=f"procuração revogada em {escolhida.revogada_em.date().isoformat()}",
            procuracao_id=str(escolhida.id),
        )

    if escolhida.valida_de is not None and data_emissao < escolhida.valida_de:
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.AINDA_NAO_VIGENTE,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=False,
            motivo=f"procuração válida somente a partir de {escolhida.valida_de.isoformat()}",
            procuracao_id=str(escolhida.id),
        )

    if escolhida.valida_ate is None:
        # Sem prazo informado não é prova de vigência: falha fechado e manda revisar, sem inventar data.
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.VENCIDA,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=False,
            motivo="procuração sem data de término registrada: sem prazo não há prova de vigência",
            procuracao_id=str(escolhida.id),
        )

    if data_emissao > escolhida.valida_ate:
        return ResultadoProcuracao(
            situacao=SituacaoProcuracao.VENCIDA,
            outorgante=outorgante_limpo,
            procurador=procurador_limpo,
            permite=False,
            motivo=f"procuração venceu em {escolhida.valida_ate.isoformat()}",
            procuracao_id=str(escolhida.id),
        )

    return ResultadoProcuracao(
        situacao=SituacaoProcuracao.VIGENTE,
        outorgante=outorgante_limpo,
        procurador=procurador_limpo,
        permite=True,
        motivo=f"procuração vigente até {escolhida.valida_ate.isoformat()}",
        procuracao_id=str(escolhida.id),
    )


__all__ = ["PERMITIDAS", "ResultadoProcuracao", "SituacaoProcuracao", "avaliar"]
