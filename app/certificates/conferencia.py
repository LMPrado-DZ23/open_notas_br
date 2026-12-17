"""Conferência do A1 no envio e antes de cada uso: cadeia ICP-Brasil e revogação (ADR 0040).

Política, em uma linha por caso:

- cadeia inválida (raiz não confiável, elo vencido, uso da chave errado, sem CNPJ ICP-Brasil, par trocado):
  **recusa** — `CERTIFICADO_CADEIA_INVALIDA`, no envio e no uso;
- certificado ou AC na LCR do emissor: **recusa** — `CERTIFICADO_REVOGADO`, no envio e no uso;
- LCR que não pôde ser consultada ou não serve (fora do ar, grande demais, assinatura errada, vencida, endereço
  interno): **segue**, com aviso no log e evento na trilha de auditoria. Indisponibilidade de terceiro não derruba a
  emissão, e também não passa em silêncio.

O resultado fica em cache por certificado até o menor prazo entre a LCR consultada, o teto configurado e a validade
das ACs da cadeia; um resultado indeterminado fica só o tempo do cache de falha, para a próxima emissão tentar de
novo.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.certificates import icp_brasil, revogacao
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core.catalogo_erros import CodigoErro
from app.core.config import Settings

MAXIMO_NO_CACHE = 1024


class CertificadoRevogado(ErroCertificado):
    def __init__(self, mensagem: str) -> None:
        super().__init__(mensagem, codigo=str(CodigoErro.CERTIFICADO_REVOGADO))


@dataclass(frozen=True)
class Conferencia:
    revogacao: revogacao.SituacaoRevogacao
    #: Motivo curto da situação de revogação, sem dado do cliente.
    motivo: str
    #: A cadeia sobe a uma raiz sintética (desenvolvimento/teste).
    raiz_sintetica: bool
    valido_ate: datetime


#: fingerprint SHA-256 do certificado → última conferência.
_cache: dict[str, Conferencia] = {}


def limpar_cache() -> None:
    _cache.clear()


async def conferir(
    certificado: CertificadoA1,
    *,
    conf: Settings,
    agora: datetime | None = None,
    usar_cache: bool = True,
) -> tuple[Conferencia, bool]:
    """Confere o certificado. Devolve `(conferencia, executada_agora)`.

    Levanta `ErroCadeia` ou `CertificadoRevogado` (ambos `ErroCertificado`, 422 com código) e `ErroRepositorioICP`
    quando o repositório de confiança está ausente ou adulterado (falha de operação: não há como conferir nada).
    """
    momento = agora or datetime.now(UTC)
    guardada = _cache.get(certificado.fingerprint_sha256)
    if usar_cache and guardada is not None and momento < guardada.valido_ate:
        return guardada, False

    confianca = icp_brasil.repositorio(conf)
    folha, extras, chave_publica = certificado.para_conferencia()
    cadeia = icp_brasil.conferir_cadeia(
        folha, extras, chave_publica_do_par=chave_publica, confianca=confianca, agora=momento
    )
    resultado = await revogacao.consultar_cadeia(cadeia, conf=conf, agora=momento)
    if resultado.situacao is revogacao.SituacaoRevogacao.REVOGADA:
        raise CertificadoRevogado(
            "o certificado A1 ou uma AC da cadeia consta na lista de certificados revogados do emissor"
        )
    conferencia = Conferencia(
        revogacao=resultado.situacao,
        motivo=resultado.motivo,
        raiz_sintetica=cadeia[-1] in confianca.raizes_sinteticas,
        valido_ate=min(resultado.valido_ate, *(elo.not_valid_after_utc for elo in cadeia[1:])),
    )
    if len(_cache) >= MAXIMO_NO_CACHE:
        _cache.pop(next(iter(_cache)))
    _cache[certificado.fingerprint_sha256] = conferencia
    return conferencia, True


__all__ = ["CertificadoRevogado", "Conferencia", "conferir", "limpar_cache"]
